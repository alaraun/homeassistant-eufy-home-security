"""Every stored still as a browsable file history in Home Assistant's media folder.

Files land under the ``local`` media directory (``/media`` in a container, else
``<config>/media``), so **Media > My media** browses them without any extra code:

    eufy_home_security/<camera name>/<YYYY-MM-DD_HH-MM-SS>_<camera name>_<kind>.jpg

``<camera name>`` is the device's name in Home Assistant (a user's rename included) made
file-safe, with ``_<last 4 of serial>`` added when two of the entry's cameras clean to the
same name; the date and time are the still's own moment in Home Assistant's time zone: a
detection's own time, a refreshed recording's start, a live capture's arrival. ``<kind>``
is the detection (``person``, ``motion``, ...), ``event`` for a refreshed or unclassified
event, ``live`` or ``preset_<n>``. A detection's trigger frame overwrites its thumbnail.
The ``eufy_home_security/history_folder`` websocket command answers a camera entity's
``<camera name>`` (``camera_folder``), so the bundled card lists the folder written to; it needs read
permission on the camera.

Videos sit beside the stills under the same name with ``.mp4``: a HomeBase recording
(``recordings.py``) takes the stamp and kind of its detection's still, so a browser
pairs the two by name; a live clip of the ``record`` action is ``live``. A recording
whose video codec changes midway is stored as one MP4 per section (the library's
``ClipSection``, one codec each): the first under that name, each later one under that
name's moment plus the section's offset into the recording.

- **Writes never block the loop.** One executor write at a time per file; stills that
  arrive during a write coalesce to the newest. Files are written by temp file and
  rename, mode 0644, so a failed write never leaves a torn JPEG.
- **Videos are never encoded.** A clip's MPEG-TS goes to a hidden ``.part`` file per
  section in the camera folder, Home Assistant's ffmpeg copies its streams into an MP4
  (``-c copy``, bounded), and the MP4 is renamed into place. Any failure removes every
  temp file. An MP4 is never overwritten: a name a file already holds moves on by a
  second.
- **Retention.** History files dated before the kept days are deleted at setup and
  once a day, by the date in their name, and ``.part`` files left over a day; a camera
  folder left empty is removed. Other files are never touched. All accounts write under
  one folder: a camera folder's days are the longest of the accounts with a camera of that
  name, loaded or not, and a folder no account claims goes by the longest of all
  (``folder_days``).
- **Persistence.** In a container ``/media`` is only kept when it is mounted from the
  host. ``media_is_persistent`` reads the container's mount table, and setup raises a
  repair issue naming the path when history is on and nothing is mounted there.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import tempfile
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, Final

import probatio as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.package import is_docker_env

from eufy_home_security import (
    ClipSection,
    ClipWriter,
    MediaClip,
    SectionCallback,
    VideoCodec,
    entity_unique_id,
    redact_serial,
)

from . import snapshots
from .camera_target import CameraTargetError, check_entity_access, get_camera_target
from .const import (
    CAMERA_KEY,
    CLIP_REMUX_TIMEOUT_SECONDS,
    CONF_EVENT_HISTORY_DAYS,
    DEFAULT_EVENT_HISTORY_DAYS,
    DOMAIN,
)

if TYPE_CHECKING:
    from .runtime import EufyConfigEntry

_LOGGER = logging.getLogger(__name__)

# The folder under the media directory that holds every camera's history.
HISTORY_FOLDER: Final = DOMAIN
STILL_SUFFIX: Final = ".jpg"
CLIP_SUFFIX: Final = ".mp4"
_PRUNE_INTERVAL: Final = timedelta(days=1)
_FILE: Final = re.compile(r"(\d{4}-\d{2}-\d{2})_\d{2}-\d{2}-\d{2}_.+\.(?:jpg|mp4)")
_UNSAFE: Final = re.compile(r"[^\w-]+")
_NAME_MAX: Final = 60
_FALLBACK_NAME: Final = "camera"
# A clip's temp files: the MPEG-TS as it arrives and the MP4 before its rename.
_PART_SUFFIX: Final = ".part"
_STALE_PART: Final = timedelta(days=1)
# ffmpeg around the input and output paths: copy every stream into an MP4, never
# encode. The video tag is the codec's ``mp4_tag`` (``hvc1`` for HEVC, which Safari and
# Home Assistant's media browser need; none for H.264, ffmpeg's ``avc1``).
REMUX_ARGS_BEFORE: Final[tuple[str, ...]] = ("-hide_banner", "-loglevel", "error", "-y", "-i")
REMUX_COPY_ARGS: Final[tuple[str, ...]] = ("-map", "0", "-c", "copy")
REMUX_OUTPUT_ARGS: Final[tuple[str, ...]] = ("-movflags", "+faststart", "-f", "mp4")
# How many detections' still names are kept for pairing a recording with its still.
_NOTES_MAX: Final = 2000
# The card's request for a camera's folder name (``camera_folder``).
WS_HISTORY_FOLDER: Final = f"{DOMAIN}/history_folder"
_REGISTERED: HassKey[bool] = HassKey(f"{DOMAIN}_history_folder")


class ClipStoreError(Exception):
    """A clip arrived but could not be stored: no ffmpeg, a failed remux or a timeout."""


class IncompleteClipError(Exception):
    """A clip that had to be complete was not; nothing was kept."""

    def __init__(self, clip: MediaClip) -> None:
        super().__init__("the clip is not complete")
        self.clip = clip


@dataclass(frozen=True, slots=True)
class SavedClip:
    """A clip stored in the history: its MP4, the MP4s of its later sections, and what
    the library wrote."""

    path: Path
    clip: MediaClip
    sections: tuple[Path, ...] = ()


type ClipProducer = Callable[[ClipWriter, SectionCallback], Awaitable[MediaClip]]
"""A library call that writes a clip's MPEG-TS through ``write`` and passes
``on_section`` on (a recording download); a live capture leaves it unused."""


def media_dir(hass: HomeAssistant) -> Path:
    """Home Assistant's ``local`` media directory, else the first one configured."""
    dirs = hass.config.media_dirs
    return Path(dirs.get("local") or next(iter(dirs.values()), hass.config.path("media")))


