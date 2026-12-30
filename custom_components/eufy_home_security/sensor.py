"""What a station and its devices report about themselves, as diagnostic sensors.

Every value comes from the typed state the eufy library builds from a parameter
dump, never from a parameter this integration read itself: the library owns what a
number means, and this module owns only which Home Assistant entity shows it.

A MiniBase Chime the library does not write (``chimes.py``) shows its ringtone (an enum
of the ``tone_<n>`` options) and its volume here. A lock no station of the entry serves
(``mqtt_locks``) shows its battery level from the library's client
(``EufySecurity.lock_battery``). Each lock also shows who last operated it
(``lock_ops.py``): the user name from the lock's push, or the source when the push
names no user.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any, Final, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    Platform,
    UnitOfElectricPotential,
    UnitOfInformation,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from eufy_home_security import (
    DetectionDelivery,
    DetectionDeliveryReport,
    DeviceOnlineChanged,
    LockBatteryChanged,
    MediumState,
    SecurityEvent,
    StationState,
    StorageMedium,
    SubDeviceState,
    UnsupportedError,
    entity_unique_id,
    guard_mode_label,
    redact_location,
)
from eufy_home_security.devices import SettingKind, Support

from . import chimes, detections, lock_ops
from .const import (
    ATTR_LOCK_ACTION,
    ATTR_LOCK_SOURCE,
    ATTR_PERSON_NAME,
    ATTR_TRIGGERED_AT,
    ATTR_VALUE,
    BATTERY_KEY,
    BATTERY_TEMPERATURE_KEY,
    BATTERY_VOLTAGE_KEY,
    CHIME_TONE_KEY,
    CHIME_VOLUME_KEY,
    DETECTED_EVENTS_KEY,
    DETECTION_DELIVERY_KEY,
    DISK_FREE_KEY,
    DISK_SIZE_KEY,
    DISK_TEMPERATURE_KEY,
    DISK_USED_KEY,
    DISK_USED_PERCENT_KEY,
    DOMAIN,
    EMMC_FREE_KEY,
    EMMC_SIZE_KEY,
    EMMC_STATE_KEY,
    EMMC_USED_KEY,
    EMMC_USED_SPACE_KEY,
    EMMC_WEAR_KEY,
    FIRMWARE_KEY,
    MODEL_KEY,
    PERSON_NAME_KEY,
    RECORDED_EVENTS_KEY,
    SIGNAL_STRENGTH_KEY,
    SOLAR_INTENSITY_KEY,
    WORKING_DAYS_KEY,
)
from .coordinator import StationCoordinator
from .entity import (
    EufyDeviceEntity,
    EufyPushAvailability,
    EufySettingEntity,
    async_add_when_reported,
    async_free_entities,
    device_field_reported,
    listed_offline,
)
from .settings import (
    SettingEntitySpec,
    capped_state,
    entity_typing,
    json_value,
    numeric_value,
    setting_specs,
    timestamp_value,
)
from .storage import (
    EufyStorageEntity,
    StorageCoordinator,
    StoragePart,
    async_add_part_entities,
    forget_unscheduled,
    reported_descriptions,
)

if TYPE_CHECKING:
    from .runtime import EufyConfigEntry

# Reads come from the coordinator, so HA need not serialise entity updates.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class EufyDiagnosticDescription(SensorEntityDescription):
    """One diagnostic reading, and how to take it from the entity that shows it."""

    value_fn: Callable[[EufyDeviceEntity], StateType]


def _firmware(entity: EufyDeviceEntity) -> StateType:
    """The running firmware (the library falls back to the cloud record)."""
    return entity.firmware_version


def _emmc_used(entity: EufyDeviceEntity) -> StateType:
    """The station's internal storage used, as a percentage."""
    data: StationState | None = entity.coordinator.data
    return None if data is None else data.emmc_used_percent


def _station_model(entity: EufyDeviceEntity) -> StateType:
    """The station's product name: its device's ``model`` (``CloudDevice.model_name``)."""
    return entity.coordinator.station.device.model_name


