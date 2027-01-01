"""Tests for pan/tilt presets on a standalone T8170."""

import asyncio
import base64
import json
import logging
import time
from collections.abc import AsyncIterator
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Final

import pytest
from conftest import (
    add_entry,
    entity_id_for,
    record_states,
    set_up_warm,
    setup_entry,
    state_of,
    wait_until,
)
from eufy_home_security import (
    AccountRejectedError,
    CommandNotAppliedError,
    CommandRejectedError,
    CommandUnsupportedError,
    DeviceBusyError,
    DeviceTimeoutError,
    LiveStream,
    PresetSlotsFullError,
    PtzAction,
    PtzActionUnsupportedError,
    Station,
    StreamBroadcast,
    UnsupportedError,
    ZoomRefusal,
    ZoomRefusedError,
    redact_serial,
)
from eufy_home_security.devices import Capability, Evidence, Support
from eufy_home_security.p2p import session as session_module
from eufy_home_security.p2p.messages import STANDALONE_RECEIPT_LEN
from eufy_home_security.p2p.session import core as session_core
from eufy_home_security.station import LENS_READ_TIMEOUT, PRESET_SETTLE_SECONDS
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from eufy_home_security.testing.rtc import LICENSE, FakeRtcStation
from homeassistant.components.image import async_get_image
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed
from PIL import Image
from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)

from custom_components.eufy_home_security import (
    detections,
    history,
    preset_upload,
    presets,
    ptz,
    runtime,
    snapshots,
    still_cache,
)
from custom_components.eufy_home_security.const import (
    CONF_WEBRTC_STATIONS,
    DOMAIN,
    PRESET_CAPTURE_TIMEOUT_SECONDS,
    PRESET_REFRESH_TIMEOUT_SECONDS,
)
from custom_components.eufy_home_security.diagnostics import async_get_config_entry_diagnostics

SN = "T8170P0000000001"
# The debug line of a live view yielding the media slot, after the camera.
YIELD_REASON = "aborting, a media operation needs the station's one media slot"
FOUR_K_JPEG_PREFIX = b"\xff\xd8\xff\xc0\x00\x11\x08\x08\x70\x0f\x00"


def standalone_entry(battery: str | None = None, t: float | None = None) -> dict:
    return {
        "device_sn": SN,
        "device_type": 48,
        "device_name": "Solo",
        "parent_sn": SN,
        "device_channel": 48,
        "p2p_did": SYNTHETIC.did,
        "local_ip": SYNTHETIC.station_ip,
        "params": [
            {"param_type": 1101, "param_value": battery or "61", "update_time": t or 1.7e9},
            {"param_type": 1216, "param_value": "Solo", "update_time": t or 1.7e9},
            {"param_type": 1224, "param_value": "1", "update_time": t or 1.7e9},
            {"param_type": 1142, "param_value": "-27", "update_time": t or 1.7e9},
            {"param_type": 1131, "param_value": "1", "update_time": t or 1.7e9},
        ],
    }


def _state(hass: HomeAssistant, entity_id: str) -> State:
    """The entity's state object; fails when it has none."""
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state


def _registry_entry(hass: HomeAssistant, entity_id: str) -> er.RegistryEntry:
    """The entity's registry entry; fails when it is not registered."""
    entry = er.async_get(hass).async_get(entity_id)
    assert entry is not None, entity_id
    return entry


@pytest.fixture
async def fake_station():
    s = FakeStation(
        serial=SN,
        cipher_id=98,
        receipt_len=STANDALONE_RECEIPT_LEN,
        guard_mode=1,
        params={
            48: {1224: "1", 1101: "61", 1142: "-27", 1131: "1"},
            255: {1216: "Solo"},
        },
    )
    await s.start()
    yield s
    s.stop()


@pytest.fixture
def fake_cloud(fake_station):
    return FakeCloud(
        devices=[standalone_entry()],
        owner_ids={SN: fake_station.account_id},
        cipher_keys={SN: fake_station.ecc_private_key_hex},
    )


@pytest.fixture(autouse=True)
def slot_read_only_refresh(request, monkeypatch):
    """Refresh presets reads the slots and captures none, unless the test asks for the
    ``recapture`` fixture: most tests press it only to get the slot entities."""
    if "recapture" in request.fixturenames:
        return

    async def no_recapture(self, station, device_sn, indexes) -> None:
        return None

    monkeypatch.setattr(presets.PresetManager, "_async_recapture", no_recapture)


@pytest.fixture
def recapture(fast_settle) -> None:
    """Refresh presets captures every enabled slot, as in production."""


@pytest.fixture
def fast_settle(monkeypatch):
    orig = Station.async_preset_image
    monkeypatch.setattr(
        Station,
        "async_preset_image",
        lambda self, sn, preset, **kw: orig(self, sn, preset, settle=0.2),
    )


