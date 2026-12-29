"""
The session probe, on the real library and FakeCloud; every scenario proves no login.
"""

import asyncio
import logging
import re
from collections.abc import Callable

import pytest
from conftest import (
    SENSOR_SN,
    SYNTHETIC,
    add_entry,
    add_motion_sensor,
    advance_to_poll,
    cloud_calls,
    set_up_warm,
    setup_entry,
    wait_until,
)
from eufy_home_security import (
    AuthenticationError,
    EufySecurity,
    RateLimitedError,
    SessionCache,
    SessionReplacedError,
)
from eufy_home_security.testing import FakeStation
from eufy_home_security.testing.cloud import FakeCloud
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_home_security import errors, runtime, session_probe
from custom_components.eufy_home_security.const import CONF_SESSION_PROBE, DOMAIN

# Past every clock these tests advance: the library's hourly cloud-state refresh (a
# device-list fetch of its own, tested in the library) stays out of the call counts, so
# each "devices" call counted here is the probe's.
_NO_CLOUD_STATE_REFRESH = {"cloud_state_refresh": 30 * 24 * 3600.0}
_OK = "Session probe: ok"


async def test_the_first_probe_runs_a_minute_after_setup_and_a_kick_out_becomes_the_repair(
    hass: HomeAssistant,
    fake_station,
    seed_warm_cache: Callable[..., None],
    built_clients: list,
    fake_cloud: FakeCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    fake_cloud.call_errors = [SessionReplacedError("kicked", code=26084)]
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    await advance_to_poll(hass, 61)
    await hass.async_block_till_done()

    issue_id = f"session_replaced_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.is_fixable
    assert issue.data == {"entry_id": entry.entry_id}
    assert SYNTHETIC.email not in str(issue.translation_placeholders)

    assert fake_cloud.calls.count("devices") == 1
    assert "login" not in fake_cloud.calls
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert "Session probe" in caplog.text


@pytest.mark.parametrize("client_options", [_NO_CLOUD_STATE_REFRESH])
async def test_a_healthy_session_is_probed_at_a_minute_and_again_at_six_hours_without_a_login(
    hass: HomeAssistant,
    fake_station,
    built_clients,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One device-list read at a minute and one at six hours, no login, no issue."""
    entry = await set_up_warm(hass, seed_warm_cache)
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    await advance_to_poll(hass, 61)
    await wait_until(lambda: caplog.text.count(_OK) == 1)
    assert cloud_calls(fake_cloud) == ["devices"]

    await advance_to_poll(hass, 6 * 3600 + 61)
    await wait_until(lambda: caplog.text.count(_OK) == 2)
    assert cloud_calls(fake_cloud) == ["devices", "devices"]

    issue_id = f"session_replaced_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is None

    assert "login" not in fake_cloud.calls
    await advance_to_poll(hass, 2)  # let the poll's 1 s dump-settle timer fire
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_lapsed_key_identity_is_re_keyed_without_a_login_and_the_probe_says_ok(
    hass: HomeAssistant,
    fake_station,
    seed_warm_cache: Callable[..., None],
    built_clients: list,
    fake_cloud: FakeCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The gateway's lapsed-key answer (HTTP 463, code 4404), once: the library runs a
    new key exchange on the same token and retries, so the probe succeeds and no login
    is spent, and the probe reports a real fetch, not the cached list."""
    entry = await set_up_warm(hass, seed_warm_cache)
    exchanges = fake_cloud.key_exchanges
    fake_cloud.call_errors = [FakeCloud.refusal(463, 4404, "get identity error")]
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    await advance_to_poll(hass, 61)
    await wait_until(lambda: _OK in caplog.text)

    assert fake_cloud.calls.count("devices") == 2  # refused, then re-keyed and served
    assert fake_cloud.key_exchanges == exchanges + 1
    assert "login" not in fake_cloud.calls
    assert not ir.async_get(hass).issues
    await advance_to_poll(hass, 2)  # let the poll's 1 s dump-settle timer fire
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_key_identity_a_new_exchange_does_not_restore_is_reported_not_hidden(
    hass: HomeAssistant,
    fake_station,
    seed_warm_cache: Callable[..., None],
    built_clients: list,
    fake_cloud: FakeCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Refused again after the re-key: ``KeyExchangeRefusedError``. The probe says it
    failed, signs nothing in, raises no issue (the library guide: carry on and retry
    on the next interval), and never claims the session is fine."""
    entry = await set_up_warm(hass, seed_warm_cache)
    refusal = FakeCloud.refusal(463, 4404, "get identity error")
    fake_cloud.call_errors = [refusal, FakeCloud.refusal(463, 4404, "get identity error")]
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    await advance_to_poll(hass, 61)
    await hass.async_block_till_done()

    assert "Session probe: failed (KeyExchangeRefusedError), routed" in caplog.text
    assert "Session probe: ok" not in caplog.text
    assert "login" not in fake_cloud.calls
    assert not ir.async_get(hass).issues
    assert not [
        f
        for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if f["context"].get("source") == SOURCE_REAUTH
    ]
    await advance_to_poll(hass, 2)  # let the poll's 1 s dump-settle timer fire
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("client_options", [_NO_CLOUD_STATE_REFRESH])
async def test_with_the_option_off_no_probe_runs(
    hass: HomeAssistant,
    fake_station,
    built_clients,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """With the option off nothing is read from the cloud over six hours."""
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_SESSION_PROBE: False})
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    await advance_to_poll(hass, 61)
    await hass.async_block_till_done()
    assert cloud_calls(fake_cloud) == []

    await advance_to_poll(hass, 6 * 3600 + 61)
    await hass.async_block_till_done()
    assert cloud_calls(fake_cloud) == []

    assert "Session probe: off by option, not scheduled" in caplog.text

    issue_id = f"session_replaced_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is None


async def test_a_latched_store_is_not_probed_and_a_deleted_issue_comes_back(
    hass: HomeAssistant,
    fake_station,
    built_clients,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    seed_warm_cache()

    cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
    await cache.async_load()
    cache.set_replaced()
    for key in ("auth_token", "key_ident", "shared_key", "expires_at"):
        cache.section("cloud").pop(key, None)
    await cache.async_save()

    entry = add_entry(hass)
    assert await setup_entry(hass, entry)

    issue_id = f"session_replaced_{entry.entry_id}"
    ir.async_delete_issue(hass, DOMAIN, issue_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None

    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")
    await advance_to_poll(hass, 61)
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert cloud_calls(fake_cloud) == []
    assert "login" not in fake_cloud.calls
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    latch_line_found = any(
        "Session probe" in record.message and "latch" in record.message for record in caplog.records
    )
    assert latch_line_found


async def test_a_request_hold_off_from_the_probe_is_the_login_limited_issue_and_nothing_retries(
    hass: HomeAssistant,
    fake_station,
    seed_warm_cache: Callable[..., None],
    built_clients: list,
    fake_cloud: FakeCloud,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    fake_cloud.call_errors = [RateLimitedError("throttled", retry_after=120.0, code=26145)]

    await advance_to_poll(hass, 61)
    await hass.async_block_till_done()

    issue_id = f"login_limited_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    placeholders = issue.translation_placeholders
    assert placeholders is not None
    assert re.fullmatch(r"(\d{4}-\d{2}-\d{2} )?\d{2}:\d{2}", placeholders["time"])
    assert SYNTHETIC.email not in str(issue.translation_placeholders)

    assert fake_cloud.calls.count("devices") == 1

    session_replaced_issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"session_replaced_{entry.entry_id}"
    )
    assert session_replaced_issue is None

    assert "login" not in fake_cloud.calls
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_rejected_session_from_the_probe_starts_one_reauth_flow_only(
    hass: HomeAssistant,
    fake_station,
    seed_warm_cache: Callable[..., None],
    built_clients: list,
    fake_cloud: FakeCloud,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    fake_cloud.call_errors = [AuthenticationError("rejected")]

    await advance_to_poll(hass, 61)
    await hass.async_block_till_done()

    flows = [
        f
        for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if f["context"].get("source") == SOURCE_REAUTH
    ]
    assert len(flows) == 1

    await advance_to_poll(hass, 6 * 3600 + 61)
    await hass.async_block_till_done()

    flows2 = [
        f
        for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if f["context"].get("source") == SOURCE_REAUTH
    ]
    assert len(flows2) == 1

    assert "login" not in fake_cloud.calls
    await advance_to_poll(hass, 2)  # let the poll's 1 s dump-settle timer fire
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    hass.config_entries.flow.async_abort(flows[0]["flow_id"])


async def test_the_latch_mirror_recreates_an_issue_the_user_deleted(
    hass: HomeAssistant,
    fake_station,
    seed_warm_cache: Callable[..., None],
    built_clients: list,
    fake_cloud: FakeCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    fake_cloud.call_errors = [SessionReplacedError("kicked", code=26084)]
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    await advance_to_poll(hass, 61)
    await hass.async_block_till_done()

    issue_id = f"session_replaced_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None

    # The real library latched the kick-out itself (no stand-in writes the cache).
    assert built_clients[-1].session_replaced

    ir.async_delete_issue(hass, DOMAIN, issue_id)

    await advance_to_poll(hass, 6 * 3600 + 61)
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None

    assert fake_cloud.calls.count("devices") == 1
    assert "login" not in fake_cloud.calls
    await advance_to_poll(hass, 2)  # let the poll's 1 s dump-settle timer fire
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_reconfigure_clears_the_latch_and_the_new_setup_re_arms_the_probe(
    hass: HomeAssistant,
    fake_station,
    built_clients,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
) -> None:
    seed_warm_cache()
    cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
    await cache.async_load()
    cache.set_replaced()
    for key in ("auth_token", "key_ident", "shared_key", "expires_at"):
        cache.section("cloud").pop(key, None)
    await cache.async_save()

    entry = add_entry(hass)
    assert await setup_entry(hass, entry)

    issue_id = f"session_replaced_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["step_id"] == "reauth_take_over"
    assert cloud_calls(fake_cloud) == []

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert cloud_calls(fake_cloud) == ["login"]

    fresh_cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
    await fresh_cache.async_load()
    assert fresh_cache.replaced_at is None

    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is None

    assert entry.state is ConfigEntryState.LOADED

    await advance_to_poll(hass, 61)
    await hass.async_block_till_done()

    assert cloud_calls(fake_cloud) == ["login", "devices"]

    await advance_to_poll(hass, 2)  # let the poll's 1 s dump-settle timer fire
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def _reloaded(
    hass: HomeAssistant, entry: MockConfigEntry, built: list[EufySecurity], count: int
) -> None:
    """Wait for the setup of the ``count``th client, and that no other follows it."""
    await wait_until(lambda: len(built) >= count and entry.state is ConfigEntryState.LOADED)
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()
    assert len(built) == count
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("client_options", [_NO_CLOUD_STATE_REFRESH])
async def test_a_changed_list_reloads_the_entry_once_and_the_check_waits_for_its_interval(
    hass: HomeAssistant,
    fake_station: FakeStation,
    seed_warm_cache: Callable[..., None],
    built_clients: list[EufySecurity],
    fake_cloud: FakeCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The new device shows after one reload, without a sign-in; the reload clears the
    session-replaced issue, and the next check finds nothing new."""
    entry = await set_up_warm(hass, seed_warm_cache)
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")
    errors.raise_session_replaced_issue(hass, entry)
    add_motion_sensor(fake_station, fake_cloud)

    await advance_to_poll(hass, 61)
    await _reloaded(hass, entry, built_clients, 2)

    issue_id = f"session_replaced_{entry.entry_id}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    registry = dr.async_get(hass)
    assert registry.async_get_device_by_identifier((DOMAIN, SENSOR_SN), entry.entry_id)
    assert cloud_calls(fake_cloud) == ["devices"]

    await advance_to_poll(hass, 61)
    await asyncio.sleep(0.1)
    assert cloud_calls(fake_cloud) == ["devices"]

    caplog.clear()
    await advance_to_poll(hass, 6 * 3600 + 61)
    await wait_until(lambda: _OK in caplog.text)
    await _reloaded(hass, entry, built_clients, 2)
    assert cloud_calls(fake_cloud) == ["devices", "devices"]

    # A reload for another reason has its first check again.
    assert await hass.config_entries.async_reload(entry.entry_id)
    caplog.clear()
    await advance_to_poll(hass, 61)
    await wait_until(lambda: _OK in caplog.text)
    assert "login" not in fake_cloud.calls
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("client_options", [_NO_CLOUD_STATE_REFRESH])
@pytest.mark.parametrize("used_up", ["check_off", "too_old"])
async def test_a_later_start_has_its_first_check_again(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    built_clients: list[EufySecurity],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    used_up: str,
) -> None:
    """The reload of a changed list came with the check off, or never set the entry up."""
    entry = await set_up_warm(hass, seed_warm_cache)
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")
    if used_up == "too_old":
        monkeypatch.setattr(session_probe, "SESSION_PROBE_SKIP_SECONDS", 0)
    session_probe.async_skip_first_probe(hass, entry.entry_id)
    if used_up == "check_off":
        hass.config_entries.async_update_entry(entry, options={CONF_SESSION_PROBE: False})
        assert await hass.config_entries.async_reload(entry.entry_id)
        hass.config_entries.async_update_entry(entry, options={})

    caplog.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)

    assert "Session probe: scheduled, first in 60 s" in caplog.text
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("client_options", [_NO_CLOUD_STATE_REFRESH])
async def test_a_device_that_comes_and_goes_reloads_the_entry_once_per_check(
    hass: HomeAssistant,
    fake_station: FakeStation,
    seed_warm_cache: Callable[..., None],
    built_clients: list[EufySecurity],
    fake_cloud: FakeCloud,
) -> None:
    """Every answer differs from the one before: one reload at the first check, then one
    per six hours, none in the minutes after a reload."""
    entry = await set_up_warm(hass, seed_warm_cache)
    without = list(fake_cloud.devices)
    add_motion_sensor(fake_station, fake_cloud)
    answers = [without, list(fake_cloud.devices)]

    for clients, delay in ((2, 61), (3, 6 * 3600 + 61), (4, 6 * 3600 + 61)):
        fake_cloud.devices[:] = answers[clients % 2 - 1]
        await advance_to_poll(hass, delay)
        await _reloaded(hass, entry, built_clients, clients)
        fake_cloud.devices[:] = answers[clients % 2]
        for minutes in (1, 2, 5):
            await advance_to_poll(hass, minutes * 60 + 1)
        await _reloaded(hass, entry, built_clients, clients)

    assert cloud_calls(fake_cloud) == ["devices"] * 3
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("client_options", [_NO_CLOUD_STATE_REFRESH])
async def test_the_same_devices_in_another_order_reload_nothing(
    hass: HomeAssistant,
    fake_station: FakeStation,
    seed_warm_cache: Callable[..., None],
    built_clients: list[EufySecurity],
    fake_cloud: FakeCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    add_motion_sensor(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    for check, delay in enumerate((61, 6 * 3600 + 61), start=1):
        fake_cloud.devices.reverse()
        await advance_to_poll(hass, delay)
        await wait_until(lambda n=check: caplog.text.count(_OK) == n)
        await _reloaded(hass, entry, built_clients, 1)

    assert "login" not in fake_cloud.calls
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_no_probe_runs_after_the_entry_is_unloaded(
    hass: HomeAssistant,
    fake_station,
    built_clients,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    caplog.clear()

    await advance_to_poll(hass, 61)
    await hass.async_block_till_done()

    await advance_to_poll(hass, 6 * 3600 + 61)
    await hass.async_block_till_done()

    assert cloud_calls(fake_cloud) == []

    probe_log_found = any(
        "Session probe" in record.message and ("ok" in record.message or "failed" in record.message)
        for record in caplog.records
    )
    assert not probe_log_found

    issue_id = f"session_replaced_{entry.entry_id}"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is None
