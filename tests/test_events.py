from datetime import UTC, timedelta, timezone

from smartthings_pushover.appliance import ApplianceState
from smartthings_pushover.events import (
    CycleTracker,
    Event,
    detect,
    fmt_clock,
    fmt_duration,
    make_fields,
)

NAME = "Washer"


def st(**kw):
    base = dict(
        power="On",
        machine_state="Ready",
        progress="None",
        remaining_s=9360,
        delay_end_s=0,
        course="1C",
        water_temp="40",
        spin="1400",
        rinse="2",
        remote_control=False,
        child_lock=False,
        alarms=(),
    )
    base.update(kw)
    return ApplianceState(**base)


def kinds(events):
    return [e.kind for e in events]


def f(ev):
    """Fields as a dict for terse assertions."""
    return dict(ev.fields)


# ---- rendering ---------------------------------------------------------------
def test_fields_drop_empty_values_and_render():
    ev = Event("phase_changed", "W", make_fields(("Status", "Spinning"), ("Phase", None),
                                          ("Time Remaining", ""), ("Percentage Complete", "31%")))
    assert ev.fields == (("Status", "Spinning"), ("Percentage Complete", "31%"))
    assert ev.message == "Status: Spinning\nPercentage Complete: 31%"
    assert ev.html() == "<b>Status:</b> Spinning\n<b>Percentage Complete:</b> 31%"


def test_html_escapes_values():
    ev = Event("alarm", "W", make_fields(("Programme", "Wool <Delicates> & Silk")))
    assert ev.html() == "<b>Programme:</b> Wool &lt;Delicates&gt; &amp; Silk"


# ---- baseline ----------------------------------------------------------------
def test_first_snapshot_is_baseline_only():
    t = CycleTracker()
    assert detect(None, st(machine_state="Run", progress="Wash"), t, NAME) == []
    # joined mid-cycle: remembers the course for the eventual finish
    assert t.course == "1C"
    assert t.started_at is None


def test_baseline_from_partial_tree_then_full_tree_is_still_silent():
    t = CycleTracker()
    assert detect(None, ApplianceState(), t, NAME) == []
    assert t.course is None


def test_baseline_clears_stale_persisted_tracker_when_idle():
    t = CycleTracker(started_at=100.0, course="1C", initial_remaining_s=5000)
    detect(None, st(), t, NAME)
    assert t.started_at is None and t.course is None


def test_baseline_keeps_plausible_persisted_tracker():
    t = CycleTracker(started_at=100.0, course="1C", initial_remaining_s=5000)
    detect(None, st(machine_state="Run", progress="Rinse", remaining_s=1200), t, NAME)
    assert t.started_at == 100.0
    evs = detect(
        st(machine_state="Run", progress="Rinse", remaining_s=1200),
        st(machine_state="End", progress="Finish", remaining_s=0),
        t, NAME, now=4600.0,
    )
    assert f(evs[0])["Duration"] == "1h 15m"


def test_baseline_rejects_persisted_tracker_for_a_different_cycle():
    t = CycleTracker(started_at=100.0, course="1B", initial_remaining_s=5000)
    detect(None, st(machine_state="Run", progress="Wash", remaining_s=9000), t, NAME)
    assert t.started_at is None and t.course == "1C"
    t = CycleTracker(started_at=100.0, course="1C", initial_remaining_s=5000)
    detect(None, st(machine_state="Run", progress="Wash", remaining_s=9000), t, NAME)
    assert t.started_at is None


def test_no_change_no_events():
    t = CycleTracker()
    assert detect(st(), st(), t, NAME) == []


# ---- cycle -------------------------------------------------------------------
def test_cycle_started_fields():
    t = CycleTracker(course_names={"1C": "Eco 40-60"})
    evs = detect(
        st(),
        st(machine_state="Run", progress="Weightsensing", remaining_s=4200),
        t, NAME, now=1000.0, tz=UTC,
    )
    assert kinds(evs) == ["cycle_started"]
    assert evs[0].fields == (
        ("Status", "Started"),
        ("Programme", "Eco 40-60"),
        ("Temperature", "40°"),
        ("Spin", "1400 rpm"),
        ("Rinses", "2"),
        ("Time Remaining", "1h 10m"),
        ("Estimated Finish", "01:26"),
    )
    assert evs[0].message == (
        "Status: Started\nProgramme: Eco 40-60\nTemperature: 40°\nSpin: 1400 rpm\n"
        "Rinses: 2\nTime Remaining: 1h 10m\nEstimated Finish: 01:26"
    )
    assert t.started_at == 1000.0


