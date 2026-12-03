"""Registry rows across a library release that retires, reshapes or renames setting keys.

Doorbells paired to the fake HomeBase, on real product codes: a retired key loses its
row, a select that became a flags setting gives way to its member switches, and a
renamed key's row moves to the new unique id before the stale-row cleanup runs.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from typing import Any, Final

import pytest
from conftest import add_entry, setup_entry
from eufy_home_security import EufySecurity, Station
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation, camera_device
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

import custom_components.eufy_home_security as integration
from custom_components.eufy_home_security.const import DOMAIN

# Synthetic serials on real product prefixes, with the product code each pairs as.
T8210_SN: Final = "T8210P0000000001"
T8214C_SN: Final = "T8214P0000000002"
T8213_SN: Final = "T8213P0000000001"
T8214_SN: Final = "T8214P0000000001"
T8203_SN: Final = "T8203P0000000001"
T8215_SN: Final = "T8215P0000000001"
_PAIRED: Final = (
    (T8210_SN, 1, "T8210"),
    (T8214C_SN, 2, "T8214C"),
    (T8213_SN, 3, "T8213"),
    (T8214_SN, 4, "T8214"),
    (T8203_SN, 5, "T8203"),
    (T8215_SN, 6, "T8215"),
)
_OLD_PACKAGES: Final = "device_packages_live_check_swich"
_NEW_PACKAGES: Final = "device_packages_live_check_switch"


@pytest.fixture(autouse=True)
def _no_quick_responses(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake HomeBase does not answer a doorbell's quick-response read; skip its wait."""

    async def none(station: Station, device_sn: str) -> tuple[()]:
        return ()

    monkeypatch.setattr(Station, "async_quick_responses", none)


def _pair(fake_cloud: FakeCloud, fake_station: FakeStation) -> None:
    for serial, channel, code in _PAIRED:
        device: dict[str, Any] = camera_device(
            serial, station_sn=fake_station.serial, channel=channel, name=code
        )
        device["device_new_pn"] = code
        fake_cloud.devices.append(device)


def _row(
    registry: er.EntityRegistry,
    entry: MockConfigEntry,
    domain: Platform,
    unique_id: str,
    object_id: str,
) -> er.RegistryEntry:
    """A setting row as an earlier release registered it: a literal name, config category."""
    return registry.async_get_or_create(
        domain,
        DOMAIN,
        unique_id,
        config_entry=entry,
        suggested_object_id=object_id,
        original_name=object_id.replace("_", " ").capitalize(),
        entity_category=EntityCategory.CONFIG,
    )


def _moved_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == integration.__name__
        and record.levelno == logging.INFO
        and record.getMessage().startswith("Setting of ")
    ]


def _removed(events: list[Event[er.EventEntityRegistryUpdatedData]]) -> set[str]:
    return {e.data["entity_id"] for e in events if e.data["action"] == "remove"}


async def _set_up(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    seed_warm_cache: Callable[..., None],
) -> tuple[MockConfigEntry, er.EntityRegistry]:
    """Pair the doorbells and add the entry; the caller seeds rows, then sets it up."""
    _pair(fake_cloud, fake_station)
    seed_warm_cache()
    return add_entry(hass), er.async_get(hass)


