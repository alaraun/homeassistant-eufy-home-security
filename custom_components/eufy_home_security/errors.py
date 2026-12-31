"""The only place library errors become Home Assistant control flow.

Every function that builds a Home Assistant exception returns it, so the caller
raises it ``from err`` and keeps the library error as the cause; ``flow_error_key``
returns a config-flow form error key instead.

The repair-issue helpers are the only mapping from library cloud and key errors to
repair issues, and none of them logs in or calls the cloud: a kick-out or a throttle
becomes something the user sees and decides on, never a retry. Issue ids and data
carry only the entry id and a device-registry id; placeholders carry an account
label, a device name and minutes, never a serial (a device left out of the device
list only as the library redacts it), owner account id, e-mail address or password.

:func:`arm_failed` and :func:`setting_write_failed` share five of their six messages
through one placeholder, ``target`` (a lower-case mode name or an entity name), so
the two write paths cannot drift. A message that names the station whose answer it
reports names a paired device's target with the device's name in front
(:func:`station_named_target`), so a HomeBase's refusal is not read as the camera's.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from ipaddress import ip_address
from itertools import combinations
from typing import TYPE_CHECKING, Any, Final, TypeGuard

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_EMAIL
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.data_entry_flow import UnknownFlow
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from eufy_home_security import (
    MIN_ZOOM,
    AccountRejectedError,
    AuthenticationError,
    CameraWakeError,
    CipherKeyMissingError,
    CipherUnavailableError,
    CipherUnusableError,
    CloudError,
    CloudInvite,
    CloudProblem,
    CloudStatus,
    CommandError,
    CommandNotAppliedError,
    CommandRejectedError,
    CommandUnsupportedError,
    CommunicationError,
    ConnectionChanged,
    CredentialsRefreshed,
    CurrentValueUnknownError,
    DetectionDelivery,
    DetectionDeliveryReport,
    DeviceBusyError,
    DeviceListScopes,
    DeviceTimeoutError,
    EufySecurityError,
    GuardMode,
    GuestAccessError,
    HandshakeError,
    KeyRejectedError,
    LiveCallBusyError,
    LiveStreamLimitError,
    LockNotMovedError,
    LoginChallengeError,
    LoginRefusedError,
    LoginVerificationError,
    MqttAccountRequiredError,
    PathWarning,
    PtzAction,
    PtzActionUnsupportedError,
    RateLimitedError,
    RefreshCooldownError,
    RegionStatus,
    ServedByOtherAccountError,
    SessionRejectedError,
    SessionReplacedError,
    SessionState,
    SkippedDevice,
    Station,
    StationConfig,
    UnsupportedConnInitError,
    UnsupportedError,
    ZoomRefusal,
    redact,
    redact_serial,
)
from eufy_home_security.cloud.const import LOGIN_BUDGET, LOGIN_BUDGET_WINDOW_SECONDS, scope_country
from eufy_home_security.detection_delivery import table_mode
from eufy_home_security.devices import Support, product_name

from . import detections
from .const import (
    CONF_COUNTRY,
    CONF_MODE_HOLDS_DETECTIONS_REPAIR,
    CONF_WEBRTC_STATIONS,
    DATA_PASSWORD_REFUSED,
    DATA_SCOPE,
    DOCS_URL,
    DOMAIN,
    ERROR_CANNOT_CONNECT,
    ERROR_INVALID_AUTH,
    ERROR_LOGIN_CHALLENGE,
    ERROR_LOGIN_LIMITED,
    ERROR_LOGIN_REFUSED,
    ERROR_SESSION_REJECTED,
    ERROR_SESSION_REPLACED,
    ERROR_SIGN_INS_SPENT,
    ERROR_VERIFICATION_REFUSED,
    EXC_ACCOUNT_REJECTED,
    EXC_AUTH_FAILED,
    EXC_CACHE_UNAVAILABLE,
    EXC_CAMERA_UNAVAILABLE,
    EXC_CAPTURE_IN_PROGRESS,
    EXC_CHIME_LIMIT,
    EXC_CLOUD_UNAVAILABLE,
    EXC_CONNECTION_UNSUPPORTED,
    EXC_DEFAULT_PRESET_NEEDS_CONFIRMATION,
    EXC_DEVICE_LIST_REFRESH_FAILED,
    EXC_GARAGE_DOOR_MOVING,
    EXC_GARAGE_DOOR_POSITION_UNKNOWN,
    EXC_GARAGE_OTHER_DOOR_MOVING,
    EXC_GUARD_MODE_COMMAND_UNSUPPORTED,
    EXC_GUARD_MODE_NOT_APPLIED,
    EXC_GUARD_MODE_NOT_SUPPORTED,
    EXC_GUARD_MODE_REJECTED,
    EXC_LIGHT_CONTROL_OFF,
    EXC_LIVE_CALL_BUSY,
    EXC_LIVE_STREAM_LIMIT,
    EXC_LOCK_CLOUD_UNAVAILABLE,
    EXC_LOCK_COMMAND_CANCELLED,
    EXC_LOCK_COMMAND_FAILED,
    EXC_LOCK_COMMAND_REJECTED,
    EXC_LOCK_COMMAND_WAITING,
    EXC_LOCK_DEVICE_BUSY,
    EXC_LOCK_GUEST,
    EXC_LOCK_KEY_REJECTED,
    EXC_LOCK_KEY_UNUSABLE,
    EXC_LOCK_MQTT_REQUIRED,
    EXC_LOCK_NOT_MOVED,
    EXC_LOCK_NOT_WRITABLE,
    EXC_LOCK_SERVED_BY_NO_ACCOUNT,
    EXC_LOCK_SERVED_BY_OTHER_ACCOUNT,
    EXC_LOCK_SESSION_REPLACED,
    EXC_LOCK_TIMEOUT,
    EXC_LOCK_UNREACHABLE,
    EXC_LOCK_UNSUPPORTED,
    EXC_ON_DEMAND_UNREACHABLE,
    EXC_PAN_TILT_NOT_APPLIED,
    EXC_PAN_TILT_UNSUPPORTED,
    EXC_PRESET_DEFAULT_UNSUPPORTED,
    EXC_PRESET_DELETE_UNSUPPORTED,
    EXC_PRESET_IMAGE_INVALID,
    EXC_PRESET_IMAGE_UNSUPPORTED,
    EXC_PRESET_NOT_DELETED,
    EXC_PRESET_NOT_SAVED,
    EXC_PRESET_NOT_SET,
    EXC_PRESET_SAVE_UNSUPPORTED,
    EXC_PRESET_SAVED_NOT_DEFAULT,
    EXC_PRESET_SLOT_UNKNOWN,
    EXC_PRESETS_FULL,
    EXC_PRESETS_UNSUPPORTED,
    EXC_PTZ_COMMAND_NOT_HANDLED,
    EXC_RECORDING_FAILED,
    EXC_RECORDING_IN_PROGRESS,
    EXC_RECORDING_NEEDS_HISTORY,
    EXC_RECORDING_NOT_RUNNING,
    EXC_RECORDING_STOPPED_EMPTY,
    EXC_RECORDING_UNSUPPORTED,
    EXC_SECURITY_MODE_NOT_SETTABLE,
    EXC_SESSION_REPLACED_SEE_REPAIRS,
    EXC_SETTING_COMMAND_UNSUPPORTED,
    EXC_SETTING_DEVICE_UNAVAILABLE,
    EXC_SETTING_NOT_APPLIED,
    EXC_SETTING_REJECTED,
    EXC_SETTING_UNCONFIRMED,
    EXC_SETTING_VALUE_INVALID,
    EXC_SETTING_VALUE_UNKNOWN,
    EXC_SIREN_ACCOUNT_REJECTED,
    EXC_SIREN_DURATION_INVALID,
    EXC_SIREN_NOT_CONFIRMED,
    EXC_SIREN_REJECTED,
    EXC_SIREN_REPEAT_ACTIVE,
    EXC_SIREN_REPEAT_DURATION_INVALID,
    EXC_SIREN_UNSUPPORTED,
    EXC_STATION_KEY_REJECTED,
    EXC_STATION_KEY_UNUSABLE,
    EXC_STATION_UNREACHABLE,
    EXC_ZOOM_FIXED_LENS_VIEW,
    EXC_ZOOM_NEEDS_SINGLE_VIEW,
    EXC_ZOOM_OUT_OF_RANGE,
    EXC_ZOOM_UNSUPPORTED,
    FIREWALL_DOCS_URL,
    ISSUE_ACCOUNT_ID_MISMATCH,
    ISSUE_CIPHER_KEY_MISSING,
    ISSUE_CIPHER_UNAVAILABLE,
    ISSUE_CONNECTION_UNSUPPORTED,
    ISSUE_COUNTRY_SIGN_IN,
    ISSUE_COUNTRY_WAITING,
    ISSUE_CREDENTIALS_REFRESHED,
    ISSUE_CREDENTIALS_REFRESHED_LOGIN,
    ISSUE_DEVICE_SERIAL_UNSUPPORTED,
    ISSUE_KEY_REJECTED,
    ISSUE_KEY_UNUSABLE,
    ISSUE_LAN_REPLY_BLOCKED,
    ISSUE_LOGIN_BUDGET,
    ISSUE_LOGIN_LIMITED,
    ISSUE_LOGIN_LIMITED_NO_WAIT,
    ISSUE_MEDIA_NOT_PERSISTENT,
    ISSUE_MODE_HOLDS_DETECTIONS,
    ISSUE_MODE_HOLDS_DETECTIONS_NOWHERE,
    ISSUE_NO_DEVICES,
    ISSUE_PENDING_INVITES,
    ISSUE_PICTURES_VIDEO_ENCRYPTED,
    ISSUE_PUSH_NEEDED,
    ISSUE_PUSH_NOT_RUNNING,
    ISSUE_RECORDINGS_PIN_PROTECTED,
    ISSUE_SESSION_REFUSED,
    ISSUE_SESSION_REPLACED,
    ISSUE_STATION_P2P_ID_UNSUPPORTED,
    ISSUE_STATION_WEBRTC_ONLY,
    ISSUE_STATION_WEBRTC_OPTION,
    ISSUE_STATION_WEBRTC_UNAVAILABLE,
    ISSUE_VARIANT_RESET,
    MEDIA_DOCS_URL,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .coordinator import StationCoordinator

_LOGGER = logging.getLogger(__name__)

# Per entry id: the timer that withdraws the login-limited issue when its wait is over.
_LOGIN_LIMITED_EXPIRY: HassKey[dict[str, CALLBACK_TYPE]] = HassKey(f"{DOMAIN}_login_limited_expiry")


@dataclass(slots=True)
class _SignInForm:
    """A sign-in dialog showing its password form: nothing was sent, so ending it costs
    nothing. ``opened_by`` is the issue key of the repair whose fix opened it."""

    entry_id: str
    scope: str | None
    opened_by: str | None
    reconfigure: bool
    ends_with_repair: bool


# Per flow id.
_SIGN_IN_FORMS: HassKey[dict[str, _SignInForm]] = HassKey(f"{DOMAIN}_sign_in_forms")


def update_failed(err: EufySecurityError) -> UpdateFailed:
    """A failed station poll; every library error, cloud errors included.

    A credential problem reaches the user through the library's own event, not as a
    second reauth path from the poll. The message is the error type and the library's
    own message, which carries no secret; no serial is added.
    """
    return UpdateFailed(f"{type(err).__name__}: {err}")


def connection_lost(event: ConnectionChanged) -> UpdateFailed:
    """A station session that went down, or did not come up.

    Handed to ``async_set_update_error``, which logs it once per outage. The message
    names the cause and the error type only: never the serial, and not the error's
    own text either, since that is logged by the library already.
    """
    cause = event.cause.value if event.cause is not None else "unknown"
    error = type(event.error).__name__ if event.error is not None else "no error"
    return UpdateFailed(f"station connection lost ({cause}): {error}")


def station_not_up(error: BaseException) -> UpdateFailed:
    """A station that did not come up at setup.

    Kept as the coordinator's last exception and never logged: setup's one WARNING
    already named the station by its redacted serial. The message names the error
    type only.
    """
    return UpdateFailed(f"station did not come up: {type(error).__name__}")


def connection_lost_at_setup() -> UpdateFailed:
    """A station that came up at setup but whose session was down by the end of it.

    Its ``ConnectionChanged(False)`` arrived before setup followed availability, so
    the event itself is gone; the message says what happened and names nothing else.
    """
    return UpdateFailed("station connection lost during setup")


def no_station_started(count: int) -> ConfigEntryNotReady:
    """None of the account's local stations came up on its first-ever setup.

    Home Assistant retries the setup, which builds from the warm cache. The
    message holds only the count.
    """
    return ConfigEntryNotReady(f"none of the account's {count} stations came up")


def cache_unavailable(err: EufySecurityError) -> ConfigEntryNotReady:
    """No cached device list, and the cloud cannot supply one right now.

    Raised only when ``async_discover`` fails, which on a warm cache it does not:
    a degraded login alone never makes the entry not ready. The message is the
    translation only.
    """
    return ConfigEntryNotReady(translation_domain=DOMAIN, translation_key=EXC_CACHE_UNAVAILABLE)


def auth_failed(err: AuthenticationError) -> ConfigEntryAuthFailed:
    """Setup met a password eufy rejected, or no password to sign in with.

    Home Assistant starts the reauth flow from this exception.
    The library has already dropped a rejected password,
    so nothing signs in again until the user types a new one. The message is the
    translation only: it never carries the password, a serial or the library's
    own text.
    """
    return ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key=EXC_AUTH_FAILED)


def is_session_replaced_failure(err: BaseException) -> bool:
    """Did this command or capture fail because another client ended the eufy session?

    Yes when ``err`` or any link of its ``__cause__`` chain is a
    ``SessionReplacedError``, on any station: the write reconnected and eufy refused
    the ended session when the key or owner id was fetched again. That includes an
    on-demand camera whose wake needs a device session key while the latch is set:
    the library fails that connect at once with ``SessionReplacedError``.
    """
    cause: BaseException | None = err
    while cause is not None:
        if isinstance(cause, SessionReplacedError):
            return True
        cause = cause.__cause__
    return False


def failure_reason(err: BaseException) -> str:
    """What a DEBUG outcome line says failed: the error type, and the session when it is the cause.

    The type name alone when the failure is the station's or the cloud's own; with
    :func:`is_session_replaced_failure` true, the type name followed by a clause that
    names the eufy session as replaced, points at Repairs and says the camera could
    not be woken for it. For DEBUG lines only: never the
    library's message text, never a serial.
    """
    name = type(err).__name__
    if is_session_replaced_failure(err):
        return (
            f"{name}; another client ended the eufy session, so the camera could not be "
            "woken; see Settings > System > Repairs"
        )
    return name


# The messages that name the station whose answer they report.
_STATION_NAMED_KEYS: Final = frozenset(
    {
        EXC_ACCOUNT_REJECTED,
        EXC_GUARD_MODE_COMMAND_UNSUPPORTED,
        EXC_GUARD_MODE_NOT_APPLIED,
        EXC_GUARD_MODE_NOT_SUPPORTED,
        EXC_GUARD_MODE_REJECTED,
        EXC_SETTING_COMMAND_UNSUPPORTED,
        EXC_SETTING_NOT_APPLIED,
        EXC_SETTING_REJECTED,
        EXC_SETTING_VALUE_UNKNOWN,
    }
)


def _command_key(err: CommandError, not_applied: str, unsupported: str, rejected: str) -> str:
    """The key of a station's answer: acknowledged and not acted on (usually an owner id
    it does not hold), refused for the account (-104), "not supported by this device"
    (-108, -103), or any other refusal."""
    if isinstance(err, CommandNotAppliedError):
        return not_applied
    if isinstance(err, AccountRejectedError):
        return EXC_ACCOUNT_REJECTED
    if isinstance(err, CommandUnsupportedError):
        return unsupported
    return rejected


def connection_unsupported(station_name: str) -> HomeAssistantError:
    """A command that never reached ``station_name``: its handshake reply has a form the
    library does not read (``UnsupportedConnInitError``), so nothing was sent and no retry
    helps; the station's repair says so. The one placeholder is ``station``."""
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=EXC_CONNECTION_UNSUPPORTED,
        translation_placeholders={"station": station_name},
    )


