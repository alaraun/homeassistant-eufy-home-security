"""Readable lock settings the library does not list as settings.

A standalone T8520 reports auto-lock and the other lock parameters in its cloud
snapshot. The entities read those values and cannot write them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Final

import pytest
from conftest import entity_id_for, set_up_warm, state_of, wait_until
from eufy_home_security.p2p.messages import STANDALONE_RECEIPT_LEN
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.eufy_home_security.const import DOMAIN
from custom_components.eufy_home_security.lock_settings import (
    read_bool,
    read_number,
    read_sound,
)

LOCK_SN: Final = "T8520P0000000002"
DEVICE_TYPE: Final = 51

pytestmark = pytest.mark.usefixtures("built_clients")


@pytest.fixture
async def fake_station() -> AsyncIterator[FakeStation]:
    station = FakeStation(
        serial=LOCK_SN,
        cipher_id=98,
        receipt_len=STANDALONE_RECEIPT_LEN,
        guard_mode=1,
        params={DEVICE_TYPE: {6000: "4", 6001: "67"}, 255: {1216: "Lock"}},
    )
    await station.start()
    yield station
    station.stop()


@pytest.fixture
def fake_cloud(fake_station: FakeStation) -> FakeCloud:
    return FakeCloud(
        devices=[
            {
                "device_sn": LOCK_SN,
                "device_type": DEVICE_TYPE,
                "device_name": "Door",
                "parent_sn": LOCK_SN,
                "device_channel": DEVICE_TYPE,
                "p2p_did": SYNTHETIC.did,
                "local_ip": SYNTHETIC.station_ip,
                "params": [{"param_type": 6001, "param_value": "67", "update_time": 1.7e9}],
            }
        ],
        owner_ids={LOCK_SN: fake_station.account_id},
        cipher_keys={LOCK_SN: fake_station.ecc_private_key_hex},
    )


def _seed(cloud: FakeCloud) -> None:
    for param, value in (
        (6500, "1"),
        (6501, "0"),
        (6505, "2"),
        (6600, "60"),
        (6601, "22:00"),
        (6603, "5"),
    ):
        cloud.devices[0].setdefault("params", []).append(
            {"param_type": param, "param_value": value, "update_time": 1.7e9}
        )


def test_decode_helpers() -> None:
    assert read_bool("1") is True
    assert read_bool("0") is False
    assert read_bool("maybe") is None
    assert read_number("60") == 60
    assert read_sound("2") == "Medium"


async def test_a_standalone_lock_reads_its_reported_settings(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
) -> None:
    _seed(fake_cloud)
    await set_up_warm(hass, seed_warm_cache)
    auto_lock = entity_id_for(hass, BINARY_SENSOR_DOMAIN, LOCK_SN, "auto_lock")
    schedule = entity_id_for(hass, BINARY_SENSOR_DOMAIN, LOCK_SN, "auto_lock_schedule")
    timer = entity_id_for(hass, SENSOR_DOMAIN, LOCK_SN, "auto_lock_timer")
    sound = entity_id_for(hass, SENSOR_DOMAIN, LOCK_SN, "lock_sound")
    start = entity_id_for(hass, SENSOR_DOMAIN, LOCK_SN, "auto_lock_schedule_start")
    attempts = entity_id_for(hass, SENSOR_DOMAIN, LOCK_SN, "wrong_try_attempts")
    registry = er.async_get(hass)
    for entity_id in (auto_lock, schedule, timer, sound, start, attempts):
        registry.async_update_entity(entity_id, disabled_by=None)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    auto_lock = entity_id_for(hass, BINARY_SENSOR_DOMAIN, LOCK_SN, "auto_lock")
    schedule = entity_id_for(hass, BINARY_SENSOR_DOMAIN, LOCK_SN, "auto_lock_schedule")
    timer = entity_id_for(hass, SENSOR_DOMAIN, LOCK_SN, "auto_lock_timer")
    sound = entity_id_for(hass, SENSOR_DOMAIN, LOCK_SN, "lock_sound")
    start = entity_id_for(hass, SENSOR_DOMAIN, LOCK_SN, "auto_lock_schedule_start")
    attempts = entity_id_for(hass, SENSOR_DOMAIN, LOCK_SN, "wrong_try_attempts")
    await wait_until(lambda: state_of(hass, auto_lock) == STATE_ON)
    assert state_of(hass, schedule) == STATE_OFF
    assert state_of(hass, timer) == "60"
    assert state_of(hass, sound) == "Medium"
    assert state_of(hass, start) == "22:00"
    assert state_of(hass, attempts) == "5"
    assert registry.async_get(auto_lock) is not None
    assert registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, f"{LOCK_SN}_lock_volume") is None
