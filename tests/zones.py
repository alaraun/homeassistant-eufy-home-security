"""Home Assistant's time zone and the host's, set alike or apart for a test."""

from __future__ import annotations

import os
import time
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from typing import Final

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

# Home Assistant's hour and the host's (days after Home Assistant's date, hour) before,
# between and after the two midnights, Home Assistant ahead of the host and behind it.
ZONE_CELLS: Final = [
    (21, (0, 19)),
    (1, (-1, 22)),
    (4, (0, 1)),
    (17, (0, 22)),
    (21, (1, 2)),
    (2, (0, 7)),
]
ZONE_IDS: Final = [
    "ha_ahead_before_both",
    "ha_ahead_between",
    "ha_ahead_after_both",
    "ha_behind_before_both",
    "ha_behind_between",
    "ha_behind_after_both",
]


def _set_host_zone(posix: str | None) -> None:
    if posix is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = posix
    time.tzset()


@pytest.fixture
async def one_zone(hass: HomeAssistant) -> AsyncIterator[None]:
    """Home Assistant's zone and the host's are one (eight hours behind UTC), so both
    are on the same date whatever the runner's zone; restored after."""
    saved = os.environ.get("TZ")
    await hass.config.async_set_time_zone("Etc/GMT+8")
    _set_host_zone("HOST+8")
    yield
    _set_host_zone(saved)


def offset_text(offset: timedelta) -> str:
    """``offset`` as a row's ``time_zone`` (``+HHMM``)."""
    minutes = int(offset.total_seconds()) // 60
    sign = "-" if minutes < 0 else "+"
    return f"{sign}{abs(minutes) // 60:02d}{abs(minutes) % 60:02d}"


async def place_zones(
    hass: HomeAssistant, ha_hour: int, host: tuple[int, int]
) -> tuple[date, date, timedelta]:
    """Zones that put the real now at ``ha_hour`` in Home Assistant's zone (a whole-hour
    ``Etc`` zone, so somewhere in that hour) and at ``host`` (days after Home Assistant's
    date, hour; at half past exactly) in the host's (a POSIX ``TZ``). For a test under
    ``one_zone``, which restores the host's zone.

    Returns Home Assistant's and the host's dates and Home Assistant's UTC offset.
    """
    now = datetime.now(UTC).replace(microsecond=0)
    hours = (ha_hour - now.hour) % 24
    hours = hours - 24 if hours > 14 else hours
    await hass.config.async_set_time_zone(
        "Etc/GMT" if hours == 0 else f"Etc/GMT{'-' if hours > 0 else '+'}{abs(hours)}"
    )
    ha_day = (now + timedelta(hours=hours)).date()
    host_day = ha_day + timedelta(days=host[0])
    # The host's wall time read as UTC, less now in UTC: the host zone's offset.
    wall = datetime(host_day.year, host_day.month, host_day.day, host[1], 30, tzinfo=UTC)
    east = int((wall - now).total_seconds())
    # POSIX counts the offset west of UTC: a zone ahead of UTC carries a minus sign.
    sign, size = "-" if east > 0 else "+", abs(east)
    _set_host_zone(f"HOST{sign}{size // 3600}:{size // 60 % 60:02d}:{size % 60:02d}")
    assert dt_util.now().date() == ha_day
    assert datetime.now().astimezone().date() == host_day
    return ha_day, host_day, timedelta(hours=hours)
