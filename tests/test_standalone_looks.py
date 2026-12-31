"""When a standalone camera is asked for its detection's still: three looks at a camera
known to be mains-powered, two at any other, and which answers end the search."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections import deque
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from typing import Any, Final, cast

import pytest
from conftest import now_ms, set_up_warm, wait_until
from eufy_home_security import (
    CameraImage,
    DetectionType,
    DeviceTimeoutError,
    ImageSource,
    RecordNotFoundError,
    SecurityEvent,
    Station,
    StillNotWrittenError,
    StreamBroadcast,
)
from eufy_home_security.p2p.messages import STANDALONE_RECEIPT_LEN
from eufy_home_security.push.decode import decode_push
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation, v1_still
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.eufy_home_security import snapshots
from custom_components.eufy_home_security.const import CONF_CAMERA_IMAGE
from custom_components.eufy_home_security.streaming import stream_registry

MAINS_SN: Final = "T8417P0000000001"
BATTERY_SN: Final = "T8170P0000000001"
# Held sessions, as a mains camera's: a wired doorbell whose settings declare a battery
# level, and a battery camera without bundled settings.
WIRED_WITH_BATTERY_SN: Final = "T8203P0000000001"
UNKNOWN_SN: Final = "T8191P0000000001"
_DEVICE_TYPE: Final = 48
_STILL: Final = b"\xff\xd8\xff\xe0" + bytes(400) + b"\xff\xd9"

_BOTH = pytest.mark.parametrize(
    "fake_station", [MAINS_SN, BATTERY_SN], ids=["mains", "battery"], indirect=True
)


@pytest.fixture(params=[MAINS_SN], ids=["mains"])
async def fake_station(request: pytest.FixtureRequest) -> AsyncIterator[FakeStation]:
    """A standalone camera of the parametrized serial."""
    station = FakeStation(
        serial=request.param,
        cipher_id=98,
        receipt_len=STANDALONE_RECEIPT_LEN,
        guard_mode=1,
        params={_DEVICE_TYPE: {1224: "1"}, 255: {1216: "Solo"}},
    )
    await station.start()
    yield station
    station.stop()


@pytest.fixture
def fake_cloud(fake_station: FakeStation) -> FakeCloud:
    serial = fake_station.serial
    return FakeCloud(
        devices=[
            {
                "device_sn": serial,
                "device_type": _DEVICE_TYPE,
                "device_name": "Solo",
                "parent_sn": serial,
                "device_channel": _DEVICE_TYPE,
                "p2p_did": SYNTHETIC.did,
                "local_ip": SYNTHETIC.station_ip,
                "params": [{"param_type": 1224, "param_value": "1", "update_time": 1.7e9}],
            }
        ],
        owner_ids={serial: fake_station.account_id},
        cipher_keys={serial: fake_station.ecc_private_key_hex},
    )


class Timeline:
    """The snapshot manager's timers and clock, in seconds since the test began, and the
    looks it took: when each was, and the event it passed.

    ``answers`` are what the looks get, in order, and "not written yet" once they run out:
    an exception, a picture, or a callable run during the look that returns one of them.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        self.looks: list[float] = []
        self.events: list[SecurityEvent] = []
        self.answers: deque[Any] = deque()
        self._began_ms = now_ms() - 600_000
        self._timers: list[tuple[float, Callable[[datetime], None]]] = []
        self._pushes = 0
        monkeypatch.setattr(snapshots, "_monotonic", lambda: self.now)
        monkeypatch.setattr(snapshots, "async_call_later", self._call_later)
        timeline = self

        async def look(
            self: Station, event: SecurityEvent, source: ImageSource, **_kw: Any
        ) -> CameraImage:
            assert source is ImageSource.THUMBNAIL
            timeline.looks.append(timeline.now)
            timeline.events.append(event)
            answer = timeline.answers.popleft() if timeline.answers else not_written()
            if callable(answer):
                answer = answer()
            if isinstance(answer, Exception):
                raise answer
            return CameraImage(
                source=source, device_sn=self.serial, data=answer, content_type="image/jpeg"
            )

        monkeypatch.setattr(Station, "async_event_image", look)

    def _call_later(
        self, _hass: HomeAssistant, delay: float, action: Callable[[datetime], None]
    ) -> CALLBACK_TYPE:
        timer = (self.now + delay, action)
        self._timers.append(timer)
        return lambda: self._timers.remove(timer)

    @property
    def owed(self) -> list[float]:
        """When the timers still set are due."""
        return sorted(at for at, _action in self._timers)

    def at_ms(self, seconds: float) -> int:
        """The wall time of ``seconds``, as a detection carries it."""
        return self._began_ms + int(seconds * 1000)

    def fire_next(self) -> None:
        timer = min(self._timers, key=lambda item: item[0])
        self._timers.remove(timer)
        self.now = max(self.now, timer[0])
        timer[1](dt_util.utcnow())

    async def run_to(self, hass: HomeAssistant, entry: MockConfigEntry, end: float) -> None:
        """Let the time pass until ``end``, each timer at its own moment."""
        while self._timers and self.owed[0] <= end:
            self.fire_next()
            await wait_until(lambda: not entry.runtime_data.snapshots.busy)
            await hass.async_block_till_done()
        self.now = max(self.now, end)

    def detect(self, entry: MockConfigEntry, of: float | None = None) -> SecurityEvent:
        """A push now, of a person seen now or at ``of``."""
        self._pushes += 1
        return push(entry, f"{self._pushes:032x}", self.at_ms(self.now if of is None else of))


