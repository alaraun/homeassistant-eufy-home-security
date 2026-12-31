"""The one place a ``EufySecurity`` is built, and what a loaded entry owns.

This is the only module that imports ``EufySecurity``. The config flow and
``async_setup_entry`` both reach the library through :func:`build_client`, always
as ``runtime.build_client(...)``: the tests replace that module attribute, so a
caller that imported the function by name would bypass the replacement and build
a real client. The config flow's second entry point here is
:func:`async_login_with_saved_password`, the one forced login the flow performs:
a helper that takes the client belongs in this module, because
no other module may name the client type; so does :class:`PendingVerification`, the
client a sign-in waiting for a two-step code keeps open; :func:`async_run_push`, the
cloud push start that setup runs in the background; and the MQTT connection of the locks
the library commands over eufy's broker (:func:`start_lock_mqtt`), which the client
serves through ``use_mqtt``. The integration never writes the library's cache.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from ipaddress import IPv4Network
from typing import TYPE_CHECKING, Any

from homeassistant.components import network
from homeassistant.config_entries import SOURCE_USER, ConfigEntry
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from eufy_home_security import (
    DEFAULT_STATION_SESSIONS,
    MIN_STATION_SESSIONS,
    STATION_SESSION_LIMIT,
    CloudDevice,
    CloudInvite,
    CloudStatus,
    CountryRefusal,
    EufySecurity,
    EufySecurityError,
    LoginChallengeError,
    LoginNeed,
    MissingDependencyError,
    PendingInvites,
    RateLimitedError,
    Reach,
    SessionState,
    StationClaims,
    async_forget_account,
)
from eufy_home_security.cloud.const import scope_country, scope_region
from eufy_home_security.mqtt.account import EufyMqttAccount

from . import errors
from .const import (
    CONF_COUNTRY,
    CONF_EXTRA_COUNTRIES,
    CONF_STATION_HOSTS,
    CONF_STATION_SESSIONS,
    DOMAIN,
    LOCK_MQTT_STOP_TIMEOUT_SECONDS,
    PUSH_START_RETRY_MAX_SECONDS,
    PUSH_START_RETRY_MIN_SECONDS,
)

if TYPE_CHECKING:
    from .chimes import ChimeSpec
    from .coordinator import StationCoordinator
    from .events import EventRouter
    from .history import EventHistory
    from .presets import PresetManager
    from .recording_match import RecordingMatcher
    from .recordings import RecordingManager
    from .snapshots import SnapshotManager
    from .station_recordings import StationRecordings
    from .storage import StorageCoordinator
    from .streaming import StreamManager

_LOGGER = logging.getLogger(__name__)

# What a waiting country's sign-in meets a question after (a refused session: when nothing
# renews it by itself, its sign-in needed a code).
_ASKS = (CountryRefusal.VERIFY_CODE, CountryRefusal.CAPTCHA, CountryRefusal.SESSION)

CLAIMS: HassKey[StationClaims] = HassKey(f"{DOMAIN}_claims")
# Entries whose next setup asks every login scope once (the login country changed).
RESCAN_AT_SETUP: HassKey[set[str]] = HassKey(f"{DOMAIN}_rescan_at_setup")
# Per entry id, the pending invitations last read, in memory only (entry ids are not
# reused): a warm reload, which reads none, shows these again.
LAST_INVITES: HassKey[dict[str, list[CloudInvite]]] = HassKey(f"{DOMAIN}_last_invites")
# Per entry id, the last read set aside by a requested read (request_invites_at_setup):
# a read that misses a scope keeps that scope's invitations from it.
HELD_INVITES: HassKey[dict[str, list[CloudInvite]]] = HassKey(f"{DOMAIN}_held_invites")
INVITES_AT_SETUP: HassKey[set[str]] = HassKey(f"{DOMAIN}_invites_at_setup")

_STORE_VERSION = 1


def store_key(email: str) -> str:
    """The storage key of one eufy account's cache document.

    A sha256 prefix of the normalised e-mail, so the address itself never appears
    in a ``.storage`` file name.
    """
    account = hashlib.sha256(email.strip().lower().encode()).hexdigest()[:16]
    return f"{DOMAIN}.{account}"


def cache_store(hass: HomeAssistant, email: str) -> Store[dict[str, Any]]:
    """The account's private store, shared by the config flow and the entry.

    Keyed by the account rather than the entry id: the flow has no entry id yet,
    and an account key lets setup reuse the session the flow's login cached.
    ``private=True`` because the document holds the password, the session token
    and the station keys; ``atomic_writes=True`` because HA's default is a plain
    overwrite, and a crash mid-write would lose the session and the install's
    identity.
    """
    return Store(hass, _STORE_VERSION, store_key(email), private=True, atomic_writes=True)


async def async_forget_unused_account(hass: HomeAssistant, email: str) -> None:
    """Forget the account's secrets when no entry holds the account any more.

    For after the close of a client that may outlive its entry: the close saves the
    store again, secrets included, after ``async_remove_entry`` forgot it. A store an entry
    or the sign-in of an account being added uses is left alone: that flow carries the
    e-mail as its unique id from its sign-in until its entry exists or it forgets the store.
    """
    key = store_key(email)
    if any(
        store_key(entry.data.get(CONF_EMAIL, "")) == key
        for entry in hass.config_entries.async_entries(DOMAIN)
    ) or hass.config_entries.flow.async_progress_by_handler(
        DOMAIN,
        include_uninitialized=True,
        match_context={"source": SOURCE_USER, "unique_id": email},
    ):
        return
    await async_forget_account(cache_store(hass, email))


def login_country(hass: HomeAssistant, options: Mapping[str, Any]) -> str:
    """The country the account logs in with: the entry's option, else Home Assistant's.

    Empty when neither is set; the library then uses the country of the host's IP.
    """
    option = options.get(CONF_COUNTRY)
    if isinstance(option, str) and option:
        return option
    return hass.config.country or ""


def login_countries(hass: HomeAssistant, options: Mapping[str, Any]) -> str | list[str]:
    """What the library's ``country`` takes: the login country, then each extra one.

    A single country (or ``""``) as a string; duplicates and empty codes are left out.
    """
    extras = options.get(CONF_EXTRA_COUNTRIES)
    codes = [login_country(hass, options)]
    if isinstance(extras, list):
        codes += [code for code in extras if isinstance(code, str)]
    unique = [code for index, code in enumerate(codes) if code and code not in codes[:index]]
    if len(unique) > 1:
        return unique
    return unique[0] if unique else ""


def request_rescan_at_setup(hass: HomeAssistant, entry_id: str) -> None:
    """Make the entry's next setup ask every login scope once (a changed login country)."""
    hass.data.setdefault(RESCAN_AT_SETUP, set()).add(entry_id)


