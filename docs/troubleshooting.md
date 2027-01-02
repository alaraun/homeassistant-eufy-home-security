# Troubleshooting

## Debug logging

```yaml
logger:
  logs:
    custom_components.eufy_home_security: debug
    eufy_home_security: debug
    firebase_messaging: debug  # cloud push only
```

Or at runtime: **Settings → Devices & services → Anker eufy Home Security → ⋮ →
Enable debug logging**.

Passwords, codes, captcha answers, a device's HomeKit setup code and setup link and a
station's P2P license are logged as `***`. Serials are shortened to their model prefix
and last 4 characters; account ids, tokens, MAC addresses (a station's Wi-Fi MAC
included), family ids and cpuids to their last 4. Read a log before sharing it.

## Adding the account

"Home Assistant could not reach eufy" covers every failure without its own message
(network, eufy's answer, the device list after the sign-in). The log then has one
warning `eufy sign-in did not complete: <error>` from `custom_components.eufy_home_security`
naming the cause; attach it to an issue. No entry exists yet, so turn on debug logging
in `configuration.yaml` (above) for the full request trail.

"eufy accepted the sign-in but then refused to list the devices": the dialog keeps the
sign-in while it stays open. Wait a few minutes, then submit the same e-mail, password
and country: for the first hours after that sign-in (6, or without a limit when it
needed a code from an e-mail) this asks only for the devices again, without a sign-in or
a new code. Any change, or closing the dialog, makes the next submit a new sign-in. If
it happens twice, attach a debug log to an issue.

"eufy refused the sign-in with your new sign-in country": Home Assistant signed in there
first. Submit the same password once more: it then goes to the country used before, which
starts the account again. The new country keeps its
[repair](#repair-country-waiting).

"eufy refused the sign-in without saying that the password is wrong" can show here, on
re-authentication and on **Reconfigure**: each submit is a new sign-in, so wait a few
hours. If it happens twice, attach a debug log to an issue. An account that is already
set up opens the re-authentication dialog at the first such refusal.

When eufy accepts the sign-in of an account that is already set up but refuses the
session, Home Assistant runs on from the saved account and tries the session again at
each refresh, without opening a dialog. The log then has a warning `cloud state refresh
failed` with `right after its login` at each hourly refresh. Home Assistant signs in again
by itself after a wait ([network.md](network.md#eufy-account)), but not when that sign-in
needed a code from an e-mail: then the repair [eufy refuses Home Assistant's
session](#repair-session-refused) shows.

When eufy asks for a captcha, the dialog shows its picture. If the picture is missing
or hard to read, turn on **Show another picture** and submit: that is not a sign-in,
while each answer is. When the dialog says it could not show the picture, the debug log
has a line `eufy's captcha picture is not shown` with the picture's length and format,
never the picture itself; attach it to an issue.

## Live view without sound

With [debug logging](#debug-logging) on, open the live view for a few seconds and close
it. The log then names the sound of that view: `audio is AAC-LC: delivered` means that
sound reached Home Assistant, so look at the player or the camera's microphone; a line
with `delivered as it came` means that the player may not support that kind of sound; one
with `not delivered` means that the camera sends a kind of sound the integration does not
play; `audio: none` at the end of the view means that the camera sent none. Attach these
lines to an issue.

## Diagnostics

Download the file right after the problem, **before** you restart Home Assistant or
reload the integration: both empty its lists of the last connects and commands. An entry
that is not loaded (its setup failed, for one) gives a short file: its state, the reason
and its options.

**⋮ → Download diagnostics** on the integration entry: session health (in each station's
`session`, `connect_path` and `connects_by_path` say whether its links come up on the
LAN, `lan`, or through eufy's servers, `rendezvous`, and `lan_reply_blocked` whether a
station on Home Assistant's network needed eufy's servers because its LAN reply did not
arrive; `conn_init_reply` the shape of the station's last handshake reply;
`last_connects` and `last_commands` its last 20 connects and its last 20 commands, live
views and failed reads: what a connect was for, how each ended and how long ago; after a
rejected key, `key_probe` which other key Home Assistant holds opens the station's
reply, by key number; `key_override` the key numbers of a key chosen in the repair,
which `cache` and the account report (`override_cipher_id`) show too, never the key; for
a station reached over WebRTC, `rtc` how far its connects got: steps, answer codes and
candidate types, no addresses (no `relay` among the client's own is normal: it is
offered only when no direct path is up in time); in `last_attempts` the last 10
connects, each with its answers, its `end` and, where the link came up, how long it was
up, how many messages of each type the station sent and what ended it (`link`); how the
newest answered call carried its key and IV, as labels only, never the key (kept when a
later call is refused or goes unanswered); and `commands_returned_unopened`, commands
the station handed back unopened; for a camera behind it streamed on a WebRTC live call,
`rtc_live_call` what the newest call received: media packets, heartbeats, frames, FEC
and audio packets, NAL types, the frame trailers the station adds and how they checked
out, drops by reason, and the reports and keyframe requests sent, counts only), LAN
warnings, storage figures, event-video copy counters (`recording_sync`; each camera's
recordings given up for Local Advanced Encryption in `pin_protected_by_camera`;
`codec_changes` counts the MP4s the sync stored after a recording's first because its
video codec changed, `station_recordings.fetch_codec_changes` those a Save stored, and
`station_recordings.plays.codec_changes` the changes plays went on past), cloud push
state (`push`; each station's cloud pushes counted by product line in
`events_received_by_product_line`: `eufy_security`, `eufy_care` for a baby camera,
`eufy_pet` for a pet camera), whether the security mode in force sends each device's
detections (`detection_delivery`), whether each camera gets a live stream and why
(`live_support`: its grade, `verified`, `declared` or `unknown`, and the library's
reason), each camera's running or last live view since the integration was loaded
(`live_views`: whether it runs, the picture size and how often it changed, counted anew
after a video-codec change; no entry before the first picture, or when the last view got
none), options (fixed station addresses only as their count), `models` (how the library
knows each product code; see [devices.md](devices.md#other-models)),
`skipped_devices` (each device the integration builds nothing for, by shortened serial,
and the library's reason: `webrtc_only` and `rtc_unavailable` are the devices of the
three WebRTC repairs below and those paired to them) and `account_report`: every device
eufy's lists name for the account, whether the integration serves it, its firmware, and
whether eufy's keys for it are usable (after a rejected key, `opens_rejected_reply_of`
names the eufy key number whose key opens that station's reply; a restart or reload
clears the reply until the station rejects its key again); `unserved_devices` lists each
device no station of the entry serves and what serves it (`mqtt`: a Wi-Fi lock served
over eufy's MQTT broker; `other_account`: another account entry's; `none`: nothing
serves it, such as another eufy product). For a lock the account report names the
[settings](usage.md#lock-settings) eufy lists, without their values. Serials are
shortened and device names removed; no key leaves Home Assistant. The account report asks
the eufy cloud a few questions on the existing session (never a sign-in), so the download
takes a few seconds. It works for an account where no device was found too.

Whoever reads the file can tell that an arming command, a lock command or a live view
happened and how long before the download. The two lists do not say which mode was set
or whether a lock was locked or unlocked, but `detection_delivery` names the mode in
force at the download. Live views over WebRTC (`rtc_live_call` has the newest one's
counts, without a time) and lock commands over eufy's MQTT broker are not listed.
`live_views` shows which cameras were watched since the integration was loaded, over
WebRTC too, and whether a view was running at the download, without times.

## Repair issues

Each repair's **Learn more** link opens its row below; a repair with a **Fix** links
it from the fix's text instead. The media and firewall repairs link the page that
explains their fix.

An ignored repair stays ignored through restarts and reloads while the case it names
stays the same. A repair that lists cameras, stations, devices or invitations shows
again once that list changes, an entry added or one gone; any repair shows again after
it cleared and comes back (Home Assistant forgets an ignore once the repair is
withdrawn). An ignored repair of a device no longer in the account is kept, hidden,
until the integration entry is removed; one of a standalone device disabled in Home
Assistant, until the device is enabled again.

| Issue | Meaning | Fix |
|---|---|---|
| <a id="repair-session-replaced"></a>eufy ended Home Assistant's session | another client signed in with the same account | **Fix**, which signs the other client out; see [network.md](network.md#eufy-account) |
| <a id="repair-session-refused"></a>eufy refuses Home Assistant's session | eufy accepted the last sign-in with one of your sign-in countries, with a code from an e-mail, and then refused the session it gave. Home Assistant runs on from the saved account and tries the session again at each refresh, but does not sign in by itself: each sign-in e-mails a new code | wait, as it clears once eufy accepts the session; or, 6 hours after the last sign-in at the earliest, **Fix**, which names the country and opens the sign-in dialog for it: submitting that is a new sign-in, and the dialog then asks for the new code. Submitted too early, it sends nothing and says so. The sign-ins for your other countries stay as they are. If eufy refuses that session too, attach a debug log to an issue. After a restart of Home Assistant it shows again at the first refresh eufy refuses: after a minute, or within the hour with the session check off |
| <a id="repair-country-waiting"></a>eufy asks for a sign-in with a country, or eufy does not serve a sign-in country yet | eufy does not serve a sign-in country that Home Assistant did not try first: Home Assistant's own country changed while the option **eufy sign-in country** is empty, the options were saved while the account was not loaded, or the country waited already before an update of the integration. The countries before the change stay in use, and their devices work as before. A country you removed is not signed in to again: when its session ends, its devices still work locally, but get no new event pictures and nothing else new from the eufy cloud, and the repair says so within two hours. Once eufy serves the new country, devices that it does not list leave Home Assistant. The repair names each country with the reason and says whether Home Assistant tries again | when eufy asks for a code or for the characters in a picture, or refuses the session of the new country, **Fix**, which opens the sign-in dialog for that country; the devices of the account are unavailable until the sign-in ends or the dialog is closed. It takes two of the 3 sign-ins Home Assistant makes in 6 hours; when fewer are left, it sends nothing and says so: try again 6 hours after the last sign-in. When eufy refused the password for the new country, **Fix** too: that dialog needs a typed password, because the saved one is not sent to this country again by itself (repeated failed sign-ins lock the account for 24 hours). It takes one sign-in, or two when eufy then asks a question; when the first was the last of the 3, an e-mailed code cannot be used: try again after 6 hours. A password eufy accepts is saved for all your countries. Otherwise wait, or choose another country in the options ([network.md](network.md#eufy-sign-in-country)). Going back to the countries before normally needs no new sign-in, unless the session of one has ended |
| <a id="repair-login-limited"></a>eufy is refusing sign-ins | a sign-in was needed and eufy refused it | wait until the time it names (when it names none, wait a while before any sign-in); each early attempt can restart the wait. It clears at that time, or at the next start of the integration that needs no sign-in |
| <a id="repair-login-budget"></a>Home Assistant is holding back eufy sign-ins | the integration's own limit of 3 sign-ins per 6 hours on one eufy cluster is used up; every sign-in country on that cluster, extra countries included, counts against it | wait until the time it names; it clears then, or at the next start that needs no sign-in |
| <a id="repair-key-rejected"></a>A station or camera rejects its key | the device refused its key after one refetch, so Home Assistant cannot connect to it. The fix's text says what Home Assistant found: no other key it tried opens the device's answer (the text gives how many it tried), one held under another key number does (eufy files the device's key under another number), or an earlier copy of the same key number does (the device still uses an earlier key); in those cases another fetch likely brings the same key | **Fix** allows one more key fetch, or, for those three findings, lets the device use another key of its owner that it accepts ([below](#a-device-that-rejects-eufys-key)); before either, download the diagnostics and open an issue with them |
| <a id="repair-credentials-refreshed"></a>Fetched the key again | the key was refreshed; information only (the variant "with a sign-in" used one eufy sign-in) | dismiss |
| <a id="repair-account-id-mismatch"></a>HomeBase stamps its events with another eufy account | commands may be ignored | check that the account is the owner or the owner shared the HomeBase with it |
| <a id="repair-cipher-unavailable"></a>eufy has no key for a station or camera | eufy holds no key for the key number the device uses, so Home Assistant cannot connect to it | in the eufy app, on the owner's account, check the device is there and shared with this account, then reload; asked again at most once an hour otherwise |
| <a id="repair-cipher-key-missing"></a>eufy sends no key for a station or camera | eufy answers for the key number the device uses but without the key, so Home Assistant cannot connect to it; signing in does not help | reload; asked again at most once an hour otherwise. If it stays, open an issue with the diagnostics download |
| <a id="repair-key-unusable"></a>eufy serves no usable key for a station or camera | eufy serves no key for the device's connection method, so Home Assistant cannot connect to it; fetching again or signing in does not help | open an issue with the diagnostics download |
| <a id="repair-connection-unsupported"></a>A station or camera answers in a connection form not supported yet | the device answers Home Assistant's connection request in a form the integration does not read yet (the repair names the reply's length and version), so Home Assistant cannot connect to it and its commands fail at once (a lock, the alarm panel, a siren, a setting, pan/tilt, presets, zoom, a quick response or a HomeBase card write with a message naming it; a garage door in the log); fetching the key again, signing in, a reset or a retry does not help. It clears when the device connects, for example after a firmware update | open an issue with the diagnostics download |
| <a id="repair-no-devices"></a>No eufy devices found | no eufy region lists a device for the account | check the account sees the devices in the eufy app and the **eufy sign-in country** option matches the country the app signs in with, add the country of anyone who shared a home with it as an extra country (experimental; [network.md](network.md#eufy-sign-in-country)), or turn on **Look for devices under every sign-in country on each refresh**, press **Refresh device list**; see [network.md](network.md#eufy-regions). Still none: open an issue with the diagnostics download |
| <a id="repair-pending-invites"></a>eufy invitation not accepted | the account has an invitation it has not accepted (a home or device shared with it; with devices listed, read on **Refresh device list**; a read that misses a region keeps the invitations of that region); the repair names the home or device and who sent it | **Fix** shows each open invitation in turn, with a code field when the sender protected it; after the last one Home Assistant reloads and asks eufy once more for the devices. When a region of a listed invitation did not answer and none was found, **Fix** says so and the repair stays: when Home Assistant has no session in that region, it reloads the account to sign in there again, then open the repair again; when eufy refused the sign-in under that extra country, waiting does not help: remove the country from **Extra eufy sign-in countries** if the shared home is not under it, or save any change of the extra countries, which asks eufy once more under every country (saving them unchanged asks nothing); otherwise try again later. Or accept it in the eufy app, signed in with this account, then **Fix** loads the devices. See [network.md](network.md#eufy-account) |
| <a id="repair-station-p2p-id-unsupported"></a>eufy station not supported | eufy lists a station whose P2P id local connections do not accept; the eufy app does not connect to it locally either. The repair names it by its model and last four serial characters. It and its paired devices are left out, except a lock the eufy app locks over eufy's MQTT broker (such as a Smart Lock E38, T8532), which keeps its lock and unlock ([usage.md](usage.md#locks)); the account's other stations work | none in Home Assistant; it is checked again on every reload and **Refresh device list** |
| <a id="repair-station-webrtc-only"></a>eufy device needs WebRTC | eufy lists a station, or a camera, doorbell or lock on its own, that the eufy app reaches only over its WebRTC connection (decided per model and firmware as the eufy app does, e.g. the HomeBase Professional S1 T9000, the NVR T8N00 or a eufyCam S4 T8172 on its own; [usage.md](usage.md#webrtc-stations) lists them), but its entry in eufy's device list lacks what Home Assistant needs to connect that way (`webrtc_only` in the diagnostics). It and its paired devices are left out, named by model and last four serial characters, except a Wi-Fi lock paired to a station, which is served over eufy's MQTT broker, and the lock and unlock of a Smart Lock E38 (T8532) or S4 Max (T85M1) on its own, also over that broker ([usage.md](usage.md#locks)); the account's other devices work | none in Home Assistant, the WebRTC stations option included; it is checked again on every reload and **Refresh device list**. If it stays, open an issue with the diagnostics download |
| <a id="repair-station-webrtc-option"></a>eufy device needs the WebRTC option | eufy lists such a device whose entry has what the connection needs, while the option **Stations and live view over WebRTC** is off (`rtc_unavailable` in the diagnostics). It and its paired devices are left out, named as above, with the same locks kept | turn the option on; [usage.md](usage.md#webrtc-stations) lists what users report working and what is still experimental |
| <a id="repair-station-webrtc-unavailable"></a>eufy WebRTC device still missing | the option **Stations and live view over WebRTC** is on, but Home Assistant could not load the WebRTC part of the eufy library (the `aioice` package), so such a device is still left out (`rtc_unavailable` in the diagnostics), with the same locks kept as for **eufy device needs WebRTC** | restart Home Assistant, which installs a missing `aioice`. If the repair stays, look in the log for `aioice` or `Requirements for eufy_home_security` errors, and open an issue with the diagnostics download (`skipped_devices` shows `rtc_unavailable`) |
| <a id="repair-device-serial-unsupported"></a>eufy device not supported | eufy lists a device whose serial number is not only letters and digits; it is left out (a station with its paired devices) | none in Home Assistant; if the device shows in the eufy app, open an issue with the diagnostics download |
| <a id="repair-variant-reset"></a>Some eufy settings show extra copies | a setting with several versions on a device has versions the eufy app does not use enabled (from an older release, or before the integration recorded who set them); the repair lists the devices | **Fix** disables the versions the eufy app does not use and enables the one it uses where it is disabled, then reloads if it enabled one; nothing is deleted, and controls you enabled or disabled yourself stay as they are. Ignore it to keep them; see [devices.md](devices.md#settings) |
| <a id="repair-media-not-persistent"></a>Camera event history is not kept | no host directory mounted at `/media` (Container) | see [usage.md](usage.md#event-history) |
| <a id="repair-push-needed"></a>eufy detections need cloud push | cloud push is off, and a station does not send its cameras' detections over the LAN (a standalone camera, a HomeBase 2, a model not yet checked); their detection sensors stay off | **Fix** switches cloud push on and reloads; or ignore it to leave push off; see [usage.md](usage.md#cloud-push) |
| <a id="repair-mode-holds-detections"></a>No detections from some cameras in a mode | the security mode in force has the **Notification** action off for the cameras it names, so the station sends none of their detections while that mode is in force; they keep recording. Not raised while disarmed | in the eufy app: Security mode → the mode → each camera → Notification on (also notifies your phone; to keep the phone quiet, see [usage.md](usage.md#cloud-push)); see [usage.md](usage.md#detections-in-the-security-mode). Where the station supports per-mode actions, the `set_mode_actions` action can also switch it ([usage.md](usage.md#setting-a-modes-actions) lists those stations). Clears when a mode that sends them is in force or the setting changes. To keep the mode silent, ignore it: the ignore covers that mode and the cameras the repair names, and lasts through restarts and reloads; when the mode leaves and comes back, or a camera joins or leaves the list, the repair shows again. To turn it off for every mode, switch off the option **Repair when a security mode holds detections back** ([usage.md](usage.md#options)) |
| <a id="repair-lan-reply-blocked"></a>eufy stations on this network connect through eufy's servers | a station on Home Assistant's own network does not get its replies to the local search through, so each link is set up through eufy's servers; commands and video stay on the LAN, but a reconnect needs the internet. The repair lists each station's address | allow all UDP from that address in the firewall on the Home Assistant host, then reload the integration; see [network.md](network.md#firewall). Clears after the next link over the LAN; ignore it to keep the path |
| <a id="repair-recordings-pin-protected"></a>Some recordings of a camera cannot be saved | the camera's recordings are protected by the eufy app's Local Advanced Encryption, whose key needs a PIN Home Assistant neither asks for nor stores; event videos skips them and the card cannot play them. Raised when such a recording is first met; gone once event videos saves a later recording of the camera, or after a reload or restart unless ignored, and back only for a new one | in the eufy app: Settings > Security > Media Content Encryption → Local Advanced Encryption off, for new recordings; those made while it was on stay encrypted and play in the eufy app. See [usage.md](usage.md#event-videos) |
| <a id="repair-pictures-video-encrypted"></a>Event pictures of a camera cannot be shown | the camera's event pictures (thumbnails, recordings' first frames, push pictures) are protected by the eufy app's Video Encryption (Local Advanced Encryption), so the camera keeps its previous image. Raised by each such picture; gone once a later event picture of the camera is shown, or after a reload or restart unless ignored | in the eufy app: Settings > Security > Media Content Encryption → Local Advanced Encryption off, for new pictures; **Capture live image** still shows a live picture. See [usage.md](usage.md#camera-images) |
| <a id="repair-push-not-running"></a>eufy cloud push is not running | cloud push is on but not receiving; detections of standalone cameras and a HomeBase 2 are late or missing | retries by itself; check internet access and the log, or switch the option off; see [usage.md](usage.md#cloud-push) |

The four key repairs above (rejects its key, has no key, sends no key, no usable key)
clear by themselves at the next connection to the device that succeeds. While one is
open, a station Home Assistant keeps a connection to has its entities unavailable; a
camera, doorbell or lock reached on demand
([usage.md](usage.md#standalone-battery-cameras-and-doorbells)) keeps its entities on
its last known state, but its commands, captures and live view fail.

### A device that rejects eufy's key

When the repair finds no other held key that opens the device's answer, one held under
another key number, or an earlier copy of the same key number, **Fix** opens on two
choices:

- **Fetch eufy's key once more**: allows one more key fetch, then reloads.
- **Look for a key the device accepts**: Home Assistant checks the keys of the device's
  owner that it holds, then asks eufy once for the owner's keys, and keeps the key that
  opens the device's answer, for that device only. It never signs in. Then it reloads,
  and the device connects with that key. The eufy app offers no such choice. A user
  reported it working on a SoloCam S340. On a shared (member) account the kept key belongs
  to the owner and may also open the owner's other devices.

While the kept key works, the device stays on it, also after eufy corrects its own key.
Home Assistant drops it by itself when eufy's key opens the device's answer again, when
the kept key stops working, or when the device names another key number or changes
owner; a rejection after that brings the repair back. To go back to eufy's key yourself,
open **Configure** and choose **Go back to eufy's key for a device**, offered while a
device uses a kept key: it removes the key and reloads. Home Assistant reports the
removal only after the reload has read it back from its storage.

The choice ends without changing anything when Home Assistant holds no rejected answer
of the device (it has not answered since the integration started: send it a command,
change one of its settings, start a live view or capture an image of it, since a battery
camera, doorbell or lock on its own connects only for one of these, or wait until it was
tried again), when the device uses the older connection method, for which a key cannot
be checked, when eufy's key works (again; use the other choice), or when none of the
owner's keys fits (left to try: remove the device in the eufy app and add it again). The
repair stays open in each case.

## Setting errors

An error that names a station names the one that answered: the HomeBase for a camera or
sensor behind it, which the error then names before the setting, as Home Assistant names
the entity. "Hallway Hub refused the change to Garage Cam Light" is the HomeBase
Hallway Hub refusing the Light of the camera Garage Cam. A HomeBase's own setting, and
a standalone camera's, names the station once ("Porch Cam refused the change to Light").

| Error | Meaning | Entity shows |
|---|---|---|
| "{station} took the change to {target} but did not apply it." | the station acknowledged the write and did not act on it; check that the device is online and try again | the value last reported |
| "Nothing was sent to {station}: the change to {target} has to keep a value the device holds now, ..." | the setting is written together with others, and the device did not report the current value, so the change could have overwritten them; check that the device is online and try again | the value last reported |
| "{station} refused the change to {target}." | the station refused the value | the value last reported |
| "{station} answered that the device does not support changing {target}." | the station answered that the device does not support the change | the value last reported |
| setting unconfirmed | no answer in time; the write may still apply | unknown until the next update (a control the device never reports back: until you set it again) |
| does not accept this eufy account | the station refused the request for the account it was sent under (an arm, a setting, a siren, a pan/tilt or preset command, a record action, a HomeBase card change, the camera card's Station list); an entity's or action's error for a device behind a HomeBase names the device too. Trying again changes nothing. In the eufy app, check that the station is shared with this account | a setting entity the value last reported; nothing is recorded or saved |
| "{target} was not switched, and nothing was sent: the eufy app turns the lamp's control off while {setting} is off. Turn {setting} on first, in the eufy app or with its switch here." | a camera's light (`{target}`) was turned on or off while the setting that enables its lamp control (`{setting}`, such as **Lighting**) reads off; see [usage.md](usage.md#device-settings) | the state last reported |
| "The doorbell takes at most {limit} chimes switched on and has that many on, so {target} was not switched on and nothing changed." | a MiniBase Chime's switch (`{target}`) was turned on while its doorbell already has as many chimes on as it takes (`{limit}`); switch another chime off first, see [usage.md](usage.md#doorbell-chimes) | off |

## No detections from a camera

**Motion Activity** and **Recording Activity** can still report local
camera activity when detections are not delivered.
See [Local camera activity events](usage.md#local-camera-activity-events).

1. Its **Detections in current mode** sensor reads `not_sent_in_mode`: the security mode
   in force holds its detections back; see
   [usage.md](usage.md#detections-in-the-security-mode).
2. A camera, doorbell or video lock reached on demand (see
   [usage.md](usage.md#standalone-battery-cameras-and-doorbells)) or a camera on a
   HomeBase 2 needs [Cloud push](usage.md#cloud-push).
3. Check the camera's detection settings in the eufy app (motion detection on, the
   detection types).
4. A camera that is also in Apple Home through a HomeBase 3: turn on **Record and Notify
   on eufy** in the HomeBase's HomeKit settings in the eufy app. Without it, the
   camera's detections can be missing from both the eufy app and Home Assistant. It is
   one setting for all cameras of that HomeBase.
5. Still nothing: open an issue with the diagnostics download (it has
   `detection_delivery` per device) and a debug log of a detection.

## A station is unavailable

The log names it: `Station T8030***1234 did not come up (StationUnreachableError)`. A
station on the LAN answers LAN discovery, as does one on another subnet whose address is
set ([usage.md](usage.md#station-addresses)); any other station on another subnet or at
another site is reached through eufy's servers, which needs a working eufy session (the
station's connection key comes from eufy) and outbound UDP 32100-32102 to eufy's
servers; see [network.md](network.md#lan). The diagnostics' `connect_path` shows which
path the last link took.

A single lock that is unavailable while the rest works: eufy lists it as offline, or its
connection to eufy's MQTT broker is down; see [usage.md](usage.md#locks-offline).

## Known limitations

- **HomeBase session limit**: another P2P client or a second Home Assistant instance
  can leave no room for stills or live views; see
  [network.md](network.md#homebase-sessions).
- **Sign-out by another client** is noticed within 6 hours, or at the next command
  that needs eufy.
- **Cameras, doorbells and video locks reached on demand and a HomeBase 2** report
  detections only with [Cloud push](usage.md#cloud-push) on.
- **A HomeBase 2 detection's HD image and video** come only once its recording has
  finished (about the clip length plus 30 s), found by camera and time: no recording of
  the camera that started within 10 s of the detection or was running at its time, by 3
  minutes after the detection's time, gives neither. **Refresh event image** and the
  15-minute copy pass of **Save event videos** still pick the recording up. Not tested
  on a HomeBase 2.
- **A camera that changes video codec during live view** (a battery doorbell that opens
  on HEVC and goes on in H.264) restarts the stream at the change on the open camera,
  without a second wake. The [camera card](card.md) shows a pause of a few seconds over
  WebRTC. When the card picks WebRTC (the camera's last picture was H.264) and the camera
  opens on HEVC in a browser that cannot receive HEVC over WebRTC, the first WebRTC
  session gets sound only; the card opens a second one about 3 s later, which plays the
  H.264 part (in our test the first picture came about 4-6 s after the start, plus the
  camera's wake; the camera woke once). Otherwise such a browser plays the camera over
  HLS from the start.
  Over HLS the picture comes back once HA's playlist holds only the new codec: about
  30-40 s after the change in our test. Home Assistant's own camera views do not reopen
  their player and stay frozen until they are opened again. HA's stream component logs
  `Error from stream worker: Error demuxing stream` at each change for an HLS viewer.
- **Coloured blocks or a smeared picture in live view** of an HEVC camera, with Home
  Assistant 2026.10 or newer: over HLS the player keeps the picture size the view started
  with, and the picture breaks when the camera changes it. Some cameras do so in the first
  seconds of a view, some at a zoom or a preset. Home Assistant has to fix this
  ([core pull request 186371](https://github.com/home-assistant/core/pull/186371)).
  - WebRTC is not affected. Chrome, Edge and Safari play HEVC over it only on a device
    with an HEVC decoder; see [network.md](network.md#browsers).
  - A fixed **Streaming quality** can help, depending on the camera: a user's T8173 stayed
    clean at Ultra 4K but not at Full HD (1080p); another user's T8160 and T8162 showed
    blocks at Ultra 4K too.
  - To check, open the view, wait for the blocks and download the
    [diagnostics](#diagnostics): `size_changes` under the camera's `live_views` counts the
    changes; 0 points to another cause, `null` means unknown (a camera eufy streams over
    WebRTC).
- **Recordings protected by the eufy app's Local Advanced Encryption** are not saved
  or played in Home Assistant (a repair names the camera); see
  [usage.md](usage.md#event-videos). Their event pictures are not shown either (a
  second repair); see [usage.md](usage.md#camera-images).
- **Stations, and cameras, doorbells and locks on their own, that the eufy app reaches
  only over WebRTC** (HomeBase Professional S1, NVR, a eufyCam S4 on its own): only with
  an option that is off by default, without recordings; one camera per station is live at
  a time; see [usage.md](usage.md#webrtc-stations). For one that stays unavailable, attach
  the diagnostics download: its station's `session.rtc` shows how far each connect got.
- Not supported: firmware installation.
