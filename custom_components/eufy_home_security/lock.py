"""Smart locks: one lock entity per device the library grades ``Capability.LOCK``.

A lock of a built station is an entity of the station's devices. A lock no station of the
entry serves that the entry's client serves over eufy's MQTT broker (``served_by``
``mqtt`` in ``EufySecurity.unserved_devices``: a Wi-Fi lock without a HomeBase, say) is an
entity on a device of its own; the library decides which entry serves a lock several
accounts list, and the others build nothing for it. An entry that gains a lock adds its
entity once the entity of the entry that lost it is gone. Such a lock has no station
session: it follows its broker connection (``MqttConnectionChanged`` naming it),
unavailable once a drop has lasted ``CONNECTION_LOSS_GRACE_SECONDS`` and available again
when the connection is back. Before the first change it is available. Such a lock, and one
that is its own station reached on demand, is also unavailable while the library reads it as
offline from eufy's device list (``EufySecurity.device_online``). While the MQTT
connection of a lock no station serves is not up, a command is refused with the library's
error after its connect wait.

The state is the library's one merged reading of the lock (``EufySecurity.lock_state``:
its station's reports, the device list's copy, pushes and the lock's own reports over its
station or eufy's MQTT broker, the newest winning), written on each ``LockStateChanged``,
a report that repeats the state included; the integration polls nothing for it (for a lock
no station serves, the library reads the device list at its start and hourly). Once the
lock took a command of this client the reading is locking or unlocking until the lock's
next report; when the call fails or is cancelled after that, the library keeps it so for
at most its 30 s state wait after the take.

Lock and unlock go through the library (``EufySecurity.async_lock`` / ``async_unlock``)
where its ``lock_control`` says the lock is writable; elsewhere they raise
``errors.lock_not_writable`` with the library's reason and send nothing. A command for the
state the reading already shows is sent too, as that reading can be old. A command runs as
a background task of the entry and the service call waits for it: it ends once the library
confirms the asked state (the lock's report, or after a timeout a newer copy in eufy's
device list; for a lock already there that reports nothing, the end of its 30 s state
wait), or with the library's error. The library caps
the whole call, connect and send included, at ``LOCK_COMMAND_TIMEOUT_SECONDS`` (95 s) and
keeps the eufy app's waits within it (20 s for the station's result, 20 s for the lock's
answer, 30 s for its state), so an automation step waits up to 95 s. A second lock or
unlock of the same lock while a command runs is refused before anything is sent. A caller
that stops waiting leaves the command running. The shown state is always the lock's
reading, never the call's return. The entry's unload cancels a waiting command, as it does
every background task of the entry.

States map as the library's guide suggests: passage mode shows unlocked, privacy mode
locked, a bolt stopped between its positions or a reported fault jammed; initial,
uncalibrated, calibrating and unknown show unknown, as does a lock that has reported
nothing yet. The library's state name and the reported raw value are attributes.

``changed_by`` is who last operated the lock: the name from an authenticated lock or
unlock push the library accepted, else that push's method. It is set only when the
library's ``LockStateChanged`` with source ``push`` arrives, so a late push the library
dropped does not replace it. A report that only repeats the state leaves it. Any change
of state without such a push clears it, an unauthenticated message included, so an old
name never stands beside a newer state. An unauthenticated message never sets it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final, override

from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.lock import LockEntity
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.util.signal_type import SignalType

from eufy_home_security import (
    DeviceOnlineChanged,
    EufySecurityError,
    LockReading,
    LockState,
    LockStateChanged,
    LockStateSource,
    MqttConnectionChanged,
    SecurityEvent,
    UnsupportedError,
    entity_unique_id,
)

from . import detections, errors, lock_ops
from .const import (
    ATTR_LOCK_STATE,
    ATTR_RAW_VALUE,
    CONNECTION_LOSS_GRACE_SECONDS,
    DOMAIN,
    LOCK_COMMAND_TIMEOUT_SECONDS,
    LOCK_KEY,
)
from .coordinator import StationCoordinator
from .entity import (
    EufyDeviceEntity,
    EufyPushAvailability,
    async_free_entities,
    listed_offline,
)

if TYPE_CHECKING:
    from .runtime import EufyConfigEntry

_LOGGER = logging.getLogger(__name__)

# Each lock guards its own command (one at a time per lock).
PARALLEL_UPDATES = 0

# The library's lock states that show locked or unlocked; any other shows unknown unless
# it is one of the moving or jammed states below.
_LOCKED: Final = {
    LockState.LOCKED: True,
    LockState.PRIVACY_MODE: True,
    LockState.UNLOCKED: False,
    LockState.PASSAGE_MODE: False,
}
_JAMMED: Final = frozenset({LockState.INTERMEDIATE, LockState.JAMMED})

_LOCK: Final = "lock"
_UNLOCK: Final = "unlock"


type _Send = Callable[..., Coroutine[Any, Any, LockState]]
# A command's end: the library's error, or None once the lock reported the asked state.
type _Failure = EufySecurityError | ValueError
type _Outcome = _Failure | None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a lock per device of each station that the library grades as a lock, and one
    per lock no station of the entry serves that it serves over MQTT."""
    runtime_data = entry.runtime_data
    locks: list[_EufyLockBase] = [
        EufyLock(coordinator, serial)
        for coordinator in runtime_data.coordinators.values()
        for serial, device in detections.paired_devices(coordinator.station).items()
        if detections.has_lock(serial, device.product_code)
    ]
    locks.extend(EufyStationLessLock(entry, serial) for serial in runtime_data.mqtt_locks)
    async_add_entities(
        async_free_entities(
            hass, entry, async_add_entities, LOCK_DOMAIN, [(lock._serial, lock) for lock in locks]
        )
    )


