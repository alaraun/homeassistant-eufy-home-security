"""A fixed address per station, set in the options flow and passed to the library.

The fake stations answer on loopback only, so ``built_clients`` records the addresses
each client was built with (``client_station_hosts``) instead of passing them on.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Final

import pytest
from conftest import add_entry, configure_options, open_options_form, setup_entry
from eufy_home_security import EufySecurity
from eufy_home_security.testing import SYNTHETIC
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.eufy_home_security import runtime
from custom_components.eufy_home_security.const import (
    CONF_DETECTION_HOLD,
    CONF_STATION_HOSTS,
    DOMAIN,
    OPTIONS_ERROR_INVALID_STATION_HOST,
    OPTIONS_STEP_INIT,
    OPTIONS_STEP_STATION_HOST,
    OPTIONS_STEP_STATION_HOSTS,
)

_COMPONENT: Final = Path(runtime.__file__).parent
_STRINGS: Final = ("strings.json", "translations/en.json")
_ADDRESS: Final = "192.0.2.10"
_OTHER_ADDRESS: Final = "198.51.100.7"
# A serial the entry builds no station for (a camera paired to the HomeBase), standing
# in for an address left from a removed station.
_GONE: Final = SYNTHETIC.camera_sn
# A second station of the account, listed only while the picker is shown.
_OTHER_STATION_SN: Final = "T8030P2000054321"


async def _set_up(
    hass: HomeAssistant,
    seed_warm_cache: Callable[..., None],
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    seed_warm_cache()
    entry = add_entry(hass, options=options)
    assert await setup_entry(hass, entry)
    return entry


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def _name_station(hass: HomeAssistant, entry_id: str, name: str) -> None:
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier((DOMAIN, SYNTHETIC.station_sn), entry_id)
    assert device is not None
    registry.async_update_device(device.id, name_by_user=name)


async def _open_picker(hass: HomeAssistant, entry: MockConfigEntry) -> Any:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": OPTIONS_STEP_STATION_HOSTS}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == OPTIONS_STEP_STATION_HOSTS
    return result


def _only_option(result: Any) -> dict[str, str]:
    (marker,) = result["data_schema"].schema
    assert str(marker) == "station"
    (option,) = result["data_schema"].schema[marker].config["options"]
    return dict(option)


async def _open_address(hass: HomeAssistant, entry: MockConfigEntry) -> Any:
    result = await _open_picker(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"station": _only_option(result)["value"]}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == OPTIONS_STEP_STATION_HOST
    return result


def _suggested(result: Any) -> object:
    (marker,) = result["data_schema"].schema
    assert str(marker) == CONF_HOST
    return (marker.description or {}).get("suggested_value")


async def _save_address(hass: HomeAssistant, entry: MockConfigEntry, text: str) -> Any:
    result = await _open_address(hass, entry)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_HOST: text})
    await hass.async_block_till_done()
    return result


# ── the client ──────────────────────────────────────────────────────────────


async def test_build_client_hands_the_station_hosts_to_the_library(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one construction site passes ``station_hosts`` on, ``None`` by default."""
    seen: list[dict[str, Any]] = []

    def recording(*args: Any, **kwargs: Any) -> object:
        del args
        seen.append(kwargs)
        return object()

    monkeypatch.setattr(runtime, "EufySecurity", recording)
    ours = {SYNTHETIC.station_sn: _ADDRESS}
    runtime.build_client(hass, SYNTHETIC.email, None, station_hosts=ours)
    runtime.build_client(hass, SYNTHETIC.email, None)
    assert [kwargs["station_hosts"] for kwargs in seen] == [ours, None]


