"""Baby and pet cameras: standalone cameras whose cloud pushes name another product line.

A baby camera's (``eufy_care``) and a pet camera's (``eufy_pet``) pushes share the
security event body; the library reads the codes those lines use otherwise (a baby
leaving its safety zone, a pet moving or barking, a temperature alarm) as no detection.
Sound and crying sensors are built where the model's data has the detection's
notification setting. Every push here is synthetic and goes through the library's own
decoder and de-duplicator, as the push listener delivers it.
"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, Final

import eufy_home_security.station
import pytest
from conftest import entity_id_for, now_ms, record_states, set_up_warm, state_of, wait_until
from eufy_home_security import (
    DetectionType,
    EventSource,
    ProductLine,
    PushMessageType,
    SecurityEvent,
    Station,
    entity_unique_id,
)
from eufy_home_security.devices import DeviceKind
from eufy_home_security.devices.model_settings import settings_of
from eufy_home_security.p2p import session as session_module
from eufy_home_security.p2p.messages import STANDALONE_RECEIPT_LEN
from eufy_home_security.push.decode import decode_push
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from homeassistant.components.alarm_control_panel import DOMAIN as ALARM_DOMAIN
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from custom_components.eufy_home_security import detections, diagnostics
from custom_components.eufy_home_security.const import (
    ALARM_EVENT_KEY,
    CRYING_DETECTED_KEY,
    DETECTION_EVENT_KEY,
    DOMAIN,
    EVENT_EUFY_HOME_SECURITY,
    GUARD_MODE_KEY,
    MOTION_DETECTED_KEY,
    PERSON_DETECTED_KEY,
    PET_DETECTED_KEY,
    SOUND_DETECTED_KEY,
    VEHICLE_DETECTED_KEY,
)

BABY_SN: Final = "T8354" + SYNTHETIC.camera_sn[5:]
PET_SN: Final = "T7203" + SYNTHETIC.camera_sn[5:]
# A baby camera whose model has no bundled settings data.
NO_DATA_BABY_SN: Final = "T8360" + SYNTHETIC.camera_sn[5:]
# The device type a standalone fake labels its one parameter block with.
_DEVICE_TYPE: Final = 48
_CAMERA_KEYS: Final = (
    MOTION_DETECTED_KEY,
    PERSON_DETECTED_KEY,
    PET_DETECTED_KEY,
    VEHICLE_DETECTED_KEY,
)
_SOUND_KEYS: Final = (SOUND_DETECTED_KEY, CRYING_DETECTED_KEY)


def _cloud_entry(serial: str) -> dict[str, Any]:
    return {
        "device_sn": serial,
        "device_type": _DEVICE_TYPE,
        "device_name": "Nursery",
        "parent_sn": serial,
        "device_channel": _DEVICE_TYPE,
        "p2p_did": SYNTHETIC.did,
        "local_ip": SYNTHETIC.station_ip,
        "params": [{"param_type": 1224, "param_value": "1", "update_time": 1.7e9}],
    }


@pytest.fixture(params=[BABY_SN], ids=["baby"])
async def fake_station(request: pytest.FixtureRequest) -> AsyncIterator[FakeStation]:
    """A started standalone camera of the parametrized serial (a baby camera by default)."""
    station = FakeStation(
        serial=request.param,
        cipher_id=98,
        receipt_len=STANDALONE_RECEIPT_LEN,
        guard_mode=1,
        params={_DEVICE_TYPE: {1224: "1"}, 255: {1216: "Nursery"}},
    )
    await station.start()
    yield station
    station.stop()


@pytest.fixture
def fake_cloud(fake_station: FakeStation) -> FakeCloud:
    return FakeCloud(
        devices=[_cloud_entry(fake_station.serial)],
        owner_ids={fake_station.serial: fake_station.account_id},
        cipher_keys={fake_station.serial: fake_station.ecc_private_key_hex},
    )


@pytest.fixture(autouse=True)
def _clients(built_clients: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Every entry's client reaches the fake cloud; the fake camera answers no storage
    query, so the read gives up after a tenth of a second."""
    monkeypatch.setattr(session_module, "STORAGE_TIMEOUT", 0.1)
    monkeypatch.setattr(session_module, "SD_INFO_TIMEOUT", 0.1)
    # A detection's live image waits this long for the picture size to settle.
    monkeypatch.setattr(eufy_home_security.station, "SETTLE_STANDALONE", 0.1)