class _EufyLockBase(LockEntity):
    """A smart lock's state, with lock and unlock where the library can send them; the
    subclass names the entry and words the library's errors."""

    _attr_translation_key = LOCK_KEY
    _serial: str
    # The running lock or unlock of this lock: one at a time.
    _command: asyncio.Task[_Outcome] | None = None
    # The lock or unlock push just dispatched, applied only if the library then accepts it.
    _pending_operation: SecurityEvent | None = None

    @property
    def _entry(self) -> EufyConfigEntry:
        raise NotImplementedError

    def _operation_signal(self) -> SignalType[SecurityEvent]:
        """The dispatcher signal of this lock's lock and unlock pushes."""
        raise NotImplementedError

    def _failed(self, err: _Failure) -> HomeAssistantError:
        """The translated error for ``err``."""
        raise NotImplementedError

    @property
    def _reading(self) -> LockReading | None:
        """The library's merged reading of the lock; None before a report, or for a device
        the latest device list no longer names (the reload follows)."""
        try:
            return self._entry.runtime_data.eufy.lock_state(self._serial)
        except UnsupportedError:
            return None

    @property
    def _state(self) -> LockState | None:
        reading = self._reading
        return None if reading is None else reading.state

    @property
    @override
    def is_locked(self) -> bool | None:
        """Locked or privacy mode: True; unlocked or passage mode: False; else None."""
        state = self._state
        return None if state is None else _LOCKED.get(state)

    @property
    @override
    def is_jammed(self) -> bool:
        """The bolt stopped between its positions, or the lock reported a fault."""
        return self._state in _JAMMED

    @property
    @override
    def is_locking(self) -> bool:
        """The lock reports locking, or the library reads it so after a lock it took."""
        return self._state is LockState.LOCKING

    @property
    @override
    def is_unlocking(self) -> bool:
        """The lock reports unlocking, or the library reads it so after an unlock it took."""
        return self._state is LockState.UNLOCKING

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The library's state name and the reported raw value, once there is a reading."""
        reading = self._reading
        if reading is None:
            return None
        attributes: dict[str, Any] = {ATTR_LOCK_STATE: str(reading.state)}
        if reading.raw is not None:
            attributes[ATTR_RAW_VALUE] = reading.raw
        return attributes

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the lock's state changes until the entity is removed."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.lock_signal(self._entry.entry_id, self._serial),
                self._async_on_lock_state,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.lock_online_signal(self._entry.entry_id, self._serial),
                self._async_on_online,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                self._operation_signal(),
                self._async_on_lock_operation,
            )
        )

    @callback
    def _async_on_online(self, event: DeviceOnlineChanged) -> None:
        """Show whether eufy lists the lock as online; ``listed_offline`` already reads it."""
        del event
        self.async_write_ha_state()

    @callback
    def _async_on_lock_operation(self, event: SecurityEvent) -> None:
        """Remember a lock or unlock push until the library's state change says it was taken."""
        if lock_ops.is_lock_operation(event):
            self._pending_operation = event

    @callback
    def _async_on_lock_state(self, event: LockStateChanged) -> None:
        """Show the reading the library took, also one repeating the state (another source
        or raw value); ``EufySecurity.lock_state`` already holds it.

        ``changed_by`` follows an accepted authenticated push. A report that only repeats
        the state leaves it. Any change of state without such a push clears it, an
        unauthenticated message included; an unauthenticated message never sets it.
        """
        pending = self._pending_operation
        self._pending_operation = None
        if (
            event.source is LockStateSource.PUSH
            and pending is not None
            and pending.authenticated
            and pending.event_type == event.event_type
            and (pending.event_time_ms is None or event.observed_at == pending.event_time_ms / 1000)
        ):
            self._attr_changed_by = lock_ops.changed_by(pending)
        elif event.changed:
            self._attr_changed_by = None
        self.async_write_ha_state()

    @override
    async def async_lock(self, **kwargs: Any) -> None:
        """Lock; returns once the library confirms locked, else raises the mapped error."""
        del kwargs  # no code: the library sends the account's own command
        await self._async_command(_LOCK, self._entry.runtime_data.eufy.async_lock)

    @override
    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock; returns once the library confirms unlocked, else raises the mapped error."""
        del kwargs  # no code: the library sends the account's own command
        await self._async_command(_UNLOCK, self._entry.runtime_data.eufy.async_unlock)

    async def _async_command(self, action: str, send: _Send) -> None:
        """Start ``action`` unless a command of this lock waits or the library cannot send
        it (both refused before anything is sent), then wait for its outcome. Nothing
        awaits between the checks and the start, so two calls at once cannot both start.
        """
        command = self._command
        if command is not None and not command.done():
            raise errors.lock_command_waiting()
        entry = self._entry
        try:
            control = entry.runtime_data.eufy.lock_control(self._serial)
        except UnsupportedError as err:
            raise self._failed(err) from err
        if not control.writable:
            raise errors.lock_not_writable(control.reason)
        task = entry.async_create_background_task(
            self.hass, self._async_run(send, action), f"{LOCK_KEY} {action}"
        )
        self._command = task
        await asyncio.wait((task,))
        if task.cancelled():
            raise errors.lock_command_cancelled()
        failure = task.result()
        if failure is not None:
            # A ValueError's text can quote the lock's record, and Home Assistant logs the
            # traceback with its causes.
            raise self._failed(failure) from (
                failure if isinstance(failure, EufySecurityError) else None
            )

    async def _async_run(self, send: _Send, action: str) -> _Outcome:
        """Send the command and wait for the lock, the whole call capped by the library at
        ``LOCK_COMMAND_TIMEOUT_SECONDS`` (``DeviceTimeoutError``); the library's error, or
        the ``ValueError`` of a command it cannot build, is returned, so a caller that
        stopped waiting leaves no unretrieved exception."""
        try:
            await send(self._serial, timeout=LOCK_COMMAND_TIMEOUT_SECONDS)
        except (EufySecurityError, ValueError) as err:
            _LOGGER.debug(
                "%s: the %s command failed: %s", self.entity_id, action, type(err).__name__
            )
            return err
        return None


class EufyLock(EufyPushAvailability, EufyDeviceEntity, _EufyLockBase):
    """A lock of a built station: its availability is the station's session, or, reached on
    demand, whether eufy lists it as online."""

    def __init__(self, coordinator: StationCoordinator, serial: str) -> None:
        station = coordinator.station
        super().__init__(coordinator, None if serial == station.serial else serial, LOCK_KEY)
        self._serial = serial

    @property
    @override
    def available(self) -> bool:
        return super().available and not listed_offline(self._entry, self._serial)

    @property
    @override
    def _entry(self) -> EufyConfigEntry:
        return self.coordinator.config_entry

    @override
    def _operation_signal(self) -> SignalType[SecurityEvent]:
        return detections.device_signal(self._entry.entry_id, self._serial)

    @override
    def _failed(self, err: _Failure) -> HomeAssistantError:
        """The translated error for ``err``; a message naming the station names this lock
        with its device's name, never a serial."""
        own = self.name
        coordinator = self.coordinator
        return errors.lock_failed(
            self.hass,
            coordinator.config_entry,
            err,
            station_name=errors.station_display_name(coordinator),
            station_target=errors.station_named_target(
                coordinator,
                None if self._serial == coordinator.station.serial else self._serial,
                own if isinstance(own, str) else LOCK_KEY,
            ),
        )


