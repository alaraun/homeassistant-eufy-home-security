# Usage

## Options

**Settings → Devices & services → Anker eufy Home Security → Configure**. The options
sit in nine collapsible sections.

| Section | Option | Default | Description |
|---|---|---|---|
| Detections and alarm | Detection hold (seconds) | 10 | 5–300. How long a detection sensor stays on; the HomeBase never reports a detection's end |
| | Alarm safety-net timeout (minutes) | 10 | 1–60. Ends Triggered or Pending if the HomeBase never reports the alarm's end |
| | Repair when a security mode holds detections back | On | The repair naming cameras whose detections the security mode in force holds back. Off removes it and raises none; each camera's **Detections in current mode** sensor still shows it. See [Detections in the security mode](#detections-in-the-security-mode) |
| Accessory sirens | Repeat accessory alarm tests | Off | Turning on an accessory's **Alarm test** repeats the short alarm test for a set time and accepts a `duration`; the sound stays intermittent. Reported to work on a T8970, not tested here. See [Sirens](#sirens) |
| | Repeated alarm test length (seconds) | 60 | 1–180. How long the test repeats when turned on without a `duration` |
| Camera activity polling | Enable fast camera activity polling | Off | Check camera and supported motion sensor activity more frequently; see [Optional faster camera activity polling](#optional-faster-camera-activity-polling) |
| | Activity polling interval (seconds) | 10 | 1–44 seconds when enabled; HomeBases and continuously connected standalone cameras |
| Camera images | Event image | Thumbnail, then HD | What a detection, **Refresh event image** and Recording Activity show; see [Camera images](#camera-images) |
| | Event image keyframe | 1 | 1–5. Selects the stored recording's HD keyframe for Detection, Recording Activity and Refresh event image. Later keyframes take longer and can delay image fetches for other cameras on the same HomeBase. Short recordings use their last keyframe; thumbnails, cloud push pictures and live captures are unchanged |
| | Live snapshot for cameras without a detection image | Off | A camera with live video and without a detection image takes one live still, at most every 5 min. Wakes battery cameras |
| | Capture live image at full resolution | Off | **Capture live image** waits until the stream reaches the camera's full resolution and shows that picture, not the first, smaller one a woken camera sends (a T8170 starts at 1280×720). Takes longer, at most 30 s more, and keeps a battery camera awake that long. Image fetches for other cameras on the same HomeBase wait meanwhile |
| Live view and recording | Sessions per HomeBase | 6 | 2–9. Connections Home Assistant holds to each HomeBase; each live view beyond the first needs one |
| | Recording length (seconds) | 30 | 5–300. Length of a **Record clip** action that names no duration |
| Event history | Event history (days) | 7 | 0–365. Days of camera images and videos kept in the media folder; 0 keeps none |
| | Save event videos | Off | Copies each HomeBase recording from then on into the event history; see [Event videos](#event-videos) |
| eufy account | eufy sign-in country | Home Assistant's country | The country your eufy app signs in with; eufy lists a device only under the country it was set up or shared under. A new country is tried with eufy before it is saved. See [network.md](network.md#eufy-sign-in-country) |
| | Check the eufy session every 6 hours | On | One cloud read a minute after a start and every 6 hours, with the saved session, that notices when another client ended Home Assistant's session; skipped while that session has run out, a sign-in only when eufy answers it as expired. A changed device list reloads the account, once per change |
| | Cloud push for detections | Off | Receives eufy's push messages; needed for detections of a standalone camera or a HomeBase 2. See [Cloud push](#cloud-push) |
| Extra countries (experimental) | Extra eufy sign-in countries | None | The country of each account that shared a home with this one, when it differs; one more sign-in each. A new country is tried with eufy before it is saved. Experimental: can end Home Assistant's or the eufy app's session. See [network.md](network.md#eufy-sign-in-country) |
| | Look for devices under every sign-in country on each refresh | Off | Every device list asks every sign-in country, also one that listed no devices; may cost a sign-in. See [network.md](network.md#eufy-regions) |
| WebRTC stations | Stations and live view over WebRTC | Off | Adds each station, camera, doorbell or lock the eufy app reaches only over WebRTC (HomeBase Professional S1, NVR, a eufyCam S4 on its own) with its devices: guard mode, settings, storage and events, and live view, one camera per station at a time; a Smart Lock E38 or S4 Max on its own locks over eufy's MQTT broker without it. Also the live view of a camera the eufy app streams over WebRTC behind a HomeBase 3 or HomeBase Mini, not authenticated and only partly encrypted ([below](#live-view-over-webrtc-behind-a-homebase)); users got a picture from a T8215 and a T8223. Users report a HomeBase Professional S1 working, live view included; what is still experimental is listed under [WebRTC stations](#webrtc-stations) |

**Recording length** and **Sessions per HomeBase** apply at once. Any other change
reloads the integration.

While the integration is loaded with a HomeBase or standalone camera, **Configure**
opens on a menu: **Change the options** shows the options above, **Set a station's
address** gives a station a fixed address ([below](#station-addresses)), and, while a
device uses a key you chose in its **rejects its key** repair, **Go back to eufy's key
for a device** removes that choice and reloads; see
[troubleshooting.md](troubleshooting.md#a-device-that-rejects-eufys-key). Otherwise,
**Configure** opens on the options.

### Station addresses

Home Assistant finds each HomeBase and standalone camera with a search on its own
network. A station on another subnet or VLAN does not answer it and connects through
eufy's servers ([network.md](network.md#lan)). With its address set, Home Assistant
sends that search to the address instead, so the station connects over the LAN.

- Choose the station, then enter its IPv4 address, as the router shows it. Give the
  station a fixed address on the router first (a DHCP reservation).
- Host names and IPv6 addresses are refused: the search goes to an IPv4 address as
  entered.
- An empty field removes the address.
- A change reloads the integration.
- An address of a station the account no longer has is passed on but unused, and dropped
  at the next save of an address.
- Routing between the networks must carry UDP 32108 to the station and the station's UDP
  replies ([firewall](network.md#firewall)).
- Not tested on hardware through this option.

## Disabling standalone devices

If a standalone camera is not needed in Home Assistant, disable its device under
**Settings → Devices & services → Devices**. The affected account entry reloads
and no longer attempts to connect to that camera, while retaining its device and
entity registry entries. This also applies to cameras shared between eufy accounts.

The reload may briefly interrupt other devices served by the same account.
Disabling an individual camera paired with a HomeBase does not stop the HomeBase's
connection.

Re-enable the device to use it again. Reload the integration if Home Assistant
does not reload it automatically.

## MAC address

A device's page in Home Assistant shows the MAC address eufy's device list gives for it.

- It appears with the next device list Home Assistant reads from eufy: about a minute
  after a start with the [session check](#options) on, else within the hour, as for a
  device that was just added. **Refresh device list** on the **eufy account** device shows
  it at once for a device Home Assistant already has.
- Some devices have none: eufy's list names no usable address for them, or the same one
  for several devices.
- When another integration, such as your router's, has a device with the same address,
  each device page lists the other under **Linked devices**. They stay two devices, each
  with its own name, area and entities.

## Alarm panel

- Arm Home, arm Away and disarm go to the HomeBase directly, over its P2P session; the
  panel shows the new mode once the HomeBase confirms it.
- The panel shows Schedule and the Custom modes but does not set them.
- The **Security mode** select of a HomeBase or standalone camera sets every mode it has
  except Geofencing, Schedule and the Custom modes included, under their names (in an
  automation: `select.select_option`). Off (all alarms off, a mode beside Disarmed) is
  offered where the eufy app offers it, such as a HomeBase with a keypad paired (writing
  it is not tested on hardware); elsewhere it shows only while the station reports it
  and is refused. Disarm on the panel sets Disarmed; for Off use the select. A custom
  mode titled "Off" keeps that name, and Off is then `Off (Off)`. The select shows the
  selected mode (Schedule while a schedule runs); the panel shows the mode in force, Off
  and Disarmed both as disarmed.
- A mode changed in the eufy app is reflected by the next scheduled station read
  (45 seconds by default, faster when configured), or sooner if the HomeBase reports it.
- **Entry delay:** when an armed HomeBase starts its alarm delay for a trigger (an
  entry sensor's door opened in a mode with a delay), the panel shows **Pending**
  with the attributes `delay_seconds` (the delay) and `delay_until` (when it runs
  out, UTC). Then:
  - the alarm sounds: **Triggered**, as for any alarm;
  - the HomeBase ends the delay without an alarm: the mode again;
  - a disarm in Home Assistant, on a keypad or in the eufy app: **Disarmed** as soon
    as the HomeBase reports it (its own report comes at once; otherwise the next scheduled station
    refresh shows it);
  - another trigger during the delay: Pending runs to whichever end is later;
  - nothing more is heard: Pending ends on its own 2 s after `delay_until` (the
    alarm a delay runs into comes a little after it), showing the mode again.

  The panel does not say which sensor started the delay; the sensor's door entity
  turns on at the same moment.
- **Alarm event:** the event entity of each station fires `alarm_triggered` and
  `alarm_stopped`, and `alarm_delay` only with [Cloud push](#cloud-push) on; without it,
  the panel's Pending shows the delay. Its `authenticated` attribute says whether the
  message behind the event is proven to come from the station or from eufy. `false` is
  common and no sign of a forgery: with some stations every alarm over the local network
  reads so. An automation that must not miss an alarm does not filter on it.

## Sirens

- **Siren** of a camera: where the eufy app offers the camera's model an alarm, a
  standalone camera included. Its `available_tones` are the alarms the app offers that
  model on its station: `sound`, `light`, `sound_and_light`. No `tone`: the app's
  preselected alarm.
  - It sounds for 30 s; no duration or volume.
  - On while the camera reports its alarm on, whoever started it (this siren, the eufy
    app, a detection); off when it reports the alarm over, or once its time has run out
    without that report. Unknown after a restart until the camera's first report. A
    camera whose alarm the station plays as its alarm tone shows the HomeBase's alarm
    state instead. Turning it off after it went quiet is no error.
  - Turning it off stops each alarm that may be sounding: the one the camera reports and
    the ones started and not yet stopped; for an alarm the report does not name (a
    detection's siren) and after a restart, every alarm the camera offers.
  - Tested on a T8170 behind a HomeBase 3 (sound: start and stop confirmed); the state
    and the other models follow the eufy app, not tested here.
  - A video doorbell gets one the same way: the T8210, T8210C, T8213, T8214, T8214C,
    T8217 and T8223 with `sound`, `light` and `sound_and_light`, the T8215 with
    `sound_and_light` only. Declared from the eufy app, not tested on hardware.
  - So does the sensor T870G (Sensor 870G) paired to a station, with `sound`, `light`
    and `sound_and_light`. Declared from the eufy app, not tested on hardware.
- **Alarm test** of an accessory: the Siren (T8970), the eufy Indoor Siren E20 (T90R0), the
  Water and Freeze Sensor (T8920), the eufy Glass Break Sensor E10 (T90G0) and the eufy
  Smoke Sensor E10 (T90S0), on any station the eufy app lists them on. A siren entity
  that runs the eufy app's short alarm test of that accessory, not an alarm.
  - Turning it on sounds that accessory alone, once, for a few seconds; no tone or volume,
    and no duration unless the alarm test is repeated (below). The station ends the test
    by itself. A contributor reports about 5-6 s on a HomeBase 2 with a T8970; not tested
    here.
  - On from the station's receipt of the start until the station reports the test over,
    it is turned off, or 15 s pass. Unknown after a restart until the first report. Its
    `alarm_test` attribute is `true` while it is on from a test, `false` otherwise. An
    alarm the station starts while a test runs takes it over: it stays on, and
    `alarm_test` turns `false`.
  - Turning it off sends the accessory's stop, which ends only the test.
  - An alarm the station runs (the HomeBase's alarm, a camera's alarm, a mode's or an
    automation's alarm) can sound the accessory too: the entity shows on with `alarm_test:
    false`, and turning it off does not end that alarm. Turn off the HomeBase's **Siren** (a
    station with one) or the camera's **Siren**, or change the mode. Turning it off during a
    test that such an alarm took over leaves it on, `alarm_test: false`, until the alarm
    ends.
  - Declared from the eufy app, not tested here.
  - **Repeat accessory alarm tests** (option, off by default): the eufy app has no
    lasting alarm for these accessories, so with this option on, turning the entity on
    repeats the short alarm test every 3 seconds for `duration` seconds (1–180; another
    value is refused and nothing is sent), or the option's length (60 s by default)
    without one. The sound stays intermittent: each test sounds for a few seconds. The
    entity is on, with `alarm_test: true`, from the first test until the repeat ends,
    between the tests too; `managed_alarm_ends_at` gives its end. An alarm the station
    starts during the repeat shows `alarm_test: false`. Turning it on again while it runs
    changes nothing. Turning it off ends it with one stop. An options change, a reload or
    a restart ends a running repeat without a stop, so the last test sounds out (a few
    seconds). One repeat runs per station at a time: turning on another accessory's on
    the same station meanwhile fails with an error. A repeat that ends on an error logs a
    warning. Reported to work by a user with a T8970 behind a HomeBase 2; not tested
    here.
- **Siren** of a HomeBase: the HomeBase's own siren, where the library sounds its model
  (tested on a T8030).
  - On while the HomeBase alarms, whoever started the alarm. It is not read again after
    a reconnect or a restart: an alarm that ends meanwhile can still show on, and one
    sounding at a restart shows off until its next change.
  - The HomeBase reports its siren as its alarm: while it sounds, the alarm panel shows
    **Triggered** and the alarm event fires, so automations on a triggered alarm run. A
    camera siren the station plays as its alarm tone does the same.
  - `duration` is rounded up to a length the library sends (30 s); a longer one is
    refused and nothing is sent.
- A start the device refuses or does not confirm raises an error, and nothing shows on
  that the device did not report. A refused stop raises an error too.

## Locks

- **Lock** of a smart lock, a video smart lock included, where the library reads the
  lock's state; a Wi-Fi lock no HomeBase of the entry serves gets one on a device of its
  own (below).
- Lock and unlock where the library sends the lock's command over the route the eufy app
  uses for it: through the lock's HomeBase or its own station session (T8501, T8502,
  T8503, T8506, T8520, T8530, and T8500, T8510, T8531, T8532, T85M0, T85M1, T85V0 behind
  a HomeBase or another station),
  or over eufy's MQTT broker (a T8531, T8532, T85M0, T85M1 or T85V0 that is its own
  station, at every firmware, and a Wi-Fi lock that gets an entity: T85D0, T85D2, T85F0,
  T85F1, T85L0, T85L1, T85P0, T85P1). From firmware 2.0.0.0 the library builds the
  station of a T8532 or T85M1 on its own only with the [WebRTC
  stations](#webrtc-stations) option, and with the option only when the lock's
  device-list entry has what the WebRTC link needs. Where its station is left out, as
  for any of these locks on its own whose P2P id cannot be read, the lock keeps lock and
  unlock over eufy's MQTT broker, as in the eufy app, unless its device is disabled in
  Home Assistant; the rest of its station (its camera, settings and events) stays out.
  The library also sends to a T85F2 or T85F3, which get no lock entity yet (the library
  reads no lock state for them). A user reported lock and unlock of a T8510 behind a
  T8021 working; the rest is declared from the eufy app, not tested on hardware.
- The MQTT broker connection is opened only for an account with such a lock: one per
  account entry, following each **Refresh device list**, closed when the entry unloads.
  The integration's requirement includes the library's MQTT client
  (`eufy-home-security[mqtt]`); only an install that lacks it (a broken install) leaves
  those locks showing their state but refusing lock and unlock, and the log says so once
  at setup: install the integration again.
  While the connection is still starting, or after it failed to start, a command sends
  nothing and ends with the lock-unreachable message; try again in a moment.
- The state is the library's one reading of the lock: its station's reports, eufy's
  device list's copy, pushes and the lock's own reports over its station or the broker,
  the newest winning. A copy or push dated before an unlocked state does not show the
  lock as locked, unless the lock's last report says locked. If it was in fact locked
  again and the dates are wrong, it shows unlocked until its next report or a later copy
  or push.
- A command counts once the lock reports the asked state (for a lock that already showed
  it, see below): the call waits for that report, up to 95 s in all (connecting and
  sending included). Once the lock has taken the command it shows **Locking** or
  **Unlocking** until its next report. As in the eufy app, a lock that does not answer
  fails after 20 s, and one that answers but does not report the asked state after
  another 30 s. Where the lock itself answers a command, its status report does not
  stand for a missing answer: the call then ends with an error, unless another report or
  eufy's device list (next sentence) confirms it, although the lock entity can already
  show the new state. When a lock that is reached through its station gives no answer or
  no report in time, eufy's device list is read at most once. A copy from after the
  command that shows the asked state can then end the call without an error. It does not
  where the HomeBase or other station the lock is paired to has reported the lock's
  state itself, or where the copy only repeats the state Home Assistant already had from
  that list. An automation's lock or unlock step waits up to 95 s; a step stopped
  meanwhile leaves the command running. A lock that refuses the command, reports a
  jammed bolt or reports nothing in time ends the call with an error, except as below
  for a lock that already showed the asked state. The call can still end without an
  error when the station's values, a push from after the command or a newer copy in
  eufy's device list show the asked state before the refusal or the jammed bolt comes,
  or in place of the missing report. A refusal in the lock's answer shows no move; a
  lock that refuses in its status report after taking the command ends the **Locking**
  or **Unlocking** it showed at once. A lock that took the command but whose call failed
  otherwise keeps showing **Locking** or **Unlocking** until its next report, at most 30
  s after it took the command, then the state it last reported; a refused command leaves
  such a move of an earlier command as it is. Apart from **Locking** and **Unlocking**,
  the shown state never comes from the command itself, only from the reports, copies and
  pushes named above. A push dated before the command does not confirm it, so on a lock
  whose clock runs behind the confirmation can take the whole 30 s.
- A command is sent also when the lock already shows the asked state, as that state can
  be old (eufy's copy, a push, a door opened by hand meanwhile). Which answer a lock
  that is already there gives is not known. Its "already locked" (or "already unlocked")
  answer ends the call at once; a T8530, or a T8520 whose serial's 7th character is not
  8 or 9, has no such answer and may refuse the command instead (the refused-command
  message). One that takes the command and reports nothing shows **Locking** (or
  **Unlocking**) for up to 30 s, then the asked state, so an automation that locks a
  locked door can take that long, or fail when the lock is out of reach. When Home
  Assistant knows the state only from eufy's servers (after a restart, or for a lock not
  heard since its connection came up), such a command ends after the 30 s with the
  message that the lock did not report the asked state in time, a repeated one too,
  until the lock is heard again.
- Refused before anything is sent, with a message that says why:
  - a lock whose command the library does not send (T8504: no command route; a T8500 or
    T8510 on its own: it takes Bluetooth frames that a station passes on; a T8506 whose
    serial's 7th character is 8: its route is eufy's broker, which serves no connection
    for it), with the library's reason;
  - an account that is a guest of the lock (the eufy app gives guests no lock control),
    or whose device list names no member record for the lock;
  - a lock that takes its commands over eufy's MQTT broker while the account has no
    connection to it (the library's MQTT client is missing from the install; the log says
    so);
  - a second lock or unlock while a command of the same lock still waits.
- A lock whose station answers Home Assistant's connection in a form the integration
  does not read yet fails each command at once with a message that says so, and the
  station gets a [repair](troubleshooting.md#repair-connection-unsupported) naming the
  reply; trying again does not help.
- Unloading or reloading the account entry stops a waiting command; the call then ends
  with an error, and whether the lock moved shows with its next report.
- Each lock shows who last operated it in ``changed_by``: the person's name when the
  lock or unlock push has one, otherwise the method (fingerprint, passcode, keypad,
  app, manual, automatic, and the other methods the library names). A **Lock
  operation** event fires ``locked`` or ``unlocked`` on the same push, with
  ``person_name``, ``source``, ``triggered_at`` and ``authenticated``. A lock on its
  own needs the [Cloud push](#cloud-push) option, which is off by default; without it
  nothing ever shows. It is empty after a change without such a push, and after a
  restart of Home Assistant. Declared from the eufy app and the lock push, not tested
  on hardware.
- Locked, unlocked, locking, unlocking and jammed as the lock reports them; passage mode
  shows unlocked, privacy mode locked, a bolt stopped between its positions jammed.
  Uncalibrated, calibrating and nothing reported yet show unknown. The attributes
  `lock_state` (the library's state, e.g. `passage_mode`) and `raw_value` (the value the
  lock reported; none for a state from a push) tell them apart. After a restart a lock
  that no HomeBase or other station serves, or that is its own station reached on
  demand, shows the state it had before, until its next report or a later copy or push.
  One that was jammed shows jammed (`lock_state` `intermediate`, `raw_value` 5). One
  that a push named offline shows unknown (`initial`, 0), also when it is online again
  and has not moved. A lock behind a HomeBase or another station shows what that station
  or eufy's device list names, so a jam known only from a push no longer shows.
- The state follows the lock's reports and pushes; nothing is polled for a lock of a
  HomeBase. For a lock no HomeBase serves (below), the library also reads eufy's device
  list at the start and then hourly. A jammed push shows until the lock's next report.
- A lock that is its own station (no HomeBase: a T8500, T8501, T8502, T8503, T8504,
  T8506, T8510, T8520, T8530, T8531, T8532, T85M0, T85M1 or T85V0) is reached on demand,
  as a [battery camera on its own](#standalone-battery-cameras-and-doorbells) is: Home
  Assistant keeps no connection to it, so it sleeps. Its state comes from pushes, its
  reports over eufy's MQTT broker (a T8531, T8532, T85M0, T85M1 or T85V0) and eufy's
  device list, read at the start and then hourly, so turn on [Cloud push](#cloud-push)
  for a fresh state; while it sleeps, its rings, detections and tamper alerts also come
  only by push. When the list holds no lock state for it and no push has come, it shows
  unknown. A lock or unlock through its station (a T8501, T8502, T8503, T8506 (not one
  whose serial's 7th character is 8), T8520 or T8530) wakes it first, which takes a few
  seconds, as do its settings and live view, and opens a new connection each time: such
  a command for the state it shows that the lock takes without reporting ends with an
  error after 30 s unless its last report was a push of that state (above). One over the
  broker needs no connection to it. Its storage is not read: storage entities it had are
  removed at the next start. A T853A or T85M2 on its own keeps its connection, as the
  library has no bundled settings for its model.
- <a id="locks-offline"></a>A lock that is its own station reached on demand, and a
  Wi-Fi lock no HomeBase serves (below), show unavailable, their **Battery**, **Lock
  operation** event and [settings from eufy's device list](#lock-settings) too, while
  eufy lists the lock as offline (empty batteries or lost Wi-Fi, for example). The
  camera, detection entities and image buttons of a video lock on its own go unavailable
  with it; its other [device settings](#device-settings) stay.
  - Home Assistant reads eufy's device list again a minute after it first names the lock
    offline, and only a second offline makes the lock unavailable. So an offline lock
    still shows available for about a minute after a restart or a reload, and one that
    goes silent can stay available for about an hour, until the next hourly read.
  - A lock, unlock or jammed push, a message of the lock over eufy's broker or a
    connection to the lock makes it available at once, and so does its own ring or
    detection push, which then shows too. Otherwise the list is read every 15 minutes for
    the first 6 hours, then hourly.
  - Home Assistant skips an action on an unavailable lock without an error: an
    automation's `lock.lock` does nothing then. Check the lock's state in an automation
    that must not miss it.
  - Declared from the eufy app; which status eufy gives an offline lock has not been seen
    from a device. If a working lock shows unavailable, open an issue with the
    diagnostics download.
- The **Battery** of a lock without a camera that is its own station (T8500, T8501, T8502,
  T8503, T8504, T8506, T8510, T8520) reads the level the eufy app reads for a lock on its
  own. Where the lock reports that level as 0, 255 or empty, the sensor shows unknown,
  even if the lock also reports the level it gives behind a HomeBase; a lock that does not
  report the first at all shows the second, which the eufy app does not show then.
  Declared from the eufy app, not tested on hardware.
- A Wi-Fi lock no HomeBase of the entry serves (it has none, or one the integration does
  not build, such as a station reached only over WebRTC) is served over eufy's MQTT
  broker, on a device of its own; so is a lock on its own whose station is left out
  (above). It shows unavailable once its broker connection has been down for 10 s, and
  available again when the connection is back; before the first change it is available. It
  also shows unavailable while eufy lists it as [offline](#locks-offline).
  While the broker connection is not up, a command ends, after up to 10 s, with the
  lock-unreachable message, also one for the state the lock already shows. After a
  restart it shows its last state at once, and the device list's copy within seconds of
  the start. A **Refresh device list** that adds or drops such a lock reloads the entry.
- **Battery** diagnostic sensor of such a lock, where the library gives its model a
  battery level: the newer of the level in eufy's device list (read at the start and then
  hourly, as for its state, also while the broker connection is down) and the level the
  lock names in its own reports over the broker. It shows unknown until a level has been
  read, and keeps the last level while the lock is silent or its broker connection is
  down; it is unavailable while eufy lists the lock as offline. After a restart it shows
  the last level at once; the first start after updating to this version shows unknown
  until the device list is read at the start. The lock is not woken for it. Declared from
  the eufy app, not tested on hardware.
- <a id="lock-settings"></a>The settings eufy's device list names for a lock, as
  read-only diagnostic entities on the lock's device:

  | Entity | Shows | Default |
  |---|---|---|
  | **Auto-lock** | on or off | enabled |
  | **Auto-lock timer** | seconds until it locks | enabled |
  | **Auto-lock schedule** | on or off | enabled |
  | **Auto-lock schedule start**, **Auto-lock schedule end** | a time of day such as `22:30`, as the eufy app shows it; an end before the start is on the next day | enabled |
  | **One-touch locking**, **Scramble passcode** | on or off | disabled |
  | **Wrong-try protection** | on or off | disabled |
  | **Wrong-try attempts**, **Wrong-try lockdown** | the wrong tries before the lockdown, and its length in seconds | disabled |
  | **Sound volume** | off, low, medium or high | disabled |
  | **Locked notification**, **Unlocked notification** | on or off; can be on while the lock's main notification switch in the eufy app, which is not read, is off | disabled |

  - These entities only show a setting; change it in the eufy app. A T85V0 paired to a
    HomeBase also has the switch **Smart lock notification locked**, which sends that
    setting and does not read it back.
  - A lock gets an entity only for a setting the list names with a value. In the lists
    seen so far a T8520 names all of them; a T85L1 names auto-lock, its timer and
    schedule switch, one-touch locking, wrong-try protection and scramble passcode; a
    T8506 names auto-lock, wrong-try protection and the sound; a T8531 and a T85V0 name
    the two notifications; a T85D0, a T85F1 and a T85L0 name none. An account that is a
    guest of the lock gets none.
  - The lock is not asked or woken for them. A change made in the eufy app shows after
    the next hourly read of the device list, or after **Refresh device list** on the
    **eufy account** device; the one user who tried it saw a change there within about
    two minutes.
  - After a start or reload, some locks (a T85L1 behind a HomeBase, for example) have
    them only from the next read of the list; entities they already had are unavailable
    until then. That takes about a minute with the [session check](#options) on, the
    default. It can take up to an hour with the check off, when Home Assistant cannot
    sign in at the start, when eufy does not answer the check, or when a change in the
    list caused the reload, and longer while eufy refuses requests. Enabling one of the
    disabled entities reloads the integration too. **Refresh device list** brings them
    at once; if that press reloads the integration, press it again afterwards.
  - A setting whose value goes shows unknown. They are unavailable when the lock's
    **Battery** is. When another account entry takes the lock over (below), they move with
    it, as the lock entity does.
  - They tell when a door locks itself. The diagnostics download and the integration's
    debug log do not contain the values.
  - A user with two T8520 saw the auto-lock switch, timer and schedule, the sound, the
    wrong-try attempts and lockdown and the two notifications follow changes in the eufy
    app. The switches of one-touch locking, wrong-try protection and scramble passcode
    were never changed there, no value of another model has been reported, and nothing is
    tested on own hardware.
- When several account entries list one such lock, one of them serves it: the entry of
  the HomeBase it is paired to when that account lists the lock too, else the owner's
  account, else the entry set up first. The others build nothing for it; when the
  serving entry unloads or its list drops the lock, they reload and one takes it over.
  The entry taking it over adds the lock entity once the other entry's is gone, and so
  the **Battery** of a lock it serves over the broker; an entity still waiting after 2
  minutes is logged as a warning naming the entity that holds it.
  A lock on its own whose station a guest's entry builds (its WebRTC stations option on)
  while an entry that is not a guest of the lock (the owner's or an admin's) leaves that
  station out for its link is served by that entry, since the eufy app gives guests no
  lock control; the guest's entry then loses that station (its camera, settings and
  events). To keep them in Home Assistant, turn on the WebRTC stations option on that
  entry too.
- Based on the eufy app's behaviour, not tested on a real lock.

## Garage doors

- **Garage door** cover of a garage-door camera (T8452, T8453), one per door the camera
  reports a motor or a sensor bound to; a door bound later appears with the report that
  binds it. A camera with two doors names them **Garage door A** and **Garage door B**,
  as the eufy app letters them. A door bound while the other was the camera's only one
  is **Garage door B** (or **A**) at once; the first door keeps **Garage door** until the
  integration reloads (a restart, or **Reload** in its menu), then reads **Garage door
  A** (or **B**) with the same entity id.
- Open and close where the door has a motor bound; a door with only a sensor shows its
  state only.
- Open, closed, opening, closing or unknown as the camera reports. Open and close return
  at once: the door shows opening or closing once the camera has taken the command
  (after the read below) until the camera's next report for it (the camera reports no
  movement in between), for at most 5 minutes. A door that then reports another state, a
  refused command, or no report logs one warning, and the door shows the state it last
  reported.
- Open and close first read the door's state from the camera, so the door's own state
  decides, not an older one Home Assistant still shows: a door that reads the asked state
  gets no command and shows that state. When the camera does not answer the read (or
  cannot be reached for it), or the door reads unknown, no command is sent and one warning
  says so.
- The camera takes one door command at a time. While one runs (its read or its wait for
  the report), the same command of the same door again does nothing; the opposite
  command is refused with "The garage door is still moving. Try again when it has
  stopped.", and a command of the camera's other door with "The other garage door on
  this camera is still moving. Try again when it has stopped."; nothing is sent.
  Reloading the integration ends the wait.
- A door shown with an unknown position refuses open and close with "The garage door's
  position is unknown. Use the eufy app to move it." and sends nothing. The eufy app's
  operate command, which runs the motor whichever way, is not offered.
- Based on the eufy app's behaviour, not tested on a real garage door.

## Detections

A motion sensor has a **Motion** binary sensor and a **Detection** event entity
for motion only. Motion turns off after the configured Detection hold because
the sensor does not report a motion-cleared event.

Each camera has a Motion, Person, Pet and Vehicle sensor and a **Detection** event
entity. A detection turns on only the sensor of its own kind (a person detection
leaves Motion off) for the **Detection hold** seconds; the event entity fires for every
kind, so an automation for "anything detected" triggers on it.

A camera whose model has the eufy app's sound or crying notification also has a
**Sound** or **Crying** sensor, or both
([which models](devices.md#sound-and-crying-sensors): the baby cameras and many security
cameras), held as the others, and its **Detection** event also fires `sound` or
`crying`. On such a camera, security cameras included, a sound or crying push goes to
these entities and not to the `eufy_home_security_event` bus event: an automation
triggers on the **Detection** event or the sensor. Declared from the eufy app, not
tested on hardware. On a camera without them, a sound or crying push fires the
`eufy_home_security_event` bus event ([Baby and pet cameras](#baby-and-pet-cameras)).

When detection notifications are disabled, supported cameras can still report
local activity using the events described below.

### Local camera activity events

Some eufy devices, including HomeBase 2, do not send individual
detections over the local network. On other devices, detections
may be disabled by the active security mode.

Two event entities provide an alternative without relying on cloud push:

- **Motion Activity:** reports newly observed motion-related activity.
- **Recording Activity:** reports newly observed recording activity.

These events use activity counters reported locally by the cameras.
Counter changes are discovered through periodic checks rather than
immediate notifications. Activity is normally checked every 45 seconds.

Faster polling reduces this delay but increases network traffic,
station workload and CPU usage.

Local activity events have been verified on HomeBase 2 with cloud
push disabled and Notification switched off in the security mode.

Motion Activity and Recording Activity appear independently when
the camera reports the corresponding activity counter. Support depends
on the device, station and firmware.

Use these events directly in [automations](#recording-activity-event).
Separate diagnostic counter sensors are not required.

#### Optional faster camera activity polling

Open **Settings → Devices & services → Anker eufy Home Security →
Configure → Camera activity polling**.

- **Enable fast camera activity polling:** off by default.
- **Activity polling interval (seconds):** 1–44 seconds; 10 by default.

Start with the default interval of 10 seconds. If faster responses
are needed, reduce the interval gradually while monitoring resource
usage and device stability.

Faster polling applies to HomeBases and continuously connected standalone cameras.
Each check reads the status of the station and its paired devices, including camera
activity counters and supported motion sensors' last-motion timestamps. There is no
separate motion sensor polling task. Changing these options reloads the integration.

Shorter intervals consume more resources. Resource usage depends
on the station model, the number and types of paired devices,
and the hardware running Home Assistant.

One-second polling has been tested on HomeBase 2. On HomeBase 3
with three paired cameras, 10-second station refreshes showed stable
memory usage, no failed reads and only a small increase in CPU usage.
Activity event delivery and shorter polling intervals remain
unverified on HomeBase 3.

Devices that connect on demand retain their normal polling interval
and are not woken by this option.

#### Event details and limitations

- Motion Activity may include motion triggers subsequently discarded
  by the camera. It does not distinguish between people, vehicles
  or other detection types.
- Recording Activity does not guarantee that a recording has finished
  or is ready for playback.
- Activity initiated by linked cameras may also be reported.
  The originating camera cannot be identified.
- A camera's Motion Activity and Recording Activity entities display
  the event type **Activity** (`counted` in YAML automations). Several
  activities observed together produce one event with a `count`
  attribute containing their number.
- `observed_at` is the UTC observation time, not the original time
  of the individual detection or recording.

The first positive counter reading, at a start or after a loss of
counter or connection state, sets the starting value without
triggering an event; a reading of 0 never sets it. A counter that
reads 0 for a while keeps its last value: when it comes back at or
above that value, the event counts only the rise; when it comes back
lower, the counter is taken as reset and the event counts the new
value. A counter that drops without reading 0 sets a new starting
value without triggering an event.

Faster polling cannot guarantee a specific response time.

In a security mode that sends detections, the same activity can
trigger the existing Detection event immediately and an activity
event at the next station refresh. An automation listening to both
may trigger twice.

### Local motion sensor activity

Motion sensors whose model data declares the last-motion property (T8910 and T90M0)
expose a **Motion Activity** event, independent of the HomeBase family. Unlike camera
activity counters, this event is derived by the library from advances in the sensor's
reported last-motion timestamp. It uses existing station reads and any such reports
received in notifications or existing cloud device-list refreshes. No extra polling or
cloud push is required. Normal local motion activity requires React to motion to be
enabled in the eufy app (reported on T8910 behind HomeBase 2). Local timestamp
observation is hardware-tested on T8910 behind HomeBase 2; other combinations are
declared, not hardware-tested.

The event type is `motion`, with `event_time_ms` (the reported motion timestamp in Unix
epoch milliseconds) and `observed_at` (when the library observed it). There is no
`count` attribute. The first usable reading, including after a reconnect, establishes a
baseline without firing an event. The entity exists from setup and stays Unknown until
its first motion after a baseline; after a restart it shows its last event again, as
Home Assistant restores an event entity's state. If the station never reports the
timestamp, the entity remains Unknown. Repeated, missing, zero or backward timestamps do
not fire an event; the same advance is delivered only once across report paths.

This event represents the latest observed motion occurrence, not continuous occupancy
or a complete history of detections. It cannot count occurrences between readings.
The existing Motion binary sensor and Detection event retain their push-based behaviour.

### Detections in the security mode

In the eufy app each camera has a **Notification** switch per security mode (Security
mode → the mode → the camera). With it off, the station sends none of that camera's
detections while the mode is in force: its detection sensors and **Detection** event
stay unchanged, and the camera still records. For supported HomeBase cameras,
Recording Activity can still update the latest event image in the HD image modes. Its
**Motion Activity** and **Recording Activity** events still fire (they are counters,
see [Local camera activity events](#local-camera-activity-events)). The eufy app gets
no detection either. Turning Notification on also notifies your phone (to keep the
phone quiet, see [Cloud push](#cloud-push)). Seen on HomeBase 3 stations and reported
on a HomeBase 2; other stations follow the eufy app's mode settings, not tested.

Each camera and doorbell has a **Detections in current mode** diagnostic sensor:

| State | Meaning |
|---|---|
| `sent` | Notification is on for the device in the mode in force |
| `not_sent_in_mode` | Notification is off: no detections from it while this mode is in force |
| `unknown` | not known: no mode settings reported yet, the mode in force unknown, or a mode without per-device settings (Geofencing) |

Attributes: `mode` (the mode in force) and `sending_modes` (the armed modes that send
its detections; Disarmed is not listed). In an armed mode, `not_sent_in_mode` also
raises a repair issue, unless the option **Repair when a security mode holds detections
back** is off; see
[troubleshooting.md](troubleshooting.md#no-detections-from-a-camera). Motion sensors get no
such sensor: whether their Notification switch holds detections back is not known.

### Setting a mode's actions

The `eufy_home_security.set_mode_actions` action turns a security mode's per-device
actions on or off from an automation: the same switches as the
[HomeBase card](homebase-card.md)'s **Devices** and the eufy app's mode editor. As on the
card, only an administrator can call it, also through a script; an automation may always.

| Field | Value |
|---|---|
| target | the cameras, doorbells and sensors, as devices or any of their entities; areas, floors and labels are refused |
| `mode` | `home`, `away`, `custom_1`, `custom_2`, `custom_3`, or the mode's name as the **Security mode** select shows it; an id wins over a name (a custom mode titled Away is `custom_1`, not `away`) |
| `notification`, `record`, `camera_siren`, `station_alarm`, `light_alarm`, `motion_sensor_respond`, `report_monitor_center` | `true` or `false`; an action left out stays as it is. Give at least one |

```yaml
triggers:
  - trigger: state
    entity_id: input_boolean.arrival_watch
    from: ["on", "off"]
    to: ["on", "off"]
actions:
  - action: eufy_home_security.set_mode_actions
    target:
      entity_id: camera.front_door
    data:
      mode: home
      notification: "{{ trigger.to_state.state == 'on' }}"
```

- Which actions a device has follows the eufy app's mode editor for its model: a
  camera records, notifies, sounds its own alarm and the HomeBase alarm, and reports to
  the monitoring center, plus a light alarm where the eufy app shows one; a doorbell has
  the ones the eufy app offers for its model; a sensor notifies, sounds the HomeBase
  alarm and reports, and a motion sensor also reacts to motion. A camera or doorbell
  without a HomeBase has Record and Notification only. Turning **React to
  motion** off also turns that sensor's Notification and HomeBase alarm off, and asking
  for either on in the same call is refused.
- Every target and action is checked first: an unknown mode, a mode without per-device
  actions (Off, Disarmed, Schedule, Geofencing), a device without per-mode actions (a
  HomeBase, a lock, a keypad), an action a device does not have or a device on a station
  the library sets no per-mode actions on (below) refuses the whole call, and nothing is
  sent. The error names the device and its actions.
- Each station's mode is read, written once for all its targets and checked by reading
  it back; the error names a device whose change does not show. Targets on several
  stations are written one station after another, and a failure a station reports
  during its write stops there: the stations before it keep their change.
- The library sets per-mode actions only on stations whose mode settings it knows from
  the eufy app: the HomeBase, HomeBase E, HomeBase 2, HomeBase 3 and HomeBase Mini, the
  MiniBase Chime, the Wi-Fi Doorbell Chime and Chime 2, and the Repeater. On the other
  stations (the HomeBase Professional S1, the MindBase, the Wi-Fi Bridge & Doorbell
  Chime, the eufy Doorbell Chime mini, and the Network Video Recorders E5 and S4) the
  action is refused with the library's reason and nothing is sent, also to the other
  targets of the call.
- A camera or doorbell without a HomeBase is its own station. The action works on the
  models whose own mode settings the library knows from the eufy app (such as the T8400,
  T8410, T8203 and T8214) and is refused the same way on the others (such as the T8174
  and T8210, and most T8170 from firmware 3.4.0.0). It is also refused when the mode
  sounds a siren accessory.
- Some of these cameras report no per-mode actions over their local connection; only
  eufy's cloud lists them. Home Assistant then shows the cloud's values, read hourly and
  when the [HomeBase card](homebase-card.md#limits) is opened, and fetches them again
  right before a change. The change is refused, and nothing is sent, when that fetch
  fails or when the list lacks a delay or siren trigger the mode had on. The actions of a
  [battery camera or doorbell reached on
  demand](#standalone-battery-cameras-and-doorbells) are shown from the cloud too, read
  at the same times and at each start.
- The library's table write is verified on a HomeBase 3 and declared from the eufy app
  on the other stations and on a camera without a HomeBase; this action is not tested on
  hardware.

### Baby and pet cameras

A baby camera (T8352, T8354, T8360) or pet camera (T7200, T7203) gets a camera's
entities; on its own it is its own station, as a standalone camera. With [Cloud
push](#cloud-push) on, its pushes reach them: motion, person and pet as for any camera,
a pet camera's dog detections (a dog, licking, poop) on its **Pet** sensor, and sound
and crying where the model has them (the T8352 and T8354). The library has seen a
T8354's sound push; the rest is declared from the eufy app, not tested on hardware.

These cameras use some codes with another meaning: a baby leaving or entering its
safety zone, a pet moving or barking, a new pet diary entry, a temperature alarm. Such a
push turns on no sensor and rings no doorbell. It fires the `eufy_home_security_event`
bus event, as every push no entity takes does; its keys are `device_id`, `msg_type`,
`event_type`, `triggered_at`, `authenticated`, `source`, `product_line` (`eufy_security`,
`eufy_care` or `eufy_pet` for a cloud push, none over the LAN) and `meaning` (such as
`baby left the safety zone`, none for a code with its usual meaning).

## Camera images

The camera entity shows its latest event image.

For a HomeBase-connected camera offering recorded trigger frames, **Recording
Activity** can also update the image in Thumbnail, then HD and HD only modes,
without a Detection event. After an observed recording counter increase, the
integration looks for a newer, settled recording in the current or preceding
day's history. The lookup is bounded to three minutes. If a recent settled
recording is already represented by the shown image, the lookup ends early
rather than repeatedly listing the same recording. The counter does not
identify an individual recording, so this uses its observation time and a
45-second margin. The resulting image uses the recording's start time, not
the counter observation time.

This does not introduce periodic image polling or wake standalone cameras.
Automatic recording refreshes update the latest-image cache without adding
another still to the event history. Thumbnail-only mode is unchanged.

**Event image** option:

| Choice | A detection shows |
|---|---|
| Thumbnail, then HD | the 640×360 thumbnail, then the event recording's keyframe set by **Event image keyframe**, at the recording's resolution |
| Thumbnail only | the thumbnail |
| HD only | the recording's frame only; nothing for an event without a recording |

On a HomeBase the images come from the HomeBase's storage and no choice wakes a
camera.

A HomeBase 2 detection arrives by [Cloud push](#cloud-push), which names no recording.
Home Assistant then looks for the camera's recording that started within 10 s of the
detection (else the one running at its time) and, once that recording has finished,
shows its selected keyframe as the HD image (Thumbnail, then HD and HD only, with no
thumbnail before it; Thumbnail only shows none). The recording is found about the
camera's clip length plus 30 s after the detection's time, and the search ends 3
minutes after that time; fetching the frame adds a few seconds. With no such recording
by then the image stays. Two detections inside one recording get its frame once: it
replaces whatever the camera showed since the first of them (an event picture, a button
pressed between them), but not a button pressed after the last one. A later copy of
the same detection's push does not search again. This works by matching the recording
by camera and time; not tested on a HomeBase 2.

A camera without a HomeBase has no recordings to read. Each detection wakes it (each
wake costs battery), and the choice works like this:

| Choice | A detection shows |
|---|---|
| Thumbnail, then HD | a live picture taken at once, while the camera is awake; its event thumbnail about 15 s later goes to the event history only |
| Thumbnail only | its event thumbnail, about 15 s after the detection; no live picture |
| HD only | the live picture only |

- The live picture is what the camera sees after the detection, not the moment that
  triggered it. Right after waking, a camera streams below its full resolution (a
  T8170 starts at 1280×720 and reaches 2880×1616 over about 8 s); Home Assistant waits
  for the full size, so the picture arrives about 17 s after the detection on a
  T8170, from one wake.
- The event thumbnail is shown only when it belongs to that detection. If the camera
  has not written it yet, it is fetched again about 20 s later. A mains-powered camera
  is asked a third time, about 70 s after the detection; a battery camera is not, since
  each try wakes it. A battery model counts as one on a power cable too, and a model
  that Home Assistant does not know to be mains-powered keeps two tries. With no
  thumbnail by then the previous image stays.
- The first two tries end a running live view of the camera. The third is left out
  while one is open.
- If the live picture fails, the event thumbnail is shown instead (Thumbnail, then HD).
- The two push messages of one detection take one live picture and one thumbnail.

**Buttons:**

| Button | Shows | Wakes the camera |
|---|---|---|
| **Refresh event image** | HomeBase camera: the newest event the HomeBase recorded for that camera in the last 7 days (the HomeBase is not searched further back), per the Event image choice; with no event in that window the image stays. Standalone camera: its newest event thumbnail | HomeBase camera: no. Standalone camera: yes |
| **Capture live image** | what the camera sees now; only a camera whose live image the library takes (live video, over a WebRTC live call too; [devices.md](devices.md#other-models)) | yes |

The **Event image keyframe** option selects which keyframe of a stored HomeBase
recording provides the HD event image for Detection, Recording Activity and
**Refresh event image**: 1, the default, is the first. Keyframe spacing depends on
camera and recording, so a numbered keyframe is not a fixed second. Each later
keyframe plays more of the recording: retrieval takes longer (about 2.4 s more
for keyframe 5 on a HomeBase 2), and image fetches for other cameras on the same
HomeBase wait meanwhile. A recording with fewer keyframes uses its last one.
Thumbnails, cloud push pictures and live captures are unchanged.

On a HomeBase 3 over the LAN, a finished recording's keyframe 1 took a median of
0.7 s and keyframe 3 1.3 s (five recordings). On the three recordings with a fifth
keyframe, keyframe 5 took a median of 2.8 s (at most 3.1 s), 1.3 to 2.3 s more than
keyframe 1 of the same recording. One set of measurements. In the HD image modes a
HomeBase 3 detection asks for its frame while the recording is still being written,
which was not measured; Home Assistant gives up on a detection's frame retrieval
after 45 s.

Event pictures protected by the eufy app's **Video Encryption** (Local Advanced
Encryption) cannot be shown: the camera keeps its previous image, and a repair names
the camera. It is withdrawn when a later event picture of that camera is shown, and
after a reload or restart unless you ignored it. To have new event pictures shown, turn
Local Advanced Encryption off in the eufy app; **Capture live image** still works.

A detection after a button press replaces the button's image; a press after a
detection keeps its image when that detection's HD image comes later (a HomeBase 2's,
above). For a still at a fixed
interval, an automation with a time pattern trigger can press **Capture live image**;
each press wakes a battery camera. For the camera's full picture size, turn on the option
**Capture live image at full resolution**.

**Attributes:** `image_source`, `triggered_at` (the event's time),
`image_updated` (changes with every new image, so a card can refetch) and
`live_taken_over_at` (when another camera of the station was last opened while this one
was live, its viewer waited for the picture, or its view had been opened less than 75
seconds before, see [WebRTC stations](#webrtc-stations)).
`image_source` is one of:

| Value | Image | `triggered_at` |
|---|---|---|
| `thumbnail` | a detection's event thumbnail | the detection's time |
| `trigger_frame` | a keyframe of a HomeBase recording (HD) | the detection's time, or the recording's start time for a refresh |
| `detection_live` | a live picture a camera without a HomeBase took for a detection (HD) | the detection's time |
| `push_picture` | the picture a detection's cloud push names: a recognised face or an event picture (see [Cloud push](#cloud-push)) | the detection's time |
| `live` | a **Capture live image** press, or the live image of a camera with none | none |

A detection's HD image is `trigger_frame` or `detection_live` with `triggered_at` set
to the detection's time. A camera has no image, and no `image_source`, until its first
detection, button press or supported automatic Recording Activity refresh.
The last image of each camera and preset survives a restart.

**Last event** image entity: the same picture as `image.<camera>_last_event`, for
`picture-entity` cards and automations. Its state is the time the image was stored, its
attributes `image_source` and `triggered_at` as above; unknown until the first image.
Showing it never wakes a camera.

`video_codec` is `hevc` or `h264`: the codec of the camera's latest picture since Home
Assistant started (most cameras send HEVC; cameras on a HomeBase 2 and some doorbells and
Solo cameras send H.264). Absent until the camera has sent a picture. Stills, recordings
and live view work in both codecs.

## Event history

Every camera and preset image is also saved to the media folder, under **Media → My
media → eufy_home_security**, and so are event videos and recorded clips:

```
<media>/eufy_home_security/<camera>/<date>_<time>_<camera>_<kind>.jpg
<media>/eufy_home_security/<camera>/<date>_<time>_<camera>_<kind>.mp4
```

- `<camera>`: the camera's name in Home Assistant, made file-safe. Two cameras of one
  account whose names come out the same each get `_` and the last 4 characters of
  their serial (`Front_1234`); the camera card asks for that folder (websocket
  `eufy_home_security/history_folder`, `{entity_id}`, answers `{folder}`). Cameras of two
  accounts with the same name share one folder.
- `<kind>`: `motion`, `person`, `identified_person`, `stranger`, `pet`, `vehicle`,
  `event`, `live` or `preset_<n>`.
- A detection keeps one image, its best: the HD image replaces the thumbnail. A camera
  without a HomeBase also keeps its event thumbnail beside the live picture, as
  `<kind>_thumbnail` (for example `person_thumbnail`): the two show different moments.
- About 1 MB per image; 100 detections a day for 7 days is about 700 MB per camera.
- Files older than the kept days are deleted once a day, images and videos alike. With
  several accounts each camera's folder goes by its own account's days, a shared folder
  by the longer of the two. The folder of a renamed or removed camera goes by the longest
  days of all accounts.
- **Home Assistant Container** keeps `/media` only when a host directory is mounted
  there. Without one a repair issue says so. Mount one and recreate the container:

  ```yaml
  services:
    homeassistant:
      volumes:
        - /srv/homeassistant/config:/config
        - /srv/homeassistant/media:/media
  ```

### Event videos

With **Save event videos** on, each recording a HomeBase makes for one of its cameras
from then on is copied into the event history as an MP4:

- Only recordings that start after the option was switched on. Older ones stay on the
  HomeBase; play or save one from the camera card's **Station** list under History.
  Switching the option off and on again starts from the new moment.
- After the recording has finished: within about a minute of the detection, and at
  the latest within 15 minutes. A HomeBase 2 detection's recording is copied once it
  has been found and has finished (see [Camera images](#camera-images): about the clip
  length plus 30 s after the detection), after its HD image (at most about a minute;
  when that image was not shown and other detections of the camera are still being
  matched, once those are done, so a later detection that shows it names the video too)
  and after a copy pass already running; the 15-minute pass copies the rest.
- Named like the event's image (same date, time and kind), so the two sit side by
  side; a recording whose image was not saved is named by its start, kind `event`. A
  name another MP4 already holds moves on by a second: no video is overwritten.
- The HomeBase plays the recording off its own storage: no camera is woken. Each copy
  uses one session of **Sessions per HomeBase** while it runs.
- Copied once: a restart or a deleted file does not copy it again. A copy that fails is
  tried again on later passes, three times in all (counted anew after a restart); then
  one warning is logged and the recording stays on the HomeBase only. A recording the
  HomeBase still lists without an end a day after its start is not waited for any longer
  and stays on the HomeBase only. A recording whose video codec changes partway
  (recordings of an S4 (T8172) were seen to go from HEVC to H.264 midway) is copied
  whole as one MP4 per codec: the first named like the event, each later one by that
  name's time plus how far into the recording it starts (at least a second after the one
  before), same kind. Recordings an earlier version gave up at such a change are copied
  once after the update, within the kept days. A recording end-to-end encrypted under
  the owner's cloud key whose key could not be fetched or used counts as a failed copy
  and is tried again the same way.
- A recording protected by the eufy app's **Local Advanced Encryption** cannot be
  copied: its key is protected by the PIN of that encryption, which Home Assistant
  neither asks for nor stores. It is not tried again and logs no warning; a repair
  names the camera. To have new recordings copied, turn Local Advanced Encryption off
  in the eufy app (**Settings > Security > Media Content Encryption**). Recordings made
  while it was on stay encrypted and play only in the eufy app. The always-on Local
  Storage Encryption does not matter. Reported with a HomeBase 2 and a Video Doorbell
  S330 (T8213); recordings end-to-end encrypted under the owner's cloud key are decoded
  (based on the eufy app's behaviour, not tested on hardware). The repair goes once a
  later recording of that camera is copied (the encryption is off again), or, unless
  you ignored it, with the next reload or restart, and comes back only for a new such
  recording.
- The HomeBase is asked for one day of recordings at a time, oldest first, the days
  counted in the time zone eufy has for the HomeBase (Home Assistant's when it names
  none). A day it does not list within a minute is asked again on the next pass; the days
  before it stay copied.
- After Home Assistant was off or the HomeBase out of reach, the next pass goes on where
  the last one left off, within the kept days and since the option was switched on. When
  the HomeBase's time zone changes, every kept day is listed again and a recording
  missed before is copied. A HomeBase for which eufy names a wrong zone, or none while
  it is in another zone than Home Assistant, can still miss recordings around midnight.
- The video is the camera's own (HEVC, or H.264 where the camera sends it) and AAC in an
  MP4, never re-encoded. It plays in
  browsers that play the live view (see [network.md](network.md#browsers)).
- Needs **Event history** above 0 days. A standalone camera keeps no recordings on a
  HomeBase, so it has no event videos.
- A 4K recording is several MB per 10 s; plan the media folder's space accordingly.

### Recordings on the HomeBase

Whatever the option, the recordings a HomeBase keeps for a camera are listed on
request (the camera card's **Station** list, over the websocket commands
`eufy_home_security/recordings`, `eufy_home_security/recordings/days`,
`eufy_home_security/recordings/play` and `eufy_home_security/recordings/fetch`). Each
can be played or saved:

- **Play** streams the recording to the viewer and saves nothing. Home Assistant
  repackages the recording's video and sound into HLS in memory (no re-encoding,
  nothing written to disk), which the card plays with Home Assistant's own player and
  Safari plays natively. A recording of up to 96 MB arrives as fast as the HomeBase
  sends it, a larger one or one of unknown size at its own pace; the picture starts
  once its first piece (two to four seconds of video, up to the next keyframe) has
  arrived, from the beginning, and runs to the last frame. Seeking works within what
  has arrived; after the end the recording stays available for seeking back while
  the player stays open, for at most 30 minutes. A play keeps at most 96 MB of video
  in memory; past that the oldest part can no longer be sought back to. Each viewer
  holds one HomeBase session while the HomeBase sends the recording (usually faster
  than it plays): plays, live views and live stills share **Sessions per HomeBase**,
  and a play past it waits for a session, then fails with "every session of the
  HomeBase is in use". Closing the
  player stops the HomeBase sending at once. A recording whose video codec changes
  partway plays on past the change: the playlist starts the new codec after a
  discontinuity, and the player switches over at its first keyframe (Home Assistant's
  player in Firefox and Chrome on test video; not yet checked with a HomeBase or in
  Safari). A recording protected by Local Advanced Encryption
  (see [Event videos](#event-videos)) does not play; the card says how to turn the
  encryption off. Tested with the fake station and with recorded
  HomeBase video in Firefox and Chrome; not yet checked with a HomeBase.
- **Save** copies it into the event history exactly as an event video: same name,
  noted as copied (the option's sync skips it), kept and deleted with the history. A
  recording whose video codec changes partway is saved as one MP4 per codec, as an
  event video is; the card's Station list then still plays it whole from the HomeBase,
  and each MP4 is its own tile under History. Save of one the event-videos sync gave
  up at the change downloads it again. One protected by Local Advanced Encryption is
  refused: the card shows "Protected by Local Advanced Encryption" and, under that
  recording's row, how to turn it off. Needs **Event history** above 0 days.

A user needs read permission on the camera to list and play its recordings, and control
permission to save one.

A recording still running can be played or saved once it has finished. A HomeBase 2's
recordings are listed, played and saved the same way (the library's HomeBase 2 listing, playback and download checked on a
HomeBase 2 by a contributor; the Station list with a HomeBase 2 tested on the fake
station only).

Today, and so the newest day listed and how far back a list reaches, is Home
Assistant's today in its own time zone, also where the host's zone differs (Home
Assistant in a container on UTC); a picked day lists the HomeBase's recordings of that
date. Tested with the fake station only.

The card's Station calendar marks the days of a month that hold history on the
HomeBase (websocket `eufy_home_security/recordings/days`, `{entity_id, month}` with
`month` as `YYYY-MM`, answered up to today and reused for a minute). It is one query
for the whole HomeBase: the days count every device's and sensor's history, events
without video included, so a marked day need not hold a recording of the camera. A
standalone camera answers that it keeps no such history. Tested with the fake station
only.

### Recording a clip

The `eufy_home_security.record` action on a camera entity records its live stream into
the event history:

| Field | Default | Description |
|---|---|---|
| `duration` | **Recording length** option | 5–300 seconds |

- The file is `<date>_<time>_<camera>_live.mp4`, beside the camera's images.
- Wakes a battery camera for the clip. A running live view keeps running and is shared;
  without one the camera opens for the clip and closes after it.
- The camera entity's state is `recording` while it runs. A second call for the same
  camera meanwhile is refused.
- With a response asked for, it returns:

  ```yaml
  media_content_id: media-source://media_source/local/eufy_home_security/Front_door/2026-10-02_08-35-59_Front_door_live.mp4
  duration: 30.0   # seconds, by the camera's clock
  complete: true   # false when the stream ended before the duration
  ```

  A clip whose stream ended early is kept with `complete: false`.

- `eufy_home_security.stop_recording` on the same camera ends a running clip now: the part
  recorded so far is saved as a complete clip (`complete: true`) and the record action
  returns. Stopped before the camera sent its first picture, nothing is saved and the record
  action raises an error. With no clip running it is refused.
- Refused with **Event history** at 0 days, past **Sessions per HomeBase**, while another
  camera's live view is open behind a station that carries one at a time ([WebRTC
  stations](#webrtc-stations)), and when the camera does not wake or sends no picture.
  Home Assistant's own `camera.record` is unchanged.

## Live video

- Press play on a camera. Nothing streams until someone watches.
- First picture after about 3 s on a HomeBase camera and about 5 s on a standalone
  battery camera.
- Video is passed through, never transcoded; audio is converted only for WebRTC.
- Viewers of one camera share one stream. Each further camera of one HomeBase needs
  one session (**Sessions per HomeBase**, see
  [network.md](network.md#homebase-sessions)). A view past the limit waits about
  25 s, then fails with HTTP 503.
- A view whose camera sends no picture within 25 s of the open fails. A camera that
  stops sending for a while (some doorbells pause for seconds) keeps its view: the
  picture holds, and the view ends only after 28 s without one.
- After a view ends, the next command over the same connection waits up to 20 s for
  the camera to confirm the stop, as the eufy app does: behind a HomeBase, a command
  to any of its devices, arming included. A view on an extra session has no such wait
  (that session closes with the view). A camera that never confirms the stop delays
  that command (a setting, a still, the next view); a log line ending `no receipt for
  the live stop within 20.0s; going on` says so.
- A standalone battery camera streams one view at a time; a live still or preset
  capture ends its view.
- Changing **Streaming quality** (`live_streaming_resolution`) ends a running view.
- The camera entity's state is `streaming` from a view's first picture until the last
  viewer leaves (`recording` while it records a clip), else `idle`.

Browser support: [network.md](network.md#browsers). Adding devices:
[devices.md](devices.md#adding-a-device).

## Pan/tilt cameras

Which cameras get these: [devices.md](devices.md#pan-tilt-presets-and-zoom).

| Entity or action | Effect |
|---|---|
| **Refresh presets** button | Reads the camera's presets and captures each one (only reads them on a camera without live video). Press it on a fresh install and after changing presets in the eufy app |
| **Capture preset n** button, **Preset n image** | Turn to preset n and take a still (about 10 s) |
| **Pan left / right**, **Tilt up / down** buttons | Move one step (about 1.5 s). The camera returns to its default preset when idle |
| **Save current view** button | Store the current view in the lowest free slot (5 slots) |
| **Default preset** select | The preset the camera returns to when idle |
| **Live view preset** select | The preset every live view opens at |
| **Live view zoom** number | 1× to the model's largest zoom: 12× on the T8170, the eufy app's 3× on the others (a T8170E too), applied whenever a view opens |
| `eufy_home_security.capture_preset` | `preset` (0-based) |
| `eufy_home_security.goto_preset` | one-off turn to `preset` |
| `eufy_home_security.pan_tilt` | `direction`: `left`, `right`, `up`, `down` |
| `eufy_home_security.zoom` | `direction`: `in`, `out` |
| `eufy_home_security.save_preset` | optional `preset` (overwrite a slot) and `make_default`; returns `{"preset": n}` |
| `eufy_home_security.delete_preset` | clear slot `preset` |
| `eufy_home_security/preset_image` (websocket) | `entity_id`, `preset`, `image` (base64 JPEG, at most 2 MB): keeps the picture as that set slot's **Preset n image**, as a capture does; no camera I/O. Needs control permission on the camera. The camera card's **Save view** sends its frame of the live video here |

- Every press and action wakes the camera.
- A saved view's slot shows no image until it is captured, unless the camera card
  saved it: the card sends the frame of the live view it saved.
- A preset deleted in the eufy app makes its entities unavailable after **Refresh
  presets**.
- While a capture runs, other captures and preset edits are refused and nothing is
  sent.
- The actions target the camera entity, for camera cards with PTZ controls.
- A camera without presets (T8410) gets only the pan/tilt buttons and `pan_tilt`; the
  preset actions are refused, and `zoom` on a camera without zoom too. Nothing is sent.
- A camera with presets but no live video gets no **Capture preset n** buttons, its
  **Preset n image** entities stay empty, and it refuses `capture_preset`; nothing is
  sent.
- A T8423 can go to its presets, but has no pan/tilt steps and cannot save a view, delete
  a preset or change its default: it gets no **Pan**, **Tilt** or **Save current view**
  button (nor the card's pan/tilt pad and Save view tile), refuses `pan_tilt`,
  `save_preset` and `delete_preset`, and shows its **Default preset** but refuses a
  change. Nothing is sent.
- Zoom follows the eufy app's view rules: a T8170, T8170E, T8180 or T8425 zooms only in
  single view and refuses zoom in dual view, while a T7100, T8172, T8172E, T8174, T8E00
  or T8E00E zooms in dual view too (declared (eufy app); not tested on an S4), and a
  T8416 zooms in every view (it does not report its view mode). A view mode the library
  cannot read is refused as dual view is, and the error asks for single view. The T8174
  and T8180 zoom only behind a HomeBase where the eufy app reaches them over P2P
  ([devices.md](devices.md#pan-tilt-presets-and-zoom)).
- **Live view zoom** is unavailable while the camera takes no zoom (dual view where it
  zooms only in single view, a view mode the library cannot read, a live view of its
  fixed lens alone), checked again at every station update and every live view start and
  stop; it comes back with its value. Meanwhile the `zoom` action is refused with the
  reason, the card's zoom buttons are disabled, and Home Assistant skips a
  `number.set_value` from an automation (it logs that the entity is unavailable).
  Nothing is sent.
- A camera that lists lenses (T7100, T8E00, T8E00E) does not zoom in a live view of its
  fixed lens alone. Home Assistant never chooses the lens view, and its live views open
  with the lenses stacked, where zoom works, so this refusal is not expected here;
  should it happen, the `zoom` action's error names it, and Home Assistant cannot change
  the view. Not verified on hardware.

## Doorbell quick responses

Quick responses are the short recorded messages a doorbell plays to a visitor ("We will
be right there", your own recordings). Which doorbells, stations and firmware get them:
[devices.md](devices.md#doorbell-quick-responses). Declared from the eufy app, not tested
on a doorbell.

| Entity or action | Effect |
|---|---|
| **Quick response** select | Picking a response plays it. Shows no current option: playing is an action. Its `voice_ids` attribute maps each option to its id |
| `eufy_home_security.play_quick_response` | `device_id` (the doorbell's device) and `voice_id`: plays that response, also on a doorbell without a list (T8221). A user needs control permission on the doorbell's camera |

- The select reads the doorbell's list once after Home Assistant starts and after each
  reload of the entry, and again on `homeassistant.update_entity` for it (after recording
  a new response in the eufy app). A failed read logs one warning and keeps the last list;
  a failed first read leaves the select without options until a read succeeds. Whether a
  read wakes a battery doorbell is not measured.
- A play returns once the station took it; nothing reports that the doorbell played it.
- A doorbell its station gives no quick responses refuses the action with the reason
  (such as a station firmware below the bound), and so does an id outside
  -2147483648 to 2147483647. Nothing is sent.
- A response without a name shows as its id; a name used twice gets its id appended.

## Doorbell chimes

A doorbell that keeps a list of MiniBase Chimes (which models:
[devices.md](devices.md#doorbell-chimes)) gets entities for each chime the eufy account
owns, as the eufy app's MiniBase Chime screen lists them. They sit on the doorbell's
device and carry the chime's name from the eufy app, or its product name (such as
MiniBase Chime) when that name is blank. Declared from the eufy app, not tested on
hardware.

| Entity | Effect |
|---|---|
| **<chime> ringtone** select | The ringtone the chime plays when this doorbell rings: Default, Silent, Beacon, Chord, Christmas, Circuit, Clock, Ding, Hillside or Presto |
| **<chime> volume** number | The chime's volume for this doorbell, a slider from 1 to 26 |
| **<chime>** switch | Whether the chime rings for this doorbell |

- The values are unknown until the doorbell reports its chime list, and follow each
  station update after that. A chime the doorbell holds no entry for shows the eufy
  app's starting values: off, Default, half the volume range.
- A change reads the doorbell's list first, changes that one chime as the eufy app does
  and writes the whole list back; a chime that is on plays the new ringtone or volume.
  A refused or unanswered change raises a
  [setting error](troubleshooting.md#setting-errors) and the entity keeps its value.
- A doorbell takes a limited number of chimes switched on (a T8217: 7). Switching on
  one more is refused with the limit, and nothing is written: switch another chime off
  first.
- A Wi-Fi Doorbell Chime 2 (T8026) or eufy Doorbell Chime mini (T8028) is written
  through its repeater first, which the integration does not do. Its ringtone and
  volume are sensors and its switch a binary sensor (volume range 1 to 100), diagnostic
  and disabled by default, showing what the doorbell stores.
- Which chimes a doorbell lists follows the account's device list: a chime added,
  removed or renamed in the eufy app shows after **Refresh device list**, which reloads
  the integration and removes the entities of a chime that is gone.
- The doorbell's own chime list setting has no entity: it names each chime by serial
  and network address. No state or attribute shows a chime's serial.
- On the [camera card](card.md) the ringtone, volume and switch of each chime the
  integration writes are in the doorbell's **Doorbell & chime** tab, each chime with its
  own rows. The read-only sensors of a T8026 or T8028 are not shown there.

## Standalone battery cameras and doorbells

- A camera, doorbell or video lock without a HomeBase is its own device with an alarm
  panel, battery, signal, camera and buttons.
- It is reached on demand when its model is on the eufy app's on-demand list (such as
  the T8170, the SoloCam C20 or a 4G Starlight Camera) or is marked as a battery device
  (such as the Solar Wall Light Cam S120 or most battery doorbells). A camera or doorbell
  without bundled settings is reached on demand when the eufy app files its model under
  battery cameras, or when eufy's cloud lists both a battery level and a charging source
  for it. The second can differ between two units of one model, such as the Battery
  Doorbell 8212. Other models keep a connection, such as the wired doorbells, the Wall
  Light Cam S100 or the eufyCam C31. A camera or doorbell the eufy app reaches only over
  WebRTC (such as the SoloCam E50 or eufyCam E52) is served as in [WebRTC
  stations](#webrtc-stations). Which locks on their own are reached on demand is listed
  under [Locks](#locks). The points below are for one reached on demand.
- Home Assistant keeps no connection to it, so it sleeps. Guard mode, battery and signal
  come from eufy's cloud: read at each start or reload of the integration (one
  device-list read for the account with its saved session, a sign-in only when that
  session has run out or eufy no longer accepts it, as for the hourly refresh) and then
  hourly, so they can be up to an hour old. Opening its [HomeBase
  card](homebase-card.md#limits) reads them again, at most once a minute, when eufy lists
  its per-mode actions; that read is skipped while the saved session has run out.
- Arming, every button, every capture and each detection's picture wake it (about
  10 s) and cost battery.
- Its local storage is not read, since each read would wake it: no storage entities.
  Their rows from an earlier release are removed at the next start.
- Its detections reach Home Assistant only with
  [Cloud push](#cloud-push) on; without it, its detection sensors stay off.
- A key problem (it rejects its key, or eufy has no usable key for it) shows as a repair,
  as for a HomeBase ([troubleshooting.md](troubleshooting.md#repair-issues)). Its
  entities stay available; its commands, captures and live view fail until the next
  connection that succeeds, which also clears the repair.

## WebRTC stations

Reported working by users:

- a HomeBase Professional S1: camera state, detections, settings, and live view of nine
  camera models. One user's views often lagged, and some showed no picture.
- the [live view behind a HomeBase 3](#live-view-over-webrtc-behind-a-homebase) of a Video
  Doorbell S4 (T8215) and C31 (T8223).

Still experimental, declared from the eufy app and not tested on hardware:

- arming over WebRTC, sound and Talk;
- a camera, doorbell or lock on its own;
- an NVR (one user got live view from a Network Video Recorder S4, T8N00), the Network
  Video Recorder E5 (T7000) and the MindBase (T8040);
- live view behind a HomeBase Mini, and of other models behind a HomeBase 3.

How it works:

- The eufy app reaches some stations only over WebRTC: the HomeBase Professional S1
  (T9000), the Network Video Recorder S4 (T8N00) and E5 (T7000) and the MindBase
  (T8040). It reaches some cameras, doorbells and locks on their own (without a
  HomeBase) the same way: the eufyCam S4 (T8172, T8172E), eufyCam E52 (T8174), SoloCam
  E50 (T8180), Window Camera E10 (T8404), TrackLight Cam S1 (T8L60), the Video Doorbells
  S4 (T8215), C45 (T8217), C31 (T8223) and C30 (T8224), a T8170 (such as a SoloCam S340)
  from firmware 3.4.0.0 unless the 7th character of its serial is 2, and the Smart Lock
  E38 (T8532) and S4 Max (T85M1) from firmware 2.0.0.0. With the option **Stations and
  live view over WebRTC** off (the default), such a device and the devices paired to it
  are left out, and the repair **eufy device needs the WebRTC option** names them.
  A Smart Lock E38 (T8532) or S4 Max (T85M1) on its own keeps lock and unlock over
  eufy's MQTT broker ([Locks](#locks)); only its camera, settings and events are left
  out.
- One of these cameras, doorbells or locks on its own that an earlier release served
  over its local connection is left out until the option is on; the repair names it.
  Where its entry in eufy's device list lacks what the WebRTC link needs, it stays out
  even with the option on, with the repair **eufy device needs WebRTC** (such a lock
  keeps its lock and unlock, as above).
- With the option on, they get the entities of any station and its devices: the alarm
  panel (arm Home, arm Away and disarm), settings, storage (not on a device reached on
  demand) and events. Custom modes and schedules are shown, not set, as for every
  station.
- A battery camera or doorbell on its own and a lock on its own are reached on demand,
  as one over the local connection is
  ([above](#standalone-battery-cameras-and-doorbells)): the link comes up for an
  operation and closes once it was idle for the model's keep-alive time, 60 s on a
  T8174, T8180, T8532 or T85M1, 300 s on a T8172, T8172E, T8217 or T8L60, and within 5 s
  on a T8170, T8215, T8223 or T8224. The Window Camera E10 keeps its link. None of these
  cameras gets pan/tilt, preset or zoom entities.
- Live view: most camera models behind a HomeBase Professional S1, NVR or MindBase get
  live view and **Capture live image**, over a WebRTC live call as [behind a
  HomeBase](#live-view-over-webrtc-behind-a-homebase): the same sound and Talk, not
  authenticated, only partly encrypted, with the same waits. A call refused with 480 also
  ends the station's own link, which comes back by itself.
- One camera per station is live at a time, and the camera a viewer opened last wins:
  opening another camera ends the view that is open. The camera card then stops and says
  so, also one that still waits for its picture; a player that reconnects by itself does
  not take the station back; open the camera again for that. A view is not ended while a
  clip is recorded from it or somebody talks through it, nor by Home Assistant's own
  `camera.record` of another camera. A camera opened meanwhile in the camera card, or in
  another player over WebRTC, starts by itself if the clip or Talk ends within about a
  minute (about 40 seconds in the card without WebRTC); in another player over HLS, open
  it again. While one camera's view is open,
  another camera's clip recording is refused with a message, and its **Capture live
  image** keeps the image shown. Several viewers of one camera share its view. A view
  asked while another camera's live image is being taken waits for that image. Right
  after a view closes, the station can refuse the next one for a moment.
- A camera, doorbell or video lock on its own that the eufy app reaches only over WebRTC
  gets live view and **Capture live image** the same way, not tested on hardware. Its
  link stays up while the view is open; the keep-alive time above counts from the view's
  end.
- No recordings or event videos. Behind such a station there are no HD event images
  either (those come from the recording): with **Event image** on "HD only" a detection
  shows no image, and **Refresh event image** shows the newest event's thumbnail whatever
  **Event image** is set to.
- On such a camera, doorbell or video lock on its own each detection wakes the device for
  a picture, which costs battery, as on [any camera without a HomeBase](#camera-images).
  With **Event image** on "Thumbnail only" it takes no live picture, but the device still
  wakes for the thumbnail. Over WebRTC Home Assistant does not wait for the full size.
- Detections of its cameras need [Cloud push](#cloud-push): the library has no proof
  the station sends them locally, and the repair **eufy detections need cloud push**
  says so.
- The link is set up through eufy's WebRTC signaling server, as the eufy app does, and
  then runs directly between Home Assistant and the station where it can, else over
  eufy's relay, also at home; see [network.md](network.md#lan). The relay sees
  addresses, times and amounts of data, and whatever the link does not encrypt.
- A held link is kept open by small messages, about 46 MB a day. A link on which nothing
  arrives for 11 s (8 s for the station's first message) is replaced by a new one. After
  three connects in a row on which the station sent nothing Home Assistant calls it less
  often, with pauses of up to about a minute, so it can notice that late that the station
  is back; a command given meanwhile can fail.
- Over this link a station's positive answer code counts as success, as in the eufy app,
  also where the local connection reports an error. A setting then shows the written
  value until the next read. Arming is the exception: after such an answer the
  alarm panel shows the asked mode only once the device reports it or a read shows it,
  else arming fails with an error. No device is known to answer so.
- Storage entities as for any station. A MindBase (T8040) reports no wear, health or
  formatting state, so it gets its disk's and eMMC's size, used and free space and its
  disk's temperature only.
- With the option on and the device still left out, the repair **eufy WebRTC device
  still missing** says what to do; see
  [troubleshooting.md](troubleshooting.md#repair-issues).
- Turn the option off if such a station misbehaves; the reload leaves it out again.
  Its debug log is under `eufy_home_security.rtc`.

### Live view over WebRTC behind a HomeBase

- The eufy app streams some cameras behind a HomeBase 3 or HomeBase Mini over WebRTC,
  decided per model, station and firmware (for example a Video Doorbell S4, T8215).
  With the option off they offer no stream, and the card shows `No live view for this
  model`.
- With it on, such a camera gets live view where the library opens it on the WebRTC live
  call: through the station's eufy signaling server, as the eufy app does. A T8223 or
  T8224 also gets the station's data call, which carries some of its live commands, as
  in the eufy app. The HomeBase itself stays on its local connection.
- Such a view fails when the camera does not take the request within 20 s, or sends no
  first picture within 20 s after it did; signing in and placing the call come before
  that. A running view ends after 10 s without a picture.
- Users got a picture from a Video Doorbell S4 (T8215) and C31 (T8223), each behind a
  HomeBase 3; other models are not tested on hardware.
- Such a view has the camera's sound where the camera sends it as AAC-LC. Sound in
  AAC-ELD, which a T8215 may send, is left out. Not tested on hardware.
- **Talk** in the [camera card](card.md#what-the-card-shows) works on such a view where
  the eufy app has it for the model (not tested on hardware). It needs no live sound, so
  a switched-off microphone does not stop it; a camera that sends its sound in AAC-ELD
  cannot be talked to until its microphone is off and the view was opened again. The
  first press on a view can take up to about half a minute, as the station may need
  another call for it. One Talk per camera at a time; another camera of the station can
  be talked to meanwhile. On a Video Doorbell C31 (T8223) or C30 (T8224) on its own a
  press within 10 s of opening the live view can fail once: press again.
- Such a view is not authenticated and only partly encrypted, as in the eufy app:
  someone on the network path, eufy's relay included, can watch parts of it, and someone
  on the path or a host that forges the station's address can disturb it, end it or
  replace its picture. Do not base a security decision on it.
- **Capture live image** and the live still (the live snapshot option) take the picture
  from the live call: the next keyframe of a live view open on that camera, else a call
  placed for the picture and ended after it, which wakes a battery camera. Such a
  picture has no size, and full resolution does not apply. A capture may take several
  minutes before it gives up (each call step has its own wait). Such pictures are taken
  one at a time per HomeBase, beside its other image fetches (detection images, Refresh
  image), which do not wait for them. Event images come from the HomeBase as for its
  other cameras.
- A live view opened while a call placed for such a picture runs waits for that call to
  end, usually a few seconds and at most about 5 minutes; past that the view fails (open
  it again). The camera card gives up after 60 s without a picture. A call refused with
  480 ends the HomeBase's other live views over WebRTC, as the library logs in to the
  WebRTC server again.
- The diagnostics download names each camera's live grade and its reason under
  `live_support`.

## Cloud push

**Cloud push for detections** option, off by default.

Detection events from a T8910 sensor behind a HomeBase 2 arrive through cloud
push. Whether a HomeBase 3 also delivers these events over LAN is unverified.
The separate [Motion Activity](#local-motion-sensor-activity) event derives activity
from the last-motion timestamp, including local parameter reads, and does not require
cloud push.

- Home Assistant listens for eufy's push messages, as the eufy app on a phone does.
  The app keeps working.
- Needed for the detections (sensors, detection event, event image) of every station
  that does not send them over the LAN: a standalone camera, a HomeBase 2 and its
  cameras, or a station model not yet checked. A HomeBase 3 reports its cameras'
  detections over the LAN without it.
- Motion Activity and Recording Activity do not require cloud push.
  See [Local camera activity events](#local-camera-activity-events).
- Notifications from Home Assistant only: keep **Notification** on in the security mode
  and this option on where the station needs it, and turn off the eufy app's
  notifications in the phone's own settings. Home Assistant receives eufy's push
  messages through a registration of its own, so silencing the app on the phone does not
  stop them; the mode's Notification switch does. Not tested.
- While it is off and such a station is set up, the repair **eufy detections need
  cloud push** names the stations; its **Fix** switches the option on and reloads.
- A detection that arrives both over the LAN and from the cloud fires once. When a
  later push of the same detection names a more specific kind (motion, then a
  person, pet, vehicle or identified person), that kind's sensor turns on and the
  detection event fires again with the new kind.
- A HomeBase 2 detection push carries no picture path of the station; when it names a
  picture of its own (the face eufy recognised, or an event picture), that picture is
  the camera's event image (`image_source` `push_picture`), fetched from eufy's cloud
  without waking the camera. eufy's encoded pictures are decoded; a picture protected
  by the eufy app's Video Encryption setting is not shown (a repair names the camera, see
  [Camera images](#camera-images)). Not with the Event image
  choice HD only. Declared from the eufy app's behaviour, not tested on a HomeBase 2.
- A HomeBase 2 detection's recording is found by camera and time once it has finished:
  then its selected keyframe replaces the event image and, with **Save event videos**, its
  video is copied ([Camera images](#camera-images)). Not tested on a HomeBase 2.
- A standalone camera's detection image follows [Camera images](#camera-images):
  each detection wakes the camera.
- Push messages pass through eufy's and Google's servers (see
  [network.md](network.md#firewall)). While that connection is down, they arrive
  late or not at all.
- Starts in the background after the integration has loaded; a failed start is
  retried, from 1 minute up to every 30 minutes.
- While push is not running, the repair **eufy cloud push is not running** is shown;
  it clears by itself when push runs again.

## Power and storage state

Read from the HomeBase's parameter report, refreshed every 45 seconds by
default (or faster on eligible stations when configured); nothing wakes a
camera. Each entity appears once its device reports the value; a value its device
stops reporting shows unknown. The code meanings are declared from eufy's app code,
not checked against the app's display.

A device whose model has no battery level in the eufy app gets no **Battery**,
**Charging**, **Solar charging**, **Solar intensity**, **Battery temperature** or
**Working days** entity. Such devices include a mains-powered camera or most wired
doorbells (the HomeBase still reports a charging field for them), the Siren (T8970; the
E20 sirens keep theirs), the Keypad (T8960), the Entry Sensor (T8900; the E20 keeps its),
the Water and Freeze Sensor (T8920), the Smoke Alarm Listener (T8931) and the Doorbell
Chime mini (T8028). A **Battery low** binary sensor, where the device reports one, stays.
The Siren (T8970) gets a **Battery voltage** sensor instead (below). The T8910
motion sensor also gets Battery voltage instead of Battery percentage: although its
vendor settings declare a battery level, the reported value is a voltage reading.
Rows an earlier release created for such a device are removed at setup; their history
stays in the recorder, and automations on those entity ids stop working.

| Device | Entity | Type | Shows |
|---|---|---|---|
| Camera | **Charging** | binary sensor (battery charging) | Charging from any source. Attributes `solar_charging`, `power_source` (raw source code: 0/2 none, 1 USB, 3 AC, 4 built-in solar, 5 USB + built-in solar, 6/8 external panel, 7/12 external + built-in, 20 connected panel; other codes as reported) |
| Camera | **Solar charging** | binary sensor (battery charging) | Charging from a solar source |
| Camera | **Solar intensity** | diagnostic sensor | Raw solar input, 0 at night or without a panel; scale differs by model |
| Camera | **Battery temperature** | diagnostic sensor, °C | |
| Camera | **Working days** | diagnostic sensor, days | Days since the last USB charge |
| Camera | **Detected events**, **Recorded events** | diagnostic sensors, total increasing | Counted since the last USB charge; as automation triggers see [Automation triggers](#automation-triggers) |
| Motion or entry sensor | **Battery low** | diagnostic binary sensor (battery) | The sensor's own low-battery flag |
| Siren (T8970) | **Battery voltage** | diagnostic sensor, V | The battery's voltage, read from the raw battery value the siren reports (measured by one user on two T8970 sirens, not confirmed by eufy); exists from setup on, unknown until reported, and while outside 2.6-3.4 V (a cell below 2.6 V, or a rechargeable cell above 3.4 V). Attribute `battery_voltage_raw` (the raw value, also outside that range) |
| Motion sensor (T8910) | **Battery voltage** | diagnostic sensor, V | Reported conversion of the raw battery value at 0.1 V per unit, based on six contributor multimeter observations; unknown outside the conservative 2.6-3.4 V window or before a usable reading. Attribute `battery_voltage_raw` retains the raw value, including outside the window. The independent Battery low flag remains available. |
| HomeBase, or a camera that is its own station | **Storage problem** | diagnostic binary sensor (problem) | On when the storage status is not one the app shows as normal for that model. Attribute `storage_status` (raw code) |

**Disk and eMMC** entities (used, free, size, used percentage, temperature, wear,
problem, formatting) come from the HomeBase's storage record, read every 30 minutes.
Each HomeBase gets only the figures its record carries: a HomeBase 2 from firmware
3.3.7.7 reports sizes only (below that, see the next paragraph), a HomeBase mini its
eMMC only. A HomeBase that refuses the storage query gets none.
An entity an earlier release created for a figure the HomeBase does not report is removed.

A camera without a HomeBase (not one reached on demand, see
[above](#standalone-battery-cameras-and-doorbells)), a HomeBase 2 on firmware below
3.3.7.7 and the models T8001, T8002, T8020 and T8023 report
their local medium, a microSD card or a built-in eMMC, as a status with a size. They
get **eMMC used space**, **eMMC free** and **eMMC size** (off by default), named eMMC
whatever the medium, **Local storage usable** (diagnostic binary sensor) and **Local
storage** (diagnostic sensor: Normal, No card, Corrupted, Other problem, or Not usable
for a normal status without a size). The state is the eufy app's meaning of the status
for that model. While the device reports no size (no card) the sizes show unknown; a
medium that is not usable but reports a size keeps its figures. They fill in without a
reload once a card is in place.

**Firmware update** entities also carry, when reported: `subsystem_firmware` on the
HomeBase (version strings by parameter id; the subsystems are unnamed) and
`siren_actions` on a camera (raw siren action per guard mode, keyed `away`, `home`,
`custom_1`…).

## Automation triggers

One trigger per subsection; replace the entity ids with your own. To add one, open a pull
request that edits this section.

### Recording Activity event

Use the camera's **Recording Activity** event directly:

```yaml
triggers:
  - trigger: event.received
    target:
      entity_id: event.front_door_recording_activity
    options:
      event_type:
        - counted
actions:
  - action: button.press
    target:
      entity_id: button.front_door_refresh_event_image
```

This automation requests the camera's latest event image when recording
activity is observed. Use your camera's actual event and refresh button
entity IDs. The newest recording may not yet be ready when the event fires.

For supported HomeBase cameras in the HD image modes, the integration already
updates the latest image on Recording Activity. Running this refresh automation
as well can fetch the recording twice, and the button press adds a still to the
event history. The automation remains useful in Thumbnail only mode, or you can
replace its refresh action with a notification. For motion activity, use its
**Motion Activity** event instead.

See [Local camera activity events](#local-camera-activity-events)
for attributes and limitations.

### A recording was counted

Where the diagnostic counter sensor is available, the following alternative
trigger can also be used.

The camera's **Recorded events** sensor rises when the camera records. It works in a
security mode whose Notification switch is off, where the **Detection** event does not
fire ([Detections in the security mode](#detections-in-the-security-mode)).

```yaml
triggers:
  - trigger: state
    entity_id: sensor.front_door_recorded_events
    not_from: [unavailable, unknown]
conditions:
  - condition: template
    value_template: >-
      {{ trigger.from_state is not none and trigger.to_state is not none
         and trigger.to_state.state | int(0) > trigger.from_state.state | int(0) }}
actions:
  - action: notify.notify
    data:
      message: >-
        Front door recorded
        {{ trigger.to_state.state | int(0) - trigger.from_state.state | int(0) }} event(s)
```

- `not_from` and the condition skip a restart or reload (the change to and from
  unavailable, the entity added or removed) and the counter's reset after a USB charge.
- The station counts a recording some seconds after it starts. The sensor shows the
  count at the next station refresh: normally every 45 seconds, or at the configured
  faster interval for an eligible station when fast camera activity polling is enabled.
  Actual notification delay also depends on when the station updates its counter,
  so the polling interval is not a guaranteed detection latency. Several recordings
  between refreshes fire once; `to - from` is their number.
- It carries no time, kind, picture or clip. Where the **Detection** event fires, an
  automation on both notifies twice.

### A detection was counted

The same trigger on **Detected events** (`sensor.front_door_detected_events`) fires when
the camera's detection count rises. It can rise without a recording; how often depends on
the camera and its settings. The limits above apply.

## Device settings

- A device's settings come from the library's data for its model (product code).
  Each is keyed by eufy's own setting identifier (`nightvision_type_new`,
  `power_manager_mode`); names, units and option labels are the library's, in
  English, with the eufy app's titles where the app has one ("Working Mode",
  "Clip length").
- Some models list one setting under two identifiers; the one the app does not use
  (for example `nightvision_type` beside `nightvision_type_new`) is registered
  disabled.
- A setting the library can write is a control of the kind the library names for it:
  switch (on/off), select (a choice), number (a slider, or a box for a long range),
  or text. A camera's lamp is a light (below).
  - A numbered scale is a number, not a choice: detection sensitivity 1–7 is a slider.
  - A setting with several choices on at once is one switch per choice, named
    "Detection types: Pet". A toggle changes that one choice; the others stay. This
    covers detection types and the HomeBase's mode-switch notifications.
  - Some on/off settings share one device value with others (the HomeBase's
    notification switches). A toggle changes only its own part. It is refused, with
    nothing sent, while the device does not report that value and the next point does
    not apply.
  - A camera without a HomeBase may never report such a shared value (a T8410's detection
    types). A change then starts from the last value known, usually eufy's cloud copy,
    which is read hourly. It can undo another detection type changed in the eufy app
    since then; press **Refresh device list** first to avoid that.
- The **Camera** switch turns a camera on or off; a camera turned off stops detecting
  and recording.
- A setting's device class and unit follow what the library says its value means,
  never its identifier:
  - a length of time is a duration in the library's unit (seconds on every bundled model);
  - a percentage is in %;
  - a temperature has no unit and no device class: the model data does not say
    Celsius or Fahrenheit;
  - a point in time (a glass-break sensor's last break) is a timestamp, unknown while
    none is recorded;
  - a time of day is text (`20:00`);
  - an on/off status is a binary sensor of class door (on = open), tamper, battery
    (on = low), moisture, cold, sound (a siren ringing), smoke or problem (a fault, or a
    device at the end of its service life);
  - a status made of on/off parts (a smoke sensor's) is one binary sensor per meaning
    of its parts, on while any part of that meaning is on: **Smoke** (smoke class; an
    alarm or a high alarm), **Problem**, **End of life** (problem class), **Low battery**
    (battery class), and **Alarm muted** and **Testing** without a class (Home Assistant
    has none for them). Unknown until the device reports its status. Declared from the
    eufy app, not tested on hardware: whether a test press also turns **Smoke** on is
    not known. A meaning a later release no longer gives loses its binary sensor at the
    next start.

  A setting sensor has no state class, so Home Assistant keeps no long-term
  statistics for it and a unit change never raises a statistics issue.
- A camera's lamp is a **light**, named as the eufy app names its switch (**Light**,
  **Spotlight**; a track light's second lamp **Zoom spotlight**), wherever the library
  can switch it in the camera's setup. It turns the lamp on and off and, where the
  camera's brightness setting is writable, sets the brightness: a brightness with levels
  (Low, Medium, High = 40, 70, 100 % on a eufyCam 3) takes the nearest level, a range
  the percent within its bounds, and 1 % or less turns the lamp off, as the eufy app
  does. A turn-on with a brightness writes the brightness first, then switches the lamp
  on if it is off. On and off are verified on a eufyCam 3 behind a HomeBase 3 and a
  standalone SoloCam S340, the brightness on the eufyCam 3; other models are declared
  from the eufy app.
  - The light replaces the lamp's switch of earlier releases: `switch.<camera>_light`
    becomes `light.<camera>_light` (`switch.<camera>_spotlight` becomes
    `light.<camera>_spotlight`), and the switch's registry entry is removed at the next
    start. What you set on the switch carries over to the light: its entity id, also one
    you changed (`switch.garden_lamp` becomes `light.garden_lamp`; Home Assistant adds
    `_2` when another light already has that id, and the log names the id the light
    got), its name, icon, area, labels and voice assistant aliases, which voice
    assistants it is exposed to, and whether you hid it. An enabled switch gives an
    enabled light, also with **Enable newly added entities** turned off in the
    integration's system options; a switch you disabled gives a disabled light. Unlike
    the switch, a configuration entity, the light has no category, so it shows in
    auto-generated dashboards; it keeps the voice assistant exposure stored for the
    switch, and where none was stored each assistant treats it as any new light.
    Automations, scripts and dashboards that used the switch still need the light entity
    and `light.turn_on` / `light.turn_off`.
  - A light you made from the lamp's switch with **Switch as X** holds the switch's
    voice assistant exposure (the helper moves it from the switch to its own light), and
    the integration's light gets that exposure instead. Home Assistant removes a helper
    that is loaded (or being set up) when the switch is removed, and the integration's
    light then replaces the helper's light: it takes its entity id
    (`light.<camera>_light`, or the one you gave it, also when you change it before the
    helper is removed) and what you set on it (name, icon, area, labels, aliases,
    whether you hid or disabled it), so automations that use the helper's light keep
    working. A helper that is not loaded stays, with its light unavailable: the
    integration's light then takes the next free id (`light.<camera>_light_2`) and the
    switch's settings. You can delete the helper and change the integration's light's
    entity id to `light.<camera>_light`. When several helpers wrap the switch, the first
    one making it a light counts. A **Switch as X** helper that makes the switch
    anything other than a light (a fan, a lock) is removed by Home Assistant with the
    switch, and nothing takes its place.
  - The lamp's brightness setting stays an entity, disabled on a new install (the
    light sets it); one you already have stays as it is. The lamp's colour temperature
    and its other settings (**Lighting**, motion-activated lighting, schedules) stay
    their own entities; the light offers no colour temperature.
  - Where the eufy app disables the lamp's control while a setting such as
    **Lighting** is off, the light refuses to switch, with nothing sent, until that
    setting is on. While that setting is not reported, the light switches.
  - A lamp whose switch is not read from the camera's lamp report (the T8442 and
    T8L60) is marked as assumed state. One the camera never reports (the T870G) is too,
    and shows the value set from Home Assistant, as any control the device never reports
    back.
  - A lamp the camera can only report in its setup (a Wall Light Cam S100 behind a
    HomeBase) gets no light: its read-only sensor stays.
- A status it can only read is enabled: one the eufy app shows on the device card
  (an entry sensor's door, tamper or low battery) is a sensor or binary sensor, with
  the device class above where its value has a meaning; one the app shows on a
  settings page is listed under Diagnostic. A
  status the device has not reported shows unknown. The door (and tamper) state
  follows each open and close as the HomeBase reports it, without waiting for the
  scheduled station refresh.
- A setting it can only read but the app offers as a control is a diagnostic sensor
  or binary sensor, disabled until you enable it. A value the app does not show, one
  another entity already gives (battery, firmware update in progress), a status made
  of several fields, a code the device card shows only as an icon (connection
  type, Wi-Fi level), and a setting it can neither read nor write have no entity.
  Their rows from an earlier release are removed at the next start.
- A setting value made of several fields is never shown as the state: the state is
  unknown and the attribute `value` holds the fields, or the value as the device
  reported it when it does not parse. Fields that locate your home (`location`,
  `latitude`, `longitude` and their short forms `lat`, `lng`, `lon`) and address fields
  (a name whose last word is `address` or `addr`: `home_address`, `routerAddr`, so a
  network or e-mail address too) are left out, at any depth: a light's motion-activated,
  ambient-light and dusk-to-dawn settings can carry them. A text longer than 255
  characters is cut to 255. Such a value gets no control even when writable (a light's
  schedule or motion-activated settings): a sensor when readable, else no entity; the
  text entity of an earlier release is removed at the next start.
- A read-only status an earlier release created disabled is enabled at the next start
  (Home Assistant reloads the integration once), unless you disabled it yourself or
  "Enable newly added entities" is off.
- A setting the library renames keeps its entity: at the next start the entity moves to
  the new setting with its entity id, history and automations. This covers the package
  check switch of the T8213, T8214 and T8214C, and the T8213's view mode
  ([devices.md](devices.md#models-from-eufy-app-code)).
- A doorbell's MiniBase Chime list has no entity of its own: each chime gets a
  ringtone, a volume and a switch ([Doorbell chimes](#doorbell-chimes)).
- **Per-mode actions and delays** (what each camera, doorbell and sensor does in Home,
  Away and Custom 1–3, and each mode's entry and leaving delays) have no entities: the
  [HomeBase card](homebase-card.md) edits them, and the `set_mode_actions` action sets
  the actions from an automation ([Setting a mode's actions](#setting-a-modes-actions)).
  Their switches, numbers and sensors from an older release are removed at the next
  start. A doorbell behind a HomeBase offers the actions the eufy app shows for its
  model, and a camera a light alarm only where the eufy app shows one for it, decided by
  its model and for some models by its serial: none on a eufyCam, eufyCam E, eufyCam 2,
  2C, 2 Pro or 2C Pro, nor on some indoor cameras, SoloCams, floodlights, wall lights
  and other cameras, as the eufy app; a light alarm already on there stays on when
  another action of the mode is written (declared from the eufy app, not tested).
- A write shows the written value at once.
  - The station refuses it or does not apply it: one of the setting errors in
    [troubleshooting.md](troubleshooting.md#setting-errors); the entity keeps the value
    last reported. The error names the station that answered and, for a device behind
    a HomeBase, the device before the setting.
  - No answer in time: error *setting unconfirmed*; the entity shows unknown until
    the next update shows the value in force.
  - A control the device never reports back is marked as assumed state: unknown until
    you set it from Home Assistant, then the value you set; unknown again after a
    restart or reload; after a write with no answer in time, unknown until you set it
    again.
- `applies_when` attribute (for example `power_manager_mode=3`, with
  `applies_when_label` "Custom recording"): the setting applies only in that state and
  is unavailable otherwise. On a T8160, clip length, trigger interval and end clip
  early apply only in custom recording. The controlling select names them in its
  `controls` attribute.

## Signing in again

- **Reconfigure** on the entry's ⋮ menu: after the "eufy ended Home Assistant's
  session" repair, a password change, or when eufy looks unreachable. The repair "eufy
  refuses Home Assistant's session" opens the same dialog.
- Leave the password empty to use the saved one. Each submit is one eufy sign-in and may
  send a new code by e-mail.
- If another client holds the session, Home Assistant asks before signing it out.

## Removal

**Settings → Devices & services → Anker eufy Home Security → ⋮ → Delete**. The saved
password, keys and cached images are deleted; with the last account also the dashboard
resources of the bundled cards (remove those cards from dashboards first). The sign-in
hold-off is kept, so removing and re-adding cannot trigger eufy's lockout. Event
history files stay.