def history_dir(hass: HomeAssistant) -> Path:
    """The folder holding every camera's history."""
    return media_dir(hass) / HISTORY_FOLDER


def media_content_id(hass: HomeAssistant, path: Path) -> str:
    """The ``media-source://`` id Home Assistant's local media source serves ``path`` under."""
    dirs = hass.config.media_dirs
    source = "local" if "local" in dirs else next(iter(dirs), "local")
    relative = path.relative_to(media_dir(hass)).as_posix()
    return f"media-source://media_source/{source}/{relative}"


def safe_name(name: str | None) -> str:
    """``name`` as one file-name part: letters, digits, ``_`` and ``-`` only."""
    cleaned = _UNSAFE.sub("_", name or "").strip("_")[:_NAME_MAX].strip("_")
    return cleaned or _FALLBACK_NAME


def history_path(
    root: Path, camera_name: str, moment: datetime, kind: str, suffix: str = STILL_SUFFIX
) -> Path:
    """Where the file of ``camera_name`` at ``moment`` (local time) of ``kind`` is written."""
    camera = safe_name(camera_name)
    stamp = moment.strftime("%Y-%m-%d_%H-%M-%S")
    return root / camera / f"{stamp}_{camera}_{safe_name(kind)}{suffix}"


def media_is_persistent(path: Path, mountinfo: Path = Path("/proc/self/mountinfo")) -> bool:
    """Whether files under ``path`` outlive the container.

    Outside a container every path is. In one, ``path`` must lie on a mount other than
    the container's root file system; an unreadable mount table counts as persistent,
    so no false warning is raised.
    """
    if not is_docker_env():
        return True
    try:
        lines = mountinfo.read_text().splitlines()
    except OSError:
        return True
    target = os.path.normpath(path)
    best = ""
    for line in lines:
        fields = line.split()
        if len(fields) < 5:
            continue
        point = _unescape(fields[4])
        if (target == point or target.startswith(point.rstrip("/") + "/")) and len(point) > len(
            best
        ):
            best = point
    return best not in ("", "/")


