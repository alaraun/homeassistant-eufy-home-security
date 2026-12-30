"""eufy's captcha in the user, reauth and reconfigure flows."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import probatio as vol
import pytest
from conftest import cloud_calls, set_up_warm
from eufy_home_security import (
    AuthenticationError,
    CloudApiError,
    CommunicationError,
    EmptyResponseError,
    EufySecurity,
    EufySecurityError,
    KeyExchangeRefusedError,
    LoginChallengeError,
    LoginLimitedError,
    RateLimitedError,
    SessionCache,
)
from eufy_home_security.cloud import const as cloud_const
from eufy_home_security.cloud.api import _ScopeRefusedError
from eufy_home_security.testing import SYNTHETIC, FakeCloud
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntry,
    ConfigEntryDisabler,
    ConfigEntryState,
    UnknownEntry,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow
from homeassistant.helpers.selector import BooleanSelector, TextSelector, TextSelectorType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_home_security import runtime
from custom_components.eufy_home_security.const import DOMAIN

_EN_PATH = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "eufy_home_security"
    / "translations"
    / "en.json"
)

ANSWER = "Qz7k"
WRONG = "Wx4p"
CODE = "123456"
NEW_PASSWORD = "synthetic-new-password"
# Every picture the fake hands out starts with this, so a log check can look for it.
PICTURE_BODY = "iVBORw0KGgoSYNTHETIC"


def picture(n: int) -> str:
    """The ``n``-th picture the fake hands out, a PNG data URI with ``+``, ``/`` and ``=``."""
    return f"data:image/png;base64,{PICTURE_BODY}{n}+/w=="


class Captcha:
    """A fake cloud whose ``login_calls`` logins each answer with a captcha challenge
    until a login of that call carries the shown picture's id and :data:`ANSWER`.

    Each challenge and each picture fetch hands out the next picture (``cap-<n>``,
    :func:`picture`, or the next of ``images``). ``answer_errors`` and ``fetch_errors``
    are raised by the next answers and fetches, one each; ``code_errors`` by the next
    code answers, ``login_errors`` by the next logins. ``code_first`` asks for a
    two-step code before the captcha, ``code_after`` after the right answer.
    """

    def __init__(self, cloud: FakeCloud, login_calls: tuple[str, ...]) -> None:
        self.cloud = cloud
        self.login_calls = login_calls
        self.shown = 0
        self.images: list[str] = []
        self.answers: list[tuple[str, str]] = []
        self.codes: list[str] = []
        self.fetches = 0
        self.answer_errors: list[EufySecurityError] = []
        self.code_errors: list[EufySecurityError] = []
        self.login_errors: list[EufySecurityError] = []
        self.fetch_errors: list[EufySecurityError] = []
        self.code_first = False
        self.code_after = False
        self.solved: set[str] = set()
        # When set, an answer waits for ``gate`` after setting ``waiting``.
        self.gate: asyncio.Event | None = None
        self.waiting = asyncio.Event()

    def _next(self) -> tuple[str, str]:
        self.shown += 1
        image = self.images.pop(0) if self.images else picture(self.shown)
        return f"cap-{self.shown}", image

    def _challenge(self, code: int) -> LoginChallengeError:
        captcha_id, image = self._next()
        return LoginChallengeError("captcha", captcha_id=captcha_id, captcha_image=image, code=code)

    async def answer(self, real: Callable[..., Any], path: str, payload: Any) -> Any:
        if path == cloud_const.CAPTCHA_PATH:
            self.cloud.calls.append("captcha")
            self.fetches += 1
            if self.fetch_errors:
                raise self.fetch_errors.pop(0)
            captcha_id, image = self._next()
            return {"captcha_id": captcha_id, "item": image}
        result = await real(path, payload)
        if path != cloud_const.LOGIN_PATH or self.cloud.calls[-1] not in self.login_calls:
            return result
        call = self.cloud.calls[-1]
        if self.login_errors:
            raise self.login_errors.pop(0)
        given = str(payload.get("answer") or "")
        if given:
            self.answers.append((str(payload.get("captcha_id") or ""), given))
            if self.gate is not None:
                self.waiting.set()
                await self.gate.wait()
            if self.answer_errors:
                raise self.answer_errors.pop(0)
            if given != ANSWER or payload.get("captcha_id") != f"cap-{self.shown}":
                raise self._challenge(int(cloud_const.CloudCode.LOGIN_CAPTCHA_ERROR))
            self.solved.add(call)
        if code := str(payload.get("verify_code") or ""):
            self.codes.append(code)
            if self.code_errors:
                raise self.code_errors.pop(0)
        if self.code_first and not self.codes:
            raise LoginChallengeError("verify_code", code_requested=True)
        if call not in self.solved:
            raise self._challenge(int(cloud_const.CloudCode.LOGIN_NEED_CAPTCHA))
        if self.code_after and not self.codes:
            raise LoginChallengeError("verify_code", code_requested=True)
        return result


def captcha(monkeypatch: pytest.MonkeyPatch, cloud: FakeCloud, *login_calls: str) -> Captcha:
    fake = Captcha(cloud, login_calls or ("login",))
    real = cloud._answer

    async def answer(path: str, payload: Any) -> Any:
        return await fake.answer(real, path, payload)

    monkeypatch.setattr(cloud, "_answer", answer)
    return fake


@pytest.fixture
def client_events(
    monkeypatch: pytest.MonkeyPatch, built_clients: list[EufySecurity]
) -> list[tuple[Any, ...]]:
    """Every close, discover, login and reauthenticate call of a built client, by its index.

    A login or reauthenticate is ``(name, index, captcha_id, captcha_answer)``.
    """
    events: list[tuple[Any, ...]] = []
    real_close = EufySecurity.async_close
    real_discover = EufySecurity.async_discover
    real_login = EufySecurity.async_login
    real_reauthenticate = EufySecurity.async_reauthenticate

    def index(eufy: EufySecurity) -> int:
        return next(i for i, built in enumerate(built_clients) if built is eufy)

    async def close(self: EufySecurity, *args: Any, **kwargs: Any) -> Any:
        events.append(("close", index(self)))
        return await real_close(self, *args, **kwargs)

    async def discover(self: EufySecurity, *args: Any, **kwargs: Any) -> Any:
        events.append(("discover", index(self)))
        return await real_discover(self, *args, **kwargs)

    async def login(self: EufySecurity, *args: Any, **kwargs: Any) -> Any:
        events.append(
            ("login", index(self), kwargs.get("captcha_id"), kwargs.get("captcha_answer"))
        )
        return await real_login(self, *args, **kwargs)

    async def reauthenticate(self: EufySecurity, *args: Any, **kwargs: Any) -> Any:
        events.append(
            ("reauthenticate", index(self), kwargs.get("captcha_id"), kwargs.get("captcha_answer"))
        )
        return await real_reauthenticate(self, *args, **kwargs)

    monkeypatch.setattr(EufySecurity, "async_close", close)
    monkeypatch.setattr(EufySecurity, "async_discover", discover)
    monkeypatch.setattr(EufySecurity, "async_login", login)
    monkeypatch.setattr(EufySecurity, "async_reauthenticate", reauthenticate)
    return events


def _state(entry: ConfigEntry) -> ConfigEntryState:
    """The entry's state, read through a call so mypy does not keep an earlier narrowing."""
    return entry.state


