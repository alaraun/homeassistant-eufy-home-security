"""The cloud refresh an opened HomeBase card starts for a camera whose mode tables come from
eufy's cloud: when it runs, what it shares and how it ends. Library fakes end to end; the
HomeBases that never ask are in ``test_homebase.py`` and ``test_webrtc_stations.py``."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any, Final

import pytest
from conftest import (
    add_entry,
    cloud_calls,
    set_up_warm,
    setup_entry,
    stamp_product_codes,
    wait_until,
)
from eufy_home_security import (
    CommunicationError,
    EufySecurity,
    EufySecurityError,
    GuardMode,
    LoginNeed,
    ModeTableView,
    ProtocolError,
    Station,
    StationConfig,
    ValueSource,
    redact_serial,
)
from eufy_home_security.cloud.api import EufyCloudApi
from eufy_home_security.p2p import session as session_module
from eufy_home_security.testing import (
    SYNTHETIC,
    FakeCloud,
    FakeStation,
    build_eufy_security,
    mode_list_params,
    warm_store,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator

from custom_components.eufy_home_security import homebase, runtime
from custom_components.eufy_home_security.const import DOMAIN

# A T8400 Indoor Cam on its own, as its own station.
CAMERA_SN: Final = "T8400P0000000001"
OTHER_CAMERA_SN: Final = "T8400P0000000002"
# Battery cameras on their own, reached on demand.
BATTERY_CAMERA_SNS: Final = ("T8134P0000000001", "T8170P0000000001")
OTHER_EMAIL: Final = "other@example.com"
_CAMERA_TYPES: Final = {"T8400": 30, "T8134": 63, "T8170": 48}
# The parameters of the guard mode and of the camera's Home and Away actions.
_MODE_PARAM: Final = 1224
_HOME_PARAM: Final = 1225
_AWAY_PARAM: Final = 1239
_RECORD: Final = "1"
_RECORD_NOTIFY: Final = "9"
_LOGGER_NAME: Final = homebase.__name__


def _camera_type(station: FakeStation) -> int:
    return _CAMERA_TYPES[station.serial[:5]]


def _camera(serial: str) -> FakeStation:
    """A camera on its own that reports its mode, but its actions only to the cloud."""
    params = {_MODE_PARAM: "1", _HOME_PARAM: _RECORD_NOTIFY, _AWAY_PARAM: _RECORD_NOTIFY}
    station = FakeStation(serial=serial, guard_mode=1, params={_CAMERA_TYPES[serial[:5]]: params})
    station.cloud_only_params = {_HOME_PARAM, _AWAY_PARAM}
    return station


def _camera_cloud(station: FakeStation) -> FakeCloud:
    """A cloud that lists ``station`` with its mode and the actions it uploaded."""
    cloud = FakeCloud(
        devices=[
            {
                "device_sn": station.serial,
                "device_type": _camera_type(station),
                "device_name": "Indoor",
                "parent_sn": station.serial,
                "device_channel": 0,
                "p2p_did": SYNTHETIC.did,
                "local_ip": SYNTHETIC.station_ip,
            }
        ],
        owner_ids={station.serial: station.account_id},
        cipher_keys={station.serial: station.ecc_private_key_hex},
    )
    cloud.set_station_params(station.serial, {_MODE_PARAM: "1"})
    cloud.upload_params(station)
    return cloud


@pytest.fixture
async def fake_station(request: pytest.FixtureRequest) -> AsyncIterator[FakeStation]:
    station = _camera(getattr(request, "param", CAMERA_SN))
    await station.start()
    yield station
    station.stop()


@pytest.fixture
def fake_cloud(fake_station: FakeStation) -> FakeCloud:
    return _camera_cloud(fake_station)


@pytest.fixture(autouse=True)
def _short_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake camera answers no storage query, and its dump never has the actions a write
    waits for: both reads give up soon."""
    monkeypatch.setattr(session_module, "PARAM_SETTLE", 0.2)
    monkeypatch.setattr(session_module, "STORAGE_TIMEOUT", 0.1)
    monkeypatch.setattr(session_module, "SD_INFO_TIMEOUT", 0.1)


