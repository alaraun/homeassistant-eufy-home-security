"""Writable enum settings, and a pan/tilt camera's default and live-view preset, as selects.

An enum setting's options are its values shown by the library's labels; the picked
label is mapped back to its value before the write. A reported value outside the
setting's values shows no option.

**Default preset** (one per camera with ``Capability.PTZ_PRESETS``): the slot the
camera returns to on its own when idle. Options are the enabled slot indexes and the
value is ``Station.default_preset``, both from the cached slots (no wake); the
entity re-reads them on the camera's presets signal. Picking one calls
``Station.async_set_default_preset``, which turns the camera there and confirms by
read-back. A capture holding the camera refuses it before anything is sent. A model
that cannot change its default behind its station (``PtzAction.SET_DEFAULT`` unknown)
keeps the select, which shows the default, and refuses a change before sending.

**Live view preset** (one per pan/tilt camera with a live stream): the slot every
live view opens at, or ``camera_default``. Home Assistant's own state, restored across
restarts; it claims nothing about the camera. A change with no viewer sends nothing;
with a view running it turns the camera at once (``Station.async_goto_preset``) and
the stream keeps running. A chosen slot the camera no longer has shows as
``camera_default`` and opens the view there.

**Security mode** (one per station): the selected guard mode
(``StationState.guard_mode``, Schedule while a schedule drives the station), next to the
alarm panel's mode in force. Options are the names (``ModeInfo.name``, custom titles
included) of the modes the station can be set to (``StationConfig.settable_modes``),
plus the current mode when it is another one (Off where the station does not offer it,
an unknown code), which is shown and refused on write. A custom mode titled like Off
keeps the name and Off gets its label appended (``mode_choices``). Picking one calls
``Station.async_set_guard_mode`` with the mode's code and shows the mode the station
applied; ``GuardModeChanged`` and ``StationStateChanged`` reach it through the
coordinator, as they reach the panel.

**Quick response** (one per doorbell the library sends quick responses and their list
to, ``quick_responses.offers_list``): picking an option plays that response
(``Station.async_play_quick_response``); playing is an action, so no option is ever
current. Options are the responses' names from the doorbell's list
(``quick_responses.option_ids``), read once after the entity is added and again on
``homeassistant.update_entity``, a failure logged once and keeping the last list (a
removal cancels the first read); the ``voice_ids``
attribute maps each option to the id the ``play_quick_response`` action takes.
Available while the station's session is up.

**Chime ringtone** (one per MiniBase Chime the library writes, on its doorbell's device,
``chimes.py``): options are the library's ringtones (``CHIME_TONES``) as ``tone_<n>``,
translated; picking one calls ``Station.async_set_chime_tone``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, override

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from eufy_home_security import (
    CommandRejectedError,
    CommandUnsupportedError,
    DeviceBusyError,
    EufySecurityError,
    GuardMode,
    PtzActionUnsupportedError,
    StationConfig,
    StationState,
    UnsupportedConnInitError,
    UnsupportedError,
    guard_mode_label,
    redact_serial,
)

from . import chimes, detections, errors, presets, quick_responses, runtime
from .const import (
    ATTR_VOICE_IDS,
    CHIME_TONE_KEY,
    DEFAULT_PRESET_KEY,
    LIVE_PRESET_CAMERA_DEFAULT,
    LIVE_PRESET_KEY,
    QUICK_RESPONSE_KEY,
    SECURITY_MODE_KEY,
)
from .coordinator import StationCoordinator
from .entity import EufyDeviceEntity, EufyPushAvailability, EufySettingEntity, EufyStationEntity
from .settings import SettingEntitySpec, setting_specs

if TYPE_CHECKING:
    from .runtime import EufyConfigEntry

_LOGGER = logging.getLogger(__name__)

# The camera's refusal that asks for confirmation (the app's "set anyway?" dialog).
_NEEDS_CONFIRMATION_CODE = -502

# One write at a time within this platform; the library serialises the wire per station.
PARALLEL_UPDATES = 1


def mode_choices(
    config: StationConfig | None, current: GuardMode | int | None
) -> dict[str, GuardMode | int]:
    """Option name -> guard mode: the settable modes by name, then ``current`` when it is
    not one of them. A name another mode already has gets the mode's label appended.

    Off is named after the other settable modes, so a custom mode titled "Off" keeps the
    plain name and Off becomes "Off (Off)"; the options keep the station's order."""
    taken: set[str] = set()

    def name_of(code: GuardMode | int) -> str:
        name = guard_mode_label(code) if config is None else config.mode_name(code)
        if name in taken:
            name = f"{name} ({guard_mode_label(code)})"
        taken.add(name)
        return name

    settable = () if config is None else config.settable_modes
    names = {code: name_of(code) for code in sorted(settable, key=lambda c: c == GuardMode.OFF)}
    choices: dict[str, GuardMode | int] = {names[code]: code for code in settable}
    if current is not None and current not in choices.values():
        choices[name_of(current)] = current
    return choices


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add every writable enum setting of every station and paired device, each station's
    security mode, the default preset of every pan/tilt camera, the quick response
    select of every doorbell that has one and the ringtone of every chime the library
    writes."""
    del hass  # the coordinators carry everything this platform needs
    entities: list[SelectEntity] = [
        EufySettingSelect(coordinator, spec)
        for coordinator in entry.runtime_data.coordinators.values()
        for spec in setting_specs(coordinator.station)
        if spec.platform is Platform.SELECT
    ]
    entities.extend(
        EufyDefaultPresetSelect(coordinator, device_sn)
        for coordinator in entry.runtime_data.coordinators.values()
        for device_sn in detections.paired_device_kinds(coordinator.station)
        if detections.has_preset_entities(coordinator.station, device_sn)
    )
    entities.extend(
        EufySecurityModeSelect(coordinator)
        for coordinator in entry.runtime_data.coordinators.values()
    )
    entities.extend(
        EufyQuickResponseSelect(coordinator, device_sn)
        for coordinator in entry.runtime_data.coordinators.values()
        for device_sn in detections.paired_device_kinds(coordinator.station)
        if quick_responses.offers_list(coordinator.station, device_sn)
    )
    entities.extend(
        EufyChimeToneSelect(coordinator, spec)
        for coordinator in entry.runtime_data.coordinators.values()
        for spec in chimes.chime_specs(coordinator.station)
        if spec.writable
    )
    streams = runtime.streaming(entry)
    if streams is not None:
        entities.extend(
            EufyLivePresetSelect(coordinator, device_sn)
            for coordinator in entry.runtime_data.coordinators.values()
            for device_sn in detections.paired_device_kinds(coordinator.station)
            if detections.has_preset_entities(coordinator.station, device_sn)
            and streams.has_camera(device_sn)
        )
    async_add_entities(entities)


class EufyDefaultPresetSelect(EufyPushAvailability, EufyDeviceEntity, SelectEntity):
    """A pan/tilt camera's default preset: the slot it returns to when idle."""

    _attr_translation_key = DEFAULT_PRESET_KEY
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: StationCoordinator, device_sn: str) -> None:
        super().__init__(coordinator, device_sn, DEFAULT_PRESET_KEY)
        self._serial = device_sn

    @property
    @override
    def options(self) -> list[str]:
        """The enabled slot indexes of the last read, ascending; empty when never read."""
        return [
            str(i) for i in sorted(presets.enabled_indexes(self.coordinator.station, self._serial))
        ]

    @property
    @override
    def current_option(self) -> str | None:
        """The library's default slot from the last read; None when unknown or none is set."""
        index = self.coordinator.station.default_preset(self._serial)
        return None if index is None else str(index)

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the camera's slot changes until removed: both properties re-read them."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                presets.presets_signal(self.coordinator.config_entry.entry_id, self._serial),
                self._async_on_presets,
            )
        )

    @callback
    def _async_on_presets(self) -> None:
        self.async_write_ha_state()

    @override
    async def async_select_option(self, option: str) -> None:
        """Make slot ``option`` the default; Home Assistant has checked it is an option.

        Wakes a battery camera and turns it to the slot. The value shown changes only
        with the library's read-back; any failure keeps it and raises a translated
        error. A -502 refusal is reported, never retried with ``confirm``.
        """
        station = self.coordinator.station
        serial = redact_serial(self._serial)
        index = int(option)
        try:
            station.channel_for(self._serial)
        except UnsupportedError as err:
            raise errors.setting_device_unavailable(self._write_target()) from err
        try:
            await station.async_set_default_preset(self._serial, index)
        except DeviceBusyError as err:
            _LOGGER.debug(
                "Default preset %d of %s refused: camera busy, nothing sent", index, serial
            )
            raise errors.capture_in_progress() from err
        except CommandUnsupportedError as err:
            # Before UnsupportedError: a -108 receipt is both, and was sent.
            _LOGGER.debug("Default preset %d of %s not handled by the station", index, serial)
            raise errors.ptz_command_not_handled() from err
        except UnsupportedConnInitError as err:
            # Before UnsupportedError: the station's handshake reply, not the slot.
            _LOGGER.debug(
                "Default preset %d of %s not sent: handshake reply not supported", index, serial
            )
            raise errors.station_connection_unsupported(self.coordinator) from err
        except PtzActionUnsupportedError as err:
            _LOGGER.debug(
                "Default preset %d of %s refused: the model has no default", index, serial
            )
            raise errors.ptz_action_unsupported(err.action) from err
        except UnsupportedError as err:
            _LOGGER.debug("Default preset %d of %s refused: slot not set", index, serial)
            raise errors.preset_not_set(index) from err
        except CommandRejectedError as err:
            _LOGGER.debug("Default preset %d of %s rejected with code %d", index, serial, err.code)
            if err.code == _NEEDS_CONFIRMATION_CODE:
                raise errors.default_preset_needs_confirmation() from err
            raise errors.setting_write_failed(
                err,
                self._write_target(),
                station_name=errors.station_display_name(self.coordinator),
                station_target=errors.station_named_target(
                    self.coordinator, self._serial, self._write_target()
                ),
                on_demand=station.connects_on_demand,
            ) from err
        except EufySecurityError as err:
            _LOGGER.debug(
                "Default preset %d of %s failed: %s", index, serial, errors.failure_reason(err)
            )
            raise errors.setting_write_failed(
                err,
                self._write_target(),
                station_name=errors.station_display_name(self.coordinator),
                station_target=errors.station_named_target(
                    self.coordinator, self._serial, self._write_target()
                ),
                on_demand=station.connects_on_demand,
            ) from err
        _LOGGER.debug("Default preset of %s is now %d (read back)", serial, index)
        self.async_write_ha_state()

    def _write_target(self) -> str:
        """How a failed write names this entity: its translated name, never a serial."""
        name = self.name
        return name if isinstance(name, str) else DEFAULT_PRESET_KEY