def station_connection_unsupported(coordinator: StationCoordinator) -> HomeAssistantError:
    """:func:`connection_unsupported` naming the coordinator's station
    (:func:`station_display_name`). ``UnsupportedConnInitError`` is also an
    ``UnsupportedError``: a caller maps it before any ``UnsupportedError`` refusal."""
    return connection_unsupported(station_display_name(coordinator))


def arm_failed(
    err: EufySecurityError,
    target: GuardMode,
    *,
    station_name: str,
    on_demand: bool = False,
) -> HomeAssistantError:
    """An arm or disarm the station did not apply, or could not receive.

    Checked in this order, because the classes nest:

    - ``UnsupportedConnInitError`` (a ``HandshakeError`` and an ``UnsupportedError``):
      the station's handshake reply has a form the library does not read;
      :func:`connection_unsupported`.
    - :func:`is_session_replaced_failure`: another client's login ended the eufy
      session; ``session_replaced_see_repairs`` points at the account's repair.
    - ``CameraWakeError`` (also a ``CommandError``): the station answered but could
      not wake the camera; the message says the camera may be asleep.
    - ``CommandError``: the station was reached and did not apply the mode. Acknowledged
      and never acted on (``CommandNotAppliedError``, usually an owner id it does not
      hold), refused for the account it was sent under (``AccountRejectedError``, -104:
      ``account_rejected``), answered "not supported" (``CommandUnsupportedError``, -108
      or -103), or answered with another error (``CommandRejectedError``). The first two
      carry the sharing hint.
    - ``UnsupportedError`` (any other): the library refused before sending, a station
      model whose guard mode it does not set.
    - ``KeyRejectedError``: the write reconnected and the station rejected even its
      re-fetched key; the station's key-rejected repair is the remedy.
    - ``CipherUnusableError``: eufy serves no key the station's connection method can
      use; the station's key-unusable repair explains it.
    - ``CloudError``: the reconnect needed the key or owner id fetched again and eufy
      was down or refused. Nothing here signs in.
    - Anything else (``CommunicationError``, or a ``ProtocolError`` met while the
      session came back up): the station could not be reached. With ``on_demand``
      (a battery camera or lock without a HomeBase) the message says the device may
      be asleep: a wake takes about ten seconds and may fail.

    Placeholders: ``target``, the requested mode's lower-case name, and, for the
    station's own answers and refusals, ``station``, ``station_name`` (the station's
    eufy name: a standalone camera's own); no serial and no library text. The messages
    without ``station`` are shared with :func:`setting_write_failed`.
    """
    if isinstance(err, UnsupportedConnInitError):
        return connection_unsupported(station_name)
    if is_session_replaced_failure(err):
        key = EXC_SESSION_REPLACED_SEE_REPAIRS
    elif isinstance(err, CameraWakeError):
        key = EXC_ON_DEMAND_UNREACHABLE
    elif isinstance(err, CommandError):
        key = _command_key(
            err,
            EXC_GUARD_MODE_NOT_APPLIED,
            EXC_GUARD_MODE_COMMAND_UNSUPPORTED,
            EXC_GUARD_MODE_REJECTED,
        )
    elif isinstance(err, UnsupportedError):
        key = EXC_GUARD_MODE_NOT_SUPPORTED
    elif isinstance(err, KeyRejectedError):
        key = EXC_STATION_KEY_REJECTED
    elif isinstance(err, CipherUnusableError):
        key = EXC_STATION_KEY_UNUSABLE
    elif isinstance(err, CloudError):
        key = EXC_CLOUD_UNAVAILABLE
    else:
        key = EXC_ON_DEMAND_UNREACHABLE if on_demand else EXC_STATION_UNREACHABLE
    placeholders = {"target": target.name.lower()}
    if key in _STATION_NAMED_KEYS:
        placeholders["station"] = station_name
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key=key, translation_placeholders=placeholders
    )


def setting_write_failed(
    err: EufySecurityError,
    target: str,
    *,
    station_name: str,
    station_target: str | None = None,
    on_demand: bool = False,
) -> HomeAssistantError:
    """A setting write the station did not apply, or could not receive.

    The outcomes and order of :func:`arm_failed`, except that a ``CommandError`` (the
    station did not apply the value, answered "not supported", or refused) has keys of
    its own: "the change was not applied" is not "the alarm was not armed". One of them,
    ``CurrentValueUnknownError``, is raised before anything is sent: the write changes one
    part of a value and the current value is not known.

    ``target`` is the entity's translated name, or its catalog key when it has none.
    The station's own answers add ``station`` (``station_name``) and name the target
    as ``station_target`` (:func:`station_named_target`; ``target`` when None). Never
    a serial, an owner account id or the library's text.
    A plain ``UnsupportedError`` does not arrive here: the caller maps it to
    :func:`setting_device_unavailable`, or lets a catalog-shape programming error
    propagate.
    """
    if isinstance(err, UnsupportedConnInitError):
        return connection_unsupported(station_name)
    if is_session_replaced_failure(err):
        key = EXC_SESSION_REPLACED_SEE_REPAIRS
    elif isinstance(err, CameraWakeError):
        key = EXC_ON_DEMAND_UNREACHABLE
    elif isinstance(err, CurrentValueUnknownError):
        key = EXC_SETTING_VALUE_UNKNOWN
    elif isinstance(err, CommandError):
        key = _command_key(
            err, EXC_SETTING_NOT_APPLIED, EXC_SETTING_COMMAND_UNSUPPORTED, EXC_SETTING_REJECTED
        )
    elif isinstance(err, KeyRejectedError):
        key = EXC_STATION_KEY_REJECTED
    elif isinstance(err, CipherUnusableError):
        key = EXC_STATION_KEY_UNUSABLE
    elif isinstance(err, CloudError):
        key = EXC_CLOUD_UNAVAILABLE
    else:
        key = EXC_ON_DEMAND_UNREACHABLE if on_demand else EXC_STATION_UNREACHABLE
    placeholders = {"target": target}
    if key in _STATION_NAMED_KEYS:
        placeholders["station"] = station_name
        if station_target is not None:
            placeholders["target"] = station_target
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key=key, translation_placeholders=placeholders
    )


def setting_device_unavailable(target: str) -> HomeAssistantError:
    """A setting write for a device the station cannot address right now; nothing sent.

    ``Station.channel_for`` raises ``UnsupportedError`` when eufy's latest device list
    does not pair the device to this station (until the reload it schedules) or its
    cloud record names no channel; a write to a channel its command cannot carry raises
    ``DeviceChannelError``. The device keeps its entities (the catalog
    resolves them from the serial), so a user can press one of its controls and gets
    this sentence, not a traceback. ``target`` is the entity's translated name, never
    a serial; the library's message is kept only as the cause.
    """
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=EXC_SETTING_DEVICE_UNAVAILABLE,
        translation_placeholders={"target": target},
    )


def setting_write_unconfirmed(target: str) -> HomeAssistantError:
    """A setting write that got no answer in time; it may still apply.

    The entity shows unknown until the next state, which shows whether it did.
    ``target`` is the entity's name, never a serial.
    """
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=EXC_SETTING_UNCONFIRMED,
        translation_placeholders={"target": target},
    )


def setting_value_invalid(target: str) -> ServiceValidationError:
    """A setting value the library refused with ``ValueError``; nothing sent.

    Home Assistant checks a number's range but not its step, and a string only
    against its length and pattern; the library's ``Setting.validate`` checks the
    rest. ``target`` is the entity's name, never a serial; no library text.
    """
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=EXC_SETTING_VALUE_INVALID,
        translation_placeholders={"target": target},
    )


def chime_limit(target: str, limit: int) -> ServiceValidationError:
    """A MiniBase Chime switched on while its doorbell has ``limit`` chimes on, the most it
    takes (the library's ``ChimeLimitError``, raised after a fresh read); nothing written.
    ``target`` is the switch's name, never a serial.
    """
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=EXC_CHIME_LIMIT,
        translation_placeholders={"target": target, "limit": str(limit)},
    )


def light_control_off(target: str, setting: str) -> ServiceValidationError:
    """A lamp turned on or off while ``setting``, which enables its control, reads off; the
    eufy app disables the lamp's control then. Nothing sent. ``target`` is the light's
    name, ``setting`` the enabling setting's; never a serial.
    """
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=EXC_LIGHT_CONTROL_OFF,
        translation_placeholders={"target": target, "setting": setting},
    )


def siren_failed(
    err: EufySecurityError,
    target: str,
    *,
    station_name: str = "",
    station_target: str | None = None,
    on_demand: bool = False,
) -> HomeAssistantError:
    """A siren start or stop the device did not confirm, refused, or could not receive.

    The order of :func:`arm_failed`, with the siren's own keys where the device
    answered:

    - ``UnsupportedConnInitError``: :func:`connection_unsupported`.
    - :func:`is_session_replaced_failure`: ``session_replaced_see_repairs``.
    - ``CameraWakeError``: the station could not wake the camera.
    - ``CommandNotAppliedError``: acknowledged, never confirmed; the siren may or may
      not have changed.
    - ``AccountRejectedError`` (-104): the station does not accept this account.
    - ``CommandError`` (any other, a -108 ``CommandUnsupportedError`` included): the
      device answered with an error.
    - ``UnsupportedError``: refused before sending (the alarm is not offered here, or the
      device is not paired to this station).
    - ``KeyRejectedError``, ``CipherUnusableError``, ``CloudError``: the station's key
      repairs or the cloud, as for a setting write.
    - Anything else (``DeviceTimeoutError``, ``CommunicationError``): the station did not
      answer; with ``on_demand`` the device may be asleep.

    Placeholders: ``target``, the entity's name, never a serial or library text; and
    for the account refusal ``station`` (``station_name``), with the target named as
    ``station_target`` (:func:`station_named_target`; ``target`` when None).
    """
    if isinstance(err, UnsupportedConnInitError):
        return connection_unsupported(station_name)
    if is_session_replaced_failure(err):
        key = EXC_SESSION_REPLACED_SEE_REPAIRS
    elif isinstance(err, CameraWakeError):
        key = EXC_ON_DEMAND_UNREACHABLE
    elif isinstance(err, CommandNotAppliedError):
        key = EXC_SIREN_NOT_CONFIRMED
    elif isinstance(err, AccountRejectedError):
        key = EXC_SIREN_ACCOUNT_REJECTED
    elif isinstance(err, CommandError):
        key = EXC_SIREN_REJECTED
    elif isinstance(err, UnsupportedError):
        key = EXC_SIREN_UNSUPPORTED
    elif isinstance(err, KeyRejectedError):
        key = EXC_STATION_KEY_REJECTED
    elif isinstance(err, CipherUnusableError):
        key = EXC_STATION_KEY_UNUSABLE
    elif isinstance(err, CloudError):
        key = EXC_CLOUD_UNAVAILABLE
    else:
        key = EXC_ON_DEMAND_UNREACHABLE if on_demand else EXC_STATION_UNREACHABLE
    placeholders = {"target": target}
    if key == EXC_SIREN_ACCOUNT_REJECTED:
        placeholders["station"] = station_name
        if station_target is not None:
            placeholders["target"] = station_target
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders,
    )


def lock_not_writable(reason: str | None) -> ServiceValidationError:
    """A lock or unlock of a lock the library cannot send to; nothing was sent. The
    placeholder is the library's ``LockControl.reason``, a text it words for a UI."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=EXC_LOCK_NOT_WRITABLE,
        translation_placeholders={"reason": reason or "unknown"},
    )


def lock_command_waiting() -> ServiceValidationError:
    """A lock or unlock while a command of that lock still waits for its report; nothing
    was sent."""
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=EXC_LOCK_COMMAND_WAITING
    )


def lock_command_cancelled() -> HomeAssistantError:
    """A lock command the entry's unload ended before the lock reported."""
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=EXC_LOCK_COMMAND_CANCELLED)