def _battery(entity: EufyDeviceEntity) -> StateType:
    """The paired device's battery percentage."""
    device = entity.device_state
    return None if device is None else device.battery


def _signal_strength(entity: EufyDeviceEntity) -> StateType:
    """The device's own radio: Wi-Fi where it reports one, else sub-1 GHz.

    The library chooses per device rather than per parameter, which is what makes
    one entity right for a Wi-Fi camera and for a sub-1 GHz sensor alike.
    """
    device = entity.device_state
    return None if device is None else device.rssi


def _device_model(entity: EufyDeviceEntity) -> StateType:
    """The paired device's product name, per unit: its cloud record's ``model_name`` (its
    device's ``model``). None while the record is gone from the station's list (the
    reload that removes the device is pending)."""
    device = entity.device_state
    if device is None or device.serial is None:
        return None
    for listed in entity.coordinator.station.devices:
        if listed.device_sn == device.serial:
            return listed.model_name
    return None


# Every description is DIAGNOSTIC: these are readings about the hardware, not
# controls. Each value function answers None before the first read, so an
# unknown value is shown as unknown and never as a default.
STATION_DIAGNOSTICS: Final = (
    EufyDiagnosticDescription(
        key=FIRMWARE_KEY,
        translation_key=FIRMWARE_KEY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_firmware,
    ),
    EufyDiagnosticDescription(
        key=EMMC_USED_KEY,
        translation_key=EMMC_USED_KEY,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_emmc_used,
    ),
    EufyDiagnosticDescription(
        key=MODEL_KEY,
        translation_key=MODEL_KEY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_station_model,
    ),
)

SUB_DEVICE_DIAGNOSTICS: Final = (
    # Battery and signal take their names from their device classes, so they read
    # as "Battery" and "Signal strength" without a translation of their own.
    EufyDiagnosticDescription(
        key=BATTERY_KEY,
        device_class=SensorDeviceClass.BATTERY,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_battery,
    ),
    EufyDiagnosticDescription(
        key=SIGNAL_STRENGTH_KEY,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        # Home Assistant's own practice for a signal reading: registered, and off
        # until someone asks for it.
        entity_registry_enabled_default=False,
        value_fn=_signal_strength,
    ),
    EufyDiagnosticDescription(
        key=FIRMWARE_KEY,
        translation_key=FIRMWARE_KEY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_firmware,
    ),
    EufyDiagnosticDescription(
        key=MODEL_KEY,
        translation_key=MODEL_KEY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_device_model,
    ),
)


# Where ``Station.battery_voltage_support`` is not UNKNOWN (the T8970 siren: a user's
# measurement, not confirmed by eufy). Beside Battery low, never a Battery (%) sensor.
BATTERY_VOLTAGE_SENSOR: Final = SensorEntityDescription(
    key=BATTERY_VOLTAGE_KEY,
    translation_key=BATTERY_VOLTAGE_KEY,
    device_class=SensorDeviceClass.VOLTAGE,
    entity_category=EntityCategory.DIAGNOSTIC,
    native_unit_of_measurement=UnitOfElectricPotential.VOLT,
    suggested_display_precision=2,
    state_class=SensorStateClass.MEASUREMENT,
)


@dataclass(frozen=True, kw_only=True)
class EufyDeviceFieldDescription(SensorEntityDescription):
    """One field of a paired device's state; the entity exists once a state reports it."""

    read: Callable[[SubDeviceState], StateType]
    # Only for a device whose model declares a battery (``Station.has_battery``).
    battery: bool = False


