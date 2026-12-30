"""The event history (``history.py``): every shown still as a dated, named file in media.

End to end on the library's loopback ``FakeStation`` for the write path, plus the
pure helpers (names, pruning, the container mount check) on their own. Each test has
its own media folder (conftest's ``_media_dir_per_test``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import threading
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import IO, Any, Final

import pytest
from conftest import (
    SYNTHETIC,
    detection_event,
    entity_id_for,
    now_ms,
    set_up_warm,
    wait_until,
)
from eufy_home_security import (
    ClipSection,
    ClipWriter,
    DetectionType,
    DeviceTimeoutError,
    EufySecurity,
    MediaClip,
    SectionCallback,
    VideoCodec,
    entity_unique_id,
)
from eufy_home_security.testing import FakeCloud, FakeStation, camera_device
from fake_ffmpeg import REMUX_MAGIC
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button import SERVICE_PRESS
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.const import ATTR_ENTITY_ID, CONF_EMAIL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.eufy_home_security import errors, history
from custom_components.eufy_home_security.const import (
    CAMERA_KEY,
    CAPTURE_LIVE_IMAGE_KEY,
    CONF_EVENT_HISTORY_DAYS,
    DEFAULT_EVENT_HISTORY_DAYS,
    DOMAIN,
    ISSUE_MEDIA_NOT_PERSISTENT,
)
from custom_components.eufy_home_security.snapshots import SnapshotManager

THUMBNAIL: Final = b"\xff\xd8PERSON-THUMBNAIL\xff\xd9"
CAMERA_NAME: Final = "Front"
# Paired beside the synthetic camera: one whose name cleans to the same folder, one not.
TWIN_CAMERA_SN: Final = "T8160P2000000002"
OTHER_CAMERA_SN: Final = "T8160P2000000003"


def _manager(entry: MockConfigEntry) -> SnapshotManager:
    manager: SnapshotManager = entry.runtime_data.snapshots
    return manager


def _files(hass: HomeAssistant) -> list[Path]:
    """Every file under the history folder, a write's hidden temporary file included."""
    root = history.history_dir(hass)
    return sorted(path for path in root.rglob("*") if path.is_file()) if root.is_dir() else []


def _saved(hass: HomeAssistant) -> list[Path]:
    """The published files: a write in progress is a hidden file until its rename."""
    return [path for path in _files(hass) if not path.name.startswith(".")]


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def _detect(
    hass: HomeAssistant, entry: MockConfigEntry, fake_station: FakeStation, t_ms: int
) -> None:
    fake_station.images["/zx/person.jpg"] = THUMBNAIL
    entry.runtime_data.router.handle(
        detection_event(DetectionType.PERSON, t_ms=t_ms, thumb_path="/zx/person.jpg")
    )
    await wait_until(lambda: _manager(entry).image_for(SYNTHETIC.camera_sn) is not None)
    await wait_until(lambda: not _manager(entry).busy)
    await hass.async_block_till_done()


def test_a_file_name_carries_date_time_camera_name_and_kind() -> None:
    """``<camera>/<date>_<time>_<camera>_<kind>.jpg``, with the name made file-safe."""
    moment = datetime(2026, 9, 29, 8, 35, 59, tzinfo=dt_util.get_default_time_zone())
    path = history.history_path(Path("/m"), "Back yard / Gate", moment, "person")
    assert path == Path("/m/Back_yard_Gate/2026-09-29_08-35-59_Back_yard_Gate_person.jpg")
    assert history.safe_name("Õue kaamera") == "Õue_kaamera"
    assert history.safe_name("../..") == "camera"
    assert history.safe_name(None) == "camera"
    assert len(history.safe_name("x" * 200)) == 60


