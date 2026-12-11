"""Live view and live image over a WebRTC live call for a camera behind a HomeBase 3 that
the eufy app streams that way (eufy-home-security 0.4.26, with the WebRTC stations option).

The library grades such a camera's live stream declared, opens it on the live call and
takes its live image there (``Station.image_sources`` offers ``LIVE``): the camera gets
its stream, a Capture live image button and a background live still, both from
``Station.async_camera_image`` under the WebRTC live call's own cap, in the station's
WebRTC lane beside its P2P jobs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Final, cast

import pytest
from conftest import add_entry, detection_event, now_ms, set_up_warm, wait_until
from eufy_home_security import (
    CameraImage,
    DetectionType,
    EufySecurity,
    ImageSource,
    Station,
    UnsupportedError,
    VideoCodec,
    entity_unique_id,
)
from eufy_home_security.devices import Evidence, Support
from eufy_home_security.devices.recipes import LIVE_OPEN_TIMEOUT
from eufy_home_security.rtc.client import ANSWER_TIMEOUT
from eufy_home_security.rtc.failover import RELOGIN_WAIT
from eufy_home_security.rtc.live_call import STOP_TIMEOUT
from eufy_home_security.rtc.live_stream import FIRST_FRAME_TIMEOUT
from eufy_home_security.rtc.session import ICE_TIMEOUT
from eufy_home_security.station import FRESH_KEYFRAME_WINDOW
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from eufy_home_security.testing.cloud import camera_device
from eufy_home_security.testing.rtc import LICENSE
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button import SERVICE_PRESS
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.camera import CameraEntityFeature
from homeassistant.const import ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_home_security import const, detections, runtime, snapshots
from custom_components.eufy_home_security.const import (
    CAMERA_KEY,
    CAPTURE_LIVE_IMAGE_KEY,
    CONF_LIVE_SNAPSHOT,
    CONF_WEBRTC_STATIONS,
    DOMAIN,
    REFRESH_IMAGE_KEY,
)
from custom_components.eufy_home_security.snapshots import SnapshotManager

# A Video Doorbell S4 behind the fake HomeBase 3, whose firmware the eufy app streams it
# over WebRTC on: synthetic serial.
DOORBELL_SN: Final = "T8215P1000000003"
# A doorbell whose live commands ride the station's data call as well: synthetic serial.
DATA_CALL_DOORBELL_SN: Final = "T8223P1000000004"
# A Video Doorbell C45, whose live open names the player's view mode: synthetic serial.
VIEW_MODE_DOORBELL_SN: Final = "T8217P1000000005"
# A media cap sits above the library's worst case by at most this much.
CAP_MARGIN: Final = 5.0
# The doorbell's detection thumbnail.
DOORBELL_THUMBNAIL: Final = b"\xff\xd8DOOR-THUMBNAIL\xff\xd9"


@pytest.fixture
def fake_cloud(fake_station: FakeStation) -> FakeCloud:
    """The HomeBase 3 with its WebRTC inputs, its camera and the doorbell."""
    cloud = FakeCloud.for_stations(fake_station)
    cloud.devices[0] |= {
        "p2p_license": LICENSE,
        "signaling_servers": ["127.0.0.1"],
        "webrtc_sdk_version": "1.0",
    }
    cloud.devices.append(camera_device(DOORBELL_SN, name="Door"))
    cloud.devices.append(camera_device(DATA_CALL_DOORBELL_SN, name="Gate"))
    cloud.devices.append(camera_device(VIEW_MODE_DOORBELL_SN, name="Porch"))
    return cloud


@pytest.fixture
def live_requests(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The serials a background live still was asked for; nothing is queued."""
    asked: list[str] = []

    def record(_self: SnapshotManager, _station: Station, device_sn: str) -> None:
        asked.append(device_sn)

    monkeypatch.setattr(SnapshotManager, "async_request_live", record)
    return asked