async def test_a_cold_cache_gives_a_ptz_camera_only_the_refresh_presets_button(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    entry = await set_up_warm(hass, seed_warm_cache)

    button_id = entity_id_for(hass, "button", SN, "refresh_presets")
    assert button_id is not None
    assert state_of(hass, button_id) != "unavailable"

    registry = er.async_get(hass)
    entry_reg = _registry_entry(hass, button_id)
    assert entry_reg.entity_category == "config"

    assert not any("preset" in entity_id for entity_id in hass.states.async_entity_ids("image"))

    assert not any(
        "_preset_" in entity.unique_id
        for entity in registry.entities.values()
        if entity.platform == DOMAIN
    )
    assert fake_station.conn_inits == 0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


# A media cap sits above the library's worst case by at most this much.
CAP_MARGIN = 5.0


def _after_a_live_stop() -> float:
    """The library's worst case for a preset recipe sent while a live stop is pending: the
    stop's receipt wait, then the recipe's result wait from its send. A busy answer is sent
    once more only within the resend window of the call, which the stop wait is part of, and
    a notify-answered recipe's request timeout also runs from the call: both end inside it."""
    stop = session_module.MEDIA_STOP_RECEIPT_WAIT
    result = session_module.COMMAND_RESULT_TIMEOUT
    assert session_core.RESULT_RESEND_WINDOW <= stop
    assert session_module.REQUEST_TIMEOUT <= stop + result
    return stop + result


def _reread() -> float:
    """The library's worst case for the preset re-read on a running stream (no stop
    pending): the request timeout from the call, which covers a busy answer within the
    resend window and its resend's result wait."""
    resend = session_core.RESULT_RESEND_WINDOW + session_module.COMMAND_RESULT_TIMEOUT
    assert resend <= session_module.REQUEST_TIMEOUT
    return session_module.REQUEST_TIMEOUT


@pytest.mark.real_library_waits
def test_the_slot_read_cap_covers_the_librarys_stop_receipt_wait_and_query() -> None:
    """At the real constants: the library's wait for a pending live stop's receipt and
    one slot query, its busy resend included, fit under the cap, a few seconds below it."""
    assert PRESET_REFRESH_TIMEOUT_SECONDS == 44
    bound = _after_a_live_stop()
    assert 0 < PRESET_REFRESH_TIMEOUT_SECONDS - bound <= CAP_MARGIN


@pytest.mark.real_library_waits
def test_the_preset_capture_cap_covers_the_stop_receipt_wait_and_the_reread() -> None:
    """At the real constants: the go-to after a pending live stop, on a multi-camera open
    behind a HomeBase 3 the lens read (its timeout and the parameter settle), the preset
    stream's drain and first frame (the settle falls inside it), then the preset re-read
    on that stream (no stop pending), busy resends included, fit under the cap, a few
    seconds below it."""
    assert PRESET_CAPTURE_TIMEOUT_SECONDS == 109
    assert PRESET_SETTLE_SECONDS <= session_module.MEDIA_LIVE_FIRST_FRAME_TIMEOUT
    bound = (
        _after_a_live_stop()
        + LENS_READ_TIMEOUT
        + session_module.PARAM_SETTLE
        + session_module.MEDIA_DRAIN_MAX
        + session_module.MEDIA_LIVE_FIRST_FRAME_TIMEOUT
        + _reread()
    )
    assert 0 < PRESET_CAPTURE_TIMEOUT_SECONDS - bound <= CAP_MARGIN


@pytest.mark.parametrize("job", ["capture", "refresh"])
async def test_each_preset_job_is_cut_at_its_own_cap(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_settle,
    monkeypatch,
    caplog,
    job: str,
):
    """A preset capture is bounded by PRESET_CAPTURE_TIMEOUT_SECONDS and a slot read by
    PRESET_REFRESH_TIMEOUT_SECONDS: a library call that never returns ends at its own cap."""
    entry = await set_up_warm(hass, seed_warm_cache)
    refresh = entity_id_for(hass, "button", SN, "refresh_presets")
    await hass.services.async_call("button", "press", {"entity_id": refresh}, blocking=True)
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    async def never(*_args: object, **_kwargs: object) -> None:
        await asyncio.Event().wait()

    short, long = 0.2, 30.0
    capture = job == "capture"
    monkeypatch.setattr(presets, "PRESET_CAPTURE_TIMEOUT_SECONDS", short if capture else long)
    monkeypatch.setattr(presets, "PRESET_REFRESH_TIMEOUT_SECONDS", long if capture else short)
    monkeypatch.setattr(
        Station, "async_preset_image" if capture else "async_refresh_presets", never
    )
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")
    target = entity_id_for(hass, "button", SN, "preset_1_capture") if capture else refresh
    await hass.services.async_call("button", "press", {"entity_id": target}, blocking=True)
    needle = "Preset 1 of" if capture else "Refresh presets of"
    await wait_until(
        lambda: any(
            needle in r.getMessage() and "failed" in r.getMessage() for r in caplog.records
        ),
        timeout=3,
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_refresh_presets_reads_the_slots_once_and_adds_the_entities(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    entry = await set_up_warm(hass, seed_warm_cache)
    button_id = entity_id_for(hass, "button", SN, "refresh_presets")

    await hass.services.async_call("button", "press", {"entity_id": button_id}, blocking=True)

    await wait_until(
        lambda: any(p.get("commandType") == 6034 for p in fake_station.doorbell_payloads)
    )

    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    assert fake_station.conn_inits >= 1
    assert sum(1 for p in fake_station.doorbell_payloads if p.get("commandType") == 6034) == 1

    for i in (0, 1, 2):
        img_id = entity_id_for(hass, "image", SN, f"preset_{i}_image")
        btn_id = entity_id_for(hass, "button", SN, f"preset_{i}_capture")
        assert img_id is not None
        assert btn_id is not None
        assert state_of(hass, img_id) == "unknown"
        assert state_of(hass, btn_id) != "unavailable"
        assert (
            _registry_entry(hass, img_id).device_id
            == _registry_entry(hass, entity_id_for(hass, "camera", SN, "camera")).device_id
        )

    for i in range(3, 10):
        assert registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_{i}_image") is None
        assert registry.async_get_entity_id("button", DOMAIN, f"{SN}_preset_{i}_capture") is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_cached_slots_give_the_entities_at_setup_without_a_wake(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    entry = await set_up_warm(hass, seed_warm_cache)
    button_id = entity_id_for(hass, "button", SN, "refresh_presets")
    await hass.services.async_call("button", "press", {"entity_id": button_id}, blocking=True)

    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    conn_inits_before = fake_station.conn_inits

    entry2 = add_entry(hass)
    await setup_entry(hass, entry2)
    await hass.async_block_till_done()

    for i in (0, 1, 2):
        img_id = entity_id_for(hass, "image", SN, f"preset_{i}_image")
        btn_id = entity_id_for(hass, "button", SN, f"preset_{i}_capture")
        assert img_id is not None
        assert btn_id is not None

    assert fake_station.conn_inits == conn_inits_before

    assert await hass.config_entries.async_unload(entry2.entry_id)
    await hass.async_block_till_done()


async def test_a_capture_press_shows_the_preset_image(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, fast_settle
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    button_1 = entity_id_for(hass, "button", SN, "preset_1_capture")

    t0 = time.monotonic()
    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)
    assert time.monotonic() - t0 < 1.0

    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()

    assert fake_station.preset_gotos == [1]

    dt = datetime.fromisoformat(state_of(hass, image_1))
    assert dt.tzinfo is not None

    img = await async_get_image(hass, image_1)
    assert img.content_type == "image/jpeg"
    assert img.content.startswith(FOUR_K_JPEG_PREFIX)

    state = _state(hass, image_1)
    assert state.attributes.get("preset_index") == 1

    assert state_of(hass, entity_id_for(hass, "image", SN, "preset_0_image")) == "unknown"
    assert state_of(hass, entity_id_for(hass, "image", SN, "preset_2_image")) == "unknown"

    assert entry.runtime_data.presets.image_for(SN, 1) is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_busy_go_to_is_sent_once_more_at_once_and_the_capture_lands(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, fast_settle
):
    """A camera still moving answers the go-to with code 1: the library sends it once more at
    once, the second answer stands, and the preset image is captured."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()
    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    button_1 = entity_id_for(hass, "button", SN, "preset_1_capture")

    answered: list[float] = []
    codes = iter([1])

    def busy_once() -> int:
        answered.append(time.monotonic())
        return next(codes, 0)

    fake_station.doorbell_receipt_code = busy_once
    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()

    gotos = [p for p in fake_station.doorbell_payloads if p.get("commandType") == 6035]
    assert [p["data"]["value"] for p in gotos] == [1, 1]
    assert fake_station.preset_gotos == [1]  # only the resend was taken
    assert answered[1] - answered[0] < 1.0  # at once, no pause before the resend
    img = await async_get_image(hass, image_1)
    assert img.content.startswith(FOUR_K_JPEG_PREFIX)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_preset_image_and_its_time_come_back_after_a_restart(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, fast_settle
):
    """A reload shows the captured preset image and its time again, with no wake."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    button_1 = entity_id_for(hass, "button", SN, "preset_1_capture")
    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()
    taken = state_of(hass, image_1)
    shown = (await async_get_image(hass, image_1)).content
    cached = still_cache.cache_dir(hass, entry.entry_id) / f"{SN}.preset_1.jpg"
    await wait_until(cached.exists)
    conn_inits = fake_station.conn_inits

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert state_of(hass, image_1) == taken
    assert (await async_get_image(hass, image_1)).content == shown
    assert state_of(hass, entity_id_for(hass, "image", SN, "preset_0_image")) == "unknown"
    assert fake_station.conn_inits == conn_inits
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_preset_image_is_kept_in_the_history_named_by_its_preset(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, fast_settle
):
    """The captured preset image is a history file ending in ``_preset_1.jpg``."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    button_1 = entity_id_for(hass, "button", SN, "preset_1_capture")
    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    shown = (await async_get_image(hass, image_1)).content
    root = history.history_dir(hass)

    def saved() -> list[Path]:
        return list(root.rglob("*_preset_1.jpg")) if root.is_dir() else []

    await wait_until(lambda: bool(saved()))
    assert [path.read_bytes() for path in saved()] == [shown]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_second_preset_while_one_runs_is_refused_and_nothing_is_sent(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, fast_settle
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    button_1 = entity_id_for(hass, "button", SN, "preset_1_capture")
    button_2 = entity_id_for(hass, "button", SN, "preset_2_capture")

    states_1 = record_states(hass, button_1)
    states_2 = record_states(hass, button_2)

    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)
    await wait_until(lambda: fake_station.preset_gotos == [1])

    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call("button", "press", {"entity_id": button_2}, blocking=True)
    assert exc.value.translation_key == "capture_in_progress"

    await wait_until(lambda: state_of(hass, image_1) != "unknown")
    await hass.async_block_till_done()

    assert fake_station.preset_gotos == [1]
    assert "unavailable" not in states_1 and "unavailable" not in states_2
    assert state_of(hass, entity_id_for(hass, "image", SN, "preset_2_image")) == "unknown"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_same_preset_pressed_twice_joins_one_capture(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, fast_settle
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    button_1 = entity_id_for(hass, "button", SN, "preset_1_capture")
    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")

    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)
    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)

    await wait_until(lambda: state_of(hass, image_1) != "unknown")
    await hass.async_block_till_done()

    assert sum(1 for p in fake_station.doorbell_payloads if p.get("commandType") == 6035) == 1
    assert fake_station.preset_gotos == [1]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_capture_live_image_while_a_preset_holds_the_camera_is_refused(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, fast_settle
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    button_1 = entity_id_for(hass, "button", SN, "preset_1_capture")
    live_button = entity_id_for(hass, "button", SN, "capture_live_image")
    camera_id = entity_id_for(hass, "camera", SN, "camera")

    camera_states = record_states(hass, camera_id)

    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)
    await wait_until(lambda: fake_station.preset_gotos == [1])

    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call("button", "press", {"entity_id": live_button}, blocking=True)
    assert exc.value.translation_key == "capture_in_progress"

    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    await wait_until(lambda: state_of(hass, image_1) != "unknown")
    await hass.async_block_till_done()

    assert "unavailable" not in camera_states
    assert len(fake_station.live_opens) == 1

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_presets_changed_adds_a_new_slot_and_unavailables_a_removed_one(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    fake_station.preset_points[2]["enable"] = 0
    fake_station.preset_points[5]["enable"] = 1

    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )

    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_5_image") is not None
    )
    await hass.async_block_till_done()

    assert state_of(hass, entity_id_for(hass, "image", SN, "preset_5_image")) != "unavailable"
    assert state_of(hass, entity_id_for(hass, "button", SN, "preset_5_capture")) != "unavailable"

    assert state_of(hass, entity_id_for(hass, "image", SN, "preset_2_image")) == "unavailable"
    assert state_of(hass, entity_id_for(hass, "button", SN, "preset_2_capture")) == "unavailable"

    assert registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    assert registry.async_get_entity_id("button", DOMAIN, f"{SN}_preset_2_capture") is not None

    assert state_of(hass, entity_id_for(hass, "image", SN, "preset_0_image")) != "unavailable"
    assert state_of(hass, entity_id_for(hass, "image", SN, "preset_1_image")) != "unavailable"

    assert sum(1 for p in fake_station.doorbell_payloads if p.get("commandType") == 6034) == 2

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_capture_preset_action_targets_the_camera(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, fast_settle
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    assert hass.services.has_service(DOMAIN, "capture_preset")

    camera_id = entity_id_for(hass, "camera", SN, "camera")
    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")

    await hass.services.async_call(
        DOMAIN, "capture_preset", {"entity_id": camera_id, "preset": 1}, blocking=True
    )
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()

    assert fake_station.preset_gotos == [1]

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN, "capture_preset", {"entity_id": camera_id, "preset": 7}, blocking=True
        )

    assert exc.value.translation_key == "preset_not_set"
    assert fake_station.preset_gotos == [1]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_failed_preset_capture_keeps_the_previous_image(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_settle,
    monkeypatch,
    caplog,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    button_1 = entity_id_for(hass, "button", SN, "preset_1_capture")

    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()

    prev_state = state_of(hass, image_1)
    prev_image = entry.runtime_data.presets.image_for(SN, 1)

    # The integration's seam is the public async_preset_image; the next capture fails
    # the way a stream that ends before the camera settles does.
    from eufy_home_security import DeviceTimeoutError

    async def _timed_out(self, sn, preset, **kw):
        raise DeviceTimeoutError("the stream ended before the camera settled")

    monkeypatch.setattr(Station, "async_preset_image", _timed_out)

    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)
    await wait_until(lambda: "DeviceTimeoutError" in caplog.text, timeout=15)
    await hass.async_block_till_done()

    assert state_of(hass, image_1) == prev_state
    assert entry.runtime_data.presets.image_for(SN, 1) == prev_image

    assert not any(
        record.levelno == logging.ERROR
        for record in caplog.records
        if record.name.startswith("custom_components.eufy_home_security")
    )
    assert fake_station.preset_gotos == [1]  # the failed capture sent nothing

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_diagnostics_list_the_preset_slots_by_index_only(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    from custom_components.eufy_home_security import diagnostics

    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)

    stations = result.get("stations", {})
    assert len(stations) == 1
    station_dict = next(iter(stations.values()))

    presets = station_dict.get("presets", {})
    assert len(presets) == 1

    preset_info = next(iter(presets.values()))
    assert preset_info == {"count": 10, "enabled": [0, 1, 2]}

    assert SN not in json.dumps(result)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_preset_capture_that_fails_while_the_session_is_replaced_names_the_session(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_settle,
    monkeypatch,
    caplog,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    button_1 = entity_id_for(hass, "button", SN, "preset_1_capture")

    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()

    prev_state = state_of(hass, image_1)
    prev_image = entry.runtime_data.presets.image_for(SN, 1)

    built_clients[-1].cache.set_replaced()

    from eufy_home_security import SessionReplacedError, Station

    # What the library raises for a camera it cannot wake while the session is
    # latched; the integration names the session from the error.
    async def _unreachable(self, sn, preset, **kw):
        raise SessionReplacedError()

    monkeypatch.setattr(Station, "async_preset_image", _unreachable)

    import logging

    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)
    await wait_until(lambda: "SessionReplacedError" in caplog.text, timeout=15)
    await hass.async_block_till_done()

    failed_record = next(r for r in reversed(caplog.records) if "SessionReplacedError" in r.message)
    assert "session" in failed_record.message
    assert "Repairs" in failed_record.message

    assert state_of(hass, image_1) == prev_state
    assert entry.runtime_data.presets.image_for(SN, 1) == prev_image

    error_records = [
        r
        for r in caplog.records
        if r.levelno >= logging.ERROR and r.name.startswith("custom_components.eufy_home_security")
    ]
    assert not error_records

    assert "login" not in fake_cloud.calls
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_preset_capture_makes_the_live_stream_yield_the_media_slot(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_settle,
    monkeypatch,
    hass_client_no_auth,
    caplog,
):
    """A preset capture ends the camera's own live view, then runs.

    A standalone camera carries one stream on its station session, and a preset
    capture opens live video, so the library names this camera as the slot's holder
    and its live view yields: the viewer's response ends normally and the capture
    succeeds.
    """
    import asyncio
    import logging
    from urllib.parse import urlparse

    from homeassistant.components.camera import async_get_stream_source

    entry = await set_up_warm(hass, seed_warm_cache)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()

    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    button_1 = entity_id_for(hass, "button", SN, "preset_1_capture")
    camera_id = entity_id_for(hass, "camera", SN, "camera")

    client = await hass_client_no_auth()
    url = await async_get_stream_source(hass, camera_id)
    assert url is not None
    response = await client.get(urlparse(url)._replace(scheme="", netloc="").geturl())
    assert response.status == 200
    await wait_until(lambda: fake_station.streaming, timeout=20)

    caplog.clear()
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")

    await hass.services.async_call("button", "press", {"entity_id": button_1}, blocking=True)
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=20)
    await hass.async_block_till_done()

    assert entry.runtime_data.presets.image_for(SN, 1) is not None
    assert [r.getMessage() for r in caplog.records if "aborting" in r.getMessage()] == [
        f"Live stream of {redact_serial(SN)}: {YIELD_REASON}"
    ]

    # The viewer saw a normal end of stream: no traceback, no 500, no ERROR record.
    async with asyncio.timeout(10):
        await response.content.read()
    assert response.status == 200
    assert [
        r
        for r in caplog.records
        if r.levelno >= logging.ERROR and r.name.startswith("custom_components.eufy_home_security")
    ] == []

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_live_capture_of_a_standalone_camera_ends_its_own_live_view(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
    caplog,
):
    """A standalone camera has one stream: a "Capture live image" press ends its view first."""
    import asyncio
    from urllib.parse import urlparse

    from homeassistant.components.camera import async_get_stream_source

    entry = await set_up_warm(hass, seed_warm_cache)
    camera_id = entity_id_for(hass, "camera", SN, "camera")
    client = await hass_client_no_auth()
    url = await async_get_stream_source(hass, camera_id)
    assert url is not None
    response = await client.get(urlparse(url)._replace(scheme="", netloc="").geturl())
    assert response.status == 200
    await wait_until(lambda: fake_station.streaming, timeout=20)

    caplog.clear()
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "capture_live_image")},
        blocking=True,
    )
    await wait_until(lambda: entry.runtime_data.snapshots.source_for(SN) == "live", timeout=20)

    assert [r.getMessage() for r in caplog.records if "aborting" in r.getMessage()] == [
        f"Live stream of {redact_serial(SN)}: {YIELD_REASON}"
    ]
    async with asyncio.timeout(10):
        await response.content.read()
    assert response.status == 200

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def _read_slots(hass: HomeAssistant) -> None:
    """Press Refresh presets and wait until the slot entities exist."""
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_2_image") is not None
    )
    await hass.async_block_till_done()


async def _select_default(hass: HomeAssistant, option: str) -> None:
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id_for(hass, "select", SN, "default_preset"), "option": option},
        blocking=True,
    )


async def test_a_cold_cache_gives_the_default_preset_select_without_a_wake(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    """The select exists from setup, knows nothing, and never wakes the camera to learn."""
    entry = await set_up_warm(hass, seed_warm_cache)

    select_id = entity_id_for(hass, "select", SN, "default_preset")
    assert select_id is not None
    assert _registry_entry(hass, select_id).entity_category == "config"
    state = _state(hass, select_id)
    assert state.state == "unknown"
    assert state.attributes["options"] == []
    assert fake_station.conn_inits == 0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_default_preset_select_follows_the_slots_read(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    """Options are the enabled slots, the value is the library's default, both from reads."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    select_id = entity_id_for(hass, "select", SN, "default_preset")

    state = _state(hass, select_id)
    assert state.attributes["options"] == ["0", "1", "2"]
    assert state.state == "0"

    fake_station.preset_points[5]["enable"] = 1
    for point in fake_station.preset_points:
        point["isdefault"] = int(point["index"] == 5)
    await _read_slots(hass)
    await wait_until(lambda: state_of(hass, select_id) == "5")

    assert _state(hass, select_id).attributes["options"] == ["0", "1", "2", "5"]
    assert fake_station.default_preset_sets == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_selecting_a_default_preset_writes_it_and_shows_the_read_back(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    select_id = entity_id_for(hass, "select", SN, "default_preset")

    await _select_default(hass, "2")
    await hass.async_block_till_done()

    assert fake_station.default_preset_sets == [(2, 0)]
    assert fake_station.preset_gotos == [2]
    assert state_of(hass, select_id) == "2"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_default_preset_outside_the_options_is_refused_and_nothing_is_sent(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)

    with pytest.raises(ServiceValidationError):
        await _select_default(hass, "7")

    assert fake_station.default_preset_sets == []
    assert fake_station.preset_gotos == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_default_preset_while_a_capture_holds_the_camera_is_refused(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, fast_settle
):
    """The write would turn the camera away from the view being captured: nothing is sent."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    select_id = entity_id_for(hass, "select", SN, "default_preset")
    states = record_states(hass, select_id)

    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "preset_1_capture")},
        blocking=True,
    )
    await wait_until(lambda: fake_station.preset_gotos == [1])

    with pytest.raises(HomeAssistantError) as exc:
        await _select_default(hass, "2")
    assert exc.value.translation_key == "capture_in_progress"

    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()

    assert fake_station.default_preset_sets == []
    assert fake_station.preset_gotos == [1]
    assert state_of(hass, select_id) == "0"
    assert "unavailable" not in states

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (CommandRejectedError(1350, -502), "default_preset_needs_confirmation"),
        (CommandNotAppliedError(1350), "setting_not_applied"),
        # -104: the station does not accept the account the command was sent under.
        (AccountRejectedError(1350, -104), "account_rejected"),
        (DeviceTimeoutError("no answer"), "on_demand_unreachable"),
        (DeviceBusyError("busy"), "capture_in_progress"),
        (UnsupportedError("preset 2 is not set"), "preset_not_set"),
        (CommandUnsupportedError(1350, -108), "ptz_command_not_handled"),
        (
            PtzActionUnsupportedError("no default", action=PtzAction.SET_DEFAULT),
            "preset_default_unsupported",
        ),
    ],
)
async def test_a_failed_default_preset_write_keeps_the_value_and_says_why(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    monkeypatch,
    error,
    translation_key,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    select_id = entity_id_for(hass, "select", SN, "default_preset")
    calls: list[tuple[str, int, dict]] = []

    async def _fails(self, sn, preset, **kw):
        calls.append((sn, preset, kw))
        raise error

    monkeypatch.setattr(Station, "async_set_default_preset", _fails)

    with pytest.raises(HomeAssistantError) as exc:
        await _select_default(hass, "2")

    assert exc.value.translation_key == translation_key
    # A -502 is never answered with confirm=True on the user's behalf.
    assert calls == [(SN, 2, {})]
    assert state_of(hass, select_id) == "0"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def fast_pan_tilt(monkeypatch):
    orig = Station.async_pan_tilt
    monkeypatch.setattr(
        Station,
        "async_pan_tilt",
        lambda self, sn, direction, **kw: orig(self, sn, direction, settle=0),
    )


@pytest.mark.parametrize(
    ("key", "rotate_type"),
    # the camera's rotate_type: 1 turns left, 2 right, 3 up, 4 down
    [("pan_left", 1), ("pan_right", 2), ("tilt_up", 3), ("tilt_down", 4)],
)
async def test_a_pan_tilt_button_moves_the_camera_one_step(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_pan_tilt,
    key,
    rotate_type,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    button_id = entity_id_for(hass, "button", SN, key)
    assert button_id is not None
    assert _registry_entry(hass, button_id).entity_category is None

    await hass.services.async_call("button", "press", {"entity_id": button_id}, blocking=True)

    assert fake_station.pan_tilts == [rotate_type]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_pan_tilt_step_while_a_capture_holds_the_camera_is_refused(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_settle,
    fast_pan_tilt,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    left = entity_id_for(hass, "button", SN, "pan_left")
    states = record_states(hass, left)

    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "preset_1_capture")},
        blocking=True,
    )
    await wait_until(lambda: fake_station.preset_gotos == [1])

    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call("button", "press", {"entity_id": left}, blocking=True)
    assert exc.value.translation_key == "capture_in_progress"

    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()

    assert fake_station.pan_tilts == []
    assert "unavailable" not in states

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (CommandRejectedError(1700, 1), "pan_tilt_not_applied"),
        # -104: the station does not accept the account the command was sent under.
        (AccountRejectedError(1700, -104), "account_rejected"),
        (CommandUnsupportedError(1700, -108), "ptz_command_not_handled"),
        (DeviceTimeoutError("no answer"), "on_demand_unreachable"),
        (DeviceBusyError("busy"), "capture_in_progress"),
    ],
)
async def test_a_failed_pan_tilt_step_says_why(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    monkeypatch,
    error,
    translation_key,
):
    entry = await set_up_warm(hass, seed_warm_cache)

    async def _fails(self, sn, direction, **kw):
        raise error

    monkeypatch.setattr(Station, "async_pan_tilt", _fails)

    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": entity_id_for(hass, "button", SN, "tilt_up")},
            blocking=True,
        )
    assert exc.value.translation_key == translation_key

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _live_opens(station: FakeStation) -> int:
    return len(station.live_opens)


async def _select_live(hass: HomeAssistant, option: str) -> None:
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id_for(hass, "select", SN, "live_preset"), "option": option},
        blocking=True,
    )


async def _watch(hass: HomeAssistant, client, fake_station: FakeStation):
    """Open the camera's live stream URL and wait until the camera streams."""
    from urllib.parse import urlparse

    from homeassistant.components.camera import async_get_stream_source

    url = await async_get_stream_source(hass, entity_id_for(hass, "camera", SN, "camera"))
    assert url is not None
    response = await client.get(urlparse(url)._replace(scheme="", netloc="").geturl())
    assert response.status == 200
    await wait_until(lambda: fake_station.streaming, timeout=20)
    return response


async def _read_some(response, n: int = 188) -> bytes:
    import asyncio

    async with asyncio.timeout(10):
        return await response.content.readexactly(n)


async def test_the_live_view_preset_select_offers_the_camera_default_and_the_set_slots(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    """The select exists from setup, wakes nothing, and lists the slots once read."""
    entry = await set_up_warm(hass, seed_warm_cache)
    select_id = entity_id_for(hass, "select", SN, "live_preset")
    assert select_id is not None
    assert _registry_entry(hass, select_id).entity_category is None
    state = _state(hass, select_id)
    assert state.state == "camera_default"
    assert state.attributes["options"] == ["camera_default"]
    assert fake_station.conn_inits == 0

    await _read_slots(hass)
    await wait_until(
        lambda: _state(hass, select_id).attributes["options"] == ["camera_default", "0", "1", "2"]
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_live_view_preset_chosen_with_no_viewer_sends_nothing_and_the_view_opens_there(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    select_id = entity_id_for(hass, "select", SN, "live_preset")

    await _select_live(hass, "2")
    assert state_of(hass, select_id) == "2"
    assert fake_station.preset_gotos == []
    assert _live_opens(fake_station) == 0

    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)

    assert fake_station.preset_gotos == [2]
    assert fake_station.gotos_while_streaming == [False]
    assert _live_opens(fake_station) == 1

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_camera_default_opens_the_live_view_with_no_turn(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)

    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)

    assert fake_station.preset_gotos == []

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_changing_the_live_view_preset_while_watching_turns_the_running_view(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
):
    """One go-to during the stream; the view keeps running and is not reopened."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    select_id = entity_id_for(hass, "select", SN, "live_preset")
    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)

    await _select_live(hass, "1")

    assert fake_station.preset_gotos == [1]
    assert fake_station.gotos_while_streaming == [True]
    assert state_of(hass, select_id) == "1"
    assert await _read_some(response, 188 * 4)
    assert fake_station.streaming
    assert _live_opens(fake_station) == 1

    await _select_live(hass, "camera_default")

    assert fake_station.preset_gotos == [1, 0]
    assert fake_station.gotos_while_streaming == [True, True]
    assert state_of(hass, select_id) == "camera_default"
    assert _live_opens(fake_station) == 1

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (DeviceBusyError("busy"), "capture_in_progress"),
        (UnsupportedError("preset 1 is not set"), "preset_not_set"),
        (CommandUnsupportedError(1700, -108), "ptz_command_not_handled"),
        (CommandRejectedError(1700, 1), "setting_rejected"),
        # -104: the station does not accept the account the command was sent under.
        (AccountRejectedError(1700, -104), "account_rejected"),
    ],
)
async def test_a_failed_turn_while_watching_keeps_the_choice_and_says_why(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
    monkeypatch,
    error,
    translation_key,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    select_id = entity_id_for(hass, "select", SN, "live_preset")
    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)

    async def _fails(self, sn, preset, **kw):
        raise error

    monkeypatch.setattr(Station, "async_goto_preset", _fails)

    with pytest.raises(HomeAssistantError) as exc:
        await _select_live(hass, "1")
    assert exc.value.translation_key == translation_key
    assert state_of(hass, select_id) == "camera_default"
    assert fake_station.streaming

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_live_view_preset_survives_a_reload(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    select_id = entity_id_for(hass, "select", SN, "live_preset")
    await _select_live(hass, "2")

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert state_of(hass, select_id) == "2"
    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)
    assert fake_station.preset_gotos == [2]

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_removed_slot_resets_the_live_view_preset_to_the_camera_default(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
):
    """A choice the camera does not have opens at the default, never fails the view."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    select_id = entity_id_for(hass, "select", SN, "live_preset")
    await _select_live(hass, "2")

    fake_station.preset_points[2]["enable"] = 0
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "refresh_presets")},
        blocking=True,
    )
    await wait_until(lambda: state_of(hass, select_id) == "camera_default")
    assert _state(hass, select_id).attributes["options"] == ["camera_default", "0", "1"]

    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)
    assert fake_station.preset_gotos == []

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def _set_zoom(hass: HomeAssistant, value: float) -> None:
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id_for(hass, "number", SN, "live_zoom"), "value": value},
        blocking=True,
    )


