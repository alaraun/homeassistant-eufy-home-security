"""Event entities: what a camera detected, fired as it happens.

One detection event per camera (and per doorbell, which is also a camera that
detects). It fires when the library delivers a motion, person, identified person,
stranger, pet or vehicle detection for that device, and a sound or crying on a camera
whose model declares them (``EventRouter.sound_detection_keys``, decided at setup),
carrying the detection's own time rather than the moment Home Assistant heard about it.

The router dispatches to the entity only what ``detections.device_event_consumed``
says it consumes, and the library has already de-duplicated every event across
reconnects and channels, so each occurrence fires once. Nothing here polls, and no
push reaches the coordinator.

**Why no device class.** ``EventDeviceClass.MOTION`` would name every one of these
entities "Motion", and a person or vehicle detection is not a motion event. The
translation key names it instead.

**What the attributes do not carry.** A push holds media paths, serials, the device
nickname and the raw record. None of those belongs in state the recorder keeps, so
the entity publishes the allow-list ``detections.detection_attributes`` builds.

**The station's own events.** Every station has an alarm event (triggered, stopped,
delay) and an arming event (the guard mode it changed to), fed on the station's
signal with what ``detections.station_event_consumed`` accepts. The alarm event fires
triggered and stopped from the library's ``AlarmChanged`` on the station's alarm
signal, once per transition and without the push opt-in; from a push it fires only
an entry delay, and a trigger that was not authenticated, marked so. The arming
event fires only from an authenticated push, naming the mode in force.

**The doorbell ring.** A device the library says rings (``Capability.DOORBELL_RING``:
a doorbell, a video smart lock) also gets a ring event, fired from its doorbell
press, beside its detection event. A camera's press goes to the fallback bus event.

**The lock operation.** Each lock gets a Lock operation event, fired locked or
unlocked from its lock or unlock push, carrying who operated it, the method when
the library names one, and whether the push was authenticated (``lock_ops.py``).
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, override

from homeassistant.components.event import (
    EventDeviceClass,
    EventEntity,
    EventEntityDescription,
)
from homeassistant.components.event.const import DoorbellEventType
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from eufy_home_security import (
    AlarmChanged,
    AlarmPhase,
    DetectedEventsCounted,
    DetectionType,
    DeviceOnlineChanged,
    MotionActivity,
    PushMessageType,
    RecordedEventsCounted,
    SecurityEvent,
    entity_unique_id,
)
from eufy_home_security.devices import Support

from . import detections, lock_ops
from .const import (
    ALARM_EVENT_KEY,
    ARMING_EVENT_KEY,
    ATTR_AUTHENTICATED,
    ATTR_CHANGED_BY,
    ATTR_LOCK_SOURCE,
    ATTR_PERSON_NAME,
    ATTR_STOP_SOURCE,
    ATTR_TRIGGERED_AT,
    DETECTED_EVENTS_COUNTED_EVENT_KEY,
    DETECTION_EVENT_KEY,
    DOMAIN,
    DOORBELL_EVENT_KEY,
    LOCK_OPERATION_EVENT_KEY,
    MOTION_ACTIVITY_EVENT_KEY,
    RECORDED_EVENTS_COUNTED_EVENT_KEY,
)
from .coordinator import StationCoordinator
from .entity import (
    EufyDeviceEntity,
    EufyPushAvailability,
    EufyStationEntity,
    async_add_when_reported,
    async_free_entities,
    device_field_reported,
    listed_offline,
)

if TYPE_CHECKING:
    from .runtime import EufyConfigEntry

# Events arrive through the dispatcher and nothing here polls, so HA need not
# serialise entity updates.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add each station's alarm and arming events, then its devices' detection, activity
    and ring events, each lock's operation event, and one for each lock no station
    serves."""
    entities: list[EventEntity] = []
    for coordinator in entry.runtime_data.coordinators.values():
        entities.append(EufyAlarmEvent(coordinator))
        entities.append(EufyArmingEvent(coordinator))
        for device_sn, device in detections.paired_devices(coordinator.station).items():
            kind = detections.entity_kind(device_sn)
            if detections.has_detection_entities(kind):
                entities.append(
                    EufyDetectionEvent(
                        coordinator,
                        device_sn,
                        detections.sound_detections(
                            entry.runtime_data.router.sound_detection_keys(
                                coordinator.station, device_sn, kind
                            )
                        ),
                    )
                )
            elif detections.has_motion_sensor_entities(device_sn):
                entities.append(EufyMotionSensorEvent(coordinator, device_sn))
            if (
                coordinator.station.motion_activity_support(device_sn).support
                is not Support.UNKNOWN
            ):
                entities.append(EufyMotionActivityEvent(coordinator, device_sn))
            if detections.has_doorbell_entity(device_sn, device.product_code):
                entities.append(EufyDoorbellEvent(coordinator, device_sn))
            if detections.has_lock(device_sn, device.product_code):
                entities.append(EufyLockOperationEvent(coordinator, device_sn))
    entities.extend(
        async_free_entities(
            hass,
            entry,
            async_add_entities,
            Platform.EVENT,
            [
                (serial, EufyStationLessLockOperationEvent(entry, serial))
                for serial in entry.runtime_data.mqtt_locks
            ],
        )
    )
    async_add_entities(entities)

    for coordinator in entry.runtime_data.coordinators.values():
        async_add_when_reported(
            entry,
            coordinator,
            (
                candidate
                for device_sn in detections.paired_device_kinds(coordinator.station)
                for candidate in (
                    (
                        device_field_reported(device_sn, lambda device: device.detected_events),
                        partial(EufyDetectedEventsCountedEvent, coordinator, device_sn),
                    ),
                    (
                        device_field_reported(device_sn, lambda device: device.recorded_events),
                        partial(EufyRecordedEventsCountedEvent, coordinator, device_sn),
                    ),
                )
            ),
            async_add_entities,
        )


