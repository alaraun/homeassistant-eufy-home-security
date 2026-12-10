"""A station whose handshake reply has a form the library does not read
(``UnsupportedConnInitError``): its own repair, and commands that say so instead of
"try again"."""

from __future__ import annotations

import ast
import dataclasses
import json
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Final

import pytest
from conftest import (
    add_entry,
    entity_id_for,
    seed_setting,
    set_up_warm,
    setup_entry,
    wait_until,
)
from eufy_home_security import (
    ArmingActivation,
    ArmingMemberResult,
    ArmingOutcome,
    ConnectionChanged,
    DisconnectCause,
    EufySecurity,
    GuardMode,
    KeyRejectedError,
    Station,
    UnsupportedConnInitError,
    redact_serial,
)
from eufy_home_security.testing import (
    SYNTHETIC,
    FakeCloud,
    FakeQuickResponses,
    FakeStation,
    camera_device,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.eufy_home_security import errors, homebase
from custom_components.eufy_home_security.const import (
    ATTR_DEVICE_ID,
    ATTR_DIRECTION,
    ATTR_PRESET,
    ATTR_VOICE_ID,
    CAMERA_KEY,
    DEFAULT_PRESET_KEY,
    DOMAIN,
    EXC_CONNECTION_UNSUPPORTED,
    ISSUE_CONNECTION_UNSUPPORTED,
    LIVE_PRESET_KEY,
    LIVE_ZOOM_KEY,
    PAN_LEFT_KEY,
    QUICK_RESPONSE_KEY,
    SAVE_VIEW_KEY,
    SERVICE_DELETE_PRESET,
    SERVICE_GOTO_PRESET,
    SERVICE_PLAY_QUICK_RESPONSE,
    SERVICE_SAVE_PRESET,
    SERVICE_ZOOM,
)
from custom_components.eufy_home_security.streaming import StreamManager

_STATION: Final = "Home Base"
# A second station of the account, registered by hand: synthetic.
_OTHER_STATION_SN: Final = "T8030P2000054321"
_OTHER_STATION: Final = "Other Base"
# A reply too short to name a cipher: no key can make it unwrap.
_SHORT_REPLY: Final = b"\x01\x02\x03"


def _unsupported(length: int = 3, version: int = 1) -> UnsupportedConnInitError:
    return UnsupportedConnInitError(f"{length} bytes", length=length, version=version, encryption=0)


def _issues(hass: HomeAssistant, entry: MockConfigEntry, kind: str) -> dict[str, ir.IssueEntry]:
    prefix = f"{kind}_{entry.entry_id}_"
    return {
        issue_id: issue
        for (domain, issue_id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN and issue_id.startswith(prefix)
    }


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_reply_the_library_cannot_read_raises_the_repair_at_setup(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The station's short handshake reply ends setup's connect at once: the repair names
    the reply's length and version, and no key repair is raised."""
    fake_station.conn_init_payload = _SHORT_REPLY
    seed_warm_cache()
    entry = add_entry(hass)
    await setup_entry(hass, entry)

    issues = _issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED)
    assert len(issues) == 1
    (issue,) = issues.values()
    assert issue.is_fixable is False
    assert issue.translation_placeholders is not None
    assert issue.translation_placeholders["length"] == str(len(_SHORT_REPLY))
    assert issue.translation_placeholders["version"] == str(fake_station.conn_init_version)
    assert issue.learn_more_url is not None
    assert issue.learn_more_url.endswith("#repair-connection-unsupported")
    assert _issues(hass, entry, "key_rejected") == {}
    assert _issues(hass, entry, "key_unusable") == {}
    await _unload(hass, entry)


async def test_the_repair_follows_the_connection_events(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """UNSUPPORTED raises it, a reconnect clears it, a rejected key keeps its own issue,
    and an unload deletes it."""
    seed_warm_cache()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    router = entry.runtime_data.router

    router.handle(
        ConnectionChanged(
            station_sn=SYNTHETIC.station_sn,
            connected=False,
            cause=DisconnectCause.UNSUPPORTED,
            error=_unsupported(36, 8),
        )
    )
    issues = _issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED)
    assert len(issues) == 1
    (issue,) = issues.values()
    assert issue.translation_placeholders == {"station": _STATION, "length": "36", "version": "8"}

    router.handle(ConnectionChanged(station_sn=SYNTHETIC.station_sn, connected=True))
    await hass.async_block_till_done()
    assert _issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED) == {}

    router.handle(
        ConnectionChanged(
            station_sn=SYNTHETIC.station_sn,
            connected=False,
            cause=DisconnectCause.KEY_REJECTED,
            error=KeyRejectedError("x"),
        )
    )
    assert _issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED) == {}
    assert len(_issues(hass, entry, "key_rejected")) == 1

    router.handle(
        ConnectionChanged(
            station_sn=SYNTHETIC.station_sn,
            connected=False,
            cause=DisconnectCause.UNSUPPORTED,
            error=_unsupported(),
        )
    )
    assert len(_issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED)) == 1
    await _unload(hass, entry)
    assert _issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED) == {}