# Power-manager figures of a camera, all DIAGNOSTIC. The code meanings are declared
# by the library (vendor handlers), not compared with the app.
DEVICE_FIELD_SENSORS: Final = (
    EufyDeviceFieldDescription(
        key=SOLAR_INTENSITY_KEY,
        translation_key=SOLAR_INTENSITY_KEY,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Raw solar input; its scale is model specific, so no unit or device class.
        state_class=SensorStateClass.MEASUREMENT,
        read=lambda device: device.solar_intensity,
        battery=True,
    ),
    EufyDeviceFieldDescription(
        key=BATTERY_TEMPERATURE_KEY,
        translation_key=BATTERY_TEMPERATURE_KEY,
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        read=lambda device: device.battery_temperature,
        battery=True,
    ),
    EufyDeviceFieldDescription(
        key=WORKING_DAYS_KEY,
        translation_key=WORKING_DAYS_KEY,
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
        suggested_display_precision=0,
        state_class=SensorStateClass.MEASUREMENT,
        read=lambda device: device.working_days,
        battery=True,
    ),
    # Counted since the last USB charge, which resets them: TOTAL_INCREASING books a
    # drop as a new cycle in the statistics, not as a negative change.
    EufyDeviceFieldDescription(
        key=DETECTED_EVENTS_KEY,
        translation_key=DETECTED_EVENTS_KEY,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        read=lambda device: device.detected_events,
    ),
    EufyDeviceFieldDescription(
        key=RECORDED_EVENTS_KEY,
        translation_key=RECORDED_EVENTS_KEY,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        read=lambda device: device.recorded_events,
    ),
)


@dataclass(frozen=True, kw_only=True)
class EufyStorageDescription(SensorEntityDescription):
    """One figure of the storage record, and the part of the record it belongs to."""

    part: StoragePart
    value_fn: Callable[[StorageMedium], StateType]
    on_status_record: bool = False


type _MediumRead = Callable[[StorageMedium], StateType]


def _gib_sensor(
    part: StoragePart,
    key: str,
    read: _MediumRead,
    *,
    state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT,
    enabled: bool = True,
) -> EufyStorageDescription:
    """A size in GiB, the unit whose figures the eufy app shows (labelled "GB").

    An eMMC size is kept on a status record: it is None there while the device reports
    no size (no card, a total of 0), and the entity shows unknown meanwhile.
    """
    return EufyStorageDescription(
        key=key,
        translation_key=key,
        part=part,
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=2,
        state_class=state_class,
        entity_registry_enabled_default=enabled,
        value_fn=read,
        on_status_record=part is StoragePart.EMMC,
    )


# The local medium's state: the library's ``MediumState`` while usable or not normal,
# and ``not_usable`` for a normal status without a size (a total of 0).
MEDIUM_NOT_USABLE: Final = "not_usable"
EMMC_STATE_OPTIONS: Final = [*(state.value for state in MediumState), MEDIUM_NOT_USABLE]


def _medium_state(medium: StorageMedium) -> StateType:
    """``normal`` only while usable; None without a status (no entity)."""
    state = medium.state
    if state is None:
        return None
    if state is MediumState.NORMAL and not medium.usable:
        return MEDIUM_NOT_USABLE
    return state.value


def _used_percent_sensor(part: StoragePart, key: str) -> EufyStorageDescription:
    """The medium's use in percent, one decimal."""
    return EufyStorageDescription(
        key=key,
        translation_key=key,
        part=part,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda medium: medium.used_percent,
    )


def _temperature_sensor(part: StoragePart, key: str) -> EufyStorageDescription:
    """The medium's temperature in °C."""
    return EufyStorageDescription(
        key=key,
        translation_key=key,
        part=part,
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda medium: medium.temperature_c,
    )


def _wear_sensor(part: StoragePart, key: str) -> EufyStorageDescription:
    """The medium's life used, in percent (end of life at 100)."""
    return EufyStorageDescription(
        key=key,
        translation_key=key,
        part=part,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda medium: medium.wear_percent,
    )