async def test_a_detection_is_saved_under_the_camera_name_at_its_own_local_time(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The file is named by the detection's time in HA's zone and its class; readable 0644."""
    entry = await set_up_warm(hass, seed_warm_cache)
    t_ms = now_ms() - 5_000
    await _detect(hass, entry, fake_station, t_ms)
    moment = dt_util.as_local(dt_util.utc_from_timestamp(t_ms / 1000))
    expected = history.history_path(history.history_dir(hass), CAMERA_NAME, moment, "person")

    await wait_until(expected.exists)

    assert expected.read_bytes() == _manager(entry).image_for(SYNTHETIC.camera_sn)
    assert f"_{CAMERA_NAME}_person.jpg" in expected.name
    assert stat.S_IMODE(expected.stat().st_mode) == 0o644
    assert not [path for path in _files(hass) if path.name.endswith(".tmp")]
    await _unload(hass, entry)


async def test_a_renamed_camera_is_saved_under_its_new_name(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The name a user gave the device in Home Assistant is the one in the path."""
    entry = await set_up_warm(hass, seed_warm_cache)
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier((DOMAIN, SYNTHETIC.camera_sn), entry.entry_id)
    assert device is not None
    registry.async_update_device(device.id, name_by_user="Garage door")

    await _detect(hass, entry, fake_station, now_ms())
    await wait_until(lambda: bool(_saved(hass)))

    assert all(
        path.parent.name == "Garage_door" and "_Garage_door_" in path.name for path in _files(hass)
    )
    await _unload(hass, entry)


async def test_a_live_capture_is_saved_as_live(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A pressed live image is kept too, with ``live`` as its kind."""
    entry = await set_up_warm(hass, seed_warm_cache)
    button = entity_id_for(hass, BUTTON_DOMAIN, SYNTHETIC.camera_sn, CAPTURE_LIVE_IMAGE_KEY)
    await hass.services.async_call(
        BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: button}, blocking=True
    )
    await wait_until(lambda: any(p.name.endswith(f"_{CAMERA_NAME}_live.jpg") for p in _files(hass)))
    await _unload(hass, entry)


async def test_zero_days_saves_nothing(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """With the history off no file and no folder is written."""
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_EVENT_HISTORY_DAYS: 0})
    await _detect(hass, entry, fake_station, now_ms())
    await hass.async_block_till_done()

    assert not history.history_dir(hass).exists()
    await _unload(hass, entry)


def test_prune_removes_only_expired_history_files(tmp_path: Path) -> None:
    """Files dated before the cut-off by their name go, and stale temp files; the rest stays."""
    camera = tmp_path / "Front"
    camera.mkdir()
    old = camera / "2026-09-20_10-00-00_Front_person.jpg"
    kept = camera / "2026-09-28_10-00-00_Front_person.jpg"
    stale_tmp = camera / ".abc.tmp"
    fresh_tmp = camera / ".def.tmp"
    stranger = camera / "2026-09-19 holiday.jpg"  # hygiene: ok (a user file, not history)
    for path in (old, kept, stale_tmp, fresh_tmp, stranger):
        path.write_bytes(b"x")
    stale = datetime(2026, 9, 20, 12, tzinfo=dt_util.get_default_time_zone()).timestamp()
    os.utime(stale_tmp, (stale, stale))
    (camera / "2026-09-19").mkdir()  # hygiene: ok (a user folder, not history)
    lone = tmp_path / "Gone"
    lone.mkdir()
    (lone / "2026-09-01_10-00-00_Gone_motion.jpg").write_bytes(b"x")

    removed = history.prune(tmp_path, date(2026, 9, 22))

    assert removed == 3
    assert sorted(path.name for path in camera.iterdir()) == sorted(
        [kept.name, fresh_tmp.name, stranger.name, "2026-09-19"]  # hygiene: ok (user folder)
    )
    assert not lone.exists()


async def test_setup_prunes_days_beyond_the_kept_ones(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Keeping 2 days: a file dated 1 day back stays, one dated 2 days back goes."""
    today = dt_util.now().date()
    root = history.history_dir(hass) / CAMERA_NAME
    root.mkdir(parents=True)
    files = {
        offset: root
        / f"{today.fromordinal(today.toordinal() - offset).isoformat()}_10-00-00_{CAMERA_NAME}_motion.jpg"
        for offset in (1, 2)
    }
    for path in files.values():
        path.write_bytes(b"x")

    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_EVENT_HISTORY_DAYS: 2})
    await wait_until(lambda: not files[2].exists())

    assert files[1].exists()
    await _unload(hass, entry)


