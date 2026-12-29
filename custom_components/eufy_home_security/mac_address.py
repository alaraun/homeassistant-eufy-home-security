"""The network address on a device's page: a MAC connection on its registry row.

Only a device list just fetched names addresses: the library keeps none in its cache, so
a record without one says nothing and the row, which Home Assistant stores, keeps its own.

Written onto rows that already exist, never passed to ``async_get_or_create``: that call
also finds a row by a connection, so a device whose address another row of the entry
holds would take over that row, its name and its area.
The address identifies a device: it is never logged and is not in the diagnostics.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Final

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval

from eufy_home_security import CloudDevice

from .const import DOMAIN, MAC_SYNC_INTERVAL_SECONDS
from .runtime import EufyConfigEntry

_LOGGER = logging.getLogger(__name__)

type _Connections = set[tuple[str, str]]

_SEPARATORS: Final = re.compile(r"[:.-]")
_MAC: Final = re.compile(r"[0-9a-f]{12}")


def _normalised(raw: str) -> str | None:
    """``raw`` in Home Assistant's form, or None for anything but one device's address.

    The device list has it with and without separators. All zeros is a placeholder; an odd
    first octet is a group address, the broadcast address among them.
    """
    digits = _SEPARATORS.sub("", raw).lower()
    if not _MAC.fullmatch(digits) or not int(digits, 16) or int(digits[:2], 16) & 1:
        return None
    return dr.format_mac(digits)


def mac_connections(devices: Iterable[CloudDevice]) -> dict[str, _Connections]:
    """The connections of each device whose record has an address field, by serial: one, or
    none for an unusable address and for one that several devices name.

    Pass every listed device, also one without a registry row (a doorbell's chime).
    """
    addresses = {
        device.device_sn: _normalised(device.mac_address)
        for device in devices
        if device.mac_address is not None
    }
    holders = Counter(addresses.values())
    return {
        serial: (
            {(dr.CONNECTION_NETWORK_MAC, address)}
            if address is not None and holders[address] == 1
            else set()
        )
        for serial, address in addresses.items()
    }


@callback
def async_sync_mac_connections(
    hass: HomeAssistant, entry: EufyConfigEntry, listed: Iterable[CloudDevice]
) -> None:
    """Give each row of the entry its device's current MAC connection, and no other one.

    Connections of other types stay, and so does the address of a device whose record
    names none, unless another device names it now. A row the registry refuses to write is
    left as it is: the setup, press or unload this runs in goes on, and the next look
    tries again.
    """
    current = mac_connections(listed)
    given = {connection for connections in current.values() for connection in connections}
    registry = dr.async_get(hass)
    wanted: list[tuple[dr.DeviceEntry, _Connections]] = []
    for row in dr.async_entries_for_config_entry(registry, entry.entry_id):
        serial = next((value for domain, value in row.identifiers if domain == DOMAIN), None)
        if serial in current:
            others = {c for c in row.connections if c[0] != dr.CONNECTION_NETWORK_MAC}
            connections = others | current[serial]
        else:
            connections = row.connections - given
        wanted.append((row, connections))
    refused: set[str] = set()

    def _write(row: dr.DeviceEntry, connections: _Connections) -> None:
        try:
            registry.async_update_device(row.id, new_connections=connections)
        except (HomeAssistantError, KeyError) as err:
            # Another row holds a connection, or this one went meanwhile. Only the type: a
            # collision's text has the address and the whole row.
            refused.add(type(err).__name__)

    # Old addresses go first: the registry refuses one that another row still holds.
    for row, connections in wanted:
        if not row.connections <= connections:
            _write(row, row.connections & connections)
    for row, connections in wanted:
        if not connections <= row.connections:
            _write(row, connections)
    if refused:
        _LOGGER.debug("MAC address not written to every device: %s", ", ".join(sorted(refused)))


@callback
def async_follow_device_list(hass: HomeAssistant, entry: EufyConfigEntry) -> None:
    """Keep the rows' addresses at the device list, for a loaded entry, until its unload.

    The library fetches the list hourly and reports only changes of devices and firmware,
    so its list is looked at on a timer; no look asks the cloud. A reported change reloads
    the entry before the timer runs, and the next client starts from the cached list: the
    unload looks once more.
    """
    eufy = entry.runtime_data.eufy

    @callback
    def _sync(_now: datetime | None = None) -> None:
        async_sync_mac_connections(hass, entry, eufy.listed_devices.values())

    _sync()
    entry.async_on_unload(_sync)
    entry.async_on_unload(
        async_track_time_interval(
            hass,
            _sync,
            timedelta(seconds=MAC_SYNC_INTERVAL_SECONDS),
            name=f"{DOMAIN} MAC addresses",
        )
    )