async def test_the_live_view_zoom_is_a_primary_slider_that_wakes_nothing(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    entry = await set_up_warm(hass, seed_warm_cache)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    assert zoom_id is not None
    assert _registry_entry(hass, zoom_id).entity_category is None
    state = _state(hass, zoom_id)
    assert float(state.state) == 1.0
    assert (state.attributes["min"], state.attributes["max"], state.attributes["step"]) == (
        1.0,
        12.0,
        0.5,
    )
    assert state.attributes["mode"] == "slider"
    assert fake_station.conn_inits == 0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_zoom_chosen_with_no_viewer_sends_nothing_and_the_view_opens_zoomed(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")

    await _set_zoom(hass, 3)
    assert float(state_of(hass, zoom_id)) == 3.0
    assert fake_station.zoom_writes == []
    assert _live_opens(fake_station) == 0

    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)

    assert fake_station.zoom_writes == [3.0]
    assert _live_opens(fake_station) == 1

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_zooming_while_watching_zooms_the_running_view(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)
    assert fake_station.zoom_writes == []

    await _set_zoom(hass, 2.5)

    assert fake_station.zoom_writes == [2.5]
    assert float(state_of(hass, zoom_id)) == 2.5
    assert await _read_some(response, 188 * 4)
    assert _live_opens(fake_station) == 1

    await _set_zoom(hass, 1)
    assert fake_station.zoom_writes == [2.5, 1.0]

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (DeviceBusyError("busy"), "capture_in_progress"),
        (UnsupportedError("dual view"), "zoom_needs_single_view"),
        (ZoomRefusedError("x", reason=ZoomRefusal.NO_ZOOM), "zoom_unsupported"),
        (ZoomRefusedError("x", reason=ZoomRefusal.DUAL_VIEW), "zoom_needs_single_view"),
        (
            ZoomRefusedError("x", reason=ZoomRefusal.UNREADABLE_VIEW_MODE),
            "zoom_needs_single_view",
        ),
        (ZoomRefusedError("x", reason=ZoomRefusal.FIXED_LENS_VIEW), "zoom_fixed_lens_view"),
        (CommandUnsupportedError(1350, -108), "ptz_command_not_handled"),
        (CommandRejectedError(1350, 1), "setting_rejected"),
    ],
)
async def test_a_failed_zoom_while_watching_keeps_the_zoom_and_says_why(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
    monkeypatch,
    error,
    translation_key,
):
    """A refusal or failure of the send itself keeps the zoom and is mapped; a
    ``ZoomRefusedError`` (the camera's state changed after the up-front check) by its
    ``reason``."""
    entry = await set_up_warm(hass, seed_warm_cache)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)

    async def _fails(self, sn, zoom):
        raise error

    monkeypatch.setattr(Station, "async_set_zoom", _fails)

    with pytest.raises(HomeAssistantError) as exc:
        await _set_zoom(hass, 4)
    assert exc.value.translation_key == translation_key
    assert float(state_of(hass, zoom_id)) == 1.0
    assert fake_station.streaming

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _as_product(fake_cloud: FakeCloud, product_code: str) -> None:
    """List the camera under ``product_code`` (its cloud ``device_new_pn``)."""
    fake_cloud.devices[0]["device_new_pn"] = product_code


