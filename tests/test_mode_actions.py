"""The ``set_mode_actions`` action: targets, modes, flag checks and the error mapping,
against the library's fake station (a HomeBase 3 with the synthetic camera on channel 0)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest
import yaml
from conftest import SENSOR_SN, add_motion_sensor, seed_setting, set_up_warm, setting_param
from eufy_home_security import (
    AccountRejectedError,
    CameraWakeError,
    CommandNotAppliedError,
    CommandRejectedError,
    CommandUnsupportedError,
    CurrentValueUnknownError,
    DeviceTimeoutError,
    EufySecurity,
    GuardMode,
    KeyRejectedError,
    Station,
    StationFeature,
    StationUnreachableError,
    UnsupportedConnInitError,
    UnsupportedError,
    redact_serial,
)
from eufy_home_security.devices import (
    MODE_ACTION_FLAGS,
    MODE_ACTION_LABELS,
    Support,
    config_support,
)
from eufy_home_security.p2p import FrameType
from eufy_home_security.p2p import session as session_module
from eufy_home_security.testing import (
    SYNTHETIC,
    FakeCloud,
    FakeQuickResponses,
    FakeStation,
    camera_device,
)
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.const import ATTR_AREA_ID, ATTR_DEVICE_ID, ATTR_ENTITY_ID
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.eufy_home_security import homebase, mode_actions
from custom_components.eufy_home_security.const import ATTR_MODE, DOMAIN, SERVICE_SET_MODE_ACTIONS
from custom_components.eufy_home_security.settings_layout import resolve_device

_COMPONENT: Final = Path(__file__).parents[1] / "custom_components" / DOMAIN
_CAMERA_ACTION_AWAY: Final = "camera_action_away"
# record + notification, as the eufy app seeds a mode.
_RECORD_NOTIFY: Final = 9
# A T8400 Indoor Cam on its own, as its own station.
STANDALONE_SN: Final = "T8400P0000000001"
_STANDALONE_TYPE: Final = 30
# The parameters of a device's Home and Away actions.
_HOME_PARAM: Final = 1225
_AWAY_PARAM: Final = 1239
# The parameter of the guard mode in force.
_MODE_PARAM: Final = 1224
# A T8214 doorbell on its own.
STANDALONE_DOORBELL_SN: Final = "T8214P0000000001"
# The device id of a target on a second station (``_other_station``).
_OTHER_ID: Final = "other-station-device"
# A second HomeBase 2, and a T8174 on its own, as stand-in second stations.
_OTHER_HOMEBASE_SN: Final = "T8010P0000000009"
_OTHER_STANDALONE_SN: Final = "T8174P0000000009"


def _device_id(hass: HomeAssistant, serial: str) -> str:
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
    assert device is not None
    return device.id


def _name(hass: HomeAssistant, serial: str) -> str:
    device = dr.async_get(hass).async_get(_device_id(hass, serial))
    assert device is not None and device.name is not None
    return device.name


async def _call(hass: HomeAssistant, target: dict[str, Any], **fields: Any) -> None:
    await hass.services.async_call(
        DOMAIN, SERVICE_SET_MODE_ACTIONS, {**target, **fields}, target=None, blocking=True
    )


def _record_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any, dict[str, Any]]]:
    """Record each ``Station.async_set_mode_actions`` (station serial, mode, changes) and
    let it run."""
    calls: list[tuple[str, Any, dict[str, Any]]] = []
    real = Station.async_set_mode_actions

    async def recording(self: Station, mode: Any, changes: Any, **kwargs: Any) -> Any:
        calls.append((self.serial, mode, {sn: dict(f) for sn, f in changes.items()}))
        return await real(self, mode, changes, **kwargs)

    monkeypatch.setattr(Station, "async_set_mode_actions", recording)
    return calls


def _raise(monkeypatch: pytest.MonkeyPatch, err: BaseException) -> None:
    async def failing(self: Station, mode: Any, changes: Any, **kwargs: Any) -> Any:
        raise err

    monkeypatch.setattr(Station, "async_set_mode_actions", failing)


def _no_serial(text: str, *serials: str) -> None:
    for serial in (SYNTHETIC.station_sn, SYNTHETIC.camera_sn, *serials):
        assert serial not in text
        assert redact_serial(serial) not in text


@pytest.fixture
def away_table(fake_station: FakeStation) -> None:
    """The camera's Away table: record + notification, no delays."""
    seed_setting(fake_station, _CAMERA_ACTION_AWAY, _RECORD_NOTIFY)
    seed_setting(fake_station, "alarm_delay_away", 0)
    seed_setting(fake_station, "leaving_delay_away", 0)


