# eufy-camera-card

A card for one or several eufy cameras (`eufy_home_security` integration). It shows the camera's still until live
view is started, pan/tilt/zoom and presets on the picture for cameras that have them, a record button, its saved
history and the recordings on its HomeBase, and the camera's settings. With several cameras a list on the name
switches between them.

## Install

The card comes with the integration; there is nothing to download or copy.

- The integration serves it at `/eufy_home_security/eufy-camera-card.js` and, with dashboard resources in
  storage mode (the default), keeps one resource for it, `…/eufy-camera-card.js?v=<hash>`. The hash is the
  file's own, so an integration update reloads the card in every browser.
- Add it: edit a dashboard → **Add card** → **eufy camera**, or a card with `type: custom:eufy-camera-card`.
- Resources in YAML mode (`lovelace: resource_mode: yaml`): add it once yourself:

  ```yaml
  lovelace:
    resources:
      - url: /eufy_home_security/eufy-camera-card.js
        type: module
  ```

- After an update the HA companion app can keep the old card until its cache is cleared
  (**Settings → Companion app → Debugging → Reset frontend cache**).

## Options

Every option is also in the card editor.

```yaml
type: custom:eufy-camera-card
entity: camera.front_door        # the eufy camera entity
entities:                        # optional: more cameras; the name opens a list to switch between them
  - camera.backyard
name: Front door                 # optional: the header name (default: the camera's name)
picture: auto                    # optional: auto | landscape | portrait
show_header: true                # optional: false hides the header (name, status, camera menu)
show_history: true               # optional: false hides History
show_settings: true              # optional: false hides Settings
show_event: true                 # optional: false hides the still's chip on the picture (Event · 5 min ago)
show_controls: true              # optional: false leaves the buttons off the picture in the card (a clean tile)
tap_to_live: true                # optional: a tap on the picture starts or stops live view (default off)
double_tap_fullscreen: true      # optional: a double tap on the picture enters or leaves full screen (default off)
digital_zoom: false              # optional: false turns off pinch / Ctrl + wheel zoom of the picture (default on)
live_buttons:                    # optional: buttons on the live view bar (lock, cover, button, input_button, script, scene, switch, light)
  - lock.front_door
camera_switch: switch.front_door_camera  # optional: a camera on/off button on the still (one switch, or a list with one per camera)
live_seconds: 120                # optional: length of a started live view (default 120 s)
auto_live: timed                 # optional: start live view when the dashboard opens: timed | continuous (true = timed)
live_on_detection: true         # optional: timed live view on a detection or a doorbell ring (default off)
history_folder: Front_door       # optional: another history folder to list (files saved before a rename)
layout: auto                     # optional: auto | compact | regular
settings_include:                # optional: more of the camera's entities in Settings (entity ids)
  - switch.front_door_status_led
settings_exclude:                # optional: controls to leave out of Settings (entity ids)
  - switch.front_door_silent_firmware_updates
settings_groups:                 # optional: Settings tabs to show, in this order (default: all, in the integration's order)
  - detection
  - picture
  - more
```

- `auto_live` wakes the camera every time the card is shown (dashboard opened, view entered, tab shown again),
  so it costs battery. Stop holds until the next showing.
