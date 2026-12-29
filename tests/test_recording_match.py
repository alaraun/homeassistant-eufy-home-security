"""The recording of a detection whose push names none (``recording_match.py``).

End to end on the library's loopback ``FakeStation`` as a HomeBase 2: a cloud-push
detection names no recording, ``FakeStation.add_detection_recording`` adds the camera's
row, listed late, running on the host's clock, then settled. The library's re-list
interval and bound are shortened (read at call time), and the settle time the
integration passes is 1.1 s: rows keep whole seconds, so it must exceed 1 s.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

import pytest
from conftest import (
    SYNTHETIC,
    add_entry,
    detection_event,
    set_guard_mode,
    setup_entry,
    wait_until,
)
from eufy_home_security import (
    ClipWriter,
    DetectionType,
    DeviceTimeoutError,
    EufySecurity,
    EufySecurityError,
    FrameCipher,
    HistoryRecord,
    MediaClip,
    PushImage,
    PushMessageType,
    PushPictureSource,
    RecordedEventsCounted,
    RecordNotFoundError,
    SectionCallback,
    SecurityEvent,
    Station,
    UnsupportedError,
)
from eufy_home_security import station as station_module
from eufy_home_security.p2p import session as session_module
from eufy_home_security.testing import FakeStation
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from zones import ZONE_CELLS, ZONE_IDS, one_zone, place_zones  # noqa: F401

from custom_components.eufy_home_security import history, recording_match, recordings
from custom_components.eufy_home_security.const import (
    CONF_CAMERA_IMAGE,
    CONF_EVENT_VIDEOS,
    CONF_REFRESH_KEYFRAME,
    DOMAIN,
    FFMPEG_DECODE_TIMEOUT_SECONDS,
    MATCHED_FRAME_WAIT_SECONDS,
    RECORDING_SYNC_FIRST_DELAY_SECONDS,
    RECORDING_SYNC_INTERVAL_SECONDS,
    TRIGGER_FRAME_TIMEOUT_SECONDS,
    CameraImageMode,
)
from custom_components.eufy_home_security.recording_match import RecordingMatcher
from custom_components.eufy_home_security.snapshots import SnapshotManager

# The library's real values, read at import, before ``short_match`` shortens them.
_REAL_QUIET: Final[float] = vars(recording_match)["RECORDING_QUIET"]
_REAL_RETRY: Final = station_module.RECORDING_MATCH_RETRY
_REAL_GIVE_UP: Final = station_module.RECORDING_MATCH_GIVE_UP

# Home Assistant's zone and the host's are one unless a test sets them apart.
pytestmark = pytest.mark.usefixtures("one_zone")

HOMEBASE_2_SN: Final = "T8010" + SYNTHETIC.station_sn[5:]
OTHER_SN: Final = "T8160P2000099999"
QUIET: Final = 1.1
CLIP_SECONDS: Final = 2.0
VIDEOS_ON: Final = {CONF_EVENT_VIDEOS: True}


@pytest.fixture
async def fake_station(request: pytest.FixtureRequest) -> AsyncIterator[FakeStation]:
    """A started loopback station, a HomeBase 2 unless a test passes another serial."""
    station = FakeStation(serial=getattr(request, "param", HOMEBASE_2_SN))
    set_guard_mode(station, station.guard_mode)
    # A download plays this many frames: the fake's rows count 15 per second.
    station.recording_frames = round(CLIP_SECONDS * 15)
    await station.start()
    yield station
    station.stop()


@pytest.fixture(autouse=True)
def short_match(monkeypatch: pytest.MonkeyPatch) -> None:
    """Re-list every 0.2 s, give up 5 s after a detection, settle 1.1 s after a row's end;
    the fake HomeBase 2 answers no storage query: give that up after 0.1 s."""
    monkeypatch.setattr(station_module, "RECORDING_MATCH_RETRY", 0.2)
    monkeypatch.setattr(station_module, "RECORDING_MATCH_GIVE_UP", 5.0)
    monkeypatch.setattr(recording_match, "RECORDING_QUIET", QUIET)
    monkeypatch.setattr(session_module, "STORAGE_TIMEOUT", 0.1)
    monkeypatch.setattr(session_module, "SD_INFO_TIMEOUT", 0.1)


# Before now, a clip of ``CLIP_SECONDS`` is still running: its wait always has to sleep.
_RUNNING: Final = -1.0
# After now: not listed yet, and its wait stays open for 3 s, enough for a live capture.
_AHEAD: Final = 1.0
# Long enough before now to be settled: for the tests whose ``_Gates`` hold the waits.
_SETTLED: Final = -4.0


def _start(seconds_ahead: float = _RUNNING) -> datetime:
    """A whole second ``seconds_ahead`` from now: rows keep no fractions."""
    return datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=seconds_ahead)


def _push(
    at: datetime,
    *,
    session_id: str = "session-1",
    station_sn: str = HOMEBASE_2_SN,
    cipher: FrameCipher | None = None,
    **fields: Any,
) -> SecurityEvent:
    """A HomeBase 2 cloud push of a motion detection at ``at``, naming no recording
    (``cipher`` set: the same detection as a P2P frame)."""
    return detection_event(
        DetectionType.MOTION,
        t_ms=round(at.timestamp() * 1000),
        station_sn=station_sn,
        msg_type=PushMessageType.SECURITY,
        cipher=cipher,
        session_id=session_id,
        **fields,
    )


async def _set_up(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    options: dict[str, Any],
    hass_storage: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """Set up an entry; with ``hass_storage`` event videos were switched on an hour ago."""
    seed_warm_cache()
    entry = add_entry(hass, options=options)
    if hass_storage is not None:
        key = recordings.store_key(entry.entry_id)
        since = (dt_util.utcnow() - timedelta(hours=1)).isoformat()
        hass_storage[key] = {
            "version": 1,
            "minor_version": 2,
            "key": key,
            "data": {"records": {}, "since": since},
        }
    assert await setup_entry(hass, entry)
    return entry


def _snapshots(entry: MockConfigEntry) -> SnapshotManager:
    manager = entry.runtime_data.snapshots
    assert manager is not None
    return manager


def _matcher(entry: MockConfigEntry) -> RecordingMatcher:
    matcher = entry.runtime_data.recording_matches
    assert matcher is not None
    return matcher


def _count_frames(monkeypatch: pytest.MonkeyPatch) -> list[int | None]:
    """Record the record id of every trigger frame the station is asked for."""
    calls: list[int | None] = []
    real = Station.async_event_trigger_frame

    async def counting(self: Station, event: SecurityEvent, **kwargs: Any) -> bytes:
        calls.append(event.record_id)
        return await real(self, event, **kwargs)

    monkeypatch.setattr(Station, "async_event_trigger_frame", counting)
    return calls


def _count_thumbnails(monkeypatch: pytest.MonkeyPatch) -> list[int | None]:
    """Record the record id of every detection thumbnail the station is asked for."""
    calls: list[int | None] = []
    real = Station.async_event_thumbnail

    async def counting(self: Station, event: SecurityEvent, **kwargs: Any) -> Any:
        calls.append(event.record_id)
        return await real(self, event, **kwargs)

    monkeypatch.setattr(Station, "async_event_thumbnail", counting)
    return calls


def _fake_push_pictures(monkeypatch: pytest.MonkeyPatch) -> list[PushPictureSource]:
    """Answer every push picture fetch with a JPEG; returns the sources asked for."""
    asked: list[PushPictureSource] = []

    async def fetch(
        self: EufySecurity, event: SecurityEvent, source: PushPictureSource | None = None
    ) -> PushImage:
        assert source is not None
        asked.append(source)
        return PushImage(
            source=source,
            device_sn=event.device_sn,
            data=b"\xff\xd8PUSH-PICTURE\xff\xd9",
            content_type="image/jpeg",
        )

    monkeypatch.setattr(EufySecurity, "async_push_image", fetch)
    return asked


class _Gates:
    """Hold each detection's wait once the library has answered it, until released, so
    a test decides the order in which the waits finish (keyed by push session id)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.answered: set[str] = set()
        # Per session id, what the released wait gives instead of the library's answer:
        # None (nothing matched) or an error it raises.
        self.instead: dict[str, Exception | None] = {}
        self._gates: dict[str, asyncio.Event] = {}
        real = Station.async_wait_recording_for_detection

        async def gated(
            station: Station, event: SecurityEvent, **kwargs: Any
        ) -> HistoryRecord | None:
            record = await real(station, event, **kwargs)
            name = event.session_id or ""
            self.answered.add(name)
            await self._gate(name).wait()
            if name in self.instead:
                if (error := self.instead[name]) is not None:
                    raise error
                return None
            return record

        monkeypatch.setattr(Station, "async_wait_recording_for_detection", gated)

    def _gate(self, name: str) -> asyncio.Event:
        return self._gates.setdefault(name, asyncio.Event())

    def release(self, *names: str) -> None:
        for name in names:
            self._gate(name).set()