def _started_with_a_stale_course():
    """WW80, 2026-12-29: `Run` was read before power and programme."""
    t = CycleTracker(course_names={"1C": "Eco 40-60", "06": "Bedding"})
    run = st(power="Off", machine_state="Run", remaining_s=6000)
    assert kinds(detect(st(power="Off"), run, t, NAME, now=0.0)) == ["cycle_started"]
    return t, run


def test_stale_course_is_corrected_in_the_first_minute():
    t, run = _started_with_a_stale_course()
    on = st(machine_state="Run", remaining_s=6000)
    bedding = st(machine_state="Run", remaining_s=6000, course="06", spin="800", rinse="3")
    assert kinds(detect(run, on, t, NAME, now=4.0)) == ["power_on"]
    assert detect(on, bedding, t, NAME, now=5.0) == []
    done = st(machine_state="Run", progress="Finish", course="06", remaining_s=60)
    evs = detect(bedding, done, t, NAME, now=6000.0)
    assert f(evs[0])["Programme"] == "Bedding" and f(evs[0])["Duration"] == "1h 40m"


def test_course_reset_at_power_off_does_not_rename_the_cycle():
    """The WW80 goes back to 1C when switched off, before leaving `Run`
    (pushes on 2026-12-17: power Off, then course, then state)."""
    for off_at in (30.0, 1800.0):
        t = CycleTracker(course_names={"1C": "Eco 40-60", "06": "Bedding"})
        run = st(machine_state="Run", progress="Wash", course="06", remaining_s=5000)
        detect(st(course="06"), run, t, NAME, now=0.0)
        off = st(power="Off", machine_state="Run", progress="Wash", course="06", remaining_s=5000)
        reset = st(power="Off", machine_state="Run", progress="Wash", remaining_s=5000)
        assert kinds(detect(run, off, t, NAME, now=off_at)) == ["power_off"]
        assert detect(off, reset, t, NAME, now=off_at) == []
        evs = detect(reset, st(power="Off"), t, NAME, now=off_at)
        assert kinds(evs) == ["cycle_cancelled"] and f(evs[0])["Programme"] == "Bedding"


def test_course_is_not_corrected_after_the_first_minute():
    t, run = _started_with_a_stale_course()
    later = st(machine_state="Run", remaining_s=5900, course="06")
    detect(run, later, t, NAME, now=61.0)
    assert t.course == "1C"


def test_unknown_course_shows_code():
    t = CycleTracker()
    evs = detect(st(), st(machine_state="Run"), t, NAME)
    assert f(evs[0])["Programme"] == "Course 1C"


def test_none_settings_are_omitted():
    t = CycleTracker()
    evs = detect(st(), st(machine_state="Run", water_temp="None", spin="None", rinse="1"), t, NAME)
    assert "Temperature" not in f(evs[0]) and "Spin" not in f(evs[0])
    assert f(evs[0])["Rinses"] == "1"


def test_pause_resume():
    t = CycleTracker()
    detect(st(), st(machine_state="Run", progress="Wash"), t, NAME)
    evs = detect(
        st(machine_state="Run", progress="Wash"),
        st(machine_state="Pause", progress="Wash", remaining_s=1800), t, NAME,
    )
    assert kinds(evs) == ["cycle_paused"]
    assert evs[0].fields == (("Status", "Paused"), ("Phase", "Washing"), ("Time Remaining", "30m"))
    evs = detect(
        st(machine_state="Pause", progress="Wash"),
        st(machine_state="Run", progress="Wash"), t, NAME,
    )
    assert kinds(evs) == ["cycle_resumed"]
    assert f(evs[0])["Status"] == "Resumed" and f(evs[0])["Phase"] == "Washing"
    assert "Estimated Finish" in f(evs[0])
    assert t.started_at is not None