async def test_a_retired_key_and_a_select_turned_flags_lose_their_rows(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
) -> None:
    """The T8210's retired ``microphone_on_off`` (``has_setting`` False) loses its switch
    row; the T8214C's ``detection_type_set__v2``, a flags setting now, loses its select
    row and gets one switch per member."""
    entry, registry = await _set_up(hass, fake_cloud, fake_station, seed_warm_cache)
    retired = _row(registry, entry, Platform.SWITCH, f"{T8210_SN}_microphone_on_off", "mic")
    select = _row(
        registry, entry, Platform.SELECT, f"{T8214C_SN}_detection_type_set__v2", "detect_types"
    )

    assert await setup_entry(hass, entry)

    station = entry.runtime_data.coordinators[fake_station.serial].station
    assert station.has_setting("microphone_on_off", T8210_SN) is False
    assert station.has_setting("detection_type_set__v2", T8214C_SN) is True
    assert registry.async_get(retired.entity_id) is None
    assert registry.async_get(select.entity_id) is None
    assert registry.async_get_entity_id(Platform.SELECT, DOMAIN, select.unique_id) is None
    members = {
        row.unique_id
        for row in er.async_entries_for_config_entry(registry, entry.entry_id)
        if row.domain == Platform.SWITCH and row.unique_id.startswith(f"{select.unique_id}_")
    }
    assert members == {f"{select.unique_id}_{n}" for n in (0, 1, 2, 3, 4, 7)}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_renamed_key_keeps_its_row_and_entity_id(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The T8213 and T8214C package-check switches and the T8213's view select move to
    the new key's unique id with their entity id and registry row, instead of being
    forgotten as dropped keys and built again under another id; one INFO line each."""
    caplog.set_level(logging.INFO, logger=integration.__name__)
    entry, registry = await _set_up(hass, fake_cloud, fake_station, seed_warm_cache)
    rows = {
        f"{T8213_SN}_{_NEW_PACKAGES}": _row(
            registry, entry, Platform.SWITCH, f"{T8213_SN}_{_OLD_PACKAGES}", "s330_parcels"
        ),
        f"{T8214C_SN}_{_NEW_PACKAGES}": _row(
            registry, entry, Platform.SWITCH, f"{T8214C_SN}_{_OLD_PACKAGES}", "e340c_parcels"
        ),
        f"{T8213_SN}_watch_view_mode": _row(
            registry, entry, Platform.SELECT, f"{T8213_SN}_view_mode", "s330_layout"
        ),
    }
    layout = rows[f"{T8213_SN}_watch_view_mode"]
    registry.async_update_entity(
        layout.entity_id, name="Doorbell layout", disabled_by=er.RegistryEntryDisabler.USER
    )
    events = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)

    assert await setup_entry(hass, entry)

    kept = registry.async_get(layout.entity_id)
    assert kept is not None
    assert (kept.name, kept.disabled_by) == ("Doorbell layout", er.RegistryEntryDisabler.USER)
    for new_unique_id, old in rows.items():
        moved = registry.async_get(old.entity_id)
        assert moved is not None, old.entity_id
        assert (moved.id, moved.unique_id) == (old.id, new_unique_id)
        assert registry.async_get_entity_id(old.domain, DOMAIN, old.unique_id) is None
    assert not _removed(events) & {row.entity_id for row in rows.values()}
    lines = _moved_lines(caplog)
    assert len(lines) == 3
    for old in rows.values():
        assert sum(old.entity_id in line for line in lines) == 1, old.entity_id
    assert not [line for line in lines if T8213_SN in line or T8214C_SN in line]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_renamed_key_moves_only_where_its_model_lists_the_new_key(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The T8203 keeps the old package-check key, so its row stays as is; the T8215 lists
    neither key, so the cleanup forgets its row; a T8214 ``view_mode`` row is not moved
    (the view rename is the T8213's only) and is forgotten too, while the T8214 builds its
    own ``watch_view_mode`` select."""
    caplog.set_level(logging.INFO, logger=integration.__name__)
    entry, registry = await _set_up(hass, fake_cloud, fake_station, seed_warm_cache)
    kept = _row(registry, entry, Platform.SWITCH, f"{T8203_SN}_{_OLD_PACKAGES}", "dual_parcels")
    retired = _row(registry, entry, Platform.SWITCH, f"{T8215_SN}_{_OLD_PACKAGES}", "s4_parcels")
    other_model = _row(registry, entry, Platform.SELECT, f"{T8214_SN}_view_mode", "e340_layout")

    assert await setup_entry(hass, entry)

    station = entry.runtime_data.coordinators[fake_station.serial].station
    assert station.has_setting(_NEW_PACKAGES, T8215_SN) is False
    assert station.has_setting("watch_view_mode", T8214_SN) is True
    still = registry.async_get(kept.entity_id)
    assert still is not None
    assert still.unique_id == kept.unique_id
    assert registry.async_get(retired.entity_id) is None
    assert registry.async_get(other_model.entity_id) is None
    built = registry.async_get_entity_id(Platform.SELECT, DOMAIN, f"{T8214_SN}_watch_view_mode")
    assert built is not None
    assert built != other_model.entity_id
    assert _moved_lines(caplog) == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_renamed_key_never_takes_a_unique_id_a_row_holds(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A T8214 with rows of both keys keeps the new key's row; the cleanup forgets the old."""
    caplog.set_level(logging.INFO, logger=integration.__name__)
    entry, registry = await _set_up(hass, fake_cloud, fake_station, seed_warm_cache)
    old = _row(registry, entry, Platform.SWITCH, f"{T8214_SN}_{_OLD_PACKAGES}", "old_parcels")
    new = _row(registry, entry, Platform.SWITCH, f"{T8214_SN}_{_NEW_PACKAGES}", "new_parcels")

    assert await setup_entry(hass, entry)

    assert registry.async_get(old.entity_id) is None
    held = registry.async_get(new.entity_id)
    assert held is not None
    assert (held.id, held.unique_id) == (new.id, new.unique_id)
    assert _moved_lines(caplog) == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_renamed_key_stays_while_the_device_still_lists_it(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A rename to a key the device lists is skipped while the device also lists the old
    key: the T8203 lists both ``view_mode`` and the old package-check key."""
    caplog.set_level(logging.INFO, logger=integration.__name__)
    monkeypatch.setattr(integration, "_RENAMED_SETTING_KEYS", (("view_mode", _OLD_PACKAGES, None),))
    entry, registry = await _set_up(hass, fake_cloud, fake_station, seed_warm_cache)
    view = _row(registry, entry, Platform.SELECT, f"{T8203_SN}_view_mode", "dual_layout")
    events = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)

    assert await setup_entry(hass, entry)

    station = entry.runtime_data.coordinators[fake_station.serial].station
    assert station.has_setting("view_mode", T8203_SN) is True
    assert station.has_setting(_OLD_PACKAGES, T8203_SN) is True
    still = registry.async_get(view.entity_id)
    assert still is not None
    assert (still.id, still.unique_id) == (view.id, view.unique_id)
    assert view.entity_id not in _removed(events)
    assert _moved_lines(caplog) == []
    assert await hass.config_entries.async_unload(entry.entry_id)


class TestStandaloneDoorbell:
    """A T8214 on its own is its own station: its own serial's row moves too."""

    @pytest.fixture
    async def fake_station(self) -> AsyncIterator[FakeStation]:
        station = FakeStation(serial=T8214_SN, guard_mode=1)
        await station.start()
        yield station
        station.stop()

    @pytest.fixture
    def fake_cloud(self, fake_station: FakeStation) -> FakeCloud:
        device = {
            "device_sn": T8214_SN,
            "device_type": 5,
            "device_name": "Porch",
            "parent_sn": T8214_SN,
            "device_channel": 0,
            "p2p_did": SYNTHETIC.did,
            "local_ip": SYNTHETIC.station_ip,
        }
        return FakeCloud(
            devices=[device],
            owner_ids={T8214_SN: fake_station.account_id},
            cipher_keys={T8214_SN: fake_station.ecc_private_key_hex},
        )

    async def test_the_station_s_own_row_moves(
        self,
        hass: HomeAssistant,
        fake_station: FakeStation,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        seed_warm_cache()
        entry = add_entry(hass)
        registry = er.async_get(hass)
        old = _row(registry, entry, Platform.SWITCH, f"{T8214_SN}_{_OLD_PACKAGES}", "parcels")

        assert await setup_entry(hass, entry)

        moved = registry.async_get(old.entity_id)
        assert moved is not None
        assert (moved.id, moved.unique_id) == (old.id, f"{T8214_SN}_{_NEW_PACKAGES}")
        assert await hass.config_entries.async_unload(entry.entry_id)
