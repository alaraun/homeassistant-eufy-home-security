"""New sign-in countries, tried in the options dialog before they are saved."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import (
    configure_options,
    open_options_form,
    past_progress,
    setup_entry,
    wait_until,
)
from country_cloud import (
    CAPTCHA_ANSWER,
    CH_SENSOR,
    CODE,
    DE_SENSOR,
    PICTURE,
    REFUSED_CODE,
    CountryCloud,
    change_countries,
    country_options,
    device_rows,
    hours_later,
    install,
    reauth_flows,
    set_up_countries,
)
from eufy_home_security import EufySecurity, redact_serial
from eufy_home_security.cloud import const as cloud_const
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from eufy_home_security.testing import cloud as testing_cloud
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_home_security import config_flow, country_trial, errors
from custom_components.eufy_home_security.const import (
    CONF_COUNTRY,
    CONF_DETECTION_HOLD,
    CONF_EXTRA_COUNTRIES,
    CONF_STATION_HOSTS,
    DOMAIN,
)
from custom_components.eufy_home_security.country_names import COUNTRY_NAMES

_COMPONENT = Path(country_trial.__file__).parent
_WRONG_CODE = "000000"
_HOSTS = {SYNTHETIC.station_sn: "192.168.1.9"}  # hygiene: ok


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


type SetUp = Callable[..., Awaitable[MockConfigEntry]]


@pytest.fixture
def set_up(hass: HomeAssistant, hass_storage: dict[str, Any], countries: CountryCloud) -> SetUp:
    async def _set_up(*codes: str) -> MockConfigEntry:
        return await set_up_countries(hass, hass_storage, countries, *codes)

    return _set_up


async def _open(hass: HomeAssistant, entry: ConfigEntry[Any]) -> str:
    return str((await open_options_form(hass, entry))["flow_id"])


async def _submit(hass: HomeAssistant, flow_id: str, *codes: str, hold: int = 10) -> Any:
    """Submit the options form with the countries ``codes``."""
    options = {**country_options(*codes), CONF_DETECTION_HOLD: hold}
    return await past_progress(hass, await configure_options(hass, flow_id, options))


async def _answer(hass: HomeAssistant, flow_id: str, **typed: Any) -> Any:
    result = await hass.config_entries.options.async_configure(flow_id, typed)
    return await past_progress(hass, result)


async def _snapshot(hass: HomeAssistant, entry: ConfigEntry[Any]) -> dict[str, Any]:
    """What a try leaves alone."""
    client = entry.runtime_data.eufy
    status = await client.async_cloud_status()
    sessions = client.cache.cloud_sessions()
    return {
        "state": entry.state,
        "client": id(client),
        "options": dict(entry.options),
        "devices": device_rows(hass, entry),
        "sessions": {scope: dict(sessions[scope]) for scope in status.regions},
        "waiting": dict(status.countries_waiting),
        "reauth": reauth_flows(hass),
    }


def _entered(result: Any) -> dict[str, Any]:
    """The values the options form shows, flat."""
    return {
        str(marker): (marker.description or {}).get("suggested_value")
        for section in result["data_schema"].schema.values()
        for marker in section.schema.schema
    }


def _assert_refused(result: Any, key: str, **placeholders: str) -> None:
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "init")
    sections = result["data_schema"].schema.items()
    opened = {str(name) for name, group in sections if not group.options["collapsed"]}
    assert opened == {"eufy_account", "more_countries"}
    assert result["errors"] == {"base": key}
    shown = result["description_placeholders"]
    assert {name: shown[name] for name in placeholders} == placeholders


async def _saved(hass: HomeAssistant, entry: ConfigEntry[Any], result: Any, *codes: str) -> None:
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    options = country_options(*codes)
    assert {key: entry.options[key] for key in options} == options
    assert entry.state is ConfigEntryState.LOADED


async def _unload(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _spend(client: EufySecurity, sign_ins: int, seconds_ago: float = 0.0) -> None:
    client.cache.section("throttle")["logins"] = {"eu": [time.time() - seconds_ago] * sign_ins}


# ── a country that eufy serves ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("new", "logins"),
    [(["EE", "CH"], ["CH"]), (["CH", "EE"], ["CH"]), (["EE", "CH", "DE"], ["CH", "DE"])],
    ids="+".join,
)
async def test_a_new_country_is_tried_then_saved_and_the_reload_signs_in_to_none(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    built_clients: list[EufySecurity],
    new: list[str],
    logins: list[str],
) -> None:
    entry = await set_up("EE")
    before = await _snapshot(hass, entry)
    clients = len(built_clients)
    countries.gate = asyncio.Event()
    flow_id = await _open(hass, entry)

    options = {**country_options(*new), CONF_DETECTION_HOLD: 25}
    result = await configure_options(hass, flow_id, options)

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert (result["step_id"], result["progress_action"]) == ("try_countries", "try_countries")
    await wait_until(lambda: countries.logins == ["CH"])
    # The library names a country it tries as waiting.
    assert {**await _snapshot(hass, entry), "waiting": {}} == before
    countries.gate.set()
    result = await past_progress(hass, result)
    await _saved(hass, entry, result, *new)

    assert entry.options[CONF_DETECTION_HOLD] == 25
    assert (countries.logins, countries.codes) == (logins, [])
    assert len(built_clients) == clients + 1
    assert device_rows(hass, entry) > before["devices"]
    status = await entry.runtime_data.eufy.async_cloud_status()
    assert status.countries_waiting == {}
    await _unload(hass, entry)


async def test_home_assistants_own_country_is_tried_under_an_empty_option(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    """The saved option stays empty: the user chose Home Assistant's country."""
    entry = await set_up("EE")
    hass.config.country = "CH"
    flow_id = await _open(hass, entry)
    options = {CONF_COUNTRY: "", CONF_EXTRA_COUNTRIES: ["EE"]}
    result = await past_progress(hass, await configure_options(hass, flow_id, options))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert (entry.options[CONF_COUNTRY], countries.logins) == ("", ["CH"])
    await _unload(hass, entry)