@pytest.mark.parametrize(("product_code", "largest"), [("T8170", 12.0), ("T8170E", 3.0)])
async def test_the_live_view_zoom_slider_ends_at_the_models_largest_zoom(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    product_code,
    largest,
):
    """The slider's top is ``Station.max_zoom``: the app's largest zoom for a T8170E,
    the hardware-verified range for the T8170 itself."""
    _as_product(fake_cloud, product_code)
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SN].station
    state = _state(hass, entity_id_for(hass, "number", SN, "live_zoom"))

    assert station.max_zoom(SN) == largest
    assert (state.attributes["min"], state.attributes["max"]) == (1.0, largest)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_zoom_action_stops_at_the_models_largest_zoom(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    _as_product(fake_cloud, "T8170E")
    entry = await set_up_warm(hass, seed_warm_cache)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")

    for _ in range(3):
        await _camera_action(hass, "zoom", direction="in")
    assert float(state_of(hass, zoom_id)) == 3.0
    assert fake_station.zoom_writes == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(("restored", "shown"), [("2.5", 2.5), ("3", 3.0), ("5", 1.0)])
async def test_a_restored_zoom_above_the_models_largest_is_dropped(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    restored,
    shown,
):
    """A zoom kept from a wider range (another model's) is not restored; one within the
    model's range is."""
    _as_product(fake_cloud, "T8170E")
    entry = await set_up_warm(hass, seed_warm_cache)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    mock_restore_cache(hass, [State(zoom_id, restored)])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert float(state_of(hass, zoom_id)) == shown

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("zoom", [0.5, 3.5])
async def test_a_zoom_outside_the_models_range_names_the_range(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, zoom
):
    """A zoom outside 1x to ``Station.max_zoom`` is a validation error naming that range,
    raised before the library is asked, with or without a view; the zoom stays."""
    _as_product(fake_cloud, "T8170E")
    entry = await set_up_warm(hass, seed_warm_cache)
    coordinator = entry.runtime_data.coordinators[SN]
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")

    with pytest.raises(ServiceValidationError) as exc:
        await ptz.async_set_live_zoom(coordinator, SN, zoom, "zoom")
    assert exc.value.translation_key == "zoom_out_of_range"
    assert exc.value.translation_placeholders == {"min": "1", "max": "3"}
    assert float(state_of(hass, zoom_id)) == 1.0

    await ptz.async_set_live_zoom(coordinator, SN, 3.0, "zoom")
    await hass.async_block_till_done()
    assert float(state_of(hass, zoom_id)) == 3.0
    assert fake_station.zoom_writes == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_library_value_error_in_range_is_not_reported_as_out_of_range(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
    monkeypatch,
):
    """A ``ValueError`` from the library for a zoom within the range surfaces as is."""
    entry = await set_up_warm(hass, seed_warm_cache)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)

    async def _fails(self, sn, zoom):
        raise ValueError("unrelated")

    monkeypatch.setattr(Station, "async_set_zoom", _fails)

    with pytest.raises(ValueError, match="unrelated"):
        await _set_zoom(hass, 2)
    assert float(state_of(hass, zoom_id)) == 1.0

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


_ZOOM_REFUSAL_KEYS = [
    (ZoomRefusal.NO_ZOOM, "zoom_unsupported"),
    (ZoomRefusal.DUAL_VIEW, "zoom_needs_single_view"),
    (ZoomRefusal.UNREADABLE_VIEW_MODE, "zoom_needs_single_view"),
    (ZoomRefusal.FIXED_LENS_VIEW, "zoom_fixed_lens_view"),
]


@pytest.mark.parametrize(
    ("reason", "translation_key"),
    [
        (ZoomRefusal.FIXED_LENS_VIEW, "zoom_fixed_lens_view"),
        (ZoomRefusal.DUAL_VIEW, "zoom_needs_single_view"),
    ],
)
async def test_a_refusal_of_a_camera_listing_lenses_is_named_by_its_reason(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
    monkeypatch,
    reason,
    translation_key,
):
    """The error follows ``ZoomRefusedError.reason``, not the camera's lens list: a dual-view
    refusal of a camera that lists lenses says single view."""
    _as_product(fake_cloud, "T8E00")
    entry = await set_up_warm(hass, seed_warm_cache)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)

    async def _fails(self, sn, zoom):
        raise ZoomRefusedError("refused", reason=reason)

    monkeypatch.setattr(Station, "async_set_zoom", _fails)
    monkeypatch.setattr(Station, "lenses", lambda self, sn: ("fixed", "moving"))

    with pytest.raises(HomeAssistantError) as exc:
        await _set_zoom(hass, 2)
    assert exc.value.translation_key == translation_key
    assert float(state_of(hass, zoom_id)) == 1.0

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(("reason", "translation_key"), _ZOOM_REFUSAL_KEYS)
@pytest.mark.parametrize("zoom", [2.0, 5.0])
async def test_a_refused_zoom_says_why_before_the_range_and_stores_nothing(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    monkeypatch,
    zoom,
    reason,
    translation_key,
):
    """``Station.zoom_refusal`` is asked before the range, in ``Station.async_set_zoom``'s
    order: a refused camera gets the refusal's error for a zoom in range or not, with no
    view running too, and nothing is stored or sent."""
    _as_product(fake_cloud, "T8170E")
    entry = await set_up_warm(hass, seed_warm_cache)
    coordinator = entry.runtime_data.coordinators[SN]
    sent: list[float] = []

    async def _sends(self, sn, value):
        sent.append(value)

    monkeypatch.setattr(Station, "async_set_zoom", _sends)
    monkeypatch.setattr(Station, "zoom_refusal", lambda self, sn: reason)

    with pytest.raises(HomeAssistantError) as exc:
        await ptz.async_set_live_zoom(coordinator, SN, zoom, "zoom")
    assert exc.value.translation_key == translation_key
    streams = runtime.streaming(entry)
    assert streams is not None
    assert streams.live_zoom(SN) == 1.0
    assert sent == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("reason", list(ZoomRefusal))
async def test_the_zoom_number_is_unavailable_while_the_library_refuses_zoom(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    monkeypatch,
    reason,
):
    """Unavailable while ``Station.zoom_refusal`` gives a reason, asked again at each
    coordinator update; back with its zoom once it gives None."""
    entry = await set_up_warm(hass, seed_warm_cache)
    coordinator = entry.runtime_data.coordinators[SN]
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    assert float(state_of(hass, zoom_id)) == 1.0
    refusal: list[ZoomRefusal | None] = [reason]
    monkeypatch.setattr(Station, "zoom_refusal", lambda self, sn: refusal[0])

    coordinator.async_update_listeners()
    assert state_of(hass, zoom_id) == "unavailable"

    refusal[0] = None
    coordinator.async_update_listeners()
    assert float(state_of(hass, zoom_id)) == 1.0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_camera_the_library_cannot_address_has_no_zoom_number_or_zoom_action(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, monkeypatch
):
    """``Station.zoom_refusal`` raising (no channel for the camera) reads as refused: the
    number is unavailable and the zoom action says ``zoom_unsupported``; nothing is stored
    or sent."""
    entry = await set_up_warm(hass, seed_warm_cache)
    coordinator = entry.runtime_data.coordinators[SN]
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")

    def _raises(self, sn):
        raise UnsupportedError("the cloud reports no channel")

    monkeypatch.setattr(Station, "zoom_refusal", _raises)
    coordinator.async_update_listeners()
    assert state_of(hass, zoom_id) == "unavailable"

    with pytest.raises(ServiceValidationError) as exc:
        await _camera_action(hass, "zoom", direction="in")
    assert exc.value.translation_key == "zoom_unsupported"
    streams = runtime.streaming(entry)
    assert streams is not None
    assert streams.live_zoom(SN) == 1.0
    assert fake_station.zoom_writes == []
    assert state_of(hass, zoom_id) == "unavailable"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_zoom_number_follows_the_camera_when_the_library_takes_zoom(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    """The zoom gate adds to the camera's own availability: a failed poll of a station
    reached on demand takes the number away while ``Station.zoom_refusal`` is None."""
    entry = await set_up_warm(hass, seed_warm_cache)
    coordinator = entry.runtime_data.coordinators[SN]
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    assert coordinator.station.connects_on_demand
    assert coordinator.station.zoom_refusal(SN) is None
    assert float(state_of(hass, zoom_id)) == 1.0

    coordinator.async_set_update_error(UpdateFailed("a poll timed out"))
    await hass.async_block_till_done()
    assert state_of(hass, zoom_id) == "unavailable"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_zoom_number_follows_the_zoom_gate_as_a_live_view_opens_and_closes(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
    monkeypatch,
):
    """The library's answer changes with the live views open (the fixed-lens rule), so the
    number is written again after each live open and close this integration makes, with
    no coordinator update between."""
    entry = await set_up_warm(hass, seed_warm_cache)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    opened = []
    open_live = Station.async_open_live

    async def _open_live(self, *args, **kwargs):
        stream = await open_live(self, *args, **kwargs)
        opened.append(stream)
        return stream

    # The fixed-lens rule's shape: refused while a live view the library opened is open.
    monkeypatch.setattr(Station, "async_open_live", _open_live)
    monkeypatch.setattr(
        Station,
        "zoom_refusal",
        lambda self, sn: ZoomRefusal.FIXED_LENS_VIEW if any(not s.closed for s in opened) else None,
    )
    assert float(state_of(hass, zoom_id)) == 1.0

    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)
    await wait_until(lambda: state_of(hass, zoom_id) == "unavailable", timeout=5)

    response.close()
    await wait_until(lambda: state_of(hass, zoom_id) != "unavailable", timeout=10)
    assert len(opened) == 1
    assert float(state_of(hass, zoom_id)) == 1.0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _gate_on_open_views(monkeypatch: pytest.MonkeyPatch) -> list[LiveStream]:
    """Give ``Station.zoom_refusal`` the fixed-lens rule's shape (refused while a live view
    the library opened is open); returns the streams opened."""
    opened: list[LiveStream] = []
    open_live = Station.async_open_live

    async def _open_live(self, *args, **kwargs):
        stream = await open_live(self, *args, **kwargs)
        opened.append(stream)
        return stream

    monkeypatch.setattr(Station, "async_open_live", _open_live)
    monkeypatch.setattr(
        Station,
        "zoom_refusal",
        lambda self, sn: ZoomRefusal.FIXED_LENS_VIEW if any(not s.closed for s in opened) else None,
    )
    return opened