async def _cached(hass: HomeAssistant) -> SessionCache:
    cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
    await cache.async_load()
    return cache


async def _add(hass: HomeAssistant) -> Any:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: SYNTHETIC.email, CONF_PASSWORD: SYNTHETIC.password}
    )


async def _submit(hass: HomeAssistant, result: Any, user_input: dict[str, Any]) -> Any:
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
    await hass.async_block_till_done()
    return result


async def _answer(hass: HomeAssistant, result: Any, answer: str = ANSWER) -> Any:
    return await _submit(hass, result, {"captcha_answer": answer})


async def _new_picture(hass: HomeAssistant, result: Any) -> Any:
    return await _submit(hass, result, {"new_captcha": True})


async def _unload_all(hass: HomeAssistant) -> None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _assert_picture_form(result: Any, image: str, form_errors: dict[str, str]) -> None:
    """The captcha form with ``image`` and ``form_errors``; a reauth form also carries the
    redacted account label as ``name``, never the e-mail address."""
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "captcha"
    assert result["errors"] == form_errors
    placeholders = dict(result["description_placeholders"])
    assert SYNTHETIC.email not in str(placeholders)
    placeholders.pop("name", None)
    assert placeholders == {"captcha_image": image}


def _answered(events: list[tuple[Any, ...]], name: str = "login") -> list[tuple[Any, ...]]:
    """The calls that carried a captcha answer, as ``(name, client, id, answer)``."""
    return [event for event in events if event[0] == name and event[3] is not None]


# ── texts ──────────────────────────────────────────────────────────────────


def test_the_captcha_texts_cover_both_forms_and_show_the_picture() -> None:
    """Each form labels both fields and names the switch by its label; only the picture
    form carries the picture, as a markdown image, and no form names the account."""
    config = json.loads(_EN_PATH.read_text())["config"]
    label = config["step"]["captcha"]["data"]["new_captcha"]
    for step_id in ("captcha", "captcha_no_picture"):
        step = config["step"][step_id]
        assert set(step["data"]) == {"captcha_answer", "new_captcha"}
        assert set(step["data_description"]) == set(step["data"])
        assert step["data"]["new_captcha"] == label
        assert label in step["description"]
    picture_text = config["step"]["captcha"]["description"]
    assert re.findall(r"\{(\w+)\}", picture_text) == ["captcha_image"]
    assert "![captcha]({captcha_image})" in picture_text
    assert re.findall(r"\{(\w+)\}", config["step"]["captcha_no_picture"]["description"]) == []
    assert label in config["error"]["captcha_missing"]


# ── the user step ────────────────────────────────────────────────────────────


async def test_a_captcha_at_setup_shows_the_picture_and_the_right_answer_adds_the_account(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
) -> None:
    """The picture is the placeholder as eufy sent it; the answer goes out on the client
    that met the challenge, which is closed only after it."""
    fake = captcha(monkeypatch, fake_cloud)

    result = await _add(hass)
    _assert_picture_form(result, picture(1), {})
    assert SYNTHETIC.email not in str(result.get("description_placeholders"))
    assert cloud_calls(fake_cloud) == ["login"]
    assert ("close", 0) not in client_events

    result = await _answer(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_EMAIL: SYNTHETIC.email}
    assert fake.answers == [("cap-1", ANSWER)]
    assert len(built_clients) == 2  # the flow's one client, then the entry's
    answered = _answered(client_events)
    assert answered == [("login", 0, "cap-1", ANSWER)]
    assert client_events.index(("close", 0)) > client_events.index(answered[0])
    cache = await _cached(hass)
    assert cache.password == SYNTHETIC.password

    await _unload_all(hass)


def test_the_captcha_form_has_the_answer_field_and_the_new_picture_switch() -> None:
    """Both optional: the frontend keeps Submit disabled while a required field is empty,
    and the switch alone must submit."""
    from custom_components.eufy_home_security.config_flow import CAPTCHA_SCHEMA

    markers = list(CAPTCHA_SCHEMA.schema)
    assert [str(marker) for marker in markers] == ["captcha_answer", "new_captcha"]
    assert all(isinstance(marker, vol.Optional) for marker in markers)
    answer, switch = (CAPTCHA_SCHEMA.schema[marker] for marker in markers)
    assert isinstance(answer, TextSelector)
    assert answer.config["type"] == TextSelectorType.TEXT
    assert isinstance(switch, BooleanSelector)
    assert markers[1].default() is False


