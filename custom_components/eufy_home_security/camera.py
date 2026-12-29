"""One camera entity per camera, showing a still of its own latest detection.

The image is the snapshot manager's (``snapshots.py``): the detection's thumbnail,
upgraded to the event's 4K trigger frame once HA's ffmpeg decoded it, or, with the
live-snapshot option on and no detection image yet, one live keyframe per cooldown.
A view serves what is cached and never waits on the station; a view of a camera
with no image may only schedule the live keyframe in the background.

Live video: a camera the library can open live on its station
(``Station.live_support`` not ``UNKNOWN``) carries ``CameraEntityFeature.STREAM`` and hands Home
Assistant a stable loopback MPEG-TS URL (``streaming.py``). Building that URL opens
nothing — the camera opens only when something actually connects to it — and
snapshots stay on ``async_camera_image``, never taken from the stream. A camera
without live support advertises no stream at all. The entity has no name of its
own, the camera is its device.

The camera entity is also the target of the ``eufy_home_security.capture_preset``
action: with a ``preset`` slot index it turns a pan/tilt
camera to that preset and takes a live image of the view, which lands on that
preset's image entity (``image.py``), never on the camera. The call returns at once;
a camera held by another capture, an unset slot or a model without presets raise a
translated error before anything is sent (``presets.PresetManager``).

Pan/tilt and zoom for camera cards: Home Assistant's camera entity has no PTZ feature,
so the camera entity carries three actions a card can call, as ONVIF's ``ptz`` does:
``pan_tilt`` (one step, as the step buttons), ``goto_preset`` (a one-off turn; the
live-view preset select is left as it is) and ``zoom`` (the live-view zoom one step in
or out, as the zoom number). A model without pan/tilt control refuses all three with
``pan_tilt_unsupported``, and ``zoom`` also needs the zoom capability (``ptz.py``).
Two more edit the camera's slots: ``save_preset`` stores the current view (the lowest
free slot, or ``preset`` to overwrite one; ``make_default`` also makes it the default)
and returns ``{"preset": index}`` when asked, and ``delete_preset`` clears a slot. Both
need pan/tilt control and presets.

``record`` saves a clip of the camera's live broadcast as an MP4 in the event history
(``history.py``, kind ``live``): ``duration`` seconds, else the Recording length option.
It shares a running live view, wakes a battery camera otherwise, and shows the camera
as recording while it runs; one clip per camera at a time. It responds with the file's
``media_content_id``, the clip's ``duration`` and whether it is ``complete``.
"""

from __future__ import annotations

import asyncio
import functools
import io
import logging
import math
import time
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, override

