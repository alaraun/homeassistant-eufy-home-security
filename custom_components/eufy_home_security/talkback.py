"""Connect a browser microphone to a supported camera's live view."""

from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import dataclass
from importlib.util import find_spec
from secrets import token_hex
from typing import TYPE_CHECKING, Any

import probatio as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.util.hass_dict import HassKey

from eufy_home_security.devices.support import Support
from eufy_home_security.exceptions import EufySecurityError

from . import runtime
from .camera_target import CameraTargetError, get_camera_target
from .const import DOMAIN

if TYPE_CHECKING:
    from eufy_home_security import (  # type: ignore[attr-defined, unused-ignore]
        StreamBroadcast,
        Talkback,
        TalkbackFormat,
    )

_LOGGER = logging.getLogger(__name__)
_API = f"{DOMAIN}/talkback"
_SESSIONS: HassKey[dict[str, _Session]] = HassKey(_API)
_MICROPHONE_IDLE_TIMEOUT = 4.0
# Remove this release gate and the attr-defined ignores when the manifest pins the SDK
# release containing the speaker. With that SDK mypy checks the actual call signatures.
_SDK_HAS_TALKBACK = find_spec("eufy_home_security.p2p.talkback") is not None


@dataclass(frozen=True, slots=True)
class _Target:
    entry_id: str
    broadcast: StreamBroadcast
    descriptor: Talkback


class _MicrophoneIdle(TimeoutError):
    """The browser went quiet during an active talkback session."""


