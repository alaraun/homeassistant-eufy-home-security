"""A lock's settings (auto-lock, its timer and schedule, ...) as read-only diagnostics.

The library reads them from eufy's device list (``EufySecurity.lock_settings``) and says
when they change (``LockSettingsChanged``); nothing asks the lock. A lock behind a
HomeBase, one that is its own station and one no station serves get the same entities, one
per setting the list names. A lock that moves between entries: ``test_lock_station_less.py``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import fields, replace
from typing import Any, Final

import pytest
from conftest import add_entry, entity_id_for, set_up_warm, setup_entry, state_of, wait_until
from eufy_home_security import EufySecurity, LockSettings, UnsupportedError, lock_online
from eufy_home_security.devices import MODELS, Capability, Support, profile_for_serial
from eufy_home_security.devices.model_settings import ConnectType, settings_of
from eufy_home_security.p2p.messages import STANDALONE_RECEIPT_LEN
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation, camera_device
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import (
    DATA_DISPATCHER,
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from test_lock_station_less import RecordingMqttAccount

from custom_components.eufy_home_security import detections, runtime
from custom_components.eufy_home_security.const import BATTERY_KEY, DOMAIN
from custom_components.eufy_home_security.lock_settings import (
    LOCK_SETTING_BINARY_SENSORS,
    LOCK_SETTING_SENSORS,
)
from custom_components.eufy_home_security.settings import setting_platform

BEHIND: Final = "behind_a_homebase"
OWN: Final = "its_own_station"
ALONE: Final = "no_station"
# Synthetic serials: a T85L1 (its settings are not in the cached list), a T8520, a T85L0.
SERIALS: Final = {BEHIND: "T85L1P0000000001", OWN: "T8520P0000000002", ALONE: "T85L0P2000000001"}
KINDS: Final = tuple(SERIALS)
LISTED_AT: Final = 1.7e9
BATTERY_PARAMS: Final = {1101: "61", 6001: "61"}

# Every number of the device list the library reads a setting from (library protocol docs,
# "Settings in the device list"), the entity's platform and key, and the state it shows.
SETTINGS: Final[tuple[tuple[int, str, Platform, str, str], ...]] = (
    (6500, "1", Platform.BINARY_SENSOR, "auto_lock", "on"),
    (6501, "0", Platform.BINARY_SENSOR, "auto_lock_schedule", "off"),
    (6502, "1", Platform.BINARY_SENSOR, "one_touch_locking", "on"),
    (6503, "1", Platform.BINARY_SENSOR, "wrong_try_protection", "on"),
    (6504, "0", Platform.BINARY_SENSOR, "scramble_passcode", "off"),
    (6505, "1", Platform.SENSOR, "volume", "low"),
    (6600, "60", Platform.SENSOR, "auto_lock_seconds", "60"),
    (6601, "161e", Platform.SENSOR, "auto_lock_schedule_start", "22:30"),
    (6602, "060f", Platform.SENSOR, "auto_lock_schedule_end", "06:15"),
    (6603, "4", Platform.SENSOR, "wrong_try_attempts", "4"),
    (6604, "120", Platform.SENSOR, "wrong_try_lockdown_seconds", "120"),
    (6605, "0", Platform.BINARY_SENSOR, "notification_locked", "off"),
    (6606, "1", Platform.BINARY_SENSOR, "notification_unlocked", "on"),
)
ALL_LISTED: Final = {number: raw for number, raw, *_ in SETTINGS}
PLATFORMS: Final = {key: platform for _, _, platform, key, _ in SETTINGS}
ON_BY_DEFAULT: Final = {
    "auto_lock",
    "auto_lock_seconds",
    "auto_lock_schedule",
    "auto_lock_schedule_start",
    "auto_lock_schedule_end",
}

pytestmark = pytest.mark.usefixtures("built_clients", "mqtt_account")


@pytest.fixture
def mqtt_account(monkeypatch: pytest.MonkeyPatch) -> None:
    """No broker connection: a recording stand-in for the library's MQTT account."""
    monkeypatch.setattr(RecordingMqttAccount, "built", [], raising=False)
    monkeypatch.setattr(runtime, "EufyMqttAccount", RecordingMqttAccount)


@pytest.fixture
def kind(request: pytest.FixtureRequest) -> str:
    """How the lock is served; behind a HomeBase unless the test names another."""
    return str(getattr(request, "param", BEHIND))


@pytest.fixture
def serial(kind: str) -> str:
    return SERIALS[kind]


