"""Doorbell quick responses: the Quick response select, the ``play_quick_response`` action
and their error mapping, against the library's fake station doorbell
(``FakeQuickResponses``), which refuses any request not in the eufy app's form."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from typing import Any, Final

import probatio as vol
import pytest
from conftest import (
    add_motion_sensor,
    entity_id_for,
    record_states,
    set_guard_mode,
    set_up_warm,
    state_of,
    wait_until,
)
from eufy_home_security import (
    AccountRejectedError,
    CameraWakeError,
    CommandNotAppliedError,
    CommandRejectedError,
    CommandUnsupportedError,
    DeviceTimeoutError,
    EufySecurity,
    EufySecurityError,
    KeyRejectedError,
    QuickResponse,
    QuickResponseUnsupportedError,
    Station,
    StationUnreachableError,
    UnsupportedError,
    entity_unique_id,
)
from eufy_home_security.testing import (
    SYNTHETIC,
    FakeCloud,
    FakeQuickResponses,
    FakeStation,
    camera_device,
)
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components.homeassistant import SERVICE_UPDATE_ENTITY
from homeassistant.components.select import ATTR_OPTION, ATTR_OPTIONS, SERVICE_SELECT_OPTION
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNKNOWN
from homeassistant.core import DOMAIN as HA_DOMAIN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockUser

from custom_components.eufy_home_security import quick_responses
from custom_components.eufy_home_security.const import (
    ATTR_DEVICE_ID,
    ATTR_VOICE_ID,
    ATTR_VOICE_IDS,
    DOMAIN,
    QUICK_RESPONSE_KEY,
    REFRESH_DEVICE_LIST_KEY,
    SERVICE_PLAY_QUICK_RESPONSE,
)

# The paired doorbell has no block in the fake station's dump.
pytestmark = pytest.mark.usefixtures("short_param_settle")

# Synthetic serials on real product prefixes: a T8210 holds a list, a T8221 plays by id only.
DOORBELL_SN: Final = "T8210P0000000001"
NO_LIST_SN: Final = "T8221P0000000001"
# A doorbell the library sends quick responses to on its own, as its own station.
STANDALONE_SN: Final = "T8214P0000000001"
_CHANNEL: Final = 1
# The play's ECB scalar.
_PLAY: Final = 1706
# Below the HomeBase 3 bound the eufy app offers a T8210's quick responses at (3.8.2.8).
_OLD_FIRMWARE: Final = "3.8.2.7"

VOICES: Final = [
    {"voice_id": 1, "voice_name": "Leave it at the door", "voice_path": "/v/1.aac"},
    {"voice_id": 101, "voice_name": "Own recording"},
]


@pytest.fixture
async def fake_station() -> AsyncIterator[FakeStation]:
    """The conftest HomeBase 3, checked after the test for quick-response requests its
    doorbell refused (a wrong form, a wrong channel)."""
    station = FakeStation()
    set_guard_mode(station, station.guard_mode)
    await station.start()
    yield station
    station.stop()
    assert station.quick_response_refused == []


def _pair(
    station: FakeStation,
    cloud: FakeCloud,
    serial: str = DOORBELL_SN,
    *,
    voices: list[dict[str, Any]] | None = None,
) -> FakeQuickResponses:
    """Pair the doorbell ``serial`` on channel 1 before setup, holding ``voices``."""
    cloud.devices.append(
        camera_device(serial, station_sn=station.serial, channel=_CHANNEL, name="Door")
    )
    doorbell = FakeQuickResponses(channel=_CHANNEL, voice_list=VOICES if voices is None else voices)
    station.quick_responses[_CHANNEL] = doorbell
    return doorbell


def _station_firmware(cloud: FakeCloud, firmware: str) -> None:
    cloud.devices[0]["main_sw_version"] = firmware


def _select_id(hass: HomeAssistant, serial: str = DOORBELL_SN) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        SELECT_DOMAIN, DOMAIN, entity_unique_id(serial, QUICK_RESPONSE_KEY)
    )


def _device_id(hass: HomeAssistant, serial: str, entry_id: str) -> str:
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, serial), entry_id)
    assert device is not None
    return device.id


def _plays(station: FakeStation) -> list[tuple[int, int, int]]:
    return [frame for frame in station.ecb_received if frame[0] == _PLAY]


async def _play(
    hass: HomeAssistant, device_id: str, voice_id: object, context: Context | None = None
) -> None:
    await hass.services.async_call(
        DOMAIN,
        SERVICE_PLAY_QUICK_RESPONSE,
        {ATTR_DEVICE_ID: device_id, ATTR_VOICE_ID: voice_id},
        blocking=True,
        context=context,
    )


async def _update_entity(hass: HomeAssistant, entity_id: str) -> None:
    """``homeassistant.update_entity`` on ``entity_id``, as a dashboard or automation calls it."""
    assert await async_setup_component(hass, HA_DOMAIN, {})
    await hass.services.async_call(
        HA_DOMAIN, SERVICE_UPDATE_ENTITY, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


async def _pick(hass: HomeAssistant, entity_id: str, option: str) -> None:
    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: entity_id, ATTR_OPTION: option},
        blocking=True,
    )


async def _set_up_with_list(
    hass: HomeAssistant, seed_warm_cache: Callable[..., None], doorbell: FakeQuickResponses
) -> str:
    """Set up, wait for the select's first list read; its entity id."""
    await set_up_warm(hass, seed_warm_cache)
    entity_id = entity_id_for(hass, SELECT_DOMAIN, DOORBELL_SN, QUICK_RESPONSE_KEY)
    await wait_until(lambda: doorbell.queries == 1 and bool(_options(hass, entity_id)))
    return entity_id


