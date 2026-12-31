"""A doorbell's MiniBase Chimes: a ringtone select, a volume number and a switch per chime.

A T8214 doorbell paired to the fake HomeBase on channel 1 reports its chime list (6239,
base64 of ``{"chimes": [...], "encrypt_key": <owner>}``); the account's device list holds
a MiniBase Chime (T8023, written by the library) and a Wi-Fi Doorbell Chime 2 (T8026,
written through its repeater, which the library does not send: read-only here).
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

import pytest
from conftest import (
    add_entry,
    entity_id_for,
    record_states,
    set_up_warm,
    setting_param,
    setup_entry,
    state_of,
    wait_until,
)
from eufy_home_security import (
    CommandNotAppliedError,
    CommandUnsupportedError,
    CurrentValueUnknownError,
    DeviceTimeoutError,
    EufySecurity,
    MiniBaseChime,
    Station,
    UnsupportedConnInitError,
    UnsupportedError,
)
from eufy_home_security.devices import CHIME_TONES, model_for_serial
from eufy_home_security.devices.model_settings import CHIME_SETTING
from eufy_home_security.testing import (
    SYNTHETIC,
    FakeCloud,
    FakeQuickResponses,
    FakeStation,
    camera_device,
)
from eufy_home_security.testing.station import request_params
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.number import ATTR_VALUE, SERVICE_SET_VALUE
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.select import ATTR_OPTION, ATTR_OPTIONS, SERVICE_SELECT_OPTION
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from custom_components.eufy_home_security import chimes, settings_layout
from custom_components.eufy_home_security.const import (
    CHIME_ENABLED_KEY,
    CHIME_TONE_KEY,
    CHIME_VOLUME_KEY,
    DOMAIN,
    REFRESH_DEVICE_LIST_KEY,
)
from custom_components.eufy_home_security.settings import setting_platform

DOORBELL: Final = "T8214P0000000001"
LIMITED: Final = "T8217P0000000001"  # takes at most 7 chimes switched on
MINI: Final = "T8023P0000000011"
WIFI: Final = "T8026P0000000013"
CHANNEL: Final = 1
PARAM: Final = setting_param(CHIME_SETTING, model="T8214")
_MAC: Final = "02000000a001"  # a locally administered, made-up MAC

_STRINGS: Final = json.loads(
    (Path(chimes.__file__).parent / "strings.json").read_text(encoding="utf-8")
)


def _chime_device(serial: str, name: str) -> dict[str, Any]:
    """A chime's entry in the account's device list."""
    model = model_for_serial(serial)
    return {
        "device_sn": serial,
        "device_type": model.cloud_device_type if model else None,
        "device_name": name,
        "wifi_mac": _MAC,
    }


def _entry(serial: str, **members: Any) -> dict[str, Any]:
    """One chime entry as the doorbell stores it: on, volume 13, tone 3 (Chord)."""
    entry = {
        "chime_mac": _MAC,
        "chime_sn": serial,
        "enable": 1,
        "volume": 13,
        "voice_type": 3,
        "is_play": 0,
        "trigger_type": 1,
    }
    return {**entry, **members}


def _stored(*entries: dict[str, Any]) -> str:
    """The chime list as the doorbell reports it: base64 JSON with the owner's id."""
    text = json.dumps(
        {"chimes": list(entries), "encrypt_key": SYNTHETIC.account_id}, separators=(",", ":")
    )
    return base64.b64encode(text.encode()).decode()