def lock_failed(
    hass: HomeAssistant,
    entry: ConfigEntry[Any],
    err: EufySecurityError | ValueError,
    *,
    station_name: str,
    station_target: str,
) -> HomeAssistantError:
    """A lock or unlock that ended with the library's ``err``, one key per error class.

    Checked in this order, because the classes nest:

    - ``UnsupportedConnInitError``: :func:`connection_unsupported`, naming
      ``station_name``.
    - :func:`is_session_replaced_failure`: another client's login ended the eufy session;
      the message points at the account's repair.
    - ``CameraWakeError`` (also a ``CommandError``): the station answered but could not wake
      the lock's device; not reached, as below.
    - ``CommandError``: the station's or the lock's answer to a command that was sent.
      ``LockNotMovedError`` (placeholder ``state``, the library's state name),
      ``AccountRejectedError`` (-104: the shared ``account_rejected`` sharing hint, naming
      ``station_name`` and ``station_target``), any other ``CommandRejectedError``
      (placeholder ``code``; ``CommandUnsupportedError`` is also an ``UnsupportedError``
      but was sent), any other a generic failure.
    - Refused before sending (a ``ServiceValidationError``): ``GuestAccessError``,
      ``MqttAccountRequiredError``, ``ServedByOtherAccountError`` (:func:`lock_served_elsewhere`),
      any other ``UnsupportedError``, ``DeviceBusyError``.
    - ``KeyRejectedError`` and ``CipherUnusableError``: the station's key repairs.
    - ``CloudError`` (the lock's public key, the MQTT certificate, a sign-in): routed
      through :func:`route_cloud_error` (reauth, or the account's repair issue).
    - ``DeviceTimeoutError`` (a wait, or the cap on the whole call); any other
      ``CommunicationError`` (also an MQTT lock while its connection is not up, nothing
      sent) or ``HandshakeError``: the lock or the way to it was not reached. Anything
      else, a ``ValueError`` of a command the library cannot build included: a generic
      failure.

    A cloud error is routed for a session replaced too. Never the library's message text,
    never a serial.
    """
    if isinstance(err, CloudError):
        route_cloud_error(hass, entry, err)
    if isinstance(err, UnsupportedConnInitError):
        return connection_unsupported(station_name)
    placeholders: dict[str, str] = {}
    if is_session_replaced_failure(err):
        key = EXC_LOCK_SESSION_REPLACED
    elif isinstance(err, CameraWakeError):
        key = EXC_LOCK_UNREACHABLE
    elif isinstance(err, CommandError):
        if isinstance(err, LockNotMovedError):
            key = EXC_LOCK_NOT_MOVED
            placeholders["state"] = str(err.state)
        elif isinstance(err, AccountRejectedError):
            key = EXC_ACCOUNT_REJECTED
            placeholders.update(station=station_name, target=station_target)
        elif isinstance(err, CommandRejectedError):
            key = EXC_LOCK_COMMAND_REJECTED
            placeholders["code"] = str(err.code)
        else:
            key = EXC_LOCK_COMMAND_FAILED
    else:
        refused: str | None = None
        if isinstance(err, ServedByOtherAccountError):
            return lock_served_elsewhere(hass, err.account)
        if isinstance(err, GuestAccessError):
            refused = EXC_LOCK_GUEST
        elif isinstance(err, MqttAccountRequiredError):
            refused = EXC_LOCK_MQTT_REQUIRED
        elif isinstance(err, UnsupportedError):
            refused = EXC_LOCK_UNSUPPORTED
        elif isinstance(err, DeviceBusyError):
            refused = EXC_LOCK_DEVICE_BUSY
        if refused is not None:
            return ServiceValidationError(translation_domain=DOMAIN, translation_key=refused)
        if isinstance(err, KeyRejectedError):
            key = EXC_LOCK_KEY_REJECTED
        elif isinstance(err, CipherUnusableError):
            key = EXC_LOCK_KEY_UNUSABLE
        elif isinstance(err, CloudError):
            key = EXC_LOCK_CLOUD_UNAVAILABLE
        elif isinstance(err, DeviceTimeoutError):
            key = EXC_LOCK_TIMEOUT
        elif isinstance(err, (CommunicationError, HandshakeError)):
            key = EXC_LOCK_UNREACHABLE
        else:
            key = EXC_LOCK_COMMAND_FAILED
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders or None,
    )


def lock_served_elsewhere(hass: HomeAssistant, account: str | None) -> ServiceValidationError:
    """A lock or unlock of a lock another entry's eufy account serves; nothing was sent.
    ``account`` is the serving account as the library's claims name it, the unique id of
    that entry, which the message names by its title; None while no account holds the
    lock (this entry reloads and takes it then)."""
    if account is None:
        return ServiceValidationError(
            translation_domain=DOMAIN, translation_key=EXC_LOCK_SERVED_BY_NO_ACCOUNT
        )
    serving = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, account)
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=EXC_LOCK_SERVED_BY_OTHER_ACCOUNT,
        translation_placeholders={"account": serving.title if serving is not None else account},
    )


def garage_door_position_unknown() -> ServiceValidationError:
    """An open or close of a garage door whose position is unknown: open and close cannot
    be told apart, so nothing was sent."""
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=EXC_GARAGE_DOOR_POSITION_UNKNOWN
    )


def garage_door_moving() -> ServiceValidationError:
    """An open or close of a garage door whose other command still waits for its report;
    nothing was sent."""
    return ServiceValidationError(translation_domain=DOMAIN, translation_key=EXC_GARAGE_DOOR_MOVING)


def garage_other_door_moving() -> ServiceValidationError:
    """An open or close of a garage door while a command of the other door on its camera
    still waits for its report (the camera takes one at a time); nothing was sent."""
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=EXC_GARAGE_OTHER_DOOR_MOVING
    )


def siren_duration_invalid(longest: int) -> ServiceValidationError:
    """A HomeBase siren duration above the longest the library sends (``longest`` s);
    nothing sent. The placeholder is that length only."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=EXC_SIREN_DURATION_INVALID,
        translation_placeholders={"max": str(longest)},
    )


def siren_repeat_duration_invalid(target: str, longest: int) -> ServiceValidationError:
    """A repeated alarm test duration outside 1 to ``longest`` s; nothing sent.
    ``target`` is the entity's shown name."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=EXC_SIREN_REPEAT_DURATION_INVALID,
        translation_placeholders={"target": target, "max": str(longest)},
    )


def siren_repeat_active(target: str) -> HomeAssistantError:
    """A repeated alarm test refused because another one runs on the same station;
    nothing sent. ``target`` is the entity's shown name, the only placeholder."""
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=EXC_SIREN_REPEAT_ACTIVE,
        translation_placeholders={"target": target},
    )


def security_mode_not_settable(mode: str) -> ServiceValidationError:
    """A security mode the select shows but does not set (Off where the station does not
    offer it, as the eufy app does not either; Geofencing; an unknown code); nothing sent.

    ``mode`` is the option's name, the only placeholder.
    """
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=EXC_SECURITY_MODE_NOT_SETTABLE,
        translation_placeholders={"mode": mode},
    )


def flow_error_key(err: EufySecurityError) -> str:
    """The config-flow form error for a library error met while signing in.

    Checked most specific first, because the classes nest:
    ``LoginChallengeError``, ``LoginRefusedError`` (a ``SessionRejectedError``: eufy refused
    the sign-in itself), ``SessionRejectedError`` and ``LoginVerificationError`` (eufy
    refused the code answer) are ``AuthenticationError`` but the password was not
    rejected, and ``LoginLimitedError`` and ``RefreshCooldownError``
    are both ``RateLimitedError``; the library's own limit of sign-ins (``origin``
    ``"budget"``) is told apart from eufy's. Everything else, transport and station errors
    included, means eufy could not be reached or could not finish: that key is the
    catch-all, so the error's type and message are logged at WARNING (the form text
    cannot say which). A two-step code or captcha challenge gets its own step in the
    flow; this key is for a challenge kind without one.
    """
    if isinstance(err, LoginChallengeError):
        return ERROR_LOGIN_CHALLENGE
    if isinstance(err, LoginRefusedError):
        return ERROR_LOGIN_REFUSED
    if isinstance(err, SessionRejectedError):
        return ERROR_SESSION_REJECTED
    if isinstance(err, LoginVerificationError):
        return ERROR_VERIFICATION_REFUSED
    if isinstance(err, AuthenticationError):
        return ERROR_INVALID_AUTH
    if isinstance(err, RateLimitedError):
        return ERROR_SIGN_INS_SPENT if err.origin == "budget" else ERROR_LOGIN_LIMITED
    if isinstance(err, SessionReplacedError):
        return ERROR_SESSION_REPLACED
    _LOGGER.warning("eufy sign-in did not complete: %s: %s", type(err).__name__, err)
    return ERROR_CANNOT_CONNECT


# ── repair issues ────────────────────────────────────────────────────────────

# Each issue's row in docs/troubleshooting.md § Repair issues, by its ``id`` anchor; a
# row covering several issues has one anchor, named for its first.
REPAIR_DOCS_ANCHORS: Final[dict[str, str]] = {
    ISSUE_SESSION_REPLACED: "repair-session-replaced",
    ISSUE_SESSION_REFUSED: "repair-session-refused",
    ISSUE_COUNTRY_WAITING: "repair-country-waiting",
    ISSUE_COUNTRY_SIGN_IN: "repair-country-waiting",
    ISSUE_LOGIN_LIMITED: "repair-login-limited",
    ISSUE_LOGIN_LIMITED_NO_WAIT: "repair-login-limited",
    ISSUE_LOGIN_BUDGET: "repair-login-budget",
    ISSUE_KEY_REJECTED: "repair-key-rejected",
    ISSUE_CREDENTIALS_REFRESHED: "repair-credentials-refreshed",
    ISSUE_CREDENTIALS_REFRESHED_LOGIN: "repair-credentials-refreshed",
    ISSUE_ACCOUNT_ID_MISMATCH: "repair-account-id-mismatch",
    ISSUE_CIPHER_UNAVAILABLE: "repair-cipher-unavailable",
    ISSUE_CIPHER_KEY_MISSING: "repair-cipher-key-missing",
    ISSUE_KEY_UNUSABLE: "repair-key-unusable",
    ISSUE_CONNECTION_UNSUPPORTED: "repair-connection-unsupported",
    ISSUE_NO_DEVICES: "repair-no-devices",
    ISSUE_PENDING_INVITES: "repair-pending-invites",
    ISSUE_STATION_P2P_ID_UNSUPPORTED: "repair-station-p2p-id-unsupported",
    ISSUE_STATION_WEBRTC_ONLY: "repair-station-webrtc-only",
    ISSUE_STATION_WEBRTC_OPTION: "repair-station-webrtc-option",
    ISSUE_STATION_WEBRTC_UNAVAILABLE: "repair-station-webrtc-unavailable",
    ISSUE_DEVICE_SERIAL_UNSUPPORTED: "repair-device-serial-unsupported",
    ISSUE_VARIANT_RESET: "repair-variant-reset",
    ISSUE_MEDIA_NOT_PERSISTENT: "repair-media-not-persistent",
    ISSUE_PUSH_NEEDED: "repair-push-needed",
    ISSUE_MODE_HOLDS_DETECTIONS: "repair-mode-holds-detections",
    ISSUE_MODE_HOLDS_DETECTIONS_NOWHERE: "repair-mode-holds-detections",
    ISSUE_LAN_REPLY_BLOCKED: "repair-lan-reply-blocked",
    ISSUE_RECORDINGS_PIN_PROTECTED: "repair-recordings-pin-protected",
    ISSUE_PICTURES_VIDEO_ENCRYPTED: "repair-pictures-video-encrypted",
    ISSUE_PUSH_NOT_RUNNING: "repair-push-not-running",
}


def repair_docs_url(anchor: str) -> str:
    """The URL of the row in docs/troubleshooting.md whose ``id`` is ``anchor``."""
    return f"{DOCS_URL}troubleshooting.md#{anchor}"


def issue_docs_url(translation_key: str) -> str:
    """An issue's learn-more URL: its troubleshooting row, by translation key."""
    return repair_docs_url(REPAIR_DOCS_ANCHORS[translation_key])


def session_replaced_issue_id(entry_id: str) -> str:
    """The account's session-replaced issue: one per entry."""
    return f"{ISSUE_SESSION_REPLACED}_{entry_id}"


def session_refused_issue_id(entry_id: str) -> str:
    """The account's session-refused issue: one per entry."""
    return f"{ISSUE_SESSION_REFUSED}_{entry_id}"


def login_limited_issue_id(entry_id: str) -> str:
    """The account's login-limited issue, with or without a known wait: one per entry."""
    return f"{ISSUE_LOGIN_LIMITED}_{entry_id}"


def key_rejected_issue_id(entry_id: str, device_id: str) -> str:
    """A station's key-rejected issue, by its device-registry id, never its serial."""
    return f"{ISSUE_KEY_REJECTED}_{entry_id}_{device_id}"


def account_label(entry: ConfigEntry[Any]) -> str:
    """How repair text names the account: the entry title, never an e-mail address.

    The config flow titles an entry with its e-mail address, and repair text is
    shown in the UI and exported with diagnostics. A title that is (or holds) an
    address is shown in the library's redacted form; a title the user renamed is
    shown as it is.
    """
    title = entry.title
    email = str(entry.data.get(CONF_EMAIL, ""))
    if "@" in title or (email and title.strip().lower() == email.strip().lower()):
        return redact(title)
    return title


def media_not_persistent_issue_id(entry_id: str) -> str:
    """The id of an entry's issue for an event history the container does not keep."""
    return f"{ISSUE_MEDIA_NOT_PERSISTENT}_{entry_id}"


def sync_media_not_persistent_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], path: str | None
) -> None:
    """Show the issue naming ``path`` when it is not kept; ``None`` withdraws it."""
    issue_id = media_not_persistent_issue_id(entry.entry_id)
    if path is None:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_MEDIA_NOT_PERSISTENT,
        translation_placeholders={"path": path},
        learn_more_url=MEDIA_DOCS_URL,
    )