# The storage record's figures, all DIAGNOSTIC, from the library's ``StorageMedium``.
# Each part gets only the figures its record carries (HomeBase 3):
# - Disk: used, free, used percentage and temperature on; total size off (it never
#   changes). No wear: ``hdd_info`` has no ``eol_percent``.
# - eMMC: used space, free and wear on, total size off. No used percentage: the
#   station's ``emmc_used`` dump sensor shows it, which is also why used space is
#   keyed ``emmc_used_space``. No temperature: ``emmc_info`` has no ``cur_temperate``.
# - Recordings used/capacity: no app screen shows them; diagnostics download only.
# - A device's status record (its local medium): used space, free and size, which show
#   unknown while the device reports no size, and the medium's state.
# A figure the part's first record does not carry gets no entity.
STORAGE_SENSORS: Final = (
    _gib_sensor(StoragePart.DISK, DISK_USED_KEY, lambda medium: medium.used_gib),
    _gib_sensor(StoragePart.DISK, DISK_FREE_KEY, lambda medium: medium.free_gib),
    _gib_sensor(
        StoragePart.DISK,
        DISK_SIZE_KEY,
        lambda medium: medium.size_gib,
        state_class=None,
        enabled=False,
    ),
    _used_percent_sensor(StoragePart.DISK, DISK_USED_PERCENT_KEY),
    _temperature_sensor(StoragePart.DISK, DISK_TEMPERATURE_KEY),
    _gib_sensor(StoragePart.EMMC, EMMC_USED_SPACE_KEY, lambda medium: medium.used_gib),
    _gib_sensor(StoragePart.EMMC, EMMC_FREE_KEY, lambda medium: medium.free_gib),
    _gib_sensor(
        StoragePart.EMMC,
        EMMC_SIZE_KEY,
        lambda medium: medium.size_gib,
        state_class=None,
        enabled=False,
    ),
    _wear_sensor(StoragePart.EMMC, EMMC_WEAR_KEY),
    EufyStorageDescription(
        key=EMMC_STATE_KEY,
        translation_key=EMMC_STATE_KEY,
        part=StoragePart.EMMC,
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.ENUM,
        options=EMMC_STATE_OPTIONS,
        value_fn=_medium_state,
    ),
)


