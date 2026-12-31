"""When a standalone camera is asked for its detection's still: two looks at a battery
camera, three at a mains-powered one, and which answers end the search."""

from __future__ import annotations

import base64
import json
from collections import deque
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Any, Final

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
)
from eufy_home_security.p2p.messages import STANDALONE_RECEIPT_LEN
from eufy_home_security.push.decode import decode_push
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_home_security import snapshots
from custom_components.eufy_home_security.const import CONF_CAMERA_IMAGE

MAINS_SN: Final = "T8417P0000000001"
BATTERY_SN: Final = "T8170P0000000001"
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

    async def run_to(self, hass: HomeAssistant, entry: MockConfigEntry, end: float) -> None:
        """Let the time pass until ``end``, each timer at its own moment."""
        while due := [timer for timer in self._timers if timer[0] <= end]:
            timer = min(due, key=lambda item: item[0])
            self._timers.remove(timer)
            self.now = max(self.now, timer[0])
            timer[1](dt_util.utcnow())
            await wait_until(lambda: not entry.runtime_data.snapshots.busy)
            await hass.async_block_till_done()
        self.now = max(self.now, end)

    def detect(self, entry: MockConfigEntry, of: float | None = None) -> None:
        """A push now, of a person seen now or at ``of``, through the client's de-duplicator."""
        self._pushes += 1
        serial = next(iter(entry.runtime_data.coordinators))
        unique_id = f"{self._pushes:032x}"
        inner = {
            "msg_type": 18,
            "event_type": int(DetectionType.PERSON),
            "device_sn": serial,
            "station_sn": serial,
            "channel": 0,
            "trigger_time": self.at_ms(self.now if of is None else of),
            "unique_id": unique_id,
        }
        push = decode_push(
            {
                "station_sn": serial,
                "device_sn": serial,
                "span_id": f"span-{unique_id}",
                "payload": base64.b64encode(json.dumps(inner).encode()).decode(),
            }
        )
        admitted = entry.runtime_data.eufy.deduplicator.admit(push)
        assert admitted is not None
        entry.runtime_data.router.handle(admitted)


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