def take_rescan_at_setup(hass: HomeAssistant, entry_id: str) -> bool:
    """Whether this setup asks every login scope; the request is used up."""
    pending = hass.data.get(RESCAN_AT_SETUP)
    if pending is None or entry_id not in pending:
        return False
    pending.discard(entry_id)
    return True


def listed_serials(eufy: EufySecurity) -> frozenset[str]:
    """Every serial of ``eufy``'s last device list: stations, paired, remote, skipped and
    those of stations another account serves (the library's ``listed_devices``)."""
    return frozenset(eufy.listed_devices)


async def async_read_pending(eufy: EufySecurity) -> PendingInvites | None:
    """One read of the invitations the account has not accepted and of the login scopes
    it covered, or None when it cannot be made.

    Login-free (only scopes with a session are asked); a scope's failure is named in
    the read, and an error (the cache load's) is logged at debug, by type only.
    """
    try:
        return await eufy.async_read_pending_invites()
    except EufySecurityError as err:
        _LOGGER.debug("Pending eufy invitations not read: %s", type(err).__name__)
        return None


def _shown_invites(hass: HomeAssistant, entry_id: str) -> list[CloudInvite] | None:
    """The invitations the entry lists: its last read, or the one a requested read set
    aside; None when it holds neither."""
    last = last_invites(hass, entry_id)
    return last if last is not None else hass.data.get(HELD_INVITES, {}).get(entry_id)


def shown_invite_regions(hass: HomeAssistant, entry_id: str) -> set[str]:
    """The login scopes of the invitations the entry lists: those of its issue (an
    ignored one outlives a reload and a restart) and of :func:`_shown_invites`."""
    shown = _shown_invites(hass, entry_id) or []
    return errors.pending_invites_issue_regions(hass, entry_id) | {i.region for i in shown}


