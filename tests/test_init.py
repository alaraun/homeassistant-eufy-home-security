"""Adding an account and setting up its entry, end to end on the real library."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import logging
import re
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from conftest import (
    SENSOR_SN,
    add_entry,
    add_motion_sensor,
    advance_to_poll,
    alarm_changed,
    cloud_calls,
    set_up_warm,
    setup_entry,
    wait_until,
)
from eufy_home_security import (
    AuthenticationError,
    CloudProblem,
    CommunicationError,
    EufySecurity,
    LoginLimitedError,
    RateLimitedError,
    RefreshCooldownError,
    SessionCache,
    SessionReplacedError,
    Station,
    StationState,
    entity_unique_id,
)
from eufy_home_security.testing import (
    SYNTHETIC,
    FakeCloud,
    FakeStation,
    camera_device,
    station_device,
)
from homeassistant.components.alarm_control_panel import DOMAIN as ALARM_DOMAIN
from homeassistant.components.update import DOMAIN as UPDATE_DOMAIN
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_USER,
    ConfigEntry,
    ConfigEntryState,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.eufy_home_security import async_unload_entry, errors, runtime
from custom_components.eufy_home_security.config_flow import EufyHomeSecurityConfigFlow
from custom_components.eufy_home_security.const import (
    DOMAIN,
    EXC_AUTH_FAILED,
    GUARD_MODE_KEY,
    POLL_INTERVAL_SECONDS,
)


def _panel_state(hass: HomeAssistant) -> str | None:
    """The state of the station's guard-mode panel, or None if it has none."""
    entity_id = er.async_get(hass).async_get_entity_id(
        ALARM_DOMAIN, DOMAIN, entity_unique_id(SYNTHETIC.station_sn, GUARD_MODE_KEY)
    )
    if entity_id is None:
        return None
    state = hass.states.get(entity_id)
    return state.state if state is not None else None


async def test_adding_the_account_shows_the_station_guard_mode(
    hass: HomeAssistant, fake_cloud: FakeCloud, built_clients: list[EufySecurity]
) -> None:
    """A cold add creates one account entry; setup reuses the flow's login and device list."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM

    typed_email = f"  {SYNTHETIC.email.upper()}  "
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: typed_email, CONF_PASSWORD: SYNTHETIC.password}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_EMAIL: SYNTHETIC.email}
    entry = result["result"]
    assert entry.unique_id == SYNTHETIC.email
    assert entry.state is ConfigEntryState.LOADED

    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, SYNTHETIC.station_sn), entry.entry_id
    )
    assert device is not None

    assert _panel_state(hass) == "armed_away"

    # One login and one device list for the whole add: the flow's, reused by setup.
    assert fake_cloud.calls.count("login") == 1
    assert fake_cloud.calls.count("devices") == 1
    assert len(built_clients) == 2

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_adding_the_same_account_again_aborts(
    hass: HomeAssistant, fake_cloud: FakeCloud, built_clients: list[EufySecurity]
) -> None:
    """A second add of an account already set up stops before any login."""
    add_entry(hass)

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_EMAIL: f" {SYNTHETIC.email.upper()} ", CONF_PASSWORD: SYNTHETIC.password},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert built_clients == []
    assert cloud_calls(fake_cloud) == []
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_a_warm_start_makes_no_cloud_call(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A restart on the account's cached session reaches the station with no cloud request."""
    seed_warm_cache()
    entry = add_entry(hass)

    assert await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert _panel_state(hass) == "armed_away"
    assert cloud_calls(fake_cloud) == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def _add_account_through_the_flow(hass: HomeAssistant) -> str:
    """Run the user step on a cold store; returns the created entry's id."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: SYNTHETIC.email, CONF_PASSWORD: SYNTHETIC.password}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry_id: str = result["result"].entry_id
    return entry_id


def _assert_setup_handed_off_to_reauth(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Setup raised the translated ConfigEntryAuthFailed, and HA started reauth from it.

    SETUP_ERROR alone cannot tell ConfigEntryAuthFailed from a raw exception
    (config_entries.py sets it for both); the translation key HA keeps on the entry
    can. HA starts the flow through ``async_start_reauth_if_available``,
    which starts nothing for a config flow without
    ``async_step_reauth``. The flow defines that step, so this demands exactly one
    reauth flow for the entry unconditionally: a flow class that lost the step fails
    here instead of passing with zero flows.
    """
    assert hasattr(EufyHomeSecurityConfigFlow, "async_step_reauth")
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.error_reason_translation_key == EXC_AUTH_FAILED
    reauth_flows = [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"].get("source") == SOURCE_REAUTH
        and flow["context"].get("entry_id") == entry.entry_id
    ]
    assert len(reauth_flows) == 1


