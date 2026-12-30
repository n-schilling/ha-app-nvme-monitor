# Changelog

All notable changes to this app are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the app uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [3.6.3] - 2026-12-30

### Changed

- The example automation in the documentation clears its notification once the drive is fine again, keeps it while the sensor is unavailable, and catches up at the start of Home Assistant
- Built on `home-assistant/base-debian:trixie-2026.12.0` (was trixie-2026.11.1)

## [3.6.2] - 2026-12-22

### Fixed

- A damaged history file of the web page was overwritten with the next save, and one that was no valid JSON even without a word in the log. It is now set aside as `history.json.broken` with a warning in the log, and the history goes on with the entries that are still valid. A history file that cannot be read at the moment is left as it is instead of being overwritten

## [3.6.1] - 2026-12-21

### Changed

- Built on `home-assistant/base-debian:trixie-2026.11.1` (bashio 0.20.0)
- The interval option names its range in the app's settings (30 to 3600 seconds)

### Fixed

- When the MQTT broker was not yet reachable at the start (after a reboot, or while it was still starting), the monitor stopped at once and was restarted every second; it now waits until the broker takes the discovery, with one warning, trying again every 5 seconds
- When the MQTT broker could not be read during the discovery while the device message still went through, the hand-over of sensors from versions before 2.1.0 and the removal of sensors that are gone were skipped for good; the device is now announced only after a successful read, and the app tries again. After the broker was away, the discovery is sent again with the next round

## [3.6.0] - 2026-12-02

### Changed

- Requires Home Assistant 2026.12 or later

## [3.5.0] - 2026-11-17

### Changed

- The page looks like Home Assistant's own pages and the integrations' pages: on a phone without Home Assistant's extra bar, with the menu button, the views at the bottom and clear of the notch. On a wide screen the views sit centred in the header, each with its icon, and the header shows no icon or name beside them; on a phone (Home Assistant's narrow, below 870 px) the menu button opens Home Assistant's sidebar and the views are a bar at the bottom, kept clear of the home bar. The frame comes from the script shared by all apps, `ha-frame.js`, inline in the page's one script (still allowed by its hash alone)

## [3.4.3] - 2026-11-17

### Security

- The page allows its one script only by its hash (`script-src 'sha256-…'`) instead of any inline script, so a text that ever slipped through unescaped could not run a script in it; images only from the page itself (no `data:`, which the page does not use). The Page check reads the security headers on every answer of the page

## [3.4.2] - 2026-11-17

### Changed

- The page's header follows the shared app standard: the shared stylesheet (`ha.css`) now has the rules for the icon, the tabs and the bottom bar on a phone, so the page no longer carries its own copy of them, and it keeps the shared stylesheet and its own rules in two separate blocks. The look stays the same. Every view has its own address, the first one too (`?tab=overview`); an address without a view still opens the Overview

## [3.4.1] - 2026-11-14

### Changed

- Home Assistant pulls the app's image from the GitHub Container Registry (`ghcr.io/n-schilling/{arch}-nvme-monitor`) instead of building it on your machine: installing and updating are faster, and a backup of the app no longer contains the image (about 66 MB), only its data. The release workflow builds the image for both architectures and pushes it before it tags the version. Restoring a backup pulls the image of the backed-up version, so it needs the registry

## [3.4.0] - 2026-11-11

### Changed

- The page is split into views instead of one long page, as tabs in the header row next to the name, like Network Plus: Overview (each drive's state and key figures, the state leads to its health), Health (health values and the drive's error log), Temperature (sensors, thresholds, throttling and the hourly chart) and History (data written per day and the days a counter of trouble grew). With several drives each view lists them all. The view is in the URL (`?tab=`), so reload and back keep it. On phone width the tabs are a bar with icons at the bottom

## [3.3.0] - 2026-11-11

### Changed

- The page's header starts with the app's icon, the one of the app store, left of the name, like on the pages of all of these apps and integrations. The app serves the icon itself as `icon.png` next to the page, so it needs no new permission. The page has one view (a section per drive), so there are no tabs
- The page check also checks that the icon loads and sits in the row of the name

## [3.2.1] - 2026-11-11

### Changed