@pytest.fixture
async def fake_station(kind: str, serial: str) -> AsyncIterator[FakeStation]:
    """The HomeBase, or the lock itself when it is its own station."""
    if kind == OWN:
        station = FakeStation(
            serial=serial, cipher_id=98, receipt_len=STANDALONE_RECEIPT_LEN, guard_mode=1
        )
    else:
        station = FakeStation()
    await station.start()
    yield station
    station.stop()


@pytest.fixture
def fake_cloud(kind: str, serial: str, fake_station: FakeStation) -> FakeCloud:
    """A device list with the one lock, naming no setting yet, and the HomeBase if any."""
    if kind == OWN:
        cloud = FakeCloud(
            devices=[
                {
                    "device_sn": serial,
                    "device_type": 180,
                    "device_name": "Door",
                    "parent_sn": serial,
                    "device_channel": 0,
                    "p2p_did": SYNTHETIC.did,
                    "local_ip": SYNTHETIC.station_ip,
                }
            ],
            owner_ids={serial: fake_station.account_id},
            cipher_keys={serial: fake_station.ecc_private_key_hex},
        )
    else:
        cloud = FakeCloud.for_stations(fake_station)
        if kind == BEHIND:
            lock = camera_device(serial, station_sn=fake_station.serial, channel=1, name="Door")
        else:
            lock = {
                "device_sn": serial,
                "device_type": 201,
                "device_new_pn": "T85L0",
                "parent_sn": serial,
                "device_name": "Door",
            }
        cloud.devices.append(lock)
        cloud.owner_ids[serial] = SYNTHETIC.account_id
        fake_station.params.setdefault(1, {})[1101] = "61"
    list_settings(cloud, serial, {})
    return cloud


def list_settings(cloud: FakeCloud, serial: str, listed: Mapping[int, str]) -> None:
    """Have the device list name ``listed`` for the lock, beside its battery level."""
    [device] = [d for d in cloud.devices if d["device_sn"] == serial]
    device["params"] = [
        {"param_type": number, "param_value": raw, "update_time": LISTED_AT}
        for number, raw in {**BATTERY_PARAMS, **listed}.items()
    ]


async def refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Read the device list, as the library does every hour."""
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    await hass.async_block_till_done()


async def set_up_listing(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    cloud: FakeCloud,
    serial: str,
    listed: Mapping[int, str],
) -> MockConfigEntry:
    """An entry whose device list names ``listed`` for the lock, read once."""
    list_settings(cloud, serial, listed)
    entry = await set_up_warm(hass, seed_warm_cache)
    await refresh(hass, entry)
    return entry


def setting_rows(hass: HomeAssistant) -> dict[str, er.RegistryEntry]:
    """Every registered lock setting entity, by key."""
    rows = {}
    for row in er.async_get(hass).entities.values():
        key = row.unique_id.partition("_")[2]
        if row.platform == DOMAIN and PLATFORMS.get(key) == row.domain:
            rows[key] = row
    return rows


def shown(hass: HomeAssistant, serial: str, *keys: str) -> list[str | None]:
    """The state of the lock's entity of each key."""
    return [state_of(hass, entity_id_for(hass, PLATFORMS[key], serial, key)) for key in keys]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("kind", KINDS, indirect=True)
async def test_a_lock_shows_each_setting_its_device_list_names(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    kind: str,
    serial: str,
) -> None:
    """One read-only diagnostic per setting, on the lock's own device, whichever way the lock
    is served; a lock on its own is not woken for them."""
    entry = await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, ALL_LISTED)

    keys = [key for *_, key, _ in SETTINGS]
    assert dict(zip(keys, shown(hass, serial, *keys), strict=True)) == {
        key: state for *_, key, state in SETTINGS
    }
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
    assert device is not None
    rows = setting_rows(hass)
    assert {row.device_id for row in rows.values()} == {device.id}
    assert {row.entity_category for row in rows.values()} == {EntityCategory.DIAGNOSTIC}
    if kind == OWN:
        assert fake_station.conn_inits == 0


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_the_times_are_durations_and_the_sound_is_a_list_of_four(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    serial: str,
) -> None:
    """Both lengths of time are durations in seconds; the sound has its four options."""
    await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, ALL_LISTED)

    for key in ("auto_lock_seconds", "wrong_try_lockdown_seconds"):
        state = hass.states.get(entity_id_for(hass, Platform.SENSOR, serial, key))
        assert state is not None
        assert state.attributes[ATTR_DEVICE_CLASS] == "duration"
        assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == "s"
    volume = hass.states.get(entity_id_for(hass, Platform.SENSOR, serial, "volume"))
    assert volume is not None
    assert volume.attributes["options"] == ["off", "low", "medium", "high"]


