"""A HomeBase's own recordings of a camera, listed and fetched on request, for the card.

Four websocket commands and one view, registered once per Home Assistant instance:

- ``eufy_home_security/recordings`` ``{entity_id, days?, limit?, before?, day?}`` lists
  the camera's recordings on the station's disk, newest first: start, end, length, size,
  whether it has settled, the kind of its detection's still when known, whether it is
  stored (``saved``) and the media id of its MP4 once stored as one file (none for one
  stored in sections: only the station plays it whole), and a signed URL of its
  thumbnail. ``days`` is the window back from Home Assistant's today (default the
  entry's history days, 1-30). Each row carries the library's ``ref``, the key every
  later request names it by. With ``limit`` or ``before`` the answer is one page of
  ``Station.async_list_recordings_page``: up to ``limit`` rows (default 10) after the
  cursor ``before``, ``PAGE_DAYS`` days asked at most. ``more`` and ``next`` (the
  library's opaque cursor) say whether and where the next page starts (a full page says
  ``more``; the next one may be empty); a cursor the library did not issue for this
  camera is ``invalid_format``. ``day`` (``YYYY-MM-DD``) pages only that day's
  recordings: the window reaches back to it (up to ``MAX_LIST_DAYS`` back from Home
  Assistant's today; an older day lists nothing and asks nothing), and a later day than
  Home Assistant's today is that today. Every listing and page counts its days in Home
  Assistant's time zone, whatever the host's. Without ``limit``, ``before`` or ``day``,
  the whole window in one answer (``more`` False). A listing or page is reused for
  ``LIST_CACHE_SECONDS`` per camera, arguments and Home Assistant's time zone, and
  identical queries in flight share one. A standalone camera keeps no recordings on a
  station: ``supported`` False, nothing is queried.
- ``eufy_home_security/recordings/days`` ``{entity_id, month}`` answers the days of one
  month (``YYYY-MM``, up to Home Assistant's today) that hold history on the camera's
  station, as ``YYYY-MM-DD`` (``Station.async_list_history_dates``, one query). The
  query is station-wide: a day can hold only another device's or a sensor's history, and
  rows without video count. Reused for ``LIST_CACHE_SECONDS`` per station and range; a
  month after today asks nothing. A standalone camera: ``supported`` False, nothing is
  queried.
- ``eufy_home_security/recordings/fetch`` ``{entity_id, ref}`` stores one recording in
  the event history exactly as the event-videos sync does
  (``recordings.StoredRecordings``: same name, same Store, so the sync never fetches it
  again and the retention covers it) and returns its ``media_content_id`` and a signed
  ``url`` from the media source, playable by a ``<video>``, and ``parts``, the number of
  MP4s it is stored as (more than one past a video-codec change; those are the first
  one's). A stored one whose file still exists returns without a download. The station
  plays it off its disk: no camera is woken. A ``ref`` no fresh listing holds is looked
  up on the station (``Station.async_history_record_by_ref``).
- ``eufy_home_security/recordings/play`` ``{entity_id, ref}`` (a subscription) plays one
  settled recording straight to a viewer as fMP4 HLS made in memory and saves nothing
  (``recording_plays.RecordingPlays``): an empty result, then the playlist URL as an
  event, then one event ends the play.
- ``/api/eufy_home_security/recording_thumb/<entity id>/<ref>`` serves a
  recording's still off the station's disk as ``image/jpeg``, behind Home Assistant's
  auth (the listing hands out signed paths), kept in a small in-memory LRU; 404 for a
  still that is obfuscated or absent.

A request needs read permission on the camera, ``fetch`` (it writes files) control;
without it the answer is ``unauthorized`` (403 from the view), whatever the entity is.

Errors carry a code: ``not_found``, ``not_settled``, ``unavailable``, ``busy`` (the
station's session budget is spent), ``account_rejected`` (the station refuses this eufy
account, -104; the message is the sharing hint), ``codec_change`` (a download the
library cut where the recording's video codec changes; with the sections asked for, it
goes on there instead, one MP4 per section, ``history.py``),
``pin_protected`` (end-to-end encrypted with the eufy app's Local Advanced Encryption,
which the library refuses before anything is sent; the message names the remedy) and
``failed``. A download and a play answer a library error alike (:func:`transfer_error`).
Serials, paths, record ids and refs are never logged.
"""

from __future__ import annotations

