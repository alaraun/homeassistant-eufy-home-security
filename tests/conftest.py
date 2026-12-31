"""Fixtures for the integration tests, built on ``eufy_home_security.testing``.

The tests run the real library end to end: a real ``EufySecurity`` with its real
cache, throttle and claims, wired to the library's ``FakeCloud`` and a loopback
``FakeStation``. They never mock the library, and they use the synthetic
identities in ``eufy_home_security.testing.SYNTHETIC`` only, never a real serial,
P2P id, owner account id or e-mail.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import os
import re
import shlex
import sys
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from datetime import datetime, timedelta
from ipaddress import IPv4Network
from pathlib import Path
from typing import Any, Final

import pytest
from eufy_home_security import (
    DEFAULT_STATION_SESSIONS,
    AlarmChanged,
    AlarmStopSource,
    CloudDevice,
    DetectionType,
    EufySecurity,
    EventSource,
    FrameCipher,
    PushMessageType,
    Reach,
    SecurityEvent,
    StationClaims,
    entity_unique_id,
)
from eufy_home_security.devices import Scope, model_for_serial
from eufy_home_security.devices.model_settings import mode_table_settings, settings_of
from eufy_home_security.p2p import session as session_module
from eufy_home_security.testing import (
    SYNTHETIC,
    FakeCloud,
    FakeStation,
    build_eufy_security,
    camera_device,
    warm_store,
)
from eufy_home_security.testing.timeouts import SHORT_TIMEOUTS
from fake_ffmpeg import FAKE_FFMPEG_PREFIX
from homeassistant.components.alarm_control_panel import DOMAIN as ALARM_DOMAIN
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import ATTR_ENTITY_ID, CONF_EMAIL, EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.eufy_home_security import runtime, snapshots
from custom_components.eufy_home_security.config_flow import (
    OPTIONS_SECTIONS,
    EufyHomeSecurityConfigFlow,
)
from custom_components.eufy_home_security.const import (
    DOMAIN,
    GUARD_MODE_KEY,
    OPTIONS_STEP_INIT,
)

__all__ = [
    "PUSHED_THUMBNAIL",
    "PUSHED_THUMB_PATH",
    "SENSOR_SN",
    "SYNTHETIC",
    "add_entry",
    "add_motion_sensor",
    "advance_to_poll",
    "cloud_calls",
    "configure_options",
    "detection_event",
    "entity_id_for",
    "now_ms",
    "open_options_form",
    "panel_entity_id",
    "record_states",
    "seed_setting",
    "set_guard_mode",
    "set_up_warm",
    "setting_param",
    "setup_entry",
    "stamp_product_codes",
    "state_of",
    "station_event",
    "wait_until",
]


@pytest.fixture(autouse=True)
async def enable_event_loop_debug(monkeypatch: pytest.MonkeyPatch) -> None:
    """Asyncio debug mode without its stack traces; replaces the harness's fixture.

    In debug mode every future, task and callback records the stack that created it,
    about half the suite's CPU time. The loop itself stays in debug mode: a call from the
    wrong thread still raises, and a slow callback is still logged. Only finalizers are told
    so: aiohttp reports a response dropped unread only then, and ``hass`` fails on the report.
    """
    loop = asyncio.get_running_loop()
    loop.set_debug(True)
    monkeypatch.setattr(loop, "get_debug", lambda: sys._getframe(1).f_code.co_name == "__del__")


@pytest.fixture(autouse=True)
def _short_library_waits(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The library's own test waits (``SHORT_TIMEOUTS``) instead of those for real stations.

    The fakes answer in milliseconds, so a test that meets a timeout need not wait it
    out. ``@pytest.mark.real_library_waits`` keeps the real ones, for a test about their
    values (against the short ones, "the cap covers them" always holds) and for one that
    shows our own limit ends a wait, or that a command is not held up by one (the library's
    short one could end it first).
    """
    if request.node.get_closest_marker("real_library_waits") is not None:
        return
    for name, (module, value) in SHORT_TIMEOUTS.items():
        monkeypatch.setattr(importlib.import_module(f"eufy_home_security.{module}"), name, value)