def test_finished_via_end_state_reports_duration():
    t = CycleTracker(course_names={"1C": "Eco 40-60"})
    detect(st(), st(machine_state="Run", progress="Wash"), t, NAME, now=0.0)
    evs = detect(
        st(machine_state="Run", progress="Spin", remaining_s=60),
        st(machine_state="End", progress="Finish", remaining_s=0),
        t, NAME, now=4500.0,
    )
    assert kinds(evs) == ["cycle_finished"]
    assert evs[0].fields == (
        ("Status", "Complete"), ("Programme", "Eco 40-60"), ("Duration", "1h 15m"))
    assert t.started_at is None


def test_finished_via_progress_finish_while_state_still_run():
    t = CycleTracker()
    detect(st(), st(machine_state="Run", progress="Wash"), t, NAME, now=0.0)
    evs = detect(
        st(machine_state="Run", progress="Spin"),
        st(machine_state="Run", progress="Finish"), t, NAME, now=100.0,
    )
    assert kinds(evs) == ["cycle_finished"]
    evs = detect(
        st(machine_state="Run", progress="Finish", remaining_s=10),
        st(machine_state="Run", progress="Finish", remaining_s=0), t, NAME,
    )
    assert evs == []
    evs = detect(
        st(machine_state="Run", progress="Finish"),
        st(machine_state="Ready", progress="None"), t, NAME,
    )
    assert evs == []
    evs = detect(
        st(machine_state="End", progress="Finish"),
        st(machine_state="Ready", progress="None"), t, NAME,
    )
    assert evs == []
    evs = detect(
        st(machine_state="End", progress="Finish"),
        st(machine_state="Run", progress="Weightsensing"), t, NAME,
    )
    assert kinds(evs) == ["cycle_started"]


def test_run_to_ready_is_cancel_unless_nearly_done():
    t = CycleTracker()
    detect(st(), st(machine_state="Run", progress="Wash"), t, NAME, now=0.0)
    evs = detect(
        st(machine_state="Run", progress="Rinse", remaining_s=1500),
        st(machine_state="Ready", progress="None"), t, NAME, now=10.0,
    )
    assert kinds(evs) == ["cycle_cancelled"]
    assert evs[0].fields == (
        ("Status", "Cancelled"), ("Programme", "Course 1C"),
        ("Phase", "Rinsing"), ("Time Remaining", "25m"))

    t = CycleTracker()
    detect(st(), st(machine_state="Run", progress="Wash"), t, NAME, now=0.0)
    evs = detect(
        st(machine_state="Run", progress="Spin", remaining_s=30),
        st(machine_state="Ready", progress="None"), t, NAME, now=10.0,
    )
    assert kinds(evs) == ["cycle_finished"]


def test_run_to_ready_after_outage_longer_than_remaining_is_finished():
    t = CycleTracker(course_names={"1C": "Eco 40-60"})
    detect(st(), st(machine_state="Run", progress="Wash"), t, NAME, now=0.0)
    was = st(machine_state="Run", progress="Rinse", remaining_s=1500)
    evs = detect(was, st(), t, NAME, now=2000.0, outage_s=1800.0)
    assert kinds(evs) == ["cycle_finished"]
    assert evs[0].fields == (
        ("Status", "Complete"), ("Programme", "Eco 40-60"),
        ("Note", "Finished while the bridge was disconnected"))
    t = CycleTracker()
    detect(st(), st(machine_state="Run", progress="Wash"), t, NAME, now=0.0)
    evs = detect(was, st(), t, NAME, now=100.0, outage_s=60.0)
    assert kinds(evs) == ["cycle_cancelled"]


def test_finish_after_reconnect_without_seen_start():
    """Bridge was down when the cycle started; first snapshot is mid-cycle."""
    t = CycleTracker()
    detect(None, st(machine_state="Run", progress="Wash", remaining_s=3600), t, NAME)
    evs = detect(
        st(machine_state="Run", progress="Wash", remaining_s=3600),
        st(machine_state="End", progress="Finish", remaining_s=0), t, NAME,
    )
    assert kinds(evs) == ["cycle_finished"]
    assert f(evs[0])["Cycle Length"] == "About 1h"
    assert "Duration" not in f(evs[0])


def test_phase_changes_only_while_running():
    t = CycleTracker()
    evs = detect(
        st(machine_state="Run", progress="Wash"),
        st(machine_state="Run", progress="Spin", remaining_s=840, progress_pct=31), t, NAME,
        now=0.0, tz=UTC,
    )
    assert kinds(evs) == ["phase_changed"]
    assert evs[0].message == (
        "Status: Spinning\nTime Remaining: 14m\nEstimated Finish: 00:14\nPercentage Complete: 31%"
    )
    evs = detect(st(), st(machine_state="Run", progress="Wash"), t, NAME)
    assert kinds(evs) == ["cycle_started"]


