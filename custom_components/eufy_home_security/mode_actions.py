"""The ``set_mode_actions`` action: turn a guard mode's per-device actions on or off.

Targets cameras, doorbells and sensors by device or entity (areas, floors, labels, ``all``
and ``none`` are refused). ``mode`` is a mode id (``home``, ``away``, ``custom_1``...) or
the name the station's Security mode select shows for it; an id wins over a name, and a
mode without per-device actions (Off, Schedule...) is refused. Each action flag is a field
of its own, named as the library names it (``MODE_ACTION_FLAGS``); a flag left out is
unchanged. A flag the device does not have (``homebase.action_flags``, as the HomeBase
card lists them; a standalone camera has ``record`` and ``notification`` only) is refused
before anything is sent, as is a station whose mode tables the library grades unknown in
``config_support(MODE_TABLES)``, the grade it refuses a write on (some standalone cameras
too): ``mode_actions_station_unsupported``. Nothing is written unless every target of the
call passes every check. A call by a user needs an admin, as the HomeBase card's same
write does; an automation has no user.

One ``Station.async_set_mode_actions`` per station (a paired device's HomeBase, a
standalone camera itself), in the order the targets name them: the library reads the
mode's table fresh, writes it once and confirms it by read-back. A failure the library
reports during a write stops the call; a station written before it keeps its write.

Errors: ``UnsupportedConnInitError`` -> ``connection_unsupported``; ``ValueError`` (flags
that clash) -> ``mode_actions_invalid``; ``AccountRejectedError`` and ``CameraWakeError``
as a setting write's; any other station refusal (``CommandRejectedError``) ->
``mode_actions_rejected`` (its code); ``CurrentValueUnknownError`` (the fresh read lacks a
device or its current actions; nothing sent) -> ``mode_actions_value_unknown``, naming the
devices of ``device_sns`` (one of the mode's table, not always a target), else the targets,
since the library's text has channel numbers only; any other
``CommandError`` (``CommandNotAppliedError``: the read-back lacks the write) ->
``mode_actions_not_applied``; any other ``UnsupportedError`` (the library's refusal before
sending: a custom mode the station stores no table for, a standalone camera whose actions
neither it nor eufy's cloud lists, or whose cloud list lacks a delay or siren trigger the
mode had on) -> ``mode_actions_unsupported``;
``DeviceTimeoutError`` -> ``mode_actions_unconfirmed``; anything else as a setting write's
(session, key, cloud, unreachable). A library message is shown with the devices it names
(``device_sns``) and the station as their HA names, never a serial.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

import probatio as vol
from homeassistant.const import ATTR_AREA_ID, ATTR_ENTITY_ID, ATTR_FLOOR_ID, ATTR_LABEL_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service import async_register_admin_service

from eufy_home_security import (
    AccountRejectedError,
    CameraWakeError,
    CommandError,
    CommandRejectedError,
    CurrentValueUnknownError,
    DeviceTimeoutError,
    EufySecurityError,
    GuardMode,
    StationFeature,
    UnsupportedConnInitError,
    UnsupportedError,
    guard_mode_label,
)
from eufy_home_security.devices import MODE_ACTION_FLAGS, Support, mode_action_key, scope_for_kind

from . import detections, errors
from .const import (
    ATTR_DEVICE_ID,
    ATTR_MODE,
    DOMAIN,
    EXC_MODE_ACTIONS_DEVICE_UNKNOWN,
    EXC_MODE_ACTIONS_FLAG_UNSUPPORTED,
    EXC_MODE_ACTIONS_INVALID,
    EXC_MODE_ACTIONS_MODE_NO_ACTIONS,
    EXC_MODE_ACTIONS_MODE_UNKNOWN,
    EXC_MODE_ACTIONS_NO_ACTIONS,
    EXC_MODE_ACTIONS_NO_FLAGS,
    EXC_MODE_ACTIONS_NO_TARGET,
    EXC_MODE_ACTIONS_NOT_APPLIED,
    EXC_MODE_ACTIONS_REJECTED,
    EXC_MODE_ACTIONS_STATION_UNSUPPORTED,
    EXC_MODE_ACTIONS_UNCONFIRMED,
    EXC_MODE_ACTIONS_UNSUPPORTED,
    EXC_MODE_ACTIONS_VALUE_UNKNOWN,
    SERVICE_SET_MODE_ACTIONS,
)
from .homebase import action_flags, name_devices, parse_mode_id
from .select import mode_choices
from .settings_layout import Refused, ResolvedDevice, resolve_device

_LOGGER = logging.getLogger(__name__)

# Every flag the library names for some device kind, in its order: one field each.
FLAGS: Final[tuple[str, ...]] = tuple(
    dict.fromkeys(flag for flags in MODE_ACTION_FLAGS.values() for flag in flags)
)

SCHEMA: Final = vol.Schema(
    {
        **cv.TARGET_SERVICE_FIELDS,
        vol.Required(ATTR_MODE): cv.string,
        **{vol.Optional(flag): cv.boolean for flag in FLAGS},
    }
)


@dataclass(slots=True)
class _StationWrite:
    """One station's part of a call: its targets and their flags, and the mode."""

    first: ResolvedDevice
    mode: GuardMode | int
    changes: dict[str, dict[str, bool]]
    names: list[str]