async def async_pending_invites(
    hass: HomeAssistant, entry_id: str, eufy: EufySecurity
) -> list[CloudInvite] | None:
    """The invitations the account has not accepted, as the entry should list them
    (:func:`listed_invites`); None leaves the caller's issue as it is."""
    read = await async_read_pending(eufy)
    return None if read is None else listed_invites(hass, entry_id, read)


def listed_invites(
    hass: HomeAssistant, entry_id: str, read: PendingInvites
) -> list[CloudInvite] | None:
    """The invitations the entry should list after ``read``; None leaves them as they are.

    A read that covers the scopes of the listed invitations (:func:`shown_invite_regions`)
    replaces the list. A partial one (a scope failed or was not asked, or a listed
    invitation's scope is refused or suspended) adds what it read and keeps the listed
    invitations of the scopes that did not answer; one whose own scope answered without
    it goes, also when none is left. It decides nothing while the issue lists such a
    scope whose invitations the entry no longer holds (after a restart, or a requested
    read that could not be made).
    """
    shown = _shown_invites(hass, entry_id)
    if read.covers(shown_invite_regions(hass, entry_id)):
        return list(read.invites)
    answered = set(read.answered)
    if shown is None and not errors.pending_invites_issue_regions(hass, entry_id) <= answered:
        return None
    kept = [invite for invite in shown or () if invite.region not in answered]
    return [*read.invites, *kept]


async def async_read_invites(
    hass: HomeAssistant, entry_id: str, eufy: EufySecurity
) -> list[CloudInvite] | None:
    """Read the pending invitations (:func:`async_pending_invites`) and remember the
    answer for :func:`last_invites`; None when there is none. Uses up the last read a
    request set aside."""
    invites = await async_pending_invites(hass, entry_id, eufy)
    hass.data.get(HELD_INVITES, {}).pop(entry_id, None)
    if invites is not None:
        remember_invites(hass, entry_id, invites)
    return invites


def remember_invites(hass: HomeAssistant, entry_id: str, invites: list[CloudInvite]) -> None:
    """Keep a readable answer as the entry's last read (:func:`last_invites`)."""
    hass.data.setdefault(LAST_INVITES, {})[entry_id] = invites


def forget_invite(hass: HomeAssistant, entry_id: str, invite: CloudInvite) -> None:
    """Drop an accepted invitation from the entry's last read and the one set aside."""
    for key in (LAST_INVITES, HELD_INVITES):
        listed = hass.data.get(key, {}).get(entry_id)
        if listed is not None:
            hass.data[key][entry_id] = [other for other in listed if other != invite]


def last_invites(hass: HomeAssistant, entry_id: str) -> list[CloudInvite] | None:
    """The invitations last read for the entry since Home Assistant started; None
    when none were read."""
    return hass.data.get(LAST_INVITES, {}).get(entry_id)


def request_invites_at_setup(hass: HomeAssistant, entry_id: str) -> None:
    """Make the entry's next setup read the invitations (a reload the user started);
    the last read no longer stands, so a failed read shows none. It is set aside for
    that read (:func:`async_pending_invites`), which keeps its invitations of the scopes
    that do not answer."""
    hass.data.setdefault(INVITES_AT_SETUP, set()).add(entry_id)
    last = hass.data.get(LAST_INVITES, {}).pop(entry_id, None)
    if last is not None:
        hass.data.setdefault(HELD_INVITES, {})[entry_id] = last


def take_invites_at_setup(hass: HomeAssistant, entry_id: str) -> bool:
    """Whether this setup reads the invitations on request; the request is used up."""
    pending = hass.data.get(INVITES_AT_SETUP)
    if pending is None or entry_id not in pending:
        return False
    pending.discard(entry_id)
    return True


def station_claims(hass: HomeAssistant) -> StationClaims:
    """The one claim registry of this Home Assistant instance, created on first use.

    When the library moves a station between accounts it names the account whose
    stations changed; that is the normalised e-mail, which is exactly the entry's
    unique id, so the entry is found and reloaded. Not while Home Assistant stops: each
    entry's client closes then and releases its claims, which would reload the entries
    waiting for them (a station or a lock several accounts list) into the shutdown.
    """
    claims = hass.data.get(CLAIMS)
    if claims is None:

        def _on_change(account: str) -> None:
            if hass.is_stopping:
                return
            entry = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, account)
            if entry is not None:
                hass.config_entries.async_schedule_reload(entry.entry_id)

        claims = StationClaims(_on_change)
        hass.data[CLAIMS] = claims
    return claims


