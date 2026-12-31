"""The repair for sign-in countries eufy does not serve yet, and what a waiting one leaves alone."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from conftest import wait_until
from country_cloud import (
    CAPTCHA_ANSWER,
    CH_SENSOR,
    CODE,
    DE_SENSOR,
    CountryCloud,
    change_countries,
    confirm_fix,
    device_rows,
    hours_later,
    install,
    open_fix,
    reauth_flows,
    repairs_manager,
    set_up_countries,
)
from eufy_home_security import (
    CountryRefusal,
    CountryStatus,
    EufySecurity,
    SessionRejectedError,
    StorageError,
)
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from homeassistant.config_entries import ConfigEntry, ConfigEntryDisabler, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.generated.countries import COUNTRIES
from homeassistant.helpers import issue_registry as ir

from custom_components.eufy_home_security import errors, runtime, waiting_countries
from custom_components.eufy_home_security.const import (
    DOMAIN,
    ISSUE_COUNTRY_SIGN_IN,
    ISSUE_COUNTRY_WAITING,
)
from custom_components.eufy_home_security.country_names import COUNTRY_NAMES, country_name

_COMPONENT = Path(waiting_countries.__file__).parent


@pytest.fixture
def client_options() -> dict[str, Any]:
    return {"cloud_state_refresh": 9999}


@pytest.fixture
def countries(
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
) -> CountryCloud:
    return install(monkeypatch, fake_cloud, fake_station)


def _notices(hass: HomeAssistant) -> list[ir.IssueEntry]:
    return [
        issue
        for (domain, _), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN
        and issue.active
        and issue.translation_key in (ISSUE_COUNTRY_SIGN_IN, ISSUE_COUNTRY_WAITING)
    ]


def _notice(hass: HomeAssistant) -> ir.IssueEntry:
    (issue,) = _notices(hass)
    return issue


def _lines(issue: ir.IssueEntry) -> list[str]:
    return (issue.translation_placeholders or {})["countries"].splitlines()


def _state(entry: ConfigEntry[Any]) -> ConfigEntryState:
    return entry.state


async def _submit(hass: HomeAssistant, flow_id: str, typed: dict[str, Any]) -> Any:
    result = await hass.config_entries.flow.async_configure(flow_id, typed)
    await hass.async_block_till_done()
    return result


async def _unload(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _follower(
    hass: HomeAssistant, entry: ConfigEntry[Any], read_status: Any
) -> waiting_countries.WaitingCountries:
    return waiting_countries.WaitingCountries(
        hass, entry, read_status, lambda _status: [], lambda _status: True
    )


def _status(refusal: CountryRefusal | None, next_in: float | None, code: str = "CH") -> Any:
    return CountryStatus(scope=f"eu:{code}", refusal=refusal, next_login_in=next_in)


def _answers(monkeypatch: pytest.MonkeyPatch, waiting: dict[str, CountryStatus]) -> None:
    """The library's status names ``waiting``, whatever its cache holds."""
    real = EufySecurity.async_cloud_status

    async def status(self: EufySecurity) -> Any:
        found = await real(self)
        return type(found)(
            **{
                **{name: getattr(found, name) for name in found.__dataclass_fields__},
                "countries_waiting": dict(waiting),
            }
        )

    monkeypatch.setattr(EufySecurity, "async_cloud_status", status)


# ── the whole way, on the fake cloud ─────────────────────────────────────────