async def test_spaces_are_dropped_and_the_case_is_kept(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)

    result = await _answer(hass, result, f"  {ANSWER[:2]} {ANSWER[2:]}  ")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake.answers == [("cap-1", ANSWER)]

    await _unload_all(hass)


async def test_a_wrong_answer_shows_the_new_picture_and_keeps_the_client(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)

    result = await _answer(hass, result, WRONG)
    _assert_picture_form(result, picture(2), {"captcha_answer": "invalid_captcha"})
    assert ("close", 0) not in client_events

    result = await _answer(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake.answers == [("cap-1", WRONG), ("cap-2", ANSWER)]
    assert [event[1] for event in _answered(client_events)] == [0, 0]
    assert len(built_clients) == 2

    await _unload_all(hass)


async def test_a_second_scopes_own_captcha_is_no_wrong_answer(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    """The first region took the answer, the second asks its own captcha (100032, not
    100033): its picture shows with no error.

    Where the next answer goes is the library's (its challenge scope, which this fake,
    raising below the login handling, does not set), so the test stops at the form.
    """
    fake = captcha(monkeypatch, fake_cloud, "login", "login@us")
    result = await _add(hass)
    _assert_picture_form(result, picture(1), {})

    result = await _answer(hass, result)
    _assert_picture_form(result, picture(2), {})
    assert fake.answers == [("cap-1", ANSWER)]
    assert fake.solved == {"login"}
    assert fake_cloud.calls == ["login", "login", "login@us"]

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()


async def test_an_empty_answer_is_refused_without_a_sign_in(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    captcha(monkeypatch, fake_cloud)
    result = await _add(hass)
    calls = len(fake_cloud.calls)

    for empty in ({}, {"captcha_answer": "   "}, {"captcha_answer": "", "new_captcha": False}):
        result = await _submit(hass, result, empty)
        _assert_picture_form(result, picture(1), {"captcha_answer": "captcha_missing"})
    assert len(fake_cloud.calls) == calls

    await _unload_all(hass)


async def test_another_picture_is_fetched_without_a_sign_in(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
) -> None:
    """The switch wins over typed characters: nothing is answered, the new picture shows,
    and the answer then goes to it on the same client."""
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)
    logins = fake_cloud.calls.count("login")

    result = await _submit(hass, result, {"captcha_answer": WRONG, "new_captcha": True})
    _assert_picture_form(result, picture(2), {})
    assert fake.fetches == 1
    assert fake.answers == []
    assert fake_cloud.calls.count("login") == logins
    assert ("close", 0) not in client_events

    result = await _answer(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake.answers == [("cap-2", ANSWER)]
    assert len(built_clients) == 2

    await _unload_all(hass)


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (CommunicationError("down"), "cannot_connect"),
        (RateLimitedError(retry_after=30), "login_limited"),
        (CloudApiError(500, "server error", endpoint=cloud_const.CAPTCHA_PATH), "cannot_connect"),
    ],
)
async def test_a_failed_picture_fetch_is_a_form_error_on_the_same_picture(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
    error: EufySecurityError,
    key: str,
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)
    fake.fetch_errors.append(error)

    result = await _new_picture(hass, result)
    _assert_picture_form(result, picture(1), {"base": key})
    assert ("close", 0) not in client_events

    result = await _answer(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake.answers == [("cap-1", ANSWER)]

    await _unload_all(hass)


async def test_a_picture_fetch_while_a_code_is_pending_moves_to_the_code_form(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)
    fake.fetch_errors.append(LoginChallengeError("verify_code"))

    result = await _new_picture(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "verify_code"
    assert result["errors"] == {}
    assert ("close", 0) not in client_events

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.parametrize("code", [463, 4404])
async def test_a_lapsed_picture_after_an_answer_fetches_a_new_one(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
    code: int,
) -> None:
    """eufy refuses the answer with a re-key code (HTTP 463, body 4404): the next picture
    is fetched before the form shows again, so the answer goes to a picture eufy knows."""
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)
    fake.answer_errors.append(
        CloudApiError(code, "need exchanged key", endpoint=cloud_const.LOGIN_PATH)
    )

    result = await _answer(hass, result)
    _assert_picture_form(result, picture(2), {"base": "captcha_expired"})
    assert fake.fetches == 1
    assert ("close", 0) not in client_events

    result = await _answer(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake.answers == [("cap-1", ANSWER), ("cap-2", ANSWER)]

    await _unload_all(hass)


@pytest.mark.parametrize(
    "error",
    [
        CloudApiError(26006, "unknown answer", endpoint=cloud_const.LOGIN_PATH),
        _ScopeRefusedError(26006, "the cloud refused the eu:CH login; not asked again"),
        EmptyResponseError(0, "login returned no data", endpoint=cloud_const.LOGIN_PATH),
        KeyExchangeRefusedError(4404, "get identity error", status=463),
    ],
    ids=["plain", "scope-refused", "empty", "rekey-refused"],
)
async def test_any_other_cloud_error_on_an_answer_is_a_form_error_and_no_fetch(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
    caplog: pytest.LogCaptureFixture,
    error: CloudApiError,
) -> None:
    """Not a lapsed picture: one sign-in spent, the cause logged, back to the e-mail form.

    A refused extra-country scope is raised before anything is sent, so showing a new
    picture for it would ask for answers that can never go through.
    """
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)
    logins = fake.cloud.calls.count("login")
    fake.answer_errors.append(error)

    with caplog.at_level(logging.WARNING):
        result = await _answer(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}
    assert fake.fetches == 0
    assert fake.cloud.calls.count("login") == logins + 1
    assert ("close", 0) in client_events
    assert any(
        r.levelno == logging.WARNING
        and r.name.startswith("custom_components.eufy_home_security")
        and type(error).__name__ in r.getMessage()
        for r in caplog.records
    )


async def test_a_lapsed_picture_whose_new_fetch_fails_keeps_the_form(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)
    fake.answer_errors.append(CloudApiError(463, "need exchanged key"))
    fake.fetch_errors.append(CommunicationError("down"))

    result = await _answer(hass, result)
    _assert_picture_form(result, picture(1), {"base": "cannot_connect"})
    assert ("close", 0) not in client_events

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (LoginLimitedError(retry_after=60), "login_limited"),
        (RateLimitedError(retry_after=60), "login_limited"),
        (AuthenticationError("rejected"), "invalid_auth"),
        (CommunicationError("down"), "cannot_connect"),
        (LoginChallengeError("puzzle"), "login_challenge"),
    ],
)
async def test_a_failed_answer_returns_to_the_sign_in_form_and_closes_the_client(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
    error: EufySecurityError,
    key: str,
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)
    fake.answer_errors.append(error)

    result = await _answer(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": key}
    assert ("close", 0) in client_events
    assert fake.fetches == 0
    assert hass.config_entries.async_entries(DOMAIN) == []
    cache = await _cached(hass)
    assert cache.password is None
    assert not cache.section("cloud")


async def test_a_captcha_then_a_code(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    fake.code_after = True
    result = await _add(hass)

    result = await _answer(hass, result)
    assert result["step_id"] == "verify_code"
    assert result["errors"] == {}

    result = await _submit(hass, result, {"verify_code": CODE})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake.answers == [("cap-1", ANSWER)]
    assert fake.codes == [CODE]
    assert len(built_clients) == 2

    await _unload_all(hass)


async def test_a_cloud_error_on_a_code_answer_fetches_no_picture(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
) -> None:
    """Even a re-key code: a code answer has no picture to replace."""
    fake = captcha(monkeypatch, fake_cloud)
    fake.code_first = True
    result = await _add(hass)
    assert result["step_id"] == "verify_code"
    fake.code_errors.append(CloudApiError(463, "need exchanged key"))

    result = await _submit(hass, result, {"verify_code": CODE})
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}
    assert fake.fetches == 0
    assert ("close", 0) in client_events


async def test_a_captcha_from_the_device_list_after_an_answer_shows_its_picture(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
) -> None:
    """The device list signs in to a further region, which asks: no error, client kept,
    and the next answer adds the account."""
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)
    real_discover = EufySecurity.async_discover
    asked: list[bool] = []

    async def discover(self: EufySecurity, *args: Any, **kwargs: Any) -> Any:
        if not asked:
            asked.append(True)
            raise fake._challenge(int(cloud_const.CloudCode.LOGIN_NEED_CAPTCHA))
        return await real_discover(self, *args, **kwargs)

    monkeypatch.setattr(EufySecurity, "async_discover", discover)

    result = await _answer(hass, result)
    _assert_picture_form(result, picture(2), {})
    assert ("close", 0) not in client_events

    result = await _answer(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(built_clients) == 2

    await _unload_all(hass)


async def test_a_code_then_a_captcha(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    fake.code_first = True
    result = await _add(hass)
    assert result["step_id"] == "verify_code"

    result = await _submit(hass, result, {"verify_code": CODE})
    _assert_picture_form(result, picture(1), {})

    result = await _answer(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake.codes == [CODE]
    assert fake.answers == [("cap-1", ANSWER)]
    assert len(built_clients) == 2

    await _unload_all(hass)


async def test_a_flow_left_at_the_captcha_step_closes_the_client_and_forgets_the_account(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
) -> None:
    """The second region asks, after a picture fetch: the first region's session, the
    password and the fetched picture's context are in the store when the dialog closes."""
    fake = captcha(monkeypatch, fake_cloud, "login@us")
    result = await _add(hass)
    result = await _new_picture(hass, result)
    assert fake.fetches == 1

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()

    assert ("close", 0) in client_events
    cache = await _cached(hass)
    assert cache.password is None
    assert not cache.section("cloud")
    assert hass.config_entries.async_entries(DOMAIN) == []


@pytest.mark.parametrize("answered", ["rekey", "signed_in"])
async def test_a_dialog_closed_while_eufy_answers_fetches_nothing_and_stays_forgotten(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
    answered: str,
) -> None:
    """The client is closed after the answer, not beside it; no picture is fetched and no
    device list read for a dialog that is gone, and the store stays forgotten."""
    fake = captcha(monkeypatch, fake_cloud)
    result = await _add(hass)
    fake.gate = asyncio.Event()
    if answered == "rekey":
        fake.answer_errors.append(CloudApiError(463, "need exchanged key"))
    task = asyncio.ensure_future(
        hass.config_entries.flow.async_configure(result["flow_id"], {"captcha_answer": ANSWER})
    )
    await fake.waiting.wait()

    try:
        hass.config_entries.flow.async_abort(result["flow_id"])
        for _ in range(5):
            await asyncio.sleep(0)
        assert ("close", 0) not in client_events
        calls = len(fake_cloud.calls)
    finally:
        fake.gate.set()
    with pytest.raises(UnknownFlow):
        await task
    await hass.async_block_till_done()

    assert fake.fetches == 0
    assert "devices" not in fake_cloud.calls[calls:]
    assert client_events.count(("close", 0)) == 1
    cache = await _cached(hass)
    assert cache.password is None
    assert not cache.section("cloud")
    assert hass.config_entries.async_entries(DOMAIN) == []


@pytest.mark.parametrize("answered", ["rekey", "signed_in"])
async def test_a_reauth_closed_while_eufy_answers_sets_the_entry_up_after_it(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    client_events: list[tuple[Any, ...]],
    answered: str,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)
    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, result, {CONF_PASSWORD: NEW_PASSWORD})
    flow_client = len(built_clients) - 1
    fake.gate = asyncio.Event()
    if answered == "rekey":
        fake.answer_errors.append(CloudApiError(463, "need exchanged key"))
    task = asyncio.ensure_future(
        hass.config_entries.flow.async_configure(result["flow_id"], {"captcha_answer": ANSWER})
    )
    await fake.waiting.wait()

    try:
        hass.config_entries.flow.async_abort(result["flow_id"])
        for _ in range(5):
            await asyncio.sleep(0)
        assert ("close", flow_client) not in client_events
        assert _state(entry) is ConfigEntryState.NOT_LOADED
    finally:
        fake.gate.set()
    with pytest.raises(UnknownFlow):
        await task
    await hass.async_block_till_done()

    assert fake.fetches == 0
    assert client_events.count(("close", flow_client)) == 1
    assert entry.state is ConfigEntryState.LOADED
    cache = await _cached(hass)
    assert cache.password == (NEW_PASSWORD if answered == "signed_in" else SYNTHETIC.password)

    await _unload_all(hass)


@pytest.mark.parametrize(
    "image",
    [
        "",
        "https://example.com/captcha.png",
        "data:image/svg+xml;base64,PHN2Zz4=",
        "data:text/html;base64,PGI+",
        "data:image/png;base64,",
        "data:image/png;base64,  \r\n",
        "data:image/png;base64,iVBORw0=)![x](https://example.com/x",
        "data:image/png;base64,iVBORw0_-",
        "DATA:image/png;base64,iVBORw0=",
    ],
)
async def test_a_picture_that_is_no_image_data_uri_is_not_shown(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    image: str,
) -> None:
    """The form is the same but for the text: no picture placeholder at all."""
    fake = captcha(monkeypatch, fake_cloud)
    fake.images.append(image)

    result = await _add(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "captcha_no_picture"
    assert result["errors"] == {}
    assert not result.get("description_placeholders")

    result = await _new_picture(hass, result)
    _assert_picture_form(result, picture(2), {})

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.parametrize("separator", ["\r\n", "\n", " "])
async def test_a_picture_with_line_breaks_is_shown_without_them(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    separator: str,
) -> None:
    """Base64 wrapped at 76 columns, as Java encoders write it, decodes the same."""
    body = "iVBORw0KGgo" * 20
    wrapped = separator.join(body[i : i + 76] for i in range(0, len(body), 76))
    fake = captcha(monkeypatch, fake_cloud)
    fake.images.append(f" data:image/png;base64,{wrapped}{separator}")

    result = await _add(hass)
    _assert_picture_form(result, f"data:image/png;base64,{body}", {})

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("image", "shape"),
    [
        (
            "data:text/html;base64,PGI+SECRETBODYxyz",
            "prefix data:text/html;base64, whitespace False, outside base64 False",
        ),
        ("https://example.com/SECRETBODY.png", "prefix none, whitespace False"),
        ("data:image/png;base64,SECRET BODY%%", "whitespace True, outside base64 True"),
        ("<img src=x onerror=SECRETBODY>,x", "prefix other, whitespace True"),
    ],
)
async def test_a_refused_picture_logs_its_shape_and_never_its_content(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    caplog: pytest.LogCaptureFixture,
    image: str,
    shape: str,
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    fake.images.append(image)

    with caplog.at_level(logging.DEBUG, logger="custom_components.eufy_home_security"):
        result = await _add(hass)
    assert result["step_id"] == "captcha_no_picture"

    lines = [
        r.getMessage()
        for r in caplog.records
        if r.name.startswith("custom_components.eufy_home_security") and "picture" in r.getMessage()
    ]
    assert len(lines) == 1, lines
    assert f"{len(image)} chars" in lines[0]
    assert shape in lines[0]
    assert "SECRET" not in caplog.text

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.parametrize("kind", ["png", "jpeg", "gif"])
async def test_each_image_type_eufy_may_send_is_shown(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    kind: str,
) -> None:
    image = f"data:image/{kind};base64,R0lGODlh+/9="
    fake = captcha(monkeypatch, fake_cloud)
    fake.images.append(image)

    result = await _add(hass)
    _assert_picture_form(result, image, {})

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()


async def test_the_captcha_step_answers_from_the_no_picture_form_too(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    fake.images.append("https://example.com/captcha.png")
    result = await _add(hass)
    assert result["step_id"] == "captcha_no_picture"

    result = await _answer(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake.answers == [("cap-1", ANSWER)]

    await _unload_all(hass)


async def test_no_answer_password_or_picture_reaches_the_log(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = captcha(monkeypatch, fake_cloud)
    with caplog.at_level(logging.DEBUG):
        result = await _add(hass)
        result = await _answer(hass, result, WRONG)
        result = await _new_picture(hass, result)
        result = await _answer(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake.answers == [("cap-1", WRONG), ("cap-3", ANSWER)]

    # Not vacuous: the flow and the library logged the sign-ins.
    assert any(r.name.startswith("custom_components.eufy_home_security") for r in caplog.records)
    assert any(r.name.startswith("eufy_home_security") for r in caplog.records)
    for secret in (ANSWER, WRONG, SYNTHETIC.password, PICTURE_BODY):
        assert secret not in caplog.text

    await _unload_all(hass)


# ── reauth and reconfigure ───────────────────────────────────────────────────


async def test_reauth_with_a_typed_password_answers_the_captcha_with_the_entry_down(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    client_events: list[tuple[Any, ...]],
) -> None:
    """The typed password is checked by the answer itself (``async_reauthenticate``).

    The warm store already counts one sign-in, so the budget leaves two: the password
    and one answer.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)

    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, result, {CONF_PASSWORD: NEW_PASSWORD})
    _assert_picture_form(result, picture(1), {})
    assert "name" in result["description_placeholders"]
    assert _state(entry) is ConfigEntryState.NOT_LOADED
    flow_client = len(built_clients) - 1
    assert ("close", flow_client) not in client_events

    result = await _answer(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert fake.answers == [("cap-1", ANSWER)]
    answered = _answered(client_events, "reauthenticate")
    assert answered == [("reauthenticate", flow_client, "cap-1", ANSWER)]
    assert _answered(client_events) == []
    assert client_events.index(("close", flow_client)) > client_events.index(answered[-1])
    assert ("discover", flow_client) not in client_events  # the entry's setup lists devices
    cache = await _cached(hass)
    assert cache.password == NEW_PASSWORD

    await _unload_all(hass)


async def test_reconfigure_with_the_saved_password_answers_the_captcha(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    client_events: list[tuple[Any, ...]],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)

    result = await entry.start_reconfigure_flow(hass)
    result = await _submit(hass, result, {})
    _assert_picture_form(result, picture(1), {})
    flow_client = len(built_clients) - 1

    result = await _answer(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.state is ConfigEntryState.LOADED
    assert fake.answers == [("cap-1", ANSWER)]
    assert _answered(client_events) == [("login", flow_client, "cap-1", ANSWER)]
    assert ("discover", flow_client) not in client_events
    cache = await _cached(hass)
    assert cache.password == SYNTHETIC.password

    await _unload_all(hass)


async def test_reauth_fetches_another_picture_with_the_entry_down(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)
    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, result, {CONF_PASSWORD: NEW_PASSWORD})

    result = await _new_picture(hass, result)
    _assert_picture_form(result, picture(2), {})
    assert fake.fetches == 1
    assert _state(entry) is ConfigEntryState.NOT_LOADED

    result = await _answer(hass, result)
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    await _unload_all(hass)


async def test_reconfigure_after_a_lapsed_picture_fetches_a_new_one(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)
    result = await entry.start_reconfigure_flow(hass)
    result = await _submit(hass, result, {})
    fake.answer_errors.append(CloudApiError(463, "need exchanged key"))

    result = await _answer(hass, result)
    _assert_picture_form(result, picture(2), {"base": "captcha_expired"})
    assert fake.fetches == 1
    assert _state(entry) is ConfigEntryState.NOT_LOADED

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    await _unload_all(hass)


async def test_a_login_limit_after_a_reauth_answer_returns_to_the_password_form(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    client_events: list[tuple[Any, ...]],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)
    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, result, {CONF_PASSWORD: NEW_PASSWORD})
    flow_client = len(built_clients) - 1
    fake.answer_errors.append(LoginLimitedError(retry_after=60))

    result = await _answer(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "login_limited"}
    assert ("close", flow_client) in client_events
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    cache = await _cached(hass)
    assert cache.password == SYNTHETIC.password

    await _unload_all(hass)


async def test_a_reauth_code_answer_can_meet_a_captcha(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)
    fake.code_first = True
    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, result, {CONF_PASSWORD: NEW_PASSWORD})
    assert result["step_id"] == "verify_code"

    assert SYNTHETIC.email not in str(result["description_placeholders"])

    result = await _submit(hass, result, {"verify_code": CODE})
    _assert_picture_form(result, picture(1), {})
    assert fake.codes == [CODE]
    assert _state(entry) is ConfigEntryState.NOT_LOADED

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    await _unload_all(hass)


async def test_a_reauth_left_at_the_captcha_step_sets_the_entry_up_again(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    client_events: list[tuple[Any, ...]],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    captcha(monkeypatch, fake_cloud)
    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, result, {CONF_PASSWORD: NEW_PASSWORD})
    assert result["step_id"] == "captcha"
    flow_client = len(built_clients) - 1

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()

    assert ("close", flow_client) in client_events
    assert entry.state is ConfigEntryState.LOADED
    cache = await _cached(hass)
    assert cache.password == SYNTHETIC.password  # the unchecked new password is not kept

    await _unload_all(hass)


@pytest.mark.parametrize("user_input", [{"captcha_answer": ANSWER}, {"new_captcha": True}])
async def test_an_entry_set_up_meanwhile_gets_no_answer_and_no_fetch_beside_it(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    client_events: list[tuple[Any, ...]],
    user_input: dict[str, Any],
) -> None:
    """The held client never runs beside the entry's own: back to the password form."""
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)
    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, result, {CONF_PASSWORD: NEW_PASSWORD})
    assert result["step_id"] == "captcha"
    flow_client = len(built_clients) - 1
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await _submit(hass, result, user_input)
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}
    assert fake.answers == []
    assert fake.fetches == 0
    assert ("close", flow_client) in client_events

    await _unload_all(hass)


@pytest.mark.parametrize("closed", [True, False], ids=["closed", "kept"])
@pytest.mark.parametrize("code_first", [False, True], ids=["captcha", "code"])
async def test_an_answer_waiting_for_the_entry_lock_is_not_sent_for_a_closed_dialog(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    client_events: list[tuple[Any, ...]],
    caplog: pytest.LogCaptureFixture,
    code_first: bool,
    closed: bool,
) -> None:
    """The entry sets up or unloads while the answer is submitted, so the step waits for
    its lock. A dialog closed meanwhile has its client closed then: the answer is never
    sent. A dialog kept open sends it once the lock frees."""
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)
    fake.code_first = code_first
    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, result, {CONF_PASSWORD: NEW_PASSWORD})
    step = "verify_code" if code_first else "captcha"
    assert result["step_id"] == step
    flow_client = len(built_clients) - 1
    answer = {"verify_code": CODE} if code_first else {"captcha_answer": ANSWER}

    await entry.setup_lock.acquire()
    try:
        task = asyncio.ensure_future(
            hass.config_entries.flow.async_configure(result["flow_id"], answer)
        )
        for _ in range(10):
            await asyncio.sleep(0)
        assert not task.done()
        if closed:
            hass.config_entries.flow.async_abort(result["flow_id"])
            for _ in range(5):
                await asyncio.sleep(0)
            assert ("close", flow_client) in client_events
    finally:
        entry.setup_lock.release()

    answered = ("reauthenticate", flow_client)
    if closed:
        with caplog.at_level(logging.WARNING), pytest.raises(UnknownFlow):
            await task
        await hass.async_block_till_done()
        assert [
            e for e in client_events if e[:2] == answered and e != (*answered, None, None)
        ] == []
        assert fake.answers == []
        assert fake.codes == []
        assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []
    else:
        result = await task
        await hass.async_block_till_done()
        if code_first:
            assert result["step_id"] == "captcha"  # the code was taken; the captcha follows
            assert fake.codes == [CODE]
            hass.config_entries.flow.async_abort(result["flow_id"])
            await hass.async_block_till_done()
        else:
            assert result["reason"] == "reauth_successful"
            assert fake.answers == [("cap-1", ANSWER)]
    assert entry.state is ConfigEntryState.LOADED

    await _unload_all(hass)


@pytest.mark.parametrize("code_first", [False, True], ids=["captcha", "code"])
async def test_removing_the_entry_at_a_reauth_challenge_closes_the_client(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    client_events: list[tuple[Any, ...]],
    caplog: pytest.LogCaptureFixture,
    code_first: bool,
) -> None:
    """Home Assistant removes the entry, then aborts its reauth flow: the flow's client
    is closed with no error, and nothing is set up for the removed entry."""
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)
    fake.code_first = code_first
    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, result, {CONF_PASSWORD: NEW_PASSWORD})
    assert result["step_id"] == ("verify_code" if code_first else "captcha")
    flow_client = len(built_clients) - 1
    built = len(built_clients)

    with caplog.at_level(logging.WARNING):
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()

    assert ("close", flow_client) in client_events
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []
    assert hass.config_entries.flow.async_progress() == []
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert len(built_clients) == built


