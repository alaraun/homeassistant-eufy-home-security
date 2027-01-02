"""Locks no station of an entry serves that its client serves over eufy's MQTT broker.

Such a lock (a Wi-Fi lock without a P2P id, its own parent, or paired to a station the
entry does not build) is a row of the library's ``unserved_devices`` with ``served_by``
``mqtt``: it gets a lock entity on a device of its own, the entry starts its MQTT
account for it, diagnostics list it under ``unserved_devices``, and a device-list
refresh that adds or drops one reloads the entry. Several entries listing one such lock
are decided by the library's shared claims: exactly one entry reads ``mqtt`` and builds
the entity, the others read ``other_account`` and build nothing. Each entry gets its own
fake cloud here; the MQTT account is a recording stand-in except in the broker test.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from ipaddress import IPv4Network
from typing import Any, Final

import pytest
from conftest import (
    add_entry,
    entity_id_for,
    now_ms,
    setup_entry,
    stamp_product_codes,
    state_of,
    wait_until,
)
from eufy_home_security import (
    DEFAULT_STATION_SESSIONS,
    AccountRejectedError,
    CloudError,
    CommunicationError,
    DevicesChanged,
    EufySecurity,
    EventSource,
    LockBatteryChanged,
    LockStateSource,
    SecurityEvent,
    ServedByOtherAccountError,
    StationClaims,
    UnsupportedError,
    entity_unique_id,
    lock_online,
    redact_serial,
)
from eufy_home_security.cloud.models import CloudDevice
from eufy_home_security.devices import model_for_serial
from eufy_home_security.inclusion import Reach
from eufy_home_security.lock_commands.actions import LockAction
from eufy_home_security.mqtt.account import EufyMqttAccount
from eufy_home_security.push.decode import decode_push
from eufy_home_security.testing import (
    SYNTHETIC,
    FakeCloud,
    FakeStation,
    build_eufy_security,
    station_device,
    warm_store,
)
from eufy_home_security.testing.mqtt import FakeMqttBroker, FakeMqttLock, make_mqtt_pki
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.lock import LockState as HALockState
from homeassistant.components.lock.const import ATTR_CHANGED_BY
from homeassistant.components.sensor import ATTR_STATE_CLASS, SensorStateClass
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_ENTITY_ID,
    ATTR_RESTORED,
    ATTR_UNIT_OF_MEASUREMENT,
    PERCENTAGE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
)
from homeassistant.core import CoreState, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import DATA_DISPATCHER, async_dispatcher_send
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.eufy_home_security import detections, errors, runtime
from custom_components.eufy_home_security import entity as entity_module
from custom_components.eufy_home_security import lock as lock_platform
from custom_components.eufy_home_security.const import (
    ATTR_AUTHENTICATED,
    ATTR_LOCK_SOURCE,
    ATTR_PERSON_NAME,
    ATTR_TRIGGERED_AT,
    BATTERY_KEY,
    CONNECTION_LOSS_GRACE_SECONDS,
    DOMAIN,
    EXC_LOCK_SERVED_BY_NO_ACCOUNT,
    EXC_LOCK_SERVED_BY_OTHER_ACCOUNT,
    EXC_LOCK_UNREACHABLE,
    LOCK_HELD_WARNING_SECONDS,
    LOCK_KEY,
    LOCK_OPERATION_EVENT_KEY,
    REFRESH_DEVICE_LIST_KEY,
)

# Synthetic Wi-Fi locks (the MQTT lock connector's device type, no P2P id).
LOCK_SN: Final = "T85L0P2000000001"
SECOND_LOCK_SN: Final = "T85L0P2000000002"
WIFI_LOCK_TYPE: Final = 201
# A chime the MQTT selection takes that is no lock, and a robot vacuum: both skipped.
CHIME_SN: Final = "T8028P2000000001"
VACUUM_SN: Final = "T2266P1000000001"
# A station the eufy app reaches only over WebRTC; its list entry lacks the WebRTC inputs.
WEBRTC_STATION_SN: Final = "T9000P4000000001"
# A lock on its own whose station the eufy app reaches only over WebRTC from firmware 2.0.0.0.
WEBRTC_LOCK_SN: Final = "T8532P5000000001"
# The lock-state parameter of a lock that is its own station (library guide, Locks).
LOCK_STATE_PARAM: Final = 6000
LOCKED: Final = "4"
# The battery parameter of a lock without a camera on its own (library guide, Locks).
LOCK_BATTERY_PARAM: Final = 6001
# The auto-lock switch of a lock in the device list (library guide, Settings of a lock).
AUTO_LOCK_PARAM: Final = 6500
# Its auto-lock timer.
AUTO_LOCK_SECONDS_PARAM: Final = 6600
# A lock push reporting a mechanical fault.
JAMMED_PUSH: Final = 517
# A second account of the same Home Assistant, and an owner that is neither account.
MEMBER_EMAIL: Final = "member@example.com"
MEMBER_ID: Final = "0" * 38 + "42"
OTHER_OWNER_ID: Final = "fedcba9876543210fedcba9876543210fedcba98"
OWNER_RECORD: Final = {"admin_user_id": SYNTHETIC.account_id, "member_type": 2}


def wifi_lock(serial: str = LOCK_SN, *, station_sn: str | None = None) -> dict[str, Any]:
    """A Wi-Fi lock's device-list entry, locked in the cloud's copy, with the owner's member
    record (the commands need one; the fake cloud replaces it for a shared account)."""
    return {
        "device_sn": serial,
        "device_type": WIFI_LOCK_TYPE,
        "device_new_pn": "T85L0",
        "parent_sn": station_sn or serial,
        "device_name": "Door",
        "main_sw_version": "1.0.0",
        "member": {**OWNER_RECORD, "short_user_id": "0001"},
        "params": [{"param_type": LOCK_STATE_PARAM, "param_value": LOCKED}],
    }


def lock_cloud(owner: str, user_id: str, *devices: dict[str, Any]) -> FakeCloud:
    """A device list of ``devices`` that ``owner`` owns, as the account ``user_id`` sees it
    (shared to it when the two differ)."""
    return FakeCloud(
        devices=list(devices),
        owner_ids={str(d["device_sn"]): owner for d in devices},
        user_id=user_id,
    )


class RecordingMqttAccount:
    """Records what the entry and the client ask of the library's ``EufyMqttAccount``. It
    serves no lock (``serves``) and refuses every request, as while the account starts."""

    built: list[RecordingMqttAccount]

    def __init__(self, cloud: object) -> None:
        self.cloud = cloud
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self.requests: list[str] = []
        self.connection_listeners: list[Callable[[bool, tuple[str, ...]], None]] = []
        self.built.append(self)

    def add_listener(self, listener: Callable[[Any], None]) -> Callable[[], None]:
        del listener
        return lambda: None

    def add_cloud_error_listener(
        self, listener: Callable[[CloudError], None]
    ) -> Callable[[], None]:
        del listener
        return lambda: None

    def add_connection_listener(
        self, listener: Callable[[bool, tuple[str, ...]], None]
    ) -> Callable[[], None]:
        self.connection_listeners.append(listener)
        return lambda: self.connection_listeners.remove(listener)

    def serves(self, device_sn: str) -> bool:
        del device_sn
        return False

    async def async_request(self, device_sn: str, *args: Any, **kwargs: Any) -> None:
        del args, kwargs
        self.requests.append(device_sn)
        raise CommunicationError("not connected")

    async def async_start(self, devices: Iterable[CloudDevice], **_: Any) -> None:
        self.calls.append(("start", tuple(sorted(d.device_sn for d in devices))))

    async def async_update_devices(self, devices: Iterable[CloudDevice]) -> None:
        self.calls.append(("update", tuple(sorted(d.device_sn for d in devices))))

    async def async_stop(self) -> None:
        self.calls.append(("stop", ()))


@pytest.fixture
def accounts(monkeypatch: pytest.MonkeyPatch) -> list[RecordingMqttAccount]:
    """Every MQTT account the entries build, in order."""
    built: list[RecordingMqttAccount] = []
    monkeypatch.setattr(RecordingMqttAccount, "built", built, raising=False)
    monkeypatch.setattr(runtime, "EufyMqttAccount", RecordingMqttAccount)
    return built


@pytest.fixture
def clouds() -> dict[str, FakeCloud]:
    """The fake cloud of each account, by e-mail."""
    return {}


@pytest.fixture
def inclusion() -> dict[str, Mapping[str, Reach]]:
    """A station inclusion map per account (the library's ``stations``), by e-mail."""
    return {}


@pytest.fixture
def clients(
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    clouds: dict[str, FakeCloud],
    inclusion: dict[str, Mapping[str, Reach]],
) -> list[EufySecurity]:
    """Replace ``runtime.build_client`` with one that builds each account's client on its
    own fake cloud (``clouds``), the claims shared as setup passes them; returns every
    client built, in order."""
    built: list[EufySecurity] = []

    def build(
        hass: HomeAssistant,
        email: str,
        password: str | None,
        *,
        claims: StationClaims | None = None,
        stations: Callable[[CloudDevice], Reach | None] | None = None,
        max_sessions: int = DEFAULT_STATION_SESSIONS,
        scan_regions: bool = False,
        country: str | Sequence[str] = "",
        local_networks: Sequence[IPv4Network] | None = None,
        rtc: bool = False,
        station_hosts: Mapping[str, str] | None = None,
    ) -> EufySecurity:
        del station_hosts  # the fake stations answer on loopback only
        cloud = clouds[email]
        stamp_product_codes(cloud)
        station_map = inclusion.get(email)

        def select(device: CloudDevice) -> Reach | None:
            reach = stations(device) if stations is not None else Reach.LOCAL
            if reach is None or station_map is None:
                return reach
            return station_map.get(device.device_sn)

        eufy = build_eufy_security(
            email=email,
            store=runtime.cache_store(hass, email),
            cloud=cloud,
            stations={fake_station.serial: fake_station},
            password=password,
            include=select,
            claims=claims,
            max_sessions=max_sessions,
            scan_regions=scan_regions,
            country=country,
            timezone=hass.config.time_zone,
            local_networks=local_networks,
            rtc=rtc,
        )
        built.append(eufy)
        return eufy

    monkeypatch.setattr(runtime, "build_client", build)
    return built


pytestmark = pytest.mark.usefixtures("clients")


@pytest.fixture(autouse=True)
async def _unload_entries(hass: HomeAssistant) -> AsyncIterator[None]:
    """Unload every entry before Home Assistant's own teardown does: an entry unloaded
    there releases its claims, and the reload of an entry waiting for them would run into
    the teardown. Repeated until no reload loads one again."""
    yield
    for _ in range(4):
        loaded = [
            e
            for e in hass.config_entries.async_entries(DOMAIN)
            if e.state is ConfigEntryState.LOADED
        ]
        if not loaded:
            return
        for entry in loaded:
            if entry.state is ConfigEntryState.LOADED:
                await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def seed_account(
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    cloud: FakeCloud,
    email: str = SYNTHETIC.email,
) -> None:
    """Seed ``email``'s warm cache from ``cloud``: its setup fetches no device list."""
    clouds[email] = cloud
    stamp_product_codes(cloud)
    key = runtime.store_key(email)
    hass_storage[key] = {
        "version": 1,
        "minor_version": 1,
        "key": key,
        "data": warm_store(email=email, cloud=cloud).data,
    }


async def start_account(hass: HomeAssistant, email: str = SYNTHETIC.email) -> MockConfigEntry:
    """Add ``email``'s entry and set it up; added only now, so the integration's own setup
    does not load it with an earlier entry."""
    entry = add_entry(hass, email=email)
    assert await setup_entry(hass, entry)
    return entry


async def set_up_account(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    cloud: FakeCloud,
    email: str = SYNTHETIC.email,
) -> MockConfigEntry:
    seed_account(hass_storage, clouds, cloud, email)
    return await start_account(hass, email)


def lock_entities(hass: HomeAssistant) -> list[er.RegistryEntry]:
    """Every lock entity of the integration, whichever entry holds it."""
    return [
        row
        for row in er.async_get(hass).entities.values()
        if row.platform == DOMAIN and row.domain == LOCK_DOMAIN
    ]


def lock_entry_ids(hass: HomeAssistant, serial: str = LOCK_SN) -> list[str | None]:
    """The config entry of each live lock entity of ``serial`` (one with a state)."""
    unique_id = entity_unique_id(serial, LOCK_KEY)
    return [
        row.config_entry_id
        for row in lock_entities(hass)
        if row.unique_id == unique_id and hass.states.get(row.entity_id) is not None
    ]


def lock_id(hass: HomeAssistant, serial: str = LOCK_SN) -> str:
    return entity_id_for(hass, LOCK_DOMAIN, serial, LOCK_KEY)


def served_by(entry: MockConfigEntry) -> dict[str, str]:
    return {u.device.device_sn: u.served_by for u in entry.runtime_data.eufy.unserved_devices}


async def press_button(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Press ``entry``'s Refresh device list; the reloads it starts may still run."""
    button = entity_id_for(hass, BUTTON_DOMAIN, entry.entry_id, REFRESH_DEVICE_LIST_KEY)
    await hass.services.async_call(BUTTON_DOMAIN, "press", {ATTR_ENTITY_ID: button}, blocking=True)


async def press_refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await press_button(hass, entry)
    await hass.async_block_till_done()


def state_attributes(hass: HomeAssistant, entity_id: str) -> dict[str, Any]:
    state = hass.states.get(entity_id)
    assert state is not None
    return dict(state.attributes)


async def start_fetch_done(hass: HomeAssistant) -> None:
    """Wait until every lock shows the state of the device-list fetch the library starts
    beside the stations for a lock no station serves (a library task Home Assistant does
    not track). The library applies the list some time after its last cloud call."""

    def shown() -> bool:
        states = [hass.states.get(row.entity_id) for row in lock_entities(hass)]
        return bool(states) and all(s is not None and s.state != STATE_UNKNOWN for s in states)

    await wait_until(shown)
    await hass.async_block_till_done()


async def test_a_station_less_lock_is_a_lock_on_a_device_of_its_own(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """One lock entity on a device of its own (no station to link to); the entry's MQTT
    account starts for it; no repair issue. The library fetches the device list at the
    start of a warm start whose cache holds no lock state, and its copy shows."""
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock())
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    await start_fetch_done(hass)

    assert served_by(entry) == {LOCK_SN: "mqtt"}
    assert entry.runtime_data.eufy.skipped_devices == ()
    assert entry.runtime_data.mqtt_locks == (LOCK_SN,)
    assert state_of(hass, lock_id(hass)) == HALockState.LOCKED
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, LOCK_SN), entry.entry_id)
    assert device is not None
    assert (device.model_id, device.serial_number, device.via_device_id) == (
        "T85L0",
        LOCK_SN,
        None,
    )
    assert device.sw_version == "1.0.0"
    row = er.async_get(hass).async_get(lock_id(hass))
    assert row is not None
    assert row.device_id == device.id
    assert len(accounts) == 1
    assert accounts[0].calls == [("start", (LOCK_SN,))]
    assert [i for d, i in ir.async_get(hass).issues if d == DOMAIN] == []

    await press_refresh(hass, entry)
    assert state_of(hass, lock_id(hass)) == HALockState.LOCKED
    assert len(accounts) == 1  # the same lock: no reload