async def _finish_in_order(entry: MockConfigEntry, gates: _Gates, order: tuple[str, ...]) -> None:
    """Let the held waits finish one by one in ``order``, each handled to the end."""
    matcher = _matcher(entry)
    snapshots = _snapshots(entry)
    await wait_until(lambda: gates.answered >= set(order), timeout=8)
    for count, name in enumerate(order, 1):
        gates.release(name)
        await wait_until(
            lambda count=count: matcher.waiting == len(order) - count and not snapshots.busy
        )


def _count_downloads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record the id of every recording the station is asked to download."""
    calls: list[int] = []
    real = Station.async_download_recording

    async def counting(
        self: Station,
        record: HistoryRecord,
        write: ClipWriter,
        *,
        wait: bool = True,
        on_section: SectionCallback | None = None,
    ) -> MediaClip:
        calls.append(record.record_id)
        return await real(self, record, write, wait=wait, on_section=on_section)

    monkeypatch.setattr(Station, "async_download_recording", counting)
    return calls


async def _settled(hass: HomeAssistant, entry: MockConfigEntry, timeout: float = 8.0) -> None:
    """Wait until every detection's wait, the stills worker and the copy are done."""
    matcher = _matcher(entry)
    snapshots = _snapshots(entry)
    recordings = entry.runtime_data.recordings
    await wait_until(
        lambda: (
            matcher.waiting == 0
            and not snapshots.busy
            and (recordings is None or not recordings.busy)
        ),
        timeout=timeout,
    )
    await hass.async_block_till_done()


def _videos(hass: HomeAssistant) -> list[Path]:
    root = history.history_dir(hass)
    return sorted(root.rglob("*.mp4")) if root.is_dir() else []


def _stills(hass: HomeAssistant) -> list[Path]:
    root = history.history_dir(hass)
    return sorted(root.rglob("*.jpg")) if root.is_dir() else []


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_homebase_2_detection_shows_its_trigger_frame_and_copies_its_clip_once(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not listed, running, settled: then the trigger frame of that row is shown at the
    detection's time and its clip is copied beside the still, once."""
    frames = _count_frames(monkeypatch)
    thumbnails = _count_thumbnails(monkeypatch)
    downloads = _count_downloads(monkeypatch)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    started = _start(_AHEAD)
    record_id = fake_station.add_detection_recording(
        SYNTHETIC.camera_sn, started, CLIP_SECONDS, listed_after=0.5
    )

    entry.runtime_data.router.handle(_push(started))
    assert _matcher(entry).waiting == 1
    await _settled(hass, entry)

    assert datetime.now(UTC) >= started + timedelta(seconds=CLIP_SECONDS + QUIET)
    snapshots = _snapshots(entry)
    assert snapshots.source_for(SYNTHETIC.camera_sn) == "trigger_frame"
    assert snapshots.event_time_for(SYNTHETIC.camera_sn) == round(started.timestamp() * 1000)
    assert frames == [record_id]
    assert thumbnails == []  # no thumbnail step: a HomeBase 2 row's still cannot be looked up
    assert downloads == [record_id]
    (still,) = _stills(hass)
    (video,) = _videos(hass)
    assert video.stem == still.stem
    manager = entry.runtime_data.recordings
    assert manager is not None
    stats = manager.stats(HOMEBASE_2_SN)
    assert stats is not None
    assert stats["stored"] == 1
    await _unload(hass, entry)


async def test_two_detections_inside_one_clip_get_one_trigger_frame_and_one_copy(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second detection of the camera a second into the same clip is matched to the
    same row: the row's frame is fetched once and its clip copied once."""
    frames = _count_frames(monkeypatch)
    downloads = _count_downloads(monkeypatch)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    started = _start()
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started))
    entry.runtime_data.router.handle(_push(started + timedelta(seconds=1), session_id="session-2"))
    assert _matcher(entry).waiting == 2
    await _settled(hass, entry)
    assert frames == [record_id]
    # A third, whose push comes after the frame is shown and is newer than it.
    entry.runtime_data.router.handle(
        _push(started + timedelta(milliseconds=1500), session_id="session-3")
    )
    await _settled(hass, entry)

    assert frames == [record_id]
    assert downloads == [record_id]
    assert len(_videos(hass)) == 1
    assert _snapshots(entry).source_for(SYNTHETIC.camera_sn) == "trigger_frame"
    await _unload(hass, entry)


async def test_no_row_of_the_camera_in_the_window_shows_and_copies_nothing(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Another camera's row at the detection's time and the camera's own clip from a
    minute before: the wait ends empty at the bound, with one DEBUG line."""
    monkeypatch.setattr(station_module, "RECORDING_MATCH_GIVE_UP", 1.5)
    frames = _count_frames(monkeypatch)
    downloads = _count_downloads(monkeypatch)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    started = _start(0)
    fake_station.add_detection_recording(OTHER_SN, started, CLIP_SECONDS)
    fake_station.add_detection_recording(
        SYNTHETIC.camera_sn, started - timedelta(seconds=60), CLIP_SECONDS
    )
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    entry.runtime_data.router.handle(_push(started))
    await _settled(hass, entry)

    assert datetime.now(UTC) >= started + timedelta(seconds=1.5)
    assert frames == []
    assert downloads == []
    assert _snapshots(entry).image_for(SYNTHETIC.camera_sn) is None
    assert _videos(hass) == []
    assert "none matched by the bound" in caplog.text
    await _unload(hass, entry)


async def test_a_press_after_the_push_is_not_replaced_by_the_late_trigger_frame(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The detection's place in the camera's order is taken when its push arrives: a
    Capture live image press after it outranks the frame that comes once the clip has
    settled, so the frame is not even fetched."""
    frames = _count_frames(monkeypatch)
    entry = await _set_up(hass, seed_warm_cache, {})
    snapshots = _snapshots(entry)
    station = entry.runtime_data.coordinators[HOMEBASE_2_SN].station
    started = _start(_AHEAD)
    fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started))
    snapshots.async_request_capture(station, SYNTHETIC.camera_sn)
    await wait_until(lambda: snapshots.source_for(SYNTHETIC.camera_sn) == "live")
    assert _matcher(entry).waiting == 1
    await _settled(hass, entry)

    assert snapshots.source_for(SYNTHETIC.camera_sn) == "live"
    assert frames == []
    await _unload(hass, entry)


async def test_a_press_before_the_push_is_replaced_by_its_trigger_frame(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A press made before the detection's push ranks below it: the frame replaces it."""
    entry = await _set_up(hass, seed_warm_cache, {})
    snapshots = _snapshots(entry)
    station = entry.runtime_data.coordinators[HOMEBASE_2_SN].station
    snapshots.async_request_capture(station, SYNTHETIC.camera_sn)
    await wait_until(lambda: snapshots.source_for(SYNTHETIC.camera_sn) == "live")
    started = _start()
    fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started))
    await _settled(hass, entry)

    assert snapshots.source_for(SYNTHETIC.camera_sn) == "trigger_frame"
    await _unload(hass, entry)


@pytest.mark.parametrize("mode", [CameraImageMode.HD, CameraImageMode.HD_ONLY])
async def test_with_event_videos_off_the_trigger_frame_shows_and_nothing_is_copied(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    mode: CameraImageMode,
) -> None:
    """hd and hd_only both show the matched recording's trigger frame; no copy."""
    downloads = _count_downloads(monkeypatch)
    entry = await _set_up(hass, seed_warm_cache, {CONF_CAMERA_IMAGE: mode.value})
    assert entry.runtime_data.recordings is None
    started = _start()
    fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started))
    await _settled(hass, entry)

    assert _snapshots(entry).source_for(SYNTHETIC.camera_sn) == "trigger_frame"
    assert downloads == []
    assert _videos(hass) == []
    await _unload(hass, entry)


async def test_thumbnail_mode_with_event_videos_off_looks_for_nothing(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """No trigger frame in thumbnail mode and no copy: no wait, no history query."""
    entry = await _set_up(
        hass, seed_warm_cache, {CONF_CAMERA_IMAGE: CameraImageMode.THUMBNAIL.value}
    )
    started = _start()
    fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started))

    assert _matcher(entry).waiting == 0
    await hass.async_block_till_done()
    assert fake_station.history_queries == []
    assert _snapshots(entry).image_for(SYNTHETIC.camera_sn) is None
    await _unload(hass, entry)