def _unsupported_event(station_sn: str) -> ConnectionChanged:
    return ConnectionChanged(
        station_sn=station_sn,
        connected=False,
        cause=DisconnectCause.UNSUPPORTED,
        error=_unsupported(),
    )


async def test_each_station_has_its_own_repair(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Two stations get one repair each, keyed by the entry and the station's device; one
    station connecting clears only its own."""
    seed_warm_cache()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    registry = dr.async_get(hass)
    other = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, _OTHER_STATION_SN)},
        name=_OTHER_STATION,
    )
    own = registry.async_get_device_by_identifier((DOMAIN, SYNTHETIC.station_sn), entry.entry_id)
    assert own is not None
    router = entry.runtime_data.router

    router.handle(_unsupported_event(SYNTHETIC.station_sn))
    router.handle(_unsupported_event(_OTHER_STATION_SN))
    issues = _issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED)
    assert set(issues) == {
        f"{ISSUE_CONNECTION_UNSUPPORTED}_{entry.entry_id}_{own.id}",
        f"{ISSUE_CONNECTION_UNSUPPORTED}_{entry.entry_id}_{other.id}",
    }
    assert {
        issue.translation_placeholders["station"]
        for issue in issues.values()
        if issue.translation_placeholders is not None
    } == {_STATION, _OTHER_STATION}

    router.handle(ConnectionChanged(station_sn=_OTHER_STATION_SN, connected=True))
    await hass.async_block_till_done()
    assert set(_issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED)) == {
        f"{ISSUE_CONNECTION_UNSUPPORTED}_{entry.entry_id}_{own.id}"
    }
    await _unload(hass, entry)


async def test_a_setup_attempt_deletes_a_stale_repair(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A repair left by an attempt that failed (never unloaded) goes with the next setup
    attempt, also one for a station that is no longer listed."""
    seed_warm_cache()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    other = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, _OTHER_STATION_SN)},
        name=_OTHER_STATION,
    )
    await _unload(hass, entry)

    errors.raise_connection_unsupported_issue(hass, entry, _OTHER_STATION_SN, _unsupported())
    assert set(_issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED)) == {
        f"{ISSUE_CONNECTION_UNSUPPORTED}_{entry.entry_id}_{other.id}"
    }
    assert await setup_entry(hass, entry)
    assert _issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED) == {}
    await _unload(hass, entry)


