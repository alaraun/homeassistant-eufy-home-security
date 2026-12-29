"""The MAC address of eufy's device list on the devices' registry rows.

Set up end to end on the library's fakes. A row carries its own device's address and never
one that several devices name; no address ever joins two rows, renames one or moves one,
and none reaches the diagnostics download or the log. The library's cached device list
holds no address, so most tests have setup fetch the list, and a list fetched later is
looked at on a timer, at the refresh button and at the unload.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any, Final

import pytest
from conftest import (
    SENSOR_SN,
    add_entry,
    add_motion_sensor,
    advance_to_poll,
    cloud_calls,
    entity_id_for,
    set_up_warm,
    setup_entry,
)
from eufy_home_security import CloudDevice, EufySecurity
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation, camera_device
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry, async_capture_events
from pytest_homeassistant.components.diagnostics import _get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.eufy_home_security import mac_address, runtime
from custom_components.eufy_home_security.const import (
    DOMAIN,
    MAC_SYNC_INTERVAL_SECONDS,
    REFRESH_DEVICE_LIST_KEY,
)
from custom_components.eufy_home_security.mac_address import mac_connections

# Made-up, locally administered addresses, as the device list writes them.
STATION_RAW: Final = "02000000A001"
CAMERA_RAW: Final = "02:00:00:00:A0:02"
SENSOR_RAW: Final = "02000000a003"
STATION_MAC: Final = (dr.CONNECTION_NETWORK_MAC, "02:00:00:00:a0:01")
CAMERA_MAC: Final = (dr.CONNECTION_NETWORK_MAC, "02:00:00:00:a0:02")
SENSOR_MAC: Final = (dr.CONNECTION_NETWORK_MAC, "02:00:00:00:a0:03")
CHIME_SN: Final = "T8023P0000000011"
NEW_SENSOR_SN: Final = "T8910P0000000002"
# Any of them, in any written form.
_ADDRESS: Final = re.compile(r"02[:.-]?00[:.-]?00[:.-]?00[:.-]?a0[:.-]?0[123]", re.IGNORECASE)


def _list_macs(cloud: FakeCloud, macs: dict[str, object]) -> None:
    """Have the device list name ``macs`` by serial, and no address for any other device."""
    for device in cloud.devices:
        device.pop("wifi_mac", None)
        if device["device_sn"] in macs:
            device["wifi_mac"] = macs[device["device_sn"]]


def _row(hass: HomeAssistant, entry: MockConfigEntry, serial: str) -> dr.DeviceEntry:
    row = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
    assert row is not None, serial
    return row


def _customise(hass: HomeAssistant, row: dr.DeviceEntry, name: str = "Mine") -> str:
    """Name the row and put it in an area, as the user does; returns the area's id."""
    area = ar.async_get(hass).async_get_or_create("Garden")
    dr.async_get(hass).async_update_device(row.id, name_by_user=name, area_id=area.id)
    return area.id


async def _set_up_fetched(
    hass: HomeAssistant, seed_warm_cache: Callable[..., None]
) -> MockConfigEntry:
    """Set the account up on a device list the setup fetches."""
    seed_warm_cache()
    entry = add_entry(hass)
    runtime.request_rescan_at_setup(hass, entry.entry_id)
    assert await setup_entry(hass, entry)
    assert entry.runtime_data.eufy.device_list_source == "fetched"
    return entry


async def _set_up_again(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    seed_warm_cache: Callable[..., None],
    *,
    fetch: bool = True,
) -> None:
    """The next setup after a restart, on a list it fetches or on the cached one."""
    await _unload(hass, entry)
    # What a restart does: no row of the entry counts as registered in this run.
    dr.async_get(hass)._live_device_ids.clear()
    seed_warm_cache()
    if fetch:
        runtime.request_rescan_at_setup(hass, entry.entry_id)
    assert await setup_entry(hass, entry)
    source = entry.runtime_data.eufy.device_list_source
    assert source == ("fetched" if fetch else "cache")


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def _press_refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    button = entity_id_for(hass, "button", entry.entry_id, REFRESH_DEVICE_LIST_KEY)
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)


