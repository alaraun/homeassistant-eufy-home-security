"""A waiting sign-in country whose password eufy refused: its repair, its dialog, its limit."""

from __future__ import annotations

from typing import Any

import pytest
from country_cloud import (
    CAPTCHA_ANSWER,
    CH_SENSOR,
    CODE,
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
from eufy_home_security import EufySecurity
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.eufy_home_security.const import ISSUE_COUNTRY_SIGN_IN

pytestmark = pytest.mark.parametrize("client_options", [{"cloud_state_refresh": 9999}])

_OTHER_PASSWORD = "synthetic-other-password"


@pytest.fixture
def countries(
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
) -> CountryCloud:
    return install(monkeypatch, fake_cloud, fake_station)


def _repair(hass: HomeAssistant) -> ir.IssueEntry:
    (issue,) = [
        issue
        for issue in ir.async_get(hass).issues.values()
        if issue.translation_key == ISSUE_COUNTRY_SIGN_IN and issue.active
    ]
    return issue


def _state(entry: ConfigEntry[Any]) -> ConfigEntryState:
    return entry.state


async def _dialog(hass: HomeAssistant) -> str:
    """The sign-in dialog the repair's fix opens."""
    fixed = await confirm_fix(hass, _repair(hass).issue_id)
    assert fixed["reason"] == "sign_in_opened"
    return str(fixed["next_flow"][1])


async def _submit(hass: HomeAssistant, flow_id: str, password: str | None = None) -> Any:
    typed = {} if password is None else {CONF_PASSWORD: password}
    result = await hass.config_entries.flow.async_configure(flow_id, typed)
    await hass.async_block_till_done()
    return result


async def _answer(hass: HomeAssistant, flow_id: str, **answer: str) -> Any:
    result = await hass.config_entries.flow.async_configure(flow_id, answer)
    await hass.async_block_till_done()
    return result


def _shown(result: Any) -> tuple[str, dict[str, str]]:
    return result["step_id"], result["errors"]


def _password_required(result: Any) -> bool:
    (marker,) = result["data_schema"].schema
    return type(marker).__name__ == "Required"


async def _unload(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_repair_leads_to_a_dialog_that_needs_a_password(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """The refused saved password is not sent to the country again. A right one puts the country
    in use with one sign-in, and is saved."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "password"
    await change_countries(hass, entry, "EE", "CH")
    assert _state(entry) is ConfigEntryState.LOADED
    assert reauth_flows(hass) == []
    assert countries.logins == ["CH"]
    issue = _repair(hass)
    assert issue.is_fixable
    assert issue.issue_id.endswith("_CH.password")
    form = await open_fix(hass, issue.issue_id)
    assert form["step_id"] == "confirm_password"
    assert form["description_placeholders"]["country"] == "Switzerland"

    flow_id = await _dialog(hass)
    shown = await hass.config_entries.flow.async_configure(flow_id)
    assert shown["step_id"] == "reauth_country_password"
    assert not shown["errors"]
    assert _password_required(shown)
    assert SYNTHETIC.email not in str(shown["description_placeholders"])
    result = await _submit(hass, flow_id, "")
    assert _shown(result) == ("reauth_country_password", {"base": "password_needed"})
    assert countries.logins == ["CH"]

    countries.answer["CH"] = ""
    result = await _submit(hass, flow_id, _OTHER_PASSWORD)

    assert result["reason"] == "country_signed_in"
    assert countries.logins == ["CH", "CH"]
    assert (await cached(hass)).password == _OTHER_PASSWORD
    assert CH_SENSOR in device_rows(hass, entry)
    await _unload(hass, entry)


async def test_a_mistyped_password_leaves_one_more_try(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """The country's first sign-in and the mistyped one are two of the library's three. The
    third goes out: no question is known to follow it."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "password"
    await change_countries(hass, entry, "EE", "CH")
    flow_id = await _dialog(hass)

    result = await _submit(hass, flow_id, "typo")

    assert _shown(result) == ("reauth_country_password", {"base": "country_password_refused"})
    assert _password_required(result)
    assert _state(entry) is ConfigEntryState.LOADED
    assert (await cached(hass)).password == SYNTHETIC.password
    assert _repair(hass).issue_id.endswith("_CH.password")
    countries.answer["CH"] = ""
    assert (await _submit(hass, flow_id, _OTHER_PASSWORD))["reason"] == "country_signed_in"
    assert countries.logins == ["CH"] * 3
    await _unload(hass, entry)


async def test_a_question_after_the_password_needs_room_for_its_answer(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    """Known only once eufy asked it. The saved password stays the refused one meanwhile,
    whatever the country's newest reason is."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "password"
    await change_countries(hass, entry, "EE", "CH")
    flow_id = await _dialog(hass)
    await _submit(hass, flow_id, "typo")
    countries.answer["CH"] = "code"
    assert (await _submit(hass, flow_id, _OTHER_PASSWORD))["step_id"] == "verify_code"

    result = await _answer(hass, flow_id, verify_code=CODE)

    assert _shown(result) == ("reauth_country_password", {"base": "sign_ins_spent"})
    assert (countries.logins, countries.codes) == (["CH"] * 3, ["CH"])
    result = await _submit(hass, flow_id, "")
    assert _shown(result) == ("reauth_country_password", {"base": "password_needed"})

    await hours_later(hass, built_clients)
    cache = built_clients[-1].cache
    for _ in range(2):
        cache.note_login(6 * 3600.0, "eu")
    await cache.async_save()
    countries.forget_calls()
    result = await _submit(hass, flow_id, _OTHER_PASSWORD)
    assert _shown(result) == ("reauth_country_password", {"base": "sign_ins_spent"})
    assert (countries.logins, countries.codes) == ([], [])
    await hours_later(hass, built_clients)
    assert (await _submit(hass, flow_id, _OTHER_PASSWORD))["step_id"] == "verify_code"
    assert (await _answer(hass, flow_id, verify_code=CODE))["reason"] == "country_signed_in"
    await _unload(hass, entry)


async def test_the_saved_password_refused_in_an_open_dialog_is_not_sent_again(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    """The dialog opened for a code, where an empty field means the saved password."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "code"
    await change_countries(hass, entry, "EE", "CH")
    await hours_later(hass, built_clients)
    assert (await open_fix(hass, _repair(hass).issue_id))["step_id"] == "confirm"
    flow_id = await _dialog(hass)
    shown = await hass.config_entries.flow.async_configure(flow_id)
    assert (shown["step_id"], _password_required(shown)) == ("reauth_country", False)
    countries.answer["CH"] = "password"
    countries.forget_calls()

    result = await _submit(hass, flow_id)

    assert _shown(result) == ("reauth_country_password", {"base": "country_password_refused"})
    assert countries.logins == ["CH"]
    assert _repair(hass).issue_id.endswith("_CH.password")
    result = await _submit(hass, flow_id, "")
    assert _shown(result) == ("reauth_country_password", {"base": "password_needed"})
    assert countries.logins == ["CH"]
    await _unload(hass, entry)


async def test_the_saved_password_refused_with_a_captcha_answer_is_not_sent_again(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "captcha"
    await change_countries(hass, entry, "EE", "CH")
    await hours_later(hass, built_clients)
    flow_id = await _dialog(hass)
    assert (await _submit(hass, flow_id))["step_id"] == "captcha"
    countries.answer["CH"] = "password"

    result = await _answer(hass, flow_id, captcha_answer=CAPTCHA_ANSWER)

    assert _shown(result) == ("reauth_country_password", {"base": "country_password_refused"})
    await _unload(hass, entry)


async def test_a_typed_password_refused_after_a_question_leaves_the_saved_one_offered(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    """eufy did not refuse the saved one for this country."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "code"
    await change_countries(hass, entry, "EE", "CH")
    await hours_later(hass, built_clients)
    flow_id = await _dialog(hass)
    countries.answer["CH"] = "password"

    result = await _submit(hass, flow_id, _OTHER_PASSWORD)

    assert _shown(result) == ("reauth_country", {"base": "country_password_refused"})
    assert not _password_required(result)
    await _unload(hass, entry)


async def test_a_dialog_no_repair_opened_does_not_send_the_refused_password(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    """What the library recorded counts, not what the form was opened for."""
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "password"
    await change_countries(hass, entry, "EE", "CH")
    entry.async_start_reauth_if_available(hass, data={"scope": "eu:CH"})
    await hass.async_block_till_done()
    (flow,) = reauth_flows(hass)
    assert flow["step_id"] == "reauth_country"
    countries.forget_calls()

    result = await _submit(hass, flow["flow_id"])

    assert _shown(result) == ("reauth_country_password", {"base": "password_needed"})
    assert countries.logins == []
    assert _state(entry) is ConfigEntryState.LOADED
    await _unload(hass, entry)


async def test_without_a_saved_password_the_country_form_asks_for_one(
    hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud
) -> None:
    entry = await set_up_countries(hass, hass_storage, countries, "EE")
    countries.answer["CH"] = "code"
    await change_countries(hass, entry, "EE", "CH")
    flow_id = await _dialog(hass)
    cache = entry.runtime_data.eufy.cache
    cache.drop_password()
    await cache.async_save()
    countries.forget_calls()

    result = await _submit(hass, flow_id)

    assert _shown(result) == ("reauth_country_password", {"base": "password_needed"})
    assert countries.logins == []
    await _unload(hass, entry)