import asyncio
import calendar
import logging
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, tzinfo
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import probatio as vol
from aiohttp import hdrs, web
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.http import KEY_HASS_USER
from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.media_player.browse_media import async_process_play_media_url
from homeassistant.components.media_source import Unresolvable, async_resolve_media
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.http import KEY_HASS, HomeAssistantView
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from eufy_home_security import (
    AccountRejectedError,
    EndToEndEncryptedError,
    EufySecurityError,
    HistoryRecord,
    LiveStreamLimitError,
    PinProtectedKeyError,
    RecordingCursorError,
    RecordingRefError,
    RecordNotFoundError,
    Station,
    entity_unique_id,
    redact_serial,
)

from . import detections, errors, history
from .camera_target import check_entity_access
from .const import (
    CAMERA_KEY,
    CONF_EVENT_HISTORY_DAYS,
    DEFAULT_EVENT_HISTORY_DAYS,
    DOMAIN,
)
from .history import ClipStoreError, IncompleteClipError
from .recordings import LIST_TIMEOUT_SECONDS, StoredFile, join

if TYPE_CHECKING:
    from .recording_plays import RecordingPlays
    from .recordings import StoredRecordings
    from .runtime import EufyConfigEntry

_LOGGER = logging.getLogger(__name__)

WS_LIST: Final = f"{DOMAIN}/recordings"
WS_DAYS: Final = f"{DOMAIN}/recordings/days"
WS_FETCH: Final = f"{DOMAIN}/recordings/fetch"
WS_PLAY: Final = f"{DOMAIN}/recordings/play"
THUMB_URL: Final = "/api/" + DOMAIN + "/recording_thumb/{entity_id}/{ref}"
THUMB_VIEW_NAME: Final = f"api:{DOMAIN}:recording_thumb"
# How long a listing or page is reused per camera and arguments.
LIST_CACHE_SECONDS: Final = 60.0
# The day counts a listing takes; the default is the entry's history days within these.
MIN_LIST_DAYS: Final = 1
MAX_LIST_DAYS: Final = 30
# Rows per page of a paged listing: the default and the bounds of ``limit``.
PAGE_LIMIT: Final = 10
MIN_PAGE_LIMIT: Final = 1
MAX_PAGE_LIMIT: Final = 50
# The days one page asks at most (one station query each).
PAGE_DAYS: Final = 7
# The listed rows' record ids remembered by ref, for the stored-file check of a fetch.
REF_IDS_ITEMS: Final = 1000
# How long a thumbnail's signed path is valid.
THUMB_SIGN_SECONDS: Final = 3600
# The thumbnail LRU: at most this many stills, and none larger than this.
THUMB_CACHE_ITEMS: Final = 50
THUMB_CACHE_MAX_BYTES: Final = 200 * 1024
# How long a browser may keep a thumbnail: a recording's still does not change.
THUMB_MAX_AGE_SECONDS: Final = 3600

ERR_NOT_FOUND: Final = "not_found"
ERR_NOT_SETTLED: Final = "not_settled"
ERR_UNAVAILABLE: Final = "unavailable"
ERR_BUSY: Final = "busy"
ERR_FAILED: Final = "failed"
ERR_ACCOUNT_REJECTED: Final = "account_rejected"
ERR_CODEC_CHANGE: Final = "codec_change"
_CODEC_CHANGE_MESSAGE: Final = (
    "This recording changes video format partway through, so it cannot be saved; play it"
    " in the eufy app"
)

ERR_PIN_PROTECTED: Final = "pin_protected"
# Shown by the card for a fetch; its play wording is the card's own (PLAY_ERRORS).
PIN_PROTECTED_MESSAGE: Final = (
    "This recording is protected by the eufy app's Local Advanced Encryption, so it cannot be"
    " played or saved here; play it in the eufy app. Turn the encryption off there (Settings >"
    " Security > Media Content Encryption) for new recordings to play here"
)

E2E_KEY_MESSAGE: Final = (
    "The recording is end-to-end encrypted and its key from eufy could not be used; try again later"
)

_REGISTERED: HassKey[bool] = HassKey(f"{DOMAIN}_station_recordings")


def _clock() -> float:
    """The clock the listing cache ages by."""
    return time.monotonic()


# A listing's arguments: camera serial, days, limit, cursor, day (all None: the whole window).
type _ListArgs = tuple[str, int, int | None, str | None, date | None]
# A cached listing: its arguments and the name of the zone its days were counted in.
type _ListKey = tuple[str, int, int | None, str | None, date | None, str]


