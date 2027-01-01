// eufy camera card: a tile-style header, the picture (16:9, or the camera's own portrait shape) that shows the still
// until live view is started, pan/tilt/zoom and presets on the picture (cameras that have them), its history, and the
// camera's settings (staged; Set sends). Several cameras: the name opens a list to switch; every part follows it.
// Entities come from the camera's device (translation_key, else the library key in the unique id), so only
// `entity` is required; the settings rows are the device's settings, in tabs by the integration's settings layout
// (the library's sections), a setting that applies only in one state of another nested under it.

const CARD_VERSION = '2027.01.01-1';

const INVALID = ['unavailable', 'unknown', 'none', ''];
const DOMAIN = 'eufy_home_security';
// Talk's reason when the camera's own switch keeps it off (talkback/status `blocked`), and those switches
const TALK_SWITCHES = ['speaker_on_off', 'microphone_on_off'];
const TALK_BLOCKED = { speaker_off: "the camera's speaker is off", microphone_off: "the camera's microphone is off" };
// Settings writes return after the station's read-back; a battery camera behind a HomeBase may need a wake first.
const PENDING_MS = 30000;
// A still or preset capture at the HomeBase's session budget ends the slot holder's view first (a few seconds)
const ACT_PENDING_MS = 30000;
const FAILED_MS = 10000;
const LIVE_S = 120;
// No picture by then ends the view. HA's players report no video while they still retry or fall back,
// so their reports never end it. First picture: ~3 s behind a HomeBase, ~5 s from a sleeping battery camera.
const START_TIMEOUT_MS = 60000;
const HLS_RETRY_MS = 1000;
// A failed first playlist is asked again after HLS_RETRY_MS, doubling per retry; HLS without a picture by then
// is asked again: a cold first playlist answers in ~11 s, and a failed request
// (a network error on it) goes unreported by HA's HLS player
const HLS_STALL_MS = 20000;
// A WebRTC picture whose frame count stands still this long after it played gets a new session, once per stall:
// go2rtc keeps a session on the codec it negotiated, so a camera that changes codec mid-stream leaves it frozen
const RTC_STALL_MS = 2000;
// The new session starts beside the frozen one, which stays until the new one shows video (closing the only
// session first lets go2rtc and the integration close the camera, and the new one wakes it again); a new session
// without video by then is dropped
const RTC_SWAP_MS = 10000;
// A WebRTC session without video before the first picture gets one more session this long later, beside it:
// go2rtc answers the video inactive while the camera sends a codec the browser cannot receive over WebRTC (a
// doorbell opening on H.265 for ~1.5 s, then H.264); a session started after the switch plays it. Without video
// there too, HLS, with the first session kept until HLS's first report (HA's stream worker holds the camera by
// then, or HLS failed and nothing will), so the camera is not closed in between.
const RTC_RETRY_MS = 3000;
// A WebRTC player with no report this long after it was attached gets HLS the same way (first picture ~3-5 s): HA's
// player reports nothing while it cannot connect (no direct path to HA and no TURN relay, e.g. behind a tunnel)
const RTC_HLS_MS = 12000;
// An HLS picture still this long after it played gets a new player, again every HLS_FREEZE_MS while it stays
// still: HA's HLS player does not get past a codec change, and a new one plays once HA's playlist holds only the
// new codec (about half a minute). HA's stream worker holds the camera, so the old player goes first.
const HLS_FREEZE_MS = 10000;
// New HLS players per still picture (HLS_TRIES * HLS_FREEZE_MS = 50 s); then the frozen one stays until it moves.
// The count restarts only after the picture moved for HLS_FREEZE_MS: a new player that plays a few seconds and
// stops again counts on.
const HLS_TRIES = 5;
const TOAST_MS = 4000;
// Moves (pan/tilt steps, go-to) waiting behind the running one; the integration returns a step after ~1.5 s
const MOVE_QUEUE = 3;
const COMPACT_W = 400;
// While the live picture plays, the controls over it fade this long after the last touch, click or mouse move on
// the picture (every width, full screen too); a tap or click on the picture brings them back
const CTL_HIDE_MS = 4000;
// Home Assistant's Android app hides the page for a moment while it moves it into or out of the browser's full
// screen: a hide in it or this soon after it changes ends a timed live view only once it lasts this long
const FS_HIDE_MS = 1500;
// Taps on the bare picture (`tap_to_live`, `double_tap_fullscreen`): a press that ends within TAP_SLOP px of where it
// began, with no second pointer down meanwhile (two pointers are a multi-touch gesture, never a tap). With
// `double_tap_fullscreen` a second tap within DTAP_MS (HA's own double-tap window) is a double tap, and a single tap
// acts only once that window has passed.
const TAP_SLOP = 10;
const DTAP_MS = 250;
// Digital zoom of the picture (`digital_zoom`, default on): a two-finger pinch or Ctrl + wheel (a trackpad pinch
// arrives as one) over the picture, 1x to DZ_MAX; dragging pans while zoomed, kept inside the frame. The plain wheel
// stays the page's scroll (in full screen the camera's own zoom). Back to 1x when the shown source changes (live view
// starts or stops, another camera, a history item, a new still) and on leaving full screen.
const DZ_MAX = 4;
// Wheel: scale factor exp(-deltaY * DZ_WHEEL) per event (a mouse notch of 100 px about 0.82 / 1.22)
const DZ_WHEEL = 0.002;
// Save view: the integration's command that keeps a frame as a preset's picture (preset_upload.py), and the frame:
// the live video drawn at most PRESET_PIC_W wide (aspect kept) as a JPEG, at the first quality whose size stays
// within PRESET_PIC_MAX (the integration's limit, under the websocket's message size)
const PRESET_IMAGE_WS = 'eufy_home_security/preset_image';
const PRESET_PIC_W = 1920;
const PRESET_PIC_Q = [0.85, 0.7, 0.5];
const PRESET_PIC_MAX = 2 * 1024 * 1024;
// The most preset slots a camera stores (the library's MAX_PRESET_SLOTS)
const PRESET_SLOTS = 5;
// A press held this long on a preset tile asks to replace that preset with the current view
const HOLD_MS = 600;
// Sections under the picture, as tabs: id, label, icon. One open at a time; pressing the open one closes it.
const SECTIONS = [['history', 'History', 'mdi:history'], ['settings', 'Settings', 'mdi:cog-outline']];
// The dropdown key of the camera list (several cameras); never a setting key (those are library keys)
const CAM_DD = '__cam';
// Picture shape: `picture` auto | landscape | portrait. Landscape is a 16:9 frame filled edge to edge; portrait
// shows the whole picture: a camera taller than wide in its own ratio (at least PORTRAIT_MIN), else (not known yet,
// or not taller than wide) in PORTRAIT_RATIO. Auto is portrait when the camera's picture is narrower than
// AUTO_PORTRAIT (width / height).
const PICTURE_MODES = ['auto', 'landscape', 'portrait'];
const PORTRAIT_RATIO = 3 / 4;
const PORTRAIT_MIN = 9 / 16;
const AUTO_PORTRAIT = 0.95;
// camera entity -> its picture's width / height (still or live video), shared by the cards on the page and kept in
// the browser (localStorage, RATIO_KEY + entity id) so a portrait card has its shape from the first render
const RATIO = new Map();
const RATIO_KEY = 'eufy-camera-card.ratio.';
const ratioOf = (id) => {
  if (!RATIO.has(id)) {
    let r = NaN;
    try { r = parseFloat(window.localStorage.getItem(RATIO_KEY + id)); } catch (e) { /* no storage */ }
    RATIO.set(id, r > 0 ? r : NaN);
  }
  return RATIO.get(id);
};
// The doorbell's Ring event (translation_key doorbell) shows as Ringing this long after a press
const RING_MS = 60000;
// Live view buttons (`live_buttons`) and the camera's switch on the still (`camera_switch`): the second press within
// LACT_ARM_MS sends; the first only asks
const LACT_ARM_MS = 4000;
const LACT_DOMAINS = ['lock', 'cover', 'button', 'input_button', 'script', 'scene', 'switch', 'light'];
// lock.open when the lock can open its latch (LockEntityFeature.OPEN)
const LOCK_OPEN = 1;
// Lock states with no action to offer: moving, or stuck
const LOCK_BUSY = ['jammed', 'locking', 'unlocking', 'opening', 'unknown'];
const IMG_CACHE = 40;
// Still request sizes (16:9): HA scales a camera JPEG to the smallest libjpeg factor at least this large
const STILL_WIDTHS = [640, 960, 1280, 1920];
// The integration's still history in HA's media folder: <media>/eufy_home_security/<camera>/<file>.jpg
const HISTORY_ROOT = 'media-source://media_source/local/eufy_home_security';
// The integration's answer { folder }: the camera's folder under HISTORY_ROOT, as its files are written
const HISTORY_FOLDER_WS = 'eufy_home_security/history_folder';
// Tiles or station rows a History sub-tab shows first, and how many each Show more adds
const HISTORY_PAGE = 10;
// HA's date picker (ha-date-input) is lazy-loaded by HA: a card-helpers input_datetime row imports it. Loaded once per
// page; until it is defined (or after DATE_INPUT_MS without it) the browser's own date picker stands in.
const DATE_INPUT_MS = 4000;
let DATE_INPUT = null;
const dateInputReady = () => {
  if (!DATE_INPUT) {
    DATE_INPUT = (async () => {
      if (customElements.get('ha-date-input')) return true;
      try {
        if (window.loadCardHelpers) (await window.loadCardHelpers()).createRowElement({ entity: 'input_datetime.eufy_camera_card' });
      } catch (e) { /* the native picker stands in */ }
      return Promise.race([customElements.whenDefined('ha-date-input').then(() => true), new Promise(r => setTimeout(() => r(false), DATE_INPUT_MS))]);
    })().then((ok) => { if (!ok) DATE_INPUT = null; return ok; });
  }
  return DATE_INPUT;
};
// Resolved media URLs carry a signature HA accepts for a limited time: resolve again after this
const RESOLVE_MS = 30 * 60 * 1000;
// A history file that did not resolve is asked for again by a render after this
const RESOLVE_RETRY_MS = 60 * 1000;
// <date>_<time>_<camera>_<kind>.<ext>, date and time in HA's time zone; pictures and videos
const HISTORY_FILE = /^(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})_(.+)\.(jpe?g|png|webp|mp4|m4v|webm|mov)$/i;
const VIDEO_EXT = /^(mp4|m4v|webm|mov)$/i;
// History sub-tabs: id, label, icon, text when empty. A file's kind decides its sub-tab (histTab); Station lists the
// recordings on the HomeBase's own storage instead (STATION_WS).
const HIST_TABS = [
  ['events', 'Events', 'mdi:motion-sensor', 'No saved events'],
  ['captures', 'Captures', 'mdi:camera-iris', 'No saved captures'],
  ['presets', 'Presets', 'mdi:crosshairs-gps', 'No saved preset pictures'],
  ['station', 'Station', 'mdi:harddisk', 'No recordings on the station'],
];
// The integration's websocket commands for the station's recordings: the list, and one recording fetched from the
// station into the history folder ({media_content_id, url, parts: the MP4s it is stored as}; Save)
const STATION_WS = 'eufy_home_security/recordings';
const STATION_FETCH_WS = 'eufy_home_security/recordings/fetch';
// The days of one month (YYYY-MM, up to today) with history on the camera's station: {supported, days: [YYYY-MM-DD]}.
// Station-wide: a day can hold only another device's or a sensor's history. Marks the Station sub-tab's calendar
const STATION_DAYS_WS = 'eufy_home_security/recordings/days';
// One recording played from the station, saving nothing (Play): a subscription whose events are {url, mime_type}
// (the integration's HLS playlist: it grows while the station sends and ends with the recording), then one
// {end: 'complete'} or {end: 'error', code, message}, which only says that no more data comes. The playlist stays
// served after the end until the card unsubscribes, at most 1800 s after the end event; unsubscribing ends the play
// and frees what arrived. A refused play rejects with {code, message}. It holds one of the HomeBase's sessions while
// the station sends.
const STATION_PLAY_WS = 'eufy_home_security/recordings/play';
// Texts by the integration's error code where the card words it its own way; any other code shows its message
const PLAY_ERRORS = {
  busy: 'All sessions to the HomeBase are in use',
  codec_change: 'The recording changes its video format here; play the rest in the eufy app',
  pin_protected: 'Protected by the eufy app\'s Local Advanced Encryption: play it in the eufy app, and turn it off there (Settings > Security > Media Content Encryption) for new recordings to play here',
};
// Save refused for the eufy app's Local Advanced Encryption: this toast (one line), and the remedy
// (PLAY_ERRORS.pin_protected) under the recording's row until a later Save of it ends otherwise
const SAVE_PIN = 'Protected by Local Advanced Encryption';
// A station play's websocket dropped: no end event comes, and the integration frees what arrived
const PLAY_LOST = 'Connection lost';
// A hidden tab ends a station play after this long (unsubscribing frees the HomeBase session and the segments)
const PLAY_HIDDEN_SECONDS = 60;
const PLAY_HIDDEN = 'Stopped while the page was hidden';
// After the end event or a websocket drop, the play's video counts as stopped once it has not moved for this long
// while not paused (a playlist without its end mark, or one the integration no longer serves, stalls instead of ending).
// After a complete end it is not counted while seeking, and a stall ends the play only once its playlist answers 404/410
// (any other answer, or none within this long, waits another PLAY_STALL_MS)
const PLAY_STALL_MS = 5000;
// Play again replays in the player for this long after the end event, then asks anew: the integration keeps an ended
// play while the card is subscribed, at most 1800 s after the end event
const PLAY_REPLAY_MS = 1700000;
// The days back from today the integration lists station recordings for (its MAX_LIST_DAYS)
const STATION_DAYS = 30;
// Calendar arithmetic on YYYY-MM-DD texts (noon UTC, so no zone or DST shifts a day)
const isoDate = d => d.toISOString().slice(0, 10);
const isoAdd = (iso, n) => { const d = new Date(`${iso}T12:00:00Z`); d.setUTCDate(d.getUTCDate() + n); return isoDate(d); };
// The same day of the month k months on, at most that month's last day
const isoMonths = (iso, k) => {
  const [y, m, d] = iso.split('-').map(Number);
  const last = new Date(Date.UTC(y, m - 1 + k + 1, 0, 12)).getUTCDate();
  return isoDate(new Date(Date.UTC(y, m - 1 + k, Math.min(d, last), 12)));
};
const isoWeekday = iso => new Date(`${iso}T12:00:00Z`).getUTCDay();
// The first day of the week from HA's profile (0 Sunday … 6 Saturday); 'language' asks the browser for the language's.
// A browser without Intl week info (Firefox) gets Monday there, where HA's own picker may start on Sunday
const WEEKDAYS = ['sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday'];
const firstWeekday = (hass) => {
  const loc = (hass && hass.locale) || {};
  if (WEEKDAYS.includes(loc.first_weekday)) return WEEKDAYS.indexOf(loc.first_weekday);
  try {
    const l = new Intl.Locale(loc.language || (hass && hass.language) || 'en');
    const w = typeof l.getWeekInfo === 'function' ? l.getWeekInfo() : l.weekInfo;
    if (w && w.firstDay) return w.firstDay % 7;
  } catch (e) { /* Monday below */ }
  return 1;
};
// camera entity -> false once the integration answered that the camera has no station recordings (a standalone
// camera); shared by the cards on the page, so the sub-tab stays hidden there
const STATION_SUPPORT = new Map();
// Station thumbnails that failed to load (404 when the still is absent): shown as an icon
const THUMB_BAD = new Set();
const histTab = kind => (kind === 'live' ? 'captures' : (/^preset_\d+$/.test(kind) ? 'presets' : 'events'));
// A local sub-tab calendar's dots: this camera's files of the sub-tab, named by its media filter (both, pictures
// only, videos only)
const CAL_NOUNS = {
  events: ['Saved events', 'Saved event pictures', 'Saved event videos'],
  captures: ['Captures', 'Capture pictures', 'Capture videos'],
  presets: ['Preset pictures', 'Preset pictures', 'Preset videos'],
};
const KINDS = {
  motion: ['Motion', 'mdi:motion-sensor'], person: ['Person', 'mdi:account'], identified_person: ['Known person', 'mdi:account-check'],
  stranger: ['Stranger', 'mdi:account-question'], pet: ['Pet', 'mdi:paw'], vehicle: ['Vehicle', 'mdi:car'],
  event: ['Event', 'mdi:image-outline'], live: ['Snapshot', 'mdi:camera-iris'],
};

// translation_key -> role, for the eufy_home_security integration (controls the card places itself)
const ROLES = {
  live_zoom: 'zoom', default_preset: 'defaultPreset',
  pan_left: 'panLeft', pan_right: 'panRight', tilt_up: 'tiltUp', tilt_down: 'tiltDown',
  capture_live_image: 'capture', refresh_image: 'refresh', detection: 'detection',
  save_view: 'saveView', refresh_presets: 'refreshPresets',
  motion_detected: 'motion', person_detected: 'person', pet_detected: 'pet', vehicle_detected: 'vehicle',
};
// Detection sensors in badge priority
const DETECT = [['person', 'Person', 'mdi:account'], ['vehicle', 'Vehicle', 'mdi:car'], ['pet', 'Pet', 'mdi:paw'], ['motion', 'Motion', 'mdi:motion-sensor']];
const EVENT_WORD = { motion: 'Motion', person: 'Person', identified_person: 'Known person', stranger: 'Stranger', pet: 'Pet', vehicle: 'Vehicle' };

// ---- Settings rows: every select/number/switch of the camera's device, keyed by the library's setting key ----
// A lamp is a light keyed by its switch setting's key (on and off only, like a switch); an older install's
// lamp switch is a switch row.
const ROW_DOMAINS = ['select', 'number', 'switch', 'light'];
// A dimmable light's brightness (percent) is staged and sent under its row key plus this suffix
const BRI = '~brightness';
// The integration's settings layout of a device: { sections: [{ id, heading, order, entity_ids }] }. Settings tabs,
// their names and order come only from it; an entity in no section goes under More.
const LAYOUT_WS = 'eufy_home_security/settings_layout';
// The section of the guard-mode settings (the HomeBase card's): a row only when `settings_include` names it
const MODES_SECTION = 'modes';
// The section whose tab also shows the power readings
const POWER_SECTION = 'power';
// Tab icons by section id (presentation only); any other id gets SECTION_ICON
const SECTION_ICONS = {
  picture: 'mdi:image-outline', detection: 'mdi:motion-sensor', recording: 'mdi:record-rec', audio: 'mdi:volume-high',
  power: 'mdi:battery-heart-variant', ptz: 'mdi:pan', notifications: 'mdi:bell-outline', doorbell: 'mdi:doorbell',
  alarm: 'mdi:alarm-light-outline', modes: 'mdi:shield-home-outline', storage: 'mdi:harddisk', network: 'mdi:wifi',
  system: 'mdi:cog-outline',
};
const SECTION_ICON = 'mdi:tune-variant';
const MORE_TAB = ['more', 'More', 'mdi:dots-horizontal'];
// A layout answer's sections by `order` (the answer's own order among equals): [{ id, heading, ids }]
const layoutSections = (r) => {
  const ord = x => (Number.isFinite(x.order) ? x.order : Number.MAX_SAFE_INTEGER);
  return (r && Array.isArray(r.sections) ? r.sections : []).filter(x => x && x.id).map((x, i) => ({
    id: String(x.id), heading: String(x.heading || x.id), order: Number(x.order), i, ids: [].concat(x.entity_ids || []).map(String) }))
    .sort((a, b) => ord(a) - ord(b) || a.i - b.i);
};
// A device's entity set in hass.entities; the layout is asked again when it changes
const deviceKey = (reg, dev) => Object.keys(reg).filter(id => reg[id] && reg[id].device_id === dev).sort().join();
// Settings tabs in order. No `settings_groups`: every section of the layout, then More. A list: its ids in its order;
// a section it does not list is hidden (also one the integration adds later), an id the layout lacks is skipped.
const shownTabs = (cfg, secs) => {
  const ids = [...(secs || []).map(x => x.id), MORE_TAB[0]];
  const v = cfg && cfg.settings_groups;
  if (v === undefined || v === null) return ids;
  return [...new Set([].concat(v).map(String))].filter(id => ids.includes(id));
};
// Dependents in this order under their controller
const DEP_ORDER = ['video_clip_length', 'trigger_interval_time', 'motion_stop_end_early'];

const ROW_ICONS = {
  nightvision_type: 'mdi:weather-night', spotlight_switch: 'mdi:spotlight-beam', led_on_off: 'mdi:led-outline',
  motion_detection_status: 'mdi:motion-sensor', detection_sensitivity: 'mdi:motion-sensor', ai_tracking_status: 'mdi:target-account',
  disable_ptz_turn_switch: 'mdi:eye-off-outline', live_streaming_resolution: 'mdi:high-definition',
  audio_recording_on_off: 'mdi:microphone-outline', live_preset: 'mdi:crosshairs', default_preset: 'mdi:home-outline',
  speaker_volume: 'mdi:volume-high',
  record_resolution: 'mdi:quality-high', video_clip_length: 'mdi:filmstrip', trigger_interval_time: 'mdi:timer-refresh-outline',
  motion_stop_end_early: 'mdi:stop-circle-outline', power_manager_mode: 'mdi:battery-heart-variant', power_charge_mode: 'mdi:power-plug-battery-outline',
  watermark_set: 'mdi:watermark', detection_type_set: 'mdi:shape-outline', spotlight_brightness_level: 'mdi:brightness-6',
  // flags members of detection_type_set: 1 human, 2 vehicle, 3 pet, 4 other motion
  detection_type_set_1: 'mdi:account', detection_type_set_2: 'mdi:car', detection_type_set_3: 'mdi:paw', detection_type_set_4: 'mdi:shape-outline',
  microphone_on_off: 'mdi:microphone', speaker_on_off: 'mdi:speaker', anti_theft_detection_switch: 'mdi:shield-alert-outline',
  device_multiple_bridge_switch: 'mdi:access-point-network', device_multiple_bridge_mode: 'mdi:access-point-network',
  hb_connect_nas_switch: 'mdi:nas', hb_connect_nas_storage_type: 'mdi:nas', nas_stream_switch: 'mdi:nas',
  notification_type: 'mdi:bell-outline', switching_notification: 'mdi:bell-cog-outline', device_snooze_time: 'mdi:bell-sleep-outline',
  detection_sensitivity_test_mode: 'mdi:test-tube', device_silent_ota_switch: 'mdi:update', ptz_turn_speed: 'mdi:speedometer',
  time_format_set: 'mdi:clock-outline', view_mode: 'mdi:view-split-vertical', spotlight_status: 'mdi:lightbulb-on-outline',
  nightvision_type_new: 'mdi:weather-night', watch_view_mode: 'mdi:view-split-vertical',
};
// Labels where the entity's name says too little on the card ("Brightness" of what) or reads like an identifier
const ROW_LABELS = {
  live_preset: 'Live view opens at', power_charge_mode: 'Power source', spotlight_brightness_level: 'Spotlight brightness',
  detection_sensitivity_test_mode: 'Sensitivity test mode', device_multiple_bridge_switch: 'Multiple bridges',
};
// Sentence case for names given in title case ("Night Vision" -> "Night vision"); acronyms and CamelCase stay
const sentence = n => String(n).split(' ').map((w, i) => (i && /^[A-Z][a-z]+$/.test(w) ? w.toLowerCase() : w)).join(' ');
// Preset selects: option n is slot n (shown P<n+1>), `camera_default` the camera's own default
const PRESET_KEYS = ['live_preset', 'default_preset'];
// A write to these ends a running live view (the integration restarts it at the new picture size)
const RESTARTS_LIVE = /^live_streaming_resolution$/;
// A row's key is `<key>@<entity id>` when several row entities of the device share the key (each chime of a
// doorbell has chime_tone, chime_volume, chime_enabled); icons, labels and dependents read the shared key
const rowTk = k => k.split('@')[0];
// Short option texts for segments (the full text stays in aria-label and the dropdown), and option icons
const OPT_SHORT = {
  'B&W Night Vision': 'B&W', 'Color Night Vision': 'Color', 'Full HD(1080P)': '1080p', '3K HD': '3K',
  'HD (720P)': '720p', 'Ultra 4K': '4K', '2K HD': '2K', Black: 'B&W', 'Optimal battery life': 'Battery', 'Optimal surveillance': 'Surveillance',
  'Custom recording': 'Custom', 'External Solar Panel': 'Solar panel', 'Timestamp and logo': 'Time + logo', Spotlights: 'Spotlight',
};
const OPT_ICONS = {
  'Optimal battery life': 'mdi:battery-heart-variant', 'Optimal surveillance': 'mdi:cctv', 'Custom recording': 'mdi:tune-variant',
};
// Segments for at most this many options, each short enough; a dropdown otherwise
const SEG_MAX = 4;
const SEG_CHARS = 12;
// Dropdown list: rows shown at least / at most (fewer when the list is shorter), the row pitch in px (option
// height 32 + gap 1), and the option count above which the list gets a filter field
const DD_MIN_ROWS = 5;
const DD_MAX_ROWS = 8;
const DD_ROW = 33;
const DD_FILTER = 12;
// Filter match: every typed word occurs in the label, ignoring case and accents
const fold = v => String(v).normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
const ddMatch = (label, q) => !q || fold(q).split(/\s+/).filter(Boolean).every(w => fold(label).includes(w));
// entity id -> library setting key (unique id after `<serial>_`) for entities without a translation_key,
// shared by the cards on the page; KEY_ASKS holds the running registry request per id
const KEYS = new Map();
const KEY_ASKS = new Map();
// entity id -> its last reported `applies_when`: HA drops a state's attributes while it is unavailable
const APPLIES = new Map();
// entity id -> its last known state, shown while it is unavailable (a setting that does not apply now)
const LAST = new Map();
// entity id -> its last reported `applies_when_label` (the controller's option text)
const LABELS = new Map();
// Power readings in Settings -> Power: role, label, icon (translation_key or library key of the entity)
const POWER_STATS = [
  ['solarIntensity', 'Solar', 'mdi:white-balance-sunny'], ['batteryTemp', '', 'mdi:thermometer'],
  ['workingDays', 'since charge', 'mdi:calendar-clock'],
];
const STAT_KEYS = { solar_intensity: 'solarIntensity', battery_temperature: 'batteryTemp', working_days: 'workingDays',
  detected_events: 'detected', recorded_events: 'recorded', charging: 'charging', solar_charging: 'solarCharging' };

const ACTIONS = {
  capture: { label: 'New still', icon: 'mdi:camera-iris' },
  refresh: { label: 'Refresh event image', icon: 'mdi:image-refresh-outline' },
};

const escapeHtml = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

// Clock time in the HA profile's format: time_format '12' | '24' | 'language' (its default) | 'system' (the browser's)
const clockTime = (hass, d) => {
  const loc = (hass && hass.locale) || {};
  const lang = loc.time_format === 'system' ? undefined : (loc.language || (hass && hass.language) || undefined);
  const o = { hour: '2-digit', minute: '2-digit' };
  if (loc.time_format === '12') o.hour12 = true;
  if (loc.time_format === '24') o.hourCycle = 'h23';
  return d.toLocaleTimeString(lang, o);
};
const human = (s) => { const t = String(s || '').replace(/_/g, ' '); return t.charAt(0).toUpperCase() + t.slice(1); };
// The configured cameras in order: `entity`, then `entities` (ids or { entity }), each once
const camList = (c) => [...new Set([c && c.entity, ...[].concat((c && c.entities) || []).map(x => (x && typeof x === 'object' ? x.entity : x))]
  .filter(x => typeof x === 'string' && x))];
// A live view button's call, label and icon for an entity's state: { domain, service, verb, icon } or null; a lock
// in a passing or jammed state gives { domain, service: null, verb: <state>, icon }: no action (a disabled button)
const liveAction = (st) => {
  const dom = st.entity_id.split('.')[0];
  if (dom === 'lock') {
    if (LOCK_BUSY.includes(st.state)) return { domain: 'lock', service: null, verb: human(st.state), icon: { jammed: 'mdi:lock-alert-outline', unknown: 'mdi:lock-question' }[st.state] || 'mdi:lock-clock' };
    if (st.state === 'unlocked' || st.state === 'open') return { domain: 'lock', service: 'lock', verb: 'Lock', icon: 'mdi:lock-outline' };
    if (((st.attributes.supported_features || 0) & LOCK_OPEN) === LOCK_OPEN) return { domain: 'lock', service: 'open', verb: 'Open', icon: 'mdi:door-open' };
    return { domain: 'lock', service: 'unlock', verb: 'Unlock', icon: 'mdi:lock-open-variant-outline' };
  }
  if (dom === 'cover') {
    if (st.state === 'closed' || st.state === 'closing') return { domain: 'cover', service: 'open_cover', verb: 'Open', icon: 'mdi:gate-open' };
    if (st.state === 'open' || st.state === 'opening') return { domain: 'cover', service: 'close_cover', verb: 'Close', icon: 'mdi:gate' };
    return { domain: 'cover', service: 'toggle', verb: 'Toggle', icon: 'mdi:gate' };
  }
  if (dom === 'button' || dom === 'input_button') return { domain: dom, service: 'press', verb: 'Press', icon: 'mdi:gesture-tap-button' };
  if (dom === 'script') return { domain: 'script', service: 'turn_on', verb: 'Run', icon: 'mdi:script-text-play-outline' };
  if (dom === 'scene') return { domain: 'scene', service: 'turn_on', verb: 'Activate', icon: 'mdi:palette-outline' };
  if (dom === 'switch') return st.state === 'on' ? { domain: 'switch', service: 'turn_off', verb: 'Turn off', icon: 'mdi:toggle-switch-outline' }
    : { domain: 'switch', service: 'turn_on', verb: 'Turn on', icon: 'mdi:toggle-switch-off-outline' };
  if (dom === 'light') return st.state === 'on' ? { domain: 'light', service: 'turn_off', verb: 'Turn off', icon: 'mdi:lightbulb-on-outline' }
    : { domain: 'light', service: 'turn_on', verb: 'Turn on', icon: 'mdi:lightbulb-outline' };
  return null;
};
const switchList = v => [].concat(v || []).filter(id => typeof id === 'string' && id.startsWith('switch.'));
const ok = (st) => !!st && !INVALID.includes(String(st.state).toLowerCase());
const num = (st) => (ok(st) ? parseFloat(st.state) : NaN);
const mmss = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
const fmtZoom = (z) => (isNaN(z) ? '--' : `${Number.isInteger(z) ? z : z.toFixed(1)}×`);

class EufyCameraCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._stg = {};
    this._pending = {};
    this._keys = {};
    this._live = null; // { continuous, until, started, video, muted }
    this._busy = {};   // zoom calls in flight, by key
    this._moves = [];  // pan/tilt/go-to presses, the first one running: [{ key, service, data }]
    this._imgs = new Map(); // picture URL -> 'loading' | 'ok' | 'err'
    this._shown = {};       // picture slot -> last URL that loaded
    this._smalls = new Map(); // small picture path -> { url: object URL, '' after a failed fetch, null while loading }
    this._hist = null;      // { folder, items: [{ id, title, date, time, kind }], at, err } for the History section
    this._histUrls = new Map(); // media content id -> { url, at, err: did not resolve, pending: a request runs }
    this._view = null;      // history item shown in the picture
    this._htab = 'events';  // open History sub-tab
    this._hn = HISTORY_PAGE; // tiles shown in the open sub-tab (Show more adds HISTORY_PAGE)
    this._hfilt = {};       // sub-tab -> { pic, vid }: which media it shows (both by default)
    this._hday = null;      // History day (YYYY-MM-DD): only that day's files and recordings; null = the newest
    this._hcal = null;      // History calendar while open: { tab, min, max, month: YYYY-MM, focus: YYYY-MM-DD }
    this._hcalDays = new Map(); // month -> { st: 'loading' | 'ok', days: Set of YYYY-MM-DD } for the open calendar
    this._hcalSeq = 0;      // bumped when the calendar closes: a days answer still on its way is dropped
    this._rec = null;       // { at } while this card's record action runs
    this._recStop = false;  // a stop_recording call is on its way; cleared when the clip ends
    this._srec = null;      // station recordings: { items, supported, loading, err }
    this._sfetch = new Map(); // a row's ref -> 'save' while its fetch runs
    this._rplay = null;     // the station recording played in the picture (see _playRecording)
    this._rplayer = null;   // its ha-hls-player
    this._rpHidT = null;    // ends the play once the tab was hidden PLAY_HIDDEN_SECONDS
    this._thumbs = new Set(); // station thumbnail URLs already shown (rendered with src at once)
    this._onVis = () => this._visibility();
    this._onFs = () => { this._fsAt = Date.now(); this._onFullChange(); };
    this._dd = null;        // setting key whose dropdown is open
    this._ddq = '';         // its filter text
    this._ddAt = null;      // the key whose list was last scrolled to its current option
    this._ddGrow = 0;       // px the card grows while the open list needs more room than it has
    this._ddTa = '';        // type-ahead text and its last key time
    this._ddTaT = 0;
    this._lay = null;       // settings layout: { dev, key, secs, loading, err }; secs stay while the next one loads
    this._cams = [];        // the configured cameras; this._config is the card's config for the shown one
    this._lact = null;      // { id, domain, service, until } while a live view button waits for its second press
    this._gen = 0;          // camera generation: _useCam bumps it, so an answer for the previous camera is told apart
    this._detActive = null;  // a camera detection sensor is on (null: not looked since attached or the camera chosen)
    this._detStopped = false; // manual Stop clicked during detection; suppresses auto-start until all sensors turn off
    this._ringSeen = undefined; // the doorbell's last ring time looked at (null: none yet; undefined: not looked)
    this._ringStop = null;  // ring time (ms) of a ring-started view the user stopped: holds detections for RING_MS
    this._dz = { s: 1, x: 0, y: 0 }; // digital zoom: scale, and the zoomed picture's top left in frame fractions (<= 0)
    this._dzP = new Map();  // pointers of a zoom gesture: id -> [x, y] now
    this._dzG = null;       // the gesture from where its pointers began: { r, d, s, u } a pinch, { r, p, x, y } a drag
  }

  static getConfigElement() { return document.createElement('eufy-camera-card-editor'); }
  static getStubConfig(hass) {
    const id = hass && Object.keys(hass.states).find(e => e.startsWith('camera.') && hass.entities && hass.entities[e]
      && hass.entities[e].platform === DOMAIN);
    return { type: 'custom:eufy-camera-card', entity: id || '' };
  }

  setConfig(config) {
    const cams = camList(config);
    if (!cams.length) throw new Error('entity (camera.*) is required');
    this._raw = config;
    this._cams = cams;
    this._useCam(this._config && cams.includes(this._config.entity) ? this._config.entity : cams[0]);
  }

  // The config for camera `id`: name, history folder and `<role>_entity` overrides belong to the first camera
  _camConfig(id) {
    const c = { ...this._raw, entity: id };
    if (id !== this._cams[0]) Object.keys(c).filter(k => k === 'name' || k === 'history_folder' || /_entity$/.test(k)).forEach((k) => { delete c[k]; });
    return c;
  }

  _show(k) { return !this._raw || this._raw[`show_${k}`] !== false; }
  // The buttons on the picture (the switch of `camera_switch` apart): show_controls, and always in full screen (the
  // tile's own view stays clean)
  _ctls() { return this._show('controls') || this._isFull(); }

  // The switch of `camera_switch` (one id or a list) for the shown camera: the one on its device; one that belongs to
  // no camera of the card (a smart plug) goes with the first camera
  _camSwitch() {
    const reg = (this._hass && this._hass.entities) || {}, dev = id => reg[id] && reg[id].device_id;
    const ids = switchList(this._config.camera_switch), me = this._config.entity;
    const own = ids.find(id => dev(id) && dev(id) === dev(me));
    if (own || me !== this._cams[0]) return own || null;
    const devs = this._cams.map(dev).filter(Boolean);
    return ids.find(id => !devs.includes(dev(id))) || null;
  }

  // The shown camera and a test that it is still shown: an async action's answer updates the card only then
  _camRef() {
    const gen = this._gen;
    const id = this._config.entity;
    // here: no camera chosen since (state effects); shown: the camera is on screen (its toasts)
    return { id, here: () => this._gen === gen, shown: () => this._config.entity === id };
  }

  // Shows camera `id`: its live view, staged changes, history and settings state start fresh (a running view
  // of the previous camera ends)
  _useCam(id) {
    this._stop('');
    this._gen += 1;
    // a station-list or history answer still on its way belongs to the previous camera
    this._sseq = (this._sseq || 0) + 1;
    this._histSeq = (this._histSeq || 0) + 1;
    this._config = this._camConfig(id);
    this._ents = null;
    this._pending = {};
    this._shown = {};
    this._menuOpen = false;
    if (this._dd) { this._dd = null; this._watchOutside(false); }
    this._moves = [];
    this._busy = {};
    this._zoomTarget = undefined;
    this._atPreset = null;
    this._psave = null;
    this._rec = null;
    this._recStop = false;
    this._sfetch = new Map();
    this._lactDrop();
    this._tapCancel();
    clearTimeout(this._ringT);
    this._stg = {};
    this._keys = {};
    this._autoDone = false;
    this._detActive = null;
    this._detStopped = false;
    this._ringSeen = undefined;
    this._ringStop = null;
    this._types = null;
    this._hist = null;
    this._view = null;
    this._srec = null;
    this._stationTab = undefined;
    this._hn = HISTORY_PAGE;
    this._hday = null;
    // A new camera or config (setConfig while the calendar is open) closes it; its answers still on the way are dropped
    this._hcal = null;
    this._hcalSeq += 1;
    this._pfull = undefined;
    this._pconfirm = null;
    this.render();
  }

  // The camera list's choice: the sections that are open stay open and load for the new camera. In full screen a
  // running live view goes on with the chosen camera (timed or continuous as before).
  _switchCam(id) {
    if (!this._cams.includes(id) || (this._config && this._config.entity === id)) return;
    const carry = this._isFull() && this._live ? this._live.continuous : null;
    this._useCam(id);
    if (carry !== null) { this._autoDone = true; this._start(carry); }
    if (this._open === 'history') {
      this._stationTab = STATION_SUPPORT.get(id) !== false;
      this._loadHistory();
      if (this._htab === 'station' && this._stationTab) this._loadStation();
      this.render();
    }
    this._autoTry();
  }

  // A camera's name: the configured name for the first camera, else the camera entity's name or its device's
  _camName(id) {
    const h = this._hass, st = h && h.states[id];
    const n = id === this._cams[0] && this._raw ? this._raw.name : undefined;
    if (typeof n === 'string' && n.trim()) return n.trim();
    if (n && typeof n === 'object' && st && h && typeof h.formatEntityName === 'function') {
      try { const r = h.formatEntityName(st, Array.isArray(n) ? n : [n]); if (r) return r; } catch (e) { /* default below */ }
    }
    const e = h && h.entities && h.entities[id];
    const d = e && e.device_id && h.devices ? h.devices[e.device_id] : null;
    return (st && st.attributes.friendly_name) || (d && (d.name_by_user || d.name)) || id;
  }

  // The camera's picture size, from a loaded still or the live video: kept per camera (see RATIO)
  _noteRatio(id, w, h) {
    if (!(w > 0 && h > 0)) return;
    const r = w / h, was = ratioOf(id);
    if (Math.abs(was - r) < 0.01) return;
    RATIO.set(id, r);
    try { window.localStorage.setItem(RATIO_KEY + id, r.toFixed(4)); } catch (e) { /* no storage */ }
    if (this._config && this._config.entity === id && this.content) this.render();
  }

  // The picture frame: { portrait, ratio } from `picture` and the camera's known ratio
  _shape() {
    const mode = PICTURE_MODES.includes(this._config.picture) ? this._config.picture : 'auto';
    const r = ratioOf(this._config.entity);
    if (mode === 'landscape' || (mode === 'auto' && !(r < AUTO_PORTRAIT))) return { portrait: false, ratio: 16 / 9 };
    return { portrait: true, ratio: r < 1 ? Math.max(PORTRAIT_MIN, r) : PORTRAIT_RATIO };
  }

  set hass(hass) {
    const prev = this._hass;
    this._hass = hass;
    if (!prev || prev.entities !== hass.entities) this._ents = null;
    // An entity coming back from a restored state, or going to one, changes the rows
    else if (this._ents && prev.states !== hass.states) {
      const E0 = this._ents, rest = id => { const x = hass.states[id]; return !!x && !!x.attributes.restored; };
      // ... and so does a preset slot that is set or cleared (its entities turn available or unavailable)
      const na = (s, id) => { const x = s[id]; return !x ? 2 : (x.state === 'unavailable' ? 1 : 0); };
      if (E0.restored.some(id => !rest(id)) || E0.rows.some(r => rest(r.id))
        || E0.presetAll.some(id => na(prev.states, id) !== na(hass.states, id))) this._ents = null;
    }
    if (this._stream && this._stream.tagName === 'HA-CAMERA-STREAM') {  // the single players take entityid only
      const st = hass.states[this._config.entity];
      if (st && this._stream.stateObj !== st) this._stream.stateObj = st;
      this._stream.hass = hass;
    }
    if (prev && this._open === 'history') {
      const a = prev.states[this._config.entity], b = hass.states[this._config.entity];
      if (a && b && a.attributes.image_updated !== b.attributes.image_updated) this._loadHistory();
    }
    // Talk's blocked reason follows the camera's speaker and microphone switches during a live view
    if (prev && prev.states !== hass.states && this._live?.talkback && this._ents) {
      const ids = TALK_SWITCHES.map(k => this._ents.byKey[k]).filter(Boolean);
      if (ids.some(id => prev.states[id]?.state !== hass.states[id]?.state)) void this._talkStatus(this._live);
    }
    // Connected again: files refused meanwhile are asked for again
    const back = !!prev && prev.connected === false && !!hass.connected;
    if (back) this._histAgain();
    if (prev && !back && this.content && this._ents && !Object.keys(this._pending).length && !this._changed(prev, hass)) {
      this._autoTry();
      this._checkDetection(prev);
      return;
    }
    this.render();
    this._autoTry();
    this._checkDetection(prev);
  }

  // Preloads a picture so the old one stays until the new one is ready. Returns { src, err } for the slot.
  // `onSize(width, height)` runs when the picture has loaded.
  _image(slot, url, onSize) {
    if (!url) { delete this._shown[slot]; return { src: null, err: true }; }
    let s = this._imgs.get(url);
    if (!s) {
      if (this._imgs.size > IMG_CACHE) [...this._imgs.keys()].slice(0, this._imgs.size - IMG_CACHE).forEach(k => this._imgs.delete(k));
      this._imgs.set(url, s = 'loading');
      const im = new Image();
      im.onload = () => { this._imgs.set(url, 'ok'); if (onSize) onSize(im.naturalWidth, im.naturalHeight); this.render(); };
      im.onerror = () => { this._imgs.set(url, 'err'); this.render(); };
      im.src = url;
    }
    if (s === 'ok') this._shown[slot] = url;
    const src = this._shown[slot] || null;
    return { src, err: !src && s === 'err' };
  }

  // The entity picture with a cache-buster: the URL itself only changes when the access token rotates.
  // A camera's `image_updated` changes with every stored still; other entities use `last_updated`.
  // Scaled: the camera's camera_proxy at the card's width bucket (its entity_picture is the small copy).
  _picUrl(st, scaled) {
    const u = st && st.attributes.entity_picture;
    if (!u) return null;
    const v = st.attributes.image_updated || st.last_updated || '';
    let q = `v=${encodeURIComponent(v)}`;
    if (scaled) {
      // The integration's entity_picture is its small copy; the full still comes from camera_proxy
      const tok = st.attributes.access_token;
      const base = u.includes('/small?') && tok ? `/api/camera_proxy/${st.entity_id}?token=${encodeURIComponent(tok)}` : u;
      // camera_proxy scales only with both width and height; one bucket per card size so a resize rarely refetches
      const need = (this._width || 480) * Math.min(window.devicePixelRatio || 1, 2);
      const w = STILL_WIDTHS.find(x => x >= need) || STILL_WIDTHS[STILL_WIDTHS.length - 1];
      q += `&width=${w}&height=${Math.round(w / this._shape().ratio)}`;
      return `${base}${base.includes('?') ? '&' : '?'}${q}`;
    }
    return `${u}${u.includes('?') ? '&' : '?'}${q}`;
  }

  // A tile picture: the integration's small copy (entity_picture /api/eufy_home_security/image/<id>/small?v=..&token=..)
  // fetched by its token-free URL with the login header, so the browser keeps it (private, immutable) across token
  // rotations and reloads, and shown as an object URL. Other pictures, or a failed fetch, use _picUrl.
  _tileUrl(st) {
    const u = st && st.attributes.entity_picture;
    if (!u || !u.includes('/small?')) return this._picUrl(st);
    const path = u.replace(/&token=[^&]*/, '');
    let c = this._smalls.get(path);
    if (!c) {
      const h = this._hass;
      if (!h || !h.fetchWithAuth) return u;
      this._smalls.set(path, c = { url: null, id: st.entity_id });
      h.fetchWithAuth(path)
        .then(r => (r.ok ? r.blob() : Promise.reject(new Error(String(r.status)))))
        .then((b) => { c.url = URL.createObjectURL(b); this._dropSmalls(st.entity_id, path); this.render(); })
        .catch(() => { c.url = ''; this.render(); });
    }
    if (c.url === '') return u;
    if (c.url) return c.url;
    // Still loading: the entity's previous small picture stays
    const prevUrl = [...this._smalls.values()].reverse().find(x => x.id === st.entity_id && x.url);
    return prevUrl ? prevUrl.url : null;
  }

  // Releases the entity's older small pictures once `keep` has loaded.
  _dropSmalls(id, keep) {
    for (const [k, v] of this._smalls) {
      if (v.id !== id || k === keep) continue;
      if (v.url) URL.revokeObjectURL(v.url);
      this._smalls.delete(k);
    }
  }

  getCardSize() { return 6; }
  getGridOptions() { return { columns: 12, min_columns: 6 }; }

  connectedCallback() {
    this._autoDone = false;
    if (this._ro && this.content) this._ro.observe(this.content);
    document.addEventListener('visibilitychange', this._onVis);
    document.addEventListener('fullscreenchange', this._onFs);
    if (this.content) this.render();
    this._autoTry();
  }

  disconnectedCallback() {
    // Leaving the view ends live view: nothing keeps a battery camera awake without a viewer
    this._setWinFull(false);
    this._stop('');
    // ... and a station recording's play (it holds a HomeBase session)
    if (this._rplay) { this._view = null; this._endPlay(); }
    this._detActive = null;
    this._detStopped = false;
    this._ringSeen = undefined;
    this._ringStop = null;
    clearTimeout(this._timer);
    this._timer = null;
    clearTimeout(this._toastT);
    clearTimeout(this._quietT);
    clearTimeout(this._ringT);
    clearTimeout(this._lactT);
    this._tapCancel();
    // pointers down now never see their end
    if (this._ptrs) this._ptrs.clear();
    this._dzP.clear();
    this._dzG = null;
    clearTimeout(this._visT);
    this._visT = null;
    this._hidAt = null;
    this._lact = null;
    clearInterval(this._recT);
    this._recT = null;
    if (this._thumbIo) this._thumbIo.disconnect();
    this._moves = this._moves.slice(0, 1);
    this._watchOutside(false);
    this._menuOpen = false;
    this._dd = null;
    document.removeEventListener('visibilitychange', this._onVis);
    document.removeEventListener('fullscreenchange', this._onFs);
    if (this._ro) this._ro.disconnect();
  }

  // ================== ENTITIES ==================
  // The camera's siblings from the entity registry (device + translation_key); `<role>_entity` config keys override.
  // rows: the settings rows' entities { id, key } (see _rowPick); byKey: every sibling's key -> entity id.
  _entities() {
    if (this._ents) return this._ents;
    const h = this._hass, c = this._config;
    const out = { camera: c.entity, presetImages: {}, presetButtons: {}, presetAll: [], rows: [], byKey: {}, rowIds: {}, restored: [] };
    const reg = (h && h.entities) || {};
    const me = reg[c.entity];
    const dev = me && me.device_id;
    out.device = dev && h.devices ? h.devices[dev] : null;
    // The media station: the HomeBase a camera sits behind, or the camera itself when standalone
    out.station = out.device ? (out.device.via_device_id || out.device.id) : c.entity;
    const siblings = dev ? Object.values(reg).filter(e => e.device_id === dev && e.entity_id !== c.entity && !e.disabled_by) : [];
    const keys = this._keysOf(siblings.filter(e => !e.translation_key && ROW_DOMAINS.concat(['sensor', 'binary_sensor']).includes(e.entity_id.split('.')[0])
      && (e.entity_category === 'config' || e.entity_category === 'diagnostic' || e.entity_id.startsWith('binary_sensor.') || e.entity_id.startsWith('light.'))).map(e => e.entity_id));
    const inc = new Set([].concat(c.settings_include || [])), exc = new Set([].concat(c.settings_exclude || []));
    // entity id -> { id: section, at: position in it }
    // No Settings section: the layout is never asked for
    const lay = dev && this._show('settings') ? this._layout(dev, deviceKey(reg, dev)) : null;
    out.layout = lay;
    out.sec = {};
    ((lay && lay.secs) || []).forEach(x => x.ids.forEach((id, at) => { if (!out.sec[id]) out.sec[id] = { id: x.id, at }; }));
    const shared = {};
    siblings.forEach((e) => {
      const k = e.translation_key || keys[e.entity_id], st = h.states[e.entity_id];
      if (k !== undefined && ROW_DOMAINS.includes(e.entity_id.split('.')[0]) && !(st && st.attributes.restored)) shared[k] = (shared[k] || 0) + 1;
    });
    siblings.forEach((e) => {
      const id = e.entity_id, tk = e.translation_key, st = h.states[id];
      const dom = id.split('.')[0];
      // A state HA only restored: the integration does not provide the entity (or has not loaded yet). An orphan
      // may share its key with the entity that replaced it, so it is skipped everywhere.
      if (st && st.attributes.restored) { out.restored.push(id); return; }
      if (tk === 'preset_image') { out.presetAll.push(id); const i = st && st.attributes.preset_index; if (i !== undefined) out.presetImages[i] = id; return; }
      if (tk === 'capture_preset') { out.presetAll.push(id); const m = id.match(/_(\d+)$/); if (m) out.presetButtons[m[1]] = id; return; }
      if (tk === 'doorbell' && dom === 'event') { out.ring = id; return; }
      const role = ROLES[tk];
      // Settings mirrored as read-only sensors reuse the control's translation_key: take the writable domain only
      if (role && (!out[role] || dom !== 'sensor')) out[role] = id;
      if (!tk && dom === 'sensor' && st && st.attributes.device_class === 'battery') out.battery = id;
      // Charging and power readings, by translation_key, else by device class
      const sk = STAT_KEYS[tk] || STAT_KEYS[keys[id]];
      if (sk && (dom === 'sensor' || dom === 'binary_sensor')) { out[sk] = id; return; }
      if (dom === 'binary_sensor' && !out.charging && st && st.attributes.device_class === 'battery_charging') { out.charging = id; return; }
      if (!ROW_DOMAINS.includes(dom)) return;
      const lk = tk || keys[id];
      if (lk === undefined) { out.keysPending = true; return; }
      if (!out.byKey[lk] || dom !== 'sensor') out.byKey[lk] = id;
      const key = shared[lk] > 1 ? `${lk}@${id}` : lk;
      if (this._rowPick(e, out.sec[id], lay, inc, exc)) { out.rows.push({ id, key }); out.rowIds[key] = id; }
    });
    Object.keys(ROLES).map(k => ROLES[k]).concat(['battery']).forEach((k) => { if (c[`${k}_entity`]) out[k] = c[`${k}_entity`]; });

    out.hasPan = !!(out.panLeft || out.panRight || out.tiltUp || out.tiltDown);
    this._ents = out;
    return out;
  }

  // A settings row by default: an entity of a layout section other than Modes, else a configuration control in no
  // section (More), not hidden in HA; `settings_include` / `settings_exclude` (entity ids) add and remove rows. While
  // a new layout loads, an entity the previous one lacks waits for it.
  _rowPick(e, sec, lay, inc, exc) {
    if (exc.has(e.entity_id)) return false;
    if (inc.has(e.entity_id)) return true;
    if (e.hidden || e.hidden_by) return false;
    if (sec) return sec.id !== MODES_SECTION;
    if (lay && lay.secs && lay.loading) return false;
    return e.entity_category === 'config' || e.entity_id.startsWith('light.');
  }

  // The device's settings layout, asked on first use and again when its entity set (`key`) changes; the previous
  // sections stay while the next answer loads or when it fails
  _layout(dev, key) {
    const L = this._lay;
    if (L && L.dev === dev && L.key === key) return L;
    const cur = { dev, key, secs: L && L.dev === dev ? L.secs : null, loading: true, err: null };
    this._lay = cur;
    const h = this._hass;
    if (!h || !h.callWS) { cur.loading = false; cur.err = 'no connection'; return cur; }
    Promise.resolve().then(() => h.callWS({ type: LAYOUT_WS, device_id: dev })).then((r) => {
      if (this._lay !== cur) return;
      cur.secs = layoutSections(r);
      cur.loading = false;
      this._ents = null;
      this.render();
    }, (e) => {
      if (this._lay !== cur) return;
      cur.loading = false;
      cur.err = (e && e.message) || 'no answer';
      this._ents = null;
      this.render();
    });
    return cur;
  }

  // Library keys for entities the integration names from the library (no translation_key): the unique id is
  // `<serial>_<key>`. Returns the known ones; a registry request fills the rest and renders again.
  _keysOf(ids) {
    const out = {}, need = [], waits = new Set();
    ids.forEach((id) => {
      if (KEYS.has(id)) out[id] = KEYS.get(id);
      else if (KEY_ASKS.has(id)) waits.add(KEY_ASKS.get(id));
      else need.push(id);
    });
    const h = this._hass;
    if (need.length && h && h.callWS) {
      const fallback = id => id.split('.')[1];
      const ask = Promise.resolve(h.callWS({ type: 'config/entity_registry/get_entries', entity_ids: need })).then((r) => {
        need.forEach((id) => {
          const u = r && r[id] && r[id].unique_id;
          KEYS.set(id, typeof u === 'string' && u.includes('_') ? u.slice(u.indexOf('_') + 1) : fallback(id));
        });
      }).catch(() => need.forEach(id => KEYS.set(id, fallback(id)))).finally(() => need.forEach(id => KEY_ASKS.delete(id)));
      need.forEach(id => KEY_ASKS.set(id, ask));
      waits.add(ask);
    } else need.forEach((id) => { out[id] = id.split('.')[1]; });
    waits.forEach(p => p.then(() => { this._ents = null; if (this.content) this.render(); }));
    return out;
  }

  _watched() {
    const E = this._entities();
    const ids = [E.camera, E.battery, E.charging, E.solarCharging, E.detected, E.recorded, E.ring, ...POWER_STATS.map(x => E[x[0]])];
    [].concat(this._config.live_buttons || []).forEach(id => ids.push(id));
    ids.push(this._camSwitch());
    // the camera list shows every camera's name and availability
    if (this._dd === CAM_DD) this._cams.forEach(id => ids.push(id));
    Object.keys(ROLES).forEach(k => ids.push(E[ROLES[k]]));
    E.rows.forEach(r => ids.push(r.id));
    E.presetAll.forEach(id => ids.push(id));
    return ids.filter(Boolean);
  }

  _changed(prev, hass) {
    if (prev.states === hass.states) return false;
    return this._watched().some(id => prev.states[id] !== hass.states[id]);
  }

  _st(id) { return id && this._hass ? this._hass.states[id] : undefined; }

  // ================== HISTORY ==================
  // The camera's folder derived from its device name as the integration cleans it: runs of other than letters,
  // digits, `_` and `-` as one `_`, trimmed of `_`, at most 60 characters (no serial tail for a shared name)
  _historyFolder() {
    const d = this._entities().device;
    const n = d && (d.name_by_user || d.name);
    const s = String(n || '').replace(/[^\p{L}\p{N}_-]+/gu, '_').replace(/^_+|_+$/g, '').slice(0, 60).replace(/^_+|_+$/g, '');
    return s || 'camera';
  }

  _parseHistory(folder, child) {
    const m = HISTORY_FILE.exec(child.title || '');
    if (!m) return null;
    const rest = m[5];
    const kind = rest.startsWith(`${folder}_`) ? rest.slice(folder.length + 1) : rest.split('_').pop();
    const video = VIDEO_EXT.test(m[6]) || child.media_class === 'video' || /^video\//.test(child.media_content_type || '');
    return { id: child.media_content_id, title: child.title, date: m[1], time: `${m[2]}:${m[3]}`, stamp: `${m[1]}_${m[2]}${m[3]}${m[4]}`,
      kind, video, thumb: child.thumbnail || null };
  }

  // The camera's folder: the history_folder option, else the integration's answer (the folder its files are
  // written to, with the serial's last 4 when two of its cameras clean to one name), else the derived name (an
  // integration without the command, a failed request)
  _askFolder(h) {
    if (this._config.history_folder) return Promise.resolve(String(this._config.history_folder));
    return Promise.resolve().then(() => h.callWS({ type: HISTORY_FOLDER_WS, entity_id: this._config.entity }))
      .then(r => (r && r.folder) || this._historyFolder(), () => this._historyFolder());
  }

  // Lists the camera's history folder, newest first: pictures and videos of every kind (sorted into sub-tabs on render)
  _loadHistory() {
    const h = this._hass;
    if (!h || !h.callWS) return;
    const seq = (this._histSeq || 0) + 1;
    this._histSeq = seq;
    this._askFolder(h).then((folder) => {
      if (this._histSeq !== seq) return;
      if (!this._hist || this._hist.folder !== folder) this._hist = { folder, items: null };
      this._browseHistory(h, folder, seq);
    });
  }

  _browseHistory(h, folder, seq) {
    h.callWS({ type: 'media_source/browse_media', media_content_id: `${HISTORY_ROOT}/${folder}` }).then((r) => {
      if (this._histSeq !== seq) return;
      const items = (r.children || []).filter(c => c.can_play && /^(image|video)\//.test(c.media_content_type || 'image/'))
        .map(c => this._parseHistory(folder, c)).filter(Boolean)
        // newest first; at the same second the picture before its video
        .sort((a, b) => (a.stamp !== b.stamp ? (a.stamp < b.stamp ? 1 : -1) : a.video - b.video));
      // A video without a thumbnail shows the picture saved at the same second, when there is one
      const pics = new Map(items.filter(x => !x.video).map(x => [x.stamp, x.id]));
      items.forEach((x) => { if (x.video && !x.thumb) x.posterId = pics.get(x.stamp) || null; });
      this._hist = { folder, items, at: Date.now() };
      this.render();
    }).catch(() => {
      if (this._histSeq !== seq) return;
      // No folder yet (no still saved, history off) reads the same as an empty one
      this._hist = { folder, items: [], at: Date.now() };
      this.render();
    });
  }

  // A signed URL for a history file; null until resolved (resolving renders again) and while it does not resolve. A URL
  // that could not be renewed stays: its signature outlasts RESOLVE_MS
  _histUrl(id) {
    const c = this._histUrls.get(id);
    if (c && c.url && !c.err && Date.now() - c.at < RESOLVE_MS) return c.url;
    if (c && (c.pending || (c.err && Date.now() - c.at < RESOLVE_RETRY_MS))) return c.url || null;
    const h = this._hass;
    if (!h || !h.callWS) return null;
    this._histUrls.set(id, { ...(c || {}), pending: true });
    const done = (url) => { this._histUrls.set(id, { url: url || (c && c.url) || null, at: Date.now(), err: !url }); this.render(); };
    h.callWS({ type: 'media_source/resolve_media', media_content_id: id }).then(r => done((r && r.url) || null), () => done(null));
    return c ? c.url || null : null;
  }

  // The file's last request failed (also while it is asked for again)
  _histLost(id) { const c = this._histUrls.get(id); return !!c && !!c.err; }

  // The next render asks again for the file, or without an id for every file, whose last request failed
  _histAgain(id) { this._histUrls.forEach((c, k) => { if (c.err && (!id || k === id)) c.at = 0; }); }

  _histLabel(it) {
    const today = this._today();
    const [y, mo, d] = it.date.split('-');
    const pm = /^preset_(\d+)$/.exec(it.kind);
    const k = pm ? [`Preset P${parseInt(pm[1], 10) + 1}`, 'mdi:crosshairs-gps'] : (KINDS[it.kind] || [human(it.kind), 'mdi:image-outline']);
    const day = it.date === today ? '' : `${d}.${mo}${y === today.slice(0, 4) ? '' : `.${y}`} `;
    // it.time is HH:MM in HA's time zone: format those digits, not an instant, so the browser's zone cannot shift it
    const [hh, mm] = it.time.split(':').map(Number);
    return { when: `${day}${clockTime(this._hass, new Date(2000, 0, 1, hh, mm))}`, kind: k[0], icon: k[1] };
  }

  // History day: only that day's files and station recordings show, newest first; null goes back to the newest
  _setDay(day) {
    this._hday = day || null;
    this._hn = HISTORY_PAGE;
    if (this._htab === 'station') this._loadStation();
    this.render();
  }

  // The card's month grid: on Station it marks the days with history on the station, on the other sub-tabs the days
  // of their own files. Without a websocket (nothing to read the days or the files with), HA's date dialog or the
  // browser's picker
  _pickDay(btn) {
    const h = this._hass;
    if (h && h.callWS) { this._openCal(); return; }
    this._openPicker(btn);
  }

  // Focus on open: the shown day, else (a local sub-tab) its newest marked day, else today. A local sub-tab opened
  // before its listing arrived (wait) moves to the newest marked day once it does, unless the focus was moved
  _openCal() {
    this._hcalSeq += 1;
    this._hcalDays = new Map();
    this._hcal = { tab: this._htab };
    const { min, max } = this._calBounds();
    const marks = this._htab === 'station' ? null : this._calMarks();
    const newest = marks && marks.size ? [...marks].sort().pop() : null;
    const inside = d => !!d && d >= min && d <= max;
    const focus = inside(this._hday) ? this._hday : (inside(newest) ? newest : max);
    const wait = !inside(this._hday) && this._htab !== 'station' && !marks;
    Object.assign(this._hcal, { min, max, focus, month: focus.slice(0, 7), wait });
    this._calLoad(this._hcal.month);
    this.render();
    this._focus(`hcal-${focus}`);
  }

  // back: focus returns to the day button
  _closeCal(back) {
    if (!this._hcal) return;
    this._hcal = null;
    this._hcalSeq += 1;
    this.render();
    if (back) this._focus('hday');
  }

  // Asks the integration once per month while the calendar is open; a failed or unsupported answer leaves that month
  // unmarked (the grid still picks any day) and says so; the next opening asks again
  _calLoad(ym) {
    const h = this._hass;
    if (!h || !h.callWS || !this._hcal || this._hcal.tab !== 'station' || this._hcalDays.has(ym)) return;
    const seq = this._hcalSeq, id = this._config.entity;
    this._hcalDays.set(ym, { st: 'loading', days: new Set() });
    Promise.resolve().then(() => h.callWS({ type: STATION_DAYS_WS, entity_id: id, month: ym })).then((r) => {
      if (this._hcalSeq !== seq) return;
      if (!r || !r.supported || !Array.isArray(r.days)) throw new Error('no days');
      this._hcalDays.set(ym, { st: 'ok', days: new Set(r.days.filter(d => typeof d === 'string')) });
      this.render();
    }).catch(() => {
      if (this._hcalSeq !== seq) return;
      this._hcalDays.set(ym, { st: 'err', days: new Set() });
      this.render();
    });
  }

  // The open calendar's bounds: Station the integration's listing window, a local sub-tab its oldest file's day; both
  // end today (a local sub-tab without files, or still loading: today only)
  _calBounds() {
    const max = this._today();
    if (this._hcal.tab === 'station') return { min: isoAdd(max, -(STATION_DAYS - 1)), max };
    const files = this._calFiles();
    const oldest = files && files.length ? files.reduce((m, x) => (x.date < m ? x.date : m), files[0].date) : max;
    return { min: oldest < max ? oldest : max, max };
  }

  // A local sub-tab's files (all kinds), from the folder listing the card already holds; null while it loads
  _calFiles() {
    const items = this._hist && this._hist.items;
    return items ? items.filter(x => histTab(x.kind) === this._hcal.tab) : null;
  }

  // A local sub-tab's marked days: those of its files its media filter shows (the list a picked day opens); the
  // listing is the whole folder, so none are missing
  _calMarks() {
    const files = this._calFiles();
    if (!files) return null;
    const hf = { pic: true, vid: true, ...(this._hfilt[this._hcal.tab] || {}) };
    return new Set(files.filter(x => (x.video ? hf.vid : hf.pic)).map(x => x.date));
  }

  // Moves the calendar's focus to day `iso` (kept within its bounds), showing that day's month
  _calMove(iso) {
    const C = this._hcal;
    C.wait = false;
    const day = iso < C.min ? C.min : (iso > C.max ? C.max : iso);
    C.focus = day;
    if (day.slice(0, 7) !== C.month) { C.month = day.slice(0, 7); this._calLoad(C.month); }
    this.render();
    this._focus(`hcal-${day}`);
  }

  // The calendar: one month, days with history (Station: on the station; other sub-tabs: this camera's files) marked
  // with a dot, today outlined, the shown day filled; days outside the bounds disabled and never marked. It covers the
  // History bar and list (inert meanwhile) and keeps the card's height; on the short local sub-tabs it opens upward
  // over the picture
  _calHtml() {
    const C = this._hcal, h = this._hass;
    const lang = (h.locale && h.locale.language) || h.language || 'en';
    const fmt = (o) => { try { return new Intl.DateTimeFormat(lang, { timeZone: 'UTC', ...o }); } catch (e) { return new Intl.DateTimeFormat('en', { timeZone: 'UTC', ...o }); } };
    // Bounds follow the folder listing as it arrives or changes
    Object.assign(C, this._calBounds());
    const station = C.tab === 'station';
    const local = station ? null : this._calMarks();
    if (C.wait && local) {
      C.wait = false;
      const newest = local.size ? [...local].sort().pop() : null;
      if (newest && newest >= C.min && newest <= C.max && newest !== C.focus) {
        const a = this.shadowRoot.activeElement, here = !!a && !!a.closest && !!a.closest('.hcal');
        C.focus = newest;
        C.month = newest.slice(0, 7);
        if (here) Promise.resolve().then(() => this._focus(`hcal-${newest}`));
      }
    }
    const [y, m] = C.month.split('-').map(Number);
    const at = d => new Date(Date.UTC(y, m - 1, d, 12));
    const n = new Date(Date.UTC(y, m, 0, 12)).getUTCDate();
    const fw = firstWeekday(h);
    const got = station ? this._hcalDays.get(C.month) : null;
    const failed = station && !!got && got.st === 'err';
    const loading = station ? !got || got.st === 'loading' : !local;
    const marks = loading || failed ? null : (station ? got.days : local);
    const hf = { pic: true, vid: true, ...(this._hfilt[C.tab] || {}) };
    const noun = station ? '' : CAL_NOUNS[C.tab][hf.pic && hf.vid ? 0 : (hf.pic ? 1 : 2)];
    const what = station ? ', history on the HomeBase' : `, has ${noun.toLowerCase()}`;
    const legend = station ? 'History on the HomeBase (any device)'
      : (this._calFiles() && this._calFiles().length ? `${noun}, this camera` : `No ${noun.toLowerCase()} for this camera`);
    const title = fmt({ month: 'long', year: 'numeric' }).format(at(1));
    const long = fmt({ weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
    const wd = fmt({ weekday: 'narrow' });
    // Weekday names taken from a week whose first day (day 1 of that month) is a Sunday
    const heads = [0, 1, 2, 3, 4, 5, 6].map(i => `<span>${escapeHtml(wd.format(new Date(Date.UTC(2023, 0, 1 + ((fw + i) % 7), 12))))}</span>`).join('');
    // The one day in the tab order: the focused day when in this month, else the month's first day within the bounds
    const first = `${C.month}-01`;
    const tab = C.focus.startsWith(C.month) ? C.focus : (first < C.min ? C.min : first);
    const cells = [];
    for (let i = (at(1).getUTCDay() - fw + 7) % 7; i > 0; i--) cells.push('<span></span>');
    for (let d = 1; d <= n; d++) {
      const iso = `${C.month}-${String(d).padStart(2, '0')}`;
      const off = iso < C.min || iso > C.max, has = !off && !!marks && marks.has(iso), on = iso === this._hday;
      cells.push(`<button class="hcd${has ? ' has' : ''}${on ? ' on' : ''}${iso === C.max ? ' today' : ''}" type="button" data-hcald="${iso}" data-focus="hcal-${iso}" tabindex="${iso === tab ? 0 : -1}"
        aria-label="${escapeHtml(`${long.format(at(d))}${has ? what : ''}`)}"${on ? ' aria-pressed="true"' : ''}${iso === C.max ? ' aria-current="date"' : ''}${off ? ' disabled' : ''}>${d}</button>`);
    }
    const rows = [];
    for (let i = 0; i < cells.length; i += 7) rows.push(`<div class="hcr">${cells.slice(i, i + 7).join('')}</div>`);
    const nav = (k, icon, label, off) => `<button class="hcn" type="button" data-hcalm="${k}" data-focus="hcal-m${k}" aria-label="${label}"${off ? ' disabled' : ''}><ha-icon icon="${icon}"></ha-icon></button>`;
    return `<div class="hcal${station ? '' : ' up'}" role="dialog" aria-modal="true" aria-label="Go to a day">
          <div class="hch">${nav(-1, 'mdi:chevron-left', 'Previous month', C.month <= C.min.slice(0, 7))}<span class="hct" aria-live="polite">${escapeHtml(title)}</span>${nav(1, 'mdi:chevron-right', 'Next month', C.month >= C.max.slice(0, 7))}${this._hday ? '<button class="hcn txt" type="button" data-hcalclear data-focus="hcal-clear" aria-label="Back to the newest">Newest</button>' : ''}<button class="hcn" type="button" data-hcalx data-focus="hcal-close" aria-label="Close"><ha-icon icon="mdi:close"></ha-icon></button></div>
          <div class="hcw" aria-hidden="true">${heads}</div>
          <div class="hcg" role="group" aria-label="${escapeHtml(title)}"${loading ? ' aria-busy="true"' : ''}>${rows.join('')}</div>
          <div class="hcf">${loading ? `<i class="spin sm" aria-hidden="true"></i><span>${station ? 'Loading days with history…' : 'Loading saved files…'}</span>`
            : (failed ? '<span>Days with history not available</span>' : `<i class="hcdot" aria-hidden="true"></i><span>${escapeHtml(legend)}</span>`)}</div>
        </div>`;
  }

  // Opens HA's date dialog (ha-date-input), else the browser's date picker over the day button
  _openPicker(btn) {
    const items = (this._hist && this._hist.items) || [];
    const max = this._today();
    // Station: the integration's listing window; the local sub-tabs: the oldest saved file's day
    const back = new Date(`${max}T12:00:00`);
    back.setDate(back.getDate() - (STATION_DAYS - 1));
    const sMin = `${back.getFullYear()}-${String(back.getMonth() + 1).padStart(2, '0')}-${String(back.getDate()).padStart(2, '0')}`;
    const min = this._htab === 'station' ? sMin : (items.length ? items[items.length - 1].date : max);
    dateInputReady().then((ok) => {
      if (ok) {
        if (!this._di) {
          const di = document.createElement('ha-date-input');
          di.hidden = true;
          di.canClear = true;
          di.addEventListener('value-changed', (ev) => { ev.stopPropagation(); this._setDay(ev.detail && ev.detail.value); this._focus('hday'); });
          di.addEventListener('change', ev => ev.stopPropagation());
          this.shadowRoot.append(di);
          this._di = di;
        }
        const di = this._di;
        Object.assign(di, { locale: this._hass.locale, min, max, value: this._hday || undefined });
        if (typeof di._openDialog === 'function') { di._openDialog(); return; }
        const inp = di.shadowRoot && di.shadowRoot.querySelector('ha-input');
        if (inp) { inp.click(); return; }
      }
      let n = this._dn;
      if (!n) {
        n = document.createElement('input');
        n.type = 'date';
        n.className = 'hdn';
        n.tabIndex = -1;
        n.setAttribute('aria-hidden', 'true');
        n.addEventListener('change', () => { this._setDay(n.value); this._focus('hday'); });
        this.shadowRoot.append(n);
        this._dn = n;
      }
      const r = btn.getBoundingClientRect();
      Object.assign(n.style, { left: `${r.left}px`, top: `${r.bottom}px` });
      Object.assign(n, { min, max, value: this._hday || '' });
      try { n.showPicker(); } catch (e) { n.focus(); }
    });
  }

  // ---- the station's own recordings (sub-tab Station) ----
  // Lists them through the integration a page at a time, newest first: the first page when the sub-tab opens and on
  // refresh (the previous first page stays while loading), the next one on Show more (from the cursor `next`). A page
  // asks the station a few days only: one that adds nothing while older days remain is followed by the next at once.
  _loadStation(more) {
    const h = this._hass;
    if (!h || !h.callWS) return;
    const prev = this._srec;
    if (more && (!prev || !prev.items || !prev.next || prev.loading || prev.moreLoading)) return;
    const id = this._config.entity, seq = (this._sseq || 0) + 1;
    this._sseq = seq;
    const day = this._hday;
    const same = prev && prev.items && prev.day === day;
    const base = more ? prev.items : [];
    this._srec = more ? { ...prev, moreLoading: true }
      : { items: same ? prev.items.slice(0, HISTORY_PAGE) : null, supported: prev ? prev.supported : true, loading: true,
        err: null, more: false, next: null, day };
    this.render();
    const ask = (before) => {
      const req = { type: STATION_WS, entity_id: id, limit: HISTORY_PAGE };
      if (before) req.before = before;
      if (day) req.day = day;
      h.callWS(req).then((r) => {
        if (this._sseq !== seq) return;
        const supported = !!(r && r.supported);
        if (supported) STATION_SUPPORT.delete(id); else STATION_SUPPORT.set(id, false);
        // Hidden at once unless it is the open sub-tab (then from the next opening: the tabs stay under the pointer)
        if (!supported && this._htab !== 'station') this._stationTab = false;
        const rows = supported ? (Array.isArray(r.recordings) ? r.recordings : []).map(x => this._parseRecording(x)).filter(Boolean) : [];
        const had = new Set(base.map(x => x.id));
        const added = rows.filter(x => !had.has(x.id));
        const next = supported && r.more && r.next ? String(r.next) : null;
        if (!added.length && next && next !== before) { ask(next); return; }
        const items = [...base, ...added];
        // Show more kept focus: it moves to the first added row (Show more itself goes when the list is complete)
        const a = this.shadowRoot.activeElement;
        const fromMore = more && a && a.dataset && a.dataset.focus === 'smore';
        this._srec = { items, supported, loading: false, err: null, more: !!next, next, day };
        this.render();
        if (fromMore) {
          // The first enabled button of the first added row, else Show more
          const first = items[base.length];
          const to = (k) => { this._focus(k); const f = this.shadowRoot.activeElement; return !!f && f.dataset.focus === k; };
          if (!first || !(to(`hist-${first.id}`) || to(`rsave-${first.rid || first.id}`))) this._focus('smore');
        }
      }).catch((e) => {
        if (this._sseq !== seq) return;
        const msg = (e && e.message) || 'The station did not answer';
        // A cursor the integration no longer takes (a newer library): start again from the first page
        if (more && e && e.code === 'invalid_format') { this._srec = { ...prev, moreLoading: false }; this._loadStation(false); return; }
        if (more) { this._srec = { ...prev, moreLoading: false }; this._toast(msg); this.render(); return; }
        this._srec = { items: same ? prev.items : null, supported: true, loading: false, err: msg, more: false, next: null, day };
        if (same) this._toast(msg);
        this.render();
      });
    };
    ask(more ? prev.next : null);
  }

  // One row of the station list, with its start as date and HH:MM in HA's time zone (like a history file name)
  _parseRecording(x) {
    const ms = x ? Date.parse(x.started_at) : NaN;
    if (isNaN(ms)) return null;
    // The library's ref names the recording in every later request; a row without one is listed, not playable
    const rid = typeof x.ref === 'string' && x.ref ? x.ref : null;
    let date, time;
    try {
      const t = new Intl.DateTimeFormat('sv-SE', { timeZone: (this._hass.config && this._hass.config.time_zone) || undefined,
        year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date(ms));
      [date, time] = t.split(' ');
    } catch (e) { const d = new Date(ms); date = d.toISOString().slice(0, 10); time = d.toTimeString().slice(0, 5); }
    // No kind: the integration names the file `event`, so it reads Event here too. A recording saved in several
    // MP4s (a video-format change) is saved without a media id: it plays whole from the station
    return { id: rid ? `rec:${rid}` : `rec:${x.record_id}@${ms}`, rid, date, time, kind: x.kind || 'event', video: true, station: true,
      thumb: x.thumb_url || null, dur: typeof x.duration_s === 'number' ? x.duration_s : null, settled: !!x.settled,
      mcid: x.media_content_id || null, saved: !!x.media_content_id || x.saved === true };
  }

  // Save: fetches one recording from the station into the history folder (5-10 s; the station serves one at a time)
  _fetchRecording(rid) {
    const h = this._hass;
    const it = this._srec && this._srec.items && this._srec.items.find(x => x.rid === rid);
    if (!h || !rid || !it || this._sfetch.has(rid) || !it.settled || it.saved) return;
    this._sfetch.set(rid, 'save');
    this.render();
    const cam = this._camRef();
    h.callWS({ type: STATION_FETCH_WS, entity_id: cam.id, ref: rid }).then((r) => {
      if (!r || !r.media_content_id) throw new Error('The station sent no file');
      // Saved in several MP4s: Play streams the whole recording from the station
      it.mcid = r.parts > 1 ? null : r.media_content_id;
      it.saved = true;
      it.pin = false;
      if (r.url) this._histUrls.set(r.media_content_id, { url: r.url, at: Date.now() });
      if (!cam.here()) return;
      if (this._open === 'history') this._loadHistory();
    }).catch((e) => {
      const er = (e && e.error && typeof e.error === 'object' ? e.error : e) || {};
      // The note under the row follows the row's latest Save
      it.pin = er.code === 'pin_protected';
      if (cam.shown()) this._toast(it.pin ? SAVE_PIN : er.message || 'Not fetched from the station');
    })
      .finally(() => { if (!cam.here()) return; this._sfetch.delete(rid); this.render(); });
  }

  // Play: a saved recording plays its copy in the history (one saved in several MP4s has none); any other streams from
  // the station (STATION_PLAY_WS) in the picture area, with the player's controls for seeking within what arrived, and
  // saves nothing. One play per card: another one ends the running one.
  // The play: { rid, id, item: the row played (kept while a refresh lists without it), url, muted, unsub, conn, onDrop,
  //   done: the end event ('complete' | 'error', emsg its text), lost: the websocket dropped, finAt: when either came,
  //   end: the end state shown ('complete' | 'error' | 'stopped', err its text, endAt when it showed),
  //   off: the subscription released, vid/vOff: the hooked <video> and its unhook,
  //   vt/vAt: the video's last position and when it last moved, hidAt: when the tab was hidden, watch: the interval,
  //   chk: a playlist check in flight }
  _playRecording(rid) {
    const h = this._hass, conn = h && h.connection;
    const kept = this._rplay && this._rplay.rid === rid ? this._rplay.item : null;
    const it = (this._srec && this._srec.items && this._srec.items.find(x => x.rid === rid)) || kept;
    if (!h || !rid || !it || this._sfetch.has(rid) || !it.settled || this._open !== 'history') return;
    if (it.mcid) { this._showRecording(it); return; }
    if (!conn || typeof conn.subscribeMessage !== 'function') return;
    if (this._live) { this._toast('Stop live view to play a recording'); return; }
    const was = this._rplay;
    if (was && was.rid === rid && !was.end) return;
    this._endPlay();
    const cam = this._camRef();
    const p = { rid, id: it.id, item: it, url: null, muted: true, unsub: null, conn, done: null, emsg: null, lost: false, finAt: 0,
      end: null, err: null, endAt: 0, off: false, vid: null, vOff: null, vt: null, vAt: 0, hidAt: null, watch: null, chk: false };
    p.onDrop = () => this._playDrop(p);
    if (typeof conn.addEventListener === 'function') conn.addEventListener('disconnected', p.onDrop);
    this._rplay = p;
    this._view = it.id;
    this.render();
    this._focus('hist-close');
    // No resubscribe: a websocket reconnect must not start the play again
    conn.subscribeMessage(ev => this._onPlay(p, ev), { type: STATION_PLAY_WS, entity_id: cam.id, ref: rid }, { resubscribe: false })
      .then((un) => {
        if (this._rplay === p && !p.off) { p.unsub = un; return; }
        // closed or ended while the answer was on its way
        try { Promise.resolve(un()).catch(() => {}); } catch (e) { /* the play is gone */ }
      })
      .catch((e) => { if (this._rplay === p && !p.off) this._playOver(p, p.lost ? PLAY_LOST : this._playText(e), true); });
  }

  // The integration's error ({code, message}, or a connection's {error: {code, message}}) in the card's words
  _playText(e) {
    const er = (e && e.error && typeof e.error === 'object' ? e.error : e) || {};
    return PLAY_ERRORS[er.code] || er.message || 'Not played from the station';
  }

  // The play's events: the playlist URL, then its end. The end only marks that no more data comes: the end state
  // waits for the video to stop (_playWatch), except before the URL, where nothing plays.
  _onPlay(p, ev) {
    if (this._rplay !== p || p.off || !ev) return;
    if (ev.end) {
      if (p.done) return;
      p.done = ev.end === 'complete' ? 'complete' : 'error';
      p.emsg = p.done === 'error' ? this._playText(ev) : null;
      p.finAt = Date.now();
      if (!p.url) this._playOver(p, p.emsg, true); else this._playWatch(p);
      return;
    }
    if (ev.url && !p.url) {
      p.url = String(ev.url);
      const el = document.createElement('ha-hls-player');
      const h = this._hass;
      el.url = h && typeof h.hassUrl === 'function' ? h.hassUrl(p.url) : p.url;
      el.autoPlay = true;
      el.playsInline = true;
      el.muted = p.muted;
      el.controls = true;
      el.fitMode = 'contain';
      const it = p.item;
      if (it && it.thumb && !THUMB_BAD.has(it.thumb)) el.posterUrl = it.thumb;
      this._rplayer = el;
      this._vslot.appendChild(el);
      p.vAt = Date.now();
      p.watch = setInterval(() => this._playWatch(p), 1000);
      Promise.resolve(el.updateComplete).then(() => this._playWatch(p), () => {});
      this.render();
    }
  }

  // The player's <video> (in HA's ha-hls-player; it can render a new one after an error, so looked up each time)
  _rpVideo() {
    const r = this._rplayer && (this._rplayer.shadowRoot || this._rplayer);
    return r ? r.querySelector('video') : null;
  }

  // Follows the play's video: its end, its position, playing again after the end state, its mute
  _playHook(p, v) {
    if (p.vOff) p.vOff();
    p.vOff = null;
    p.vid = v;
    if (!v) return;
    const watch = () => this._playWatch(p);
    const again = () => {
      if (this._rplay !== p || !p.end) return;
      p.end = null;
      p.err = null;
      p.vAt = Date.now();
      this.render();
    };
    const vol = () => {
      if (this._rplay !== p || p.muted === v.muted) return;
      p.muted = v.muted;
      if (this._rplayer) this._rplayer.muted = v.muted;
      this.render();
    };
    const evs = [['ended', watch], ['timeupdate', watch], ['playing', again], ['volumechange', vol]];
    evs.forEach(([n, f]) => v.addEventListener(n, f));
    p.vOff = () => evs.forEach(([n, f]) => v.removeEventListener(n, f));
  }

  // The end state comes when the video ends (the playlist's end mark), or, after the end event or a websocket drop,
  // when it has not moved for PLAY_STALL_MS (paused by the viewer does not count; seeking after a complete end
  // neither); after a complete end the playlist is checked first (_playCheck)
  _playWatch(p) {
    if (this._rplay !== p || p.off || !this._rplayer) return;
    const v = this._rpVideo();
    if (v !== p.vid) this._playHook(p, v);
    if (p.end) return;
    if (v && v.ended) { this._playStopped(p, true); return; }
    const served = p.done === 'complete' && !p.lost;
    const now = Date.now(), t = v ? v.currentTime : null;
    if (t !== p.vt || (v && (v.paused || (served && v.seeking)))) { p.vt = t; p.vAt = now; }
    if (!(p.done || p.lost) || now - Math.max(p.vAt, p.finAt) < PLAY_STALL_MS) return;
    if (served) this._playCheck(p); else this._playStopped(p, false);
  }

  // A stall after a complete end: one request for the playlist; 404/410 (the integration freed the play) ends it,
  // anything else (served, a network error, no answer within PLAY_STALL_MS) waits another PLAY_STALL_MS
  _playCheck(p) {
    if (p.chk) return;
    p.chk = true;
    const h = this._hass;
    const url = h && typeof h.hassUrl === 'function' ? h.hassUrl(p.url) : p.url;
    let tm = null;
    const late = new Promise((res) => { tm = setTimeout(() => res(false), PLAY_STALL_MS); });
    const ask = Promise.resolve().then(() => fetch(url, { cache: 'no-store' })).then((r) => r.status === 404 || r.status === 410, () => false);
    Promise.race([ask, late]).then((gone) => {
      clearTimeout(tm);
      p.chk = false;
      if (this._rplay !== p || p.off || p.end) return;
      if (gone) this._playStalled(p); else p.vAt = Date.now();
    });
  }

  // The playlist is no longer served after a complete end: the recording's end state over its thumbnail, the
  // subscription released
  _playStalled(p) {
    this._playRelease(p);
    this._dropPlayer();
    this._playOver(p, null, false);
  }

  // The video stopped: the end of the recording, or the error or drop that cut it short
  _playStopped(p, ended) {
    const msg = p.done === 'error' ? p.emsg : ((p.done === 'complete' && ended) || !p.lost ? null : PLAY_LOST);
    this._playOver(p, msg, false);
  }

  // The end state (msg null: the recording's end): Play again and the text; the player stays for seeking back.
  // release: the subscription is over too (refused, or ended before the URL)
  _playOver(p, msg, release) {
    if (release) this._playRelease(p);
    p.end = msg ? 'error' : 'complete';
    p.err = msg || null;
    p.endAt = Date.now();
    if (msg) this._toast(msg); else this.render();
  }

  // A websocket drop ends the subscription without an end event: what arrived plays on, then "Connection lost"
  _playDrop(p) {
    if (this._rplay !== p || p.off || p.lost) return;
    p.lost = true;
    p.finAt = Date.now();
    if (!p.url) this._playOver(p, PLAY_LOST, true); else this._playWatch(p);
  }

  // Play again: the player starts over while the play is still served (PLAY_REPLAY_MS from the end event); otherwise a
  // new play
  _playAgain() {
    const p = this._rplay;
    if (!p) return;
    const v = this._rpVideo();
    if (!v || p.off || p.lost || Date.now() - (p.finAt || p.endAt) > PLAY_REPLAY_MS) { this._playRecording(p.rid); return; }
    p.end = null;
    p.err = null;
    p.vAt = Date.now();
    try { v.currentTime = 0; } catch (e) { /* not seekable yet */ }
    const r = v.play();
    if (r && typeof r.catch === 'function') r.catch(() => {});
    this.render();
    this._focus('hist-close');
  }

  // A hidden tab ends the play after PLAY_HIDDEN_SECONDS: checked by a timer and again when the tab is shown (a
  // background page may hold its timers)
  _playVis() {
    const p = this._rplay;
    clearTimeout(this._rpHidT);
    this._rpHidT = null;
    if (!p || p.off) return;
    if (document.visibilityState === 'hidden') {
      p.hidAt = Date.now();
      this._rpHidT = setTimeout(() => { this._rpHidT = null; if (document.visibilityState === 'hidden') this._playHidden(p); }, PLAY_HIDDEN_SECONDS * 1000);
      return;
    }
    const at = p.hidAt;
    p.hidAt = null;
    if (at && Date.now() - at >= PLAY_HIDDEN_SECONDS * 1000) this._playHidden(p);
  }

  _playHidden(p) {
    if (this._rplay !== p || p.off) return;
    this._playRelease(p);
    this._dropPlayer();
    p.end = 'stopped';
    p.err = PLAY_HIDDEN;
    if (this.content) this.render();
  }

  // Releases the play's subscription once (the integration then frees its segments), its timers and listeners
  _playRelease(p) {
    p.off = true;
    clearInterval(p.watch);
    p.watch = null;
    clearTimeout(this._rpHidT);
    this._rpHidT = null;
    if (p.vOff) p.vOff();
    p.vOff = null;
    p.vid = null;
    if (p.conn && typeof p.conn.removeEventListener === 'function') p.conn.removeEventListener('disconnected', p.onDrop);
    if (p.unsub) { const u = p.unsub; p.unsub = null; try { Promise.resolve(u()).catch(() => {}); } catch (e) { /* the play is gone */ } }
  }

  // Ends the station play shown (closed, another recording, live view, camera switch, card removed)
  _endPlay() {
    const p = this._rplay;
    if (!p) return;
    this._rplay = null;
    this._playRelease(p);
    this._dropPlayer();
  }

  _dropPlayer() {
    if (this._rplayer) { this._rplayer.remove(); this._rplayer = null; }
  }

  _showRecording(it) {
    if (this._open !== 'history') return;
    if (this._live) { this._toast('Stop live view to play a recording'); return; }
    this._view = it.id;
    this.render();
    this._focus('hist-close');
  }

  // Station thumbnails load as their row scrolls into the list's view
  _lazyThumbs() {
    const list = this.content.querySelector('.slist');
    const imgs = list ? [...list.querySelectorAll('img[data-src]')] : [];
    if (this._thumbIo && this._thumbRoot !== list) { this._thumbIo.disconnect(); this._thumbIo = null; }
    if (!imgs.length) return;
    const load = (im) => { im.src = im.dataset.src; this._thumbs.add(im.dataset.src); im.removeAttribute('data-src'); };
    if (!window.IntersectionObserver) { imgs.forEach(load); return; }
    if (!this._thumbIo) {
      this._thumbRoot = list;
      this._thumbIo = new IntersectionObserver((es) => es.forEach((e) => {
        if (e.isIntersecting && e.target.dataset.src) { load(e.target); this._thumbIo.unobserve(e.target); }
      }), { root: list, rootMargin: '40px' });
    }
    imgs.forEach(im => this._thumbIo.observe(im));
  }

  // ---- record ----
  // A clip is being recorded: by this card's action, or by anyone (the camera's state)
  _recording() {
    const st = this._st(this._config.entity);
    return !!this._rec || (!!st && st.state === 'recording');
  }

  // Seconds since the recording started: this card's press, else the camera's state change
  _recSeconds() {
    const st = this._st(this._config.entity);
    const t0 = this._rec ? this._rec.at : (st ? Date.parse(st.last_changed) : NaN);
    return isNaN(t0) ? 0 : Math.max(0, Math.floor((Date.now() - t0) / 1000));
  }

  // The integration's record action: it shares a running live view or opens the stream itself (a battery camera
  // wakes) and saves a clip of its Recording length into the history (Captures). Returns when the clip is saved.
  _record() {
    const h = this._hass;
    if (!h) return;
    if (this._recording()) { this._stopRecord(); return; }
    const R = { at: Date.now() };
    this._rec = R;
    this.render();
    const cam = this._camRef();
    Promise.resolve(h.callService(DOMAIN, 'record', { entity_id: cam.id }, undefined, false, true))
      .then((r) => {
        // An entity action answers per entity: { <entity_id>: { complete, ... } }
        const res = r && r.response;
        const body = res && (res[cam.id] || res);
        if (body && body.complete === false && cam.shown()) this._toast('The clip ended early; the part recorded was saved');
        if (!cam.here()) return;
        if (this._open === 'history') this._loadHistory();
      })
      .catch((e) => { if (cam.shown()) this._toast((e && e.message) || 'Not recorded'); })
      .finally(() => { if (this._rec === R) this._rec = null; if (cam.here()) this.render(); });
  }

  // The integration's stop_recording action: the running clip ends and is saved as recorded so far (this card's or
  // anyone's: the camera's state says recording)
  _stopRecord() {
    const h = this._hass;
    if (!h || this._recStop) return;
    this._recStop = true;
    this.render();
    const cam = this._camRef();
    Promise.resolve(h.callService(DOMAIN, 'stop_recording', { entity_id: cam.id }))
      .catch((e) => {
        if (cam.shown()) this._toast((e && e.message) || 'Not stopped');
        if (!cam.here()) return;
        this._recStop = false;
        this.render();
      });
  }

  _recTick() {
    if (!this.content || !this._recording()) return;
    const txt = `${this._recSeconds()} s`;
    this.content.querySelectorAll('[data-rect]').forEach((n) => { if (n.textContent !== txt) n.textContent = txt; });
  }

  _today() {
    const tz = this._hass && this._hass.config && this._hass.config.time_zone;
    try { return new Intl.DateTimeFormat('sv-SE', { timeZone: tz || undefined }).format(new Date()); } catch (e) { return new Date().toISOString().slice(0, 10); }
  }

  // ================== LIVE VIEW ==================
  _liveSeconds() {
    const s = parseFloat(this._config.live_seconds);
    return isNaN(s) || s < 10 ? LIVE_S : s;
  }

  // HA defines ha-camera-stream only once a camera card module has loaded; a picture-entity card element
  // (never attached, no hass) imports it without opening anything
  async _streamReady() {
    if (customElements.get('ha-camera-stream')) return;
    if (window.loadCardHelpers) {
      const helpers = await window.loadCardHelpers();
      helpers.createCardElement({ type: 'picture-entity', entity: this._config.entity, camera_view: 'auto' });
    }
    await Promise.race([customElements.whenDefined('ha-camera-stream'), new Promise((_, rej) => setTimeout(() => rej(new Error('ha-camera-stream')), 10000))]);
  }

  // Whether the camera offers a live stream (CameraEntityFeature.STREAM): only then live view and record
  _canLive(st) { return !!st && ((st.attributes.supported_features || 0) & 2) === 2; }

  // True when the card is connected, in a visible tab, not an editor preview, and not hidden (e.g. display: none)
  _isCardVisible() {
    if (!this.isConnected || this.preview || !this._hass || !this.content) return false;
    if (document.visibilityState !== 'visible') return false;
    if (typeof this.checkVisibility === 'function' && !this.checkVisibility()) return false;
    return true;
  }

  // `auto_live`: true | 'timed' (a timed view) or 'continuous', started when the card is shown
  _autoMode() {
    const a = this._config && this._config.auto_live;
    if (a === true || a === 'timed') return 'timed';
    return a === 'continuous' ? 'continuous' : null;
  }

  // Once per showing: the card is on screen in a visible tab, not an editor preview, and the camera is available
  _autoTry() {
    const mode = this._autoMode();
    if (!mode || this._autoDone || this._live || !this._isCardVisible()) return;
    const st = this._st(this._config.entity);
    if (!st || st.state === 'unavailable' || !this._canLive(st)) return;
    this._autoDone = true;
    this._start(mode === 'continuous');
  }

  // `live_on_detection`: starts timed live view when a camera detection sensor turns on or the doorbell rings while
  // the card is visible. A manual Stop wins for the rest of that detection (until all detection sensors turn off);
  // a ring starts once, so a Stop holds until the next ring, and against a detection turning on within RING_MS of it.
  _checkDetection(prev) {
    if (!this._config || !this._config.live_on_detection) return;
    const E = this._entities();
    if (this._newRing(E.ring)) {
      this._ringStop = null;  // a Stop's hold ends at the next ring
      if (!this._live && this._isCardVisible()) {
        this._start(false);
        if (this._live) this._live.ring = Date.parse(this._ringSeen);
      }
    }
    const detIds = DETECT.map(([k]) => E[k]).filter(Boolean);
    if (!detIds.length) return;

    const anyOn = detIds.some((id) => {
      const s = this._st(id);
      return s && s.state === 'on';
    });

    if (!anyOn) {
      this._detActive = false;
      this._detStopped = false;
      return;
    }

    const turnedOn = prev && detIds.some((id) => {
      const s0 = prev.states[id], s1 = this._st(id);
      return (!s0 || s0.state !== 'on') && (s1 && s1.state === 'on');
    });

    // The first look after the card was attached or the camera chosen only records: a detection already on then
    // began while nobody saw the card
    const was = this._detActive;
    this._detActive = true;
    if (was === null || (was && !turnedOn)) return;
    if (this._ringStop !== null && Date.now() - this._ringStop < RING_MS) this._detStopped = true;
    if (!this._detStopped && !this._live && this._isCardVisible()) this._start(false);
  }

  // True when the ring event's state (the last ring's time) differs from the one looked at before and is recent (the
  // Ringing chip's window): a ring delivered late, after a reconnect, is no new press. The first look after the card
  // was attached or the camera chosen only records; an unavailable entity keeps the last look.
  _newRing(id) {
    const s = id && this._st(id);
    if (!s || s.state === 'unavailable') return false;
    const r = ok(s) && !isNaN(Date.parse(s.state)) ? s.state : null;
    const was = this._ringSeen;
    this._ringSeen = r;
    const age = Date.now() - Date.parse(r);
    return was !== undefined && r !== null && r !== was && age > -5000 && age < RING_MS;
  }

  _start(continuous) {
    const h = this._hass, st = this._st(this._config.entity);
    if (!h || !st || st.state === 'unavailable' || !this._canLive(st)) return;
    if (this._live) { this._live.continuous = continuous; this._live.until = continuous ? null : Date.now() + this._liveSeconds() * 1000; this.render(); return; }
    this._view = null;
    this._lactDrop();
    this._live = { continuous, until: continuous ? null : Date.now() + this._liveSeconds() * 1000, started: Date.now(), video: false, muted: true, hlsTries: 0, lost: this._takenOver() };
    const L = this._live;
    this._tickT = setInterval(() => this._tick(), 1000);
    this.render();
    void this._prepareTalkback(L);
    Promise.all([this._streamReady(), this._streamTypes()]).then(([, types]) => {
      if (this._live !== L) return;
      this._attachPlayer(L, this._playerFor(types));
    }).catch(() => { if (this._live === L) this._stop('Live view not available here'); });
  }

  // WebRTC when the browser can receive the camera's codec over it (go2rtc passes the video through; without it
  // the video track is inactive and the player reports no video): H.264 in every browser, H.265 only where offered
  // (not Firefox). Else HLS, which plays HEVC via MSE. No video_codec yet (no keyframe this run) counts as HEVC.
  _playerFor(types) {
    const rtc = types.includes('web_rtc'), hls = types.includes('hls');
    const st = this._st(this._config.entity), h264 = !!st && st.attributes.video_codec === 'h264';
    if (rtc && (!hls || h264 || this._rtcHevc())) return 'web_rtc';
    if (hls) return 'hls';
    return 'auto';
  }

  _rtcHevc() {
    try {
      const c = window.RTCRtpReceiver && RTCRtpReceiver.getCapabilities && RTCRtpReceiver.getCapabilities('video');
      return !!c && c.codecs.some(x => /^video\/h265$/i.test(x.mimeType));
    } catch (e) { return false; }
  }

  // The camera's frontend stream types (camera/capabilities), once per camera
  _streamTypes() {
    if (!this._types) {
      const p = this._hass.callWS({ type: 'camera/capabilities', entity_id: this._config.entity })
        .then(r => (r && r.frontend_stream_types) || [])
        .catch(() => { if (this._types === p) this._types = null; return []; });
      this._types = p;
    }
    return this._types;
  }

  // One player, one camera consumer: 'web_rtc' or 'hls' alone ('hls': HA's first master playlist waits for a
  // full segment, ~11 s from a cold camera). 'auto': HA's combined player, which runs both at once.
  _attachPlayer(L, kind) {
    if (this._stream) { this._stream.remove(); this._stream = null; }
    const el = this._player(L, kind);
    L.player = kind;
    clearTimeout(L.stallT);
    if (kind === 'hls') {
      L.stallT = setTimeout(() => {
        if (this._live === L && !L.video && L.player === 'hls') { L.retries = (L.retries || 0) + 1; this._attachPlayer(L, 'hls'); }
      }, HLS_STALL_MS);
    }
    this._stream = el;
    this._vslot.appendChild(el);
    if (kind === 'web_rtc') {
      L.hlsT = setTimeout(() => { L.rtcDue = true; this._rtcLate(L); }, RTC_HLS_MS);
      Promise.resolve(el.updateComplete).then(() => { if (this._stream === el) this._applyMute(); });
    }
  }

  // RTC_HLS_MS passed without a report from the WebRTC player: HLS beside it (_toHls). Not while the page is hidden
  // (a hidden page may not load the video): then when it is shown.
  _rtcLate(L) {
    if (this._live !== L || !L.rtcDue || document.visibilityState !== 'visible') return;
    L.rtcDue = false;
    this._toHls(L);
  }

  _player(L, kind) {
    let el;
    if (kind === 'web_rtc' || kind === 'hls') {
      el = document.createElement(kind === 'web_rtc' ? 'ha-web-rtc-player' : 'ha-hls-player');
      el.entityid = this._config.entity;
      el.autoPlay = true;
      el.playsInline = true;
    } else {
      el = document.createElement('ha-camera-stream');
      el.hass = this._hass;
      el.stateObj = this._st(this._config.entity);
    }
    // HA's WebRTC player keeps the audio track only when it is unmuted as the track arrives: it starts unmuted
    // and the card mutes its <video> (_applyMute)
    el.muted = kind === 'web_rtc' ? false : L.muted;
    el.fitMode = this._fit();
    return el;
  }

  // A new WebRTC session for a picture that stopped (RTC_STALL_MS): a second player over the frozen one,
  // transparent until it reports video (_onStreams), then it replaces the frozen one (_swap)
  _reattach(L) {
    const el = this._player(L, 'web_rtc');
    el.classList.add('pend');
    L.next = el;
    L.nextT = setTimeout(() => { if (this._live === L && L.next === el) { this._dropNext(L); if (!L.video) this._toHls(L); } }, RTC_SWAP_MS);
    this._vslot.appendChild(el);
    Promise.resolve(el.updateComplete).then(() => { if (L.next === el) this._applyMute(el); });
  }

  _swap(L) {
    const el = L.next;
    clearTimeout(L.nextT);
    L.next = null;
    if (this._stream) this._stream.remove();
    el.classList.remove('pend');
    el.fitMode = this._fit();
    this._stream = el;
    L.fAt = null;
    this._applyMute();
  }

  _dropNext(L) {
    if (!L || !L.next) return;
    clearTimeout(L.nextT);
    L.next.remove();
    L.next = null;
  }

  // HLS after WebRTC without video: the WebRTC player stays (hidden) until HLS's first report or the view ends, and
  // plays instead when it shows video first (_fromHold)
  _toHls(L) {
    L.hold = this._stream;
    this._stream = null;
    L.hold.classList.add('pend');
    this._attachPlayer(L, 'hls');
  }

  _dropHold(L) {
    if (L.hold) { L.hold.remove(); L.hold = null; }
  }

  _fromHold(L) {
    clearTimeout(L.stallT);
    clearTimeout(L.retryT);
    if (this._stream) this._stream.remove();
    this._stream = L.hold;
    L.hold = null;
    this._stream.classList.remove('pend');
    this._stream.fitMode = this._fit();
    L.player = 'web_rtc';
    this._applyMute();
    this._firstPicture(L);
  }

  // Frames the live <video> has shown (0 without a picture). Not currentTime: Chrome, Firefox and Safari keep it
  // running on a WebRTC stream that gets no frames, and it jumps while HLS resets. Firefox counts a WebRTC stream's
  // frames only in mozPaintedFrames.
  _frames(v) {
    if (!v) return 0;
    const q = typeof v.getVideoPlaybackQuality === 'function' ? v.getVideoPlaybackQuality() : null;
    if (q && q.totalVideoFrames > 0) return q.totalVideoFrames;
    if (typeof v.mozPaintedFrames === 'number') return v.mozPaintedFrames;
    return q ? 0 : v.currentTime;
  }

  // While the page is shown, the picture on screen and the view has counted a frame (an engine may report 0 for a
  // playing stream): a WebRTC count that stood still RTC_STALL_MS starts one new session (_reattach), the next one
  // only after the picture moved again; an HLS one still HLS_FREEZE_MS gets a new player each time, up to HLS_TRIES
  // until it moved for HLS_FREEZE_MS (L.mAt: since when it moves, cleared when the watch restarts). Otherwise the
  // watch restarts: a hidden page may hold its timers, and Firefox pauses a muted video scrolled out of view.
  _watchStall(L, v, now) {
    const r = this._pic.getBoundingClientRect();
    if (document.visibilityState !== 'visible' || r.bottom <= 0 || r.top >= window.innerHeight) { L.fAt = null; return; }
    const n = this._frames(v);
    if (n > 0) L.counted = true;
    if (!L.counted) { L.fAt = null; return; }
    if (L.fAt != null && n === L.fN) {
      L.mAt = null;
      if (L.player === 'hls') {
        // the new player's count starts at 0
        if (now - L.fAt >= HLS_FREEZE_MS && L.hlsTries < HLS_TRIES) { L.fAt = now; L.fN = 0; L.hlsTries += 1; this._attachPlayer(L, 'hls'); }
      } else if (!L.stalled && !L.next && now - L.fAt >= RTC_STALL_MS) { L.stalled = true; this._reattach(L); }
      return;
    }
    if (L.fAt != null) {
      L.stalled = false;
      if (L.mAt == null) L.mAt = now;
      else if (now - L.mAt >= HLS_FREEZE_MS) L.hlsTries = 0;
    } else L.mAt = null;
    L.fN = n;
    L.fAt = now;
  }

  // The live view's mute state on the player: the WebRTC player's own <video> (the player stays unmuted, see
  // _attachPlayer), the player's `muted` otherwise
  _applyMute(el = this._stream) {
    const L = this._live;
    if (!L || !el) return;
    if (L.player !== 'web_rtc') { el.muted = L.muted; return; }
    const v = el.shadowRoot && el.shadowRoot.querySelector('video');
    if (v && v.muted !== L.muted) v.muted = L.muted;
  }

  async _prepareTalkback(L) {
    const h = this._hass, entity = this._config.entity;
    try {
      const support = await h.callWS({ type: `${DOMAIN}/talkback/status`, entity_id: entity });
      if (this._live !== L || !support.available) return;
      // half: hold-to-talk (one press = one talk, live audio muted while held); blocked: a switch that keeps Talk off
      L.talkMode = support.mode === 'half' ? 'half' : 'full';
      L.talkBlocked = support.blocked || null;
      const url = new URL('./eufy-talkback.js', import.meta.url);
      url.search = new URL(import.meta.url).search;
      const { Talkback } = await import(url.href);
      if (this._live !== L) return;
      L.talkback = new Talkback(entity, h.connection, (message) => {
        if (this._live !== L) return;
        // Full duplex unmutes while talking; hold-to-talk mutes from press to release (as the eufy app)
        const half = L.talkMode === 'half';
        if ((half ? L.talkback.state !== 'idle' : L.talkback.state === 'talking') && L.talkbackMute === undefined) {
          L.talkbackMute = L.muted;
          L.muted = half;
          this._applyMute();
        } else if (L.talkback.state === 'idle' && L.talkbackMute !== undefined) {
          L.muted = L.talkbackMute;
          delete L.talkbackMute;
          this._applyMute();
        }
        if (message) this._toast(message);
        this.render();
      });
      // Hold-to-talk asks for the microphone with a tap first where the browser reports the permission
      if (L.talkMode === 'half') await L.talkback.watchPermission();
      if (this._live !== L) return;
      this.render();
    } catch {
      // Talkback is optional. The player remains usable if it is unavailable.
    }
  }

  // Ask again which switch keeps Talk off (one changed during the live view)
  async _talkStatus(L) {
    try {
      const support = await this._hass.callWS({ type: `${DOMAIN}/talkback/status`, entity_id: this._config.entity });
      if (this._live !== L || !support.available) return;
      L.talkBlocked = support.blocked || null;
      this.render();
    } catch {
      // The last reason stays
    }
  }

  // Whether the Talk button is held to talk now (not the tap that asks for the microphone first)
  _talkHoldable(L) {
    return !!L && L.talkMode === 'half' && !!L.talkback
      && L.talkback.permission !== 'prompt' && L.talkback.permission !== 'denied';
  }

  // Hold-to-talk: a press starts one talk, its release (anywhere on the page) ends it
  _talkHold(L) {
    if (!this._talkHoldable(L) || L.talkback.session) return;
    void L.talkback.start();
    // A dialog that takes the page's focus (the microphone prompt on a phone) ends the press too
    const end = () => {
      window.removeEventListener('pointerup', end, true);
      window.removeEventListener('pointercancel', end, true);
      window.removeEventListener('blur', end);
      L.talkRelease = null;
      L.talkback.release();
    };
    L.talkRelease = end;
    window.addEventListener('pointerup', end, true);
    window.addEventListener('pointercancel', end, true);
    window.addEventListener('blur', end);
  }

  // reason: toast text ('' for none)
  _stop(reason) {
    if (!this._live && !this._stream) return;
    if (this._live) { clearTimeout(this._live.retryT); clearTimeout(this._live.stallT); clearTimeout(this._live.hlsT); this._dropNext(this._live); this._dropHold(this._live); }
    clearInterval(this._tickT);
    this._tickT = null;
    if (this._stream) { this._stream.remove(); this._stream = null; }
    const L = this._live;
    this._live = null;
    // A talk still held: its release may never reach the card
    L?.talkRelease?.();
    L?.talkback?.stop();
    // Missing in a talkback file the browser cached from an older version
    L?.talkback?.unwatch?.();
    this._moves = this._moves.slice(0, 1);
    this._atPreset = null;
    this._preOpen = false;
    this._pconfirm = null;
    clearTimeout(this._holdT);
    this._awake(false);
    if (reason) this._toast(reason);
    if (this.content) this.render();
  }

  // When another camera of the station last ended this camera's view: asking again would end that camera's
  _takenOver() {
    const st = this._st(this._config.entity);
    return (st && st.attributes.live_taken_over_at) || null;
  }

  // Once a second while live: the countdown in place, the end, the start timeout
  _tick() {
    const L = this._live;
    if (!L) return;
    const now = Date.now(), lost = this._takenOver();
    if (lost && lost !== L.lost) { this._stop('Another camera of this station was opened'); return; }
    if (L.until && now >= L.until) { this._stop(''); return; }
    if (!L.video && now - L.started > START_TIMEOUT_MS) { this._stop('No picture from the camera'); return; }
    const txt = L.until ? mmss(Math.ceil((L.until - now) / 1000)) : '∞';
    this.content.querySelectorAll('[data-tick]').forEach((n) => { if (n.textContent !== txt) n.textContent = txt; });
    const v = L.video && this._liveVideo();
    if (v) this._noteRatio(this._config.entity, v.videoWidth, v.videoHeight);
    if (L.player === 'web_rtc' || L.player === 'hls') this._watchStall(L, v, now);
    const ws = `${Math.floor((now - L.started) / 1000)} s`;
    this.content.querySelectorAll('[data-wake]').forEach((n) => { if (n.textContent !== ws) n.textContent = ws; });
  }

  // A hidden tab ends a timed live view; a continuous one keeps running (a wall display). An auto-live card starts
  // again when the tab is shown again. Around the browser's full screen the hide counts only from FS_HIDE_MS on, checked
  // by a timer and again when the page is shown (an app in the background may hold the page's timers).
  _visibility() {
    this._playVis();
    clearTimeout(this._visT);
    this._visT = null;
    if (document.visibilityState === 'hidden') {
      if (document.fullscreenElement || Date.now() - (this._fsAt || 0) < FS_HIDE_MS) {
        this._hidAt = Date.now();
        this._visT = setTimeout(() => { this._visT = null; if (document.visibilityState === 'hidden') this._hidden(); }, FS_HIDE_MS);
      } else this._hidden();
      return;
    }
    const at = this._hidAt;
    this._hidAt = null;
    if (this._live) this._live.fAt = null;
    if (at && Date.now() - at >= FS_HIDE_MS) this._hidden();
    if (this._live) this._rtcLate(this._live);
    this._autoTry();
  }

  _hidden() {
    this._hidAt = null;
    if (this._live && !this._live.continuous) this._stop('');
    if (!this._live) this._autoDone = false;
  }

  // `streams` from HA's players: { hasVideo, hasAudio }; the first hasVideo ends the start state
  _onStreams(ev) {
    const L = this._live;
    if (!L || !ev.detail) return;
    // From the new session of a re-attach: video replaces the old player, a failure drops the new one (before
    // the first picture: HLS)
    if (L.next && ev.composedPath().includes(L.next)) {
      if (ev.detail.hasVideo) { this._swap(L); if (!L.video) this._firstPicture(L); }
      else if (ev.detail.hasVideo === false) { this._dropNext(L); if (!L.video) this._toHls(L); }
      return;
    }
    if (L.hold && ev.composedPath().includes(L.hold)) {
      if (ev.detail.hasVideo && !L.video) this._fromHold(L);
      return;
    }
    clearTimeout(L.hlsT);
    L.rtcDue = false;
    this._applyMute();  // a player that rendered a new <video> (after an error) starts unmuted
    if (ev.detail.hasAudio) L.audio = true;
    if (ev.detail.hasVideo && !L.video) { this._firstPicture(L); return; }
    // WebRTC without video (a codec the browser cannot receive): one more session, then HLS. Without audio too, HA's
    // player could not connect (it retries itself) or has no WebRTC: HLS at once.
    if (ev.detail.hasVideo === false && !L.video && L.player === 'web_rtc') {
      if (!ev.detail.hasAudio && !L.next) { clearTimeout(L.retryT); this._toHls(L); return; }
      if (!L.rtcRetry) {
        L.rtcRetry = true;
        L.retryT = setTimeout(() => { if (this._live === L && !L.video) this._reattach(L); }, RTC_RETRY_MS);
      }
      return;
    }
    // HLS reports no video when its first playlist request failed and does not retry: ask again; HA's stream
    // is warm by then and answers at once
    if (ev.detail.hasVideo === false && !L.video && L.player === 'hls') {
      // HA's stream worker holds the camera by now, or HLS failed and nothing will: the kept session goes
      this._dropHold(L);
      // Doubling waits (1, 2, 4 ... s): a camera the HomeBase cannot serve now fails every ask alike
      clearTimeout(L.retryT);
      L.retryT = setTimeout(() => { if (this._live === L && !L.video) { L.retries = (L.retries || 0) + 1; this._attachPlayer(L, 'hls'); } },
        HLS_RETRY_MS * 2 ** Math.min(L.retries || 0, 4));
    }
  }

  // The first picture of the view: ends the start state
  _firstPicture(L) {
    L.video = true;
    this._dropHold(L);
    this.render();
    this._awake(true);
    setTimeout(() => this._tick(), 300);
  }

  // The controls over the live picture: shown now; with `run`, hidden again CTL_HIDE_MS later while the live
  // picture shows. CSS hides them (class quiet) unless keyboard focus is inside or a mouse rests on a control.
  _awake(run) {
    clearTimeout(this._quietT);
    this._quietT = null;
    if (this._pic) this._pic.classList.remove('quiet');
    if (run && this._live && this._live.video) this._quietT = setTimeout(() => this._hush(), CTL_HIDE_MS);
  }

  // The live controls are faded out now (class quiet, no keyboard focus or hovered control keeping them)
  _isQuiet() {
    const bar = this._pic && this._pic.classList.contains('quiet') && this.content.querySelector('.lbar');
    return !!bar && getComputedStyle(bar).pointerEvents === 'none';
  }

  _hush() {
    clearTimeout(this._quietT);
    this._quietT = null;
    // The camera list keeps them: its chip must not move under the open list
    if (this._pic && this._live && this._live.video && !this._preOpen && this._dd !== CAM_DD) this._pic.classList.add('quiet');
  }

  // Stop pressed (bar, menu, a tap on the picture): it holds for the rest of a running detection, and after a
  // ring-started view also against the detection the same press sets off
  _userStop() {
    if (this._detActive) this._detStopped = true;
    if (this._live && this._live.ring) this._ringStop = this._live.ring;
    this._stop('');
  }

  // A tap on the bare picture; wake: it brought faded controls back, which is all it does. With
  // `double_tap_fullscreen` (and full screen offered: not on a history item in the card) the tap waits DTAP_MS for a
  // second one, which toggles full screen instead; a single tap acts after the window.
  _picTap(wake) {
    if (this._tapT) { this._tapCancel(); this._fullscreen(); return; }
    const run = () => { this._tapT = null; if (!wake) this._singleTap(); };
    if (this._config.double_tap_fullscreen && (!this._view || this._isFull())) this._tapT = setTimeout(run, DTAP_MS);
    else run();
  }

  _tapCancel() {
    clearTimeout(this._tapT);
    this._tapT = null;
  }

  // A single tap: `tap_to_live` starts a timed live view (live_seconds) or stops the running one, as the play and
  // Stop buttons do (not over a history item); else it hides the live controls (with controls on the picture: the
  // open preset row closes with them, its replace question answered no; a running save and the open camera list
  // keep it)
  _singleTap() {
    if (this._config.tap_to_live && !this._view) {
      if (this._live) this._userStop(); else this._start(false);
      return;
    }
    if (!this._ctls()) return;
    if (this._preOpen && !this._psave && this._dd !== CAM_DD) { this._preOpen = false; this.render(); }
    this._hush();
  }

  // ================== DIGITAL ZOOM ==================
  // On the camera's still and live view, and on a History picture (not a video or a station recording)
  _dzOn() { return !!this._config && this._config.digital_zoom !== false && (!this._view || this._dzImg); }

  // Scale s with the zoomed picture's top left at (x, y) frame fractions, clamped so it covers the frame
  _dzSet(s, x, y) {
    const k = Math.min(DZ_MAX, Math.max(1, s));
    this._dz = { s: k, x: Math.min(0, Math.max(1 - k, x)), y: Math.min(0, Math.max(1 - k, y)) };
    this._dzApply();
  }

  // Scale s about the frame point (fx, fy): the picture point under it stays there
  _dzAt(s, fx, fy) {
    const z = this._dz, k = Math.min(DZ_MAX, Math.max(1, s));
    this._dzSet(k, fx - ((fx - z.x) / z.s) * k, fy - ((fy - z.y) / z.s) * k);
  }

  // The transform on the still and the player's slot (never inside HA's player); `dzoomed` while above 1x
  _dzApply() {
    if (!this._pic) return;
    const z = this._dz, on = z.s > 1;
    if (on) this._pic.style.setProperty('--dzt', `translate(${(z.x * 100).toFixed(3)}%, ${(z.y * 100).toFixed(3)}%) scale(${z.s.toFixed(4)})`);
    else this._pic.style.removeProperty('--dzt');
    this._pic.classList.toggle('dzoomed', on);
  }

  _dzReset() {
    this._dz = { s: 1, x: 0, y: 0 };
    this._dzP.clear();
    this._dzG = null;
    this._dzApply();
  }

  // The gesture from the pointers down now: two pinch (scale by their distance about their midpoint, which also
  // pans), one drags while zoomed
  _dzBegin() {
    const r = this._pic.getBoundingClientRect(), pts = [...this._dzP.values()], z = this._dz;
    if (pts.length >= 2 && r.width && r.height) {
      const [a, b] = pts;
      const mx = ((a[0] + b[0]) / 2 - r.left) / r.width, my = ((a[1] + b[1]) / 2 - r.top) / r.height;
      this._dzG = { r, d: Math.hypot(a[0] - b[0], a[1] - b[1]) || 1, s: z.s, u: [(mx - z.x) / z.s, (my - z.y) / z.s] };
    } else if (pts.length === 1 && z.s > 1 && r.width && r.height) this._dzG = { r, p: pts[0], x: z.x, y: z.y };
    else this._dzG = null;
  }

  _dzMove(ev) {
    if (!this._dzP.has(ev.pointerId)) return;
    this._dzP.set(ev.pointerId, [ev.clientX, ev.clientY]);
    const g = this._dzG;
    if (!g) return;
    const pts = [...this._dzP.values()];
    if (g.d) {
      const [a, b] = pts;
      const k = Math.min(DZ_MAX, Math.max(1, g.s * Math.hypot(a[0] - b[0], a[1] - b[1]) / g.d));
      const mx = ((a[0] + b[0]) / 2 - g.r.left) / g.r.width, my = ((a[1] + b[1]) / 2 - g.r.top) / g.r.height;
      this._dzSet(k, mx - g.u[0] * k, my - g.u[1] * k);
    } else this._dzSet(this._dz.s, g.x + (pts[0][0] - g.p[0]) / g.r.width, g.y + (pts[0][1] - g.p[1]) / g.r.height);
  }

  // ok: a confirmation (neutral, check icon) rather than a failure
  _toast(text, ok, icon) {
    this._toastText = text;
    this._toastOk = !!ok;
    this._toastIcon = icon || null;
    clearTimeout(this._toastT);
    this._toastT = setTimeout(() => { this._toastText = ''; this.render(); }, TOAST_MS);
    if (this.content) this.render();
  }

  // Drops a first press waiting for its second one, and the message that asks for it
  _lactDrop() {
    if (!this._lact) return;
    this._lact = null;
    this._toastText = '';
  }

  // A live view button (`live_buttons`) or the camera's switch (`camera_switch`): the first press asks (toast), a
  // second one within LACT_ARM_MS calls the entity's action (liveAction) when the state still gives the action asked
  // for; else that press asks again with the new one
  _liveButton(id) {
    const h = this._hass, st = this._st(id);
    const a = st && st.state !== 'unavailable' ? liveAction(st) : null;
    if (!h || !a || !a.service) return;
    const nm = st.attributes.friendly_name || id;
    clearTimeout(this._lactT);
    this._awake(true);
    const L = this._lact;
    if (!L || L.id !== id || Date.now() >= L.until || L.domain !== a.domain || L.service !== a.service) {
      this._lact = { id, domain: a.domain, service: a.service, until: Date.now() + LACT_ARM_MS };
      this._lactT = setTimeout(() => { this._lact = null; this.render(); }, LACT_ARM_MS);
      this._toast(`Press again to ${a.verb.toLowerCase()} ${nm}`, true, 'mdi:gesture-tap');
      return;
    }
    this._lact = null;
    this._toastText = '';
    this.render();
    // The live view buttons are the same on every camera; the answer of a camera's own switch shows on that camera only
    const cam = this._camRef(), shared = [].concat(this._config.live_buttons || []).includes(id);
    const say = (text, good) => { if (shared || cam.shown()) this._toast(text, good); };
    Promise.resolve(h.callService(a.domain, a.service, { entity_id: id }))
      .then(() => say(`${a.verb}: ${nm}`, true), e => say((e && e.message) || 'Not applied'));
  }

  // ================== VIEW CONTROLS (immediate) ==================
  // Pan/tilt steps and go-to share one lane: the camera turns one move at a time, and a step's call returns
  // only after the move settled (~1.5 s): a step sent into a moving camera is cut short. Presses while one runs
  // wait in order, up to MOVE_QUEUE.
  _move(key, service, data) {
    if (!this._hass || this._moves.length > MOVE_QUEUE || this._psave) return;
    this._moves.push({ key, service, data });
    if (this._moves.length === 1) this._runMove(); else this.render();
  }

  _runMove() {
    const m = this._moves[0];
    if (!m || !this._hass) { this._moves = []; return; }
    if (m.service === 'pan_tilt') this._atPreset = null;
    this.render();
    const cam = this._camRef();
    Promise.resolve(this._hass.callService(DOMAIN, m.service, { entity_id: cam.id, ...m.data }))
      .then(() => { if (!cam.here()) return; this._moves.shift(); if (m.service === 'goto_preset') this._atPreset = m.data.preset; })
      .catch((e) => { if (cam.shown()) this._toast((e && e.message) || 'Not applied'); if (cam.here()) this._moves = []; })
      .finally(() => {
        if (!cam.here()) return;
        if (this._moves.length && this.isConnected) this._runMove(); else { this._moves = []; this.render(); }
      });
  }

  // 'run' for the running move, the count of waiting presses, or ''
  _moveState(key) {
    if (!this._moves.length) return { run: false, n: 0 };
    return { run: this._moves[0].key === key, n: this._moves.slice(1).filter(m => m.key === key).length };
  }

  // dir: 'in' | 'out' one step (the integration's zoom action), 'reset' to the minimum (the zoom number)
  _zoom(dir) {
    const E = this._entities(), h = this._hass, st = this._st(E.zoom);
    if (!h || !st || st.state === 'unavailable' || Object.keys(this._busy).some(k => k.startsWith('zoom'))) return;
    const min = parseFloat(st.attributes.min) || 1, max = parseFloat(st.attributes.max) || 12;
    const cur = num(st);
    if (dir === 'reset') {
      this._zoomTarget = min;
      this._ptzCall('zoom-reset', h.callService('number', 'set_value', { entity_id: E.zoom, value: min }));
      return;
    }
    this._zoomTarget = Math.min(max, Math.max(min, (isNaN(cur) ? min : cur) + (dir === 'in' ? 1 : -1)));
    this._ptz(`zoom-${dir}`, 'zoom', { direction: dir });
  }

  _ptzCall(key, p) {
    this._busy[key] = true;
    this.render();
    const cam = this._camRef();
    Promise.resolve(p).catch((e) => { if (cam.shown()) this._toast((e && e.message) || 'Not applied'); })
      .finally(() => { if (!cam.here()) return; delete this._busy[key]; this._zoomTarget = undefined; this.render(); });
  }

  // Zoom is answered at the camera's receipt (~0.1 s)
  _ptz(key, service, data) {
    const h = this._hass;
    if (!h || this._busy[key]) return;
    this._ptzCall(key, h.callService(DOMAIN, service, { entity_id: this._config.entity, ...data }));
  }

  // ================== SAVE VIEW ==================
  // The set preset slots by index: an image entity that names its slot (available ones do), or an available
  // Capture preset button. A slot the camera no longer holds keeps its entities, unavailable, and is left out.
  _presetIdx(E) {
    const btn = Object.keys(E.presetButtons).filter((i) => { const b = this._st(E.presetButtons[i]); return !!b && b.state !== 'unavailable'; });
    return [...new Set([...Object.keys(E.presetImages), ...btn].map(Number))].sort((x, y) => x - y);
  }

  // The playing live <video>: the single player's own, or the one inside HA's combined player
  _liveVideo() {
    const walk = (el, depth) => {
      if (!el || depth > 3) return null;
      if (el.tagName === 'VIDEO') return el;
      const root = el.shadowRoot || el;
      const v = [...root.querySelectorAll('video')].find(x => x.videoWidth > 0);
      if (v) return v;
      for (const p of root.querySelectorAll('ha-web-rtc-player, ha-hls-player')) { const r = walk(p, depth + 1); if (r) return r; }
      return null;
    };
    return walk(this._stream, 0);
  }

  // The live picture now as a base64 JPEG for PRESET_IMAGE_WS; null when no frame can be taken (no picture,
  // a canvas the browser taints)
  _grabFrame() {
    const v = this._liveVideo();
    if (!v || !v.videoWidth || !v.videoHeight || v.readyState < 2) return null;
    const w = Math.min(PRESET_PIC_W, v.videoWidth), h = Math.round((v.videoHeight * w) / v.videoWidth);
    try {
      const c = document.createElement('canvas');
      c.width = w;
      c.height = h;
      c.getContext('2d').drawImage(v, 0, 0, w, h);
      for (const q of PRESET_PIC_Q) {
        const url = c.toDataURL('image/jpeg', q);
        const b64 = url.slice(url.indexOf(',') + 1);
        if (url.startsWith('data:image/jpeg') && Math.floor((b64.length * 3) / 4) <= PRESET_PIC_MAX) return b64;
      }
    } catch (e) { /* SecurityError: a tainted canvas gives no pixels */ }
    return null;
  }

  // Saves what the camera shows now as a preset (save_preset): `slot` overwrites that slot, null takes the lowest
  // free one, which the action answers. The frame is taken at the press, before the save, so the picture shows the
  // view saved; it then becomes the slot's picture. Without a frame the preset is saved with no picture.
  _savePreset(slot) {
    const h = this._hass;
    if (!h || this._psave || this._moves.length || !this._live || !this._live.video) return;
    const frame = this._grabFrame();
    const P = { slot };
    this._psave = P;
    this._pconfirm = null;
    this.render();
    // The save and its picture go to the camera pressed on, even when another one is chosen meanwhile; only the
    // toasts need it on screen, the tile state no other camera chosen since
    const cam = this._camRef();
    const toast = (...a) => { if (cam.shown()) this._toast(...a); };
    const data = { entity_id: cam.id, ...(slot === null ? {} : { preset: slot }) };
    Promise.resolve(h.callService(DOMAIN, 'save_preset', data, undefined, false, true))
      .then((r) => {
        // An entity action answers per entity: { <entity_id>: { preset } }
        const res = r && r.response;
        const body = res && (res[cam.id] || res);
        const n = body && Number.isInteger(body.preset) ? body.preset : slot;
        if (n === null) { toast('Saved as a preset', true); return null; }
        if (!frame) { toast(`Saved as preset P${n + 1}; the picture could not be taken`); return null; }
        return Promise.resolve(h.callWS({ type: PRESET_IMAGE_WS, entity_id: cam.id, preset: n, image: frame }))
          .then(() => toast(`Saved as preset P${n + 1}`, true))
          .catch(e => toast(`Saved as preset P${n + 1}; picture not stored: ${(e && e.message) || 'failed'}`));
      })
      .catch((e) => {
        toast((e && e.message) || 'Not saved');
        if (!cam.here()) return;
        // The integration knows the camera is full where the card does not (slots it never listed): say so on the tile
        if (e && e.translation_key === 'presets_full') this._pfull = this._presetIdx(this._entities()).length;
      })
      .finally(() => {
        if (this._psave === P) this._psave = null;
        if (cam.here()) this.render();
      });
  }

  // Asks to replace preset `i` with the current view (a held press, the context-menu key, Shift+F10, right click)
  _askReplace(i) {
    clearTimeout(this._holdT);
    // A camera that cannot store a preset has no Save current view button: nothing to replace with
    if (this._psave || !this._live || !this._live.video || !this._preOpen || !this._entities().saveView) return;
    this._pconfirm = i;
    this._awake(true);
    this.render();
    this._focus('lpc-no');
  }

  // ================== PENDING ==================
  _settle(key, live, confirmed) {
    const p = this._pending[key];
    if (!p) return { value: live, status: '' };
    if (!p.at) return { value: p.value, status: 'pending' };
    if (confirmed) { delete this._pending[key]; return { value: live, status: '' }; }
    const age = Date.now() - p.at, lim = key === 'act' ? ACT_PENDING_MS : PENDING_MS;
    if (age <= lim) return { value: p.value, status: 'pending' };
    if (age <= lim + FAILED_MS) return { value: live, status: p.unsure ? 'unsure' : 'failed', sent: p.value };
    delete this._pending[key];
    return { value: live, status: '' };
  }

  _arm() {
    clearTimeout(this._timer);
    this._timer = null;
    if (!this.isConnected) return;
    const now = Date.now();
    const due = [];
    Object.entries(this._pending).forEach(([k, p]) => {
      const lim = k === 'act' ? ACT_PENDING_MS : PENDING_MS;
      if (p.at) due.push(p.at + lim + 50, p.at + lim + FAILED_MS + 50);
    });
    const next = Math.min(...due.filter(t => t > now));
    if (isFinite(next)) this._timer = setTimeout(() => { this._timer = null; this.render(); }, next - now);
  }

  // ================== EVENTS ==================
  _onClick(ev) {
    const path = ev.composedPath();
    const has = (k) => path.find(n => n.dataset && n.dataset[k] !== undefined);
    if (this._held) { this._held = false; ev.preventDefault(); return; }
    if (has('psave')) { this._savePreset(null); this._focus('lp-save'); return; }
    const pr = has('preplace');
    if (pr) {
      const i = this._pconfirm;
      if (pr.dataset.preplace === 'no') { this._pconfirm = null; this.render(); } else if (i !== null && i !== undefined) this._savePreset(i);
      if (i !== null && i !== undefined) this._focus(`lp-${i}`);
      return;
    }
    if (has('menu')) {
      this._setMenu(!this._menuOpen);
      this._focus(this._menuOpen ? 'mi-0' : 'menu');
      return;
    }
    if (this._menuOpen && !path.find(n => n.classList && n.classList.contains('menu'))) this._setMenu(false);
    const dd = has('dd');
    if (dd) {
      const k = dd.dataset.dd;
      this._setDd(this._dd === k ? null : k);
      this._focus(this._dd ? this._ddFocusKey(k) : `dd-${k}`);
      return;
    }
    if (this._dd && !path.find(n => n.classList && n.classList.contains('ddl'))) this._setDd(null);
    // A press outside the open History calendar closes it (and does what it pressed)
    if (this._hcal && !path.find(n => n.classList && n.classList.contains('hcal'))) this._closeCal(false);
    const la = has('lact');
    if (la) { this._liveButton(la.dataset.lact); this._focus(`lact-${la.dataset.lact}`); return; }
    const lv = has('live');
    if (lv) {
      const v = lv.dataset.live;
      if (v === 'rec') {
        if (this._menuOpen) this._setMenu(false);
        this._record();
        this._focus(this._live ? 'live-rec' : 'play');
        return;
      }
      if (v === 'stop') this._userStop();
      else if (v === 'talk') {
        const L = this._live;
        if (L?.talkMode !== 'half') L?.talkback?.toggle();
        else if (L.talkback?.permission === 'prompt') void L.talkback.allow();
      }
      else if (v === 'mute') { if (this._live) { this._live.muted = !this._live.muted; this._applyMute(); this.render(); } }
      else if (v === 'full') { if (this._menuOpen) this._setMenu(false); this._fullscreen(); this._focus('live-full'); return; }
      else if (v === 'presets') { this._preOpen = !this._preOpen; this.render(); this._focus(this._preOpen ? `lp-${this._firstPreset()}` : 'live-presets'); return; }
      else if (v === 'pin') this._start(!(this._live && this._live.continuous));
      else this._start(v === 'continuous');
      if (this._menuOpen) this._setMenu(false);
      this._focus(v === 'stop' || !this._live ? 'play' : `live-${v}`);
      return;
    }
    const act = has('action');
    if (act) {
      const v = act.dataset.action;
      if (this._stg.act === v) delete this._stg.act; else this._stg.act = v;
      this._setMenu(false);
      this._focus('menu');
      return;
    }
    const pt = has('pt');
    if (pt) { this._move(`pt-${pt.dataset.pt}`, 'pan_tilt', { direction: pt.dataset.pt }); return; }
    const zm = has('zoom');
    if (zm) { this._zoom(zm.dataset.zoom); return; }
    const gp = has('goto');
    if (gp) { this._move(`goto-${gp.dataset.goto}`, 'goto_preset', { preset: parseInt(gp.dataset.goto, 10) }); return; }
    const rp = has('rplay') || has('rsave');
    if (rp) {
      if (rp.dataset.rsave !== undefined) this._fetchRecording(rp.dataset.rsave); else this._playRecording(rp.dataset.rplay);
      return;
    }
    if (has('ragain')) { this._playAgain(); return; }
    if (has('rmute')) {
      const p = this._rplay;
      if (p) { p.muted = !p.muted; if (this._rplayer) this._rplayer.muted = p.muted; this.render(); this._focus('rmute'); }
      return;
    }
    if (has('srefresh')) { this._loadStation(); return; }
    if (has('smore')) { this._loadStation(true); return; }
    if (has('hmore')) {
      // The next tiles go after the shown ones; focus moves to the first of them
      const n0 = this._hn;
      this._hn += HISTORY_PAGE;
      this.render();
      const t = this.content.querySelectorAll('.hstrip .ht')[n0];
      if (t) t.focus({ preventScroll: true }); else this._focus('hmore');
      return;
    }
    const hv = has('hist');
    if (hv) {
      const id = hv.dataset.hist;
      this._view = this._view === id ? null : id;
      this._histAgain(id);
      this.render();
      this._focus(this._view ? 'hist-close' : `hist-${id}`);
      return;
    }
    const htab = has('htab');
    if (htab) {
      if (this._htab !== htab.dataset.htab) this._hn = HISTORY_PAGE;
      this._htab = htab.dataset.htab;
      if (this._htab === 'station') this._loadStation();
      this.render();
      this._focus(`htab-${this._htab}`);
      return;
    }
    if (has('hday')) { this._pickDay(has('hday')); return; }
    const cd = has('hcald');
    if (cd) { if (!cd.disabled) { this._closeCal(false); this._setDay(cd.dataset.hcald); this._focus('hday'); } return; }
    const cm = has('hcalm');
    if (cm) {
      const C = this._hcal;
      if (C && !cm.disabled) {
        C.wait = false;
        const k = Number(cm.dataset.hcalm), to = isoMonths(C.focus, k);
        C.month = isoMonths(`${C.month}-01`, k).slice(0, 7);
        C.focus = to < C.min ? C.min : (to > C.max ? C.max : to);
        this._calLoad(C.month);
        this.render();
        // At the last month its button is disabled: the focus goes to the grid
        this._focus(`hcal-m${k}`);
        const a = this.shadowRoot.activeElement;
        if (!a || !a.dataset || a.dataset.focus !== `hcal-m${k}`) this._focus(`hcal-${C.focus}`);
      }
      return;
    }
    if (has('hcalx')) { this._closeCal(true); return; }
    if (has('hcalclear')) { this._closeCal(false); this._setDay(null); this._focus('hday'); return; }
    if (has('hdayclear')) { this._setDay(null); this._focus('hday'); return; }
    const hf = has('hf');
    if (hf) {
      const t = this._htab, k = hf.dataset.hf;
      const f = { pic: true, vid: true, ...(this._hfilt[t] || {}) };
      // At least one kind stays shown: the last one on is not turned off
      if (!(f[k] && !f[k === 'pic' ? 'vid' : 'pic'])) f[k] = !f[k];
      this._hfilt[t] = f;
      this.render();
      this._focus(`hf-${k}`);
      return;
    }
    if (has('histclose')) {
      const id = this._view;
      this._view = null;
      this.render();
      this._focus(this._open === 'history' && id ? `hist-${id}` : 'play');
      return;
    }
    const more = has('more');
    if (more) {
      const id = more.dataset.more;
      this._open = this._open === id ? null : id;
      if (this._open === 'history') {
        this._hn = HISTORY_PAGE;
        this._hday = null;
        dateInputReady();
        // Station shows unless the integration said the camera has no station recordings
        this._stationTab = STATION_SUPPORT.get(this._config.entity) !== false;
        this._loadHistory();
        if (this._htab === 'station' && this._stationTab) this._loadStation();
      } else this._view = null;
      this.render();
      this._focus(`more-${id}`);
      return;
    }
    if (has('lretry')) {
      this._lay = null;
      this._ents = null;
      this.render();
      this._focus('more-settings');
      return;
    }
    const stab = has('stab');
    if (stab) {
      this._tab = stab.dataset.stab;
      this._tabPicked = true;
      this._dd = null;
      this.render();
      this._focus(`stab-${this._tab}`);
      return;
    }
    const opt = has('opt');
    if (opt) {
      const [kind, v] = [opt.dataset.kind, opt.dataset.opt];
      if (kind === CAM_DD) { this._setDd(null); this._switchCam(v); this._focus(`dd-${CAM_DD}`); return; }
      const live = this._ctx && this._ctx[kind];
      if (live !== undefined && String(live) === v) delete this._stg[kind]; else this._stg[kind] = v;
      const fromDd = this._dd === kind;
      if (fromDd) this._setDd(null); else this.render();
      this._focus(fromDd ? `dd-${kind}` : `opt-${kind}-${v}`);
      return;
    }
    const tg = has('tg');
    if (tg) {
      const k = tg.dataset.tg;
      const live = this._ctx && this._ctx[k];
      const cur = this._stg[k] !== undefined ? this._stg[k] : live;
      const next = cur === 'on' ? 'off' : 'on';
      if (live !== undefined && String(live) === next) delete this._stg[k]; else this._stg[k] = next;
      this.render();
      this._focus(`tg-${k}`);
      return;
    }
    const rs = has('restore');
    if (rs) {
      delete this._stg[rs.dataset.restore];
      this.render();
      this._focus(`range-${rs.dataset.restore}`);
      return;
    }
    const info = has('info');
    if (info) {
      this.dispatchEvent(new CustomEvent('hass-more-info', { detail: { entityId: info.dataset.info }, bubbles: true, composed: true }));
      return;
    }
    const a = has('act');
    if (a) {
      if (a.dataset.act === 'set') this._commit(); else { this._stg = {}; this.render(); }
      this._focus('menu');
    }
  }

  _onKey(ev) {
    // History sub-tabs, Settings tabs and section tabs: arrows, Home and End move between them (ARIA tabs)
    const t = this.shadowRoot.activeElement;
    // History calendar: Escape closes it; on a day, arrows move a day or a week, Home / End to the week's ends,
    // Page Up / Down a month
    if (this._hcal && ev.key === 'Escape') { ev.preventDefault(); this._closeCal(true); return; }
    // Tab and Shift+Tab cycle inside the open calendar (its enabled header buttons and the day in the tab order), so
    // focus never leaves it while it is open
    if (this._hcal && ev.key === 'Tab' && t && t.closest && t.closest('.hcal')) {
      const stops = [...this.content.querySelectorAll('.hcal .hcn:not(:disabled), .hcal .hcd[tabindex="0"]')];
      const i = stops.indexOf(t);
      ev.preventDefault();
      this._hcal.wait = false;
      if (stops.length) stops[i < 0 ? 0 : (i + (ev.shiftKey ? -1 : 1) + stops.length) % stops.length].focus();
      return;
    }
    if (this._hcal && t && t.dataset && t.dataset.hcald) {
      const d = t.dataset.hcald, off = (isoWeekday(d) - firstWeekday(this._hass) + 7) % 7;
      const to = { ArrowLeft: isoAdd(d, -1), ArrowRight: isoAdd(d, 1), ArrowUp: isoAdd(d, -7), ArrowDown: isoAdd(d, 7),
        Home: isoAdd(d, -off), End: isoAdd(d, 6 - off), PageUp: isoMonths(d, -1), PageDown: isoMonths(d, 1) }[ev.key];
      if (to) { ev.preventDefault(); this._calMove(to); return; }
    }
    if (t && t.dataset && t.dataset.htab && ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(ev.key)) {
      const ids = [...this.content.querySelectorAll('.htabs .stab')].map(b => b.dataset.htab);
      const i = ids.indexOf(t.dataset.htab);
      const j = ev.key === 'Home' ? 0 : (ev.key === 'End' ? ids.length - 1 : (i + (ev.key === 'ArrowRight' ? 1 : -1) + ids.length) % ids.length);
      ev.preventDefault();
      if (this._htab !== ids[j]) this._hn = HISTORY_PAGE;
      this._htab = ids[j];
      if (this._htab === 'station') this._loadStation();
      this.render();
      this._focus(`htab-${this._htab}`);
      return;
    }
    if (t && t.dataset && t.dataset.stab && ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(ev.key)) {
      const ids = [...this.content.querySelectorAll('.stab')].map(b => b.dataset.stab);
      const i = ids.indexOf(t.dataset.stab);
      const j = ev.key === 'Home' ? 0 : (ev.key === 'End' ? ids.length - 1 : (i + (ev.key === 'ArrowRight' ? 1 : -1) + ids.length) % ids.length);
      ev.preventDefault();
      this._tab = ids[j];
      this._tabPicked = true;
      this.render();
      this._focus(`stab-${this._tab}`);
      return;
    }
    if (t && t.classList && t.classList.contains('sec') && ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(ev.key)) {
      const bs = [...this.content.querySelectorAll('.secs .sec')];
      const i = bs.indexOf(t);
      const j = ev.key === 'Home' ? 0 : (ev.key === 'End' ? bs.length - 1 : (i + (ev.key === 'ArrowRight' ? 1 : -1) + bs.length) % bs.length);
      ev.preventDefault();
      bs[j].focus();
      return;
    }
    if (this._menuOpen && ev.key === 'Escape') { ev.preventDefault(); this._setMenu(false); this._focus('menu'); return; }
    if (this._dd && ev.key === 'Escape') { ev.preventDefault(); const k = this._dd; this._setDd(null); this._focus(`dd-${k}`); return; }
    if (this._dd && this._ddKey(ev, t)) return;
    if (this._pconfirm !== null && this._pconfirm !== undefined && ev.key === 'Escape') {
      ev.preventDefault();
      const i = this._pconfirm;
      this._pconfirm = null;
      this.render();
      this._focus(`lp-${i}`);
      return;
    }
    if (this._preOpen && ev.key === 'Escape' && !this._isFull()) { ev.preventDefault(); this._preOpen = false; this.render(); this._focus('live-presets'); return; }
    if (this._menuOpen && (ev.key === 'ArrowDown' || ev.key === 'ArrowUp')) {
      const items = [...this.content.querySelectorAll('.menu .mi:not(:disabled)')];
      const at = items.indexOf(this.shadowRoot.activeElement);
      const nx = items[(at + (ev.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length];
      if (nx) { ev.preventDefault(); nx.focus(); }
      return;
    }
    if (ev.key === 'Escape' && this._view) { ev.preventDefault(); this._view = null; this.render(); this._focus('more-history'); return; }
    if (ev.key === 'Escape' && Object.keys(this._stg).length) { ev.preventDefault(); this._stg = {}; this.render(); }
  }

  // The card's 16:9 frame is filled edge to edge; full screen and a portrait frame show the whole picture (a screen
  // or frame of another shape) with bars instead of cutting its sides
  _fit() { return this._isFull() || (this._config && this._shape().portrait) ? 'contain' : 'cover'; }

  // The picture is in full screen: the browser's, or the card's window full screen where the browser offers the
  // page none (the Home Assistant app on iOS, a web app on the Home Screen). document.fullscreenElement names the
  // card host (shadow retargeting), so the card's own root is asked.
  _isFull() { return !!this._pic && (!!this._winFull || this.shadowRoot.fullscreenElement === this._pic); }

  // The list host: in the picture while it is full screen (only it is drawn), else in the card. Also on render: a
  // full screen that ended while the card was detached fired its event unseen.
  _homeDd() {
    const host = this._isFull() ? this._pic : this.content;
    if (this._ddEl && this._ddEl.parentNode !== host) host.appendChild(this._ddEl);
  }

  _firstPreset() {
    const E = this._entities();
    const i = this._presetIdx(E)[0];
    return i === undefined ? 'save' : i;
  }

  _fullscreen() {
    const pic = this._pic;
    if (this._winFull) { this._setWinFull(false); return; }
    if (this._isFull()) { document.exitFullscreen().catch(() => {}); return; }
    if (!pic) return;
    if (document.fullscreenEnabled === false || !pic.requestFullscreen) { this._setWinFull(true); return; }
    this._fsAt = Date.now();
    pic.requestFullscreen().catch(() => this._setWinFull(true));
  }

  // The window full screen: the picture in the page's top layer (a manual popover), filling the window inside its
  // safe area. Where popovers are missing it is only fixed, which an ancestor with a transform or containment
  // keeps inside the card (best effort). The picture stays where it is, so a running player goes on; the card
  // keeps its height behind it, so the dashboard does not move. Esc ends it wherever the focus is.
  _setWinFull(on) {
    const pic = this._pic;
    // A refusal that lands after the card left the view starts nothing
    if (!pic || !!this._winFull === on || (on && !this.isConnected)) return;
    this._winFull = on;
    this.content.style.minHeight = on ? `${this.content.offsetHeight}px` : '';
    pic.classList.toggle('winfull', on);
    if (on && pic.showPopover) {
      pic.popover = 'manual';
      try { pic.showPopover(); } catch (e) { pic.removeAttribute('popover'); }
    }
    if (!on && pic.hasAttribute('popover')) {
      try { if (pic.matches(':popover-open')) pic.hidePopover(); } catch (e) { /* detached: closed already */ }
      pic.removeAttribute('popover');
    }
    if (on) {
      this._winKey = (ev) => {
        if (ev.key !== 'Escape' || this._menuOpen || this._dd || (this._pconfirm !== null && this._pconfirm !== undefined)) return;
        ev.preventDefault();
        ev.stopPropagation();
        this._setWinFull(false);
        this._focus('live-full');
      };
      document.addEventListener('keydown', this._winKey, true);
    } else if (this._winKey) {
      document.removeEventListener('keydown', this._winKey, true);
      this._winKey = null;
    }
    this._onFullChange();
  }

  // The full-screen button's icon and label, the list host and the player's fit follow the state
  _onFullChange() {
    if (!this.isConnected) return;
    const full = this._isFull();
    if (this._wasFull && !full) this._dzReset();
    // Full screen opens with its controls shown (a tile without them faded them out unseen)
    if (full && !this._wasFull) this._awake(true);
    this._wasFull = full;
    this._homeDd();
    if (this._stream) this._stream.fitMode = this._fit();
    this.render();
  }

  _setMenu(open) { this._menuOpen = open; this._watchOutside(open || !!this._dd); this.render(); }

  // One settings dropdown open at a time (key or null)
  _setDd(key) {
    if (key !== this._dd) { this._ddq = ''; this._ddAt = null; this._ddTa = ''; }
    if (this._dd === CAM_DD && key !== CAM_DD) this._awake(true);
    this._dd = key;
    this._watchOutside(!!key || !!this._menuOpen);
    this.render();
  }

  // The element to focus when a dropdown opens: a long list's filter field, else the staged or current option,
  // else the first
  _ddFocusKey(k) {
    const l = this.content.querySelector('.ddl');
    if (!l) return `dd-${k}`;
    if (l.querySelector('.ddq')) return `ddq-${k}`;
    const v = this._ddFocusOpt(k);
    const o = v !== '' && l.querySelector(`[data-focus="${CSS.escape(`ddo-${k}-${v}`)}"]`);
    return o ? `ddo-${k}-${v}` : ((l.querySelector('.ddo') || { dataset: {} }).dataset.focus || `dd-${k}`);
  }

  // Narrows the open list to the options matching the filter text, in place (typing keeps the field)
  _filterDd(q) {
    this._ddq = q;
    const v = this.content.querySelector('.ddv');
    if (!v) return;
    let any = false;
    v.querySelectorAll('.ddo').forEach((o) => { const m = ddMatch(o.getAttribute('aria-label'), q); o.hidden = !m; any = any || m; });
    const none = v.querySelector('.ddnone');
    if (none) none.hidden = any;
    v.scrollTop = 0;
  }

  // Scrolls the list just enough to show an option
  _ddReveal(o) {
    const v = o.parentElement;
    const top = o.offsetTop, bot = top + o.offsetHeight;
    if (top < v.scrollTop) v.scrollTop = top;
    else if (bot > v.scrollTop + v.clientHeight) v.scrollTop = bot - v.clientHeight;
  }

  // Keys in an open list: arrows, Home/End, PgUp/PgDn move; Enter in the filter field picks the first match;
  // typing goes to the filter field, or jumps to the next option starting with the typed text (no filter).
  // Returns true when the key was handled.
  _ddKey(ev, t) {
    const l = this.content.querySelector('.ddl');
    // only while focus is in the list or on its button
    if (!l || !t || ev.ctrlKey || ev.metaKey || ev.altKey || !(l.contains(t) || (t.dataset && t.dataset.dd === this._dd))) return false;
    const q = l.querySelector('.ddq');
    const v = l.querySelector('.ddv');
    const items = [...l.querySelectorAll('.ddo:not([hidden])')];
    const inQ = !!q && t === q;
    const at = items.indexOf(t);
    const go = (i) => {
      ev.preventDefault();
      const o = items[Math.max(0, Math.min(items.length - 1, i))];
      if (o) { o.focus({ preventScroll: true }); this._ddReveal(o); }
      return true;
    };
    const page = Math.max(1, Math.floor(v.clientHeight / DD_ROW) - 1);
    const k = ev.key;
    if (k === 'ArrowDown') return go(inQ || at < 0 ? 0 : at + 1);
    if (k === 'ArrowUp') {
      if (at <= 0 && q) { ev.preventDefault(); q.focus({ preventScroll: true }); return true; }
      return inQ ? (ev.preventDefault(), true) : go(at < 0 ? items.length - 1 : at - 1);
    }
    if (k === 'PageDown') return go(inQ || at < 0 ? page : at + page);
    if (k === 'PageUp') return go(at < 0 ? 0 : at - page);
    if ((k === 'Home' || k === 'End') && !inQ) return go(k === 'Home' ? 0 : items.length - 1);
    if (k === 'Enter' && inQ) { ev.preventDefault(); if (items[0]) items[0].click(); return true; }
    if (k.length !== 1 || inQ) return false;
    if (q) {
      ev.preventDefault();
      q.value += k;
      q.focus({ preventScroll: true });
      this._filterDd(q.value);
      return true;
    }
    const now = Date.now();
    if (k === ' ' && (!this._ddTa || now - this._ddTaT > 700)) return false;
    this._ddTa = (now - this._ddTaT > 700 ? '' : this._ddTa) + fold(k);
    this._ddTaT = now;
    const n = items.length;
    const from = this._ddTa.length > 1 ? Math.max(at, 0) : at + 1;
    for (let i = 0; i < n; i += 1) {
      const j = (from + i + n) % n;
      if (fold(items[j].getAttribute('aria-label')).startsWith(this._ddTa)) return go(j);
    }
    ev.preventDefault();
    return true;
  }

  // The option to focus when a dropdown opens: the staged or current one
  _ddFocusOpt(k) {
    if (k === CAM_DD) return this._config.entity;
    const r = this._ctx && this._ctx.rows && this._ctx.rows[k];
    const v = this._stg[k] !== undefined ? this._stg[k] : (this._ctx ? this._ctx[k] : undefined);
    return r && v !== undefined ? String(v) : '';
  }

  // A press outside the card closes the menu and the dropdown
  _watchOutside(on) {
    if (this._outside) { document.removeEventListener('pointerdown', this._outside, true); this._outside = null; }
    if (!on) return;
    this._outside = (ev) => {
      if (ev.composedPath().includes(this)) return;
      if (this._dd === CAM_DD) this._awake(true);
      this._menuOpen = false; this._dd = null; this._watchOutside(false); this.render();
    };
    document.addEventListener('pointerdown', this._outside, true);
  }

  // Sizes and places the open dropdown list inside the card (ha-card clips its content). The list shows up to
  // DD_MAX_ROWS rows and never fewer than DD_MIN_ROWS (or all when fewer): downward when the room to the card's
  // bottom fits it, else upward when the room above does, else the card grows by the missing height while the
  // list is open. The size follows the full option count, so filtering keeps the box. `top`: the list's scroll
  // position before a redraw; on opening, the current option is scrolled into view.
  _placeDd(top) {
    const l = this._dd && this.content.querySelector('.ddl');
    // The camera list sits at the card's level (its button is in the header or on the picture)
    const cam = !!l && l.classList.contains('camdd');
    const anc = cam ? this.content.querySelector(`[data-dd="${CAM_DD}"]`) : (l && l.parentElement);
    let grow = 0;
    const fs = cam && this._isFull();
    if (l && anc) {
      const v = l.querySelector('.ddv');
      const n = parseInt(l.dataset.n, 10) || 1;
      const chrome = l.offsetHeight - v.clientHeight;
      const full = chrome + Math.min(n, DD_MAX_ROWS) * DD_ROW - 1, least = chrome + Math.min(n, DD_MIN_ROWS) * DD_ROW - 1;
      const cr = (fs ? this._pic : this.content).getBoundingClientRect(), br = anc.getBoundingClientRect();
      // the list starts 2 px off the control and keeps 6 px from the card's edge
      const below = Math.floor(cr.bottom - this._ddGrow - br.bottom - 8), above = Math.floor(br.top - cr.top - 8);
      let h = full, up = false;
      if (full > below) {
        if (full <= above) up = true;
        else if (least <= below) h = below;
        else if (least <= above) { h = above; up = true; } else if (fs) { up = above > below; h = Math.max(above, below); } else { h = least; grow = least - below; }
      }
      l.classList.toggle('up', up);
      l.style.height = `${h}px`;
      if (cam) {
        const w = Math.min(Math.max(br.width + 40, 240), cr.width - 16);
        l.style.width = `${w}px`;
        l.style.left = `${Math.max(8, Math.min(br.left - cr.left, cr.width - 8 - w))}px`;
        l.style.top = `${up ? br.top - cr.top - 2 - h : br.bottom - cr.top + 2}px`;
      }
      if (this._ddAt !== this._dd) {
        this._ddAt = this._dd;
        const o = v.querySelector('.ddo[aria-selected="true"]:not([hidden])');
        if (o) v.scrollTop = Math.max(0, o.offsetTop - (v.clientHeight - o.offsetHeight) / 2);
      } else if (top) v.scrollTop = top;
    }
    if (grow !== this._ddGrow) {
      this._ddGrow = grow;
      this.content.style.paddingBottom = grow ? `${grow}px` : '';
    }
  }

  _focus(key) {
    const el = this.content && this.content.querySelector(`[data-focus="${CSS.escape(key)}"]`);
    if (el && !el.disabled && !el.closest('[hidden], [inert]')) el.focus({ preventScroll: true });
  }

  // A slider moved: stage the snapped value and patch its row in place (a re-render would end the drag)
  _stageRange(r) {
    const kind = r.dataset.kind;
    const c = this._ctx && this._ctx.ranges && this._ctx.ranges[kind];
    if (!c) return;
    const v = Math.min(c.max, Math.max(c.min, Math.round(parseFloat(r.value) / c.step) * c.step));
    // A select shown as a slider stages the option at the index
    if (!isNaN(c.value) && Math.abs(v - c.value) < 1e-6) delete this._stg[kind]; else this._stg[kind] = c.opts ? c.opts[v] : v;
    // A brightness turns the light on: a light not shown on is staged on with it
    const lk = c.light;
    if (lk && this._stg[kind] !== undefined && (this._stg[lk] !== undefined ? this._stg[lk] : this._ctx[lk]) !== 'on') this._stg[lk] = 'on';
    r.style.setProperty('--pos', `${(((v - c.min) / (c.max - c.min)) * 100).toFixed(1)}%`);
    r.setAttribute('aria-valuetext', c.fmt(v));
    const row = r.closest('.row');
    if (row) {
      row.classList.toggle('staged', this._stg[kind] !== undefined || (!!lk && this._stg[lk] !== undefined));
      const tgb = lk && this._stg[lk] === 'on' && row.querySelector('[data-tg]');
      if (tgb) { tgb.classList.add('on'); tgb.classList.remove('unk'); tgb.setAttribute('aria-checked', 'true'); }
      const rv = row.querySelector('.rval');
      if (rv) rv.textContent = c.fmt(v);
    }
    this._syncActs();
  }

  _syncActs() {
    const n = Object.keys(this._stg).length;
    const hdr = this.content.querySelector('.hdr');
    if (hdr) hdr.classList.toggle('staging', !!n);
    const acts = this.content.querySelector('.acts');
    if (!acts) return;
    acts.classList.toggle('off', !n);
    acts.inert = !n;
    if (n) acts.removeAttribute('aria-hidden'); else acts.setAttribute('aria-hidden', 'true');
    const set = acts.querySelector('[data-act="set"]');
    set.setAttribute('aria-label', `Set: ${n ? this._hint() : ''}`);
    set.classList.toggle('warn', n > 0 && this._restartWarn());
    const cnt = set.querySelector('.cnt');
    cnt.textContent = String(n > 1 ? n : 0);
    cnt.classList.toggle('none', n <= 1);
  }

  // A streaming-quality write ends a running live view (the integration restarts it at the new size)
  _restartWarn() { return !!this._live && Object.keys(this._stg).some(k => RESTARTS_LIVE.test(rowTk(k))); }

  // What Set will send, in send order (Set's aria-label)
  _hint() {
    const s = this._stg, c = this._ctx || {};
    const parts = [];
    (c.order || []).forEach((k) => {
      if (s[k] === undefined) return;
      const r = c.rows && c.rows[k];
      parts.push(`${r ? r.label : k} ${r ? r.fmtLive : ''} → ${r ? r.fmt(s[k]) : s[k]}`);
    });
    if (s.act) parts.push(ACTIONS[s.act].label);
    let t = parts.join(' · ');
    if (this._restartWarn()) t += ' ⚠ Changing the streaming quality restarts the live view.';
    return t;
  }

  // Set: settings in row order, then the action. Each write returns after the station's read-back.
  _commit() {
    const s = this._stg, E = this._entities(), h = this._hass;
    if (!h || !Object.keys(s).length) return;
    const items = [];
    (this._ctx.order || []).forEach((k) => {
      const lk = k.endsWith(BRI) ? k.slice(0, -BRI.length) : k;
      const id = E.rowIds[lk];
      if (s[k] === undefined || !id) return;
      const dom = id.split('.')[0];
      let call;
      // A light staged on with a brightness: the brightness call turns it on
      if (lk !== k) {
        items.push({ key: k, value: s[k], call: ['light', 'turn_on', { entity_id: id, brightness_pct: s[k] }], id, waits: !!this._dependsOn(id, rowTk(lk)),
          label: this._ctx.rows[k] ? this._ctx.rows[k].label : k, also: s[lk] === 'on' ? lk : null, settles: true });
        return;
      }
      if (dom === 'light' && s[k] === 'on' && s[k + BRI] !== undefined) return;
      if (dom === 'select') call = ['select', 'select_option', { entity_id: id, option: String(s[k]) }];
      else if (dom === 'switch' || dom === 'light') call = [dom, s[k] === 'on' ? 'turn_on' : 'turn_off', { entity_id: id }];
      else call = ['number', 'set_value', { entity_id: id, value: s[k] }];
      items.push({ key: k, value: s[k], call, id, waits: !!this._dependsOn(id, rowTk(k)), label: this._ctx.rows[k] ? this._ctx.rows[k].label : k });
    });
    if (s.act && E[s.act]) items.push({ key: 'act', value: s.act, call: ['button', 'press', { entity_id: E[s.act] }] });
    this._stg = {};
    // Another camera chosen meanwhile: the writes go on to this camera's entities, its rows are no longer shown
    const cam = this._camRef();
    // One after another: the station handles one command at a time
    const run = (i) => {
      if (i >= items.length || !this._hass) return;
      const it = items[i];
      if (cam.here()) {
        this._pending[it.key] = { value: it.value, at: Date.now(), was: it.key === 'act' ? this._actStamp(it.value) : undefined };
        if (it.also) this._pending[it.also] = { value: 'on', at: Date.now() };
        this._arm();
        this.render();
      }
      // HA skips a call to an unavailable entity: a dependent is sent once its controller's write made it available
      const ready = it.waits ? this._whenAvailable(it.id, PENDING_MS) : Promise.resolve(true);
      ready.then((up) => {
        if (!up) return Promise.reject(new Error(`${it.label || it.key}: not available`));
        return this._hass.callService(...it.call);
      }).then(() => {
        // A lamp with levels takes the nearest one: its brightness is confirmed by the call, not by an equal value
        const p = this._pending[it.key];
        if (it.settles && p && cam.here()) { p.ok = true; this.render(); }
      }).catch((e) => {
        if (e && e.message && cam.shown()) this._toast(e.message);
        if (!cam.here()) return;
        [it.key, it.also].forEach((pk) => {
          const p = pk && this._pending[pk];
          // A write that timed out may still apply: the row says so instead of "Not applied"
          if (p && e && e.translation_key === 'setting_unconfirmed') { p.unsure = true; p.at = Date.now() - PENDING_MS - 1; }
          else if (p) p.at = Date.now() - PENDING_MS - 1;
        });
        this.render();
      }).finally(() => run(i + 1));
    };
    items.forEach((it) => { this._pending[it.key] = { value: it.value, at: 0 }; if (it.also) this._pending[it.also] = { value: 'on', at: 0 }; });
    run(0);
    this.render();
  }

  // Resolves true once the entity's state is no longer unavailable, false after `ms`
  _whenAvailable(id, ms) {
    const up = () => { const x = this._st(id); return !!x && x.state !== 'unavailable'; };
    if (up()) return Promise.resolve(true);
    return new Promise((res) => {
      const t0 = Date.now();
      const iv = setInterval(() => {
        if (up()) { clearInterval(iv); res(true); } else if (Date.now() - t0 > ms || !this.isConnected) { clearInterval(iv); res(false); }
      }, 200);
    });
  }

  // A button's state is its last press time; a press is confirmed when it changes
  _actStamp(a) { const st = this._st(this._entities()[a]); return st ? st.state : ''; }

  // ================== RENDER ==================
  _ago(ms) {
    const s = (Date.now() - ms) / 1000;
    if (isNaN(s)) return '';
    if (s < 60) return 'now';
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} d ago`;
  }

  _name(st) {
    const n = this._config.name;
    if (typeof n === 'string' && n.trim()) return n.trim();
    if (n && typeof n === 'object' && st && typeof this._hass.formatEntityName === 'function') {
      try { const r = this._hass.formatEntityName(st, Array.isArray(n) ? n : [n]); if (r) return r; } catch (e) { /* default below */ }
    }
    const d = this._entities().device;
    return (st && st.attributes.friendly_name) || (d && (d.name_by_user || d.name)) || 'Camera';
  }

  // Option text via the integration's translations (a library-named setting's options are already text)
  _optLabel(stObj, v) {
    if (this._hass.formatEntityState && stObj) { try { const r = this._hass.formatEntityState(stObj, v); if (r) return r; } catch (e) { /* below */ } }
    return human(v);
  }

  // A settings row's name: the entity's own name without the device name
  _rowLabel(id, key, st) {
    if (ROW_LABELS[key]) return ROW_LABELS[key];
    const h = this._hass;
    if (st && typeof h.formatEntityName === 'function') {
      try { const r = h.formatEntityName(st, [{ type: 'entity' }]); if (r) return sentence(r); } catch (e) { /* below */ }
    }
    const d = this._entities().device;
    const dn = d && (d.name_by_user || d.name);
    let n = (st && st.attributes.friendly_name) || human(rowTk(key));
    if (dn && n.startsWith(`${dn} `)) n = n.slice(dn.length + 1);
    return sentence(n.charAt(0).toUpperCase() + n.slice(1));
  }

  // A row's tab: its layout section and position there; More for an entity in no section
  _group(id) {
    const x = this._entities().sec[id];
    return x ? { id: x.id, at: x.at } : { id: MORE_TAB[0], at: 0 };
  }

  // The setting a row depends on: { key, id, opt } with opt the controller's option it needs (null when unknown).
  // Sources in order: a controller's `controls`, the row's `applies_when_label` / `applies_when` (last seen).
  _dependsOn(id, key) {
    const E = this._entities();
    for (const c of E.rows) {
      const m = (this._st(c.id) || { attributes: {} }).attributes.controls;
      if (m && typeof m === 'object' && m[key] !== undefined) return { key: c.key, id: c.id, opt: String(m[key]) };
    }
    const a = APPLIES.get(id);
    const [k, v] = a ? String(a).split('=') : [];
    if (!k) return null;
    const cid = E.byKey[k];
    const cSt = this._st(cid);
    if (!cid || !cSt) return null;
    const opts = Array.isArray(cSt.attributes.options) ? cSt.attributes.options : [];
    const lbl = LABELS.get(id);
    const opt = opts.includes(v) ? v : (lbl && opts.includes(lbl) ? lbl : null);
    const ck = (E.rows.find((r) => r.id === cid) || {}).key || k;
    return { key: ck, id: cid, opt };
  }

  // A row's state shown while it is unavailable: the last known one
  _known(id, sSt) {
    if (ok(sSt)) { LAST.set(id, sSt.state); return sSt.state; }
    return sSt && sSt.state === 'unavailable' ? LAST.get(id) : undefined;
  }

  render() {
    if (!this._config || !this._hass) return;
    if (!this.content) this._build();
    this._homeDd();
    const h = this._hass;
    const E = this._entities();
    const st = this._st(E.camera);
    const stg = this._stg;
    const ctx = { ranges: {}, rows: {}, order: [] };
    const avail = !!st && st.state !== 'unavailable';
    const canLive = this._canLive(st);
    if (!avail && this._live) { this._stop('Camera unavailable'); return; }
    const L = this._live;
    const multi = this._cams.length > 1;
    const showHdr = this._show('header');
    // show_controls: false leaves the picture in the card without buttons (live, record, full screen, pan/tilt, zoom,
    // presets, live view buttons); the camera's switch, the chips and messages stay, and full screen shows the buttons
    const ctls = this._ctls();
    const recording = avail && this._recording();
    if (!recording) this._recStop = false;
    const recStop = recording && this._recStop;
    // Not off the page (a clip that ends after the card was removed): nothing would stop it there
    if (recording && !this._recT && this.isConnected) this._recT = setInterval(() => this._recTick(), 1000);
    if (!recording && this._recT) { clearInterval(this._recT); this._recT = null; }

    // ---- status ----
    const bat = num(this._st(E.battery));
    const active = DETECT.find(([k]) => { const s = this._st(E[k]); return s && s.state === 'on'; });
    const evSt = this._st(E.detection);
    const evMs = ok(evSt) ? Date.parse(evSt.state) : NaN;
    const evType = evSt && evSt.attributes.event_type;
    // A doorbell's Ring event: Ringing for RING_MS after a press, then its time while it is the newest event
    const ringSt = this._st(E.ring);
    const ringMs = ok(ringSt) ? Date.parse(ringSt.state) : NaN;
    const ringAge = Date.now() - ringMs;
    const ringing = avail && ringAge > -5000 && ringAge < RING_MS;
    clearTimeout(this._ringT);
    if (ringing) this._ringT = setTimeout(() => { if (this.isConnected) this.render(); }, RING_MS - ringAge + 50);
    let word, wcls = '';
    if (!avail) { word = 'Unavailable'; wcls = ' err'; }
    else if (L && !L.video) { word = 'Starting live view'; wcls = ' pending'; }
    else if (L) { word = L.continuous ? 'Live · continuous' : 'Live'; wcls = ' live'; }
    else if (recording) { word = 'Recording'; wcls = ' live'; }
    else if (ringing) { word = 'Ringing'; wcls = ' det'; }
    else if (active) { word = active[1]; wcls = ' det'; }
    else word = 'Idle';
    const detail = [];
    if (!L && !active && !ringing && !isNaN(ringMs) && (isNaN(evMs) || ringMs >= evMs)) detail.push(`Ring ${this._ago(ringMs)}`);
    else if (!L && !active && !ringing && evType && !isNaN(evMs)) detail.push(`${EVENT_WORD[evType] || human(evType)} ${this._ago(evMs)}`);
    const cls = !avail ? 'off' : (L || recording ? 'live' : (active || ringing ? 'det' : 'idle'));

    // ---- action (staged) ----
    const actP = this._pending.act;
    const actSt = this._settle('act', null, !!actP && this._actStamp(actP.value) !== actP.was);
    ['capture', 'refresh'].forEach((a) => { if (stg.act === a && !E[a]) delete stg.act; });

    // ---- settings rows (grouped; row order is the send order) ----
    const rows = [];
    const presetLbl = v => (v === 'camera_default' ? 'Default' : `P${parseInt(v, 10) + 1}`);
    E.rows.forEach(({ id, key }) => {
      const tk = rowTk(key);
      const sSt = this._st(id);
      if (!sSt) { delete stg[key]; return; }
      if (sSt.attributes.applies_when) APPLIES.set(id, sSt.attributes.applies_when);
      if (sSt.attributes.applies_when_label) LABELS.set(id, sSt.attributes.applies_when_label);
      const dom = id.split('.')[0];
      // A dependent applies while its controller shows (staged, else live) the option it needs; staging that
      // option makes it editable before the device reports it available
      const dep = this._dependsOn(id, tk);
      let applies = true, why = '';
      if (dep) {
        const cv = stg[dep.key] !== undefined ? String(stg[dep.key]) : (this._st(dep.id) || {}).state;
        applies = dep.opt ? cv === dep.opt : sSt.state !== 'unavailable';
        if (!applies && !dep.opt) why = 'unavailable';
      }
      const off = !avail || !applies || (sSt.state === 'unavailable' && !(dep && stg[dep.key] !== undefined));
      if (off) { delete stg[key]; delete stg[key + BRI]; }
      const label = this._rowLabel(id, key, sSt);
      const g = dep ? { id: 'dep', at: 0 } : this._group(id);
      // A variant's key and its members' (`detection_type_set__v2_1`) take the primary's icons
      const icon = ROW_ICONS[tk] || ROW_ICONS[tk.replace(/__v\d+(?=_\d+$|$)|_new$/, '')] || (this._hass.entities[id] && this._hass.entities[id].icon) || sSt.attributes.icon
        || SECTION_ICONS[g.id] || SECTION_ICON;
      const warn = RESTARTS_LIVE.test(tk) && stg[key] !== undefined && !!L;
      const base = { id: key, eid: id, label, icon, group: g, off, warn, dep: dep && dep.key, unrep: !!sSt.attributes.assumed_state && !ok(sSt) && !this._pending[key],
        sub: off ? (avail && !dep ? 'unavailable' : (avail ? why : '')) : (warn ? 'restarts live' : '') };
      // A setting the device never reports (assumed state): its value reads "not reported" until written from here
      const unrep = !!sSt.attributes.assumed_state && !ok(sSt);
      const known = this._known(id, sSt);
      if (dom === 'number') {
        const liveV = known === undefined ? NaN : parseFloat(known);
        const p = this._pending[key];
        const s = this._settle(key, liveV, p && Math.abs(p.value - liveV) < 1e-6);
        const a = sSt.attributes;
        const unit = a.unit_of_measurement || '';
        const c = { value: s.value, min: parseFloat(a.min) || 0, max: parseFloat(a.max) || 100, step: parseFloat(a.step) || 1,
          fmt: v => (isNaN(v) ? (base.unrep ? 'Not reported' : '--') : `${Math.round(v * 10) / 10}${unit ? (unit === '%' || unit === 's' ? ` ${unit}` : unit) : ''}`) };
        ctx.ranges[key] = c;
        ctx[key] = s.value;
        if (stg[key] !== undefined && Math.abs(stg[key] - s.value) < 1e-6) delete stg[key];
        const shown = stg[key] !== undefined ? stg[key] : s.value;
        rows.push({ ...base, st: s, staged: stg[key] !== undefined, value: c.fmt(shown), range: c, shown });
        ctx.rows[key] = { label, fmt: c.fmt, fmtLive: c.fmt(s.value) };
        return;
      }
      const s = this._settle(key, known, this._pending[key] && String(this._pending[key].value) === sSt.state);
      ctx[key] = s.value;
      if (stg[key] !== undefined && String(stg[key]) === String(s.value)) delete stg[key];
      const shown = stg[key] !== undefined ? stg[key] : s.value;
      if (dom === 'switch' || dom === 'light') {
        // One line: the name and a toggle (staged like every other row)
        const fmtS = v => (v === 'on' ? 'On' : (v === 'off' ? 'Off' : '--'));
        ctx.rows[key] = { label, fmt: fmtS, fmtLive: fmtS(s.value) };
        const tg = { on: shown === 'on', known: shown === 'on' || shown === 'off' };
        const modes = dom === 'light' && sSt.attributes.supported_color_modes;
        if (!Array.isArray(modes) || !modes.some(m => m !== 'onoff')) {
          delete stg[key + BRI];
          rows.push({ ...base, st: s, staged: stg[key] !== undefined, value: '', tg });
          return;
        }
        // A dimmable light: its toggle and a brightness slider in percent (no value while off or unknown); a
        // brightness is dropped when the light is set off. The slider starts at 2 %: the integration turns the lamp
        // off at 1 % or less.
        const bk = key + BRI;
        const b = parseFloat(sSt.attributes.brightness);
        const liveB = isNaN(b) ? NaN : Math.round((b * 100) / 255);
        const pb = this._pending[bk];
        const sb = this._settle(bk, liveB, !!pb && (!!pb.ok || Math.abs(pb.value - liveB) < 1e-6));
        const c = { value: sb.value, min: 2, max: 100, step: 1, light: key, fmt: v => (isNaN(v) ? (base.unrep ? 'Not reported' : (known === 'off' ? 'Off' : '--')) : `${Math.round(v)} %`) };
        ctx.ranges[bk] = c;
        ctx[bk] = sb.value;
        if (shown === 'off' || (stg[bk] !== undefined && Math.abs(stg[bk] - sb.value) < 1e-6)) delete stg[bk];
        const shownB = stg[bk] !== undefined ? stg[bk] : sb.value;
        ctx.rows[bk] = { label: `${label} brightness`, fmt: c.fmt, fmtLive: c.fmt(sb.value) };
        const st2 = [s, sb].find(x => x.status === 'failed') || [s, sb].find(x => x.status === 'unsure') || [s, sb].find(x => x.status) || s;
        rows.push({ ...base, st: st2, staged: stg[key] !== undefined || stg[bk] !== undefined, value: c.fmt(shownB), range: c, rk: bk,
          rStaged: stg[bk] !== undefined, shown: shownB, lt: tg });
        return;
      }
      let opts, lbl;
      {
        opts = (Array.isArray(sSt.attributes.options) ? sSt.attributes.options : []).filter(v => !/^undocumented/.test(v) || v === s.value);
        lbl = v => (PRESET_KEYS.includes(tk) ? presetLbl(v) : this._optLabel(sSt, v));
      }
      const fmt = v => (v === undefined ? (unrep ? 'Not reported' : 'Unknown') : lbl(String(v)));
      const short = v => (PRESET_KEYS.includes(tk) ? presetLbl(v) : (OPT_SHORT[v] || lbl(v)));
      const r = { ...base, st: s, staged: stg[key] !== undefined };
      ctx.rows[key] = { label, fmt, fmtLive: fmt(s.value) };
      const numeric = dom === 'select' && !PRESET_KEYS.includes(tk) && opts.length > 2 && opts.every(v => /^-?\d+(\.\d+)?$/.test(v));
      if (numeric) {
        // Numbered choices (a sensitivity 1-7) as a stepped slider over the options in numeric order
        const o = [...opts].sort((x, y) => parseFloat(x) - parseFloat(y));
        const c = { opts: o, value: o.indexOf(String(s.value)), min: 0, max: o.length - 1, step: 1, fmt: i => (o[i] === undefined ? (base.unrep ? 'Not reported' : '--') : lbl(o[i])) };
        if (c.value < 0) c.value = NaN;
        ctx.ranges[key] = c;
        const si = o.indexOf(String(shown));
        rows.push({ ...r, value: fmt(shown), range: c, shown: si < 0 ? NaN : si });
      } else if (opts.length <= SEG_MAX && opts.every(v => short(v).length <= SEG_CHARS)) {
        rows.push({ ...r, value: shown === undefined ? (unrep ? 'Not reported' : '--') : short(String(shown)), segLong: opts.some(v => short(v).length > 8), segIcons: opts.every(v => !!OPT_ICONS[v]),
          seg: opts.map(v => ({ v, l: short(v), full: lbl(v), i: OPT_ICONS[v], on: String(shown) === v })) });
      } else {
        rows.push({ ...r, value: '', dd: { shown: fmt(shown), open: this._dd === key && !off,
          opts: opts.map(v => ({ v, l: lbl(v), on: String(shown) === v, live: String(s.value) === v })) } });
      }
    });
    // Within a tab the two-line rows come first and the one-line toggles after, so rows side by side match in height.
    // Dependents follow their controller (the send order too); a section in the layout's order, More by name. Tabs in
    // the configured order; a hidden tab's rows (and their dependents) are left out, so nothing in them is staged or
    // sent. Until the first layout arrives no row is placed (the tab strip waits for it).
    const lay = E.layout;
    const secs = lay && lay.secs;
    const gOrder = secs ? shownTabs(this._config, secs) : [];
    const gi = id => gOrder.indexOf(id);
    const deps = {};
    rows.filter(r => r.dep).forEach((r) => { (deps[r.dep] = deps[r.dep] || []).push(r); });
    const ctlKeys = new Set(rows.map(r => r.id));
    Object.keys(deps).forEach((k) => {
      if (!ctlKeys.has(k)) { deps[k].forEach((r) => { r.dep = null; r.group = this._group(r.eid); }); delete deps[k]; return; }
      deps[k].sort((a, b) => !!a.tg - !!b.tg || DEP_ORDER.indexOf(rowTk(a.id)) - DEP_ORDER.indexOf(rowTk(b.id)) || a.label.localeCompare(b.label));
    });
    const top = rows.filter(r => !r.dep && gOrder.includes(r.group.id));
    top.sort((a, b) => gi(a.group.id) - gi(b.group.id)
      || !!a.tg - !!b.tg || (a.group.id === MORE_TAB[0] ? a.label.localeCompare(b.label) : (a.group.at - b.group.at || a.label.localeCompare(b.label))));
    rows.length = 0;
    top.forEach((r) => {
      if (deps[r.id]) {
        r.deps = deps[r.id];
        const d = this._dependsOn(r.deps[0].eid, rowTk(r.deps[0].id));
        r.depOpt = d && d.opt ? (OPT_SHORT[d.opt] || this._optLabel(this._st(d.id), d.opt)) : '';
        r.depOn = !r.deps.every(x => x.off);
        // Shown while the controller (staged, else live) is at the option they need; with that option unknown,
        // while any of them applies
        const cv = d && (this._stg[d.key] !== undefined ? String(this._stg[d.key]) : (this._st(d.id) || {}).state);
        r.depShown = d && d.opt ? cv === d.opt : r.depOn;
      }
      rows.push(r, ...(deps[r.id] || []));
    });
    rows.forEach((r) => { ctx.order.push(r.id); if (r.rk) ctx.order.push(r.rk); });
    const nMore = top.filter(r => r.group.id === MORE_TAB[0]).length;
    // Settings tabs: the shown groups that have rows, in order; the open one stays while it has rows
    const tabs = [...new Set(top.map(r => r.group.id))];
    // Until the user picks a tab the first one is shown (rows found later through the registry may add earlier tabs)
    if (!this._tabPicked || !tabs.includes(this._tab)) this._tab = tabs[0];
    if (this._dd && (this._dd === CAM_DD ? !multi : !rows.some(r => r.dd && r.dd.open))) { this._dd = null; this._watchOutside(!!this._menuOpen); }

    // ---- presets (go to: immediate) ----
    const presetIdx = this._presetIdx(E);
    // A camera that stores presets: its preset entities, or the Save current view / Refresh presets buttons
    const hasPresets = presetIdx.length > 0 || E.presetAll.length > 0 || !!E.saveView || !!E.refreshPresets;
    const zoomSt = this._st(E.zoom);
    const zoom = num(zoomSt);
    const zMin = zoomSt ? parseFloat(zoomSt.attributes.min) || 1 : 1;
    const zMax = zoomSt ? parseFloat(zoomSt.attributes.max) || 12 : 12;
    const defIdx = ok(this._st(E.defaultPreset)) ? parseInt(this._st(E.defaultPreset).state, 10) : NaN;
    this._ctx = ctx;

    // ---- header ----
    const nStaged = Object.keys(stg).length;
    const name = this._name(st);
    const shownWord = stg.act ? `→ ${ACTIONS[stg.act].label}` : (actSt.status === 'pending' ? `${ACTIONS[actSt.value].label} · sending`
      : (actSt.status === 'failed' ? 'Not applied' : word));
    const wordCls = stg.act ? ' staged' : (actSt.status === 'pending' ? ' pending' : (actSt.status === 'failed' ? ' err' : wcls));
    const badge = L || recording ? ['live', 'mdi:record'] : (ringing ? ['det', 'mdi:bell-ring'] : (active ? ['det', active[2]] : null));
    // Several cameras: the name opens the camera list (on the picture when the header is hidden)
    const camOpen = multi && this._dd === CAM_DD;
    const camLbl = escapeHtml(`Camera: ${name}, choose one of ${this._cams.length}`);
    const camBtn = cls2 => `<button type="button" class="${cls2}" data-dd="${CAM_DD}" data-focus="dd-${CAM_DD}" aria-haspopup="listbox" aria-expanded="${camOpen}" aria-label="${camLbl}">`;
    // In full screen only the picture shows: the chip there is the list's one button
    const nameHtml = multi && !this._isFull() ? `${camBtn('name camsel')}<span>${escapeHtml(name)}</span><ha-icon icon="${camOpen ? 'mdi:menu-up' : 'mdi:menu-down'}"></ha-icon></button>`
      : `<div class="name">${escapeHtml(name)}</div>`;
    const actsHtml = `<div class="acts${nStaged ? '' : ' off" inert aria-hidden="true'}">
              <button class="btn icon" type="button" data-act="cancel" data-focus="act-cancel" aria-label="Cancel the changes"><ha-icon icon="mdi:close"></ha-icon></button>
              <button class="btn primary${nStaged && this._restartWarn() ? ' warn' : ''}" type="button" data-act="set" data-focus="act-set" aria-label="Set: ${escapeHtml(nStaged ? this._hint() : '')}">Set<span class="cnt${nStaged > 1 ? '' : ' none'}" aria-hidden="true">${nStaged > 1 ? nStaged : 0}</span></button>
            </div>`;
    const liveMenu = !avail || !canLive ? [] : (L
      ? [['live', 'pin', L.continuous ? `Stop after ${mmss(this._liveSeconds())}` : 'Keep live (continuous)', L.continuous ? 'mdi:timer-outline' : 'mdi:all-inclusive'],
        ['live', 'full', 'Full screen', 'mdi:fullscreen'], ['live', 'stop', 'Stop live view', 'mdi:stop']]
      : [['live', 'timed', `Live view · ${mmss(this._liveSeconds())}`, 'mdi:play'], ['live', 'continuous', 'Live view · continuous', 'mdi:all-inclusive']]);
    // Record a clip (live or idle: the action opens the stream itself); while one is recorded the same item stops it
    if (avail && canLive) liveMenu.push(['live', 'rec', recording ? 'Stop recording' : 'Record a clip', recording ? 'mdi:stop-circle-outline' : 'mdi:record-rec', recStop]);
    const actMenu = ['capture', 'refresh'].filter(a => E[a] && avail).map(a => ['action', a, ACTIONS[a].label, ACTIONS[a].icon]);
    const items = [...liveMenu, ...actMenu];
    const menu = this._menuOpen ? `
          <div class="menu" role="menu" aria-label="Camera actions">
            ${items.map(([k, v, l, i, off], n) => `<button type="button" role="menuitem" class="mi${k === 'action' && stg.act === v ? ' sel' : ''}${k === 'action' && n === liveMenu.length && n ? ' sep' : ''}" data-${k}="${v}" data-focus="mi-${n}"${off ? ' disabled' : ''}>
              <ha-icon icon="${i}"></ha-icon><span>${escapeHtml(l)}</span>${k === 'action' && stg.act === v ? '<ha-icon class="chk" icon="mdi:check"></ha-icon>' : ''}</button>`).join('')}
          </div>` : '';
    const btnLabel = `${word}${detail.length ? ` · ${detail.join(' · ')}` : ''}; actions`;
    const hdr = !showHdr ? '' : `
        <div class="hdr${nStaged ? ' staging' : ''}">
          <div class="tline">
            <div class="title">
              <div class="bwrap">
                <button type="button" class="mbtn st-${cls}${stg.act ? ' staged' : ''}${actSt.status === 'failed' ? ' failed' : ''}" data-menu data-focus="menu"
                  aria-haspopup="menu" aria-expanded="${!!this._menuOpen}" aria-label="${escapeHtml(btnLabel)}"><ha-icon icon="${avail ? 'mdi:cctv' : 'mdi:cctv-off'}"></ha-icon>${badge ? `<i class="badge ${badge[0]}"><ha-icon icon="${badge[1]}"></ha-icon></i>` : ''}</button>
                ${menu}
              </div>
              <div class="htext">
                ${nameHtml}
                <div class="hsub"><span class="g"><span class="st${wordCls}">${escapeHtml(shownWord)}</span></span>${detail.map(d => `<span class="g"><i class="sep">·</i><span>${escapeHtml(d)}</span></span>`).join('')}</div>
              </div>
            </div>
            ${actsHtml}
          </div>
        </div>`;

    // ---- picture overlay ----
    const camId = E.camera;
    const still = this._image('still', this._picUrl(st, true), (w, ht) => this._noteRatio(camId, w, ht));
    const srcKind = st && st.attributes.image_source;
    const stillMs = st && st.attributes.triggered_at ? Date.parse(st.attributes.triggered_at) : NaN;
    const chip = (pos, c2, inner, label, info) => `<${info ? `button type="button" data-info="${escapeHtml(info)}"` : 'span'} class="chip ${pos}${c2 ? ` ${c2}` : ''}" aria-label="${escapeHtml(label)}">${inner}</${info ? 'button' : 'span'}>`;
    const batCls = isNaN(bat) ? '' : (bat >= 70 ? 'hi' : (bat >= 30 ? 'mid' : 'lo'));
    const chgSt = this._st(E.charging), solSt = this._st(E.solarCharging);
    const charging = chgSt ? chgSt.state === 'on' : (solSt ? solSt.state === 'on' : false);
    const solar = solSt ? solSt.state === 'on' : !!(chgSt && chgSt.state === 'on' && chgSt.attributes.solar_charging);
    const b10 = Math.max(10, Math.round(bat / 10) * 10);
    const batIcon = isNaN(bat) ? 'mdi:battery-unknown' : (charging ? (bat >= 95 ? 'mdi:battery-charging-100' : `mdi:battery-charging-${b10}`)
      : (bat >= 95 ? 'mdi:battery' : `mdi:battery-${b10}`));
    const batText = `Battery ${isNaN(bat) ? 'unknown' : `${Math.round(bat)} %`}${charging ? (solar ? ', charging from solar' : ', charging') : ''}`;
    const tr = E.battery ? chip('tr', batCls, `<ha-icon icon="${batIcon}"></ha-icon><span>${isNaN(bat) ? '--' : `${Math.round(bat)} %`}</span>${solar ? '<ha-icon class="sun" icon="mdi:solar-power-variant"></ha-icon>' : ''}`, batText, E.battery) : '';
    // A history picture shown in place of the still: its own chip with a close button, no live or pan/tilt controls
    const hItems = (this._hist && this._hist.items) || [];
    const sItems = (this._srec && this._srec.items) || [];
    // The played row stays shown while a refresh lists without it (a row from Show more, another day)
    const pItem = this._rplay && this._rplay.id === this._view ? this._rplay.item : null;
    const vItem = this._view && !L ? (hItems.find(x => x.id === this._view) || sItems.find(x => x.id === this._view) || pItem) : null;
    if (this._view && !vItem && ((this._hist && this._hist.items) || String(this._view).startsWith('rec:'))) this._view = null;
    // A station play lasts as long as its recording is the item shown: closed, another item, live view or another
    // camera ends it
    if (this._rplay && (!vItem || vItem.id !== this._rplay.id)) this._endPlay();
    const P = this._rplay;
    // The play's player shows from its URL on, also in the end state (seeking back stays possible)
    const pOn = !!P && !!this._rplayer;
    const vId = vItem && !P ? (vItem.station ? vItem.mcid : vItem.id) : null;
    const vUrl = vId ? this._histUrl(vId) : null;
    const vPic = vItem ? (vItem.video ? { src: vUrl } : this._image('view', vUrl)) : null;
    // Nothing to show for the opened item: no file, one that does not resolve, or a picture that does not load
    const vLost = !!vItem && !P && (vUrl ? !!vPic.err : !vId || this._histLost(vId));
    this._dzImg = !!vItem && !vItem.video;
    const vPoster = vItem && vItem.video ? (vItem.thumb || (vItem.posterId ? this._histUrl(vItem.posterId) : null)) : null;
    let tl = '';
    if (vItem) {
      const lb = this._histLabel(vItem);
      tl = `<span class="chip tl hchip${pOn ? ' hm2' : ''}"><ha-icon icon="${P ? 'mdi:harddisk' : lb.icon}"></ha-icon><span>${escapeHtml(`${P ? 'Recording' : lb.kind} · ${lb.when}`)}</span></span>
            ${pOn ? `<button type="button" class="hx hm" data-rmute data-focus="rmute" aria-pressed="${!P.muted}" aria-label="${P.muted ? 'Unmute' : 'Mute'}"><ha-icon icon="${P.muted ? 'mdi:volume-off' : 'mdi:volume-high'}"></ha-icon></button>` : ''}
            <button type="button" class="hx" data-histclose data-focus="hist-close" aria-label="${P ? 'Stop the recording and go back to the current still' : 'Back to the current still'}"><ha-icon icon="mdi:close"></ha-icon></button>`;
    // While the controls are faded only the chip's red dot shows
    } else if (L && L.video) tl = `<span class="chip tl rec live" role="img" aria-label="${L.continuous ? 'Live, continuous' : 'Live'}"><i class="dot"></i><span>LIVE</span><span class="tv" data-tick></span></span>`;
    // The integration keeps no still until a detection or New still; it never wakes the camera for one
    else if (!L && avail && still.err) tl = chip('tl', '', '<ha-icon icon="mdi:image-off-outline"></ha-icon><span>No still yet</span>', 'No still yet');
    // show_event: false drops the still's own chip (Event · 5 min ago, Snapshot) only
    else if (!L && avail && still.src && this._show('event')) {
      const t = srcKind === 'live' ? 'Snapshot' : `Event${isNaN(stillMs) ? '' : ` · ${this._ago(stillMs)}`}`;
      tl = chip('tl', '', `<ha-icon icon="${srcKind === 'live' ? 'mdi:camera-iris' : 'mdi:motion-sensor'}"></ha-icon><span>${escapeHtml(t)}</span>`, `Still: ${t}`);
    }
    // The camera's name on the picture when the header is hidden or the picture is in full screen (the header is not
    // shown there): the camera list for several cameras, the name alone for one; after the status chip, so the live
    // dot keeps the top left
    const nameOn = !showHdr || this._isFull();
    const camChip = !nameOn ? ''
      : multi ? `${camBtn('chip camchip')}<ha-icon icon="mdi:cctv"></ha-icon><span>${escapeHtml(name)}</span><ha-icon icon="${camOpen ? 'mdi:menu-up' : 'mdi:menu-down'}"></ha-icon></button>`
        : `<span class="chip camchip one"><ha-icon icon="mdi:cctv"></ha-icon><span>${escapeHtml(name)}</span></span>`;
    // Full screen and its exit: one button at the top right, in the card and in either full screen. In full screen it
    // never fades (the live bar goes with the live view, and a tablet or phone has no Esc).
    const full = this._isFull();
    const fullBtn = (vItem || !ctls) && !full ? '' : `<button type="button" class="wfx" data-live="full" data-focus="live-full" aria-label="${full ? 'Exit full screen' : 'Full screen'}"><ha-icon icon="${full ? 'mdi:fullscreen-exit' : 'mdi:fullscreen'}"></ha-icon></button>`;
    // The camera's switch on the still, also while the camera is unavailable (switched off, for one) and with
    // show_controls: false (camera_switch asks for it)
    const pwId = !L && !vItem ? this._camSwitch() : null;
    const pwSt = this._st(pwId), pwOk = !!pwSt && ['on', 'off'].includes(pwSt.state);
    const pwNm = pwId ? (pwSt && pwSt.attributes.friendly_name) || pwId : '';
    const pwVerb = pwOk && pwSt.state === 'on' ? 'Turn off' : 'Turn on';
    const pwArm = pwOk && !!this._lact && this._lact.id === pwId && this._lact.service === liveAction(pwSt).service && Date.now() < this._lact.until;
    const pwLbl = !pwOk ? `${pwNm}: unavailable` : (pwArm ? `Press again to ${pwVerb.toLowerCase()} ${pwNm}` : `${pwVerb} ${pwNm}`);
    const pwBtn = !pwId ? '' : `<button type="button" class="wfx pwb${pwArm ? ' arm' : ''}" data-lact="${escapeHtml(pwId)}" data-focus="lact-${escapeHtml(pwId)}" aria-label="${escapeHtml(pwLbl)}"${pwOk ? '' : ' disabled'}><ha-icon icon="${pwOk && pwSt.state === 'on' ? 'mdi:cctv' : 'mdi:cctv-off'}"></ha-icon>${pwOk ? '' : '<ha-icon class="warn" icon="mdi:alert-circle"></ha-icon>'}</button>`;
    // Recording a clip: its own chip with the seconds so far; it stays while the live controls are faded
    const recChip = recording && !vItem ? chip('', 'rec recc', `<i class="dot"></i><span class="rw">REC</span><span class="tv" data-rect>${this._recSeconds()} s</span>`, 'Recording a clip') : '';
    // A station play: starting, playing (HA's player in the slot under the overlay), ended with Play again
    const pWhat = vItem && P ? `${this._histLabel(vItem).kind}, ${this._histLabel(vItem).when}` : '';
    const pCentre = !P ? '' : (P.end
      ? `<div class="ctr"><button type="button" class="play" data-ragain data-focus="ragain" aria-label="${escapeHtml(`Play again: ${pWhat}`)}"><ha-icon icon="mdi:play"></ha-icon></button>
            <span class="plbl rend" role="status">${escapeHtml(P.err || 'End of recording')}</span></div>`
      : (P.url ? '' : '<div class="ctr wake" role="status"><i class="spin"></i><span class="wt">Starting the recording…</span></div>'));
    const centre = vItem ? (P ? pCentre : (vLost ? '<div class="ctr off" role="status"><ha-icon icon="mdi:image-off-outline"></ha-icon><span>Unavailable</span></div>'
      : (vPic && vPic.src ? '' : '<div class="ctr wake" role="status"><i class="spin"></i></div>'))) : !avail
      ? '<div class="ctr off"><ha-icon icon="mdi:cctv-off"></ha-icon><span>Unavailable</span></div>'
      : (!L && !canLive ? '<div class="ctr off"><ha-icon icon="mdi:video-off-outline"></ha-icon><span>No live view for this model</span></div>'
        : !L ? (!ctls ? '' : `<div class="ctr">
            <button type="button" class="play" data-live="timed" data-focus="play" aria-label="Start live view for ${mmss(this._liveSeconds())}"><ha-icon icon="mdi:play"></ha-icon></button>
            <button type="button" class="pin0" data-live="continuous" data-focus="pin0" aria-label="Start live view, continuous"><ha-icon icon="mdi:all-inclusive"></ha-icon></button>
            <span class="plbl" aria-hidden="true">Live · ${mmss(this._liveSeconds())}</span>
          </div>`)
        : (!L.video ? '<div class="ctr wake" role="status"><i class="spin"></i><span class="wt">Waking camera…</span><span class="ws" data-wake></span></div>' : ''));
    const aimOK = avail && !!L && L.video;
    // A camera without pan/tilt steps can still turn to the presets it has set (a T8423)
    const canPre = ctls && aimOK && (E.hasPan ? hasPresets : presetIdx.length > 0);
    if (!canPre) this._preOpen = false;
    if (!this._preOpen || !presetIdx.includes(this._pconfirm)) this._pconfirm = null;
    const sv = this._psave;
    const nSet = presetIdx.length;
    const pFull = nSet >= PRESET_SLOTS || this._pfull === nSet;
    // The configured live view buttons (a door lock for a doorbell), after the view's own
    if (this._lact && Date.now() >= this._lact.until) this._lact = null;
    const lacts = [].concat(this._config.live_buttons || []).filter(id => typeof id === 'string' && LACT_DOMAINS.includes(id.split('.')[0])).map((id) => {
      const bs = this._st(id), a = bs && liveAction(bs);
      if (!a) return '';
      // armed: its second press would send the action shown now
      const la = this._lact, armed = !!la && la.id === id && !!a.service && la.domain === a.domain && la.service === a.service;
      const nm = bs.attributes.friendly_name || id;
      // icon: a lock's state icon when it offers nothing, else the registry's, the entity's own (a script's), the domain's
      const reg = this._hass.entities && this._hass.entities[id];
      const lbl = !a.service ? `${nm}: ${a.verb}` : (armed ? `Press again to ${a.verb.toLowerCase()} ${nm}` : `${a.verb} ${nm}`);
      return `<button type="button" class="lb lact${armed ? ' arm' : ''}" data-lact="${escapeHtml(id)}" data-focus="lact-${escapeHtml(id)}" aria-label="${escapeHtml(lbl)}"${bs.state === 'unavailable' || !a.service ? ' disabled' : ''}><ha-icon icon="${escapeHtml((!a.service && a.icon) || (reg && reg.icon) || bs.attributes.icon || a.icon)}"></ha-icon></button>`;
    }).join('');
    const talkState = L?.talkback?.state, talkPerm = L?.talkback?.permission;
    // Hold-to-talk asks for the microphone with a tap first, and says how to allow it once blocked
    const talkAsk = L?.talkMode === 'half' && talkPerm === 'prompt' && talkState === 'idle';
    const talkDenied = L?.talkMode === 'half' && talkPerm === 'denied' && talkState === 'idle';
    const talkHold = L?.talkMode === 'half' && !talkAsk;
    // A blocker disables the full-duplex toggle; the eufy app's hold button does not check it, so it is a hint there
    const talkHint = !!L?.talkBlocked && talkState === 'idle';
    // Connecting can take half a minute over WebRTC: the button says that nothing is heard yet
    const talkWait = talkState === 'connecting';
    const talkOff = (talkHint && !talkHold) || talkDenied || (talkAsk && L.talkback.allowing);
    const talkLabel = talkDenied ? "Allow microphone access to talk: turn it on in the browser's site settings"
      : talkAsk ? (L.talkback.allowing ? "Answer the browser's microphone prompt" : 'Allow microphone to talk')
      : talkHint ? `${talkHold ? 'Hold to talk' : 'Talk'}: ${TALK_BLOCKED[L.talkBlocked] || 'not available now'}`
      : talkWait ? (talkHold ? 'Connecting Talk: keep holding' : 'Connecting Talk: press to cancel')
      : (talkHold ? (talkState === 'idle' ? 'Hold to talk' : 'Release to stop talking')
        : (talkState === 'talking' ? 'Stop talking' : 'Talk'));
    const bar = L && ctls ? `<div class="lbar${talkState && talkState !== 'idle' ? ' talking' : ''}" role="group" aria-label="Live view">
            <button type="button" class="lb" data-live="stop" data-focus="live-stop" aria-label="Stop live view"><ha-icon icon="mdi:stop"></ha-icon></button>
            <button type="button" class="lb${L.continuous ? ' on' : ''}" data-live="pin" data-focus="live-pin" aria-pressed="${L.continuous}" aria-label="Continuous live view"><ha-icon icon="mdi:all-inclusive"></ha-icon></button>
            <button type="button" class="lb rec${recording ? ' on' : ''}" data-live="rec" data-focus="live-rec" aria-label="${recording ? 'Stop recording' : 'Record a clip'}"${recStop ? ' disabled' : ''}><ha-icon icon="${recording ? 'mdi:stop' : 'mdi:record-rec'}"></ha-icon></button>
            ${L.video ? `<button type="button" class="lb" data-live="mute" data-focus="live-mute" aria-pressed="${!L.muted}" aria-label="${L.muted ? 'Unmute' : 'Mute'}"><ha-icon icon="${L.muted ? 'mdi:volume-off' : 'mdi:volume-high'}"></ha-icon></button>` : ''}
            ${L.video && talkState ? `<button type="button" class="lb talk${talkHold ? ' hold' : ''}${talkState !== 'idle' ? ' on' : ''}" data-live="talk" data-focus="live-talk" aria-label="${talkLabel}" title="${talkLabel}" aria-pressed="${talkState === 'talking'}"${talkOff ? ' disabled' : ''}>${talkWait ? '<i class="spin" aria-hidden="true"></i>' : `<ha-icon icon="${talkOff && !talkAsk ? 'mdi:microphone-off' : 'mdi:microphone'}"></ha-icon>`}</button>` : ''}
            ${canPre ? `<button type="button" class="lb${this._preOpen ? ' on' : ''}" data-live="presets" data-focus="live-presets" aria-expanded="${!!this._preOpen}" aria-label="Presets"><ha-icon icon="mdi:crosshairs-gps"></ha-icon></button>` : ''}
            ${lacts ? `<i class="lsep" aria-hidden="true"></i>${lacts}` : ''}
          </div>` : '';
    // Presets over the live picture, above the bar: the camera turns there at once (the move lane)
    // The last tile saves the current view into the lowest free slot; a held tile (or its context-menu key) asks
    // to replace that preset with the current view, in place of the row
    const saveTile = () => {
      const busy = !!sv && sv.slot === null;
      const lbl = pFull ? `Save the current view as a preset: all ${PRESET_SLOTS} preset slots are in use; delete one first`
        : (busy ? 'Saving the current view as a preset' : (sv ? 'Save the current view as a preset: wait for the save running'
          : (this._moves.length ? 'Save the current view as a preset: wait until the camera has turned' : 'Save the current view as a preset')));
      // Not available while a save or a move runs: aria-disabled, so keyboard focus stays on the tile
      return `<button type="button" class="lp add${busy ? ' busy' : ''}" data-psave data-focus="lp-save" aria-label="${escapeHtml(lbl)}"${busy ? ' aria-busy="true"' : ''}${pFull ? ' disabled' : (sv || this._moves.length ? ' aria-disabled="true"' : '')}>
              ${busy ? '<i class="spin" aria-hidden="true"></i>' : `<ha-icon icon="${pFull ? 'mdi:cancel' : 'mdi:plus'}"></ha-icon>`}<span class="pl">${busy ? 'Saving…' : (pFull ? 'Slots full' : 'Save view')}</span>
            </button>`;
    };
    const asking = this._pconfirm !== null && this._pconfirm !== undefined;
    const lpre = !canPre || !this._preOpen ? '' : (asking
      ? `<div class="lpre ask" role="group" aria-label="${escapeHtml(`Replace preset P${this._pconfirm + 1} with the current view?`)}">
            <button type="button" class="lpb pri" data-preplace="yes" data-focus="lpc-yes" aria-label="${escapeHtml(`Replace preset P${this._pconfirm + 1} with the current view`)}"><ha-icon icon="mdi:content-save-outline"></ha-icon><span>Replace P${this._pconfirm + 1}</span></button>
            <button type="button" class="lpb" data-preplace="no" data-focus="lpc-no" aria-label="Keep the preset"><ha-icon icon="mdi:close"></ha-icon></button>
          </div>`
      : `<div class="lpre" role="group" aria-label="Go to preset">${presetIdx.map((i) => {
      const imSt = this._st(E.presetImages[i]);
      const src = this._image(`preset-${i}`, ok(imSt) ? this._tileUrl(imSt) : null).src;
      const m = this._moveState(`goto-${i}`);
      const at = this._atPreset === i && !this._moves.length;
      const saving = !!sv && sv.slot === i;
      return `<button type="button" class="lp${src ? ' pic' : ''}${m.run || saving ? ' busy' : ''}${at ? ' at' : ''}" data-goto="${i}" data-focus="lp-${i}" aria-pressed="${at}" aria-label="Go to preset ${i + 1}${i === defIdx ? ' (default)' : ''}${saving ? ', saving the current view' : (E.saveView ? '; hold to replace it with the current view' : '')}"${saving ? ' aria-busy="true"' : ''}${sv ? ' aria-disabled="true"' : ''}>
              ${src ? `<img src="${escapeHtml(src)}" alt="" draggable="false">` : '<ha-icon icon="mdi:crosshairs-gps"></ha-icon>'}
              <span class="pn">P${i + 1}${i === defIdx ? ' <ha-icon icon="mdi:home-outline"></ha-icon>' : ''}</span>
            </button>`;
    }).join('')}${E.saveView ? saveTile() : ''}</div>`);
    // Pan/tilt, go-to and zoom are drawn only while the live picture shows: without it a move has no visible effect
    // (the still stays) and the camera turns back to its default preset once idle. A running save holds the pad.
    const aim = avail && !!L && L.video && !sv;
    const noAim = aim ? '' : ' (saving the view)';
    const mv = (key) => {
      const s = this._moveState(key);
      return { cls: s.run ? ' busy' : '', q: s.n ? `<i class="qn" aria-hidden="true">${s.n}</i>` : '', lbl: s.n ? `, ${s.n} more waiting` : '' };
    };
    const pbtn = (d, icon, label) => { const m = mv(`pt-${d}`); return `<button type="button" class="pb ${d}${m.cls}" data-pt="${d}" data-focus="pt-${d}" aria-label="${label}${m.lbl}${noAim}"${!aim || !E[{ left: 'panLeft', right: 'panRight', up: 'tiltUp', down: 'tiltDown' }[d]] ? ' disabled' : ''}><ha-icon icon="${icon}"></ha-icon>${m.q}</button>`; };
    const pad = E.hasPan ? `<div class="ptz${aim ? '' : ' off'}" role="group" aria-label="Pan and tilt${noAim}">
            ${pbtn('up', 'mdi:chevron-up', 'Tilt up')}${pbtn('left', 'mdi:chevron-left', 'Pan left')}${pbtn('right', 'mdi:chevron-right', 'Pan right')}${pbtn('down', 'mdi:chevron-down', 'Tilt down')}
            ${!isNaN(defIdx) ? `<button type="button" class="pb hbtn${mv(`goto-${defIdx}`).cls}" data-goto="${defIdx}" data-focus="pt-home" aria-label="Go to the default preset${noAim}"${!aim ? ' disabled' : ''}><ha-icon icon="mdi:home-outline"></ha-icon></button>` : '<i class="hub"></i>'}
          </div>` : '';
    // Zoom: magnifier + / − in whole steps, the value between them, and "↺ 1×" under them while zoomed. The value
    // shows the target at once; the camera follows within ~1 s. Drawn with the pad, while the live picture shows.
    // Both buttons disabled while the zoom number is unavailable: the camera takes no zoom now (dual view, for one).
    const zOff = !zoomSt || zoomSt.state === 'unavailable';
    const zShown = this._zoomTarget !== undefined ? this._zoomTarget : zoom;
    const zBusy = Object.keys(this._busy).some(k => k.startsWith('zoom'));
    const zpill = E.zoom ? `<div class="zp${zShown > zMin ? ' zoomed' : ''}" role="group" aria-label="${zOff ? 'Zoom unavailable' : `Zoom ${fmtZoom(zShown)}`}">
            <button type="button" class="zb${this._busy['zoom-in'] ? ' busy' : ''}" data-zoom="in" data-focus="zoom-in" aria-label="Zoom in"${zOff || zShown >= zMax ? ' disabled' : ''}><ha-icon icon="mdi:magnify-plus-outline"></ha-icon></button>
            <span class="zv${zBusy ? ' pend' : ''}" aria-live="polite">${escapeHtml(fmtZoom(zShown))}</span>
            <button type="button" class="zb${this._busy['zoom-out'] ? ' busy' : ''}" data-zoom="out" data-focus="zoom-out" aria-label="Zoom out"${zOff || zShown <= zMin ? ' disabled' : ''}><ha-icon icon="mdi:magnify-minus-outline"></ha-icon></button>
            ${zShown > zMin ? `<button type="button" class="zr${this._busy['zoom-reset'] ? ' busy' : ''}" data-zoom="reset" data-focus="zoom-reset" aria-label="Reset zoom to ${fmtZoom(zMin)}"><ha-icon icon="mdi:restore"></ha-icon><span>${escapeHtml(fmtZoom(zMin))}</span></button>` : ''}
          </div>` : '';
    // The message takes the chip line for TOAST_MS: one line, the chips step aside
    const toast = this._toastText ? `<div class="toast${this._toastOk ? ' ok' : ''}" role="status" aria-label="${escapeHtml(this._toastText)}"><ha-icon icon="${this._toastIcon || (this._toastOk ? 'mdi:check-circle-outline' : 'mdi:alert-circle-outline')}"></ha-icon><span>${escapeHtml(this._toastText)}</span></div>` : '';
    const over = `
        <div class="still${(L && L.video) || pOn ? ' gone' : ''}${L && !L.video ? ' dim' : ''}">${still.src ? `<img class="stillimg" src="${escapeHtml(still.src)}" alt="" draggable="false">` : ''}</div>
        ${vItem && P ? (pOn ? '' : `<div class="still hview">${vItem.thumb && !THUMB_BAD.has(vItem.thumb) ? `<img class="stillimg hvid" src="${escapeHtml(vItem.thumb)}" alt="" draggable="false">` : ''}</div>`)
    : vItem ? `<div class="still hview">${vPic && vPic.src ? (vItem.video
    ? `<video class="stillimg hvid" src="${escapeHtml(vPic.src)}"${vPoster ? ` poster="${escapeHtml(vPoster)}"` : ''} controls autoplay muted playsinline preload="metadata" aria-label="${escapeHtml(`${this._histLabel(vItem).kind} video, ${this._histLabel(vItem).when}`)}"></video>`
    : `<img class="stillimg" src="${escapeHtml(vPic.src)}" alt="" draggable="false">`) : ''}</div>` : ''}
        <div class="ovl${L ? ' live' : ''}${aimOK ? ' aim' : ''}${vItem && vItem.video ? ' hvo' : ''}">
          ${toast ? '' : (vItem ? tl : `<div class="crow">${tl}${camChip}${recChip}${tr}</div>`)}${fullBtn}${centre}${vItem ? '' : bar + lpre}
          ${ctls && !vItem && aimOK && (pad || zpill) ? `<div class="ptzw">${zpill}${pad}</div>` : ''}
          ${pwBtn}${toast}
        </div>`;

    // ---- section tabs and sections ----
    // Before the first layout: Settings shows while the device has candidate rows, opened as a placeholder that keeps
    // the tab strip's place (loading, or failed with Retry)
    const setWait = !secs && E.rows.length > 0;
    const showHist = this._show('history');
    const hasSet = this._show('settings') && (rows.length > 0 || setWait);
    const setOpen = this._open === 'settings' && hasSet;
    const histOpen = showHist && this._open === 'history';
    // A tab marks staged changes (dot) and failed writes (red) of rows it hides
    const tabOf = r => (r.dep ? (rows.find(x => x.id === r.dep) || r).group.id : r.group.id);
    const tabMark = id => (rows.some(r => tabOf(r) === id && r.st.status === 'failed') ? 'err'
      : (rows.some(r => tabOf(r) === id && (r.staged || r.st.status === 'pending')) ? 'stg' : ''));
    // A section tab (the first tab level); a closed Settings carries the dot (staged or sending) or red
    const secBtn = ([id, label, icon], open, m) => `<button class="sec${open ? ' on' : ''}${m ? ` ${m}` : ''}" type="button" data-more="${id}" data-focus="more-${id}" aria-expanded="${open}"
        aria-label="${escapeHtml(`${label}${m === 'err' ? ', not applied' : (m === 'stg' ? ', changed' : '')}`)}"><ha-icon icon="${icon}"></ha-icon><span>${label}</span><i class="tdot" aria-hidden="true"></i></button>`;
    const statusWord = s => (s.status === 'pending' ? 'sending' : (s.status === 'failed' ? 'Not applied' : (s.status === 'unsure' ? 'may still apply' : '')));
    const slider = (r, label) => {
      const c = r.range;
      const k = escapeHtml(r.rk || r.id);
      const frac = v => Math.min(1, Math.max(0, (v - c.min) / ((c.max - c.min) || 1)));
      const was = (r.rk ? r.rStaged : r.staged) && !isNaN(c.value) ? frac(c.value) : NaN;
      return `${!isNaN(was) ? `<button class="ghost" type="button" data-restore="${k}" style="--at:${was.toFixed(4)}" aria-label="Put ${escapeHtml(label)} back to ${escapeHtml(c.fmt(c.value))}"><i></i></button>` : ''}
              <input class="ctl-range${isNaN(r.shown) ? ' unk' : ''}" type="range" data-kind="${k}" data-focus="range-${k}" min="${c.min}" max="${c.max}" step="${c.step}" value="${isNaN(r.shown) ? c.min : r.shown}"
                aria-label="${escapeHtml(label)}" aria-valuetext="${escapeHtml(r.value)}" style="--pos:${(frac(isNaN(r.shown) ? c.min : r.shown) * 100).toFixed(1)}%"${r.off ? ' disabled' : ''}>`;
    };
    // A dropdown: the value on a button; the list opens inside the card (see _placeDd). A long list starts with a
    // filter field; long labels ellipsize (the full text in aria-label, wrapped while keyboard-focused).
    const ddHtml = (r) => {
      const d = r.dd;
      const id = escapeHtml(r.id);
      const filt = d.opts.length > DD_FILTER;
      const q = filt ? this._ddq : '';
      const opts = d.opts.map(o => `<button class="ddo${o.live ? ' live' : ''}" type="button" role="option" data-kind="${id}" data-opt="${escapeHtml(o.v)}" data-focus="ddo-${id}-${escapeHtml(o.v)}" aria-label="${escapeHtml(o.l)}" aria-selected="${o.on}"${ddMatch(o.l, q) ? '' : ' hidden'}><span>${escapeHtml(o.l)}</span>${o.on ? '<ha-icon class="chk" icon="mdi:check"></ha-icon>' : ''}</button>`).join('');
      const none = `<div class="ddnone"${d.opts.some(o => ddMatch(o.l, q)) ? ' hidden' : ''}>No match</div>`;
      return `<button class="dd" type="button" data-dd="${id}" data-focus="dd-${id}" aria-haspopup="listbox" aria-expanded="${d.open}" aria-label="${escapeHtml(`${r.label}: ${d.shown}`)}"${r.off ? ' disabled' : ''}><span>${escapeHtml(d.shown)}</span><ha-icon icon="${d.open ? 'mdi:menu-up' : 'mdi:menu-down'}"></ha-icon></button>
              ${d.open ? `<div class="ddl" data-n="${d.opts.length}">${filt ? `<input class="ddq" type="text" data-focus="ddq-${id}" value="${escapeHtml(q)}" placeholder="Filter" autocomplete="off" spellcheck="false" aria-label="${escapeHtml(`Filter ${r.label}`)}">` : ''}<div class="ddv" role="listbox" aria-label="${escapeHtml(r.label)}">${opts}${none}</div></div>` : ''}`;
    };
    const tgHtml = (r, g = r.tg) => `<button class="tg${g.on ? ' on' : ''}${g.known ? '' : ' unk'}" type="button" role="switch" data-tg="${escapeHtml(r.id)}" data-focus="tg-${escapeHtml(r.id)}" aria-checked="${g.on}" aria-label="${escapeHtml(r.label)}"${r.off ? ' disabled' : ''}><i></i></button>`;
    // A segment row with no option selected keeps its value text ("--", "Not reported")
    const shownUnknown = r => !!r.seg && !r.seg.some(o => o.on);
    const rowHtml = (r, first) => {
      const w = statusWord(r.st);
      if (r.tg) {
        return `
          <div class="row tgrow${first ? ' tg1' : ''}${r.staged ? ' staged' : ''}${r.st.status ? ` ${r.st.status}` : ''}${r.off ? ' na' : ''}${r.dep ? ' dep' : ''}">
            <div class="rname"><ha-icon icon="${escapeHtml(r.icon)}"></ha-icon><span class="rn">${escapeHtml(r.label)}</span>${w || r.sub ? `<span class="rsub${r.st.status === 'failed' ? ' err' : ''}">${escapeHtml(w || r.sub)}</span>` : ''}</div>
            ${tgHtml(r)}
          </div>`;
      }
      const ctl = r.range ? slider(r, r.rk ? `${r.label} brightness` : r.label) : (r.dd ? ddHtml(r)
        : `<div class="seg${r.segLong ? ' long' : ''}" role="group" aria-label="${escapeHtml(r.label)}">${r.seg.map(o => `<button class="opt${o.i ? '' : ' txt'}" type="button" data-kind="${escapeHtml(r.id)}" data-opt="${escapeHtml(o.v)}" data-focus="opt-${escapeHtml(r.id)}-${escapeHtml(o.v)}" aria-pressed="${o.on}" aria-label="${escapeHtml(o.full || o.l)}"${r.off ? ' disabled' : ''}>${o.i ? `<ha-icon icon="${o.i}"></ha-icon>` : ''}<span>${escapeHtml(o.l)}</span></button>`).join('')}</div>`);
      return `
          <div class="row${r.staged ? ' staged' : ''}${r.st.status ? ` ${r.st.status}` : ''}${r.off ? ' na' : ''}${r.dd ? ' ddrow' : ''}${r.dd && r.dd.open ? ' ddopen' : ''}${r.dep ? ' dep' : ''}${r.seg ? ` segrow${r.segIcons ? ' segicons' : ''}` : ''}${r.seg && shownUnknown(r) ? ' segunk' : ''}">
            <div class="rname"><ha-icon icon="${escapeHtml(r.icon)}"></ha-icon><span class="rn">${escapeHtml(r.label)}</span>${w || r.sub ? `<span class="rsub${r.st.status === 'failed' ? ' err' : (r.warn && !w ? ' warn' : '')}">${escapeHtml(w || r.sub)}</span>` : ''}</div>
            ${r.lt ? `<div class="lval"><span class="rval${r.unrep ? ' unrep' : ''}">${escapeHtml(r.value)}</span>${tgHtml(r, r.lt)}</div>`
    : `<span class="rval${r.unrep ? ' unrep' : ''}">${escapeHtml(r.value)}</span>`}
            <div class="rctl">${ctl}</div>
          </div>`;
    };
    // Power readings (charging, solar, battery temperature, counters): one line of chips, each opens its history
    const statHtml = () => {
      const chips = [];
      const chg = this._st(E.charging), sol = this._st(E.solarCharging);
      const solarOn = sol ? sol.state === 'on' : !!(chg && chg.attributes.solar_charging);
      if (chg || sol) {
        const t = !ok(chg || sol) ? '--' : ((chg ? chg.state === 'on' : solarOn) ? (solarOn ? 'Solar charging' : 'Charging') : 'Not charging');
        chips.push([E.solarCharging || E.charging, solarOn ? 'mdi:solar-power-variant' : (t === 'Charging' ? 'mdi:battery-charging' : 'mdi:power-plug-off-outline'), t, t]);
      }
      POWER_STATS.forEach(([k, lbl, icon]) => {
        const sx = this._st(E[k]);
        if (!sx) return;
        const u = sx.attributes.unit_of_measurement;
        const v = ok(sx) ? `${sx.state}${u ? (u === '°C' || u === '°F' ? u : ` ${u}`) : ''}` : '--';
        const name = sx.attributes.friendly_name ? this._rowLabel(E[k], k, sx) : lbl;
        chips.push([E[k], icon, lbl ? (k === 'solarIntensity' ? `${lbl} ${v}` : `${v} ${lbl}`) : v, `${name}: ${v}`]);
      });
      // Events over the same period: recorded of detected, one chip (opens the recorded count)
      const det = this._st(E.detected), rec = this._st(E.recorded);
      if (det || rec) {
        const n = x => (ok(x) ? x.state : '--');
        chips.push([E.recorded || E.detected, 'mdi:record-rec', `${n(rec)} of ${n(det)} recorded`, `Recorded events ${n(rec)} of ${n(det)} detected`]);
      }
      if (!chips.length) return '';
      return `<div class="pstats">${chips.map(([id, i, t, a]) => `<button type="button" class="pst" data-info="${escapeHtml(id)}" aria-label="${escapeHtml(a)}"><ha-icon icon="${i}"></ha-icon><span>${escapeHtml(t)}</span></button>`).join('')}</div>`;
    };
    // Rows under their group's heading; a controller's dependents in a block under it; More settings behind a toggle
    const tabInfo = (id) => {
      if (id === MORE_TAB[0]) return MORE_TAB;
      const x = (secs || []).find(y => y.id === id);
      return [id, x ? x.heading : id, SECTION_ICONS[id] || SECTION_ICON];
    };
    const tabHtml = (id) => {
      const g = tabInfo(id);
      const on = this._tab === id, m = tabMark(id);
      const n = id === MORE_TAB[0] ? nMore : 0;
      return `<button class="stab${on ? ' on' : ''}${m ? ` ${m}` : ''}" type="button" role="tab" data-stab="${id}" data-focus="stab-${id}" aria-selected="${on}"
        tabindex="${on ? 0 : -1}" aria-label="${escapeHtml(`${g[1]}${n ? `, ${n} settings` : ''}${m === 'err' ? ', not applied' : (m === 'stg' ? ', changed' : '')}`)}"><ha-icon icon="${g[2]}"></ha-icon><span>${g[1]}</span><i class="tdot" aria-hidden="true"></i></button>`;
    };
    const rowsHtml = () => {
      if (setWait) {
        const fail = !!(lay && lay.err);
        return `<div class="stabs swait" aria-hidden="true"></div><div class="hmsg lwait" role="status"${fail ? '' : ' aria-busy="true"'}>${fail
          ? `<span>Settings did not load</span><button type="button" class="btn lretry" data-lretry data-focus="lretry">Retry</button>`
          : '<i class="spin sm" aria-hidden="true"></i><span>Loading settings</span>'}</div>`;
      }
      const tn = this._tab === MORE_TAB[0] ? 'More settings' : tabInfo(this._tab)[1];
      const fit = this._tfit && this._tfit.ids === tabs.join() ? this._tfit.lvl : 0;
      let out = `<div class="stabs${fit ? ` fit${fit}` : ''}" role="tablist" aria-label="Settings">${tabs.map(tabHtml).join('')}<div class="stitle" aria-hidden="true">${escapeHtml(tn || '')}</div></div>`;
      if (this._tab === POWER_SECTION) out += statHtml();
      let prevTg = true;
      rows.forEach((r) => {
        if (r.dep || r.group.id !== this._tab) return;
        if (!r.deps || !r.depShown) { const h = rowHtml(r, !!r.tg && !prevTg); prevTg = !!r.tg; out += h; return; }
        prevTg = false;
        const cap = r.depOpt ? `Only in ${r.depOpt}` : `Depend on ${r.label}`;
        out += `<div class="cgrp">${rowHtml(r)}<div class="deps${r.depOn ? ' on' : ''}" role="group" aria-label="${escapeHtml(`${cap}${r.depOn ? '' : ', not in use now'}`)}"><div class="dcap" aria-hidden="true">${escapeHtml(cap)}</div>${r.deps.map(rowHtml).join('')}</div></div>`;
      });
      return out;
    };
    const histTile = (it) => {
      const lb = this._histLabel(it);
      // A video tile shows its thumbnail, else the picture saved at the same second, else a film icon
      const u = it.video ? (it.thumb || (it.posterId ? this._histUrl(it.posterId) : null)) : this._histUrl(it.id);
      const on = this._view === it.id;
      return `<button type="button" class="ht${on ? ' on' : ''}${it.video ? ' vid' : ''}" data-hist="${escapeHtml(it.id)}" data-focus="hist-${escapeHtml(it.id)}" aria-pressed="${on}" aria-label="${escapeHtml(`${lb.kind}${it.video ? ' video' : ''}, ${lb.when}`)}">
            ${u ? `<img src="${escapeHtml(u)}" alt="" loading="lazy" draggable="false">` : (it.video ? '<ha-icon class="hph" icon="mdi:filmstrip"></ha-icon>' : '')}
            ${it.video ? '<span class="hvb" aria-hidden="true"><ha-icon icon="mdi:play"></ha-icon></span>' : ''}
            <span class="hl"><ha-icon icon="${lb.icon}"></ha-icon><span>${escapeHtml(lb.when)}</span></span>
          </button>`;
    };
    // Sub-tabs: Events always (it is the one opened first), Captures always, Presets only when the folder has any,
    // Station unless the integration answered that the camera has no station recordings (decided when History opens,
    // so the tabs never move while it is open)
    if (this._stationTab === undefined) this._stationTab = STATION_SUPPORT.get(this._config.entity) !== false;
    const hTabs = HIST_TABS.filter(t => (t[0] !== 'presets' || hItems.some(x => histTab(x.kind) === 'presets')) && (t[0] !== 'station' || this._stationTab));
    if (!hTabs.some(t => t[0] === this._htab)) this._htab = 'events';
    const hf = { pic: true, vid: true, ...(this._hfilt[this._htab] || {}) };
    const hDay = this._hday;
    const inTab = hItems.filter(x => histTab(x.kind) === this._htab && (!hDay || x.date === hDay));
    const nVid = inTab.filter(x => x.video).length, nPic = inTab.length - nVid;
    // The first _hn of the filtered list; Show more at the strip's end adds the next HISTORY_PAGE (only shown tiles
    // resolve their files)
    const hList = inTab.filter(x => (x.video ? hf.vid : hf.pic));
    const hShown = hList.slice(0, this._hn);
    const hRest = hList.length - hShown.length;
    const hMore = hRest > 0 ? `<button type="button" class="hmore" data-hmore data-focus="hmore"
            aria-label="${escapeHtml(`Show ${Math.min(HISTORY_PAGE, hRest)} more, ${hShown.length} of ${hList.length} shown`)}"><ha-icon icon="mdi:chevron-double-right"></ha-icon><span>Show more</span></button>` : '';
    const hTab = HIST_TABS.find(t => t[0] === this._htab);
    const htabHtml = (t) => {
      const on = this._htab === t[0];
      return `<button class="stab${on ? ' on' : ''}" type="button" role="tab" data-htab="${t[0]}" data-focus="htab-${t[0]}" aria-selected="${on}" tabindex="${on ? 0 : -1}"
        aria-label="${escapeHtml(t[1])}"><ha-icon icon="${t[2]}"></ha-icon><span>${t[1]}</span></button>`;
    };
    const hfBtn = (k, icon, label, n) => {
      const last = hf[k] && !hf[k === 'pic' ? 'vid' : 'pic'];
      return `<button class="hf${hf[k] ? ' on' : ''}" type="button" data-hf="${k}" data-focus="hf-${k}" aria-pressed="${hf[k]}"${last ? ' aria-disabled="true"' : ''}
        aria-label="${escapeHtml(`${label}, ${n} in ${hTab[1]}${last ? ', only kind shown' : ''}`)}"><ha-icon icon="${icon}"></ha-icon><span>${n}</span></button>`;
    };
    // Go to a day: the calendar alone at rest; the chosen day (its text hidden on narrow cards) and a button back to
    // the newest once set
    const dayText = (d) => { const [y, mo, dd] = d.split('-'); return `${dd}.${mo}${y === this._today().slice(0, 4) ? '' : `.${y}`}`; };
    const dayBtns = hDay
      ? `<button class="hf hday on" type="button" data-hday data-focus="hday" aria-label="${escapeHtml(`Showing ${dayText(hDay)}, choose another day`)}"><ha-icon icon="mdi:calendar"></ha-icon><span>${dayText(hDay)}</span></button><button class="hf hdx" type="button" data-hdayclear data-focus="hdayclear" aria-label="Back to the newest"><ha-icon icon="mdi:close"></ha-icon></button>`
      : '<button class="hf hday" type="button" data-hday data-focus="hday" aria-label="Go to a day"><ha-icon icon="mdi:calendar"></ha-icon></button>';
    const S = this._srec;
    const sOpen = this._htab === 'station';
    const sCount = S && S.items ? String(S.items.length) : '–';
    // Station: the recordings' count and a refresh button where the media filter sits on the other sub-tabs, then the
    // day button
    const sTools = `<div class="hfilt" role="group" aria-label="Station recordings">
            <span class="hf stc" role="status" aria-label="${escapeHtml(`${S && S.items ? S.items.length : 'No'} recordings listed${S && S.more ? ', more on the station' : ''}`)}"><ha-icon icon="mdi:filmstrip"></ha-icon><span>${sCount}</span></span>
            <button class="hf srf${S && S.loading ? ' ld' : ''}" type="button" data-srefresh data-focus="srefresh" aria-label="Refresh the station list${S && S.loading ? ', loading' : ''}"><ha-icon icon="mdi:refresh"></ha-icon></button>${dayBtns}</div>`;
    const hBar = `<div class="hbar"><div class="stabs htabs" role="tablist" aria-label="History">${hTabs.map(htabHtml).join('')}</div>
          ${sOpen ? sTools : `<div class="hfilt" role="group" aria-label="Show in ${escapeHtml(hTab[1])}">${hfBtn('pic', 'mdi:image-outline', 'Pictures', nPic)}${hfBtn('vid', 'mdi:filmstrip', 'Videos', nVid)}${dayBtns}</div>`}</div>`;
    // A station recording: thumbnail, start, length, kind and whether it is saved or still being written. Play
    // streams it in the picture area (a saved one in one MP4 plays its copy); Save fetches it to the history (5-10 s).
    const recRow = (it) => {
      const lb = this._histLabel(it);
      const f = this._sfetch.get(it.rid) || (P && P.rid === it.rid && !P.url && !P.end ? 'play' : undefined);
      const on = this._view === it.id;
      const dur = it.dur !== null && isFinite(it.dur) ? mmss(Math.round(it.dur)) : '';
      const state = it.saved ? 'Saved' : (it.settled ? '' : 'Recording');
      const th = it.thumb && !THUMB_BAD.has(it.thumb) ? it.thumb : null;
      const img = th ? (this._thumbs.has(th) ? `<img src="${escapeHtml(th)}" alt="" draggable="false">` : `<img data-src="${escapeHtml(th)}" alt="" draggable="false">`) : '<ha-icon icon="mdi:filmstrip"></ha-icon>';
      const what = `${lb.kind}, ${lb.when}${dur ? `, ${dur}` : ''}`;
      const btn = (k, icon, label, off) => `<button class="sb${f === k ? ' run' : ''}" type="button" data-r${k}="${escapeHtml(it.rid || '')}" data-focus="${k === 'play' ? `hist-${escapeHtml(it.id)}` : `rsave-${escapeHtml(it.rid || it.id)}`}"
              aria-label="${escapeHtml(`${label} ${what}${f === k ? (k === 'play' ? ', starting' : ', fetching from the station') : ''}`)}"${f === k || (f && !off) ? ' aria-disabled="true"' : ''}${off ? ' disabled' : ''}>${f === k ? '<i class="spin sm" aria-hidden="true"></i>' : `<ha-icon icon="${icon}"></ha-icon>`}</button>`;
      return `<div class="srow${on ? ' on' : ''}${it.settled ? '' : ' unset'}" role="listitem">
            <span class="sth">${img}</span>
            <span class="stx"><span class="sl1"><span class="swhen">${escapeHtml(lb.when)}</span>${dur ? `<span class="sdur">${dur}</span>` : ''}</span>
              <span class="sl2"><span class="skind"><ha-icon icon="${lb.icon}"></ha-icon><span>${escapeHtml(lb.kind)}</span></span>${state ? `<span class="sst${it.saved ? ' ok' : ''}">${state}</span>` : ''}</span></span>
            ${btn('play', 'mdi:play', 'Play', !it.settled || !it.rid)}${btn('save', it.saved ? 'mdi:check' : 'mdi:download', it.saved ? 'Saved:' : 'Save to the history:', !it.settled || it.saved || !it.rid)}
            ${it.pin ? `<span class="snote" role="note">${escapeHtml(PLAY_ERRORS.pin_protected)}</span>` : ''}
          </div>`;
    };
    const sMsg = t => `<div class="slist msg" role="status"><div class="hmsg">${t}</div></div>`;
    // The next page of the station's list, as the list's last row (inside its scroll area)
    const sMore = S && S.more && !S.loading ? `<div class="srow smore" role="listitem"><button class="smb" type="button" data-smore data-focus="smore"
            aria-label="${escapeHtml(`Show ${HISTORY_PAGE} more recordings${S.moreLoading ? ', loading from the station' : ''}`)}"${S.moreLoading ? ' aria-disabled="true"' : ''}>${S.moreLoading ? '<i class="spin sm" aria-hidden="true"></i>' : '<ha-icon icon="mdi:chevron-double-down"></ha-icon>'}<span>Show more</span></button></div>` : '';
    const stationBody = !S || (!S.items && S.loading) ? sMsg('<i class="spin sm" aria-hidden="true"></i><span>Loading from the station…</span>')
      : (!S.items ? sMsg(`<ha-icon icon="mdi:alert-circle-outline"></ha-icon><span>${escapeHtml(S.err || 'Not loaded')}</span>`)
        : (!S.supported ? sMsg('<span>This camera keeps no recordings on a station</span>')
          : (!S.items.length ? sMsg(`<span>${hDay ? `No recordings on ${dayText(hDay)}` : HIST_TABS[3][3]}</span>`)
            : `<div class="slist" role="list" aria-label="Station recordings"${S.loading ? ' aria-busy="true"' : ''}>${S.items.map(recRow).join('')}${sMore}</div>`)));
    const hEmpty = !inTab.length ? (hDay ? `Nothing on ${dayText(hDay)}` : hTab[3]) : (hf.pic ? 'No pictures here' : 'No videos here');
    const localBody = !this._hist || !this._hist.items
      ? '<div class="hmsg">Loading…</div>'
      : `${hShown.length ? `<div class="hstrip${/[^\d\s.:]/.test(clockTime(this._hass, new Date(2000, 0, 1, 22, 5))) ? ' wide' : ''}" data-tab="${this._htab}-${hf.pic ? 'p' : ''}${hf.vid ? 'v' : ''}">${hShown.map(histTile).join('')}${hMore}</div>` : `<div class="hmsg">${escapeHtml(hEmpty)}</div>`}`;
    // The open calendar covers the bar and the list, which are inert meanwhile
    const hBody = sOpen ? stationBody : localBody;
    const calHere = !!this._hcal && this._hcal.tab === this._htab;
    const histBody = calHere ? `<div class="hcov" inert>${hBar}${hBody}</div>${this._calHtml()}` : `${hBar}${hBody}`;
    // A calendar whose sub-tab is no longer shown (a listing refresh dropped the last preset) is dropped, its late
    // answers too; focus inside it moves to the day button
    if (this._hcal && !calHere) {
      const a = this.shadowRoot.activeElement, back = !!a && !!a.closest && !!a.closest('.hcal');
      this._hcal = null;
      this._hcalSeq += 1;
      if (back) Promise.resolve().then(() => this._focus('hday'));
    }
    const setMark = setOpen ? '' : (rows.some(r => r.st.status === 'failed') ? 'err' : (rows.some(r => r.staged || r.st.status === 'pending') ? 'stg' : ''));
    // Without the header, Cancel / Set overlay the section tabs' right end while something is staged
    const lower = !showHist && !hasSet ? '' : `
        <div class="secs" role="group" aria-label="Sections">
          ${showHist ? secBtn(SECTIONS[0], histOpen, '') : ''}
          ${hasSet ? secBtn(SECTIONS[1], setOpen, setMark) : ''}
          ${showHdr ? '' : actsHtml}
        </div>
        ${histOpen ? `<div class="hist${/[^\d\s.:]/.test(clockTime(this._hass, new Date(2000, 0, 1, 22, 5))) ? ' wide' : ''}">${histBody}</div>` : ''}
        ${setOpen ? `<div class="ctl-rows">${rowsHtml()}</div>` : ''}`;

    let camDd = '';
    if (camOpen) {
      const filt = this._cams.length > DD_FILTER, q = filt ? this._ddq : '';
      const names = this._cams.map(id => [id, this._camName(id)]);
      const opts = names.map(([id, l]) => {
        const on = id === E.camera, cs = this._st(id);
        return `<button class="ddo" type="button" role="option" data-kind="${CAM_DD}" data-opt="${escapeHtml(id)}" data-focus="ddo-${CAM_DD}-${escapeHtml(id)}" aria-label="${escapeHtml(l)}" aria-selected="${on}"${ddMatch(l, q) ? '' : ' hidden'}><ha-icon class="cami" icon="${!cs || cs.state === 'unavailable' ? 'mdi:cctv-off' : 'mdi:cctv'}"></ha-icon><span>${escapeHtml(l)}</span>${on ? '<ha-icon class="chk" icon="mdi:check"></ha-icon>' : ''}</button>`;
      }).join('');
      const none = `<div class="ddnone"${names.some(([, l]) => ddMatch(l, q)) ? ' hidden' : ''}>No match</div>`;
      camDd = `<div class="ddl camdd" data-n="${this._cams.length}">${filt ? `<input class="ddq" type="text" data-focus="ddq-${CAM_DD}" value="${escapeHtml(q)}" placeholder="Filter" autocomplete="off" spellcheck="false" aria-label="Filter cameras">` : ''}<div class="ddv" role="listbox" aria-label="Camera">${opts}${none}</div></div>`;
    }

    const compact = this._config.layout === 'compact' || (this._config.layout !== 'regular' && this._width !== undefined && this._width < COMPACT_W);
    this.content.classList.toggle('compact', compact);
    this._pic.classList.toggle('live', !!L);
    // A station play's player keeps its own controls: the overlay lets presses through except on its chips and buttons
    this._pic.classList.toggle('rplay', pOn);
    this._pic.classList.toggle('has-ptz', !!(E.hasPan || E.zoom));
    this._pic.classList.toggle('noctl', !ctls);
    // A double tap is the card's: the browser's double-tap zoom stays off the picture
    this._pic.classList.toggle('dtap', !!this._config.double_tap_fullscreen);
    // tap_to_live without controls on the picture: the picture is the live view button (Enter or Space, see its
    // keydown); disabled where a tap does nothing (a History item, no live view), and no button there while the
    // camera's switch is on it: a disabled picture would disable the switch for screen readers too
    const tapOff = !!vItem || (!L && !(avail && canLive));
    if (this._config.tap_to_live && !ctls && !(tapOff && pwId)) {
      this._pic.tabIndex = 0;
      this._pic.setAttribute('role', 'button');
      this._pic.setAttribute('aria-label', L ? 'Stop live view' : 'Start live view');
      if (tapOff) this._pic.setAttribute('aria-disabled', 'true');
      else this._pic.removeAttribute('aria-disabled');
    } else ['tabindex', 'role', 'aria-label', 'aria-disabled'].forEach(a => this._pic.removeAttribute(a));
    // The digital zoom belongs to what the picture shows: the camera's live view or its still (a new one by
    // image_updated, not by the rotating token)
    const dzKey = `${this._config.entity}|${this._dzOn() ? '' : 'off'}|${this._view || (L ? 'live' : (st && st.attributes.image_updated) || '')}`;
    if (dzKey !== this._dzKey) { this._dzKey = dzKey; this._dzReset(); }
    this.content.classList.toggle('nohdr', !showHdr);
    // The frame: 16:9, or the camera's portrait ratio (a CSS variable, so full screen still overrides it)
    const shape = this._shape();
    const ratio = shape.portrait ? shape.ratio.toFixed(4) : '';
    this._pic.classList.toggle('portrait', shape.portrait);
    if (this._pic.style.getPropertyValue('--pic-ratio') !== ratio) {
      if (ratio) this._pic.style.setProperty('--pic-ratio', ratio); else this._pic.style.removeProperty('--pic-ratio');
    }
    if (this._stream && this._stream.fitMode !== this._fit()) this._stream.fitMode = this._fit();
    const active0 = this.shadowRoot.activeElement;
    const fk = active0 && active0.dataset ? active0.dataset.focus : null;
    // The station list keeps its scroll position when it is drawn again (a row's spinner, a refresh)
    const sl0 = this._lowerEl.querySelector('.slist');
    const sTop = sl0 ? sl0.scrollTop : 0;
    // ... and the tile strip its sideways position within one sub-tab (Show more, a resolved picture)
    const hs0 = this._lowerEl.querySelector('.hstrip');
    const hLeft = hs0 ? [hs0.dataset.tab, hs0.scrollLeft] : null;
    // ... and the preset row its own
    const lp0 = this._overEl.querySelector('.lpre');
    const lpLeft = lp0 ? lp0.scrollLeft : 0;
    // ... and the open dropdown list its own, its filter field the caret
    const dv0 = this.content.querySelector('.ddv');
    const ddTop = dv0 ? dv0.scrollTop : 0;
    const qSel = active0 && active0.classList && active0.classList.contains('ddq') ? [active0.selectionStart, active0.selectionEnd] : null;
    let changed = false;
    [['hdr', this._hdrEl, hdr], ['over', this._overEl, over], ['lower', this._lowerEl, lower], ['dd', this._ddEl, camDd]].forEach(([k, el, html]) => {
      if (this._keys[k] === html) return;
      el.innerHTML = html;
      this._keys[k] = html;
      changed = true;
    });
    if (changed && fk) this._focus(fk);
    if (changed && qSel) { const q = this.shadowRoot.activeElement; if (q && q.classList.contains('ddq')) q.setSelectionRange(...qSel); }
    if (changed && sTop) { const sl = this._lowerEl.querySelector('.slist'); if (sl) sl.scrollTop = sTop; }
    if (changed && lpLeft) { const lp = this._overEl.querySelector('.lpre'); if (lp) lp.scrollLeft = lpLeft; }
    if (changed && hLeft && hLeft[1]) { const hs = this._lowerEl.querySelector('.hstrip'); if (hs && hs.dataset.tab === hLeft[0]) hs.scrollLeft = hLeft[1]; }
    this._lazyThumbs();
    this._fitTabs();
    this._placePresets();
    // The live countdown first: its text sets the LIVE chip's width, and the camera chip (the list's anchor) follows it
    this._tick();
    this._placeDd(changed ? ddTop : 0);
    if (Object.keys(this._pending).length) this._arm();
  }

  // Settings tab strip on one line: fit 0 every name, 1 the open tab's name only, 2 icons only with the open tab's
  // name on a line below. The least that fits the longest name, so switching tabs never changes the strip.
  // The preset row sits above the live bar: its CSS offset, raised when the bar wrapped to more rows
  _placePresets() {
    const lp = this._overEl && this._overEl.querySelector('.lpre'), bar = this._overEl && this._overEl.querySelector('.lbar');
    if (!lp) return;
    lp.style.bottom = '';
    if (!bar || !this._pic) return;
    const need = this._pic.getBoundingClientRect().bottom - bar.getBoundingClientRect().top + 8;
    if (need > parseFloat(getComputedStyle(lp).bottom)) lp.style.bottom = `${Math.ceil(need)}px`;
  }

  _fitTabs() {
    const s = this._lowerEl && this._lowerEl.querySelector('.stabs[role=tablist]');
    const tabs = s ? [...s.querySelectorAll('.stab')] : [];
    const W = s ? s.clientWidth : 0;
    if (!W || !tabs.length) return;
    const ctx = this._mctx || (this._mctx = document.createElement('canvas').getContext('2d'));
    const cs = getComputedStyle(tabs[0]);
    ctx.font = `600 ${cs.fontSize} ${cs.fontFamily}`;
    // icon 16 + gap 4 + padding 2 x 8, and a pixel to spare
    const named = tabs.map(t => 37 + ctx.measureText((t.querySelector('span') || {}).textContent || '').width);
    const lvl = named.reduce((a, b) => a + b, 0) <= W ? 0 : (Math.max(...named) + (tabs.length - 1) * 38 <= W ? 1 : 2);
    const ids = tabs.map(t => t.dataset.stab).join();
    const was = this._tfit && this._tfit.ids === ids ? this._tfit.lvl : 0;
    this._tfit = { ids, lvl };
    if (lvl !== was) this.render();
  }

  _build() {
    const card = document.createElement('ha-card');
    this.content = document.createElement('div');
    // not `card-content`: ha-card pads that class, and the picture runs edge to edge
    this.content.className = 'cc';
    this.content.innerHTML = '<div class="hwrap"></div><div class="pic"><div class="vslot"></div><div class="over"></div></div><div class="lower"></div><div class="ddhost"></div>';
    const style = document.createElement('style');
    style.textContent = CSS_TEXT;
    card.append(style, this.content);
    this.shadowRoot.appendChild(card);
    this._hdrEl = this.content.querySelector('.hwrap');
    this._pic = this.content.querySelector('.pic');
    this._vslot = this.content.querySelector('.vslot');
    this._overEl = this.content.querySelector('.over');
    this._lowerEl = this.content.querySelector('.lower');
    this._ddEl = this.content.querySelector('.ddhost');
    this.content.addEventListener('click', ev => this._onClick(ev));
    this.content.addEventListener('keydown', ev => this._onKey(ev));
    // In full screen the wheel zooms (the page cannot scroll there anyway); in the card it scrolls the page
    this.content.addEventListener('wheel', (ev) => {
      if (ev.defaultPrevented || !this._isFull() || !this._live || !this._live.video || !this._entities().zoom) return;
      ev.preventDefault();
      if (Math.abs(ev.deltaY) < 4) return;
      this._zoom(ev.deltaY < 0 ? 'in' : 'out');
    }, { passive: false });
    this._vslot.addEventListener('streams', ev => this._onStreams(ev));
    // A press held HOLD_MS on a preset tile asks to replace that preset; the click that ends the hold goes nowhere.
    // Without a Save current view button there is nothing to ask: a slow press turns the camera too
    const tileOf = ev => ev.composedPath().find(n => n.classList && n.classList.contains('lp') && n.dataset.goto !== undefined);
    this.content.addEventListener('pointerdown', (ev) => {
      clearTimeout(this._holdT);
      this._held = false;
      const t = tileOf(ev);
      if (!t || t.disabled || t.getAttribute('aria-disabled') === 'true' || ev.button > 0 || !this._entities().saveView) return;
      const i = parseInt(t.dataset.goto, 10);
      this._holdT = setTimeout(() => { this._held = true; this._askReplace(i); }, HOLD_MS);
    });
    ['pointerup', 'pointercancel'].forEach(k => this.content.addEventListener(k, () => clearTimeout(this._holdT)));
    // Hold-to-talk: the primary button or a touch on the Talk button starts a talk
    const talkOf = ev => ev.composedPath().find(n => n.dataset && n.dataset.live === 'talk');
    this.content.addEventListener('pointerdown', (ev) => {
      const b = talkOf(ev);
      if (!b || ev.button > 0 || !this._talkHoldable(this._live)) return;
      ev.preventDefault();
      this._talkHold(this._live);
    });
    // Space or Enter held on the focused Talk button talks the same way; a repeat does nothing
    const talkKey = ev => (ev.key === ' ' || ev.key === 'Enter') && this._talkHoldable(this._live) && talkOf(ev);
    this.content.addEventListener('keydown', (ev) => {
      if (!talkKey(ev)) return;
      ev.preventDefault();
      ev.stopPropagation();
      if (!ev.repeat) this._talkHold(this._live);
    }, true);
    this.content.addEventListener('keyup', (ev) => {
      if (!talkKey(ev)) return;
      ev.preventDefault();
      this._live.talkRelease?.();
    }, true);
    this.content.addEventListener('keydown', () => { this._held = false; }, true);
    // The context menu (right click, the context-menu key, Shift+F10, a touch hold) on the row asks instead
    this.content.addEventListener('contextmenu', (ev) => {
      if (talkOf(ev) && this._live?.talkMode === 'half') { ev.preventDefault(); return; }
      if (!ev.composedPath().some(n => n.classList && n.classList.contains('lpre'))) return;
      ev.preventDefault();
      const t = tileOf(ev);
      if (t && !t.disabled && t.getAttribute('aria-disabled') !== 'true' && this._pconfirm !== parseInt(t.dataset.goto, 10)) {
        // A touch hold ends in this event too: the click after it is swallowed, as after a held press
        if (ev.pointerType === 'touch') this._held = true;
        this._askReplace(parseInt(t.dataset.goto, 10));
      }
    });
    // A station thumbnail that does not load (no still on the station) becomes the film icon
    this._lowerEl.addEventListener('error', (ev) => {
      const t = ev.target;
      if (t && t.tagName === 'IMG' && t.closest('.sth')) { THUMB_BAD.add(t.getAttribute('src')); this._keys.lower = null; this.render(); }
    }, true);
    // A touch, click or key in the picture shows the live controls again; a tap on the bare picture hides them.
    // The tap that brings them back presses nothing: the control under it was invisible when the finger came down.
    // A press on a control: a button, a field or the video, or inside the bars, chips and messages over the picture
    const onCtl = ev => ev.composedPath().some(n => n.tagName && (/^(BUTTON|INPUT|VIDEO)$/.test(n.tagName)
      || (n.classList && ['lbar', 'ptzw', 'lpre', 'crow', 'toast'].some(c => n.classList.contains(c)))));
    // Its start and end count too: a mouse press slid between a control and the bare picture is no bare tap (the click
    // then lands on their common ancestor)
    // Pointers down on the picture (id -> start): one that ends near its start is a tap; a second one down makes the
    // press a multi-touch gesture (a pinch), never a tap. A press on a control or a second pointer drops a single tap
    // still waiting for its double-tap window. A pointer down on the bare picture joins the digital zoom's gesture
    // (a pinch, or a drag while zoomed).
    this._ptrs = new Map();
    this._pic.addEventListener('pointerdown', (ev) => {
      // a primary pointer starts a new press: drop pointers whose end never arrived (the card left the page mid-touch)
      if (ev.isPrimary) { this._ptrs.clear(); this._dzP.clear(); }
      this._ptrs.set(ev.pointerId, [ev.clientX, ev.clientY]);
      if (this._ptrs.size > 1) { this._multi = true; this._tapCancel(); }
      else { this._multi = false; this._down0 = [ev.clientX, ev.clientY]; }
      this._wasQuiet = this._isQuiet();
      this._downCtl = onCtl(ev);
      if (this._downCtl) this._tapCancel();
      else if (this._dzOn()) {
        this._dzP.set(ev.pointerId, [ev.clientX, ev.clientY]);
        this._dzBegin();
        // a mouse drag keeps panning outside the picture (no text selection while zoomed: it would cancel the pointer)
        if (this._dzG && ev.pointerType === 'mouse') try { this._pic.setPointerCapture(ev.pointerId); } catch (e) { /* not capturable */ }
      }
      this._awake(true);
    });
    const dzEnd = (ev) => { if (this._dzP.delete(ev.pointerId)) this._dzBegin(); };
    this._pic.addEventListener('pointerup', (ev) => { this._upCtl = onCtl(ev); this._ptrs.delete(ev.pointerId); dzEnd(ev); });
    this._pic.addEventListener('pointercancel', (ev) => { this._ptrs.delete(ev.pointerId); dzEnd(ev); });
    this._pic.addEventListener('pointermove', ev => this._dzMove(ev));
    // Enter or Space on the picture as the live view button: the single tap's action (Space does not scroll)
    this._pic.addEventListener('keydown', (ev) => {
      if (ev.composedPath()[0] !== this._pic || this._pic.getAttribute('role') !== 'button' || (ev.key !== 'Enter' && ev.key !== ' ')) return;
      ev.preventDefault();
      if (!ev.repeat) this._singleTap();
    });
    // The browser's own pinch and scroll stay off a zoom gesture (touch-action alone is fixed when the first finger
    // lands, and iOS has no pinch-zoom value for it)
    this._pic.addEventListener('touchmove', (ev) => { if (this._dzG && (ev.touches.length > 1 || this._dz.s > 1) && ev.cancelable) ev.preventDefault(); }, { passive: false });
    // Ctrl + wheel (and a trackpad pinch) over the bare picture zooms about the pointer; the plain wheel is left alone
    this._pic.addEventListener('wheel', (ev) => {
      if (!ev.ctrlKey || !this._dzOn() || onCtl(ev)) return;
      ev.preventDefault();
      const r = this._pic.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const dy = ev.deltaY * (ev.deltaMode === 1 ? 16 : (ev.deltaMode === 2 ? r.height : 1));
      this._dzAt(this._dz.s * Math.exp(-dy * DZ_WHEEL), (ev.clientX - r.left) / r.width, (ev.clientY - r.top) / r.height);
    }, { passive: false });
    // Keyboard focus only: a tapped button keeps focus on a phone and would hold the controls on screen
    this._pic.addEventListener('focusin', (ev) => { const t = ev.composedPath()[0]; if (t && t.matches && t.matches(':focus-visible')) this._awake(true); });
    // A mouse moving over the picture keeps shown controls up (the timer restarts); faded ones need a click
    this._pic.addEventListener('pointermove', (ev) => {
      if (ev.pointerType !== 'mouse' || !this._live || !this._live.video || Date.now() - (this._movedAt || 0) < 250) return;
      this._movedAt = Date.now();
      if (!this._isQuiet()) this._awake(true);
    });
    this._pic.addEventListener('click', (ev) => {
      const ctl = onCtl(ev), edgeCtl = !!this._downCtl || !!this._upCtl;
      const was = this._wasQuiet;
      this._wasQuiet = false;
      if (was && ctl && !ev.composedPath().some(n => n.classList && n.classList.contains('crow'))) { ev.stopPropagation(); ev.preventDefault(); return; }
      // A click without a press on the picture before it (a script's click()) counts as a tap
      const d0 = this._down0;
      this._down0 = null;
      const tap = !d0 || (!this._multi && Math.hypot(ev.clientX - d0[0], ev.clientY - d0[1]) <= TAP_SLOP);
      if (!ctl && !edgeCtl && tap) this._picTap(was);
    }, true);
    const rangeOf = ev => ev.composedPath().find(n => n.classList && n.classList.contains('ctl-range'));
    this.content.addEventListener('input', (ev) => {
      const r = rangeOf(ev);
      if (r) this._stageRange(r);
      const q = ev.composedPath()[0];
      if (q && q.classList && q.classList.contains('ddq')) this._filterDd(q.value);
    });
    this.content.addEventListener('change', (ev) => { const r = rangeOf(ev); if (r) { this._stageRange(r); this.render(); } });
    if (window.ResizeObserver) {
      this._ro = new ResizeObserver((entries) => {
        const w = Math.round(entries[entries.length - 1].contentRect.width);
        const was = this._width !== undefined && this._width < COMPACT_W;
        this._width = w;
        if (was !== (w < COMPACT_W)) this.render();
        else this._placePresets();
      });
      this._ro.observe(this.content);
    }
  }
}

const CSS_TEXT = `
  /* Colours from the HA theme (light and dark); the semantic --ha-color-* tokens fall back to mixes of the base ones
     on older frontends. The controls over the picture stay white on dark glass, legible on any image. */
  :host {
    --cc-bg: var(--ha-card-background, var(--card-background-color, #fff));
    --cc-text: var(--primary-text-color, #212121);
    --cc-dim: var(--secondary-text-color, #727272);
    /* secondary text on tinted surfaces: HA's secondary colour alone misses 4.5:1 there in the light theme */
    --cc-sub: color-mix(in srgb, var(--cc-dim) 70%, var(--cc-text));
    --cc-accent: var(--primary-color, #03a9f4);
    --cc-accent-text: color-mix(in srgb, var(--cc-accent) 45%, var(--cc-text));
    --cc-error: var(--error-color, #db4437);
    --cc-error-text: color-mix(in srgb, var(--cc-error) 70%, var(--cc-text));
    --cc-idle: var(--state-inactive-color, #8a8a8a);
    --cc-warn: var(--warning-color, #ffa600);
    --cc-live: var(--red-color, #f44336);
    /* text and icons on an accent or red fill */
    --cc-on-accent: var(--text-primary-color, #fff);
    --cc-sun: var(--amber-color, #ffc107);
    --cc-bat-hi: var(--state-sensor-battery-high-color, var(--success-color, #43a047));
    --cc-bat-mid: var(--state-sensor-battery-medium-color, var(--warning-color, #ffa600));
    --cc-bat-lo: var(--state-sensor-battery-low-color, var(--error-color, #db4437));
    /* control surfaces as HA's own: tracks, selected segments, form fields, switches, dividers, shadows */
    --cc-track: var(--ha-color-fill-neutral-quiet-resting, color-mix(in srgb, var(--cc-text) 6%, transparent));
    --cc-sel: var(--ha-color-fill-primary-normal-resting, color-mix(in srgb, var(--cc-accent) 20%, var(--cc-bg)));
    --cc-sel-quiet: var(--ha-color-fill-primary-quiet-resting, color-mix(in srgb, var(--cc-accent) 12%, transparent));
    --cc-field: var(--ha-color-form-background, color-mix(in srgb, var(--cc-text) 5%, transparent));
    --cc-field-line: var(--ha-color-border-neutral-quiet, color-mix(in srgb, var(--cc-text) 16%, transparent));
    --cc-sw-off: var(--ha-color-fill-disabled-quiet-resting, color-mix(in srgb, var(--cc-text) 12%, transparent));
    --cc-sw-off-line: var(--ha-color-border-neutral-normal, color-mix(in srgb, var(--cc-text) 40%, transparent));
    --cc-sw-off-thumb: var(--ha-color-on-neutral-normal, var(--cc-dim));
    --cc-sw-on: var(--ha-color-fill-primary-normal-resting, color-mix(in srgb, var(--cc-accent) 25%, var(--cc-bg)));
    --cc-sw-on-line: var(--ha-color-border-primary-loud, var(--cc-accent));
    --cc-sw-on-thumb: var(--ha-color-on-primary-normal, var(--cc-accent));
    --cc-range: var(--disabled-color, color-mix(in srgb, var(--cc-text) 15%, transparent));
    --cc-line: var(--divider-color, color-mix(in srgb, var(--cc-text) 12%, transparent));
    --cc-shadow: var(--shadow-color, rgba(0, 0, 0, 0.16));
    --cc-det: var(--state-binary_sensor-motion-on-color, var(--amber-color, #ffc107));
    /* glass over the picture: legible on day and IR night images alike */
    --cc-glass: rgba(18, 18, 18, 0.55);
    --cc-glass-hi: rgba(40, 40, 40, 0.75);
    --fs-xs: var(--ha-font-size-s, 12px);
    --fs-sm: var(--ha-font-size-m, 14px);
    --fs-md: var(--ha-font-size-l, 16px);
  }
  ha-card { overflow: hidden; }
  .cc { position: relative; container-type: inline-size; }
  button { font: inherit; -webkit-tap-highlight-color: transparent; }

  /* Header in HA tile style; Cancel / Set overlay the title line's right end while staging */
  .hdr { padding: 12px 16px 10px; color: var(--cc-text); }
  .tline { position: relative; display: flex; align-items: center; min-height: 40px; min-width: 0; }
  .title { flex: 1 1 auto; display: flex; align-items: center; gap: 12px; min-width: 0; }
  .bwrap { position: relative; flex: none; }
  .htext { display: grid; min-width: 0; }
  .name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--fs-md); font-weight: 500; line-height: 1.25; }
  .hsub { display: flex; flex-wrap: wrap; align-items: baseline; column-gap: 5px; min-width: 0; height: 1.3em; overflow: hidden;
    white-space: nowrap; font-size: var(--fs-sm); line-height: 1.3; color: var(--cc-sub); font-variant-numeric: tabular-nums; }
  .hsub .g { display: inline-flex; align-items: baseline; gap: 5px; }
  .hsub .sep { font-style: normal; opacity: 0.8; }
  .hsub .st { color: var(--cc-text); font-weight: 500; }
  .hsub .st.live { color: color-mix(in srgb, var(--cc-live) 70%, var(--cc-text)); font-weight: 600; }
  .hsub .st.det { color: color-mix(in srgb, var(--cc-det) 45%, var(--cc-text)); font-weight: 600; }
  .hsub .st.staged { color: var(--cc-accent-text); font-weight: 600; }
  .hsub .st.pending { color: var(--cc-accent-text); font-style: italic; }
  .hsub .st.err { color: var(--cc-error-text); font-weight: 600; }
  .acts { position: absolute; right: 0; top: 50%; transform: translateY(-50%); display: flex; gap: 6px; padding-left: 10px;
    background: linear-gradient(90deg, transparent, var(--cc-bg) 10px); }
  .acts.off { visibility: hidden; }
  .staging .title { padding-right: 118px; }
  @container (max-width: 359px) {
    .staging .title { padding-right: 0; }
    .staging .htext { visibility: hidden; }
    .acts { left: 52px; justify-content: flex-end; background: none; padding-left: 0; }
  }
  .btn { min-height: 32px; padding: 0 14px; border-radius: 16px; cursor: pointer; border: 1px solid color-mix(in srgb, var(--cc-text) 16%, transparent);
    background: transparent; color: var(--cc-text); font-size: var(--fs-sm); font-weight: 500; }
  .btn:hover { background: color-mix(in srgb, var(--cc-text) 8%, transparent); }
  .btn:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: 2px; }
  .btn.primary { border-color: transparent; background: var(--cc-sel); color: var(--cc-accent-text); }
  .btn.primary:hover { background: color-mix(in srgb, var(--cc-accent) 32%, var(--cc-bg)); }
  .btn.primary.warn { box-shadow: inset 0 0 0 1.5px var(--cc-warn); }
  .btn.icon { width: 32px; padding: 0; display: grid; place-items: center; --mdc-icon-size: 18px; }
  .btn .cnt { display: inline-block; min-width: 16px; margin-left: 6px; padding: 0 4px; border-radius: 8px; box-sizing: border-box;
    font-size: var(--fs-xs); line-height: 16px; text-align: center; background: color-mix(in srgb, var(--cc-accent) 30%, var(--cc-bg)); }
  .btn .cnt.none { visibility: hidden; }

  /* Camera button: grey idle, red with a glow while live, amber on a detection; click opens the action menu */
  .mbtn { position: relative; width: 40px; height: 40px; border-radius: 50%; border: 0; padding: 0; margin: 0; cursor: pointer;
    display: grid; place-items: center; --mdc-icon-size: 22px; --mc: var(--cc-idle);
    color: var(--mc); background: color-mix(in srgb, var(--mc) 20%, transparent); }
  .mbtn > ha-icon { color: inherit; }
  .mbtn:hover { background: color-mix(in srgb, var(--mc) 30%, transparent); }
  .mbtn:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: 2px; }
  .mbtn.st-live { --mc: var(--cc-live); background: color-mix(in srgb, var(--mc) 38%, transparent); color: color-mix(in srgb, var(--mc) 80%, var(--cc-on-accent));
    box-shadow: 0 0 10px color-mix(in srgb, var(--mc) 45%, transparent); }
  .mbtn.st-det { --mc: var(--cc-det); }
  .mbtn.st-off { --mc: var(--cc-idle); opacity: 0.7; }
  .mbtn.staged { box-shadow: 0 0 0 2px var(--cc-accent); }
  .mbtn.failed { box-shadow: 0 0 0 2px var(--cc-error); }
  .badge { position: absolute; top: -3px; right: -3px; width: 18px; height: 18px; border-radius: 50%; display: grid; place-items: center;
    --mdc-icon-size: 12px; background: var(--cc-idle); box-shadow: 0 0 0 1.5px var(--cc-bg); }
  .badge ha-icon { display: flex; width: 12px; height: 12px; line-height: 0; color: var(--cc-on-accent); }
  .badge.live { background: var(--cc-live); }
  .badge.det { background: var(--cc-det); }
  .badge.det ha-icon { color: var(--black-color, #000); }
  /* Opens down over the picture, so it stays inside the card (ha-card clips its content) */
  /* Several cameras: the name is the camera list's button */
  .name.camsel { display: flex; align-items: center; gap: 2px; max-width: 100%; padding: 0; margin: 0; border: 0; border-radius: 4px; cursor: pointer;
    background: none; color: inherit; text-align: left; }
  .name.camsel span { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
  .name.camsel ha-icon { display: flex; flex: none; width: 20px; height: 20px; line-height: 0; color: var(--cc-sub); --mdc-icon-size: 20px; }
  .name.camsel:hover span { text-decoration: underline; text-decoration-color: var(--cc-line); }
  .name.camsel:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: 2px; }
  .ddl.camdd, .ddl.camdd.up { right: auto; bottom: auto; }
  .camdd .cami { display: flex; flex: none; width: 18px; height: 18px; line-height: 0; color: var(--cc-sub); --mdc-icon-size: 18px; }
  .menu { position: absolute; top: calc(100% + 4px); left: 0; z-index: 6; min-width: 210px; padding: 4px; border-radius: 12px;
    background: var(--cc-bg); box-shadow: 0 4px 16px var(--cc-shadow); border: 1px solid var(--cc-line);
    display: grid; gap: 2px; }
  .mi { display: flex; align-items: center; gap: 10px; min-height: 36px; padding: 0 10px; border: 0; border-radius: 8px; cursor: pointer;
    background: transparent; color: var(--cc-text); font-size: var(--fs-sm); text-align: left; --mdc-icon-size: 18px; white-space: nowrap; }
  .mi.sep { margin-top: 3px; box-shadow: 0 -1px 0 color-mix(in srgb, var(--cc-text) 10%, transparent); border-top-left-radius: 0; border-top-right-radius: 0; }
  .mi ha-icon { color: var(--cc-sub); }
  .mi .chk { margin-left: auto; color: var(--cc-accent-text); }
  .mi:hover, .mi:focus-visible { background: color-mix(in srgb, var(--cc-text) 8%, transparent); outline: none; }
  .mi.sel { font-weight: 600; background: var(--cc-sel-quiet); }

  /* Picture: a fixed 16:9 frame, so cards side by side line up whatever each camera can do */
  /* The picture is its own size container: in full screen the overlay sizes follow the screen, not the card */
  .pic { position: relative; aspect-ratio: var(--pic-ratio, 16 / 9); overflow: hidden; background: #111; color: #fff; container-type: inline-size; }
  .pic:fullscreen { aspect-ratio: auto; width: 100%; height: 100%; background: #000; }
  .pic:fullscreen .stillimg, .pic.winfull .stillimg { object-fit: contain; }
  /* The window full screen (a popover's own sizes undone); black around it into the safe-area insets */
  .pic.winfull { position: fixed; inset: env(safe-area-inset-top, 0px) env(safe-area-inset-right, 0px) env(safe-area-inset-bottom, 0px) env(safe-area-inset-left, 0px);
    width: auto; height: auto; max-width: none; max-height: none; margin: 0; padding: 0; border: 0; aspect-ratio: auto; z-index: 2147483647;
    background: #000; color: #fff; overflow: hidden; overscroll-behavior: contain; box-shadow: 0 0 0 100vmax #000; }
  /* Portrait: the camera's own ratio, at most 80 % of the screen height (a wide card), the whole picture shown */
  /* width 100 %: a capped height must not narrow the frame (aspect-ratio would carry the cap over to the width) */
  .pic.portrait { width: 100%; max-height: 80vh; }
  .pic.portrait:fullscreen { max-height: none; }
  .pic.portrait.winfull { width: auto; max-height: none; }
  .pic.portrait .stillimg { object-fit: contain; }
  .vslot, .still, .over { position: absolute; inset: 0; }
  .vslot ha-camera-stream, .vslot ha-web-rtc-player, .vslot ha-hls-player { display: block; width: 100%; height: 100%; }
  .vslot ha-web-rtc-player, .vslot ha-hls-player { --video-max-height: 100%; }
  .vslot .pend { position: absolute; inset: 0; opacity: 0; pointer-events: none; }
  .ctr.wake { gap: 4px; }
  .ctr .ws { margin-top: -2px; font-size: var(--fs-xs); opacity: 0.85; font-variant-numeric: tabular-nums; }
  /* Narrow pictures: spinner and seconds only (the header says "Starting live view"), clear of the chips and the bar */
  @container (max-width: 339px) { .ctr.wake .wt { display: none; } }
  .still { display: grid; place-items: center; transition: opacity 0.4s; }
  .still.dim { opacity: 0.45; }
  .still.gone { opacity: 0; pointer-events: none; }
  .stillimg { width: 100%; height: 100%; object-fit: cover; user-select: none; }
  .ovl { position: absolute; inset: 0; }
  /* A soft scrim at the top and bottom keeps the chips and controls legible */
  .ovl::before { content: ''; position: absolute; inset: 0; pointer-events: none;
    background: linear-gradient(180deg, rgba(0,0,0,0.38), transparent 26%, transparent 62%, rgba(0,0,0,0.42)); }
  .chip { position: absolute; display: flex; align-items: center; gap: 4px; max-width: calc(50% - 16px); height: 26px; padding: 0 9px 0 6px;
    box-sizing: border-box; border: 0; border-radius: 13px; white-space: nowrap; color: #fff; background: var(--cc-glass);
    backdrop-filter: blur(6px); font-size: var(--fs-xs); font-weight: 500; font-variant-numeric: tabular-nums; --mdc-icon-size: 16px; }
  button.chip { cursor: pointer; }
  button.chip:hover { background: var(--cc-glass-hi); }
  .chip span { overflow: hidden; text-overflow: ellipsis; }
  .chip ha-icon { display: flex; flex: none; width: 16px; height: 16px; line-height: 0; color: rgba(255, 255, 255, 0.85); }
  .chip:focus-visible { outline: 2px solid #fff; outline-offset: 2px; }
  .chip.tl { left: 10px; top: 10px; } .chip.tr { right: 10px; top: 10px; }
  .wfx { position: absolute; right: 10px; top: 10px; width: 32px; height: 32px; display: grid; place-items: center; padding: 0; border: 0;
    border-radius: 50%; color: #fff; background: var(--cc-glass); backdrop-filter: blur(6px); cursor: pointer; --mdc-icon-size: 20px; }
  .wfx ha-icon { display: flex; line-height: 0; }
  .wfx:hover { background: var(--cc-glass-hi); }
  .wfx:focus-visible { outline: 2px solid #fff; outline-offset: 2px; }
  .wfx.pwb { top: auto; bottom: 10px; }
  .wfx.pwb:disabled { cursor: default; background: var(--cc-glass); }
  .wfx.pwb:disabled ha-icon:not(.warn) { opacity: 0.6; }
  .wfx.pwb .warn { position: absolute; right: -3px; top: -3px; border-radius: 50%; color: #ffb74d; background: #222; --mdc-icon-size: 14px; }
  /* Status and battery side by side at the top left: the cameras burn their clock into the top right */
  .crow { position: absolute; left: 10px; top: 10px; right: 52px; display: flex; gap: 6px; min-width: 0; pointer-events: none; }
  .crow > .chip { position: static; flex: none; max-width: 100%; pointer-events: auto; }
  .crow > .chip.tl { flex: 0 1 auto; min-width: 0; }
  .crow > .chip.camchip { flex: 0 1000 auto; min-width: 48px; max-width: 50%; padding-right: 4px; }
  /* No status chip before it (show_event: false, no still): the name takes the room it leaves */
  .crow > .chip.camchip:first-child { max-width: none; }
  .crow > .chip.camchip.one { min-width: 28px; padding-right: 6px; }
  /* Without controls (show_controls: false) the chips take the full-screen button's place, and the scrim only the top */
  .noctl:not(.winfull, :fullscreen) .crow { right: 10px; }
  .noctl:not(.winfull, :fullscreen) .toast { max-width: calc(100% - 20px); }
  .noctl .ovl::before { background: linear-gradient(180deg, rgba(0,0,0,0.38), transparent 26%); }
  .pic.dtap { touch-action: manipulation; }
  /* the picture as a button: its focus ring over the picture's layers (an outline would sit under them) */
  .pic[role=button]:focus-visible { outline: none; }
  .pic[role=button]:focus-visible::after { content: ''; position: absolute; inset: 0; z-index: 1; pointer-events: none;
    box-shadow: inset 0 0 0 2px #fff, inset 0 0 0 4px rgba(0, 0, 0, 0.45); }
  /* Digital zoom: the still and the player's slot move together; while zoomed a drag pans the picture, not the page */
  .vslot, .over > .still { transform: var(--dzt, none); transform-origin: 0 0; }
  .pic.dzoomed { touch-action: none; cursor: grab; user-select: none; -webkit-user-select: none; }
  .pic.dzoomed:active { cursor: grabbing; }
  .chip.hi ha-icon { color: var(--cc-bat-hi); } .chip.mid ha-icon { color: var(--cc-bat-mid); } .chip.lo ha-icon { color: var(--cc-bat-lo); }
  .chip.rec { gap: 6px; padding: 0 10px 0 9px; font-weight: 600; letter-spacing: 0.02em; }
  .chip.rec .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--cc-live); box-shadow: 0 0 6px var(--cc-live); animation: pulse 2s ease-in-out infinite; }
  .chip.rec .tv { font-weight: 500; opacity: 0.9; }
  @keyframes pulse { 50% { opacity: 0.35; } }

  /* Idle: one play button in the centre, continuous beside it */
  .ctr { position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%); display: grid; grid-template-columns: auto auto;
    align-items: center; justify-items: center; column-gap: 10px; row-gap: 6px; }
  .play { grid-column: 1; width: 56px; height: 56px; border-radius: 50%; border: 0; padding: 0; cursor: pointer; display: grid; place-items: center;
    background: var(--cc-glass); backdrop-filter: blur(6px); color: #fff; --mdc-icon-size: 34px; box-shadow: 0 0 0 1.5px rgba(255,255,255,0.55); }
  .play:hover { background: color-mix(in srgb, var(--cc-live) 55%, var(--cc-glass-hi)); }
  .pin0 { grid-column: 2; width: 34px; height: 34px; border-radius: 50%; border: 0; padding: 0; cursor: pointer; display: grid; place-items: center;
    background: var(--cc-glass); backdrop-filter: blur(6px); color: #fff; --mdc-icon-size: 18px; }
  .pin0:hover { background: var(--cc-glass-hi); }
  /* HA's ha-icon is a block whose line box sets its glyph about 1 px low: a flex box of the glyph's size centres it */
  .play ha-icon, .pin0 ha-icon, .lb ha-icon, .pb ha-icon, .zb ha-icon, .hx ha-icon { display: flex; line-height: 0; }
  .play:focus-visible, .pin0:focus-visible, .lb:focus-visible, .pb:focus-visible, .zb:focus-visible { outline: 2px solid #fff; outline-offset: 2px; }
  .plbl { grid-column: 1; font-size: var(--fs-xs); font-weight: 500; text-shadow: 0 1px 3px rgba(0,0,0,0.8); font-variant-numeric: tabular-nums; }
  .ctr.off, .ctr.wake { display: flex; flex-direction: column; gap: 8px; font-size: var(--fs-sm); text-shadow: 0 1px 3px rgba(0,0,0,0.8); --mdc-icon-size: 40px; }
  .ctr.off ha-icon { color: rgba(255, 255, 255, 0.6); }
  .spin { width: 30px; height: 30px; border-radius: 50%; border: 3px solid rgba(255,255,255,0.25); border-top-color: #fff; animation: spin 1s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }

  /* Live: stop / continuous / sound / full screen, bottom left */
  .lbar { position: absolute; left: 10px; bottom: 10px; display: flex; gap: 2px; padding: 3px; border-radius: 19px;
    background: var(--cc-glass); backdrop-filter: blur(6px); }
  .lb { width: 32px; height: 32px; border-radius: 50%; border: 0; padding: 0; cursor: pointer; display: grid; place-items: center;
    background: transparent; color: #fff; --mdc-icon-size: 20px; }
  .lb:hover { background: rgba(255, 255, 255, 0.16); }
  .lb.on { background: color-mix(in srgb, var(--cc-accent) 70%, transparent); }
  .lb.rec ha-icon { color: color-mix(in srgb, var(--cc-live) 50%, #fff); }
  .lb.rec.on { background: color-mix(in srgb, var(--cc-live) 60%, transparent); }
  .lb.rec.on:hover { background: color-mix(in srgb, var(--cc-live) 75%, transparent); }
  .lb.rec:disabled, .lb.talk:disabled { cursor: default; opacity: 0.6; }
  .lb.talk .spin { width: 14px; height: 14px; border-width: 2px; }
  .lb.hold { touch-action: none; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
  .lb.rec.on ha-icon { color: #fff; }
  /* Live view buttons after a divider; a pressed one waiting for its second press carries an accent ring */
  .lsep { flex: none; width: 1px; margin: 6px 3px; background: rgba(255, 255, 255, 0.3); }
  .lb.lact.arm, .wfx.pwb.arm { background: color-mix(in srgb, var(--cc-accent) 55%, transparent); box-shadow: inset 0 0 0 2px #fff; }
  .lb.lact:disabled { cursor: default; opacity: 0.5; }
  /* With live view buttons the bar wraps upward inside the picture, clear of the pan/tilt and zoom controls */
  .lbar:has(.lact) { flex-wrap: wrap-reverse; max-width: calc(100% - 26px); }
  .has-ptz .lbar:has(.lact) { max-width: calc(100% - 156px); }
  @container (max-width: 339px) { .has-ptz .lbar:has(.lact) { max-width: calc(100% - 134px); } }
  .secs > .acts { left: auto; padding-left: 10px; background: linear-gradient(90deg, transparent, var(--cc-bg) 10px); }
  .chip.recc { gap: 5px; }
  /* Narrow pictures: the recording chip keeps its dot and seconds */
  @container (max-width: 359px) { .chip.recc .rw { display: none; } }

  /* Pan/tilt pad and zoom pill, bottom right, on every state; the pad works only while the live picture shows */
  .ptzw { position: absolute; right: 10px; bottom: 10px; display: flex; align-items: flex-end; gap: 8px; }
  .ptz { position: relative; width: 96px; height: 96px; border-radius: 50%; background: var(--cc-glass); backdrop-filter: blur(6px);
    box-shadow: inset 0 0 0 1px rgba(255,255,255,0.14); }
  .pb { position: absolute; width: 32px; height: 32px; border: 0; padding: 0; border-radius: 50%; cursor: pointer; display: grid; place-items: center;
    background: transparent; color: #fff; --mdc-icon-size: 24px; }
  .pb:hover:not(:disabled) { background: rgba(255, 255, 255, 0.16); }
  .pb:active:not(:disabled) { background: rgba(255, 255, 255, 0.28); }
  .pb:disabled, .zb:disabled { opacity: 0.35; cursor: default; }
  .ptz.off { background: rgba(18, 18, 18, 0.35); }
  .pb.up { left: 32px; top: 2px; } .pb.down { left: 32px; bottom: 2px; }
  .pb.left { left: 2px; top: 32px; } .pb.right { right: 2px; top: 32px; }
  .pb.hbtn { left: 34px; top: 34px; width: 28px; height: 28px; --mdc-icon-size: 16px; background: rgba(255,255,255,0.1); }
  .ptz .hub { position: absolute; left: 44px; top: 44px; width: 8px; height: 8px; border-radius: 50%; background: rgba(255,255,255,0.3); }
  .busy { animation: busy 0.9s ease-in-out infinite; }
  /* Presses waiting behind the running move */
  .qn { position: absolute; right: -2px; top: -2px; min-width: 14px; height: 14px; padding: 0 3px; box-sizing: border-box; border-radius: 7px;
    background: var(--cc-accent); color: var(--cc-on-accent); font: 600 10px/14px sans-serif; font-style: normal; text-align: center; pointer-events: none; }
  @keyframes busy { 50% { background: rgba(255, 255, 255, 0.3); } }
  .zp { display: flex; flex-direction: column; align-items: center; width: 34px; padding: 1px 0; border-radius: 17px;
    background: var(--cc-glass); backdrop-filter: blur(6px); box-shadow: inset 0 0 0 1px rgba(255,255,255,0.14); }
  .zb { width: 32px; height: 32px; border: 0; padding: 0; border-radius: 50%; cursor: pointer; display: grid; place-items: center;
    background: transparent; color: #fff; --mdc-icon-size: 20px; }
  .zb:hover:not(:disabled) { background: rgba(255, 255, 255, 0.16); }
  .zv { font-size: var(--fs-xs); font-weight: 600; line-height: 16px; font-variant-numeric: tabular-nums; }
  .zv.pend { opacity: 0.7; }
  .zp.zoomed .zv { color: color-mix(in srgb, var(--cc-accent) 55%, #fff); }
  .zr { display: flex; align-items: center; justify-content: center; gap: 1px; width: 30px; height: 22px; margin: 1px 0 2px; padding: 0;
    border: 0; border-top: 1px solid rgba(255,255,255,0.16); border-radius: 0 0 14px 14px; cursor: pointer; background: transparent; color: #fff;
    font: 600 10px/1 sans-serif; --mdc-icon-size: 12px; }
  .zr ha-icon { display: flex; width: 12px; height: 12px; line-height: 0; }
  .zr:hover { background: rgba(255, 255, 255, 0.16); }
  .zr:focus-visible { outline: 2px solid #fff; outline-offset: 1px; }
  /* Presets over the live picture: a row of thumbnails above the bar, sideways scrolling when they do not fit */
  .lpre { position: absolute; left: 10px; bottom: 54px; display: flex; gap: 6px; max-width: calc(100% - 180px); padding: 4px;
    overflow-x: auto; border-radius: 10px; background: var(--cc-glass); backdrop-filter: blur(6px); scrollbar-width: none; }
  .lp { position: relative; flex: none; width: 76px; aspect-ratio: 16 / 9; border: 0; padding: 0; border-radius: 6px; overflow: hidden; cursor: pointer;
    display: grid; place-items: center; background: rgba(255,255,255,0.12); color: #fff; --mdc-icon-size: 18px; }
  .lp img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
  .lp .pn { position: absolute; left: 3px; bottom: 3px; display: flex; align-items: center; gap: 2px; padding: 0 5px; height: 16px; border-radius: 8px;
    background: var(--cc-glass); color: #fff; font-size: 11px; font-weight: 600; --mdc-icon-size: 11px; }
  .lp .pn ha-icon { display: flex; width: 11px; height: 11px; line-height: 0; }
  .lp:hover { box-shadow: inset 0 0 0 2px rgba(255,255,255,0.6); }
  .lp.at { box-shadow: inset 0 0 0 2px var(--cc-accent); }
  .lp.busy { animation: none; box-shadow: inset 0 0 0 2px #fff; }
  .lp:focus-visible { outline: 2px solid #fff; outline-offset: 1px; }
  .lp { -webkit-touch-callout: none; user-select: none; -webkit-user-select: none; }
  .lp:is(:disabled, [aria-disabled=true]) { cursor: default; }
  .lp:is(:disabled, [aria-disabled=true]):not(.busy) { color: rgba(255,255,255,0.7); }
  .lp:is(:disabled, [aria-disabled=true]):not(.busy):hover { box-shadow: none; }
  .lp.add { grid-auto-flow: row; align-content: center; gap: 2px; background: rgba(255,255,255,0.08);
    box-shadow: inset 0 0 0 1px rgba(255,255,255,0.35); }
  .lp.add .pl { font-size: 11px; font-weight: 600; line-height: 13px; white-space: nowrap; }
  .lp.add .spin { width: 14px; height: 14px; border-width: 2px; }
  .lp.add ha-icon { display: flex; width: 18px; height: 18px; line-height: 0; }
  /* The question that replaces the row: Replace Pn / keep */
  .lpre.ask { align-items: center; gap: 6px; }
  .lpb { flex: none; display: flex; align-items: center; gap: 4px; height: 34px; min-width: 34px; padding: 0 10px; border: 0;
    border-radius: 6px; cursor: pointer; justify-content: center; background: rgba(255,255,255,0.14); color: #fff;
    font-size: 12px; font-weight: 600; white-space: nowrap; --mdc-icon-size: 16px; }
  .lpb ha-icon { display: flex; width: 16px; height: 16px; line-height: 0; }
  .lpb.pri { background: #fff; color: #111; }
  .lpb:hover { box-shadow: inset 0 0 0 2px rgba(255,255,255,0.6); }
  .lpb:focus-visible { outline: 2px solid #fff; outline-offset: 1px; }
  /* Full screen on a large display: the overlay controls grow with the picture */
  @container (min-width: 900px) { .crow, .lbar, .ptzw, .lpre, .toast, .wfx { zoom: 1.35; } }
  @container (max-width: 339px) { .crow > .chip.tr > span { display: none; } }
  .toast { position: absolute; left: 10px; top: 10px; display: flex; align-items: center; gap: 5px; max-width: calc(100% - 62px); height: 26px;
    padding: 0 10px 0 7px; border-radius: 13px; box-sizing: border-box; background: color-mix(in srgb, var(--cc-error) 85%, #000); color: #fff;
    font-size: var(--fs-xs); font-weight: 500; white-space: nowrap; box-shadow: 0 2px 8px rgba(0,0,0,0.35); --mdc-icon-size: 16px; }
  .toast ha-icon { display: flex; flex: none; width: 16px; height: 16px; line-height: 0; }
  .toast span { overflow: hidden; text-overflow: ellipsis; }
  .toast.ok { background: rgba(18, 18, 18, 0.82); }
  /* Narrow pictures: a smaller pad and bar so both fit side by side */
  @container (max-width: 339px) {
    .ptz { width: 80px; height: 80px; }
    .pb { width: 26px; height: 26px; --mdc-icon-size: 20px; }
    .pb.up { left: 27px; } .pb.down { left: 27px; } .pb.left, .pb.right { top: 27px; }
    .pb.hbtn { left: 28px; top: 28px; width: 24px; height: 24px; }
    .ptz .hub { left: 36px; top: 36px; }
    .zp { width: 30px; } .zb { width: 28px; height: 28px; }
    .lb { width: 28px; height: 28px; --mdc-icon-size: 18px; }
    .lbar, .ptzw { bottom: 8px; } .lbar { left: 8px; } .ptzw { right: 8px; gap: 6px; }
    .zr { width: 26px; } .lpre { left: 8px; bottom: 46px; max-width: calc(100% - 140px); } .lp { width: 64px; }
  }
  /* Live picture, every width and full screen: CTL_HIDE_MS after the last touch or click (class quiet) the controls,
     the battery chip and the scrim fade and the LIVE chip shrinks to its red dot; the REC chip and messages stay.
     Keyboard focus inside or a mouse resting on a shown control keeps them. */
  .lbar, .ptzw, .lpre, .crow > .chip, .wfx, .ovl::before { transition: opacity 0.25s; }
  .quiet:not(:has(:focus-visible, .lbar:hover, .ptzw:hover, .lpre:hover, button.chip:hover, .wfx:hover)) :is(.lbar:not(.talking), .ptzw, .lpre, .crow > .chip:not(.rec)),
  .quiet:not(:has(:focus-visible, .lbar:hover, .ptzw:hover, .lpre:hover, button.chip:hover, .wfx:hover)) .ovl::before,
  .quiet:not(.winfull, :fullscreen):not(:has(:focus-visible, .lbar:hover, .ptzw:hover, .lpre:hover, button.chip:hover, .wfx:hover)) .wfx { opacity: 0; pointer-events: none; }
  .quiet:not(:has(:focus-visible, .lbar:hover, .ptzw:hover, .lpre:hover, button.chip:hover, .wfx:hover)) .chip.live { padding: 0 9px; background: none; backdrop-filter: none; }
  .quiet:not(:has(:focus-visible, .lbar:hover, .ptzw:hover, .lpre:hover, button.chip:hover, .wfx:hover)) .chip.live > span { display: none; }
  .quiet:not(:has(:focus-visible, .lbar:hover, .ptzw:hover, .lpre:hover, button.chip:hover, .wfx:hover)) .chip.live .dot { box-shadow: 0 0 0 2px rgba(0, 0, 0, 0.35), 0 0 6px var(--cc-live); }
  /* alone on the picture the dot pulses less deep, so it stays clearly red */
  @media (prefers-reduced-motion: no-preference) { .quiet:not(:has(:focus-visible, .lbar:hover, .ptzw:hover, .lpre:hover, button.chip:hover, .wfx:hover)) .chip.live .dot { animation-name: dot-pulse; } }
  @keyframes dot-pulse { 50% { opacity: 0.7; } }

  /* Section tabs, the first level: a segmented control with equal widths and fixed labels, so a tab stays under
     the pointer */
  .secs { position: relative; display: flex; gap: 2px; margin: 8px 10px; padding: 2px; border-radius: 10px;
    background: var(--cc-track); container: secs / inline-size; }
  .sec { position: relative; flex: 1 1 0; display: flex; align-items: center; justify-content: center; gap: 6px; min-width: 0; height: 30px;
    padding: 0 8px; border: 0; border-radius: 8px; background: transparent; color: var(--cc-sub); font-size: var(--fs-sm); font-weight: 500;
    cursor: pointer; --mdc-icon-size: 18px; }
  .sec ha-icon { display: flex; flex: none; width: 18px; height: 18px; line-height: 0; }
  .sec span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .sec:hover { color: var(--cc-text); background: color-mix(in srgb, var(--cc-text) 6%, transparent); }
  .sec:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: -1px; }
  .sec.on { background: var(--cc-sel); color: var(--cc-text); font-weight: 600; }
  .sec.err { color: var(--cc-error-text); }
  @container secs (max-width: 219px) { .sec ha-icon { display: none; } }

  /* Settings rows: icon, name, status word and value; the control full width under it */
  .ctl-rows { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); align-items: start; gap: 4px 16px; padding: 0 10px 10px; }
  .row { display: grid; grid-template-columns: minmax(0, 1fr) auto; grid-template-areas: "name val" "ctl ctl";
    align-items: center; column-gap: 8px; padding: 2px 6px 4px; border-radius: 10px; border: 1px solid transparent; --ctl-accent: var(--cc-accent); }
  .row.staged { background: color-mix(in srgb, var(--cc-accent) 6%, transparent); --ctl-accent: var(--cc-accent); }
  .row.failed { border-color: var(--cc-error); }
  .rname { grid-area: name; display: flex; align-items: center; gap: 7px; min-width: 0; min-height: 26px; --mdc-icon-size: 18px; }
  .rname ha-icon { flex: none; color: var(--cc-sub); }
  .rn { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--fs-sm); line-height: 1.2; }
  .rsub { flex: none; font-size: var(--fs-xs); line-height: 1.2; color: var(--cc-sub); white-space: nowrap; }
  .rsub.err { color: var(--cc-error-text); font-weight: 500; }
  .rsub.warn { color: color-mix(in srgb, var(--cc-warn) 55%, var(--cc-text)); font-weight: 500; }
  .rval { grid-area: val; font-size: var(--fs-sm); font-weight: 500; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .row.staged .rval { color: var(--cc-accent-text); font-weight: 700; }
  .row.pending .rval { color: var(--cc-sub); font-style: italic; }
  .row.failed .rval { color: var(--cc-error-text); }
  .rctl { grid-area: ctl; position: relative; display: flex; align-items: center; height: 32px; min-width: 0; }
  .seg { display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; gap: 2px; width: 100%; height: 30px; padding: 2px;
    box-sizing: border-box; border-radius: 9px; background: var(--cc-track); }
  .opt { display: flex; align-items: center; justify-content: center; gap: 5px; min-width: 0; padding: 0 6px; border: 1px solid transparent;
    border-radius: 7px; background: transparent; color: var(--cc-sub); font-size: var(--fs-xs); cursor: pointer; --mdc-icon-size: 16px; }
  .opt.txt { padding: 0 2px; }
  .opt span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .opt:hover { color: var(--cc-text); background: color-mix(in srgb, var(--cc-text) 7%, transparent); }
  .opt:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: -1px; }
  .opt[aria-pressed="true"] { background: var(--cc-sel); color: var(--cc-text); font-weight: 500; }
  .row.staged .opt[aria-pressed="true"] { border-color: var(--cc-accent); color: var(--cc-accent-text); }
  /* Icon options show only their icon on narrow rows (the label stays in aria-label) */
  @container (max-width: 359px) { .seg .opt ha-icon:has(+ span) { display: none; } }
  .ctl-range { -webkit-appearance: none; appearance: none; display: block; width: 100%; height: 32px; margin: 0; background: transparent; cursor: pointer; --pos: 50%; }
  .ctl-range:focus { outline: none; }
  .ctl-range::-webkit-slider-runnable-track { height: 4px; border-radius: 2px;
    background: linear-gradient(to right, var(--ctl-accent) var(--pos), var(--cc-range) var(--pos)); }
  .ctl-range::-moz-range-track { height: 4px; border-radius: 2px; background: var(--cc-range); }
  .ctl-range::-moz-range-progress { height: 4px; border-radius: 2px; background: var(--ctl-accent); }
  .ctl-range::-webkit-slider-thumb { -webkit-appearance: none; width: 18px; height: 18px; margin-top: -7px;
    border: 2px solid var(--cc-bg); border-radius: 50%; background: var(--ctl-accent); box-shadow: 0 1px 3px var(--cc-shadow); }
  .ctl-range::-moz-range-thumb { width: 14px; height: 14px; border: 2px solid var(--cc-bg); border-radius: 50%; background: var(--ctl-accent); }
  .ctl-range:focus-visible::-webkit-slider-thumb { box-shadow: 0 0 0 3px color-mix(in srgb, var(--cc-accent) 45%, transparent); }
  .ghost { position: absolute; top: 50%; left: calc(9px + (100% - 18px) * var(--at)); width: 22px; height: 22px; margin: -11px 0 0 -11px;
    padding: 0; border: 0; background: transparent; cursor: pointer; z-index: 1; display: grid; place-items: center; }
  .ghost i { width: 10px; height: 10px; border-radius: 50%; background: color-mix(in srgb, var(--cc-text) 38%, var(--cc-bg)); }
  .ghost:focus-visible { outline: 2px solid var(--cc-accent); border-radius: 50%; }

  /* Group headings span the row grid */
  .ghead { grid-column: 1 / -1; display: flex; align-items: center; gap: 6px; padding: 8px 6px 0; color: var(--cc-sub);
    font-size: var(--fs-xs); font-weight: 600; --mdc-icon-size: 16px; }
  .ghead:first-child { padding-top: 0; }
  .ghead ha-icon { display: flex; width: 16px; height: 16px; line-height: 0; }
  /* A setting that does not apply now: greyed out, its reason in the status word */
  /* Names and values of a greyed row stay readable (secondary text); its icon and control are faded */
  .row.na .rn, .row.na .rval { color: var(--cc-dim); }
  .row.na .rctl, .row.na .rname ha-icon { opacity: 0.45; }
  .opt:disabled, .dd:disabled, .ctl-range:disabled { cursor: default; }
  .opt:disabled:hover { color: var(--cc-sub); background: transparent; }
  /* Dropdown: the value on a button, the list over the rows below (or above) */
  .row.ddopen { position: relative; z-index: 2; }
  .dd { display: flex; align-items: center; justify-content: space-between; gap: 6px; width: 100%; height: 30px; padding: 0 4px 0 10px;
    box-sizing: border-box; border: 1px solid var(--cc-field-line); border-radius: 9px; cursor: pointer;
    background: var(--cc-field); color: var(--cc-text); font-size: var(--fs-xs); font-weight: 500; --mdc-icon-size: 20px; }
  .dd span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .dd ha-icon { display: flex; flex: none; width: 20px; height: 20px; line-height: 0; color: var(--cc-sub); }
  .dd:hover:not(:disabled) { background: color-mix(in srgb, var(--cc-text) 9%, transparent); }
  .dd:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: -1px; }
  .row.staged .dd { border-color: var(--cc-accent); color: var(--cc-accent-text); font-weight: 600; }
  .ddl { position: absolute; left: 0; right: 0; top: calc(100% + 2px); z-index: 7; display: flex; flex-direction: column; gap: 4px;
    box-sizing: border-box; padding: 4px; overflow: hidden; border-radius: 10px; background: var(--cc-bg);
    box-shadow: 0 4px 16px var(--cc-shadow); border: 1px solid var(--cc-line); }
  .ddl.up { top: auto; bottom: calc(100% + 2px); }
  .ddq { flex: none; width: 100%; min-width: 0; height: 32px; box-sizing: border-box; padding: 0 10px; border: 1px solid var(--cc-field-line);
    border-radius: 7px; background: var(--cc-field); color: var(--cc-text); font: inherit; font-size: var(--fs-sm); }
  .ddq::placeholder { color: var(--cc-sub); opacity: 1; }
  .ddq:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: -1px; }
  .ddv { position: relative; flex: 1 1 auto; min-height: 0; display: flex; flex-direction: column; gap: 1px; overflow-x: hidden; overflow-y: auto;
    overscroll-behavior: contain; }
  .ddo { flex: none; display: flex; align-items: center; gap: 8px; width: 100%; min-width: 0; min-height: 32px; box-sizing: border-box; padding: 0 8px;
    border: 0; border-radius: 7px; cursor: pointer; background: transparent; color: var(--cc-text); font-size: var(--fs-sm); text-align: left;
    --mdc-icon-size: 16px; }
  .ddo span { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ddo:focus-visible span { white-space: normal; overflow-wrap: anywhere; padding: 6px 0; }
  .ddo[hidden], .ddnone[hidden] { display: none; }
  .ddnone { flex: none; padding: 8px; color: var(--cc-sub); font-size: var(--fs-sm); }
  .ddo:hover, .ddo:focus-visible { background: color-mix(in srgb, var(--cc-text) 8%, transparent); outline: none; }
  .ddo[aria-selected="true"] { font-weight: 600; background: var(--cc-sel-quiet); }
  .ddo .chk { display: flex; flex: none; width: 16px; height: 16px; line-height: 0; margin-left: auto; color: var(--cc-accent-text); }
  .row.ddrow .rval { display: none; }
  /* Switch rows: name and toggle on one line */
  .row.tgrow { grid-template-areas: "name val"; padding-bottom: 2px; }
  /* A dimmable light: its brightness and its toggle side by side */
  .lval { grid-area: val; display: flex; align-items: center; gap: 10px; }
  .ctl-rows > .row.tg1 { grid-column-start: 1; }
  .tgrow .rn, .rn { white-space: normal; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
  /* A narrow row shows a segment with long option texts as icons only (the text stays in aria-label and the value) */
  .row { container: srow / inline-size; }
  @container srow (max-width: 319px) { .seg.long .opt ha-icon:has(+ span) { display: none; } }
  @container srow (max-width: 239px) { .seg.long .opt ha-icon:has(+ span) { display: flex; } .seg.long .opt ha-icon + span { display: none; } }
  .tg { grid-area: val; position: relative; width: 36px; height: 20px; padding: 0; box-sizing: border-box; border: 1px solid var(--cc-sw-off-line);
    border-radius: 10px; cursor: pointer; background: var(--cc-sw-off); transition: background 0.15s; }
  .tg i { position: absolute; left: 2px; top: 2px; width: 14px; height: 14px; border-radius: 50%; background: var(--cc-sw-off-thumb);
    box-shadow: 0 1px 2px var(--cc-shadow); transition: left 0.15s; }
  .tg.on { background: var(--cc-sw-on); border-color: var(--cc-sw-on-line); }
  .tg.on i { left: 18px; background: var(--cc-sw-on-thumb); }
  .tg.unk i { left: 10px; opacity: 0.6; }
  .row.staged .tg { box-shadow: 0 0 0 2px var(--cc-accent); }
  .row.pending .tg { opacity: 0.6; }
  .row.failed .tg { box-shadow: 0 0 0 2px var(--cc-error); }
  .tg:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: 2px; }
  .tg:disabled { cursor: default; }
  .row.na .tg { opacity: 0.45; }

  .compact .ctl-rows { grid-template-columns: minmax(0, 1fr); }
  /* A controller and the settings that apply only in one of its states: full width, the dependents indented
     under it on a rule (they keep their place in every state, greyed when they do not apply) */
  .cgrp { grid-column: 1 / -1; display: grid; gap: 2px; }
  .deps { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); align-items: start; gap: 2px 16px;
    margin: 0 0 4px 15px; padding-left: 10px; border-left: 2px solid color-mix(in srgb, var(--cc-text) 14%, transparent); }
  .compact .deps { grid-template-columns: minmax(0, 1fr); }
  .dcap { grid-column: 1 / -1; padding: 0 6px; font-size: var(--fs-xs); line-height: 16px; color: var(--cc-sub); }
  .deps.on { border-left-color: color-mix(in srgb, var(--cc-accent) 55%, transparent); }
  .row.unsure { border-color: var(--cc-warn); }
  .row.unsure .rsub { color: color-mix(in srgb, var(--cc-warn) 55%, var(--cc-text)); font-weight: 500; }
  .rval.unrep { color: var(--cc-sub); font-weight: 400; }
  /* A segment shows its value itself; the value text stays when nothing is selected or only icons show */
  .row.segrow:not(.segunk) .rval { display: none; }
  @container srow (max-width: 319px) { .row.segrow.segicons .rval { display: inline; } }
  /* A slider without a value: the thumb only hints where it would start */
  .ctl-range.unk::-webkit-slider-thumb { opacity: 0.35; }
  .ctl-range.unk::-moz-range-thumb { opacity: 0.35; }
  /* Sub-tabs, the second level (Settings groups, History kinds): an underlined row inside the open section, smaller
     and without a track or filled segment; the open one in the accent text colour on a 2 px rule. Icons only on a
     narrow card except the open tab. */
  .stabs { grid-column: 1 / -1; display: flex; gap: 2px 0; margin: 0 0 6px; padding: 2px 0 0; container: stabs / inline-size; }
  .stab { position: relative; flex: 1 1 auto; display: flex; align-items: center; justify-content: center; gap: 4px; min-width: 0; height: 32px;
    padding: 0 8px; border: 0; border-radius: 6px 6px 0 0; background: transparent; color: var(--cc-sub); font-size: var(--fs-xs); font-weight: 400;
    cursor: pointer; box-shadow: inset 0 -1px 0 var(--cc-line); --mdc-icon-size: 16px; }
  .stab ha-icon { display: flex; flex: none; width: 16px; height: 16px; line-height: 0; }
  .stab span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .stab:hover { color: var(--cc-text); background: color-mix(in srgb, var(--cc-text) 5%, transparent); }
  .stab:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: -2px; }
  .stab.on { color: var(--cc-accent-text); font-weight: 600; box-shadow: inset 0 -2px 0 var(--cc-accent-text); flex: 1 0 auto; }
  .stab.err { color: var(--cc-error-text); }
  .stab.on.err { box-shadow: inset 0 -2px 0 var(--cc-error); }
  .tdot { position: absolute; top: 4px; right: 5px; width: 6px; height: 6px; border-radius: 50%; background: var(--cc-accent); display: none; }
  .stab.stg .tdot, .sec.stg .tdot { display: block; }
  .stab.err .tdot, .sec.err .tdot { display: block; background: var(--cc-error); }
  .stabs { flex-wrap: wrap; }
  /* More tabs than names fit (see _fitTabs): only the open tab named, or icons sharing the line */
  .stabs.fit1 .stab:not(.on) span { display: none; }
  .stabs.fit1 .stab:not(.on) { flex: 0 0 38px; padding: 0; }
  .stabs.fit2 .stab span, .stabs.fit2 .stab.on span { display: none; }
  .stabs.fit2 .stab, .stabs.fit2 .stab.on { flex: 1 1 0; min-width: 0; padding: 0; }
  .stabs.fit2 .stitle { display: block; }
  .stabs.swait { height: 34px; box-sizing: border-box; box-shadow: inset 0 -1px 0 var(--cc-line); }
  .ctl-rows .lwait { grid-column: 1 / -1; min-height: 120px; gap: 8px; }
  .stitle { display: none; flex: 1 0 100%; padding: 4px 6px 0; font-size: var(--fs-xs); font-weight: 600; color: var(--cc-sub); }
  @container stabs (max-width: 459px) { .stab:not(.on) span { display: none; } .stab:not(.on) { flex: 0 0 38px; padding: 0; } }
  @container stabs (max-width: 299px) { .stab span { display: none; } .stab, .stab.on { flex: 1 1 0; min-width: 0; padding: 0; } .stitle { display: block; } }
  /* Power readings: chips that open the reading's history */
  .pstats { grid-column: 1 / -1; display: flex; flex-wrap: wrap; gap: 4px 6px; padding: 2px 6px 4px; }
  .pst { display: flex; align-items: center; gap: 4px; height: 24px; padding: 0 8px 0 6px; border: 0; border-radius: 12px; cursor: pointer;
    background: color-mix(in srgb, var(--cc-text) 6%, transparent); color: var(--cc-text); font-size: var(--fs-xs); --mdc-icon-size: 15px; }
  .pst ha-icon { display: flex; width: 15px; height: 15px; line-height: 0; color: var(--cc-sub); }
  .pst:hover { background: color-mix(in srgb, var(--cc-text) 10%, transparent); }
  .pst:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: -1px; }
  .chip .sun { color: var(--cc-sun); }
  /* History: one scrolling row of saved stills, newest first; images load as they scroll into view */
  .hist { padding: 0 10px 12px; container: hist / inline-size; --ht-w: 120px; }
  .compact .hist { --ht-w: 104px; }
  /* A clock with an AM/PM marker needs wider tiles for "28.09 10:05 PM" */
  .hist.wide, .compact .hist.wide { --ht-w: 148px; }
  /* Loading and empty take the tile row's height */
  .hist > .hmsg { min-height: calc(var(--ht-w) * 9 / 16 + 4px); }
  /* History sub-tabs (the settings tabs' second-level look) and the Pictures / Videos filter on one line */
  .hbar { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
  .htabs { flex: 1 1 auto; min-width: 0; margin: 0; container: htabs / inline-size; }
  .hfilt { flex: none; display: flex; gap: 2px; padding: 2px; border-radius: 10px; background: var(--cc-track); }
  .hf { display: flex; align-items: center; gap: 3px; height: 30px; padding: 0 8px 0 6px; border: 0; border-radius: 8px; cursor: pointer;
    background: transparent; color: var(--cc-sub); font-size: var(--fs-xs); font-variant-numeric: tabular-nums; --mdc-icon-size: 16px; }
  .hf ha-icon { display: flex; width: 16px; height: 16px; line-height: 0; }
  .hf.on { background: var(--cc-sel); color: var(--cc-text); font-weight: 600; }
  .hf:not(.on) ha-icon { opacity: 0.6; }
  .hf[aria-disabled="true"] { cursor: default; }
  .hf:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: -1px; }
  .hf:hover:not(.on) { color: var(--cc-text); }
  /* Count buttons and Station's count and refresh share one width (counts up to 3 digits), so the sub-tab bar keeps
     its boxes when Station opens */
  .hf[data-hf], .hf.stc, .hf.srf { min-width: 54px; box-sizing: border-box; justify-content: center; }
  .hf.hday { min-width: 32px; justify-content: center; padding: 0 7px; }
  .hf.hdx { width: 26px; justify-content: center; padding: 0; }
  /* A set day fills the calendar; its date shows from 460 px (the tiles and rows carry dates). Under 380 px no ✕
     either (the calendar's Newest goes back), so the bar keeps its width */
  @container hist (max-width: 459px) { .hf.hday span { display: none; } }
  @container hist (max-width: 379px) { .hf.hdx { display: none; } }
  /* History calendar: a month over the History bar and list, right-aligned under the day button (upward from the list's
     bottom on the short local sub-tabs); the dot marks a day with history */
  .hist { position: relative; }
  .hcov { display: contents; }
  .hcal { position: absolute; top: 0; right: 10px; z-index: 5; width: min(300px, calc(100% - 20px)); box-sizing: border-box;
    display: grid; gap: 2px; padding: 4px; border-radius: 12px; background: var(--cc-bg); border: 1px solid var(--cc-line);
    box-shadow: 0 4px 16px var(--cc-shadow); color: var(--cc-text); }
  .hcal.up { top: auto; bottom: 4px; }
  .hch { display: flex; align-items: center; gap: 2px; height: 30px; }
  .hct { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; text-align: center;
    font-size: var(--fs-sm); font-weight: 600; }
  .hcn { flex: none; display: grid; place-items: center; width: 30px; height: 30px; padding: 0; border: 0; border-radius: 8px;
    background: transparent; color: var(--cc-text); cursor: pointer; --mdc-icon-size: 18px; }
  .hcn ha-icon { display: flex; width: 18px; height: 18px; line-height: 0; }
  .hcn.txt { width: auto; padding: 0 8px; font-size: var(--fs-xs); font-weight: 600; color: var(--cc-accent-text); }
  .hcn:disabled { color: var(--cc-line); cursor: default; }
  .hcw, .hcr { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); }
  .hcw span { height: 16px; line-height: 16px; text-align: center; font-size: var(--fs-xs); color: var(--cc-sub); }
  .hcd { position: relative; height: 24px; padding: 0; border: 0; border-radius: 8px; background: transparent; color: var(--cc-text);
    font-size: var(--fs-xs); font-variant-numeric: tabular-nums; cursor: pointer; }
  .hcd.today { box-shadow: inset 0 0 0 1px var(--cc-sub); }
  .hcd.on { background: var(--cc-sel); font-weight: 600; }
  .hcd.has::after, .hcdot { content: ''; width: 4px; height: 4px; border-radius: 50%; background: var(--cc-accent-text); }
  .hcd.has::after { position: absolute; left: calc(50% - 2px); bottom: 2px; }
  .hcd:disabled { color: color-mix(in srgb, var(--cc-text) 32%, transparent); cursor: default; }
  .hcd:hover:not(:disabled):not(.on), .hcn:hover:not(:disabled) { background: color-mix(in srgb, var(--cc-text) 8%, transparent); }
  .hcd:focus-visible, .hcn:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: -2px; }
  .hcf { display: flex; align-items: center; gap: 6px; height: 18px; padding: 0 6px; overflow: hidden; white-space: nowrap;
    font-size: var(--fs-xs); color: var(--cc-sub); }
  .hcf .hcdot { flex: none; width: 6px; height: 6px; }
  .hcf .spin.sm { flex: none; width: 10px; height: 10px; }
  /* The browser's date picker where HA's is not loaded: opened over the day button, never shown itself */
  .hdn { position: fixed; width: 1px; height: 1px; padding: 0; border: 0; opacity: 0; pointer-events: none; }
  @container htabs (max-width: 359px) { .htabs .stab:not(.on) span { display: none; } .htabs .stab:not(.on) { flex: 0 0 38px; padding: 0; } }
  /* Narrow: tighter filter buttons and sub-tab icons, so the day button fits beside them */
  @container hist (max-width: 359px) { .hf { padding: 0 5px 0 4px; } .hf.hday { min-width: 28px; padding: 0 4px; } .htabs .stab:not(.on) { flex-basis: 32px; } }
  @container hist (max-width: 299px) { .hbar { flex-wrap: wrap; } .hfilt { margin-left: auto; } .htabs { flex-basis: 100%; } }
  .ht.vid .hph { position: absolute; inset: 0; display: grid; place-items: center; color: var(--cc-sub); --mdc-icon-size: 28px; }
  .ht .hvb { position: absolute; right: 4px; top: 4px; width: 20px; height: 20px; border-radius: 50%; display: grid; place-items: center;
    background: var(--cc-glass); color: #fff; --mdc-icon-size: 14px; }
  .ht .hvb ha-icon { display: flex; width: 14px; height: 14px; line-height: 0; }
  /* A history video keeps its own controls: the overlay lets presses through except on its chip and close button */
  .hvid { object-fit: contain; background: #000; }
  .ovl.hvo { pointer-events: none; }
  .pic.rplay .over { pointer-events: none; }
  .ovl.hvo::before { display: none; }
  .ovl.hvo > * { pointer-events: auto; }
  .hstrip { display: grid; grid-auto-flow: column; grid-auto-columns: var(--ht-w); gap: 8px; overflow-x: auto; overscroll-behavior-x: contain;
    scroll-snap-type: x proximity; padding-bottom: 4px; scrollbar-width: thin; }
  .ht { position: relative; aspect-ratio: 16 / 9; border: 0; padding: 0; border-radius: 8px; overflow: hidden; cursor: pointer; scroll-snap-align: start;
    background: color-mix(in srgb, var(--cc-text) 10%, var(--cc-bg)); }
  .ht img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; user-select: none; }
  .ht .hl { position: absolute; left: 4px; bottom: 4px; display: flex; align-items: center; gap: 3px; max-width: calc(100% - 8px); height: 18px; padding: 0 6px 0 4px;
    box-sizing: border-box; border-radius: 9px; background: var(--cc-glass); color: #fff; font-size: var(--fs-xs); font-weight: 600;
    font-variant-numeric: tabular-nums; white-space: nowrap; --mdc-icon-size: 12px; }
  .ht .hl span { overflow: hidden; text-overflow: ellipsis; }
  .ht .hl ha-icon { display: flex; flex: none; width: 12px; height: 12px; line-height: 0; }
  .ht:hover { box-shadow: inset 0 0 0 2px color-mix(in srgb, var(--cc-accent) 60%, transparent); }
  .ht.on { box-shadow: 0 0 0 2px var(--cc-accent); }
  .ht:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: 2px; }
  .hmsg { min-height: 63px; display: grid; place-items: center; color: var(--cc-sub); font-size: var(--fs-sm); }
  /* Show more: the strip's last tile, same size as a picture tile */
  .hmore { aspect-ratio: 16 / 9; border: 0; padding: 0; border-radius: 8px; cursor: pointer; scroll-snap-align: start; display: grid;
    place-content: center; justify-items: center; gap: 2px; background: color-mix(in srgb, var(--cc-text) 6%, var(--cc-bg)); color: var(--cc-text);
    font: inherit; font-size: var(--fs-xs); font-weight: 600; --mdc-icon-size: 20px; }
  .hmore ha-icon { display: flex; width: 20px; height: 20px; line-height: 0; color: var(--cc-accent-text); }
  .hmore:hover { background: color-mix(in srgb, var(--cc-text) 12%, var(--cc-bg)); }
  .hmore:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: 2px; }
  /* Station: a list of fixed height (loading, error, empty and rows alike), rows scroll inside it */
  .hf.stc { cursor: default; padding: 0 4px; }
  /* As wide as a filter button, so the sub-tab bar keeps its width when Station opens */
  .hf.srf { padding: 0; }
  /* Narrow: counts up to 2 digits keep the width */
  @container hist (max-width: 359px) { .hf[data-hf], .hf.stc, .hf.srf { min-width: 42px; } }
  .hf.ld ha-icon { animation: spin 1s linear infinite; }
  .slist { height: 176px; overflow-y: auto; overscroll-behavior: contain; display: grid; align-content: start; gap: 2px; scrollbar-width: thin; }
  .slist.msg { align-content: stretch; }
  .slist .hmsg { display: flex; align-items: center; justify-content: center; gap: 8px; padding: 0 12px; text-align: center; --mdc-icon-size: 18px; }
  .srow { display: grid; grid-template-columns: 64px minmax(0, 1fr) auto auto; align-items: center; gap: 4px 8px; min-height: 44px; padding: 3px 4px;
    border-radius: 8px; }
  .srow.on { background: var(--cc-sel-quiet); }
  .sth { position: relative; width: 64px; aspect-ratio: 16 / 9; border-radius: 6px; overflow: hidden; display: grid; place-items: center;
    background: color-mix(in srgb, var(--cc-text) 10%, var(--cc-bg)); color: var(--cc-sub); --mdc-icon-size: 18px; }
  .sth img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; user-select: none; }
  .sth img:not([src]) { visibility: hidden; }
  .stx { display: grid; gap: 2px; min-width: 0; }
  .sl1, .sl2 { display: flex; align-items: center; gap: 6px; min-width: 0; white-space: nowrap; font-variant-numeric: tabular-nums; }
  .sl1 { font-size: var(--fs-sm); line-height: 1.25; }
  .swhen { min-width: 0; overflow: hidden; text-overflow: ellipsis; font-weight: 500; }
  .sdur { flex: none; color: var(--cc-sub); }
  .sl2 { font-size: var(--fs-xs); line-height: 18px; color: var(--cc-sub); }
  .skind { display: inline-flex; align-items: center; gap: 3px; min-width: 0; height: 18px; padding: 0 6px 0 4px; border-radius: 9px;
    background: color-mix(in srgb, var(--cc-text) 7%, transparent); color: var(--cc-text); --mdc-icon-size: 12px; }
  .skind ha-icon { display: flex; flex: none; width: 12px; height: 12px; line-height: 0; color: var(--cc-sub); }
  .skind span { overflow: hidden; text-overflow: ellipsis; }
  .sst { flex: none; }
  /* A refused Save's remedy: the row's full width, wrapped */
  .snote { grid-column: 1 / -1; font-size: var(--fs-xs); line-height: 1.3; color: var(--cc-error-text); white-space: normal; }
  /* Show more: the station list's last row */
  .srow.smore { display: block; min-height: 0; }
  .smb { width: 100%; height: 36px; display: flex; align-items: center; justify-content: center; gap: 6px; border: 0; border-radius: 8px;
    cursor: pointer; background: color-mix(in srgb, var(--cc-text) 6%, transparent); color: var(--cc-text); font: inherit; font-size: var(--fs-sm);
    font-weight: 500; --mdc-icon-size: 18px; }
  .smb ha-icon { display: flex; width: 18px; height: 18px; line-height: 0; color: var(--cc-accent-text); }
  .smb:hover:not([aria-disabled="true"]) { background: color-mix(in srgb, var(--cc-text) 12%, transparent); }
  .smb[aria-disabled="true"] { cursor: progress; }
  .smb:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: -2px; }
  .sst.ok { color: var(--cc-accent-text); font-weight: 500; }
  .sb { width: 34px; height: 34px; border: 0; padding: 0; border-radius: 50%; cursor: pointer; display: grid; place-items: center;
    background: color-mix(in srgb, var(--cc-text) 7%, transparent); color: var(--cc-text); --mdc-icon-size: 18px; }
  .sb ha-icon { display: flex; width: 18px; height: 18px; line-height: 0; }
  .sb:hover:not(:disabled):not([aria-disabled="true"]) { background: color-mix(in srgb, var(--cc-text) 13%, transparent); }
  .sb:disabled { opacity: 0.4; cursor: default; }
  .sb[aria-disabled="true"] { cursor: progress; }
  .sb:focus-visible { outline: 2px solid var(--cc-accent); outline-offset: 1px; }
  .mi:disabled { cursor: default; color: var(--cc-sub); }
  .mi:disabled:hover { background: transparent; }
  .spin.sm { width: 14px; height: 14px; border-width: 2px; border-color: color-mix(in srgb, var(--cc-text) 22%, transparent); border-top-color: var(--cc-text); }
  @container hist (max-width: 299px) { .srow { grid-template-columns: 44px minmax(0, 1fr) auto auto; gap: 4px 6px; } .sth { width: 44px; }
    .sb { width: 30px; height: 30px; } .sl2 { gap: 4px; } }
  /* Very narrow: no thumbnail, the text and both buttons keep their room */
  @container hist (max-width: 259px) { .srow { grid-template-columns: minmax(0, 1fr) auto auto; } .sth { display: none; } }
  .hview { z-index: 0; background: #111; }
  .chip.hchip { max-width: calc(100% - 58px); }
  .chip.hchip.hm2 { max-width: calc(100% - 94px); }
  .hx.hm { right: 46px; }
  .plbl.rend { max-width: 80cqw; text-align: center; }
  .hx { position: absolute; right: 10px; top: 10px; width: 26px; height: 26px; border: 0; padding: 0; border-radius: 50%; cursor: pointer;
    display: grid; place-items: center; background: var(--cc-glass); backdrop-filter: blur(6px); color: #fff; --mdc-icon-size: 16px; }
  .hx:hover { background: var(--cc-glass-hi); }
  .hx:focus-visible { outline: 2px solid #fff; outline-offset: 2px; }
  .compact .mi { min-height: 32px; }
  @media (prefers-reduced-motion: reduce) { .still, .tg, .tg i, .lbar, .ptzw, .lpre, .crow > .chip, .ovl::before { transition: none; } .chip.rec .dot, .busy, .spin, .hf.ld ha-icon { animation: none; } }
`;

// ================== EDITOR ==================
const EDITOR_SCHEMA = [
  { name: 'entity', selector: { entity: { filter: [{ domain: 'camera', integration: DOMAIN }] } } },
  { name: 'entities', selector: { entity: { multiple: true, filter: [{ domain: 'camera', integration: DOMAIN }] } } },
  { name: 'name', selector: { entity_name: {} }, context: { entity: 'entity' } },
  { name: 'picture', selector: { select: { mode: 'dropdown', options: [
    { value: 'auto', label: 'Auto (portrait for a portrait camera)' }, { value: 'landscape', label: 'Landscape (16:9)' }, { value: 'portrait', label: 'Portrait' }] } } },
  { name: 'show_header', selector: { boolean: {} } },
  { name: 'show_history', selector: { boolean: {} } },
  { name: 'show_settings', selector: { boolean: {} } },
  { name: 'show_event', selector: { boolean: {} } },
  { name: 'show_controls', selector: { boolean: {} } },
  { name: 'tap_to_live', selector: { boolean: {} } },
  { name: 'double_tap_fullscreen', selector: { boolean: {} } },
  { name: 'digital_zoom', selector: { boolean: {} } },
  { name: 'auto_live', selector: { select: { mode: 'dropdown', options: [
    { value: 'off', label: 'Off: start by hand' }, { value: 'timed', label: 'Timed live view' }, { value: 'continuous', label: 'Continuous live view' }] } } },
  { name: 'live_on_detection', selector: { boolean: {} } },
  { name: 'live_seconds', selector: { number: { min: 30, max: 900, step: 10, mode: 'box', unit_of_measurement: 's' } } },
  { name: 'camera_switch', selector: { entity: { multiple: true, filter: [{ domain: 'switch' }] } } },
  { name: 'live_buttons', selector: { entity: { multiple: true, filter: [{ domain: LACT_DOMAINS }] } } },
  { name: 'history_folder', selector: { text: {} } },
  { name: 'layout', selector: { select: { mode: 'dropdown', options: [
    { value: 'auto', label: 'Auto (compact below 400 px)' }, { value: 'compact', label: 'Compact' }, { value: 'regular', label: 'Regular' }] } } },
];
const EDITOR_LABELS = { entity: 'Camera', entities: 'More cameras', picture: 'Picture shape', show_header: 'Header',
  show_history: 'History', show_settings: 'Settings', show_event: 'Still chip on the picture',
  show_controls: 'Controls on the picture',
  tap_to_live: 'Tap the picture: live view on or off', double_tap_fullscreen: 'Double tap the picture: full screen',
  digital_zoom: 'Zoom the picture', live_buttons: 'Live view buttons', camera_switch: 'Camera on/off button on the still', name: 'Name', history_folder: 'History folder', auto_live: 'Start live view when the dashboard opens', live_on_detection: 'Start live view on detection or ring', live_seconds: 'Live view length', layout: 'Layout',
  settings_include: 'Settings to add', settings_exclude: 'Hidden settings', settings_groups: 'Settings tabs' };
// Settings tabs as HA's reorderable multi-select: a chip per shown tab (drag to reorder, ✕ to hide), the rest to add.
// Options: the camera's layout sections, More, and any listed id the layout lacks (kept, never dropped from the list).
const tabsField = (secs, cfg) => {
  const opts = [...secs.map(x => ({ value: x.id, label: x.heading })), { value: MORE_TAB[0], label: 'More settings' }];
  [].concat((cfg && cfg.settings_groups) || []).map(String).forEach((id) => {
    if (!opts.some(o => o.value === id)) opts.push({ value: id, label: `${id} (not on this camera)` });
  });
  return { name: 'settings_groups', selector: { select: { multiple: true, reorder: true, options: opts } } };
};
const EDITOR_HELPERS = {
  entities: 'With more than one camera, the name opens a list to switch cameras; history and settings follow. Name and history folder apply to the first camera',
  picture: 'Auto takes the shape of the camera\'s picture (a portrait doorbell shows upright); portrait shows the whole picture, at most 80 % of the screen high',
  show_header: 'Name, status and the camera menu; off with History and Settings off leaves the picture alone. Several cameras: the name moves onto the picture',
  show_event: 'Off: no chip saying what the still is (Event · 5 min ago, Snapshot), for room on a narrow tile; the name, live, recording and battery chips stay',
  show_controls: 'Off: no buttons on the picture (play, live view bar, full screen, pan/tilt, zoom, presets) for a clean tile; full screen still shows them; the camera on/off button, the chips and messages stay. Combine with the tap options below',
  tap_to_live: 'A tap on the picture starts a timed live view or stops the running one',
  double_tap_fullscreen: 'A double tap on the picture enters or leaves full screen; a single tap then acts a quarter second later',
  digital_zoom: 'Pinch with two fingers, or Ctrl + mouse wheel, to enlarge the picture up to 4x and drag to look around; back to 1x when live view starts or stops and on leaving full screen. The camera itself does not move',
  live_buttons: 'Buttons on the live view bar, e.g. a door lock (Open or Unlock) for a doorbell, a gate, a light, a script; each needs a second press within 4 s',
  camera_switch: 'The switch that turns the camera on or off, one per camera: a button on the still, not during live view; needs a second press within 4 s. The list shows the switches of the card\'s cameras; YAML takes any switch',
  history_folder: 'The camera\'s folder under Media › eufy_home_security; only when the camera was renamed after its stills were saved',
  auto_live: 'Wakes the camera on every opening: costs battery',
  live_on_detection: 'Starts timed live view when the camera detects motion, a person, a vehicle or a pet, or the doorbell rings, while the card is shown. Wakes the camera on every detection and ring: costs battery',
  settings_include: 'Settings shows the camera\'s settings by section; entities named here join them (a guard-mode action or delay under Modes, an entity in no section under More)',
  settings_exclude: 'Controls of the camera to leave out of Settings',
  settings_groups: 'Tabs in Settings, in this order: drag to reorder, remove a tab to hide it with its settings. While this list differs from the default, a section the integration adds later stays hidden; removing every tab shows them all again',
  live_seconds: `A started live view ends after this (default ${LIVE_S} s); the ∞ button keeps it running until stopped`,
};

// The schema with the settings pickers limited to the chosen camera's selects, numbers and switches; the tabs field
// once the camera's layout is known (`secs`)
const editorSchema = (hass, entity, secs, cfg) => {
  const reg = (hass && hass.entities) || {};
  const devs = new Set(camList({ ...(cfg || {}), entity }).map(id => reg[id] && reg[id].device_id).filter(Boolean));
  const ids = Object.values(reg).filter(e => devs.has(e.device_id) && ROW_DOMAINS.includes(e.entity_id.split('.')[0]))
    .map(e => e.entity_id).sort();
  const tabs = secs ? [tabsField(secs, cfg)] : [];
  // The cameras' own switches, and any other already in the config; every switch where the cameras have none
  const own = ids.filter(id => id.startsWith('switch.'));
  const sw = own.length ? [...new Set([...own, ...switchList(cfg && cfg.camera_switch)])] : [];
  const tk = `|${sw.join()}${secs ? `|${tabs[0].selector.select.options.map(o => o.value).join()}` : ''}`;
  const base = EDITOR_SCHEMA.map(f => (f.name === 'camera_switch' && sw.length ? { name: f.name, selector: { entity: { multiple: true, include_entities: sw } } } : f));
  if (!ids.length) return { key: tk, schema: [...base, ...tabs] };
  const pick = name => ({ name, selector: { entity: { multiple: true, include_entities: ids } } });
  return { key: ids.join(',') + tk, schema: [...base, pick('settings_include'), pick('settings_exclude'), ...tabs] };
};

class EufyCameraCardEditor extends HTMLElement {
  setConfig(config) { this._config = { ...config }; if (this._form) { this._schema(); this._form.data = this._data(); } }
  // The chosen camera's layout sections (null until known), asked again when the device or its entity set changes
  _secs() {
    const h = this._hass, reg = (h && h.entities) || {};
    const me = this._config && reg[camList(this._config)[0]];
    const dev = me && me.device_id;
    if (!dev || !h.callWS) return null;
    const key = `${dev}|${deviceKey(reg, dev)}`;
    if (!this._lay || this._lay.key !== key) {
      const cur = this._lay = { key, secs: this._lay && this._lay.key.split('|')[0] === dev ? this._lay.secs : null };
      Promise.resolve().then(() => h.callWS({ type: LAYOUT_WS, device_id: dev })).then((r) => {
        if (this._lay !== cur) return;
        cur.secs = layoutSections(r);
        if (this._form) { this._schema(); this._form.data = this._data(); }
      }, () => {});
    }
    return this._lay.secs;
  }
  _schema() {
    const s = editorSchema(this._hass, this._config && camList(this._config)[0], this._secs(), this._config);
    if (s.key !== this._schemaKey || !this._form.schema) { this._schemaKey = s.key; this._form.schema = s.schema; }
  }
  // auto_live: true is the YAML short form of 'timed'; no settings_groups shows every section in the layout's order;
  // show_* and digital_zoom default on, picture auto; the on/off options shown as true when set
  _data() {
    const d = { ...(this._config || {}) };
    if (d.auto_live === true) d.auto_live = 'timed';
    ['live_on_detection', 'tap_to_live', 'double_tap_fullscreen'].forEach((k) => { if (d[k]) d[k] = true; });
    ['header', 'history', 'settings', 'event', 'controls'].forEach((k) => { if (d[`show_${k}`] === undefined) d[`show_${k}`] = true; });
    if (d.digital_zoom === undefined) d.digital_zoom = true;
    if (typeof d.camera_switch === 'string') d.camera_switch = [d.camera_switch];
    if (!PICTURE_MODES.includes(d.picture)) d.picture = 'auto';
    const secs = this._lay && this._lay.secs;
    const v = d.settings_groups;
    if (secs) d.settings_groups = v === undefined || v === null ? shownTabs(null, secs) : [...new Set([].concat(v).map(String))];
    return d;
  }
  set hass(hass) {
    this._hass = hass;
    if (!this._form) {
      const root = this.shadowRoot || this.attachShadow({ mode: 'open' });
      this._form = document.createElement('ha-form');
      this._form.computeLabel = s => EDITOR_LABELS[s.name] || s.name;
      this._form.computeHelper = s => EDITOR_HELPERS[s.name];
      this._form.addEventListener('value-changed', (ev) => {
        ev.stopPropagation();
        const next = { ...this._config };
        Object.entries(ev.detail.value || {}).forEach(([k, v]) => {
          if (k === 'type') return;
          // Untouched, the key stays as written (a YAML [] too); the layout's order with every tab, or no tab left,
          // drops it (every tab shows)
          if (k === 'settings_groups') {
            const secs = this._lay && this._lay.secs;
            if (!secs) return;
            const list = [...new Set([].concat(v || []).map(String))];
            if (list.join() === this._data().settings_groups.join()) return;
            if (!list.length || list.join() === shownTabs(null, secs).join()) delete next[k]; else next[k] = list;
            return;
          }
          // One switch stays the plain id
          if (k === 'camera_switch' && Array.isArray(v) && v.length === 1) { next[k] = v[0]; return; }
          if (v === '' || v === undefined || v === null || (Array.isArray(v) && !v.length) || (k === 'layout' && v === 'auto') || (k === 'picture' && v === 'auto') || ((/^show_/.test(k) || k === 'digital_zoom') && v === true) || (k === 'auto_live' && v === 'off') || (k === 'live_seconds' && v === LIVE_S) || (['live_on_detection', 'tap_to_live', 'double_tap_fullscreen'].includes(k) && !v)) delete next[k]; else next[k] = v;
        });
        this._config = next;
        this.dispatchEvent(new CustomEvent('config-changed', { detail: { config: next }, bubbles: true, composed: true }));
      });
      root.appendChild(this._form);
    }
    this._form.hass = hass;
    this._schema();
    this._form.data = this._data();
  }
}

if (!customElements.get('eufy-camera-card-editor')) customElements.define('eufy-camera-card-editor', EufyCameraCardEditor);
if (!customElements.get('eufy-camera-card')) customElements.define('eufy-camera-card', EufyCameraCard);
window.customCards = window.customCards || [];
if (!window.customCards.some(c => c.type === 'eufy-camera-card')) {
  window.customCards.push({ type: 'eufy-camera-card', name: 'eufy camera',
    description: 'Still until started, timed or continuous live view, pan/tilt/zoom, presets, history and the camera\'s settings (staged); one or several cameras', preview: false });
}
console.info(`%c eufy-camera-card %c ${CARD_VERSION} `, 'background:#273a60;color:#fff', 'background:#ddd;color:#000');
