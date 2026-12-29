"""A station the eufy app reaches only over WebRTC, served with the experimental option.

End to end on the library's loopback ``FakeRtcStation`` (signaling server, ICE pipe and
the station's data channel) beside the usual P2P ``FakeStation``. The library serves
such a station for commands, settings, guard mode and events, and carries one live call at
a time for the cameras behind it; it refuses their recordings.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace
from typing import Any, Final
from unittest.mock import AsyncMock
from urllib.parse import urlparse

import pytest
from conftest import entity_id_for, set_guard_mode, set_up_warm, state_of, wait_until
from eufy_home_security import (
    DeviceBusyError,
    DeviceTimeoutError,
    EufySecurity,
    GuardMode,
    ImageSource,
    LiveCallBusyError,
    Station,
    UnsupportedError,
    ValueSource,
    VideoCodec,
    entity_unique_id,
    redact_serial,
)
from eufy_home_security.models import STATION_CHANNEL
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from eufy_home_security.testing.cloud import camera_device, station_device
from eufy_home_security.testing.rtc import LICENSE, FakeRtcStation
from eufy_home_security.testing.rtc_media import FakeLiveDevice
from homeassistant.components.alarm_control_panel import DOMAIN as ALARM_DOMAIN
from homeassistant.components.alarm_control_panel import SERVICE_ALARM_ARM_AWAY
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button import SERVICE_PRESS
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.camera import (
    CameraEntityFeature,
    CameraWebRTCProvider,
    async_get_image,
    async_get_stream_source,
    async_register_webrtc_provider,
)
from homeassistant.components.camera.helper import get_camera_from_entity_id
from homeassistant.components.stream import HLS_PROVIDER
from homeassistant.components.stream.const import RECORDER_PROVIDER
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_SUPPORTED_FEATURES,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.setup import async_setup_component
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator
from stored_tables import PRO_AWAY_TABLE_PARAM, stored_away_table

from custom_components.eufy_home_security import camera as eufy_camera
from custom_components.eufy_home_security import (
    errors,
    homebase,
    runtime,
    streaming,
    talkback,
)
from custom_components.eufy_home_security.const import (
    ATTR_LIVE_TAKEN_OVER_AT,
    CAMERA_KEY,
    CAPTURE_LIVE_IMAGE_KEY,
    CONF_LIVE_SNAPSHOT,
    CONF_WEBRTC_STATIONS,
    DOMAIN,
    GUARD_MODE_KEY,
    ISSUE_STATION_WEBRTC_ONLY,
    ISSUE_STATION_WEBRTC_OPTION,
    ISSUE_STATION_WEBRTC_UNAVAILABLE,
    SERVICE_RECORD,
)

# A HomeBase Professional S1 (the eufy app reaches it only over WebRTC) and two cameras
# paired to it: synthetic serials.
RTC_STATION_SN: Final = "T9000P4000000001"
RTC_CAMERA_SN: Final = "T8160P4000000002"
OTHER_RTC_CAMERA_SN: Final = "T8160P4000000003"
_LOGGER: Final = "custom_components.eufy_home_security"
# The station methods that open live video or a recording.
_MEDIA_METHODS: Final = (
    "async_open_live",
    "async_camera_image",
    "async_snapshot",
    "async_preset_image",
    "async_play_recording",
    "async_download_recording",
    "async_event_trigger_frame",
)


@pytest.fixture
async def fake_rtc() -> AsyncIterator[FakeRtcStation]:
    """The started loopback WebRTC station; it refused no packet of the client."""
    device = FakeLiveDevice(VideoCodec.H264)
    server = FakeRtcStation(serial=RTC_STATION_SN, live_device=device)
    set_guard_mode(server.station, int(GuardMode.HOME))
    await server.start()
    yield server
    await server.close()
    assert server.refused == []
    assert device.refused == []


@pytest.fixture
def fake_cloud(fake_station: FakeStation, fake_rtc: FakeRtcStation) -> FakeCloud:
    """The P2P fake station, and the WebRTC station with its WebRTC inputs and cameras."""
    cloud = FakeCloud.for_stations(fake_station)
    cloud.devices += [
        station_device(RTC_STATION_SN, name="Pro")
        | {
            "p2p_license": LICENSE,
            "signaling_servers": ["127.0.0.1"],
            "webrtc_sdk_version": "1.0",
            # A T9000 firmware that takes sealed commands, as the fake does.
            "main_sw_version": "4.1.0.0",
        },
        camera_device(RTC_CAMERA_SN, station_sn=RTC_STATION_SN, name="Behind pro"),
        camera_device(OTHER_RTC_CAMERA_SN, station_sn=RTC_STATION_SN, channel=1, name="Beside it"),
    ]
    cloud.owner_ids[RTC_STATION_SN] = SYNTHETIC.account_id
    return cloud


@pytest.fixture
def client_options(fake_rtc: FakeRtcStation) -> dict[str, Any]:
    """The library's test seam that points the WebRTC link at the loopback fake."""
    return {
        "_rtc_options": {
            "ice_factory": fake_rtc.ice_factory,
            "signaling_port": fake_rtc.port,
        }
    }


