"""The live views beside the cameras' own behind an NVR S4 Max (T8N00): one of all its
cameras, and one per lens of a two-lens camera by the Two-lens cameras option.

End to end on the library's loopback ``FakeRtcStation``, whose cameras list no lenses: the
lens list is patched in.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, cast
from urllib.parse import urlparse

import pytest
from conftest import entity_id_for, set_guard_mode, set_up_warm, wait_until
from eufy_home_security import (
    EufySecurity,
    GuardMode,
    LensView,
    Station,
    VideoCodec,
    entity_unique_id,
)
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from eufy_home_security.testing.cloud import camera_device, station_device
from eufy_home_security.testing.rtc import LICENSE, FakeRtcStation
from eufy_home_security.testing.rtc_media import FakeLiveDevice
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.camera import async_get_image, async_get_stream_source
from homeassistant.components.camera.helper import get_camera_from_entity_id
from homeassistant.components.stream import HLS_PROVIDER
from homeassistant.components.stream.const import RECORDER_PROVIDER
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from PIL import Image
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.eufy_home_security import detections, live_layouts, streaming
from custom_components.eufy_home_security.const import (
    CAMERA_GRID_KEY,
    CAMERA_KEY,
    CONF_LENS_VIEWS,
    CONF_LIVE_SNAPSHOT,
    CONF_WEBRTC_STATIONS,
    DOMAIN,
    LensViewsMode,
)

if not hasattr(Station, "live_grid_cameras"):
    pytest.skip("needs the library's live grid", allow_module_level=True)

NVR_SN: Final = "T8N00P4000000001"
CAMERA_SN: Final = "T8160P4000000002"
OTHER_SN: Final = "T8160P4000000003"
LENS_KEYS: Final = (f"{CAMERA_KEY}_main", f"{CAMERA_KEY}_sub")
HIDDEN: Final = er.RegistryEntryHider.INTEGRATION


@pytest.fixture
async def fake_rtc() -> AsyncIterator[FakeRtcStation]:
    server = FakeRtcStation(serial=NVR_SN, live_device=FakeLiveDevice(VideoCodec.H264))
    set_guard_mode(server.station, int(GuardMode.HOME))
    await server.start()
    yield server
    await server.close()
    assert server.refused == []


@pytest.fixture
def fake_cloud(fake_station: FakeStation, fake_rtc: FakeRtcStation) -> FakeCloud:
    cloud = FakeCloud.for_stations(fake_station)
    cloud.devices += [
        station_device(NVR_SN, name="Recorder")
        | {
            "p2p_license": LICENSE,
            "signaling_servers": ["127.0.0.1"],
            "webrtc_sdk_version": "1.0",
            "main_sw_version": "4.4.2.5",
        },
        camera_device(CAMERA_SN, station_sn=NVR_SN, name="Two lenses"),
        camera_device(OTHER_SN, station_sn=NVR_SN, channel=1, name="One lens"),
    ]
    cloud.owner_ids[NVR_SN] = SYNTHETIC.account_id
    return cloud


@pytest.fixture
def client_options(fake_rtc: FakeRtcStation) -> dict[str, Any]:
    return {"_rtc_options": {"ice_factory": fake_rtc.ice_factory, "signaling_port": fake_rtc.port}}


@pytest.fixture(autouse=True)
def two_lenses(monkeypatch: pytest.MonkeyPatch) -> None:
    """``CAMERA_SN`` lists a fixed and a moving lens; no still is taken on its own."""
    monkeypatch.setattr(
        Station, "lenses", lambda self, sn: ("fixed", "moving") if sn == CAMERA_SN else ()
    )
    monkeypatch.setattr(live_layouts._ExtraLiveView, "_wired", lambda self: False)


def _row(hass: HomeAssistant, serial: str, key: str) -> er.RegistryEntry | None:
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(CAMERA_DOMAIN, DOMAIN, entity_unique_id(serial, key))
    return None if entity_id is None else registry.async_get(entity_id)


def _hidden(hass: HomeAssistant, serial: str = CAMERA_SN) -> er.RegistryEntryHider | None:
    row = _row(hass, serial, CAMERA_KEY)
    assert row is not None
    return row.hidden_by


def _options(mode: LensViewsMode | None) -> dict[str, Any]:
    options: dict[str, Any] = {CONF_WEBRTC_STATIONS: True, CONF_LIVE_SNAPSHOT: False}
    return options if mode is None else options | {CONF_LENS_VIEWS: mode.value}


async def _set_mode(hass: HomeAssistant, entry: Any, mode: LensViewsMode) -> None:
    hass.config_entries.async_update_entry(entry, options=_options(mode))
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


async def _unload(hass: HomeAssistant, entry: Any) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("mode", "lenses", "hidden"),
    [
        (None, False, None),
        (LensViewsMode.COMBINED, False, None),
        (LensViewsMode.SPLIT, True, HIDDEN),
        (LensViewsMode.BOTH, True, None),
    ],
)
async def test_the_option_picks_the_cameras_of_a_two_lens_camera(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    mode: LensViewsMode | None,
    lenses: bool,
    hidden: er.RegistryEntryHider | None,
) -> None:
    """Only the two-lens camera is split or hidden; the recorder has its All cameras."""
    entry = await set_up_warm(hass, seed_warm_cache, options=_options(mode))
    if lenses:
        await wait_until(lambda: _row(hass, CAMERA_SN, LENS_KEYS[1]) is not None)

    assert [_row(hass, CAMERA_SN, key) is not None for key in LENS_KEYS] == [lenses, lenses]
    assert _hidden(hass) is hidden
    assert [_row(hass, OTHER_SN, key) for key in LENS_KEYS] == [None, None]
    assert _hidden(hass, OTHER_SN) is None
    assert _row(hass, NVR_SN, CAMERA_GRID_KEY) is not None
    await _unload(hass, entry)


async def test_another_choice_undoes_the_last_one_but_not_the_users(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    """Both shows the combined camera again, Combined removes the lens cameras, and a
    combined camera the user hid stays hidden."""
    entry = await set_up_warm(hass, seed_warm_cache, options=_options(LensViewsMode.SPLIT))
    await wait_until(lambda: _hidden(hass) is HIDDEN)
    await _set_mode(hass, entry, LensViewsMode.BOTH)
    assert _hidden(hass) is None
    assert _row(hass, CAMERA_SN, LENS_KEYS[0]) is not None
    await _set_mode(hass, entry, LensViewsMode.COMBINED)
    assert [_row(hass, CAMERA_SN, key) for key in LENS_KEYS] == [None, None]

    combined = entity_id_for(hass, CAMERA_DOMAIN, CAMERA_SN, CAMERA_KEY)
    user = er.RegistryEntryHider.USER
    er.async_get(hass).async_update_entity(combined, hidden_by=user)
    for mode in (LensViewsMode.SPLIT, LensViewsMode.BOTH):
        await _set_mode(hass, entry, mode)
        assert _hidden(hass) is user
    await _unload(hass, entry)


async def test_each_view_opens_its_own_layout(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """A lens camera asks for its lens, All cameras for the recorder's cameras in order.
    (An earlier view that had to yield may ask again.)"""
    asked: list[Any] = []
    # The grid call by name: the pinned library may not have it yet.
    open_live, open_grid = Station.async_open_live, cast(Any, Station).async_open_live_grid

    async def live(self: Station, sn: str, **kwargs: Any) -> Any:
        asked.append((sn, kwargs.get("lens_view")))
        kwargs.pop("lens_view", None)  # the fake camera lists no lenses
        return await open_live(self, sn, **kwargs)

    async def grid(self: Station, serials: Any) -> Any:
        asked.append(tuple(serials))
        return await open_grid(self, serials)

    monkeypatch.setattr(Station, "async_open_live", live)
    monkeypatch.setattr(Station, "async_open_live_grid", grid)
    entry = await set_up_warm(hass, seed_warm_cache, options=_options(LensViewsMode.SPLIT))
    await wait_until(lambda: _row(hass, CAMERA_SN, LENS_KEYS[1]) is not None)
    client = await hass_client_no_auth()
    responses = []
    async with asyncio.timeout(25):
        for serial, key in (
            (CAMERA_SN, LENS_KEYS[0]),
            (CAMERA_SN, LENS_KEYS[1]),
            (NVR_SN, CAMERA_GRID_KEY),
        ):
            url = await async_get_stream_source(
                hass, entity_id_for(hass, CAMERA_DOMAIN, serial, key)
            )
            assert url is not None
            parts = urlparse(url)
            response = await client.get(f"{parts.path}?{parts.query}")
            assert response.status == 200
            assert (await response.content.readexactly(188))[0] == 0x47
            responses.append(response)
    assert list(dict.fromkeys(asked)) == [
        (CAMERA_SN, LensView.MAIN),
        (CAMERA_SN, LensView.SUB),
        (CAMERA_SN, OTHER_SN),
    ]
    for response in responses:
        response.close()
    await _unload(hass, entry)


async def test_a_recording_of_a_view_is_no_viewer_and_keeps_its_file(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """As on a camera: ``camera.record`` may not take the station, nor lose its file when
    another view does; setting the cameras up asks for none."""
    entry = await set_up_warm(hass, seed_warm_cache, options=_options(LensViewsMode.SPLIT))
    await wait_until(lambda: _row(hass, CAMERA_SN, LENS_KEYS[1]) is not None)
    registry = streaming.stream_registry(hass)
    for serial, key in ((CAMERA_SN, LENS_KEYS[0]), (NVR_SN, CAMERA_GRID_KEY)):
        camera = get_camera_from_entity_id(hass, entity_id_for(hass, CAMERA_DOMAIN, serial, key))
        assert isinstance(camera, live_layouts._ExtraLiveView)
        assert camera._key not in registry.asked
        stream = await camera.async_create_stream()
        assert stream is not None
        stops: list[bool] = []

        async def stop(stops: list[bool] = stops) -> None:
            stops.append(True)

        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(stream, "stop", stop)
            recorder = stream.add_provider(RECORDER_PROVIDER)
            assert not registry.recently_asked(camera._key)
            await camera._async_on_taken_over()
            assert not stops
            await stream.remove_provider(recorder)
            hls = stream.add_provider(HLS_PROVIDER)
            assert registry.recently_asked(camera._key)
            await camera._async_on_taken_over()
            assert stops
            await stream.remove_provider(hls)
        await stream.stop()
    await _unload(hass, entry)


async def test_the_other_actions_belong_to_the_cameras_own_entity(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """All cameras and the lens cameras refuse presets and recording with a message."""
    entry = await set_up_warm(hass, seed_warm_cache, options=_options(LensViewsMode.SPLIT))
    await wait_until(lambda: _row(hass, CAMERA_SN, LENS_KEYS[1]) is not None)
    for serial, key in ((CAMERA_SN, LENS_KEYS[0]), (NVR_SN, CAMERA_GRID_KEY)):
        target = {"entity_id": entity_id_for(hass, CAMERA_DOMAIN, serial, key)}
        for action, data in (
            ("pan_tilt", {"direction": "left"}),
            ("zoom", {"direction": "in"}),
            ("goto_preset", {"preset": 1}),
            ("record", {}),
        ):
            with pytest.raises(ServiceValidationError):
                await hass.services.async_call(DOMAIN, action, data, blocking=True, target=target)
    await _unload(hass, entry)


async def test_a_view_shows_its_own_still_once_it_took_one(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The still of a view is read from its own URL, kept across a reload, and not taken
    while a camera is watched."""
    took: list[str] = []

    async def frame(_hass: HomeAssistant, url: str) -> bytes:
        took.append(url)
        return b"own still"

    monkeypatch.setattr(live_layouts, "_async_stream_frame", frame)
    entry = await set_up_warm(hass, seed_warm_cache, options=_options(LensViewsMode.SPLIT))
    await wait_until(lambda: _row(hass, CAMERA_SN, LENS_KEYS[1]) is not None)
    entity_id = entity_id_for(hass, CAMERA_DOMAIN, CAMERA_SN, LENS_KEYS[1])
    view = hass.data["entity_components"][CAMERA_DOMAIN].get_entity(entity_id)
    await wait_until(lambda: view.available)

    registry = streaming.stream_registry(hass)
    monkeypatch.setattr(live_layouts, "_STILL_CLOSE_POLLS", 1)
    with monkeypatch.context() as patched:
        patched.setitem(registry.watching, CAMERA_SN, 1)
        await view._async_take_still()
    assert took == []
    await view._async_take_still()
    await view._async_take_still()  # too soon for another
    assert len(took) == 1
    assert f"{CAMERA_SN}_sub" in took[0]
    assert (await async_get_image(hass, entity_id)).content == b"own still"

    await _set_mode(hass, entry, LensViewsMode.BOTH)
    assert (await async_get_image(hass, entity_id)).content == b"own still"
    await _unload(hass, entry)