_PET = pytest.mark.parametrize("fake_station", [PET_SN], ids=["pet"], indirect=True)


def _push(
    serial: str,
    app_tab: str,
    *,
    msg_type: int,
    event_type: int | None,
    unique_id: str | None,
    session_id: str | None = None,
    trigger_ms: int | None = None,
) -> dict[str, Any]:
    """A cloud push of ``app_tab`` naming the standalone camera as its own station;
    ``trigger_ms`` defaults to now."""
    inner: dict[str, Any] = {
        "msg_type": msg_type,
        "device_sn": serial,
        "station_sn": serial,
        "channel": 0,
        "trigger_time": now_ms() if trigger_ms is None else trigger_ms,
    }
    if unique_id is not None:
        inner["unique_id"] = unique_id
    if session_id is not None:
        inner["session_id"] = session_id
    if event_type is not None:
        inner["event_type"] = event_type
    return {
        "app_tab": app_tab,
        "station_sn": serial,
        "device_sn": serial,
        "span_id": f"span-{unique_id}-{session_id}-{event_type}",
        "payload": base64.b64encode(json.dumps(inner).encode()).decode(),
    }


async def _deliver(hass: HomeAssistant, entry: MockConfigEntry, data: dict[str, Any]) -> None:
    """Decode ``data`` and deliver it through the client's de-duplicator to the router."""
    assert await _offer(hass, entry, data), "the de-duplicator dropped the push"


async def _offer(hass: HomeAssistant, entry: MockConfigEntry, data: dict[str, Any]) -> bool:
    """Like :func:`_deliver`; whether the de-duplicator let the push through."""
    deduplicator = entry.runtime_data.eufy.deduplicator
    assert deduplicator is not None
    admitted = deduplicator.admit(decode_push(data))
    if admitted is not None:
        entry.runtime_data.router.handle(admitted)
    await hass.async_block_till_done()
    return admitted is not None


def _detection_entity_ids(hass: HomeAssistant, serial: str) -> list[str]:
    """The camera's detection sensors that exist, and its detection event."""
    registry = er.async_get(hass)
    ids = [
        entity_id_for(hass, BINARY_SENSOR_DOMAIN, serial, key)
        for key in (*_CAMERA_KEYS, *_SOUND_KEYS)
        if registry.async_get_entity_id(BINARY_SENSOR_DOMAIN, DOMAIN, entity_unique_id(serial, key))
    ]
    return [*ids, entity_id_for(hass, EVENT_DOMAIN, serial, DETECTION_EVENT_KEY)]


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_standalone_baby_camera_gets_the_camera_and_sound_entities(
    hass: HomeAssistant, fake_cloud: FakeCloud, seed_warm_cache: Callable[..., None]
) -> None:
    """Its model's data has the sound and crying notifications: six detection sensors,
    and a detection event that declares both sound types."""
    entry = await set_up_warm(hass, seed_warm_cache)

    for key in (*_CAMERA_KEYS, *_SOUND_KEYS):
        assert state_of(hass, entity_id_for(hass, BINARY_SENSOR_DOMAIN, BABY_SN, key)) == "off"
    for key in _SOUND_KEYS:
        sensor = hass.states.get(entity_id_for(hass, BINARY_SENSOR_DOMAIN, BABY_SN, key))
        assert sensor is not None and sensor.attributes["device_class"] == "sound"
    event = hass.states.get(entity_id_for(hass, EVENT_DOMAIN, BABY_SN, DETECTION_EVENT_KEY))
    assert event is not None
    assert event.attributes["event_types"] == [
        *detections.DETECTION_EVENT_TYPE_NAMES,
        "sound",
        "crying",
    ]

    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("detection", "key", "event_type"),
    [
        (DetectionType.SOUND, SOUND_DETECTED_KEY, "sound"),
        (DetectionType.CRYING, CRYING_DETECTED_KEY, "crying"),
    ],
    ids=["sound", "crying"],
)
async def test_a_care_push_reaches_the_baby_camera_s_sound_entities(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    detection: DetectionType,
    key: str,
    event_type: str,
) -> None:
    """A ``eufy_care`` push naming the camera as its own station turns on only its
    sensor, fires its detection event type and no fallback, and counts as baby care."""
    entry = await set_up_warm(hass, seed_warm_cache)
    states = {
        other: record_states(hass, entity_id_for(hass, BINARY_SENSOR_DOMAIN, BABY_SN, other))
        for other in (*_CAMERA_KEYS, *_SOUND_KEYS)
    }
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    await _deliver(
        hass,
        entry,
        _push(
            BABY_SN,
            ProductLine.BABY_CARE.value,
            msg_type=PushMessageType.INDOOR,
            event_type=int(detection),
            unique_id="0123456789abcdef0123456789abcdef",
        ),
    )

    assert {other: seen for other, seen in states.items() if seen} == {key: ["on"]}
    event = hass.states.get(entity_id_for(hass, EVENT_DOMAIN, BABY_SN, DETECTION_EVENT_KEY))
    assert event is not None and event.attributes["event_type"] == event_type
    assert fallback == []
    assert entry.runtime_data.router.events_received_by_product_line(BABY_SN) == {
        "eufy_security": 0,
        "eufy_care": 1,
        "eufy_pet": 0,
    }

    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("app_tab", "msg_type", "event_type", "meaning"),
    [
        ("eufy_care", 18, 3107, "baby left the safety zone"),
        ("eufy_care", 18, 3108, "baby entered the safety zone"),
        ("eufy_care", 20, None, "temperature alarm"),
        ("eufy_security", 18, 3199, None),
    ],
    ids=["care-3107", "care-3108", "care-msg-20", "security-uncatalogued"],
)
async def test_a_care_code_read_otherwise_touches_no_entity(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    app_tab: str,
    msg_type: int,
    event_type: int | None,
    meaning: str | None,
) -> None:
    """A baby leaving or entering its safety zone is no vehicle or dog, and a temperature
    alarm no lock event: no sensor or event entity changes; the fallback names its line
    and meaning. A security push's code has no meaning of its own."""
    await _assert_only_the_fallback(
        hass, seed_warm_cache, BABY_SN, app_tab, msg_type, event_type, meaning
    )


