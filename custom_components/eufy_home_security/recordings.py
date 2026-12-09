"""Each HomeBase recording as an MP4 in the event history, beside its detection's still.

With the ``event_videos`` option on and the event history kept, every recording a
HomeBase holds for a paired camera is downloaded off the station's disk once it has
finished and stored by ``history.EventHistory.async_save_clip``:

- **Never wakes a camera.** The station plays the clip off its own disk
  (``Station.async_download_recording``) on an extra session from the live-stream
  budget, one download per station at a time. A standalone camera keeps no
  recordings on a station, so it has no sync.
- **When.** One pass per station once after setup, again a clip length plus the
  library's settle time after each detection push of that station that names its
  recording (coalesced), and every 15 minutes as a catch-up. A pass that saw a
  recording still running comes back once it has settled. A detection whose push names
  no recording (a HomeBase 2's) is copied as soon as the library has matched its
  recording and that has settled (``recording_match.py``), on the same task, after a
  running pass.
- **Only upcoming.** The option syncs recordings that start after it was switched on:
  the first setup with it on marks that moment in the Store (``since``), and no pass
  lists before it. A setup with the option off drops the mark, so switching it on
  again marks a new moment. Older recordings are fetched one by one on request
  (``station_recordings.py``).
- **What.** A pass lists the station's recordings since the newest one stored (with a
  margin, so one left unsettled or failed is listed again), keeps the settled rows
  not stored yet, and downloads them oldest first, one at a time. It lists one
  host-local day per request (the library's days), oldest first, the whole day (rows
  before the pass's start dropped here), and stores a day's rows before asking the
  next, so each request stays within ``LIST_TIMEOUT_SECONDS`` on a slow station and a
  pass that stops resumes at the last day it finished or the day it stopped on.
- **Names.** A recording whose detection's still was written takes that still's stamp
  and kind (the history notes them per camera and ``record_id``), so a browser pairs
  the two by name; any other is named by the recording's start, kind ``event``. A
  recording whose video codec changes midway is downloaded whole, as sections
  (``on_section``), and stored as one MP4 per section: each later one named by the
  first name's moment plus its offset into the recording (``history.section_moments``).
- **Once.** Each stored recording is kept in a ``Store`` per entry under its station and
  ``record_id`` (:func:`record_key`; ids are per station) with its start and file name,
  pruned with the retention, so a restart downloads nothing again and a file the user
  deleted is not fetched back. A record whose start differs from the row's is another
  recording under a reused id: it does not count as stored. A download that fails or
  comes back incomplete keeps nothing and is tried again on a later pass, up to three
  attempts; one the library cuts at a video-codec change (``ended_early``) is cut there
  on every try, so it is given up at once. The Store's migration to minor 3 drops such
  give-ups of a minor-2 Store, and the sync lists once from the earliest of them
  (``relist``, moved on as a pass finishes each day), so they are copied in sections. A
  recording under the owner's cloud cipher that the library could not open
  (``EndToEndEncryptedError``: a key fetch still running, no usable key) or whose key
  fetch failed (``CommunicationError``) is tried again like any failure.
- **PIN-protected.** A recording end-to-end encrypted with the eufy app's Local Advanced
  Encryption (``PinProtectedKeyError``, refused by the library before anything is sent)
  is given up at once without the warning, counted apart, noted in the Store with its
  camera, and raises the camera's repair issue
  (``errors.raise_recordings_pin_protected_issue``). A later recording of that camera
  stored in the same setup withdraws it: the encryption is off again.
- **One path.** The sync and a fetch on request store through
  :meth:`StoredRecordings.async_store`: same names, same Store, and a second request
  for a recording being downloaded joins that download.

Serials, paths and record ids are never logged; counts and redacted serials are.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from eufy_home_security import (
    ClipWriter,
    EufySecurityError,
    HistoryRecord,
    IncompleteReason,
    MediaClip,
    PinProtectedKeyError,
    SectionCallback,
    SecurityEvent,
    Station,
    redact_serial,
)
from eufy_home_security.station import RECORDING_QUIET

from . import errors
from .const import (
    DOMAIN,
    RECORDING_DEFAULT_CLIP_SECONDS,
    RECORDING_DOWNLOAD_TIMEOUT_SECONDS,
    RECORDING_MAX_ATTEMPTS,
    RECORDING_SYNC_FIRST_DELAY_SECONDS,
    RECORDING_SYNC_INTERVAL_SECONDS,
)
from .history import ClipStoreError, EventHistory, IncompleteClipError, SavedClip

if TYPE_CHECKING:
    from .runtime import EufyConfigEntry

_LOGGER = logging.getLogger(__name__)

# The log wording of a clip the library reports not whole, by its reason.
_INCOMPLETE_WORDS: Final[dict[IncompleteReason | None, str]] = {
    IncompleteReason.MISSING_FRAMES: "incomplete: frames missing",
    IncompleteReason.NO_END_FRAME: "incomplete: the station never ended the download",
}

_STORE_VERSION: Final = 1
# 2: records keyed by station and record id (record_key), not by record id alone.
# 3: give-ups cut at a video-codec change dropped once, so the sync copies them in sections.
_STORE_MINOR_VERSION: Final = 3
# The kind of a recording whose detection's still is unknown.
_EVENT_KIND: Final = "event"
# Rows that started up to this long before the newest stored one are listed again.
_SINCE_MARGIN: Final = timedelta(minutes=30)
# The soonest a follow-up pass for a running recording is scheduled.
_MIN_FOLLOW_UP_SECONDS: Final = 5.0
# The camera setting that holds its recording length in seconds.
_CLIP_LENGTH_SETTING: Final = "video_clip_length"
# A HA-side cap on one listing or page, and on one day of the sync (the library asks one
# history query per day and page, 15 s each, an unanswered one once more). The library's
# wait for a pending live stop's receipt (20 s) and one page asked twice fit; a longer
# listing is cut: a sync pass ends and the next one starts at that day again, and a
# listing request fails with "The HomeBase did not answer".
LIST_TIMEOUT_SECONDS: Final = 60.0


def store_key(entry_id: str) -> str:
    """The storage key of one entry's stored recordings."""
    return f"{DOMAIN}.recordings.{entry_id}"