@pytest.fixture
def media_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """``(method, station serial)`` of every media call on a station, passed through."""
    calls: list[tuple[str, str]] = []
    for name in _MEDIA_METHODS:
        original = getattr(Station, name)

        def spy(
            self: Station, *args: Any, _name: str = name, _original: Any = original, **kwargs: Any
        ) -> Any:
            calls.append((_name, self.serial))
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(Station, name, spy)
    return calls


def _skip_issue(hass: HomeAssistant, entry_id: str, key: str) -> ir.IssueEntry | None:
    return errors.case_issue(hass, errors.skipped_devices_issue_base(entry_id, key))


async def test_a_station_that_reports_its_mode_tables_asks_eufy_for_none(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_rtc: FakeRtcStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A HomeBase Professional S1 stores its tables itself: opening its card fetches no
    device list, also while eufy lists another table for it."""
    fake_rtc.station.params[STATION_CHANNEL][PRO_AWAY_TABLE_PARAM] = stored_away_table(9)
    fake_cloud.set_station_params(RTC_STATION_SN, {PRO_AWAY_TABLE_PARAM: stored_away_table(1)})
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True})
    station = entry.runtime_data.coordinators[RTC_STATION_SN].station
    await wait_until(
        lambda: (
            station.config is not None
            and station.config.sources.get("mode_tables.away") is ValueSource.P2P
        )
    )
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, RTC_STATION_SN), entry.entry_id
    )
    assert device is not None
    fake_cloud.calls.clear()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id({"type": homebase.WS_HOMEBASE_SUBSCRIBE, "device_id": device.id})
    assert (await client.receive_json())["success"]
    payload = (await client.receive_json())["event"]

    assert payload["sources"]["mode_tables.away"] == "p2p"
    assert entry.runtime_data.card_refresh is None
    assert "devices" not in {call.partition("@")[0] for call in fake_cloud.calls}


async def test_with_the_option_on_the_station_gets_its_panel_and_streaming_cameras(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    client_rtc: list[bool],
    seed_warm_cache: Callable[..., None],
    media_calls: list[tuple[str, str]],
) -> None:
    """The station is built over WebRTC with its guard-mode panel, which arms it; its
    camera offers a stream and a Capture live image button, its image view opens nothing,
    and no repair names it."""
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True})

    assert client_rtc == [True]
    eufy = entry.runtime_data.eufy
    assert eufy.skipped_devices == ()
    assert set(entry.runtime_data.coordinators) == {SYNTHETIC.station_sn, RTC_STATION_SN}
    for key in (
        ISSUE_STATION_WEBRTC_ONLY,
        ISSUE_STATION_WEBRTC_OPTION,
        ISSUE_STATION_WEBRTC_UNAVAILABLE,
    ):
        assert _skip_issue(hass, entry.entry_id, key) is None

    panel = entity_id_for(hass, ALARM_DOMAIN, RTC_STATION_SN, GUARD_MODE_KEY)
    await wait_until(lambda: hass.states.get(panel) is not None)
    sent = len(fake_rtc.commands)
    await hass.services.async_call(
        ALARM_DOMAIN, SERVICE_ALARM_ARM_AWAY, {ATTR_ENTITY_ID: panel}, blocking=True
    )
    await wait_until(lambda: fake_rtc.station.guard_mode == int(GuardMode.AWAY))
    assert len(fake_rtc.commands) > sent

    fake_rtc.station.reply_to_settings = True
    setting = entity_id_for(
        hass, SWITCH_DOMAIN, RTC_STATION_SN, "device_cross_cam_assistance_switch"
    )
    assert state_of(hass, setting) == STATE_OFF
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: setting}, blocking=True
    )
    await wait_until(lambda: state_of(hass, setting) == STATE_ON)

    camera = entity_id_for(hass, CAMERA_DOMAIN, RTC_CAMERA_SN, CAMERA_KEY)
    state = hass.states.get(camera)
    assert state is not None
    assert state.attributes[ATTR_SUPPORTED_FEATURES] & CameraEntityFeature.STREAM
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, camera)
    await hass.async_block_till_done()
    assert [call for call in media_calls if call[1] == RTC_STATION_SN] == []
    registry = er.async_get(hass)
    stream_manager = runtime.streaming(entry)
    assert stream_manager is not None
    for serial in (RTC_CAMERA_SN, SYNTHETIC.camera_sn):
        capture = registry.async_get_entity_id(
            BUTTON_DOMAIN, DOMAIN, entity_unique_id(serial, CAPTURE_LIVE_IMAGE_KEY)
        )
        assert capture is not None, serial
        assert stream_manager.has_camera(serial), serial
    p2p_camera = entity_id_for(hass, CAMERA_DOMAIN, SYNTHETIC.camera_sn, CAMERA_KEY)
    p2p_state = hass.states.get(p2p_camera)
    assert p2p_state is not None
    assert p2p_state.attributes[ATTR_SUPPORTED_FEATURES] & CameraEntityFeature.STREAM
    station = entry.runtime_data.coordinators[RTC_STATION_SN].station
    assert set(station.image_sources(RTC_CAMERA_SN)) == {ImageSource.THUMBNAIL, ImageSource.LIVE}
    storage = entry.runtime_data.storage[RTC_STATION_SN]
    await wait_until(lambda: storage.data is not None)
    assert storage.last_update_success
    # The spy sees a media call, and the library refuses a recording on this station.
    with pytest.raises(UnsupportedError):
        await station.async_snapshot(RTC_CAMERA_SN, recording="/zx/clip.zxvideo")
    assert media_calls == [("async_snapshot", RTC_STATION_SN)]

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert isinstance(data, dict)
    assert data["options"] == {CONF_WEBRTC_STATIONS: True}

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_with_the_option_off_the_station_is_left_out_with_its_repair(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    client_rtc: list[bool],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An entry that never saved the option builds the client without WebRTC: the station
    and its camera are skipped and named by the repair that offers the option."""
    entry = await set_up_warm(hass, seed_warm_cache)

    assert client_rtc == [False]
    reasons = {s.reason for s in entry.runtime_data.eufy.skipped_devices}
    assert reasons == {"rtc_unavailable"}
    assert set(entry.runtime_data.coordinators) == {SYNTHETIC.station_sn}
    assert _skip_issue(hass, entry.entry_id, ISSUE_STATION_WEBRTC_OPTION) is not None
    assert _skip_issue(hass, entry.entry_id, ISSUE_STATION_WEBRTC_ONLY) is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


_ANSWER_KEY = "Zq7wXv3mPa9sLk2d"
_ANSWER_IV = "Rt5yUi8oPl1kJh4g"


@pytest.mark.parametrize(
    ("answer_key", "answer_iv", "carried"),
    [(None, None, "absent"), (_ANSWER_KEY, _ANSWER_IV, "differs")],
    ids=["no-answer-key", "answer-key"],
)
async def test_the_diagnostics_carry_the_webrtc_connect_record_without_an_address(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    answer_key: str | None,
    answer_iv: str | None,
    carried: str,
) -> None:
    """The WebRTC station's session figures hold the library's connect record (steps, answer codes,
    candidate types, the selected pair, how the call answer carried its key and IV), dumped as it
    is; the P2P station's record is None and its figures carry its handshake reply's shape.
    Nothing in the download names an address, the station's serial, its license or the answer's
    key or IV."""
    fake_rtc.crypto_key = answer_key
    fake_rtc.crypto_iv = answer_iv
    entry = await set_up_warm(hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True})
    station = entry.runtime_data.coordinators[RTC_STATION_SN].station
    await wait_until(lambda: station.connected)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert isinstance(data, dict)
    stations = data["stations"]
    rtc = stations[redact_serial(RTC_STATION_SN)]["session"]["rtc"]
    assert rtc["connects"] >= 1
    assert rtc["last_steps"][-1] == "data_channel"
    assert rtc["answer_codes"].get("200", 0) >= 1
    assert rtc["local_candidates"]
    assert rtc["selected_pair"] is not None
    assert set(rtc["selected_pair"]) <= {"host", "srflx", "prflx", "relay", "other"}
    assert rtc["answer_crypto_key"] == carried
    assert rtc["answer_crypto_iv"] == carried
    assert rtc["commands_returned_unopened"] == 0
    p2p_session = stations[redact_serial(SYNTHETIC.station_sn)]["session"]
    assert p2p_session["rtc"] is None
    # The P2P station's handshake reply shape, for a station whose reply is not read.
    assert p2p_session["conn_init_reply"]["length"] > 0

    text = json.dumps(data)
    for private in (
        "127.0.0.1",
        RTC_STATION_SN,
        RTC_CAMERA_SN,
        LICENSE,
        SYNTHETIC.station_ip,
        _ANSWER_KEY,
        _ANSWER_IV,
    ):
        assert private not in text, private

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