def test_drum_clean_phase_label():
    """Progress value captured from the WW80 on 2026-12-17."""
    evs = detect(st(machine_state="Run", progress="None"),
                 st(machine_state="Run", progress="Drumcleaning"), CycleTracker(), NAME)
    assert f(evs[0])["Status"] == "Cleaning Drum"


def test_unknown_phase_uses_raw_value():
    t = CycleTracker()
    evs = detect(st(machine_state="Run", progress="Wash"),
                 st(machine_state="Run", progress="Steam", remaining_s=600), t, NAME)
    assert f(evs[0])["Status"] == "Steam"


# ---- finish estimate -----------------------------------------------------------
class Cycle:
    """Feeds snapshots to detect() as (minutes since start, minutes left)."""

    def __init__(self, left=87, **tracker):
        self.t = CycleTracker(**tracker)
        self.prev = st()
        self.at(0, left)

    def at(self, minute, left, **kw):
        state = {"machine_state": "Run", "progress": "Wash", **kw}
        cur = st(remaining_s=None if left is None else left * 60, **state)
        evs = detect(self.prev, cur, self.t, NAME, now=minute * 60.0, tz=UTC)
        self.prev = cur
        return evs


def test_finish_jump_is_announced_once_after_settling():
    """WW80 Cotton wash, 2026-12-17: 1h 27m at the start, then 16 min in
    the remaining time went from 1h 11m to 3h 04m."""
    c = Cycle(87)
    assert c.at(15, 72) == []
    assert c.at(16, 184) == []  # not yet: it has to hold
    evs = c.at(17, 183)
    assert kinds(evs) == ["finish_changed"]
    assert evs[0].title == NAME
    assert evs[0].fields == (
        ("Status", "Finish Time Changed"), ("Change", "1h 53m Later"),
        ("Time Remaining", "3h 03m"), ("Estimated Finish", "03:20"),
        ("Previous Estimate", "01:27"))
    assert c.at(18, 182) == [] and c.at(60, 140) == []


def test_finish_earlier():
    c = Cycle(143)
    c.at(40, 79)
    evs = c.at(41, 78)
    assert f(evs[0])["Change"] == "24m Earlier"


def test_finish_drift_and_glitches_are_silent():
    c = Cycle(87)
    assert c.at(10, 80) == []  # 3 min of drift
    assert c.at(11, 184) == []  # a stale or half-updated reading...
    assert c.at(11.2, 76) == []  # ...put right
    assert c.at(12, 184) == []  # the settling time starts again
    assert c.at(12.5, 75) == []
    assert c.at(13, None) == []
    # Small steps add up against the estimate the user was given.
    c.at(20, 81)
    assert c.at(21, 80) == []  # 14 min out
    c.at(22, 80)
    assert kinds(c.at(23, 79)) == ["finish_changed"]


def test_finish_change_threshold_is_configurable():
    c = Cycle(87, finish_change_s=300)
    c.at(10, 83)
    assert kinds(c.at(11, 82)) == ["finish_changed"]


def test_finish_already_given_by_another_message():
    # phase_changed reaches the user and carries the new time: no repeat.
    c = Cycle(87, forwarded={"phase_changed"})
    c.at(16, 184)
    assert kinds(c.at(16.5, 183, progress="Rinse")) == ["phase_changed"]
    assert c.at(18, 182, progress="Rinse") == []
    # Not forwarded: the user has not heard, so say it.
    c = Cycle(87)
    c.at(16, 184)
    assert kinds(c.at(16.5, 183, progress="Rinse")) == ["phase_changed"]
    assert kinds(c.at(18, 182, progress="Rinse")) == ["finish_changed"]