def record_key(station_sn: str, record_id: int) -> str:
    """The Store key of a station's recording: record ids are unique per station only."""
    return f"{station_sn}:{record_id}"


class _RecordStore(Store[dict[str, Any]]):
    """The stored-recordings document; minor 1 keyed records by record id alone, minor 2
    kept the give-ups cut at a video-codec change."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        super().__init__(
            hass, _STORE_VERSION, store_key(entry_id), minor_version=_STORE_MINOR_VERSION
        )

    async def _async_migrate_func(
        self, old_major_version: int, old_minor_version: int, old_data: Any
    ) -> dict[str, Any]:
        """Key each record by its noted station; a record that names none is dropped.
        From minor 2 and before, drop each give-up cut at a video-codec change (``cut``
        True, no ``file``) and note per station the earliest start dropped (``relist``):
        the library goes on past the change in sections, so the sync lists from there
        once and copies them within the retention. Other give-ups stay.

        A key that is already its station's :func:`record_key` stays: a release on
        minor 1 saves a minor-2 document back as it read it.
        """
        if old_major_version != _STORE_VERSION:
            raise NotImplementedError
        if not isinstance(old_data, Mapping):
            return {}
        data = dict(old_data)
        records = data.get("records")
        if old_minor_version < 2 and isinstance(records, Mapping):
            records = data["records"] = {
                record_key(station, record_id): record
                for key, record in records.items()
                if isinstance(record, Mapping)
                and isinstance(station := record.get("station"), str)
                and station
                and (record_id := _record_id(str(key), station)) is not None
            }
        if old_minor_version < 3 and isinstance(records, Mapping):
            cut = {
                key: record
                for key, record in records.items()
                if isinstance(record, Mapping)
                and record.get("cut") is True
                and record.get("file") is None
            }
            data["records"] = {key: record for key, record in records.items() if key not in cut}
            relist: dict[str, datetime] = {}
            for record in cut.values():
                station, started = record.get("station"), _parse(record.get("started"))
                if isinstance(station, str) and station and started is not None:
                    relist[station] = min(started, relist.get(station, started))
            if relist:
                data["relist"] = {station: at.isoformat() for station, at in relist.items()}
        return data


async def async_remove_store(hass: HomeAssistant, entry_id: str) -> None:
    """Delete one entry's stored-recordings document."""
    await _RecordStore(hass, entry_id).async_remove()


async def join[T](task: asyncio.Task[T], stopped: Exception) -> T:
    """``task``'s result, shielded from this waiter's cancellation.

    Raises ``stopped`` when ``task`` itself was cancelled (an unload) while this
    waiter was not, so a request waiting on it gets an answer.
    """
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
        raise stopped from None


