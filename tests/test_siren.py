"""Sirens: a camera's own alarm, an accessory's alarm test and the HomeBase siren, where
the eufy app offers them.

A camera siren sends the library's device alarm (30 s, as the eufy app) and shows the
state the library reports (``Station.device_alarm_on``). An accessory's siren runs the
app's short alarm test and shows the same state plus ``alarm_test``. The HomeBase siren
shows ``Station.alarming``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, Final, cast

import pytest
from conftest import (
    SENSOR_SN,
    add_entry,
    add_motion_sensor,
    configure_options,
    entity_id_for,
    open_options_form,
    record_states,
    set_up_warm,
    setup_entry,
    state_of,
    wait_until,
)
from eufy_home_security import (
    AccountRejectedError,
    CameraWakeError,
    CipherUnusableError,
    CommandNotAppliedError,
    CommandOutcome,
    CommandRejectedError,
    CommandUnsupportedError,
    CommunicationError,
    DeviceAlarm,
    DeviceAlarmChanged,
    DeviceTimeoutError,
    EufySecurity,
    EufySecurityError,
    KeyRejectedError,
    ManagedAlarmActiveError,
    ManagedAlarmChanged,
    ManagedAlarmEnd,
    ManagedAlarmEndedError,
    RateLimitedError,
    SessionReplacedError,
    Station,
    StationFeature,
    UnsupportedError,
    entity_unique_id,
    redact_serial,
)
from eufy_home_security import station as station_module
from eufy_home_security.devices import Evidence, Support
from eufy_home_security.p2p import FrameType
from eufy_home_security.p2p import session as session_module
from eufy_home_security.p2p.messages import STANDALONE_RECEIPT_LEN
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation, camera_device
from homeassistant.components.alarm_control_panel import DOMAIN as ALARM_DOMAIN
from homeassistant.components.alarm_control_panel import AlarmControlPanelState
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN
from homeassistant.components.siren import (
    ATTR_AVAILABLE_TONES,
    ATTR_DURATION,
    ATTR_TONE,
    SirenEntityFeature,
)
from homeassistant.components.siren import DOMAIN as SIREN_DOMAIN
from homeassistant.components.siren.const import DATA_COMPONENT as SIREN_COMPONENT
from homeassistant.const import (
    ATTR_ASSUMED_STATE,
    ATTR_ENTITY_ID,
    ATTR_SUPPORTED_FEATURES,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.eufy_home_security import detections, errors, siren
from custom_components.eufy_home_security.const import (
    ALARM_EVENT_KEY,
    ALARM_TEST_KEY,
    ATTR_ALARM_TEST,
    ATTR_MANAGED_ALARM_ENDS_AT,
    CONF_REPEAT_ALARM_TEST,
    CONF_REPEAT_ALARM_TEST_DURATION,
    DOMAIN,
    GUARD_MODE_KEY,
    SIREN_KEY,
)

# The paired accessories have no block in the fake station's dump.
pytestmark = pytest.mark.usefixtures("short_param_settle")

_SET_TONE_FILE: Final = 1201
_SET_DEVS_TONE_FILE: Final = 1202
# The device-alarm types the T8160 on a HomeBase 3 is sent: sound, sound and light.
_SOUND_TYPE: Final = 10
_SOUND_AND_LIGHT_TYPE: Final = 23
# The light-only alarm type a standalone T8170 is sent.
_LIGHT_TYPE: Final = 22
# An alarm type no offered choice sends (a detection's siren).
_DETECTION_TYPE: Final = 3
# The synthetic camera's channel on the fake station.
_CAMERA_CHANNEL: Final = 0

_DEVICE_SIREN_FEATURES: Final = (
    SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF | SirenEntityFeature.TONES
)
_STATION_SIREN_FEATURES: Final = (
    SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF | SirenEntityFeature.DURATION
)

# An accessory's alarm test start, and the stop each accessory model sends.
_ALARM_TEST_START: Final = 1826
_MANUAL_STOP: Final = 1871
_DEVICE_SIREN_STOP: Final = 61017
# The paired accessory's channel on the fake station.
_ACCESSORY_CHANNEL: Final = 2
_ALARM_TEST_FEATURES: Final = SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF
# One synthetic serial per accessory model whose alarm is the app's alarm test.
_SIREN_ACCESSORY_SN: Final = "T8970P0000000001"
# A sensor the library offers a camera's alarms (sound, light, both), no alarm test.
_CAMERA_ALARM_SENSOR_SN: Final = "T870GP0000000001"
_ALARM_TEST_SERIALS: Final = (
    _SIREN_ACCESSORY_SN,
    "T8920P0000000001",
    "T90R0P0000000001",
    "T90G0P0000000001",
    "T90S0P0000000001",
)

# A T8170 standalone battery camera (its own station).
STANDALONE_SN: Final = "T8170P0000000001"
# A camera serial the account's device list does not name.
_UNLISTED_SN: Final = "T8160P0000000009"


def _camera_siren(hass: HomeAssistant) -> str:
    return entity_id_for(hass, SIREN_DOMAIN, SYNTHETIC.camera_sn, SIREN_KEY)


def _station_siren(hass: HomeAssistant) -> str:
    return entity_id_for(hass, SIREN_DOMAIN, SYNTHETIC.station_sn, SIREN_KEY)


def _siren_ids(hass: HomeAssistant) -> set[str]:
    """Every siren unique id the registry holds for this integration."""
    return {
        entry.unique_id
        for entry in er.async_get(hass).entities.values()
        if entry.domain == SIREN_DOMAIN and entry.platform == DOMAIN
    }


def _alarm_payloads(station: FakeStation, command: int) -> list[dict[str, Any]]:
    """The payloads of every ``command`` the fake station received, in order."""
    return [
        dict(obj["payload"])
        for obj in station.received
        if obj.get("cmd") == command and isinstance(obj.get("payload"), dict)
    ]


async def _turn_on(hass: HomeAssistant, entity_id: str, **data: Any) -> None:
    await hass.services.async_call(
        SIREN_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
    )
    await hass.async_block_till_done()


async def _turn_off(hass: HomeAssistant, entity_id: str) -> None:
    await hass.services.async_call(
        SIREN_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    await hass.async_block_till_done()


async def _after(hass: HomeAssistant, seconds: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _siren_frame(station: FakeStation, event_type: int, seconds: int) -> None:
    """The camera's device-siren frame, as the station sends it for any start or stop."""
    station.send_alarm_frame(
        FrameType.SIREN_NOTIFY,
        event_type,
        seconds,
        channel=_CAMERA_CHANNEL,
        cipher=station.state_cipher,
    )


def _tone_requests(station: FakeStation) -> list[tuple[int, int]]:
    """``(type, time_out)`` of every device alarm request the station received."""
    return [(p["type"], p["time_out"]) for p in _alarm_payloads(station, _SET_DEVS_TONE_FILE)]


def _sound_alarm_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    """Grade ``StationFeature.SOUND_ALARM`` unknown on every station."""
    real = Station.config_support

    def config_support(self: Station, feature: StationFeature) -> Evidence:
        if feature is StationFeature.SOUND_ALARM:
            return Evidence(Support.UNKNOWN, "graded unknown by the test")
        return real(self, feature)

    monkeypatch.setattr(Station, "config_support", config_support)


# ── which devices get a siren ─────────────────────────────────────────────────


