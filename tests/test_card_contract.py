"""The bundled card's contract with the integration and the library.

The card finds entities by translation key or library setting key, calls this
integration's actions and websocket commands, reads its state attributes and
recognises one of its error keys. Each name it uses must still exist here, so a change
on either side that would leave a card row or button silently empty fails this module.
Settings tabs come from the ``settings_layout`` command only: the card keeps no
section table and never reads the ``section`` attribute.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Final

import pytest
import yaml
from eufy_home_security import MAX_PRESET_SLOTS, TalkbackBlocker
from eufy_home_security.devices import (
    MODES_SECTION,
    SETTING_SECTIONS,
    Scope,
    SettingControl,
)
from eufy_home_security.devices.model_settings import (
    bundled_codes,
    mode_table_settings,
    settings_of,
)
from homeassistant.components.websocket_api.const import DOMAIN as WEBSOCKET_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.eufy_home_security import (
    card,
    const,
    history,
    preset_upload,
    station_recordings,
    talkback,
)

_ROOT: Final = Path(__file__).resolve().parent.parent / "custom_components" / "eufy_home_security"
_SOURCE: Final = card.CARD_FILE.read_text(encoding="utf-8")
_TALKBACK_SOURCE: Final = card.CARD_FILE.with_name("eufy-talkback.js").read_text(encoding="utf-8")
_STRINGS: Final = json.loads((_ROOT / "strings.json").read_text(encoding="utf-8"))

# Attributes Home Assistant itself sets on states.
_HA_ATTRIBUTES: Final = frozenset(
    {
        "access_token",
        "assumed_state",
        "brightness",
        "device_class",
        "entity_picture",
        "event_type",
        "friendly_name",
        "icon",
        "max",
        "min",
        "options",
        "restored",
        "supported_color_modes",
        "supported_features",
        "unit_of_measurement",
    }
)
# The card's tables that name setting keys.
_KEY_TABLES: Final = (
    "ROW_ICONS",
    "ROW_LABELS",
    "DEP_ORDER",
    "PRESET_KEYS",
)


def _block(name: str) -> str:
    """The source of ``const <name> = …;`` in the card."""
    start = _SOURCE.index(f"const {name} = ")
    return _SOURCE[start : _SOURCE.index(";\n", start)]


def _names(block: str) -> set[str]:
    """Quoted identifiers and object keys in a block of the card's source."""
    quoted = set(re.findall(r"'([a-z][a-z0-9_]+)'", block))
    keys = set(re.findall(r"(?:^|[{,]\s*)([a-z][a-z0-9_]+):", block, re.MULTILINE))
    return {n for n in quoted | keys if not n.startswith("mdi")}


def _translation_keys() -> set[str]:
    return {key for platform in _STRINGS["entity"].values() for key in platform}


def _built_setting_keys() -> set[str]:
    """Every setting entity key (unique id after ``<serial>_``) the integration builds."""
    keys: set[str] = set()
    for code in bundled_codes():
        for setting in settings_of(code).values():
            keys.add(setting.key)
            if setting.control is SettingControl.TOGGLES:
                keys.update(f"{setting.key}_{member}" for member in setting.flags)
    for scope in Scope:
        keys.update(s.key for s in mode_table_settings(scope))
    return keys


def _built_option_labels() -> set[str]:
    """Every option text a built setting's select can offer (the library's label, else the value)."""
    settings = [s for code in bundled_codes() for s in settings_of(code).values()]
    settings += [s for scope in Scope for s in mode_table_settings(scope)]
    return {s.label(v) or str(v) for s in settings for v in s.values or ()}


def _description_keys() -> set[str]:
    """Entity keys named by constants (``*_KEY``) and descriptions (``key=``)."""
    keys = {v for k, v in vars(const).items() if k.endswith("_KEY") and isinstance(v, str)}
    for path in _ROOT.glob("*.py"):
        keys.update(re.findall(r'key="(\w+)"', path.read_text(encoding="utf-8")))
    return keys