async def test_a_station_less_lock_shows_its_mac_address_in_each_account_that_has_its_row(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """The lock's device carries the address the device list names. A second account that
    lists the lock and has a device for it from before shows the address there too: two
    devices, each with its own name."""
    del accounts
    lock = {**wifi_lock(), "wifi_mac": "02000000A001"}
    connections = {(dr.CONNECTION_NETWORK_MAC, "02:00:00:00:a0:01")}
    registry = dr.async_get(hass)
    owner = await set_up_account(
        hass, hass_storage, clouds, lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, lock)
    )
    await press_refresh(hass, owner)
    first = registry.async_get_device_by_identifier((DOMAIN, LOCK_SN), owner.entry_id)
    assert first is not None
    assert first.connections == connections

    seed_account(
        hass_storage, clouds, lock_cloud(SYNTHETIC.account_id, MEMBER_ID, lock), MEMBER_EMAIL
    )
    member = add_entry(hass, email=MEMBER_EMAIL)
    earlier = registry.async_get_or_create(
        config_entry_id=member.entry_id, identifiers={(DOMAIN, LOCK_SN)}, name="Shared door"
    )
    assert await setup_entry(hass, member)
    await press_refresh(hass, member)

    second = registry.async_get(earlier.id)
    assert isinstance(second, dr.DeviceEntry)
    assert (second.connections, second.name) == (connections, "Shared door")
    unchanged = registry.async_get_device_by_identifier((DOMAIN, LOCK_SN), owner.entry_id)
    assert unchanged is not None
    assert (unchanged.id, unchanged.name, unchanged.connections) == (first.id, "Door", connections)
    assert lock_entry_ids(hass) == [owner.entry_id]


async def test_a_lock_state_that_lands_while_the_entry_sets_up_shows(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The start fetch's reading lands after the lock entity is added and before setup
    ends: the entity shows it, without waiting for a later change."""
    del accounts
    release = asyncio.Event()
    landed = asyncio.Event()
    fetch = EufySecurity.async_refresh_cloud_state

    async def held_fetch(self: EufySecurity) -> int:
        await release.wait()
        try:
            return await fetch(self)
        finally:
            landed.set()

    forward = hass.config_entries.async_forward_entry_setups

    async def forward_then_fetch(entry: Any, platforms: Any) -> None:
        await forward(entry, platforms)
        if not release.is_set():
            release.set()
            async with asyncio.timeout(5):
                await landed.wait()

    monkeypatch.setattr(EufySecurity, "async_refresh_cloud_state", held_fetch)
    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", forward_then_fetch)
    await set_up_account(
        hass,
        hass_storage,
        clouds,
        lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock()),
    )

    assert landed.is_set()
    assert state_of(hass, lock_id(hass)) == HALockState.LOCKED


async def test_a_station_lock_report_that_lands_while_the_entry_sets_up_shows(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    fake_station: FakeStation,
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lock paired to a built station: its station's report that lands after the lock
    entity is added and before the router consumes events shows, without waiting for a
    later change."""
    del accounts
    cloud = FakeCloud.for_stations(fake_station)
    cloud.devices.append(wifi_lock(station_sn=fake_station.serial))
    cloud.owner_ids[LOCK_SN] = SYNTHETIC.account_id
    before: list[tuple[str | None, bool]] = []
    taken: list[bool] = []
    forward = hass.config_entries.async_forward_entry_setups

    async def forward_then_report(entry: Any, platforms: Any) -> None:
        await forward(entry, platforms)
        data = entry.runtime_data
        before.append((state_of(hass, lock_id(hass)), data.router._consuming))
        station = data.coordinators[fake_station.serial].station
        taken.append(
            station.note_lock_push(
                SecurityEvent(
                    source=EventSource.CLOUD,
                    station_sn=fake_station.serial,
                    device_sn=LOCK_SN,
                    event_type=JAMMED_PUSH,
                    frame_cipher=None,
                )
            )
        )

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", forward_then_report)
    entry = await set_up_account(hass, hass_storage, clouds, cloud)

    assert served_by(entry).get(LOCK_SN) is None  # the station serves it
    [(shown, consuming)] = before
    assert shown not in (None, HALockState.JAMMED)
    assert consuming is False
    assert taken == [True]
    assert state_of(hass, lock_id(hass)) == HALockState.JAMMED


async def test_the_locks_device_follows_the_firmware_of_the_device_list(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """No station reports the lock's firmware: each setup takes the device list's."""
    del accounts
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock())
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    cloud.devices[0]["main_sw_version"] = "1.1.0"
    await press_refresh(hass, entry)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, LOCK_SN), entry.entry_id)
    assert device is not None
    assert device.sw_version == "1.1.0"