def _refused(key: str, **placeholders: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders or None,
    )


def _listed(data: Mapping[str, Any], key: str) -> list[str]:
    """Target field ``key`` as a list; ``all`` or ``none`` (the only bare strings the
    target schema leaves) name no device: ``mode_actions_no_target``."""
    value = data.get(key)
    if isinstance(value, str):
        raise _refused(EXC_MODE_ACTIONS_NO_TARGET)
    return list(value or ())


def _device_ids(hass: HomeAssistant, data: Mapping[str, Any]) -> list[str]:
    """The HA device ids the call targets, in order and once each: its devices, then the
    devices of its entities; ``mode_actions_no_target`` for none, for ``all`` or
    ``none``, or for an area, floor or label, and ``mode_actions_device_unknown`` for an
    entity of no device of ours."""
    if any(data.get(key) for key in (ATTR_AREA_ID, ATTR_FLOOR_ID, ATTR_LABEL_ID)):
        raise _refused(EXC_MODE_ACTIONS_NO_TARGET)
    ids = _listed(data, ATTR_DEVICE_ID)
    registry = er.async_get(hass)
    for entity_id in _listed(data, ATTR_ENTITY_ID):
        entity = registry.async_get(entity_id)
        if entity is None or entity.platform != DOMAIN or entity.device_id is None:
            raise _refused(EXC_MODE_ACTIONS_DEVICE_UNKNOWN)
        ids.append(entity.device_id)
    if not ids:
        raise _refused(EXC_MODE_ACTIONS_NO_TARGET)
    return list(dict.fromkeys(ids))


def _name(target: ResolvedDevice) -> str:
    """How a message names a target: its HA name, else its station's."""
    return errors.device_display_name(
        target.coordinator, target.device_sn
    ) or errors.station_display_name(target.coordinator)


def _device_type(target: ResolvedDevice) -> int | None:
    """The target's cloud device type: a standalone camera's is its station's own."""
    station = target.station
    if target.device_sn is None:
        return station.device.device_type
    return next(
        (sub.device_type for sub in station.sub_devices if sub.device_sn == target.device_sn),
        None,
    )


def _named_mode(target: ResolvedDevice, text: str) -> GuardMode | int:
    """The guard mode ``text`` names on ``target``'s station: a mode id, else the name the
    Security mode select shows for it (case ignored); ``mode_actions_mode_unknown``
    otherwise."""
    try:
        return parse_mode_id(text.strip().lower())
    except ValueError:
        pass
    wanted = text.strip().casefold()
    config = target.coordinator.station_config
    for name, code in mode_choices(config, None).items():
        if name.casefold() == wanted:
            return code
    raise _refused(
        EXC_MODE_ACTIONS_MODE_UNKNOWN,
        mode=text,
        station=errors.station_display_name(target.coordinator),
    )


def _has_actions(target: ResolvedDevice, mode: GuardMode | int) -> bool:
    """Whether the library keeps per-device actions for ``mode`` (``mode_action_key``
    refuses the others: Off, Disarmed, Schedule, Geofencing, an unknown code)."""
    if not isinstance(mode, GuardMode):
        return False
    try:
        mode_action_key(mode, scope_for_kind(detections.device_kind(target.serial)))
    except UnsupportedError:
        return False
    return True


def resolve_mode(target: ResolvedDevice, text: str) -> GuardMode | int:
    """The mode ``text`` names (:func:`_named_mode`); ``mode_actions_mode_no_actions`` for
    one without per-device actions, so the library's refusal is never shown."""
    mode = _named_mode(target, text)
    if not _has_actions(target, mode):
        raise _refused(EXC_MODE_ACTIONS_MODE_NO_ACTIONS, mode=mode_name(target, mode))
    return mode


def mode_name(target: ResolvedDevice, mode: GuardMode | int) -> str:
    """The station's name for ``mode`` (a custom mode's own title)."""
    config = target.coordinator.station_config
    return guard_mode_label(mode) if config is None else config.mode_name(mode)


def _check_flags(target: ResolvedDevice, flags: Mapping[str, bool]) -> None:
    """``mode_actions_no_actions`` for a device without per-mode actions,
    ``mode_actions_flag_unsupported`` for a flag it does not have."""
    offered = action_flags(target.station, target.serial, _device_type(target))
    if not offered:
        raise _refused(EXC_MODE_ACTIONS_NO_ACTIONS, device=_name(target))
    missing = [flag for flag in flags if flag not in offered]
    if missing:
        raise _refused(
            EXC_MODE_ACTIONS_FLAG_UNSUPPORTED,
            device=_name(target),
            flags=", ".join(missing),
            offered=", ".join(offered),
        )


