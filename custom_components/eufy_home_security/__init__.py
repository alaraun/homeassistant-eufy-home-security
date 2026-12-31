"""The Anker eufy Home Security integration: one config entry per eufy account."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Iterable, Mapping
from functools import partial
from types import MappingProxyType
from typing import Any, Final, NamedTuple, TypedDict

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_EMAIL, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback, split_entity_id
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.event import (
    async_track_entity_registry_updated_event,
    async_track_time_interval,
)
from homeassistant.helpers.typing import ConfigType

from eufy_home_security import (
    AuthenticationError,
    CloudDevice,
    DeviceListFetched,
    EufySecurityError,
    LoginNeed,
    PtzAction,
    RateLimitedError,
    Reach,
    SessionReplacedError,
    Station,
    StationState,
    async_forget_account,
    entity_unique_id,
    redact_serial,
)
from eufy_home_security import Event as LibraryEvent
from eufy_home_security.devices import model_for_serial
from eufy_home_security.mqtt.account import EufyMqttAccount

from . import (
    card,
    chimes,
    detections,
    errors,
    history,
    homebase,
    mac_address,
    mode_actions,
    preset_upload,
    quick_responses,
    recording_match,
    recording_plays,
    recordings,
    runtime,
    session_probe,
    settings_layout,
    small_images,
    stale_devices,
    station_recordings,
    still_cache,
    streaming,
    talkback,
    waiting_countries,
)
from .const import (
    ACCOUNT_DEVICE_NAME,
    BATTERY_KEY,
    BATTERY_TEMPERATURE_KEY,
    CAPTURE_LIVE_IMAGE_KEY,
    CHARGING_KEY,
    CONF_CAMERA_IMAGE,
    CONF_CLOUD_PUSH,
    CONF_EVENT_VIDEOS,
    CONF_FULL_RESOLUTION_CAPTURE,
    CONF_LIVE_SNAPSHOT,
    CONF_REFRESH_KEYFRAME,
    CONF_SCAN_REGIONS,
    CONF_WEBRTC_STATIONS,
    DEFAULT_PRESET_KEY,
    DEFAULT_REFRESH_KEYFRAME,
    DOMAIN,
    LIVE_PRESET_KEY,
    LIVE_ZOOM_KEY,
    MAX_REFRESH_KEYFRAME,
    PAN_LEFT_KEY,
    PAN_RIGHT_KEY,
    REFRESH_PRESETS_KEY,
    SAVE_VIEW_KEY,
    SIREN_KEY,
    SOLAR_CHARGING_KEY,
    SOLAR_INTENSITY_KEY,
    TILT_DOWN_KEY,
    TILT_UP_KEY,
    WORKING_DAYS_KEY,
)
from .coordinator import StationCoordinator
from .entity import device_block
from .events import EventRouter
from .presets import PresetManager, preset_capture_key, preset_image_key
from .runtime import EufyConfigEntry
from .settings import (
    SettingEntitySpec,
    is_per_mode_entity,
    is_setting_row,
    offered_only_without_parent,
    setting_specs,
)
from .snapshots import SnapshotManager, camera_image_mode
from .storage import StorageCoordinator
from .streaming import StreamManager

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.COVER,
    Platform.EVENT,
    Platform.IMAGE,
    Platform.LIGHT,
    Platform.LOCK,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SIREN,
    Platform.SWITCH,
    Platform.TEXT,
    Platform.UPDATE,
]


class _SwVersion(TypedDict, total=False):
    """``sw_version`` for ``DeviceRegistry.async_get_or_create``; absent keeps the row's."""

    sw_version: str | None


class _DisabledBy(TypedDict, total=False):
    """``disabled_by`` for ``EntityRegistry.async_get_or_create``; absent applies the default."""

    disabled_by: er.RegistryEntryDisabler | None


def _log_station_not_up(serial: str, error: BaseException) -> None:
    """One WARNING for a station that did not come up, by redacted serial only."""
    _LOGGER.warning(
        "Station %s did not come up (%s); its entities stay unavailable while the "
        "eufy library keeps reconnecting to it",
        redact_serial(serial),
        type(error).__name__,
    )


def _async_register_devices(
    hass: HomeAssistant, entry: EufyConfigEntry, stations: Iterable[Station]
) -> None:
    """Register each station, then each of its cameras and sensors under it.

    Takes the account client's stations rather than the client: only runtime.py
    may name ``EufySecurity``.

    Every device is identified by its own serial, never by (station, channel): a
    camera moved to another HomeBase keeps its serial, so its history survives,
    while its channel and station change. Nothing here reads the station's
    parameter dump, so a slot the dump lists never becomes a device.

    The station is registered first because its ``DeviceEntry`` is the parent:
    sub-devices link with ``via_device_id``, since ``DeviceInfo["via_device"]`` is
    deprecated since 2026.8 (helpers/device_registry.py, ``async_get_or_create``).
    Every device's ``model`` is the unit's product name
    (``CloudDevice.model_name``, None for a model the library does not name) and ``model_id`` the
    serial prefix (``CloudDevice.model_id``, set for every model). ``sw_version`` is the
    cloud list's for a new row only; :func:`_async_track_firmware` keeps it at the
    station's report, which a reload with the station down must not undo.
    No row is registered with its MAC address: ``mac_address`` adds it to the rows after.
    """
    device_registry = dr.async_get(hass)

    def first_version(serial: str, cloud: str | None) -> _SwVersion:
        known = device_registry.async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
        return {"sw_version": cloud} if known is None else {}

    for station in stations:
        parent = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, station.serial)},
            manufacturer="eufy",
            name=station.name,
            model=station.device.model_name,
            model_id=station.device.model_id,
            serial_number=station.serial,
            **first_version(station.serial, station.device.main_sw_version),
        )
        for sub in station.sub_devices:
            if not sub.device_sn:
                # No serial, no identity: an id built from anything else would not
                # survive the device moving.
                continue
            device_registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={(DOMAIN, sub.device_sn)},
                manufacturer="eufy",
                name=sub.name,
                model=sub.model_name,
                model_id=sub.model_id,
                serial_number=sub.device_sn,
                **first_version(sub.device_sn, sub.main_sw_version),
                via_device_id=parent.id,
            )


@callback
def _async_register_lock_devices(
    hass: HomeAssistant, entry: EufyConfigEntry, locks: Iterable[CloudDevice]
) -> None:
    """Register each lock no station of the entry serves (``runtime.station_less_locks``)
    as a device of its own: no station to link to, so no ``via_device_id``. The fields are
    :func:`_async_register_devices`', but ``sw_version`` is the device list's at every
    setup: no station reports a newer firmware for such a lock.
    """
    device_registry = dr.async_get(hass)
    for lock in locks:
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, lock.device_sn)},
            manufacturer="eufy",
            name=lock.name,
            model=lock.model_name,
            model_id=lock.model_id,
            serial_number=lock.device_sn,
            sw_version=lock.main_sw_version,
        )