async def test_the_locks_own_firmware_change_reloads_the_entry_with_no_delivery_check(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """The library names the station-less lock under its own serial when its listed
    firmware changes: the entry reloads; no station's delivery check runs for it."""
    entry = await set_up_lock(hass, hass_storage, clouds)
    router = entry.runtime_data.router

    router.handle(DevicesChanged(station_sn=LOCK_SN, firmware=(LOCK_SN,)))

    assert router.reload_pending is True
    assert router._delivery_due == set()
    await hass.async_block_till_done()
    assert len(accounts) == 2  # rebuilt by the reload
    assert entry.state is ConfigEntryState.LOADED


async def test_a_device_the_mqtt_selection_takes_that_is_no_lock_gets_nothing(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """A chime the MQTT selection takes and a robot vacuum stay skipped (``no_did``,
    ``served_by`` ``none``): no lock entity, no MQTT account."""
    chime = {
        "device_sn": CHIME_SN,
        "device_type": 601,
        "device_new_pn": "T8028",
        "parent_sn": CHIME_SN,
        "device_name": "Chime",
    }
    vacuum = {"device_sn": VACUUM_SN, "device_type": 0, "device_name": "Vacuum"}
    entry = await set_up_account(
        hass,
        hass_storage,
        clouds,
        lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, chime, vacuum),
    )

    assert served_by(entry) == {CHIME_SN: "none", VACUUM_SN: "none"}
    assert {d.reason for d in entry.runtime_data.eufy.skipped_devices} == {"no_did"}
    assert lock_entities(hass) == []
    assert accounts == []


async def test_a_lock_paired_to_a_station_the_inclusion_leaves_out_gets_nothing(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    inclusion: dict[str, Mapping[str, Reach]],
    fake_station: FakeStation,
    accounts: list[RecordingMqttAccount],
) -> None:
    """``served_by`` ``none``: no lock entity, no MQTT account."""
    cloud = FakeCloud.for_stations(fake_station)
    cloud.devices.append(wifi_lock(station_sn=fake_station.serial))
    cloud.owner_ids[LOCK_SN] = SYNTHETIC.account_id
    inclusion[SYNTHETIC.email] = {}
    entry = await set_up_account(hass, hass_storage, clouds, cloud)

    assert served_by(entry)[LOCK_SN] == "none"
    assert lock_entities(hass) == []
    assert accounts == []


async def test_a_lock_behind_a_station_only_webrtc_reaches_leaves_the_repair(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """The WebRTC-only station stays skipped and in its repair issue; the Wi-Fi lock paired
    to it is served over MQTT instead, so the issue no longer lists it."""
    station = station_device(WEBRTC_STATION_SN, name="Pro")
    cloud = lock_cloud(
        SYNTHETIC.account_id, SYNTHETIC.account_id, station, wifi_lock(station_sn=WEBRTC_STATION_SN)
    )
    entry = await set_up_account(hass, hass_storage, clouds, cloud)

    assert served_by(entry)[LOCK_SN] == "mqtt"
    assert [d.reason for d in entry.runtime_data.eufy.skipped_devices] == ["webrtc_only"]
    issue = errors.case_issue(
        hass, errors.skipped_devices_issue_base(entry.entry_id, "station_webrtc_only")
    )
    assert issue is not None
    assert issue.translation_placeholders is not None
    listed = issue.translation_placeholders["devices"]
    assert errors.markdown_literal(redact_serial(WEBRTC_STATION_SN)) in listed
    assert errors.markdown_literal(redact_serial(LOCK_SN)) not in listed
    assert hass.states.get(lock_id(hass)) is not None
    assert len(accounts) == 1


def webrtc_lock() -> dict[str, Any]:
    """A T8532 on its own at firmware 2.0.0.0, its entry with the WebRTC inputs: the library
    builds its station only with the WebRTC link. Locked in the cloud's copy, with the owner's
    member record."""
    model = model_for_serial(WEBRTC_LOCK_SN)
    assert model is not None
    return {
        "device_sn": WEBRTC_LOCK_SN,
        "device_type": model.cloud_device_type,
        "parent_sn": WEBRTC_LOCK_SN,
        "device_channel": 0,
        "device_name": "Front door",
        "p2p_did": SYNTHETIC.did,
        "main_sw_version": "2.0.0.0",
        "p2p_license": "ABCDEF",
        "signaling_servers": [SYNTHETIC.station_ip],
        "member": {**OWNER_RECORD, "short_user_id": "0001"},
        "params": [{"param_type": LOCK_STATE_PARAM, "param_value": LOCKED}],
    }


async def test_a_lock_on_its_own_left_out_for_the_webrtc_option_locks_over_mqtt(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """Without the WebRTC stations option, a T8532 on its own from firmware 2.0.0.0 keeps its
    lock over eufy's MQTT broker, as the eufy app locks it: a lock entity, the entry's MQTT
    account started for it. Its station stays out and the option's repair still names it."""
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, webrtc_lock())
    entry = await set_up_account(hass, hass_storage, clouds, cloud)

    assert [d.reason for d in entry.runtime_data.eufy.skipped_devices] == ["rtc_unavailable"]
    assert served_by(entry) == {WEBRTC_LOCK_SN: "mqtt"}
    assert entry.runtime_data.mqtt_locks == (WEBRTC_LOCK_SN,)
    assert state_of(hass, lock_id(hass, WEBRTC_LOCK_SN)) == HALockState.LOCKED
    assert [a.calls for a in accounts] == [[("start", (WEBRTC_LOCK_SN,))]]
    issue = errors.case_issue(
        hass, errors.skipped_devices_issue_base(entry.entry_id, "station_webrtc_option")
    )
    assert issue is not None
    assert issue.translation_placeholders is not None
    listed = issue.translation_placeholders["devices"]
    assert errors.markdown_literal(redact_serial(WEBRTC_LOCK_SN)) in listed


async def test_a_disabled_lock_on_its_own_left_out_for_the_webrtc_option_stays_out(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    clients: list[EufySecurity],
) -> None:
    """Disabling such a lock's device reloads the entry, as for a standalone station; the
    reloaded entry's station selection leaves it out: served by nothing, and no MQTT
    account starts for it."""
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, webrtc_lock())
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    assert served_by(entry) == {WEBRTC_LOCK_SN: "mqtt"}
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier((DOMAIN, WEBRTC_LOCK_SN), entry.entry_id)
    assert device is not None
    before = len(clients)

    registry.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.USER)
    await hass.async_block_till_done()
    await wait_until(
        lambda: len(clients) == before + 1 and entry.state is ConfigEntryState.LOADED,
        timeout=15,
    )
    await hass.async_block_till_done()

    assert served_by(entry) == {WEBRTC_LOCK_SN: "none"}
    assert entry.runtime_data.mqtt_locks == ()
    assert len(accounts) == 1


async def test_disabling_a_station_less_wifi_lock_served_over_mqtt_reloads_nothing(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    clients: list[EufySecurity],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Wi-Fi lock no station serves is served over MQTT but is no standalone station:
    the station selection does not apply to it, so disabling its device schedules no
    reload and builds no new client."""
    del accounts
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock())
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    await start_fetch_done(hass)
    assert entry.runtime_data.mqtt_locks == (LOCK_SN,)
    assert not entry.runtime_data.eufy.listed_devices[LOCK_SN].is_standalone
    reloads: list[str] = []
    router = entry.runtime_data.router
    original = router.async_reload_soon

    def record(reason: str) -> None:
        reloads.append(reason)
        original(reason)

    monkeypatch.setattr(router, "async_reload_soon", record)
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier((DOMAIN, LOCK_SN), entry.entry_id)
    assert device is not None
    before = len(clients)

    registry.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.USER)
    await hass.async_block_till_done()

    assert reloads == []
    assert len(clients) == before
    assert entry.state is ConfigEntryState.LOADED


async def test_diagnostics_list_the_lock_under_unserved_devices(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hass_client: ClientSessionGenerator,
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """``unserved_devices`` names it with ``served_by`` ``mqtt``, its name redacted, and
    ``skipped_devices`` does not."""
    del accounts
    entry = await set_up_account(
        hass,
        hass_storage,
        clouds,
        lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock()),
    )

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert data["skipped_devices"] == []
    [unserved] = data["unserved_devices"]
    assert unserved["served_by"] == "mqtt"
    assert unserved["device_sn"] == redact_serial(LOCK_SN)
    assert unserved["name"] == "**REDACTED**"
    assert LOCK_SN not in str(data)


@pytest.mark.parametrize("service", ["unlock", "lock"], ids=["other_state", "state_shown"])
async def test_the_lock_is_available_and_a_command_while_its_connection_is_down_is_refused(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    service: str,
) -> None:
    """Before any change of its broker connection it is available; a command while the
    account serves it no connection yet, also one for the locked state it shows, is the
    library's refusal, mapped, not a silent skip, and leaves the shown state as it was."""
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock())
    await set_up_account(hass, hass_storage, clouds, cloud)
    await start_fetch_done(hass)

    shown = state_of(hass, lock_id(hass))
    assert shown == HALockState.LOCKED
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            LOCK_DOMAIN, service, {ATTR_ENTITY_ID: lock_id(hass)}, blocking=True
        )
    assert raised.value.translation_key == EXC_LOCK_UNREACHABLE
    assert accounts[0].requests == []
    assert state_of(hass, lock_id(hass)) == shown


async def set_up_lock(
    hass: HomeAssistant, hass_storage: dict[str, Any], clouds: dict[str, FakeCloud]
) -> MockConfigEntry:
    """The station-less lock's entry, set up warm, its start fetch landed."""
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock())
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    await start_fetch_done(hass)
    return entry


async def broker_connection(
    hass: HomeAssistant, account: RecordingMqttAccount, connected: bool, *serials: str
) -> None:
    """Report a change of the account's broker connection naming ``serials``."""
    for listener in list(account.connection_listeners):
        listener(connected, serials)
    await hass.async_block_till_done()


