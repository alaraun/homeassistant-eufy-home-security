"""Entities per device kind of the library's model list.

Only a camera, a doorbell or a video smart lock gets camera, image, detection, button,
preset or pan/tilt entities. Every other paired device (keypad, other lock, sensor, any
other product) gets its device entry with the status diagnostics, its firmware entity and
the settings the library lists for its model. A model with the library's generic
profile (every capability unknown) gets no live stream.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from typing import Final

import pytest
from conftest import (
    PUSHED_THUMB_PATH,
    PUSHED_THUMBNAIL,
    entity_id_for,
    set_guard_mode,
    set_up_warm,
    wait_until,
)
from eufy_home_security import EufySecurity, ImageSource, entity_unique_id
from eufy_home_security.devices import (
    Capability,
    DeviceKind,
    Support,
    model_for_serial,
    product_name,
    profile_for_serial,
)
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation, camera_device
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.camera import CameraEntityFeature, async_get_image
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.eufy_home_security import detections, runtime
from custom_components.eufy_home_security.const import (
    BATTERY_KEY,
    CAMERA_KEY,
    CAPTURE_LIVE_IMAGE_KEY,
    CONF_CAMERA_IMAGE,
    CONF_LIVE_SNAPSHOT,
    DEFAULT_PRESET_KEY,
    DETECTION_EVENT_KEY,
    DOMAIN,
    DOORBELL_EVENT_KEY,
    FIRMWARE_KEY,
    LIVE_PRESET_KEY,
    LIVE_ZOOM_KEY,
    MODEL_KEY,
    MOTION_DETECTED_KEY,
    PAN_LEFT_KEY,
    PERSON_DETECTED_KEY,
    PET_DETECTED_KEY,
    REFRESH_IMAGE_KEY,
    SIGNAL_STRENGTH_KEY,
    VEHICLE_DETECTED_KEY,
)
from custom_components.eufy_home_security.snapshots import SnapshotManager

# Synthetic serials on real product prefixes of the library's model list.
KEYPAD_SN: Final = "T8960P0000000001"
LOCK_SN: Final = "T8510P0000000001"
OTHER_SN: Final = "T7401P0000000001"
ENTRY_SENSOR_SN: Final = "T8900P0000000001"
DOORBELL_SN: Final = "T8210P0000000001"
# A video smart lock: kind LOCK, filed under the eufy app's cameras.
VIDEO_LOCK_SN: Final = "T8530P0000000001"
CHIME_SN: Final = "T8021" + SYNTHETIC.station_sn[5:]
# A camera with the generic camera profile (eufyCam 2C).
GENERIC_CAMERA_SN: Final = "T8113P0000000001"
# A T8223 camera: a live open on its own, none behind a HomeBase 3 (WebRTC there).
WEBRTC_BEHIND_HB3_SN: Final = "T8223P0000000001"
# A Floodlight Cam E340: pan/tilt, presets and zoom from its eufy-app handler.
FLOODLIGHT_PTZ_SN: Final = "T8425P0000000001"
# A HomeBase 2 with the synthetic station's tail, so its key derivation is the fake's.
HOMEBASE_2_SN: Final = "T8010" + SYNTHETIC.station_sn[5:]

# The entity of every pan/tilt camera feature: none appears on a generic profile.
_PTZ_KEYS: Final = frozenset({DEFAULT_PRESET_KEY, LIVE_PRESET_KEY, LIVE_ZOOM_KEY})

# Every entity a camera or doorbell gets for its detections and stills.
_CAMERA_ENTITIES: Final = frozenset(
    {
        ("camera", CAMERA_KEY),
        ("binary_sensor", MOTION_DETECTED_KEY),
        ("binary_sensor", PERSON_DETECTED_KEY),
        ("binary_sensor", PET_DETECTED_KEY),
        ("binary_sensor", VEHICLE_DETECTED_KEY),
        ("event", DETECTION_EVENT_KEY),
        ("button", REFRESH_IMAGE_KEY),
    }
)
# The button only a camera with a live stream gets.
_LIVE_CAPTURE: Final = ("button", CAPTURE_LIVE_IMAGE_KEY)

# The status diagnostics and firmware entity a paired device gets (Battery only where
# the model has a level).
_STATUS_ENTITIES: Final = frozenset(
    {
        ("sensor", BATTERY_KEY),
        ("sensor", SIGNAL_STRENGTH_KEY),
        ("sensor", FIRMWARE_KEY),
        ("sensor", MODEL_KEY),
        ("update", FIRMWARE_KEY),
    }
)

# Platforms whose entities on a device are only ever camera ones.
_CAMERA_ONLY_DOMAINS: Final = frozenset({"camera", "image", "event", "button"})


@pytest.fixture
async def fake_station(request: pytest.FixtureRequest) -> AsyncIterator[FakeStation]:
    """The conftest station, with the serial a test passes indirectly (default HomeBase 3)."""
    station = FakeStation(serial=getattr(request, "param", SYNTHETIC.station_sn))
    set_guard_mode(station, station.guard_mode)
    station.images[PUSHED_THUMB_PATH] = PUSHED_THUMBNAIL
    await station.start()
    yield station
    station.stop()


def _pair(station: FakeStation, cloud: FakeCloud, serial: str) -> None:
    """Pair ``serial`` to ``station`` on channel 1, before setup."""
    cloud.devices.append(camera_device(serial, station_sn=station.serial, channel=1, name="Dev"))


def _entities_of(hass: HomeAssistant, serial: str) -> set[tuple[str, str]]:
    """Every registered ``(domain, key)`` on the device ``serial``."""
    prefix = entity_unique_id(serial, "x")[:-1]
    return {
        (entity.domain, entity.unique_id.removeprefix(prefix))
        for entity in er.async_get(hass).entities.values()
        if entity.platform == DOMAIN and entity.unique_id.startswith(prefix)
    }


@pytest.mark.parametrize(
    ("serial", "kind"),
    [
        (KEYPAD_SN, DeviceKind.KEYPAD),
        (LOCK_SN, DeviceKind.LOCK),
        (OTHER_SN, DeviceKind.OTHER),
        (ENTRY_SENSOR_SN, DeviceKind.SENSOR),
    ],
    ids=["keypad", "lock", "other", "sensor"],
)
async def test_a_device_other_than_a_camera_gets_status_entities_and_nothing_of_a_camera(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    serial: str,
    kind: DeviceKind,
) -> None:
    """A keypad, lock, sensor or other product: a device with its status, no camera.

    A Battery sensor only where the library says the model has a level.

    Its settings entities are what the library lists for its model; none of them is
    a camera, image, detection, button, preset or zoom entity.
    """
    model = model_for_serial(serial)
    assert model is not None and model.kind is kind
    _pair(fake_station, fake_cloud, serial)
    entry = await set_up_warm(hass, seed_warm_cache)

    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
    assert device is not None
    assert device.model == product_name(serial)
    entities = _entities_of(hass, serial)
    station = entry.runtime_data.coordinators[fake_station.serial].station
    if station.has_battery(serial) is False:
        assert ("sensor", BATTERY_KEY) not in entities
        assert _STATUS_ENTITIES - {("sensor", BATTERY_KEY)} <= entities
    else:
        assert _STATUS_ENTITIES <= entities
    assert not {domain for domain, _ in entities} & _CAMERA_ONLY_DOMAINS
    assert not {key for _, key in entities} & (
        {key for _, key in _CAMERA_ENTITIES | {_LIVE_CAPTURE}} | _PTZ_KEYS | {DOORBELL_EVENT_KEY}
    )


async def test_a_doorbell_gets_the_camera_entities_and_the_ring_event(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A doorbell is a camera that rings: camera, detections, stills and its ring event."""
    _pair(fake_station, fake_cloud, DOORBELL_SN)
    await set_up_warm(hass, seed_warm_cache)

    entities = _entities_of(hass, DOORBELL_SN)
    assert (
        _CAMERA_ENTITIES | _STATUS_ENTITIES | {_LIVE_CAPTURE, ("event", DOORBELL_EVENT_KEY)}
        <= entities
    )
    assert not {key for _, key in entities} & _PTZ_KEYS


