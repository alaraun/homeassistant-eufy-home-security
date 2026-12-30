"""The TS to fMP4 HLS repackaging of a recording play (``recording_hls.py``).

Real PyAV on TS made by ``recording_media.make_ts`` (H.264 or HEVC, silent AAC); each
segment is checked as a player reads it: with its own init, by its boxes.
"""

from __future__ import annotations

import io
import itertools
import logging
import struct
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

import av
import pytest
from recording_media import Part, audio_only, make_sections, make_ts

from custom_components.eufy_home_security import recording_hls
from custom_components.eufy_home_security.recording_hls import (
    HlsPlaylist,
    RemuxError,
    Segment,
    TsRemuxer,
)

FPS = 15
TICK = Fraction(1, 90000)


@dataclass
class Published:
    """What a remux published, in order."""

    inits: dict[int, bytes] = field(default_factory=dict)
    segments: list[Segment] = field(default_factory=list)
    order: list[str] = field(default_factory=list)

    def init(self, index: int, data: bytes) -> None:
        self.inits[index] = data
        self.order.append(f"init{index}")

    def segment(self, segment: Segment) -> None:
        self.segments.append(segment)
        self.order.append(f"seg{segment.sequence}")


def _remux(data: bytes, chunk: int = 7_520) -> tuple[Published, recording_hls.RemuxResult]:
    """Feed ``data`` in chunks, end the input, run the remux in this thread."""
    published = Published()
    remuxer = TsRemuxer(published.init, published.segment)
    for start in range(0, len(data), chunk):
        remuxer.feed(data[start : start + chunk])
    remuxer.finish()
    return published, remuxer.run()


def _boxes(data: bytes, start: int = 0, end: int | None = None) -> Iterator[tuple[bytes, int, int]]:
    index, end = start, len(data) if end is None else end
    while index + 8 <= end:
        size, kind = struct.unpack(">I4s", data[index : index + 8])
        yield kind, index, size
        index += size


def _tkhd_size(init: bytes) -> tuple[int, int]:
    """The first track's width and height from its ``tkhd`` box."""
    at = init.index(b"tkhd") - 4
    size = int.from_bytes(init[at : at + 4], "big")
    width, height = struct.unpack(">II", init[at + size - 8 : at + size])
    return width >> 16, height >> 16


@dataclass(frozen=True)
class _Decoded:
    sizes: set[tuple[int, int]]
    frames: int
    first_pts: Fraction
    audio_frames: int
    first_audio_pts: Fraction | None
    audio_config: bytes | None


def _decode(init: bytes, segment: Segment) -> _Decoded:
    """Decode a segment's video and audio with ``init`` as a player does."""
    container = av.open(io.BytesIO(init + segment.data), mode="r")
    video = container.streams.video[0]
    sizes: set[tuple[int, int]] = set()
    frames = 0
    first: Fraction | None = None
    for frame in container.decode(video):
        sizes.add((frame.width, frame.height))
        frames += 1
        if first is None and frame.pts is not None:
            first = frame.pts * video.time_base
    container.close()
    container = av.open(io.BytesIO(init + segment.data), mode="r")
    audio_frames = 0
    first_audio: Fraction | None = None
    config: bytes | None = None
    if container.streams.audio:
        sound = container.streams.audio[0]
        config = sound.codec_context.extradata
        for audio_frame in container.decode(sound):
            audio_frames += 1
            if first_audio is None and audio_frame.pts is not None:
                first_audio = audio_frame.pts * sound.time_base
    container.close()
    assert first is not None
    return _Decoded(sizes, frames, first, audio_frames, first_audio, config)


def _source_counts(data: bytes) -> tuple[int, int]:
    """Video packets of a TS, and its audio packets from the first video frame on
    (the encoder's priming frame before it has no place on the timeline)."""
    container = av.open(io.BytesIO(data), mode="r", format="mpegts")
    packets = [(p.stream.type, p.dts) for p in container.demux() if p.size and p.dts is not None]
    container.close()
    video = [dts for kind, dts in packets if kind == "video"]
    audio = [dts for kind, dts in packets if kind == "audio" and dts >= video[0]]
    return len(video), len(audio)


def _source_audio_dts(data: bytes) -> list[int]:
    """The DTS of a TS's audio packets, in 90 kHz ticks."""
    container = av.open(io.BytesIO(data), mode="r", format="mpegts")
    dts = [
        p.dts for p in container.demux(container.streams.audio[0]) if p.size and p.dts is not None
    ]
    container.close()
    return dts


def _audio_dts(init: bytes, segment: Segment) -> list[Fraction]:
    """The DTS of a segment's audio packets read with ``init``, in seconds."""
    container = av.open(io.BytesIO(init + segment.data), mode="r")
    sound = container.streams.audio[0]
    base = sound.time_base
    assert base is not None
    dts = [p.dts * base for p in container.demux(sound) if p.size and p.dts is not None]
    container.close()
    return dts