async def test_setup_passes_the_stored_addresses_and_none_without_them(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    client_station_hosts: list[Mapping[str, str] | None],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Every stored address reaches the client, one of a serial the entry no longer
    builds included: the library searches only the stations it builds."""
    stored = {SYNTHETIC.station_sn: _ADDRESS, _GONE: _OTHER_ADDRESS}
    entry = await _set_up(hass, seed_warm_cache, {CONF_STATION_HOSTS: stored})
    assert client_station_hosts == [stored]
    await _unload(hass, entry)
    hass.config_entries.async_update_entry(entry, options={})
    assert await setup_entry(hass, entry)
    assert client_station_hosts[-1] == {}
    await _unload(hass, entry)


# ── the options flow ────────────────────────────────────────────────────────


async def test_a_loaded_entry_opens_on_a_menu_with_the_form_first(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await _set_up(hass, seed_warm_cache)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "menu"
    assert result["menu_options"] == [OPTIONS_STEP_INIT, OPTIONS_STEP_STATION_HOSTS]
    hass.config_entries.options.async_abort(result["flow_id"])
    await _unload(hass, entry)


async def test_an_unloaded_entry_opens_on_the_form(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The station list comes from the loaded client: without it, no address item."""
    entry = await _set_up(hass, seed_warm_cache)
    await _unload(hass, entry)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == OPTIONS_STEP_INIT
    hass.config_entries.options.async_abort(result["flow_id"])


async def test_a_loaded_entry_without_a_station_opens_on_the_form(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No station to address (an account with only a station-less lock): no menu."""
    entry = await _set_up(hass, seed_warm_cache)
    with monkeypatch.context() as patch:
        patch.setattr(entry.runtime_data.eufy, "stations", {})
        result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == OPTIONS_STEP_INIT
    hass.config_entries.options.async_abort(result["flow_id"])
    await _unload(hass, entry)


async def test_the_picker_names_each_station_and_shows_its_address(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Labelled with the device's name and, when one is set, its address; the value
    carries no serial."""
    entry = await _set_up(
        hass, seed_warm_cache, {CONF_STATION_HOSTS: {SYNTHETIC.station_sn: _ADDRESS}}
    )
    _name_station(hass, entry.entry_id, "Back *yard*")

    result = await _open_picker(hass, entry)

    option = _only_option(result)
    assert option["label"] == f"Back *yard* ({_ADDRESS})"
    assert SYNTHETIC.station_sn not in option["value"]
    hass.config_entries.options.async_abort(result["flow_id"])
    await _unload(hass, entry)


async def test_saving_an_address_stores_it_reloads_and_reaches_the_client(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    client_station_hosts: list[Mapping[str, str] | None],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The address form names the station (escaped), stores the trimmed address beside
    the other options, and the reload builds the client with it."""
    entry = await _set_up(hass, seed_warm_cache, {CONF_DETECTION_HOLD: 30})
    _name_station(hass, entry.entry_id, "Back *yard*")
    clients = len(built_clients)

    result = await _open_address(hass, entry)
    assert result["description_placeholders"] == {"station": "Back \\*yard\\*"}
    assert _suggested(result) is None
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_HOST: f" {_ADDRESS} "}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_DETECTION_HOLD: 30,
        CONF_STATION_HOSTS: {SYNTHETIC.station_sn: _ADDRESS},
    }
    assert len(built_clients) == clients + 1, "the entry was not reloaded"
    assert client_station_hosts[-1] == {SYNTHETIC.station_sn: _ADDRESS}
    await _unload(hass, entry)


@pytest.mark.parametrize(
    "text",
    [
        "192.0.2",
        "192.0.2.300",
        "192.0.2.010",
        "2001:db8::1",
        "station.example",
        "0.0.0.0",
        "127.0.0.1",
        "224.0.0.251",
        "255.255.255.255",
    ],
)
async def test_an_address_that_is_no_ipv4_unicast_address_is_refused(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    text: str,
) -> None:
    """Discovery is IPv4 only and sends to the address as given: a host name, an IPv6
    address and an address no station can have stay on the form, nothing saved."""
    entry = await _set_up(hass, seed_warm_cache)
    clients = len(built_clients)

    result = await _save_address(hass, entry, text)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == OPTIONS_STEP_STATION_HOST
    assert result["errors"] == {CONF_HOST: OPTIONS_ERROR_INVALID_STATION_HOST}
    assert _suggested(result) == text
    assert CONF_STATION_HOSTS not in entry.options
    assert len(built_clients) == clients
    hass.config_entries.options.async_abort(result["flow_id"])
    await _unload(hass, entry)


async def test_an_empty_address_clears_it_and_the_reload_drops_it(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    client_station_hosts: list[Mapping[str, str] | None],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await _set_up(
        hass,
        seed_warm_cache,
        {CONF_DETECTION_HOLD: 30, CONF_STATION_HOSTS: {SYNTHETIC.station_sn: _ADDRESS}},
    )
    clients = len(built_clients)

    result = await _open_address(hass, entry)
    assert _suggested(result) == _ADDRESS
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_HOST: "  "})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_DETECTION_HOLD: 30}
    assert len(built_clients) == clients + 1
    assert client_station_hosts[-1] == {}
    await _unload(hass, entry)


async def test_a_field_left_out_clears_it_too(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The frontend leaves an emptied optional field out of the submission."""
    entry = await _set_up(
        hass, seed_warm_cache, {CONF_STATION_HOSTS: {SYNTHETIC.station_sn: _ADDRESS}}
    )
    result = await _open_address(hass, entry)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {}
    await _unload(hass, entry)


async def test_saving_an_address_drops_one_of_a_station_the_entry_no_longer_has(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await _set_up(hass, seed_warm_cache, {CONF_STATION_HOSTS: {_GONE: _OTHER_ADDRESS}})

    result = await _save_address(hass, entry, _ADDRESS)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_STATION_HOSTS: {SYNTHETIC.station_sn: _ADDRESS}}
    await _unload(hass, entry)


async def test_saving_one_stations_address_keeps_another_stations_address(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = await _set_up(
        hass, seed_warm_cache, {CONF_STATION_HOSTS: {_OTHER_STATION_SN: _OTHER_ADDRESS}}
    )
    eufy = entry.runtime_data.eufy
    with monkeypatch.context() as patch:
        # Restored before the save: the reload must not close one station twice.
        patch.setattr(
            eufy,
            "stations",
            {**eufy.stations, _OTHER_STATION_SN: eufy.stations[SYNTHETIC.station_sn]},
        )
        result = await _open_picker(hass, entry)
    (marker,) = result["data_schema"].schema
    choices = result["data_schema"].schema[marker].config["options"]
    assert len(choices) == 2
    (own,) = [choice for choice in choices if f"({_OTHER_ADDRESS})" not in choice["label"]]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"station": own["value"]}
    )
    assert result["step_id"] == OPTIONS_STEP_STATION_HOST
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_HOST: _ADDRESS}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_STATION_HOSTS] == {
        SYNTHETIC.station_sn: _ADDRESS,
        _OTHER_STATION_SN: _OTHER_ADDRESS,
    }
    await _unload(hass, entry)