class View:
    """The camera's live view: its broadcast, and whether it holds the session's media slot."""

    def __init__(
        self, hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, timeline: Timeline, serial: str
    ) -> None:
        self.running = True
        self.holds_slot = True
        self.ended: list[float] = []
        self._timeline = timeline
        monkeypatch.setattr(
            Station, "media_slot_camera", property(lambda _: serial if self.holds_slot else None)
        )
        monkeypatch.setitem(stream_registry(hass).broadcasts, serial, cast(StreamBroadcast, self))

    async def aclose(self) -> None:
        self.running = False
        self.ended.append(self._timeline.now)


@pytest.fixture
def view(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    timeline: Timeline,
    fake_station: FakeStation,
    monkeypatch: pytest.MonkeyPatch,
) -> View:
    """A live view of the camera that runs since before the detection."""
    assert entry.runtime_data.streaming.has_camera(fake_station.serial)
    return View(hass, monkeypatch, timeline, fake_station.serial)


def push(entry: MockConfigEntry, unique_id: str, t_ms: int) -> SecurityEvent:
    """Deliver a person push of the camera through the client's de-duplicator to the router;
    the event as the router got it."""
    serial = next(iter(entry.runtime_data.coordinators))
    inner = {
        "msg_type": 18,
        "event_type": int(DetectionType.PERSON),
        "device_sn": serial,
        "station_sn": serial,
        "channel": 0,
        "trigger_time": t_ms,
        "unique_id": unique_id,
    }
    event = decode_push(
        {
            "station_sn": serial,
            "device_sn": serial,
            "span_id": f"span-{unique_id}",
            "payload": base64.b64encode(json.dumps(inner).encode()).decode(),
        }
    )
    admitted = entry.runtime_data.eufy.deduplicator.admit(event)
    assert admitted is not None
    entry.runtime_data.router.handle(admitted)
    return admitted


def not_written(text: str = "the event's still is not written yet") -> StillNotWrittenError:
    return StillNotWrittenError(text, offset=-60.0)


