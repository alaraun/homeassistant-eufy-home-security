"""Detections of a standalone video smart lock: woken for images only with a live stream."""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, Final

import pytest
from conftest import entity_id_for, now_ms, record_states, set_up_warm, state_of, wait_until
from eufy_home_security import DetectionType, ImageSource, SecurityEvent, Station, lock_online
from eufy_home_security.devices import DeviceKind, Evidence, Support, model_for_serial
from eufy_home_security.p2p.messages import STANDALONE_RECEIPT_LEN
from eufy_home_security.push.decode import decode_push
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from eufy_home_security.testing.quick_response import FakeQuickResponses
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.lock import LockState
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.eufy_home_security import detections
from custom_components.eufy_home_security.const import (
    BATTERY_KEY,
    CONF_CAMERA_IMAGE,
    DETECTION_EVENT_KEY,
    LOCK_KEY,
    LOCK_OPERATION_EVENT_KEY,
    PERSON_DETECTED_KEY,
    STANDALONE_THUMBNAIL_DELAY_SECONDS,
)

# Synthetic serials on real product prefixes: two video locks the library opens live on
# their own (no video lock model lacks a standalone live open; the no-live-stream test grades
# the first one's stream UNKNOWN itself).
VIDEO_LOCK_SN: Final = "T8530P0000000001"
LIVE_SN: Final = "T8531P0000000001"
# The parameter block a standalone device labels with its device type (synthetic).
DEVICE_TYPE: Final = 51
# The lock-state parameter of a lock that is its own station (library guide, Locks).
STANDALONE_LOCK_STATE_PARAM: Final = 6000
# A lock without a camera that is its own station: its battery level is parameter 6001.
OWN_STATION_LOCK_SN: Final = "T8520P0000000002"
STANDALONE_LOCK_BATTERY_PARAM: Final = 6001


@pytest.fixture
async def fake_station(request: pytest.FixtureRequest) -> AsyncIterator[FakeStation]:
    """A standalone video lock, the serial passed indirectly (default: VIDEO_LOCK_SN). It
    answers the quick-response list query setup sends a model that has them."""
    station = FakeStation(
        serial=getattr(request, "param", VIDEO_LOCK_SN),
        cipher_id=98,
        receipt_len=STANDALONE_RECEIPT_LEN,
        guard_mode=1,
        params={DEVICE_TYPE: {1101: "61"}, 255: {1216: "Door"}},
    )
    station.quick_responses[DEVICE_TYPE] = FakeQuickResponses(channel=DEVICE_TYPE)
    await station.start()
    yield station
    station.stop()
    assert station.quick_response_refused == []


@pytest.fixture
def fake_cloud(fake_station: FakeStation) -> FakeCloud:
    serial = fake_station.serial
    return FakeCloud(
        devices=[
            {
                "device_sn": serial,
                "device_type": DEVICE_TYPE,
                "device_name": "Door",
                "parent_sn": serial,
                "device_channel": DEVICE_TYPE,
                "p2p_did": SYNTHETIC.did,
                "local_ip": SYNTHETIC.station_ip,
                "params": [{"param_type": 1101, "param_value": "61", "update_time": 1.7e9}],
            }
        ],
        owner_ids={serial: fake_station.account_id},
        cipher_keys={serial: fake_station.ecc_private_key_hex},
    )


def _person_push(serial: str, t_ms: int) -> dict[str, Any]:
    return {
        "msg_type": 18,
        "event_type": int(DetectionType.PERSON),
        "device_sn": serial,
        "station_sn": serial,
        "channel": 0,
        "trigger_time": t_ms,
        "unique_id": "a" * 32,
    }