class EufyLivePresetSelect(EufyPushAvailability, EufyDeviceEntity, SelectEntity, RestoreEntity):
    """The preset a pan/tilt camera's live view opens at; HA state, restored."""

    _attr_translation_key = LIVE_PRESET_KEY

    def __init__(self, coordinator: StationCoordinator, device_sn: str) -> None:
        super().__init__(coordinator, device_sn, LIVE_PRESET_KEY)
        self._serial = device_sn

    @property
    @override
    def options(self) -> list[str]:
        """``camera_default``, then the enabled slot indexes of the last read."""
        return [LIVE_PRESET_CAMERA_DEFAULT] + [
            str(i) for i in sorted(presets.enabled_indexes(self.coordinator.station, self._serial))
        ]

    @property
    @override
    def current_option(self) -> str | None:
        """The slot the next view opens at; ``camera_default`` for none or a stale one."""
        streams = runtime.streaming(self.coordinator.config_entry)
        index = None if streams is None else streams.live_preset(self._serial)
        return LIVE_PRESET_CAMERA_DEFAULT if index is None else str(index)

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last choice (no wake), and follow the camera's slot changes."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        streams = runtime.streaming(self.coordinator.config_entry)
        if last is not None and last.state.isdigit() and streams is not None:
            streams.async_set_live_preset(self._serial, int(last.state))
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                presets.presets_signal(self.coordinator.config_entry.entry_id, self._serial),
                self._async_on_presets,
            )
        )

    @callback
    def _async_on_presets(self) -> None:
        self.async_write_ha_state()

    @override
    async def async_select_option(self, option: str) -> None:
        """Store the choice; with a view running, turn the camera there first.

        A turn that fails keeps the previous choice and raises a translated error.
        """
        streams = runtime.streaming(self.coordinator.config_entry)
        if streams is None:
            return
        station = self.coordinator.station
        serial = redact_serial(self._serial)
        index = None if option == LIVE_PRESET_CAMERA_DEFAULT else int(option)
        try:
            turned = await streams.async_turn_live_view(self._serial, index)
        except DeviceBusyError as err:
            _LOGGER.debug("Live view of %s not turned: camera busy, nothing sent", serial)
            raise errors.capture_in_progress() from err
        except CommandUnsupportedError as err:
            # Before UnsupportedError: a -108 receipt is both, and was sent.
            _LOGGER.debug("Live view of %s not turned: not handled by the station", serial)
            raise errors.ptz_command_not_handled() from err
        except UnsupportedConnInitError as err:
            # Before UnsupportedError: the station's handshake reply, not the slot.
            _LOGGER.debug("Live view of %s not turned: handshake reply not supported", serial)
            raise errors.station_connection_unsupported(self.coordinator) from err
        except UnsupportedError as err:
            _LOGGER.debug("Live view of %s not turned: slot %s not set", serial, option)
            raise errors.preset_not_set(
                index if index is not None else station.default_preset(self._serial) or 0
            ) from err
        except EufySecurityError as err:
            _LOGGER.debug("Live view of %s not turned: %s", serial, errors.failure_reason(err))
            name = self.name
            target = name if isinstance(name, str) else LIVE_PRESET_KEY
            raise errors.setting_write_failed(
                err,
                target,
                station_name=errors.station_display_name(self.coordinator),
                station_target=errors.station_named_target(self.coordinator, self._serial, target),
                on_demand=station.connects_on_demand,
            ) from err
        streams.async_choose_live_preset(self._serial, index)
        _LOGGER.debug(
            "Live view preset of %s is now %s%s",
            serial,
            option,
            " (the running view was turned)" if turned else "",
        )
        self.async_write_ha_state()


