# Network and security

## LAN

- The fastest path is Home Assistant on the **same L2 network segment** as every
  HomeBase: it finds stations by UDP broadcast to port 32108 and opens UDP sessions to
  them.
- A station LAN discovery does not reach (another subnet, another site) connects through
  **eufy's rendezvous servers**, as the eufy app does: the servers name the station's
  addresses and the session is the same as on the LAN (commands, settings, stills, live
  video). A HomeBase or mains camera tries them after one LAN attempt without a reply,
  so its first connect takes about 6 s longer; once a link came through them or while
  its connection key is still cached, and for a battery camera always, from the first
  attempt. It needs a working eufy session (the station's connection key comes from
  eufy) and outbound UDP 32100-32102 to eufy's servers. At another site both routers
  must allow UDP hole punching: a symmetric NAT blocks it, and there is no relay.
  Checked with standalone cameras: a mains camera on another subnet behind a router and
  a battery camera at another site; a HomeBase off the LAN is not tested. A station on
  another subnet or VLAN whose address is set under **Configure → Set a station's
  address** ([usage.md](usage.md#station-addresses)) is searched at that address and
  connects over the LAN instead, while routing carries UDP 32108 to it and its replies
  back.
- A station, or a camera, doorbell or lock on its own, that the eufy app reaches only
  over WebRTC (the [WebRTC stations](usage.md#webrtc-stations) option) is
  reached through eufy's WebRTC signaling server, as the eufy app does, and then over a
  direct or relayed connection the two sides agree on, also when it is on Home
  Assistant's own network. It needs a working eufy session and the internet. The same kind
  of connection carries the live view, live image and Talk of these devices and of the
  cameras behind them, and of a camera the eufy app streams over WebRTC behind a HomeBase
  3 or HomeBase Mini, with that option on. Users report a HomeBase Professional S1 working
  this way, live view included, one user live view behind a Network Video Recorder S4
  (T8N00), and users got a picture from two doorbell models behind a HomeBase 3; the
  others are not tested on hardware.
  Such a live view is not authenticated and only partly encrypted, as in the eufy app:
  someone on the network path, eufy's relay included, can watch parts of it, disturb it
  or replace its picture ([usage.md](usage.md#live-view-over-webrtc-behind-a-homebase)).
- **Home Assistant Container**: use `network_mode: host`. A bridge network does not
  see the LAN broadcast: its stations then connect through eufy's servers, slower and
  only while the internet is up.
- Give every HomeBase and standalone camera a **fixed IP** (a DHCP reservation on the
  router).

## Firewall

| Direction | Traffic | Needed for |
|---|---|---|
| Home Assistant → station | UDP 32108, then UDP to the station | discovery, every local command, stills, live video |
| station → Home Assistant | UDP from a random high port, new every session | replies on the same session |
| Home Assistant → internet | HTTPS to `*.eufy.com`, `security-app.eufylife.com` and `security-app-eu.eufylife.com` | sign-in, device list, device keys, session check |
| Home Assistant → internet | UDP 32100-32102 to eufy's rendezvous servers | connecting a station LAN discovery does not reach, and waking a battery camera |
| Home Assistant → internet | UDP 5062 to the station's eufy signaling server; then UDP to the station or the relay eufy names | [WebRTC stations](usage.md#webrtc-stations) only (also a live view over WebRTC) |
| Home Assistant → internet | HTTPS to `*.google.com`, `*.googleapis.com` and `app-push-*.eufy.com`; TCP 5228 to `mtalk.google.com` | [Cloud push](usage.md#cloud-push) only |

A host firewall that filters inbound UDP must allow **all UDP from each station's
address**: the station's source port cannot be predicted.

A HomeBase or mains camera on Home Assistant's own network whose replies that firewall
drops still connects: the link is set up through eufy's servers, about 2.5 s later, and
commands and video stay on the LAN. But each reconnect then needs the internet and a
working eufy session. The repair **eufy stations on this network connect through eufy's
servers** lists the address of each such station; it clears after the next link that
comes up over the LAN, so reload the integration after changing the firewall. A station
that answers the local search later than 2.5 s can show it once without a firewall in
the way; it then clears at its next link. Ignore it to keep that path; the ignore lasts
until the account is removed or disabled in Home Assistant.

A station reached through eufy's servers needs no inbound rule when every filter on the
way (the host firewall and the router) admits replies by connection tracking: its
answers return as replies to Home Assistant's own packets. A stateless filter still
needs the station's UDP admitted, as above. A router that drops new connections from
an IoT network to Home Assistant does not block this path.

## Reverse proxy

Settings for a proxy (nginx, Caddy, Traefik) in front of Home Assistant:

- Home Assistant: **Settings → System → Network**, enable *Use X-Forwarded-For* and
  add the proxy's address to *Trusted proxies*.
- `/api/websocket`: WebSocket upgrade, read and send timeouts above 60 s (Home
  Assistant pings every 55 s).
- `/api/hls/`: read timeout of at least 65 s. A cold HLS start answers its first
  playlist after about 11 s; a 10 s timeout ends it with a 504 and no picture.
- Live video: the proxy carries WebRTC's setup, not its video. Without a direct path to
  Home Assistant or a TURN relay, the camera card plays HLS (see
  [Browsers](#browsers)).

nginx:

```nginx
location /api/websocket {
    proxy_pass http://homeassistant:8123;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 1h;
    proxy_send_timeout 1h;
}

location /api/hls/ {
    proxy_pass http://homeassistant:8123;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 65s;
}
```

## Browsers

| Browser | Live video |
|---|---|
| Chrome, Edge, Safari | WebRTC (H.264, and HEVC where the device has a decoder for it), first picture in about 5 s |
| Firefox | H.264 cameras over WebRTC; no HEVC over WebRTC, so an HEVC camera gives no picture there, while HLS works, about 11 s to the first picture on a cold start, with [broken pictures](troubleshooting.md#known-limitations) if the camera changes its picture size. The bundled [camera card](card.md) picks the player by the camera's `video_codec` |
| Any, through a tunnel or proxy | WebRTC needs a direct path to Home Assistant or a TURN relay; a tunnel or proxy (such as a Cloudflare Tunnel) passes its setup but not its video. The [camera card](card.md) then plays HLS, started 12 s after a WebRTC start that showed nothing; Home Assistant's own camera dialog runs both at once |

## eufy account

- The account must see the HomeBase: the owner's, or one the owner shared it with in
  the eufy app. A shared home or device shows only after the invitation is accepted;
  until then the repair **eufy invitation not accepted** names it, also when the
  account already lists other devices. Its **Fix** shows each open invitation in
  turn and accepts it from Home Assistant, with the code the sender shared when eufy
  asks for one, then loads the shared devices; after an accept in the eufy app
  signed in with that account, **Fix** only loads them. One Home Assistant cannot
  accept (a home appliance) is passed over and named at the end, to accept in the
  eufy app. Signing Home Assistant's account in on a phone can end Home Assistant's
  session; accepting from the repair avoids that. Invitations are read when the
  account lists no devices, when a start fetches the device list, on **Refresh
  device list** and at the reload it starts: press it after a new invitation
  arrives. A read that misses a region or extra country of the account (no answer,
  or no session there), or cannot ask the region of an invitation the repair names,
  withdraws only what it can see is gone: the repair gains the invitations it found,
  drops those whose own region answered without them, and keeps those of the regions
  that did not answer, also over a reload; after a restart, an ignored repair stays
  as it is until its regions answer. While it keeps one, its **Fix** says not every
  region answered instead of finding none open, and reloads the account to sign in
  to a region Home Assistant has no session in; for an extra country whose sign-in
  eufy refused it names the **Extra eufy sign-in countries** option instead, as only
  a change of the extra countries asks that country again. Accepting is tested with
  a device invitation that needed a code; a home invitation is accepted the way the
  eufy app does it, not yet tested.
- A sign-in from another client ends the earlier session of the same account. Give
  Home Assistant its own account, shared from the owner's app, and accept the
  invitation from the repair; share devices added later again.
- eufy allows only a few sign-ins per account per day and locks the account for 24 hours
  after repeated failures. Home Assistant signs in at setup, on re-authentication,
  **Reconfigure** and the ended-session repair's **Fix**, and when you choose a new
  sign-in country (Home Assistant's own country too, while the sign-in country option
  is empty). By itself it signs in only when the saved session of a eufy region it uses
  has run out or eufy no longer accepts it (at a start, the hourly refresh, the session
  check, or a command or card action that needs eufy, such as a station's or a lock's
  key). The session check and the fetch when a [HomeBase card](homebase-card.md#limits)
  opens are skipped while a session has run out, and the card's fetch never signs in.
  When eufy no longer accepts the session, any other request signs in once more, never
  in a retry loop. When eufy refuses a session right after the sign-in that gave it,
  Home Assistant keeps the session, runs on from the saved account and asks again with
  it at each refresh. By itself it signs in again 6 hours after that sign-in at the
  earliest, then after 12 and 24 hours and once a day while eufy keeps refusing; never
  while it holds a session whose sign-in needed a code from an e-mail, where a
  [repair](troubleshooting.md#repair-session-refused) offers it. It sends no sign-in
  while eufy is refusing them or after 3 in 6 hours on one eufy cloud
  ([repairs](troubleshooting.md#repair-login-budget)), and none by itself after another
  client ended its session or eufy rejected the saved password.
- An account with two-step verification asks for a code at each new sign-in. eufy sends
  it by e-mail, and the setup, re-authentication and **Reconfigure** dialogs ask for it
  after the password. The session is saved; a restart signs in again only once it has
  run out or eufy ended it. A wrong code is asked again; when eufy refuses the answer
  and ends that sign-in, the dialog goes back to the password: signing in again e-mails
  a new code.
- eufy sometimes asks for a captcha at sign-in. The setup, re-authentication and
  **Reconfigure** dialogs then show the picture and a field for the characters; a wrong
  answer shows a new picture. Each answer is a sign-in; **Show another picture** gets a
  new one without a sign-in. Solving a captcha in the eufy app does not help Home
  Assistant's sign-in.

## eufy sign-in country

- eufy lists a device only to a sign-in with the country the device was set up or
  shared under. With another country the account signs in fine but lists nothing.
- Home Assistant signs in with the integration's **eufy sign-in country** option,
  Home Assistant's own country by default (**Settings → System → General**). Set it to
  the country your eufy app signs in with (its sign-in screen shows it).
- A home shared with this account from an account in another country is listed only
  to a sign-in with that country: add it under **Extra eufy sign-in countries**. Each
  extra country signs in once more, on that country's eufy region, and its sign-ins
  count against eufy's daily limit.
- Extra countries are experimental: each is a separate sign-in to the same account and
  can end Home Assistant's eufy session or the eufy app's. Use them only for a shared
  home that is otherwise missing; remove them if the account keeps being signed out.
- While the account is loaded, the options dialog tries a new country before it saves
  anything. That takes one sign-in per new country, or two when eufy asks for a code or a
  captcha, which you answer in the dialog. Home Assistant makes at most 3 sign-ins in 6
  hours, so add two new countries one at a time. When too few are left, nothing is saved
  and the dialog says when to try again.
- When eufy does not serve the country, nothing is saved and the dialog names the reason.
  The countries in use and their devices are not affected.
- When eufy answers for every country you chose, the dialog first names the devices that
  would leave Home Assistant. For a change without a new country the dialog never signs
  in: when a country needs a new sign-in or eufy does not answer, the change is saved
  without naming them.
- While a country you keep still waits, the dialog also names the devices of a country you
  remove. They can leave right after the save, or stay until eufy serves the country that
  waits. A device that eufy lists there stays.
- Removing a country or changing the order can be saved whatever eufy answers, while at
  least one country you keep is in use. When you keep only a country that eufy does not
  serve yet, the dialog tries it first. A saved change reloads the integration and asks
  eufy once for the devices; the countries just tried need no second sign-in.
- A country can still wait after a change that was not tried: a change of Home Assistant's
  own country while the option is empty, or options saved while the account was not
  loaded. The countries before the change then stay in use with their devices. A
  [repair](troubleshooting.md#repair-country-waiting) names the country that waits and the
  reason. A country you removed is not signed in to again meanwhile: once its session
  ends, its devices work locally only.
- Every request also carries Home Assistant's time zone, as the eufy app sends the
  phone's.

## eufy regions

- eufy runs two clouds, `eu` and `us`. Each sign-in country is served by one of them,
  which eufy names; Home Assistant signs in there only. Diagnostics call each sign-in
  a login scope: `eu` for the sign-in country, `eu:CH` for an extra country `CH`.
  When no country is known at all, it signs in to both clouds.
- Each device uses the scope that listed it.
- A scope that listed no devices is not asked again, so it costs no sign-in. A device
  added there later stays hidden until a country option changes, or the option **Look
  for devices under every sign-in country on each refresh** is on and **Refresh device
  list** is pressed.
- With that option on, every device list Home Assistant fetches asks every scope:
  **Refresh device list**, the session check, the hourly refresh, the fetch when a
  [HomeBase card](homebase-card.md#limits) that shows a mode from eufy's copy opens
  (some cameras without a HomeBase, and a HomeBase 3 that does not report each mode),
  and the fetch at each start of an account with a station reached on demand or a lock
  no station serves. A scope whose session has run out costs a sign-in, except at the
  session check and a card's fetch, which are then skipped.
- When no scope lists any device, the repair issue **No eufy devices found** shows;
  see [troubleshooting.md](troubleshooting.md#repair-issues).

## HomeBase sessions

A HomeBase holds about 9 P2P sessions for all clients together: the eufy app, Home
Assistant, and any other client such as
[eufy-security-ws](https://github.com/bropat/eufy-security-ws). Past that it drops
one. **Sessions per HomeBase** (see [usage](usage.md#options)) sets Home Assistant's
share; two Home Assistant instances on one HomeBase must share it, so give a test
instance 2.

## What is stored and where

| Data | Location | Removed |
|---|---|---|
| eufy session, password, device keys, cloud push registration | Home Assistant's `.storage` | on removal of the integration (the sign-in hold-off is kept) |
| Last image per camera and preset | `<config>/.cache/eufy_home_security/` (not in backups) | on removal |
| Event history images and videos | `<media>/eufy_home_security/` | by the retention option; kept on removal |
| Which recordings were copied (event videos and the card's Station list), and when event videos were switched on | Home Assistant's `.storage` | by the retention option; on removal |

Event history images and videos are visible to everyone who can open Home Assistant's
media browser.

## Stream access

The integration serves each camera's raw stream to Home Assistant's own stream
components only: requests must come from the Home Assistant host itself, carry a
per-start random key, and carry no proxy header. Anything else gets 403. Watch
cameras through Home Assistant's camera views and cards.

Those components read the stream from `127.0.0.1` on Home Assistant's own port:

- **TLS on that port** (`http: ssl_certificate`) is supported. The stream URL is then
  `https`, and its certificate is not checked on this local hop: it names your
  domain, not 127.0.0.1.
- **`http: server_host` bound only to a LAN address** is not supported for live
  view: nothing then answers on 127.0.0.1. Leave `server_host` unset (all addresses)
  or include `127.0.0.1` in it.
