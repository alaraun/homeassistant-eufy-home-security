"""The cloud refresh an opened HomeBase card starts for a station whose mode tables come from
eufy's cloud: when it runs, what it shares and how it ends. Library fakes end to end."""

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
from eufy_home_security import EufySecurity, GuardMode, LoginNeed, Station, redact_serial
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
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator

from custom_components.eufy_home_security import homebase, runtime
from custom_components.eufy_home_security.const import DOMAIN

# A T8400 Indoor Cam on its own, as its own station.
CAMERA_SN: Final = "T8400P0000000001"
OTHER_CAMERA_SN: Final = "T8400P0000000002"
OTHER_EMAIL: Final = "other@example.com"
_CAMERA_TYPE: Final = 30
# The parameters of the guard mode and of the camera's Home and Away actions.
_MODE_PARAM: Final = 1224
_HOME_PARAM: Final = 1225
_AWAY_PARAM: Final = 1239
_RECORD: Final = "1"
_RECORD_NOTIFY: Final = "9"
_LOGGER_NAME: Final = homebase.__name__


def _camera(serial: str) -> FakeStation:
    """A camera on its own that reports its mode, but its actions only to the cloud."""
    params = {_MODE_PARAM: "1", _HOME_PARAM: _RECORD_NOTIFY, _AWAY_PARAM: _RECORD_NOTIFY}
    station = FakeStation(serial=serial, guard_mode=1, params={_CAMERA_TYPE: params})
    station.cloud_only_params = {_HOME_PARAM, _AWAY_PARAM}
    return station


def _camera_cloud(station: FakeStation) -> FakeCloud:
    """A cloud that lists ``station`` with the actions it uploaded."""
    cloud = FakeCloud(
        devices=[
            {
                "device_sn": station.serial,
                "device_type": _CAMERA_TYPE,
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
    cloud.upload_params(station)
    return cloud


@pytest.fixture
async def fake_station() -> AsyncIterator[FakeStation]:
    station = _camera(CAMERA_SN)
    await station.start()
    yield station
    station.stop()


@pytest.fixture
def fake_cloud(fake_station: FakeStation) -> FakeCloud:
    return _camera_cloud(fake_station)


@pytest.fixture(autouse=True)
def _short_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake camera answers no storage query: the setup's read gives up at once."""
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
    station.params[_CAMERA_TYPE][_AWAY_PARAM] = away
    cloud.upload_params(station, at=at)


def _refresh_lines(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == _LOGGER_NAME and "cloud" in r.getMessage()]


# ── when it runs ─────────────────────────────────────────────────────────────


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
    camera_id = _device_id(hass, entry)
    before = _fetches(fake_cloud)
    _change_in_the_app(fake_cloud, fake_station)

    client = await hass_ws_client(hass)
    first = await _open(client, camera_id)
    assert _away(first, camera_id) == {"record": True, "notification": True}

    changed = await _event(client)
    assert _away(changed, camera_id) == {"record": True, "notification": False}
    assert changed["revision"] != first["revision"]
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
    """Cards and tabs opened while a request is out share it, however long it takes."""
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


@pytest.mark.usefixtures("built_clients")
async def test_a_refusing_cloud_leaves_the_card_working_and_counts_for_the_minute(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One DEBUG line without the serial or the account; the card still reads and follows."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    before = _fetches(fake_cloud)
    client = await hass_ws_client(hass)
    fake_cloud.call_errors = [FakeCloud.refusal(200, 10000)]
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
    assert "CloudApiError" in text
    for private in (CAMERA_SN, redact_serial(CAMERA_SN), SYNTHETIC.email, camera_id):
        assert private not in text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]

    _change_in_the_app(fake_cloud, fake_station)
    clock.now += 0.1
    assert _away(await _open(client, camera_id), camera_id)["notification"] is True
    for _subscription in range(3):
        assert _away(await _event(client), camera_id)["notification"] is False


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


async def test_a_card_never_signs_in(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without a usable session the library would sign in for the list: nothing is sent,
    and once there is a session again the next open refreshes at once."""
    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = _device_id(hass, entry)
    client = await hass_ws_client(hass)
    (eufy,) = built_clients
    session = eufy.cache.cloud_session(fake_cloud.region)
    assert eufy.cloud.cloud_status().login_need is LoginNeed.NONE
    session["expires_at"], expires = time.time() - 1, session.get("expires_at")
    assert eufy.cloud.cloud_status().login_need is LoginNeed.CACHED_PASSWORD
    fake_cloud.calls.clear()

    await _open(client, camera_id)
    await _settle(entry)

    assert fake_cloud.calls == []
    assert [r.levelno for r in _refresh_lines(caplog)] == [logging.DEBUG]

    session["expires_at"] = expires
    await _open(client, camera_id)
    await _settle(entry)
    assert cloud_calls(fake_cloud) == ["devices"]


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


async def test_two_accounts_do_not_share_the_limit(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each account's card makes its own request, right after the other's."""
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

        for entry, (station, _cloud) in zip(entries, accounts.values(), strict=True):
            await _open(client, _device_id(hass, entry, station.serial))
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

    await client.send_json_auto_id(
        {
            "type": homebase.WS_MODE_TABLE_SET,
            "device_id": camera_id,
            "mode": "away",
            "actions": {camera_id: {"notification": False}},
            "expect_revision": first["revision"],
        }
    )
    reply = await client.receive_json()
    while reply["type"] == "event":
        reply = await client.receive_json()
    assert reply["success"], reply
    assert _away(reply["result"], camera_id)["notification"] is False

    gate.release.set()
    await _settle(entry)
    await client.send_json_auto_id({"type": homebase.WS_HOMEBASE, "device_id": camera_id})
    shown = await client.receive_json()
    while shown["type"] == "event":
        assert _away(shown["event"], camera_id)["notification"] is False
        shown = await client.receive_json()
    assert _away(shown["result"], camera_id)["notification"] is False
    assert json.dumps(shown).count(CAMERA_SN) == 0