async def test_thumbnail_mode_with_event_videos_on_copies_the_clip_without_a_frame(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Thumbnail mode shows no trigger frame; the clip is still copied, named by its start."""
    frames = _count_frames(monkeypatch)
    downloads = _count_downloads(monkeypatch)
    entry = await _set_up(
        hass,
        seed_warm_cache,
        {CONF_CAMERA_IMAGE: CameraImageMode.THUMBNAIL.value, **VIDEOS_ON},
    )
    started = _start()
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started))
    await _settled(hass, entry)

    assert frames == []
    assert _snapshots(entry).image_for(SYNTHETIC.camera_sn) is None
    assert downloads == [record_id]
    (video,) = _videos(hass)
    assert video.stem.endswith("_event")
    await _unload(hass, entry)


async def test_a_recording_a_pass_stored_already_is_not_copied_again(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A detection matched to a row the recording sync stored before gets its frame, and
    the copy finds the row stored: one download in all."""
    downloads = _count_downloads(monkeypatch)
    started = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON, hass_storage)
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=RECORDING_SYNC_FIRST_DELAY_SECONDS + 1)
    )
    await hass.async_block_till_done()
    await wait_until(lambda: downloads == [record_id])
    await _settled(hass, entry)

    entry.runtime_data.router.handle(_push(started))
    await _settled(hass, entry)

    assert _snapshots(entry).source_for(SYNTHETIC.camera_sn) == "trigger_frame"
    assert downloads == [record_id]
    assert len(_videos(hass)) == 1
    await _unload(hass, entry)


async def test_a_push_picture_is_replaced_by_the_matched_recordings_trigger_frame(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A push naming a picture shows it at once; its recording is still looked for, and
    its trigger frame replaces the picture once the clip has settled."""
    asked = _fake_push_pictures(monkeypatch)
    entry = await _set_up(hass, seed_warm_cache, {})
    snapshots = _snapshots(entry)
    started = _start()
    fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started, pic_url="https://picture.example/event.jpg"))
    await wait_until(lambda: snapshots.source_for(SYNTHETIC.camera_sn) == "push_picture")
    await _settled(hass, entry)

    assert asked == [PushPictureSource.PIC_URL]
    assert snapshots.source_for(SYNTHETIC.camera_sn) == "trigger_frame"
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("outcome", "line"),
    [
        (None, "none matched by the bound"),
        (DeviceTimeoutError("no reply"), "no listing answered by the bound (DeviceTimeoutError)"),
        (UnsupportedError("no camera"), "not looked up (UnsupportedError)"),
        (RecordNotFoundError("another camera"), "not looked up (RecordNotFoundError)"),
    ],
    ids=["none", "communication", "unsupported", "record_not_found"],
)
async def test_a_wait_without_a_recording_is_one_debug_line(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    outcome: EufySecurityError | None,
    line: str,
) -> None:
    """Nothing found, no listing answered, or an event the library cannot match: one
    DEBUG line, no warning, no repair issue, no image."""

    async def wait(self: Station, event: SecurityEvent, **kwargs: Any) -> HistoryRecord | None:
        if outcome is not None:
            raise outcome
        return None

    monkeypatch.setattr(Station, "async_wait_recording_for_detection", wait)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    issues = set(ir.async_get(hass).issues)
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")
    caplog.clear()

    entry.runtime_data.router.handle(_push(_start(0)))
    await _settled(hass, entry)

    ours = [r for r in caplog.records if r.name.startswith("custom_components.eufy_home_security")]
    assert [r.levelno for r in ours if r.levelno >= logging.INFO] == []
    assert sum(line in r.getMessage() for r in ours) == 1
    assert set(ir.async_get(hass).issues) == issues
    assert _snapshots(entry).image_for(SYNTHETIC.camera_sn) is None
    await _unload(hass, entry)


async def test_an_unexpected_error_of_a_wait_is_logged_once(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An error the library does not document ends the wait with one logged traceback."""

    async def wait(self: Station, event: SecurityEvent, **kwargs: Any) -> HistoryRecord | None:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(Station, "async_wait_recording_for_detection", wait)
    entry = await _set_up(hass, seed_warm_cache, {})

    entry.runtime_data.router.handle(_push(_start(0)))
    await _settled(hass, entry)

    errors = [r for r in caplog.records if r.levelno >= logging.ERROR and r.exc_info]
    assert [r.name for r in errors] == ["custom_components.eufy_home_security.recording_match"]
    await _unload(hass, entry)


async def test_unload_during_a_wait_cancels_it_quietly(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A wait still listing at unload is cancelled with the entry: no task outlives it,
    nothing is logged above DEBUG, and the loop's exception handler sees nothing."""
    monkeypatch.setattr(station_module, "RECORDING_MATCH_GIVE_UP", 60.0)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    matcher = _matcher(entry)
    seen: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _loop, context: seen.append(context))
    try:
        entry.runtime_data.router.handle(_push(_start(0)))
        (task,) = matcher._tasks
        await wait_until(lambda: len(fake_station.history_queries) >= 2)
        caplog.clear()

        await _unload(hass, entry)

        assert task.cancelled()
        assert matcher.waiting == 0
        for _ in range(3):
            await asyncio.sleep(0)
        ours = [
            context
            for context in seen
            if context.get("task") is task
            or isinstance(context.get("exception"), asyncio.CancelledError)
        ]
        assert ours == [], seen
    finally:
        loop.set_exception_handler(None)
    # All but asyncio's slow-callback warning (a loaded runner) and the storage poll's known
    # failure: the fake HomeBase 2 answers no storage query, and that poll may log at any time.
    loud = [
        r.getMessage()
        for r in caplog.records
        if r.levelno >= logging.WARNING
        and not (r.name == "asyncio" and r.getMessage().startswith("Executing "))
        and not (
            r.name == "custom_components.eufy_home_security.storage"
            and r.getMessage().startswith("Error fetching")
        )
    ]
    assert loud == []


@pytest.mark.parametrize("fake_station", [SYNTHETIC.station_sn], indirect=True)
async def test_a_homebase_3_detection_naming_no_recording_is_not_matched(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A HomeBase 3 sends its catalogued cameras' detections over P2P with the recording
    named: a cloud push of one naming none starts no wait and lists nothing."""
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    event = _push(_start(0), station_sn=SYNTHETIC.station_sn)
    assert not station.needs_recording_match(event)

    entry.runtime_data.router.handle(event)

    assert _matcher(entry).waiting == 0
    await hass.async_block_till_done()
    assert fake_station.history_queries == []
    await _unload(hass, entry)


async def test_a_matched_frames_waiter_is_released_when_replaced_or_at_unload(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """While the camera's worker is busy, a waiting matched frame that a newer detection
    replaces, and one still waiting at unload, both release their waiter: the copy after
    the frame never hangs."""
    held = asyncio.Event()
    entered = asyncio.Event()

    async def held_frame(self: Station, event: SecurityEvent, **kwargs: Any) -> bytes:
        entered.set()
        await held.wait()
        raise DeviceTimeoutError("held")

    monkeypatch.setattr(Station, "async_event_trigger_frame", held_frame)
    entry = await _set_up(hass, seed_warm_cache, {})
    snapshots = _snapshots(entry)
    station = entry.runtime_data.coordinators[HOMEBASE_2_SN].station
    now = _start(0)

    def named(seconds: int, session_id: str) -> SecurityEvent:
        return _push(
            now + timedelta(seconds=seconds),
            session_id=session_id,
            record_id=90000 + seconds,
            video_path=f"/media/mmcblk0p1/Camera00/2026010112000{seconds}.dat",
        )

    def slot() -> int:
        taken = snapshots.async_hold_slot(SYNTHETIC.camera_sn)
        assert taken is not None
        return taken

    first = snapshots.async_request_matched_frame(station, named(0, "a"), slot())
    await asyncio.wait_for(entered.wait(), 5)
    replaced = snapshots.async_request_matched_frame(station, named(1, "b"), slot())
    assert not replaced.done()
    snapshots.async_request_event(station, named(2, "c"))
    assert replaced.done()
    waiting = snapshots.async_request_matched_frame(station, named(3, "d"), slot())
    assert not waiting.done()

    await _unload(hass, entry)
    held.set()
    assert first.done()
    assert waiting.done()


async def test_a_pass_asked_during_a_matched_copy_runs_after_it(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 15-minute tick while a matched clip downloads is not lost: one pass follows
    the copy, and it copies nothing again."""
    released = asyncio.Event()
    started_download = asyncio.Event()
    calls: list[int] = []
    real = Station.async_download_recording

    async def slow(
        self: Station,
        record: HistoryRecord,
        write: ClipWriter,
        *,
        wait: bool = True,
        on_section: SectionCallback | None = None,
    ) -> MediaClip:
        calls.append(record.record_id)
        started_download.set()
        await released.wait()
        return await real(self, record, write, wait=wait, on_section=on_section)

    monkeypatch.setattr(Station, "async_download_recording", slow)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    manager = entry.runtime_data.recordings
    assert manager is not None
    started = _start()
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started))
    await asyncio.wait_for(started_download.wait(), 8)
    before = manager.stats(HOMEBASE_2_SN)
    assert before is not None
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=RECORDING_SYNC_INTERVAL_SECONDS + 1)
    )
    await hass.async_block_till_done()
    released.set()
    await _settled(hass, entry)

    after = manager.stats(HOMEBASE_2_SN)
    assert after is not None
    assert after["passes"] == before["passes"] + 1
    assert calls == [record_id]
    await _unload(hass, entry)