@dataclass(frozen=True, slots=True)
class StoredFile:
    """Where a stored recording's MP4 was written: its camera folder and file name.

    ``folder`` is None for a record that names none; the camera's current folder is
    meant then. ``sections`` names the MP4s of a recording's later sections (a
    video-codec change) in the same folder, in order.
    """

    folder: str | None
    file: str
    sections: tuple[str, ...] = ()


class StoredRecordings:
    """One entry's record of the recordings stored in the history, and the one way in.

    Per :func:`record_key`: ``file`` (None: given up), ``folder``, ``station``,
    ``device`` and ``started``, and ``sections`` for a recording stored in sections (the
    later MP4s' names); a give-up for a cut at a video-codec change also notes ``cut``
    True (read by the Store's migration), one for the PIN-protected key
    ``pin_protected`` True and the camera. ``since`` is the event-videos mark: the sync
    lists nothing before it. ``relist`` (per station) is where the sync lists from once
    after the migration dropped give-ups cut at a video-codec change, moved on as a pass
    finishes each day.
    """

    def __init__(self, hass: HomeAssistant, entry: EufyConfigEntry, events: EventHistory) -> None:
        """Nothing is read until :meth:`async_load`."""
        self._hass = hass
        self._entry = entry
        self._history = events
        self._store: Store[dict[str, Any]] = _RecordStore(hass, entry.entry_id)
        self.records: dict[str, dict[str, Any]] = {}
        self._since: datetime | None = None
        self._relist: dict[str, datetime] = {}
        self._running: dict[str, asyncio.Task[SavedClip]] = {}

    @property
    def history(self) -> EventHistory:
        """The history the recordings are stored in."""
        return self._history

    @property
    def since(self) -> datetime | None:
        """The event-videos mark; None while unset."""
        return self._since

    async def async_load(self) -> None:
        """Read the Store once; flush it again when the entry unloads."""
        stored = await self._store.async_load()
        if isinstance(stored, Mapping):
            records = stored.get("records")
            if isinstance(records, Mapping):
                self.records = {
                    str(key): dict(value)
                    for key, value in records.items()
                    if isinstance(value, Mapping)
                }
            self._since = _parse(stored.get("since"))
            relist = stored.get("relist")
            if isinstance(relist, Mapping):
                self._relist = {
                    str(station): at
                    for station, value in relist.items()
                    if (at := _parse(value)) is not None
                }
        self._entry.async_on_unload(self._async_flush)

    def mark_since(self, moment: datetime) -> None:
        """Set the event-videos mark unless one is set."""
        if self._since is None:
            self._since = moment
            self.save()

    def clear_since(self) -> None:
        """Drop the event-videos mark."""
        if self._since is not None:
            self._since = None
            self.save()

    def relist_from(self, station_sn: str) -> datetime | None:
        """Where the station's sync lists from once (``relist``); None when it need not."""
        return self._relist.get(station_sn)

    def relisted(self, station_sn: str) -> None:
        """Drop the station's ``relist``: a pass listed every day since it."""
        if self._relist.pop(station_sn, None) is not None:
            self.save()

    def relist_reached(self, station_sn: str, moment: datetime) -> None:
        """Move the station's ``relist`` on to ``moment``: a pass listed every day up to
        it. A ``relist`` already later stays."""
        if (relist := self._relist.get(station_sn)) is not None and relist < moment:
            self._relist[station_sn] = moment
            self.save()

    def noted(
        self, station_sn: str, record_id: int, started: datetime | None
    ) -> dict[str, Any] | None:
        """The record of ``station_sn``'s recording ``record_id`` that started at
        ``started``; None when there is none or it notes another start (a reused id).
        ``started`` None matches on the key alone. Starts compare as the library parses
        the row, so both sides must come from the same parse of the station's time."""
        record = self.records.get(record_key(station_sn, record_id))
        if record is None or started is None:
            return record
        return record if _parse(record.get("started")) == started else None

    def stored_file(
        self,
        station_sn: str,
        record_id: int,
        started: datetime | None,
        device_sn: str | None = None,
    ) -> StoredFile | None:
        """Where the recording was stored (:meth:`noted`); None when it is not, was
        given up, or (with ``device_sn``) is noted for another camera."""
        record = self.noted(station_sn, record_id, started)
        file = record.get("file") if record is not None else None
        if record is None or not isinstance(file, str) or not file:
            return None
        noted = record.get("device")
        if device_sn is not None and noted is not None and noted != device_sn:
            return None
        folder = record.get("folder")
        sections = record.get("sections")
        return StoredFile(
            folder if isinstance(folder, str) and folder else None,
            file,
            tuple(name for name in sections if isinstance(name, str) and name)
            if isinstance(sections, list)
            else (),
        )

    def path_of(self, stored: StoredFile, device_sn: str) -> Path | None:
        """The MP4 of ``stored``, a recording of ``device_sn``.

        None when a stored name is not one plain name (a separator, ``.`` or ``..``):
        the Store is not trusted to stay inside the history folder.
        """
        folder = stored.folder or self._history.camera_folder(device_sn)
        if not (_plain(folder) and _plain(stored.file)):
            _LOGGER.debug("A stored recording names a path outside the history folder; skipped")
            return None
        return self._history.root / folder / stored.file

    def is_kept(self, path: Path) -> bool:
        """Whether ``path`` is a file that resolves inside the history folder. Blocking."""
        if not path.is_file():
            return False
        if path.resolve().is_relative_to(self._history.root.resolve()):
            return True
        _LOGGER.debug("A stored recording resolves outside the history folder; skipped")
        return False

    def give_up(
        self,
        record_id: int,
        station_sn: str,
        started: datetime,
        *,
        cut: bool = False,
        pin_protected_sn: str | None = None,
    ) -> None:
        """Note ``station_sn``'s recording ``record_id`` as never to be synced again;
        ``cut``: its download stops at a video-codec change; ``pin_protected_sn``: the
        camera whose recording is end-to-end encrypted with the PIN-protected key."""
        record: dict[str, Any] = {
            "file": None,
            "station": station_sn,
            "started": started.isoformat(),
        }
        if cut:
            record["cut"] = True
        if pin_protected_sn is not None:
            record["device"] = pin_protected_sn
            record["pin_protected"] = True
        self.records[record_key(station_sn, record_id)] = record
        self.save()

    def prune(self, stations: Collection[str]) -> None:
        """Forget stored recordings whose day the retention no longer keeps, and the
        ``relist`` of each station not among ``stations`` (the ones synced); move an
        older ``relist`` on to the oldest kept day."""
        if not self._history.enabled:
            return
        floor = dt_util.start_of_local_day(self._history.oldest_kept())
        before = len(self.records)
        self.records = {
            key: record
            for key, record in self.records.items()
            if (started := _parse(record.get("started"))) is not None and started >= floor
        }
        relist = {
            station: max(at, floor) for station, at in self._relist.items() if station in stations
        }
        if len(self.records) != before or relist != self._relist:
            self._relist = relist
            self.save()

    async def async_store(self, station: Station, row: HistoryRecord) -> SavedClip:
        """Download ``row``'s recording into the history and note it; joins a running one.

        Named after the still its detection wrote (stamp and kind), else after the
        recording's start, kind ``event``. Raises what the download and
        ``EventHistory.async_save_clip`` raise, ``TimeoutError`` past
        ``RECORDING_DOWNLOAD_TIMEOUT_SECONDS``, and ``ClipStoreError`` for a row
        without a start or a camera, or a download stopped by an unload. A cancelled
        waiter leaves the download running.
        """
        key = record_key(station.serial, row.record_id)
        task = self._running.get(key)
        if task is None:
            task = self._entry.async_create_background_task(
                self._hass, self._async_download(station, row), name=f"{DOMAIN} recording download"
            )
            self._running[key] = task
            task.add_done_callback(lambda done: self._finished(key, done))
        return await join(task, ClipStoreError("the download was stopped"))

    def _finished(self, key: str, task: asyncio.Task[SavedClip]) -> None:
        """Forget a finished download; its outcome went to whoever waited for it."""
        self._running.pop(key, None)
        if not task.cancelled():
            task.exception()

    async def _async_download(self, station: Station, row: HistoryRecord) -> SavedClip:
        started = row.started_at
        device_sn = row.device_sn
        if started is None or device_sn is None:
            raise ClipStoreError("the recording names no start or camera")
        named = self._history.still_name(device_sn, row.record_id)
        moment, kind = named if named is not None else (started, _EVENT_KIND)

        async def produce(write: ClipWriter, on_section: SectionCallback) -> MediaClip:
            return await station.async_download_recording(
                row, write, wait=True, on_section=on_section
            )

        async with asyncio.timeout(RECORDING_DOWNLOAD_TIMEOUT_SECONDS):
            saved = await self._history.async_save_clip(
                device_sn, produce, kind=kind, moment=moment, require_complete=True
            )
        record: dict[str, Any] = {
            "file": saved.path.name,
            "folder": saved.path.parent.name,
            "station": station.serial,
            "device": device_sn,
            "started": started.isoformat(),
        }
        if saved.sections:
            record["sections"] = [path.name for path in saved.sections]
        self.records[record_key(station.serial, row.record_id)] = record
        self.save()
        return saved

    def save(self) -> None:
        """Write the Store a second from now."""
        self._store.async_delay_save(self._data, 1)

    def _data(self) -> dict[str, Any]:
        data: dict[str, Any] = {"records": dict(self.records)}
        if self._since is not None:
            data["since"] = self._since.isoformat()
        if self._relist:
            data["relist"] = {station: at.isoformat() for station, at in self._relist.items()}
        return data

    async def _async_flush(self) -> None:
        await self._store.async_save(self._data())


