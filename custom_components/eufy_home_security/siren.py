"""Sirens: a camera's own alarm, an accessory's alarm test and the HomeBase siren, where
the eufy app offers them.

**Camera siren.** One per device the eufy app offers an alarm (``Station.device_alarms``)
other than an accessory's alarm test, a standalone camera's own serial included: the
cameras, and a sensor with a camera's alarms (T870G). ``tone`` picks the alarm (``sound``,
``light``, ``sound_and_light``, as offered); without one the app's preselected alarm
sounds, for 30 s. On while the library reports the device's alarm on
(``Station.device_alarm_on``, followed on the device's alarm signal), whoever started it;
unknown before the first report. A stop the device does not confirm (the alarm already
over) is no failure.

**Alarm test.** One per accessory (a siren, a sensor) whose alarm the library runs as
the eufy app's short alarm test (``Station.device_alarm_test``): ``turn_on`` runs it
on that accessory alone, once, with no tone or duration, and the station ends it;
``turn_off`` sends the accessory's stop, which ends only that test. Its state is
``Station.device_alarm_on`` as for a camera siren, and ``alarm_test`` says whether an on
state comes from such a test. An alarm the station runs can sound the accessory too; the
HomeBase siren's ``turn_off``, the camera's siren or a mode change ends that. With the
repeat option on, ``turn_on`` repeats the test for ``duration`` (else the option's
length) as the library's managed alarm, and the siren is on while that runs.

**HomeBase siren.** One per station whose model the library sounds
(``StationFeature.SOUND_ALARM`` not unknown), never on a standalone camera, whose siren
is its camera siren. On while the station alarms (``Station.alarming``, followed on the
station's alarm signal), whoever started it. ``duration`` is sent as the shortest length
the library allows at or above it.

A failure raises ``errors.siren_failed``; nothing shows on that was not confirmed.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, override

from homeassistant.components.siren import (
    ATTR_DURATION,
    ATTR_TONE,
    SirenEntity,
    SirenEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from eufy_home_security import (
    SOUND_ALARM_SECONDS,
    AlarmChanged,
    CommandError,
    CommandNotAppliedError,
    DeviceAlarm,
    DeviceAlarmChanged,
    EufySecurityError,
    ManagedAlarm,
    ManagedAlarmActiveError,
    ManagedAlarmChanged,
    ManagedAlarmEndedError,
)
from eufy_home_security.station import MANAGED_ALARM_MAX_DURATION_S

from . import detections, errors
from .const import (
    ALARM_TEST_KEY,
    ATTR_ALARM_TEST,
    ATTR_MANAGED_ALARM_ENDS_AT,
    CONF_REPEAT_ALARM_TEST,
    CONF_REPEAT_ALARM_TEST_DURATION,
    DEFAULT_REPEAT_ALARM_TEST_SECONDS,
    SIREN_KEY,
    STATION_SIREN_DEFAULT_SECONDS,
)
from .coordinator import StationCoordinator
from .entity import EufyDeviceEntity, EufyPushAvailability, EufyStationEntity

if TYPE_CHECKING:
    from .runtime import EufyConfigEntry

_LOGGER = logging.getLogger(__name__)

# The library serialises the wire per station; sirens of several devices start together.
PARALLEL_UPDATES = 0


def station_alarm_seconds(
    duration: int | None, allowed: Sequence[int] = SOUND_ALARM_SECONDS
) -> int:
    """The shortest ``allowed`` length at or above ``duration`` (default 30 s).

    Raises ``errors.siren_duration_invalid`` above the longest allowed length.
    """
    wanted = STATION_SIREN_DEFAULT_SECONDS if duration is None else duration
    longer = [seconds for seconds in allowed if seconds >= wanted]
    if not longer:
        raise errors.siren_duration_invalid(max(allowed))
    return min(longer)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add each station's HomeBase siren and its devices' sirens, where offered."""
    del hass  # the coordinators carry everything this platform needs
    repeat_seconds = (
        int(entry.options.get(CONF_REPEAT_ALARM_TEST_DURATION, DEFAULT_REPEAT_ALARM_TEST_SECONDS))
        if entry.options.get(CONF_REPEAT_ALARM_TEST, False) is True
        else None
    )
    entities: list[SirenEntity] = []
    for coordinator in entry.runtime_data.coordinators.values():
        station = coordinator.station
        if detections.has_station_siren(station):
            entities.append(EufyStationSiren(coordinator))
        for serial, alarms in detections.device_siren_alarms(station).items():
            if station.device_alarm_test(serial):
                entities.append(EufyAlarmTest(coordinator, serial, alarms, repeat_seconds))
            else:
                entities.append(EufyCameraSiren(coordinator, serial, alarms))
    async_add_entities(entities)