def raise_session_replaced_issue(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    """The account's fixable session-replaced issue.

    Idempotent: ``async_create_issue`` updates an issue that exists. Raised from a
    ``SessionReplacedError`` met at setup and from setup's check of the library's
    persisted latch alike, so a latched store always shows its
    issue whatever path the login took. It logs in nowhere: the issue's fix and
    Reconfigure are the user's two deliberate paths to a new session. The session-refused
    issue goes: the session it was about is gone.
    """
    clear_session_refused_issue(hass, entry)
    ir.async_create_issue(
        hass,
        DOMAIN,
        session_replaced_issue_id(entry.entry_id),
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_SESSION_REPLACED,
        translation_placeholders={"account": account_label(entry)},
        learn_more_url=issue_docs_url(ISSUE_SESSION_REPLACED),
    )


def is_session_refusal(err: BaseException) -> TypeGuard[SessionRejectedError]:
    """Whether eufy refused a session the library keeps, not the sign-in itself
    (``LoginRefusedError``, a subclass, which leaves none)."""
    return isinstance(err, SessionRejectedError) and not isinstance(err, LoginRefusedError)


def session_refused_scope(hass: HomeAssistant, entry_id: str) -> str | None:
    """The login scope the account's session-refused issue is about; None without an issue,
    or when the error named none."""
    issue = ir.async_get(hass).async_get_issue(DOMAIN, session_refused_issue_id(entry_id))
    scope = (issue.data or {}).get("scope") if issue is not None else None
    return scope if isinstance(scope, str) else None


def same_sign_in(scope: str | None, other: str | None) -> bool:
    """Whether a sign-in to ``scope`` is one to ``other``. Without a scope, or with a region
    as scope, it goes to the login country."""
    return scope == other or not (_extra_country(scope) or _extra_country(other))


def _extra_country(scope: str | None) -> str | None:
    """The country a scope names itself (``eu:CH``); None for the login country's."""
    return None if scope is None else scope_country(scope)


def sync_session_refused_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], err: SessionRejectedError
) -> None:
    """The account's fixable session-refused issue, for a kept session eufy refuses.

    Raised only when the library makes no sign-in of its own (``next_login_in`` None: the
    session's sign-in needed an e-mailed code), so only the user can end it; withdrawn when
    it does make one for the same country. The issue holds the newest error's login scope, for
    the sign-in its fix opens. Logs one WARNING when the issue appears, none while it stays.
    Signs in nowhere. :func:`session_list_fetched` withdraws it once eufy accepts the session,
    :func:`signed_in` after a sign-in to that country.
    """
    if err.next_login_in is not None:
        _end_session_refused(hass, entry, lambda scope: same_sign_in(scope, err.scope))
        _LOGGER.debug("eufy refuses the kept session; the library signs in again later")
        return
    issue_id = session_refused_issue_id(entry.entry_id)
    shown = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    if shown is None or not shown.active:
        _LOGGER.warning(
            "eufy refuses the session of the last sign-in, and Home Assistant does not sign in "
            "again by itself, since each sign-in e-mails a code; see Settings > System > Repairs"
        )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,  # hidden while the entry is disabled
        data={"entry_id": entry.entry_id, "scope": err.scope},
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_SESSION_REFUSED,
        translation_placeholders={"account": account_label(entry)},
        learn_more_url=issue_docs_url(ISSUE_SESSION_REFUSED),
    )


def clear_session_refused_issue(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    """The issue goes whatever its country (another request to sign in replaces it, or the
    entry goes), and an open sign-in dialog stays."""
    for form in hass.data.get(_SIGN_IN_FORMS, {}).values():
        if form.entry_id == entry.entry_id:
            form.ends_with_repair = False
    ir.async_delete_issue(hass, DOMAIN, session_refused_issue_id(entry.entry_id))


def signed_in(hass: HomeAssistant, entry: ConfigEntry[Any], scope: str | None) -> None:
    """eufy accepted a sign-in to ``scope``: the issue goes when it is about that country.

    Not for a login the library answered from its cache: that proves nothing.
    """
    if same_sign_in(session_refused_scope(hass, entry.entry_id), scope):
        clear_session_refused_issue(hass, entry)


def session_list_fetched(
    hass: HomeAssistant, entry: ConfigEntry[Any], scopes: DeviceListScopes
) -> None:
    """eufy answered a device list: withdraw the issue unless its country is one the list
    lacks for want of an accepted session. A country that is not in use yet does not count."""
    lacks = {*scopes.failed, *scopes.not_asked}
    _end_session_refused(
        hass, entry, lambda scope: scopes.complete if scope is None else scope not in lacks
    )


def _end_session_refused(
    hass: HomeAssistant, entry: ConfigEntry[Any], over: Callable[[str | None], bool]
) -> None:
    """No sign-in by the user is needed any more for the scopes ``over`` holds for: the issue
    goes, and so does its open sign-in form, whose submit would end a session that works."""
    if over(session_refused_scope(hass, entry.entry_id)):
        ir.async_delete_issue(hass, DOMAIN, session_refused_issue_id(entry.entry_id))
    _end_sign_in_forms(hass, entry, lambda form: form.ends_with_repair and over(form.scope))


def _end_sign_in_forms(
    hass: HomeAssistant, entry: ConfigEntry[Any], ends: Callable[[_SignInForm], bool]
) -> None:
    """Close the entry's sign-in dialogs that show their password form and ``ends`` picks."""
    forms = hass.data.get(_SIGN_IN_FORMS, {})
    for flow_id in [
        flow_id for flow_id, form in forms.items() if form.entry_id == entry.entry_id and ends(form)
    ]:
        forms.pop(flow_id, None)
        with contextlib.suppress(UnknownFlow):  # the user closed it
            hass.config_entries.flow.async_abort(flow_id)


def end_sign_in_forms_elsewhere(
    hass: HomeAssistant, entry: ConfigEntry[Any], scope: str | None
) -> None:
    """A fix opens the sign-in to ``scope``: a password form for another country goes, unless
    Home Assistant asked for it. A dialog past that form stays, since eufy waits for it."""
    _end_sign_in_forms(
        hass,
        entry,
        lambda form: (
            (form.opened_by is not None or form.reconfigure) and not same_sign_in(form.scope, scope)
        ),
    )


def note_sign_in_form(
    hass: HomeAssistant,
    entry: ConfigEntry[Any],
    flow_id: str,
    *,
    scope: str | None = None,
    opened_by: str | None = None,
    reconfigure: bool = False,
) -> None:
    """A sign-in dialog shows its password form. One the session-refused fix opened ends with
    that issue."""
    issue_id = session_refused_issue_id(entry.entry_id)
    hass.data.setdefault(_SIGN_IN_FORMS, {})[flow_id] = _SignInForm(
        entry_id=entry.entry_id,
        scope=scope,
        opened_by=opened_by,
        reconfigure=reconfigure,
        ends_with_repair=opened_by == ISSUE_SESSION_REFUSED
        and ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None,
    )


def forget_sign_in_form(hass: HomeAssistant, flow_id: str) -> None:
    """The form is submitted or gone: a sign-in runs to its end, whatever happens to the
    issue."""
    hass.data.get(_SIGN_IN_FORMS, {}).pop(flow_id, None)


def _country_without_password(status: CloudStatus) -> str | None:
    """The login scope of the extra country a typed password has to go to: eufy refused the
    saved one there, and the login country needs no sign-in. The error does not name it."""
    if status.password_cached:
        return None
    # The login country's scope comes first.
    ended = (
        scope
        for scope, region in status.regions.items()
        if region.in_use and region.session_state is not SessionState.USABLE
    )
    first = next(ended, None)
    return first if _extra_country(first) else None


def start_reauth(
    hass: HomeAssistant,
    entry: ConfigEntry[Any],
    err: AuthenticationError,
    status: CloudStatus | None,
) -> None:
    """Ask the user to sign in: to the extra country whose sign-in or password eufy refused, or
    that it answered with a question, else to the login country. ``status`` is that of the
    entry's client, None while the entry has none.

    Home Assistant starts none beside an open dialog of the entry, so a fix's password form for
    another country is closed first.
    """
    scope: str | None = None
    if isinstance(err, LoginRefusedError):
        scope = err.scope
    elif isinstance(err, LoginChallengeError):
        scope = err.region
    data: dict[str, Any] | None = None
    if _extra_country(scope):
        data = {DATA_SCOPE: scope}
    else:
        scope = _country_without_password(status) if status is not None else None
        if scope is not None:
            data = {DATA_SCOPE: scope, DATA_PASSWORD_REFUSED: True}
    _end_sign_in_forms(
        hass,
        entry,
        lambda form: form.opened_by is not None and not same_sign_in(form.scope, scope),
    )
    entry.async_start_reauth_if_available(hass, data=data)


def raise_cloud_issue(hass: HomeAssistant, entry: ConfigEntry[Any], err: CloudError) -> None:
    """Turn a kick-out or a throttle into the account's repair issue.

    - ``SessionReplacedError``: the fixable issue of :func:`raise_session_replaced_issue`.
      Only its fix logs in again, after the user confirms, because two clients on
      one account that each took the session back by themselves would kick each
      other out into the login lock.
    - ``RefreshCooldownError``: nothing. It is the library's own spacing of key
      refreshes, not eufy refusing the account. Checked before its base class.
    - ``RateLimitedError``, ``LoginLimitedError`` included: a non-fixable issue
      naming the local time the next sign-in is allowed, when the error gives a
      wait; it is withdrawn at that time (:func:`_expire_login_limited_issue`). The
      library's own login budget (``origin`` ``"budget"``) gets its own text naming
      the sign-in country; a plain request hold-off is shown like a login limit. Each setup decides afresh
      (:func:`delete_reload_scoped_issues`).
    """
    if isinstance(err, SessionReplacedError):
        raise_session_replaced_issue(hass, entry)
    elif isinstance(err, RefreshCooldownError):
        return
    elif isinstance(err, RateLimitedError):
        if err.retry_after is not None and err.origin == "budget":
            translation_key = ISSUE_LOGIN_BUDGET
            placeholders = {
                "account": account_label(entry),
                "time": _local_time_after(err.retry_after),
                "country": _scope_country(entry, err.scope),
                "budget": str(LOGIN_BUDGET),
                "window_hours": f"{LOGIN_BUDGET_WINDOW_SECONDS / 3600:g}",
            }
        elif err.retry_after is not None:
            translation_key = ISSUE_LOGIN_LIMITED
            placeholders = {
                "account": account_label(entry),
                "time": _local_time_after(err.retry_after),
            }
        else:
            translation_key = ISSUE_LOGIN_LIMITED_NO_WAIT
            placeholders = {"account": account_label(entry)}
        ir.async_create_issue(
            hass,
            DOMAIN,
            login_limited_issue_id(entry.entry_id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=translation_key,
            translation_placeholders=placeholders,
            learn_more_url=issue_docs_url(translation_key),
        )
        if err.retry_after is not None:
            _expire_login_limited_issue(hass, entry.entry_id, err.retry_after)
        else:
            cancel_login_limited_expiry(hass, entry.entry_id)


def _scope_country(entry: ConfigEntry[Any], scope: str | None) -> str:
    """The sign-in country a refused login was for: an extra country's own, else the
    entry's login country option (``-`` when neither is known)."""
    if scope is not None and (country := scope_country(scope)):
        return country
    option = entry.options.get(CONF_COUNTRY)
    return option if isinstance(option, str) and option else "-"


def sign_in_country(hass: HomeAssistant, entry: ConfigEntry[Any], scope: str | None) -> str:
    """:func:`_scope_country`, with Home Assistant's country when the entry sets none. A
    region as ``scope`` stays the country's before a change while the new one waits."""
    if scope is not None and not _extra_country(scope) and entry.state is ConfigEntryState.LOADED:
        in_use = entry.runtime_data.eufy.cloud.login_country
        if in_use is not None:
            return str(in_use.code)
    code = _scope_country(entry, scope)
    return code if code != "-" else hass.config.country or code


def _local_time_after(seconds: float) -> str:
    """Home Assistant's local time ``seconds`` from now, rounded up to the minute.

    ``HH:MM`` on the same day, with the date in front on another.
    """
    now = dt_util.now()
    at = now + timedelta(seconds=seconds)
    if at.second or at.microsecond:
        at = at.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return at.strftime("%H:%M" if at.date() == now.date() else "%Y-%m-%d %H:%M")


def _expire_login_limited_issue(hass: HomeAssistant, entry_id: str, seconds: float) -> None:
    """Withdraw the entry's login-limited issue once ``seconds`` have passed.

    The library allows a sign-in again then; a later refusal raises a new issue.
    Replaces the entry's earlier timer.
    """
    cancel_login_limited_expiry(hass, entry_id)

    @callback
    def _expired(_now: object) -> None:
        hass.data.get(_LOGIN_LIMITED_EXPIRY, {}).pop(entry_id, None)
        ir.async_delete_issue(hass, DOMAIN, login_limited_issue_id(entry_id))

    hass.data.setdefault(_LOGIN_LIMITED_EXPIRY, {})[entry_id] = async_call_later(
        hass, seconds, _expired
    )


def cancel_login_limited_expiry(hass: HomeAssistant, entry_id: str) -> None:
    """Stop the entry's login-limited timer, if one runs."""
    cancel = hass.data.get(_LOGIN_LIMITED_EXPIRY, {}).pop(entry_id, None)
    if cancel is not None:
        cancel()


def clear_session_replaced_issue(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    """A successful authenticated call proves eufy accepts the session: that issue goes.

    Only the account's session-replaced issue, and nothing else: an authenticated
    read with the cached token proves nothing about eufy's sign-in limit. Setup calls
    it after any login that returned, since the library checks its latch first.
    Deleting an issue that does not exist is a no-op.
    """
    ir.async_delete_issue(hass, DOMAIN, session_replaced_issue_id(entry.entry_id))


def route_cloud_problem(
    hass: HomeAssistant, entry: ConfigEntry[Any], problem: CloudProblem
) -> None:
    """A background cloud failure, routed to reauth or a repair issue.

    - ``CipherUnavailableError`` with a station: that station's cipher-unavailable
      issue (:func:`raise_cipher_unavailable_issue`); ``CipherKeyMissingError`` its
      cipher-key-missing issue (:func:`raise_cipher_key_missing_issue`).
    - A kept session's ``SessionRejectedError``: :func:`sync_session_refused_issue`.
    - Any other ``AuthenticationError``, ``LoginRefusedError`` included: the reauth flow,
      through ``async_start_reauth_if_available`` (the path setup's
      ``ConfigEntryAuthFailed`` takes too), which starts at most one flow per entry and
      nothing for a config flow without a reauth step.
    - ``SessionReplacedError`` and ``RateLimitedError`` (``LoginLimitedError`` and
      ``RefreshCooldownError`` included): :func:`raise_cloud_issue`, which leaves
      the cooldown alone.
    - Any other ``CloudError``: logged at DEBUG by type only. The station's own
      ``ConnectionChanged`` already drives its availability.

    All but the first go through :func:`route_cloud_error`. Nothing here logs in or
    calls the cloud. The library emits each error type once until a cloud call
    succeeds, so a problem cannot flood the registry.
    """
    if isinstance(problem.error, CipherUnavailableError) and problem.station_sn:
        raise_cipher_unavailable_issue(hass, entry, problem.station_sn, problem.error.cipher_id)
        return
    if isinstance(problem.error, CipherKeyMissingError) and problem.station_sn:
        raise_cipher_key_missing_issue(hass, entry, problem.station_sn, problem.error.cipher_id)
        return
    route_cloud_error(hass, entry, problem.error)


def route_cloud_error(hass: HomeAssistant, entry: ConfigEntry[Any], err: EufySecurityError) -> None:
    """One cloud failure routed to reauth or a repair issue; see :func:`route_cloud_problem`.

    ``AuthenticationError`` starts the reauth flow when available, which replaces the
    session-refused issue; ``SessionReplacedError`` and ``RateLimitedError`` go to
    :func:`raise_cloud_issue`, and anything else is logged at DEBUG by type only. Nothing
    here signs in.

    ``SessionRejectedError`` is an ``AuthenticationError`` that starts no reauth: eufy
    accepted the password and then refused the new session, so another sign-in costs an
    attempt (and maybe an e-mailed code) and can get the same answer. The library keeps the
    session and tries it at the next interval, and signs in again only after a wait of its
    own, or never for an account with e-mailed codes: then the session-refused issue offers
    the sign-in. Its subclass ``LoginRefusedError`` leaves no session to carry on with, so
    it starts the reauth flow, as at setup.

    ``KeyExchangeRefusedError`` is one of the "anything else": per the library guide,
    carry on from the cache and retry on the next interval (the library re-keys at
    each attempt); no login helps. No issue: a persistent refusal has no measured
    threshold to raise one at.
    """
    if is_session_refusal(err):
        sync_session_refused_issue(hass, entry, err)
    elif isinstance(err, AuthenticationError):
        clear_session_refused_issue(hass, entry)
        loaded = entry.state is ConfigEntryState.LOADED
        status = entry.runtime_data.eufy.cloud.cloud_status() if loaded else None
        start_reauth(hass, entry, err, status)
    elif isinstance(err, (SessionReplacedError, RateLimitedError)):
        raise_cloud_issue(hass, entry, err)
    else:
        _LOGGER.debug("background eufy cloud call failed: %s", type(err).__name__)


def device_list_refresh_failed(
    hass: HomeAssistant, entry: ConfigEntry[Any], err: EufySecurityError
) -> HomeAssistantError:
    """A "Refresh device list" press whose cloud fetch raised; never retried.

    The error is routed first through :func:`route_cloud_error` (reauth, or the
    account's repair issue). The returned error has no placeholder and no library
    text. An unreachable cloud does not raise: the library falls back to the cached
    list, so such a press changes nothing.
    """
    route_cloud_error(hass, entry, err)
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key=EXC_DEVICE_LIST_REFRESH_FAILED
    )


def capture_in_progress() -> HomeAssistantError:
    """A capture press while the library holds the camera for another capture.

    Raised before anything is sent. The busy rule is the library's
    (``DeviceBusyError``, one capture per camera); the integration only translates
    it, as a toast rather than an ``UpdateFailed``, so no entity goes unavailable.
    Never the library's text.
    """
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=EXC_CAPTURE_IN_PROGRESS)


def preset_not_set(index: int) -> ServiceValidationError:
    """A preset capture for a slot the last read showed unset; nothing was sent.

    The library would refuse it too (``UnsupportedError`` before sending); asking
    first keeps the toast synchronous. The placeholder is the slot index only.
    """
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=EXC_PRESET_NOT_SET,
        translation_placeholders={"index": str(index)},
    )


