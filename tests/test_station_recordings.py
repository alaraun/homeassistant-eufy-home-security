"""A camera's recordings on its HomeBase, listed and fetched on request (``station_recordings.py``).

End to end on the library's loopback ``FakeStation`` over Home Assistant's websocket
and HTTP test clients: its ``rows`` are the station's history, its ``images`` the
stills on its disk, and a fetched clip's MPEG-TS is remuxed by ``tests/fake_ffmpeg.py``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import AsyncIterator, Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Final, cast

import pytest
from conftest import (
    PUSHED_THUMB_PATH,
    PUSHED_THUMBNAIL,
    SYNTHETIC,
    add_entry,
    detection_event,
    entity_id_for,
    panel_entity_id,
    set_guard_mode,
    setup_entry,
    wait_until,
)
from eufy_home_security import (
    AccountRejectedError,
    ClipWriter,
    DetectionType,
    DeviceTimeoutError,
    E2EKeyType,
    EndToEndEncryptedError,
    EufySecurity,
    HistoryRecord,
    LiveStreamLimitError,
    MediaClip,
    SectionCallback,
    Station,
)
from eufy_home_security.p2p import session as session_module
from eufy_home_security.testing import FakeCloud, FakeStation, camera_device
from fake_ffmpeg import REMUX_MAGIC
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant.typing import (
    ClientSessionGenerator,
    MockHAClientWebSocket,
    WebSocketGenerator,
)
from zones import ZONE_CELLS, ZONE_IDS, offset_text, one_zone, place_zones  # noqa: F401

from custom_components.eufy_home_security import errors, history, recordings, station_recordings
from custom_components.eufy_home_security.const import (
    CAMERA_KEY,
    CONF_EVENT_VIDEOS,
    DOMAIN,
    RECORDING_SYNC_FIRST_DELAY_SECONDS,
)

# Home Assistant's zone and the host's are one unless a test sets them apart.
pytestmark = pytest.mark.usefixtures("one_zone")

CAMERA_NAME: Final = "Front"
# A history row's record id: its day (YYYYMMDD) times 100000 plus a sequence.
_DAY_FACTOR: Final = 100_000
_ROW_TIME: Final = "%Y-%m-%d %H:%M:%S"
JPEG: Final = b"\xff\xd8RECORDING-STILL\xff\xd9"
OBFUSCATED: Final = b"v8_eufysecurity" + b"\x00" * 32
OTHER_SN: Final = "T8160P2000099999"
HOMEBASE_2_SN: Final = "T8010" + SYNTHETIC.station_sn[5:]


@pytest.fixture
async def fake_station(request: pytest.FixtureRequest) -> AsyncIterator[FakeStation]:
    """The conftest station, with the serial a test passes indirectly (default HomeBase 3)."""
    station = FakeStation(serial=getattr(request, "param", SYNTHETIC.station_sn))
    set_guard_mode(station, station.guard_mode)
    station.images[PUSHED_THUMB_PATH] = PUSHED_THUMBNAIL
    await station.start()
    yield station
    station.stop()


@pytest.fixture
def short_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake HomeBase 2 answers no storage query: give up after a tenth of a second."""
    monkeypatch.setattr(session_module, "STORAGE_TIMEOUT", 0.1)
    monkeypatch.setattr(session_module, "SD_INFO_TIMEOUT", 0.1)


def _row(
    counter: int,
    *,
    ago: timedelta = timedelta(minutes=10),
    length_s: int = 10,
    **extra: Any,
) -> dict[str, Any]:
    """A history row of the synthetic camera with a recording that started ``ago``."""
    start = (datetime.now().astimezone() - ago).replace(microsecond=0)
    return {
        "record_id": int(start.strftime("%Y%m%d")) * _DAY_FACTOR + counter,
        "device_sn": SYNTHETIC.camera_sn,
        "start_time": start.strftime(_ROW_TIME),
        "end_time": (start + timedelta(seconds=length_s)).strftime(_ROW_TIME),
        "storage_path": f"/zx/hdd_data0/Camera00/{counter}.zxvideo",
        "frame_num": 6,
        **extra,
    }


def _day_rows(back: int, count: int, **extra: Any) -> list[dict[str, Any]]:
    """``count`` recordings of the day ``back`` days before today, newest first."""
    day = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    start = day - timedelta(days=back)
    rows = []
    for counter in range(count, 0, -1):
        at = start + timedelta(minutes=counter)
        rows.append(
            {
                "record_id": int(at.strftime("%Y%m%d")) * _DAY_FACTOR + counter,
                "device_sn": SYNTHETIC.camera_sn,
                "start_time": at.strftime(_ROW_TIME),
                "end_time": (at + timedelta(seconds=10)).strftime(_ROW_TIME),
                "storage_path": f"/zx/hdd_data0/Camera00/{back}_{counter}.zxvideo",
                **extra,
            }
        )
    return rows


def _day(back: int) -> date:
    return datetime.now().astimezone().date() - timedelta(days=back)


def _queried_days(fake_station: FakeStation) -> list[date]:
    """The day of every history query the station received, in order."""
    return [date.fromisoformat(str(q["start_date"])) for q in fake_station.history_queries]


def _camera(hass: HomeAssistant) -> str:
    return entity_id_for(hass, CAMERA_DOMAIN, SYNTHETIC.camera_sn, CAMERA_KEY)


def _videos(hass: HomeAssistant) -> list[Path]:
    root = history.history_dir(hass)
    return sorted(root.rglob("*.mp4")) if root.is_dir() else []


def _manager(entry: MockConfigEntry) -> station_recordings.StationRecordings:
    manager = entry.runtime_data.station_recordings
    assert manager is not None
    return manager