@pytest.fixture
async def entry(
    hass: HomeAssistant, seed_warm_cache: Callable[..., None], built_clients: list[Any]
) -> AsyncIterator[MockConfigEntry]:
    """The account set up in thumbnail mode, unloaded at the end."""
    loaded = await set_up_warm(hass, seed_warm_cache, options={CONF_CAMERA_IMAGE: "thumbnail"})
    yield loaded
    assert await hass.config_entries.async_unload(loaded.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def timeline(entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch) -> Timeline:
    return Timeline(monkeypatch)


@_BOTH
async def test_a_still_not_written_yet_is_known_by_its_error_type(
    hass: HomeAssistant, entry: MockConfigEntry, timeline: Timeline, fake_station: FakeStation
) -> None:
    """Whatever its text says, ``StillNotWrittenError`` earns another look."""
    timeline.answers.extend([not_written("in other words"), _STILL])
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == [15, 35]
    assert entry.runtime_data.snapshots.image_for(fake_station.serial) == _STILL


@_BOTH
@pytest.mark.parametrize("before", [0, 1], ids=["first look", "second look"])
@pytest.mark.parametrize(
    "error",
    [
        RecordNotFoundError("a later one's: not written yet"),
        DeviceTimeoutError("no answer"),
        TimeoutError(),
    ],
    ids=["replaced", "no answer", "cap"],
)
async def test_every_other_error_ends_the_search(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    timeline: Timeline,
    fake_station: FakeStation,
    error: Exception,
    before: int,
) -> None:
    timeline.answers.extend([*(not_written() for _ in range(before)), error])
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == [15, 35][: before + 1]
    assert entry.runtime_data.snapshots.image_for(fake_station.serial) is None


@pytest.mark.parametrize(
    ("fake_station", "looks"),
    [
        (MAINS_SN, [15, 35, 70]),
        (BATTERY_SN, [15, 35]),
        (WIRED_WITH_BATTERY_SN, [15, 35]),
        (UNKNOWN_SN, [15, 35]),
    ],
    ids=["mains", "battery", "wired with battery", "unknown"],
    indirect=["fake_station"],
)
async def test_only_a_camera_known_to_be_mains_powered_gets_a_third_look(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    timeline: Timeline,
    fake_station: FakeStation,
    looks: list[float],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Then the search ends. Every look passes the detection's own event."""
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")
    event = timeline.detect(entry)
    await timeline.run_to(hass, entry, looks[-1] - 1)
    assert "gave up" not in caplog.text
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == looks
    assert all(passed is event for passed in timeline.events)
    assert timeline.owed == []
    assert entry.runtime_data.snapshots.image_for(fake_station.serial) is None
    assert f"not written yet at look {len(looks)}, gave up" in caplog.text


@pytest.mark.parametrize("fake_station", [BATTERY_SN], indirect=True)
async def test_a_camera_reached_on_demand_gets_two_looks_whatever_its_battery_level(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    timeline: Timeline,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``Station.has_battery`` is False too for a battery device that reports a voltage."""
    monkeypatch.setattr(Station, "has_battery", lambda _self, _device_sn=None: False)
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == [15, 35]


async def test_a_mains_cameras_third_look_reaches_the_still_through_the_library(
    hass: HomeAssistant, entry: MockConfigEntry, fake_station: FakeStation
) -> None:
    """Two looks find an older still; the third finds the detection's own, which the camera
    names 10 s before the detection's time."""
    manager = entry.runtime_data.snapshots
    t_ms = now_ms() - 20_000

    def serve(at_ms: int, jpeg: bytes) -> None:
        stamp = datetime.fromtimestamp(at_ms / 1000).astimezone().strftime("%Y%m%d%H%M%S")
        path = f"/media/mmcblk0p1/Camera00/event/{stamp[:6]}/{stamp[:8]}/{stamp}_snapshot.jpg"
        fake_station.event_summaries = {
            MAINS_SN: {"event_count": 3, "crop_hb3_path": path, "crop_cloud_path": ""}
        }
        fake_station.images[path] = v1_still(jpeg, MAINS_SN, did=SYNTHETIC.did)

    serve(t_ms - 60_000, b"\xff\xd8\xff\xe0OLDER" + bytes(400) + b"\xff\xd9")
    push(entry, "a" * 32, t_ms)
    for look, delay in enumerate((15, 20, 70), 1):
        if look == 3:
            assert manager.image_for(MAINS_SN) is None
            serve(t_ms - 10_000, _STILL)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=delay + 1))
        await hass.async_block_till_done()
        await wait_until(
            lambda look=look: fake_station.event_count_queries == look and not manager.busy,
            timeout=20,
        )

    assert manager.image_for(MAINS_SN) == _STILL
    assert manager.event_time_for(MAINS_SN) == t_ms


async def test_the_third_look_follows_a_slow_one_by_the_retry_delay(
    hass: HomeAssistant, entry: MockConfigEntry, timeline: Timeline
) -> None:
    """A look that ends 75 s after the detection leaves the third one 20 s later."""

    def slow() -> Exception:
        timeline.now += 40
        return not_written()

    timeline.answers.extend([not_written(), slow])
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == [15, 35, 95]


@pytest.mark.parametrize(
    ("fake_station", "later", "looks"),
    [
        # Joins the first look owed: its own second look still follows.
        (MAINS_SN, 12, [15, 35, 82]),
        (BATTERY_SN, 12, [15, 35]),
        # Joins the second look owed.
        (MAINS_SN, 33, [15, 35, 55, 103]),
        (BATTERY_SN, 33, [15, 35, 55]),
        # The third look owed is the earlier detection's: the later one starts over.
        (MAINS_SN, 40, [15, 35, 55, 75, 110]),
        (BATTERY_SN, 40, [15, 35, 55, 75]),
        (MAINS_SN, 69, [15, 35, 84, 104, 139]),
        (BATTERY_SN, 69, [15, 35, 84, 104]),
    ],
    indirect=["fake_station"],
)
async def test_a_later_detection_counts_its_own_looks(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    timeline: Timeline,
    later: float,
    looks: list[float],
) -> None:
    first = timeline.detect(entry)
    await timeline.run_to(hass, entry, later)
    second = timeline.detect(entry)
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == looks
    for at, passed in zip(timeline.looks, timeline.events, strict=True):
        assert passed is (second if at > later else first)


@pytest.mark.parametrize(
    "answer", [not_written(), _STILL], ids=["not written", "the earlier one's still"]
)
@pytest.mark.parametrize(
    ("fake_station", "during", "looks"),
    [
        (MAINS_SN, 1, [15, 35, 85]),
        (BATTERY_SN, 1, [15, 35]),
        (MAINS_SN, 2, [15, 35, 55, 105]),
        (BATTERY_SN, 2, [15, 35, 55]),
        # The third look is only the earlier one's: the later one starts over.
        (MAINS_SN, 3, [15, 35, 70, 85, 105, 140]),
    ],
    indirect=["fake_station"],
)
async def test_a_detection_during_a_look_counts_its_own_after_it(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    timeline: Timeline,
    fake_station: FakeStation,
    during: int,
    looks: list[float],
    answer: Exception | bytes,
) -> None:
    """The look under way answers for the earlier detection; a still it brings is not shown
    for the later one."""

    def joined() -> Exception | bytes:
        timeline.detect(entry)
        return answer

    timeline.answers.extend([*(not_written() for _ in range(during - 1)), joined])
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == looks
    times = [event.event_time_ms for event in timeline.events]
    later = timeline.at_ms(looks[during - 1])
    assert times == [timeline.at_ms(0)] * during + [later] * (len(looks) - during)
    assert entry.runtime_data.snapshots.image_for(fake_station.serial) is None


@pytest.mark.parametrize(
    "error",
    [DeviceTimeoutError("no answer"), RecordNotFoundError("a later event's still")],
    ids=["no answer", "replaced"],
)
@pytest.mark.parametrize(
    ("took", "looks"), [(2, [15, 35, 70, 85, 105, 140]), (30, [15, 35, 70, 100, 120, 140])]
)
async def test_a_detection_during_the_third_look_keeps_its_own_looks_whatever_it_answers(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    timeline: Timeline,
    error: Exception,
    took: float,
    looks: list[float],
) -> None:
    def joined() -> Exception:
        timeline.detect(entry)
        timeline.now += took
        return error

    timeline.answers.extend([not_written(), not_written(), joined])
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == looks
    assert [event.event_time_ms for event in timeline.events[3:]] == [timeline.at_ms(70)] * 3


@pytest.mark.parametrize(
    ("fake_station", "looks"),
    [
        (MAINS_SN, [15, 35, 85]),
        (BATTERY_SN, [15]),
        (WIRED_WITH_BATTERY_SN, [15]),
        (UNKNOWN_SN, [15]),
    ],
    ids=["mains", "battery", "wired with battery", "unknown"],
    indirect=["fake_station"],
)
async def test_an_earlier_detections_refusal_ends_only_its_own_search_on_a_mains_camera(
    hass: HomeAssistant, entry: MockConfigEntry, timeline: Timeline, looks: list[float]
) -> None:
    """The newest still is no longer the asked detection's, and a later detection came
    during the look: a mains camera is asked for that one, any other is not woken again."""

    def replaced() -> Exception:
        timeline.detect(entry)
        return RecordNotFoundError("a later event's still replaced the event's")

    timeline.answers.append(replaced)
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == looks


@pytest.mark.parametrize("again", [5, 40], ids=["first look owed", "third look owed"])
async def test_another_push_of_the_detection_moves_none_of_its_looks(
    hass: HomeAssistant, entry: MockConfigEntry, timeline: Timeline, again: float
) -> None:
    timeline.detect(entry)
    await timeline.run_to(hass, entry, again)
    timeline.detect(entry, of=0)
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == [15, 35, 70]


async def test_unload_cancels_the_third_look(
    hass: HomeAssistant, entry: MockConfigEntry, timeline: Timeline
) -> None:
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 40)
    assert timeline.owed == [70]

    await entry.runtime_data.snapshots.async_stop()
    assert timeline.owed == []


