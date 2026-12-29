"""Turn consecutive ApplianceState snapshots into notification events.

Pure functions: no I/O, no threads, easy to unit test. The bridge feeds
`detect()` every time the cache changes and forwards whatever comes back
to Pushover (filtered by the configured event set).

Every event is a list of `Label: value` fields. `Event.message` renders
them as plain text for logs; `Event.html()` renders them with bold labels
for Pushover (which accepts a small HTML subset when `html=1` is sent).
"""

from __future__ import annotations

import html as _html
import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from typing import Any

from . import alarms
from .appliance import ApplianceState
from .config import EventKind
from .kinds import spec

Field = tuple[str, str]

# A new finish estimate has to hold this long before it is announced, so a
# stale sweep or someone still pressing buttons does not send a message.
FINISH_SETTLE_S = 60.0
# How long after a start a different programme code still corrects the one
# remembered for the cycle: long enough for several 15 s reads.
COURSE_SETTLE_S = 60.0


def make_fields(*pairs: tuple[str, str | None]) -> tuple[Field, ...]:
    """Drop pairs whose value is None or empty, keep order."""
    return tuple((label, value) for label, value in pairs if value)


@dataclass(frozen=True)
class Event:
    kind: EventKind
    title: str
    fields: tuple[Field, ...]
    priority: int | None = None  # None -> use the default priority
    sound: str | None = None  # None -> use the default sound
    dedupe_key: str | None = None  # alarms: what "the same alarm" means for throttling

    @property
    def message(self) -> str:
        """Plain text, one `Label: value` per line."""
        return "\n".join(f"{label}: {value}" for label, value in self.fields)

    def html(self) -> str:
        """Pushover HTML: bold labels, escaped values, one per line."""
        return "\n".join(
            f"<b>{_html.escape(label)}:</b> {_html.escape(value)}" for label, value in self.fields
        )


@dataclass
class CycleTracker:
    """Mutable bookkeeping that spans a cycle: when it started and what
    course it ran, so the finished message can report the duration.

    `started_at`, `course`, `initial_remaining_s`, `scheduled` and
    `told_finish` are the persisted part (see `to_dict` / `restore`); the rest is static
    configuration for message wording."""

    started_at: float | None = None
    course: str | None = None
    initial_remaining_s: int | None = None
    scheduled: bool = False  # Delay End is armed; the cycle proper hasn't begun
    told_finish: float | None = None  # the finish time the user last heard (epoch)
    finish_off_since: float | None = None  # when the estimate left told_finish
    course_names: Mapping[str, str] = field(default_factory=dict)
    kind: str = "washer"  # picks the phase wording
    finish_change_s: float = 900.0  # how far the estimate may drift unannounced
    forwarded: Collection[str] = ()  # event kinds the user actually receives

    @property
    def active(self) -> bool:
        """We know about a cycle (seen it start, joined it mid-way, or it
        is armed with Delay End). A Pause -> Run with no active cycle is
        a start, not a resume: the WW80 reports Ready -> Pause when Start
        is pressed with the door open."""
        return self.started_at is not None or self.initial_remaining_s is not None or self.scheduled

    def course_label(self, code: str | None) -> str | None:
        if code is None:
            return None
        return self.course_names.get(code.upper(), f"Course {code}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "course": self.course,
            "initial_remaining_s": self.initial_remaining_s,
            "scheduled": self.scheduled,
            "told_finish": self.told_finish,
        }

    def restore(self, data: Mapping[str, Any]) -> None:
        started = data.get("started_at")
        self.started_at = float(started) if isinstance(started, int | float) else None
        course = data.get("course")
        self.course = str(course) if isinstance(course, str) and course else None
        remaining = data.get("initial_remaining_s")
        self.initial_remaining_s = int(remaining) if isinstance(remaining, int | float) else None
        self.scheduled = bool(data.get("scheduled", False))
        told = data.get("told_finish")
        self.told_finish = float(told) if isinstance(told, int | float) else None

    def _reset(self) -> None:
        self.started_at = None
        self.course = None
        self.initial_remaining_s = None
        self.scheduled = False
        self.told_finish = None
        self.finish_off_since = None

    def _begin(self, s: ApplianceState, now: float | None) -> None:
        self.started_at = now
        self.course = s.course
        self.initial_remaining_s = s.remaining_s
        self.scheduled = False
        self.told_finish = None
        self.finish_off_since = None

    def _tell_finish(self, s: ApplianceState, now: float) -> None:
        """The user now knows the current estimate. A cycle that got longer
        also raises `initial_remaining_s`, or a restart would take it for a
        different cycle (see `_baseline`)."""
        self.finish_off_since = None
        if s.remaining_s:
            self.told_finish = now + s.remaining_s
            self.initial_remaining_s = max(self.initial_remaining_s or 0, s.remaining_s)