class EufyDetectionEvent(EufyPushAvailability, EufyDeviceEntity, EventEntity):
    """What one camera detected, fired once per occurrence and again when a later push
    names a more specific kind of it. A camera with sound detections
    (:func:`detections.sound_detections`) also declares and fires their event types."""

    entity_description = EventEntityDescription(
        key=DETECTION_EVENT_KEY,
        translation_key=DETECTION_EVENT_KEY,
        event_types=list(detections.DETECTION_EVENT_TYPE_NAMES),
    )

    def __init__(
        self,
        coordinator: StationCoordinator,
        device_sn: str,
        sounds: frozenset[DetectionType] = frozenset(),
    ) -> None:
        super().__init__(coordinator, device_sn, DETECTION_EVENT_KEY)
        self._serial = device_sn
        self._sounds = sounds
        self._attr_event_types = [
            *(self.entity_description.event_types or ()),
            *(
                sound.event_type
                for sound in detections.SOUND_DETECTIONS.values()
                if sound.detection in sounds
            ),
        ]

    @override
    async def async_added_to_hass(self) -> None:
        """Listen on this device's signal until the entity is removed."""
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
        """Fire the detection ``event`` names, with its allow-listed attributes."""
        event_type = detections.device_event_type(event, self._sounds)
        if event_type is None:
            # Entities sharing a device signal ignore what they do not declare:
            # ``_trigger_event`` raises on an undeclared type.
            return
        self._trigger_event(event_type, detections.detection_attributes(event))
        self.async_write_ha_state()


class _EufyActivityEvent(EufyDeviceEntity, EventEntity):
    """Base for locally observed device activity events."""

    _activity_type: type[DetectedEventsCounted | RecordedEventsCounted | MotionActivity]

    def __init__(self, coordinator: StationCoordinator, device_sn: str) -> None:
        super().__init__(coordinator, device_sn, self.entity_description.key)
        self._serial = device_sn

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.activity_signal(self.coordinator.config_entry.entry_id, self._serial),
                self._on_activity,
            )
        )

    @callback
    def _on_activity(
        self, event: DetectedEventsCounted | RecordedEventsCounted | MotionActivity
    ) -> None:
        if not isinstance(event, self._activity_type):
            return
        if isinstance(event, MotionActivity):
            self._trigger_event(
                "motion",
                {
                    "event_time_ms": event.event_time_ms,
                    "observed_at": event.observed_at.isoformat(),
                },
            )
        else:
            self._trigger_event(
                "counted",
                {
                    "count": event.count,
                    "observed_at": event.observed_at.isoformat(),
                },
            )
        self.async_write_ha_state()


class EufyDetectedEventsCountedEvent(_EufyActivityEvent):
    """A detected-events counter increase, not a confirmed detection."""

    _activity_type = DetectedEventsCounted

    entity_description = EventEntityDescription(
        key=DETECTED_EVENTS_COUNTED_EVENT_KEY,
        translation_key=DETECTED_EVENTS_COUNTED_EVENT_KEY,
        event_types=["counted"],
    )


class EufyRecordedEventsCountedEvent(_EufyActivityEvent):
    """A rising recorded-events counter; not proof a clip is already finalised."""

    _activity_type = RecordedEventsCounted

    entity_description = EventEntityDescription(
        key=RECORDED_EVENTS_COUNTED_EVENT_KEY,
        translation_key=RECORDED_EVENTS_COUNTED_EVENT_KEY,
        event_types=["counted"],
    )


