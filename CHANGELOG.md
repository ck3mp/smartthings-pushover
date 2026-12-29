# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.3.1] - 2026-12-29

### Fixed

- A wash started soon after switching on could be announced as Eco 40-60,
  with Eco's spin and rinses, whatever was chosen, and `Powered On` could
  arrive after `Started`. The washer goes back to Eco 40-60 when it is
  switched off, and while it isn't pushing changes the bridge read power,
  settings and programme only every 15 s, but the state every 2 s. They
  are now read again before `cycle_started` or `cycle_scheduled` is sent,
  which adds about a second. Applies to the dryer too.
- The finished message repeated the wrong programme, and restarting the
  bridge during such a cycle lost its `Duration`. If the programme can't be
  read at the start, the right one is now picked up within the first minute.
- A push that carries only the fields that changed no longer wipes the
  others until the next read, so `Temperature` or `Spin` can't go missing
  from a message that way. Needs `smartthings-local` 0.1.19 or later.

## [1.3.0] - 2026-12-17

### Added

- `finish_changed` event (on by default): `Finish Time Changed` when the
  estimated finish has moved by 15 minutes or more, either way, from the
  last one you were sent, with the `Change`, `Time Remaining`, the new
  `Estimated Finish` and the `Previous Estimate`. The move has to hold for
  a minute, and nothing is sent if another message has already given the
  new time. `FINISH_CHANGE_S` sets the threshold. If you list your own
  `EVENTS`, add `finish_changed` to it.

### Fixed

- Restarting the bridge after a cycle had got longer than its first
  estimate lost the start time, so the finished message had no `Duration`.

## [1.2.1] - 2026-12-17

### Added

- An "On a Synology NAS" section in the README: where the deployment
  lives, the account in `user:`, and the data folder's permissions. A
  folder made over SMB isn't writable by the container; the fix is to
  give `data/` to your account in Linux mode
  (`chown -R 1026:100 data && chmod -R u+rwX data`), which drops the
  Synology access list. Synology notes are kept out of the general
  sections.

### Changed

- `docker-compose.yml` runs the bridge as your NAS account
  (`user: "1026:100"`, the first account on a Synology NAS), as the
  working NAS deployment already does. The README no longer says to
  `chown` `data/` to uid 1000: make the folders as your own account and
  set `user:` to the uid and gid that `id` prints.

### Fixed

- The washer's Drum Clean reminder no longer arrives as three high-priority
  `Error` messages with a raw `Details` line before the `Drum Clean Due`
  one. The WW80 also raises it as an alarm (`code=DrumClean`) with a
  new timestamp on every read, which got past the repeat limit. It is now
  treated as maintenance: you get the one `Drum Clean Due` message. A
  washer that doesn't report its wash count gets that message from the
  alarm instead. Real errors raised at the same time still come through.
- The Drum Clean programme's phase reads `Cleaning Drum` instead of the raw
  `Drumcleaning`.
- A local `docker build` after a code change could ship the old code. uv
  caches the project's own wheel by `pyproject.toml`, so with that file
  unchanged the build reused the previous wheel from its cache mount. The
  Dockerfile now reinstalls the project on every build
  (`--reinstall-package smartthings-pushover`). Images built by CI start
  with an empty cache, so the published images weren't affected.

## [1.2.0] - 2026-12-08

### Added

- `maintenance` event (on by default): `Drum Clean Due` when the washer's
  count of washes since its last Drum Clean reaches the count at which it
  proposes one (40 on the WW80), with `Washes Since Last Clean`, the
  `Last Drum Clean` date and an `Action`. Read from the `WashingTimes`,
  `DrumCleanProposal` and `DrumCleanLog` options of `/course/vs/0`.
  Normal priority, rate-limited separately from errors.
- The log is also written to one file per day,
  `smartthings-pushover-YYYY-MM-DD.log`, in `LOG_DIR` (default
  `STATE_DIR/logs`, so `/data/logs` in the image), and survives the
  container being recreated. Files older than `LOG_RETENTION_DAYS`
  (default 28) are deleted at start-up and at midnight.
- Every field change the appliance reports is logged at INFO as
  `resource changed (<source>): <resource> <field>: <old> -> <new>`.
  Lists show only the entries that left (`-`) and arrived (`+`). The
  per-minute countdown fields (`remainingTime`, `progressPercentage`,
  `delayEndTime`) and the power and water readings are left out.

