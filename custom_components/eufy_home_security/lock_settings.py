"""Smart-lock settings the library does not list as settings.

The T8520 settings file has no read or write path for auto-lock and the other lock
settings. The same lock's cloud snapshot does carry those parameters: 6500-6506 and
6600-6606, the ids the eufy security client names for auto-lock, its timer and
schedule, one-touch locking, sound, scramble passcode, wrong-try protection and
the lock notifications. The library has no command that writes them (its lock
protocol notes leave settings commands uncovered), so these entities only read.

Values come from the station state the library already builds (the dump, else the
cloud copy) or, for a lock no station serves, from ``CloudDevice.cloud_params``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from eufy_home_security import CloudDevice, StationState, SubDeviceState


class LockSettingKind(StrEnum):
    """How a lock setting's reported text is shown."""

    BOOL = "bool"
    NUMBER = "number"
    TEXT = "text"
    SOUND = "sound"


@dataclass(frozen=True, slots=True)
class LockSetting:
    """One readable lock setting."""

    key: str
    param: int
    kind: LockSettingKind
    name: str


# Param ids: eufy security client CommandType, and the T8520 cloud snapshot.
LOCK_SETTINGS: Final[tuple[LockSetting, ...]] = (
    LockSetting("auto_lock", 6500, LockSettingKind.BOOL, "Auto-lock"),
    LockSetting("auto_lock_schedule", 6501, LockSettingKind.BOOL, "Auto-lock schedule"),
    LockSetting("one_touch_locking", 6502, LockSettingKind.BOOL, "One-touch locking"),
    LockSetting("wrong_try_protection", 6503, LockSettingKind.BOOL, "Wrong-try protection"),
    LockSetting("scramble_passcode", 6504, LockSettingKind.BOOL, "Scramble passcode"),
    LockSetting("lock_sound", 6505, LockSettingKind.SOUND, "Sound"),
    LockSetting("lock_notification", 6506, LockSettingKind.BOOL, "Lock notification"),
    LockSetting("auto_lock_timer", 6600, LockSettingKind.NUMBER, "Auto-lock timer"),
    LockSetting("auto_lock_schedule_start", 6601, LockSettingKind.TEXT, "Auto-lock schedule start"),
    LockSetting("auto_lock_schedule_end", 6602, LockSettingKind.TEXT, "Auto-lock schedule end"),
    LockSetting("wrong_try_attempts", 6603, LockSettingKind.NUMBER, "Wrong-try attempts"),
    LockSetting("wrong_try_lockdown", 6604, LockSettingKind.NUMBER, "Wrong-try lockdown"),
    LockSetting("notification_unlocked", 6605, LockSettingKind.BOOL, "Unlocked notification"),
    LockSetting("notification_locked", 6606, LockSettingKind.BOOL, "Locked notification"),
)

LOCK_SETTINGS_BY_KEY: Final[Mapping[str, LockSetting]] = MappingProxyType(
    {setting.key: setting for setting in LOCK_SETTINGS}
)

SOUND_LABELS: Final[Mapping[str, str]] = MappingProxyType(
    {"0": "Off", "1": "Low", "2": "Medium", "3": "High"}
)

_TRUE: Final = frozenset({"1", "true", "on"})
_FALSE: Final = frozenset({"0", "false", "off"})


def reported_params(
    state: StationState | None,
    device_sn: str,
    station_sn: str,
    listed: CloudDevice | None,
) -> Mapping[int, str]:
    """The lock's last reported parameters: the station dump, else the cloud copy."""
    values: dict[int, str] = {}
    if listed is not None:
        values.update({param.param_id: param.value for param in listed.cloud_params})
    if state is None:
        return values
    block: Mapping[int, str | None] | None
    if device_sn == station_sn:
        block = state.setting_params
    else:
        device: SubDeviceState | None = next(
            (item for item in state.devices.values() if item.serial == device_sn), None
        )
        block = None if device is None else device.params
    if block is not None:
        values.update({key: value for key, value in block.items() if value is not None})
    return values


def read_bool(raw: str | None) -> bool | None:
    """A reported on/off value; None when missing or not an on/off code."""
    if raw is None:
        return None
    text = raw.strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return None


def read_number(raw: str | None) -> int | None:
    """A reported whole number; None when missing or not an integer."""
    if raw is None:
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


def read_text(raw: str | None) -> str | None:
    """A reported text value; None when missing or blank."""
    if raw is None:
        return None
    text = raw.strip()
    return text or None


def read_sound(raw: str | None) -> str | None:
    """The sound level label; None when missing or not a known level."""
    text = read_text(raw)
    if text is None:
        return None
    return SOUND_LABELS.get(text)
