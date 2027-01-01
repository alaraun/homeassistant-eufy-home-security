"""The config entry's diagnostics download: session health that identifies nobody.

Built only from the library's redacted views and figures (cache summary,
``as_redacted_dict()``, ``redact_serial``, ``SessionStats``, the account report); the
account store, the entry's data and its title (the e-mail) are never read. Storage
media serials and labels, format request ids, a ``LanPath`` other than its warnings and
the fixed station addresses (counted) are left out, and the payload goes through
``async_redact_data`` for device names.
The account report sends a few cloud requests on the held sessions, never a login.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, Final

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntryState

from eufy_home_security import (
    EufySecurityError,
    GuardMode,
    Station,
    StationState,
    StorageInfo,
    redact_serial,
)

from . import detections
from .const import CONF_STATION_HOSTS

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .runtime import EufyConfigEntry, EufyRuntimeData

TO_REDACT: Final = frozenset({"name"})
# What a storage record carries that identifies a disk or a request, never downloaded.
_STORAGE_OMITTED: Final = ("format_transaction",)
_MEDIUM_OMITTED: Final = ("serial", "label")


def _storage_figures(storage: StorageInfo | None) -> dict[str, Any] | None:
    """The storage record's figures, without the fields that identify a medium."""
    if storage is None:
        return None
    figures = dataclasses.asdict(storage)
    for key in _STORAGE_OMITTED:
        figures.pop(key, None)
    for part in ("disk", "external", "emmc"):
        medium = figures.get(part)
        if medium is not None:
            for key in _MEDIUM_OMITTED:
                medium.pop(key, None)
    return figures


def _option_figures(options: Mapping[str, Any]) -> dict[str, Any]:
    """The entry's options, the fixed station addresses as their count: each one pairs
    a serial with an address."""
    figures = dict(options)
    if CONF_STATION_HOSTS in figures:
        figures[CONF_STATION_HOSTS] = len(figures[CONF_STATION_HOSTS])
    return figures


def _device_labels(station: Station) -> dict[str, str]:
    """Each paired device's redacted label, numbered as :func:`_station_labels` numbers
    stations: two serials of one model can share a redacted label."""
    serials = [device.device_sn for device in station.devices if device.device_sn]
    return _station_labels(serials, ())


def _preset_figures(station: Station) -> dict[str, dict[str, Any] | None]:
    """Each pan/tilt camera's preset slots by its :func:`_device_labels` label: count and
    enabled indexes.

    None for a camera whose slots were never read (the station holds none, and
    nothing here reads them). Indexes and a count only: no zoom, no default flag.
    """
    labels = _device_labels(station)
    figures: dict[str, dict[str, Any] | None] = {}
    for device in station.devices:
        serial = device.device_sn
        if not serial or not detections.has_preset_entities(station, serial):
            continue
        slots = station.presets(serial)
        figures[labels[serial]] = (
            None
            if slots is None
            else {
                "count": len(slots),
                "enabled": sorted(slot.index for slot in slots if slot.enabled),
            }
        )
    return figures


def _live_figures(station: Station) -> dict[str, dict[str, str]]:
    """Each camera's ``Station.live_support`` by its :func:`_device_labels` label: the
    grade, and the library's source and note, which name a model, never a device."""
    labels = _device_labels(station)
    figures: dict[str, dict[str, str]] = {}
    for serial, kind in detections.paired_device_kinds(station).items():
        if not detections.has_detection_entities(kind):
            continue
        evidence = station.live_support(serial)
        figures[labels[serial]] = {
            "support": evidence.support.value,
            "source": evidence.source,
            "note": evidence.note,
        }
    return figures


def _view_figures(data: EufyRuntimeData, station: Station) -> dict[str, dict[str, Any]]:
    """Each camera's running or last live view by its :func:`_device_labels` label: the
    picture size and how often it changed, both None where the stream carries no size (a
    WebRTC live call). Nothing for a camera without a picture yet."""
    figures: dict[str, dict[str, Any]] = {}
    for serial, label in _device_labels(station).items():
        broadcast = data.streaming.broadcast(serial)
        if broadcast is None or broadcast.size is None:
            continue
        width, height = broadcast.size
        known = bool(width and height)
        figures[label] = {
            "running": broadcast.running,
            "size": f"{width}x{height}" if known else None,
            "size_changes": broadcast.resizes if known else None,
        }
    return figures


def _sync_figures(data: EufyRuntimeData, station: Station) -> dict[str, Any] | None:
    """The station's recording-sync counters, with each camera's recordings given up for
    the PIN-protected key by its :func:`_device_labels` label; None without a sync."""
    if data.recordings is None:
        return None
    figures = data.recordings.stats(station.serial)
    if figures is None:
        return None
    labels = _device_labels(station)
    figures["pin_protected_by_camera"] = {
        labels.get(serial) or redact_serial(serial): count
        for serial, count in data.recordings.pin_protected_counts(station.serial).items()
    }
    return figures


def _mode_key(mode: GuardMode | int) -> str | int:
    """A mode as diagnostics name it: the code's name, or the bare code GuardMode lacks."""
    return mode.name.lower() if isinstance(mode, GuardMode) else mode


def _delivery_figures(station: Station) -> dict[str, dict[str, Any]]:
    """Each paired device's ``Station.detection_delivery`` by its :func:`_device_labels`
    label: the grade, the mode in force, the device's action mask in it and the modes
    that send. The reason text is left out."""
    config = station.config
    labels = _device_labels(station)
    figures: dict[str, dict[str, Any]] = {}
    for device in station.devices:
        serial = device.device_sn
        if not serial:
            continue
        report = station.detection_delivery(serial, config=config)
        figures[labels[serial]] = {
            "delivery": report.delivery.value,
            "mode": None if report.mode is None else _mode_key(report.mode),
            "action": report.action,
            "sending_modes": [_mode_key(mode) for mode in report.sending_modes],
        }
    return figures