def build_client(
    hass: HomeAssistant,
    email: str,
    password: str | None,
    *,
    claims: StationClaims | None = None,
    stations: Callable[[CloudDevice], Reach | None] | None = None,
    max_sessions: int = DEFAULT_STATION_SESSIONS,
    scan_regions: bool = False,
    country: str | Sequence[str] = "",
    local_networks: Sequence[IPv4Network] | None = None,
    rtc: bool = False,
    station_hosts: Mapping[str, str] | None = None,
) -> EufySecurity:
    """Build a ``EufySecurity`` on the account store: the single construction site.

    Call it as ``runtime.build_client(...)``, never through a name imported from
    this module, because the tests patch this module attribute.

    ``password`` is what the user typed in a flow, and ``None`` at entry setup,
    where the library uses the password its last successful login cached.
    ``claims`` is passed only by entry setup: a short-lived flow instance must not
    claim stations, because releasing a claim on close could reload another
    account's entry. No shared install state. ``stations`` is the entry's
    disabled-device selection policy; a short-lived flow client keeps the
    library default.
    ``max_sessions`` is every station's session budget
    (:func:`session_budget`); a flow's short-lived client keeps the library default.
    ``scan_regions`` makes every device-list fetch ask every cloud region (the
    entry's option); a flow's client keeps the library default. ``country`` is the
    login country, or it and the extra ones (:func:`login_countries`); every client
    sends Home Assistant's time zone, as the eufy app sends the phone's.
    ``local_networks`` are this host's networks (:func:`async_local_networks`), passed
    only by entry setup; ``None`` leaves the library to read the host's interfaces.
    ``rtc`` builds the stations, cameras, doorbells and locks on their own included, that
    the eufy app reaches only over WebRTC (the entry's WebRTC option); a flow's
    client keeps the library default.
    ``station_hosts`` is the fixed address per station serial (:func:`station_hosts`),
    passed only by entry setup.
    """
    return EufySecurity(
        async_get_clientsession(hass),
        email,
        password,
        store=cache_store(hass, email),
        claims=claims,
        stations=stations,
        max_sessions=max_sessions,
        scan_regions=scan_regions,
        country=country,
        timezone=hass.config.time_zone,
        local_networks=local_networks,
        rtc=rtc,
        station_hosts=station_hosts,
    )


def station_hosts(options: Mapping[str, Any]) -> dict[str, str]:
    """The fixed address per station serial the options store; empty when none is set.

    A serial the entry no longer builds a station for is passed on too: the library
    searches only the stations it builds.
    """
    return dict(options.get(CONF_STATION_HOSTS) or {})


async def async_local_networks(hass: HomeAssistant) -> list[IPv4Network] | None:
    """This host's IPv4 networks from Home Assistant's network adapters, enabled or not,
    loopback left out as the library's own interface reader does.

    The library tells a station on one of them whose LAN reply does not arrive from one
    beyond them. Home Assistant reads its adapters once at start, so an interface that
    changes later counts from the next restart. ``None`` when no adapter has a non-loopback
    IPv4 address: the library then reads the host's interfaces itself.
    """
    found: list[IPv4Network] = []
    for adapter in await network.async_get_adapters(hass):
        for address in adapter["ipv4"]:
            net = IPv4Network(f"{address['address']}/{address['network_prefix']}", strict=False)
            if not net.is_loopback and net not in found:
                found.append(net)
    return found or None


def session_budget(options: Mapping[str, Any]) -> int:
    """The entry's sessions-per-HomeBase option as a budget the library takes.

    The library default when unset, and for a stored value outside the library's
    range (a hand edit or another version), so a bad value never breaks setup.
    """
    value = options.get(CONF_STATION_SESSIONS)
    if isinstance(value, int) and MIN_STATION_SESSIONS <= value <= STATION_SESSION_LIMIT:
        return value
    return DEFAULT_STATION_SESSIONS