async def test_only_auto_lock_its_timer_and_its_schedule_are_on_by_default(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    serial: str,
) -> None:
    await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, ALL_LISTED)

    rows = setting_rows(hass)
    assert set(rows) == set(PLATFORMS)
    assert {key for key, row in rows.items() if row.disabled_by is None} == ON_BY_DEFAULT


@pytest.mark.parametrize("kind", KINDS, indirect=True)
@pytest.mark.parametrize(
    ("listed", "keys"),
    [
        ({}, set()),
        ({6500: "1", 6503: "1", 6505: "2"}, {"auto_lock", "wrong_try_protection", "volume"}),
        ({6500: "1", 6601: "ffff"}, {"auto_lock"}),
    ],
    ids=["none", "some", "unreadable"],
)
async def test_a_setting_without_a_value_gets_no_entity(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    serial: str,
    listed: dict[int, str],
    keys: set[str],
) -> None:
    """No entity for a setting the list does not name or whose value cannot be read."""
    await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, listed)

    assert set(setting_rows(hass)) == keys


async def test_a_lock_whose_settings_come_with_a_later_list_gets_them_then(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    serial: str,
) -> None:
    """A T85L1 behind a HomeBase: the cached list names no setting of it, so setup adds
    none. The next list adds one entity per setting it names, a later one the rest."""
    list_settings(fake_cloud, serial, {6500: "1"})
    entry = await set_up_warm(hass, seed_warm_cache)
    assert setting_rows(hass) == {}

    await refresh(hass, entry)
    assert set(setting_rows(hass)) == {"auto_lock"}
    assert shown(hass, serial, "auto_lock") == ["on"]

    list_settings(fake_cloud, serial, {6500: "0", 6600: "90"})
    await refresh(hass, entry)
    assert set(setting_rows(hass)) == {"auto_lock", "auto_lock_seconds"}
    assert shown(hass, serial, "auto_lock", "auto_lock_seconds") == ["off", "90"]


async def test_after_a_reload_such_a_lock_has_its_settings_again_with_the_next_list(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    serial: str,
) -> None:
    """Its entities are unavailable from the reload to the next list, then the same ones
    show the values again."""
    entry = await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, {6500: "1"})
    entity_id = entity_id_for(hass, Platform.BINARY_SENSOR, serial, "auto_lock")

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert state_of(hass, entity_id) == STATE_UNAVAILABLE

    await refresh(hass, entry)
    assert state_of(hass, entity_id) == "on"
    assert set(setting_rows(hass)) == {"auto_lock"}


@pytest.mark.parametrize("kind", [OWN], indirect=True)
async def test_a_lock_on_its_own_has_its_settings_from_the_cached_list(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    serial: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A T8520 on its own: after a restart they are there before any list is read."""

    async def no_fetch(self: EufySecurity) -> int:
        del self
        return 0

    monkeypatch.setattr(EufySecurity, "async_refresh_cloud_state", no_fetch)
    list_settings(fake_cloud, serial, {6500: "1"})
    await set_up_warm(hass, seed_warm_cache)

    assert shown(hass, serial, "auto_lock") == ["on"]


@pytest.mark.parametrize("kind", KINDS, indirect=True)
async def test_a_change_shows_with_the_next_list_and_a_lost_value_as_unknown(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    serial: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The entity follows the list. One whose value can no longer be read stays and shows
    unknown, and its value again once it is back, without being added a second time."""
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security.entity")
    keys = ("auto_lock", "auto_lock_schedule_start")
    listed = {6500: "1", 6601: "161e"}
    entry = await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, listed)
    assert shown(hass, serial, *keys) == ["on", "22:30"]

    for start, state in (("ffff", STATE_UNKNOWN), ("0700", "07:00")):
        list_settings(fake_cloud, serial, {6500: "0", 6601: start})
        await refresh(hass, entry)
        assert shown(hass, serial, *keys) == ["off", state]
    assert "of another entry" not in caplog.text  # no second entity waits for the first


