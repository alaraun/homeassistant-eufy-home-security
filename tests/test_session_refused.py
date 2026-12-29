"""A session eufy refuses right after it accepted the sign-in: nothing signs in again by
itself, the entry runs on from its cache, and the setup form repeats only the device list."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import (
    add_entry,
    advance_to_poll,
    cloud_calls,
    set_up_warm,
    setup_entry,
    wait_until,
)
from eufy_home_security import (
    AuthenticationError,
    CommunicationError,
    EufySecurity,
    LoginChallengeError,
    LoginNeed,
    LoginVerificationError,
    SessionCache,
    SessionRejectedError,
)
from eufy_home_security.cloud import const as cloud_const
from eufy_home_security.testing import SYNTHETIC, FakeCloud
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_USER,
    ConfigEntry,
    ConfigEntryState,
)
from homeassistant.const import CONF_COUNTRY, CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.eufy_home_security import errors, homebase, runtime
from custom_components.eufy_home_security.const import (
    DOMAIN,
    EXC_AUTH_FAILED,
    EXC_CACHE_UNAVAILABLE,
)

_COMPONENT = Path(__file__).resolve().parent.parent / "custom_components" / DOMAIN
_CODE = "123456"


class Refusing:
    """A cloud that accepts every sign-in and, while ``on``, refuses each device list."""

    def __init__(self, cloud: FakeCloud) -> None:
        self.cloud = cloud
        self.on = True
        self.error: Exception | None = None
        self.two_step = False
        self.gate: asyncio.Event | None = None
        self._real = cloud._answer

    async def answer(self, path: str, payload: Any) -> Any:
        if path == cloud_const.SEND_VERIFY_CODE_PATH:
            self.cloud.calls.append("send_code")
            return None
        if path == cloud_const.DEVICES_PATH and self.gate is not None:
            await self.gate.wait()
        if path == cloud_const.DEVICES_PATH and self.on:
            if self.error is not None:
                self.cloud.calls.append("devices")
                raise self.error
            self.cloud.call_errors = [FakeCloud.refusal(401, 401, "gtoken not equal userid error")]
        result = await self._real(path, payload)
        if self.two_step and path == cloud_const.LOGIN_PATH and not payload.get("verify_code"):
            return {**result, "fa_info": {"info": "use verify code for 2fa", "step": 26052}}
        return result

    @property
    def logins(self) -> int:
        return sum(call.partition("@")[0] == "login" for call in self.cloud.calls)

    @property
    def lists(self) -> int:
        return cloud_calls(self.cloud).count("devices")


@pytest.fixture
def refusing(monkeypatch: pytest.MonkeyPatch, fake_cloud: FakeCloud) -> Refusing:
    fake = Refusing(fake_cloud)
    monkeypatch.setattr(fake_cloud, "_answer", fake.answer)
    return fake


@pytest.fixture
def closed(monkeypatch: pytest.MonkeyPatch, built_clients: list[EufySecurity]) -> list[int]:
    """The index of each built client as it closes."""
    done: list[int] = []
    real = EufySecurity.async_close

    async def close(self: EufySecurity) -> None:
        done.append(next(i for i, built in enumerate(built_clients) if built is self))
        await real(self)

    monkeypatch.setattr(EufySecurity, "async_close", close)
    return done


async def _cached(hass: HomeAssistant) -> SessionCache:
    cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
    await cache.async_load()
    return cache


async def _forget_session(hass: HomeAssistant, *, devices: bool = False) -> None:
    """Drop the cached session, so a sign-in is due; with ``devices`` the device list too."""
    cache = await _cached(hass)
    cloud = cache.section("cloud")
    for section in cache.cloud_sessions().values():
        section.clear()
    if devices:
        cloud.clear()
        cache.section("devices").clear()
    await cache.async_save()


def _reauth_flows(hass: HomeAssistant) -> list[Any]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"].get("source") == SOURCE_REAUTH
    ]


def _state(entry: ConfigEntry[Any]) -> ConfigEntryState:
    """The entry's state, read through a call so mypy does not keep an earlier narrowing."""
    return entry.state