def apply_session_budget(entry: EufyConfigEntry, budget: int) -> None:
    """Give every HomeBase of a loaded entry ``budget`` sessions, without a reload.

    A lower budget ends no running stream; a higher one serves live opens waiting for
    a session at once. A standalone camera keeps its one stream and is left alone.
    """
    for coordinator in entry.runtime_data.coordinators.values():
        station = coordinator.station
        if not station.is_standalone:
            station.max_sessions = budget
    _LOGGER.debug("Session budget per HomeBase set to %d (%d live streams)", budget, budget - 1)


async def async_session_usable(eufy: EufySecurity) -> bool:
    """Whether every login scope in use has a session, so the next call needs no sign-in.

    After a failed device list: whether the same call can be repeated without a sign-in.
    Reads the cache only.
    """
    return (await eufy.async_cloud_status()).login_need is LoginNeed.NONE


def removed_countries(
    eufy: EufySecurity, countries: str | list[str], status: CloudStatus
) -> dict[str, str]:
    """The countries in use that ``countries`` (:func:`login_countries`) does not name, by login
    scope: they stay in use while a new one waits, and the library signs in to none of them."""
    if not status.countries_waiting:
        return {}
    in_use = eufy.cloud.login_country
    main = in_use.code if in_use is not None else None
    asked = [countries] if isinstance(countries, str) else countries
    codes = {scope: scope_country(scope) or main for scope in status.regions}
    return {scope: code for scope, code in codes.items() if code and code not in asked}


def ended_countries(
    eufy: EufySecurity, countries: str | list[str], status: CloudStatus
) -> list[str]:
    """The :func:`removed_countries` whose devices get nothing new from the cloud any more:
    no device list is asked there once their session has ended or expired. An expired one that
    the client holds still has the state ``USABLE``. A country that no listed device is under
    loses nothing."""
    listed = {device.region for device in eufy.listed_devices.values()}
    return [
        code
        for scope, code in removed_countries(eufy, countries, status).items()
        if scope in listed and not status.regions[scope].in_use
    ]


def listed_countries_signed_in(eufy: EufySecurity, status: CloudStatus) -> bool:
    """Whether every country in use with a listed device has a session and is asked for its
    list, so that its devices get their cloud data."""
    listed = {device.region for device in eufy.listed_devices.values()}
    return all(
        region.in_use and region.session_state is SessionState.USABLE
        for scope, region in status.regions.items()
        if scope in listed
    )


def _refusal(status: CloudStatus, scope: str) -> CountryRefusal | None:
    """Why the waiting country of ``scope`` is not in use; None for any other scope."""
    waiting = status.countries_waiting.values()
    return next((country.refusal for country in waiting if country.scope == scope), None)


async def async_saved_password_usable(eufy: EufySecurity, scope: str) -> bool:
    """Whether there is a saved password eufy did not refuse for ``scope``'s country. Reads the
    cache only."""
    status = await eufy.async_cloud_status()
    return status.password_cached and _refusal(status, scope) is not CountryRefusal.PASSWORD


async def async_new_country_refused(eufy: EufySecurity, country: str) -> bool:
    """Whether eufy refused ``country``, a changed login country that waits: a sign-in without a
    scope then goes to the one still in use. Reads the cache only."""
    new = (await eufy.async_cloud_status()).countries_waiting.get(country)
    return new is not None and new.refusal in (CountryRefusal.LOGIN, CountryRefusal.PASSWORD)


async def async_answer_fits(eufy: EufySecurity, scope: str | None, *, asks: bool) -> bool:
    """Whether the library's sign-in budget has room for a sign-in to ``scope`` and for the
    answer to eufy's question: each counts as one. True where no question is known to come:
    neither ``asks`` nor a waiting country that met one. Reads the cache only."""
    status = await eufy.async_cloud_status()
    if not asks and not any(
        waiting.scope == scope and waiting.refusal in _ASKS and waiting.next_login_in is None
        for waiting in status.countries_waiting.values()
    ):
        return True
    if scope is None:
        spent = status.logins_in_window
    else:
        # From the cache: the status counts no cluster that only a waiting country is on.
        spent = len(eufy.cache.recent_logins(status.login_window, scope_region(scope)))
    return spent + 2 <= status.login_budget


