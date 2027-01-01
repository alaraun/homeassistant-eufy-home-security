"""Tests for a camera with presets but no pan/tilt steps (T8423): it turns to a stored
preset and refuses every preset edit and every step."""

from typing import Any

import pytest
from conftest import entity_id_for, set_up_warm
from eufy_home_security.p2p.messages import STANDALONE_RECEIPT_LEN
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.eufy_home_security import detections
from custom_components.eufy_home_security.const import DOMAIN

SN = "T8423P0000000001"
CHANNEL = 0


@pytest.fixture
async def fake_station():
    s = FakeStation(
        serial=SN,
        receipt_len=STANDALONE_RECEIPT_LEN,
        params={CHANNEL: {1142: "-40"}, 255: {1216: "Floodlight"}},
    )
    await s.start()
    yield s
    s.stop()


@pytest.fixture
def fake_cloud(fake_station: FakeStation) -> FakeCloud:
    return FakeCloud(
        devices=[
            {
                "device_sn": SN,
                "device_type": 38,
                "device_name": "Floodlight",
                "parent_sn": SN,
                "device_channel": CHANNEL,
                "p2p_did": SYNTHETIC.did,
                "local_ip": SYNTHETIC.station_ip,
                "params": [{"param_type": 1216, "param_value": "Floodlight", "update_time": 1.7e9}],
            }
        ],
        owner_ids={SN: fake_station.account_id},
        cipher_keys={SN: fake_station.ecc_private_key_hex},
    )


async def _call(hass: HomeAssistant, action: str, **data: Any) -> None:
    await hass.services.async_call(
        DOMAIN,
        action,
        {"entity_id": entity_id_for(hass, "camera", SN, "camera"), **data},
        blocking=True,
    )


async def test_goto_preset_turns_a_camera_without_pan_tilt_steps(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SN].station
    assert detections.has_preset_entities(station, SN) is True
    assert detections.has_pan_tilt_control(station, SN) is False
    buttons = er.async_get(hass).async_get_entity_id
    assert buttons("button", DOMAIN, f"{SN}_refresh_presets") is not None
    assert buttons("button", DOMAIN, f"{SN}_pan_left") is None

    await _call(hass, "goto_preset", preset=1)

    assert fake_station.preset_gotos == [1]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_goto_preset_refuses_a_slot_the_camera_has_not_set(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    await entry.runtime_data.coordinators[SN].station.async_refresh_presets(SN)

    with pytest.raises(ServiceValidationError) as exc:
        await _call(hass, "goto_preset", preset=7)

    assert exc.value.translation_key == "preset_not_set"
    assert fake_station.preset_gotos == []
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("action", "data", "translation_key"),
    [
        ("save_preset", {}, "preset_save_unsupported"),
        ("save_preset", {"preset": 1}, "preset_save_unsupported"),
        ("delete_preset", {"preset": 1}, "preset_delete_unsupported"),
        ("delete_preset", {"preset": 7}, "preset_delete_unsupported"),
        ("pan_tilt", {"direction": "left"}, "pan_tilt_unsupported"),
        ("zoom", {"direction": "in"}, "pan_tilt_unsupported"),
    ],
)
async def test_every_preset_edit_and_step_is_refused_and_sends_nothing(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    action: str,
    data: dict[str, Any],
    translation_key: str,
) -> None:
    """A named slot too: the error says what the camera cannot do, not that the slot is
    unknown."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await entry.runtime_data.coordinators[SN].station.async_refresh_presets(SN)
    sent = len(fake_station.doorbell_payloads)

    with pytest.raises(ServiceValidationError) as exc:
        await _call(hass, action, **data)

    assert exc.value.translation_key == translation_key
    assert len(fake_station.doorbell_payloads) == sent
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