def _unescape(field: str) -> str:
    """A mountinfo field with its octal escapes (``\\040`` for a space) decoded."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def camera_name(hass: HomeAssistant, entry_id: str, device_sn: str) -> str:
    """The camera's name as Home Assistant shows it; a fixed word when it has none."""
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, device_sn), entry_id)
    if device is None:
        return _FALLBACK_NAME
    return device.name_by_user or device.name or _FALLBACK_NAME


def _tailed(folder: str, device_sn: str) -> str:
    """``folder`` with ``_<last 4 of serial>``, for a camera whose name collides."""
    tail = safe_name(device_sn[-4:])
    return f"{folder[: _NAME_MAX - len(tail) - 1].rstrip('_')}_{tail}"


def kept_days(options: Mapping[str, Any]) -> int:
    """How many days an entry with ``options`` keeps; 0 turns its history off."""
    return int(options.get(CONF_EVENT_HISTORY_DAYS, DEFAULT_EVENT_HISTORY_DAYS))


def folder_days(hass: HomeAssistant) -> tuple[dict[str, int], int]:
    """The days each claimed camera folder is kept, and those of any other folder.

    An entry with its history on claims, for each camera it has a device of, the folder
    its name gives, plain and with the serial's tail; the longest days of a folder's
    entries count. Any other folder (a renamed or removed camera's) goes by the longest
    days of all entries. From the registries, so an entry that is not loaded counts. A
    camera two entries have a device of has one camera entity, of the entry serving it.
    """
    devices, entities = dr.async_get(hass), er.async_get(hass)
    claimed: dict[str, int] = {}
    longest = 0
    for entry in hass.config_entries.async_entries(DOMAIN):
        if (days := kept_days(entry.options)) <= 0:
            continue
        longest = max(longest, days)
        for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
            for domain, serial in device.identifiers:
                if domain != DOMAIN or not entities.async_get_entity_id(
                    CAMERA_DOMAIN, DOMAIN, entity_unique_id(serial, CAMERA_KEY)
                ):
                    continue
                folder = safe_name(camera_name(hass, entry.entry_id, serial))
                for name in (folder, _tailed(folder, serial)):
                    claimed[name] = max(claimed.get(name, 0), days)
    return claimed, longest


