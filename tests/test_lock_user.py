"""Who last operated a lock: ``changed_by`` on the lock, and the Lock operation event.

A lock or unlock push names the operation. The tests hand real library
``SecurityEvent`` instances to the client, so the library orders the push and emits
``LockStateChanged`` the same way it does for a live push. The library lifts
``person_name`` and names the method on ``lock_method``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Final

import pytest
from conftest import entity_id_for, now_ms, set_up_warm, state_of, wait_until
from eufy_home_security import EventSource, FrameCipher, LockMethod, SecurityEvent
from eufy_home_security.push.decode import decode_push
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation, camera_device
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.lock.const import ATTR_CHANGED_BY
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_home_security.const import (
    ATTR_AUTHENTICATED,
    ATTR_LOCK_SOURCE,
    ATTR_PERSON_NAME,
    ATTR_RAW_VALUE,
    ATTR_TRIGGERED_AT,
    DOMAIN,
    LOCK_KEY,
    LOCK_OPERATION_EVENT_KEY,
)
from custom_components.eufy_home_security.lock_ops import (
    changed_by,
    is_lock_operation,
    lock_source,
    lock_user_name,
)

LOCK_SN: Final = "T8520P0000000001"
LOCK_NAME: Final = "Side Door"
LOCK_CHANNEL: Final = 1
FINGERPRINT_UNLOCK: Final = 260
APP_LOCK: Final = 264
AUTO_UNLOCK: Final = 258
AUTO_LOCK: Final = 265
NFC_UNLOCK: Final = 270
MANUAL_LOCK: Final = 257
# The lock-state parameter of a lock behind a HomeBase (library guide, Locks).
LOCK_STATE_PARAM: Final = 1912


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
    serial: str = LOCK_SN,
    station_sn: str = SYNTHETIC.station_sn,
    nick_name: str | None = None,
    person_name: str | None = None,
    t_ms: int | None = None,
    unique_id: str | None = None,
    pic_url: str | None = None,
) -> SecurityEvent:
    """A cloud lock push, decoded as the library decodes one."""
    inner: dict[str, object] = {
        "msg_type": 1,
        "event_type": event_type,
        "device_sn": serial,
        "station_sn": station_sn,
    }
    if nick_name is not None:
        inner["nick_name"] = nick_name
    if person_name is not None:
        inner["person_name"] = person_name
    if t_ms is not None:
        inner["event_time"] = t_ms
    if unique_id is not None:
        inner["unique_id"] = unique_id
    if pic_url is not None:
        inner["pic_url"] = pic_url
    return decode_push({"payload": json.dumps(inner), "app_tab": "eufy_security"})


async def _push(hass: HomeAssistant, entry: MockConfigEntry, event: SecurityEvent) -> None:
    """Deliver a push through the library, as the cloud listener does."""
    entry.runtime_data.eufy._on_push(event)
    await hass.async_block_till_done()


def test_a_lifted_person_name_is_who_operated_the_lock() -> None:
    event = _lock_push(FINGERPRINT_UNLOCK, person_name="Alex")
    assert is_lock_operation(event)
    assert lock_user_name(event) == "Alex"
    assert lock_source(event) == LockMethod.FINGERPRINT.value
    assert changed_by(event) == "Alex"


def test_a_lock_nick_name_is_lifted_as_the_person() -> None:
    event = _lock_push(FINGERPRINT_UNLOCK, nick_name="Alex")
    assert event.person_name == "Alex"
    assert changed_by(event) == "Alex"


@pytest.mark.parametrize(
    ("event_type", "method"),
    [
        (MANUAL_LOCK, "manual"),
        (AUTO_UNLOCK, "automatic"),
        (AUTO_LOCK, "automatic"),
        (FINGERPRINT_UNLOCK, "fingerprint"),
        (APP_LOCK, "app"),
        (NFC_UNLOCK, "nfc"),
    ],
)
def test_a_push_without_a_user_shows_the_library_method(event_type: int, method: str) -> None:
    event = _lock_push(event_type)
    assert lock_user_name(event) is None
    assert lock_source(event) == method
    assert changed_by(event) == method


def test_a_jammed_push_is_no_lock_operation() -> None:
    event = SecurityEvent(
        source=EventSource.CLOUD,
        station_sn=SYNTHETIC.station_sn,
        device_sn=LOCK_SN,
        event_type=517,
        frame_cipher=None,
    )
    assert not is_lock_operation(event)


@pytest.mark.usefixtures("built_clients")
async def test_only_a_lock_gets_the_lock_operation_event(
    hass: HomeAssistant, fake_station: FakeStation, seed_warm_cache: Callable[..., None]
) -> None:
    await set_up_warm(hass, seed_warm_cache)
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id(EVENT_DOMAIN, DOMAIN, f"{LOCK_SN}_{LOCK_OPERATION_EVENT_KEY}")
        is not None
    )
    assert registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, f"{LOCK_SN}_person_name") is None
    camera = SYNTHETIC.camera_sn
    assert (
        registry.async_get_entity_id(EVENT_DOMAIN, DOMAIN, f"{camera}_{LOCK_OPERATION_EVENT_KEY}")
        is None
    )


@pytest.mark.usefixtures("built_clients")
async def test_a_fingerprint_unlock_shows_who_and_fires_the_lock_operation_event(
    hass: HomeAssistant, fake_station: FakeStation, seed_warm_cache: Callable[..., None]
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    lock_entity = entity_id_for(hass, LOCK_DOMAIN, LOCK_SN, LOCK_KEY)
    event_id = entity_id_for(hass, EVENT_DOMAIN, LOCK_SN, LOCK_OPERATION_EVENT_KEY)

    t_ms = now_ms()
    event = _lock_push(FINGERPRINT_UNLOCK, person_name="Alex", t_ms=t_ms)
    await _push(hass, entry, event)
    await wait_until(
        lambda: (
            (state := hass.states.get(lock_entity)) is not None
            and state.attributes.get(ATTR_CHANGED_BY) == "Alex"
        )
    )

    fired = hass.states.get(event_id)
    assert fired is not None
    assert fired.attributes.get("event_type") == "unlocked"
    assert fired.attributes[ATTR_PERSON_NAME] == "Alex"
    assert fired.attributes[ATTR_LOCK_SOURCE] == "fingerprint"
    assert fired.attributes[ATTR_AUTHENTICATED] is True
    assert fired.attributes[ATTR_TRIGGERED_AT] == dt_util.utc_from_timestamp(t_ms / 1000).isoformat(
        timespec="milliseconds"
    )


@pytest.mark.usefixtures("built_clients")
async def test_a_later_lock_replaces_who_last_operated_it(
    hass: HomeAssistant, fake_station: FakeStation, seed_warm_cache: Callable[..., None]
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    lock_entity = entity_id_for(hass, LOCK_DOMAIN, LOCK_SN, LOCK_KEY)
    await _push(hass, entry, _lock_push(FINGERPRINT_UNLOCK, person_name="Alex", t_ms=now_ms()))
    await wait_until(
        lambda: (
            (state := hass.states.get(lock_entity)) is not None
            and state.attributes.get(ATTR_CHANGED_BY) == "Alex"
        )
    )
    await _push(hass, entry, _lock_push(APP_LOCK, person_name="Sam", t_ms=now_ms() + 1))
    await wait_until(
        lambda: (
            (state := hass.states.get(lock_entity)) is not None
            and state.attributes.get(ATTR_CHANGED_BY) == "Sam"
        )
    )


@pytest.mark.usefixtures("built_clients")
async def test_a_late_push_does_not_replace_who_last_operated_the_lock(
    hass: HomeAssistant, fake_station: FakeStation, seed_warm_cache: Callable[..., None]
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    lock_entity = entity_id_for(hass, LOCK_DOMAIN, LOCK_SN, LOCK_KEY)
    now = now_ms()
    await _push(hass, entry, _lock_push(FINGERPRINT_UNLOCK, person_name="Alex", t_ms=now))
    await wait_until(
        lambda: (
            (state := hass.states.get(lock_entity)) is not None
            and state.attributes.get(ATTR_CHANGED_BY) == "Alex"
        )
    )
    await _push(hass, entry, _lock_push(APP_LOCK, person_name="Sam", t_ms=now - 60_000))
    state = hass.states.get(lock_entity)
    assert state is not None
    assert state.state == "unlocked"
    assert state.attributes.get(ATTR_CHANGED_BY) == "Alex"


@pytest.mark.usefixtures("built_clients")
async def test_an_unauthenticated_push_does_not_name_who_operated_the_lock(
    hass: HomeAssistant, fake_station: FakeStation, seed_warm_cache: Callable[..., None]
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    lock_entity = entity_id_for(hass, LOCK_DOMAIN, LOCK_SN, LOCK_KEY)
    event_id = entity_id_for(hass, EVENT_DOMAIN, LOCK_SN, LOCK_OPERATION_EVENT_KEY)
    await _push(hass, entry, _lock_push(FINGERPRINT_UNLOCK, person_name="Alex", t_ms=now_ms()))
    await wait_until(
        lambda: (
            (state := hass.states.get(lock_entity)) is not None
            and state.attributes.get(ATTR_CHANGED_BY) == "Alex"
        )
    )
    forged = SecurityEvent(
        source=EventSource.P2P,
        station_sn=SYNTHETIC.station_sn,
        device_sn=LOCK_SN,
        event_type=APP_LOCK,
        person_name="Mallory",
        event_time_ms=now_ms() + 1,
        frame_cipher=FrameCipher.ECB,
    )
    assert forged.authenticated is False
    await _push(hass, entry, forged)
    await wait_until(lambda: state_of(hass, lock_entity) == "locked")
    state = hass.states.get(lock_entity)
    assert state is not None
    assert state.attributes.get(ATTR_CHANGED_BY) is None
    fired = hass.states.get(event_id)
    assert fired is not None
    assert fired.attributes[ATTR_AUTHENTICATED] is False


@pytest.mark.usefixtures("built_clients")
async def test_a_report_that_repeats_the_state_keeps_who_operated_the_lock(
    hass: HomeAssistant, fake_station: FakeStation, seed_warm_cache: Callable[..., None]
) -> None:
    """A HomeBase report that still says unlocked does not clear ``changed_by``."""
    entry = await set_up_warm(hass, seed_warm_cache)
    lock_entity = entity_id_for(hass, LOCK_DOMAIN, LOCK_SN, LOCK_KEY)
    await _push(hass, entry, _lock_push(FINGERPRINT_UNLOCK, person_name="Alex", t_ms=now_ms()))
    await wait_until(
        lambda: (
            (state := hass.states.get(lock_entity)) is not None
            and state.attributes.get(ATTR_CHANGED_BY) == "Alex"
        )
    )
    fake_station.params.setdefault(LOCK_CHANNEL, {})[LOCK_STATE_PARAM] = "3"
    fake_station.send_param_dump()
    # The raw value shows once the HomeBase's report was taken.
    await wait_until(
        lambda: (
            (state := hass.states.get(lock_entity)) is not None
            and state.attributes.get(ATTR_RAW_VALUE) == "3"
        )
    )
    state = hass.states.get(lock_entity)
    assert state is not None
    assert state.state == "unlocked"
    assert state.attributes.get(ATTR_CHANGED_BY) == "Alex"


@pytest.mark.usefixtures("built_clients")
async def test_a_state_change_without_a_push_clears_changed_by(
    hass: HomeAssistant, fake_station: FakeStation, seed_warm_cache: Callable[..., None]
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    lock_entity = entity_id_for(hass, LOCK_DOMAIN, LOCK_SN, LOCK_KEY)
    await _push(hass, entry, _lock_push(FINGERPRINT_UNLOCK, person_name="Alex", t_ms=now_ms()))
    await wait_until(
        lambda: (
            (state := hass.states.get(lock_entity)) is not None
            and state.attributes.get(ATTR_CHANGED_BY) == "Alex"
        )
    )
    fake_station.params.setdefault(LOCK_CHANNEL, {})[LOCK_STATE_PARAM] = "4"
    fake_station.send_param_dump()
    await wait_until(lambda: state_of(hass, lock_entity) == "locked")
    state = hass.states.get(lock_entity)
    assert state is not None
    assert state.attributes.get(ATTR_CHANGED_BY) is None


@pytest.mark.usefixtures("built_clients")
async def test_a_second_copy_after_a_late_push_keeps_who_operated_the_lock(
    hass: HomeAssistant, seed_warm_cache: Callable[..., None]
) -> None:
    """Alex's push, a late one of Sam the library drops, then the copy of Alex's push."""
    entry = await set_up_warm(hass, seed_warm_cache)
    lock_entity = entity_id_for(hass, LOCK_DOMAIN, LOCK_SN, LOCK_KEY)
    now = now_ms()
    alex = _lock_push(FINGERPRINT_UNLOCK, person_name="Alex", t_ms=now, unique_id="a" * 32)
    sam = _lock_push(FINGERPRINT_UNLOCK, person_name="Sam", t_ms=now - 60_000, unique_id="b" * 32)
    copy = _lock_push(
        FINGERPRINT_UNLOCK,
        person_name="Alex",
        t_ms=now,
        unique_id="a" * 32,
        pic_url="https://picture.example/a.jpg",
    )
    for event in (alex, sam, copy):
        await _push(hass, entry, event)
    state = hass.states.get(lock_entity)
    assert state is not None
    assert state.attributes.get(ATTR_CHANGED_BY) == "Alex"
