"""The config entry's diagnostics download: session health, and nobody identified.

Every test sets the entry up through Home Assistant on
``eufy_home_security.testing`` (a real ``EufySecurity`` wired to ``FakeCloud`` and a
loopback ``FakeStation``) and downloads diagnostics through Home Assistant's own
diagnostics endpoint, so the payload checked is the one a user attaches to a bug
report.

No test here uses ``freezer``: a FakeStation-backed entry hangs under it (measured).
"""

from __future__ import annotations

import dataclasses
import importlib
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, Final

import pytest
from conftest import (
    add_entry,
    detection_event,
    entity_id_for,
    now_ms,
    panel_entity_id,
    set_up_warm,
    setting_param,
    setup_entry,
    wait_until,
)
from eufy_home_security import (
    DEFAULT_STATION_SESSIONS,
    DetectionType,
    EufySecurity,
    FrameCipher,
    redact_serial,
)
from eufy_home_security.diagnostics import (
    CAMERA_INFO_PARAM,
    SECURITY_DEVICES,
    SECURITY_STATIONS,
)
from eufy_home_security.exceptions import AuthenticationError, CommunicationError
from eufy_home_security.p2p import FrameType
from eufy_home_security.rtc.live_media import PacketGroup, ReceiverStats
from eufy_home_security.testing import (
    SYNTHETIC,
    FakeCloud,
    FakeStation,
    camera_device,
    security_device,
    security_station,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import (
    _get_diagnostics_for_config_entry,
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.eufy_home_security.const import (
    CONF_CLOUD_PUSH,
    CONF_STATION_HOSTS,
    DOMAIN,
)

_TOP_LEVEL_KEYS = frozenset(
    {
        "cache",
        "stations",
        "stations_served_elsewhere",
        "skipped_devices",
        "unserved_devices",
        "models",
        "push",
        "deduplicator",
        "station_recordings",
        "options",
        "account_report",
    }
)
# A HomeBase 2 and its camera that only the security realm lists: synthetic serials.
_HB2_SN: Final = "T8010P2000054321"
_HB2_CAMERA_SN: Final = "T8114P2000054321"
_HB2_DID: Final = "EUPRAMA-654321-ABCDE"
_ECC_KEY: Final = "ab" * 32
# A T8223 behind the synthetic HomeBase 3: no live stream without the WebRTC option.
_NO_LIVE_CAMERA_SN: Final = "T8223P0000000001"
# An entry sensor on the same HomeBase: no camera, so no live-stream grade.
_ENTRY_SENSOR_SN: Final = "T8900P0000000001"
# The owner account a mismatched station stamps on its records: synthetic, 40 hex
# characters, and never the account id the library sends.
_OTHER_ACCOUNT_ID: Final = "f" * 40
_MISMATCH_KEY: Final = "account_id_mismatch"
# The synthetic camera's nickname, which as_redacted_dict() keeps under "name".
_CAMERA_NICKNAME: Final = "Front"


def _station_block(data: Any) -> dict[str, Any]:
    """The synthetic station's block of a diagnostics ``data`` part."""
    assert isinstance(data, dict)
    stations = data["stations"]
    assert isinstance(stations, dict)
    block = stations[redact_serial(SYNTHETIC.station_sn)]
    assert isinstance(block, dict)
    return block


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_diagnostics_download_has_the_cache_summary_and_session_health(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The library's redacted cache view and each station's session health."""
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert isinstance(data, dict)
    assert set(data) == _TOP_LEVEL_KEYS
    cache = data["cache"]
    assert isinstance(cache, dict)
    assert "cloud_status" in cache
    regions = cache["cloud_status"]["regions"]
    assert regions["eu"]["suspended"] is False
    assert regions["us"]["suspended"] is True

    stations = data["stations"]
    assert isinstance(stations, dict)
    assert list(stations) == [redact_serial(SYNTHETIC.station_sn)]
    station = stations[redact_serial(SYNTHETIC.station_sn)]
    assert isinstance(station, dict)
    assert station["model"] == "T8030"
    assert station["connected"] is True
    assert station["last_error"] is None
    assert station["local_events"] == "verified"
    warnings = station["lan_path_warnings"]
    assert isinstance(warnings, list)
    assert all(isinstance(warning, str) for warning in warnings)

    session = station["session"]
    assert isinstance(session, dict)
    assert "ecb_state_refused" in session
    assert "frames_by_cipher" in session
    assert session["extra_live_sessions"] == 0
    assert session["extra_live_sessions_open"] == 0
    assert session["media_slot_channel"] is None
    assert station["max_sessions"] == DEFAULT_STATION_SESSIONS
    assert station["unread_dump_keys"] == []

    sub_devices = station["sub_devices"]
    assert isinstance(sub_devices, list)
    ((camera),) = sub_devices
    assert isinstance(camera, dict)
    assert camera["device_sn"] == redact_serial(SYNTHETIC.camera_sn)
    assert camera["name"] == "**REDACTED**"
    assert camera["region"] == "eu", "each device names the cloud region that listed it"

    assert data["push"] == {"running": False, "error": None}
    assert data["deduplicator"] == {"dropped_duplicates": 0, "dropped_repeats": 0}
    assert data["options"] == {}
    models = {model["product_code"]: model for model in data["models"]}
    assert models["T8030"]["state"] == "bundled"
    assert models["T8160"]["state"] == "bundled"
    assert models["T8030"]["newer_vendor_data"] is False

    await _unload(hass, entry)


async def test_the_download_lists_connects_and_commands_without_what_was_set(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The lists show that the panel was armed and when, not whether Home or Away;
    ``detection_delivery`` names the mode in force. The docs tell users both."""
    entry = await set_up_warm(hass, seed_warm_cache)
    panel = {"entity_id": panel_entity_id(hass)}
    for service in ("alarm_arm_home", "alarm_arm_away"):
        await hass.services.async_call("alarm_control_panel", service, panel, blocking=True)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    session = _station_block(data)["session"]
    assert [connect["result"] for connect in session["last_connects"]] == ["connected"]
    home, away = (
        {key: value for key, value in command.items() if not key.endswith(("_s", "ms"))}
        for command in session["last_commands"]
    )
    assert home["result"] == "applied"
    assert home == away
    delivery = _station_block(data)["detection_delivery"]
    assert {figure["mode"] for figure in delivery.values()} == {"away"}

    await _unload(hass, entry)


async def test_the_session_health_carries_the_webrtc_live_calls_receive_counts(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``session.rtc_live_call`` is the library's record of the newest WebRTC live call,
    passed through whole: the per-group NAL types, FEC, audio and order counts included."""
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[fake_station.serial].station
    received = ReceiverStats(
        sealed=True,
        media_packets=5,
        frames=2,
        fec=2,
        audio=3,
        audio_failed=1,
        audio_adts=2,
        order_restarts=1,
        dropped={"padding": 1},
        groups={"pt99 ssrc#1": PacketGroup(packets=5, nal_headers=5, nal_types={"19": 1})},
    )
    record = {"channel": 1, **received.as_dict()}
    stats = station.stats
    monkeypatch.setattr(
        station, "stats", lambda: dataclasses.replace(stats(), rtc_live_call=record)
    )

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert _station_block(data)["session"]["rtc_live_call"] == json.loads(json.dumps(record))
    await _unload(hass, entry)


async def test_the_diagnostics_download_names_the_dump_keys_the_library_does_not_read(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A top-level dump key the library reads nowhere is listed under its station, sorted."""
    fake_station.dump_extra = {"zz_unknown_list": [], "aa_unknown_flag": 1}
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    station = data["stations"][redact_serial(SYNTHETIC.station_sn)]
    assert station["unread_dump_keys"] == ["aa_unknown_flag", "zz_unknown_list"]
    await _unload(hass, entry)


async def test_the_download_lists_the_ids_of_station_settings_read_from_the_cloud(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A station setting only the cloud's device list carries is named by its id, no value;
    its entity says ``value_source: cloud``."""
    param = setting_param("alarm_volume_value", model="T8030")
    station_entry = next(d for d in fake_cloud.devices if d["device_sn"] == SYNTHETIC.station_sn)
    station_entry.setdefault("params", []).append(
        {"param_type": param, "param_value": "20", "update_time": 1.7e9}
    )
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    station = data["stations"][redact_serial(SYNTHETIC.station_sn)]
    assert param in station["cloud_param_ids"]
    assert all(isinstance(i, int) for i in station["cloud_param_ids"])
    volume = hass.states.get(
        entity_id_for(hass, "number", SYNTHETIC.station_sn, "alarm_volume_value")
    )
    assert volume is not None
    assert float(volume.state) == 20
    assert volume.attributes["value_source"] == "cloud"
    await _unload(hass, entry)


async def test_the_download_has_the_storage_figures_and_nothing_that_names_the_disk(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Each station's last storage record, without any medium's serial or label or the
    format id: the eMMC's are left out as the disk's are."""
    fake_station.storage["format_transaction"] = "synthetic-format-request"
    fake_station.storage["emmc_info"]["serial_number"] = "synthetic-emmc-serial"
    fake_station.storage["emmc_info"]["hdd_label"] = "synthetic-emmc-label"
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    storage = _station_block(data)["storage"]
    assert isinstance(storage, dict)
    assert storage["storage_days"] == 30
    assert "format_transaction" not in storage
    disk = storage["disk"]
    assert isinstance(disk, dict)
    assert disk["size_mib"] == 238475
    assert disk["temperature_c"] == 38
    assert "serial" not in disk
    assert "label" not in disk
    emmc = storage["emmc"]
    assert isinstance(emmc, dict)
    assert emmc["wear_percent"] == 2
    assert "serial" not in emmc
    assert "label" not in emmc
    text = json.dumps(data)
    for secret in (
        SYNTHETIC.disk_serial,
        SYNTHETIC.disk_label,
        "synthetic-format-request",
        "synthetic-emmc-serial",
        "synthetic-emmc-label",
    ):
        assert secret not in text

    await _unload(hass, entry)


async def test_the_download_grades_each_cameras_live_stream_with_its_reason(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``Station.live_support`` per camera, by its redacted label: the grade, the source
    and the note, as the library gives them; never a serial, and nothing for a sensor."""
    fake_cloud.devices.append(
        camera_device(
            _NO_LIVE_CAMERA_SN, station_sn=fake_station.serial, channel=1, name="Doorbell"
        )
    )
    fake_cloud.devices.append(
        camera_device(_ENTRY_SENSOR_SN, station_sn=fake_station.serial, channel=2, name="Door")
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    live = _station_block(data)["live_support"]
    assert set(live) == {redact_serial(SYNTHETIC.camera_sn), redact_serial(_NO_LIVE_CAMERA_SN)}
    for serial in (SYNTHETIC.camera_sn, _NO_LIVE_CAMERA_SN):
        evidence = station.live_support(serial)
        assert live[redact_serial(serial)] == {
            "support": evidence.support.value,
            "source": evidence.source,
            "note": evidence.note,
        }
    assert live[redact_serial(SYNTHETIC.camera_sn)]["support"] != "unknown"
    assert live[redact_serial(_NO_LIVE_CAMERA_SN)]["support"] == "unknown"
    assert "WebRTC" in live[redact_serial(_NO_LIVE_CAMERA_SN)]["source"]
    # Nobody has watched a camera yet.
    assert _station_block(data)["live_views"] == {}
    assert _NO_LIVE_CAMERA_SN not in json.dumps(data)

    await _unload(hass, entry)


def test_diagnostics_are_config_entry_only() -> None:
    """A download for the whole entry, and none per device."""
    diagnostics = importlib.import_module("custom_components.eufy_home_security.diagnostics")

    assert callable(diagnostics.async_get_config_entry_diagnostics)
    assert not hasattr(diagnostics, "async_get_device_diagnostics")


async def test_diagnostics_count_events_received_by_cipher_after_deduplication(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Every event the router received, by cipher, after the library's dedupe.

    A copy the library dropped is not counted; an enriching copy, which fires nothing,
    is.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    deduplicator = built_clients[-1].deduplicator
    assert deduplicator is not None
    router = entry.runtime_data.router

    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: router.events_received_by_cipher(SYNTHETIC.station_sn)["gcm"] == 1)
    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: deduplicator.dropped_duplicates == 1)
    # A new occurrence under ECB: another time (one second is one occurrence, any kind).
    motion = {
        "msg_type": 18,
        "event_type": int(DetectionType.MOTION),
        "device_sn": SYNTHETIC.camera_sn,
        "channel": 0,
        "trigger_time": now_ms(),
    }
    fake_station.send_json(
        FrameType.NOTIFY_PAYLOAD,
        {"cmd": 2037, "payload": json.dumps(motion)},
        cipher=FrameCipher.ECB,
    )
    await wait_until(lambda: router.events_received_by_cipher(SYNTHETIC.station_sn)["ecb"] == 1)

    router.handle(detection_event(DetectionType.PERSON, t_ms=now_ms(), cipher=None))
    router.handle(detection_event(DetectionType.PERSON, t_ms=now_ms(), enriches=True))
    await hass.async_block_till_done()

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    block = _station_block(data)
    assert block["events_received_by_cipher"] == {"gcm": 2, "ecb": 1, "cloud": 1}
    assert isinstance(data, dict)
    deduplicated = data["deduplicator"]
    assert isinstance(deduplicated, dict)
    assert deduplicated["dropped_duplicates"] == 1

    await _unload(hass, entry)


async def test_the_diagnostics_download_names_no_identifier_or_secret(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The whole downloaded payload, issues included, identifies nobody.

    A push under the right account first, so the counters and session statistics are
    non-trivial; then a push stamped by another account, so the mismatch issue is in
    the payload. The fake's account id changes only after setup.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    router = entry.runtime_data.router
    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: router.events_received_by_cipher(SYNTHETIC.station_sn)["gcm"] == 1)

    fake_station.account_id = _OTHER_ACCOUNT_ID
    # A different type, so the library does not merge it with the first push.
    fake_station.push_camera_event(DetectionType.MOTION)

    def mismatch_issue_ids() -> list[str]:
        return [
            issue_id
            for (domain, issue_id), issue in ir.async_get(hass).issues.items()
            if domain == DOMAIN and issue.translation_key == _MISMATCH_KEY
        ]

    await wait_until(lambda: len(mismatch_issue_ids()) == 1, timeout=10)

    payload = await _get_diagnostics_for_config_entry(hass, hass_client, entry)
    text = json.dumps(payload)

    # Non-vacuity: the issue and the station's redacted key are in what was searched.
    # HA serialises a non-persistent issue without its translation key, so the issue
    # is matched by its id, which the registry above ties to account_id_mismatch.
    assert isinstance(payload, dict)
    assert "issues" in payload
    issues = payload["issues"]
    assert isinstance(issues, list)
    listed = [issue["issue_id"] for issue in issues if isinstance(issue, dict)]
    assert mismatch_issue_ids()[0] in listed
    assert redact_serial(SYNTHETIC.station_sn) in text

    for secret in (
        SYNTHETIC.station_sn,
        SYNTHETIC.camera_sn,
        SYNTHETIC.did,
        SYNTHETIC.account_id,
        SYNTHETIC.email,
        SYNTHETIC.password,
        SYNTHETIC.station_ip,
        _OTHER_ACCOUNT_ID,
    ):
        assert secret not in text
    assert _CAMERA_NICKNAME not in json.dumps(payload["data"])

    await _unload(hass, entry)


async def test_diagnostics_spend_no_sign_in_and_never_load_the_account_store(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A download asks the account report's lists on the held sessions, never logs in,
    and never reads the password's document."""
    entry = await set_up_warm(hass, seed_warm_cache)
    account_loads = 0
    original_load = Store.async_load

    async def counting_load(self: Store[Any]) -> Any:
        nonlocal account_loads
        if self.key.startswith(f"{DOMAIN}."):
            account_loads += 1
        return await original_load(self)

    monkeypatch.setattr(Store, "async_load", counting_load)
    cloud_calls = len(fake_cloud.calls)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert isinstance(data, dict)
    assert "cache" in data
    download_calls = fake_cloud.calls[cloud_calls:]
    assert "security_stations" in download_calls, "the report asked the cloud"
    assert not [call for call in download_calls if call.startswith("login")]
    assert account_loads == 0

    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("outcome", "state", "reason"),
    [
        ("unloaded", "not_loaded", None),
        ("no password", "setup_error", "auth_failed"),
        ("no cache", "setup_retry", "cache_unavailable"),
    ],
)
async def test_an_entry_that_is_not_loaded_downloads_its_state_and_options(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    outcome: str,
    state: str,
    reason: str | None,
) -> None:
    """Its state, the translation key of its reason and the options as a loaded entry's
    download shows them; nothing is sent and no store of the integration is loaded."""
    options = {CONF_STATION_HOSTS: {SYNTHETIC.station_sn: "192.0.2.7"}, CONF_CLOUD_PUSH: False}
    if outcome == "unloaded":
        entry = await set_up_warm(hass, seed_warm_cache, options=options)
        await _unload(hass, entry)
    else:
        error = AuthenticationError if outcome == "no password" else CommunicationError

        async def refuse(self: EufySecurity, **kwargs: Any) -> None:
            raise error(f"{SYNTHETIC.email} refused")

        monkeypatch.setattr(EufySecurity, "async_login", refuse)
        monkeypatch.setattr(EufySecurity, "async_discover", refuse)
        entry = add_entry(hass, options=options)
        assert not await setup_entry(hass, entry)
        await hass.async_block_till_done()
    original_load = Store.async_load
    loads: list[str] = []

    async def counting_load(self: Store[Any]) -> Any:
        loads.append(self.key)
        return await original_load(self)

    monkeypatch.setattr(Store, "async_load", counting_load)
    calls, built = len(fake_cloud.calls), len(built_clients)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert data == {
        "state": state,
        "reason": reason,
        "options": {CONF_STATION_HOSTS: 1, CONF_CLOUD_PUSH: False},
    }
    assert [key for key in loads if key.startswith(DOMAIN)] == []
    assert (len(fake_cloud.calls), len(built_clients)) == (calls, built)


async def test_the_account_report_names_a_station_only_the_security_lists_name(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The library's account report, as it is: a station the house list leaves out is
    there, unserved, with its cipher state; no serial, DID or key in the download."""
    fake_cloud.security_stations = [
        security_station(_HB2_SN, did=_HB2_DID, params={CAMERA_INFO_PARAM: "5"})
    ]
    fake_cloud.security_devices = [security_device(_HB2_CAMERA_SN, station_sn=_HB2_SN)]
    fake_cloud.cipher_records = {98: {"ecc_private_key": _ECC_KEY}}
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert isinstance(data, dict)
    report = data["account_report"]
    assert isinstance(report, dict)
    assert report["stopped"] is None
    devices = {device["device_sn"]: device for device in report["devices"]}
    hb2 = devices[redact_serial(_HB2_SN)]
    assert hb2["listed_by"] == [SECURITY_STATIONS]
    assert hb2["served"] is False
    assert hb2["camera_info"] == 5
    assert devices[redact_serial(_HB2_CAMERA_SN)]["listed_by"] == [SECURITY_DEVICES]
    assert devices[redact_serial(SYNTHETIC.station_sn)]["served"] is True
    cipher_ids = [c["cipher_id"] for owner in report["ciphers"] for c in owner["ciphers"]]
    assert 98 in cipher_ids
    text = json.dumps(data)
    for secret in (_HB2_SN, _HB2_CAMERA_SN, _HB2_DID, _ECC_KEY, SYNTHETIC.station_sn):
        assert secret not in text

    await _unload(hass, entry)


async def test_a_failed_account_report_leaves_the_download_and_names_only_the_error_type(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A library error becomes the report's error type; its message is not copied."""
    entry = await set_up_warm(hass, seed_warm_cache)

    async def failing_report(*, ciphers: bool = True) -> Any:
        del ciphers
        raise CommunicationError("synthetic-message-text")

    monkeypatch.setattr(entry.runtime_data.eufy, "async_account_report", failing_report)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert isinstance(data, dict)
    assert data["account_report"] == {"error": "CommunicationError"}
    assert "stations" in data
    assert "synthetic-message-text" not in json.dumps(data)

    await _unload(hass, entry)


async def test_an_account_that_lists_no_device_still_downloads_its_account_report(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An entry whose every region lists nothing loads, and its download carries the
    report of the lists that do name the account's station."""
    fake_cloud.devices = []
    fake_cloud.security_stations = [security_station(_HB2_SN, did=_HB2_DID)]
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert isinstance(data, dict)
    assert data["stations"] == {}
    report = data["account_report"]
    assert isinstance(report, dict)
    (device,) = report["devices"]
    assert device["device_sn"] == redact_serial(_HB2_SN)
    assert device["listed_by"] == [SECURITY_STATIONS]

    await _unload(hass, entry)


def _stand_in_coordinator(serial: str, like: Any) -> Any:
    """A served station with ``serial`` and nothing to report, beside the synthetic one."""
    station = SimpleNamespace(
        serial=serial,
        model=None,
        connected=False,
        last_error=None,
        lan_path=SimpleNamespace(warnings=[]),
        local_events=like.local_events,
        # A HomeBase-like stand-in: held session, not standalone.
        is_standalone=False,
        connects_on_demand=False,
        sub_devices=[],
        devices=[],
        stats=like.stats,
        session=SimpleNamespace(unread_dump_keys=frozenset()),
        max_sessions=like.max_sessions,
        storage=None,
        # No configuration before a state read.
        config=None,
    )
    # No state read yet.
    return SimpleNamespace(station=station, data=None)


async def test_station_labels_name_the_same_station_as_the_cache_labels(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Colliding labels are numbered as the cache numbers them, not as served.

    Three stations share a redacted label. The synthetic one is served first and has
    its cipher cached. A second, whose serial sorts before it, is in the cache with
    nothing cached, so the cache calls it ``label`` and the synthetic one ``label#2``.
    A third is served but not in the cache at all. Each station block must sit under
    the label its cache flags sit under, and the uncached one under a label the
    cache does not use.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    runtime_data = entry.runtime_data
    coordinators: dict[str, Any] = runtime_data.coordinators
    synthetic = coordinators[SYNTHETIC.station_sn].station
    prefix, tail = SYNTHETIC.station_sn[:5], SYNTHETIC.station_sn[-4:]
    padding = len(SYNTHETIC.station_sn) - 9
    cached_sn = f"{prefix}{'0' * padding}{tail}"
    uncached_sn = f"{prefix}{'Z' * padding}{tail}"
    assert cached_sn < SYNTHETIC.station_sn < uncached_sn
    cache_stations = runtime_data.eufy.cache.section("stations")
    cache_stations[cached_sn] = {}
    coordinators[cached_sn] = _stand_in_coordinator(cached_sn, synthetic)
    coordinators[uncached_sn] = _stand_in_coordinator(uncached_sn, synthetic)
    try:
        data = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    finally:
        del coordinators[cached_sn], coordinators[uncached_sn]
        del cache_stations[cached_sn]

    label = redact_serial(SYNTHETIC.station_sn)
    assert isinstance(data, dict)
    stations = data["stations"]
    cached = data["cache"]["stations"]
    assert set(stations) == {label, f"{label}#2", f"{label}#3"}
    assert set(cached) == {label, f"{label}#2"}
    for key in cached:
        is_synthetic = stations[key]["model"] == "T8030"
        assert cached[key]["cipher_cached"] is is_synthetic, key
    assert stations[f"{label}#3"]["model"] is None

    await _unload(hass, entry)