def fmt_duration(seconds: int | float | None) -> str | None:
    if seconds is None:
        return None
    seconds = max(0, round(seconds))
    h, rest = divmod(seconds, 3600)
    m, _ = divmod(rest, 60)
    if h and m:
        return f"{h}h {m:02d}m"
    if h:
        return f"{h}h"
    if m:
        return f"{m}m"
    return "Under 1m" if seconds else "0m"


def fmt_clock(epoch: float, tz: tzinfo | None = None) -> str:
    """Wall-clock HH:MM (24 h) in `tz`, or the process time zone (the TZ
    environment variable inside the container) when `tz` is None."""
    return datetime.fromtimestamp(epoch, tz).strftime("%H:%M")


def _eta(s: ApplianceState, now: float, tz: tzinfo | None) -> str | None:
    return fmt_clock(now + s.remaining_s, tz) if s.remaining_s else None


def _baseline(cur: ApplianceState, tracker: CycleTracker) -> None:
    """First snapshot after process start. Keep a persisted tracker only
    if it plausibly describes the cycle that is running right now."""
    if not cur.in_cycle:
        tracker._reset()
        return
    same_course = tracker.course is None or cur.course is None or tracker.course == cur.course
    plausible = (
        tracker.started_at is not None
        and same_course
        and (
            tracker.initial_remaining_s is None
            or cur.remaining_s is None
            or cur.remaining_s <= tracker.initial_remaining_s
        )
    )
    if not plausible:
        # Joined mid-cycle with nothing usable: remember what we can so a
        # later finish still gets a reasonable message.
        tracker._reset()
        tracker.course = cur.course
        tracker.initial_remaining_s = cur.remaining_s
        tracker.scheduled = cur.delay_waiting


