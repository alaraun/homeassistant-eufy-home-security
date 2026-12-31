<p align="center">
  <img src="https://raw.githubusercontent.com/alaraun/homeassistant-eufy-home-security/main/custom_components/eufy_home_security/brand/logo.png" alt="eufy" height="80">
</p>

# Anker eufy Home Security for Home Assistant

[![Marketplace](https://img.shields.io/badge/Marketplace-listed-41BDF5.svg)](https://www.home-assistant.io/integrations/marketplace/)
[![Home Assistant](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Falaraun%2Fhomeassistant-eufy-home-security%2Fmain%2Fhacs.json&query=%24.homeassistant&label=Home%20Assistant&suffix=%2B&color=41BDF5&cacheSeconds=3600)](https://www.home-assistant.io/)
[![Release](https://img.shields.io/github/v/release/alaraun/homeassistant-eufy-home-security)](https://github.com/alaraun/homeassistant-eufy-home-security/releases)
[![CI](https://github.com/alaraun/homeassistant-eufy-home-security/actions/workflows/ci.yml/badge.svg)](https://github.com/alaraun/homeassistant-eufy-home-security/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/alaraun/homeassistant-eufy-home-security)](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/LICENSE)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-support-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/alaraun)

Control of eufy Security HomeBases and the devices paired to them, and of standalone
eufy cameras: alarm panel, detections, camera stills, live video, pan/tilt presets,
lights and device settings.

Where a device allows it, Home Assistant talks to it directly on your network. The eufy
cloud is still used for sign-in, the device list and device keys; for detections from
standalone cameras and a HomeBase 2 (cloud push, when switched on); for a station that
Home Assistant cannot find on its own network and to wake a battery camera, both through
eufy's servers; and to connect a station, or a camera, doorbell or lock on its own, that
the eufy app reaches only over WebRTC, or to stream a camera it streams that way behind
a HomeBase, through eufy's signaling server and, where no direct
connection comes up, its relay. The protocol work is done by the
[`eufy-home-security`](https://pypi.org/project/eufy-home-security/) library
([source](https://github.com/alaraun/python-eufy-home-security)), which Home Assistant
installs automatically. Library bugs that show without Home Assistant go to [its issue
tracker](https://github.com/alaraun/python-eufy-home-security/issues).

> [!WARNING]
> Beta. Only the devices in
> [Supported devices](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/devices.md)
> are tested, and a minor release may change entities or options. Keep the eufy app
> installed. Not affiliated with or endorsed by Anker or eufy.

<p align="center">
  <img src="https://raw.githubusercontent.com/alaraun/homeassistant-eufy-home-security/main/docs/images/camera-card.png" alt="A eufy camera with live view and setting controls on a dashboard" width="600">
  <br><sub>The camera card that comes with the integration: one or several cameras, live view, pan/tilt, presets, history and settings.</sub>
</p>

## Supported devices

| Device | In Home Assistant |
|---|---|
| HomeBase | alarm panel for the security mode, siren where supported, storage, event history |
| Cameras: battery and wired, on a HomeBase or standalone, indoor pan & tilt, floodlight and wall light cameras | camera with stills, live video where the model supports it, detections, pan/tilt and presets, the lamp as a light, settings |
| Video doorbells | as a camera, plus a ring event, quick responses, each MiniBase Chime's ringtone, volume and switch, and a siren (sound, light or both) where the eufy app offers them (the chimes and the siren declared from the eufy app, not tested on hardware) |
| Motion and entry sensors | motion or door binary sensor, battery or tamper where reported; the T870G also a siren (sound, light or both; declared from the eufy app, not tested) |
| Smoke sensors | smoke, problem, end of life, low battery, alarm muted and testing binary sensors |
| Smart locks, video smart locks and Wi-Fi locks without a HomeBase included, where the library reads their state | lock showing locked, unlocked or jammed, with lock and unlock where the library sends the lock's command (reported working on a T8510 behind a Wi-Fi Bridge; the rest declared from the eufy app, not tested on hardware) |
| Garage door cameras (T8452, T8453) | a garage door per door, open and close where a motor is connected |
| Sirens, water and freeze, glass-break and smoke sensors (T8970, T90R0, T8920, T90G0, T90S0) | an alarm test siren that runs the eufy app's short alarm test (declared from the eufy app, not tested), optionally repeated for a set time (reported on a T8970, not tested); the T8970 also a battery voltage sensor (measured by one user, not confirmed by eufy) |
| Stations, and cameras, doorbells and locks on their own, that the eufy app reaches only over WebRTC (HomeBase Professional S1, NVR, a eufyCam S4 on its own) | with an option that is off by default: alarm panel, settings, storage and events, and live view, one camera per station at a time (users report an S1 working, live view included; [the rest](docs/usage.md#webrtc-stations), arming, sound, Talk and an NVR among them, is still experimental); a Smart Lock E38 or S4 Max on its own locks and unlocks over eufy's MQTT broker without the option |
| Keypads and other eufy devices | added as devices, with the settings the library knows |

Only some models are tested on hardware; the others follow the eufy app's own model
data. Model by model:
[Supported devices](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/devices.md).

## Requirements

- Home Assistant **2026.11.0** or newer, with ffmpeg (included in Home Assistant OS
  and the official container) for 4K stills.
- Home Assistant on the same LAN as the HomeBase is the fastest path (host networking in
  Docker). A station on another subnet or at another site connects through eufy's
  servers (not behind a symmetric NAT); one on another subnet can be given its address
  in the options instead. Firewall, reverse proxy and browsers: [Network and
  security](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/network.md).
- Live view reads each camera from Home Assistant's own port on `127.0.0.1`: TLS on
  that port works, an `http: server_host` bound only to a LAN address does not
  ([stream access](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/network.md#stream-access)).
- A eufy account that sees the HomeBase: the owner's, or one it is shared with. Use a
  separate account for Home Assistant: a sign-in elsewhere with the same account ends
  Home Assistant's session, so accept the owner's invitation from Home Assistant's
  repair, not on a phone.

## Installation

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=alaraun&repository=homeassistant-eufy-home-security&category=integration)

1. **Settings → Marketplace** → search for **Anker eufy Home Security** (or use the
   button above).
2. **Install** it, and restart Home Assistant if the Marketplace asks for it.

An install added as a custom repository needs no change: the Marketplace lists it from
its catalog and keeps updating it.

Manual: download the source archive of the latest
[release](https://github.com/alaraun/homeassistant-eufy-home-security/releases), copy its
`custom_components/eufy_home_security` into your configuration's `custom_components`
directory and restart.

## Setup

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=eufy_home_security)

1. **Settings → Devices & services → Add integration → Anker eufy Home Security**.
2. Enter the eufy account's e-mail and password. This is one eufy sign-in; the
   session is kept, so a restart does not sign in again while it lasts.
3. Every HomeBase, its paired devices and every standalone camera appear as devices.

eufy allows only a few sign-ins per account per day
([details](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/network.md#eufy-account)).
Home Assistant signs in when you set it up, sign it in again (re-authentication,
**Reconfigure**, the repair for an ended session) or choose a new sign-in country (Home
Assistant's own country too, while the sign-in country option is empty). By itself it
signs in only when the saved session has run out or eufy no longer accepts it (then once
more for that request, never in a retry loop). It holds sign-ins back while eufy is
refusing them and after 3 in 6 hours on one eufy cloud, and waits for you after another
client ended its session or eufy rejected the saved password.

Devices added to the eufy account later: press **Refresh device list** on the
**eufy account** device. A device paired to a HomeBase the entry already has also shows
up by itself within the hour; a new HomeBase or standalone device needs the press.

To stop Home Assistant connecting to an unused standalone camera, disable its
device in Home Assistant. The affected account entry reloads and leaves that
camera out, while keeping its device and entity registry entries. This also
applies when the camera is shared between eufy accounts. Disabling a camera
paired to a HomeBase does not stop the HomeBase's connection.

Re-enable the device to use it again. Reload the integration if Home Assistant
does not reload it automatically.

The camera card comes with the integration: edit a dashboard → **Add card** →
**eufy camera**
([Camera card](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/card.md)).
So does a card per HomeBase: **eufy HomeBase**
([HomeBase card](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/homebase-card.md)).

## Documentation

| | |
|---|---|
| [Usage](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/usage.md) | options, alarm panel, camera images, event history and videos, live video, pan/tilt, settings and lights, signing in again, removal |
| [Camera card](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/card.md) | the dashboard card that comes with the integration: install, options, layout, writes |
| [HomeBase card](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/homebase-card.md) | the HomeBase's dashboard card: security mode, what each device does per mode, arming groups, settings, status |
| [Supported devices](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/devices.md) | tested models, settings, adding a device, reporting a new device |
| [Network and security](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/network.md) | LAN, firewall, reverse proxy, browsers, accounts, stored data |
| [Troubleshooting](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/docs/troubleshooting.md) | debug logging, diagnostics, repair issues, known limitations |
| [Changelog](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/CHANGELOG.md) | changes per release |

Bugs and feature requests:
[issues](https://github.com/alaraun/homeassistant-eufy-home-security/issues), with the
integration's diagnostics download attached.

## Support

This project is built in spare time and is free to use. If it is useful to you,
donations are welcome. They are voluntary, buy no support or priority, and are not
tax-deductible.

- [Ko-fi](https://ko-fi.com/alaraun)

Donated eufy hardware helps develop future features; please get in touch first.

## License

[MIT](https://github.com/alaraun/homeassistant-eufy-home-security/blob/main/LICENSE). eufy
and Anker are trademarks of Anker Innovations; the eufy logo identifies the devices this
project works with.
