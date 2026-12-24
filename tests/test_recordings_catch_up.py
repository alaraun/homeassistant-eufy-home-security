"""The recordings sync loses no recording: passes over a simulated station with its own
time zone, clock and slow copies, after outages, restarts and copies made outside a pass."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast
from zoneinfo import ZoneInfo

import pytest
from conftest import SYNTHETIC, add_entry
from eufy_home_security import DeviceTimeoutError, HistoryRecord, Station
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_home_security import recordings
from custom_components.eufy_home_security.history import EventHistory, SavedClip

HOME: Final = "Europe/Tallinn"
AHEAD: Final = ZoneInfo("Asia/Tokyo")
BEHIND: Final = ZoneInfo("America/New_York")
# Noon in Home Assistant's zone, no clock change near.
START: Final = datetime(2026, 6, 10, 9, 0, tzinfo=UTC)
CATCH_UP: Final = timedelta(minutes=15)


class Sim:
    """One station with a recording every 20 minutes, and the sync over it.

    The listing follows the library's rule: ``days`` counts back from today in ``zone`` at
    each call, and each day asked is the station's own day of that date.
    """

    def __init__(
        self, hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory
    ) -> None:
        """A station that names no zone, started at ``START`` with a week kept."""
        self.hass, self.entry, self.freezer = hass, entry, freezer
        self.zone: tzinfo | None = None
        self.serial = SYNTHETIC.station_sn
        self.connected = True
        self.copy_time = timedelta(0)
        # How long after its start a recording is listed.
        self.listed_late = timedelta(0)
        self.fails: set[int] = set()
        self.copied: list[int] = []
        self.asked: list[date] = []

    @property
    def now(self) -> datetime:
        """The simulated time."""
        return dt_util.utcnow()

    def row(self, number: int) -> HistoryRecord:
        """The recording ``number``, 20 minutes after the one before, 10 s long."""
        at = int((START + timedelta(minutes=20 * number)).timestamp())
        return HistoryRecord.from_row(
            {
                "record_id": number,
                "device_sn": SYNTHETIC.camera_sn,
                "start_time": at,
                "end_time": at + 10,
                "storage_path": f"/zx/hdd_data0/Camera00/{number}.zxvideo",
            }
        )

    def made(self, before: datetime) -> list[int]:
        """Every recording that started before ``before`` since the option came on."""
        return list(range(1, int((before - START) / timedelta(minutes=20)) + 1))

    async def async_device_zone(self) -> tzinfo | None:
        """The zone the station names."""
        return self.zone

    async def async_list_recordings(
        self, *, days: int, until: date, zone: tzinfo
    ) -> list[HistoryRecord]:
        """The rows of the station's days from ``days`` back through ``until``."""
        self.asked.append(until)
        today = dt_util.now(zone).date()
        first, last = today - timedelta(days=days - 1), min(today, until)
        own = self.zone or dt_util.get_default_time_zone()
        rows = [self.row(number) for number in self.made(self.now - self.listed_late)]
        return [
            row
            for row in reversed(rows)
            if row.started_at is not None and first <= row.started_at.astimezone(own).date() <= last
        ]

    async def load(self) -> None:
        """Start Home Assistant: read the Store, no pass yet."""
        week = lambda: dt_util.now().date() - timedelta(days=6)
        kept = cast(EventHistory, SimpleNamespace(enabled=True, oldest_kept=week))
        self.stored = recordings.StoredRecordings(self.hass, cast(Any, self.entry), kept)
        self.stored.async_store = self._async_store  # type: ignore[method-assign]
        await self.stored.async_load()
        self.stored.mark_since(START)
        station = cast(Station, self)
        self.manager = recordings.RecordingManager(
            self.hass, cast(Any, self.entry), self.stored, [station]
        )

    is_standalone = False

    async def _async_store(self, station: Station, row: HistoryRecord) -> SavedClip:
        """Copy ``row``, which takes ``copy_time``."""
        self.freezer.tick(self.copy_time)
        if row.record_id in self.fails:
            raise DeviceTimeoutError("no answer")
        assert row.started_at is not None
        self.copied.append(row.record_id)
        self.stored.records[recordings.record_key(self.serial, row.record_id)] = {
            "file": f"{row.record_id}.mp4",
            "station": self.serial,
            "device": row.device_sn,
            "started": row.started_at.isoformat(),
        }
        self.stored.save()
        return SavedClip(Path(f"{row.record_id}.mp4"), cast(Any, None))

    async def copy(self) -> None:
        """One pass."""
        await self.manager._async_pass(self.manager._syncs[self.serial])

    async def run(self, span: timedelta) -> None:
        """A pass every 15 minutes for ``span``."""
        end = self.now + span
        while self.now < end:
            await self.copy()
            self.freezer.tick(CATCH_UP)

    async def stop(self) -> None:
        """Stop Home Assistant: the Store is written."""
        await self.manager._async_stop()
        await self.stored._async_flush()

    async def restart(self, down: timedelta = timedelta(0)) -> None:
        """Stop, stay down for ``down``, start."""
        await self.stop()
        self.freezer.tick(down)
        await self.load()

    async def settle(self) -> list[int]:
        """Two more quick passes; returns every recording that has to be copied by then."""
        self.copy_time = timedelta(0)
        made = self.made(self.now)
        self.freezer.tick(CATCH_UP)
        await self.copy()
        self.freezer.tick(CATCH_UP)
        await self.copy()
        return made