def test_finish_change_around_pause_end_and_delay():
    c = Cycle(87)
    assert kinds(c.at(10, 77, machine_state="Pause")) == ["cycle_paused"]
    assert c.at(40, 76, machine_state="Pause") == []  # no estimate while paused
    assert kinds(c.at(41, 77)) == ["cycle_resumed"]
    assert kinds(c.at(42, 76)) == ["finish_changed"]
    # `Finish` can stand for a long time at 1 minute left.
    assert kinds(c.at(118, 1, progress="Finish")) == ["cycle_finished"]
    assert c.at(150, 1, progress="Finish") == []
    assert c.t.told_finish is None
    # Waiting on Delay End.
    t = CycleTracker()
    wait = st(machine_state="Run", progress="None", remaining_s=14400, delay_end_s=14400)
    assert kinds(detect(st(), wait, t, NAME, now=0.0)) == ["cycle_scheduled"]
    for now in (3000.0, 3100.0):
        again = st(machine_state="Run", progress="None", remaining_s=14400, delay_end_s=14400,
                   energy_wh=int(now))
        assert detect(wait, again, t, NAME, now=now) == []


def test_finish_change_survives_a_restart():
    c = Cycle(87)
    c.at(16, 184)
    c.at(17, 183)
    t = CycleTracker()
    t.restore(c.t.to_dict())
    # Longer than the first estimate, but still the same cycle.
    assert detect(None, st(machine_state="Run", progress="Wash", remaining_s=180 * 60),
                  t, NAME, now=20 * 60.0) == []
    assert t.started_at == 0.0
    assert t.told_finish == c.t.told_finish


def test_finish_joined_mid_cycle_uses_the_first_estimate_seen():
    t = CycleTracker()
    states = [st(machine_state="Run", progress="Wash", remaining_s=m * 60) for m in (60, 59, 90, 89)]
    assert detect(None, states[0], t, NAME, now=0.0) == []
    assert detect(states[0], states[1], t, NAME, now=60.0) == []
    assert detect(states[1], states[2], t, NAME, now=120.0) == []
    assert kinds(detect(states[2], states[3], t, NAME, now=180.0)) == ["finish_changed"]


# ---- alarms ------------------------------------------------------------------
def test_alarm_raised_then_cleared():
    t = CycleTracker()
    alarm = (("items", "{code=4C, alarmType=Water}"),)
    evs = detect(st(), st(alarms=alarm), t, NAME)
    assert kinds(evs) == ["alarm"]
    assert evs[0].title == "Washer: Error"
    assert evs[0].fields == (
        ("Status", "Error"), ("Code", "4C"),
        ("Meaning", "Water supply problem: check the tap and inlet hose"))
    assert evs[0].dedupe_key == "4C"
    assert detect(st(alarms=alarm), st(), t, NAME) == []


def test_alarm_real_door_open_shape():
    """Verbatim flattened shape captured from the WW80 on 2026-09-10."""
    t = CycleTracker()
    alarm = (("items", "{id=0, description=Alarm, alarmType=Device, code=ErrorCode_DC, "
                       "triggeredTime=2026-09-10T12:40:48, state=Created}"),)
    evs = detect(st(), st(alarms=alarm), t, NAME, tz=timezone(timedelta(hours=1)))
    assert evs[0].fields == (
        ("Status", "Error"), ("Code", "DC"), ("Meaning", "Door open or not latched"),
        ("Raised", "13:40"))
    assert evs[0].dedupe_key == "DC"


def test_alarm_real_cleared_shape():
    """Door alarm raised, then cleared at the panel (DV80, 2026-10-05)."""
    t = CycleTracker()
    raised = (("items", "{id=0, description=Alarm, alarmType=Device, code=ErrorCode_DC, "
                        "triggeredTime=2026-10-05T14:21:30, state=Created}"),)
    cleared = (("items", "{id=0, description=Alarm, alarmType=Device, code=ErrorCode, "
                         "triggeredTime=2026-10-05T14:22:09, state=Deleted}"),)
    evs = detect(st(alarms=raised), st(alarms=cleared), t, NAME, tz=timezone(timedelta(hours=1)))
    assert kinds(evs) == ["alarm_cleared"]
    assert evs[0].title == "Washer: Error Cleared"
    assert evs[0].fields == (
        ("Status", "Cleared"), ("Code", "DC"), ("Meaning", "Door open or not latched"),
        ("Cleared", "15:22"))
    assert evs[0].dedupe_key == "cleared:DC"
    assert detect(st(alarms=cleared), st(), t, NAME) == []