@_PET
@pytest.mark.parametrize(
    ("msg_type", "event_type", "meaning"),
    [
        (18, 3103, "pet moving"),
        (18, 3107, "pet moving"),
        (18, 3111, "pet barking"),
        (18, 3112, "new pet diary entry"),
        (20, None, "temperature alarm"),
    ],
    ids=["3103", "3107", "3111", "3112", "msg-20"],
)
async def test_a_pet_code_read_otherwise_touches_no_entity(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    msg_type: int,
    event_type: int | None,
    meaning: str,
) -> None:
    """A pet moving rings nothing and counts as no vehicle, barking and a diary entry as
    no person, a temperature alarm as no lock event."""
    await _assert_only_the_fallback(
        hass, seed_warm_cache, PET_SN, "eufy_pet", msg_type, event_type, meaning
    )


async def _assert_only_the_fallback(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    serial: str,
    app_tab: str,
    msg_type: int,
    event_type: int | None,
    meaning: str | None,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    states = {
        entity_id: record_states(hass, entity_id)
        for entity_id in _detection_entity_ids(hass, serial)
    }
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    await _deliver(
        hass,
        entry,
        _push(
            serial,
            app_tab,
            msg_type=msg_type,
            event_type=event_type,
            unique_id="fedcba9876543210fedcba9876543210",
        ),
    )

    assert {entity_id: seen for entity_id, seen in states.items() if seen} == {}
    assert len(fallback) == 1
    data = fallback[0].data
    assert (data["msg_type"], data["event_type"]) == (msg_type, event_type)
    assert (data["product_line"], data["meaning"]) == (app_tab, meaning)
    assert data["source"] == "cloud"

    await _unload(hass, entry)


@_PET
async def test_a_pet_camera_s_dog_detections_light_its_pet_sensor(
    hass: HomeAssistant, fake_cloud: FakeCloud, seed_warm_cache: Callable[..., None]
) -> None:
    """A pet camera's model has no settings data: no sound sensors. Its dog detection
    lights the pet sensor and fires the pet event type."""
    entry = await set_up_warm(hass, seed_warm_cache)
    registry = er.async_get(hass)
    for key in _SOUND_KEYS:
        assert (
            registry.async_get_entity_id(
                BINARY_SENSOR_DOMAIN, DOMAIN, entity_unique_id(PET_SN, key)
            )
            is None
        )
    pet = record_states(hass, entity_id_for(hass, BINARY_SENSOR_DOMAIN, PET_SN, PET_DETECTED_KEY))

    await _deliver(
        hass,
        entry,
        _push(
            PET_SN,
            ProductLine.PET.value,
            msg_type=PushMessageType.INDOOR,
            event_type=int(DetectionType.DOG_POOP),
            unique_id="00112233445566778899aabbccddeeff",
        ),
    )

    assert pet == ["on"]
    event = hass.states.get(entity_id_for(hass, EVENT_DOMAIN, PET_SN, DETECTION_EVENT_KEY))
    assert event is not None and event.attributes["event_type"] == "pet"
    # A detection of a standalone camera asks it for its images: let that finish.
    await wait_until(lambda: not entry.runtime_data.snapshots.busy, timeout=20)

    await _unload(hass, entry)


async def test_crying_in_each_session_of_one_recording_fires_each_time(
    hass: HomeAssistant, fake_cloud: FakeCloud, seed_warm_cache: Callable[..., None]
) -> None:
    """Crying pushes of two sessions under one recording's ``unique_id`` are two
    occurrences: the detection event fires ``crying`` twice, the sensor stays on."""
    entry = await set_up_warm(hass, seed_warm_cache)
    crying = record_states(
        hass, entity_id_for(hass, BINARY_SENSOR_DOMAIN, BABY_SN, CRYING_DETECTED_KEY)
    )
    fired = record_states(hass, entity_id_for(hass, EVENT_DOMAIN, BABY_SN, DETECTION_EVENT_KEY))
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    for session_id in ("s-1", "s-2"):
        await _deliver(
            hass,
            entry,
            _push(
                BABY_SN,
                ProductLine.BABY_CARE.value,
                msg_type=PushMessageType.INDOOR,
                event_type=int(DetectionType.CRYING),
                unique_id="0123456789abcdef0123456789abcdef",
                session_id=session_id,
            ),
        )

    assert len(fired) == 2
    event = hass.states.get(entity_id_for(hass, EVENT_DOMAIN, BABY_SN, DETECTION_EVENT_KEY))
    assert event is not None and event.attributes["event_type"] == "crying"
    assert crying == ["on"]
    assert fallback == []

    await _unload(hass, entry)


@pytest.mark.parametrize(
    "order",
    [
        (DetectionType.SOUND, DetectionType.CRYING),
        (DetectionType.CRYING, DetectionType.SOUND),
    ],
    ids=["sound-then-crying", "crying-then-sound"],
)
async def test_sound_and_crying_of_one_session_turn_on_both_in_either_order(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    order: tuple[DetectionType, DetectionType],
) -> None:
    """A sound and a crying push of one session are two own kinds: each fires its
    detection event and turns on its own sensor, whichever comes first."""
    entry = await set_up_warm(hass, seed_warm_cache)
    sensors = {
        DetectionType.SOUND: record_states(
            hass, entity_id_for(hass, BINARY_SENSOR_DOMAIN, BABY_SN, SOUND_DETECTED_KEY)
        ),
        DetectionType.CRYING: record_states(
            hass, entity_id_for(hass, BINARY_SENSOR_DOMAIN, BABY_SN, CRYING_DETECTED_KEY)
        ),
    }
    event_id = entity_id_for(hass, EVENT_DOMAIN, BABY_SN, DETECTION_EVENT_KEY)
    fired: list[str] = []
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)
    t_ms = now_ms()

    for offset_ms, event_type in enumerate(order):
        await _deliver(
            hass,
            entry,
            _push(
                BABY_SN,
                ProductLine.BABY_CARE.value,
                msg_type=PushMessageType.INDOOR,
                event_type=int(event_type),
                unique_id="0123456789abcdef0123456789abcdef",
                session_id="s-1",
                trigger_ms=t_ms + 1000 * offset_ms,
            ),
        )
        state = hass.states.get(event_id)
        assert state is not None
        fired.append(state.attributes["event_type"])

    assert fired == [event_type.name.lower() for event_type in order]
    assert sensors[DetectionType.SOUND] == ["on"]
    assert sensors[DetectionType.CRYING] == ["on"]
    assert fallback == []

    await _unload(hass, entry)