async def _set_up(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    seed_warm_cache()
    entry = add_entry(hass, options=options)
    assert await setup_entry(hass, entry)
    return entry


async def _ws(client: MockHAClientWebSocket, command: str, **fields: Any) -> dict[str, Any]:
    await client.send_json_auto_id({"type": command, **fields})
    reply: dict[str, Any] = await client.receive_json()
    return reply


async def _list(client: MockHAClientWebSocket, entity_id: str, **fields: Any) -> dict[str, Any]:
    reply = await _ws(client, station_recordings.WS_LIST, entity_id=entity_id, **fields)
    assert reply["success"], reply
    result: dict[str, Any] = reply["result"]
    return result


async def _fetch(client: MockHAClientWebSocket, entity_id: str, ref: str) -> dict[str, Any]:
    return await _ws(client, station_recordings.WS_FETCH, entity_id=entity_id, ref=ref)


async def _refs(client: MockHAClientWebSocket, entity_id: str, **fields: Any) -> dict[int, str]:
    """Each listed recording's library ref, by record id."""
    listed = await _list(client, entity_id, **fields)
    return {r["record_id"]: r["ref"] for r in listed["recordings"]}


def _expire_listings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Age every cached listing past ``LIST_CACHE_SECONDS``."""
    later = station_recordings._clock() + station_recordings.LIST_CACHE_SECONDS + 1
    monkeypatch.setattr(station_recordings, "_clock", lambda: later)


def _count_downloads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record the id of every recording the station is asked to download."""
    calls: list[int] = []
    real = Station.async_download_recording

    async def counting(
        self: Station,
        record: HistoryRecord,
        write: ClipWriter,
        *,
        wait: bool = True,
        on_section: SectionCallback | None = None,
    ) -> MediaClip:
        calls.append(record.record_id)
        return await real(self, record, write, wait=wait, on_section=on_section)

    monkeypatch.setattr(Station, "async_download_recording", counting)
    return calls


def _count_lookups(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the ref of every lookup by ref the station is asked for."""
    calls: list[str] = []
    real = Station.async_history_record_by_ref

    async def counting(self: Station, ref: str, **kwargs: Any) -> HistoryRecord:
        calls.append(ref)
        return await real(self, ref, **kwargs)

    monkeypatch.setattr(Station, "async_history_record_by_ref", counting)
    return calls


def _fail_downloads(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    async def failing(
        self: Station,
        record: HistoryRecord,
        write: ClipWriter,
        *,
        wait: bool = True,
        on_section: SectionCallback | None = None,
    ) -> MediaClip:
        raise error

    monkeypatch.setattr(Station, "async_download_recording", failing)


def _store_data(hass_storage: dict[str, Any], entry: MockConfigEntry) -> dict[str, Any]:
    data: dict[str, Any] = hass_storage[recordings.store_key(entry.entry_id)]["data"]
    return data


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


# ── listing ──────────────────────────────────────────────────────────────────


async def test_the_listing_carries_each_recording_of_the_camera_newest_first(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Times, length, size, settled, a signed thumbnail URL; another camera's row and an
    arming row without a recording are left out."""
    running = _row(3, ago=timedelta(seconds=5), thumb_path="/zx/rec3.jpg", folder_size=2048)
    settled = _row(2, ago=timedelta(minutes=10))
    fake_station.rows = [
        running,
        _row(4, device_sn=OTHER_SN),
        _row(5, storage_path=""),
        settled,
    ]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)

    result = await _list(client, _camera(hass))

    assert result["supported"] is True
    assert (result["more"], result["next"]) == (False, None)
    assert [r["record_id"] for r in result["recordings"]] == [
        running["record_id"],
        settled["record_id"],
    ]
    first, second = result["recordings"]
    started = HistoryRecord.from_row(running).started_at
    assert started is not None
    assert first["started_at"] == started.isoformat()
    assert dt_util.parse_datetime(first["ended_at"]) == started + timedelta(seconds=10)
    assert (first["duration_s"], first["size_bytes"]) == (10.0, 2048)
    assert (first["settled"], second["settled"]) == (False, True)
    assert (first["kind"], first["media_content_id"], first["saved"]) == (None, None, False)
    assert all(isinstance(r["ref"], str) and r["ref"] for r in result["recordings"])
    assert first["ref"] != second["ref"]
    assert first["thumb_url"].startswith(
        f"/api/{DOMAIN}/recording_thumb/{_camera(hass)}/{first['ref']}?authSig="
    )
    assert second["thumb_url"] is None
    assert second["size_bytes"] is None
    await _unload(hass, entry)


async def test_the_listing_names_the_kind_of_the_detections_still(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A recording whose detection's still was written carries that still's kind."""
    row = _row(7)
    fake_station.rows = [row]
    entry = await _set_up(hass, seed_warm_cache)
    entry.runtime_data.router.handle(
        detection_event(
            DetectionType.PERSON,
            t_ms=int(dt_util.utcnow().timestamp() * 1000) - 1000,
            thumb_path=PUSHED_THUMB_PATH,
            record_id=row["record_id"],
        )
    )
    snapshots = entry.runtime_data.snapshots
    await wait_until(lambda: snapshots.image_for(SYNTHETIC.camera_sn) is not None)
    await wait_until(lambda: not snapshots.busy)
    client = await hass_ws_client(hass)

    result = await _list(client, _camera(hass))

    assert [r["kind"] for r in result["recordings"]] == ["person"]
    await _unload(hass, entry)


async def test_a_listing_is_reused_for_a_minute_and_identical_calls_share_one(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two calls in flight cost one listing, a call within a minute none, a later one
    or another day count one more."""
    fake_station.rows = [_row(1)]
    entry = await _set_up(hass, seed_warm_cache)
    clock = [1000.0]
    monkeypatch.setattr(station_recordings, "_clock", lambda: clock[0])
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)

    await client.send_json_auto_id({"type": station_recordings.WS_LIST, "entity_id": entity_id})
    await client.send_json_auto_id({"type": station_recordings.WS_LIST, "entity_id": entity_id})
    replies = [await client.receive_json(), await client.receive_json()]
    assert all(reply["success"] for reply in replies)
    assert _manager(entry).stats.list_queries == 1

    clock[0] += station_recordings.LIST_CACHE_SECONDS - 1
    await _list(client, entity_id)
    assert _manager(entry).stats.list_queries == 1

    await _list(client, entity_id, days=2)
    assert _manager(entry).stats.list_queries == 2

    clock[0] += 2
    await _list(client, entity_id)
    assert _manager(entry).stats.list_queries == 3
    assert _manager(entry).stats.list_calls == 5
    await _unload(hass, entry)


@pytest.mark.parametrize("fields", [{}, {"limit": 5}], ids=["window", "page"])
async def test_a_zone_change_within_the_cache_lifetime_lists_again(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    fields: dict[str, int],
) -> None:
    """A listing counted in one zone is not reused once Home Assistant's zone changed:
    the next call lists again in the new zone; back in the first zone the listing
    still cached answers."""
    fake_station.rows = [_row(1)]
    zones: list[Any] = []
    for name in ("async_list_recordings", "async_list_recordings_page"):
        real = getattr(Station, name)

        async def call(self: Station, *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            zones.append(kwargs.get("zone"))
            return await _real(self, *args, **kwargs)

        monkeypatch.setattr(Station, name, call)
    entry = await _set_up(hass, seed_warm_cache)
    clock = [1000.0]
    monkeypatch.setattr(station_recordings, "_clock", lambda: clock[0])
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    first = dt_util.get_default_time_zone()

    await _list(client, entity_id, **fields)
    await hass.config.async_set_time_zone("Etc/GMT-5")
    clock[0] += 1
    await _list(client, entity_id, **fields)
    await hass.config.async_set_time_zone(str(first))
    await _list(client, entity_id, **fields)

    assert zones == [first, dt_util.get_time_zone("Etc/GMT-5")]
    assert _manager(entry).stats.list_queries == 2
    await _unload(hass, entry)


async def test_a_page_asks_only_the_days_it_needs_and_names_where_the_next_starts(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``limit`` rows newest first from today backwards: no day after the page filled is
    asked; the library's ``next`` continues below the page's last row, in its day; a
    short page asks ``PAGE_DAYS`` days and no more."""
    today, day_before, two_back = _day_rows(0, 3), _day_rows(1, 4), _day_rows(2, 5)
    old = _day_rows(5, 2)
    fake_station.rows = [*today, *day_before, *two_back, *old, *_day_rows(1, 2, device_sn=OTHER_SN)]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    ids = [r["record_id"] for r in (*today, *day_before, *two_back, *old)]

    first = await _list(client, entity_id, days=30, limit=5)

    assert [r["record_id"] for r in first["recordings"]] == ids[:5]
    assert first["more"] is True
    assert isinstance(first["next"], str)
    assert _queried_days(fake_station) == [_day(0), _day(1)]

    fake_station.history_queries.clear()
    second = await _list(client, entity_id, days=30, limit=5, before=first["next"])

    assert [r["record_id"] for r in second["recordings"]] == ids[5:10]
    assert second["more"] is True
    assert _queried_days(fake_station) == [_day(1), _day(2)]
    assert fake_station.history_queries[0]["start_id"] == ids[4]

    fake_station.history_queries.clear()
    rest = await _list(client, entity_id, days=30, limit=50, before=second["next"])

    page_days = station_recordings.PAGE_DAYS
    assert [r["record_id"] for r in rest["recordings"]] == ids[10:]
    assert rest["more"] is True
    assert _queried_days(fake_station) == [_day(back) for back in range(2, 2 + page_days)]
    assert _manager(entry).stats.list_queries == 3
    await _unload(hass, entry)


async def test_a_page_ending_on_a_days_last_row_continues_with_the_day_before(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The cursor is that day's last row; the next page finds nothing older in its day
    and goes on with the day before. The default ``limit`` is 10."""
    today, day_before = _day_rows(0, 3), _day_rows(1, 12)
    fake_station.rows = [*today, *day_before]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)

    first = await _list(client, entity_id, days=3, limit=3)
    assert first["more"] is True

    second = await _list(client, entity_id, days=3, before=first["next"])

    assert [r["record_id"] for r in second["recordings"]] == [
        r["record_id"] for r in day_before[:10]
    ]
    assert second["more"] is True
    assert _queried_days(fake_station) == [_day(0), _day(0), _day(1)]
    await _unload(hass, entry)


async def test_a_page_stays_inside_the_days_window(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """With ``days`` 2 a short page asks today and the day before only and ends the list;
    a page that fills on the window's last row says ``more``, and the page after it is
    empty, asks no day before the window and ends the list."""
    fake_station.rows = [*_day_rows(1, 2), *_day_rows(4, 3)]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)

    page = await _list(client, entity_id, days=2, limit=10)

    assert len(page["recordings"]) == 2
    assert (page["more"], page["next"]) == (False, None)
    assert _queried_days(fake_station) == [_day(0), _day(1)]

    full = await _list(client, entity_id, days=2, limit=2)
    assert (len(full["recordings"]), full["more"]) == (2, True)
    fake_station.history_queries.clear()
    after = await _list(client, entity_id, days=2, limit=2, before=full["next"])

    assert (after["recordings"], after["more"], after["next"]) == ([], False, None)
    assert _queried_days(fake_station) == [_day(1)]
    await _unload(hass, entry)


async def test_a_page_asks_at_most_page_days_and_names_the_day_before_them(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A camera with few recordings: a page asks ``PAGE_DAYS`` days at most; a short page
    with older days left in the window says ``more`` and ``next`` names the day before the
    days it asked, the page from it asks the next ones, the page reaching the window's
    first day ends the list."""
    page_days = station_recordings.PAGE_DAYS
    rare = _day_rows(page_days + 2, 1)
    fake_station.rows = [*_day_rows(1, 3, device_sn=OTHER_SN), *rare]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    days = 2 * page_days + 3

    first = await _list(client, entity_id, days=days, limit=10)

    assert first["recordings"] == []
    assert first["more"] is True
    assert _queried_days(fake_station) == [_day(back) for back in range(page_days)]

    fake_station.history_queries.clear()
    second = await _list(client, entity_id, days=days, limit=10, before=first["next"])

    assert [r["record_id"] for r in second["recordings"]] == [rare[0]["record_id"]]
    assert second["more"] is True
    assert _queried_days(fake_station) == [_day(back) for back in range(page_days, 2 * page_days)]

    fake_station.history_queries.clear()
    last = await _list(client, entity_id, days=days, limit=10, before=second["next"])

    assert (last["recordings"], last["more"], last["next"]) == ([], False, None)
    assert _queried_days(fake_station) == [_day(back) for back in range(2 * page_days, days)]
    await _unload(hass, entry)


async def test_a_day_pages_only_that_days_recordings(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``day`` lists that day's recordings only, newest first, in pages: no query of a
    later or an earlier day, the cursor stays in the day, the last page ends the list.
    The window reaches back to the day whatever the entry's history days."""
    today, day_before, two_back = _day_rows(0, 3), _day_rows(1, 12), _day_rows(2, 5)
    fake_station.rows = [*today, *day_before, *two_back]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    ids = [r["record_id"] for r in day_before]

    first = await _list(client, entity_id, day=_day(1).isoformat(), limit=5)
    second = await _list(client, entity_id, day=_day(1).isoformat(), limit=5, before=first["next"])
    last = await _list(client, entity_id, day=_day(1).isoformat(), limit=5, before=second["next"])

    listed = [r["record_id"] for p in (first, second, last) for r in p["recordings"]]
    assert listed == ids
    assert (first["more"], second["more"], last["more"], last["next"]) == (True, True, False, None)
    assert set(_queried_days(fake_station)) == {_day(1)}

    fake_station.history_queries.clear()
    older = await _list(client, entity_id, day=_day(2).isoformat())
    assert [r["record_id"] for r in older["recordings"]] == [r["record_id"] for r in two_back]
    assert older["more"] is False
    assert set(_queried_days(fake_station)) == {_day(2)}
    await _unload(hass, entry)


async def test_a_day_outside_the_listing_bounds(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A day ``MAX_LIST_DAYS`` back from Home Assistant's today lists nothing and asks
    nothing (zones apart: ``test_the_listing_bounds_count_home_assistants_days``; a later
    day than today: ``test_today_is_home_assistants_day_across_both_midnights``)."""
    fake_station.rows = [*_day_rows(0, 2), *_day_rows(1, 2)]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    older = dt_util.now().date() - timedelta(days=station_recordings.MAX_LIST_DAYS)

    old = await _list(client, entity_id, day=older.isoformat())
    assert (old["recordings"], old["more"]) == ([], False)
    assert fake_station.history_queries == []
    await _unload(hass, entry)


def _station_day_rows(day: date, offset: timedelta, count: int) -> list[dict[str, Any]]:
    """``count`` recordings of the station's ``day`` (its zone ``offset``), newest first."""
    return [
        {
            "record_id": int(day.strftime("%Y%m%d")) * _DAY_FACTOR + counter,
            "device_sn": SYNTHETIC.camera_sn,
            "start_time": f"{day} 00:{counter:02d}:00",
            "end_time": f"{day} 00:{counter:02d}:10",
            "time_zone": offset_text(offset),
            "storage_path": f"/zx/hdd_data0/Camera00/{day:%d}_{counter}.zxvideo",
        }
        for counter in range(count, 0, -1)
    ]


@pytest.mark.parametrize("pick", [0, 1], ids=["today", "tomorrow"])
@pytest.mark.parametrize(("ha_hour", "host"), ZONE_CELLS, ids=ZONE_IDS)
async def test_today_is_home_assistants_day_across_both_midnights(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    pick: int,
    ha_hour: int,
    host: tuple[int, int],
) -> None:
    """A picked ``day`` of today or later is Home Assistant's today, whatever the host's
    zone: the library is asked from that day in Home Assistant's zone and lists that
    day's recordings."""
    ha_day, _host_day, offset = await place_zones(hass, ha_hour, host)
    rows = {day: _station_day_rows(day, offset, 2) for day in (ha_day - timedelta(days=1), ha_day)}
    fake_station.rows = [row for day_rows in rows.values() for row in day_rows]
    asked: list[date | None] = []
    real = Station.async_list_recordings_page

    async def page(self: Station, *args: Any, **kwargs: Any) -> Any:
        asked.append(kwargs.get("until"))
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Station, "async_list_recordings_page", page)
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)

    result = await _list(client, _camera(hass), day=(ha_day + timedelta(days=pick)).isoformat())

    assert asked == [ha_day]
    assert [r["record_id"] for r in result["recordings"]] == [r["record_id"] for r in rows[ha_day]]
    assert set(_queried_days(fake_station)) == {ha_day}
    await _unload(hass, entry)


@pytest.mark.parametrize("fields", [{"days": 1}, {"days": 1, "limit": 5}], ids=["window", "page"])
@pytest.mark.parametrize(("ha_hour", "host"), ZONE_CELLS, ids=ZONE_IDS)
async def test_a_window_without_a_day_is_home_assistants_today(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    fields: dict[str, int],
    ha_hour: int,
    host: tuple[int, int],
) -> None:
    """``days`` 1 without a ``day``, as the whole window and as a page, lists Home
    Assistant's today, whatever the host's zone."""
    ha_day, _host_day, offset = await place_zones(hass, ha_hour, host)
    rows = {
        day: _station_day_rows(day, offset, 2)
        for day in (ha_day - timedelta(days=1), ha_day, ha_day + timedelta(days=1))
    }
    fake_station.rows = [row for day_rows in rows.values() for row in day_rows]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)

    result = await _list(client, _camera(hass), **fields)

    assert [r["record_id"] for r in result["recordings"]] == [r["record_id"] for r in rows[ha_day]]
    assert set(_queried_days(fake_station)) == {ha_day}
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("back", "lists"), [(29, True), (30, False), (31, False)], ids=["oldest", "older", "much_older"]
)
@pytest.mark.parametrize(("ha_hour", "host"), ZONE_CELLS, ids=ZONE_IDS)
async def test_the_listing_bounds_count_home_assistants_days(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    back: int,
    lists: bool,
    ha_hour: int,
    host: tuple[int, int],
) -> None:
    """The oldest day the card offers (``MAX_LIST_DAYS - 1`` back from Home Assistant's
    today) lists its recordings and an older one lists nothing, whatever the host's
    zone."""
    ha_day, _host_day, offset = await place_zones(hass, ha_hour, host)
    day = ha_day - timedelta(days=back)
    rows = _station_day_rows(day, offset, 2)
    fake_station.rows = rows
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)

    result = await _list(client, _camera(hass), day=day.isoformat())

    expected = [r["record_id"] for r in rows] if lists else []
    assert [r["record_id"] for r in result["recordings"]] == expected
    assert set(_queried_days(fake_station)) == ({day} if lists else set())
    await _unload(hass, entry)


