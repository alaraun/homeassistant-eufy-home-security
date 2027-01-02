"""The base entities: everything that belongs to a station, a device, or a setting."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, override

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_RESTORED
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from eufy_home_security import (
    CommandError,
    DeviceChannelError,
    DeviceTimeoutError,
    EufySecurityError,
    StationState,
    SubDeviceState,
    UnsupportedConnInitError,
    UnsupportedError,
    entity_unique_id,
    redact_serial,
)
from eufy_home_security.devices.model_settings import Value

from . import errors, runtime
from .const import (
    ATTR_APPLIES_WHEN,
    ATTR_APPLIES_WHEN_LABEL,
    ATTR_CONTROLS,
    ATTR_IN_USE,
    ATTR_SECTION,
    ATTR_VALUE_SOURCE,
    DOMAIN,
    LOCK_HELD_WARNING_SECONDS,
    PICTURE_CHANGING_SETTINGS,
)
from .coordinator import StationCoordinator
from .settings import SettingEntitySpec, member_in_use, setting_platform

if TYPE_CHECKING:
    from .runtime import EufyConfigEntry

_LOGGER = logging.getLogger(__name__)

type SettingValue = Value
"""A setting's public value (``Setting.validate``): a bool, a number, text or a JSON object."""


def device_block(data: StationState | None, device_sn: str) -> SubDeviceState | None:
    """The block of the paired device ``device_sn`` in ``data``, looked up by serial."""
    if data is None:
        return None
    return next((device for device in data.devices.values() if device.serial == device_sn), None)


type ReportedCheck = Callable[[StationState], bool]
"""Whether a state reports the field an entity shows."""


def device_field_reported(
    device_sn: str, read: Callable[[SubDeviceState], object]
) -> Callable[[StationState], bool]:
    """Whether a state's block for ``device_sn`` carries the requested field."""

    def reported(data: StationState) -> bool:
        device = device_block(data, device_sn)
        return device is not None and read(device) is not None

    return reported