def detect(
    prev: ApplianceState | None,
    cur: ApplianceState,
    tracker: CycleTracker,
    name: str,
    now: float | None = None,
    outage_s: float | None = None,
    tz: tzinfo | None = None,
) -> list[Event]:
    """Compare two snapshots and return the events that happened between
    them. `prev is None` means this is the first snapshot after process
    start: establish a baseline and emit nothing. `outage_s` is how long
    the bridge was disconnected between the two snapshots, if it was.
    `tz` is the zone for clock times (None = process local time)."""
    now = time.time() if now is None else now
    if prev is None:
        _baseline(cur, tracker)
        return []

    events: list[Event] = []
    was, is_ = prev, cur

    # ---- power ---------------------------------------------------------
    if was.power != is_.power and is_.power is not None and was.power is not None:
        if is_.power == "On":
            events.append(Event("power_on", name, make_fields(("Status", "Powered On"))))
        elif is_.power == "Off":
            events.append(Event("power_off", name, make_fields(("Status", "Powered Off"))))

    # ---- cycle transitions -------------------------------------------
    started_now = False
    if not was.running and is_.running:
        if is_.delay_waiting:
            if not tracker.scheduled:
                tracker._begin(is_, None)
                tracker.scheduled = True
                events.append(Event("cycle_scheduled", name, _scheduled(is_, tracker, now, tz)))
            # else: door closed again during the wait; still just waiting.
        elif was.paused and tracker.active and not tracker.scheduled:
            events.append(Event("cycle_resumed", name, _resumed(is_, tracker, now, tz)))
        else:
            tracker._begin(is_, now)
            started_now = True
            events.append(Event("cycle_started", name, _started(is_, tracker, now, tz)))
    elif was.running and is_.running and tracker.scheduled and not is_.delay_waiting:
        # The Delay End wait is over and the drum has started.
        tracker._begin(is_, now)
        started_now = True
        events.append(Event("cycle_started", name, _started(is_, tracker, now, tz)))
    elif was.running and is_.paused:
        if not tracker.scheduled:  # a pause during the Delay End wait is just the door
            events.append(Event("cycle_paused", name, _paused(is_, tracker)))
    elif was.finished:
        # Already reported. End/Finish -> Ready (door opened, dial turned)
        # just clears the tracker; Finish -> Finish is a no-op.
        if not is_.in_cycle and not is_.finished:
            tracker._reset()
    elif was.in_cycle and is_.finished:
        events.append(Event("cycle_finished", name, _finished(is_, tracker, now)))
        tracker._reset()
    elif was.in_cycle and not is_.in_cycle and not is_.finished:
        # Run/Pause -> Ready without passing through End: user hit
        # cancel, power was cut, or the whole rest of the cycle happened
        # while we were disconnected. Distinguish a completed cycle from
        # a genuine cancel.
        nearly_done = was.remaining_s is not None and was.remaining_s <= 60
        outage_covered = (
            outage_s is not None and was.remaining_s is not None and outage_s >= was.remaining_s
        )
        if was.progress == "Finish" or nearly_done or outage_covered:
            events.append(
                Event(
                    "cycle_finished",
                    name,
                    _finished(is_, tracker, now, while_offline=outage_covered),
                )
            )
        else:
            events.append(Event("cycle_cancelled", name, _cancelled(was, tracker)))
        tracker._reset()

    if not started_now and _course_was_stale(is_, tracker, now):
        tracker.course = is_.course

    # ---- phase (Wash -> Rinse -> Spin) ---------------------------------
    if (
        is_.running
        and was.running
        and not started_now
        and not tracker.scheduled
        and was.progress != is_.progress
        and is_.progress not in (None, "None")
        and not is_.finished
        and not was.finished
    ):
        events.append(Event("phase_changed", name, _phase(is_, tracker, now, tz)))

    # ---- finish estimate -------------------------------------------------
    if started_now or any(
        ev.kind in tracker.forwarded and "Estimated Finish" in dict(ev.fields) for ev in events
    ):
        tracker._tell_finish(is_, now)
    elif _finish_moved(is_, tracker, now):
        events.append(Event("finish_changed", name, _finish_changed(is_, tracker, now, tz)))
        tracker._tell_finish(is_, now)

    # ---- alarms -------------------------------------------------------
    # The washer's Drum Clean reminder is also an alarm item; it is not an
    # error, so take it out first and handle it under maintenance.
    was_errors, was_drum_alarm = alarms.split_drum_clean(was.alarms)
    errors, drum_alarm = alarms.split_drum_clean(is_.alarms)
    if was_errors != errors and errors:
        if not alarms.is_cleared(errors):
            events.append(
                Event(
                    "alarm",
                    f"{name}: Error",
                    alarms.alarm_fields(errors, tz),
                    dedupe_key=alarms.throttle_key(errors),
                )
            )
        elif was_errors or not was_drum_alarm:
            # The firmware reports a clear as a `state=Deleted` item
            # before the resource goes back to `{}`. It can lose its code,
            # so a clear straight after a lone Drum Clean reminder belongs
            # to the reminder: no error was standing, so say nothing.
            codes = alarms.cleared_codes(errors, was_errors)
            events.append(
                Event(
                    "alarm_cleared",
                    f"{name}: Error Cleared",
                    alarms.cleared_fields(errors, was_errors, tz),
                    dedupe_key="cleared:" + ",".join(codes),
                )
            )
        # Back to `{}`: silent. The Deleted item above already said so.

    # ---- maintenance ----------------------------------------------------
    # The wash counter makes the better message (and fires once), so the
    # alarm item only counts on a machine that doesn't report the counter.
    # The counter is read by the sweep, up to 5 minutes after the alarm.
    if _drum_clean_now_due(was, is_) or (
        drum_alarm and not was_drum_alarm and not _has_drum_clean_counter(is_)
    ):
        events.append(
            Event(
                "maintenance",
                f"{name}: Drum Clean Due",
                _drum_clean(is_, tz),
                dedupe_key="drum_clean",
            )
        )

    # ---- misc toggles ---------------------------------------------------
    if (
        was.remote_control is not None
        and is_.remote_control is not None
        and was.remote_control != is_.remote_control
    ):
        state = "Enabled" if is_.remote_control else "Disabled"
        events.append(Event("remote_control", name, make_fields(("Remote Control", state))))
    if (
        was.child_lock is not None
        and is_.child_lock is not None
        and was.child_lock != is_.child_lock
    ):
        state = "On" if is_.child_lock else "Off"
        events.append(Event("child_lock", name, make_fields(("Child Lock", state))))

    return events


