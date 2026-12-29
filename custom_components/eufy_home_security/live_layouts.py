"""The live layouts of a station that composes a live picture itself: all its cameras in
one view, and one lens of a two-lens camera on its own.

Each is a camera entity beside the cameras' own (:mod:`.camera`), streamed under a key of
its own (:meth:`.streaming.StreamManager.async_add_grid`, ``async_add_lens``). Its still is
a frame of its own live view.
"""

from __future__ import annotations

import asyncio
import functools
import io
import logging
import math
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, override

from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.stream import Stream
from homeassistant.components.stream.const import RECORDER_PROVIDER
from homeassistant.core import HassJob, HomeAssistant, ServiceResponse, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from PIL import Image, UnidentifiedImageError

from eufy_home_security import LensView, Station, StationState, entity_unique_id

from . import detections, errors, runtime, streaming
from .const import CAMERA_FRAME_INTERVAL_SECONDS, CAMERA_GRID_KEY, CAMERA_KEY, DOMAIN, LensViewsMode
from .coordinator import StationCoordinator
from .entity import (
    EufyDeviceEntity,
    EufyPushAvailability,
    EufyStationEntity,
    async_add_when_reported,
)
from .snapshots import SnapshotManager, ffmpeg_command

if TYPE_CHECKING:
    from .runtime import EufyConfigEntry

_LOGGER = logging.getLogger(__name__)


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
        """The HLS stream, asked for by a viewer or by ``camera.record``, as a camera's."""
        stream = await super().async_create_stream()
        streaming.stream_registry(self.hass).ask(self._key, stream)
        return stream

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the view's viewers and keep its still fresh until the entity is removed."""
        await super().async_added_to_hass()
        # Home Assistant read the URL to pick a WebRTC provider: no viewer asked.
        streaming.stream_registry(self.hass).asked.pop(self._key, None)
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
        """Another view ends this one: stop the HLS worker, as a camera does. A running
        ``camera.record`` keeps it: the stop would lose the file."""
        if self.stream is not None and RECORDER_PROVIDER not in self.stream.outputs():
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


@callback
def async_setup(
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the camera of all cameras and, by the Two-lens cameras option, one per lens."""
    manager = entry.runtime_data.snapshots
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