@callback
def async_add_when_reported(
    entry: EufyConfigEntry,
    coordinator: StationCoordinator,
    candidates: Iterable[tuple[ReportedCheck, Callable[[], Entity]]],
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add each candidate entity once a state of ``coordinator`` reports its field.

    Checked now and on every state after, so a station or device that was down at
    setup gains its entities with its first report. An entity once added stays; a
    field that stops being reported shows as unknown.
    """
    pending = list(candidates)

    @callback
    def _check() -> None:
        data: StationState | None = coordinator.data
        if data is None or not pending:
            return
        ready = [candidate for candidate in pending if candidate[0](data)]
        if not ready:
            return
        for candidate in ready:
            pending.remove(candidate)
        async_add_entities(build() for _, build in ready)

    _check()
    if pending:
        entry.async_on_unload(coordinator.async_add_listener(_check))


def device_available(coordinator: StationCoordinator, device_sn: str) -> bool:
    """Whether the paired device ``device_sn`` is available: the coordinator's success, the
    device's block in the dump (a full read drops a device that did not answer), then
    ``SubDeviceState.online``: False is unavailable, None (not reported) is not offline."""
    device = device_block(coordinator.data, device_sn)
    return coordinator.last_update_success and device is not None and device.online is not False


@callback
def async_free_entities[E: Entity](
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    domain: str,
    entities: Sequence[tuple[str, E]],
) -> list[E]:
    """The ``entities`` (each with its device's serial) of platform ``domain`` no live
    entity of another entry holds the unique id of. Each other one is added once that
    entity is removed or left unavailable by its entry's unload, unless this entry is
    unloading then; one still waiting after ``LOCK_HELD_WARNING_SECONDS`` is logged as a
    WARNING.

    A lock moves between entries by the library's claims, and the entry that gains it can
    set up before the entry that lost it removes its entities; Home Assistant ignores an
    entity whose unique id a live one holds.
    """
    registry = er.async_get(hass)
    free: list[E] = []
    held: dict[str, tuple[str, E]] = {}
    for serial, entity in entities:
        entity_id = registry.async_get_entity_id(domain, DOMAIN, str(entity.unique_id))
        if entity_id is not None and _is_live(hass, entity_id):
            _LOGGER.debug("Entity added once %s of another entry goes", entity_id)
            held[entity_id] = (serial, entity)
        else:
            free.append(entity)
    if held:

        @callback
        def _async_changed(event: Event[EventStateChangedData]) -> None:
            entity_id = event.data["entity_id"]
            if (
                entity_id in held
                and not _is_live(hass, entity_id)
                and entry.state is not ConfigEntryState.UNLOAD_IN_PROGRESS
            ):
                async_add_entities([held.pop(entity_id)[1]])

        @callback
        def _async_still_held(_now: datetime) -> None:
            for entity_id, (serial, _) in held.items():
                _LOGGER.warning(
                    "The %s entity of %s is not added: %s of another entry still holds its "
                    "unique ID after %s s; it is added once that entity is removed",
                    domain,
                    redact_serial(serial),
                    entity_id,
                    LOCK_HELD_WARNING_SECONDS,
                )

        entry.async_on_unload(async_track_state_change_event(hass, list(held), _async_changed))
        entry.async_on_unload(async_call_later(hass, LOCK_HELD_WARNING_SECONDS, _async_still_held))
    return free


def _is_live(hass: HomeAssistant, entity_id: str) -> bool:
    """Whether ``entity_id`` has a state an entity writes (not the unavailable state an
    unloaded entry leaves, marked restored)."""
    state = hass.states.get(entity_id)
    return state is not None and not state.attributes.get(ATTR_RESTORED)


def listed_offline(entry: EufyConfigEntry, device_sn: str) -> bool:
    """Whether the library reads the lock ``device_sn`` as offline from eufy's device list
    (``EufySecurity.device_online``). False when nothing tells, and for a lock of a station
    that keeps a session."""
    reading = entry.runtime_data.eufy.device_online(device_sn)
    return reading is not None and not reading.online


class EufyStationEntity(CoordinatorEntity[StationCoordinator]):
    """An entity of the station itself, identified by the station's own serial."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: StationCoordinator, key: str) -> None:
        super().__init__(coordinator)
        serial = coordinator.station.serial
        self._attr_unique_id = entity_unique_id(serial, key)
        # Identifiers only. The station's device row is written by `async_setup_entry`
        # before the platforms are forwarded, its firmware kept current there too;
        # repeating fields here would make two writers for one row.
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})

    @property
    @override
    def available(self) -> bool:
        """Available only once a poll has produced state.

        ``last_update_success`` starts True, so a station whose first connection
        failed, and was therefore never refreshed, would otherwise look available
        with no data behind it.
        """
        return super().available and self.coordinator.data is not None


class EufyDeviceEntity(CoordinatorEntity[StationCoordinator]):
    """An entity of the station or of one paired device, keyed by that device's serial."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: StationCoordinator, device_sn: str | None, key: str) -> None:
        super().__init__(coordinator)
        # ``None`` is the station itself; anything else is one of its paired devices.
        self._device_sn = device_sn
        serial = device_sn if device_sn is not None else coordinator.station.serial
        self._attr_unique_id = entity_unique_id(serial, key)
        # Identifiers only, as ``EufyStationEntity``.
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})

    @property
    def device_state(self) -> SubDeviceState | None:
        """The paired device's latest block; None for the station or before a read.

        Looked up by serial on every read and never cached by channel: a device
        moved to another slot keeps its serial and changes its channel.
        """
        device_sn = self._device_sn
        if device_sn is None:
            return None
        return device_block(self.coordinator.data, device_sn)

    @property
    def firmware_version(self) -> str | None:
        """The firmware this device runs, as the library reports it.

        The library falls back to the cloud record for the station and for a paired
        device whose block names no version (the T8910 motion sensor).
        """
        data: StationState | None = self.coordinator.data
        if data is None:
            return None
        device_sn = self._device_sn
        if device_sn is None:
            return data.firmware
        device = self.device_state
        return device.firmware if device is not None else None

    @property
    @override
    def available(self) -> bool:
        """Available once a poll produced state, and while the device is still reporting
        (:func:`device_available`). The station's own entities only wait for state; its
        reachability is the session's (``ConnectionChanged``)."""
        if self._device_sn is not None:
            return device_available(self.coordinator, self._device_sn)
        return super().available and self.coordinator.data is not None