- `live_on_detection` starts a timed live view (`live_seconds`) when one of the shown camera's detection sensors (person, vehicle, pet, motion) turns on or the doorbell rings while the card is shown: its view open, the browser tab or app in front, the card not hidden. A doorbell without detection sensors starts on a ring alone. A detection or ring that came while the card was not shown does not start it, and a ring starts it only within a minute of the press (while the card reads `Ringing`): a ring the dashboard receives later, after the browser or app reconnects, does not. Stop holds until every detection sensor is off; a Stop during a ring-started view also holds against a detection that turns on within a minute of that ring, and the next ring starts it again. Every start wakes the camera, so it costs battery. A card scrolled out of sight on the open view counts as shown.
- `show_controls: false` leaves every button off the picture in the card: play and ∞, the live view bar (Stop, ∞,
  Record, sound, presets and the `live_buttons`), the preset row, the pan/tilt pad, the zoom pill and the
  full-screen button. The camera's on/off button stays on the still when `camera_switch` is set, as do the chips
  (status, `● LIVE`, name, battery, `● REC`) and messages; the header menu (when shown) still offers live view,
  record and, during live view, full screen. Full screen (a double tap with `double_tap_fullscreen`, or the header
  menu) shows the controls again, pan/tilt, zoom and presets included, as with `show_controls: true`; leaving full
  screen hides them again. Together with `show_header`, `show_history` and `show_settings` off the card is a bare
  picture for a wall tablet.
- `show_event: false` hides the chip that says what the still is, at the top left of the picture:
  `Event · 5 min ago`, or `Snapshot` after a live view. It gives a narrow tile room for the camera's name chip
  (shown when the header is off), which then takes the freed width. The other chips stay: `● LIVE`, `● REC`, the
  name, the battery and `No still yet` (which explains an empty picture), as does the chip of a picture opened from
  History. It applies in full screen too; the header's status line (with the latest detection or ring) is not
  affected.
