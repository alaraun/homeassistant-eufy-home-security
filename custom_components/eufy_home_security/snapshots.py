"""Each camera's latest still: the detection thumbnail, its 4K trigger frame, a live keyframe.

The library owns every eufy decision here. A detection's thumbnail comes from
``Station.async_event_thumbnail``: the ``thumb_path`` the push bound to the event, else
the thumbnail of the event's own history row, found by its ``record_id``. The history
lookup, the row's camera check and the still fetch are the library's; the integration
looks nothing up itself. The trigger frame of the event's own recording comes
from a short-lived second session that is always closed
(``Station.async_event_trigger_frame``). A crop is not a thumbnail source. This module
only decides what Home Assistant shows, and when it asks:

- **Tiers.** A detection's thumbnail is shown first, when the library finds one;
  the configured keyframe of the same detection's recording then replaces it, once
  HA's ffmpeg decoded it to JPEG. The Camera image option chooses the tiers: **hd**
  (the default) runs both, **thumbnail** only the thumbnail (no playback, no decoder),
  **hd_only** only the trigger frame (no thumbnail lookup, so no thumbnail retry). The
  trigger frame is asked for only where the station offers one (``Station.image_sources``:
  not behind a station whose link carries no media, such as a WebRTC station). A
  detection the chosen mode cannot show is ignored before it is accepted. A standalone
  camera's detection is the exception below. Each tier
  fails on its own: a thumbnail not written to the history yet still leaves the
  trigger frame. A decode that fails keeps the thumbnail. A live keyframe is only
  asked for a camera that has no image at all, with the option on, at most once per
  cooldown per camera; any detection image replaces it.
- **Own camera only.** Everything is keyed by the camera's serial, and the
  router hands over only events of a camera paired to the station that delivered
  them. A result is stored for the camera whose event asked for it, never another.
- **Order.** An event older than the newest detection a camera accepted
  (shown, waiting, in flight, or owed its thumbnail retry) is ignored, and a result is
  stored only while no newer detection replaced its event. An unauthenticated (ECB)
  push never ranks ahead of the host clock, and never against an authenticated one: it
  has its own ordering mark, it is ignored while a genuine detection waits, is in
  flight or is owed its thumbnail retry, and a genuine detection always replaces
  whatever such a push showed or queued. A later copy of
  the same detection (an enrichment) never downgrades its own trigger frame to the
  thumbnail.
- **One later thumbnail.** A thumbnail the station has not written to its
  history yet is asked for once more, after a fixed delay, only when the same
  detection's trigger frame did not land either. The retry runs on the station's
  worker, fetches only the thumbnail, never repeats, never replaces the detection's
  own trigger frame, and is dropped for a newer detection and at unload.
- **A standalone camera's detection.** A battery camera without a HomeBase reports a
  detection by cloud push with no media path and lists no recordings, so there is no
  thumbnail to look up and no trigger frame. Its two tiers are:

  - **HD** (hd and hd_only): one live keyframe at the camera's full resolution
    (``Station.async_event_image`` with ``ImageSource.LIVE``, ``full_resolution``),
    taken at once while the detection has the camera awake, decoded like a trigger
    frame and shown as the detection's HD image (``image_source`` ``detection_live``)
    at the detection's time. A woken camera climbs to its full size first, so the
    library holds the stream until the size settles: about 17 s on a T8170 for
    2880x1616, one wake. A detection while that capture is queued joins it; a later
    detection time while it runs earns one more capture after it; a capture already
    taken or failed for a detection time is not repeated. A failed capture or decode
    keeps the thumbnail tier.
  - **Thumbnail** (hd and thumbnail): the detection's event still
    (``Station.async_event_image`` with ``ImageSource.THUMBNAIL``: the camera's newest
    still, returned only when its time matches the detection's), first asked a fixed
    delay after the detection, since the camera writes it seconds after its push. A
    still not written yet (``StillNotWrittenError``) keeps the current image and is
    asked for again: twice at a camera known to be mains-powered, the last time about
    70 s after the detection, once at any other, since each look wakes a battery
    camera. Then it is given up; a later detection's still is given up at once. It
    never replaces the detection's HD image: then it goes to the event history only,
    beside the HD image, as kind ``<detection>_thumbnail``, since the two show
    different moments. A detection while that fetch is queued, running or owed joins
    it; a later detection time counts its own looks from there, and starts at a first
    look of its own when the fetch owed or running is the earlier detection's third.
    The first two looks end the camera's running live view, as every job of a
    standalone camera does; the third is left out instead.

  The push pair of one detection captures and fetches once. An unauthenticated push
  never wakes a camera. Owed attempts are dropped at unload. The same ordering rules
  apply as for any detection.
- **A push's own picture.** A detection push with no still to look up (no
  ``record_id``, no ``thumb_path``) that names a picture (``picture_sources``: the
  cloud's face crop, the push's ``pic_url``), as a HomeBase 2 person push does, shows
  that picture in the thumbnail tier (``image_source`` ``push_picture``), fetched through
  ``EufySecurity.async_push_image``. It never wakes a camera and never logs in. Only an
  authenticated push, and only a JPEG, is shown. An enriching copy that adds a source
  fetches that source; one already fetched for the shown occurrence is not fetched
  again. hd_only shows no push picture: it is no trigger frame.
- **A detection whose push names no recording** (a HomeBase 2's cloud push) gets
  its trigger frame once the library has matched and settled its recording
  (``recording_match.py``): in hd and hd_only, never in thumbnail mode, without the
  thumbnail step (a HomeBase 2 row's still cannot be looked up). Its place in the
  camera's order is taken when the push arrives (``async_hold_slot``), so a press made
  after the push outranks the later frame and one made before it does not.
- **One media operation per station at a time.** Each station has one worker
  that fetches its cameras' stills in turn, so Home Assistant never opens more than one
  short-lived session per station (the station ends sessions past about ten). A
  camera keeps only its newest pending event: a burst of detections costs one fetch.
  Live images on a WebRTC live call (:func:`over_webrtc`) use no session and may take
  minutes: they run one at a time in the station's own WebRTC lane, beside that worker.
  A standalone camera's detection picture stays with the worker.
- **On demand.** A camera's "Capture live image" button asks for one live keyframe
  (``Station.async_camera_image`` with ``ImageSource.LIVE``), which wakes a battery
  camera: the first keyframe, or with the full-resolution option the largest once the
  picture size has settled (``full_resolution``), with the camera awake that much
  longer. A camera streamed over a WebRTC live call takes the keyframe from that call,
  under its own cap (``capture_timeout``), and without full resolution; so does its
  automatic live keyframe. A press only queues a job on the station's worker and
  returns; presses while that camera's capture is queued or running join it, and there
  is no cooldown. Presses and detections are ordered by a per-camera arrival counter,
  never by clocks: a detection accepted after a press replaces the pressed image, and a
  pressed image that lands after a newer detection's image is not shown. An older
  detection's owed retry never replaces a pressed image. It is independent of the
  automatic live keyframe: neither its option nor its cooldown applies. The "Refresh
  image" button works the same way, one refresh per camera queued or running, and shows
  the image of the camera's newest recorded event: the thumbnail in thumbnail mode, else
  the recording's trigger frame where the station offers one
  (``Station.image_sources``), never a thumbnail fallback behind a HomeBase reached over
  P2P; behind a WebRTC station, which offers no trigger frame, the thumbnail. A
  standalone battery camera (no HomeBase) lists no recordings and offers only its newest
  event still, the thumbnail, so that is what hd and hd_only refresh there. It never
  wakes a camera paired to a HomeBase, which holds the history; reading a standalone
  camera's still is a command to it, which wakes it. With no such recording the current
  image stays. The camera then reports the recording's own start as its time. A live
  capture that meets a running preset capture (``presets.py``) is refused by the library
  (``DeviceBusyError``) before anything is sent; the button pre-checks it, and a race is
  a DEBUG line here. So is one that meets another camera's live view on a station with
  one live call at a time (``LiveCallBusyError``); the camera keeps what it shows.
- **Video Encryption.** An event picture the eufy app's Video Encryption protects (a V8
  still, ``VideoEncryptedPictureError``, a trigger frame refused with
  ``PinProtectedKeyError``) keeps the shown image and raises the camera's repair issue
  (``errors.raise_pictures_video_encrypted_issue``); a later event picture of the camera
  that is shown withdraws it. Live pictures neither raise nor withdraw it.
- **Nothing on the view path.** ``image_for`` returns what is cached; a view never
  waits on the station. Memory serves every view; each stored still is also
  written to Home Assistant's cache directory and restored at the next setup with
  its tier, times and ordering mark (``still_cache.py``).

Media paths are never logged, stored or exposed as attributes: an ECB push's paths
come from anyone on the LAN, and the library already validated them. Each
decision is logged at DEBUG with redacted serials, sources, reasons, sizes and durations
only, never a path, record id or dedupe key.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util
from homeassistant.util.signal_type import SignalType

from eufy_home_security import (
    CameraImage,
    DeviceBusyError,
    EufySecurityError,
    HistoryRecord,
    ImageSource,
    LiveCallBusyError,
    LiveRoute,
    LiveStreamLimitError,
    PinProtectedKeyError,
    PushImage,
    PushPictureSource,
    RecordNotFoundError,
    SecurityEvent,
    Station,
    StillFormat,
    StillNotWrittenError,
    UnsupportedConnInitError,
    UnsupportedError,
    VideoCodec,
    VideoEncryptedPictureError,
    picture_codec,
    redact_serial,
)
from eufy_home_security.station import FULL_RESOLUTION_TIMEOUT

from . import detections, errors, still_cache
from .const import (
    ATTR_IMAGE_SOURCE,
    ATTR_TRIGGERED_AT,
    CAMERA_STILL_NAME,
    DEFAULT_CAMERA_IMAGE,
    DEFAULT_REFRESH_KEYFRAME,
    DOMAIN,
    FFMPEG_DECODE_TIMEOUT_SECONDS,
    LIVE_IMAGE_TIMEOUT_SECONDS,
    LIVE_SNAPSHOT_COOLDOWN_SECONDS,
    LIVE_SNAPSHOT_TIMEOUT_SECONDS,
    MAX_JPEG_BYTES,
    REFRESH_THUMBNAIL_TIMEOUT_SECONDS,
    REFRESH_TRIGGER_FRAME_TIMEOUT_SECONDS,
    RTC_LIVE_IMAGE_TIMEOUT_SECONDS,
    STANDALONE_IMAGE_RETRY_DELAY_SECONDS,
    STANDALONE_THIRD_LOOK_SECONDS,
    STANDALONE_THUMBNAIL_DELAY_SECONDS,
    THUMBNAIL_RETRY_DELAY_SECONDS,
    THUMBNAIL_TIMEOUT_SECONDS,
    TRIGGER_FRAME_TIMEOUT_SECONDS,
    CameraImageMode,
)

# Home Assistant's ffmpeg binary, resolved once at module import (in HA's import
# executor): ``homeassistant.components.ffmpeg`` imports ``haffmpeg``, which a host may
# lack, and a failed import is not cached, so a per-decode import would block the loop.
_ha_ffmpeg_binary: Callable[[HomeAssistant], str] | None
try:
    from homeassistant.components.ffmpeg import get_ffmpeg_manager
except ImportError:
    _ha_ffmpeg_binary = None
else:

    def _manager_binary(hass: HomeAssistant) -> str:
        return get_ffmpeg_manager(hass).binary

    _ha_ffmpeg_binary = _manager_binary

if TYPE_CHECKING:
    from .history import EventHistory
    from .runtime import EufyConfigEntry
    from .still_cache import StillCache

_LOGGER = logging.getLogger(__name__)

# The ffmpeg arguments after the binary, around the input format (``hevc`` / ``h264``):
# one Annex-B keyframe on stdin, one JPEG on stdout, nothing else written.
FFMPEG_INPUT_ARGS: Final[tuple[str, ...]] = ("-hide_banner", "-loglevel", "error", "-f")
FFMPEG_OUTPUT_ARGS: Final[tuple[str, ...]] = (
    "-i",
    "pipe:0",
    "-frames:v",
    "1",
    "-c:v",
    "mjpeg",
    "-q:v",
    "2",
    "-f",
    "image2",
    "pipe:1",
)
_JPEG_MAGIC: Final = b"\xff\xd8"
# The bare binary name, used when Home Assistant's ffmpeg integration is not set up.
_DEFAULT_FFMPEG: Final = "ffmpeg"


class StillSource(StrEnum):
    """Where a camera's shown image came from; the camera's ``image_source`` attribute."""

    THUMBNAIL = "thumbnail"
    TRIGGER_FRAME = "trigger_frame"
    LIVE = "live"
    # A standalone camera's live keyframe taken for a detection: its HD tier.
    DETECTION_LIVE = "detection_live"
    # A picture a detection push names: the cloud's face crop or the push's pic_url.
    PUSH_PICTURE = "push_picture"


# Live pictures: Video Encryption protects only event pictures, so these withdraw no issue.
_LIVE_SOURCES: Final = frozenset({StillSource.LIVE, StillSource.DETECTION_LIVE})


def image_signal(entry_id: str, device_sn: str) -> SignalType[()]:
    """The dispatcher signal telling one camera entity that its image changed.

    The name is never logged or stored.
    """
    return SignalType(f"{DOMAIN}_camera_image_{entry_id}_{device_sn}")


def ffmpeg_command(hass: HomeAssistant) -> list[str]:
    """The decoder command: Home Assistant's ffmpeg binary, else ``ffmpeg``.

    Nothing is imported here: the ffmpeg integration's module was resolved once, at
    this module's import. Its manager exists only once the ffmpeg integration has set
    up (``after_dependencies`` orders, never loads it), and ``get_ffmpeg_manager``
    raises ``ValueError`` before then. Either absence falls back to the bare name,
    whose absence in turn is a decode that fails: the thumbnail stays. Tests replace
    this module attribute.
    """
    if _ha_ffmpeg_binary is None:
        return [_DEFAULT_FFMPEG]
    try:
        return [_ha_ffmpeg_binary(hass)]
    except ValueError:
        return [_DEFAULT_FFMPEG]


async def async_open_media[T](
    station: Station,
    yield_media: Callable[[str], Awaitable[None]],
    call: Callable[[bool], Awaitable[T]],
) -> T:
    """Run ``call(wait)``, a library call that opens live video on ``station``.

    A standalone camera has one stream, so its live view ends first (``yield_media``)
    and the call runs once, ``wait=True``. On a HomeBase the call runs beside the live
    views, on an extra session, ``wait=False``; only past the session budget
    (``LiveStreamLimitError``) does the view holding the station session's slot end,
    and the call runs once more, ``wait=True``, on the freed slot. ``call`` passes
    ``wait`` to the library method. Any other error propagates.
    """
    if station.is_standalone:
        await yield_media(station.serial)
        return await call(True)
    try:
        return await call(False)
    except LiveStreamLimitError:
        _LOGGER.debug(
            "Live open on %s: session budget used up, ending the live view on the slot",
            redact_serial(station.serial),
        )
    await yield_media(station.serial)
    return await call(True)


def capture_timeout(full_resolution: bool, *, rtc: bool = False) -> float:
    """The cap on one live image call (``LIVE_IMAGE_TIMEOUT_SECONDS``, a pan/tilt camera's
    preset re-read included), plus with ``full_resolution`` the library's longest hold for
    the picture size to settle (``FULL_RESOLUTION_TIMEOUT``, counted from the first
    keyframe), so the cap never cuts that hold short. With ``rtc`` (:func:`over_webrtc`)
    the WebRTC live call's cap (``RTC_LIVE_IMAGE_TIMEOUT_SECONDS``); no hold applies there."""
    if rtc:
        return RTC_LIVE_IMAGE_TIMEOUT_SECONDS
    if full_resolution:
        return LIVE_IMAGE_TIMEOUT_SECONDS + FULL_RESOLUTION_TIMEOUT
    return LIVE_IMAGE_TIMEOUT_SECONDS