@pytest.fixture(autouse=True)
def _loopback_sockets(socket_enabled: None) -> None:
    """Let the library fakes open their sockets.

    The HA test harness blocks sockets for every test, and the fakes speak UDP on
    127.0.0.1, so without this every setup fails with ``HASocketBlockedError``.
    The cloud is faked below HTTP and ``built_clients`` replaces the
    construction site, so nothing leaves loopback.
    """


@pytest.fixture(autouse=True)
def _fake_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> None:
    """Decode camera keyframes with ``tests/fake_ffmpeg.py``, never the host's ffmpeg.

    Every detection a test pushes also fetches the camera's trigger frame, so without
    this a test would run whatever ffmpeg the host has installed.
    """
    monkeypatch.setattr(snapshots, "ffmpeg_command", lambda _hass: shlex.split(FAKE_FFMPEG_PREFIX))


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """A config directory per test: the still cache writes under its ``.cache``."""
    return hass_tmp_config_dir


@pytest.fixture(autouse=True)
def _media_dir_per_test(hass: HomeAssistant, hass_tmp_config_dir: str) -> None:
    """A media folder per test, inside its config directory, for the event history.

    The harness points ``local`` media at ``tests/testing_config/media`` in the repo.
    """
    hass.config.media_dirs = {"local": os.path.join(hass_tmp_config_dir, "media")}


# A worker imports Home Assistant and collects the suite before its first test (about
# 3 s), so below this many tests one process finishes first; ten tests per worker above.
_TESTS_PER_WORKER: Final = 10
_MIN_DISTRIBUTED_TESTS: Final = 40
_TEST_DEF = re.compile(r"^(?:async )?def test_", re.MULTILINE)


def _estimated_tests(config: pytest.Config) -> int:
    """Test functions the command line names, counted from source (parametrize ignored)."""
    count = 0
    for arg in config.args:
        path, _, node = arg.partition("::")
        target = Path(path)
        if node:
            count += 1
        elif target.is_dir():
            count += sum(len(_TEST_DEF.findall(f.read_text())) for f in target.rglob("test_*.py"))
        elif target.is_file():
            count += len(_TEST_DEF.findall(target.read_text()))
    return count