async def test_a_page_request_out_of_bounds_is_refused(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``limit`` 1..50, ``before`` a cursor the library issued for this camera (else the
    library refuses it before sending); nothing is queried."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)

    for fields in (
        {"limit": 0},
        {"limit": 51},
        {"before": "last-week"},
        {"before": "2000-01-02/12"},  # hygiene: ok
        {"before": "12345"},
        {"before": "20261399"},
        {"before": "v1.d.20260101.0000"},
        {"day": "yesterday"},  # hygiene: ok
    ):
        reply = await _ws(client, station_recordings.WS_LIST, entity_id=entity_id, **fields)
        assert reply["error"]["code"] == "invalid_format", fields
    assert fake_station.history_queries == []
    await _unload(hass, entry)


async def test_listing_errors_name_what_failed(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``not_found`` for an unknown entity or one that is no camera of this integration;
    ``unavailable`` for a station that does not answer and for an unloaded entry."""
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)

    for entity_id in ("camera.nowhere", panel_entity_id(hass)):
        reply = await _ws(client, station_recordings.WS_LIST, entity_id=entity_id)
        assert reply["error"]["code"] == "not_found", entity_id

    async def silent(self: Station, *args: Any, **kwargs: Any) -> list[HistoryRecord]:
        raise DeviceTimeoutError("no answer")

    monkeypatch.setattr(Station, "async_list_recordings", silent)
    monkeypatch.setattr(Station, "async_list_recordings_page", silent)
    reply = await _ws(client, station_recordings.WS_LIST, entity_id=_camera(hass))
    assert reply["error"]["code"] == "unavailable"
    reply = await _ws(client, station_recordings.WS_LIST, entity_id=_camera(hass), limit=10)
    assert reply["error"]["code"] == "unavailable"

    await _unload(hass, entry)
    reply = await _ws(client, station_recordings.WS_LIST, entity_id=_camera(hass))
    assert reply["error"]["code"] == "unavailable"


async def test_another_cameras_ref_and_cursor_are_refused_and_a_row_without_a_ref_has_no_links(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_client_no_auth: ClientSessionGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the first camera a second camera's ref is ``not_found`` (fetch and
    thumbnail) and its cursor ``invalid_format``; a row without a record id lists with no
    ref and no thumbnail."""
    fake_cloud.devices.append(
        camera_device(OTHER_SN, station_sn=fake_station.serial, channel=1, name="Back")
    )
    fake_station.images["/zx/other.jpg"] = JPEG
    fake_station.rows = [
        _row(1, thumb_path="/zx/rec1.jpg"),
        _row(0, thumb_path="/zx/rec0.jpg", record_id=0),
        _row(3, device_sn=OTHER_SN, thumb_path="/zx/other.jpg"),
        _row(4, device_sn=OTHER_SN),
    ]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    first = _camera(hass)
    second = entity_id_for(hass, CAMERA_DOMAIN, OTHER_SN, CAMERA_KEY)

    listed = await _list(client, first)
    other = await _list(client, second, limit=1)
    other_row = other["recordings"][0]
    _expire_listings(monkeypatch)

    no_ref = [r for r in listed["recordings"] if r["record_id"] == 0]
    assert no_ref
    assert {(r["ref"], r["thumb_url"]) for r in no_ref} == {(None, None)}
    fetched = await _fetch(client, first, other_row["ref"])
    assert fetched["error"]["code"] == "not_found"
    thumb = async_sign_path(
        hass,
        station_recordings.THUMB_URL.format(entity_id=first, ref=other_row["ref"]),
        timedelta(minutes=5),
    )
    assert (await (await hass_client_no_auth()).get(thumb)).status == 404
    page = await _ws(client, station_recordings.WS_LIST, entity_id=first, before=other["next"])
    assert page["error"]["code"] == "invalid_format"
    assert _videos(hass) == []
    await _unload(hass, entry)


# ── history days ─────────────────────────────────────────────────────────────


def _compact(day: date) -> str:
    return day.strftime("%Y%m%d")


def _month_of(day: date) -> str:
    return day.strftime("%Y-%m")


def _dates_queried(fake_station: FakeStation) -> list[tuple[str, str]]:
    """The (start, end) of every calendar query the station received, in order."""
    return [
        (str(q["payload"]["start_date"]), str(q["payload"]["end_date"]))
        for q in fake_station.history_date_queries
    ]


async def _days(client: MockHAClientWebSocket, entity_id: str, month: Any) -> dict[str, Any]:
    return await _ws(client, station_recordings.WS_DAYS, entity_id=entity_id, month=month)


async def test_the_days_of_a_month_with_history_come_from_one_station_query(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The month from its first day to today, or a past month to its last day, in one
    station-wide query; days the station answers without activity are left out."""
    today = dt_util.now().date()
    first = today.replace(day=1)
    before = first - timedelta(days=1)
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)

    fake_station.history_date_items = [
        {"days": _compact(today), "count": 2},
        {"days": _compact(first), "count": 0},
    ]
    reply = await _days(client, entity_id, _month_of(today))
    assert reply["result"] == {"supported": True, "days": [today.isoformat()]}
    assert _dates_queried(fake_station) == [(_compact(first), _compact(today))]

    fake_station.history_date_items = [
        {"days": _compact(before), "count": 1},
        {"days": _compact(before.replace(day=15)), "count": 0},
        {"days": _compact(before.replace(day=1)), "count": 4},
    ]
    reply = await _days(client, entity_id, _month_of(before))
    assert reply["result"]["days"] == [before.replace(day=1).isoformat(), before.isoformat()]
    assert _dates_queried(fake_station)[-1] == (_compact(before.replace(day=1)), _compact(before))
    await _unload(hass, entry)


async def test_the_days_of_a_month_are_reused_for_a_minute_and_a_later_month_asks_nothing(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second request within ``LIST_CACHE_SECONDS`` is answered without a query; once
    it expired, the station is asked again. A month after today has no days."""
    today = dt_util.now().date()
    fake_station.history_date_items = [{"days": _compact(today), "count": 1}]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    month = _month_of(today)

    first = await _days(client, entity_id, month)
    again = await _days(client, entity_id, month)
    assert first["result"] == again["result"] == {"supported": True, "days": [today.isoformat()]}
    assert len(fake_station.history_date_queries) == 1

    fake_station.history_date_items = []
    _expire_listings(monkeypatch)
    assert (await _days(client, entity_id, month))["result"]["days"] == []
    assert len(fake_station.history_date_queries) == 2

    later = (today.replace(day=28) + timedelta(days=5)).replace(day=1)
    reply = await _days(client, entity_id, _month_of(later))
    assert reply["result"] == {"supported": True, "days": []}
    assert len(fake_station.history_date_queries) == 2
    await _unload(hass, entry)


class _DaysStation:
    """A stand-in station for the history days: its serial, always connected, fixed days."""

    def __init__(self, serial: str, days: list[date]) -> None:
        self.serial = serial
        self.connected = True
        self.days = days
        self.queries = 0

    async def async_list_history_dates(
        self, start_date: date, end_date: date, *, timeout: float | None = None
    ) -> list[date]:
        self.queries += 1
        return self.days


async def test_history_days_are_reused_per_station_never_across_stations(
    hass: HomeAssistant,
) -> None:
    """Cameras on two HomeBases each get their own station's days for the same range;
    a second camera on the same HomeBase reuses its answer."""
    manager = station_recordings.StationRecordings(hass, cast(Any, None), cast(Any, None))
    first, second = (
        _DaysStation(SYNTHETIC.station_sn, [date(2026, 12, 1)]),
        _DaysStation(HOMEBASE_2_SN, [date(2026, 12, 2)]),
    )

    def camera(station: _DaysStation, device_sn: str) -> Any:
        return station_recordings._Camera(
            "camera.stand_in", cast(Any, None), cast(Any, station), device_sn, manager
        )

    start, end = date(2026, 12, 1), date(2026, 12, 31)
    assert await manager.async_history_days(camera(first, SYNTHETIC.camera_sn), start, end) == [
        date(2026, 12, 1)
    ]
    assert await manager.async_history_days(camera(second, OTHER_SN), start, end) == [
        date(2026, 12, 2)
    ]
    assert await manager.async_history_days(camera(first, OTHER_SN), start, end) == [
        date(2026, 12, 1)
    ]
    assert (first.queries, second.queries) == (1, 1)


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (DeviceTimeoutError("no answer"), "unavailable"),
        (AccountRejectedError(1306, -104), "account_rejected"),
    ],
)
async def test_history_days_errors_name_what_failed(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    code: str,
) -> None:
    """A month that is no ``YYYY-MM`` is ``invalid_format`` and asks nothing;
    ``not_found`` for an entity that is no camera of this integration; a library error
    maps to the listing's codes (the sharing hint for -104); ``unavailable`` once the
    entry is unloaded."""
    entry = await _set_up(hass, seed_warm_cache)
    coordinator = entry.runtime_data.coordinators[SYNTHETIC.station_sn]
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    month = _month_of(dt_util.now().date())

    day = "2026-12-01"  # hygiene: ok (a day is no month)
    for bad in ("2026-13", "2026-00", "2026-1", day, "2026-W05", "december", 202612, None):
        reply = await _days(client, entity_id, bad)
        assert reply["error"]["code"] == "invalid_format", bad
    for other in ("camera.nowhere", panel_entity_id(hass)):
        assert (await _days(client, other, month))["error"]["code"] == "not_found", other
    assert fake_station.history_date_queries == []

    async def failing(self: Station, *args: Any, **kwargs: Any) -> list[date]:
        raise error

    monkeypatch.setattr(Station, "async_list_history_dates", failing)
    reply = await _days(client, entity_id, month)
    assert reply["error"]["code"] == code
    if code == "account_rejected":
        hint = f"{errors.station_display_name(coordinator)} does not accept this eufy account"
        assert reply["error"]["message"].startswith(hint)

    await _unload(hass, entry)
    assert (await _days(client, entity_id, month))["error"]["code"] == "unavailable"


# ── fetch ────────────────────────────────────────────────────────────────────


async def test_a_fetch_stores_the_recording_as_the_sync_would_and_returns_a_playable_url(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_client_no_auth: ClientSessionGenerator,
    hass_storage: dict[str, Any],
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``<start>_<camera>_event.mp4`` in the history, noted in the sync's Store; the URL
    is a signed media path a ``<video>`` loads without a header; a second fetch
    downloads nothing; the listing shows the stored file."""
    downloads = _count_downloads(monkeypatch)
    row = _row(4)
    fake_station.rows = [row]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    ref = (await _refs(client, entity_id))[row["record_id"]]
    lookups = _count_lookups(monkeypatch)

    reply = await _fetch(client, entity_id, ref)

    assert reply["success"], reply
    assert lookups == [], "a fresh listing's row is not looked up again"
    (video,) = _videos(hass)
    started = HistoryRecord.from_row(row).started_at
    assert started is not None
    assert video.name == (
        f"{dt_util.as_local(started).strftime('%Y-%m-%d_%H-%M-%S')}_{CAMERA_NAME}_event.mp4"
    )
    content_id = f"media-source://media_source/local/{DOMAIN}/{CAMERA_NAME}/{video.name}"
    assert (reply["result"]["media_content_id"], reply["result"]["parts"]) == (content_id, 1)
    url = reply["result"]["url"]
    assert url.startswith(f"/media/local/{DOMAIN}/{CAMERA_NAME}/{video.name}?authSig=")
    response = await (await hass_client_no_auth()).get(url)
    assert response.status == 200
    assert (await response.read()).startswith(REMUX_MAGIC)

    again = await _fetch(client, entity_id, ref)
    assert again["result"] == {**reply["result"], "url": again["result"]["url"]}
    assert downloads == [row["record_id"]]

    # Stored and listed before: plays from the history with the station silent, the listing gone.
    async def silent(self: Station, ref: str, **kwargs: Any) -> HistoryRecord:
        raise DeviceTimeoutError("no answer")

    monkeypatch.setattr(Station, "async_history_record_by_ref", silent)
    _expire_listings(monkeypatch)
    offline = await _fetch(client, entity_id, ref)
    assert offline["result"]["media_content_id"] == reply["result"]["media_content_id"]

    listed = await _list(client, entity_id)
    assert listed["recordings"][0]["media_content_id"] == content_id
    assert listed["recordings"][0]["saved"] is True

    await _unload(hass, entry)
    stored = _store_data(hass_storage, entry)["records"][
        recordings.record_key(SYNTHETIC.station_sn, row["record_id"])
    ]
    assert stored == {
        "file": video.name,
        "folder": CAMERA_NAME,
        "station": SYNTHETIC.station_sn,
        "device": SYNTHETIC.camera_sn,
        "started": started.isoformat(),
    }


async def test_a_fetch_of_a_recording_in_sections_is_listed_saved_without_a_media_id(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A recording whose codec changes midway is stored as two MP4s, noted in the Store
    with both names; every fetch answers the first with ``parts`` 2, and the listing
    marks it saved with no media id, so the card plays it whole from the station."""
    downloads = _count_downloads(monkeypatch)
    fake_station.recording_frames = 12
    fake_station.recording_codec_switch = 4
    row = _row(4, frame_num=12)
    fake_station.rows = [row]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    ref = (await _refs(client, entity_id))[row["record_id"]]

    reply = await _fetch(client, entity_id, ref)

    assert reply["success"], reply
    first, later = _videos(hass)
    assert reply["result"]["media_content_id"].endswith(f"/{CAMERA_NAME}/{first.name}")
    assert reply["result"]["parts"] == 2
    assert _manager(entry).stats.fetch_codec_changes == 1
    again = await _fetch(client, entity_id, ref)
    assert again["result"]["parts"] == 2

    async def silent(self: Station, ref: str, **kwargs: Any) -> HistoryRecord:
        raise DeviceTimeoutError("no answer")

    monkeypatch.setattr(Station, "async_history_record_by_ref", silent)
    _expire_listings(monkeypatch)
    offline = await _fetch(client, entity_id, ref)
    assert offline["result"]["parts"] == 2
    assert downloads == [row["record_id"]]

    (listed,) = (await _list(client, entity_id))["recordings"]
    assert (listed["saved"], listed["media_content_id"]) == (True, None)

    await _unload(hass, entry)
    stored = _store_data(hass_storage, entry)["records"][
        recordings.record_key(SYNTHETIC.station_sn, row["record_id"])
    ]
    assert (stored["file"], stored["sections"]) == (first.name, [later.name])


async def test_a_fetch_with_a_key_it_does_not_take_is_refused(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only ``entity_id`` and ``ref``: anything else (a ``record_id`` too) is
    ``invalid_format``, and nothing is downloaded."""
    downloads = _count_downloads(monkeypatch)
    row = _row(4)
    fake_station.rows = [row]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)

    ref = (await _refs(client, _camera(hass)))[row["record_id"]]

    for fields in ({"ref": ref, "save": False}, {"record_id": row["record_id"]}):
        reply = await _ws(client, station_recordings.WS_FETCH, entity_id=_camera(hass), **fields)
        assert reply["error"]["code"] == "invalid_format", fields
    assert downloads == []
    assert _videos(hass) == []
    await _unload(hass, entry)


@pytest.mark.parametrize("other", ["station", "start", "camera", "none"])
async def test_a_stored_file_of_another_recording_under_the_same_id_is_not_offered(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    other: str,
) -> None:
    """A file stored for the same record id of another station, or of this station's
    earlier recording, or noted for another camera, is not this row's: the listing
    offers no file and a fetch downloads the row, also once the listing has expired and
    the ref is looked up. ``none``: the row's own record, offered and played without a
    download; another camera's still under the same id does not name it."""
    downloads = _count_downloads(monkeypatch)
    row = _row(4)
    fake_station.rows = [row]
    started = HistoryRecord.from_row(row).started_at
    assert started is not None
    earlier = started - timedelta(minutes=1)
    name = f"{dt_util.as_local(earlier).strftime('%Y-%m-%d_%H-%M-%S')}_{CAMERA_NAME}_event.mp4"
    folder = history.history_dir(hass) / CAMERA_NAME
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(b"another recording")
    station_sn = "T8030P2000099999" if other == "station" else SYNTHETIC.station_sn
    noted_start = earlier if other == "start" else started
    seed_warm_cache()
    entry = add_entry(hass)
    key = recordings.store_key(entry.entry_id)
    hass_storage[key] = {
        "version": 1,
        "minor_version": 2,
        "key": key,
        "data": {
            "records": {
                recordings.record_key(station_sn, row["record_id"]): {
                    "file": name,
                    "folder": CAMERA_NAME,
                    "station": station_sn,
                    "device": "T8113P2000099999" if other == "camera" else SYNTHETIC.camera_sn,
                    "started": noted_start.isoformat(),
                }
            }
        },
    }
    assert await setup_entry(hass, entry)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)

    entry.runtime_data.history.async_save(
        "T8113P2000099999", JPEG, dt_util.utcnow(), "person", record_id=row["record_id"]
    )

    listed = (await _list(client, entity_id))["recordings"][0]
    _expire_listings(monkeypatch)
    reply = await _fetch(client, entity_id, listed["ref"])

    assert reply["success"], reply
    assert listed["kind"] is None
    if other == "none":
        assert listed["media_content_id"].endswith(name)
        assert reply["result"]["media_content_id"].endswith(name)
        assert downloads == []
    else:
        assert listed["media_content_id"] is None
        assert not reply["result"]["media_content_id"].endswith(name)
        assert downloads == [row["record_id"]]
    assert (folder / name).read_bytes() == b"another recording"
    await _unload(hass, entry)


async def test_a_fetched_recording_takes_its_detections_still_name(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Same stamp and kind as the still its detection wrote, as the sync names it."""
    row = _row(7)
    fake_station.rows = [row]
    entry = await _set_up(hass, seed_warm_cache)
    entry.runtime_data.router.handle(
        detection_event(
            DetectionType.PERSON,
            t_ms=int((dt_util.utcnow() - timedelta(minutes=9, seconds=57)).timestamp() * 1000),
            thumb_path=PUSHED_THUMB_PATH,
            record_id=row["record_id"],
        )
    )
    snapshots = entry.runtime_data.snapshots
    await wait_until(lambda: snapshots.image_for(SYNTHETIC.camera_sn) is not None)
    await wait_until(lambda: not snapshots.busy)
    await hass.async_block_till_done()
    (still,) = sorted(history.history_dir(hass).rglob("*.jpg"))
    client = await hass_ws_client(hass)
    ref = (await _refs(client, _camera(hass)))[row["record_id"]]

    reply = await _fetch(client, _camera(hass), ref)

    assert reply["success"], reply
    (video,) = _videos(hass)
    assert video.stem == still.stem
    await _unload(hass, entry)


async def test_the_sync_never_downloads_a_fetched_recording_again(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With event videos on since before the recording, a fetch first and a pass after
    cost one download and leave one file."""
    downloads = _count_downloads(monkeypatch)
    row = _row(5)
    fake_station.rows = [row]
    seed_warm_cache()
    entry = add_entry(hass, options={CONF_EVENT_VIDEOS: True})
    key = recordings.store_key(entry.entry_id)
    since = dt_util.utcnow() - timedelta(hours=1)
    hass_storage[key] = {
        "version": 1,
        "minor_version": 1,
        "key": key,
        "data": {"records": {}, "since": since.isoformat()},
    }
    assert await setup_entry(hass, entry)
    client = await hass_ws_client(hass)
    ref = (await _refs(client, _camera(hass)))[row["record_id"]]

    reply = await _fetch(client, _camera(hass), ref)
    assert reply["success"], reply
    sync = entry.runtime_data.recordings
    assert sync is not None
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=RECORDING_SYNC_FIRST_DELAY_SECONDS + 1)
    )
    await hass.async_block_till_done()
    await wait_until(lambda: (sync.stats(SYNTHETIC.station_sn) or {}).get("passes") == 1)
    await wait_until(lambda: not sync.busy)

    assert downloads == [row["record_id"]]
    assert len(_videos(hass)) == 1
    await _unload(hass, entry)


# A file beside the history folder, in Home Assistant's media folder.
_OUTSIDE: Final = "outside.mp4"


@pytest.mark.parametrize(
    ("folder", "file"),
    [
        ("..", _OUTSIDE),
        (CAMERA_NAME, f"../../{_OUTSIDE}"),
        (CAMERA_NAME, "{media}/" + _OUTSIDE),
        ("{media}", _OUTSIDE),
        ("Linked", _OUTSIDE),
    ],
    ids=["dotdot-folder", "dotdot-file", "absolute-file", "absolute-folder", "symlink"],
)
async def test_a_stored_name_that_leaves_the_history_folder_is_never_served(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
    folder: str,
    file: str,
) -> None:
    """A Store whose names reach outside the history is not followed: the listing shows
    no file, and a fetch downloads the recording into the camera's folder."""
    row = _row(6)
    fake_station.rows = [row]
    media = history.media_dir(hass)
    outside = media / _OUTSIDE
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_bytes(b"not a recording")
    (history.history_dir(hass)).mkdir(parents=True, exist_ok=True)
    (history.history_dir(hass) / "Linked").symlink_to(media, target_is_directory=True)
    seed_warm_cache()
    entry = add_entry(hass)
    key = recordings.store_key(entry.entry_id)
    started = HistoryRecord.from_row(row).started_at
    assert started is not None
    record = {
        "file": file.format(media=media),
        "folder": folder.format(media=media),
        "station": SYNTHETIC.station_sn,
        "device": SYNTHETIC.camera_sn,
        "started": started.isoformat(),
    }
    hass_storage[key] = {
        "version": 1,
        "minor_version": 1,
        "key": key,
        "data": {"records": {str(row["record_id"]): record}},
    }
    assert await setup_entry(hass, entry)
    client = await hass_ws_client(hass)

    with caplog.at_level(logging.DEBUG, logger=recordings.__name__):
        listed = await _list(client, _camera(hass))
        reply = await _fetch(client, _camera(hass), listed["recordings"][0]["ref"])

    assert listed["recordings"][0]["media_content_id"] is None
    assert reply["success"], reply
    (video,) = _videos(hass)
    assert video.parent == history.history_dir(hass) / CAMERA_NAME
    assert reply["result"]["media_content_id"].endswith(f"/{CAMERA_NAME}/{video.name}")
    assert any("outside the history folder" in r.getMessage() for r in caplog.records)
    assert outside.read_bytes() == b"not a recording"
    await _unload(hass, entry)


async def test_two_fetches_of_one_recording_share_its_download(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second fetch while the first downloads joins it; both get the same file."""
    downloads = _count_downloads(monkeypatch)
    row = _row(6)
    fake_station.rows = [row]
    entry = await _set_up(hass, seed_warm_cache)
    first = await hass_ws_client(hass)
    second = await hass_ws_client(hass)
    entity_id = _camera(hass)
    ref = (await _refs(first, entity_id))[row["record_id"]]

    replies = await asyncio.gather(_fetch(first, entity_id, ref), _fetch(second, entity_id, ref))

    assert all(reply["success"] for reply in replies), replies
    assert replies[0]["result"]["media_content_id"] == replies[1]["result"]["media_content_id"]
    assert downloads == [row["record_id"]]
    assert _manager(entry).stats.fetch_calls == 2
    await _unload(hass, entry)


async def test_fetch_errors_name_what_failed(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``not_found`` (a ref the library did not issue, a row the station no longer
    lists), ``not_settled``, ``busy``, ``unavailable`` and ``failed``; none leaves a file
    behind."""
    running = _row(1, ago=timedelta(seconds=5))
    settled = _row(2)
    incomplete = _row(3, frame_num=40)
    gone = _row(5)
    fake_station.rows = [running, settled, incomplete, gone]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    refs = await _refs(client, entity_id)

    async def code(ref: str) -> str:
        reply = await _fetch(client, entity_id, ref)
        assert not reply["success"], reply
        result: str = reply["error"]["code"]
        return result

    assert await code("v1.r.garbled") == "not_found"
    assert await code(refs[running["record_id"]]) == "not_settled"
    assert await code(refs[incomplete["record_id"]]) == "failed"
    _fail_downloads(monkeypatch, LiveStreamLimitError("spent", limit=1))
    assert await code(refs[settled["record_id"]]) == "busy"
    _fail_downloads(monkeypatch, DeviceTimeoutError("no keyframe"))
    assert await code(refs[settled["record_id"]]) == "unavailable"
    fake_station.rows.remove(gone)
    _expire_listings(monkeypatch)
    assert await code(refs[gone["record_id"]]) == "not_found"
    assert _videos(hass) == []
    assert _manager(entry).stats.fetch_failed == 3
    await _unload(hass, entry)


async def test_a_fetch_of_a_pin_protected_recording_names_the_remedy(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A recording under the PIN-protected key (its row's ``cipher_id``) is refused by the
    library before anything is sent: ``pin_protected`` with the remedy, no file, counted
    as a failed fetch."""
    pin = _row(2, cipher_id=(4 << 24) | 10)
    fake_station.rows = [pin]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    refs = await _refs(client, entity_id)

    reply = await _fetch(client, entity_id, refs[pin["record_id"]])

    assert not reply["success"], reply
    assert reply["error"] == {
        "code": station_recordings.ERR_PIN_PROTECTED,
        "message": station_recordings.PIN_PROTECTED_MESSAGE,
    }
    assert _videos(hass) == []
    assert _manager(entry).stats.fetch_failed == 1
    await _unload(hass, entry)


async def test_a_fetch_whose_cloud_key_could_not_be_used_says_so(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A recording under the owner's cloud key that the library could not use: still
    ``unavailable`` (a later try may work), worded as the key, not as the HomeBase."""
    settled = _row(2)
    fake_station.rows = [settled]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    refs = await _refs(client, entity_id)
    _fail_downloads(
        monkeypatch,
        EndToEndEncryptedError("no usable key", key_type=E2EKeyType.CIPHER, key_id=2),
    )

    reply = await _fetch(client, entity_id, refs[settled["record_id"]])

    assert reply["error"] == {
        "code": station_recordings.ERR_UNAVAILABLE,
        "message": station_recordings.E2E_KEY_MESSAGE,
    }
    await _unload(hass, entry)


async def test_a_fetch_cut_at_a_codec_change_says_so_and_each_request_tries_again(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A download the library cuts at a video-codec change answers ``codec_change`` with
    its own message, keeps nothing and is noted given up as cut, so the sync leaves it;
    a second request downloads it again (with sections the library goes on past the
    change)."""
    calls: list[int] = []
    real = Station.async_download_recording

    async def cut(
        self: Station,
        record: HistoryRecord,
        write: ClipWriter,
        *,
        wait: bool = True,
        on_section: SectionCallback | None = None,
    ) -> MediaClip:
        calls.append(record.record_id)
        clip = await real(self, record, write, wait=wait, on_section=on_section)
        return dataclasses.replace(clip, ended_early=True)

    monkeypatch.setattr(Station, "async_download_recording", cut)
    fake_station.recording_frames = 6
    row = _row(4)
    fake_station.rows = [row]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    ref = (await _refs(client, entity_id))[row["record_id"]]

    first = await _fetch(client, entity_id, ref)
    second = await _fetch(client, entity_id, ref)

    for reply in (first, second):
        assert not reply["success"], reply
        assert reply["error"]["code"] == station_recordings.ERR_CODEC_CHANGE
        assert reply["error"]["message"].startswith(
            "This recording changes video format partway through"
        )
    assert calls == [row["record_id"]] * 2
    assert _videos(hass) == []
    assert (_manager(entry).stats.fetch_downloads, _manager(entry).stats.fetch_failed) == (2, 2)
    await _unload(hass, entry)
    started = HistoryRecord.from_row(row).started_at
    assert started is not None
    assert _store_data(hass_storage, entry)["records"][
        recordings.record_key(SYNTHETIC.station_sn, row["record_id"])
    ] == {
        "file": None,
        "station": SYNTHETIC.station_sn,
        "started": started.isoformat(),
        "cut": True,
    }


async def test_a_station_that_refuses_the_account_answers_account_rejected_on_every_request(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_client_no_auth: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """-104 on the listing, the lookup by ref, the download and the still: the sharing
    hint naming the station (a 403 for the still), never "did not answer"."""
    fake_station.images["/zx/rec1.jpg"] = JPEG
    row = _row(1, thumb_path="/zx/rec1.jpg")
    fake_station.rows = [row]
    entry = await _set_up(hass, seed_warm_cache)
    coordinator = entry.runtime_data.coordinators[SYNTHETIC.station_sn]
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    listed = (await _list(client, entity_id))["recordings"][0]
    hint = f"{errors.station_display_name(coordinator)} does not accept this eufy account"

    async def refused(*args: Any, **kwargs: Any) -> Any:
        raise AccountRejectedError(1103, -104)

    def code(reply: dict[str, Any]) -> tuple[str, bool]:
        return reply["error"]["code"], reply["error"]["message"].startswith(hint)

    monkeypatch.setattr(Station, "async_list_recordings_page", refused)
    page = await _ws(client, station_recordings.WS_LIST, entity_id=entity_id, limit=5)
    assert code(page) == ("account_rejected", True)

    monkeypatch.setattr(Station, "async_fetch_still", refused)
    assert (await (await hass_client_no_auth()).get(listed["thumb_url"])).status == 403

    _fail_downloads(monkeypatch, AccountRejectedError(1024, -104))
    assert code(await _fetch(client, entity_id, listed["ref"])) == ("account_rejected", True)

    _expire_listings(monkeypatch)
    monkeypatch.setattr(Station, "async_history_record_by_ref", refused)
    assert code(await _fetch(client, entity_id, listed["ref"])) == ("account_rejected", True)
    assert _videos(hass) == []
    await _unload(hass, entry)


async def test_the_refs_remembered_for_stored_recordings_are_bounded_oldest_out(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With room for two refs, a listing of three keeps its two newest; a recording
    found by a lookup by ref is remembered too, so it plays later while the station is
    silent."""
    monkeypatch.setattr(station_recordings, "REF_IDS_ITEMS", 2)
    rows = [_row(3, ago=timedelta(minutes=5)), _row(2), _row(1, ago=timedelta(minutes=15))]
    fake_station.rows = list(rows)
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)
    refs = await _refs(client, entity_id)
    oldest, newest = refs[rows[2]["record_id"]], refs[rows[0]["record_id"]]
    manager = _manager(entry)

    assert manager.diagnostics()["cached_refs"] == 2
    # Both stored by fetches from the fresh listing, then the listing expires and the
    # station goes silent: the newest plays from the history, the evicted oldest cannot.
    assert (await _fetch(client, entity_id, newest))["success"]
    assert (await _fetch(client, entity_id, oldest))["success"]
    _expire_listings(monkeypatch)
    real = Station.async_history_record_by_ref

    async def silent(self: Station, ref: str, **kwargs: Any) -> HistoryRecord:
        raise DeviceTimeoutError("no answer")

    monkeypatch.setattr(Station, "async_history_record_by_ref", silent)
    assert (await _fetch(client, entity_id, newest))["success"]
    assert (await _fetch(client, entity_id, oldest))["error"]["code"] == "unavailable"

    # A lookup by ref remembers the row it found: silent again, it still plays.
    monkeypatch.setattr(Station, "async_history_record_by_ref", real)
    assert (await _fetch(client, entity_id, oldest))["success"]
    monkeypatch.setattr(Station, "async_history_record_by_ref", silent)
    assert (await _fetch(client, entity_id, oldest))["success"]
    await _unload(hass, entry)


@pytest.mark.parametrize("fake_station", [HOMEBASE_2_SN], indirect=True)
@pytest.mark.usefixtures("short_storage")
async def test_a_homebase_2_recording_pages_and_plays_after_its_listing_expired(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Record ids without a day (a HomeBase 2): Show more follows the library's cursor
    across days without repeating a row, and a recording listed earlier is found again
    by its ref with one query once the listing has expired."""
    now = datetime.now().astimezone().replace(microsecond=0)
    midnight = now.replace(hour=0, minute=0, second=0)
    today = midnight + (now - midnight) / 2  # earlier today, whatever the hour
    day_before = midnight - timedelta(hours=12)

    def hb2_row(start: datetime, record_id: int) -> dict[str, Any]:
        return {
            "record_id": record_id,
            "device_sn": SYNTHETIC.camera_sn,
            "start_time": start.strftime(_ROW_TIME),
            "end_time": (start + timedelta(seconds=10)).strftime(_ROW_TIME),
            # A HomeBase 2 names a recording by its start on its own card.
            "storage_path": f"/media/mmcblk0p1/Camera00/{start.strftime('%Y%m%d%H%M%S')}.dat",
            "frame_num": 6,
        }

    fake_station.rows = [
        hb2_row(today.replace(microsecond=0), 9),
        hb2_row(today.replace(microsecond=0) - timedelta(seconds=1), 7),
        hb2_row(day_before - timedelta(minutes=1), 5),
        hb2_row(day_before - timedelta(minutes=2), 4),
    ]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    entity_id = _camera(hass)

    first = await _list(client, entity_id, days=2, limit=3)
    second = await _list(client, entity_id, days=2, limit=3, before=first["next"])

    pages = [[r["record_id"] for r in p["recordings"]] for p in (first, second)]
    assert pages == [[9, 7, 5], [4]]
    assert (first["more"], second["more"], second["next"]) == (True, False, None)

    ref = first["recordings"][2]["ref"]
    _expire_listings(monkeypatch)
    lookups = _count_lookups(monkeypatch)
    fake_station.history_queries.clear()
    reply = await _fetch(client, entity_id, ref)

    assert reply["success"], reply
    assert lookups == [ref]
    assert [path for *_head, path in fake_station.native_recording_requests] == [
        fake_station.rows[2]["storage_path"]
    ]
    assert [q["start_date"] for q in fake_station.history_queries][:1] == [
        (midnight - timedelta(days=1)).strftime("%Y%m%d")
    ]
    (video,) = _videos(hass)
    assert video.name.endswith(f"_{CAMERA_NAME}_event.mp4")
    await _unload(hass, entry)


async def test_a_fetch_stopped_by_an_unload_is_answered(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A download the unload cancels answers ``failed`` instead of leaving the call open."""
    started = asyncio.Event()

    async def hanging(
        self: Station,
        record: HistoryRecord,
        write: ClipWriter,
        *,
        wait: bool = True,
        on_section: SectionCallback | None = None,
    ) -> MediaClip:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError

    monkeypatch.setattr(Station, "async_download_recording", hanging)
    row = _row(8)
    fake_station.rows = [row]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    ref = (await _refs(client, _camera(hass)))[row["record_id"]]
    await client.send_json_auto_id(
        {"type": station_recordings.WS_FETCH, "entity_id": _camera(hass), "ref": ref}
    )
    await asyncio.wait_for(started.wait(), 5)

    await _unload(hass, entry)
    reply = await asyncio.wait_for(client.receive_json(), 5)

    assert reply["error"]["code"] == "failed"
    assert _videos(hass) == []


# ── thumbnails ───────────────────────────────────────────────────────────────


async def test_the_thumbnail_view_serves_the_still_by_its_signed_path_and_caches_it(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_client_no_auth: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``image/jpeg`` off the station's disk once; the path unsigned is 401; an
    obfuscated still and a ref the library did not issue are 404."""
    fake_station.images["/zx/rec1.jpg"] = JPEG
    fake_station.images["/zx/rec2.jpg"] = OBFUSCATED
    fake_station.rows = [
        _row(1, thumb_path="/zx/rec1.jpg"),
        _row(2, thumb_path="/zx/rec2.jpg"),
    ]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    listed = await _list(client, _camera(hass))
    by_id = {r["record_id"]: r["thumb_url"] for r in listed["recordings"]}
    jpeg_url = by_id[fake_station.rows[0]["record_id"]]
    http = await hass_client_no_auth()

    for _ in range(2):
        response = await http.get(jpeg_url)
        assert response.status == 200
        assert response.content_type == "image/jpeg"
        assert await response.read() == JPEG
    assert fake_station.image_requests.count("/zx/rec1.jpg") == 1

    unsigned = jpeg_url.split("?", 1)[0]
    assert (await http.get(unsigned)).status == 401
    assert (await http.get(by_id[fake_station.rows[1]["record_id"]])).status == 404
    garbled = async_sign_path(
        hass,
        station_recordings.THUMB_URL.format(entity_id=_camera(hass), ref="v1.r.garbled"),
        timedelta(minutes=5),
    )
    assert (await http.get(garbled)).status == 404
    await _unload(hass, entry)


# ── event videos: only upcoming recordings ───────────────────────────────────


async def test_event_videos_sync_only_recordings_after_the_option_came_on(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first setup with the option on marks the moment; a recording from before it
    is not synced. A setup with the option off drops the mark; on again marks anew."""
    downloads = _count_downloads(monkeypatch)
    fake_station.rows = [_row(1)]
    entry = await _set_up(hass, seed_warm_cache, {CONF_EVENT_VIDEOS: True})
    before = dt_util.utcnow()
    sync = entry.runtime_data.recordings
    assert sync is not None
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=RECORDING_SYNC_FIRST_DELAY_SECONDS + 1)
    )
    await hass.async_block_till_done()
    await wait_until(lambda: (sync.stats(SYNTHETIC.station_sn) or {}).get("passes") == 1)
    await wait_until(lambda: not sync.busy)
    assert downloads == []
    await _unload(hass, entry)
    first = dt_util.parse_datetime(_store_data(hass_storage, entry)["since"])
    assert first is not None
    assert before - timedelta(minutes=1) < first <= before

    hass.config_entries.async_update_entry(entry, options={CONF_EVENT_VIDEOS: False})
    assert await setup_entry(hass, entry)
    await _unload(hass, entry)
    assert "since" not in _store_data(hass_storage, entry)

    hass.config_entries.async_update_entry(entry, options={CONF_EVENT_VIDEOS: True})
    assert await setup_entry(hass, entry)
    await _unload(hass, entry)
    second = dt_util.parse_datetime(_store_data(hass_storage, entry)["since"])
    assert second is not None
    assert second > first


async def test_a_pass_lists_nothing_before_the_mark(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the mark half an hour back, a recording from an hour ago stays on the
    station and one from ten minutes ago is synced."""
    downloads = _count_downloads(monkeypatch)
    old, new = _row(1, ago=timedelta(hours=1)), _row(2, ago=timedelta(minutes=10))
    fake_station.rows = [new, old]
    seed_warm_cache()
    entry = add_entry(hass, options={CONF_EVENT_VIDEOS: True})
    key = recordings.store_key(entry.entry_id)
    hass_storage[key] = {
        "version": 1,
        "minor_version": 1,
        "key": key,
        "data": {
            "records": {},
            "since": (dt_util.utcnow() - timedelta(minutes=30)).isoformat(),
        },
    }
    assert await setup_entry(hass, entry)
    sync = entry.runtime_data.recordings
    assert sync is not None

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=RECORDING_SYNC_FIRST_DELAY_SECONDS + 1)
    )
    await hass.async_block_till_done()
    await wait_until(lambda: (sync.stats(SYNTHETIC.station_sn) or {}).get("passes") == 1)
    await wait_until(lambda: not sync.busy)

    assert downloads == [new["record_id"]]
    await _unload(hass, entry)


# ── diagnostics ──────────────────────────────────────────────────────────────


async def test_diagnostics_count_the_requests(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Listings and fetches as counts only."""
    # diagnostics registers its view, so it is set up before the websocket client
    # starts the HTTP server and freezes the router.
    assert await async_setup_component(hass, "diagnostics", {})
    row = _row(1)
    fake_station.rows = [row]
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    ref = (await _refs(client, _camera(hass)))[row["record_id"]]
    assert (await _fetch(client, _camera(hass), ref))["success"]

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    counts = data["station_recordings"]
    assert (counts["list_calls"], counts["list_queries"]) == (1, 1)
    assert (counts["fetch_calls"], counts["fetch_downloads"], counts["fetch_failed"]) == (1, 1, 0)
    assert str(row["record_id"]) not in str(data)
    assert ref not in str(data)
    await _unload(hass, entry)


@pytest.mark.parametrize(
    "fields",
    [{"days": 3}, {"days": 3, "limit": 5}, {"day": "today"}],
    ids=["window", "page", "day"],
)
async def test_every_listing_passes_home_assistants_zone(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    fields: dict[str, Any],
) -> None:
    """The whole window, a page and a picked day each hand the library Home Assistant's
    zone object, not another fixed zone that happens to share its date."""
    zones: list[Any] = []
    for name in ("async_list_recordings", "async_list_recordings_page"):
        real = getattr(Station, name)

        async def call(self: Station, *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            zones.append(kwargs.get("zone"))
            return await _real(self, *args, **kwargs)

        monkeypatch.setattr(Station, name, call)
    await hass.config.async_set_time_zone("Etc/GMT-5")
    entry = await _set_up(hass, seed_warm_cache)
    client = await hass_ws_client(hass)
    if fields.get("day") == "today":
        fields = {"day": dt_util.now().date().isoformat()}

    await _list(client, _camera(hass), **fields)

    assert zones == [dt_util.get_default_time_zone()]
    await _unload(hass, entry)