def _busy_reason(err: DeviceBusyError) -> str:
    """What a refused live image met, for the log: another camera's live view on a station
    that carries one live call at a time (``LiveCallBusyError``), else a preset capture."""
    if isinstance(err, LiveCallBusyError):
        return "a live view of its station is open or opening"
    return "camera busy with a preset capture"


def over_webrtc(station: Station, device_sn: str) -> bool:
    """Whether the library carries the live stream of ``device_sn`` on a WebRTC live call
    (``Station.live_route``), so its live image comes from that call. Such an image is asked
    from ``Station.async_camera_image`` and capped with the call's bound
    (``RTC_LIVE_IMAGE_TIMEOUT_SECONDS``), never with the P2P snapshot cap. A detection's
    picture of a standalone camera is the exception (``_async_standalone_live``)."""
    return station.live_route(device_sn) is LiveRoute.RTC_CALL


async def async_keyframe_to_jpeg(
    command: Sequence[str], keyframe: bytes, codec: VideoCodec | None, timeout: float
) -> bytes | None:
    """Decode one Annex-B keyframe to JPEG with ``command``; None when it cannot.

    ``codec`` is the keyframe's codec when the library named it; None reads it from the
    picture, and a picture that shows neither is read as HEVC.

    An asyncio subprocess, never a blocking one. No decoder, a non-zero exit, a
    timeout, an output that is not a JPEG or is larger than ``MAX_JPEG_BYTES`` all
    return None; a cancelled decode never leaves the process running.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            *command,
            *FFMPEG_INPUT_ARGS,
            codec or picture_codec(keyframe) or VideoCodec.HEVC,
            *FFMPEG_OUTPUT_ARGS,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        # Not found, not permitted, or not executable on this architecture.
        _LOGGER.debug("No usable ffmpeg to decode a camera keyframe")
        return None
    try:
        async with asyncio.timeout(timeout):
            out, _ = await proc.communicate(keyframe)
    except TimeoutError:
        _LOGGER.debug("ffmpeg did not decode a camera keyframe within %s s", timeout)
        return None
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
    if proc.returncode != 0 or not out.startswith(_JPEG_MAGIC) or len(out) > MAX_JPEG_BYTES:
        _LOGGER.debug("ffmpeg could not decode a camera keyframe (exit %s)", proc.returncode)
        return None
    return out


def camera_image_mode(value: object) -> CameraImageMode:
    """The stored Camera image option as a mode; hd for None or an unknown value.

    A value from an older or newer version, or a hand edit, must never break setup.
    """
    if isinstance(value, str):
        with contextlib.suppress(ValueError):
            return CameraImageMode(value)
    return DEFAULT_CAMERA_IMAGE


def _monotonic() -> float:
    """The clock of the cooldown and of a detection's age; tests replace this attribute."""
    return time.monotonic()


def _utcnow() -> datetime:
    """The clock ``image_updated`` reads; tests replace this module attribute."""
    return dt_util.utcnow()


@dataclass(slots=True)
class _CameraStill:
    """What one camera shows and what it still waits for."""

    image: bytes | None = None
    source: StillSource | None = None
    # The shown detection's time (ms) and occurrence key; None for a live image.
    event_time_ms: int | None = None
    occurrence: str | None = None
    # Whether the shown image came from an authenticated event (a live one counts).
    shown_authenticated: bool = True
    pending: SecurityEvent | None = None
    pending_time_ms: int = 0
    # Whether the waiting detection fetches its trigger frame only (a matched
    # recording, recording_match.py), and the future its requester awaits.
    pending_frame_only: bool = False
    pending_done: asyncio.Future[None] | None = None
    # The newest authenticated detection this camera accepted, whether it is shown,
    # pending, in flight or owed a thumbnail retry: its ordering time and
    # occurrence key. An unauthenticated (ECB) push has its own mark, so a forgery
    # stamped "now" never ranks against a genuine detection still in transit.
    newest_ms: int | None = None
    newest_occurrence: str | None = None
    newest_unauthenticated_ms: int | None = None
    newest_unauthenticated_occurrence: str | None = None
    # Whether the worker is working an authenticated detection of this camera now.
    in_flight_authenticated: bool = False
    live_queued: bool = False
    last_live: float | None = None
    # The detection owed one later thumbnail attempt, its ordering time, the
    # occurrence whose single retry was already scheduled (never cleared, so a copy
    # of it never schedules another), and the timer's cancel handle.
    retry_event: SecurityEvent | None = None
    retry_time_ms: int = 0
    retry_occurrence: str | None = None
    cancel_retry: CALLBACK_TYPE | None = None
    # ``seq`` is a per-camera arrival counter, bumped at every accepted
    # detection and every press that is not ignored. Presses and detections are ordered
    # by it, never by clocks: a detection's time is the station's clock and a press is
    # the host's. The waiting detection's, the retry's and the shown image's counters,
    # whether the shown image came from a press, and the capture's coalescing state.
    seq: int = 0
    pending_seq: int = 0
    retry_seq: int = 0
    shown_seq: int = 0
    shown_on_demand: bool = False
    capture_queued: bool = False
    capture_seq: int = 0
    refresh_queued: bool = False
    refresh_seq: int = 0
    activity_pending: tuple[HistoryRecord, int] | None = None
    # A standalone camera's detection owed its images: the newest such detection, the
    # time its images must not predate, and its arrival counter.
    standalone_event: SecurityEvent | None = None
    standalone_time_ms: int = 0
    standalone_seq: int = 0
    # Its thumbnail: whether a fetch is queued or running, when the detection arrived
    # (``_monotonic``), how many later fetches it was given, and the timer of the owed
    # (first or later) fetch.
    standalone_queued: bool = False
    standalone_since: float = 0.0
    standalone_retries: int = 0
    cancel_standalone_thumbnail: CALLBACK_TYPE | None = None
    # Its live keyframe: whether a capture is queued, the detection time the running
    # one serves, whether a later detection is owed one more, and the newest
    # detection time a capture was taken (or failed) for.
    standalone_live_queued: bool = False
    standalone_live_running_ms: int | None = None
    standalone_live_again: bool = False
    standalone_live_tried_ms: int | None = None
    # The start of the recording a refreshed image came from; None for any other image.
    recorded_time: datetime | None = None
    # The history row (record id) a detection's shown still came from; None otherwise.
    shown_record_id: int | None = None
    # When the shown image was stored (UTC), strictly increasing per camera.
    stored_time: datetime | None = None
    # The occurrence whose push pictures were fetched, and their sources.
    push_occurrence: str | None = None
    push_fetched: frozenset[PushPictureSource] = frozenset()


@dataclass(slots=True)
class _StationWorker:
    """One station lane's queue of cameras to fetch for, and the task working it; ``rtc``
    marks the lane of live images taken on a WebRTC live call (:func:`over_webrtc`)."""

    station: Station
    queue: deque[tuple[str, str]]
    rtc: bool = False
    task: asyncio.Task[None] | None = None


# The smallest step ``image_updated`` shows (it is rendered in milliseconds).
_STORED_TIME_STEP: Final = timedelta(milliseconds=1)

_EVENT_JOB: Final = "event"
_LIVE_JOB: Final = "live"
_THUMBNAIL_RETRY_JOB: Final = "thumbnail_retry"
_CAPTURE_JOB: Final = "capture_live"
_REFRESH_JOB: Final = "refresh"
_ACTIVITY_JOB: Final = "activity_recording"
_STANDALONE_JOB: Final = "standalone_event"
_STANDALONE_LIVE_JOB: Final = "standalone_live"
# The jobs that run in the WebRTC lane where the camera streams on a WebRTC live call; a
# standalone camera's detection picture (_STANDALONE_LIVE_JOB) does not.
_LIVE_IMAGE_JOBS: Final = frozenset({_LIVE_JOB, _CAPTURE_JOB})


