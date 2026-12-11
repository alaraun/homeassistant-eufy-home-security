"""Writable range settings as number entities, and each camera's live-view zoom.

**Live view zoom** (one per zoom-capable camera with a live stream): the picture zoom of its live
view, from 1x to the model's largest zoom (``Station.max_zoom``). Home Assistant's own state,
restored across restarts, like the live-view preset. A change with no viewer sends nothing and the
next view opens at that zoom; with a view running it zooms the camera at once
(``Station.async_set_zoom``). The camera resets its zoom on every turn and every reopen, so the
value follows the chosen preset's stored zoom when the preset changes, and the view re-applies it at
each open. Unavailable while the library refuses a zoom (``Station.zoom_refusal``: no zoom, dual
view, a view mode it cannot read, a live view of the fixed lens alone), asked again at each
coordinator update and after each live open and close; the zoom is kept and restored meanwhile.

**Chime volume** (one per MiniBase Chime the library writes, on its doorbell's device,
``chimes.py``): a slider over the chime's range, written with
``Station.async_set_chime_volume``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, override

from homeassistant.components.number import NumberEntity, NumberMode, RestoreNumber
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from eufy_home_security import MIN_ZOOM, UnsupportedError
from eufy_home_security.devices import SettingControl

from . import chimes, detections, errors, ptz, runtime
from .const import CHIME_VOLUME_KEY, LIVE_ZOOM_KEY, LIVE_ZOOM_STEP
from .coordinator import StationCoordinator
from .entity import EufyDeviceEntity, EufyPushAvailability, EufySettingEntity
from .settings import SettingEntitySpec, entity_typing, setting_specs

if TYPE_CHECKING:
    from .runtime import EufyConfigEntry

# One write at a time within this platform; the library serialises the wire per station.
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add every writable range setting of every station and paired device, each camera's
    live-view zoom and the volume of every chime the library writes."""
    del hass  # the coordinators carry everything this platform needs
    entities: list[NumberEntity] = [
        EufySettingNumber(coordinator, spec)
        for coordinator in entry.runtime_data.coordinators.values()
        for spec in setting_specs(coordinator.station)
        if spec.platform is Platform.NUMBER
    ]
    entities.extend(
        EufyChimeVolumeNumber(coordinator, spec)
        for coordinator in entry.runtime_data.coordinators.values()
        for spec in chimes.chime_specs(coordinator.station)
        if spec.writable
    )
    streams = runtime.streaming(entry)
    if streams is not None:
        entities.extend(
            EufyLiveZoomNumber(coordinator, device_sn)
            for coordinator in entry.runtime_data.coordinators.values()
            for device_sn in detections.paired_device_kinds(coordinator.station)
            if detections.has_zoom(coordinator.station, device_sn) and streams.has_camera(device_sn)
        )
    async_add_entities(entities)


class EufySettingNumber(EufySettingEntity, NumberEntity):
    """A range setting: bounds, step and slider or box from the library; device class and
    unit from its meaning."""

    def __init__(self, coordinator: StationCoordinator, spec: SettingEntitySpec) -> None:
        super().__init__(coordinator, spec)
        setting = spec.setting
        if setting.minimum is not None:
            self._attr_native_min_value = float(setting.minimum)
        if setting.maximum is not None:
            self._attr_native_max_value = float(setting.maximum)
        self._attr_native_step = float(setting.step or 1)
        typing = entity_typing(setting)
        self._attr_device_class = typing.number
        self._attr_native_unit_of_measurement = typing.unit
        # The library's control; a range without one is a slider.
        self._attr_mode = (
            NumberMode.BOX if setting.control is SettingControl.BOX else NumberMode.SLIDER
        )

    @property
    @override
    def native_value(self) -> int | float | None:
        """The decoded value as the library returns it; whole numbers stay ints."""
        value = self.setting_value
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        return value

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Write the value; Home Assistant has range-checked it, the library checks the step."""
        await self.async_write_setting(int(value) if float(value).is_integer() else value)


class EufyLiveZoomNumber(EufyPushAvailability, EufyDeviceEntity, RestoreNumber):
    """The picture zoom of a camera's live view; HA state, restored."""

    _attr_translation_key = LIVE_ZOOM_KEY
    _attr_native_min_value = MIN_ZOOM
    _attr_native_step = LIVE_ZOOM_STEP
    _attr_native_unit_of_measurement = "×"
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: StationCoordinator, device_sn: str) -> None:
        super().__init__(coordinator, device_sn, LIVE_ZOOM_KEY)
        self._serial = device_sn

    @property
    @override
    def available(self) -> bool:
        """Available while the camera is and the library would send a zoom now
        (``Station.zoom_refusal`` is None); a camera it cannot address has none."""
        if not super().available:
            return False
        try:
            return self.coordinator.station.zoom_refusal(self._serial) is None
        except UnsupportedError:
            return False

    @property
    @override
    def native_max_value(self) -> float:
        """The model's largest zoom, as the library takes it."""
        return self.coordinator.station.max_zoom(self._serial)

    @property
    @override
    def native_value(self) -> float | None:
        """The zoom the running view shows, or the next view opens at."""
        streams = runtime.streaming(self.coordinator.config_entry)
        return None if streams is None else streams.live_zoom(self._serial)

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the last zoom (no wake), and follow the manager's zoom changes.

        The zoom comes from the number's stored data, which a state written while the
        entity was unavailable keeps; the state is read only when no zoom was stored.
        """
        await super().async_added_to_hass()
        streams = runtime.streaming(self.coordinator.config_entry)
        data = await self.async_get_last_number_data()
        zoom = data.native_value if data is not None else None
        if zoom is None and (last := await self.async_get_last_state()) is not None:
            try:
                zoom = float(last.state)
            except ValueError:
                pass
        if streams is not None and zoom is not None and MIN_ZOOM <= zoom <= self.native_max_value:
            streams.async_restore_live_zoom(self._serial, zoom)
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                detections.zoom_signal(self.coordinator.config_entry.entry_id, self._serial),
                self._async_on_zoom,
            )
        )

    @callback
    def _async_on_zoom(self) -> None:
        """The zoom changed, or a live view opened or closed (``Station.zoom_refusal``)."""
        self.async_write_ha_state()

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Store the zoom; with a view running, zoom the camera first.

        A zoom the camera does not take keeps the previous value and raises a
        translated error; Home Assistant has range-checked ``value``.
        """
        await ptz.async_set_live_zoom(self.coordinator, self._serial, value, self.name)


class EufyChimeVolumeNumber(chimes.EufyChimeEntity, NumberEntity):
    """A doorbell's chime volume: a slider over the chime's range, step 1."""

    _attr_native_step = 1.0
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: StationCoordinator, spec: chimes.ChimeSpec) -> None:
        super().__init__(coordinator, spec, CHIME_VOLUME_KEY)
        self._attr_native_min_value = float(spec.volume_min)
        self._attr_native_max_value = float(spec.volume_max)

    @property
    @override
    def native_value(self) -> int | None:
        """The stored volume; None before the doorbell reports its list."""
        chime = self.shown
        return None if chime is None else chime.volume

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Write the volume; Home Assistant has range-checked it. A volume off the step is
        refused, nothing sent."""
        if not float(value).is_integer():
            raise errors.setting_value_invalid(self._write_target())
        volume = int(value)
        await self.async_write_chime(
            lambda station, doorbell, chime: station.async_set_chime_volume(doorbell, chime, volume)
        )