@pytest.mark.parametrize(("battery", "wired"), [(False, True), (True, False), (None, False)])
def test_a_still_is_taken_unasked_only_without_a_battery(
    monkeypatch: pytest.MonkeyPatch, battery: bool | None, wired: bool
) -> None:
    monkeypatch.undo()

    class _Station:
        def has_battery(self, serial: str) -> bool | None:
            return False if serial == OTHER_SN else battery

    view = object.__new__(live_layouts.EufyGridCamera)
    view._station = _Station()  # type: ignore[assignment]
    view._shows = (OTHER_SN, CAMERA_SN)
    assert view._wired() is wired


async def test_a_frame_comes_from_the_decoder_and_a_missing_one_is_none(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The decoder's output is the still; one that prints nothing gives none, and one that
    hangs is ended."""
    decoder = tmp_path / "decoder"
    decoder.touch(mode=0o755)
    monkeypatch.setattr(live_layouts, "ffmpeg_command", lambda _hass: [str(decoder)])
    for script, image in (("printf still", b"still"), ("true", None)):
        decoder.write_text(f"#!/bin/sh\n{script}\n")
        assert await live_layouts._async_stream_frame(hass, "http://x/y") == image
    decoder.write_text("#!/bin/sh\nexec sleep 20\n")
    monkeypatch.setattr(live_layouts, "_STILL_TIMEOUT", 0.2)
    with pytest.raises(TimeoutError):
        await live_layouts._async_stream_frame(hass, "http://x/y")


def _jpeg(size: tuple[int, int], *halves: str) -> bytes:
    image = Image.new("RGB", size, halves[0])
    if len(halves) > 1:
        image.paste(Image.new("RGB", (size[0], size[1] // 2), halves[1]), (0, size[1] // 2))
    out = io.BytesIO()
    image.save(out, "JPEG")
    return out.getvalue()


def _colour(data: bytes, at: tuple[int, int]) -> str:
    with Image.open(io.BytesIO(data)) as image:
        red, _green, blue = image.convert("RGB").getpixel(at)  # type: ignore[misc]
    return "red" if red > 200 else "blue" if blue > 200 else "black"


@pytest.mark.parametrize(("size", "shown"), [(0, 0), (2, 0), (3, 3), (16, 3)])
def test_all_cameras_needs_a_grid_that_holds_every_camera(
    monkeypatch: pytest.MonkeyPatch, size: int, shown: int
) -> None:
    """A recorder whose picture holds fewer cameras than it has gets no All cameras."""
    serials = dict.fromkeys(("A", "B", "C"))
    module = detections
    monkeypatch.setattr(module, "paired_device_kinds", lambda station: serials)
    monkeypatch.setattr(module, "has_detection_entities", lambda kind: True)
    monkeypatch.setattr(module, "has_live_stream", lambda station, serial: True)
    station: Any = SimpleNamespace(live_grid_cameras=size)
    assert module.grid_cameras(station) == tuple(serials)[:shown]


def test_a_stacked_still_is_cut_to_the_lens() -> None:
    """The fixed lens is the upper half; a still of one lens, or no picture, stays."""
    stacked = _jpeg((160, 180), "red", "blue")
    assert _colour(live_layouts._lens_still(stacked, LensView.MAIN), (80, 45)) == "red"
    assert _colour(live_layouts._lens_still(stacked, LensView.SUB), (80, 45)) == "blue"
    for other in (_jpeg((160, 90), "red"), b"no picture"):
        assert live_layouts._lens_still(other, LensView.SUB) == other


def test_the_grid_still_places_the_cameras_in_order() -> None:
    red, blue = _jpeg((160, 90), "red"), _jpeg((160, 180), "blue", "red")
    still = live_layouts._grid_still([red, None, blue, b"no picture"])
    assert [_colour(still, at) for at in ((320, 180), (960, 180), (320, 540), (960, 540))] == [
        "red",
        "black",
        "blue",
        "black",
    ]
