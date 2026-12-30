"""Talkback subscriptions are scoped to the requesting Home Assistant connection."""

from __future__ import annotations

import asyncio
import base64
import logging
import re
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import SYNTHETIC, entity_id_for, set_up_warm
from eufy_home_security import (
    DeviceBusyError,
    EufySecurity,
    LiveAudio,
    TalkbackBlocker,
    TalkbackBusyError,
    TalkbackRoute,
)
from eufy_home_security.devices.support import Support
from eufy_home_security.exceptions import (
    CallRefusedError,
    CommunicationError,
    DeviceTimeoutError,
    UnsupportedConnInitError,
    UnsupportedError,
)
from eufy_home_security.p2p import session as session_module
from eufy_home_security.p2p.media import parse_audio_frame
from eufy_home_security.p2p.xzyh import FrameType
from eufy_home_security.rtc import talkback as rtc_talkback
from eufy_home_security.station import Station
from eufy_home_security.testing import FakeCloud, FakeStation
from eufy_home_security.testing.cloud import camera_device
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.eufy_home_security import card, runtime, talkback
from custom_components.eufy_home_security.camera_target import get_camera_target
from custom_components.eufy_home_security.const import CAMERA_KEY

_API = "eufy_home_security/talkback"
_ENTITY = "camera.test_doorbell"
_NOT_CONTINUED = "The camera could not continue talkback."
_NO_VIDEO = "Talkback timed out. Wait for live video and try again."


class _SessionProbe:
    """Record the integration's start, audio and cleanup at its talkback boundary."""

    def __init__(
        self,
        *,
        push_to_talk: bool = False,
        talk_limit: float | None = None,
        route: TalkbackRoute = TalkbackRoute.P2P,
    ) -> None:
        self.active = False
        self.format = SimpleNamespace(sample_rate=16_000, samples_per_frame=1024, bitrate=32_000)
        self.descriptor = SimpleNamespace(
            push_to_talk=push_to_talk, talk_limit=talk_limit, route=route
        )
        self.audio = asyncio.Event()
        self.reject_next = False
        self.exited = asyncio.Event()
        self.unready: str | None = None
        self.live_audio: LiveAudio | None = LiveAudio.AAC_LC
        self.refuse: Exception | None = None
        self.leave: asyncio.Event | None = None
        self.leave_error: Exception | None = None
        self.setup = 0.0
        self.entered = 0

    @property
    def talkback_ready(self) -> bool:
        raise AssertionError("readiness is asked for the camera's descriptor")

    def talkback_unready_reason(self, descriptor: object) -> str | None:
        assert descriptor is self.descriptor
        return self.unready

    @asynccontextmanager
    async def async_talkback(self, descriptor: object) -> AsyncIterator[_SessionProbe]:
        assert descriptor is self.descriptor
        if self.refuse is not None:
            raise self.refuse
        await asyncio.sleep(self.setup)
        self.entered += 1
        self.exited.clear()
        self.active = True
        limit = self.descriptor.talk_limit
        timer = (
            None
            if limit is None
            else asyncio.get_running_loop().call_later(limit, setattr, self, "active", False)
        )
        try:
            yield self
        finally:
            if timer is not None:
                timer.cancel()
            if self.leave is not None:
                await self.leave.wait()
            self.active = False
            self.exited.set()
            if self.leave_error is not None:
                raise self.leave_error

    async def send(self, aac: bytes) -> None:
        assert aac
        if self.reject_next:
            self.reject_next = False
            raise ValueError("Empty AAC-LC access unit")
        self.audio.set()


def _use(
    monkeypatch: pytest.MonkeyPatch, probe: _SessionProbe, entry_id: str = "test-account"
) -> None:
    monkeypatch.setattr(
        talkback,
        "_target",
        lambda _hass, _entity: SimpleNamespace(
            entry_id=entry_id, broadcast=probe, descriptor=probe.descriptor
        ),
    )


async def _start(client: Any, msg_id: int = 1, entity: str = _ENTITY) -> None:
    await client.send_json(
        {"id": msg_id, "type": f"{_API}/start", "entity_id": entity, "sample_rate": 16000}
    )