def _refuse_station_writes(hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch) -> None:
    """Have the registry refuse every write of the station's connections, as for a
    connection another row holds: the error names the address and the whole row."""
    registry = dr.async_get(hass)
    write = registry.async_update_device

    def refuse(device_id: str, **changes: Any) -> dr.DeviceEntry | None:
        row = registry.async_get(device_id)
        assert isinstance(row, dr.DeviceEntry)
        if "new_connections" in changes and (DOMAIN, SYNTHETIC.station_sn) in row.identifiers:
            raise dr.DeviceConnectionCollisionError({STATION_MAC}, row)
        return write(device_id, **changes)

    monkeypatch.setattr(registry, "async_update_device", refuse)


def _assert_quiet(caplog: pytest.LogCaptureFixture, *, passes: int) -> None:
    """One debug line per pass with the error's type; no address, no serial, no traceback."""
    ours = [r for r in caplog.records if r.name == mac_address.__name__]
    assert [r.levelno for r in ours] == [logging.DEBUG] * passes
    assert all("DeviceConnectionCollisionError" in r.getMessage() for r in ours)
    assert not _ADDRESS.search(caplog.text)
    assert SYNTHETIC.station_sn not in caplog.text
    assert "Traceback" not in caplog.text


def _connection_writes(events: list[Event[Any]], row: dr.DeviceEntry) -> int:
    """How many of the registry's ``events`` wrote ``row``'s connections."""
    return sum(
        e.data["device_id"] == row.id and "connections" in e.data.get("changes", {}) for e in events
    )


def _device(serial: str, mac: object) -> CloudDevice:
    return CloudDevice.from_api({"device_sn": serial, "wifi_mac": mac})


# ── the value ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw", ["02000000A001", "02000000a001", "02:00:00:00:A0:01", "02-00-00-00-a0-01"]
)
def test_every_written_form_gives_the_same_connection(raw: str) -> None:
    assert mac_connections([_device("A", raw)]) == {"A": {STATION_MAC}}


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "none",
        "02000000a0",
        "02000000a00102",
        "02000000a0zz",
        "02 00 00 00 a0 01",
        "000000000000",
        "00:00:00:00:00:00",
        "ffffffffffff",
        "FF:FF:FF:FF:FF:FF",
        "01005e000001",
        "33:33:00:00:00:01",
    ],
)
def test_a_value_that_is_no_devices_address_gives_none(raw: object) -> None:
    """Not 12 hex digits, all zeros, the broadcast and the group addresses."""
    devices = [_device("A", raw), _device("B", CAMERA_RAW)]
    assert mac_connections(devices) == {"A": set(), "B": {CAMERA_MAC}}


@pytest.mark.parametrize("raw", [None, 42])
def test_a_record_that_names_no_address_is_left_out(raw: object) -> None:
    """Two of them are no two devices of one address either."""
    assert mac_connections([_device("A", raw), _device("B", raw)]) == {}


def test_an_address_several_devices_name_goes_to_none_of_them() -> None:
    """Compared as normalised; a third device keeps its own."""
    devices = [
        _device("A", "02000000A001"),
        _device("B", "02:00:00:00:a0:01"),
        _device("C", CAMERA_RAW),
    ]
    assert mac_connections(devices) == {"A": set(), "B": set(), "C": {CAMERA_MAC}}


# ── the rows ─────────────────────────────────────────────────────────────────