class EufyMotionActivityEvent(_EufyActivityEvent):
    """Observed PIR last-motion advances, distinct from a detection push."""

    _activity_type = MotionActivity

    entity_description = EventEntityDescription(
        key=MOTION_ACTIVITY_EVENT_KEY,
        translation_key=MOTION_ACTIVITY_EVENT_KEY,
        event_types=["motion"],
    )


class EufyMotionSensorEvent(EufyDetectionEvent):
    """Motion-only event entity for a dedicated PIR sensor."""

    entity_description = EventEntityDescription(
        key=DETECTION_EVENT_KEY,
        translation_key=DETECTION_EVENT_KEY,
        event_types=["motion"],
    )


class EufyDoorbellEvent(EufyPushAvailability, EufyDeviceEntity, EventEntity):
    """A doorbell's or video smart lock's ring, fired once per press."""

    entity_description = EventEntityDescription(
        key=DOORBELL_EVENT_KEY,
        translation_key=DOORBELL_EVENT_KEY,
        device_class=EventDeviceClass.DOORBELL,
        event_types=[DoorbellEventType.RING],
    )

    def __init__(self, coordinator: StationCoordinator, device_sn: str) -> None:
        super().__init__(coordinator, device_sn, DOORBELL_EVENT_KEY)
        self._serial = device_sn

    @override
    async def async_added_to_hass(self) -> None:
        """Listen on this device's signal until the entity is removed."""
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
        """Ring on a doorbell press; the device's detections are its other entities' job."""
        if event.detection is not DetectionType.DOORBELL_PRESS:
            return
        attributes: dict[str, str] = {}
        when = detections.triggered_at(event)
        if when is not None:
            attributes[ATTR_TRIGGERED_AT] = when
        self._trigger_event(DoorbellEventType.RING, attributes)
        self.async_write_ha_state()