def _deliver(entry: ConfigEntry, inner: dict[str, Any]) -> None:
    """Hand a cloud push to the router as the client does, through its de-duplicator."""
    event: SecurityEvent = decode_push(
        {
            "station_sn": inner["station_sn"],
            "device_sn": inner["device_sn"],
            "event_time": str(inner["trigger_time"] // 1000 + 3),
            "span_id": f"span-{inner['unique_id']}",
            "payload": base64.b64encode(json.dumps(inner).encode()).decode(),
        }
    )
    deduplicator = entry.runtime_data.eufy.deduplicator
    assert deduplicator is not None
    admitted = deduplicator.admit(event)
    assert admitted is not None
    entry.runtime_data.router.handle(admitted)


def _count_image_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The source of every ``Station`` image call: each one wakes the device."""
    calls: list[str] = []
    for name in ("async_camera_image", "async_event_image"):
        orig = getattr(Station, name)

        async def counting(
            self: Station,
            subject: Any,
            source: ImageSource,
            *args: Any,
            _orig: Any = orig,
            **kw: Any,
        ) -> Any:
            calls.append(source.value)
            return await _orig(self, subject, source, *args, **kw)

        monkeypatch.setattr(Station, name, counting)
    return calls


def _without_live_stream(monkeypatch: pytest.MonkeyPatch, serial: str) -> None:
    """Grade ``serial``'s live stream UNKNOWN, as the library grades a model without a
    recorded live open."""
    orig = Station.live_support

    def graded(self: Station, device_sn: str) -> Evidence:
        if device_sn == serial:
            return Evidence(Support.UNKNOWN, "no live open recorded")
        return orig(self, device_sn)

    monkeypatch.setattr(Station, "live_support", graded)


async def _past_thumbnail_delay(hass: HomeAssistant) -> None:
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=STANDALONE_THUMBNAIL_DELAY_SECONDS + 1)
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "extra",
    [{}, {"record_id": 7}, {"thumb_path": "/media/mmcblk0p1/thumb/a.jpg"}],
    ids=["no_picture", "record_id", "thumb_path"],
)
async def test_a_standalone_video_lock_without_live_stream_is_never_woken_for_images(
    extra: dict[str, Any],
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    seed_warm_cache: Callable[..., None],
    built_clients: list[Any],
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Its person detection reaches its entities; no live keyframe, no delayed thumbnail,
    no event image, whatever picture the push names."""
    model = model_for_serial(VIDEO_LOCK_SN)
    assert model is not None and model.kind is DeviceKind.LOCK
    _without_live_stream(monkeypatch, VIDEO_LOCK_SN)
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_CAMERA_IMAGE: "hd"})
    station = entry.runtime_data.coordinators[VIDEO_LOCK_SN].station
    assert station.is_standalone
    assert not detections.has_live_stream(station, VIDEO_LOCK_SN)
    assert not detections.standalone_wake_allowed(station, VIDEO_LOCK_SN)
    person = record_states(
        hass, entity_id_for(hass, "binary_sensor", VIDEO_LOCK_SN, PERSON_DETECTED_KEY)
    )
    calls = _count_image_calls(monkeypatch)

    _deliver(entry, {**_person_push(VIDEO_LOCK_SN, now_ms()), **extra})
    await hass.async_block_till_done()
    await _past_thumbnail_delay(hass)

    assert person[:1] == ["on"]
    assert calls == []
    assert not entry.runtime_data.snapshots.busy
    assert "a standalone device without a live stream is not woken" in caplog.text
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("fake_station", [LIVE_SN], indirect=True)
async def test_a_standalone_video_lock_with_a_live_stream_gets_its_detection_image(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    seed_warm_cache: Callable[..., None],
    built_clients: list[Any],
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
) -> None:
    """As a standalone camera: the detection asks a live keyframe at once."""
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_CAMERA_IMAGE: "hd_only"})
    station = entry.runtime_data.coordinators[LIVE_SN].station
    assert detections.has_live_stream(station, LIVE_SN)
    assert detections.standalone_wake_allowed(station, LIVE_SN)
    calls = _count_image_calls(monkeypatch)

    _deliver(entry, _person_push(LIVE_SN, now_ms()))
    await wait_until(lambda: bool(calls), timeout=20)
    await wait_until(lambda: not entry.runtime_data.snapshots.busy, timeout=20)

    assert calls[:1] == [ImageSource.LIVE.value]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("detection", "kind"),
    [
        (DetectionType.MOTION, "motion"),
        (DetectionType.PERSON, "person"),
        (DetectionType.IDENTITY_PERSON, "identified_person"),
    ],
)
async def test_a_lock_users_name_in_a_push_makes_no_known_person(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    built_clients: list[Any],
    detection: DetectionType,
    kind: str,
) -> None:
    """Only a recognised person's push names a person."""
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_CAMERA_IMAGE: "thumbnail"})
    inner = _person_push(VIDEO_LOCK_SN, now_ms())
    _deliver(entry, inner | {"msg_type": 1, "event_type": int(detection), "nick_name": "Alice"})
    await hass.async_block_till_done()

    entity_id = entity_id_for(hass, "event", VIDEO_LOCK_SN, DETECTION_EVENT_KEY)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["event_type"] == kind
    named = detection is DetectionType.IDENTITY_PERSON
    assert state.attributes.get("person_name") == ("Alice" if named else None)
    await wait_until(lambda: not entry.runtime_data.snapshots.busy)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def test_a_camera_kind_may_always_be_woken() -> None:
    """A model of a camera kind never consults its live stream."""

    class NoLive:
        def live_support(self, serial: str) -> Any:
            raise AssertionError("not asked for a camera kind")

    assert detections.standalone_wake_allowed(NoLive(), "T8170P0000000001")  # type: ignore[arg-type]


def test_standalone_image_wanted_refuses_a_device_it_may_not_wake() -> None:
    """The decision itself refuses a video lock without a live stream, as the router does."""

    class Standalone:
        is_standalone = True

        def live_support(self, serial: str) -> Any:
            return SimpleNamespace(support=Support.UNKNOWN)

    event = decode_push(
        {
            "station_sn": VIDEO_LOCK_SN,
            "device_sn": VIDEO_LOCK_SN,
            "event_time": "1700000000",
            "span_id": "span-b",
            "payload": base64.b64encode(
                json.dumps(_person_push(VIDEO_LOCK_SN, 1_700_000_000_000)).encode()
            ).decode(),
        }
    )
    kind = detections.entity_kind(VIDEO_LOCK_SN)
    assert detections.has_detection_entities(kind)
    assert not detections.standalone_image_wanted(Standalone(), kind, event)  # type: ignore[arg-type]