@pytest.mark.timeout(60)
def test_the_card_is_valid_javascript() -> None:
    """``node --check`` accepts the shipped file."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    try:
        result = subprocess.run(
            [node, "--check", str(card.CARD_FILE)],
            capture_output=True,
            text=True,
            check=False,
            timeout=50,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("node --check gave no result within 50 s")
    assert result.returncode == 0, result.stderr


def test_every_translation_key_the_card_looks_for_exists() -> None:
    """Roles and entity kinds the card finds by translation key are still translated here."""
    wanted = set(re.findall(r"(?:^|[{,]\s*)([a-z_]+): '", _block("ROLES"), re.MULTILINE))
    wanted |= set(re.findall(r"tk === '([a-z_]+)'", _SOURCE))
    assert wanted
    missing = sorted(wanted - _translation_keys())
    assert not missing, (
        f"the card looks for translation keys the integration does not have: {missing}"
    )


def test_every_power_reading_key_the_card_looks_for_is_built() -> None:
    """Power readings are found by translation key or entity key."""
    wanted = set(re.findall(r"([a-z_]+): '[a-zA-Z]+'", _block("STAT_KEYS")))
    assert wanted
    missing = sorted(wanted - _translation_keys() - _description_keys() - _built_setting_keys())
    assert not missing, missing


def test_every_action_the_card_calls_is_registered() -> None:
    """``eufy_home_security.<action>`` calls name actions in services.yaml."""
    called = set(re.findall(r"_(?:move|ptz)\([^,]+, '([a-z_]+)'", _SOURCE))
    assert called
    services = yaml.safe_load((_ROOT / "services.yaml").read_text(encoding="utf-8"))
    missing = sorted(called - set(services))
    assert not missing, missing


def test_the_record_action_the_card_calls_is_registered() -> None:
    """The card's record button calls ``eufy_home_security.record`` with a response."""
    called = set(re.findall(r"callService\(DOMAIN, '([a-z_]+)'", _SOURCE))
    assert "record" in called
    services = yaml.safe_load((_ROOT / "services.yaml").read_text(encoding="utf-8"))
    missing = sorted(called - set(services))
    assert not missing, missing


def _registered_ws_types() -> set[str]:
    """Websocket command types this integration registers (literal or ``f"{DOMAIN}/…"``)."""
    integration = "\n".join(p.read_text(encoding="utf-8") for p in _ROOT.glob("*.py"))
    registered = set(re.findall(r"[\"'](eufy_home_security/[a-z_/]+)[\"']", integration))
    registered |= {
        f"{const.DOMAIN}/{suffix}"
        for suffix in re.findall(r"f[\"']\{DOMAIN\}/([a-z_/]+)[\"']", integration)
    }
    return registered


def test_the_settings_layout_command_the_card_sends_is_registered() -> None:
    """Settings tabs come from ``LAYOUT_WS``, sent as ``{ type: LAYOUT_WS, device_id }``."""
    assert _names_ws("LAYOUT_WS") == "eufy_home_security/settings_layout"
    assert _names_ws("LAYOUT_WS") in _registered_ws_types()
    sent = re.findall(r"\{ type: LAYOUT_WS, ([^}]*) \}", _SOURCE)
    assert sent, "the card's layout request"
    assert all(set(re.findall(r"(\w+):", fields)) == {"device_id"} for fields in sent), sent


def test_the_card_keeps_no_section_table() -> None:
    """Tabs, headings and order come from the layout: no key lists by section, no ``section``
    attribute read; the ids the card names (icons, Modes, Power readings) are library sections."""
    assert not re.search(r"\bconst (GROUPS|ROW_SKIP|ROW_UNCATEGORISED)\b", _SOURCE)
    assert not re.search(r"attributes\s*(?:\.\s*section\b|\[\s*['\"]section)", _SOURCE)
    ids = {s.id for s in SETTING_SECTIONS}
    icons = set(re.findall(r"(?:^|[{,]\s*)([a-z]+):", _block("SECTION_ICONS"), re.MULTILINE))
    assert icons, "SECTION_ICONS"
    assert not icons - ids, f"icons for sections the library does not have: {sorted(icons - ids)}"
    assert _names_ws("MODES_SECTION") == MODES_SECTION
    assert _names_ws("POWER_SECTION") in ids


