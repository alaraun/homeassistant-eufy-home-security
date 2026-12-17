"""The pending-invitations repair follows only a read that covers what it lists.

A read in which a login scope failed or was not asked (no session), or one in which a
scope of a listed invitation is refused or suspended, leaves the issue and the last read
as they are; a covering read replaces the list, and one with no invitations withdraws it.
The repair's fix lists whatever a read returned, partial or not.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any, Final

import pytest
from conftest import entity_id_for, set_up_warm
from eufy_home_security import (
    CloudInvite,
    CommunicationError,
    EufySecurity,
    PendingInvites,
    StorageError,
)
from eufy_home_security.cloud.api import EufyCloudApi
from eufy_home_security.testing import FakeCloud
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry

from custom_components.eufy_home_security import errors, runtime
from custom_components.eufy_home_security.const import DOMAIN, REFRESH_DEVICE_LIST_KEY

_HOUSE_INVITE: Final = {
    "id": 7,
    "house_id": "synthetic-house",
    "house_name": "Synthetic Cottage",
    "action_user_nick": "synthetic-owner",
}


def _issue(hass: HomeAssistant, entry: ConfigEntry) -> ir.IssueEntry | None:
    return errors.case_issue(hass, errors.pending_invites_issue_base(entry.entry_id))


async def _press(hass: HomeAssistant, entry: ConfigEntry) -> None:
    button = entity_id_for(hass, "button", entry.entry_id, REFRESH_DEVICE_LIST_KEY)
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: button}, blocking=True)
    await hass.async_block_till_done()


def _fail_scopes(monkeypatch: pytest.MonkeyPatch, scopes: set[str]) -> None:
    """Make the cloud's invitation requests of ``scopes`` fail; the others answer."""
    original = EufyCloudApi.async_list_invites

    async def listing(self: EufyCloudApi, region: str, *, login: bool = True) -> Any:
        if region in scopes:
            raise CommunicationError("synthetic")
        return await original(self, region, login=login)

    monkeypatch.setattr(EufyCloudApi, "async_list_invites", listing)


async def _shown_entry(
    hass: HomeAssistant, fake_cloud: FakeCloud, seed_warm_cache: Callable[..., None]
) -> tuple[MockConfigEntry, ir.IssueEntry]:
    """A warm entry whose press listed one home invitation of the eu scope."""
    entry = await set_up_warm(hass, seed_warm_cache)
    fake_cloud.house_invites = [dict(_HOUSE_INVITE)]
    await _press(hass, entry)
    issue = _issue(hass, entry)
    assert issue is not None
    return entry, issue


