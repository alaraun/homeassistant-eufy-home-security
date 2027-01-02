# Supported devices

Device support comes from the
[`eufy-home-security`](https://pypi.org/project/eufy-home-security/) library
([source](https://github.com/alaraun/python-eufy-home-security)). The
integration adds no per-model code: a model the library knows gets the entities its
capabilities and settings allow.

## Settings

Each device's settings come from the library's settings file for its product code,
generated from eufy's own model data. What the file says decides the entity:

| The library can | Entity |
|---|---|
| write an on/off, a choice, a range or a string | switch, select, number (slider or box) or text, as the library's control says |
| write several choices at once (detection types) | one switch per choice |
| switch a camera's lamp | a light, with brightness where the library can write it; the brightness setting stays, disabled by default ([usage.md](usage.md#device-settings)) |
| only read a status the eufy app shows on the device card (an entry sensor's door) | sensor or binary sensor, enabled |
| only read a status the eufy app shows on a settings page | diagnostic sensor or binary sensor, enabled |
| only read a status made of on/off parts with a meaning each (a smoke sensor's smoke, fault and test flags) | one binary sensor per meaning, enabled |
| only read a setting the app offers as a control | diagnostic sensor or binary sensor, disabled by default |
| only read a value the app does not show, one another entity already gives (battery, firmware update in progress), a status made of several fields, or a code the device card shows only as an icon (connection type, Wi-Fi level) | none |
| neither | none |

Some settings come in several versions; which one the eufy app uses depends on the
device (its firmware, a value it reports, the station it is paired to). The detection
types are one: with or without Human Recognition, for example. Only the version the eufy
app uses for the device is enabled; while the library cannot tell, the first one. It is
checked at every start: when a firmware update or a camera setting changes it, the
controls move over at the next start and Home Assistant reloads the integration once;
after a firmware update the integration reloads by itself within the hour of eufy's
device list naming the new firmware. A version you enabled or disabled yourself stays as
you set it from then on. With "Enable newly added entities" turned off, only versions
the integration turned off itself are turned on again.

Each entity of such a setting has an `in_use` attribute: `true` on the version the
eufy app uses for the device, `false` on the others. It is missing while the library
cannot tell. The versions share one name, and Home Assistant numbers their entity ids
by creation order (`_2`, `_3`), not by version: the attribute tells them apart.
While unused versions are enabled (from an older release, or before the integration
recorded who set them), the repair *Some eufy settings show extra copies* lists their
devices. Submitting it disables the unused versions and enables the version in use where
it is disabled, then the integration reloads if it enabled one; entities you changed
yourself stay as they are. A setting whose version in use stays disabled (you or Home
Assistant disabled it) is left as it is, so the device keeps a working version of each
setting. With "Enable newly added entities" turned off, it enables the version in use
only for a setting of which it disables another version. If the counts change while the
repair is open, submitting shows the new counts first; when nothing is left to change,
the repair closes and goes. Ignore it to keep them.

A model without a settings file in the library gets no setting entities. A newer
library release adds models and controls; update the integration to get them.
A device paired to a HomeBase gets no time zone, clock format, switching
notification or NAS storage settings: the eufy app offers those only for a device
without a HomeBase. Their entities from an older release are removed at the next start.
A paired camera's or sensor's per-mode actions and delays, and the Record and
Notification actions of many cameras without a HomeBase, are edited on the
[HomeBase card](homebase-card.md), not through entities; an automation sets the actions
with the `set_mode_actions` action ([usage.md](usage.md#setting-a-modes-actions)).
Details: [usage.md](usage.md#device-settings).

## Tested models

A device's model in Home Assistant, and its **Model** sensor, is the product name the
eufy app shows for that unit; where the app shows none, the library's name for it.
Some models cover several products, told apart by the serial or the product code: a
T814X is an eufyCam C36 or C37, 4K Edition or not; a T8170 a SoloCam S340, SoloCam
S3n or eufyCam Solo S3, among others. The T8170 tested here is a SoloCam S340.

| Model | Device | Tested on hardware |
|---|---|---|
| T8030 | HomeBase 3 | guard mode, status, storage, detections, event history, stills, settings (clock format), entry and leaving delays of Home, Away and Custom 1 |
| T8160 | eufyCam 3, on a HomeBase | detections, stills, live video and audio, settings (detection sensitivity, trigger interval, clip length, speaker volume, streaming quality, night vision, working mode), the **Light** light on and off and its brightness (Low, Medium, High; verified by the library behind a HomeBase 3) |
| T8170 | SoloCam S340, standalone | guard mode, status, live video, presets, pan/tilt, zoom, settings (detection sensitivity, motion detection, status LED, night vision, record audio, AI tracking, streaming quality, privacy zones, lighting), the **Light** light on and off |
| T8910 | Motion Sensor, on a HomeBase | battery voltage, low battery, signal and Motion binary sensor / motion-only Detection event (HomeBase 2, cloud push verified); Motion Activity (declared from the eufy app; local timestamp observation tested on HomeBase 2) |

A user reported these working behind a HomeBase 3; they are not tested here:

- **SoloCam E42 (T8173):** live video, **Capture live image**, one pan/tilt step in each
  direction, going to a preset and capturing it, the **Light** light on and off, and the
  **Siren** with its `light` tone. Saving or deleting a preset was not tried.
- **eufyCam E40 (T8144):** live video, **Capture live image**, the **Light** light on and
  off, and the **Siren** with its `light` tone. The camera took a brightness; whether the
  lamp changed was not seen.
- **eufyCam 2C (T8113):** live video and **Capture live image**. The camera took the
  **Light** light's command and its picture turned to colour; whether the lamp lit was not
  seen.

## Models from eufy app code

The library knows these models from the eufy app, not from hardware. Their entities
are offered, but none is tested:

| Model | Device | Offered |
|---|---|---|
| T8161 | eufyCam 3C, on a HomeBase | as the T8160: detections, stills, live video, settings |
| T8410 | Indoor Cam Pan&Tilt 2K, standalone | live video, pan/tilt one step, **Sound** and **Crying** sensors; no presets, no zoom |
| T90M0 | eufy Motion Sensor E20 | Motion, a motion-only Detection event and Motion Activity (declared from the eufy app, not tested on hardware) |
| T8900 | Entry Sensor, on a HomeBase | door (binary sensor, on = open; follows each open and close), low battery |
| T90E0 | eufy Entry Sensor E20, on a HomeBase | door (binary sensor, on = open; follows each open and close), tamper |
| T84A1 | Wall Light Cam S100, standalone | **Light** light turns the lamp on and off and sets its brightness (the **Lighting** switch is a separate setting); **Microphone** switch, write-only (assumed state), also behind a HomeBase, where its lamp is no light but a read-only diagnostic binary sensor, off by default |
| T90S0 | eufy Smoke Sensor E10, on a HomeBase | **Smoke** (on in an alarm), **Problem**, **End of life**, **Low battery**, **Alarm muted** and **Testing** binary sensors, from its status; the eufy app's card shows all but **Testing**, the library's reading of the test flags. The HomeBase reports a change at once; also an **Alarm test** siren ([usage.md](usage.md#sirens)) |
| T8931 | Smoke Alarm Listener, on a HomeBase | the T90S0's binary sensors; no **Alarm test** siren |
| T9000 | HomeBase Professional S1 | only with the option [WebRTC stations](usage.md#webrtc-stations): guard mode, settings, storage and events of it and its devices, and live view and **Capture live image** of most camera models behind it, one camera at a time. Users report it working (camera state, detections, settings and live view). The diagnostics download shows how far each connect got and how its link ended ([troubleshooting.md](troubleshooting.md#diagnostics)) |
| T8N00 | Network Video Recorder S4 | as the T9000; live view behind it reported working by one user, the rest not tested on hardware |
| T7000 | Network Video Recorder E5 | as the T9000, none of it tested on hardware; a T8115 behind it gets no live view |
| T8040 | MindBase | as the T9000, none of it tested on hardware; a T8115 behind it gets no live view |
| T8213 | Video Doorbell Dual S330 | **Detection radar mode** (Standard or Advanced) and nine radar distance selects, 1-5 each: **Detection radar sensitivity standard** (every angle at once) in Standard, **Detection radar sensitivity advanced angle a** to **h** (one per angle) in Advanced, each unavailable in the other mode; a mode change resets the distances, as in the eufy app. **Watch view mode** (the two cameras' live-view layout: picture-in-picture in a corner, split view or mirror) replaces **View mode**: an existing **View mode** entity becomes **Watch view mode** at the next start, with its entity id, history and automations; every option it had keeps its name, **Mirror Mode** is added |
| T8203 | Video Doorbell Dual (Wired) | as other doorbells; live video and **Capture live image** on its own, and behind a HomeBase where the library sends its open (declared; live view on its own reported working by users, in a form close to the library's). A live view that pauses keeps running until 28 s without a picture ([usage.md](usage.md#live-video)) |
| T8506 | Smart Lock C220, on its own | a **Lock**, with lock and unlock over its own connection; its short connection reply is read as the eufy app reads it. One whose serial's 7th character is 8 goes through eufy's broker, which serves it no connection: both refused ([usage.md](usage.md#locks)) |
| T8172E | eufyCam S4 or eufyCam Solo S4 (by serial or product code) | camera with battery, the **Light** light, a **Siren** and settings; behind a HomeBase pan/tilt, presets and zoom ([below](#pan-tilt-presets-and-zoom)), and live video, behind a HomeBase Mini (T8025) too, except where the Mini streams it over WebRTC: then only with the WebRTC stations option ([below](#other-models)); on its own the eufy app reaches it only over WebRTC, so it is served, live video included, only with the [WebRTC stations](usage.md#webrtc-stations) option |
| T8352, T8354 | baby cameras | camera entities with **Sound** and **Crying** sensors ([below](#sound-and-crying-sensors)); their cloud pushes reach them, codes with another meaning (safety zone, temperature alarm) go to the bus event ([usage.md](usage.md#baby-and-pet-cameras)). The library has seen a T8354's sound push |
| T8360, T7200, T7203 | baby camera, pet cameras | camera entities, no **Sound** or **Crying** sensor (no bundled settings data); a pet camera's dog detections turn on **Pet**, its pet-only codes (moving, barking, diary, temperature alarm) go to the bus event ([usage.md](usage.md#baby-and-pet-cameras)) |

Report what works and what does not ([below](#reporting-a-new-device)).

## Other models

Every other model the eufy app names is added too, by its kind in the library's
model list (declared from eufy's own model data):

| Kind | Entities |
|---|---|
| Camera, doorbell, video smart lock (T8530, T8531, T8532, T853A, T85M0, T85M1, T85M2, T85V0: the eufy app shows them as cameras) | camera with stills, detection sensors and event, a **Refresh event image** button, and a **Capture live image** button where the library takes a live image (live video, over a WebRTC live call too); a doorbell and a video smart lock also a ring event (a video smart lock's press is declared from the eufy app, not tested). Live video where the library sends the live open the eufy app uses for that model on its station; pan/tilt, presets and zoom as [below](#pan-tilt-presets-and-zoom) (declared from the eufy app, not tested); quick responses as [below](#doorbell-quick-responses); MiniBase Chimes as [below](#doorbell-chimes); a **Siren** where the eufy app offers the model an alarm ([usage.md](usage.md#sirens)); a light for its lamp where the library can switch it ([usage.md](usage.md#device-settings)); a video smart lock with a lock state (T8530, T8531, T8532, T85M0, T85M1, T85V0) also a **Lock** with that state, lock and unlock, and the read-only settings as for a smart lock ([usage.md](usage.md#locks)); a garage-door camera (T8452, T8453) a **Garage door** cover per door ([usage.md](usage.md#garage-doors)). [Talk in the camera card](card.md#what-the-card-shows) uses the library's talkback: a toggle on full-duplex models (needs AAC-LC live audio, except over WebRTC), hold-to-talk on half-duplex (push-to-talk) models. Talk was reported working on a T8210 behind a HomeBase 3 (T8030); other models and hold-to-talk are declared from the eufy app, not tested. |
| Smart lock | a **Lock** showing its state, where the library reads it (the eufy smart locks of the library's support matrix; a Wi-Fi lock no HomeBase of the account serves on a device of its own, with a **Battery** sensor where its model has a level), with lock and unlock where the library sends the lock's command (over its station or eufy's MQTT broker); a lock it cannot send to refuses both and says why (reported working on a T8510 behind a T8021; the rest declared from the eufy app, not tested on hardware; [usage.md](usage.md#locks)). Each lock also shows who last operated it in ``changed_by``, and has a **Lock operation** event ([usage.md](usage.md#locks)); its settings that eufy's device list names, such as auto-lock, are read-only diagnostic entities ([usage.md](usage.md#lock-settings)) |
| HomeBase, keypad, sensor, other | none of a camera; a HomeBase gets its **Siren** where the library sounds its model; a siren or sensor whose alarm is the eufy app's short alarm test (T8970, T8920, T90R0, T90G0, T90S0) gets an **Alarm test** siren, optionally repeated for a set time ([option](usage.md#sirens), reported on a T8970, not tested); the T8970 siren and T8910 motion sensor also a **Battery voltage** diagnostic sensor ([usage.md](usage.md#power-and-storage-state); conversions based on contributor measurements, not confirmed by eufy); the sensor T870G gets a **Siren** with sound, light, and both, as a camera does (declared from the eufy app, not tested on hardware) ([usage.md](usage.md#sirens)) |

Live video with the bare open the eufy app sends these models (declared from the eufy
app, not tested on hardware): on their own the 4G Starlight Camera (T8150, T8151), the
Cam 4G AUS (T8152) and the eufyCam models T8111, T8112, T8113, T8114, T8140, T8142,
T8160C and T8161; the Video Smart Lock S330 (T8530) on its own and behind a HomeBase 1,
2, 3 or Mini, a T8020, T8021, T8023 or T8024.

Behind a HomeBase 1, a HomeBase Mini (T8025), a Wi-Fi Doorbell Chime (T8020), a Wi-Fi
Bridge & Doorbell Chime (T8021), a MiniBase Chime (T8023) or a Repeater (T8024), a camera
or doorbell gets live video as behind a HomeBase 2 or 3, on the station's connection with
the open the eufy app sends there, where the app streams it over P2P; so does the T8217
behind a HomeBase 2. Behind a HomeBase Mini the app streams some models over WebRTC,
decided by the Mini's firmware and the models paired to it: from its firmware 4.0.8.0 the
T8215, T8223 and T8224; from 4.0.8.3 also the T8180, T8217, T8404 and T8L60, and a T8532
or T85M1 from its own firmware 2.0.0.0. Once one of those models is paired to the Mini
(from 4.0.8.3 a T8532 or T85M1 at any firmware too), it also streams the T8172, T8172E,
T8174, T8180, T8217 and T8L60 (from 4.0.8.3 also the T8404) over WebRTC, as well as a
T8170 from its firmware 3.4.0.0 unless its serial's 7th character is 2 and a T8532 or
T85M1 from its firmware 2.0.0.0. Those follow the WebRTC stations paragraph below; a
T8170 among them gets no live view. Declared from the eufy app, not tested behind any
station but a HomeBase 3.

No live video without the WebRTC stations option: cameras the eufy app streams only over
WebRTC (decided per camera, station and firmware as the app does; e.g. some standalone
T8170 from firmware 3.4.0.0, and a C30 behind a HomeBase 3 on the firmware the app streams
it over WebRTC). With the option, most of those behind a station (below) and those on
their own get it.
A camera without live video gets no **Capture live image** button, and the card shows `No
live view for this model`. The diagnostics download names each camera's grade and its reason under
`live_support`.
Behind a HomeBase Professional S1, NVR or MindBase, most camera models get live view with
that option, one camera per station at a time ([usage.md](usage.md#webrtc-stations));
reported working by users behind a HomeBase Professional S1 and by one user behind a
Network Video Recorder S4 (T8N00), declared from the eufy app and not tested behind the
others.
Behind a HomeBase 3 or HomeBase Mini, a camera the eufy app streams over WebRTC gets
live view with the [WebRTC stations](usage.md#live-view-over-webrtc-behind-a-homebase)
option where the library opens it on the WebRTC live call (for example a Video Doorbell
S4, T8215, T8217, T8223 or T8224), with **Capture live image** from that call, sound
where the camera sends AAC-LC, not authenticated and only partly encrypted
([usage.md](usage.md#live-view-over-webrtc-behind-a-homebase)).
Users got a picture from a T8215 and a T8223 behind a HomeBase 3; the rest is declared
from the eufy app, not tested on hardware.
A camera with several lenses opens its live view as the eufy app does: with its lenses
stacked in one picture where the app does so, 8:9 (taller than wide). The card's default
`picture: auto` shows that picture whole; `picture: landscape` crops it to 16:9. Verified with
a T8170 set to the Dual view mode; a camera that stacks its lenses by default (such as the
eufyCam S4) is not tested.

### Pan, tilt, presets and zoom

A camera gets the [pan/tilt entities](usage.md#pantilt-cameras) the library sends for
its model on its station, as the model's eufy app handler does. Declared from the eufy
app, not tested, except the T8170 and what a user reported for the T8173
[above](#tested-models):

| Offered | Models |
|---|---|
| pan/tilt, presets, zoom | T7100, T8170E, T8416, T8425, T8E00, T8E00E; T8172, T8172E, T8174 and T8180 behind a HomeBase only |
| pan/tilt, presets | T8115, T814X, T814XS, T8171, T8173, T817L, T8417, T8419, T8426, T86P2, T8W11, T8W11C; T8L60 behind a HomeBase only |
| pan/tilt only | T8352, T8354, T8401, T8410, T8410C, T8411, T8414 |
| presets only | T8423 |

A camera the eufy app sends every command to over WebRTC (such as a T8170 on its own from
firmware 3.4.0.0, served only with the [WebRTC stations](usage.md#webrtc-stations)
option) gets none of these; their entities from an earlier setup are removed when the
integration starts or reloads (a firmware update takes effect after a reload, which
follows by itself within the hour of eufy's device list naming the new firmware). A
camera with presets but no live video gets the preset entities without **Capture preset
n** buttons, and its **Preset n image** entities stay empty: a preset picture is taken
from live video.

A T8423 can go to its presets, but has no pan/tilt steps and cannot save, replace or
delete a preset or change its default. The station matters too: behind a HomeBase 4 only
the T8115 gets these entities, behind an NVR none.

Zoom reaches the model's largest zoom in the eufy app, 3× (a T8170E too), and 12× on the
T8170 (tested). Whether a camera zooms in dual view follows the eufy app too
([usage.md](usage.md#pantilt-cameras)): a T7100, T8172, T8172E, T8174, T8E00 or T8E00E
does, declared (eufy app); not tested on an S4. The T8174 and T8180 (3× and 5× in the eufy
app) get pan/tilt, presets and zoom only behind a HomeBase where the eufy app reaches them
over P2P (decided per station and firmware, as for live video); on their own the eufy app
reaches them only over WebRTC ([WebRTC stations](usage.md#webrtc-stations)), where the
library sends none of these commands.

### Sound and crying sensors

A camera gets a **Sound** sensor where its model's data has the eufy app's sound
notification setting, a **Crying** sensor where it has the crying one; its
**Detection** event then also fires `sound` or `crying` ([usage.md](usage.md#detections)).
Declared from the eufy app, not tested on hardware:

| Offered | Models |
|---|---|
| Sound and Crying | T817L, T8352, T8354, T8400, T8401, T8410, T8410C, T8411, T8416, T8417, T8440, T8441, T8442, T8W11C |
| Sound only | T8174, T8414, T8419, T8W11 |

Every other model gets neither; its sound and crying pushes go to the bus event.

### Doorbell quick responses

A doorbell or video smart lock gets the [quick response](usage.md#doorbell-quick-responses)
select and action where the library sends its model's quick responses on its station, as
the model's eufy app handler does. Declared from the eufy app, not tested. The stations
are a HomeBase 3 (T8030), HomeBase 2 (T8010), HomeBase Mini (T8025), Wi-Fi Doorbell Chime
(T8020) or Wi-Fi Bridge & Doorbell Chime (T8021):

| Models | Offered |
|---|---|
| T8214, T8214C, T8531, T85M0, T85V0 | behind any of these stations, and on their own |
| T8215, T8217, T8223, T8224 | behind any of these stations; none on their own |
| T8532, T85M1 | behind any of these stations, and on their own below doorbell firmware 2.0.0.0 |
| T8210, T8210C, T8213, T8220, T8222, T8530 | behind any of these stations at or above its firmware bound (below); none on their own |
| T8221 | the action only (it holds no list), behind any of these stations at or above its bound; none on their own |

| Station | Lowest firmware |
|---|---|
| HomeBase 3 (T8030) | 3.8.2.8 |
| HomeBase 2 (T8010) | 3.4.1.8 |
| HomeBase Mini (T8025) | 4.0.6.6 |
| Wi-Fi Doorbell Chime (T8020) | 3.3.0.6 |
| Wi-Fi Bridge & Doorbell Chime (T8021) | 3.2.8.2 |

None behind a HomeBase Professional S1 (T9000), a MindBase (T8040) or an NVR (T8N00,
T7000): the eufy app reaches them over WebRTC, so none with the [WebRTC
stations](usage.md#webrtc-stations) option either. A T8215, T8217, T8223, T8224, T8532
or T85M1 behind a HomeBase 3 or HomeBase Mini gets none on the firmware the eufy app
reaches it over WebRTC on (decided per model, station and firmware, as for live video).
Every other model gets none.

Whether a doorbell gets the select is decided when the integration starts or reloads, so
a station firmware update counts for it from the next reload, which follows by itself
within the hour of eufy's device list naming the new firmware; the action checks at each
call.

### Doorbell chimes

These doorbells and video smart locks keep a list of MiniBase Chimes, and get a
[ringtone, volume and switch](usage.md#doorbell-chimes) per chime the account owns:
T8213, T8214, T8214C, T8215, T8217, T8223, T8224, T8531, T8532, T85M0, T85M1, T85V0.
Declared from the eufy app, not tested on hardware.

| Chime | Entities |
|---|---|
| MiniBase Chime (T8023), Repeater (T8024) | ringtone select, volume slider 1-26, switch |
| Wi-Fi Doorbell Chime 2 (T8026), eufy Doorbell Chime mini (T8028) | read-only: ringtone and volume (1-100) sensors, a binary sensor for the switch, disabled by default; the eufy app writes them through their repeater, which the integration does not do |

A T8215 does not list a T8028. A T8217 takes at most 7 chimes switched on.

Every device also gets:

- status entities (signal, firmware) where the device reports them, and battery where its
  model has a battery level in the eufy app;
- its settings, as [above](#settings).

Nothing about such a model is tested: an entity may show nothing, or a value with an
unexpected meaning.

**Which data a model uses**: diagnostics, `models`, one row per product code of the
account:

| Field | Meaning |
|---|---|
| `state` | `bundled`: the library ships a settings file. `cloud-listed`: no file; eufy lists the settings, no entities. `unknown`: no file, no listing |
| `newer_vendor_data` | `true`: eufy has newer model data than the library's file, which stays in use |

## Adding a device

1. Add the device to the HomeBase or account in the eufy app.
2. If Home Assistant uses a shared account, share the new device to it as well.
3. In Home Assistant, press **Refresh device list** on the **eufy account** device. A
   device paired to a HomeBase the entry already has also shows up by itself within the
   hour.
   An invitation the shared account has not accepted then shows as the repair **eufy
   invitation not accepted**; accept it there.
   A device under a sign-in country that listed none before needs the option **Look
   for devices under every sign-in country on each refresh** first; see
   [network.md](network.md#eufy-regions).
4. For a pan/tilt camera, press **Refresh presets** once.

## Removing a device

- Every device of the account that eufy's device list no longer names is removed from
  Home Assistant with its entities, at each start or reload of the integration and at
  **Refresh device list**. A removed extra sign-in country takes its devices this way,
  also when eufy refuses the new list at that reload.
- A paired device goes at the press; a HomeBase or standalone camera that left the
  list goes at the reload the press starts.
- A device eufy still lists is kept, also one Home Assistant builds nothing for (a
  camera whose HomeBase is not on the list). A list with no device at all removes
  nothing.
- A device the list no longer names can also be deleted on its device page; a listed
  device cannot.

## Reporting a new device

Report a model whose `models` row is not `bundled`, has `newer_vendor_data`, or
whose settings misbehave. Open an issue with:

1. **Diagnostics**: **Settings → Devices & services → Anker eufy Home Security → ⋮ →
   Download diagnostics**, before a restart or reload
   ([why](troubleshooting.md#diagnostics)). Serials are shortened, names removed. The
   `models` block gives the product code and how the library knows it.
2. **Model and firmware** from the device page.
3. **What works and what does not**, per entity.
4. **A parameter dump**, from the library's command line on a host on the same LAN:

   ```bash
   uv tool install eufy-home-security
   eufy-security login
   eufy-security --redact-serials status --raw
   eufy-security --redact-serials coverage
   ```

   The command line signs in to eufy itself: with Home Assistant's account it ends
   Home Assistant's session, so use another account the home is shared with. Its
   cache in `~/.config/eufy-security/` holds the password; delete it afterwards.
5. **For a setting**: the entity's unique id or key (`nightvision_type_new`), `status --raw`
   before and after changing it in the eufy app, plus the app's name for the setting
   and the value chosen.

Never post passwords, full serials, email addresses, IP addresses or recordings.

How the library grades and proves a model is in its own documentation: the support
matrix (`docs/reference/devices.md`) and the guide to adding a device
(`docs/how-to/add-a-device.md`), and how its settings files are regenerated
(`docs/how-to/regenerate-models.md`).