# ── segment cuts ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("fps", "gop", "seconds", "durations"),
    [
        # A keyframe every second: the one at 2.0 s is the first past 1.9 s and cuts.
        (15, 15, 5.0, [2.0, 2.0, 1.0]),
        # Every 22 frames (1.467 s): the first at or past 1.9 s is at 2.933 s.
        (15, 22, 5.0, [2.933, 2.067]),
        # Every 29 frames (1.933 s, a camera's interval just under 2 s): every keyframe cuts.
        (15, 29, 5.0, [1.933, 1.933, 1.133]),
        # Exactly 1.9 s apart: every keyframe cuts.
        (10, 19, 5.0, [1.9, 1.9, 1.2]),
        # Shorter than one segment: the whole recording is the one segment.
        (15, 15, 1.4, [1.4]),
    ],
)
def test_a_segment_is_cut_at_the_first_keyframe_1_9_seconds_in_and_the_tail_is_published(
    fps: int, gop: int, seconds: float, durations: list[float]
) -> None:
    """Every frame of the TS is in some segment, the last ones included."""
    data = make_ts((Part(320, 240, seconds),), fps=fps, gop=gop)
    published, result = _remux(data)

    assert [round(s.duration, 3) for s in published.segments] == durations
    assert [s.sequence for s in published.segments] == list(range(len(durations)))
    assert result.segments == len(durations)
    video, _ = _source_counts(data)
    assert result.video_packets == video
    decoded = [_decode(published.inits[0], s) for s in published.segments]
    assert sum(d.frames for d in decoded) == video
    assert result.media_seconds == pytest.approx(seconds, abs=1e-6)


def test_every_segment_has_its_init_first_and_one_timeline_from_zero() -> None:
    """The init is published before the first segment; each segment's first frame is
    at the sum of the durations before it, the first at 0, its audio next to it; every
    audio frame decodes with the init's AudioSpecificConfig."""
    data = make_ts((Part(320, 240, 7.0),), gop=30)
    published, _ = _remux(data)

    assert published.order[:2] == ["init0", "seg0"]
    assert len(published.inits) == 1
    start = 0.0
    audio = 0
    for segment in published.segments:
        decoded = _decode(published.inits[0], segment)
        assert float(decoded.first_pts) == pytest.approx(start, abs=0.001)
        assert decoded.first_audio_pts is not None
        # Audio goes with the segment open when it arrives: up to two frames late.
        assert float(decoded.first_audio_pts) == pytest.approx(start, abs=0.13)
        assert decoded.audio_config == bytes.fromhex("1408")
        start += segment.duration
        audio += decoded.audio_frames
    assert audio == _source_counts(data)[1]


def test_frames_before_the_first_keyframe_are_left_out() -> None:
    """A TS that starts mid-picture-group starts its first segment at its keyframe."""
    data = make_ts((Part(320, 240, 3.0),), gop=15)
    container = av.open(io.BytesIO(data), mode="r", format="mpegts")
    buffer = io.BytesIO()
    out = av.open(buffer, mode="w", format="mpegts")
    streams = {s.index: out.add_stream_from_template(s) for s in container.streams}
    skipped = 0
    for packet in container.demux():
        if not packet.size:
            continue
        if packet.stream.type == "video" and skipped < 20:
            skipped += 1
            continue
        packet.stream = streams[packet.stream.index]
        out.mux(packet)
    out.close()
    container.close()

    published, result = _remux(buffer.getvalue())

    # 45 frames, 20 cut away, the next keyframe is frame 30.
    assert result.video_packets == 15
    assert [round(s.duration, 3) for s in published.segments] == [1.0]


class _EditedInput:
    """An input container whose ``kind`` packets pass through ``edit(index, packet)``."""

    def __init__(
        self, container: Any, edit: Callable[[int, Any], None], kind: str = "video"
    ) -> None:
        self._container = container
        self._edit = edit
        self._kind = kind
        self.streams = container.streams
        self.closed = False

    def demux(self, *args: Any) -> Iterator[Any]:
        index = 0
        for packet in self._container.demux(*args):
            if packet.size and packet.stream.type == self._kind:
                self._edit(index, packet)
                index += 1
            yield packet

    def close(self) -> None:
        self.closed = True
        self._container.close()


def _library_style(index: int, packet: Any) -> None:
    """DTS one frame behind PTS, as the library muxes it."""
    packet.pts += 6000


def _lj_style(index: int, packet: Any) -> None:
    """The streaming demux of a first keyframe muxed without DTS: its DTS read as its
    PTS, the next frame's missing."""
    _library_style(index, packet)
    if index == 0:
        packet.dts = packet.pts
    elif index == 1:
        packet.dts = None


def _first_without_dts(index: int, packet: Any) -> None:
    _library_style(index, packet)
    if index == 0:
        packet.dts = None


def _repeated_dts(index: int, packet: Any) -> None:
    if index == 5:
        packet.dts -= 6000


def _pts_before_dts(index: int, packet: Any) -> None:
    if index == 5:
        packet.pts -= 1


def _leading_picture(index: int, packet: Any) -> None:
    """A frame decoded after the first keyframe but shown before it."""
    _library_style(index, packet)
    if index == 1:
        packet.pts -= 9000
        packet.dts = packet.pts - 2000


@pytest.mark.parametrize(
    ("edit", "kept", "first_pts"),
    [
        (_library_style, 45, 0.0),
        (_lj_style, 45, 0.0),
        (_first_without_dts, 45, 0.0),
        (_repeated_dts, 44, 0.0),
        (_pts_before_dts, 44, 0.0),
        (_leading_picture, 44, 0.0),
    ],
)
def test_a_frame_without_a_usable_dts_is_mended_or_left_out(
    monkeypatch: pytest.MonkeyPatch,
    edit: Callable[[int, Any], None],
    kept: int,
    first_pts: float,
) -> None:
    """The first keyframe is shown at 0 whatever its DTS; a missing DTS is put one frame
    before the PTS and after the previous DTS; a frame whose DTS does not advance or
    lies past its PTS is dropped, not fatal."""
    real_open = av.open

    def edited_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        container = real_open(file, *args, **kwargs)
        if isinstance(file, recording_hls._QueueReader):
            return _EditedInput(container, edit)
        return container

    monkeypatch.setattr(av, "open", edited_open)
    data = make_ts((Part(320, 240, 3.0),), gop=30)
    published, result = _remux(data)
    monkeypatch.undo()

    assert result.video_packets == kept
    decoded = [_decode(published.inits[0], s) for s in published.segments]
    assert sum(d.frames for d in decoded) == kept
    assert float(decoded[0].first_pts) == pytest.approx(first_pts, abs=0.001)
    # Segments span the shown pictures: first keyframe to the end of the last frame.
    assert sum(s.duration for s in published.segments) == pytest.approx(3.0, abs=0.001)