import probatio as vol
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.stream import Stream
from homeassistant.components.stream.const import RECORDER_PROVIDER
from homeassistant.core import (
    HassJob,
    HomeAssistant,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.util import dt as dt_util
from PIL import Image, UnidentifiedImageError

from eufy_home_security import (
    MIN_ZOOM,
    CaptureStoppedError,
    ClipWriter,
    EufySecurityError,
    LensView,
    MediaClip,
    PanTilt,
    SectionCallback,
    Station,
    StationState,
    entity_unique_id,
    redact_serial,
)

from . import (
    detections,
    errors,
    history,
    presets,
    ptz,
    runtime,
    small_images,
    snapshots,
    streaming,
)
from .const import (
    ATTR_COMPLETE,
    ATTR_DIRECTION,
    ATTR_DURATION,
    ATTR_IMAGE_UPDATED,
    ATTR_LIVE_TAKEN_OVER_AT,
    ATTR_MAKE_DEFAULT,
    ATTR_MEDIA_CONTENT_ID,
    ATTR_PRESET,
    ATTR_VIDEO_CODEC,
    CAMERA_FRAME_INTERVAL_SECONDS,
    CAMERA_GRID_KEY,
    CAMERA_KEY,
    CLIP_REMUX_TIMEOUT_SECONDS,
    CONF_RECORD_LENGTH,
    DEFAULT_RECORD_LENGTH_SECONDS,
    DOMAIN,
    MAX_RECORD_LENGTH_SECONDS,
    MIN_RECORD_LENGTH_SECONDS,
    PRESET_MAX_INDEX,
    SERVICE_CAPTURE_PRESET,
    SERVICE_DELETE_PRESET,
    SERVICE_GOTO_PRESET,
    SERVICE_PAN_TILT,
    SERVICE_RECORD,
    SERVICE_SAVE_PRESET,
    SERVICE_STOP_RECORDING,
    SERVICE_ZOOM,
    ZOOM_ACTION_STEP,
    ZOOM_IN,
    ZOOM_OUT,
    LensViewsMode,
)
from .coordinator import StationCoordinator
from .entity import (
    EufyDeviceEntity,
    EufyPushAvailability,
    EufyStationEntity,
    async_add_when_reported,
)
from .presets import PresetManager
from .snapshots import SnapshotManager, ffmpeg_command

if TYPE_CHECKING:
    from .runtime import EufyConfigEntry

_LOGGER = logging.getLogger(__name__)

# Images come from the manager's cache, so HA need not serialise entity updates.
PARALLEL_UPDATES = 0
# The history kind of a recorded live clip.
_LIVE_KIND = "live"


def _record_length(options: Mapping[str, Any]) -> int:
    """The Recording length option; the default for an unset or out-of-range value."""
    value = options.get(CONF_RECORD_LENGTH)
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and MIN_RECORD_LENGTH_SECONDS <= value <= MAX_RECORD_LENGTH_SECONDS
    ):
        return value
    return DEFAULT_RECORD_LENGTH_SECONDS


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a camera entity per paired device with detection entities; register its actions."""
    manager = entry.runtime_data.snapshots
    presets = entry.runtime_data.presets
    async_add_entities(
        EufyCamera(coordinator, device_sn, manager, presets)
        for coordinator in entry.runtime_data.coordinators.values()
        for device_sn, kind in detections.paired_device_kinds(coordinator.station).items()
        if detections.has_detection_entities(kind)
    )
    async_add_entities(
        EufyGridCamera(coordinator, serials, manager)
        for coordinator in entry.runtime_data.coordinators.values()
        if (serials := detections.grid_cameras(coordinator.station))
    )
    streams = runtime.streaming(entry)

    mode = detections.lens_views_mode(entry.options)
    _async_show_combined(hass, entry, mode)

    def _lens_camera(coordinator: StationCoordinator, device_sn: str, lens: LensView) -> Camera:
        if streams is not None:
            streams.async_add_lens(coordinator.station, device_sn, lens)
        if mode is LensViewsMode.SPLIT:
            _async_hide_combined(hass, device_sn)
        return EufyLensCamera(coordinator, device_sn, lens, manager)

    def _lists_lenses(station: Station, device_sn: str, _data: StationState) -> bool:
        return detections.has_lens_views(station, device_sn)

    # A station may report a camera's lens list only after the platforms are set up.
    for coordinator in entry.runtime_data.coordinators.values():
        if mode is LensViewsMode.COMBINED:
            break
        async_add_when_reported(
            entry,
            coordinator,
            [
                (
                    functools.partial(_lists_lenses, coordinator.station, device_sn),
                    functools.partial(_lens_camera, coordinator, device_sn, lens),
                )
                for device_sn, kind in detections.paired_device_kinds(coordinator.station).items()
                if detections.has_detection_entities(kind)
                for lens in (LensView.MAIN, LensView.SUB)
            ],
            async_add_entities,
        )
    # Once per platform load; each schema is the user input's only validation before
    # the manager's own checks.
    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_CAPTURE_PRESET,
        {vol.Required(ATTR_PRESET): _PRESET_INDEX},
        "async_capture_preset",
    )
    platform.async_register_entity_service(
        SERVICE_PAN_TILT,
        {vol.Required(ATTR_DIRECTION): vol.In(list(_DIRECTIONS))},
        "async_pan_tilt",
    )
    platform.async_register_entity_service(
        SERVICE_GOTO_PRESET,
        {vol.Required(ATTR_PRESET): _PRESET_INDEX},
        "async_goto_preset",
    )
    platform.async_register_entity_service(
        SERVICE_ZOOM,
        {vol.Required(ATTR_DIRECTION): vol.In([ZOOM_IN, ZOOM_OUT])},
        "async_zoom",
    )
    platform.async_register_entity_service(
        SERVICE_SAVE_PRESET,
        {
            vol.Optional(ATTR_PRESET): _PRESET_INDEX,
            vol.Optional(ATTR_MAKE_DEFAULT, default=False): cv.boolean,
        },
        "async_save_preset",
        supports_response=SupportsResponse.OPTIONAL,
    )
    platform.async_register_entity_service(
        SERVICE_DELETE_PRESET,
        {vol.Required(ATTR_PRESET): _PRESET_INDEX},
        "async_delete_preset",
    )
    platform.async_register_entity_service(
        SERVICE_RECORD,
        {vol.Optional(ATTR_DURATION): _RECORD_SECONDS},
        "async_record",
        supports_response=SupportsResponse.OPTIONAL,
    )
    platform.async_register_entity_service(SERVICE_STOP_RECORDING, None, "async_stop_recording")


# A slot index as every preset action takes it.
_PRESET_INDEX = vol.All(vol.Coerce(int), vol.Range(min=0, max=PRESET_MAX_INDEX))
# The record action's duration in seconds.
_RECORD_SECONDS = vol.All(
    vol.Coerce(int), vol.Range(min=MIN_RECORD_LENGTH_SECONDS, max=MAX_RECORD_LENGTH_SECONDS)
)
# What a capture may take beyond its duration: the library's start bound and the remux.
_RECORD_MARGIN_SECONDS = 60 + CLIP_REMUX_TIMEOUT_SECONDS

# The pan_tilt action's direction values.
_DIRECTIONS: dict[str, PanTilt] = {
    "left": PanTilt.LEFT,
    "right": PanTilt.RIGHT,
    "up": PanTilt.UP,
    "down": PanTilt.DOWN,
}


_LENS_KEYS = tuple(f"{CAMERA_KEY}_{lens.value}" for lens in (LensView.MAIN, LensView.SUB))


@callback
def _async_hide_combined(hass: HomeAssistant, device_sn: str) -> None:
    """Hide the combined camera of ``device_sn``, which gets a camera per lens; it keeps its
    detections and stills. One the user hid stays the user's."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        CAMERA_DOMAIN, DOMAIN, entity_unique_id(device_sn, CAMERA_KEY)
    )
    if entity_id is not None and registry.entities[entity_id].hidden_by is None:
        registry.async_update_entity(entity_id, hidden_by=er.RegistryEntryHider.INTEGRATION)