def _course_was_stale(s: ApplianceState, t: CycleTracker, now: float) -> bool:
    """The programme remembered at the start was read before the dial was
    turned. The bridge re-reads it before announcing a start, so this only
    matters when that read failed. It is limited to the first minute with
    the power on because the WW80 goes back to Eco 40-60 at power-off, and
    that can arrive before the state leaves `Run`."""
    return (
        t.started_at is not None
        and now - t.started_at <= COURSE_SETTLE_S
        and s.in_cycle
        and s.power != "Off"
        and s.course is not None
        and s.course != t.course
    )


def _finish_moved(s: ApplianceState, t: CycleTracker, now: float) -> bool:
    """The estimate has been at least `finish_change_s` away from the one
    the user last heard for `FINISH_SETTLE_S`. Captured on the WW80 on
    2026-12-17: 16 min into a Cotton wash the remaining time went from
    about 1h 11m to 3h 04m in one step. Ordinary drift is a few minutes."""
    if not s.running or s.finished or t.scheduled or not s.remaining_s:
        t.finish_off_since = None
        return False
    finish = now + s.remaining_s
    if t.told_finish is None:  # joined mid-cycle: nothing to compare with yet
        t.told_finish = finish
        return False
    if abs(finish - t.told_finish) < t.finish_change_s:
        t.finish_off_since = None
        return False
    if t.finish_off_since is None:
        t.finish_off_since = now
    return now - t.finish_off_since >= FINISH_SETTLE_S


def _has_drum_clean_counter(s: ApplianceState) -> bool:
    return s.washes_since_drum_clean is not None and bool(s.drum_clean_due_at)


def _drum_clean_now_due(was: ApplianceState, is_: ApplianceState) -> bool:
    """The washer's count of washes since its last Drum Clean has just
    reached the count at which it proposes one. True once, on the
    crossing; the count resets after a Drum Clean."""
    due = is_.drum_clean_due_at
    before, after = was.washes_since_drum_clean, is_.washes_since_drum_clean
    if due is None or due <= 0 or before is None or after is None:
        return False
    return before < due <= after


# ---------------------------------------------------------------------------
# field builders
# ---------------------------------------------------------------------------
def _local_date(stamp: str | None, tz: tzinfo | None) -> str | None:
    """'2026-09-24T18:33:21' (appliance clock, UTC) -> '24 Sep 2026' in `tz`."""
    if not stamp:
        return None
    try:
        when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return None
    local = when.astimezone(tz)
    return f"{local.day} {local:%b %Y}"


def _drum_clean(s: ApplianceState, tz: tzinfo | None) -> tuple[Field, ...]:
    washes = s.washes_since_drum_clean
    return make_fields(
        ("Status", "Drum Clean Due"),
        ("Washes Since Last Clean", None if washes is None else str(washes)),
        ("Last Drum Clean", _local_date(s.last_drum_clean, tz)),
        ("Action", "Run the Drum Clean programme with the drum empty and no detergent"),
    )


def _phase_label(s: ApplianceState, t: CycleTracker) -> str | None:
    if s.progress in (None, "None"):
        return None
    return spec(t.kind).phase_labels.get(s.progress or "", s.progress)


def _settings(s: ApplianceState) -> list[tuple[str, str | None]]:
    def opt(v: str | None) -> str | None:
        return None if v in (None, "None") else v

    temp = opt(s.water_temp)
    spin = opt(s.spin)
    return [
        ("Temperature", f"{temp}°" if temp and temp.isdigit() else temp),
        ("Spin", f"{spin} rpm" if spin and spin.isdigit() else spin),
        ("Rinses", s.rinse if s.rinse and s.rinse.isdigit() else None),
        ("Dry Level", opt(s.dry_level)),
        ("Dry Time", fmt_duration(s.dry_time_s) if s.dry_time_s else None),
    ]