class SnapshotManager:
    """The stills of one entry's cameras, fetched by one worker per station."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: EufyConfigEntry,
        *,
        live_snapshot: bool,
        camera_image: CameraImageMode,
        full_resolution_capture: bool = False,
        yield_media: Callable[[str], Awaitable[None]],
        slot_view: Callable[[str], str | None],
        refresh_keyframe: int = DEFAULT_REFRESH_KEYFRAME,
        cache: StillCache | None = None,
        history: EventHistory | None = None,
        push_image: Callable[[SecurityEvent, PushPictureSource], Awaitable[PushImage]]
        | None = None,
    ) -> None:
        """``yield_media`` ends the live view holding a station's media slot (``async_open_media``).

        A coroutine function taking a **station serial**. Injected so this module
        names no client type, never touches
        ``entry.runtime_data`` (which does not exist yet when a detection during setup
        queues the first job), and never imports ``streaming.py``: the dependency runs
        one way only. ``slot_view``, injected for the same reasons, names the camera
        whose live view ``yield_media`` would end now, None for none.
        ``cache`` receives every stored still (``still_cache.py``), and so
        does ``history`` (``history.py``), with the still's own moment and kind.
        ``push_image`` is the client's ``async_push_image``; None shows no push picture.
        ``full_resolution_capture`` makes a "Capture live image" press wait for the full
        picture size (:func:`capture_timeout`).
        """
        self._hass = hass
        self._push_image = push_image
        self._entry = entry
        self._cache = cache
        self._history = history
        self._live_snapshot = live_snapshot
        self._full_resolution_capture = full_resolution_capture
        self._camera_image = camera_image
        self._refresh_keyframe = refresh_keyframe
        self._yield_media = yield_media
        self._slot_view = slot_view
        self._cameras: dict[str, _CameraStill] = {}
        # Per station serial and lane (True: live images on a WebRTC live call).
        self._workers: dict[tuple[str, bool], _StationWorker] = {}
        self._stopped = False
        # Per camera serial, the last live keyframe skip reason logged (one line per reason).
        self._live_skip_logged: dict[str, str] = {}
        _LOGGER.debug(
            "Snapshot manager started: camera image %s, live snapshot %s",
            camera_image.value,
            live_snapshot,
        )

    @property
    def live_snapshot(self) -> bool:
        """Whether a camera with no image may ask for a live keyframe."""
        return self._live_snapshot

    @property
    def camera_image(self) -> CameraImageMode:
        """Which tiers a detection's stills use."""
        return self._camera_image

    def refresh_source_for(self, station: Station, device_sn: str) -> ImageSource:
        """What a "Refresh image" press shows for this camera.

        The thumbnail in thumbnail mode; otherwise the trigger frame when the station
        offers one for the camera (``Station.image_sources``), else the thumbnail: a
        standalone camera lists no recordings, so its newest event still is the only
        refreshed image, in hd and hd_only alike. A device the station cannot address
        falls back to the trigger frame, and the worker's fetch raises.
        """
        if self._camera_image is CameraImageMode.THUMBNAIL:
            return ImageSource.THUMBNAIL
        try:
            offered = station.image_sources(device_sn)
        except UnsupportedError:
            return ImageSource.TRIGGER_FRAME
        if ImageSource.TRIGGER_FRAME in offered:
            return ImageSource.TRIGGER_FRAME
        return ImageSource.THUMBNAIL

    @property
    def busy(self) -> bool:
        """Whether any station worker is fetching or has work queued."""
        return any(w.task is not None and not w.task.done() for w in self._workers.values())

    def image_for(self, device_sn: str) -> bytes | None:
        """The JPEG a camera shows now; None before it has one. Never fetches."""
        camera = self._cameras.get(device_sn)
        return camera.image if camera is not None else None

    async def small_image_for(self, device_sn: str) -> bytes | None:
        """The small copy of the JPEG a camera shows; None before one, without a cache,
        or when it does not decode. Never fetches from the station."""
        image = self.image_for(device_sn)
        if image is None or self._cache is None:
            return None
        return await self._cache.async_small(
            still_cache.still_key(device_sn, CAMERA_STILL_NAME), image
        )

    def source_for(self, device_sn: str) -> StillSource | None:
        """Where the camera's shown image came from; None before it has one."""
        camera = self._cameras.get(device_sn)
        return camera.source if camera is not None else None

    def event_time_for(self, device_sn: str) -> int | None:
        """The shown detection's own time in ms; None for a live image or none."""
        camera = self._cameras.get(device_sn)
        return camera.event_time_ms if camera is not None else None

    def recorded_time_for(self, device_sn: str) -> datetime | None:
        """The start of the recording a refreshed image shows; None for any other image."""
        camera = self._cameras.get(device_sn)
        return camera.recorded_time if camera is not None else None

    def shows_frame_of(self, device_sn: str, record_id: int) -> bool:
        """Whether the camera shows the trigger frame of its history row ``record_id``."""
        camera = self._cameras.get(device_sn)
        return (
            camera is not None
            and camera.source is StillSource.TRIGGER_FRAME
            and camera.shown_record_id == record_id
        )

    def stored_time_for(self, device_sn: str) -> datetime | None:
        """When the shown image was stored; differs for every stored image. None before one."""
        camera = self._cameras.get(device_sn)
        return camera.stored_time if camera is not None else None

    def shown_image_attributes(self, device_sn: str) -> dict[str, Any]:
        """``image_source`` and ``triggered_at`` of the camera's shown image, as entity
        attributes; empty before one. Never a path, serial or record id.

        ``triggered_at`` is the detection's own time, or, for a refreshed image, the
        start of the recording it came from; a live image has none.
        """
        attributes: dict[str, Any] = {}
        source = self.source_for(device_sn)
        if source is not None:
            attributes[ATTR_IMAGE_SOURCE] = source.value
        when = self.event_time_for(device_sn)
        if when is not None:
            attributes[ATTR_TRIGGERED_AT] = dt_util.utc_from_timestamp(when / 1000).isoformat(
                timespec="milliseconds"
            )
        elif (recorded := self.recorded_time_for(device_sn)) is not None:
            attributes[ATTR_TRIGGERED_AT] = dt_util.as_utc(recorded).isoformat(
                timespec="milliseconds"
            )
        return attributes

    @callback
    def async_request_event(self, station: Station, event: SecurityEvent) -> None:
        """Fetch the stills of a camera's detection, replacing any older pending one.

        The router calls this only for a detection of a camera paired to ``station``
        that the library can find a still for (``detections.snapshot_wanted``).
        """
        self._accept_event(station, event)

    @callback
    def async_hold_slot(self, device_sn: str) -> int | None:
        """Take a detection's place in the camera's arrival order now, for a trigger
        frame that comes later (:meth:`async_request_matched_frame`): a press after this
        outranks that frame, one before it does not. None in thumbnail mode (no trigger
        frame) and once stopped."""
        if self._stopped or self._camera_image is CameraImageMode.THUMBNAIL:
            return None
        camera = self._cameras.setdefault(device_sn, _CameraStill())
        camera.seq += 1
        return camera.seq

    @callback
    def async_activity_slot(self, station: Station, device_sn: str) -> int | None:
        """Reserve a slot only for automatic, non-waking HD recording retrieval."""
        if (
            self._stopped
            or station.is_standalone
            or self._camera_image is CameraImageMode.THUMBNAIL
        ):
            return None
        try:
            if ImageSource.TRIGGER_FRAME not in station.image_sources(device_sn):
                return None
        except UnsupportedError:
            return None
        return self.async_hold_slot(device_sn)

    def activity_slot_current(self, device_sn: str, seq: int) -> bool:
        """Whether an automatic lookup has not been superseded by a manual image."""
        camera = self._cameras.get(device_sn)
        return (
            not self._stopped
            and camera is not None
            and (not camera.shown_on_demand or camera.shown_seq <= seq)
        )

    def activity_wants_record(self, device_sn: str, record: HistoryRecord, seq: int) -> bool:
        """A candidate must advance the shown recording, without outranking a later press."""
        camera = self._cameras.get(device_sn)
        started = record.started_at
        if (
            self._stopped
            or camera is None
            or (camera.shown_on_demand and camera.shown_seq > seq)
            or record.device_sn != device_sn
            or started is None
            or record.video_path is None
        ):
            return False
        if record.record_id > 0 and camera.shown_record_id == record.record_id:
            return False
        shown = camera.recorded_time
        if shown is None and camera.event_time_ms is not None:
            shown = dt_util.utc_from_timestamp(camera.event_time_ms / 1000)
        return shown is None or started > shown

    @callback
    def async_request_activity_frame(
        self, station: Station, device_sn: str, record: HistoryRecord, seq: int
    ) -> None:
        """Queue the selected recording, not an unrestricted refresh of the camera."""
        if not self.activity_wants_record(device_sn, record, seq):
            return
        camera = self._cameras[device_sn]
        camera.activity_pending = (record, seq)
        self._enqueue(station, _ACTIVITY_JOB, device_sn)

    @callback
    def async_request_matched_frame(
        self, station: Station, event: SecurityEvent, seq: int
    ) -> asyncio.Future[None]:
        """Fetch the trigger frame of a detection's matched recording, no thumbnail.

        ``event`` names the recording (``Station.event_with_recording``); ``seq`` is the
        slot :meth:`async_hold_slot` gave the detection when its push arrived. The
        detection is accepted and ordered as :meth:`async_request_event` does. The
        returned future is done once the fetch ran or was dropped (ignored, replaced by
        a newer detection, stopped); it never raises.
        """
        done: asyncio.Future[None] = self._hass.loop.create_future()
        if not self._accept_event(station, event, seq=seq, frame_only=True, done=done):
            _resolve(done)
        return done

    def _accept_event(
        self,
        station: Station,
        event: SecurityEvent,
        *,
        seq: int | None = None,
        frame_only: bool = False,
        done: asyncio.Future[None] | None = None,
    ) -> bool:
        """Queue ``event``'s stills unless ignored; whether it was accepted.

        ``seq`` is an arrival slot already taken, None takes the next one."""
        device_sn = event.device_sn
        if device_sn is None:
            return False
        if self._stopped:
            _ignored(device_sn, "snapshot manager stopped")
            return False
        # Before any camera state or ordering mark: a detection the chosen mode cannot
        # show is never accepted. The same library attributes snapshot_wanted reads.
        if self._camera_image is CameraImageMode.HD_ONLY and event.video_path is None:
            _ignored(device_sn, "no recording, camera image is HD only")
            return False
        if (
            self._camera_image is CameraImageMode.THUMBNAIL
            and event.record_id is None
            and event.thumb_path is None
            and not event.picture_sources
        ):
            _ignored(device_sn, "no thumbnail to look up, camera image is thumbnail only")
            return False
        camera = self._cameras.setdefault(device_sn, _CameraStill())
        when = event.event_time_ms if event.event_time_ms is not None else _host_now_ms()
        authenticated = event.authenticated
        key = event.dedupe_key
        if not authenticated:
            # An ECB push's claimed time is anyone's on the LAN: never let it rank ahead
            # of the host clock, or a future-dated forgery would hold every genuine
            # detection back until that time passes.
            when = min(when, _host_now_ms())
            # A genuine detection is in flight, waiting or owed its thumbnail retry: an
            # unauthenticated push never displaces or cancels that work.
            if camera.in_flight_authenticated:
                _ignored(
                    device_sn,
                    "unauthenticated push while a genuine detection is in flight",
                )
                return False
            if camera.pending is not None and camera.pending.authenticated:
                _ignored(device_sn, "unauthenticated push while a genuine detection is waiting")
                return False
            if camera.retry_event is not None and camera.retry_event.authenticated:
                _ignored(
                    device_sn,
                    "unauthenticated push while a genuine detection is owed its thumbnail retry",
                )
                return False
        same_shown = key is not None and key == camera.occurrence
        shown_ms = _shown_event_time_ms(camera)
        if (
            not same_shown
            and shown_ms is not None
            and (camera.shown_authenticated or not authenticated)
            and when < shown_ms
        ):
            _ignored(device_sn, "older than the shown detection")
            return False
        if (
            camera.pending is not None
            and (camera.pending.authenticated or not authenticated)
            and when < camera.pending_time_ms
        ):
            _ignored(device_sn, "older than the waiting detection")
            return False
        same_newest = key is not None and key == camera.newest_occurrence
        if not same_newest and camera.newest_ms is not None and when < camera.newest_ms:
            # Older than a genuine detection already accepted: one in flight, or one
            # that showed nothing and may be owed a thumbnail retry.
            _ignored(device_sn, "older than a genuine detection already accepted")
            return False
        if not authenticated:
            same_unauthenticated = (
                key is not None and key == camera.newest_unauthenticated_occurrence
            )
            newest_unauthenticated = camera.newest_unauthenticated_ms
            if (
                not same_unauthenticated
                and newest_unauthenticated is not None
                and when < newest_unauthenticated
            ):
                _ignored(device_sn, "older than an unauthenticated push already accepted")
                return False
            if not same_unauthenticated:
                camera.newest_unauthenticated_occurrence = key
            camera.newest_unauthenticated_ms = (
                when if newest_unauthenticated is None else max(newest_unauthenticated, when)
            )
        else:
            # Only an authenticated detection moves the genuine mark.
            if not same_newest:
                camera.newest_occurrence = key
            camera.newest_ms = when if camera.newest_ms is None else max(camera.newest_ms, when)
        if key is None or key != camera.retry_occurrence:
            # A newer detection works for itself.
            self._cancel_retry(camera, device_sn, "newer detection")
        if seq is None:
            camera.seq += 1
            seq = camera.seq
        camera.pending_seq = seq
        # A replaced request's fetch never runs: its requester stops waiting.
        _resolve(camera.pending_done)
        camera.pending = event
        camera.pending_time_ms = when
        camera.pending_frame_only = frame_only
        camera.pending_done = done
        _LOGGER.debug(
            "Snapshot request for %s accepted, authenticated %s",
            redact_serial(device_sn),
            authenticated,
        )
        self._enqueue(station, _EVENT_JOB, device_sn)
        return True

    @callback
    def async_request_standalone_event(self, station: Station, event: SecurityEvent) -> None:
        """The images of a standalone camera's detection.

        The router calls this only for a catalogued detection of a camera on a
        standalone ``station`` with no thumbnail to look up
        (``detections.standalone_image_wanted``). hd and hd_only queue a live keyframe at
        once; hd and thumbnail owe the camera's newest event still after
        ``STANDALONE_THUMBNAIL_DELAY_SECONDS``. Both wake the camera. A detection while
        either is queued, running or owed joins it and raises the time its image must
        not predate. An unauthenticated push never wakes a camera.
        """
        device_sn = event.device_sn
        if device_sn is None:
            return
        if self._stopped:
            _ignored(device_sn, "snapshot manager stopped")
            return
        if not event.authenticated:
            _ignored(device_sn, "an unauthenticated push never wakes a standalone camera")
            return
        camera = self._cameras.setdefault(device_sn, _CameraStill())
        when = event.event_time_ms if event.event_time_ms is not None else _host_now_ms()
        key = event.dedupe_key
        if (
            camera.event_time_ms is not None
            and camera.shown_authenticated
            and when <= camera.event_time_ms
        ):
            # The newest still is at least as new as this detection: a second push of a
            # shown detection, or an older one.
            _ignored(device_sn, "not newer than the shown detection")
            return
        same_newest = key is not None and key == camera.newest_occurrence
        if not same_newest and camera.newest_ms is not None and when < camera.newest_ms:
            _ignored(device_sn, "older than a genuine detection already accepted")
            return
        if not same_newest:
            camera.newest_occurrence = key
        camera.newest_ms = when if camera.newest_ms is None else max(camera.newest_ms, when)
        if key is None or key != camera.retry_occurrence:
            self._cancel_retry(camera, device_sn, "newer detection")
        camera.seq += 1
        camera.standalone_seq = camera.seq
        if camera.standalone_event is None or when > camera.standalone_time_ms:
            # A later detection time counts its own looks. The third look owed is the
            # earlier detection's and may be far off: the later one starts at its first.
            camera.standalone_time_ms = when
            camera.standalone_since = _monotonic()
            if camera.standalone_retries == 2 and camera.cancel_standalone_thumbnail is not None:
                camera.cancel_standalone_thumbnail()
                camera.cancel_standalone_thumbnail = None
            camera.standalone_retries = 0
        camera.standalone_event = event
        # The thumbnail is owed first: the capture's worker starts eagerly, and a capture
        # the library refuses before sending anything settles inside this call, which
        # forgets the detection unless its fetch is already owed.
        if self._camera_image is not CameraImageMode.HD_ONLY:
            self._want_standalone_thumbnail(station, camera, device_sn)
        if self._camera_image is not CameraImageMode.THUMBNAIL:
            self._want_standalone_live(station, camera, device_sn, when)

    def _want_standalone_live(
        self, station: Station, camera: _CameraStill, device_sn: str, when: int
    ) -> None:
        """Queue a standalone camera's live keyframe for a detection, unless one serves it."""
        serial = redact_serial(device_sn)
        if camera.standalone_live_queued:
            _LOGGER.debug("Detection HD image for %s: joined the queued capture", serial)
            return
        running = camera.standalone_live_running_ms
        if running is not None:
            if when > running:
                camera.standalone_live_again = True
                _LOGGER.debug(
                    "Detection HD image for %s: a later detection, one more capture owed", serial
                )
            else:
                _LOGGER.debug("Detection HD image for %s: joined the running capture", serial)
            return
        tried = camera.standalone_live_tried_ms
        if tried is not None and when <= tried:
            _LOGGER.debug("Detection HD image for %s: already captured for this time", serial)
            return
        camera.standalone_live_queued = True
        _LOGGER.debug("Detection HD image for %s: capture queued, wakes the camera", serial)
        self._enqueue(station, _STANDALONE_LIVE_JOB, device_sn)

    def _want_standalone_thumbnail(
        self, station: Station, camera: _CameraStill, device_sn: str
    ) -> None:
        """Owe a standalone camera's newest event still after the first-attempt delay."""
        serial = redact_serial(device_sn)
        if camera.standalone_queued:
            _LOGGER.debug(
                "Standalone event image for %s: joined the queued or running fetch", serial
            )
            return
        if camera.cancel_standalone_thumbnail is not None:
            _LOGGER.debug("Standalone event image for %s: joined the owed fetch", serial)
            return
        self._schedule_standalone_thumbnail(
            station, camera, device_sn, STANDALONE_THUMBNAIL_DELAY_SECONDS
        )
        _LOGGER.debug(
            "Standalone event image for %s: fetching in %s s",
            serial,
            STANDALONE_THUMBNAIL_DELAY_SECONDS,
        )

    def _schedule_standalone_thumbnail(
        self, station: Station, camera: _CameraStill, device_sn: str, delay: float
    ) -> None:
        camera.cancel_standalone_thumbnail = async_call_later(
            self._hass,
            delay,
            functools.partial(self._async_standalone_thumbnail_due, station, device_sn),
        )

    @callback
    def async_request_live(self, station: Station, device_sn: str) -> None:
        """Ask once for a live keyframe of a camera with no image, within the cooldown."""
        if self._stopped:
            return
        if not self._live_snapshot:
            # Before any camera state is created: the option off keeps none.
            self._live_skipped(device_sn, "option off")
            return
        camera = self._cameras.setdefault(device_sn, _CameraStill())
        if camera.image is not None:
            self._live_skipped(device_sn, "camera has an image")
            return
        if camera.pending is not None or camera.standalone_event is not None:
            self._live_skipped(device_sn, "a detection waits")
            return
        if camera.live_queued:
            self._live_skipped(device_sn, "already queued")
            return
        now = _monotonic()
        if camera.last_live is not None and now - camera.last_live < LIVE_SNAPSHOT_COOLDOWN_SECONDS:
            self._live_skipped(
                device_sn,
                "cooldown",
                f", {LIVE_SNAPSHOT_COOLDOWN_SECONDS - (now - camera.last_live):.0f} s left",
            )
            return
        camera.last_live = now
        camera.live_queued = True
        self._live_skip_logged.pop(device_sn, None)
        _LOGGER.debug("Live keyframe for %s requested", redact_serial(device_sn))
        self._enqueue(station, _LIVE_JOB, device_sn)

    @callback
    def async_request_capture(self, station: Station, device_sn: str) -> None:
        """A "Capture live image" press: one live keyframe, coalesced, no cooldown.

        Only queues a job on the station's worker and returns. A press while this
        camera's capture is queued or running joins that job, and still counts as the
        newest press, so a detection accepted in between does not outrank it. Never
        reads or writes the automatic live keyframe's option, cooldown or flags.
        """
        serial = redact_serial(device_sn)
        if self._stopped:
            _LOGGER.debug(
                "Capture live image for %s pressed, ignored: snapshot manager stopped", serial
            )
            return
        camera = self._cameras.setdefault(device_sn, _CameraStill())
        camera.seq += 1
        camera.capture_seq = camera.seq
        if camera.capture_queued:
            _LOGGER.debug(
                "Capture live image for %s pressed, coalesced into the queued or running capture",
                serial,
            )
            return
        camera.capture_queued = True
        _LOGGER.debug("Capture live image for %s pressed, queued", serial)
        self._enqueue(station, _CAPTURE_JOB, device_sn)

    @callback
    def async_request_refresh(self, station: Station, device_sn: str) -> None:
        """A "Refresh image" press: the newest recording's image, coalesced, no cooldown.

        Only queues a job on the station's worker and returns, as a capture press does.
        """
        serial = redact_serial(device_sn)
        if self._stopped:
            _LOGGER.debug("Refresh image for %s pressed, ignored: snapshot manager stopped", serial)
            return
        camera = self._cameras.setdefault(device_sn, _CameraStill())
        camera.seq += 1
        camera.refresh_seq = camera.seq
        if camera.refresh_queued:
            _LOGGER.debug(
                "Refresh image for %s pressed, coalesced into the queued or running refresh",
                serial,
            )
            return
        camera.refresh_queued = True
        _LOGGER.debug(
            "Refresh image for %s pressed (%s), queued",
            serial,
            self.refresh_source_for(station, device_sn).value,
        )
        self._enqueue(station, _REFRESH_JOB, device_sn)

    def _live_skipped(self, device_sn: str, reason: str, detail: str = "") -> None:
        """Log a live keyframe skip once per camera per reason, never once per view."""
        if self._live_skip_logged.get(device_sn) == reason:
            return
        self._live_skip_logged[device_sn] = reason
        _LOGGER.debug(
            "Live keyframe for %s skipped: %s%s (logged once until it changes)",
            redact_serial(device_sn),
            reason,
            detail,
        )

    async def async_stop(self) -> None:
        """Stop every worker; a request after this is ignored."""
        self._stopped = True
        _LOGGER.debug(
            "Snapshot manager stopping: %d station worker(s) running, %d thumbnail retry(ies) owed",
            sum(1 for w in self._workers.values() if w.task is not None and not w.task.done()),
            sum(
                1
                for c in self._cameras.values()
                if c.retry_event is not None or c.cancel_retry is not None
            ),
        )
        for device_sn, camera in self._cameras.items():
            self._cancel_retry(camera, device_sn, "unload")
            self._drop_standalone(camera, device_sn, "unload")
            _resolve(camera.pending_done)
            camera.pending_done = None
        tasks = [w.task for w in self._workers.values() if w.task is not None]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def _enqueue(self, station: Station, job: str, device_sn: str) -> None:
        # A live image on a WebRTC live call uses no P2P session and may take minutes: it
        # runs in the station's WebRTC lane, one at a time, beside the P2P jobs.
        rtc = job in _LIVE_IMAGE_JOBS and over_webrtc(station, device_sn)
        worker = self._workers.get((station.serial, rtc))
        if worker is None:
            worker = _StationWorker(station, deque(), rtc=rtc)
            self._workers[(station.serial, rtc)] = worker
        if (job, device_sn) not in worker.queue:
            worker.queue.append((job, device_sn))
        if worker.task is None or worker.task.done():
            worker.task = self._entry.async_create_background_task(
                self._hass,
                self._async_work(worker),
                name=f"{DOMAIN} camera stills {redact_serial(station.serial)}"
                + (" webrtc" if rtc else ""),
            )

    async def _async_work(self, worker: _StationWorker) -> None:
        """Work one station lane's queue until it is empty: one media operation at a time."""
        while worker.queue and not self._stopped:
            job, device_sn = worker.queue.popleft()
            _LOGGER.debug(
                "Worker for %s%s: %s job for %s, %d more queued",
                redact_serial(worker.station.serial),
                " (WebRTC)" if worker.rtc else "",
                job,
                redact_serial(device_sn),
                len(worker.queue),
            )
            camera = self._cameras[device_sn]
            # A standalone camera carries one stream: its live view ends before any
            # job, except a detection's third look, which is left out instead. A HomeBase
            # job runs beside live views (async_open_media). A failed yield still runs
            # the job, whose own cleanup clears its queued flag.
            if worker.station.is_standalone:
                try:
                    if job == _STANDALONE_JOB and self._third_look_left_out(
                        worker.station, camera, device_sn
                    ):
                        continue
                    await self._yield_media(worker.station.serial)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    _LOGGER.exception("Unexpected error ending a live view before a camera still")
            try:
                if job == _EVENT_JOB:
                    event = camera.pending
                    when = camera.pending_time_ms
                    seq = camera.pending_seq
                    frame_only = camera.pending_frame_only
                    done = camera.pending_done
                    camera.pending = None
                    camera.pending_done = None
                    try:
                        if event is not None:
                            camera.in_flight_authenticated = event.authenticated
                            try:
                                await self._async_event_stills(
                                    worker.station,
                                    camera,
                                    device_sn,
                                    event,
                                    when,
                                    seq,
                                    frame_only=frame_only,
                                )
                            finally:
                                camera.in_flight_authenticated = False
                    finally:
                        _resolve(done)
                elif job == _THUMBNAIL_RETRY_JOB:
                    event = camera.retry_event
                    when = camera.retry_time_ms
                    seq = camera.retry_seq
                    camera.retry_event = None
                    camera.retry_time_ms = 0
                    if event is not None:
                        camera.in_flight_authenticated = event.authenticated
                        try:
                            await self._async_thumbnail_retry(
                                worker.station, camera, device_sn, event, when, seq
                            )
                        finally:
                            camera.in_flight_authenticated = False
                elif job == _LIVE_JOB:
                    try:
                        await self._async_live(worker.station, camera, device_sn)
                    finally:
                        camera.live_queued = False
                elif job == _CAPTURE_JOB:
                    try:
                        await self._async_capture(worker.station, camera, device_sn)
                    finally:
                        camera.capture_queued = False
                elif job == _REFRESH_JOB:
                    try:
                        await self._async_refresh(worker.station, camera, device_sn)
                    finally:
                        camera.refresh_queued = False
                elif job == _ACTIVITY_JOB:
                    pending = camera.activity_pending
                    camera.activity_pending = None
                    if pending is not None:
                        record, seq = pending
                        await self._async_activity_frame(
                            worker.station, camera, device_sn, record, seq
                        )
                elif job == _STANDALONE_JOB:
                    third = camera.standalone_retries == 2
                    asked_ms = camera.standalone_time_ms
                    camera.in_flight_authenticated = True
                    try:
                        await self._async_standalone_image(worker.station, camera, device_sn)
                    finally:
                        camera.in_flight_authenticated = False
                        camera.standalone_queued = False
                        if third and camera.standalone_time_ms > asked_ms:
                            self._start_standalone_looks(worker.station, camera, device_sn)
                        _settle_standalone(camera)
                elif job == _STANDALONE_LIVE_JOB:
                    camera.standalone_live_queued = False
                    when = camera.standalone_time_ms
                    camera.standalone_live_running_ms = when
                    camera.in_flight_authenticated = True
                    try:
                        await self._async_standalone_live(worker.station, camera, device_sn, when)
                    finally:
                        camera.in_flight_authenticated = False
                        self._standalone_live_done(worker.station, camera, device_sn, when)
            except asyncio.CancelledError:
                raise
            except DeviceBusyError as err:
                # The library refused before sending: the camera keeps what it shows.
                _LOGGER.debug(
                    "A camera still of %s: %s, nothing sent",
                    redact_serial(device_sn),
                    _busy_reason(err),
                )
            except (EufySecurityError, TimeoutError) as err:
                # Keep what the camera shows; the next detection tries again.
                _LOGGER.debug(
                    "A camera still of %s could not be fetched (%s)",
                    redact_serial(device_sn),
                    errors.failure_reason(err),
                )
            except Exception:
                # One unexpected failure must not end the station's worker.
                _LOGGER.exception("Unexpected error fetching a camera still")

    async def _async_event_stills(
        self,
        station: Station,
        camera: _CameraStill,
        device_sn: str,
        event: SecurityEvent,
        when: int,
        seq: int,
        *,
        frame_only: bool = False,
    ) -> None:
        """The thumbnail, then the trigger frame, of one detection.

        ``when`` is the ordering time the manager gave the detection when it accepted
        it, and ``seq`` its arrival counter; neither is recomputed here. Each
        tier fails on its own. ``frame_only`` skips the thumbnail tier.
        """
        occurrence = event.dedupe_key
        thumbnail_not_written = False
        serial = redact_serial(device_sn)
        if self._camera_image is CameraImageMode.HD_ONLY:
            # No thumbnail tier, so nothing is owed a retry either.
            _LOGGER.debug("Thumbnail of %s: skipped, camera image is HD only", serial)
        elif frame_only:
            # A matched recording's still path cannot be looked up on a HomeBase 2.
            _LOGGER.debug("Thumbnail of %s: skipped, trigger frame of a matched recording", serial)
        elif self._shows_trigger_frame_of(camera, occurrence):
            _LOGGER.debug("Thumbnail of %s: skipped, its trigger frame is already shown", serial)
        elif event.record_id is None and event.thumb_path is None and event.picture_sources:
            await self._async_push_picture(camera, device_sn, event, when, seq)
        else:
            _LOGGER.debug("Thumbnail of %s: looking up", serial)
            start = time.monotonic()
            try:
                async with asyncio.timeout(THUMBNAIL_TIMEOUT_SECONDS):
                    still = await station.async_event_thumbnail(event)
            except UnsupportedConnInitError:
                # Before UnsupportedError, which it is; the station's repair carries it.
                _LOGGER.debug(
                    "Thumbnail of %s: not looked up, the station's connection form is not"
                    " supported, in %.1f s",
                    serial,
                    _elapsed(start),
                )
            except UnsupportedError:
                _LOGGER.debug(
                    "Thumbnail of %s: none to look up, in %.1f s", serial, _elapsed(start)
                )
            except RecordNotFoundError as err:
                # Not written yet: the trigger frame is still fetched; a later attempt
                # is owed only if it does not land either.
                thumbnail_not_written = True
                _LOGGER.debug(
                    "Thumbnail of %s: not in the station's history yet (%s), in %.1f s",
                    serial,
                    type(err).__name__,
                    _elapsed(start),
                )
            except (EufySecurityError, TimeoutError, ValueError) as err:
                # ValueError: the library's impossible-day record_id, which a
                # LAN push can carry.
                _LOGGER.debug(
                    "Thumbnail of %s: failed (%s), in %.1f s",
                    serial,
                    errors.failure_reason(err),
                    _elapsed(start),
                )
            else:
                if still.format is StillFormat.V8:
                    self._video_encrypted(device_sn, "Thumbnail")
                elif not still.is_image:
                    _LOGGER.debug(
                        "Thumbnail of %s: not an image, ignored, in %.1f s",
                        serial,
                        _elapsed(start),
                    )
                elif not self._still_current(camera, occurrence, when, event.authenticated, seq):
                    _LOGGER.debug(
                        "Thumbnail of %s: superseded by a newer detection, in %.1f s",
                        serial,
                        _elapsed(start),
                    )
                else:
                    _LOGGER.debug(
                        "Thumbnail of %s: shown (%d bytes), in %.1f s",
                        serial,
                        len(still.data),
                        _elapsed(start),
                    )
                    self._store(
                        camera,
                        device_sn,
                        still.data,
                        StillSource.THUMBNAIL,
                        when,
                        occurrence,
                        authenticated=event.authenticated,
                        kind=_event_kind(event),
                        record_id=event.record_id,
                        seq=seq,
                    )
        if self._camera_image is CameraImageMode.THUMBNAIL:
            # No playback and no decoder; a thumbnail not written yet is owed its retry.
            _LOGGER.debug("Trigger frame of %s: skipped, camera image is thumbnail only", serial)
        elif event.video_path is None:
            _LOGGER.debug("Trigger frame of %s: skipped, no recording", serial)
        elif not _offers_trigger_frame(station, device_sn):
            # A station with no recordings to read it from (WebRTC, standalone) refuses it
            # before sending.
            _LOGGER.debug("Trigger frame of %s: skipped, the station offers none", serial)
        elif self._shows_trigger_frame_of(camera, occurrence):
            _LOGGER.debug("Trigger frame of %s: skipped, already shown", serial)
        elif not self._still_current(camera, occurrence, when, event.authenticated, seq):
            _LOGGER.debug("Trigger frame of %s: skipped, a newer detection replaced it", serial)
        elif self._newer_pending(camera, occurrence, when, event.authenticated):
            # A newer detection is waiting: spend the session on that one.
            _LOGGER.debug("Trigger frame of %s: skipped, a newer detection waits", serial)
            return
        elif (
            frame_only
            and event.authenticated
            and camera.source is StillSource.TRIGGER_FRAME
            and camera.recorded_time is not None
            and not camera.shown_on_demand
            and event.record_id is not None
            and event.record_id > 0
            and camera.shown_record_id == event.record_id
            and camera.image is not None
        ):
            # Both paths select the same configured keyframe. Reuse the automatic
            # recording frame, retaining the genuine detection's timestamp,
            # occurrence and historical still.
            self._store(
                camera,
                device_sn,
                camera.image,
                StillSource.TRIGGER_FRAME,
                when,
                occurrence,
                authenticated=True,
                kind=_event_kind(event),
                record_id=event.record_id,
                seq=seq,
            )
        else:
            _LOGGER.debug(
                "Trigger frame of %s: fetching keyframe %d", serial, self._refresh_keyframe
            )
            start = time.monotonic()
            try:
                async with asyncio.timeout(TRIGGER_FRAME_TIMEOUT_SECONDS):
                    keyframe = await station.async_event_trigger_frame(
                        event, trailing_frames=0, keyframe_number=self._refresh_keyframe
                    )
            except PinProtectedKeyError:
                self._video_encrypted(device_sn, "Trigger frame")
            except (EufySecurityError, TimeoutError) as err:
                _LOGGER.debug(
                    "Trigger frame of %s: failed (%s), in %.1f s",
                    serial,
                    errors.failure_reason(err),
                    _elapsed(start),
                )
            else:
                _LOGGER.debug(
                    "Trigger frame of %s: fetched %d bytes in %.1f s, decode started",
                    serial,
                    len(keyframe),
                    _elapsed(start),
                )
                start = time.monotonic()
                jpeg = await async_keyframe_to_jpeg(
                    ffmpeg_command(self._hass), keyframe, None, FFMPEG_DECODE_TIMEOUT_SECONDS
                )
                current = self._still_current(camera, occurrence, when, event.authenticated, seq)
                _log_decode(device_sn, jpeg, start, current=current)
                if jpeg is not None and current:
                    self._store(
                        camera,
                        device_sn,
                        jpeg,
                        StillSource.TRIGGER_FRAME,
                        when,
                        occurrence,
                        authenticated=event.authenticated,
                        kind=_event_kind(event),
                        record_id=event.record_id,
                        seq=seq,
                    )
        if (
            thumbnail_not_written
            and not self._shows_trigger_frame_of(camera, occurrence)
            and camera.pending is None
            and self._still_current(camera, occurrence, when, event.authenticated, seq)
            and (occurrence is None or camera.retry_occurrence != occurrence)
        ):
            self._schedule_thumbnail_retry(station, camera, device_sn, event, when, seq)

    async def _async_push_picture(
        self,
        camera: _CameraStill,
        device_sn: str,
        event: SecurityEvent,
        when: int,
        seq: int,
    ) -> None:
        """Show the first picture ``event`` names that this occurrence has not fetched.

        Sources are tried in the push's order (the face crop first); each fetched one is
        noted for the occurrence, shown or not, so a later copy fetches only a new one.
        """
        serial = redact_serial(device_sn)
        occurrence = event.dedupe_key
        if self._push_image is None:
            _LOGGER.debug("Push picture of %s: skipped, no picture fetcher", serial)
            return
        if not event.authenticated:
            _LOGGER.debug("Push picture of %s: skipped, unauthenticated push", serial)
            return
        if occurrence is None or occurrence != camera.push_occurrence:
            camera.push_occurrence = occurrence
            camera.push_fetched = frozenset()
        for source in event.picture_sources:
            if source in camera.push_fetched:
                continue
            camera.push_fetched |= {source}
            start = time.monotonic()
            try:
                async with asyncio.timeout(THUMBNAIL_TIMEOUT_SECONDS):
                    picture = await self._push_image(event, source)
            except VideoEncryptedPictureError:
                _LOGGER.debug(
                    "Push picture of %s: %s is protected by Video Encryption, not shown",
                    serial,
                    source.value,
                )
                self._video_encrypted(device_sn, "Push picture")
                continue
            except (EufySecurityError, TimeoutError) as err:
                _LOGGER.debug(
                    "Push picture of %s: %s failed (%s), in %.1f s",
                    serial,
                    source.value,
                    errors.failure_reason(err),
                    _elapsed(start),
                )
                continue
            if not picture.is_jpeg:
                _LOGGER.debug("Push picture of %s: %s is not a JPEG, ignored", serial, source.value)
                continue
            if not self._still_current(camera, occurrence, when, event.authenticated, seq):
                _LOGGER.debug(
                    "Push picture of %s: superseded by a newer detection, in %.1f s",
                    serial,
                    _elapsed(start),
                )
                return
            _LOGGER.debug(
                "Push picture of %s: %s shown (%d bytes), in %.1f s",
                serial,
                source.value,
                len(picture.data),
                _elapsed(start),
            )
            self._store(
                camera,
                device_sn,
                picture.data,
                StillSource.PUSH_PICTURE,
                when,
                occurrence,
                authenticated=event.authenticated,
                kind=_event_kind(event),
                seq=seq,
            )
            return
        _LOGGER.debug("Push picture of %s: nothing new to show", serial)

    def _schedule_thumbnail_retry(
        self,
        station: Station,
        camera: _CameraStill,
        device_sn: str,
        event: SecurityEvent,
        when: int,
        seq: int,
    ) -> None:
        """Owe the detection one later thumbnail attempt, after the retry delay."""
        self._cancel_retry(camera, device_sn, "rescheduled")
        camera.retry_event = event
        camera.retry_time_ms = when
        camera.retry_seq = seq
        camera.retry_occurrence = event.dedupe_key
        camera.cancel_retry = async_call_later(
            self._hass,
            THUMBNAIL_RETRY_DELAY_SECONDS,
            functools.partial(self._async_retry_due, station, device_sn),
        )
        _LOGGER.debug(
            "Thumbnail retry for %s scheduled in %s s",
            redact_serial(device_sn),
            THUMBNAIL_RETRY_DELAY_SECONDS,
        )

    @callback
    def _async_retry_due(self, station: Station, device_sn: str, _now: datetime) -> None:
        """The retry delay ran out: queue the thumbnail attempt on the station's worker."""
        camera = self._cameras.get(device_sn)
        if camera is None:
            return
        camera.cancel_retry = None
        if self._stopped or camera.retry_event is None:
            _LOGGER.debug("Thumbnail retry for %s due: nothing owed", redact_serial(device_sn))
            return
        if camera.pending is not None:
            # A detection is waiting; it fetches for itself.
            camera.retry_event = None
            _LOGGER.debug(
                "Thumbnail retry for %s due: dropped, a detection waits", redact_serial(device_sn)
            )
            return
        _LOGGER.debug("Thumbnail retry for %s due: queued", redact_serial(device_sn))
        self._enqueue(station, _THUMBNAIL_RETRY_JOB, device_sn)

    async def _async_thumbnail_retry(
        self,
        station: Station,
        camera: _CameraStill,
        device_sn: str,
        event: SecurityEvent,
        when: int,
        seq: int,
    ) -> None:
        """The one later thumbnail attempt of a detection; never rescheduled."""
        occurrence = event.dedupe_key
        serial = redact_serial(device_sn)
        if camera.shown_on_demand and seq <= camera.shown_seq:
            _LOGGER.debug("Retried thumbnail of %s: skipped, an on-demand image is newer", serial)
            return
        if self._shows_trigger_frame_of(camera, occurrence):
            _LOGGER.debug("Retried thumbnail of %s: skipped, its trigger frame is shown", serial)
            return
        if not self._still_current(camera, occurrence, when, event.authenticated, seq):
            _LOGGER.debug("Retried thumbnail of %s: skipped, a newer detection replaced it", serial)
            return
        if self._newer_pending(camera, occurrence, when, event.authenticated):
            _LOGGER.debug("Retried thumbnail of %s: skipped, a newer detection waits", serial)
            return
        _LOGGER.debug("Retried thumbnail of %s: looking up", serial)
        start = time.monotonic()
        try:
            async with asyncio.timeout(THUMBNAIL_TIMEOUT_SECONDS):
                still = await station.async_event_thumbnail(event)
        except RecordNotFoundError as err:
            _LOGGER.debug(
                "Retried thumbnail of %s: not in the station's history yet (%s), in %.1f s",
                serial,
                type(err).__name__,
                _elapsed(start),
            )
            return
        except (EufySecurityError, TimeoutError, ValueError) as err:
            _LOGGER.debug(
                "Retried thumbnail of %s: failed (%s), in %.1f s",
                serial,
                errors.failure_reason(err),
                _elapsed(start),
            )
            return
        if still.format is StillFormat.V8:
            self._video_encrypted(device_sn, "Retried thumbnail")
        elif not still.is_image:
            _LOGGER.debug(
                "Retried thumbnail of %s: not an image, ignored, in %.1f s",
                serial,
                _elapsed(start),
            )
        elif not self._still_current(
            camera, occurrence, when, event.authenticated, seq
        ) or self._shows_trigger_frame_of(camera, occurrence):
            _LOGGER.debug(
                "Retried thumbnail of %s: superseded by a newer detection or its trigger frame,"
                " in %.1f s",
                serial,
                _elapsed(start),
            )
        else:
            _LOGGER.debug(
                "Retried thumbnail of %s: shown (%d bytes), in %.1f s",
                serial,
                len(still.data),
                _elapsed(start),
            )
            self._store(
                camera,
                device_sn,
                still.data,
                StillSource.THUMBNAIL,
                when,
                occurrence,
                authenticated=event.authenticated,
                kind=_event_kind(event),
                record_id=event.record_id,
                seq=seq,
            )

    @staticmethod
    def _cancel_retry(camera: _CameraStill, device_sn: str, reason: str) -> None:
        """Drop a camera's owed thumbnail attempt and its timer, if any; log only a real one."""
        if camera.retry_event is not None or camera.cancel_retry is not None:
            _LOGGER.debug("Thumbnail retry for %s cancelled: %s", redact_serial(device_sn), reason)
        if camera.cancel_retry is not None:
            camera.cancel_retry()
            camera.cancel_retry = None
        camera.retry_event = None

    async def _async_live(self, station: Station, camera: _CameraStill, device_sn: str) -> None:
        """One live keyframe for a camera that still has no image."""
        serial = redact_serial(device_sn)
        if camera.image is not None:
            _LOGGER.debug("Live keyframe of %s: skipped, camera got an image", serial)
            return
        _LOGGER.debug("Live keyframe of %s: fetching", serial)
        start = time.monotonic()

        rtc = over_webrtc(station, device_sn)

        async def fetch(wait: bool) -> tuple[bytes, VideoCodec | None]:
            if rtc:
                async with asyncio.timeout(capture_timeout(False, rtc=True)):
                    image = await station.async_camera_image(device_sn, ImageSource.LIVE)
                return image.data, image.codec
            async with asyncio.timeout(LIVE_SNAPSHOT_TIMEOUT_SECONDS):
                return await station.async_snapshot(device_sn, wait=wait), None

        keyframe, codec = await async_open_media(station, self._yield_media, fetch)
        _LOGGER.debug(
            "Live keyframe of %s: fetched %d bytes in %.1f s, decode started",
            serial,
            len(keyframe),
            _elapsed(start),
        )
        start = time.monotonic()
        jpeg = await async_keyframe_to_jpeg(
            ffmpeg_command(self._hass), keyframe, codec, FFMPEG_DECODE_TIMEOUT_SECONDS
        )
        current = camera.image is None
        _log_decode(device_sn, jpeg, start, current=current)
        if jpeg is not None and current:
            self._store(camera, device_sn, jpeg, StillSource.LIVE, None, None, seq=camera.seq)

    async def _async_capture(self, station: Station, camera: _CameraStill, device_sn: str) -> None:
        """One pressed live keyframe, the full-size one with the option; only its JPEG is stored."""
        serial = redact_serial(device_sn)
        full = self._full_resolution_capture
        _LOGGER.debug(
            "Live capture of %s: fetching%s", serial, " at full resolution" if full else ""
        )
        start = time.monotonic()
        rtc = over_webrtc(station, device_sn)

        async def fetch(wait: bool) -> CameraImage:
            async with asyncio.timeout(capture_timeout(full, rtc=rtc)):
                return await station.async_camera_image(
                    device_sn, ImageSource.LIVE, wait=wait, full_resolution=full
                )

        try:
            image = await async_open_media(station, self._yield_media, fetch)
        except DeviceBusyError as err:
            _LOGGER.debug(
                "Live capture of %s: %s, nothing sent, in %.1f s",
                serial,
                _busy_reason(err),
                _elapsed(start),
            )
            return
        except (EufySecurityError, TimeoutError) as err:
            _LOGGER.debug(
                "Live capture of %s: failed (%s), in %.1f s",
                serial,
                errors.failure_reason(err),
                _elapsed(start),
            )
            return
        _LOGGER.debug(
            "Live capture of %s: fetched %s (%d bytes) in %.1f s, decode started",
            serial,
            _picture_size(image),
            len(image.data),
            _elapsed(start),
        )
        start = time.monotonic()
        jpeg = (
            image.data
            if image.is_jpeg
            else await async_keyframe_to_jpeg(
                ffmpeg_command(self._hass),
                image.data,
                image.codec,
                FFMPEG_DECODE_TIMEOUT_SECONDS,
            )
        )
        # Read after the fetch: a press coalesced into this job moved it.
        seq = camera.capture_seq
        current = not self._stopped and camera.shown_seq <= seq
        _log_decode(device_sn, jpeg, start, current=current)
        if jpeg is not None and current:
            self._store(
                camera, device_sn, jpeg, StillSource.LIVE, None, None, seq=seq, on_demand=True
            )

    async def _async_activity_frame(
        self,
        station: Station,
        camera: _CameraStill,
        device_sn: str,
        record: HistoryRecord,
        seq: int,
    ) -> None:
        """Fetch one settled recording's frame and update the current image only."""
        serial = redact_serial(device_sn)
        start = time.monotonic()
        if station.is_standalone or not self.activity_wants_record(device_sn, record, seq):
            _LOGGER.debug("Recording activity frame of %s: skipped, no newer image needed", serial)
            return
        _LOGGER.debug(
            "Recording activity frame of %s: fetching keyframe %d",
            serial,
            self._refresh_keyframe,
        )
        path = record.video_path
        started = record.started_at
        assert path is not None and started is not None
        try:
            async with asyncio.timeout(REFRESH_TRIGGER_FRAME_TIMEOUT_SECONDS):
                frame = await station.async_trigger_frame(
                    path, device_sn, keyframe_number=self._refresh_keyframe, e2e_key=record.e2e_key
                )
        except VideoEncryptedPictureError, PinProtectedKeyError:
            self._video_encrypted(device_sn, "Recording activity")
            _LOGGER.debug(
                "Recording activity frame of %s: encrypted, in %.1f s",
                serial,
                _elapsed(start),
            )
            return
        except (EufySecurityError, TimeoutError) as err:
            _LOGGER.debug(
                "Recording activity frame of %s: failed (%s), in %.1f s",
                serial,
                errors.failure_reason(err),
                _elapsed(start),
            )
            return
        _LOGGER.debug(
            "Recording activity frame of %s: fetched %d bytes in %.1f s, decode started",
            serial,
            len(frame),
            _elapsed(start),
        )
        decode_start = time.monotonic()
        jpeg = await async_keyframe_to_jpeg(
            ffmpeg_command(self._hass), frame, None, FFMPEG_DECODE_TIMEOUT_SECONDS
        )
        current = self.activity_wants_record(device_sn, record, seq)
        _log_decode(device_sn, jpeg, decode_start, current=current)
        if jpeg is not None and current:
            self._store(
                camera,
                device_sn,
                jpeg,
                StillSource.TRIGGER_FRAME,
                None,
                None,
                seq=seq,
                recorded_time=started,
                record_id=record.record_id or None,
                save_history=False,
            )
            _LOGGER.debug(
                "Recording activity frame of %s: shown (%d bytes), in %.1f s",
                serial,
                len(jpeg),
                _elapsed(start),
            )
        else:
            _LOGGER.debug(
                "Recording activity frame of %s: not shown (%s), in %.1f s",
                serial,
                "decode failed" if jpeg is None else "superseded",
                _elapsed(start),
            )

    async def _async_refresh(self, station: Station, camera: _CameraStill, device_sn: str) -> None:
        """One refreshed image: the camera's newest recorded event, camera asleep.

        No thumbnail fallback in hd or hd_only: no usable recording keeps the
        image. The record id, its time text and its paths are never logged.
        """
        serial = redact_serial(device_sn)
        source = self.refresh_source_for(station, device_sn)
        _LOGGER.debug("Refresh of %s: looking up the newest %s", serial, source.value)
        start = time.monotonic()
        cap = (
            REFRESH_THUMBNAIL_TIMEOUT_SECONDS
            if source is ImageSource.THUMBNAIL
            else REFRESH_TRIGGER_FRAME_TIMEOUT_SECONDS
        )
        try:
            async with asyncio.timeout(cap):
                image = await station.async_camera_image(
                    device_sn,
                    source,
                    keyframe_number=(
                        self._refresh_keyframe
                        if source is ImageSource.TRIGGER_FRAME
                        else DEFAULT_REFRESH_KEYFRAME
                    ),
                )
        except RecordNotFoundError:
            _LOGGER.debug(
                "Refresh of %s: no %s in the station's history, keeping the image, in %.1f s",
                serial,
                source.value,
                _elapsed(start),
            )
            return
        except VideoEncryptedPictureError, PinProtectedKeyError:
            self._video_encrypted(device_sn, "Refresh")
            return
        except (EufySecurityError, TimeoutError) as err:
            _LOGGER.debug(
                "Refresh of %s: failed (%s), in %.1f s",
                serial,
                errors.failure_reason(err),
                _elapsed(start),
            )
            return
        recorded_time = image.started_at
        if station.is_standalone and await station.async_device_zone() is None:
            # A still's time has no offset, and the library then reads it in the host's zone.
            recorded_time = _local_time(image.recorded_at, dt_util.get_default_time_zone())
        still = StillSource(image.source.value)
        if image.is_jpeg:
            seq = camera.refresh_seq
            if self._stopped or camera.shown_seq > seq:
                _LOGGER.debug(
                    "Refresh of %s: superseded by a newer detection, in %.1f s",
                    serial,
                    _elapsed(start),
                )
                return
            _LOGGER.debug(
                "Refresh of %s: shown (%d bytes), in %.1f s",
                serial,
                len(image.data),
                _elapsed(start),
            )
            self._store(
                camera,
                device_sn,
                image.data,
                still,
                None,
                None,
                seq=seq,
                on_demand=True,
                recorded_time=recorded_time,
            )
            return
        _LOGGER.debug(
            "Refresh of %s: fetched %d bytes in %.1f s, decode started",
            serial,
            len(image.data),
            _elapsed(start),
        )
        start = time.monotonic()
        jpeg = await async_keyframe_to_jpeg(
            ffmpeg_command(self._hass), image.data, image.codec, FFMPEG_DECODE_TIMEOUT_SECONDS
        )
        seq = camera.refresh_seq
        current = not self._stopped and camera.shown_seq <= seq
        _log_decode(device_sn, jpeg, start, current=current)
        if jpeg is not None and current:
            self._store(
                camera,
                device_sn,
                jpeg,
                still,
                None,
                None,
                seq=seq,
                on_demand=True,
                recorded_time=recorded_time,
            )

    async def _async_standalone_image(
        self, station: Station, camera: _CameraStill, device_sn: str
    ) -> None:
        """A standalone camera's event still for its newest detection.

        The library returns the camera's newest still only when it is the detection's.
        One not written yet is asked for again (:meth:`_retry_standalone_image`), and so
        is the still of a later detection that joined during the fetch. A still of a
        detection whose HD image is shown never replaces it: it goes to the event
        history only, as kind ``<detection>_thumbnail``.
        """
        serial = redact_serial(device_sn)
        event = camera.standalone_event
        if event is None:
            return
        if not self._still_current(
            camera, event.dedupe_key, camera.standalone_time_ms, True, camera.standalone_seq
        ):
            _LOGGER.debug("Standalone event image of %s: skipped, a newer image is shown", serial)
            return
        asked_ms = camera.standalone_time_ms
        _LOGGER.debug("Standalone event image of %s: fetching, wakes the camera", serial)
        start = time.monotonic()
        try:
            async with asyncio.timeout(REFRESH_THUMBNAIL_TIMEOUT_SECONDS):
                image = await station.async_event_image(event, ImageSource.THUMBNAIL)
        except StillNotWrittenError:
            self._retry_standalone_image(station, camera, device_sn, "not written yet", start)
            return
        except RecordNotFoundError:
            if camera.standalone_time_ms > asked_ms and _mains_powered(station, device_sn):
                # The answer is about the earlier detection. Another camera is not asked
                # again for the later one: that could wake it.
                self._retry_standalone_image(
                    station, camera, device_sn, "no still of an earlier detection", start
                )
                return
            _LOGGER.debug(
                "Standalone event image of %s: no still of this detection, gave up, keeping"
                " the image, in %.1f s",
                serial,
                _elapsed(start),
            )
            return
        except VideoEncryptedPictureError:
            self._video_encrypted(device_sn, "Standalone event image")
            return
        except (EufySecurityError, TimeoutError) as err:
            _LOGGER.debug(
                "Standalone event image of %s: failed (%s), keeping the image, in %.1f s",
                serial,
                errors.failure_reason(err),
                _elapsed(start),
            )
            return
        if self._stopped:
            return
        event = camera.standalone_event
        if event is None:
            return
        when = camera.standalone_time_ms
        seq = camera.standalone_seq
        occurrence = event.dedupe_key
        if when > asked_ms:
            self._retry_standalone_image(
                station, camera, device_sn, "an earlier detection's still", start
            )
            return
        if _shows_standalone_hd(camera, when):
            _LOGGER.debug(
                "Standalone event image of %s: its HD image stays shown, still saved to the"
                " history (%d bytes), in %.1f s",
                serial,
                len(image.data),
                _elapsed(start),
            )
            errors.delete_pictures_video_encrypted_issue(self._hass, self._entry, device_sn)
            if self._history is not None:
                self._history.async_save(
                    device_sn,
                    image.data,
                    dt_util.utc_from_timestamp(when / 1000),
                    f"{_event_kind(event)}_{StillSource.THUMBNAIL.value}",
                )
            return
        if not self._still_current(camera, occurrence, when, True, seq):
            _LOGGER.debug(
                "Standalone event image of %s: superseded by a newer image, in %.1f s",
                serial,
                _elapsed(start),
            )
            return
        _LOGGER.debug(
            "Standalone event image of %s: shown (%d bytes), in %.1f s",
            serial,
            len(image.data),
            _elapsed(start),
        )
        self._store(
            camera,
            device_sn,
            image.data,
            StillSource.THUMBNAIL,
            when,
            occurrence,
            kind=_event_kind(event),
            seq=seq,
        )

    def _retry_standalone_image(
        self, station: Station, camera: _CameraStill, device_sn: str, what: str, start: float
    ) -> None:
        """Ask a standalone camera's event still again later, unless its looks are used up.

        The second look comes ``STANDALONE_IMAGE_RETRY_DELAY_SECONDS`` after the first. A
        mains-powered camera (:func:`_mains_powered`) gets a third,
        ``STANDALONE_THIRD_LOOK_SECONDS`` after the detection arrived and no sooner than
        that delay; any other gets two.
        """
        serial = redact_serial(device_sn)
        looks = camera.standalone_retries + 1
        if looks >= (3 if _mains_powered(station, device_sn) else 2):
            _LOGGER.debug(
                "Standalone event image of %s: %s at look %d, gave up, keeping the image,"
                " in %.1f s",
                serial,
                what,
                looks,
                _elapsed(start),
            )
            return
        delay: float = STANDALONE_IMAGE_RETRY_DELAY_SECONDS
        if looks == 2:
            waited = _monotonic() - camera.standalone_since
            delay = max(delay, STANDALONE_THIRD_LOOK_SECONDS - waited)
        camera.standalone_retries = looks
        self._schedule_standalone_thumbnail(station, camera, device_sn, delay)
        _LOGGER.debug(
            "Standalone event image of %s: %s, keeping the image, fetching again in %.0f s,"
            " in %.1f s",
            serial,
            what,
            delay,
            _elapsed(start),
        )

    def _start_standalone_looks(
        self, station: Station, camera: _CameraStill, device_sn: str
    ) -> None:
        """Give a detection that came during an earlier one's third look its own first look.

        Whatever that look answered: it was not asked about this detection, whose looks
        count from its own arrival.
        """
        if camera.standalone_event is None:  # Dropped at unload.
            return
        if camera.cancel_standalone_thumbnail is not None:
            camera.cancel_standalone_thumbnail()
        camera.standalone_retries = 0
        waited = _monotonic() - camera.standalone_since
        self._schedule_standalone_thumbnail(
            station, camera, device_sn, max(0, STANDALONE_THUMBNAIL_DELAY_SECONDS - waited)
        )

    def _third_look_left_out(self, station: Station, camera: _CameraStill, device_sn: str) -> bool:
        """End the search at the third look instead of ending a live view for it."""
        if camera.standalone_retries != 2 or self._slot_view(station.serial) is None:
            return False
        _LOGGER.debug(
            "Standalone event image of %s: third look left out, a live view is running,"
            " keeping the image",
            redact_serial(device_sn),
        )
        camera.standalone_queued = False
        _settle_standalone(camera)
        return True

    @callback
    def _async_standalone_thumbnail_due(
        self, station: Station, device_sn: str, _now: datetime
    ) -> None:
        """An owed fetch of a standalone camera's event still is due: queue it."""
        camera = self._cameras.get(device_sn)
        if camera is None:
            return
        camera.cancel_standalone_thumbnail = None
        if self._stopped or camera.standalone_queued:
            return
        if camera.standalone_event is None:
            _LOGGER.debug(
                "Standalone event image for %s: owed fetch dropped, no detection kept",
                redact_serial(device_sn),
            )
            return
        camera.standalone_queued = True
        _LOGGER.debug("Standalone event image for %s: fetch queued", redact_serial(device_sn))
        self._enqueue(station, _STANDALONE_JOB, device_sn)

    async def _async_standalone_live(
        self, station: Station, camera: _CameraStill, device_sn: str, when: int
    ) -> None:
        """One full-resolution live keyframe of a standalone camera for its detection.

        Shown as the detection's HD image at ``when`` when it decodes and no newer image
        replaced the detection. Any failure keeps the image; the thumbnail tier is
        unaffected.
        """
        serial = redact_serial(device_sn)
        event = camera.standalone_event
        if event is None:
            return
        seq = camera.standalone_seq
        occurrence = event.dedupe_key
        if _shows_standalone_hd(camera, when) or not self._still_current(
            camera, occurrence, when, True, seq
        ):
            _LOGGER.debug("Detection HD image of %s: skipped, a newer image is shown", serial)
            return
        _LOGGER.debug("Detection HD image of %s: capturing a full-resolution live keyframe", serial)
        start = time.monotonic()

        async def fetch(_wait: bool) -> CameraImage:
            # A standalone camera: async_open_media passes wait=True, what this call does.
            # The P2P cap also over WebRTC: a later picture no longer shows the detection,
            # and the event thumbnail waits for this job.
            async with asyncio.timeout(capture_timeout(True)):
                return await station.async_event_image(
                    event, ImageSource.LIVE, full_resolution=True
                )

        try:
            image = await async_open_media(station, self._yield_media, fetch)
        except DeviceBusyError as err:
            _LOGGER.debug(
                "Detection HD image of %s: %s, in %.1f s",
                serial,
                _busy_reason(err),
                _elapsed(start),
            )
            return
        except (EufySecurityError, TimeoutError) as err:
            _LOGGER.debug(
                "Detection HD image of %s: capture failed (%s), in %.1f s",
                serial,
                errors.failure_reason(err),
                _elapsed(start),
            )
            return
        _LOGGER.debug(
            "Detection HD image of %s: fetched %s (%d bytes) in %.1f s, decode started",
            serial,
            _picture_size(image),
            len(image.data),
            _elapsed(start),
        )
        start = time.monotonic()
        jpeg = (
            image.data
            if image.is_jpeg
            else await async_keyframe_to_jpeg(
                ffmpeg_command(self._hass),
                image.data,
                image.codec,
                FFMPEG_DECODE_TIMEOUT_SECONDS,
            )
        )
        current = (
            not self._stopped
            and not _shows_standalone_hd(camera, when)
            and self._still_current(camera, occurrence, when, True, seq)
        )
        _log_decode(device_sn, jpeg, start, current=current)
        if jpeg is None:
            return
        _LOGGER.debug(
            "Detection HD image of %s: %s, %.1f s after the detection",
            serial,
            _picture_size(image),
            (_host_now_ms() - when) / 1000,
        )
        if current:
            self._store(
                camera,
                device_sn,
                jpeg,
                StillSource.DETECTION_LIVE,
                when,
                occurrence,
                kind=_event_kind(event),
                seq=seq,
            )

    def _standalone_live_done(
        self, station: Station, camera: _CameraStill, device_sn: str, when: int
    ) -> None:
        """After a standalone camera's capture: queue the one owed, else settle."""
        tried = camera.standalone_live_tried_ms
        camera.standalone_live_tried_ms = when if tried is None else max(tried, when)
        camera.standalone_live_running_ms = None
        if camera.standalone_live_again and not self._stopped:
            camera.standalone_live_again = False
            camera.standalone_live_queued = True
            _LOGGER.debug(
                "Detection HD image for %s: capture queued for a later detection",
                redact_serial(device_sn),
            )
            self._enqueue(station, _STANDALONE_LIVE_JOB, device_sn)
            return
        camera.standalone_live_again = False
        _settle_standalone(camera)

    @staticmethod
    def _drop_standalone(camera: _CameraStill, device_sn: str, reason: str) -> None:
        """Drop a standalone camera's owed fetch, its timer and an owed capture, if any."""
        if camera.cancel_standalone_thumbnail is not None:
            _LOGGER.debug(
                "Standalone event image for %s: owed fetch cancelled, %s",
                redact_serial(device_sn),
                reason,
            )
            camera.cancel_standalone_thumbnail()
            camera.cancel_standalone_thumbnail = None
        camera.standalone_live_again = False
        camera.standalone_event = None

    @staticmethod
    def _shows_trigger_frame_of(camera: _CameraStill, occurrence: str | None) -> bool:
        """Whether the camera already shows the trigger frame of this occurrence."""
        return (
            occurrence is not None
            and camera.occurrence == occurrence
            and camera.source is StillSource.TRIGGER_FRAME
        )

    @staticmethod
    def _newer_pending(
        camera: _CameraStill, occurrence: str | None, when: int, authenticated: bool
    ) -> bool:
        """Whether another detection, no older than this one, waits for the worker.

        A genuine detection waiting always comes first for an unauthenticated one, and
        an unauthenticated one waiting never holds back a genuine one.
        """
        pending = camera.pending
        if pending is None:
            return False
        if pending.authenticated != authenticated:
            return pending.authenticated
        if camera.pending_time_ms < when:
            return False
        return occurrence is None or pending.dedupe_key != occurrence

    @staticmethod
    def _still_current(
        camera: _CameraStill, occurrence: str | None, when: int, authenticated: bool, seq: int
    ) -> bool:
        """Whether a result for the detection (``occurrence``, ``when``) may be shown.

        An unauthenticated result never lands while a genuine detection waits, and a
        genuine result always replaces an image an unauthenticated push brought. A
        pressed image is replaced only by a detection accepted after the press (its
        arrival counter ``seq`` is greater), an unauthenticated one included.
        """
        if not authenticated and camera.pending is not None and camera.pending.authenticated:
            return False
        if camera.shown_on_demand:
            return seq > camera.shown_seq
        if camera.image is None or camera.source is StillSource.LIVE:
            return True
        if occurrence is not None and occurrence == camera.occurrence:
            return True
        if authenticated and not camera.shown_authenticated:
            return True
        shown_ms = _shown_event_time_ms(camera)
        return shown_ms is None or when >= shown_ms

    def _store(
        self,
        camera: _CameraStill,
        device_sn: str,
        image: bytes,
        source: StillSource,
        when: int | None,
        occurrence: str | None,
        *,
        authenticated: bool = True,
        seq: int,
        on_demand: bool = False,
        recorded_time: datetime | None = None,
        kind: str | None = None,
        record_id: int | None = None,
        save_history: bool = True,
    ) -> None:
        """Show ``image`` and hand it to the cache and the history.

        ``kind`` names a detection's class for the history; None is ``live`` for a live
        image and ``event`` for any other. ``record_id`` is the detection's history row,
        noted so its recording's video takes the still's name.
        """
        _LOGGER.debug(
            "Camera %s now shows its %s (%d bytes), was %s",
            redact_serial(device_sn),
            source.value,
            len(image),
            camera.source.value if camera.source is not None else None,
        )
        self._live_skip_logged.pop(device_sn, None)
        camera.image = image
        camera.source = source
        camera.event_time_ms = when
        camera.occurrence = occurrence
        camera.shown_authenticated = authenticated
        camera.shown_seq = seq
        camera.shown_on_demand = on_demand
        camera.recorded_time = recorded_time
        camera.shown_record_id = record_id
        now = _utcnow()
        if camera.stored_time is not None and now <= camera.stored_time:
            # A wall clock stepped back, or two stores within one tick: still a new value.
            now = camera.stored_time + _STORED_TIME_STEP
        camera.stored_time = now
        if source not in _LIVE_SOURCES:
            errors.delete_pictures_video_encrypted_issue(self._hass, self._entry, device_sn)
        if self._cache is not None:
            self._cache.async_save(
                still_cache.still_key(device_sn, CAMERA_STILL_NAME), image, _still_meta(camera)
            )
        if save_history and self._history is not None:
            self._history.async_save(
                device_sn,
                image,
                _still_moment(camera, now),
                _history_kind(source, kind),
                record_id=record_id,
            )
        async_dispatcher_send(self._hass, image_signal(self._entry.entry_id, device_sn))

    def _video_encrypted(self, device_sn: str, what: str) -> None:
        """Keep the shown image of a picture Video Encryption protects; raise the camera's
        repair issue."""
        _LOGGER.debug(
            "%s of %s: protected by Video Encryption, keeping the image",
            what,
            redact_serial(device_sn),
        )
        # Unload clears the entry's issues before this manager stops.
        if not self._stopped and self._entry.state is not ConfigEntryState.UNLOAD_IN_PROGRESS:
            errors.raise_pictures_video_encrypted_issue(self._hass, self._entry, device_sn)

    @callback
    def async_restore(self, stills: Mapping[str, tuple[bytes, Mapping[str, Any]]]) -> None:
        """Show the stills the cache kept, before any entity or detection reads them.

        A restored still ranks like the one it was: a detection older than its detection
        is still ignored. A still with metadata this module cannot read is skipped.
        """
        for key, (image, meta) in stills.items():
            device_sn, _, name = key.partition(".")
            if name != CAMERA_STILL_NAME or device_sn in self._cameras:
                continue
            camera = _restored_still(image, meta)
            if camera is None:
                _LOGGER.debug("Cached still of %s unreadable, skipped", redact_serial(device_sn))
                continue
            self._cameras[device_sn] = camera
            _LOGGER.debug(
                "Camera %s restored its %s (%d bytes) from the cache",
                redact_serial(device_sn),
                camera.source.value if camera.source is not None else None,
                len(image),
            )