def presets_unsupported() -> ServiceValidationError:
    """A preset action on a camera whose model has no presets; nothing sent."""
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=EXC_PRESETS_UNSUPPORTED
    )


def preset_image_unsupported() -> ServiceValidationError:
    """A preset capture on a camera that cannot take a preset picture; nothing sent."""
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=EXC_PRESET_IMAGE_UNSUPPORTED
    )


def default_preset_needs_confirmation() -> HomeAssistantError:
    """A default-preset write the camera refused with -502, asking to confirm; not changed.

    The app answers that question with a dialog; nothing here answers it for the user.
    """
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key=EXC_DEFAULT_PRESET_NEEDS_CONFIRMATION
    )


def pan_tilt_not_applied() -> HomeAssistantError:
    """A pan/tilt step the camera refused (``CommandError``); it did not move."""
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=EXC_PAN_TILT_NOT_APPLIED)


def pan_tilt_unsupported() -> ServiceValidationError:
    """A pan/tilt, preset or zoom action on a camera whose model cannot pan/tilt; nothing sent."""
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=EXC_PAN_TILT_UNSUPPORTED
    )


def zoom_unsupported() -> ServiceValidationError:
    """A zoom of a camera without zoom, or the zoom action without a live stream; nothing sent."""
    return ServiceValidationError(translation_domain=DOMAIN, translation_key=EXC_ZOOM_UNSUPPORTED)


def ptz_command_not_handled() -> HomeAssistantError:
    """A camera command the station refused as one it does not handle (receipt -108).

    The station sent it on its way and answered code -108; nothing changed on the
    camera, and repeating it changes nothing either.
    """
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key=EXC_PTZ_COMMAND_NOT_HANDLED
    )


def zoom_needs_single_view() -> HomeAssistantError:
    """A zoom the library refused because the camera is in dual view, or reports a view mode
    the library cannot read; nothing sent."""
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=EXC_ZOOM_NEEDS_SINGLE_VIEW)


def zoom_fixed_lens_view() -> HomeAssistantError:
    """A zoom the library refused while the camera's live view shows its fixed lens alone;
    nothing sent."""
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=EXC_ZOOM_FIXED_LENS_VIEW)


def zoom_refused(reason: ZoomRefusal) -> HomeAssistantError:
    """The error for a zoom the library refuses with ``reason`` (``Station.zoom_refusal``,
    ``ZoomRefusedError.reason``); nothing sent."""
    if reason is ZoomRefusal.NO_ZOOM:
        return zoom_unsupported()
    if reason is ZoomRefusal.FIXED_LENS_VIEW:
        return zoom_fixed_lens_view()
    # Dual view, and a view mode the library cannot read (refused as in dual view).
    return zoom_needs_single_view()


def zoom_out_of_range(maximum: float) -> ServiceValidationError:
    """A zoom outside 1x to ``maximum`` (the model's ``Station.max_zoom``); nothing sent."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=EXC_ZOOM_OUT_OF_RANGE,
        translation_placeholders={"min": f"{MIN_ZOOM:g}", "max": f"{maximum:g}"},
    )


def presets_full(slots: int) -> HomeAssistantError:
    """A save into a camera that already stores ``slots`` presets; delete one first."""
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=EXC_PRESETS_FULL,
        translation_placeholders={"slots": str(slots)},
    )


def preset_not_saved() -> HomeAssistantError:
    """A save the camera took or refused without the read-back showing the slot stored."""
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=EXC_PRESET_NOT_SAVED)


def preset_saved_not_default() -> HomeAssistantError:
    """A save with make_default whose store took but whose default write did not."""
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key=EXC_PRESET_SAVED_NOT_DEFAULT
    )


def preset_not_deleted(index: int) -> HomeAssistantError:
    """A delete the camera took or refused while the read-back still shows slot ``index``."""
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=EXC_PRESET_NOT_DELETED,
        translation_placeholders={"index": str(index)},
    )


def preset_slot_unknown(index: int) -> ServiceValidationError:
    """A save or delete naming a slot the camera does not have; nothing sent."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=EXC_PRESET_SLOT_UNKNOWN,
        translation_placeholders={"index": str(index)},
    )


def preset_save_unsupported() -> ServiceValidationError:
    """A save on a camera whose model cannot store a preset; nothing sent."""
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=EXC_PRESET_SAVE_UNSUPPORTED
    )


_PTZ_ACTION_KEYS: Final[Mapping[str, str]] = {
    PtzAction.STORE: EXC_PRESET_SAVE_UNSUPPORTED,
    PtzAction.DELETE: EXC_PRESET_DELETE_UNSUPPORTED,
    PtzAction.SET_DEFAULT: EXC_PRESET_DEFAULT_UNSUPPORTED,
}


def ptz_action_unsupported(err: PtzActionUnsupportedError) -> ServiceValidationError:
    """A preset edit the camera's model lacks behind its station (``err.action``); nothing
    sent. Any other action reads as a camera without presets."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=_PTZ_ACTION_KEYS.get(err.action, EXC_PRESETS_UNSUPPORTED),
    )


def preset_image_invalid(max_mb: int) -> ServiceValidationError:
    """A preset picture that is no JPEG or larger than ``max_mb`` MB; nothing stored."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=EXC_PRESET_IMAGE_INVALID,
        translation_placeholders={"max_mb": str(max_mb)},
    )


def recording_in_progress() -> ServiceValidationError:
    """A record action while the camera's last one still runs; nothing was started."""
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=EXC_RECORDING_IN_PROGRESS
    )


def recording_not_running() -> ServiceValidationError:
    """A stop_recording action while the camera records no clip; nothing changed."""
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=EXC_RECORDING_NOT_RUNNING
    )


def recording_stopped_empty() -> HomeAssistantError:
    """A clip stopped before the camera sent its first picture; nothing was saved."""
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key=EXC_RECORDING_STOPPED_EMPTY
    )


def recording_needs_history() -> ServiceValidationError:
    """A record action with the event history off: a clip has nowhere to be stored."""
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=EXC_RECORDING_NEEDS_HISTORY
    )


def recording_unsupported() -> ServiceValidationError:
    """A record action on a camera whose model has no live stream; nothing was opened."""
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=EXC_RECORDING_UNSUPPORTED
    )


def recording_failed_to_capture(
    err: EufySecurityError, *, target: str = "", station_name: str = ""
) -> HomeAssistantError:
    """A live capture the camera did not deliver, as a translated error.

    Past the sessions per HomeBase (``LiveStreamLimitError``) names the live-stream
    limit; another camera's live view on a station that carries one at a time
    (``LiveCallBusyError``) says so; a station that refused this account
    (``AccountRejectedError``, -104) gives
    ``account_rejected`` naming ``target`` (as :func:`station_named_target` names it)
    and ``station_name``; any other library error
    (``CameraWakeError``, ``DeviceTimeoutError``, ...) is the camera being unavailable.
    Never the library's text.
    """
    if isinstance(err, AccountRejectedError):
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=EXC_ACCOUNT_REJECTED,
            translation_placeholders={"target": target, "station": station_name},
        )
    if isinstance(err, LiveStreamLimitError):
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=EXC_LIVE_STREAM_LIMIT,
            translation_placeholders={"limit": str(err.limit)},
        )
    if isinstance(err, LiveCallBusyError):
        return HomeAssistantError(translation_domain=DOMAIN, translation_key=EXC_LIVE_CALL_BUSY)
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=EXC_CAMERA_UNAVAILABLE)


def recording_failed() -> HomeAssistantError:
    """A clip the camera delivered that could not be stored (ffmpeg or the media folder)."""
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=EXC_RECORDING_FAILED)


def credentials_refreshed_issue_id(entry_id: str, device_id: str) -> str:
    """A station's credentials-refreshed notice, by its device-registry id."""
    return f"{ISSUE_CREDENTIALS_REFRESHED}_{entry_id}_{device_id}"


def station_label(device: dr.BaseDeviceEntry) -> str:
    """How repair text names a station: the name the user gave it, else its own name."""
    return device.name_by_user or device.name or ""


def station_display_name(coordinator: StationCoordinator) -> str:
    """How an error names the coordinator's station: as :func:`station_label` names its
    registered device, else by the station's eufy name."""
    device = _station_device(coordinator.hass, coordinator.config_entry, coordinator.station.serial)
    return station_label(device) if device is not None else coordinator.station.name


def device_display_name(coordinator: StationCoordinator, device_sn: str | None) -> str:
    """How an error names a device paired to the coordinator's station: as
    :func:`station_label` names its registered device, else by its eufy name; empty for
    the station itself (``None`` or the station's serial) and for a device with neither."""
    station = coordinator.station
    if device_sn is None or device_sn == station.serial:
        return ""
    device = _station_device(coordinator.hass, coordinator.config_entry, device_sn)
    if device is not None and (label := station_label(device)):
        return label
    return next((d.name for d in station.devices if d.device_sn == device_sn), "")


def station_named_target(
    coordinator: StationCoordinator, device_sn: str | None, target: str
) -> str:
    """How a message that names the station names what a request was for: ``target`` (an
    entity's own name, or an action's) after the device's name
    (:func:`device_display_name`), as Home Assistant names the entity; ``target`` alone
    for the station's own and for a device without a name, so no name shows twice."""
    device = device_display_name(coordinator, device_sn)
    return f"{device} {target}" if device else target


def _station_device(
    hass: HomeAssistant, entry: ConfigEntry[Any], serial: str
) -> dr.DeviceEntry | None:
    """The registered device of a station or a paired device, by its serial; a station's
    id, never the serial, keys its issues.

    Scoped to the entry: the device registry does not treat identifiers as unique
    across config entries.
    """
    return dr.async_get(hass).async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)


def raise_key_rejected_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], serial: str, err: KeyRejectedError
) -> None:
    """One fixable issue for a station that rejects even its re-fetched key.

    The library fetches a rejected key again at most once and then latches, so no
    further cloud call follows by itself; the issue's fix is the user's way to allow
    one more fetch, or to let the station use another key of its owner (a key override).
    The issue id is per device, so raising it again for the same
    station keeps one issue; its data carries ``err``'s finding (``cause`` and the
    cipher ids, no key), which the fix's text names, and a later rejection replaces it.
    """
    device = _station_device(hass, entry, serial)
    if device is None:
        _LOGGER.debug(
            "HomeBase %s has no registered device; no key-rejected issue", redact_serial(serial)
        )
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        key_rejected_issue_id(entry.entry_id, device.id),
        data={
            "entry_id": entry.entry_id,
            "device_id": device.id,
            "cause": err.cause.value,
            "cipher_id": err.cipher_id,
            "matching_cipher_id": err.matching_cipher_id,
            "other_keys_tried": err.other_keys_tried,
        },
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_KEY_REJECTED,
        translation_placeholders={"station": station_label(device)},
        learn_more_url=issue_docs_url(ISSUE_KEY_REJECTED),
    )


def key_unusable_issue_id(entry_id: str, device_id: str) -> str:
    """A station's key-unusable issue, by its device-registry id, never its serial."""
    return f"{ISSUE_KEY_UNUSABLE}_{entry_id}_{device_id}"