async def test_a_camera_and_the_homebase_get_sirens_and_a_motion_sensor_none(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The camera's siren offers its model's alarms; the HomeBase's offers a duration."""
    add_motion_sensor(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)

    assert _siren_ids(hass) == {
        entity_unique_id(SYNTHETIC.camera_sn, SIREN_KEY),
        entity_unique_id(SYNTHETIC.station_sn, SIREN_KEY),
    }
    assert entity_unique_id(SENSOR_SN, SIREN_KEY) not in _siren_ids(hass)

    camera = hass.states.get(_camera_siren(hass))
    assert camera is not None
    # No report yet: unknown, not assumed off.
    assert camera.state == STATE_UNKNOWN
    assert camera.attributes[ATTR_SUPPORTED_FEATURES] == _DEVICE_SIREN_FEATURES
    assert camera.attributes[ATTR_AVAILABLE_TONES] == ["sound", "sound_and_light"]
    assert ATTR_ASSUMED_STATE not in camera.attributes

    station = hass.states.get(_station_siren(hass))
    assert station is not None
    assert station.state == STATE_OFF
    assert station.attributes[ATTR_SUPPORTED_FEATURES] == _STATION_SIREN_FEATURES
    assert ATTR_AVAILABLE_TONES not in station.attributes
    assert ATTR_ASSUMED_STATE not in station.attributes

    registry = er.async_get(hass)
    for entity_id in (_camera_siren(hass), _station_siren(hass)):
        registered = registry.async_get(entity_id)
        assert registered is not None
        assert registered.entity_category is None
        assert registered.translation_key == SIREN_KEY
        assert registered.has_entity_name

    await _unload(hass, entry)


async def test_no_homebase_siren_where_the_library_does_not_sound_the_station(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``StationFeature.SOUND_ALARM`` graded unknown: the camera keeps its siren."""
    _sound_alarm_unknown(monkeypatch)
    entry = await set_up_warm(hass, seed_warm_cache)

    assert _siren_ids(hass) == {entity_unique_id(SYNTHETIC.camera_sn, SIREN_KEY)}

    await _unload(hass, entry)


def test_a_station_never_gets_a_device_siren_for_its_own_serial() -> None:
    """The library sends a HomeBase's own device alarm as the station siren; that is the
    station siren entity's job, so a station that is not standalone gets none for it,
    even where its own serial is listed among its devices."""
    own = SimpleNamespace(device_sn=SYNTHETIC.camera_sn)
    paired = SimpleNamespace(device_sn="T8160P0000000001")
    station = SimpleNamespace(
        serial=SYNTHETIC.camera_sn,
        is_standalone=False,
        devices=(own, paired),
        device_alarms=lambda serial: (DeviceAlarm.SOUND,),
        device_alarm_test=lambda serial: False,
    )

    assert detections.device_siren_alarms(cast(Station, station)) == {
        "T8160P0000000001": (DeviceAlarm.SOUND,)
    }

    station.is_standalone = True
    assert set(detections.device_siren_alarms(cast(Station, station))) == {
        SYNTHETIC.camera_sn,
        "T8160P0000000001",
    }


def test_every_paired_device_the_library_offers_an_alarm_gets_a_device_siren() -> None:
    """Whatever the device's kind: an alarm-test accessory, a sensor with a camera-style
    alarm, a camera; a paired device the library offers no alarm gets none."""
    station = SimpleNamespace(
        serial=SYNTHETIC.station_sn,
        is_standalone=False,
        devices=tuple(
            SimpleNamespace(device_sn=serial)
            for serial in (_SIREN_ACCESSORY_SN, _CAMERA_ALARM_SENSOR_SN, "T8160P0000000001")
        )
        + (SimpleNamespace(device_sn=SENSOR_SN),),
        device_alarms=lambda serial: () if serial == SENSOR_SN else (DeviceAlarm.SOUND,),
        device_alarm_test=lambda serial: serial == _SIREN_ACCESSORY_SN,
    )

    assert set(detections.device_siren_alarms(cast(Station, station))) == {
        _SIREN_ACCESSORY_SN,
        _CAMERA_ALARM_SENSOR_SN,
        "T8160P0000000001",
    }


async def test_setup_forgets_the_siren_rows_of_served_devices_it_no_longer_builds(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A HomeBase whose siren the library no longer sounds and a camera offered no
    alarm lose their siren rows; a device the device list does not name keeps its row."""
    _sound_alarm_unknown(monkeypatch)
    real = Station.device_alarms

    def device_alarms(self: Station, device_sn: str) -> tuple[DeviceAlarm, ...]:
        return () if device_sn == SYNTHETIC.camera_sn else real(self, device_sn)

    monkeypatch.setattr(Station, "device_alarms", device_alarms)
    seed_warm_cache()
    entry = add_entry(hass)
    registry = er.async_get(hass)
    rows = {
        serial: registry.async_get_or_create(
            SIREN_DOMAIN,
            DOMAIN,
            entity_unique_id(serial, SIREN_KEY),
            config_entry=entry,
            translation_key=SIREN_KEY,
        )
        for serial in (SYNTHETIC.station_sn, SYNTHETIC.camera_sn, _UNLISTED_SN)
    }

    assert await setup_entry(hass, entry)

    assert registry.async_get(rows[SYNTHETIC.station_sn].entity_id) is None
    assert registry.async_get(rows[SYNTHETIC.camera_sn].entity_id) is None
    assert registry.async_get(rows[_UNLISTED_SN].entity_id) is not None

    await _unload(hass, entry)


async def test_setup_keeps_a_siren_row_another_entry_owns(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Only this entry's rows are forgotten, even for a serial it no longer builds."""
    _sound_alarm_unknown(monkeypatch)
    seed_warm_cache()
    other = MockConfigEntry(domain=DOMAIN, unique_id="other@example.invalid")
    other.add_to_hass(hass)
    registry = er.async_get(hass)
    row = registry.async_get_or_create(
        SIREN_DOMAIN,
        DOMAIN,
        entity_unique_id(SYNTHETIC.station_sn, SIREN_KEY),
        config_entry=other,
        translation_key=SIREN_KEY,
    )
    entry = add_entry(hass)

    assert await setup_entry(hass, entry)

    assert registry.async_get(row.entity_id) is not None

    await _unload(hass, entry)


async def test_setup_keeps_the_siren_rows_it_builds(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The rows of sirens this setup builds stay, with their entity ids."""
    seed_warm_cache()
    entry = add_entry(hass)
    registry = er.async_get(hass)
    rows = [
        registry.async_get_or_create(
            SIREN_DOMAIN,
            DOMAIN,
            entity_unique_id(serial, SIREN_KEY),
            config_entry=entry,
            translation_key=SIREN_KEY,
        )
        for serial in (SYNTHETIC.station_sn, SYNTHETIC.camera_sn)
    ]

    assert await setup_entry(hass, entry)

    for row in rows:
        assert registry.async_get(row.entity_id) is not None
    assert [state_of(hass, row.entity_id) for row in rows] == [STATE_OFF, STATE_UNKNOWN]

    await _unload(hass, entry)


# ── a camera siren ────────────────────────────────────────────────────────────


async def test_a_camera_siren_sounds_the_default_alarm_and_follows_the_device(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """No tone: the app's preselected alarm; on and off as the device reports them."""
    fake_station.siren_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)
    states = record_states(hass, entity_id)

    await _turn_on(hass, entity_id)
    assert _tone_requests(fake_station) == [(_SOUND_TYPE, 30)]
    assert state_of(hass, entity_id) == STATE_ON

    # The device's own end of the alarm, nothing sent.
    _siren_frame(fake_station, 0, 0)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)
    assert states == [STATE_ON, STATE_OFF]
    assert len(_alarm_payloads(fake_station, _SET_DEVS_TONE_FILE)) == 1

    await _unload(hass, entry)


async def test_a_camera_siren_the_station_refuses_for_the_account_names_the_station(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A -104 on the start: ``siren_account_rejected`` naming the siren and the station
    as the user sees it."""
    entry = await set_up_warm(hass, seed_warm_cache)
    coordinator = entry.runtime_data.coordinators[SYNTHETIC.station_sn]
    entity_id = _camera_siren(hass)

    async def refused(*args: Any, **kwargs: Any) -> None:
        raise AccountRejectedError(_SET_DEVS_TONE_FILE, -104)

    monkeypatch.setattr(coordinator.station, "async_trigger_device_alarm", refused)
    with pytest.raises(HomeAssistantError) as raised:
        await _turn_on(hass, entity_id)

    assert raised.value.translation_key == "siren_account_rejected"
    placeholders = raised.value.translation_placeholders or {}
    assert placeholders["station"] == errors.station_display_name(coordinator)
    assert placeholders["station"]
    await _unload(hass, entry)


async def test_a_camera_siren_reads_off_when_its_time_runs_out_without_an_end(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An alarm whose end frame never comes reads off once the library counts it down."""
    monkeypatch.setattr(station_module, "SIREN_EXPIRY_MARGIN_S", -0.9)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)

    _siren_frame(fake_station, _SOUND_TYPE, 1)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_ON)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)

    await _unload(hass, entry)