async def _held_by(hass: HomeAssistant, entry: MockConfigEntry, source: str) -> Any:
    """The entry's re-authentication or Reconfigure, up to eufy's challenge."""
    if source == "reauth":
        result = await entry.start_reauth_flow(hass)
    else:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
        )
    return await _submit(hass, result, {CONF_PASSWORD: NEW_PASSWORD})


def _errors_logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What was logged at ERROR, a finished task's unread exception included."""
    gc.collect()
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


async def _assert_forgotten(hass: HomeAssistant) -> None:
    """No secret is left in the account store; the sign-in record is."""
    stored = await runtime.cache_store(hass, SYNTHETIC.email).async_load()
    assert stored is not None
    assert not {"password", "devices", "stations"} & set(stored)
    assert "sessions" not in stored.get("cloud", {})
    assert {"openudid", "throttle"} <= set(stored)


@pytest.mark.parametrize("code_first", [False, True], ids=["captcha", "code"])
@pytest.mark.parametrize("source", ["reauth", "reconfigure"])
async def test_an_entry_removed_at_a_challenge_leaves_no_secret(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
    source: str,
    code_first: bool,
) -> None:
    """The held client's close saves the store after the removal forgot it; Home Assistant
    ends a re-authentication itself, a Reconfigure dialog only when the user closes it."""
    entry = await set_up_warm(hass, seed_warm_cache)
    captcha(monkeypatch, fake_cloud).code_first = code_first
    result = await _held_by(hass, entry, source)
    assert result["step_id"] == ("verify_code" if code_first else "captcha")

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    if source == "reconfigure":
        hass.config_entries.flow.async_abort(result["flow_id"])
        await hass.async_block_till_done()

    assert hass.config_entries.flow.async_progress() == []
    await _assert_forgotten(hass)
    assert _errors_logged(caplog) == []