def _audio_dts_edit(back: int) -> Callable[[int, Any], None]:
    """Set one audio packet's DTS ``back`` ticks behind the previous packet's (0 repeats it)."""
    previous: list[int] = []

    def edit(index: int, packet: Any) -> None:
        if packet.dts is None:
            return
        if index == 8 and previous:
            packet.dts = previous[-1] - back
        previous.append(packet.dts)

    return edit


@pytest.mark.parametrize("back", [0, 1])
def test_a_non_increasing_audio_dts_is_left_out_and_the_play_continues(
    monkeypatch: pytest.MonkeyPatch, back: int
) -> None:
    """A doorbell AAC track can repeat a DTS, or step backwards. Muxing it aborts the
    play ('input broke off'); the packet is left out and the rest is published."""
    real_open = av.open

    def edited_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        container = real_open(file, *args, **kwargs)
        if isinstance(file, recording_hls._QueueReader):
            return _EditedInput(container, _audio_dts_edit(back), kind="audio")
        return container

    monkeypatch.setattr(av, "open", edited_open)
    data = make_ts((Part(320, 240, 3.0),), gop=30)
    published, result = _remux(data)
    monkeypatch.undo()

    video, audio = _source_counts(data)
    assert result.video_packets == video
    decoded = [_decode(published.inits[0], segment) for segment in published.segments]
    assert sum(d.frames for d in decoded) == video
    assert sum(d.audio_frames for d in decoded) == audio - 1


def test_with_b_frames_the_last_segment_ends_with_the_last_picture_shown() -> None:
    """The last frame decoded is not the last one shown; the tail still ends there."""
    data = make_ts((Part(320, 240, 3.0),), gop=15, bframes=2)
    published, result = _remux(data)

    assert sum(s.duration for s in published.segments) == pytest.approx(3.0, abs=0.001)
    assert result.video_packets == 45
    assert sum(_decode(published.inits[0], s).frames for s in published.segments) == 45


def _fragment_times(segment: Segment, track: int = 1) -> tuple[int, int]:
    """``(earliest presentation time, first decode time)`` of ``track`` in a segment,
    in its timescale, from ``tfdt`` and ``trun`` as an MSE player reads them."""
    data = segment.data
    for kind, at, size in _boxes(data):
        if kind != b"moof":
            continue
        for kind2, at2, size2 in _boxes(data, at + 8, at + size):
            if kind2 != b"traf":
                continue
            track_id, base, default_duration = 0, 0, 0
            times: list[int] = []
            for kind3, at3, _size3 in _boxes(data, at2 + 8, at2 + size2):
                body = at3 + 8
                flags = int.from_bytes(data[body + 1 : body + 4], "big")
                if kind3 == b"tfhd":
                    track_id = struct.unpack(">I", data[body + 4 : body + 8])[0]
                    field_at = body + 8 + (8 if flags & 0x1 else 0) + (4 if flags & 0x2 else 0)
                    if flags & 0x8:
                        default_duration = struct.unpack(">I", data[field_at : field_at + 4])[0]
                elif kind3 == b"tfdt":
                    wide = data[body] == 1
                    base = struct.unpack(
                        ">Q" if wide else ">I", data[body + 4 : body + (12 if wide else 8)]
                    )[0]
                elif kind3 == b"trun":
                    signed = data[body] == 1
                    count = struct.unpack(">I", data[body + 4 : body + 8])[0]
                    field_at = body + 8 + (4 if flags & 0x1 else 0) + (4 if flags & 0x4 else 0)
                    decode = base
                    for _ in range(count):
                        duration, offset = default_duration, 0
                        if flags & 0x100:
                            duration = struct.unpack(">I", data[field_at : field_at + 4])[0]
                            field_at += 4
                        field_at += (4 if flags & 0x200 else 0) + (4 if flags & 0x400 else 0)
                        if flags & 0x800:
                            offset = struct.unpack(
                                ">i" if signed else ">I", data[field_at : field_at + 4]
                            )[0]
                            field_at += 4
                        times.append(decode + offset)
                        decode += duration
            if track_id == track:
                return min(times), base
    raise AssertionError("no fragment of the track")


def test_with_b_frames_every_fragment_starts_where_the_ones_before_end() -> None:
    """Read as a player does (``tfdt`` + ``trun``): the first keyframe is shown at 0 and
    each segment's earliest picture at the sum of the durations before it."""
    data = make_ts((Part(320, 240, 5.0),), gop=15, bframes=2)
    published, _ = _remux(data)

    starts = [_fragment_times(s)[0] for s in published.segments]
    ends = [round(sum(s.duration for s in published.segments[:i]) * 90000) for i in range(3)]

    assert len(published.segments) == 3
    assert starts == ends


# ── codec tags and picture-format changes ─────────────────────────────────────