async def test_a_video_smart_lock_gets_the_camera_entities_and_stays_a_lock(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A lock the eufy app files under its cameras gets a camera's entities and the ring
    event (the eufy app rings it as a video doorbell).

    Its kind stays the library's LOCK (the HomeBase card's per-mode actions read it).
    Behind a HomeBase 3 it has no live stream, so no Capture live image button.
    """
    model = model_for_serial(VIDEO_LOCK_SN)
    assert model is not None and model.kind is DeviceKind.LOCK
    assert detections.device_kind(VIDEO_LOCK_SN) is DeviceKind.LOCK
    assert detections.entity_kind(VIDEO_LOCK_SN) is DeviceKind.CAMERA
    assert detections.entity_kind(LOCK_SN) is DeviceKind.LOCK
    _pair(fake_station, fake_cloud, VIDEO_LOCK_SN)
    entry = await set_up_warm(hass, seed_warm_cache)

    station = entry.runtime_data.coordinators[fake_station.serial].station
    assert station.live_support(VIDEO_LOCK_SN).support is Support.UNKNOWN
    entities = _entities_of(hass, VIDEO_LOCK_SN)
    assert _CAMERA_ENTITIES | _STATUS_ENTITIES <= entities
    assert _LIVE_CAPTURE not in entities
    assert ("event", DOORBELL_EVENT_KEY) in entities


def _camera_state(hass: HomeAssistant, serial: str) -> State:
    entity_id = er.async_get(hass).async_get_entity_id(
        CAMERA_DOMAIN, DOMAIN, entity_unique_id(serial, CAMERA_KEY)
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state


@pytest.mark.parametrize("fake_station", [CHIME_SN], indirect=True)
@pytest.mark.parametrize("mode", ["hd", "thumbnail"])
async def test_video_lock_refresh_reads_its_own_chime_thumbnail(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    mode: str,
) -> None:
    """The S330's last picture is yesterday's indexed JPEG, even without a video."""
    _pair(fake_station, fake_cloud, VIDEO_LOCK_SN)
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_CAMERA_IMAGE: mode})
    manager: SnapshotManager = entry.runtime_data.snapshots
    recorded = (dt_util.now() - timedelta(days=1)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    day = int(recorded.strftime("%Y%m%d"))
    wanted = "/media/Camera01/events/lock.jpg"
    # The chime returns all devices' rows. Only one belongs to this lock and names
    # a station thumbnail; none of these rows has a recording path.
    fake_station.rows = [
        {
            "record_id": day * 100_000 + index,
            "device_sn": serial,
            "thumb_path": path,
            "start_time": (recorded + timedelta(minutes=index)).strftime("%Y-%m-%d %H:%M:%S"),
        }
        for index, (serial, path) in enumerate(
            [
                (VIDEO_LOCK_SN, wanted),
                (VIDEO_LOCK_SN, "/other/file.jpg"),
                (SYNTHETIC.camera_sn, "/media/Camera00/other.jpg"),
            ]
        )
    ]
    fake_station.images[wanted] = PUSHED_THUMBNAIL
    button = entity_id_for(hass, "button", VIDEO_LOCK_SN, REFRESH_IMAGE_KEY)
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    await wait_until(lambda: not manager.busy)

    assert fake_station.image_requests == [wanted]
    assert manager.source_for(VIDEO_LOCK_SN) == "thumbnail"
    assert manager.recorded_time_for(VIDEO_LOCK_SN) == recorded
    assert (await async_get_image(hass, _camera_state(hass, VIDEO_LOCK_SN).entity_id)).content == (
        PUSHED_THUMBNAIL
    )
    # No newer event: a refresh keeps the displayed image.
    fake_station.rows.clear()
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    await wait_until(lambda: not manager.busy)
    assert fake_station.image_requests == [wanted]
    assert manager.image_for(VIDEO_LOCK_SN) == PUSHED_THUMBNAIL
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("fake_station", [CHIME_SN], indirect=True)
async def test_video_lock_hd_only_keeps_the_trigger_frame(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Opting into HD only still requests the chime's recording."""
    _pair(fake_station, fake_cloud, VIDEO_LOCK_SN)
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_CAMERA_IMAGE: "hd_only"})
    station = entry.runtime_data.coordinators[fake_station.serial].station
    manager: SnapshotManager = entry.runtime_data.snapshots
    assert manager.refresh_source_for(station, VIDEO_LOCK_SN) is ImageSource.TRIGGER_FRAME
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("fake_station", [HOMEBASE_2_SN], indirect=True)
async def test_a_generic_camera_behind_a_homebase_2_gets_a_live_stream(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A generic-profile camera whose live open the library sends behind its station.

    The stream feature and the broadcast follow ``Station.live_support``; pan/tilt
    entities still follow the profile, which grades them unknown.
    """
    _pair(fake_station, fake_cloud, GENERIC_CAMERA_SN)
    entry = await set_up_warm(hass, seed_warm_cache)

    entities = _entities_of(hass, GENERIC_CAMERA_SN)
    assert _CAMERA_ENTITIES | _STATUS_ENTITIES | {_LIVE_CAPTURE} <= entities
    assert not {key for _, key in entities} & _PTZ_KEYS
    state = _camera_state(hass, GENERIC_CAMERA_SN)
    assert state.attributes["supported_features"] & CameraEntityFeature.STREAM
    streams = runtime.streaming(entry)
    assert streams is not None
    assert streams.has_camera(GENERIC_CAMERA_SN)
    assert streams.has_camera(SYNTHETIC.camera_sn)


async def test_a_camera_whose_open_the_library_lacks_behind_its_station_gets_no_stream(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The gate is the device on its station, not the model alone.

    A T8223's profile grades live video declared, but the library has no open for it
    behind a HomeBase 3: camera entity, no stream feature, no broadcast, no Capture live
    image button.
    """
    model_profile = profile_for_serial(WEBRTC_BEHIND_HB3_SN)
    assert model_profile is not None
    assert model_profile.support(Capability.LIVE_STREAM) is not Support.UNKNOWN
    _pair(fake_station, fake_cloud, WEBRTC_BEHIND_HB3_SN)
    entry = await set_up_warm(hass, seed_warm_cache)

    station = entry.runtime_data.coordinators[fake_station.serial].station
    assert station.live_support(WEBRTC_BEHIND_HB3_SN).support is Support.UNKNOWN
    entities = _entities_of(hass, WEBRTC_BEHIND_HB3_SN)
    assert _CAMERA_ENTITIES <= entities
    assert _LIVE_CAPTURE not in entities
    state = _camera_state(hass, WEBRTC_BEHIND_HB3_SN)
    assert not state.attributes["supported_features"] & CameraEntityFeature.STREAM
    streams = runtime.streaming(entry)
    assert streams is not None
    assert not streams.has_camera(WEBRTC_BEHIND_HB3_SN)
    assert streams.has_camera(SYNTHETIC.camera_sn)


async def test_a_camera_whose_handler_declares_pan_tilt_presets_and_zoom_gets_their_entities(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A T8425 behind a HomeBase 3: step buttons, preset selects and the live zoom."""
    _pair(fake_station, fake_cloud, FLOODLIGHT_PTZ_SN)
    entry = await set_up_warm(hass, seed_warm_cache)

    station = entry.runtime_data.coordinators[fake_station.serial].station
    for capability in (Capability.PTZ_CONTROL, Capability.PTZ_PRESETS, Capability.PTZ_ZOOM):
        assert station.ptz_support(FLOODLIGHT_PTZ_SN, capability).support is Support.DECLARED
    keys = {key for _, key in _entities_of(hass, FLOODLIGHT_PTZ_SN)}
    assert _PTZ_KEYS | {PAN_LEFT_KEY} <= keys


async def test_the_live_snapshot_option_asks_no_live_still_of_a_camera_without_a_live_stream(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """With Live snapshot on, a view of a camera without an image asks for a live still
    only where the camera has a live stream: the library would refuse the rest."""
    _pair(fake_station, fake_cloud, WEBRTC_BEHIND_HB3_SN)
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_LIVE_SNAPSHOT: True})
    asked: list[str] = []
    monkeypatch.setattr(
        SnapshotManager,
        "async_request_live",
        lambda _self, _station, serial: asked.append(serial),
    )

    for serial in (WEBRTC_BEHIND_HB3_SN, SYNTHETIC.camera_sn):
        with contextlib.suppress(HomeAssistantError):
            await async_get_image(hass, _camera_state(hass, serial).entity_id)

    assert asked == [SYNTHETIC.camera_sn]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