async def test_a_lock_the_list_no_longer_names_shows_unknown(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    serial: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``lock_settings`` raises ``UnsupportedError`` until the reload that follows."""
    entry = await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, {6500: "1"})

    def gone(self: EufySecurity, device_sn: str) -> None:
        del self
        raise UnsupportedError("not listed", device_sn=device_sn)

    monkeypatch.setattr(EufySecurity, "lock_settings", gone)
    async_dispatcher_send(hass, detections.lock_settings_signal(entry.entry_id, serial))
    await hass.async_block_till_done()

    assert shown(hass, serial, "auto_lock") == [STATE_UNKNOWN]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_a_zero_is_shown_as_a_value(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    serial: str,
) -> None:
    """0 seconds, 0 attempts and midnight are values, not unknown."""
    listed = {6600: "0", 6601: "0000", 6603: "0", 6604: "0", 6505: "0"}
    await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, listed)
    keys = (
        "auto_lock_seconds",
        "auto_lock_schedule_start",
        "wrong_try_attempts",
        "wrong_try_lockdown_seconds",
        "volume",
    )
    assert shown(hass, serial, *keys) == ["0", "00:00", "0", "0", "off"]


@pytest.mark.parametrize("kind", [OWN, BEHIND], indirect=True)
async def test_settings_go_with_a_failed_station(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    serial: str,
) -> None:
    """As the battery sensor, also for a lock that is its own station."""
    entry = await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, {6500: "1"})
    both = [
        entity_id_for(hass, Platform.SENSOR, serial, BATTERY_KEY),
        entity_id_for(hass, Platform.BINARY_SENSOR, serial, "auto_lock"),
    ]
    assert [state_of(hass, e) for e in both] == ["61", "on"]
    coordinator = entry.runtime_data.coordinators[fake_station.serial]
    coordinator.async_set_update_error(UpdateFailed("lost"))
    assert [state_of(hass, e) for e in both] == [STATE_UNAVAILABLE] * 2


@pytest.mark.parametrize("kind", [OWN, ALONE], indirect=True)
async def test_the_settings_are_unavailable_while_eufy_lists_the_lock_as_offline(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    serial: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As the lock's battery sensor, and back with it."""
    monkeypatch.setattr(lock_online, "OFFLINE_CONFIRM_SECONDS", 0.0)
    entry = await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, {6500: "1"})
    both = [
        entity_id_for(hass, Platform.SENSOR, serial, BATTERY_KEY),
        entity_id_for(hass, Platform.BINARY_SENSOR, serial, "auto_lock"),
    ]
    await wait_until(lambda: [state_of(hass, e) for e in both] == ["61", "on"])

    fake_cloud.set_online_status(serial, hub_status="0")
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    await wait_until(lambda: [state_of(hass, e) for e in both] == [STATE_UNAVAILABLE] * 2)

    fake_cloud.set_online_status(serial, hub_status="1")
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    await wait_until(lambda: [state_of(hass, e) for e in both] == ["61", "on"])


async def test_the_settings_of_a_homebases_lock_are_unavailable_with_the_homebase(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    serial: str,
) -> None:
    """As the lock's battery sensor: a failed station, a state that calls the lock offline
    and one without the lock take both away; the next good state brings both back."""
    entry = await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, {6500: "1"})
    coordinator = entry.runtime_data.coordinators[fake_station.serial]
    both = [
        entity_id_for(hass, Platform.SENSOR, serial, BATTERY_KEY),
        entity_id_for(hass, Platform.BINARY_SENSOR, serial, "auto_lock"),
    ]
    assert [state_of(hass, e) for e in both] == ["61", "on"]
    state = coordinator.data

    coordinator.async_set_update_error(UpdateFailed("lost"))
    assert [state_of(hass, e) for e in both] == [STATE_UNAVAILABLE] * 2

    coordinator.async_set_updated_data(state)
    assert [state_of(hass, e) for e in both] == ["61", "on"]

    [channel] = [c for c, device in state.devices.items() if device.serial == serial]
    others = {c: device for c, device in state.devices.items() if c != channel}
    offline = replace(state.devices[channel], online=False)
    for devices in ({**others, channel: offline}, others):
        coordinator.async_set_updated_data(replace(state, devices=devices))
        assert [state_of(hass, e) for e in both] == [STATE_UNAVAILABLE] * 2
        coordinator.async_set_updated_data(state)
        assert [state_of(hass, e) for e in both] == ["61", "on"]