- The web page speaks the language of Home Assistant's interface (German or English), no longer that of the browser: it reads the user's language from Home Assistant around its frame, keeps it in a cookie for the app's ingress path and reloads once when it changes. Without that cookie it still follows the browser
- CI builds and tests aarch64 natively on an arm64 runner instead of emulating it, and no longer runs a second time on `main`: the release workflow starts on the push to `main` and checks that CI passed for that commit before it tags

## [3.2.0] - 2026-11-11

### Changed

- The web page has the same header as the pages of the other apps: the app's name, the time the page was read ("As of …", also before the first reading), a refresh button that reloads the page, and the gear for the app's settings
- CI checks the page in the built image through a made-up ingress with headless Chromium (header, version line, no console errors or content security policy violations, light, dark, German, phone width); the same script makes the screenshots

## [3.1.1] - 2026-11-11

### Security

- The web page no longer gets the Supervisor token
- A narrower AppArmor profile: only the capabilities, networks, programs and paths the app uses, tested on a real installation

## [3.1.0] - 2026-11-10

### Added

- The web page shows the app's name and version at the bottom
- Days without a reading are visible in the history: data written over a gap is spread evenly over its days as lighter bars, with the whole amount in the tooltip, and a counter of trouble that grew in a gap is listed with the whole gap instead of the day after it

### Changed

- The web page runs as a user of its own, without root and without the `SYS_ADMIN` capability the monitor needs to read the drives; its history moves to `/data/web` when the app starts
- The MQTT broker's address and credentials are no longer on the command line of the mosquitto clients, where other processes could read the password, but in their configuration files, readable by root only; a broker that asks for TLS gets it
- The web page sends security headers (`X-Content-Type-Options`, a content security policy)
- A drive whose SMART log does not answer at the start is monitored all the same and read again every interval; before, it was skipped until the app restarted
- Without any NVMe drive or MQTT service the app stops with a fatal error in its log, instead of restarting every second
- Requires Home Assistant 2026.11 or later; the documentation follows its terms, with an overview, the flow of a reading and the states of the sensor as diagrams, and new screenshots
- The web page uses the stylesheet all apps of this author share, closer to Home Assistant's own look
- The base image is pinned by version and digest, so a moved tag cannot change the app unnoticed; Dependabot proposes updates
- The README explains how to work on the app: where the code is, how to run the checks and how a release is made
- Built on `home-assistant/base-debian:trixie-2026.11.0`, pinned, so a rebuild gives the same image; Dependabot proposes new versions

### Fixed

- A drive that could not be read lost its error log entries and throttling state on the page, just when they would explain the failure; the page now keeps those of the last reading
- "No reading: the monitor does not run" did not show for a drive that was not readable
- A history file with entries in an unexpected form stopped the history from growing; such entries are now left out with one warning
- Stopping the app could take up to 10 seconds while the MQTT broker was away
- A compiled Python file that does not belong to the app was part of the repository and the image

## [3.0.0] - 2026-11-02

### Added

- A web page in the sidebar (ingress, administrators only, read only) with the whole SMART log of every drive: health, wear, spare, errors, unsafe shutdowns, the critical warning by name, all temperature sensors and thresholds, throttling, data read and written, power-on hours and power cycles, and the drive's error log when it has entries
- A history on that page, kept in the app's data: lowest and highest temperature per hour for 30 days, data written per day for 90 days, and the days on which media errors, error log entries, unsafe shutdowns or wear grew

### Changed

- **Breaking:** Home Assistant gets one entity per drive, **Drive problem**. The 13 other sensors (temperatures, data written, wear, available spare, media errors, error log entries, unsafe shutdowns, thermal throttling events, time and active, critical warning) are removed with their retained states; their values are on the web page. Automations and dashboards that use them need to change, and their recorded history stays in Home Assistant until you delete it
- Drive problem also turns on for thermal throttling the temperatures explain, with the reason `thermal throttling, …`
- The image contains Python 3 for the web page

## [2.3.0] - 2026-11-01

### Changed