async def _card_opened(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    await homebase._async_refresh_cloud_copy(hass, entry)


async def _button_pressed(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.eufy_account_refresh_device_list"},
            blocking=True,
        )
    assert raised.value.translation_key == "device_list_refresh_failed"


# ── a loaded entry ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("client_options", [{"cloud_state_refresh": 0.05}])
async def test_a_refused_session_signs_in_once_over_every_refresh_and_a_reload(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A session that worked is refused: the library signs in once and eufy refuses that
    session too. The timed refresh, the session check, the card, the button and a reload
    then send no sign-in, open no dialog and no repair, and the entry stays loaded."""
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")
    entry = await set_up_warm(hass, seed_warm_cache)
    await wait_until(lambda: refusing.lists >= 6)
    assert refusing.logins == 1

    async def check(step: str) -> None:
        await hass.async_block_till_done()
        assert refusing.logins == 1, step
        assert _reauth_flows(hass) == [], step
        assert not ir.async_get(hass).issues, step
        assert entry.state is ConfigEntryState.LOADED, step

    await check("timed refresh")
    await advance_to_poll(hass, 61)
    await check("session check")
    assert "Session probe: failed (SessionRejectedError), routed" in caplog.text
    await _card_opened(hass, entry)
    await check("card")
    await _button_pressed(hass, entry)
    await check("button")
    assert await hass.config_entries.async_reload(entry.entry_id)
    lists = refusing.lists
    await wait_until(lambda: refusing.lists >= lists + 3)
    await check("reload")

    refusing.on = False
    await built_clients[-1].async_probe_cloud_session()
    assert (await built_clients[-1].async_cloud_status()).login_need is LoginNeed.NONE
    await check("accepted again")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_plain_authentication_error_still_starts_reauth(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)

    errors.route_cloud_error(hass, entry, SessionRejectedError("refused", code=401))
    await hass.async_block_till_done()
    assert _reauth_flows(hass) == []

    errors.route_cloud_error(hass, entry, AuthenticationError("rejected"))
    await hass.async_block_till_done()
    assert len(_reauth_flows(hass)) == 1

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("client_options", [{"cloud_state_refresh": 9999}])
async def test_a_running_account_whose_sign_in_eufy_refuses_asks_the_user(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The session ended and the library's one sign-in is answered with HTTP 401: no
    session is left to run on with, as at setup."""
    entry = await set_up_warm(hass, seed_warm_cache)
    fake_cloud.call_errors = [FakeCloud.refusal(401, 401, "ended")]
    fake_cloud.login_error = FakeCloud.refusal(401, 401, "refused")

    with pytest.raises(SessionRejectedError):
        await entry.runtime_data.eufy.async_probe_cloud_session()
    await hass.async_block_till_done()

    assert cloud_calls(fake_cloud).count("login") == 1
    assert len(_reauth_flows(hass)) == 1
    await _unload_all(hass)


@pytest.mark.parametrize(
    "error",
    [
        AuthenticationError("rejected"),
        LoginChallengeError("verify_code"),
        LoginVerificationError("refused"),
    ],
    ids=["password", "challenge", "code_answer"],
)
async def test_every_other_authentication_error_starts_reauth(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    error: AuthenticationError,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)

    errors.route_cloud_error(hass, entry, error)
    await hass.async_block_till_done()

    assert len(_reauth_flows(hass)) == 1
    await _unload_all(hass)


# ── setup ────────────────────────────────────────────────────────────────────


async def test_a_setup_without_a_device_list_retries_without_another_sign_in(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Nothing cached but the password: one sign-in per eufy region, then Home Assistant's
    retries ask for the device list once each on the kept session."""
    seed_warm_cache()
    await _forget_session(hass, devices=True)
    entry = add_entry(hass)

    assert not await setup_entry(hass, entry)
    assert _state(entry) is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == EXC_CACHE_UNAVAILABLE
    logins, lists = refusing.logins, refusing.lists
    assert (logins, lists) == (2, 1)

    # Home Assistant retries in a background task, which async_block_till_done leaves out.
    for retry in range(1, 5):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=200))
        expected = lists + retry
        await wait_until(lambda n=expected: refusing.lists == n)
        await wait_until(lambda: _state(entry) is ConfigEntryState.SETUP_RETRY)
    assert refusing.logins == logins
    assert _reauth_flows(hass) == []

    refusing.on = False
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=200))
    await wait_until(lambda: _state(entry) is ConfigEntryState.LOADED)
    assert refusing.logins == logins
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("devices", [False, True], ids=["listed", "nothing_cached"])
async def test_a_sign_in_eufy_answers_with_401_waits_for_the_user(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    devices: bool,
) -> None:
    """No session comes out of such a sign-in, so carrying on would sign in again at every
    retry or refresh: one sign-in, then the reauth dialog."""
    seed_warm_cache()
    await _forget_session(hass, devices=devices)
    fake_cloud.login_error = FakeCloud.refusal(401, 401, "refused")
    entry = add_entry(hass)

    assert not await setup_entry(hass, entry)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=1))
    await asyncio.sleep(0.1)  # a retry would run in a background task
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.error_reason_translation_key == EXC_AUTH_FAILED
    assert len(_reauth_flows(hass)) == 1
    assert cloud_calls(fake_cloud) == ["login"]


# ── adding an account ────────────────────────────────────────────────────────


_CREDENTIALS = {CONF_EMAIL: SYNTHETIC.email, CONF_PASSWORD: SYNTHETIC.password}


async def _submit(hass: HomeAssistant, result: Any, **changed: str) -> Any:
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**_CREDENTIALS, **changed}
    )
    await hass.async_block_till_done()
    return result


async def _open(hass: HomeAssistant) -> Any:
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})


async def _add(hass: HomeAssistant) -> Any:
    return await _submit(hass, await _open(hass))


def _assert_form(result: Any, error: str) -> None:
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    assert SYNTHETIC.password not in str(result["data_schema"].schema)


async def _assert_forgotten(hass: HomeAssistant) -> None:
    cache = await _cached(hass)
    assert cache.password is None
    assert not cache.cloud_sessions()
    assert hass.config_entries.async_entries(DOMAIN) == []


async def _unload_all(hass: HomeAssistant) -> None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_same_credentials_ask_only_for_the_devices_again(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    closed: list[int],
) -> None:
    result = await _add(hass)
    _assert_form(result, "session_rejected_kept")
    logins = refusing.logins
    assert closed == []

    result = await _submit(hass, result)
    _assert_form(result, "session_rejected_kept")
    assert (refusing.lists, refusing.logins, closed) == (2, logins, [])

    refusing.on = False
    result = await _submit(hass, result, **{CONF_EMAIL: f" {SYNTHETIC.email.upper()} "})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_EMAIL: SYNTHETIC.email}
    assert refusing.logins == logins
    assert len(built_clients) == 2  # the flow's one client, then the entry's
    assert closed == [0]
    assert (await _cached(hass)).password == SYNTHETIC.password

    await _unload_all(hass)


@pytest.mark.parametrize(
    "changed",
    [
        {CONF_PASSWORD: "synthetic-other-password"},
        {CONF_EMAIL: "other@example.com"},
        {CONF_COUNTRY: "DE"},
    ],
    ids=["password", "email", "country"],
)
async def test_changed_credentials_start_afresh(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    closed: list[int],
    changed: dict[str, str],
) -> None:
    """The held client is closed and its account forgotten before the new sign-in."""
    result = await _add(hass)
    logins = refusing.logins
    refusing.on = False

    result = await _submit(hass, result, **changed)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert refusing.logins > logins
    assert closed == [0, 1]
    assert len(built_clients) == 3
    cache = await _cached(hass)
    if CONF_EMAIL in changed:
        assert cache.password is None
    else:
        assert cache.password == changed.get(CONF_PASSWORD, SYNTHETIC.password)
    await _unload_all(hass)


async def test_an_empty_e_mail_sends_nothing_and_keeps_the_sign_in(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    closed: list[int],
) -> None:
    result = await _add(hass)
    calls = len(refusing.cloud.calls)

    result = await _submit(hass, result, **{CONF_EMAIL: " "})

    assert result["errors"] == {CONF_EMAIL: "invalid_email"}
    assert (len(refusing.cloud.calls), closed) == (calls, [])
    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()
    assert closed == [0]


async def test_closing_the_dialog_closes_the_client_and_forgets_the_account(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    closed: list[int],
) -> None:
    result = await _add(hass)
    flow: Any = hass.config_entries.flow._progress[result["flow_id"]]
    assert flow._new_password == SYNTHETIC.password

    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()

    assert closed == [0]
    assert flow._new_password is None
    await _assert_forgotten(hass)


@pytest.mark.parametrize(
    ("again", "accepted"),
    [(False, False), (True, False), (True, True)],
    ids=["first_submit", "second_submit", "second_submit_listed"],
)
async def test_a_dialog_closed_while_eufy_answers_leaves_no_client(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    closed: list[int],
    again: bool,
    accepted: bool,
) -> None:
    result = await (_add(hass) if again else _open(hass))
    refusing.gate = asyncio.Event()
    lists = refusing.lists
    submit = hass.async_create_task(
        hass.config_entries.flow.async_configure(result["flow_id"], _CREDENTIALS)
    )
    await asyncio.sleep(0.1)
    assert (closed, refusing.lists) == ([], lists)

    hass.config_entries.flow.async_abort(result["flow_id"])
    await asyncio.sleep(0.05)
    assert closed == []  # not beside the call that still runs
    refusing.on = not accepted
    refusing.gate.set()
    with pytest.raises(UnknownFlow):
        await submit
    await hass.async_block_till_done()

    assert closed == [0]
    assert len(built_clients) == 1
    await _assert_forgotten(hass)


async def test_a_dialog_closed_while_changed_credentials_forget_the_old_ones_signs_in_nowhere(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    refusing: Refusing,
    built_clients: list[EufySecurity],
) -> None:
    result = await _add(hass)
    logins = refusing.logins
    real = EufySecurity.async_close

    async def close(self: EufySecurity) -> None:
        hass.config_entries.flow.async_abort(result["flow_id"])
        await real(self)

    monkeypatch.setattr(EufySecurity, "async_close", close)

    with pytest.raises(UnknownFlow):
        await _submit(hass, result, **{CONF_PASSWORD: "synthetic-other-password"})
    await hass.async_block_till_done()

    assert refusing.logins == logins
    assert len(built_clients) == 1
    await _assert_forgotten(hass)


async def test_a_second_submit_while_the_list_is_asked_sends_nothing(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    closed: list[int],
) -> None:
    result = await _add(hass)
    logins = refusing.logins
    refusing.gate = asyncio.Event()
    first = hass.async_create_task(
        hass.config_entries.flow.async_configure(result["flow_id"], _CREDENTIALS)
    )
    await asyncio.sleep(0.05)

    second = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**_CREDENTIALS, CONF_PASSWORD: "synthetic-other-password"}
    )
    _assert_form(second, "session_rejected_kept")
    assert (refusing.logins, closed, len(built_clients)) == (logins, [], 1)

    refusing.on = False
    refusing.gate.set()
    assert (await first)["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert refusing.logins == logins
    await _unload_all(hass)


async def test_after_the_e_mailed_code_the_devices_are_asked_again_without_another_code(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    closed: list[int],
) -> None:
    refusing.two_step = True
    hass.config.country = "DE"
    refusing.cloud.country_regions = {"DE": "eu"}
    result = await _add(hass)
    assert result["step_id"] == "verify_code"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"verify_code": _CODE}
    )
    _assert_form(result, "session_rejected_kept")
    logins = refusing.logins
    refusing.on = False
    result = await _submit(hass, result)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert refusing.logins == logins == 2  # the password, then the code
    assert refusing.cloud.calls.count("send_code") == 1
    assert closed == [0]
    await _unload_all(hass)


async def test_an_outage_at_the_second_submit_keeps_the_sign_in(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    closed: list[int],
) -> None:
    result = await _add(hass)
    logins = refusing.logins

    refusing.error = CommunicationError("down")
    result = await _submit(hass, result)
    _assert_form(result, "cannot_connect")
    assert closed == []

    refusing.on = False
    result = await _submit(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert refusing.logins == logins
    await _unload_all(hass)


async def test_an_outage_right_after_the_code_forgets_the_account(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    closed: list[int],
) -> None:
    """Only a session eufy refused is kept, as for a sign-in without a code."""
    refusing.two_step = True
    result = await _add(hass)
    refusing.error = CommunicationError("down")

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"verify_code": _CODE}
    )
    while result["step_id"] == "verify_code":  # the second eufy region asks too
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"verify_code": _CODE}
        )

    _assert_form(result, "cannot_connect")
    assert closed == [0]
    await _assert_forgotten(hass)


async def test_a_session_another_client_ended_at_the_second_submit_is_not_kept(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    closed: list[int],
) -> None:
    result = await _add(hass)
    logins = refusing.logins

    refusing.on = False
    refusing.cloud.call_errors = [FakeCloud.refusal(401, 26084, "another client")]
    result = await _submit(hass, result)

    _assert_form(result, "session_replaced")
    assert closed == [0]
    assert refusing.logins == logins
    await _assert_forgotten(hass)


async def test_a_rejected_password_at_the_second_submit_ends_the_sign_in(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    closed: list[int],
) -> None:
    result = await _add(hass)

    refusing.error = AuthenticationError("rejected")
    result = await _submit(hass, result)

    _assert_form(result, "invalid_auth")
    assert closed == [0]
    flow: Any = hass.config_entries.flow._progress[result["flow_id"]]
    assert flow._new_password is None
    await _assert_forgotten(hass)


async def test_a_refused_sign_in_holds_no_client(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    closed: list[int],
) -> None:
    """eufy answers the sign-in itself with HTTP 401: there is no session to keep."""
    fake_cloud.login_error = FakeCloud.refusal(401, 401, "refused")

    result = await _add(hass)
    _assert_form(result, "session_rejected")
    assert closed == [0]
    await _assert_forgotten(hass)

    result = await _submit(hass, result)
    _assert_form(result, "session_rejected")
    assert cloud_calls(fake_cloud) == ["login", "login"]


# ── signing in again ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("source", ["reauth", "reconfigure"])
async def test_a_refused_sign_in_again_is_one_sign_in_and_the_entry_comes_back(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    closed: list[int],
    source: str,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    fake_cloud.login_error = FakeCloud.refusal(401, 401, "refused")
    start = entry.start_reauth_flow if source == "reauth" else entry.start_reconfigure_flow
    result = await start(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: SYNTHETIC.password}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "session_rejected"}
    assert cloud_calls(fake_cloud) == ["login"]
    assert closed == [0, 1]
    assert entry.state is ConfigEntryState.LOADED
    await _unload_all(hass)


@pytest.mark.parametrize("source", ["reauth", "reconfigure"])
async def test_a_session_refused_after_signing_in_again_signs_in_no_more(
    hass: HomeAssistant,
    refusing: Refusing,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    source: str,
) -> None:
    """The user's sign-in is the only one: the reloaded entry's calls keep its session."""
    entry = await set_up_warm(hass, seed_warm_cache)
    start = entry.start_reauth_flow if source == "reauth" else entry.start_reconfigure_flow
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: SYNTHETIC.password}
    )
    await hass.async_block_till_done()
    assert result["reason"] == f"{source}_successful"

    for _ in range(3):
        with pytest.raises(SessionRejectedError):
            await entry.runtime_data.eufy.async_refresh_cloud_state()
    await advance_to_poll(hass, 61)

    assert refusing.lists >= 4
    assert refusing.logins == 1
    assert _reauth_flows(hass) == []
    assert entry.state is ConfigEntryState.LOADED
    await _unload_all(hass)


# ── texts ────────────────────────────────────────────────────────────────────


async def test_a_picked_country_stays_with_the_kept_sign_in(
    hass: HomeAssistant, refusing: Refusing, built_clients: list[EufySecurity], closed: list[int]
) -> None:
    """Suggested again by the form, no change at the next submit, and the entry's option."""
    refusing.cloud.country_regions = {"DE": "eu"}
    result = await _submit(hass, await _open(hass), **{CONF_COUNTRY: "DE"})
    result = await _submit(hass, result, **{CONF_COUNTRY: "DE"})
    _assert_form(result, "session_rejected_kept")
    suggested = {
        str(key): (key.description or {}).get("suggested_value")
        for key in result["data_schema"].schema
    }
    assert (suggested[CONF_EMAIL], suggested[CONF_COUNTRY]) == (SYNTHETIC.email, "DE")

    refusing.on = False
    result = await _submit(hass, result, **{CONF_COUNTRY: "DE"})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {CONF_COUNTRY: "DE"}
    assert (refusing.logins, closed) == (1, [0])
    await _unload_all(hass)


async def test_forgetting_a_kept_sign_in_keeps_the_install_identity(
    hass: HomeAssistant, refusing: Refusing, built_clients: list[EufySecurity]
) -> None:
    """A new identity would look like a new device to eufy; the login budget stays too."""
    refusing.cloud.country_regions = {"DE": "eu"}
    hass.config.country = "DE"
    store = runtime.cache_store(hass, SYNTHETIC.email)
    result = await _add(hass)
    before = await store.async_load()

    result = await _submit(hass, result, password="synthetic-other-password")

    _assert_form(result, "session_rejected_kept")
    after = await store.async_load()
    assert before is not None
    assert after is not None
    assert after["openudid"] == before["openudid"]
    assert (await built_clients[-1].async_cloud_status()).logins_in_window == 2
    hass.config_entries.flow.async_abort(result["flow_id"])
    await hass.async_block_till_done()


async def test_a_code_asked_at_a_later_list_keeps_the_client(
    hass: HomeAssistant, refusing: Refusing, built_clients: list[EufySecurity], closed: list[int]
) -> None:
    """After the library's 6 h the list signs in once more, and eufy asks for a code."""
    refusing.cloud.country_regions = {"DE": "eu"}
    hass.config.country = "DE"
    result = await _add(hass)
    for identity in built_clients[0].cloud._identities.values():
        identity.untried_until = time.time() - 1
    refusing.two_step = True

    result = await _submit(hass, result)
    assert (result["step_id"], closed) == ("verify_code", [])
    refusing.on = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"verify_code": _CODE}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert refusing.logins == 3  # the first, the library's own after 6 h, the code
    assert closed == [0]
    await _unload_all(hass)


async def test_a_held_sign_in_never_shows_the_typed_password(
    hass: HomeAssistant, built_clients: list[EufySecurity]
) -> None:
    eufy: Any = object()
    pending = runtime.PendingVerification.for_challenge(
        eufy,
        LoginChallengeError("verify_code"),
        reauthenticate_with=SYNTHETIC.password,
        take_over=True,
    )
    assert SYNTHETIC.password not in repr(pending)
    assert (pending.reauthenticate_with, pending.take_over) == (SYNTHETIC.password, True)
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize("name", ["strings.json", "translations/en.json"])
def test_the_texts_say_what_the_next_submit_costs(name: str) -> None:
    texts = json.loads((_COMPONENT / name).read_text())["config"]["error"]
    for key in ("session_rejected", "session_rejected_kept"):
        for fact in ("new sign-in", "may send a new code", "twice", "debug log", "GitHub"):
            assert fact in texts[key], (key, fact)
    assert "each submit is a new sign-in" in texts["session_rejected"]
    assert cloud_const.UNTRIED_SESSION_SECONDS == 6 * 3600  # the hours the second text names
    for fact in (
        "eufy accepted the sign-in",
        "same email, password and country",
        "until 6 hours after that sign-in",
        "without a new sign-in",
        "closing the dialog",
    ):
        assert fact in texts["session_rejected_kept"], fact
