"""A lock's settings as read-only diagnostics: auto-lock with its timer and schedule,
one-touch locking, wrong-try protection, scramble passcode, sound and notifications.

The values are the library's (``EufySecurity.lock_settings``), read from eufy's device list:
at each read of it, and at start from the saved list for a lock whose values that list
keeps. Nothing asks the lock. The same entities serve a lock of a built station, a lock that
is its own station and one no station of the entry serves (``mqtt_locks``).

An entity exists for a setting the list has named with a readable value, at setup or later
(:func:`async_add_lock_settings`). Once added it stays, and shows unknown when the value goes.

The values say when a door locks itself: never log them, and give no entity an attribute
with one. The signal carries none either, since Home Assistant logs a signal's arguments
when a listener fails.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import time
from typing import TYPE_CHECKING, Any, Final, override

from homeassistant.components.binary_sensor import BinarySensorEntityDescription
from homeassistant.components.sensor import SensorDeviceClass, SensorEntityDescription
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from eufy_home_security import LockVolume, UnsupportedError, entity_unique_id

from . import detections
from .const import DOMAIN
from .coordinator import StationCoordinator
from .entity import async_free_entities, device_available, listed_offline

if TYPE_CHECKING:
    from .runtime import EufyConfigEntry


def _switch(key: str, *, enabled: bool = False) -> BinarySensorEntityDescription:
    return BinarySensorEntityDescription(
        key=key,
        translation_key=key,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=enabled,
    )


def _value(key: str, *, enabled: bool = False) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key,
        translation_key=key,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=enabled,
    )


def _seconds(key: str, *, enabled: bool = False) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key,
        translation_key=key,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=enabled,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_display_precision=0,
    )


# Each key is the library's ``LockSettings`` field, the translation key and the key of the
# unique id. No lock model has a setting (``settings.setting_specs``) of one of these keys.
LOCK_SETTING_BINARY_SENSORS: Final = (
    _switch("auto_lock", enabled=True),
    _switch("auto_lock_schedule", enabled=True),
    _switch("one_touch_locking"),
    _switch("wrong_try_protection"),
    _switch("scramble_passcode"),
    _switch("notification_locked"),
    _switch("notification_unlocked"),
)
LOCK_SETTING_SENSORS: Final = (
    _seconds("auto_lock_seconds", enabled=True),
    _value("auto_lock_schedule_start", enabled=True),
    _value("auto_lock_schedule_end", enabled=True),
    _value("wrong_try_attempts"),
    _seconds("wrong_try_lockdown_seconds"),
    SensorEntityDescription(
        key="volume",
        translation_key="volume",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        device_class=SensorDeviceClass.ENUM,
        options=[volume.value for volume in LockVolume],
    ),
)


class EufyLockSettingEntity(Entity):
    """One setting of a lock, on the lock's own device; the platform's subclass shows
    ``setting_value``.

    Available as the lock's battery sensor: a lock of a built station with its block of the
    station's state (``coordinator``), any other while eufy does not list it as offline.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        entry: EufyConfigEntry,
        serial: str,
        coordinator: StationCoordinator | None,
        description: EntityDescription,
    ) -> None:
        self.entity_description = description
        self._entry = entry
        self._serial = serial
        self._coordinator = coordinator
        self._attr_unique_id = entity_unique_id(serial, description.key)
        # Identifiers only: setup writes the device row.
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})

    @property
    @override
    def available(self) -> bool:
        if self._coordinator is not None:
            return device_available(self._coordinator, self._serial)
        return not listed_offline(self._entry, self._serial)

    @property
    def setting_value(self) -> Any:
        """The library's value, a time of day as HH:MM; None shows as unknown."""
        value = _read(self._entry, self._serial, self.entity_description.key)
        return f"{value:%H:%M}" if isinstance(value, time) else value

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the settings and the availability until the entity is removed."""
        await super().async_added_to_hass()
        signals: list[Any] = [detections.lock_settings_signal(self._entry.entry_id, self._serial)]
        if self._coordinator is not None:
            self.async_on_remove(self._coordinator.async_add_listener(self._async_changed))
        else:
            signals.append(detections.lock_online_signal(self._entry.entry_id, self._serial))
        for signal in signals:
            self.async_on_remove(async_dispatcher_connect(self.hass, signal, self._async_changed))

    @callback
    def _async_changed(self, *_: object) -> None:
        self.async_write_ha_state()


def _read(entry: EufyConfigEntry, serial: str, key: str) -> Any:
    """The value of the lock's setting ``key``; None when the list names none, or no longer
    names the lock (the reload follows)."""
    try:
        return getattr(entry.runtime_data.eufy.lock_settings(serial), key, None)
    except UnsupportedError:
        return None


@callback
def async_add_lock_settings[D: EntityDescription](
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    domain: str,
    descriptions: Sequence[D],
    build: Callable[
        [EufyConfigEntry, str, StationCoordinator | None, D],
        EufyLockSettingEntity,
    ],
) -> None:
    """Add platform ``domain``'s entity of each setting of each lock the entry serves, now or
    with the first device list that names the setting; not while the entry unloads. One whose
    unique id another entry's entity still holds waits for it (``async_free_entities``)."""
    data = entry.runtime_data
    locks: dict[str, StationCoordinator | None] = {
        serial: coordinator
        for coordinator in data.coordinators.values()
        for serial, device in detections.paired_devices(coordinator.station).items()
        if detections.has_lock(serial, device.product_code)
    }
    locks.update(dict.fromkeys(data.mqtt_locks))

    def follow(serial: str, coordinator: StationCoordinator | None) -> None:
        pending = list(descriptions)

        @callback
        def _async_add_named() -> None:
            if entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS:
                return
            named = [d for d in pending if _read(entry, serial, d.key) is not None]
            if not named:
                return
            for description in named:
                pending.remove(description)
            entities = [(serial, build(entry, serial, coordinator, d)) for d in named]
            async_add_entities(
                async_free_entities(hass, entry, async_add_entities, domain, entities)
            )

        _async_add_named()
        entry.async_on_unload(
            async_dispatcher_connect(
                hass, detections.lock_settings_signal(entry.entry_id, serial), _async_add_named
            )
        )

    for serial, coordinator in locks.items():
        follow(serial, coordinator)
