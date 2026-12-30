"""Config flow: add a eufy account, replace its password or sign in again, set its options."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from ipaddress import IPv4Address
from types import MappingProxyType
from typing import Any, Final

import probatio as vol
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_EMAIL, CONF_HOST, CONF_NAME, CONF_PASSWORD, UnitOfTime
from homeassistant.core import callback
from homeassistant.data_entry_flow import UnknownFlow, section
from homeassistant.generated.countries import COUNTRIES
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.selector import (
    BooleanSelector,
    CountrySelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from eufy_home_security import (
    DEFAULT_STATION_SESSIONS,
    IMAGE_SOURCES,
    MIN_STATION_SESSIONS,
    STATION_SESSION_LIMIT,
    AuthenticationError,
    CloudApiError,
    EufySecurityError,
    ImageSource,
    KeyExchangeRefusedError,
    LoginChallengeError,
    NoCachedSessionError,
    SessionReplacedError,
    StorageError,
    async_forget_account,
    redact_serial,
)
from eufy_home_security.cloud.const import REKEY_CODES, CloudCode, scope_country
from eufy_home_security.station import MANAGED_ALARM_MAX_DURATION_S

from . import errors, history, runtime
from .const import (
    CONF_ALARM_TIMEOUT,
    CONF_CAMERA_IMAGE,
    CONF_CAPTCHA_ANSWER,
    CONF_CLOUD_PUSH,
    CONF_COUNTRY,
    CONF_DETECTION_HOLD,
    CONF_EVENT_HISTORY_DAYS,
    CONF_EVENT_VIDEOS,
    CONF_EXTRA_COUNTRIES,
    CONF_FAST_ACTIVITY_POLL,
    CONF_FAST_ACTIVITY_POLL_INTERVAL,
    CONF_FULL_RESOLUTION_CAPTURE,
    CONF_LIVE_SNAPSHOT,
    CONF_MODE_HOLDS_DETECTIONS_REPAIR,
    CONF_NEW_CAPTCHA,
    CONF_RECORD_LENGTH,
    CONF_REFRESH_KEYFRAME,
    CONF_REPEAT_ALARM_TEST,
    CONF_REPEAT_ALARM_TEST_DURATION,
    CONF_SCAN_REGIONS,
    CONF_SESSION_PROBE,
    CONF_STATION_HOSTS,
    CONF_STATION_SESSIONS,
    CONF_VERIFY_CODE,
    CONF_WEBRTC_STATIONS,
    DATA_OPENED_BY,
    DATA_PASSWORD_REFUSED,
    DATA_SCOPE,
    DEFAULT_ALARM_TIMEOUT_MINUTES,
    DEFAULT_CAMERA_IMAGE,
    DEFAULT_DETECTION_HOLD_SECONDS,
    DEFAULT_EVENT_HISTORY_DAYS,
    DEFAULT_FAST_ACTIVITY_POLL_SECONDS,
    DEFAULT_RECORD_LENGTH_SECONDS,
    DEFAULT_REFRESH_KEYFRAME,
    DEFAULT_REPEAT_ALARM_TEST_SECONDS,
    DOMAIN,
    ERROR_CANNOT_CONNECT,
    ERROR_CAPTCHA_EXPIRED,
    ERROR_CAPTCHA_MISSING,
    ERROR_COUNTRY_PASSWORD,
    ERROR_COUNTRY_REFUSED,
    ERROR_INVALID_AUTH,
    ERROR_INVALID_CAPTCHA,
    ERROR_INVALID_EMAIL,
    ERROR_INVALID_VERIFY_CODE,
    ERROR_NEW_COUNTRY_REFUSED,
    ERROR_PASSWORD_NEEDED,
    ERROR_SESSION_REJECTED_KEPT,
    ERROR_SESSION_REPLACED,
    ERROR_SIGN_INS_SPENT,
    ISSUE_KEY_REJECTED,
    ISSUE_SESSION_REFUSED,
    MAX_ALARM_TIMEOUT_MINUTES,
    MAX_DETECTION_HOLD_SECONDS,
    MAX_EVENT_HISTORY_DAYS,
    MAX_FAST_ACTIVITY_POLL_SECONDS,
    MAX_RECORD_LENGTH_SECONDS,
    MAX_REFRESH_KEYFRAME,
    MIN_ALARM_TIMEOUT_MINUTES,
    MIN_DETECTION_HOLD_SECONDS,
    MIN_FAST_ACTIVITY_POLL_SECONDS,
    MIN_RECORD_LENGTH_SECONDS,
    OPTIONS_ERROR_INVALID_STATION_HOST,
    OPTIONS_SECTION_ACCESSORY_SIRENS,
    OPTIONS_SECTION_CAMERA_ACTIVITY,
    OPTIONS_SECTION_CAMERA_IMAGES,
    OPTIONS_SECTION_DETECTIONS,
    OPTIONS_SECTION_EUFY_ACCOUNT,
    OPTIONS_SECTION_EXPERIMENTAL,
    OPTIONS_SECTION_HISTORY,
    OPTIONS_SECTION_LIVE_VIEW,
    OPTIONS_SECTION_MORE_COUNTRIES,
    OPTIONS_STEP_INIT,
    OPTIONS_STEP_STATION_HOST,
    OPTIONS_STEP_STATION_HOSTS,
    STEP_CAPTCHA,
    STEP_CAPTCHA_NO_PICTURE,
    STEP_REAUTH_CONFIRM,
    STEP_REAUTH_COUNTRY,
    STEP_REAUTH_COUNTRY_PASSWORD,
    STEP_REAUTH_TAKE_OVER,
    STEP_RECONFIGURE,
    STEP_USER,
    STEP_VERIFY_CODE,
    CameraImageMode,
)
from .country_names import country_name

_LOGGER = logging.getLogger(__name__)

CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL)),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        # Optional: empty means Home Assistant's country (runtime.login_country).
        vol.Optional(CONF_COUNTRY): CountrySelector(),
    }
)

# The abort of a sign-in to a country that is none of the account's any more.
_COUNTRY_REMOVED: Final = "country_removed"

REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)

# Optional on purpose: an empty field means the saved password.
RECONFIGURE_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)

VERIFY_CODE_SCHEMA = vol.Schema(
    {vol.Required(CONF_VERIFY_CODE): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))}
)

# Both optional: the frontend keeps Submit disabled while a required field is empty, and
# the new-picture switch must submit on its own.
CAPTCHA_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_CAPTCHA_ANSWER): TextSelector(
            TextSelectorConfig(type=TextSelectorType.TEXT)
        ),
        vol.Optional(CONF_NEW_CAPTCHA, default=False): BooleanSelector(),
    }
)

# The only pictures put into the captcha step's markdown description, matched whole
# after whitespace is removed (base64 wrapped at 76 columns decodes the same).
_CAPTCHA_IMAGE: Final = re.compile(r"data:image/(png|jpeg|gif);base64,[A-Za-z0-9+/=]+")
# What a refused picture's log line may name of its data URI prefix.
_PICTURE_PREFIX: Final = re.compile(r"[A-Za-z0-9/;:+.-]{1,40}")
_BASE64: Final = re.compile(r"[A-Za-z0-9+/=]*")


def _shown_picture(image: str) -> str | None:
    """``image`` without whitespace when it is a whole image data URI, else None.

    A refused picture is logged at DEBUG by its shape only (length, the data URI prefix
    when it looks like one, whitespace and characters outside base64), never its content.
    """
    compact = "".join(image.split())
    if _CAPTCHA_IMAGE.fullmatch(compact):
        return compact
    head, comma, body = compact.partition(",")
    if not comma:
        prefix, body = "none", compact
    else:
        prefix = head if _PICTURE_PREFIX.fullmatch(head) else "other"
    _LOGGER.debug(
        "eufy's captcha picture is not shown: %d chars, prefix %s, whitespace %s, "
        "outside base64 %s",
        len(image),
        prefix,
        compact != image,
        not _BASE64.fullmatch(body),
    )
    return None


def _whole(unit: UnitOfTime, low: int, high: int) -> NumberSelector:
    """A whole-number box from ``low`` to ``high`` in ``unit``."""
    return NumberSelector(
        NumberSelectorConfig(
            min=low, max=high, step=1, mode=NumberSelectorMode.BOX, unit_of_measurement=unit
        )
    )


# The longest repeated alarm test, in whole seconds (the library's bound).
MAX_REPEAT_ALARM_TEST_SECONDS = int(MANAGED_ALARM_MAX_DURATION_S)

# The entry's twenty-one options, flat, in form order. Read once at setup, so a change
# applies on the reload, except the recording length and the sessions per HomeBase.
# Ranges and defaults of the sessions are the library's; an empty country means Home
# Assistant's; each extra country is one more sign-in (a change of either country
# option asks every login scope once).
OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_DETECTION_HOLD, default=DEFAULT_DETECTION_HOLD_SECONDS): _whole(
            UnitOfTime.SECONDS, MIN_DETECTION_HOLD_SECONDS, MAX_DETECTION_HOLD_SECONDS
        ),
        vol.Required(CONF_ALARM_TIMEOUT, default=DEFAULT_ALARM_TIMEOUT_MINUTES): _whole(
            UnitOfTime.MINUTES, MIN_ALARM_TIMEOUT_MINUTES, MAX_ALARM_TIMEOUT_MINUTES
        ),
        vol.Required(CONF_MODE_HOLDS_DETECTIONS_REPAIR, default=True): BooleanSelector(),
        vol.Required(CONF_REPEAT_ALARM_TEST, default=False): BooleanSelector(),
        vol.Required(
            CONF_REPEAT_ALARM_TEST_DURATION, default=DEFAULT_REPEAT_ALARM_TEST_SECONDS
        ): _whole(UnitOfTime.SECONDS, 1, MAX_REPEAT_ALARM_TEST_SECONDS),
        vol.Required(CONF_FAST_ACTIVITY_POLL, default=False): BooleanSelector(),
        vol.Required(
            CONF_FAST_ACTIVITY_POLL_INTERVAL, default=DEFAULT_FAST_ACTIVITY_POLL_SECONDS
        ): _whole(
            UnitOfTime.SECONDS, MIN_FAST_ACTIVITY_POLL_SECONDS, MAX_FAST_ACTIVITY_POLL_SECONDS
        ),
        vol.Required(CONF_CAMERA_IMAGE, default=DEFAULT_CAMERA_IMAGE.value): SelectSelector(
            SelectSelectorConfig(
                options=[mode.value for mode in CameraImageMode],
                translation_key=CONF_CAMERA_IMAGE,
                mode=SelectSelectorMode.LIST,
            )
        ),
        vol.Required(CONF_REFRESH_KEYFRAME, default=DEFAULT_REFRESH_KEYFRAME): NumberSelector(
            NumberSelectorConfig(
                min=1, max=MAX_REFRESH_KEYFRAME, step=1, mode=NumberSelectorMode.BOX
            )
        ),
        vol.Required(CONF_LIVE_SNAPSHOT, default=False): BooleanSelector(),
        vol.Required(CONF_FULL_RESOLUTION_CAPTURE, default=False): BooleanSelector(),
        vol.Required(CONF_STATION_SESSIONS, default=DEFAULT_STATION_SESSIONS): NumberSelector(
            NumberSelectorConfig(
                min=MIN_STATION_SESSIONS,
                max=STATION_SESSION_LIMIT,
                step=1,
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Required(CONF_RECORD_LENGTH, default=DEFAULT_RECORD_LENGTH_SECONDS): _whole(
            UnitOfTime.SECONDS, MIN_RECORD_LENGTH_SECONDS, MAX_RECORD_LENGTH_SECONDS
        ),
        vol.Required(CONF_EVENT_HISTORY_DAYS, default=DEFAULT_EVENT_HISTORY_DAYS): _whole(
            UnitOfTime.DAYS, 0, MAX_EVENT_HISTORY_DAYS
        ),
        vol.Required(CONF_EVENT_VIDEOS, default=False): BooleanSelector(),
        vol.Optional(CONF_COUNTRY, default=""): CountrySelector(),
        vol.Required(CONF_SESSION_PROBE, default=True): BooleanSelector(),
        vol.Required(CONF_CLOUD_PUSH, default=False): BooleanSelector(),
        vol.Optional(CONF_EXTRA_COUNTRIES, default=list): SelectSelector(
            SelectSelectorConfig(
                options=sorted(COUNTRIES), multiple=True, mode=SelectSelectorMode.DROPDOWN
            )
        ),
        vol.Required(CONF_SCAN_REGIONS, default=False): BooleanSelector(),
        vol.Required(CONF_WEBRTC_STATIONS, default=False): BooleanSelector(),
    }
)
# The form's collapsible sections, in form order: each option of OPTIONS_SCHEMA in
# exactly one, in schema order. All start collapsed.
OPTIONS_SECTIONS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        OPTIONS_SECTION_DETECTIONS: (
            CONF_DETECTION_HOLD,
            CONF_ALARM_TIMEOUT,
            CONF_MODE_HOLDS_DETECTIONS_REPAIR,
        ),
        OPTIONS_SECTION_ACCESSORY_SIRENS: (
            CONF_REPEAT_ALARM_TEST,
            CONF_REPEAT_ALARM_TEST_DURATION,
        ),
        OPTIONS_SECTION_CAMERA_ACTIVITY: (
            CONF_FAST_ACTIVITY_POLL,
            CONF_FAST_ACTIVITY_POLL_INTERVAL,
        ),
        OPTIONS_SECTION_CAMERA_IMAGES: (
            CONF_CAMERA_IMAGE,
            CONF_REFRESH_KEYFRAME,
            CONF_LIVE_SNAPSHOT,
            CONF_FULL_RESOLUTION_CAPTURE,
        ),
        OPTIONS_SECTION_LIVE_VIEW: (CONF_STATION_SESSIONS, CONF_RECORD_LENGTH),
        OPTIONS_SECTION_HISTORY: (CONF_EVENT_HISTORY_DAYS, CONF_EVENT_VIDEOS),
        OPTIONS_SECTION_EUFY_ACCOUNT: (CONF_COUNTRY, CONF_SESSION_PROBE, CONF_CLOUD_PUSH),
        OPTIONS_SECTION_MORE_COUNTRIES: (CONF_EXTRA_COUNTRIES, CONF_SCAN_REGIONS),
        OPTIONS_SECTION_EXPERIMENTAL: (CONF_WEBRTC_STATIONS,),
    }
)


def _options_form_schema() -> vol.Schema:
    """OPTIONS_SCHEMA grouped into OPTIONS_SECTIONS.

    A section marker has no default: the frontend fills a section that has one from
    that default and never reads its fields' saved values.
    """
    fields = {str(marker): (marker, selector) for marker, selector in OPTIONS_SCHEMA.schema.items()}
    return vol.Schema(
        {
            vol.Required(name): section(
                vol.Schema(dict(fields[key] for key in keys)), {"collapsed": True}
            )
            for name, keys in OPTIONS_SECTIONS.items()
        }
    )


OPTIONS_FORM_SCHEMA = _options_form_schema()
# Options applied to the running entry without a reload: the recording length is read
# at each record action.
_LIVE_OPTIONS = frozenset({CONF_STATION_SESSIONS, CONF_RECORD_LENGTH})


_LIMITED_BROADCAST: Final = IPv4Address("255.255.255.255")
_REMOVE_KEY_OVERRIDE: Final = "remove_key_override"


def _station_host(text: str) -> str | None:
    """``text`` as a station address to store: an IPv4 unicast address, else None.

    The library's discovery is IPv4 only and sends to the address as given, so a host
    name or an IPv6 address never reaches a station.
    """
    try:
        address = IPv4Address(text)
    except ValueError:
        return None
    if (
        address.is_unspecified
        or address.is_loopback
        or address.is_multicast
        or address == _LIMITED_BROADCAST
    ):
        return None
    return str(address)


def _camera_image_placeholders() -> dict[str, str]:
    """The camera image description's timings, from the library's image source data.

    The English around them relies on facts tests/test_options_flow.py pins: neither
    source wakes a camera, the trigger frame needs a recording, and the thumbnail is
    not high resolution.
    """
    return {
        "thumbnail_seconds": f"{IMAGE_SOURCES[ImageSource.THUMBNAIL].typical_seconds:g}",
        "hd_seconds": f"{IMAGE_SOURCES[ImageSource.TRIGGER_FRAME].typical_seconds:g}",
    }


# The flow's step for each challenge kind it answers.
_CHALLENGE_STEPS: Final[Mapping[str, str]] = MappingProxyType(
    {"verify_code": STEP_VERIFY_CODE, "captcha": STEP_CAPTCHA}
)


def _challenge_step(err: LoginChallengeError) -> str | None:
    """The flow's step that answers ``err``; None for a kind it has no step for."""
    return _CHALLENGE_STEPS.get(err.kind)