async def test_a_tone_sounds_that_alarm_and_the_stop_names_it(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A tone picks the alarm; turning off stops that one."""
    fake_station.siren_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)
    states = record_states(hass, entity_id)

    await _turn_on(hass, entity_id, **{ATTR_TONE: "sound_and_light"})
    assert state_of(hass, entity_id) == STATE_ON
    await _turn_off(hass, entity_id)
    assert state_of(hass, entity_id) == STATE_OFF

    assert _tone_requests(fake_station) == [(_SOUND_AND_LIGHT_TYPE, 30), (_SOUND_AND_LIGHT_TYPE, 0)]
    assert states == [STATE_ON, STATE_OFF]

    await _unload(hass, entry)


async def test_an_alarm_started_from_the_app_shows_on_and_its_stop_names_it(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An alarm this entity did not start: on from the device's report; the stop names
    the alarm the report names, only."""
    fake_station.siren_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)

    _siren_frame(fake_station, _SOUND_AND_LIGHT_TYPE, 30)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_ON)
    await _turn_off(hass, entity_id)

    assert _tone_requests(fake_station) == [(_SOUND_AND_LIGHT_TYPE, 0)]
    assert state_of(hass, entity_id) == STATE_OFF

    await _unload(hass, entry)


async def test_an_alarm_the_report_does_not_name_is_stopped_with_every_offered_alarm(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A detection's siren is on without a name: one stop per offered alarm, even with
    an alarm started here before."""
    fake_station.siren_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)
    await _turn_on(hass, entity_id, **{ATTR_TONE: "sound_and_light"})
    await _turn_off(hass, entity_id)

    _siren_frame(fake_station, _DETECTION_TYPE, 30)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_ON)
    await _turn_off(hass, entity_id)

    assert _tone_requests(fake_station)[2:] == [(_SOUND_TYPE, 0), (_SOUND_AND_LIGHT_TYPE, 0)]
    assert state_of(hass, entity_id) == STATE_OFF

    await _unload(hass, entry)


async def test_an_alarm_still_on_after_a_stop_round_gets_every_offered_stop_next(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Another alarm started while one is on is not reported: a stop that leaves the
    siren on is followed by one per offered alarm."""
    monkeypatch.setattr(session_module, "TONE_CONFIRM_TIMEOUT", 0.3)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)
    _siren_frame(fake_station, _SOUND_AND_LIGHT_TYPE, 30)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_ON)
    # The app switches to sound: the library reports no second on.
    _siren_frame(fake_station, _SOUND_TYPE, 30)

    await _turn_off(hass, entity_id)
    assert state_of(hass, entity_id) == STATE_ON
    await _turn_off(hass, entity_id)

    assert _tone_requests(fake_station) == [
        (_SOUND_AND_LIGHT_TYPE, 0),
        (_SOUND_AND_LIGHT_TYPE, 0),
        (_SOUND_TYPE, 0),
    ]

    # Once the device reports off, a later named alarm gets its own stop only.
    _siren_frame(fake_station, 0, 0)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)
    _siren_frame(fake_station, _SOUND_AND_LIGHT_TYPE, 30)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_ON)
    await _turn_off(hass, entity_id)
    assert _tone_requests(fake_station)[3:] == [(_SOUND_AND_LIGHT_TYPE, 0)]

    await _unload(hass, entry)


@pytest.mark.parametrize("case", ["other_station", "not_consuming"])
async def test_a_device_alarm_report_reaches_only_its_entry_while_it_consumes(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    case: str,
) -> None:
    """A report for a station this entry does not serve, or one after unload began,
    reaches no siren."""
    entry = await set_up_warm(hass, seed_warm_cache)
    seen: list[DeviceAlarmChanged] = []
    unsub = async_dispatcher_connect(
        hass, detections.device_alarm_signal(entry.entry_id, SYNTHETIC.camera_sn), seen.append
    )
    router = entry.runtime_data.router
    station_sn = "T8030P0000000099" if case == "other_station" else SYNTHETIC.station_sn
    if case == "not_consuming":
        router.async_stop_consuming()

    router.handle(DeviceAlarmChanged(station_sn=station_sn, device_sn=SYNTHETIC.camera_sn, on=True))
    await hass.async_block_till_done()

    assert seen == []
    # The control: the same report for this entry's station while it consumes arrives.
    if case == "not_consuming":
        router.async_start_consuming()
    router.handle(
        DeviceAlarmChanged(station_sn=SYNTHETIC.station_sn, device_sn=SYNTHETIC.camera_sn, on=True)
    )
    await hass.async_block_till_done()
    assert len(seen) == 1
    unsub()

    await _unload(hass, entry)


async def test_a_start_left_unconfirmed_is_stopped_with_its_alarm(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A start that may be sounding though unconfirmed: the stop names its alarm."""
    monkeypatch.setattr(session_module, "TONE_CONFIRM_TIMEOUT", 0.3)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)

    with pytest.raises(HomeAssistantError) as raised:
        await _turn_on(hass, entity_id, **{ATTR_TONE: "sound_and_light"})
    assert raised.value.translation_key == "siren_not_confirmed"
    assert state_of(hass, entity_id) == STATE_UNKNOWN

    fake_station.siren_frames = True
    await _turn_off(hass, entity_id)

    assert _tone_requests(fake_station) == [(_SOUND_AND_LIGHT_TYPE, 30), (_SOUND_AND_LIGHT_TYPE, 0)]

    await _unload(hass, entry)


async def test_after_the_device_reports_off_a_stop_names_the_last_alarm_started(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An off report ends every alarm started: a later stop names the last one only."""
    fake_station.siren_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)

    await _turn_on(hass, entity_id, **{ATTR_TONE: "sound_and_light"})
    await _turn_on(hass, entity_id)
    _siren_frame(fake_station, 0, 0)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)
    await _turn_off(hass, entity_id)

    assert _tone_requests(fake_station) == [
        (_SOUND_AND_LIGHT_TYPE, 30),
        (_SOUND_TYPE, 30),
        (_SOUND_TYPE, 0),
    ]

    await _unload(hass, entry)


async def test_a_second_start_with_another_alarm_is_stopped_with_both(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Each alarm started and not yet stopped gets its stop, the latest last, even after
    the first stop's off report; a later stop names the latest only."""
    fake_station.siren_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)

    await _turn_on(hass, entity_id, **{ATTR_TONE: "sound_and_light"})
    await _turn_on(hass, entity_id)
    await _turn_off(hass, entity_id)
    assert state_of(hass, entity_id) == STATE_OFF
    await _turn_off(hass, entity_id)

    assert _tone_requests(fake_station) == [
        (_SOUND_AND_LIGHT_TYPE, 30),
        (_SOUND_TYPE, 30),
        (_SOUND_AND_LIGHT_TYPE, 0),
        (_SOUND_TYPE, 0),
        (_SOUND_TYPE, 0),
    ]

    await _unload(hass, entry)