def test_the_station_recording_commands_the_card_sends_are_registered() -> None:
    """The Station sub-tab's websocket commands are registered by the integration.

    The card names each command type once as a constant (``STATION_WS``,
    ``STATION_FETCH_WS``); the integration must register that same type string.
    """
    sent = {_names_ws(name) for name in ("STATION_WS", "STATION_FETCH_WS")}
    assert sent == {"eufy_home_security/recordings", "eufy_home_security/recordings/fetch"}
    missing = sorted(sent - _registered_ws_types())
    assert not missing, f"the card sends websocket commands nothing registers: {missing}"


def test_the_station_list_fields_the_card_sends_are_accepted() -> None:
    """Every field of the card's station list request is a key of the command's schema.

    The card builds the request as ``{ type: STATION_WS, <field>: …, … }`` and adds
    fields as ``req.<field> = …``.
    """
    literal = re.search(r"\{ type: STATION_WS, ([^}]*) \}", _SOURCE)
    assert literal, "the card's station list request"
    sent = set(re.findall(r"(\w+):", literal.group(1)))
    sent |= set(re.findall(r"\breq\.(\w+) =", _SOURCE))
    assert {"entity_id", "limit", "before"} <= sent
    source = (_ROOT / "station_recordings.py").read_text(encoding="utf-8")
    schema = re.search(r"vol\.Required\(\"type\"\): WS_LIST,(.*?)\n    \}\n\)", source, re.DOTALL)
    assert schema, "the list command's schema"
    accepted = set(
        re.findall(r"vol\.(?:Required|Optional)\((?:ATTR_ENTITY_ID|\"(\w+)\")", schema.group(1))
    )
    accepted = {name or "entity_id" for name in accepted}
    missing = sorted(sent - accepted)
    assert not missing, f"the card sends fields the list command refuses: {missing}"


def test_the_station_fetch_fields_the_card_sends_are_the_commands_schema() -> None:
    """Save sends ``STATION_FETCH_WS`` with exactly the fields its schema takes: the camera
    and the library's ``ref`` of the row."""
    literal = re.search(r"\{ type: STATION_FETCH_WS, ([^}]*) \}", _SOURCE)
    assert literal, "the card's station fetch request"
    sent = set(re.findall(r"(\w+):", literal.group(1)))
    schema = getattr(station_recordings._ws_fetch, "_ws_schema")  # noqa: B009
    accepted = {str(key) for key in schema.schema} - {"type", "id"}
    assert sent == accepted == {"entity_id", "ref"}


def test_the_station_days_command_the_card_sends_is_registered_with_its_schema() -> None:
    """The Station calendar asks ``STATION_DAYS_WS`` with exactly the fields its schema
    takes: the camera and the month shown."""
    assert _names_ws("STATION_DAYS_WS") == station_recordings.WS_DAYS
    assert _names_ws("STATION_DAYS_WS") in _registered_ws_types()
    literal = re.search(r"\{ type: STATION_DAYS_WS, ([^}]*) \}", _SOURCE)
    assert literal, "the card's station days request"
    sent = set(re.findall(r"(\w+):", literal.group(1)))
    schema = getattr(station_recordings._ws_days, "_ws_schema")  # noqa: B009
    accepted = {str(key) for key in schema.schema} - {"type", "id"}
    assert sent == accepted == {"entity_id", "month"}