# ---- maintenance -------------------------------------------------------------
def drum_alarm(clock="13:05:42"):
    """Verbatim flattened shape captured from the WW80 on 2026-12-17."""
    return (("items", "{id=0, description=Alarm, alarmType=Device, code=DrumClean, "
                      f"triggeredTime=2026-12-17T{clock}, state=Created}}"),)


DOOR = ("{id=1, description=Alarm, alarmType=Device, code=ErrorCode_DC, "
        "triggeredTime=2026-12-17T13:05:50, state=Created}")


def test_drum_clean_alarm_is_left_to_the_counter():
    """WW80, 2026-12-17: the alarm came at 13:05, the counter at 13:09."""
    t = CycleTracker()
    counter = {"washes_since_drum_clean": 39, "drum_clean_due_at": 40}
    first = st(alarms=drum_alarm(), **counter)
    again = st(alarms=drum_alarm("13:05:56"), **counter)
    assert detect(st(**counter), first, t, NAME) == []
    assert detect(first, again, t, NAME) == []
    counter["washes_since_drum_clean"] = 40
    assert kinds(detect(again, st(alarms=drum_alarm(), **counter), t, NAME)) == ["maintenance"]


def test_drum_clean_alarm_without_a_counter_is_maintenance():
    t = CycleTracker()
    evs = detect(st(), st(alarms=drum_alarm()), t, NAME, tz=timezone(timedelta(hours=1)))
    assert kinds(evs) == ["maintenance"]
    assert evs[0].title == "Washer: Drum Clean Due"
    assert evs[0].fields == (
        ("Status", "Drum Clean Due"),
        ("Action", "Run the Drum Clean programme with the drum empty and no detergent"),
    )
    assert evs[0].dedupe_key == "drum_clean"
    assert detect(st(alarms=drum_alarm()), st(alarms=drum_alarm("13:05:56")), t, NAME) == []


def test_error_alongside_drum_clean_alarm_still_fires():
    t = CycleTracker()
    both = (("items", f"{drum_alarm()[0][1]}, {DOOR}"),)
    evs = detect(st(alarms=drum_alarm()), st(alarms=both), t, NAME, tz=UTC)
    assert kinds(evs) == ["alarm"]
    assert evs[0].dedupe_key == "DC"
    assert f(evs[0])["Code"] == "DC" and "Details" not in f(evs[0])


def test_drum_clean_alarm_clearing_is_silent():
    """The WW80 went straight to `{}` (2026-12-17). A brief Deleted item could
    have fallen between polls, perhaps without its code like the DV80's."""
    t = CycleTracker()
    for code in ("DrumClean", "ErrorCode"):
        item = drum_alarm()[0][1].replace("Created", "Deleted").replace("DrumClean", code)
        assert detect(st(alarms=drum_alarm()), st(alarms=(("items", item),)), t, NAME) == []
    assert detect(st(alarms=drum_alarm()), st(), t, NAME) == []


def drum(n, due=40, last="2026-09-24T18:33:21"):
    """The washer's drum-clean counter as flattened from /course/vs/0,
    captured on the WW80 on 2026-12-08: WashingTimes_36,
    DrumCleanProposal_40, DrumCleanLog_...|2026-09-24T18:33:21."""
    return st(washes_since_drum_clean=n, drum_clean_due_at=due, last_drum_clean=last)


def test_drum_clean_due_when_count_reaches_proposal():
    t = CycleTracker()
    evs = detect(drum(39), drum(40), t, NAME, tz=timezone(timedelta(hours=6)))
    assert kinds(evs) == ["maintenance"]
    assert evs[0].title == "Washer: Drum Clean Due"
    assert evs[0].fields == (
        ("Status", "Drum Clean Due"),
        ("Washes Since Last Clean", "40"),
        ("Last Drum Clean", "25 Sep 2026"),  # 18:33 UTC is past midnight at UTC+6
        ("Action", "Run the Drum Clean programme with the drum empty and no detergent"),
    )
    assert evs[0].dedupe_key == "drum_clean"
    # Crossed while disconnected: still reported.
    assert kinds(detect(drum(38), drum(41), t, NAME)) == ["maintenance"]
    # No log yet: the field is left out.
    evs = detect(drum(39, last=None), drum(40, last=None), t, NAME)
    assert "Last Drum Clean" not in f(evs[0])