def _sign_in_error(err: EufySecurityError, scope: str | None) -> str:
    """The form error of a sign-in to ``scope``; ``_COUNTRY_REMOVED`` when the account has no
    such scope any more."""
    if scope is not None and isinstance(err, NoCachedSessionError):
        return _COUNTRY_REMOVED
    country = scope is not None and scope_country(scope) is not None
    if country and isinstance(err, CloudApiError) and not isinstance(err, KeyExchangeRefusedError):
        return ERROR_COUNTRY_REFUSED
    key = errors.flow_error_key(err)
    return ERROR_COUNTRY_PASSWORD if country and key == ERROR_INVALID_AUTH else key


def _picture_lapsed(err: CloudApiError) -> bool:
    """Whether a captcha answer's ``err`` is the gateway no longer knowing the key identity
    the picture came under (HTTP 463, body 4404): the library dropped that identity, so
    the answer needs a new picture.

    A re-key the library already retried (``KeyExchangeRefusedError``) and every other
    cloud error, a refused extra-country scope included, are not: a new picture would
    only cost another sign-in.
    """
    return not isinstance(err, KeyExchangeRefusedError) and err.code in REKEY_CODES


@dataclass(frozen=True)
class _Ask:
    """eufy asks (again): show the challenge step ``step`` with ``errors``, the client held."""

    step: str
    errors: dict[str, str]