def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    """Workers for ``-n auto``: none for a few tests, else up to one per CPU."""
    tests = _estimated_tests(config)
    if tests < _MIN_DISTRIBUTED_TESTS:
        return 0
    return min(os.cpu_count() or 1, tests // _TESTS_PER_WORKER)


def shard_of(nodeid: str, total: int) -> int:
    """Which of ``total`` CI jobs runs this test: the same answer on every machine."""
    return int.from_bytes(hashlib.sha256(nodeid.encode()).digest()[:8]) % total


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep one CI job's share of the tests: ``TEST_SHARD`` is ``<index>/<total>``, from 0."""
    shard = os.environ.get("TEST_SHARD")
    if not shard:
        return
    index, total = (int(part) for part in shard.split("/"))
    if not 0 <= index < total:
        raise pytest.UsageError(f"TEST_SHARD={shard}: the index runs from 0 to {total - 1}")
    kept = [item for item in items if shard_of(item.nodeid, total) == index]
    config.hook.pytest_deselected(items=[i for i in items if shard_of(i.nodeid, total) != index])
    items[:] = kept


# The station's guard-mode parameter in its dump. The fake's `guard_mode` field
# reaches the dump only after a guard-mode command, so a fresh fake reports no
# mode at all; the library's own tests seed it this way (tests/test_station.py).
_GUARD_MODE_PARAM = 1224
_STATION_BLOCK = 255


def set_guard_mode(station: FakeStation, mode: int) -> None:
    """Put ``mode`` on the fake station as a mode changed on the station itself.

    Sets the fake's field and its dump together: the dump is what a poll reads,
    and the fake copies the field into it only when a guard-mode command arrives.
    """
    station.guard_mode = mode
    station.params[_STATION_BLOCK][_GUARD_MODE_PARAM] = str(mode)


# A T8910 motion sensor's serial. The library's ``SYNTHETIC`` has no sensor serial,
# so this is the one its own tests use.
SENSOR_SN: Final = "T8910P0000000001"

# The thumbnail path ``FakeStation.push_camera_event`` carries, and a small JPEG the
# fixture station serves for it.
PUSHED_THUMB_PATH: Final = "/zx/thumb.jpg"
PUSHED_THUMBNAIL: Final = b"\xff\xd8PUSHED-THUMBNAIL\xff\xd9"


# The model of each fake-station block: the station (T8030) and the synthetic camera.
_BLOCK_MODELS: Final = {_STATION_BLOCK: "T8030", 0: "T8160"}


def setting_param(key: str, *, model: str = "T8160") -> int:
    """The parameter that reports setting ``key`` of ``model`` (a per-mode key on any camera)."""
    found = settings_of(model).get(key) or next(
        (s for s in mode_table_settings(Scope.CAMERA) if s.key == key), None
    )
    assert found is not None and found.read_param is not None, f"{model} reports no {key}"
    return found.read_param


def seed_setting(
    station: FakeStation, key: str, raw: int | str, *, channel: int = 0, model: str | None = None
) -> None:
    """Put a setting's wire value in the fake station's dump, before it is read.

    The parameter comes from the library's model file, so a model change cannot leave
    a fixture seeding a parameter nothing reads.
    """
    param = setting_param(key, model=model or _BLOCK_MODELS[channel])
    station.params.setdefault(channel, {})[param] = str(raw)


def add_motion_sensor(
    station: FakeStation,
    cloud: FakeCloud,
    *,
    channel: int = 1,
    name: str = "Yard",
    serial: str = SENSOR_SN,
) -> None:
    """Pair a motion sensor to the fake station, with a battery and a sub-1 GHz signal.

    Call it BEFORE ``set_up_warm`` for a device that is present at setup: the warm
    cache copies the cloud's device list when it is seeded, so a device added after
    that is not in the cached list the entry is set up from.
    """
    cloud.devices.append(
        camera_device(serial, station_sn=station.serial, channel=channel, name=name)
    )
    station.params[channel] = {1101: "32", 1141: "-70"}


@pytest.fixture
async def fake_station(request: pytest.FixtureRequest) -> AsyncIterator[FakeStation]:
    """A started loopback HomeBase in away mode, stopped after the test.

    Its parameter dump carries its ``guard_mode`` field from the start, as a real
    station's does.
    """
    station = FakeStation(serial=getattr(request, "param", SYNTHETIC.station_sn))
    set_guard_mode(station, station.guard_mode)
    # The thumbnail its ``push_camera_event`` names, so the camera's still fetch that
    # push starts is answered: the fake raises for a path it does not hold.
    station.images[PUSHED_THUMB_PATH] = PUSHED_THUMBNAIL
    await station.start()
    yield station
    station.stop()


@pytest.fixture
def fake_cloud(fake_station: FakeStation) -> FakeCloud:
    """A cloud that lists exactly the started fake station.

    A cloud listing a station without a started fake would send discovery to the
    synthetic documentation-range address instead of loopback.
    """
    return FakeCloud.for_stations(fake_station)


_HOUSE: Final = re.compile(r"house:.+")


def cloud_calls(cloud: FakeCloud) -> list[str]:
    """``cloud.calls`` without the model scan (``things``) every first discovery makes.

    One device-list fetch reads as its ``devices`` call: the house list and the per-house
    lists the same fetch asks right after it (``houses``, then ``house:<id>``, in the
    same ``@<region>``) are left out. A house lookup outside such a fetch (a second
    ``houses``, or one after any other call of its region) is kept.
    """
    # region -> "devices" right after a kept devices call, "houses" inside its house lists
    fetch: dict[str, str] = {}
    kept: list[str] = []
    for call in cloud.calls:
        if call == "things":
            continue
        name, _, region = call.partition("@")
        step = fetch.pop(region, None)
        if name == "houses" and step == "devices":
            fetch[region] = "houses"
            continue
        if _HOUSE.fullmatch(name) and step == "houses":
            fetch[region] = "houses"
            continue
        if name == "devices":
            fetch[region] = "devices"
        kept.append(call)
    return kept


def stamp_product_codes(cloud: FakeCloud) -> None:
    """Give each catalogued device of ``cloud`` its product code, as the real device list does.

    The library's fake entries carry no ``device_new_pn``; setup refreshes a cached
    list that lacks one.
    """
    for device in cloud.devices:
        model = model_for_serial(str(device.get("device_sn", "")))
        if model is not None:
            device.setdefault("device_new_pn", model.model)


@pytest.fixture
def client_countries() -> list[str | list[str]]:
    """The ``country`` each client of ``built_clients`` was built with, in order."""
    return []


@pytest.fixture
def client_local_networks() -> list[Sequence[IPv4Network] | None]:
    """The ``local_networks`` each client of ``built_clients`` was built with, in order."""
    return []


@pytest.fixture
def client_rtc() -> list[bool]:
    """The ``rtc`` each client of ``built_clients`` was built with, in order."""
    return []


@pytest.fixture
def client_station_hosts() -> list[Mapping[str, str] | None]:
    """The ``station_hosts`` each client of ``built_clients`` was built with, in order."""
    return []


@pytest.fixture
def client_options() -> dict[str, Any]:
    """Extra ``EufySecurity`` keyword arguments for every client ``built_clients`` builds."""
    return {}


@pytest.fixture
def built_clients(
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    client_countries: list[str | list[str]],
    client_local_networks: list[Sequence[IPv4Network] | None],
    client_rtc: list[bool],
    client_station_hosts: list[Mapping[str, str] | None],
    client_options: dict[str, Any],
) -> list[EufySecurity]:
    """Replace ``runtime.build_client``; returns every client built, in order.

    The replacement keeps Home Assistant's real account ``Store`` and forwards the
    caller's password as it is, ``None`` from setup included, never the testing
    helper's synthetic default. It sends Home Assistant's time zone, as the real one
    does, records the login country in ``client_countries``, the host networks in
    ``client_local_networks``, the WebRTC opt-in in ``client_rtc`` and the station
    addresses in ``client_station_hosts``, and passes ``client_options`` on. The
    addresses are recorded, not passed: the fake stations answer on loopback only.
    """
    built: list[EufySecurity] = []

    def build(
        hass: HomeAssistant,
        email: str,
        password: str | None,
        *,
        claims: StationClaims | None = None,
        stations: Callable[[CloudDevice], Reach | None] | None = None,
        max_sessions: int = DEFAULT_STATION_SESSIONS,
        scan_regions: bool = False,
        country: str | Sequence[str] = "",
        local_networks: Sequence[IPv4Network] | None = None,
        rtc: bool = False,
        station_hosts: Mapping[str, str] | None = None,
    ) -> EufySecurity:
        stamp_product_codes(fake_cloud)
        eufy = build_eufy_security(
            email=email,
            store=runtime.cache_store(hass, email),
            cloud=fake_cloud,
            stations={fake_station.serial: fake_station},
            password=password,
            claims=claims,
            include=stations,
            max_sessions=max_sessions,
            scan_regions=scan_regions,
            country=country,
            timezone=hass.config.time_zone,
            local_networks=local_networks,
            rtc=rtc,
            **client_options,
        )
        built.append(eufy)
        client_countries.append(country if isinstance(country, str) else list(country))
        client_local_networks.append(local_networks)
        client_rtc.append(rtc)
        client_station_hosts.append(station_hosts)
        return eufy

    monkeypatch.setattr(runtime, "build_client", build)
    return built


@pytest.fixture
def seed_warm_cache(hass_storage: dict[str, Any], fake_cloud: FakeCloud) -> Callable[..., None]:
    """Seed the account store as one earlier login left it; returns ``seed(email=...)``.

    The document lands under ``runtime.store_key(email)``, the key the entry's
    ``Store`` reads, and is written by the library's own cache writers
    (``warm_store``), so a setup on it makes no cloud call.
    """

    def seed(email: str = SYNTHETIC.email) -> None:
        stamp_product_codes(fake_cloud)
        key = runtime.store_key(email)
        hass_storage[key] = {
            "version": 1,
            "minor_version": 1,
            "key": key,
            "data": warm_store(email=email, cloud=fake_cloud).data,
        }

    return seed


@pytest.fixture
def short_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """One short LAN search, so an unreachable station fails in a third of a second.

    The suite's own wait (``_short_library_waits``) is 2.5 s.
    """
    monkeypatch.setattr(session_module, "DISCOVERY_ATTEMPTS", 1)
    monkeypatch.setattr(session_module, "DISCOVERY_TIMEOUT", 0.3)


@pytest.fixture
def short_handshake(monkeypatch: pytest.MonkeyPatch) -> None:
    """A half-second handshake, so a station that never answers CONN_INIT fails fast.

    The suite's own wait (``_short_library_waits``) is 2.5 s.
    """
    monkeypatch.setattr(session_module, "HANDSHAKE_TIMEOUT", 0.5)


@pytest.fixture
def short_param_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    """A parameter read waits a tenth of a second for the blocks of paired devices.

    The library waits 1 s (``PARAM_SETTLE``), and at every read when the fake's dump has no
    block for a device paired to it, as with an accessory or a doorbell of a test.
    """
    monkeypatch.setattr(session_module, "PARAM_SETTLE", 0.1)


@pytest.fixture
def short_media_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stream with no frame for half a second ends; the library waits 3 s for a
    playback and 28 s for a live stream (its quiet-gap wait plus 25 s)."""
    monkeypatch.setattr(session_module, "MEDIA_IDLE_TIMEOUT", 0.5)
    monkeypatch.setattr(session_module, "MEDIA_LIVE_WAIT", 0.25)
    monkeypatch.setattr(session_module, "MEDIA_LIVE_IDLE_TIMEOUT", 0.5)


def add_entry(
    hass: HomeAssistant,
    *,
    email: str = SYNTHETIC.email,
    data: dict[str, Any] | None = None,
    unique_id: str | None = None,
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """One account entry as the config flow creates it, added but not set up."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=email,
        unique_id=email if unique_id is None else unique_id,
        data={CONF_EMAIL: email} if data is None else data,
        options=options or {},
        version=EufyHomeSecurityConfigFlow.VERSION,
        minor_version=EufyHomeSecurityConfigFlow.MINOR_VERSION,
    )
    entry.add_to_hass(hass)
    return entry


