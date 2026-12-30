"""The session-refused repair signs in to the one country eufy refused."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import advance_to_poll, wait_until
from country_cloud import (
    CAPTCHA_ANSWER,
    CH_SENSOR,
    CODE,
    CountryCloud,
    cached,
    confirm_fix,
    country_options,
    device_rows,
    hours_later,
    install,
    open_fix,
    reauth_flows,
    repairs_manager,
    set_up_countries,
)
from eufy_home_security import (
    AuthenticationError,
    EufySecurity,
    KeyExchangeRefusedError,
    LoginChallengeError,
    LoginRefusedError,
    SessionRejectedError,
)
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir

from custom_components.eufy_home_security import errors
from custom_components.eufy_home_security.const import DOMAIN

pytestmark = pytest.mark.parametrize("client_options", [{"cloud_state_refresh": 9999}])


@pytest.fixture
def countries(
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
) -> CountryCloud:
    return install(monkeypatch, fake_cloud, fake_station)


def _refused(scope: str | None = "eu:CH", **kwargs: Any) -> SessionRejectedError:
    return SessionRejectedError("refused", code=401, scope=scope, **kwargs)


def _issue_id(entry: ConfigEntry[Any]) -> str:
    return errors.session_refused_issue_id(entry.entry_id)


def _repair(hass: HomeAssistant, entry: ConfigEntry[Any]) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, _issue_id(entry))


def _state(entry: ConfigEntry[Any]) -> ConfigEntryState:
    return entry.state


async def _open_dialog(hass: HomeAssistant, entry: ConfigEntry[Any]) -> str:
    result = await confirm_fix(hass, _issue_id(entry))
    assert result["reason"] == "sign_in_opened"
    return str(result["next_flow"][1])


async def _submit(hass: HomeAssistant, flow_id: str, typed: dict[str, Any]) -> Any:
    result = await hass.config_entries.flow.async_configure(flow_id, typed)
    await hass.async_block_till_done()
    return result


async def _tokens(hass: HomeAssistant) -> dict[str, tuple[Any, Any]]:
    """Each scope's stored session and when it was made."""
    sessions = (await cached(hass)).cloud_sessions()
    return {scope: (s.get("auth_token"), s.get("expires_at")) for scope, s in sessions.items()}