@pytest.fixture
async def sim(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_storage: dict[str, Any]
) -> AsyncIterator[Sim]:
    """The simulated station at ``START``, Home Assistant in ``HOME``."""
    await hass.config.async_set_time_zone(HOME)
    freezer.move_to(START)
    running = Sim(hass, add_entry(hass), freezer)
    await running.load()
    yield running
    await running.stop()


def assert_all_copied(sim: Sim, made: list[int]) -> None:
    """Every recording in ``made`` is copied, none twice."""
    assert sorted(set(made) - set(sim.copied)) == []
    assert len(sim.copied) == len(set(sim.copied))


@pytest.mark.parametrize("zone", [AHEAD, BEHIND, ZoneInfo(HOME), None], ids=str)
async def test_nothing_is_lost_whatever_the_stations_zone(sim: Sim, zone: tzinfo | None) -> None:
    """Two days of passes, one of them without Home Assistant, by the station's days."""
    sim.zone = zone
    await sim.run(timedelta(hours=30))
    await sim.restart(timedelta(hours=20))
    await sim.run(timedelta(hours=30))

    assert_all_copied(sim, await sim.settle())


async def test_a_pass_that_runs_past_midnight_lists_its_remaining_days(sim: Sim) -> None:
    """The library counts ``days`` back from its own today at each call."""
    await sim.copy()
    sim.freezer.move_to(START + timedelta(days=3, hours=11, minutes=50))
    before = dt_util.now().date()
    sim.copy_time = timedelta(minutes=1)
    await sim.copy()
    assert dt_util.now().date() > before

    assert_all_copied(sim, await sim.settle())


async def test_recordings_made_while_the_last_day_is_copied_are_listed_next(sim: Sim) -> None:
    """The mark is where the pass began, not where its last copy ended."""
    await sim.copy()
    sim.freezer.tick(timedelta(hours=9, minutes=5))
    day = dt_util.now().date()
    sim.copy_time = timedelta(minutes=3)
    await sim.copy()
    assert dt_util.now().date() == day
    assert sim.made(sim.now)[-1] > sim.copied[-1] + 2

    assert_all_copied(sim, await sim.settle())


async def test_a_recording_made_between_two_listings_of_a_pass_is_listed_next(sim: Sim) -> None:
    """A pass that stops after listing a day again starts no later than it began, although
    the day it stopped on is a later one."""
    await sim.copy()
    sim.freezer.move_to(START + timedelta(hours=11, minutes=50))
    sim.copy_time = timedelta(minutes=2)
    listing = sim.async_list_recordings
    today = dt_util.now().date()

    async def stops_after_midnight(**kwargs: Any) -> list[HistoryRecord]:
        rows = await listing(**kwargs)
        if dt_util.now().date() > today:
            raise DeviceTimeoutError("no answer")
        return rows

    sim.async_list_recordings = stops_after_midnight  # type: ignore[method-assign]
    await sim.copy()
    sim.async_list_recordings = listing  # type: ignore[method-assign]
    assert dt_util.now().date() > today

    assert_all_copied(sim, await sim.settle())


@pytest.mark.parametrize("restarted", [False, True], ids=["running", "restarted"])
async def test_a_copy_made_outside_a_pass_skips_no_backlog(sim: Sim, restarted: bool) -> None:
    """A match or a fetch on request stores today's newest recording before the catch-up."""
    await sim.run(timedelta(hours=1))
    outage = timedelta(hours=50)
    if restarted:
        await sim.restart(outage)
    else:
        sim.freezer.tick(outage)
    newest = sim.row(sim.made(sim.now - timedelta(minutes=5))[-1])
    await sim.stored.async_store(cast(Station, sim), newest)

    assert_all_copied(sim, await sim.settle())