# ── the write ────────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("away_table")
async def test_a_paired_cameras_flags_reach_the_library_and_one_table_is_written(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """By device id: the station's ``async_set_mode_actions`` gets the mode and the
    camera's serial with exactly the flags given; one Away table, notification off and
    the siren on, record kept."""
    calls = _record_calls(monkeypatch)
    await set_up_warm(hass, seed_warm_cache)

    await _call(
        hass,
        {ATTR_DEVICE_ID: _device_id(hass, SYNTHETIC.camera_sn)},
        mode="away",
        notification=False,
        camera_siren=True,
    )

    assert calls == [
        (
            SYNTHETIC.station_sn,
            GuardMode.AWAY,
            {SYNTHETIC.camera_sn: {"notification": False, "camera_siren": True}},
        )
    ]
    assert len(fake_station.mode_tables_received) == 1
    # record (1) kept, notification (8) cleared, camera siren (2) set
    assert fake_station.params[0][setting_param(_CAMERA_ACTION_AWAY)] == "3"


@pytest.mark.usefixtures("away_table")
async def test_only_an_admin_or_an_automation_sets_a_modes_actions(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_admin_user: MockUser,
) -> None:
    """As for the same write from the HomeBase card. A script runs as the user who starts
    it; an automation runs as nobody, also when a user's change triggered it."""
    calls = _record_calls(monkeypatch)
    await set_up_warm(hass, seed_warm_cache)
    group = await hass.auth.async_get_group(GROUP_ID_USER)
    assert group is not None
    user = Context(user_id=MockUser(groups=[group]).add_to_hass(hass).id)
    data = {
        ATTR_DEVICE_ID: _device_id(hass, SYNTHETIC.camera_sn),
        ATTR_MODE: "away",
        "notification": False,
    }
    action = {"action": f"{DOMAIN}.{SERVICE_SET_MODE_ACTIONS}", "data": data}
    assert await async_setup_component(hass, "script", {"script": {"mute": {"sequence": [action]}}})
    trigger = {"trigger": "event", "event_type": "mute"}
    assert await async_setup_component(
        hass, "automation", {"automation": {"triggers": [trigger], "actions": [action]}}
    )

    for domain, service, fields in (
        (DOMAIN, SERVICE_SET_MODE_ACTIONS, data),
        ("script", "mute", {}),
    ):
        with pytest.raises(Unauthorized):
            await hass.services.async_call(domain, service, fields, blocking=True, context=user)
    assert calls == []

    hass.bus.async_fire("mute", context=user)
    await hass.async_block_till_done()
    assert len(calls) == 1
    await hass.services.async_call(
        "script", "mute", {}, blocking=True, context=Context(user_id=hass_admin_user.id)
    )
    assert len(calls) == 2


@pytest.mark.usefixtures("away_table")
async def test_an_entity_and_a_device_of_one_station_are_one_write(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The camera named by one of its entities and the sensor by its device: one call for
    the station naming both; the device named twice is written once."""
    add_motion_sensor(fake_station, fake_cloud)
    fake_station.params[1].update({1239: "8", 1167: "0", 1172: "0"})
    calls = _record_calls(monkeypatch)
    await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, SYNTHETIC.camera_sn)
    entity = er.async_entries_for_device(er.async_get(hass), camera_id)[0]

    await _call(
        hass,
        {
            ATTR_ENTITY_ID: [entity.entity_id],
            ATTR_DEVICE_ID: [_device_id(hass, SENSOR_SN), camera_id],
        },
        mode="away",
        notification=False,
    )

    assert len(calls) == 1
    _, mode, changes = calls[0]
    assert mode is GuardMode.AWAY
    assert changes == {
        SENSOR_SN: {"notification": False},
        SYNTHETIC.camera_sn: {"notification": False},
    }
    assert len(fake_station.mode_tables_received) == 1
    assert fake_station.params[1][1239] == "0"
    assert fake_station.params[0][setting_param(_CAMERA_ACTION_AWAY)] == "1"


async def test_a_mode_is_taken_by_its_station_name_and_an_id_wins_over_a_name(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``Night`` (Custom 2's title, any case) is Custom 2; ``away`` is Away even though
    Custom 1 is titled Away; ``custom_1`` is Custom 1."""
    fake_station.set_mode_list({GuardMode.CUSTOM_1: "Away", GuardMode.CUSTOM_2: "Night"})
    calls: list[Any] = []

    async def record(self: Station, mode: Any, changes: Any, **kwargs: Any) -> None:
        calls.append(mode)

    monkeypatch.setattr(Station, "async_set_mode_actions", record)
    await set_up_warm(hass, seed_warm_cache)
    target = {ATTR_DEVICE_ID: _device_id(hass, SYNTHETIC.camera_sn)}

    for text in ("night", "away", "custom_1", " Custom_2 "):
        await _call(hass, target, mode=text, record=True)

    assert calls == [GuardMode.CUSTOM_2, GuardMode.AWAY, GuardMode.CUSTOM_1, GuardMode.CUSTOM_2]


async def test_a_doorbells_actions_follow_its_cloud_type(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A T8210 behind the HomeBase records (its cloud type's actions); a doorbell of no
    known type would not, so the type is read from the device list."""
    doorbell_sn = "T8210P0000000001"
    fake_cloud.devices.append(
        camera_device(doorbell_sn, station_sn=fake_station.serial, channel=1, name="Porch")
    )
    # Answers the quick response list read that setup makes for this doorbell.
    fake_station.quick_responses[1] = FakeQuickResponses(channel=1, voice_list=[])
    calls: list[Any] = []

    async def record(self: Station, mode: Any, changes: Any, **kwargs: Any) -> None:
        calls.append(dict(changes))

    monkeypatch.setattr(Station, "async_set_mode_actions", record)
    await set_up_warm(hass, seed_warm_cache)

    await _call(hass, {ATTR_DEVICE_ID: _device_id(hass, doorbell_sn)}, mode="away", record=False)

    assert calls == [{doorbell_sn: {"record": False}}]


# ── refusals before sending ──────────────────────────────────────────────────


async def test_an_unknown_mode_is_refused_naming_the_station(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    await set_up_warm(hass, seed_warm_cache)

    with pytest.raises(ServiceValidationError) as err:
        await _call(
            hass, {ATTR_DEVICE_ID: _device_id(hass, SYNTHETIC.camera_sn)}, mode="later", record=True
        )

    assert err.value.translation_key == "mode_actions_mode_unknown"
    assert err.value.translation_placeholders == {
        "mode": "later",
        "station": _name(hass, SYNTHETIC.station_sn),
    }
    assert fake_station.mode_tables_received == []


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("off", "Off"),
        ("disarmed", "Disarmed"),
        ("schedule", "Schedule"),
        ("geofence", "Geofencing"),
        ("code_99", "Mode 99"),
    ],
)
async def test_a_mode_without_per_device_actions_is_refused_by_its_name(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    text: str,
    name: str,
) -> None:
    """Refused before the library is called, by the mode's name, never the library's
    enum text."""
    calls = _record_calls(monkeypatch)
    await set_up_warm(hass, seed_warm_cache)

    with pytest.raises(ServiceValidationError) as err:
        await _call(
            hass,
            {ATTR_DEVICE_ID: _device_id(hass, SYNTHETIC.camera_sn)},
            mode=text,
            notification=True,
        )

    assert err.value.translation_key == "mode_actions_mode_no_actions"
    assert err.value.translation_placeholders == {"mode": name}
    assert calls == []


async def test_a_flag_the_device_does_not_have_is_refused_and_nothing_is_sent(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A sensor records nothing, and an Indoor Cam (T8400) has no light alarm: refused
    with the device's own flags; a valid target in the same call is not written."""
    add_motion_sensor(fake_station, fake_cloud)
    indoor_sn = "T8400P0000000002"
    fake_cloud.devices.append(
        camera_device(indoor_sn, station_sn=fake_station.serial, channel=2, name="Indoor")
    )
    calls = _record_calls(monkeypatch)
    await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, SYNTHETIC.camera_sn)

    with pytest.raises(ServiceValidationError) as sensor:
        await _call(
            hass,
            {ATTR_DEVICE_ID: [camera_id, _device_id(hass, SENSOR_SN)]},
            mode="away",
            record=True,
        )
    with pytest.raises(ServiceValidationError) as indoor:
        await _call(
            hass, {ATTR_DEVICE_ID: _device_id(hass, indoor_sn)}, mode="home", light_alarm=True
        )

    assert sensor.value.translation_key == "mode_actions_flag_unsupported"
    assert sensor.value.translation_placeholders == {
        "device": "Yard",
        "flags": "record",
        "offered": "station_alarm, notification, motion_sensor_respond, report_monitor_center",
    }
    assert indoor.value.translation_key == "mode_actions_flag_unsupported"
    placeholders = indoor.value.translation_placeholders or {}
    assert placeholders["flags"] == "light_alarm"
    assert "light_alarm" not in placeholders["offered"]
    assert "notification" in placeholders["offered"]
    assert calls == []
    assert fake_station.mode_tables_received == []


async def test_the_homebase_itself_has_no_actions(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    await set_up_warm(hass, seed_warm_cache)

    with pytest.raises(ServiceValidationError) as err:
        await _call(
            hass,
            {ATTR_DEVICE_ID: _device_id(hass, SYNTHETIC.station_sn)},
            mode="away",
            notification=True,
        )

    assert err.value.translation_key == "mode_actions_no_actions"
    assert err.value.translation_placeholders == {"device": _name(hass, SYNTHETIC.station_sn)}
    assert fake_station.mode_tables_received == []


def _camera(hass: HomeAssistant) -> dict[str, Any]:
    return {ATTR_DEVICE_ID: _device_id(hass, SYNTHETIC.camera_sn)}


def _area_and_camera(hass: HomeAssistant) -> dict[str, Any]:
    return {ATTR_AREA_ID: "garden", **_camera(hass)}


def _foreign_entity(hass: HomeAssistant) -> dict[str, Any]:
    """An entity of another integration on the camera's device."""
    entity = er.async_get(hass).async_get_or_create(
        "sensor", "template", "on_the_camera", device_id=_device_id(hass, SYNTHETIC.camera_sn)
    )
    return {ATTR_ENTITY_ID: entity.entity_id}


@pytest.mark.parametrize(
    ("target", "fields", "key"),
    [
        (lambda _: {}, {"record": True}, "mode_actions_no_target"),
        (lambda _: {ATTR_ENTITY_ID: "all"}, {"record": True}, "mode_actions_no_target"),
        (lambda _: {ATTR_ENTITY_ID: "none"}, {"record": True}, "mode_actions_no_target"),
        (lambda _: {ATTR_DEVICE_ID: "none"}, {"record": True}, "mode_actions_no_target"),
        (_area_and_camera, {"record": True}, "mode_actions_no_target"),
        (lambda _: {ATTR_ENTITY_ID: "sun.sun"}, {"record": True}, "mode_actions_device_unknown"),
        (_foreign_entity, {"record": True}, "mode_actions_device_unknown"),
        (lambda _: {ATTR_DEVICE_ID: "nothing"}, {"record": True}, "mode_actions_device_unknown"),
        (_camera, {}, "mode_actions_no_flags"),
    ],
)
async def test_a_call_without_a_device_target_or_a_flag_is_refused(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    target: Callable[[HomeAssistant], dict[str, Any]],
    fields: dict[str, Any],
    key: str,
) -> None:
    """Only devices and this integration's entities are targets, with at least one
    flag; an area next to a valid device still refuses the call."""
    calls = _record_calls(monkeypatch)
    await set_up_warm(hass, seed_warm_cache)

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, target(hass), mode="away", **fields)

    assert err.value.translation_key == key
    assert calls == []


# ── library errors ───────────────────────────────────────────────────────────

_TABLE: Final = 1255


@pytest.mark.parametrize(
    ("err", "key", "validation"),
    [
        (UnsupportedError("mode_tables is not supported here"), "mode_actions_unsupported", True),
        (ValueError("notification cannot be on"), "mode_actions_invalid", True),
        (CommandNotAppliedError(_TABLE, "wrote on"), "mode_actions_not_applied", False),
        (CurrentValueUnknownError(_TABLE, "no mask"), "mode_actions_value_unknown", False),
        (CommandRejectedError(_TABLE, -1), "mode_actions_rejected", False),
        (CommandUnsupportedError(_TABLE, -108), "mode_actions_rejected", False),
        (AccountRejectedError(_TABLE, -104), "account_rejected", False),
        (CameraWakeError(_TABLE, -204), "on_demand_unreachable", False),
        (DeviceTimeoutError("x"), "mode_actions_unconfirmed", False),
        (StationUnreachableError("x"), "station_unreachable", False),
        (KeyRejectedError("x"), "station_key_rejected", False),
        (
            UnsupportedConnInitError("3 bytes", length=3, version=1, encryption=0),
            "connection_unsupported",
            False,
        ),
    ],
)
async def test_each_library_error_is_its_translated_error(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    err: Exception,
    key: str,
    validation: bool,
) -> None:
    await set_up_warm(hass, seed_warm_cache)
    _raise(monkeypatch, err)

    with pytest.raises(HomeAssistantError) as raised:
        await _call(
            hass,
            {ATTR_DEVICE_ID: _device_id(hass, SYNTHETIC.camera_sn)},
            mode="away",
            notification=True,
        )

    assert raised.value.translation_key == key
    assert isinstance(raised.value, ServiceValidationError) is validation
    _no_serial(json.dumps(raised.value.translation_placeholders))


async def test_a_refusal_names_the_mode_and_a_device_named_twice_once(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The camera named by its device and one of its entities is one target: the
    refusal names the station's mode and the camera once."""
    fake_station.set_mode_list({GuardMode.CUSTOM_1: "Night"})
    await set_up_warm(hass, seed_warm_cache)
    _raise(monkeypatch, CommandRejectedError(_TABLE, -1))
    camera_id = _device_id(hass, SYNTHETIC.camera_sn)
    entity = er.async_entries_for_device(er.async_get(hass), camera_id)[0]

    with pytest.raises(HomeAssistantError) as err:
        await _call(
            hass,
            {ATTR_DEVICE_ID: camera_id, ATTR_ENTITY_ID: entity.entity_id},
            mode="custom_1",
            record=True,
        )

    assert err.value.translation_placeholders == {
        "station": _name(hass, SYNTHETIC.station_sn),
        "target": f"the Night actions of {_name(hass, SYNTHETIC.camera_sn)}",
        "code": "-1",
    }


@pytest.mark.usefixtures("away_table")
async def test_a_read_back_that_does_not_show_the_write_names_the_device_by_its_ha_name(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The library's message names the camera (``device_sns``): shown by its HA name,
    with the flag, and no serial."""
    await set_up_warm(hass, seed_warm_cache)
    fake_station.apply_settings = False

    with pytest.raises(HomeAssistantError) as err:
        await _call(
            hass,
            {ATTR_DEVICE_ID: _device_id(hass, SYNTHETIC.camera_sn)},
            mode="away",
            camera_siren=True,
        )

    assert err.value.translation_key == "mode_actions_not_applied"
    placeholders = err.value.translation_placeholders or {}
    assert placeholders["station"] == _name(hass, SYNTHETIC.station_sn)
    assert _name(hass, SYNTHETIC.camera_sn) in placeholders["reason"]
    assert "camera_siren" in placeholders["reason"]
    _no_serial(json.dumps(placeholders))


@pytest.mark.usefixtures("away_table")
@pytest.mark.parametrize("missing", [SENSOR_SN, SYNTHETIC.camera_sn])
async def test_an_unknown_current_action_names_the_device_it_is_unknown_of(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    missing: str,
) -> None:
    """The camera's write needs the whole table: a sensor missing from the station's read is
    named, not the camera; the camera itself when its own actions are not reported."""
    add_motion_sensor(fake_station, fake_cloud)
    fake_station.params[1].update({_AWAY_PARAM: "8", 1167: "0", 1172: "0"})
    await set_up_warm(hass, seed_warm_cache)
    if missing == SENSOR_SN:
        del fake_station.params[1]
    else:
        del fake_station.params[0][_AWAY_PARAM]

    with pytest.raises(HomeAssistantError) as err:
        await _call(
            hass,
            {ATTR_DEVICE_ID: _device_id(hass, SYNTHETIC.camera_sn)},
            mode="away",
            camera_siren=True,
        )

    assert err.value.translation_key == "mode_actions_value_unknown"
    assert err.value.translation_placeholders == {
        "station": _name(hass, SYNTHETIC.station_sn),
        "devices": _name(hass, missing),
    }
    assert fake_station.mode_tables_received == []


async def test_flags_that_clash_are_refused_by_the_library_before_sending(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Turning a motion sensor's reaction off clears its notification: asking for both is
    the library's ``ValueError``, nothing sent."""
    add_motion_sensor(fake_station, fake_cloud)
    fake_station.params[1].update({1239: "8", 1167: "0", 1172: "0"})
    await set_up_warm(hass, seed_warm_cache)

    with pytest.raises(ServiceValidationError) as err:
        await _call(
            hass,
            {ATTR_DEVICE_ID: _device_id(hass, SENSOR_SN)},
            mode="away",
            motion_sensor_respond=False,
            notification=True,
        )

    assert err.value.translation_key == "mode_actions_invalid"
    assert fake_station.mode_tables_received == []
    _no_serial(json.dumps(err.value.translation_placeholders), SENSOR_SN)


# ── a camera without a HomeBase ──────────────────────────────────────────────


class TestStandaloneCamera:
    """A T8400 as its own station: the action targets the camera's own serial."""

    @pytest.fixture
    async def fake_station(self) -> AsyncIterator[FakeStation]:
        # Home and Away: record + notification, in the camera's one parameter block.
        own = {_HOME_PARAM: str(_RECORD_NOTIFY), _AWAY_PARAM: str(_RECORD_NOTIFY)}
        station = FakeStation(serial=STANDALONE_SN, guard_mode=1, params={_STANDALONE_TYPE: own})
        await station.start()
        yield station
        station.stop()

    @pytest.fixture(autouse=True)
    def _short_storage(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The fake camera answers no storage query: the setup's read gives up at once."""
        monkeypatch.setattr(session_module, "STORAGE_TIMEOUT", 0.1)
        monkeypatch.setattr(session_module, "SD_INFO_TIMEOUT", 0.1)

    @pytest.fixture
    def fake_cloud(self, fake_station: FakeStation) -> FakeCloud:
        entry = {
            "device_sn": STANDALONE_SN,
            "device_type": _STANDALONE_TYPE,
            "device_name": "Indoor",
            "parent_sn": STANDALONE_SN,
            "device_channel": 0,
            "p2p_did": SYNTHETIC.did,
            "local_ip": SYNTHETIC.station_ip,
        }
        return FakeCloud(
            devices=[entry],
            owner_ids={STANDALONE_SN: fake_station.account_id},
            cipher_keys={STANDALONE_SN: fake_station.ecc_private_key_hex},
        )

    async def test_a_write_sets_the_cameras_own_entry(
        self,
        hass: HomeAssistant,
        fake_station: FakeStation,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        """One table for the camera itself; the action not named keeps its value."""
        await set_up_warm(hass, seed_warm_cache)

        await _call(
            hass, {ATTR_DEVICE_ID: _device_id(hass, STANDALONE_SN)}, mode="away", notification=False
        )

        assert len(fake_station.mode_tables_received) == 1
        assert fake_station.params[_STANDALONE_TYPE][_AWAY_PARAM] == "1"

    async def test_only_record_and_notification_are_offered(
        self,
        hass: HomeAssistant,
        fake_station: FakeStation,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        await set_up_warm(hass, seed_warm_cache)

        with pytest.raises(ServiceValidationError) as err:
            await _call(
                hass,
                {ATTR_DEVICE_ID: _device_id(hass, STANDALONE_SN)},
                mode="away",
                camera_siren=True,
            )

        assert err.value.translation_key == "mode_actions_flag_unsupported"
        placeholders = err.value.translation_placeholders or {}
        assert placeholders["offered"] == "record, notification"
        assert fake_station.mode_tables_received == []

    async def test_a_mode_the_camera_does_not_report_is_refused_unsent(
        self,
        hass: HomeAssistant,
        fake_station: FakeStation,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        del fake_station.params[_STANDALONE_TYPE][_AWAY_PARAM]
        await set_up_warm(hass, seed_warm_cache)

        with pytest.raises(HomeAssistantError) as err:
            await _call(
                hass,
                {ATTR_DEVICE_ID: _device_id(hass, STANDALONE_SN)},
                mode="away",
                notification=False,
            )

        assert err.value.translation_key == "mode_actions_unsupported"
        assert fake_station.mode_tables_received == []
        _no_serial(json.dumps(err.value.translation_placeholders), STANDALONE_SN)

    @pytest.fixture
    def cloud_only(self, fake_station: FakeStation, fake_cloud: FakeCloud) -> None:
        """The camera reports its mode but no per-mode action; eufy's device list has them."""
        fake_station.params[_STANDALONE_TYPE][_MODE_PARAM] = "1"
        fake_station.cloud_only_params = {_HOME_PARAM, _AWAY_PARAM}
        fake_cloud.upload_params(fake_station)

    @pytest.mark.usefixtures("cloud_only")
    async def test_a_camera_whose_actions_only_the_cloud_has_is_shown_and_written(
        self,
        hass: HomeAssistant,
        hass_ws_client: WebSocketGenerator,
        fake_station: FakeStation,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        """The card's payload lists the camera with the cloud's values, and a write from the
        card and one by the action reach the camera; each answers the written value."""
        await set_up_warm(hass, seed_warm_cache)
        client = await hass_ws_client(hass)
        camera_id = _device_id(hass, STANDALONE_SN)

        async def shown() -> dict[str, Any]:
            await client.send_json_auto_id({"type": homebase.WS_HOMEBASE, "device_id": camera_id})
            result: dict[str, Any] = (await client.receive_json())["result"]
            return result

        before = await shown()
        (device,) = before["devices"]
        assert (device["device_id"], device["flags"]) == (camera_id, ["record", "notification"])
        away = before["mode_tables"]["away"]["devices"][camera_id]
        assert away["flags"] == {"record": True, "notification": True}

        await client.send_json_auto_id(
            {
                "type": homebase.WS_MODE_TABLE_SET,
                "device_id": camera_id,
                "mode": "away",
                "actions": {camera_id: {"notification": False}},
                "expect_revision": before["revision"],
            }
        )
        reply = await client.receive_json()
        assert reply["success"], reply
        away = reply["result"]["mode_tables"]["away"]["devices"][camera_id]
        assert away["flags"] == {"record": True, "notification": False}
        assert fake_station.params[_STANDALONE_TYPE][_AWAY_PARAM] == "1"

        await _call(hass, {ATTR_DEVICE_ID: camera_id}, mode="home", record=False)
        assert fake_station.params[_STANDALONE_TYPE][_HOME_PARAM] == "8"
        home = (await shown())["mode_tables"]["home"]["devices"][camera_id]
        assert home["flags"] == {"record": False, "notification": True}

    @pytest.mark.usefixtures("cloud_only")
    async def test_nothing_is_sent_when_the_clouds_actions_cannot_be_fetched(
        self,
        hass: HomeAssistant,
        fake_station: FakeStation,
        fake_cloud: FakeCloud,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        await set_up_warm(hass, seed_warm_cache)
        fake_cloud.call_errors = [FakeCloud.refusal(429)]

        with pytest.raises(HomeAssistantError) as err:
            await _call(
                hass,
                {ATTR_DEVICE_ID: _device_id(hass, STANDALONE_SN)},
                mode="away",
                notification=False,
            )

        assert err.value.translation_key == "cloud_unavailable"
        assert fake_station.mode_tables_received == []

    async def test_the_librarys_refusal_names_the_camera_and_its_reason(
        self,
        hass: HomeAssistant,
        monkeypatch: pytest.MonkeyPatch,
        fake_station: FakeStation,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        """A model whose own mode tables the library grades unknown (the grade of a T8174):
        refused before the library is called, its reason shown, the camera named by its HA
        name."""
        grade = config_support("T8174", StationFeature.MODE_TABLES)
        assert grade.support is Support.UNKNOWN
        monkeypatch.setattr(Station, "config_support", lambda self, feature: grade)
        await set_up_warm(hass, seed_warm_cache)

        with pytest.raises(ServiceValidationError) as err:
            await _call(
                hass,
                {ATTR_DEVICE_ID: _device_id(hass, STANDALONE_SN)},
                mode="home",
                notification=False,
            )

        assert err.value.translation_key == "mode_actions_station_unsupported"
        placeholders = err.value.translation_placeholders or {}
        assert placeholders["station"] == _name(hass, STANDALONE_SN)
        assert placeholders["target"] == f"the Home actions of {_name(hass, STANDALONE_SN)}"
        assert placeholders["reason"] == grade.source
        assert fake_station.mode_tables_received == []
        _no_serial(json.dumps(placeholders), STANDALONE_SN)

    async def test_the_card_gets_the_camera_with_its_two_actions_and_no_delays(
        self,
        hass: HomeAssistant,
        hass_ws_client: WebSocketGenerator,
        fake_station: FakeStation,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        """The HomeBase card's payload lists the camera itself, and a write by its device id
        answers the table read back."""
        await set_up_warm(hass, seed_warm_cache)
        client = await hass_ws_client(hass)
        camera_id = _device_id(hass, STANDALONE_SN)

        await client.send_json_auto_id({"type": homebase.WS_HOMEBASE, "device_id": camera_id})
        before = (await client.receive_json())["result"]

        (device,) = before["devices"]
        assert (device["device_id"], device["flags"]) == (camera_id, ["record", "notification"])
        assert before["support"]["mode_tables"]["available"] is True
        assert before["support"]["mode_delays"]["grade"] == "unknown"
        assert before["mode_tables"]["away"]["devices"] == {
            camera_id: {
                "flags": {"record": True, "notification": True},
                "entry": None,
                "leaving": None,
            }
        }

        await client.send_json_auto_id(
            {
                "type": homebase.WS_MODE_TABLE_SET,
                "device_id": camera_id,
                "mode": "away",
                "actions": {camera_id: {"notification": False}},
                "expect_revision": before["revision"],
            }
        )
        reply = await client.receive_json()

        assert reply["success"], reply
        away = reply["result"]["mode_tables"]["away"]["devices"][camera_id]
        assert away["flags"] == {"record": True, "notification": False}
        assert len(fake_station.mode_tables_received) == 1

    async def test_the_card_gets_no_device_where_the_library_sets_no_actions(
        self,
        hass: HomeAssistant,
        monkeypatch: pytest.MonkeyPatch,
        hass_ws_client: WebSocketGenerator,
        fake_station: FakeStation,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        grade = config_support("T8174", StationFeature.MODE_TABLES)
        monkeypatch.setattr(Station, "config_support", lambda self, feature: grade)
        await set_up_warm(hass, seed_warm_cache)
        client = await hass_ws_client(hass)

        await client.send_json_auto_id(
            {"type": homebase.WS_HOMEBASE, "device_id": _device_id(hass, STANDALONE_SN)}
        )
        payload = (await client.receive_json())["result"]

        assert payload["devices"] == []
        assert payload["support"]["mode_tables"]["grade"] == "unknown"


@pytest.mark.usefixtures("away_table")
@pytest.mark.parametrize("parent", [None, SYNTHETIC.station_sn])
async def test_a_hub_that_names_itself_as_its_parent_keeps_its_paired_devices_actions(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    parent: str | None,
) -> None:
    """The cloud lists some hubs (seen for a T8024) with their own serial as ``parent_sn``:
    the paired camera keeps its actions, and the hub is no device of its own mode tables."""
    station = next(d for d in fake_cloud.devices if d["device_sn"] == SYNTHETIC.station_sn)
    station["parent_sn"] = parent
    camera = next(d for d in fake_cloud.devices if d["device_sn"] == SYNTHETIC.camera_sn)
    # The library files the block of such a hub under channel 0 too, labelled by its type.
    camera["device_channel"] = 1
    fake_station.params[1] = fake_station.params.pop(0)
    if parent is not None:
        fake_station.params[station["device_type"]] = fake_station.params.pop(255)

    def one_frame(**_: Any) -> None:
        """Every block in one dump frame, as a HomeBase sends it."""
        params = [
            {"dev_type": block, "param_type": param, "param_value": value}
            for block, values in fake_station.params.items()
            for param, value in values.items()
        ]
        fake_station.send_json(FrameType.PARAM_NOTIFY, {"params": params})

    monkeypatch.setattr(fake_station, "send_param_dump", one_frame)
    await set_up_warm(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    camera_id = _device_id(hass, SYNTHETIC.camera_sn)

    await client.send_json_auto_id(
        {"type": homebase.WS_HOMEBASE, "device_id": _device_id(hass, SYNTHETIC.station_sn)}
    )
    payload = (await client.receive_json())["result"]
    assert [d["device_id"] for d in payload["devices"]] == [camera_id]
    assert payload["mode_tables"]["away"]["devices"][camera_id]["flags"]["record"] is True

    await _call(hass, {ATTR_DEVICE_ID: camera_id}, mode="away", notification=False)

    assert len(fake_station.mode_tables_received) == 1
    assert fake_station.params[1][setting_param(_CAMERA_ACTION_AWAY)] == "1"


def test_a_device_paired_to_a_standalone_camera_has_no_actions() -> None:
    """The library writes a standalone camera's own entry only. A station the cloud lists
    without itself as parent is no standalone camera, whatever its model."""
    own = SimpleNamespace(serial=STANDALONE_SN, is_standalone=True)
    assert homebase.action_flags(own, SYNTHETIC.camera_sn, None) == ()  # type: ignore[arg-type]

    for serial in (_OTHER_HOMEBASE_SN, STANDALONE_SN):
        hub = SimpleNamespace(serial=serial, is_standalone=False)
        flags = homebase.action_flags(hub, SYNTHETIC.camera_sn, None)  # type: ignore[arg-type]
        assert "record" in flags


class TestStandaloneDoorbell:
    """A T8214 on its own (cloud type 5): the actions of a device without a HomeBase, not
    its type's behind one."""

    @pytest.fixture(autouse=True)
    def _short_storage(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(session_module, "STORAGE_TIMEOUT", 0.1)
        monkeypatch.setattr(session_module, "SD_INFO_TIMEOUT", 0.1)

    @pytest.fixture
    async def fake_station(self) -> AsyncIterator[FakeStation]:
        station = FakeStation(serial=STANDALONE_DOORBELL_SN, guard_mode=1)
        await station.start()
        yield station
        station.stop()

    @pytest.fixture
    def fake_cloud(self, fake_station: FakeStation) -> FakeCloud:
        entry = {
            "device_sn": STANDALONE_DOORBELL_SN,
            "device_type": 5,
            "device_name": "Porch",
            "parent_sn": STANDALONE_DOORBELL_SN,
            "device_channel": 0,
            "p2p_did": SYNTHETIC.did,
            "local_ip": SYNTHETIC.station_ip,
        }
        return FakeCloud(
            devices=[entry],
            owner_ids={STANDALONE_DOORBELL_SN: fake_station.account_id},
            cipher_keys={STANDALONE_DOORBELL_SN: fake_station.ecc_private_key_hex},
        )

    async def test_only_record_and_notification_are_offered(
        self,
        hass: HomeAssistant,
        fake_station: FakeStation,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        await set_up_warm(hass, seed_warm_cache)

        with pytest.raises(ServiceValidationError) as err:
            await _call(
                hass,
                {ATTR_DEVICE_ID: _device_id(hass, STANDALONE_DOORBELL_SN)},
                mode="away",
                report_monitor_center=True,
            )

        assert err.value.translation_key == "mode_actions_flag_unsupported"
        placeholders = err.value.translation_placeholders or {}
        assert placeholders["offered"] == "record, notification"


# ── targets on two stations ──────────────────────────────────────────────────


def _record_writes(
    monkeypatch: pytest.MonkeyPatch, calls: list[Any], err: Exception | None = None
) -> None:
    """Each ``Station.async_set_mode_actions`` appends (station serial, mode) to ``calls``
    and raises ``err``; nothing reaches the fake station."""

    async def write(self: Station, mode: Any, changes: Any, **_: Any) -> None:
        calls.append((self.serial, mode))
        if err is not None:
            raise err

    monkeypatch.setattr(Station, "async_set_mode_actions", write)


def _other_station(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    calls: list[Any],
    serial: str,
    *,
    config: bool = True,
) -> None:
    """``_OTHER_ID`` resolves to a target on a second station ``serial`` that appends
    (serial, mode) to ``calls`` on a write. The fixtures run one fake station, so this is
    a stand-in sharing the camera's device data: a HomeBase with the camera paired, or for
    a T8174 serial the camera itself as its own station. Its mode tables are graded by the
    library's ``config_support`` for its model; ``config`` False: no mode names known."""
    real = resolve_device(hass, _device_id(hass, SYNTHETIC.camera_sn))
    standalone = serial.startswith("T8174")

    async def write(mode: Any, changes: Any, **_: Any) -> None:
        calls.append((serial, mode))

    station = SimpleNamespace(
        serial=serial,
        name="Indoor" if standalone else "Other",
        sub_devices=real.station.sub_devices,
        devices=real.station.devices,
        device=SimpleNamespace(device_type=30) if standalone else real.station.device,
        is_standalone=standalone,
        connects_on_demand=False,
        async_set_mode_actions=write,
        config_support=lambda feature: config_support(serial[:5], feature),
    )
    coordinator = SimpleNamespace(
        hass=hass,
        config_entry=real.entry,
        station=station,
        station_config=real.coordinator.station_config if config else None,
    )
    other = replace(
        real,
        coordinator=coordinator,  # type: ignore[arg-type]
        device_sn=None if standalone else real.device_sn,
    )

    def resolve(hass_: HomeAssistant, device_id: str) -> Any:
        return other if device_id == _OTHER_ID else resolve_device(hass_, device_id)

    monkeypatch.setattr(mode_actions, "resolve_device", resolve)


async def test_a_station_without_mode_tables_refuses_the_call_before_any_write(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A HomeBase camera and a T8174 on its own in one call: the library grades the
    T8174's mode tables unknown, so the call is refused naming it and the library's
    reason, and the HomeBase is not written either."""
    await set_up_warm(hass, seed_warm_cache)
    calls: list[Any] = []
    _record_writes(monkeypatch, calls)
    _other_station(hass, monkeypatch, calls, _OTHER_STANDALONE_SN)

    with pytest.raises(ServiceValidationError) as err:
        await _call(
            hass,
            {ATTR_DEVICE_ID: [_device_id(hass, SYNTHETIC.camera_sn), _OTHER_ID]},
            mode="home",
            notification=False,
        )

    assert err.value.translation_key == "mode_actions_station_unsupported"
    placeholders = err.value.translation_placeholders or {}
    assert placeholders["station"] == "Indoor"
    assert placeholders["target"] == "the Home actions of Indoor"
    assert placeholders["reason"] == config_support("T8174", StationFeature.MODE_TABLES).source
    assert calls == []
    _no_serial(json.dumps(placeholders), _OTHER_STANDALONE_SN)


async def test_stations_are_written_in_target_order(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    await set_up_warm(hass, seed_warm_cache)
    calls: list[Any] = []
    _record_writes(monkeypatch, calls)
    _other_station(hass, monkeypatch, calls, _OTHER_HOMEBASE_SN)

    await _call(
        hass,
        {ATTR_DEVICE_ID: [_OTHER_ID, _device_id(hass, SYNTHETIC.camera_sn)]},
        mode="away",
        record=True,
    )

    assert calls == [
        (_OTHER_HOMEBASE_SN, GuardMode.AWAY),
        (SYNTHETIC.station_sn, GuardMode.AWAY),
    ]


async def test_a_failed_station_stops_the_call_before_the_next_station(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    await set_up_warm(hass, seed_warm_cache)
    calls: list[Any] = []
    _record_writes(monkeypatch, calls, CommandRejectedError(_TABLE, -1))
    _other_station(hass, monkeypatch, calls, _OTHER_HOMEBASE_SN)

    with pytest.raises(HomeAssistantError) as err:
        await _call(
            hass,
            {ATTR_DEVICE_ID: [_device_id(hass, SYNTHETIC.camera_sn), _OTHER_ID]},
            mode="away",
            record=True,
        )

    assert err.value.translation_key == "mode_actions_rejected"
    assert calls == [(SYNTHETIC.station_sn, GuardMode.AWAY)]


async def test_a_mode_one_station_lacks_refuses_before_any_station_is_written(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``Night`` names Custom 2 on the first station only: the second station's mode is
    resolved before the first is written, so nothing is."""
    fake_station.set_mode_list({GuardMode.CUSTOM_2: "Night"})
    await set_up_warm(hass, seed_warm_cache)
    calls: list[Any] = []
    _record_writes(monkeypatch, calls)
    _other_station(hass, monkeypatch, calls, _OTHER_HOMEBASE_SN, config=False)

    with pytest.raises(ServiceValidationError) as err:
        await _call(
            hass,
            {ATTR_DEVICE_ID: [_device_id(hass, SYNTHETIC.camera_sn), _OTHER_ID]},
            mode="night",
            record=True,
        )

    assert err.value.translation_key == "mode_actions_mode_unknown"
    assert err.value.translation_placeholders == {"mode": "night", "station": "Other"}
    assert calls == []


# ── the action's description ─────────────────────────────────────────────────


def test_the_action_has_a_field_per_library_flag_named_by_its_label() -> None:
    """Every flag of ``MODE_ACTION_FLAGS`` is a boolean field of the action, in
    services.yaml, the schema and both string files, titled with the library's label."""
    flags = {flag for kind in MODE_ACTION_FLAGS.values() for flag in kind}
    services = yaml.safe_load((_COMPONENT / "services.yaml").read_text(encoding="utf-8"))
    fields = services[SERVICE_SET_MODE_ACTIONS]["fields"]
    assert set(fields) == flags | {ATTR_MODE}
    assert all(fields[flag]["selector"] == {"boolean": None} for flag in flags)
    assert set(mode_actions.FLAGS) == flags
    for name in ("strings.json", "translations/en.json"):
        strings = json.loads((_COMPONENT / name).read_text(encoding="utf-8"))
        texts = strings["services"][SERVICE_SET_MODE_ACTIONS]["fields"]
        assert {flag: texts[flag]["name"] for flag in flags} == {
            flag: MODE_ACTION_LABELS[flag] for flag in flags
        }


def test_every_action_target_filters_entities_only() -> None:
    """Hassfest refuses a device filter on an action's target: every target in
    services.yaml carries only an entity filter."""
    services = yaml.safe_load((_COMPONENT / "services.yaml").read_text(encoding="utf-8"))
    targets = {name: spec["target"] for name, spec in services.items() if "target" in spec}
    assert SERVICE_SET_MODE_ACTIONS in targets
    assert {name: set(target) for name, target in targets.items()} == {
        name: {"entity"} for name in targets
    }
