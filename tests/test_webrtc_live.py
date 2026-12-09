"""Live view over a WebRTC live call for a camera behind a HomeBase 3 that the eufy app
streams that way (eufy-home-security 0.4.25, with the WebRTC stations option).

The library grades such a camera's live stream declared and opens it on the live call,
but takes no live image there (``Station.image_sources`` leaves ``LIVE`` out): the camera
gets its stream and no Capture live image button or background live still.
"""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, Final, cast

import pytest
from conftest import add_entry, set_up_warm
from eufy_home_security import (
    EufySecurity,
    ImageSource,
    Station,
    UnsupportedError,
    entity_unique_id,
)
from eufy_home_security.devices import Evidence, Support
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from eufy_home_security.testing.cloud import camera_device
from eufy_home_security.testing.rtc import LICENSE
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.camera import CameraEntityFeature
from homeassistant.const import ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.eufy_home_security import detections, runtime
from custom_components.eufy_home_security.const import (
    CAMERA_KEY,
    CAPTURE_LIVE_IMAGE_KEY,
    CONF_WEBRTC_STATIONS,
    DOMAIN,
    REFRESH_IMAGE_KEY,
)
from custom_components.eufy_home_security.snapshots import SnapshotManager

# A Video Doorbell S4 behind the fake HomeBase 3, whose firmware the eufy app streams it
# over WebRTC on: synthetic serial.
DOORBELL_SN: Final = "T8215P1000000003"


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


async def test_with_the_option_on_the_doorbell_streams_without_a_live_image(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    live_requests: list[str],
) -> None:
    """The doorbell's camera offers a stream and the stream manager serves it; it gets no
    Capture live image button and asks for no live still, while the HomeBase's P2P camera
    keeps both."""
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True})
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    assert station.live_support(DOORBELL_SN).support is Support.DECLARED
    assert ImageSource.LIVE not in station.image_sources(DOORBELL_SN)

    assert _streams(hass, DOORBELL_SN)
    stream_manager = runtime.streaming(entry)
    assert stream_manager is not None
    assert stream_manager.has_camera(DOORBELL_SN)
    for serial, capture in ((DOORBELL_SN, False), (SYNTHETIC.camera_sn, True)):
        assert (_entity_id(hass, BUTTON_DOMAIN, serial, CAPTURE_LIVE_IMAGE_KEY) is not None) is (
            capture
        ), serial
        assert _entity_id(hass, BUTTON_DOMAIN, serial, REFRESH_IMAGE_KEY) is not None, serial

    await _ask_still(hass, DOORBELL_SN)
    await _ask_still(hass, SYNTHETIC.camera_sn)
    assert live_requests == [SYNTHETIC.camera_sn]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_with_the_option_off_the_doorbell_offers_no_stream(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    live_requests: list[str],
) -> None:
    """Without the WebRTC opt-in the library refuses the open: no stream, no button."""
    entry = await set_up_warm(hass, seed_warm_cache)
    assert not _streams(hass, DOORBELL_SN)
    assert _entity_id(hass, BUTTON_DOMAIN, DOORBELL_SN, CAPTURE_LIVE_IMAGE_KEY) is None
    await _ask_still(hass, DOORBELL_SN)
    assert live_requests == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_capture_row_of_an_earlier_setup_is_removed(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A Capture live image row the doorbell got before (a release that built it for every
    streaming camera) is forgotten at setup, while the P2P camera's stays."""
    registry = er.async_get(hass)
    seed_warm_cache()
    entry = add_entry(hass, options={CONF_WEBRTC_STATIONS: True})
    for serial in (DOORBELL_SN, SYNTHETIC.camera_sn):
        registry.async_get_or_create(
            BUTTON_DOMAIN,
            DOMAIN,
            entity_unique_id(serial, CAPTURE_LIVE_IMAGE_KEY),
            config_entry=entry,
        )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert _entity_id(hass, BUTTON_DOMAIN, DOORBELL_SN, CAPTURE_LIVE_IMAGE_KEY) is None
    assert _entity_id(hass, BUTTON_DOMAIN, SYNTHETIC.camera_sn, CAPTURE_LIVE_IMAGE_KEY) is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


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
