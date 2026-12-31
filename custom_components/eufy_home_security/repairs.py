"""Fix flows for the integration's fixable repair issues.

Home Assistant's repairs integration calls :func:`async_create_fix_flow` when the
user opens a fixable issue, and deletes the issue itself when the flow ends in
``create_entry``. An abort leaves the
issue in place.

A fix never builds a second ``EufySecurity``: it uses the loaded entry's own client
(``entry.runtime_data.eufy``), because two live instances on one account store would
overwrite each other's cache (library guide, "One live instance per store"). A fix
on an entry that is not loaded aborts, but for the session-refused one, which only opens
the sign-in dialog.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Final, cast

import probatio as vol
from homeassistant.components.repairs import (
    ConfirmRepairFlow,
    FlowType,
    RepairsFlow,
    RepairsFlowResult,
)
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlowContext,
    ConfigFlowResult,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from eufy_home_security import (
    CloudInvite,
    EufySecurityError,
    InviteCodeError,
    KeyOverrideError,
    KeyOverrideRefusal,
    KeyRejectedCause,
    NoCachedSessionError,
    SessionReplacedError,
    UnsupportedError,
)

from . import (
    async_reset_variant_rows,
    errors,
    runtime,
    variant_reset_key,
    variant_reset_plan,
    variant_reset_summary,
)
from .const import (
    CONF_CLOUD_PUSH,
    DATA_OPENED_BY,
    DATA_PASSWORD_REFUSED,
    DATA_SCOPE,
    DOMAIN,
    ISSUE_COUNTRY_SIGN_IN,
    ISSUE_KEY_REJECTED,
    ISSUE_PENDING_INVITES,
    ISSUE_PUSH_NEEDED,
    ISSUE_SESSION_REFUSED,
    ISSUE_SESSION_REPLACED,
    ISSUE_VARIANT_RESET,
)
from .country_names import country_name
from .runtime import EufyConfigEntry

_LOGGER = logging.getLogger(__name__)

# The pending-invitations fix's code field.
_CODE: Final = "code"
# The placeholder of each fix form's link to its troubleshooting row: the fix dialog
# shows the description, not the issue's learn-more link.
_DOCS_URL: Final = "docs_url"
# The key-rejected fix's retry form per library finding (KeyRejectedError.cause); any
# other: confirm. Each listed finding also offers the key override (library guide, "A key
# filed under another cipher": every cause but unwrap_failed).
_KEY_REJECTED_STEPS: Final[Mapping[str, str]] = {
    KeyRejectedCause.KEY_MISMATCH: "confirm_no_key_opens",
    KeyRejectedCause.KEY_UNDER_OTHER_ID: "confirm_other_key_opens",
    KeyRejectedCause.EARLIER_KEY_COPY: "confirm_earlier_key_opens",
}
# The key-override abort per KeyOverrideError.reason.
_OVERRIDE_REFUSALS: Final[Mapping[KeyOverrideRefusal, str]] = {
    KeyOverrideRefusal.NO_REJECTED_REPLY: "override_no_rejected_reply",
    KeyOverrideRefusal.NOT_ECIES: "override_not_ecies",
    KeyOverrideRefusal.NAMED_KEY_WORKS: "override_named_key_works",
    KeyOverrideRefusal.NO_MATCHING_KEY: "override_no_matching_key",
}


def _text(value: object) -> str:
    """A placeholder's text: empty for a value the issue data does not hold."""
    return "" if value is None else str(value)


def _loaded_entry(hass: HomeAssistant, entry_id: str) -> EufyConfigEntry | None:
    """The entry, when it exists and is loaded; a fix needs its live client."""
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        return None
    return cast(EufyConfigEntry, entry)