class _EufySiren(SirenEntity):
    """What both sirens share: the name a failure names, and the error mapping."""

    _attr_translation_key = SIREN_KEY
    coordinator: StationCoordinator
    # The siren's device; None for the station's own.
    _device_sn: str | None = None

    def _failed(self, err: EufySecurityError) -> HomeAssistantError:
        """The translated error for a failed command, naming this entity by its shown
        name (device and siren), never a serial; the station's account refusal names
        the siren of the station itself without the station's name again."""
        state = self.hass.states.get(self.entity_id) if self.entity_id else None
        name = state.name if state is not None else self.name
        own = self.name
        return errors.siren_failed(
            err,
            name if isinstance(name, str) else SIREN_KEY,
            station_name=errors.station_display_name(self.coordinator),
            station_target=errors.station_named_target(
                self.coordinator, self._device_sn, own if isinstance(own, str) else SIREN_KEY
            ),
            on_demand=self.coordinator.station.connects_on_demand,
        )


class EufyCameraSiren(EufyPushAvailability, EufyDeviceEntity, _EufySiren):
    """A camera's own siren and light: on while the library reports it on.

    Each alarm has its own stop, so a stop names the alarms that may be sounding: the one
    the device reports and those started here (confirmed or not) and not yet stopped; for
    an alarm the device reports without naming it (a detection's siren), or one still on
    after a stop round, every offered alarm; with none of these, the last one started,
    else every offered alarm.
    """

    _attr_supported_features = (
        SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF | SirenEntityFeature.TONES
    )

    def __init__(
        self, coordinator: StationCoordinator, device_sn: str, alarms: tuple[DeviceAlarm, ...]
    ) -> None:
        super().__init__(coordinator, device_sn, SIREN_KEY)
        self._serial = device_sn
        self._alarms = alarms
        self._attr_available_tones = [alarm.name.lower() for alarm in alarms]
        # Alarms started and not yet stopped, oldest first; cleared by an off report.
        self._unstopped: list[DeviceAlarm] = []
        # The alarm last started; None before any start since setup.
        self._last: DeviceAlarm | None = None
        # The alarm the last on report named; None when off or unnamed.
        self._sounding: DeviceAlarm | None = None
        # A stop round left the siren on: another alarm may sound unreported (the
        # library reports one transition per on), so the next stop names every one.
        self._widen = False

    @property
    @override
    def is_on(self) -> bool | None:
        """``Station.device_alarm_on``; None (unknown) before the first report."""
        return self.coordinator.station.device_alarm_on(self._serial)

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the device's alarm signal until the entity is removed."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.device_alarm_signal(
                    self.coordinator.config_entry.entry_id, self._serial
                ),
                self._async_on_alarm_changed,
            )
        )

    @callback
    def _async_on_alarm_changed(self, event: DeviceAlarmChanged) -> None:
        """Show the transition (``device_alarm_on`` already holds it) and note the alarm."""
        if event.on:
            self._sounding = event.alarm
        else:
            self._sounding = None
            self._widen = False
            self._unstopped.clear()
        self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Sound ``tone`` (else the app's default); the state follows the device's report."""
        tone = kwargs.get(ATTR_TONE)
        alarm = (
            DeviceAlarm[str(tone).upper()]
            if tone is not None
            else self.coordinator.station.device_alarm_default(self._serial)
        )
        if alarm is not None:
            # Recorded before the start: an unconfirmed start may still be sounding.
            if alarm in self._unstopped:
                self._unstopped.remove(alarm)
            self._unstopped.append(alarm)
            self._last = alarm
        try:
            await self.coordinator.station.async_trigger_device_alarm(self._serial, alarm)
        except EufySecurityError as err:
            raise self._failed(err) from err

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop each alarm that may be sounding; an unconfirmed stop is no failure.

        Every stop is tried; the first failure is raised after the last one. An alarm
        whose stop the device answered (confirmed, unconfirmed or refused) is no longer
        tracked; one the device never answered is stopped again next time. The state
        follows the device's report.
        """
        del kwargs  # turn_off takes no service parameters
        failure: EufySecurityError | None = None
        for alarm in self._stop_targets():
            try:
                await self.coordinator.station.async_stop_device_alarm(self._serial, alarm)
            except CommandNotAppliedError:
                # Acknowledged and not confirmed: the device sends no confirmation once silent.
                _LOGGER.debug("%s: stop not confirmed", self.entity_id)
            except CommandError as err:
                # Answered with an error: retrying the same stop would meet the same answer.
                failure = failure or err
            except EufySecurityError as err:
                failure = failure or err
                continue
            if alarm in self._unstopped:
                self._unstopped.remove(alarm)
        self._widen = bool(self.is_on)
        # A first off report emits no transition (a device counts as off before it).
        self.async_write_ha_state()
        if failure is not None:
            raise self._failed(failure) from failure

    def _stop_targets(self) -> list[DeviceAlarm]:
        """The alarms a stop names, each once, in the order sent (see the class)."""
        on = self.is_on
        targets: list[DeviceAlarm] = []
        if self._sounding is not None:
            targets.append(self._sounding)
        targets.extend(self._unstopped)
        if on and (self._sounding is None or self._widen):
            # On without a name (a detection's siren), or still on after a stop round:
            # any offered alarm may sound.
            targets.extend(self._alarms)
        if not targets:
            targets = [self._last] if self._last is not None else list(self._alarms)
        return list(dict.fromkeys(targets))


class EufyAlarmTest(EufyCameraSiren):
    """An accessory's siren: the eufy app's short alarm test, on while the library reports
    the accessory's alarm on.

    No tones (the one offered alarm); no duration (the station ends the test) unless
    repeated.
    ``alarm_test`` is True while on from a test, False while an alarm the station runs
    sounds the accessory (its stop does not end that) and while off. An alarm the station
    starts during a test takes the on state over: the library reports it on again, with
    ``alarm_test`` False.

    With ``repeat_seconds`` (the repeat option), ``turn_on`` starts the library's managed
    alarm instead: the test repeated for ``duration`` seconds (1 to the library's
    longest), else ``repeat_seconds``. On while it runs for this device, between the
    tests too, with ``alarm_test`` True unless a station alarm sounds the accessory;
    ``turn_off`` ends it with the accessory's stop.
    """

    _attr_translation_key = ALARM_TEST_KEY
    _attr_supported_features = SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF

    def __init__(
        self,
        coordinator: StationCoordinator,
        device_sn: str,
        alarms: tuple[DeviceAlarm, ...],
        repeat_seconds: int | None = None,
    ) -> None:
        super().__init__(coordinator, device_sn, alarms)
        # The last report's ``alarm_test``; shown only while on.
        self._alarm_test = False
        # The managed alarm's default length; None runs one test per turn_on.
        self._repeat_seconds = repeat_seconds
        if repeat_seconds is not None:
            self._attr_supported_features |= SirenEntityFeature.DURATION

    def _managed_alarm(self) -> ManagedAlarm | None:
        """The station's managed alarm when it runs for this device."""
        running = self.coordinator.station.managed_alarm
        return running if running is not None and running.device_sn == self._serial else None

    @property
    @override
    def is_on(self) -> bool | None:
        """On while a managed alarm runs for this device, else ``device_alarm_on``."""
        if self._managed_alarm() is not None:
            return True
        return super().is_on

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """``alarm_test``: on from an alarm test (False while off or unknown); with the
        repeat option, ``managed_alarm_ends_at`` (None when no repeat runs)."""
        managed = self._managed_alarm()
        # The device's own report while it sounds (a station alarm taking a repeat over
        # is no test); between the tests of a repeat, the repeat.
        device_on = self.coordinator.station.device_alarm_on(self._serial)
        alarm_test = self._alarm_test if device_on else managed is not None
        attributes: dict[str, Any] = {ATTR_ALARM_TEST: bool(self.is_on) and alarm_test}
        if self._repeat_seconds is not None:
            attributes[ATTR_MANAGED_ALARM_ENDS_AT] = None if managed is None else managed.ends_at
        return attributes

    @override
    async def async_added_to_hass(self) -> None:
        """Also follow the device's managed alarm signal until the entity is removed."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.managed_alarm_signal(
                    self.coordinator.config_entry.entry_id, self._serial
                ),
                self._async_on_managed_alarm_changed,
            )
        )

    @callback
    @override
    def _async_on_alarm_changed(self, event: DeviceAlarmChanged) -> None:
        """Note whether the transition comes from an alarm test, then show it."""
        self._alarm_test = event.alarm_test
        super()._async_on_alarm_changed(event)

    def _shown_name(self) -> str:
        """The entity's shown name (device and siren) for an error message."""
        state = self.hass.states.get(self.entity_id)
        return state.name if state is not None else ALARM_TEST_KEY

    @callback
    def _async_on_managed_alarm_changed(self, event: ManagedAlarmChanged) -> None:
        """Show the transition; ``Station.managed_alarm`` already holds it."""
        del event
        self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """One alarm test, or with the repeat option the managed alarm (see the class).

        A ``duration`` outside 1 to the library's longest raises
        ``errors.siren_repeat_duration_invalid``, nothing sent. Turning it on while its own
        repeat runs changes nothing. A managed alarm ended (turned off) before its first
        test was taken is no failure.
        """
        if self._repeat_seconds is None:
            await super().async_turn_on(**kwargs)
            return
        duration = kwargs.get(ATTR_DURATION)
        longest = int(MANAGED_ALARM_MAX_DURATION_S)
        if duration is not None and not 1 <= int(duration) <= longest:
            raise errors.siren_repeat_duration_invalid(self._shown_name(), longest)
        seconds = self._repeat_seconds if duration is None else int(duration)
        try:
            await self.coordinator.station.async_start_managed_alarm(self._serial, seconds)
        except ManagedAlarmActiveError as err:
            if err.device_sn == self._serial:
                _LOGGER.debug("%s: repeated alarm test already running", self.entity_id)
                return
            raise errors.siren_repeat_active(self._shown_name()) from err
        except ManagedAlarmEndedError:
            _LOGGER.debug("%s: repeated alarm test ended before its first test", self.entity_id)
        except EufySecurityError as err:
            raise self._failed(err) from err
        self.async_write_ha_state()


class EufyStationSiren(EufyPushAvailability, EufyStationEntity, _EufySiren):
    """The HomeBase's own siren: on while the station alarms."""

    _attr_supported_features = (
        SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF | SirenEntityFeature.DURATION
    )

    def __init__(self, coordinator: StationCoordinator) -> None:
        super().__init__(coordinator, SIREN_KEY)

    @property
    @override
    def is_on(self) -> bool:
        """``Station.alarming``: the station's last alarm transition."""
        return self.coordinator.station.alarming

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the station's alarm signal until the entity is removed."""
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
        """Show the transition; ``Station.alarming`` already holds it."""
        del event
        self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Sound the station siren for ``duration`` (rounded up to an allowed length).

        The state follows the station's alarm signal, not this call.
        """
        seconds = station_alarm_seconds(kwargs.get(ATTR_DURATION))
        try:
            await self.coordinator.station.async_trigger_alarm(seconds)
        except EufySecurityError as err:
            raise self._failed(err) from err

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop the station siren, whoever started it."""
        del kwargs  # turn_off takes no service parameters
        try:
            await self.coordinator.station.async_stop_alarm()
        except EufySecurityError as err:
            raise self._failed(err) from err