# ── devices that go ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("old", "new", "logins"),
    [(["EE", "CH"], ["EE"], []), (["EE", "CH"], ["EE", "DE"], ["DE"])],
    ids=["removed", "replaced"],
)
async def test_devices_that_go_are_named_before_the_save(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    old: list[str],
    new: list[str],
    logins: list[str],
) -> None:
    entry = await set_up(*old)
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier((DOMAIN, CH_SENSOR), entry.entry_id)
    assert device is not None
    registry.async_update_device(device.id, name_by_user="Hut *north*")
    before = await _snapshot(hass, entry)
    flow_id = await _open(hass, entry)

    result = await _submit(hass, flow_id, *new)

    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "remove_devices")
    assert result["description_placeholders"] == {"devices": r"- Hut \*north\*"}
    again = await hass.config_entries.options.async_configure(flow_id)
    assert again["step_id"] == "remove_devices"
    assert await _snapshot(hass, entry) == before
    await _saved(hass, entry, await _answer(hass, flow_id), *new)
    assert CH_SENSOR not in device_rows(hass, entry)
    assert countries.logins == logins
    await _unload(hass, entry)


async def test_a_device_home_assistant_does_not_have_is_not_named(
    hass: HomeAssistant, set_up: SetUp
) -> None:
    entry = await set_up("EE", "CH")
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier((DOMAIN, CH_SENSOR), entry.entry_id)
    assert device is not None
    registry.async_remove_device(device.id)
    await _saved(hass, entry, await _submit(hass, await _open(hass, entry), "EE"), "EE")
    await _unload(hass, entry)


async def test_a_device_without_a_name_is_shown_by_its_redacted_serial(
    hass: HomeAssistant, set_up: SetUp
) -> None:
    entry = await set_up("EE", "CH")
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier((DOMAIN, CH_SENSOR), entry.entry_id)
    assert device is not None
    registry.async_update_device(device.id, name=None)
    result = await _submit(hass, await _open(hass, entry), "EE")
    assert result["step_id"] == "remove_devices"
    shown = result["description_placeholders"]["devices"].replace("\\", "")
    assert shown == f"- {redact_serial(CH_SENSOR)}"
    await _unload(hass, entry)