async def test_a_station_and_its_paired_devices_show_their_addresses(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A device the list names no address for has none, and neither has the account device."""
    add_motion_sensor(fake_station, fake_cloud)
    _list_macs(fake_cloud, {SYNTHETIC.station_sn: STATION_RAW, SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await _set_up_fetched(hass, seed_warm_cache)

    assert _row(hass, entry, SYNTHETIC.station_sn).connections == {STATION_MAC}
    camera = _row(hass, entry, SYNTHETIC.camera_sn)
    assert camera.connections == {CAMERA_MAC}
    assert camera.identifiers == {(DOMAIN, SYNTHETIC.camera_sn)}
    assert _row(hass, entry, SENSOR_SN).connections == set()
    assert _row(hass, entry, entry.entry_id).connections == set()
    await _unload(hass, entry)


async def test_devices_that_name_one_address_stay_apart_without_it(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    add_motion_sensor(fake_station, fake_cloud)
    _list_macs(
        fake_cloud,
        {
            SYNTHETIC.station_sn: STATION_RAW,
            SYNTHETIC.camera_sn: STATION_MAC[1],
            SENSOR_SN: SENSOR_RAW,
        },
    )
    entry = await _set_up_fetched(hass, seed_warm_cache)

    station = _row(hass, entry, SYNTHETIC.station_sn)
    camera = _row(hass, entry, SYNTHETIC.camera_sn)
    assert station.id != camera.id
    assert (station.connections, camera.connections) == (set(), set())
    assert _row(hass, entry, SENSOR_SN).connections == {SENSOR_MAC}
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("chime_raw", "expected"), [(SENSOR_RAW, {CAMERA_MAC}), ("02000000a002", set())]
)
async def test_a_chimes_address_is_never_a_doorbells(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    chime_raw: str,
    expected: set[tuple[str, str]],
) -> None:
    """A chime has no device of its own: its address shows nowhere, and one it shares with
    a paired device is not shown there either."""
    fake_cloud.devices.append({"device_sn": CHIME_SN, "device_type": 0, "device_name": "Hall"})
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW, CHIME_SN: chime_raw})
    entry = await _set_up_fetched(hass, seed_warm_cache)

    registry = dr.async_get(hass)
    assert registry.async_get_device_by_identifier((DOMAIN, CHIME_SN), entry.entry_id) is None
    rows = dr.async_entries_for_config_entry(registry, entry.entry_id)
    shown = {connection for row in rows for connection in row.connections}
    assert shown == expected
    await _unload(hass, entry)


async def test_a_row_without_an_address_gains_it_and_keeps_the_users_settings(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The row, its name, area, station and entities stay; the next setup changes nothing."""
    entry = await set_up_warm(hass, seed_warm_cache)
    before = _row(hass, entry, SYNTHETIC.camera_sn)
    assert before.connections == set()
    area_id = _customise(hass, before)
    entities = er.async_get(hass)
    entity_ids = {e.entity_id for e in er.async_entries_for_device(entities, before.id)}
    assert entity_ids

    writes: list[Event[Any]] = async_capture_events(hass, dr.EVENT_DEVICE_REGISTRY_UPDATED)
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW})
    await _set_up_again(hass, entry, seed_warm_cache)
    assert _connection_writes(writes, before) == 1

    after = _row(hass, entry, SYNTHETIC.camera_sn)
    assert after.connections == {CAMERA_MAC}
    assert (after.id, after.name, after.name_by_user, after.area_id, after.via_device_id) == (
        before.id,
        before.name,
        "Mine",
        area_id,
        before.via_device_id,
    )
    assert {e.entity_id for e in er.async_entries_for_device(entities, after.id)} == entity_ids

    await _set_up_again(hass, entry, seed_warm_cache)
    assert _connection_writes(writes, before) == 1
    await _unload(hass, entry)