@pytest.mark.parametrize(("codec", "tag"), [("libx264", b"avc1"), ("libx265", b"hvc1")])
def test_hevc_is_tagged_hvc1_and_h264_keeps_avc1(codec: str, tag: bytes) -> None:
    published, _ = _remux(make_ts((Part(320, 240, 2.5),), codec=codec))

    assert tag in published.inits[0]
    assert (b"hev1" if tag == b"hvc1" else b"hvc1") not in published.inits[0]


def _pasp(init: bytes) -> tuple[int, int] | None:
    """The pixel aspect an init declares, None without a ``pasp`` box."""
    at = init.find(b"pasp")
    if at < 0:
        return None
    spacing: tuple[int, int] = struct.unpack(">II", init[at + 4 : at + 12])
    return spacing


@pytest.mark.parametrize("codec", ["libx264", "libx265"])
def test_a_picture_size_change_starts_a_new_init_at_its_keyframe(codec: str) -> None:
    """A change 1.467 s into a segment cuts it there; the new init has the new size in
    its ``tkhd`` and its own pixel aspect, and decodes every later frame at that size,
    still on one timeline."""
    data = make_ts((Part(320, 240, 3.5, sar=Fraction(4, 3)), Part(352, 288, 3.5)), codec=codec)
    published, result = _remux(data)

    assert published.order == ["init0", "seg0", "seg1", "init1", "seg2", "seg3"]
    assert [s.init for s in published.segments] == [0, 0, 1, 1]
    assert [round(s.duration, 3) for s in published.segments] == [2.0, 1.467, 2.0, 1.467]
    assert _tkhd_size(published.inits[0]) == (320, 240)
    assert _tkhd_size(published.inits[1]) == (352, 288)
    assert _pasp(published.inits[0]) == (4, 3)
    assert _pasp(published.inits[1]) is None
    assert result.inits == 2
    start = 0.0
    frames = 0
    for segment in published.segments:
        decoded = _decode(published.inits[segment.init], segment)
        assert decoded.sizes == {(320, 240) if segment.init == 0 else (352, 288)}
        assert float(decoded.first_pts) == pytest.approx(start, abs=0.001)
        start += segment.duration
        frames += decoded.frames
    assert frames == _source_counts(data)[0]


def test_sets_that_do_not_decode_are_kept_out_and_tried_again_at_the_next_keyframe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first decode of the new sets fails: no init for them yet; the next keyframe
    repeats them, decodes, and starts the new init there."""
    real = recording_hls._decoded_format
    calls: list[int] = []

    def failing_once(codec: str, extradata: bytes, keyframe: bytes) -> recording_hls._Format:
        calls.append(len(keyframe))
        if len(calls) == 1:
            raise ValueError("keyframe did not decode")
        return real(codec, extradata, keyframe)

    monkeypatch.setattr(recording_hls, "_decoded_format", failing_once)
    data = make_ts((Part(320, 240, 3.5), Part(352, 288, 3.5)))
    published, _ = _remux(data)

    assert len(calls) == 2
    # The failed change at 3.467 s cuts nothing; the retry at 4.467 s cuts and is init 1.
    assert [s.init for s in published.segments] == [0, 0, 1, 1]
    assert [round(s.duration, 3) for s in published.segments] == [2.0, 2.467, 2.0, 0.467]
    assert _tkhd_size(published.inits[1]) == (352, 288)


def test_keyframes_that_repeat_the_same_sets_start_no_new_init(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every keyframe carries the sets in-band; equal sets are no change (no decode)."""
    calls: list[str] = []

    def decoded(*args: object) -> None:
        calls.append("decode")

    monkeypatch.setattr(recording_hls, "_decoded_format", decoded)
    published, result = _remux(make_ts((Part(320, 240, 6.0),), codec="libx265"))

    assert result.inits == 1
    assert len(published.segments) == 3
    assert calls == []


# ── sections: a video-codec change ────────────────────────────────────────────


def _remux_sections(
    data: bytes, offsets: tuple[int, ...], chunk: int = 7_520
) -> tuple[Published, recording_hls.RemuxResult]:
    """Feed each section in chunks, marking where each later one starts, as a play's
    ``on_section`` does; end the input, run the remux in this thread."""
    published = Published()
    remuxer = TsRemuxer(published.init, published.segment)
    for start, end in zip(offsets, (*offsets[1:], len(data)), strict=True):
        if start:
            remuxer.section()
        for at in range(start, end, chunk):
            remuxer.feed(data[at : min(at + chunk, end)])
    remuxer.finish()
    return published, remuxer.run()


