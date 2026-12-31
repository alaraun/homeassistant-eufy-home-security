"""Constants for the Anker eufy Home Security integration.

Everything about eufy itself lives in the ``eufy-home-security`` library; this
module holds only the Home Assistant side's own names.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

DOMAIN: Final = "eufy_home_security"

# The station poll is a safety net, not the main path: guard-mode changes
# arrive by push. 45 s is the middle of a 30-60 s band.
POLL_INTERVAL_SECONDS: Final = 45

# Off by default: an accessory's alarm test siren repeats the short alarm test for a
# duration (the library's managed alarm) instead of running it once. Seconds, up to the
# library's MANAGED_ALARM_MAX_DURATION_S. A change reloads the entry.
CONF_REPEAT_ALARM_TEST: Final = "repeat_alarm_test"
CONF_REPEAT_ALARM_TEST_DURATION: Final = "repeat_alarm_test_duration"
DEFAULT_REPEAT_ALARM_TEST_SECONDS: Final = 60

# Optional faster full-station reads for activity counter observations.
# This is not a counter-only query. Off by default.
CONF_FAST_ACTIVITY_POLL: Final = "fast_activity_poll"
CONF_FAST_ACTIVITY_POLL_INTERVAL: Final = "fast_activity_poll_interval"
DEFAULT_FAST_ACTIVITY_POLL_SECONDS: Final = 10
MIN_FAST_ACTIVITY_POLL_SECONDS: Final = 1
MAX_FAST_ACTIVITY_POLL_SECONDS: Final = 44
# The storage record's own read, on its own timer: disk use moves slowly, and the
# station pushes a new record whenever a format ends or another client reads it
# (the library guide's "about 30 min").
STORAGE_POLL_INTERVAL_SECONDS: Final = 30 * 60

# The alarm panel's translation key, and the key of its entity unique id.
GUARD_MODE_KEY: Final = "guard_mode"

# How long a detection sensor stays on after the detection's own time, in seconds.
# The station announces a detection but never its end.
CONF_DETECTION_HOLD: Final = "detection_hold"
DEFAULT_DETECTION_HOLD_SECONDS: Final = 10
MIN_DETECTION_HOLD_SECONDS: Final = 5
MAX_DETECTION_HOLD_SECONDS: Final = 300
# The alarm panel's safety net, in minutes: how long Triggered or Pending may stand
# with no alarm stop from the station.
CONF_ALARM_TIMEOUT: Final = "alarm_timeout"
DEFAULT_ALARM_TIMEOUT_MINUTES: Final = 10
MIN_ALARM_TIMEOUT_MINUTES: Final = 1
MAX_ALARM_TIMEOUT_MINUTES: Final = 60
# Which image a detection shows.
CONF_CAMERA_IMAGE: Final = "camera_image"


class CameraImageMode(StrEnum):
    """The Camera image option's three choices; the stored option value.

    The choices and the default are the library's "Suggested configuration" table
    (python-eufy_home_security docs/how-to/home-assistant.md, "Camera images").
    """

    # HD from the recording: the thumbnail, then the trigger frame replaces it.
    HD = "hd"
    # Fast thumbnail only: no playback, no ffmpeg.
    THUMBNAIL = "thumbnail"
    # HD only: the trigger frame, with no low-resolution image in between.
    HD_ONLY = "hd_only"


DEFAULT_CAMERA_IMAGE: Final = CameraImageMode.HD
# 1-based keyframe for stored recording images, automatic and manual.
# Saved options hold this key: renaming it loses the stored setting.
CONF_REFRESH_KEYFRAME: Final = "refresh_keyframe"
DEFAULT_REFRESH_KEYFRAME: Final = 1
MAX_REFRESH_KEYFRAME: Final = 5
# Off by default: a camera with no detection image may ask for a live keyframe, which
# wakes a battery camera, at most once per cooldown.
CONF_LIVE_SNAPSHOT: Final = "live_snapshot"
LIVE_SNAPSHOT_COOLDOWN_SECONDS: Final = 300
# Off by default: Capture live image waits for the stream's picture size to settle and
# shows the largest keyframe (the library's ``full_resolution``), which keeps a battery
# camera awake longer. Off takes the first keyframe. A change reloads the entry.
CONF_FULL_RESOLUTION_CAPTURE: Final = "full_resolution_capture"
# On by default: one authenticated read with the saved session that says whether eufy
# still accepts it; skipped while that session has run out, a sign-in only when eufy
# answers it as expired. Without it a kick-out by another client is noticed at the
# library's hourly device-list refresh, or, on an account with no station or lock of its
# own, only when a command next needs eufy.
CONF_SESSION_PROBE: Final = "session_probe"
# Days of stills kept as files in the media folder (history.py); 0 writes none.
CONF_EVENT_HISTORY_DAYS: Final = "event_history_days"
DEFAULT_EVENT_HISTORY_DAYS: Final = 7
MAX_EVENT_HISTORY_DAYS: Final = 365
# Each HomeBase recording also copied into the history as an MP4 (recordings.py); off
# by default. Needs the event history on.
CONF_EVENT_VIDEOS: Final = "event_videos"
# The record action's default length in seconds (HA's own camera.record uses 30 s).
# Read at each call, so a change applies without a reload.
CONF_RECORD_LENGTH: Final = "record_length"
DEFAULT_RECORD_LENGTH_SECONDS: Final = 30
MIN_RECORD_LENGTH_SECONDS: Final = 5
MAX_RECORD_LENGTH_SECONDS: Final = 300
# P2P sessions held to each HomeBase (the library's ``Station.max_sessions``); its range
# and default are the library's. Applied to running stations without a reload.
CONF_STATION_SESSIONS: Final = "station_sessions"
# eufy's cloud push (FCM), off by default: the only path a detection takes from a
# device whose ``Station.local_detections_for`` is not verified (a camera without a
# HomeBase, a HomeBase 2). Started after the platforms, in the background; a change reloads the
# entry.
CONF_CLOUD_PUSH: Final = "cloud_push"
# On by default: the repair naming the cameras whose detections the armed mode in force
# holds back (``errors.sync_mode_holds_detections_issue``). Off raises none and deletes
# the entry's; the sensor and diagnostics are unchanged. A change reloads the entry.
CONF_MODE_HOLDS_DETECTIONS_REPAIR: Final = "mode_holds_detections_repair"
# Every device-list fetch asks every eufy cloud region (the library's ``scan_regions``),
# off by default: a region that listed no devices is otherwise not asked again. A
# change reloads the entry.
CONF_SCAN_REGIONS: Final = "scan_regions"
# The country the account logs in with (ISO 3166 alpha-2), as the eufy app does: eufy
# lists a device only to a login with the country it is held under. Empty means Home
# Assistant's country. A change reloads the entry and asks every login scope once.
CONF_COUNTRY: Final = "country"
# Further countries the account signs in with, one sign-in each on the country's home
# region: a home shared from an account in another country is listed only under that
# country. A change reloads the entry and asks every login scope once.
CONF_EXTRA_COUNTRIES: Final = "extra_countries"
# Off by default: builds the stations the eufy app reaches only over WebRTC, cameras,
# doorbells and locks on their own included, and opens live views over WebRTC (the
# library's ``rtc``; no recordings). Off leaves such stations skipped with a repair. A
# change reloads the entry.
CONF_WEBRTC_STATIONS: Final = "webrtc_stations"
# The wait before a failed first push start is tried again, doubling up to the cap.
# The library restarts a listener that has listened once by itself.
PUSH_START_RETRY_MIN_SECONDS: Final = 60.0
PUSH_START_RETRY_MAX_SECONDS: Final = 30 * 60.0
# The repair issue for an event history written where the container does not keep it.
ISSUE_MEDIA_NOT_PERSISTENT: Final = "media_not_persistent"
# Home Assistant's page on its media folder, linked from that issue.
MEDIA_DOCS_URL: Final = "https://www.home-assistant.io/more-info/local-media/setup-media/"
# The integration's docs directory on GitHub; repair links point into it.
DOCS_URL: Final = "https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/"
# The integration's firewall notes (the lan_reply_blocked repair's link).
FIREWALL_DOCS_URL: Final = f"{DOCS_URL}network.md#firewall"
# The first probe waits for the P2P starts to settle and keeps its read out of setup.
SESSION_PROBE_FIRST_DELAY_SECONDS: Final = 60
# Four reads a day, next to the library's own 24 hourly ones. Not user-tunable: nobody
# is invited to a one-minute probe.
SESSION_PROBE_INTERVAL_SECONDS: Final = 6 * 60 * 60
# How long after a changed device list a setup leaves the first probe out: the reload it
# caused, not a later start of an entry whose reload failed or that was disabled.
SESSION_PROBE_SKIP_SECONDS: Final = 5 * 60
# The options flow's only step. Deliberately not named ``STEP_*``: every ``STEP_``
# constant is looked up under ``config.step`` by tests/test_packaging.py, and this
# step lives under ``options.step``.
OPTIONS_STEP_INIT: Final = "init"
# A fixed IPv4 address per station serial (the library's ``station_hosts``), set in the
# options flow's station address steps and absent while none is set. The library
# searches that address instead of relying on the LAN broadcast. A change reloads the
# entry.
CONF_STATION_HOSTS: Final = "station_hosts"
# The options flow's station address steps: pick a station, then its address.
OPTIONS_STEP_STATION_HOSTS: Final = "station_hosts"
OPTIONS_STEP_STATION_HOST: Final = "station_host"
# The address form's error for a value that is no IPv4 unicast address. Not ``ERROR_*``:
# tests/test_packaging.py looks those up under ``config.error``.
OPTIONS_ERROR_INVALID_STATION_HOST: Final = "invalid_station_host"
# The options form's collapsible sections, in form order; each holds the options
# OPTIONS_SECTIONS in config_flow.py names. The options are stored flat.
OPTIONS_SECTION_DETECTIONS: Final = "detections"
OPTIONS_SECTION_ACCESSORY_SIRENS: Final = "accessory_sirens"
OPTIONS_SECTION_CAMERA_ACTIVITY: Final = "camera_activity"
OPTIONS_SECTION_CAMERA_IMAGES: Final = "camera_images"
OPTIONS_SECTION_LIVE_VIEW: Final = "live_view"
OPTIONS_SECTION_HISTORY: Final = "history"
OPTIONS_SECTION_EUFY_ACCOUNT: Final = "eufy_account"
OPTIONS_SECTION_MORE_COUNTRIES: Final = "more_countries"
OPTIONS_SECTION_EXPERIMENTAL: Final = "experimental"

# Diagnostic entity keys, each the translation key and the key of its unique id.
BATTERY_KEY: Final = "battery"
SIGNAL_STRENGTH_KEY: Final = "signal_strength"
FIRMWARE_KEY: Final = "firmware"
EMMC_USED_KEY: Final = "emmc_used"
MODEL_KEY: Final = "model"
# A device's battery voltage where the library converts its raw battery value
# (``Station.battery_voltage_support``); its own key, never ``battery``.
BATTERY_VOLTAGE_KEY: Final = "battery_voltage"
# The station's storage record (disk and eMMC), each the translation key and the key
# of its unique id. The disk ones exist once the record reports a disk, the eMMC ones
# once it reports the eMMC. The eMMC's used space is "emmc_used_space", not
# "emmc_used": that key is the station's eMMC use-% dump sensor, on the same serial.
DISK_USED_KEY: Final = "disk_used"
DISK_SIZE_KEY: Final = "disk_size"
DISK_FREE_KEY: Final = "disk_free"
DISK_USED_PERCENT_KEY: Final = "disk_used_percent"
DISK_TEMPERATURE_KEY: Final = "disk_temperature"
DISK_PROBLEM_KEY: Final = "disk_problem"
DISK_FORMATTING_KEY: Final = "disk_formatting"
EMMC_WEAR_KEY: Final = "emmc_wear"
EMMC_USED_SPACE_KEY: Final = "emmc_used_space"
EMMC_FREE_KEY: Final = "emmc_free"
EMMC_SIZE_KEY: Final = "emmc_size"
EMMC_PROBLEM_KEY: Final = "emmc_problem"
# A device's local medium (SD card or built-in eMMC) from its status answer: whether it
# is usable, and the app's meaning of its status.
EMMC_USABLE_KEY: Final = "emmc_usable"
EMMC_STATE_KEY: Final = "emmc_state"
# Power and storage state from the parameter dump, each the key of its unique id;
# an entity exists once its device's state reports the field.
CHARGING_KEY: Final = "charging"
SOLAR_CHARGING_KEY: Final = "solar_charging"
SOLAR_INTENSITY_KEY: Final = "solar_intensity"
BATTERY_TEMPERATURE_KEY: Final = "battery_temperature"
WORKING_DAYS_KEY: Final = "working_days"
DETECTED_EVENTS_KEY: Final = "detected_events"
RECORDED_EVENTS_KEY: Final = "recorded_events"
# Whether the guard mode in force lets a device's detections out (``Station.detection_delivery``).
DETECTION_DELIVERY_KEY: Final = "detection_delivery"
BATTERY_LOW_KEY: Final = "battery_low"
STORAGE_PROBLEM_KEY: Final = "storage_problem"
# Raw library values shown as attributes, never mapped to text here.
ATTR_SOLAR_CHARGING: Final = "solar_charging"
ATTR_POWER_SOURCE: Final = "power_source"
ATTR_STORAGE_STATUS: Final = "storage_status"
# The station's subsystem versions by param id (the subsystems are unnamed).
ATTR_SUBSYSTEM_FIRMWARE: Final = "subsystem_firmware"
# The raw per-mode siren action, by lower-case guard mode name.
ATTR_SIREN_ACTIONS: Final = "siren_actions"

# The detection event entity's translation key and unique-id key: one per camera,
# fired once per detection the library delivers, and again for a more specific kind.
DETECTION_EVENT_KEY: Final = "detection"
# Native activity event keys (distinct from the binary sensor keys).
DETECTED_EVENTS_COUNTED_EVENT_KEY: Final = "detected_events_counted"
RECORDED_EVENTS_COUNTED_EVENT_KEY: Final = "recorded_events_counted"
MOTION_ACTIVITY_EVENT_KEY: Final = "motion_activity"
# A camera's detection binary sensors, each the translation key and the key of its
# unique id: on at a detection of its class, off a hold later.
MOTION_DETECTED_KEY: Final = "motion_detected"
PERSON_DETECTED_KEY: Final = "person_detected"
PET_DETECTED_KEY: Final = "pet_detected"
VEHICLE_DETECTED_KEY: Final = "vehicle_detected"
# A camera's sound sensors, built where its model declares the detection.
SOUND_DETECTED_KEY: Final = "sound_detected"
CRYING_DETECTED_KEY: Final = "crying_detected"
# The bus event for every push no entity consumes.
EVENT_EUFY_HOME_SECURITY: Final = "eufy_home_security_event"
# The detection's own time as an ISO timestamp, never its arrival time.
ATTR_TRIGGERED_AT: Final = "triggered_at"
# The name eufy recognised, on an identified person only.
ATTR_PERSON_NAME: Final = "person_name"
# The station's alarm lifecycle event: triggered, stopped, delay.
ALARM_EVENT_KEY: Final = "alarm"
# The station's guard-mode change event, fired only from an authenticated push.
ARMING_EVENT_KEY: Final = "arming"
# A catalogued doorbell's ring event.
DOORBELL_EVENT_KEY: Final = "doorbell"
# Who changed the guard mode, as a source label (keypad, key fob, app), never the
# sender-supplied user name.
ATTR_CHANGED_BY: Final = "changed_by"
# Whether the frame or push behind an alarm event is proven to come from the station or
# from eufy. One that is not still fires the event, marked False; a genuine alarm often is.
ATTR_AUTHENTICATED: Final = "authenticated"
# Who stopped the alarm, on an alarm_stopped fired from the library's AlarmChanged:
# the library's AlarmStopSource name (app, keypad, homebase), absent when unknown.
ATTR_STOP_SOURCE: Final = "stop_source"
# The guard mode the user selected, beside the panel state that shows the mode in
# force: "schedule" while a schedule drives the station.
ATTR_SELECTED_MODE: Final = "selected_mode"
# While the panel shows pending: the entry delay's seconds and when it runs out (UTC).
ATTR_DELAY_SECONDS: Final = "delay_seconds"
ATTR_DELAY_UNTIL: Final = "delay_until"

STEP_USER: Final = "user"
# Reauth: the new password, then (only when another client holds the session) an
# explicit confirmation before Home Assistant takes it back.
STEP_REAUTH_CONFIRM: Final = "reauth_confirm"
STEP_REAUTH_TAKE_OVER: Final = "reauth_take_over"
# The re-authentication form of one sign-in country other than the login country in use.
STEP_REAUTH_COUNTRY: Final = "reauth_country"
# The same form with the password required: no saved one is of use for that country.
STEP_REAUTH_COUNTRY_PASSWORD: Final = "reauth_country_password"
# In a re-authentication flow's init data: the login scope to sign in to (none: the login
# country's), the issue key of the repair whose fix opened the dialog, and whether eufy refused
# the saved password for that country (in the repair's issue data too).
DATA_SCOPE: Final = "scope"
DATA_OPENED_BY: Final = "opened_by"
DATA_PASSWORD_REFUSED: Final = "password_refused"
# The user-started sign-in from the entry's menu; the take-over
# confirmation above is shared with reauth.
STEP_RECONFIGURE: Final = "reconfigure"
# The code of eufy's two-step verification, after any of the steps above signed in.
STEP_VERIFY_CODE: Final = "verify_code"
CONF_VERIFY_CODE: Final = "verify_code"
# eufy's captcha, when any of the steps above meets it: the picture, or (when the
# picture is not an image data URI) the same form without it.
STEP_CAPTCHA: Final = "captcha"
STEP_CAPTCHA_NO_PICTURE: Final = "captcha_no_picture"
CONF_CAPTCHA_ANSWER: Final = "captcha_answer"
# Fetch another picture instead of answering (no sign-in).
CONF_NEW_CAPTCHA: Final = "new_captcha"

# Config-flow form errors (config.error in strings.json). Each string is a remedy.
ERROR_INVALID_EMAIL: Final = "invalid_email"
ERROR_LOGIN_CHALLENGE: Final = "login_challenge"
ERROR_INVALID_AUTH: Final = "invalid_auth"
ERROR_LOGIN_LIMITED: Final = "login_limited"
ERROR_SESSION_REPLACED: Final = "session_replaced"
ERROR_CANNOT_CONNECT: Final = "cannot_connect"
# eufy did not take the two-step code (wrong or expired); a new one may be on its way.
ERROR_INVALID_VERIFY_CODE: Final = "invalid_verify_code"
# eufy refused the code answer outright and dropped the pending sign-in; a new sign-in
# e-mails a new code.
ERROR_VERIFICATION_REFUSED: Final = "verification_refused"
# eufy refused the sign-in itself (HTTP 401) without rejecting the password; there is no
# session, and the next submit is a new sign-in.
ERROR_LOGIN_REFUSED: Final = "login_refused"
# eufy refused the sign-in under the one country it was for.
ERROR_COUNTRY_REFUSED: Final = "country_refused"
# eufy refused the password for the one country the sign-in was for.
ERROR_COUNTRY_PASSWORD: Final = "country_password_refused"
# No password typed, and no saved one that eufy accepts for that country: nothing was sent.
ERROR_PASSWORD_NEEDED: Final = "password_needed"
# eufy refused the new sign-in country; the next sign-in goes to the one still in use.
ERROR_NEW_COUNTRY_REFUSED: Final = "new_country_refused"
# The library's own sign-ins are spent, or too few are left for the password and the answer to
# eufy's question; that sign-in was not sent.
ERROR_SIGN_INS_SPENT: Final = "sign_ins_spent"
# eufy accepted the sign-in and refused the session it gave, which the flow does not keep;
# the next submit is a new sign-in.
ERROR_SESSION_REJECTED: Final = "session_rejected"
# eufy accepted a new account's sign-in and refused its session; the flow holds the client,
# and the same credentials ask only for the device list again.
ERROR_SESSION_REJECTED_KEPT: Final = "session_rejected_kept"
# eufy did not take the captcha answer (code 100033) and sent a new picture.
ERROR_INVALID_CAPTCHA: Final = "invalid_captcha"
# The captcha form was submitted with no characters and no request for a new picture.
ERROR_CAPTCHA_MISSING: Final = "captcha_missing"
# eufy no longer knew the key identity the picture came under (a re-key refusal of the
# answer); the form shows a new picture the flow fetched.
ERROR_CAPTCHA_EXPIRED: Final = "captcha_expired"

# Translated exceptions (the top-level "exceptions" key of strings.json).
EXC_AUTH_FAILED: Final = "auth_failed"
# An arm or disarm the station answered but did not apply.
EXC_GUARD_MODE_NOT_APPLIED: Final = "guard_mode_not_applied"
EXC_GUARD_MODE_NOT_SUPPORTED: Final = "guard_mode_not_supported"
EXC_GUARD_MODE_REJECTED: Final = "guard_mode_rejected"
EXC_GUARD_MODE_COMMAND_UNSUPPORTED: Final = "guard_mode_command_unsupported"
# A setting write the station answered but did not apply. The entity keeps
# the last value it read, so nothing shows a value the station never took.
EXC_SETTING_NOT_APPLIED: Final = "setting_not_applied"
# A write that changes one part of a value whose current state the device does not report
# (``CurrentValueUnknownError``); nothing was sent.
EXC_SETTING_VALUE_UNKNOWN: Final = "setting_value_unknown"
EXC_SETTING_REJECTED: Final = "setting_rejected"
EXC_SETTING_COMMAND_UNSUPPORTED: Final = "setting_command_unsupported"
# An arm or write the station refused for the account it was sent under (-104).
EXC_ACCOUNT_REJECTED: Final = "account_rejected"
# A setting write for a device the station cannot address: eufy's device list does
# not pair it to this station, or its cloud record names no usable slot. Both are ordinary
# runtime states rather than programming errors, so both are named.
EXC_SETTING_DEVICE_UNAVAILABLE: Final = "setting_device_unavailable"
# A setting write that timed out: it may still apply, the next poll shows whether it did.
EXC_SETTING_UNCONFIRMED: Final = "setting_unconfirmed"
# A setting value the library refused before sending (off its step, outside its domain).
EXC_SETTING_VALUE_INVALID: Final = "setting_value_invalid"
# A lamp switched while the setting that enables its control reads off; nothing sent.
EXC_LIGHT_CONTROL_OFF: Final = "light_control_off"
# A MiniBase Chime switched on while its doorbell already has as many on as it takes.
EXC_CHIME_LIMIT: Final = "chime_limit"
# An arm or disarm that could not reach the station.
EXC_STATION_UNREACHABLE: Final = "station_unreachable"
# The same for a station that connects on demand (a battery camera or lock without a
# HomeBase): it sleeps between commands, so the remedy is to try again.
EXC_ON_DEMAND_UNREACHABLE: Final = "on_demand_unreachable"
# A command or capture that failed while another client's login had ended the eufy
# session: waking a battery device needs a key from eufy, which
# refuses the ended session. The remedy is the account's repair, not the device.
EXC_SESSION_REPLACED_SEE_REPAIRS: Final = "session_replaced_see_repairs"
# An arm or disarm refused because the station rejects even its re-fetched key.
EXC_STATION_KEY_REJECTED: Final = "station_key_rejected"
# An arm or disarm refused because eufy serves no key the station can use.
EXC_STATION_KEY_UNUSABLE: Final = "station_key_unusable"
# A command refused because the station's handshake reply has a form the library does not
# read (UnsupportedConnInitError); no retry or key fetch changes it.
EXC_CONNECTION_UNSUPPORTED: Final = "connection_unsupported"
# An arm or disarm that needed eufy's cloud, which refused or was down.
EXC_CLOUD_UNAVAILABLE: Final = "cloud_unavailable"
# No cached device list and no cloud to fetch one from: setup retries.
EXC_CACHE_UNAVAILABLE: Final = "cache_unavailable"
# A "Refresh device list" press whose cloud fetch failed; nothing changed.
EXC_DEVICE_LIST_REFRESH_FAILED: Final = "device_list_refresh_failed"
# A preset or live capture pressed while the library holds the camera for another
# capture; nothing was sent. The busy rule is the library's.
EXC_CAPTURE_IN_PROGRESS: Final = "capture_in_progress"
# A preset capture for a slot the last read showed unset; nothing was sent.
EXC_PRESET_NOT_SET: Final = "preset_not_set"
# A preset action on a camera whose model has no pan/tilt presets.
EXC_PRESETS_UNSUPPORTED: Final = "presets_unsupported"
# A preset capture on a camera that has presets but no preset picture behind its station.
EXC_PRESET_IMAGE_UNSUPPORTED: Final = "preset_image_unsupported"
# A default-preset write the camera refused with -502, its "set anyway?" question.
# Never answered with confirm on the user's behalf.
EXC_DEFAULT_PRESET_NEEDS_CONFIRMATION: Final = "default_preset_needs_confirmation"
# A pan/tilt step the camera refused: it was still moving after the library's one resend.
EXC_PAN_TILT_NOT_APPLIED: Final = "pan_tilt_not_applied"
EXC_PAN_TILT_UNSUPPORTED: Final = "pan_tilt_unsupported"
# The zoom action on a pan/tilt camera whose model has no zoom.
EXC_ZOOM_UNSUPPORTED: Final = "zoom_unsupported"
EXC_ZOOM_NEEDS_SINGLE_VIEW: Final = "zoom_needs_single_view"
# A zoom the library refused while the camera's live view shows its fixed lens alone.
EXC_ZOOM_FIXED_LENS_VIEW: Final = "zoom_fixed_lens_view"
# A zoom outside 1x to the model's largest zoom (``Station.max_zoom``).
EXC_ZOOM_OUT_OF_RANGE: Final = "zoom_out_of_range"
# A camera command the station refused with receipt -108: it does not handle it.
EXC_PTZ_COMMAND_NOT_HANDLED: Final = "ptz_command_not_handled"
# A save into a camera that already stores its most slots; nothing was sent when the
# last read showed it.
EXC_PRESETS_FULL: Final = "presets_full"
# A save the camera took without the read-back showing the slot stored.
EXC_PRESET_NOT_SAVED: Final = "preset_not_saved"
# A save with make_default: stored, but the read-back does not show it as default.
EXC_PRESET_SAVED_NOT_DEFAULT: Final = "preset_saved_not_default"
# A delete the camera took while the read-back still shows the slot in use.
EXC_PRESET_NOT_DELETED: Final = "preset_not_deleted"
# A slot index the camera does not have; nothing was sent.
EXC_PRESET_SLOT_UNKNOWN: Final = "preset_slot_unknown"
EXC_PRESET_SAVE_UNSUPPORTED: Final = "preset_save_unsupported"
EXC_PRESET_DELETE_UNSUPPORTED: Final = "preset_delete_unsupported"
EXC_PRESET_DEFAULT_UNSUPPORTED: Final = "preset_default_unsupported"
# A preset picture from the card that is no JPEG or too large; nothing was stored.
EXC_PRESET_IMAGE_INVALID: Final = "preset_image_invalid"
# The record action: one capture per camera at a time; nothing was started.
EXC_RECORDING_IN_PROGRESS: Final = "recording_in_progress"
# The record action with the event history off: a clip has nowhere to go.
EXC_RECORDING_NEEDS_HISTORY: Final = "recording_needs_history"
# The record action on a camera without a live stream.
EXC_RECORDING_UNSUPPORTED: Final = "recording_unsupported"
# A live open past the sessions per HomeBase option (LiveStreamLimitError).
EXC_LIVE_STREAM_LIMIT: Final = "live_stream_limit"
# A live open while another camera has the station's one live call (LiveCallBusyError).
EXC_LIVE_CALL_BUSY: Final = "live_call_busy"
# A capture the camera did not deliver: not woken, or no keyframe in time.
EXC_CAMERA_UNAVAILABLE: Final = "camera_unavailable"
# A clip the camera delivered but that could not be stored (ffmpeg or the media folder).
EXC_RECORDING_FAILED: Final = "recording_failed"
# The stop_recording action with no clip running on the camera.
EXC_RECORDING_NOT_RUNNING: Final = "recording_not_running"
# A clip stopped before the camera sent its first picture: nothing was saved.
EXC_RECORDING_STOPPED_EMPTY: Final = "recording_stopped_empty"
# A security mode the select shows but cannot set (a custom mode, geofencing).
EXC_SECURITY_MODE_NOT_SETTABLE: Final = "security_mode_not_settable"
# A siren command the device acknowledged but never confirmed.
EXC_SIREN_NOT_CONFIRMED: Final = "siren_not_confirmed"
# A siren command the device answered with an error (a -108 receipt included).
EXC_SIREN_REJECTED: Final = "siren_rejected"
# A siren command the station refused for the account it was sent under (-104).
EXC_SIREN_ACCOUNT_REJECTED: Final = "siren_account_rejected"
# A siren command the library refused before sending: the alarm is not offered, or the
# device is not paired to the station in eufy's latest device list.
EXC_SIREN_UNSUPPORTED: Final = "siren_unsupported"
# A HomeBase siren duration above the longest the library sends; nothing was sent.
EXC_SIREN_DURATION_INVALID: Final = "siren_duration_invalid"
# A repeated alarm test refused: another one runs on the same station; nothing was sent.
EXC_SIREN_REPEAT_ACTIVE: Final = "siren_repeat_active"
# A repeated alarm test duration outside the library's range; nothing was sent.
EXC_SIREN_REPEAT_DURATION_INVALID: Final = "siren_repeat_duration_invalid"
# Seconds a lock or unlock may take in all, connect and send included: the library's cap on
# the whole call (``timeout=``), within which its own waits keep the eufy app's values. Over
# a station: a pending live stop's receipt 20, the command's result 20 (a busy result is
# resent at once only within 10 s of the call, inside the stop wait), the lock's answer 20,
# its state 30 = 90. Over MQTT: the broker's take 15, answer 20, state 30 = 65.
LOCK_COMMAND_TIMEOUT_SECONDS: Final = 95.0
# Seconds a lock waits for another entry's entity holding its unique id before a WARNING;
# a hand-over ends with the losing entry's unload, within Home Assistant's 10 s unload wait.
LOCK_HELD_WARNING_SECONDS: Final = 120
# Seconds an unload waits for the locks' MQTT account to stop before the client closes; a
# stop given up on still stops every client (the library tells each to stop before it
# waits). Inside Home Assistant's 10 s wait for an entry's unload tasks, with the client's
# close after it.
LOCK_MQTT_STOP_TIMEOUT_SECONDS: Final = 5.0
# Lock and unlock refused before anything is sent: the library cannot send to this lock
# (with the library's reason), or a command of the lock still waits.
EXC_LOCK_NOT_WRITABLE: Final = "lock_not_writable"
EXC_LOCK_COMMAND_WAITING: Final = "lock_command_waiting"
# A lock command's library error, one key per error class.
EXC_LOCK_GUEST: Final = "lock_guest"
EXC_LOCK_MQTT_REQUIRED: Final = "lock_mqtt_required"
EXC_LOCK_UNSUPPORTED: Final = "lock_unsupported"
EXC_LOCK_SERVED_BY_OTHER_ACCOUNT: Final = "lock_served_by_other_account"
EXC_LOCK_SERVED_BY_NO_ACCOUNT: Final = "lock_served_by_no_account"
EXC_LOCK_DEVICE_BUSY: Final = "lock_device_busy"
EXC_LOCK_COMMAND_REJECTED: Final = "lock_command_rejected"
EXC_LOCK_NOT_MOVED: Final = "lock_not_moved"
EXC_LOCK_TIMEOUT: Final = "lock_timeout"
EXC_LOCK_UNREACHABLE: Final = "lock_unreachable"
EXC_LOCK_COMMAND_FAILED: Final = "lock_command_failed"
# A lock command that needed the cloud or the station's key and did not get it.
EXC_LOCK_SESSION_REPLACED: Final = "lock_session_replaced"
EXC_LOCK_CLOUD_UNAVAILABLE: Final = "lock_cloud_unavailable"
EXC_LOCK_KEY_REJECTED: Final = "lock_key_rejected"
EXC_LOCK_KEY_UNUSABLE: Final = "lock_key_unusable"
# A lock command ended by the entry's unload before the lock reported.
EXC_LOCK_COMMAND_CANCELLED: Final = "lock_command_cancelled"
# An open or close of a garage door whose position is unknown; nothing was sent.
EXC_GARAGE_DOOR_POSITION_UNKNOWN: Final = "garage_door_position_unknown"
# An open or close of a garage door while another command of that door, or of the other
# door on its camera, waits for its report; nothing was sent.
EXC_GARAGE_DOOR_MOVING: Final = "garage_door_moving"
EXC_GARAGE_OTHER_DOOR_MOVING: Final = "garage_other_door_moving"

# Repair issue translation keys (the top-level "issues" key of strings.json). Each
# issue id is the key followed by the entry id, and for a station's issue the
# station's device-registry id: never a serial.
# Another client's login ended the session; fixable by one confirmed login.
ISSUE_SESSION_REPLACED: Final = "session_replaced"
# eufy refuses the session of a sign-in that needed an e-mailed code, and nothing signs in
# again by itself; fixable by a sign-in the user makes.
ISSUE_SESSION_REFUSED: Final = "session_refused"
# A sign-in country asked for that eufy does not serve yet, while the countries before it
# stay in use: with a question only the user can answer (fixable by a sign-in), or not.
ISSUE_COUNTRY_SIGN_IN: Final = "country_sign_in"
ISSUE_COUNTRY_WAITING: Final = "country_waiting"
# eufy is refusing sign-ins, with a known wait.
ISSUE_LOGIN_LIMITED: Final = "login_limited"
# The same, when eufy gave no wait: no English is ever passed as a placeholder.
ISSUE_LOGIN_LIMITED_NO_WAIT: Final = "login_limited_no_wait"
# The library's own login budget on one cluster is spent; eufy refused nothing.
ISSUE_LOGIN_BUDGET: Final = "login_budget"
# A station rejects even its re-fetched key; fixable by releasing the latch.
ISSUE_KEY_REJECTED: Final = "key_rejected"
# A station's key or owner id was fetched again without a sign-in.
ISSUE_CREDENTIALS_REFRESHED: Final = "credentials_refreshed"
# The same, and it cost one eufy sign-in.
ISSUE_CREDENTIALS_REFRESHED_LOGIN: Final = "credentials_refreshed_login"
# A station stamps its records with another owner account, so it may drop our
# commands silently. Neither account id is ever kept or shown.
ISSUE_ACCOUNT_ID_MISMATCH: Final = "account_id_mismatch"
# Cloud push is switched on but not listening; the library keeps retrying.
ISSUE_PUSH_NOT_RUNNING: Final = "push_not_running"
# Cloud push is off, and a served station does not push its detections over the LAN.
ISSUE_PUSH_NEEDED: Final = "push_needed"
# The guard mode in force holds back the detections of devices of a station.
ISSUE_MODE_HOLDS_DETECTIONS: Final = "mode_holds_detections"
# The same, when no armed mode the station reports sends them.
ISSUE_MODE_HOLDS_DETECTIONS_NOWHERE: Final = "mode_holds_detections_nowhere"
# The cloud holds no key for the cipher a station named, under the station's owner.
ISSUE_CIPHER_UNAVAILABLE: Final = "cipher_unavailable"
# The cloud answers for the cipher a station named, but no record carries its key.
ISSUE_CIPHER_KEY_MISSING: Final = "cipher_key_missing"
# eufy serves a station a key that does not parse (the legacy RSA handshake); no
# re-fetch helps, so the issue is not fixable.
ISSUE_KEY_UNUSABLE: Final = "key_unusable"
# A station whose handshake reply has a form the library does not read yet; not fixable.
ISSUE_CONNECTION_UNSUPPORTED: Final = "connection_unsupported"
# The account lists no devices in any eufy cloud region, and none is asked again.
ISSUE_NO_DEVICES: Final = "no_devices"
# Invitations sent to the account that it has not accepted in the eufy app.
ISSUE_PENDING_INVITES: Final = "pending_invites"
# eufy lists a station whose P2P id local connections do not accept; it is left out.
ISSUE_STATION_P2P_ID_UNSUPPORTED: Final = "station_p2p_id_unsupported"
# eufy lists a station, or a camera, doorbell or lock on its own, that the eufy app reaches
# only over WebRTC, whose device-list entry lacks what the WebRTC link needs; it and its
# devices are left out.
ISSUE_STATION_WEBRTC_ONLY: Final = "station_webrtc_only"
# Such a device the WebRTC option would serve; left out while it is off.
ISSUE_STATION_WEBRTC_OPTION: Final = "station_webrtc_option"
# Such a device still left out with the option on: the library could not load its WebRTC
# part.
ISSUE_STATION_WEBRTC_UNAVAILABLE: Final = "station_webrtc_unavailable"
# eufy lists a device whose serial is not letters and digits; it is left out.
ISSUE_DEVICE_SERIAL_UNSUPPORTED: Final = "device_serial_unsupported"
# Controls of a setting's versions the eufy app does not use are on; fixable by a reset
# to the app's defaults.
ISSUE_VARIANT_RESET: Final = "variant_reset"
# A station on Home Assistant's own network connects only through eufy's servers: its
# replies to the LAN search do not arrive (a firewall drops them).
ISSUE_LAN_REPLY_BLOCKED: Final = "lan_reply_blocked"
# A camera's recordings are end-to-end encrypted with the eufy app's Local Advanced
# Encryption (the user's PIN-protected key): the event-videos sync gives them up.
ISSUE_RECORDINGS_PIN_PROTECTED: Final = "recordings_pin_protected"
# A camera's event pictures are protected by the eufy app's Video Encryption (Local
# Advanced Encryption): the previous image stays shown.
ISSUE_PICTURES_VIDEO_ENCRYPTED: Final = "pictures_video_encrypted"

# Camera snapshots. The camera entity's unique-id key; it has no name of its
# own, the camera is its device.
CAMERA_KEY: Final = "camera"
# The per-camera "Capture live image" button's translation key and the key of its unique
# id: one live keyframe on demand, which wakes a battery camera.
CAPTURE_LIVE_IMAGE_KEY: Final = "capture_live_image"
# The "Refresh image" button's translation key and unique-id key: the
# image of the camera's newest recorded event, per the Camera image option. It never
# wakes a camera paired to a HomeBase; it wakes a standalone one (its still is a command).
REFRESH_IMAGE_KEY: Final = "refresh_image"
# The account's "Refresh device list" button's translation key and unique-id key:
# one cloud device-list fetch per press.
REFRESH_DEVICE_LIST_KEY: Final = "refresh_device_list"
# Pan/tilt presets. The per-camera "Refresh presets" CONFIG
# button's translation key and unique-id key: one slot read per press, which wakes a
# battery camera; never pressed by setup.
REFRESH_PRESETS_KEY: Final = "refresh_presets"
# The per-slot "Capture preset n" button's translation key (its unique-id key carries
# the slot index, see presets.preset_capture_key), and the camera entity service's
# name.
CAPTURE_PRESET_KEY: Final = "capture_preset"
SERVICE_CAPTURE_PRESET: Final = CAPTURE_PRESET_KEY
# The per-slot "Preset n image" image entity's translation key.
PRESET_IMAGE_KEY: Final = "preset_image"
# The per-camera "Last event" image entity (the camera's shown detection image).
LAST_EVENT_IMAGE_KEY: Final = "last_event"
# The per-camera "Default preset" CONFIG select's translation key and unique-id key:
# the slot the camera returns to on its own when idle.
DEFAULT_PRESET_KEY: Final = "default_preset"
# The live-view preset select, and its option for "wherever the camera stands".
LIVE_PRESET_KEY: Final = "live_preset"
LIVE_PRESET_CAMERA_DEFAULT: Final = "camera_default"
# The station's security-mode select: translation key and unique-id key.
SECURITY_MODE_KEY: Final = "security_mode"
# The pan/tilt step buttons' translation and unique-id keys, one fixed step each.
PAN_LEFT_KEY: Final = "pan_left"
PAN_RIGHT_KEY: Final = "pan_right"
TILT_UP_KEY: Final = "tilt_up"
TILT_DOWN_KEY: Final = "tilt_down"
# The "Save current view" button's translation and unique-id key.
SAVE_VIEW_KEY: Final = "save_view"
# The siren's translation and unique-id key: a camera's own siren, or the HomeBase's.
SIREN_KEY: Final = "siren"
# The lock entity's translation and unique-id key.
LOCK_KEY: Final = "lock"
# The lock's Lock operation event.
LOCK_OPERATION_EVENT_KEY: Final = "lock_operation"
# The lock operation's method (fingerprint, keypad, app, ...) and action (locked, unlocked).
ATTR_LOCK_SOURCE: Final = "source"
ATTR_LOCK_ACTION: Final = "action"
# The garage door cover's unique-id key (``garage_door_<door>``) and translation key; a
# camera with two doors names them with the door's letter (``GARAGE_DOOR_LETTERED_KEY``).
GARAGE_DOOR_KEY: Final = "garage_door"
GARAGE_DOOR_LETTERED_KEY: Final = "garage_door_lettered"
# The lock entity's attributes: the library's lock state name and the reported raw value.
ATTR_LOCK_STATE: Final = "lock_state"
ATTR_RAW_VALUE: Final = "raw_value"
# The HomeBase siren's length when turn_on names no duration.
STATION_SIREN_DEFAULT_SECONDS: Final = 30
# How long a HomeBase session may be down before its entities show unavailable: the
# library reconnects within about a second, so a drop that recovers within this is no
# outage (library guide, Availability).
CONNECTION_LOSS_GRACE_SECONDS: Final = 10
# The live-view zoom number's translation and unique-id key.
LIVE_ZOOM_KEY: Final = "live_zoom"
# The live-view zoom slider's step, and the step of one zoom action.
LIVE_ZOOM_STEP: Final = 0.5
ZOOM_ACTION_STEP: Final = 1.0
# The camera entity's pan/tilt/zoom actions, for camera cards.
SERVICE_PAN_TILT: Final = "pan_tilt"
SERVICE_GOTO_PRESET: Final = "goto_preset"
SERVICE_ZOOM: Final = "zoom"
SERVICE_SAVE_PRESET: Final = "save_preset"
SERVICE_DELETE_PRESET: Final = "delete_preset"
# The camera entity's record action, its field and its response keys.
SERVICE_RECORD: Final = "record"
SERVICE_STOP_RECORDING: Final = "stop_recording"
ATTR_DURATION: Final = "duration"
ATTR_MEDIA_CONTENT_ID: Final = "media_content_id"
ATTR_COMPLETE: Final = "complete"
# A HA-side cap on one remux of a clip to MP4 (a stream copy, no decode).
CLIP_REMUX_TIMEOUT_SECONDS: Final = 60
# Recordings sync: the catch-up interval, the first pass after setup (keeps setup
# itself free of station queries), the clip length assumed when the camera reports
# none, the attempts per recording, and a HA-side cap on one download.
RECORDING_SYNC_INTERVAL_SECONDS: Final = 15 * 60
RECORDING_SYNC_FIRST_DELAY_SECONDS: Final = 60
RECORDING_DEFAULT_CLIP_SECONDS: Final = 30
RECORDING_MAX_ATTEMPTS: Final = 3
RECORDING_DOWNLOAD_TIMEOUT_SECONDS: Final = 300
# The save_preset action's second field.
ATTR_MAKE_DEFAULT: Final = "make_default"
# The highest slot index a preset action accepts: a pan/tilt camera reports ten slots.
PRESET_MAX_INDEX: Final = 9
# The pan_tilt and zoom actions' field, and its values.
ATTR_DIRECTION: Final = "direction"
ZOOM_IN: Final = "in"
ZOOM_OUT: Final = "out"
# The capture_preset and goto_preset actions' field: the slot index as the camera reports it.
ATTR_PRESET: Final = "preset"
# The preset image entity's one attribute: its slot index, never a path.
ATTR_PRESET_INDEX: Final = "preset_index"
# A HA-side cap on one whole preset job (Station.async_preset_image), above the library's
# worst case, term by term: the go-to's wait for a pending live stop's receipt (20 s,
# MEDIA_STOP_RECEIPT_WAIT) and its result (20 s from the send, COMMAND_RESULT_TIMEOUT; a
# busy answer is resent only within 10 s of the call, RESULT_RESEND_WINDOW, the stop wait
# included, so a resend ends earlier); on a multi-camera open behind a HomeBase 3 (T8172,
# T8172E, T8174) the lens read (3 s, LENS_READ_TIMEOUT, plus 1 s PARAM_SETTLE); the drain
# (5 s, MEDIA_DRAIN_MAX) and the first frame (25 s, MEDIA_LIVE_FIRST_FRAME_TIMEOUT; the 7 s
# settle falls inside it); the preset re-read on that stream before its stop (30 s from its
# call, REQUEST_TIMEOUT, which covers a busy answer and its resend's result wait): 104 s
# in all. The library bounds each step itself; this only caps the whole.
PRESET_CAPTURE_TIMEOUT_SECONDS: Final = 109
# A HA-side cap on one slot read (Station.async_refresh_presets), above the library's
# worst case: its wait for a pending live stop's receipt (20 s, before any command on the
# connection), then the query's result (20 s from the send); the notify that answers it is
# waited until 30 s from the call (REQUEST_TIMEOUT) or the result, whichever is later, and
# a busy resend falls within 10 s of the call: 40 s in all.
PRESET_REFRESH_TIMEOUT_SECONDS: Final = 44
# The account service device's name. A plain name, not a translation key: device-name
# translations resolve from a cache that may be cold at setup (device_registry.py).
ACCOUNT_DEVICE_NAME: Final = "eufy account"
# Which tier the shown image came from: thumbnail, trigger_frame, detection_live or live.
ATTR_IMAGE_SOURCE: Final = "image_source"
# The codec of the camera's latest keyframe in this run (``hevc`` / ``h264``); absent before any.
ATTR_VIDEO_CODEC: Final = "video_codec"
# The still-cache name of a camera entity's still; a preset's is ``preset_<index>``.
CAMERA_STILL_NAME: Final = "camera"
# When the shown image was stored, as an ISO timestamp: differs for every stored image.
ATTR_IMAGE_UPDATED: Final = "image_updated"
# When another camera of the station was last opened while this one was live, waited for or
# just closed (``STREAM_ASK_SECONDS``).
ATTR_LIVE_TAKEN_OVER_AT: Final = "live_taken_over_at"
# Safety bounds on one media operation, so a station worker never hangs. The
# library bounds each step itself; these only cap the whole.
TRIGGER_FRAME_TIMEOUT_SECONDS: Final = 45
# A live keyframe (Station.async_snapshot), above the library's worst case, term by term:
# the wait for a pending live stop's receipt (20 s, when a view just ended on the
# connection); on a multi-camera open behind a HomeBase 3 the lens read that waits it
# out first (3 s, LENS_READ_TIMEOUT, plus 1 s PARAM_SETTLE) and then the drain (5 s; it
# overlaps the stop wait otherwise); the first frame (25 s) and the keyframe window
# (0.5 s): 54.5 s in all.
LIVE_SNAPSHOT_TIMEOUT_SECONDS: Final = 59
# A live image (Station.async_camera_image and async_event_image, LIVE): the live
# keyframe's 54.5 s, then on a pan/tilt camera the library's preset re-read on that
# stream before its stop (30 s from its call, REQUEST_TIMEOUT, which covers a busy answer
# and its resend's result wait): 84.5 s in all. A full-resolution image adds the
# library's hold (snapshots.capture_timeout).
LIVE_IMAGE_TIMEOUT_SECONDS: Final = 89
# A live image of a camera the library streams on a WebRTC live call (Station.async_camera_image,
# LIVE; no full resolution there), above the library's bound for one such image: the job runs
# until its deadline (RTC_LIVE_IMAGE_TIMEOUT less STOP_TIMEOUT, 575 s), then the own call's
# live stop (5 s, STOP_TIMEOUT): 580 s, station.RTC_LIVE_IMAGE_TIMEOUT. Only closing a TURN
# allocation on an unreachable TURN server is outside it, so cut by this cap.
RTC_LIVE_IMAGE_TIMEOUT_SECONDS: Final = 585
# The thumbnail tier (Station.async_event_thumbnail): the library's own bounds are the
# wait for a pending live stop's receipt (20 s), a 15 s history query
# (StationSession.async_history_record) and a 12 s still fetch (the method's timeout
# default), 47 s in all. The cap sits above that, so it never cuts a library-bounded step
# short and only catches a path the library leaves unbounded (e.g. a wait for the
# command lock).
THUMBNAIL_TIMEOUT_SECONDS: Final = 50
FFMPEG_DECODE_TIMEOUT_SECONDS: Final = 20
# The Refresh image job (Station.async_camera_image): the library waits for a pending
# live stop's receipt (20 s), walks the history back at least one page per day over
# CAMERA_IMAGE_DAYS = 7 days, each page bounded at 15 s
# (StationSession.async_list_history), then fetches the still in at most 12 s: 137 s
# with one page a day. The trigger-frame cap is the same 125 s plus
# TRIGGER_FRAME_TIMEOUT_SECONDS instead of the still fetch. The pages hold every
# device's rows of the day (the library picks the camera's), so a day whose other
# devices' rows come before the camera's newest one takes more pages, and a page left
# unanswered is asked once more; the library bounds no walk, so a slow station can still
# reach a cap; the job then fails like a library failure and the image is kept.
REFRESH_THUMBNAIL_TIMEOUT_SECONDS: Final = 140
REFRESH_TRIGGER_FRAME_TIMEOUT_SECONDS: Final = 170
# How long the copy of a matched recording (recording_match.py) waits for its trigger
# frame job: the fetch's cap plus the decode's. A longer stills queue only delays the
# frame; the copy goes on without the still's name.
MATCHED_FRAME_WAIT_SECONDS: Final = TRIGGER_FRAME_TIMEOUT_SECONDS + FFMPEG_DECODE_TIMEOUT_SECONDS
# One deferred thumbnail attempt for a detection whose history row had no
# thumbnail yet and whose own trigger frame did not land. 60 s is the app's default
# clip length and the live cameras' value (clip_length, command 1249, range 10-120 s).
# Not measured.
THUMBNAIL_RETRY_DELAY_SECONDS: Final = 60
# A standalone camera's detection still (Station.async_event_image, THUMBNAIL): the
# library returns the camera's newest still only when it is the detection's; one not
# written yet is asked for again after the retry delay, and at a mains-powered camera once
# more at the third look, counted from the detection's arrival. The first attempt waits for
# the camera to write the still: two samples found an older still 4-5 s after the push and
# the detection's own 24 s after it. A user's T8417, looked at every 20 s or so, had it
# after about 20 s for 62 of 68 detections, 43 s for 5 and 66 s for one.
STANDALONE_THUMBNAIL_DELAY_SECONDS: Final = 15
STANDALONE_IMAGE_RETRY_DELAY_SECONDS: Final = 20
STANDALONE_THIRD_LOOK_SECONDS: Final = 70
# The largest decoded JPEG kept in memory; a 3840x2160 frame is well under 2 MB.
MAX_JPEG_BYTES: Final = 16 * 1024 * 1024
# The camera still proxy asks for a new image this often at most; the image is cached,
# so this bounds the work of a stream view, not the station's.
CAMERA_FRAME_INTERVAL_SECONDS: Final = 30

# Live video: the camera's MPEG-TS, served over Home Assistant's own
# HTTP server and passed through untouched, because nothing on this host may decode or
# re-encode video (measured on hardware: decoding one 4K HEVC stream is 0.58x
# realtime with four cores saturated, remuxing it about 2% of one core).
#
# The route the stream view answers on. The camera serial in the path is a deliberate
# exception to the redaction rule (the library's guide advises a random token): the
# endpoint serves loopback peers only, go2rtc's log is local, and the URL is never logged.
STREAM_URL_PATH: Final = "/api/eufy_home_security/stream/{device_sn}"
STREAM_VIEW_NAME: Final = "api:eufy_home_security:stream"
# The stream URL's query key for the instance secret; the stream component redacts it.
STREAM_AUTH_PARAM: Final = "auth"
# Headers a reverse proxy adds; a stream request carrying any of them is refused.
STREAM_FORWARDING_HEADERS: Final = (
    "Forwarded",
    "X-Forwarded-For",
    "X-Forwarded-Host",
    "X-Forwarded-Proto",
    "X-Real-IP",
)
# MPEG-TS. The library muxes it; the integration writes the bytes through.
STREAM_CONTENT_TYPE: Final = "video/mp2t"
# How long a capture waits for a live view it ends to close before proceeding anyway.
# Not a library timeout: the library bounds its own steps, and this only stops a slow
# close holding up a time-critical detection still.
STREAM_YIELD_TIMEOUT_SECONDS: Final = 5
# How long a viewer's request for a camera may end another camera's live view. A player dials
# the URL at once, but go2rtc serves a viewer who joins a stream it lost at its next redial,
# up to 60 s later.
STREAM_ASK_SECONDS: Final = 75

# The setting and choice a setting takes effect under (``power_mode=custom``), present
# only on a setting the library marks with ``applies_when``.
ATTR_APPLIES_WHEN: Final = "applies_when"
# The library's label of the value in ``applies_when``, when it has one.
ATTR_APPLIES_WHEN_LABEL: Final = "applies_when_label"
# On a controlling setting: dependent setting key -> the option label it applies at.
ATTR_CONTROLS: Final = "controls"
# The library's section id of a setting (``Setting.section``), for templates.
ATTR_SECTION: Final = "section"
# Where a setting's value comes from: ``p2p``, ``notify`` (the station's parameter
# notify), ``cloud`` or ``app_default`` (``StationState.setting_source``); absent while
# there is no value.
ATTR_VALUE_SOURCE: Final = "value_source"
# A setting value that is JSON (an object or array), never shown as the state.
ATTR_VALUE: Final = "value"
# On a member of a setting's variant group: whether the eufy app uses this member for the
# device (``Station.setting_in_use``); absent when the library cannot tell.
ATTR_IN_USE: Final = "in_use"

# Setting keys whose write changes the picture size a camera sends: a running live view
# is ended so the next open starts at the new size (an MPEG-TS stream cannot carry a
# size change).
PICTURE_CHANGING_SETTINGS: Final = frozenset({"live_streaming_resolution"})

# The translation key of an accessory's siren, which runs the short alarm test (its
# unique-id key stays ``SIREN_KEY``).
ALARM_TEST_KEY: Final = "alarm_test"
# On an accessory's siren: whether its on state comes from an alarm test, not from an
# alarm the station runs; False while off.
ATTR_ALARM_TEST: Final = "alarm_test"
# On an accessory's siren with repeated alarm tests: when the running repeat ends (UTC),
# None when none runs.
ATTR_MANAGED_ALARM_ENDS_AT: Final = "managed_alarm_ends_at"
# A doorbell's MiniBase Chimes (``chimes.py``): translation keys and the unique-id suffixes
# of each chime's ringtone, volume and switch on the doorbell's device.
CHIME_TONE_KEY: Final = "chime_tone"
CHIME_VOLUME_KEY: Final = "chime_volume"
CHIME_ENABLED_KEY: Final = "chime_enabled"
# A doorbell's quick responses (``quick_responses.py``): the select, the action and its fields.
QUICK_RESPONSE_KEY: Final = "quick_response"
SERVICE_PLAY_QUICK_RESPONSE: Final = "play_quick_response"
ATTR_DEVICE_ID: Final = "device_id"
ATTR_VOICE_ID: Final = "voice_id"
# On the quick response select: option -> the response's id, for the action; unrecorded.
ATTR_VOICE_IDS: Final = "voice_ids"
# The library sends no quick response to this device (``reason``); nothing was sent.
EXC_QUICK_RESPONSE_UNSUPPORTED: Final = "quick_response_unsupported"
# The action's device is no device a station of a loaded account serves; nothing was sent.
EXC_QUICK_RESPONSE_DEVICE_UNKNOWN: Final = "quick_response_device_unknown"
# A response id that is no 32-bit integer; nothing was sent.
EXC_QUICK_RESPONSE_ID_INVALID: Final = "quick_response_id_invalid"
# The station refused the play or the list query (its code).
EXC_QUICK_RESPONSE_REJECTED: Final = "quick_response_rejected"
# No result for the play within the library's result wait, or no list within its request
# timeout.
EXC_QUICK_RESPONSE_NO_ANSWER: Final = "quick_response_no_answer"
# The station could not be reached (session, key or cloud); see its repairs.
EXC_QUICK_RESPONSE_UNREACHABLE: Final = "quick_response_unreachable"
# The per-mode actions action (``mode_actions.py``) and its mode field; each action flag
# is a field of its own, named as the library names it.
SERVICE_SET_MODE_ACTIONS: Final = "set_mode_actions"
ATTR_MODE: Final = "mode"
# No device or entity targeted, or an area, floor or label; nothing was sent.
EXC_MODE_ACTIONS_NO_TARGET: Final = "mode_actions_no_target"
# A target that is no device of a loaded account; nothing was sent.
EXC_MODE_ACTIONS_DEVICE_UNKNOWN: Final = "mode_actions_device_unknown"
# A device whose kind has no per-mode actions (a HomeBase, a lock, a keypad); nothing sent.
EXC_MODE_ACTIONS_NO_ACTIONS: Final = "mode_actions_no_actions"
# No action flag given; nothing was sent.
EXC_MODE_ACTIONS_NO_FLAGS: Final = "mode_actions_no_flags"
# A flag the device's kind, type and serial do not have; nothing was sent.
EXC_MODE_ACTIONS_FLAG_UNSUPPORTED: Final = "mode_actions_flag_unsupported"
# A mode that is neither a mode id nor one of the station's mode names; nothing was sent.
EXC_MODE_ACTIONS_MODE_UNKNOWN: Final = "mode_actions_mode_unknown"
# A mode without per-device actions (Off, Disarmed, Schedule, Geofencing); nothing sent.
EXC_MODE_ACTIONS_MODE_NO_ACTIONS: Final = "mode_actions_mode_no_actions"
# The library refused before sending (``UnsupportedError``: its reason).
EXC_MODE_ACTIONS_UNSUPPORTED: Final = "mode_actions_unsupported"
# A station whose mode tables the library grades unknown (its reason); nothing was sent.
EXC_MODE_ACTIONS_STATION_UNSUPPORTED: Final = "mode_actions_station_unsupported"
# Flags that clash in one write (``ValueError``: its reason); nothing was sent.
EXC_MODE_ACTIONS_INVALID: Final = "mode_actions_invalid"
# A fresh read that lacks a device or its current actions (``CurrentValueUnknownError``:
# the devices); nothing was sent.
EXC_MODE_ACTIONS_VALUE_UNKNOWN: Final = "mode_actions_value_unknown"
# A read-back that does not show the write (``CommandNotAppliedError``: its reason).
EXC_MODE_ACTIONS_NOT_APPLIED: Final = "mode_actions_not_applied"
# The station refused the table write (its code).
EXC_MODE_ACTIONS_REJECTED: Final = "mode_actions_rejected"
# No answer within the library's wait; the write may still apply.
EXC_MODE_ACTIONS_UNCONFIRMED: Final = "mode_actions_unconfirmed"