- Thermal throttling active turns on only when the drive also shows heat: a temperature warning, time above its warning or critical temperature, or a composite temperature at most 10 °C below its lowest threshold. Some firmware, for example on the Patriot P300, lets the throttling counters grow at 40 °C, 60 °C below its throttling threshold; that was reported as throttling and logged as a warning every minute
- Counters that grow without heat set the new attribute `counters_grew_without_heat` and are logged once per episode as info
- Real throttling is logged once as a warning with its reason when it starts and once when it ends, instead of a warning on every reading

## [2.2.5] - 2026-10-27

### Changed

- Rebuilt on the current `home-assistant/base-debian:trixie` (2026.10.3): the Debian system packages and the packages the app installs are upgraded to their latest security updates; s6-overlay and bashio are unchanged

## [2.2.4] - 2026-10-19

### Fixed

- The app no longer stops when the MQTT broker is away, for example during its restart: it logs one warning with the reason and one line once the broker answers again, instead of an `Error: …` line for every message; a round stops at its first message the broker does not take
- A message the broker did not take was reported as `Reading nvme0 failed`

### Changed

- The temperature thresholds are sent with every round, like the availability, in case the broker lost its retained messages

## [2.2.3] - 2026-10-11

### Changed

- The base image is set in the Dockerfile only (multi-arch `base-debian:trixie`, unchanged contents); the deprecated `build.yaml` is gone, so the Supervisor no longer warns about it when building the app

## [2.2.2] - 2026-10-09

### Changed

- The log no longer starts with s6-overlay's warning that user bundles in `s6-rc.d` are deprecated; the service is now registered in `user-bundles.d`. The Debian base image ships s6-overlay 3.2.3.2 since the last build

## [2.2.1] - 2026-10-09

### Changed

- s6-overlay logs only warnings and errors, so the start and stop of the app no longer fill the log with `s6-rc: info` lines

## [2.2.0] - 2026-10-07

### Added

- *Drive problem*: one binary sensor per drive for automations, on for a critical warning, media errors, the spare at or below the drive's threshold, or the rated endurance used up; the `reasons` attribute names them

## 2.1.1 - 2026-10-07

### Fixed

- Moving to device discovery stopped on the empty lines between old discovery messages that end in a newline

## 2.1.0 - 2026-10-07

### Added

- Option `log_level`: `info`, `warning` or `error`

### Changed

- Device based MQTT discovery: one retained message per drive announces it with all its entities. The entities announced one by one before are handed over with their entity IDs and history, and their old topics are removed

## 2.0.0 - 2026-10-07

**Breaking: the app is now NVMe Monitor and covers the NVMe drives only.** Install Crash Guard 1.2.0 or later to keep the host program crash sensors with their entity IDs.

### Removed

- The host program crash sensors (*Program crashes since boot*, *Program crashes (window)*) and the option `crash_window_hours`; they moved to the Crash Guard app, and this app removes its crash entities
- Access to the host journal

## 1.2.1 - 2026-10-07

### Fixed

- Clearing the old crash topics stopped the app in a restart loop (mosquitto_pub refuses an empty message on stdin)

## 1.2.0 - 2026-10-07

### Added

- Up to four NVMe drives (`nvme0` to `nvme3`), one device each; the first keeps its entity IDs
- Entities turn unavailable when the app stops or dies (MQTT availability with a last will)
- Discovery names the app, its version and support URL (origin); the devices link to the app page
- AppArmor profile
- Icon, logo, German translation of the options
- Documentation: example automations, troubleshooting, known limitations, removing the app

### Changed

- Host crash states moved to the topics of the host device; the old retained topics are cleared
- A failing reading is logged once per outage instead of on every interval

### Fixed

- Temperature sensors a drive does not have are no longer created; before, a missing controller sensor stayed unknown
- Unset throttling thresholds are left out of the attributes instead of showing -273 °C

## 1.1.1 - 2026-10-06

### Added

- Tests and CI; the NVMe sysfs path can be overridden for the tests (no change in behaviour)

### Changed

- config.yaml no longer repeats the default boot option

## 1.1.0 - 2026-10-06

### Added

- Host board and NVMe model detected instead of fixed values
- amd64 support
- Documentation

### Changed

- English texts throughout

## 1.0.5 - 2026-10-06

### Added

- First version in this repository

[2.2.0]: https://github.com/n-schilling/ha-app-nvme-monitor/releases/tag/v2.2.0