class SessionReplacedFix(RepairsFlow):
    """Take the eufy session back after another client's login ended it.

    This is one of the two places the integration logs in without a password the
    user has just typed (the other is a Reconfigure submit with the field left
    empty), and it does so only after the user confirms: the confirm step's submit
    branch runs one forced login through
    ``runtime.async_login_with_saved_password(take_over=True)``. Taking the session
    back signs the other client out, which is why it is the user's decision and
    never automatic.

    The login goes through the runtime helper, the integration's one forced-login
    call. The library releases the session-replaced latch only once that login
    succeeds, so a failure leaves the store latched, the abort text below is true
    (nothing changed, the repair stays open), and the next setup raises on the latch
    instead of signing in by itself.
    """

    def __init__(self, entry_id: str) -> None:
        self._entry_id = entry_id

    async def async_step_init(self, user_input: dict[str, str] | None = None) -> RepairsFlowResult:
        """Open straight on the confirmation."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Ask first; on submit, one forced login through the runtime helper, then reload."""
        if user_input is None:
            entry = self.hass.config_entries.async_get_entry(self._entry_id)
            return self.async_show_form(
                step_id="confirm",
                data_schema=vol.Schema({}),
                description_placeholders={
                    "account": errors.account_label(entry) if entry is not None else "",
                    _DOCS_URL: errors.issue_docs_url(ISSUE_SESSION_REPLACED),
                },
            )
        entry = _loaded_entry(self.hass, self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_not_loaded")
        try:
            await runtime.async_login_with_saved_password(entry.runtime_data.eufy, take_over=True)
        except EufySecurityError as err:
            _LOGGER.warning(
                "Signing in to eufy again failed (%s); the repair stays open",
                type(err).__name__,
            )
            return self.async_abort(reason="login_failed")
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_create_entry(data={})


class _SignInFix(RepairsFlow):
    """Open the sign-in dialog for the one sign-in country an issue is about.

    Signs in nowhere itself: a confirmation leads on to the entry's re-authentication dialog,
    whose submit is the sign-in and whose steps ask for eufy's code or captcha. The dialog
    keeps the login scope the issue has at the submit; when that is no longer the one the
    confirmation named, the confirmation shows again. Works for an entry that is not loaded
    too (a setup that retries). The flow ends in an abort, so the issue stays until eufy
    accepts a sign-in or the country's session.
    """

    issue_key: str

    def __init__(self, entry_id: str, issue_id: str) -> None:
        self._entry_id = entry_id
        self._issue_id = issue_id
        self._shown: str | None = None

    def _confirm_form(self, entry: ConfigEntry, country: str) -> RepairsFlowResult:
        """What the sign-in to ``country`` costs."""
        raise NotImplementedError

    async def async_step_init(self, user_input: dict[str, str] | None = None) -> RepairsFlowResult:
        """Open straight on the confirmation."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Say what a sign-in costs; on submit, lead on to the sign-in dialog."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None or entry.disabled_by is not None:
            return self.async_abort(reason="entry_not_enabled")
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self._issue_id)
        if issue is None:
            for flow in self._open_dialogs(entry):
                return self._lead_to(flow["flow_id"])
            return self.async_abort(reason="repair_gone")
        named = (issue.data or {}).get("scope")
        scope = named if isinstance(named, str) else None
        if user_input is None or scope != self._shown:
            self._shown = scope
            country = country_name(errors.sign_in_country(self.hass, entry, scope))
            return self._confirm_form(entry, errors.markdown_literal(country))
        password_refused = (issue.data or {}).get(DATA_PASSWORD_REFUSED) is True
        return self._lead_to(await self._async_sign_in_flow(entry, scope, password_refused))

    def _lead_to(self, flow_id: str) -> RepairsFlowResult:
        return self.async_abort(reason="sign_in_opened", next_flow=(FlowType.CONFIG_FLOW, flow_id))

    def _open_dialogs(self, entry: ConfigEntry) -> Iterable[ConfigFlowResult]:
        return entry.async_get_active_flows(self.hass, {SOURCE_REAUTH, SOURCE_RECONFIGURE})

    async def _async_sign_in_flow(
        self, entry: ConfigEntry, scope: str | None, password_refused: bool
    ) -> str:
        """The id of the entry's open sign-in dialog, else of a new re-authentication one for
        ``scope``. A password form a fix or the user opened for another country is closed
        first.

        Not Reconfigure: the frontend leaves a dialog it was led to open on the server when
        the user closes it. Home Assistant lists an open re-authentication, but no open
        Reconfigure, and starts no re-authentication beside either.
        """
        errors.end_sign_in_forms_elsewhere(self.hass, entry, scope)
        for flow in self._open_dialogs(entry):
            return flow["flow_id"]
        opened = await self.hass.config_entries.flow.async_init(
            DOMAIN,
            context=ConfigFlowContext(
                source=SOURCE_REAUTH,
                entry_id=entry.entry_id,
                unique_id=entry.unique_id,
                title_placeholders={"name": entry.title},
            ),
            data={
                **entry.data,
                DATA_SCOPE: scope,
                DATA_OPENED_BY: self.issue_key,
                DATA_PASSWORD_REFUSED: password_refused,
            },
        )
        return opened["flow_id"]


class SessionRefusedFix(_SignInFix):
    """Sign in again to the country whose kept session eufy refuses: eufy answers this
    account's sign-in with a code to type. An open form ends when eufy accepts the session."""

    issue_key = ISSUE_SESSION_REFUSED

    def _confirm_form(self, entry: ConfigEntry, country: str) -> RepairsFlowResult:
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            description_placeholders={
                "account": errors.markdown_literal(errors.account_label(entry)),
                "country": country,
                _DOCS_URL: errors.issue_docs_url(ISSUE_SESSION_REFUSED),
            },
        )