class Clock:
    """The time the refresh limit counts in, moved by the test."""

    def __init__(self) -> None:
        self.now = 1000.0


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(homebase, "_loop_time", lambda _hass: clock.now)
    return clock


class Gate:
    """Holds a device-list request after the cloud has answered it, before the library
    takes the answer: the next ``hold`` requests wait for ``release``."""

    def __init__(self) -> None:
        self.hold = 0
        self.held = 0
        self.release = asyncio.Event()


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> Iterator[Gate]:
    gate = Gate()
    # A device-list fetch asks the house list right after the account's own list.
    houses = EufyCloudApi.async_list_houses

    async def held(self: EufyCloudApi, region: str, **kwargs: Any) -> Any:
        if gate.hold:
            gate.hold -= 1
            gate.held += 1
            await gate.release.wait()
        return await houses(self, region, **kwargs)

    monkeypatch.setattr(EufyCloudApi, "async_list_houses", held)
    yield gate
    gate.release.set()


def _device_id(hass: HomeAssistant, entry: ConfigEntry[Any], serial: str = CAMERA_SN) -> str:
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
    assert device is not None
    return device.id


async def _event(client: MockHAClientWebSocket) -> dict[str, Any]:
    async with asyncio.timeout(5):
        message = await client.receive_json()
    assert message["type"] == "event", message
    event: dict[str, Any] = message["event"]
    return event


async def _open(client: MockHAClientWebSocket, device_id: str) -> dict[str, Any]:
    """Subscribe as an opened card does; the payload it gets at once."""
    await client.send_json_auto_id({"type": homebase.WS_HOMEBASE_SUBSCRIBE, "device_id": device_id})
    reply = await client.receive_json()
    assert reply["success"], reply
    return await _event(client)


async def _settle(entry: ConfigEntry[Any]) -> None:
    """Wait for the entry's card refresh, if one runs."""
    task = entry.runtime_data.card_refresh
    if task is not None:
        async with asyncio.timeout(5):
            await task


def _fetches(cloud: FakeCloud) -> int:
    return cloud_calls(cloud).count("devices")


def _away(payload: dict[str, Any], device_id: str) -> dict[str, bool]:
    flags: dict[str, bool] = payload["mode_tables"]["away"]["devices"][device_id]["flags"]
    return flags


def _change_in_the_app(
    cloud: FakeCloud, station: FakeStation, away: str = _RECORD, *, at: float | None = None
) -> None:
    """The camera's Away actions changed in the eufy app: only the cloud's copy shows it."""
    station.params[_camera_type(station)][_AWAY_PARAM] = away
    cloud.upload_params(station, at=at)


async def _write_notification(
    client: MockHAClientWebSocket, device_id: str, mode: str, revision: int, on: bool
) -> dict[str, Any]:
    """Set ``mode``'s Notification action as the card does; the payload of the answer."""
    await client.send_json_auto_id(
        {
            "type": homebase.WS_MODE_TABLE_SET,
            "device_id": device_id,
            "mode": mode,
            "actions": {device_id: {"notification": on}},
            "expect_revision": revision,
        }
    )
    reply = await client.receive_json()
    while reply["type"] == "event":
        reply = await client.receive_json()
    assert reply["success"], reply
    result: dict[str, Any] = reply["result"]
    return result


def _refresh_lines(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == _LOGGER_NAME and "cloud" in r.getMessage()]


# ── when it runs ─────────────────────────────────────────────────────────────