class EventHistory:
    """One config entry's still and clip files, written through and pruned by age."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: EufyConfigEntry,
        *,
        days: int,
        cameras: Iterable[str] = (),
    ) -> None:
        """``days`` is how many days are kept; 0 turns the history off.

        ``cameras`` are the serials of the entry's cameras, the set :meth:`camera_folder`
        checks for colliding names.
        """
        self._hass = hass
        self._entry = entry
        self._days = days
        self._cameras = frozenset(cameras)
        self._root = history_dir(hass)
        self._pending: dict[Path, bytes] = {}
        self._writers: dict[Path, asyncio.Task[None]] = {}
        self._failed: set[str] = set()
        # Per camera and detection record id, the stamp and kind its still was written under.
        self._still_names: dict[tuple[str, int], tuple[datetime, str]] = {}

    @property
    def enabled(self) -> bool:
        """Whether stills are written at all."""
        return self._days > 0

    @property
    def days(self) -> int:
        """How many days are kept; 0 when the history is off."""
        return self._days

    @property
    def root(self) -> Path:
        """The folder the history is written to."""
        return self._root

    def camera_folder(self, device_sn: str) -> str:
        """The camera's folder and file-name part: its file-safe name, plus
        ``_<last 4 of serial>`` when another of the entry's cameras cleans to the same name."""
        entry_id = self._entry.entry_id
        folder = safe_name(camera_name(self._hass, entry_id, device_sn))
        if not any(
            serial != device_sn and safe_name(camera_name(self._hass, entry_id, serial)) == folder
            for serial in self._cameras
        ):
            return folder
        return _tailed(folder, device_sn)

    def oldest_kept(self) -> date:
        """The first day the retention keeps."""
        return dt_util.now().date() - timedelta(days=max(self._days, 1) - 1)

    @callback
    def async_start(self) -> None:
        """Prune once now and then daily, until the entry unloads."""
        if not self.enabled:
            return
        self._async_schedule_prune()
        self._entry.async_on_unload(
            async_track_time_interval(self._hass, self._async_prune_daily, _PRUNE_INTERVAL)
        )

    @callback
    def _async_prune_daily(self, _now: datetime) -> None:
        """The daily prune; a callback, so it runs on the event loop."""
        self._async_schedule_prune()

    @callback
    def async_save(
        self,
        device_sn: str,
        image: bytes,
        moment: datetime,
        kind: str,
        *,
        record_id: int | None = None,
    ) -> None:
        """Queue ``image`` as the camera's still of ``kind`` at ``moment``.

        ``record_id`` (a detection's history row) is noted for the camera with the
        still's stamp and kind, so that recording's video gets the same name
        (:meth:`still_name`).
        """
        if not self.enabled:
            return
        local = dt_util.as_local(moment)
        if record_id is not None:
            noted = (device_sn, record_id)
            self._still_names.pop(noted, None)
            self._still_names[noted] = (local, kind)
            while len(self._still_names) > _NOTES_MAX:
                del self._still_names[next(iter(self._still_names))]
        path = history_path(self._root, self.camera_folder(device_sn), local, kind)
        self._pending[path] = image
        writer = self._writers.get(path)
        if writer is None or writer.done():
            self._writers[path] = self._entry.async_create_task(
                self._hass, self._async_write(path, device_sn), name=f"{DOMAIN} history write"
            )

    def still_name(self, device_sn: str, record_id: int) -> tuple[datetime, str] | None:
        """The local stamp and kind of the camera's still written for ``record_id``; None
        if none."""
        return self._still_names.get((device_sn, record_id))

    async def async_save_clip(
        self,
        device_sn: str,
        produce: ClipProducer,
        *,
        kind: str,
        moment: datetime | None = None,
        require_complete: bool = False,
    ) -> SavedClip:
        """Store the clip ``produce(write, on_section)`` writes as the camera's MP4 of
        ``kind``.

        ``produce`` is a library call (a recording download or a live capture) that
        writes MPEG-TS through ``write``. The TS lands in a hidden ``.part`` file in
        the camera folder, ffmpeg copies it into an MP4 (no encode), and the MP4 is
        renamed to ``<stamp>_<camera>_<kind>.mp4``, mode 0644. ``moment`` names it;
        None takes the clip's own ``started_at``, else now. Each later section of the
        clip (a video-codec change, announced through ``on_section``) gets a part file
        and an MP4 of its own, tagged by its own codec and named by
        :func:`section_moments`. A name an existing file holds moves on by a second
        (every name is chosen before the first MP4 is renamed into place).

        Raises what ``produce`` raises, :class:`IncompleteClipError` for a clip that
        ``require_complete`` and is not, :class:`ClipStoreError` for a failed remux,
        ``OSError`` for the media folder. Nothing is left behind on any failure.
        """
        if not self.enabled:
            raise ClipStoreError("the event history is off")
        name = self.camera_folder(device_sn)
        folder = self._root / name
        parts: list[tuple[Path, IO[bytes]]] = []
        mp4_tmps: list[Path] = []
        published: list[Path] = []
        try:
            try:
                await self._async_open_part(folder, parts)

                async def write(chunk: bytes) -> None:
                    await self._hass.async_add_executor_job(parts[-1][1].write, chunk)

                async def on_section(section: ClipSection) -> None:
                    # The first section goes to the part file already open.
                    if section.index:
                        await self._async_open_part(folder, parts)

                clip = await produce(write, on_section)
            finally:
                for _part, handle in parts:
                    await self._hass.async_add_executor_job(handle.close)
            if require_complete and not clip.complete:
                raise IncompleteClipError(clip)
            when = moment or clip.started_at or dt_util.utcnow()
            moments = section_moments(when, clip.sections)
            for index, (part, _handle) in enumerate(parts):
                mp4_tmps.append(
                    part.with_name(
                        part.name.removesuffix(f".ts{_PART_SUFFIX}")
                        + f"{CLIP_SUFFIX}{_PART_SUFFIX}"
                    )
                )
                codec = clip.sections[index].codec if clip.sections else clip.codec
                await _async_remux(
                    snapshots.ffmpeg_command(self._hass), part, mp4_tmps[-1], codec=codec
                )
            targets = await self._hass.async_add_executor_job(
                _free_paths, self._root, name, kind, moments
            )
            for tmp, path in zip(mp4_tmps, targets, strict=True):
                # Noted before the rename: a cancel lets a running rename finish, and the
                # cleanup removes the temp file before the MP4, so neither is left.
                published.append(path)
                await self._hass.async_add_executor_job(_publish, tmp, path)
        except BaseException:
            leftovers = [part for part, _h in parts] + mp4_tmps + published
            await asyncio.shield(self._hass.async_add_executor_job(_remove, *leftovers))
            raise
        await self._hass.async_add_executor_job(_remove, *(part for part, _h in parts))
        _LOGGER.debug(
            "Event history: %s clip of %s stored, %d frames, %.1f s, %d file(s), complete %s",
            kind,
            redact_serial(device_sn),
            clip.video_frames,
            clip.duration_s,
            len(published),
            clip.complete,
        )
        return SavedClip(published[0], clip, tuple(published[1:]))

    async def _async_open_part(self, folder: Path, parts: list[tuple[Path, IO[bytes]]]) -> None:
        """Open a new part file in ``folder`` and add it to ``parts``; one opened while
        the caller is cancelled is added too, so the cleanup closes and removes it."""
        opening = self._hass.async_add_executor_job(_open_part, folder, ".ts")
        try:
            part = await asyncio.shield(opening)
        except asyncio.CancelledError:
            with contextlib.suppress(OSError):
                parts.append(await opening)
            raise
        parts.append(part)

    async def _async_write(self, path: Path, device_sn: str) -> None:
        try:
            while (image := self._pending.pop(path, None)) is not None:
                try:
                    await self._hass.async_add_executor_job(_write, path, image)
                except OSError as err:
                    if device_sn not in self._failed:
                        self._failed.add(device_sn)
                        _LOGGER.warning(
                            "Could not write the event history of %s under %s: %s",
                            redact_serial(device_sn),
                            self._root,
                            err,
                        )
                    continue
                self._failed.discard(device_sn)
        finally:
            self._writers.pop(path, None)

    @callback
    def _async_schedule_prune(self) -> None:
        claimed, longest = folder_days(self._hass)
        tomorrow = dt_util.now().date() + timedelta(days=1)
        folders = {name: tomorrow - timedelta(days=days) for name, days in claimed.items()}
        self._entry.async_create_background_task(
            self._hass,
            self._async_prune(tomorrow - timedelta(days=longest), folders),
            name=f"{DOMAIN} history prune",
        )

    async def _async_prune(self, oldest: date, folders: Mapping[str, date]) -> None:
        try:
            await self._hass.async_add_executor_job(prune, self._root, oldest, folders)
        except OSError as err:
            _LOGGER.warning("Could not prune the event history under %s: %s", self._root, err)