async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
    """Set up ``entry`` and let everything its setup started finish."""
    result = await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return result


async def advance_to_poll(
    hass: HomeAssistant, seconds: float, *, anchor: datetime | None = None
) -> None:
    """Move Home Assistant's clock forward and let any poll it starts finish.

    ``anchor`` is the moment ``seconds`` is measured from, and it matters whenever
    the question is which side of the interval boundary a sample falls on.
    ``async_fire_time_changed`` decides whether a timer is due by comparing the
    requested offset against how much real time is left on that timer, so an
    offset measured from "now" silently shrinks by however long the test spent
    getting here: a 44-second sample against a 45-second interval fires a poll
    once real setup costs more than the helper's slack. Anchor on a moment the
    test knows the schedule was set, and the comparison becomes exact. Defaults
    to now, which is right for any sample comfortably past the boundary.
    """
    at = (anchor or dt_util.utcnow()) + timedelta(seconds=seconds)
    async_fire_time_changed(hass, at)
    await hass.async_block_till_done()


async def wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    """Wait for ``predicate`` to hold, polling the loop; fail after ``timeout`` seconds."""
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def configure_options(
    hass: HomeAssistant, flow_id: str, options: Mapping[str, Any]
) -> ConfigFlowResult:
    """Submit flat ``options`` to the options form, each under its section."""
    return await hass.config_entries.options.async_configure(
        flow_id,
        {
            name: {key: options[key] for key in keys if key in options}
            for name, keys in OPTIONS_SECTIONS.items()
        },
    )


