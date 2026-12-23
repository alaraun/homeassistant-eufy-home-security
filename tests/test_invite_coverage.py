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
    NoCachedSessionError,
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
    result = await manager.async_init(DOMAIN, context={"issue_id": shown.issue_id})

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
    result = await manager.async_init(DOMAIN, context={"issue_id": shown.issue_id})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    await _unload(hass, entry)


def _house(region: str, number: int) -> CloudInvite:
    """A synthetic home invitation of ``region``."""
    return CloudInvite(
        kind="house",
        region=region,
        invite_id=number,
        house_id=f"synthetic-house-{region}-{number}",
        house_name=f"Synthetic Home {number}",
        inviter="synthetic-owner",
    )


def _answer(monkeypatch: pytest.MonkeyPatch, scopes: dict[str, list[CloudInvite] | None]) -> None:
    """Each scope's invitation request returns its list, or fails for None."""

    async def listing(self: EufyCloudApi, region: str, *, login: bool = True) -> Any:
        listed = scopes.get(region, [])
        if listed is None:
            raise CommunicationError("synthetic")
        return list(listed)

    monkeypatch.setattr(EufyCloudApi, "async_list_invites", listing)


@pytest.fixture
def discover_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The keyword arguments of every ``EufySecurity.async_discover`` call, in order."""
    calls: list[dict[str, Any]] = []
    original = EufySecurity.async_discover

    async def recording(self: EufySecurity, **kwargs: Any) -> Any:
        calls.append(kwargs)
        return await original(self, **kwargs)

    monkeypatch.setattr(EufySecurity, "async_discover", recording)
    return calls


def _homes(hass: HomeAssistant, entry: ConfigEntry) -> str:
    issue = _issue(hass, entry)
    assert issue is not None
    assert issue.translation_placeholders is not None
    return issue.translation_placeholders["invites"]


async def test_a_partial_read_after_a_reload_the_user_started_keeps_the_shown_repair(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not ignored, so the unload deletes the issue; the reload's read misses the eu
    scope of the shown invitation: it shows again under the same id."""
    entry = await set_up_warm(hass, seed_warm_cache)
    _answer(monkeypatch, {"eu": [_house("eu", 1)]})
    await _press(hass, entry)
    shown = _issue(hass, entry)
    assert shown is not None
    _answer(monkeypatch, {"eu": None})
    runtime.request_invites_at_setup(hass, entry.entry_id)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    kept = _issue(hass, entry)
    assert kept is not None
    assert kept.issue_id == shown.issue_id
    assert [i.region for i in runtime.last_invites(hass, entry.entry_id) or []] == ["eu"]
    await _unload(hass, entry)


