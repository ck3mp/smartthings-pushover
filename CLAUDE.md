# CLAUDE.md

Checks: `uv run pytest -q`, `uv run ruff check .`, `uv run mypy smartthings_pushover`.
(`ruff format --check` already fails on existing files; don't add new diffs.)

The NAS it runs on is a Synology. Keep Synology-specific notes in the
README's "On a Synology NAS" section, not in the general ones.

## Formatting an unformatted notification

The user will bring a screenshot or text of a notification that shows a raw
`Details: items: {...}` line. That is the fallback in
`alarms.alarm_fields()` when no `code=XX` could be decoded. The goal is
always: clean `Label: value` fields, never hide errors, keep the raw
fallback for shapes still unknown.

1. **Read the raw shape.** Note each `key=value` in the item, especially
   `code`, `state` (`Created` = raised, `Deleted` = cleared) and
   `triggeredTime` (appliance UTC; convert to `tz` with `alarms._local_time`).
2. **Decide what it is.**
   - A new error code: add it to `ALARM_CODES` in `alarms.py`
     (sentence-case meaning, manual wording). `_CODE_RE` takes up to
     7 characters after an optional `ErrorCode_` prefix.
   - A new item shape or state: add a predicate next to `is_cleared()`
     and a `*_fields()` builder next to `cleared_fields()`. If the item
     has lost its code, recover it from `was.alarms` (the previous
     snapshot), as `cleared_codes()` does.
3. **Wire it in `events.detect()`** under `# ---- alarms`. Errors stay the
   `alarm` kind (high priority, exempt from quiet hours). Anything that is
   not an error gets its own event kind:
   - add it to `EventKind` (and to `DEFAULT_EVENTS` if it should be on
     by default) in `config.py`;
   - give it a separate `AlarmThrottle` in `bridge.py` and include it in
     the `_dispatch` throttle check and the raw-alarm log line;
   - set `dedupe_key` from codes/state only, never `triggeredTime` (it
     changes on every re-check).
4. **Tests.** Paste the captured shape verbatim into `tests/test_alarms.py`
   (fields) and `tests/test_events.py` (event kind, title, fields,
   dedupe key), with the capture date and appliance in the docstring.
   Use a non-UTC `tz` so the time conversion is exercised.
5. **Docs.** Update the event table and default `EVENTS` in `README.md`,
   `.env.example`, and add a CHANGELOG entry under `[Unreleased]`. Add the
   captured shape as a comment beside the regex/predicate that handles it.

Titles are `"{name}: Title Case"` (`Tumble Dryer: Error Cleared`); status
values are Title Case and meanings are sentence case.

Captured so far:
- `code=ErrorCode_DC, state=Created` → `alarm`, Code DC (WW80, 2026-09-10)
- `code=ErrorCode, state=Deleted` → `alarm_cleared`, code from the
  previous alarm (DV80, 2026-10-05)
- `/course/vs/0` options `WashingTimes_N`, `DrumCleanProposal_40`,
  `DrumCleanLog_<ISO>|…` → `maintenance` (Drum Clean Due) when N reaches
  the proposal (WW80, 2026-12-08). The washer also raises
  `code=DrumClean, state=Created` in `/alarms/vs/0`, restamped on
  every read (WW80, 2026-12-17): stripped by `alarms.split_drum_clean()`,
  `maintenance` only if there is no counter. It went straight to `{}` when
  the washer left `Finish`. The DV80's SmartThings heat-exchanger
  reminder is not in its local tree.

## Debugging a missed notification

The user will bring the log and the time a notification appeared in the
SmartThings app. The log is either the daily files from the NAS's
`data/logs/smartthings-pushover-YYYY-MM-DD.log` (28 days kept, local
`TZ`) or a container-log export (often HTML), which only covers the
container since it was last recreated. Every field
the appliance reports locally is logged when it changes, as
`resource changed (<source>): <href> <field>: <old> -> <new>` (except
the countdown fields and power/water readings). Fields are read at
different cadences: operational state every 1-2 s, warm resources every
15 s, everything else (e.g. `/course/vs/0`) only at the 5-minute sweep,
so look up to 5 minutes after the app's time. Power, settings and
programme are also read when the state goes to `Run`, before the start is
announced (source `start`; a `settings not re-read` warning means that
failed). Check the window also has
`sweep complete` lines, no `timeout` / `session error` warnings, and a
`health:` line with `connected=True`. If all that holds and no
`resource changed` line appears, the appliance didn't report it locally
(SmartThings cloud, as with the DV80 heat-exchanger reminder). To see
fields that never changed, raw-dump `/device/0` with the NAS container
stopped (one DTLS client only).

## Versioning and releases

The version lives only in `pyproject.toml` (`version = ...`). The app reads
it at runtime via `importlib.metadata` (`--version`, User-Agent, the test
and startup notifications); never hard-code it anywhere else. Bump it with
`uv version`, which also updates `uv.lock`, so `uv lock --check` stays green.
SemVer: new event kinds or fields → minor; fixes → patch.

`main` is protected: every change goes through a branch and a pull request.

1. `git checkout -b release-X.Y.Z` from an up-to-date `main` (release
   commits can ride on the same branch as the changes they ship).
2. `uv version --bump minor` (or `patch` / `major`, or `uv version X.Y.Z`).
3. `CHANGELOG.md`: rename `## [Unreleased]` to `## [X.Y.Z] - YYYY-MM-DD`,
   add a fresh empty `## [Unreleased]` above it, and update the compare
   links at the bottom (`[Unreleased]` → `vX.Y.Z...HEAD`, new
   `[X.Y.Z]` → `vPREV...vX.Y.Z`).
4. Run the checks, commit as `Release X.Y.Z`, `git push -u origin
   release-X.Y.Z`, then `gh pr create` and `gh pr merge --merge
   --delete-branch`. CI does not run on PRs, so the local checks are the
   gate.
5. `git checkout main && git pull`, then tag the merge commit and push
   only the tag:
   `git tag -a vX.Y.Z -m "Release X.Y.Z" && git push origin vX.Y.Z`.
   CI checks the tag equals `uv version --short` and publishes the image
   as `:X.Y.Z`, `:X.Y` and `:latest`; confirm with `gh run list`.