@pytest.mark.parametrize(
    ("before", "after"),
    [(None, AHEAD), (AHEAD, BEHIND), (BEHIND, None)],
    ids=["becomes-known", "changes", "becomes-unknown"],
)
async def test_a_changed_zone_lists_the_kept_days_again_once(
    sim: Sim, before: tzinfo | None, after: tzinfo | None
) -> None:
    """What the old days skipped is copied, then a pass lists from its mark again."""
    sim.zone = before
    await sim.run(timedelta(days=3))
    sim.zone = after
    sim.asked.clear()
    await sim.copy()
    assert len(sim.asked) >= 3

    sim.asked.clear()
    made = await sim.settle()

    assert len(sim.asked) <= 4
    assert_all_copied(sim, made)


async def test_a_zone_unknown_until_now_recovers_what_was_lost(sim: Sim) -> None:
    """While the station names no zone its new day is listed late, by Home Assistant's days
    from a mark already past it; the kept days listed by its own zone bring those back."""
    own = AHEAD
    listing = sim.async_list_recordings

    async def by_own_days(**kwargs: Any) -> list[HistoryRecord]:
        named, sim.zone = sim.zone, own
        try:
            return await listing(**kwargs)
        finally:
            sim.zone = named

    sim.async_list_recordings = by_own_days  # type: ignore[method-assign]
    await sim.run(timedelta(days=2))
    assert set(sim.made(sim.now - timedelta(hours=12))) - set(sim.copied)

    sim.zone = own

    assert_all_copied(sim, await sim.settle())


async def test_a_failed_copy_is_tried_again_after_a_restart(sim: Sim) -> None:
    """The attempts are not in the Store; the mark waits for the recording."""
    await sim.copy()
    sim.freezer.tick(timedelta(hours=5, minutes=5))
    sim.fails = {4}
    await sim.copy()
    assert 4 not in sim.copied
    assert max(sim.copied) > 10
    await sim.restart()
    sim.fails = set()

    assert_all_copied(sim, await sim.settle())


async def test_a_failed_copy_outside_a_pass_is_tried_again(sim: Sim) -> None:
    """A matched recording that could not be copied is listed again, although the mark is
    past it."""
    await sim.run(timedelta(hours=2))
    late = sim.row(3)
    sim.stored.records.pop(recordings.record_key(sim.serial, 3))
    sim.copied.remove(3)
    sim.fails = {3}
    sync = sim.manager._syncs[sim.serial]
    await sim.manager._async_store(sync, late)
    sim.fails = set()

    await sim.copy()

    assert 3 in sim.copied


async def test_a_recording_the_station_lists_late_is_copied(sim: Sim) -> None:
    """A pass lists again what started up to the margin before the last one."""
    sim.listed_late = timedelta(minutes=29)
    await sim.run(timedelta(hours=6))
    made = sim.made(sim.now - timedelta(hours=1))

    assert_all_copied(sim, made)


async def test_a_long_outage_lists_the_kept_days_only(sim: Sim) -> None:
    """The mark is older than the retention: the pass starts at the oldest kept day."""
    await sim.copy()
    sim.freezer.tick(timedelta(days=20, minutes=5))
    sim.asked.clear()

    await sim.copy()

    today = dt_util.now().date()
    assert sim.asked == [today - timedelta(days=back) for back in range(6, -1, -1)]
    oldest = sim.row(sim.copied[0]).started_at
    assert oldest is not None
    assert oldest >= dt_util.start_of_local_day(today - timedelta(days=6))


async def test_a_pass_that_stops_leaves_its_mark_at_the_stations_midnight(sim: Sim) -> None:
    """The mark after a finished day is that day's start in the station's zone."""
    sim.zone = AHEAD
    sim.freezer.tick(timedelta(days=2))
    listing = sim.async_list_recordings
    stopped_at = dt_util.now(AHEAD).date()

    async def stops_today(**kwargs: Any) -> list[HistoryRecord]:
        if kwargs["until"] == stopped_at:
            raise DeviceTimeoutError("no answer")
        return await listing(**kwargs)

    sim.async_list_recordings = stops_today  # type: ignore[method-assign]
    await sim.copy()

    day = stopped_at - timedelta(days=1)
    assert sim.stored.listed_to(sim.serial, AHEAD) == datetime(
        day.year, day.month, day.day, tzinfo=AHEAD
    ).astimezone(UTC)