def test_drum_clean_only_on_the_crossing():
    t = CycleTracker()
    assert detect(drum(36), drum(37), t, NAME) == []  # counting up
    assert detect(drum(40), drum(41), t, NAME) == []  # already reported
    assert detect(drum(40), drum(0, last="2026-12-09T10:00:00"), t, NAME) == []  # cleaned
    assert detect(drum(None), drum(40), t, NAME) == []  # counter only just read
    assert detect(drum(39, due=None), drum(40, due=None), t, NAME) == []
    assert detect(drum(39, due=0), drum(40, due=0), t, NAME) == []
    dryer = drum(None, due=None, last=None)  # the DV80 has no counter
    assert detect(dryer, dryer, t, NAME) == []


# ---- toggles -----------------------------------------------------------------
def test_power_and_toggles():
    t = CycleTracker()
    evs = detect(st(power="Off"), st(power="On"), t, NAME)
    assert kinds(evs) == ["power_on"] and evs[0].message == "Status: Powered On"
    assert kinds(detect(st(power="On"), st(power="Off"), t, NAME)) == ["power_off"]
    evs = detect(st(), st(remote_control=True), t, NAME)
    assert kinds(evs) == ["remote_control"] and evs[0].message == "Remote Control: Enabled"
    evs = detect(st(), st(child_lock=True), t, NAME)
    assert kinds(evs) == ["child_lock"] and evs[0].message == "Child Lock: On"
    assert detect(st(power=None), st(power="On"), t, NAME) == []


def test_remaining_time_ticks_do_not_emit():
    t = CycleTracker()
    evs = detect(
        st(machine_state="Run", progress="Wash", remaining_s=3600),
        st(machine_state="Run", progress="Wash", remaining_s=3540), t, NAME,
    )
    assert evs == []


def test_fmt_duration():
    assert fmt_duration(None) is None
    assert fmt_duration(0) == "0m"
    assert fmt_duration(59) == "Under 1m"
    assert fmt_duration(60) == "1m"
    assert fmt_duration(3600) == "1h"
    assert fmt_duration(3600 + 5 * 60) == "1h 05m"


def test_fmt_clock_is_24h_in_given_zone():
    assert fmt_clock(13 * 3600 + 5 * 60, UTC) == "13:05"
    assert fmt_clock(13 * 3600 + 5 * 60, timezone(timedelta(hours=1))) == "14:05"
    assert fmt_clock(23 * 3600 + 59 * 60, UTC) == "23:59"


# ---- dryer -------------------------------------------------------------------
def test_dryer_fields():
    t = CycleTracker(course_names={"16": "Cotton"}, kind="dryer")
    idle = st(course="16", water_temp=None, spin=None, rinse=None,
              dry_level="Normal", dry_time_s=0, remaining_s=7200)
    running = st(course="16", machine_state="Run", progress="Drying",
                 water_temp=None, spin=None, rinse=None, dry_level="Normal",
                 dry_time_s=0, remaining_s=7200)
    detect(None, idle, t, "Dryer", now=0)
    evs = detect(idle, running, t, "Dryer", now=0, tz=UTC)
    assert evs[0].fields == (
        ("Status", "Started"), ("Programme", "Cotton"), ("Dry Level", "Normal"),
        ("Time Remaining", "2h"), ("Estimated Finish", "02:00"))
    cooling = st(course="16", machine_state="Run", progress="Cooling",
                 water_temp=None, spin=None, rinse=None, remaining_s=300)
    evs = detect(running, cooling, t, "Dryer", now=100)
    assert kinds(evs) == ["phase_changed"] and f(evs[0])["Status"] == "Cooling"
    done = st(course="16", machine_state="End", progress="Finish",
              water_temp=None, spin=None, rinse=None, remaining_s=0)
    evs = detect(cooling, done, t, "Dryer", now=7300)
    assert evs[0].fields == (("Status", "Complete"), ("Programme", "Cotton"), ("Duration", "2h 01m"))


def test_timed_dry_fields():
    t = CycleTracker(kind="dryer")
    idle = st(course="27", water_temp=None, spin=None, rinse=None,
              dry_level="None", dry_time_s=5400)
    running = st(course="27", machine_state="Run", progress="Drying",
                 water_temp=None, spin=None, rinse=None, dry_level="None",
                 dry_time_s=5400)
    detect(None, idle, t, "Dryer", now=0)
    evs = detect(idle, running, t, "Dryer", now=0)
    assert f(evs[0])["Dry Time"] == "1h 30m" and "Dry Level" not in f(evs[0])