class EufyStationLessLock(_EufyLockBase):
    """A lock no station of the entry serves, served over eufy's MQTT broker, on a device
    of its own (registered at setup). Unavailable while its broker connection has been
    down for ``CONNECTION_LOSS_GRACE_SECONDS`` (available before the first change) and
    while eufy lists it as offline."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: EufyConfigEntry, serial: str) -> None:
        self._config_entry = entry
        self._serial = serial
        self._attr_unique_id = entity_unique_id(serial, LOCK_KEY)
        # Identifiers only: setup writes the device row.
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})
        # The pending unavailable mark of a broker connection that went down.
        self._cancel_loss: CALLBACK_TYPE | None = None

    @property
    @override
    def available(self) -> bool:
        return self._attr_available and not listed_offline(self._entry, self._serial)

    @property
    @override
    def _entry(self) -> EufyConfigEntry:
        return self._config_entry

    @override
    def _operation_signal(self) -> SignalType[SecurityEvent]:
        return detections.lock_operation_signal(self._entry.entry_id, self._serial)

    @override
    async def async_added_to_hass(self) -> None:
        """Also follow the lock's broker connection until the entity is removed."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.mqtt_connection_signal(self._config_entry.entry_id, self._serial),
                self._async_on_connection,
            )
        )
        self.async_on_remove(self._async_cancel_loss)

    @callback
    def _async_on_connection(self, event: MqttConnectionChanged) -> None:
        """Up: available at once. Down: unavailable unless it is back within the grace."""
        if event.connected:
            self._async_cancel_loss()
            if not self._attr_available:
                self._attr_available = True
                self.async_write_ha_state()
        elif self._cancel_loss is None:
            self._cancel_loss = async_call_later(
                self.hass, CONNECTION_LOSS_GRACE_SECONDS, self._async_mark_lost
            )

    @callback
    def _async_mark_lost(self, _now: datetime) -> None:
        self._cancel_loss = None
        self._attr_available = False
        self.async_write_ha_state()

    @callback
    def _async_cancel_loss(self) -> None:
        if self._cancel_loss is not None:
            self._cancel_loss()
            self._cancel_loss = None

    @override
    def _failed(self, err: _Failure) -> HomeAssistantError:
        """The translated error for ``err``; the lock is its own station in a message that
        names one."""
        own = self.name
        target = own if isinstance(own, str) else LOCK_KEY
        device = self.device_entry
        name = errors.station_label(device) if device is not None else ""
        return errors.lock_failed(
            self.hass,
            self._config_entry,
            err,
            station_name=name or target,
            station_target=target,
        )