@pytest.mark.parametrize(
    ("first", "second"),
    [(("libx265", b"hvc1"), ("libx264", b"avc1")), (("libx264", b"avc1"), ("libx265", b"hvc1"))],
    ids=["hevc-to-h264", "h264-to-hevc"],
)
def test_a_section_of_another_codec_is_read_into_a_new_init_on_the_same_timeline(
    first: tuple[str, bytes], second: tuple[str, bytes]
) -> None:
    """The first section's last segment ends at the section's end; the next section
    starts a new init tagged by its own codec, at its own size, and every frame of both
    decodes, each segment with its own init, on one timeline."""
    data, offsets = make_sections(
        ((first[0], Part(320, 240, 3.0)), (second[0], Part(352, 288, 3.0)))
    )
    published, result = _remux_sections(data, offsets)

    assert published.order == ["init0", "seg0", "seg1", "init1", "seg2", "seg3"]
    assert [s.init for s in published.segments] == [0, 0, 1, 1]
    assert [round(s.duration, 3) for s in published.segments] == [2.0, 1.0, 2.0, 1.0]
    assert (result.sections, result.inits, result.video_packets) == (2, 2, 90)
    assert first[1] in published.inits[0] and second[1] not in published.inits[0]
    assert second[1] in published.inits[1] and first[1] not in published.inits[1]
    assert _tkhd_size(published.inits[1]) == (352, 288)
    start = 0.0
    frames = audio = 0
    audio_dts: list[Fraction] = []
    for segment in published.segments:
        decoded = _decode(published.inits[segment.init], segment)
        assert decoded.sizes == {(320, 240) if segment.init == 0 else (352, 288)}
        assert float(decoded.first_pts) == pytest.approx(start, abs=0.001)
        start += segment.duration
        frames += decoded.frames
        audio += decoded.audio_frames
        audio_dts += _audio_dts(published.inits[segment.init], segment)
    assert frames == 90
    # Audio DTS increase over the whole play: a later section's audio frame whose DTS
    # is not after the previous section's last one (its encoder's priming frame) is
    # left out; the rest, before its own keyframe included, is on the timeline.
    assert all(a < b for a, b in itertools.pairwise(audio_dts))
    earlier = _source_audio_dts(data[: offsets[1]])
    later = [dts for dts in _source_audio_dts(data[offsets[1] :]) if dts > earlier[-1]]
    assert audio == _source_counts(data[: offsets[1]])[1] + len(later)
    assert len(audio_dts) == audio


def test_a_section_after_a_size_change_takes_its_own_size_and_sets() -> None:
    """A section that follows a picture-size change of the section before starts from
    its own stream's size and parameter sets, not the ones the change left."""
    data, offsets = make_sections(
        (
            ("libx265", (Part(320, 240, 2.0), Part(352, 288, 2.0))),
            ("libx264", Part(320, 240, 2.0)),
        )
    )
    published, result = _remux_sections(data, offsets)

    assert [s.init for s in published.segments] == [0, 1, 2]
    assert [_tkhd_size(published.inits[i]) for i in range(3)] == [
        (320, 240),
        (352, 288),
        (320, 240),
    ]
    assert _decode(published.inits[2], published.segments[2]).sizes == {(320, 240)}
    assert result.video_packets == 90


def test_a_section_whose_first_dts_reaches_back_keeps_its_keyframe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A section's first keyframe whose DTS lead reaches the previous section's last DTS
    (a fixed lead longer than the frame interval) is kept, just after it: the section
    starts at that keyframe, not at its next one. Each section's demuxer is closed."""
    real_open = av.open
    opened: list[_EditedInput] = []

    def reaching_back(index: int, packet: Any) -> None:
        _library_style(index, packet)
        if index == 0:
            packet.dts = packet.pts - 12_000

    def edited_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        container = real_open(file, *args, **kwargs)
        if isinstance(file, recording_hls._QueueReader):
            opened.append(_EditedInput(container, reaching_back))
            return opened[-1]
        return container

    monkeypatch.setattr(av, "open", edited_open)
    data, offsets = make_sections(
        (("libx265", Part(320, 240, 3.0)), ("libx264", Part(352, 288, 3.0)))
    )
    published, result = _remux_sections(data, offsets)
    monkeypatch.undo()

    assert result.video_packets == 90
    assert [round(s.duration, 3) for s in published.segments] == [2.0, 1.0, 2.0, 1.0]
    assert sum(_decode(published.inits[s.init], s).frames for s in published.segments) == 90
    assert [c.closed for c in opened] == [True, True]


def test_an_abort_in_a_later_section_publishes_nothing_more() -> None:
    """Aborted while the next section's demuxer waits for its bytes: the first
    section's segments are out, nothing of the next one is published, and the remux
    returns."""
    data, offsets = make_sections(
        (("libx265", Part(320, 240, 3.0)), ("libx264", Part(352, 288, 3.0)))
    )
    published = Published()
    first_done = threading.Event()

    def segment(item: Segment) -> None:
        published.segment(item)
        if len(published.segments) == 2:
            first_done.set()

    remuxer = TsRemuxer(published.init, segment)
    remuxer.feed(data[: offsets[1]])
    remuxer.section()
    remuxer.feed(data[offsets[1] : offsets[1] + 188])
    thread = threading.Thread(target=remuxer.run)
    thread.start()
    assert first_done.wait(10)

    remuxer.abort()
    thread.join(10)

    assert not thread.is_alive()
    assert [s.init for s in published.segments] == [0, 0]
    assert list(published.inits) == [0]


# ── unreadable input and aborts ───────────────────────────────────────────────


def test_a_ts_without_video_is_a_remux_error() -> None:
    with pytest.raises(RemuxError, match="no video"):
        _remux(audio_only(make_ts((Part(320, 240, 2.0),))))


@pytest.mark.parametrize("data", [b"", b"not a transport stream" * 400])
def test_input_that_is_no_ts_is_a_remux_error(data: bytes) -> None:
    with pytest.raises(RemuxError):
        _remux(data)


def test_an_abort_before_any_input_returns_without_publishing() -> None:
    published = Published()
    remuxer = TsRemuxer(published.init, published.segment)
    remuxer.abort()

    result = remuxer.run()

    assert published.order == []
    assert result.segments == 0


def test_an_abort_while_a_segment_is_published_stops_it() -> None:
    published = Published()

    def init_then_abort(index: int, data: bytes) -> None:
        published.init(index, data)
        remuxer.abort()

    remuxer = TsRemuxer(init_then_abort, published.segment)
    remuxer.feed(make_ts((Part(320, 240, 1.4),)))
    remuxer.finish()

    remuxer.run()

    assert published.order == ["init0"]


