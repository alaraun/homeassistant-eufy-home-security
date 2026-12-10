"""Key repairs of a station reached on demand (a battery camera without a HomeBase).

The library reports such a station's key failure as ``ConnectionChanged(connected=False)``
once per outage, and the next handshake that succeeds as ``connected=True``. The router
raises and withdraws the key repairs on those events and leaves availability to the
cached state: the camera sleeps between commands, so neither event marks it unavailable.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

import pytest
from conftest import set_up_warm
from eufy_home_security import (
    CipherKeyMissingError,
    CipherUnavailableError,
    CipherUnusableError,
    ConnectionChanged,
    DisconnectCause,
    EufySecurity,
    EufySecurityError,
    KeyRejectedError,
    UnsupportedConnInitError,
)
from eufy_home_security.p2p.messages import STANDALONE_RECEIPT_LEN
from eufy_home_security.testing import FakeCloud, FakeStation
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from test_standalone import SN, standalone_entry

from custom_components.eufy_home_security.const import CONNECTION_LOSS_GRACE_SECONDS, DOMAIN
from custom_components.eufy_home_security.events import EventRouter

_STRINGS: Final = (
    Path(__file__).parent.parent / "custom_components" / "eufy_home_security" / "strings.json"
)


@pytest.fixture
async def fake_station() -> AsyncIterator[FakeStation]:
    station = FakeStation(
        serial=SN,
        cipher_id=98,
        receipt_len=STANDALONE_RECEIPT_LEN,
        guard_mode=1,
        params={48: {1224: "1", 1101: "61", 1142: "-27", 1131: "1"}, 255: {1216: "Solo"}},
    )
    await station.start()
    yield station
    station.stop()


@pytest.fixture
def fake_cloud(fake_station: FakeStation) -> FakeCloud:
    return FakeCloud(
        devices=[standalone_entry()],
        owner_ids={SN: fake_station.account_id},
        cipher_keys={SN: fake_station.ecc_private_key_hex},
    )


# (cause, the event's error, the station's last error, the repair raised)
_FAILURES: list[tuple[DisconnectCause, EufySecurityError | None, EufySecurityError | None, str]] = [
    (DisconnectCause.KEY_REJECTED, KeyRejectedError("x"), None, "key_rejected"),
    (
        DisconnectCause.KEY_UNUSABLE,
        CipherUnusableError("x", cipher_id=70, reason="rsa_unparsable"),
        None,
        "key_unusable",
    ),
    (
        DisconnectCause.CREDENTIALS_UNAVAILABLE,
        None,
        CipherUnavailableError(
            "no key", cipher_id=70, owner_source="member.admin_user_id", retry_after=3600.0
        ),
        "cipher_unavailable",
    ),
    (
        DisconnectCause.CREDENTIALS_UNAVAILABLE,
        None,
        CipherKeyMissingError("no key in the record", cipher_id=70, retry_after=3600.0),
        "cipher_key_missing",
    ),
    (
        DisconnectCause.UNSUPPORTED,
        UnsupportedConnInitError("3 bytes", length=3, version=1, encryption=0),
        None,
        "connection_unsupported",
    ),
]


def _key_issues(hass: HomeAssistant, entry: MockConfigEntry) -> set[str]:
    """The translation keys of the entry's raised key repairs."""
    return {
        issue.translation_key or ""
        for (domain, issue_id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN and f"_{entry.entry_id}_" in issue_id and issue.active
    } & {failure[3] for failure in _FAILURES}


def _states(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str]:
    """Every entity of ``entry`` with its state."""
    states = {}
    for row in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        if (state := hass.states.get(row.entity_id)) is not None:
            states[row.entity_id] = state.state
    return states


@pytest.mark.parametrize(
    ("cause", "error", "last_error", "issue"), _FAILURES, ids=[f[3] for f in _FAILURES]
)
async def test_an_on_demand_key_failure_raises_its_repair_and_keeps_availability(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    cause: DisconnectCause,
    error: EufySecurityError | None,
    last_error: EufySecurityError | None,
    issue: str,
) -> None:
    """The failure raises the repair, a recovering handshake withdraws it, and neither
    marks the camera or its coordinator unavailable, also past the held-station grace."""
    entry = await set_up_warm(hass, seed_warm_cache)
    coordinator = entry.runtime_data.coordinators[SN]
    station = coordinator.station
    assert station.connects_on_demand
    assert coordinator.last_update_success
    before = _states(hass, entry)
    assert before
    if last_error is not None:
        monkeypatch.setattr(type(station), "last_error", property(lambda _self: last_error))
    router = entry.runtime_data.router

    router.handle(ConnectionChanged(station_sn=SN, connected=False, cause=cause, error=error))
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=CONNECTION_LOSS_GRACE_SECONDS + 1)
    )
    await hass.async_block_till_done()

    assert _key_issues(hass, entry) == {issue}
    assert coordinator.last_update_success
    assert _states(hass, entry) == before

    router.handle(ConnectionChanged(station_sn=SN, connected=True))
    await hass.async_block_till_done()

    assert _key_issues(hass, entry) == set()
    assert coordinator.last_update_success
    assert _states(hass, entry) == before

    monkeypatch.undo()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_an_on_demand_key_failure_inside_setup_raises_its_repair(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Before setup hands availability to the router (a key failure during the first
    read), the repair is raised all the same and the coordinator is left alone."""
    monkeypatch.setattr(EventRouter, "async_follow_availability", lambda _self: None)
    entry = await set_up_warm(hass, seed_warm_cache)
    coordinator = entry.runtime_data.coordinators[SN]
    assert coordinator.station.connects_on_demand

    entry.runtime_data.router.handle(
        ConnectionChanged(
            station_sn=SN,
            connected=False,
            cause=DisconnectCause.KEY_REJECTED,
            error=KeyRejectedError("x"),
        )
    )
    await hass.async_block_till_done()

    assert _key_issues(hass, entry) == {"key_rejected"}
    assert coordinator.last_update_success

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _texts(node: Any) -> list[str]:
    """Every string under ``node``."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [text for value in node.values() for text in _texts(value)]
    return []


@pytest.mark.parametrize("issue", [f[3] for f in _FAILURES])
def test_a_key_repair_reads_true_for_a_camera_reached_on_demand(issue: str) -> None:
    """Each key repair says Home Assistant cannot connect, never that the entities are
    unavailable (a camera reached on demand keeps them on its cached state), and names
    the device, not a station."""
    texts = _texts(json.loads(_STRINGS.read_text(encoding="utf-8"))["issues"][issue])
    assert any("cannot connect to it" in text for text in texts)
    for text in texts:
        assert "unavailable" not in text
        assert "station" not in text.replace("{station}", "")
