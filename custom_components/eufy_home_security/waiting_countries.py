"""The repair for sign-in countries eufy does not serve yet.

After a change of the sign-in countries the library keeps those before it in use, with their
devices, until eufy serves the new ones (``CloudStatus.countries_waiting``). Nothing is raised
for a country that waits, so this repair is all the user sees of it.

One issue per account. It is fixable while a sign-in by the user helps, which its fix leads to
(``repairs.CountrySignInFix``). It outlives a reload and an entry that is not loaded: the
sign-in dialog unloads the entry. It goes when no country waits, and with the entry.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.translation import async_get_translations

from eufy_home_security import CloudStatus, CountryRefusal, CountryStatus, EufySecurityError

from . import runtime
from .const import DOMAIN, ISSUE_COUNTRY_SIGN_IN, ISSUE_COUNTRY_WAITING
from .country_names import country_name
from .errors import account_label, issue_docs_url, markdown_list

_LOGGER = logging.getLogger(__name__)

_QUESTIONS: Final = (CountryRefusal.VERIFY_CODE, CountryRefusal.CAPTCHA)
_TEXTS: Final = f"component.{DOMAIN}.selector.country_waiting.options."
_NO_ANSWER: Final = "no_answer"
_CASE: Final = re.compile(r"([A-Z]{2})\.([a-z_]+)")


def _prefixes(entry_id: str) -> tuple[str, str]:
    return (f"{ISSUE_COUNTRY_SIGN_IN}_{entry_id}_", f"{ISSUE_COUNTRY_WAITING}_{entry_id}_")


def _issue_ids(hass: HomeAssistant, entry_id: str) -> list[str]:
    """The entry's issues of this kind, one an ignore alone keeps over a restart included."""
    return [
        issue_id
        for domain, issue_id in ir.async_get(hass).issues
        if domain == DOMAIN and issue_id.startswith(_prefixes(entry_id))
    ]


def delete_issue(hass: HomeAssistant, entry_id: str, *, keep: str | None = None) -> None:
    """Withdraw the entry's issue, ignored or not, except the one with the id ``keep``."""
    for issue_id in _issue_ids(hass, entry_id):
        if issue_id != keep:
            ir.async_delete_issue(hass, DOMAIN, issue_id)


def sign_in_helps(status: CountryStatus) -> bool:
    """Whether a sign-in by the user can put the country in use: eufy asked a question, or
    refuses a session that nothing renews by itself."""
    if status.scope is None:
        return False
    return status.refusal in _QUESTIONS or (
        status.refusal is CountryRefusal.SESSION and status.next_login_in is None
    )


def _reasons(
    hass: HomeAssistant, entry_id: str, waiting: Mapping[str, CountryStatus]
) -> dict[str, str]:
    """The reason per country. One eufy gives no reason for now (a wait is over, no network)
    keeps the one shown before, so the same case stays the same issue."""
    before: dict[str, str] = {}
    for issue_id in _issue_ids(hass, entry_id):
        before |= dict(_CASE.findall(issue_id))
    return {
        code: str(status.refusal) if status.refusal is not None else before.get(code, _NO_ANSWER)
        for code, status in waiting.items()
    }


def _retry(status: CountryStatus, *, login_country_waits: bool) -> str | None:
    """The text on whether Home Assistant tries again, without a time, which would go stale;
    None after a question, which only the user can answer."""
    if status.refusal in _QUESTIONS:
        return None
    if status.next_login_in is None:
        return "no_retry"
    return "tries_at_restart" if login_country_waits else "tries_again"


class WaitingCountries:
    """Keeps the issue in step with one client's cloud status, whose read sends nothing.

    ``read_status`` is the client's ``async_cloud_status``. Nothing is written once the client
    closes, so a read that a reload overtakes leaves the issue to the next setup.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry[Any],
        read_status: Callable[[], Awaitable[CloudStatus]],
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._read_status = read_status
        self._closed = False

    @callback
    def async_close(self) -> None:
        self._closed = True

    @callback
    def async_list_fetched(self) -> None:
        """eufy answered a device list, which may have put a country in use."""
        self._entry.async_create_background_task(
            self._hass, self.async_sync(), name=f"{DOMAIN} waiting countries"
        )

    async def async_sync(self) -> None:
        """Show, update or withdraw the issue; a status that cannot be read changes nothing."""
        # Before the status: nothing is awaited between reading that and writing the issue.
        texts = await async_get_translations(
            self._hass, self._hass.config.language, "selector", {DOMAIN}
        )
        try:
            waiting = (await self._read_status()).countries_waiting
        except EufySecurityError as err:
            _LOGGER.debug("The waiting countries could not be read: %s", type(err).__name__)
            return
        if self._closed or self._entry.disabled_by is not None:
            return
        if waiting:
            _show_issue(self._hass, self._entry, waiting, texts)
        else:
            delete_issue(self._hass, self._entry.entry_id)


def _show_issue(
    hass: HomeAssistant,
    entry: ConfigEntry[Any],
    waiting: Mapping[str, CountryStatus],
    texts: Mapping[str, str],
) -> None:
    """The issue for ``waiting``, a country the user can sign in to first.

    The id names each country with its reason, so an ignore holds for the case it was given
    for: another country or reason shows again.
    """
    order = sorted(
        waiting,
        key=lambda code: (
            waiting[code].refusal not in _QUESTIONS,
            not sign_in_helps(waiting[code]),
        ),
    )
    first = order[0]
    fixable = sign_in_helps(waiting[first])
    reasons = _reasons(hass, entry.entry_id, waiting)
    configured = runtime.login_countries(hass, entry.options)
    login_country = configured if isinstance(configured, str) else configured[0]
    lines = []
    for code in order:
        retry = _retry(waiting[code], login_country_waits=login_country in waiting)
        parts = [texts[_TEXTS + key] for key in (reasons[code], retry) if key is not None]
        lines.append(f"{country_name(code)}: {' '.join(parts)}")
    key = ISSUE_COUNTRY_SIGN_IN if fixable else ISSUE_COUNTRY_WAITING
    case = "-".join(f"{code}.{reasons[code]}" for code in sorted(waiting))
    issue_id = f"{key}_{entry.entry_id}_{case}"
    delete_issue(hass, entry.entry_id, keep=issue_id)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,  # hidden while the entry is disabled
        data={"entry_id": entry.entry_id, "scope": waiting[first].scope},
        is_fixable=fixable,
        severity=ir.IssueSeverity.WARNING,
        translation_key=key,
        translation_placeholders={
            "account": account_label(entry),
            "country": country_name(first),
            "countries": markdown_list(lines),
        },
        learn_more_url=issue_docs_url(key),
    )
