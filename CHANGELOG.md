<!--
SPDX-FileCopyrightText: 2021 Katie Mulliken <katie@mulliken.net>

SPDX-License-Identifier: GPL-3.0-only
-->

# Changelog
All notable changes to this project will be documented in this file.
See [conventional commits](https://www.conventionalcommits.org/) for commit guidelines.

- - -
## 0.10.0 - 2026-12-23

### Breaking Changes

* `Wyzeapy.login()` now takes `email, key_id, api_key, password=None, token=None`. Move positional passwords after the API key or use keyword arguments (#442).

### Features

* `login()` returns the issued or refreshed `Token`. Pass a saved token without a password to resume a session. Omitting both credentials raises `ValueError` before authentication (#442).

### Bug Fixes

* A delayed rejection of an old refresh token no longer marks a newer token as rejected or calls the authentication failure callback (#407).

- - -
## 0.9.3 - 2026-12-02

### Bug Fixes

* Keep Authorization headers, API keys, 2FA codes, lock BLE tokens and bulb local keys out of debug logs; `sanitize()` now matches keys case-insensitively, looks inside lists and returns a copy (#421)
* Raise `LoginError` instead of `KeyError` when Wyze rejects a 2FA code (#422)
* Pick up a bulb's new IP on update, retry local control 5 minutes after a failure instead of staying on the cloud until restart, and give up on an unreachable bulb after 5 seconds (#422)
* Report the irrigation zone that is watering now from `get_schedule_runs`, and leave irrigation IP, serial, SSID and RSSI as `None` instead of placeholder values when Wyze omits them (#422)
* Stop `Bulb.color` and `Device.__repr__` raising for plain bulbs and unknown device types (#422)

- - -
## 0.9.2 - 2026-12-02

0.9.1 was never published; its tag was used by a release that has since been deleted.

### Bug Fixes

* After an HTTP 429 on token refresh, wait for Wyze's Retry-After delay (capped at a day), or 15 minutes without one, before calling the refresh endpoint again (#418)
* Log rate-limited update passes at debug level instead of a traceback for every device (#418)
* Keep camera and sensor update workers running after unexpected errors such as timeouts, and stop the sensor worker once its event loop closes (#418)
* Keep the update manager polling after every device is removed, and remove the right device when two compare equal (#417)

- - -
## 0.9.0 - 2026-12-02

### Features

* Raise `RefreshTokenError`, a subclass of `AccessTokenError`, when Wyze rejects the refresh token, and add `Wyzeapy.register_for_auth_failure_callback()` so callers can ask the user to log in again (#412)
* Raise `RateLimitError` when Wyze answers a login, 2FA or token refresh with HTTP 429 (#412)

### Bug Fixes

* Stop retrying a rejected refresh token, which flooded Wyze with refresh calls until it rate limited the user's IP (#412)
* Keep camera and sensor update workers running after auth errors (#412)
* Read the token refresh response before its session closes, and refresh HMS calls through the refresh lock (#412)
* Stop the camera update worker once its event loop closes (#411)
* Make `has_hms` look up the HMS id when it was never fetched (#410)
* Route `/app` API calls through app.wyzecam.com, whose certificate chains to the DigiCert G2 root (#296)

- - -
## 0.8.1 - 2026-11-05

### Bug Fixes

* Send thermostat heat and cool setpoints as strings so Wyze accepts setpoint changes (#370)

### Refactoring

* Share the cached device inventory lookup across device services (#361)

- - -
## 0.8.0 - 2026-10-22

### Features

* Add typed irrigation runtime and controller information APIs while preserving existing raw device-info and schedule-run return formats (#308)

### Bug Fixes

* Use the required device identifier in signed irrigation device-info requests (#308)
* Accept camera stream responses that omit the power property and avoid including stream response details in errors (#351)

### Dependencies

* Update the locked aiohttp and certifi versions; runtime dependency bounds are unchanged (#354, #358)

- - -
## 0.7.0 - 2026-10-19

### Features

* Add leak sensor and temperature/humidity sensor support (#342)

### Bug Fixes

* Build the SSL context off the event loop (#326)
* Pace sensor and camera polling to avoid Wyze rate limits. Sensor state now comes from the device list, refreshed at most every 5 minutes (#342)

- - -
## 0.6.1 - 2026-07-14

### Bug Fixes

* Throttle air purifier AQI refreshes (#265)
* Fix WLPA19 bulb on/off commands (#273)
* Restore Wyze API TLS verification with the packaged legacy root (#288)
* Preserve system CA certificates in the Wyze TLS context (#289)

- - -
## 0.6.0 - 2026-06-07

### Features

* Add support for Wyze air purifiers (#262)
* Add support for Wyze Cam Pan v4 (HL_PAN4) (#252)

- - -
## 0.5.0..0.5.26 - 2023-12-08

### Bug Fixes

* Update device UUID extraction logic in BaseService
* Add CodeQL configuration for improved security analysis
* Better handle token expiration (#83)
* Update notification endpoint (#81)
* Update motion properties (#82)
* Fix aiohttp conflict with homeassistant
* Fixed toggles and properties for many camera models
* Fix value error that might occur under certain conditions
* Pass mutex to DeviceUpdater (#64)
* Guard against empty queue in update_manager
* Fix lock querying - update access_token (#57)
* Protect update function in update_manager.py (#54)
* Handle sun match (#49)
* Remove color mode change (#47)

### Features

* Add support for UnLocking and Locking states for Wyze Lock (#75)
* Add support for outdoor plug energy sensors (#79)
* Add API Key/ID support (#70)
* Support for camera sirens (#42)
* Add option to unload entities (#37)
* Add cloud fallback when local control is unavailable (#35)
* Support for lightstrips (#32)
* Local control for color bulbs (#31)
* Support for Floodlight (#45)
* Support music mode (#44)
* Add global local control option (#38)
* Update manager - use a mutex (#60)
* Re-enable and fix thermostat presets (#59)
* Add Camera motion detection switch (#56)
* Handle music mode switch (#55)
* Add new Wyze wall switch (#52)
* Add notification property (#46)

### Dependencies

* Bump aiohttp from 3.8.1 to 3.8.5 (#69)
* Bump aiohttp from 3.10.9 to 3.10.11
* Bump idna from 3.6 to 3.7 (#90)
* Bump aiohttp from 3.9.3 to 3.9.4 (#89)

### Continuous Integration

* Add publish workflow and adjust job names
* Add prerelease github workflow

### Miscellaneous Chores

* Bump patch version
* Update repository name
* Update poetry
* Fix wall switch service compatibility
* Update exceptions handling

- - -
## 0.4.4..0.5.0 - 2021-10-06


### Continuous Integration

6751e7 - Add Semgrep CI - semgrep.dev on behalf of @JoshuaMulliken
cd937f - add codeql-analysis.yml - Katie Mulliken

### Bug Fixes

19146d - update manager inconsistencies and infinite loop (#1)* refactor: update_manager: Add some consistency to the updates_per_interval valuechange the name of this argument so that it is more clear that this should be the time between updates. Additionally add a doc string to give some context.This also means that we'll need to calculate the interval/updates_per_interval to get the actual countdown time.* fix: update_manger: fix the infinite loop while trying to conduct a backoffthis infinite loop was created because of an inconsitency in how the updates_per_interval value was being used between the classes. Now that it's being used an intended, the value should be used directly in these values.A smaller updates_per_interval will equate to a longer time between updates for a device. - Joe Schubert
4e6d3e - ensure that updates_per_interval cannot be reduced to zero - Katie Mulliken

### Features

da4455 - Utilize an update_manager to alleviate load on wyze's api (#1)Co-authored-by: Katie Mulliken <katie@mulliken.net> - Joe Schubert

### Miscellaneous Chores

a92950 - bump version to stable - Josh Mulliken
82b588 - bump version - Josh Mulliken
ed7eb5 - bump version - Katie Mulliken
fea63d - correct license information - Josh Mulliken

- - -
## 0.4.4 - 2021-09-27


### Bug Fixes

f08f6b - fix lock status being flipped - Katie Mulliken


### Miscellaneous Chores

b7cd51 - bump version in setup.cfg - Katie Mulliken


- - -
## 0.4.3 - 2021-09-26


### Bug Fixes

88e1bb - modify pypi version number - Katie Mulliken


- - -
## 0.4.2 - 2021-09-26


### Bug Fixes

8e26ff - remove redundent return before the logging functions - Katie Mulliken


### Documentation

532552 - update changelog to fit what cocogitto expects - Katie Mulliken


- - -
## 0.4.0..0.4.1 - 2021-09-26


### Miscellaneous Chores

8c9f7a - cleanup old files - Katie Mulliken
726a46 - bump version - Katie Mulliken

### Features

8bff85 - add logging for get, patch, and delete - Katie Mulliken