def raise_key_unusable_issue(hass: HomeAssistant, entry: ConfigEntry[Any], serial: str) -> None:
    """One issue for a station eufy serves no usable key for (``CipherUnusableError``).

    eufy serves no key for the station's connection method, and the same on every
    fetch, so the library fetches nothing again and no fix flow is offered. Not fixable and not
    persistent; the id is per device. Cleared when the station connects, and with
    every setup attempt, which decides afresh, unless ignored (an ignore outlives it,
    :func:`delete_reload_scoped_issues`). A "fetched the key again" notice of the
    station goes: that fetch brought no usable key.
    """
    device = _station_device(hass, entry, serial)
    if device is None:
        _LOGGER.debug(
            "Station %s has no registered device; no key-unusable issue", redact_serial(serial)
        )
        return
    ir.async_delete_issue(hass, DOMAIN, credentials_refreshed_issue_id(entry.entry_id, device.id))
    ir.async_create_issue(
        hass,
        DOMAIN,
        key_unusable_issue_id(entry.entry_id, device.id),
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_KEY_UNUSABLE,
        translation_placeholders={"station": station_label(device)},
        learn_more_url=issue_docs_url(ISSUE_KEY_UNUSABLE),
    )


def connection_unsupported_issue_id(entry_id: str, device_id: str) -> str:
    """A station's connection-unsupported issue, by its device-registry id."""
    return f"{ISSUE_CONNECTION_UNSUPPORTED}_{entry_id}_{device_id}"


def raise_connection_unsupported_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], serial: str, err: UnsupportedConnInitError
) -> None:
    """One issue for a station whose handshake reply has a form the library does not read.

    No key fetch, sign-in, reset or retry changes the reply, so no fix flow is offered.
    Not fixable and not persistent; the id is per device. Cleared when the station
    connects (a firmware that answers in a readable form), and with every setup attempt
    unless ignored (:func:`delete_reload_scoped_issues`). The reply's ``length`` and
    ``version`` are placeholders, for a report.
    """
    device = _station_device(hass, entry, serial)
    if device is None:
        _LOGGER.debug(
            "Station %s has no registered device; no connection-unsupported issue",
            redact_serial(serial),
        )
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        connection_unsupported_issue_id(entry.entry_id, device.id),
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_CONNECTION_UNSUPPORTED,
        translation_placeholders={
            "station": station_label(device),
            "length": str(err.length),
            "version": str(err.version),
        },
        learn_more_url=issue_docs_url(ISSUE_CONNECTION_UNSUPPORTED),
    )


def raise_key_rejected_issues(
    hass: HomeAssistant,
    entry: ConfigEntry[Any],
    stations: Iterable[Station],
    start_errors: Mapping[str, EufySecurityError],
) -> None:
    """The key-rejected, key-unusable or connection-unsupported issue for every station
    either source names.

    A station's key error can be in the ``async_start`` result, or only in
    ``Station.last_error``: a station that started but whose first refresh failed
    on its key is absent from the start result. Every station is checked, and a
    station named by both sources still has one issue, with the finding of
    ``last_error`` (the later one).
    """
    for station in stations:
        errs = (start_errors.get(station.serial), station.last_error)
        if rejected := [err for err in errs if isinstance(err, KeyRejectedError)]:
            raise_key_rejected_issue(hass, entry, station.serial, rejected[-1])
        elif any(isinstance(err, CipherUnusableError) for err in errs):
            raise_key_unusable_issue(hass, entry, station.serial)
        elif unsupported := [err for err in errs if isinstance(err, UnsupportedConnInitError)]:
            raise_connection_unsupported_issue(hass, entry, station.serial, unsupported[0])


def clear_station_issues(hass: HomeAssistant, entry: ConfigEntry[Any], serial: str) -> None:
    """The station is connected: its key is accepted, so its key issues go.

    The key-rejected, key-unusable, connection-unsupported, cipher-unavailable and
    cipher-key-missing issues are deleted. The
    credentials-refreshed notice stays: it is emitted about a second before the
    reconnect it enables, so clearing it here would delete it unseen.
    """
    device = _station_device(hass, entry, serial)
    if device is not None:
        ir.async_delete_issue(hass, DOMAIN, key_rejected_issue_id(entry.entry_id, device.id))
        ir.async_delete_issue(hass, DOMAIN, key_unusable_issue_id(entry.entry_id, device.id))
        ir.async_delete_issue(
            hass, DOMAIN, connection_unsupported_issue_id(entry.entry_id, device.id)
        )
        ir.async_delete_issue(hass, DOMAIN, cipher_unavailable_issue_id(entry.entry_id, device.id))
        ir.async_delete_issue(hass, DOMAIN, cipher_key_missing_issue_id(entry.entry_id, device.id))


def cipher_unavailable_issue_id(entry_id: str, device_id: str) -> str:
    """A station's cipher-unavailable issue, by its device-registry id."""
    return f"{ISSUE_CIPHER_UNAVAILABLE}_{entry_id}_{device_id}"


def raise_cipher_unavailable_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], serial: str, cipher_id: int
) -> None:
    """One issue for a station whose key the eufy cloud does not hold under its owner.

    ``CipherUnavailableError``: the cloud answered with no key for the cipher the
    station named. Retrying does not change that answer, and the library asks again
    at most once an hour per client, so no fix flow is offered: the share or the
    station's binding needs the owner. Not fixable and not persistent; the id is per
    device, so a repeat changes nothing. Cleared when the station connects, and with
    the entry's unload unless ignored, since a reload asks the cloud once more
    (:func:`delete_reload_scoped_issues`).
    """
    device = _station_device(hass, entry, serial)
    if device is None:
        _LOGGER.debug(
            "Station %s has no registered device; no cipher-unavailable issue",
            redact_serial(serial),
        )
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        cipher_unavailable_issue_id(entry.entry_id, device.id),
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_CIPHER_UNAVAILABLE,
        translation_placeholders={"station": station_label(device), "cipher": str(cipher_id)},
        learn_more_url=issue_docs_url(ISSUE_CIPHER_UNAVAILABLE),
    )


def cipher_key_missing_issue_id(entry_id: str, device_id: str) -> str:
    """A station's cipher-key-missing issue, by its device-registry id."""
    return f"{ISSUE_CIPHER_KEY_MISSING}_{entry_id}_{device_id}"


def raise_cipher_key_missing_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], serial: str, cipher_id: int
) -> None:
    """One issue for a station whose cipher the eufy cloud answers for without a key.

    ``CipherKeyMissingError``: records for the cipher the station named, none holding a
    key. As :func:`raise_cipher_unavailable_issue`: not fixable, not persistent, one per
    device, cleared when the station connects and with the entry's unload unless ignored.
    """
    device = _station_device(hass, entry, serial)
    if device is None:
        _LOGGER.debug(
            "Station %s has no registered device; no cipher-key-missing issue",
            redact_serial(serial),
        )
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        cipher_key_missing_issue_id(entry.entry_id, device.id),
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_CIPHER_KEY_MISSING,
        translation_placeholders={"station": station_label(device), "cipher": str(cipher_id)},
        learn_more_url=issue_docs_url(ISSUE_CIPHER_KEY_MISSING),
    )


def raise_cipher_unavailable_issue_from(
    hass: HomeAssistant, entry: ConfigEntry[Any], station: Station
) -> None:
    """The cipher-unavailable or cipher-key-missing issue for ``station`` when its last
    error is one.

    For ``ConnectionChanged(CREDENTIALS_UNAVAILABLE)``, which the library emits for
    every station on each failed attempt (setup's first start included) and which
    carries no error. ``CloudProblem`` carries the error once per error type per
    client, so a second station failing the same way is found only here.
    """
    err = station.last_error
    if isinstance(err, CipherUnavailableError):
        raise_cipher_unavailable_issue(hass, entry, station.serial, err.cipher_id)
    elif isinstance(err, CipherKeyMissingError):
        raise_cipher_key_missing_issue(hass, entry, station.serial, err.cipher_id)


def raise_credentials_refreshed_notice(
    hass: HomeAssistant, entry: ConfigEntry[Any], event: CredentialsRefreshed
) -> None:
    """A persistent notice that a station's key or owner id was fetched again.

    Every automatic fetch leaves a record, and says whether it cost one of the
    account's few daily sign-ins. Not fixable: the user reads and dismisses it.
    """
    device = _station_device(hass, entry, event.station_sn)
    if device is None:
        _LOGGER.debug(
            "HomeBase %s has no registered device; no credentials notice",
            redact_serial(event.station_sn),
        )
        return
    key = ISSUE_CREDENTIALS_REFRESHED_LOGIN if event.login else ISSUE_CREDENTIALS_REFRESHED
    ir.async_create_issue(
        hass,
        DOMAIN,
        credentials_refreshed_issue_id(entry.entry_id, device.id),
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=key,
        translation_placeholders={"station": station_label(device)},
        learn_more_url=issue_docs_url(key),
    )


def account_id_mismatch_issue_id(entry_id: str, device_id: str) -> str:
    """A station's account-id-mismatch issue, by its device-registry id."""
    return f"{ISSUE_ACCOUNT_ID_MISMATCH}_{entry_id}_{device_id}"


def raise_account_mismatch_issue(hass: HomeAssistant, entry: ConfigEntry[Any], serial: str) -> None:
    """One issue for a station that stamps its records with another owner account.

    Such a station silently drops a command carrying an account id it does not
    recognise, so arming can seem to work and do nothing: an ERROR. The library's
    ``AccountMismatch`` carries neither id, and the issue has no data and only the
    station's name as a placeholder. Nothing is adopted or changed; the issue asks the
    user to check which account serves the station.

    Not fixable and not persistent. The id is per device, so the library's next emit
    (at most once per connection) changes nothing, and a reconnect does not clear it;
    unloading the entry deletes it, so a reload decides afresh.
    """
    device = _station_device(hass, entry, serial)
    if device is None:
        _LOGGER.debug(
            "HomeBase %s has no registered device; no account mismatch issue",
            redact_serial(serial),
        )
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        account_id_mismatch_issue_id(entry.entry_id, device.id),
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_ACCOUNT_ID_MISMATCH,
        translation_placeholders={"station": station_label(device)},
        learn_more_url=issue_docs_url(ISSUE_ACCOUNT_ID_MISMATCH),
    )


def recordings_pin_protected_issue_id(entry_id: str, device_id: str) -> str:
    """A camera's PIN-protected-recordings issue, by its device-registry id."""
    return f"{ISSUE_RECORDINGS_PIN_PROTECTED}_{entry_id}_{device_id}"


def raise_recordings_pin_protected_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], device_sn: str
) -> None:
    """One issue for a camera whose recording the event-videos sync gave up because it is
    end-to-end encrypted with the eufy app's Local Advanced Encryption (the user's
    PIN-protected key, ``PinProtectedKeyError``).

    The remedy is in the eufy app, so not fixable; a WARNING, not persistent, one per
    camera's device. Raised again by each such recording the sync gives up; withdrawn when
    a later recording of the camera is stored (:func:`delete_recordings_pin_protected_issue`)
    and, unless ignored, with the entry's unload and every setup attempt
    (:func:`delete_reload_scoped_issues`); the recordings given up before do not raise it
    again.
    """
    device = _station_device(hass, entry, device_sn)
    if device is None:
        _LOGGER.debug(
            "Camera %s has no registered device; no PIN-protected recordings issue",
            redact_serial(device_sn),
        )
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        recordings_pin_protected_issue_id(entry.entry_id, device.id),
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_RECORDINGS_PIN_PROTECTED,
        # The title is plain text, the description markdown.
        translation_placeholders={
            "camera": station_label(device),
            "camera_markdown": markdown_literal(station_label(device)),
        },
        learn_more_url=issue_docs_url(ISSUE_RECORDINGS_PIN_PROTECTED),
    )


def delete_recordings_pin_protected_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], device_sn: str
) -> None:
    """Withdraw a camera's PIN-protected-recordings issue, if it has one."""
    device = _station_device(hass, entry, device_sn)
    if device is not None:
        ir.async_delete_issue(
            hass, DOMAIN, recordings_pin_protected_issue_id(entry.entry_id, device.id)
        )


def pictures_video_encrypted_issue_id(entry_id: str, device_id: str) -> str:
    """A camera's Video-Encryption-pictures issue, by its device-registry id."""
    return f"{ISSUE_PICTURES_VIDEO_ENCRYPTED}_{entry_id}_{device_id}"


def raise_pictures_video_encrypted_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], device_sn: str
) -> None:
    """One issue for a camera whose event picture cannot be shown because the eufy app's
    Video Encryption (Local Advanced Encryption) protects it (``VideoEncryptedPictureError``,
    a V8 still, ``PinProtectedKeyError`` for a trigger frame).

    The remedy is in the eufy app, so not fixable; a WARNING, not persistent, one per
    camera's device. Raised again by each such picture; withdrawn when a later event picture
    of the camera is shown (:func:`delete_pictures_video_encrypted_issue`) and, unless
    ignored, with the entry's unload and every setup attempt
    (:func:`delete_reload_scoped_issues`).
    """
    device = _station_device(hass, entry, device_sn)
    if device is None:
        _LOGGER.debug(
            "Camera %s has no registered device; no Video Encryption pictures issue",
            redact_serial(device_sn),
        )
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        pictures_video_encrypted_issue_id(entry.entry_id, device.id),
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_PICTURES_VIDEO_ENCRYPTED,
        # The title is plain text, the description markdown.
        translation_placeholders={
            "camera": station_label(device),
            "camera_markdown": markdown_literal(station_label(device)),
        },
        learn_more_url=issue_docs_url(ISSUE_PICTURES_VIDEO_ENCRYPTED),
    )


def delete_pictures_video_encrypted_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], device_sn: str
) -> None:
    """Withdraw a camera's Video-Encryption-pictures issue, if it has one."""
    device = _station_device(hass, entry, device_sn)
    if device is not None:
        ir.async_delete_issue(
            hass, DOMAIN, pictures_video_encrypted_issue_id(entry.entry_id, device.id)
        )


_CASE_DIGEST: Final = re.compile(r"_[0-9a-f]{8}$")


def case_issue_id(base: str, members: Iterable[str]) -> str:
    """``base`` with the digest of the case's ``members``: 8 hex of the sha256 of them,
    sorted. Home Assistant keeps an ignore for an issue id whatever else changes, so the
    id names the case: the same members keep their ignore across restarts, and any
    change (one added or one gone) is a new id that shows again. ``members`` are
    redacted forms only: a diagnostics download lists the id, and a digest of a raw
    serial falls to a search over the part its redacted form hides."""
    joined = "\n".join(sorted(members))
    return f"{base}_{hashlib.sha256(joined.encode()).hexdigest()[:8]}"


def case_issue(hass: HomeAssistant, base: str) -> ir.IssueEntry | None:
    """The issue of ``base`` in the registry, whatever its case digest; None without one."""
    for (domain, issue_id), issue in ir.async_get(hass).issues.items():
        if domain == DOMAIN and issue_id.startswith(f"{base}_") and _CASE_DIGEST.search(issue_id):
            return issue
    return None