def _shows_standalone_hd(camera: _CameraStill, when: int) -> bool:
    """Whether the camera shows a standalone detection's HD image no older than ``when``."""
    return (
        camera.source is StillSource.DETECTION_LIVE
        and camera.event_time_ms is not None
        and camera.event_time_ms >= when
    )


def _settle_standalone(camera: _CameraStill) -> None:
    """Forget a standalone camera's detection once no fetch or capture is owed for it."""
    if (
        not camera.standalone_queued
        and camera.cancel_standalone_thumbnail is None
        and not camera.standalone_live_queued
        and camera.standalone_live_running_ms is None
        and not camera.standalone_live_again
    ):
        camera.standalone_event = None


def _picture_size(image: CameraImage) -> str:
    """A live image's picture size for the log, as the library read it."""
    if image.width is None or image.height is None:
        return "size unknown"
    return f"{image.width}x{image.height}"


def _event_kind(event: SecurityEvent) -> str:
    """A detection's class for the history file name; ``event`` when it has none."""
    return detections.detection_event_type(event) or "event"


def _history_kind(source: StillSource, kind: str | None) -> str:
    if kind is not None:
        return kind
    return "live" if source is StillSource.LIVE else "event"


def _shown_event_time_ms(camera: _CameraStill) -> int | None:
    """The chronological position of the shown detection or automatic recording.

    Manual refreshes retain their existing arrival-order semantics.
    """
    if camera.event_time_ms is not None:
        return camera.event_time_ms
    if not camera.shown_on_demand and camera.recorded_time is not None:
        return round(camera.recorded_time.timestamp() * 1000)
    return None


