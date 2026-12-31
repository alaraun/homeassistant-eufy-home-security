"""A sign-in country the options no longer name, in use while a new one waits: what the repairs
and the dialogs say once its session or the saved password is gone."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from conftest import advance_to_poll
from country_cloud import (
    CAPTCHA_ANSWER,
    CODE,
    DE_SENSOR,
    CountryCloud,
    cached,
    change_countries,
    confirm_fix,
    device_rows,
    hours_later,
    install,
    open_fix,
    reauth_flows,
    set_up_countries,
)
from eufy_home_security import (
    AuthenticationError,
    CloudInvite,
    EufySecurity,
    NoCachedSessionError,
    SessionRejectedError,
    SessionState,
    StorageError,
)
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.eufy_home_security import errors, runtime, waiting_countries
from custom_components.eufy_home_security.const import (
    DOMAIN,
    ISSUE_COUNTRY_SIGN_IN,
    ISSUE_COUNTRY_WAITING,
    ISSUE_PENDING_INVITES,
)

pytestmark = pytest.mark.parametrize("client_options", [{"cloud_state_refresh": 9999}])

_WORKS = "The countries you used before stay in use, and their devices work as before."
_IN_USE = "The countries you used before stay in use."


@pytest.fixture
def countries(
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
) -> CountryCloud:
    return install(monkeypatch, fake_cloud, fake_station)


def _notice(hass: HomeAssistant) -> ir.IssueEntry:
    (issue,) = [
        issue
        for issue in ir.async_get(hass).issues.values()
        if issue.translation_key in (ISSUE_COUNTRY_SIGN_IN, ISSUE_COUNTRY_WAITING) and issue.active
    ]
    return issue


def _said(hass: HomeAssistant, placeholder: str = "before") -> str:
    """What the repair says of the countries before the change."""
    return (_notice(hass).translation_placeholders or {})[placeholder]


def _state(entry: ConfigEntry[Any]) -> ConfigEntryState:
    return entry.state


async def _submit(hass: HomeAssistant, flow_id: str, typed: dict[str, Any]) -> Any:
    result = await hass.config_entries.flow.async_configure(flow_id, typed)
    await hass.async_block_till_done()
    return result


async def _end_session(entry: ConfigEntry[Any], scope: str) -> None:
    """The stored session of ``scope`` is gone at the entry's next setup."""
    cache = entry.runtime_data.eufy.cache
    cache.cloud_sessions()[scope].clear()
    await cache.async_save()


def _expire_session(entry: ConfigEntry[Any], scope: str) -> None:
    """The session of ``scope`` that the running client holds is past its expiry."""
    entry.runtime_data.eufy.cache.cloud_sessions()[scope]["expires_at"] = time.time() - 1