async def test_a_start_error_or_last_error_raises_the_repair(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The setup scan finds it in the start result and in ``Station.last_error``."""
    seed_warm_cache()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    stations = entry.runtime_data.eufy.stations

    errors.raise_key_rejected_issues(
        hass, entry, stations.values(), {SYNTHETIC.station_sn: _unsupported()}
    )
    assert len(_issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED)) == 1
    assert _issues(hass, entry, "key_rejected") == {}
    errors.clear_station_issues(hass, entry, SYNTHETIC.station_sn)
    assert _issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED) == {}

    monkeypatch.setattr(Station, "last_error", property(lambda _self: _unsupported()))
    errors.raise_key_rejected_issues(hass, entry, stations.values(), {})
    assert len(_issues(hass, entry, ISSUE_CONNECTION_UNSUPPORTED)) == 1
    monkeypatch.undo()
    await _unload(hass, entry)


# (platform, setting key, entity key, seeded value, service, library method)
_WRITES: Final = (
    ("switch", "led_on_off", "led_on_off", 0, "turn_on", "async_set_setting"),
    ("switch", "detection_type_set", "detection_type_set_3", 196623, "turn_off", "async_set_flag"),
)


@pytest.mark.parametrize(
    ("platform", "setting", "entity_key", "seeded", "service", "method"),
    _WRITES,
    ids=[row[5] for row in _WRITES],
)
async def test_a_setting_write_says_the_connection_form_is_not_supported(
    hass: HomeAssistant,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    setting: str,
    entity_key: str,
    seeded: int,
    service: str,
    method: str,
) -> None:
    """A write whose connect meets the reply is a translated error naming the station,
    not an unhandled library error."""
    seed_setting(fake_station, setting, seeded)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = entity_id_for(hass, platform, SYNTHETIC.camera_sn, entity_key)

    async def failing(*args: Any, **kwargs: Any) -> Any:
        raise _unsupported()

    monkeypatch.setattr(Station, method, failing)
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            platform, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
        )

    assert raised.value.translation_key == EXC_CONNECTION_UNSUPPORTED
    assert raised.value.translation_placeholders == {"station": _STATION}
    await _unload(hass, entry)


@pytest.mark.parametrize("on_demand", [False, True])
def test_every_write_builder_maps_it_before_its_other_outcomes(on_demand: bool) -> None:
    """Arm, setting write and siren name the station, also for a station reached on demand
    (whose other failures read as a camera that may be asleep)."""
    built = (
        errors.arm_failed(_unsupported(), GuardMode.AWAY, station_name="Base", on_demand=on_demand),
        errors.setting_write_failed(
            _unsupported(), "Status LED", station_name="Base", on_demand=on_demand
        ),
        errors.siren_failed(_unsupported(), "Siren", station_name="Base", on_demand=on_demand),
    )
    for err in built:
        assert err.translation_key == EXC_CONNECTION_UNSUPPORTED
        assert err.translation_placeholders == {"station": "Base"}


# ── pan/tilt, presets, quick responses and the HomeBase card ─────────────────

# An eufyCam S4 (pans, tilts, zooms behind a HomeBase) and a doorbell with a
# quick-response list, both on the conftest HomeBase 3.
_PTZ_MODEL: Final = "T8172"
_DOORBELL_SN: Final = "T8210P0000000001"
_DOORBELL_CHANNEL: Final = 1

type _Call = Callable[[HomeAssistant, WebSocketGenerator], Any]


def _entity(hass: HomeAssistant, platform: str, serial: str, key: str) -> Any:
    """The platform's entity object of ``serial``'s entity ``key``."""
    entity = hass.data[platform].get_entity(entity_id_for(hass, platform, serial, key))
    assert entity is not None
    return entity


def _press(key: str) -> _Call:
    async def call(hass: HomeAssistant, _ws: WebSocketGenerator) -> None:
        await _entity(hass, "button", SYNTHETIC.camera_sn, key).async_press()

    return call


def _pick(key: str, option: str, serial: str = SYNTHETIC.camera_sn) -> _Call:
    async def call(hass: HomeAssistant, _ws: WebSocketGenerator) -> None:
        await _entity(hass, "select", serial, key).async_select_option(option)

    return call


def _set_zoom(hass: HomeAssistant, _ws: WebSocketGenerator) -> Any:
    return _entity(hass, "number", SYNTHETIC.camera_sn, LIVE_ZOOM_KEY).async_set_native_value(2.0)


def _camera_action(service: str, data: dict[str, Any]) -> _Call:
    async def call(hass: HomeAssistant, _ws: WebSocketGenerator) -> None:
        entity_id = entity_id_for(hass, "camera", SYNTHETIC.camera_sn, CAMERA_KEY)
        await hass.services.async_call(
            DOMAIN, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
        )

    return call


def _device_id(hass: HomeAssistant, serial: str) -> str:
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
    assert device is not None
    return device.id


async def _play(hass: HomeAssistant, _ws: WebSocketGenerator) -> None:
    await hass.services.async_call(
        DOMAIN,
        SERVICE_PLAY_QUICK_RESPONSE,
        {ATTR_DEVICE_ID: _device_id(hass, _DOORBELL_SN), ATTR_VOICE_ID: 1},
        blocking=True,
    )


async def _card_restart(hass: HomeAssistant, hass_ws_client: WebSocketGenerator) -> None:
    """The HomeBase card's restart; its websocket error raised as Home Assistant's."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": homebase.WS_RESTART, ATTR_DEVICE_ID: _device_id(hass, SYNTHETIC.station_sn)}
    )
    reply = await client.receive_json()
    assert not reply["success"]
    error = reply["error"]
    assert error["code"] == "home_assistant_error"
    assert error["message"].startswith(f"{_STATION} answers"), error
    raise HomeAssistantError(
        translation_domain=error.get("translation_domain"),
        translation_key=error.get("translation_key"),
        translation_placeholders=error.get("translation_placeholders"),
    )