@dataclass(slots=True)
class SyncStats:
    """One station's sync counters since setup, for diagnostics."""

    passes: int = 0
    stored: int = 0
    failed: int = 0
    given_up: int = 0
    # Given up for the PIN-protected key, apart from ``given_up``.
    pin_protected: int = 0
    # Video-codec changes in the recordings the sync stored: MP4s after a recording's first.
    codec_changes: int = 0
    last_pass: str | None = None
    last_error: str | None = None


@dataclass(slots=True)
class RecordingSync:
    """One HomeBase's sync: its pass task, timers and attempt counts."""

    station: Station
    stats: SyncStats = field(default_factory=SyncStats)
    task: asyncio.Task[None] | None = None
    again: bool = False
    cancel_soon: CALLBACK_TYPE | None = None
    soon_at: float | None = None
    # Per record id, failed attempts and the recording's start, until stored or given up.
    attempts: dict[int, tuple[int, datetime]] = field(default_factory=dict)
    # Where the last good listing leaves the next one to start; None before one.
    watermark: datetime | None = None
    # Per record id, settled rows a detection was matched to, copied after a running pass.
    matched: dict[int, HistoryRecord] = field(default_factory=dict)


class RecordingManager:
    """One entry's recording syncs, one per HomeBase, and the record of what is stored."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: EufyConfigEntry,
        stored: StoredRecordings,
        stations: Iterable[Station],
    ) -> None:
        """Syncs for every station that is not standalone; ``async_start`` starts them."""
        self._hass = hass
        self._entry = entry
        self._stored = stored
        self._history = stored.history
        self._syncs: dict[str, RecordingSync] = {
            station.serial: RecordingSync(station)
            for station in stations
            if not station.is_standalone
        }
        self._warned: set[str] = set()
        # Per camera, the start of its latest recording given up for the PIN-protected key.
        self._pin_started: dict[str, datetime] = {}
        self._stopped = False

    @property
    def station_serials(self) -> frozenset[str]:
        """The stations this entry syncs."""
        return frozenset(self._syncs)

    @property
    def busy(self) -> bool:
        """Whether any station's pass is running."""
        return any(sync.task is not None and not sync.task.done() for sync in self._syncs.values())

    def stats(self, station_sn: str) -> dict[str, Any] | None:
        """One station's sync counters and stored count; None for a station not synced."""
        sync = self._syncs.get(station_sn)
        if sync is None:
            return None
        return {
            "passes": sync.stats.passes,
            "stored": sync.stats.stored,
            "failed": sync.stats.failed,
            "given_up": sync.stats.given_up,
            "pin_protected": sync.stats.pin_protected,
            "codec_changes": sync.stats.codec_changes,
            "retrying": len(sync.attempts),
            "kept": sum(
                1
                for record in self._stored.records.values()
                if record.get("station") == station_sn and record.get("file")
            ),
            "last_pass": sync.stats.last_pass,
            "last_error": sync.stats.last_error,
        }

    def pin_protected_counts(self, station_sn: str) -> dict[str, int]:
        """Per camera serial, the station's recordings the Store notes as given up for
        the PIN-protected key."""
        counts: dict[str, int] = {}
        for record in self._stored.records.values():
            device = record.get("device")
            if (
                record.get("station") == station_sn
                and record.get("pin_protected") is True
                and isinstance(device, str)
            ):
                counts[device] = counts.get(device, 0) + 1
        return counts

    async def async_start(self) -> None:
        """Mark when the option came on, prune what is stored, arm each station's passes.

        The Store is loaded already (:meth:`StoredRecordings.async_load`).
        """
        self._stored.mark_since(dt_util.utcnow())
        self._stored.prune(self._syncs)
        self._entry.async_on_unload(self._async_stop)
        if not self._syncs:
            return
        self._entry.async_on_unload(
            async_track_time_interval(
                self._hass,
                self._async_tick,
                timedelta(seconds=RECORDING_SYNC_INTERVAL_SECONDS),
            )
        )
        for serial in self._syncs:
            self._async_schedule(serial, RECORDING_SYNC_FIRST_DELAY_SECONDS)
        _LOGGER.debug("Recording sync armed for %d HomeBase(s)", len(self._syncs))

    @callback
    def async_detection(self, station_sn: str, event: SecurityEvent) -> None:
        """A detection push of ``station_sn``: a pass once its recording should be done.

        The wait is the camera's clip length (its ``video_clip_length`` setting as last
        read, else a default) plus the library's settle time.
        """
        sync = self._syncs.get(station_sn)
        if sync is None:
            return
        if event.video_path is None and event.record_id is None:
            return
        self._async_schedule(
            station_sn, _clip_seconds(sync.station, event.device_sn) + RECORDING_QUIET
        )

    @callback
    def async_matched(self, station_sn: str, row: HistoryRecord) -> None:
        """Copy ``row``, the settled recording a detection was matched to
        (``recording_match.py``), now: on the station's sync task, after a running pass,
        through the same store, unless a pass or an earlier match stored it."""
        sync = self._syncs.get(station_sn)
        if sync is None or self._stopped or not row.record_id:
            return
        sync.matched[row.record_id] = row
        if sync.task is not None and not sync.task.done():
            return
        sync.task = self._entry.async_create_background_task(
            self._hass, self._async_passes(sync, full=False), name=f"{DOMAIN} recording sync"
        )

    @callback
    def _async_tick(self, _now: datetime) -> None:
        self._stored.prune(self._syncs)
        for serial in self._syncs:
            self._async_run(serial)

    @callback
    def _async_schedule(self, station_sn: str, delay: float) -> None:
        """One pass of ``station_sn`` in ``delay`` seconds; an earlier timer stands."""
        sync = self._syncs[station_sn]
        due = time.monotonic() + delay
        if self._stopped or (sync.soon_at is not None and sync.soon_at <= due):
            return
        if sync.cancel_soon is not None:
            sync.cancel_soon()

        @callback
        def _fire(_now: datetime) -> None:
            sync.cancel_soon = None
            sync.soon_at = None
            self._async_run(station_sn)

        sync.soon_at = due
        sync.cancel_soon = async_call_later(self._hass, delay, _fire)

    @callback
    def _async_run(self, station_sn: str) -> None:
        """Start a pass of ``station_sn``; with one running, one more follows it."""
        sync = self._syncs[station_sn]
        if self._stopped:
            return
        if sync.task is not None and not sync.task.done():
            sync.again = True
            return
        sync.task = self._entry.async_create_background_task(
            self._hass, self._async_passes(sync), name=f"{DOMAIN} recording sync"
        )

    async def _async_passes(self, sync: RecordingSync, *, full: bool = True) -> None:
        """A pass (``full``), then the matched rows, again while another pass was asked."""
        while True:
            if full:
                sync.again = False
                await self._async_pass(sync)
            await self._async_store_matched(sync)
            if not sync.again or self._stopped:
                return
            full = True

    async def _async_store_matched(self, sync: RecordingSync) -> None:
        """Store each matched row not stored yet, in the order matched."""
        while sync.matched and not self._stopped:
            row = sync.matched.pop(next(iter(sync.matched)))
            if self._stored.noted(sync.station.serial, row.record_id, row.started_at) is not None:
                continue
            _LOGGER.debug(
                "Recording sync of %s: storing the recording a detection was matched to",
                redact_serial(sync.station.serial),
            )
            await self._async_store(sync, row)

    async def _async_pass(self, sync: RecordingSync) -> None:
        """List the station's recordings one day at a time, oldest first, and store each
        settled one not stored yet before the next day is asked."""
        station = sync.station
        serial = redact_serial(station.serial)
        if not station.connected:
            _LOGGER.debug("Recording sync of %s: skipped, the HomeBase is not connected", serial)
            return
        sync.stats.passes += 1
        sync.stats.last_pass = dt_util.utcnow().isoformat(timespec="seconds")
        since = self._since(sync)
        running: list[HistoryRecord] = []
        days = _host_days(since)
        for day in days:
            back = (days[-1] - day).days + 1
            try:
                # One whole day (the station's own day, which a host zone behind the
                # station's starts before host midnight), bounded as a request's listing
                # is; a hung day ends the pass, the next pass starts at it again.
                async with asyncio.timeout(LIST_TIMEOUT_SECONDS):
                    rows = await station.async_list_recordings(days=back, until=day)
            except (EufySecurityError, TimeoutError) as err:
                sync.stats.last_error = type(err).__name__
                _LOGGER.debug(
                    "Recording sync of %s: listing %s failed (%s)",
                    serial,
                    day.isoformat(),
                    errors.failure_reason(err),
                )
                if running:
                    self._async_follow_up(station.serial, running)
                return
            now = dt_util.utcnow()
            wanted: list[HistoryRecord] = []
            held: list[HistoryRecord] = []
            for row in rows:
                if (
                    not row.record_id
                    or row.started_at is None
                    or row.started_at < since
                    or self._stored.noted(station.serial, row.record_id, row.started_at) is not None
                ):
                    continue
                if Station.recording_settled(row, now=now):
                    wanted.append(row)
                else:
                    held.append(row)
            wanted.sort(key=lambda row: row.started_at or now)
            _LOGGER.debug(
                "Recording sync of %s: %s listed %d, %d to store, %d still recording",
                serial,
                day.isoformat(),
                len(rows),
                len(wanted),
                len(held),
            )
            for row in wanted:
                if self._stopped:
                    return
                await self._async_store(sync, row)
            running.extend(held)
            # A stop after this day lists it again, not the days before it, unless a
            # recording listed so far still runs.
            if not running:
                reached = min(_host_day_start(day), now - _SINCE_MARGIN)
                sync.watermark = max(sync.watermark or since, reached)
                self._stored.relist_reached(station.serial, reached)
        sync.watermark = min(
            [
                dt_util.utcnow() - _SINCE_MARGIN,
                *(row.started_at for row in running if row.started_at),
            ]
        )
        self._stored.relisted(station.serial)
        if running:
            self._async_follow_up(station.serial, running)

    def _since(self, sync: RecordingSync) -> datetime:
        """Where a pass lists from, never before the oldest kept day or the option's mark.

        The later of the newest stored start (less a margin) and where the last good
        listing left off, moved back to any recording still owed a retry and to the
        station's ``relist``; the floor when neither is known.
        """
        floor = dt_util.start_of_local_day(self._history.oldest_kept())
        if (mark := self._stored.since) is not None:
            floor = max(floor, mark)
        marks = [
            started - _SINCE_MARGIN
            for record in self._stored.records.values()
            if record.get("station") == sync.station.serial
            and (started := _parse(record.get("started"))) is not None
        ]
        if sync.watermark is not None:
            marks.append(sync.watermark)
        if not marks:
            return floor
        since = max(marks)
        for _count, started in sync.attempts.values():
            since = min(since, started)
        if (relist := self._stored.relist_from(sync.station.serial)) is not None:
            since = min(since, relist)
        return max(since, floor)

    async def _async_store(self, sync: RecordingSync, row: HistoryRecord) -> None:
        """Download one recording into the history; count a failure toward giving up."""
        if row.started_at is None or row.device_sn is None:
            return
        try:
            saved = await self._stored.async_store(sync.station, row)
        except PinProtectedKeyError:
            self._pin_protected(sync, row.record_id, row.device_sn, row.started_at)
            return
        except (
            EufySecurityError,
            IncompleteClipError,
            ClipStoreError,
            OSError,
            TimeoutError,
        ) as err:
            self._failed(sync, row, err)
            return
        sync.attempts.pop(row.record_id, None)
        sync.stats.stored += 1
        sync.stats.codec_changes += len(saved.sections)
        self._warned.discard(row.device_sn)
        # A later recording of the camera stored: its encryption is off again.
        pinned = self._pin_started.get(row.device_sn)
        if pinned is not None and row.started_at > pinned:
            errors.delete_recordings_pin_protected_issue(self._hass, self._entry, row.device_sn)

    def _failed(self, sync: RecordingSync, row: HistoryRecord, err: BaseException) -> None:
        started = row.started_at or dt_util.utcnow()
        count = sync.attempts.get(row.record_id, (0, started))[0] + 1
        sync.stats.failed += 1
        sync.stats.last_error = type(err).__name__
        camera = redact_serial(row.device_sn)
        # A download cut at a video-codec change stops there again on every try.
        cut = isinstance(err, IncompleteClipError) and err.clip.ended_early
        if cut:
            reason = "cut at a video-codec change"
        elif isinstance(err, IncompleteClipError):
            reason = _INCOMPLETE_WORDS.get(err.clip.incomplete_reason, "incomplete")
        else:
            reason = errors.failure_reason(err)
        _LOGGER.debug(
            "Recording sync: a recording of %s not stored (%s), attempt %d of %d",
            camera,
            reason,
            count,
            RECORDING_MAX_ATTEMPTS,
        )
        if count < RECORDING_MAX_ATTEMPTS and not cut:
            sync.attempts[row.record_id] = (count, started)
            return
        sync.attempts.pop(row.record_id, None)
        sync.stats.given_up += 1
        self._stored.give_up(row.record_id, sync.station.serial, started, cut=cut)
        if row.device_sn is not None and row.device_sn not in self._warned:
            self._warned.add(row.device_sn)
            _LOGGER.warning(
                "A recording of %s could not be saved to the event history after %d %s "
                "(%s); it stays on the HomeBase",
                camera,
                count,
                "attempt" if count == 1 else "attempts",
                reason,
            )

    def _pin_protected(
        self, sync: RecordingSync, record_id: int, device_sn: str, started: datetime
    ) -> None:
        """Give up a recording under the PIN-protected key at once (no try can open it)
        and raise its camera's repair issue."""
        sync.attempts.pop(record_id, None)
        sync.stats.failed += 1
        sync.stats.pin_protected += 1
        sync.stats.last_error = PinProtectedKeyError.__name__
        self._stored.give_up(record_id, sync.station.serial, started, pin_protected_sn=device_sn)
        _LOGGER.debug(
            "Recording sync: a recording of %s is end-to-end encrypted with the PIN-protected"
            " key; given up",
            redact_serial(device_sn),
        )
        self._pin_started[device_sn] = max(started, self._pin_started.get(device_sn, started))
        errors.raise_recordings_pin_protected_issue(self._hass, self._entry, device_sn)

    @callback
    def _async_follow_up(self, station_sn: str, running: list[HistoryRecord]) -> None:
        """Pass again once the earliest-ending running recording has settled."""
        now = dt_util.utcnow()
        ends = [row.ended_at for row in running if row.ended_at is not None]
        delay = (
            min((end - now).total_seconds() for end in ends) + RECORDING_QUIET
            if ends
            else RECORDING_DEFAULT_CLIP_SECONDS + RECORDING_QUIET
        )
        self._async_schedule(station_sn, max(delay, _MIN_FOLLOW_UP_SECONDS))

    async def _async_stop(self) -> None:
        """Cancel every timer and pass."""
        self._stopped = True
        for sync in self._syncs.values():
            if sync.cancel_soon is not None:
                sync.cancel_soon()
                sync.cancel_soon = None
            if sync.task is not None and not sync.task.done():
                sync.task.cancel()