async def test_saving_the_options_form_keeps_the_addresses(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    client_station_hosts: list[Mapping[str, str] | None],
    seed_warm_cache: Callable[..., None],
) -> None:
    stored = {SYNTHETIC.station_sn: _ADDRESS}
    entry = await _set_up(hass, seed_warm_cache, {CONF_STATION_HOSTS: stored})

    result = await open_options_form(hass, entry)
    result = await configure_options(hass, result["flow_id"], {CONF_DETECTION_HOLD: 30})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_STATION_HOSTS] == stored
    assert entry.options[CONF_DETECTION_HOLD] == 30
    assert client_station_hosts[-1] == stored
    await _unload(hass, entry)


async def test_saving_the_same_address_again_does_not_reload(
    hass: HomeAssistant,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await _set_up(
        hass, seed_warm_cache, {CONF_STATION_HOSTS: {SYNTHETIC.station_sn: _ADDRESS}}
    )
    clients = len(built_clients)

    result = await _save_address(hass, entry, _ADDRESS)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(built_clients) == clients
    await _unload(hass, entry)


# ── texts and diagnostics ───────────────────────────────────────────────────


def test_every_address_step_and_error_has_its_text() -> None:
    for name in _STRINGS:
        options = json.loads((_COMPONENT / name).read_text())["options"]
        steps = options["step"]
        assert set(steps["menu"]["menu_options"]) == {
            OPTIONS_STEP_INIT,
            OPTIONS_STEP_STATION_HOSTS,
        }, name
        assert set(steps[OPTIONS_STEP_STATION_HOSTS]["data"]) == {"station"}, name
        assert set(steps[OPTIONS_STEP_STATION_HOST]["data"]) == {CONF_HOST}, name
        assert set(steps[OPTIONS_STEP_STATION_HOST]["data_description"]) == {CONF_HOST}, name
        assert "{station}" in steps[OPTIONS_STEP_STATION_HOST]["description"], name
        assert OPTIONS_ERROR_INVALID_STATION_HOST in options["error"], name


async def test_the_download_counts_the_addresses_and_names_none(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entry = await _set_up(
        hass,
        seed_warm_cache,
        {CONF_STATION_HOSTS: {SYNTHETIC.station_sn: _ADDRESS, _GONE: _OTHER_ADDRESS}},
    )

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert data["options"] == {CONF_STATION_HOSTS: 2}
    dumped = json.dumps(data)
    for secret in (_ADDRESS, _OTHER_ADDRESS, SYNTHETIC.station_sn, _GONE):
        assert secret not in dumped
    await _unload(hass, entry)