async def _subscribe_until_end(broadcast: StreamBroadcast) -> None:
    """Subscribe to ``broadcast`` until its stream ends."""
    async for _chunk in broadcast.subscribe():
        pass


async def test_a_live_open_cancelled_while_zooming_writes_the_zoom_number_again(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, monkeypatch
):
    """An open cancelled while it sends the chosen zoom closes the stream and writes the
    number again, as a stream's normal close does."""
    opened = _gate_on_open_views(monkeypatch)
    entry = await set_up_warm(hass, seed_warm_cache)
    coordinator = entry.runtime_data.coordinators[SN]
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    await _set_zoom(hass, 3)
    sending = asyncio.Event()

    async def _held(self, sn, zoom):
        sending.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(Station, "async_set_zoom", _held)
    manager = runtime.streaming(entry)
    assert manager is not None
    broadcast = manager.broadcast(SN)
    assert broadcast is not None
    viewer = asyncio.ensure_future(_subscribe_until_end(broadcast))
    async with asyncio.timeout(10):
        await sending.wait()
    coordinator.async_update_listeners()
    assert state_of(hass, zoom_id) == "unavailable"

    await broadcast.aclose()
    await viewer
    assert len(opened) == 1
    assert opened[0].closed
    await wait_until(lambda: state_of(hass, zoom_id) != "unavailable", timeout=5)
    assert float(state_of(hass, zoom_id)) == 3.0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_live_close_that_raises_still_writes_the_zoom_number_again(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, monkeypatch
):
    """The number is written again after the stream's close even when the close raises."""
    opened = _gate_on_open_views(monkeypatch)
    entry = await set_up_warm(hass, seed_warm_cache)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    manager = runtime.streaming(entry)
    assert manager is not None
    broadcast = manager.broadcast(SN)
    assert broadcast is not None
    viewer = asyncio.ensure_future(_subscribe_until_end(broadcast))
    await wait_until(lambda: state_of(hass, zoom_id) == "unavailable", timeout=5)
    close = type(opened[0]).aclose
    failed = asyncio.Event()

    async def _close_fails(self):
        await close(self)
        failed.set()
        raise ConnectionResetError("close failed")

    with monkeypatch.context() as patch:
        patch.setattr(type(opened[0]), "aclose", _close_fails)
        await broadcast.aclose()
    await viewer
    assert failed.is_set()
    await wait_until(lambda: state_of(hass, zoom_id) != "unavailable", timeout=5)
    assert float(state_of(hass, zoom_id)) == 1.0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _zoom_data(value: float | None) -> dict[str, object]:
    """The live zoom number's stored data with ``value`` as its zoom."""
    return {
        "native_max_value": 12.0,
        "native_min_value": 1.0,
        "native_step": 0.5,
        "native_unit_of_measurement": "×",
        "native_value": value,
    }


@pytest.mark.parametrize(
    ("state", "stored", "shown"),
    [
        ("unavailable", 2.5, 2.5),
        ("2", 2.5, 2.5),
        ("unavailable", 13.0, 1.0),
        ("unavailable", 0.5, 1.0),
        ("2", None, 2.0),
    ],
)
async def test_the_zoom_is_restored_from_the_numbers_stored_data(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    state,
    stored,
    shown,
):
    """The zoom comes back from the number's stored data, which a restart while the number
    is unavailable (dual view) keeps; the state is read only without a stored zoom, and a
    zoom outside 1x to the model's largest is dropped."""
    entry = await set_up_warm(hass, seed_warm_cache)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    mock_restore_cache_with_extra_data(hass, [(State(zoom_id, state), _zoom_data(stored))])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert float(state_of(hass, zoom_id)) == shown

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_t8170_in_dual_view_has_no_zoom_until_single_view(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
):
    """The library's own dual-view refusal (param 6243 = 12) takes the zoom number away at
    the dump that reports it; the zoom action says ``zoom_needs_single_view`` and sends
    nothing. The dump that reports single view brings the number back with its zoom."""
    fake_station.params[48][6243] = "12"
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SN].station
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)
    assert float(state_of(hass, zoom_id)) == 1.0

    fake_station.send_param_dump()
    await wait_until(lambda: state_of(hass, zoom_id) == "unavailable", timeout=5)
    assert station.zoom_refusal(SN) is ZoomRefusal.DUAL_VIEW
    writes = list(fake_station.zoom_writes)

    with pytest.raises(HomeAssistantError) as exc:
        await _camera_action(hass, "zoom", direction="in")
    assert exc.value.translation_key == "zoom_needs_single_view"
    assert fake_station.zoom_writes == writes

    fake_station.params[48][6243] = "0"
    fake_station.send_param_dump()
    await wait_until(lambda: state_of(hass, zoom_id) != "unavailable", timeout=5)
    assert float(state_of(hass, zoom_id)) == 1.0

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_zoom_the_camera_refuses_at_open_does_not_fail_the_view(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
    monkeypatch,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _set_zoom(hass, 3)

    async def _fails(self, sn, zoom):
        raise UnsupportedError("dual view")

    monkeypatch.setattr(Station, "async_set_zoom", _fails)

    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_preset_choice_shows_and_keeps_that_slots_own_zoom(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
):
    """The camera applies a slot's stored zoom itself; HA sends no zoom over it."""
    fake_station.preset_points[2]["zoom"] = 3
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    await _set_zoom(hass, 5)

    await _select_live(hass, "2")
    assert float(state_of(hass, zoom_id)) == 3.0

    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)
    assert fake_station.preset_gotos == [2]
    assert fake_station.zoom_writes == []

    await _select_live(hass, "camera_default")
    assert float(state_of(hass, zoom_id)) == 1.0

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_live_view_zoom_and_preset_survive_a_reload_together(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    await _select_live(hass, "1")
    await _set_zoom(hass, 4)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert float(state_of(hass, zoom_id)) == 4.0
    assert state_of(hass, entity_id_for(hass, "select", SN, "live_preset")) == "1"
    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)
    assert fake_station.preset_gotos == [1]
    assert fake_station.zoom_writes == [4.0]

    response.close()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def _camera_action(hass: HomeAssistant, action: str, **data) -> None:
    await hass.services.async_call(
        DOMAIN,
        action,
        {"entity_id": entity_id_for(hass, "camera", SN, "camera"), **data},
        blocking=True,
    )


@pytest.mark.parametrize(
    ("direction", "rotate_type"), [("left", 1), ("right", 2), ("up", 3), ("down", 4)]
)
async def test_the_pan_tilt_action_on_the_camera_moves_one_step(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_pan_tilt,
    direction,
    rotate_type,
):
    entry = await set_up_warm(hass, seed_warm_cache)

    await _camera_action(hass, "pan_tilt", direction=direction)

    assert fake_station.pan_tilts == [rotate_type]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_goto_preset_action_turns_the_camera_and_leaves_the_view_choices(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    """A one-off turn: the camera re-parks when idle, so the next view is unchanged."""
    fake_station.preset_points[2]["zoom"] = 3
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    select_id = entity_id_for(hass, "select", SN, "live_preset")

    await _camera_action(hass, "goto_preset", preset=2)

    assert fake_station.preset_gotos == [2]
    assert float(state_of(hass, zoom_id)) == 1.0
    assert state_of(hass, select_id) == "camera_default"

    with pytest.raises(ServiceValidationError) as exc:
        await _camera_action(hass, "goto_preset", preset=7)
    assert exc.value.translation_key == "preset_not_set"
    assert fake_station.preset_gotos == [2]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        # A -108 receipt is the station's refusal of a sent command, not an unset slot.
        (CommandUnsupportedError(1700, -108), "ptz_command_not_handled"),
        (CommandRejectedError(1700, 1), "pan_tilt_not_applied"),
        # -104: the station does not accept the account the command was sent under.
        (AccountRejectedError(1700, -104), "account_rejected"),
    ],
)
async def test_a_goto_the_station_refuses_says_why(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    monkeypatch,
    error,
    translation_key,
):
    """A go-to the station answered with an error names the cause; nothing turned."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)

    async def _fails(self, sn, index, **kw):
        raise error

    monkeypatch.setattr(Station, "async_goto_preset", _fails)

    with pytest.raises(HomeAssistantError) as exc:
        await _camera_action(hass, "goto_preset", preset=2)
    assert exc.value.translation_key == translation_key

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_zoom_action_steps_the_live_view_zoom_within_its_range(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    entry = await set_up_warm(hass, seed_warm_cache)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")

    await _camera_action(hass, "zoom", direction="in")
    await _camera_action(hass, "zoom", direction="in")
    assert float(state_of(hass, zoom_id)) == 3.0
    await _camera_action(hass, "zoom", direction="out")
    assert float(state_of(hass, zoom_id)) == 2.0
    for _ in range(3):
        await _camera_action(hass, "zoom", direction="out")
    assert float(state_of(hass, zoom_id)) == 1.0
    assert fake_station.zoom_writes == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_goto_preset_action_while_watching_shows_that_slots_zoom(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
):
    fake_station.preset_points[2]["zoom"] = 3
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)

    await _camera_action(hass, "goto_preset", preset=2)

    assert fake_station.preset_gotos == [2]
    assert fake_station.gotos_while_streaming == [True]
    assert float(state_of(hass, zoom_id)) == 3.0
    assert fake_station.zoom_writes == []

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_live_view_zoom_follows_the_cameras_reports_while_watching(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
):
    """A zoom from elsewhere (the eufy app) shows; an idle reset keeps the choice."""
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SN].station
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)

    fake_station.send_zoom_report(4)
    await wait_until(lambda: float(state_of(hass, zoom_id)) == 4.0)

    response.close()
    broadcast = hass.data["eufy_home_security_streams"].broadcasts[SN]
    await wait_until(lambda: not broadcast.running, timeout=10)
    fake_station.send_zoom_report(1)
    await wait_until(lambda: station.zoom(SN) == 1.0)
    await hass.async_block_till_done()
    assert float(state_of(hass, zoom_id)) == 4.0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_cameras_1x_report_while_a_view_opens_does_not_replace_the_zoom(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
    monkeypatch,
):
    """Every open resets the camera to its slot's zoom; the chosen zoom is sent again."""
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SN].station
    zoom_id = entity_id_for(hass, "number", SN, "live_zoom")
    await _set_zoom(hass, 3)
    states = record_states(hass, zoom_id)
    orig = Station.async_open_live

    async def _open_then_reset(self, sn, **kw):
        stream = await orig(self, sn, **kw)
        fake_station.send_zoom_report(1)
        await wait_until(lambda: station.zoom(SN) == 1.0)
        return stream

    monkeypatch.setattr(Station, "async_open_live", _open_then_reset)

    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)
    await hass.async_block_till_done()

    assert fake_station.zoom_writes == [3.0]
    assert "1.0" not in states
    assert float(state_of(hass, zoom_id)) == 3.0

    response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_zoom_that_changes_the_picture_size_keeps_the_view_running(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    hass_client_no_auth,
    monkeypatch,
):
    """The broadcast follows the camera's new size; the viewer's stream carries on."""
    entry = await set_up_warm(hass, seed_warm_cache)
    response = await _watch(hass, await hass_client_no_auth(), fake_station)
    assert await _read_some(response)
    broadcast = hass.data["eufy_home_security_streams"].broadcasts[SN]
    send_video = fake_station.send_video

    def _smaller(body, **kw):
        send_video(body, **{**kw, "width": 2304, "height": 1296})

    await _set_zoom(hass, 3)
    monkeypatch.setattr(fake_station, "send_video", _smaller)
    await wait_until(lambda: broadcast.resizes == 1, timeout=10)
    assert await _read_some(response, 188 * 8)

    assert broadcast.running
    assert broadcast.size == (2304, 1296)
    assert _live_opens(fake_station) == 1
    assert fake_station.zoom_writes == [3.0]
    views = (await async_get_config_entry_diagnostics(hass, entry))["stations"]
    assert [block["live_views"] for block in views.values()] == [
        {redact_serial(SN): {"running": True, "size": "2304x1296", "size_changes": 1}}
    ]

    response.close()
    await wait_until(lambda: not broadcast.running)
    views = (await async_get_config_entry_diagnostics(hass, entry))["stations"]
    assert [block["live_views"] for block in views.values()] == [
        {redact_serial(SN): {"running": False, "size": "2304x1296", "size_changes": 1}}
    ]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def real_jpegs(monkeypatch) -> list[bytes]:
    """Decode each preset keyframe to a real 1280x720 JPEG of its own colour; lists them."""
    made: list[bytes] = []

    async def decode(command, keyframe: bytes, codec, timeout: float) -> bytes:
        out = BytesIO()
        Image.new("RGB", (1280, 720), (20 * len(made), 80, 160)).save(out, "JPEG")
        made.append(out.getvalue())
        return made[-1]

    monkeypatch.setattr(snapshots, "async_keyframe_to_jpeg", decode)
    return made