async def test_with_no_start_since_setup_a_stop_names_every_offered_alarm(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The alarm sounding is unknown (started before a restart, or from the app): one
    stop per alarm the camera offers, in the offered order."""
    fake_station.siren_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)

    await _turn_off(hass, entity_id)

    assert _tone_requests(fake_station) == [(_SOUND_TYPE, 0), (_SOUND_AND_LIGHT_TYPE, 0)]
    assert state_of(hass, entity_id) == STATE_OFF

    await _unload(hass, entry)


async def test_a_stop_of_every_alarm_tries_each_before_raising(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A refused stop does not skip the others; an unconfirmed one is no error. The
    refusal is raised once all were tried, and a later stop tries all again."""
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)
    stopped: list[DeviceAlarm | int | None] = []

    async def stop(
        self: Station, device_sn: str, alarm: DeviceAlarm | int | None = None, **kwargs: Any
    ) -> CommandOutcome:
        stopped.append(alarm)
        if alarm is DeviceAlarm.SOUND:
            raise CommandRejectedError(_SET_DEVS_TONE_FILE, 6, "refused")
        raise CommandNotAppliedError(_SET_DEVS_TONE_FILE)

    monkeypatch.setattr(Station, "async_stop_device_alarm", stop)
    for _ in range(2):
        with pytest.raises(HomeAssistantError) as raised:
            await _turn_off(hass, entity_id)
        assert raised.value.translation_key == "siren_rejected"

    assert stopped == [DeviceAlarm.SOUND, DeviceAlarm.SOUND_AND_LIGHT] * 2

    await _unload(hass, entry)


def _patch_alarms(
    monkeypatch: pytest.MonkeyPatch,
    stop_errors: dict[DeviceAlarm, EufySecurityError] | None = None,
) -> tuple[list[DeviceAlarm | int | None], list[DeviceAlarm | int | None]]:
    """Replace the station's device alarm calls; returns the started and stopped alarms.

    A start is confirmed; a stop raises its alarm's error from ``stop_errors``, else is
    confirmed.
    """
    started: list[DeviceAlarm | int | None] = []
    stopped: list[DeviceAlarm | int | None] = []

    async def start(
        self: Station, device_sn: str, alarm: DeviceAlarm | int | None = None, **kwargs: Any
    ) -> CommandOutcome:
        started.append(alarm)
        return CommandOutcome.APPLIED

    async def stop(
        self: Station, device_sn: str, alarm: DeviceAlarm | int | None = None, **kwargs: Any
    ) -> CommandOutcome:
        stopped.append(alarm)
        if stop_errors and isinstance(alarm, DeviceAlarm) and alarm in stop_errors:
            raise stop_errors[alarm]
        return CommandOutcome.APPLIED

    monkeypatch.setattr(Station, "async_trigger_device_alarm", start)
    monkeypatch.setattr(Station, "async_stop_device_alarm", stop)
    return started, stopped


async def test_a_stop_the_device_refused_is_not_sent_again(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An answered refusal is raised once; the next stop names the last alarm only."""
    _, stopped = _patch_alarms(
        monkeypatch,
        {DeviceAlarm.SOUND_AND_LIGHT: CommandRejectedError(_SET_DEVS_TONE_FILE, 6, "refused")},
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)
    await _turn_on(hass, entity_id, **{ATTR_TONE: "sound_and_light"})
    await _turn_on(hass, entity_id, **{ATTR_TONE: "sound"})

    with pytest.raises(HomeAssistantError) as raised:
        await _turn_off(hass, entity_id)
    assert raised.value.translation_key == "siren_rejected"
    await _turn_off(hass, entity_id)

    assert stopped == [DeviceAlarm.SOUND_AND_LIGHT, DeviceAlarm.SOUND, DeviceAlarm.SOUND]

    await _unload(hass, entry)


async def test_a_stop_the_device_never_answered_is_sent_again(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A stop with no answer leaves its alarm tracked, a refused one does not; the
    first failure is the one raised."""
    _, stopped = _patch_alarms(
        monkeypatch,
        {
            DeviceAlarm.SOUND: DeviceTimeoutError("no answer"),
            DeviceAlarm.SOUND_AND_LIGHT: CommandRejectedError(_SET_DEVS_TONE_FILE, 6, "refused"),
        },
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)
    await _turn_on(hass, entity_id, **{ATTR_TONE: "sound"})
    await _turn_on(hass, entity_id, **{ATTR_TONE: "sound_and_light"})

    with pytest.raises(HomeAssistantError) as raised:
        await _turn_off(hass, entity_id)
    assert raised.value.translation_key == "station_unreachable"
    with pytest.raises(HomeAssistantError) as raised:
        await _turn_off(hass, entity_id)
    assert raised.value.translation_key == "station_unreachable"

    assert stopped == [DeviceAlarm.SOUND, DeviceAlarm.SOUND_AND_LIGHT, DeviceAlarm.SOUND]

    await _unload(hass, entry)


async def test_the_same_alarm_started_twice_is_stopped_once(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A repeated start of one alarm is tracked once."""
    started, stopped = _patch_alarms(monkeypatch)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)

    await _turn_on(hass, entity_id, **{ATTR_TONE: "sound"})
    await _turn_on(hass, entity_id, **{ATTR_TONE: "sound_and_light"})
    await _turn_on(hass, entity_id, **{ATTR_TONE: "sound"})
    await _turn_off(hass, entity_id)

    assert started == [DeviceAlarm.SOUND, DeviceAlarm.SOUND_AND_LIGHT, DeviceAlarm.SOUND]
    assert stopped == [DeviceAlarm.SOUND_AND_LIGHT, DeviceAlarm.SOUND]

    await _unload(hass, entry)


async def test_a_start_that_completes_after_removal_is_harmless(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A start confirmed after the entity was removed (a reload during the start) writes
    nothing and leaves nothing running (the harness fails a lingering timer)."""
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_start(self: Station, *args: Any, **kwargs: Any) -> CommandOutcome:
        entered.set()
        await release.wait()
        return CommandOutcome.APPLIED

    monkeypatch.setattr(Station, "async_trigger_device_alarm", slow_start)
    call = hass.async_create_task(
        hass.services.async_call(
            SIREN_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id}, blocking=True
        )
    )
    await entered.wait()
    # The start is still waiting: unload without waiting for it.
    assert await hass.config_entries.async_unload(entry.entry_id)
    release.set()
    await call
    await hass.async_block_till_done()

    assert state_of(hass, entity_id) != STATE_ON


async def test_a_stop_the_device_does_not_confirm_is_no_error(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A siren that already went silent leaves a stop unconfirmed: no error; the state
    stays the device's."""
    fake_station.siren_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)
    await _turn_on(hass, entity_id)
    assert state_of(hass, entity_id) == STATE_ON

    async def not_confirmed(self: Station, *args: Any, **kwargs: Any) -> CommandOutcome:
        raise CommandNotAppliedError(_SET_DEVS_TONE_FILE)

    monkeypatch.setattr(Station, "async_stop_device_alarm", not_confirmed)
    await _turn_off(hass, entity_id)
    assert state_of(hass, entity_id) == STATE_ON
    _siren_frame(fake_station, 0, 0)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)

    await _unload(hass, entry)


async def test_a_stop_the_device_refuses_raises_and_keeps_on(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Any other stop failure is the device's answer: raised, the siren still on."""
    fake_station.siren_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)
    await _turn_on(hass, entity_id)

    fake_station.siren_frames = False
    fake_station.reply_to_settings = True
    fake_station.reply_codes[_SET_DEVS_TONE_FILE] = 6
    with pytest.raises(HomeAssistantError) as raised:
        await _turn_off(hass, entity_id)

    assert raised.value.translation_key == "siren_rejected"
    assert state_of(hass, entity_id) == STATE_ON

    await _unload(hass, entry)