def _warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """WARNING and above from this integration and Home Assistant's entity update."""
    return [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING
        and r.name.startswith(("custom_components.", "homeassistant.helpers.entity"))
    ]


def _options(hass: HomeAssistant, entity_id: str) -> list[str]:
    state = hass.states.get(entity_id)
    assert state is not None
    return list(state.attributes.get(ATTR_OPTIONS, []))


# ── the select ──────────────────────────────────────────────────────────────


async def test_a_doorbell_behind_a_listed_station_gets_the_select_with_its_list(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A T8210 behind a HomeBase 3 at or above 3.8.2.8: options are the doorbell's
    responses in its order, read once after setup; no option is current."""
    doorbell = _pair(fake_station, fake_cloud)
    entity_id = await _set_up_with_list(hass, seed_warm_cache, doorbell)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_OPTIONS] == ["Leave it at the door", "Own recording"]
    assert state.attributes[ATTR_VOICE_IDS] == {"Leave it at the door": 1, "Own recording": 101}
    assert state.state_info is not None
    assert ATTR_VOICE_IDS in state.state_info["unrecorded_attributes"]
    assert state.name == "Door Quick response"
    assert doorbell.queries == 1
    assert doorbell.plays == []


async def test_picking_an_option_plays_it_and_shows_no_current_option(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A pick sends the response's id on the doorbell's channel; the state stays unknown."""
    doorbell = _pair(fake_station, fake_cloud)
    entity_id = await _set_up_with_list(hass, seed_warm_cache, doorbell)
    states = record_states(hass, entity_id)

    await _pick(hass, entity_id, "Own recording")
    await hass.async_block_till_done()

    assert doorbell.plays == [101]
    assert _plays(fake_station) == [(_PLAY, _CHANNEL, 101)]
    assert state_of(hass, entity_id) == STATE_UNKNOWN
    assert all(state == STATE_UNKNOWN for state in states)


async def test_a_refused_pick_raises_and_keeps_the_state(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The station's -103 for a play is its refusal naming the code, never a refusal
    before sending, and the select stays available and unknown."""
    doorbell = _pair(fake_station, fake_cloud)
    doorbell.play_code = -103
    entity_id = await _set_up_with_list(hass, seed_warm_cache, doorbell)

    with pytest.raises(HomeAssistantError) as raised:
        await _pick(hass, entity_id, "Leave it at the door")

    assert not isinstance(raised.value, ServiceValidationError)
    assert raised.value.translation_key == "quick_response_rejected"
    assert raised.value.translation_placeholders is not None
    assert raised.value.translation_placeholders["code"] == "-103"
    assert raised.value.translation_placeholders["device"] == "Door"
    assert doorbell.plays == [1]
    assert state_of(hass, entity_id) == STATE_UNKNOWN


async def test_update_entity_reads_the_list_again(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``homeassistant.update_entity`` re-reads the list: a new recording shows."""
    doorbell = _pair(fake_station, fake_cloud)
    entity_id = await _set_up_with_list(hass, seed_warm_cache, doorbell)
    doorbell.voice_list = [*VOICES, {"voice_id": 102, "voice_name": "Back soon"}]

    await _update_entity(hass, entity_id)

    assert doorbell.queries == 2
    assert _options(hass, entity_id) == ["Leave it at the door", "Own recording", "Back soon"]


async def test_a_failed_read_keeps_the_last_list_and_logs_one_warning(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A refused list query at setup fails nothing: the entry loads, the select has no
    options and one WARNING says so. A refused re-read on request keeps the list and logs
    one WARNING; never a traceback."""
    doorbell = _pair(fake_station, fake_cloud)
    doorbell.list_receipt_code = -104
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = entity_id_for(hass, SELECT_DOMAIN, DOORBELL_SN, QUICK_RESPONSE_KEY)
    await wait_until(lambda: bool(_warnings(caplog)))
    await hass.async_block_till_done()

    assert entry.state.value == "loaded"
    assert _options(hass, entity_id) == []
    assert [r.levelname for r in _warnings(caplog)] == ["WARNING"]
    assert entity_id in _warnings(caplog)[0].getMessage()
    caplog.clear()
    doorbell.list_receipt_code = 0
    await _update_entity(hass, entity_id)
    assert _options(hass, entity_id) == ["Leave it at the door", "Own recording"]
    assert not _warnings(caplog)

    doorbell.list_receipt_code = -104
    await _update_entity(hass, entity_id)

    warnings = _warnings(caplog)
    assert [r.levelname for r in warnings] == ["WARNING"]
    assert entity_id in warnings[0].getMessage()
    assert not any(r.exc_info for r in caplog.records)
    assert _options(hass, entity_id) == ["Leave it at the door", "Own recording"]
    assert doorbell.queries == 3


async def test_disabling_the_select_during_its_first_read_writes_no_state(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The user disables the select while its setup read waits on the doorbell: the read
    is cancelled with the entity, so Home Assistant logs no update of a disabled entity."""
    _pair(fake_station, fake_cloud)
    started = asyncio.Event()
    release = asyncio.Event()
    read = Station.async_quick_responses

    async def held(station: Station, device_sn: str) -> tuple[QuickResponse, ...]:
        started.set()
        await release.wait()
        return await read(station, device_sn)

    monkeypatch.setattr(Station, "async_quick_responses", held)
    await set_up_warm(hass, seed_warm_cache)
    entity_id = entity_id_for(hass, SELECT_DOMAIN, DOORBELL_SN, QUICK_RESPONSE_KEY)
    await wait_until(started.is_set)

    er.async_get(hass).async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is None
    release.set()
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()

    assert not [r for r in caplog.records if "incorrectly being triggered" in r.getMessage()]
    assert not _warnings(caplog)


@pytest.mark.parametrize(
    ("serial", "firmware"),
    [(DOORBELL_SN, _OLD_FIRMWARE), (NO_LIST_SN, "3.8.7.4")],
    ids=["below-the-station-bound", "no-device-held-list"],
)
async def test_no_select_where_the_library_offers_no_play_or_no_list(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    serial: str,
    firmware: str,
) -> None:
    """A station below the doorbell's bound, or a doorbell without a list: no select,
    and no list query sent. The synthetic camera never gets one."""
    doorbell = _pair(fake_station, fake_cloud, serial)
    _station_firmware(fake_cloud, firmware)
    await set_up_warm(hass, seed_warm_cache)
    await asyncio.sleep(0.1)
    await hass.async_block_till_done()

    assert _select_id(hass, serial) is None
    assert _select_id(hass, SYNTHETIC.camera_sn) is None
    assert doorbell.queries == 0


async def test_the_select_follows_a_station_update_after_devices_changed(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Support is read again on the reload a ``DevicesChanged`` starts: a device list that
    brings a newer station firmware (and a new device) adds the select."""
    doorbell = _pair(fake_station, fake_cloud)
    _station_firmware(fake_cloud, _OLD_FIRMWARE)
    entry = await set_up_warm(hass, seed_warm_cache)
    assert _select_id(hass) is None
    before = len(built_clients)

    _station_firmware(fake_cloud, "3.8.7.4")
    add_motion_sensor(fake_station, fake_cloud, channel=2)
    button = entity_id_for(hass, "button", entry.entry_id, REFRESH_DEVICE_LIST_KEY)
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: button}, blocking=True)
    await wait_until(lambda: len(built_clients) == before + 1 and entry.state.value == "loaded")
    await hass.async_block_till_done()

    assert _select_id(hass) is not None
    await wait_until(lambda: doorbell.queries == 1)


class TestStandaloneDoorbell:
    """A T8214 on its own is its own station: the select is built for the station's own
    serial and plays on its channel 0, and the action plays by that serial."""

    @pytest.fixture
    async def fake_station(self) -> AsyncIterator[FakeStation]:
        station = FakeStation(serial=STANDALONE_SN, guard_mode=1)
        station.quick_responses[0] = FakeQuickResponses(channel=0, voice_list=VOICES)
        await station.start()
        yield station
        station.stop()
        assert station.quick_response_refused == []

    @pytest.fixture
    def fake_cloud(self, fake_station: FakeStation) -> FakeCloud:
        entry = {
            "device_sn": STANDALONE_SN,
            "device_type": 5,
            "device_name": "Porch",
            "parent_sn": STANDALONE_SN,
            "device_channel": 0,
            "p2p_did": SYNTHETIC.did,
            "local_ip": SYNTHETIC.station_ip,
        }
        return FakeCloud(
            devices=[entry],
            owner_ids={STANDALONE_SN: fake_station.account_id},
            cipher_keys={STANDALONE_SN: fake_station.ecc_private_key_hex},
        )

    async def test_the_select_lists_and_a_pick_plays(
        self,
        hass: HomeAssistant,
        fake_station: FakeStation,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        doorbell = fake_station.quick_responses[0]
        await set_up_warm(hass, seed_warm_cache)
        entity_id = _select_id(hass, STANDALONE_SN)
        assert entity_id is not None
        await wait_until(lambda: bool(_options(hass, entity_id)))

        await _pick(hass, entity_id, "Own recording")

        assert doorbell.queries == 1
        assert doorbell.plays == [101]
        assert _plays(fake_station) == [(_PLAY, 0, 101)]

    async def test_the_action_plays_by_its_own_serial(
        self,
        hass: HomeAssistant,
        fake_station: FakeStation,
        built_clients: list[EufySecurity],
        seed_warm_cache: Callable[..., None],
    ) -> None:
        entry = await set_up_warm(hass, seed_warm_cache)

        await _play(hass, _device_id(hass, STANDALONE_SN, entry.entry_id), 1)

        assert fake_station.quick_responses[0].plays == [1]
        assert _plays(fake_station) == [(_PLAY, 0, 1)]


# ── the action ──────────────────────────────────────────────────────────────


async def test_the_action_plays_an_id_on_a_doorbell_without_a_list(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A T8221 plays by id: the action sends it, with no select and no list query."""
    doorbell = _pair(fake_station, fake_cloud, NO_LIST_SN, voices=[])
    entry = await set_up_warm(hass, seed_warm_cache)

    await _play(hass, _device_id(hass, NO_LIST_SN, entry.entry_id), 7)

    assert doorbell.plays == [7]
    assert _plays(fake_station) == [(_PLAY, _CHANNEL, 7)]
    assert doorbell.queries == 0


@pytest.mark.parametrize(
    ("policy", "camera_row", "played"),
    [
        ({"entity_ids": {"camera.door": {POLICY_CONTROL: True}}}, "there", True),
        ({"entity_ids": {"camera.door": {POLICY_CONTROL: True}}}, "disabled", True),
        ({"entity_ids": {"camera.door": {POLICY_READ: True}}}, "there", False),
        ({"entity_ids": {"camera.door": {POLICY_CONTROL: True}}}, "gone", False),
        (True, "there", True),
        (True, "gone", True),
        ({"all": {POLICY_READ: True}}, "gone", False),
    ],
    ids=[
        "control",
        "control-of-a-disabled-camera",
        "read",
        "control-of-a-camera-that-is-gone",
        "user",
        "user-no-camera",
        "read-only-no-camera",
    ],
)
async def test_a_user_needs_control_of_the_doorbells_camera_to_play(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_read_only_user: MockUser,
    policy: Any,
    camera_row: str,
    played: bool,
) -> None:
    """A doorbell without a camera entity needs control of every entity. A device that does
    not exist is refused the same way."""
    doorbell = _pair(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    device_id = _device_id(hass, DOORBELL_SN, entry.entry_id)
    camera = entity_id_for(hass, "camera", DOORBELL_SN, "camera")
    registry = er.async_get(hass)
    if camera_row == "gone":
        registry.async_remove(camera)
    else:
        registry.async_update_entity(camera, new_entity_id="camera.door")
    if camera_row == "disabled":
        registry.async_update_entity("camera.door", disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    hass_read_only_user.groups = []
    hass_read_only_user.mock_policy({"entities": policy})
    context = Context(user_id=hass_read_only_user.id)

    if played:
        await _play(hass, device_id, 1, context)
    else:
        for refused in (device_id, "unknown"):
            with pytest.raises(Unauthorized):
                await _play(hass, refused, 1, context)

    assert doorbell.plays == ([1] if played else [])


async def test_a_play_by_a_user_that_no_longer_exists_is_refused(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    await set_up_warm(hass, seed_warm_cache)
    with pytest.raises(UnknownUser):
        await _play(hass, "unknown", 1, Context(user_id="gone"))


async def test_the_action_accepts_an_integral_number(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A number selector's 101.0 is id 101; 1.5, "1.5" or other text is refused by the
    schema."""
    doorbell = _pair(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    device_id = _device_id(hass, DOORBELL_SN, entry.entry_id)

    await _play(hass, device_id, 101.0)
    await _play(hass, device_id, "1")
    for bad in (1.5, "1.5", "one", True):
        with pytest.raises(vol.Invalid):
            await _play(hass, device_id, bad)

    assert doorbell.plays == [101, 1]


async def test_the_action_refuses_a_doorbell_the_library_offers_no_play_to(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Below the station bound the play is refused with the library's reason; nothing sent."""
    doorbell = _pair(fake_station, fake_cloud)
    _station_firmware(fake_cloud, _OLD_FIRMWARE)
    entry = await set_up_warm(hass, seed_warm_cache)

    with pytest.raises(ServiceValidationError) as raised:
        await _play(hass, _device_id(hass, DOORBELL_SN, entry.entry_id), 1)

    assert raised.value.translation_key == "quick_response_unsupported"
    placeholders = raised.value.translation_placeholders
    assert placeholders is not None
    assert "3.8.2.8" in placeholders["reason"]
    assert placeholders["device"] == "Door"
    assert doorbell.plays == []
    assert _plays(fake_station) == []


async def test_the_action_refuses_an_id_out_of_range(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An id that is no 32-bit int is the library's ValueError: refused, nothing sent."""
    doorbell = _pair(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)

    with pytest.raises(ServiceValidationError) as raised:
        await _play(hass, _device_id(hass, DOORBELL_SN, entry.entry_id), 2**31)

    assert raised.value.translation_key == "quick_response_id_invalid"
    assert raised.value.translation_placeholders == {"voice_id": str(2**31)}
    assert doorbell.plays == []


async def test_the_action_refuses_a_device_that_is_no_doorbell_of_a_loaded_account(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An unknown device id, the account's service device, and the synthetic camera
    (no play declared) are refused before sending."""
    _pair(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    account = _device_id(hass, entry.entry_id, entry.entry_id)
    camera = _device_id(hass, SYNTHETIC.camera_sn, entry.entry_id)

    for device_id, key in (
        ("not-a-device", "quick_response_device_unknown"),
        (account, "quick_response_device_unknown"),
        (camera, "quick_response_unsupported"),
    ):
        with pytest.raises(ServiceValidationError) as raised:
            await _play(hass, device_id, 1)
        assert raised.value.translation_key == key

    assert _plays(fake_station) == []


# ── error mapping ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("error", "key", "validation"),
    [
        (
            QuickResponseUnsupportedError("x", reason="the reason"),
            "quick_response_unsupported",
            True,
        ),
        (UnsupportedError("x"), "quick_response_device_unknown", True),
        (CommandUnsupportedError(_PLAY, -103), "quick_response_rejected", False),
        (AccountRejectedError(_PLAY, -104), "quick_response_rejected", False),
        (CommandRejectedError(_PLAY, -1), "quick_response_rejected", False),
        (CommandNotAppliedError(_PLAY), "quick_response_no_answer", False),
        (DeviceTimeoutError("x"), "quick_response_no_answer", False),
        (CameraWakeError(_PLAY, -204), "quick_response_unreachable", False),
        (StationUnreachableError("x"), "quick_response_unreachable", False),
        (KeyRejectedError("x"), "quick_response_unreachable", False),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else str(value),
)
async def test_each_library_error_maps_to_its_translated_error(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    error: EufySecurityError,
    key: str,
    validation: bool,
) -> None:
    """A play's and a list read's library errors, as the library guide maps them: a
    refusal before sending is a validation error, the rest Home Assistant errors."""
    doorbell = _pair(fake_station, fake_cloud)
    entity_id = await _set_up_with_list(hass, seed_warm_cache, doorbell)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    coordinator = entry.runtime_data.coordinators[SYNTHETIC.station_sn]

    async def fail(*_: object) -> None:
        raise error

    monkeypatch.setattr(Station, "async_play_quick_response", fail)
    monkeypatch.setattr(Station, "async_quick_responses", fail)

    for call in (
        _pick(hass, entity_id, "Own recording"),
        _play(hass, _device_id(hass, DOORBELL_SN, entry.entry_id), 1),
        quick_responses.async_read(coordinator, DOORBELL_SN),
    ):
        with pytest.raises(HomeAssistantError) as raised:
            await call
        assert raised.value.translation_key == key
        assert isinstance(raised.value, ServiceValidationError) is validation
        placeholders = raised.value.translation_placeholders or {}
        if key == "quick_response_unsupported":
            assert placeholders["reason"] == "the reason"
        if key == "quick_response_rejected":
            assert placeholders["code"] == str(getattr(error, "code", None))
        if key != "quick_response_device_unknown":
            assert placeholders["device"] == "Door"
        if key in (
            "quick_response_rejected",
            "quick_response_no_answer",
            "quick_response_unreachable",
        ):
            assert placeholders["station"]
    assert doorbell.plays == []


# ── helpers ─────────────────────────────────────────────────────────────────


def test_options_are_unique_names_with_the_id_as_fallback() -> None:
    """A response without a name shows its id; a repeated name gets its id appended."""
    responses = (
        QuickResponse(1, "Hello"),
        QuickResponse(2, None),
        QuickResponse(3, "Hello"),
        QuickResponse(4, ""),
    )
    assert quick_responses.option_ids(responses) == {"Hello": 1, "2": 2, "Hello (3)": 3, "4": 4}
    assert quick_responses.option_ids(None) == {}
