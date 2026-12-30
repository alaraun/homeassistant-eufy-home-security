"""Detection events: what a camera detected, fired once per occurrence.

Events are tested end to end through the library's ``FakeStation``: a push
travels over loopback UDP through the real library, its de-duplicator and the
router, then the dispatcher, to the entity. Events the fake cannot push (a current
trigger time, a station message) are real library ``SecurityEvent`` instances handed
to the router, never a hand-written fake.

No test here uses ``freezer``: it freezes the monotonic clock the loopback sessions
depend on, and a FakeStation-backed entry hangs under it (measured).
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Never

import pytest
from conftest import (
    PUSHED_THUMB_PATH,
    SENSOR_SN,
    add_motion_sensor,
    alarm_changed,
    detection_event,
    entity_id_for,
    now_ms,
    record_states,
    set_up_warm,
    station_event,
    wait_until,
)
from eufy_home_security import (
    AlarmChanged,
    AlarmStopSource,
    ArmingSource,
    DetectedEventsCounted,
    DetectionType,
    EufySecurity,
    FrameCipher,
    PushMessageType,
    RecordedEventsCounted,
    SecurityEvent,
    Station,
    entity_unique_id,
)
from eufy_home_security.devices import DeviceKind
from eufy_home_security.models import PARAM_DETECTED_EVENTS, PARAM_RECORDED_EVENTS
from eufy_home_security.p2p import FrameType
from eufy_home_security.p2p.session import StationSession
from eufy_home_security.push.decode import decode_push
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from custom_components.eufy_home_security import detections
from custom_components.eufy_home_security.const import (
    ALARM_EVENT_KEY,
    ARMING_EVENT_KEY,
    DETECTION_EVENT_KEY,
    DOMAIN,
    DOORBELL_EVENT_KEY,
    EVENT_EUFY_HOME_SECURITY,
    MOTION_ACTIVITY_EVENT_KEY,
    PERSON_DETECTED_KEY,
)
from custom_components.eufy_home_security.coordinator import StationCoordinator
from custom_components.eufy_home_security.events import EventRouter

# The fake's trigger_time, 1_700_000_000_000 ms, as the detection's own time.
_FAKE_TRIGGERED_AT: Final = "2023-11-14T22:13:20.000+00:00"
_EVENT_TYPES: Final = ["motion", "person", "identified_person", "stranger", "pet", "vehicle"]
# Every attribute a detection event state may carry.
_ALLOWED_ATTRIBUTES: Final = frozenset(
    {"event_type", "event_types", "friendly_name", "triggered_at", "person_name"}
)
# The exact keys of the fallback bus event.
_FALLBACK_KEYS: Final = frozenset(
    {
        "device_id",
        "msg_type",
        "event_type",
        "triggered_at",
        "authenticated",
        "source",
        "product_line",
        "meaning",
    }
)
# The fake's trigger_time in epoch ms, for a router-fed copy of its push.
_FAKE_TRIGGER_MS: Final = 1_700_000_000_000
# A station serial with no coordinator in the entry.
_UNKNOWN_STATION_SN: Final = "T8030P0000000002"


def _detection_entity_id(hass: HomeAssistant) -> str:
    """The synthetic camera's detection event entity."""
    return entity_id_for(hass, EVENT_DOMAIN, SYNTHETIC.camera_sn, DETECTION_EVENT_KEY)


def _person_sensor_id(hass: HomeAssistant) -> str:
    """The synthetic camera's person sensor."""
    return entity_id_for(hass, BINARY_SENSOR_DOMAIN, SYNTHETIC.camera_sn, PERSON_DETECTED_KEY)


def _registry_id(hass: HomeAssistant, entry: MockConfigEntry, serial: str) -> str:
    """The device registry id of ``serial`` within ``entry``."""
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
    assert device is not None
    return device.id


async def _handle(
    hass: HomeAssistant, entry: MockConfigEntry, event: SecurityEvent | AlarmChanged
) -> None:
    """Hand ``event`` to the entry's router, as the library would, and let it settle."""
    entry.runtime_data.router.handle(event)
    await hass.async_block_till_done()


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _fired(states: list[str]) -> list[str]:
    """The distinct detection events among ``states``, in order.

    Each fired event is a new timestamp state. The entity also goes unavailable and
    comes back with the same timestamp across a reconnect, which is not a new event.
    """
    fired: list[str] = []
    for state in states:
        if state not in (STATE_UNAVAILABLE, STATE_UNKNOWN) and state not in fired:
            fired.append(state)
    return fired


def test_every_event_type_a_mapping_fires_is_declared() -> None:
    """``_trigger_event`` raises on an undeclared type, so each tuple covers its mapping."""
    for names, mapping in (
        (detections.DETECTION_EVENT_TYPE_NAMES, detections.DETECTION_EVENT_TYPES),
        (detections.ALARM_EVENT_TYPE_NAMES, detections.ALARM_EVENT_TYPES),
        (detections.ARMING_EVENT_TYPE_NAMES, detections.ARMING_EVENT_TYPES),
    ):
        assert set(mapping.values()) == set(names)
        assert len(names) == len(set(names))
    assert list(detections.DETECTION_EVENT_TYPE_NAMES) == _EVENT_TYPES
    assert detections.ARMING_EVENT_TYPE_NAMES == (
        "armed_away",
        "armed_home",
        "disarmed",
        "armed_custom",
    )


def test_every_arming_source_has_a_label() -> None:
    """``changed_by`` indexes the labels by the library's source, so each must have one."""
    assert set(detections.ARMING_SOURCE_LABELS) == set(ArmingSource)