def _audio_ahead(data: bytes, count: int) -> bytes:
    """``data`` with its first ``count`` audio TS packets moved ahead of every video
    packet (a station that sends sound before the picture)."""
    packets = [data[i : i + 188] for i in range(0, len(data), 188)]
    pid = [((p[1] & 0x1F) << 8) | p[2] for p in packets]
    video_pid, audio_pid = 0x100, 0x101
    moved = [i for i, p in enumerate(pid) if p == audio_pid][:count]
    first_video = pid.index(video_pid)
    assert len(moved) == count and moved[0] > first_video
    rest = [p for i, p in enumerate(packets) if i not in set(moved)]
    at = rest.index(packets[first_video])
    return b"".join(rest[:at] + [packets[i] for i in moved] + rest[at:])


def test_audio_ahead_of_the_first_keyframe_is_kept_up_to_the_cap() -> None:
    """The first ``_EARLY_AUDIO_MAX`` audio packets before the first keyframe go into
    the first segment; later ones before it are dropped."""
    data = _audio_ahead(make_ts((Part(320, 240, 10.0),), gop=15), 100)
    container = av.open(io.BytesIO(data), mode="r", format="mpegts")
    order = [(p.stream.type, p.dts) for p in container.demux() if p.size and p.dts is not None]
    container.close()
    first_video = next(i for i, (kind, _) in enumerate(order) if kind == "video")
    origin = order[first_video][1]
    early = [dts for _, dts in order[:first_video]]
    later = [dts for kind, dts in order[first_video:] if kind == "audio"]
    kept = [d for d in early[: recording_hls._EARLY_AUDIO_MAX] if d >= origin]
    assert len(early) > recording_hls._EARLY_AUDIO_MAX + 10

    published, _ = _remux(data)

    audio = sum(_decode(published.inits[0], s).audio_frames for s in published.segments)
    assert audio == len(kept) + len([d for d in later if d >= origin])


def test_video_without_a_keyframe_is_a_remux_error() -> None:
    data = make_ts((Part(320, 240, 2.0),))
    container = av.open(io.BytesIO(data), mode="r", format="mpegts")
    buffer = io.BytesIO()
    out = av.open(buffer, mode="w", format="mpegts")
    streams = {s.index: out.add_stream_from_template(s) for s in container.streams}
    for packet in container.demux():
        if packet.size and not (packet.stream.type == "video" and packet.is_keyframe):
            packet.stream = streams[packet.stream.index]
            out.mux(packet)
    out.close()
    container.close()

    with pytest.raises(RemuxError, match="no video keyframe"):
        _remux(buffer.getvalue())


def test_the_input_reader_returns_at_most_what_is_asked() -> None:
    reader = recording_hls._QueueReader()
    reader.chunks.put(b"0123456789")
    reader.chunks.put(b"ab")
    reader.chunks.put(None)

    assert [reader.read(4), reader.read(4), reader.read(4), reader.read(-1), reader.read(4)] == [
        b"0123",
        b"4567",
        b"89",
        b"ab",
        b"",
    ]


def test_an_abort_midway_publishes_nothing_more() -> None:
    """Aborted after its first segment: the rest of the input is never published."""
    data = make_ts((Part(320, 240, 7.0),), gop=15)
    published = Published()

    def first_then_abort(segment: Segment) -> None:
        published.segment(segment)
        remuxer.abort()

    remuxer = TsRemuxer(published.init, first_then_abort)
    remuxer.feed(data)
    remuxer.finish()

    result = remuxer.run()

    assert published.order == ["init0", "seg0"]
    # It stopped reading after the keyframe that cut the segment.
    assert result.video_packets == 31


# ── parameter-set IDs ─────────────────────────────────────────────────────────


def _ue(value: int) -> str:
    code = bin(value + 1)[2:]
    return "0" * (len(code) - 1) + code