def _clip_seconds(station: Station, device_sn: str | None) -> float:
    """The camera's clip length in seconds from the cached state; a default when unknown."""
    state = station.state
    if state is None or device_sn is None:
        return RECORDING_DEFAULT_CLIP_SECONDS
    try:
        value = state.setting(_CLIP_LENGTH_SETTING, device_sn=device_sn)
    except EufySecurityError, ValueError:
        return RECORDING_DEFAULT_CLIP_SECONDS
    if isinstance(value, int | float) and not isinstance(value, bool) and 0 < value <= 600:
        return float(value)
    return RECORDING_DEFAULT_CLIP_SECONDS


def _host_days(since: datetime) -> list[date]:
    """The host-local days from ``since``'s through today, oldest first: the days the
    library lists by."""
    first, today = since.astimezone().date(), datetime.now().astimezone().date()
    return [first + timedelta(days=n) for n in range((today - first).days + 1)]


def _host_day_start(day: date) -> datetime:
    """The start of the host-local ``day``, aware."""
    return datetime(day.year, day.month, day.day).astimezone()


def _plain(name: str) -> bool:
    """Whether ``name`` is one path part: no separator, not ``.`` or ``..``, not empty."""
    return name not in {"", ".", ".."} and "/" not in name and "\\" not in name


def _record_id(key: str, station_sn: str) -> int | None:
    """The record id of a Store key: a bare id, or ``station_sn``'s :func:`record_key`."""
    head, sep, tail = key.rpartition(":")
    try:
        return int(tail if sep and head == station_sn else key)
    except ValueError:
        return None


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = dt_util.parse_datetime(value)
    except ValueError:
        return None
    return parsed if parsed is not None and parsed.tzinfo is not None else None