@_PET
@pytest.mark.parametrize(
    ("unique_id", "session_id"),
    [("00112233445566778899aabbccddeeff", "s-1"), (None, None)],
    ids=["recording", "same-second"],
)
async def test_a_dog_push_of_a_pet_detection_s_occurrence_fires_one_pet_event(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    unique_id: str | None,
    session_id: str | None,
) -> None:
    """A dog push after a pet detection of the same occurrence (its recording and
    session, or without ids its second) is no second detection: one ``pet`` event."""
    entry = await set_up_warm(hass, seed_warm_cache)
    pet = record_states(hass, entity_id_for(hass, BINARY_SENSOR_DOMAIN, PET_SN, PET_DETECTED_KEY))
    fired = record_states(hass, entity_id_for(hass, EVENT_DOMAIN, PET_SN, DETECTION_EVENT_KEY))
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)
    t_ms = now_ms() // 1000 * 1000

    for event_type, offset_ms in ((DetectionType.PET, 0), (DetectionType.DOG, 400)):
        await _offer(
            hass,
            entry,
            _push(
                PET_SN,
                ProductLine.PET.value,
                msg_type=PushMessageType.INDOOR,
                event_type=int(event_type),
                unique_id=unique_id,
                session_id=session_id,
                trigger_ms=t_ms + offset_ms,
            ),
        )

    assert len(fired) == 1
    assert pet == ["on"]
    assert fallback == []
    # A detection of a standalone camera asks it for its images: let that finish.
    await wait_until(lambda: not entry.runtime_data.snapshots.busy, timeout=20)

    await _unload(hass, entry)