@callback
def _async_show_combined(hass: HomeAssistant, entry: EufyConfigEntry, mode: LensViewsMode) -> None:
    """Undo what another Two-lens cameras choice left in the registry: show the combined
    cameras Split hid, and forget the lens cameras Combined builds none of."""
    registry = er.async_get(hass)
    for row in er.async_entries_for_config_entry(registry, entry.entry_id):
        if row.domain != CAMERA_DOMAIN:
            continue
        _, _, key = row.unique_id.partition("_")
        if key in _LENS_KEYS and mode is LensViewsMode.COMBINED:
            registry.async_remove(row.entity_id)
        elif (
            key == CAMERA_KEY
            and mode is not LensViewsMode.SPLIT
            and row.hidden_by is er.RegistryEntryHider.INTEGRATION
        ):
            registry.async_update_entity(row.entity_id, hidden_by=None)


# One camera's place in the still of all cameras, in pixels.
_TILE = (640, 360)


def _grid_still(images: list[bytes | None]) -> bytes:
    """The cameras' stills in the grid of the live view, black where one has none."""
    side = max(2, math.ceil(math.sqrt(len(images))))
    still = Image.new("RGB", (_TILE[0] * side, _TILE[1] * side))
    for index, data in enumerate(images):
        if data is None:
            continue
        try:
            with Image.open(io.BytesIO(data)) as image:
                image.draft("RGB", _TILE)
                # A still of both lenses stacked: the grid shows the fixed one, on top.
                height = image.height // 2 if image.height > image.width else image.height
                tile = image.crop((0, 0, image.width, height)).convert("RGB").resize(_TILE)
        except OSError, UnidentifiedImageError:
            continue
        still.paste(tile, (index % side * _TILE[0], index // side * _TILE[1]))
    out = io.BytesIO()
    still.save(out, "JPEG", quality=80)
    return out.getvalue()


def _lens_still(data: bytes, lens: LensView) -> bytes:
    """The part of a camera's still that shows ``lens``: a still of both lenses stacked has
    the fixed one on top. Any other still as it is."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.height <= image.width:
                return data
            half = image.height // 2
            top = 0 if lens is LensView.MAIN else half
            part = image.crop((0, top, image.width, top + half)).convert("RGB")
    except OSError, UnidentifiedImageError:
        return data
    out = io.BytesIO()
    part.save(out, "JPEG", quality=85)
    return out.getvalue()


# How often a view without viewers is opened for a new still, how old the last must be,
# and when the first is taken after the start.
_STILL_INTERVAL = timedelta(hours=1)
_STILL_MIN_AGE = 60.0
_STILL_START_DELAY = 20.0
# Seconds of video before the frame: a grid first shows cameras that are still loading.
_STILL_SKIP = 3
_STILL_CLOSE_POLLS = 12
_STILL_TIMEOUT = 30
# One still at a time: each takes one of the station's few live views.
_STILL_LOCK = asyncio.Lock()


async def _async_stream_frame(hass: HomeAssistant, url: str) -> bytes | None:
    """One frame of the live stream at ``url`` as a JPEG; None when it gave none."""
    process = await asyncio.create_subprocess_exec(
        *ffmpeg_command(hass),
        *("-loglevel", "quiet", "-i", url, "-ss", str(_STILL_SKIP), "-frames:v", "1"),
        *("-vf", "scale=1280:-2", "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1"),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(_STILL_TIMEOUT):
            image, _ = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return image or None


class _ExtraLiveView(Camera):
    """A live view beside the cameras' own, streamed under a key of its own.

    Its still is a frame of the view itself, taken when a viewer opens it, and hourly while
    nobody watches a camera unless a camera it shows may run on a battery.
    """

    _attr_brand = "eufy"
    _attr_supported_features = CameraEntityFeature.STREAM
    _attr_frame_interval = CAMERA_FRAME_INTERVAL_SECONDS
    _key: str
    # The cameras the view shows.
    _shows: tuple[str, ...] = ()
    _station: Station
    # A picture of the view itself, and when it was taken (epoch seconds).
    _still: bytes | None = None
    _still_at: float = 0.0
    _taking = False
    # Set at the entity's removal: a read still waiting then takes no picture.
    _removed = False

    async def async_pan_tilt(self, direction: str) -> None:
        """The ``pan_tilt`` action: refused; the camera's own entity turns it."""
        raise errors.pan_tilt_unsupported()

    async def _refuse_pan_tilt(self, **_: Any) -> ServiceResponse:
        """The preset actions belong to the camera's own entity."""
        raise errors.pan_tilt_unsupported()

    async def async_zoom(self, direction: str) -> None:
        """The ``zoom`` action: refused; the camera's own entity zooms."""
        raise errors.zoom_unsupported()

    async_capture_preset = async_goto_preset = _refuse_pan_tilt
    async_save_preset = async_delete_preset = _refuse_pan_tilt

    async def async_record(self, duration: int | None = None) -> ServiceResponse:
        """The ``record`` action: refused; the camera's own entity records."""
        raise errors.recording_unsupported()

    async def async_stop_recording(self) -> None:
        """The ``stop_recording`` action: nothing records here."""

    def _still_path(self) -> Path:
        return Path(self.hass.config.cache_path(f"{DOMAIN}_views")) / f"{self._key}.jpg"

    def _read_still(self) -> tuple[bytes, float] | None:
        try:
            path = self._still_path()
            return path.read_bytes(), path.stat().st_mtime
        except OSError:
            return None

    def _write_still(self, image: bytes) -> None:
        path = self._still_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        part.write_bytes(image)
        part.replace(path)

    async def _async_take_still(
        self, _now: datetime | None = None, *, viewed: bool = False
    ) -> None:
        """Keep a picture of the live view: of the running one after a viewer opened it
        (``viewed``), else of one opened for it, only while nobody watches any camera."""
        if self._taking or time.time() - self._still_at < _STILL_MIN_AGE:
            return
        self._taking = True
        try:
            async with _STILL_LOCK:
                registry = streaming.stream_registry(self.hass)
                # The read of the still before this one may not have closed yet.
                for _ in range(0 if viewed else _STILL_CLOSE_POLLS):
                    if not registry.watching:
                        break
                    await asyncio.sleep(0.5)
                if self._removed or not self.available or (registry.watching and not viewed):
                    return
                if viewed and not registry.watched(self._key):
                    return
                image = await _async_stream_frame(
                    self.hass, streaming.stream_url(self.hass, self._key)
                )
            if image:
                self._still, self._still_at = image, time.time()
                await self.hass.async_add_executor_job(self._write_still, image)
        except (HomeAssistantError, OSError, TimeoutError) as err:
            _LOGGER.debug("No still of a live view: %s", type(err).__name__)
        finally:
            self._taking = False
            if not self._removed:
                self._async_on_streaming()

    @override
    async def stream_source(self) -> str | None:
        """The view's live MPEG-TS URL; a viewer's request, as a camera's."""
        streaming.stream_registry(self.hass).ask(self._key)
        return streaming.stream_url(self.hass, self._key)

    @override
    async def async_create_stream(self) -> Stream | None:
        """The HLS stream, asked for by a viewer or a recording."""
        streaming.stream_registry(self.hass).ask(self._key)
        return await super().async_create_stream()

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the view's viewers and keep its still fresh until the entity is removed."""
        await super().async_added_to_hass()
        self._removed = False
        self.async_on_remove(lambda: setattr(self, "_removed", True))
        if (kept := await self.hass.async_add_executor_job(self._read_still)) is not None:
            self._still, self._still_at = kept
        if self._wired():
            self.async_on_remove(
                async_track_time_interval(self.hass, self._async_take_still, _STILL_INTERVAL)
            )
            if time.time() - self._still_at > _STILL_INTERVAL.total_seconds():
                self.async_on_remove(
                    async_call_later(self.hass, _STILL_START_DELAY, HassJob(self._async_take_still))
                )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, streaming.streaming_signal(self._key), self._async_on_streaming
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, streaming.taken_over_signal(self._key), self._async_on_taken_over
            )
        )

    def _wired(self) -> bool:
        """Whether every camera of the view is known to have no battery to drain."""
        return all(self._station.has_battery(serial) is False for serial in self._shows)

    async def _async_on_taken_over(self) -> None:
        """Another view ended this one: stop the HLS worker, as a camera does."""
        if self.stream is not None:
            await self.stream.stop()

    @callback
    def _async_on_streaming(self) -> None:
        """The state is Streaming while a viewer watches; the still's own read is none."""
        if self._taking:
            return
        self._attr_is_streaming = streaming.is_watched(self.hass, self._key)
        self.async_write_ha_state()
        if self._attr_is_streaming:
            self.hass.async_create_background_task(
                self._async_take_still(viewed=True), f"{DOMAIN} still of a live view"
            )