@dataclass(frozen=True)
class _Kept:
    """Signed in, but a new account's device list failed: show the credentials form with
    ``error``, the client held. The same credentials then ask only for the list again."""

    error: str


# What an answer, a picture fetch or a device list leads to: signed in (None), a challenge
# step to show (_Ask), the credentials form with the client held (_Kept), or the form error
# key for the source's own form (the held client is released).
_Outcome = _Ask | _Kept | str | None


def _asked(
    pending: runtime.PendingVerification, err: LoginChallengeError, answered: str | None
) -> _Ask | str:
    """The step ``err`` leads to after an answer from step ``answered`` (None: no answer).

    The same kind again means eufy did not take the answer, for a captcha only with
    eufy's wrong-answer code (100033, a new picture with it): another login scope's own
    captcha after an accepted answer (100032) shows with no error, as does another kind,
    the next step. A kind without a step is a form error key.
    """
    step = _challenge_step(err)
    if step is None:
        return errors.flow_error_key(err)
    pending.take(err)
    if step != answered:
        return _Ask(step, {})
    if step == STEP_CAPTCHA:
        if err.code != CloudCode.LOGIN_CAPTCHA_ERROR:
            return _Ask(step, {})
        return _Ask(step, {CONF_CAPTCHA_ANSWER: ERROR_INVALID_CAPTCHA})
    return _Ask(step, {"base": ERROR_INVALID_VERIFY_CODE})


def _session_placeholders() -> dict[str, str]:
    """The sessions per HomeBase description's numbers, from the library's budget constants."""
    return {
        "min_sessions": str(MIN_STATION_SESSIONS),
        "max_sessions": str(STATION_SESSION_LIMIT),
        "default_sessions": str(DEFAULT_STATION_SESSIONS),
        # The station session carries the first live view; one session is for event images.
        "default_live": str(DEFAULT_STATION_SESSIONS - 1),
    }