def _entity_id(hass: HomeAssistant, domain: str, serial: str, key: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(domain, DOMAIN, entity_unique_id(serial, key))


def _streams(hass: HomeAssistant, serial: str) -> bool:
    entity_id = _entity_id(hass, CAMERA_DOMAIN, serial, CAMERA_KEY)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return bool(state.attributes[ATTR_SUPPORTED_FEATURES] & CameraEntityFeature.STREAM)


async def _ask_still(hass: HomeAssistant, serial: str) -> None:
    """Home Assistant asks the camera entity for its image (it has none yet)."""
    entity_id = _entity_id(hass, CAMERA_DOMAIN, serial, CAMERA_KEY)
    assert entity_id is not None
    entity = hass.data[CAMERA_DOMAIN].get_entity(entity_id)
    assert entity is not None
    assert await entity.async_camera_image() is None


@pytest.mark.parametrize("serial", [DOORBELL_SN, DATA_CALL_DOORBELL_SN, VIEW_MODE_DOORBELL_SN])
async def test_with_the_option_on_the_doorbell_streams_and_takes_live_images(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    live_requests: list[str],
    serial: str,
) -> None:
    """The doorbell's camera offers a stream and the stream manager serves it; it gets a
    Capture live image button and asks for a live still, as the HomeBase's P2P camera."""
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True})
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    assert station.live_support(serial).support is Support.DECLARED
    assert ImageSource.LIVE in station.image_sources(serial)
    assert snapshots.over_webrtc(station, serial)
    assert not snapshots.over_webrtc(station, SYNTHETIC.camera_sn)

    assert _streams(hass, serial)
    stream_manager = runtime.streaming(entry)
    assert stream_manager is not None
    assert stream_manager.has_camera(serial)
    for camera in (serial, SYNTHETIC.camera_sn):
        assert _entity_id(hass, BUTTON_DOMAIN, camera, CAPTURE_LIVE_IMAGE_KEY) is not None, camera
        assert _entity_id(hass, BUTTON_DOMAIN, camera, REFRESH_IMAGE_KEY) is not None, camera

    await _ask_still(hass, serial)
    await _ask_still(hass, SYNTHETIC.camera_sn)
    assert live_requests == [serial, SYNTHETIC.camera_sn]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("serial", [DOORBELL_SN, DATA_CALL_DOORBELL_SN, VIEW_MODE_DOORBELL_SN])
async def test_with_the_option_off_the_doorbell_offers_no_stream(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    live_requests: list[str],
    serial: str,
) -> None:
    """Without the WebRTC opt-in the library refuses the open: no stream, no button."""
    entry = await set_up_warm(hass, seed_warm_cache)
    assert not _streams(hass, serial)
    assert _entity_id(hass, BUTTON_DOMAIN, serial, CAPTURE_LIVE_IMAGE_KEY) is None
    await _ask_still(hass, serial)
    assert live_requests == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(("option", "kept"), [(True, True), (False, False)], ids=["on", "off"])
async def test_a_capture_row_of_an_earlier_setup_follows_the_option(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    option: bool,
    kept: bool,
) -> None:
    """The doorbell's Capture live image row stays with the option on (the library takes
    its live image) and is forgotten with it off (no live stream); the P2P camera's stays."""
    registry = er.async_get(hass)
    seed_warm_cache()
    entry = add_entry(hass, options={CONF_WEBRTC_STATIONS: option})
    for serial in (DOORBELL_SN, SYNTHETIC.camera_sn):
        registry.async_get_or_create(
            BUTTON_DOMAIN,
            DOMAIN,
            entity_unique_id(serial, CAPTURE_LIVE_IMAGE_KEY),
            config_entry=entry,
        )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (
        _entity_id(hass, BUTTON_DOMAIN, DOORBELL_SN, CAPTURE_LIVE_IMAGE_KEY) is not None
    ) is kept
    assert _entity_id(hass, BUTTON_DOMAIN, SYNTHETIC.camera_sn, CAPTURE_LIVE_IMAGE_KEY) is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _record_images(
    monkeypatch: pytest.MonkeyPatch, delay: float
) -> tuple[list[str], list[str], list[VideoCodec | None]]:
    """The serials of every live ``Station.async_camera_image`` call and of every
    ``Station.async_snapshot`` call, and the codec of every decode, from now on. An image
    answers after ``delay`` seconds with an H.264 keyframe; a snapshot raises as the library
    does for a WebRTC-streamed camera."""
    images: list[str] = []
    stills: list[str] = []
    codecs: list[VideoCodec | None] = []

    async def camera_image(_self: Station, device_sn: str, source: Any, **_kw: Any) -> Any:
        assert source is ImageSource.LIVE
        images.append(device_sn)
        await asyncio.sleep(delay)
        return CameraImage.keyframe(
            source=ImageSource.LIVE, device_sn=device_sn, data=b"key", codec=VideoCodec.H264
        )

    async def snapshot(_self: Station, device_sn: str, **_kw: Any) -> bytes:
        stills.append(device_sn)
        await asyncio.sleep(delay)
        raise UnsupportedError("streamed over WebRTC")

    async def decode(_command: Any, _keyframe: bytes, codec: VideoCodec | None, *_a: Any) -> bytes:
        codecs.append(codec)
        return b"\xff\xd8jpeg"

    monkeypatch.setattr(Station, "async_camera_image", camera_image)
    monkeypatch.setattr(Station, "async_snapshot", snapshot)
    monkeypatch.setattr(snapshots, "async_keyframe_to_jpeg", decode)
    return images, stills, codecs