async def _unload(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("password", [None, SYNTHETIC.password], ids=["saved", "typed"])
async def test_the_dialog_signs_in_to_the_refused_country_only(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    built_clients: list[EufySecurity],
    password: str | None,
) -> None:
    """Two countries, both with a code session; eufy refuses the extra one's. One e-mailed
    code and two sign-ins, all for that country; the other's stored session stays as it is."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    countries.answer["CH"] = "code"
    eufy = entry.runtime_data.eufy
    with pytest.raises(LoginChallengeError):
        await eufy.async_login(force=True, scope="eu:CH")
    await eufy.async_login(verify_code=CODE, scope="eu:CH")
    countries.answer["CH"] = "code+session"
    await advance_to_poll(hass, 61)
    await wait_until(lambda: _repair(hass, entry) is not None)
    issue = _repair(hass, entry)
    assert issue is not None
    assert issue.data == {"entry_id": entry.entry_id, "scope": "eu:CH"}
    await hours_later(hass, built_clients)
    countries.forget_calls()

    form = await open_fix(hass, _issue_id(entry))
    assert form["description_placeholders"]["country"] == "Switzerland"
    flow_id = await _open_dialog(hass, entry)
    (dialog,) = reauth_flows(hass)
    assert dialog["step_id"] == "reauth_country"
    shown = await hass.config_entries.flow.async_configure(flow_id)
    placeholders = dict(shown["description_placeholders"] or {})
    assert placeholders["country"] == "Switzerland"
    assert SYNTHETIC.email not in str(placeholders)
    assert (countries.logins, countries.codes, countries.lists) == ([], [], [])
    before = await _tokens(hass)

    result = await _submit(hass, flow_id, {CONF_PASSWORD: password} if password else {})
    assert result["step_id"] == "verify_code"
    countries.answer["CH"] = "code"
    result = await _submit(hass, flow_id, {"verify_code": CODE})

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "country_signed_in")
    assert (countries.logins, countries.codes) == (["CH", "CH"], ["CH"])
    assert (await _tokens(hass))["eu"] == before["eu"]
    assert _repair(hass, entry) is None
    assert _state(entry) is ConfigEntryState.LOADED
    assert CH_SENSOR in device_rows(hass, entry)
    await _unload(hass, entry)


async def test_a_captcha_and_its_new_picture_stay_with_the_country(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    scopes: list[str | None] = []
    real = EufySecurity.async_new_captcha

    async def new_captcha(self: EufySecurity, **kwargs: Any) -> Any:
        scopes.append(kwargs.get("scope"))
        return await real(self, **kwargs)

    monkeypatch.setattr(EufySecurity, "async_new_captcha", new_captcha)
    countries.answer["CH"] = "captcha"
    errors.route_cloud_error(hass, entry, _refused())
    flow_id = await _open_dialog(hass, entry)

    result = await _submit(hass, flow_id, {})
    assert result["step_id"] == "captcha"
    result = await _submit(hass, flow_id, {"new_captcha": True})
    assert (result["step_id"], result["errors"], scopes) == ("captcha", {}, ["eu:CH"])
    result = await _submit(hass, flow_id, {"captcha_answer": CAPTCHA_ANSWER})

    assert result["reason"] == "country_signed_in"
    assert countries.logins == ["CH", "CH"]
    await _unload(hass, entry)


async def test_a_later_refusal_of_another_country_does_not_move_an_open_code_step(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """The newest refusal is the repair's; the dialog finishes the country it opened for, and
    its sign-in leaves the other country's repair."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    countries.answer["CH"] = "code"
    errors.route_cloud_error(hass, entry, _refused())
    flow_id = await _open_dialog(hass, entry)
    assert (await _submit(hass, flow_id, {}))["step_id"] == "verify_code"

    errors.route_cloud_error(hass, entry, _refused("eu"))
    # The dialog waits for its code, so a second fix leads to it.
    assert await _open_dialog(hass, entry) == flow_id
    ir_scopes: list[Any] = []
    real = errors.signed_in

    def signed_in(hass: HomeAssistant, entry: ConfigEntry[Any], scope: str | None) -> None:
        real(hass, entry, scope)
        issue = _repair(hass, entry)
        ir_scopes.append(None if issue is None else (issue.data or {})["scope"])

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(errors, "signed_in", signed_in)
        result = await _submit(hass, flow_id, {"verify_code": CODE})

    assert result["reason"] == "country_signed_in"
    assert ir_scopes == ["eu"]
    assert countries.logins == ["CH", "CH"]
    await _unload(hass, entry)


@pytest.mark.parametrize("opened", ["fix", "reconfigure", "home_assistant"])
async def test_a_fix_replaces_an_unsent_form_for_another_country(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud, opened: str
) -> None:
    """One Home Assistant asked for stays: the account needs it first."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    if opened == "fix":
        errors.route_cloud_error(hass, entry, _refused("eu"))
        first = await _open_dialog(hass, entry)
    elif opened == "reconfigure":
        first = (await entry.start_reconfigure_flow(hass))["flow_id"]
    else:
        errors.route_cloud_error(hass, entry, AuthenticationError("rejected"))
        await hass.async_block_till_done()
        first = reauth_flows(hass)[0]["flow_id"]
    errors.route_cloud_error(hass, entry, _refused("eu:CH"))

    second = await _open_dialog(hass, entry)

    assert (second == first) is (opened == "home_assistant")
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["flow_id"] == second
    assert flow["step_id"] == ("reauth_confirm" if second == first else "reauth_country")
    assert countries.logins == []
    await _unload(hass, entry)


@pytest.mark.parametrize("signed_in", ["eu", "eu:CH"])
@pytest.mark.parametrize("refused", ["eu", "eu:CH", None])
async def test_a_sign_in_withdraws_only_its_own_countrys_repair(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    signed_in: str,
    refused: str | None,
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    errors.route_cloud_error(hass, entry, _refused(refused))

    errors.signed_in(hass, entry, None if signed_in == "eu" else signed_in)

    assert (_repair(hass, entry) is None) is ((refused or "eu") == signed_in)
    await _unload(hass, entry)


async def test_reconfigure_from_the_menu_signs_in_to_the_login_country(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    menu = await entry.start_reconfigure_flow(hass)

    result = await _submit(hass, menu["flow_id"], {})

    assert result["reason"] == "reconfigure_successful"
    assert countries.logins == ["EE"]
    await _unload(hass, entry)


@pytest.mark.parametrize("at", ["form", "code", "picture"])
async def test_a_country_removed_meanwhile_ends_the_dialog_and_the_repair(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud, at: str
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    countries.answer["CH"] = "captcha" if at == "picture" else "code"
    errors.route_cloud_error(hass, entry, _refused())
    flow_id = await _open_dialog(hass, entry)
    if at == "form":
        hass.config_entries.async_update_entry(entry, options=country_options("EE"))
        result = await _submit(hass, flow_id, {})
        assert countries.logins == []
    else:
        await _submit(hass, flow_id, {})
        flow: Any = hass.config_entries.flow._progress[flow_id]
        flow._pending.scope = "eu:FR"  # none of the account's, as after a removal
        typed = {"verify_code": CODE} if at == "code" else {"new_captcha": True}
        result = await _submit(hass, flow_id, typed)
        assert countries.logins == ["CH"]

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "country_removed")
    assert _repair(hass, entry) is None
    assert _state(entry) is ConfigEntryState.LOADED
    await _unload(hass, entry)


@pytest.mark.parametrize("answer", ["body", "login"])
async def test_a_refused_country_says_so_and_brings_the_entry_back(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud, answer: str
) -> None:
    """Not that eufy could not be reached: it answered."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    countries.answer["CH"] = answer
    errors.route_cloud_error(hass, entry, _refused())
    flow_id = await _open_dialog(hass, entry)

    result = await _submit(hass, flow_id, {})

    expected = "country_refused" if answer == "body" else "login_refused"
    assert (result["step_id"], result["errors"]) == ("reauth_country", {"base": expected})
    assert countries.logins == ["CH"]
    assert _state(entry) is ConfigEntryState.LOADED
    await _unload(hass, entry)


async def test_a_take_over_takes_back_the_login_countrys_session(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    errors.route_cloud_error(hass, entry, _refused())
    flow_id = await _open_dialog(hass, entry)
    entry.runtime_data.eufy.cache.set_replaced()
    await entry.runtime_data.eufy.cache.async_save()

    result = await _submit(hass, flow_id, {})
    assert (result["step_id"], countries.logins) == ("reauth_take_over", [])
    result = await _submit(hass, flow_id, {})

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "reauth_successful")
    assert countries.logins == ["EE"]
    await _unload(hass, entry)


async def test_a_rejected_password_is_replaced_with_one_sign_in_left(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """No question of eufy is known to come, so nothing is held back for its answer."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    for _ in range(2):
        await entry.runtime_data.eufy.async_login(force=True)
    errors.route_cloud_error(hass, entry, AuthenticationError("rejected"))
    await hass.async_block_till_done()
    (flow,) = reauth_flows(hass)

    result = await _submit(hass, flow["flow_id"], {CONF_PASSWORD: SYNTHETIC.password})

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "reauth_successful")
    assert countries.logins == ["EE"] * 3
    await _unload(hass, entry)


async def test_continue_after_the_repair_has_gone_opens_no_dialog(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    errors.route_cloud_error(hass, entry, _refused())
    form = await open_fix(hass, _issue_id(entry))
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    assert _repair(hass, entry) is None

    result = await (await repairs_manager(hass)).async_configure(form["flow_id"], {})

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "repair_gone")
    assert hass.config_entries.flow.async_progress() == []
    await _unload(hass, entry)


async def test_continue_after_the_repair_changed_country_shows_the_new_one_first(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    errors.route_cloud_error(hass, entry, _refused("eu"))
    form = await open_fix(hass, _issue_id(entry))
    assert form["description_placeholders"]["country"] == "Estonia"
    errors.route_cloud_error(hass, entry, _refused("eu:CH"))

    result = await (await repairs_manager(hass)).async_configure(form["flow_id"], {})

    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "confirm")
    assert result["description_placeholders"]["country"] == "Switzerland"
    assert hass.config_entries.flow.async_progress() == []
    await _unload(hass, entry)


async def test_a_dialog_home_assistant_opened_outlives_the_repair(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """Also when the browser shows it while the repair is up, which runs its step again."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    errors.route_cloud_error(hass, entry, AuthenticationError("rejected"))
    await hass.async_block_till_done()
    (flow,) = reauth_flows(hass)
    errors.route_cloud_error(hass, entry, _refused("eu"))
    await hass.config_entries.flow.async_configure(flow["flow_id"])

    await entry.runtime_data.eufy.async_refresh_cloud_state()

    assert _repair(hass, entry) is None
    assert [f["flow_id"] for f in reauth_flows(hass)] == [flow["flow_id"]]
    await _unload(hass, entry)


@pytest.mark.parametrize(("scope", "gone"), [("eu:CH", True), ("eu", False)], ids=["same", "other"])
async def test_a_sign_in_the_library_makes_ends_only_its_countrys_repair(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    scope: str,
    gone: bool,
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    errors.route_cloud_error(hass, entry, _refused("eu:CH"))
    await _open_dialog(hass, entry)

    errors.route_cloud_error(hass, entry, _refused(scope, next_login_in=60.0))

    assert (_repair(hass, entry) is None) is gone
    assert (reauth_flows(hass) == []) is gone
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("error", "step"),
    [
        (LoginRefusedError("refused", code=401, scope="eu:CH"), "reauth_country"),
        (LoginChallengeError("verify_code", region="eu:CH"), "reauth_country"),
        (LoginRefusedError("refused", code=401, scope="eu"), "reauth_confirm"),
        (LoginChallengeError("verify_code", region="eu"), "reauth_confirm"),
        (AuthenticationError("rejected"), "reauth_confirm"),
    ],
    ids=["refused_extra", "asked_extra", "refused_login", "asked_login", "password"],
)
async def test_a_needed_sign_in_asks_for_the_country_it_is_about(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    error: AuthenticationError,
    step: str,
) -> None:
    """A fix's unsent form for another country gives way: Home Assistant opens no second one."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    other = "eu" if step == "reauth_country" else "eu:CH"
    errors.route_cloud_error(hass, entry, _refused(other))
    fix = await _open_dialog(hass, entry)

    errors.route_cloud_error(hass, entry, error)
    await hass.async_block_till_done()

    (flow,) = reauth_flows(hass)
    assert flow["flow_id"] != fix
    assert flow["step_id"] == step
    # The login country is named by no scope: the library then signs in to every lapsed one.
    dialog: Any = hass.config_entries.flow._progress[flow["flow_id"]]
    assert dialog._scope == ("eu:CH" if step == "reauth_country" else None)
    assert countries.logins == []
    await _unload(hass, entry)


async def test_a_setup_eufy_refuses_for_an_extra_country_asks_for_that_one(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    entry.runtime_data.eufy.cache.cloud_sessions()["eu:CH"].clear()
    await _unload(hass, entry)
    countries.answer["CH"] = "login"

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    (flow,) = reauth_flows(hass)
    assert flow["step_id"] == "reauth_country"
    countries.answer["CH"] = ""
    countries.forget_calls()
    result = await _submit(hass, flow["flow_id"], {})
    assert result["reason"] == "country_signed_in"
    assert countries.logins == ["CH"]
    assert _state(entry) is ConfigEntryState.LOADED
    await _unload(hass, entry)


async def test_the_repair_names_home_assistants_country_when_the_account_sets_none(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    hass.config_entries.async_update_entry(entry, options={})
    hass.config.country = "EE"
    errors.route_cloud_error(hass, entry, _refused("eu"))

    form = await open_fix(hass, _issue_id(entry))

    assert form["description_placeholders"]["country"] == "Estonia"
    await _unload(hass, entry)


async def test_a_failed_key_exchange_is_not_called_a_refused_country(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    errors.route_cloud_error(hass, entry, _refused())
    flow_id = await _open_dialog(hass, entry)

    async def refuses(self: EufySecurity, **_: Any) -> None:
        raise KeyExchangeRefusedError(4404, "again")

    with monkeypatch.context() as patch:
        patch.setattr(EufySecurity, "async_login", refuses)
        result = await hass.config_entries.flow.async_configure(flow_id, {})

    assert result["errors"] == {"base": "cannot_connect"}
    await hass.async_block_till_done()
    await _unload(hass, entry)


async def test_continue_in_a_repair_that_has_gone_leads_to_the_open_dialog(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH")
    errors.route_cloud_error(hass, entry, _refused())
    form = await open_fix(hass, _issue_id(entry))
    errors.route_cloud_error(hass, entry, AuthenticationError("rejected"))
    await hass.async_block_till_done()
    assert _repair(hass, entry) is None
    (flow,) = reauth_flows(hass)

    result = await (await repairs_manager(hass)).async_configure(form["flow_id"], {})

    assert result["reason"] == "sign_in_opened"
    assert result["next_flow"][1] == flow["flow_id"]
    await _unload(hass, entry)
