"""Which pushes an entity consumes, decided once for the router and the platforms.

Pure decisions over the library's own enums and state: ``SecurityEvent`` properties
(``detection``, ``message_type``, ``alarm_phase``, ``enriches``), the paired device
list and the library's serial-to-model lookup. Nothing here reads a payload key or
``raw``, and nothing here holds state.

The router asks :func:`device_event_consumed` whether an entity listens for an event,
and the platforms build their entities from the same :func:`paired_device_kinds` and
:func:`has_detection_entities` / :func:`has_motion_sensor_entities`. Because both sides
read one decision, the router never has to ask the dispatcher whether a listener
exists: an event that no entity consumes is known to be one, and goes to the fallback
bus event.

Station pushes (arming, alarm, alarm delay) are decided by
:func:`station_event_consumed` and travel on :func:`station_signal`, one per station.
The alarm's own state, the library's ``AlarmChanged``, travels on
:func:`alarm_signal`. A lock's state (``LockStateChanged``) travels on :func:`lock_signal`,
whether eufy lists it as online (``DeviceOnlineChanged``) on :func:`lock_online_signal`, its
broker connection (``MqttConnectionChanged``) on :func:`mqtt_connection_signal`, a garage
door's state (``GarageDoorChanged``) on :func:`garage_door_signal`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final

from homeassistant.components.alarm_control_panel.const import AlarmControlPanelState
from homeassistant.util import dt as dt_util
from homeassistant.util.signal_type import SignalType

from eufy_home_security import (
    AlarmChanged,
    AlarmDelayChanged,
    AlarmPhase,
    ArmingSource,
    CloudDevice,
    DetectedEventsCounted,
    DetectionType,
    DeviceAlarm,
    DeviceAlarmChanged,
    DeviceOnlineChanged,
    GarageDoorChanged,
    GuardMode,
    ImageSource,
    LockBatteryChanged,
    LockStateChanged,
    ManagedAlarmChanged,
    MotionActivity,
    MqttConnectionChanged,
    PtzAction,
    PushMessageType,
    RecordedEventsCounted,
    SecurityEvent,
    Station,
    StationFeature,
    UnsupportedError,
)
from eufy_home_security.devices import (
    Capability,
    DeviceKind,
    Support,
    model_for_serial,
    profile_for_serial,
)

from .const import (
    ATTR_PERSON_NAME,
    ATTR_TRIGGERED_AT,
    CONF_LENS_VIEWS,
    CRYING_DETECTED_KEY,
    DEFAULT_LENS_VIEWS,
    DOMAIN,
    MOTION_DETECTED_KEY,
    PERSON_DETECTED_KEY,
    PET_DETECTED_KEY,
    SOUND_DETECTED_KEY,
    VEHICLE_DETECTED_KEY,
    LensViewsMode,
)

# The device kinds that get detection entities. A doorbell is also a camera that
# detects, so it gets them too.
DETECTION_ENTITY_KINDS: Final[frozenset[DeviceKind]] = frozenset(
    {DeviceKind.CAMERA, DeviceKind.DOORBELL}
)

# The eufy app's product category under which every model gets a camera card and live
# view, whatever its kind (a video smart lock: kind LOCK).
CAMERA_CATEGORY: Final = "Camera"
MOTION_SENSOR_CATEGORY: Final = "MotionSensor"

# Each detection the event entity fires, and the event type it fires. The dog
# detections fire ``pet``, so no detection that lights the pet sensor falls to the
# fallback. A doorbell press is not a detection event; a sound and crying are one only
# on a camera with their sensor (:data:`SOUND_DETECTIONS`).
DETECTION_EVENT_TYPES: Final[Mapping[DetectionType, str]] = MappingProxyType(
    {
        DetectionType.MOTION: "motion",
        DetectionType.PERSON: "person",
        DetectionType.IDENTITY_PERSON: "identified_person",
        DetectionType.STRANGER_PERSON: "stranger",
        DetectionType.PET: "pet",
        DetectionType.DOG: "pet",
        DetectionType.DOG_LICK: "pet",
        DetectionType.DOG_POOP: "pet",
        DetectionType.VEHICLE: "vehicle",
    }
)

# Each detection binary sensor and the detections that turn it on. A person
# detection lights only the person sensor, never motion as well. The order is the
# order the sensors are added, and with it their entity ids.
DETECTION_CLASSES: Final[Mapping[str, frozenset[DetectionType]]] = MappingProxyType(
    {
        MOTION_DETECTED_KEY: frozenset({DetectionType.MOTION}),
        PERSON_DETECTED_KEY: frozenset(
            {
                DetectionType.PERSON,
                DetectionType.IDENTITY_PERSON,
                DetectionType.STRANGER_PERSON,
            }
        ),
        PET_DETECTED_KEY: frozenset(
            {
                DetectionType.PET,
                DetectionType.DOG,
                DetectionType.DOG_LICK,
                DetectionType.DOG_POOP,
            }
        ),
        VEHICLE_DETECTED_KEY: frozenset({DetectionType.VEHICLE}),
    }
)


@dataclass(frozen=True, slots=True)
class SoundDetection:
    """A sound sensor's detection, the model setting that declares it and its event type.

    ``setting`` is the eufy app's notification switch for that detection: a model whose
    data has it reports the detection (declared, eufy app).
    """

    detection: DetectionType
    setting: str
    event_type: str


# The sound sensors, built only for a camera whose model has the setting; their event
# types fire on that camera's detection event. In the order the sensors are added.
SOUND_DETECTIONS: Final[Mapping[str, SoundDetection]] = MappingProxyType(
    {
        SOUND_DETECTED_KEY: SoundDetection(
            DetectionType.SOUND, "notification_ai_sound_switch", "sound"
        ),
        CRYING_DETECTED_KEY: SoundDetection(
            DetectionType.CRYING, "notification_ai_crying_switch", "crying"
        ),
    }
)

# How specific each detection is: a later push of one occurrence that names a higher
# rank upgrades it (the library's order: motion < person, pet, vehicle, the dog kinds <
# stranger < identified person). A detection missing here is never an upgrade.
DETECTION_RANK: Final[Mapping[DetectionType, int]] = MappingProxyType(
    {
        DetectionType.MOTION: 0,
        DetectionType.PERSON: 1,
        DetectionType.PET: 1,
        DetectionType.DOG: 1,
        DetectionType.DOG_LICK: 1,
        DetectionType.DOG_POOP: 1,
        DetectionType.VEHICLE: 1,
        DetectionType.STRANGER_PERSON: 2,
        DetectionType.IDENTITY_PERSON: 3,
    }
)

# The detection event entity's declared event types, in a fixed order. Derived
# from the mapping, so a type it fires is always declared: ``_trigger_event`` raises
# on an undeclared one.
DETECTION_EVENT_TYPE_NAMES: Final[tuple[str, ...]] = tuple(
    dict.fromkeys(DETECTION_EVENT_TYPES.values())
)


# Each alarm phase the station alarm event fires, and its event type. Every phase is
# fired whatever the cipher; the event says whether its push was authenticated.
ALARM_EVENT_TYPES: Final[Mapping[AlarmPhase, str]] = MappingProxyType(
    {
        AlarmPhase.TRIGGERED: "alarm_triggered",
        AlarmPhase.STOPPED: "alarm_stopped",
        AlarmPhase.DELAY: "alarm_delay",
    }
)

# The alarm event entity's declared event types, derived as above.
ALARM_EVENT_TYPE_NAMES: Final[tuple[str, ...]] = tuple(dict.fromkeys(ALARM_EVENT_TYPES.values()))

# The arming event type of each panel state. The guard mode goes through
# ``ha_state``, shared with the panel, so the arming event and the panel can never
# disagree.
ARMING_EVENT_TYPES: Final[Mapping[AlarmControlPanelState, str]] = MappingProxyType(
    {
        AlarmControlPanelState.ARMED_AWAY: "armed_away",
        AlarmControlPanelState.ARMED_HOME: "armed_home",
        AlarmControlPanelState.DISARMED: "disarmed",
        AlarmControlPanelState.ARMED_CUSTOM_BYPASS: "armed_custom",
    }
)

# The arming event entity's declared event types, derived as above.
ARMING_EVENT_TYPE_NAMES: Final[tuple[str, ...]] = tuple(dict.fromkeys(ARMING_EVENT_TYPES.values()))

# Who changed the guard mode, as the arming event's ``changed_by``. A label for
# the library's source code, never the push's ``user_name``: any client on the LAN or
# account can send any name.
ARMING_SOURCE_LABELS: Final[Mapping[ArmingSource, str]] = MappingProxyType(
    {
        ArmingSource.KEYPAD: "Keypad",
        ArmingSource.KEY_FOB: "Key fob",
        ArmingSource.APP: "App",
    }
)


def ha_state(mode: GuardMode | int | None) -> AlarmControlPanelState | None:
    """Map a station guard mode to the panel state.

    Shared by the alarm panel and the arming event, and kept here so neither
    platform module imports the other.

    ``None`` (not read yet) and an unknown code (a plain ``int``) show as unknown,
    never as disarmed: "disarmed" is the one wrong answer that tells a user the
    house is unprotected when nobody knows. ``is_disarmed`` covers both DISARMED
    and OFF. Schedule, the custom modes and geofence have no native HA state and
    show as custom bypass.
    """
    if mode is None or not isinstance(mode, GuardMode):
        return None
    if mode.is_disarmed:
        return AlarmControlPanelState.DISARMED
    if mode is GuardMode.AWAY:
        return AlarmControlPanelState.ARMED_AWAY
    if mode is GuardMode.HOME:
        return AlarmControlPanelState.ARMED_HOME
    return AlarmControlPanelState.ARMED_CUSTOM_BYPASS


def device_kind(serial: str) -> DeviceKind | None:
    """What the library knows the device ``serial`` to be; None for an unknown model."""
    model = model_for_serial(serial)
    return model.kind if model is not None else None


def entity_kind(serial: str) -> DeviceKind | None:
    """The kind the platforms and the router treat the device ``serial`` as.

    The library's kind, except that a model the eufy app files under its cameras
    (``CAMERA_CATEGORY``) while its kind gets no detection entities (a video smart
    lock) counts as a camera. :func:`device_kind` stays the library's kind.
    """
    kind = device_kind(serial)
    if kind in DETECTION_ENTITY_KINDS:
        return kind
    model = model_for_serial(serial)
    if model is not None and CAMERA_CATEGORY in model.categories:
        return DeviceKind.CAMERA
    return kind


def paired_device_kinds(station: Station) -> dict[str, DeviceKind | None]:
    """Every device of ``station`` that has a serial, in ``Station.devices`` order, by
    :func:`entity_kind`.

    ``Station.devices`` is the paired list, preceded, for a standalone station (a
    battery camera without a HomeBase), by the station's own device view, whose
    serial is the station's. Such a station is its own camera, so it gets the
    camera, button and detection entities, and a push naming its own serial routes
    to them. A device with no serial has no identity, so no entity and no route.
    """
    return {device_sn: entity_kind(device_sn) for device_sn in paired_devices(station)}


def paired_devices(station: Station) -> dict[str, CloudDevice]:
    """Every device of ``station`` that has a serial, by serial, in ``Station.devices``
    order (see :func:`paired_device_kinds`)."""
    return {device.device_sn: device for device in station.devices if device.device_sn}


def has_detection_entities(kind: DeviceKind | None) -> bool:
    """Whether a device of ``kind`` gets detection entities."""
    return kind in DETECTION_ENTITY_KINDS


def has_motion_sensor_entities(serial: str) -> bool:
    """Whether device ``serial`` gets a motion binary sensor and motion-only Detection
    event. True for models the eufy app categorizes as motion sensors."""
    model = model_for_serial(serial)
    return (
        model is not None
        and model.kind is DeviceKind.SENSOR
        and MOTION_SENSOR_CATEGORY in model.categories
    )


def sound_detection_keys(station: Station, serial: str, kind: DeviceKind | None) -> tuple[str, ...]:
    """The sound sensor keys (:data:`SOUND_DETECTIONS`) of the device ``serial`` on
    ``station``: for a device with detection entities, each whose setting its model has
    (``Station.has_setting`` True). Its None (a model without settings data) builds none."""
    if not has_detection_entities(kind):
        return ()
    return tuple(
        key
        for key, sound in SOUND_DETECTIONS.items()
        if station.has_setting(sound.setting, serial) is True
    )


def sound_detections(keys: Iterable[str]) -> frozenset[DetectionType]:
    """The detections of the sound sensor ``keys`` (:data:`SOUND_DETECTIONS` keys)."""
    return frozenset(SOUND_DETECTIONS[key].detection for key in keys)


def detection_classes(key: str) -> frozenset[DetectionType]:
    """The detections that turn on the detection sensor ``key``."""
    sound = SOUND_DETECTIONS.get(key)
    return DETECTION_CLASSES[key] if sound is None else frozenset({sound.detection})


def has_preset_entities(station: Station, serial: str) -> bool:
    """Whether the camera ``serial`` on ``station`` gets the pan/tilt preset entities.

    ``Station.ptz_support`` grades ``Capability.PTZ_PRESETS`` other than ``UNKNOWN``:
    the library sends the preset actions to this model behind this station. A pure
    lookup, safe on the event loop. Never a serial prefix.
    """
    return _ptz_supported(station, serial, Capability.PTZ_PRESETS)


def has_preset_image(station: Station, serial: str) -> bool:
    """Whether the camera ``serial`` on ``station`` can take a preset's picture.

    ``Station.preset_image_support`` grades it other than ``UNKNOWN``: the camera has
    presets and a live stream the library opens behind this station.
    """
    return station.preset_image_support(serial).support is not Support.UNKNOWN


def has_pan_tilt_control(station: Station, serial: str) -> bool:
    """Whether the camera ``serial`` on ``station`` gets the pan/tilt step buttons.

    ``Station.ptz_support`` grades ``Capability.PTZ_CONTROL`` other than ``UNKNOWN``.
    """
    return _ptz_supported(station, serial, Capability.PTZ_CONTROL)


def has_zoom(station: Station, serial: str) -> bool:
    """Whether the camera ``serial`` on ``station`` gets the live-view zoom.

    ``Station.ptz_support`` grades ``Capability.PTZ_ZOOM`` other than ``UNKNOWN``.
    """
    return _ptz_supported(station, serial, Capability.PTZ_ZOOM)


def has_ptz_action(station: Station, serial: str, action: PtzAction) -> bool:
    """Whether the camera ``serial`` on ``station`` gets the control for a preset edit.

    ``Station.ptz_action_support`` grades ``action`` other than ``UNKNOWN``: the model
    declares it and the library sends it behind this station.
    """
    return station.ptz_action_support(serial, action).support is not Support.UNKNOWN


def _ptz_supported(station: Station, serial: str, capability: Capability) -> bool:
    return station.ptz_support(serial, capability).support is not Support.UNKNOWN


def zoom_signal(entry_id: str, device_sn: str) -> SignalType[()]:
    """The dispatcher signal telling a camera's zoom entity its live-view zoom changed, or a
    live view opened or closed (the library's zoom refusal may change).

    The name is never logged or stored.
    """
    return SignalType(f"{DOMAIN}_zoom_{entry_id}_{device_sn}")


def device_siren_alarms(station: Station) -> dict[str, tuple[DeviceAlarm, ...]]:
    """Each device of ``station`` that gets a device siren -> the alarms it offers.

    Every device ``Station.device_alarms`` offers at least one alarm, whatever its kind
    (``Station.device_alarm_test`` tells an accessory's alarm test from the rest). A
    station's own serial only when it is standalone: the library sends a HomeBase's own
    device alarm as its station siren, which is the HomeBase siren's.
    """
    offered: dict[str, tuple[DeviceAlarm, ...]] = {}
    for serial in paired_device_kinds(station):
        if serial == station.serial and not station.is_standalone:
            continue
        if alarms := station.device_alarms(serial):
            offered[serial] = alarms
    return offered


def has_station_siren(station: Station) -> bool:
    """Whether ``station`` gets the HomeBase siren: not standalone, and its model's
    ``StationFeature.SOUND_ALARM`` graded other than unknown."""
    if station.is_standalone:
        return False
    return station.config_support(StationFeature.SOUND_ALARM).support is not Support.UNKNOWN


def siren_serials(station: Station) -> frozenset[str]:
    """The serials of ``station`` (its own included) that get a siren entity."""
    serials = set(device_siren_alarms(station))
    if has_station_siren(station):
        serials.add(station.serial)
    return frozenset(serials)


def has_live_stream(station: Station, serial: str) -> bool:
    """Whether the camera ``serial`` on ``station`` gets a live video stream.

    ``Station.live_support`` grades it other than ``UNKNOWN`` (verified, or declared
    where the library sends the open the model's eufy-app handler sends under this
    station's kind). A pure lookup, safe on the event loop. Never a serial prefix.
    """
    return station.live_support(serial).support is not Support.UNKNOWN


def _live_grid_size(station: Station) -> int:
    """How many cameras one live grid of ``station`` shows (``Station.live_grid_cameras``);
    0 where it composes none, or with a library that has no grid."""
    size = getattr(station, "live_grid_cameras", 0)
    return size if isinstance(size, int) else 0


def grid_cameras(station: Station) -> tuple[str, ...]:
    """The cameras of the station's live grid, in ``Station.devices`` order; none where
    the station composes no grid, has a single camera with a live stream, or more of them
    than its grid holds: a picture named All cameras shows all of them."""
    serials = tuple(
        serial
        for serial, kind in paired_device_kinds(station).items()
        if has_detection_entities(kind) and has_live_stream(station, serial)
    )
    return serials if 1 < len(serials) <= _live_grid_size(station) else ()


def has_lens_views(station: Station, serial: str) -> bool:
    """Whether the camera ``serial`` gets a live view per lens beside its combined one: it
    lists a fixed and a moving lens, behind a station whose live views carry the layout
    (one with a live grid) and on which it has a live stream."""
    return (
        _live_grid_size(station) > 0
        and has_live_stream(station, serial)
        and len(station.lenses(serial)) > 1
    )


def lens_views_mode(options: Mapping[str, Any]) -> LensViewsMode:
    """The stored Two-lens cameras option; the default for an entry without it."""
    return LensViewsMode(options.get(CONF_LENS_VIEWS, DEFAULT_LENS_VIEWS))


def has_live_image(station: Station, serial: str) -> bool:
    """Whether the camera ``serial`` on ``station`` gets live keyframes (``Capture live
    image``, the still of a camera without one).

    It has a live stream (:func:`has_live_stream`) and ``Station.image_sources`` offers
    ``ImageSource.LIVE`` (a camera streamed over a WebRTC live call too, from that call).
    False for a device the station does not pair. A pure lookup, safe on the event loop.
    """
    if not has_live_stream(station, serial):
        return False
    try:
        return ImageSource.LIVE in station.image_sources(serial)
    except UnsupportedError:
        return False


def standalone_wake_allowed(station: Station, serial: str) -> bool:
    """Whether a detection may wake the device ``serial`` of the standalone ``station`` for images.

    A model of a camera kind (:data:`DETECTION_ENTITY_KINDS`) may. A model that gets the
    camera entities from its eufy-app category only (a video smart lock, see
    :func:`entity_kind`) may only when it has a live stream (:func:`has_live_stream`):
    without one the image requests could only wake it and fail. A pure lookup.
    """
    return device_kind(serial) in DETECTION_ENTITY_KINDS or has_live_stream(station, serial)


def has_lock(serial: str, product_code: str | None) -> bool:
    """Whether the device ``serial`` of product ``product_code`` gets a lock entity: the
    library grades its ``Capability.LOCK`` other than unknown.

    ``product_code`` is ``CloudDevice.product_code``, the code the library reads the
    device's data by; None grades the code the serial names. The same for every grade below.
    """
    return _graded(serial, product_code, Capability.LOCK)


def has_garage_doors(serial: str, product_code: str | None) -> bool:
    """Whether the device ``serial`` of product ``product_code`` can get garage door
    covers: the library grades its ``Capability.GARAGE_DOOR`` other than unknown. Which
    doors it has is ``Station.garage_doors``."""
    return _graded(serial, product_code, Capability.GARAGE_DOOR)


def _graded(serial: str, product_code: str | None, capability: Capability) -> bool:
    profile = profile_for_serial(serial, product_code)
    return profile is not None and profile.support(capability) is not Support.UNKNOWN


def has_doorbell_entity(serial: str, product_code: str | None) -> bool:
    """Whether the device ``serial`` of product ``product_code`` gets the doorbell ring
    event: the library grades its ``DOORBELL_RING`` (a doorbell, a video smart lock), never
    a serial-prefix list."""
    return _graded(serial, product_code, Capability.DOORBELL_RING)


def detection_event_type(event: SecurityEvent) -> str | None:
    """The detection event type ``event`` fires; None when it is not a detection event."""
    detection = event.detection
    if detection is None:
        return None
    return DETECTION_EVENT_TYPES.get(detection)


def device_event_type(event: SecurityEvent, sounds: frozenset[DetectionType]) -> str | None:
    """The event type a camera's detection event fires for ``event``: its detection event
    type, or the sound event type of one of the camera's sound detections ``sounds``
    (:func:`sound_detections`); None when it fires nothing."""
    if (event_type := detection_event_type(event)) is not None:
        return event_type
    for sound in SOUND_DETECTIONS.values():
        if event.detection is sound.detection and sound.detection in sounds:
            return sound.event_type
    return None


def detection_rank(event: SecurityEvent) -> int | None:
    """How specific ``event``'s detection is (:data:`DETECTION_RANK`); None outside it."""
    detection = event.detection
    return None if detection is None else DETECTION_RANK.get(detection)


def is_kind_upgrade(event: SecurityEvent, delivered_rank: int | None) -> bool:
    """Whether the enriching copy ``event`` names a more specific detection than the
    occurrence's copies delivered so far (``delivered_rank``; None: none delivered)."""
    rank = detection_rank(event)
    return (
        event.enriches and delivered_rank is not None and rank is not None and rank > delivered_rank
    )


def device_event_consumed(
    serial: str,
    product_code: str | None,
    kind: DeviceKind | None,
    event: SecurityEvent,
    sounds: frozenset[DetectionType] = frozenset(),
) -> bool:
    """Whether an entity of the paired device ``serial`` (of product ``product_code`` and
    entity kind ``kind``) consumes the device event ``event``.

    Consumed: a catalogued detection on a device with detection entities, one of the
    device's sound detections ``sounds`` (:func:`sound_detections`), a motion detection
    on a motion sensor, and a doorbell press on a device with the ring event
    (:func:`has_doorbell_entity`). A press from anything else goes to the fallback. An
    event without a detection (a baby-care or pet code the library reads otherwise) is
    never consumed. The caller has already checked that the device is paired to the
    station that delivered the event.
    """
    if event.detection is DetectionType.DOORBELL_PRESS and has_doorbell_entity(
        serial, product_code
    ):
        return True
    if event.detection is not None and event.detection in sounds:
        return True
    if (
        event.device_sn is not None
        and has_motion_sensor_entities(event.device_sn)
        and event.detection is DetectionType.MOTION
    ):
        return True
    return has_detection_entities(kind) and detection_event_type(event) is not None


def snapshot_wanted(kind: DeviceKind | None, event: SecurityEvent) -> bool:
    """Whether a device event asks for its camera's still.

    A catalogued detection of a device with detection entities (the camera entity is
    built for the same devices) that the library can find a still for: a ``record_id``
    alone lets the library find the thumbnail in the event's history row, and a bound
    thumbnail or recording (its trigger frame) names one directly. A push that names a
    picture of its own (``picture_sources``: a face crop, its ``pic_url``) counts too.
    A crop is not a thumbnail source. An enriching copy counts: it is the same
    detection with what an earlier copy lacked. This reads library attributes only, no
    payload keys.
    The caller has already checked that the device is paired to the station that
    delivered the event.
    """
    if not has_detection_entities(kind) or detection_event_type(event) is None:
        return False
    return (
        event.record_id is not None
        or event.thumb_path is not None
        or event.video_path is not None
        or bool(event.picture_sources)
    )


def standalone_image_wanted(
    station: Station, kind: DeviceKind | None, event: SecurityEvent
) -> bool:
    """Whether a device event asks a standalone camera for its detection images.

    A catalogued detection of a device with detection entities on a standalone station
    (a battery camera without a HomeBase) with no thumbnail to look up (no
    ``record_id``, no ``thumb_path``), from a device that may be woken for it
    (:func:`standalone_wake_allowed`). A recording path does not count: such a station
    lists no recordings, and the push pair's second copy, which names one, is the
    same detection. Its images wake the camera.
    """
    if not station.is_standalone or event.device_sn is None:
        return False
    if not has_detection_entities(kind) or detection_event_type(event) is None:
        return False
    if not standalone_wake_allowed(station, event.device_sn):
        return False
    return event.record_id is None and event.thumb_path is None


def known_guard_mode(event: SecurityEvent) -> GuardMode | None:
    """The guard mode ``event`` reports; None when it names none or a code eufy never defined."""
    if event.guard_mode is None:
        return None
    try:
        return GuardMode(event.guard_mode)
    except ValueError:
        return None


def effective_guard_mode(event: SecurityEvent) -> GuardMode | None:
    """The guard mode in force an arming push reports; None when it names no known mode.

    The push's ``guard_mode`` is the selected mode, ``SCHEDULE`` while a schedule
    drives the station, and its ``mode`` the slot's mode in force. The panel shows
    the mode in force, so the arming event names that one too and the two never
    disagree. A push under Schedule without a known ``mode`` names
    Schedule itself.
    """
    selected = known_guard_mode(event)
    if selected is not GuardMode.SCHEDULE or event.mode is None:
        return selected
    try:
        return GuardMode(event.mode)
    except ValueError:
        return selected


def mode_label(mode: GuardMode | int | None) -> str | None:
    """A guard mode as a state-attribute value (``schedule``); None for an unknown code."""
    return mode.name.lower() if isinstance(mode, GuardMode) else None


def station_event_consumed(event: SecurityEvent) -> bool:
    """Whether a station entity consumes the station push ``event``.

    Any alarm phase is consumed, whatever the cipher: an ECB trigger or delay
    fires the alarm event marked unauthenticated, and the panel ignores it on its own
    ``authenticated`` check. An unauthenticated stop never gets here: the
    library reads it as no phase, and :func:`dropped_without_trace` removed it.
    An arming push is consumed only when authenticated and naming a known guard mode:
    a forgeable or modeless one goes to the fallback bus event instead.
    """
    if event.alarm_phase is not None:
        return True
    return (
        event.authenticated
        and event.message_type is PushMessageType.ARMING
        and known_guard_mode(event) is not None
    )


def dropped_without_trace(event: SecurityEvent) -> bool:
    """Whether ``event`` fires nothing at all: no entity event and no fallback bus event.

    An enriching copy is an occurrence already delivered, arriving again with media
    paths, a picture or another kind; the router still delivers one that names a more
    specific kind (:func:`is_kind_upgrade`). An alarm push whose phase the library withholds is an
    unauthenticated stop, which a forged ECB frame could send.
    """
    if event.enriches:
        return True
    return event.message_type is PushMessageType.ALARM and event.alarm_phase is None


def hold_remaining_seconds(event_time_ms: int | None, hold_seconds: float, now_ms: float) -> float:
    """How much of a detection's hold is left at ``now_ms``; zero or less when it ran out.

    The hold runs from the detection's own time, not its arrival, so a
    detection delivered late is held for less, and one delivered after its hold is
    not held at all. A time the library rejected or never had (None) is held from
    arrival. A time ahead of the clock ages nothing, so it never extends the
    hold past ``hold_seconds``, whatever time a push claims.
    """
    if event_time_ms is None:
        return hold_seconds
    return hold_seconds - max(0.0, now_ms - event_time_ms) / 1000


def triggered_at(event: SecurityEvent) -> str | None:
    """When the device raised ``event``, as an ISO timestamp; never its arrival time."""
    if event.event_time_ms is None:
        return None
    return dt_util.utc_from_timestamp(event.event_time_ms / 1000).isoformat(timespec="milliseconds")


def detection_attributes(event: SecurityEvent) -> dict[str, str]:
    """The only attributes a detection event carries, built fresh from an allow-list.

    The detection's own time, and the recognised name of an identified person.
    Never a serial, a media path, the device name, ``user_name``, an account id or
    anything raw.
    """
    attributes: dict[str, str] = {}
    when = triggered_at(event)
    if when is not None:
        attributes[ATTR_TRIGGERED_AT] = when
    if event.detection is DetectionType.IDENTITY_PERSON and event.person_name:
        attributes[ATTR_PERSON_NAME] = event.person_name
    return attributes


def device_signal(entry_id: str, serial: str) -> SignalType[SecurityEvent]:
    """The dispatcher signal of one paired device's events in one entry.

    Keyed by serial, never by channel: a re-paired device keeps its serial and
    changes its channel. The name is never logged or stored.
    """
    return SignalType(f"{DOMAIN}_security_event_{entry_id}_{serial}")


def activity_signal(
    entry_id: str, device_sn: str
) -> SignalType[DetectedEventsCounted | RecordedEventsCounted | MotionActivity]:
    """Private per-device activity dispatcher signal."""
    return SignalType(f"{DOMAIN}_activity_{entry_id}_{device_sn}")


def station_signal(entry_id: str, station_sn: str) -> SignalType[SecurityEvent]:
    """The dispatcher signal of one station's own pushes (arming, alarm) in one entry.

    The name is never logged or stored.
    """
    return SignalType(f"{DOMAIN}_station_event_{entry_id}_{station_sn}")


def device_alarm_signal(entry_id: str, device_sn: str) -> SignalType[DeviceAlarmChanged]:
    """The dispatcher signal of one device's own alarm transitions in one entry.

    The name is never logged or stored.
    """
    return SignalType(f"{DOMAIN}_device_alarm_changed_{entry_id}_{device_sn}")


def managed_alarm_signal(entry_id: str, device_sn: str) -> SignalType[ManagedAlarmChanged]:
    """The dispatcher signal of one device's repeated alarm test (the library's managed
    alarm) turning on or off in one entry. The name is never logged or stored."""
    return SignalType(f"{DOMAIN}_managed_alarm_changed_{entry_id}_{device_sn}")


def alarm_signal(entry_id: str, station_sn: str) -> SignalType[AlarmChanged]:
    """The dispatcher signal of one station's alarm transitions in one entry.

    The name is never logged or stored.
    """
    return SignalType(f"{DOMAIN}_alarm_changed_{entry_id}_{station_sn}")


def alarm_delay_signal(entry_id: str, station_sn: str) -> SignalType[AlarmDelayChanged]:
    """The dispatcher signal of one station's alarm delay starts and ends in one entry.

    The name is never logged or stored.
    """
    return SignalType(f"{DOMAIN}_alarm_delay_changed_{entry_id}_{station_sn}")


def lock_signal(entry_id: str, device_sn: str) -> SignalType[LockStateChanged]:
    """The dispatcher signal of one lock's state changes in one entry.

    The name is never logged or stored.
    """
    return SignalType(f"{DOMAIN}_lock_state_changed_{entry_id}_{device_sn}")


def lock_battery_signal(entry_id: str, device_sn: str) -> SignalType[LockBatteryChanged]:
    """The dispatcher signal of one station-less lock's battery level changes in one entry.

    The name is never logged or stored.
    """
    return SignalType(f"{DOMAIN}_lock_battery_changed_{entry_id}_{device_sn}")


def lock_online_signal(entry_id: str, device_sn: str) -> SignalType[DeviceOnlineChanged]:
    """The dispatcher signal of one lock's online status changes in one entry.

    The name is never logged or stored.
    """
    return SignalType(f"{DOMAIN}_lock_online_changed_{entry_id}_{device_sn}")


def mqtt_connection_signal(entry_id: str, device_sn: str) -> SignalType[MqttConnectionChanged]:
    """The dispatcher signal of one device's broker connection changes in one entry.

    The name is never logged or stored.
    """
    return SignalType(f"{DOMAIN}_mqtt_connection_{entry_id}_{device_sn}")


def garage_door_signal(entry_id: str, device_sn: str, door: int) -> SignalType[GarageDoorChanged]:
    """The dispatcher signal of one garage door's state changes in one entry.

    The name is never logged or stored.
    """
    return SignalType(f"{DOMAIN}_garage_door_changed_{entry_id}_{device_sn}_{door}")