@dataclass(frozen=True, slots=True)
class Page:
    """One page of a camera's recordings, newest first; ``next`` is the library's cursor
    of the page after it."""

    rows: list[HistoryRecord]
    more: bool
    next: str | None


class RecordingError(Exception):
    """A request that cannot be served; ``code`` is the websocket error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(slots=True)
class RequestStats:
    """The entry's listing, fetch and thumbnail counters since setup, for diagnostics."""

    list_calls: int = 0
    list_queries: int = 0
    list_failed: int = 0
    fetch_calls: int = 0
    fetch_downloads: int = 0
    fetch_failed: int = 0
    # Video-codec changes in the recordings a fetch stored: MP4s after a recording's first.
    fetch_codec_changes: int = 0
    thumb_calls: int = 0
    thumb_fetches: int = 0


@dataclass(frozen=True, slots=True)
class _Camera:
    """A camera entity of this integration, resolved to its entry, station and serial."""

    entity_id: str
    entry: EufyConfigEntry
    station: Station
    device_sn: str
    recordings: StationRecordings


class StationRecordings:
    """One entry's listings and fetches of its cameras' recordings on their stations."""

    def __init__(
        self, hass: HomeAssistant, stored: StoredRecordings, plays: RecordingPlays
    ) -> None:
        """``stored`` is the record of what the history holds, shared with the sync;
        ``plays`` runs the entry's recording plays."""
        self._hass = hass
        self._stored = stored
        self.plays = plays
        self._listings: dict[_ListKey, tuple[float, Page]] = {}
        self._listing: dict[_ListKey, asyncio.Task[Page]] = {}
        # Per (station serial, first day, last day): when asked and the days with history.
        self._days: dict[tuple[str, date, date], tuple[float, list[date]]] = {}
        self._thumbs: OrderedDict[tuple[str, str], bytes] = OrderedDict()
        # Per (camera, ref): the row's record id and start, so a stored file is found
        # while the station is silent.
        self._ref_ids: OrderedDict[tuple[str, str], tuple[int, datetime | None]] = OrderedDict()
        self.stats = RequestStats()

    def diagnostics(self) -> dict[str, Any]:
        """The counters and the cache sizes; no serial, path or record id."""
        return {
            **asdict(self.stats),
            "cached_listings": len(self._listings),
            "cached_thumbs": len(self._thumbs),
            "cached_refs": len(self._ref_ids),
            "plays": self.plays.diagnostics(),
        }

    async def async_list(self, camera: _Camera, days: int) -> list[HistoryRecord]:
        """The camera's recordings over ``days``, newest first."""
        page = await self._async_listing((camera.device_sn, days, None, None, None), camera)
        return page.rows

    async def async_page(
        self,
        camera: _Camera,
        *,
        days: int,
        limit: int,
        before: str | None,
        day: date | None = None,
    ) -> Page:
        """Up to ``limit`` of the camera's recordings after the library cursor ``before``.

        One ``Station.async_list_recordings_page`` call within the window of ``days``,
        asking ``PAGE_DAYS`` days at most; with ``day`` the page starts at that day.
        """
        return await self._async_listing((camera.device_sn, days, limit, before, day), camera)

    async def _async_listing(self, args: _ListArgs, camera: _Camera) -> Page:
        """The listing ``args`` name, in Home Assistant's zone; cached and coalesced per
        zone, so a zone change lists again."""
        zone = dt_util.get_default_time_zone()
        key: _ListKey = (*args, str(zone))
        cached = self._listings.get(key)
        if cached is not None and _clock() - cached[0] < LIST_CACHE_SECONDS:
            return cached[1]
        task = self._listing.get(key)
        if task is None:
            task = camera.entry.async_create_background_task(
                self._hass, self._async_query(key, zone, camera), name=f"{DOMAIN} recordings list"
            )
            self._listing[key] = task
            task.add_done_callback(lambda _done: self._listing.pop(key, None))
        return await join(task, RecordingError(ERR_UNAVAILABLE, "The listing was stopped"))

    async def _async_query(self, key: _ListKey, zone: tzinfo, camera: _Camera) -> Page:
        _sn, days, limit, before, day, _zone = key
        station = camera.station
        if not station.connected:
            raise RecordingError(ERR_UNAVAILABLE, "The HomeBase is not connected")
        self.stats.list_queries += 1
        try:
            async with asyncio.timeout(LIST_TIMEOUT_SECONDS):
                if limit is None:
                    rows = await station.async_list_recordings(
                        camera.device_sn, days=days, until=day, zone=zone
                    )
                    page = Page(list(rows), False, None)
                else:
                    found = await station.async_list_recordings_page(
                        camera.device_sn,
                        days=days,
                        limit=limit,
                        cursor=before,
                        until=day,
                        page_days=PAGE_DAYS,
                        zone=zone,
                    )
                    page = Page(list(found.rows), found.next_cursor is not None, found.next_cursor)
        except RecordingCursorError as err:
            # Before EufySecurityError, which it is; raised before anything is sent.
            raise RecordingError(
                websocket_api.ERR_INVALID_FORMAT, "The cursor names no page of this camera"
            ) from err
        except AccountRejectedError as err:
            self.stats.list_failed += 1
            raise _account_refused(camera) from err
        except (EufySecurityError, TimeoutError) as err:
            self.stats.list_failed += 1
            _LOGGER.debug(
                "Recordings of %s: listing failed (%s)",
                redact_serial(camera.device_sn),
                type(err).__name__,
            )
            raise RecordingError(ERR_UNAVAILABLE, "The HomeBase did not answer") from err
        now = _clock()
        for old in [k for k, (at, _) in self._listings.items() if now - at >= LIST_CACHE_SECONDS]:
            del self._listings[old]
        self._listings[key] = (now, page)
        # Oldest first, so a long listing evicts its oldest refs, not its newest.
        for row in reversed(page.rows):
            self._remember(camera, row)
        return page

    async def async_history_days(self, camera: _Camera, start: date, end: date) -> list[date]:
        """The days from ``start`` to ``end`` (both included) with any history on the
        camera's station, whichever device or sensor it is of; reused per station."""
        key = (camera.station.serial, start, end)
        cached = self._days.get(key)
        if cached is not None and _clock() - cached[0] < LIST_CACHE_SECONDS:
            return cached[1]
        if not camera.station.connected:
            raise RecordingError(ERR_UNAVAILABLE, "The HomeBase is not connected")
        try:
            async with asyncio.timeout(LIST_TIMEOUT_SECONDS):
                days = await camera.station.async_list_history_dates(start, end)
        except AccountRejectedError as err:
            raise _account_refused(camera) from err
        except (EufySecurityError, TimeoutError) as err:
            _LOGGER.debug(
                "History days of %s: query failed (%s)",
                redact_serial(camera.station.serial),
                type(err).__name__,
            )
            raise RecordingError(ERR_UNAVAILABLE, "The HomeBase did not answer") from err
        now = _clock()
        for old in [k for k, (at, _) in self._days.items() if now - at >= LIST_CACHE_SECONDS]:
            del self._days[old]
        self._days[key] = (now, days)
        return days

    def _remember(self, camera: _Camera, row: HistoryRecord) -> None:
        """Note ``row``'s record id and start under its ref, the oldest dropped past
        ``REF_IDS_ITEMS``."""
        if row.ref is None:
            return
        key = (camera.device_sn, row.ref)
        self._ref_ids[key] = (row.record_id, row.started_at)
        self._ref_ids.move_to_end(key)
        while len(self._ref_ids) > REF_IDS_ITEMS:
            self._ref_ids.popitem(last=False)

    async def async_rows_json(
        self, camera: _Camera, rows: list[HistoryRecord]
    ) -> list[dict[str, Any]]:
        """The listing's rows as the websocket result carries them; ``saved`` reads a
        recording's first MP4 only (with that file deleted, a Save downloads it all again)."""
        now = dt_util.utcnow()
        stored = {
            row.record_id: found
            for row in rows
            if (found := self._stored_file(camera, row.record_id, row.started_at)) is not None
        }
        # A recording stored in sections plays whole from the station only.
        whole = {record_id for record_id, found in stored.items() if not found.sections}
        paths = {
            record_id: path
            for record_id, found in stored.items()
            if (path := self._stored.path_of(found, camera.device_sn)) is not None
        }
        existing = await self._hass.async_add_executor_job(
            _existing, self._stored, list(paths.values())
        )
        result: list[dict[str, Any]] = []
        for row in rows:
            named = self._stored.history.still_name(camera.device_sn, row.record_id)
            path = paths.get(row.record_id)
            kept = path is not None and path in existing
            result.append(
                {
                    "record_id": row.record_id,
                    "ref": row.ref,
                    "started_at": _iso(row.started_at),
                    "ended_at": _iso(row.ended_at),
                    "duration_s": row.duration_s,
                    "size_bytes": row.size_bytes,
                    "settled": Station.recording_settled(row, now=now),
                    "kind": named[1] if named is not None else None,
                    "saved": kept,
                    "media_content_id": (
                        history.media_content_id(self._hass, path)
                        if path is not None and kept and row.record_id in whole
                        else None
                    ),
                    "thumb_url": (
                        async_sign_path(
                            self._hass,
                            THUMB_URL.format(entity_id=camera.entity_id, ref=row.ref),
                            timedelta(seconds=THUMB_SIGN_SECONDS),
                        )
                        if row.thumb_path and row.ref
                        else None
                    ),
                }
            )
        return result

    async def async_row(self, camera: _Camera, ref: str) -> HistoryRecord:
        """The camera's recording ``ref``: from a fresh listing, else one lookup by ref.

        ``not_found`` for a ref the library did not issue for this camera
        (``RecordingRefError``) or a row the station no longer lists
        (``RecordNotFoundError``); neither is retried.
        """
        now = _clock()
        for (device_sn, *_args), (at, page) in self._listings.items():
            if device_sn != camera.device_sn or now - at >= LIST_CACHE_SECONDS:
                continue
            for row in page.rows:
                if row.ref == ref:
                    return row
        if not camera.station.connected:
            raise RecordingError(ERR_UNAVAILABLE, "The HomeBase is not connected")
        try:
            found = await camera.station.async_history_record_by_ref(
                ref, device_sn=camera.device_sn
            )
        except (RecordingRefError, RecordNotFoundError) as err:
            # Before EufySecurityError, which both are.
            raise RecordingError(ERR_NOT_FOUND, "No such recording of this camera") from err
        except AccountRejectedError as err:
            raise _account_refused(camera) from err
        except (EufySecurityError, TimeoutError) as err:
            raise RecordingError(ERR_UNAVAILABLE, "The HomeBase did not answer") from err
        # The library refuses a ref of another camera (RecordingRefError) for device_sn.
        if found.video_path is None:
            raise RecordingError(ERR_NOT_FOUND, "No such recording of this camera")
        self._remember(camera, found)
        return found

    async def async_fetch(self, camera: _Camera, ref: str) -> dict[str, Any]:
        """Store the recording in the history unless it is; its media id, a play URL and
        the number of MP4s it is stored as."""
        self.stats.fetch_calls += 1
        # A recording listed before and stored since plays without the station.
        if (noted := self._ref_ids.get((camera.device_sn, ref))) is not None and (
            kept := await self._kept(camera, *noted)
        ) is not None:
            return await self._async_playable(*kept)
        row = await self.async_row(camera, ref)
        if (kept := await self._kept(camera, row.record_id, row.started_at)) is not None:
            return await self._async_playable(*kept)
        if not Station.recording_settled(row):
            raise RecordingError(ERR_NOT_SETTLED, "The recording is still running")
        if not self._stored.history.enabled:
            raise RecordingError(ERR_FAILED, "Event history is off, so nothing can be saved")
        if not camera.station.connected:
            raise RecordingError(ERR_UNAVAILABLE, "The HomeBase is not connected")
        self.stats.fetch_downloads += 1
        try:
            saved = await self._stored.async_store(camera.station, row)
        # Before OSError: TimeoutError is one.
        except (EufySecurityError, TimeoutError) as err:
            self.stats.fetch_failed += 1
            _LOGGER.debug(
                "Recording of %s not downloaded (%s)",
                redact_serial(camera.device_sn),
                type(err).__name__,
            )
            raise transfer_error(camera, err) from err
        except (IncompleteClipError, ClipStoreError, OSError) as err:
            self.stats.fetch_failed += 1
            _LOGGER.debug(
                "Recording of %s not stored (%s)",
                redact_serial(camera.device_sn),
                type(err).__name__,
            )
            if isinstance(err, IncompleteClipError) and err.clip.ended_early:
                # Cut at the same change on every try: noted so the sync does not try it again.
                if row.started_at is not None:
                    self._stored.give_up(
                        row.record_id, camera.station.serial, row.started_at, cut=True
                    )
                raise RecordingError(ERR_CODEC_CHANGE, _CODEC_CHANGE_MESSAGE) from err
            raise RecordingError(ERR_FAILED, "The recording could not be saved") from err
        self.stats.fetch_codec_changes += len(saved.sections)
        return await self._async_playable(saved.path, 1 + len(saved.sections))

    async def async_playable_row(self, camera: _Camera, ref: str) -> HistoryRecord:
        """The recording ``ref`` when it can be played now: ``not_settled`` while it
        records, ``unavailable`` while the station is away."""
        row = await self.async_row(camera, ref)
        if not Station.recording_settled(row):
            raise RecordingError(ERR_NOT_SETTLED, "The recording is still running")
        if not camera.station.connected:
            raise RecordingError(ERR_UNAVAILABLE, "The HomeBase is not connected")
        return row

    def _stored_file(
        self, camera: _Camera, record_id: int, started: datetime | None
    ) -> StoredFile | None:
        return self._stored.stored_file(camera.station.serial, record_id, started, camera.device_sn)

    async def _kept(
        self, camera: _Camera, record_id: int, started: datetime | None
    ) -> tuple[Path, int] | None:
        """The history file the camera's recording was stored to, if it still exists,
        and the number of MP4s it was stored as."""
        if (stored := self._stored_file(camera, record_id, started)) is None:
            return None
        path = self._stored.path_of(stored, camera.device_sn)
        if path is None or not await self._hass.async_add_executor_job(self._stored.is_kept, path):
            return None
        return path, 1 + len(stored.sections)

    async def _async_playable(self, path: Path, parts: int) -> dict[str, Any]:
        content_id = history.media_content_id(self._hass, path)
        try:
            media = await async_resolve_media(self._hass, content_id, None)
        except Unresolvable as err:
            raise RecordingError(ERR_FAILED, "The media library cannot serve the file") from err
        return {
            "media_content_id": content_id,
            "url": async_process_play_media_url(self._hass, media.url, allow_relative_url=True),
            "parts": parts,
        }

    async def async_thumbnail(self, camera: _Camera, ref: str) -> bytes | None:
        """The recording's still as a JPEG; None when it has none or it is no image."""
        self.stats.thumb_calls += 1
        key = (camera.device_sn, ref)
        if (cached := self._thumbs.get(key)) is not None:
            self._thumbs.move_to_end(key)
            return cached
        row = await self.async_row(camera, ref)
        if not row.thumb_path:
            return None
        if not camera.station.connected:
            raise RecordingError(ERR_UNAVAILABLE, "The HomeBase is not connected")
        self.stats.thumb_fetches += 1
        try:
            still = await camera.station.async_fetch_still(row.thumb_path)
        except AccountRejectedError as err:
            raise _account_refused(camera) from err
        except (EufySecurityError, TimeoutError) as err:
            raise RecordingError(ERR_UNAVAILABLE, "The HomeBase did not send it") from err
        if not still.is_image:
            return None
        if len(still.data) <= THUMB_CACHE_MAX_BYTES:
            self._thumbs[key] = still.data
            while len(self._thumbs) > THUMB_CACHE_ITEMS:
                self._thumbs.popitem(last=False)
        return still.data