async def test_the_15_minute_pass_after_a_matched_copy_copies_nothing_again(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A clip copied for its detection is stored for the sync too: its catch-up pass,
    which reads the row as settled, lists it and downloads nothing."""
    downloads = _count_downloads(monkeypatch)
    started = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON, hass_storage)
    manager = entry.runtime_data.recordings
    assert manager is not None

    entry.runtime_data.router.handle(_push(started))
    await _settled(hass, entry)
    assert downloads == [record_id]
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=RECORDING_SYNC_INTERVAL_SECONDS + 1)
    )
    await hass.async_block_till_done()
    await wait_until(lambda: (manager.stats(HOMEBASE_2_SN) or {}).get("passes", 0) >= 1)
    await _settled(hass, entry)

    assert downloads == [record_id]
    assert len(_videos(hass)) == 1
    await _unload(hass, entry)


async def test_an_older_detection_whose_frame_is_not_shown_still_gets_its_copy(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A newer detection's frame is shown first; the older one's matched frame is
    refused as older, and its own recording is still copied."""
    frames = _count_frames(monkeypatch)
    downloads = _count_downloads(monkeypatch)
    now = datetime.now(UTC).replace(microsecond=0)
    older = fake_station.add_detection_recording(
        SYNTHETIC.camera_sn, now - timedelta(seconds=60), CLIP_SECONDS
    )
    newer = fake_station.add_detection_recording(
        SYNTHETIC.camera_sn, now - timedelta(seconds=40), CLIP_SECONDS
    )
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON, hass_storage)

    entry.runtime_data.router.handle(_push(now - timedelta(seconds=40), session_id="newer"))
    await _settled(hass, entry)
    entry.runtime_data.router.handle(_push(now - timedelta(seconds=60), session_id="older"))
    await _settled(hass, entry)

    assert frames == [newer]
    assert sorted(downloads) == sorted([newer, older])
    assert _snapshots(entry).event_time_for(SYNTHETIC.camera_sn) == round(
        (now - timedelta(seconds=40)).timestamp() * 1000
    )
    await _unload(hass, entry)


ORDERS: Final = [("d1", "d2"), ("d2", "d1")]


@pytest.mark.parametrize("order", ORDERS, ids=["d1_first", "d2_first"])
async def test_a_later_detection_with_a_picture_in_the_clip_ends_on_the_trigger_frame(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    order: tuple[str, str],
) -> None:
    """D1 names no picture, D2 a second later in the same clip names one and shows it:
    whichever wait finishes first, the clip's trigger frame ends up shown at the newest
    detection (D2), fetched once, and the clip is copied once."""
    _fake_push_pictures(monkeypatch)
    gates = _Gates(monkeypatch)
    frames = _count_frames(monkeypatch)
    downloads = _count_downloads(monkeypatch)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    snapshots = _snapshots(entry)
    started = _start(_SETTLED)
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)
    second = started + timedelta(seconds=1)

    entry.runtime_data.router.handle(_push(started, session_id="d1"))
    entry.runtime_data.router.handle(
        _push(second, session_id="d2", pic_url="https://picture.example/event.jpg")
    )
    await wait_until(lambda: snapshots.source_for(SYNTHETIC.camera_sn) == "push_picture")
    await _finish_in_order(entry, gates, order)
    await _settled(hass, entry)

    assert snapshots.source_for(SYNTHETIC.camera_sn) == "trigger_frame"
    assert snapshots.event_time_for(SYNTHETIC.camera_sn) == round(second.timestamp() * 1000)
    assert frames == [record_id]
    assert downloads == [record_id]
    await _unload(hass, entry)


@pytest.mark.parametrize("order", ORDERS, ids=["d1_first", "d2_first"])
async def test_a_press_between_two_detections_of_one_clip_is_replaced_by_its_frame(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    order: tuple[str, str],
) -> None:
    """D1, a press, then D2 in the same clip: D2 came after the press, so the clip's frame
    replaces the pressed image whichever wait finishes first, fetched once."""
    gates = _Gates(monkeypatch)
    frames = _count_frames(monkeypatch)
    entry = await _set_up(hass, seed_warm_cache, {})
    snapshots = _snapshots(entry)
    station = entry.runtime_data.coordinators[HOMEBASE_2_SN].station
    started = _start(_SETTLED)
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started, session_id="d1"))
    snapshots.async_request_capture(station, SYNTHETIC.camera_sn)
    await wait_until(lambda: snapshots.source_for(SYNTHETIC.camera_sn) == "live")
    entry.runtime_data.router.handle(_push(started + timedelta(seconds=1), session_id="d2"))
    await _finish_in_order(entry, gates, order)
    await _settled(hass, entry)

    assert snapshots.source_for(SYNTHETIC.camera_sn) == "trigger_frame"
    assert frames == [record_id]
    await _unload(hass, entry)


async def test_two_waits_of_one_clip_finishing_together_fetch_its_frame_once(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both waits of one clip return in the same loop turn: one frame fetch, one copy."""
    gates = _Gates(monkeypatch)
    frames = _count_frames(monkeypatch)
    downloads = _count_downloads(monkeypatch)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    started = _start(_SETTLED)
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started, session_id="d1"))
    entry.runtime_data.router.handle(_push(started + timedelta(seconds=1), session_id="d2"))
    await wait_until(lambda: gates.answered >= {"d1", "d2"}, timeout=8)
    gates.release("d1", "d2")
    await _settled(hass, entry)

    assert _snapshots(entry).source_for(SYNTHETIC.camera_sn) == "trigger_frame"
    assert frames == [record_id]
    assert downloads == [record_id]
    await _unload(hass, entry)


async def test_an_enriching_copy_of_a_waiting_detection_starts_no_second_wait(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later copy of the same occurrence (same session) takes no slot of its own: a press
    made between the push and the copy stays shown, and only one wait runs."""
    frames = _count_frames(monkeypatch)
    entry = await _set_up(hass, seed_warm_cache, {})
    snapshots = _snapshots(entry)
    station = entry.runtime_data.coordinators[HOMEBASE_2_SN].station
    started = _start(_AHEAD)
    fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started, session_id="d1"))
    snapshots.async_request_capture(station, SYNTHETIC.camera_sn)
    await wait_until(lambda: snapshots.source_for(SYNTHETIC.camera_sn) == "live")
    copy = _push(started, session_id="d1", enriches=True)
    assert copy.dedupe_key == _push(started, session_id="d1").dedupe_key
    entry.runtime_data.router.handle(copy)

    assert _matcher(entry).waiting == 1
    await _settled(hass, entry)
    assert snapshots.source_for(SYNTHETIC.camera_sn) == "live"
    assert frames == []
    await _unload(hass, entry)


async def test_an_unauthenticated_lan_frame_starts_no_wait(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A detection under the static ECB key, which anyone on the LAN can forge, lists no
    recordings and takes no slot; the same occurrence by cloud push after it still does."""
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    started = _start(0)
    forged = _push(started, cipher=FrameCipher.ECB)
    genuine = _push(started)
    assert not forged.authenticated
    assert forged.dedupe_key == genuine.dedupe_key

    entry.runtime_data.router.handle(forged)
    assert _matcher(entry).waiting == 0
    entry.runtime_data.router.handle(genuine)
    assert _matcher(entry).waiting == 1
    await _unload(hass, entry)


async def test_a_frame_held_past_its_bound_does_not_hold_the_copy(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A stills worker that does not get to the frame within the bound: the clip is
    copied anyway, with one DEBUG line."""
    monkeypatch.setattr(recording_match, "MATCHED_FRAME_WAIT_SECONDS", 0.2)
    held = asyncio.Event()

    async def held_frame(self: Station, event: SecurityEvent, **kwargs: Any) -> bytes:
        await held.wait()
        raise DeviceTimeoutError("held")

    monkeypatch.setattr(Station, "async_event_trigger_frame", held_frame)
    downloads = _count_downloads(monkeypatch)
    started = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON, hass_storage)
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    entry.runtime_data.router.handle(_push(started))
    await wait_until(lambda: downloads == [record_id], timeout=8)
    held.set()
    await _settled(hass, entry)

    assert "trigger frame not done within" in caplog.text
    assert len(_videos(hass)) == 1
    await _unload(hass, entry)