@callback
def _async_track_firmware(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinator: StationCoordinator
) -> None:
    """Keep the device rows' ``sw_version`` at the firmware the station reports.

    The cloud list's version goes stale between list refreshes. Each state sets the
    station's row from ``StationState.firmware`` and each paired device's row from its
    ``SubDeviceState.firmware``. Both fall back to the cloud record in the library,
    the source of the registration's value; a device without a block keeps its row.
    Called once the station's first refresh ran (or failed): a station not up then
    gets its rows from its first later state.
    """
    registry = dr.async_get(hass)
    station = coordinator.station

    @callback
    def _sync() -> None:
        data: StationState | None = coordinator.data
        if data is None:
            return
        versions = {station.serial: data.firmware}
        for sub in station.sub_devices:
            block = device_block(data, sub.device_sn) if sub.device_sn else None
            if block is not None:
                versions[sub.device_sn] = block.firmware
        for serial, version in versions.items():
            row = registry.async_get_device_by_identifier((DOMAIN, serial), entry.entry_id)
            if row is not None and row.sw_version != version:
                registry.async_update_device(row.id, sw_version=version)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the bundled dashboard cards, keep their resources current, and register the
    websocket commands (station recordings, preset pictures, settings layout, HomeBase
    and arming groups), the thumbnail view and the ``play_quick_response`` and
    ``set_mode_actions`` actions."""
    del config  # config entries only
    await card.async_setup_card(hass)
    station_recordings.async_setup(hass)
    history.async_setup(hass)
    preset_upload.async_setup(hass)
    talkback.async_setup(hass)
    settings_layout.async_setup(hass)
    homebase.async_setup(hass)
    quick_responses.async_setup(hass)
    mode_actions.async_setup(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EufyConfigEntry) -> bool:
    """Set up an account: log in from the cache, build its stations, start their sessions.

    The password is ``None``: the library logs in with the one the config flow's
    login cached, and a warm cache needs no sign-in and no device fetch to build. The
    library's start then fetches the device list once for an account with an on-demand
    station or a lock no station serves.
    """
    # Each attempt re-evaluates the stations' stamps and keys: an attempt that raised
    # a mismatch or cipher issue and then failed was never unloaded.
    errors.delete_reload_scoped_issues(hass, entry)
    # A card file changed by an update takes effect on this entry's (re)load.
    await card.async_sync_card_resource(hass)
    registry = dr.async_get(hass)
    # A shared station must not move to another account just because its
    # device has been disabled by the user.
    disabled_serials = frozenset(
        serial
        for account_entry in hass.config_entries.async_entries(DOMAIN)
        for device in dr.async_entries_for_config_entry(registry, account_entry.entry_id)
        if device.disabled_by is dr.DeviceEntryDisabler.USER
        for domain, serial in device.identifiers
        if domain == DOMAIN
    )
    eufy = runtime.build_client(
        hass,
        entry.data[CONF_EMAIL],
        None,
        claims=runtime.station_claims(hass),
        stations=lambda device: (
            None if device.is_standalone and device.device_sn in disabled_serials else Reach.LOCAL
        ),
        max_sessions=runtime.session_budget(entry.options),
        scan_regions=entry.options.get(CONF_SCAN_REGIONS, False) is True,
        country=runtime.login_countries(hass, entry.options),
        local_networks=await runtime.async_local_networks(hass),
        rtc=entry.options.get(CONF_WEBRTC_STATIONS, False) is True,
        station_hosts=runtime.station_hosts(entry.options),
    )
    # The cloud push start, once setup has started it (below).
    push_start: list[asyncio.Task[None]] = []
    # The MQTT account of the entry's MQTT locks, once setup has started one (below).
    lock_mqtt: list[EufyMqttAccount] = []

    async def _async_close() -> None:
        """End the push start first, so no listener starts after the close; stop the
        locks' MQTT account; then close.

        Home Assistant waits ten seconds for this and removes the entry regardless, so a
        slower close forgets the account again after its save."""
        for task in push_start:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        while lock_mqtt:
            await runtime.async_stop_lock_mqtt(lock_mqtt.pop())
        await eufy.async_close()
        await runtime.async_forget_unused_account(hass, entry.data[CONF_EMAIL])

    # Unload callbacks also run when setup fails part way.
    entry.async_on_unload(_async_close)

    stop_fired = False

    async def _async_close_at_stop(_: Event) -> None:
        """Close the client when Home Assistant stops.

        HA does not unload config entries at shutdown, so the unload callback
        above never runs then; without this the station sessions die with no
        protocol close and the cache is not saved.
        """
        nonlocal stop_fired
        stop_fired = True
        await _async_close()

    waiting = waiting_countries.WaitingCountries(
        hass,
        entry,
        eufy.async_cloud_status,
        partial(runtime.ended_countries, eufy, runtime.login_countries(hass, entry.options)),
        partial(runtime.listed_countries_signed_in, eufy),
    )
    entry.async_on_unload(waiting.async_close)

    @callback
    def _on_list_fetched(event: LibraryEvent) -> None:
        """eufy accepts the session of each sign-in scope that answered the list."""
        scopes = eufy.device_list_scopes
        if isinstance(event, DeviceListFetched) and scopes is not None:
            errors.session_list_fetched(hass, entry, scopes)
            waiting.async_list_fetched()

    # From the start: setup itself may fetch the list.
    entry.async_on_unload(eufy.subscribe(_on_list_fetched))

    remove_stop_listener = hass.bus.async_listen_once(
        EVENT_HOMEASSISTANT_STOP, _async_close_at_stop
    )

    @callback
    def _remove_stop_listener() -> None:
        """Remove the stop listener unless it fired: a fired one-shot is already gone."""
        if not stop_fired:
            remove_stop_listener()

    entry.async_on_unload(_remove_stop_listener)

    try:
        await eufy.async_login()
    except AuthenticationError as err:
        # No password cached (the library raises without contacting the cloud), or
        # eufy rejected the cached one (the library drops it). Either way only the
        # user can supply a new one: reauth, never a retry. A sign-in eufy itself refused
        # (HTTP 401) goes there too: it gave no session, so a retry would sign in again.
        errors.clear_session_refused_issue(hass, entry)
        # Home Assistant's own start of it, on the raise, finds this one.
        errors.start_reauth(hass, entry, err, eufy.cloud.cloud_status())
        raise errors.auth_failed(err) from err
    except (SessionReplacedError, RateLimitedError) as err:
        # Kicked out or throttled (a plain RateLimitedError too): show
        # it as a repair issue and carry on from the cache, so local control keeps
        # working. Nothing here logs in again.
        errors.raise_cloud_issue(hass, entry, err)
    except EufySecurityError as err:
        # A cloud outage: the cached account still serves the stations.
        _LOGGER.warning(
            "The eufy cloud is unavailable at setup (%s); setup continues from the cached account",
            type(err).__name__,
        )
    else:
        # The login-limited issue went with the setup's start and is raised again
        # only by a sign-in the library cannot send (the branch above).
        errors.clear_session_replaced_issue(hass, entry)
    # The library's session-replaced latch is persisted in the account store, while a
    # repair issue is not (issue_registry: is_persistent defaults to False). So
    # whichever path the login block took, the SessionReplacedError branch above or
    # a login that neither raised nor cleared the latch, a latched store shows its
    # fixable issue after every setup. A successful login cannot
    # leave the latch set (the library raises on it or, with force, clears it), so
    # this never fights clear_session_replaced_issue in the else branch. Nothing here logs
    # in: the issue's fix and Reconfigure are the user's two deliberate paths.
    # Read through the cloud status, which loads the account store first.
    if (await eufy.async_cloud_status()).login_need is LoginNeed.REPLACED:
        errors.raise_session_replaced_issue(hass, entry)
    try:
        # Every login scope once after the login country changed (options) or the
        # pending-invitations fix; otherwise the cached list or the usual refresh.
        await eufy.async_discover(rescan_regions=runtime.take_rescan_at_setup(hass, entry.entry_id))
    except EufySecurityError as err:
        # No cached device list either (a cold cache): only now is the entry not ready.
        # With the session refused too (SessionRejectedError) each retry asks for the list
        # once on the kept session, and only the library signs in, after its own wait; for
        # an account with e-mailed codes it never does, and the repair offers a sign-in.
        if errors.is_session_refusal(err):
            errors.sync_session_refused_issue(hass, entry, err)
        raise errors.cache_unavailable(err) from err
    errors.sync_no_devices_issue(hass, entry, (await eufy.async_cloud_status()).regions)
    errors.sync_skipped_devices_issues(hass, entry, eufy.skipped_devices)
    await waiting.async_sync()
    entry.async_on_unload(
        async_track_time_interval(hass, waiting.async_check, waiting_countries.CHECK_INTERVAL)
    )
    # A shared home or device shows only once its invitation is accepted. Read on a reload the user
    # started, when the account lists no station, or when this setup fetched the list anyway;
    # otherwise (a warm setup builds from the cached list), and when the read fails, the invitations
    # last read stand, and a read that misses a scope keeps those of that scope
    # (runtime.listed_invites). The request is taken first, so it is used up by this setup whatever
    # else holds.
    invites = None
    if (
        runtime.take_invites_at_setup(hass, entry.entry_id)
        or not eufy.stations
        or eufy.device_list_source == "fetched"
    ):
        invites = await runtime.async_read_invites(hass, entry.entry_id, eufy)
    if invites is None:
        invites = runtime.last_invites(hass, entry.entry_id)
    errors.sync_pending_invites_issue(hass, entry, invites)

    coordinators: dict[str, StationCoordinator] = {
        serial: StationCoordinator(hass, entry, station)
        for serial, station in eufy.stations.items()
    }
    # Each station's storage record, on a schedule of its own (see storage.py). Not for
    # a station that connects on demand: a storage read is a P2P command, every
    # command wakes a battery device, and a 30-minute timer would wake it 48 times a
    # day. It gets no storage entities (storage.forget_unscheduled removes earlier rows);
    # every consumer of this dict tolerates a station missing from it.
    storage: dict[str, StorageCoordinator] = {
        serial: StorageCoordinator(hass, entry, station)
        for serial, station in eufy.stations.items()
        if not station.connects_on_demand
    }
    for serial, station in eufy.stations.items():
        if station.connects_on_demand:
            _LOGGER.debug(
                "No storage schedule for on-demand %s: a read would wake it",
                redact_serial(serial),
            )
    # Live video. The view is registered once per Home Assistant
    # instance, not once per entry: hass.http.register_view has no unregister, and a
    # second account must not add a duplicate route.
    streaming.async_register_view(hass)
    stream_manager = StreamManager(hass, entry)
    entry.async_on_unload(stream_manager.async_stop)
    # One broadcast per streamable camera. This opens nothing: constructing a broadcast
    # costs no session, no wake and no task, and the camera opens only when something
    # connects to its URL. Unload callbacks run last-in first-out and
    # eufy.async_close was registered first, so every broadcast is closed before the
    # sessions die.
    for coordinator in coordinators.values():
        for device_sn, kind in detections.paired_device_kinds(coordinator.station).items():
            if detections.has_detection_entities(kind) and detections.has_live_stream(
                coordinator.station, device_sn
            ):
                stream_manager.async_add_camera(coordinator.station, device_sn)
    # Each camera's still, one media worker per station. Stopped at unload,
    # before the client closes (unload callbacks run last-in first-out). Both take the
    # stream manager's yield hook as a callable, so a capture can end the live view on
    # the station's media slot without either module importing streaming.py.
    # The stills shown before the last stop, read before any entity or detection can
    # read or replace one; stills of unpaired devices are deleted.
    cache = still_cache.StillCache(hass, entry)
    small_images.async_register_view(hass)
    cached = await cache.async_load(
        {
            device_sn
            for coordinator in coordinators.values()
            for device_sn in detections.paired_device_kinds(coordinator.station)
        }
    )
    # Every shown still also as a dated file in the media folder, when kept at all; a
    # repair issue names the folder if the container would lose it.
    event_history = history.EventHistory(
        hass,
        entry,
        days=history.kept_days(entry.options),
        # The devices camera.py adds a camera entity for.
        cameras=(
            device_sn
            for coordinator in coordinators.values()
            for device_sn, kind in detections.paired_device_kinds(coordinator.station).items()
            if detections.has_detection_entities(kind)
        ),
    )
    persistent = not event_history.enabled or await hass.async_add_executor_job(
        history.media_is_persistent, event_history.root
    )
    errors.sync_media_not_persistent_issue(
        hass, entry, None if persistent else str(history.media_dir(hass))
    )
    event_history.async_start()
    refresh_keyframe = entry.options.get(CONF_REFRESH_KEYFRAME, DEFAULT_REFRESH_KEYFRAME)
    if type(refresh_keyframe) is not int or not 1 <= refresh_keyframe <= MAX_REFRESH_KEYFRAME:
        refresh_keyframe = DEFAULT_REFRESH_KEYFRAME
    snapshots = SnapshotManager(
        hass,
        entry,
        live_snapshot=bool(entry.options.get(CONF_LIVE_SNAPSHOT, False)),
        full_resolution_capture=bool(entry.options.get(CONF_FULL_RESOLUTION_CAPTURE, False)),
        camera_image=camera_image_mode(entry.options.get(CONF_CAMERA_IMAGE)),
        refresh_keyframe=refresh_keyframe,
        yield_media=stream_manager.async_yield_media,
        slot_view=stream_manager.slot_view,
        cache=cache,
        history=event_history,
        push_image=eufy.async_push_image,
    )
    snapshots.async_restore(cached)
    entry.async_on_unload(snapshots.async_stop)
    # Each pan/tilt camera's preset images. Nothing is read here:
    # the platforms build from the cached slots, and no preset read or capture ever
    # runs at setup.
    presets = PresetManager(
        hass,
        entry,
        yield_media=stream_manager.async_yield_media,
        cache=cache,
        history=event_history,
    )
    presets.async_restore(cached)
    entry.async_on_unload(presets.async_stop)
    # The record of recordings stored in the history, shared by the sync and the
    # fetch on request. With the sync off, its mark goes, so switching it on again
    # syncs only recordings from then on.
    stored_recordings = recordings.StoredRecordings(hass, entry, event_history)
    await stored_recordings.async_load()
    sync_videos = event_history.enabled and entry.options.get(CONF_EVENT_VIDEOS, False) is True
    if not sync_videos:
        stored_recordings.clear_since()
    # Each HomeBase recording as a video in the history, with the option on; never a
    # standalone camera, which keeps no recordings on a station.
    recording_manager = (
        recordings.RecordingManager(hass, entry, stored_recordings, eufy.stations.values())
        if sync_videos
        else None
    )
    # Each detection whose push names no recording: its trigger frame and its copy.
    matches = recording_match.RecordingMatcher(hass, entry, snapshots, recording_manager)
    cloud_push = entry.options.get(CONF_CLOUD_PUSH, False) is True
    router = EventRouter(
        hass,
        entry,
        coordinators,
        storage,
        snapshots,
        presets,
        recording_manager,
        cloud_push=cloud_push,
        matches=matches,
    )
    # The push-not-running issue goes with the entry: registered before the
    # subscription below, so it runs after the router has unsubscribed and before the
    # client's close. With the option off, one left by an earlier setup goes now.
    entry.async_on_unload(lambda: errors.sync_push_issue(hass, entry, running=True))
    if not cloud_push:
        errors.sync_push_issue(hass, entry, running=True)
    # Before the sessions start, so a ConnectionChanged or GuardModeChanged emitted
    # during the first start is not missed. Unload callbacks run last-in first-out,
    # so this unsubscribes before the client above is closed.
    entry.async_on_unload(eufy.subscribe(router.handle))

    # "First-ever setup": no device of this entry was registered
    # before this attempt registers them.
    first_ever = not dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    _async_register_devices(hass, entry, eufy.stations.values())
    # The locks no station of this entry serves that its client serves over MQTT; a lock
    # another entry's account serves is not among them (the library's claims decide).
    station_less_locks = runtime.station_less_locks(eufy)
    _async_register_lock_devices(hass, entry, station_less_locks)
    # The account's own service device, which carries the "Refresh device list"
    # button. Identified by the entry id: the entry's unique id is the e-mail
    # address, which must never become an identifier. This is the device row's one
    # writer; the button's DeviceInfo carries the identifier only.
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        entry_type=dr.DeviceEntryType.SERVICE,
        manufacturer="eufy",
        name=ACCOUNT_DEVICE_NAME,
    )
    # Also from the cache: the library caches only a whole list and leaves out the
    # devices of a scope no longer in use.
    _LOGGER.debug("Device list from %s", eufy.device_list_source)
    stale_devices.async_remove_unlisted(hass, entry, runtime.listed_serials(eufy))
    errors.sync_push_needed_issue(
        hass,
        entry,
        (coordinator.station for coordinator in coordinators.values()),
        cloud_push=cloud_push,
    )
    # From the record the last run kept; each link's ConnectionChanged decides again.
    errors.sync_lan_reply_blocked_issue(
        hass, entry, (coordinator.station for coordinator in coordinators.values())
    )

    start_errors = await eufy.async_start(p2p=True, push=False)

    came_up = 0
    for serial, coordinator in coordinators.items():
        start_error = start_errors.get(serial)
        if start_error is not None:
            # Its supervisor keeps reconnecting in the background; refreshing it now
            # would fail the whole entry. ConnectionChanged(True) reads it.
            # Unavailable without a second log line: the WARNING is the one.
            _log_station_not_up(serial, start_error)
            coordinator.async_mark_not_up(start_error)
            continue
        try:
            await coordinator.async_config_entry_first_refresh()
        except ConfigEntryNotReady as err:
            _log_station_not_up(serial, err.__cause__ or err)
            continue
        came_up += 1

    # One fixable issue per station whose key keeps being rejected, from
    # either source: the start result, or Station.last_error after a failed first
    # refresh. Raised before the first-setup decision, so a not-ready first setup shows it.
    errors.raise_key_rejected_issues(hass, entry, eufy.stations.values(), start_errors)

    if coordinators and not came_up and first_ever:
        # Only a brand-new entry waits for a station; a known one loads unavailable.
        raise errors.no_station_started(len(coordinators))

    # After the first refreshes: a first coordinator listener arms the poll timer, which
    # must not run while the stations start.
    for coordinator in coordinators.values():
        _async_track_firmware(hass, entry, coordinator)

    # From here on connection events drive availability. Every connection
    # event until now had its availability part ignored, so each station is caught up
    # from where its session stands now. Nothing here reaches the cloud: a
    # read goes to a session that is up, and a lost one is only marked.
    router.async_follow_availability()
    for coordinator in coordinators.values():
        if coordinator.station.connects_on_demand:
            # An on-demand station holds no session between commands, so it is not
            # connected after a good start. That is neither a drop to mark nor a late
            # start to read: its availability is its cached state (library guide).
            _LOGGER.debug(
                "On-demand %s left out of the post-start availability catch-up",
                redact_serial(coordinator.station.serial),
            )
            continue
        connected = coordinator.station.connected
        if connected and not coordinator.last_update_success:
            # Did not start, or its first read failed, and it is up now: read it
            # once. A station that came up was just read, so it is not read again.
            entry.async_create_background_task(
                hass,
                coordinator.async_request_refresh(),
                name=f"{DOMAIN} refresh after a late start",
            )
        elif not connected and coordinator.last_update_success:
            # Came up, then dropped during setup: unavailable now, not at the next
            # poll. One ERROR line by redacted name, as a drop after setup logs.
            coordinator.async_set_update_error(errors.connection_lost_at_setup())

    plays = recording_plays.RecordingPlays(hass, entry)
    entry.async_on_unload(plays.async_stop)
    # An MQTT connection only for an account with a lock the library commands over it:
    # a lock of a built station, or one no station of the entry serves.
    mqtt_locks = tuple(lock.device_sn for lock in station_less_locks)
    mqtt_account = runtime.start_lock_mqtt(
        hass,
        entry,
        eufy,
        (
            *(
                device_sn
                for coordinator in coordinators.values()
                for device_sn, device in detections.paired_devices(coordinator.station).items()
                if detections.has_lock(device_sn, device.product_code)
            ),
            *mqtt_locks,
        ),
    )
    if mqtt_account is not None:
        lock_mqtt.append(mqtt_account)
    entry.runtime_data = runtime.EufyRuntimeData(
        eufy=eufy,
        coordinators=coordinators,
        router=router,
        storage=storage,
        snapshots=snapshots,
        presets=presets,
        streaming=stream_manager,
        history=event_history,
        recordings=recording_manager,
        station_recordings=station_recordings.StationRecordings(hass, stored_recordings, plays),
        lock_mqtt=mqtt_account,
        recording_matches=matches,
        mqtt_locks=mqtt_locks,
        chimes=chimes.account_chimes(c.station for c in coordinators.values()),
    )
    _async_migrate_renamed_setting_rows(hass, entry, coordinators.values())
    _async_move_lamp_switch_rows(hass, entry, coordinators.values())
    _async_forget_moved_setting_entities(hass, entry, coordinators.values())
    _async_forget_dropped_setting_entities(hass, entry, coordinators.values())
    _async_forget_parentless_setting_entities(hass, entry, coordinators.values())
    _async_forget_per_mode_entities(hass, entry)
    _async_forget_battery_entities(hass, entry, coordinators.values())
    _async_forget_siren_entities(hass, entry, coordinators.values())
    _async_forget_save_view_entities(hass, entry, coordinators.values())
    _async_forget_capture_live_entities(hass, entry, coordinators.values())
    _async_forget_pan_tilt_entities(hass, entry, coordinators.values())
    _async_forget_chime_entities(hass, entry, coordinators.values())
    _async_follow_variants_in_use(hass, entry, coordinators.values())
    _async_enable_status_rows(hass, entry, coordinators.values())
    known = {
        row.entity_id
        for row in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_mark_new_variant_rows(hass, entry, coordinators.values(), known)
    async_sync_variant_reset_issue(hass, entry, coordinators.values())
    for serial, storage_coordinator in storage.items():
        if coordinators[serial].station.connected:
            # The first storage read, as a task so a slow or failed one never holds
            # up setup; the storage platforms add their entities when it lands. A
            # tracked task rather than a background one: Home Assistant waits for it
            # like the rest of the entry's start, and it is one short read. A station
            # that is down now is read when it reconnects.
            entry.async_create_task(
                hass,
                storage_coordinator.async_refresh(),
                name=f"{DOMAIN} first storage read",
            )
    if recording_manager is not None:
        # The stored record ids load before any detection can schedule a pass; the
        # first pass waits a minute, so setup itself queries no station history.
        await recording_manager.async_start()
    # Only now do the entities listen on their signals: an event before this went to
    # the fallback bus event rather than to nobody.
    router.async_start_consuming()
    # The router checks again on each mode or table change from here on.
    errors.sync_mode_holds_detections_issue(
        hass, entry, (coordinator.station for coordinator in coordinators.values())
    )
    if cloud_push:
        # Only now, so a detection it delivers reaches listening entities. In the
        # background: a start can take its whole deadline, and a failed one is
        # retried until it listens. Unload cancels it.
        push_start.append(
            entry.async_create_background_task(
                hass, runtime.async_run_push(eufy), name=f"{DOMAIN} cloud push start"
            )
        )
    # Scheduled last: entry.runtime_data exists before the first
    # tick can read it, and a setup that failed part way arms no probe. The 60 s first
    # delay keeps the probe's read out of setup.
    session_probe.async_start_session_probe(hass, entry)
    mac_address.async_follow_device_list(hass, entry)

    @callback
    def _async_device_disabled(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        """Rebuild the entry when a served standalone device is disabled: a built standalone
        station, or a lock on its own served over MQTT because its station is skipped (the
        station selection leaves both out once disabled)."""
        if event.data["action"] != "update" or "disabled_by" not in event.data["changes"]:
            return
        device = registry.async_get(event.data["device_id"])
        if device is None or device.disabled_by is not dr.DeviceEntryDisabler.USER:
            return
        listed = eufy.listed_devices
        if any(
            domain == DOMAIN
            and (
                (serial in coordinators and coordinators[serial].station.is_standalone)
                or (serial in mqtt_locks and serial in listed and listed[serial].is_standalone)
            )
            for domain, serial in device.identifiers
        ):
            router.async_reload_soon("standalone device disabled")

    entry.async_on_unload(
        hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, _async_device_disabled)
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EufyConfigEntry) -> bool:
    """Unload the platforms; the on-unload close shuts the account's client.

    A successful unload deletes the entry's account-id-mismatch and cipher-unavailable
    issues, so a reload re-evaluates each station's stamps and asks for its key again
    (an ignored cipher-unavailable issue stays, see ``errors.delete_reload_scoped_issues``);
    with the entry disabled, the session-refused, waiting-country, setting-version reset and
    LAN-reply-blocked issues too (a disabled entry never decides them again).
    A reconnect never clears a mismatch issue: the library reports a mismatch at
    most once per connection.
    """
    # First, before the entities stop listening: from here on events go to the
    # fallback bus event.
    router = entry.runtime_data.router
    router.async_stop_consuming()
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await talkback.async_stop_entry(hass, entry.entry_id)
        errors.delete_reload_scoped_issues(hass, entry)
        if entry.disabled_by is not None:
            errors.clear_session_refused_issue(hass, entry)
            waiting_countries.delete_issue(hass, entry.entry_id)
            errors.delete_variant_reset_issue(hass, entry)
            errors.delete_lan_reply_blocked_issue(hass, entry)
    else:
        # The entry stays loaded with its entities listening: without this every
        # later push would go to the fallback bus event until a restart.
        router.async_start_consuming()
    return unloaded


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: EufyConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Let the user delete a device the account's device list no longer names.

    Refused while the entry is not loaded: without a device list nothing is known gone.
    """
    if entry.state is not ConfigEntryState.LOADED:
        return False
    return stale_devices.unlisted(
        entry.entry_id, device, runtime.listed_serials(entry.runtime_data.eufy)
    )


