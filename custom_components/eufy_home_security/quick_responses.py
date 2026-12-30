"""Doorbell quick responses: the support gates, the list read and the play, and the
``play_quick_response`` action.

Both are **declared** by the library (the eufy app's thing descriptions and handlers),
not verified on hardware. Which devices: the library's
``Station.quick_response_support`` (play) and ``quick_response_list_support`` (list),
each ``UNKNOWN`` with the reason for a model without the action, a doorbell behind a
station kind or firmware the eufy app does not offer it under (a T8210 on its own gets
none), or a device the eufy app reaches over WebRTC. The select platform builds its
Quick response select where both are not ``UNKNOWN``; the action plays an id on any
device and lets the library refuse one where play is ``UNKNOWN`` before sending, so a
doorbell with no list (T8221) is still played by id. A user needs control permission on
the doorbell's camera entity for the action, as for Talk. Setup reads both gates, and a
``DevicesChanged`` reloads the entry (``events.py``), so they are read again then.

A play returns once the station took it: nothing reports that the doorbell played it,
so nothing shows a played state. Errors, as the library guide maps them:
``QuickResponseUnsupportedError`` (its ``reason``) and ``ValueError`` (an id that is no
32-bit int) are ``ServiceValidationError``s, nothing sent; a station refusal
(``CommandRejectedError`` and its -103/-104 subclasses) names its code; no result or no
list (``CommandNotAppliedError``, ``DeviceTimeoutError``) and an unreachable station are
``HomeAssistantError``s, as is a station whose handshake reply has a form the library does
not read (``UnsupportedConnInitError``, named as for any other command).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final

import probatio as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from eufy_home_security import (
    CameraWakeError,
    CommandNotAppliedError,
    CommandRejectedError,
    DeviceTimeoutError,
    EufySecurityError,
    QuickResponse,
    QuickResponseUnsupportedError,
    Station,
    UnsupportedConnInitError,
    UnsupportedError,
    redact_serial,
)
from eufy_home_security.devices import Support

from . import errors
from .camera_target import check_entity_access
from .const import (
    ATTR_DEVICE_ID,
    ATTR_VOICE_ID,
    DOMAIN,
    EXC_QUICK_RESPONSE_DEVICE_UNKNOWN,
    EXC_QUICK_RESPONSE_ID_INVALID,
    EXC_QUICK_RESPONSE_NO_ANSWER,
    EXC_QUICK_RESPONSE_REJECTED,
    EXC_QUICK_RESPONSE_UNREACHABLE,
    EXC_QUICK_RESPONSE_UNSUPPORTED,
    SERVICE_PLAY_QUICK_RESPONSE,
)
from .settings_layout import Refused, resolve_device

if TYPE_CHECKING:
    from .coordinator import StationCoordinator

_LOGGER = logging.getLogger(__name__)


def _whole_number(value: Any) -> int:
    """An id as a whole number: an int, an integral float or digits; Invalid otherwise.
    The range is the library's check (``ValueError``)."""
    if isinstance(value, bool):
        raise vol.Invalid("not a whole number")
    if isinstance(value, float):
        if not value.is_integer():
            raise vol.Invalid("not a whole number")
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError) as err:
        raise vol.Invalid("not a whole number") from err


PLAY_SCHEMA: Final = vol.Schema(
    {vol.Required(ATTR_DEVICE_ID): cv.string, vol.Required(ATTR_VOICE_ID): _whole_number}
)


def offers_list(station: Station, device_sn: str) -> bool:
    """Whether ``device_sn`` gets the Quick response select: play and list both offered.
    The library's list support is ``UNKNOWN`` wherever its play support is."""
    return station.quick_response_list_support(device_sn).support is not Support.UNKNOWN


def option_ids(responses: Sequence[QuickResponse] | None) -> dict[str, int]:
    """Option -> voice id, in the doorbell's order: each response's name, its id when it
    has none; a name already taken gets the id appended, so every option is unique."""
    options: dict[str, int] = {}
    for response in responses or ():
        name = response.name or str(response.voice_id)
        if name in options:
            name = f"{name} ({response.voice_id})"
        options[name] = response.voice_id
    return options


def device_name(coordinator: StationCoordinator, device_sn: str) -> str:
    """How an error names the doorbell: its HA name, else its station's (a standalone one)."""
    return errors.device_display_name(coordinator, device_sn) or errors.station_display_name(
        coordinator
    )