async def past_progress(hass: HomeAssistant, result: ConfigFlowResult) -> ConfigFlowResult:
    """What the options dialog shows once its progress step is over."""
    if result["type"] is FlowResultType.SHOW_PROGRESS:
        await hass.async_block_till_done()
        result = await hass.config_entries.options.async_configure(result["flow_id"])
    return result


async def open_options_form(hass: HomeAssistant, entry: MockConfigEntry) -> ConfigFlowResult:
    """Open the entry's options on their form, through the menu when they open on one."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    if result["type"] is FlowResultType.MENU:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": OPTIONS_STEP_INIT}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == OPTIONS_STEP_INIT
    return result


async def set_up_warm(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    *,
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """Seed the warm cache, add the synthetic account's entry and set it up."""
    seed_warm_cache()
    entry = add_entry(hass, options=options)
    assert await setup_entry(hass, entry)
    return entry


def panel_entity_id(hass: HomeAssistant) -> str:
    """The synthetic station's guard-mode panel, found by its unique id."""
    entity_id = er.async_get(hass).async_get_entity_id(
        ALARM_DOMAIN, DOMAIN, entity_unique_id(SYNTHETIC.station_sn, GUARD_MODE_KEY)
    )
    assert entity_id is not None
    return entity_id


def entity_id_for(hass: HomeAssistant, domain: str, serial: str, key: str) -> str:
    """The entity of ``key`` on the device ``serial``, found by its unique id.

    Unique ids are scoped per platform domain, so a ``firmware`` sensor and a
    ``firmware`` update entity of one device do not collide.
    """
    entity_id = er.async_get(hass).async_get_entity_id(
        domain, DOMAIN, entity_unique_id(serial, key)
    )
    assert entity_id is not None
    return entity_id