async def test_a_dialog_closed_once_its_entry_is_set_up_again_leaves_the_entry_alone(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    captcha(monkeypatch, fake_cloud)
    result = await _held_by(hass, entry, "reauth")
    assert await hass.config_entries.async_setup(entry.entry_id)
    built = len(built_clients)

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()

    assert _state(entry) is ConfigEntryState.LOADED
    assert len(built_clients) == built
    assert _errors_logged(caplog) == []
    await _unload_all(hass)


@pytest.mark.parametrize("closed", [False, True], ids=["open", "closed"])
@pytest.mark.parametrize("answered", ["signed_in", "refused"])
@pytest.mark.parametrize("source", ["reauth", "reconfigure"])
async def test_an_entry_removed_while_eufy_answers_leaves_no_secret_and_no_client(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
    source: str,
    answered: str,
    closed: bool,
) -> None:
    """The removal waits for the answer's lock: nothing is set up for the entry after it,
    also when the dialog was closed meanwhile."""
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)
    result = await _held_by(hass, entry, source)
    built = len(built_clients)
    real_reload = hass.config_entries.async_reload

    async def reload(entry_id: str) -> bool:
        # Home Assistant's reload of an entry removed while it waits for the lock.
        with contextlib.suppress(UnknownEntry):
            return await real_reload(entry_id)
        return False

    monkeypatch.setattr(hass.config_entries, "async_reload", reload)
    fake.gate = asyncio.Event()
    if answered == "refused":
        fake.answer_errors.append(CommunicationError("down"))
    answer = asyncio.ensure_future(
        hass.config_entries.flow.async_configure(result["flow_id"], {"captcha_answer": ANSWER})
    )
    await fake.waiting.wait()

    removal = asyncio.ensure_future(hass.config_entries.async_remove(entry.entry_id))
    await asyncio.sleep(0)
    if closed:
        hass.config_entries.flow.async_abort(result["flow_id"])
    fake.gate.set()
    await asyncio.gather(answer, return_exceptions=True)
    await removal
    await hass.async_block_till_done()

    assert len(built_clients) == built
    assert hass.config_entries.async_entries(DOMAIN) == []
    await _assert_forgotten(hass)
    assert _errors_logged(caplog) == []