async def time_passes(hass: HomeAssistant, seconds: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def past_the_grace(hass: HomeAssistant) -> None:
    await time_passes(hass, CONNECTION_LOSS_GRACE_SECONDS + 1)


async def test_the_lock_is_unavailable_while_its_broker_connection_is_down(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """A drop of the broker connection naming the lock shows it unavailable once it has
    lasted ``CONNECTION_LOSS_GRACE_SECONDS``; the connection's return shows its state."""
    await set_up_lock(hass, hass_storage, clouds)

    await broker_connection(hass, accounts[0], False, LOCK_SN)
    await time_passes(hass, CONNECTION_LOSS_GRACE_SECONDS - 1)
    assert state_of(hass, lock_id(hass)) == HALockState.LOCKED
    await past_the_grace(hass)
    assert state_of(hass, lock_id(hass)) == STATE_UNAVAILABLE

    await broker_connection(hass, accounts[0], True, LOCK_SN)
    assert state_of(hass, lock_id(hass)) == HALockState.LOCKED


async def test_a_broker_reconnect_within_the_grace_keeps_the_lock_available(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """A drop the connection recovers from within the grace (a reconnect on a device-set
    change) never shows the lock unavailable, also after the grace has passed."""
    await set_up_lock(hass, hass_storage, clouds)
    shown: list[str] = []

    @callback
    def _changed(event: Event[EventStateChangedData]) -> None:
        new = event.data["new_state"]
        shown.append(new.state if new is not None else "removed")

    async_track_state_change_event(hass, [lock_id(hass)], _changed)

    await broker_connection(hass, accounts[0], False, LOCK_SN)
    await broker_connection(hass, accounts[0], True, LOCK_SN)
    await past_the_grace(hass)

    assert STATE_UNAVAILABLE not in shown
    assert state_of(hass, lock_id(hass)) == HALockState.LOCKED


async def test_a_broker_drop_naming_another_device_leaves_the_lock_available(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """Only a change naming the lock counts: another login scope's drop, or one naming no
    device, leaves it as it is."""
    await set_up_lock(hass, hass_storage, clouds)

    await broker_connection(hass, accounts[0], False, SECOND_LOCK_SN)
    await broker_connection(hass, accounts[0], False)
    await past_the_grace(hass)

    assert state_of(hass, lock_id(hass)) == HALockState.LOCKED


async def test_one_broker_change_naming_two_locks_reaches_both(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """A drop naming two station-less locks shows both unavailable after the grace; the
    return naming both shows both available again."""
    cloud = lock_cloud(
        SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock(), wifi_lock(SECOND_LOCK_SN)
    )
    await set_up_account(hass, hass_storage, clouds, cloud)
    await start_fetch_done(hass)
    both = [lock_id(hass), lock_id(hass, SECOND_LOCK_SN)]
    assert [state_of(hass, e) for e in both] == [HALockState.LOCKED] * 2

    await broker_connection(hass, accounts[0], False, LOCK_SN, SECOND_LOCK_SN)
    await past_the_grace(hass)
    assert [state_of(hass, e) for e in both] == [STATE_UNAVAILABLE] * 2

    await broker_connection(hass, accounts[0], True, LOCK_SN, SECOND_LOCK_SN)
    assert [state_of(hass, e) for e in both] == [HALockState.LOCKED] * 2


@pytest.fixture
def confirmed_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The library reads the device list again at once, not 60 s after a first offline."""
    monkeypatch.setattr(lock_online, "OFFLINE_CONFIRM_SECONDS", 0.0)


async def list_online(entry: MockConfigEntry, cloud: FakeCloud, status: str | None) -> None:
    """Have the device list name the lock's own status, and read the list."""
    cloud.set_online_status(LOCK_SN, hub_status=status)
    await entry.runtime_data.eufy.async_refresh_cloud_state()


@pytest.mark.usefixtures("accounts", "confirmed_at_once")
@pytest.mark.parametrize("back", ["1", None], ids=["online", "not_told"])
async def test_a_station_less_lock_and_its_battery_are_unavailable_while_listed_offline(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    back: str | None,
) -> None:
    """The lock, its battery and its Lock operation event go unavailable once the device
    list repeats the lock's offline status, and show their states again when the list
    has it online or no longer tells."""
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55"))
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    await start_fetch_done(hass)
    lock = lock_id(hass)
    battery = battery_id(hass)
    event = entity_id_for(hass, EVENT_DOMAIN, LOCK_SN, LOCK_OPERATION_EVENT_KEY)
    assert [state_of(hass, e) for e in (lock, battery)] == [HALockState.LOCKED, "55"]

    await list_online(entry, cloud, "0")
    await wait_until(
        lambda: [state_of(hass, e) for e in (lock, battery, event)] == [STATE_UNAVAILABLE] * 3
    )

    await list_online(entry, cloud, back)
    await wait_until(
        lambda: [state_of(hass, e) for e in (lock, battery)] == [HALockState.LOCKED, "55"]
    )
    assert state_of(hass, event) != STATE_UNAVAILABLE


@pytest.mark.usefixtures("accounts", "confirmed_at_once")
async def test_a_station_less_lock_listed_offline_at_the_start_becomes_unavailable(
    hass: HomeAssistant, hass_storage: dict[str, Any], clouds: dict[str, FakeCloud]
) -> None:
    """The start's own device-list reads name the lock offline: no later change is needed."""
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55"))
    cloud.set_online_status(LOCK_SN, hub_status="0")
    await set_up_account(hass, hass_storage, clouds, cloud)
    shown = [lock_id(hass), battery_id(hass)]
    await wait_until(lambda: [state_of(hass, e) for e in shown] == [STATE_UNAVAILABLE] * 2)


@pytest.mark.usefixtures("accounts")
async def test_one_offline_listing_leaves_the_lock_available(
    hass: HomeAssistant, hass_storage: dict[str, Any], clouds: dict[str, FakeCloud]
) -> None:
    """A single device list naming the lock offline changes nothing: the library waits for
    a second one."""
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55"))
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    await start_fetch_done(hass)

    await list_online(entry, cloud, "0")
    await hass.async_block_till_done()
    assert state_of(hass, lock_id(hass)) == HALockState.LOCKED
    assert state_of(hass, battery_id(hass)) == "55"


@pytest.mark.usefixtures("confirmed_at_once")
@pytest.mark.parametrize("first_back", ["broker", "lock"])
async def test_a_station_less_lock_needs_both_its_broker_connection_and_its_online_status(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    first_back: str,
) -> None:
    """Broker connection down and listed offline: whichever comes back first, the lock stays
    unavailable until the other is back too. The battery follows the online status alone."""
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55"))
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    await start_fetch_done(hass)
    lock, battery = lock_id(hass), battery_id(hass)

    await broker_connection(hass, accounts[0], False, LOCK_SN)
    await past_the_grace(hass)
    assert [state_of(hass, e) for e in (lock, battery)] == [STATE_UNAVAILABLE, "55"]
    await list_online(entry, cloud, "0")
    await wait_until(lambda: state_of(hass, battery) == STATE_UNAVAILABLE)

    if first_back == "broker":
        await broker_connection(hass, accounts[0], True, LOCK_SN)
        assert [state_of(hass, e) for e in (lock, battery)] == [STATE_UNAVAILABLE] * 2
        await list_online(entry, cloud, "1")
    else:
        await list_online(entry, cloud, "1")
        await wait_until(lambda: state_of(hass, battery) == "55")
        assert state_of(hass, lock) == STATE_UNAVAILABLE
        await broker_connection(hass, accounts[0], True, LOCK_SN)
    await wait_until(
        lambda: [state_of(hass, e) for e in (lock, battery)] == [HALockState.LOCKED, "55"]
    )


async def test_an_unload_within_the_grace_cancels_the_pending_unavailable_mark(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A drop arms one ``CONNECTION_LOSS_GRACE_SECONDS`` timer; the entry's unload before it
    ends cancels it with the entity."""
    entry = await set_up_lock(hass, hass_storage, clouds)
    timers = record_call_later(monkeypatch)

    await broker_connection(hass, accounts[0], False, LOCK_SN)
    (timer,) = timers
    assert timer.delay == CONNECTION_LOSS_GRACE_SECONDS
    assert timer.cancelled is False

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert timer.cancelled is True


@pytest.mark.parametrize("serving", [MEMBER_EMAIL, None], ids=["account", "none"])
async def test_a_lock_another_account_took_over_refuses_naming_that_entry(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
    serving: str | None,
) -> None:
    """A command the library refuses because another entry's account serves the lock (it
    took it over before this entry's reload) names that entry by its title; with no
    account holding it, the message says the entry takes it over on its reload."""
    del accounts
    entry = await set_up_account(
        hass,
        hass_storage,
        clouds,
        lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock()),
    )
    if serving is not None:
        add_entry(hass, email=serving)
    eufy = entry.runtime_data.eufy

    async def served_elsewhere(serial: str, **_: Any) -> None:
        raise ServedByOtherAccountError("served elsewhere", account=serving, device_sn=serial)

    monkeypatch.setattr(eufy, "async_unlock", served_elsewhere)
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            LOCK_DOMAIN, "unlock", {ATTR_ENTITY_ID: lock_id(hass)}, blocking=True
        )

    if serving is None:
        assert raised.value.translation_key == EXC_LOCK_SERVED_BY_NO_ACCOUNT
    else:
        assert raised.value.translation_key == EXC_LOCK_SERVED_BY_OTHER_ACCOUNT
        assert raised.value.translation_placeholders == {"account": serving}


def test_an_account_no_entry_has_is_named_as_the_library_names_it(hass: HomeAssistant) -> None:
    """The serving account is an entry's unique id; without that entry the message names the
    account itself, and with it the entry's title."""
    err = errors.lock_served_elsewhere(hass, MEMBER_EMAIL)
    assert err.translation_placeholders == {"account": MEMBER_EMAIL}
    entry = MockConfigEntry(domain=DOMAIN, title="Holiday home", unique_id=MEMBER_EMAIL)
    entry.add_to_hass(hass)
    err = errors.lock_served_elsewhere(hass, MEMBER_EMAIL)
    assert err.translation_placeholders == {"account": "Holiday home"}


async def test_a_refresh_that_adds_or_drops_a_station_less_lock_reloads_the_entry(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """A lock added to the list gets its entity and the next MQTT account; one dropped
    goes with its device; a refresh with the same locks only updates the account."""
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock())
    entry = await set_up_account(hass, hass_storage, clouds, cloud)

    await press_refresh(hass, entry)
    assert len(accounts) == 1
    assert accounts[0].calls == [("start", (LOCK_SN,)), ("update", (LOCK_SN,))]

    cloud.devices.append(wifi_lock(SECOND_LOCK_SN))
    cloud.owner_ids[SECOND_LOCK_SN] = SYNTHETIC.account_id
    await press_refresh(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert len(accounts) == 2
    assert accounts[0].calls[-1] == ("stop", ())
    assert accounts[1].calls == [("start", (LOCK_SN, SECOND_LOCK_SN))]
    assert lock_entry_ids(hass, SECOND_LOCK_SN) == [entry.entry_id]

    cloud.devices = [wifi_lock(SECOND_LOCK_SN)]
    await press_refresh(hass, entry)
    assert len(accounts) == 3
    assert accounts[2].calls == [("start", (SECOND_LOCK_SN,))]
    assert lock_entry_ids(hass, LOCK_SN) == []
    assert lock_entry_ids(hass, SECOND_LOCK_SN) == [entry.entry_id]


async def test_an_unlock_over_the_broker_is_confirmed_by_the_locks_report(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the library's own account on a loopback broker the unlock of the station-less
    lock goes over it and the lock's status report confirms it."""
    pki = make_mqtt_pki()
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock())
    cloud.mqtt_answer = pki.register_answer()
    broker = FakeMqttBroker(pki)
    await broker.async_start()
    lock = FakeMqttLock(
        broker=broker,
        serial=LOCK_SN,
        product_code="T85L0",
        owner_user_id=SYNTHETIC.account_id,
        state_code=4,
    )
    lock.attach()
    monkeypatch.setattr(
        runtime,
        "EufyMqttAccount",
        functools.partial(EufyMqttAccount, port=broker.port, server_ca_pem=pki.ca_pem),
    )
    try:
        entry = await set_up_account(hass, hass_storage, clouds, cloud)
        account = entry.runtime_data.lock_mqtt
        assert isinstance(account, EufyMqttAccount)
        await account.async_wait_connected(5)
        await broker.wait_for(lambda: any(t.endswith("/res") for _, t, _ in broker.subscriptions))

        async with asyncio.timeout(10):
            await hass.services.async_call(
                LOCK_DOMAIN, "unlock", {ATTR_ENTITY_ID: lock_id(hass)}, blocking=True
            )

        assert [action for action, _ in lock.received] == [LockAction.UNLOCK]
        assert lock.refused == []
        assert state_of(hass, lock_id(hass)) == HALockState.UNLOCKED
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await broker.async_stop()


def battery_id(hass: HomeAssistant, serial: str = LOCK_SN) -> str:
    return entity_id_for(hass, SENSOR_DOMAIN, serial, BATTERY_KEY)


def battery_lock(level: str) -> dict[str, Any]:
    """A Wi-Fi lock whose device-list entry names ``level`` as its battery level."""
    lock = wifi_lock()
    lock["params"] = [
        *lock["params"],
        {"param_type": LOCK_BATTERY_PARAM, "param_value": level, "update_time": 1.7e9},
    ]
    return lock


async def test_a_station_less_lock_shows_its_battery_level_and_keeps_it_over_a_restart(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A battery sensor on the lock's own device shows the device list's level; after a
    reload with no device-list fetch it shows the level the library kept in its cache."""
    del accounts
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55"))
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    await start_fetch_done(hass)

    entity_id = battery_id(hass)
    assert state_of(hass, entity_id) == "55"
    attributes = state_attributes(hass, entity_id)
    assert attributes[ATTR_DEVICE_CLASS] == "battery"
    assert attributes[ATTR_UNIT_OF_MEASUREMENT] == PERCENTAGE
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, LOCK_SN), entry.entry_id)
    row = er.async_get(hass).async_get(entity_id)
    assert device is not None
    assert row is not None
    assert (row.device_id, row.config_entry_id) == (device.id, entry.entry_id)

    async def no_fetch(self: EufySecurity) -> int:
        del self
        return 0

    monkeypatch.setattr(EufySecurity, "async_refresh_cloud_state", no_fetch)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert state_of(hass, entity_id) == "55"


async def test_a_station_less_lock_that_reported_no_level_shows_unknown(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """No battery level in the device list and no report: the sensor exists and shows
    unknown, not unavailable."""
    del accounts
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock())
    await set_up_account(hass, hass_storage, clouds, cloud)
    await start_fetch_done(hass)

    assert state_of(hass, battery_id(hass)) == STATE_UNKNOWN


async def test_a_station_less_lock_the_library_gives_no_battery_gets_no_battery_sensor(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``EufySecurity.has_battery`` False for the lock: no battery sensor; the lock is
    built as before."""
    del accounts

    def no_battery(self: EufySecurity, device_sn: str) -> bool:
        del self
        return device_sn != LOCK_SN

    monkeypatch.setattr(EufySecurity, "has_battery", no_battery)
    await set_up_account(
        hass,
        hass_storage,
        clouds,
        lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55")),
    )
    await start_fetch_done(hass)

    assert state_of(hass, lock_id(hass)) == HALockState.LOCKED
    unique_id = entity_unique_id(LOCK_SN, BATTERY_KEY)
    assert er.async_get(hass).async_get_entity_id(SENSOR_DOMAIN, DOMAIN, unique_id) is None


async def test_the_battery_sensor_follows_the_locks_report_over_the_broker(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lock's own status report over the broker names a new level: the sensor shows it
    (``LockBatteryChanged``), the device list's older level before it."""
    pki = make_mqtt_pki()
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55"))
    cloud.mqtt_answer = pki.register_answer()
    broker = FakeMqttBroker(pki)
    await broker.async_start()
    lock = FakeMqttLock(
        broker=broker,
        serial=LOCK_SN,
        product_code="T85L0",
        owner_user_id=SYNTHETIC.account_id,
        state_code=4,
        battery=37,
    )
    lock.attach()
    monkeypatch.setattr(
        runtime,
        "EufyMqttAccount",
        functools.partial(EufyMqttAccount, port=broker.port, server_ca_pem=pki.ca_pem),
    )
    try:
        entry = await set_up_account(hass, hass_storage, clouds, cloud)
        account = entry.runtime_data.lock_mqtt
        assert isinstance(account, EufyMqttAccount)
        await account.async_wait_connected(5)
        await broker.wait_for(lambda: any(t.endswith("/res") for _, t, _ in broker.subscriptions))
        await start_fetch_done(hass)
        assert state_of(hass, battery_id(hass)) == "55"

        await lock.async_report(4)
        await wait_until(lambda: state_of(hass, battery_id(hass)) == "37")
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await broker.async_stop()


async def test_a_station_less_lock_with_an_unknown_battery_rule_gets_a_battery_sensor(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``EufySecurity.has_battery`` None (a model without a settings list): the sensor is
    built and shows the device list's level."""
    del accounts

    def unknown(self: EufySecurity, device_sn: str) -> bool | None:
        del self, device_sn
        return None

    monkeypatch.setattr(EufySecurity, "has_battery", unknown)
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55"))
    await set_up_account(hass, hass_storage, clouds, cloud)
    await start_fetch_done(hass)

    assert state_of(hass, battery_id(hass)) == "55"


async def test_an_unloaded_entry_leaves_no_battery_listener(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """The battery sensor listens on its signal while loaded and not after the unload."""
    del accounts
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55"))
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    signal = detections.lock_battery_signal(entry.entry_id, LOCK_SN)
    assert hass.data.get(DATA_DISPATCHER, {}).get(signal)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert not hass.data.get(DATA_DISPATCHER, {}).get(signal)


async def test_a_battery_sensor_of_a_lock_the_list_no_longer_names_shows_unknown(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``EufySecurity.lock_battery`` raises ``UnsupportedError`` (the latest list no longer
    names the lock, the reload not run yet): the sensor shows unknown."""
    del accounts
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55"))
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    await start_fetch_done(hass)
    assert state_of(hass, battery_id(hass)) == "55"

    def gone(self: EufySecurity, device_sn: str) -> None:
        del self
        raise UnsupportedError("not listed", device_sn=device_sn)

    monkeypatch.setattr(EufySecurity, "lock_battery", gone)
    async_dispatcher_send(
        hass,
        detections.lock_battery_signal(entry.entry_id, LOCK_SN),
        LockBatteryChanged(device_sn=LOCK_SN, level=40, source=LockStateSource.CLOUD),
    )
    await hass.async_block_till_done()

    assert state_of(hass, battery_id(hass)) == STATE_UNKNOWN


async def test_the_station_less_battery_sensor_is_a_diagnostic_measurement(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """A measurement (long-term statistics) in the diagnostic category, as a station's
    battery sensor."""
    del accounts
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55"))
    await set_up_account(hass, hass_storage, clouds, cloud)
    entity_id = battery_id(hass)

    assert state_attributes(hass, entity_id)[ATTR_STATE_CLASS] == SensorStateClass.MEASUREMENT
    row = er.async_get(hass).async_get(entity_id)
    assert row is not None
    assert row.entity_category is EntityCategory.DIAGNOSTIC


# ── several entries listing one lock ─────────────────────────────────────────


async def test_a_refresh_that_swaps_one_station_less_lock_for_another_reloads_the_entry(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """The same number of such locks after a refresh, another serial: a reload that starts
    the account for the new lock and gives it the entity."""
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock())
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    cloud.devices = [wifi_lock(SECOND_LOCK_SN)]
    cloud.owner_ids[SECOND_LOCK_SN] = SYNTHETIC.account_id

    await press_refresh(hass, entry)

    assert len(accounts) == 2
    assert accounts[1].calls == [("start", (SECOND_LOCK_SN,))]
    assert lock_entry_ids(hass, SECOND_LOCK_SN) == [entry.entry_id]


async def test_a_refused_command_names_the_station_less_lock_by_its_device(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no station, the account-refusal message names the lock's own device."""
    del accounts
    entry = await set_up_account(
        hass,
        hass_storage,
        clouds,
        lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock()),
    )

    async def rejected(serial: str, **_: Any) -> None:
        raise AccountRejectedError(1950, -104, device_sn=serial)

    monkeypatch.setattr(entry.runtime_data.eufy, "async_unlock", rejected)
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            LOCK_DOMAIN, "unlock", {ATTR_ENTITY_ID: lock_id(hass)}, blocking=True
        )
    assert raised.value.translation_key == "account_rejected"
    assert raised.value.translation_placeholders == {"station": "Door", "target": "Lock"}


def owner_cloud(*devices: dict[str, Any]) -> FakeCloud:
    return lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, *(devices or (wifi_lock(),)))


def member_cloud(*devices: dict[str, Any]) -> FakeCloud:
    return lock_cloud(SYNTHETIC.account_id, MEMBER_ID, *(devices or (wifi_lock(),)))


@pytest.mark.parametrize("owner_first", [True, False], ids=["owner-first", "owner-second"])
async def test_two_entries_listing_one_lock_build_it_once_on_the_owners_entry(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
    owner_first: bool,
) -> None:
    """Whichever entry is set up first, the owner's entry has the one lock entity and the
    only MQTT account; the shared entry builds nothing for it (reloaded when the owner's
    entry takes the lock over)."""
    seed_account(hass_storage, clouds, owner_cloud())
    seed_account(hass_storage, clouds, member_cloud(), MEMBER_EMAIL)
    if owner_first:
        owner = await start_account(hass)
        member = await start_account(hass, MEMBER_EMAIL)
    else:
        member = await start_account(hass, MEMBER_EMAIL)
        member_data = member.runtime_data
        assert served_by(member) == {LOCK_SN: "mqtt"}
        assert lock_entry_ids(hass) == [member.entry_id]
        owner = await start_account(hass)
        await hass.async_block_till_done()
        # The owner's entry took the lock over: the shared entry was reloaded.
        assert member.state is ConfigEntryState.LOADED
        assert member.runtime_data is not member_data

    assert served_by(owner) == {LOCK_SN: "mqtt"}
    assert served_by(member) == {LOCK_SN: "other_account"}
    assert lock_entry_ids(hass) == [owner.entry_id]
    assert owner.runtime_data.lock_mqtt is not None
    assert member.runtime_data.lock_mqtt is None
    assert [account.cloud for account in accounts if account.calls[-1][0] != "stop"] == [
        owner.runtime_data.eufy.cloud
    ]


async def test_between_shared_entries_the_first_set_up_builds_the_lock(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    del accounts
    first = await set_up_account(
        hass, hass_storage, clouds, lock_cloud(OTHER_OWNER_ID, SYNTHETIC.account_id, wifi_lock())
    )
    second = await set_up_account(
        hass, hass_storage, clouds, lock_cloud(OTHER_OWNER_ID, MEMBER_ID, wifi_lock()), MEMBER_EMAIL
    )

    assert served_by(second) == {LOCK_SN: "other_account"}
    assert lock_entry_ids(hass) == [first.entry_id]


async def test_the_shared_entry_takes_the_lock_once_the_owners_entry_unloads(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    del accounts
    owner = await set_up_account(hass, hass_storage, clouds, owner_cloud())
    member = await set_up_account(hass, hass_storage, clouds, member_cloud(), MEMBER_EMAIL)
    member_data = member.runtime_data

    assert await hass.config_entries.async_unload(owner.entry_id)
    await hass.async_block_till_done()

    assert member.state is ConfigEntryState.LOADED
    assert member.runtime_data is not member_data  # reloaded
    assert served_by(member) == {LOCK_SN: "mqtt"}
    assert lock_entry_ids(hass) == [member.entry_id]
    assert member.runtime_data.lock_mqtt is not None


async def test_a_claim_released_while_home_assistant_stops_reloads_nothing(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """Each client closes at the stop and releases its claims; the entry waiting for the
    lock is not reloaded into the shutdown."""
    del accounts
    owner = await set_up_account(hass, hass_storage, clouds, owner_cloud())
    member = await set_up_account(hass, hass_storage, clouds, member_cloud(), MEMBER_EMAIL)
    member_data = member.runtime_data

    hass.set_state(CoreState.stopping)
    try:
        assert await hass.config_entries.async_unload(owner.entry_id)
        await hass.async_block_till_done()
        assert member.runtime_data is member_data
    finally:
        hass.set_state(CoreState.running)


async def lock_and_station_entries(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    fake_station: FakeStation,
    *,
    lock_first: bool = False,
) -> tuple[FakeCloud, MockConfigEntry, MockConfigEntry]:
    """Entry C lists the station only, entry A only the Wi-Fi lock paired to it, and A
    builds the lock: C's fake cloud, C and A."""
    station_cloud = FakeCloud.for_stations(fake_station)
    seed_account(hass_storage, clouds, station_cloud)
    seed_account(
        hass_storage,
        clouds,
        lock_cloud(SYNTHETIC.account_id, MEMBER_ID, wifi_lock(station_sn=fake_station.serial)),
        MEMBER_EMAIL,
    )
    if lock_first:
        lock_entry = await start_account(hass, MEMBER_EMAIL)
        station_entry = await start_account(hass)
    else:
        station_entry = await start_account(hass)
        lock_entry = await start_account(hass, MEMBER_EMAIL)
    await hass.async_block_till_done()
    assert served_by(lock_entry) == {LOCK_SN: "mqtt"}
    assert lock_entry_ids(hass) == [lock_entry.entry_id]
    return station_cloud, station_entry, lock_entry


def add_the_lock(station_cloud: FakeCloud, fake_station: FakeStation) -> None:
    station_cloud.devices.append(wifi_lock(station_sn=fake_station.serial))
    station_cloud.owner_ids[LOCK_SN] = SYNTHETIC.account_id


def drop_the_lock(station_cloud: FakeCloud) -> None:
    station_cloud.devices = [d for d in station_cloud.devices if d["device_sn"] != LOCK_SN]


@pytest.mark.parametrize("lock_first", [True, False], ids=["lock-entry-first", "station-first"])
async def test_the_lock_moves_to_the_stations_entry_once_its_list_names_it(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    fake_station: FakeStation,
    accounts: list[RecordingMqttAccount],
    lock_first: bool,
) -> None:
    """A builds the lock. C's list adds the lock: A reloads without it and the one entity is
    C's, on the station's lock under the station. C's list drops it again: A reloads and
    has it."""
    del accounts
    station_cloud, station_entry, lock_entry = await lock_and_station_entries(
        hass, hass_storage, clouds, fake_station, lock_first=lock_first
    )

    add_the_lock(station_cloud, fake_station)
    await press_refresh(hass, station_entry)

    assert served_by(lock_entry) == {LOCK_SN: "other_account"}
    assert lock_entry_ids(hass) == [station_entry.entry_id]
    station_device_row = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, fake_station.serial), station_entry.entry_id
    )
    lock_device_row = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, LOCK_SN), station_entry.entry_id
    )
    assert station_device_row is not None
    assert lock_device_row is not None
    assert lock_device_row.via_device_id == station_device_row.id

    drop_the_lock(station_cloud)
    await press_refresh(hass, station_entry)

    assert served_by(lock_entry) == {LOCK_SN: "mqtt"}
    assert lock_entry_ids(hass) == [lock_entry.entry_id]


def reloaded(entry: MockConfigEntry) -> asyncio.Event:
    """An event set once ``entry`` is loaded again by a reload."""
    data = entry.runtime_data
    done = asyncio.Event()

    def _changed() -> None:
        if entry.state is ConfigEntryState.LOADED and entry.runtime_data is not data:
            done.set()

    entry.async_on_state_change(_changed)
    return done


def hand_over_errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Home Assistant's errors adding a lock entity (a unique id another entity holds, an
    entity of an unloaded entry) or running a state listener."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR
        and record.name in ("homeassistant.components.lock", "homeassistant.helpers.event")
    ]


def battery_rows(hass: HomeAssistant, serial: str = LOCK_SN) -> list[tuple[str | None, str | None]]:
    """(config entry, state) of each battery sensor row of ``serial``."""
    unique_id = entity_unique_id(serial, BATTERY_KEY)
    return [
        (row.config_entry_id, state_of(hass, row.entity_id))
        for row in er.async_get(hass).entities.values()
        if row.platform == DOMAIN and row.domain == SENSOR_DOMAIN and row.unique_id == unique_id
    ]


def live_battery_entry_ids(hass: HomeAssistant, serial: str = LOCK_SN) -> list[str | None]:
    """The config entry of each battery sensor row of ``serial`` an entity writes."""
    return [
        entry_id
        for entry_id, state in battery_rows(hass, serial)
        if state not in (None, STATE_UNAVAILABLE)
    ]


def sensor_add_errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Home Assistant's errors adding a sensor entity (a unique id another entity holds)."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR and record.name == "homeassistant.components.sensor"
    ]


async def wait_for(event: asyncio.Event) -> None:
    async with asyncio.timeout(10):
        await event.wait()


def hold_platform_unload(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    entry: MockConfigEntry,
    until: asyncio.Event,
    *,
    after: bool = False,
    reached: asyncio.Event | None = None,
) -> None:
    """Hold ``entry``'s platform unloads until ``until`` is set: before they start, or with
    ``after`` once they are done (the entry's on-unload callbacks not yet run); ``reached``
    is set when the hold starts."""
    real = hass.config_entries.async_unload_platforms

    async def hold() -> None:
        if reached is not None:
            reached.set()
        await wait_for(until)

    async def held(unloading: Any, platforms: Iterable[Any]) -> bool:
        if unloading.entry_id == entry.entry_id and not after:
            await hold()
        unloaded = await real(unloading, platforms)
        if unloading.entry_id == entry.entry_id and after:
            await hold()
        return unloaded

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", held)


async def test_the_lock_entry_adds_the_lock_once_the_stations_entry_dropped_its_own(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    fake_station: FakeStation,
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """C's list drops the lock and A's reload (C released the claim) finishes while C still
    has its lock entity: C's discover not returned yet, C's reload not unloaded. A adds the
    lock and its battery sensor once C's entities are gone, not as second entities of the
    same unique ids; its own entity removed later is not taken for another hand-over."""
    del accounts
    station_cloud, station_entry, lock_entry = await lock_and_station_entries(
        hass, hass_storage, clouds, fake_station
    )
    add_the_lock(station_cloud, fake_station)
    await press_refresh(hass, station_entry)
    assert lock_entry_ids(hass) == [station_entry.entry_id]

    lock_reloaded = reloaded(lock_entry)
    eufy = station_entry.runtime_data.eufy
    discover = eufy.async_discover

    async def discover_until_reloaded(**kwargs: Any) -> Any:
        stations = await discover(**kwargs)
        await wait_for(lock_reloaded)
        return stations

    monkeypatch.setattr(eufy, "async_discover", discover_until_reloaded)
    hold_platform_unload(hass, monkeypatch, station_entry, lock_reloaded)
    drop_the_lock(station_cloud)
    await press_refresh(hass, station_entry)

    assert lock_reloaded.is_set()
    assert served_by(lock_entry) == {LOCK_SN: "mqtt"}
    assert lock_entry_ids(hass) == [lock_entry.entry_id]
    assert hand_over_errors(caplog) == []
    assert live_battery_entry_ids(hass) == [lock_entry.entry_id]
    assert sensor_add_errors(caplog) == []

    # Its entity going later, with A loaded, is no hand-over to act on.
    er.async_get(hass).async_remove(lock_id(hass))
    await hass.async_block_till_done()
    assert lock_entry_ids(hass) == []
    assert hand_over_errors(caplog) == []


@pytest.mark.parametrize(
    ("key", "param", "platform"),
    [
        ("auto_lock", AUTO_LOCK_PARAM, "binary_sensor"),
        ("auto_lock_seconds", AUTO_LOCK_SECONDS_PARAM, "sensor"),
    ],
)
async def test_a_locks_settings_move_with_it_to_the_other_entry(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    fake_station: FakeStation,
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    key: str,
    param: int,
    platform: str,
) -> None:
    """As above, both lists naming the lock's auto-lock or its timer. A reads its list while
    C still has its entity of the setting: A adds its own once C's is gone, not as a second
    entity of the same unique id."""
    del accounts
    station_cloud, station_entry, lock_entry = await lock_and_station_entries(
        hass, hass_storage, clouds, fake_station
    )
    unique_id = entity_unique_id(LOCK_SN, key)
    registry = er.async_get(hass)

    def holders() -> list[str | None]:
        """The config entry of each live entity of the setting."""
        return [
            row.config_entry_id
            for row in registry.entities.values()
            if row.unique_id == unique_id
            and state_of(hass, row.entity_id) not in (None, STATE_UNAVAILABLE)
        ]

    fake_station.params[1] = {1101: "61"}  # the station reports the lock
    add_the_lock(station_cloud, fake_station)
    station_cloud.devices[-1]["device_channel"] = 1
    for device in (station_cloud.devices[-1], clouds[MEMBER_EMAIL].devices[0]):
        device["params"].append({"param_type": param, "param_value": "1"})
    await press_refresh(hass, station_entry)
    await press_refresh(hass, station_entry)  # the reload's cached list names no setting
    assert holders() == [station_entry.entry_id]

    read = asyncio.Event()
    lock_reloaded = reloaded(lock_entry)

    async def read_the_list() -> None:
        await wait_for(lock_reloaded)
        await lock_entry.runtime_data.eufy.async_refresh_cloud_state()
        assert lock_entry.runtime_data.eufy.lock_settings(LOCK_SN) is not None
        await asyncio.sleep(0)
        rows = [row for row in registry.entities.values() if row.unique_id == unique_id]
        assert [row.config_entry_id for row in rows] == [station_entry.entry_id]
        read.set()

    eufy = station_entry.runtime_data.eufy
    discover = eufy.async_discover

    async def discover_until_read(**kwargs: Any) -> Any:
        stations = await discover(**kwargs)
        await wait_for(read)
        return stations

    monkeypatch.setattr(eufy, "async_discover", discover_until_read)
    hold_platform_unload(hass, monkeypatch, station_entry, read)
    drop_the_lock(station_cloud)
    reading = hass.async_create_task(read_the_list())
    await press_refresh(hass, station_entry)
    await reading

    assert served_by(lock_entry) == {LOCK_SN: "mqtt"}
    assert holders() == [lock_entry.entry_id]
    assert [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR and record.name == f"homeassistant.components.{platform}"
    ] == []


async def test_the_stations_entry_adds_the_lock_once_the_lock_entry_dropped_its_own(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    fake_station: FakeStation,
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """C's list adds the lock and C's reload finishes while A, which lost the lock, still
    has its lock entity (A's unload held), which writes a state meanwhile: C adds the lock
    once A's entity is gone."""
    del accounts
    station_cloud, station_entry, lock_entry = await lock_and_station_entries(
        hass, hass_storage, clouds, fake_station
    )
    release_lock_entry = asyncio.Event()
    hold_platform_unload(hass, monkeypatch, lock_entry, release_lock_entry)
    station_reloaded = reloaded(station_entry)
    add_the_lock(station_cloud, fake_station)
    await press_button(hass, station_entry)
    await wait_for(station_reloaded)
    lock_entity = lock_id(hass)
    hass.states.async_set(lock_entity, HALockState.LOCKED, state_attributes(hass, lock_entity))
    await asyncio.sleep(0)
    assert lock_entry_ids(hass) == [lock_entry.entry_id]

    release_lock_entry.set()
    await hass.async_block_till_done()

    assert served_by(lock_entry) == {LOCK_SN: "other_account"}
    assert lock_entry_ids(hass) == [station_entry.entry_id]
    assert hand_over_errors(caplog) == []


def held_lock_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The warnings about an entity of a lock another entry's entity still holds."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "custom_components.eufy_home_security.entity"
        and record.levelno == logging.WARNING
    ]


@dataclass
class _Later:
    """A timer the hand-over wait scheduled: its delay, its action, whether it was cancelled."""

    delay: float
    action: Callable[[Any], None]
    cancelled: bool = False


def record_call_later(monkeypatch: pytest.MonkeyPatch) -> list[_Later]:
    """The lock platform's and the hand-over wait's ``async_call_later`` timers, run by the
    test instead of the clock (moving the clock would also end Home Assistant's wait on a
    held unload)."""
    timers: list[_Later] = []

    def call_later(_hass: HomeAssistant, delay: float, action: Callable[[Any], None]) -> Any:
        timer = _Later(delay, action)
        timers.append(timer)

        def cancel() -> None:
            timer.cancelled = True

        return cancel

    monkeypatch.setattr(lock_platform, "async_call_later", call_later)
    monkeypatch.setattr(entity_module, "async_call_later", call_later)
    return timers


@pytest.mark.parametrize("ending", ["released-in-time", "entry-unloaded", "still-held"])
async def test_a_lock_another_entry_holds_past_the_bound_is_logged(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    fake_station: FakeStation,
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    ending: str,
) -> None:
    """C's list adds the lock while A, which lost it, keeps its entity (A's unload held): C's
    setup arms one ``LOCK_HELD_WARNING_SECONDS`` timer, whose end logs a WARNING naming A's
    entity and the lock while it still waits; none when A's entity went in time, and C's
    unload cancels it."""
    del accounts
    station_cloud, station_entry, lock_entry = await lock_and_station_entries(
        hass, hass_storage, clouds, fake_station
    )
    timers = record_call_later(monkeypatch)
    release_lock_entry = asyncio.Event()
    hold_platform_unload(hass, monkeypatch, lock_entry, release_lock_entry)
    station_reloaded = reloaded(station_entry)
    add_the_lock(station_cloud, fake_station)
    await press_button(hass, station_entry)
    await wait_for(station_reloaded)
    lock_entity = lock_id(hass)
    (timer,) = timers
    assert timer.delay == LOCK_HELD_WARNING_SECONDS == 120  # docs/usage.md: 2 minutes
    assert held_lock_warnings(caplog) == []

    if ending == "released-in-time":
        release_lock_entry.set()
        await hass.async_block_till_done()
        assert lock_entry_ids(hass) == [station_entry.entry_id]
        timer.action(dt_util.utcnow())
        assert held_lock_warnings(caplog) == []
        return
    if ending == "entry-unloaded":
        cancelled_before_unload = timer.cancelled
        assert await hass.config_entries.async_unload(station_entry.entry_id)
        assert (cancelled_before_unload, timer.cancelled) == (False, True)
        release_lock_entry.set()
        await hass.async_block_till_done()
        return

    timer.action(dt_util.utcnow())
    (warning,) = held_lock_warnings(caplog)
    assert lock_entity in warning
    assert redact_serial(LOCK_SN) in warning
    assert lock_entry_ids(hass) == [lock_entry.entry_id]

    release_lock_entry.set()
    await hass.async_block_till_done()
    assert lock_entry_ids(hass) == [station_entry.entry_id]
    assert hand_over_errors(caplog) == []


def hold_platform_setup(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    entry: MockConfigEntry,
    until: asyncio.Event,
    reached: asyncio.Event,
) -> None:
    """Hold ``entry``'s setup once its platforms are set up (the entry still setting up)
    until ``until`` is set; ``reached`` is set when the hold starts."""
    real = hass.config_entries.async_forward_entry_setups

    async def held(setting_up: Any, platforms: Iterable[Any]) -> None:
        await real(setting_up, platforms)
        if setting_up.entry_id == entry.entry_id:
            reached.set()
            await wait_for(until)

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", held)


async def test_an_unavailable_lock_of_the_entry_that_lost_it_is_waited_for(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    fake_station: FakeStation,
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A's lock entity is unavailable (a state the entity wrote, not one its unload left)
    when C's list adds the lock: C's reload waits for it (A's unload held) and adds the lock
    once it is gone."""
    del accounts
    station_cloud, station_entry, lock_entry = await lock_and_station_entries(
        hass, hass_storage, clouds, fake_station
    )
    lock_entity = lock_id(hass)
    hass.states.async_set(lock_entity, STATE_UNAVAILABLE, state_attributes(hass, lock_entity))
    release_lock_entry = asyncio.Event()
    hold_platform_unload(hass, monkeypatch, lock_entry, release_lock_entry)
    station_reloaded = reloaded(station_entry)
    add_the_lock(station_cloud, fake_station)
    await press_button(hass, station_entry)
    await wait_for(station_reloaded)
    await asyncio.sleep(0)

    assert lock_entry_ids(hass) == [lock_entry.entry_id]
    assert hand_over_errors(caplog) == []

    release_lock_entry.set()
    await hass.async_block_till_done()

    assert served_by(lock_entry) == {LOCK_SN: "other_account"}
    assert lock_entry_ids(hass) == [station_entry.entry_id]
    assert hand_over_errors(caplog) == []


async def test_a_lock_whose_other_entity_goes_while_the_entry_sets_up_is_added(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    fake_station: FakeStation,
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """C's list adds the lock, C's lock platform waits for A's entity, and A's entity goes
    while C's setup still runs (held after its platforms): C adds the lock."""
    del accounts
    station_cloud, station_entry, lock_entry = await lock_and_station_entries(
        hass, hass_storage, clouds, fake_station
    )
    release_lock_entry = asyncio.Event()
    hold_platform_unload(hass, monkeypatch, lock_entry, release_lock_entry)
    release_station_entry = asyncio.Event()
    platforms_set_up = asyncio.Event()
    hold_platform_setup(hass, monkeypatch, station_entry, release_station_entry, platforms_set_up)
    lock_entity_gone = asyncio.Event()

    @callback
    def _lock_changed(event: Event[EventStateChangedData]) -> None:
        new_state = event.data["new_state"]
        if new_state is None or new_state.attributes.get(ATTR_RESTORED):
            lock_entity_gone.set()

    unsubscribe = async_track_state_change_event(hass, lock_id(hass), _lock_changed)
    add_the_lock(station_cloud, fake_station)
    await press_button(hass, station_entry)
    await wait_for(platforms_set_up)
    assert lock_entry_ids(hass) == [lock_entry.entry_id]

    release_lock_entry.set()
    await wait_for(lock_entity_gone)
    unsubscribe()
    await asyncio.sleep(0)
    state_while_held = station_entry.state
    assert state_while_held is ConfigEntryState.SETUP_IN_PROGRESS
    release_station_entry.set()
    await hass.async_block_till_done()

    assert station_entry.state is ConfigEntryState.LOADED
    assert served_by(lock_entry) == {LOCK_SN: "other_account"}
    assert lock_entry_ids(hass) == [station_entry.entry_id]
    assert hand_over_errors(caplog) == []


@pytest.mark.parametrize("while_unloading", [True, False], ids=["while-unloading", "after-unload"])
async def test_a_lock_whose_other_entity_goes_once_the_entry_unloads_is_not_added(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    fake_station: FakeStation,
    accounts: list[RecordingMqttAccount],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    while_unloading: bool,
) -> None:
    """C waits for A's lock entity to go (A's unload held) and is unloaded: A's entity going
    after C's platforms unloaded, or after C's unload, adds nothing to C, and A builds the
    lock again once C released its claims."""
    del accounts
    station_cloud, station_entry, lock_entry = await lock_and_station_entries(
        hass, hass_storage, clouds, fake_station
    )
    release_lock_entry = asyncio.Event()
    hold_platform_unload(hass, monkeypatch, lock_entry, release_lock_entry)
    station_reloaded = reloaded(station_entry)
    add_the_lock(station_cloud, fake_station)
    await press_button(hass, station_entry)
    await wait_for(station_reloaded)
    assert lock_entry_ids(hass) == [lock_entry.entry_id]

    if while_unloading:
        lock_entity_gone = asyncio.Event()

        @callback
        def _lock_changed(event: Event[EventStateChangedData]) -> None:
            new_state = event.data["new_state"]
            if new_state is None or new_state.attributes.get(ATTR_RESTORED):
                lock_entity_gone.set()

        unsubscribe = async_track_state_change_event(hass, lock_id(hass), _lock_changed)
        platforms_unloaded = asyncio.Event()
        hold_platform_unload(
            hass,
            monkeypatch,
            station_entry,
            lock_entity_gone,
            after=True,
            reached=platforms_unloaded,
        )
        unload = hass.async_create_task(hass.config_entries.async_unload(station_entry.entry_id))
        await wait_for(platforms_unloaded)
        release_lock_entry.set()
        assert await unload
        unsubscribe()
    else:
        assert await hass.config_entries.async_unload(station_entry.entry_id)
        release_lock_entry.set()
    await hass.async_block_till_done()

    assert served_by(lock_entry) == {LOCK_SN: "mqtt"}
    assert lock_entry_ids(hass) == [lock_entry.entry_id]
    assert hand_over_errors(caplog) == []


@pytest.mark.usefixtures("accounts", "confirmed_at_once")
async def test_an_offline_status_that_lands_while_the_entry_sets_up_shows(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lock and its battery sensor go unavailable for a status that lands after they are
    added and before the router consumes events, without waiting for a later change."""
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55"))
    forward = hass.config_entries.async_forward_entry_setups
    before: list[tuple[list[str | None], bool]] = []

    async def forward_then_list(entry: Any, platforms: Any) -> None:
        await forward(entry, platforms)
        shown = [state_of(hass, e) for e in (lock_id(hass), battery_id(hass))]
        before.append((shown, entry.runtime_data.router._consuming))
        for _ in range(2):  # the second list confirms the first
            await list_online(entry, cloud, "0")

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", forward_then_list)
    await set_up_account(hass, hass_storage, clouds, cloud)

    [(shown, consuming)] = before
    assert STATE_UNAVAILABLE not in shown
    assert consuming is False
    assert [state_of(hass, e) for e in (lock_id(hass), battery_id(hass))] == [STATE_UNAVAILABLE] * 2


async def test_an_unloaded_entry_leaves_no_online_listener(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """The lock, its battery and its Lock operation event listen on the online signal
    while loaded and not after the unload."""
    del accounts
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, battery_lock("55"))
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    signal = detections.lock_online_signal(entry.entry_id, LOCK_SN)
    assert len(hass.data.get(DATA_DISPATCHER, {}).get(signal, {})) == 3

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert not hass.data.get(DATA_DISPATCHER, {}).get(signal)


@pytest.mark.usefixtures("accounts", "confirmed_at_once")
async def test_a_lock_of_a_homebase_stays_available_when_the_list_names_it_offline(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    fake_station: FakeStation,
) -> None:
    """A lock paired to a station that keeps its session follows that session, not the
    device list's online status."""
    cloud = FakeCloud.for_stations(fake_station)
    cloud.devices.append(wifi_lock(station_sn=fake_station.serial))
    cloud.owner_ids[LOCK_SN] = SYNTHETIC.account_id
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    assert entry.runtime_data.coordinators[fake_station.serial].station.connected
    shown = state_of(hass, lock_id(hass))
    assert shown not in (None, STATE_UNAVAILABLE)

    cloud.set_online_status(LOCK_SN, hub_status="0", device_status="0")
    cloud.set_online_status(fake_station.serial, hub_status="0")
    for _ in range(2):
        await entry.runtime_data.eufy.async_refresh_cloud_state()
    await hass.async_block_till_done()
    assert entry.runtime_data.eufy.device_online(LOCK_SN) is None
    assert state_of(hass, lock_id(hass)) == shown


async def test_a_push_for_a_lock_no_station_serves_shows_who_operated_it(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    clouds: dict[str, FakeCloud],
    accounts: list[RecordingMqttAccount],
) -> None:
    """A lock or unlock push of a lock no station serves sets ``changed_by`` and fires
    the Lock operation event, with the push's own time and method."""
    del accounts
    cloud = lock_cloud(SYNTHETIC.account_id, SYNTHETIC.account_id, wifi_lock())
    entry = await set_up_account(hass, hass_storage, clouds, cloud)
    entity = lock_id(hass)
    event_id = entity_id_for(hass, EVENT_DOMAIN, LOCK_SN, LOCK_OPERATION_EVENT_KEY)
    t_ms = now_ms()
    inner = {
        "msg_type": 1,
        "event_type": 260,
        "device_sn": LOCK_SN,
        "station_sn": LOCK_SN,
        "person_name": "Alex",
        "event_time": t_ms,
    }
    entry.runtime_data.eufy._on_push(
        decode_push({"payload": json.dumps(inner), "app_tab": "eufy_security"})
    )
    await hass.async_block_till_done()
    await wait_until(
        lambda: (
            (state := hass.states.get(entity)) is not None
            and state.attributes.get(ATTR_CHANGED_BY) == "Alex"
        )
    )
    fired = hass.states.get(event_id)
    assert fired is not None
    assert fired.attributes.get("event_type") == "unlocked"
    assert fired.attributes[ATTR_PERSON_NAME] == "Alex"
    assert fired.attributes[ATTR_LOCK_SOURCE] == "fingerprint"
    assert fired.attributes[ATTR_AUTHENTICATED] is True
    assert fired.attributes[ATTR_TRIGGERED_AT] == dt_util.utc_from_timestamp(t_ms / 1000).isoformat(
        timespec="milliseconds"
    )
