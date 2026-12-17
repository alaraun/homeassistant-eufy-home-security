"""Talkback subscriptions are scoped to the requesting Home Assistant connection."""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, asynccontextmanager
from types import SimpleNamespace

import pytest
from conftest import SYNTHETIC, entity_id_for, set_up_warm
from eufy_home_security import EufySecurity
from eufy_home_security.devices.support import Support
from eufy_home_security.p2p import session as session_module
from eufy_home_security.p2p.media import parse_audio_frame
from eufy_home_security.p2p.xzyh import FrameType
from eufy_home_security.testing import FakeCloud, FakeStation
from eufy_home_security.testing.cloud import camera_device
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.eufy_home_security import runtime, talkback
from custom_components.eufy_home_security.camera_target import get_camera_target
from custom_components.eufy_home_security.const import CAMERA_KEY

_API = "eufy_home_security/talkback"
_ENTITY = "camera.test_doorbell"


class _SessionProbe:
    """Record the integration's start, audio and cleanup at its talkback boundary."""

    talkback_ready = True

    def __init__(self) -> None:
        self.active = False
        self.format = SimpleNamespace(sample_rate=16_000, samples_per_frame=1024, bitrate=32_000)
        self.audio = asyncio.Event()
        self.reject_next = False
        self.exited = asyncio.Event()

    @asynccontextmanager
    async def async_talkback(self, _descriptor: object) -> AsyncIterator[_SessionProbe]:
        self.active = True
        try:
            yield self
        finally:
            self.active = False
            self.exited.set()

    async def send(self, aac: bytes) -> None:
        assert aac
        if self.reject_next:
            self.reject_next = False
            raise ValueError("Empty AAC-LC access unit")
        self.audio.set()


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
    monkeypatch.setattr(
        talkback,
        "_target",
        lambda _hass, _entity: SimpleNamespace(
            entry_id="test-account", broadcast=probe, descriptor=None
        ),
    )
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
    monkeypatch.setattr(
        talkback,
        "_target",
        lambda _hass, _entity: SimpleNamespace(
            entry_id="test-account", broadcast=probe, descriptor=None
        ),
    )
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
    monkeypatch.setattr(
        talkback,
        "_target",
        lambda _hass, _entity: SimpleNamespace(
            entry_id=entry.entry_id, broadcast=probe, descriptor=None
        ),
    )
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
    assert result == {"available": True}
    ordinary_camera = entity_id_for(hass, "camera", SYNTHETIC.camera_sn, CAMERA_KEY)
    await client.send_json({"id": 2, "type": f"{_API}/status", "entity_id": ordinary_camera})
    assert (await client.receive_json())["result"] == {"available": False}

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


async def test_push_to_talk_cameras_offer_no_talk_until_hold_to_talk(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    fake_cloud: FakeCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A half-duplex camera with declared talkback reads unavailable; full duplex stays."""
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
    assert (await client.receive_json())["result"] == {"available": False}
    await client.send_json({"id": 2, "type": f"{_API}/status", "entity_id": full})
    assert (await client.receive_json())["result"] == {"available": True}
    await client.send_json(
        {"id": 3, "type": f"{_API}/start", "entity_id": half, "sample_rate": 16000}
    )
    assert (await client.receive_json())["error"]["code"] == "talkback_unavailable"