@pytest.mark.parametrize("fake_station", [NO_DATA_BABY_SN], ids=["T8360"], indirect=True)
async def test_a_sound_setting_found_after_setup_waits_for_the_next_reload(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Setup decides a camera's sound sensors once, for the entities and the router
    alike: a model whose settings name the sound setting only after setup (a listing that
    arrives later) keeps sending its sound push to the bus event, never to a sensor or
    event type it does not have. The reload builds the sensors."""
    entry = await set_up_warm(hass, seed_warm_cache)
    registry = er.async_get(hass)
    sound_ids = [
        registry.async_get_entity_id(
            BINARY_SENSOR_DOMAIN, DOMAIN, entity_unique_id(NO_DATA_BABY_SN, key)
        )
        for key in _SOUND_KEYS
    ]
    assert sound_ids == [None, None]
    listed = {sound.setting for sound in detections.SOUND_DETECTIONS.values()}
    has_setting = Station.has_setting

    def _has_setting(station: Station, key: str, device_sn: str | None = None) -> bool | None:
        return True if key in listed else has_setting(station, key, device_sn)

    monkeypatch.setattr(Station, "has_setting", _has_setting)
    states = {
        entity_id: record_states(hass, entity_id)
        for entity_id in _detection_entity_ids(hass, NO_DATA_BABY_SN)
    }
    fallback = async_capture_events(hass, EVENT_EUFY_HOME_SECURITY)

    await _deliver(
        hass,
        entry,
        _push(
            NO_DATA_BABY_SN,
            ProductLine.BABY_CARE.value,
            msg_type=PushMessageType.INDOOR,
            event_type=int(DetectionType.SOUND),
            unique_id="0123456789abcdef0123456789abcdef",
        ),
    )

    assert {entity_id: seen for entity_id, seen in states.items() if seen} == {}
    assert [(e.data["msg_type"], e.data["event_type"]) for e in fallback] == [
        (int(PushMessageType.INDOOR), int(DetectionType.SOUND))
    ]

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    for key in _SOUND_KEYS:
        assert (
            state_of(hass, entity_id_for(hass, BINARY_SENSOR_DOMAIN, NO_DATA_BABY_SN, key)) == "off"
        )

    await _unload(hass, entry)


def _alarm_push(serial: str, app_tab: str, content: str, unique_id: str) -> dict[str, Any]:
    """A cloud alarm push (``msg_type`` 10) without an alarm type: ``content`` tells a
    stop ("turned off") from a start."""
    data = _push(
        serial, app_tab, msg_type=PushMessageType.ALARM, event_type=None, unique_id=unique_id
    )
    data["content"] = content
    return data


@pytest.mark.parametrize(
    ("fake_station", "app_tab"),
    [(BABY_SN, "eufy_care"), (PET_SN, "eufy_pet")],
    ids=["baby", "pet"],
    indirect=["fake_station"],
)
async def test_a_standalone_camera_s_cloud_alarm_drives_its_panel_and_alarm_event(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    fake_station: FakeStation,
    app_tab: str,
) -> None:
    """A baby or pet camera is its own station: the library's alarm start and end from
    its cloud alarm pushes show triggered on its panel and back, and fire its alarm
    event, as for any standalone camera."""
    serial = fake_station.serial
    entry = await set_up_warm(hass, seed_warm_cache)
    eufy = entry.runtime_data.eufy
    panel = entity_id_for(hass, ALARM_DOMAIN, serial, GUARD_MODE_KEY)
    alarm = entity_id_for(hass, EVENT_DOMAIN, serial, ALARM_EVENT_KEY)
    armed = state_of(hass, panel)
    assert armed not in ("triggered", "unavailable")
    fired = record_states(hass, alarm)

    # The FCM listener's own entry point.
    eufy._on_push(decode_push(_alarm_push(serial, app_tab, "Alarm", "a" * 32)))
    await hass.async_block_till_done()

    assert state_of(hass, panel) == "triggered"
    event = hass.states.get(alarm)
    assert event is not None and event.attributes["event_type"] == "alarm_triggered"

    eufy._on_push(decode_push(_alarm_push(serial, app_tab, "Alarm turned off", "b" * 32)))
    await hass.async_block_till_done()

    assert state_of(hass, panel) == armed
    event = hass.states.get(alarm)
    assert event is not None and event.attributes["event_type"] == "alarm_stopped"
    assert len(fired) == 2

    await _unload(hass, entry)


async def test_diagnostics_count_the_cloud_events_by_product_line(
    hass: HomeAssistant, fake_cloud: FakeCloud, seed_warm_cache: Callable[..., None]
) -> None:
    """One counter per product line; a P2P event names none and is not counted."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _deliver(
        hass,
        entry,
        _push(
            BABY_SN,
            "eufy_care",
            msg_type=18,
            event_type=3107,
            unique_id="0123456789abcdef0123456789abcdef",
        ),
    )
    entry.runtime_data.router.handle(
        SecurityEvent(
            source=EventSource.P2P,
            station_sn=BABY_SN,
            device_sn=BABY_SN,
            msg_type=18,
            event_type=3103,
            event_time_ms=now_ms(),
        )
    )
    await hass.async_block_till_done()

    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)

    (station,) = result["stations"].values()
    assert station["events_received_by_product_line"] == {
        "eufy_security": 0,
        "eufy_care": 1,
        "eufy_pet": 0,
    }
    assert sum(station["events_received_by_cipher"].values()) == 2

    await _unload(hass, entry)