@pytest.mark.parametrize("added", ["entry", "challenge", "refused", "refused_at_once"])
async def test_a_late_close_leaves_the_store_of_an_account_added_again(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    added: str,
) -> None:
    """A Reconfigure dialog of the removed entry closes once the account is added again:
    the new entry's store, or that of a sign-in still open, is not forgotten. A new sign-in
    eufy refused uses none, so nothing is left of the account."""
    monkeypatch.setattr(cloud_const, "LOGIN_BUDGET", 9)
    entry = await set_up_warm(hass, seed_warm_cache)
    fake = captcha(monkeypatch, fake_cloud)
    held = await _held_by(hass, entry, "reconfigure")
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    if added == "refused_at_once":
        fake.login_errors.append(CommunicationError("down"))
    result = await _add(hass)
    assert result["step_id"] == ("user" if added == "refused_at_once" else "captcha")
    if added == "refused":
        fake.answer_errors.append(CommunicationError("down"))
    if added in ("entry", "refused"):
        result = await _answer(hass, result)
    if added == "entry":
        assert result["type"] is FlowResultType.CREATE_ENTRY

    hass.config_entries.flow.async_abort(held["flow_id"])
    await hass.async_block_till_done()

    if added.startswith("refused"):
        assert result["step_id"] == "user"
        await _assert_forgotten(hass)
        return
    assert (await _cached(hass)).password is not None
    if added == "challenge":
        hass.config_entries.flow.async_abort(result["flow_id"])
        await hass.async_block_till_done()
        await _assert_forgotten(hass)
    await _unload_all(hass)