async def async_login_with_saved_password(
    eufy: EufySecurity, *, take_over: bool, scope: str | None = None
) -> bool:
    """One real login with the password the account store holds, whatever session it caches.

    This is the call the ``session_replaced`` repair makes, and the config flow's
    reconfigure step for a submit with the password field left empty. ``force=True``
    performs the login even on a warm cache, which the plain ``async_login`` would
    answer from the cache without contacting eufy.

    ``force`` also takes a replaced session back, and there is no way to force a
    login and still refuse a take-over. So the latch is read first, through
    ``async_cloud_status`` (the cache only, never the cloud): unless ``take_over``
    is True, while it is set the function returns False without sending anything,
    so the caller can ask the user. The library releases the latch only once the
    take-over's login succeeds, so a failed take-over leaves the store latched, the
    repair issue stays, and the next setup raises on the latch before any I/O instead
    of signing in by itself with the cached password.
    True means the login ran; a refusal raises the library's error as it is.
    ``scope`` signs in to that login scope alone (``NoCachedSessionError`` when the account has
    no such one any more); None goes to the login country.

    It lives here rather than in the flow for two reasons. Only this module may
    name the client type (``test_eufy_security_is_built_only_in_runtime``).
    And the reauth gate ``test_reauth_never_uses_the_cached_login_path`` forbids the
    flow's reauth methods from calling ``async_login`` at all, which is right for
    the cached path a plain call would take; this is the one call of it that never
    takes the cached path. There is no retry: one call per user submit.
    """
    status = await eufy.async_cloud_status()
    if status.login_need is LoginNeed.REPLACED and not take_over:
        return False
    await eufy.async_login(force=True, scope=scope)
    return True


@dataclass
class PendingVerification:
    """A sign-in waiting for the user: for the answer to eufy's challenge (the two-step
    verification code or a captcha), or, once signed in, for the next try at a new
    account's device list (no challenge fields).

    Holds the client that met the challenge, open between the flow's steps: the library
    sends the answer to the region whose login asked, and only that instance knows it.
    ``reauthenticate_with`` is a typed password the flow is checking (answered through
    ``async_reauthenticate``); None answers through ``async_login`` with the password
    the client already holds (the typed one of a new account, else the saved one).
    ``take_over`` is the flow's take-over choice for this sign-in. ``scope`` is the one login
    scope the sign-in is for, its answers and pictures included; None leaves it to the library,
    which answers the scope that asked. ``captcha_id`` and
    ``captcha_image`` (a data URI, never logged) are the picture a captcha answer goes
    to; empty for a code.
    """

    eufy: EufySecurity
    login_id: str = ""
    code_requested: bool = False
    reauthenticate_with: str | None = field(default=None, repr=False)
    take_over: bool = False
    scope: str | None = None
    captcha_id: str = ""
    captcha_image: str = field(default="", repr=False)

    @property
    def account(self) -> str:
        """The normalised e-mail whose store the held client uses."""
        return self.eufy.cache.account

    @classmethod
    def for_challenge(
        cls,
        eufy: EufySecurity,
        challenge: LoginChallengeError,
        *,
        reauthenticate_with: str | None,
        take_over: bool,
        scope: str | None = None,
    ) -> PendingVerification:
        """The sign-in ``challenge`` holds open on ``eufy``."""
        pending = cls(
            eufy, reauthenticate_with=reauthenticate_with, take_over=take_over, scope=scope
        )
        pending.take(challenge)
        return pending

    def take(self, challenge: LoginChallengeError) -> None:
        """Answer ``challenge`` next: its login id, and its picture for a captcha."""
        self.login_id = challenge.login_id
        self.code_requested = challenge.code_requested
        self.captcha_id = challenge.captcha_id
        self.captcha_image = challenge.captcha_image

    async def async_answer(
        self, verify_code: str | None = None, *, captcha_answer: str | None = None
    ) -> None:
        """One sign-in carrying ``verify_code`` or ``captcha_answer`` (for ``captcha_id``);
        the library's error is raised as it is.

        A wrong or expired code, and a wrong captcha answer, raise ``LoginChallengeError``
        again (a wrong captcha answer with a new picture).
        """
        captcha_id = self.captcha_id if captcha_answer is not None else None
        if self.reauthenticate_with is not None:
            await self.eufy.async_reauthenticate(
                self.reauthenticate_with,
                verify_code=verify_code,
                captcha_id=captcha_id,
                captcha_answer=captcha_answer,
                login_id=self.login_id,
                take_over=self.take_over,
                scope=self.scope,
            )
        else:
            await self.eufy.async_login(
                verify_code=verify_code,
                captcha_id=captcha_id,
                captcha_answer=captcha_answer,
                login_id=self.login_id,
                force=self.take_over,
                scope=self.scope,
            )

    async def async_new_captcha(self) -> None:
        """Fetch another picture for the captcha, without a sign-in, and answer it next.

        Raises what the library's fetch raises; ``LoginChallengeError`` (``verify_code``)
        while the challenge's scope waits for an e-mailed code.
        """
        captcha = await self.eufy.async_new_captcha(
            login_id=self.login_id or None, scope=self.scope
        )
        self.captcha_id = captcha.captcha_id
        self.captcha_image = captcha.captcha_image

    async def async_close(self) -> None:
        """Close the held client, which saves the account store."""
        await self.eufy.async_close()