# (the library call that meets the reply, the call through Home Assistant)
_PATHS: Final[dict[str, tuple[tuple[type, str], _Call]]] = {
    "pan_tilt_button": ((Station, "async_pan_tilt"), _press(PAN_LEFT_KEY)),
    "save_view_button": ((Station, "async_save_preset"), _press(SAVE_VIEW_KEY)),
    "default_preset_select": (
        (Station, "async_set_default_preset"),
        _pick(DEFAULT_PRESET_KEY, "1"),
    ),
    "live_preset_select": ((StreamManager, "async_turn_live_view"), _pick(LIVE_PRESET_KEY, "1")),
    "live_zoom_number": ((StreamManager, "async_set_live_zoom"), _set_zoom),
    "goto_preset_action": (
        (StreamManager, "async_goto_preset"),
        _camera_action(SERVICE_GOTO_PRESET, {ATTR_PRESET: 1}),
    ),
    "zoom_action": (
        (StreamManager, "async_set_live_zoom"),
        _camera_action(SERVICE_ZOOM, {ATTR_DIRECTION: "in"}),
    ),
    "save_preset_action": (
        (Station, "async_save_preset"),
        _camera_action(SERVICE_SAVE_PRESET, {ATTR_PRESET: 1}),
    ),
    "delete_preset_action": (
        (Station, "async_delete_preset"),
        _camera_action(SERVICE_DELETE_PRESET, {ATTR_PRESET: 1}),
    ),
    "quick_response_select": (
        (Station, "async_play_quick_response"),
        _pick(QUICK_RESPONSE_KEY, "Hello", _DOORBELL_SN),
    ),
    "quick_response_action": ((Station, "async_play_quick_response"), _play),
    "homebase_card_restart": ((Station, "async_restart"), _card_restart),
}


@pytest.mark.parametrize("path", list(_PATHS))
async def test_a_camera_doorbell_or_card_command_names_the_station(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    """Pan/tilt, preset, zoom, quick-response and HomeBase card commands whose connect
    meets the reply say so, naming the station: never a slot, model or device refusal,
    which the same error class (an ``UnsupportedError``) would otherwise read as."""
    for device in fake_cloud.devices:
        if device.get("device_sn") == SYNTHETIC.camera_sn:
            device["device_new_pn"] = _PTZ_MODEL
    fake_cloud.devices.append(
        camera_device(
            _DOORBELL_SN, station_sn=fake_station.serial, channel=_DOORBELL_CHANNEL, name="Door"
        )
    )
    doorbell = FakeQuickResponses(
        channel=_DOORBELL_CHANNEL, voice_list=[{"voice_id": 1, "voice_name": "Hello"}]
    )
    fake_station.quick_responses[_DOORBELL_CHANNEL] = doorbell
    (owner, method), call = _PATHS[path]

    async def failing(*args: Any, **kwargs: Any) -> Any:
        raise _unsupported()

    entry = await set_up_warm(hass, seed_warm_cache)
    await wait_until(lambda: doorbell.queries == 1)
    await hass.async_block_till_done()
    monkeypatch.setattr(owner, method, failing)
    with pytest.raises(HomeAssistantError) as raised:
        await call(hass, hass_ws_client)

    assert raised.value.translation_key == EXC_CONNECTION_UNSUPPORTED
    assert raised.value.translation_placeholders == {"station": _STATION}
    await _unload(hass, entry)


async def test_an_arming_group_member_says_the_connection_form_is_not_supported(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A group activation whose members meet the reply: each member's error is the
    translated message naming that member by its HA name (``a device`` for one HA does not
    know), not the library's text."""
    unknown_sn = "T8030P2000099999"
    fake_cloud.houses = [{"house_id": "house-1", "house_name": "Home"}]
    fake_cloud.house_devices = {"house-1": fake_cloud.devices}
    member = {"device_sn": SYNTHETIC.station_sn, "mode": "Home", "mode_id": 1}
    group = {"group_id": "group-1", "group_name": "Night", "status": "0", "default": 1}
    fake_cloud.arming_groups = {"house-1": [{**group, "devices": [member]}]}
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, _OTHER_STATION_SN)}, name="Cabin"
    )

    async def failing(mode: GuardMode) -> GuardMode:
        raise _unsupported()

    monkeypatch.setattr(station, "async_set_guard_mode", failing)
    eufy = entry.runtime_data.eufy
    real = eufy.async_activate_arming_group

    async def with_members(group_id: str) -> ArmingActivation:
        activation = await real(group_id)
        others = tuple(
            ArmingMemberResult(
                device_sn=serial,
                mode=GuardMode.AWAY,
                outcome=ArmingOutcome.FAILED,
                error=_unsupported(),
            )
            for serial in (_OTHER_STATION_SN, unknown_sn)
        )
        return dataclasses.replace(activation, results=(*activation.results, *others))

    monkeypatch.setattr(eufy, "async_activate_arming_group", with_members)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": homebase.WS_GROUPS_ACTIVATE,
            ATTR_DEVICE_ID: _device_id(hass, SYNTHETIC.station_sn),
            homebase.ATTR_GROUP_ID: "group-1",
        }
    )
    reply = await client.receive_json()

    assert reply["success"], reply
    own, cabin, unknown = reply["result"]["results"]
    answers = "answers Home Assistant's connection request in a form"
    for result, name in ((own, _STATION), (cabin, "Cabin"), (unknown, "a device")):
        assert result["outcome"] == "failed"
        assert result["error"].startswith(f"{name} {answers}"), result
    text = json.dumps(reply)
    assert "bytes" not in text
    for serial in (SYNTHETIC.station_sn, _OTHER_STATION_SN, unknown_sn):
        assert serial not in text
        assert redact_serial(serial) not in text
    await _unload(hass, entry)


