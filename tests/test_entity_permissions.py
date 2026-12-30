"""Which permission on a camera each websocket command and view that names one asks for."""

from __future__ import annotations

from collections.abc import Callable
from http import HTTPStatus
from typing import Any, Final

import pytest
from conftest import entity_id_for, set_up_warm
from eufy_home_security import EufySecurity
from eufy_home_security.testing import SYNTHETIC
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, MockUser
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from custom_components.eufy_home_security import history, preset_upload, station_recordings
from custom_components.eufy_home_security.const import DOMAIN

UNKNOWN: Final = "camera.unknown"
# Each command that takes an entity: the permission it asks for, and its other fields.
COMMANDS: Final[dict[str, tuple[str, dict[str, Any]]]] = {
    station_recordings.WS_LIST: (POLICY_READ, {}),
    station_recordings.WS_DAYS: (POLICY_READ, {"month": dt_util.now().strftime("%Y-%m")}),
    station_recordings.WS_PLAY: (POLICY_READ, {"ref": "v1.r.garbled"}),
    station_recordings.WS_FETCH: (POLICY_CONTROL, {"ref": "v1.r.garbled"}),
    history.WS_HISTORY_FOLDER: (POLICY_READ, {}),
    preset_upload.WS_PRESET_IMAGE: (POLICY_CONTROL, {"preset": 0, "image": "x"}),
    f"{DOMAIN}/talkback/status": (POLICY_READ, {}),
}
# Refuse with a code of their own: Talk is unavailable to a user without control, and its
# audio goes only to the session the same connection started.
OWN_REFUSAL: Final[dict[str, tuple[dict[str, Any], str]]] = {
    f"{DOMAIN}/talkback/start": ({"sample_rate": 16_000}, "talkback_unavailable"),
    f"{DOMAIN}/talkback/audio": ({"token": "x", "pcm": "x"}, "talkback_inactive"),
}


@pytest.fixture
async def entry(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> MockConfigEntry:
    return await set_up_warm(hass, seed_warm_cache)


def _camera(hass: HomeAssistant) -> str:
    return entity_id_for(hass, "camera", SYNTHETIC.camera_sn, "camera")


def _allow(user: MockUser, entity_id: str, *permissions: str) -> None:
    """Leave ``user`` only ``permissions``, on ``entity_id`` alone."""
    user.groups = []
    user.mock_policy({"entities": {"entity_ids": {entity_id: dict.fromkeys(permissions, True)}}})


def test_every_command_that_names_an_entity_is_listed_here(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    named = {
        command
        for command, (_handler, schema) in hass.data["websocket_api"].items()
        if command.startswith(f"{DOMAIN}/")
        and schema
        and ATTR_ENTITY_ID in {str(key) for key in schema.schema}
    }
    assert named == {*COMMANDS, *OWN_REFUSAL}


@pytest.mark.parametrize("command", COMMANDS)
async def test_a_command_asks_for_its_permission_on_the_camera(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_user: MockUser,
    hass_read_only_access_token: str,
    entry: MockConfigEntry,
    command: str,
) -> None:
    """Without it the answer is ``unauthorized``, the same for an entity that does not
    exist; the other permission alone is not enough."""
    needed, fields = COMMANDS[command]
    other = POLICY_READ if needed == POLICY_CONTROL else POLICY_CONTROL
    client = await hass_ws_client(hass, hass_read_only_access_token)
    camera = _camera(hass)

    async def code(entity_id: str) -> str | None:
        await client.send_json_auto_id({"type": command, "entity_id": entity_id, **fields})
        reply = await client.receive_json()
        return None if reply["success"] else str(reply["error"]["code"])

    _allow(hass_read_only_user, camera, other)
    assert [await code(camera), await code(UNKNOWN)] == ["unauthorized"] * 2
    _allow(hass_read_only_user, camera, needed)
    assert await code(camera) != "unauthorized"
    await client.close()
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("command", OWN_REFUSAL)
async def test_talk_needs_control_of_the_camera(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_user: MockUser,
    hass_read_only_access_token: str,
    entry: MockConfigEntry,
    command: str,
) -> None:
    fields, refusal = OWN_REFUSAL[command]
    _allow(hass_read_only_user, _camera(hass), POLICY_READ)
    client = await hass_ws_client(hass, hass_read_only_access_token)
    for entity_id in (_camera(hass), UNKNOWN):
        await client.send_json_auto_id({"type": command, "entity_id": entity_id, **fields})
        reply = await client.receive_json()
        assert reply["error"]["code"] == refusal
    await client.close()
    await hass.config_entries.async_unload(entry.entry_id)


async def test_the_thumbnail_view_asks_for_read_permission_on_the_camera(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_read_only_user: MockUser,
    hass_read_only_access_token: str,
    entry: MockConfigEntry,
) -> None:
    """403, not the 401 Home Assistant counts as a failed sign-in, for a camera the user
    may not see and for one that does not exist alike."""
    client = await hass_client(hass_read_only_access_token)

    async def status(entity_id: str) -> int:
        url = station_recordings.THUMB_URL.format(entity_id=entity_id, ref="v1.r.garbled")
        return (await client.get(url)).status

    _allow(hass_read_only_user, _camera(hass), POLICY_CONTROL)
    assert [await status(_camera(hass)), await status(UNKNOWN)] == [HTTPStatus.FORBIDDEN] * 2
    _allow(hass_read_only_user, _camera(hass), POLICY_READ)
    assert await status(_camera(hass)) == HTTPStatus.NOT_FOUND
    await hass.config_entries.async_unload(entry.entry_id)