@pytest.mark.parametrize("router_first", [True, False])
async def test_a_routers_device_with_the_address_stays_a_device_of_its_own(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    router_first: bool,
) -> None:
    """Neither row takes anything of the other, and the router's goes without ours."""
    registry = dr.async_get(hass)
    router = MockConfigEntry(domain="router", state=ConfigEntryState.LOADED)
    router.add_to_hass(hass)

    def add_client() -> dr.DeviceEntry:
        return registry.async_get_or_create(
            config_entry_id=router.entry_id,
            identifiers={("router", "client-17")},
            connections={CAMERA_MAC},
            name="client-17",
            manufacturer="Router",
        )

    client = add_client() if router_first else None
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await _set_up_fetched(hass, seed_warm_cache)
    ours = _row(hass, entry, SYNTHETIC.camera_sn)
    if client is None:
        client = add_client()

    assert ours.connections == client.connections == {CAMERA_MAC}
    assert registry.async_get(client.id) == client
    assert (client.name, client.manufacturer) == ("client-17", "Router")
    assert client.identifiers == {("router", "client-17")}
    assert _row(hass, entry, SYNTHETIC.camera_sn) == ours
    assert (ours.name, ours.manufacturer, ours.config_entry_id) == ("Front", "eufy", entry.entry_id)
    station = _row(hass, entry, SYNTHETIC.station_sn)
    assert ours.via_device_id == station.id

    assert await hass.config_entries.async_remove(router.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get(client.id) is None
    assert _row(hass, entry, SYNTHETIC.camera_sn) == ours
    await _unload(hass, entry)


async def test_a_changed_address_replaces_the_old_one_and_an_emptied_one_goes(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A connection of another type, which this integration never writes, stays."""
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await _set_up_fetched(hass, seed_warm_cache)
    row = _row(hass, entry, SYNTHETIC.camera_sn)
    other = (dr.CONNECTION_BLUETOOTH, "02:00:00:00:B0:01")
    dr.async_get(hass).async_update_device(row.id, new_connections={CAMERA_MAC, other})

    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: SENSOR_RAW})
    await _set_up_again(hass, entry, seed_warm_cache)
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {SENSOR_MAC, other}

    writes: list[Event[Any]] = async_capture_events(hass, dr.EVENT_DEVICE_REGISTRY_UPDATED)
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: ""})
    await _set_up_again(hass, entry, seed_warm_cache)
    assert _connection_writes(writes, row) == 1
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {other}
    assert _row(hass, entry, SYNTHETIC.camera_sn).id == row.id
    await _unload(hass, entry)


async def test_two_devices_that_swap_addresses_keep_their_rows(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    _list_macs(fake_cloud, {SYNTHETIC.station_sn: STATION_RAW, SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await _set_up_fetched(hass, seed_warm_cache)
    ids = [_row(hass, entry, s).id for s in (SYNTHETIC.station_sn, SYNTHETIC.camera_sn)]

    _list_macs(fake_cloud, {SYNTHETIC.station_sn: CAMERA_RAW, SYNTHETIC.camera_sn: STATION_RAW})
    await _set_up_again(hass, entry, seed_warm_cache)

    station = _row(hass, entry, SYNTHETIC.station_sn)
    camera = _row(hass, entry, SYNTHETIC.camera_sn)
    assert [station.id, camera.id] == ids
    assert (station.connections, camera.connections) == ({CAMERA_MAC}, {STATION_MAC})
    await _unload(hass, entry)


@pytest.mark.parametrize("old_listed", [True, False], ids=["still_listed", "gone"])
async def test_a_new_device_with_a_known_rows_address_gets_a_row_of_its_own(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    old_listed: bool,
) -> None:
    """It takes the address, never the other device's row, name or area."""
    add_motion_sensor(fake_station, fake_cloud)
    _list_macs(fake_cloud, {SENSOR_SN: SENSOR_RAW})
    entry = await _set_up_fetched(hass, seed_warm_cache)
    old = _row(hass, entry, SENSOR_SN)
    _customise(hass, old)

    if not old_listed:
        fake_cloud.devices[:] = [d for d in fake_cloud.devices if d["device_sn"] != SENSOR_SN]
    # First on the list, so it registers before the row that holds its address.
    fake_cloud.devices.insert(
        1,
        camera_device(NEW_SENSOR_SN, station_sn=fake_station.serial, channel=2, name="Gate"),
    )
    _list_macs(fake_cloud, {NEW_SENSOR_SN: SENSOR_RAW})
    await _set_up_again(hass, entry, seed_warm_cache)

    new = _row(hass, entry, NEW_SENSOR_SN)
    assert new.id != old.id
    assert (new.identifiers, new.connections) == ({(DOMAIN, NEW_SENSOR_SN)}, {SENSOR_MAC})
    assert (new.name, new.name_by_user, new.area_id) == ("Gate", None, None)
    kept = dr.async_get(hass).async_get(old.id)
    if old_listed:
        assert isinstance(kept, dr.DeviceEntry)
        assert (kept.name_by_user, kept.connections) == ("Mine", set())
    else:
        assert kept is None
    await _unload(hass, entry)


@pytest.mark.parametrize("listed", ["cached", "without_the_address", "empty"])
async def test_a_list_that_names_no_address_leaves_the_rows_as_they_are(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    listed: str,
) -> None:
    """A restart on the library's cached list, which holds none, and a fetched list
    without the field or without any device."""
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await _set_up_fetched(hass, seed_warm_cache)
    if listed == "without_the_address":
        _list_macs(fake_cloud, {})
    elif listed == "empty":
        fake_cloud.devices.clear()
    await _set_up_again(hass, entry, seed_warm_cache, fetch=listed != "cached")

    for device in entry.runtime_data.eufy.listed_devices.values():
        assert device.mac_address is None
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {CAMERA_MAC}
    await _unload(hass, entry)


async def test_a_disabled_devices_old_address_goes_to_the_device_that_names_it_now(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A row the user disabled is kept current too, so it holds up no other one's address."""
    add_motion_sensor(fake_station, fake_cloud)
    _list_macs(fake_cloud, {SENSOR_SN: SENSOR_RAW})
    entry = await _set_up_fetched(hass, seed_warm_cache)
    dr.async_get(hass).async_update_device(
        _row(hass, entry, SENSOR_SN).id, disabled_by=dr.DeviceEntryDisabler.USER
    )

    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: SENSOR_RAW})
    await _set_up_again(hass, entry, seed_warm_cache)
    disabled = _row(hass, entry, SENSOR_SN)
    assert (disabled.disabled_by, disabled.connections) == (dr.DeviceEntryDisabler.USER, set())
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {SENSOR_MAC}
    await _unload(hass, entry)


async def test_a_serial_is_read_from_this_integrations_identifier_only(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW})
    seed_warm_cache()
    entry = add_entry(hass)
    other = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("other", SYNTHETIC.camera_sn)}
    )
    runtime.request_rescan_at_setup(hass, entry.entry_id)
    assert await setup_entry(hass, entry)

    kept = dr.async_get(hass).async_get(other.id)
    assert isinstance(kept, dr.DeviceEntry)
    assert kept.connections == set()
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {CAMERA_MAC}
    await _unload(hass, entry)