def section_moments(first: datetime, sections: Sequence[ClipSection]) -> list[datetime]:
    """The moment each section's MP4 is named by: ``first`` for the first section, and
    ``first`` plus its whole seconds into the clip for each later one, at least one
    second after the one before, so no two names collide."""
    moments = [first]
    for section in sections[1:]:
        moments.append(
            max(moments[-1] + timedelta(seconds=1), first + timedelta(seconds=int(section.start_s)))
        )
    return moments


def _expired(item: Path, oldest: date) -> bool:
    """Whether ``item`` is a history file dated before ``oldest``, or a stale temp file."""
    if match := _FILE.fullmatch(item.name):
        try:
            return date.fromisoformat(match.group(1)) < oldest
        except ValueError:
            return False
    temp = item.name.endswith(".tmp")
    if not item.name.startswith(".") or not (temp or item.name.endswith(_PART_SUFFIX)):
        return False
    try:
        changed = dt_util.utc_from_timestamp(item.stat().st_mtime)
    except OSError:
        # Renamed or removed by a running write since the folder was listed.
        return False
    if temp:
        return dt_util.as_local(changed).date() < oldest
    return dt_util.utcnow() - changed > _STALE_PART


def _open_part(folder: Path, suffix: str) -> tuple[Path, IO[bytes]]:
    """A new hidden temp file ``.<random><suffix>.part`` in ``folder``, open for writing."""
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".", suffix=f"{suffix}{_PART_SUFFIX}")
    return Path(tmp), os.fdopen(fd, "wb")