class _EufyStationEvent(EufyPushAvailability, EufyStationEntity, EventEntity):
    """A station event entity, fed on its station's signal."""

    @override
    async def async_added_to_hass(self) -> None:
        """Listen on this station's signal until the entity is removed."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.station_signal(
                    self.coordinator.config_entry.entry_id, self.coordinator.station.serial
                ),
                self._async_on_station_event,
            )
        )

    @callback
    def _async_on_station_event(self, event: SecurityEvent) -> None:
        """Fire what ``event`` means to this entity, if anything."""
        raise NotImplementedError


class EufyAlarmEvent(_EufyStationEvent):
    """The station's alarm lifecycle: triggered, stopped, entry delay started."""

    entity_description = EventEntityDescription(
        key=ALARM_EVENT_KEY,
        translation_key=ALARM_EVENT_KEY,
        event_types=list(detections.ALARM_EVENT_TYPE_NAMES),
    )

    def __init__(self, coordinator: StationCoordinator) -> None:
        super().__init__(coordinator, ALARM_EVENT_KEY)

    @override
    async def async_added_to_hass(self) -> None:
        """Also listen on this station's alarm signal until the entity is removed."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.alarm_signal(
                    self.coordinator.config_entry.entry_id, self.coordinator.station.serial
                ),
                self._async_on_alarm_changed,
            )
        )

    @callback
    def _async_on_alarm_changed(self, event: AlarmChanged) -> None:
        """Fire triggered or stopped for one library alarm transition.

        ``AlarmChanged`` carries no event time, so the time is the host's, as the
        library stamps the P2P frame. ``authenticated`` is the event's own; a genuine
        alarm can read False (every alarm frame of an RSA session), so nothing is left
        out for it. ``stop_source`` is the library's stop code name (``app``), only
        when a stop named one.
        """
        attributes: dict[str, str | bool] = {
            ATTR_TRIGGERED_AT: dt_util.utcnow().isoformat(timespec="milliseconds"),
            ATTR_AUTHENTICATED: event.authenticated,
        }
        if event.alarming:
            event_type = detections.ALARM_EVENT_TYPES[AlarmPhase.TRIGGERED]
        else:
            event_type = detections.ALARM_EVENT_TYPES[AlarmPhase.STOPPED]
            if event.stop_source is not None:
                attributes[ATTR_STOP_SOURCE] = event.stop_source.name.lower()
        self._trigger_event(event_type, attributes)
        self.async_write_ha_state()

    @override
    @callback
    def _async_on_station_event(self, event: SecurityEvent) -> None:
        """Fire an entry delay, or an unauthenticated trigger, marked as such.

        A delay fires under any cipher, and so does a trigger that was not
        authenticated. An authenticated trigger and every stop fire from the
        ``AlarmChanged`` the library makes of them instead, so an alarm seen on both
        channels fires once; the library already withholds an unauthenticated stop.
        """
        phase = event.alarm_phase
        if phase is None or phase is AlarmPhase.STOPPED:
            return
        if phase is AlarmPhase.TRIGGERED and event.authenticated:
            return
        attributes: dict[str, str | bool] = {}
        when = detections.triggered_at(event)
        if when is not None:
            attributes[ATTR_TRIGGERED_AT] = when
        attributes[ATTR_AUTHENTICATED] = event.authenticated
        self._trigger_event(detections.ALARM_EVENT_TYPES[phase], attributes)
        self.async_write_ha_state()


class EufyArmingEvent(_EufyStationEvent):
    """The guard mode the station changed to, from an authenticated push only."""

    entity_description = EventEntityDescription(
        key=ARMING_EVENT_KEY,
        translation_key=ARMING_EVENT_KEY,
        event_types=list(detections.ARMING_EVENT_TYPE_NAMES),
    )

    def __init__(self, coordinator: StationCoordinator) -> None:
        super().__init__(coordinator, ARMING_EVENT_KEY)

    @override
    @callback
    def _async_on_station_event(self, event: SecurityEvent) -> None:
        """Fire the guard mode an authenticated arming push reports, and who changed it.

        An unauthenticated push is ignored; the router already sends it to the
        fallback bus event. ``changed_by`` is the source label, never the push's
        ``user_name``, which any client can set.
        """
        if event.message_type is not PushMessageType.ARMING or not event.authenticated:
            return
        mode = detections.effective_guard_mode(event)
        if mode is None:
            return
        state = detections.ha_state(mode)
        if state is None:  # a known GuardMode always maps; kept for the type checker
            return
        attributes: dict[str, str] = {}
        when = detections.triggered_at(event)
        if when is not None:
            attributes[ATTR_TRIGGERED_AT] = when
        source = event.arming_source
        if source is not None:
            attributes[ATTR_CHANGED_BY] = detections.ARMING_SOURCE_LABELS[source]
        self._trigger_event(detections.ARMING_EVENT_TYPES[state], attributes)
        self.async_write_ha_state()


def _lock_operation_attributes(event: SecurityEvent) -> dict[str, str | bool]:
    """The allow-listed attributes of one lock operation."""
    attributes: dict[str, str | bool] = {ATTR_AUTHENTICATED: event.authenticated}
    when = detections.triggered_at(event)
    if when is not None:
        attributes[ATTR_TRIGGERED_AT] = when
    source = lock_ops.lock_source(event)
    if source is not None:
        attributes[ATTR_LOCK_SOURCE] = source
    name = lock_ops.lock_user_name(event)
    if name is not None:
        attributes[ATTR_PERSON_NAME] = name
    return attributes


class EufyLockOperationEvent(EufyPushAvailability, EufyDeviceEntity, EventEntity):
    """A lock's lock or unlock, fired once per push, with who operated it.

    Unavailable with the lock while eufy lists a lock reached on demand as offline.
    """

    entity_description = EventEntityDescription(
        key=LOCK_OPERATION_EVENT_KEY,
        translation_key=LOCK_OPERATION_EVENT_KEY,
        event_types=[lock_ops.ACTION_LOCKED, lock_ops.ACTION_UNLOCKED],
    )

    def __init__(self, coordinator: StationCoordinator, device_sn: str) -> None:
        super().__init__(
            coordinator,
            None if device_sn == coordinator.station.serial else device_sn,
            LOCK_OPERATION_EVENT_KEY,
        )
        self._serial = device_sn

    @property
    @override
    def available(self) -> bool:
        return super().available and not listed_offline(self.coordinator.config_entry, self._serial)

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
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.lock_online_signal(self.coordinator.config_entry.entry_id, self._serial),
                self._async_on_online,
            )
        )

    @callback
    def _async_on_online(self, event: DeviceOnlineChanged) -> None:
        del event
        self.async_write_ha_state()

    @callback
    def _async_on_security_event(self, event: SecurityEvent) -> None:
        action = lock_ops.lock_action(event)
        if action is None:
            return
        self._trigger_event(action, _lock_operation_attributes(event))
        self.async_write_ha_state()


class EufyStationLessLockOperationEvent(EventEntity):
    """A lock or unlock of a lock no station of the entry serves."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    entity_description = EventEntityDescription(
        key=LOCK_OPERATION_EVENT_KEY,
        translation_key=LOCK_OPERATION_EVENT_KEY,
        event_types=[lock_ops.ACTION_LOCKED, lock_ops.ACTION_UNLOCKED],
    )

    def __init__(self, entry: EufyConfigEntry, serial: str) -> None:
        self._config_entry = entry
        self._serial = serial
        self._attr_unique_id = entity_unique_id(serial, LOCK_OPERATION_EVENT_KEY)
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})

    @property
    @override
    def available(self) -> bool:
        return not listed_offline(self._config_entry, self._serial)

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
        action = lock_ops.lock_action(event)
        if action is None:
            return
        self._trigger_event(action, _lock_operation_attributes(event))
        self.async_write_ha_state()