# ── when ─────────────────────────────────────────────────────────────────────


async def test_the_refresh_button_shows_the_addresses_at_once(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await set_up_warm(hass, seed_warm_cache)
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == set()

    await _press_refresh(hass, entry)
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {CAMERA_MAC}
    await _unload(hass, entry)


async def test_the_librarys_own_list_refresh_shows_the_addresses_soon_after(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A refresh that changes no device reports nothing; the next look takes its addresses.
    After the unload nothing looks any more."""
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await set_up_warm(hass, seed_warm_cache)
    eufy = entry.runtime_data.eufy
    await eufy.async_refresh_cloud_state()
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == set()

    await advance_to_poll(hass, MAC_SYNC_INTERVAL_SECONDS + 1)
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {CAMERA_MAC}

    row = _row(hass, entry, SYNTHETIC.camera_sn)
    await _unload(hass, entry)
    dr.async_get(hass).async_update_device(row.id, new_connections=set())
    await advance_to_poll(hass, 2 * MAC_SYNC_INTERVAL_SECONDS + 1)
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == set()


def test_the_librarys_list_is_looked_at_often() -> None:
    """docs/usage.md § MAC address counts on it: the hourly fetch plus a few minutes."""
    assert MAC_SYNC_INTERVAL_SECONDS <= 10 * 60


async def test_a_press_that_reloads_the_entry_shows_the_known_devices_addresses(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The press finds a new device; the reload builds from the cached list, without
    addresses, so the new one has none yet."""
    entry = await set_up_warm(hass, seed_warm_cache)
    add_motion_sensor(fake_station, fake_cloud)
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW, SENSOR_SN: SENSOR_RAW})
    written_in: list[ConfigEntryState] = []

    @callback
    def note_state(event: Event[Any]) -> None:
        if "connections" in event.data.get("changes", {}):
            written_in.append(entry.state)

    unsub = hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, note_state)
    await _press_refresh(hass, entry)
    await hass.async_block_till_done()
    unsub()
    # By the press itself, not by the unload of the reload.
    assert written_in == [ConfigEntryState.LOADED]
    assert entry.runtime_data.eufy is built_clients[1]
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {CAMERA_MAC}
    assert _row(hass, entry, SENSOR_SN).connections == set()
    await _press_refresh(hass, entry)
    assert _row(hass, entry, SENSOR_SN).connections == {SENSOR_MAC}
    await _unload(hass, entry)