class _Station:
    """A stand-in exposing only ``has_setting``: the keys its model has."""

    def __init__(self, keys: frozenset[str] | None) -> None:
        self._keys = keys

    def has_setting(self, key: str, device_sn: str | None = None) -> bool | None:
        del device_sn
        return None if self._keys is None else key in self._keys


@pytest.mark.parametrize(
    ("keys", "kind", "expected"),
    [
        (
            frozenset({"notification_ai_sound_switch", "notification_ai_crying_switch"}),
            DeviceKind.CAMERA,
            (SOUND_DETECTED_KEY, CRYING_DETECTED_KEY),
        ),
        (frozenset({"notification_ai_sound_switch"}), DeviceKind.CAMERA, (SOUND_DETECTED_KEY,)),
        (frozenset({"notification_ai_crying_switch"}), DeviceKind.DOORBELL, (CRYING_DETECTED_KEY,)),
        (frozenset({"sound_detection_status"}), DeviceKind.CAMERA, ()),
        (None, DeviceKind.CAMERA, ()),
        (
            frozenset({"notification_ai_sound_switch", "notification_ai_crying_switch"}),
            DeviceKind.SENSOR,
            (),
        ),
    ],
    ids=["both", "sound", "doorbell-crying", "other-setting", "no-data", "not-a-camera"],
)
def test_sound_sensors_follow_the_model_s_notification_settings(
    keys: frozenset[str] | None, kind: DeviceKind, expected: tuple[str, ...]
) -> None:
    """Built for a camera or doorbell whose model has the detection's notification
    setting; a model without settings data (``has_setting`` None) builds none."""
    station: Any = _Station(keys)
    assert detections.sound_detection_keys(station, BABY_SN, kind) == expected
    assert detections.sound_detections(expected) == frozenset(
        detections.SOUND_DETECTIONS[key].detection for key in expected
    )