# ── one live call per station ─────────────────────────────────────────────────


async def _stream_path(hass: HomeAssistant, serial: str) -> str:
    """The camera's stream URL without its base (path and secret query)."""
    camera = entity_id_for(hass, CAMERA_DOMAIN, serial, CAMERA_KEY)
    url = await async_get_stream_source(hass, camera)
    assert url is not None
    parts = urlparse(url)
    return f"{parts.path}?{parts.query}"


def _lines(caplog: pytest.LogCaptureFixture, text: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name.startswith(_LOGGER) and text in r.getMessage()]


async def test_the_camera_asked_for_last_takes_the_stations_one_live_call(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """A viewer who opens another camera gets it: the open view ends, and its redial does
    not take the station back."""
    entry = await set_up_warm(
        hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True, CONF_LIVE_SNAPSHOT: False}
    )
    client = await hass_client_no_auth()
    path = await _stream_path(hass, RTC_CAMERA_SN)
    view = await client.get(path)
    assert (await view.content.readexactly(188))[0] == 0x47

    other = await client.get(await _stream_path(hass, OTHER_RTC_CAMERA_SN))
    assert other.status == 200
    assert (await other.content.readexactly(188))[0] == 0x47
    async with asyncio.timeout(10):
        await view.content.read()  # a normal end
    redial = await client.get(path)
    assert redial.status == 503
    assert (await other.content.readexactly(188))[0] == 0x47

    for response in (view, other, redial):
        response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_one_camera_of_the_station_is_live_at_a_time(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
    media_calls: list[tuple[str, str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """While one camera's view is open, a second viewer of it shares the call; the other
    camera's URL, dialled without a viewer asking for it, answers 503 with a log line, its
    record action says why, and its Capture live image keeps what it shows. Once the view
    closes, the other camera streams."""
    entry = await set_up_warm(
        hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True, CONF_LIVE_SNAPSHOT: False}
    )
    manager = entry.runtime_data.snapshots
    client = await hass_client_no_auth()
    path, other_path = [
        await _stream_path(hass, serial) for serial in (RTC_CAMERA_SN, OTHER_RTC_CAMERA_SN)
    ]
    streaming.stream_registry(hass).asked.clear()
    opens = media_calls.count

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        view = await client.get(path)
        assert (await view.content.readexactly(188))[0] == 0x47
        shared = await client.get(path)
        assert (await shared.content.readexactly(188))[0] == 0x47
        assert opens(("async_open_live", RTC_STATION_SN)) == 1

        refused = await client.get(other_path)
        assert refused.status == 503
        assert await refused.read() == b""
        (line,) = _lines(caplog, "a live view of its station is open or opening")
        assert line.levelno == logging.INFO
        assert redact_serial(OTHER_RTC_CAMERA_SN) in line.getMessage()

        with pytest.raises(HomeAssistantError) as raised:
            await hass.services.async_call(
                DOMAIN,
                SERVICE_RECORD,
                {
                    ATTR_ENTITY_ID: entity_id_for(
                        hass, CAMERA_DOMAIN, OTHER_RTC_CAMERA_SN, CAMERA_KEY
                    )
                },
                blocking=True,
                return_response=True,
            )
        assert raised.value.translation_key == "live_call_busy"

        button = entity_id_for(hass, BUTTON_DOMAIN, OTHER_RTC_CAMERA_SN, CAPTURE_LIVE_IMAGE_KEY)
        await hass.services.async_call(
            BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: button}, blocking=True
        )
        await wait_until(lambda: not manager.busy)
        assert manager.source_for(OTHER_RTC_CAMERA_SN) is None
        assert "a live view of its station" in _lines(caplog, "Live capture of")[-1].getMessage()
        assert _lines(caplog, "preset capture") == []
        # The refusals left the open view alone.
        assert (await view.content.readexactly(188))[0] == 0x47

        view.close()
        shared.close()
        broadcast = _broadcast(entry, RTC_CAMERA_SN)
        await wait_until(lambda: not broadcast.running)
        taken = await client.get(other_path)
        assert taken.status == 200
        assert (await taken.content.readexactly(188))[0] == 0x47
        taken.close()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _broadcast(entry: Any, serial: str) -> Any:
    streams = runtime.streaming(entry)
    assert streams is not None
    broadcast = streams.broadcast(serial)
    assert broadcast is not None
    return broadcast


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (LiveCallBusyError("busy"), "a live view of its station is open or opening"),
        (DeviceBusyError("busy"), "camera busy with a preset capture"),
    ],
    ids=["live-call", "preset"],
)
async def test_a_background_still_names_what_the_camera_is_busy_with(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
    error: DeviceBusyError,
    said: str,
) -> None:
    """The automatic live still refused as busy keeps the camera without an image and logs
    the reason of that refusal."""
    entry = await set_up_warm(
        hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True, CONF_LIVE_SNAPSHOT: True}
    )
    manager = entry.runtime_data.snapshots

    async def refuse(_self: Station, *_args: Any, **_kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(Station, "async_camera_image", refuse)
    station = entry.runtime_data.coordinators[RTC_STATION_SN].station
    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        manager.async_request_live(station, RTC_CAMERA_SN)
        await wait_until(lambda: not manager.busy)

    (line,) = _lines(caplog, "A camera still of")
    assert said in line.getMessage()
    assert manager.source_for(RTC_CAMERA_SN) is None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


# ── the camera asked for last ─────────────────────────────────────────────────


async def _set_up(hass: HomeAssistant, seed_warm_cache: Callable[..., None]) -> Any:
    return await set_up_warm(
        hass, seed_warm_cache, options={CONF_WEBRTC_STATIONS: True, CONF_LIVE_SNAPSHOT: False}
    )


async def _watch(client: Any, path: str) -> Any:
    view = await client.get(path)
    assert view.status == 200
    assert (await view.content.readexactly(188))[0] == 0x47
    return view


def _taken_over_at(hass: HomeAssistant, serial: str) -> str | None:
    state = hass.states.get(entity_id_for(hass, CAMERA_DOMAIN, serial, CAMERA_KEY))
    assert state is not None
    value: str | None = state.attributes.get(ATTR_LIVE_TAKEN_OVER_AT)
    return value


async def test_taking_a_station_leaves_the_views_of_other_stations(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """A view behind another station of the account goes on when a camera takes over."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    elsewhere = await _watch(client, await _stream_path(hass, SYNTHETIC.camera_sn))
    first = await _watch(client, await _stream_path(hass, RTC_CAMERA_SN))
    second = await _watch(client, await _stream_path(hass, OTHER_RTC_CAMERA_SN))
    assert not _broadcast(entry, RTC_CAMERA_SN).running
    assert _broadcast(entry, SYNTHETIC.camera_sn).running
    for view in (elsewhere, first, second):
        view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_an_hls_viewer_who_comes_back_takes_the_station(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """Home Assistant keeps the camera's stream, so a later request does not read the URL."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    camera = get_camera_from_entity_id(
        hass, entity_id_for(hass, CAMERA_DOMAIN, RTC_CAMERA_SN, CAMERA_KEY)
    )
    path = await _stream_path(hass, RTC_CAMERA_SN)
    assert await camera.async_create_stream() is not None
    streaming.stream_registry(hass).asked.clear()
    other = await _watch(client, await _stream_path(hass, OTHER_RTC_CAMERA_SN))

    stream = await camera.async_create_stream()
    assert stream is not None
    provider = stream.add_provider(HLS_PROVIDER)
    back = await _watch(client, path)
    await stream.remove_provider(provider)
    for view in (other, back):
        view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_home_assistants_camera_record_ends_no_view(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """An automation that records another camera does not end what a person watches."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    view = await _watch(client, await _stream_path(hass, RTC_CAMERA_SN))
    path = await _stream_path(hass, OTHER_RTC_CAMERA_SN)
    camera = get_camera_from_entity_id(
        hass, entity_id_for(hass, CAMERA_DOMAIN, OTHER_RTC_CAMERA_SN, CAMERA_KEY)
    )
    stream = await camera.async_create_stream()
    assert stream is not None
    recorder = stream.add_provider(RECORDER_PROVIDER)
    refused = await client.get(path)
    assert refused.status == 503
    assert _broadcast(entry, RTC_CAMERA_SN).running
    await stream.remove_provider(recorder)
    view.close()
    refused.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_an_older_request_does_not_end_a_newer_view(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """A view that failed by itself is dialled again; a camera asked for since keeps the station."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    path = await _stream_path(hass, RTC_CAMERA_SN)
    first = await _watch(client, path)
    await _broadcast(entry, RTC_CAMERA_SN).aclose()
    second = await _watch(client, await _stream_path(hass, OTHER_RTC_CAMERA_SN))
    redial = await client.get(path)
    assert redial.status == 503
    assert _broadcast(entry, OTHER_RTC_CAMERA_SN).running
    for view in (first, second, redial):
        view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_view_a_clip_records_from_is_not_ended(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """The record action's clip runs to its end; the other camera is refused meanwhile."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    camera = entity_id_for(hass, CAMERA_DOMAIN, RTC_CAMERA_SN, CAMERA_KEY)
    clip = hass.async_create_task(
        hass.services.async_call(
            DOMAIN,
            SERVICE_RECORD,
            {ATTR_ENTITY_ID: camera, "duration": 5},
            blocking=True,
            return_response=True,
        )
    )
    broadcast = _broadcast(entry, RTC_CAMERA_SN)
    await wait_until(lambda: bool(broadcast.header))
    refused = await client.get(await _stream_path(hass, OTHER_RTC_CAMERA_SN))
    assert refused.status == 503
    refused.close()
    saved: Any = await clip
    assert saved[camera]["complete"] is True
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_camera_that_lost_the_station_says_when(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The card reads it and stops, where it would ask for the camera again. A camera watched
    over WebRTC only has no stream to stop."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    camera = entity_id_for(hass, CAMERA_DOMAIN, RTC_CAMERA_SN, CAMERA_KEY)
    first = await _watch(client, await _stream_path(hass, RTC_CAMERA_SN))
    state = hass.states.get(camera)
    assert state is not None
    assert ATTR_LIVE_TAKEN_OVER_AT not in state.attributes
    second = await _watch(client, await _stream_path(hass, OTHER_RTC_CAMERA_SN))
    await hass.async_block_till_done()
    state = hass.states.get(camera)
    assert state is not None
    assert state.attributes[ATTR_LIVE_TAKEN_OVER_AT]
    assert state.state_info is not None
    assert ATTR_LIVE_TAKEN_OVER_AT in state.state_info["unrecorded_attributes"]
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
    for view in (first, second):
        view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_talk_keeps_the_view_it_goes_through_and_no_other(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """A view somebody talks through is not ended; a talk at another station's camera keeps
    nothing here."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    first = await _watch(client, await _stream_path(hass, RTC_CAMERA_SN))
    sessions: dict[str, Any] = hass.data[talkback._SESSIONS]
    sessions["camera.talk"] = SimpleNamespace(
        target=SimpleNamespace(broadcast=_broadcast(entry, RTC_CAMERA_SN))
    )
    refused = await client.get(await _stream_path(hass, OTHER_RTC_CAMERA_SN))
    assert refused.status == 503
    assert _broadcast(entry, RTC_CAMERA_SN).running
    await hass.async_block_till_done()
    assert _taken_over_at(hass, RTC_CAMERA_SN) is None

    sessions["camera.talk"].target.broadcast = _broadcast(entry, SYNTHETIC.camera_sn)
    second = await _watch(client, await _stream_path(hass, OTHER_RTC_CAMERA_SN))
    assert not _broadcast(entry, RTC_CAMERA_SN).running
    sessions.clear()
    for view in (first, refused, second):
        view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_adding_the_cameras_is_no_request_and_unloading_forgets_them(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Home Assistant reads each camera's URL when it is added, to pick a WebRTC provider."""
    read: list[str] = []

    class Provider(CameraWebRTCProvider):
        @property
        def domain(self) -> str:
            return "test"

        def async_is_supported(self, stream_source: str) -> bool:
            read.append(stream_source)
            return True

        async def async_handle_async_webrtc_offer(self, *_args: Any) -> None:
            raise NotImplementedError

        async def async_on_webrtc_candidate(self, *_args: Any) -> None:
            raise NotImplementedError

    assert await async_setup_component(hass, CAMERA_DOMAIN, {})
    async_register_webrtc_provider(hass, Provider())
    entry = await _set_up(hass, seed_warm_cache)
    asked = streaming.stream_registry(hass).asked
    assert read
    assert asked == {}
    await _stream_path(hass, RTC_CAMERA_SN)
    assert list(asked) == [RTC_CAMERA_SN]
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert asked == {}


@pytest.mark.parametrize("recorded", [True, False], ids=["recorded", "watched"])
async def test_a_view_that_ends_keeps_the_file_of_a_running_camera_record(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
    recorded: bool,
) -> None:
    """Stopping the camera's stream drops what ``camera.record`` has not written yet."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    camera = get_camera_from_entity_id(
        hass, entity_id_for(hass, CAMERA_DOMAIN, RTC_CAMERA_SN, CAMERA_KEY)
    )
    first = await _watch(client, await _stream_path(hass, RTC_CAMERA_SN))
    stream = await camera.async_create_stream()
    assert stream is not None
    outputs = [stream.add_provider(HLS_PROVIDER)]
    if recorded:
        outputs.append(stream.add_provider(RECORDER_PROVIDER))
    stop = AsyncMock()
    with monkeypatch.context() as patch:
        patch.setattr(stream, "stop", stop)
        second = await _watch(client, await _stream_path(hass, OTHER_RTC_CAMERA_SN))
        await hass.async_block_till_done()
    assert stop.await_count == (0 if recorded else 1)
    for output in outputs:
        await stream.remove_provider(output)
    for view in (first, second):
        view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_card_is_told_before_its_view_ends(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """A card that saw its picture stop first would ask for the camera again. A redial of the
    camera that won says nothing more."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    broadcast = _broadcast(entry, RTC_CAMERA_SN)
    running: list[bool] = []

    @callback
    def told() -> None:
        running.append(broadcast.running)

    async_dispatcher_connect(hass, streaming.taken_over_signal(RTC_CAMERA_SN), told)
    first = await _watch(client, await _stream_path(hass, RTC_CAMERA_SN))
    other_path = await _stream_path(hass, OTHER_RTC_CAMERA_SN)
    second = await _watch(client, other_path)
    assert running == [True]
    assert not broadcast.running

    await _broadcast(entry, OTHER_RTC_CAMERA_SN).aclose()
    redial = await _watch(client, other_path)
    assert running == [True]
    for view in (first, second, redial):
        view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(("age", "status"), [(74, 200), (75, 503)])
async def test_a_request_takes_the_station_for_75_seconds(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
    age: int,
    status: int,
) -> None:
    """go2rtc serves a viewer who joins a stream it lost at its next redial, up to 60 s later."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    asked = streaming.stream_registry(hass).asked
    first = await _watch(client, await _stream_path(hass, RTC_CAMERA_SN))
    path = await _stream_path(hass, OTHER_RTC_CAMERA_SN)
    asked[RTC_CAMERA_SN] -= age + 1
    asked[OTHER_RTC_CAMERA_SN] -= age
    second = await client.get(path)
    assert second.status == status
    for view in (first, second):
        view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_refusal_with_no_view_to_end_is_not_asked_again(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The station is held by something that is no view of this entry: one open, one 503, and
    the camera's stream goes on to wait."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    camera = get_camera_from_entity_id(
        hass, entity_id_for(hass, CAMERA_DOMAIN, RTC_CAMERA_SN, CAMERA_KEY)
    )
    stream = await camera.async_create_stream()
    assert stream is not None
    output = stream.add_provider(HLS_PROVIDER)
    opens: list[str] = []

    async def refuse(_self: Station, device_sn: str, **_kwargs: Any) -> Any:
        opens.append(device_sn)
        raise LiveCallBusyError("busy")

    monkeypatch.setattr(Station, "async_open_live", refuse)
    refused = await client.get(await _stream_path(hass, RTC_CAMERA_SN))
    assert refused.status == 503
    assert opens == [RTC_CAMERA_SN]
    await hass.async_block_till_done()
    assert list(stream.outputs()) == [HLS_PROVIDER]
    await stream.remove_provider(output)
    refused.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_viewer_still_waiting_is_told_when_another_camera_is_opened(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The card would ask for its camera again by itself, which counts as a newer request. It
    is told once; a camera asked for later, and one of another station, is told nothing. The
    viewer who opens the camera again gets it."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    open_live = Station.async_open_live
    failing = {RTC_CAMERA_SN, SYNTHETIC.camera_sn}

    async def flaky(self: Station, device_sn: str, **kwargs: Any) -> Any:
        if device_sn in failing:
            raise DeviceTimeoutError("no answer")
        return await open_live(self, device_sn, **kwargs)

    monkeypatch.setattr(Station, "async_open_live", flaky)
    elsewhere = await client.get(await _stream_path(hass, SYNTHETIC.camera_sn))
    path = await _stream_path(hass, RTC_CAMERA_SN)
    waiting = await client.get(path)
    assert await waiting.content.read() == b""
    assert _taken_over_at(hass, RTC_CAMERA_SN) is None

    other_path = await _stream_path(hass, OTHER_RTC_CAMERA_SN)
    other = await _watch(client, other_path)
    await hass.async_block_till_done()
    told = _taken_over_at(hass, RTC_CAMERA_SN)
    assert told is not None
    assert _taken_over_at(hass, OTHER_RTC_CAMERA_SN) is None
    assert _taken_over_at(hass, SYNTHETIC.camera_sn) is None

    await _broadcast(entry, OTHER_RTC_CAMERA_SN).aclose()
    redial = await _watch(client, other_path)
    await hass.async_block_till_done()
    assert _taken_over_at(hass, RTC_CAMERA_SN) == told

    failing.clear()
    again = await _watch(client, await _stream_path(hass, RTC_CAMERA_SN))
    assert not _broadcast(entry, OTHER_RTC_CAMERA_SN).running
    for view in (elsewhere, waiting, other, redial, again):
        view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_recording_that_ended_is_no_request_of_a_player_left_open(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """A camera lost the station and go2rtc still redials for its viewer: ``camera.record`` of
    it, refused, lends that redial nothing afterwards."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    camera = get_camera_from_entity_id(
        hass, entity_id_for(hass, CAMERA_DOMAIN, RTC_CAMERA_SN, CAMERA_KEY)
    )
    path = await _stream_path(hass, RTC_CAMERA_SN)
    responses = [
        await _watch(client, path),
        await _watch(client, await _stream_path(hass, OTHER_RTC_CAMERA_SN)),
    ]
    stream = await camera.async_create_stream()
    assert stream is not None
    recorder = stream.add_provider(RECORDER_PROVIDER)
    responses.append(await client.get(path))
    await stream.remove_provider(recorder)
    responses.append(await client.get(path))
    assert [response.status for response in responses[2:]] == [503, 503]
    assert _broadcast(entry, OTHER_RTC_CAMERA_SN).running
    for response in responses:
        response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_recording_that_opened_the_station_keeps_it(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    """A viewer who asked before ``camera.record`` did, and still waits, does not end it."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    camera = get_camera_from_entity_id(
        hass, entity_id_for(hass, CAMERA_DOMAIN, RTC_CAMERA_SN, CAMERA_KEY)
    )
    waiting_path = await _stream_path(hass, OTHER_RTC_CAMERA_SN)
    path = await _stream_path(hass, RTC_CAMERA_SN)
    stream = await camera.async_create_stream()
    assert stream is not None
    recorder = stream.add_provider(RECORDER_PROVIDER)
    recorded = await _watch(client, path)
    waiting = await client.get(waiting_path)
    assert waiting.status == 503
    assert _broadcast(entry, RTC_CAMERA_SN).running
    await stream.remove_provider(recorder)
    for view in (recorded, waiting):
        view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(("age", "told"), [(74, True), (75, False)])
async def test_a_camera_closed_long_ago_is_told_nothing(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
    age: int,
    told: bool,
) -> None:
    """A viewer waits no longer than a request counts: after that nobody lost a view."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    await _stream_path(hass, RTC_CAMERA_SN)
    streaming.stream_registry(hass).asked[RTC_CAMERA_SN] -= age
    view = await _watch(client, await _stream_path(hass, OTHER_RTC_CAMERA_SN))
    await hass.async_block_till_done()
    assert (_taken_over_at(hass, RTC_CAMERA_SN) is not None) is told
    view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_redial_and_a_recording_tell_a_waiting_viewer_nothing(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a viewer who opened the other camera later ends the wait: not that camera's older
    request dialled again, nor ``camera.record`` of it."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()

    async def no_answer(_self: Station, _device_sn: str, **_kwargs: Any) -> Any:
        raise DeviceTimeoutError("no answer")

    monkeypatch.setattr(Station, "async_open_live", no_answer)
    path = await _stream_path(hass, RTC_CAMERA_SN)
    await _stream_path(hass, OTHER_RTC_CAMERA_SN)
    responses = [await client.get(path)]
    await hass.async_block_till_done()
    assert _taken_over_at(hass, OTHER_RTC_CAMERA_SN) is None

    camera = get_camera_from_entity_id(
        hass, entity_id_for(hass, CAMERA_DOMAIN, RTC_CAMERA_SN, CAMERA_KEY)
    )
    stream = await camera.async_create_stream()
    assert stream is not None
    recorder = stream.add_provider(RECORDER_PROVIDER)
    responses.append(await client.get(path))
    await hass.async_block_till_done()
    assert _taken_over_at(hass, OTHER_RTC_CAMERA_SN) is None
    await stream.remove_provider(recorder)
    for response in responses:
        response.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_refused_hls_worker_does_not_wait_for_the_station(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Home Assistant's worker outlives a closed card and would take the station once the clip
    on the open view ends. A WebRTC viewer who still waits then gets it, and so does an HLS
    viewer who asks again."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    camera = get_camera_from_entity_id(
        hass, entity_id_for(hass, CAMERA_DOMAIN, OTHER_RTC_CAMERA_SN, CAMERA_KEY)
    )
    first = await _watch(client, await _stream_path(hass, RTC_CAMERA_SN))
    path = await _stream_path(hass, OTHER_RTC_CAMERA_SN)
    stream = await camera.async_create_stream()
    assert stream is not None
    stream.source = str(client.make_url(path))
    streams = runtime.streaming(entry)
    assert streams is not None
    with monkeypatch.context() as clip:
        clip.setattr(streams, "_in_use", lambda _serial: True)
        output = stream.add_provider(HLS_PROVIDER)
        await stream.start()
        await wait_until(lambda: not stream.outputs())
        output.idle_timer.clear()
        await stream.stop()  # returns once the worker is gone
    assert stream._thread is None
    assert _broadcast(entry, RTC_CAMERA_SN).running

    redial = await _watch(client, path)
    assert not _broadcast(entry, RTC_CAMERA_SN).running

    back = await _watch(client, await _stream_path(hass, RTC_CAMERA_SN))
    assert await camera.async_create_stream() is stream
    output = stream.add_provider(HLS_PROVIDER)
    await stream.start()
    await wait_until(lambda: _broadcast(entry, OTHER_RTC_CAMERA_SN).running)
    assert not _broadcast(entry, RTC_CAMERA_SN).running
    await stream.remove_provider(output)
    for view in (first, redial, back):
        view.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("ends", ["timer", "unload"])
@pytest.mark.parametrize("signal", ["refused", "taken_over"])
async def test_a_playlist_request_of_a_stopped_stream_is_answered(
    hass: HomeAssistant,
    fake_rtc: FakeRtcStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    hass_client_no_auth: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
    signal: str,
    ends: str,
) -> None:
    """Home Assistant's HLS player never aborts it, and a browser opens six connections to a
    host: one left open for each refused view blocks the page until it is loaded again. Not
    at once: the card drops its waiting WebRTC view on that answer."""
    if ends == "timer":
        monkeypatch.setattr(eufy_camera, "OUTPUT_STARTUP_TIMEOUT", 0.2)
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_client_no_auth()
    camera = get_camera_from_entity_id(
        hass, entity_id_for(hass, CAMERA_DOMAIN, RTC_CAMERA_SN, CAMERA_KEY)
    )
    stream = await camera.async_create_stream()
    assert stream is not None

    async def no_worker() -> None:
        """No picture comes."""

    monkeypatch.setattr(stream, "start", no_worker)
    output = stream.add_provider(HLS_PROVIDER)
    request = asyncio.create_task(client.get(stream.endpoint_url(HLS_PROVIDER)))
    await wait_until(lambda: bool(output._event._waiters))
    async_dispatcher_send(hass, getattr(streaming, f"{signal}_signal")(RTC_CAMERA_SN))
    assert not stream.outputs()
    if ends == "unload":
        await asyncio.sleep(0.1)
        assert not request.done()
        assert await hass.config_entries.async_unload(entry.entry_id)
    async with asyncio.timeout(5):
        assert (await request).status == 404
    if ends == "timer":
        assert await hass.config_entries.async_unload(entry.entry_id)