async def _press(hass: HomeAssistant, serial: str, key: str) -> None:
    button = _entity_id(hass, BUTTON_DOMAIN, serial, key)
    assert button is not None
    await hass.services.async_call(
        BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: button}, blocking=True
    )


async def test_a_capture_press_on_the_doorbell_gets_the_webrtc_live_calls_cap(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A library call slower than the P2P live image cap lands for the doorbell, whose
    image comes from its live call under that call's longer cap, and fails for the P2P
    camera."""
    monkeypatch.setattr(snapshots, "LIVE_IMAGE_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(snapshots, "RTC_LIVE_IMAGE_TIMEOUT_SECONDS", 1.5)
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True})
    manager = entry.runtime_data.snapshots
    images, _stills, _codecs = _record_images(monkeypatch, delay=0.6)

    for serial in (DOORBELL_SN, SYNTHETIC.camera_sn):
        await _press(hass, serial, CAPTURE_LIVE_IMAGE_KEY)
        await wait_until(lambda serial=serial: serial in images)
        await wait_until(lambda: not manager.busy, timeout=10)

    assert manager.source_for(DOORBELL_SN) == "live"
    assert manager.source_for(SYNTHETIC.camera_sn) is None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_doorbells_background_still_comes_from_its_live_call(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """With the live snapshot option, the doorbell's still is a live image of its live call
    (``async_snapshot`` refuses it), under that call's cap and decoded as the call's codec;
    the P2P camera's stays a snapshot under the keyframe cap."""
    monkeypatch.setattr(snapshots, "LIVE_SNAPSHOT_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(snapshots, "LIVE_IMAGE_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(snapshots, "RTC_LIVE_IMAGE_TIMEOUT_SECONDS", 1.5)
    entry = await set_up_warm(
        hass,
        seed_warm_cache,
        options={CONF_WEBRTC_STATIONS: True, CONF_LIVE_SNAPSHOT: True},
    )
    manager = entry.runtime_data.snapshots
    images, stills, codecs = _record_images(monkeypatch, delay=0.6)

    await _ask_still(hass, DOORBELL_SN)
    await _ask_still(hass, SYNTHETIC.camera_sn)
    await wait_until(lambda: SYNTHETIC.camera_sn in stills)
    await wait_until(lambda: not manager.busy, timeout=10)

    assert images == [DOORBELL_SN]
    assert stills == [SYNTHETIC.camera_sn]
    assert codecs == [VideoCodec.H264]
    assert manager.source_for(DOORBELL_SN) == "live"
    assert manager.source_for(SYNTHETIC.camera_sn) is None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@dataclass
class _HeldImages:
    """Every ``Station.async_camera_image`` call (serial, source); the doorbells' live
    images wait for ``release``, and ``cancelled`` names those cancelled while waiting."""

    calls: list[tuple[str, ImageSource]] = field(default_factory=list)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    cancelled: list[str] = field(default_factory=list)


@pytest.fixture
def held_images(monkeypatch: pytest.MonkeyPatch) -> Iterator[_HeldImages]:
    """Live images of the doorbells held until released (at teardown at the latest);
    every other image answers at once with an H.264 keyframe of its source."""
    held = _HeldImages()

    async def camera_image(
        _self: Station, device_sn: str, source: ImageSource, **_kw: Any
    ) -> CameraImage:
        held.calls.append((device_sn, source))
        if source is ImageSource.LIVE and device_sn in (DOORBELL_SN, DATA_CALL_DOORBELL_SN):
            try:
                await held.release.wait()
            except asyncio.CancelledError:
                held.cancelled.append(device_sn)
                raise
        return CameraImage.keyframe(
            source=source, device_sn=device_sn, data=b"key", codec=VideoCodec.H264
        )

    async def decode(*_args: Any) -> bytes:
        return b"\xff\xd8jpeg"

    monkeypatch.setattr(Station, "async_camera_image", camera_image)
    monkeypatch.setattr(snapshots, "async_keyframe_to_jpeg", decode)
    yield held
    held.release.set()


@pytest.mark.parametrize("pressed", [True, False], ids=["capture", "live-still"])
async def test_a_p2p_image_of_another_camera_runs_while_a_webrtc_live_image_is_held(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    held_images: _HeldImages,
    pressed: bool,
) -> None:
    """A live image on the doorbell's live call (a Capture press or the background still)
    holds only the station's WebRTC lane: the P2P camera's Refresh image on the same
    HomeBase runs and lands meanwhile."""
    entry = await set_up_warm(
        hass,
        seed_warm_cache,
        options={CONF_WEBRTC_STATIONS: True, CONF_LIVE_SNAPSHOT: not pressed},
    )
    manager = entry.runtime_data.snapshots

    if pressed:
        await _press(hass, DOORBELL_SN, CAPTURE_LIVE_IMAGE_KEY)
    else:
        await _ask_still(hass, DOORBELL_SN)
    await wait_until(lambda: (DOORBELL_SN, ImageSource.LIVE) in held_images.calls)
    await _press(hass, SYNTHETIC.camera_sn, REFRESH_IMAGE_KEY)
    await wait_until(lambda: manager.source_for(SYNTHETIC.camera_sn) is not None)
    assert manager.source_for(DOORBELL_SN) is None

    held_images.release.set()
    await wait_until(lambda: not manager.busy)
    assert manager.source_for(DOORBELL_SN) == "live"
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _push_doorbell_thumbnail(entry: MockConfigEntry, fake_station: FakeStation) -> None:
    """A detection on the doorbell whose thumbnail it shows (no trigger frame)."""
    fake_station.images["/zx/door.jpg"] = DOORBELL_THUMBNAIL
    entry.runtime_data.router.handle(
        detection_event(
            DetectionType.PERSON, t_ms=now_ms(), device_sn=DOORBELL_SN, thumb_path="/zx/door.jpg"
        )
    )


@pytest.mark.parametrize("job", ["refresh", "detection"])
async def test_the_doorbells_own_images_run_while_its_live_image_is_held(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    fake_station: FakeStation,
    held_images: _HeldImages,
    job: str,
) -> None:
    """The WebRTC lane takes only the doorbell's live images: its own Refresh image and its
    detection image run in the station's P2P lane and land while its live image is held."""
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True})
    manager = entry.runtime_data.snapshots

    await _press(hass, DOORBELL_SN, CAPTURE_LIVE_IMAGE_KEY)
    await wait_until(lambda: (DOORBELL_SN, ImageSource.LIVE) in held_images.calls)
    if job == "refresh":
        await _press(hass, DOORBELL_SN, REFRESH_IMAGE_KEY)
        await wait_until(lambda: manager.source_for(DOORBELL_SN) is not None)
        assert manager.source_for(DOORBELL_SN) != "live"
    else:
        _push_doorbell_thumbnail(entry, fake_station)
        await wait_until(lambda: manager.image_for(DOORBELL_SN) == DOORBELL_THUMBNAIL)

    held_images.release.set()
    await wait_until(lambda: not manager.busy)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_background_live_still_never_replaces_a_detection_that_landed_meanwhile(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    fake_station: FakeStation,
    held_images: _HeldImages,
) -> None:
    """A detection image of the doorbell that lands while its background live still is held
    on the live call stays: the still, fetched for a camera without an image, is dropped."""
    entry = await set_up_warm(
        hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True, CONF_LIVE_SNAPSHOT: True}
    )
    manager = entry.runtime_data.snapshots

    await _ask_still(hass, DOORBELL_SN)
    await wait_until(lambda: (DOORBELL_SN, ImageSource.LIVE) in held_images.calls)
    _push_doorbell_thumbnail(entry, fake_station)
    await wait_until(lambda: manager.image_for(DOORBELL_SN) == DOORBELL_THUMBNAIL)
    shown = manager.source_for(DOORBELL_SN)
    assert shown not in (None, "live")

    held_images.release.set()
    await wait_until(lambda: not manager.busy)
    assert manager.image_for(DOORBELL_SN) == DOORBELL_THUMBNAIL
    assert manager.source_for(DOORBELL_SN) == shown
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_stations_webrtc_live_images_run_one_at_a_time(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    held_images: _HeldImages,
) -> None:
    """The live images of two doorbells behind one HomeBase run in turn in its WebRTC lane:
    the second doorbell's waits for the first's, and a second press on the first joins its
    running job."""
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True})
    manager = entry.runtime_data.snapshots
    first = (DOORBELL_SN, ImageSource.LIVE)
    second = (DATA_CALL_DOORBELL_SN, ImageSource.LIVE)

    await _press(hass, DOORBELL_SN, CAPTURE_LIVE_IMAGE_KEY)
    await wait_until(lambda: first in held_images.calls)
    await _press(hass, DATA_CALL_DOORBELL_SN, CAPTURE_LIVE_IMAGE_KEY)
    await _press(hass, DOORBELL_SN, CAPTURE_LIVE_IMAGE_KEY)
    await asyncio.sleep(0.2)
    assert held_images.calls == [first]

    held_images.release.set()
    await wait_until(lambda: not manager.busy)
    assert held_images.calls == [first, second]
    assert manager.source_for(DOORBELL_SN) == manager.source_for(DATA_CALL_DOORBELL_SN) == "live"
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_stopping_the_snapshots_cancels_a_held_webrtc_live_image(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    held_images: _HeldImages,
) -> None:
    """The unload's stop of the snapshot manager cancels the doorbell's live image held on
    its live call, before the stop returns; nothing is shown."""
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True})
    manager = entry.runtime_data.snapshots

    await _press(hass, DOORBELL_SN, CAPTURE_LIVE_IMAGE_KEY)
    await wait_until(lambda: (DOORBELL_SN, ImageSource.LIVE) in held_images.calls)
    await manager.async_stop()
    assert held_images.cancelled == [DOORBELL_SN]
    assert not manager.busy
    assert manager.source_for(DOORBELL_SN) is None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _rtc_call() -> float:
    """The library's worst case for placing one WebRTC call and opening the live view on
    it: the answer, ICE, the live open and one re-login after a 480 (two attempts, each
    under ``RELOGIN_WAIT``)."""
    return ANSWER_TIMEOUT + ICE_TIMEOUT + LIVE_OPEN_TIMEOUT + 2 * RELOGIN_WAIT