- `tap_to_live` and `double_tap_fullscreen` act on a tap on the picture itself (not on a chip or button), with or
  without the controls. A tap starts a timed live view (`live_seconds`) or stops the running one, as the play and Stop
  buttons do; on a camera without live video, or over a picture opened from History, it does nothing. A double tap
  enters or leaves full screen (where the browser offers no full screen, the picture fills the app's window), except
  over a picture opened from History in the card; with `double_tap_fullscreen` set, a single tap acts only after a
  quarter second, so the first tap of a double tap never starts or stops live view. A press that moves, or one with
  two fingers, is no tap. With the controls shown, a tap that brings faded controls back does only that; without
  `tap_to_live` a tap hides them as before. With `tap_to_live` and `show_controls: false` the picture in the card is
  also a keyboard button: Tab to it, Enter or Space starts or stops live view (in full screen the buttons are back).
- `digital_zoom` (on unless set to `false`): see Zoom on the picture below.
- `layout: auto` switches to the compact layout (one column of settings rows) below 400 px card width.
- Without `history_folder` the card lists the folder the integration writes the camera's files to: its name, plus
  the serial's last 4 when two cameras of one account have names that come out the same (see
  [Event history](usage.md#event-history)).
  `history_folder` is needed only when the camera was renamed after its files were saved.
- Colours come from the HA theme, light or dark: tabs, switches, sliders and fields use HA's own control
  colours. The controls drawn over the picture stay white on dark glass.
- `<role>_entity` keys override an entity the card finds on the camera's device (`zoom_entity`,
  `battery_entity`, `panLeft_entity`, …).
- `entities`: the cameras after `entity` (or all of them, without `entity`). With two or more, the name in the
  header is a list of the cameras; the picture, live view, History and Settings follow the chosen one. Choosing
  another camera ends a running live view and drops changes not yet Set; writes already sent (a Set, a saved
  view, a recording) finish on the camera they were for, without marks or messages on the chosen one;
  `auto_live` starts the chosen camera's view. `name`, `history_folder` and the `<role>_entity` keys apply to
  the first camera only; the other cameras use their own entity names, history folders and the entities of
  their own devices. Every other option applies to every camera of the card: `picture`, `show_header` /
  `show_history` / `show_settings` / `show_event` / `show_controls`, `tap_to_live`, `double_tap_fullscreen`,
  `layout`, `live_seconds`, `auto_live`, `live_on_detection`, `live_buttons` (the same buttons on each camera's live view
  bar), `camera_switch` (each camera shows the switch of its own device) and `settings_include` /
  `settings_exclude` / `settings_groups` (an entity id there only matters on the camera whose device it belongs to).
  The card starts at the first camera when the page loads. In full screen the list is a name chip on
  the picture, after the `● LIVE` chip, and a running
  live view goes on with the chosen camera; the controls stay up while the list is open.
- `show_header`, `show_history`, `show_settings`: with all three off the card is the picture alone, with the
  play button, the live controls and the chips over it (for a popup or a wall display). Without the header its
  menu (`Record a clip` while idle, `New still`, `Refresh event image`) is not offered; the camera's name is a
  chip on the picture (with several cameras it opens the camera list); ✕ / Set for staged settings sit at the
  right end of the History / Settings tabs. Without Settings the card does not ask the integration for the
  settings layout.
- `picture`: `landscape` is the fixed 16:9 frame, filled edge to edge. `portrait` shows the whole picture in a
  frame at most 80 % of the screen high, with bars at the sides when the card is wider: a camera whose picture is
  taller than wide gets its own shape (no narrower than 9:16); until the card has seen a picture, and for a
  camera whose picture is not taller than wide, the frame is 3:4 (a wide picture then shows with bars above
  and below). `auto` (default) is portrait for a camera whose picture is taller
  than wide (a doorbell), else landscape; the card reads the shape from the still and the live video and keeps it
  in the browser, so the next visit starts in the right shape.
- `camera_switch`: the switch that turns the camera on or off, as a button at the lower right of the still; none
  by default. It can be the camera's own [**Camera** switch](usage.md#device-settings), a smart plug or any
  other switch. The first press asks `Press again to turn off …`, a second one within 4 s calls
  `switch.turn_off` or `switch.turn_on`; when the switch changed in between, that press asks again. The icon
  shows the switch's state; while the switch is unavailable, unknown or missing the button is disabled and
  carries a warning mark. It stays usable while the camera itself is unavailable, as long as the switch is
  available (a smart plug, for one). It is shown with `show_controls: false` too, but not during live view or on
  an item chosen under History. With several cameras, list one switch per camera: each camera
  shows the switch of its own device, and a camera without one has no button. A switch that belongs to none of
  the cameras (a smart plug) goes with the first camera. The editor offers the switches of the card's cameras,
  or every switch when they have none; YAML takes any switch.
- `live_buttons`: entities offered on the live view bar, after the view's own buttons, e.g. the door lock beside
  a doorbell. A press asks `Press again to …`; a second press within 4 s calls the action it asked for (when the
  entity's state changed in between and now gives another action, that press asks again with the new one): a
  lock `lock.lock` while unlocked or open, else `lock.open` when it can open its latch, else `lock.unlock`; a lock
  that is jammed, locking, unlocking or opening offers nothing (the button is disabled and names the state); a
  cover `cover.open_cover` / `cover.close_cover`; a button `button.press` (or `input_button.press`); a script or
  scene `turn_on`; a switch or light `turn_on` / `turn_off` (on and off only: brightness and colour stay with
  Home Assistant's light controls). The button shows the entity's icon: the one set in Home Assistant's entity
  settings, else the entity's own (a script's icon from the script editor), else the domain's.

## Battery rule

Without `auto_live` or `live_on_detection` nothing on the card opens a stream on its own. The picture is the integration's cached still;
the card never wakes a camera for it. Live view opens only on a press and ends:

- after `live_seconds`, unless continuous (∞) is on;
- on Stop, when the card leaves the page, or when the browser tab or app is hidden (a continuous view keeps running
  on a wall display; Home Assistant's Android app hides the page for a moment when it enters or leaves the
  browser's full screen, which does not count);
- when the integration ends it: a streaming-quality write, or on a standalone camera a still or preset capture;
- when no picture arrives within 60 s (`No picture from the camera`).

## What the card shows

- **Header:** the camera button, the name and one status line (`Idle · Person 5 min ago`, `Live`, `Recording`,
  `Unavailable`, …). The button opens a menu: live view (timed or continuous), stop, `Record a clip`, `New still`
  and `Refresh event image`. A doorbell reads `Ringing` (a bell on the button) for a minute after a press, then
  `Ring 5 min ago` while the ring is its newest event.
- **Picture:** a 16:9 frame, or the camera's portrait shape (see `picture`). Top left says what the still is
  (`Event · 2 h ago`, `Snapshot`, `No still yet`; see `show_event`) or `● LIVE 1:42` while live, in the card and in
  full screen; next to it the camera's name chip when the header is hidden or in full screen, then the battery chip
  (charging and solar charging shown on its icon). Top right: the full-screen button. Bottom right of a still: the
  camera's on/off button, with `camera_switch`.
  - Idle: a play button (timed live view) and ∞ (continuous). A camera without live video shows
    `No live view for this model` instead, and its menu has no live view, `Record a clip` or `New still`
    (unless the card sets `capture_entity`).
  - Live: a bar with Stop, ∞, Record, sound (starts muted) and presets.
  - **Talk** appears in the live bar for cameras the library supports for talkback, in one of two modes,
    as the eufy app offers them for the model. Talk was reported working on a T8210 behind a HomeBase 3
    (T8030); other models, hold-to-talk on every model, and Talk on a live view over
    [WebRTC](usage.md#live-view-over-webrtc-behind-a-homebase) are declared from the eufy app, not
    tested. While Talk connects, its button shows a spinner; nothing is heard at the camera yet. Open
    the dashboard over HTTPS and allow microphone access when the browser asks. The Home Assistant
    Companion app also needs microphone permission in the device's system settings. Microphone audio
    goes over the browser's authenticated connection to Home Assistant, which forwards it to the
    camera's station without saving it: on your network, or on a live view over WebRTC through eufy's
    relay where no direct path works ([network.md](network.md#lan)).
    - Full duplex (a toggle): press the microphone button to start; the camera audio unmutes while you
      talk. Press **Stop talking** to end the session. It needs the camera's live audio in AAC-LC,
      except over WebRTC.
    - Half duplex, push-to-talk (the models the eufy app gives a hold-to-talk button, such as the
      eufyCam 3, T8160): press and hold **Hold to talk** (or hold Space or Enter on it) and talk;
      release it to stop. The camera audio is muted while you hold it and comes back as it was. One
      press talks for at most 60 seconds; the card then asks you to press again. Until the browser
      has allowed the microphone for Home Assistant, the button reads **Allow microphone to talk**:
      tap it and allow the microphone, then press and hold. Where the microphone is blocked, the
      button is disabled; allow it in the browser's site settings. A browser that does not report
      its microphone permission asks on the first press instead: answer it, then press and hold
      Talk again.
    - In full duplex, Talk shows disabled, with the reason, while the camera's speaker or microphone is
      switched off (over WebRTC only the speaker counts). Hold-to-talk names a switched-off speaker on
      the button but still talks, as the eufy app's hold-to-talk button does. Talk says so at once when
      the camera's live audio is in a format talkback cannot answer (AAC-ELD), when someone else is
      talking to the camera, or when another camera of the same station is talking (over WebRTC: another
      live view of the same camera).
    - Talk also ends when the live view closes or reaches its time limit, when you switch cameras, or
      when you hide the dashboard. Talk requires control permission for the camera.
  - Full screen: the button at the top right of the picture, idle or live (during live view also in the header
    menu). Where the browser lets the page go full screen, the picture fills the screen; where it does not (the
    Home Assistant app on an iPhone or iPad, a dashboard added to the Home Screen), it fills the app's window
    instead. In full screen the same button exits; it stays after live view ends and while the other controls
    fade. Esc goes back too.
  - Pan/tilt cameras: a pan/tilt pad with a home button (the default preset); zoom cameras: a zoom pill (−, the
    value, + up to the camera's largest zoom, and a reset to 1×). Both show only while the live picture plays. The
    pill's buttons are disabled while the camera takes no zoom (its **Live view zoom** is unavailable, in dual
    view for one: [usage.md](usage.md#pantilt-cameras)).
  - Presets: the bar's preset button opens a row of the preset slots' pictures; a tap turns the camera there.
    - `Save view`, the row's last tile, stores the current view in the lowest free slot and makes the live
      picture at the press its picture (taken in the browser, at most 1920 px wide). The new tile joins the row
      once the integration has read the slots back. With all 5 slots set the tile reads `Slots full`; delete a
      preset first. Without a picture (video not playing, a browser that refuses the frame) the preset is saved
      without one, and the message says so.
    - Holding a preset tile (about 0.6 s), a right click, or the context-menu key or Shift+F10 on it asks
      `Replace Pn`; confirming stores the current view over that preset, with its picture; ✕ or Esc keeps it.
    - While a save runs the pan/tilt pad and the other tiles wait; a camera with presets but none set shows the
      tile alone.
    - A camera with presets but no pan/tilt steps (T8423) shows the preset button once Home Assistant has read a set
      preset: press **Refresh presets** after setting presets in the eufy app.
    - `Save view` and `Replace` need the camera's **Save current view** button: a camera that cannot store a
      preset (T8423), or one whose button is disabled, offers neither.
  - While the live picture plays, its controls, the battery chip and the time fade 4 s after the last touch or click
    (every width, full screen too; the full-screen button fades in the card, not in full screen) and a red dot at the
    top left stays; a tap or click on the picture brings them back, another hides them (with `tap_to_live`, stops live
    view). The open preset row keeps them up; such a tap or click closes the row and hides them, except while a preset
    is being saved. Keyboard focus shows them too; a recording's `● REC` chip stays.
- **Zoom on the picture:** two fingers pinch the picture larger (up to 4×) or back; on a computer Ctrl + mouse wheel
  does it (a trackpad pinch too), about the pointer. While enlarged, dragging the picture moves it, up to its edges.
  The plain wheel keeps scrolling the page (in full screen during live view it drives the camera's own zoom, as
  before), and a one-finger swipe scrolls the page while the picture is at 1×. It works on the still and the live
  video, in the card and in full screen; the controls over the picture stay as they are and keep working. The picture
  goes back to 1× when live view starts or stops, on another camera, another History item, closing it or a new still,
  and on leaving full screen. A picture opened from History zooms the same way; a video (a History clip or a station
  recording) does not. A pinch or drag is never a tap (`tap_to_live`, `double_tap_fullscreen`). This only enlarges
  what the browser shows; the camera's own zoom is the zoom pill. `digital_zoom: false` turns it off.
- **Record:** the live bar's record button, or `Record a clip` in the menu while idle, records a clip of the
  integration's Recording length into the history (Captures). While any client records, a `● REC 12 s` chip shows,
  and the same button (red, a stop square) or `Stop recording` in the menu ends the clip; the part recorded so far
  is saved.
- **History:** the camera's saved files, newest first, as a row of tiles in sub-tabs: **Events** (detections),
  **Captures** (live captures, New still), **Presets** (only when there are any) and **Station** (the recordings
  on the HomeBase's own storage). Events, Captures and Presets have a Pictures / Videos filter; 10 items show
  first, `Show more` adds 10. A tile opens the picture or plays the video in the card's picture area.
  - The calendar button beside the filter goes to a day: only that day's files show, newest first, on every sub-tab;
    ✕ or the calendar's `Newest` goes back to the newest. It opens the card's own month calendar (arrows, Home / End
    and Page Up / Down move the day, Enter picks it, Escape closes), and a dot marks each day that holds something
    to show. On Events, Captures and Presets the dots are this camera's saved files of that sub-tab, as far as its
    Pictures / Videos filter shows them (the legend says which, e.g. `Saved event pictures, this camera`); the
    calendar reaches back to the sub-tab's oldest file and asks nothing new. On Station it reaches back 30 days and
    the dots are history on the HomeBase. The HomeBase answers for all its devices at once, so a marked day can hold
    only another camera's or a sensor's events (that day's list is then empty). When the HomeBase cannot tell the
    days, the calendar shows none marked and says `Days with history not available`; any day can still be picked.
  - Station asks the HomeBase a week of days per page, back as far as **Event history** reaches (30 days at
    most); `Show more` goes on from where the page stopped.
  - Station rows have **Play** and **Save**. **Play** streams the recording from the HomeBase into the picture
    area and saves nothing (`Recording · <time>`, muted with an Unmute button, ✕ to close). It starts in a few
    seconds, from the beginning, and the player's own controls pause it and seek forward and backward within
    what has arrived so far. The play holds one of the HomeBase's sessions while the HomeBase sends the recording
    (usually faster than it plays), the same budget live views and stills use. When the video reaches the end,
    `End of recording` and Play again show over its last picture. For up to about 28 minutes after the HomeBase
    finished sending, Play again and seeking back with the controls replay what arrived without asking the
    HomeBase again; later Play again starts a new play. A video that stops moving for 5 s after the HomeBase
    finished sending (not paused, not seeking) keeps waiting while Home Assistant still serves the play; once it
    no longer does, `End of recording` shows over the recording's picture, and Play again starts anew.
    - One recording plays per card: closing it, opening another recording or history item, starting live view,
      switching camera or leaving the dashboard ends the play and frees what arrived; refreshing the Station
      list does not. A tab hidden for more than 60 s ends it too (`Stopped while the page was hidden`; Play
      again starts it anew).
    - A recording whose video format changes part-way plays on: the player switches to the new format there (not yet
      checked in Safari or with a HomeBase).
    - When the HomeBase stops sending early (an error), what arrived keeps playing and the message shows when the
      video stops. A lost connection to Home Assistant shows `Connection lost` the same way. With every session in
      use Play shows `All sessions to the HomeBase are in use`. A recording protected by the eufy app's Local
      Advanced Encryption is refused at once with how to turn it off.
    - A recording already saved plays its copy from the history instead; one saved as several videos (see Save)
      still plays whole from the HomeBase.
  - **Save** copies the recording from the HomeBase into the history folder (5–10 s, one at a time) and marks the row
    Saved; it then plays from there and stays in the history. A recording protected by Local Advanced Encryption is
    not saved: `Protected by Local Advanced Encryption` shows, and how to turn it off in the eufy app shows under its
    row (until the list is refreshed or a later Save of that row ends otherwise). A recording whose video format
    changes part-way is saved as one video per format, each later one named by the first one's time plus how far into
    the recording it starts; History shows each as its own tile, and the Station row plays the whole recording from
    the HomeBase. Play and Save keep working on a row while the list stays open, also on a HomeBase 2. A standalone
    camera has no Station sub-tab. A user needs read permission on the camera to list and play, and control
    permission to save.
  - Files come from the integration's history in HA's media folder (`Media › eufy_home_security › <camera>`).
    A missing folder (history off, or nothing saved yet) reads as empty.
    A listed file that Home Assistant cannot open (deleted since, for one) shows no picture on its tile and reads
    `Unavailable` when opened; the card asks for it again when it is opened, when the connection to Home Assistant
    comes back, or else after a minute at the earliest.
- **Settings:** the camera device's settings (its `select`, `number`, `switch` and `light` entities), so a new
  camera model needs no card change. Entities hidden or disabled in HA are left out.
  - A camera's lamp is its `light` entity: a toggle row like a switch (`light.turn_on` / `light.turn_off`), where
    the lamp's switch was. A light that sets a brightness (its `supported_color_modes` has a mode other than
    `onoff`) adds a brightness slider in percent beside the toggle, from 2 to 100 % (the integration turns the
    lamp off at 1 % or less); it shows the light's `brightness` (`Off` while the light is off, `--` while
    unknown) and stages like any slider. Moving it on a light that is off also stages the light on; Set then
    sends one `light.turn_on` with `brightness_pct`, and setting the light off drops a staged brightness. A lamp
    with brightness levels takes the nearest one: the row shows what the light reports once the call returns. An
    on/off-only light keeps the toggle only. The lamp's brightness setting is a row of its own only where it is
    enabled (it is disabled on a new install).
  - Tabs follow the integration's sections: the card asks the integration for the device's settings layout
    (websocket `eufy_home_security/settings_layout`) and shows one tab per section that has settings, with the
    section's name, in the integration's order; rows keep the integration's order within a section (two-line
    rows first, switches after). The layout is asked when the card first draws and again when the device's
    entities change in HA. Until the first answer Settings shows `Loading settings` in the tabs' place; when it
    fails, `Settings did not load` with Retry. A later failure keeps the last tabs.
  - The Modes section (guard-mode settings) belongs to the HomeBase and is left out; `settings_include` adds one
    of its entities back under Modes. A camera's per-mode actions and entry and leaving delays have no entities:
    the [HomeBase card](homebase-card.md) edits them. An entity in no section (a `settings_include` extra, another
    configuration control of the device) is under More, the last tab.
  - On a narrow card only the open tab shows its name; when even that does not fit, the tabs are icons and the
    open tab's name is on a line under them.
  - `settings_groups` lists the tab ids to show, in that order. The ids are the integration's section ids:
    `picture`, `detection`, `recording`, `audio`, `power`, `ptz` (Pan & tilt), `notifications`, `doorbell`
    (Doorbell & chime), `alarm`, `modes`, `storage`, `network`, `system`, `other`, then `more`. Without the key
    every section with settings shows in the integration's order, then More. A section not listed is hidden
    with its rows; an id the camera has no section for is skipped and kept in the list. A section the
    integration adds later stays hidden while the key is set; remove the key to get every section. In the
    editor the tabs are chips (the camera's sections and More): drag to reorder, ✕ to hide, the picker below
    adds one back; removing every chip shows every tab.
  - A setting that applies only in one option of another sits under it, captioned with that option (`Only in
    Custom`), and shows only while that option is chosen or picked (before Set).
  - A choice with up to four short options is a row of segments, numbered options a slider, any other a
    dropdown. Its list opens inside the card with at least five rows (all when fewer, up to eight): downward
    when there is room below, else upward, else the card grows while the list is open. Long labels end with
    `…` (the full text is read out, and shows while the option has keyboard focus). A list of more than twelve
    options starts with a filter field: typing narrows the list and Enter picks the first match. Arrows, Home,
    End, Page Up/Down move, typing jumps to an option starting with the typed text, Escape closes. Picking only
    stages the value, like every setting.
  - Entities of the same setting on one device (a doorbell's MiniBase Chimes, each with a ringtone, a volume and
    a switch) are rows of their own, each named by its entity and written to it.
  - A setting the integration makes unavailable is greyed out; one the device never reports reads
    `Not reported` until written from the card.
  - The Power tab adds a line of readings (charging, solar intensity, battery temperature, days since the last
    charge, recorded and detected events); each opens its entity's history.

## Writes

- **Immediate:** pan/tilt, zoom and go-to-preset (`eufy_home_security.pan_tilt`, `.zoom`, `.goto_preset`), Record
  (`eufy_home_security.record`), Stop recording (`eufy_home_security.stop_recording`), Save view and Replace (`eufy_home_security.save_preset`, then the picture over
  the websocket command `eufy_home_security/preset_image`), the Station Play (websocket subscription
  `eufy_home_security/recordings/play`) and Save (`eufy_home_security/recordings/fetch`). Pan/tilt steps run one at a time; up to 3 presses wait
  their turn.
- **Live view buttons** (`live_buttons`) and the camera's switch (`camera_switch`): immediate on the second press.
- **Staged:** settings, `New still` and `Refresh event image`. ✕ / Set appear in the header; Set sends one write
  at a time. A row reads `sending` until the entity reports the value, `Not applied` after 30 s or on a refused
  write (the integration's message shows on the picture), and `may still apply` when the device did not confirm
  in time.
- Changing the streaming quality during live view ends the view (the integration restarts the stream at the new
  size); the row says `restarts live` before Set.

## Limits

- Pan/tilt, zoom and go-to-preset are on the picture only during live view.
- Cameras behind one HomeBase stream side by side only up to the integration's "Sessions per HomeBase" budget;
  past it the view ends with `No picture from the camera` after about 25 s.
- Behind a HomeBase Professional S1, NVR or MindBase one camera is live at a time, and the camera opened last wins:
  the other card stops with `Another camera of this station was opened`, also when it still waits for its first
  picture. A card with `auto_live` (timed or continuous) then stays stopped until it is shown again or started by
  hand. While a clip is recorded from the open view or somebody talks through it, the new view waits and starts by
  itself when the clip or Talk ends in time; without a picture it ends with `No picture from the camera` after 60 s.
- Live view uses HA's WebRTC player where the browser receives the camera's codec over WebRTC: H.264 cameras in
  every browser, HEVC cameras in Chrome, Edge and Safari. Otherwise (an HEVC camera in Firefox) it uses HA's HLS
  player, where the first picture takes longer and the picture
  [can break](troubleshooting.md#known-limitations). A camera whose `video_codec` is not known yet (no picture since Home
  Assistant started) counts as HEVC. See [network.md](network.md) for the browser table.
- A `New still` behind a HomeBase at its session budget waits up to about 25 s for a view to end first.
- A live picture that stops after it played (a camera that changes video codec mid-stream) gets a new player
  without ending the view: over WebRTC after 2 s, a new session opened beside the frozen one, which stays until the
  new one shows video (closing it first would let the camera close, and the new session would wake it again); over
  HLS every 10 s while the picture stands still, up to 5 times (HA's HLS player does not get past a codec change; a
  new one plays once HA's playlist holds only the new codec); the count starts again only after the picture moved for
  10 s, so new players that each play a few seconds and stop count on. After five new players the frozen picture
  stays until it moves again. A player that never showed a frame is left as it is.
  The countdown, the LIVE chip and full screen stay as they are.
- When the card picks WebRTC for a camera that then opens on a codec the browser cannot receive over WebRTC (the
  camera's last picture was H.264 and it opens on an HEVC group, in Firefox), the session reports no video before
  the first picture. The card opens one more WebRTC session 3 s later, beside it; the new one replaces it when it
  shows video (first picture about 4-6 s after the start in our test, plus the camera's wake). Without video there
  too (or none within 10 s) the view goes on over HLS, and the first session stays open until HLS answers (HA's
  stream then holds the camera, or HLS failed), so the camera is not closed and woken again in between. Once per
  view; the countdown runs on and no message is shown.
- When the WebRTC player reports nothing within 12 s of its start, the view goes on over HLS the same way, the
  WebRTC session kept until HLS's first answer. This happens when the browser has no direct path to Home Assistant's
  WebRTC server and no TURN relay (Home Assistant reached through a tunnel or a proxy, such as a Cloudflare Tunnel):
  the session is set up, but no video arrives. Whichever shows video first plays and the other one is closed. On a
  hidden page (a continuous view) HLS waits until the page is shown. A WebRTC player that reports neither video nor
  sound (it could not connect, or the browser has no WebRTC) gets HLS at once, without a second WebRTC session. The
  view still ends when no picture arrives within 60 s.