def _pair(
    station: FakeStation,
    cloud: FakeCloud,
    *,
    doorbell: str = DOORBELL,
    chime_devices: tuple[tuple[str, str], ...] = ((MINI, "Hall"), (WIFI, "Kitchen")),
    stored: str | None = None,
) -> None:
    """Pair ``doorbell`` on channel 1 and list the chimes, before setup; ``stored`` is its
    reported chime list (None: not reported)."""
    cloud.devices.append(
        camera_device(doorbell, station_sn=station.serial, channel=CHANNEL, name="Door")
    )
    cloud.devices.extend(_chime_device(serial, name) for serial, name in chime_devices)
    # The doorbell's block, with its battery level: a block reports the device present.
    station.params[CHANNEL] = {1101: "90"}
    if stored is not None:
        station.params[CHANNEL][PARAM] = stored
    station.object_params = {PARAM}
    station.reply_to_settings = True
    # Answers the quick-response list read the doorbell's select makes at setup.
    station.quick_responses[CHANNEL] = FakeQuickResponses(channel=CHANNEL)


def _uid(chime_sn: str, key: str, doorbell: str = DOORBELL) -> str:
    return f"{doorbell}_{chime_sn}_{key}"


def _entity_id(hass: HomeAssistant, domain: str, chime_sn: str, key: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(domain, DOMAIN, _uid(chime_sn, key))


def _id(hass: HomeAssistant, domain: str, chime_sn: str, key: str) -> str:
    entity_id = _entity_id(hass, domain, chime_sn, key)
    assert entity_id is not None, f"no {domain} {key} for the chime"
    return entity_id


def _sent(station: FakeStation) -> list[dict[str, Any]]:
    """The chime-list writes the fake station received, as request params."""
    return [request_params(obj) for obj in station.received if obj.get("cmd") == PARAM]


def _written_entry(station: FakeStation, chime_sn: str) -> dict[str, Any]:
    (sent,) = _sent(station)
    return next(e for e in sent["chimes"] if e["chime_sn"] == chime_sn)


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def _call(hass: HomeAssistant, domain: str, service: str, data: dict[str, Any]) -> None:
    await hass.services.async_call(domain, service, data, blocking=True)
    await hass.async_block_till_done()


# ── building ─────────────────────────────────────────────────────────────────


async def test_a_written_chime_gets_a_ringtone_a_volume_and_a_switch_on_the_doorbell(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The doorbell's stored entry shows: tone 3, volume 13 on a 1-26 slider, on; each
    entity named by the chime's name, a config entity on the doorbell's device."""
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)

    tone = hass.states.get(_id(hass, SELECT_DOMAIN, MINI, CHIME_TONE_KEY))
    volume = hass.states.get(_id(hass, NUMBER_DOMAIN, MINI, CHIME_VOLUME_KEY))
    switch = hass.states.get(_id(hass, SWITCH_DOMAIN, MINI, CHIME_ENABLED_KEY))
    assert tone is not None and volume is not None and switch is not None
    assert tone.state == "tone_3"
    assert tone.attributes[ATTR_OPTIONS] == [f"tone_{t}" for t in range(10)]
    assert tone.attributes[ATTR_FRIENDLY_NAME] == "Door Hall ringtone"
    assert volume.state == "13"
    assert (volume.attributes["min"], volume.attributes["max"]) == (1, 26)
    assert (volume.attributes["step"], volume.attributes["mode"]) == (1, "slider")
    assert volume.attributes[ATTR_FRIENDLY_NAME] == "Door Hall volume"
    assert switch.state == STATE_ON
    assert switch.attributes[ATTR_FRIENDLY_NAME] == "Door Hall"

    registry = er.async_get(hass)
    doorbell = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, DOORBELL), entry.entry_id)
    assert doorbell is not None
    for state, key in (
        (tone, CHIME_TONE_KEY),
        (volume, CHIME_VOLUME_KEY),
        (switch, CHIME_ENABLED_KEY),
    ):
        row = registry.async_get(state.entity_id)
        assert row is not None
        assert (row.device_id, row.translation_key, row.entity_category) == (
            doorbell.id,
            key,
            EntityCategory.CONFIG,
        )
        assert row.disabled_by is None
    await _unload(hass, entry)


@pytest.mark.parametrize("name", ["", " "], ids=["empty", "blank"])
async def test_a_chime_without_a_name_is_named_by_its_product(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    name: str,
) -> None:
    _pair(fake_station, fake_cloud, chime_devices=((MINI, name),), stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)

    for domain, key, expected in (
        (SELECT_DOMAIN, CHIME_TONE_KEY, "Door MiniBase Chime ringtone"),
        (NUMBER_DOMAIN, CHIME_VOLUME_KEY, "Door MiniBase Chime volume"),
        (SWITCH_DOMAIN, CHIME_ENABLED_KEY, "Door MiniBase Chime"),
    ):
        state = hass.states.get(_id(hass, domain, MINI, key))
        assert state is not None
        assert state.attributes[ATTR_FRIENDLY_NAME] == expected
    await _unload(hass, entry)


def test_a_chime_spec_s_repr_names_no_serial_and_no_name() -> None:
    spec = chimes.ChimeSpec(
        device_sn=DOORBELL,
        doorbell_sn=DOORBELL,
        chime_sn=MINI,
        name="Hall",
        writable=True,
        volume_min=1,
        volume_max=26,
    )
    text = repr(spec)
    assert DOORBELL not in text and MINI not in text and "Hall" not in text
    assert "writable=True" in text


def test_the_ringtone_labels_are_the_library_s() -> None:
    """Every library ringtone has its label as the option's translation, on both the select
    and the read-only sensor; the options follow the library's tones."""
    assert list(chimes.TONE_OPTIONS.values()) == list(CHIME_TONES)
    entity = _STRINGS["entity"]
    for platform in ("select", "sensor"):
        labels = entity[platform][CHIME_TONE_KEY]["state"]
        assert labels == {f"tone_{tone}": label for tone, label in CHIME_TONES.items()}


async def test_no_serial_mac_or_owner_id_in_a_state(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The chime list names chimes by serial and MAC beside the owner's id: none of them
    reaches a state or an attribute (the raw list gets no entity of its own)."""
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    shown = json.dumps(
        [(s.state, dict(s.attributes)) for s in hass.states.async_all()], default=str
    )
    for private in (MINI, WIFI, _MAC, SYNTHETIC.account_id):
        assert private not in shown
    await _unload(hass, entry)


async def test_the_raw_chime_list_gets_no_entity(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The library lists the chime list as a readable setting it does not write: no
    generic sensor (its read holds every chime's serial and MAC)."""
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[fake_station.serial].station
    setting = next(s for s in station.settings_for(DOORBELL) if s.key == CHIME_SETTING)
    assert (setting.readable, setting.writable, setting.control) == (True, False, None)
    assert setting_platform(setting) is None
    for domain in Platform:
        assert (
            er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{DOORBELL}_{CHIME_SETTING}")
            is None
        )
    await _unload(hass, entry)


async def test_values_are_unknown_before_the_doorbell_reports_its_list(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The entities exist and are available while the doorbell reports; their values are
    unknown until it reports the list."""
    _pair(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    for domain, key in (
        (SELECT_DOMAIN, CHIME_TONE_KEY),
        (NUMBER_DOMAIN, CHIME_VOLUME_KEY),
        (SWITCH_DOMAIN, CHIME_ENABLED_KEY),
    ):
        assert state_of(hass, _id(hass, domain, MINI, key)) == STATE_UNKNOWN
    await _unload(hass, entry)


async def test_a_chime_the_library_does_not_write_is_shown_read_only(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A T8026 (written through its repeater) gets two sensors and a binary sensor,
    diagnostic and disabled by default; no select, number or switch. Enabled, they show
    the doorbell's entry: tone 5, volume 80, off."""
    _pair(
        fake_station,
        fake_cloud,
        stored=_stored(_entry(WIFI, voice_type=5, volume=80, enable=0)),
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    for domain, key in (
        (SELECT_DOMAIN, CHIME_TONE_KEY),
        (NUMBER_DOMAIN, CHIME_VOLUME_KEY),
        (SWITCH_DOMAIN, CHIME_ENABLED_KEY),
    ):
        assert _entity_id(hass, domain, WIFI, key) is None
    registry = er.async_get(hass)
    read_only = (
        (SENSOR_DOMAIN, CHIME_TONE_KEY),
        (SENSOR_DOMAIN, CHIME_VOLUME_KEY),
        (BINARY_SENSOR_DOMAIN, CHIME_ENABLED_KEY),
    )
    for domain, key in read_only:
        row = registry.async_get(_id(hass, domain, WIFI, key))
        assert row is not None
        assert row.entity_category is EntityCategory.DIAGNOSTIC
        assert row.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        registry.async_update_entity(row.entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    tone = hass.states.get(_id(hass, SENSOR_DOMAIN, WIFI, CHIME_TONE_KEY))
    assert tone is not None
    assert tone.state == "tone_5"
    assert tone.attributes[ATTR_OPTIONS] == list(chimes.TONE_OPTIONS)
    assert tone.attributes[ATTR_FRIENDLY_NAME] == "Door Kitchen ringtone"
    assert state_of(hass, _id(hass, SENSOR_DOMAIN, WIFI, CHIME_VOLUME_KEY)) == "80"
    assert state_of(hass, _id(hass, BINARY_SENSOR_DOMAIN, WIFI, CHIME_ENABLED_KEY)) == STATE_OFF
    # The written chime keeps its controls beside it.
    assert _entity_id(hass, SELECT_DOMAIN, MINI, CHIME_TONE_KEY) is not None
    await _unload(hass, entry)


async def test_a_read_only_chime_is_unknown_before_the_doorbell_reports_its_list(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Enabled read-only entities show unknown, never an option outside their options."""
    _pair(fake_station, fake_cloud)
    seed_warm_cache()
    entry = add_entry(hass)
    read_only = (
        (SENSOR_DOMAIN, CHIME_TONE_KEY),
        (SENSOR_DOMAIN, CHIME_VOLUME_KEY),
        (BINARY_SENSOR_DOMAIN, CHIME_ENABLED_KEY),
    )
    for domain, key in read_only:
        er.async_get(hass).async_get_or_create(domain, DOMAIN, _uid(WIFI, key), config_entry=entry)
    assert await setup_entry(hass, entry)
    for domain, key in read_only:
        assert state_of(hass, _id(hass, domain, WIFI, key)) == STATE_UNKNOWN
    await _unload(hass, entry)


async def test_the_chimes_are_in_the_doorbell_s_settings_layout(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The card's layout lists a doorbell's chime entities in its chime list's section."""
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, DOORBELL), entry.entry_id)
    assert device is not None
    sections = settings_layout.layout(hass, settings_layout.resolve_device(hass, device.id))
    doorbell = next(s for s in sections if s["id"] == "doorbell")
    ids = [
        _id(hass, SELECT_DOMAIN, MINI, CHIME_TONE_KEY),
        _id(hass, NUMBER_DOMAIN, MINI, CHIME_VOLUME_KEY),
        _id(hass, SWITCH_DOMAIN, MINI, CHIME_ENABLED_KEY),
        _id(hass, SENSOR_DOMAIN, WIFI, CHIME_TONE_KEY),
        _id(hass, SENSOR_DOMAIN, WIFI, CHIME_VOLUME_KEY),
        _id(hass, BINARY_SENSOR_DOMAIN, WIFI, CHIME_ENABLED_KEY),
    ]
    assert doorbell["entity_ids"][-len(ids) :] == ids
    await _unload(hass, entry)


# ── writing ──────────────────────────────────────────────────────────────────


async def test_picking_a_ringtone_writes_it_and_shows_the_new_list(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The write carries tone 8 for that chime (played: it is on) with the owner's id."""
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _id(hass, SELECT_DOMAIN, MINI, CHIME_TONE_KEY)
    shown = record_states(hass, entity_id)

    await _call(
        hass,
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: entity_id, ATTR_OPTION: "tone_8"},
    )

    written = _written_entry(fake_station, MINI)
    assert (written["voice_type"], written["is_play"], written["volume"]) == (8, 1, 13)
    assert _sent(fake_station)[0]["encrypt_key"] == fake_station.account_id
    assert state_of(hass, entity_id) == "tone_8"
    assert shown[0] == "tone_8"
    await _unload(hass, entry)


async def test_setting_the_volume_writes_it(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _id(hass, NUMBER_DOMAIN, MINI, CHIME_VOLUME_KEY)

    await _call(hass, NUMBER_DOMAIN, SERVICE_SET_VALUE, {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: 26})

    written = _written_entry(fake_station, MINI)
    assert (written["volume"], written["voice_type"]) == (26, 3)
    assert type(written["volume"]) is int
    assert state_of(hass, entity_id) == "26"
    await _unload(hass, entry)


async def test_a_volume_off_the_step_is_refused_before_sending(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _id(hass, NUMBER_DOMAIN, MINI, CHIME_VOLUME_KEY)

    with pytest.raises(ServiceValidationError) as raised:
        await _call(
            hass, NUMBER_DOMAIN, SERVICE_SET_VALUE, {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: 12.5}
        )
    assert raised.value.translation_key == "setting_value_invalid"
    assert not _sent(fake_station)
    assert state_of(hass, entity_id) == "13"
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("service", "enable", "shown"),
    [(SERVICE_TURN_OFF, 0, STATE_OFF), (SERVICE_TURN_ON, 1, STATE_ON)],
)
async def test_the_switch_writes_the_chime_s_switch(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    service: str,
    enable: int,
    shown: str,
) -> None:
    """From the opposite state: off writes 0, on writes 1 (and plays)."""
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI, enable=1 - enable)))
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _id(hass, SWITCH_DOMAIN, MINI, CHIME_ENABLED_KEY)

    await _call(hass, SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: entity_id})

    written = _written_entry(fake_station, MINI)
    assert (written["enable"], written["is_play"]) == (enable, enable)
    assert state_of(hass, entity_id) == shown
    await _unload(hass, entry)


async def test_switching_on_past_the_doorbell_s_limit_is_refused_with_the_limit(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A T8217 with 7 chimes on refuses an eighth: a validation error carrying the limit,
    nothing written, the switch still off."""
    serials = [f"T8023P00000001{i:02d}" for i in range(8)]
    _pair(
        fake_station,
        fake_cloud,
        doorbell=LIMITED,
        chime_devices=tuple((serial, f"Room {i}") for i, serial in enumerate(serials)),
        stored=_stored(*(_entry(serial) for serial in serials[:7])),
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = er.async_get(hass).async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, _uid(serials[7], CHIME_ENABLED_KEY, LIMITED)
    )
    assert entity_id is not None
    assert state_of(hass, entity_id) == STATE_OFF

    with pytest.raises(ServiceValidationError) as raised:
        await _call(hass, SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id})
    assert raised.value.translation_key == "chime_limit"
    assert raised.value.translation_placeholders == {"target": "Room 7", "limit": "7"}
    assert not _sent(fake_station)
    assert state_of(hass, entity_id) == STATE_OFF
    await _unload(hass, entry)


def _failing(error: Exception) -> Callable[..., Any]:
    async def write(self: Station, doorbell_sn: str, chime_sn: str, tone: int) -> MiniBaseChime:
        raise error

    return write


@pytest.mark.parametrize(
    ("error", "kind", "key", "placeholders"),
    [
        (
            ValueError("chime tone"),
            ServiceValidationError,
            "setting_value_invalid",
            {"target": "Hall ringtone"},
        ),
        (
            CommandNotAppliedError(6239, "not shown"),
            HomeAssistantError,
            "setting_not_applied",
            {"target": "Door Hall ringtone", "station": "Home Base"},
        ),
        (
            CurrentValueUnknownError(6239, "not listed"),
            HomeAssistantError,
            "setting_value_unknown",
            {"target": "Door Hall ringtone", "station": "Home Base"},
        ),
        (
            CommandUnsupportedError(6239, -108),
            HomeAssistantError,
            "setting_command_unsupported",
            {"target": "Door Hall ringtone", "station": "Home Base"},
        ),
        (
            DeviceTimeoutError("no answer"),
            HomeAssistantError,
            "setting_unconfirmed",
            {"target": "Hall ringtone"},
        ),
        (
            UnsupportedConnInitError("3 bytes", length=3, version=1, encryption=0),
            HomeAssistantError,
            "connection_unsupported",
            {"station": "Home Base"},
        ),
    ],
    ids=[
        "refused-value",
        "not-applied",
        "value-unknown",
        "command-unsupported",
        "timed-out",
        "connection-unsupported",
    ],
)
async def test_a_failed_write_maps_to_the_setting_write_errors(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    kind: type[HomeAssistantError],
    key: str,
    placeholders: dict[str, str],
) -> None:
    """The library's refusal, a write the doorbell did not show, a command the station does
    not handle (-108: a command error that is also an ``UnsupportedError``), a timeout and
    a station handshake reply the library does not read (also an ``UnsupportedError``)
    raise the translated errors every setting write raises, naming the entity (the
    station's answer with the doorbell before it) or the station, never a serial."""
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _id(hass, SELECT_DOMAIN, MINI, CHIME_TONE_KEY)
    monkeypatch.setattr(Station, "async_set_chime_tone", _failing(error))

    with pytest.raises(kind) as raised:
        await _call(
            hass,
            SELECT_DOMAIN,
            SERVICE_SELECT_OPTION,
            {ATTR_ENTITY_ID: entity_id, ATTR_OPTION: "tone_1"},
        )
    assert type(raised.value) is kind
    assert raised.value.translation_key == key
    assert raised.value.translation_placeholders == placeholders
    timed_out = isinstance(error, DeviceTimeoutError)
    assert state_of(hass, entity_id) == (STATE_UNKNOWN if timed_out else "tone_3")

    # The next state settles a timed-out write.
    entry.runtime_data.coordinators[fake_station.serial].async_update_listeners()
    await hass.async_block_till_done()
    assert state_of(hass, entity_id) == "tone_3"
    await _unload(hass, entry)


async def test_a_write_after_a_timed_out_one_shows_the_value_again(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A write that succeeds after a timed-out one shows the value at once, also when it
    leaves the station's state as it was (no ``StationStateChanged`` follows)."""
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _id(hass, SELECT_DOMAIN, MINI, CHIME_TONE_KEY)
    data = {ATTR_ENTITY_ID: entity_id, ATTR_OPTION: "tone_3"}
    monkeypatch.setattr(Station, "async_set_chime_tone", _failing(DeviceTimeoutError("late")))
    with pytest.raises(HomeAssistantError):
        await _call(hass, SELECT_DOMAIN, SERVICE_SELECT_OPTION, data)
    assert state_of(hass, entity_id) == STATE_UNKNOWN

    async def unchanged(self: Station, doorbell_sn: str, chime_sn: str, tone: int) -> MiniBaseChime:
        return next(c for c in self.chimes_for(doorbell_sn) if c.chime_sn == chime_sn)

    monkeypatch.setattr(Station, "async_set_chime_tone", unchanged)
    await _call(hass, SELECT_DOMAIN, SERVICE_SELECT_OPTION, data)

    assert state_of(hass, entity_id) == "tone_3"
    await _unload(hass, entry)


async def test_any_other_refusal_propagates_as_a_programming_error(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _id(hass, SELECT_DOMAIN, MINI, CHIME_TONE_KEY)
    monkeypatch.setattr(Station, "async_set_chime_tone", _failing(UnsupportedError("repeater")))

    with pytest.raises(UnsupportedError):
        await _call(
            hass,
            SELECT_DOMAIN,
            SERVICE_SELECT_OPTION,
            {ATTR_ENTITY_ID: entity_id, ATTR_OPTION: "tone_1"},
        )
    await _unload(hass, entry)


# ── refresh ──────────────────────────────────────────────────────────────────


async def test_a_new_list_reaches_the_entities(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A list the doorbell reports later (a dump: ``StationStateChanged``) shows at once."""
    _pair(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _id(hass, SELECT_DOMAIN, MINI, CHIME_TONE_KEY)
    assert state_of(hass, entity_id) == STATE_UNKNOWN

    fake_station.params[CHANNEL][PARAM] = _stored(_entry(MINI, voice_type=9))
    station = entry.runtime_data.coordinators[fake_station.serial].station
    await station.async_update()
    await hass.async_block_till_done()

    assert state_of(hass, entity_id) == "tone_9"
    await _unload(hass, entry)


async def test_a_chime_that_leaves_the_list_goes_after_the_refresh(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A device-list refresh that drops a chime reloads the entry (no station event names
    a chime) and its three rows go; the doorbell and the other chime's rows stay."""
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    before = len(built_clients)
    mini_ids = {
        _id(hass, SELECT_DOMAIN, MINI, CHIME_TONE_KEY),
        _id(hass, NUMBER_DOMAIN, MINI, CHIME_VOLUME_KEY),
        _id(hass, SWITCH_DOMAIN, MINI, CHIME_ENABLED_KEY),
    }
    removed = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)

    fake_cloud.devices[:] = [d for d in fake_cloud.devices if d.get("device_sn") != MINI]
    button = entity_id_for(hass, "button", entry.entry_id, REFRESH_DEVICE_LIST_KEY)
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: button}, blocking=True)
    await wait_until(lambda: len(built_clients) == before + 1 and entry.state.value == "loaded")
    await hass.async_block_till_done()

    for domain, key in (
        (SELECT_DOMAIN, CHIME_TONE_KEY),
        (NUMBER_DOMAIN, CHIME_VOLUME_KEY),
        (SWITCH_DOMAIN, CHIME_ENABLED_KEY),
    ):
        assert _entity_id(hass, domain, MINI, key) is None
    assert _entity_id(hass, SENSOR_DOMAIN, WIFI, CHIME_TONE_KEY) is not None
    gone = {e.data["entity_id"] for e in removed if e.data["action"] == "remove"}
    assert gone == mini_ids
    assert dr.async_get(hass).async_get_device_by_identifier((DOMAIN, DOORBELL), entry.entry_id)
    await _unload(hass, entry)


async def test_setup_keeps_chime_rows_of_a_doorbell_it_does_not_serve(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A chime row is removed only for a doorbell of a station the entry serves."""
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    seed_warm_cache()
    entry = add_entry(hass)
    other = er.async_get(hass).async_get_or_create(
        SELECT_DOMAIN,
        DOMAIN,
        _uid(MINI, CHIME_TONE_KEY, doorbell="T8214P0000000099"),
        config_entry=entry,
    )
    assert await setup_entry(hass, entry)
    assert er.async_get(hass).async_get(other.entity_id) is not None
    await _unload(hass, entry)


async def test_a_refresh_that_adds_a_chime_builds_its_entities(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    _pair(fake_station, fake_cloud, chime_devices=((WIFI, "Kitchen"),))
    entry = await set_up_warm(hass, seed_warm_cache)
    assert _entity_id(hass, SELECT_DOMAIN, MINI, CHIME_TONE_KEY) is None
    before = len(built_clients)

    fake_cloud.devices.append(_chime_device(MINI, "Hall"))
    button = entity_id_for(hass, "button", entry.entry_id, REFRESH_DEVICE_LIST_KEY)
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: button}, blocking=True)
    await wait_until(lambda: len(built_clients) == before + 1 and entry.state.value == "loaded")
    await hass.async_block_till_done()

    assert _entity_id(hass, SELECT_DOMAIN, MINI, CHIME_TONE_KEY) is not None
    await _unload(hass, entry)


async def test_a_refresh_that_changes_no_chime_does_not_reload(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    before = len(built_clients)

    button = entity_id_for(hass, "button", entry.entry_id, REFRESH_DEVICE_LIST_KEY)
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: button}, blocking=True)
    await asyncio.sleep(0.3)
    await hass.async_block_till_done()

    assert len(built_clients) == before
    assert not entry.runtime_data.router.reload_pending
    await _unload(hass, entry)


async def test_a_rename_the_library_s_own_refresh_saw_reloads_at_the_next_press(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The library's periodic list refresh renames a chime without an event; the next
    Refresh device list compares with the chimes setup built, reloads, and the entities
    carry the new name."""
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _id(hass, SELECT_DOMAIN, MINI, CHIME_TONE_KEY)
    before = len(built_clients)

    for device in fake_cloud.devices:
        if device.get("device_sn") == MINI:
            device["device_name"] = "Lobby"
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    await hass.async_block_till_done()
    station = entry.runtime_data.coordinators[fake_station.serial].station
    assert [c.name for c in station.chimes_for(DOORBELL) if c.chime_sn == MINI] == ["Lobby"]
    assert not entry.runtime_data.router.reload_pending
    state = hass.states.get(entity_id)
    assert state is not None and state.attributes[ATTR_FRIENDLY_NAME] == "Door Hall ringtone"

    button = entity_id_for(hass, "button", entry.entry_id, REFRESH_DEVICE_LIST_KEY)
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: button}, blocking=True)
    await wait_until(lambda: len(built_clients) == before + 1 and entry.state.value == "loaded")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None and state.attributes[ATTR_FRIENDLY_NAME] == "Door Lobby ringtone"
    await _unload(hass, entry)


def _unpaired(self: Station, doorbell_sn: str) -> tuple[MiniBaseChime, ...]:
    raise UnsupportedError("not paired here")


@pytest.mark.parametrize(
    "listed", [lambda self, doorbell_sn: (), _unpaired], ids=["gone", "unpaired"]
)
async def test_a_chime_the_doorbell_no_longer_lists_is_unavailable(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    listed: Callable[[Station, str], tuple[MiniBaseChime, ...]],
) -> None:
    """Between a list change and the reload it starts, the next state write shows it: the
    doorbell lists no such chime, or is no longer paired here."""
    _pair(fake_station, fake_cloud, stored=_stored(_entry(MINI)))
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = _id(hass, SWITCH_DOMAIN, MINI, CHIME_ENABLED_KEY)
    assert state_of(hass, entity_id) == STATE_ON

    monkeypatch.setattr(Station, "chimes_for", listed)
    entry.runtime_data.coordinators[fake_station.serial].async_update_listeners()
    await hass.async_block_till_done()

    assert state_of(hass, entity_id) == STATE_UNAVAILABLE
    await _unload(hass, entry)


def test_a_chime_row_names_its_doorbell() -> None:
    """Setup removes only rows of this shape; a setting key never matches."""
    assert chimes.chime_row_doorbell(_uid(MINI, CHIME_TONE_KEY)) == DOORBELL
    assert chimes.chime_row_doorbell(_uid(MINI, CHIME_ENABLED_KEY, LIMITED)) == LIMITED
    assert chimes.chime_row_doorbell(f"{DOORBELL}_{MINI}_status_led") is None
    assert chimes.chime_row_doorbell(f"{DOORBELL}_doorbell_chime_volume") is None
    assert chimes.chime_row_doorbell(f"{DOORBELL}_T8023-1_chime_tone") is None
    assert chimes.chime_row_doorbell(f"{DOORBELL}__chime_tone") is None