def _replace_case_issues(hass: HomeAssistant, prefix: str, issue_id: str | None) -> None:
    """Delete the issues whose id starts with ``prefix`` other than ``issue_id``, ignored
    ones too: the user has not seen the case they now stand for."""
    stale = [
        other
        for domain, other in ir.async_get(hass).issues
        if domain == DOMAIN and other.startswith(prefix) and other != issue_id
    ]
    for other in stale:
        ir.async_delete_issue(hass, DOMAIN, other)


def delete_reload_scoped_issues(
    hass: HomeAssistant, entry: ConfigEntry[Any], *, keep_ignored: bool = True
) -> None:
    """Delete the entry's account-id-mismatch, cipher-unavailable, cipher-key-missing,
    key-unusable, connection-unsupported, no-devices, pending-invitations, login-limited,
    push-needed, mode-holds-detections, PIN-protected-recordings, Video-Encryption-pictures
    and skipped-device issues.

    Unload, the start of every setup attempt and entry removal call it, so an issue
    raised by an attempt that then failed (and so was never unloaded) does not
    outlive it. Found by the entry's issue id prefixes in the issue registry rather
    than through the device registry, whose rows can already be gone at removal. A
    later setup then decides afresh from the stations' own stamps and keys and the
    cached device list. Logs nothing.

    With ``keep_ignored`` (unload and setup; entry removal passes False) an ignored issue
    stays, so the ignore outlives a reload or restart (Home Assistant drops the dismissal
    of a deleted issue): the next check raises it again, still ignored, or withdraws it
    once its condition has cleared. The account-id-mismatch and login-limited issues go
    even when ignored: only a new setup withdraws the first, and the unload stops the
    timer that withdraws the second. So does an ignored issue of a kind whose id carries
    its case (:func:`case_issue_id`) in an id without one, from an earlier version.
    """
    always = (
        account_id_mismatch_issue_id(entry.entry_id, ""),
        login_limited_issue_id(entry.entry_id),
    )
    prefixes = (
        cipher_unavailable_issue_id(entry.entry_id, ""),
        cipher_key_missing_issue_id(entry.entry_id, ""),
        key_unusable_issue_id(entry.entry_id, ""),
        connection_unsupported_issue_id(entry.entry_id, ""),
        no_devices_issue_id(entry.entry_id),
        pending_invites_issue_base(entry.entry_id),
        push_needed_issue_base(entry.entry_id),
        mode_holds_detections_issue_prefix(entry.entry_id),
        recordings_pin_protected_issue_id(entry.entry_id, ""),
        pictures_video_encrypted_issue_id(entry.entry_id, ""),
        *(skipped_devices_issue_base(entry.entry_id, key) for key in _SKIP_ISSUE_KEYS),
    )
    cases = (
        pending_invites_issue_base(entry.entry_id),
        push_needed_issue_base(entry.entry_id),
        mode_holds_detections_issue_prefix(entry.entry_id),
        *(skipped_devices_issue_base(entry.entry_id, key) for key in _SKIP_ISSUE_KEYS),
    )
    cancel_login_limited_expiry(hass, entry.entry_id)
    stale = [
        issue_id
        for (domain, issue_id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN
        and (
            issue_id.startswith(always)
            or (
                issue_id.startswith(prefixes)
                and not (
                    keep_ignored
                    and issue.dismissed_version is not None
                    and (not issue_id.startswith(cases) or _CASE_DIGEST.search(issue_id))
                )
            )
        )
    ]
    for issue_id in stale:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


def no_devices_issue_id(entry_id: str) -> str:
    """The account's no-devices issue: one per entry."""
    return f"{ISSUE_NO_DEVICES}_{entry_id}"


def sync_no_devices_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], regions: Mapping[str, RegionStatus]
) -> None:
    """Show the account's no-devices issue while every cloud region is suspended.

    A region is suspended when its last device list was empty; the library asks it
    again only on a fetch with every region (the entry's region option). Non-fixable:
    the remedy is the option and a device-list refresh. No region listed yet (an
    empty mapping) withdraws the issue.
    """
    issue_id = no_devices_issue_id(entry.entry_id)
    if not regions or not all(status.suspended for status in regions.values()):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_NO_DEVICES,
        translation_placeholders={
            "account": account_label(entry),
            "regions": ", ".join(sorted(regions)),
        },
        learn_more_url=issue_docs_url(ISSUE_NO_DEVICES),
    )


# The skip reasons of the library's ``SkippedDevice`` that get an issue, and its key.
# None for ``no_did`` (no station, paired to none: another eufy product, no fault) or
# ``orphan`` (a skipped station's issue says its paired devices are left out with it;
# one paired to an unlisted station shows in diagnostics only). ``rtc_unavailable`` is a
# WebRTC-only station whose entry has the WebRTC inputs: the WebRTC option
# serves it. ``webrtc_only`` lacks those inputs, so the option cannot.
_SKIP_ISSUES: Final[Mapping[str, str]] = {
    "bad_did": ISSUE_STATION_P2P_ID_UNSUPPORTED,
    "bad_serial": ISSUE_DEVICE_SERIAL_UNSUPPORTED,
    "webrtc_only": ISSUE_STATION_WEBRTC_ONLY,
    "rtc_unavailable": ISSUE_STATION_WEBRTC_OPTION,
}
# With the option on, ``rtc_unavailable`` means the library could not load its WebRTC
# part (aioice): an issue that says the option is on, not one that offers it.
_SKIP_ISSUES_WEBRTC_ON: Final[Mapping[str, str]] = {
    **_SKIP_ISSUES,
    "rtc_unavailable": ISSUE_STATION_WEBRTC_UNAVAILABLE,
}
# Every skip issue key, in a fixed order: each sync and the reload cleanup cover all.
_SKIP_ISSUE_KEYS: Final[tuple[str, ...]] = tuple(
    dict.fromkeys([*_SKIP_ISSUES.values(), *_SKIP_ISSUES_WEBRTC_ON.values()])
)


def skipped_devices_issue_base(entry_id: str, key: str) -> str:
    """The base of the account's issue id of translation key ``key`` for skipped devices,
    one per entry; :func:`case_issue_id` adds the devices."""
    return f"{key}_{entry_id}"


def sync_skipped_devices_issues(
    hass: HomeAssistant, entry: ConfigEntry[Any], skipped: Iterable[SkippedDevice]
) -> None:
    """Show one issue per issue key the device list's skip reasons map to (its devices in
    list order); withdraw the others.

    The keys are :data:`_SKIP_ISSUES`, or :data:`_SKIP_ISSUES_WEBRTC_ON` while the entry's
    WebRTC stations option is on (read as setup reads it). Non-fixable: the WebRTC option
    issue names the option that serves its stations; for the others nothing in Home
    Assistant or the eufy app makes local connections accept such a device. The
    placeholders are the account's label as it is for the title, and escaped for the
    markdown description with the devices' serials as the library redacts them (model
    prefix, ``***`` and the last four characters). The id carries those serials
    (:func:`case_issue_id`): an ignore covers the devices it was given for.
    """
    skipped = tuple(skipped)
    webrtc_on = entry.options.get(CONF_WEBRTC_STATIONS, False) is True
    keys = _SKIP_ISSUES_WEBRTC_ON if webrtc_on else _SKIP_ISSUES
    account = account_label(entry)
    for key in _SKIP_ISSUE_KEYS:
        base = skipped_devices_issue_base(entry.entry_id, key)
        labels = [device.device_sn_redacted for device in skipped if keys.get(device.reason) == key]
        issue_id = case_issue_id(base, labels) if labels else None
        _replace_case_issues(hass, base, issue_id)
        if issue_id is None:
            continue
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=key,
            translation_placeholders={
                "account": account,
                "account_markdown": markdown_literal(account),
                "devices": ", ".join(markdown_literal(label) for label in labels),
            },
            learn_more_url=issue_docs_url(key),
        )


def pending_invites_issue_base(entry_id: str) -> str:
    """The base of the account's pending-invitations issue id, one per entry;
    :func:`case_issue_id` adds the invitations."""
    return f"{ISSUE_PENDING_INVITES}_{entry_id}"


def _pending_invites_issue_id(entry_id: str, invites: Sequence[CloudInvite]) -> str:
    """The pending-invitations issue of ``invites``: the base, their login scopes
    (``-``-joined, sorted; region codes, not private) and the digest of the invitations
    (:func:`case_issue_id`). The scopes are part of each invitation's identity, so the
    same invitations keep one id and their ignore."""
    regions = "-".join(sorted({invite.region for invite in invites}))
    base = f"{pending_invites_issue_base(entry_id)}_{regions}"
    return case_issue_id(base, map(_invite_identity, invites))


def pending_invites_issue_regions(hass: HomeAssistant, entry_id: str) -> set[str]:
    """The login scopes of the invitations the entry's pending-invitations issue lists,
    ignored or not, read from its id (stored with an ignore, so they outlive a restart);
    empty without one."""
    base = pending_invites_issue_base(entry_id)
    issue = case_issue(hass, base)
    if issue is None:
        return set()
    return set(issue.issue_id[len(base) + 1 : -len("_00000000")].split("-")) - {""}


def _invite_identity(invite: CloudInvite) -> str:
    """What identifies an invitation across listings, in redacted forms only (the issue id
    reaches a diagnostics download): its region and kind, and the home (the last 4 of its
    id) or the device (model and last 4 of its serial) it shares. eufy's numeric
    invitation ids are short enough that their redacted form keeps only their length, so
    two invitations for the same home share one identity, and one Ignore."""
    invite_id = "" if invite.invite_id is None else redact(invite.invite_id)
    if invite.house_id:
        shared = redact(invite.house_id)
    elif invite.device_sn:
        shared = redact_serial(invite.device_sn)
    else:
        shared = ""
    return f"{invite.region}/{invite.kind}/{invite_id}/{shared}"


def invite_text(invite: CloudInvite) -> str:
    """One invitation as the repair names it: the home, or the shared device's product
    name as the device page shows it (its product code when the library has none)."""
    if invite.kind == "house":
        shared = f"“{invite.house_name}”"
    else:
        shared = product_name(invite.device_sn or "", invite.product_code or None) or (
            invite.product_code or ""
        )
    return f"{shared} from {invite.inviter}" if invite.inviter else shared


def invites_text(invites: Iterable[CloudInvite]) -> str:
    """The invitations as the repair lists them, ``; ``-separated."""
    return "; ".join(invite_text(invite) for invite in invites)


def invite_choice_label(invite: CloudInvite, others: Iterable[CloudInvite] = ()) -> str:
    """One invitation as the repair's form names it: :func:`invite_text`, plus the
    device's redacted serial when another of ``others`` reads the same."""
    text = invite_text(invite)
    same = any(other is not invite and invite_text(other) == text for other in others)
    if same and invite.kind == "device" and invite.device_sn:
        return f"{text} ({redact_serial(invite.device_sn)})"
    return text


_MARKDOWN_SPECIAL: Final = re.compile(r"([\\`*_~\[\]<>])")
# A block marker at the start: a heading, a list item or a rule.
_MARKDOWN_LEADING: Final = re.compile(r"^([#+\-])")
_MARKDOWN_ORDERED: Final = re.compile(r"^(\d+)([.)])")


def markdown_literal(text: str) -> str:
    """``text`` stripped and escaped for a placeholder of a markdown-rendered repair
    description, so a redacted ``***``, an ``_`` or a leading ``#`` or ``1.`` in a
    name shows as written."""
    escaped = _MARKDOWN_SPECIAL.sub(r"\\\1", text.strip())
    escaped = _MARKDOWN_LEADING.sub(r"\\\1", escaped)
    return _MARKDOWN_ORDERED.sub(r"\1\\\2", escaped)


def markdown_list(items: Iterable[str]) -> str:
    """``items`` as a markdown list for a repair description placeholder, one escaped
    ``- item`` line each."""
    return "\n".join(f"- {markdown_literal(item)}" for item in items)


def sync_pending_invites_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], invites: Sequence[CloudInvite] | None
) -> None:
    """Show the invitations the account has not accepted; withdraw the issue when none.

    ``None`` (the invitations could not be read) leaves the issue as it is. Fixable:
    the fix accepts an invitation, or asks every login scope again after the user
    accepted in the eufy app (``repairs.PendingInvitesFix``). The ``invites``
    placeholder names what the issue was raised for (the text shows only the
    account; the fix reads the invitations afresh). Not persistent, so the home names
    and inviters it holds are never stored or put in a diagnostics download. The id
    carries the invitations (:func:`case_issue_id`): an ignore covers those it was given
    for, and a new one shows again. It also carries their login scopes
    (:func:`pending_invites_issue_regions`).
    """
    if invites is None:
        return
    base = pending_invites_issue_base(entry.entry_id)
    issue_id = _pending_invites_issue_id(entry.entry_id, invites) if invites else None
    _replace_case_issues(hass, base, issue_id)
    if issue_id is None:
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_PENDING_INVITES,
        translation_placeholders={
            "account": account_label(entry),
            "invites": invites_text(invites),
        },
        learn_more_url=issue_docs_url(ISSUE_PENDING_INVITES),
    )


def push_not_running_issue_id(entry_id: str) -> str:
    """The account's push-not-running issue: one per entry."""
    return f"{ISSUE_PUSH_NOT_RUNNING}_{entry_id}"


def sync_push_issue(hass: HomeAssistant, entry: ConfigEntry[Any], *, running: bool) -> None:
    """Show the account's push-not-running issue while push is not listening.

    Non-fixable: the library retries by itself, and ``running`` True withdraws it. The
    only placeholder is the account's label. The failure itself is never shown: a
    cloud failure behind it is the account's own ``CloudProblem`` route, and the
    library's text is not passed on.
    """
    issue_id = push_not_running_issue_id(entry.entry_id)
    if running:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_PUSH_NOT_RUNNING,
        translation_placeholders={"account": account_label(entry)},
        learn_more_url=issue_docs_url(ISSUE_PUSH_NOT_RUNNING),
    )


def push_needed_issue_base(entry_id: str) -> str:
    """The base of the account's push-needed issue id, one per entry;
    :func:`case_issue_id` adds the stations."""
    return f"{ISSUE_PUSH_NEEDED}_{entry_id}"


