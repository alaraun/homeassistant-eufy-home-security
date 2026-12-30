"""Who last operated a lock: the Person name sensor and the Lock event.

A lock or unlock push names the operation in ``event_type``. The tests hand real
library ``SecurityEvent`` instances to the router, as ``test_event.py`` does. The
library lifts ``person_name``; a lock push that names the user only in ``nick_name``
falls back to the source until the library lifts that field.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Final

import pytest
from conftest import entity_id_for, now_ms, set_up_warm, state_of, wait_until
from eufy_home_security import EventSource, SecurityEvent
from eufy_home_security.push.decode import decode_push
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation, camera_device
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_home_security.const import (
    ATTR_LOCK_ACTION,
    ATTR_LOCK_SOURCE,
    ATTR_PERSON_NAME,
    DOMAIN,
    LOCK_OPERATION_EVENT_KEY,
    PERSON_NAME_KEY,
)
from custom_components.eufy_home_security.lock_ops import (
    is_lock_operation,
    lock_source,
    lock_user_name,
    person_name_state,
)

LOCK_SN: Final = "T8520P0000000001"
LOCK_NAME: Final = "Side Door"
LOCK_CHANNEL: Final = 1
FINGERPRINT_UNLOCK: Final = 260
APP_LOCK: Final = 264
AUTO_LOCK: Final = 265

pytestmark = pytest.mark.usefixtures("built_clients")


@pytest.fixture
def fake_cloud(fake_station: FakeStation) -> FakeCloud:
    """The fake HomeBase with its camera and a smart lock on channel 1."""
    cloud = FakeCloud.for_stations(fake_station)
    cloud.devices.append(
        camera_device(LOCK_SN, station_sn=fake_station.serial, channel=LOCK_CHANNEL, name=LOCK_NAME)
    )
    return cloud


def _lock_push(
    event_type: int,
    *,
    nick_name: str | None = None,
    person_name: str | None = None,
    t_ms: int | None = None,
) -> SecurityEvent:
    """A cloud lock push, decoded as the library decodes one."""
    inner: dict[str, object] = {
        "msg_type": 1,
        "event_type": event_type,
        "device_sn": LOCK_SN,
        "station_sn": SYNTHETIC.station_sn,
    }
    if nick_name is not None:
        inner["nick_name"] = nick_name
    if person_name is not None:
        inner["person_name"] = person_name
    if t_ms is not None:
        inner["event_time"] = t_ms
    event = decode_push({"payload": json.dumps(inner), "app_tab": "eufy_security"})
    return event


async def _handle(hass: HomeAssistant, entry: MockConfigEntry, event: SecurityEvent) -> None:
    entry.runtime_data.router.handle(event)
    await hass.async_block_till_done()


def test_a_lifted_person_name_is_who_operated_the_lock() -> None:
    event = _lock_push(FINGERPRINT_UNLOCK, person_name="Alex")
    assert is_lock_operation(event)
    assert lock_user_name(event) == "Alex"
    assert lock_source(event) == "fingerprint"
    assert person_name_state(event) == "Alex"


def test_a_lock_nick_name_is_not_lifted_so_the_source_shows() -> None:
    """The library lifts ``nick_name`` only on an identified-person detection."""
    event = _lock_push(FINGERPRINT_UNLOCK, nick_name="Alex")
    assert event.person_name is None
    assert lock_user_name(event) is None
    assert person_name_state(event) == "Fingerprint"


def test_an_auto_lock_without_a_user_shows_the_source() -> None:
    event = _lock_push(AUTO_LOCK)
    assert lock_user_name(event) is None
    assert person_name_state(event) == "Auto lock"


def test_a_jammed_push_is_no_lock_operation() -> None:
    event = SecurityEvent(
        source=EventSource.CLOUD,
        station_sn=SYNTHETIC.station_sn,
        device_sn=LOCK_SN,
        event_type=517,
        frame_cipher=None,
    )
    assert not is_lock_operation(event)


async def test_only_a_lock_gets_the_person_name_sensor_and_lock_event(
    hass: HomeAssistant, fake_station: FakeStation, seed_warm_cache: Callable[..., None]
) -> None:
    await set_up_warm(hass, seed_warm_cache)
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, f"{LOCK_SN}_{PERSON_NAME_KEY}")
        is not None
    )
    assert (
        registry.async_get_entity_id(EVENT_DOMAIN, DOMAIN, f"{LOCK_SN}_{LOCK_OPERATION_EVENT_KEY}")
        is not None
    )
    camera = SYNTHETIC.camera_sn
    assert (
        registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, f"{camera}_{PERSON_NAME_KEY}") is None
    )


async def test_a_fingerprint_unlock_shows_who_and_fires_the_lock_event(
    hass: HomeAssistant, fake_station: FakeStation, seed_warm_cache: Callable[..., None]
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    sensor_id = entity_id_for(hass, SENSOR_DOMAIN, LOCK_SN, PERSON_NAME_KEY)
    event_id = entity_id_for(hass, EVENT_DOMAIN, LOCK_SN, LOCK_OPERATION_EVENT_KEY)
    assert state_of(hass, sensor_id) == STATE_UNKNOWN

    t_ms = now_ms()
    await _handle(hass, entry, _lock_push(FINGERPRINT_UNLOCK, person_name="Alex", t_ms=t_ms))
    await wait_until(lambda: state_of(hass, sensor_id) == "Alex")
    sensor = hass.states.get(sensor_id)
    assert sensor is not None
    assert sensor.attributes[ATTR_PERSON_NAME] == "Alex"
    assert sensor.attributes[ATTR_LOCK_ACTION] == "unlocked"
    assert sensor.attributes[ATTR_LOCK_SOURCE] == "fingerprint"

    fired = hass.states.get(event_id)
    assert fired is not None
    assert fired.attributes.get("event_type") == "unlocked"
    assert fired.attributes[ATTR_PERSON_NAME] == "Alex"
    assert fired.attributes[ATTR_LOCK_SOURCE] == "fingerprint"


async def test_a_later_lock_replaces_who_last_operated_it(
    hass: HomeAssistant, fake_station: FakeStation, seed_warm_cache: Callable[..., None]
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    sensor_id = entity_id_for(hass, SENSOR_DOMAIN, LOCK_SN, PERSON_NAME_KEY)
    await _handle(hass, entry, _lock_push(FINGERPRINT_UNLOCK, person_name="Alex", t_ms=now_ms()))
    await wait_until(lambda: state_of(hass, sensor_id) == "Alex")
    await _handle(hass, entry, _lock_push(APP_LOCK, person_name="Sam", t_ms=now_ms() + 1))
    await wait_until(lambda: state_of(hass, sensor_id) == "Sam")
    sensor = hass.states.get(sensor_id)
    assert sensor is not None
    assert sensor.attributes[ATTR_LOCK_ACTION] == "locked"
    assert sensor.attributes[ATTR_LOCK_SOURCE] == "app"
