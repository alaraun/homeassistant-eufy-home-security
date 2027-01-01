"""The live view of a doorbell on its own that the eufy app reaches only over WebRTC.

End to end on the library's loopback ``FakeRtcStation``: the doorbell is its own station, its
live view rides a live call beside the station's data link, with sound and talkback.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import urlparse

import pytest
from conftest import entity_id_for, now_ms, set_guard_mode, set_up_warm, wait_until
from eufy_home_security import (
    EufySecurity,
    GuardMode,
    ImageSource,
    LiveAudio,
    VideoCodec,
    redact_serial,
)
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from eufy_home_security.testing.cloud import station_device
from eufy_home_security.testing.rtc import LICENSE, FakeRtcStation
from eufy_home_security.testing.rtc_media import START_LIVE, START_SINGLE, FakeLiveDevice
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button import SERVICE_PRESS
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.camera import CameraEntityFeature, async_get_stream_source
from homeassistant.const import ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator
from test_standalone import _cloud_push, _person_push

from custom_components.eufy_home_security import runtime
from custom_components.eufy_home_security.const import (
    CAMERA_KEY,
    CAPTURE_LIVE_IMAGE_KEY,
    CONF_CAMERA_IMAGE,
    CONF_LIVE_SNAPSHOT,
    CONF_WEBRTC_STATIONS,
)
from custom_components.eufy_home_security.diagnostics import async_get_config_entry_diagnostics
from custom_components.eufy_home_security.snapshots import StillSource

CHANNEL: Final = 2
_TALK: Final = "eufy_home_security/talkback"


@dataclass(frozen=True)
class Door:
    """A doorbell on its own: a synthetic serial and a firmware the app reaches over WebRTC."""

    serial: str
    firmware: str


# Its talk commands ride the station's data link, or (T8223) the live call.
S4: Final = Door("T8215P4000000001", "1.0.0.0")
C31: Final = Door("T8223P4000000001", "3.4.0.8")

pytestmark = pytest.mark.parametrize("door", [S4, C31], ids=["T8215", "T8223"])


@pytest.fixture
def live_device() -> FakeLiveDevice:
    return FakeLiveDevice(VideoCodec.H264, audio=True, solo=True)


@pytest.fixture
async def fake_door(door: Door, live_device: FakeLiveDevice) -> AsyncIterator[FakeRtcStation]:
    """The started doorbell; it refused no packet of the client."""
    server = FakeRtcStation(serial=door.serial, live_device=live_device, command_channel=CHANNEL)
    set_guard_mode(server.station, int(GuardMode.HOME))
    await server.start()
    yield server
    await server.close()
    assert (server.refused, live_device.refused) == ([], [])


@pytest.fixture
def fake_cloud(fake_station: FakeStation, fake_door: FakeRtcStation, door: Door) -> FakeCloud:
    """The usual HomeBase and the doorbell with its WebRTC inputs, on a German account."""
    cloud = FakeCloud.for_stations(fake_station)
    cloud.client_country = "DE"
    cloud.country_regions = {"DE": "eu"}
    cloud.devices.append(
        station_device(door.serial, name="Door", standalone=True)
        | {
            "device_channel": CHANNEL,
            "p2p_license": LICENSE,
            "signaling_servers": ["127.0.0.1"],
            "webrtc_sdk_version": "1.3.0",
            "main_sw_version": door.firmware,
        }
    )
    cloud.owner_ids[door.serial] = SYNTHETIC.account_id
    return cloud


@pytest.fixture
def client_options(fake_door: FakeRtcStation) -> dict[str, Any]:
    """The library's test seam that points the WebRTC link at the loopback fake."""
    return {
        "_rtc_options": {
            "ice_factory": fake_door.ice_factory,
            "signaling_port": fake_door.port,
            "heartbeat_interval": 0,
        }
    }


def _opens(device: FakeLiveDevice) -> int:
    """How many live opens the doorbell took."""
    return sum(command in (START_LIVE, START_SINGLE) for _, command in device.taken)