def _small_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as picture:
        return picture.size


async def test_refresh_presets_recaptures_every_set_slot_and_its_small_copy(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    recapture,
    real_jpegs,
):
    """One press: slot read, then slots 0, 1 and 2 turned to and captured in turn, each
    image and small file replaced; a second press replaces them again."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    images = [entity_id_for(hass, "image", SN, f"preset_{i}_image") for i in range(3)]
    await wait_until(lambda: all(state_of(hass, i) != "unknown" for i in images), timeout=20)
    await wait_until(lambda: entry.runtime_data.presets.capturing_index(SN) is None, timeout=20)
    await hass.async_block_till_done()
    assert fake_station.preset_gotos[:3] == [0, 1, 2]
    directory = still_cache.cache_dir(hass, entry.entry_id)
    small = [still_cache.small_path(directory, f"{SN}.preset_{i}") for i in range(3)]
    await wait_until(lambda: all(path.exists() for path in small))
    assert all(_small_size(path) == (480, 270) for path in small)
    first = [path.read_bytes() for path in small]
    pictures = [_state(hass, i).attributes["entity_picture"] for i in images]
    assert all(
        p.startswith(f"/api/eufy_home_security/image/{i}/small?v=")
        for p, i in zip(pictures, images, strict=True)
    )

    await _read_slots(hass)
    await wait_until(lambda: len(real_jpegs) == 6, timeout=20)
    await wait_until(
        lambda: all(path.read_bytes() != old for path, old in zip(small, first, strict=True))
    )
    await hass.async_block_till_done()
    assert [_state(hass, i).attributes["entity_picture"] for i in images] != pictures
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_capture_press_during_a_refresh_joins_its_slot_and_refuses_another(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    recapture,
    real_jpegs,
):
    """While the refresh captures slot n, pressing slot n joins; another slot is refused."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    manager = entry.runtime_data.presets
    await wait_until(lambda: manager.capturing_index(SN) is not None, timeout=15)
    running = manager.capturing_index(SN)
    assert running is not None
    other = (running + 1) % 3
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, f"preset_{running}_capture")},
        blocking=True,
    )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": entity_id_for(hass, "button", SN, f"preset_{other}_capture")},
            blocking=True,
        )
    await wait_until(lambda: len(real_jpegs) == 3, timeout=20)
    await wait_until(lambda: manager.capturing_index(SN) is None, timeout=15)
    assert fake_station.preset_gotos.count(running) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_captured_preset_image_is_served_small_by_its_entity_picture(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_settle,
    real_jpegs,
    hass_client_no_auth,
):
    """A capture press gives a small copy; image_proxy still serves the full image."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "preset_1_capture")},
        blocking=True,
    )
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()
    client = await hass_client_no_auth()
    response = await client.get(_state(hass, image_1).attributes["entity_picture"])
    assert response.status == 200
    assert "immutable" in response.headers["Cache-Control"]
    with Image.open(BytesIO(await response.read())) as picture:
        assert picture.size == (480, 270)
    assert (await async_get_image(hass, image_1)).content == real_jpegs[-1]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


# ── saving the current view, deleting a slot ─────────────────────────────────


def _commands_sent(station: FakeStation, command: int) -> int:
    return sum(1 for p in station.doorbell_payloads if p.get("commandType") == command)


async def _save(hass: HomeAssistant, **data) -> dict:
    """Call save_preset on the camera and return its response for the camera."""
    camera_id = entity_id_for(hass, "camera", SN, "camera")
    response = await hass.services.async_call(
        DOMAIN,
        "save_preset",
        {"entity_id": camera_id, **data},
        blocking=True,
        return_response=True,
    )
    assert response is not None
    return dict(response[camera_id])  # type: ignore[arg-type]


async def test_a_model_that_cannot_store_gets_no_save_view_and_keeps_its_default_select(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, monkeypatch
):
    """``STORE`` unknown: no Save current view; ``SET_DEFAULT`` unknown: the Default preset
    select stays (it shows the default; a change is refused)."""
    real = Station.ptz_action_support

    def support(self, device_sn, action):
        if action in (PtzAction.STORE, PtzAction.SET_DEFAULT):
            return Evidence(Support.UNKNOWN, "graded unknown by the test")
        return real(self, device_sn, action)

    monkeypatch.setattr(Station, "ptz_action_support", support)
    entry = await set_up_warm(hass, seed_warm_cache)
    registry = er.async_get(hass)

    assert registry.async_get_entity_id("button", DOMAIN, f"{SN}_save_view") is None
    assert registry.async_get_entity_id("select", DOMAIN, f"{SN}_default_preset") is not None
    assert registry.async_get_entity_id("button", DOMAIN, f"{SN}_refresh_presets") is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_setup_forgets_the_save_view_row_of_a_model_that_cannot_store(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, monkeypatch
):
    """A Save current view row an earlier release built is removed; the Default preset
    row stays, even where the model cannot change the default."""
    real = Station.ptz_action_support

    def support(self, device_sn, action):
        if action in (PtzAction.STORE, PtzAction.SET_DEFAULT):
            return Evidence(Support.UNKNOWN, "graded unknown by the test")
        return real(self, device_sn, action)

    monkeypatch.setattr(Station, "ptz_action_support", support)
    seed_warm_cache()
    entry = add_entry(hass)
    registry = er.async_get(hass)
    save = registry.async_get_or_create("button", DOMAIN, f"{SN}_save_view", config_entry=entry)
    default = registry.async_get_or_create(
        "select", DOMAIN, f"{SN}_default_preset", config_entry=entry
    )

    assert await setup_entry(hass, entry)

    assert registry.async_get(save.entity_id) is None
    assert registry.async_get(default.entity_id) is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_setup_keeps_a_preset_edit_row_another_entry_owns(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, monkeypatch
):
    """Only this entry's rows are forgotten, even for an edit the model lacks."""
    real = Station.ptz_action_support

    def support(self, device_sn, action):
        if action is PtzAction.STORE:
            return Evidence(Support.UNKNOWN, "graded unknown by the test")
        return real(self, device_sn, action)

    monkeypatch.setattr(Station, "ptz_action_support", support)
    seed_warm_cache()
    other = MockConfigEntry(domain=DOMAIN, unique_id="other@example.invalid")
    other.add_to_hass(hass)
    registry = er.async_get(hass)
    foreign = registry.async_get_or_create(
        "button", DOMAIN, f"{SN}_save_view", config_entry=other
    ).entity_id
    entry = add_entry(hass)

    assert await setup_entry(hass, entry)

    assert registry.async_get(foreign) is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_save_current_view_stores_the_lowest_free_slot_and_adds_its_entities(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    """A cold press re-reads the slots, stores into slot 3 and gains slot 3's entities."""
    entry = await set_up_warm(hass, seed_warm_cache)
    button_id = entity_id_for(hass, "button", SN, "save_view")
    assert _registry_entry(hass, button_id).entity_category is None
    assert _state(hass, button_id).attributes["friendly_name"].endswith("Save current view")

    await hass.services.async_call("button", "press", {"entity_id": button_id}, blocking=True)

    assert fake_station.preset_stores == [3]
    assert fake_station.default_preset_sets == []
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_3_image") is not None
    )
    await hass.async_block_till_done()
    assert state_of(hass, entity_id_for(hass, "button", SN, "preset_3_capture")) != "unavailable"
    default_id = entity_id_for(hass, "select", SN, "default_preset")
    assert _state(hass, default_id).attributes["options"] == ["0", "1", "2", "3"]
    assert state_of(hass, default_id) == "0"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_save_preset_action_responds_with_the_slot_and_can_make_it_default(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    default_id = entity_id_for(hass, "select", SN, "default_preset")

    assert await _save(hass, make_default=True) == {"preset": 3}

    assert fake_station.preset_stores == [3]
    assert fake_station.default_preset_sets == [(3, 0)]
    await wait_until(lambda: state_of(hass, default_id) == "3")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_saving_over_a_slot_overwrites_it_and_drops_its_stale_image(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_settle,
    real_jpegs,
):
    """The slot's picture changed: its captured image, cached file and small copy go."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "preset_1_capture")},
        blocking=True,
    )
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()
    cached = still_cache.cache_dir(hass, entry.entry_id) / f"{SN}.preset_1.jpg"
    small = still_cache.small_path(cached.parent, f"{SN}.preset_1")
    await wait_until(lambda: cached.exists() and small.exists())
    assert _state(hass, image_1).attributes.get("entity_picture")

    assert await _save(hass, preset=1) == {"preset": 1}

    assert fake_station.preset_stores == [1]
    assert fake_station.default_preset_sets == []
    assert entry.runtime_data.presets.image_for(SN, 1) is None
    assert state_of(hass, image_1) == "unknown"
    assert _state(hass, image_1).attributes.get("entity_picture") is None
    await wait_until(lambda: not cached.exists() and not small.exists())
    assert not cached.with_suffix(".json").exists()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_full_camera_refuses_the_save_before_sending_anything(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    for point in fake_station.preset_points:
        point["enable"] = int(point["index"] < 5)
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    button_id = entity_id_for(hass, "button", SN, "save_view")
    states = record_states(hass, button_id)
    reads = _commands_sent(fake_station, 6034)

    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call("button", "press", {"entity_id": button_id}, blocking=True)
    assert exc.value.translation_key == "presets_full"
    assert exc.value.translation_placeholders == {"slots": "5"}
    assert isinstance(exc.value.__cause__, PresetSlotsFullError)
    with pytest.raises(HomeAssistantError) as exc:
        await _save(hass, preset=7)
    assert exc.value.translation_key == "presets_full"
    assert isinstance(exc.value.__cause__, PresetSlotsFullError)

    assert fake_station.preset_stores == []
    assert _commands_sent(fake_station, 6034) == reads
    assert "unavailable" not in states

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_camera_filled_in_the_app_since_the_last_read_says_full(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    """The save re-reads first; five slots in use then refuse it, nothing stored."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    for point in fake_station.preset_points:
        point["enable"] = int(point["index"] < 5)

    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": entity_id_for(hass, "button", SN, "save_view")},
            blocking=True,
        )
    assert exc.value.translation_key == "presets_full"
    assert isinstance(exc.value.__cause__, PresetSlotsFullError)
    assert fake_station.preset_stores == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_save_while_a_capture_holds_the_camera_is_refused(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, fast_settle
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "preset_1_capture")},
        blocking=True,
    )
    await wait_until(lambda: fake_station.preset_gotos == [1])

    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": entity_id_for(hass, "button", SN, "save_view")},
            blocking=True,
        )
    assert exc.value.translation_key == "capture_in_progress"

    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()
    assert fake_station.preset_stores == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("error", "data", "translation_key"),
    [
        (CommandNotAppliedError(6032), {}, "preset_not_saved"),
        (CommandNotAppliedError(6242), {"make_default": True}, "preset_saved_not_default"),
        (CommandNotAppliedError(6032), {"preset": 4}, "preset_not_saved"),
        (PresetSlotsFullError(6032, "full", slots=5, in_use=(0, 1, 2, 3, 4)), {}, "presets_full"),
        (CommandRejectedError(1700, -502), {}, "default_preset_needs_confirmation"),
        (CommandRejectedError(1700, 1), {}, "preset_not_saved"),
        # -104: the station does not accept the account the command was sent under.
        (AccountRejectedError(1700, -104), {}, "account_rejected"),
        (DeviceTimeoutError("no answer"), {}, "on_demand_unreachable"),
        (UnsupportedError("no slot 8"), {"preset": 8}, "preset_slot_unknown"),
        (UnsupportedError("declares no store"), {}, "preset_save_unsupported"),
        (CommandUnsupportedError(1700, -108), {"preset": 4}, "ptz_command_not_handled"),
        # The model lacks the action: named as such, never as an unknown slot.
        (
            PtzActionUnsupportedError("no store", action=PtzAction.STORE),
            {"preset": 4},
            "preset_save_unsupported",
        ),
        (
            PtzActionUnsupportedError("no default", action=PtzAction.SET_DEFAULT),
            {"preset": 4, "make_default": True},
            "preset_default_unsupported",
        ),
    ],
)
async def test_a_failed_save_says_why(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    monkeypatch,
    error,
    data,
    translation_key,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    calls: list[dict] = []

    async def _fails(self, sn, **kw):
        calls.append(kw)
        raise error

    monkeypatch.setattr(Station, "async_save_preset", _fails)

    with pytest.raises(HomeAssistantError) as exc:
        await _save(hass, **data)

    assert exc.value.translation_key == translation_key
    # A -502 is never answered with confirm=True on the user's behalf.
    assert calls == [
        {"preset": data.get("preset"), "make_default": data.get("make_default", False)}
    ]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_save_preset_action_refuses_a_slot_outside_the_range(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    import probatio as vol

    entry = await set_up_warm(hass, seed_warm_cache)

    with pytest.raises(vol.Invalid):
        await _save(hass, preset=10)
    assert fake_station.preset_stores == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("action", ["capture_preset", "goto_preset"])
async def test_a_preset_action_refuses_a_slot_outside_the_range_before_the_slots_are_read(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station, action
):
    """Slots 0-9 only, by the schema: an unread camera is never turned to slot 10."""
    import probatio as vol

    entry = await set_up_warm(hass, seed_warm_cache)

    with pytest.raises(vol.Invalid):
        await _camera_action(hass, action, preset=10)
    await hass.async_block_till_done()
    assert fake_station.preset_gotos == []
    assert entry.runtime_data.presets.capturing_index(SN) is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_delete_preset_clears_the_slot_and_its_entities_go_unavailable(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_settle,
    real_jpegs,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    default_id = entity_id_for(hass, "select", SN, "default_preset")
    image_2 = entity_id_for(hass, "image", SN, "preset_2_image")
    button_2 = entity_id_for(hass, "button", SN, "preset_2_capture")
    await hass.services.async_call("button", "press", {"entity_id": button_2}, blocking=True)
    await wait_until(lambda: state_of(hass, image_2) != "unknown", timeout=15)
    await hass.async_block_till_done()

    await _camera_action(hass, "delete_preset", preset=2)

    assert fake_station.preset_deletes == [2]
    assert entry.runtime_data.presets.image_for(SN, 2) is None
    await wait_until(lambda: state_of(hass, image_2) == "unavailable")
    assert state_of(hass, button_2) == "unavailable"
    assert _state(hass, default_id).attributes["options"] == ["0", "1"]
    assert state_of(hass, default_id) == "0"

    with pytest.raises(ServiceValidationError) as exc:
        await _camera_action(hass, "delete_preset", preset=2)
    assert exc.value.translation_key == "preset_not_set"
    assert fake_station.preset_deletes == [2]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_deleting_the_default_slot_leaves_the_default_select_unknown(
    hass: HomeAssistant, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    default_id = entity_id_for(hass, "select", SN, "default_preset")
    assert state_of(hass, default_id) == "0"

    await _camera_action(hass, "delete_preset", preset=0)

    assert fake_station.preset_deletes == [0]
    await wait_until(lambda: state_of(hass, default_id) == "unknown")
    assert _state(hass, default_id).attributes["options"] == ["1", "2"]
    assert state_of(hass, entity_id_for(hass, "select", SN, "live_preset")) == "camera_default"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (CommandNotAppliedError(6033), "preset_not_deleted"),
        # -104: the station does not accept the account the command was sent under.
        (AccountRejectedError(6033, -104), "account_rejected"),
        (CommandUnsupportedError(1700, -108), "ptz_command_not_handled"),
        (
            PtzActionUnsupportedError("no delete", action=PtzAction.DELETE),
            "preset_delete_unsupported",
        ),
        (DeviceBusyError("busy"), "capture_in_progress"),
        (DeviceTimeoutError("no answer"), "on_demand_unreachable"),
    ],
)
async def test_a_failed_delete_says_why(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    monkeypatch,
    error,
    translation_key,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)

    async def _fails(self, sn, preset):
        raise error

    monkeypatch.setattr(Station, "async_delete_preset", _fails)

    with pytest.raises(HomeAssistantError) as exc:
        await _camera_action(hass, "delete_preset", preset=1)
    assert exc.value.translation_key == translation_key

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_save_stored_but_not_made_default_still_drops_the_slots_image(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_settle,
    real_jpegs,
    monkeypatch,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "preset_1_capture")},
        blocking=True,
    )
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()

    async def _not_default(self, sn, preset, **kw):
        raise CommandNotAppliedError(6242)

    monkeypatch.setattr(Station, "async_set_default_preset", _not_default)

    with pytest.raises(HomeAssistantError) as exc:
        await _save(hass, preset=1, make_default=True)
    assert exc.value.translation_key == "preset_saved_not_default"
    assert fake_station.preset_stores == [1]
    assert state_of(hass, image_1) == "unknown"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