async def test_a_pass_that_copied_nothing_saves_its_mark(
    sim: Sim, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop of Home Assistant writes only a pending save, so each new mark asks for one."""
    saves: list[None] = []
    monkeypatch.setattr(sim.stored, "save", lambda: saves.append(None))

    await sim.copy()

    assert sim.copied == []
    assert saves


async def test_a_store_without_a_mark_lists_every_kept_day_once(
    sim: Sim, hass_storage: dict[str, Any]
) -> None:
    """The first pass after the update copies what an earlier version skipped; a restart
    after it lists from the mark."""
    sim.freezer.tick(timedelta(days=3, minutes=5))
    newest = sim.made(sim.now)[-1]
    await sim.stored.async_store(cast(Station, sim), sim.row(newest))
    await sim.stop()
    data = hass_storage[recordings.store_key(sim.entry.entry_id)]["data"]
    assert "listed" not in data
    await sim.load()

    await sim.copy()

    assert_all_copied(sim, sim.made(sim.now))
    assert len(sim.asked) == 4
    await sim.restart()
    sim.asked.clear()
    await sim.copy()
    assert sim.asked == [dt_util.now().date()]


@pytest.mark.parametrize(
    "listed",
    [
        [],
        {SYNTHETIC.station_sn: "2026-06-13T09:00:00+00:00"},
        {SYNTHETIC.station_sn: {"to": "no time", "zone": HOME}},
        {SYNTHETIC.station_sn: {"to": "2026-06-13T09:00:00+00:00"}},
    ],
    ids=["no-mapping", "no-mark", "no-time", "no-zone"],
)
async def test_an_unreadable_mark_lists_every_kept_day(
    sim: Sim, hass_storage: dict[str, Any], listed: Any
) -> None:
    """A mark the Store does not give whole is none."""
    await sim.stop()
    hass_storage[recordings.store_key(sim.entry.entry_id)]["data"]["listed"] = listed
    sim.freezer.tick(timedelta(days=3, minutes=5))
    await sim.load()

    await sim.copy()

    assert_all_copied(sim, sim.made(sim.now))


async def test_a_stop_between_two_copies_leaves_the_mark(sim: Sim) -> None:
    """The recordings a stopped pass did not reach are copied after the restart."""
    await sim.copy()
    sim.freezer.tick(timedelta(hours=3, minutes=5))
    store = sim.stored.async_store

    async def stops(station: Station, row: HistoryRecord) -> SavedClip:
        sim.manager._stopped = True
        return await store(station, row)

    sim.stored.async_store = stops  # type: ignore[method-assign]
    await sim.copy()
    assert sim.copied == [1]
    await sim.restart()

    assert_all_copied(sim, await sim.settle())


async def test_a_recording_that_runs_longer_than_the_margin_is_copied(
    sim: Sim, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mark after a whole pass waits for a recording of the same day still running."""
    listed = Sim.row

    def runs_an_hour(self: Sim, number: int) -> HistoryRecord:
        row = listed(self, number)
        started = row.started_at
        assert started is not None
        if number != 1 or self.now >= started + timedelta(hours=1):
            return row
        return replace(row, end_time=None)

    monkeypatch.setattr(Sim, "row", runs_an_hour)
    await sim.run(timedelta(minutes=70))
    assert 1 not in sim.copied

    assert_all_copied(sim, await sim.settle())


async def test_a_recording_that_never_ends_holds_the_mark_no_longer_than_a_day(
    sim: Sim, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row the station left without an end does not make every pass list from its day."""
    listed = Sim.row
    monkeypatch.setattr(
        Sim,
        "row",
        lambda self, number: (
            replace(listed(self, number), end_time=None) if number == 1 else listed(self, number)
        ),
    )
    await sim.run(timedelta(days=2))
    sim.asked.clear()

    await sim.copy()

    assert len(sim.asked) <= 2


async def test_a_recording_that_ends_within_a_day_is_copied(
    sim: Sim, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recording without an end is waited for until a day after its start."""
    listed = Sim.row

    def ends_late(self: Sim, number: int) -> HistoryRecord:
        row = listed(self, number)
        started = row.started_at
        assert started is not None
        if number != 1 or self.now >= started + timedelta(hours=23):
            return row
        return replace(row, end_time=None)

    monkeypatch.setattr(Sim, "row", ends_late)
    await sim.run(timedelta(hours=22))
    assert 1 not in sim.copied
    await sim.run(timedelta(hours=2))

    assert_all_copied(sim, await sim.settle())