class EufySettingSelect(EufySettingEntity, SelectEntity):
    """An enum setting: its values, shown by the library's labels, in the library's order."""

    def __init__(self, coordinator: StationCoordinator, spec: SettingEntitySpec) -> None:
        super().__init__(coordinator, spec)
        self._attr_options = [self.option_label(value) for value in spec.setting.values]

    @property
    @override
    def current_option(self) -> str | None:
        """The label of the reported value; None when unknown or not one of the values."""
        value = self.setting_value
        if value is None or value not in self._spec.setting.values:
            return None
        return self.option_label(value)

    @override
    async def async_select_option(self, option: str) -> None:
        """Write the value the picked label stands for; Home Assistant has checked it."""
        await self.async_write_setting(self.option_value(option))


class EufyChimeToneSelect(chimes.EufyChimeEntity, SelectEntity):
    """A doorbell's chime ringtone, by the library's tones."""

    def __init__(self, coordinator: StationCoordinator, spec: chimes.ChimeSpec) -> None:
        super().__init__(coordinator, spec, CHIME_TONE_KEY)
        self._attr_options = list(chimes.TONE_OPTIONS)

    @property
    @override
    def current_option(self) -> str | None:
        """The stored ringtone; None before the doorbell reports its list."""
        chime = self.shown
        return None if chime is None or chime.tone is None else chimes.tone_option(chime.tone)

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the ringtone ``option`` names; Home Assistant has checked it is an option."""
        tone = chimes.TONE_OPTIONS[option]
        await self.async_write_chime(
            lambda station, doorbell, chime: station.async_set_chime_tone(doorbell, chime, tone)
        )


class EufySecurityModeSelect(EufyStationEntity, SelectEntity):
    """A station's selected security mode, by the station's mode names."""

    _attr_translation_key = SECURITY_MODE_KEY

    def __init__(self, coordinator: StationCoordinator) -> None:
        super().__init__(coordinator, SECURITY_MODE_KEY)

    def _choices(self) -> dict[str, GuardMode | int]:
        data: StationState | None = self.coordinator.data
        current = None if data is None else data.guard_mode
        return mode_choices(self.coordinator.station_config, current)

    @property
    @override
    def current_option(self) -> str | None:
        """The selected mode's name; None before a read."""
        data: StationState | None = self.coordinator.data
        if data is None or data.guard_mode is None:
            return None
        return next(
            (name for name, code in self._choices().items() if code == data.guard_mode), None
        )

    @property
    @override
    def options(self) -> list[str]:
        """The settable modes' names, then the current mode's when it is not one of them."""
        return list(self._choices())

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the mode named ``option``; a mode the select only shows is refused, nothing sent.

        Shows the mode the station applied. A library error becomes the alarm panel's
        translated error, a model the library refuses included (nothing sent).
        """
        target = self._choices().get(option)
        config = self.coordinator.station_config
        if (
            not isinstance(target, GuardMode)
            or config is None
            or target not in config.settable_modes
        ):
            raise errors.security_mode_not_settable(option)
        try:
            applied = await self.coordinator.station.async_set_guard_mode(target)
        except EufySecurityError as err:
            raise errors.arm_failed(
                err,
                target,
                station_name=errors.station_display_name(self.coordinator),
                on_demand=self.coordinator.station.connects_on_demand,
            ) from err
        self.coordinator.async_apply_guard_mode(applied)
        self.async_write_ha_state()


def _cancel(task: asyncio.Task[None]) -> None:
    task.cancel()


class EufyQuickResponseSelect(EufyPushAvailability, EufyDeviceEntity, SelectEntity):
    """A doorbell's quick responses: picking one plays it; no option is current."""

    _attr_translation_key = QUICK_RESPONSE_KEY
    # No current option (SelectEntity's default None): playing is an action.
    _unrecorded_attributes = frozenset({ATTR_VOICE_IDS})

    def __init__(self, coordinator: StationCoordinator, device_sn: str) -> None:
        super().__init__(coordinator, device_sn, QUICK_RESPONSE_KEY)
        self._serial = device_sn

    def _choices(self) -> dict[str, int]:
        return quick_responses.option_ids(self.coordinator.station.quick_responses(self._serial))

    @property
    @override
    def options(self) -> list[str]:
        """The responses of the last list read, in the doorbell's order; empty before one."""
        return list(self._choices())

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any]:
        """``voice_ids``: option -> the id ``play_quick_response`` takes."""
        return {ATTR_VOICE_IDS: self._choices()}

    @override
    async def async_added_to_hass(self) -> None:
        """Read the doorbell's list once in the background; setup does not wait for it.
        Removing the entity cancels a read still running, so nothing writes its state."""
        await super().async_added_to_hass()
        task = self.coordinator.config_entry.async_create_background_task(
            self.hass,
            self._async_read_at_setup(),
            f"{QUICK_RESPONSE_KEY} list {redact_serial(self._serial)}",
        )
        self.async_on_remove(lambda: _cancel(task))

    async def _async_read_at_setup(self) -> None:
        if await self._async_read():
            self.async_write_ha_state()

    async def _async_read(self) -> bool:
        """Read the list; a failure is one WARNING line, no traceback, and the last list
        (none before a first read) stays."""
        try:
            await quick_responses.async_read(self.coordinator, self._serial)
        except HomeAssistantError as err:
            _LOGGER.warning("%s: quick responses not read: %s", self.entity_id, err)
            return False
        return True

    @override
    async def async_update(self) -> None:
        """Read the list again (``homeassistant.update_entity``). Home Assistant does not
        raise an update's error to the caller, so a failure is only logged."""
        await self._async_read()

    @override
    async def async_select_option(self, option: str) -> None:
        """Play the response named ``option``; Home Assistant has checked it is an option."""
        await quick_responses.async_play(self.coordinator, self._serial, self._choices()[option])