def _other_account(
    hass: HomeAssistant, days: int | None, *cameras: tuple[str, str], disabled: bool = False
) -> MockConfigEntry:
    """Another account, not loaded, keeping ``days`` days (None: the option was never set),
    with a registered camera per ``(serial, name)``."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="other@example.com",
        data={CONF_EMAIL: "other@example.com"},
        options={} if days is None else {CONF_EVENT_HISTORY_DAYS: days},
        disabled_by=ConfigEntryDisabler.USER if disabled else None,
    )
    entry.add_to_hass(hass)
    for serial, name in cameras:
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, serial)}, name=name
        )
        er.async_get(hass).async_get_or_create(
            "camera",
            DOMAIN,
            entity_unique_id(serial, CAMERA_KEY),
            config_entry=entry,
            device_id=device.id,
        )
    return entry


def _dated(hass: HomeAssistant, folder: str, days_ago: int) -> Path:
    """A history file of ``folder`` dated ``days_ago``."""
    day = (dt_util.now().date() - timedelta(days=days_ago)).isoformat()
    path = history.history_dir(hass) / folder / f"{day}_10-00-00_{folder}_motion.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


@pytest.mark.parametrize(("own", "other"), [(2, 5), (5, 2)], ids=["other-longer", "own-longer"])
@pytest.mark.parametrize("disabled", [False, True], ids=["unloaded", "disabled"])
async def test_an_account_prunes_each_folder_by_the_days_of_the_accounts_writing_to_it(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    disabled: bool,
    own: int,
    other: int,
) -> None:
    """Each camera's folder goes by its own account's days, plain or with a serial tail,
    and one no account claims by the longest, a name only a device without a camera has
    included."""
    account = _other_account(hass, other, (TWIN_CAMERA_SN, "Gate"), disabled=disabled)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=account.entry_id, identifiers={(DOMAIN, OTHER_CAMERA_SN)}, name="Sensor"
    )
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_EVENT_HISTORY_DAYS: own})
    await hass.async_block_till_done(wait_background_tasks=True)
    folders = {
        CAMERA_NAME: own,
        f"{CAMERA_NAME}_{SYNTHETIC.camera_sn[-4:]}": own,
        "Gate": other,
        f"Gate_{TWIN_CAMERA_SN[-4:]}": other,
        "Renamed_away": 5,
        "Sensor": 5,
    }
    kept = {folder: _dated(hass, folder, days - 1) for folder, days in folders.items()}
    expired = {folder: _dated(hass, folder, days) for folder, days in folders.items()}

    _history(entry).async_start()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [folder for folder, path in kept.items() if not path.exists()] == []
    assert [folder for folder, path in expired.items() if path.exists()] == []
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("other_days", "kept_days"),
    [(5, 5), (1, 2), (0, 2), (None, DEFAULT_EVENT_HISTORY_DAYS)],
    ids=["longer", "shorter", "history-off", "default"],
)
@pytest.mark.parametrize("serial", [TWIN_CAMERA_SN, SYNTHETIC.camera_sn], ids=["name", "camera"])
async def test_a_folder_two_accounts_write_to_goes_by_the_longer_days(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    serial: str,
    other_days: int | None,
    kept_days: int,
) -> None:
    """Two cameras of one name, or one camera both accounts see. An account with the
    history off writes nothing, so it has no say, here or for a folder nobody claims."""
    _other_account(hass, other_days, (serial, CAMERA_NAME))
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_EVENT_HISTORY_DAYS: 2})
    await hass.async_block_till_done(wait_background_tasks=True)
    kept = [_dated(hass, folder, kept_days - 1) for folder in (CAMERA_NAME, "Gone")]
    expired = [_dated(hass, folder, kept_days) for folder in (CAMERA_NAME, "Gone")]

    _history(entry).async_start()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [path.exists() for path in (*kept, *expired)] == [True, True, False, False]
    await _unload(hass, entry)


async def test_the_folder_of_an_account_with_the_history_off_goes_by_the_longest_days(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Files written before the option went to 0 are no longer that account's to keep."""
    _other_account(hass, 0, (TWIN_CAMERA_SN, "Gate"))
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_EVENT_HISTORY_DAYS: 3})
    await hass.async_block_till_done(wait_background_tasks=True)
    kept, expired = _dated(hass, "Gate", 2), _dated(hass, "Gate", 3)

    _history(entry).async_start()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (kept.exists(), expired.exists()) == (True, False)
    await _unload(hass, entry)


async def test_the_daily_prune_runs_on_the_event_loop(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
    freezer: Any,
) -> None:
    """A day after setup the prune runs again, from the event loop: a file the setup
    prune kept (dated one day back, keeping 2 days) goes; nothing is logged at ERROR."""
    root = history.history_dir(hass) / CAMERA_NAME
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_EVENT_HISTORY_DAYS: 2})
    await hass.async_block_till_done(wait_background_tasks=True)
    today = dt_util.now().date()
    root.mkdir(parents=True, exist_ok=True)
    day = today.fromordinal(today.toordinal() - 1).isoformat()
    expiring = root / f"{day}_10-00-00_{CAMERA_NAME}_motion.jpg"
    expiring.write_bytes(b"x")

    freezer.tick(timedelta(days=1, seconds=1))
    async_fire_time_changed(hass)
    # freezer also freezes the loop clock, so a timed wait (wait_until) never wakes;
    # wait on the prune task itself.
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not expiring.exists()

    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
    await _unload(hass, entry)