class EufyGridCamera(EufyStationEntity, _ExtraLiveView):
    """Every camera of an NVR in one live view, which the NVR composes itself."""

    _attr_name = "All cameras"

    def __init__(
        self, coordinator: StationCoordinator, serials: tuple[str, ...], manager: SnapshotManager
    ) -> None:
        super().__init__(coordinator, CAMERA_GRID_KEY)
        Camera.__init__(self)
        self._shows = serials
        self._station = coordinator.station
        self._manager = manager
        self._key = streaming.grid_key(coordinator.station)

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """The view's own still; before one, the cameras' cached stills side by side."""
        if self._still is not None:
            return self._still
        images = [self._manager.image_for(serial) for serial in self._shows]
        if not any(images):
            return None
        return await self.hass.async_add_executor_job(_grid_still, images)


class EufyLensCamera(EufyPushAvailability, EufyDeviceEntity, _ExtraLiveView):
    """The fixed or the moving lens of a two-lens camera on its own."""

    def __init__(
        self,
        coordinator: StationCoordinator,
        device_sn: str,
        lens: LensView,
        manager: SnapshotManager,
    ) -> None:
        super().__init__(coordinator, device_sn, f"{CAMERA_KEY}_{lens.value}")
        Camera.__init__(self)
        self._attr_name = "Fixed lens" if lens is LensView.MAIN else "Moving lens"
        self._shows = (device_sn,)
        self._station = coordinator.station
        self._lens = lens
        self._manager = manager
        self._key = streaming.lens_key(device_sn, lens)

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """The lens's own still; before one, its part of the camera's cached still."""
        if self._still is not None:
            return self._still
        image = self._manager.image_for(self._shows[0])
        if image is None:
            return None
        return await self.hass.async_add_executor_job(_lens_still, image, self._lens)