async def test_a_match_during_a_running_copy_waits_for_it(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second recording matched while the station's copy runs is downloaded after it:
    one download per station at a time."""
    released = asyncio.Event()
    active: list[int] = []
    most = [0]
    calls: list[int] = []
    real = Station.async_download_recording

    async def held(
        self: Station,
        record: HistoryRecord,
        write: ClipWriter,
        *,
        wait: bool = True,
        on_section: SectionCallback | None = None,
    ) -> MediaClip:
        calls.append(record.record_id)
        active.append(record.record_id)
        most[0] = max(most[0], len(active))
        try:
            await released.wait()
            return await real(self, record, write, wait=wait, on_section=on_section)
        finally:
            active.remove(record.record_id)

    monkeypatch.setattr(Station, "async_download_recording", held)
    now = datetime.now(UTC).replace(microsecond=0)
    older = fake_station.add_detection_recording(
        SYNTHETIC.camera_sn, now - timedelta(seconds=60), CLIP_SECONDS
    )
    newer = fake_station.add_detection_recording(
        SYNTHETIC.camera_sn, now - timedelta(seconds=40), CLIP_SECONDS
    )
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON, hass_storage)

    entry.runtime_data.router.handle(_push(now - timedelta(seconds=60), session_id="older"))
    await wait_until(lambda: calls == [older], timeout=8)
    entry.runtime_data.router.handle(_push(now - timedelta(seconds=40), session_id="newer"))
    await wait_until(lambda: _matcher(entry).waiting == 0, timeout=8)
    await hass.async_block_till_done()
    released.set()
    await _settled(hass, entry)

    assert calls == [older, newer]
    assert most[0] == 1
    assert len(_videos(hass)) == 2
    await _unload(hass, entry)


async def test_a_later_detection_behind_a_held_frame_of_its_recording_goes_on(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D2's wait finds D1's frame request of the same clip still held past the bound: it
    stops waiting for it and goes on, and the clip is copied once."""
    monkeypatch.setattr(recording_match, "MATCHED_FRAME_WAIT_SECONDS", 0.2)
    held = asyncio.Event()
    entered = asyncio.Event()

    async def held_frame(self: Station, event: SecurityEvent, **kwargs: Any) -> bytes:
        entered.set()
        await held.wait()
        raise DeviceTimeoutError("held")

    monkeypatch.setattr(Station, "async_event_trigger_frame", held_frame)
    gates = _Gates(monkeypatch)
    downloads = _count_downloads(monkeypatch)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    matcher = _matcher(entry)
    started = _start(_SETTLED)
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started, session_id="d1"))
    entry.runtime_data.router.handle(_push(started + timedelta(seconds=1), session_id="d2"))
    await wait_until(lambda: gates.answered >= {"d1", "d2"}, timeout=8)
    gates.release("d1")
    await asyncio.wait_for(entered.wait(), 5)
    gates.release("d2")
    await wait_until(lambda: matcher.waiting == 0, timeout=3)
    assert not held.is_set()

    held.set()
    await _settled(hass, entry)
    assert downloads == [record_id]
    await _unload(hass, entry)


async def test_a_second_detection_does_not_retry_a_failed_copy_of_its_recording_at_once(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The copy is asked once per recording: when the first detection's copy failed, the
    second detection of the same clip leaves the retry to the recording sync's passes."""
    gates = _Gates(monkeypatch)
    calls: list[int] = []

    async def failing(
        self: Station,
        record: HistoryRecord,
        write: ClipWriter,
        *,
        wait: bool = True,
        on_section: SectionCallback | None = None,
    ) -> MediaClip:
        calls.append(record.record_id)
        raise DeviceTimeoutError("no reply")

    monkeypatch.setattr(Station, "async_download_recording", failing)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    manager = entry.runtime_data.recordings
    assert manager is not None
    started = _start(_SETTLED)
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started, session_id="d1"))
    entry.runtime_data.router.handle(_push(started + timedelta(seconds=1), session_id="d2"))
    await wait_until(lambda: gates.answered >= {"d1", "d2"}, timeout=8)
    gates.release("d1")
    await wait_until(lambda: calls == [record_id] and not manager.busy)
    gates.release("d2")
    await _settled(hass, entry)

    assert calls == [record_id]
    stats = manager.stats(HOMEBASE_2_SN)
    assert stats is not None
    assert (stats["failed"], stats["retrying"]) == (1, 1)
    await _unload(hass, entry)


def test_the_copy_waits_for_the_whole_frame_job() -> None:
    """The copy's wait for its frame covers the frame fetch's and the decode's caps, so a
    frame that lands within them names the video (the tests patch the bound short)."""
    assert (
        MATCHED_FRAME_WAIT_SECONDS >= TRIGGER_FRAME_TIMEOUT_SECONDS + FFMPEG_DECODE_TIMEOUT_SECONDS
    )


def test_the_real_waits_cover_the_longest_clip() -> None:
    """The settle time passed on is the library's, longer than one re-list, and the bound
    covers the longest clip the eufy app offers (120 s), its settle time and one more
    re-list (the tests patch all three short)."""
    assert _REAL_QUIET == station_module.RECORDING_QUIET
    assert 0 < _REAL_RETRY < _REAL_QUIET
    assert 120 + _REAL_QUIET + _REAL_RETRY <= _REAL_GIVE_UP


@pytest.mark.parametrize("order", ORDERS, ids=["d1_first", "d2_first"])
async def test_the_clip_of_two_detections_is_named_after_the_frame_shown(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    order: tuple[str, str],
) -> None:
    """D1 plain, D2 a second later with a picture, event videos on: when D1's frame is
    refused (D2's picture is newer) its copy waits for D2's wait, so the video pairs with
    the still of the frame shown, in either finish order; one download."""
    _fake_push_pictures(monkeypatch)
    gates = _Gates(monkeypatch)
    downloads = _count_downloads(monkeypatch)
    entry = await _set_up(hass, seed_warm_cache, VIDEOS_ON)
    snapshots = _snapshots(entry)
    started = _start(_SETTLED)
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    entry.runtime_data.router.handle(_push(started, session_id="d1"))
    entry.runtime_data.router.handle(
        _push(
            started + timedelta(seconds=1),
            session_id="d2",
            pic_url="https://picture.example/event.jpg",
        )
    )
    await wait_until(lambda: snapshots.source_for(SYNTHETIC.camera_sn) == "push_picture")
    await _finish_in_order(entry, gates, order)
    await _settled(hass, entry)

    assert snapshots.source_for(SYNTHETIC.camera_sn) == "trigger_frame"
    assert downloads == [record_id]
    (video,) = _videos(hass)
    frame_stills = [still for still in _stills(hass) if still.stem == video.stem]
    assert frame_stills, (video.name, [still.name for still in _stills(hass)])
    await _unload(hass, entry)