@pytest.mark.parametrize("asks", ["code", "captcha"])
async def test_an_added_country_that_asks_a_question_is_signed_in_to_from_its_repair(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    built_clients: list[EufySecurity],
    asks: str,
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    old = device_rows(hass, entry)
    countries.answer["CH"] = asks

    await change_countries(hass, entry, "EE", "CH")

    assert _state(entry) is ConfigEntryState.LOADED
    issue = _notice(hass)
    assert issue.is_fixable
    assert issue.issue_id.startswith(f"country_sign_in_{entry.entry_id}_CH.")
    assert _lines(issue)[0].startswith("- Switzerland: eufy asks for ")
    assert "Home Assistant" not in _lines(issue)[0]  # it says nothing on trying again
    assert reauth_flows(hass) == []
    assert device_rows(hass, entry) == old
    assert (countries.logins, countries.codes) == (["CH"], [])
    assert SYNTHETIC.email not in str(issue)

    await hours_later(hass, built_clients)
    countries.forget_calls()
    form = await open_fix(hass, issue.issue_id)
    placeholders = form["description_placeholders"]
    assert placeholders["country"] == "Switzerland"
    assert placeholders["countries"] == "\n".join(_lines(issue))
    fixed = await confirm_fix(hass, issue.issue_id)
    assert fixed["reason"] == "sign_in_opened"
    flow_id = fixed["next_flow"][1]
    assert hass.config_entries.flow.async_get(flow_id)["step_id"] == "reauth_country"
    assert (countries.logins, countries.codes, countries.lists) == ([], [], [])

    clients = len(built_clients)
    result = await _submit(hass, flow_id, {})
    # The entry's own client is closed before the dialog's one signs in.
    assert _state(entry) is ConfigEntryState.NOT_LOADED
    assert len(built_clients) == clients + 1
    assert device_rows(hass, entry) == old
    assert _notices(hass)
    if asks == "code":
        result = await _submit(hass, flow_id, {"verify_code": CODE})
    else:
        result = await _submit(hass, flow_id, {"captcha_answer": CAPTCHA_ANSWER})

    assert result["reason"] == "country_signed_in"
    assert _state(entry) is ConfigEntryState.LOADED
    assert _notices(hass) == []
    assert device_rows(hass, entry) == {*old, CH_SENSOR}
    assert countries.logins == ["CH", "CH"]
    assert countries.codes == (["CH"] if asks == "code" else [])
    await _unload(hass, entry)


async def test_a_code_is_asked_for_only_while_its_answer_can_be_sent(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    """Two countries added at once, each asking for a code: that took two of the library's
    three sign-ins in 6 hours, and the sign-in with a code takes two more."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer.update({"CH": "code", "DE": "code"})
    await change_countries(hass, entry, "EE", "CH", "DE")
    assert countries.logins == ["CH", "DE"]
    flow_id = (await confirm_fix(hass, _notice(hass).issue_id))["next_flow"][1]
    countries.forget_calls()

    result = await _submit(hass, flow_id, {})

    assert (countries.logins, countries.codes) == ([], [])
    assert (result["step_id"], result["errors"]) == ("reauth_country", {"base": "sign_ins_spent"})
    assert _state(entry) is ConfigEntryState.LOADED

    await hours_later(hass, built_clients)
    assert (await _submit(hass, flow_id, {}))["step_id"] == "verify_code"
    result = await _submit(hass, flow_id, {"verify_code": CODE})
    assert result["reason"] == "country_signed_in"
    assert (countries.logins, countries.codes) == (["CH", "CH"], ["CH"])
    await _unload(hass, entry)


async def test_a_code_after_a_mistyped_one_says_that_the_sign_ins_are_spent(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "code"
    await change_countries(hass, entry, "EE", "CH")
    flow_id = (await confirm_fix(hass, _notice(hass).issue_id))["next_flow"][1]
    assert (await _submit(hass, flow_id, {}))["step_id"] == "verify_code"
    result = await _submit(hass, flow_id, {"verify_code": "000000"})
    assert (result["step_id"], result["errors"]) == (
        "verify_code",
        {"base": "invalid_verify_code"},
    )
    assert countries.logins == ["CH"] * 3

    result = await _submit(hass, flow_id, {"verify_code": CODE})

    assert result["errors"] == {"base": "sign_ins_spent"}
    assert countries.logins == ["CH"] * 3
    hass.config_entries.flow.async_abort(flow_id)
    await hass.async_block_till_done()
    assert _state(entry) is ConfigEntryState.LOADED
    await _unload(hass, entry)


@pytest.mark.parametrize(("others", "held"), [(2, False), (0, True)])
async def test_the_sign_ins_left_are_those_of_the_countrys_own_cluster(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    built_clients: list[EufySecurity],
    others: int,
    held: bool,
) -> None:
    """eufy's US cluster serves no country in use yet. Sign-ins on the EU one, such as the
    account's setup with a code, take none of its three; those on its own do."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    cloud = countries.cloud
    cloud.country_regions = {**(cloud.country_regions or {}), "US": "us"}
    countries.devices["US"] = []
    cache = built_clients[-1].cache
    for cluster in ["eu"] * others + ["us"] * held:
        cache.note_login(6 * 3600.0, cluster)
    await cache.async_save()
    countries.answer["US"] = "code"
    await change_countries(hass, entry, "US")
    flow_id = (await confirm_fix(hass, _notice(hass).issue_id))["next_flow"][1]
    countries.forget_calls()

    result = await _submit(hass, flow_id, {})

    assert result["step_id"] == ("reauth_country" if held else "verify_code")
    assert countries.codes == ([] if held else ["US"])
    if not held:
        result = await _submit(hass, flow_id, {"verify_code": CODE})
        assert result["reason"] == "country_signed_in"
    await _unload(hass, entry)


async def test_a_dialog_closed_at_the_code_brings_the_entry_and_its_repair_back(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    old = device_rows(hass, entry)
    countries.answer["CH"] = "code"
    await change_countries(hass, entry, "EE", "CH")
    issue_id = _notice(hass).issue_id
    flow_id = (await confirm_fix(hass, issue_id))["next_flow"][1]
    assert (await _submit(hass, flow_id, {}))["step_id"] == "verify_code"
    logins = list(countries.logins)

    hass.config_entries.flow.async_abort(flow_id)
    await hass.async_block_till_done()

    assert _state(entry) is ConfigEntryState.LOADED
    assert _notice(hass).issue_id == issue_id
    assert device_rows(hass, entry) == old
    assert countries.logins == logins
    await _unload(hass, entry)


async def test_a_refused_login_country_leaves_the_old_one_and_going_back_costs_nothing(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    old = device_rows(hass, entry)
    countries.answer["CH"] = "login"

    await change_countries(hass, entry, "CH")

    issue = _notice(hass)
    assert not issue.is_fixable
    assert issue.translation_key == ISSUE_COUNTRY_WAITING
    # Home Assistant hides it with the entry disabled, also when no unload runs.
    assert issue.config_entry_id == entry.entry_id
    assert _lines(issue) == [
        (
            "- Switzerland: eufy refused the sign-in with this country. "
            "Home Assistant tries again later."
        )
    ]
    assert entry.options["country"] == "CH"
    assert device_rows(hass, entry) == old
    assert _state(entry) is ConfigEntryState.LOADED
    assert all(c.last_update_success for c in entry.runtime_data.coordinators.values())
    assert countries.logins == ["CH"]
    countries.forget_calls()

    await change_countries(hass, entry, "EE")

    assert _notices(hass) == []
    assert device_rows(hass, entry) == old
    assert (countries.logins, countries.codes) == ([], [])
    await _unload(hass, entry)


async def test_a_refused_code_session_is_offered_another_sign_in(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """Nothing renews it by itself. The dialog says that eufy refused the session."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "code+session"
    await change_countries(hass, entry, "EE", "CH")
    flow_id = (await confirm_fix(hass, _notice(hass).issue_id))["next_flow"][1]
    await _submit(hass, flow_id, {})

    result = await _submit(hass, flow_id, {"verify_code": CODE})

    assert (result["step_id"], result["errors"]) == ("reauth_country", {"base": "session_rejected"})
    issue = _notice(hass)
    assert issue.is_fixable
    assert issue.issue_id.endswith("_CH.session")
    assert _lines(issue) == [
        (
            "- Switzerland: eufy accepted the sign-in, but does not list the devices. "
            "Home Assistant does not try again by itself."
        )
    ]
    assert _state(entry) is ConfigEntryState.LOADED
    await _unload(hass, entry)


async def test_a_later_list_that_serves_the_country_withdraws_the_repair(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "offline"
    await change_countries(hass, entry, "EE", "CH")
    issue = _notice(hass)
    assert not issue.is_fixable
    assert _lines(issue) == [
        "- Switzerland: There is no answer from eufy yet. Home Assistant tries again later."
    ]

    countries.answer["CH"] = ""
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    await wait_until(lambda: _notices(hass) == [])

    await hass.async_block_till_done()
    assert CH_SENSOR in device_rows(hass, entry)
    await _unload(hass, entry)


async def test_a_login_country_kept_as_an_extra_without_a_session_asks_for_a_sign_in(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """The one case in which a new country's question ends the setup."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    entry.runtime_data.eufy.cache.cloud_sessions()["eu"].clear()
    countries.answer["CH"] = "code"

    await change_countries(hass, entry, "CH", "EE")

    assert _state(entry) is ConfigEntryState.SETUP_ERROR
    (flow,) = reauth_flows(hass)
    assert flow["step_id"] == "reauth_country"
    countries.forget_calls()
    result = await _submit(hass, flow["flow_id"], {})
    assert result["step_id"] == "verify_code"
    result = await _submit(hass, flow["flow_id"], {"verify_code": CODE})
    assert result["reason"] == "country_signed_in"
    assert _state(entry) is ConfigEntryState.LOADED
    assert countries.logins == ["CH", "CH"]
    assert _notices(hass) == []
    await _unload(hass, entry)


# ── the text and the case ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("status", "fixable", "text"),
    [
        (_status(CountryRefusal.VERIFY_CODE, None), True, "eufy asks for a code"),
        (_status(CountryRefusal.LOGIN, None), False, "does not try again by itself."),
        (
            _status(CountryRefusal.PASSWORD, None),
            True,
            "eufy refused the password for this country. Home Assistant does not try again",
        ),
        (_status(CountryRefusal.LOGIN, 60.0), False, "tries again later."),
        (_status(CountryRefusal.SESSION, None), True, "does not try again by itself."),
        (_status(CountryRefusal.SESSION, 60.0), False, "tries again later."),
        (_status(None, 0.0), False, "no answer from eufy yet."),
        (
            CountryStatus(scope=None, refusal=CountryRefusal.NO_CLUSTER, next_login_in=None),
            False,
            "does not offer this country",
        ),
    ],
)
async def test_each_reason_says_what_is_known_and_offers_a_sign_in_where_one_helps(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
    status: CountryStatus,
    fixable: bool,
    text: str,
) -> None:
    _answers(monkeypatch, {"CH": status})
    entry = await set_up_countries(hass, hass_storage, countries, "EE")

    issue = _notice(hass)

    assert issue.is_fixable is fixable
    (line,) = _lines(issue)
    assert text in line
    assert (issue.data or {})["scope"] == status.scope
    await _unload(hass, entry)


async def test_a_reason_without_a_text_leaves_the_setup_alone(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unknown: Any = "blocked"
    _answers(monkeypatch, {"CH": _status(unknown, None)})
    entry = await set_up_countries(hass, hass_storage, countries, "EE")

    assert _state(entry) is ConfigEntryState.LOADED
    assert _lines(_notice(hass)) == ["- Switzerland: Home Assistant does not try again by itself."]
    await _unload(hass, entry)


async def test_a_question_comes_first_and_the_others_are_named(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answers(
        monkeypatch,
        {
            "AT": _status(CountryRefusal.LOGIN, None, "AT"),
            "FR": _status(CountryRefusal.SESSION, None, "FR"),
            "DE": _status(CountryRefusal.CAPTCHA, None, "DE"),
        },
    )
    entry = await set_up_countries(hass, hass_storage, countries, "EE")

    issue = _notice(hass)

    assert [line.partition(":")[0] for line in _lines(issue)] == [
        "- Germany",
        "- France",
        "- Austria",
    ]
    assert (issue.translation_placeholders or {})["country"] == "Germany"
    assert (issue.data or {})["scope"] == "eu:DE"
    await _unload(hass, entry)


async def test_an_ignore_holds_for_the_countries_and_reasons_it_was_given_for(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waiting = {"CH": _status(CountryRefusal.LOGIN, 60.0)}
    _answers(monkeypatch, waiting)
    entry = await set_up_countries(hass, hass_storage, countries, "EE")

    async def shown() -> ir.IssueEntry:
        await entry.runtime_data.eufy.async_refresh_cloud_state()
        await hass.async_block_till_done()
        return _notice(hass)

    ignored = (await shown()).issue_id
    ir.async_ignore_issue(hass, DOMAIN, ignored, True)
    # The wait is over and eufy was not asked again: the reason shown stands.
    waiting["CH"] = _status(None, 0.0)
    issue = await shown()
    assert (issue.issue_id, issue.dismissed_version is not None) == (ignored, True)
    assert "eufy refused the sign-in" in _lines(issue)[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert _notice(hass).dismissed_version is not None

    waiting["CH"] = _status(CountryRefusal.VERIFY_CODE, None)
    assert (await shown()).dismissed_version is None
    ir.async_ignore_issue(hass, DOMAIN, _notice(hass).issue_id, True)
    waiting["DE"] = _status(CountryRefusal.LOGIN, 60.0, "DE")
    assert (await shown()).dismissed_version is None
    await _unload(hass, entry)


# ── its life ─────────────────────────────────────────────────────────────────


async def test_a_status_that_cannot_be_read_changes_nothing(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "EE", "CH")
    issue_id = _notice(hass).issue_id

    async def fails() -> Any:
        raise StorageError("disk")

    await _follower(hass, entry, fails).async_sync()

    assert _notice(hass).issue_id == issue_id
    await _unload(hass, entry)


@pytest.mark.parametrize("ends", ["reload", "disable"])
async def test_a_read_an_unload_overtakes_writes_nothing(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    ends: str,
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    status = await entry.runtime_data.eufy.async_cloud_status()
    object.__setattr__(status, "countries_waiting", {"CH": _status(CountryRefusal.LOGIN, None)})
    gate = asyncio.Event()

    async def slow() -> Any:
        await gate.wait()
        return status

    follower = _follower(hass, entry, slow)
    read = hass.async_create_task(follower.async_sync())
    await asyncio.sleep(0)
    if ends == "reload":
        follower.async_close()
    else:
        await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    gate.set()
    await read

    assert _notices(hass) == []
    await _unload(hass, entry)


async def test_the_entrys_unload_closes_its_follower(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[waiting_countries.WaitingCountries] = []
    real = waiting_countries.WaitingCountries.__init__

    def init(self: waiting_countries.WaitingCountries, *args: Any) -> None:
        built.append(self)
        real(self, *args)

    monkeypatch.setattr(waiting_countries.WaitingCountries, "__init__", init)
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    assert [follower._closed for follower in built] == [False]
    await _unload(hass, entry)
    assert [follower._closed for follower in built] == [True]


@pytest.mark.parametrize("ends", ["disable", "remove"])
async def test_the_repair_outlives_an_unload_and_goes_with_the_entry(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud, ends: str
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "EE", "CH")
    ir.async_ignore_issue(hass, DOMAIN, _notice(hass).issue_id, True)
    if ends == "remove":
        await _unload(hass, entry)
        assert _notices(hass)
        await hass.config_entries.async_remove(entry.entry_id)
    else:
        await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()

    assert _notices(hass) == []


async def test_an_ignore_kept_over_a_restart_goes_with_the_removed_entry(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """Home Assistant restores it without its link to the entry."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "EE", "CH")
    issue_id = _notice(hass).issue_id
    ir.async_ignore_issue(hass, DOMAIN, issue_id, True)
    await _unload(hass, entry)
    registry = ir.async_get(hass)
    registry.issues[DOMAIN, issue_id] = replace(
        registry.issues[DOMAIN, issue_id], active=False, config_entry_id=None
    )

    await hass.config_entries.async_remove(entry.entry_id)

    assert (DOMAIN, issue_id) not in registry.issues


async def test_continue_after_the_country_is_served_opens_no_dialog(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "code"
    await change_countries(hass, entry, "EE", "CH")
    form = await open_fix(hass, _notice(hass).issue_id)
    await change_countries(hass, entry, "EE")

    result = await (await repairs_manager(hass)).async_configure(form["flow_id"], {})

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "repair_gone")
    assert reauth_flows(hass) == []
    await _unload(hass, entry)


# ── what a waiting country leaves alone ──────────────────────────────────────


async def test_a_waiting_country_does_not_hold_the_session_refused_repair(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """No list is complete while a country waits; the refused country's own answer counts."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "DE")
    countries.answer["CH"] = "offline"
    await change_countries(hass, entry, "EE", "DE", "CH")
    eufy = entry.runtime_data.eufy
    scopes = eufy.device_list_scopes
    assert scopes is not None
    assert not scopes.complete
    issue_id = errors.session_refused_issue_id(entry.entry_id)
    errors.route_cloud_error(hass, entry, SessionRejectedError("no", code=401, scope="eu:DE"))
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    await eufy.async_refresh_cloud_state()

    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert DE_SENSOR in device_rows(hass, entry)
    await _unload(hass, entry)


async def test_a_list_that_lacks_the_refused_country_keeps_its_repair(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "DE")
    eufy = entry.runtime_data.eufy
    issue_id = errors.session_refused_issue_id(entry.entry_id)
    errors.route_cloud_error(hass, entry, SessionRejectedError("no", code=401, scope="eu:DE"))
    countries.answer["DE"] = "session"

    await eufy.async_refresh_cloud_state(login=False)

    scopes = eufy.device_list_scopes
    assert scopes is not None
    assert (scopes.answered, scopes.failed) == (("eu",), ("eu:DE",))
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
    await _unload(hass, entry)


# ── names and texts ──────────────────────────────────────────────────────────


def test_every_country_the_options_offer_has_a_name() -> None:
    assert set(COUNTRY_NAMES) == set(COUNTRIES)
    assert (country_name("CH"), country_name("XX")) == ("Switzerland", "XX")


def test_every_reason_has_its_text() -> None:
    strings = json.loads((_COMPONENT / "strings.json").read_text())
    texts = strings["selector"]["country_waiting"]["options"]
    others = {"no_answer", "tries_again", "no_retry", "going_back"}
    others |= {"before_works", "before_in_use", "before_ended"}
    assert {*CountryRefusal, *others} == set(texts)


async def test_the_options_save_keeps_asking_every_country_once(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "EE", "CH")
    assert not runtime.take_rescan_at_setup(hass, entry.entry_id)
    assert countries.logins == ["CH"]  # once, though the list was fetched with a rescan
    await _unload(hass, entry)