class CountrySignInFix(_SignInFix):
    """Sign in to a country eufy does not serve yet, for the question it asks, or with another
    password than the one it refused. The entry then reloads with that country in use."""

    issue_key = ISSUE_COUNTRY_SIGN_IN

    def _confirm_form(self, entry: ConfigEntry, country: str) -> RepairsFlowResult:
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self._issue_id)
        shown = (issue.translation_placeholders if issue is not None else None) or {}
        data = (issue.data if issue is not None else None) or {}
        return self.async_show_form(
            step_id="confirm_password" if data.get(DATA_PASSWORD_REFUSED) is True else "confirm",
            data_schema=vol.Schema({}),
            description_placeholders={
                "account": errors.markdown_literal(errors.account_label(entry)),
                "country": country,
                "countries": shown.get("countries", ""),
                "before": shown.get("before", ""),
                "going_back": shown.get("going_back", ""),
                _DOCS_URL: errors.issue_docs_url(ISSUE_COUNTRY_SIGN_IN),
            },
        )

    async_step_confirm_password = _SignInFix.async_step_confirm


class KeyRejectedFix(RepairsFlow):
    """Allow one more key fetch for a station that rejects its re-fetched key, or let it
    use another key of its owner that opens its reply.

    The library fetches a rejected station key again at most once, then latches. The
    retry releases that station's latch through the loaded client's
    ``async_reset_key_refresh`` and reloads the entry, so the station's next rejected
    handshake may fetch its key once more; the library's per-station cipher cooldown
    still applies. The retry form's step id follows the rejection's ``cause`` in the
    issue data (:meth:`_step`), so each finding has its own text with its cipher ids.

    For every finding but ``unwrap_failed`` the fix opens on a menu that also offers the
    key override (``async_enable_key_override``): the eufy app has no such step, so it is
    the user's choice. It runs on the loaded client, which holds the rejected reply, and
    only then reloads; the new client connects with the stored key. Neither choice signs
    in. The station is found through its device, so the issue holds no serial.
    """

    def __init__(self, entry_id: str, device_id: str, finding: Mapping[str, object]) -> None:
        self._entry_id = entry_id
        self._device_id = device_id
        self._finding = finding

    async def async_step_init(self, user_input: dict[str, str] | None = None) -> RepairsFlowResult:
        """Open on the menu for a finding the override can serve, else on the retry."""
        if str(self._finding.get("cause")) not in _KEY_REJECTED_STEPS:
            return await self.async_step_confirm()
        return await self.async_step_menu()

    async def async_step_menu(self, user_input: dict[str, str] | None = None) -> RepairsFlowResult:
        """The finding's retry form, or the key override."""
        retry = self._step(self._finding.get("cause"))
        return self.async_show_menu(
            step_id="menu",
            menu_options=[retry, "use_matching_key"],
            description_placeholders={
                "station": self._station(),
                _DOCS_URL: errors.issue_docs_url(ISSUE_KEY_REJECTED),
            },
        )

    @staticmethod
    def _step(cause: object) -> str:
        """The form for the library's finding: no held key opens the station's reply, one
        held under another cipher id does, an earlier copy of its own does, or none made."""
        return _KEY_REJECTED_STEPS.get(str(cause), "confirm")

    def _station(self) -> str:
        device = dr.async_get(self.hass).async_get(self._device_id)
        return errors.station_label(device) if device is not None else ""

    def _serial(self) -> tuple[EufyConfigEntry, str] | None:
        """The loaded entry and the station's serial, from its registered device."""
        entry = _loaded_entry(self.hass, self._entry_id)
        device = dr.async_get(self.hass).async_get(self._device_id)
        if entry is None or device is None:
            return None
        serial = next(
            (identifier for domain, identifier in device.identifiers if domain == DOMAIN), None
        )
        return None if serial is None else (entry, serial)

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Ask first; on submit, release the station's latch and reload the entry."""
        if user_input is None:
            ids = ("cipher_id", "matching_cipher_id", "other_keys_tried")
            return self.async_show_form(
                step_id=self._step(self._finding.get("cause")),
                data_schema=vol.Schema({}),
                description_placeholders={
                    "station": self._station(),
                    **{key: _text(self._finding.get(key)) for key in ids},
                    _DOCS_URL: errors.issue_docs_url(ISSUE_KEY_REJECTED),
                },
            )
        found = self._serial()
        if found is None:
            return self.async_abort(reason="entry_not_loaded")
        entry, serial = found
        try:
            await entry.runtime_data.eufy.async_reset_key_refresh(serial)
        except EufySecurityError as err:
            _LOGGER.warning(
                "Allowing another HomeBase key fetch failed (%s); the repair stays open",
                type(err).__name__,
            )
            return self.async_abort(reason="reset_failed")
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_create_entry(data={})

    async_step_confirm_no_key_opens = async_step_confirm
    async_step_confirm_other_key_opens = async_step_confirm
    async_step_confirm_earlier_key_opens = async_step_confirm

    async def async_step_use_matching_key(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Ask first; on submit, store the key override on the loaded client, then reload."""
        if user_input is None:
            return self.async_show_form(
                step_id="use_matching_key",
                data_schema=vol.Schema({}),
                description_placeholders={
                    "station": self._station(),
                    _DOCS_URL: errors.issue_docs_url(ISSUE_KEY_REJECTED),
                },
            )
        found = self._serial()
        if found is None:
            return self.async_abort(reason="entry_not_loaded")
        entry, serial = found
        try:
            # Before the reload: the running client holds the reply the key is checked on.
            await entry.runtime_data.eufy.async_enable_key_override(serial)
        except KeyOverrideError as err:
            return self.async_abort(reason=_OVERRIDE_REFUSALS[err.reason])
        except EufySecurityError as err:
            _LOGGER.warning(
                "Storing a key override failed (%s); the repair stays open", type(err).__name__
            )
            return self.async_abort(reason="override_failed")
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_create_entry(data={})


class PendingInvitesFix(RepairsFlow):
    """Accept the pending eufy invitations here, one form each, then load the devices.

    Opening the fix reads the invitations afresh through the loaded client (login-free)
    and shows the first; each accepted one leads to the next, and the last ends the fix.
    One Home Assistant cannot accept (a home appliance) is passed over and named at the
    end, to accept in the eufy app.
    With none left (accepted in the eufy app meanwhile), or none readable, it opens on
    a confirmation that loads the devices. An accept goes through the library, which
    checks an inviter's code on this host and sends nothing when it is missing or
    wrong; the code field shows only for an invitation that needs one. Finishing,
    confirming, closing the fix after an accept, and a lapsed region session each
    reload the entry once with one rescan at its setup
    (``runtime.request_rescan_at_setup``): every login scope is asked for its devices
    and the invitations are read again; a scope whose session lapsed costs a sign-in
    at setup. An entry that is not loaded is not set up by this; its next setup
    rescans. Home names, inviters and codes are never logged.
    """

    def __init__(self, entry_id: str) -> None:
        self._entry_id = entry_id
        self._invites: list[CloudInvite] = []
        self._chosen: CloudInvite | None = None
        self._accepted = False
        self._accepting = False
        self._removed = False
        self._reloaded = False
        self._in_app: list[CloudInvite] = []
        self._read: list[CloudInvite] = []

    def _account(self) -> str:
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        return errors.account_label(entry) if entry is not None else ""

    def _reload(self) -> None:
        """Ask every login scope once at the entry's next setup; reload it when it runs,
        is being set up or waits to retry, never setting up an entry the user unloaded.
        Nothing while Home Assistant stops."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None or self.hass.is_stopping or self._reloaded:
            return
        self._reloaded = True
        runtime.request_rescan_at_setup(self.hass, self._entry_id)
        runtime.request_invites_at_setup(self.hass, self._entry_id)
        if entry.state in (
            ConfigEntryState.LOADED,
            ConfigEntryState.SETUP_RETRY,
            ConfigEntryState.SETUP_IN_PROGRESS,
        ):
            self.hass.config_entries.async_schedule_reload(self._entry_id)

    @callback
    def async_remove(self) -> None:
        """After an accept, finished or closed: reload, so the shared devices are listed.

        Closed while an accept is still running, :meth:`_async_accept` reloads when it
        ends, so the reload never closes the client an accept is using.
        """
        self._removed = True
        if self._accepted and not self._accepting:
            self._reload()

    async def _async_accept(
        self, entry: EufyConfigEntry, invite: CloudInvite, code: str | None
    ) -> None:
        """Accept through the entry's client; reload at the end when the fix was closed
        meanwhile and something was accepted."""
        self._accepting = True
        try:
            await entry.runtime_data.eufy.async_accept_invite(invite, code=code)
            self._accepted = True
            runtime.forget_invite(self.hass, self._entry_id, invite)
        finally:
            self._accepting = False
            if self._removed and self._accepted:
                self._reload()

    async def async_step_init(self, user_input: dict[str, str] | None = None) -> RepairsFlowResult:
        """Read the invitations; show the first, or the confirmation when none is open."""
        entry = _loaded_entry(self.hass, self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_not_loaded")
        # Every invitation a read returns can be accepted, from a partial read too; the
        # read updates the last one as a press does, so the reload names no stale one.
        read = await runtime.async_read_pending(entry.runtime_data.eufy)
        self._invites = list(read.invites) if read is not None else []
        if read is not None:
            shown = runtime.shown_invite_regions(self.hass, self._entry_id)
            listed = runtime.listed_invites(self.hass, self._entry_id, read)
            if listed is not None:
                runtime.remember_invites(self.hass, self._entry_id, listed)
            if not self._invites and listed != []:
                # A listed invitation's scope did not answer, so none found does not
                # mean none is open. The repair stays. A scope without a session that a
                # sign-in asks again (not asked; suspended and listed) is signed in to by
                # a reload; a failed request is tried again later. A refused extra
                # country is not signed in to again (its sign-in would be refused): only
                # a change of the extra countries asks it again.
                account = {"account": errors.markdown_literal(self._account())}
                eufy = entry.runtime_data.eufy
                removed = runtime.removed_countries(
                    eufy,
                    runtime.login_countries(self.hass, entry.options),
                    await eufy.async_cloud_status(),
                )
                # No reload signs in to a country the options no longer name.
                if set(read.not_asked) - removed.keys() or not shown.isdisjoint(read.suspended):
                    self._reload()
                    return self.async_abort(
                        reason="invites_partly_read_reload", description_placeholders=account
                    )
                if not shown.isdisjoint(read.refused):
                    return self.async_abort(
                        reason="invites_partly_read_refused", description_placeholders=account
                    )
                return self.async_abort(
                    reason="invites_partly_read", description_placeholders=account
                )
        self._read = list(self._invites)
        if not self._invites:
            return await self.async_step_confirm()
        self._chosen = self._invites[0]
        return await self.async_step_accept()

    async def async_step_accept(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Accept the shown invitation, with the inviter's code when it needs one; then
        the next one. One Home Assistant cannot accept is passed over and named when the
        last one is done; with none passed over, the fix finishes."""
        invite = self._chosen
        entry = _loaded_entry(self.hass, self._entry_id)
        if invite is None or entry is None:
            return self.async_abort(reason="entry_not_loaded")
        if self._accepting:
            # A second submit while the first accept runs only shows the form again.
            user_input = None
        form_errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self._async_accept(entry, invite, user_input.get(_CODE) or None)
            except InviteCodeError as err:
                form_errors[_CODE] = "code_missing" if err.missing else "wrong_code"
            except UnsupportedError:
                self._in_app.append(invite)
            except NoCachedSessionError:
                # The reload signs in to the region again; the invitation stays open.
                self._reload()
                return self.async_abort(reason="session_lapsed")
            except SessionReplacedError:
                errors.raise_session_replaced_issue(self.hass, entry)
                return self.async_abort(reason="session_replaced")
            except EufySecurityError as err:
                _LOGGER.warning(
                    "Accepting a eufy invitation failed (%s); the repair stays open",
                    type(err).__name__,
                )
                return self.async_abort(reason="accept_failed")
            if not form_errors:
                self._invites = [other for other in self._invites if other is not invite]
                if not self._invites:
                    return self._async_done()
                invite = self._chosen = self._invites[0]
        schema = (
            vol.Schema(
                {
                    vol.Required(_CODE): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    )
                }
            )
            if invite.needs_code
            else vol.Schema({})
        )
        return self.async_show_form(
            step_id="accept_code" if invite.needs_code else "accept",
            data_schema=schema,
            errors=form_errors,
            description_placeholders={
                "account": errors.markdown_literal(self._account()),
                "invitation": errors.markdown_literal(
                    errors.invite_choice_label(invite, self._invites)
                ),
                _DOCS_URL: errors.issue_docs_url(ISSUE_PENDING_INVITES),
            },
        )

    async_step_accept_code = async_step_accept

    def _async_done(self) -> RepairsFlowResult:
        """Every invitation shown: finish, or name the ones left to the eufy app."""
        if not self._in_app:
            return self.async_create_entry(data={})
        return self.async_abort(
            reason="accept_in_app",
            description_placeholders={
                "invitation": errors.markdown_literal(
                    # labelled against every invitation read, so two alike stay apart
                    "; ".join(errors.invite_choice_label(i, self._read) for i in self._in_app)
                )
            },
        )

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """None open any more: on submit, reload with one rescan."""
        if user_input is None:
            return self.async_show_form(
                step_id="confirm",
                data_schema=vol.Schema({}),
                description_placeholders={
                    "account": errors.markdown_literal(self._account()),
                    _DOCS_URL: errors.issue_docs_url(ISSUE_PENDING_INVITES),
                },
            )
        if _loaded_entry(self.hass, self._entry_id) is None:
            return self.async_abort(reason="entry_not_loaded")
        self._reload()
        return self.async_create_entry(data={})


class PushNeededFix(RepairsFlow):
    """Switch cloud push on for an account whose stations send detections only that way.

    On confirmation the entry's ``cloud_push`` option is set and the entry reloaded,
    which starts push in the background; the fix itself sends nothing.
    """

    def __init__(self, entry_id: str) -> None:
        self._entry_id = entry_id

    async def async_step_init(self, user_input: dict[str, str] | None = None) -> RepairsFlowResult:
        """Open straight on the confirmation."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Ask first, naming the stations the issue shows; on submit, set the option and
        reload."""
        if user_input is None:
            entry = self.hass.config_entries.async_get_entry(self._entry_id)
            issue = errors.case_issue(self.hass, errors.push_needed_issue_base(self._entry_id))
            placeholders = (issue.translation_placeholders if issue is not None else None) or {}
            return self.async_show_form(
                step_id="confirm",
                data_schema=vol.Schema({}),
                description_placeholders={
                    "account": errors.account_label(entry) if entry is not None else "",
                    "stations": placeholders.get("stations", ""),
                    _DOCS_URL: errors.issue_docs_url(ISSUE_PUSH_NEEDED),
                },
            )
        entry = _loaded_entry(self.hass, self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_not_loaded")
        self.hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_CLOUD_PUSH: True}
        )
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_create_entry(data={})


class VariantResetFix(RepairsFlow):
    """Reset the controls of setting versions to the eufy app's defaults.

    On confirmation the version the app uses for each device is enabled and the others
    disabled (``async_reset_variant_rows``); controls the user set stay. Enabling one makes
    Home Assistant reload the entry; every setup raises the issue again only while a
    control is left to reset. The form shows the current plan, not the issue's counts, and
    a confirmation applies only that plan: when it changed in between, the form shows the
    new one instead. A plan that changes no control's state aborts and deletes the issue.
    The step id follows the counts (:meth:`_step`), so each case has its own text; a
    submit of any of them applies the plan shown.
    """

    def __init__(self, entry_id: str) -> None:
        self._entry_id = entry_id
        self._shown: frozenset[object] | None = None

    async def async_step_init(self, user_input: dict[str, str] | None = None) -> RepairsFlowResult:
        """Open straight on the confirmation."""
        return await self.async_step_confirm()

    @staticmethod
    def _step(disable: int, enable: int) -> str:
        """The form for the counts: disables only, disables and enables, enables only."""
        if not enable:
            return "confirm"
        return "confirm_swap" if disable else "confirm_enable"

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Ask first, with what changes; on submit, apply the reset shown."""
        entry = _loaded_entry(self.hass, self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_not_loaded")
        plan = variant_reset_plan(self.hass, entry, entry.runtime_data.coordinators.values())
        key = variant_reset_key(plan)
        if user_input is None or key != self._shown:
            summary = variant_reset_summary(self.hass, plan)
            if not summary.disable and not summary.enable:
                errors.delete_variant_reset_issue(self.hass, entry)
                return self.async_abort(reason="nothing_to_reset")
            self._shown = key
            return self.async_show_form(
                step_id=self._step(summary.disable, summary.enable),
                data_schema=vol.Schema({}),
                description_placeholders={
                    "disable": str(summary.disable),
                    "enable": str(summary.enable),
                    "devices": errors.markdown_list(summary.devices),
                    _DOCS_URL: errors.issue_docs_url(ISSUE_VARIANT_RESET),
                },
            )
        async_reset_variant_rows(self.hass, plan)
        return self.async_create_entry(data={})

    async_step_confirm_swap = async_step_confirm
    async_step_confirm_enable = async_step_confirm


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """The fix flow for one of this integration's fixable issues."""
    if issue_id.startswith(f"{ISSUE_SESSION_REPLACED}_") and data is not None:
        return SessionReplacedFix(str(data["entry_id"]))
    if issue_id.startswith(f"{ISSUE_SESSION_REFUSED}_") and data is not None:
        return SessionRefusedFix(str(data["entry_id"]), issue_id)
    if issue_id.startswith(f"{ISSUE_COUNTRY_SIGN_IN}_") and data is not None:
        return CountrySignInFix(str(data["entry_id"]), issue_id)
    if issue_id.startswith(f"{ISSUE_KEY_REJECTED}_") and data is not None:
        return KeyRejectedFix(str(data["entry_id"]), str(data["device_id"]), data)
    if issue_id.startswith(f"{ISSUE_PENDING_INVITES}_") and data is not None:
        return PendingInvitesFix(str(data["entry_id"]))
    if issue_id.startswith(f"{ISSUE_PUSH_NEEDED}_") and data is not None:
        return PushNeededFix(str(data["entry_id"]))
    if issue_id.startswith(f"{ISSUE_VARIANT_RESET}_") and data is not None:
        return VariantResetFix(str(data["entry_id"]))
    return ConfirmRepairFlow()