async def test_a_start_the_device_refuses_raises_and_stays_off(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A refused start is raised as a translated error; nothing shows on."""
    fake_station.reply_to_settings = True
    fake_station.reply_codes[_SET_DEVS_TONE_FILE] = 6
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)
    states = record_states(hass, entity_id)

    with pytest.raises(HomeAssistantError) as raised:
        await _turn_on(hass, entity_id)

    assert _alarm_payloads(fake_station, _SET_DEVS_TONE_FILE), "the start never reached the station"
    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "siren_rejected"
    assert raised.value.translation_placeholders == {"target": "Front Siren"}
    assert state_of(hass, entity_id) == STATE_UNKNOWN
    assert STATE_ON not in states

    await _unload(hass, entry)


async def test_an_unconfirmed_start_raises_and_stays_off(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A start acknowledged but never confirmed is not shown as on."""
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _camera_siren(hass)
    sent: list[DeviceAlarm | int | None] = []

    async def not_confirmed(
        self: Station, device_sn: str, alarm: DeviceAlarm | int | None = None, **kwargs: Any
    ) -> CommandOutcome:
        sent.append(alarm)
        raise CommandNotAppliedError(_SET_DEVS_TONE_FILE)

    monkeypatch.setattr(Station, "async_trigger_device_alarm", not_confirmed)
    with pytest.raises(HomeAssistantError) as raised:
        await _turn_on(hass, entity_id, **{ATTR_TONE: "sound"})

    assert sent == [DeviceAlarm.SOUND]
    assert raised.value.translation_key == "siren_not_confirmed"
    assert state_of(hass, entity_id) == STATE_UNKNOWN

    await _unload(hass, entry)


async def test_a_sensor_with_a_camera_style_alarm_gets_a_siren_with_its_tones(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A paired T870G: the library offers it sound, light, and both, as a camera; it
    gets a camera siren with those tones, no alarm test."""
    _add_accessory(fake_station, fake_cloud, _CAMERA_ALARM_SENSOR_SN)
    entry = await set_up_warm(hass, seed_warm_cache)

    entity_id = _accessory_siren(hass, _CAMERA_ALARM_SENSOR_SN)
    registered = er.async_get(hass).async_get(entity_id)
    assert registered is not None
    assert registered.translation_key == SIREN_KEY
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Hall Siren"
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == _DEVICE_SIREN_FEATURES
    assert state.attributes[ATTR_AVAILABLE_TONES] == ["sound", "light", "sound_and_light"]
    assert ATTR_ALARM_TEST not in state.attributes

    await _unload(hass, entry)


async def test_the_station_decides_whether_a_devices_alarm_is_an_alarm_test(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The siren's kind follows ``Station.device_alarm_test`` for the device as that
    station reaches it, not the device's model: an accessory whose alarm the station does
    not run as an alarm test gets a camera siren."""
    monkeypatch.setattr(Station, "device_alarm_test", lambda self, serial: False)
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)

    registered = er.async_get(hass).async_get(_accessory_siren(hass))
    assert registered is not None
    assert registered.translation_key == SIREN_KEY

    await _unload(hass, entry)


# ── an accessory's alarm test ─────────────────────────────────────────────────


def _add_accessory(
    station: FakeStation,
    cloud: FakeCloud,
    serial: str = _SIREN_ACCESSORY_SN,
    *,
    channel: int = _ACCESSORY_CHANNEL,
    name: str = "Hall",
) -> None:
    """Pair accessory ``serial`` on ``channel``; call before ``set_up_warm``."""
    cloud.devices.append(
        camera_device(serial, station_sn=station.serial, channel=channel, name=name)
    )


def _accessory_frame(station: FakeStation, event_type: int, seconds: int) -> None:
    """The station's device-siren frame on the accessory's channel."""
    station.send_alarm_frame(
        FrameType.SIREN_NOTIFY,
        event_type,
        seconds,
        channel=_ACCESSORY_CHANNEL,
        cipher=station.state_cipher,
    )


def _accessory_siren(hass: HomeAssistant, serial: str = _SIREN_ACCESSORY_SN) -> str:
    return entity_id_for(hass, SIREN_DOMAIN, serial, SIREN_KEY)


def _alarm_test_shown(hass: HomeAssistant, entity_id: str) -> object:
    state = hass.states.get(entity_id)
    assert state is not None
    return state.attributes.get(ATTR_ALARM_TEST)


def _channels_sent(station: FakeStation, command: int) -> list[int]:
    """The channel each ``command`` the fake station received was sent on."""
    return [obj["mChannel"] for obj in station.received if obj.get("cmd") == command]


@pytest.mark.parametrize("serial", _ALARM_TEST_SERIALS)
async def test_an_accessory_gets_an_alarm_test_siren_without_tones_or_duration(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    serial: str,
) -> None:
    """Named as the alarm test, its row keyed as any siren; unknown until a report."""
    _add_accessory(fake_station, fake_cloud, serial)
    entry = await set_up_warm(hass, seed_warm_cache)

    assert entity_unique_id(serial, SIREN_KEY) in _siren_ids(hass)
    entity_id = _accessory_siren(hass, serial)
    registered = er.async_get(hass).async_get(entity_id)
    assert registered is not None
    assert registered.translation_key == ALARM_TEST_KEY
    assert registered.has_entity_name
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.name == "Hall Alarm test"
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == _ALARM_TEST_FEATURES
    assert ATTR_AVAILABLE_TONES not in state.attributes
    assert state.attributes[ATTR_ALARM_TEST] is False

    await _unload(hass, entry)


async def test_an_alarm_test_shows_on_from_its_start_until_the_station_off_frame(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``turn_on`` returns on the station's receipt with the entity on as a test; the
    station's own end of the test turns it off."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _accessory_siren(hass)
    states = record_states(hass, entity_id)

    await hass.services.async_call(
        SIREN_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    # Shown as the call returns, before anything else runs.
    assert state_of(hass, entity_id) == STATE_ON
    assert _alarm_test_shown(hass, entity_id) is True
    shown = hass.states.get(entity_id)
    assert shown is not None
    assert shown.attributes["alarm_test"] is True  # the name docs/usage.md gives
    assert _channels_sent(fake_station, _ALARM_TEST_START) == [_ACCESSORY_CHANNEL]

    _accessory_frame(fake_station, 0, 0)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)
    assert _alarm_test_shown(hass, entity_id) is False
    assert states == [STATE_ON, STATE_OFF]

    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("serial", "stop"),
    [(_SIREN_ACCESSORY_SN, _MANUAL_STOP), ("T90R0P0000000001", _DEVICE_SIREN_STOP)],
)
async def test_turning_an_alarm_test_off_sends_the_accessory_stop(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    serial: str,
    stop: int,
) -> None:
    """The stop's receipt ends the test: off, and no longer shown as one."""
    _add_accessory(fake_station, fake_cloud, serial)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _accessory_siren(hass, serial)

    await _turn_on(hass, entity_id)
    assert state_of(hass, entity_id) == STATE_ON
    await _turn_off(hass, entity_id)

    assert _channels_sent(fake_station, stop) == [_ACCESSORY_CHANNEL]
    assert state_of(hass, entity_id) == STATE_OFF
    assert _alarm_test_shown(hass, entity_id) is False

    await _unload(hass, entry)


async def test_a_station_run_alarm_on_an_accessory_is_no_test_and_its_stop_leaves_it(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An alarm the station runs sounds the accessory: on, not a test; the accessory's
    stop leaves it on; the station's end turns it off."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _accessory_siren(hass)

    _accessory_frame(fake_station, _SOUND_TYPE, 30)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_ON)
    assert _alarm_test_shown(hass, entity_id) is False

    await _turn_off(hass, entity_id)
    assert _channels_sent(fake_station, _MANUAL_STOP) == [_ACCESSORY_CHANNEL]
    assert state_of(hass, entity_id) == STATE_ON
    assert _alarm_test_shown(hass, entity_id) is False

    _accessory_frame(fake_station, 0, 0)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)

    await _unload(hass, entry)