# Every platform a setting entity can be built on (settings.setting_platform, and a
# lamp's on/off setting as a light: settings.setting_specs).
_SETTING_DOMAINS: frozenset[str] = frozenset(
    {
        Platform.LIGHT,
        Platform.SWITCH,
        Platform.SELECT,
        Platform.NUMBER,
        Platform.TEXT,
        Platform.SENSOR,
        Platform.BINARY_SENSOR,
    }
)


# The registry option keys that hold an entity's voice assistant exposure.
_ASSISTANTS: Final = ("conversation", "cloud.alexa", "cloud.google_assistant")

# Home Assistant's Switch as X helper: its domain, its entities' platform, and the option of
# its config entry naming the wrapped switch (entity id or registry id).
_SWITCH_AS_X: Final = "switch_as_x"
_SWITCH_AS_X_SOURCE: Final = "entity_id"
# Helper states in which Home Assistant removes the helper with the switch it wraps (its
# source listener is registered before its platforms are set up).
_HELPER_REMOVED_WITH_SWITCH: Final = frozenset(
    {ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS}
)


def _switch_as_x_wrapper(
    hass: HomeAssistant, registry: er.EntityRegistry, switch: er.RegistryEntry
) -> er.RegistryEntry | None:
    """The first Switch as X light wrapping ``switch``, else the first Switch as X entity
    wrapping it, or None."""
    found: er.RegistryEntry | None = None
    for helper in hass.config_entries.async_entries(_SWITCH_AS_X):
        if helper.options.get(_SWITCH_AS_X_SOURCE) not in (switch.entity_id, switch.id):
            continue
        for wrapper in er.async_entries_for_config_entry(registry, helper.entry_id):
            if wrapper.platform != _SWITCH_AS_X:
                continue
            if wrapper.domain == Platform.LIGHT:
                return wrapper
            found = found or wrapper
    return found