# ---- Delay End (shapes captured on the WW80, 2026-09-10) -------------------
def test_delay_end_scheduled_then_started():
    t = CycleTracker(course_names={"1C": "Eco 40-60"})
    armed = st(remaining_s=4 * 3600, delay_end_s=4 * 3600)
    assert detect(st(), armed, t, NAME, now=0.0) == []
    waiting = st(machine_state="Run", progress="None", remaining_s=4 * 3600,
                 delay_end_s=4 * 3600)
    evs = detect(armed, waiting, t, NAME, now=0.0, tz=UTC)
    assert kinds(evs) == ["cycle_scheduled"]
    assert evs[0].fields == (
        ("Status", "Delayed Start Armed"), ("Programme", "Eco 40-60"),
        ("Temperature", "40°"), ("Spin", "1400 rpm"), ("Rinses", "2"), ("Finishes In", "4h"),
        ("Estimated Finish", "04:00"))
    assert t.scheduled and t.started_at is None
    later = st(machine_state="Run", progress="None", remaining_s=3 * 3600, delay_end_s=3 * 3600)
    assert detect(waiting, later, t, NAME, now=3600.0) == []
    started = st(machine_state="Run", progress="Weightsensing", remaining_s=9360,
                 delay_end_s=9360)
    evs = detect(later, started, t, NAME, now=5040.0)
    assert kinds(evs) == ["cycle_started"]
    assert not t.scheduled and t.started_at == 5040.0
    done = st(machine_state="End", progress="Finish", remaining_s=0)
    evs = detect(started, done, t, NAME, now=5040.0 + 9300)
    assert f(evs[0])["Duration"] == "2h 35m"


def test_delay_end_cancelled():
    t = CycleTracker()
    waiting = st(machine_state="Run", progress="None", remaining_s=4 * 3600, delay_end_s=4 * 3600)
    detect(st(), waiting, t, NAME, now=0.0)
    evs = detect(waiting, st(), t, NAME, now=60.0)
    assert kinds(evs) == ["cycle_cancelled"]
    assert evs[0].fields == (("Status", "Delayed Start Cancelled"), ("Programme", "Course 1C"))
    assert not t.scheduled


def test_delay_end_door_opened_during_wait_is_silent():
    t = CycleTracker()
    waiting = st(machine_state="Run", progress="None", remaining_s=4 * 3600, delay_end_s=4 * 3600)
    detect(st(), waiting, t, NAME, now=0.0)
    door_open = st(machine_state="Pause", progress="None", remaining_s=4 * 3600,
                   delay_end_s=4 * 3600)
    assert detect(waiting, door_open, t, NAME, now=10.0) == []
    assert detect(door_open, waiting, t, NAME, now=20.0) == []
    assert t.scheduled


def test_start_pressed_with_door_open_is_a_start_not_a_resume():
    t = CycleTracker()
    door_open = st(machine_state="Pause", progress="None")
    assert detect(st(), door_open, t, NAME, now=0.0) == []
    evs = detect(door_open, st(machine_state="Run", progress="None", remaining_s=1200),
                 t, NAME, now=5.0)
    assert kinds(evs) == ["cycle_started"]
    t = CycleTracker()
    door_open = st(machine_state="Pause", progress="None", remaining_s=14400, delay_end_s=14400)
    detect(st(), door_open, t, NAME, now=0.0)
    evs = detect(door_open, st(machine_state="Run", progress="None", remaining_s=14400,
                               delay_end_s=14400), t, NAME, now=5.0)
    assert kinds(evs) == ["cycle_scheduled"]


def test_pause_resume_after_joining_mid_cycle_is_a_resume():
    t = CycleTracker()
    detect(None, st(machine_state="Pause", progress="Wash", remaining_s=3000), t, NAME)
    evs = detect(st(machine_state="Pause", progress="Wash", remaining_s=3000),
                 st(machine_state="Run", progress="Wash", remaining_s=3000), t, NAME)
    assert kinds(evs) == ["cycle_resumed"]


def test_normal_start_has_zero_delay_end():
    t = CycleTracker()
    evs = detect(st(), st(machine_state="Run", progress="None", delay_end_s=0), t, NAME)
    assert kinds(evs) == ["cycle_started"]