def _still_moment(camera: _CameraStill, stored: datetime) -> datetime:
    """The moment a still shows: the detection's time, the recording's start, else its arrival."""
    if camera.event_time_ms is not None:
        return dt_util.utc_from_timestamp(camera.event_time_ms / 1000)
    if camera.recorded_time is not None:
        return camera.recorded_time
    return stored


def _still_meta(camera: _CameraStill) -> dict[str, Any]:
    """What the cache keeps next to a camera's still to show and rank it again."""
    return {
        "source": camera.source.value if camera.source is not None else None,
        "event_time_ms": camera.event_time_ms,
        "occurrence": camera.occurrence,
        "authenticated": camera.shown_authenticated,
        "on_demand": camera.shown_on_demand,
        "recorded_time": _iso(camera.recorded_time),
        "stored_time": _iso(camera.stored_time),
    }


def _restored_still(image: bytes, meta: Mapping[str, Any]) -> _CameraStill | None:
    """A camera's still as the cache kept it; None when the metadata does not read."""
    try:
        source = StillSource(meta["source"])
        event_time_ms = meta.get("event_time_ms")
        occurrence = meta.get("occurrence")
        if event_time_ms is not None and not isinstance(event_time_ms, int):
            return None
        if occurrence is not None and not isinstance(occurrence, str):
            return None
        stored_time = _parse_iso(meta.get("stored_time"))
        recorded_time = _parse_iso(meta.get("recorded_time"))
    except KeyError, TypeError, ValueError:
        return None
    if stored_time is None:
        return None
    camera = _CameraStill(
        image=image,
        source=source,
        event_time_ms=event_time_ms,
        occurrence=occurrence,
        shown_authenticated=meta.get("authenticated") is not False,
        shown_on_demand=meta.get("on_demand") is True,
        recorded_time=recorded_time,
        stored_time=stored_time,
    )
    # The shown detection keeps its ordering mark, on the channel it came from.
    if camera.shown_authenticated:
        camera.newest_ms, camera.newest_occurrence = event_time_ms, occurrence
    else:
        camera.newest_unauthenticated_ms = event_time_ms
        camera.newest_unauthenticated_occurrence = occurrence
    return camera


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_iso(value: object) -> datetime | None:
    """An aware datetime from the cache's ISO text; None for None, raises for anything else."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(value)
    parsed = dt_util.parse_datetime(value)
    if parsed is None or parsed.tzinfo is None:
        raise ValueError(value)
    return parsed


def _log_decode(device_sn: str, jpeg: bytes | None, start: float, *, current: bool) -> None:
    """Log a keyframe decode's outcome and duration; a stale JPEG is named superseded."""
    serial = redact_serial(device_sn)
    if jpeg is None:
        _LOGGER.debug(
            "Decode for %s failed in %.1f s, keeping the current image", serial, _elapsed(start)
        )
    elif current:
        _LOGGER.debug(
            "Decode for %s ok, %d bytes of JPEG in %.1f s", serial, len(jpeg), _elapsed(start)
        )
    else:
        _LOGGER.debug(
            "Decode for %s ok, %d bytes of JPEG in %.1f s, superseded by a newer detection",
            serial,
            len(jpeg),
            _elapsed(start),
        )