# ── a picture from the card ──────────────────────────────────────────────────


def _card_jpeg(colour: tuple[int, int, int] = (10, 200, 30)) -> bytes:
    """A 640x360 JPEG as the card draws it from the live video."""
    out = BytesIO()
    Image.new("RGB", (640, 360), colour).save(out, "JPEG", quality=85)
    return out.getvalue()


async def _send_picture(
    hass: HomeAssistant, hass_ws_client, preset: int, image: str, entity_id: str | None = None
) -> dict:
    """Send the card's preset picture over the websocket; returns the reply."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": preset_upload.WS_PRESET_IMAGE,
            "entity_id": entity_id or entity_id_for(hass, "camera", SN, "camera"),
            "preset": preset,
            "image": image,
        }
    )
    reply: dict = await client.receive_json()
    await client.close()
    return reply


def _history_files(hass: HomeAssistant, index: int) -> list[Path]:
    root = history.history_dir(hass)
    return list(root.rglob(f"*_preset_{index}.jpg")) if root.is_dir() else []


async def test_the_cards_picture_becomes_a_set_slots_preset_image(
    hass: HomeAssistant, hass_ws_client, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    """Kept as a capture's: memory, cached file and small copy, history file, image
    entity; nothing is sent to the camera."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    jpeg = _card_jpeg()
    sent = len(fake_station.doorbell_payloads)
    conn_inits = fake_station.conn_inits

    reply = await _send_picture(hass, hass_ws_client, 1, base64.b64encode(jpeg).decode())

    assert reply["success"], reply
    assert reply["result"] == {"preset": 1}
    stored = entry.runtime_data.presets.image_for(SN, 1)
    assert stored is not None and stored[0] == jpeg
    await hass.async_block_till_done()
    assert state_of(hass, image_1) == stored[1].isoformat()
    assert (await async_get_image(hass, image_1)).content == jpeg
    assert _state(hass, image_1).attributes.get("entity_picture")
    cached = still_cache.cache_dir(hass, entry.entry_id) / f"{SN}.preset_1.jpg"
    small = still_cache.small_path(cached.parent, f"{SN}.preset_1")
    await wait_until(lambda: cached.exists() and small.exists())
    assert cached.read_bytes() == jpeg
    await wait_until(lambda: bool(_history_files(hass, 1)))
    assert [path.read_bytes() for path in _history_files(hass, 1)] == [jpeg]
    assert len(fake_station.doorbell_payloads) == sent
    assert fake_station.conn_inits == conn_inits
    assert fake_station.preset_gotos == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_view_saved_to_a_free_slot_then_its_picture_shows_on_the_new_slot(
    hass: HomeAssistant, hass_ws_client, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    """save_preset (lowest free slot, read back) adds slot 3's entities; the picture
    sent after it is the slot's image, not dropped by the save."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    jpeg = _card_jpeg((200, 10, 10))

    assert await _save(hass) == {"preset": 3}
    reply = await _send_picture(hass, hass_ws_client, 3, base64.b64encode(jpeg).decode())

    assert reply["success"], reply
    registry = er.async_get(hass)
    await wait_until(
        lambda: registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_3_image") is not None
    )
    await hass.async_block_till_done()
    image_3 = entity_id_for(hass, "image", SN, "preset_3_image")
    assert (await async_get_image(hass, image_3)).content == jpeg
    assert _state(hass, image_3).attributes.get("preset_index") == 3
    stored = entry.runtime_data.presets.image_for(SN, 3)
    assert stored is not None and stored[0] == jpeg

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_view_saved_over_a_slot_then_its_picture_replaces_the_old_image(
    hass: HomeAssistant,
    hass_ws_client,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_settle,
    real_jpegs,
):
    """The save drops the slot's captured image; the picture sent after it is kept, in
    memory and in the cached file the save's forget queued before it."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "preset_1_capture")},
        blocking=True,
    )
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    jpeg = _card_jpeg((10, 10, 200))

    assert await _save(hass, preset=1) == {"preset": 1}
    reply = await _send_picture(hass, hass_ws_client, 1, base64.b64encode(jpeg).decode())

    assert reply["success"], reply
    await hass.async_block_till_done()
    assert (await async_get_image(hass, image_1)).content == jpeg
    cached = still_cache.cache_dir(hass, entry.entry_id) / f"{SN}.preset_1.jpg"
    await wait_until(lambda: cached.exists() and cached.read_bytes() == jpeg)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_picture_is_stored_while_a_capture_holds_the_camera(
    hass: HomeAssistant,
    hass_ws_client,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    fast_settle,
):
    """Storing needs no camera I/O, so a running capture does not refuse it."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id_for(hass, "button", SN, "preset_1_capture")},
        blocking=True,
    )
    await wait_until(lambda: fake_station.preset_gotos == [1])
    jpeg = _card_jpeg()

    reply = await _send_picture(hass, hass_ws_client, 2, base64.b64encode(jpeg).decode())

    assert reply["success"], reply
    stored = entry.runtime_data.presets.image_for(SN, 2)
    assert stored is not None and stored[0] == jpeg
    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")
    await wait_until(lambda: state_of(hass, image_1) != "unknown", timeout=15)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


_JPEG_B64 = base64.b64encode(_card_jpeg()).decode()


@pytest.mark.parametrize(
    ("preset", "image", "code", "translation_key"),
    [
        (7, _JPEG_B64, "home_assistant_error", "preset_not_set"),
        (
            1,
            base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(64)).decode(),
            "home_assistant_error",
            "preset_image_invalid",
        ),
        (1, "not base64!", "home_assistant_error", "preset_image_invalid"),
        (
            1,
            base64.b64encode(
                b"\xff\xd8" + bytes(preset_upload.PRESET_IMAGE_MAX_BYTES - 1)
            ).decode(),
            "home_assistant_error",
            "preset_image_invalid",
        ),
        (1, "", "home_assistant_error", "preset_image_invalid"),
    ],
    ids=["slot_not_set", "not_jpeg", "not_base64", "oversized", "empty"],
)
async def test_a_refused_picture_stores_nothing_and_says_why(
    hass: HomeAssistant,
    hass_ws_client,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    caplog,
    preset,
    image,
    code,
    translation_key,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    caplog.set_level(logging.DEBUG)

    reply = await _send_picture(hass, hass_ws_client, preset, image)

    assert not reply["success"]
    assert reply["error"]["code"] == code
    assert reply["error"]["translation_key"] == translation_key
    assert reply["error"]["message"]
    assert entry.runtime_data.presets.image_for(SN, preset) is None
    await hass.async_block_till_done()
    assert _history_files(hass, preset) == []
    assert not (still_cache.cache_dir(hass, entry.entry_id) / f"{SN}.preset_{preset}.jpg").exists()
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("custom_components.")]
    assert ours
    if len(image) > 16:
        assert not [line for line in ours if image[:64] in line]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_picture_at_the_size_limit_is_kept(
    hass: HomeAssistant, hass_ws_client, fake_cloud, seed_warm_cache, built_clients, fake_station
):
    """PRESET_IMAGE_MAX_BYTES itself is accepted, and its message fits the websocket."""
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    jpeg = _card_jpeg()
    jpeg += bytes(preset_upload.PRESET_IMAGE_MAX_BYTES - len(jpeg))

    reply = await _send_picture(hass, hass_ws_client, 0, base64.b64encode(jpeg).decode())

    assert reply["success"], reply
    stored = entry.runtime_data.presets.image_for(SN, 0)
    assert stored is not None and stored[0] == jpeg

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_picture_for_another_entity_or_a_camera_without_presets_is_refused(
    hass: HomeAssistant,
    hass_ws_client,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    monkeypatch,
):
    entry = await set_up_warm(hass, seed_warm_cache)
    await _read_slots(hass)
    image_1 = entity_id_for(hass, "image", SN, "preset_1_image")

    reply = await _send_picture(hass, hass_ws_client, 1, _JPEG_B64, entity_id=image_1)
    assert reply["error"]["code"] == "not_found"
    reply = await _send_picture(hass, hass_ws_client, 1, _JPEG_B64, entity_id="camera.elsewhere")
    assert reply["error"]["code"] == "not_found"

    monkeypatch.setattr(detections, "has_preset_entities", lambda station, sn: False)
    reply = await _send_picture(hass, hass_ws_client, 1, _JPEG_B64)
    assert reply["error"]["translation_key"] == "presets_unsupported"
    assert entry.runtime_data.presets.image_for(SN, 1) is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    reply = await _send_picture(hass, hass_ws_client, 1, _JPEG_B64)
    assert reply["error"]["code"] in {"not_found", "unavailable"}


def _no_live_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """Grade the camera's live stream ``UNKNOWN``: presets stay, preset pictures go."""
    real = Station.live_support

    def support(self, device_sn):
        if device_sn == SN:
            return Evidence(Support.UNKNOWN, "graded unknown by the test")
        return real(self, device_sn)

    monkeypatch.setattr(Station, "live_support", support)