async def test_a_doorbell_on_its_own_streams_with_sound_and_takes_live_images(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
    live_device: FakeLiveDevice,
    door: Door,
) -> None:
    """Its camera offers a stream that carries the camera's sound, and Capture live image
    places a live call of its own once the view has closed."""
    entry = await set_up_warm(
        hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True, CONF_LIVE_SNAPSHOT: False}
    )
    camera = entity_id_for(hass, CAMERA_DOMAIN, door.serial, CAMERA_KEY)
    state = hass.states.get(camera)
    assert state is not None
    assert state.attributes[ATTR_SUPPORTED_FEATURES] & CameraEntityFeature.STREAM
    manager = runtime.streaming(entry)
    assert manager is not None
    broadcast = manager.broadcast(door.serial)
    assert broadcast is not None

    url = await async_get_stream_source(hass, camera)
    assert url is not None
    parts = urlparse(url)
    client = await hass_client_no_auth()
    async with asyncio.timeout(20):
        view = await client.get(f"{parts.path}?{parts.query}")
        assert view.status == 200
        assert (await view.content.readexactly(188))[0] == 0x47
        await wait_until(lambda: broadcast.live_audio is LiveAudio.AAC_LC)
        view.close()
        await wait_until(lambda: not broadcast.running)
        assert _opens(live_device) == 1

        snapshots = entry.runtime_data.snapshots
        button = entity_id_for(hass, BUTTON_DOMAIN, door.serial, CAPTURE_LIVE_IMAGE_KEY)
        await hass.services.async_call(
            BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: button}, blocking=True
        )
        await wait_until(lambda: not snapshots.busy)
        assert _opens(live_device) == 2
    station = entry.runtime_data.coordinators[door.serial].station
    assert set(station.image_sources(door.serial)) == {ImageSource.THUMBNAIL, ImageSource.LIVE}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_card_talks_to_a_doorbell_on_its_own(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_ws_client: WebSocketGenerator,
    live_device: FakeLiveDevice,
    door: Door,
) -> None:
    """The microphone's audio reaches the doorbell on its live call, and leaving the talk
    keeps the view."""
    entry = await set_up_warm(
        hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True, CONF_LIVE_SNAPSHOT: False}
    )
    camera = entity_id_for(hass, CAMERA_DOMAIN, door.serial, CAMERA_KEY)
    manager = runtime.streaming(entry)
    assert manager is not None
    broadcast = manager.broadcast(door.serial)
    assert broadcast is not None
    card = await hass_ws_client(hass)
    await card.send_json({"id": 1, "type": f"{_TALK}/status", "entity_id": camera})
    status = (await card.receive_json())["result"]
    assert (status["available"], status["blocked"]) == (True, None)

    live = broadcast.subscribe()
    try:
        async with asyncio.timeout(20):
            assert await anext(live)
            await card.send_json(
                {"id": 2, "type": f"{_TALK}/start", "entity_id": camera, "sample_rate": 16000}
            )
            assert (await card.receive_json())["success"]
            ready = (await card.receive_json())["event"]
            assert ready["state"] == "ready", ready
            pcm = base64.b64encode(bytes(2 * ready["frame_samples"])).decode()
            msg_id = 3
            while not live_device.heard:
                await card.send_json(
                    {
                        "id": msg_id,
                        "type": f"{_TALK}/audio",
                        "entity_id": camera,
                        "token": ready["token"],
                        "pcm": pcm,
                    }
                )
                assert (await card.receive_json())["success"]
                msg_id += 1
                await asyncio.sleep(0.02)
            await card.send_json({"id": msg_id, "type": "unsubscribe_events", "subscription": 2})
            assert (await card.receive_json())["success"]
            assert await anext(live)
            assert broadcast.running
    finally:
        await live.aclose()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(("mode", "opens"), [("hd", 1), ("hd_only", 1), ("thumbnail", 0)])
async def test_a_detection_takes_one_live_picture_unless_thumbnail_only(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    live_device: FakeLiveDevice,
    door: Door,
    mode: str,
    opens: int,
) -> None:
    """A detection wakes the doorbell for one live call, whose picture it shows."""
    entry = await set_up_warm(
        hass,
        seed_warm_cache,
        options={
            CONF_WEBRTC_STATIONS: True,
            CONF_LIVE_SNAPSHOT: False,
            CONF_CAMERA_IMAGE: mode,
        },
    )
    data = entry.runtime_data
    push = data.eufy.deduplicator.admit(_cloud_push(_person_push(now_ms(), "a" * 32)))
    assert push is not None
    data.router.handle(
        dataclasses.replace(push, station_sn=door.serial, device_sn=door.serial, channel=CHANNEL)
    )
    async with asyncio.timeout(20):
        await wait_until(lambda: not data.snapshots.busy)
    assert _opens(live_device) == opens
    shown = data.snapshots.source_for(door.serial)
    assert shown is (StillSource.DETECTION_LIVE if opens else None)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_diagnostics_know_no_picture_size_over_webrtc(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
    door: Door,
) -> None:
    """A WebRTC live call's frames carry no size: unknown, never 0x0 with no change."""
    entry = await set_up_warm(
        hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True, CONF_LIVE_SNAPSHOT: False}
    )
    url = await async_get_stream_source(
        hass, entity_id_for(hass, CAMERA_DOMAIN, door.serial, CAMERA_KEY)
    )
    assert url is not None
    parts = urlparse(url)
    client = await hass_client_no_auth()
    async with asyncio.timeout(20):
        view = await client.get(f"{parts.path}?{parts.query}")
        assert (await view.content.readexactly(188))[0] == 0x47
    label = redact_serial(door.serial)
    block = (await async_get_config_entry_diagnostics(hass, entry))["stations"][label]
    assert block["live_views"] == {label: {"running": True, "size": None, "size_changes": None}}
    view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