@callback
def _async_add_storage_sensors(
    entry: EufyConfigEntry,
    coordinator: StorageCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a station's storage sensors part by part, as its records report each part."""

    @callback
    def _add_part(part: StoragePart) -> None:
        async_add_entities(
            EufyStorageSensor(coordinator, description)
            for description in reported_descriptions(
                coordinator, Platform.SENSOR, part, STORAGE_SENSORS
            )
        )

    async_add_part_entities(entry, coordinator, _add_part)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add each device's diagnostics, every readable setting it has no control for, the
    ringtone and volume of every chime the library does not write, and the battery level
    of each lock no station serves where the library gives it one."""
    eufy = entry.runtime_data.eufy
    # A lock can move here from another entry that still holds its battery's unique id.
    entities: list[SensorEntity] = list(
        async_free_entities(
            hass,
            entry,
            async_add_entities,
            Platform.SENSOR,
            [
                (serial, EufyStationLessLockBattery(entry, serial))
                for serial in entry.runtime_data.mqtt_locks
                if eufy.has_battery(serial) is not False
            ]
            + [
                (serial, EufyStationLessLockPersonName(entry, serial))
                for serial in entry.runtime_data.mqtt_locks
            ],
        )
    )
    for coordinator in entry.runtime_data.coordinators.values():
        entities.extend(
            EufyDiagnosticSensor(coordinator, None, description)
            for description in STATION_DIAGNOSTICS
        )
        for device in coordinator.station.devices:
            device_sn = device.device_sn
            if not device_sn:
                # No serial, no identity, so no device and no entities.
                continue
            # A standalone station's own device view (library guide): its firmware
            # and model already come from the station diagnostics above, under the
            # same unique ids, so only its battery and signal are added here.
            own = device_sn == coordinator.station.serial
            # No battery sensor for a model without a battery (the eufy app shows
            # none); a model without bundled settings keeps it.
            unpowered = coordinator.station.has_battery(device_sn) is False
            entities.extend(
                EufyDiagnosticSensor(coordinator, device_sn, description)
                for description in SUB_DEVICE_DIAGNOSTICS
                if not (own and description.key in (FIRMWARE_KEY, MODEL_KEY))
                if not (unpowered and description.key == BATTERY_KEY)
            )
            if (
                coordinator.station.battery_voltage_support(device_sn).support
                is not Support.UNKNOWN
            ):
                entities.append(EufyBatteryVoltageSensor(coordinator, device_sn))
            if detections.has_lock(device_sn, device.product_code):
                entities.append(EufyLockPersonNameSensor(coordinator, device_sn))
        entities.extend(
            EufyDetectionDeliverySensor(coordinator, serial)
            for serial, kind in detections.paired_device_kinds(coordinator.station).items()
            if detections.has_detection_entities(kind)
        )
        entities.extend(
            EufySettingSensor(coordinator, spec)
            for spec in setting_specs(coordinator.station)
            if spec.platform is Platform.SENSOR
        )
        for spec in chimes.chime_specs(coordinator.station):
            if not spec.writable:
                entities.append(EufyChimeToneSensor(coordinator, spec))
                entities.append(EufyChimeVolumeSensor(coordinator, spec))
    async_add_entities(entities)
    for coordinator in entry.runtime_data.coordinators.values():
        # A readable setting of the same key already owns that unique id.
        owned = {
            (spec.device_sn, spec.key)
            for spec in setting_specs(coordinator.station)
            if spec.platform is Platform.SENSOR
        }
        async_add_when_reported(
            entry,
            coordinator,
            (
                (
                    device_field_reported(device.device_sn, description.read),
                    partial(EufyDeviceFieldSensor, coordinator, device.device_sn, description),
                )
                for device in coordinator.station.devices
                if device.device_sn
                for description in DEVICE_FIELD_SENSORS
                if (device.device_sn, description.key) not in owned
                if not description.battery
                or coordinator.station.has_battery(device.device_sn) is not False
            ),
            async_add_entities,
        )
    for storage in entry.runtime_data.storage.values():
        _async_add_storage_sensors(entry, storage, async_add_entities)
    forget_unscheduled(hass, entry, Platform.SENSOR, (d.key for d in STORAGE_SENSORS))


class EufyStationLessLockBattery(SensorEntity):
    """The battery level of a lock no station of the entry serves, on the lock's own device:
    ``EufySecurity.lock_battery``, the newer of the device list's copy (the cached list's
    at start) and the lock's own report over eufy's MQTT broker, written on each
    ``LockBatteryChanged``; unknown while the lock has reported no level. The integration
    polls nothing for it (the library reads the device list at its start and hourly) and
    the lock is never woken for it. Unavailable while eufy lists the lock as offline
    (``EufySecurity.device_online``), not for a broker connection that is down. Added once
    another entry's entity of the same unique id is gone, as the lock entity is
    (``async_free_entities``)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, entry: EufyConfigEntry, serial: str) -> None:
        self._config_entry = entry
        self._serial = serial
        self._attr_unique_id = entity_unique_id(serial, BATTERY_KEY)
        # Identifiers only: setup writes the device row.
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})

    @property
    @override
    def available(self) -> bool:
        return not listed_offline(self._config_entry, self._serial)

    @property
    @override
    def native_value(self) -> int | None:
        """The level in %; None before a report, or for a device the latest device list no
        longer names (the reload follows)."""
        try:
            battery = self._config_entry.runtime_data.eufy.lock_battery(self._serial)
        except UnsupportedError:
            return None
        return None if battery is None else battery.level

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the lock's battery level and online status until the entity is removed."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.lock_online_signal(self._config_entry.entry_id, self._serial),
                self._async_on_online,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.lock_battery_signal(self._config_entry.entry_id, self._serial),
                self._async_on_battery,
            )
        )

    @callback
    def _async_on_online(self, event: DeviceOnlineChanged) -> None:
        """Show whether eufy lists the lock as online; ``listed_offline`` already reads it."""
        del event
        self.async_write_ha_state()

    @callback
    def _async_on_battery(self, event: LockBatteryChanged) -> None:
        """Show the level the library took; ``EufySecurity.lock_battery`` already holds it."""
        del event
        self.async_write_ha_state()


