"""Connect a browser microphone to a supported camera's live view."""

from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import dataclass
from secrets import token_hex
from typing import TYPE_CHECKING, Any

import probatio as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.util.hass_dict import HassKey

from eufy_home_security import LiveAudio, TalkbackBlocker, TalkbackRoute
from eufy_home_security.devices.support import Support
from eufy_home_security.exceptions import (
    CallRefusedError,
    DeviceBusyError,
    DeviceTimeoutError,
    EufySecurityError,
    TalkbackBusyError,
    UnsupportedConnInitError,
    UnsupportedError,
)

from . import runtime
from .camera_target import CameraTargetError, check_entity_access, get_camera_target
from .const import DOMAIN

if TYPE_CHECKING:
    from eufy_home_security import (
        RtcTalkbackSpeaker,
        StreamBroadcast,
        Talkback,
        TalkbackFormat,
        TalkbackSpeaker,
    )

_LOGGER = logging.getLogger(__name__)
_API = f"{DOMAIN}/talkback"
_SESSIONS: HassKey[dict[str, _Session]] = HassKey(_API)
_MICROPHONE_IDLE_TIMEOUT = 4.0
_READY_TIMEOUT = 6.0

LIVE_AUDIO_AAC_ELD = "Talk is not available: this camera's live audio is AAC-ELD."
LIVE_AUDIO_OTHER = "Talk is not available: this camera's live audio is not AAC-LC."
NO_LIVE_AUDIO = "The camera sends no live audio. Turn on its microphone to talk."
OTHER_CLIENT_TALKING = "Someone else is talking to this camera. Try again when they finish."
STATION_SPEAKER_BUSY = (
    "Talkback is in use on another camera of this station. Try again when it ends."
)
NOT_ANSWERED = "The camera did not answer in time. Press Talk again."
# Over WebRTC a camera takes one talk over all its live views, needs no live audio, and cannot
# be talked to while it sends AAC-ELD; a view that received AAC-ELD stays that way.
WEBRTC_AUDIO_AAC_ELD = (
    "Talk is not available while this camera's microphone is on. Turn the microphone off, "
    "then open the live view again."
)
WEBRTC_SPEAKER_BUSY = (
    "Talkback is in use on another live view of this camera. Try again when it ends."
)
WEBRTC_CALL_REFUSED = (
    "The station refused Talk. Press Talk again; if it is refused again, open the live view again."
)


def _talking(speaker: TalkbackSpeaker | RtcTalkbackSpeaker) -> bool:
    """Whether the speaker still takes frames, read anew after an await."""
    return speaker.active


def _over_webrtc(descriptor: Talkback) -> bool:
    return descriptor.route is TalkbackRoute.WEBRTC


def _needs_live_audio(descriptor: Talkback) -> bool:
    """Whether Talk works only beside the camera's live audio: full duplex over P2P."""
    return not descriptor.push_to_talk and not _over_webrtc(descriptor)


def talk_limit_reached(limit: float) -> str:
    """The message for a press the library ended at its talk limit."""
    return f"Talk reached its {limit:.0f} s limit. Press and hold Talk again to keep talking."


@dataclass(frozen=True, slots=True)
class _Target:
    entry_id: str
    broadcast: StreamBroadcast
    descriptor: Talkback
    blockers: tuple[TalkbackBlocker, ...] = ()


class _Unusable(Exception):
    """The live view's audio keeps talkback from starting; the argument is the message."""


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
    try:
        entry, station, serial = get_camera_target(hass, entity_id)
    except CameraTargetError:
        return None
    evidence = station.talkback_support(serial)
    if evidence.support is Support.UNKNOWN:
        return None
    descriptor = station.talkback(serial)
    manager = runtime.streaming(entry)
    broadcast = manager.broadcast(serial) if manager else None
    if descriptor is None or broadcast is None:
        return None
    return _Target(entry.entry_id, broadcast, descriptor, station.talkback_blockers(serial))