def _publish(tmp: Path, path: Path) -> None:
    """Make ``tmp`` readable (0644) and rename it to ``path``."""
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def _free_paths(root: Path, camera_name: str, kind: str, moments: Sequence[datetime]) -> list[Path]:
    """The MP4 path of each of ``moments``, in order and each at least a second after the
    one before: a name an existing file holds moves on by a second, so no MP4 is
    overwritten. The names are not reserved: two saves of one camera and kind at once
    can pick the same name when their moments fall in the same second. Blocking."""
    paths: list[Path] = []
    previous: datetime | None = None
    for moment in moments:
        at = moment if previous is None else max(moment, previous + timedelta(seconds=1))
        while os.path.lexists(
            path := history_path(root, camera_name, dt_util.as_local(at), kind, CLIP_SUFFIX)
        ):
            at += timedelta(seconds=1)
        paths.append(path)
        previous = at
    return paths


def _remove(*paths: Path | None) -> None:
    for path in paths:
        if path is not None:
            with contextlib.suppress(OSError):
                path.unlink()


async def _async_remux(
    command: Sequence[str], source: Path, target: Path, *, codec: VideoCodec | None
) -> None:
    """Copy the streams of the MPEG-TS ``source`` into the MP4 ``target`` with ffmpeg.

    ``codec`` is the clip's video codec; its ``mp4_tag`` tags the video, none without one.

    An asyncio subprocess, bounded by ``CLIP_REMUX_TIMEOUT_SECONDS``; never an encode.
    Raises :class:`ClipStoreError` when ffmpeg is missing, fails or overruns; a
    cancelled remux never leaves the process running.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            *command,
            *REMUX_ARGS_BEFORE,
            str(source),
            *REMUX_COPY_ARGS,
            *(("-tag:v", tag) if codec is not None and (tag := codec.mp4_tag) else ()),
            *REMUX_OUTPUT_ARGS,
            str(target),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as err:
        raise ClipStoreError("no usable ffmpeg to store a clip") from err
    try:
        async with asyncio.timeout(CLIP_REMUX_TIMEOUT_SECONDS):
            _, stderr = await proc.communicate()
    except TimeoutError as err:
        raise ClipStoreError(
            f"ffmpeg did not finish within {CLIP_REMUX_TIMEOUT_SECONDS} s"
        ) from err
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
    if proc.returncode != 0:
        message = stderr.decode(errors="replace").strip().splitlines()[-1:] or [""]
        raise ClipStoreError(f"ffmpeg exit {proc.returncode}: {message[0][:200]}")


def _write(path: Path, image: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(image)
            os.fchmod(handle.fileno(), 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def prune(root: Path, oldest: date, folders: Mapping[str, date] | None = None) -> int:
    """Delete history files dated before the first day kept: the one ``folders`` gives
    their camera folder, else ``oldest``; returns how many.

    Only ``<stamp>_<name>_<kind>.jpg|.mp4`` files go, by the date in their name, temp
    files last changed before that day and clip ``.part`` files over a day old; a
    camera folder is removed once empty.
    """
    removed = 0
    if not root.is_dir():
        return 0
    for camera in root.iterdir():
        if not camera.is_dir():
            continue
        first_kept = (folders or {}).get(camera.name, oldest)
        for item in camera.iterdir():
            if item.is_file() and _expired(item, first_kept):
                item.unlink(missing_ok=True)
                removed += 1
        with contextlib.suppress(OSError):
            camera.rmdir()
    if removed:
        _LOGGER.debug("Event history: %d file(s) past their kept days removed", removed)
    return removed


@websocket_api.websocket_command(
    {vol.Required("type"): WS_HISTORY_FOLDER, vol.Required(ATTR_ENTITY_ID): cv.entity_id}
)
@callback
def _ws_history_folder(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Answer the camera's folder under the history folder, as its files are written."""
    check_entity_access(connection.user, msg[ATTR_ENTITY_ID], POLICY_READ)
    try:
        entry, _station, device_sn = get_camera_target(hass, msg[ATTR_ENTITY_ID])
    except CameraTargetError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(
        msg["id"], {"folder": entry.runtime_data.history.camera_folder(device_sn)}
    )


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Register the command once per Home Assistant instance."""
    if hass.data.get(_REGISTERED):
        return
    hass.data[_REGISTERED] = True
    websocket_api.async_register_command(hass, _ws_history_folder)