def test_the_webrtc_live_image_cap_covers_a_view_open_its_keyframe_and_an_own_call() -> None:
    """The worst case of a live image on a live call: a T8223 or T8224's data call (answer
    and ICE) before each live call; the wait for a live view still opening and its
    keyframe; that view ending first, then the image's own call with its first frame,
    keyframe window and stop. The cap sits a few seconds above it, for full resolution
    too (no hold applies there)."""
    data_call = ANSWER_TIMEOUT + ICE_TIMEOUT
    view = data_call + _rtc_call() + FIRST_FRAME_TIMEOUT
    own = data_call + _rtc_call() + FIRST_FRAME_TIMEOUT + FRESH_KEYFRAME_WINDOW + STOP_TIMEOUT
    bound = view + own
    assert const.RTC_LIVE_IMAGE_TIMEOUT_SECONDS == 435
    for full in (False, True):
        assert 0 < snapshots.capture_timeout(full, rtc=True) - bound <= CAP_MARGIN


def _stand_in(live: Support, sources: tuple[ImageSource, ...] | None) -> Station:
    """A station exposing only what ``has_live_image`` reads; ``sources`` None raises
    as for a device whose record names no channel."""

    def image_sources(_serial: str) -> tuple[ImageSource, ...]:
        if sources is None:
            raise UnsupportedError("no channel")
        return sources

    stand_in: Any = SimpleNamespace(
        live_support=lambda _serial: Evidence(live, "stand-in"), image_sources=image_sources
    )
    return cast("Station", stand_in)


@pytest.mark.parametrize(
    ("live", "sources", "expected"),
    [
        (Support.DECLARED, (ImageSource.THUMBNAIL, ImageSource.LIVE), True),
        (Support.DECLARED, (ImageSource.THUMBNAIL, ImageSource.TRIGGER_FRAME), False),
        (Support.UNKNOWN, (ImageSource.THUMBNAIL, ImageSource.LIVE), False),
        (Support.DECLARED, None, False),
    ],
    ids=["live-image", "rtc-live-only", "no-stream", "no-channel"],
)
def test_a_live_image_needs_a_live_stream_and_the_live_source(
    live: Support, sources: tuple[ImageSource, ...] | None, expected: bool
) -> None:
    assert detections.has_live_image(_stand_in(live, sources), DOORBELL_SN) is expected