@pytest.mark.usefixtures("built_clients")
async def test_a_standalone_video_lock_shows_its_own_lock_state(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
) -> None:
    """A video lock that is its own station is reached on demand: it reads its lock state
    (parameter 6000) from the device list on its own device's lock entity, follows the
    next copy, and is not woken for it."""
    state = {"param_type": STANDALONE_LOCK_STATE_PARAM, "param_value": "4", "update_time": 1.7e9}
    fake_cloud.devices[0]["params"].append(state)
    entry = await set_up_warm(hass, seed_warm_cache)
    assert entry.runtime_data.coordinators[VIDEO_LOCK_SN].station.connects_on_demand
    entity_id = entity_id_for(hass, LOCK_DOMAIN, VIDEO_LOCK_SN, LOCK_KEY)
    await wait_until(lambda: state_of(hass, entity_id) == LockState.LOCKED)

    state.update(param_value="3", update_time=1.7e9 + 60)
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    await wait_until(lambda: state_of(hass, entity_id) == LockState.UNLOCKED)
    assert fake_station.conn_inits == 0


@pytest.mark.usefixtures("built_clients")
async def test_a_standalone_video_lock_without_a_listed_state_is_unknown_not_unavailable(
    hass: HomeAssistant, fake_station: FakeStation, seed_warm_cache: Callable[..., None]
) -> None:
    """The device list holds no lock state and no push came yet: the lock entity shows
    unknown, and the lock is not woken to read one nor to read its storage."""
    entry = await set_up_warm(hass, seed_warm_cache)
    entity_id = entity_id_for(hass, LOCK_DOMAIN, VIDEO_LOCK_SN, LOCK_KEY)

    assert state_of(hass, entity_id) == STATE_UNKNOWN
    assert VIDEO_LOCK_SN not in entry.runtime_data.storage
    assert fake_station.conn_inits == 0


@pytest.mark.usefixtures("built_clients")
@pytest.mark.parametrize("fake_station", [OWN_STATION_LOCK_SN], indirect=True)
async def test_a_lock_without_a_camera_on_its_own_shows_the_battery_level_of_6001(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
) -> None:
    """A lock without a camera that is its own station (a T8520): its battery sensor shows
    parameter 6001, not 1101 (the library reads the one the eufy app reads)."""
    battery = {
        "param_type": STANDALONE_LOCK_BATTERY_PARAM,
        "param_value": "67",
        "update_time": 1.7e9,
    }
    fake_cloud.devices[0]["params"].append(battery)
    await set_up_warm(hass, seed_warm_cache)
    entity_id = entity_id_for(hass, "sensor", OWN_STATION_LOCK_SN, BATTERY_KEY)

    await wait_until(lambda: state_of(hass, entity_id) == "67")


@pytest.mark.usefixtures("built_clients")
async def test_a_lock_on_its_own_is_unavailable_while_listed_offline(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lock that is its own station, reached on demand: the lock, its battery sensor and
    its Lock operation event go unavailable once the device list repeats its offline
    status, show their states again when it lists the lock online, and the lock is not
    woken for it."""
    monkeypatch.setattr(lock_online, "OFFLINE_CONFIRM_SECONDS", 0.0)
    fake_cloud.devices[0]["params"].append(
        {"param_type": STANDALONE_LOCK_STATE_PARAM, "param_value": "4", "update_time": 1.7e9}
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    lock = entity_id_for(hass, LOCK_DOMAIN, VIDEO_LOCK_SN, LOCK_KEY)
    battery = entity_id_for(hass, "sensor", VIDEO_LOCK_SN, BATTERY_KEY)
    event = entity_id_for(hass, EVENT_DOMAIN, VIDEO_LOCK_SN, LOCK_OPERATION_EVENT_KEY)
    await wait_until(
        lambda: [state_of(hass, e) for e in (lock, battery)] == [LockState.LOCKED, "61"]
    )

    fake_cloud.set_online_status(VIDEO_LOCK_SN, hub_status="0")
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    await wait_until(
        lambda: [state_of(hass, e) for e in (lock, battery, event)] == [STATE_UNAVAILABLE] * 3
    )

    fake_cloud.set_online_status(VIDEO_LOCK_SN, hub_status="1")
    await entry.runtime_data.eufy.async_refresh_cloud_state()
    await wait_until(
        lambda: [state_of(hass, e) for e in (lock, battery)] == [LockState.LOCKED, "61"]
    )
    assert state_of(hass, event) != STATE_UNAVAILABLE
    assert fake_station.conn_inits == 0
