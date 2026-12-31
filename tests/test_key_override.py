"""The key override: offered in the "rejects its key" repair, removed in the options.

Every test runs the real library on ``eufy_home_security.testing``:
``FakeCloud.misfile_key`` files the station's own key under another cipher id, so the
station rejects the key eufy serves for the id it names until the user agrees to the
override. The repairs and options flows run through Home Assistant's own managers.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

import pytest
from conftest import add_entry, configure_options, setup_entry, wait_until
from eufy_home_security import (
    ConnectionChanged,
    DisconnectCause,
    EufySecurity,
    KeyOverride,
    KeyOverrideError,
    KeyOverrideRefusal,
    KeyRejectedCause,
    KeyRejectedError,
    RateLimitedError,
    SessionCache,
    StorageError,
    redact_serial,
)
from eufy_home_security.testing import SYNTHETIC, FakeCloud, FakeStation
from homeassistant.components.repairs import RepairsFlowManager, repairs_flow_manager
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import storage
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.eufy_home_security import errors, repairs, runtime
from custom_components.eufy_home_security.const import (
    DOMAIN,
    ISSUE_KEY_REJECTED,
    OPTIONS_ERROR_INVALID_STATION_HOST,
    OPTIONS_STEP_INIT,
    OPTIONS_STEP_STATION_HOSTS,
)

_CIPHER_CALL: Final = f"cipher:{redact_serial(SYNTHETIC.station_sn)}"
# The cipher id the fake cloud files the station's own key under (synthetic).
_FILED_UNDER: Final = 77
_COMPONENT: Final = Path(errors.__file__).parent
_STRINGS: Final = ("strings.json", "translations/en.json")
# The retry form the menu offers per finding the override can serve.
_RETRY_STEPS: Final = {
    KeyRejectedCause.KEY_MISMATCH: "confirm_no_key_opens",
    KeyRejectedCause.KEY_UNDER_OTHER_ID: "confirm_other_key_opens",
    KeyRejectedCause.EARLIER_KEY_COPY: "confirm_earlier_key_opens",
}


@pytest.fixture
def misfiled_key(fake_cloud: FakeCloud, fake_station: FakeStation) -> None:
    """The cloud files the station's key under another cipher id; seed the cache after."""
    fake_cloud.misfile_key(fake_station, _FILED_UNDER)


async def _repairs(hass: HomeAssistant) -> RepairsFlowManager:
    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    assert manager is not None
    return manager


def _key_rejected_issues(hass: HomeAssistant, entry: MockConfigEntry) -> list[str]:
    prefix = f"key_rejected_{entry.entry_id}_"
    return [i for (d, i) in ir.async_get(hass).issues if d == DOMAIN and i.startswith(prefix)]