def transfer_error(camera: _Camera, err: EufySecurityError | TimeoutError) -> RecordingError:
    """The answer to a library error of a download or a play: ``busy`` past the session
    budget, ``account_rejected`` with the sharing hint, ``pin_protected`` with the remedy
    for a recording under the eufy app's Local Advanced Encryption, ``unavailable`` naming
    the key for an owner's cloud key the library could not use, else ``unavailable``."""
    if isinstance(err, LiveStreamLimitError):
        return RecordingError(ERR_BUSY, "Every session of the HomeBase is in use")
    if isinstance(err, PinProtectedKeyError):
        return RecordingError(ERR_PIN_PROTECTED, PIN_PROTECTED_MESSAGE)
    if isinstance(err, EndToEndEncryptedError):
        return RecordingError(ERR_UNAVAILABLE, E2E_KEY_MESSAGE)
    if isinstance(err, AccountRejectedError):
        return _account_refused(camera)
    return RecordingError(ERR_UNAVAILABLE, "The HomeBase did not play it")


def _account_refused(camera: _Camera) -> RecordingError:
    """The station refused this eufy account (-104): the sharing hint, by its HA name."""
    coordinator = camera.entry.runtime_data.coordinators.get(camera.station.serial)
    name = (
        errors.station_display_name(coordinator) if coordinator is not None else ""
    ) or "The HomeBase"
    return RecordingError(
        ERR_ACCOUNT_REJECTED,
        f"{name} does not accept this eufy account: check in the eufy app that it is shared"
        " with this account",
    )


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _existing(stored: StoredRecordings, paths: list[Path]) -> set[Path]:
    return {path for path in paths if stored.is_kept(path)}