def request_failed(
    err: EufySecurityError, coordinator: StationCoordinator, device_sn: str
) -> HomeAssistantError:
    """The translated error of a quick response list read or play that failed.

    Checked in this order, because the classes nest: a station whose handshake reply has
    a form the library does not read (``UnsupportedConnInitError``,
    :func:`errors.station_connection_unsupported`), the library's refusal before
    sending (``QuickResponseUnsupportedError``, its ``reason``), any other
    ``UnsupportedError`` but the station's -103 (a device no station serves), a
    ``CameraWakeError`` (unreachable), the station's refusal with its code, no answer,
    then anything else as unreachable (session, key, cloud).
    """
    if isinstance(err, UnsupportedConnInitError):
        return errors.station_connection_unsupported(coordinator)
    device = device_name(coordinator, device_sn)
    station = errors.station_display_name(coordinator)
    if isinstance(err, QuickResponseUnsupportedError):
        return ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=EXC_QUICK_RESPONSE_UNSUPPORTED,
            translation_placeholders={"device": device, "reason": err.reason},
        )
    if isinstance(err, UnsupportedError) and not isinstance(err, CommandRejectedError):
        return ServiceValidationError(
            translation_domain=DOMAIN, translation_key=EXC_QUICK_RESPONSE_DEVICE_UNKNOWN
        )
    if isinstance(err, CommandRejectedError) and not isinstance(err, CameraWakeError):
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=EXC_QUICK_RESPONSE_REJECTED,
            translation_placeholders={"device": device, "station": station, "code": str(err.code)},
        )
    key = (
        EXC_QUICK_RESPONSE_NO_ANSWER
        if isinstance(err, CommandNotAppliedError | DeviceTimeoutError)
        else EXC_QUICK_RESPONSE_UNREACHABLE
    )
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={"device": device, "station": station},
    )


async def async_read(coordinator: StationCoordinator, device_sn: str) -> tuple[QuickResponse, ...]:
    """Read the doorbell's list (``Station.async_quick_responses``); a failure is the
    translated error of :func:`request_failed`."""
    try:
        return await coordinator.station.async_quick_responses(device_sn)
    except EufySecurityError as err:
        _LOGGER.debug(
            "Quick responses of %s not read: %s",
            redact_serial(device_sn),
            errors.failure_reason(err),
        )
        raise request_failed(err, coordinator, device_sn) from err


async def async_play(coordinator: StationCoordinator, device_sn: str, voice_id: int) -> None:
    """Play response ``voice_id`` on the doorbell; returns once the station took it.

    A failure is the translated error of :func:`request_failed`; an id that is no
    32-bit int is refused before sending.
    """
    serial = redact_serial(device_sn)
    try:
        await coordinator.station.async_play_quick_response(device_sn, voice_id)
    except ValueError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=EXC_QUICK_RESPONSE_ID_INVALID,
            translation_placeholders={"voice_id": str(voice_id)},
        ) from err
    except EufySecurityError as err:
        _LOGGER.debug(
            "Quick response %d on %s not played: %s", voice_id, serial, errors.failure_reason(err)
        )
        raise request_failed(err, coordinator, device_sn) from err
    _LOGGER.debug("Quick response %d on %s taken by the station", voice_id, serial)


async def _async_check_access(call: ServiceCall, device_id: str) -> None:
    """Raise ``Unauthorized`` for a user without control permission on the doorbell's
    camera entity, or on every entity when the device has none; an automation has no user.

    From the registry, before the device is looked up: the refusal tells nothing about it.
    """
    if call.context.user_id is None:
        return
    user = await call.hass.auth.async_get_user(call.context.user_id)
    if user is None:
        raise UnknownUser(context=call.context)
    for row in er.async_entries_for_device(
        er.async_get(call.hass), device_id, include_disabled_entities=True
    ):
        if row.platform == DOMAIN and row.domain == CAMERA_DOMAIN:
            check_entity_access(user, row.entity_id, POLICY_CONTROL)
            return
    if not user.permissions.access_all_entities(POLICY_CONTROL):
        raise Unauthorized(context=call.context, permission=POLICY_CONTROL)


async def _async_handle_play(call: ServiceCall) -> None:
    """``play_quick_response``: play ``voice_id`` on the doorbell ``device_id``."""
    data: Mapping[str, Any] = call.data
    await _async_check_access(call, data[ATTR_DEVICE_ID])
    try:
        target = resolve_device(call.hass, data[ATTR_DEVICE_ID])
    except Refused as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key=EXC_QUICK_RESPONSE_DEVICE_UNKNOWN
        ) from err
    await async_play(target.coordinator, target.serial, data[ATTR_VOICE_ID])


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Register the ``play_quick_response`` action, once per Home Assistant instance."""
    hass.services.async_register(
        DOMAIN, SERVICE_PLAY_QUICK_RESPONSE, _async_handle_play, schema=PLAY_SCHEMA
    )