async def test_a_station_run_alarm_after_a_finished_test_is_no_test(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A test that ended leaves no test flag behind: the station's next alarm on the
    accessory shows on with ``alarm_test`` false."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _accessory_siren(hass)

    await _turn_on(hass, entity_id)
    assert _alarm_test_shown(hass, entity_id) is True
    _accessory_frame(fake_station, 0, 0)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)

    _accessory_frame(fake_station, _SOUND_TYPE, 30)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_ON)
    assert _alarm_test_shown(hass, entity_id) is False

    _accessory_frame(fake_station, 0, 0)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)
    await _unload(hass, entry)


async def test_a_station_run_alarm_during_a_test_takes_it_over(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An alarm the station runs while a test sounds takes the on state over: still on,
    ``alarm_test`` false; the accessory's stop leaves it on, the station's end turns it
    off."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _accessory_siren(hass)

    await _turn_on(hass, entity_id)
    assert _alarm_test_shown(hass, entity_id) is True
    _accessory_frame(fake_station, _SOUND_TYPE, 30)
    await wait_until(lambda: _alarm_test_shown(hass, entity_id) is False)
    assert state_of(hass, entity_id) == STATE_ON

    await _turn_off(hass, entity_id)
    assert state_of(hass, entity_id) == STATE_ON
    assert _alarm_test_shown(hass, entity_id) is False

    _accessory_frame(fake_station, 0, 0)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)
    await _unload(hass, entry)


async def test_unloading_with_a_camera_siren_on_leaves_no_timer(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The library's count-down of a sounding siren ends with the entry (the harness
    fails a lingering timer)."""
    fake_station.siren_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    await _turn_on(hass, _camera_siren(hass))

    await _unload(hass, entry)


# ── repeated alarm tests (the library's managed alarm) ───────────────────────

_REPEAT: Final = {CONF_REPEAT_ALARM_TEST: True, CONF_REPEAT_ALARM_TEST_DURATION: 45}


def _managed_duration(entry: MockConfigEntry) -> float | None:
    """The running managed alarm's duration on the synthetic station, else None."""
    running = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station.managed_alarm
    return None if running is None else running.duration


async def test_without_the_repeat_option_turn_on_runs_one_test(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The option is off by default: no duration, one alarm test, no managed alarm."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _accessory_siren(hass)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == _ALARM_TEST_FEATURES
    assert ATTR_MANAGED_ALARM_ENDS_AT not in state.attributes

    await _turn_on(hass, entity_id)

    assert _managed_duration(entry) is None
    assert _channels_sent(fake_station, _ALARM_TEST_START) == [_ACCESSORY_CHANNEL]
    _accessory_frame(fake_station, 0, 0)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)
    await _unload(hass, entry)