def _station_labels(cached: Iterable[str], served: Iterable[str]) -> dict[str, str]:
    """Each serial's label, numbered ``#2``, ``#3`` … where two would collide.

    ``redact_serial`` keeps only a serial's model prefix and last four characters, so
    two stations of one model can share a label. The cache summary numbers its own
    labels over the cache's serials, sorted. The cached serials are labelled first,
    in that order and by that loop, so each gets the very label it has under
    ``cache.stations``, whatever order this entry serves them in. A served serial
    the cache does not hold is labelled after them, with a label no cached serial
    has, so it can never be taken for one.
    """
    ordered = sorted(set(cached))
    ordered += sorted(set(served).difference(ordered))
    labels: dict[str, str] = {}
    taken: set[str] = set()
    for serial in ordered:
        label, n = redact_serial(serial), 1
        while label in taken:
            n += 1
            label = f"{redact_serial(serial)}#{n}"
        taken.add(label)
        labels[serial] = label
    return labels


async def _account_report(data: EufyRuntimeData) -> dict[str, Any]:
    """The library's account report, or the type of the error that stopped it.

    The library's message text is never copied here.
    """
    try:
        report = await data.eufy.async_account_report()
    except EufySecurityError as err:
        return {"error": type(err).__name__}
    return report.as_dict()


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: EufyConfigEntry
) -> dict[str, Any]:
    """The entry's download: the library's cache view and each served station's health.

    An entry that is not loaded has no client: its state, the translation key of its
    reason (never the text) and its options, with nothing sent and no store loaded.
    """
    del hass
    if entry.state is not ConfigEntryState.LOADED:
        return {
            "state": entry.state.value,
            "reason": entry.error_reason_translation_key,
            "options": _option_figures(entry.options),
        }
    data = entry.runtime_data
    eufy = data.eufy
    dedupe = eufy.deduplicator
    cache = await eufy.async_cache_summary()
    # Read with no await after the summary, so both label the same cached serials.
    labels = _station_labels(
        eufy.cache.station_serials(),
        (coordinator.station.serial for coordinator in data.coordinators.values()),
    )
    stations: dict[str, Any] = {}
    for coordinator in data.coordinators.values():
        station = coordinator.station
        state: StationState | None = coordinator.data
        stations[labels[station.serial]] = {
            "model": station.model.model if station.model is not None else None,
            "connected": station.connected,
            "last_error": (
                type(station.last_error).__name__ if station.last_error is not None else None
            ),
            "lan_path_warnings": [warning.value for warning in station.lan_path.warnings],
            # Whether the station pushes its cameras' detections over the LAN.
            "local_events": station.local_events.support.value,
            "standalone": station.is_standalone,
            "on_demand": station.connects_on_demand,
            "sub_devices": [device.as_redacted_dict() for device in station.sub_devices],
            # The paired list, preceded by a standalone station's own device view.
            "devices": [device.as_redacted_dict() for device in station.devices],
            "max_sessions": station.max_sessions,
            "session": dataclasses.asdict(station.stats()),
            # Top-level keys of the station's parameter dumps the library reads nowhere.
            "unread_dump_keys": sorted(station.session.unread_dump_keys),
            # Ids of the station settings read from the cloud's copy; values can be private.
            "cloud_param_ids": list(state.cloud_param_ids) if state is not None else None,
            "events_received_by_cipher": data.router.events_received_by_cipher(station.serial),
            "events_received_by_product_line": data.router.events_received_by_product_line(
                station.serial
            ),
            "storage": _storage_figures(station.storage),
            "presets": _preset_figures(station),
            # Whether each camera gets a live stream, and why.
            "live_support": _live_figures(station),
            # Each camera's last live view: a size change breaks an HEVC picture over HLS.
            "live_views": _view_figures(data, station),
            # Whether the mode in force lets each device's detections out.
            "detection_delivery": _delivery_figures(station),
            "recording_sync": _sync_figures(data, station),
        }
    # Asked after every station block, so the session figures above precede its requests.
    account_report = await _account_report(data)
    return async_redact_data(
        {
            "cache": cache,
            "stations": stations,
            "stations_served_elsewhere": [
                device.as_redacted_dict() for device in eufy.stations_served_elsewhere
            ],
            "skipped_devices": [dataclasses.asdict(device) for device in eufy.skipped_devices],
            # Each listed device no built station serves, with what serves it (an MQTT
            # lock: "mqtt"); it carries the device's name, redacted below.
            "unserved_devices": [device.as_redacted_dict() for device in eufy.unserved_devices],
            "models": [
                {**dataclasses.asdict(status), "newer_vendor_data": status.newer_vendor_data}
                for status in eufy.model_status()
            ],
            "push": {
                "running": eufy.push_running,
                # The type only: the library's message text is never copied here.
                "error": type(eufy.push_error).__name__ if eufy.push_error is not None else None,
            },
            "deduplicator": (
                None
                if dedupe is None
                else {
                    "dropped_duplicates": dedupe.dropped_duplicates,
                    "dropped_repeats": dedupe.dropped_repeats,
                }
            ),
            "station_recordings": (
                data.station_recordings.diagnostics()
                if data.station_recordings is not None
                else None
            ),
            "options": _option_figures(entry.options),
            "account_report": account_report,
        },
        TO_REDACT,
    )