def _started(
    s: ApplianceState, t: CycleTracker, now: float, tz: tzinfo | None
) -> tuple[Field, ...]:
    return make_fields(
        ("Status", "Started"),
        ("Programme", t.course_label(s.course)),
        *_settings(s),
        ("Time Remaining", fmt_duration(s.remaining_s) if s.remaining_s else None),
        ("Estimated Finish", _eta(s, now, tz)),
    )


def _scheduled(
    s: ApplianceState, t: CycleTracker, now: float, tz: tzinfo | None
) -> tuple[Field, ...]:
    # The WW80 reports remainingTime == delayEndTime while waiting, so the
    # cycle length (and hence the start time) is not knowable.
    return make_fields(
        ("Status", "Delayed Start Armed"),
        ("Programme", t.course_label(s.course)),
        *_settings(s),
        ("Finishes In", fmt_duration(s.delay_end_s) if s.delay_end_s else None),
        ("Estimated Finish", fmt_clock(now + s.delay_end_s, tz) if s.delay_end_s else None),
    )


def _resumed(
    s: ApplianceState, t: CycleTracker, now: float, tz: tzinfo | None
) -> tuple[Field, ...]:
    return make_fields(
        ("Status", "Resumed"),
        ("Phase", _phase_label(s, t)),
        ("Time Remaining", fmt_duration(s.remaining_s) if s.remaining_s else None),
        ("Estimated Finish", _eta(s, now, tz)),
    )


def _finish_changed(
    s: ApplianceState, t: CycleTracker, now: float, tz: tzinfo | None
) -> tuple[Field, ...]:
    change = was = None
    if t.told_finish is not None and s.remaining_s:
        # Whole clock minutes, so the change matches the two times shown.
        minutes = int((now + s.remaining_s) // 60) - int(t.told_finish // 60)
        change = f"{fmt_duration(abs(minutes) * 60)} {'Later' if minutes > 0 else 'Earlier'}"
        was = fmt_clock(t.told_finish, tz)
    return make_fields(
        ("Status", "Finish Time Changed"),
        ("Change", change),
        ("Time Remaining", fmt_duration(s.remaining_s) if s.remaining_s else None),
        ("Estimated Finish", _eta(s, now, tz)),
        ("Previous Estimate", was),
    )


def _paused(s: ApplianceState, t: CycleTracker) -> tuple[Field, ...]:
    return make_fields(
        ("Status", "Paused"),
        ("Phase", _phase_label(s, t)),
        ("Time Remaining", fmt_duration(s.remaining_s) if s.remaining_s else None),
    )


def _finished(
    s: ApplianceState, t: CycleTracker, now: float, *, while_offline: bool = False
) -> tuple[Field, ...]:
    duration = length = note = None
    if while_offline:
        note = "Finished while the bridge was disconnected"
    elif t.started_at is not None:
        duration = fmt_duration(now - t.started_at)
    elif t.initial_remaining_s:
        length = f"About {fmt_duration(t.initial_remaining_s)}"
    return make_fields(
        ("Status", "Complete"),
        ("Programme", t.course_label(t.course or s.course)),
        ("Duration", duration),
        ("Cycle Length", length),
        ("Note", note),
    )


def _cancelled(was: ApplianceState, t: CycleTracker) -> tuple[Field, ...]:
    return make_fields(
        ("Status", "Delayed Start Cancelled" if t.scheduled else "Cancelled"),
        ("Programme", t.course_label(t.course or was.course)),
        ("Phase", None if t.scheduled else _phase_label(was, t)),
        (
            "Time Remaining",
            fmt_duration(was.remaining_s) if was.remaining_s and not t.scheduled else None,
        ),
    )


def _phase(
    s: ApplianceState, t: CycleTracker, now: float, tz: tzinfo | None
) -> tuple[Field, ...]:
    return make_fields(
        ("Status", _phase_label(s, t)),
        ("Time Remaining", fmt_duration(s.remaining_s) if s.remaining_s else None),
        ("Estimated Finish", _eta(s, now, tz)),
        ("Percentage Complete", f"{s.progress_pct}%" if s.progress_pct is not None else None),
    )