def _config(
    tables: dict[GuardMode, ModeTableView | None], sources: dict[str, ValueSource]
) -> StationConfig:
    return StationConfig(
        revision=1,
        modes=(),
        settable_modes=(),
        guard_mode=None,
        effective_mode=None,
        mode_tables=tables,
        schedule=None,
        schedule_default=None,
        cross_camera=None,
        alarm_volume=None,
        alarm_tone=None,
        time_zone=None,
        time_format=None,
        working_mode=None,
        setting_keys={},
        sources=sources,
    )


def _table(mode: GuardMode, *, reported: bool = True) -> ModeTableView:
    return ModeTableView(mode=mode, devices=(), reported=reported)


@pytest.mark.parametrize("mode", list(GuardMode))
def test_one_table_from_the_cloud_among_reported_ones_is_enough(mode: GuardMode) -> None:
    """Every mode's source is found under the library's key for it."""
    other = GuardMode.HOME if mode is not GuardMode.HOME else GuardMode.AWAY
    tables: dict[GuardMode, ModeTableView | None] = {m: _table(m) for m in (other, mode)}
    sources = {
        f"mode_tables.{other.name.lower()}": ValueSource.P2P,
        f"mode_tables.{mode.name.lower()}": ValueSource.CLOUD,
    }
    assert homebase.shows_cloud_tables(_config(tables, sources), on_demand=False)


def test_a_table_the_camera_never_reported_is_the_clouds_also_after_an_own_write() -> None:
    """The card's own write reads ``p2p`` until eufy lists it."""
    tables: dict[GuardMode, ModeTableView | None] = {
        GuardMode.HOME: _table(GuardMode.HOME),
        GuardMode.AWAY: _table(GuardMode.AWAY, reported=False),
    }
    sources = {"mode_tables.home": ValueSource.P2P, "mode_tables.away": ValueSource.P2P}
    assert homebase.shows_cloud_tables(_config(tables, sources), on_demand=False)


@pytest.mark.parametrize(("on_demand", "expected"), [(True, True), (False, False)])
def test_reported_tables_are_the_clouds_only_for_a_station_reached_on_demand(
    on_demand: bool, expected: bool
) -> None:
    tables: dict[GuardMode, ModeTableView | None] = {
        GuardMode.AWAY: _table(GuardMode.AWAY),
        GuardMode.DISARMED: None,
    }
    # Another field from the cloud does not count.
    sources = {"mode_tables.away": ValueSource.P2P, "modes": ValueSource.CLOUD}
    config = _config(tables, sources)
    assert homebase.shows_cloud_tables(config, on_demand=on_demand) is expected


@pytest.mark.parametrize("on_demand", [True, False])
def test_without_a_table_there_is_nothing_to_fetch(on_demand: bool) -> None:
    empty = _config({GuardMode.AWAY: None}, {"modes": ValueSource.CLOUD})
    assert not homebase.shows_cloud_tables(empty, on_demand=on_demand)
    assert not homebase.shows_cloud_tables(None, on_demand=on_demand)