async def test_devices_are_named_in_the_order_of_their_numbers(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    names = ["Camera 10", "Camera 2", "Gate", "Camera 1"]
    sensor = countries.devices["CH"][0]
    countries.devices["CH"][:] = [
        {**sensor, "device_sn": f"{CH_SENSOR[:-2]}{index:02}", "device_name": name}
        for index, name in enumerate(names, 10)
    ]
    entry = await set_up("EE", "CH")
    result = await _submit(hass, await _open(hass, entry), "EE")
    shown = result["description_placeholders"]["devices"]
    assert shown == "- Camera 1\n- Camera 2\n- Camera 10\n- Gate"
    await _unload(hass, entry)


# ── eufy asks a question ─────────────────────────────────────────────────────


async def test_each_new_country_asks_its_own_code(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    entry = await set_up("EE")
    before = await _snapshot(hass, entry)
    countries.cloud.country_regions = {**countries.cloud.country_regions, "US": "us"}
    countries.devices["US"] = []
    countries.answer.update({"CH": "code", "US": "code"})
    flow_id = await _open(hass, entry)

    result = await _submit(hass, flow_id, "EE", "CH", "US")
    for name, logins in (("Switzerland", ["CH"]), ("United States", ["CH", "CH", "US"])):
        assert (result["step_id"], result["errors"]) == ("verify_code", {})
        assert result["description_placeholders"] == {"country": name}
        assert countries.logins == logins
        assert await _snapshot(hass, entry) == before
        result = await _answer(hass, flow_id, verify_code=f" {CODE} ")

    await _saved(hass, entry, result, "EE", "CH", "US")
    assert countries.logins == ["CH", "CH", "US", "US"]
    assert countries.codes == ["CH", "US"]
    await _unload(hass, entry)


async def test_a_wrong_code_is_asked_again(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    entry = await set_up("EE")
    countries.answer["CH"] = "code"
    flow_id = await _open(hass, entry)
    await _submit(hass, flow_id, "EE", "CH")

    result = await _answer(hass, flow_id, verify_code=" ")
    assert result["errors"] == {"verify_code": "verify_code_missing"}
    assert countries.logins == ["CH"]
    result = await _answer(hass, flow_id, verify_code=_WRONG_CODE)
    assert result["step_id"] == "verify_code_sent"
    assert result["errors"] == {"base": "invalid_verify_code"}
    again = await hass.config_entries.options.async_configure(flow_id)
    assert again["errors"] == result["errors"]

    await _saved(hass, entry, await _answer(hass, flow_id, verify_code=CODE), "EE", "CH")
    assert (countries.logins, countries.codes) == (["CH"] * 3, ["CH"])
    await _unload(hass, entry)


async def test_a_question_left_open_comes_back_without_another_code(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    entry = await set_up("EE")
    before = await _snapshot(hass, entry)
    countries.answer["CH"] = "code"
    flow_id = await _open(hass, entry)
    assert (await _submit(hass, flow_id, "EE", "CH"))["step_id"] == "verify_code"
    hass.config_entries.options.async_abort(flow_id)
    await hass.async_block_till_done()
    assert await _snapshot(hass, entry) == before

    flow_id = await _open(hass, entry)
    result = await _submit(hass, flow_id, "EE", "CH")
    assert (result["step_id"], result["errors"]) == ("verify_code_sent", {})
    await _saved(hass, entry, await _answer(hass, flow_id, verify_code=CODE), "EE", "CH")
    assert (countries.logins, countries.codes) == (["CH", "CH"], ["CH"])
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("wrong", "minutes", "step"),
    [
        (False, 14, "verify_code_sent"),
        (False, 16, "verify_code"),
        (True, 16, "init"),
        (True, 6 * 60 + 1, "verify_code"),
    ],
)
async def test_a_new_code_comes_after_the_time_the_dialog_names(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    freezer: FrozenDateTimeFactory,
    wrong: bool,
    minutes: int,
    step: str,
) -> None:
    """15 minutes with a question left open, 6 hours after a code was entered."""
    entry = await set_up("EE")
    countries.answer["CH"] = "code"
    flow_id = await _open(hass, entry)
    await _submit(hass, flow_id, "EE", "CH")
    if wrong:
        await _answer(hass, flow_id, verify_code=_WRONG_CODE)
    hass.config_entries.options.async_abort(flow_id)
    freezer.tick(minutes * 60)
    result = await _submit(hass, await _open(hass, entry), "EE", "CH")
    assert result["step_id"] == step
    assert len(countries.codes) == (2 if step == "verify_code" else 1)
    await _unload(hass, entry)


async def test_a_captcha_is_answered_and_another_picture_costs_no_sign_in(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    entry = await set_up("EE")
    countries.answer["CH"] = "captcha"
    countries.picture = "javascript:alert(1)"
    flow_id = await _open(hass, entry)

    result = await _submit(hass, flow_id, "EE", "CH")
    assert (result["step_id"], result["errors"]) == ("captcha_no_picture", {})
    assert result["description_placeholders"] == {"country": "Switzerland"}

    # Only the switch: there is no picture to read characters from.
    assert result["data_schema"]({}) == {"new_captcha": True}
    result = await _answer(hass, flow_id, new_captcha=False)
    assert result["step_id"] == "captcha_no_picture"
    assert result["errors"] == {"new_captcha": "new_picture_off"}
    assert (countries.logins, countries.pictures) == (["CH"], 1)

    countries.picture = PICTURE
    result = await _answer(hass, flow_id)
    assert (result["step_id"], result["errors"]) == ("captcha", {})
    picture = {"country": "Switzerland", "captcha_image": PICTURE}
    assert result["description_placeholders"] == picture
    result = await _answer(hass, flow_id)
    assert result["errors"] == {"captcha_answer": "captcha_missing"}
    assert (countries.logins, countries.pictures) == (["CH"], 2)

    result = await _answer(hass, flow_id, captcha_answer="nope")
    assert (result["step_id"], result["errors"]) == ("captcha", {"base": "invalid_captcha"})
    # Also seen where the next picture cannot be shown, and the form has no answer field.
    countries.picture = "javascript:alert(1)"
    result = await _answer(hass, flow_id, captcha_answer="nope")
    assert result["step_id"] == "captcha_no_picture"
    assert result["errors"] == {"base": "invalid_captcha"}
    countries.picture = PICTURE
    await hours_later(hass, built_clients)
    await _answer(hass, flow_id, new_captcha=True)
    result = await _answer(hass, flow_id, captcha_answer=" ".join(CAPTCHA_ANSWER))
    await _saved(hass, entry, result, "EE", "CH")
    assert countries.logins == ["CH"] * 4
    await _unload(hass, entry)


async def test_a_picture_that_cannot_be_fetched_keeps_the_one_shown(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    """Another dialog tried another country since: its question is not this one's."""
    entry = await set_up("EE")
    countries.answer.update({"CH": "captcha", "DE": "captcha"})
    flow_id = await _open(hass, entry)
    await _submit(hass, flow_id, "EE", "CH")
    await hours_later(hass, built_clients)
    assert (await _submit(hass, await _open(hass, entry), "EE", "DE"))["step_id"] == "captcha"

    result = await _answer(hass, flow_id, new_captcha=True)

    assert (result["step_id"], result["errors"]) == ("captcha", {"base": "picture_failed"})
    assert result["description_placeholders"]["captcha_image"] == PICTURE
    assert countries.pictures == 2
    result = await _answer(hass, flow_id, captcha_answer=CAPTCHA_ANSWER)
    await _saved(hass, entry, result, "EE", "CH")
    await _unload(hass, entry)


async def test_a_code_eufy_waits_for_is_asked_instead_of_a_picture(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    """A second dialog on the same country moved its question on."""
    entry = await set_up("EE")
    countries.answer["CH"] = "captcha"
    flow_id = await _open(hass, entry)
    await _submit(hass, flow_id, "EE", "CH")
    other = await _open(hass, entry)
    await _submit(hass, other, "EE", "CH")
    countries.answer["CH"] = "code"
    result = await _answer(hass, other, captcha_answer=CAPTCHA_ANSWER)
    assert (result["step_id"], result["errors"]) == ("verify_code", {})

    result = await _answer(hass, flow_id, new_captcha=True)
    assert (result["step_id"], result["errors"]) == ("verify_code_sent", {})
    assert result["description_placeholders"] == {"country": "Switzerland"}
    await _unload(hass, entry)


# ── a try that fails ─────────────────────────────────────────────────────────


async def _fails(
    hass: HomeAssistant, entry: ConfigEntry[Any], *codes: str, answer: str | None = None
) -> Any:
    """Submit ``codes`` with another option changed: nothing is saved, and the form shows all
    of it again, also when the dialog is read once more."""
    before = await _snapshot(hass, entry)
    flow_id = await _open(hass, entry)
    result = await _submit(hass, flow_id, *codes, hold=33)
    if answer is not None:
        result = await _answer(hass, flow_id, verify_code=answer)
    entered = {**country_options(*codes), CONF_DETECTION_HOLD: 33}
    again = await hass.config_entries.options.async_configure(flow_id)
    for form in (result, again):
        assert {key: _entered(form)[key] for key in entered} == entered
        assert form["errors"] == result["errors"]
    assert await _snapshot(hass, entry) == before
    return result


@pytest.mark.parametrize(
    ("answer", "key", "logins"),
    [
        ("login", "country_login", ["CH"]),
        ("body", "country_login", ["CH"]),
        ("password", "country_password", ["CH"]),
        ("session", "country_session", ["CH"]),
        ("offline", "country_not_finished", []),
    ],
)
async def test_a_country_that_is_not_served_is_named_and_nothing_is_saved(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    answer: str,
    key: str,
    logins: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await set_up("EE")
    countries.answer["CH"] = answer
    result = await _fails(hass, entry, "EE", "CH")
    _assert_refused(result, key, country="Switzerland")
    assert (countries.logins, countries.codes) == (logins, [])
    warned = [r for r in caplog.records if r.levelname == "WARNING" and "not saved" in r.message]
    assert bool(warned) == (key == "country_not_finished")

    countries.answer.clear()
    result = await _submit(hass, result["flow_id"], "EE", "DE", hold=33)
    await _saved(hass, entry, result, "EE", "DE")
    assert entry.options[CONF_DETECTION_HOLD] == 33
    assert countries.logins == [*logins, "DE"]
    await _unload(hass, entry)


async def test_the_refused_one_of_two_new_countries_is_named(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    entry = await set_up("EE")
    countries.answer["DE"] = "login"
    _assert_refused(await _fails(hass, entry, "EE", "CH", "DE"), "country_login", country="Germany")
    _assert_refused(
        await _fails(hass, entry, "EE", "CH", "AQ"), "country_no_cluster", country="Antarctica"
    )
    assert countries.logins == ["CH", "DE"]

    # The one that passed needs no second sign-in.
    await _saved(hass, entry, await _submit(hass, await _open(hass, entry), "EE", "CH"), "EE", "CH")
    assert countries.logins == ["CH", "DE"]
    await _unload(hass, entry)


def _end_session(
    monkeypatch: pytest.MonkeyPatch, fake: CountryCloud, country: str, *, renewable: bool = False
) -> None:
    """eufy ended the session of ``country`` early; Home Assistant does not know yet. When
    ``renewable``, eufy serves the session of the next sign-in."""
    ended, answer = {country}, fake.cloud._answer

    async def answered(path: str, payload: Any) -> Any:
        listing = path in (cloud_const.DEVICES_PATH, cloud_const.HOUSES_PATH)
        if listing and fake.country() in ended:
            raise testing_cloud._Refusal(FakeCloud.refusal(401, 401, "ended"))
        result = await answer(path, payload)
        if renewable and path == cloud_const.LOGIN_PATH and "fa_info" not in result:
            ended.discard(str(payload["ab"]))
        return result

    monkeypatch.setattr(fake.cloud, "_answer", answered)


@pytest.mark.parametrize(("country", "name"), [("EE", "Estonia"), ("CH", "Switzerland")])
@pytest.mark.parametrize(
    ("answer", "key"),
    [
        ("login", "country_in_use_refused"),
        ("", "country_in_use_refused"),  # the session of the new sign-in is refused too
        ("password", "country_in_use_password"),
    ],
    ids=["login", "session", "password"],
)
async def test_a_refused_country_in_use_gets_its_own_text(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
    country: str,
    name: str,
    answer: str,
    key: str,
) -> None:
    entry = await set_up("EE", "CH")
    countries.answer[country] = answer
    _end_session(monkeypatch, countries, country)
    result = await _submit(hass, await _open(hass, entry), "EE", "CH", "DE")
    _assert_refused(result, key, country=name)
    assert countries.logins == [country]
    await _unload(hass, entry)


async def test_the_question_of_the_country_in_use_names_it(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = await set_up("EE")
    countries.answer["EE"] = "code"
    _end_session(monkeypatch, countries, "EE")
    result = await _submit(hass, await _open(hass, entry), "EE", "CH")
    assert result["step_id"] == "verify_code"
    assert result["description_placeholders"] == {"country": "Estonia"}
    assert countries.logins == ["EE"]
    await _unload(hass, entry)


async def test_a_refused_code_ends_the_try(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    entry = await set_up("EE")
    countries.answer["CH"] = "code"
    result = await _fails(hass, entry, "EE", "CH", "DE", answer=REFUSED_CODE)
    _assert_refused(result, "country_code_refused", country="Switzerland")
    assert countries.logins == ["CH", "CH"]

    result = await _submit(hass, result["flow_id"], "EE", "CH")
    _assert_refused(result, "country_sign_ins_spent", country="Switzerland", wait="6 hours")
    assert (countries.logins, countries.codes) == (["CH", "CH"], ["CH"])
    await hours_later(hass, built_clients)
    result = await _submit(hass, result["flow_id"], "EE", "CH")
    assert (result["step_id"], result["errors"]) == ("verify_code", {})
    await _unload(hass, entry)


async def test_two_countries_that_ask_codes_do_not_fit_and_the_first_passes_alone(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    entry = await set_up("EE")
    countries.answer.update({"CH": "code", "DE": "code"})
    result = await _fails(hass, entry, "EE", "CH", "DE", answer=CODE)
    _assert_refused(result, "country_sign_ins_spent_several", country="Germany", wait="6 hours")
    assert (countries.logins, countries.codes) == (["CH", "CH"], ["CH"])
    result = await _submit(hass, result["flow_id"], "EE", "CH")
    await _saved(hass, entry, result, "EE", "CH")
    assert countries.logins == ["CH", "CH"]
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("limit", "key", "wait"),
    [
        (lambda client: _spend(client, 2, 5 * 3600), "country_sign_ins_spent", "60 minutes"),
        (
            lambda client: client.cache.hold_off("login", 30 * 60, region="eu"),
            "country_limited",
            "30 minutes",
        ),
    ],
    ids=["own limit", "eufy's limit"],
)
async def test_a_sign_in_limit_sends_nothing_and_says_when_to_try_again(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    limit: Callable[[EufySecurity], None],
    key: str,
    wait: str,
) -> None:
    entry = await set_up("EE")
    limit(entry.runtime_data.eufy)
    _assert_refused(await _fails(hass, entry, "CH"), key, country="Switzerland", wait=wait)
    assert (countries.logins, countries.lists) == ([], [])
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (None, "a few hours"),
        (0, "1 minute"),
        (60, "1 minute"),
        (61, "2 minutes"),
        (7140, "119 minutes"),
        (7141, "2 hours"),
        (7201, "3 hours"),
        (21600, "6 hours"),
    ],
)
def test_a_wait_is_rounded_up(seconds: float | None, text: str) -> None:
    assert country_trial.wait_text(seconds) == text


async def test_without_a_saved_password_the_dialog_says_so(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    entry = await set_up("EE")
    entry.runtime_data.eufy.cache.drop_password()
    result = await _fails(hass, entry, "EE", "CH", "DE")
    _assert_refused(result, "country_no_password", country="Switzerland, Germany")
    assert countries.logins == []
    await _unload(hass, entry)


@pytest.mark.parametrize("known", [False, True], ids=["met by the try", "known before"])
async def test_a_session_taken_over_raises_the_entrys_own_repair(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud, known: bool
) -> None:
    entry = await set_up("EE")
    if known:
        entry.runtime_data.eufy.cache.set_replaced()
    countries.answer["EE"] = "replaced"
    flow_id = await _open(hass, entry)
    result = await _submit(hass, flow_id, "EE", "CH")
    _assert_refused(result, "country_session_replaced", country="Switzerland")
    issue_id = errors.session_replaced_issue_id(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert (countries.logins, reauth_flows(hass)) == ([], [])
    assert entry.options[CONF_EXTRA_COUNTRIES] == []
    hass.config_entries.options.async_abort(flow_id)
    await _unload(hass, entry)


# ── nothing new is never refused ─────────────────────────────────────────────


def _offline(countries: CountryCloud, client: EufySecurity) -> None:
    countries.answer.update({"EE": "offline", "CH": "offline"})


def _taken_over(countries: CountryCloud, client: EufySecurity) -> None:
    client.cache.set_replaced()


def _no_sign_in_left(countries: CountryCloud, client: EufySecurity) -> None:
    """The country's session has run out and no sign-in is left."""
    client.cache.cloud_session("eu")["expires_at"] = time.time() - 1
    _spend(client, 3)


@pytest.mark.parametrize("trouble", [_offline, _taken_over, _no_sign_in_left])
async def test_nothing_new_is_saved_whatever_eufy_says(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    trouble: Callable[[CountryCloud, EufySecurity], None],
) -> None:
    entry = await set_up("EE", "CH")
    trouble(countries, entry.runtime_data.eufy)
    result = await _submit(hass, await _open(hass, entry), "EE")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_EXTRA_COUNTRIES] == []
    assert (countries.logins, countries.codes) == ([], [])
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("meets", "codes"),
    [("", []), ("code", ["EE"]), ("login", []), ("captcha", []), ("password", [])],
)
@pytest.mark.parametrize("new", [["EE"], ["CH", "EE"]], ids=["removed", "order"])
async def test_nothing_new_signs_in_no_more_than_a_plain_save(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
    new: list[str],
    meets: str,
    codes: list[str],
) -> None:
    """The reload after the save signs in once; asking which devices go adds none to it."""
    entry = await set_up("EE", "CH")
    countries.answer["EE"] = meets
    _end_session(monkeypatch, countries, "EE", renewable=True)
    result = await _submit(hass, await _open(hass, entry), *new)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (countries.logins, countries.codes, countries.pictures) == ([], [], 0)
    await hass.async_block_till_done()
    assert entry.options[CONF_COUNTRY] == new[0]
    assert (countries.logins, countries.codes) == (["EE"], codes)
    await _unload(hass, entry)


async def test_going_back_from_a_waiting_country_is_nothing_new(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    """The stored one waits; an option beside the countries is saved without a try."""
    entry = await set_up("EE")
    countries.answer["CH"] = "code"
    await change_countries(hass, entry, "CH")
    countries.forget_calls()

    result = await _submit(hass, await _open(hass, entry), "CH", hold=44)
    await _saved(hass, entry, result, "CH")
    assert (entry.options[CONF_DETECTION_HOLD], countries.logins) == (44, [])

    result = await _submit(hass, await _open(hass, entry), "EE")
    await _saved(hass, entry, result, "EE")
    assert countries.logins == []
    await _unload(hass, entry)


async def test_a_country_refused_at_the_first_set_up_is_not_in_use(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    """The library holds it with the ones in use, but eufy has listed nothing for it."""
    entry = await set_up("EE", "CH")
    cloud = entry.runtime_data.eufy.cache.section("cloud")
    for held in ("listed", "sessions"):
        del cloud[held]["eu:CH"]
    cloud["refused"] = {"eu:CH": {"code": 26502, "at": time.time(), "countries": ["CH"]}}
    countries.answer["CH"] = "body"
    result = await _submit(hass, await _open(hass, entry), "CH")
    _assert_refused(result, "country_login", country="Switzerland")
    assert countries.logins == ["CH"]
    await _unload(hass, entry)


@pytest.mark.parametrize("answer", ["password", "code"])
@pytest.mark.parametrize("new", [["EE", "CH"], ["CH", "EE", "DE"]], ids=["removed", "order"])
async def test_a_country_that_waits_holds_up_no_change_of_the_stored_ones(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    built_clients: list[EufySecurity],
    new: list[str],
    answer: str,
) -> None:
    entry = await set_up("EE", "DE")
    countries.answer["CH"] = answer
    await change_countries(hass, entry, "EE", "CH", "DE")
    await hours_later(hass, built_clients)
    countries.forget_calls()
    rows = device_rows(hass, entry)
    flow_id = await _open(hass, entry)
    result = await _submit(hass, flow_id, *new)
    if "DE" not in new:
        assert result["step_id"] == "remove_devices_waiting"
        assert result["description_placeholders"] == {"devices": "- Rhine"}
        assert entry.options[CONF_EXTRA_COUNTRIES] == ["CH", "DE"]
        result = await _answer(hass, flow_id)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # The country that waits is asked nothing.
    assert (countries.logins, set(countries.lists) - {"EE", "DE"}) == ([], set())
    await _saved(hass, entry, result, *new)
    assert countries.codes == []
    # The library keeps every country in use while eufy refuses the one that waits.
    assert device_rows(hass, entry) == rows
    await _unload(hass, entry)


@pytest.mark.parametrize("waits", ["CH", "AQ"], ids=["served by now", "never served"])
async def test_devices_that_go_beside_a_waiting_country_are_named(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    built_clients: list[EufySecurity],
    waits: str,
) -> None:
    """The reload tries the waiting country again and finds it served, or eufy names no server
    for it: both ways the devices of the removed country go with this save."""
    entry = await set_up("EE", "DE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "EE", waits, "DE")
    await hours_later(hass, built_clients)
    countries.answer.clear()
    countries.forget_calls()
    flow_id = await _open(hass, entry)
    result = await _submit(hass, flow_id, "EE", waits)
    assert result["step_id"] == "remove_devices_waiting"
    assert result["description_placeholders"] == {"devices": "- Rhine"}
    assert countries.logins == []
    await _saved(hass, entry, await _answer(hass, flow_id), "EE", waits)
    assert DE_SENSOR not in device_rows(hass, entry)
    await _unload(hass, entry)


@pytest.mark.parametrize("ended", [True, False], ids=["session ended", "no answer"])
async def test_beside_a_waiting_country_no_answer_holds_up_nothing(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    monkeypatch: pytest.MonkeyPatch,
    ended: bool,
) -> None:
    """Also after a refused try in the same dialog, and without a sign-in before the save."""
    entry = await set_up("EE", "DE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "EE", "CH", "DE")
    flow_id = await _open(hass, entry)
    _assert_refused(await _submit(hass, flow_id, "EE", "AQ"), "country_no_cluster")
    if ended:
        _end_session(monkeypatch, countries, "EE", renewable=True)
    else:
        countries.answer["EE"] = "offline"
    countries.forget_calls()
    result = await _submit(hass, flow_id, "EE", "CH")
    assert (result["type"], countries.logins) == (FlowResultType.CREATE_ENTRY, [])
    await _saved(hass, entry, result, "EE", "CH")
    await _unload(hass, entry)


async def test_the_devices_a_waiting_country_kept_are_named_when_it_goes(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    entry = await set_up("EE", "DE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "EE", "CH")
    assert DE_SENSOR in device_rows(hass, entry)
    countries.forget_calls()
    flow_id = await _open(hass, entry)
    result = await _submit(hass, flow_id, "EE")
    assert result["description_placeholders"] == {"devices": "- Rhine"}
    await _saved(hass, entry, await _answer(hass, flow_id), "EE")
    assert DE_SENSOR not in device_rows(hass, entry)
    assert countries.logins == []
    await _unload(hass, entry)


async def test_without_any_country_chosen_nothing_is_asked(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    """Neither the options nor Home Assistant name one: eufy goes by the network address."""
    entry = await set_up("EE")
    hass.config.country = None
    result = await _submit(hass, await _open(hass, entry), "")
    assert (result["type"], countries.lists) == (FlowResultType.CREATE_ENTRY, [])
    await hass.async_block_till_done()
    await _unload(hass, entry)


async def test_a_country_that_waits_is_tried_when_no_other_one_works(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    entry = await set_up("EE")
    countries.answer["CH"] = "code"
    await change_countries(hass, entry, "EE", "CH")
    await hours_later(hass, built_clients)
    countries.forget_calls()
    flow_id = await _open(hass, entry)
    result = await _submit(hass, flow_id, "CH")
    assert (result["step_id"], countries.logins) == ("verify_code", ["CH"])
    assert entry.options[CONF_COUNTRY] == "EE"
    hass.config_entries.options.async_abort(flow_id)
    await _unload(hass, entry)


async def test_a_country_that_waits_is_tried_beside_a_new_one(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    built_clients: list[EufySecurity],
) -> None:
    """Its refusal does not call it a country in use."""
    entry = await set_up("EE")
    countries.answer["CH"] = "login"
    await change_countries(hass, entry, "EE", "CH")
    await hours_later(hass, built_clients)
    result = await _submit(hass, await _open(hass, entry), "EE", "CH", "DE")
    _assert_refused(result, "country_login", country="Switzerland")
    await _unload(hass, entry)


# ── an entry that is not there ───────────────────────────────────────────────


async def test_an_entry_that_is_not_loaded_saves_without_a_try(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    entry = await set_up("EE")
    await _unload(hass, entry)
    countries.answer["CH"] = "login"
    result = await configure_options(hass, await _open(hass, entry), country_options("EE", "CH"))
    assert (result["type"], countries.logins) == (FlowResultType.CREATE_ENTRY, [])
    assert entry.options[CONF_EXTRA_COUNTRIES] == ["CH"]
    await hass.async_block_till_done()
    await _unload(hass, entry)


@pytest.mark.parametrize("country", [None, "eu"], ids=["none listed", "main not listed"])
async def test_without_a_first_device_list_it_saves_without_a_try(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud, country: str | None
) -> None:
    """Nothing is listed, and another client holds the session; or the login country alone has
    no list."""
    entry = await set_up("EE", "CH")
    cache = entry.runtime_data.eufy.cache
    if country is None:
        cache.section("cloud").pop("listed")
        cache.set_replaced()
    else:
        cache.section("cloud")["listed"].pop(country)
    result = await _submit(hass, await _open(hass, entry), "EE", "DE")
    assert (result["type"], countries.logins) == (FlowResultType.CREATE_ENTRY, [])
    await hass.async_block_till_done()
    await _unload(hass, entry)


async def test_a_refusal_shows_the_form_where_a_menu_is_offered_since(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    """Opened while the account was not loaded, the dialog had no menu."""
    entry = await set_up("EE")
    await _unload(hass, entry)
    opened = await hass.config_entries.options.async_init(entry.entry_id)
    assert opened["step_id"] == "init"
    assert await setup_entry(hass, entry)
    countries.answer["CH"] = "login"
    result = await _submit(hass, opened["flow_id"], "EE", "CH")
    _assert_refused(result, "country_login", country="Switzerland")
    await _unload(hass, entry)


async def _reload(hass: HomeAssistant, entry_id: str) -> None:
    await hass.config_entries.async_reload(entry_id)


async def _stop(hass: HomeAssistant, entry_id: str) -> None:
    await hass.config_entries.async_unload(entry_id)


async def _remove(hass: HomeAssistant, entry_id: str) -> None:
    await hass.config_entries.async_remove(entry_id)


@pytest.mark.parametrize(
    ("change", "at"),
    [
        *((change, "try") for change in (_reload, _stop, _remove)),
        *((_reload, at) for at in ("code", "captcha", "picture", "confirm")),
    ],
)
async def test_an_entry_that_changes_meanwhile_ends_the_dialog(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    change: Callable[[HomeAssistant, str], Awaitable[None]],
    at: str,
) -> None:
    entry = await set_up("EE", "CH")
    options = dict(entry.options)
    flow_id = await _open(hass, entry)
    typed: dict[str, Any] = {}
    result: Any
    if at == "try":
        countries.gate = asyncio.Event()
        result = await configure_options(hass, flow_id, country_options("EE", "CH", "DE"))
        await wait_until(lambda: countries.logins == ["DE"])
    elif at == "confirm":
        result = await _submit(hass, flow_id, "EE")
        assert result["step_id"] == "remove_devices"
    else:
        countries.answer["DE"] = "code" if at == "code" else "captcha"
        result = await _submit(hass, flow_id, "EE", "CH", "DE")
        typed = {
            "code": {"verify_code": CODE},
            "captcha": {"captcha_answer": CAPTCHA_ANSWER},
            "picture": {"new_captcha": True},
        }[at]
    logins = list(countries.logins)
    pictures = countries.pictures

    await change(hass, entry.entry_id)
    await hass.async_block_till_done()
    if at == "try":
        result = await hass.config_entries.options.async_configure(flow_id)
    else:
        result = await _answer(hass, flow_id, **typed)

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "entry_reloaded")
    assert dict(entry.options) == options
    assert (countries.logins, countries.pictures) == (logins, pictures)
    await _unload(hass, entry)


# ── the options form ─────────────────────────────────────────────────────────


def _offered(form: Any) -> list[Any]:
    fields = form["data_schema"].schema["more_countries"].schema.schema
    return list(fields[CONF_EXTRA_COUNTRIES].config["options"])


async def test_the_extra_countries_are_listed_by_name(hass: HomeAssistant, set_up: SetUp) -> None:
    entry = await set_up("EE")
    offered = _offered(await open_options_form(hass, entry))
    assert {option["value"]: option["label"] for option in offered} == COUNTRY_NAMES
    names = [option["label"] for option in offered]
    # An accented letter sorts as the plain one.
    assert names[:3] == ["Afghanistan", "Åland Islands", "Albania"]
    assert names.index("Costa Rica") + 1 == names.index("Côte d’Ivoire")
    await _unload(hass, entry)


async def test_a_stored_country_without_a_name_shows_and_saves(
    hass: HomeAssistant, set_up: SetUp
) -> None:
    entry = await set_up("EE")
    await _unload(hass, entry)
    hass.config_entries.async_update_entry(entry, options=country_options("EE", "XX"))
    form = await open_options_form(hass, entry)
    assert {"value": "XX", "label": "XX"} in _offered(form)
    result = await _submit(hass, form["flow_id"], "EE", "XX", hold=20)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (entry.options[CONF_EXTRA_COUNTRIES], entry.options[CONF_DETECTION_HOLD]) == (["XX"], 20)
    await hass.async_block_till_done()
    await _unload(hass, entry)


# ── the dialog itself ────────────────────────────────────────────────────────


async def test_a_dialog_closed_during_the_try_stops_it(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    entry = await set_up("EE")
    before = await _snapshot(hass, entry)
    countries.gate = asyncio.Event()
    flow_id = await _open(hass, entry)
    await configure_options(hass, flow_id, country_options("EE", "CH", "DE"))
    await wait_until(lambda: countries.logins == ["CH"])

    hass.config_entries.options.async_abort(flow_id)
    await asyncio.sleep(0)
    countries.gate.set()
    await hass.async_block_till_done()

    assert countries.logins == ["CH"]
    assert await _snapshot(hass, entry) == before
    await _saved(hass, entry, await _submit(hass, await _open(hass, entry), "EE", "DE"), "EE", "DE")
    assert countries.logins == ["CH", "DE"]
    await _unload(hass, entry)


async def test_a_dialog_closed_at_the_confirm_saves_nothing(
    hass: HomeAssistant, set_up: SetUp
) -> None:
    entry = await set_up("EE", "CH")
    before = await _snapshot(hass, entry)
    flow_id = await _open(hass, entry)
    assert (await _submit(hass, flow_id, "EE"))["step_id"] == "remove_devices"
    hass.config_entries.options.async_abort(flow_id)
    await hass.async_block_till_done()
    assert await _snapshot(hass, entry) == before
    await _unload(hass, entry)


async def test_a_second_submit_starts_no_second_try(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    entry = await set_up("EE")
    countries.gate = asyncio.Event()
    countries.answer["CH"] = "code"
    flow_id = await _open(hass, entry)
    options = country_options("EE", "CH")
    both = await asyncio.gather(*(configure_options(hass, flow_id, options) for _ in range(2)))
    assert [result["type"] for result in both] == [FlowResultType.SHOW_PROGRESS] * 2
    countries.gate.set()
    result = await past_progress(hass, both[0])
    assert (result["step_id"], countries.logins) == ("verify_code", ["CH"])

    countries.gate.clear()
    configure = hass.config_entries.options.async_configure
    both = await asyncio.gather(*(configure(flow_id, {"verify_code": CODE}) for _ in range(2)))
    countries.gate.set()
    await _saved(hass, entry, await past_progress(hass, both[0]), "EE", "CH")
    assert countries.logins == ["CH", "CH"]
    await _unload(hass, entry)


async def test_the_second_of_two_dialogs_ends_when_the_first_saves(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    entry = await set_up("EE")
    countries.answer["CH"] = "code"
    first, second = await _open(hass, entry), await _open(hass, entry)
    assert (await _submit(hass, first, "EE", "CH"))["step_id"] == "verify_code"
    assert (await _submit(hass, second, "EE", "CH", hold=50))["step_id"] == "verify_code_sent"
    await _saved(hass, entry, await _answer(hass, first, verify_code=CODE), "EE", "CH")

    result = await _answer(hass, second, verify_code=CODE)

    assert result["reason"] == "entry_reloaded"
    assert entry.options[CONF_DETECTION_HOLD] == 10
    assert (countries.logins, countries.codes) == (["CH", "CH"], ["CH"])
    await _unload(hass, entry)


async def test_a_station_address_changed_meanwhile_is_kept(
    hass: HomeAssistant, set_up: SetUp, countries: CountryCloud
) -> None:
    entry = await set_up("EE")
    countries.answer["CH"] = "code"
    flow_id = await _open(hass, entry)
    await _submit(hass, flow_id, "EE", "CH")
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_STATION_HOSTS: _HOSTS}
    )
    await _saved(hass, entry, await _answer(hass, flow_id, verify_code=CODE), "EE", "CH")
    assert entry.options[CONF_STATION_HOSTS] == _HOSTS
    await _unload(hass, entry)


async def test_no_secret_reaches_the_log(
    hass: HomeAssistant,
    set_up: SetUp,
    countries: CountryCloud,
    built_clients: list[EufySecurity],
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await set_up("EE", "CH")
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        countries.answer["DE"] = "code"
        flow_id = await _open(hass, entry)
        await _submit(hass, flow_id, "EE", "DE")
        await _answer(hass, flow_id, verify_code=REFUSED_CODE)
        await hours_later(hass, built_clients)
        countries.answer["DE"] = "captcha"
        await _submit(hass, flow_id, "EE", "DE")
        await _answer(hass, flow_id, captcha_answer="Wr0ngOne")
        result = await _answer(hass, flow_id, captcha_answer=CAPTCHA_ANSWER)
        assert result["step_id"] == "remove_devices"
        await _saved(hass, entry, await _answer(hass, flow_id), "EE", "DE")
    assert "LoginVerificationError" in caplog.text
    # The harness logs its own warnings about the entry by its title, the address.
    text = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith(("custom_components.eufy", "eufy_home_security"))
    )
    for secret in (
        *(REFUSED_CODE, CAPTCHA_ANSWER, "Wr0ngOne", PICTURE.partition(",")[2]),
        *(SYNTHETIC.password, SYNTHETIC.email, CH_SENSOR, SYNTHETIC.station_sn),
    ):
        assert secret not in text
    await _unload(hass, entry)


def test_every_step_error_abort_and_progress_text_exists_and_is_used() -> None:
    """The names the options flow uses, read from its source, are those the strings hold."""
    source = inspect.getsource(country_trial)
    flow = inspect.getsource(config_flow.EufyHomeSecurityOptionsFlow)
    quoted = set(re.findall(r'"([a-z_]+)"', source))
    for name in ("strings.json", "translations/en.json"):
        options = json.loads((_COMPONENT / name).read_text())["options"]
        known = {"remove_failed", "invalid_station_host"}
        steps = {step for step in options["step"] if f"async_step_{step}" not in flow}
        steps -= {"init", "menu", "menu_key_override"}
        assert steps == {
            *("verify_code", "verify_code_sent", "captcha", "captcha_no_picture"),
            *("remove_devices", "remove_devices_waiting", "try_countries"),
        }, name
        for step in steps:
            assert hasattr(country_trial.CountryTrialSteps, f"async_step_{step}"), (name, step)
        refusals = {f"country_{reason}" for reason in ("login", "password", "session")}
        refusals |= {"country_no_cluster", "country_in_use_password", "country_in_use_refused"}
        errors_used = quoted & {*options["error"]} | refusals
        assert set(options["error"]) - known == errors_used, name
        assert set(options["progress"]) == {"try_countries", "new_picture"} <= quoted, name
        assert "entry_reloaded" in options["abort"], name
        for key, text in options["error"].items():
            if key.startswith("country_"):
                assert "{country}" in text and "othing was saved" in text, (name, key)
                assert ("{wait}" in text) == ("spent" in key or key == "country_limited"), key
                assert not ("in_use" in key and "another country" in text), key
        for step in ("remove_devices", "remove_devices_waiting"):  # a long list hides no text
            assert options["step"][step]["description"].endswith("\n\n{devices}"), (name, step)
        # The country picker of the frontend cannot be emptied.
        account = options["step"]["init"]["sections"]["eufy_account"]["data_description"]
        assert "mpty" not in account[CONF_COUNTRY], name
        # A refused code leaves one sign-in, and a new code takes two.
        assert "try again in 6 hours" in options["error"]["country_code_refused"], name
