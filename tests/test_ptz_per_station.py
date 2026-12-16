"""Pan/tilt, preset and zoom entities follow ``Station.ptz_support``: the camera on its
station, not the model alone."""

from collections.abc import AsyncIterator
from typing import Any, Final

import pytest
from conftest import set_up_warm
from eufy_home_security.devices import Capability, Support, profile_for_serial
from eufy_home_security.testing import SYNTHETIC, FakeCloud
from eufy_home_security.testing.rtc import LICENSE, FakeRtcStation
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.eufy_home_security import detections
from custom_components.eufy_home_security.const import (
    CONF_WEBRTC_STATIONS,
    DEFAULT_PRESET_KEY,
    DOMAIN,
    LIVE_PRESET_KEY,
    LIVE_ZOOM_KEY,
    PAN_LEFT_KEY,
    REFRESH_PRESETS_KEY,
)

# An eufyCam S4 (T8172): its handler pans, tilts and zooms only behind a HomeBase.
SN: Final = "T8172P0000000001"
CHANNEL: Final = 0
_PTZ_CAPABILITIES: Final = (Capability.PTZ_CONTROL, Capability.PTZ_PRESETS, Capability.PTZ_ZOOM)


def standalone_entry() -> dict[str, Any]:
    """The camera listed as its own station, with the inputs its WebRTC link needs."""
    return {
        "device_sn": SN,
        "device_type": 89,
        "device_name": "Solo",
        "parent_sn": SN,
        "device_channel": CHANNEL,
        "p2p_did": SYNTHETIC.did,
        "local_ip": SYNTHETIC.station_ip,
        "p2p_license": LICENSE,
        "signaling_servers": ["127.0.0.1"],
        "webrtc_sdk_version": "1.0",
        "params": [{"param_type": 1216, "param_value": "Solo", "update_time": 1.7e9}],
    }


@pytest.fixture
async def fake_rtc() -> AsyncIterator[FakeRtcStation]:
    """The camera's loopback WebRTC link: the eufy app reaches a T8172 on its own only so."""
    server = FakeRtcStation(serial=SN)
    server.station.params = {CHANNEL: {1142: "-40"}, 255: {1216: "Solo"}}
    await server.start()
    yield server
    await server.close()
    assert server.refused == []


@pytest.fixture
def fake_cloud(fake_rtc: FakeRtcStation) -> FakeCloud:
    return FakeCloud(devices=[standalone_entry()], owner_ids={SN: SYNTHETIC.account_id})


@pytest.fixture
def client_options(fake_rtc: FakeRtcStation) -> dict[str, Any]:
    """The library's test seam that points the WebRTC link at the loopback fake."""
    return {
        "_rtc_options": {
            "ice_factory": fake_rtc.ice_factory,
            "signaling_port": fake_rtc.port,
            "tcp_ports": (fake_rtc.tcp_port,),
        }
    }


async def test_a_standalone_camera_gets_no_ptz_entities_its_model_declares_behind_a_homebase(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients
) -> None:
    """The model's profile declares all three; on its own (a station the eufy app reaches
    only over WebRTC, served with the WebRTC stations option) the library sends none of
    them."""
    profile = profile_for_serial(SN)
    assert profile is not None
    assert all(profile.support(c) is Support.DECLARED for c in _PTZ_CAPABILITIES)
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True})
    # Built over WebRTC: no P2P fake answers for this serial.
    station = entry.runtime_data.coordinators[SN].station

    grades = [station.ptz_support(SN, c) for c in _PTZ_CAPABILITIES]
    assert all(grade.support is Support.UNKNOWN for grade in grades)
    # The WebRTC route decides here, not the model's handler.
    assert all("over WebRTC" in grade.source for grade in grades), grades
    assert detections.has_pan_tilt_control(station, SN) is False
    assert detections.has_preset_entities(station, SN) is False
    assert detections.has_zoom(station, SN) is False
    keys = {
        entity.unique_id.split("_", 1)[1]
        for entity in er.async_get(hass).entities.values()
        if entity.platform == DOMAIN and entity.unique_id.startswith(f"{SN}_")
    }
    assert not keys & {
        DEFAULT_PRESET_KEY,
        LIVE_PRESET_KEY,
        LIVE_ZOOM_KEY,
        PAN_LEFT_KEY,
        REFRESH_PRESETS_KEY,
    }

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_webrtc_camera_on_its_own_is_not_woken_by_the_poll(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_rtc
) -> None:
    """A camera on its own reached only over WebRTC is an on-demand station: the scheduled
    poll returns its held state and sends it nothing, and it gets no storage schedule."""
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True})
    coordinator = entry.runtime_data.coordinators[SN]
    assert coordinator.station.connects_on_demand is True
    assert SN not in entry.runtime_data.storage
    sent = len(fake_rtc.commands)

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success
    assert len(fake_rtc.commands) == sent

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
