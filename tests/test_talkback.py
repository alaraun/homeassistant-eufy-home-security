"""Talkback subscriptions are scoped to the requesting Home Assistant connection."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import pytest
from conftest import SYNTHETIC, entity_id_for, set_up_warm
from eufy_home_security import EufySecurity
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.eufy_home_security import talkback
from custom_components.eufy_home_security.const import CAMERA_KEY

_API = "eufy_home_security/talkback"
_ENTITY = "camera.test_doorbell"


class _SessionProbe:
    """Record the integration's start, audio and cleanup at its talkback boundary."""

    talkback_ready = True

    def __init__(self) -> None:
        self.active = False
        self.audio = asyncio.Event()
        self.exited = asyncio.Event()

    @asynccontextmanager
    async def async_talkback(self) -> AsyncIterator[_SessionProbe]:
        self.active = True
        try:
            yield self
        finally:
            self.active = False
            self.exited.set()

    def send(self, aac: bytes) -> None:
        assert aac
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


async def test_only_the_owner_can_send_audio_and_disconnect_releases_talkback(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await async_setup_component(hass, "websocket_api", {})
    probe = _SessionProbe()
    monkeypatch.setattr(talkback, "_target", lambda _hass, _entity: ("test-account", probe))
    talkback.async_setup(hass)
    owner = await hass_ws_client(hass)
    other = await hass_ws_client(hass)
    start = {"id": 1, "type": f"{_API}/start", "entity_id": _ENTITY, "sample_rate": 16000}
    await owner.send_json(start)
    assert (await owner.receive_json())["success"]
    event = (await owner.receive_json())["event"]
    assert event["state"] == "ready"

    await other.send_json(start)
    assert (await other.receive_json())["error"]["code"] == "talkback_busy"
    audio = {"type": f"{_API}/audio", "entity_id": _ENTITY, "token": event["token"]}
    silent = base64.b64encode(bytes(2048)).decode()
    await other.send_json({"id": 2, **audio, "pcm": silent})
    assert (await other.receive_json())["error"]["code"] == "talkback_inactive"
    await owner.send_json({"id": 2, **audio, "pcm": "bad"})
    assert (await owner.receive_json())["error"]["code"] == "talkback_invalid_audio"
    for msg_id in range(3, 8):
        await owner.send_json({"id": msg_id, **audio, "pcm": silent})
        assert (await owner.receive_json())["success"]
    await asyncio.wait_for(probe.audio.wait(), 2)

    await owner.close()
    await asyncio.wait_for(probe.exited.wait(), 2)
    await other.send_json({**start, "id": 3})
    assert (await other.receive_json())["success"]
    assert (await other.receive_json())["event"]["state"] == "ready"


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
    monkeypatch.setattr(talkback, "_target", lambda _hass, _entity: (entry.entry_id, probe))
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