async def test_a_list_refresh_that_reloads_the_entry_shows_its_addresses(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The next client starts from the cached list: the unload takes the addresses, and
    asks for no reload of its own."""
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await set_up_warm(hass, seed_warm_cache)
    camera = next(d for d in fake_cloud.devices if d["device_sn"] == SYNTHETIC.camera_sn)
    camera["main_sw_version"] = "9.9.9"
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    await hass.async_block_till_done()

    assert len(built_clients) == 2
    assert entry.runtime_data.eufy is built_clients[1]
    assert entry.runtime_data.eufy.device_list_source == "cache"
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {CAMERA_MAC}
    await _unload(hass, entry)


async def test_the_unload_of_a_disabled_entry_shows_the_addresses_and_ends_it(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await set_up_warm(hass, seed_warm_cache)
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    caplog.clear()
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    row = _row(hass, entry, SYNTHETIC.camera_sn)
    assert row.disabled_by is dr.DeviceEntryDisabler.CONFIG_ENTRY
    assert row.connections == {CAMERA_MAC}
    assert len(built_clients) == 1
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_the_unload_of_a_removed_entry_brings_no_device_back(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await set_up_warm(hass, seed_warm_cache)
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    caplog.clear()
    assert await hass.config_entries.async_remove(entry.entry_id) == {"require_restart": False}
    await hass.async_block_till_done()

    assert dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id) == []
    assert len(built_clients) == 1
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_a_device_removed_before_the_unload_stays_removed(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The others still get their addresses."""
    _list_macs(fake_cloud, {SYNTHETIC.station_sn: STATION_RAW, SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await set_up_warm(hass, seed_warm_cache)
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    registry = dr.async_get(hass)
    registry.async_remove_device(_row(hass, entry, SYNTHETIC.camera_sn).id)
    caplog.clear()
    await _unload(hass, entry)

    camera = (DOMAIN, SYNTHETIC.camera_sn)
    assert registry.async_get_device_by_identifier(camera, entry.entry_id) is None
    assert _row(hass, entry, SYNTHETIC.station_sn).connections == {STATION_MAC}
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_a_stop_of_home_assistant_writes_no_row(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Home Assistant unloads no entry when it stops; the next run's list has the address."""
    _list_macs(fake_cloud, {SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await set_up_warm(hass, seed_warm_cache)
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    row = _row(hass, entry, SYNTHETIC.camera_sn)
    writes: list[Event[Any]] = async_capture_events(hass, dr.EVENT_DEVICE_REGISTRY_UPDATED)
    caplog.clear()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert _connection_writes(writes, row) == 0

    await _unload(hass, entry)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


# ── a write the registry refuses ─────────────────────────────────────────────


async def test_a_refused_write_leaves_the_setup_whole(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The next row gets its address, and the timer, started after, tries again."""
    caplog.set_level(logging.DEBUG)
    _list_macs(fake_cloud, {SYNTHETIC.station_sn: STATION_RAW, SYNTHETIC.camera_sn: CAMERA_RAW})
    with monkeypatch.context() as patch:
        _refuse_station_writes(hass, patch)
        entry = await _set_up_fetched(hass, seed_warm_cache)
        assert entry.state is ConfigEntryState.LOADED
        assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {CAMERA_MAC}
        assert _row(hass, entry, SYNTHETIC.station_sn).connections == set()
        _assert_quiet(caplog, passes=1)

    await advance_to_poll(hass, MAC_SYNC_INTERVAL_SECONDS + 1)
    assert _row(hass, entry, SYNTHETIC.station_sn).connections == {STATION_MAC}
    await _unload(hass, entry)


async def test_a_refused_write_leaves_the_press_whole(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The press goes on to its last step, the read of the pending invitations."""
    caplog.set_level(logging.DEBUG)
    _list_macs(fake_cloud, {SYNTHETIC.station_sn: STATION_RAW, SYNTHETIC.camera_sn: CAMERA_RAW})
    entry = await set_up_warm(hass, seed_warm_cache)
    caplog.clear()
    calls = len(cloud_calls(fake_cloud))
    with monkeypatch.context() as patch:
        _refuse_station_writes(hass, patch)
        await _press_refresh(hass, entry)
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {CAMERA_MAC}
    assert any("invites" in call for call in cloud_calls(fake_cloud)[calls:])
    _assert_quiet(caplog, passes=1)
    await _unload(hass, entry)


async def test_a_refused_write_leaves_the_timer_and_the_unload_whole(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Also when the refused row has an old address to lose first."""
    caplog.set_level(logging.DEBUG)
    _list_macs(fake_cloud, {SYNTHETIC.station_sn: SENSOR_RAW})
    entry = await _set_up_fetched(hass, seed_warm_cache)
    _list_macs(fake_cloud, {SYNTHETIC.station_sn: STATION_RAW, SYNTHETIC.camera_sn: CAMERA_RAW})
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    caplog.clear()
    with monkeypatch.context() as patch:
        _refuse_station_writes(hass, patch)
        await advance_to_poll(hass, MAC_SYNC_INTERVAL_SECONDS + 1)
        assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {CAMERA_MAC}
        await advance_to_poll(hass, 2 * MAC_SYNC_INTERVAL_SECONDS + 2)
        _assert_quiet(caplog, passes=2)
        await _unload(hass, entry)
    assert entry.state is ConfigEntryState.NOT_LOADED
    _assert_quiet(caplog, passes=3)
    assert _row(hass, entry, SYNTHETIC.station_sn).connections == {SENSOR_MAC}


async def test_a_row_that_goes_during_the_look_does_not_end_it(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A listener of the registry's events removes a row this look still has to write."""
    caplog.set_level(logging.DEBUG)
    add_motion_sensor(fake_station, fake_cloud)
    _list_macs(
        fake_cloud,
        {
            SYNTHETIC.station_sn: STATION_RAW,
            SYNTHETIC.camera_sn: CAMERA_RAW,
            SENSOR_SN: SENSOR_RAW,
        },
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    registry = dr.async_get(hass)
    camera_id = _row(hass, entry, SYNTHETIC.camera_sn).id

    @callback
    def remove_camera(event: Event[Any]) -> None:
        if "connections" in event.data.get("changes", {}) and registry.async_get(camera_id):
            registry.async_remove_device(camera_id)

    unsub = hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, remove_camera)
    caplog.clear()
    await _press_refresh(hass, entry)
    unsub()
    assert registry.async_get(camera_id) is None
    assert _row(hass, entry, SENSOR_SN).connections == {SENSOR_MAC}
    (line,) = [r for r in caplog.records if r.name == mac_address.__name__]
    assert (line.levelno, "KeyError" in line.getMessage()) == (logging.DEBUG, True)
    assert camera_id not in line.getMessage()
    await _unload(hass, entry)


# ── privacy ──────────────────────────────────────────────────────────────────


async def test_no_address_reaches_the_download_or_the_log(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Shown, shared by two devices, or of a device nothing serves: in no written form, in
    the whole download file and in what this integration and the library log up to it,
    debug included. Home Assistant's own debug line of each event it fires is off here."""
    caplog.set_level(logging.DEBUG)
    add_motion_sensor(fake_station, fake_cloud)
    fake_cloud.devices.append({"device_sn": CHIME_SN, "device_type": 0, "device_name": "Hall"})
    _list_macs(
        fake_cloud,
        {
            SYNTHETIC.station_sn: STATION_RAW,
            SYNTHETIC.camera_sn: CAMERA_RAW,
            SENSOR_SN: SENSOR_RAW,
            CHIME_SN: SENSOR_RAW,
        },
    )
    entry = await _set_up_fetched(hass, seed_warm_cache)
    assert _row(hass, entry, SYNTHETIC.camera_sn).connections == {CAMERA_MAC}

    download = json.dumps(await _get_diagnostics_for_config_entry(hass, hass_client, entry))
    log = caplog.text
    assert SYNTHETIC.camera_sn[:5] in download
    assert "Device list from" in log
    assert not [r for r in caplog.records if r.name == mac_address.__name__]
    assert _ADDRESS.search(CAMERA_RAW)
    assert not _ADDRESS.search(download)
    assert not _ADDRESS.search(log)
    await _unload(hass, entry)