async def test_unload_during_the_third_look_owes_a_joined_detection_nothing(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    timeline: Timeline,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 69)
    running = asyncio.Event()

    async def held(*_args: Any, **_kw: Any) -> CameraImage:
        running.set()
        await asyncio.Event().wait()
        raise AssertionError

    monkeypatch.setattr(Station, "async_event_image", held)
    third = asyncio.create_task(timeline.run_to(hass, entry, 70))
    async with asyncio.timeout(5):
        await running.wait()
    timeline.detect(entry)
    await entry.runtime_data.snapshots.async_stop()
    await third

    assert timeline.owed == []


@_BOTH
async def test_the_first_two_looks_end_a_live_view_and_the_third_is_left_out(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    timeline: Timeline,
    view: View,
    fake_station: FakeStation,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.eufy_home_security")
    timeline.detect(entry)
    for until in (20, 40, 600):
        await timeline.run_to(hass, entry, until)
        reopened, view.running = view.running, True

    assert timeline.looks == [15, 35]
    assert view.ended == [15, 35]
    assert reopened
    assert timeline.owed == []
    manager = entry.runtime_data.snapshots
    assert manager.image_for(fake_station.serial) is None
    # A detection still kept would refuse the camera's first live image.
    assert manager._cameras[fake_station.serial].standalone_event is None
    left_out = "third look left out, a live view is running" in caplog.text
    assert left_out is (fake_station.serial == MAINS_SN)


@pytest.mark.parametrize(
    ("running", "holds_slot"),
    [(False, True), (True, False)],
    ids=["ended", "beside the media slot"],
)
async def test_the_third_look_is_taken_when_it_ends_no_live_view(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    timeline: Timeline,
    view: View,
    running: bool,
    holds_slot: bool,
) -> None:
    timeline.answers.extend([not_written(), not_written(), _STILL])
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 60)
    view.running, view.holds_slot = running, holds_slot
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == [15, 35, 70]
    assert view.ended == [15]
    assert view.running is running
    assert entry.runtime_data.snapshots.image_for(MAINS_SN) == _STILL