def test_the_history_folder_command_the_card_sends_is_registered_with_its_schema() -> None:
    """History asks ``HISTORY_FOLDER_WS`` with exactly the fields its schema takes: the
    camera."""
    assert _names_ws("HISTORY_FOLDER_WS") == history.WS_HISTORY_FOLDER
    assert _names_ws("HISTORY_FOLDER_WS") in _registered_ws_types()
    literal = re.search(r"\{ type: HISTORY_FOLDER_WS, ([^}]*) \}", _SOURCE)
    assert literal, "the card's history folder request"
    sent = set(re.findall(r"(\w+):", literal.group(1)))
    schema = getattr(history._ws_history_folder, "_ws_schema")  # noqa: B009
    accepted = {str(key) for key in schema.schema} - {"type", "id"}
    assert sent == accepted == {"entity_id"}


def test_the_station_play_command_the_card_subscribes_to_is_registered() -> None:
    """Play subscribes to ``STATION_PLAY_WS``; the integration must register that type.

    Fails until the integration's play command is merged with the card.
    """
    assert _names_ws("STATION_PLAY_WS") == "eufy_home_security/recordings/play"
    assert _names_ws("STATION_PLAY_WS") in _registered_ws_types()


def test_the_station_play_is_a_subscription_with_the_fetch_fields() -> None:
    """Play sends the fields fetch takes (camera and ``ref``) as a subscription that a
    websocket reconnect does not start again."""
    literal = re.search(r"\{ type: STATION_PLAY_WS, ([^}]*) \}", _SOURCE)
    assert literal, "the card's station play request"
    sent = set(re.findall(r"(\w+):", literal.group(1)))
    schema = getattr(station_recordings._ws_fetch, "_ws_schema")  # noqa: B009
    assert sent == {str(key) for key in schema.schema} - {"type", "id"} == {"entity_id", "ref"}
    call = re.search(
        r"subscribeMessage\([^;]*\{ type: STATION_PLAY_WS, [^}]*\}, \{ ([^}]*) \}\)", _SOURCE
    )
    assert call, "Play goes through hass.connection.subscribeMessage"
    assert call.group(1) == "resubscribe: false"
    assert not re.search(r"callWS\(\{ type: STATION_PLAY_WS", _SOURCE)


def test_the_play_error_codes_the_card_words_are_the_integrations() -> None:
    """``PLAY_ERRORS`` keys are error codes the station recording commands send."""
    named = set(re.findall(r"(?:^|[{,]\s*)([a-z_]+):", _block("PLAY_ERRORS"), re.MULTILINE))
    assert named
    codes = {v for k, v in vars(station_recordings).items() if k.startswith("ERR_")}
    unknown = sorted(named - codes)
    assert not unknown, f"the card words error codes the integration does not send: {unknown}"


def test_the_card_words_a_pin_protected_play_with_the_remedy() -> None:
    """A play refused for the eufy app's Local Advanced Encryption shows the card's own
    remedy text, not the integration's fetch message or a generic one."""
    text = re.search(
        rf"{station_recordings.ERR_PIN_PROTECTED}: '((?:[^'\\]|\\.)*)'", _block("PLAY_ERRORS")
    )
    assert text, "PLAY_ERRORS words pin_protected"
    assert "Local Advanced Encryption" in text.group(1)
    assert "Media Content Encryption" in text.group(1)


def test_the_card_words_a_codec_change_play_with_the_eufy_app_as_the_remedy() -> None:
    """A play cut at a video-codec change points at the eufy app: Save stops at the same
    point (the fetch answers ``codec_change`` too)."""
    text = re.search(
        rf"{station_recordings.ERR_CODEC_CHANGE}: '((?:[^'\\]|\\.)*)'", _block("PLAY_ERRORS")
    )
    assert text, "PLAY_ERRORS words codec_change"
    assert "eufy app" in text.group(1)
    assert "save" not in text.group(1).lower()