def _nal(header: bytes, bits: str) -> bytes:
    """A NAL unit from its header and RBSP bits: stop bit, padding, emulation
    prevention after two zero bytes."""
    bits += "1"
    bits += "0" * (-len(bits) % 8)
    rbsp = int(bits, 2).to_bytes(len(bits) // 8, "big")
    out = bytearray()
    zeros = 0
    for byte in rbsp:
        if zeros >= 2 and byte <= 3:
            out.append(3)
            zeros = 0
        out.append(byte)
        zeros = zeros + 1 if byte == 0 else 0
    return header + bytes(out)


def _hevc_sps(sps_id: int, sub_layers: int = 0, *, profile_flags: str = "") -> bytes:
    bits = "0000" + format(sub_layers, "03b") + "1" + "0" * 88 + format(93, "08b")
    flags = profile_flags or "11" * sub_layers
    bits += flags
    if sub_layers:
        bits += "00" * (8 - sub_layers)
    for index in range(sub_layers):
        profile, level = flags[2 * index], flags[2 * index + 1]
        bits += "0" * (88 * int(profile) + 8 * int(level))
    return _nal(bytes([33 << 1, 1]), bits + _ue(sps_id) + _ue(1))


@pytest.mark.parametrize(
    ("unit", "expected"),
    [
        (_nal(bytes([32 << 1, 1]), "0011" + "1" * 12), (32, 3)),
        (_hevc_sps(1), (33, 1)),
        (_hevc_sps(5, sub_layers=2), (33, 5)),
        (_hevc_sps(2, sub_layers=2, profile_flags="1001"), (33, 2)),
        (_nal(bytes([34 << 1, 1]), _ue(7) + _ue(0)), (34, 7)),
    ],
)
def test_hevc_parameter_set_ids_are_read_after_emulation_prevention(
    unit: bytes, expected: tuple[int, int]
) -> None:
    assert recording_hls.parameter_set_id(unit, hevc=True) == expected


@pytest.mark.parametrize(
    ("unit", "expected"),
    [
        (_nal(bytes([0x67]), format(66, "08b") + "0" * 16 + _ue(5) + "1"), (7, 5)),
        (_nal(bytes([0x68]), _ue(4) + _ue(2)), (8, 4)),
    ],
)
def test_h264_parameter_set_ids(unit: bytes, expected: tuple[int, int]) -> None:
    assert recording_hls.parameter_set_id(unit, hevc=False) == expected


def test_h264_sets_are_told_by_the_five_type_bits() -> None:
    """Type 24 (0x18) is no PPS although its low four bits are 8; a start code at the
    very end is no unit."""
    sps = _nal(bytes([0x67]), format(66, "08b") + "0" * 16 + _ue(0) + "1")
    other = _nal(bytes([0x78]), _ue(3))
    data = b"\x00\x00\x01" + sps + b"\x00\x00\x01" + other + b"\x00\x00\x01"

    assert recording_hls.parameter_sets(data, hevc=False) == {(7, 0): sps}


def test_a_frame_that_gives_no_picture_is_a_value_error() -> None:
    """A P-frame without its references decodes to nothing: no format is read."""
    data = make_ts((Part(320, 240, 1.0),))
    container = av.open(io.BytesIO(data), mode="r", format="mpegts")
    frames = [bytes(p) for p in container.demux(container.streams.video[0]) if p.size]
    container.close()
    extradata = recording_hls.annex_b(recording_hls.parameter_sets(frames[0], hevc=False))

    assert recording_hls._decoded_format("h264", extradata, frames[0]).width == 320
    with pytest.raises(ValueError, match="did not decode"):
        recording_hls._decoded_format("h264", extradata, frames[3])


@pytest.mark.parametrize(
    "unit",
    [
        # Cut inside the general profile, inside the sub-layer flags, inside the ue(v).
        bytes([33 << 1, 1]) + b"\x01\x00\x00\x03",
        _hevc_sps(1, sub_layers=2)[:14],
        bytes([34 << 1, 1]) + b"\x00",
    ],
)
def test_a_cut_short_parameter_set_is_a_value_error(unit: bytes) -> None:
    with pytest.raises(ValueError):
        recording_hls.parameter_set_id(unit, hevc=True)


def test_parameter_sets_are_keyed_by_type_and_id_and_unreadable_ones_skipped() -> None:
    vps = _nal(bytes([32 << 1, 1]), "0000" + "1" * 12)
    sps0, sps1 = _hevc_sps(0), _hevc_sps(1)
    pps = _nal(bytes([34 << 1, 1]), _ue(0) + _ue(1))
    broken = bytes([34 << 1, 1]) + b"\x00"
    slice_unit = bytes([20 << 1, 1]) + b"\xaf" * 10
    data = b"".join(b"\x00\x00\x00\x01" + u for u in (sps1, pps, vps, sps0, broken, slice_unit))

    found = recording_hls.parameter_sets(data, hevc=True)

    assert found == {(32, 0): vps, (33, 0): sps0, (33, 1): sps1, (34, 0): pps}
    start = b"\x00\x00\x00\x01"
    assert recording_hls.annex_b(found) == start + vps + start + sps0 + start + sps1 + start + pps


@pytest.mark.parametrize(
    ("profile", "rate", "channels", "expected"),
    [
        ("LC", 16000, 1, "1408"),
        ("LC", 44100, 2, "1210"),
        ("Main", 48000, 2, "0990"),
        (None, 16000, 1, "1408"),
        ("LC", 7000, 1, "17800dac08"),
    ],
)
def test_the_audio_specific_config_follows_the_adts_stream(
    profile: str | None, rate: int, channels: int, expected: str
) -> None:
    assert recording_hls.audio_specific_config(profile, rate, channels).hex() == expected


# ── the playlist ──────────────────────────────────────────────────────────────


def _segment(sequence: int, duration: float = 2.0, init: int = 0, size: int = 10) -> Segment:
    return Segment(sequence, init, duration, bytes(size))


def test_the_playlist_starts_at_the_beginning_and_ends_with_endlist() -> None:
    playlist = HlsPlaylist(max_bytes=1 << 20)
    playlist.add_init(0, b"init")
    for index, duration in enumerate((2.0, 3.2, 0.4)):
        playlist.add_segment(_segment(index, duration))

    assert playlist.render().splitlines() == [
        "#EXTM3U",
        "#EXT-X-VERSION:7",
        "#EXT-X-TARGETDURATION:3",
        "#EXT-X-MEDIA-SEQUENCE:0",
        "#EXT-X-SERVER-CONTROL:HOLD-BACK=86400",
        "#EXT-X-START:TIME-OFFSET=0,PRECISE=YES",
        "#EXT-X-INDEPENDENT-SEGMENTS",
        '#EXT-X-MAP:URI="init0.mp4"',
        "#EXTINF:2.000,",
        "seg0.m4s",
        "#EXTINF:3.200,",
        "seg1.m4s",
        "#EXTINF:0.400,",
        "seg2.m4s",
    ]
    playlist.end()
    assert playlist.render().splitlines()[-1] == "#EXT-X-ENDLIST"
    assert playlist.duration == pytest.approx(5.6)


@pytest.mark.parametrize(
    ("durations", "target"),
    [
        ((), 1),
        ((0.2,), 1),
        ((2.0, 2.0004), 2),
        ((2.4996,), 3),
        ((1.997, 2.003), 2),
        ((1.997, 2.003, 2.6), 3),
        ((1.997, 2.003, 2.6, 0.5), 3),
    ],
)
def test_the_target_duration_is_the_longest_extinf_rounded_to_the_nearest_second(
    durations: tuple[float, ...], target: int
) -> None:
    """RFC 8216 4.3.3.1 bounds each EXTINF rounded to the nearest integer: 2 s keyframes
    with jitter keep 2, an EXTINF of 2.500 (from 2.4996) needs 3, and it is at least 1."""
    playlist = HlsPlaylist(max_bytes=1 << 20)
    for index, duration in enumerate(durations):
        playlist.add_segment(_segment(index, duration))

    assert f"#EXT-X-TARGETDURATION:{target}" in playlist.render().splitlines()


def test_the_target_duration_never_falls_when_a_long_segment_leaves() -> None:
    """The target duration never falls: it stays at the longest segment seen."""
    playlist = HlsPlaylist(max_bytes=100)
    playlist.add_segment(_segment(0, 3.5, size=40))
    playlist.add_segment(_segment(1, 1.5, size=40))
    assert "#EXT-X-TARGETDURATION:4" in playlist.render().splitlines()

    playlist.add_segment(_segment(2, 1.5, size=40))
    playlist.add_segment(_segment(3, 2.0, size=40))

    assert playlist.segment(0) is None
    assert "#EXT-X-TARGETDURATION:4" in playlist.render().splitlines()


def test_a_new_init_is_a_discontinuity_with_its_own_map() -> None:
    playlist = HlsPlaylist(max_bytes=1 << 20)
    playlist.add_init(0, b"a")
    playlist.add_segment(_segment(0))
    playlist.add_segment(_segment(1))
    playlist.add_init(1, b"b")
    playlist.add_segment(_segment(2, init=1))

    lines = playlist.render().splitlines()

    assert lines[lines.index("seg1.m4s") + 1 :] == [
        "#EXT-X-DISCONTINUITY",
        '#EXT-X-MAP:URI="init1.mp4"',
        "#EXTINF:2.000,",
        "seg2.m4s",
    ]
    assert lines.count("#EXT-X-DISCONTINUITY") == 1
    assert not any(line.startswith("#EXT-X-DISCONTINUITY-SEQUENCE") for line in lines)
    assert (playlist.init(0), playlist.init(1), playlist.init(2)) == (b"a", b"b", None)


def test_past_the_memory_cap_the_oldest_segments_leave_and_the_window_slides(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The playlist (never typed EVENT, which forbids removing segments) counts the
    media sequence and the discontinuities before its window, and frees an init no
    listed segment uses."""
    caplog.set_level(logging.DEBUG, logger=recording_hls.__name__)
    playlist = HlsPlaylist(max_bytes=400)
    playlist.add_init(0, bytes(20))
    for sequence in range(3):
        playlist.add_segment(_segment(sequence, size=90))
    playlist.add_init(1, bytes(20))
    # Exactly at the cap: nothing leaves.
    playlist.add_segment(_segment(3, init=1, size=90))
    assert (playlist.segments, playlist.dropped, playlist.held) == (4, 0, 400)

    playlist.add_segment(_segment(4, init=1, size=90))

    assert (playlist.segments, playlist.dropped) == (4, 1)
    assert playlist.held == 400
    assert playlist.peak == 490
    assert playlist.segment(0) is None
    assert playlist.segment(1) == bytes(90)
    assert playlist.segment(5) is None
    lines = playlist.render().splitlines()
    assert "#EXT-X-MEDIA-SEQUENCE:1" in lines
    assert lines.count("#EXT-X-DISCONTINUITY") == 1

    # The window moves past the old init: it is freed and counted in the sequence.
    playlist.add_segment(_segment(5, init=1, size=90))
    playlist.add_segment(_segment(6, init=1, size=90))
    lines = playlist.render().splitlines()
    assert "#EXT-X-DISCONTINUITY-SEQUENCE:1" in lines
    assert "#EXT-X-DISCONTINUITY" not in lines
    assert lines[lines.index("#EXT-X-INDEPENDENT-SEGMENTS") + 1] == '#EXT-X-MAP:URI="init1.mp4"'
    assert playlist.init(0) is None
    assert playlist.held == 20 + 4 * 90
    dropped = [r for r in caplog.records if "oldest segments dropped" in r.getMessage()]
    assert [r.levelno for r in dropped] == [logging.DEBUG]


def test_the_newest_segment_stays_even_past_the_cap() -> None:
    playlist = HlsPlaylist(max_bytes=50)
    playlist.add_segment(_segment(0, size=40))
    playlist.add_segment(_segment(1, size=80))

    assert playlist.segments == 1
    assert playlist.segment(1) == bytes(80)


def test_free_lets_go_of_every_byte() -> None:
    playlist = HlsPlaylist(max_bytes=1 << 20)
    playlist.add_init(0, b"x")
    playlist.add_segment(_segment(0))

    playlist.free()

    assert (playlist.held, playlist.segments, playlist.init(0), playlist.segment(0)) == (
        0,
        0,
        None,
        None,
    )
    assert playlist.peak == 11