def _camera(hass: HomeAssistant, entity_id: str) -> _Camera:
    """The camera entity ``entity_id`` of a loaded entry of this integration.

    Raises ``not_found`` for any other entity and ``unavailable`` while its entry is
    not loaded.
    """
    registered = er.async_get(hass).async_get(entity_id)
    if (
        registered is None
        or registered.platform != DOMAIN
        or registered.domain != CAMERA_DOMAIN
        or registered.config_entry_id is None
    ):
        raise RecordingError(ERR_NOT_FOUND, "Not a camera of this integration")
    entry = hass.config_entries.async_get_entry(registered.config_entry_id)
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        raise RecordingError(ERR_UNAVAILABLE, "The camera's account is not loaded")
    data = entry.runtime_data
    recordings = getattr(data, "station_recordings", None)
    if recordings is None:
        raise RecordingError(ERR_UNAVAILABLE, "The camera's account is not loaded")
    for coordinator in data.coordinators.values():
        station = coordinator.station
        for device_sn in detections.paired_device_kinds(station):
            if entity_unique_id(device_sn, CAMERA_KEY) == registered.unique_id:
                return _Camera(entity_id, entry, station, device_sn, recordings)
    raise RecordingError(ERR_NOT_FOUND, "Not a camera of this integration")


def _days_to(day: date, today: date) -> int | None:
    """The library's ``days`` reaching back from ``today`` (Home Assistant's) to ``day``,
    or None past ``MAX_LIST_DAYS`` (the card's bound)."""
    days = (today - day).days + 1
    return days if days <= MAX_LIST_DAYS else None