def _lock_operation_attributes(event: SecurityEvent) -> dict[str, str]:
    """The allow-listed attributes of one lock operation."""
    attributes: dict[str, str] = {}
    when = detections.triggered_at(event)
    if when is not None:
        attributes[ATTR_TRIGGERED_AT] = when
    action = lock_ops.lock_action(event)
    if action is not None:
        attributes[ATTR_LOCK_ACTION] = action
    source = lock_ops.lock_source(event)
    if source is not None:
        attributes[ATTR_LOCK_SOURCE] = source
    name = lock_ops.lock_user_name(event)
    if name is not None:
        attributes[ATTR_PERSON_NAME] = name
    return attributes


class EufyLockPersonNameSensor(EufyPushAvailability, EufyDeviceEntity, SensorEntity):
    """Who last operated a lock of a built station.

    The state is the user name from the lock's push, or the source label when the
    push names no user. Unknown until the first lock or unlock push. Attributes
    carry the action, the source and the push's own time.
    """

    _attr_translation_key = PERSON_NAME_KEY
    _attr_should_poll = False

    def __init__(self, coordinator: StationCoordinator, serial: str) -> None:
        super().__init__(
            coordinator,
            None if serial == coordinator.station.serial else serial,
            PERSON_NAME_KEY,
        )
        self._serial = serial
        self._attr_native_value: str | None = None
        self._operation_attributes: dict[str, str] = {}

    @property
    @override
    def native_value(self) -> str | None:
        return self._attr_native_value

    @property
    @override
    def extra_state_attributes(self) -> dict[str, str] | None:
        return self._operation_attributes or None

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.device_signal(self.coordinator.config_entry.entry_id, self._serial),
                self._async_on_security_event,
            )
        )

    @callback
    def _async_on_security_event(self, event: SecurityEvent) -> None:
        if not lock_ops.is_lock_operation(event):
            return
        self._attr_native_value = lock_ops.person_name_state(event)
        self._operation_attributes = _lock_operation_attributes(event)
        self.async_write_ha_state()


class EufyStationLessLockPersonName(SensorEntity):
    """Who last operated a lock no station of the entry serves."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = PERSON_NAME_KEY

    def __init__(self, entry: EufyConfigEntry, serial: str) -> None:
        self._config_entry = entry
        self._serial = serial
        self._attr_unique_id = entity_unique_id(serial, PERSON_NAME_KEY)
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})
        self._attr_native_value: str | None = None
        self._operation_attributes: dict[str, str] = {}

    @property
    @override
    def available(self) -> bool:
        return not listed_offline(self._config_entry, self._serial)

    @property
    @override
    def native_value(self) -> str | None:
        return self._attr_native_value

    @property
    @override
    def extra_state_attributes(self) -> dict[str, str] | None:
        return self._operation_attributes or None

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.lock_operation_signal(self._config_entry.entry_id, self._serial),
                self._async_on_security_event,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.lock_online_signal(self._config_entry.entry_id, self._serial),
                self._async_on_online,
            )
        )

    @callback
    def _async_on_online(self, event: DeviceOnlineChanged) -> None:
        del event
        self.async_write_ha_state()

    @callback
    def _async_on_security_event(self, event: SecurityEvent) -> None:
        if not lock_ops.is_lock_operation(event):
            return
        self._attr_native_value = lock_ops.person_name_state(event)
        self._operation_attributes = _lock_operation_attributes(event)
        self.async_write_ha_state()


class EufyDiagnosticSensor(EufyDeviceEntity, SensorEntity):
    """One reading a station or a paired device makes about itself."""

    entity_description: EufyDiagnosticDescription

    def __init__(
        self,
        coordinator: StationCoordinator,
        device_sn: str | None,
        description: EufyDiagnosticDescription,
    ) -> None:
        super().__init__(coordinator, device_sn, description.key)
        self.entity_description = description

    @property
    @override
    def native_value(self) -> StateType:
        """What the description reads off the latest state; None shows as unknown."""
        return self.entity_description.value_fn(self)


class EufyBatteryVoltageSensor(EufyDeviceEntity, SensorEntity):
    """A device's battery voltage (``SubDeviceState.battery_voltage``; None is unknown).

    Attribute ``battery_voltage_raw``: the raw value it is read from, also outside the
    library's window.
    """

    entity_description = BATTERY_VOLTAGE_SENSOR

    def __init__(self, coordinator: StationCoordinator, device_sn: str) -> None:
        super().__init__(coordinator, device_sn, BATTERY_VOLTAGE_KEY)

    @property
    @override
    def native_value(self) -> StateType:
        """The voltage off the device's latest block."""
        device = self.device_state
        return None if device is None else device.battery_voltage

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """``battery_voltage_raw``, None before a read or without a raw value."""
        device = self.device_state
        return {"battery_voltage_raw": None if device is None else device.battery_voltage_raw}