@pytest.mark.parametrize("fake_station", [CAMERA_SN, *BATTERY_CAMERA_SNS], indirect=True)
@pytest.mark.usefixtures("built_clients")
async def test_a_change_made_in_the_eufy_app_reaches_an_opened_card_as_an_event(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
) -> None:
    """The first event is the held copy; the cloud's changed answer follows as another."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry, fake_station.serial)
    station = entry.runtime_data.coordinators[fake_station.serial].station
    assert station.connects_on_demand is (fake_station.serial in BATTERY_CAMERA_SNS)
    if station.connects_on_demand:  # its start fetches the list by itself
        await wait_until(lambda: entry.runtime_data.eufy.cloud.device_list_source == "fetched")
        await hass.async_block_till_done()
    before = _fetches(fake_cloud)
    _change_in_the_app(fake_cloud, fake_station)

    client = await hass_ws_client(hass)
    first = await _open(client, camera_id)
    assert _away(first, camera_id) == {"record": True, "notification": True}

    changed = await _event(client)
    assert _away(changed, camera_id) == {"record": True, "notification": False}
    assert changed["revision"] != first["revision"]
    assert _fetches(fake_cloud) == before + 1


@pytest.mark.parametrize("modes", [("away",), ("home", "away")])
@pytest.mark.usefixtures("built_clients")
async def test_a_change_in_the_app_shows_after_the_card_wrote_the_modes(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    clock: Clock,
    modes: tuple[str, ...],
) -> None:
    """Eufy lists the card's writes only after the write's own fetch, so the written tables
    still read ``p2p`` when the card opens again."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    writer = await hass_ws_client(hass)
    shown = await _open(writer, camera_id)
    await _settle(entry)
    for mode in modes:
        shown = await _write_notification(writer, camera_id, mode, shown["revision"], False)
        assert shown["sources"][f"mode_tables.{mode}"] == "p2p"
    fake_cloud.upload_params(fake_station)
    # Dated after the writes, as a later change in the app is.
    _change_in_the_app(fake_cloud, fake_station, _RECORD_NOTIFY, at=time.time() + 5)
    clock.now += 60
    before = _fetches(fake_cloud)

    client = await hass_ws_client(hass)
    first = await _open(client, camera_id)
    assert _away(first, camera_id)["notification"] is False
    assert first["sources"]["mode_tables.away"] == "p2p"

    assert _away(await _event(client), camera_id)["notification"] is True
    assert _fetches(fake_cloud) == before + 1


@pytest.mark.usefixtures("built_clients")
async def test_the_first_payload_does_not_wait_for_the_cloud_and_a_burst_shares_one_request(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    gate: Gate,
    clock: Clock,
) -> None:
    """Cards and tabs opened while a request is out share it, however long it takes; the
    minute counts from its end."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    before = _fetches(fake_cloud)
    gate.hold = 5
    tabs = [await hass_ws_client(hass), await hass_ws_client(hass)]

    for client in (*tabs, *tabs):
        await _open(client, camera_id)
    clock.now += homebase.CLOUD_REFRESH_SECONDS * 2
    await _open(tabs[0], camera_id)

    assert (gate.held, _fetches(fake_cloud)) == (1, before + 1)
    gate.release.set()
    await _settle(entry)
    clock.now += 59.9
    await _open(tabs[1], camera_id)
    assert _fetches(fake_cloud) == before + 1


@pytest.mark.usefixtures("built_clients")
async def test_an_open_within_a_minute_of_the_last_refresh_sends_nothing(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    clock: Clock,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    before = _fetches(fake_cloud)
    client = await hass_ws_client(hass)
    assert homebase.CLOUD_REFRESH_SECONDS == 60

    await _open(client, camera_id)
    await _settle(entry)
    clock.now += 59.9
    await _open(client, camera_id)
    await _settle(entry)
    assert _fetches(fake_cloud) == before + 1

    clock.now += 0.1
    await _open(client, camera_id)
    await _settle(entry)
    assert _fetches(fake_cloud) == before + 2


@pytest.mark.usefixtures("built_clients")
async def test_a_camera_that_reports_its_own_actions_needs_no_refresh(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
) -> None:
    """Another value from the cloud's copy (here the mode list) does not count."""
    fake_station.cloud_only_params = set()
    fake_cloud.set_station_params(CAMERA_SN, mode_list_params({GuardMode.CUSTOM_2: "Garden"}))
    entry = await set_up_warm(hass, seed_warm_cache)
    before = _fetches(fake_cloud)

    payload = await _open(await hass_ws_client(hass), _device_id(hass, entry))

    assert payload["sources"]["modes"] == "cloud"
    assert payload["sources"]["mode_tables.away"] == "p2p"
    assert entry.runtime_data.card_refresh is None
    assert _fetches(fake_cloud) == before


