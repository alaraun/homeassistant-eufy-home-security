"""The suite's own setup in ``conftest.py``: asyncio debug mode and the library's waits."""

from __future__ import annotations

import ast
import asyncio
import importlib
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from conftest import SYNTHETIC, add_motion_sensor, set_up_warm
from eufy_home_security import EufySecurity
from eufy_home_security.p2p import session as session_module
from eufy_home_security.testing import FakeCloud, FakeStation
from eufy_home_security.testing.timeouts import SHORT_TIMEOUTS
from homeassistant.core import HomeAssistant

# Read at import, before any fixture shortens them.
_REAL_WAITS = {
    name: getattr(importlib.import_module(f"eufy_home_security.{module}"), name)
    for name, (module, _short) in SHORT_TIMEOUTS.items()
}


def _waits() -> dict[str, Any]:
    return {
        name: getattr(importlib.import_module(f"eufy_home_security.{module}"), name)
        for name, (module, _short) in SHORT_TIMEOUTS.items()
    }


async def test_a_loop_call_from_another_thread_still_raises() -> None:
    """Debug mode's thread check is on."""
    loop = asyncio.get_running_loop()
    with pytest.raises(RuntimeError, match="Non-thread-safe"):
        await asyncio.to_thread(loop.call_soon, print)


async def test_futures_record_no_creation_stack() -> None:
    """The costly half of debug mode is off."""
    future = asyncio.get_running_loop().create_future()
    assert not getattr(future, "_source_traceback", None)


async def test_a_response_dropped_unread_is_still_reported() -> None:
    """aiohttp reports it only while the loop says it is in debug mode; the ``hass``
    fixture turns the report into a failure."""

    async def unfinished(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse()
        await response.prepare(request)
        await release.wait()
        return response

    release = asyncio.Event()
    reported: list[str] = []
    asyncio.get_running_loop().set_exception_handler(
        lambda _loop, context: reported.append(context["message"])
    )
    app = web.Application()
    app.router.add_get("/", unfinished)
    async with TestServer(app) as server, ClientSession() as session:
        response = await session.get(server.make_url("/"))
        with pytest.warns(ResourceWarning, match="Unclosed response"):
            response.__del__()  # as the garbage collector calls it
        response.close()
        release.set()
    assert reported == ["Unclosed response"]


def test_the_library_runs_with_its_short_test_waits() -> None:
    assert _waits() == {name: short for name, (_module, short) in SHORT_TIMEOUTS.items()}


@pytest.mark.real_library_waits
def test_the_marker_keeps_the_librarys_real_waits() -> None:
    assert _waits() == _REAL_WAITS


@pytest.mark.real_library_waits
def test_the_real_parameter_settle_is_the_shortest_wait_of_a_read() -> None:
    """``short_param_settle`` shortens it for whole files; the real one ends before a read
    is sent again, and so before the read gives up."""
    assert (
        0
        < session_module.PARAM_SETTLE
        < session_module.PARAM_QUERY_RESEND_AFTER
        < session_module.PARAM_QUERY_TIMEOUT
    )


async def test_a_read_waits_the_settle_out_for_a_device_without_a_block(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    request: pytest.FixtureRequest,
) -> None:
    """A paired sensor the station reports nothing about holds a read for the library's
    real settle, and with ``short_param_settle`` for a small part of it."""
    real = session_module.PARAM_SETTLE
    add_motion_sensor(fake_station, fake_cloud)
    del fake_station.params[1]
    request.getfixturevalue("short_param_settle")
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station

    async def read() -> float:
        start = time.monotonic()
        await station.async_update()
        return time.monotonic() - start

    short = min([await read() for _ in range(3)])
    assert session_module.PARAM_SETTLE <= short < real / 2
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(session_module, "PARAM_SETTLE", real)
        assert await read() >= real

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _unmarked_wait_readers(source: str) -> list[str]:
    """Tests that read a shortened wait off its module, themselves or through a helper of
    the file, without ``real_library_waits``."""
    waits = set(SHORT_TIMEOUTS)
    functions = {
        node.name: node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    uses: dict[str, set[str]] = {}
    readers: set[str] = set()
    for name, node in functions.items():
        nodes = [n for statement in node.body for n in ast.walk(statement)]
        attributes = [n for n in nodes if isinstance(n, ast.Attribute)]
        uses[name] = {n.id for n in nodes if isinstance(n, ast.Name)} | {
            n.attr for n in attributes if ast.unparse(n.value) == "self"
        }
        if any(n.attr in waits for n in attributes):
            readers.add(name)
    while more := {name for name in functions if uses[name] & readers} - readers:
        readers |= more

    return [
        name
        for name, node in functions.items()
        if name.startswith("test_")
        and name in readers
        and not any("real_library_waits" in ast.unparse(d) for d in node.decorator_list)
    ]


def test_a_test_that_reads_a_library_wait_runs_with_the_real_one() -> None:
    """Against the short values, "the cap covers the library's waits" always holds."""
    unmarked = {
        path.name: names
        for path in sorted(Path(__file__).parent.glob("test_*.py"))
        if path != Path(__file__) and (names := _unmarked_wait_readers(path.read_text()))
    }
    assert not unmarked, f"mark with @pytest.mark.real_library_waits: {unmarked}"

    source = (
        "def _bound():\n    return session_module.REQUEST_TIMEOUT\n"
        "def test_direct():\n    assert session_module.STORAGE_TIMEOUT\n"
        "def test_through_a_helper():\n    assert _bound()\n"
        "@pytest.mark.real_library_waits\ndef test_marked():\n    assert _bound()\n"
        "class TestX:\n"
        "    def _own(self):\n        return _bound()\n"
        "    def test_through_a_method(self):\n        assert self._own()\n"
        "def test_other():\n    assert session_module.PARAM_SETTLE\n"
    )
    assert _unmarked_wait_readers(source) == [
        "test_direct",
        "test_through_a_helper",
        "test_through_a_method",
    ]