def _month(value: Any) -> date:
    """The first day of a ``YYYY-MM`` month."""
    try:
        return date.fromisoformat(f"{value}-01")
    except ValueError as err:
        raise vol.Invalid("expected a month as YYYY-MM") from err


def _default_days(entry: EufyConfigEntry) -> int:
    value = entry.options.get(CONF_EVENT_HISTORY_DAYS, DEFAULT_EVENT_HISTORY_DAYS)
    days = value if isinstance(value, int) and not isinstance(value, bool) else 1
    return min(max(days, MIN_LIST_DAYS), MAX_LIST_DAYS)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_LIST,
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional("days"): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_LIST_DAYS, max=MAX_LIST_DAYS)
        ),
        vol.Optional("limit"): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_PAGE_LIMIT, max=MAX_PAGE_LIMIT)
        ),
        vol.Optional("before"): vol.Any(None, cv.string),
        vol.Optional("day"): cv.date,
    }
)
@websocket_api.async_response
async def _ws_list(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """List a camera's recordings on its station: the whole window, or one page."""
    check_entity_access(connection.user, msg[ATTR_ENTITY_ID], POLICY_READ)
    try:
        camera = _camera(hass, msg[ATTR_ENTITY_ID])
        camera.recordings.stats.list_calls += 1
        if camera.station.is_standalone:
            connection.send_result(msg["id"], {"supported": False, "recordings": []})
            return
        days: int | None = msg.get("days") or _default_days(camera.entry)
        if (day := msg.get("day")) is not None:
            # A later day than Home Assistant's today (the card's) is that today
            today = dt_util.now().date()
            day = min(day, today)
            days = _days_to(day, today)
        if days is None:
            # A day outside the bound: nothing to list, the station is not asked
            page = Page([], False, None)
        elif "limit" in msg or "before" in msg or day is not None:
            page = await camera.recordings.async_page(
                camera,
                days=days,
                limit=msg.get("limit", PAGE_LIMIT),
                before=msg.get("before"),
                day=day,
            )
        else:
            page = Page(await camera.recordings.async_list(camera, days), False, None)
        result = await camera.recordings.async_rows_json(camera, page.rows)
    except RecordingError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(
        msg["id"],
        {
            "supported": True,
            "recordings": result,
            "more": page.more,
            "next": page.next,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_DAYS,
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required("month"): _month,
    }
)
@websocket_api.async_response
async def _ws_days(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The days of one month, up to today, with any history on the camera's station."""
    check_entity_access(connection.user, msg[ATTR_ENTITY_ID], POLICY_READ)
    try:
        camera = _camera(hass, msg[ATTR_ENTITY_ID])
        if camera.station.is_standalone:
            connection.send_result(msg["id"], {"supported": False, "days": []})
            return
        start: date = msg["month"]
        last = start.replace(day=calendar.monthrange(start.year, start.month)[1])
        end = min(last, dt_util.now().date())
        days = (
            await camera.recordings.async_history_days(camera, start, end) if start <= end else []
        )
    except RecordingError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(
        msg["id"], {"supported": True, "days": [day.isoformat() for day in days]}
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_FETCH,
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required("ref"): cv.string,
    }
)
@websocket_api.async_response
async def _ws_fetch(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Store one recording in the history; respond with its media id and play URL."""
    check_entity_access(connection.user, msg[ATTR_ENTITY_ID], POLICY_CONTROL)
    try:
        camera = _camera(hass, msg[ATTR_ENTITY_ID])
        if camera.station.is_standalone:
            raise RecordingError(ERR_NOT_FOUND, "A standalone camera keeps no recordings")
        result = await camera.recordings.async_fetch(camera, msg["ref"])
    except RecordingError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_PLAY,
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required("ref"): cv.string,
    }
)
@websocket_api.async_response
async def _ws_play(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Play one recording as HLS: its playlist URL comes as the first event, then one
    event ends the play (``recording_plays``)."""
    check_entity_access(connection.user, msg[ATTR_ENTITY_ID], POLICY_READ)
    msg_id: int = msg["id"]
    left = False

    @callback
    def viewer_left() -> None:
        nonlocal left
        left = True

    # Held from before the lookup, so a viewer that leaves during it is seen;
    # ``async_play`` replaces it.
    connection.subscriptions[msg_id] = viewer_left
    try:
        camera = _camera(hass, msg[ATTR_ENTITY_ID])
        if camera.station.is_standalone:
            raise RecordingError(ERR_NOT_FOUND, "A standalone camera keeps no recordings")
        row = await camera.recordings.async_playable_row(camera, msg["ref"])
        if left:
            return
        await camera.recordings.plays.async_play(connection, msg_id, camera, row)
    except RecordingError as err:
        connection.send_error(msg_id, err.code, str(err))
    finally:
        # Still the placeholder: no play started, whatever ended the lookup.
        if connection.subscriptions.get(msg_id) is viewer_left:
            connection.subscriptions.pop(msg_id)


class RecordingThumbView(HomeAssistantView):
    """Serves a recording's still off the station's disk."""

    url = THUMB_URL
    name = THUMB_VIEW_NAME
    # An <img> sends no Authorization header: the listing hands out signed paths.
    requires_auth = True

    async def get(self, request: web.Request, entity_id: str, ref: str) -> web.Response:
        """The still as ``image/jpeg``; 404 for none, 403 for a user without read permission
        on the camera or when the station refuses this account, 503 while the station is
        away."""
        if not request[KEY_HASS_USER].permissions.check_entity(entity_id, POLICY_READ):
            # Not 401: Home Assistant counts that as a failed sign-in.
            raise web.HTTPForbidden
        hass = request.app[KEY_HASS]
        try:
            camera = _camera(hass, entity_id)
            if camera.station.is_standalone:
                return web.Response(status=HTTPStatus.NOT_FOUND)
            body = await camera.recordings.async_thumbnail(camera, ref)
        except RecordingError as err:
            status = (
                HTTPStatus.NOT_FOUND
                if err.code == ERR_NOT_FOUND
                else HTTPStatus.FORBIDDEN
                if err.code == ERR_ACCOUNT_REJECTED
                else HTTPStatus.SERVICE_UNAVAILABLE
            )
            return web.Response(status=status)
        if body is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        return web.Response(
            body=body,
            content_type="image/jpeg",
            headers={hdrs.CACHE_CONTROL: f"private, max-age={THUMB_MAX_AGE_SECONDS}"},
        )


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Register the commands and the view once per Home Assistant instance."""
    if hass.data.get(_REGISTERED):
        return
    hass.data[_REGISTERED] = True
    websocket_api.async_register_command(hass, _ws_list)
    websocket_api.async_register_command(hass, _ws_days)
    websocket_api.async_register_command(hass, _ws_fetch)
    websocket_api.async_register_command(hass, _ws_play)
    hass.http.register_view(RecordingThumbView())