async def _load_with_rejected_key(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """The first setup (not ready: its only station never came up), then HA's retry."""
    assert not await setup_entry(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await wait_until(lambda: entry.state is not ConfigEntryState.SETUP_RETRY, timeout=10)
    await wait_until(lambda: entry.state is not ConfigEntryState.SETUP_IN_PROGRESS, timeout=10)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def _connected_after_reload(entry: MockConfigEntry, before: EufySecurity) -> bool:
    if entry.state is not ConfigEntryState.LOADED or entry.runtime_data.eufy is before:
        return False
    return bool(entry.runtime_data.eufy.stations[SYNTHETIC.station_sn].connected)


async def _set_up_rejected(
    hass: HomeAssistant, seed_warm_cache: Callable[..., None]
) -> MockConfigEntry:
    """The misfiled station's entry, loaded, with its key-rejected issue."""
    seed_warm_cache()
    entry = add_entry(hass)
    await _load_with_rejected_key(hass, entry)
    assert len(_key_rejected_issues(hass, entry)) == 1
    return entry


async def _set_up_with_override(
    hass: HomeAssistant, seed_warm_cache: Callable[..., None]
) -> MockConfigEntry:
    """The misfiled station's entry with an override stored, reloaded and connected."""
    entry = await _set_up_rejected(hass, seed_warm_cache)
    eufy = entry.runtime_data.eufy
    await eufy.async_enable_key_override(SYNTHETIC.station_sn)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await wait_until(lambda: _connected_after_reload(entry, eufy), timeout=10)
    return entry


async def _open_fix(hass: HomeAssistant, entry: MockConfigEntry) -> tuple[RepairsFlowManager, Any]:
    manager = await _repairs(hass)
    (issue_id,) = _key_rejected_issues(hass, entry)
    return manager, await manager.async_init(DOMAIN, context={"issue_id": issue_id})


async def _choose_override(hass: HomeAssistant, entry: MockConfigEntry) -> tuple[Any, Any]:
    """Open the fix and pick the override in its menu; the manager and the form."""
    manager, result = await _open_fix(hass, entry)
    assert result["type"] is FlowResultType.MENU
    result = await manager.async_configure(result["flow_id"], {"next_step_id": "use_matching_key"})
    assert result["type"] is FlowResultType.FORM
    return manager, result


def _rejection(cause: KeyRejectedCause) -> ConnectionChanged:
    return ConnectionChanged(
        station_sn=SYNTHETIC.station_sn,
        connected=False,
        cause=DisconnectCause.KEY_REJECTED,
        error=KeyRejectedError(
            "x", cause=cause, cipher_id=42, matching_cipher_id=77, other_keys_tried=1
        ),
    )


def _name_station(hass: HomeAssistant, entry_id: str, name: str) -> None:
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier((DOMAIN, SYNTHETIC.station_sn), entry_id)
    assert device is not None
    registry.async_update_device(device.id, name_by_user=name)


# ── the repair ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("cause", list(_RETRY_STEPS), ids=lambda c: str(c))
async def test_the_fix_offers_the_retry_and_the_override_for_each_finding_it_can_serve(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    cause: KeyRejectedCause,
) -> None:
    """A menu: the cause's retry form, which still releases the latch, or the override."""
    seed_warm_cache()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    entry.runtime_data.router.handle(_rejection(cause))

    manager, result = await _open_fix(hass, entry)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "menu"
    assert result["menu_options"] == [_RETRY_STEPS[cause], "use_matching_key"]
    placeholders = result["description_placeholders"]
    assert placeholders is not None
    assert placeholders["docs_url"] == errors.issue_docs_url(ISSUE_KEY_REJECTED)
    result = await manager.async_configure(result["flow_id"], {"next_step_id": _RETRY_STEPS[cause]})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == _RETRY_STEPS[cause]
    result = await manager.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    await _unload(hass, entry)


async def test_an_unwrap_failure_keeps_the_single_retry_form(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The library cannot check a key for that finding: no override is offered."""
    seed_warm_cache()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    entry.runtime_data.router.handle(_rejection(KeyRejectedCause.UNWRAP_FAILED))

    manager, result = await _open_fix(hass, entry)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    manager.async_abort(result["flow_id"])
    await _unload(hass, entry)


async def test_the_override_is_stored_on_the_loaded_client_and_the_reload_connects_with_it(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
) -> None:
    """Submit asks the running client (it holds the rejected reply), then reloads; the
    new client connects on the stored key with no further cipher request."""
    entry = await _set_up_rejected(hass, seed_warm_cache)
    original = entry.runtime_data.eufy
    clients = len(built_clients)
    seen: list[tuple[bool, ConfigEntryState, int, int]] = []
    enable = EufySecurity.async_enable_key_override

    async def recording(self: EufySecurity, serial: str) -> KeyOverride:
        override = await enable(self, serial)
        seen.append(
            (
                self is original,
                entry.state,
                len(built_clients),
                fake_cloud.calls.count(_CIPHER_CALL),
            )
        )
        return override

    monkeypatch.setattr(EufySecurity, "async_enable_key_override", recording)
    manager, result = await _choose_override(hass, entry)
    assert result["step_id"] == "use_matching_key"
    assert result["description_placeholders"] == {
        "station": result["description_placeholders"]["station"],
        "docs_url": errors.issue_docs_url(ISSUE_KEY_REJECTED),
    }

    result = await manager.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    ((on_original, state, clients_then, cipher_calls),) = seen
    assert on_original
    assert state is ConfigEntryState.LOADED
    assert clients_then == clients, "the reload came before the override"
    await wait_until(lambda: _connected_after_reload(entry, original), timeout=10)
    await hass.async_block_till_done()
    assert len(built_clients) == clients + 1
    assert fake_cloud.calls.count(_CIPHER_CALL) == cipher_calls
    assert entry.runtime_data.eufy.key_override(SYNTHETIC.station_sn) == KeyOverride(
        named_cipher_id=fake_station.cipher_id, used_cipher_id=_FILED_UNDER
    )
    assert _key_rejected_issues(hass, entry) == []

    await _unload(hass, entry)


@pytest.mark.parametrize("reason", list(KeyOverrideRefusal), ids=lambda r: str(r))
async def test_each_refusal_has_its_own_text_and_changes_nothing(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
    reason: KeyOverrideRefusal,
) -> None:
    """A ``KeyOverrideError`` aborts with its reason's text, keeps the issue, no reload."""
    entry = await _set_up_rejected(hass, seed_warm_cache)
    clients = len(built_clients)

    async def refuse(self: EufySecurity, serial: str) -> KeyOverride:
        raise KeyOverrideError("x", reason=reason, cipher_id=42, device_sn=serial)

    monkeypatch.setattr(EufySecurity, "async_enable_key_override", refuse)
    manager, result = await _choose_override(hass, entry)
    result = await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == f"override_{reason.value}"
    assert len(built_clients) == clients
    assert len(_key_rejected_issues(hass, entry)) == 1

    await _unload(hass, entry)


async def test_a_station_with_no_rejected_reply_is_refused_by_the_library(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A connected station holds no rejected reply: the real library says so."""
    seed_warm_cache()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    entry.runtime_data.router.handle(_rejection(KeyRejectedCause.KEY_MISMATCH))

    manager, result = await _choose_override(hass, entry)
    result = await manager.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "override_no_rejected_reply"
    assert entry.runtime_data.eufy.key_override(SYNTHETIC.station_sn) is None
    await _unload(hass, entry)


@pytest.mark.parametrize("error", [RateLimitedError(retry_after=60), StorageError("x")])
async def test_another_library_error_aborts_as_a_failure(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
    error: Exception,
) -> None:
    entry = await _set_up_rejected(hass, seed_warm_cache)
    clients = len(built_clients)

    async def fail(self: EufySecurity, serial: str) -> KeyOverride:
        raise error

    monkeypatch.setattr(EufySecurity, "async_enable_key_override", fail)
    manager, result = await _choose_override(hass, entry)
    result = await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "override_failed"
    assert len(built_clients) == clients
    await _unload(hass, entry)


async def test_the_repair_menu_names_the_station(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
) -> None:
    entry = await _set_up_rejected(hass, seed_warm_cache)
    _name_station(hass, entry.entry_id, "Garage")

    manager, result = await _open_fix(hass, entry)

    assert result["type"] is FlowResultType.MENU
    assert result["description_placeholders"]["station"] == "Garage"
    manager.async_abort(result["flow_id"])
    await _unload(hass, entry)


async def test_an_entry_unloaded_while_the_form_is_open_aborts_and_changes_nothing(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
) -> None:
    """The override needs the loaded client: no client is built, the issue stays."""
    entry = await _set_up_rejected(hass, seed_warm_cache)
    manager, result = await _choose_override(hass, entry)
    await _unload(hass, entry)
    clients = len(built_clients)

    result = await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"
    assert len(built_clients) == clients
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert len(_key_rejected_issues(hass, entry)) == 1


def test_every_refusal_reason_and_fix_step_has_its_text() -> None:
    """Each ``KeyOverrideRefusal`` maps to an abort text, the menu labels every option,
    and strings.json and en.json agree."""
    assert set(repairs._OVERRIDE_REFUSALS) == set(KeyOverrideRefusal)
    for name in _STRINGS:
        fix = json.loads((_COMPONENT / name).read_text())["issues"][ISSUE_KEY_REJECTED]["fix_flow"]
        for reason in repairs._OVERRIDE_REFUSALS.values():
            assert reason in fix["abort"], (name, reason)
        assert "override_failed" in fix["abort"], name
        assert set(fix["step"]["menu"]["menu_options"]) == {
            *_RETRY_STEPS.values(),
            "use_matching_key",
        }
        assert "use_matching_key" in fix["step"], name


def test_the_override_text_says_what_the_guide_asks() -> None:
    """The form names the facts the library guide asks the user to agree to."""
    for name in _STRINGS:
        steps = json.loads((_COMPONENT / name).read_text())["issues"][ISSUE_KEY_REJECTED][
            "fix_flow"
        ]["step"]
        text = steps["use_matching_key"]["description"]
        for fact in (
            "does not accept",
            "same owner",
            "this device only",
            "The eufy app offers no such choice",
            "reported it working on a SoloCam S340",
            "one request to eufy",
            "even after eufy corrects its own key",
            "member",
        ):
            assert fact in text, (name, fact)
        assert "real device" not in str(steps), name
        other = steps["confirm_other_key_opens"]["description"]
        assert "does not switch" not in other, name


# ── removing it ─────────────────────────────────────────────────────────────


async def test_without_an_override_the_options_menu_offers_no_removal(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
) -> None:
    """A rejected station without an override: the menu holds the form and the address."""
    entry = await _set_up_rejected(hass, seed_warm_cache)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "menu"
    assert result["menu_options"] == [OPTIONS_STEP_INIT, OPTIONS_STEP_STATION_HOSTS]
    hass.config_entries.options.async_abort(result["flow_id"])
    await _unload(hass, entry)


async def test_with_an_override_the_options_open_on_a_menu_whose_first_item_is_the_form(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
) -> None:
    entry = await _set_up_with_override(hass, seed_warm_cache)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "menu_key_override"
    assert result["menu_options"] == [
        OPTIONS_STEP_INIT,
        OPTIONS_STEP_STATION_HOSTS,
        "remove_key_override",
    ]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": OPTIONS_STEP_INIT}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == OPTIONS_STEP_INIT
    result = await configure_options(hass, result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    await _unload(hass, entry)


async def _open_remove(hass: HomeAssistant, entry: MockConfigEntry) -> Any:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "remove_key_override"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "remove_key_override"
    return result


def _station_choice(result: Any) -> str:
    (marker,) = result["data_schema"].schema
    assert str(marker) == "station"
    (option,) = result["data_schema"].schema[marker].config["options"]
    assert SYNTHETIC.station_sn not in json.dumps(option)
    return str(option["value"])


async def test_removing_the_override_reloads_and_reports_it_after_checking_the_store(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
) -> None:
    entry = await _set_up_with_override(hass, seed_warm_cache)
    clients = len(built_clients)
    result = await _open_remove(hass, entry)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"station": _station_choice(result)}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "key_override_removed"
    assert len(built_clients) == clients + 1
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.eufy.key_override(SYNTHETIC.station_sn) is None
    cache = SessionCache(runtime.cache_store(hass, SYNTHETIC.email), SYNTHETIC.email)
    await cache.async_load()
    assert cache.key_override(SYNTHETIC.station_sn) is None
    await _unload(hass, entry)


async def test_a_store_that_refuses_the_removal_removes_nothing_and_asks_again(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
) -> None:
    """``StorageError``: the form again with its error, the override kept, no reload."""
    entry = await _set_up_with_override(hass, seed_warm_cache)
    clients = len(built_clients)
    result = await _open_remove(hass, entry)

    async def refuse(self: SessionCache) -> None:
        raise StorageError("x")

    monkeypatch.setattr(SessionCache, "async_save", refuse)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"station": _station_choice(result)}
    )
    monkeypatch.undo()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "remove_key_override"
    assert result["errors"] == {"base": "remove_failed"}
    assert len(built_clients) == clients
    assert entry.runtime_data.eufy.key_override(SYNTHETIC.station_sn) is not None
    hass.config_entries.options.async_abort(result["flow_id"])
    await _unload(hass, entry)


async def test_a_removal_the_store_did_not_write_is_reported_as_not_removed(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
) -> None:
    """Home Assistant's ``Store`` logs a failed write and raises nothing: the reloaded
    client still finds the override, and the flow says so."""
    entry = await _set_up_with_override(hass, seed_warm_cache)
    result = await _open_remove(hass, entry)
    key = runtime.store_key(SYNTHETIC.email)
    write = storage.Store._async_write_data

    async def failing(self: storage.Store[Any], data: dict[str, Any]) -> None:
        if self.key == key:
            raise WriteError("disk full")
        await write(self, data)

    monkeypatch.setattr(storage.Store, "_async_write_data", failing)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"station": _station_choice(result)}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "key_override_still_stored"
    assert entry.runtime_data.eufy.key_override(SYNTHETIC.station_sn) is not None
    await _unload(hass, entry)


async def test_a_removal_whose_reload_does_not_load_is_reported_as_unchecked(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
) -> None:
    entry = await _set_up_with_override(hass, seed_warm_cache)
    result = await _open_remove(hass, entry)

    async def unload_only(entry_id: str) -> bool:
        return await hass.config_entries.async_unload(entry_id)

    monkeypatch.setattr(hass.config_entries, "async_reload", unload_only)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"station": _station_choice(result)}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "key_override_unchecked"
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_the_options_of_an_unloaded_entry_open_on_the_form_even_with_an_override(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
) -> None:
    """The remove item needs the loaded client: an unloaded entry opens on the form."""
    entry = await _set_up_with_override(hass, seed_warm_cache)
    await _unload(hass, entry)
    assert entry.state is ConfigEntryState.NOT_LOADED

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == OPTIONS_STEP_INIT
    hass.config_entries.options.async_abort(result["flow_id"])


async def test_the_remove_form_and_its_result_name_the_station(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
) -> None:
    """The choice is labelled with the device's name, and the abort text escapes it."""
    entry = await _set_up_with_override(hass, seed_warm_cache)
    _name_station(hass, entry.entry_id, "Back *yard*")
    result = await _open_remove(hass, entry)

    (marker,) = result["data_schema"].schema
    (option,) = result["data_schema"].schema[marker].config["options"]
    assert option["label"] == "Back *yard*"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"station": option["value"]}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "key_override_removed"
    assert result["description_placeholders"] == {"station": "Back \\*yard\\*"}
    await _unload(hass, entry)


def test_every_options_step_and_abort_has_its_text() -> None:
    for name in _STRINGS:
        options = json.loads((_COMPONENT / name).read_text())["options"]
        assert set(options["step"]["menu_key_override"]["menu_options"]) == {
            OPTIONS_STEP_INIT,
            OPTIONS_STEP_STATION_HOSTS,
            "remove_key_override",
        }, name
        assert set(options["step"]["remove_key_override"]["data"]) == {"station"}, name
        assert set(options["error"]) >= {"remove_failed", OPTIONS_ERROR_INVALID_STATION_HOST}, name
        assert set(options["abort"]) == {
            "key_override_removed",
            "key_override_still_stored",
            "key_override_unchecked",
            "entry_reloaded",
        }, name


# ── diagnostics ─────────────────────────────────────────────────────────────


async def test_the_download_names_the_override_by_cipher_ids_only(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    misfiled_key: None,
) -> None:
    """The cache summary, the session figures and the account report carry the two
    cipher ids; no key reaches the download."""
    entry = await _set_up_with_override(hass, seed_warm_cache)

    payload = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    label = redact_serial(SYNTHETIC.station_sn)
    ids = {"named_cipher_id": fake_station.cipher_id, "used_cipher_id": _FILED_UNDER}
    assert payload["cache"]["stations"][label]["key_override"] == ids
    assert payload["stations"][label]["session"]["key_override"] == ids
    (device,) = [d for d in payload["account_report"]["devices"] if d["device_sn"] == label]
    assert device["override_cipher_id"] == _FILED_UNDER
    text = json.dumps(payload)
    assert fake_station.ecc_private_key_hex not in text
    assert SYNTHETIC.station_sn not in text
    await _unload(hass, entry)
