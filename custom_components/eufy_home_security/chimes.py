"""A doorbell's MiniBase Chimes: per chime a ringtone, a volume and an on/off entity.

The library lists a doorbell's chimes (``Station.chimes_for``: the chimes the account owns,
each with its switch, ringtone and volume from the doorbell's stored list, None before the
doorbell reports it). Each chime's entities sit on the doorbell's device, keyed
``<doorbell serial>_<chime serial>_<key>`` and named by the chime's device name (its
product name when that is blank). They read their chime from the library at every state
write, so a ``StationStateChanged`` (a dump, a notify, a write) refreshes them through the
coordinator; a chime the doorbell no longer lists is unavailable. Which chimes exist
follows the account's device list: a difference from the chimes setup built reloads the
entry at **Refresh device list** (``button.py``), which builds them again, and setup
removes the rows of chimes no longer listed (:func:`chime_rows`,
:func:`chime_row_doorbell`).

A chime the library writes (``MiniBaseChime.writable``) gets a select, a number and a
switch, as config entities. One it does not write (a T8026 or T8028, written through its
repeater) gets two sensors and a binary sensor, diagnostic and disabled by default, as a
setting the library cannot write. No serial, MAC or owner id in a state or attribute.
Declared (eufy app), not tested on hardware.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, override

from homeassistant.const import EntityCategory, Platform
from homeassistant.core import callback

from eufy_home_security import (
    ChimeLimitError,
    CommandError,
    DeviceTimeoutError,
    EufySecurityError,
    MiniBaseChime,
    SettingSection,
    Station,
    UnsupportedConnInitError,
    UnsupportedError,
    entity_unique_id,
)
from eufy_home_security.devices import CHIME_TONES, product_name
from eufy_home_security.devices.model_settings import CHIME_SETTING

from . import errors
from .const import CHIME_ENABLED_KEY, CHIME_TONE_KEY, CHIME_VOLUME_KEY
from .coordinator import StationCoordinator
from .entity import EufyDeviceEntity

# The platform of each chime entity, writable and read-only.
_WRITABLE_PLATFORMS: Final = {
    CHIME_TONE_KEY: Platform.SELECT,
    CHIME_VOLUME_KEY: Platform.NUMBER,
    CHIME_ENABLED_KEY: Platform.SWITCH,
}
_READ_ONLY_PLATFORMS: Final = {
    CHIME_TONE_KEY: Platform.SENSOR,
    CHIME_VOLUME_KEY: Platform.SENSOR,
    CHIME_ENABLED_KEY: Platform.BINARY_SENSOR,
}


# The keys of a chime's entities, in display order.
CHIME_KEYS: Final = tuple(_WRITABLE_PLATFORMS)


@dataclass(frozen=True, slots=True)
class ChimeSpec:
    """One chime of one doorbell, as listed when the entry was set up. Its repr shows
    neither serial nor name."""

    device_sn: str | None = field(repr=False)
    """The doorbell as a paired device's serial; None is the station itself."""
    doorbell_sn: str = field(repr=False)
    chime_sn: str = field(repr=False)
    name: str = field(repr=False)
    """The chime's device name; its product name when that is blank."""
    writable: bool
    volume_min: int
    volume_max: int

    def platform(self, key: str) -> Platform:
        """The platform of this chime's entity ``key``."""
        return (_WRITABLE_PLATFORMS if self.writable else _READ_ONLY_PLATFORMS)[key]

    def unique_id(self, key: str) -> str:
        """``<doorbell serial>_<chime serial>_<key>``."""
        return f"{self.doorbell_sn}_{entity_unique_id(self.chime_sn, key)}"


def chime_specs(station: Station) -> list[ChimeSpec]:
    """Every chime of the station's doorbells (the station itself and each paired device
    with a serial, the devices ``settings.setting_specs`` builds for), in the library's
    order."""
    specs: list[ChimeSpec] = []
    targets: list[str | None] = [None]
    targets.extend(sub.device_sn for sub in station.sub_devices if sub.device_sn)
    for device_sn in targets:
        doorbell_sn = device_sn or station.serial
        specs.extend(
            ChimeSpec(
                device_sn=device_sn,
                doorbell_sn=doorbell_sn,
                chime_sn=chime.chime_sn,
                name=chime.name or _product_label(chime),
                writable=chime.writable,
                volume_min=chime.volume_min,
                volume_max=chime.volume_max,
            )
            for chime in station.chimes_for(doorbell_sn)
        )
    return specs


def account_chimes(stations: Iterable[Station]) -> frozenset[ChimeSpec]:
    """Every chime of the stations' doorbells, as the entities are built from."""
    return frozenset(spec for station in stations for spec in chime_specs(station))


def _product_label(chime: MiniBaseChime) -> str:
    """The chime's product name (``MiniBase Chime``), else its product code."""
    return product_name(chime.chime_sn, chime.product_code) or chime.product_code


def chime_section(station: Station, device_sn: str | None) -> SettingSection | None:
    """The section of the doorbell's chime list (``device_sn`` None: the station itself);
    None for a device without one."""
    return next(
        (s.section_info for s in station.settings_for(device_sn) if s.key == CHIME_SETTING), None
    )