class EufyDeviceFieldSensor(EufyDeviceEntity, SensorEntity):
    """One field of a paired device's state."""

    entity_description: EufyDeviceFieldDescription

    def __init__(
        self,
        coordinator: StationCoordinator,
        device_sn: str,
        description: EufyDeviceFieldDescription,
    ) -> None:
        super().__init__(coordinator, device_sn, description.key)
        self.entity_description = description

    @property
    @override
    def native_value(self) -> StateType:
        """The field off the device's latest block; None shows as unknown."""
        device = self.device_state
        return None if device is None else self.entity_description.read(device)


class EufyDetectionDeliverySensor(EufyDeviceEntity, SensorEntity):
    """Whether the guard mode in force lets the device's detections out
    (``Station.detection_delivery``): ``sent``, ``not_sent_in_mode`` or ``unknown``.

    Attributes: ``mode``, the mode in force by the station's name, and
    ``sending_modes``, the armed modes whose table sends the device's detections (as
    the repair names them; Off and Disarmed are left out). Coordinator
    updates refresh it: a mode change and a configuration change both notify. Its
    availability is the station's, not the device's block: the answer is read from
    the station's mode tables, which also grade a device the dump leaves out.
    """

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = DETECTION_DELIVERY_KEY

    def __init__(self, coordinator: StationCoordinator, device_sn: str) -> None:
        super().__init__(coordinator, device_sn, DETECTION_DELIVERY_KEY)
        self._serial = device_sn
        self._attr_options = [delivery.value for delivery in DetectionDelivery]

    def _report(self) -> DetectionDeliveryReport:
        coordinator = self.coordinator
        return coordinator.station.detection_delivery(
            self._serial, config=coordinator.station_config
        )

    def _mode_name(self, mode: int) -> str:
        config = self.coordinator.station_config
        return config.mode_name(mode) if config is not None else guard_mode_label(mode)

    @property
    @override
    def available(self) -> bool:
        """Available once the station has produced state."""
        return self.coordinator.last_update_success and self.coordinator.data is not None

    @property
    @override
    def native_value(self) -> StateType:
        """The grade of the mode in force."""
        return self._report().delivery.value

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """``mode`` (None when unknown) and the armed ``sending_modes``, by the station's
        names."""
        report = self._report()
        return {
            "mode": None if report.mode is None else self._mode_name(report.mode),
            "sending_modes": [
                self._mode_name(mode) for mode in report.sending_modes if not mode.is_disarmed
            ],
        }