async def async_run_push(eufy: EufySecurity) -> None:
    """Start the cloud push listener, and start it again until it listens.

    For a background task of setup, after the platforms are forwarded: a start can
    take the library's whole deadline. ``async_start`` never raises for push. Once
    the listener has listened, the library supervises it and restarts it by itself;
    a first start that failed is not retried by the library, so it is retried here,
    with a doubling wait from ``PUSH_START_RETRY_MIN_SECONDS`` to
    ``PUSH_START_RETRY_MAX_SECONDS``, never sooner than a cloud hold-off allows. The
    entry's unload cancels the task. No local session is started here.
    """
    delay = PUSH_START_RETRY_MIN_SECONDS
    while True:
        await eufy.async_start(p2p=False, push=True)
        if eufy.push_running:
            return
        error = eufy.push_error
        hold_off = error.retry_after if isinstance(error, RateLimitedError) else None
        wait = max(delay, hold_off or 0.0)
        _LOGGER.debug(
            "Cloud push did not start (%s); next attempt in %.0f s",
            type(error).__name__ if error is not None else "no error",
            wait,
        )
        await asyncio.sleep(wait)
        delay = min(delay * 2, PUSH_START_RETRY_MAX_SECONDS)


def mqtt_lock_serials(eufy: EufySecurity, serials: Iterable[str]) -> list[str]:
    """The locks among ``serials`` (listed devices, which ``lock_control`` always finds)
    the library commands over eufy's MQTT broker (``lock_control(...).path`` ``mqtt``)."""
    return [serial for serial in serials if eufy.lock_control(serial).path == "mqtt"]


def station_less_locks(eufy: EufySecurity) -> tuple[CloudDevice, ...]:
    """The locks no built station of the client serves that the client serves itself over
    eufy's MQTT broker (``unserved_devices`` rows whose ``served_by`` is ``mqtt``), in list
    order. A lock another entry's account serves reads ``other_account`` and is not here."""
    return tuple(u.device for u in eufy.unserved_devices if u.served_by == "mqtt")


def start_lock_mqtt(
    hass: HomeAssistant, entry: ConfigEntry[Any], eufy: EufySecurity, locks: Iterable[str]
) -> EufyMqttAccount | None:
    """Serve the entry's MQTT locks: one ``EufyMqttAccount`` on the client's cloud, handed
    to the client (``use_mqtt``) and started with the device list in the background (a
    connect can take the library's whole wait). None, and nothing built, when no lock of
    ``locks`` takes its commands over MQTT, or when the install lacks the library's ``mqtt``
    extra the manifest requires (one warning; those locks then refuse lock and unlock). Its
    certificate fetch never signs in: a cloud error there reaches the entry's router as the
    client's ``CloudProblem`` (reauth or the account's repair). Stop it with
    :func:`async_stop_lock_mqtt`.
    """
    served = mqtt_lock_serials(eufy, locks)
    if not served:
        return None
    try:
        account = EufyMqttAccount(eufy.cloud)
    except MissingDependencyError as err:
        _LOGGER.warning(
            "%d lock(s) of this account take their commands over eufy's MQTT broker, but the "
            "library's MQTT client (eufy-home-security[%s], a requirement of this "
            "integration) is not installed; they show their state but refuse lock and "
            "unlock until the integration is installed again",
            len(served),
            err.extra,
        )
        return None
    eufy.use_mqtt(account)
    entry.async_create_background_task(
        hass,
        _async_start_lock_mqtt(account, eufy.listed_devices.values()),
        name=f"{DOMAIN} lock MQTT start",
    )
    return account