async def test_nothing_is_added_or_listens_once_the_entry_unloads(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    serial: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A list that names a new setting while the platforms are already unloaded adds no
    entity, and no listener is left after the unload."""
    entry = await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, {6500: "1"})
    signal = detections.lock_settings_signal(entry.entry_id, serial)
    assert hass.data[DATA_DISPATCHER].get(signal)
    unload = hass.config_entries.async_unload_platforms

    async def unload_then_change(*args: Any) -> bool:
        unloaded = await unload(*args)
        list_settings(fake_cloud, serial, {6500: "1", 6600: "90"})
        await entry.runtime_data.eufy.async_refresh_cloud_state()
        await asyncio.sleep(0)
        return unloaded

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", unload_then_change)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert set(setting_rows(hass)) == {"auto_lock"}
    assert not hass.data[DATA_DISPATCHER].get(signal)


# Values no other figure of a download or a log line has: two lengths of time and the
# schedule's start and end, as eufy lists them and as the entities show them.
_PRIVATE_LISTED: Final = {
    6500: "1",
    6600: "27321",
    6601: "172b",
    6602: "050d",
    6603: "4",
    6604: "31927",
}
# A longer number, a key in hex, the end of a masked id or a date's time can hold the digits
# by chance.
_PRIVATE: Final = re.compile(
    r"(?<![\da-f.*])(?:27321|31927|172b|050d)(?![\da-f])"
    r"|time\((?:23, 43|5, 13)\)|(?<![\d:T])(?<!\d )(?:23:43|05:13)(?::00)?(?![\d:])"
)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("kind", KINDS, indirect=True)
async def test_the_values_are_in_no_download_log_line_or_attribute(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    serial: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """They say when a door locks itself. The download names the settings a lock lists, not
    their values; the debug log has none; no entity repeats one in an attribute; and the
    signal carries none, since Home Assistant logs a signal's content when a listener fails."""
    caplog.set_level(logging.DEBUG)
    entry = await set_up_listing(hass, seed_warm_cache, fake_cloud, serial, {})
    sent: list[tuple[object, ...]] = []

    @callback
    def on_signal(*args: object) -> None:
        sent.append(args)

    async_dispatcher_connect(
        hass, detections.lock_settings_signal(entry.entry_id, serial), on_signal
    )
    list_settings(fake_cloud, serial, _PRIVATE_LISTED)
    await refresh(hass, entry)
    assert shown(hass, serial, "auto_lock_seconds", "auto_lock_schedule_start") == [
        "27321",
        "23:43",
    ]
    assert sent == [()]

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    text = json.dumps(data)
    assert "auto_lock_seconds" in text
    assert _PRIVATE.search(text) is None

    ours = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith(("custom_components.eufy_home_security", "eufy_home_security"))
    ]
    assert ours
    assert [line for line in ours if _PRIVATE.search(line)] == []

    for row in setting_rows(hass).values():
        state = hass.states.get(row.entity_id)
        assert state is not None
        assert _PRIVATE.search(str(dict(state.attributes))) is None
        assert set(state.attributes) <= {
            "friendly_name",
            "icon",
            "device_class",
            "unit_of_measurement",
            "options",
        }


def test_every_setting_the_library_reads_has_one_entity() -> None:
    """The two tables cover ``LockSettings`` field by field, its time of upload aside."""
    keys = [d.key for d in (*LOCK_SETTING_BINARY_SENSORS, *LOCK_SETTING_SENSORS)]
    assert sorted(keys) == sorted(f.name for f in fields(LockSettings) if f.compare)
    assert {d.key for d in LOCK_SETTING_BINARY_SENSORS} == {
        key for key, platform in PLATFORMS.items() if platform is Platform.BINARY_SENSOR
    }


def test_no_model_has_a_setting_of_the_same_key_or_name() -> None:
    """A lock's own setting entities share the unique id form ``<serial>_<key>`` with these:
    no lock model of the catalogue has a setting of one of these keys or names, or one whose
    member switches (``<key>_<member>``) could be taken for these."""
    with open("custom_components/eufy_home_security/strings.json", encoding="utf-8") as file:
        entities = json.load(file)["entity"]
    descriptions = (*LOCK_SETTING_BINARY_SENSORS, *LOCK_SETTING_SENSORS)
    keys = {d.key for d in descriptions}
    names = {entities[PLATFORMS[key]][key]["name"].casefold() for key in keys}
    assert len(names) == len(keys)
    models = 0
    clashes: list[tuple[str, str]] = []
    for code in MODELS:
        profile = profile_for_serial(f"{code}P0000000001", code)
        if profile is None or profile.support(Capability.LOCK) is Support.UNKNOWN:
            continue
        models += 1
        contexts = [settings_of(code, standalone=True)]
        contexts.extend(settings_of(code, connect) for connect in (None, *ConnectType))
        clashes.extend(
            (code, setting.key)
            for settings in contexts
            for setting in settings.values()
            if setting_platform(setting) is not None
            and (
                setting.key in keys
                or setting.name.casefold() in names
                or any(key.startswith(f"{setting.key}_") for key in keys)
            )
        )
    assert models >= 20
    assert clashes == []


async def test_a_camera_gets_no_lock_setting(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
) -> None:
    """A camera gets none, whatever the list names for it."""
    list_settings(fake_cloud, SYNTHETIC.camera_sn, ALL_LISTED)
    seed_warm_cache()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    await refresh(hass, entry)

    assert setting_rows(hass) == {}