class EufySettingSensor(EufySettingEntity, SensorEntity):
    """A readable setting with no control: read-only, or a string or code value.

    A structured value (``Setting.structured``) is never the state: the state is unknown
    and the ``value`` attribute holds the decoded JSON, or the raw value when it does not
    parse, without the members that locate the house (the library's ``redact_location``).
    A JSON object or array text of another setting is treated the same. A longer text is
    cut to the state limit. Device class and unit come from the setting's meaning
    (``entity_typing``): a timestamp is a datetime, a value with a unit a number (unknown
    when it is not one). No state class: a setting keeps no long-term statistics.
    """

    # Raw device JSON can be large: kept out of the recorder.
    _unrecorded_attributes = EufySettingEntity._unrecorded_attributes | frozenset({ATTR_VALUE})

    def __init__(self, coordinator: StationCoordinator, spec: SettingEntitySpec) -> None:
        super().__init__(coordinator, spec)
        setting = spec.setting
        if setting.kind is SettingKind.ENUM:
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = [self.option_label(value) for value in setting.values]
        else:
            typing = entity_typing(setting)
            self._attr_device_class = typing.sensor
            self._attr_native_unit_of_measurement = typing.unit
            if typing.sensor is SensorDeviceClass.DURATION:
                self._attr_suggested_display_precision = 0

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """The decoded value; an enum by its label, None for a value outside its values.

        A timestamp is a datetime, a value with a unit a number; either is None when the
        value is not one.
        """
        value = self.setting_value
        setting = self._spec.setting
        if value is None or setting.structured:
            return None
        if setting.kind is SettingKind.ENUM:
            return self.option_label(value) if value in setting.values else None
        if self.device_class is SensorDeviceClass.TIMESTAMP:
            return timestamp_value(value)
        if self.native_unit_of_measurement is not None:
            return numeric_value(value)
        if isinstance(value, bool):
            return str(value).lower()
        if json_value(value) is not None:
            return None
        if isinstance(value, str):
            return capped_state(value)
        return value if isinstance(value, int | float) else None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The base attributes, plus ``value`` holding a structured or JSON value, its
        location members left out."""
        attributes = super().extra_state_attributes
        value = self.setting_value
        decoded: object = json_value(value)
        if decoded is None and self._spec.setting.structured:
            decoded = value
        if decoded is not None:
            attributes = {**(attributes or {}), ATTR_VALUE: redact_location(decoded)}
        return attributes


class EufyChimeToneSensor(chimes.EufyChimeEntity, SensorEntity):
    """The ringtone of a doorbell's chime the library does not write."""

    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(self, coordinator: StationCoordinator, spec: chimes.ChimeSpec) -> None:
        super().__init__(coordinator, spec, CHIME_TONE_KEY)
        self._attr_options = list(chimes.TONE_OPTIONS)

    @property
    @override
    def native_value(self) -> str | None:
        """The stored ringtone; None before the doorbell reports its list."""
        chime = self.shown
        return None if chime is None or chime.tone is None else chimes.tone_option(chime.tone)


class EufyChimeVolumeSensor(chimes.EufyChimeEntity, SensorEntity):
    """The volume of a doorbell's chime the library does not write."""

    def __init__(self, coordinator: StationCoordinator, spec: chimes.ChimeSpec) -> None:
        super().__init__(coordinator, spec, CHIME_VOLUME_KEY)

    @property
    @override
    def native_value(self) -> int | None:
        """The stored volume; None before the doorbell reports its list."""
        chime = self.shown
        return None if chime is None else chime.volume


class EufyStorageSensor(EufyStorageEntity, SensorEntity):
    """One figure of a station's storage record."""

    entity_description: EufyStorageDescription

    def __init__(
        self, coordinator: StorageCoordinator, description: EufyStorageDescription
    ) -> None:
        super().__init__(coordinator, description.part, description.key)
        self.entity_description = description

    @property
    @override
    def native_value(self) -> StateType:
        """The figure off the latest record; None shows as unknown."""
        medium = self.entity_description.part.medium(self.storage)
        return None if medium is None else self.entity_description.value_fn(medium)