async def test_a_later_detection_asks_again_when_another_recordings_frame_is_shown(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An earlier clip's frame is shown; D1's fetch of the new clip's frame fails, so the
    camera still shows the other recording's frame: D2 of the new clip asks again."""
    gates = _Gates(monkeypatch)
    failed: list[int | None] = []
    real = Station.async_event_trigger_frame
    now = datetime.now(UTC).replace(microsecond=0)
    earlier = fake_station.add_detection_recording(
        SYNTHETIC.camera_sn, now - timedelta(seconds=60), CLIP_SECONDS
    )
    started = _start(_SETTLED)
    record_id = fake_station.add_detection_recording(SYNTHETIC.camera_sn, started, CLIP_SECONDS)

    async def fail_once(self: Station, event: SecurityEvent, **kwargs: Any) -> bytes:
        if event.record_id == record_id and not failed:
            failed.append(event.record_id)
            raise DeviceTimeoutError("no reply")
        return await real(self, event, **kwargs)

    monkeypatch.setattr(Station, "async_event_trigger_frame", fail_once)
    entry = await _set_up(hass, seed_warm_cache, {})
    snapshots = _snapshots(entry)
    entry.runtime_data.router.handle(_push(now - timedelta(seconds=60), session_id="d0"))
    await _finish_in_order(entry, gates, ("d0",))
    assert snapshots.shows_frame_of(SYNTHETIC.camera_sn, earlier)

    second = started + timedelta(seconds=1)
    entry.runtime_data.router.handle(_push(started, session_id="d1"))
    entry.runtime_data.router.handle(_push(second, session_id="d2"))
    await _finish_in_order(entry, gates, ("d1", "d2"))
    await _settled(hass, entry)

    assert failed == [record_id]
    assert snapshots.shows_frame_of(SYNTHETIC.camera_sn, record_id)
    assert snapshots.event_time_for(SYNTHETIC.camera_sn) == round(second.timestamp() * 1000)
    await _unload(hass, entry)


def _count_matched(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record the record id of every copy the matcher hands to the recording sync."""
    calls: list[int] = []
    real = recordings.RecordingManager.async_matched

    def counting(self: recordings.RecordingManager, station_sn: str, row: HistoryRecord) -> None:
        calls.append(row.record_id)
        real(self, station_sn, row)

    monkeypatch.setattr(recordings.RecordingManager, "async_matched", counting)
    return calls


async def _overlap_on_two_clips(
    hass: HomeAssistant,
    fake_station: FakeStation,
    seed_warm_cache: Callable[..., None],
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    options: dict[str, Any],
) -> tuple[MockConfigEntry, _Gates, int, int]:
    """D1 (plain) on clip A and D2 (naming a picture, shown) on the later clip B, both
    waits answered and held; returns the entry, the gates and A's and B's record ids."""
    _fake_push_pictures(monkeypatch)
    gates = _Gates(monkeypatch)
    now = datetime.now(UTC).replace(microsecond=0)
    clip_a = fake_station.add_detection_recording(
        SYNTHETIC.camera_sn, now - timedelta(seconds=60), CLIP_SECONDS
    )
    clip_b = fake_station.add_detection_recording(
        SYNTHETIC.camera_sn, now - timedelta(seconds=40), CLIP_SECONDS
    )
    entry = await _set_up(hass, seed_warm_cache, options, hass_storage)
    entry.runtime_data.router.handle(_push(now - timedelta(seconds=60), session_id="d1"))
    entry.runtime_data.router.handle(
        _push(
            now - timedelta(seconds=40),
            session_id="d2",
            pic_url="https://picture.example/event.jpg",
        )
    )
    if options.get(CONF_CAMERA_IMAGE) != CameraImageMode.THUMBNAIL.value:
        snapshots = _snapshots(entry)
        await wait_until(lambda: snapshots.source_for(SYNTHETIC.camera_sn) == "push_picture")
    await wait_until(lambda: gates.answered >= {"d1", "d2"}, timeout=8)
    return entry, gates, clip_a, clip_b


async def test_a_deferred_copy_of_another_clip_follows_the_overlapping_wait(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D1's frame of clip A is refused (D2's picture is newer) while D2's wait runs, so
    A's copy waits; D2 settles on clip B: both clips are copied once as soon as D2's wait
    ends, without a recording pass."""
    downloads = _count_downloads(monkeypatch)
    entry, gates, clip_a, clip_b = await _overlap_on_two_clips(
        hass, fake_station, seed_warm_cache, hass_storage, monkeypatch, VIDEOS_ON
    )
    manager = entry.runtime_data.recordings
    assert manager is not None
    matcher = _matcher(entry)

    gates.release("d1")
    await wait_until(lambda: matcher.waiting == 1 and not _snapshots(entry).busy)
    await hass.async_block_till_done()
    assert downloads == []
    gates.release("d2")
    await _settled(hass, entry)

    assert sorted(downloads) == sorted([clip_a, clip_b])
    assert len(_videos(hass)) == 2
    stats = manager.stats(HOMEBASE_2_SN)
    assert stats is not None
    assert stats["passes"] == 0
    await _unload(hass, entry)


@pytest.mark.parametrize(
    "instead", [None, DeviceTimeoutError("no reply")], ids=["none_matched", "raises"]
)
async def test_a_deferred_copy_follows_an_overlapping_wait_that_finds_nothing(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    instead: Exception | None,
) -> None:
    """The overlapping wait ends with no recording or an error: the deferred copy of
    clip A is made when it ends, once."""
    downloads = _count_downloads(monkeypatch)
    entry, gates, clip_a, _clip_b = await _overlap_on_two_clips(
        hass, fake_station, seed_warm_cache, hass_storage, monkeypatch, VIDEOS_ON
    )
    gates.instead["d2"] = instead
    matcher = _matcher(entry)

    gates.release("d1")
    await wait_until(lambda: matcher.waiting == 1 and not _snapshots(entry).busy)
    await hass.async_block_till_done()
    assert downloads == []
    gates.release("d2")
    await _settled(hass, entry)

    assert downloads == [clip_a]
    await _unload(hass, entry)


async def test_unload_during_an_overlap_copies_nothing(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A copy deferred behind a wait the unload cancels is never handed to the sync, and
    no task is left."""
    handed = _count_matched(monkeypatch)
    entry, gates, _clip_a, _clip_b = await _overlap_on_two_clips(
        hass, fake_station, seed_warm_cache, hass_storage, monkeypatch, VIDEOS_ON
    )
    matcher = _matcher(entry)
    gates.release("d1")
    await wait_until(lambda: matcher.waiting == 1 and not _snapshots(entry).busy)
    (task,) = matcher._tasks

    await _unload(hass, entry)

    assert task.cancelled()
    assert matcher.waiting == 0
    assert handed == []


async def test_thumbnail_mode_copies_each_clip_at_once_while_another_wait_runs(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No trigger frame in thumbnail mode, so no still to pair with: clip A is copied as
    soon as D1's wait ends, while D2's wait still runs."""
    downloads = _count_downloads(monkeypatch)
    options = {CONF_CAMERA_IMAGE: CameraImageMode.THUMBNAIL.value, **VIDEOS_ON}
    entry, gates, clip_a, clip_b = await _overlap_on_two_clips(
        hass, fake_station, seed_warm_cache, hass_storage, monkeypatch, options
    )

    gates.release("d1")
    await wait_until(lambda: downloads == [clip_a], timeout=5)
    assert _matcher(entry).waiting == 1
    gates.release("d2")
    await _settled(hass, entry)

    assert downloads == [clip_a, clip_b]
    await _unload(hass, entry)


class _RecordingSync:
    """Stand-in for the recording sync: records each copy it is handed."""

    def __init__(self) -> None:
        self.handed: list[tuple[str, int]] = []

    def async_matched(self, station_sn: str, row: HistoryRecord) -> None:
        self.handed.append((station_sn, row.record_id))


async def test_deferred_copies_are_handed_over_in_order_skipping_copied_ones(
    hass: HomeAssistant,
) -> None:
    """The flush hands each deferred recording over once, in the order deferred, and
    skips one a later wait has copied meanwhile."""
    sync = _RecordingSync()
    matcher = RecordingMatcher(
        hass,
        MockConfigEntry(domain=DOMAIN),
        None,
        sync,  # type: ignore[arg-type]
    )
    copied = recording_match._Matched(copied=True)
    deferred = [
        (SYNTHETIC.station_sn, HistoryRecord(record_id=3), recording_match._Matched()),
        (SYNTHETIC.station_sn, HistoryRecord(record_id=1), copied),
        (SYNTHETIC.station_sn, HistoryRecord(record_id=2), recording_match._Matched()),
    ]

    matcher._copy_deferred(SYNTHETIC.camera_sn, deferred)
    matcher._copy_deferred(SYNTHETIC.camera_sn, deferred)

    assert sync.handed == [(SYNTHETIC.station_sn, 3), (SYNTHETIC.station_sn, 2)]
    assert all(matched.copied for _station, _row, matched in deferred)


@pytest.mark.parametrize("mode", [CameraImageMode.HD, CameraImageMode.HD_ONLY])
async def test_recorded_activity_updates_latest_image_without_detection(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    mode: CameraImageMode,
) -> None:
    """A recorded event without a detection must advance the latest event image."""
    entry = await _set_up(
        hass,
        seed_warm_cache,
        {CONF_CAMERA_IMAGE: mode.value},
    )
    snapshots = _snapshots(entry)
    device_sn = SYNTHETIC.camera_sn

    try:
        now = datetime.now(UTC).replace(microsecond=0)
        older = now - timedelta(seconds=60)

        old_record = fake_station.add_detection_recording(device_sn, older, CLIP_SECONDS)

        entry.runtime_data.router.handle(_push(older))
        await _settled(hass, entry)

        assert snapshots.shows_frame_of(device_sn, old_record)
        assert snapshots.image_for(device_sn) is not None

        old_timestamp = snapshots.shown_image_attributes(device_sn)["triggered_at"]

        assert old_timestamp == older.isoformat(timespec="milliseconds")
        original_stills = _stills(hass)
        assert len(original_stills) == 1

        newer = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=4)

        new_record = fake_station.add_detection_recording(
            device_sn, newer, CLIP_SECONDS, listed_after=0.5
        )
        assert new_record != old_record

        # A recording counter increase is not a Detection event.
        entry.runtime_data.router.handle(
            RecordedEventsCounted(
                station_sn=HOMEBASE_2_SN,
                device_sn=device_sn,
                count=1,
                observed_at=datetime.now(UTC),
            )
        )

        expected_timestamp = newer.isoformat(timespec="milliseconds")

        try:
            await wait_until(
                lambda: (
                    snapshots.shown_image_attributes(device_sn).get("triggered_at")
                    == expected_timestamp
                ),
                timeout=8,
            )
        except TimeoutError:
            pytest.fail(
                "Recording Activity did not update the latest event image: "
                f"expected timestamp {expected_timestamp}, "
                f"shown attributes {snapshots.shown_image_attributes(device_sn)}"
            )

        assert snapshots.image_for(device_sn) is not None
        assert snapshots.shows_frame_of(device_sn, new_record)
        assert snapshots.source_for(device_sn) == "trigger_frame"
        await _settled(hass, entry)
        assert _stills(hass) == original_stills

    finally:
        await _unload(hass, entry)


def _recorded_activity(entry: MockConfigEntry) -> None:
    """A recording count from the synthetic HomeBase, with no detection metadata."""
    entry.runtime_data.router.handle(
        RecordedEventsCounted(
            station_sn=HOMEBASE_2_SN,
            device_sn=SYNTHETIC.camera_sn,
            count=1,
            observed_at=datetime.now(UTC),
        )
    )


@pytest.mark.parametrize("keyframe", [1, 3])
async def test_activity_and_detection_share_one_recording_frame(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    keyframe: int,
) -> None:
    """An outstanding detection and a count for its clip need one frame retrieval."""
    calls: list[tuple[str, int]] = []
    real = Station.async_trigger_frame

    async def counting(self: Station, path: str, *args: Any, **kwargs: Any) -> bytes:
        calls.append((path, kwargs.get("keyframe_number", 1)))
        return await real(self, path, *args, **kwargs)

    monkeypatch.setattr(Station, "async_trigger_frame", counting)
    entry = await _set_up(
        hass,
        seed_warm_cache,
        {CONF_CAMERA_IMAGE: CameraImageMode.HD_ONLY.value, CONF_REFRESH_KEYFRAME: keyframe},
    )
    try:
        started = _start(_AHEAD)
        record_id = fake_station.add_detection_recording(
            SYNTHETIC.camera_sn, started, CLIP_SECONDS, listed_after=0.5
        )
        entry.runtime_data.router.handle(_push(started))
        _recorded_activity(entry)
        _recorded_activity(entry)
        await _settled(hass, entry, timeout=12)
        assert _snapshots(entry).shows_frame_of(SYNTHETIC.camera_sn, record_id)
        assert len(calls) == 1
        assert calls[0][1] == keyframe
        assert len(_stills(hass)) == 1
    finally:
        await _unload(hass, entry)


async def test_late_older_detection_does_not_replace_activity_image(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The newest recorded image survives a delayed push naming an older occurrence."""
    entry = await _set_up(hass, seed_warm_cache, {CONF_CAMERA_IMAGE: CameraImageMode.HD_ONLY.value})
    snapshots = _snapshots(entry)
    device_sn = SYNTHETIC.camera_sn
    try:
        now = _start(0)
        older = now - timedelta(seconds=60)
        newer = now - timedelta(seconds=4)
        fake_station.add_detection_recording(device_sn, older, CLIP_SECONDS)
        newest = fake_station.add_detection_recording(device_sn, newer, CLIP_SECONDS)
        _recorded_activity(entry)
        await _settled(hass, entry)
        assert snapshots.shows_frame_of(device_sn, newest)
        entry.runtime_data.router.handle(_push(older))
        await _settled(hass, entry)
        assert snapshots.shows_frame_of(device_sn, newest)
        assert snapshots.shown_image_attributes(device_sn)["triggered_at"] == newer.isoformat(
            timespec="milliseconds"
        )
    finally:
        await _unload(hass, entry)


async def test_capture_after_activity_is_not_replaced_by_late_recording(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A later explicit live capture outranks a pending recording activity lookup."""
    entry = await _set_up(hass, seed_warm_cache, {CONF_CAMERA_IMAGE: CameraImageMode.HD_ONLY.value})
    snapshots = _snapshots(entry)
    station = entry.runtime_data.coordinators[HOMEBASE_2_SN].station
    try:
        fake_station.add_detection_recording(
            SYNTHETIC.camera_sn, _start(_AHEAD), CLIP_SECONDS, listed_after=0.5
        )
        _recorded_activity(entry)
        snapshots.async_request_capture(station, SYNTHETIC.camera_sn)
        await wait_until(lambda: snapshots.source_for(SYNTHETIC.camera_sn) == "live")
        await _settled(hass, entry, timeout=12)
        assert snapshots.source_for(SYNTHETIC.camera_sn) == "live"
    finally:
        await _unload(hass, entry)


async def test_unload_cancels_pending_activity_lookup(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An activity lookup with no recording available is cancelled on unload."""
    entry = await _set_up(hass, seed_warm_cache, {CONF_CAMERA_IMAGE: CameraImageMode.HD_ONLY.value})
    matcher = _matcher(entry)
    _recorded_activity(entry)
    await wait_until(lambda: len(fake_station.history_queries) > 0)
    (task,) = matcher._tasks
    await _unload(hass, entry)
    assert task.cancelled()
    assert matcher.waiting == 0
    assert not matcher._activity_slots


async def test_superseded_activity_stops_history_lookups(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later live capture makes the outstanding recording lookup obsolete."""
    entry = await _set_up(
        hass,
        seed_warm_cache,
        {CONF_CAMERA_IMAGE: CameraImageMode.HD_ONLY.value},
    )
    snapshots = _snapshots(entry)
    station = entry.runtime_data.coordinators[HOMEBASE_2_SN].station
    entered = asyncio.Event()
    released = asyncio.Event()
    calls: list[int] = []

    async def listing(self: Station, *args: Any, **kwargs: Any) -> list[HistoryRecord]:
        calls.append(1)
        entered.set()
        await released.wait()
        return []

    monkeypatch.setattr(Station, "async_list_recordings", listing)

    try:
        _recorded_activity(entry)
        await asyncio.wait_for(entered.wait(), timeout=5)
        snapshots.async_request_capture(station, SYNTHETIC.camera_sn)
        await wait_until(lambda: snapshots.source_for(SYNTHETIC.camera_sn) == "live")
        released.set()
        await _settled(hass, entry, timeout=12)

        assert snapshots.source_for(SYNTHETIC.camera_sn) == "live"
        assert len(calls) == 1, "superseded activity repeated history lookup"
    finally:
        released.set()
        await _unload(hass, entry)


@pytest.mark.parametrize(("ha_hour", "host"), ZONE_CELLS, ids=ZONE_IDS)
async def test_activity_lists_today_and_the_day_before_in_home_assistants_zone(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    ha_hour: int,
    host: tuple[int, int],
) -> None:
    """A recording count's lookup asks a station that names no zone for Home Assistant's
    today and the day before, whatever the host's zone."""
    ha_day, _host_day, _offset = await place_zones(hass, ha_hour, host)
    entry = await _set_up(hass, seed_warm_cache, {CONF_CAMERA_IMAGE: CameraImageMode.HD_ONLY.value})
    try:
        _recorded_activity(entry)
        await wait_until(lambda: len(fake_station.history_queries) >= 2)
        asked = {str(query["start_date"]) for query in fake_station.history_queries}
        assert asked == {f"{ha_day:%Y%m%d}", f"{ha_day - timedelta(days=1):%Y%m%d}"}
    finally:
        await _unload(hass, entry)


async def test_thumbnail_only_activity_does_not_query_history(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Recording Activity does not change thumbnail-only image behaviour."""
    entry = await _set_up(
        hass,
        seed_warm_cache,
        {CONF_CAMERA_IMAGE: CameraImageMode.THUMBNAIL.value},
    )
    try:
        _recorded_activity(entry)
        assert _matcher(entry).waiting == 0
        await hass.async_block_till_done()
        assert not fake_station.history_queries
        assert _snapshots(entry).image_for(SYNTHETIC.camera_sn) is None
    finally:
        await _unload(hass, entry)


@pytest.mark.parametrize("age_seconds", [8, 60], ids=["recent", "old"])
async def test_activity_with_no_new_recording_keeps_image(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    age_seconds: int,
) -> None:
    """A recent shown recording satisfies activity; older history needs retries."""
    frames = _count_frames(monkeypatch)
    entry = await _set_up(
        hass,
        seed_warm_cache,
        {CONF_CAMERA_IMAGE: CameraImageMode.HD_ONLY.value},
    )
    snapshots = _snapshots(entry)
    device_sn = SYNTHETIC.camera_sn
    try:
        observed = _start(0)
        started = observed - timedelta(seconds=age_seconds)
        record_id = fake_station.add_detection_recording(device_sn, started, CLIP_SECONDS)
        entry.runtime_data.router.handle(_push(started))
        await _settled(hass, entry)

        assert frames == [record_id]
        assert snapshots.shows_frame_of(device_sn, record_id)

        stored = snapshots.stored_time_for(device_sn)
        original_stills = _stills(hass)
        original_queries = len(fake_station.history_queries)

        monkeypatch.setattr(
            station_module, "RECORDING_MATCH_GIVE_UP", 2.0 if age_seconds == 8 else 0.8
        )
        entry.runtime_data.router.handle(
            RecordedEventsCounted(
                station_sn=HOMEBASE_2_SN,
                device_sn=device_sn,
                count=1,
                observed_at=observed,
            )
        )
        await _settled(hass, entry)

        queries = len(fake_station.history_queries) - original_queries
        if age_seconds == 8:
            assert 1 <= queries <= 2, f"recent recording caused {queries} queries"
        else:
            assert 2 <= queries <= 8, f"older recording caused {queries} queries"
        assert snapshots.shows_frame_of(device_sn, record_id)
        assert snapshots.stored_time_for(device_sn) == stored
        assert _stills(hass) == original_stills
        assert _matcher(entry).waiting == 0
    finally:
        await _unload(hass, entry)


async def test_activity_uses_latest_coalesced_observation(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A newer count must not be satisfied by history recent only for an older count."""
    entry = await _set_up(
        hass,
        seed_warm_cache,
        {CONF_CAMERA_IMAGE: CameraImageMode.HD_ONLY.value},
    )
    snapshots = _snapshots(entry)
    device_sn = SYNTHETIC.camera_sn
    entered = asyncio.Event()
    released = asyncio.Event()
    calls: list[int] = []
    real = Station.async_list_recordings

    async def listing(self: Station, *args: Any, **kwargs: Any) -> list[HistoryRecord]:
        rows = await real(self, *args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            await released.wait()
        return rows

    try:
        now = _start(0)
        older = now - timedelta(seconds=60)
        old_record = fake_station.add_detection_recording(device_sn, older, CLIP_SECONDS)
        entry.runtime_data.router.handle(_push(older))
        await _settled(hass, entry)
        assert snapshots.shows_frame_of(device_sn, old_record)

        monkeypatch.setattr(Station, "async_list_recordings", listing)

        entry.runtime_data.router.handle(
            RecordedEventsCounted(
                station_sn=HOMEBASE_2_SN,
                device_sn=device_sn,
                count=1,
                observed_at=older + timedelta(seconds=8),
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=5)

        newer = now - timedelta(seconds=4)
        new_record = fake_station.add_detection_recording(
            device_sn, newer, CLIP_SECONDS, listed_after=0.5
        )
        _recorded_activity(entry)
        released.set()

        await _settled(hass, entry, timeout=12)
        assert snapshots.shows_frame_of(device_sn, new_record)
        assert len(calls) >= 2
    finally:
        released.set()
        await _unload(hass, entry)


@pytest.mark.parametrize("keyframe", [1, 3])
async def test_late_detection_reuses_activity_frame(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    keyframe: int,
) -> None:
    """A late detection reuses the frame and retains normal detection history."""
    calls: list[tuple[str, int]] = []
    real = Station.async_trigger_frame

    async def counting(self: Station, path: str, *args: Any, **kwargs: Any) -> bytes:
        calls.append((path, kwargs.get("keyframe_number", 1)))
        return await real(self, path, *args, **kwargs)

    monkeypatch.setattr(Station, "async_trigger_frame", counting)
    # Longer than the whole second a running row's end is rounded to.
    quiet = 2.0
    monkeypatch.setattr(recording_match, "RECORDING_QUIET", quiet)

    entry = await _set_up(
        hass,
        seed_warm_cache,
        {CONF_CAMERA_IMAGE: CameraImageMode.HD_ONLY.value, CONF_REFRESH_KEYFRAME: keyframe},
    )
    snapshots = _snapshots(entry)
    device_sn = SYNTHETIC.camera_sn

    try:
        started = _start()
        record_id = fake_station.add_detection_recording(device_sn, started, CLIP_SECONDS)

        _recorded_activity(entry)
        await _settled(hass, entry, timeout=12)

        assert datetime.now(UTC) >= started + timedelta(seconds=CLIP_SECONDS + quiet)
        assert snapshots.shows_frame_of(device_sn, record_id)
        assert len(calls) == 1
        assert calls[0][1] == keyframe
        assert not _stills(hass)

        image = snapshots.image_for(device_sn)
        assert image is not None

        entry.runtime_data.router.handle(_push(started))
        await _settled(hass, entry, timeout=12)

        assert len(calls) == 1, "late detection downloaded the same frame again"
        assert snapshots.image_for(device_sn) == image
        assert snapshots.shows_frame_of(device_sn, record_id)
        assert snapshots.event_time_for(device_sn) == round(started.timestamp() * 1000)
        assert len(_stills(hass)) == 1
    finally:
        await _unload(hass, entry)


async def test_activity_survives_later_older_detection(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delayed older detection must not cancel a newer recording lookup."""
    entry = await _set_up(
        hass,
        seed_warm_cache,
        {CONF_CAMERA_IMAGE: CameraImageMode.HD_ONLY.value},
    )
    snapshots = _snapshots(entry)
    device_sn = SYNTHETIC.camera_sn

    entered = asyncio.Event()
    released = asyncio.Event()
    real = Station.async_list_recordings

    async def listing(self: Station, *args: Any, **kwargs: Any) -> list[HistoryRecord]:
        if not entered.is_set():
            entered.set()
            await released.wait()
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Station, "async_list_recordings", listing)
    monkeypatch.setattr(station_module, "RECORDING_MATCH_GIVE_UP", 12.0)

    try:
        now = _start(0)
        older = now - timedelta(seconds=60)
        newer = now - timedelta(seconds=4)

        old_record = fake_station.add_detection_recording(device_sn, older, CLIP_SECONDS)
        new_record = fake_station.add_detection_recording(device_sn, newer, CLIP_SECONDS)

        _recorded_activity(entry)
        await asyncio.wait_for(entered.wait(), timeout=5)

        entry.runtime_data.router.handle(_push(older))

        await wait_until(
            lambda: snapshots.shows_frame_of(device_sn, old_record),
            timeout=8,
        )

        released.set()
        await _settled(hass, entry, timeout=12)

        assert snapshots.shows_frame_of(device_sn, new_record), (
            "older detection cancelled newer recording activity"
        )
        assert snapshots.recorded_time_for(device_sn) == newer
    finally:
        released.set()
        await _unload(hass, entry)


@pytest.mark.parametrize("named", [ZoneInfo("Asia/Tokyo"), None], ids=str)
async def test_activity_passes_the_stations_zone(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    named: tzinfo | None,
) -> None:
    """A recording count's lookup asks in the zone the station names, else in Home
    Assistant's."""

    async def device_zone(self: Station) -> tzinfo | None:
        return named

    monkeypatch.setattr(Station, "async_device_zone", device_zone)
    zones: list[Any] = []
    real = Station.async_list_recordings

    async def listing(self: Station, *args: Any, **kwargs: Any) -> Any:
        zones.append(kwargs.get("zone"))
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Station, "async_list_recordings", listing)
    await hass.config.async_set_time_zone("Etc/GMT-5")
    entry = await _set_up(hass, seed_warm_cache, {CONF_CAMERA_IMAGE: CameraImageMode.HD_ONLY.value})
    try:
        _recorded_activity(entry)
        await wait_until(lambda: len(zones) >= 1)
        assert zones[0] == (named or dt_util.get_default_time_zone())
    finally:
        await _unload(hass, entry)