async def test_a_detection_push_fires_the_camera_detection_event(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A person the camera saw fires its detection event, at its own time."""
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _detection_entity_id(hass)

    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(
        lambda: (state := hass.states.get(entity_id)) is not None and state.state != STATE_UNKNOWN
    )

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["event_type"] == "person"
    assert state.attributes["triggered_at"] == _FAKE_TRIGGERED_AT
    assert state.attributes["event_types"] == _EVENT_TYPES

    await _unload(hass, entry)


async def test_detection_event_attributes_are_allow_listed(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Media paths, serials, names and user names never reach the attributes."""
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _detection_entity_id(hass)

    await _handle(
        hass,
        entry,
        detection_event(
            DetectionType.PERSON,
            t_ms=now_ms(),
            device_name="Front",
            person_name="Alice",
            thumb_path="/zx/thumb.jpg",
            video_path="/zx/clip.zxvideo",
            crop_path="/zx/crop.jpg",
            pic_url="https://example.com/pic.jpg",
            user_name="Bob",
        ),
    )

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["event_type"] == "person"
    assert set(state.attributes) <= _ALLOWED_ATTRIBUTES
    # A person that is not an identified person carries no name.
    assert "person_name" not in state.attributes
    dumped = json.dumps(dict(state.attributes))
    for leak in ("/zx/", SYNTHETIC.camera_sn, SYNTHETIC.station_sn, "example.com", "Bob"):
        assert leak not in dumped

    await _unload(hass, entry)


async def test_an_identified_person_carries_only_its_name(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An identified person's name is the one attribute beyond its time."""
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _detection_entity_id(hass)
    t_ms = now_ms()

    await _handle(
        hass,
        entry,
        detection_event(DetectionType.IDENTITY_PERSON, t_ms=t_ms, person_name="Alice"),
    )

    state = hass.states.get(entity_id)
    assert state is not None
    assert {
        key: value
        for key, value in state.attributes.items()
        if key not in {"event_types", "friendly_name"}
    } == {
        "event_type": "identified_person",
        "triggered_at": detections.triggered_at(
            detection_event(DetectionType.IDENTITY_PERSON, t_ms=t_ms)
        ),
        "person_name": "Alice",
    }

    await _unload(hass, entry)


@pytest.mark.parametrize(
    "detection", [DetectionType.DOG, DetectionType.DOG_LICK, DetectionType.DOG_POOP]
)
async def test_dog_detections_fire_the_pet_event_type(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    detection: DetectionType,
) -> None:
    """Every dog detection fires ``pet``, so none falls to the fallback."""
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _detection_entity_id(hass)
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    await _handle(hass, entry, detection_event(detection, t_ms=now_ms()))

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["event_type"] == "pet"
    assert events == []

    await _unload(hass, entry)


async def test_pir_motion_is_consumed_by_native_entities(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A T8910 motion notification updates both entities, not the fallback bus."""
    add_motion_sensor(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)

    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)
    motion_id = entity_id_for(hass, BINARY_SENSOR_DOMAIN, SENSOR_SN, "motion_detected")
    detection_id = entity_id_for(hass, EVENT_DOMAIN, SENSOR_SN, DETECTION_EVENT_KEY)

    await _handle(
        hass,
        entry,
        detection_event(
            DetectionType.MOTION,
            t_ms=now_ms(),
            device_sn=SENSOR_SN,
            msg_type=PushMessageType.MOTION_SENSOR,
        ),
    )

    motion_state = hass.states.get(motion_id)
    detection_state = hass.states.get(detection_id)

    assert motion_state is not None
    assert motion_state.state == STATE_ON
    assert detection_state is not None
    assert detection_state.attributes["event_type"] == "motion"
    assert events == []
    # Motion Activity exists independently of the station family and a push
    # must not fire it.
    activity_id = entity_id_for(hass, EVENT_DOMAIN, SENSOR_SN, MOTION_ACTIVITY_EVENT_KEY)
    activity = hass.states.get(activity_id)
    assert activity is not None
    assert activity.state == STATE_UNKNOWN

    await _unload(hass, entry)


@pytest.mark.parametrize(
    "fake_station", [SYNTHETIC.homebase2_station_sn, SYNTHETIC.station_sn], indirect=True
)
@pytest.mark.parametrize("sensor_sn", [SENSOR_SN, "T90M0P0000000001"])
async def test_pir_activity_uses_existing_station_reads(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    sensor_sn: str,
) -> None:
    """An advancing PIR timestamp fires local activity, not a detection push."""
    channel = 35
    add_motion_sensor(fake_station, fake_cloud, channel=channel, serial=sensor_sn)
    baseline = now_ms() - 10000
    fake_station.params[channel].update({1131: "1", 1605: str(baseline)})

    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[fake_station.serial].station

    activity_id = entity_id_for(hass, EVENT_DOMAIN, sensor_sn, MOTION_ACTIVITY_EVENT_KEY)
    detection_id = entity_id_for(hass, EVENT_DOMAIN, sensor_sn, DETECTION_EVENT_KEY)
    motion_id = entity_id_for(hass, BINARY_SENSOR_DOMAIN, sensor_sn, "motion_detected")

    activity = hass.states.get(activity_id)
    assert activity is not None
    assert activity.state == STATE_UNKNOWN
    assert activity_id.endswith("_motion_activity")

    activity_states = record_states(hass, activity_id)
    detection_states = record_states(hass, detection_id)
    motion_states = record_states(hass, motion_id)
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    await station.async_update()
    await hass.async_block_till_done()
    assert activity_states == []

    timestamp = baseline + 5000
    fake_station.params[channel][1605] = str(timestamp)

    await station.async_update()
    await hass.async_block_till_done()

    state = hass.states.get(activity_id)
    assert state is not None
    assert state.state != STATE_UNKNOWN
    assert state.attributes["event_type"] == "motion"
    assert state.attributes["event_time_ms"] == timestamp
    assert "observed_at" in state.attributes
    assert "count" not in state.attributes
    assert "source" not in state.attributes

    await station.async_update()
    await hass.async_block_till_done()

    assert activity_states == [state.state]

    # An existing cloud device-list refresh uses the very same native event.
    client = next(c for c in built_clients if c.stations.get(fake_station.serial) is station)
    record = next(d for d in fake_cloud.devices if d["device_sn"] == sensor_sn)
    record["params"] = [{"param_type": 1605, "param_value": str(timestamp)}]
    await client.async_refresh_cloud_state()
    await hass.async_block_till_done()
    assert activity_states == [state.state]

    newer = timestamp + 1000
    record["params"] = [{"param_type": 1605, "param_value": str(newer)}]
    await client.async_refresh_cloud_state()
    await hass.async_block_till_done()
    cloud_activity = hass.states.get(activity_id)
    assert cloud_activity is not None
    assert cloud_activity.attributes["event_time_ms"] == newer
    assert cloud_activity.attributes["event_type"] == "motion"
    assert "count" not in cloud_activity.attributes
    assert len(activity_states) == 2

    fake_station.params[channel][1605] = str(newer)
    await station.async_update()
    await hass.async_block_till_done()
    assert len(activity_states) == 2
    assert detection_states == []
    assert motion_states == []
    assert fallback == []
    assert fake_station.history_queries == []

    await _unload(hass, entry)


@dataclass(frozen=True, kw_only=True)
class _FallbackCase:
    """One push no entity consumes, and the device the fallback must name."""

    event: Callable[[], SecurityEvent]
    # The serial whose registry id is expected, or None for no device at all.
    device_serial: str | None
    pair_sensor: bool = False


_FALLBACK_CASES: Final = {
    # A detection code the event entity does not declare.
    "uncatalogued_code": _FallbackCase(
        event=lambda: detection_event(DetectionType.CRYING, t_ms=now_ms()),
        device_serial=SYNTHETIC.camera_sn,
    ),
    # Motion-sensor entities consume motion only; other detections use the bus.
    "motion_sensor_other_detection": _FallbackCase(
        event=lambda: detection_event(DetectionType.PERSON, t_ms=now_ms(), device_sn=SENSOR_SN),
        pair_sensor=True,
        device_serial=SENSOR_SN,
    ),
    # A serial the station does not pair names the station, never a device.
    "unpaired_device": _FallbackCase(
        event=lambda: detection_event(DetectionType.PERSON, t_ms=now_ms(), device_sn=SENSOR_SN),
        device_serial=SYNTHETIC.station_sn,
    ),
    # A station this entry does not hold: no device id at all.
    "unknown_station": _FallbackCase(
        event=lambda: detection_event(
            DetectionType.PERSON, t_ms=now_ms(), station_sn=_UNKNOWN_STATION_SN
        ),
        device_serial=None,
    ),
}


@pytest.mark.parametrize("case", list(_FALLBACK_CASES.values()), ids=list(_FALLBACK_CASES))
async def test_a_push_no_entity_consumes_fires_the_fallback_bus_event(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    case: _FallbackCase,
) -> None:
    """One bus event with the eight keys and a registry id, and no entity event."""
    if case.pair_sensor:
        add_motion_sensor(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    detection_states = record_states(hass, _detection_entity_id(hass))
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)
    event = case.event()

    await _handle(hass, entry, event)

    assert len(events) == 1
    data = events[0].data
    assert set(data) == _FALLBACK_KEYS
    expected_device_id = (
        None if case.device_serial is None else _registry_id(hass, entry, case.device_serial)
    )
    assert data["device_id"] == expected_device_id
    assert data["msg_type"] == event.msg_type
    assert data["event_type"] == event.event_type
    assert data["triggered_at"] == detections.triggered_at(event)
    assert data["authenticated"] is True
    assert data["source"] == "p2p"
    # A P2P push names no product line.
    assert (data["product_line"], data["meaning"]) == (None, None)
    assert detection_states == []

    await _unload(hass, entry)


async def test_a_camera_doorbell_press_fires_the_fallback_end_to_end(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A doorbell press from a plain camera reaches the bus, not an entity."""
    entry = await set_up_warm(hass, seed_warm_cache)
    detection_states = record_states(hass, _detection_entity_id(hass))
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    fake_station.push_camera_event(DetectionType.DOORBELL_PRESS)
    await wait_until(lambda: len(events) == 1)

    data = events[0].data
    assert set(data) == _FALLBACK_KEYS
    assert data["device_id"] == _registry_id(hass, entry, SYNTHETIC.camera_sn)
    assert data["msg_type"] == 18
    assert data["event_type"] == 3103
    assert data["triggered_at"] == _FAKE_TRIGGERED_AT
    assert data["authenticated"] is True
    assert data["source"] == "p2p"
    assert detection_states == []

    await _unload(hass, entry)


async def test_an_unauthenticated_alarm_stop_and_an_enriching_copy_fire_nothing(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A forgeable stop and a re-delivered occurrence leave no trace."""
    entry = await set_up_warm(hass, seed_warm_cache)
    detection_states = record_states(hass, _detection_entity_id(hass))
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    stop = station_event(
        PushMessageType.ALARM, t_ms=now_ms(), cipher=FrameCipher.ECB, alarm_type=15
    )
    assert stop.alarm_phase is None  # the library withholds an unauthenticated stop
    await _handle(hass, entry, stop)
    await _handle(hass, entry, detection_event(DetectionType.PERSON, t_ms=now_ms(), enriches=True))

    assert events == []
    assert detection_states == []

    await _unload(hass, entry)


async def test_events_before_entities_listen_go_to_the_fallback(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Outside the consuming window a detection fires the fallback, not its entity."""
    entry = await set_up_warm(hass, seed_warm_cache)
    detection_states = record_states(hass, _detection_entity_id(hass))
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    entry.runtime_data.router.async_stop_consuming()
    await _handle(hass, entry, detection_event(DetectionType.PERSON, t_ms=now_ms()))

    assert len(events) == 1
    assert events[0].data["device_id"] == _registry_id(hass, entry, SYNTHETIC.camera_sn)
    assert detection_states == []

    await _unload(hass, entry)


async def test_routing_events_logs_no_serial(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Routing a delivered push and a fallback writes no serial to the integration's logs."""
    caplog.set_level(logging.DEBUG)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _detection_entity_id(hass)
    events: list[Event] = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(
        lambda: (state := hass.states.get(entity_id)) is not None and state.state != STATE_UNKNOWN
    )
    await _handle(hass, entry, detection_event(DetectionType.CRYING, t_ms=now_ms()))
    assert len(events) == 1

    await _unload(hass, entry)

    ours = [
        record
        for record in caplog.records
        if record.name.startswith("custom_components.eufy_home_security")
    ]
    for record in ours:
        message = record.getMessage()
        assert SYNTHETIC.station_sn not in message
        assert SYNTHETIC.camera_sn not in message
    # Non-vacuity: debug logging was really captured while the push travelled.
    assert any(record.name.startswith("eufy_home_security") for record in caplog.records)


def _alarm_entity_id(hass: HomeAssistant) -> str:
    """The synthetic station's alarm event entity."""
    return entity_id_for(hass, EVENT_DOMAIN, SYNTHETIC.station_sn, ALARM_EVENT_KEY)


async def test_the_p2p_alarm_frames_fire_the_station_alarm_event_once_per_transition(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The tone frames fire triggered and stopped through AlarmChanged, push off.

    A repeated start frame is no second transition; the app's stop on the station's
    channel names its source. No fallback bus event: the frames are not pushes.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _alarm_entity_id(hass)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    states = record_states(hass, entity_id)
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    fake_station.send_alarm_frame(FrameType.ALARM_TONE_NOTIFY, 3, 30, channel=1)
    await wait_until(lambda: len(states) == 1)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["event_type"] == "alarm_triggered"
    assert state.attributes["authenticated"] is True
    assert "stop_source" not in state.attributes

    fake_station.send_alarm_frame(FrameType.ALARM_TONE_NOTIFY, 3, 30, channel=1)
    fake_station.send_alarm_frame(FrameType.ALARM_TONE_NOTIFY, 16, 0, channel=255)
    await wait_until(lambda: len(states) == 2)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["event_type"] == "alarm_stopped"
    assert state.attributes["stop_source"] == "app"
    assert set(state.attributes) <= _ALARM_ATTRIBUTES
    assert len(states) == 2
    assert events == []

    await _unload(hass, entry)


@pytest.mark.parametrize("cipher", [FrameCipher.GCM, None], ids=["gcm", "cloud"])
async def test_an_alarm_push_and_its_alarm_changed_fire_the_alarm_event_once(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    cipher: FrameCipher | None,
) -> None:
    """An authenticated alarm push fires nothing itself; its AlarmChanged fires once.

    The library delivers the push and then the transition it makes of it, so with push
    on an alarm seen on both channels is still one triggered and one stopped.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    states = record_states(hass, _alarm_entity_id(hass))
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    await _handle(hass, entry, station_event(PushMessageType.ALARM, t_ms=now_ms(), cipher=cipher))
    assert states == []
    await _handle(hass, entry, alarm_changed())
    await _handle(
        hass,
        entry,
        station_event(PushMessageType.ALARM, t_ms=now_ms(), cipher=cipher, alarm_type=16),
    )
    await _handle(hass, entry, alarm_changed(False, AlarmStopSource.APP))

    assert len(states) == 2
    state = hass.states.get(_alarm_entity_id(hass))
    assert state is not None
    assert state.attributes["event_type"] == "alarm_stopped"
    assert events == []

    await _unload(hass, entry)


async def test_events_during_a_failed_poll_still_fire_while_the_session_is_up(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Event entities follow the push session, not the poll's last result."""
    entry = await set_up_warm(hass, seed_warm_cache)
    coordinator = entry.runtime_data.coordinators[SYNTHETIC.station_sn]
    assert coordinator.station.connected
    coordinator.async_set_update_error(UpdateFailed("a poll timed out"))
    await hass.async_block_till_done()

    await _handle(hass, entry, detection_event(DetectionType.PERSON, t_ms=now_ms()))
    detection = hass.states.get(_detection_entity_id(hass))
    assert detection is not None
    assert detection.state != STATE_UNAVAILABLE
    assert detection.attributes["event_type"] == "person"

    await _handle(hass, entry, alarm_changed())
    alarm = hass.states.get(_alarm_entity_id(hass))
    assert alarm is not None
    assert alarm.state != STATE_UNAVAILABLE
    assert alarm.attributes["event_type"] == "alarm_triggered"

    await _unload(hass, entry)


# Every attribute a station alarm event state may carry.
_ALARM_ATTRIBUTES: Final = frozenset(
    {"event_type", "event_types", "friendly_name", "triggered_at", "authenticated", "stop_source"}
)
# Every attribute a station arming event state may carry.
_ARMING_ATTRIBUTES: Final = frozenset(
    {"event_type", "event_types", "friendly_name", "triggered_at", "changed_by"}
)


def _arming_entity_id(hass: HomeAssistant) -> str:
    """The synthetic station's arming event entity."""
    return entity_id_for(hass, EVENT_DOMAIN, SYNTHETIC.station_sn, ARMING_EVENT_KEY)


@pytest.mark.parametrize(
    ("event", "event_type"),
    [
        (alarm_changed, "alarm_triggered"),
        (lambda: alarm_changed(False, AlarmStopSource.APP), "alarm_stopped"),
        (lambda: alarm_changed(False), "alarm_stopped"),
        (
            lambda: station_event(PushMessageType.ALARM_DELAY, t_ms=now_ms(), alarm_delay=30),
            "alarm_delay",
        ),
        (
            lambda: station_event(
                PushMessageType.ALARM_DELAY, t_ms=now_ms(), cipher=None, alarm_delay=30
            ),
            "alarm_delay",
        ),
    ],
    ids=["alarm_start", "app_stop", "tone_end", "gcm_delay", "cloud_delay"],
)
async def test_alarm_phases_map_to_alarm_event_types(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    event: Callable[[], SecurityEvent | AlarmChanged],
    event_type: str,
) -> None:
    """Start, end and delay each fire their alarm event type, authenticated."""
    entry = await set_up_warm(hass, seed_warm_cache)
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    await _handle(hass, entry, event())

    state = hass.states.get(_alarm_entity_id(hass))
    assert state is not None
    assert state.attributes["event_type"] == event_type
    assert state.attributes["authenticated"] is True
    assert events == []

    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("event", "event_type"),
    [
        (
            lambda: station_event(PushMessageType.ALARM, t_ms=now_ms(), cipher=FrameCipher.ECB),
            "alarm_triggered",
        ),
        (
            lambda: station_event(
                PushMessageType.ALARM_DELAY, t_ms=now_ms(), cipher=FrameCipher.ECB, alarm_delay=30
            ),
            "alarm_delay",
        ),
        (lambda: alarm_changed(authenticated=False), "alarm_triggered"),
        (lambda: alarm_changed(False, authenticated=False), "alarm_stopped"),
        (
            lambda: alarm_changed(False, AlarmStopSource.APP, authenticated=False),
            "alarm_stopped",
        ),
    ],
    ids=["ecb_trigger", "ecb_delay", "alarm_start", "tone_end", "app_stop"],
)
async def test_an_unauthenticated_alarm_event_fires_marked_unauthenticated(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    event: Callable[[], SecurityEvent | AlarmChanged],
    event_type: str,
) -> None:
    """It is marked so automations can tell; a start or an end is never left out."""
    entry = await set_up_warm(hass, seed_warm_cache)
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    await _handle(hass, entry, event())

    state = hass.states.get(_alarm_entity_id(hass))
    assert state is not None
    assert state.attributes["event_type"] == event_type
    assert state.attributes["authenticated"] is False
    assert events == []

    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("guard_mode", "event_type"),
    [
        (0, "armed_away"),
        (1, "armed_home"),
        (63, "disarmed"),
        (6, "disarmed"),
        (2, "armed_custom"),
        (3, "armed_custom"),
        (47, "armed_custom"),
    ],
    ids=["away", "home", "disarmed", "off", "schedule", "custom_1", "geofence"],
)
async def test_arming_pushes_map_to_arming_event_types(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    guard_mode: int,
    event_type: str,
) -> None:
    """The arming event follows the panel's own guard-mode mapping."""
    entry = await set_up_warm(hass, seed_warm_cache)
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    event = station_event(PushMessageType.ARMING, t_ms=now_ms(), guard_mode=guard_mode)
    await _handle(hass, entry, event)

    state = hass.states.get(_arming_entity_id(hass))
    assert state is not None
    assert state.attributes["event_type"] == event_type
    assert state.attributes["triggered_at"] == detections.triggered_at(event)
    assert events == []

    await _unload(hass, entry)


async def test_under_schedule_the_arming_event_names_the_slot_mode_in_force(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A slot's push (``arming`` 2, ``mode`` 1) fires what the panel shows."""
    entry = await set_up_warm(hass, seed_warm_cache)

    await _handle(
        hass,
        entry,
        station_event(PushMessageType.ARMING, t_ms=now_ms(), cipher=None, guard_mode=2, mode=1),
    )

    state = hass.states.get(_arming_entity_id(hass))
    assert state is not None
    assert state.attributes["event_type"] == "armed_home"

    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("arming_user", "changed_by"),
    [(1, "Keypad"), (5, "Key fob"), (2, "App"), (9, "App"), (None, None)],
    ids=["keypad", "key_fob", "app", "other_code", "no_user"],
)
async def test_the_arming_event_names_who_armed_by_source_label_never_user_name(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    arming_user: int | None,
    changed_by: str | None,
) -> None:
    """``changed_by`` is the source label; a sender-supplied name never appears."""
    entry = await set_up_warm(hass, seed_warm_cache)

    await _handle(
        hass,
        entry,
        station_event(
            PushMessageType.ARMING,
            t_ms=now_ms(),
            guard_mode=0,
            arming_user=arming_user,
            user_name="Mallory",
        ),
    )

    state = hass.states.get(_arming_entity_id(hass))
    assert state is not None
    assert state.attributes["event_type"] == "armed_away"
    if changed_by is None:
        assert "changed_by" not in state.attributes
    else:
        assert state.attributes["changed_by"] == changed_by
    assert "Mallory" not in json.dumps(dict(state.attributes))

    await _unload(hass, entry)


async def test_station_event_attributes_are_allow_listed(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Station events carry only their allow-listed attributes, never a serial."""
    entry = await set_up_warm(hass, seed_warm_cache)
    noise = {
        "device_name": "Cellar Hub",
        "user_name": "Mallory",
        "thumb_path": "/zx/thumb.jpg",
        "pic_url": "https://example.com/pic.jpg",
    }

    await _handle(
        hass,
        entry,
        station_event(PushMessageType.ALARM_DELAY, t_ms=now_ms(), alarm_delay=30, **noise),
    )
    await _handle(
        hass,
        entry,
        station_event(PushMessageType.ARMING, t_ms=now_ms(), guard_mode=1, arming_user=2, **noise),
    )

    alarm = hass.states.get(_alarm_entity_id(hass))
    arming = hass.states.get(_arming_entity_id(hass))
    assert alarm is not None
    assert arming is not None
    assert alarm.attributes["event_type"] == "alarm_delay"
    assert arming.attributes["event_type"] == "armed_home"
    assert set(alarm.attributes) <= _ALARM_ATTRIBUTES
    assert "authenticated" in alarm.attributes
    assert set(arming.attributes) <= _ARMING_ATTRIBUTES
    for state in (alarm, arming):
        dumped = json.dumps(dict(state.attributes))
        for leak in (SYNTHETIC.station_sn, "Mallory", "Cellar Hub", "/zx/", "example.com"):
            assert leak not in dumped

    await _unload(hass, entry)


async def test_an_unauthenticated_arming_push_goes_to_the_fallback(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A forgeable ECB arming push never fires the arming event."""
    entry = await set_up_warm(hass, seed_warm_cache)
    arming_states = record_states(hass, _arming_entity_id(hass))
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    await _handle(
        hass,
        entry,
        station_event(PushMessageType.ARMING, t_ms=now_ms(), cipher=FrameCipher.ECB, guard_mode=0),
    )

    assert arming_states == []
    assert len(events) == 1
    assert set(events[0].data) == _FALLBACK_KEYS
    assert events[0].data["authenticated"] is False
    assert events[0].data["device_id"] == _registry_id(hass, entry, SYNTHETIC.station_sn)

    await _unload(hass, entry)


@pytest.mark.parametrize("guard_mode", [None, 99], ids=["no_mode", "unknown_mode"])
async def test_an_arming_push_without_a_known_mode_goes_to_the_fallback(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    guard_mode: int | None,
) -> None:
    """An arming push naming no mode, or one eufy never defined, fires the fallback."""
    entry = await set_up_warm(hass, seed_warm_cache)
    arming_states = record_states(hass, _arming_entity_id(hass))
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    await _handle(
        hass,
        entry,
        station_event(PushMessageType.ARMING, t_ms=now_ms(), guard_mode=guard_mode),
    )

    assert arming_states == []
    assert len(events) == 1
    assert events[0].data["authenticated"] is True

    await _unload(hass, entry)


async def test_a_cloud_arming_push_fires_the_arming_event(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A cloud arming push is authenticated and fires the arming event."""
    entry = await set_up_warm(hass, seed_warm_cache)
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    await _handle(
        hass,
        entry,
        station_event(
            PushMessageType.ARMING, t_ms=now_ms(), cipher=None, guard_mode=1, arming_user=2
        ),
    )

    state = hass.states.get(_arming_entity_id(hass))
    assert state is not None
    assert state.attributes["event_type"] == "armed_home"
    assert state.attributes["changed_by"] == "App"
    assert events == []

    await _unload(hass, entry)


_EN_JSON: Final = (
    Path(__file__).parent.parent
    / "custom_components"
    / "eufy_home_security"
    / "translations"
    / "en.json"
)


_DOORBELL_SN: Final = "T8210P0000000001"
_VIDEO_LOCK_SN: Final = "T8530P0000000001"
_LOCK_SN: Final = "T8510P0000000001"


@pytest.mark.parametrize(
    ("serial", "rings"),
    [
        (_DOORBELL_SN, True),
        (_VIDEO_LOCK_SN, True),  # the eufy app rings a video smart lock as a doorbell
        (_LOCK_SN, False),
        (SYNTHETIC.camera_sn, False),
        ("X0000P0000000001", False),  # a model the library does not catalogue
    ],
)
def test_doorbell_selection_follows_the_library_ring_capability(serial: str, rings: bool) -> None:
    """A device the library grades ``DOORBELL_RING`` gets the ring and its press;
    detections still follow the entity kind."""
    assert detections.has_doorbell_entity(serial, None) is rings
    kind = detections.entity_kind(serial)
    press = detection_event(DetectionType.DOORBELL_PRESS, t_ms=now_ms())
    person = detection_event(DetectionType.PERSON, t_ms=now_ms())
    assert detections.device_event_consumed(serial, None, kind, press) is rings
    assert detections.device_event_consumed(serial, None, kind, person) is (
        kind in {DeviceKind.CAMERA, DeviceKind.DOORBELL}
    )


async def test_a_doorbell_press_on_a_doorbell_fires_ring(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ringing device's press fires its ring event end to end.

    ``SYNTHETIC`` has no doorbell serial and the fake station pushes for its synthetic
    camera, so the integration's own ``detections.has_doorbell_entity`` lookup is
    replaced by one that says that camera rings. The library itself is never replaced.
    """
    original = detections.has_doorbell_entity

    def rings(serial: str, product_code: str | None) -> bool:
        return serial == SYNTHETIC.camera_sn or original(serial, product_code)

    monkeypatch.setattr(detections, "has_doorbell_entity", rings)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = entity_id_for(hass, EVENT_DOMAIN, SYNTHETIC.camera_sn, DOORBELL_EVENT_KEY)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["device_class"] == "doorbell"
    assert state.attributes["event_types"] == ["ring"]
    detection_states = record_states(hass, _detection_entity_id(hass))
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    fake_station.push_camera_event(DetectionType.DOORBELL_PRESS)
    await wait_until(
        lambda: (state := hass.states.get(entity_id)) is not None and state.state != STATE_UNKNOWN
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["event_type"] == "ring"
    assert state.attributes["triggered_at"] == _FAKE_TRIGGERED_AT
    assert detection_states == []
    assert events == []

    await _unload(hass, entry)


async def test_every_station_has_one_alarm_and_one_arming_event_entity(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """One alarm and one arming event per station, no doorbell unpatched."""
    entry = await set_up_warm(hass, seed_warm_cache)
    registry = er.async_get(hass)

    for key in (ALARM_EVENT_KEY, ARMING_EVENT_KEY):
        assert registry.async_get_entity_id(
            EVENT_DOMAIN, DOMAIN, entity_unique_id(SYNTHETIC.station_sn, key)
        )
    assert (
        registry.async_get_entity_id(
            EVENT_DOMAIN, DOMAIN, entity_unique_id(SYNTHETIC.camera_sn, DOORBELL_EVENT_KEY)
        )
        is None
    )

    translations = json.loads(_EN_JSON.read_text(encoding="utf-8"))["entity"]["event"]
    event_entries = [
        reg
        for reg in er.async_entries_for_config_entry(registry, entry.entry_id)
        if reg.domain == EVENT_DOMAIN
    ]
    assert {reg.translation_key for reg in event_entries} == {
        ALARM_EVENT_KEY,
        ARMING_EVENT_KEY,
        DETECTION_EVENT_KEY,
    }
    for reg in event_entries:
        assert reg.translation_key is not None
        name = translations[reg.translation_key]["name"]
        state = hass.states.get(reg.entity_id)
        assert state is not None
        assert state.attributes["friendly_name"].endswith(f" {name}")

    await _unload(hass, entry)


@pytest.mark.parametrize("kind", [*DeviceKind, None])
def test_device_event_consumption_follows_the_device_kind(kind: DeviceKind | None) -> None:
    """Only a camera or a doorbell consumes a detection; an unknown model does not."""
    event = detection_event(DetectionType.PERSON, t_ms=now_ms())
    assert detections.device_event_consumed(SYNTHETIC.camera_sn, None, kind, event) is (
        kind in {DeviceKind.CAMERA, DeviceKind.DOORBELL}
    )


async def test_dedupe_the_same_push_twice_fires_one_event(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The library drops the second copy; the integration keeps no seen-set."""
    entry = await set_up_warm(hass, seed_warm_cache)
    detection_states = record_states(hass, _detection_entity_id(hass))
    deduplicator = built_clients[-1].deduplicator
    assert deduplicator is not None

    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: len(detection_states) == 1)
    fake_station.push_camera_event(DetectionType.PERSON)
    # A positive signal that the second copy arrived and was processed.
    await wait_until(lambda: deduplicator.dropped_duplicates == 1)
    await hass.async_block_till_done()

    assert _fired(detection_states) == detection_states
    assert len(detection_states) == 1

    await _unload(hass, entry)


async def test_dedupe_the_same_push_after_a_reconnect_fires_no_second_event(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A copy re-delivered on a new session is still the same occurrence.

    The cross-channel FCM half is proven by the library's own ``EventDeduplicator``
    tests: these tests run ``push=False``.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    detection_states = record_states(hass, _detection_entity_id(hass))
    deduplicator = built_clients[-1].deduplicator
    assert deduplicator is not None

    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: len(_fired(detection_states)) == 1)
    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: deduplicator.dropped_duplicates == 1)

    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    fake_station.send_close()
    # A reconnect within the loss grace shows nothing on the panel; wait on the session.
    await wait_until(lambda: not station.connected, timeout=10)
    await wait_until(lambda: station.connected, timeout=20)
    await hass.async_block_till_done()

    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: deduplicator.dropped_duplicates == 2)
    await hass.async_block_till_done()

    assert len(_fired(detection_states)) == 1

    await _unload(hass, entry)


async def test_dedupe_an_ecb_copy_of_a_delivered_detection_fires_nothing_new(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The ECB copy of an occurrence delivered under GCM is a duplicate."""
    entry = await set_up_warm(hass, seed_warm_cache)
    detection_states = record_states(hass, _detection_entity_id(hass))
    deduplicator = built_clients[-1].deduplicator
    assert deduplicator is not None

    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: len(detection_states) == 1)
    fake_station.push_camera_event(DetectionType.PERSON, cipher=FrameCipher.ECB)
    await wait_until(lambda: deduplicator.dropped_duplicates == 1)
    await hass.async_block_till_done()

    assert len(detection_states) == 1

    await _unload(hass, entry)


async def test_an_ecb_detection_of_a_new_occurrence_is_still_shown(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An unauthenticated detection is still shown as a detection."""
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _detection_entity_id(hass)
    detection_states = record_states(hass, entity_id)
    deduplicator = built_clients[-1].deduplicator
    assert deduplicator is not None

    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: len(detection_states) == 1)
    fake_station.push_camera_event(DetectionType.PERSON, cipher=FrameCipher.ECB)
    await wait_until(lambda: deduplicator.dropped_duplicates == 1)

    # A new occurrence: another time. One second apart is the same occurrence to the
    # library whatever its kind.
    motion = _occurrence(now_ms(), "cccccccccccccccccccccccccccccccc")
    motion["event_type"] = int(DetectionType.MOTION)
    _send_p2p(fake_station, motion, thumb=False, cipher=FrameCipher.ECB)
    await wait_until(lambda: len(detection_states) == 2)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["event_type"] == "motion"
    assert deduplicator.dropped_duplicates == 1

    await _unload(hass, entry)


async def test_dedupe_an_enriching_copy_fires_no_new_event(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A later copy that only adds media paths is not a new detection.

    Fed through the router: the library marks such a copy ``enriches=True``, and a
    FakeStation push cannot carry media its first copy lacked.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _detection_entity_id(hass)
    detection_states = record_states(hass, entity_id)
    events = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: len(detection_states) == 1)
    before = hass.states.get(entity_id)

    await _handle(
        hass,
        entry,
        detection_event(
            DetectionType.PERSON,
            t_ms=_FAKE_TRIGGER_MS,
            crop_path="/zx/crop.jpg",
            enriches=True,
        ),
    )

    assert len(detection_states) == 1
    assert hass.states.get(entity_id) == before
    assert events == []

    await _unload(hass, entry)


async def test_dedupe_a_p2p_and_a_cloud_copy_of_one_detection_fire_one_event(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The station's copy and the cloud's, same ``unique_id``, fire once.

    The cloud copy's outer time is about 3 s after the P2P copy's, so only the
    payload's ``unique_id`` joins them; the library de-duplicates on it and the
    integration keeps no seen-set of its own. There is no fake FCM listener, so the
    cloud copy is decoded from its data message and handed to the client's push
    callback, the path the listener takes.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    detection_states = record_states(hass, _detection_entity_id(hass))
    eufy = built_clients[-1]
    deduplicator = eufy.deduplicator
    assert deduplicator is not None
    t_ms = now_ms()
    inner = {
        "msg_type": 18,
        "event_type": int(DetectionType.PERSON),
        "device_sn": SYNTHETIC.camera_sn,
        "station_sn": SYNTHETIC.station_sn,
        "channel": 0,
        "trigger_time": t_ms,
        "unique_id": "0123456789abcdef0123456789abcdef",
        "record_id": 4242,
    }

    fake_station.send_json(
        FrameType.NOTIFY_PAYLOAD,
        {"cmd": 2037, "payload": json.dumps(inner)},
        cipher=FrameCipher.GCM,
    )
    await wait_until(lambda: len(detection_states) == 1)

    cloud = decode_push(
        {
            "station_sn": SYNTHETIC.station_sn,
            "device_sn": SYNTHETIC.camera_sn,
            "event_time": str(t_ms // 1000 + 3),
            "span_id": "synthetic-span",
            # FCM carries the station's payload base64-encoded.
            "payload": base64.b64encode(json.dumps(inner).encode()).decode(),
        }
    )
    assert cloud.dedupe_key == "unique:0123456789abcdef0123456789abcdef"
    eufy._on_push(cloud)  # the FCM listener's own entry point
    await wait_until(lambda: deduplicator.dropped_duplicates == 1)
    await hass.async_block_till_done()

    assert len(detection_states) == 1

    await _unload(hass, entry)


def _occurrence(t_ms: int, unique_id: str) -> dict[str, object]:
    """One person detection's inner payload, as both channels carry it."""
    return {
        "msg_type": 18,
        "event_type": int(DetectionType.PERSON),
        "device_sn": SYNTHETIC.camera_sn,
        "station_sn": SYNTHETIC.station_sn,
        "channel": 0,
        "trigger_time": t_ms,
        "unique_id": unique_id,
    }


def _send_p2p(
    fake_station: FakeStation,
    inner: dict[str, object],
    *,
    thumb: bool,
    cipher: FrameCipher = FrameCipher.GCM,
) -> None:
    """The station's own copy over P2P, with its bound thumbnail record when ``thumb``."""
    payload = dict(inner)
    if thumb:
        payload["rec_content"] = [
            {
                "device_sn": SYNTHETIC.camera_sn,
                "thumb_path": PUSHED_THUMB_PATH,
                "station_sn": SYNTHETIC.station_sn,
            }
        ]
    fake_station.send_json(
        FrameType.NOTIFY_PAYLOAD,
        {"cmd": 2037, "payload": json.dumps(payload)},
        cipher=cipher,
    )


def _cloud_copy(inner: dict[str, object], *, span: str, clip: bool = False) -> SecurityEvent:
    """The cloud's copy, decoded from its FCM data message; ``clip`` adds its recording."""
    payload = dict(inner)
    if clip:
        payload["file_path"] = "/zx/Camera00/clip.zxvideo"
    trigger_ms = inner["trigger_time"]
    assert isinstance(trigger_ms, int)
    event = decode_push(
        {
            "station_sn": SYNTHETIC.station_sn,
            "device_sn": SYNTHETIC.camera_sn,
            "event_time": str(trigger_ms // 1000 + 3),
            "span_id": span,
            "payload": base64.b64encode(json.dumps(payload).encode()).decode(),
        }
    )
    assert event.frame_cipher is None
    return event


def _deliver_cloud(eufy: EufySecurity, entry: MockConfigEntry, event: SecurityEvent) -> bool:
    """A cloud copy as the client delivers one: through its de-duplicator, then to
    its subscriber. Whether the de-duplicator let it through."""
    deduplicator = eufy.deduplicator
    assert deduplicator is not None
    admitted = deduplicator.admit(event)
    if admitted is not None:
        entry.runtime_data.router.handle(admitted)
    return admitted is not None


async def test_dedupe_a_p2p_detection_then_its_cloud_copies_alert_once(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """P2P first: the cloud's plain copy is dropped, its copy with a new path enriches.

    One detection event and one off-to-on edge of the person sensor in all. The
    library de-duplicates on the payload's ``unique_id`` and marks the copy with the
    recording ``enriches``; the router fires nothing for it.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    eufy = built_clients[-1]
    detection_states = record_states(hass, _detection_entity_id(hass))
    person_states = record_states(hass, _person_sensor_id(hass))
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)
    inner = _occurrence(now_ms(), "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")

    _send_p2p(fake_station, inner, thumb=True)
    await wait_until(lambda: len(detection_states) == 1)

    assert not _deliver_cloud(eufy, entry, _cloud_copy(inner, span="span-1"))
    assert _deliver_cloud(eufy, entry, _cloud_copy(inner, span="span-2", clip=True)), (
        "the copy with a recording was not admitted as an enrichment"
    )
    await hass.async_block_till_done()

    assert len(_fired(detection_states)) == 1
    assert person_states == [STATE_ON]
    assert fallback == []

    await _unload(hass, entry)


async def test_dedupe_a_cloud_detection_then_its_p2p_copy_alerts_once(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Cloud first: the station's copy with its thumbnail enriches, a bare one is dropped."""
    entry = await set_up_warm(hass, seed_warm_cache)
    eufy = built_clients[-1]
    deduplicator = eufy.deduplicator
    assert deduplicator is not None
    router = entry.runtime_data.router
    detection_states = record_states(hass, _detection_entity_id(hass))
    person_states = record_states(hass, _person_sensor_id(hass))
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)
    inner = _occurrence(now_ms(), "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb")

    assert _deliver_cloud(eufy, entry, _cloud_copy(inner, span="span-1"))
    await hass.async_block_till_done()
    assert len(_fired(detection_states)) == 1

    _send_p2p(fake_station, inner, thumb=True)
    await wait_until(lambda: router.events_received_by_cipher(SYNTHETIC.station_sn)["gcm"] == 1)
    _send_p2p(fake_station, inner, thumb=False)
    await wait_until(lambda: deduplicator.dropped_duplicates == 1)
    await hass.async_block_till_done()

    assert len(_fired(detection_states)) == 1
    assert person_states == [STATE_ON]
    assert fallback == []

    await _unload(hass, entry)


def _activity_entity_id(hass: HomeAssistant, key: str) -> str:
    return entity_id_for(hass, EVENT_DOMAIN, SYNTHETIC.camera_sn, key)


async def test_activity_events_register_beside_original_detection(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """All three event entities exist on the same synthetic camera."""
    fake_station.params[0].update(
        {
            PARAM_DETECTED_EVENTS: "0",
            PARAM_RECORDED_EVENTS: "0",
        }
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    assert _activity_entity_id(hass, "detected_events_counted").endswith("_motion_activity")
    assert _activity_entity_id(hass, "recorded_events_counted").endswith("_recording_activity")
    for key in ("detection", "detected_events_counted", "recorded_events_counted"):
        entity_id = _activity_entity_id(hass, key)
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNKNOWN
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_aggregate_counter_motion_does_not_fire_the_original_detection(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """One +3 observation is one motion event with count=3, not 3 fabricated times."""
    fake_station.params[0].update(
        {
            PARAM_DETECTED_EVENTS: "0",
            PARAM_RECORDED_EVENTS: "0",
        }
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    motion_id = _activity_entity_id(hass, "detected_events_counted")
    detection_id = _activity_entity_id(hass, "detection")
    recorded_id = _activity_entity_id(hass, "recorded_events_counted")
    motion_states = record_states(hass, motion_id)
    recorded_states = record_states(hass, recorded_id)
    detection_states = record_states(hass, detection_id)
    before_detection = hass.states.get(detection_id)
    assert before_detection is not None
    observed_at = datetime.now(UTC)
    entry.runtime_data.router.handle(
        DetectedEventsCounted(
            station_sn=SYNTHETIC.station_sn,
            device_sn=SYNTHETIC.camera_sn,
            count=3,
            observed_at=observed_at,
        )
    )
    await hass.async_block_till_done()
    state = hass.states.get(motion_id)
    assert state is not None
    assert state.state != STATE_UNKNOWN
    assert state.attributes["event_type"] == "counted"
    assert "source" not in state.attributes
    assert state.attributes["count"] == 3
    assert state.attributes["observed_at"] == observed_at.isoformat()
    assert motion_states == [state.state]
    assert recorded_states == []
    assert detection_states == []
    original = hass.states.get(detection_id)
    assert original is not None
    assert original.state == before_detection.state
    assert original.attributes == before_detection.attributes
    recorded = hass.states.get(recorded_id)
    assert recorded is not None
    assert recorded.state == STATE_UNKNOWN
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_detection_push_does_not_fire_counted_events(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A detection push must not become a counted-events observation."""
    fake_station.params[0].update(
        {
            PARAM_DETECTED_EVENTS: "0",
            PARAM_RECORDED_EVENTS: "0",
        }
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    entry.runtime_data.router.handle(detection_event(DetectionType.MOTION, t_ms=now_ms()))
    await hass.async_block_till_done()

    for key in ("detected_events_counted", "recorded_events_counted"):
        state = hass.states.get(_activity_entity_id(hass, key))
        assert state is not None
        assert state.state == STATE_UNKNOWN

    detection = hass.states.get(_activity_entity_id(hass, "detection"))
    assert detection is not None
    assert detection.attributes["event_type"] == "motion"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_recording_counter_event_is_aggregate_and_does_not_query_history(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """One +3 recording-counter observation is one event, not three video IDs."""
    fake_station.params[0].update(
        {
            PARAM_DETECTED_EVENTS: "0",
            PARAM_RECORDED_EVENTS: "0",
        }
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    observed_at = datetime.now(UTC)
    entry.runtime_data.router.handle(
        RecordedEventsCounted(
            station_sn=SYNTHETIC.station_sn,
            device_sn=SYNTHETIC.camera_sn,
            count=3,
            observed_at=observed_at,
        )
    )
    await hass.async_block_till_done()
    state = hass.states.get(_activity_entity_id(hass, "recorded_events_counted"))
    assert state is not None
    assert state.state != STATE_UNKNOWN
    assert state.attributes["event_type"] == "counted"
    assert "source" not in state.attributes
    assert state.attributes["count"] == 3
    assert state.attributes["observed_at"] == observed_at.isoformat()
    assert "record_id" not in state.attributes
    assert "record_ref" not in state.attributes
    assert "started_at" not in state.attributes
    assert "ended_at" not in state.attributes
    motion = hass.states.get(_activity_entity_id(hass, "detected_events_counted"))
    assert motion is not None
    assert motion.state == STATE_UNKNOWN
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_activity_wrong_station_or_unpaired_camera_is_ignored(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The event router only routes pairs of station and registered camera."""
    fake_station.params[0].update(
        {
            PARAM_DETECTED_EVENTS: "0",
            PARAM_RECORDED_EVENTS: "0",
        }
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    for station_sn, device_sn in (
        (_UNKNOWN_STATION_SN, SYNTHETIC.camera_sn),
        (SYNTHETIC.station_sn, SENSOR_SN),
    ):
        entry.runtime_data.router.handle(
            DetectedEventsCounted(
                station_sn=station_sn,
                device_sn=device_sn,
                count=5,
                observed_at=datetime.now(UTC),
            )
        )
    await hass.async_block_till_done()
    motion = hass.states.get(_activity_entity_id(hass, "detected_events_counted"))
    assert motion is not None
    assert motion.state == STATE_UNKNOWN
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_parameter_counters_reach_native_ha_events_without_detection_push(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Real fake-P2P parameter dumps propagate through library, router and HA.

    This deliberately sends no detection push: activity counters can be useful when
    a HomeBase security mode suppresses notification delivery.
    """
    fake_station.params[0][PARAM_DETECTED_EVENTS] = "100"
    fake_station.params[0][PARAM_RECORDED_EVENTS] = "50"
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    await station.async_update()  # establish both baselines, never fire on startup
    await hass.async_block_till_done()
    detected_id = _activity_entity_id(hass, "detected_events_counted")
    recorded_id = _activity_entity_id(hass, "recorded_events_counted")
    detection_id = _activity_entity_id(hass, "detection")
    baseline_detection = hass.states.get(detection_id)
    assert baseline_detection is not None
    initial_detected = hass.states.get(detected_id)
    initial_recorded = hass.states.get(recorded_id)
    assert initial_detected is not None and initial_detected.state == STATE_UNKNOWN
    assert initial_recorded is not None and initial_recorded.state == STATE_UNKNOWN

    fake_station.params[0][PARAM_DETECTED_EVENTS] = "103"
    await station.async_update()
    await hass.async_block_till_done()
    detected = hass.states.get(detected_id)
    assert detected is not None
    assert detected.attributes["event_type"] == "counted"
    assert detected.attributes["count"] == 3
    assert "source" not in detected.attributes
    recorded = hass.states.get(recorded_id)
    assert recorded is not None
    assert recorded.state == STATE_UNKNOWN
    unchanged_detection = hass.states.get(detection_id)
    assert unchanged_detection is not None
    assert unchanged_detection.state == baseline_detection.state
    assert unchanged_detection.attributes == baseline_detection.attributes

    fake_station.params[0][PARAM_RECORDED_EVENTS] = "52"
    await station.async_update()
    await hass.async_block_till_done()
    recorded = hass.states.get(recorded_id)
    assert recorded is not None
    assert recorded.attributes["event_type"] == "counted"
    assert "source" not in recorded.attributes
    assert recorded.attributes["count"] == 2
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("first_param", "first_sensor", "second_param", "second_sensor"),
    [
        (PARAM_DETECTED_EVENTS, "detected_events", PARAM_RECORDED_EVENTS, "recorded_events"),
        (PARAM_RECORDED_EVENTS, "recorded_events", PARAM_DETECTED_EVENTS, "detected_events"),
    ],
)
async def test_activity_entities_appear_only_when_their_counter_is_reported(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    first_param: int,
    first_sensor: str,
    second_param: int,
    second_sensor: str,
) -> None:
    """Each reported counter independently creates its sensor and event."""
    fake_station.params[0].pop(first_param, None)
    fake_station.params[0].pop(second_param, None)
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    registry = er.async_get(hass)

    def registered(domain: str, key: str) -> str | None:
        return registry.async_get_entity_id(
            domain, DOMAIN, entity_unique_id(SYNTHETIC.camera_sn, key)
        )

    def assert_reported(key: str, reported: bool) -> None:
        assert (registered("sensor", key) is not None) == reported
        assert (registered(EVENT_DOMAIN, key + "_counted") is not None) == reported

    assert_reported(first_sensor, False)
    assert_reported(second_sensor, False)
    assert registered(EVENT_DOMAIN, DETECTION_EVENT_KEY) is not None

    fake_station.params[0][first_param] = "0"
    await station.async_update()
    await hass.async_block_till_done()

    assert_reported(first_sensor, True)
    assert_reported(second_sensor, False)
    first_id = registered(EVENT_DOMAIN, first_sensor + "_counted")
    assert first_id is not None
    initial = hass.states.get(first_id)
    assert initial is not None and initial.state == STATE_UNKNOWN

    fake_station.params[0][second_param] = "0"
    await station.async_update()
    await hass.async_block_till_done()

    assert_reported(first_sensor, True)
    assert_reported(second_sensor, True)
    second_id = registered(EVENT_DOMAIN, second_sensor + "_counted")
    assert second_id is not None
    initial = hass.states.get(second_id)
    assert initial is not None and initial.state == STATE_UNKNOWN

    # An initial zero registers the entities but does not establish a baseline.
    # The first positive reading establishes it without emitting an event.
    fake_station.params[0][first_param] = "1"
    await station.async_update()
    await hass.async_block_till_done()

    assert registered(EVENT_DOMAIN, first_sensor + "_counted") == first_id
    state = hass.states.get(first_id)
    assert state is not None and state.state == STATE_UNKNOWN
    assert "count" not in state.attributes
    state = hass.states.get(second_id)
    assert state is not None and state.state == STATE_UNKNOWN

    fake_station.params[0][first_param] = "2"
    await station.async_update()
    await hass.async_block_till_done()

    assert registered(EVENT_DOMAIN, first_sensor + "_counted") == first_id
    state = hass.states.get(first_id)
    assert state is not None
    assert state.attributes["event_type"] == "counted"
    assert state.attributes["count"] == 1
    state = hass.states.get(second_id)
    assert state is not None and state.state == STATE_UNKNOWN
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("activity_type", "key"),
    [
        (DetectedEventsCounted, "detected_events_counted"),
        (RecordedEventsCounted, "recorded_events_counted"),
    ],
)
async def test_activity_requires_consuming_and_the_owning_station(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    activity_type: type[DetectedEventsCounted | RecordedEventsCounted],
    key: str,
) -> None:
    """A listening camera cannot receive another station's observation."""
    fake_station.params[0].update(
        {
            PARAM_DETECTED_EVENTS: "0",
            PARAM_RECORDED_EVENTS: "0",
        }
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station

    async def no_credentials(*, refresh: bool, cipher_id: int | None = None) -> Never:
        raise AssertionError("Routing must not open a session")

    # A real second station and coordinator, deliberately not started.
    # This station exists in the router but does not own the camera.
    other = Station(
        replace(station.device, device_sn=_UNKNOWN_STATION_SN),
        StationSession(_UNKNOWN_STATION_SN, no_credentials),
    )
    router = EventRouter(
        hass,
        entry,
        {
            **entry.runtime_data.coordinators,
            other.serial: StationCoordinator(hass, entry, other),
        },
    )
    entity_id = _activity_entity_id(hass, key)
    states = record_states(hass, entity_id)
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    def observation(station_sn: str) -> DetectedEventsCounted | RecordedEventsCounted:
        return activity_type(
            station_sn=station_sn,
            device_sn=SYNTHETIC.camera_sn,
            count=1,
            observed_at=datetime.now(UTC),
        )

    router.async_start_consuming()
    router.handle(observation(other.serial))
    await hass.async_block_till_done()
    assert states == []

    router.async_stop_consuming()
    router.handle(observation(station.serial))
    await hass.async_block_till_done()
    assert states == []
    assert fallback == []

    # Positive control: the same subscribed entity accepts its owner's event.
    router.async_start_consuming()
    router.handle(observation(station.serial))
    await hass.async_block_till_done()
    assert len(states) == 1
    assert fallback == []
    await _unload(hass, entry)


# A HomeBase 3 sends a doorbell press under the recording's unique_id of the detection
# before it, with the press's own session_id.
_RECORDING_ID: Final = "dddddddddddddddddddddddddddddddd"


def _ring_on_the_synthetic_camera(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the synthetic camera a ringing device (``SYNTHETIC`` has no doorbell serial)."""
    original = detections.has_doorbell_entity

    def rings(serial: str, product_code: str | None) -> bool:
        return serial == SYNTHETIC.camera_sn or original(serial, product_code)

    monkeypatch.setattr(detections, "has_doorbell_entity", rings)


def _doorbell_entity_id(hass: HomeAssistant) -> str:
    return entity_id_for(hass, EVENT_DOMAIN, SYNTHETIC.camera_sn, DOORBELL_EVENT_KEY)


def _written(states: list[str]) -> list[str]:
    """The states an event entity was written with when it fired."""
    return [state for state in states if state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)]


def _handled(eufy: EufySecurity, entry: MockConfigEntry) -> int:
    """Pushes the client has finished with: handed to the router, or dropped."""
    deduplicator = eufy.deduplicator
    assert deduplicator is not None
    received = entry.runtime_data.router.events_received_by_cipher(SYNTHETIC.station_sn)
    return sum(received.values()) + deduplicator.dropped_duplicates + deduplicator.dropped_repeats


def _press_inner(t_ms: int, session_id: str, **fields: object) -> dict[str, object]:
    """A doorbell press's inner payload in the recording ``_RECORDING_ID``."""
    return {
        "msg_type": 18,
        "event_type": int(DetectionType.DOORBELL_PRESS),
        "device_sn": SYNTHETIC.camera_sn,
        "station_sn": SYNTHETIC.station_sn,
        "channel": 0,
        "trigger_time": t_ms,
        "unique_id": _RECORDING_ID,
        "session_id": session_id,
        **fields,
    }


async def test_a_press_after_a_person_detection_of_its_recording_rings(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A person detection, then a press in a new session under the same ``unique_id``:
    the detection fires once as ``person``, the doorbell rings once, no bus event."""
    _ring_on_the_synthetic_camera(monkeypatch)
    entry = await set_up_warm(hass, seed_warm_cache)
    eufy = built_clients[-1]
    detection_states = record_states(hass, _detection_entity_id(hass))
    ring_states = record_states(hass, _doorbell_entity_id(hass))
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)
    t_ms = now_ms()

    fake_station.push_camera_event(
        DetectionType.PERSON, unique_id=_RECORDING_ID, session_id="s-1", trigger_time=t_ms
    )
    await wait_until(lambda: _handled(eufy, entry) == 1)
    fake_station.push_camera_event(
        DetectionType.DOORBELL_PRESS,
        unique_id=_RECORDING_ID,
        session_id="s-2",
        trigger_time=t_ms + 4300,
    )
    await wait_until(lambda: _handled(eufy, entry) == 2)
    await hass.async_block_till_done()

    assert len(_written(ring_states)) == 1, "the press was not rung"
    assert len(_written(detection_states)) == 1
    detection = hass.states.get(_detection_entity_id(hass))
    assert detection is not None and detection.attributes["event_type"] == "person"
    ring = hass.states.get(_doorbell_entity_id(hass))
    assert ring is not None and ring.attributes["event_type"] == "ring"
    assert fallback == []

    await _unload(hass, entry)


async def test_a_person_detection_after_a_press_of_its_recording_still_fires(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The press first, then a person detection under the same ``unique_id``: both fire."""
    _ring_on_the_synthetic_camera(monkeypatch)
    entry = await set_up_warm(hass, seed_warm_cache)
    eufy = built_clients[-1]
    detection_states = record_states(hass, _detection_entity_id(hass))
    ring_states = record_states(hass, _doorbell_entity_id(hass))
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)
    t_ms = now_ms()

    fake_station.push_camera_event(
        DetectionType.DOORBELL_PRESS, unique_id=_RECORDING_ID, session_id="s-2", trigger_time=t_ms
    )
    await wait_until(lambda: _handled(eufy, entry) == 1)
    fake_station.push_camera_event(
        DetectionType.PERSON, unique_id=_RECORDING_ID, session_id="s-1", trigger_time=t_ms + 900
    )
    await wait_until(lambda: _handled(eufy, entry) == 2)
    await hass.async_block_till_done()

    assert len(_written(ring_states)) == 1
    assert len(_written(detection_states)) == 1, "the person detection was not fired"
    detection = hass.states.get(_detection_entity_id(hass))
    assert detection is not None and detection.attributes["event_type"] == "person"
    assert fallback == []

    await _unload(hass, entry)


async def test_a_press_and_its_copies_ring_once(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After a person detection of its recording, a press over P2P rings once: its
    cloud copy, its copy with a picture (an enrichment) and a ``push_count``
    2 repeat ring nothing more. A press in a new session of the recording rings again."""
    _ring_on_the_synthetic_camera(monkeypatch)
    entry = await set_up_warm(hass, seed_warm_cache)
    eufy = built_clients[-1]
    deduplicator = eufy.deduplicator
    assert deduplicator is not None
    ring_states = record_states(hass, _doorbell_entity_id(hass))
    detection_states = record_states(hass, _detection_entity_id(hass))
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)
    t_ms = now_ms()
    press = _press_inner(t_ms + 4300, "s-2")

    fake_station.push_camera_event(
        DetectionType.PERSON, unique_id=_RECORDING_ID, session_id="s-1", trigger_time=t_ms
    )
    await wait_until(lambda: _handled(eufy, entry) == 1)
    fake_station.push_camera_event(
        DetectionType.DOORBELL_PRESS,
        unique_id=_RECORDING_ID,
        session_id="s-2",
        trigger_time=t_ms + 4300,
    )
    await wait_until(lambda: _handled(eufy, entry) == 2)
    await hass.async_block_till_done()
    assert len(_written(ring_states)) == 1, "the press was not rung"

    assert not _deliver_cloud(eufy, entry, _cloud_copy(press, span="span-press-1"))
    with_picture = _cloud_copy(
        {**press, "pic_url": "https://example.com/press.jpg"}, span="span-press-2"
    )
    assert _deliver_cloud(eufy, entry, with_picture), (
        "the copy with a picture was not admitted as an enrichment"
    )
    repeat = _cloud_copy({**press, "push_count": 2}, span="span-press-3")
    assert not _deliver_cloud(eufy, entry, repeat)
    assert deduplicator.dropped_repeats == 1
    await hass.async_block_till_done()
    assert len(_written(ring_states)) == 1

    fake_station.push_camera_event(
        DetectionType.DOORBELL_PRESS,
        unique_id=_RECORDING_ID,
        session_id="s-3",
        trigger_time=t_ms + 9100,
    )
    await wait_until(lambda: len(_written(ring_states)) == 2)
    await hass.async_block_till_done()

    assert len(_written(detection_states)) == 1
    assert fallback == []

    await _unload(hass, entry)


async def test_a_sound_then_a_press_of_one_session_rings_once(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sound push, then a press in the same session: the doorbell rings once (a copy of
    the press rings nothing more); the sound goes to the bus event once."""
    _ring_on_the_synthetic_camera(monkeypatch)
    entry = await set_up_warm(hass, seed_warm_cache)
    eufy = built_clients[-1]
    ring_states = record_states(hass, _doorbell_entity_id(hass))
    detection_states = record_states(hass, _detection_entity_id(hass))
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)
    t_ms = now_ms()

    fake_station.push_camera_event(
        DetectionType.SOUND, unique_id=_RECORDING_ID, session_id="s-2", trigger_time=t_ms
    )
    await wait_until(lambda: _handled(eufy, entry) == 1)
    for handled in (2, 3):
        fake_station.push_camera_event(
            DetectionType.DOORBELL_PRESS,
            unique_id=_RECORDING_ID,
            session_id="s-2",
            trigger_time=t_ms + 1200,
        )
        await wait_until(lambda handled=handled: _handled(eufy, entry) == handled)
    await hass.async_block_till_done()

    assert len(_written(ring_states)) == 1, "the press was not rung once"
    assert [e.data["event_type"] for e in fallback] == [int(DetectionType.SOUND)]
    assert detection_states == []

    await _unload(hass, entry)