class _Encoder:
    """Use the existing Home Assistant stream dependency to encode mono AAC-LC."""

    def __init__(self, rate: int, speaker_format: TalkbackFormat) -> None:
        from av import AudioFrame, AudioResampler, CodecContext

        self._frame = AudioFrame
        self._rate = rate
        self._resampler = AudioResampler(
            format="fltp",
            layout="mono",
            rate=speaker_format.sample_rate,
            frame_size=speaker_format.samples_per_frame,
        )
        self._codec = CodecContext.create("aac", "w")
        self._codec.format = "fltp"
        self._codec.layout = "mono"
        self._codec.sample_rate = speaker_format.sample_rate
        self._codec.bit_rate = speaker_format.bitrate
        self._codec.open()

    def encode(self, pcm: bytes) -> list[bytes]:
        frame = self._frame(format="s16", layout="mono", samples=len(pcm) // 2)
        frame.sample_rate = self._rate
        frame.planes[0].update(pcm)
        return [
            bytes(packet)
            for converted in self._resampler.resample(frame)
            for packet in self._codec.encode(converted)
        ]


def _target(hass: HomeAssistant, entity_id: str) -> _Target | None:
    if not _SDK_HAS_TALKBACK:
        return None
    try:
        entry, station, serial = get_camera_target(hass, entity_id)
    except CameraTargetError:
        return None
    evidence = station.talkback_support(serial)  # type: ignore[attr-defined, unused-ignore]
    if evidence.support is Support.UNKNOWN:
        return None
    descriptor = station.talkback(serial)  # type: ignore[attr-defined, unused-ignore]
    manager = runtime.streaming(entry)
    broadcast = manager.broadcast(serial) if manager else None
    if descriptor is None or broadcast is None:
        return None
    return _Target(entry.entry_id, broadcast, descriptor)


class _Session:
    """A single camera's microphone lease owned by a WebSocket subscription."""

    def __init__(
        self,
        hass: HomeAssistant,
        connection: websocket_api.ActiveConnection,
        request_id: int,
        entity_id: str,
        target: _Target,
        rate: int,
    ) -> None:
        self.hass = hass
        self.connection = connection
        self.request_id = request_id
        self.entity_id = entity_id
        self.target = target
        self.rate = rate
        self.token = token_hex(12)
        self.byte_count = 0
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=3)
        self.task: asyncio.Task[None] | None = None
        self.ready = False
        self.error: str | None = None

    @callback
    def stop(self) -> None:
        self.ready = False
        if self.task is not None and not self.task.cancelling():
            self.task.cancel()

    @callback
    def finish(self, _task: asyncio.Task[None]) -> None:
        self.ready = False
        self.hass.data[_SESSIONS].pop(self.entity_id, None)
        if self.connection.subscriptions.pop(self.request_id, None) is not None:
            self.event(state="stopped", error=self.error)

    @callback
    def event(self, **message: Any) -> None:
        self.connection.send_message(websocket_api.event_message(self.request_id, message))

    @callback
    def enqueue(self, pcm: bytes) -> None:
        if self.queue.full():
            self.queue.get_nowait()
        self.queue.put_nowait(pcm)

    async def run(self) -> None:
        broadcast = self.target.broadcast
        try:
            async with asyncio.timeout(6):
                while not broadcast.talkback_ready:  # type: ignore[attr-defined, unused-ignore]
                    await asyncio.sleep(0.1)
            async with broadcast.async_talkback(  # type: ignore[attr-defined, unused-ignore]
                self.target.descriptor
            ) as speaker:
                speaker_format = speaker.format
                frame_samples = round(
                    self.rate * speaker_format.samples_per_frame / speaker_format.sample_rate
                )
                self.byte_count = 2 * frame_samples
                encoder = await self.hass.async_add_executor_job(
                    _Encoder, self.rate, speaker_format
                )
                self.ready = True
                self.event(state="ready", token=self.token, frame_samples=frame_samples)
                while speaker.active:
                    try:
                        pcm = await asyncio.wait_for(
                            self.queue.get(), timeout=_MICROPHONE_IDLE_TIMEOUT
                        )
                    except TimeoutError:
                        raise _MicrophoneIdle from None
                    for frame in await self.hass.async_add_executor_job(encoder.encode, pcm):
                        if not self.ready or not speaker.active:
                            return
                        try:
                            await speaker.send(frame)
                        except ValueError:
                            _LOGGER.debug("Skipping rejected talkback frame")
        except _MicrophoneIdle:
            self.error = "No microphone audio received. Check your microphone and try again."
        except TimeoutError:
            self.error = "Talkback timed out. Wait for live video and try again."
        except EufySecurityError:
            self.error = "The camera could not continue talkback."
        except Exception:
            self.error = "Could not send microphone audio to the camera."
            _LOGGER.warning("Camera talkback failed", exc_info=True)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{_API}/status",
        vol.Required("entity_id"): cv.entity_id,
    }
)
@callback
def _status(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    entity_id = msg["entity_id"]
    available = (
        connection.user.permissions.check_entity(entity_id, POLICY_CONTROL)
        and _target(hass, entity_id) is not None
    )
    connection.send_result(msg["id"], {"available": available})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{_API}/start",
        vol.Required("entity_id"): cv.entity_id,
        vol.Required("sample_rate"): vol.All(int, vol.Range(min=8_000, max=96_000)),
    }
)
@callback
def _start(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    entity_id = msg["entity_id"]
    target = (
        _target(hass, entity_id)
        if connection.user.permissions.check_entity(entity_id, POLICY_CONTROL)
        else None
    )
    if target is None:
        connection.send_error(
            msg["id"], "talkback_unavailable", "Talkback is unavailable for this camera."
        )
        return
    sessions = hass.data[_SESSIONS]
    if entity_id in sessions:
        connection.send_error(
            msg["id"], "talkback_busy", "Someone is already using this camera's microphone control."
        )
        return
    session = _Session(hass, connection, msg["id"], entity_id, target, msg["sample_rate"])
    sessions[entity_id] = session
    connection.subscriptions[msg["id"]] = session.stop
    connection.send_result(msg["id"])
    session.task = hass.async_create_background_task(session.run(), "eufy camera talkback")
    session.task.add_done_callback(session.finish)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{_API}/audio",
        vol.Required("entity_id"): cv.entity_id,
        vol.Required("token"): str,
        vol.Required("pcm"): str,
    }
)
@callback
def _audio(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    session = hass.data[_SESSIONS].get(msg["entity_id"])
    if (
        session is None
        or session.connection is not connection
        or not session.ready
        or session.token != msg["token"]
    ):
        connection.send_error(msg["id"], "talkback_inactive", "The talkback session ended.")
        return
    if len(msg["pcm"]) > 4 * ((session.byte_count + 2) // 3):
        connection.send_error(msg["id"], "talkback_invalid_audio", "Invalid microphone frame.")
        return
    try:
        pcm = base64.b64decode(msg["pcm"], validate=True)
    except ValueError:
        pcm = b""
    if len(pcm) != session.byte_count:
        connection.send_error(msg["id"], "talkback_invalid_audio", "Invalid microphone frame.")
        return
    session.enqueue(pcm)
    connection.send_result(msg["id"])


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Register the card's microphone commands."""
    hass.data[_SESSIONS] = {}
    for command in (_status, _start, _audio):
        websocket_api.async_register_command(hass, command)


async def async_stop_entry(hass: HomeAssistant, entry_id: str) -> None:
    """End this account's microphone sessions before closing its station sessions."""
    tasks = []
    for session in hass.data.get(_SESSIONS, {}).values():
        if session.target.entry_id == entry_id:
            session.stop()
            if session.task is not None:
                tasks.append(session.task)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