def _blocked(target: _Target) -> str | None:
    """The device switch that keeps Talk from working: always the speaker's, and the
    microphone's where Talk needs the live audio it gives (:func:`_needs_live_audio`)."""
    relevant = (
        (TalkbackBlocker.SPEAKER_OFF, TalkbackBlocker.MICROPHONE_OFF)
        if _needs_live_audio(target.descriptor)
        else (TalkbackBlocker.SPEAKER_OFF,)
    )
    return next((str(b) for b in relevant if b in target.blockers), None)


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
        self.stopping = False
        self.error: str | None = None
        self.previous: asyncio.Task[None] | None = None

    @callback
    def stop(self) -> None:
        self.ready = False
        self.stopping = True
        if self.task is not None and not self.task.cancelling():
            self.task.cancel()

    @callback
    def finish(self, _task: asyncio.Task[None]) -> None:
        self.ready = False
        _LOGGER.debug("Talkback on %s ended: %s", self.entity_id, self.error or "released")
        sessions = self.hass.data[_SESSIONS]
        if sessions.get(self.entity_id) is self:
            del sessions[self.entity_id]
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

    async def _until_ready(self) -> None:
        """Wait until the live view suits the descriptor; fail at once on live audio the
        speaker path cannot answer."""
        broadcast, descriptor = self.target.broadcast, self.target.descriptor
        try:
            async with asyncio.timeout(_READY_TIMEOUT):
                while broadcast.talkback_unready_reason(descriptor) is not None:
                    audio = broadcast.live_audio
                    if audio is LiveAudio.AAC_ELD:
                        raise _Unusable(
                            WEBRTC_AUDIO_AAC_ELD if _over_webrtc(descriptor) else LIVE_AUDIO_AAC_ELD
                        )
                    if audio is LiveAudio.OTHER and _needs_live_audio(descriptor):
                        raise _Unusable(LIVE_AUDIO_OTHER)
                    await asyncio.sleep(0.1)
        except TimeoutError:
            if _needs_live_audio(descriptor) and broadcast.live_audio is None:
                raise _Unusable(NO_LIVE_AUDIO) from None
            raise

    def _ended_by_live_audio(self) -> bool:
        """Whether live AAC-ELD, which can arrive after the press, ended the talk over WebRTC."""
        return (
            _over_webrtc(self.target.descriptor)
            and self.target.broadcast.live_audio is LiveAudio.AAC_ELD
        )

    async def run(self) -> None:
        broadcast, descriptor = self.target.broadcast, self.target.descriptor
        if self.previous is not None:
            try:
                await asyncio.wait((self.previous,))
            except asyncio.CancelledError:
                # Released while waiting: end only once the previous press has left the
                # speaker, so a later press (or an unload) waiting on this one waits for it too.
                await asyncio.wait((self.previous,))
                raise
        try:
            await self._until_ready()
            async with broadcast.async_talkback(descriptor) as speaker:
                # The library's limit starts here, after the talk's setup.
                started = asyncio.get_running_loop().time()
                speaker_format = speaker.format
                frame_samples = round(
                    self.rate * speaker_format.samples_per_frame / speaker_format.sample_rate
                )
                self.byte_count = 2 * frame_samples
                encoder = await self.hass.async_add_executor_job(
                    _Encoder, self.rate, speaker_format
                )
                self.ready = True
                _LOGGER.debug(
                    "Talkback on %s ready (%s duplex)",
                    self.entity_id,
                    "half" if descriptor.push_to_talk else "full",
                )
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
                            break
                        try:
                            await speaker.send(frame)
                        except ValueError:
                            _LOGGER.debug("Skipping rejected talkback frame")
                        except UnsupportedConnInitError:
                            # A station's handshake reply is a connection refusal, not the limit.
                            raise
                        except UnsupportedError:
                            # The limit (or the stream's end) closed the speaker while the
                            # frame waited for its slot: the check after the context names it.
                            if _talking(speaker):
                                raise
                            break
            limit = descriptor.talk_limit
            if limit is not None and asyncio.get_running_loop().time() - started >= limit:
                self.error = talk_limit_reached(limit)
            elif self._ended_by_live_audio():
                self.error = WEBRTC_AUDIO_AAC_ELD
        except _Unusable as unusable:
            self.error = str(unusable)
        except _MicrophoneIdle:
            self.error = "No microphone audio received. Check your microphone and try again."
        except DeviceTimeoutError:
            self.error = NOT_ANSWERED
        except TimeoutError:
            self.error = "Talkback timed out. Wait for live video and try again."
        except TalkbackBusyError:
            self.error = OTHER_CLIENT_TALKING
        except DeviceBusyError:
            self.error = WEBRTC_SPEAKER_BUSY if _over_webrtc(descriptor) else STATION_SPEAKER_BUSY
        except CallRefusedError:
            self.error = WEBRTC_CALL_REFUSED
        except EufySecurityError:
            self.error = (
                WEBRTC_AUDIO_AAC_ELD
                if self._ended_by_live_audio()
                else "The camera could not continue talkback."
            )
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
    """Whether this user can talk through the camera, and how; needs read permission.

    Talk itself needs control: a user without it is told Talk is not available.
    """
    entity_id = msg["entity_id"]
    check_entity_access(connection.user, entity_id, POLICY_READ)
    target = (
        _target(hass, entity_id)
        if connection.user.permissions.check_entity(entity_id, POLICY_CONTROL)
        else None
    )
    if target is None:
        connection.send_result(msg["id"], {"available": False})
        return
    descriptor = target.descriptor
    connection.send_result(
        msg["id"],
        {
            "available": True,
            "mode": "half" if descriptor.push_to_talk else "full",
            "talk_limit": descriptor.talk_limit,
            "blocked": _blocked(target),
        },
    )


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
    previous = sessions.get(entity_id)
    # The same card pressing again while its last press still ends waits for that one.
    if previous is not None and (previous.connection is not connection or not previous.stopping):
        connection.send_error(
            msg["id"], "talkback_busy", "Someone is already using this camera's microphone control."
        )
        return
    session = _Session(hass, connection, msg["id"], entity_id, target, msg["sample_rate"])
    session.previous = previous.task if previous is not None else None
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
def is_talking(hass: HomeAssistant, broadcast: StreamBroadcast) -> bool:
    """Whether a card's microphone is in use on ``broadcast``'s live view."""
    return any(s.target.broadcast is broadcast for s in hass.data.get(_SESSIONS, {}).values())


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Register the card's microphone commands."""
    hass.data[_SESSIONS] = {}
    for command in (_status, _start, _audio):
        websocket_api.async_register_command(hass, command)


async def async_stop_entry(hass: HomeAssistant, entry_id: str) -> None:
    """End this account's microphone sessions before closing its station sessions."""
    tasks: list[asyncio.Task[None]] = []
    for session in hass.data.get(_SESSIONS, {}).values():
        if session.target.entry_id == entry_id:
            session.stop()
            tasks.extend(task for task in (session.task, session.previous) if task is not None)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