def sync_push_needed_issue(
    hass: HomeAssistant,
    entry: ConfigEntry[Any],
    stations: Iterable[Station],
    *,
    cloud_push: bool,
) -> None:
    """Name the served stations whose detections need cloud push while it is off.

    A station is named when one of its devices with detection entities (a standalone
    camera: itself) is not ``Support.VERIFIED`` in ``Station.local_detections_for``: its
    detections arrive only through cloud push (library guide). Fixable: the fix switches
    the option on. Not persistent; the placeholders are the account's label and the
    stations' device names. The library's reason text is logged at debug, never shown.
    The id carries the stations' redacted serials (:func:`case_issue_id`): an ignore covers
    the stations it was given for.
    """
    base = push_needed_issue_base(entry.entry_id)
    needing: list[str] = []
    serials: list[str] = []
    if not cloud_push:
        for station in stations:
            unverified = False
            for serial, kind in detections.paired_device_kinds(station).items():
                if not detections.has_detection_entities(kind):
                    continue
                evidence = station.local_detections_for(serial)
                if evidence.support is Support.VERIFIED:
                    continue
                unverified = True
                _LOGGER.debug(
                    "Detections of %s on %s need cloud push: %s",
                    redact_serial(serial),
                    redact_serial(station.serial),
                    evidence.source,
                )
            if not unverified:
                continue
            device = _station_device(hass, entry, station.serial)
            label = station_label(device) if device is not None else ""
            needing.append(label or redact_serial(station.serial))
            serials.append(redact_serial(station.serial))
    issue_id = case_issue_id(base, serials) if serials else None
    _replace_case_issues(hass, base, issue_id)
    if issue_id is None:
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_PUSH_NEEDED,
        translation_placeholders={
            "account": account_label(entry),
            "stations": ", ".join(sorted(needing)),
        },
        learn_more_url=issue_docs_url(ISSUE_PUSH_NEEDED),
    )


def lan_reply_blocked_issue_id(entry_id: str) -> str:
    """The account's LAN-reply-blocked issue: one per entry."""
    return f"{ISSUE_LAN_REPLY_BLOCKED}_{entry_id}"


def sync_lan_reply_blocked_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], stations: Iterable[Station]
) -> None:
    """Name the served stations on Home Assistant's own network that connect only through
    eufy's servers.

    A station is named while its ``lan_path`` warns ``PathWarning.LAN_REPLY_BLOCKED``: it
    is on one of this host's networks, but its last link (or the record kept from the last
    run) needed a punch through eufy's servers because its LAN reply did not arrive
    (library guide). One markdown list line per station: the address a firewall rule
    needs, then the device name.
    Not fixable, not persistent. With none named the issue is withdrawn, except an ignored
    one, so an ignore lasts until the entry is removed (:func:`delete_lan_reply_blocked_issue`).
    """
    issue_id = lan_reply_blocked_issue_id(entry.entry_id)
    blocked: list[tuple[tuple[bool, int, str], str]] = []
    for station in stations:
        path = station.lan_path
        if PathWarning.LAN_REPLY_BLOCKED not in path.warnings:
            continue
        device = _station_device(hass, entry, station.serial)
        label = (station_label(device) if device is not None else "") or redact_serial(
            station.serial
        )
        address = path.station_ip
        shown = markdown_literal(label)
        if address:
            blocked.append(((False, int(ip_address(address)), label), f"- {address} ({shown})"))
        else:
            blocked.append(((True, 0, label), f"- {shown}"))
    if not blocked:
        issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
        if issue is None or issue.dismissed_version is None:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        # Not persistent also keeps the addresses out of the issue store and diagnostics.
        translation_key=ISSUE_LAN_REPLY_BLOCKED,
        translation_placeholders={
            "account": account_label(entry),
            # addresses in numeric order, stations without one last
            "stations": "\n".join(line for _, line in sorted(blocked)),
        },
        learn_more_url=FIREWALL_DOCS_URL,
    )


def delete_lan_reply_blocked_issue(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    """Delete the entry's LAN-reply-blocked issue, ignored or not."""
    ir.async_delete_issue(hass, DOMAIN, lan_reply_blocked_issue_id(entry.entry_id))


def variant_reset_issue_id(entry_id: str) -> str:
    """The account's setting-version reset issue: one per entry."""
    return f"{ISSUE_VARIANT_RESET}_{entry_id}"


def sync_variant_reset_issue(
    hass: HomeAssistant,
    entry: ConfigEntry[Any],
    *,
    disable: int,
    enable: int,
    devices: Sequence[str],
    settled: bool,
) -> None:
    """Offer the reset of setting versions while it would disable ``disable`` controls of
    versions the eufy app does not use; ``enable`` controls of the version in use it turns
    on, ``devices`` names where.

    Fixable, not persistent: every setup raises or deletes it, and an ignore survives a
    restart (Home Assistant keeps it with the issue id). At 0 it is deleted, except an
    ignored one while not ``settled`` (a group the library cannot decide, or a disabled
    device): that count covers only part of the rows.
    """
    issue_id = variant_reset_issue_id(entry.entry_id)
    if not disable:
        issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
        if not settled and issue is not None and issue.dismissed_version is not None:
            return
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_VARIANT_RESET,
        translation_placeholders={
            "account": account_label(entry),
            "disable": str(disable),
            "enable": str(enable),
            "devices": markdown_list(devices),
        },
        learn_more_url=issue_docs_url(ISSUE_VARIANT_RESET),
    )


def delete_variant_reset_issue(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    """Delete the entry's setting-version reset issue, ignored or not."""
    ir.async_delete_issue(hass, DOMAIN, variant_reset_issue_id(entry.entry_id))


def mode_holds_detections_issue_prefix(entry_id: str, device_id: str = "") -> str:
    """The prefix of a station's mode-holds-detections issue ids, by its
    device-registry id; without one, the prefix of all of the entry's."""
    station = f"{device_id}_" if device_id else ""
    return f"{ISSUE_MODE_HOLDS_DETECTIONS}_{entry_id}_{station}"


def mode_holds_detections_issue_id(
    entry_id: str, device_id: str, mode: GuardMode | int, devices: Iterable[str]
) -> str:
    """A station's mode-holds-detections issue for one mode and the serials of the
    devices it holds back, by the station's device-registry id and the mode's code: an
    ignore covers that mode and those devices only (:func:`case_issue_id`). The digest is
    of the redacted serials, as a diagnostics download shows them beside the id."""
    return case_issue_id(
        f"{mode_holds_detections_issue_prefix(entry_id, device_id)}{int(mode)}",
        map(redact_serial, devices),
    )


def _is_disarmed(mode: GuardMode | int | None) -> bool:
    """Whether ``mode`` is Off or Disarmed; False for None or a code GuardMode lacks."""
    try:
        return mode is not None and GuardMode(mode).is_disarmed
    except ValueError:
        return False


# More devices undecided at once than this keep the station's issue of the mode in force
# as it is rather than trying each subset of them (2**n ids): a station read in part, not
# a lasting unknown.
_MAX_UNDECIDED: Final = 10


def _undecided(report: DetectionDeliveryReport, config: StationConfig) -> str | None:
    """Why ``report`` is unknown for want of a reading a later check gets: ``"station"``
    for the mode in force or its table (the same for every device of the station),
    ``"device"`` for the device's entry in that table; None when it is decided. A mode
    without per-device actions (Geofencing) and Off or Disarmed decide."""
    if report.delivery is not DetectionDelivery.UNKNOWN:
        return None
    if report.mode is None:
        return "station"
    if _is_disarmed(report.mode):
        return None
    table_of = table_mode(report.mode)
    if table_of is None:
        return None
    table = config.mode_tables.get(table_of)
    if table is None:
        return "station"
    return "device" if table.device(report.device_sn) is None else None


@dataclass(frozen=True, slots=True)
class _Graded:
    """A station's devices with detection entities, as one check reads them."""

    config: StationConfig | None
    held: list[DetectionDeliveryReport]
    """Those the armed mode in force holds back, in paired order."""
    undecided: list[DetectionDeliveryReport]
    """Those whose entry in the mode's table is not reported (:func:`_undecided`)."""
    station_unknown: bool
    """The mode in force or its table is not reported yet."""


def _held_back(station: Station) -> _Graded:
    """Grade ``station``'s devices with detection entities. Each report's reason is
    logged at debug."""
    config = station.config
    held: list[DetectionDeliveryReport] = []
    undecided: list[DetectionDeliveryReport] = []
    station_unknown = False
    for serial, kind in detections.paired_device_kinds(station).items():
        if not detections.has_detection_entities(kind):
            continue
        report = station.detection_delivery(serial, config=config)
        _LOGGER.debug(
            "Detections of %s on %s: %s (%s)",
            redact_serial(serial),
            redact_serial(station.serial),
            report.delivery.value,
            report.reason,
        )
        if report.delivery is DetectionDelivery.NOT_SENT_IN_MODE and not _is_disarmed(report.mode):
            held.append(report)
        elif config is not None:
            why = _undecided(report, config)
            station_unknown = station_unknown or why == "station"
            if why == "device":
                undecided.append(report)
    return _Graded(config, held, undecided, station_unknown)


def _may_still_hold(
    existing: Iterable[str],
    base: tuple[str, str, GuardMode | int],
    graded: _Graded,
) -> bool:
    """Whether one of the station's ``existing`` issue ids can still be the case in force:
    the devices known held back plus some of the undecided ones, in the mode in force
    (``base``: the entry id, the station's device id, the mode). An issue of another mode
    never matches; one of the mode in force does whenever more devices than
    :data:`_MAX_UNDECIDED` are undecided."""
    entry_id, device_id, mode = base
    in_force = f"{mode_holds_detections_issue_prefix(entry_id, device_id)}{int(mode)}_"
    ids = {issue_id for issue_id in existing if issue_id.startswith(in_force)}
    if not ids:
        return False
    if len(graded.undecided) > _MAX_UNDECIDED:
        return True
    held = [report.device_sn for report in graded.held]
    unknown = [report.device_sn for report in graded.undecided]
    for size in range(len(unknown) + 1):
        for extra in combinations(unknown, size):
            devices = [*held, *extra]
            if devices and mode_holds_detections_issue_id(*base, devices) in ids:
                return True
    return False


def sync_mode_holds_detections_issue(
    hass: HomeAssistant, entry: ConfigEntry[Any], stations: Iterable[Station]
) -> None:
    """Name, per station, the devices whose detections the armed mode in force holds back.

    A device with detection entities is named while ``Station.detection_delivery``
    reports ``NOT_SENT_IN_MODE``: its Notification action is off in the mode in force,
    so the station sends none of its detections (library guide § Detections held back
    by the guard mode). Off and Disarmed name no device: a station that sends nothing
    while disarmed is no fault. One issue per station, deleted when it names no device;
    a warning, not fixable (the remedy is in the eufy app), not persistent, and ignorable
    for a mode kept silent on purpose. The issue id carries the mode in force and the
    devices held back (:func:`mode_holds_detections_issue_id`), and each check deletes the
    station's issues of every other mode or set of devices: an ignore covers the mode and
    devices it was given for, and is lost once its mode leaves or the set changes (Home
    Assistant drops the dismissal of a deleted issue), so a device held back later shows
    again. An ignore outlives a reload or restart while that case holds
    (:func:`delete_reload_scoped_issues` keeps it). A station not read in
    full keeps its issues until a check can decide: no configuration yet, the mode in
    force or its table not reported, or an issue that the devices known held back plus
    some of those without an entry in the table (:func:`_may_still_hold`) can still
    match. Otherwise the devices known held back decide, so a device that stays unknown,
    such as one on a channel the cloud lists for several devices, never freezes the
    repair: it is raised, replaced or withdrawn as for a station read in full.
    Placeholders: the station, the mode in force, the devices, and the armed modes that
    send any of them in the station's order; with none, the ``_nowhere`` text, which
    names no mode.

    With the entry's ``CONF_MODE_HOLDS_DETECTIONS_REPAIR`` option off, the entry's issues of
    every station and mode are deleted, ignored ones too, and none is raised.
    """
    if entry.options.get(CONF_MODE_HOLDS_DETECTIONS_REPAIR, True) is False:
        prefix = mode_holds_detections_issue_prefix(entry.entry_id)
        off = [
            off_id
            for domain, off_id in ir.async_get(hass).issues
            if domain == DOMAIN and off_id.startswith(prefix)
        ]
        for off_id in off:
            ir.async_delete_issue(hass, DOMAIN, off_id)
        return
    for station in stations:
        device = _station_device(hass, entry, station.serial)
        if device is None:
            _LOGGER.debug(
                "Station %s has no registered device; no mode-holds-detections issue",
                redact_serial(station.serial),
            )
            continue
        graded = _held_back(station)
        config, held = graded.config, graded.held
        if config is None or graded.station_unknown:
            # Not read yet: its issues stay for the check once it is.
            continue
        prefix = mode_holds_detections_issue_prefix(entry.entry_id, device.id)
        existing = [
            other
            for domain, other in ir.async_get(hass).issues
            if domain == DOMAIN and other.startswith(prefix)
        ]
        in_force = next(
            (report.mode for report in (*held, *graded.undecided) if report.mode is not None),
            None,
        )
        if (
            graded.undecided
            and existing
            and in_force is not None
            and _may_still_hold(existing, (entry.entry_id, device.id, in_force), graded)
        ):
            # An issue that may still be the case once the undecided devices are read.
            continue
        mode = held[0].mode if held else None
        issue_id = (
            None
            if mode is None
            else mode_holds_detections_issue_id(
                entry.entry_id, device.id, mode, (report.device_sn for report in held)
            )
        )
        _replace_case_issues(hass, prefix, issue_id)
        if issue_id is None:
            continue
        # NOT_SENT_IN_MODE is read from a configuration, for a known mode.
        assert config is not None and mode is not None
        sending = {m for report in held for m in report.sending_modes if not m.is_disarmed}
        names = []
        for report in held:
            row = _station_device(hass, entry, report.device_sn)
            label = station_label(row) if row is not None else ""
            names.append(label or redact_serial(report.device_sn))
        placeholders = {
            "station": station_label(device),
            "mode": config.mode_name(mode),
            "devices": ", ".join(names),
        }
        if sending:
            placeholders["sending_modes"] = ", ".join(
                config.mode_name(m) for m in config.mode_tables if m in sending
            )
        key = ISSUE_MODE_HOLDS_DETECTIONS if sending else ISSUE_MODE_HOLDS_DETECTIONS_NOWHERE
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=key,
            translation_placeholders=placeholders,
            learn_more_url=issue_docs_url(key),
        )
