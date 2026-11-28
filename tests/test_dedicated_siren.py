"""The dedicated siren's HA controls, driven through the development library."""

from collections.abc import Callable

import pytest
from conftest import (
    entity_id_for,
    set_up_warm,
    state_of,
    wait_until,
)
from eufy_home_security import EufySecurity
from eufy_home_security.station import siren_loop
from eufy_home_security.testing import (
    SYNTHETIC,
    FakeCloud,
    FakeStation,
    camera_device,
)
from homeassistant.components.siren import SirenEntityFeature
from homeassistant.const import ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.eufy_home_security.const import SIREN_KEY, TEST_SIREN_KEY

SIREN_SN = "T8970" + SYNTHETIC.camera_sn[5:]


def pair_siren(fake: FakeStation, cloud: FakeCloud) -> None:
    device = camera_device(SIREN_SN, station_sn=fake.serial, channel=36, name="Wireless siren")
    device["device_type"] = 21
    cloud.devices.append(device)
    fake.params[36] = {1131: "1", 1825: "0", 61008: "0"}


def commands(fake: FakeStation) -> list[int]:
    return [
        obj["cmd"]
        for obj in fake.received
        if obj.get("mChannel") == 36 and obj["cmd"] in (1826, 1871)
    ]


async def test_dedicated_siren_controls(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    pair_siren(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)

    siren = entity_id_for(hass, "siren", SIREN_SN, SIREN_KEY)
    button = entity_id_for(hass, "button", SIREN_SN, TEST_SIREN_KEY)

    try:
        assert state_of(hass, siren) == "off"
        state = hass.states.get(siren)
        assert state is not None
        assert state.attributes[ATTR_SUPPORTED_FEATURES] == (
            SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF
        )

        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
        await hass.async_block_till_done()

        assert commands(fake_station) == [1826]
        assert state_of(hass, siren) == "off"

        await hass.services.async_call("siren", "turn_on", {"entity_id": siren}, blocking=True)
        await hass.async_block_till_done()
        assert state_of(hass, siren) == "on"

        with pytest.raises(HomeAssistantError) as error:
            await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
        assert error.value.translation_key == "siren_busy"

        await hass.services.async_call("siren", "turn_off", {"entity_id": siren}, blocking=True)
        await hass.async_block_till_done()

        assert state_of(hass, siren) == "off"
        assert commands(fake_station) == [1826, 1826, 1871]
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_dedicated_siren_automatic_cutoff(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(siren_loop, "SIREN_REPEAT_INTERVAL", 0.2)
    monkeypatch.setattr(siren_loop, "SIREN_REPEAT_DURATION", 0.8)

    pair_siren(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    siren = entity_id_for(hass, "siren", SIREN_SN, SIREN_KEY)

    try:
        await hass.services.async_call("siren", "turn_on", {"entity_id": siren}, blocking=True)
        await hass.async_block_till_done()

        assert state_of(hass, siren) == "on"
        await wait_until(lambda: state_of(hass, siren) == "off")

        transmitted = commands(fake_station)
        assert transmitted.count(1826) >= 2
        assert transmitted.count(1871) == 1
        assert transmitted[-1] == 1871
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