class EufyPushAvailability(CoordinatorEntity[StationCoordinator]):
    """Availability for an entity fed by pushes: the station's session, not the poll.

    Listed before the entity base, so this ``available`` wins. A poll timeout or a
    dump that leaves out a camera must not write a real detection as ``unavailable``;
    with the session down no push can arrive, so the entity is unavailable once the
    router's loss grace has passed (``EventRouter.loss_pending``).

    A station that connects on demand holds no session between commands, so for it
    this defers to the next class in the MRO (``EufyDeviceEntity`` or
    ``EufyStationEntity``).
    """

    @property
    @override
    def available(self) -> bool:
        """Available while the station's P2P session is up; on demand, by its state."""
        station = self.coordinator.station
        if station.connects_on_demand:
            return super().available
        if station.connected:
            return True
        router = getattr(self.coordinator.config_entry.runtime_data, "router", None)
        return router is not None and router.loss_pending(station.serial)


class EufySettingEntity(EufyDeviceEntity):
    """One setting of a device: read from the station's state, written through the library.

    The library decides which settings a device has (``Station.settings_for``), how a
    value decodes and whether it is writable.
    """

    # Constant for the entity's life, provenance or derived metadata: kept out of the recorder.
    _unrecorded_attributes = frozenset(
        {
            ATTR_APPLIES_WHEN,
            ATTR_APPLIES_WHEN_LABEL,
            ATTR_CONTROLS,
            ATTR_IN_USE,
            ATTR_SECTION,
            ATTR_VALUE_SOURCE,
        }
    )

    def __init__(self, coordinator: StationCoordinator, spec: SettingEntitySpec) -> None:
        super().__init__(coordinator, spec.device_sn, spec.key)
        self._spec = spec
        if spec.meaning is None:
            # Vendor identifiers carry no translation of ours; the library names them.
            self._attr_name = spec.setting.name
        else:
            # A flags status's binary sensor is named by its meaning.
            self._attr_translation_key = f"meaning_{spec.meaning.value}"
        self._attr_assumed_state = not spec.setting.readable
        self._attr_entity_category = spec.entity_category
        self._attr_entity_registry_enabled_default = spec.enabled_by_default
        # The last value written by setting key, shown for a setting the dump never
        # reports; dropped by a write of that key that timed out.
        self._written: dict[str, SettingValue] = {}
        # Set by a write that timed out: unknown until the next state arrives.
        self._unsettled = False
        # The same device's settings that apply only at one of this setting's values.
        self._dependents: tuple[tuple[str, SettingValue], ...] = tuple(
            (s.key, s.applies_when[1])
            for s in coordinator.station.settings_for(spec.device_sn)
            if s.applies_when is not None
            and s.applies_when[0] == spec.setting.key
            and setting_platform(s) is not None
        )

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """``section`` and ``value_source``; ``applies_when`` with its label on a dependent;
        ``controls`` on the setting it depends on; ``in_use`` on a variant-group member,
        asked of the library at every state write."""
        attributes: dict[str, Any] = {ATTR_SECTION: self._spec.setting.section}
        if (source := self._value_source()) is not None:
            attributes[ATTR_VALUE_SOURCE] = source
        if (in_use := self._in_use()) is not None:
            attributes[ATTR_IN_USE] = in_use
        if (condition := self._spec.setting.applies_when) is not None:
            key, wanted = condition
            attributes[ATTR_APPLIES_WHEN] = f"{key}={wanted}"
            station = self.coordinator.station
            gate = next(
                (s for s in station.settings_for(self._spec.device_sn) if s.key == key), None
            )
            if gate is not None and (label := gate.label(wanted)) is not None:
                attributes[ATTR_APPLIES_WHEN_LABEL] = label
        if controls := self._controls():
            attributes[ATTR_CONTROLS] = controls
        return attributes

    def _in_use(self) -> bool | None:
        """Whether the app uses this variant-group member for the device; None outside a
        group or when the library cannot tell."""
        if not self._spec.grouped:
            return None
        return member_in_use(self.coordinator.station, self._spec.setting.key, self._spec.device_sn)

    def _value_source(self) -> str | None:
        """The library's source of the shown value, else None.

        ``p2p``, ``notify``, ``cloud`` or ``app_default``, as the library names it.

        None while the value is unknown, and for a value shown from a write of a setting the
        dump never reports (``_written``).
        """
        data: StationState | None = self.coordinator.data
        if data is None or self._unsettled or not self._spec.setting.readable:
            return None
        try:
            source = data.setting_source(self._spec.setting.key, device_sn=self._spec.device_sn)
        except UnsupportedError:
            return None
        return None if source is None else str(source)

    def _controls(self) -> dict[str, str]:
        """Dependent setting key -> the option label it applies at.

        Published on the controlling entity, which stays available while its dependents
        do not (HA drops an unavailable entity's attributes). Keys, not entity ids: a
        dependent's unique id is ``<serial>_<key>``.
        """
        return {key: self.option_label(wanted) for key, wanted in self._dependents}

    @property
    @override
    def available(self) -> bool:
        """Unavailable, besides the device's own reasons, while the setting does not apply."""
        return super().available and self.setting_applies

    @property
    def setting_applies(self) -> bool:
        """False only while the setting's ``applies_when`` is known not to hold.

        ``applies_when`` is ``(key, value)``: the setting takes effect only while the
        same device's setting ``key`` holds ``value`` (clip length, retrigger interval
        and end-clip-early only in the custom power mode). An unreported value, or a
        device without that setting, never takes the entity away.
        """
        condition = self._spec.setting.applies_when
        data: StationState | None = self.coordinator.data
        if condition is None or data is None:
            return True
        key, wanted = condition
        try:
            current = data.setting(key, device_sn=self._spec.device_sn)
        except UnsupportedError:
            return True
        return current is None or current == wanted

    @property
    def setting_value(self) -> SettingValue | None:
        """The setting's decoded value, else None for unknown.

        A setting the dump never reports shows the last value written from here.
        """
        setting = self._spec.setting
        return self.value_of(setting.key, readable=setting.readable)

    def value_of(self, key: str, *, readable: bool) -> SettingValue | None:
        """Setting ``key`` of this entity's device, decoded, else None for unknown; for a
        setting the dump never reports (``readable`` False), the last value written here."""
        if self._unsettled:
            return None
        if not readable:
            return self._written.get(key)
        data: StationState | None = self.coordinator.data
        if data is None:
            return None
        try:
            return data.setting(key, device_sn=self._spec.device_sn)
        except UnsupportedError:
            # A device the latest cloud list does not pair here; the reload follows.
            return None

    def option_label(self, value: SettingValue) -> str:
        """How an enum value is shown: the library's label, else the value itself."""
        return self._spec.setting.label(value) or str(value)

    def option_value(self, label: str) -> SettingValue:
        """The enum value a shown label stands for; the label itself when none matches."""
        for value in self._spec.setting.values:
            if self.option_label(value) == label:
                return value
        return label

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """A new state settles a timed-out write."""
        self._unsettled = False
        super()._handle_coordinator_update()

    async def async_write_setting(self, value: SettingValue) -> None:
        """Write the setting; the entity shows the written value until the next dump (a
        setting the dump never reports: until a reload or a later write).

        A rejected or undeliverable write raises a translated error naming this entity,
        and the entity keeps its last value; so does a value the library refuses
        (``ValueError``), as a validation error. A write that timed out may still apply
        later: the entity shows unknown until the next state (a setting the dump never
        reports: until it is written again) and the error says so.
        """
        setting = self._spec.setting
        await self.async_write(setting.key, value, readable=setting.readable)

    async def async_write(self, key: str, value: SettingValue, *, readable: bool) -> None:
        """Write setting ``key`` of this entity's device as :meth:`async_write_setting`
        does; ``readable`` False keeps ``value`` as the shown value of ``key``."""
        self._require_addressable()
        try:
            await self.coordinator.station.async_set_setting(
                key, value, device_sn=self._spec.device_sn
            )
        except DeviceChannelError as err:
            # Before ValueError: the device's channel, not the value; nothing was sent.
            raise errors.setting_device_unavailable(self._write_target()) from err
        except ValueError as err:
            raise errors.setting_value_invalid(self._write_target()) from err
        except CommandError as err:
            # Before UnsupportedError: a -108 receipt is both.
            raise errors.setting_write_failed(
                err,
                self._write_target(),
                station_name=errors.station_display_name(self.coordinator),
                station_target=self._station_target(),
                on_demand=self.coordinator.station.connects_on_demand,
            ) from err
        except UnsupportedConnInitError as err:
            # Before UnsupportedError: the station's handshake reply, not the write.
            raise errors.setting_write_failed(
                err,
                self._write_target(),
                station_name=errors.station_display_name(self.coordinator),
            ) from err
        except UnsupportedError:
            # A write the library does not send: a programming error, not the device's answer.
            raise
        except DeviceTimeoutError as err:
            self._unsettled = True
            # The write may still apply: a value written earlier is no longer known to hold.
            self._written.pop(key, None)
            self.async_write_ha_state()
            raise errors.setting_write_unconfirmed(self._write_target()) from err
        except EufySecurityError as err:
            # Not the station's answer (that is a CommandError): no message names it.
            raise errors.setting_write_failed(
                err,
                self._write_target(),
                station_name=errors.station_display_name(self.coordinator),
                on_demand=self.coordinator.station.connects_on_demand,
            ) from err
        self._async_show_written(key, value, readable=readable)
        await self._async_restart_stream_if_picture_changed(key)

    async def async_write_flag(self, on: bool) -> None:
        """Turn this entity's member of a ``FLAGS`` setting on or off; other bits are kept.

        The library reads the current mask fresh, moves the member's bits and writes the
        mask. A camera on its own that never reports the mask starts from the last known
        one. A mask that is not known is refused, with nothing sent.
        """
        member = self._spec.member
        if member is None:
            raise UnsupportedError(f"{self._spec.key} is not a flags member")
        self._require_addressable()
        try:
            await self.coordinator.station.async_set_flag(
                self._spec.setting.key, member, on, device_sn=self._spec.device_sn
            )
        except DeviceTimeoutError as err:
            self._unsettled = True
            self.async_write_ha_state()
            raise errors.setting_write_unconfirmed(self._write_target()) from err
        except EufySecurityError as err:
            if isinstance(err, UnsupportedError) and not isinstance(
                err, (CommandError, UnsupportedConnInitError)
            ):
                raise
            raise errors.setting_write_failed(
                err,
                self._write_target(),
                station_name=errors.station_display_name(self.coordinator),
                station_target=self._station_target(),
                on_demand=self.coordinator.station.connects_on_demand,
            ) from err
        self._async_show_written(self._spec.setting.key, None, readable=True)

    async def _async_restart_stream_if_picture_changed(self, key: str) -> None:
        """End this camera's live view when the write changed the picture size it sends.

        An MPEG-TS stream cannot carry a picture size that changes underneath it, so the
        view is ended and the next open starts at the new size. A no-op when nobody is
        watching. The camera is the setting's device, or the station itself for a
        standalone camera, whose broadcast is keyed by the station serial.
        """
        if key not in PICTURE_CHANGING_SETTINGS:
            return
        camera_sn = self._spec.device_sn or self.coordinator.station.serial
        if (streaming := runtime.streaming(self.coordinator.config_entry)) is not None:
            await streaming.async_restart_camera(camera_sn)

    def _require_addressable(self) -> None:
        """Refuse a write for a paired device the station cannot address; nothing is sent.

        ``Station.channel_for`` raises ``UnsupportedError`` when the latest cloud list
        does not pair the device or its record names no channel: a runtime state, said
        as a sentence. Any later ``UnsupportedError`` is a mode-table refusal or a
        programming error.
        """
        device_sn = self._spec.device_sn
        if device_sn is None:
            return
        try:
            self.coordinator.station.channel_for(device_sn)
        except UnsupportedError as err:
            raise errors.setting_device_unavailable(self._write_target()) from err

    def _write_target(self) -> str:
        """How a failed write names this setting: the entity's name, else its key; never a serial."""
        name = self.name
        return name if isinstance(name, str) else self._spec.setting.key

    def _station_target(self) -> str:
        """How a message naming the station names this setting: with its device's name."""
        return errors.station_named_target(
            self.coordinator, self._spec.device_sn, self._write_target()
        )

    @callback
    def _async_show_written(self, key: str, value: SettingValue | None, *, readable: bool) -> None:
        """Show the state the library holds after a write, without moving the poll timer.

        The library merges a written value into its state until the next dump; a
        setting the dump never reports (``readable`` False) keeps ``value`` here instead.
        """
        self._unsettled = False
        if not readable and value is not None:
            self._written[key] = value
        self.coordinator.async_apply_state(self.coordinator.station.state)
        self.async_write_ha_state()