async def test_a_detection_after_the_third_look_was_left_out_gets_its_own_looks(
    hass: HomeAssistant, entry: MockConfigEntry, timeline: Timeline, view: View
) -> None:
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 69)
    view.running = True
    await timeline.run_to(hass, entry, 71)
    assert view.running
    second = timeline.detect(entry)
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == [15, 35, 86, 106, 141]
    assert all(passed is second for passed in timeline.events[2:])


async def test_a_detection_that_joins_the_queued_third_look_is_asked_for_despite_a_live_view(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    timeline: Timeline,
    view: View,
    fake_station: FakeStation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another job delays the third look: a detection meanwhile makes it its own first."""
    manager = entry.runtime_data.snapshots
    station = entry.runtime_data.coordinators[fake_station.serial].station
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 69)

    async def other_job(*_args: Any) -> None:
        await asyncio.sleep(0)
        timeline.fire_next()
        timeline.now += 2
        timeline.detect(entry)
        view.running = True

    monkeypatch.setattr(manager, "_async_refresh", other_job)
    view.running = True
    manager.async_request_refresh(station, fake_station.serial)
    await wait_until(lambda: not manager.busy)
    await timeline.run_to(hass, entry, 600)

    assert timeline.looks == [15, 35, 72, 92, 142]
    assert view.ended == [15, 69, 72]


async def test_a_job_behind_the_left_out_third_look_still_runs(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    timeline: Timeline,
    view: View,
    fake_station: FakeStation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = entry.runtime_data.snapshots
    station = entry.runtime_data.coordinators[fake_station.serial].station
    timeline.detect(entry)
    await timeline.run_to(hass, entry, 69)
    ran: list[str] = []

    async def other_job(_station: Station, _camera: Any, device_sn: str) -> None:
        ran.append(device_sn)
        await asyncio.sleep(0)
        view.running = True

    monkeypatch.setattr(manager, "_async_refresh", other_job)
    manager.async_request_refresh(station, "before")
    timeline.fire_next()
    manager.async_request_refresh(station, "behind")
    await wait_until(lambda: not manager.busy)

    assert timeline.looks == [15, 35]
    assert ran == ["before", "behind"]