@pytest.mark.parametrize("added", [False, True], ids=["removed", "added_again"])
async def test_an_entrys_own_client_that_closes_after_the_removal_leaves_no_secret(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    added: bool,
) -> None:
    """Home Assistant gives an unload ten seconds and then removes the entry beside it."""
    entry = await set_up_warm(hass, seed_warm_cache)
    release = asyncio.Event()
    real_close = EufySecurity.async_close
    first = built_clients[0]

    async def close(self: EufySecurity) -> None:
        if self is first:
            await release.wait()
        await real_close(self)

    async def unload_without_waiting(self: ConfigEntry, hass: HomeAssistant) -> None:
        while self._on_unload:
            if job := self._on_unload.pop()():
                hass.async_create_task(job)

    monkeypatch.setattr(EufySecurity, "async_close", close)
    with monkeypatch.context() as patched:
        patched.setattr(ConfigEntry, "_async_process_on_unload", unload_without_waiting)
        await hass.config_entries.async_remove(entry.entry_id)
    await _assert_forgotten(hass)
    if added:
        assert (await _add(hass))["type"] is FlowResultType.CREATE_ENTRY

    release.set()
    await hass.async_block_till_done()

    if added:
        assert (await _cached(hass)).password == SYNTHETIC.password
    else:
        await _assert_forgotten(hass)
    await _unload_all(hass)