class EufyHomeSecurityConfigFlow(ConfigFlow, domain=DOMAIN):
    """One entry per eufy account, identified by the normalised e-mail."""

    VERSION = 2
    MINOR_VERSION = 2

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> EufyHomeSecurityOptionsFlow:
        """The entry's options flow, which reads the entry through its own property."""
        del config_entry  # the flow reaches it as self.config_entry, after init
        return EufyHomeSecurityOptionsFlow()

    def __init__(self) -> None:
        """Start with no password held, no take-over pending and no entry unloaded by this flow."""
        # The typed password, held only while the take-over confirmation is shown
        # and cleared as soon as that step submits. None means the saved password
        # (a reconfigure submit with the field left empty). Never entry.data, a log
        # line or a form suggestion.
        self._held_password: str | None = None
        # Whether a take-over confirmation is being shown: the guard that says the
        # take-over step was reached through a submit, not opened on its own.
        self._take_over_pending = False
        # Reauth only: the one login scope to sign in to, fixed when the dialog opens, so a
        # later refusal of another country never moves this sign-in; and the issue key of the
        # repair whose fix opened the dialog.
        self._scope: str | None = None
        self._opened_by: str | None = None
        # Whether that one country needs a typed password: eufy refused the saved one for it, or
        # none is saved. Kept for the rest of the dialog: the library's own record of it goes
        # with the country's next answer.
        self._needs_password = False
        # Whether this flow unloaded the entry, so a failed attempt reloads it.
        self._unloaded_entry = False
        # A sign-in waiting for the two-step code or a captcha, or for a device list eufy
        # refused, its client held open; and the credentials of the account being added
        # (the user step only), the password only while that client is held.
        self._pending: runtime.PendingVerification | None = None
        self._new_account: str | None = None
        self._new_password: str | None = None
        self._new_country = ""
        # Whether an answer or a picture fetch is running on the held client, and
        # whether Home Assistant removed the flow (the dialog closed): a removal during
        # one leaves closing the client to it.
        self._acting = False
        self._removed = False

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Log in once and cache the session, then create the entry.

        The e-mail is normalised, since it is the entry's unique id and the library's
        account name; the password goes to the library exactly as typed and nowhere
        else. The flow's instance claims no station. The discover puts the device
        list in the account store too, so the entry set up next builds without a fetch.

        Every refusal that can be decided locally comes before the sign-in, because each sign-in
        spends from eufy's small login budget: an empty e-mail, an account already set up, and an
        address the library refuses (``ValueError``) build nothing or send nothing. A two-step
        verification code or a captcha challenge keeps the client open and moves to the code or
        captcha step. A session eufy refuses right after the sign-in keeps the client open too:
        the same credentials then ask only for the device list again (:meth:`_async_resubmit`).
        Any other library error from the sign-in becomes a form error through
        ``errors.flow_error_key``; any other exception is a bug and propagates. The re-shown form
        suggests the e-mail as typed, never the password.
        """
        form_errors: dict[str, str] = {}
        schema = self.add_suggested_values_to_schema(
            CREDENTIALS_SCHEMA, {CONF_COUNTRY: self.hass.config.country}
        )
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip().lower()
            country = str(user_input.get(CONF_COUNTRY) or "")
            if not email:
                form_errors[CONF_EMAIL] = ERROR_INVALID_EMAIL
            elif (
                again := await self._async_resubmit(email, user_input[CONF_PASSWORD], country)
            ) is not None:
                return again
            else:
                await self.async_set_unique_id(email)
                self._abort_if_unique_id_configured()
                try:
                    eufy = runtime.build_client(
                        self.hass,
                        email,
                        user_input[CONF_PASSWORD],
                        claims=None,
                        country=runtime.login_country(self.hass, {CONF_COUNTRY: country}),
                    )
                except ValueError:
                    form_errors[CONF_EMAIL] = ERROR_INVALID_EMAIL
                else:
                    challenge: LoginChallengeError | None = None
                    step: str | None = None
                    kept = False
                    try:
                        await eufy.async_login()
                        await eufy.async_discover()
                    except LoginChallengeError as err:
                        step = _challenge_step(err)
                        if step is not None:
                            challenge = err
                        else:
                            form_errors["base"] = errors.flow_error_key(err)
                    except EufySecurityError as err:
                        kept = errors.is_session_refusal(err) and not self._removed
                        form_errors["base"] = (
                            ERROR_SESSION_REJECTED_KEPT if kept else errors.flow_error_key(err)
                        )
                    finally:
                        if self._removed or (challenge is None and not kept):
                            await eufy.async_close()
                    if self._removed:
                        # Closed while eufy answered: no entry and no later step follows.
                        await runtime.async_forget_unused_account(self.hass, email)
                        raise UnknownFlow
                    if challenge is not None or kept:
                        self._new_account = email
                        self._new_password = user_input[CONF_PASSWORD]
                        self._new_country = country
                    if challenge is not None and step is not None:
                        self._pending = runtime.PendingVerification.for_challenge(
                            eufy, challenge, reauthenticate_with=None, take_over=False
                        )
                        return self._challenge_form(_Ask(step, {}))
                    if not form_errors:
                        return self._create_account_entry(email, country)
                    if kept:
                        self._pending = runtime.PendingVerification(eufy)
                    else:
                        # No entry holds this account, so nothing else would ever forget
                        # what the sign-in cached. Only after the close, which saves
                        # the client's document. The hold-offs and the install identity
                        # stay, so the login budget is not reset; and with no cached
                        # session the next submit checks the typed password with eufy.
                        await self.async_set_unique_id(None)  # the store is not in use
                        await async_forget_account(
                            runtime.cache_store(self.hass, email), keep_install_identity=True
                        )
            schema = self.add_suggested_values_to_schema(
                CREDENTIALS_SCHEMA, {CONF_EMAIL: user_input[CONF_EMAIL], CONF_COUNTRY: country}
            )
        return self.async_show_form(step_id=STEP_USER, data_schema=schema, errors=form_errors)

    async def _async_resubmit(
        self, email: str, password: str, country: str
    ) -> ConfigFlowResult | None:
        """A submit of the credentials form while a refused session's client is held.

        The same credentials ask only for the device list again, on that client, without a
        sign-in; a second submit meanwhile shows the form and sends nothing. Other
        credentials close and forget it, and None lets the user step sign in with them;
        None too when no client is held.
        """
        pending = self._pending
        if pending is None:
            return None
        if self._acting:
            return self._new_account_form(ERROR_SESSION_REJECTED_KEPT)
        if (email, password, country) == (
            self._new_account,
            self._new_password,
            self._new_country,
        ):
            return await self._async_answer(lambda: self._async_list_devices(pending, again=True))
        await self._async_forget_new_account()
        if self._removed:
            raise UnknownFlow  # closed meanwhile: no sign-in for it
        return None

    def _new_account_form(self, error: str) -> ConfigFlowResult:
        """The credentials form with ``error``, for the account being added."""
        return self.async_show_form(
            step_id=STEP_USER,
            data_schema=self.add_suggested_values_to_schema(
                CREDENTIALS_SCHEMA,
                {CONF_EMAIL: self._new_account, CONF_COUNTRY: self._new_country},
            ),
            errors={"base": error},
        )

    async def _async_forget_new_account(self) -> None:
        """Close the held client, then forget what its sign-in cached: no entry holds it."""
        email = self._new_account or ""
        await self._async_release_pending()
        await self.async_set_unique_id(None)  # the store is not in use
        await async_forget_account(
            runtime.cache_store(self.hass, email), keep_install_identity=True
        )

    def _create_account_entry(self, email: str, country: str) -> ConfigFlowResult:
        """The new account's entry; a login country the user picked becomes its option."""
        return self.async_create_entry(
            title=email,
            data={CONF_EMAIL: email},
            options={CONF_COUNTRY: country} if country else {},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """A sign-in only the user can make: a rejected or missing password, or the one country
        the init data names."""
        self._scope = entry_data.get(DATA_SCOPE)
        self._opened_by = entry_data.get(DATA_OPENED_BY)
        self._needs_password = entry_data.get(DATA_PASSWORD_REFUSED) is True
        return await self._async_source_start()

    def _flow_entry(self) -> ConfigEntry:
        """The entry this flow is about, by source: each getter raises for the other."""
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return self._get_reauth_entry()

    async def _async_reauthenticate(
        self, entry: ConfigEntry, password: str | None, *, take_over: bool
    ) -> str | None:
        """One real login on the account store, with ``password`` or, for None, the saved one.

        Returns None on success, ``STEP_REAUTH_TAKE_OVER`` when another client holds
        the session and ``take_over`` is False, ``STEP_VERIFY_CODE`` or ``STEP_CAPTCHA``
        when eufy asks for the two-step code or a captcha (the client stays open in
        ``self._pending`` and the entry stays unloaded), or a form error key.

        Under ``entry.setup_lock`` (which waits out a setup in progress) the entry is
        unloaded first, so two clients never write the same store; an entry that does
        not reach NOT_LOADED is refused before a sign-in is spent. A typed password goes
        through ``async_reauthenticate`` (``async_login`` on a warm cache would not
        check it), the saved one through ``runtime.async_login_with_saved_password``.
        One call per submit, no retry; a failed take-over leaves the session-replaced
        latch set. The sign-in goes to the flow's login scope, a take-over to the login
        country, whose session it takes back; ``_COUNTRY_REMOVED`` when the account has no
        such scope any more. A saved password eufy refused for that one country is not sent
        there again: repeated failed sign-ins lock the account.
        """
        scope = None if take_over else self._scope
        async with entry.setup_lock:
            if entry.state is not ConfigEntryState.NOT_LOADED:
                if not entry.state.recoverable:
                    return ERROR_CANNOT_CONNECT
                await self.hass.config_entries.async_unload(entry.entry_id, _lock=False)
                self._unloaded_entry = True
            if entry.state is not ConfigEntryState.NOT_LOADED:
                # Never two live instances on one store, and no sign-in spent beside one.
                return ERROR_CANNOT_CONNECT
            eufy = runtime.build_client(
                self.hass,
                entry.data[CONF_EMAIL],
                password,
                claims=None,
                country=runtime.login_countries(self.hass, entry.options),
            )
            held = False
            new_country, refused_before = runtime.login_country(self.hass, entry.options), True
            try:
                if (
                    scope is not None
                    and self._country() is not None
                    and password is None
                    and (
                        self._needs_password
                        or not await runtime.async_saved_password_usable(eufy, scope)
                    )
                ):
                    self._needs_password = True
                    return ERROR_PASSWORD_NEEDED
                # The session that repair is about came with a code; a waiting country's own
                # reason tells whether eufy asks a question there.
                asks = self._opened_by == ISSUE_SESSION_REFUSED
                if not await runtime.async_answer_fits(eufy, scope, asks=asks):
                    return ERROR_SIGN_INS_SPENT
                refused_before = await runtime.async_new_country_refused(eufy, new_country)
                if password is None:
                    if not await runtime.async_login_with_saved_password(
                        eufy, take_over=take_over, scope=scope
                    ):
                        return STEP_REAUTH_TAKE_OVER
                else:
                    await eufy.async_reauthenticate(password, take_over=take_over, scope=scope)
            except LoginChallengeError as err:
                step = _challenge_step(err)
                if step is None or self._removed:  # a closed dialog cannot be answered
                    return errors.flow_error_key(err)
                held = True
                self._pending = runtime.PendingVerification.for_challenge(
                    eufy, err, reauthenticate_with=password, take_over=take_over, scope=scope
                )
                return step
            except SessionReplacedError:
                return ERROR_SESSION_REPLACED if take_over else STEP_REAUTH_TAKE_OVER
            except EufySecurityError as err:
                return self._sign_in_failed(
                    err,
                    scope,
                    saved=password is None,
                    new_refused=not refused_before
                    and await runtime.async_new_country_refused(eufy, new_country),
                )
            finally:
                if not held:
                    await eufy.async_close()
        return None

    def _sign_in_failed(
        self, err: EufySecurityError, scope: str | None, *, saved: bool, new_refused: bool
    ) -> str:
        """The form error of a sign-in to ``scope`` with the ``saved`` or a typed password.

        ``new_refused``: it was the new login country that eufy refused. The next sign-in
        without a scope then goes to the one still in use, where the same password can be right.
        """
        if scope is None and new_refused:
            # A setup that failed before its list still holds the options' request to ask every
            # country, which would sign in to the refused one again.
            runtime.take_rescan_at_setup(self.hass, self._flow_entry().entry_id)
            return ERROR_NEW_COUNTRY_REFUSED
        key = _sign_in_error(err, scope)
        if saved and key == ERROR_COUNTRY_PASSWORD:
            self._needs_password = True
        return key

    async def _async_submit(
        self, entry: ConfigEntry, password: str | None, *, take_over: bool
    ) -> ConfigFlowResult:
        """The one submit path of reauth_confirm, reconfigure and reauth_take_over.

        Success reloads the entry and aborts; Home Assistant picks the reason by
        source, ``reauth_successful`` or ``reconfigure_successful``.
        No ``data=``: the password lives in the
        account store, never in entry.data. When another client holds the session
        the password is held, the entry is brought back (local control while the
        user decides) and the take-over step is shown. That branch cannot occur
        with ``take_over=True``: the runtime helper and the library both take the
        session back then, so the login either runs or fails with a form error. Any
        other outcome brings the entry back and re-shows the source's form.
        """
        errors.forget_sign_in_form(self.hass, self.flow_id)
        outcome = await self._async_reauthenticate(entry, password, take_over=take_over)
        _LOGGER.debug(
            "Sign-in from the %s flow: %s", self.source, "signed in" if outcome is None else outcome
        )
        if outcome is None:
            return self._signed_in(entry, None if take_over else self._scope)
        if outcome == _COUNTRY_REMOVED:
            return self._country_removed(entry)
        if outcome in (STEP_VERIFY_CODE, STEP_CAPTCHA):
            return self._challenge_form(_Ask(outcome, {}))
        if outcome == STEP_REAUTH_TAKE_OVER:
            self._held_password = password
            self._take_over_pending = True
            self._reload_if_unloaded(entry)
            return await self.async_step_reauth_take_over()
        self._reload_if_unloaded(entry)
        return self._credentials_form(entry, {"base": outcome})

    def _signed_in(self, entry: ConfigEntry, scope: str | None) -> ConfigFlowResult:
        """eufy accepted the sign-in to ``scope``: withdraw that country's session-refused
        repair, reload, finish."""
        errors.signed_in(self.hass, entry, scope)
        self._unloaded_entry = False
        if scope is None or scope_country(scope) is None:
            return self.async_update_reload_and_abort(entry)
        return self.async_update_reload_and_abort(entry, reason="country_signed_in")

    def _country_removed(self, entry: ConfigEntry) -> ConfigFlowResult:
        """The account has no such sign-in country any more: nothing was sent, and its repair
        has nothing to sign in to."""
        errors.signed_in(self.hass, entry, self._scope)
        self._reload_if_unloaded(entry)
        return self.async_abort(reason=_COUNTRY_REMOVED)

    def _country(self) -> str | None:
        """The country this dialog signs in to, when it names one of its own."""
        return None if self._scope is None else scope_country(self._scope)

    def _reload_if_unloaded(self, entry: ConfigEntry) -> None:
        """Bring back an entry this flow unloaded, so local control does not stay off.

        A set-up, not ``async_schedule_reload``: ``ConfigEntries.async_reload``
        aborts every reauth flow in progress for the entry before it unloads,
        and the task starts
        eagerly, so a reload here would abort this very flow while its form is being
        shown. The entry is NOT_LOADED after this flow's own unload, which is exactly
        the state ``async_setup`` requires, and setting up
        aborts no flow. An entry that left NOT_LOADED meanwhile is left alone.

        ``_abort_reauth_flows`` matches the reauth source only,
        so that argument is about reauth; the set-up
        call is right for the reconfigure source too, because the entry is
        NOT_LOADED after this flow's own unload either way.
        """
        if self._unloaded_entry:
            self._unloaded_entry = False
            if entry.state is ConfigEntryState.NOT_LOADED:
                self.hass.async_create_task(
                    self._async_set_up_again(entry.entry_id),
                    f"{DOMAIN} set up again after reauth",
                )

    async def _async_set_up_again(self, entry_id: str) -> None:
        """Set up an entry this flow unloaded, unless it was removed or set up meanwhile.

        Looked up under the setup lock: Home Assistant's own set-up looks before it waits
        for the lock, and would set up an entry whose removal holds it.
        """
        entries = self.hass.config_entries
        if (entry := entries.async_get_entry(entry_id)) is None:
            return
        async with entry.setup_lock:
            if (
                entries.async_get_entry(entry_id) is not None
                and entry.state is ConfigEntryState.NOT_LOADED
            ):
                await entries.async_setup(entry_id, _lock=False)

    def _credentials_form(
        self, entry: ConfigEntry, form_errors: dict[str, str]
    ) -> ConfigFlowResult:
        """The source's own password form: reconfigure's, reauth's or one country's."""
        if self.source == SOURCE_RECONFIGURE:
            return self._reconfigure_form(entry, form_errors)
        if (country := self._country()) is not None:
            return self._reauth_country_form(entry, country, form_errors)
        return self._reauth_form(entry, form_errors)

    def _reauth_form(self, entry: ConfigEntry, form_errors: dict[str, str]) -> ConfigFlowResult:
        """The password form, naming the account by its redacted label, never the e-mail.

        ``name`` is set too: without it Home Assistant fills it with the entry title
        (config_entries.py, ``async_show_form``), which is the e-mail address.
        """
        self._note_reauth_form(entry)
        label = errors.account_label(entry)
        return self.async_show_form(
            step_id=STEP_REAUTH_CONFIRM,
            data_schema=REAUTH_SCHEMA,
            errors=form_errors,
            description_placeholders={"account": label, CONF_NAME: label},
        )

    def _reauth_country_form(
        self, entry: ConfigEntry, country: str, form_errors: dict[str, str]
    ) -> ConfigFlowResult:
        """The form of one country's sign-in. The password is optional while the saved one can
        be right."""
        self._note_reauth_form(entry)
        label = errors.account_label(entry)
        return self.async_show_form(
            step_id=STEP_REAUTH_COUNTRY_PASSWORD if self._needs_password else STEP_REAUTH_COUNTRY,
            data_schema=REAUTH_SCHEMA if self._needs_password else RECONFIGURE_SCHEMA,
            errors=form_errors,
            description_placeholders={
                "account": errors.markdown_literal(label),
                "country": errors.markdown_literal(country_name(country)),
                CONF_NAME: label,
            },
        )

    def _note_reauth_form(self, entry: ConfigEntry) -> None:
        errors.note_sign_in_form(
            self.hass, entry, self.flow_id, scope=self._scope, opened_by=self._opened_by
        )

    def _reconfigure_form(
        self, entry: ConfigEntry, form_errors: dict[str, str]
    ) -> ConfigFlowResult:
        """The optional-password form, naming the account as ``_reauth_form`` does.

        Never the e-mail, and never a suggested password: the schema is shown as it
        is, so a rejected password is not offered back.
        """
        errors.note_sign_in_form(self.hass, entry, self.flow_id, reconfigure=True)
        label = errors.account_label(entry)
        return self.async_show_form(
            step_id=STEP_RECONFIGURE,
            data_schema=RECONFIGURE_SCHEMA,
            errors=form_errors,
            description_placeholders={"account": label, CONF_NAME: label},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in to eufy again, on the user's say-so, from the entry's menu.

        Offered at any time (Home Assistant shows Reconfigure for a flow class that
        defines this step): after another client's login ended Home Assistant's
        session, after a password change, or when the connection to eufy looks stale.
        Opening the form spends nothing. Each submit is one login and never automatic,
        since every sign-in spends from eufy's small login budget: with the field left
        empty, a forced login with the saved password; with a password typed, a check
        of it that saves it in place of the old one on success. Success reloads the
        entry and aborts with ``reconfigure_successful``; a failure re-shows this form
        with the reauth form's error keys and brings the entry back from the cache.
        """
        entry = self._get_reconfigure_entry()
        if user_input is None:
            return self._reconfigure_form(entry, {})
        # The frontend omits an empty optional field; a typed-then-cleared one
        # arrives as an empty string. Both mean the saved password.
        password = user_input.get(CONF_PASSWORD) or None
        _LOGGER.debug(
            "Reconfigure: signing in to eufy again with the %s password",
            "saved" if password is None else "typed",
        )
        return await self._async_submit(entry, password, take_over=False)

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Check the typed password with one login, then reload the entry with it cached."""
        entry = self._get_reauth_entry()
        if user_input is None:
            return self._reauth_form(entry, {})
        return await self._async_submit(entry, user_input[CONF_PASSWORD], take_over=False)

    async def async_step_reauth_country(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in to one country alone, with the saved password unless one is typed."""
        entry = self._get_reauth_entry()
        if user_input is None:
            return self._credentials_form(entry, {})
        password = user_input.get(CONF_PASSWORD) or None
        return await self._async_submit(entry, password, take_over=False)

    async def async_step_reauth_country_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The one country's form while it needs a typed password."""
        return await self.async_step_reauth_country(user_input)

    async def async_step_reauth_take_over(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before signing Home Assistant in and the other client out.

        Nothing reaches eufy until this step is submitted, and only then with
        ``take_over=True``: two clients that each took the session back by
        themselves would kick each other out into the login lock.

        Shared by reauth and reconfigure: the entry and the
        abort reason follow the source. Reached on its own, without a pending
        take-over, it goes back to the source's own password step.
        """
        entry = self._flow_entry()
        if not self._take_over_pending:
            return await self._async_source_start()
        if user_input is None:
            label = errors.account_label(entry)
            return self.async_show_form(
                step_id=STEP_REAUTH_TAKE_OVER,
                data_schema=vol.Schema({}),
                description_placeholders={"account": label, CONF_NAME: label},
            )
        # Cleared before the login: the password then lives only in this local for
        # the duration of the call.
        password = self._held_password
        self._held_password = None
        self._take_over_pending = False
        _LOGGER.debug(
            "Take-over confirmed: signing in with the %s password and signing the other client out",
            "saved" if password is None else "typed",
        )
        return await self._async_submit(entry, password, take_over=True)

    async def async_step_verify_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for eufy's two-step verification code, then sign in once with it.

        Shared by the user, reauth and reconfigure steps: each moves here when eufy
        answers a correct password with a code challenge, keeping the client that met it
        open (the answer must reach the region that asked). A wrong or expired code
        re-shows this form; a captcha after the code moves to the captcha step; any
        other failure closes the client and returns to the source's own form with the
        error. Reached without a pending sign-in, it goes back to the source's first step.
        """
        pending = self._pending
        if pending is None:
            return await self._async_source_start()
        if user_input is None:
            return self._verify_code_form({})
        code = str(user_input.get(CONF_VERIFY_CODE, "")).strip()
        if not code:
            return self._verify_code_form({CONF_VERIFY_CODE: ERROR_INVALID_VERIFY_CODE})
        return await self._async_answer(lambda: self._async_try_answer(pending, verify_code=code))

    async def async_step_captcha(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show eufy's captcha picture, then sign in once with the typed characters.

        Shared by the user, reauth and reconfigure steps, as the code step is, with the
        client that met the challenge held open. Spaces are dropped and the case is kept.
        An empty answer is refused before anything is sent. A wrong answer re-shows this
        form with eufy's new picture; a code challenge after it moves to the code step;
        an answer eufy refused before reading it (``CloudApiError``: the picture's key
        identity lapsed) fetches a new picture first, so the next answer is not a new
        sign-in. With the new-picture switch on, nothing is answered: another picture is
        fetched without a sign-in, and a failed fetch is a form error on the same
        picture. Any other failure closes the client and returns to the source's own
        form. Reached without a pending sign-in, it goes back to the source's first step.
        """
        pending = self._pending
        if pending is None:
            return await self._async_source_start()
        if user_input is None:
            return self._captcha_form({})
        if user_input.get(CONF_NEW_CAPTCHA):
            _LOGGER.debug("Another captcha picture asked from the %s flow", self.source)
            return await self._async_answer(lambda: self._async_fetch_captcha(pending, None))
        answer = "".join(str(user_input.get(CONF_CAPTCHA_ANSWER) or "").split())
        if not answer:
            return self._captcha_form({CONF_CAPTCHA_ANSWER: ERROR_CAPTCHA_MISSING})
        return await self._async_answer(
            lambda: self._async_try_answer(pending, captcha_answer=answer)
        )

    async def async_step_captcha_no_picture(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The captcha step, shown without a picture that is not an image data URI."""
        return await self.async_step_captcha(user_input)

    async def _async_try_answer(
        self,
        pending: runtime.PendingVerification,
        *,
        verify_code: str | None = None,
        captcha_answer: str | None = None,
    ) -> _Outcome:
        """Sign in once with the answer; for a new account, then list the devices."""
        answered = STEP_VERIFY_CODE if captcha_answer is None else STEP_CAPTCHA
        options = {} if self.source == SOURCE_USER else self._flow_entry().options
        new_country = runtime.login_country(self.hass, options)
        refused_before = await runtime.async_new_country_refused(pending.eufy, new_country)

        async def failed(err: EufySecurityError) -> str:
            return self._sign_in_failed(
                err,
                pending.scope,
                saved=pending.reauthenticate_with is None,
                new_refused=not refused_before
                and await runtime.async_new_country_refused(pending.eufy, new_country),
            )

        try:
            await pending.async_answer(verify_code, captcha_answer=captcha_answer)
        except LoginChallengeError as err:
            return _asked(pending, err, answered)
        except CloudApiError as err:
            if captcha_answer is None or not _picture_lapsed(err) or self._removed:
                return await failed(err)
            _LOGGER.debug(
                "eufy refused the captcha answer before reading it (%s %s); fetching a new picture",
                type(err).__name__,
                err.code,
            )
            return await self._async_fetch_captcha(pending, ERROR_CAPTCHA_EXPIRED)
        except EufySecurityError as err:
            return await failed(err)
        if self.source != SOURCE_USER or self._removed:
            return None
        return await self._async_list_devices(pending, again=False)

    async def _async_list_devices(
        self, pending: runtime.PendingVerification, *, again: bool
    ) -> _Outcome:
        """Fetch a signed-in new account's device list; ``again``: on a session eufy
        refused before.

        The sign-in is kept while its session is, when eufy refuses that session, and
        ``again`` also on any failure that rejects no password (eufy not reached, a limit).
        """
        try:
            await pending.eufy.async_discover()
        except LoginChallengeError as err:
            return _asked(pending, err, None)  # a further login scope asks
        except EufySecurityError as err:
            refused = errors.is_session_refusal(err)
            keeps = refused or (again and not isinstance(err, AuthenticationError))
            if keeps and await runtime.async_session_usable(pending.eufy):
                return _Kept(ERROR_SESSION_REJECTED_KEPT if refused else errors.flow_error_key(err))
            return errors.flow_error_key(err)
        return None

    async def _async_fetch_captcha(
        self, pending: runtime.PendingVerification, error_key: str | None
    ) -> _Ask | str:
        """Fetch another picture without a sign-in and show it, ``error_key`` as the error.

        A failed fetch shows its error on the form with the picture it had. While the
        scope waits for an e-mailed code, the library fetches nothing and the code step
        shows.
        """
        try:
            await pending.async_new_captcha()
        except LoginChallengeError as err:
            if _challenge_step(err) == STEP_VERIFY_CODE:
                pending.take(err)
                return _Ask(STEP_VERIFY_CODE, {})
            return _Ask(STEP_CAPTCHA, {"base": errors.flow_error_key(err)})
        except EufySecurityError as err:
            if (key := _sign_in_error(err, pending.scope)) == _COUNTRY_REMOVED:
                return key
            return _Ask(STEP_CAPTCHA, {"base": errors.flow_error_key(err)})
        return _Ask(STEP_CAPTCHA, {} if error_key is None else {"base": error_key})

    async def _async_answer(self, act: Callable[[], Awaitable[_Outcome]]) -> ConfigFlowResult:
        """Run ``act`` on the held client and show what follows, by source.

        When the dialog closes while ``act`` runs, the client is closed after it, not
        beside it, and the sign-in is undone as on a close at the step; the step then
        ends with ``UnknownFlow``, as Home Assistant ends any step of a removed flow
        that does not abort. When it closes before ``act`` starts (a reauth or
        reconfigure step waiting for the entry's setup lock), ``act`` never runs.
        """

        async def guarded() -> _Outcome:
            if self._removed:
                # Closed while the step waited for the entry's setup lock: the removal
                # already took and closed the client, so nothing is sent.
                raise UnknownFlow
            self._acting = True
            try:
                outcome = await act()
            finally:
                self._acting = False
            if self._removed:
                raise UnknownFlow
            return outcome

        try:
            if self.source == SOURCE_USER:
                return await self._async_answer_new_account(guarded)
            return await self._async_answer_entry(guarded)
        finally:
            if self._removed and (held := self._take_held()) is not None:
                await self._async_abandon(*held)

    async def _async_answer_new_account(
        self, act: Callable[[], Awaitable[_Outcome]]
    ) -> ConfigFlowResult:
        """Run ``act`` for a new account's held client; once its devices are listed, add
        the entry."""
        outcome = await act()
        if isinstance(outcome, _Ask):
            return self._challenge_form(outcome)
        if isinstance(outcome, _Kept):
            return self._new_account_form(outcome.error)
        if outcome is None:
            await self._async_release_pending()
            return self._create_account_entry(self._new_account or "", self._new_country)
        await self._async_forget_new_account()
        return self._new_account_form(outcome)

    async def _async_answer_entry(self, act: Callable[[], Awaitable[_Outcome]]) -> ConfigFlowResult:
        """Run ``act`` for a reauth or reconfigure challenge; success reloads the entry
        and aborts.

        Under ``entry.setup_lock``, and only while the entry is still unloaded, so the
        held client never runs beside the entry's own.
        """
        entry = self._flow_entry()
        scope = self._pending.scope if self._pending is not None else None
        outcome: _Outcome
        async with entry.setup_lock:
            if entry.state is not ConfigEntryState.NOT_LOADED:
                outcome = ERROR_CANNOT_CONNECT
            else:
                outcome = await act()
            if isinstance(outcome, _Ask):
                _LOGGER.debug("Sign-in from the %s flow: eufy asks %s", self.source, outcome.step)
                return self._challenge_form(outcome)
            assert not isinstance(outcome, _Kept)  # only a new account lists devices here
            await self._async_release_pending()
        _LOGGER.debug(
            "Challenge answer from the %s flow: %s",
            self.source,
            "signed in" if outcome is None else outcome,
        )
        if outcome is None:
            return self._signed_in(entry, scope)
        if outcome == _COUNTRY_REMOVED:
            return self._country_removed(entry)
        self._reload_if_unloaded(entry)
        return self._credentials_form(entry, {"base": outcome})

    def _challenge_form(self, ask: _Ask) -> ConfigFlowResult:
        """The form of the challenge step ``ask`` names."""
        if ask.step == STEP_CAPTCHA:
            return self._captcha_form(ask.errors)
        return self._verify_code_form(ask.errors)

    def _challenge_placeholders(self) -> dict[str, str]:
        """A reauth form's ``name``, the redacted label: Home Assistant fills a missing
        one with the entry title, the e-mail address. Nothing for the other sources."""
        if self.source != SOURCE_REAUTH:
            return {}
        return {CONF_NAME: errors.account_label(self._get_reauth_entry())}

    def _verify_code_form(self, form_errors: dict[str, str]) -> ConfigFlowResult:
        """The code form; it names no account, so no e-mail address reaches it."""
        return self.async_show_form(
            step_id=STEP_VERIFY_CODE,
            data_schema=VERIFY_CODE_SCHEMA,
            errors=form_errors,
            description_placeholders=self._challenge_placeholders(),
        )

    def _captcha_form(self, form_errors: dict[str, str]) -> ConfigFlowResult:
        """The captcha form, naming no account.

        The picture goes into the description's markdown image without its whitespace
        and otherwise as it is (escaping would break the URI), and only when it is a
        whole image data URI; any other value shows the same form without it.
        """
        image = self._pending.captcha_image if self._pending is not None else ""
        placeholders = self._challenge_placeholders()
        step_id = STEP_CAPTCHA_NO_PICTURE
        if (shown := _shown_picture(image)) is not None:
            step_id = STEP_CAPTCHA
            placeholders["captcha_image"] = shown
        return self.async_show_form(
            step_id=step_id,
            data_schema=CAPTCHA_SCHEMA,
            errors=form_errors,
            description_placeholders=placeholders,
        )

    async def _async_source_start(self) -> ConfigFlowResult:
        """The first step of this flow's source."""
        if self.source == SOURCE_USER:
            return await self.async_step_user()
        if self.source == SOURCE_RECONFIGURE:
            return await self.async_step_reconfigure()
        if self._country() is not None:
            return await self.async_step_reauth_country()
        return await self.async_step_reauth_confirm()

    async def _async_release_pending(self) -> None:
        """Close the held client; closing saves the account store."""
        pending, self._pending = self._pending, None
        self._new_password = None
        if pending is not None:
            await pending.async_close()

    @callback
    def async_remove(self) -> None:
        """A flow left at the code or captcha step, or at the credentials form with a
        refused session: close its client, then undo what the step held.

        Home Assistant calls this whenever the flow ends; after a finished sign-in
        nothing is pending. The store of an account no entry holds (a new one, or that of
        an entry removed meanwhile) is forgotten; an entry this flow unloaded is set up
        again. While an answer runs, that step does all this when eufy has answered
        (``_async_answer``).
        """
        self._removed = True
        errors.forget_sign_in_form(self.hass, self.flow_id)
        if self._acting or (held := self._take_held()) is None:
            return
        self.hass.async_create_task(
            self._async_abandon(*held),
            f"{DOMAIN} close an unfinished sign-in challenge",
        )

    def _take_held(self) -> tuple[runtime.PendingVerification, str | None] | None:
        """The held sign-in, now released by the flow, and the id of the entry this flow
        unloaded.

        The entry may be gone: Home Assistant removes an entry before it aborts the
        entry's reauth flow, and the client must be closed then too.
        """
        pending, self._pending = self._pending, None
        self._new_password = None
        if pending is None:
            return None
        unloaded = self.context.get("entry_id") if self._unloaded_entry else None
        self._unloaded_entry = False
        return pending, unloaded

    async def _async_abandon(
        self,
        pending: runtime.PendingVerification,
        unloaded: str | None,
    ) -> None:
        """Close ``pending``, then forget the account when no entry holds it, or set the
        entry ``unloaded`` names up again."""
        await pending.async_close()
        await runtime.async_forget_unused_account(self.hass, pending.account)
        if unloaded is not None:
            await self._async_set_up_again(unloaded)


class EufyHomeSecurityOptionsFlow(OptionsFlowWithReload):
    """The entry's twenty-one options, in nine collapsible sections, stored flat, a fixed
    address per station, and the removal of a station's key override.

    Four things worth knowing about this class:

    - Home Assistant reloads the entry only when the submitted options differ from
      the stored ones. Every option but the recording length and the sessions per
      HomeBase is read once at platform setup, so that reload is what applies a
      change. A submit that changes only those two is applied to the running entry
      instead, with no reload, so no live view is ended.
    - ``self.config_entry`` must not be read in ``__init__``, where it raises.
      This class therefore defines no ``__init__``
      and holds nothing from the entry.
    - The integration registers no config-entry update listener. Home Assistant
      forbids one beside this class and raises when the flow finishes;
      an AST gate in ``tests/test_packaging.py``
      keeps it that way, so the two reload paths can never both exist.
    - A loaded entry with a station opens on a menu: the options form, a station's
      address, and, while a station holds a key override (the key-rejected repair's
      other choice), removing it. An entry that is not loaded opens on the form.
    """

    _menu_shown = False
    # The stations with a key override when the removal form was shown: choice -> serial.
    _overrides: Mapping[str, str] = MappingProxyType({})
    # The loaded entry's stations when the address picker was shown: choice -> serial.
    _stations: Mapping[str, str] = MappingProxyType({})
    # The picked station's choice and serial, for the address form.
    _picked: tuple[str, str] | None = None

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the options in their sections, and save exactly the twenty-one they offer
        flat: ten bools, eight ints, a choice, a country and a country list, beside the
        stored station addresses. Opens on the menu first when it offers more than this
        form.

        The saved mapping is rebuilt from those twenty-one keys rather than passing
        ``user_input`` through, so a submission carrying more than the schema asked
        for cannot persist anything else into the entry's options. The selectors
        have already refused a duration outside its range.
        """
        if user_input is None and not self._menu_shown and len(self._menu_options()) > 1:
            return await self.async_step_menu()
        if user_input is not None:
            flat: dict[str, Any] = {
                key: user_input[name][key]
                for name, keys in OPTIONS_SECTIONS.items()
                for key in keys
            }
            data: dict[str, Any] = {
                # Rounded, not cut: the selector does not enforce its step, so 9.7 s
                # saves as 10, not 9. Half rounds up. The range was checked on the
                # float and every range has whole-number bounds, so the rounded
                # value stays inside it.
                CONF_DETECTION_HOLD: int(flat[CONF_DETECTION_HOLD] + 0.5),
                CONF_ALARM_TIMEOUT: int(flat[CONF_ALARM_TIMEOUT] + 0.5),
                CONF_MODE_HOLDS_DETECTIONS_REPAIR: bool(flat[CONF_MODE_HOLDS_DETECTIONS_REPAIR]),
                CONF_REPEAT_ALARM_TEST: bool(flat[CONF_REPEAT_ALARM_TEST]),
                CONF_REPEAT_ALARM_TEST_DURATION: int(flat[CONF_REPEAT_ALARM_TEST_DURATION] + 0.5),
                CONF_FAST_ACTIVITY_POLL: bool(flat[CONF_FAST_ACTIVITY_POLL]),
                CONF_FAST_ACTIVITY_POLL_INTERVAL: int(flat[CONF_FAST_ACTIVITY_POLL_INTERVAL] + 0.5),
                CONF_CAMERA_IMAGE: CameraImageMode(flat[CONF_CAMERA_IMAGE]).value,
                CONF_REFRESH_KEYFRAME: int(flat[CONF_REFRESH_KEYFRAME] + 0.5),
                CONF_LIVE_SNAPSHOT: bool(flat[CONF_LIVE_SNAPSHOT]),
                CONF_FULL_RESOLUTION_CAPTURE: bool(flat[CONF_FULL_RESOLUTION_CAPTURE]),
                CONF_STATION_SESSIONS: int(flat[CONF_STATION_SESSIONS] + 0.5),
                CONF_RECORD_LENGTH: int(flat[CONF_RECORD_LENGTH] + 0.5),
                CONF_EVENT_HISTORY_DAYS: int(flat[CONF_EVENT_HISTORY_DAYS] + 0.5),
                CONF_EVENT_VIDEOS: bool(flat[CONF_EVENT_VIDEOS]),
                CONF_COUNTRY: str(flat.get(CONF_COUNTRY) or ""),
                CONF_SESSION_PROBE: bool(flat[CONF_SESSION_PROBE]),
                CONF_CLOUD_PUSH: bool(flat[CONF_CLOUD_PUSH]),
                CONF_EXTRA_COUNTRIES: [str(code) for code in flat.get(CONF_EXTRA_COUNTRIES) or []],
                CONF_SCAN_REGIONS: bool(flat[CONF_SCAN_REGIONS]),
                CONF_WEBRTC_STATIONS: bool(flat[CONF_WEBRTC_STATIONS]),
            }
            if CONF_STATION_HOSTS in self.config_entry.options:
                data[CONF_STATION_HOSTS] = self.config_entry.options[CONF_STATION_HOSTS]
            if self._login_country_changed(data):
                # The reload below logs in with the new country and lists every scope.
                runtime.request_rescan_at_setup(self.hass, self.config_entry.entry_id)
            self._async_apply_live_options(data)
            return self.async_create_entry(data=data)
        stored = {CONF_COUNTRY: self.hass.config.country, **self.config_entry.options}
        return self.async_show_form(
            step_id=OPTIONS_STEP_INIT,
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_FORM_SCHEMA,
                {
                    name: {key: stored[key] for key in keys if key in stored}
                    for name, keys in OPTIONS_SECTIONS.items()
                },
            ),
            description_placeholders={
                **_camera_image_placeholders(),
                **_session_placeholders(),
                "history_path": str(history.history_dir(self.hass)),
                "max_repeat_seconds": str(MAX_REPEAT_ALARM_TEST_SECONDS),
            },
        )

    def _login_country_changed(self, data: Mapping[str, Any]) -> bool:
        """Whether ``data`` logs in with other countries than the stored options.

        Compared as :func:`runtime.login_countries` resolves them, so saving Home
        Assistant's own country over an empty option is no change.
        """
        return runtime.login_countries(self.hass, data) != runtime.login_countries(
            self.hass, self.config_entry.options
        )

    @callback
    def _async_apply_live_options(self, data: Mapping[str, Any]) -> None:
        """Apply the sessions per HomeBase to a loaded entry; reload only for a change of an
        option read at setup.

        The stored options are compared with their schema defaults filled in, so a
        first save that changes nothing else does not reload either.
        """
        stored = {str(key): key.default() for key in OPTIONS_SCHEMA.schema}
        stored.update(self.config_entry.options)
        others_changed = self._login_country_changed(data) or any(
            data[key] != stored.get(key)
            for key in data
            if key not in _LIVE_OPTIONS and key not in (CONF_COUNTRY, CONF_EXTRA_COUNTRIES)
        )
        if others_changed:
            return  # the reload builds the client with the new budget
        self.automatic_reload = False
        if self.config_entry.state is ConfigEntryState.LOADED:
            runtime.apply_session_budget(self.config_entry, runtime.session_budget(data))

    def _menu_options(self) -> list[str]:
        """The menu's items: the form, a station's address while the loaded entry has a
        station, and removing a key override while a station holds one."""
        options = [OPTIONS_STEP_INIT]
        if self._station_choices():
            options.append(OPTIONS_STEP_STATION_HOSTS)
        if self._key_overrides():
            options.append(_REMOVE_KEY_OVERRIDE)
        return options

    async def async_step_menu(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The options form, a station's address, or removing a station's key override;
        the menu says why the last one is offered."""
        self._menu_shown = True
        options = self._menu_options()
        return self.async_show_menu(
            step_id="menu_key_override" if _REMOVE_KEY_OVERRIDE in options else "menu",
            menu_options=options,
        )

    async_step_menu_key_override = async_step_menu

    def _station_choices(self) -> dict[str, str]:
        """The loaded entry's stations, by the choice that names each: its registered
        device's id, else its redacted serial."""
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return {}
        registry = dr.async_get(self.hass)
        found: dict[str, str] = {}
        for serial in entry.runtime_data.eufy.stations:
            device = registry.async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
            found[device.id if device is not None else redact_serial(serial)] = serial
        return found

    async def async_step_station_hosts(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a station; its address form follows. Each choice shows the station's
        stored address."""
        if user_input is not None and (serial := self._stations.get(user_input["station"])):
            self._picked = (user_input["station"], serial)
            return await self.async_step_station_host()
        self._stations = MappingProxyType(self._station_choices())
        if not self._stations:
            return await self.async_step_init()
        hosts = runtime.station_hosts(self.config_entry.options)
        choices = []
        for choice, serial in self._stations.items():
            label = self._station_label(choice)
            if serial in hosts:
                label = f"{label} ({hosts[serial]})"
            choices.append(SelectOptionDict(value=choice, label=label))
        return self.async_show_form(
            step_id=OPTIONS_STEP_STATION_HOSTS,
            data_schema=vol.Schema(
                {
                    vol.Required("station", default=next(iter(self._stations))): SelectSelector(
                        SelectSelectorConfig(options=choices, mode=SelectSelectorMode.DROPDOWN)
                    )
                }
            ),
        )

    async def async_step_station_host(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The picked station's address: an IPv4 unicast address, or empty to remove it.

        The saved options are the stored ones with the station addresses rebuilt from
        the picker's stations, so an address of a station the entry no longer has is
        dropped. Home Assistant reloads the entry when they changed.
        """
        if self._picked is None:
            return await self.async_step_station_hosts()
        choice, serial = self._picked
        stored = runtime.station_hosts(self.config_entry.options)
        form_errors: dict[str, str] = {}
        suggested = {CONF_HOST: stored[serial]} if serial in stored else {}
        if user_input is not None:
            text = str(user_input.get(CONF_HOST) or "").strip()
            host = _station_host(text) if text else None
            if text and host is None:
                form_errors[CONF_HOST] = OPTIONS_ERROR_INVALID_STATION_HOST
                suggested = {CONF_HOST: text}
            else:
                hosts = {
                    station: address
                    for station, address in stored.items()
                    if station in self._stations.values() and station != serial
                }
                if host is not None:
                    hosts[serial] = host
                data = {
                    key: value
                    for key, value in self.config_entry.options.items()
                    if key != CONF_STATION_HOSTS
                }
                if hosts:
                    data[CONF_STATION_HOSTS] = hosts
                return self.async_create_entry(data=data)
        return self.async_show_form(
            step_id=OPTIONS_STEP_STATION_HOST,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Optional(CONF_HOST): TextSelector()}), suggested
            ),
            errors=form_errors,
            description_placeholders={
                "station": errors.markdown_literal(self._station_label(choice))
            },
        )

    def _key_overrides(self) -> dict[str, str]:
        """The loaded entry's stations with a key override, by the choice that names
        each: its registered device's id, else its redacted serial."""
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return {}
        eufy = entry.runtime_data.eufy
        registry = dr.async_get(self.hass)
        found: dict[str, str] = {}
        for serial in eufy.stations:
            if eufy.key_override(serial) is None:
                continue
            device = registry.async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
            found[device.id if device is not None else redact_serial(serial)] = serial
        return found

    def _station_label(self, choice: str) -> str:
        device = dr.async_get(self.hass).async_get(choice)
        return (errors.station_label(device) if device is not None else "") or choice

    async def async_step_remove_key_override(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a station; on submit, remove its key override, reload the entry and report
        the result read back from the reloaded client.

        Home Assistant's ``Store`` logs a failed write and raises nothing, so only the
        reloaded client, which reads the store again, tells whether the removal was
        saved. A ``StorageError`` from the library removed nothing: the form again.
        """
        form_errors: dict[str, str] = {}
        if user_input is not None and (serial := self._overrides.get(user_input["station"])):
            label = errors.markdown_literal(self._station_label(user_input["station"]))
            entry = self.config_entry
            try:
                await entry.runtime_data.eufy.async_remove_key_override(serial)
            except StorageError:
                form_errors["base"] = "remove_failed"
            else:
                await self.hass.config_entries.async_reload(entry.entry_id)
                placeholders = {"station": label}
                if entry.state is not ConfigEntryState.LOADED:
                    return self.async_abort(
                        reason="key_override_unchecked", description_placeholders=placeholders
                    )
                if entry.runtime_data.eufy.key_override(serial) is not None:
                    return self.async_abort(
                        reason="key_override_still_stored", description_placeholders=placeholders
                    )
                return self.async_abort(
                    reason="key_override_removed", description_placeholders=placeholders
                )
        self._overrides = MappingProxyType(self._key_overrides())
        if not self._overrides:
            return await self.async_step_init()
        choices = [
            SelectOptionDict(value=choice, label=self._station_label(choice))
            for choice in self._overrides
        ]
        return self.async_show_form(
            step_id="remove_key_override",
            data_schema=vol.Schema(
                {
                    vol.Required("station", default=next(iter(self._overrides))): SelectSelector(
                        SelectSelectorConfig(options=choices, mode=SelectSelectorMode.DROPDOWN)
                    )
                }
            ),
            errors=form_errors,
            description_placeholders={"docs_url": errors.issue_docs_url(ISSUE_KEY_REJECTED)},
        )