async def test_a_failed_write_warns_once_and_the_camera_still_shows_it(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unwritable media folder costs the file, never the shown still."""
    history.history_dir(hass).parent.mkdir(parents=True, exist_ok=True)
    history.history_dir(hass).write_bytes(b"not a folder")
    entry = await set_up_warm(hass, seed_warm_cache)
    caplog.set_level(logging.WARNING)

    await _detect(hass, entry, fake_station, now_ms() - 2_000)
    await _detect(hass, entry, fake_station, now_ms())
    await hass.async_block_till_done()

    warnings = [r for r in caplog.records if "event history" in r.getMessage()]
    assert len(warnings) == 1
    assert SYNTHETIC.camera_sn not in warnings[0].getMessage()
    assert _manager(entry).image_for(SYNTHETIC.camera_sn) is not None
    await _unload(hass, entry)


def test_prune_skips_a_temp_file_that_vanishes_and_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A temp file renamed away by a running write is skipped; the rest is still pruned."""
    camera = tmp_path / "Front"
    camera.mkdir()
    vanishing = camera / ".gone.tmp"
    old = camera / "2026-09-20_10-00-00_Front_person.jpg"
    for path in (vanishing, old):
        path.write_bytes(b"x")
    real_stat = Path.stat

    def stat(self: Path, **kwargs: Any) -> os.stat_result:
        if self.name == vanishing.name:
            raise FileNotFoundError(self)
        return real_stat(self, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)

    assert history.prune(tmp_path, date(2026, 9, 22)) == 1
    assert not old.exists()


def _mountinfo(tmp_path: Path, name: str, *points: str) -> Path:
    lines = [f"{i} 1 0:{i} / {point} rw - ext4 /dev/x rw" for i, point in enumerate(points)]
    info = tmp_path / name
    info.write_text("\n".join(lines) + "\n")
    return info


def test_media_is_persistent_only_on_its_own_mount_in_a_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a container ``/media`` must be a mount; the root file system does not count."""
    monkeypatch.setattr(history, "is_docker_env", lambda: True)
    media = Path("/media/eufy_home_security")
    bare = _mountinfo(tmp_path, "bare", "/", "/config", "/proc")
    assert not history.media_is_persistent(media, bare)
    mounted = _mountinfo(tmp_path, "mounted", "/", "/config", "/media")
    assert history.media_is_persistent(media, mounted)
    under_config = Path("/config/media/eufy_home_security")
    assert history.media_is_persistent(under_config, bare)
    spaced = _mountinfo(tmp_path, "spaced", "/", "/my\\040media")
    assert history.media_is_persistent(Path("/my media/x"), spaced)
    assert not history.media_is_persistent(Path("/mediax/y"), mounted)
    assert history.media_is_persistent(media, tmp_path / "missing")

    monkeypatch.setattr(history, "is_docker_env", lambda: False)
    assert history.media_is_persistent(media, bare)


async def test_an_unmounted_media_folder_raises_an_issue_naming_it(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The repair issue names the media folder; turning the history off withdraws it."""
    monkeypatch.setattr(history, "media_is_persistent", lambda _path: False)
    entry = await set_up_warm(hass, seed_warm_cache)
    issue_id = errors.media_not_persistent_issue_id(entry.entry_id)

    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == ISSUE_MEDIA_NOT_PERSISTENT
    assert issue.translation_placeholders == {"path": str(history.media_dir(hass))}

    hass.config_entries.async_update_entry(entry, options={CONF_EVENT_HISTORY_DAYS: 0})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    await _unload(hass, entry)


async def test_a_mounted_media_folder_raises_no_issue(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Outside a container, or with ``/media`` mounted, there is nothing to repair."""
    monkeypatch.setattr(history, "media_is_persistent", lambda _path: True)
    entry = await set_up_warm(hass, seed_warm_cache)
    issue_id = errors.media_not_persistent_issue_id(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    await _unload(hass, entry)


# A clip's bytes as the library writes them: MPEG-TS packets start with 0x47.
TS_BYTES: Final = b"\x47" + b"\x00" * 187


def _clip(**fields: Any) -> MediaClip:
    values: dict[str, Any] = {
        "video_frames": 6,
        "audio_frames": 6,
        "keyframes": 2,
        "bytes_written": 2 * len(TS_BYTES),
        "duration_s": 0.2,
        "width": 3840,
        "height": 2160,
        "resizes": 0,
        "codec": VideoCodec.HEVC,
    }
    values.update(fields)
    return MediaClip(**values)


def _producer(clip: MediaClip, chunks: int = 2) -> history.ClipProducer:
    async def produce(write: ClipWriter, _on_section: SectionCallback) -> MediaClip:
        for _ in range(chunks):
            await write(TS_BYTES)
        return clip

    return produce


def _section(index: int, codec: VideoCodec, start_s: float) -> ClipSection:
    return ClipSection(
        index=index, codec=codec, width=960, height=1080, byte_offset=0, start_s=start_s
    )


def _sectioned_producer(
    clip: MediaClip, chunks: list[list[bytes]]
) -> Callable[[ClipWriter, SectionCallback], Awaitable[MediaClip]]:
    """Announces each of ``clip.sections`` and writes its chunks, as a download does."""

    async def produce(write: ClipWriter, on_section: SectionCallback) -> MediaClip:
        for section, data in zip(clip.sections, chunks, strict=True):
            await on_section(section)
            for chunk in data:
                await write(chunk)
        return clip

    return produce


async def _failing_producer(write: ClipWriter, _on_section: SectionCallback) -> MediaClip:
    await write(TS_BYTES)
    raise DeviceTimeoutError("no keyframe")


def _history(entry: MockConfigEntry) -> history.EventHistory:
    events: history.EventHistory = entry.runtime_data.history
    return events


async def test_a_clip_is_remuxed_by_stream_copy_and_renamed_into_place(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The TS goes to a hidden part file, ffmpeg copies it into an MP4, 0644, no temp left.

    The MP4 is named by the moment given, in HA's zone, beside the stills, and its media
    id is the one Home Assistant's local media source serves.
    """
    argv_log = tmp_path / "argv.jsonl"
    monkeypatch.setenv("FAKE_FFMPEG_ARGV", str(argv_log))
    entry = await set_up_warm(hass, seed_warm_cache)
    moment = dt_util.utcnow().replace(microsecond=0)

    saved = await _history(entry).async_save_clip(
        SYNTHETIC.camera_sn, _producer(_clip()), kind="person", moment=moment
    )

    expected = history.history_path(
        history.history_dir(hass), CAMERA_NAME, dt_util.as_local(moment), "person", ".mp4"
    )
    assert saved.path == expected
    assert expected.read_bytes() == REMUX_MAGIC + TS_BYTES * 2
    assert stat.S_IMODE(expected.stat().st_mode) == 0o644
    assert [path.name for path in _files(hass)] == [expected.name]
    (args,) = [json.loads(line) for line in argv_log.read_text().splitlines()]
    assert args[:5] == ["-hide_banner", "-loglevel", "error", "-y", "-i"]
    assert args[5].endswith(".ts.part") and Path(args[5]).parent == expected.parent
    assert args[6:-1] == [
        "-map", "0", "-c", "copy", "-tag:v", "hvc1", "-movflags", "+faststart", "-f", "mp4",
    ]  # fmt: skip
    assert "-c:v" not in args, "a clip is never encoded"
    assert history.media_content_id(hass, expected) == (
        f"media-source://media_source/local/{DOMAIN}/{CAMERA_NAME}/{expected.name}"
    )
    await _unload(hass, entry)


async def test_a_clip_in_sections_is_stored_as_one_mp4_per_section_tagged_by_its_codec(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A recording whose codec changes midway: each section's TS goes to a part file of
    its own and is remuxed with its own codec's tag (``hvc1`` for HEVC only); the first
    MP4 is named by the moment, the next by the moment plus its whole seconds into the
    clip, and no temp file is left."""
    argv_log = tmp_path / "argv.jsonl"
    monkeypatch.setenv("FAKE_FFMPEG_ARGV", str(argv_log))
    entry = await set_up_warm(hass, seed_warm_cache)
    moment = dt_util.utcnow().replace(microsecond=0)
    clip = _clip(sections=(_section(0, VideoCodec.HEVC, 0.0), _section(1, VideoCodec.H264, 3.96)))
    second_ts = b"\x47SECOND-SECTION"

    saved = await _history(entry).async_save_clip(
        SYNTHETIC.camera_sn,
        _sectioned_producer(clip, [[TS_BYTES, TS_BYTES], [second_ts]]),
        kind="person",
        moment=moment,
    )

    folder = history.history_dir(hass) / CAMERA_NAME
    first = history.history_path(
        history.history_dir(hass), CAMERA_NAME, dt_util.as_local(moment), "person", ".mp4"
    )
    later = history.history_path(
        history.history_dir(hass),
        CAMERA_NAME,
        dt_util.as_local(moment + timedelta(seconds=3)),
        "person",
        ".mp4",
    )
    assert (saved.path, saved.sections) == (first, (later,))
    assert first.read_bytes() == REMUX_MAGIC + TS_BYTES * 2
    assert later.read_bytes() == REMUX_MAGIC + second_ts
    assert sorted(_files(hass)) == sorted([first, later])
    assert all(path.parent == folder for path in _files(hass))
    runs = [json.loads(line) for line in argv_log.read_text().splitlines()]
    assert ["-tag:v", "hvc1"] == runs[0][10:12]
    assert "-tag:v" not in runs[1]
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("starts", "seconds"),
    [((0.0, 3.96, 9.2), (0, 3, 9)), ((0.0, 0.4, 0.9), (0, 1, 2)), ((0.0, 1.0), (0, 1))],
    ids=["whole-seconds", "within-a-second", "one-second-in"],
)
def test_each_section_is_named_by_its_start_and_never_by_an_earlier_name(
    starts: tuple[float, ...], seconds: tuple[int, ...]
) -> None:
    """A later section takes the first name's moment plus its whole seconds into the
    clip, at least one second past the section before it."""
    first = datetime(2026, 9, 29, 6, 1, 2, 700_000, tzinfo=dt_util.UTC)
    sections = [_section(i, VideoCodec.H264, at) for i, at in enumerate(starts)]

    assert history.section_moments(first, sections) == [
        first + timedelta(seconds=s) for s in seconds
    ]


@pytest.mark.parametrize("failure", ["remux", "publish"])
async def test_a_failed_later_section_keeps_no_file(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    """The first section's MP4 is not kept when a later section fails to remux or to
    be published."""
    entry = await set_up_warm(hass, seed_warm_cache)
    clip = _clip(sections=(_section(0, VideoCodec.HEVC, 0.0), _section(1, VideoCodec.H264, 3.0)))
    later = [TS_BYTES]
    expected: type[BaseException] = OSError
    if failure == "remux":
        later = [b"not a transport stream"]
        expected = history.ClipStoreError
    else:
        real_publish = history._publish
        published: list[Path] = []

        def publish_once(tmp: Path, path: Path) -> None:
            if published:
                raise OSError("disk full")
            real_publish(tmp, path)
            published.append(path)

        monkeypatch.setattr(history, "_publish", publish_once)

    with pytest.raises(expected):
        await _history(entry).async_save_clip(
            SYNTHETIC.camera_sn,
            _sectioned_producer(clip, [[TS_BYTES], later]),
            kind="person",
        )

    assert _files(hass) == []
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("starts", "taken", "named"),
    [
        ((), (0,), (1,)),
        ((0.0, 3.0), (0, 3), (1, 4)),
        ((0.0, 3.0), (3, 4), (0, 5)),
        ((0.0, 1.0), (0, 1, 2), (3, 4)),
    ],
    ids=["one-file", "both-taken", "later-taken-twice", "first-moved-past-the-later"],
)
async def test_a_clip_never_overwrites_an_mp4_a_name_of_it_would_take(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    starts: tuple[float, ...],
    taken: tuple[int, ...],
    named: tuple[int, ...],
) -> None:
    """A name an existing MP4 holds moves on by a second, each later section's at least
    a second past the name before it; the existing files keep their bytes."""
    entry = await set_up_warm(hass, seed_warm_cache)
    moment = dt_util.utcnow().replace(microsecond=0)

    def path(seconds: int) -> Path:
        at = dt_util.as_local(moment + timedelta(seconds=seconds))
        return history.history_path(history.history_dir(hass), CAMERA_NAME, at, "person", ".mp4")

    for seconds in taken:
        path(seconds).parent.mkdir(parents=True, exist_ok=True)
        path(seconds).write_bytes(b"another recording")
    sections = tuple(_section(i, VideoCodec.H264, at) for i, at in enumerate(starts))
    clip = _clip(sections=sections)
    chunks = [[TS_BYTES] for _ in sections]
    produce = _sectioned_producer(clip, chunks) if sections else _producer(clip, 1)

    saved = await _history(entry).async_save_clip(
        SYNTHETIC.camera_sn, produce, kind="person", moment=moment
    )

    assert (saved.path, *saved.sections) == tuple(path(seconds) for seconds in named)
    assert all(path(seconds).read_bytes() == b"another recording" for seconds in taken)
    assert all(path(seconds).read_bytes() == REMUX_MAGIC + TS_BYTES for seconds in named)
    await _unload(hass, entry)


async def test_a_cancel_while_a_later_part_opens_leaves_no_part_and_no_open_file(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A save cancelled while a later section's part file is being opened closes and
    removes that part too once it is open."""
    entry = await set_up_warm(hass, seed_warm_cache)
    real_open = history._open_part
    opening, release = threading.Event(), threading.Event()
    handles: list[IO[bytes]] = []

    def open_part(folder: Path, suffix: str) -> tuple[Path, IO[bytes]]:
        if handles:
            opening.set()
            assert release.wait(5)
        part = real_open(folder, suffix)
        handles.append(part[1])
        return part

    monkeypatch.setattr(history, "_open_part", open_part)
    clip = _clip(sections=(_section(0, VideoCodec.HEVC, 0.0), _section(1, VideoCodec.H264, 3.0)))
    task = asyncio.get_running_loop().create_task(
        _history(entry).async_save_clip(
            SYNTHETIC.camera_sn,
            _sectioned_producer(clip, [[TS_BYTES], [TS_BYTES]]),
            kind="person",
        )
    )
    assert await hass.async_add_executor_job(opening.wait, 5)

    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await hass.async_block_till_done()

    assert len(handles) == 2
    assert all(handle.closed for handle in handles)
    assert _files(hass) == []
    await _unload(hass, entry)


async def test_a_cancel_during_the_rename_keeps_no_mp4_and_a_retry_takes_the_same_name(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A save cancelled while its MP4 is renamed into place removes the MP4 the rename
    left, so a retry stores one MP4 under the same name."""
    entry = await set_up_warm(hass, seed_warm_cache)
    real_publish = history._publish
    renamed, release = threading.Event(), threading.Event()

    def publish(tmp: Path, path: Path) -> None:
        real_publish(tmp, path)
        if not renamed.is_set():
            # The rename is done; its executor job has not returned yet.
            renamed.set()
            assert release.wait(5)

    monkeypatch.setattr(history, "_publish", publish)
    moment = dt_util.utcnow().replace(microsecond=0)
    task = asyncio.get_running_loop().create_task(
        _history(entry).async_save_clip(
            SYNTHETIC.camera_sn, _producer(_clip()), kind="person", moment=moment
        )
    )
    assert await hass.async_add_executor_job(renamed.wait, 5)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    await hass.async_block_till_done()
    assert _files(hass) == []

    saved = await _history(entry).async_save_clip(
        SYNTHETIC.camera_sn, _producer(_clip()), kind="person", moment=moment
    )

    expected = history.history_path(
        history.history_dir(hass), CAMERA_NAME, dt_util.as_local(moment), "person", ".mp4"
    )
    assert (saved.path, _files(hass)) == (expected, [expected])
    await _unload(hass, entry)


@pytest.mark.parametrize("codec", [VideoCodec.H264, None], ids=["h264", "no-video"])
async def test_a_clip_that_is_not_hevc_is_remuxed_without_the_hvc1_tag(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    codec: VideoCodec | None,
) -> None:
    """ffmpeg refuses ``hvc1`` on H.264: an H.264 or video-less clip keeps ffmpeg's own tag."""
    argv_log = tmp_path / "argv.jsonl"
    monkeypatch.setenv("FAKE_FFMPEG_ARGV", str(argv_log))
    entry = await set_up_warm(hass, seed_warm_cache)

    saved = await _history(entry).async_save_clip(
        SYNTHETIC.camera_sn, _producer(_clip(codec=codec)), kind="live"
    )

    assert saved.path.read_bytes() == REMUX_MAGIC + TS_BYTES * 2
    (args,) = [json.loads(line) for line in argv_log.read_text().splitlines()]
    assert args[6:-1] == ["-map", "0", "-c", "copy", "-movflags", "+faststart", "-f", "mp4"]
    await _unload(hass, entry)


async def test_a_clip_without_a_moment_is_named_by_its_own_start(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """With no moment the clip's ``started_at`` names it."""
    entry = await set_up_warm(hass, seed_warm_cache)
    started = datetime(2026, 9, 29, 6, 1, 2, tzinfo=dt_util.UTC)

    saved = await _history(entry).async_save_clip(
        SYNTHETIC.camera_sn, _producer(_clip(started_at=started)), kind="live"
    )

    assert saved.path.name == (
        f"{dt_util.as_local(started).strftime('%Y-%m-%d_%H-%M-%S')}_{CAMERA_NAME}_live.mp4"
    )
    await _unload(hass, entry)


@pytest.mark.parametrize("failure", ["ffmpeg", "producer", "incomplete"])
async def test_a_failed_clip_leaves_no_file(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    """A failed remux, a failed download or an incomplete clip keeps nothing, temp files included."""
    entry = await set_up_warm(hass, seed_warm_cache)
    produce = _producer(_clip())
    expected: type[BaseException] = history.ClipStoreError
    if failure == "ffmpeg":
        monkeypatch.setenv("FAKE_FFMPEG_FAIL", "1")
    elif failure == "producer":
        produce = _failing_producer
        expected = DeviceTimeoutError
    else:
        produce = _producer(_clip(expected_frames=40))
        expected = history.IncompleteClipError

    with pytest.raises(expected):
        await _history(entry).async_save_clip(
            SYNTHETIC.camera_sn, produce, kind="person", require_complete=True
        )

    assert _files(hass) == []
    await _unload(hass, entry)


async def test_a_clip_with_the_history_off_is_refused(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """With the history off nothing is written, not even a temp file."""
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_EVENT_HISTORY_DAYS: 0})
    with pytest.raises(history.ClipStoreError):
        await _history(entry).async_save_clip(SYNTHETIC.camera_sn, _producer(_clip()), kind="live")
    assert not history.history_dir(hass).exists()
    await _unload(hass, entry)


def test_prune_removes_expired_videos_and_stale_clip_parts(tmp_path: Path) -> None:
    """Dated ``.mp4`` files go like stills; ``.part`` files go once over a day old."""
    camera = tmp_path / "Front"
    camera.mkdir()
    old_video = camera / "2026-09-20_10-00-00_Front_person.mp4"
    kept_video = camera / "2026-09-28_10-00-00_Front_person.mp4"
    stale_part = camera / ".abc.ts.part"
    fresh_part = camera / ".def.mp4.part"
    foreign = camera / "2026-09-01 trip.mp4"  # hygiene: ok (a user file, not history)
    for path in (old_video, kept_video, stale_part, fresh_part, foreign):
        path.write_bytes(b"x")
    stale = (dt_util.utcnow() - timedelta(days=2)).timestamp()
    os.utime(stale_part, (stale, stale))

    removed = history.prune(tmp_path, date(2026, 9, 22))

    assert removed == 2
    assert sorted(path.name for path in camera.iterdir()) == sorted(
        [kept_video.name, fresh_part.name, foreign.name]
    )


async def _set_up_with_a_twin(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
) -> MockConfigEntry:
    """The synthetic camera, a twin whose name cleans to the same folder, and a third."""
    fake_cloud.devices.append(
        camera_device(TWIN_CAMERA_SN, station_sn=fake_station.serial, channel=1, name="Front!")
    )
    fake_cloud.devices.append(
        camera_device(OTHER_CAMERA_SN, station_sn=fake_station.serial, channel=2, name="Back")
    )
    return await set_up_warm(hass, seed_warm_cache)


async def test_stills_of_cameras_whose_names_collide_land_in_folders_with_serial_tails(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Colliding cameras get ``<name>_<last 4 of serial>``; a camera with no collision does not."""
    entry = await _set_up_with_a_twin(hass, fake_station, fake_cloud, seed_warm_cache)
    moment = dt_util.utcnow().replace(microsecond=0)
    serials = (SYNTHETIC.camera_sn, TWIN_CAMERA_SN, OTHER_CAMERA_SN)
    for serial in serials:
        _history(entry).async_save(serial, serial.encode(), moment, "person")
    root = history.history_dir(hass)
    local = dt_util.as_local(moment)
    expected = {
        serial: history.history_path(root, folder, local, "person")
        for serial, folder in (
            (SYNTHETIC.camera_sn, f"{CAMERA_NAME}_{SYNTHETIC.camera_sn[-4:]}"),
            (TWIN_CAMERA_SN, f"{CAMERA_NAME}_{TWIN_CAMERA_SN[-4:]}"),
            (OTHER_CAMERA_SN, "Back"),
        )
    }

    await wait_until(lambda: len(_saved(hass)) == len(serials))

    assert _files(hass) == sorted(expected.values())
    for serial, path in expected.items():
        assert path.read_bytes() == serial.encode()
    await _unload(hass, entry)


async def test_a_clip_of_a_camera_whose_name_collides_lands_in_its_tailed_folder(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A clip takes the same ``<name>_<last 4 of serial>`` folder and file name as a still."""
    entry = await _set_up_with_a_twin(hass, fake_station, fake_cloud, seed_warm_cache)
    moment = dt_util.utcnow().replace(microsecond=0)

    saved = await _history(entry).async_save_clip(
        TWIN_CAMERA_SN, _producer(_clip()), kind="person", moment=moment
    )

    folder = f"{CAMERA_NAME}_{TWIN_CAMERA_SN[-4:]}"
    assert saved.path == history.history_path(
        history.history_dir(hass), folder, dt_util.as_local(moment), "person", ".mp4"
    )
    assert [path.parent.name for path in _files(hass)] == [folder]
    await _unload(hass, entry)


async def _ask_folder(hass: HomeAssistant, hass_ws_client: Any, entity_id: str) -> dict[str, Any]:
    """The reply to the card's history folder request for ``entity_id``."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": history.WS_HISTORY_FOLDER, "entity_id": entity_id})
    reply: dict[str, Any] = await client.receive_json()
    await client.close()
    return reply


async def test_the_folder_command_answers_the_tailed_folder_the_stills_land_in(
    hass: HomeAssistant,
    hass_ws_client: Any,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Each colliding camera is answered its ``<name>_<last 4 of serial>`` folder, the one
    its still is written to; a camera with no collision its plain name."""
    entry = await _set_up_with_a_twin(hass, fake_station, fake_cloud, seed_warm_cache)
    moment = dt_util.utcnow().replace(microsecond=0)
    serials = (SYNTHETIC.camera_sn, TWIN_CAMERA_SN, OTHER_CAMERA_SN)
    for serial in serials:
        _history(entry).async_save(serial, serial.encode(), moment, "person")
    await wait_until(lambda: len(_saved(hass)) == len(serials))
    written = {path.read_bytes().decode(): path.parent.name for path in _saved(hass)}

    answered = {}
    for serial in serials:
        camera = entity_id_for(hass, "camera", serial, "camera")
        reply = await _ask_folder(hass, hass_ws_client, camera)
        assert reply["success"], reply
        answered[serial] = reply["result"]["folder"]

    expected = {
        SYNTHETIC.camera_sn: f"{CAMERA_NAME}_{SYNTHETIC.camera_sn[-4:]}",
        TWIN_CAMERA_SN: f"{CAMERA_NAME}_{TWIN_CAMERA_SN[-4:]}",
        OTHER_CAMERA_SN: "Back",
    }
    assert written == expected
    assert answered == expected
    await _unload(hass, entry)


async def test_the_folder_command_answers_the_plain_name_and_follows_a_rename(
    hass: HomeAssistant,
    hass_ws_client: Any,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The answer is taken at each request: the twin renamed away leaves the camera its
    file-safe name, renamed onto a name that cleans to the camera's adds the tail."""
    entry = await _set_up_with_a_twin(hass, fake_station, fake_cloud, seed_warm_cache)
    camera = entity_id_for(hass, "camera", SYNTHETIC.camera_sn, "camera")
    devices = dr.async_get(hass)
    twin = devices.async_get_device_by_identifier((DOMAIN, TWIN_CAMERA_SN), entry.entry_id)
    assert twin is not None

    devices.async_update_device(twin.id, name_by_user="Side gate")
    plain = await _ask_folder(hass, hass_ws_client, camera)
    devices.async_update_device(twin.id, name_by_user="Front?")
    tailed = await _ask_folder(hass, hass_ws_client, camera)

    assert plain["result"] == {"folder": CAMERA_NAME}
    assert tailed["result"] == {"folder": f"{CAMERA_NAME}_{SYNTHETIC.camera_sn[-4:]}"}
    await _unload(hass, entry)


async def test_the_folder_command_refuses_other_entities_and_an_unloaded_account(
    hass: HomeAssistant,
    hass_ws_client: Any,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``not_found`` for an entity that is not one of its cameras, ``unavailable`` while
    the camera's account is not loaded."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera = entity_id_for(hass, "camera", SYNTHETIC.camera_sn, "camera")
    button = entity_id_for(hass, "button", SYNTHETIC.camera_sn, CAPTURE_LIVE_IMAGE_KEY)

    other = await _ask_folder(hass, hass_ws_client, button)
    await _unload(hass, entry)
    unloaded = await _ask_folder(hass, hass_ws_client, camera)

    assert not other["success"] and other["error"]["code"] == "not_found", other
    assert not unloaded["success"] and unloaded["error"]["code"] == "unavailable", unloaded


async def test_the_folder_command_answers_a_user_who_is_not_an_admin(
    hass: HomeAssistant,
    hass_ws_client: Any,
    hass_read_only_access_token: str,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A dashboard user without admin rights gets the folder too: the card asks for every
    user that can browse the media folder."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera = entity_id_for(hass, "camera", SYNTHETIC.camera_sn, "camera")
    client = await hass_ws_client(hass, hass_read_only_access_token)
    await client.send_json_auto_id({"type": history.WS_HISTORY_FOLDER, "entity_id": camera})
    reply = await client.receive_json()
    await client.close()

    assert reply["success"], reply
    assert reply["result"] == {"folder": CAMERA_NAME}
    await _unload(hass, entry)