def _hold_first_sign_in(
    monkeypatch: pytest.MonkeyPatch, method: str
) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold each ``method`` sign-in at eufy: the event set once it waits, and its release."""
    waiting, release = asyncio.Event(), asyncio.Event()
    real = getattr(EufySecurity, method)

    async def held(self: EufySecurity, *args: Any, **kwargs: Any) -> Any:
        waiting.set()
        await release.wait()
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(EufySecurity, method, held)
    return waiting, release


@pytest.mark.parametrize("asked", [False, True], ids=["signed_in", "captcha"])
async def test_an_add_dialog_closed_during_its_first_sign_in_leaves_no_secret_and_no_client(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
    asked: bool,
) -> None:
    if asked:
        captcha(monkeypatch, fake_cloud)
    waiting, release = _hold_first_sign_in(monkeypatch, "async_login")
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    submit = asyncio.ensure_future(
        hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_EMAIL: SYNTHETIC.email, CONF_PASSWORD: SYNTHETIC.password}
        )
    )
    await waiting.wait()

    hass.config_entries.flow.async_abort(flow["flow_id"])
    release.set()
    with pytest.raises(UnknownFlow):
        await submit
    await hass.async_block_till_done()

    assert client_events.count(("close", 0)) == 1
    assert len(built_clients) == 1
    await _assert_forgotten(hass)


async def test_a_reconfigure_dialog_closed_during_its_first_sign_in_brings_the_entry_back(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    client_events: list[tuple[Any, ...]],
    seed_warm_cache: Callable[..., None],
) -> None:
    """eufy asks for a captcha nobody can answer any more."""
    entry = await set_up_warm(hass, seed_warm_cache)
    captcha(monkeypatch, fake_cloud)
    waiting, release = _hold_first_sign_in(monkeypatch, "async_reauthenticate")
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    submit = asyncio.ensure_future(
        hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_PASSWORD: NEW_PASSWORD})
    )
    await waiting.wait()

    hass.config_entries.flow.async_abort(flow["flow_id"])
    release.set()
    with pytest.raises(UnknownFlow):
        await submit
    await hass.async_block_till_done()

    assert ("close", 1) in client_events
    assert _state(entry) is ConfigEntryState.LOADED
    await _unload_all(hass)


async def test_a_disabled_entry_keeps_its_account_store(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Its client closes with the entry disabled, and enabling it needs no sign-in."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert (await _cached(hass)).password is not None

    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()
    assert _state(entry) is ConfigEntryState.LOADED
    await _unload_all(hass)


async def test_the_captcha_step_reached_without_a_challenge_goes_to_the_first_step(
    hass: HomeAssistant, fake_cloud: FakeCloud, built_clients: list[EufySecurity]
) -> None:
    from custom_components.eufy_home_security.config_flow import EufyHomeSecurityConfigFlow

    flow = EufyHomeSecurityConfigFlow()
    flow.hass = hass
    flow.context = {"source": SOURCE_USER}
    for step in (flow.async_step_captcha, flow.async_step_captcha_no_picture):
        result = await step({"captcha_answer": ANSWER})
        assert result["step_id"] == "user"
    assert built_clients == []