async def _unload(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


# ── the repair ───────────────────────────────────────────────────────────────


async def test_a_replaced_country_without_a_session_leaves_the_question_to_the_repair(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    old = device_rows(hass, entry)
    await _end_session(entry, "eu")
    countries.answer["CH"] = "code"

    await change_countries(hass, entry, "CH")

    assert _state(entry) is ConfigEntryState.LOADED
    assert reauth_flows(hass) == []
    assert device_rows(hass, entry) == old
    assert countries.logins == ["CH"]
    issue = _notice(hass)
    assert issue.is_fixable
    assert "no valid sign-in is left for Estonia, " in _said(hass)
    assert _said(hass, "going_back") == ""
    form = await open_fix(hass, issue.issue_id)
    assert form["description_placeholders"]["before"] == _said(hass)
    assert form["description_placeholders"]["going_back"] == ""

    flow_id = (await confirm_fix(hass, issue.issue_id))["next_flow"][1]
    assert (await _submit(hass, flow_id, {}))["step_id"] == "verify_code"
    result = await _submit(hass, flow_id, {"verify_code": CODE})
    assert result["reason"] == "country_signed_in"
    assert not (await entry.runtime_data.eufy.async_cloud_status()).countries_waiting
    assert all(
        issue.translation_key != ISSUE_COUNTRY_SIGN_IN
        for issue in ir.async_get(hass).issues.values()
    )
    await _unload(hass, entry)


async def test_a_session_that_ends_later_changes_the_text_and_keeps_an_ignore(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """The library then answers from its saved list and tells of no fetched one. The repair
    follows at its own check, for which nothing is sent."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "CH")
    issue_id = _notice(hass).issue_id
    assert not _notice(hass).is_fixable
    assert _said(hass) == _WORKS
    assert _said(hass, "going_back") == (
        "Going back to the countries you used before normally needs no new sign-in."
    )
    ir.async_ignore_issue(hass, DOMAIN, issue_id, True)
    countries.answer["EE"] = "session"
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    await hass.async_block_till_done()
    assert _said(hass) == _WORKS
    countries.forget_calls()

    await advance_to_poll(hass, waiting_countries.CHECK_INTERVAL.total_seconds() + 1)

    assert "no valid sign-in is left for Estonia, " in _said(hass)
    issue = _notice(hass)
    assert (issue.issue_id, issue.dismissed_version is not None) == (issue_id, True)
    assert (countries.logins, countries.codes, countries.lists) == ([], [], [])
    await _unload(hass, entry)


async def test_a_session_past_its_expiry_has_ended_at_the_next_check(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """The library asks for no list on it, so none is fetched, and still calls it usable."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "CH")
    eufy = entry.runtime_data.eufy
    _expire_session(entry, "eu")
    countries.forget_calls()
    await eufy.async_refresh_cloud_state()
    await hass.async_block_till_done()
    assert (countries.logins, countries.lists) == ([], [])
    region = (await eufy.async_cloud_status()).regions["eu"]
    assert (region.session_state, region.in_use) == (SessionState.USABLE, False)
    assert _said(hass) == _WORKS

    await advance_to_poll(hass, waiting_countries.CHECK_INTERVAL.total_seconds() + 1)

    assert "no valid sign-in is left for Estonia, " in _said(hass)
    assert _said(hass, "going_back") == ""
    assert (countries.logins, countries.codes, countries.lists) == ([], [], [])
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("expired", "asked"), [("eu:DE", ["EE"]), ("eu", ["EE", "DE"])], ids=["removed", "kept"]
)
async def test_past_its_expiry_only_the_session_of_a_removed_country_has_ended(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    expired: str,
    asked: list[str],
) -> None:
    """While the login country is unchanged, a country the options name gets its lists on that
    session until eufy refuses it."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "DE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "EE", "CH")
    assert _said(hass) == _WORKS
    _expire_session(entry, expired)
    countries.forget_calls()

    await entry.runtime_data.eufy.async_refresh_cloud_state()
    await hass.async_block_till_done()

    assert (countries.logins, countries.lists) == ([], asked)
    if expired == "eu":
        assert _said(hass) == _WORKS
    else:
        assert "no valid sign-in is left for Germany, " in _said(hass)
    assert DE_SENSOR in device_rows(hass, entry)
    await _unload(hass, entry)


async def test_a_kept_country_no_list_asks_is_not_said_to_work_as_before(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """With the login country changed, the library asks a kept country past its expiry for no
    list until the next setup signs in to it."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "DE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "CH", "DE")
    assert _said(hass) == _WORKS
    _expire_session(entry, "eu:DE")
    countries.forget_calls()

    await entry.runtime_data.eufy.async_refresh_cloud_state()
    await hass.async_block_till_done()

    assert (countries.logins, countries.lists) == ([], ["EE"])
    assert _said(hass) == _IN_USE
    await _unload(hass, entry)


async def test_the_check_reads_nothing_without_a_repair(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    reads: list[bool] = []

    async def sync(self: waiting_countries.WaitingCountries) -> None:
        reads.append(True)

    monkeypatch.setattr(waiting_countries.WaitingCountries, "async_sync", sync)
    await advance_to_poll(hass, waiting_countries.CHECK_INTERVAL.total_seconds() + 1)
    assert reads == []
    assert timedelta(0) < waiting_countries.CHECK_INTERVAL <= timedelta(hours=1)
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("asked", "ended", "named"),
    [
        (("EE", "CH"), "eu:DE", "Germany"),
        (("EE", "DE", "CH"), "eu:DE", None),
        (("CH", "DE"), "eu", "Estonia"),
        (("CH", "EE", "DE"), "eu", None),
        (("CH",), "eu:DE", "Germany"),
    ],
    ids=["extra", "extra_kept", "login", "login_kept_as_extra", "one_of_two"],
)
async def test_only_a_country_the_options_no_longer_name_is_said_to_have_ended(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    asked: tuple[str, ...],
    ended: str,
    named: str | None,
) -> None:
    """The library signs in again to the others, whose devices get no cloud data until then."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "DE")
    await _end_session(entry, ended)
    # A kept country's own sign-in is not answered, so its session stays gone.
    countries.answer.update({"CH": "login", "DE" if ended == "eu:DE" else "EE": "offline"})

    await change_countries(hass, entry, *asked)

    status = await entry.runtime_data.eufy.async_cloud_status()
    assert status.regions[ended].session_state is not SessionState.USABLE
    if named is None:
        assert _said(hass) == _IN_USE
    else:
        assert f"no valid sign-in is left for {named}, " in _said(hass)
    assert DE_SENSOR in device_rows(hass, entry)
    await _unload(hass, entry)


async def test_a_removed_country_no_listed_device_is_under_loses_nothing(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    # Without any sign-in country set, and none waiting, the country in use is no removed one.
    eufy = entry.runtime_data.eufy
    assert runtime.removed_countries(eufy, "", await eufy.async_cloud_status()) == {}
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "CH")
    eufy = entry.runtime_data.eufy
    status = await eufy.async_cloud_status()
    assert runtime.ended_countries(eufy, "CH", status) == []
    countries.answer["EE"] = "session"
    await eufy.async_refresh_cloud_state()
    status = await eufy.async_cloud_status()
    assert status.regions["eu"].session_state is SessionState.ENDED
    assert runtime.ended_countries(eufy, "CH", status) == ["EE"]
    assert not runtime.listed_countries_signed_in(eufy, status)
    monkeypatch.setattr(
        eufy,
        "listed_devices",
        {sn: replace(device, region="eu:DE") for sn, device in eufy.listed_devices.items()},
    )
    assert runtime.ended_countries(eufy, "CH", status) == []
    assert runtime.listed_countries_signed_in(eufy, status)
    await _unload(hass, entry)


# ── the re-authentication without a saved password ───────────────────────────


@pytest.mark.parametrize("answer", ["password", "login", "body"])
async def test_a_password_the_new_country_refuses_is_offered_to_the_one_before(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud, answer: str
) -> None:
    """The library tries the new country first; the same password entered once more goes to
    the country in use."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    entry.runtime_data.eufy.cache.drop_password()
    await _end_session(entry, "eu")
    countries.answer["CH"] = answer
    await change_countries(hass, entry, "CH")
    assert _state(entry) is ConfigEntryState.SETUP_ERROR
    (flow,) = reauth_flows(hass)
    assert (flow["step_id"], countries.logins) == ("reauth_confirm", [])
    typed = {CONF_PASSWORD: SYNTHETIC.password}

    result = await _submit(hass, flow["flow_id"], typed)

    assert result["errors"] == {"base": "new_country_refused"}
    assert countries.logins == ["CH"]
    countries.forget_calls()
    result = await _submit(hass, flow["flow_id"], typed)
    assert result["reason"] == "reauth_successful"
    # The country that refused it does not get the same password again.
    assert countries.logins == ["EE"]
    countries.forget_calls()
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert countries.logins == []
    assert _state(entry) is ConfigEntryState.LOADED
    assert (await cached(hass)).password == SYNTHETIC.password
    await _unload(hass, entry)


@pytest.mark.parametrize("asked", [("CH",), ("CH", "EE")], ids=["replaced", "kept"])
async def test_a_password_both_countries_refuse_is_called_rejected(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    asked: tuple[str, ...],
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    entry.runtime_data.eufy.cache.drop_password()
    await _end_session(entry, "eu")
    countries.answer.update({"CH": "password", "EE": "password"})
    await change_countries(hass, entry, *asked)
    (flow,) = reauth_flows(hass)
    typed = {CONF_PASSWORD: "typo"}

    first = await _submit(hass, flow["flow_id"], typed)
    second = await _submit(hass, flow["flow_id"], typed)
    third = await _submit(hass, flow["flow_id"], typed)

    # A country kept as an extra one stays next; a replaced one passes the turn back.
    kept = "EE" in asked
    assert countries.logins == ["CH", "EE", "EE" if kept else "CH"]
    assert first["errors"] == {"base": "new_country_refused"}
    assert second["errors"] == {"base": "invalid_auth"}
    assert third["errors"] == {"base": "invalid_auth" if kept else "new_country_refused"}
    hass.config_entries.flow.async_abort(flow["flow_id"])
    await hass.async_block_till_done()


async def test_a_captcha_answer_the_new_country_refuses_offers_the_one_before(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    entry.runtime_data.eufy.cache.drop_password()
    await _end_session(entry, "eu")
    countries.answer["CH"] = "captcha"
    await change_countries(hass, entry, "CH")
    (flow,) = reauth_flows(hass)
    result = await _submit(hass, flow["flow_id"], {CONF_PASSWORD: SYNTHETIC.password})
    assert result["step_id"] == "captcha"
    countries.answer["CH"] = "password"

    result = await _submit(hass, flow["flow_id"], {"captcha_answer": CAPTCHA_ANSWER})

    assert (result["step_id"], result["errors"]) == (
        "reauth_confirm",
        {"base": "new_country_refused"},
    )
    hass.config_entries.flow.async_abort(flow["flow_id"])
    await hass.async_block_till_done()


async def test_a_captcha_answer_the_country_in_use_refuses_is_called_rejected(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """The new country's refusal, from the submit before, is still on record."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    entry.runtime_data.eufy.cache.drop_password()
    await _end_session(entry, "eu")
    countries.answer.update({"CH": "password", "EE": "captcha"})
    await change_countries(hass, entry, "CH", "EE")
    (flow,) = reauth_flows(hass)
    typed = {CONF_PASSWORD: "typo"}
    assert (await _submit(hass, flow["flow_id"], typed))["errors"] == {
        "base": "new_country_refused"
    }
    assert (await _submit(hass, flow["flow_id"], typed))["step_id"] == "captcha"
    countries.answer["EE"] = "password"

    result = await _submit(hass, flow["flow_id"], {"captcha_answer": CAPTCHA_ANSWER})

    assert result["errors"] == {"base": "invalid_auth"}
    assert countries.logins == ["CH", "EE", "EE"]
    hass.config_entries.flow.async_abort(flow["flow_id"])
    await hass.async_block_till_done()


async def test_the_country_in_use_can_ask_for_its_code_at_the_second_submit(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    entry.runtime_data.eufy.cache.drop_password()
    await _end_session(entry, "eu")
    countries.answer.update({"CH": "password", "EE": "code"})
    await change_countries(hass, entry, "CH")
    (flow,) = reauth_flows(hass)
    typed = {CONF_PASSWORD: SYNTHETIC.password}
    await _submit(hass, flow["flow_id"], typed)
    assert (await _submit(hass, flow["flow_id"], typed))["step_id"] == "verify_code"

    result = await _submit(hass, flow["flow_id"], {"verify_code": CODE})

    assert result["reason"] == "reauth_successful"
    assert (countries.logins, countries.codes) == (["CH", "EE", "EE"], ["EE"])
    assert _state(entry) is ConfigEntryState.LOADED
    assert "Switzerland" in (_notice(hass).translation_placeholders or {})["countries"]
    await _unload(hass, entry)


async def test_the_dialog_of_a_changed_login_country_names_that_country_as_refused(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    """It signs in to the new country at every submit, never to the one before."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "code"
    await change_countries(hass, entry, "CH")
    await hours_later(hass, built_clients)
    flow_id = (await confirm_fix(hass, _notice(hass).issue_id))["next_flow"][1]
    countries.answer["CH"] = "body"

    result = await _submit(hass, flow_id, {})

    assert (result["step_id"], result["errors"]) == ("reauth_country", {"base": "country_refused"})
    await _unload(hass, entry)


async def test_an_account_store_that_cannot_be_read_is_a_form_error(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    errors.route_cloud_error(hass, entry, AuthenticationError("rejected"))
    await hass.async_block_till_done()
    (flow,) = reauth_flows(hass)

    async def fails(self: EufySecurity) -> None:
        raise StorageError("disk")

    with monkeypatch.context() as patch:
        patch.setattr(EufySecurity, "async_cloud_status", fails)
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_PASSWORD: SYNTHETIC.password}
        )

    assert result["errors"] == {"base": "cannot_connect"}
    await hass.async_block_till_done()
    await _unload(hass, entry)


# ── the other repairs ────────────────────────────────────────────────────────


async def test_the_session_refused_repair_names_the_country_in_use(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """The scope ``eu`` stays the replaced country's while the new one waits, and a sign-in
    there is one to that country."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "CH")
    errors.route_cloud_error(hass, entry, SessionRejectedError("no", code=401, scope="eu"))

    form = await open_fix(hass, errors.session_refused_issue_id(entry.entry_id))

    assert form["description_placeholders"]["country"] == "Estonia"
    await _unload(hass, entry)


async def test_a_removed_country_without_a_session_asks_for_no_sign_in(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """A call for one of its devices fails without a session. That is no reason to sign in, nor
    is a list that names the country as left out or that was not sent; its devices stay."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    old = device_rows(hass, entry)
    countries.answer.update({"CH": "login", "EE": "session"})
    await change_countries(hass, entry, "CH")
    eufy = entry.runtime_data.eufy
    with pytest.raises(NoCachedSessionError) as raised:
        await eufy.cloud.async_list_invites("eu")
    errors.route_cloud_error(hass, entry, raised.value)
    await eufy.async_refresh_cloud_state()
    await hass.async_block_till_done()

    assert eufy.device_list_source == "unsent"
    assert reauth_flows(hass) == []
    refused = errors.session_refused_issue_id(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, refused) is None
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert _state(entry) is ConfigEntryState.LOADED
    assert device_rows(hass, entry) == old
    assert countries.logins == ["CH"]
    await _unload(hass, entry)


async def test_an_invitation_of_a_removed_country_reloads_nothing(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    """No reload signs in to that country again, so the fix does not promise it."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "DE")
    await _end_session(entry, "eu:DE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "EE", "CH")
    invite = CloudInvite(
        kind="house",
        region="eu:DE",
        invite_id=1,
        house_id="synthetic-house",
        house_name="Synthetic Home",
        inviter="synthetic-owner",
    )
    runtime.remember_invites(hass, entry.entry_id, [invite])
    errors.sync_pending_invites_issue(hass, entry, [invite])
    (issue_id,) = [
        issue.issue_id
        for issue in ir.async_get(hass).issues.values()
        if issue.translation_key == ISSUE_PENDING_INVITES
    ]
    read = await entry.runtime_data.eufy.async_read_pending_invites()
    assert (read.invites, read.not_asked) == ((), ("eu:DE",))
    clients = len(built_clients)

    result = await open_fix(hass, issue_id)
    await hass.async_block_till_done()

    assert result["reason"] == "invites_partly_read"
    assert len(built_clients) == clients
    await _unload(hass, entry)


async def test_an_invitation_of_a_kept_country_without_a_session_reloads_beside_a_removed_one(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """The reload signs in to the kept country; the removed one beside it changes nothing."""
    countries.cloud.country_regions["US"] = "us"
    entry = await set_up_countries(hass, hass_storage, countries, "EE", "CH", "DE")
    await _end_session(entry, "eu:CH")
    await _end_session(entry, "eu:DE")
    countries.answer.update({"CH": "offline", "US": "login"})
    await change_countries(hass, entry, "EE", "CH", "US")
    invite = CloudInvite(
        kind="house",
        region="eu:CH",
        invite_id=1,
        house_id="synthetic-house",
        house_name="Synthetic Home",
        inviter="synthetic-owner",
    )
    runtime.remember_invites(hass, entry.entry_id, [invite])
    errors.sync_pending_invites_issue(hass, entry, [invite])
    (issue_id,) = [
        issue.issue_id
        for issue in ir.async_get(hass).issues.values()
        if issue.translation_key == ISSUE_PENDING_INVITES
    ]
    read = await entry.runtime_data.eufy.async_read_pending_invites()
    assert set(read.not_asked) == {"eu:CH", "eu:DE"}

    result = await open_fix(hass, issue_id)
    await hass.async_block_till_done()

    assert result["reason"] == "invites_partly_read_reload"
    await _unload(hass, entry)