def chime_rows(station: Station) -> set[tuple[Platform, str]]:
    """The ``(platform, unique id)`` of every chime entity the station's setup builds."""
    return {
        (spec.platform(key), spec.unique_id(key))
        for spec in chime_specs(station)
        for key in CHIME_KEYS
    }


def chime_row_doorbell(unique_id: str) -> str | None:
    """The doorbell serial of a chime entity's unique id (``<doorbell>_<chime>_<key>``: a
    chime serial of upper-case letters and digits, never a setting key's lower case, and a
    chime key); None for any other unique id."""
    doorbell_sn, _, rest = unique_id.partition("_")
    chime_sn, _, key = rest.partition("_")
    if key in _WRITABLE_PLATFORMS and chime_sn.isalnum() and chime_sn.isupper():
        return doorbell_sn
    return None


def tone_option(tone: int) -> str:
    """The option (and state translation key) of ringtone ``tone``."""
    return f"tone_{tone}"


# Option -> ringtone, in the library's order.
TONE_OPTIONS: Final[Mapping[str, int]] = MappingProxyType(
    {tone_option(tone): tone for tone in CHIME_TONES}
)


class EufyChimeEntity(EufyDeviceEntity):
    """One value of a doorbell's chime: read from ``Station.chimes_for``, written through
    the library's chime calls."""

    def __init__(self, coordinator: StationCoordinator, spec: ChimeSpec, key: str) -> None:
        super().__init__(coordinator, spec.device_sn, key)
        self._chime_spec = spec
        self._attr_unique_id = spec.unique_id(key)
        self._attr_translation_key = key
        self._attr_translation_placeholders = {"chime": spec.name}
        self._attr_entity_category = (
            EntityCategory.CONFIG if spec.writable else EntityCategory.DIAGNOSTIC
        )
        # A value the library cannot write stays one click away, as such a setting does.
        self._attr_entity_registry_enabled_default = spec.writable
        # Set by a write that timed out: unknown until the next state arrives.
        self._unsettled = False

    @property
    def chime(self) -> MiniBaseChime | None:
        """The chime as the library lists it now; None once the doorbell does not list it."""
        spec = self._chime_spec
        try:
            chimes = self.coordinator.station.chimes_for(spec.doorbell_sn)
        except UnsupportedError:
            return None
        return next((chime for chime in chimes if chime.chime_sn == spec.chime_sn), None)

    @property
    def shown(self) -> MiniBaseChime | None:
        """The chime whose values the entity shows; None while a timed-out write is open."""
        return None if self._unsettled else self.chime

    @property
    @override
    def available(self) -> bool:
        """Unavailable, besides the device's own reasons, while the doorbell does not list
        the chime."""
        return super().available and self.chime is not None

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """A new state settles a timed-out write."""
        self._unsettled = False
        super()._handle_coordinator_update()

    async def async_write_chime(
        self, write: Callable[[Station, str, str], Awaitable[MiniBaseChime]]
    ) -> None:
        """Run one chime write (``write(station, doorbell_sn, chime_sn)``); the state the
        library holds after it reaches the entity with its ``StationStateChanged``.

        As a setting write: a value the library refuses (``ValueError``) is a validation
        error; the station's answer and an undeliverable write raise a translated error
        naming this entity, which keeps its value; a timed-out write shows unknown until the
        next state. Switching on past the doorbell's limit (``ChimeLimitError``) is a
        validation error carrying the limit. A station whose handshake reply the library does
        not read (``UnsupportedConnInitError``) raises the connection-unsupported error. Any
        other ``UnsupportedError`` is a programming error and propagates. Nothing names a
        serial.
        """
        coordinator = self.coordinator
        station = coordinator.station
        spec = self._chime_spec
        target = self._write_target()
        try:
            await write(station, spec.doorbell_sn, spec.chime_sn)
        except ValueError as err:
            raise errors.setting_value_invalid(target) from err
        except ChimeLimitError as err:
            raise errors.chime_limit(target, err.limit) from err
        except CommandError as err:
            # Before UnsupportedError: a -108 receipt is both.
            raise errors.setting_write_failed(
                err,
                target,
                station_name=errors.station_display_name(coordinator),
                station_target=errors.station_named_target(coordinator, spec.device_sn, target),
                on_demand=station.connects_on_demand,
            ) from err
        except UnsupportedConnInitError as err:
            # Before UnsupportedError: the station's handshake reply, not the write.
            raise errors.station_connection_unsupported(coordinator) from err
        except UnsupportedError:
            raise
        except DeviceTimeoutError as err:
            self._unsettled = True
            self.async_write_ha_state()
            raise errors.setting_write_unconfirmed(target) from err
        except EufySecurityError as err:
            raise errors.setting_write_failed(
                err,
                target,
                station_name=errors.station_display_name(coordinator),
                on_demand=station.connects_on_demand,
            ) from err
        # The library's StationStateChanged after the write brings the new list.
        self._unsettled = False
        self.async_write_ha_state()

    def _write_target(self) -> str:
        """How a failed write names this entity: its translated name, never a serial."""
        name = self.name
        return name if isinstance(name, str) else self._chime_spec.name