def state_of(hass: HomeAssistant, entity_id: str) -> str | None:
    """The entity's current state string, or None when it has no state."""
    state = hass.states.get(entity_id)
    return state.state if state is not None else None


def record_states(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Every state ``entity_id`` is written with from now on, in order."""
    states: list[str] = []

    @callback
    def _on_change(event: Event[Any]) -> None:
        if event.data[ATTR_ENTITY_ID] == entity_id and event.data["new_state"] is not None:
            states.append(event.data["new_state"].state)

    hass.bus.async_listen(EVENT_STATE_CHANGED, _on_change)
    return states


def now_ms() -> int:
    """Home Assistant's current time in epoch milliseconds: a detection happening now."""
    return int(dt_util.utcnow().timestamp() * 1000)


def detection_event(
    event_type: DetectionType,
    *,
    t_ms: int | None,
    device_sn: str = SYNTHETIC.camera_sn,
    station_sn: str = SYNTHETIC.station_sn,
    msg_type: int = PushMessageType.INDOOR,
    cipher: FrameCipher | None = FrameCipher.GCM,
    **fields: Any,
) -> SecurityEvent:
    """A real library ``SecurityEvent`` for a device, to hand to the router.

    ``FakeStation`` cannot push a station message or a current trigger time (its
    ``trigger_time`` is fixed years in the past), which is why
    this exists. ``t_ms`` has no default: ``now_ms()`` for a current event, None for
    one whose time the library rejected. ``cipher`` None is a cloud push.
    """
    return SecurityEvent(
        source=EventSource.CLOUD if cipher is None else EventSource.P2P,
        station_sn=station_sn,
        device_sn=device_sn,
        channel=0,
        msg_type=int(msg_type),
        event_type=int(event_type),
        event_time_ms=t_ms,
        frame_cipher=cipher,
        **fields,
    )


def station_event(
    msg_type: PushMessageType,
    *,
    t_ms: int | None,
    cipher: FrameCipher | None = FrameCipher.GCM,
    station_sn: str = SYNTHETIC.station_sn,
    **fields: Any,
) -> SecurityEvent:
    """A real library ``SecurityEvent`` about the station itself, with no device.

    ``FakeStation`` cannot push a station message (arming, alarm, alarm delay) or a
    current trigger time, which is why this exists. ``t_ms`` has
    no default, as in ``detection_event``; ``cipher`` None is a cloud push.
    """
    return SecurityEvent(
        source=EventSource.CLOUD if cipher is None else EventSource.P2P,
        station_sn=station_sn,
        msg_type=int(msg_type),
        event_time_ms=t_ms,
        frame_cipher=cipher,
        **fields,
    )


def alarm_changed(
    alarming: bool = True,
    stop_source: AlarmStopSource | None = None,
    *,
    authenticated: bool = True,
) -> AlarmChanged:
    """The library's ``AlarmChanged``, as the P2P tone frames make it.

    A start on the camera's channel for 30 s; an end ``[0, 0]``, or ``[16, 0]`` on the
    station's channel when ``stop_source`` is the app. For the router-fed tests; the
    end-to-end ones send the frames with ``FakeStation.send_alarm_frame``.
    """
    if alarming:
        return AlarmChanged(
            station_sn=SYNTHETIC.station_sn,
            alarming=True,
            source=EventSource.P2P,
            channel=1,
            event_type=3,
            duration_s=30,
            authenticated=authenticated,
        )
    return AlarmChanged(
        station_sn=SYNTHETIC.station_sn,
        alarming=False,
        source=EventSource.P2P,
        channel=255 if stop_source is not None else 0,
        event_type=int(stop_source) if stop_source is not None else 0,
        duration_s=0,
        stop_source=stop_source,
        authenticated=authenticated,
    )