def _resolve(done: asyncio.Future[None] | None) -> None:
    """Mark a requester's future done, once."""
    if done is not None and not done.done():
        done.set_result(None)


def _ignored(device_sn: str, reason: str) -> None:
    """Log why a camera's detection request was ignored; the reason names no identifier."""
    _LOGGER.debug("Snapshot request for %s ignored: %s", redact_serial(device_sn), reason)


def _local_time(value: str | None, zone: tzinfo) -> datetime | None:
    """A standalone camera's still time, local to ``zone``, as an aware time; None when it
    does not parse. The value is never logged.
    """
    if value is None:
        return None
    try:
        parsed = dt_util.parse_datetime(value)
    except ValueError:
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zone)
    return parsed


def _mains_powered(station: Station, device_sn: str) -> bool:
    """Whether the camera is known to be mains-powered, so that one more look wakes nothing.

    Neither answer tells alone. ``connects_on_demand`` is False too for a battery model the
    library has no settings of, whose ``has_battery`` is None (unknown): only its False
    counts. That one is False too for a battery device whose level is a voltage.
    """
    return not station.connects_on_demand and station.has_battery(device_sn) is False


def _offers_trigger_frame(station: Station, device_sn: str) -> bool:
    """Whether ``station`` serves a trigger frame of ``device_sn`` (``Station.image_sources``);
    True for a device it cannot address, whose fetch then raises."""
    try:
        return ImageSource.TRIGGER_FRAME in station.image_sources(device_sn)
    except UnsupportedError:
        return True


def _elapsed(start: float) -> float:
    """Seconds since ``start`` on the real monotonic clock, for a DEBUG duration."""
    return time.monotonic() - start


def _host_now_ms() -> int:
    """The host's time in ms, for a detection whose own time the library rejected."""
    return int(time.time() * 1000)