async def _async_start_lock_mqtt(account: EufyMqttAccount, devices: Iterable[Any]) -> None:
    """Start the account's connections; a failure is logged, and the next device-list
    refresh starts what is missing."""
    try:
        await account.async_start(devices)
    except EufySecurityError as err:
        _LOGGER.warning("The MQTT connection for locks did not start: %s", type(err).__name__)


async def async_update_lock_mqtt(eufy: EufySecurity, account: EufyMqttAccount | None) -> None:
    """Hand a refreshed device list to the MQTT account, when the entry runs one; a
    failure is logged."""
    if account is None:
        return
    try:
        await account.async_update_devices(eufy.listed_devices.values())
    except EufySecurityError as err:
        _LOGGER.warning(
            "The MQTT connection for locks did not follow the device list: %s", type(err).__name__
        )


async def async_stop_lock_mqtt(account: EufyMqttAccount) -> None:
    """Stop the account's connections, waiting at most ``LOCK_MQTT_STOP_TIMEOUT_SECONDS``:
    a stop given up on still stops every client, so the client's close (which takes the
    account back with ``use_mqtt(None)`` and saves the account store) ends inside Home
    Assistant's unload wait, before a reload builds the next client."""
    try:
        async with asyncio.timeout(LOCK_MQTT_STOP_TIMEOUT_SECONDS):
            await account.async_stop()
    except TimeoutError:
        _LOGGER.debug(
            "The MQTT connection for locks still stops after %.0f s; it ends in the background",
            LOCK_MQTT_STOP_TIMEOUT_SECONDS,
        )
    except EufySecurityError as err:
        _LOGGER.debug("The MQTT connection for locks stopped with %s", type(err).__name__)


def streaming(entry: EufyConfigEntry) -> StreamManager | None:
    """The entry's live-stream manager, or ``None`` before setup has built it.

    For the entity modules, and for the same reason as :func:`session_replaced`:
    they may not name the manager's module (a platform importing ``streaming`` would
    break the one-directional module graph the boundary gate enforces), and a setting
    can in principle be written while ``runtime_data`` is still being assembled.
    ``None`` then, and the caller does nothing.
    """
    return getattr(entry.runtime_data, "streaming", None)


@dataclass(slots=True)
class EufyRuntimeData:
    """What one loaded config entry owns: the client, the coordinators per station, the router.

    ``coordinators`` poll each station's parameter dump; ``storage`` reads each
    station's storage record on its own schedule. Both are keyed by station serial.
    ``snapshots`` holds every camera's latest still; ``presets`` the preset
    images of every pan/tilt camera; ``streaming`` the live
    broadcast of every camera the library grades capable of one, each opened only when
    a viewer connects. ``history`` writes every still and clip file; ``recordings``
    copies each HomeBase recording into it, None while the event-videos option is off;
    ``station_recordings`` lists and fetches them on request. ``lock_mqtt`` is the MQTT
    account serving the entry's MQTT locks, None when it runs none. ``mqtt_locks`` are the
    serials of the locks no station of the entry serves that it serves over MQTT
    (:func:`station_less_locks`), as setup found them. ``recording_matches`` waits for the
    recording of each detection whose push names none. ``chimes`` are the doorbells' chimes
    setup built entities for (:func:`.chimes.account_chimes`). ``card_refresh`` is the last
    device-list request a HomeBase card started (:mod:`.homebase`), None before one.
    """

    eufy: EufySecurity
    coordinators: dict[str, StationCoordinator]
    router: EventRouter
    storage: dict[str, StorageCoordinator]
    snapshots: SnapshotManager
    presets: PresetManager
    streaming: StreamManager
    history: EventHistory
    recordings: RecordingManager | None = None
    station_recordings: StationRecordings | None = None
    lock_mqtt: EufyMqttAccount | None = None
    recording_matches: RecordingMatcher | None = None
    mqtt_locks: tuple[str, ...] = ()
    chimes: frozenset[ChimeSpec] = frozenset()
    card_refresh: asyncio.Task[None] | None = None


type EufyConfigEntry = ConfigEntry[EufyRuntimeData]