async def test_the_repeat_option_saved_in_the_form_gives_the_siren_a_duration(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Saving the option reloads the entry, which builds the siren with a duration;
    switching it off again removes it."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _accessory_siren(hass)

    for repeat, features in (
        (True, _ALARM_TEST_FEATURES | SirenEntityFeature.DURATION),
        (False, _ALARM_TEST_FEATURES),
    ):
        result = await open_options_form(hass, entry)
        result = await configure_options(hass, result["flow_id"], {CONF_REPEAT_ALARM_TEST: repeat})
        await hass.async_block_till_done()
        assert entry.options[CONF_REPEAT_ALARM_TEST] is repeat
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.attributes[ATTR_SUPPORTED_FEATURES] == features, repeat

    await _unload(hass, entry)


async def test_a_repeated_alarm_test_stays_on_between_the_tests_until_its_end(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``duration`` starts the managed alarm for that long; the station's end of each
    test leaves the siren on, and the managed alarm's own end turns it off."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache, options=_REPEAT)
    entity_id = _accessory_siren(hass)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == (
        _ALARM_TEST_FEATURES | SirenEntityFeature.DURATION
    )

    await _turn_on(hass, entity_id, **{ATTR_DURATION: 2})
    assert _managed_duration(entry) == 2
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    running = station.managed_alarm
    assert running is not None
    shown = hass.states.get(entity_id)
    assert shown is not None
    assert shown.state == STATE_ON
    assert shown.attributes[ATTR_MANAGED_ALARM_ENDS_AT] == running.ends_at
    assert shown.attributes[ATTR_ALARM_TEST] is True

    # The station ends the single test; the repeat runs on.
    _accessory_frame(fake_station, 0, 0)
    await wait_until(lambda: station.device_alarm_on(_SIREN_ACCESSORY_SN) is False)
    await hass.async_block_till_done()
    assert state_of(hass, entity_id) == STATE_ON
    assert _alarm_test_shown(hass, entity_id) is True

    await wait_until(lambda: station.managed_alarm is None)
    await hass.async_block_till_done()
    assert state_of(hass, entity_id) == STATE_OFF
    shown = hass.states.get(entity_id)
    assert shown is not None
    assert shown.attributes[ATTR_MANAGED_ALARM_ENDS_AT] is None
    assert _channels_sent(fake_station, _MANUAL_STOP) == [_ACCESSORY_CHANNEL]

    await _unload(hass, entry)


async def test_a_repeated_alarm_test_without_a_duration_runs_the_option_length_until_off(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """No ``duration``: the option's length; ``turn_off`` ends it with one stop."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache, options=_REPEAT)
    entity_id = _accessory_siren(hass)

    await _turn_on(hass, entity_id)
    assert _managed_duration(entry) == 45
    assert state_of(hass, entity_id) == STATE_ON

    await _turn_off(hass, entity_id)
    assert _managed_duration(entry) is None
    assert _channels_sent(fake_station, _MANUAL_STOP) == [_ACCESSORY_CHANNEL]
    assert state_of(hass, entity_id) == STATE_OFF

    await _unload(hass, entry)


@pytest.mark.parametrize("asked", [1, 90, 180])
async def test_a_repeated_alarm_test_sends_a_duration_in_the_library_range(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    asked: int,
) -> None:
    """A duration of 1-180 s goes to the library as given."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache, options=_REPEAT)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    calls: list[tuple[str, float]] = []

    async def start(device_sn: str, duration: float) -> None:
        calls.append((device_sn, duration))

    monkeypatch.setattr(station, "async_start_managed_alarm", start)
    await _turn_on(hass, _accessory_siren(hass), **{ATTR_DURATION: asked})

    assert calls == [(_SIREN_ACCESSORY_SN, asked)]
    await _unload(hass, entry)


@pytest.mark.parametrize("asked", [0, 181, 1000])
async def test_a_repeated_alarm_test_duration_outside_the_range_is_refused(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    asked: int,
) -> None:
    """As the HomeBase siren refuses an over-long duration: a translated validation
    error naming the siren and the longest length; nothing reaches the library."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache, options=_REPEAT)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    calls: list[float] = []

    async def start(device_sn: str, duration: float) -> None:
        calls.append(duration)

    monkeypatch.setattr(station, "async_start_managed_alarm", start)
    entity_id = _accessory_siren(hass)
    with pytest.raises(ServiceValidationError) as raised:
        await _turn_on(hass, entity_id, **{ATTR_DURATION: asked})

    assert raised.value.translation_key == "siren_repeat_duration_invalid"
    assert raised.value.translation_placeholders == {"target": "Hall Alarm test", "max": "180"}
    assert calls == []
    assert state_of(hass, entity_id) != STATE_ON
    await _unload(hass, entry)


async def test_turning_a_running_repeated_alarm_test_on_again_changes_nothing(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The library refuses a second start for the same device; the siren takes that as
    already on: no error, still on, the same end."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache, options=_REPEAT)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    entity_id = _accessory_siren(hass)

    await _turn_on(hass, entity_id)
    running = station.managed_alarm
    assert running is not None
    await _turn_on(hass, entity_id, **{ATTR_DURATION: 90})

    assert station.managed_alarm is running
    assert state_of(hass, entity_id) == STATE_ON
    shown = hass.states.get(entity_id)
    assert shown is not None
    assert shown.attributes[ATTR_MANAGED_ALARM_ENDS_AT] == running.ends_at

    await _turn_off(hass, entity_id)
    await _unload(hass, entry)


async def test_a_station_alarm_during_a_repeated_alarm_test_is_no_test(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An alarm the station starts during a repeat takes the accessory over: on with
    ``alarm_test`` false while the repeat runs, and after it ends until the alarm's
    end."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache, options=_REPEAT)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    entity_id = _accessory_siren(hass)

    await _turn_on(hass, entity_id)
    assert _alarm_test_shown(hass, entity_id) is True
    _accessory_frame(fake_station, _SOUND_TYPE, 30)
    await wait_until(lambda: _alarm_test_shown(hass, entity_id) is False)
    assert station.managed_alarm is not None
    assert state_of(hass, entity_id) == STATE_ON

    await _turn_off(hass, entity_id)
    assert station.managed_alarm is None
    assert state_of(hass, entity_id) == STATE_ON
    assert _alarm_test_shown(hass, entity_id) is False

    _accessory_frame(fake_station, 0, 0)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)
    await _unload(hass, entry)


async def test_a_repeated_alarm_test_leaves_another_accessory_on_the_station_off(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The station's managed alarm shows only on the siren of its own device."""
    other_sn = "T8970P0000000002"
    _add_accessory(fake_station, fake_cloud)
    _add_accessory(fake_station, fake_cloud, other_sn, channel=_ACCESSORY_CHANNEL + 1, name="Porch")
    entry = await set_up_warm(hass, seed_warm_cache, options=_REPEAT)
    entity_id = _accessory_siren(hass)
    other_id = _accessory_siren(hass, other_sn)

    await _turn_on(hass, entity_id)
    assert state_of(hass, entity_id) == STATE_ON
    # Any write of the other siren (a coordinator update) reads the station's run.
    other_entity = hass.data[SIREN_COMPONENT].get_entity(other_id)
    assert other_entity is not None
    other_entity.async_write_ha_state()

    other = hass.states.get(other_id)
    assert other is not None
    assert other.state != STATE_ON
    assert other.attributes[ATTR_ALARM_TEST] is False
    assert other.attributes[ATTR_MANAGED_ALARM_ENDS_AT] is None

    await _turn_off(hass, entity_id)
    await _unload(hass, entry)


async def test_a_reload_ends_a_running_repeated_alarm_test_without_a_stop(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The station's close ends the repeat and sends no stop; the reloaded siren does
    not show on."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache, options=_REPEAT)
    entity_id = _accessory_siren(hass)
    await _turn_on(hass, entity_id)
    assert state_of(hass, entity_id) == STATE_ON

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.runtime_data.coordinators[SYNTHETIC.station_sn].station.managed_alarm is None
    assert state_of(hass, entity_id) != STATE_ON
    assert _channels_sent(fake_station, _MANUAL_STOP) == []
    await _unload(hass, entry)


async def test_a_repeated_alarm_test_refused_while_another_runs_raises_a_translated_error(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``ManagedAlarmActiveError``: ``siren_repeat_active`` naming the siren. A managed
    alarm that ended before its first test (``ManagedAlarmEndedError``, turned off
    meanwhile) is no failure: the siren shows off."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache, options=_REPEAT)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    entity_id = _accessory_siren(hass)

    async def active(device_sn: str, duration: float) -> None:
        raise ManagedAlarmActiveError("running", device_sn="T8970P0000000002")

    monkeypatch.setattr(station, "async_start_managed_alarm", active)
    with pytest.raises(HomeAssistantError) as raised:
        await _turn_on(hass, entity_id)
    assert raised.value.translation_key == "siren_repeat_active"
    assert raised.value.translation_placeholders == {"target": "Hall Alarm test"}

    async def ended(device_sn: str, duration: float) -> None:
        raise ManagedAlarmEndedError("ended", reason="stopped", device_sn=device_sn)

    monkeypatch.setattr(station, "async_start_managed_alarm", ended)
    await _turn_on(hass, entity_id)
    assert state_of(hass, entity_id) != STATE_ON

    await _unload(hass, entry)


async def test_a_failed_repeated_alarm_test_logs_one_warning_with_a_redacted_serial(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Reason FAILED: one WARNING with the error and the redacted serial; other ends
    log nothing."""
    _add_accessory(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache, options=_REPEAT)
    router = entry.runtime_data.router

    def end(reason: ManagedAlarmEnd) -> None:
        router.handle(
            ManagedAlarmChanged(
                station_sn=SYNTHETIC.station_sn,
                device_sn=_SIREN_ACCESSORY_SN,
                on=False,
                reason=reason,
                error=CommunicationError("start not answered"),
            )
        )

    caplog.clear()
    end(ManagedAlarmEnd.DURATION)
    end(ManagedAlarmEnd.FAILED)
    await hass.async_block_till_done()

    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1, warnings
    assert redact_serial(_SIREN_ACCESSORY_SN) in warnings[0]
    assert "start not answered" in warnings[0]
    assert _SIREN_ACCESSORY_SN not in caplog.text
    await _unload(hass, entry)


# ── the HomeBase siren ────────────────────────────────────────────────────────


async def test_the_homebase_siren_follows_the_station_alarm(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """On and off follow the station's alarm transitions, whoever started them."""
    fake_station.tone_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _station_siren(hass)

    await _turn_on(hass, entity_id)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_ON)
    await _turn_off(hass, entity_id)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)
    assert [p["time_out"] for p in _alarm_payloads(fake_station, _SET_TONE_FILE)] == [30, 0]

    # An alarm the station raised itself, and the app's stop.
    fake_station.send_alarm_frame(FrameType.ALARM_TONE_NOTIFY, 3, 30, channel=1)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_ON)
    fake_station.send_alarm_frame(FrameType.ALARM_TONE_NOTIFY, 16, 0, channel=255)
    await wait_until(lambda: state_of(hass, entity_id) == STATE_OFF)

    await _unload(hass, entry)


async def test_the_homebase_siren_shows_the_alarm_panel_triggered_while_it_sounds(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The station reports its siren as its alarm: the panel reads triggered and the
    alarm event fires while it sounds, then the armed mode again."""
    fake_station.tone_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _station_siren(hass)
    panel = entity_id_for(hass, ALARM_DOMAIN, SYNTHETIC.station_sn, GUARD_MODE_KEY)
    alarm_event = entity_id_for(hass, EVENT_DOMAIN, SYNTHETIC.station_sn, ALARM_EVENT_KEY)
    armed = state_of(hass, panel)
    assert armed not in (AlarmControlPanelState.TRIGGERED, None)
    fired = record_states(hass, alarm_event)

    await _turn_on(hass, entity_id)
    await wait_until(lambda: state_of(hass, panel) == AlarmControlPanelState.TRIGGERED)
    await _turn_off(hass, entity_id)
    await wait_until(lambda: state_of(hass, panel) == armed)

    assert len(fired) == 2

    await _unload(hass, entry)


async def test_the_homebase_siren_duration_rounds_up_and_refuses_above_the_most(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A duration is sent as the next allowed length; one above the longest sends nothing."""
    fake_station.tone_frames = True
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _station_siren(hass)

    with pytest.raises(ServiceValidationError) as raised:
        await _turn_on(hass, entity_id, **{ATTR_DURATION: 31})
    assert raised.value.translation_key == "siren_duration_invalid"
    assert raised.value.translation_placeholders == {"max": "30"}
    assert _alarm_payloads(fake_station, _SET_TONE_FILE) == []

    await _turn_on(hass, entity_id, **{ATTR_DURATION: 5})
    await _turn_on(hass, entity_id, **{ATTR_DURATION: 30})
    assert [p["time_out"] for p in _alarm_payloads(fake_station, _SET_TONE_FILE)] == [30, 30]

    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("duration", "seconds"),
    [(None, 30), (0, 10), (5, 10), (10, 10), (11, 30), (30, 30), (31, 60), (60, 60)],
)
def test_a_duration_maps_to_the_shortest_allowed_length_at_or_above_it(
    duration: int | None, seconds: int
) -> None:
    assert siren.station_alarm_seconds(duration, (10, 30, 60)) == seconds


def test_a_duration_above_the_longest_allowed_length_is_refused() -> None:
    with pytest.raises(ServiceValidationError) as raised:
        siren.station_alarm_seconds(61, (10, 30, 60))
    assert raised.value.translation_placeholders == {"max": "60"}


async def test_a_homebase_siren_failure_raises_a_translated_error(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _station_siren(hass)

    async def unreachable(self: Station, *args: Any, **kwargs: Any) -> CommandOutcome:
        raise DeviceTimeoutError("command 1201 got no answer")

    monkeypatch.setattr(Station, "async_trigger_alarm", unreachable)
    monkeypatch.setattr(Station, "async_stop_alarm", unreachable)
    for call in (_turn_on, _turn_off):
        with pytest.raises(HomeAssistantError) as raised:
            await call(hass, entity_id)
        assert raised.value.translation_key == "station_unreachable"
    assert state_of(hass, entity_id) == STATE_OFF

    await _unload(hass, entry)


# ── error mapping ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("error", "on_demand", "key"),
    [
        (CommandNotAppliedError(_SET_DEVS_TONE_FILE), False, "siren_not_confirmed"),
        (CommandRejectedError(_SET_DEVS_TONE_FILE, 6, "refused"), False, "siren_rejected"),
        # -104: the station does not accept the account the command was sent under.
        (AccountRejectedError(_SET_DEVS_TONE_FILE, -104), False, "siren_account_rejected"),
        # A -108 receipt: a rejection and an UnsupportedError at once.
        (CommandUnsupportedError(_SET_DEVS_TONE_FILE, -108), False, "siren_rejected"),
        (CameraWakeError(_SET_DEVS_TONE_FILE, -204), False, "on_demand_unreachable"),
        (UnsupportedError("not offered here"), False, "siren_unsupported"),
        (DeviceTimeoutError("no answer"), False, "station_unreachable"),
        (DeviceTimeoutError("no answer"), True, "on_demand_unreachable"),
        (CommunicationError("socket closed"), False, "station_unreachable"),
        (KeyRejectedError("key rejected"), False, "station_key_rejected"),
        (CipherUnusableError("no usable key"), False, "station_key_unusable"),
        (RateLimitedError("throttled", retry_after=60.0), False, "cloud_unavailable"),
        (SessionReplacedError(), False, "session_replaced_see_repairs"),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else str(value),
)
def test_siren_failures_map_to_translated_errors(
    error: EufySecurityError, on_demand: bool, key: str
) -> None:
    """Each library error a siren command can meet names the siren, never library text."""
    translated = errors.siren_failed(error, "Siren", station_name="Base", on_demand=on_demand)

    assert isinstance(translated, HomeAssistantError)
    assert translated.translation_domain == DOMAIN
    assert translated.translation_key == key
    named = {"station": "Base"} if key == "siren_account_rejected" else {}
    assert translated.translation_placeholders == {"target": "Siren", **named}


# ── a standalone camera ───────────────────────────────────────────────────────


def _standalone_entry() -> dict[str, Any]:
    return {
        "device_sn": STANDALONE_SN,
        "device_type": 48,
        "device_name": "Solo",
        "parent_sn": STANDALONE_SN,
        "device_channel": 48,
        "p2p_did": SYNTHETIC.did,
        "local_ip": SYNTHETIC.station_ip,
        "params": [
            {"param_type": 1101, "param_value": "61", "update_time": 1.7e9},
            {"param_type": 1224, "param_value": "1", "update_time": 1.7e9},
        ],
    }


class TestStandaloneCamera:
    """A battery camera that is its own station: its siren is a device siren."""

    @pytest.fixture
    async def fake_station(self) -> Any:
        station = FakeStation(
            serial=STANDALONE_SN,
            cipher_id=98,
            receipt_len=STANDALONE_RECEIPT_LEN,
            guard_mode=1,
            params={
                48: {1224: "1", 1101: "61", 1142: "-27", 1131: "1"},
                255: {1216: "Solo"},
            },
        )
        await station.start()
        yield station
        station.stop()

    @pytest.fixture
    def fake_cloud(self, fake_station: FakeStation) -> FakeCloud:
        return FakeCloud(
            devices=[_standalone_entry()],
            owner_ids={STANDALONE_SN: fake_station.account_id},
            cipher_keys={STANDALONE_SN: fake_station.ecc_private_key_hex},
        )

    async def test_its_own_serial_gets_a_device_siren_and_no_station_siren(
        self,
        hass: HomeAssistant,
        monkeypatch: pytest.MonkeyPatch,
        fake_station: FakeStation,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        """Its alarms as the app offers a camera without a HomeBase; no station siren,
        even where its model would sound one."""
        real = Station.config_support

        def config_support(self: Station, feature: StationFeature) -> Evidence:
            if feature is StationFeature.SOUND_ALARM:
                return Evidence(Support.DECLARED, "graded declared by the test")
            return real(self, feature)

        monkeypatch.setattr(Station, "config_support", config_support)
        fake_station.tone_frames = True
        entry = await set_up_warm(hass, seed_warm_cache)

        assert _siren_ids(hass) == {entity_unique_id(STANDALONE_SN, SIREN_KEY)}
        entity_id = entity_id_for(hass, SIREN_DOMAIN, STANDALONE_SN, SIREN_KEY)
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.attributes[ATTR_SUPPORTED_FEATURES] == _DEVICE_SIREN_FEATURES
        assert state.attributes[ATTR_AVAILABLE_TONES] == ["sound", "light", "sound_and_light"]

        await _turn_on(hass, entity_id, **{ATTR_TONE: "light"})
        assert state_of(hass, entity_id) == STATE_ON
        assert [
            (p["type"], p["time_out"]) for p in _alarm_payloads(fake_station, _SET_TONE_FILE)
        ] == [(_LIGHT_TYPE, 30)]

        await _unload(hass, entry)

    async def test_a_start_it_does_not_answer_says_the_camera_may_be_asleep(
        self,
        hass: HomeAssistant,
        monkeypatch: pytest.MonkeyPatch,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        """A camera reached on demand that does not answer: the asleep message."""

        async def no_answer(self: Station, *args: Any, **kwargs: Any) -> CommandOutcome:
            raise DeviceTimeoutError("no answer")

        monkeypatch.setattr(Station, "async_trigger_device_alarm", no_answer)
        entry = await set_up_warm(hass, seed_warm_cache)
        entity_id = entity_id_for(hass, SIREN_DOMAIN, STANDALONE_SN, SIREN_KEY)

        with pytest.raises(HomeAssistantError) as raised:
            await _turn_on(hass, entity_id)

        assert raised.value.translation_key == "on_demand_unreachable"
        assert raised.value.translation_placeholders == {"target": "Solo Siren"}
        assert state_of(hass, entity_id) != STATE_ON

        await _unload(hass, entry)