# Functions whose ``UnsupportedError`` handling may stand alone, with how many such
# sites each has: (module, function) -> count.
_NO_HANDSHAKE_PATHS: Final = Counter(
    {
        # An invitation accepted over eufy's cloud: no station handshake.
        ("repairs.py", "async_step_accept"): 1,
        # Its one caller, _answer, maps UnsupportedConnInitError before it.
        ("homebase.py", "_error"): 1,
    }
)


def _names(node: ast.expr | None) -> set[str]:
    nodes = node.elts if isinstance(node, ast.Tuple) else [node]
    return {
        n.id if isinstance(n, ast.Name) else n.attr
        for n in nodes
        if isinstance(n, ast.Name | ast.Attribute)
    }


def _scopes(tree: ast.AST, name: str = "") -> Iterator[tuple[str, list[ast.AST]]]:
    """Each function (the module as ``""``) with the nodes it owns, nested functions apart."""
    own: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(tree))
    while stack:
        node = stack.pop()
        if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
            yield from _scopes(node, node.name)
            continue
        own.append(node)
        stack.extend(ast.iter_child_nodes(node))
    yield name, own


def _isinstance_names(node: ast.AST) -> set[str]:
    """The class names an ``isinstance(x, ...)`` call tests; empty for any other node."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "isinstance"
        and len(node.args) == 2
    ):
        return _names(node.args[1])
    return set()


def _unmapped(tree: ast.AST) -> Counter[str]:
    """Per function, the sites that treat ``UnsupportedError`` with no
    ``UnsupportedConnInitError`` test before them: a ``try`` that awaits and catches it
    with no earlier handler of the handshake reply, and an ``isinstance(..., UnsupportedError)``
    with no ``isinstance(..., UnsupportedConnInitError)`` earlier in the function or in the
    same boolean expression."""
    found: Counter[str] = Counter()
    for func, nodes in _scopes(tree):
        for node in nodes:
            if isinstance(node, ast.Try) and any(
                isinstance(n, ast.Await) for part in node.body for n in ast.walk(part)
            ):
                caught = [_names(handler.type) for handler in node.handlers]
                first = next((i for i, n in enumerate(caught) if "UnsupportedError" in n), None)
                if first is not None and not any(
                    "UnsupportedConnInitError" in n for n in caught[:first]
                ):
                    found[func] += 1
        guarded: set[int] = set()
        for node in nodes:
            if isinstance(node, ast.BoolOp):
                calls = [n for n in ast.walk(node) if _isinstance_names(n)]
                if any("UnsupportedConnInitError" in _isinstance_names(c) for c in calls):
                    guarded.update(id(c) for c in calls)
        calls = sorted(
            (n for n in nodes if _isinstance_names(n)),
            key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0)),
        )
        mapped = False
        for call in calls:
            names = _isinstance_names(call)
            mapped = mapped or "UnsupportedConnInitError" in names
            if "UnsupportedError" in names and not mapped and id(call) not in guarded:
                found[func] += 1
    return found


def test_every_unsupported_refusal_maps_the_handshake_reply_first() -> None:
    """Code that treats ``UnsupportedError`` as a refusal of the command tests
    ``UnsupportedConnInitError`` (also an ``UnsupportedError``) first, so a station's
    handshake reply never reads as one: an awaiting ``try`` handles it in an earlier
    ``except``, an ``isinstance`` mapper tests it earlier in the function or in the same
    condition. A name is read bare or as an attribute (``eufy_home_security.X``); an
    ``import ... as`` alias, a ``match`` on the class and a test in a helper the function
    calls are not seen."""
    package = Path(__file__).parents[1] / "custom_components" / DOMAIN
    found: Counter[tuple[str, str]] = Counter()
    for module in sorted(package.glob("*.py")):
        tree = ast.parse(module.read_text(encoding="utf-8"))
        for func, count in _unmapped(tree).items():
            found[module.name, func] += count
    assert found == _NO_HANDSHAKE_PATHS