async def test_station_and_its_sub_devices_are_devices_under_the_station(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The station and its camera are devices by their own serials; the camera hangs off it."""
    seed_warm_cache()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)

    registry = dr.async_get(hass)
    station = registry.async_get_device_by_identifier(
        (DOMAIN, SYNTHETIC.station_sn), entry.entry_id
    )
    camera = registry.async_get_device_by_identifier((DOMAIN, SYNTHETIC.camera_sn), entry.entry_id)
    assert station is not None
    assert camera is not None
    assert station.identifiers == {(DOMAIN, SYNTHETIC.station_sn)}
    assert camera.identifiers == {(DOMAIN, SYNTHETIC.camera_sn)}
    assert camera.via_device_id == station.id
    assert station.via_device_id is None
    assert station.config_entry_id == entry.entry_id
    assert camera.config_entry_id == entry.entry_id
    assert camera.serial_number == SYNTHETIC.camera_sn
    # The unit's product name from the library, for the station and its camera alike.
    assert (station.manufacturer, station.model, station.model_id) == (
        "eufy",
        "HomeBase 3",
        "T8030",
    )
    assert (camera.manufacturer, camera.model, camera.model_id) == (
        "eufy",
        "eufyCam 3",
        "T8160",
    )

    panel = er.async_get(hass).async_get_entity_id(
        ALARM_DOMAIN, DOMAIN, entity_unique_id(SYNTHETIC.station_sn, GUARD_MODE_KEY)
    )
    assert panel is not None
    panel_entry = er.async_get(hass).async_get(panel)
    assert panel_entry is not None
    assert panel_entry.device_id == station.id

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "serial", [SYNTHETIC.camera_sn, SYNTHETIC.station_sn], ids=["paired_camera", "homebase"]
)
async def test_a_disabled_paired_camera_or_homebase_keeps_the_homebase(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    serial: str,
) -> None:
    """Disabling a paired camera or the HomeBase device reloads nothing, and the HomeBase
    and its camera stay served after the next reload."""
    entry = await set_up_warm(hass, seed_warm_cache)
    registry = dr.async_get(hass)

    disabled = registry.async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
    assert disabled is not None
    before = len(built_clients)

    registry.async_update_device(disabled.id, disabled_by=dr.DeviceEntryDisabler.USER)
    await hass.async_block_till_done()
    assert len(built_clients) == before

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    client = built_clients[-1]
    assert SYNTHETIC.station_sn in client.stations
    station = client.stations[SYNTHETIC.station_sn]

    assert station.connected
    assert SYNTHETIC.station_sn in entry.runtime_data.coordinators
    assert SYNTHETIC.camera_sn in {device.device_sn for device in station.sub_devices}

    retained = registry.async_get(disabled.id)
    assert retained is not None
    assert retained.disabled_by is dr.DeviceEntryDisabler.USER

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _sw_version(hass: HomeAssistant, entry: ConfigEntry, serial: str) -> str | None:
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
    assert device is not None, serial
    return device.sw_version


async def test_each_device_rows_firmware_follows_what_the_station_reports(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The device registry's firmware is the station's report, not the cached cloud list.

    The cloud list says the station runs 3.8.6.0 and the camera 2.0.7.6, while the
    station's dump says 3.8.7.4 and its camera report (7013) 2.0.9: the rows show
    the reports. The motion sensor reports no firmware, so its row keeps the cloud's.
    A later poll with a new camera version updates the camera's row. Home Assistant
    reports no deprecated registry call.
    """
    add_motion_sensor(fake_station, fake_cloud)
    for device in fake_cloud.devices:
        if device["device_sn"] == SYNTHETIC.station_sn:
            device["main_sw_version"] = "3.8.6.0"
        if device["device_sn"] == SENSOR_SN:
            device["main_sw_version"] = "1.2.3"
    camera_channel = 0
    fake_station.params[camera_channel][7013] = "2.0.9"
    entry = await set_up_warm(hass, seed_warm_cache)
    anchor = dt_util.utcnow()

    assert _sw_version(hass, entry, SYNTHETIC.station_sn) == "3.8.7.4"
    assert _sw_version(hass, entry, SYNTHETIC.camera_sn) == "2.0.9"
    assert _sw_version(hass, entry, SENSOR_SN) == "1.2.3"

    fake_station.params[camera_channel][7013] = "2.1.0"
    await advance_to_poll(hass, POLL_INTERVAL_SECONDS + 1, anchor=anchor)
    await wait_until(lambda: _sw_version(hass, entry, SYNTHETIC.camera_sn) == "2.1.0", timeout=15)
    assert not [r for r in caplog.records if r.name == "homeassistant.helpers.frame"]
    assert _sw_version(hass, entry, SYNTHETIC.station_sn) == "3.8.7.4"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_reload_with_the_station_down_keeps_the_reported_firmware(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reload whose first read fails keeps the row at the station's last report, not
    the stale cloud list's; the tracker is gone after the unload."""
    for device in fake_cloud.devices:
        if device["device_sn"] == SYNTHETIC.station_sn:
            device["main_sw_version"] = "3.8.6.0"
    entry = await set_up_warm(hass, seed_warm_cache)
    assert _sw_version(hass, entry, SYNTHETIC.station_sn) == "3.8.7.4"
    reads = 0
    real_update = Station.async_update
    during_failed_read: list[str | None] = []

    async def first_read_fails(self: Station) -> StationState:
        nonlocal reads
        reads += 1
        if reads == 1:
            during_failed_read.append(_sw_version(hass, entry, SYNTHETIC.station_sn))
            raise CommunicationError("synthetic")
        return await real_update(self)

    monkeypatch.setattr(Station, "async_update", first_read_fails)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert during_failed_read == ["3.8.7.4"]
    await wait_until(lambda: reads == 2, timeout=10)
    assert _sw_version(hass, entry, SYNTHETIC.station_sn) == "3.8.7.4"

    coordinator = entry.runtime_data.coordinators[SYNTHETIC.station_sn]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert not coordinator._listeners


async def test_a_new_device_row_starts_at_the_cloud_lists_firmware(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A row created by a first setup whose station read fails carries the cloud list's
    firmware, for the station and its camera: no station report has replaced it yet."""
    cloud = {SYNTHETIC.station_sn: "3.8.6.0", SYNTHETIC.camera_sn: "1.2.3.4"}
    for device in fake_cloud.devices:
        if device["device_sn"] in cloud:
            device["main_sw_version"] = cloud[device["device_sn"]]
    reads = 0
    during_failed_read: list[dict[str, str | None]] = []

    async def first_read_fails(self: Station) -> StationState:
        nonlocal reads
        reads += 1
        (loading,) = hass.config_entries.async_entries(DOMAIN)
        during_failed_read.append({sn: _sw_version(hass, loading, sn) for sn in cloud})
        raise CommunicationError("synthetic")

    monkeypatch.setattr(Station, "async_update", first_read_fails)
    seed_warm_cache()
    entry = add_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert reads == 1
    assert during_failed_read == [cloud]
    assert {sn: _sw_version(hass, entry, sn) for sn in cloud} == cloud


async def test_a_station_with_no_sub_devices_registers_only_itself(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Nothing paired: one device, its panel, and no error."""
    fake_cloud.devices = [station_device(fake_station.serial, did=str(fake_station.did))]
    seed_warm_cache()
    entry = add_entry(hass)

    with caplog.at_level(logging.WARNING):
        assert await setup_entry(hass, entry)

    # Station and paired-device rows only: the account's service device (the Refresh
    # device list button's) has an entry_type and is not a device.
    devices = [
        d
        for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        if d.entry_type is None
    ]
    assert [d.identifiers for d in devices] == [{(DOMAIN, SYNTHETIC.station_sn)}]
    assert _panel_state(hass) == "armed_away"
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_entry_identity_is_the_account_and_ids_are_device_serials(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The entry is the account; every device and entity id is a device's own serial."""
    seed_warm_cache()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)

    eufy = entry.runtime_data.eufy
    assert entry.unique_id == eufy.cache.account == SYNTHETIC.email

    serials = set()
    for station in eufy.stations.values():
        serials.add(station.device.device_sn)
        serials.update(sub.device_sn for sub in station.sub_devices)
    assert {SYNTHETIC.station_sn, SYNTHETIC.camera_sn} <= serials

    # Station and paired-device rows only: the account's service device is keyed by
    # the entry id, never the e-mail.
    devices = [
        d
        for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        if d.entry_type is None
    ]
    identifiers = [ident for device in devices for ident in device.identifiers]
    assert len(devices) == 2
    assert all(domain == DOMAIN and value in serials for domain, value in identifiers)

    # Every entity but the account's Refresh device list button, keyed by entry id.
    account_button = f"{entry.entry_id}_refresh_device_list"
    unique_ids = [
        e.unique_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.unique_id != account_button
    ]
    assert unique_ids
    assert all(any(uid.startswith(f"{s}_") for s in serials) for uid in unique_ids)

    # No id is (station, channel): the station serial joined to a digit-only suffix.
    channel_id = re.compile(re.escape(SYNTHETIC.station_sn) + r"[_\-:.]\d+(?![A-Za-z_])")
    assert [v for _, v in identifiers if channel_id.search(v)] == []
    assert [uid for uid in unique_ids if channel_id.search(uid)] == []
    # The detector is not vacuous.
    assert channel_id.search(f"{SYNTHETIC.station_sn}_0")
    assert not channel_id.search(f"{SYNTHETIC.station_sn}_{GUARD_MODE_KEY}")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_restarts_on_a_warm_cache_make_no_cloud_call(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Two reloads in a row, each LOADED, none reaching the cloud."""
    seed_warm_cache()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.LOADED

    for _ in range(2):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED

    assert cloud_calls(fake_cloud) == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_cold_add_logs_in_once_across_setup_and_restarts(
    hass: HomeAssistant, fake_cloud: FakeCloud, built_clients: list[EufySecurity]
) -> None:
    """The flow's sign-in is the only one: its setup and two restarts reuse it."""
    entry_id = await _add_account_through_the_flow(hass)
    assert fake_cloud.calls.count("login") == 1
    assert fake_cloud.calls.count("devices") == 1

    for _ in range(2):
        assert await hass.config_entries.async_reload(entry_id)
        await hass.async_block_till_done()

    assert fake_cloud.calls.count("login") == 1
    assert fake_cloud.calls.count("devices") == 1
    assert len(built_clients) == 4  # the flow's, the setup's and one per restart

    assert await hass.config_entries.async_unload(entry_id)
    await hass.async_block_till_done()


async def test_setup_without_a_cached_password_starts_reauth_without_a_cloud_call(
    hass: HomeAssistant, fake_cloud: FakeCloud, built_clients: list[EufySecurity]
) -> None:
    """No account document at all: reauth, and not a single request to eufy."""
    entry = add_entry(hass)

    assert not await setup_entry(hass, entry)

    _assert_setup_handed_off_to_reauth(hass, entry)
    assert cloud_calls(fake_cloud) == []


async def test_setup_with_a_rejected_cached_password_starts_reauth(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """eufy rejects the cached password: exactly one sign-in attempt, then reauth."""
    seed_warm_cache()
    cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
    await cache.async_load()
    assert cache.password is not None  # the rejection is of a password that was cached
    cache.section("cloud").clear()  # the session is gone, so a login is due
    await cache.async_save()
    fake_cloud.login_error = AuthenticationError("rejected")
    entry = add_entry(hass)

    assert not await setup_entry(hass, entry)

    _assert_setup_handed_off_to_reauth(hass, entry)
    assert cloud_calls(fake_cloud) == ["login"]
    # The library dropped the rejected password, so nothing can sign in with it again.
    cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
    await cache.async_load()
    assert cache.password is None


def _login_limited_issue(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"login_limited_{entry.entry_id}")


# The login-limited issue's "time" placeholder: a local clock time, dated on another day.
_LOCAL_TIME = re.compile(r"(\d{4}-\d{2}-\d{2} )?\d{2}:\d{2}")


async def _set_up_with_login_error(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    error: Exception,
) -> MockConfigEntry:
    """A warm account whose cloud session expired, set up while eufy answers the login with ``error``."""
    seed_warm_cache()
    cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
    await cache.async_load()
    cache.section("cloud").clear()  # the session is gone, so a login is due
    await cache.async_save()
    fake_cloud.login_error = error  # type: ignore[assignment]
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    return entry


@pytest.mark.parametrize(
    "error",
    [
        LoginLimitedError(retry_after=3600),
        # A plain request hold-off degrades exactly like a login limit.
        RateLimitedError("throttled", retry_after=3600.0, code=26145),
    ],
    ids=["login_limited", "rate_limited"],
)
async def test_a_login_limit_at_setup_raises_the_limited_issue_and_local_control_keeps_working(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    error: RateLimitedError,
) -> None:
    """A throttled login shows when the next sign-in is allowed, as a local time, and is
    withdrawn at that time; the panel keeps working from the cache."""
    entry = await _set_up_with_login_error(hass, fake_cloud, seed_warm_cache, error)

    assert entry.state is ConfigEntryState.LOADED
    issue = _login_limited_issue(hass, entry)
    assert issue is not None
    assert not issue.is_fixable
    assert issue.translation_placeholders is not None
    assert _LOCAL_TIME.fullmatch(issue.translation_placeholders["time"])
    assert _panel_state(hass) == "armed_away"
    assert cloud_calls(fake_cloud) == ["login"]

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3590))
    await hass.async_block_till_done()
    assert _login_limited_issue(hass, entry) is not None, "withdrawn before the wait is over"
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3601))
    await hass.async_block_till_done()
    assert _login_limited_issue(hass, entry) is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_library_login_budget_names_the_sign_in_country_it_holds_back(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A login the library's own budget refused gets its own text, naming the extra
    country of the scope, the budget and the time; eufy refused nothing."""
    error = LoginLimitedError("budget", retry_after=3600, scope="eu:CH", origin="budget")
    entry = await _set_up_with_login_error(hass, fake_cloud, seed_warm_cache, error)

    issue = _login_limited_issue(hass, entry)
    assert issue is not None
    assert issue.translation_key == "login_budget"
    assert issue.translation_placeholders is not None
    assert issue.translation_placeholders["country"] == "CH"
    assert issue.translation_placeholders["budget"] == "3"
    assert issue.translation_placeholders["window_hours"] == "6"
    assert _LOCAL_TIME.fullmatch(issue.translation_placeholders["time"])

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_limited_issue_clears_on_the_next_successful_login(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Once eufy lets the account sign in again, the next setup's login withdraws the issue."""
    # An hour's wait: neither the issue's expiry nor the library's login hold-off can
    # lapse during a slow setup (a lapsed hold-off lets setup log in again and spend
    # the library's login budget).
    entry = await _set_up_with_login_error(
        hass, fake_cloud, seed_warm_cache, LoginLimitedError(retry_after=3600)
    )
    assert _login_limited_issue(hass, entry) is not None

    fake_cloud.login_error = None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    # The wait is over: the hold-off the refusal left in the account's cache is gone.
    cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
    await cache.async_load()
    assert cache.section("throttle")
    cache.section("throttle").clear()
    await cache.async_save()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert _login_limited_issue(hass, entry) is None
    # Two logins in all, well inside the library's own login budget.
    assert fake_cloud.calls.count("login") == 2

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("now", "seconds", "shown"),
    [
        ("2030-01-02 10:00:00", 60, "10:01"),  # hygiene: ok (synthetic clock)
        ("2030-01-02 10:00:00", 61, "10:02"),  # hygiene: ok (synthetic clock)
        ("2030-01-01 23:58:30", 3600, "2030-01-02 00:59"),  # hygiene: ok (synthetic clock)
    ],
    ids=["whole_minute", "rounded_up", "next_day_dated"],
)
async def test_the_next_sign_in_is_named_as_a_local_time_rounded_up(
    hass: HomeAssistant, freezer: Any, now: str, seconds: float, shown: str
) -> None:
    """Never earlier than the library allows; the date only when it is another day."""
    await hass.config.async_set_time_zone("Europe/Tallinn")
    local = dt_util.parse_datetime(now)
    assert local is not None
    freezer.move_to(local.replace(tzinfo=dt_util.get_default_time_zone()))

    assert errors._local_time_after(seconds) == shown


@pytest.mark.parametrize("held_off", [True, False], ids=["hold_off_running", "hold_off_over"])
async def test_a_setup_that_needs_no_sign_in_withdraws_the_limited_issue(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    held_off: bool,
) -> None:
    """The issue matters only while a sign-in is needed: a warm-cache reload that needs
    none withdraws it, whether or not the library still holds logins off, and its
    timer with it. Neither setup reaches eufy.
    """
    seed_warm_cache()
    if held_off:
        cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
        await cache.async_load()
        cache.hold_off("login", 3600)
        await cache.async_save()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    entry.runtime_data.router.handle(
        CloudProblem(error=LoginLimitedError(retry_after=3600), station_sn=SYNTHETIC.station_sn)
    )
    await hass.async_block_till_done()
    assert _login_limited_issue(hass, entry) is not None

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert _login_limited_issue(hass, entry) is None
    assert cloud_calls(fake_cloud) == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("error", "issue_key", "timed"),
    [
        (AuthenticationError("x"), None, False),
        (SessionReplacedError(), "session_replaced", False),
        (LoginLimitedError(retry_after=120), "login_limited", True),
        (RateLimitedError("t", retry_after=120.0, code=26145), "login_limited", True),
        (RefreshCooldownError("c", retry_after=60.0), None, False),
    ],
    ids=["authentication", "session_replaced", "login_limited", "rate_limited", "cooldown"],
)
async def test_background_cloud_problems_route_to_reauth_or_issues(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    error: Exception,
    issue_key: str | None,
    timed: bool,
) -> None:
    """A CloudProblem lands in reauth or the right repair, and never reaches eufy.

    The router is handed library event values directly; the entry itself runs on
    the library fakes, so this is not a replacement of the library.
    """
    reauth_requests: list[str] = []
    start_reauth = ConfigEntry.async_start_reauth_if_available

    def _record_reauth(
        self: ConfigEntry[Any], hass: HomeAssistant, *args: Any, **kwargs: Any
    ) -> None:
        reauth_requests.append(self.entry_id)
        start_reauth(self, hass, *args, **kwargs)

    seed_warm_cache()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    monkeypatch.setattr(ConfigEntry, "async_start_reauth_if_available", _record_reauth)

    entry.runtime_data.router.handle(CloudProblem(error=error, station_sn=SYNTHETIC.station_sn))  # type: ignore[arg-type]
    await hass.async_block_till_done()

    issues = {
        issue_id: issue
        for (domain, issue_id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN
    }
    reauth_flows = [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"].get("source") == SOURCE_REAUTH
    ]
    if isinstance(error, AuthenticationError):
        assert reauth_requests == [entry.entry_id]
        # The flow defines the reauth step, so exactly one flow, for this entry, is
        # demanded unconditionally: a flow class without the step starts none.
        assert hasattr(EufyHomeSecurityConfigFlow, "async_step_reauth")
        assert [flow["context"].get("entry_id") for flow in reauth_flows] == [entry.entry_id]
        assert issues == {}
    elif issue_key is None:
        assert reauth_requests == []
        assert reauth_flows == []
        assert issues == {}
    else:
        assert reauth_requests == []
        assert reauth_flows == []
        assert list(issues) == [f"{issue_key}_{entry.entry_id}"]
        issue = issues[f"{issue_key}_{entry.entry_id}"]
        assert issue.is_fixable is (issue_key == "session_replaced")
        if timed:
            assert issue.translation_placeholders is not None
            assert _LOCAL_TIME.fullmatch(issue.translation_placeholders["time"])
    assert cloud_calls(fake_cloud) == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


# ── entry removal ─────────────────────────────────────────────────────────


async def test_removing_the_entry_forgets_secrets_but_keeps_the_hold_off_and_install_identity(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Remove-and-re-add must not reset eufy's sign-in hold-off."""
    seed_warm_cache()
    key = runtime.store_key(SYNTHETIC.email)
    before = copy.deepcopy(hass_storage[key]["data"])
    assert {"throttle", "openudid", "password", "cloud", "devices", "stations"} <= set(before)
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    after = hass_storage[key]["data"]
    assert {"throttle", "openudid"} <= set(after)
    assert after["openudid"] == before["openudid"]
    assert not {"password", "cloud", "devices", "stations"} & set(after)


# ── a changed device list rebuilds the entry's entities ───────


def _sensor_device(hass: HomeAssistant, entry: MockConfigEntry) -> dr.DeviceEntry | None:
    """The motion sensor's device row, found by its own serial."""
    return dr.async_get(hass).async_get_device_by_identifier((DOMAIN, SENSOR_SN), entry.entry_id)


async def test_a_device_list_change_reloads_the_entry_and_registers_the_new_device(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A device the account gained reaches Home Assistant as a device of its own.

    Entities are keyed by serial, so the entry is rebuilt rather than patched in
    place: a reload builds them from the new list.

    The refresh is the test's own call. Nothing in the integration schedules one,
    because a device-list refresh is a cloud call and eufy locks the account for 24 h
    after repeated sign-ins; what is proven here is the routing, not a trigger.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    before = len(built_clients)
    # Not vacuous: the sensor is absent until the account gains it.
    assert _sensor_device(hass, entry) is None

    add_motion_sensor(fake_station, fake_cloud)
    await entry.runtime_data.eufy.async_discover(refresh=True)
    await hass.async_block_till_done()
    await wait_until(
        lambda: len(built_clients) == before + 1 and entry.state is ConfigEntryState.LOADED,
        timeout=15,
    )

    assert _sensor_device(hass, entry) is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_device_list_refresh_that_changes_nothing_does_not_reload(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A refresh that finds the same devices emits nothing, so nothing is rebuilt.

    The library only reports a change, so a reload storm needs a list that keeps
    changing, not a refresh that keeps happening.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    before = len(built_clients)

    await entry.runtime_data.eufy.async_discover(refresh=True)
    await hass.async_block_till_done()
    # A reload is a task, so give one time to appear before saying none did.
    await asyncio.sleep(0.3)
    await hass.async_block_till_done()

    assert len(built_clients) == before
    assert entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _update_entities_by_device_serial(
    hass: HomeAssistant, entry: MockConfigEntry
) -> dict[str, str]:
    """Each device's serial mapped to the update entity registered against that device.

    Resolved through the device registry rather than through the entity's unique
    id, so the mapping asserted is the one a user sees on the device page. A second
    update entity for one device fails here rather than being folded into the map.
    """
    devices = dr.async_get(hass)
    found: dict[str, str] = {}
    for entity in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        if entity.domain != UPDATE_DOMAIN:
            continue
        assert entity.device_id is not None, entity.entity_id
        device = devices.async_get(entity.device_id)
        assert isinstance(device, dr.DeviceEntry), entity.entity_id
        assert device.serial_number is not None, entity.entity_id
        assert device.serial_number not in found, f"two update entities on {entity.device_id}"
        found[device.serial_number] = entity.entity_id
    return found


async def test_a_reordered_cloud_device_list_keeps_every_entity_on_its_own_device(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The cloud listing the same devices in another order changes nothing.

    eufy's device list carries no order guarantee, and an entity keyed by position
    rather than by serial would change devices when the order changes.

    The refresh is the test's own call, as in the two tests above. Nothing in the
    integration refreshes the device list, because that is a cloud call and eufy
    locks the account for 24 h after repeated sign-ins.
    """
    add_motion_sensor(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)

    before = _update_entities_by_device_serial(hass, entry)
    assert set(before) == {SYNTHETIC.station_sn, SYNTHETIC.camera_sn, SENSOR_SN}

    # The same devices and the same channels, listed the other way round.
    fake_cloud.devices = list(reversed(fake_cloud.devices))
    await entry.runtime_data.eufy.async_discover(refresh=True)
    await hass.async_block_till_done()
    # Not vacuous: the paired list really did come back reversed. Nothing was
    # added, removed or moved, so the library reports no change and schedules no
    # reload of its own.
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    assert [sub.device_sn for sub in station.sub_devices] == [SENSOR_SN, SYNTHETIC.camera_sn]

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    # The reload built its entities from the reordered list, not from a remembered
    # one: the refresh above wrote that list to the account cache.
    reloaded = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    assert [sub.device_sn for sub in reloaded.sub_devices] == [SENSOR_SN, SYNTHETIC.camera_sn]

    # And every device still has exactly one update entity, the same one as before:
    # the ids are keyed by serial, so where a device sits in the list is immaterial.
    assert _update_entities_by_device_serial(hass, entry) == before

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_failed_platform_unload_leaves_the_entities_consuming_events(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An unload that fails keeps the entities loaded, so events still reach them."""
    entry = await set_up_warm(hass, seed_warm_cache)
    real_unload_platforms = hass.config_entries.async_unload_platforms

    async def _refuse(*_: Any) -> bool:
        return False

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", _refuse)
    assert await async_unload_entry(hass, entry) is False
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", real_unload_platforms)

    entry.runtime_data.router.handle(alarm_changed())
    await hass.async_block_till_done()
    assert _panel_state(hass) == "triggered"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_latched_store_shows_the_session_replaced_issue_whatever_the_login_did(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A latched store shows the session_replaced issue whatever the login did."""
    seed_warm_cache()
    cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
    await cache.async_load()
    cache.set_replaced()
    await cache.async_save()

    build = runtime.build_client

    async def _no_login(*args: Any, **kwargs: Any) -> None:
        return None

    def _mock_build_client(*args: Any, **kwargs: Any) -> EufySecurity:
        client = build(*args, **kwargs)
        monkeypatch.setattr(client, "async_login", _no_login)
        return client

    monkeypatch.setattr(runtime, "build_client", _mock_build_client)

    entry = add_entry(hass)
    assert await setup_entry(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"session_replaced_{entry.entry_id}")
    assert issue is not None
    assert issue.is_fixable
    assert issue.data == {"entry_id": entry.entry_id}
    assert SYNTHETIC.email not in str(issue.translation_placeholders)

    assert cloud_calls(fake_cloud) == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_camera_of_an_uncatalogued_model_gets_its_model_id_and_no_name(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """model_id is the serial prefix even when the library does not know the model."""
    unknown = "T8999P2000011111"
    device = camera_device(unknown, station_sn=fake_station.serial, channel=1, name="Back")
    device["device_type"] = 999
    fake_cloud.devices.append(device)
    entry = await set_up_warm(hass, seed_warm_cache)

    camera = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, unknown), entry.entry_id)
    assert camera is not None
    assert (camera.manufacturer, camera.model, camera.model_id) == ("eufy", None, "T8999")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_stop_during_setup_removes_the_stop_listener_without_an_error(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A setup cancelled after HA's stop event does not remove the fired listener again."""
    seed_warm_cache()
    entry = add_entry(hass)
    build = runtime.build_client  # the conftest replacement
    held = asyncio.Event()
    closed = asyncio.Event()

    def held_build(*args: Any, **kwargs: Any) -> EufySecurity:
        eufy = build(*args, **kwargs)
        real_close = eufy.async_close

        async def held_start(*_: Any, **__: Any) -> Any:
            held.set()
            await asyncio.Event().wait()

        async def noted_close() -> None:
            await real_close()
            closed.set()

        eufy.async_start = held_start  # type: ignore[method-assign]
        eufy.async_close = noted_close  # type: ignore[method-assign]
        return eufy

    monkeypatch.setattr(runtime, "build_client", held_build)
    setup = hass.async_create_task(hass.config_entries.async_setup(entry.entry_id))
    await wait_until(held.is_set)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await wait_until(closed.is_set)
    setup.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await setup

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "Unable to remove unknown job listener" not in caplog.text