async def _unload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_press_read_a_scope_failed_in_keeps_the_issue_and_the_last_read(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The eu scope (where the listed invitation is) fails and us answers with none: the
    issue and the last read stay, rather than reading as "no invitation"."""
    entry, shown = await _shown_entry(hass, fake_cloud, seed_warm_cache)
    last = runtime.last_invites(hass, entry.entry_id)
    _fail_scopes(monkeypatch, {"eu"})
    await _press(hass, entry)

    kept = _issue(hass, entry)
    assert kept is not None
    assert kept.issue_id == shown.issue_id
    assert runtime.last_invites(hass, entry.entry_id) == last
    await _unload(hass, entry)


async def test_a_partial_read_after_a_reload_the_user_started_keeps_the_ignored_issue(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reload drops the last read; its own read misses the eu scope: the ignored
    issue stays, under its id, still ignored."""
    entry, shown = await _shown_entry(hass, fake_cloud, seed_warm_cache)
    ir.async_ignore_issue(hass, DOMAIN, shown.issue_id, True)
    _fail_scopes(monkeypatch, {"eu"})
    runtime.request_invites_at_setup(hass, entry.entry_id)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    kept = _issue(hass, entry)
    assert kept is not None
    assert kept.issue_id == shown.issue_id
    assert kept.dismissed_version is not None
    await _unload(hass, entry)


async def test_a_complete_read_with_no_invitation_withdraws_the_issue(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Every scope answers with none: the issue goes and the last read is empty."""
    entry, _shown = await _shown_entry(hass, fake_cloud, seed_warm_cache)
    fake_cloud.house_invites = []
    await _press(hass, entry)

    assert _issue(hass, entry) is None
    assert runtime.last_invites(hass, entry.entry_id) == []
    await _unload(hass, entry)


async def test_the_fix_lists_the_invitations_of_a_partial_read(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The us scope fails: the fix still offers the eu invitation it read."""
    entry, shown = await _shown_entry(hass, fake_cloud, seed_warm_cache)
    _fail_scopes(monkeypatch, {"us"})
    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    assert manager is not None
    result = await manager.async_init(DOMAIN, data={"issue_id": shown.issue_id})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "accept"
    await _unload(hass, entry)


async def test_the_fix_confirms_when_the_read_raises(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A read that cannot load the cache lists nothing: the fix goes to its confirm step."""
    entry, shown = await _shown_entry(hass, fake_cloud, seed_warm_cache)

    async def failing(self: EufySecurity) -> PendingInvites:
        raise StorageError("synthetic")

    monkeypatch.setattr(EufySecurity, "async_read_pending_invites", failing)
    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    assert manager is not None
    result = await manager.async_init(DOMAIN, data={"issue_id": shown.issue_id})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    await _unload(hass, entry)


# --- the coverage decision, with a stand-in client ---------------------------------------


def _invite(region: str) -> CloudInvite:
    return CloudInvite(kind="house", region=region, invite_id=7, house_id="synthetic-house")


class _Reader:
    """A client whose invitation read returns ``read``, or raises it."""

    def __init__(self, read: PendingInvites | Exception) -> None:
        self.read = read

    async def async_read_pending_invites(self) -> PendingInvites:
        if isinstance(self.read, Exception):
            raise self.read
        return self.read


def _entry(hass: HomeAssistant, unique_id: str = "u") -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="t", unique_id=unique_id)
    entry.add_to_hass(hass)
    return entry


async def _decide(
    hass: HomeAssistant, entry: MockConfigEntry, read: PendingInvites | Exception
) -> list[CloudInvite] | None:
    reader: Any = _Reader(read)
    return await runtime.async_pending_invites(hass, entry.entry_id, reader)


def _read(invites: Iterable[CloudInvite] = (), /, **scopes: tuple[str, ...]) -> PendingInvites:
    return PendingInvites(invites=tuple(invites), **scopes)


@pytest.mark.parametrize(
    "scopes",
    [{"failed": ("us",)}, {"not_asked": ("us",)}, {"failed": ("eu", "us")}],
    ids=["failed", "not-asked", "none-answered"],
)
async def test_a_read_a_scope_is_missing_from_decides_nothing(
    hass: HomeAssistant, scopes: dict[str, tuple[str, ...]]
) -> None:
    entry = _entry(hass)
    answered = tuple(s for s in ("eu", "us") if s not in sum(scopes.values(), ()))
    read = _read([_invite("eu")] if "eu" in answered else [], answered=answered, **scopes)
    assert await _decide(hass, entry, read) is None


async def test_a_read_that_raises_decides_nothing(hass: HomeAssistant) -> None:
    assert await _decide(hass, _entry(hass), StorageError("synthetic")) is None


async def test_a_complete_read_with_no_invitation_is_an_empty_list(hass: HomeAssistant) -> None:
    """Empty, not None: it withdraws the issue."""
    assert await _decide(hass, _entry(hass), _read(answered=("eu", "us"))) == []


@pytest.mark.parametrize("unread", ["refused", "suspended"])
@pytest.mark.parametrize("source", ["issue", "last_read"])
async def test_a_shown_scope_that_is_not_read_keeps_the_list(
    hass: HomeAssistant, unread: str, source: str
) -> None:
    """A complete read in which a scope of a listed invitation is refused or suspended
    cannot re-read it: nothing is decided, whether the issue or the last read lists it."""
    entry = _entry(hass)
    shown = [_invite("eu:DE")]
    if source == "issue":
        errors.sync_pending_invites_issue(hass, entry, shown)
    else:
        runtime.remember_invites(hass, entry.entry_id, shown)
    read = _read(answered=("eu", "us"), **{unread: ("eu:DE",)})
    assert await _decide(hass, entry, read) is None


@pytest.mark.parametrize("unread", ["refused", "suspended"])
async def test_a_scope_that_is_not_read_and_listed_nothing_does_not_hold_the_read(
    hass: HomeAssistant, unread: str
) -> None:
    """The listed invitation is from an answered scope: the complete read replaces it."""
    entry = _entry(hass)
    errors.sync_pending_invites_issue(hass, entry, [_invite("eu")])
    runtime.remember_invites(hass, entry.entry_id, [_invite("us")])
    fresh = [_invite("us")]
    read = _read(fresh, answered=("eu", "us"), **{unread: ("eu:DE",)})
    assert await _decide(hass, entry, read) == fresh


async def test_the_issue_keeps_the_scopes_of_its_invitations(hass: HomeAssistant) -> None:
    """One space-joined, sorted string (issue data takes scalars only)."""
    entry = _entry(hass)
    errors.sync_pending_invites_issue(hass, entry, [_invite("us"), _invite("eu:DE"), _invite("us")])
    issue = _issue(hass, entry)
    assert issue is not None
    assert issue.data == {"entry_id": entry.entry_id, "regions": "eu:DE us"}
    assert runtime.shown_invite_regions(hass, entry.entry_id) == {"eu:DE", "us"}


async def test_the_shown_scopes_join_the_issue_and_the_last_read(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    errors.sync_pending_invites_issue(hass, entry, [_invite("eu")])
    runtime.remember_invites(hass, entry.entry_id, [_invite("us:CA")])
    assert runtime.shown_invite_regions(hass, entry.entry_id) == {"eu", "us:CA"}


@pytest.mark.parametrize("last", [None, []], ids=["never-read", "read-empty"])
@pytest.mark.parametrize("data", [None, {}, {"regions": ""}], ids=["no-data", "no-key", "empty"])
async def test_no_listed_invitation_shows_no_scope(
    hass: HomeAssistant, last: list[CloudInvite] | None, data: dict[str, Any] | None
) -> None:
    """An issue without regions (one restored after a restart has no data) and an empty
    or missing last read show no scope, not an empty-string scope."""
    entry = _entry(hass)
    ir.async_create_issue(
        hass,
        DOMAIN,
        errors.case_issue_id(errors.pending_invites_issue_base(entry.entry_id), ["x"]),
        data=data,
        is_fixable=True,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="pending_invites",
    )
    if last is not None:
        runtime.remember_invites(hass, entry.entry_id, last)
    assert runtime.shown_invite_regions(hass, entry.entry_id) == set()


async def test_another_entrys_issue_shows_no_scope(hass: HomeAssistant) -> None:
    entry, other = _entry(hass), _entry(hass, "v")
    errors.sync_pending_invites_issue(hass, other, [_invite("eu:DE")])
    runtime.remember_invites(hass, other.entry_id, [_invite("us:CA")])
    assert runtime.shown_invite_regions(hass, entry.entry_id) == set()
