"""Connect a browser microphone to a supported camera's live view."""

from __future__ import annotations

import asyncio
import base64
import logging
from contextlib import AbstractAsyncContextManager
from secrets import token_hex
from typing import Any, Protocol, cast

import probatio as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.util.hass_dict import HassKey

from eufy_home_security.exceptions import EufySecurityError

from . import runtime
from .camera_target import CameraTargetError, get_camera_target
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
_API = f"{DOMAIN}/talkback"
_SESSIONS: HassKey[dict[str, _Session]] = HassKey(_API)
_RATE = 16_000
_SAMPLES = 1024
_FRAME_MS = 64


class _Speaker(Protocol):
    @property
    def active(self) -> bool: ...

    def send(self, aac: bytes) -> None: ...


class _LiveTalkback(Protocol):
    @property
    def talkback_ready(self) -> bool: ...

    def async_talkback(self) -> AbstractAsyncContextManager[_Speaker]: ...


class _Encoder:
    """Use the existing Home Assistant stream dependency to encode mono AAC-LC."""

    def __init__(self, rate: int) -> None:
        from av import AudioFrame, AudioResampler, CodecContext

        self._frame = AudioFrame
        self._rate = rate
        self._resampler = AudioResampler(
            format="fltp", layout="mono", rate=_RATE, frame_size=_SAMPLES
        )
        self._codec = CodecContext.create("aac", "w")
        self._codec.format = "fltp"
        self._codec.layout = "mono"
        self._codec.sample_rate = _RATE
        self._codec.bit_rate = 16_000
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


def _target(hass: HomeAssistant, entity_id: str) -> tuple[str, _LiveTalkback] | None:
    try:
        entry, station, serial = get_camera_target(hass, entity_id)
    except CameraTargetError:
        return None
    # The published SDK predates talkback. Keep it usable while the SDK change is reviewed.
    supports_talkback = getattr(station, "supports_talkback", None)
    if not callable(supports_talkback) or not supports_talkback(serial):
        return None
    manager = runtime.streaming(entry)
    broadcast = manager.broadcast(serial) if manager else None
    if not callable(getattr(broadcast, "async_talkback", None)):
        return None
    return entry.entry_id, cast(_LiveTalkback, broadcast)


class _Session:
    """A single camera's microphone lease owned by a WebSocket subscription."""

    def __init__(
        self,
        hass: HomeAssistant,
        connection: websocket_api.ActiveConnection,
        request_id: int,
        entity_id: str,
        entry_id: str,
        broadcast: _LiveTalkback,
        rate: int,
    ) -> None:
        self.hass = hass
        self.connection = connection
        self.request_id = request_id
        self.entity_id = entity_id
        self.entry_id = entry_id
        self.broadcast = broadcast
        self.rate = rate
        self.token = token_hex(12)
        self.byte_count = 2 * round(rate * _FRAME_MS / 1000)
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
        try:
            async with asyncio.timeout(6):
                while not self.broadcast.talkback_ready:
                    await asyncio.sleep(0.1)
            encoder = await self.hass.async_add_executor_job(_Encoder, self.rate)
            async with self.broadcast.async_talkback() as speaker:
                self.ready = True
                self.event(state="ready", token=self.token)
                while speaker.active:
                    pcm = await asyncio.wait_for(self.queue.get(), timeout=4)
                    for frame in await self.hass.async_add_executor_job(encoder.encode, pcm):
                        if not self.ready or not speaker.active:
                            return
                        speaker.send(frame)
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
    entry_id, broadcast = target
    session = _Session(
        hass, connection, msg["id"], entity_id, entry_id, broadcast, msg["sample_rate"]
    )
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
    if len(msg["pcm"]) > 17_000:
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
        if session.entry_id == entry_id:
            session.stop()
            if session.task is not None:
                tasks.append(session.task)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