class EufyCamera(EufyPushAvailability, EufyDeviceEntity, small_images.SmallImageSource, Camera):
    """A camera's latest detection still; available while its station's session is up."""

    _attr_name = None
    _attr_brand = "eufy"
    _attr_frame_interval = CAMERA_FRAME_INTERVAL_SECONDS
    # A new value per still: history would store one attributes row per image.
    _unrecorded_attributes = frozenset({ATTR_IMAGE_UPDATED, ATTR_LIVE_TAKEN_OVER_AT})

    def __init__(
        self,
        coordinator: StationCoordinator,
        device_sn: str,
        manager: SnapshotManager,
        presets: PresetManager,
    ) -> None:
        super().__init__(coordinator, device_sn, CAMERA_KEY)
        Camera.__init__(self)
        self._serial = device_sn
        self._manager = manager
        self._presets = presets
        # Set by stop_recording: ends the running record action's capture.
        self._record_stop: asyncio.Event | None = None
        self._taken_over_at: datetime | None = None
        # Per instance, never at class scope: only a camera the library can open live
        # on its station advertises a stream, so Home Assistant never offers a live
        # view the library would refuse to open.
        if detections.has_live_stream(coordinator.station, device_sn):
            self._attr_supported_features = CameraEntityFeature.STREAM
        # Only where the library takes a live image of the camera (has_live_image).
        self._live_image = detections.has_live_image(coordinator.station, device_sn)

    @override
    async def stream_source(self) -> str | None:
        """The camera's live MPEG-TS URL, or None when this model has no live stream.

        A single string build: no I/O, no await of the station, no registry read. Home
        Assistant bounds this at ten seconds and asks for it on every WebRTC offer and
        when the entity is added, so it must be cheap and stable. Constructing the URL
        opens nothing — the camera opens only when something connects to it.

        Counts as a viewer's request (``StreamRegistry.ask``): a redial of go2rtc or the
        stream worker uses the URL it has. ``async_handle_async_webrtc_offer`` cannot be
        the place: Home Assistant takes a camera that overrides it for a native one.
        """
        if not self.supported_features & CameraEntityFeature.STREAM:
            return None
        streaming.stream_registry(self.hass).ask(self._serial)
        return streaming.stream_url(self.hass, self._serial)

    @override
    async def async_create_stream(self) -> Stream | None:
        """The HLS stream, asked for by a viewer or by ``camera.record``.

        Home Assistant keeps the stream, so only the first request reads the URL. The
        stream's outputs tell a viewer from a recording once it dials.
        """
        stream = await super().async_create_stream()
        streaming.stream_registry(self.hass).ask(self._serial, stream)
        return stream

    async def async_capture_preset(self, preset: int) -> None:
        """The ``capture_preset`` action: start the preset capture and return at once.

        The same path as the slot's "Capture preset n" button. A model without presets
        raises ``presets_unsupported``, a camera without a preset picture
        ``preset_image_unsupported``, an unset slot ``preset_not_set``, a camera held
        by another capture ``capture_in_progress``; nothing is sent in any of them.
        """
        self._presets.async_request_preset(self.coordinator.station, self._serial, preset)

    async def async_pan_tilt(self, direction: str) -> None:
        """The ``pan_tilt`` action: one step, as the step buttons."""
        if not detections.has_pan_tilt_control(self.coordinator.station, self._serial):
            raise errors.pan_tilt_unsupported()
        await ptz.async_pan_tilt(
            self.coordinator, self._serial, _DIRECTIONS[direction], SERVICE_PAN_TILT
        )

    async def async_goto_preset(self, preset: int) -> None:
        """The ``goto_preset`` action: turn to slot ``preset`` once, at the receipt.

        A model without presets raises ``presets_unsupported`` and a slot the last read
        showed unset ``preset_not_set``, both before sending.
        """
        self._require_presets()
        station = self.coordinator.station
        if station.presets(self._serial) is not None and preset not in presets.enabled_indexes(
            station, self._serial
        ):
            raise errors.preset_not_set(preset)
        await ptz.async_goto_preset(self.coordinator, self._serial, preset, SERVICE_GOTO_PRESET)

    async def async_save_preset(
        self, preset: int | None = None, make_default: bool = False
    ) -> ServiceResponse:
        """The ``save_preset`` action: store the current view; responds with its slot.

        Without ``preset`` the lowest free slot; with it, that slot is overwritten.
        """
        self._require_presets()
        index = await ptz.async_save_preset(
            self.coordinator,
            self._serial,
            self._presets,
            preset=preset,
            make_default=make_default,
            name=SERVICE_SAVE_PRESET,
        )
        return {ATTR_PRESET: index}

    async def async_delete_preset(self, preset: int) -> None:
        """The ``delete_preset`` action: clear slot ``preset``.

        A slot the last read showed unset raises ``preset_not_set`` before sending.
        """
        self._require_presets()
        station = self.coordinator.station
        if station.presets(self._serial) is not None and preset not in presets.enabled_indexes(
            station, self._serial
        ):
            raise errors.preset_not_set(preset)
        await ptz.async_delete_preset(
            self.coordinator, self._serial, self._presets, preset, SERVICE_DELETE_PRESET
        )

    def _require_presets(self) -> None:
        """Refuse a preset action on a model without pan/tilt control or presets."""
        if not detections.has_pan_tilt_control(self.coordinator.station, self._serial):
            raise errors.pan_tilt_unsupported()
        if not detections.has_preset_entities(self.coordinator.station, self._serial):
            raise errors.presets_unsupported()

    async def async_zoom(self, direction: str) -> None:
        """The ``zoom`` action: the live-view zoom one step in or out, within 1x and the
        model's largest zoom (``Station.max_zoom``)."""
        streams = runtime.streaming(self.coordinator.config_entry)
        if not detections.has_pan_tilt_control(self.coordinator.station, self._serial):
            raise errors.pan_tilt_unsupported()
        if (
            not detections.has_zoom(self.coordinator.station, self._serial)
            or streams is None
            or not streams.has_camera(self._serial)
        ):
            raise errors.zoom_unsupported()
        step = ZOOM_ACTION_STEP if direction == ZOOM_IN else -ZOOM_ACTION_STEP
        top = self.coordinator.station.max_zoom(self._serial)
        zoom = min(top, max(MIN_ZOOM, streams.live_zoom(self._serial) + step))
        await ptz.async_set_live_zoom(self.coordinator, self._serial, zoom, SERVICE_ZOOM)

    async def async_record(self, duration: int | None = None) -> ServiceResponse:
        """The ``record`` action: ``duration`` seconds of the live stream into the history.

        Refused before anything opens with the history off, on a camera without a live
        stream, or while this camera records. A capture whose stream ended early is
        kept with ``complete`` False.
        """
        entry = self.coordinator.config_entry
        events = entry.runtime_data.history
        if not events.enabled:
            raise errors.recording_needs_history()
        streams = runtime.streaming(entry)
        broadcast = streams.broadcast(self._serial) if streams is not None else None
        if broadcast is None:
            raise errors.recording_unsupported()
        if self._attr_is_recording:
            raise errors.recording_in_progress()
        seconds = duration if duration is not None else _record_length(entry.options)
        stop = asyncio.Event()

        async def produce(write: ClipWriter, _on_section: SectionCallback) -> MediaClip:
            # A live capture ends at a video-codec change: one section.
            return await broadcast.async_capture(seconds, write, stop=stop)

        self._record_stop = stop
        self._attr_is_recording = True
        self.async_write_ha_state()
        try:
            async with asyncio.timeout(seconds + _RECORD_MARGIN_SECONDS):
                saved = await events.async_save_clip(self._serial, produce, kind=_LIVE_KIND)
        except CaptureStoppedError as err:
            raise errors.recording_stopped_empty() from err
        except EufySecurityError as err:
            # Behind a HomeBase the camera's name; a standalone camera (the station) by the action.
            raise errors.recording_failed_to_capture(
                err,
                target=errors.device_display_name(self.coordinator, self._serial) or SERVICE_RECORD,
                station_name=errors.station_display_name(self.coordinator),
            ) from err
        except (history.ClipStoreError, OSError, TimeoutError) as err:
            # The type only: an OSError's text carries the clip's path and camera name.
            _LOGGER.warning(
                "A clip of %s could not be saved to the event history (%s)",
                redact_serial(self._serial),
                type(err).__name__,
            )
            raise errors.recording_failed() from err
        finally:
            self._record_stop = None
            self._attr_is_recording = False
            self.async_write_ha_state()
        return {
            ATTR_MEDIA_CONTENT_ID: history.media_content_id(self.hass, saved.path),
            ATTR_DURATION: saved.clip.duration_s,
            ATTR_COMPLETE: saved.clip.complete,
        }

    async def async_stop_recording(self) -> None:
        """The ``stop_recording`` action: end this camera's running clip now.

        The ``record`` call saves the part recorded so far and answers ``complete``
        True; refused when the camera records no clip.
        """
        if self._record_stop is None:
            raise errors.recording_not_running()
        self._record_stop.set()

    @override
    async def async_added_to_hass(self) -> None:
        """Follow this camera's image changes and live viewers until the entity is removed."""
        await super().async_added_to_hass()
        # Home Assistant read the URL to pick a WebRTC provider: no viewer asked.
        streaming.stream_registry(self.hass).asked.pop(self._serial, None)
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                snapshots.image_signal(self.coordinator.config_entry.entry_id, self._serial),
                self._async_on_image,
            )
        )
        self._attr_is_streaming = streaming.is_watched(self.hass, self._serial)
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, streaming.streaming_signal(self._serial), self._async_on_streaming
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, streaming.taken_over_signal(self._serial), self._async_on_taken_over
            )
        )

    async def _async_on_taken_over(self) -> None:
        """Another camera's view ends this one: say so to the card, stop the HLS worker.

        Else the worker redials after its backoff, and a viewer who comes back meanwhile
        waits that backoff out. The next request starts it again. A running
        ``camera.record`` keeps it: the stop would lose the file.
        """
        self._taken_over_at = dt_util.utcnow()
        self.async_write_ha_state()
        if self.stream is not None and RECORDER_PROVIDER not in self.stream.outputs():
            await self.stream.stop()

    @callback
    def _async_on_streaming(self) -> None:
        """A viewer started or the last one left: the state is Streaming while one watches."""
        self._attr_is_streaming = streaming.is_watched(self.hass, self._serial)
        self.async_write_ha_state()

    @callback
    def _async_on_image(self) -> None:
        """A new image: write the state; ``image_updated`` makes every image a new state."""
        self.async_write_ha_state()

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """The shown image's tier and times and the video codec; never a path, serial or
        record id.

        ``triggered_at`` is the detection's own time, or, for a refreshed image, the
        start of the recording it came from. ``image_updated`` is when the image was
        stored and differs for every stored image, the same picture fetched again
        included. A camera with no image has neither ``image_source`` nor
        ``image_updated``, and Home Assistant answers its image request with an error.
        ``video_codec`` is the codec of the camera's latest keyframe in this run, absent
        before any; the card picks its player by it.
        """
        attributes: dict[str, Any] = {}
        if (codec := self.coordinator.station.video_codec(self._serial)) is not None:
            attributes[ATTR_VIDEO_CODEC] = codec.value
        if self._taken_over_at is not None:
            attributes[ATTR_LIVE_TAKEN_OVER_AT] = self._taken_over_at.isoformat()
        attributes.update(self._manager.shown_image_attributes(self._serial))
        if (stored := self._manager.stored_time_for(self._serial)) is not None:
            attributes[ATTR_IMAGE_UPDATED] = stored.isoformat(timespec="milliseconds")
        return attributes

    @override
    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """The cached image; with none, maybe a live keyframe in the background, only
        where the library takes a live image of the camera (it refuses one otherwise).

        A ``width``/``height`` request the small copy fits is answered with it, else
        the full image, which Home Assistant scales.
        """
        image = self._manager.image_for(self._serial)
        if image is None and self.available and self._live_image:
            self._manager.async_request_live(self.coordinator.station, self._serial)
        if image is not None and small_images.fits_small(width, height):
            return await self._manager.small_image_for(self._serial) or image
        return image

    @property
    @override
    def entity_picture(self) -> str:
        """The small copy's URL once there is an image, with the access token; before
        one, Home Assistant's ``camera_proxy`` URL."""
        version = self.small_image_version
        if version is None:
            return super().entity_picture
        return small_images.small_image_url(self.entity_id, version, self.access_tokens[-1])

    @property
    @override
    def small_image_version(self) -> str | None:
        """The shown image's store time; None before one."""
        stored = self._manager.stored_time_for(self._serial)
        return None if stored is None else str(int(stored.timestamp() * 1000))

    @override
    async def async_full_image(self) -> bytes | None:
        """The cached image; never fetches."""
        return self._manager.image_for(self._serial)

    @override
    async def async_small_image(self) -> bytes | None:
        """The small copy of the cached image."""
        return await self._manager.small_image_for(self._serial)