def test_the_card_words_a_pin_protected_save_in_a_one_line_toast() -> None:
    """Save's toast is one line: a short text for ``pin_protected``, the remedy goes under
    the row."""
    short = re.fullmatch(r"const SAVE_PIN = '([^']*)'", _block("SAVE_PIN"))
    assert short, "SAVE_PIN is one plain string"
    assert len(short.group(1)) <= 40
    assert f"er.code === '{station_recordings.ERR_PIN_PROTECTED}'" in _SOURCE


def test_every_show_option_of_the_editor_is_labelled_on_by_default_and_documented() -> None:
    """A ``show_*`` option in the editor has a label, shows on when unset (the card
    treats only ``false`` as off) and is in the options block of docs/card.md."""
    shown = set(re.findall(r"name: 'show_(\w+)'", _block("EDITOR_SCHEMA")))
    assert {"header", "controls", "event"} <= shown
    labels = set(re.findall(r"\b(show_\w+):", _block("EDITOR_LABELS")))
    default_on = re.search(r"\[([^\]]*)\]\.forEach\(\(k\) => \{ if \(d\[`show_\$\{k\}`\]", _SOURCE)
    assert default_on, "the editor's default-on show_* list"
    docs = (_ROOT.parent.parent / "docs" / "card.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"^show_(\w+): ", docs, re.MULTILINE))
    assert {f"show_{k}" for k in shown} <= labels
    assert shown == set(re.findall(r"'(\w+)'", default_on.group(1)))
    assert shown <= documented


def test_the_preset_picture_the_card_sends_fits_the_command() -> None:
    """Save view sends ``PRESET_IMAGE_WS`` with fields its schema takes, at most the size
    it keeps, and counts the library's preset slots."""
    assert _names_ws("PRESET_IMAGE_WS") == preset_upload.WS_PRESET_IMAGE
    literal = re.search(r"\{ type: PRESET_IMAGE_WS, ([^}]*) \}", _SOURCE)
    assert literal, "the card's preset picture request"
    sent = set(re.findall(r"(\w+):", literal.group(1)))
    schema = getattr(preset_upload._ws_preset_image, "_ws_schema")  # noqa: B009
    accepted = {str(key) for key in schema.schema} - {"type", "id"}
    assert sent == accepted
    size = re.search(r"const PRESET_PIC_MAX = ([\d *]+);", _SOURCE)
    assert size, "PRESET_PIC_MAX"
    assert (
        math.prod(int(f) for f in size.group(1).split("*")) == preset_upload.PRESET_IMAGE_MAX_BYTES
    )
    slots = re.search(r"const PRESET_SLOTS = (\d+);", _SOURCE)
    assert slots, "PRESET_SLOTS"
    assert int(slots.group(1)) == MAX_PRESET_SLOTS


@pytest.mark.parametrize(
    ("source", "prefix", "suffix", "command", "fields"),
    [
        (_SOURCE, "DOMAIN", "talkback/status", "status", {"entity_id"}),
        (_TALKBACK_SOURCE, "API", "start", "start", {"entity_id", "sample_rate"}),
        (_TALKBACK_SOURCE, "API", "audio", "audio", {"entity_id", "token", "pcm"}),
    ],
    ids=["status", "start", "audio"],
)
async def test_the_card_sends_registered_talkback_commands_with_their_schema_fields(
    hass: HomeAssistant, source: str, prefix: str, suffix: str, command: str, fields: set[str]
) -> None:
    """Status, start and audio each send the fields their registered handler takes."""
    talkback.async_setup(hass)
    request = re.search(rf"\{{\s*type:\s*`\$\{{{prefix}\}}/{suffix}`,([^}}]+)\}}", source)
    assert request, f"the card's talkback {command} request"
    sent = {part.partition(":")[0].strip() for part in request[1].split(",") if part.strip()}
    command_type = f"{_names_ws(prefix, source)}/{suffix}"
    assert command_type == f"eufy_home_security/talkback/{command}"
    assert command_type in hass.data[WEBSOCKET_DOMAIN]
    _, schema = hass.data[WEBSOCKET_DOMAIN][command_type]
    accepted = {str(key) for key in schema.schema} - {"type", "id"}
    assert sent == accepted == fields


async def test_the_talkback_status_fields_the_card_reads_are_sent(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The card reads only fields the status reply carries, and words every blocker it sends."""
    read = set(re.findall(r"\bsupport\.(\w+)", _SOURCE))
    assert {"available", "mode", "blocked"} <= read
    assert await async_setup_component(hass, "websocket_api", {})
    talkback.async_setup(hass)
    descriptor = SimpleNamespace(push_to_talk=True, talk_limit=60.0)
    monkeypatch.setattr(
        talkback,
        "_target",
        lambda _hass, _entity: SimpleNamespace(descriptor=descriptor, blockers=()),
    )
    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": "eufy_home_security/talkback/status", "entity_id": "camera.front"}
    )
    assert read <= set((await client.receive_json())["result"])
    worded = re.search(r"const TALK_BLOCKED = \{([^}]*)\}", _SOURCE)
    assert worded
    assert set(re.findall(r"(\w+):", worded[1])) == {str(b) for b in TalkbackBlocker}


def _names_ws(name: str, source: str = _SOURCE) -> str:
    """The string a ``const <name> = '<value>'`` line of the card holds."""
    match = re.search(rf"const {name} = '([^']+)';", source)
    assert match, name
    return match.group(1)


def test_every_attribute_the_card_reads_is_published() -> None:
    """Attributes beyond Home Assistant's own are this integration's ``ATTR_*`` values."""
    read = set(re.findall(r"attributes\.([a-z_]+)", _SOURCE))
    ours = {v for k, v in vars(const).items() if k.startswith("ATTR_") and isinstance(v, str)}
    missing = sorted(read - _HA_ATTRIBUTES - ours)
    assert not missing, missing


def test_every_error_key_the_card_recognises_exists() -> None:
    """The card treats ``setting_unconfirmed`` apart from other failed writes."""
    for key in re.findall(r"translation_key === '([a-z_]+)'", _SOURCE):
        assert key in _STRINGS["exceptions"], key


def test_the_documented_settings_groups_are_the_library_sections() -> None:
    """``settings_groups`` ids in the user doc are the library's sections in order, then More."""
    more = re.findall(r"'([a-z]+)'", _block("MORE_TAB"))[0]
    doc = (_ROOT.parent.parent / "docs" / "card.md").read_text(encoding="utf-8")
    listed = doc[doc.index("`settings_groups` lists the tab ids") :]
    listed = listed[: listed.index("Without the key")]
    assert re.findall(r"`([a-z]+)`", listed) == [*(s.id for s in SETTING_SECTIONS), more]


def test_every_setting_key_the_card_names_is_built() -> None:
    """Icon, label, dependent-order and live-restart tables name keys the integration builds."""
    named: set[str] = set()
    for table in _KEY_TABLES:
        named |= _names(_block(table))
    named |= set(re.findall(r"[a-z][a-z0-9_]+", _block("RESTARTS_LIVE").split("=", 1)[1]))
    known = _built_setting_keys() | _translation_keys()
    unknown = sorted(named - known)
    assert not unknown, f"the card names keys nothing builds: {unknown}"


def test_every_option_the_card_shortens_or_draws_is_offered() -> None:
    """``OPT_SHORT`` and ``OPT_ICONS`` keys are option texts of settings the integration builds."""
    named: set[str] = set()
    for table in ("OPT_SHORT", "OPT_ICONS"):
        named |= set(re.findall(r"(?:^|[{,]\s*)'([^']+)':", _block(table), re.MULTILINE))
        named |= set(re.findall(r"(?:^|[{,]\s*)([A-Za-z_]\w*):", _block(table), re.MULTILINE))
    assert named
    unknown = sorted(named - _built_option_labels())
    assert not unknown, f"the card names options no setting offers: {unknown}"
