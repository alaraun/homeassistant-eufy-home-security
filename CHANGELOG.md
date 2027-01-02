# Changelog

All notable changes to this project. The project follows
[Semantic Versioning](https://semver.org/); while it is in beta (before 1.0), a minor
release may change entities, options or actions. From 0.1.0 on, release-please writes the
entries from the conventional commits.

## [0.5.0](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.36...v0.5.0) (2027-01-02)


### Features

* a lock or unlock push fires the lock's Lock operation event instead of the eufy_home_security_event bus event ([#383](https://github.com/alaraun/homeassistant-eufy-home-security/issues/383)) ([702cadb](https://github.com/alaraun/homeassistant-eufy-home-security/commit/702cadbf5f9751acb2cce0624a431082bf966099))
* a mains-powered camera without a HomeBase gets a third try for its event picture, about 70 s after the detection ([#381](https://github.com/alaraun/homeassistant-eufy-home-security/issues/381)) ([bc62463](https://github.com/alaraun/homeassistant-eufy-home-security/commit/bc6246372772b345bfdf383932e5719dff9d7c53))
* a repair offers a new sign-in when eufy refuses the session after a sign-in with an e-mailed code; opening a HomeBase card never signs in to eufy; MAC addresses update with each device list; the session check reloads the account when the device list changed ([#371](https://github.com/alaraun/homeassistant-eufy-home-security/issues/371)) ([bda5601](https://github.com/alaraun/homeassistant-eufy-home-security/commit/bda5601996a5bc6b3f6389f8c4700b52c253ca95))
* a smart lock shows its settings, such as auto-lock with its timer and schedule, as read-only diagnostic entities, with values reported by [@zappoo](https://github.com/zappoo) ([#402](https://github.com/alaraun/homeassistant-eufy-home-security/issues/402)) ([263b672](https://github.com/alaraun/homeassistant-eufy-home-security/commit/263b672c63c730f3404830cdcf1af1399e1ce9b1))
* a smart lock shows who last locked or unlocked it, and how, by [@zappoo](https://github.com/zappoo) in [#383](https://github.com/alaraun/homeassistant-eufy-home-security/issues/383) ([702cadb](https://github.com/alaraun/homeassistant-eufy-home-security/commit/702cadbf5f9751acb2cce0624a431082bf966099))
* each device's page shows the MAC address eufy's device list gives for it, within about an hour ([issue 361](https://github.com/alaraun/homeassistant-eufy-home-security/issues/361)) ([#364](https://github.com/alaraun/homeassistant-eufy-home-security/issues/364)) ([16ea102](https://github.com/alaraun/homeassistant-eufy-home-security/commit/16ea102c87abf3dcfdf0bda50bdadcdbe8ea50fe))
* **homebase-card:** opening the HomeBase card fetches the Record and Notification actions again for a camera without a HomeBase whose actions come from eufy's cloud, battery cameras included, so a change made in the eufy app shows a moment later instead of within the hour ([issue 310](https://github.com/alaraun/homeassistant-eufy-home-security/issues/310)) ([#363](https://github.com/alaraun/homeassistant-eufy-home-security/issues/363)) ([28e6da5](https://github.com/alaraun/homeassistant-eufy-home-security/commit/28e6da5a970aaf64f0c010328018fd9f8722df53))
* sign in again to the one country eufy refused, and show a repair for a sign-in country eufy does not serve yet ([#385](https://github.com/alaraun/homeassistant-eufy-home-security/issues/385)) ([1512306](https://github.com/alaraun/homeassistant-eufy-home-security/commit/1512306631f40ae0966828638aa3bb9da91beb54))
* sound and Talk on live views over WebRTC, live view of a camera, doorbell or video lock on its own that the eufy app reaches only over WebRTC (experimental option, not tested on hardware; each detection then wakes such a device for a picture), and lock and unlock of a T8500 or T8510 behind a station ([issue 182](https://github.com/alaraun/homeassistant-eufy-home-security/issues/182), [issue 268](https://github.com/alaraun/homeassistant-eufy-home-security/issues/268), [issue 353](https://github.com/alaraun/homeassistant-eufy-home-security/issues/353)) ([#362](https://github.com/alaraun/homeassistant-eufy-home-security/issues/362)) ([b53f948](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b53f94885218ca8bac0fbfa7a6dd0de1ca5b416e))
* the alarm event says whether an alarm was authenticated; until now it always said yes, so an automation that requires `authenticated` can miss a genuine alarm from now on ([#386](https://github.com/alaraun/homeassistant-eufy-home-security/issues/386)) ([2b5900c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/2b5900cbd22b652ad69127b17f83436f6a822ec1))
* the diagnostics show each camera's last live view: its picture size and how often it changed ([#399](https://github.com/alaraun/homeassistant-eufy-home-security/issues/399)) ([3f16079](https://github.com/alaraun/homeassistant-eufy-home-security/commit/3f16079fe662d6bcbce182962d7dc1e7dfcc1587))
* the options dialog tries a new eufy sign-in country and saves it only when eufy serves it, and lists the extra countries by name ([#391](https://github.com/alaraun/homeassistant-eufy-home-security/issues/391)) ([471cb28](https://github.com/alaraun/homeassistant-eufy-home-security/commit/471cb28ea5a9760ff5b7d4f8d12494dda02ab79d))


### Bug Fixes

* a refreshed event image shows the time in the recording's own offset, also when eufy has a wrong time zone for the HomeBase ([#372](https://github.com/alaraun/homeassistant-eufy-home-security/issues/372)) ([1910bb8](https://github.com/alaraun/homeassistant-eufy-home-security/commit/1910bb862dbdeeae6283355277322f6b341f4098))
* a setting or mode action that was not sent because its current value is unknown says so and no longer reads as if it had been sent ([#386](https://github.com/alaraun/homeassistant-eufy-home-security/issues/386)) ([2b5900c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/2b5900cbd22b652ad69127b17f83436f6a822ec1))
* an open lock no longer shows locked because of an older push or copy from eufy's servers, and a refused lock command no longer looks successful because of an earlier status report ([#401](https://github.com/alaraun/homeassistant-eufy-home-security/issues/401)) ([a32404b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/a32404baaa210c7ad0177525280cc04f84f964c0))
* ask for the user's permission on recordings, preset pictures and play_quick_response, and for an administrator on set_mode_actions (automations work as before) ([#375](https://github.com/alaraun/homeassistant-eufy-home-security/issues/375)) ([b7e5b1f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b7e5b1f330a25d9a4ca1533996ff360e93114cd1))
* behind a HomeBase Professional S1, NVR or MindBase the camera opened last gets the live view, and a view with a running clip or Talk is kept; before, a second camera got no picture while the first was open, by [@getsaf](https://github.com/getsaf) in [#356](https://github.com/alaraun/homeassistant-eufy-home-security/issues/356) ([c66ae8e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c66ae8eaa2b7d48219b8a7cbb06025684a8347a8))
* **card:** a history file that cannot be opened is no longer requested without end, the HomeBase card no longer redraws at every state change after a refused write, and a camera card removed from the page no longer stays in memory ([#376](https://github.com/alaraun/homeassistant-eufy-home-security/issues/376)) ([e9f7366](https://github.com/alaraun/homeassistant-eufy-home-security/commit/e9f73661f2576f9e1864c51c9b1e6beff4d711ff))
* change the detection types of a camera without a HomeBase that never reports them, such as a T8410 ([#398](https://github.com/alaraun/homeassistant-eufy-home-security/issues/398)) ([987aeab](https://github.com/alaraun/homeassistant-eufy-home-security/commit/987aeabab83d54a8339d1e3c1562e08ee450b197))
* download diagnostics of an account that is not loaded ([#375](https://github.com/alaraun/homeassistant-eufy-home-security/issues/375)) ([b7e5b1f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b7e5b1f330a25d9a4ca1533996ff360e93114cd1))
* go to a preset from the camera card and with the goto_preset action on a camera without pan/tilt steps (T8423) ([#397](https://github.com/alaraun/homeassistant-eufy-home-security/issues/397)) ([56fbfc4](https://github.com/alaraun/homeassistant-eufy-home-security/commit/56fbfc43d73679bfe59e86e1fb55fea159bb2d65))
* keep a live view behind a one-view station from being taken back by a waiting or closed card ([#373](https://github.com/alaraun/homeassistant-eufy-home-security/issues/373)) ([d469b7c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/d469b7c53778b5d132d9b14a8eb18f0fece1e252))
* keep each account's event history for its own number of days ([#375](https://github.com/alaraun/homeassistant-eufy-home-security/issues/375)) ([b7e5b1f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b7e5b1f330a25d9a4ca1533996ff360e93114cd1))
* leave no password or key behind when an account is removed, or the dialog that adds one is closed, during a sign-in ([#375](https://github.com/alaraun/homeassistant-eufy-home-security/issues/375)) ([b7e5b1f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b7e5b1f330a25d9a4ca1533996ff360e93114cd1))
* more battery cameras without a HomeBase are reached only on demand, and their storage entities go ([#391](https://github.com/alaraun/homeassistant-eufy-home-security/issues/391)) ([471cb28](https://github.com/alaraun/homeassistant-eufy-home-security/commit/471cb28ea5a9760ff5b7d4f8d12494dda02ab79d))
* motion or a person at a video lock is no longer reported as a known person ([issue 368](https://github.com/alaraun/homeassistant-eufy-home-security/issues/368)) ([#372](https://github.com/alaraun/homeassistant-eufy-home-security/issues/372)) ([1910bb8](https://github.com/alaraun/homeassistant-eufy-home-security/commit/1910bb862dbdeeae6283355277322f6b341f4098))
* only the untested parts of the WebRTC option are called experimental now; its name and its repair lose the word ([#378](https://github.com/alaraun/homeassistant-eufy-home-security/issues/378)) ([8aab04f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/8aab04fdd233e98486b61601d216c05d7784e56f))
* **recordings:** Play shows a HomeBase recording sooner, because recordings of up to 96 MB arrive as fast as the HomeBase sends them, by [@zappoo](https://github.com/zappoo) in [#357](https://github.com/alaraun/homeassistant-eufy-home-security/issues/357) ([4ccd4bf](https://github.com/alaraun/homeassistant-eufy-home-security/commit/4ccd4bf655887751be881eec33e93fac85efce77))
* show a lock command the library cannot build as failed, not as an unknown error ([#375](https://github.com/alaraun/homeassistant-eufy-home-security/issues/375)) ([b7e5b1f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b7e5b1f330a25d9a4ca1533996ff360e93114cd1))
* the time of a refreshed event image is right when the HomeBase is in another time zone than Home Assistant ([#367](https://github.com/alaraun/homeassistant-eufy-home-security/issues/367)) ([e3f66fd](https://github.com/alaraun/homeassistant-eufy-home-security/commit/e3f66fd4c30c84cae1ed1097afb7bdb9a3c66c74))
* when an extra sign-in country refuses the password, the sign-in dialog names that country and no longer opens again after each try ([#387](https://github.com/alaraun/homeassistant-eufy-home-security/issues/387)) ([59733d6](https://github.com/alaraun/homeassistant-eufy-home-security/commit/59733d6384a4eec112b3f200ff9cbf8ec442bade))
* when eufy accepts the sign-in but refuses the session, Home Assistant no longer asks for the password again, and adding the account can be retried without another sign-in or e-mailed code ([#366](https://github.com/alaraun/homeassistant-eufy-home-security/issues/366)) ([244e918](https://github.com/alaraun/homeassistant-eufy-home-security/commit/244e9186b741f56d60266ea146d523371570587e))

## [0.4.36](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.35...v0.4.36) (2026-12-26)


### Features

* live view and Capture live image for most cameras behind a HomeBase Professional S1, NVR or MindBase over WebRTC (experimental), one camera per station at a time; not tested on hardware (with eufy-home-security 0.4.32) ([issue 266](https://github.com/alaraun/homeassistant-eufy-home-security/issues/266)) ([#354](https://github.com/alaraun/homeassistant-eufy-home-security/issues/354)) ([090c7f7](https://github.com/alaraun/homeassistant-eufy-home-security/commit/090c7f72addcc368a40d90ee992d74775fa75079))


### Bug Fixes

* a camera without a HomeBase whose Record and Notification actions per mode only eufy's cloud lists shows them and takes changes (with eufy-home-security 0.4.32) ([issue 310](https://github.com/alaraun/homeassistant-eufy-home-security/issues/310)) ([#354](https://github.com/alaraun/homeassistant-eufy-home-security/issues/354)) ([090c7f7](https://github.com/alaraun/homeassistant-eufy-home-security/commit/090c7f72addcc368a40d90ee992d74775fa75079))
* over WebRTC (experimental) an arm that a doorbell or video lock on its own (T8215, T8217, T8223, T8224, T8532, T85M1) answers with a positive code but does not confirm fails instead of showing the asked mode, a station is no longer held at a signaling server that is gone, and live view is opened as the eufy app does it; not tested on hardware (with eufy-home-security 0.4.32) ([#354](https://github.com/alaraun/homeassistant-eufy-home-security/issues/354)) ([090c7f7](https://github.com/alaraun/homeassistant-eufy-home-security/commit/090c7f72addcc368a40d90ee992d74775fa75079))

## [0.4.35](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.34...v0.4.35) (2026-12-25)


### Bug Fixes

* stations over WebRTC (experimental): state a station sends on a second stream is read, messages follow the eufy app's rules, and a link that falls silent is replaced after 11 s; not tested on a HomeBase Professional S1 (with eufy-home-security 0.4.31) ([issue 266](https://github.com/alaraun/homeassistant-eufy-home-security/issues/266)) ([#351](https://github.com/alaraun/homeassistant-eufy-home-security/issues/351)) ([358ad21](https://github.com/alaraun/homeassistant-eufy-home-security/commit/358ad21f2e94a4930452b7e0a11674c6fcf2ed22))
* the live view over WebRTC (experimental) asks for a new keyframe after a loss and repeats a request the camera does not answer, except to a T8223 or T8224 behind a HomeBase Mini (with eufy-home-security 0.4.31) ([issue 268](https://github.com/alaraun/homeassistant-eufy-home-security/issues/268)) ([#351](https://github.com/alaraun/homeassistant-eufy-home-security/issues/351)) ([358ad21](https://github.com/alaraun/homeassistant-eufy-home-security/commit/358ad21f2e94a4930452b7e0a11674c6fcf2ed22))

### New contributors

* [@TanelVari](https://github.com/TanelVari) made their first contribution in [PR 350](https://github.com/alaraun/homeassistant-eufy-home-security/pull/350)

## [0.4.34](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.33...v0.4.34) (2026-12-25)


### Features

* the diagnostics download lists each station's last connects and commands and how each WebRTC link ended; download it before a restart, which empties the lists (with eufy-home-security 0.4.30) ([#348](https://github.com/alaraun/homeassistant-eufy-home-security/issues/348)) ([67ae7ea](https://github.com/alaraun/homeassistant-eufy-home-security/commit/67ae7ea96e5439a07427729fdb1092ef50723479))


### Bug Fixes

* camera card: the camera on/off button (`camera_switch`) also shows with `show_controls: false` ([issue 305](https://github.com/alaraun/homeassistant-eufy-home-security/issues/305)) by [@fast2doc](https://github.com/fast2doc) ([#347](https://github.com/alaraun/homeassistant-eufy-home-security/issues/347)) ([a625c6b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/a625c6b27e7f8bfee64092403951bfb04899a8be))
* connections to stations over WebRTC (experimental) no longer cause refusals with code 480 by a shortened sign-in, repeat an unanswered call and stay open while idle; not yet tested on a HomeBase Professional S1 (with eufy-home-security 0.4.30) ([issue 266](https://github.com/alaraun/homeassistant-eufy-home-security/issues/266)) ([#348](https://github.com/alaraun/homeassistant-eufy-home-security/issues/348)) ([67ae7ea](https://github.com/alaraun/homeassistant-eufy-home-security/commit/67ae7ea96e5439a07427729fdb1092ef50723479))
* WebRTC connections offer eufy's relay only when no direct path is up in time (with eufy-home-security 0.4.30) ([#348](https://github.com/alaraun/homeassistant-eufy-home-security/issues/348)) ([67ae7ea](https://github.com/alaraun/homeassistant-eufy-home-security/commit/67ae7ea96e5439a07427729fdb1092ef50723479))

## [0.4.33](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.32...v0.4.33) (2026-12-24)


### Features

* a lock without a HomeBase, and its battery, show unavailable while eufy lists the lock as offline (library 0.4.29, [issue 331](https://github.com/alaraun/homeassistant-eufy-home-security/issues/331), [library PR 389](https://github.com/alaraun/python-eufy-home-security/pull/389)) ([#340](https://github.com/alaraun/homeassistant-eufy-home-security/issues/340)) ([19499c1](https://github.com/alaraun/homeassistant-eufy-home-security/commit/19499c15ec5d4b5671466bdb09a22965b5fb5d4a))
* camera card: a button on the still that turns the camera on or off (`camera_switch`) by [@fast2doc](https://github.com/fast2doc) ([issue 305](https://github.com/alaraun/homeassistant-eufy-home-security/issues/305)) ([#343](https://github.com/alaraun/homeassistant-eufy-home-security/issues/343)) ([0116867](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0116867144e2e85bf488a36657e526151d56f4d7))
* set Record and Notification per security mode on many cameras and doorbells without a HomeBase, with the set_mode_actions action or the HomeBase card; not tested on hardware (library 0.4.29, [issue 310](https://github.com/alaraun/homeassistant-eufy-home-security/issues/310), [library PR 390](https://github.com/alaraun/python-eufy-home-security/pull/390)) ([#341](https://github.com/alaraun/homeassistant-eufy-home-security/issues/341)) ([4fadc90](https://github.com/alaraun/homeassistant-eufy-home-security/commit/4fadc90cd5d0d63b2257881bda84a15cef6d4047))


### Bug Fixes

* **Save event videos** no longer skips recordings after an outage, during a long catch-up, or when the HomeBase is in another time zone than Home Assistant; recordings missed before are copied once after the update, within the kept days; pin eufy-home-security 0.4.29 ([library PR 393](https://github.com/alaraun/python-eufy-home-security/pull/393)) ([#342](https://github.com/alaraun/homeassistant-eufy-home-security/issues/342)) ([81c2d17](https://github.com/alaraun/homeassistant-eufy-home-security/commit/81c2d176907cd0ff29de5bf1c45802676061cd47))
* **Streaming quality** and **Video encoding format** show a value on seven doorbell models (T8203, T8210, T8210C, T8213, T8220, T8221, T8222) with High encoding, and changing one no longer resets the other; not tested on hardware (library 0.4.29, [issue 221](https://github.com/alaraun/homeassistant-eufy-home-security/issues/221), [library PR 391](https://github.com/alaraun/python-eufy-home-security/pull/391)) ([#341](https://github.com/alaraun/homeassistant-eufy-home-security/issues/341)) ([4fadc90](https://github.com/alaraun/homeassistant-eufy-home-security/commit/4fadc90cd5d0d63b2257881bda84a15cef6d4047))
* on Home Assistant 2026.12 an account sets up again when a camera light's earlier switch names a deleted area or label ([#337](https://github.com/alaraun/homeassistant-eufy-home-security/issues/337)) ([0857335](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0857335aebe3f2add0daf673bc264a320d0c30c4))
* the camera card's Station list counts its days in Home Assistant's time zone, and the camera image's newest-recording lookup in the HomeBase's, not the host's (library 0.4.29, [library PR 382](https://github.com/alaraun/python-eufy-home-security/pull/382)) ([#335](https://github.com/alaraun/homeassistant-eufy-home-security/issues/335)) ([be556dc](https://github.com/alaraun/homeassistant-eufy-home-security/commit/be556dc6e749e0ba0ee9d273f023e88f05f299cd))
* the experimental WebRTC live view takes off the trailer a station adds to every frame, the likely reason keyframes failed authentication; no picture confirmed on a device yet (library 0.4.29, [issue 324](https://github.com/alaraun/homeassistant-eufy-home-security/issues/324), [issue 268](https://github.com/alaraun/homeassistant-eufy-home-security/issues/268), [library PR 388](https://github.com/alaraun/python-eufy-home-security/pull/388)) ([#335](https://github.com/alaraun/homeassistant-eufy-home-security/issues/335)) ([be556dc](https://github.com/alaraun/homeassistant-eufy-home-security/commit/be556dc6e749e0ba0ee9d273f023e88f05f299cd))

### New contributors

* [@fast2doc](https://github.com/fast2doc) made their first contribution in [PR 343](https://github.com/alaraun/homeassistant-eufy-home-security/pull/343)

## [0.4.32](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.31...v0.4.32) (2026-12-23)


### Features

* add a set_mode_actions action that turns a security mode's per-device actions (Notification and the others) on or off from an automation ([issue 310](https://github.com/alaraun/homeassistant-eufy-home-security/issues/310)) ([#333](https://github.com/alaraun/homeassistant-eufy-home-security/issues/333)) ([b7cc61e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b7cc61e233c438d27fef5b53653ee89838f023af))
* **options:** a fixed address per station, for a station on another subnet or VLAN ([issue 316](https://github.com/alaraun/homeassistant-eufy-home-security/issues/316)) ([#332](https://github.com/alaraun/homeassistant-eufy-home-security/issues/332)) ([5477218](https://github.com/alaraun/homeassistant-eufy-home-security/commit/5477218975ca815136c04e34f1425c8a2d108b89))

## [0.4.31](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.30...v0.4.31) (2026-12-22)


### Features

* a lock no station serves gets a Battery sensor, a lock without a camera on its own reads its battery level from the parameter the eufy app reads, and a failed garage door read logs that no command was sent; pin eufy-home-security 0.4.28 ([library PR 380](https://github.com/alaraun/python-eufy-home-security/pull/380), [library PR 381](https://github.com/alaraun/python-eufy-home-security/pull/381), [issue 313](https://github.com/alaraun/homeassistant-eufy-home-security/issues/313)) ([#329](https://github.com/alaraun/homeassistant-eufy-home-security/issues/329)) ([780ac15](https://github.com/alaraun/homeassistant-eufy-home-security/commit/780ac158b6011b66b001d55b070131d02b1c2fa6))
* **card:** the History tab's Go to a day calendar marks the days with history: the HomeBase's on Station (new websocket command eufy_home_security/recordings/days), the camera's saved files on Events, Captures and Presets ([#325](https://github.com/alaraun/homeassistant-eufy-home-security/issues/325)) ([6e4b5e5](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6e4b5e52ef25fc2a586676e26f0479bc30f8d0f8))
* offer a matching key in the "rejects its key" repair when eufy files the station's key under another cipher, with its removal under Configure; with eufy-home-security 0.4.28 ([library PR 374](https://github.com/alaraun/python-eufy-home-security/pull/374)) ([issue 288](https://github.com/alaraun/homeassistant-eufy-home-security/issues/288), [issue 271](https://github.com/alaraun/homeassistant-eufy-home-security/issues/271)) ([#321](https://github.com/alaraun/homeassistant-eufy-home-security/issues/321)) ([2fa3cdf](https://github.com/alaraun/homeassistant-eufy-home-security/commit/2fa3cdfaf2084631f94addcba9ae222349421b4a))
* offer the Off guard mode where the station offers it, such as a HomeBase with a keypad; the arming group editor stores Off instead of Disarmed, a custom mode titled "Off" keeps that name and Off is then "Off (Off)", and `select.select_next` from Away now lands on Off there ([#319](https://github.com/alaraun/homeassistant-eufy-home-security/issues/319)) ([ea9f20e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/ea9f20ec88d7d43425f1292b2c3986f91383e659))
* respect configured keyframe for all recorded event images by [@screamerbg](https://github.com/screamerbg) in [#314](https://github.com/alaraun/homeassistant-eufy-home-security/issues/314) ([263f14a](https://github.com/alaraun/homeassistant-eufy-home-security/commit/263f14ae1950cc44e968957d48ef95f39c98f2e1))


### Bug Fixes

* a battery lock on its own (T8530, T85M0, T8504, and a T8532 or T85M1 over its local connection) is reached on demand, so Home Assistant no longer drains its battery; its storage entities are removed and it needs cloud push for a fresh state; with eufy-home-security 0.4.28 ([library PR 376](https://github.com/alaraun/python-eufy-home-security/pull/376), [issue 315](https://github.com/alaraun/homeassistant-eufy-home-security/issues/315)) ([#322](https://github.com/alaraun/homeassistant-eufy-home-security/issues/322)) ([82ad39c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/82ad39cdd97968b90cec8aed01b412c66e0ed389))
* a garage door's open or close goes by the state read from the camera first, and a failed read or a door that reads unknown logs that no command was sent; with eufy-home-security 0.4.28 ([library PR 379](https://github.com/alaraun/python-eufy-home-security/pull/379)) ([#323](https://github.com/alaraun/homeassistant-eufy-home-security/issues/323)) ([bb04a9d](https://github.com/alaraun/homeassistant-eufy-home-security/commit/bb04a9d3d44aa77e7167b535eea43bc84c1d7f40))
* a lock or unlock is sent also when the lock already shows the asked state; one the lock takes without reporting ends after 30 s, with an error when its state is known only from eufy's servers; with eufy-home-security 0.4.28 ([library PR 375](https://github.com/alaraun/python-eufy-home-security/pull/375)) ([#322](https://github.com/alaraun/homeassistant-eufy-home-security/issues/322)) ([82ad39c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/82ad39cdd97968b90cec8aed01b412c66e0ed389))
* a WebRTC live view behind a HomeBase 3 or HomeBase Mini no longer drops its video (not tested on hardware); the option and the docs say it has no sound, is not authenticated and is only partly encrypted ([issue 268](https://github.com/alaraun/homeassistant-eufy-home-security/issues/268), [issue 182](https://github.com/alaraun/homeassistant-eufy-home-security/issues/182)) ([#319](https://github.com/alaraun/homeassistant-eufy-home-security/issues/319)) ([ea9f20e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/ea9f20ec88d7d43425f1292b2c3986f91383e659))
* **card:** list the history folder the integration writes, also for two cameras of one account whose names come out the same ([#327](https://github.com/alaraun/homeassistant-eufy-home-security/issues/327)) ([d9e01de](https://github.com/alaraun/homeassistant-eufy-home-security/commit/d9e01deb0775a357bb875f1206c1bcafb1af4fa8))
* **recordings:** take a picked day's today from Home Assistant's zone ([#328](https://github.com/alaraun/homeassistant-eufy-home-security/issues/328)) ([a52c5fd](https://github.com/alaraun/homeassistant-eufy-home-security/commit/a52c5fdc8fd5001c8c7772ce6b77cb4b2ae38893))

## [0.4.30](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.29...v0.4.30) (2026-12-18)


### Features

* a camera behind a HomeBase offers the per-mode light alarm only where the eufy app shows it for its model and serial; some indoor cameras, SoloCams, floodlights and wall lights have none ([issue 296](https://github.com/alaraun/homeassistant-eufy-home-security/issues/296)) ([004494d](https://github.com/alaraun/homeassistant-eufy-home-security/commit/004494d1f922c2f1d9935a50ce11131458a731de))
* a Smart Lock E38 (T8532) or S4 Max (T85M1) on its own locks and unlocks over eufy's MQTT broker without the WebRTC stations option, as the eufy app does ([004494d](https://github.com/alaraun/homeassistant-eufy-home-security/commit/004494d1f922c2f1d9935a50ce11131458a731de))
* **config_flow:** show eufy's captcha in the sign-in dialogs ([issue 298](https://github.com/alaraun/homeassistant-eufy-home-security/issues/298)) ([#301](https://github.com/alaraun/homeassistant-eufy-home-security/issues/301)) ([ddcc4a4](https://github.com/alaraun/homeassistant-eufy-home-security/commit/ddcc4a452edfe73b7fa7e76affce330c23d96e38))
* expose T8910 local motion activity and battery voltage by [@screamerbg](https://github.com/screamerbg) in [#293](https://github.com/alaraun/homeassistant-eufy-home-security/issues/293) ([c776e8d](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c776e8ddcc4fbbe4a24983e70f4a4e8493ab18cf))
* hold-to-talk in the camera card for push-to-talk cameras such as the eufyCam 3, with the reason shown when Talk cannot start; not yet tested on a camera ([e4f858a](https://github.com/alaraun/homeassistant-eufy-home-security/commit/e4f858abe3144c65f9f38e824eab0d46bc2d7365))
* with eufy-home-security 0.4.27, cameras and doorbells get live view behind a HomeBase 1, a HomeBase Mini and the Wi-Fi chimes and repeater (T8020, T8021, T8023, T8024) where the eufy app streams them over P2P, and the T8217 behind a HomeBase 2; a eufyCam, eufyCam E, eufyCam 2, 2C, 2 Pro or 2C Pro offers no per-mode light alarm, as the eufy app ([issue 296](https://github.com/alaraun/homeassistant-eufy-home-security/issues/296)); a live image over a WebRTC live call is capped at 545 s (was 435 s) ([17cc93d](https://github.com/alaraun/homeassistant-eufy-home-security/commit/17cc93d5b473648bca7c53871a75a8413d48e826))
* with eufy-home-security 0.4.27, commands wait 20 s for their result with one busy resend (preset, live image and lock command caps resized, a lock or unlock now up to 95 s) ([issue 285](https://github.com/alaraun/homeassistant-eufy-home-security/issues/285)), and cameras, doorbells and locks on their own that the eufy app reaches only over WebRTC are served with the WebRTC stations option; one such device that an earlier release served over its local connection is left out until that option is on ([issue 291](https://github.com/alaraun/homeassistant-eufy-home-security/issues/291)) ([#300](https://github.com/alaraun/homeassistant-eufy-home-security/issues/300)) ([f38876d](https://github.com/alaraun/homeassistant-eufy-home-security/commit/f38876d3ef79aba828dc5bb59154e32427bba112))


### Bug Fixes

* a HomeBase 2's recordings list (event videos, the card's Station list) no longer drops recordings that share a start second at a page boundary, contributed to the library by [@screamerbg](https://github.com/screamerbg) (library 0.4.27) ([004494d](https://github.com/alaraun/homeassistant-eufy-home-security/commit/004494d1f922c2f1d9935a50ce11131458a731de))
* **homebase-card:** adapt device pagination to available card width by [@screamerbg](https://github.com/screamerbg) in [#308](https://github.com/alaraun/homeassistant-eufy-home-security/issues/308) ([4cd9f03](https://github.com/alaraun/homeassistant-eufy-home-security/commit/4cd9f03f8609cd75eb32e03ddb05cbd019bea38d))
* pin eufy-home-security 0.4.27: a standalone battery camera or doorbell shows the cloud's current guard mode, battery and signal right after a restart or reload instead of the cached copy until the hourly refresh ([004494d](https://github.com/alaraun/homeassistant-eufy-home-security/commit/004494d1f922c2f1d9935a50ce11131458a731de))
* **repairs:** keep an ignored repair ignored across restarts and reloads while its case stays the same, such as the one naming cameras whose detections the security mode holds back ([#289](https://github.com/alaraun/homeassistant-eufy-home-security/issues/289)) ([ca74040](https://github.com/alaraun/homeassistant-eufy-home-security/commit/ca74040fa96236732ea1bd69caaaf1a57ea0bb8e))
* **repairs:** let an invitation read that misses a region keep the invitations of that region, so the invitations repair, ignored or not, is no longer replaced by a partial list ([#289](https://github.com/alaraun/homeassistant-eufy-home-security/issues/289)) ([40e8921](https://github.com/alaraun/homeassistant-eufy-home-security/commit/40e8921bb1b74d2d86a087feb080481379e9cab8))
* stop connecting to user-disabled standalone devices by [@screamerbg](https://github.com/screamerbg) in [#290](https://github.com/alaraun/homeassistant-eufy-home-security/issues/290) ([1a0d1bd](https://github.com/alaraun/homeassistant-eufy-home-security/commit/1a0d1bdca3fa7ec319f886475c3ea8398f18eda2))

## [0.4.29](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.28...v0.4.29) (2026-12-11)


### Features

* refresh a HomeBase camera's latest event image from a newer settled recording on Recording Activity, without waking it or adding an event history still ([issue 269](https://github.com/alaraun/homeassistant-eufy-home-security/issues/269)) by [@screamerbg](https://github.com/screamerbg) in [#274](https://github.com/alaraun/homeassistant-eufy-home-security/issues/274) ([3c83f0b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/3c83f0b2aff4cd44408836ac3c7fe4688a5c1246))


### Bug Fixes

* pin eufy-home-security 0.4.26: a station the eufy app reaches only over WebRTC (such as the HomeBase Professional S1) takes its call key and IV from the station's call answer when the answer carries them, as the eufy app does; not yet verified on an S1 ([issue 266](https://github.com/alaraun/homeassistant-eufy-home-security/issues/266)) ([#287](https://github.com/alaraun/homeassistant-eufy-home-security/issues/287)) ([24cde46](https://github.com/alaraun/homeassistant-eufy-home-security/commit/24cde46a54d8dd77be5b45f9eb89b4a641fcb4d4))

## [0.4.28](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.27...v0.4.28) (2026-12-11)


### Features

* a station whose handshake reply no key opens gets its own repair, and lock, arm, siren, setting, pan/tilt, preset, quick response and HomeBase card writes to it name that repair instead of a retry or a device refusal ([issue 265](https://github.com/alaraun/homeassistant-eufy-home-security/issues/265)) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* **card:** a doorbell ring starts the timed live view ([issue 221](https://github.com/alaraun/homeassistant-eufy-home-security/issues/221)) ([#276](https://github.com/alaraun/homeassistant-eufy-home-security/issues/276)) ([8929d81](https://github.com/alaraun/homeassistant-eufy-home-security/commit/8929d8138348f17ef852e9917b2c76d5c1058294))
* **card:** talk through a doorbell from the camera card (reported working on a T8210 behind a HomeBase 3; other models declared from the eufy app, not tested) by [@moryoav](https://github.com/moryoav) in [#267](https://github.com/alaraun/homeassistant-eufy-home-security/issues/267) ([2733a7f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/2733a7fe58459038e9988a6519dd7a832e8a161a))
* **card:** the settings panel lists a doorbell's chime entities in its Doorbell & chime section ([#284](https://github.com/alaraun/homeassistant-eufy-home-security/issues/284)) ([74e4ce5](https://github.com/alaraun/homeassistant-eufy-home-security/commit/74e4ce502a975bd29d6d4454c7c3886ed53dbd81))
* **chimes:** a ringtone select, volume slider and on/off switch per MiniBase Chime of a doorbell, on the doorbell's device, declared, not tested on hardware (library 0.4.25) ([library issue 292](https://github.com/alaraun/python-eufy-home-security/issues/292)) ([#284](https://github.com/alaraun/homeassistant-eufy-home-security/issues/284)) ([74e4ce5](https://github.com/alaraun/homeassistant-eufy-home-security/commit/74e4ce502a975bd29d6d4454c7c3886ed53dbd81))
* **chimes:** a T8026 or T8028 chime gets read-only diagnostic entities, disabled by default (library 0.4.25) ([#284](https://github.com/alaraun/homeassistant-eufy-home-security/issues/284)) ([74e4ce5](https://github.com/alaraun/homeassistant-eufy-home-security/commit/74e4ce502a975bd29d6d4454c7c3886ed53dbd81))
* **chimes:** Refresh device list reloads the entry when the account's chimes change, and setup removes the entities of chimes that are gone ([#284](https://github.com/alaraun/homeassistant-eufy-home-security/issues/284)) ([74e4ce5](https://github.com/alaraun/homeassistant-eufy-home-security/commit/74e4ce502a975bd29d6d4454c7c3886ed53dbd81))
* **diagnostics:** each station's cloud pushes counted by product line ([#283](https://github.com/alaraun/homeassistant-eufy-home-security/issues/283)) ([7114bd2](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7114bd2f6a779b8379f080a5b16c30bfdf5a2271))
* **events:** on those security cameras a sound or crying push fires the Detection event and the sensor instead of the eufy_home_security_event bus event ([#283](https://github.com/alaraun/homeassistant-eufy-home-security/issues/283)) ([7114bd2](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7114bd2f6a779b8379f080a5b16c30bfdf5a2271))
* **events:** Sound and Crying sensors, and sound and crying on the Detection event, for the T8352 and T8354 baby cameras and the security cameras whose model data has the sound or crying notification setting (library 0.4.25) ([library issue 290](https://github.com/alaraun/python-eufy-home-security/issues/290)) ([#283](https://github.com/alaraun/homeassistant-eufy-home-security/issues/283)) ([7114bd2](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7114bd2f6a779b8379f080a5b16c30bfdf5a2271))
* **events:** the eufy_home_security_event bus event carries product_line and meaning, so baby and pet camera codes can be told from security codes (library 0.4.25) ([library issue 290](https://github.com/alaraun/python-eufy-home-security/issues/290)) ([#283](https://github.com/alaraun/homeassistant-eufy-home-security/issues/283)) ([7114bd2](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7114bd2f6a779b8379f080a5b16c30bfdf5a2271))
* live video and Capture live image for the Video Doorbell Dual (Wired) T8203 on its own and behind a HomeBase, and for the Video Smart Lock S330 (T8530) on its own and behind a HomeBase 2 or 3, opened as the eufy app does, contributed to the library by [@racketier](https://github.com/racketier) (library 0.4.25; the T8203 on its own reported working, the others declared from the eufy app) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* Live view zoom is unavailable and the card's zoom buttons are disabled while the camera takes no zoom (dual view on a single-view model, a view mode that cannot be read, the fixed lens alone) ([issue 275](https://github.com/alaraun/homeassistant-eufy-home-security/issues/275)) ([#282](https://github.com/alaraun/homeassistant-eufy-home-security/issues/282)) ([690f710](https://github.com/alaraun/homeassistant-eufy-home-security/commit/690f7100dfeabb78fdaab65aaa0306fb344caaa4))
* **sensor:** a Battery voltage diagnostic sensor for the T8970 siren, converted by the library from its raw battery value (measured by one user, not confirmed by eufy) (library 0.4.25) ([library issue 284](https://github.com/alaraun/python-eufy-home-security/issues/284)) ([#280](https://github.com/alaraun/homeassistant-eufy-home-security/issues/280)) ([da4e0a6](https://github.com/alaraun/homeassistant-eufy-home-security/commit/da4e0a605c74b9c98f28d1f093c9ef82093179d3))
* the key-rejected repair says what the library's check of the account's other keys found (a key under another number, an earlier copy of the key, or no key that opens the reply) and then asks for the diagnostics download before the fix; the download carries the check's figures ([issue 271](https://github.com/alaraun/homeassistant-eufy-home-security/issues/271)) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* the Live view zoom reaches the camera model's largest zoom (12x on the T8170, 3x on most other models) instead of a fixed 12x (library 0.4.25) ([issue 275](https://github.com/alaraun/homeassistant-eufy-home-security/issues/275)) ([#282](https://github.com/alaraun/homeassistant-eufy-home-security/issues/282)) ([690f710](https://github.com/alaraun/homeassistant-eufy-home-security/commit/690f7100dfeabb78fdaab65aaa0306fb344caaa4))
* with the WebRTC stations option, most cameras the eufy app streams over WebRTC behind a HomeBase 3 or HomeBase Mini (such as some Video Doorbell S4, T8217, T8223 or T8224) get live view, Capture live image and the live still from its live call; the option is labelled "Stations and live view over WebRTC" (declared from the eufy app, not tested on hardware) ([issue 268](https://github.com/alaraun/homeassistant-eufy-home-security/issues/268)) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* zoom in dual view on the eufyCam S4 (T8172), T8172E, T7100, T8E00 and T8E00E, declared, not tested on an S4 (library 0.4.25) ([issue 275](https://github.com/alaraun/homeassistant-eufy-home-security/issues/275)) ([#282](https://github.com/alaraun/homeassistant-eufy-home-security/issues/282)) ([690f710](https://github.com/alaraun/homeassistant-eufy-home-security/commit/690f7100dfeabb78fdaab65aaa0306fb344caaa4))


### Bug Fixes

* a doorbell press sent under the recording of the detection before it now rings, based on a library patch by @LukesHoptimist (library 0.4.25) ([issue 278](https://github.com/alaraun/homeassistant-eufy-home-security/issues/278)) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* a refused zoom names its reason: single view needed, the fixed-lens view, outside the model's zoom range, or no zoom ([issue 275](https://github.com/alaraun/homeassistant-eufy-home-security/issues/275)) ([#282](https://github.com/alaraun/homeassistant-eufy-home-security/issues/282)) ([690f710](https://github.com/alaraun/homeassistant-eufy-home-security/commit/690f7100dfeabb78fdaab65aaa0306fb344caaa4))
* a station that answers the handshake with a short reply, such as a T8506, connects (library 0.4.25, not tested on hardware) ([issue 265](https://github.com/alaraun/homeassistant-eufy-home-security/issues/265)) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* a WebRTC live view puts video packets that arrive out of order back in sequence and drops frames whose parts were lost, instead of passing them on broken (library 0.4.25) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* a WebRTC station fails over to another eufy signaling server and restarts its data call as the eufy app does, and the diagnostics download shows how far each WebRTC station's connects got (library 0.4.25) ([issue 266](https://github.com/alaraun/homeassistant-eufy-home-security/issues/266)) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* **events:** crying in two push sessions of one recording fires the Detection event twice, and a pet camera's dog push after its pet detection is one event (library 0.4.25) ([#283](https://github.com/alaraun/homeassistant-eufy-home-security/issues/283)) ([7114bd2](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7114bd2f6a779b8379f080a5b16c30bfdf5a2271))
* no "Task exception was never retrieved" error in the log when a WebRTC session ends while a reconnect is refused (library 0.4.25) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* P2P live views wait through quiet gaps and end only after 28 s without a picture, and a live open waits 25 s for its first picture (library 0.4.25) ([issue 263](https://github.com/alaraun/homeassistant-eufy-home-security/issues/263)) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* pin eufy-home-security 0.4.25 ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* **recordings:** a recording whose video codec changes midway plays on past the change instead of stopping (library 0.4.25) ([issue 232](https://github.com/alaraun/homeassistant-eufy-home-security/issues/232)) ([#281](https://github.com/alaraun/homeassistant-eufy-home-security/issues/281)) ([0f34cc3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0f34cc3c3fe3f7d5d4151e6a91ee088e93332330))
* **recordings:** drop a repeated audio DTS instead of aborting playback by [@zappoo](https://github.com/zappoo) in [#270](https://github.com/alaraun/homeassistant-eufy-home-security/issues/270) ([f6ee7d3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/f6ee7d3805c177d375472d6c290adba52a3b5131))
* **recordings:** recordings the sync gave up at a codec change are copied again once, and a Save of one downloads it again instead of refusing it ([issue 232](https://github.com/alaraun/homeassistant-eufy-home-security/issues/232)) ([#281](https://github.com/alaraun/homeassistant-eufy-home-security/issues/281)) ([0f34cc3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0f34cc3c3fe3f7d5d4151e6a91ee088e93332330))
* **recordings:** Save and the event-video sync store such a recording as one MP4 per section, and the card plays it whole from the HomeBase (library 0.4.25) ([issue 232](https://github.com/alaraun/homeassistant-eufy-home-security/issues/232)) ([#281](https://github.com/alaraun/homeassistant-eufy-home-security/issues/281)) ([0f34cc3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0f34cc3c3fe3f7d5d4151e6a91ee088e93332330))
* Refresh image finds the newest event image of a camera or video smart lock behind a Wi-Fi Bridge & Doorbell Chime or another hub that lists its history station-wide, reported by [@vinsgosselin](https://github.com/vinsgosselin) (library 0.4.25, not tested on hardware) ([PR 264](https://github.com/alaraun/homeassistant-eufy-home-security/pull/264)) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* the automatic live keyframe, Capture live image, the detection HD image, preset images and slots, the event thumbnail and Refresh image wait past the library's live-open and stop waits, instead of ending in a bare timeout right after a live view ([issue 263](https://github.com/alaraun/homeassistant-eufy-home-security/issues/263)) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))
* the DEBUG line of a detection whose recording is not found gives the nearest recording's end beside its start (library 0.4.25) ([issue 250](https://github.com/alaraun/homeassistant-eufy-home-security/issues/250)) ([#279](https://github.com/alaraun/homeassistant-eufy-home-security/issues/279)) ([c161ad3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c161ad32d7724ea31d20ce786f81d8e547152ab3))


### New contributors

* [@zappoo](https://github.com/zappoo) made their first contribution in [PR 270](https://github.com/alaraun/homeassistant-eufy-home-security/pull/270)
* [@moryoav](https://github.com/moryoav) made their first contribution in [PR 267](https://github.com/alaraun/homeassistant-eufy-home-security/pull/267)

## [0.4.27](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.26...v0.4.27) (2026-12-04)


### Features

* **repairs:** every repair links its troubleshooting entry ([#261](https://github.com/alaraun/homeassistant-eufy-home-security/issues/261)) ([65580b2](https://github.com/alaraun/homeassistant-eufy-home-security/commit/65580b2fec20829247ad6238be6dd85d33fb7448))

## [0.4.26](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.25...v0.4.26) (2026-12-04)


### Features

* **images:** a picture protected by the eufy app's Video Encryption keeps the previous event image and raises one repair per camera, withdrawn when a later picture shows ([#250](https://github.com/alaraun/homeassistant-eufy-home-security/issues/250)) ([0641923](https://github.com/alaraun/homeassistant-eufy-home-security/commit/06419238ea4ae04598dacfe391d822e3e78e5a37))
* **siren:** opt-in repeated alarm test for accessory sirens ([#260](https://github.com/alaraun/homeassistant-eufy-home-security/issues/260)) ([63b0b04](https://github.com/alaraun/homeassistant-eufy-home-security/commit/63b0b04b6864a318de7b7249926e6076965f80fd))


### Bug Fixes

* **images:** fetch a standalone camera's event thumbnail after an instant HD failure ([#257](https://github.com/alaraun/homeassistant-eufy-home-security/issues/257)) ([df5b372](https://github.com/alaraun/homeassistant-eufy-home-security/commit/df5b372f5d975dfa2b2ab7f5a6c1eb9f3c4f8a11))
* pin eufy-home-security 0.4.24, which gives the T8420 Floodlight Cam a live view (declared, not tested on hardware) ([0641923](https://github.com/alaraun/homeassistant-eufy-home-security/commit/06419238ea4ae04598dacfe391d822e3e78e5a37))

## [0.4.25](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.24...v0.4.25) (2026-12-03)


### Features

* **events:** a firmware change in eufy's device list reloads the entry and is named in the reload's debug line ([6eda078](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6eda07897869db47370dee39700f550f9d8901f4))
* **siren:** every device the station offers an alarm gets a siren, whatever its kind; the T870G gets one with sound, light or both (declared from the eufy app, not tested on hardware) ([6eda078](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6eda07897869db47370dee39700f550f9d8901f4))


### Bug Fixes

* **card:** variant members and the watch view select get their row icons ([6eda078](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6eda07897869db47370dee39700f550f9d8901f4))
* **detections:** lock, garage door and doorbell ring entities follow the product code eufy lists for a device, as the library does ([6eda078](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6eda07897869db47370dee39700f550f9d8901f4))
* **devices:** settings the library renamed keep their entity ids, history and automations ([6eda078](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6eda07897869db47370dee39700f550f9d8901f4))
* **images:** a station with no recordings to read a trigger frame from (served over WebRTC, or a standalone camera) is no longer asked for one on every detection ([6eda078](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6eda07897869db47370dee39700f550f9d8901f4))
* **lock:** a lock state that lands while the entry sets up is shown instead of unknown; a lock no station serves turns unavailable after a 10 s drop of its MQTT broker connection ([6eda078](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6eda07897869db47370dee39700f550f9d8901f4))
* pin eufy-home-security 0.4.23: a T8420's motion pushes read as motion and its connection kept ([#249](https://github.com/alaraun/homeassistant-eufy-home-security/issues/249)), HomeBase 2 event image lookup ([#250](https://github.com/alaraun/homeassistant-eufy-home-security/issues/250)), no model data read on the event loop ([#252](https://github.com/alaraun/homeassistant-eufy-home-security/issues/252)) ([6eda078](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6eda07897869db47370dee39700f550f9d8901f4))
* **repairs:** key repairs also appear for battery cameras and doorbells without a HomeBase, worded for them ([6eda078](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6eda07897869db47370dee39700f550f9d8901f4))

## [0.4.24](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.23...v0.4.24) (2026-12-01)


### Features

* **config:** an experimental option serves stations the eufy app reaches only over WebRTC (HomeBase Professional S1, NVR, MindBase): guard mode, settings and events, no video; not tested on hardware ([df4fa52](https://github.com/alaraun/homeassistant-eufy-home-security/commit/df4fa5221298316f310e9f7ff70ae42c07bfaa08))
* **event:** Motion Activity and Recording Activity events fire when a camera's detected-events or recorded-events counter rises, with count and observed_at; each appears once the camera reports its counter (verified on a HomeBase 2) by [@screamerbg](https://github.com/screamerbg) in [#167](https://github.com/alaraun/homeassistant-eufy-home-security/issues/167) ([91937e5](https://github.com/alaraun/homeassistant-eufy-home-security/commit/91937e53815c8aca0464cf9c3fb9df09eeb32fcb))
* **lock:** Wi-Fi locks without a HomeBase of the entry (served over eufy's MQTT broker) get a lock entity on a device of their own, with lock and unlock ([12f497e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/12f497e8c065352c5233f62afb8fa3324040e867))
* **options:** Camera activity polling, off by default, reads HomeBases and other stations not reached on demand every 1-44 s (10 s by default) instead of every 45 s by [@screamerbg](https://github.com/screamerbg) in [#167](https://github.com/alaraun/homeassistant-eufy-home-security/issues/167) ([91937e5](https://github.com/alaraun/homeassistant-eufy-home-security/commit/91937e53815c8aca0464cf9c3fb9df09eeb32fcb))
* **select:** doorbells get a Quick response select and a play_quick_response action that play the responses the doorbell holds ([97823a1](https://github.com/alaraun/homeassistant-eufy-home-security/commit/97823a1c8fbcff842b05918394afd8e176c9376a))
* **siren:** the T8970 and T90R0 sirens and the T8920, T90G0 and T90S0 sensors get an "Alarm test" siren that runs the eufy app's short alarm test ([68b0a8d](https://github.com/alaraun/homeassistant-eufy-home-security/commit/68b0a8d33c25d5e7008eb035c1663b2c16d8e039))


### Bug Fixes

* **card:** fall back to HLS when WebRTC shows no picture in time ([#242](https://github.com/alaraun/homeassistant-eufy-home-security/issues/242)) ([a8cbe8b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/a8cbe8bb99b6d9527ceba12b81a2c2088a9f4aea))
* **card:** point a recording cut at a format change to the eufy app ([#237](https://github.com/alaraun/homeassistant-eufy-home-security/issues/237)) ([b2565c9](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b2565c9fd6cb221470eaff13febd1f474b688b82))
* **lock:** a lock another entry's leftover entity keeps from being added is logged as a warning after 2 minutes ([3405e77](https://github.com/alaraun/homeassistant-eufy-home-security/commit/3405e7745c5e6b0b3393369c4db5ed6ccf543645))
* **repairs:** a station the eufy app reaches only over WebRTC keeps its "eufy station needs WebRTC" repair with library 0.4.22, and one skip reason no longer withdraws the repair another raised ([a6b4000](https://github.com/alaraun/homeassistant-eufy-home-security/commit/a6b40002b979f872dbdb61f6b9b9000920443f4d))
* **repairs:** the device serials in the skipped-device repairs no longer render as bold or italic text ([df4fa52](https://github.com/alaraun/homeassistant-eufy-home-security/commit/df4fa5221298316f310e9f7ff70ae42c07bfaa08))
* stop importing UNDEFINED from homeassistant.helpers.typing ([#240](https://github.com/alaraun/homeassistant-eufy-home-security/issues/240)) ([af1de9c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/af1de9c5cb971dc5866a556ccb281833a46a847d))

## [0.4.23](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.22...v0.4.23) (2026-11-27)


### Features

* **card:** show_event: false hides the Event chip on the picture, so a narrow tile shows the camera's name ([issue 206](https://github.com/alaraun/homeassistant-eufy-home-security/issues/206)) ([e528d1a](https://github.com/alaraun/homeassistant-eufy-home-security/commit/e528d1a3e091acbbc12d737d4d1a78241a63d6b8))
* **card:** with show_controls: false, full screen shows the controls again (pan/tilt, zoom and presets included) and leaving it hides them ([issue 206](https://github.com/alaraun/homeassistant-eufy-home-security/issues/206)) ([e528d1a](https://github.com/alaraun/homeassistant-eufy-home-security/commit/e528d1a3e091acbbc12d737d4d1a78241a63d6b8))
* **lock:** lock and unlock eufy smart locks where the library sends the command, confirmed by the lock's report, showing locking or unlocking once the lock took it (library 0.4.21; not tested on lock hardware) ([0b8612b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0b8612b5eaf8b4022daab3bfac3afc0583d3e1a5))
* **lock:** Wi-Fi locks that take their commands over eufy's MQTT broker lock and unlock too; the integration now installs the library's MQTT client (library 0.4.21; not tested on lock hardware) ([0b8612b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0b8612b5eaf8b4022daab3bfac3afc0583d3e1a5))


### Bug Fixes

* **binary_sensor:** Storage problem follows the station model's own storage status table; a standalone T8115 reporting status 30 shows a problem (library 0.4.21) ([3a62b9c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/3a62b9c0719d74570f6d05405a946141f91672be))
* **lock:** a lock's state no longer goes back to a stale or undated cloud copy after a newer report (library 0.4.21) ([3a62b9c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/3a62b9c0719d74570f6d05405a946141f91672be))
* **recordings:** more recordings protected by Local Advanced Encryption (version-9 records and history rows) get the repair at once instead of failed retries (library 0.4.21) ([3a62b9c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/3a62b9c0719d74570f6d05405a946141f91672be))

## [0.4.22](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.21...v0.4.22) (2026-11-26)


### Features

* **camera:** a HomeBase 2 detection shows its recording's trigger frame as the HD image and, with Save event videos on, saves its clip once the recording has finished, instead of waiting for the 15-minute pass (library 0.4.20, [issue 181](https://github.com/alaraun/homeassistant-eufy-home-security/issues/181)) ([9263c85](https://github.com/alaraun/homeassistant-eufy-home-security/commit/9263c8590f419a6c248e9df8d295d8f22783ffb0))
* **card:** Play and Save of such a recording say it is protected by Local Advanced Encryption and how to turn it off, instead of "The HomeBase did not play it" ([issue 220](https://github.com/alaraun/homeassistant-eufy-home-security/issues/220)) ([bbbab55](https://github.com/alaraun/homeassistant-eufy-home-security/commit/bbbab551878273c693a13bcc88d57b997d8ee504))
* **recordings:** a recording protected by the eufy app's Local Advanced Encryption is given up at once, without the "could not be saved" warning, and a repair names the camera and how to turn the encryption off; it goes once a later recording of the camera is saved (library 0.4.20, [issue 220](https://github.com/alaraun/homeassistant-eufy-home-security/issues/220)) ([bbbab55](https://github.com/alaraun/homeassistant-eufy-home-security/commit/bbbab551878273c693a13bcc88d57b997d8ee504))


### Bug Fixes

* **recordings:** recordings end-to-end encrypted under the owner's cloud key play and save (based on the eufy app's behaviour, not tested on hardware); one whose key could not be used is tried again like any failed copy, and Save and Play name the key (library 0.4.20) ([bbbab55](https://github.com/alaraun/homeassistant-eufy-home-security/commit/bbbab551878273c693a13bcc88d57b997d8ee504))
* **sensor:** the Siren (T8970), Keypad (T8960), Entry Sensor (T8900), Water and Freeze Sensor (T8920), Smoke Alarm Listener (T8931) and Doorbell Chime mini (T8028) no longer get a Battery sensor, as they report no battery level; the rows are removed at setup, so automations on them stop working (library 0.4.20, [library issue 237](https://github.com/alaraun/python-eufy-home-security/issues/237)) ([bd3e996](https://github.com/alaraun/homeassistant-eufy-home-security/commit/bd3e996deddd39142f00f37d0f0aaef275fde69c))

## [0.4.21](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.20...v0.4.21) (2026-11-25)


### Features

* **binary_sensor:** smoke sensors get Smoke, Problem, End of life, Low battery, Alarm muted and Testing binary sensors (library 0.4.18) ([issue 204](https://github.com/alaraun/homeassistant-eufy-home-security/issues/204)) ([57b2ff0](https://github.com/alaraun/homeassistant-eufy-home-security/commit/57b2ff0eadd063324ccfde66a9e8ce544df4bc6b))
* **card:** digital zoom on the camera picture and History pictures: pinch, Ctrl + wheel, drag to pan ([13d4e8c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/13d4e8cd8919a46f94f5878494b809a058b310f5))
* **card:** live view buttons show the entity's own icon, such as a script's ([issue 173](https://github.com/alaraun/homeassistant-eufy-home-security/issues/173)) ([13d4e8c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/13d4e8cd8919a46f94f5878494b809a058b310f5))
* **card:** minimal picture tile (show_controls), tap_to_live and double_tap_fullscreen, the bare picture as a keyboard live view button ([issue 206](https://github.com/alaraun/homeassistant-eufy-home-security/issues/206)) ([13d4e8c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/13d4e8cd8919a46f94f5878494b809a058b310f5))
* **cover:** garage door cover per door, open and close where a motor is connected (declared from the eufy app, not tested on hardware) ([fbc9656](https://github.com/alaraun/homeassistant-eufy-home-security/commit/fbc96567e4107c7805293a64d20921df8db9801c))
* **devices:** model data refreshed from the eufy app: retired settings lose their entity, new settings on many models, snooze applies, model and lamp names follow the eufy app (library 0.4.18) ([57b2ff0](https://github.com/alaraun/homeassistant-eufy-home-security/commit/57b2ff0eadd063324ccfde66a9e8ce544df4bc6b))
* **lock:** read-only lock entity per smart lock (declared from the eufy app, not tested on hardware) ([fbc9656](https://github.com/alaraun/homeassistant-eufy-home-security/commit/fbc96567e4107c7805293a64d20921df8db9801c))
* **switch:** the HomeBase alarm delay is a switch (library 0.4.18) ([57b2ff0](https://github.com/alaraun/homeassistant-eufy-home-security/commit/57b2ff0eadd063324ccfde66a9e8ce544df4bc6b))


### Bug Fixes

* **doorbell:** a wired video doorbell's ring over cloud push reaches its Doorbell event (library 0.4.18) ([issue 205](https://github.com/alaraun/homeassistant-eufy-home-security/issues/205)) ([57b2ff0](https://github.com/alaraun/homeassistant-eufy-home-security/commit/57b2ff0eadd063324ccfde66a9e8ce544df4bc6b))
* **errors:** an error that names the HomeBase also names the device the change was for ([issue 190](https://github.com/alaraun/homeassistant-eufy-home-security/issues/190)) ([9ac0982](https://github.com/alaraun/homeassistant-eufy-home-security/commit/9ac09820d551994031d3a24a35c3f4e10f80c326))
* **repairs:** counts in the extra copies repair read right for one and for many ([bd7e72c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/bd7e72c0864ca2c57598e2aeba9a0f51ae842e4a))
* **repairs:** plain, short text for the unused setting versions repair ([0ad24b6](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0ad24b642d29cf261f11131da5e5a99954a498d3))
* **sensor:** leave the home's location and address fields out of a structured setting's value attribute ([57b2ff0](https://github.com/alaraun/homeassistant-eufy-home-security/commit/57b2ff0eadd063324ccfde66a9e8ce544df4bc6b))

## [0.4.20](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.19...v0.4.20) (2026-11-22)


### Features

* **card:** a lamp's light in the card's settings, with a brightness slider on a dimmable light ([993bea3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/993bea31601d4ce3046f1e63a29b52e9e0cbfd74))
* **light:** a camera's lamp is a light entity with on/off and, where writable, brightness; it replaces the lamp's switch (switch.&lt;camera&gt;_light becomes light.&lt;camera&gt;_light, the switch's customisations and voice-assistant exposure carry over; automations need light.turn_on/turn_off) ([issue 157](https://github.com/alaraun/homeassistant-eufy-home-security/issues/157), [issue 191](https://github.com/alaraun/homeassistant-eufy-home-security/issues/191)) ([993bea3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/993bea31601d4ce3046f1e63a29b52e9e0cbfd74))
* **settings:** setting entities take their device class and unit from the library: durations in seconds (some models showed days), the glass break time as a timestamp, a siren's ringing as sound ([4bd0c06](https://github.com/alaraun/homeassistant-eufy-home-security/commit/4bd0c06737a7d1a1d7474d28fa659dc558f81a7b))
* **settings:** settings the eufy app offers as choices are selects or numbers: storage type, HomeBase clock format, a doorbell's response timeout, the chime ring volume and the recording type (new entity ids) ([4bd0c06](https://github.com/alaraun/homeassistant-eufy-home-security/commit/4bd0c06737a7d1a1d7474d28fa659dc558f81a7b))


### Bug Fixes

* **settings:** a floodlight's light schedule (T8110, T8115, T8119, T814X, T817L) is no longer a free-text entity ([4bd0c06](https://github.com/alaraun/homeassistant-eufy-home-security/commit/4bd0c06737a7d1a1d7474d28fa659dc558f81a7b))

## [0.4.19](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.18...v0.4.19) (2026-11-20)


### Features

* **snapshots:** option to take Capture live image at full resolution ([issue 184](https://github.com/alaraun/homeassistant-eufy-home-security/issues/184)) ([d931544](https://github.com/alaraun/homeassistant-eufy-home-security/commit/d9315442b9b70a4c03f124e08ccb24da047b2c13))
* **switch:** the Wall Light Cam S100 (T84A1) without a HomeBase gets a Spotlight switch that turns the light on and off, and a write-only Microphone switch; declared from the eufy app, not tested (library 0.4.15) ([issue 191](https://github.com/alaraun/homeassistant-eufy-home-security/issues/191)) ([784cf8f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/784cf8f3961b97b253a691fda3516afc8a111d70))


### Bug Fixes

* **button:** no Capture live image button for a camera without a live stream; its live-stream grade and reason are in the diagnostics ([issue 182](https://github.com/alaraun/homeassistant-eufy-home-security/issues/182)) ([671b4ec](https://github.com/alaraun/homeassistant-eufy-home-security/commit/671b4ec1d056b805d2632e6e089fb3e638dddd33))
* **camera:** live view of a camera behind a HomeBase 2 no longer makes go2rtc restart every few seconds ([issue 183](https://github.com/alaraun/homeassistant-eufy-home-security/issues/183)) ([d3375b4](https://github.com/alaraun/homeassistant-eufy-home-security/commit/d3375b43bc2e4f916875dd4830672f0c58109e2e))
* **camera:** the live snapshot option asks no live still of a camera without a live stream ([671b4ec](https://github.com/alaraun/homeassistant-eufy-home-security/commit/671b4ec1d056b805d2632e6e089fb3e638dddd33))
* **devices:** most battery cameras and doorbells without a HomeBase (SoloCam E50, Solar Wall Light Cam S120, most battery doorbells, most eufyCams on their own) connect on demand like the T8170: no held connection, they wake per command (library 0.4.15) ([issue 178](https://github.com/alaraun/homeassistant-eufy-home-security/issues/178)) ([784cf8f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/784cf8f3961b97b253a691fda3516afc8a111d70))
* **entity:** a control the device never reports back shows unknown after a write with no answer in time, instead of the value written before it ([d2fa2b8](https://github.com/alaraun/homeassistant-eufy-home-security/commit/d2fa2b8196ca7fac4fd7bbbd0d14b887dda7aff9))
* **history:** the event history is pruned once a day again, not only at startup ([issue 189](https://github.com/alaraun/homeassistant-eufy-home-security/issues/189)) ([1d9fd87](https://github.com/alaraun/homeassistant-eufy-home-security/commit/1d9fd87ec99dd03f15e4d6f91573cdfbd578f313))
* **presets:** a camera the eufy app controls over WebRTC gets no pan/tilt, preset or zoom entities, and one with presets but no live video no Capture preset buttons ([d3375b4](https://github.com/alaraun/homeassistant-eufy-home-security/commit/d3375b43bc2e4f916875dd4830672f0c58109e2e))
* **recordings:** playbacks and event-video downloads end when the station ends them; a recording the sync gives up says why it was incomplete ([d3375b4](https://github.com/alaraun/homeassistant-eufy-home-security/commit/d3375b43bc2e4f916875dd4830672f0c58109e2e))
* **storage:** a station reached on demand loses the storage entities an earlier release built while it held a session, since its storage is not read ([784cf8f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/784cf8f3961b97b253a691fda3516afc8a111d70))
* **switch:** the Light switch of 25 camera models (such as the eufyCam 3 and eufyCam S3 Pro) is sent as the eufy app sends it, so a HomeBase 3 no longer refuses it ([issue 190](https://github.com/alaraun/homeassistant-eufy-home-security/issues/190)) ([d3375b4](https://github.com/alaraun/homeassistant-eufy-home-security/commit/d3375b43bc2e4f916875dd4830672f0c58109e2e))

## [0.4.18](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.17...v0.4.18) (2026-11-20)


### Bug Fixes

* **repairs:** "eufy stations on this network connect through eufy's servers" is shorter and lists each station's address ([75ab17b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/75ab17bbd6de9ff01928da3f3fe2c9e3856614af))
* **repairs:** the "eufy invitation not accepted" fix shows each open invitation in turn, with a code field only where eufy needs one, and loads the shared devices after the last; an invitation only the eufy app can accept no longer blocks the others ([75ab17b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/75ab17bbd6de9ff01928da3f3fe2c9e3856614af))

## [0.4.17](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.16...v0.4.17) (2026-11-19)


### Bug Fixes

* **repairs:** the "eufy invitation not accepted" repair also names an invitation when the account already lists devices; press Refresh device list after one arrives ([87c006b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/87c006bbebd6a8a6bcb01ec9141113c839e509be))

## [0.4.16](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.15...v0.4.16) (2026-11-19)


### Features

* a station LAN discovery does not reach (another subnet or site) connects through eufy's servers, as the eufy app does; at another site its routers must allow UDP hole punching (library 0.4.14) ([adbde0e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/adbde0ed95e85a1ac2d643921b36a14175366924))
* **repairs:** a repair names stations on Home Assistant's own network that connect only through eufy's servers because their LAN replies are blocked, with the address to allow in the firewall (library 0.4.14) ([adbde0e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/adbde0ed95e85a1ac2d643921b36a14175366924))
* **repairs:** the "eufy invitation not accepted" repair accepts the invitation: Fix lists the pending ones, asks for the code where eufy needs one, then reloads and fetches the devices (library 0.4.14) ([adbde0e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/adbde0ed95e85a1ac2d643921b36a14175366924))
* **storage:** cameras that report their microSD card or eMMC get Local storage usable and Local storage (Normal, No card, Corrupted, Other problem, Not usable) (library 0.4.14) ([adbde0e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/adbde0ed95e85a1ac2d643921b36a14175366924))


### Bug Fixes

* **sensor:** Model sensors and device pages show each unit's product name, e.g. HomeBase 3 or eufyCam C31 (library 0.4.14) ([adbde0e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/adbde0ed95e85a1ac2d643921b36a14175366924))
* **storage:** a camera without a usable card no longer fails its storage read with a timeout; its size sensors show unknown (library 0.4.14) ([adbde0e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/adbde0ed95e85a1ac2d643921b36a14175366924))

## [0.4.15](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.14...v0.4.15) (2026-11-12)


### Features

* **card:** Play streams a recording from the HomeBase's storage in Home Assistant's own player without saving it; Save still downloads it (library 0.4.13) ([649b7a1](https://github.com/alaraun/homeassistant-eufy-home-security/commit/649b7a1b0c1ad36eb6a37c84e007a9e16a63fcd5))

## [0.4.14](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.13...v0.4.14) (2026-11-05)


### Features

* an option turns off the repair for cameras a security mode holds back ([#172](https://github.com/alaraun/homeassistant-eufy-home-security/issues/172)) ([cf048fc](https://github.com/alaraun/homeassistant-eufy-home-security/commit/cf048fcd873e14a213a374ddbc032eb9ba8c00d0))
* **card:** `live_on_detection` card option: timed live view when the shown camera detects something by [@ddahya](https://github.com/ddahya) in [#168](https://github.com/alaraun/homeassistant-eufy-home-security/issues/168) ([ff6b3c7](https://github.com/alaraun/homeassistant-eufy-home-security/commit/ff6b3c7e679fd5fac6e8bb1788a0d7b0f87b10f6))
* requires Home Assistant 2026.11.0 or newer, the first release with the Marketplace ([764221c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/764221cbac686842040a102861812d13eb821c70))


### Bug Fixes

* battery levels follow each model's own parameters; a smart lock that reports no level shows unknown instead of 0 % or 255 % (library 0.4.12) ([8d49cf9](https://github.com/alaraun/homeassistant-eufy-home-security/commit/8d49cf90e66f4654ea3f1d754fefad02de5d7da5))
* device pages show the firmware the station reports, not the cloud list's older version (library 0.4.12) ([8d49cf9](https://github.com/alaraun/homeassistant-eufy-home-security/commit/8d49cf90e66f4654ea3f1d754fefad02de5d7da5))
* **sensor:** count detected and recorded events as total increasing ([#169](https://github.com/alaraun/homeassistant-eufy-home-security/issues/169)) ([06238f2](https://github.com/alaraun/homeassistant-eufy-home-security/commit/06238f2092f13086c5590462b8fabba64a8c4c82))
* the session to a HomeBase 3 stays up while Home Assistant is busy at boot (library 0.4.11) ([8d49cf9](https://github.com/alaraun/homeassistant-eufy-home-security/commit/8d49cf90e66f4654ea3f1d754fefad02de5d7da5))

### New contributors

* [@ddahya](https://github.com/ddahya) made their first contribution in [PR 168](https://github.com/alaraun/homeassistant-eufy-home-security/pull/168)

## [0.4.13](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.12...v0.4.13) (2026-11-04)


### Features

* a "Detections in current mode" diagnostic sensor per camera and doorbell, and detection_delivery in diagnostics ([library issue 175](https://github.com/alaraun/python-eufy-home-security/issues/175)) ([2fb155f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/2fb155fe942e20a967c1802433e072ea5e0fae74))
* a Refresh event image keyframe option picks which keyframe of the recording the manual refresh shows by [@screamerbg](https://github.com/screamerbg) in [#153](https://github.com/alaraun/homeassistant-eufy-home-security/issues/153) ([ee4f3e2](https://github.com/alaraun/homeassistant-eufy-home-security/commit/ee4f3e23a0bd1194745c2053d15de0866005067c))
* a repair issue names the cameras whose detections the armed security mode in force holds back (Notification off), one issue per mode ([library issue 175](https://github.com/alaraun/python-eufy-home-security/issues/175)) ([2fb155f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/2fb155fe942e20a967c1802433e072ea5e0fae74))
* an entry sensor's door and tamper state follow each open and close at once ([issue 154](https://github.com/alaraun/homeassistant-eufy-home-security/issues/154)) ([2bbe600](https://github.com/alaraun/homeassistant-eufy-home-security/commit/2bbe600ab5f7ba7d885756190ca62bc150be16bc))
* **card:** light entities as live view buttons, suggested by [@fast2doc](https://github.com/fast2doc) ([issue 157](https://github.com/alaraun/homeassistant-eufy-home-security/issues/157)) ([1246223](https://github.com/alaraun/homeassistant-eufy-home-security/commit/12462238a06c0011a2b00dc7cfbcc6b702b46619))
* entities from each setting's role: device-card statuses enabled with a device class, settings-page statuses as enabled diagnostics ([issue 154](https://github.com/alaraun/homeassistant-eufy-home-security/issues/154)) ([0a4b495](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0a4b495af6384b2ca68f07bda29b2e1652b179a6))
* show which setting version the eufy app uses, and offer a reset to its defaults ([issue 145](https://github.com/alaraun/homeassistant-eufy-home-security/issues/145)) ([f07a0d6](https://github.com/alaraun/homeassistant-eufy-home-security/commit/f07a0d63f0aff5d3b716a3a51f024ca580cec21f))
* the alarm panel shows an armed HomeBase's entry delay as pending, with delay_seconds and delay_until ([issue 154](https://github.com/alaraun/homeassistant-eufy-home-security/issues/154)) ([2bbe600](https://github.com/alaraun/homeassistant-eufy-home-security/commit/2bbe600ab5f7ba7d885756190ca62bc150be16bc))
* the integration is in HACS's default list: search for "Anker eufy Home Security" in HACS, no custom repository needed ([38da891](https://github.com/alaraun/homeassistant-eufy-home-security/commit/38da891779e91eb5971120b91d704aa1ef2a6f30))


### Bug Fixes

* a live stream that ends at a video-codec change is logged as a reconnect, not as an error (library 0.4.10) ([issue 149](https://github.com/alaraun/homeassistant-eufy-home-security/issues/149)) ([6c6ff28](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6c6ff288b415e6eb8346c9e4b6fd333bac6934c4))
* a recording cut at a video-codec change is given up at once instead of retried three times, and a card fetch of it says why ([issue 149](https://github.com/alaraun/homeassistant-eufy-home-security/issues/149)) ([2fb155f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/2fb155fe942e20a967c1802433e072ea5e0fae74))
* a repair for a station whose cipher eufy answers without a key ([issue 155](https://github.com/alaraun/homeassistant-eufy-home-security/issues/155)) ([0a4b495](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0a4b495af6384b2ca68f07bda29b2e1652b179a6))
* a status row an earlier release created disabled is enabled at the next start ([issue 154](https://github.com/alaraun/homeassistant-eufy-home-security/issues/154)) ([0a4b495](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0a4b495af6384b2ca68f07bda29b2e1652b179a6))
* a structured setting value is never the entity's state; the value attribute holds it ([issue 154](https://github.com/alaraun/homeassistant-eufy-home-security/issues/154)) ([0a4b495](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0a4b495af6384b2ca68f07bda29b2e1652b179a6))
* **card:** a live picture that stops after it played gets a new player without ending the view: a WebRTC session opened beside the frozen one, or a new HLS player ([issue 149](https://github.com/alaraun/homeassistant-eufy-home-security/issues/149)) ([6c6ff28](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6c6ff288b415e6eb8346c9e4b6fd333bac6934c4))
* **card:** a WebRTC live view that gets sound only before its first picture opens one more WebRTC session, then HLS, without waking the camera twice ([issue 149](https://github.com/alaraun/homeassistant-eufy-home-security/issues/149)) ([6c6ff28](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6c6ff288b415e6eb8346c9e4b6fd333bac6934c4))
* diagnostics number two devices whose redacted serials collide ([2fb155f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/2fb155fe942e20a967c1802433e072ea5e0fae74))
* no entity for diagnostic values, JSON statuses or icon-only codes; their rows from an earlier build are removed ([issue 154](https://github.com/alaraun/homeassistant-eufy-home-security/issues/154)) ([0a4b495](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0a4b495af6384b2ca68f07bda29b2e1652b179a6))
* only the station's own P2P mode report ends a pending entry delay at once; a P2P arming push is ordered by its event time ([issue 154](https://github.com/alaraun/homeassistant-eufy-home-security/issues/154)) ([2fb155f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/2fb155fe942e20a967c1802433e072ea5e0fae74))
* pin eufy-home-security 0.4.10 ([0a4b495](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0a4b495af6384b2ca68f07bda29b2e1652b179a6))

## [0.4.12](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.11...v0.4.12) (2026-10-30)


### Bug Fixes

* a camera with several lenses whose HomeBase reports its lens list opens with every lens stacked in one 8:9 picture, as the eufy app does, and the card shows it whole (library 0.4.9) ([issue 132](https://github.com/alaraun/homeassistant-eufy-home-security/issues/132)) ([034417b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/034417be3e9acd83bd18bd8cb1379257703043b1))
* a standalone camera's full-resolution detection image no longer waits for the next frame when the stream goes quiet (library 0.4.9) ([034417b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/034417be3e9acd83bd18bd8cb1379257703043b1))
* a T8600 behind a station other than an NVR or a T7000 offers the alarm choices the eufy app shows there, no Light-only (library 0.4.9) ([034417b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/034417be3e9acd83bd18bd8cb1379257703043b1))
* only the version of a setting the eufy app uses for a device is enabled, such as the detection types with Human Recognition; controls the user set stay as set (library 0.4.9) ([issue 145](https://github.com/alaraun/homeassistant-eufy-home-security/issues/145)) ([034417b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/034417be3e9acd83bd18bd8cb1379257703043b1))

## [0.4.11](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.10...v0.4.11) (2026-10-29)


### Bug Fixes

* **card:** live view keeps playing when the Android app enters or leaves full screen ([issue 133](https://github.com/alaraun/homeassistant-eufy-home-security/issues/133)) ([16fbf61](https://github.com/alaraun/homeassistant-eufy-home-security/commit/16fbf6121c1bf12c920a1e1984879f5ea85e1530))

## [0.4.10](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.9...v0.4.10) (2026-10-29)


### Features

* **card:** the full-screen button sits at the top right of the picture in every state, and the status (LIVE) chip comes first at the top left, in the card and in full screen ([20902ba](https://github.com/alaraun/homeassistant-eufy-home-security/commit/20902ba3fa6e62de61e5e88ce49ce861bf371eea))
* **card:** the pan/tilt pad and zoom show only during live view; continuous (∞) stays on the live bar at every width ([20902ba](https://github.com/alaraun/homeassistant-eufy-home-security/commit/20902ba3fa6e62de61e5e88ce49ce861bf371eea))


### Bug Fixes

* **card:** full screen keeps its exit button after live view ends, in the browser's full screen too ([issue 133](https://github.com/alaraun/homeassistant-eufy-home-security/issues/133)) ([aacca51](https://github.com/alaraun/homeassistant-eufy-home-security/commit/aacca51c11ccab5af366c97a3bff03f76c521790))

## [0.4.9](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.8...v0.4.9) (2026-10-29)


### Features

* **card:** the camera name on the picture without the header; full screen stays on a narrow pan/tilt bar; a tap on the picture closes the preset row ([#142](https://github.com/alaraun/homeassistant-eufy-home-security/issues/142)) ([bc7a81d](https://github.com/alaraun/homeassistant-eufy-home-security/commit/bc7a81de8f1f45d0677caf668e1a917e0a52efe5))


### Bug Fixes

* **card:** full screen fills the app window where the browser offers the page none ([#141](https://github.com/alaraun/homeassistant-eufy-home-security/issues/141)) ([0953e6d](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0953e6dfbba8dabe48fc3ebeecbf6c48409e0cfe))
* the event-videos sync lists one day per request, oldest first ([#139](https://github.com/alaraun/homeassistant-eufy-home-security/issues/139)) ([b105e2b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b105e2becd8acf0f0ca83511bb97d1e851671835))

## [0.4.8](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.7...v0.4.8) (2026-10-28)


### Features

* a station that refuses this eufy account says so, with the sharing hint, on every command (library 0.4.8) ([351fb51](https://github.com/alaraun/homeassistant-eufy-home-security/commit/351fb51ea70e1883e996bacb2d8db2550cd6af72))
* doorbells behind a HomeBase get their per-mode actions in the HomeBase card (library 0.4.8) ([351fb51](https://github.com/alaraun/homeassistant-eufy-home-security/commit/351fb51ea70e1883e996bacb2d8db2550cd6af72))
* HomeBase 2 recordings are listed, played and saved from the camera card, by [@screamerbg](https://github.com/screamerbg) in [#134](https://github.com/alaraun/homeassistant-eufy-home-security/issues/134) (library 0.4.8) ([351fb51](https://github.com/alaraun/homeassistant-eufy-home-security/commit/351fb51ea70e1883e996bacb2d8db2550cd6af72))
* T8910 PIR motion sensors get a motion binary sensor and a motion event, by [@screamerbg](https://github.com/screamerbg) (library 0.4.8) ([#131](https://github.com/alaraun/homeassistant-eufy-home-security/issues/131)) ([be7c834](https://github.com/alaraun/homeassistant-eufy-home-security/commit/be7c834c9d7edab8c8302579761c6ed0815566db))
* video smart locks get the doorbell ring event (library 0.4.8) ([351fb51](https://github.com/alaraun/homeassistant-eufy-home-security/commit/351fb51ea70e1883e996bacb2d8db2550cd6af72))


### Bug Fixes

* a listed station recording stays playable after the list was loaded; recordings page with the library's cursor (library 0.4.8) ([351fb51](https://github.com/alaraun/homeassistant-eufy-home-security/commit/351fb51ea70e1883e996bacb2d8db2550cd6af72))
* cameras with several lenses open their live view as the eufy app does, not tested here (library 0.4.8) ([issue 132](https://github.com/alaraun/homeassistant-eufy-home-security/issues/132)) ([351fb51](https://github.com/alaraun/homeassistant-eufy-home-security/commit/351fb51ea70e1883e996bacb2d8db2550cd6af72))
* the cloud push repair names a station only when a device with detection entities needs push (library 0.4.8) ([351fb51](https://github.com/alaraun/homeassistant-eufy-home-security/commit/351fb51ea70e1883e996bacb2d8db2550cd6af72))
* with several HomeBases, a recording is no longer taken as stored because another station's recording has the same id ([351fb51](https://github.com/alaraun/homeassistant-eufy-home-security/commit/351fb51ea70e1883e996bacb2d8db2550cd6af72))

### New Contributors

* [@screamerbg](https://github.com/screamerbg) made their first contribution in [#131](https://github.com/alaraun/homeassistant-eufy-home-security/pull/131)

## [0.4.7](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.6...v0.4.7) (2026-10-23)


### Features

* 49 more models get their settings, as the eufy app lists them (library 0.4.7) ([cf46647](https://github.com/alaraun/homeassistant-eufy-home-security/commit/cf466477721aee0f55da47d731525705d4382849))
* a camera's on/off switch where the eufy app offers it (library 0.4.7) ([issue 117](https://github.com/alaraun/homeassistant-eufy-home-security/issues/117)) ([cf46647](https://github.com/alaraun/homeassistant-eufy-home-security/commit/cf466477721aee0f55da47d731525705d4382849))
* a siren per camera the eufy app offers an alarm for, on and off as the camera reports it, and the HomeBase's own siren ([issue 117](https://github.com/alaraun/homeassistant-eufy-home-security/issues/117)) ([cf46647](https://github.com/alaraun/homeassistant-eufy-home-security/commit/cf466477721aee0f55da47d731525705d4382849))


### Bug Fixes

* 84 enum settings on 56 models show their value after a restart (library 0.4.7) ([issue 114](https://github.com/alaraun/homeassistant-eufy-home-security/issues/114)) ([cf46647](https://github.com/alaraun/homeassistant-eufy-home-security/commit/cf466477721aee0f55da47d731525705d4382849))
* a camera whose model cannot store a preset gets no Save current view button or card Save view tile, and one that cannot change its default preset refuses the change (library 0.4.7) ([cf46647](https://github.com/alaraun/homeassistant-eufy-home-security/commit/cf466477721aee0f55da47d731525705d4382849))
* a standalone camera such as the T8414 is armed as the eufy app does and shows its mode after a restart (library 0.4.7) ([issue 114](https://github.com/alaraun/homeassistant-eufy-home-security/issues/114)) ([cf46647](https://github.com/alaraun/homeassistant-eufy-home-security/commit/cf466477721aee0f55da47d731525705d4382849))
* a standalone video smart lock without a live stream is not woken for detection images ([130c0fa](https://github.com/alaraun/homeassistant-eufy-home-security/commit/130c0fae9efd0b26f6d1b16d8df5d489dba31452))
* an arm or setting change a station refuses names that station and says why ([issue 114](https://github.com/alaraun/homeassistant-eufy-home-security/issues/114)) ([cf46647](https://github.com/alaraun/homeassistant-eufy-home-security/commit/cf466477721aee0f55da47d731525705d4382849))
* **card:** a live view button's second press sends the action the first press named (a lock that locked itself in between was unlocked) ([130c0fa](https://github.com/alaraun/homeassistant-eufy-home-security/commit/130c0fae9efd0b26f6d1b16d8df5d489dba31452))
* **card:** a lock that is jammed, moving or in an unknown state offers no action; a lock that can open its latch offers Lock while unlocked or open ([130c0fa](https://github.com/alaraun/homeassistant-eufy-home-security/commit/130c0fae9efd0b26f6d1b16d8df5d489dba31452))
* **card:** after a camera switch, an answer for the previous camera acts on that camera only (a preset picture was stored for the camera now shown) ([130c0fa](https://github.com/alaraun/homeassistant-eufy-home-security/commit/130c0fae9efd0b26f6d1b16d8df5d489dba31452))
* **card:** the header's camera list returns to the card after full screen ([130c0fa](https://github.com/alaraun/homeassistant-eufy-home-security/commit/130c0fae9efd0b26f6d1b16d8df5d489dba31452))

## [0.4.6](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.5...v0.4.6) (2026-10-23)


### Features

* video smart locks (T8530, T8531, T8532, T853A, T85M0, T85M1, T85M2, T85V0) get the camera, detection and still entities, as the eufy app shows them as cameras; not tested on a video smart lock ([9effc3f](https://github.com/alaraun/homeassistant-eufy-home-security/commit/9effc3fde921ad0564313a2c18a003dda40efab2))


### Bug Fixes

* live view over the local connection is decided per device as the eufy app decides it: a Video Doorbell C30 behind a HomeBase 3 opens on the firmware the app streams it locally; a camera the app reaches only over WebRTC (such as some standalone T8170 from firmware 3.4.0.0) shows "No live view for this model", and the T7000 and T8040 stations raise the station-needs-WebRTC repair (library 0.4.6) ([issue 108](https://github.com/alaraun/homeassistant-eufy-home-security/issues/108)) ([7735c91](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7735c91c61d3928177b2bb156bc4036124a8b998))
* setting and guard-mode changes on a camera that answers with a plain reply code (seen on a T8414) confirm instead of reporting "did not confirm"; not tested on a T8414 (library 0.4.6) ([issue 114](https://github.com/alaraun/homeassistant-eufy-home-security/issues/114)) ([7735c91](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7735c91c61d3928177b2bb156bc4036124a8b998))
* the devices of a home shared with Share Home are found, listed per home as in the eufy app; not yet tested on a Share Home account (library 0.4.6) ([issue 45](https://github.com/alaraun/homeassistant-eufy-home-security/issues/45)) ([7735c91](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7735c91c61d3928177b2bb156bc4036124a8b998))
* the eufyCam S3 Pro (T8162) and the T8144, T8452, T8453 get camera and detection entities, the T8215 and T8217 count as doorbells with a ring event, and the baby cameras T8352, T8354 and the T8790 count as cameras, as in the eufy app (library 0.4.6) ([issue 123](https://github.com/alaraun/homeassistant-eufy-home-security/issues/123)) ([7735c91](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7735c91c61d3928177b2bb156bc4036124a8b998))

## [0.4.5](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.4...v0.4.5) (2026-10-22)


### Features

* **card:** `picture: auto | landscape | portrait`; a doorbell's tall picture shows whole ([issue 104](https://github.com/alaraun/homeassistant-eufy-home-security/issues/104)) ([5219ebe](https://github.com/alaraun/homeassistant-eufy-home-security/commit/5219ebee5e1605224aa34628a321becafa8e0593))
* **card:** `show_header`, `show_history` and `show_settings` options; with all three off the card is the picture alone ([issue 106](https://github.com/alaraun/homeassistant-eufy-home-security/issues/106)) ([5219ebe](https://github.com/alaraun/homeassistant-eufy-home-security/commit/5219ebee5e1605224aa34628a321becafa8e0593))
* **card:** a doorbell ring badge and `live_buttons` on the live view bar (a door lock, a gate) ([5219ebe](https://github.com/alaraun/homeassistant-eufy-home-security/commit/5219ebee5e1605224aa34628a321becafa8e0593))
* **card:** several cameras in one card with a camera list ([issue 86](https://github.com/alaraun/homeassistant-eufy-home-security/issues/86)) ([5219ebe](https://github.com/alaraun/homeassistant-eufy-home-security/commit/5219ebee5e1605224aa34628a321becafa8e0593))


### Bug Fixes

* setting and guard-mode changes on a camera that answers under eufy's fixed key (seen on a T8414) confirm instead of reporting "did not confirm"; not tested on a T8414 (library 0.4.5) ([issue 114](https://github.com/alaraun/homeassistant-eufy-home-security/issues/114)) ([9924875](https://github.com/alaraun/homeassistant-eufy-home-security/commit/99248759a7bb12667e6c04394544eabad2754dfc))

## [0.4.4](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.3...v0.4.4) (2026-10-21)


### Bug Fixes

* a camera that sends its settings and guard mode under eufy's fixed key or unencrypted (seen on a T8414) connects and shows them instead of staying unavailable; not tested on a T8414 (library 0.4.4) ([issue 114](https://github.com/alaraun/homeassistant-eufy-home-security/issues/114)) ([c782804](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c782804c22c21a5e2b9aa73c58b31fa643ef9824))

## [0.4.3](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.2...v0.4.3) (2026-10-21)


### Bug Fixes

* a HomeBase 2 detection picture in eufy's encoded formats is shown; one protected by Video Encryption is skipped (library 0.4.3) ([ffe6f19](https://github.com/alaraun/homeassistant-eufy-home-security/commit/ffe6f194d50c8424a20480e8e3ac76adaed60ab6))
* a verification code eufy refuses shows its own message and asks to sign in again for a new code, instead of saying the email or password is wrong ([ffe6f19](https://github.com/alaraun/homeassistant-eufy-home-security/commit/ffe6f194d50c8424a20480e8e3ac76adaed60ab6))
* signing in with two-step verification answers the code the way the eufy app does, so an e-mailed code is accepted (declared, not tested on a live account; library 0.4.3) ([ffe6f19](https://github.com/alaraun/homeassistant-eufy-home-security/commit/ffe6f194d50c8424a20480e8e3ac76adaed60ab6))

## [0.4.2](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.1...v0.4.2) (2026-10-19)


### Features

* a HomeBase 2 detection shows the picture its cloud push names, a recognised face or an event picture, as the camera's event image (declared, not tested) ([0a4cecd](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0a4cecd45cd4014197d19175f18fb444f2f906ad))
* a later push that names a more specific kind of a detection turns that kind's sensor on and fires the detection event again ([0a4cecd](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0a4cecd45cd4014197d19175f18fb444f2f906ad))


### Bug Fixes

* a HomeBase 2 detection that eufy reports as a person, pet or vehicle shows as that kind instead of motion (library 0.4.2) ([0a4cecd](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0a4cecd45cd4014197d19175f18fb444f2f906ad))
* several cloud pushes of one HomeBase 2 detection count as one detection (library 0.4.2) ([0a4cecd](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0a4cecd45cd4014197d19175f18fb444f2f906ad))

## [0.4.1](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.4.0...v0.4.1) (2026-10-19)


### Features

* a repair names the stations whose detections need cloud push (a HomeBase 2, a standalone camera) while it is off; its fix switches cloud push on ([7fbc6e8](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7fbc6e8527117257dfa9a283f8b064b1a0d8947c))
* diagnostics show whether each station sends its detections over the LAN ([7fbc6e8](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7fbc6e8527117257dfa9a283f8b064b1a0d8947c))


### Bug Fixes

* a camera's state is Streaming while a live view of it plays ([f2ec2f3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/f2ec2f3609e428a13738caf75a01cde8b512977d))
* a live view the camera refuses fails at once instead of waiting for the first frame (library 0.4.1) ([7fbc6e8](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7fbc6e8527117257dfa9a283f8b064b1a0d8947c))
* live view for cameras paired to a HomeBase 2 or 3 that the eufy app opens through the HomeBase, such as the T8600 (declared, not tested; library 0.4.1) ([7fbc6e8](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7fbc6e8527117257dfa9a283f8b064b1a0d8947c))
* the cloud push option is named "Cloud push for detections" and no longer says a HomeBase 2's detections arrive locally ([7fbc6e8](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7fbc6e8527117257dfa9a283f8b064b1a0d8947c))
* the T8210C, T8510P and T8520P get their settings and live view (library 0.4.1) ([7fbc6e8](https://github.com/alaraun/homeassistant-eufy-home-security/commit/7fbc6e8527117257dfa9a283f8b064b1a0d8947c))

## [0.4.0](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.3.11...v0.4.0) (2026-10-15)


### ⚠ BREAKING CHANGES

* per-mode device action switches, entry and leaving delay numbers and delay sensors are removed and their registry entries deleted; the HomeBase card edits each device's actions and delays per mode
* the HomeBase's alarm type control is removed; Sound alarm and Stop alarm are in the HomeBase card (library 0.4.0)
* the keypad password status is a read-only binary sensor, disabled by default (library 0.4.0)

### Features

* a HomeBase card: the station and its devices per security mode, custom modes, the weekly schedule, arming groups, cross-camera tracking, the station's settings by section and its status; every change is staged behind one Set, with a confirmation for changes that affect the alarm ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* a security mode select per HomeBase lists its modes by name, custom modes included ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* HomeBase settings the station does not report are read from the eufy cloud's device list, refreshed hourly (library 0.4.0) ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* HomeBases with pro alarm (T8020, T8023, T8024, T8026) get per-mode device tables in the HomeBase card, graded from the eufy app, not tested on hardware (library 0.4.0) ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* per-mode device action switches, entry and leaving delay numbers and delay sensors are removed and their registry entries deleted; the HomeBase card edits each device's actions and delays per mode ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* setting entities carry their section and value source (station, cloud, app default) as attributes, kept out of the recorder; settings the eufy app hides behind a warning start disabled ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* the camera card's settings tabs follow the library's setting sections; settings_groups takes section ids ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* websocket commands for the HomeBase configuration (modes, mode tables, schedule, cross-camera tracking, restart, sound/stop alarm) and arming groups; writes need an admin and are refused when the station changed since it was read ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))


### Bug Fixes

* a guard mode change on a station model the library has no data for (T8N00, T9000) is refused with an error instead of being sent (library 0.4.0) ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* a motion sensor's React to motion switch shows and sets the state the eufy app shows; it was inverted (library 0.4.0) ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* light switches carry the eufy app's names, so a camera no longer shows two Spotlight switches (library 0.4.0) ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* per-mode entry and leaving delays offer only the eufy app's choices: 0, 15, 30, 45, 60, 180 and 300 s (library 0.4.0) ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* registry entries of settings the library no longer lists are removed at setup ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* setting names are in sentence case like the eufy app's; entity ids do not change (library 0.4.0) ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* the camera card's settings dropdowns show five to eight options, open upward when there is no room below, and get a filter field for long lists ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* the HomeBase's alarm type control is removed; Sound alarm and Stop alarm are in the HomeBase card (library 0.4.0) ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))
* the keypad password status is a read-only binary sensor, disabled by default (library 0.4.0) ([53c6e9e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/53c6e9e4ab1c186e055b513b2fbdefb80f3d3642))

## [0.3.11](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.3.10...v0.3.11) (2026-10-14)


### Bug Fixes

* live view of a HomeBase 2 camera no longer freezes when a keyframe arrives in parts (library 0.3.17) ([fe913c2](https://github.com/alaraun/homeassistant-eufy-home-security/commit/fe913c26eb51264fb00a87e989970f4d6686102e))

## [0.3.10](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.3.9...v0.3.10) (2026-10-14)


### Features

* pan/tilt, presets and zoom for every camera model whose eufy app declares them (library 0.3.16) ([b337fd0](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b337fd0ff07440cadcf9c9caaa98e74d496432f1))


### Bug Fixes

* Home Assistant 2026.10.0 or newer is required ([e0164d0](https://github.com/alaraun/homeassistant-eufy-home-security/commit/e0164d0cf13096ba13626d9f17778edab9432ba4))

## [0.3.9](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.3.8...v0.3.9) (2026-10-14)


### Bug Fixes

* a HomeBase camera's live view opens without broken first frames (library 0.3.15) ([db02bc1](https://github.com/alaraun/homeassistant-eufy-home-security/commit/db02bc14afd50eeb3e1656ad93c349caf2c01b51))

## [0.3.8](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.3.7...v0.3.8) (2026-10-13)


### Features

* a Last event image entity per camera ([#83](https://github.com/alaraun/homeassistant-eufy-home-security/issues/83)) ([653f3c8](https://github.com/alaraun/homeassistant-eufy-home-security/commit/653f3c82d67760f9f9e020769cb37d9e629f7657))


### Bug Fixes

* no battery or charging entities for a camera model without a battery ([#84](https://github.com/alaraun/homeassistant-eufy-home-security/issues/84)) ([45e6f80](https://github.com/alaraun/homeassistant-eufy-home-security/commit/45e6f8093193152ac2bb4a77eecdbf81d90a55da))

## [0.3.7](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.3.6...v0.3.7) (2026-10-13)


### Bug Fixes

* storage entities of figures a station does not report are removed ([#80](https://github.com/alaraun/homeassistant-eufy-home-security/issues/80)) ([72e89ef](https://github.com/alaraun/homeassistant-eufy-home-security/commit/72e89efd5619b55be9ab59ada208e7c9059d6844))
* the camera card shows Custom-only settings only while Custom is chosen ([#82](https://github.com/alaraun/homeassistant-eufy-home-security/issues/82)) ([44e0e85](https://github.com/alaraun/homeassistant-eufy-home-security/commit/44e0e854106a6a10e1ff03e86c079bdfcaa0fe88))

## [0.3.6](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.3.5...v0.3.6) (2026-10-13)


### Bug Fixes

* HomeBase 2 storage sizes, a repair for WebRTC-only stations, standalone T8442/T8200 live view (library 0.3.14) ([#78](https://github.com/alaraun/homeassistant-eufy-home-security/issues/78)) ([6dd16d3](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6dd16d305a8e395ad74f0f61039e3108aa50b910))

## [0.3.5](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.3.4...v0.3.5) (2026-10-12)


### Bug Fixes

* the S100 (T84A1) connects and a refused storage query is not repeated (library 0.3.12) ([#76](https://github.com/alaraun/homeassistant-eufy-home-security/issues/76)) ([bb8b631](https://github.com/alaraun/homeassistant-eufy-home-security/commit/bb8b631216c11c06f8db571080fa25dbc6f98871))

## [0.3.4](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.3.3...v0.3.4) (2026-10-12)


### Bug Fixes

* H.264 clips are stored, and the S100 (T84A1) and Doorbell 2K (T8200) connect (library 0.3.10) ([#72](https://github.com/alaraun/homeassistant-eufy-home-security/issues/72)) ([cf9c4b9](https://github.com/alaraun/homeassistant-eufy-home-security/commit/cf9c4b9f852bc5765cb57e49fe79e86caa2c9edb))
* stills from H.264 cameras decode, and the card plays them over WebRTC in every browser (library 0.3.11) ([#75](https://github.com/alaraun/homeassistant-eufy-home-security/issues/75)) ([1ed52a4](https://github.com/alaraun/homeassistant-eufy-home-security/commit/1ed52a4a040b733a905562ee4b18baf950c377e0))

## [0.3.3](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.3.2...v0.3.3) (2026-10-11)


### Bug Fixes

* HomeBase 2 cameras' H.264 live video plays and a standalone T8442 comes up (library 0.3.9) ([#70](https://github.com/alaraun/homeassistant-eufy-home-security/issues/70)) ([f2fa338](https://github.com/alaraun/homeassistant-eufy-home-security/commit/f2fa338e905bada158a17573dac536ca7f0d1fa4))

## [0.3.2](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.3.1...v0.3.2) (2026-10-10)


### Features

* a second press on the camera card's record button stops the recording (library 0.3.8) ([#69](https://github.com/alaraun/homeassistant-eufy-home-security/issues/69)) ([0e6d914](https://github.com/alaraun/homeassistant-eufy-home-security/commit/0e6d9147c9e04c3c56b0bea70aef2534157e0e5a))


### Bug Fixes

* a station with a P2P id local connections do not accept is skipped with a repair, the account's other stations load (library 0.3.7) ([#68](https://github.com/alaraun/homeassistant-eufy-home-security/issues/68)) ([4a1f977](https://github.com/alaraun/homeassistant-eufy-home-security/commit/4a1f9773d8970d467c9f7aeb66dfd18b3f04171d))
* the camera card centres the icons of its picture controls ([#66](https://github.com/alaraun/homeassistant-eufy-home-security/issues/66)) ([08e14e7](https://github.com/alaraun/homeassistant-eufy-home-security/commit/08e14e712cfabc1cd908df24f07a0dec42f5cd9b))

## [0.3.1](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.3.0...v0.3.1) (2026-10-10)


### Bug Fixes

* a camera behind a HomeBase shows its detection sensitivity, recording quality, notification type, view mode and snooze (library 0.3.6) ([#64](https://github.com/alaraun/homeassistant-eufy-home-security/issues/64)) ([f3391e8](https://github.com/alaraun/homeassistant-eufy-home-security/commit/f3391e8b9464774918d10a13a25569172a72982d))

## [0.3.0](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.2.2...v0.3.0) (2026-10-10)


### Features

* settings a camera reports behind its HomeBase (library 0.3.5) ([#59](https://github.com/alaraun/homeassistant-eufy-home-security/issues/59)) ([1e45e54](https://github.com/alaraun/homeassistant-eufy-home-security/commit/1e45e546f971b36f9311d1e3e5e1c61a29f89493))


### Miscellaneous Chores

* release 0.3.0 ([#60](https://github.com/alaraun/homeassistant-eufy-home-security/issues/60)) ([a08d278](https://github.com/alaraun/homeassistant-eufy-home-security/commit/a08d27860c17a1db872db117d524bc93194f885c))

## [0.2.2](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.2.1...v0.2.2) (2026-10-09)


### Features

* live video for every camera the library can open on its station (library 0.3.4) ([#57](https://github.com/alaraun/homeassistant-eufy-home-security/issues/57)) ([9dfbf06](https://github.com/alaraun/homeassistant-eufy-home-security/commit/9dfbf06f3bb1d9d1ed58523a41b171a8ad80342e))

## [0.2.1](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.2.0...v0.2.1) (2026-10-09)


### Features

* the camera card saves the current view as a preset, with the live picture ([#53](https://github.com/alaraun/homeassistant-eufy-home-security/issues/53)) ([6ed247a](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6ed247ae3062ac3cff6dd3d25e8040f64603f220))


### Bug Fixes

* a sign-in that ends in "could not reach eufy" logs its cause ([#54](https://github.com/alaraun/homeassistant-eufy-home-security/issues/54)) ([aae4234](https://github.com/alaraun/homeassistant-eufy-home-security/commit/aae4234503c5150af66d5f447bdcdb572c7ba61b))
* the camera card says when a recorded clip ended early ([#52](https://github.com/alaraun/homeassistant-eufy-home-security/issues/52)) ([68a2f63](https://github.com/alaraun/homeassistant-eufy-home-security/commit/68a2f639cd0e2b9eb06585388eb136d156ba2ea9))
* the stale-device check reads the device's config entry, not the deprecated list ([#49](https://github.com/alaraun/homeassistant-eufy-home-security/issues/49)) ([e47aff6](https://github.com/alaraun/homeassistant-eufy-home-security/commit/e47aff6b2f08292d6110195eb24532bf6dc36b99))

## [0.2.0](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.1.10...v0.2.0) (2026-10-09)


### Features

* a repair for the integration's own sign-in budget, and removed countries' devices go even when eufy refuses the list (library 0.3.1) ([#46](https://github.com/alaraun/homeassistant-eufy-home-security/issues/46)) ([6ee5aee](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6ee5aee2481a68bb8a11d8f931b0bf67d25ad76b))
* the camera card hides its controls during live video ([#42](https://github.com/alaraun/homeassistant-eufy-home-security/issues/42)) ([54cfc6b](https://github.com/alaraun/homeassistant-eufy-home-security/commit/54cfc6b7908fc94d473b9c1a79371c779371187b))


### Bug Fixes

* remove devices the eufy device list no longer names ([#41](https://github.com/alaraun/homeassistant-eufy-home-security/issues/41)) ([6696ec9](https://github.com/alaraun/homeassistant-eufy-home-security/commit/6696ec93fdf0182e1fc0f56fc995cf297810f4ca))
* the station list asks a week of days per page, so a camera with few recordings answers at once ([#43](https://github.com/alaraun/homeassistant-eufy-home-security/issues/43)) ([56d6d24](https://github.com/alaraun/homeassistant-eufy-home-security/commit/56d6d24a3e87e52d29c20bd0e052bb16600f227a))


### Miscellaneous Chores

* release 0.2.0 ([#47](https://github.com/alaraun/homeassistant-eufy-home-security/issues/47)) ([185292e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/185292ef07fc311385c95ec39d200814a691f5c1))

## [0.1.10](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.1.9...v0.1.10) (2026-10-09)


### Features

* options in collapsible sections; extra countries marked experimental ([#38](https://github.com/alaraun/homeassistant-eufy-home-security/issues/38)) ([a953beb](https://github.com/alaraun/homeassistant-eufy-home-security/commit/a953bebe6ad01ae9aa45f97c8f3695931b2118aa))


### Bug Fixes

* cameras and doorbells of every model the eufy app names get their entities (library 0.3.0) ([#37](https://github.com/alaraun/homeassistant-eufy-home-security/issues/37)) ([4dc359c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/4dc359c95ff19391d0e1147159f6c2ce01bb2535))
* the options sections show the saved values ([#40](https://github.com/alaraun/homeassistant-eufy-home-security/issues/40)) ([fcdcc00](https://github.com/alaraun/homeassistant-eufy-home-security/commit/fcdcc0002d19c117f6c3c48e3b1c64f145905350))
* the sign-in limit repair names a clock time and goes when it passes ([#36](https://github.com/alaraun/homeassistant-eufy-home-security/issues/36)) ([90d59ca](https://github.com/alaraun/homeassistant-eufy-home-security/commit/90d59ca2363a314991b17856c159210a3de13daa))

## [0.1.9](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.1.8...v0.1.9) (2026-10-08)


### Features

* extra eufy sign-in countries for homes shared from another country ([#34](https://github.com/alaraun/homeassistant-eufy-home-security/issues/34)) ([b9d8274](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b9d827421dac2b8b8e1cb9d4c788961515275248))
* sign in with the eufy app's country; name unaccepted invitations ([#33](https://github.com/alaraun/homeassistant-eufy-home-security/issues/33)) ([b7c4c96](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b7c4c96d42b43465fa2c17e43a393fde4f50aa28))

## [0.1.8](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.1.7...v0.1.8) (2026-10-08)


### Bug Fixes

* a station that sends a non-printable session key connects ([#29](https://github.com/alaraun/homeassistant-eufy-home-security/issues/29)) ([2a4c7ba](https://github.com/alaraun/homeassistant-eufy-home-security/commit/2a4c7bafc5381a55a58658478f0583fe2b12f854))

## [0.1.7](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.1.6...v0.1.7) (2026-10-08)


### Features

* the diagnostics download carries the library's account report ([#27](https://github.com/alaraun/homeassistant-eufy-home-security/issues/27)) ([c9d7ec7](https://github.com/alaraun/homeassistant-eufy-home-security/commit/c9d7ec7d9f88c2b8aeda9c611c865a8f2ad94c9d))

## [0.1.6](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.1.5...v0.1.6) (2026-10-07)


### Bug Fixes

* a station key eufy serves unusable gets its own repair ([#24](https://github.com/alaraun/homeassistant-eufy-home-security/issues/24)) ([627729c](https://github.com/alaraun/homeassistant-eufy-home-security/commit/627729c5fa14f21081d5320f2a5ce00f3180162e))

## [0.1.5](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.1.4...v0.1.5) (2026-10-07)


### Bug Fixes

* ask for eufy's two-step verification code when signing in ([#22](https://github.com/alaraun/homeassistant-eufy-home-security/issues/22)) ([1f282cc](https://github.com/alaraun/homeassistant-eufy-home-security/commit/1f282cc25b039a8295d46cb2b1d233f24c9fa62b)), closes [#19](https://github.com/alaraun/homeassistant-eufy-home-security/issues/19)

## [0.1.4](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.1.3...v0.1.4) (2026-10-07)


### Features

* support the T8410 and the T8161 with eufy-home-security 0.2.2 ([#20](https://github.com/alaraun/homeassistant-eufy-home-security/issues/20)) ([b57f2b2](https://github.com/alaraun/homeassistant-eufy-home-security/commit/b57f2b2e258a1762999fe19c2af1bd8dab9523ee))

## [0.1.3](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.1.2...v0.1.3) (2026-10-07)


### Features

* look for devices in every eufy region only when the option is on ([#17](https://github.com/alaraun/homeassistant-eufy-home-security/issues/17)) ([1e9f99e](https://github.com/alaraun/homeassistant-eufy-home-security/commit/1e9f99e56623f02135ed553e0e5b06dd43607a75))

## [0.1.2](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.1.1...v0.1.2) (2026-10-06)


### Features

* History day picker, HA editor selector and theme colours in the camera card ([#12](https://github.com/alaraun/homeassistant-eufy-home-security/issues/12)) ([443d232](https://github.com/alaraun/homeassistant-eufy-home-security/commit/443d232608df469cdfad7dc7225ed6f33b3966fc))

## [0.1.1](https://github.com/alaraun/homeassistant-eufy-home-security/compare/v0.1.0...v0.1.1) (2026-10-06)


### Bug Fixes

* adopt eufy-home-security 0.1.2; repair issue when eufy has no station key ([#7](https://github.com/alaraun/homeassistant-eufy-home-security/issues/7)) ([680d151](https://github.com/alaraun/homeassistant-eufy-home-security/commit/680d151dfae8e379222d2dfa76df913cbe2e5dca)), closes [#6](https://github.com/alaraun/homeassistant-eufy-home-security/issues/6)

## 0.1.0

The first public release: a Home Assistant integration for eufy Security HomeBase systems
and standalone eufy battery cameras, local over the LAN, with the eufy cloud used for
sign-in, the device list, device keys and optional push. Built on the
[`eufy-home-security`](https://pypi.org/project/eufy-home-security/) library 0.1.1.

### Setup and account

- Config flow with the eufy account's e-mail and password; the session is kept across
  restarts, and Home Assistant never signs in by itself.
- **Reconfigure** to sign in again, with a prompt before signing out another client that
  holds the session; an optional 6-hourly session check.
- Repair issues for an ended session, eufy's sign-in limit, a rejected HomeBase key, an
  account mismatch, a missing `/media` mount and cloud push that is not running.
- **Refresh device list** button for devices added to the account later.

### Alarm and detections

- Alarm panel per HomeBase and standalone camera: arm Home, arm Away and disarm over the
  LAN, confirmed by the HomeBase; Schedule and Custom modes are shown.
- Motion, person, pet and vehicle sensors, and detection, alarm, arming and doorbell
  events, by local push from the HomeBase.
- Optional cloud push for the detections of standalone cameras.

### Cameras

- Camera entity with the latest detection's image (thumbnail, HD frame, or both), plus
  **Refresh event image** and **Capture live image** buttons.
- Live video, passed through without transcoding, shared by every viewer of a camera, with
  a configurable number of sessions per HomeBase.
- `eufy_home_security.record` action: records a clip of the live stream to the media
  folder.
- Event history in the media folder (images, optional event videos copied from the
  HomeBase), kept for a configurable number of days.
- Pan/tilt cameras: presets with captured images, pan, tilt and zoom buttons and actions,
  default and live-view presets.

### Settings and status

- Device settings from the library's per-model data as switches, selects, numbers and
  text, read-only ones as disabled diagnostic sensors; per-mode alarm actions and entry
  and leaving delays.
- Battery, signal, firmware, storage, charging and solar entities where the device
  reports them; firmware update entities.

### Camera card

- A dashboard card for each camera ships with the integration and registers itself: live
  view, pan/tilt and presets, record, saved history, recordings on the HomeBase, settings.

### Diagnostics

- Diagnostics download with serials shortened and names removed; per-model data source in
  `models`.