## [1.1.0] - 2026-10-14

### Added

- The startup notification includes the bridge `Version`.
- CI fails a `v*` tag that doesn't match the `pyproject.toml` version.
- `alarm_cleared` event (on by default): when an error is cleared on the
  appliance, a normal-priority `Error Cleared` notification with the
  cleared `Code`, `Meaning` and `Cleared` time. Previously the firmware's
  `state=Deleted` report went out as an `alarm` with raw Details.

## [1.0.1] - 2026-09-10

### Changed

- Notifications are now factual `Label: value` fields with bold labels
  (Pushover HTML), for example `Status: Spinning`, `Time Remaining: 14m`,
  `Percentage Complete: 31%`. Settings are separate fields (Temperature,
  Spin, Rinses, Dry Level, Dry Time). No prose, no emojis.
- Status values are Title Case (`Powered On`, `Delayed Start Armed`) and
  alarm meanings are sentence case, as written in the code table.
- Alarm notifications carry `Code`, `Meaning` and `Raised`; the raw fields
  are appended only when the code is unknown. `Raised` is converted from
  the appliance's UTC stamp to the configured `TZ`.
- The unknown-phase fallback shows the appliance's raw progress value.

### Added

- `Estimated Finish` (`HH:MM`, 24-hour, in `TZ`) under `Time Remaining` on
  Started, Resumed, phase-change and Delayed Start Armed messages.
- `--env-file PATH` on the CLI, reading the file with Docker's
  `--env-file` rules so course names with spaces and apostrophes work.
- This changelog.

### Fixed

- A fresh start while a cycle was already running could send `Started`
  (and re-send a standing alarm) if OBSERVE registration replies arrived
  before the initial tree read, or out of order. Evaluation is now held
  from the first subscription until the seed has the whole tree.
- Heartbeat write failures are logged once instead of silently failing the
  container health check.
- A shutdown that cancels a DTLS handshake no longer counts as a session
  error in the health line.
- `--dump` no longer logs a misleading `notify startup` line and never
  touches the persisted cycle state.

## [1.0.0] - 2026-09-10

First public release.

### Added

- One DTLS/CoAP session per appliance (washer and dryer) with tiered
  polling, keepalive and OBSERVE refresh, rebuilt on reconnect with
  jittered backoff; a stop request cancels a handshake in progress.
- Event detection for cycle start, phases, pause, resume, finish, cancel,
  Delay End (armed, started, cancelled), power, remote control, child lock,
  alarms, offline and online, with per-event selection via `EVENTS`.
- Cycle tracker persisted in `STATE_DIR` so the duration survives a restart.
- Quiet hours (`QUIET_HOURS`, `QUIET_PRIORITY`) and per-event
  `EVENT_PRIORITIES`; alarm rate limiting (`ALARM_REPEAT_S`).
- Pushover client with retries, monthly-quota (429) handling, and
  `PUSHOVER_TOKEN_FILE` / `PUSHOVER_USER_FILE` for Docker secrets.
- Table-driven appliance kinds (`kinds.py`); course-name mapping with
  `--dump` to list the codes an appliance advertises.
- Two-stage, digest-pinned Docker image running as an unprivileged user
  with a `HEALTHCHECK`; multi-arch publish to GHCR; SHA-pinned CI with
  lockfile check, ruff, mypy and pytest; Dependabot for uv, actions and
  docker.
- Verified live against a WW80CGC04DAEEU washer and a DV80CGC0B0AEEU
  dryer, including a real door-open alarm and Delay End.

[Unreleased]: https://github.com/ck3mp/smartthings-pushover/compare/v1.3.1...HEAD
[1.3.1]: https://github.com/ck3mp/smartthings-pushover/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/ck3mp/smartthings-pushover/compare/v1.2.1...v1.3.0
[1.2.1]: https://github.com/ck3mp/smartthings-pushover/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/ck3mp/smartthings-pushover/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/ck3mp/smartthings-pushover/compare/v1.0.1...v1.1.0
[1.0.1]: https://github.com/ck3mp/smartthings-pushover/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/ck3mp/smartthings-pushover/releases/tag/v1.0.0