@pytest.mark.parametrize(
    ("serial", "expected"),
    [
        ("T8352" + SYNTHETIC.camera_sn[5:], (SOUND_DETECTED_KEY, CRYING_DETECTED_KEY)),
        (BABY_SN, (SOUND_DETECTED_KEY, CRYING_DETECTED_KEY)),
        ("T8360" + SYNTHETIC.camera_sn[5:], ()),
        ("T7200" + SYNTHETIC.camera_sn[5:], ()),
        (PET_SN, ()),
        (SYNTHETIC.camera_sn, ()),
    ],
)
def test_the_bundled_model_data_decides_the_sound_sensors(
    serial: str, expected: tuple[str, ...]
) -> None:
    """The baby cameras with model data get both; a baby or pet camera without any, and
    a camera whose data lacks the settings, get none."""
    keys = frozenset(settings_of(serial[:5], standalone=True))
    station: Any = _Station(keys or None)
    kind = detections.entity_kind(serial)
    assert detections.sound_detection_keys(station, serial, kind) == expected


def _event(
    detection: DetectionType | None, line: ProductLine | None, **fields: Any
) -> SecurityEvent:
    return SecurityEvent(
        source=EventSource.CLOUD if line is not None else EventSource.P2P,
        station_sn=BABY_SN,
        device_sn=BABY_SN,
        msg_type=fields.pop("msg_type", 18),
        event_type=None if detection is None else int(detection),
        event_time_ms=now_ms(),
        product_line=line,
        **fields,
    )


def test_a_sound_is_consumed_only_on_a_camera_with_its_sensor() -> None:
    """Without the sound detections a sound push goes to the fallback, as before."""
    sound = _event(DetectionType.SOUND, ProductLine.BABY_CARE)
    crying = _event(DetectionType.CRYING, ProductLine.BABY_CARE)
    both = frozenset({DetectionType.SOUND, DetectionType.CRYING})
    only_sound = frozenset({DetectionType.SOUND})
    camera = DeviceKind.CAMERA
    assert detections.device_event_consumed(BABY_SN, None, camera, sound, both)
    assert detections.device_event_consumed(BABY_SN, None, camera, crying, both)
    assert not detections.device_event_consumed(BABY_SN, None, camera, crying, only_sound)
    assert not detections.device_event_consumed(BABY_SN, None, camera, sound)
    assert detections.device_event_type(sound, both) == "sound"
    assert detections.device_event_type(crying, only_sound) is None
    assert detections.device_event_type(sound, frozenset()) is None
    # A sound never asks for a still.
    assert not detections.snapshot_wanted(camera, _event(DetectionType.SOUND, None, record_id=1))


def test_a_pet_line_doorbell_code_rings_no_doorbell() -> None:
    """The same 3103 rings a doorbell on a security push and nothing on a pet push."""
    doorbell = "T8210" + SYNTHETIC.camera_sn[5:]
    kind = detections.entity_kind(doorbell)
    assert detections.has_doorbell_entity(doorbell, None)
    press = _event(DetectionType.DOORBELL_PRESS, ProductLine.SECURITY)
    moving = _event(DetectionType.DOORBELL_PRESS, ProductLine.PET)
    assert detections.device_event_consumed(doorbell, None, kind, press)
    assert not detections.device_event_consumed(doorbell, None, kind, moving)
    temperature = _event(None, ProductLine.PET, msg_type=20)
    assert temperature.message_type is None
    assert not detections.station_event_consumed(temperature)
    assert not detections.dropped_without_trace(temperature)


def test_every_sound_sensor_and_event_type_has_its_text() -> None:
    """``strings.json`` names each sound sensor and each sound event type, and no sound
    event type repeats a detection event type."""
    strings = json.loads(
        (Path(detections.__file__).parent / "strings.json").read_text(encoding="utf-8")
    )
    sensors = strings["entity"]["binary_sensor"]
    types = strings["entity"]["event"][DETECTION_EVENT_KEY]["state_attributes"]["event_type"]
    for key, sound in detections.SOUND_DETECTIONS.items():
        assert sensors[key]["name"]
        assert types["state"][sound.event_type]
        assert sound.event_type not in detections.DETECTION_EVENT_TYPE_NAMES