async def _talk_until_stopped(client: Any, ready: dict[str, Any], first_id: int) -> Any:
    """Send silent frames as a held button does until the session reports stopped."""
    pcm = base64.b64encode(bytes(2 * ready["frame_samples"])).decode()
    msg_id = first_id
    async with asyncio.timeout(3):
        while True:
            await client.send_json(
                {
                    "id": msg_id,
                    "type": f"{_API}/audio",
                    "entity_id": _ENTITY,
                    "token": ready["token"],
                    "pcm": pcm,
                }
            )
            msg_id += 1
            while True:
                reply = await client.receive_json()
                if reply.get("type") == "event":
                    return reply["event"]
                if reply.get("id") == msg_id - 1:
                    break
            await asyncio.sleep(0.02)


async def test_unavailable_camera_cannot_start_talkback(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    assert await async_setup_component(hass, "websocket_api", {})
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": f"{_API}/status", "entity_id": _ENTITY})
    assert (await client.receive_json())["result"] == {"available": False}
    await client.send_json(
        {"id": 2, "type": f"{_API}/start", "entity_id": _ENTITY, "sample_rate": 16000}
    )
    assert (await client.receive_json())["error"]["code"] == "talkback_unavailable"


@pytest.mark.parametrize("reject_first", [False, True], ids=["normal", "first-frame-rejected"])
async def test_only_the_owner_can_send_audio_and_disconnect_releases_talkback(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    reject_first: bool,
) -> None:
    assert await async_setup_component(hass, "websocket_api", {})
    caplog.set_level(logging.DEBUG, logger=talkback.__name__)
    probe = _SessionProbe()
    probe.reject_next = reject_first
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    owner = await hass_ws_client(hass)
    other = await hass_ws_client(hass)
    start = {"id": 1, "type": f"{_API}/start", "entity_id": _ENTITY, "sample_rate": 44100}
    await owner.send_json(start)
    assert (await owner.receive_json())["success"]
    event = (await owner.receive_json())["event"]
    assert event["state"] == "ready"
    assert event["frame_samples"] == 2822

    await other.send_json(start)
    assert (await other.receive_json())["error"]["code"] == "talkback_busy"
    audio = {"type": f"{_API}/audio", "entity_id": _ENTITY, "token": event["token"]}
    silent = base64.b64encode(bytes(2 * event["frame_samples"])).decode()
    await other.send_json({"id": 2, **audio, "pcm": silent})
    assert (await other.receive_json())["error"]["code"] == "talkback_inactive"
    await owner.send_json({"id": 2, **audio, "pcm": "bad"})
    assert (await owner.receive_json())["error"]["code"] == "talkback_invalid_audio"
    for msg_id in range(3, 11):
        await owner.send_json({"id": msg_id, **audio, "pcm": silent})
        reply = await owner.receive_json()
        assert reply.get("success"), reply
        await asyncio.sleep(0.01)
    await asyncio.wait_for(probe.audio.wait(), 2)
    drops = [
        record.levelno
        for record in caplog.records
        if "Skipping rejected talkback frame" in record.message
    ]
    assert drops == ([logging.DEBUG] if reject_first else [])

    await owner.close()
    await asyncio.wait_for(probe.exited.wait(), 2)
    await other.send_json({**start, "id": 3})
    assert (await other.receive_json())["success"]
    assert (await other.receive_json())["event"]["state"] == "ready"


async def test_a_ready_session_without_microphone_audio_reports_its_own_timeout(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe()
    monkeypatch.setattr(talkback, "_MICROPHONE_IDLE_TIMEOUT", 0.05)
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": f"{_API}/start", "entity_id": _ENTITY, "sample_rate": 16000}
    )
    assert (await client.receive_json())["success"]
    assert (await client.receive_json())["event"]["state"] == "ready"
    async with asyncio.timeout(1):
        stopped = (await client.receive_json())["event"]
    assert stopped == {
        "state": "stopped",
        "error": "No microphone audio received. Check your microphone and try again.",
    }
    assert probe.exited.is_set()


async def test_unloading_the_account_ends_talkback_on_an_open_connection(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    entity = entity_id_for(hass, "camera", SYNTHETIC.camera_sn, CAMERA_KEY)
    probe = _SessionProbe()
    _use(monkeypatch, probe, entry.entry_id)
    owner = await hass_ws_client(hass)
    await owner.send_json(
        {"id": 1, "type": f"{_API}/start", "entity_id": entity, "sample_rate": 16000}
    )
    assert (await owner.receive_json())["success"]
    started = (await owner.receive_json())["event"]
    assert started["state"] == "ready"

    assert await hass.config_entries.async_unload(entry.entry_id)

    assert probe.exited.is_set()
    assert (await owner.receive_json())["event"] == {"state": "stopped", "error": None}


async def test_supported_doorbell_receives_browser_audio_on_the_shared_live_view(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    monkeypatch: pytest.MonkeyPatch,
    hass_read_only_access_token: str,
) -> None:
    """The registered camera uses the SDK's capability data, encoder format and lease."""
    serial = "T8210P2000054321"
    fake_cloud.client_country = "DE"
    fake_cloud.country_regions = {"DE": "eu"}
    fake_cloud.devices.append(camera_device(serial, channel=1, name="Doorbell"))
    entry = await set_up_warm(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity = entity_id_for(hass, "camera", serial, CAMERA_KEY)
    await client.send_json({"id": 1, "type": f"{_API}/status", "entity_id": entity})
    result = (await client.receive_json())["result"]
    assert result == {"available": True, "mode": "full", "talk_limit": None, "blocked": None}
    # Read permission lets a user ask, but Talk needs control.
    reader = await hass_ws_client(hass, hass_read_only_access_token)
    await reader.send_json({"id": 1, "type": f"{_API}/status", "entity_id": entity})
    assert (await reader.receive_json())["result"] == {"available": False}

    commands: list[tuple[int, int]] = []
    audio: list[tuple[int, bytes]] = []
    received = asyncio.Event()
    receive_command = fake_station._on_session_frame
    receive_frame = fake_station._on_frame

    def on_command(kind: int, subheader: bytes, payload: bytes) -> None:
        if kind in (1005, 1006):
            commands.append((kind, subheader[2]))
            fake_station.send_receipt(kind, 0, dev_type=subheader[2])
        else:
            receive_command(kind, subheader, payload)

    def on_frame(kind: int, subheader: bytes, payload: bytes) -> None:
        if kind == FrameType.AUDIO_FRAME:
            audio.append((subheader[2], parse_audio_frame(payload).data))
            received.set()
        else:
            receive_frame(kind, subheader, payload)

    monkeypatch.setattr(fake_station, "_on_session_frame", on_command)
    monkeypatch.setattr(fake_station, "_on_frame", on_frame)
    manager = runtime.streaming(entry)
    assert manager is not None
    broadcast = manager.broadcast(serial)
    assert broadcast is not None
    async with aclosing(broadcast.subscribe()) as live:
        assert await anext(live)
        await client.send_json(
            {"id": 3, "type": f"{_API}/start", "entity_id": entity, "sample_rate": 16000}
        )
        assert (await client.receive_json())["success"]
        ready = (await client.receive_json())["event"]
        assert (ready["state"], ready["frame_samples"]) == ("ready", 1024)

        pcm = base64.b64encode(bytes(2 * ready["frame_samples"])).decode()
        for message_id in range(4, 10):
            await client.send_json(
                {
                    "id": message_id,
                    "type": f"{_API}/audio",
                    "entity_id": entity,
                    "token": ready["token"],
                    "pcm": pcm,
                }
            )
            assert (await client.receive_json())["success"]
        await asyncio.wait_for(received.wait(), 3)
        assert all(channel == 1 and frame.startswith(b"\xff\xf9\x60") for channel, frame in audio)

        await client.close()
        async with asyncio.timeout(3):
            while (1006, 1) not in commands:
                await asyncio.sleep(0.01)
        assert commands == [(1005, 1), (1006, 1)]
        assert fake_station.live_opens == [1]
        assert await anext(live)


async def test_push_to_talk_and_full_duplex_cameras_report_their_talk_mode(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A half-duplex camera offers hold-to-talk with the library's limit per press; full duplex
    keeps its toggle."""
    # The fake leaves the doorbell's quick response list unanswered during setup.
    monkeypatch.setattr(session_module, "COMMAND_RESULT_TIMEOUT", 1.0)
    full_serial = "T8210P2000054321"
    fake_cloud.client_country = "DE"
    fake_cloud.country_regions = {"DE": "eu"}
    fake_cloud.devices.append(camera_device(full_serial, channel=1, name="Doorbell"))
    await set_up_warm(hass, seed_warm_cache)
    half = entity_id_for(hass, "camera", SYNTHETIC.camera_sn, CAMERA_KEY)
    full = entity_id_for(hass, "camera", full_serial, CAMERA_KEY)
    _entry, station, _serial = get_camera_target(hass, half)
    assert station.talkback_support(SYNTHETIC.camera_sn).support is Support.DECLARED
    half_descriptor = station.talkback(SYNTHETIC.camera_sn)
    assert half_descriptor is not None
    assert half_descriptor.push_to_talk
    full_descriptor = station.talkback(full_serial)
    assert full_descriptor is not None
    assert not full_descriptor.push_to_talk

    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": f"{_API}/status", "entity_id": half})
    assert (await client.receive_json())["result"] == {
        "available": True,
        "mode": "half",
        "talk_limit": 60.0,
        "blocked": None,
    }
    await client.send_json({"id": 2, "type": f"{_API}/status", "entity_id": full})
    assert (await client.receive_json())["result"] == {
        "available": True,
        "mode": "full",
        "talk_limit": None,
        "blocked": None,
    }
    monkeypatch.setattr(
        Station, "talkback_blockers", lambda _station, _serial: (TalkbackBlocker.SPEAKER_OFF,)
    )
    await client.send_json({"id": 3, "type": f"{_API}/status", "entity_id": half})
    assert (await client.receive_json())["result"]["blocked"] == "speaker_off"


@pytest.mark.parametrize(
    ("blockers", "full", "half", "webrtc"),
    [
        ((TalkbackBlocker.MICROPHONE_OFF,), "microphone_off", None, None),
        ((TalkbackBlocker.SPEAKER_OFF,), "speaker_off", "speaker_off", "speaker_off"),
        (
            (TalkbackBlocker.MICROPHONE_OFF, TalkbackBlocker.SPEAKER_OFF),
            "speaker_off",
            "speaker_off",
            "speaker_off",
        ),
        ((), None, None, None),
    ],
    ids=["microphone-off", "speaker-off", "both-off", "none"],
)
async def test_status_names_the_switch_that_keeps_talk_from_working_in_its_mode(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    monkeypatch: pytest.MonkeyPatch,
    blockers: tuple[TalkbackBlocker, ...],
    full: str | None,
    half: str | None,
    webrtc: str | None,
) -> None:
    """Full duplex over P2P needs the camera's speaker and its live audio; hold-to-talk, and
    either mode over WebRTC, only the speaker."""
    assert await async_setup_component(hass, "websocket_api", {})
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    replies = []
    modes = (
        (False, TalkbackRoute.P2P),
        (True, TalkbackRoute.P2P),
        (False, TalkbackRoute.WEBRTC),
        (True, TalkbackRoute.WEBRTC),
    )
    for msg_id, (push_to_talk, route) in enumerate(modes, start=1):
        descriptor = SimpleNamespace(push_to_talk=push_to_talk, talk_limit=None, route=route)
        monkeypatch.setattr(
            talkback,
            "_target",
            lambda _hass, _entity, d=descriptor: SimpleNamespace(descriptor=d, blockers=blockers),
        )
        await client.send_json({"id": msg_id, "type": f"{_API}/status", "entity_id": _ENTITY})
        replies.append((await client.receive_json())["result"]["blocked"])
    assert replies == [full, half, webrtc, webrtc]


@pytest.mark.parametrize("live_audio", [None, LiveAudio.OTHER], ids=["no-audio", "other-audio"])
async def test_hold_to_talk_starts_without_live_audio_once_the_view_is_ready(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    monkeypatch: pytest.MonkeyPatch,
    live_audio: LiveAudio | None,
) -> None:
    """Half duplex waits for the descriptor's own readiness, not for AAC-LC live audio."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(push_to_talk=True, talk_limit=60.0)
    probe.live_audio = live_audio
    probe.unready = "Open the live view before starting talkback"
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await _start(client)
    assert (await client.receive_json())["success"]
    await asyncio.sleep(0.3)
    assert probe.entered == 0
    probe.unready = None
    async with asyncio.timeout(1):
        assert (await client.receive_json())["event"]["state"] == "ready"
    assert probe.entered == 1


@pytest.mark.parametrize(
    ("push_to_talk", "route", "live_audio", "error"),
    [
        (True, TalkbackRoute.P2P, LiveAudio.AAC_ELD, talkback.LIVE_AUDIO_AAC_ELD),
        (False, TalkbackRoute.P2P, LiveAudio.AAC_ELD, talkback.LIVE_AUDIO_AAC_ELD),
        (False, TalkbackRoute.P2P, LiveAudio.OTHER, talkback.LIVE_AUDIO_OTHER),
        (True, TalkbackRoute.WEBRTC, LiveAudio.AAC_ELD, talkback.WEBRTC_AUDIO_AAC_ELD),
        (False, TalkbackRoute.WEBRTC, LiveAudio.AAC_ELD, talkback.WEBRTC_AUDIO_AAC_ELD),
    ],
    ids=["half-eld", "full-eld", "full-other", "webrtc-half-eld", "webrtc-full-eld"],
)
async def test_live_audio_talkback_cannot_answer_fails_at_once(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    monkeypatch: pytest.MonkeyPatch,
    push_to_talk: bool,
    route: TalkbackRoute,
    live_audio: LiveAudio,
    error: str,
) -> None:
    """A camera whose live audio talkback cannot pair with says so instead of timing out."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(push_to_talk=push_to_talk, route=route)
    probe.live_audio = live_audio
    probe.unready = "not ready"
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await _start(client)
    assert (await client.receive_json())["success"]
    async with asyncio.timeout(1):
        assert (await client.receive_json())["event"] == {"state": "stopped", "error": error}
    assert probe.entered == 0


@pytest.mark.parametrize(
    ("push_to_talk", "route", "live_audio", "error"),
    [
        (False, TalkbackRoute.P2P, None, talkback.NO_LIVE_AUDIO),
        (True, TalkbackRoute.P2P, None, _NO_VIDEO),
        (False, TalkbackRoute.WEBRTC, None, _NO_VIDEO),
        (False, TalkbackRoute.WEBRTC, LiveAudio.OTHER, _NO_VIDEO),
    ],
    ids=["full", "half", "webrtc-full", "webrtc-full-other-audio"],
)
async def test_a_view_without_live_audio_times_out_with_the_reason_for_its_mode(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    monkeypatch: pytest.MonkeyPatch,
    push_to_talk: bool,
    route: TalkbackRoute,
    live_audio: LiveAudio | None,
    error: str,
) -> None:
    """Only full duplex over P2P needs live audio, so only it names the camera's microphone;
    over WebRTC no audio but AAC-ELD ends the wait early."""
    assert await async_setup_component(hass, "websocket_api", {})
    monkeypatch.setattr(talkback, "_READY_TIMEOUT", 0.2)
    probe = _SessionProbe(push_to_talk=push_to_talk, route=route)
    probe.live_audio = live_audio
    probe.unready = "not ready"
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await _start(client)
    assert (await client.receive_json())["success"]
    async with asyncio.timeout(1):
        assert (await client.receive_json())["event"] == {"state": "stopped", "error": error}


async def test_a_press_held_past_the_talk_limit_asks_to_press_again(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The library ends a press at its limit; the card is told to press again."""
    caplog.set_level(logging.DEBUG, logger=talkback.__name__)
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(push_to_talk=True, talk_limit=0.3)
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await _start(client)
    assert (await client.receive_json())["success"]
    ready = (await client.receive_json())["event"]
    stopped = await _talk_until_stopped(client, ready, 2)
    assert stopped == {"state": "stopped", "error": talkback.talk_limit_reached(0.3)}
    await hass.async_block_till_done()
    assert [r.getMessage() for r in caplog.records if r.name == talkback.__name__] == [
        f"Talkback on {_ENTITY} ready (half duplex)",
        f"Talkback on {_ENTITY} ended: {talkback.talk_limit_reached(0.3)}",
    ]
    assert talkback.talk_limit_reached(60.0) == (
        "Talk reached its 60 s limit. Press and hold Talk again to keep talking."
    )


class _PacedProbe(_SessionProbe):
    """A speaker whose frame waits for its pacing slot across the limit, then raises as the
    library's send does once the limit closed the speaker."""

    async def send(self, aac: bytes) -> None:
        assert aac
        while self.active:
            await asyncio.sleep(0.01)
        raise UnsupportedError("Talkback reached its limit")


async def test_a_limit_reached_while_a_frame_waits_asks_to_press_again(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The library's after-limit refusal of a paced frame reads as the limit, not a failure."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _PacedProbe(push_to_talk=True, talk_limit=0.3)
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await _start(client)
    assert (await client.receive_json())["success"]
    ready = (await client.receive_json())["event"]
    stopped = await _talk_until_stopped(client, ready, 2)
    assert stopped == {"state": "stopped", "error": talkback.talk_limit_reached(0.3)}


async def test_a_refused_frame_while_the_speaker_still_talks_is_a_failure(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a refusal from a speaker that is no longer active ends the press quietly."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(push_to_talk=True, talk_limit=60.0)

    async def refuse(aac: bytes) -> None:
        raise UnsupportedError("The talkback stream has ended")

    probe.send = refuse  # type: ignore[method-assign]
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await _start(client)
    assert (await client.receive_json())["success"]
    ready = (await client.receive_json())["event"]
    stopped = await _talk_until_stopped(client, ready, 2)
    assert stopped == {"state": "stopped", "error": "The camera could not continue talkback."}


class _HandshakeRefusedProbe(_SessionProbe):
    """A speaker whose paced frame waits across the limit, then meets a handshake reply."""

    async def send(self, aac: bytes) -> None:
        assert aac
        while self.active:
            await asyncio.sleep(0.01)
        raise UnsupportedConnInitError("3 bytes", length=3, version=1, encryption=0)


async def test_a_handshake_reply_after_the_limit_is_a_failure_not_the_limit(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A handshake reply is a refused connection even once the speaker closed."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _HandshakeRefusedProbe(push_to_talk=True, talk_limit=0.3)
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await _start(client)
    assert (await client.receive_json())["success"]
    ready = (await client.receive_json())["event"]
    stopped = await _talk_until_stopped(client, ready, 2)
    assert stopped == {"state": "stopped", "error": "The camera could not continue talkback."}
    assert probe.exited.is_set()


async def test_a_press_whose_live_view_ends_before_the_limit_stops_without_an_error(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a press as long as the limit reads as the limit."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(push_to_talk=True, talk_limit=30.0)
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await _start(client)
    assert (await client.receive_json())["success"]
    ready = (await client.receive_json())["event"]
    hass.loop.call_later(0.2, setattr, probe, "active", False)
    assert await _talk_until_stopped(client, ready, 2) == {"state": "stopped", "error": None}


@pytest.mark.parametrize(
    ("route", "refusal", "error"),
    [
        (TalkbackRoute.P2P, TalkbackBusyError(1005, -114), talkback.OTHER_CLIENT_TALKING),
        (TalkbackRoute.P2P, DeviceBusyError("in use"), talkback.STATION_SPEAKER_BUSY),
        (TalkbackRoute.P2P, DeviceTimeoutError("no answer"), talkback.NOT_ANSWERED),
        (TalkbackRoute.WEBRTC, TalkbackBusyError(1005, -114), talkback.OTHER_CLIENT_TALKING),
        (TalkbackRoute.WEBRTC, DeviceBusyError("in use"), talkback.WEBRTC_SPEAKER_BUSY),
        (TalkbackRoute.WEBRTC, DeviceTimeoutError("no data call"), talkback.NOT_ANSWERED),
        (TalkbackRoute.WEBRTC, CallRefusedError("480"), talkback.WEBRTC_CALL_REFUSED),
        (TalkbackRoute.WEBRTC, CommunicationError("lost"), _NOT_CONTINUED),
    ],
    ids=[
        "other-client",
        "station-session",
        "timeout",
        "webrtc-other-client",
        "webrtc-other-view",
        "webrtc-timeout",
        "webrtc-480",
        "webrtc-lost",
    ],
)
async def test_a_refused_press_says_why_and_what_helps(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    monkeypatch: pytest.MonkeyPatch,
    route: TalkbackRoute,
    refusal: Exception,
    error: str,
) -> None:
    """Another client talking, another press of ours, a silent camera and a refused call read
    differently; the busy speaker is the station's over P2P, the camera's over WebRTC."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(push_to_talk=True, talk_limit=60.0, route=route)
    probe.refuse = refusal
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await _start(client)
    assert (await client.receive_json())["success"]
    async with asyncio.timeout(1):
        assert (await client.receive_json())["event"] == {"state": "stopped", "error": error}


async def test_a_new_press_from_the_same_card_waits_for_the_previous_one_to_end(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Release then press again: the second press starts once the first has left its context."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(push_to_talk=True, talk_limit=60.0)
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    owner = await hass_ws_client(hass)
    other = await hass_ws_client(hass)
    await _start(owner)
    assert (await owner.receive_json())["success"]
    assert (await owner.receive_json())["event"]["state"] == "ready"

    probe.leave = asyncio.Event()
    await owner.send_json({"id": 2, "type": "unsubscribe_events", "subscription": 1})
    assert (await owner.receive_json())["success"]
    await _start(other, 1)
    assert (await other.receive_json())["error"]["code"] == "talkback_busy"
    await _start(owner, 3)
    assert (await owner.receive_json())["success"]
    await asyncio.sleep(0.2)
    assert probe.entered == 1
    probe.leave.set()
    async with asyncio.timeout(1):
        assert (await owner.receive_json())["event"]["state"] == "ready"
    assert probe.entered == 2
    probe.leave = None
    await asyncio.sleep(0.05)
    await _start(other, 2)
    assert (await other.receive_json())["error"]["code"] == "talkback_busy"


async def test_unloading_during_a_chained_press_waits_for_the_first_press_to_leave(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account's station sessions close only after the press still leaving the speaker."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(push_to_talk=True, talk_limit=60.0)
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    owner = await hass_ws_client(hass)
    await _start(owner)
    assert (await owner.receive_json())["success"]
    assert (await owner.receive_json())["event"]["state"] == "ready"
    probe.leave = asyncio.Event()
    await owner.send_json({"id": 2, "type": "unsubscribe_events", "subscription": 1})
    assert (await owner.receive_json())["success"]
    await _start(owner, 3)
    assert (await owner.receive_json())["success"]

    unload = hass.async_create_task(talkback.async_stop_entry(hass, "test-account"))
    await asyncio.sleep(0.2)
    assert not unload.done()
    assert not probe.exited.is_set()
    probe.leave.set()
    async with asyncio.timeout(1):
        await unload
    assert probe.exited.is_set()
    assert probe.entered == 1
    assert (await owner.receive_json()) == {
        "id": 3,
        "type": "event",
        "event": {"state": "stopped", "error": None},
    }
    probe.leave = None


async def _tap_tap(owner: Any, probe: _SessionProbe) -> asyncio.Event:
    """Press 1 talks and is released while it still leaves the speaker; press 2 is pressed
    and released while it waits for press 1."""
    await _start(owner)
    assert (await owner.receive_json())["success"]
    assert (await owner.receive_json())["event"]["state"] == "ready"
    leave = probe.leave = asyncio.Event()
    await owner.send_json({"id": 2, "type": "unsubscribe_events", "subscription": 1})
    assert (await owner.receive_json())["success"]
    await _start(owner, 3)
    assert (await owner.receive_json())["success"]
    await owner.send_json({"id": 4, "type": "unsubscribe_events", "subscription": 3})
    assert (await owner.receive_json())["success"]
    await asyncio.sleep(0.1)
    return leave


async def test_a_press_after_a_released_waiting_press_still_waits_for_the_first(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tap, tap, hold: the held press enters the speaker only after the first press left it."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(push_to_talk=True, talk_limit=60.0)
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    owner = await hass_ws_client(hass)
    leave = await _tap_tap(owner, probe)
    await _start(owner, 5)
    assert (await owner.receive_json())["success"]
    await asyncio.sleep(0.2)
    assert probe.entered == 1
    leave.set()
    async with asyncio.timeout(1):
        assert (await owner.receive_json())["event"]["state"] == "ready"
    assert probe.entered == 2
    probe.leave = None


async def test_unloading_after_a_released_waiting_press_waits_for_the_first(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tap, tap, unload: the account closes only after the first press left the speaker."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(push_to_talk=True, talk_limit=60.0)
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    owner = await hass_ws_client(hass)
    leave = await _tap_tap(owner, probe)
    unload = hass.async_create_task(talkback.async_stop_entry(hass, "test-account"))
    await asyncio.sleep(0.2)
    assert not unload.done()
    leave.set()
    async with asyncio.timeout(1):
        await unload
    assert probe.exited.is_set()
    assert probe.entered == 1
    assert _ENTITY not in hass.data[talkback._SESSIONS]
    probe.leave = None


async def test_a_second_press_from_another_card_is_refused_while_one_is_held(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A press that is still held keeps the camera's speaker, even for the same card."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(push_to_talk=True, talk_limit=60.0)
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    owner = await hass_ws_client(hass)
    await _start(owner)
    assert (await owner.receive_json())["success"]
    assert (await owner.receive_json())["event"]["state"] == "ready"
    await _start(owner, 2)
    assert (await owner.receive_json())["error"]["code"] == "talkback_busy"


@pytest.mark.parametrize(
    ("route", "error"),
    [
        (TalkbackRoute.P2P, None),
        (TalkbackRoute.WEBRTC, talkback.WEBRTC_AUDIO_AAC_ELD),
    ],
    ids=["p2p", "webrtc"],
)
async def test_live_aac_eld_that_arrives_during_a_talk_is_named_over_webrtc(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    monkeypatch: pytest.MonkeyPatch,
    route: TalkbackRoute,
    error: str | None,
) -> None:
    """The camera's first audio can come after the press and then ends the talk."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(route=route)
    probe.live_audio = None
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await _start(client)
    assert (await client.receive_json())["success"]
    ready = (await client.receive_json())["event"]

    def audio_arrives() -> None:
        probe.live_audio = LiveAudio.AAC_ELD
        probe.active = False

    hass.loop.call_later(0.1, audio_arrives)
    assert await _talk_until_stopped(client, ready, 2) == {"state": "stopped", "error": error}


@pytest.mark.parametrize("where", ["start", "stop"])
async def test_a_talk_that_fails_after_live_aac_eld_arrived_names_the_audio(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    """The library refuses the start, or loses the stop, of a talk that AAC-ELD ended."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(route=TalkbackRoute.WEBRTC)
    probe.live_audio = LiveAudio.AAC_ELD
    if where == "start":
        probe.refuse = UnsupportedError("Talkback ended")
    else:
        probe.leave_error = CommunicationError("the data call is gone")
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await _start(client)
    assert (await client.receive_json())["success"]
    event = (await client.receive_json())["event"]
    if where == "stop":
        hass.loop.call_later(0.1, setattr, probe, "active", False)
        event = await _talk_until_stopped(client, event, 2)
    assert event == {"state": "stopped", "error": talkback.WEBRTC_AUDIO_AAC_ELD}


def test_the_card_waits_longer_than_a_talk_can_take_to_start() -> None:
    """The card's setup timer covers the previous talk's stop, the wait for the live view, the
    station's data call and the camera's answer, with a small margin for the browser."""
    source = card.CARD_FILE.with_name("eufy-talkback.js").read_text(encoding="utf-8")
    match = re.search(r"^const SETUP_MS = (\d+);$", source, re.MULTILINE)
    assert match is not None
    assert source.count("SETUP_MS)") == 1
    longest = (
        rtc_talkback.REPLY_TIMEOUT
        + talkback._READY_TIMEOUT
        + rtc_talkback.TALK_DATA_CALL_TIMEOUT
        + rtc_talkback.REPLY_TIMEOUT
    )
    assert 0 < int(match.group(1)) / 1000 - longest <= 10


@pytest.mark.parametrize("live_audio", [LiveAudio.AAC_LC, LiveAudio.AAC_ELD])
async def test_a_long_setup_does_not_count_for_the_talk_limit(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    monkeypatch: pytest.MonkeyPatch,
    live_audio: LiveAudio,
) -> None:
    """The limit runs from the talk's start: one that ended early after a slow setup did not
    reach it, and says so when the camera's sound ended it."""
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe(push_to_talk=True, talk_limit=1.0, route=TalkbackRoute.WEBRTC)
    probe.setup = 1.0
    _use(monkeypatch, probe)
    talkback.async_setup(hass)
    client = await hass_ws_client(hass)
    await _start(client)
    assert (await client.receive_json())["success"]
    ready = (await client.receive_json())["event"]

    def end() -> None:
        probe.live_audio = live_audio
        probe.active = False

    hass.loop.call_later(0.1, end)
    error = talkback.WEBRTC_AUDIO_AAC_ELD if live_audio is LiveAudio.AAC_ELD else None
    assert await _talk_until_stopped(client, ready, 2) == {"state": "stopped", "error": error}