def _async_move_lamp_switch_rows(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Register a lamp's light row with the user's settings of the lamp's switch row.

    For each light this setup builds that has no light row yet while this entry has a switch
    row of the same unique id: the light row is created with the switch row's object id
    (``switch.garden_lamp`` -> ``light.garden_lamp``; Home Assistant appends ``_2`` when
    another light holds it), name, icon, area and labels (without deleted ones), aliases and
    voice assistant exposure (that of the Switch as X entity wrapping the switch, when there
    is one), and its hidden mark when the user set it. An enabled switch row gives an
    enabled light row, also with the entry's preference to disable new entities; a switch
    row the user disabled gives a disabled one; any other disabled mark leaves the light's
    own default. The switch row is left to :func:`_async_forget_moved_setting_entities`.
    Logs one INFO line per moved row with the id the light row got. A Switch as X light
    wrapping the switch, of a helper loaded or being set up, gives its place to the light
    row once Home Assistant removes it (:func:`_async_take_place_of_wrapper`).
    """
    registry = er.async_get(hass)
    for coordinator in coordinators:
        station = coordinator.station
        for spec in setting_specs(station):
            # Set exactly when the spec is built on the light platform.
            light = spec.light
            if light is None:
                continue
            unique_id = entity_unique_id(spec.device_sn or station.serial, spec.key)
            if registry.async_get_entity_id(Platform.LIGHT, DOMAIN, unique_id) is not None:
                continue
            switch_id = registry.async_get_entity_id(Platform.SWITCH, DOMAIN, unique_id)
            old = registry.async_get(switch_id) if switch_id is not None else None
            if old is None or old.config_entry_id != entry.entry_id:
                continue
            # None is explicit: leaving disabled_by out applies the entry's disable-new preference.
            disabled: _DisabledBy = {}
            if old.disabled_by is None or old.disabled_by is er.RegistryEntryDisabler.USER:
                disabled["disabled_by"] = old.disabled_by
            elif not spec.enabled_by_default:
                disabled["disabled_by"] = er.RegistryEntryDisabler.INTEGRATION
            new = registry.async_get_or_create(
                Platform.LIGHT,
                DOMAIN,
                unique_id,
                config_entry=entry,
                device_id=old.device_id,
                object_id_base=light.name,
                original_name=light.name,
                suggested_object_id=split_entity_id(old.entity_id)[1],
                **disabled,
                hidden_by=(
                    er.RegistryEntryHider.USER
                    if old.hidden_by is er.RegistryEntryHider.USER
                    else None
                ),
            )
            area_id, labels = _existing_area_and_labels(hass, old)
            registry.async_update_entity(
                new.entity_id,
                name=old.name,
                icon=old.icon,
                area_id=area_id,
                labels=labels,
                aliases=list(old.aliases),
            )
            # A Switch as X helper moves the switch's exposure to its own entity.
            wrapper = _switch_as_x_wrapper(hass, registry, old)
            _async_copy_exposure(registry, wrapper or old, new.entity_id)
            redacted = redact_serial(spec.device_sn or station.serial)
            _LOGGER.info(
                "Lamp of %s: %s moved to %s with its name, area, labels, visibility and "
                "voice assistant exposure",
                redacted,
                old.entity_id,
                new.entity_id,
            )
            if wrapper is not None and wrapper.domain == Platform.LIGHT:
                helper = hass.config_entries.async_get_entry(wrapper.config_entry_id or "")
                if helper is not None and helper.state in _HELPER_REMOVED_WITH_SWITCH:
                    _async_take_place_of_wrapper(hass, entry, new.id, wrapper, redacted)


def _existing_area_and_labels(
    hass: HomeAssistant, row: er.RegistryEntry
) -> tuple[str | None, set[str]]:
    """``row``'s area and labels without deleted ones: from Home Assistant 2026.12
    ``async_update_entity`` raises ``ValueError`` for one that does not exist."""
    area_id = row.area_id
    if area_id is not None and ar.async_get(hass).async_get_area(area_id) is None:
        area_id = None
    return area_id, row.labels - lr.async_get_missing_label_ids(hass, row.labels)


def _async_copy_exposure(registry: er.EntityRegistry, source: er.RegistryEntry, to: str) -> None:
    """Store ``source``'s voice assistant exposure on entity ``to``."""
    for assistant in _ASSISTANTS:
        if assistant in source.options:
            registry.async_update_entity_options(to, assistant, dict(source.options[assistant]))


def _async_take_place_of_wrapper(
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    light_id: str,
    wrapper: er.RegistryEntry,
    redacted: str,
) -> None:
    """Give this entry's light row ``light_id`` (registry id) the place of the Switch as X
    light ``wrapper`` once Home Assistant removes that row.

    Home Assistant removes a helper, loaded or being set up, when the switch it wraps is
    removed, in a task of its own. Each update of the wrapper row is read again, and a
    renamed row is followed to its new entity id. On the wrapper row's removal the light row
    is renamed to the wrapper's last entity id and gets its name, icon, area and labels
    (without those deleted by then) and aliases, and its hidden and disabled marks when the
    user set them (otherwise none); it holds the wrapper's voice assistant exposure already.
    Nothing is changed when the light row is gone or the id is taken by then. Listens until
    the first removal, at most until the entry unloads. ``redacted`` names the lamp in the
    one INFO line logged on the rename.
    """
    registry = er.async_get(hass)
    listening: list[CALLBACK_TYPE] = []
    # The wrapper row as last read from the registry.
    last = [wrapper]

    @callback
    def stop() -> None:
        while listening:
            listening.pop()()

    @callback
    def changed(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        if event.data["action"] == "update":
            row = registry.async_get(event.data["entity_id"])
            if row is None:
                return
            if row.entity_id != last[0].entity_id:
                stop()
                listening.append(
                    async_track_entity_registry_updated_event(hass, row.entity_id, changed)
                )
            last[0] = row
            return
        if event.data["action"] != "remove":
            return
        stop()
        _async_take_place(hass, light_id, last[0], redacted)

    listening.append(async_track_entity_registry_updated_event(hass, wrapper.entity_id, changed))
    entry.async_on_unload(stop)


def _async_take_place(
    hass: HomeAssistant, light_id: str, wrapper: er.RegistryEntry, redacted: str
) -> None:
    """Rename light row ``light_id`` to the removed row ``wrapper``'s entity id with its
    settings, as :func:`_async_take_place_of_wrapper` describes."""
    registry = er.async_get(hass)
    light = registry.async_get(light_id)
    if light is None:
        return
    target = wrapper.entity_id
    if registry.async_is_registered(target) or not hass.states.async_available(target):
        return
    area_id, labels = _existing_area_and_labels(hass, wrapper)
    user = er.RegistryEntryDisabler.USER
    registry.async_update_entity(
        light.entity_id,
        new_entity_id=target,
        name=wrapper.name,
        icon=wrapper.icon,
        area_id=area_id,
        labels=labels,
        aliases=list(wrapper.aliases),
        hidden_by=(
            er.RegistryEntryHider.USER if wrapper.hidden_by is er.RegistryEntryHider.USER else None
        ),
        disabled_by=user if wrapper.disabled_by is user else None,
    )
    _LOGGER.info(
        "Lamp of %s: %s took the place of the removed Switch as X light %s with its "
        "name, area, labels, visibility and voice assistant exposure",
        redacted,
        light.entity_id,
        target,
    )


# Setting keys a library release renamed: (old key, new key, models it applies to, None
# for every model). The row keeps its entity id, history and automations. view_mode
# moves only on the T8213, whose new labels include every old one (select_option keeps
# working); other models label watch_view_mode differently.
_RENAMED_SETTING_KEYS: Final[tuple[tuple[str, str, frozenset[str] | None], ...]] = (
    ("device_packages_live_check_swich", "device_packages_live_check_switch", None),
    ("view_mode", "watch_view_mode", frozenset({"T8213"})),
)


def _async_migrate_renamed_setting_rows(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Move this entry's rows of a renamed setting key (:data:`_RENAMED_SETTING_KEYS`) to
    the new key's unique id, before the stale-row cleanup would forget them.

    Only for a served device whose settings list the new key and not the old one, and
    only when no row holds the new unique id yet (that row stays; the cleanup forgets the
    old one). Logs one INFO line per moved row.
    """
    registry = er.async_get(hass)
    moves: dict[str, tuple[str, str, str, str]] = {}
    for coordinator in coordinators:
        station = coordinator.station
        served = {station.serial: None} | {
            device.device_sn: device.device_sn
            for device in station.sub_devices
            if device.device_sn and device.device_sn != station.serial
        }
        for serial, device_sn in served.items():
            model = model_for_serial(serial)
            for old, new, models in _RENAMED_SETTING_KEYS:
                if models is not None and (model is None or model.model not in models):
                    continue
                if (
                    station.has_setting(new, device_sn) is True
                    and station.has_setting(old, device_sn) is False
                ):
                    moves[entity_unique_id(serial, old)] = (
                        entity_unique_id(serial, new),
                        serial,
                        old,
                        new,
                    )
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        move = moves.get(registered.unique_id)
        if move is None:
            continue
        new_unique_id, serial, old_key, new_key = move
        if registry.async_get_entity_id(registered.domain, DOMAIN, new_unique_id) is not None:
            continue
        registry.async_update_entity(registered.entity_id, new_unique_id=new_unique_id)
        _LOGGER.info(
            "Setting of %s renamed by the library: %s moved from key %s to %s",
            redact_serial(serial),
            registered.entity_id,
            old_key,
            new_key,
        )


def _async_forget_moved_setting_entities(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Forget a setting's registry entry on a platform other than the one it is built on.

    A library release can make a setting writable or read-only, which builds the same
    unique id on another platform; Home Assistant would keep the old one as an
    unavailable orphan. Only unique ids this setup builds, only the setting platforms,
    and only this config entry's rows are touched. Logs nothing.
    """
    registry = er.async_get(hass)
    for coordinator in coordinators:
        station = coordinator.station
        for spec in setting_specs(station):
            unique_id = entity_unique_id(spec.device_sn or station.serial, spec.key)
            for domain in _SETTING_DOMAINS - {spec.platform}:
                entity_id = registry.async_get_entity_id(domain, DOMAIN, unique_id)
                if entity_id is None:
                    continue
                registered = registry.async_get(entity_id)
                if registered is not None and registered.config_entry_id == entry.entry_id:
                    registry.async_remove(entity_id)


# Registry option (under this domain) on a variant-group row: who set it last. "on" and
# "off": this integration, as the member in use and as another member; "user": the user.
# A row without it predates the option.
VARIANT_DEFAULT_OPTION: Final = "variant_default"
VARIANT_ON: Final = "on"
VARIANT_OFF: Final = "off"
VARIANT_USER: Final = "user"


def _variant_rows(
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    coordinators: Iterable[StationCoordinator],
    *,
    disabled_devices: bool = False,
) -> list[tuple[SettingEntitySpec, er.RegistryEntry]]:
    """This entry's control rows of each variant group whose member in use the library
    names (``Station.setting_in_use``), with their spec. Advanced members are left out, and
    rows of a disabled device unless ``disabled_devices``."""
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    rows: list[tuple[SettingEntitySpec, er.RegistryEntry]] = []
    for coordinator in coordinators:
        station = coordinator.station
        specs = [s for s in setting_specs(station) if s.is_control and not s.setting.advanced]
        decided = {(s.device_sn, s.group) for s in specs if s.in_use is True}
        for spec in specs:
            if spec.in_use is None or (spec.device_sn, spec.group) not in decided:
                continue
            unique_id = entity_unique_id(spec.device_sn or station.serial, spec.key)
            entity_id = registry.async_get_entity_id(spec.platform, DOMAIN, unique_id)
            registered = registry.async_get(entity_id) if entity_id is not None else None
            if registered is None or registered.config_entry_id != entry.entry_id:
                continue
            device = devices.async_get(registered.device_id) if registered.device_id else None
            if disabled_devices or device is None or device.disabled_by is None:
                rows.append((spec, registered))
    return rows


def _async_follow_variants_in_use(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Keep a variant group's control on for the member the app uses, the others off.

    Only rows this integration owns move: the member in use's rows it disabled are enabled;
    another member's row it has on (marked "on", or an unmarked primary: on by default before
    the library could tell) is disabled. A row the user disabled, or enabled after this
    integration turned it off, is the user's from then on. Rows of a disabled device are not
    touched. Under the entry's "disable new entities" preference only rows marked by this
    integration move; without it, an unmarked row of another member that this integration
    disabled is marked "off", so a later enable by the user makes it theirs. Groups the
    library cannot decide stay. Enabling a row makes Home Assistant reload the entry once.
    Logs nothing.
    """
    registry = er.async_get(hass)
    integration = er.RegistryEntryDisabler.INTEGRATION
    pref = entry.pref_disable_new_entities
    for spec, registered in _variant_rows(hass, entry, coordinators):
        mark = variant_mark(registered)
        if registered.disabled_by is er.RegistryEntryDisabler.USER or (
            registered.disabled_by is None and mark == VARIANT_OFF
        ):
            _async_mark_variant(registry, registered, VARIANT_USER)
        elif spec.in_use:
            if registered.disabled_by is integration and (not pref or mark == VARIANT_OFF):
                registry.async_update_entity(registered.entity_id, disabled_by=None)
                _async_mark_variant(registry, registered, VARIANT_ON)
        elif registered.disabled_by is None and (
            mark == VARIANT_ON or (mark is None and not pref and spec.setting.variant_of is None)
        ):
            registry.async_update_entity(registered.entity_id, disabled_by=integration)
            _async_mark_variant(registry, registered, VARIANT_OFF)
        elif mark is None and not pref and registered.disabled_by is integration:
            _async_mark_variant(registry, registered, VARIANT_OFF)


def _async_enable_status_rows(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Enable a status row (``SettingEntitySpec.is_status``) this integration registered
    disabled: an earlier release registered every read-only setting that way.

    Only this entry's rows disabled by this integration move: never a row the user
    disabled, none under the entry's "disable new entities" preference (which registers
    every new row that way) and none of a disabled device. Enabling a row makes Home
    Assistant reload the entry once. Logs nothing.
    """
    if entry.pref_disable_new_entities:
        return
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    for coordinator in coordinators:
        station = coordinator.station
        for spec in setting_specs(station):
            if not (spec.is_status and spec.enabled_by_default):
                continue
            unique_id = entity_unique_id(spec.device_sn or station.serial, spec.key)
            entity_id = registry.async_get_entity_id(spec.platform, DOMAIN, unique_id)
            registered = registry.async_get(entity_id) if entity_id is not None else None
            if (
                registered is None
                or registered.config_entry_id != entry.entry_id
                or registered.disabled_by is not er.RegistryEntryDisabler.INTEGRATION
            ):
                continue
            device = devices.async_get(registered.device_id) if registered.device_id else None
            if device is None or device.disabled_by is None:
                registry.async_update_entity(registered.entity_id, disabled_by=None)


def _async_mark_new_variant_rows(
    hass: HomeAssistant,
    entry: EufyConfigEntry,
    coordinators: Iterable[StationCoordinator],
    known: set[str],
) -> None:
    """Mark the variant-group rows this setup created as this integration's, by how they
    were created: "on" when on, or disabled only with its device (Home Assistant creates a
    row on a disabled device that way when it would be on); "off" when disabled by the
    integration (not under the entry's "disable new entities" preference, which turns
    every new row off). A row Home Assistant restored with its mark (a device removed and
    added again) keeps it.

    ``known`` holds the entry's registry entity ids from before the platforms were set up.
    """
    registry = er.async_get(hass)
    for _spec, registered in _variant_rows(hass, entry, coordinators, disabled_devices=True):
        if registered.entity_id in known or variant_mark(registered) is not None:
            continue
        if registered.disabled_by in (None, er.RegistryEntryDisabler.DEVICE):
            _async_mark_variant(registry, registered, VARIANT_ON)
        elif (
            not entry.pref_disable_new_entities
            and registered.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        ):
            _async_mark_variant(registry, registered, VARIANT_OFF)


def variant_reset_plan(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> list[tuple[er.RegistryEntry, bool]]:
    """The variant-group rows a reset to the eufy app's defaults changes, each with whether
    it ends enabled: the member in use on, the others off, each marked as this
    integration's. Left out: rows the user set (marked "user", disabled by the user, or on
    while marked "off"), rows disabled by Home Assistant or with their device, rows of a
    disabled device. An unmarked row counts as this integration's. A group is reset only
    when a control of its member in use ends enabled, so the device keeps a working version
    of each setting; under the entry's "disable new entities" preference also only when the
    reset disables one of its rows, so nothing else is turned on."""
    integration = er.RegistryEntryDisabler.INTEGRATION
    plan: list[tuple[tuple[str | None, str], er.RegistryEntry, bool]] = []
    working: set[tuple[str | None, str]] = set()
    for spec, registered in _variant_rows(hass, entry, coordinators):
        group = (registered.device_id, spec.group)
        mark = variant_mark(registered)
        enabled = registered.disabled_by is None
        on = spec.in_use is True
        if (
            mark == VARIANT_USER
            or registered.disabled_by not in (None, integration)
            or (enabled and mark == VARIANT_OFF)
        ):
            if on and enabled:
                working.add(group)
            continue
        if on:
            working.add(group)
        if enabled != on or mark != (VARIANT_ON if on else VARIANT_OFF):
            plan.append((group, registered, on))
    if entry.pref_disable_new_entities:
        working &= {
            group for group, registered, on in plan if not on and registered.disabled_by is None
        }
    return [(registered, on) for group, registered, on in plan if group in working]


def variant_reset_key(
    plan: Iterable[tuple[er.RegistryEntry, bool]],
) -> frozenset[tuple[str, bool, er.RegistryEntryDisabler | None, str | None]]:
    """``plan`` as compared between two reads: each row's id, target, state and mark."""
    return frozenset(
        (registered.entity_id, on, registered.disabled_by, variant_mark(registered))
        for registered, on in plan
    )


class VariantReset(NamedTuple):
    """What :func:`async_reset_variant_rows` changes for a plan."""

    disable: int
    """Controls of versions the app does not use that are on."""
    enable: int
    """Controls of the version in use that are off."""
    devices: list[str]
    """The names of the devices of the controls it disables or enables, sorted."""


def variant_reset_summary(
    hass: HomeAssistant, plan: Iterable[tuple[er.RegistryEntry, bool]]
) -> VariantReset:
    """Count ``plan``'s changes of state; a change of mark only is none."""
    devices = dr.async_get(hass)
    disable = enable = 0
    names: set[str] = set()
    for registered, on in plan:
        if (registered.disabled_by is None) == on:
            continue
        if on:
            enable += 1
        else:
            disable += 1
        device = devices.async_get(registered.device_id) if registered.device_id else None
        if device is not None and (name := settings_layout.device_name(device)):
            names.add(name)
    return VariantReset(disable, enable, sorted(names))


def _variant_groups_settled(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> bool:
    """Whether the library names the member in use of every variant group and no group's
    device is disabled: a reset counted then covers every row."""
    coordinators = list(coordinators)
    for coordinator in coordinators:
        specs = [
            s
            for s in setting_specs(coordinator.station)
            if s.grouped and s.is_control and not s.setting.advanced
        ]
        decided = {(s.device_sn, s.group) for s in specs if s.in_use is True}
        if any((s.device_sn, s.group) not in decided for s in specs):
            return False
    every = _variant_rows(hass, entry, coordinators, disabled_devices=True)
    return len(every) == len(_variant_rows(hass, entry, coordinators))


def async_sync_variant_reset_issue(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Offer the reset (:func:`async_reset_variant_rows`) while it would disable a control:
    another version's, on, that the user has not set; withdraw it otherwise."""
    coordinators = list(coordinators)
    summary = variant_reset_summary(hass, variant_reset_plan(hass, entry, coordinators))
    errors.sync_variant_reset_issue(
        hass,
        entry,
        disable=summary.disable,
        enable=summary.enable,
        devices=summary.devices,
        settled=_variant_groups_settled(hass, entry, coordinators),
    )


def async_reset_variant_rows(
    hass: HomeAssistant, plan: Iterable[tuple[er.RegistryEntry, bool]]
) -> None:
    """Apply ``plan`` (:func:`variant_reset_plan`): enable the member in use, disable the
    others (by the integration), and mark each row. Enabling a row makes Home Assistant
    reload the entry once. Logs nothing."""
    registry = er.async_get(hass)
    integration = er.RegistryEntryDisabler.INTEGRATION
    for registered, on in plan:
        registry.async_update_entity(registered.entity_id, disabled_by=None if on else integration)
        _async_mark_variant(registry, registered, VARIANT_ON if on else VARIANT_OFF)


def variant_mark(registered: er.RegistryEntry) -> str | None:
    """The row's :data:`VARIANT_DEFAULT_OPTION`; None when it has none."""
    own: Mapping[str, Any] = registered.options.get(DOMAIN) or {}
    mark = own.get(VARIANT_DEFAULT_OPTION)
    return mark if mark in (VARIANT_ON, VARIANT_OFF, VARIANT_USER) else None


def _async_mark_variant(
    registry: er.EntityRegistry, registered: er.RegistryEntry, mark: str
) -> None:
    """Set the row's :data:`VARIANT_DEFAULT_OPTION`, keeping its other options."""
    options = {**(registered.options.get(DOMAIN) or {}), VARIANT_DEFAULT_OPTION: mark}
    registry.async_update_entity_options(registered.entity_id, DOMAIN, options)


def _async_forget_dropped_setting_entities(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Forget a served device's setting row the library no longer lists.

    Three kinds of row, never a unique id this setup builds and only this entry's rows on
    the setting platforms of a served station or its paired devices:

    - a ``toggles`` member switch of a setting still listed, for a member the library no
      longer names (``<serial>_<key>_<member>``);
    - a meaning binary sensor of a ``FLAGS`` status still listed with member meanings,
      for a meaning the library no longer gives (``<serial>_<key>_<meaning>``; named by a
      translation key, so ``is_setting_row`` skips it);
    - a setting row (``is_setting_row``) whose key the library answers for: not a setting
      of the device in this release (``Station.has_setting`` False), or one this setup
      builds no row for. Kept while the device's settings are not known (None).
    """
    registry = er.async_get(hass)
    built: set[str] = set()
    served: dict[str, tuple[Station, str | None]] = {}
    members: dict[str, set[str]] = {}
    meanings: dict[str, set[str]] = {}
    for coordinator in coordinators:
        station = coordinator.station
        served[station.serial] = (station, None)
        served.update(
            (device.device_sn, (station, device.device_sn))
            for device in station.sub_devices
            if device.device_sn and device.device_sn != station.serial
        )
        for spec in setting_specs(station):
            serial = spec.device_sn or station.serial
            built.add(entity_unique_id(serial, spec.key))
            if spec.member is not None:
                members.setdefault(serial, set()).add(
                    f"{entity_unique_id(serial, spec.setting.key)}_"
                )
            if spec.meaning is not None:
                meanings.setdefault(serial, set()).add(
                    f"{entity_unique_id(serial, spec.setting.key)}_"
                )
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        unique_id = registered.unique_id
        if registered.domain not in _SETTING_DOMAINS or unique_id in built:
            continue
        serial, _, key = unique_id.partition("_")
        if serial not in served:
            continue
        dropped_member = registered.domain == Platform.SWITCH and any(
            unique_id.startswith(prefix) for prefix in members.get(serial, ())
        )
        dropped_meaning = registered.domain == Platform.BINARY_SENSOR and any(
            unique_id.startswith(prefix) for prefix in meanings.get(serial, ())
        )
        station, device_sn = served[serial]
        if (
            dropped_member
            or dropped_meaning
            or (is_setting_row(registered) and station.has_setting(key, device_sn) is not None)
        ):
            registry.async_remove(registered.entity_id)


# The battery-bound rows of a paired device, by platform domain.
_BATTERY_UNIQUE_KEYS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        Platform.SENSOR: frozenset(
            {BATTERY_KEY, BATTERY_TEMPERATURE_KEY, WORKING_DAYS_KEY, SOLAR_INTENSITY_KEY}
        ),
        Platform.BINARY_SENSOR: frozenset({CHARGING_KEY, SOLAR_CHARGING_KEY}),
    }
)


def _async_forget_battery_entities(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Forget the battery and charging rows of a device whose model has no battery.

    The platforms build none for it (``Station.has_battery`` False); a row an
    earlier release built from the station's charging field would stay as an
    unavailable orphan. Only this entry's rows, only devices whose model says so.
    """
    registry = er.async_get(hass)
    for coordinator in coordinators:
        station = coordinator.station
        for device in station.devices:
            serial = device.device_sn
            if not serial or station.has_battery(serial) is not False:
                continue
            for domain, keys in _BATTERY_UNIQUE_KEYS.items():
                for key in keys:
                    entity_id = registry.async_get_entity_id(
                        domain, DOMAIN, entity_unique_id(serial, key)
                    )
                    if entity_id is None:
                        continue
                    registered = registry.async_get(entity_id)
                    if registered is not None and registered.config_entry_id == entry.entry_id:
                        registry.async_remove(entity_id)


def _async_forget_siren_entities(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Forget the siren row of a listed device the siren platform no longer builds.

    The library stopped offering its alarm (or the HomeBase siren), so the row would stay
    as an unavailable orphan. Only this entry's rows, only devices the station lists.
    """
    registry = er.async_get(hass)
    for coordinator in coordinators:
        station = coordinator.station
        built = detections.siren_serials(station)
        listed = {station.serial} | {d.device_sn for d in station.devices if d.device_sn}
        for serial in listed - built:
            entity_id = registry.async_get_entity_id(
                Platform.SIREN, DOMAIN, entity_unique_id(serial, SIREN_KEY)
            )
            if entity_id is None:
                continue
            registered = registry.async_get(entity_id)
            if registered is not None and registered.config_entry_id == entry.entry_id:
                registry.async_remove(entity_id)


def _async_forget_save_view_entities(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Forget the Save current view row of a listed camera whose model cannot store a
    preset behind its station (``PtzAction.STORE`` under ``Station.ptz_action_support``).

    The button platform builds none for it; a row an earlier release built would stay as
    an unavailable orphan. Only this entry's rows, only devices the station lists.
    """
    registry = er.async_get(hass)
    for coordinator in coordinators:
        station = coordinator.station
        for serial in {station.serial} | {d.device_sn for d in station.devices if d.device_sn}:
            if detections.has_ptz_action(station, serial, PtzAction.STORE):
                continue
            entity_id = registry.async_get_entity_id(
                Platform.BUTTON, DOMAIN, entity_unique_id(serial, SAVE_VIEW_KEY)
            )
            if entity_id is None:
                continue
            registered = registry.async_get(entity_id)
            if registered is not None and registered.config_entry_id == entry.entry_id:
                registry.async_remove(entity_id)


def _async_forget_capture_live_entities(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Forget the Capture live image row of a listed device the library takes no live
    image of (``detections.has_live_image``).

    The button platform builds none for it; a row an earlier release built would stay as
    an unavailable orphan. Only this entry's rows, only devices the station lists.
    """
    registry = er.async_get(hass)
    for coordinator in coordinators:
        station = coordinator.station
        for serial in detections.paired_device_kinds(station):
            if detections.has_live_image(station, serial):
                continue
            entity_id = registry.async_get_entity_id(
                Platform.BUTTON, DOMAIN, entity_unique_id(serial, CAPTURE_LIVE_IMAGE_KEY)
            )
            if entity_id is None:
                continue
            registered = registry.async_get(entity_id)
            if registered is not None and registered.config_entry_id == entry.entry_id:
                registry.async_remove(entity_id)


_PAN_TILT_STEP_KEYS: Final = frozenset({PAN_LEFT_KEY, PAN_RIGHT_KEY, TILT_UP_KEY, TILT_DOWN_KEY})
# Every fixed-key pan/tilt or preset row; the slot rows are matched by their index.
_PAN_TILT_KEYS: Final = _PAN_TILT_STEP_KEYS | {
    REFRESH_PRESETS_KEY,
    DEFAULT_PRESET_KEY,
    LIVE_PRESET_KEY,
    LIVE_ZOOM_KEY,
}


def _async_forget_pan_tilt_entities(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Forget the pan/tilt and preset rows of a listed camera the platforms no longer
    build them for, as a grade they rest on reads ``UNKNOWN`` (see
    :func:`_pan_tilt_row_built`).

    A firmware or station change can move a camera onto a route the library does not
    implement; a row an earlier setup built would stay as an unavailable orphan. Only
    this entry's rows, only devices the station lists.
    """
    registry = er.async_get(hass)
    listed: dict[str, Station] = {
        serial: coordinator.station
        for coordinator in coordinators
        for serial in detections.paired_device_kinds(coordinator.station)
    }
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        serial, _, key = registered.unique_id.partition("_")
        station = listed.get(serial)  # entity_unique_id: the first "_" ends the serial
        if (
            station is not None
            and _pan_tilt_row_built(station, serial, registered.domain, key) is False
        ):
            registry.async_remove(registered.entity_id)


def _pan_tilt_row_built(station: Station, serial: str, domain: str, key: str) -> bool | None:
    """Whether the platforms build the pan/tilt or preset row ``domain``/``key`` of
    ``serial``; None for any other row.

    The same gates as the platforms: preset images, the preset refresh button and the
    default-preset select need presets; a slot's capture button a preset picture; the
    live-preset select presets and a live stream; the step buttons pan/tilt control;
    the live zoom zoom and a live stream.
    """
    index = _preset_slot_index(key)
    if index is None and key not in _PAN_TILT_KEYS:
        return None
    presets = detections.has_preset_entities(station, serial)
    live = detections.has_live_stream(station, serial)
    built: bool | None = None
    if domain == Platform.BUTTON and key in _PAN_TILT_STEP_KEYS:
        built = detections.has_pan_tilt_control(station, serial)
    elif (domain, key) in {
        (Platform.BUTTON, REFRESH_PRESETS_KEY),
        (Platform.SELECT, DEFAULT_PRESET_KEY),
    }:
        built = presets
    elif domain == Platform.SELECT and key == LIVE_PRESET_KEY:
        built = presets and live
    elif domain == Platform.NUMBER and key == LIVE_ZOOM_KEY:
        built = detections.has_zoom(station, serial) and live
    elif index is not None:
        if domain == Platform.IMAGE and key == preset_image_key(index):
            built = presets
        elif domain == Platform.BUTTON and key == preset_capture_key(index):
            built = detections.has_preset_image(station, serial)
    return built


def _preset_slot_index(key: str) -> int | None:
    """The slot index of a ``preset_<n>_...`` row key; None for any other key."""
    prefix, _, rest = key.partition("_")
    index, _, _ = rest.partition("_")
    return int(index) if prefix == "preset" and index.isdigit() else None


def _async_forget_chime_entities(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Forget the rows of a doorbell's chime this setup does not build.

    A chime that left the account's device list keeps its rows on the doorbell's device,
    which stays; they would stay as unavailable orphans. So would a row on the other
    platform when a chime's writability changes. Only this entry's rows, only doorbells
    the served stations list (``chimes.chime_row_doorbell``).
    """
    registry = er.async_get(hass)
    built: set[tuple[str, str]] = set()
    doorbells: set[str] = set()
    for coordinator in coordinators:
        station = coordinator.station
        built.update(chimes.chime_rows(station))
        doorbells.add(station.serial)
        doorbells.update(sub.device_sn for sub in station.sub_devices if sub.device_sn)
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        unique_id = registered.unique_id
        if (registered.domain, unique_id) in built:
            continue
        if chimes.chime_row_doorbell(unique_id) in doorbells:
            registry.async_remove(registered.entity_id)


def _async_forget_parentless_setting_entities(
    hass: HomeAssistant, entry: EufyConfigEntry, coordinators: Iterable[StationCoordinator]
) -> None:
    """Forget a paired device's rows of settings offered only without a parent.

    The library lists no such setting for a device paired to a station
    (``settings.offered_only_without_parent``); a row an earlier release built would
    stay as an unavailable orphan. Only this entry's rows on the setting platforms, of
    devices paired to a served station, and never a unique id this setup builds.
    """
    registry = er.async_get(hass)
    paired: set[str] = set()
    built: set[str] = set()
    for coordinator in coordinators:
        station = coordinator.station
        built.update(
            entity_unique_id(spec.device_sn or station.serial, spec.key)
            for spec in setting_specs(station)
        )
        paired.update(
            device.device_sn
            for device in station.sub_devices
            if device.device_sn and device.device_sn != station.serial
        )
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        unique_id = registered.unique_id
        if registered.domain not in _SETTING_DOMAINS or unique_id in built:
            continue
        if any(offered_only_without_parent(unique_id, serial) for serial in paired):
            registry.async_remove(registered.entity_id)


def _async_forget_per_mode_entities(hass: HomeAssistant, entry: EufyConfigEntry) -> None:
    """Forget the per-mode delay and action-bit rows of earlier releases.

    The HomeBase card edits a mode's device actions and delays
    (``settings.is_per_mode``); no setup builds these entities, so a row left would stay
    as an unavailable orphan. Only this entry's rows on the setting platforms, matched by
    unique-id key (``settings.is_per_mode_entity``).
    """
    registry = er.async_get(hass)
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registered.domain in _SETTING_DOMAINS and is_per_mode_entity(registered.unique_id):
            registry.async_remove(registered.entity_id)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
    """Forget the account's secrets, keeping its sign-in hold-off and install identity.

    Removing and re-adding an account must not reset eufy's hold-off: roughly four
    failed sign-ins lock the account for 24 hours. The library keeps ``throttle``
    (and ``openudid``) through ``async_forget_account``, which never contacts the
    cloud. The store itself is never deleted (library guide, "Keep it").

    Any account-id-mismatch or cipher-unavailable issue goes too, ignored or not: an entry
    whose setup failed was never unloaded, so nothing else deletes it. So do the
    session-refused, waiting-country, setting-version reset and LAN-reply-blocked issues, which outlive an
    unload. The entry's cached stills are deleted, and with the last entry the dashboard
    cards' resources. The record of the recordings copied into the history goes too; the
    files stay.
    """
    errors.delete_reload_scoped_issues(hass, entry, keep_ignored=False)
    await still_cache.async_remove_entry_cache(hass, entry.entry_id)
    await recordings.async_remove_store(hass, entry.entry_id)
    if not any(
        other.entry_id != entry.entry_id for other in hass.config_entries.async_entries(DOMAIN)
    ):
        await card.async_remove_card_resource(hass)
    errors.sync_media_not_persistent_issue(hass, entry, None)
    errors.clear_session_refused_issue(hass, entry)
    waiting_countries.delete_issue(hass, entry.entry_id)
    errors.delete_variant_reset_issue(hass, entry)
    errors.delete_lan_reply_blocked_issue(hass, entry)
    await async_forget_account(runtime.cache_store(hass, entry.data[CONF_EMAIL]))