async def test_a_camera_with_presets_and_no_live_stream_gets_no_capture_buttons(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    monkeypatch,
    recapture,
):
    """Refresh presets reads the slots and adds their images, but no capture buttons, and
    takes no picture; the capture_preset action is refused and nothing is sent."""
    _no_live_stream(monkeypatch)
    pictures: list[int] = []
    real_picture = Station.async_preset_image

    async def picture(self, device_sn, preset, **kwargs):
        pictures.append(preset)
        return await real_picture(self, device_sn, preset, **kwargs)

    monkeypatch.setattr(Station, "async_preset_image", picture)
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SN].station
    assert detections.has_preset_entities(station, SN)
    assert not detections.has_preset_image(station, SN)

    await _read_slots(hass)

    registry = er.async_get(hass)
    for i in (0, 1, 2):
        assert registry.async_get_entity_id("image", DOMAIN, f"{SN}_preset_{i}_image") is not None
        assert registry.async_get_entity_id("button", DOMAIN, f"{SN}_preset_{i}_capture") is None
    with pytest.raises(ServiceValidationError) as exc:
        await _camera_action(hass, "capture_preset", preset=1)
    assert exc.value.translation_key == "preset_image_unsupported"
    await hass.async_block_till_done()
    assert pictures == []
    assert fake_station.preset_gotos == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_refresh_presets_takes_the_pictures_where_the_camera_has_a_live_stream(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    fake_station,
    monkeypatch,
    recapture,
):
    """The control of the case above: with a live stream the read slots are captured."""
    pictures: list[int] = []

    async def picture(self, device_sn, preset, **kwargs):
        pictures.append(preset)
        raise UnsupportedError("not taken by the test")

    monkeypatch.setattr(Station, "async_preset_image", picture)
    entry = await set_up_warm(hass, seed_warm_cache)

    await _read_slots(hass)
    await wait_until(lambda: len(pictures) == 3)

    assert sorted(pictures) == [0, 1, 2]
    assert entity_id_for(hass, "button", SN, "preset_1_capture") is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


# Every pan/tilt and preset row of the camera: (domain, key).
_PTZ_ROWS: list[tuple[str, str]] = [
    ("button", "refresh_presets"),
    ("button", "pan_left"),
    ("button", "pan_right"),
    ("button", "tilt_up"),
    ("button", "tilt_down"),
    ("button", "preset_1_capture"),
    ("image", "preset_1_image"),
    ("select", "default_preset"),
    ("select", "live_preset"),
    ("number", "live_zoom"),
]
_STEP_ROWS: set[tuple[str, str]] = {
    ("button", "pan_left"),
    ("button", "pan_right"),
    ("button", "tilt_up"),
    ("button", "tilt_down"),
}


def _no_ptz_capability(monkeypatch: pytest.MonkeyPatch, capability: Capability) -> None:
    """Grade one pan/tilt capability of the camera ``UNKNOWN``; the others stay."""
    real = Station.ptz_support

    def support(self, device_sn, asked):
        if device_sn == SN and asked is capability:
            return Evidence(Support.UNKNOWN, "graded unknown by the test")
        return real(self, device_sn, asked)

    monkeypatch.setattr(Station, "ptz_support", support)


# A T8170 firmware the eufy app reaches the camera on only over WebRTC (its serial's 7th
# character is not 2).
_WEBRTC_FIRMWARE: Final = "3.4.0.0"


def _rtc_inputs() -> dict[str, Any]:
    """The device-list fields a station's WebRTC link needs."""
    return {"p2p_license": LICENSE, "signaling_servers": ["127.0.0.1"], "webrtc_sdk_version": "1.0"}


def _rtc_options(server: FakeRtcStation) -> dict[str, Any]:
    """The library's test seam that points the WebRTC link at the loopback fake."""
    return {
        "_rtc_options": {
            "ice_factory": server.ice_factory,
            "signaling_port": server.port,
        }
    }


@pytest.fixture
async def fake_rtc(request: pytest.FixtureRequest) -> AsyncIterator[FakeRtcStation | None]:
    """The camera's loopback WebRTC link, started only for a firmware the eufy app reaches
    it on so (the test's ``firmware``)."""
    if request.getfixturevalue("firmware") != _WEBRTC_FIRMWARE:
        yield None
        return
    server = FakeRtcStation(serial=SN)
    server.station.params = {48: {1224: "1", 1101: "61", 1142: "-27"}, 255: {1216: "Solo"}}
    await server.start()
    yield server
    await server.close()
    assert server.refused == []


@pytest.mark.parametrize(
    ("firmware", "unknown", "forgotten"),
    [
        ("3.3.9.9", None, set()),
        (
            "3.3.9.9",
            "live",
            {("button", "preset_1_capture"), ("select", "live_preset"), ("number", "live_zoom")},
        ),
        ("3.3.9.9", Capability.PTZ_CONTROL, _STEP_ROWS),
        ("3.3.9.9", Capability.PTZ_ZOOM, {("number", "live_zoom")}),
        (_WEBRTC_FIRMWARE, None, set(_PTZ_ROWS)),
    ],
    ids=["over-p2p", "no-live-stream", "no-pan-tilt-control", "no-zoom", "over-webrtc"],
)
async def test_setup_forgets_the_pan_tilt_rows_the_platforms_no_longer_build(
    hass: HomeAssistant,
    fake_cloud,
    seed_warm_cache,
    built_clients,
    client_options,
    fake_station,
    fake_rtc,
    monkeypatch,
    firmware: str,
    unknown: str | Capability | None,
    forgotten: set[tuple[str, str]],
):
    """An earlier setup's pan/tilt and preset rows are removed where the grade they rest
    on reads unknown: a firmware the eufy app reaches the camera on only over WebRTC (then
    served with the WebRTC stations option), no live stream, no pan/tilt control, no zoom.
    Rows of another entry and other rows of the camera stay."""
    fake_cloud.devices[0]["main_sw_version"] = firmware
    options = {}
    if fake_rtc is not None:
        fake_cloud.devices[0] |= _rtc_inputs()
        client_options.update(_rtc_options(fake_rtc))
        options = {CONF_WEBRTC_STATIONS: True}
    if unknown == "live":
        _no_live_stream(monkeypatch)
    elif isinstance(unknown, Capability):
        _no_ptz_capability(monkeypatch, unknown)
    seed_warm_cache()
    entry = add_entry(hass, options=options)
    other = MockConfigEntry(domain=DOMAIN, unique_id="other@example.invalid")
    other.add_to_hass(hass)
    registry = er.async_get(hass)
    rows = {
        (domain, key): registry.async_get_or_create(
            domain, DOMAIN, f"{SN}_{key}", config_entry=entry
        ).entity_id
        for domain, key in _PTZ_ROWS
    }
    foreign = registry.async_get_or_create(
        "button", DOMAIN, f"{SN}_preset_2_capture", config_entry=other
    ).entity_id
    unlisted = registry.async_get_or_create(
        "button", DOMAIN, "T8170P0000000009_pan_left", config_entry=entry
    ).entity_id
    camera = registry.async_get_or_create(
        "camera", DOMAIN, f"{SN}_camera", config_entry=entry
    ).entity_id

    removed: list[str] = []

    @callback
    def _on_update(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        if event.data["action"] == "remove":
            removed.append(event.data["entity_id"])

    hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _on_update)

    assert await setup_entry(hass, entry)

    gone = {row for row, entity_id in rows.items() if registry.async_get(entity_id) is None}
    assert gone == forgotten
    # Nothing else of the camera is removed, not even a row its platform builds again.
    assert sorted(removed) == sorted(rows[row] for row in forgotten)
    assert registry.async_get(foreign) is not None
    assert registry.async_get(camera) is not None
    assert registry.async_get(unlisted) is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