async def test_a_partial_read_shows_what_it_found_when_nothing_is_shown(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No issue and no last read: the eu invitation of a read the us scope failed in
    shows, and is the last read."""
    entry = await set_up_warm(hass, seed_warm_cache)
    assert runtime.last_invites(hass, entry.entry_id) is None
    _answer(monkeypatch, {"eu": [_house("eu", 1)], "us": None})
    await _press(hass, entry)

    assert _homes(hass, entry) == "“Synthetic Home 1” from synthetic-owner"
    assert [i.region for i in runtime.last_invites(hass, entry.entry_id) or []] == ["eu"]
    await _unload(hass, entry)


async def test_a_partial_read_adds_and_keeps_the_scopes_it_did_not_answer(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shown: one eu and one us invitation. The eu scope fails and us answers with a new
    one only: the eu invitation stays beside the new us one; the us one gone is gone."""
    entry = await set_up_warm(hass, seed_warm_cache)
    _answer(monkeypatch, {"eu": [_house("eu", 1)], "us": [_house("us", 2)]})
    await _press(hass, entry)
    _answer(monkeypatch, {"eu": None, "us": [_house("us", 3)]})
    await _press(hass, entry)

    assert set(_homes(hass, entry).split("; ")) == {
        "“Synthetic Home 1” from synthetic-owner",
        "“Synthetic Home 3” from synthetic-owner",
    }
    await _unload(hass, entry)


async def test_a_partial_read_that_finds_nothing_new_keeps_the_ignored_repair(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    _answer(monkeypatch, {"eu": [_house("eu", 1)], "us": [_house("us", 2)]})
    await _press(hass, entry)
    shown = _issue(hass, entry)
    assert shown is not None
    ir.async_ignore_issue(hass, DOMAIN, shown.issue_id, True)
    _answer(monkeypatch, {"eu": None, "us": [_house("us", 2)]})
    await _press(hass, entry)

    kept = _issue(hass, entry)
    assert kept is not None
    assert kept.issue_id == shown.issue_id
    assert kept.dismissed_version is not None
    await _unload(hass, entry)


def _unread(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """Make the us scope refused or suspended (no session, and no login or device list
    asks it), or not asked (no session; the device list still asks it)."""
    sessions = EufyCloudApi.regions_with_session
    listed = EufyCloudApi.regions_to_list
    refused = EufyCloudApi.refused_regions

    def without_us(scopes: list[str]) -> list[str]:
        return [scope for scope in scopes if scope != "us"]

    monkeypatch.setattr(
        EufyCloudApi, "regions_with_session", lambda self: without_us(sessions(self))
    )
    if how == "not_asked":
        monkeypatch.setattr(
            EufyCloudApi,
            "regions_to_list",
            lambda self, *, rescan=False: [*without_us(listed(self, rescan=rescan)), "us"],
        )
        return
    monkeypatch.setattr(
        EufyCloudApi,
        "regions_to_list",
        lambda self, *, rescan=False: without_us(listed(self, rescan=rescan)),
    )
    if how == "refused":
        monkeypatch.setattr(
            EufyCloudApi, "refused_regions", lambda self: [*without_us(refused(self)), "us"]
        )


@pytest.mark.parametrize("how", ["refused", "suspended"])
@pytest.mark.parametrize("when", ["press", "reload"])
async def test_a_listed_invitation_whose_scope_is_not_read_stays(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    when: str,
) -> None:
    """Every other scope answers with none: the read is complete, but it cannot see the
    us invitation, so the repair stays under its id (on a press and at a reload the
    user started)."""
    entry = await set_up_warm(hass, seed_warm_cache)
    _answer(monkeypatch, {"us": [_house("us", 1)]})
    await _press(hass, entry)
    shown = _issue(hass, entry)
    assert shown is not None
    _answer(monkeypatch, {})
    _unread(monkeypatch, how)
    if when == "press":
        await _press(hass, entry)
    else:
        runtime.request_invites_at_setup(hass, entry.entry_id)
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    read = await entry.runtime_data.eufy.async_read_pending_invites()
    assert (read.complete, getattr(read, how)) == (True, ("us",))

    kept = _issue(hass, entry)
    assert kept is not None
    assert kept.issue_id == shown.issue_id
    await _unload(hass, entry)


async def _fix(hass: HomeAssistant, issue_id: str) -> tuple[Any, dict[str, Any]]:
    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    assert manager is not None
    result = await manager.async_init(DOMAIN, context={"issue_id": issue_id})
    return manager, dict(result)


async def test_an_invitation_accepted_in_the_fix_is_not_kept_by_a_partial_reload_read(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reload after the accept reads with the eu scope failing: the accepted eu
    invitation is not named again."""
    entry, shown = await _shown_entry(hass, fake_cloud, seed_warm_cache)
    manager, result = await _fix(hass, shown.issue_id)
    assert result["step_id"] == "accept"
    _fail_scopes(monkeypatch, {"eu"})
    result = dict(await manager.async_configure(result["flow_id"], {}))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert _issue(hass, entry) is None
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (CommunicationError("synthetic"), "accept_failed"),
        (NoCachedSessionError(), "session_lapsed"),
    ],
    ids=["accept-failed", "session-lapsed"],
)
async def test_an_invitation_whose_accept_failed_stays_in_the_last_read(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    reason: str,
) -> None:
    """The accept raises: the invitation is still open, so it stays listed, also over the
    reload a lapsed session starts when that reload's read misses its eu scope."""
    entry, shown = await _shown_entry(hass, fake_cloud, seed_warm_cache)
    listed = runtime.last_invites(hass, entry.entry_id)
    assert listed

    async def refusing(self: EufySecurity, invite: CloudInvite, *, code: str | None = None) -> None:
        raise error

    monkeypatch.setattr(EufySecurity, "async_accept_invite", refusing)
    manager, result = await _fix(hass, shown.issue_id)
    _fail_scopes(monkeypatch, {"eu"})
    result = dict(await manager.async_configure(result["flow_id"], {}))
    await hass.async_block_till_done()

    assert result["reason"] == reason
    assert runtime.last_invites(hass, entry.entry_id) == listed
    kept = _issue(hass, entry)
    assert kept is not None
    assert kept.issue_id == shown.issue_id
    await _unload(hass, entry)


async def test_the_fix_read_is_the_last_read_for_its_reload(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Accepted in the eufy app: the fix's complete read finds none; the reload's read,
    with the eu scope failing, does not name the accepted one again."""
    entry, shown = await _shown_entry(hass, fake_cloud, seed_warm_cache)
    fake_cloud.house_invites = []
    manager, result = await _fix(hass, shown.issue_id)
    assert result["step_id"] == "confirm"
    assert runtime.last_invites(hass, entry.entry_id) == []
    _fail_scopes(monkeypatch, {"eu"})
    result = dict(await manager.async_configure(result["flow_id"], {}))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    assert _issue(hass, entry) is None
    await _unload(hass, entry)


async def test_the_fix_on_a_partial_read_that_found_nothing_keeps_the_repair(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The eu scope of the listed invitation fails and us answers with none: the fix
    says not every region answered rather than that none is open; the repair stays."""
    entry, shown = await _shown_entry(hass, fake_cloud, seed_warm_cache)
    _fail_scopes(monkeypatch, {"eu"})
    clients = len(built_clients)
    _manager, result = await _fix(hass, shown.issue_id)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invites_partly_read"
    assert set(result["description_placeholders"]) == {"account"}
    assert len(built_clients) == clients, "a failed request needs no sign-in: no reload"
    kept = _issue(hass, entry)
    assert kept is not None
    assert kept.issue_id == shown.issue_id
    await _unload(hass, entry)


@pytest.mark.parametrize("how", ["suspended", "refused"])
async def test_the_fix_does_not_sign_in_for_an_unread_scope_it_lists_nothing_of(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    """The listed invitation's eu scope fails and us is suspended or refused: only the
    failed request keeps the repair, so the fix asks to try again later and does not
    reload."""
    entry, shown = await _shown_entry(hass, fake_cloud, seed_warm_cache)
    _fail_scopes(monkeypatch, {"eu"})
    _unread(monkeypatch, how)
    clients = len(built_clients)
    _manager, result = await _fix(hass, shown.issue_id)
    await hass.async_block_till_done()

    assert result["reason"] == "invites_partly_read"
    assert len(built_clients) == clients
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("how", "reload"), [("refused", False), ("suspended", True), ("not_asked", True)]
)
async def test_the_fix_with_the_listed_scope_unread_keeps_the_repair(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    discover_calls: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    reload: bool,
) -> None:
    """A read that cannot ask the us scope of the listed invitation finds none: the fix
    does not say none is open, and the repair stays. A scope without a session that a
    sign-in can ask again (not asked, suspended) is signed in to by one reload with every
    scope asked; a refused one is not."""
    entry = await set_up_warm(hass, seed_warm_cache)
    _answer(monkeypatch, {"us": [_house("us", 1)]})
    await _press(hass, entry)
    shown = _issue(hass, entry)
    assert shown is not None
    _answer(monkeypatch, {})
    _unread(monkeypatch, how)
    read = await entry.runtime_data.eufy.async_read_pending_invites()
    assert getattr(read, how) == ("us",)
    clients = len(built_clients)
    discover_calls.clear()
    _manager, result = await _fix(hass, shown.issue_id)
    await hass.async_block_till_done()

    assert result["reason"] == (
        "invites_partly_read_reload" if reload else "invites_partly_read_refused"
    )
    assert set(result["description_placeholders"]) == {"account"}
    assert len(built_clients) == clients + reload
    if reload:
        assert discover_calls[0] == {"rescan_regions": True}
    kept = _issue(hass, entry)
    assert kept is not None
    assert kept.issue_id == shown.issue_id
    await _unload(hass, entry)


@pytest.mark.parametrize("found", [True, False], ids=["found", "none-left"])
async def test_the_fix_on_a_partial_read_that_misses_no_listed_scope(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    found: bool,
) -> None:
    """The us scope fails, eu (the listed invitation's) answers: with the invitation the
    fix offers it, without it no listed invitation is left and the fix finds none open."""
    entry, shown = await _shown_entry(hass, fake_cloud, seed_warm_cache)
    if not found:
        fake_cloud.house_invites = []
    _fail_scopes(monkeypatch, {"us"})
    _manager, result = await _fix(hass, shown.issue_id)

    assert result["step_id"] == ("accept" if found else "confirm")
    await _unload(hass, entry)


async def test_a_press_drops_a_lone_invitation_its_own_scope_answered_without(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The repair names one eu invitation; eu answers with none and us fails: the
    repair is withdrawn, and the fix then finds none open rather than saying not every
    region answered."""
    entry = await set_up_warm(hass, seed_warm_cache)
    _answer(monkeypatch, {"eu": [_house("eu", 1)]})
    await _press(hass, entry)
    shown = _issue(hass, entry)
    assert shown is not None
    _answer(monkeypatch, {"us": None})
    _manager, result = await _fix(hass, shown.issue_id)
    assert result["step_id"] == "confirm"
    assert runtime.last_invites(hass, entry.entry_id) == []

    runtime.remember_invites(hass, entry.entry_id, [_house("eu", 1)])
    await _press(hass, entry)
    assert _issue(hass, entry) is None
    assert runtime.last_invites(hass, entry.entry_id) == []
    await _unload(hass, entry)


async def test_the_fix_keeps_an_ignored_repair_whose_invitations_are_not_held(
    hass: HomeAssistant,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ignored us repair outlives a reload whose read could not be made, so only its
    id is known; us fails: the fix says not every region answered and records no last
    read, so a press that still misses us keeps the repair."""
    entry = await set_up_warm(hass, seed_warm_cache)
    _answer(monkeypatch, {"us": [_house("us", 1)]})
    await _press(hass, entry)
    shown = _issue(hass, entry)
    assert shown is not None
    ir.async_ignore_issue(hass, DOMAIN, shown.issue_id, True)
    reading = EufySecurity.async_read_pending_invites

    async def failing(self: EufySecurity) -> PendingInvites:
        raise StorageError("synthetic")

    monkeypatch.setattr(EufySecurity, "async_read_pending_invites", failing)
    runtime.request_invites_at_setup(hass, entry.entry_id)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    monkeypatch.setattr(EufySecurity, "async_read_pending_invites", reading)
    assert runtime.last_invites(hass, entry.entry_id) is None
    _answer(monkeypatch, {"us": None})

    _manager, result = await _fix(hass, shown.issue_id)
    assert result["reason"] == "invites_partly_read"
    assert runtime.last_invites(hass, entry.entry_id) is None
    await _press(hass, entry)
    kept = _issue(hass, entry)
    assert kept is not None
    assert kept.issue_id == shown.issue_id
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


def _reader(read: PendingInvites | Exception) -> Any:
    """:class:`_Reader`, typed to stand in for the client."""
    return _Reader(read)


def _entry(hass: HomeAssistant, unique_id: str = "u") -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="t", unique_id=unique_id)
    entry.add_to_hass(hass)
    return entry


async def _decide(
    hass: HomeAssistant, entry: MockConfigEntry, read: PendingInvites | Exception
) -> list[CloudInvite] | None:
    return await runtime.async_pending_invites(hass, entry.entry_id, _reader(read))


def _read(invites: Iterable[CloudInvite] = (), /, **scopes: tuple[str, ...]) -> PendingInvites:
    return PendingInvites(invites=tuple(invites), **scopes)


_PARTIAL: Final = [{"failed": ("us",)}, {"not_asked": ("us",)}]


@pytest.mark.parametrize("scopes", _PARTIAL, ids=["failed", "not-asked"])
async def test_a_partial_read_with_nothing_listed_shows_what_it_read(
    hass: HomeAssistant, scopes: dict[str, tuple[str, ...]]
) -> None:
    found = [_invite("eu")]
    read = _read(found, answered=("eu",), **scopes)
    assert await _decide(hass, _entry(hass), read) == found


@pytest.mark.parametrize(
    ("scopes", "kept"),
    [(_PARTIAL[0], False), (_PARTIAL[1], False), ({"failed": ("eu", "us")}, True)],
    ids=["failed", "not-asked", "none-answered"],
)
async def test_a_lone_listed_invitation_goes_when_its_own_scope_answers_without_it(
    hass: HomeAssistant, scopes: dict[str, tuple[str, ...]], kept: bool
) -> None:
    """The listed eu invitation goes with an eu answer, also when nothing is left (an
    empty list withdraws the issue); with no eu answer it stays listed."""
    entry = _entry(hass)
    shown = [_invite("eu")]
    runtime.remember_invites(hass, entry.entry_id, shown)
    answered = tuple(s for s in ("eu", "us") if s not in sum(scopes.values(), ()))
    read = _read(answered=answered, **scopes)
    assert await _decide(hass, entry, read) == (shown if kept else [])


async def test_two_listed_invitations_go_when_their_scopes_answer_without_them(
    hass: HomeAssistant,
) -> None:
    """Another scope fails; no listed invitation sits in it: the list empties."""
    entry = _entry(hass)
    runtime.remember_invites(hass, entry.entry_id, [_invite("eu"), _invite("us")])
    read = _read(answered=("eu", "us"), failed=("eu:DE",))
    assert await _decide(hass, entry, read) == []


async def test_a_partial_read_with_nothing_listed_and_nothing_found_is_empty(
    hass: HomeAssistant,
) -> None:
    """No issue and no last read: nothing to keep, and the last read becomes empty."""
    read = _read(answered=("eu",), failed=("us",))
    assert await _decide(hass, _entry(hass), read) == []


async def test_a_partial_read_keeps_only_the_listed_invitations_of_unanswered_scopes(
    hass: HomeAssistant,
) -> None:
    entry = _entry(hass)
    gone, kept = _invite("eu"), _invite("us")
    runtime.remember_invites(hass, entry.entry_id, [gone, kept])
    found = _invite("eu:DE")
    read = _read([found], answered=("eu", "eu:DE"), failed=("us",))
    assert await _decide(hass, entry, read) == [found, kept]


async def test_a_partial_read_decides_nothing_for_an_issue_whose_invitations_are_unknown(
    hass: HomeAssistant,
) -> None:
    """The issue lists a us invitation the entry no longer holds (after a restart) and
    us failed: the eu invitation read cannot replace it."""
    entry = _entry(hass)
    errors.sync_pending_invites_issue(hass, entry, [_invite("us")])
    read = _read([_invite("eu")], answered=("eu",), failed=("us",))
    assert await _decide(hass, entry, read) is None


async def test_an_issue_whose_scopes_answered_does_not_hold_a_partial_read(
    hass: HomeAssistant,
) -> None:
    entry = _entry(hass)
    errors.sync_pending_invites_issue(hass, entry, [_invite("eu")])
    found = [_invite("eu")]
    read = _read(found, answered=("eu",), failed=("us",))
    assert await _decide(hass, entry, read) == found


async def test_a_requested_read_that_fails_uses_up_the_set_aside_list(
    hass: HomeAssistant,
) -> None:
    """The requested read cannot be made: nothing is shown, and a later read finds no
    list set aside to keep."""
    entry = _entry(hass)
    runtime.remember_invites(hass, entry.entry_id, [_invite("us")])
    runtime.request_invites_at_setup(hass, entry.entry_id)
    failed = _reader(StorageError("synthetic"))
    assert await runtime.async_read_invites(hass, entry.entry_id, failed) is None
    assert runtime.shown_invite_regions(hass, entry.entry_id) == set()
    read = _read([_invite("eu")], answered=("eu",), failed=("us",))
    assert await _decide(hass, entry, read) == [_invite("eu")]


@pytest.mark.parametrize("reread", [True, False], ids=["read", "not-read-yet"])
async def test_a_requested_read_keeps_the_set_aside_list_until_it_reads(
    hass: HomeAssistant, reread: bool
) -> None:
    """The request clears the last read but sets it aside for the read it asks for; that
    read uses it up."""
    entry = _entry(hass)
    shown = [_invite("us")]
    runtime.remember_invites(hass, entry.entry_id, shown)
    runtime.request_invites_at_setup(hass, entry.entry_id)
    runtime.request_invites_at_setup(hass, entry.entry_id)
    assert runtime.last_invites(hass, entry.entry_id) is None
    assert runtime.shown_invite_regions(hass, entry.entry_id) == {"us"}
    if reread:
        read = _read(answered=("eu",), failed=("us",))
        assert await runtime.async_read_invites(hass, entry.entry_id, _reader(read)) == shown
        assert runtime.last_invites(hass, entry.entry_id) == shown
        runtime.remember_invites(hass, entry.entry_id, [])
        runtime.request_invites_at_setup(hass, entry.entry_id)
        empty = _read(answered=("eu",), failed=("us",))
        assert await runtime.async_read_invites(hass, entry.entry_id, _reader(empty)) == []
        assert runtime.shown_invite_regions(hass, entry.entry_id) == set()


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
    assert await _decide(hass, entry, read) == (None if source == "issue" else shown)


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


async def test_the_issue_id_carries_the_scopes_of_its_invitations(hass: HomeAssistant) -> None:
    """Sorted, ``-``-joined, between the base and the digest; nothing else is added."""
    entry = _entry(hass)
    invites = [_invite("us"), _invite("eu:DE"), _invite("us")]
    errors.sync_pending_invites_issue(hass, entry, invites)
    issue = _issue(hass, entry)
    assert issue is not None
    base = errors.pending_invites_issue_base(entry.entry_id)
    assert issue.issue_id.startswith(f"{base}_eu:DE-us_")
    assert len(issue.issue_id) == len(f"{base}_eu:DE-us_") + 8
    assert issue.data == {"entry_id": entry.entry_id}
    assert runtime.shown_invite_regions(hass, entry.entry_id) == {"eu:DE", "us"}


async def test_the_issue_scopes_outlive_a_restart(hass: HomeAssistant) -> None:
    """An ignored issue comes back from storage without its data: its id still names
    the us scope, so a read the us scope failed in cannot replace it."""
    entry = _entry(hass)
    errors.sync_pending_invites_issue(hass, entry, [_invite("us")])
    shown = _issue(hass, entry)
    assert shown is not None
    ir.async_ignore_issue(hass, DOMAIN, shown.issue_id, True)
    registry = ir.async_get(hass)
    await registry._store.async_save(registry._data_to_save())
    await ir.async_load(hass)

    restored = _issue(hass, entry)
    assert restored is not None
    assert restored.data is None
    assert runtime.shown_invite_regions(hass, entry.entry_id) == {"us"}
    read = _read([_invite("eu")], answered=("eu",), failed=("us",))
    assert await _decide(hass, entry, read) is None


async def test_the_shown_scopes_join_the_issue_and_the_last_read(hass: HomeAssistant) -> None:
    entry = _entry(hass)
    errors.sync_pending_invites_issue(hass, entry, [_invite("eu")])
    runtime.remember_invites(hass, entry.entry_id, [_invite("us:CA")])
    assert runtime.shown_invite_regions(hass, entry.entry_id) == {"eu", "us:CA"}


@pytest.mark.parametrize("last", [None, []], ids=["never-read", "read-empty"])
@pytest.mark.parametrize("scopes", ["", "_"], ids=["earlier-id", "empty-scopes"])
async def test_no_listed_invitation_shows_no_scope(
    hass: HomeAssistant, last: list[CloudInvite] | None, scopes: str
) -> None:
    """An issue id without scopes (an earlier version's) and an empty or missing last
    read show no scope, not an empty-string scope."""
    entry = _entry(hass)
    base = errors.pending_invites_issue_base(entry.entry_id) + scopes
    ir.async_create_issue(
        hass,
        DOMAIN,
        errors.case_issue_id(base, ["x"]),
        data={"entry_id": entry.entry_id},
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