def _what(write: _StationWrite) -> str:
    """How a message names a station's part of the call: the mode's actions of its
    targets."""
    return f"the {mode_name(write.first, write.mode)} actions of {', '.join(write.names)}"


def _check_station(hass: HomeAssistant, write: _StationWrite) -> None:
    """``mode_actions_station_unsupported`` with the library's reason for a station whose
    mode tables it grades unknown: it would refuse that write before sending."""
    evidence = write.first.station.config_support(StationFeature.MODE_TABLES)
    if evidence.support is Support.UNKNOWN:
        raise _refused(
            EXC_MODE_ACTIONS_STATION_UNSUPPORTED,
            station=errors.station_display_name(write.first.coordinator),
            target=_what(write),
            reason=name_devices(hass, write.first, evidence.source),
        )


def _plan(
    hass: HomeAssistant, device_ids: Iterable[str], text: str, flags: Mapping[str, bool]
) -> list[_StationWrite]:
    """Every check of the call, before anything is sent: one write per station."""
    writes: dict[str, _StationWrite] = {}
    for device_id in device_ids:
        try:
            target = resolve_device(hass, device_id)
        except Refused as err:
            raise _refused(EXC_MODE_ACTIONS_DEVICE_UNKNOWN) from err
        _check_flags(target, flags)
        station_sn = target.station.serial
        write = writes.get(station_sn)
        if write is None:
            write = _StationWrite(target, resolve_mode(target, text), {}, [])
            writes[station_sn] = write
        write.changes[target.serial] = dict(flags)
        write.names.append(_name(target))
    for write in writes.values():
        _check_station(hass, write)
    return list(writes.values())


def write_failed(
    hass: HomeAssistant, err: EufySecurityError, write: _StationWrite
) -> HomeAssistantError:
    """The translated error of a station's table write that failed (order in the module
    docstring; the classes nest)."""
    target = write.first
    coordinator = target.coordinator
    station = errors.station_display_name(coordinator)
    what = _what(write)
    if isinstance(err, UnsupportedConnInitError):
        return errors.station_connection_unsupported(coordinator)
    reason = name_devices(hass, target, str(err), err.device_sns)
    if isinstance(err, CommandError) and not isinstance(
        err, AccountRejectedError | CameraWakeError
    ):
        if isinstance(err, CommandRejectedError):
            return HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=EXC_MODE_ACTIONS_REJECTED,
                translation_placeholders={
                    "station": station,
                    "target": what,
                    "code": str(err.code),
                },
            )
        if isinstance(err, CurrentValueUnknownError):
            listed = name_devices(hass, target, ", ".join(err.device_sns), err.device_sns)
            return HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=EXC_MODE_ACTIONS_VALUE_UNKNOWN,
                translation_placeholders={
                    "station": station,
                    "devices": listed or ", ".join(write.names),
                },
            )
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=EXC_MODE_ACTIONS_NOT_APPLIED,
            translation_placeholders={"station": station, "reason": reason},
        )
    if isinstance(err, UnsupportedError):
        return _refused(EXC_MODE_ACTIONS_UNSUPPORTED, target=what, reason=reason)
    if isinstance(err, DeviceTimeoutError):
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=EXC_MODE_ACTIONS_UNCONFIRMED,
            translation_placeholders={"station": station, "target": what},
        )
    return errors.setting_write_failed(
        err, what, station_name=station, on_demand=target.station.connects_on_demand
    )


async def _async_write(hass: HomeAssistant, write: _StationWrite) -> None:
    station = write.first.station
    try:
        await station.async_set_mode_actions(write.mode, write.changes)
    except ValueError as err:
        raise _refused(
            EXC_MODE_ACTIONS_INVALID, reason=name_devices(hass, write.first, str(err))
        ) from err
    except EufySecurityError as err:
        _LOGGER.debug(
            "Mode actions of %d device(s) not written: %s",
            len(write.changes),
            errors.failure_reason(err),
        )
        raise write_failed(hass, err, write) from err
    _LOGGER.debug("Mode actions of %d device(s) written", len(write.changes))


async def _async_handle(call: ServiceCall) -> None:
    """``set_mode_actions``: set the given flags of the targets in ``mode``."""
    data: Mapping[str, Any] = call.data
    flags = {flag: data[flag] for flag in FLAGS if flag in data}
    device_ids = _device_ids(call.hass, data)
    if not flags:
        raise _refused(EXC_MODE_ACTIONS_NO_FLAGS)
    for write in _plan(call.hass, device_ids, data[ATTR_MODE], flags):
        await _async_write(call.hass, write)


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Register the ``set_mode_actions`` action, once per Home Assistant instance."""
    async_register_admin_service(
        hass, DOMAIN, SERVICE_SET_MODE_ACTIONS, _async_handle, schema=SCHEMA
    )