@pytest.mark.usefixtures("built_clients")
async def test_a_station_without_a_configuration_yet_starts_no_refresh(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    before = _fetches(fake_cloud)
    monkeypatch.setattr(Station, "config", property(lambda _self: None))
    camera_id = _device_id(hass, entry)
    client = await hass_ws_client(hass)

    payload = await _open(client, camera_id)

    assert payload["mode_tables"] == {}
    await client.send_json_auto_id({"type": homebase.WS_HOMEBASE, "device_id": camera_id})
    assert (await client.receive_json())["success"], "no error followed the first event"
    assert entry.runtime_data.card_refresh is None
    assert _fetches(fake_cloud) == before


@pytest.mark.usefixtures("built_clients")
async def test_a_card_of_an_account_that_is_not_loaded_starts_nothing(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    client = await hass_ws_client(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    before = _fetches(fake_cloud)

    await client.send_json_auto_id({"type": homebase.WS_HOMEBASE_SUBSCRIBE, "device_id": camera_id})

    assert (await client.receive_json())["error"]["code"] == "unavailable"
    assert _fetches(fake_cloud) == before


# ── failures ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "error",
    [FakeCloud.refusal(200, 10000), ProtocolError("the answer has no list")],
    ids=lambda error: type(error).__name__,
)
@pytest.mark.usefixtures("built_clients")
async def test_a_refusing_cloud_leaves_the_card_working_and_counts_for_the_minute(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
    error: EufySecurityError,
) -> None:
    """One DEBUG line without the serial or the account; the card still reads and follows."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    before = _fetches(fake_cloud)
    client = await hass_ws_client(hass)
    fake_cloud.call_errors = [error]
    caplog.clear()  # setup's storage read failed

    await _open(client, camera_id)
    await _settle(entry)
    clock.now += 59.9
    await _open(client, camera_id)
    await _settle(entry)

    assert _fetches(fake_cloud) == before + 1
    (line,) = _refresh_lines(caplog)
    assert line.levelno == logging.DEBUG
    assert line.exc_info is None
    text = line.getMessage()
    assert type(error).__name__ in text
    for private in (CAMERA_SN, redact_serial(CAMERA_SN), SYNTHETIC.email, camera_id):
        assert private not in text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]

    _change_in_the_app(fake_cloud, fake_station)
    clock.now += 0.1
    assert _away(await _open(client, camera_id), camera_id)["notification"] is True
    for _subscription in range(3):
        assert _away(await _event(client), camera_id)["notification"] is False


@pytest.mark.usefixtures("built_clients")
async def test_an_unexpected_error_comes_out_and_counts_for_the_minute(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    seed_warm_cache: Callable[..., None],
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    client = await hass_ws_client(hass)
    requests: list[float] = []

    async def broken(_self: EufySecurity, *, login: bool) -> None:
        assert login is False
        requests.append(clock.now)
        raise ValueError("a bug")

    monkeypatch.setattr(EufySecurity, "async_refresh_cloud_state", broken)

    await _open(client, camera_id)
    with pytest.raises(ValueError, match="a bug"):
        await _settle(entry)
    clock.now += 59.9
    await _open(client, camera_id)
    assert len(requests) == 1

    clock.now += 0.1
    await _open(client, camera_id)
    with pytest.raises(ValueError, match="a bug"):
        await _settle(entry)
    assert len(requests) == 2


@pytest.mark.usefixtures("built_clients")
async def test_no_request_is_sent_while_eufy_throttles_the_account(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The first open meets the throttle; one after the minute, in its hold-off, only logs."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    before = _fetches(fake_cloud)
    client = await hass_ws_client(hass)
    fake_cloud.call_errors = [FakeCloud.refusal(429)]
    await _open(client, camera_id)
    await _settle(entry)
    caplog.clear()

    clock.now += 60
    payload = await _open(client, camera_id)
    await _settle(entry)

    assert _away(payload, camera_id) == {"record": True, "notification": True}
    assert _fetches(fake_cloud) == before + 1
    assert [r.levelno for r in _refresh_lines(caplog)] == [logging.DEBUG]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize(
    "need", [LoginNeed.CACHED_PASSWORD, LoginNeed.PASSWORD_REQUIRED, LoginNeed.REPLACED]
)
async def test_a_card_signs_in_for_no_missing_session(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
    need: LoginNeed,
) -> None:
    """Without a usable session, or after another client ended it, nothing is sent; once
    there is a session again the next open refreshes at once."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    client = await hass_ws_client(hass)
    (eufy,) = built_clients
    session = eufy.cache.cloud_session(fake_cloud.region)
    assert eufy.cloud.cloud_status().login_need is LoginNeed.NONE
    expires = session.get("expires_at")
    if need is LoginNeed.REPLACED:
        eufy.cache.set_replaced()
    else:
        session["expires_at"] = time.time() - 1
    if need is LoginNeed.PASSWORD_REQUIRED:
        eufy.cache.set_password("")
    assert eufy.cloud.cloud_status().login_need is need
    fake_cloud.calls.clear()

    await _open(client, camera_id)
    await _settle(entry)

    assert fake_cloud.calls == []
    (line,) = _refresh_lines(caplog)
    assert line.levelno == logging.DEBUG
    assert "not sent" in line.getMessage()

    session["expires_at"] = expires
    eufy.cache.clear_replaced()
    await _open(client, camera_id)
    await _settle(entry)
    assert cloud_calls(fake_cloud) == ["devices"]


@pytest.mark.parametrize("client_options", [{"cloud_state_refresh": 9999}])
@pytest.mark.usefixtures("built_clients")
async def test_a_card_does_not_renew_a_session_eufy_ended(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No sign-in, no reauth dialog and no repair: the card keeps the held copy, one DEBUG line
    says why, and the next open after the minute asks again."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    client = await hass_ws_client(hass)
    issues = set(ir.async_get(hass).issues)
    fake_cloud.calls.clear()
    fake_cloud.call_errors = [FakeCloud.refusal(401, 401, "ended")]

    payload = await _open(client, camera_id)
    await _settle(entry)
    await hass.async_block_till_done()

    assert cloud_calls(fake_cloud) == ["devices"]
    assert _away(payload, camera_id) == {"record": True, "notification": True}
    (line,) = _refresh_lines(caplog)
    assert (line.levelno, "NoCachedSessionError" in line.getMessage()) == (logging.DEBUG, True)
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    assert set(ir.async_get(hass).issues) == issues

    _change_in_the_app(fake_cloud, fake_station)
    clock.now += 60
    await _open(client, camera_id)
    for _subscription in range(2):
        assert _away(await _event(client), camera_id)["notification"] is False
    assert "login" not in fake_cloud.calls


@pytest.mark.parametrize("client_options", [{"cloud_state_refresh": 9999}])
@pytest.mark.usefixtures("built_clients")
async def test_a_list_without_every_sign_in_scope_is_not_logged_as_a_whole_one(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The scope that answered brings its change; the other one keeps its devices."""
    chime = "T8023P0000000011"
    fake_cloud.region_devices["us"] = [
        {"device_sn": chime, "device_type": 0, "device_name": "Hall"}
    ]
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    entries = EufyCloudApi._house_entries

    async def us_ended(self: EufyCloudApi, region: str, *args: Any, **kwargs: Any) -> Any:
        if region == "us":
            fake_cloud.call_errors = [FakeCloud.refusal(401, 401, "ended")]
        return await entries(self, region, *args, **kwargs)

    monkeypatch.setattr(EufyCloudApi, "_house_entries", us_ended)
    fake_cloud.calls.clear()
    _change_in_the_app(fake_cloud, fake_station)
    client = await hass_ws_client(hass)

    await _open(client, camera_id)
    assert _away(await _event(client), camera_id)["notification"] is False
    await _settle(entry)

    assert not [call for call in fake_cloud.calls if call.startswith("login")]
    (line,) = _refresh_lines(caplog)
    assert line.levelno == logging.DEBUG
    assert "answered in part, 1 sign-in scope(s) left out" in line.getMessage()
    assert chime in entry.runtime_data.eufy.listed_devices


@pytest.mark.usefixtures("built_clients")
async def test_a_saved_list_that_stands_in_is_not_logged_as_an_answer(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    fake_cloud.call_errors = [CommunicationError("down")]

    await _open(client, _device_id(hass, entry))
    await _settle(entry)

    (line,) = _refresh_lines(caplog)
    assert (line.levelno, "not answered" in line.getMessage()) == (logging.DEBUG, True)


# ── the entry's lifetime ─────────────────────────────────────────────────────


@pytest.mark.usefixtures("built_clients")
async def test_unloading_the_entry_cancels_a_request_in_flight(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    seed_warm_cache: Callable[..., None],
    gate: Gate,
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    gate.hold = 1
    await _open(client, _device_id(hass, entry))
    task = entry.runtime_data.card_refresh
    assert task is not None and not task.done()
    caplog.clear()  # setup's storage read failed
    unhandled: list[dict[str, Any]] = []
    hass.loop.set_exception_handler(lambda _loop, context: unhandled.append(context))

    async with asyncio.timeout(5):
        assert await hass.config_entries.async_unload(entry.entry_id)

    assert task.cancelled()
    assert not [t for t in asyncio.all_tasks() if t.get_name() == task.get_name()]
    gate.release.set()
    await hass.async_block_till_done()
    assert unhandled == []
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert _refresh_lines(caplog) == []


@pytest.mark.usefixtures("built_clients")
async def test_a_card_left_open_over_a_reload_refreshes_under_the_same_limit(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    clock: Clock,
) -> None:
    """A reload starts from the saved list. Within the minute it sends nothing, so a list
    that reloads the entry on each fetch cannot make a loop; after it, one request."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    client = await hass_ws_client(hass)
    await _open(client, camera_id)
    await _settle(entry)
    before = _fetches(fake_cloud)
    _change_in_the_app(fake_cloud, fake_station)

    clock.now += 59.9
    assert await hass.config_entries.async_reload(entry.entry_id)
    await _settle(entry)
    assert _away(await _event(client), camera_id)["notification"] is True
    assert _fetches(fake_cloud) == before

    clock.now += 0.1
    assert await hass.config_entries.async_reload(entry.entry_id)
    await _settle(entry)
    assert _away(await _event(client), camera_id)["notification"] is True
    assert _away(await _event(client), camera_id)["notification"] is False
    assert _fetches(fake_cloud) == before + 1


@pytest.mark.usefixtures("built_clients")
async def test_a_request_a_reload_cancelled_is_made_again_after_it(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    gate: Gate,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    client = await hass_ws_client(hass)
    _change_in_the_app(fake_cloud, fake_station)
    gate.hold = 1
    await _open(client, camera_id)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await _settle(entry)

    assert _away(await _event(client), camera_id)["notification"] is True
    assert _away(await _event(client), camera_id)["notification"] is False


@pytest.mark.usefixtures("built_clients")
async def test_a_list_that_reloads_the_entry_on_each_fetch_makes_no_loop(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another firmware in every answer reloads the entry; the card left open does not ask
    again until the minute is over."""
    houses = EufyCloudApi.async_list_houses
    versions = itertools.count(1)

    async def next_firmware(self: EufyCloudApi, region: str, **kwargs: Any) -> Any:
        fake_cloud.devices[0]["main_sw_version"] = f"1.0.{next(versions)}"
        return await houses(self, region, **kwargs)

    fake_cloud.devices[0]["main_sw_version"] = "1.0.0"
    entry = await set_up_warm(hass, seed_warm_cache)
    monkeypatch.setattr(EufyCloudApi, "async_list_houses", next_firmware)
    before = _fetches(fake_cloud)
    client = await hass_ws_client(hass)
    # The saved list says 1.0.0, eufy's 1.0.1.
    fake_cloud.devices[0]["main_sw_version"] = f"1.0.{next(versions)}"
    loaded = entry.runtime_data

    await _open(client, _device_id(hass, entry))
    await wait_until(
        lambda: entry.state is ConfigEntryState.LOADED and entry.runtime_data is not loaded
    )
    await hass.async_block_till_done()
    await _event(client)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.card_refresh is None
    assert _fetches(fake_cloud) == before + 1


@pytest.mark.parametrize("together", [False, True])
async def test_two_accounts_share_neither_the_request_nor_the_limit(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    monkeypatch: pytest.MonkeyPatch,
    gate: Gate,
    together: bool,
) -> None:
    """Each account's card makes its own request, right after the other's or while the
    other's is still out."""
    other = _camera(OTHER_CAMERA_SN)
    await other.start()
    accounts = {
        SYNTHETIC.email: (fake_station, fake_cloud),
        OTHER_EMAIL: (other, _camera_cloud(other)),
    }

    def build(hass: HomeAssistant, email: str, password: str | None, **kwargs: Any) -> Any:
        station, cloud = accounts[email]
        del kwargs["station_hosts"]
        return build_eufy_security(
            email=email,
            store=runtime.cache_store(hass, email),
            cloud=cloud,
            stations={station.serial: station},
            password=password,
            include=kwargs.pop("stations"),
            **kwargs,
        )

    monkeypatch.setattr(runtime, "build_client", build)
    try:
        entries = []
        for email, (_station, cloud) in accounts.items():
            stamp_product_codes(cloud)
            key = runtime.store_key(email)
            data = warm_store(email=email, cloud=cloud).data
            hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": data}
            entry = add_entry(hass, email=email)
            assert await setup_entry(hass, entry)
            entries.append(entry)
        before = [_fetches(cloud) for _station, cloud in accounts.values()]
        client = await hass_ws_client(hass)
        gate.hold = len(entries) if together else 0

        for entry, (station, _cloud) in zip(entries, accounts.values(), strict=True):
            await _open(client, _device_id(hass, entry, station.serial))
            if not together:
                await _settle(entry)
        if together:
            await wait_until(lambda: gate.held == len(entries))
            gate.release.set()
            for entry in entries:
                await _settle(entry)

        after = [_fetches(cloud) for _station, cloud in accounts.values()]
        assert after == [count + 1 for count in before]
        for entry in entries:
            assert await hass.config_entries.async_unload(entry.entry_id)
            assert entry.state is ConfigEntryState.NOT_LOADED
    finally:
        other.stop()


# ── with a write of the card ─────────────────────────────────────────────────


@pytest.mark.usefixtures("built_clients")
async def test_a_list_older_than_a_write_does_not_undo_it_on_the_card(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    gate: Gate,
) -> None:
    """A write made while the refresh is out succeeds, and the refresh's answer from before
    it, landing after, leaves the written value."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    client = await hass_ws_client(hass)
    gate.hold = 1
    first = await _open(client, camera_id)
    assert gate.held == 1

    written = await _write_notification(client, camera_id, "away", first["revision"], False)
    assert _away(written, camera_id)["notification"] is False

    gate.release.set()
    await _settle(entry)
    await client.send_json_auto_id({"type": homebase.WS_HOMEBASE, "device_id": camera_id})
    shown = await client.receive_json()
    while shown["type"] == "event":
        assert _away(shown["event"], camera_id)["notification"] is False
        shown = await client.receive_json()
    assert _away(shown["result"], camera_id)["notification"] is False
    assert json.dumps(shown).count(CAMERA_SN) == 0
