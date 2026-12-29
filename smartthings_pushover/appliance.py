"""Resource map for Samsung laundry appliances on the DA_WM_TP1_21 /
TP2_20 firmware family. Verified against a WW80CGC04DAEEU washer
(WW5000C) and a DV80CGC0B0AEEU dryer (DV5000C); both expose the same
tree, differing only in the course resource (`/st/washercourse` vs
`/st/dryercourse`) and in what `/washer/vs/0` carries (temperature /
spin / rinse on the washer, dry level / dry time on the dryer).

Only the Samsung `/<x>/vs/0` siblings push OBSERVE notifications. The
OCF-standard `/<x>/0` paths accept a registration and never fire, so
everything here reads from the vendor paths.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from smartthings_local.ocf.poll_scheduler import PollTier

from .kinds import KIND_SPECS, KINDS, spec

__all__ = [
    "FINISHED_STATES",
    "KINDS",
    "PAUSED_STATES",
    "RUNNING_STATES",
    "SEED_PATH",
    "STATE_PATH",
    "ApplianceState",
    "course_code",
    "course_options",
    "flatten",
    "is_active",
    "observe_paths",
    "parse_hms",
    "poll_tiers",
    "resource_changes",
    "start_paths",
    "supported_course_codes",
    "warm_paths",
    "watched_resources",
]

STATE_PATH = ("operational", "state", "vs", "0")
SEED_PATH = ("device", "0")
ALARMS_HREF = "/alarms/vs/0"
COURSE_OPTIONS_HREF = "/course/vs/0"
_DA = "x.com.samsung.da."

_COMMON_WARM: tuple[tuple[str, ...], ...] = (
    ("power", "vs", "0"),
    ("kidslock", "vs", "0"),
    ("remotectrl", "vs", "0"),
    ("alarms", "vs", "0"),
    ("washer", "vs", "0"),  # temp/spin/rinse or dry level/time
    ("wm", "jobbeginingstatus", "vs", "0"),
)


def warm_paths(kind: str) -> tuple[tuple[str, ...], ...]:
    return (*_COMMON_WARM, spec(kind).course_path)


def start_paths(kind: str) -> tuple[tuple[str, ...], ...]:
    """What a start message says besides the operational state: power,
    settings and programme. Warm resources, so when pushes are quiet they
    can be 15 s behind the state that says `Run`."""
    return (("power", "vs", "0"), ("washer", "vs", "0"), spec(kind).course_path)


def observe_paths(kind: str) -> tuple[tuple[str, ...], ...]:
    return (STATE_PATH, *warm_paths(kind), ("energy", "consumption", "vs", "0"))


# Samsung `x.com.samsung.da.state` values seen on laundry firmware.
RUNNING_STATES = frozenset({"Run", "Running"})
PAUSED_STATES = frozenset({"Pause", "Paused"})
FINISHED_STATES = frozenset({"End", "Finish", "Finished", "Complete"})


def poll_tiers(kind: str, hot_s: float = 2.0, hot_active_s: float = 1.0) -> list[PollTier]:
    """Hot/warm/sweep tiers. OBSERVE pushes are the accelerator; when the
    washer has no internet its notify dispatch goes quiet and these polls
    alone carry the events, so the hot tier must be tight enough that a
    cycle end is noticed within a second or two."""
    return [
        PollTier(
            name="hot",
            interval_s=hot_s,
            active_interval_s=hot_active_s,
            timeout_s=2.0,
            paths=(STATE_PATH,),
        ),
        PollTier(
            name="warm",
            interval_s=15.0,
            timeout_s=4.0,
            paths=warm_paths(kind),
        ),
        PollTier(
            name="sweep",
            interval_s=300.0,
            timeout_s=15.0,
            paths=(SEED_PATH,),
            is_sweep=True,
        ),
    ]


def _s(v: Any) -> str | None:
    if v is None:
        return None
    return str(v)


def _to_bool(v: Any) -> bool | None:
    """'true'/'1'/'on'/'yes' -> True, 'false'/'0'/'off'/'no' -> False,
    anything else (including None) -> None so a garbage value never
    reads as a toggle."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    low = str(v).strip().lower()
    if low in ("true", "1", "on", "yes"):
        return True
    if low in ("false", "0", "off", "no"):
        return False
    return None


def _to_int(v: Any) -> int | None:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def parse_hms(s: Any) -> int | None:
    """'02:36:00' -> 9360 seconds. None on anything unparseable."""
    if not isinstance(s, str):
        return None
    parts = s.split(":")
    if len(parts) != 3:
        return None
    try:
        h, m, sec = (int(p) for p in parts)
    except ValueError:
        return None
    return h * 3600 + m * 60 + sec


_COURSE_RE = re.compile(r"(?:^|_)Course_([0-9A-Fa-f]+)$")


def course_code(mode: Any) -> str | None:
    """'Table_02_Course_1C' -> '1C'. Returns the input verbatim if the
    string isn't in that shape (so unknown formats are still visible)."""
    if not isinstance(mode, str) or not mode:
        return None
    m = _COURSE_RE.search(mode)
    if m:
        return m.group(1).upper()
    return mode


def supported_course_codes(links: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Every course code the appliance's firmware table advertises, in the
    order the firmware lists them.

    `/course/vs/0` carries `x.com.samsung.da.supportedOptions`: one hex
    string laid out as the official SmartThings plugin parses it - a
    header digit N (option fields per record), then one record per course
    of two hex chars of course code followed by N four-char option fields
    (temperature / rinse / spin defaults and allowed bitmaps). Only the
    codes are meaningful to us; the fields are ignored. Returns [] if the
    blob is missing or not in that shape.
    """
    rep = links.get(COURSE_OPTIONS_HREF) or {}
    raw = rep.get("x.com.samsung.da.supportedOptions")
    if isinstance(raw, list | tuple):
        raw = "".join(str(x) for x in raw)
    if not isinstance(raw, str):
        return []
    raw = raw.strip()
    if len(raw) < 3 or not re.fullmatch(r"[0-9A-Fa-f]+", raw):
        return []
    nfields = int(raw[0], 16)
    body = raw[1:]
    rec = 2 + 4 * nfields
    if nfields == 0 or len(body) % rec:
        return []
    codes: list[str] = []
    for i in range(0, len(body), rec):
        code = body[i : i + 2].upper()
        if code not in codes:
            codes.append(code)
    return codes


def course_options(links: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """`/course/vs/0` options as name -> value, split at the first
    underscore: `WashingTimes_36` -> {'WashingTimes': '36'}. An entry
    without a value (`GeoFenceAlarm`) maps to ''."""
    rep = links.get(COURSE_OPTIONS_HREF) or {}
    raw = rep.get(_DA + "options")
    if not isinstance(raw, list | tuple):
        return {}
    out: dict[str, str] = {}
    for item in raw:
        if isinstance(item, str):
            name, _, value = item.partition("_")
            out.setdefault(name, value)
    return out


# The washer's drum-clean counter, captured from /course/vs/0 on the WW80
# on 2026-12-08:
#   options: [..., "WashingTimes_36", "DrumCleanProposal_40", ...,
#             "DrumCleanLog_2025-12-03T14:54:35|2026-03-12T12:17:18|"
#             "2026-06-10T17:10:12|2026-09-05T18:21:15|2026-09-24T18:33:21", ...]
# WashingTimes counts washes since the last Drum Clean (the bridge logged
# 30 finished washes from 2026-10-14 to the read, after the 2026-09-24
# clean); DrumCleanProposal is the count at which one is due. The DV80
# reports `DrumCleanLog_Empty` and no WashingTimes.
_STAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def _newest_stamp(log: str | None) -> str | None:
    stamps = _STAMP_RE.findall(log or "")
    return max(stamps) if stamps else None


@dataclass(frozen=True)
class ApplianceState:
    """Flattened, comparable snapshot of what we care about. Washer-only
    and dryer-only fields are simply None on the other appliance."""

    power: str | None = None  # 'On' / 'Off'
    machine_state: str | None = None  # 'Ready' / 'Run' / 'Pause' / 'End'
    progress: str | None = None  # washer: 'None'/'Wash'/'Rinse'/'Spin'/'Finish'
    # dryer:  'None'/'Drying'/'Cooling'/'Finish'
    progress_pct: int | None = None
    remaining_s: int | None = None
    delay_end_s: int | None = None
    course: str | None = None  # hex code, e.g. '1C'
    water_temp: str | None = None  # washer
    spin: str | None = None  # washer
    rinse: str | None = None  # washer
    dry_level: str | None = None  # dryer: 'Less' / 'Normal' / 'More'
    dry_time_s: int | None = None  # dryer: manual time-dry setting, 0 = auto
    wrinkle_prevent: bool | None = None  # dryer
    remote_control: bool | None = None
    child_lock: bool | None = None
    alarms: tuple[tuple[str, str], ...] = ()  # sorted (key, value) pairs
    job_begin_status: str | None = None
    energy_wh: int | None = None
    # Washer only, from the /course/vs/0 options (see course_options).
    washes_since_drum_clean: int | None = None
    drum_clean_due_at: int | None = None  # wash count at which a clean is due
    last_drum_clean: str | None = None  # ISO stamp; assumed UTC like alarm times

    @property
    def running(self) -> bool:
        return self.machine_state in RUNNING_STATES

    @property
    def paused(self) -> bool:
        return self.machine_state in PAUSED_STATES

    @property
    def finished(self) -> bool:
        return self.machine_state in FINISHED_STATES or self.progress == "Finish"

    @property
    def in_cycle(self) -> bool:
        return self.running or self.paused

    @property
    def delay_waiting(self) -> bool:
        """Delay End is armed and the drum is idle. Observed on the WW80:
        while waiting the machine reports `Run`, progress `None`, and
        both `remainingTime` and `delayEndTime` equal to the time until
        the cycle *ends*; `Delaywash` also appears in supportedProgress.
        A normal start reports `delayEndTime` 00:00:00."""
        return (
            self.running
            and bool(self.delay_end_s)
            and self.progress in (None, "None", "Delaywash")
        )

    def remaining_hms(self) -> str | None:
        if self.remaining_s is None:
            return None
        h, rest = divmod(self.remaining_s, 3600)
        m, s = divmod(rest, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"


def _flatten_alarms(rep: Mapping[str, Any] | None) -> tuple[tuple[str, str], ...]:
    """The rep is `{}` when nothing is wrong. Its populated shape isn't
    documented, so keep every scalar/list field as a sorted string pair
    for display and change detection."""
    if not isinstance(rep, Mapping) or not rep:
        return ()
    out = []
    for k, v in rep.items():
        key = str(k).replace("x.com.samsung.da.", "")
        out.append((key, _compact(v)))
    return tuple(sorted(out))


def _compact(v: Any) -> str:
    if isinstance(v, list | tuple):
        return ", ".join(_compact(x) for x in v)
    if isinstance(v, Mapping):
        return (
            "{"
            + ", ".join(
                f"{str(k).replace('x.com.samsung.da.', '')}={_compact(x)}" for k, x in v.items()
            )
            + "}"
        )
    return str(v)


# Left out of the change log: they change every minute or so during a
# cycle and add nothing the state, phase and health lines don't already
# say (live power and water readings, the countdown fields).
_COUNTER_RESOURCES = frozenset({"/energy/consumption/vs/0", "/water/consumption/vs/0"})
_COUNTER_FIELDS: dict[str, frozenset[str]] = {
    "/" + "/".join(STATE_PATH): frozenset(
        {_DA + "remainingTime", _DA + "progressPercentage", _DA + "delayEndTime"}
    ),
}
_ABSENT = object()


def watched_resources(links: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """What the bridge logs changes of: every field of every vendor
    `/vs/0` resource (the OCF-standard `/<x>/0` paths only mirror them),
    minus the counters above. Added after a SmartThings heat-exchanger
    reminder for the DV80 (2026-12-03) left nothing in the bridge log.
    With every local change logged, the log shows either what the
    appliance reported or that it reported nothing."""
    out: dict[str, dict[str, Any]] = {}
    for href, rep in links.items():
        if not href.endswith("/vs/0") or href in _COUNTER_RESOURCES:
            continue
        if not isinstance(rep, Mapping):
            continue
        skip = _COUNTER_FIELDS.get(href, frozenset())
        out[href] = {k: v for k, v in rep.items() if k not in skip}
    return out


def _show(v: Any) -> str:
    if v is _ABSENT:
        return "<absent>"
    if isinstance(v, list | tuple):
        return "[" + _compact(v) + "]"
    if isinstance(v, Mapping):
        return _compact(v)
    return repr(v)


def resource_changes(
    prev: Mapping[str, Mapping[str, Any]], cur: Mapping[str, Mapping[str, Any]]
) -> list[str]:
    """One line per changed field between two `watched_resources()` views,
    e.g. `/course/vs/0 options: -WashingTimes_36 +WashingTimes_37`. Lists
    show only the entries that left (-) and arrived (+)."""
    out: list[str] = []
    for href in sorted(prev.keys() | cur.keys()):
        p, c = prev.get(href), cur.get(href)
        if p == c:
            continue
        if p is None:
            out.append(f"{href} appeared: {_show(c)}")
            continue
        if c is None:
            out.append(f"{href} gone")
            continue
        for key in sorted(p.keys() | c.keys()):
            pv, cv = p.get(key, _ABSENT), c.get(key, _ABSENT)
            if pv == cv:
                continue
            label = f"{href} {key.replace(_DA, '')}"
            if isinstance(pv, list) and isinstance(cv, list):
                parts = [f"-{_compact(x)}" for x in pv if x not in cv]
                parts += [f"+{_compact(x)}" for x in cv if x not in pv]
                out.append(f"{label}: {' '.join(parts) or 'reordered'}")
            else:
                out.append(f"{label}: {_show(pv)} -> {_show(cv)}")
    return out


def flatten(links: Mapping[str, Mapping[str, Any]]) -> ApplianceState:
    """links: href -> rep dict (the StateCache snapshot). Works for every
    kind: the washer- and dryer-specific keys never collide, so whatever
    the tree carries is picked up and the rest stays None."""

    def g(href: str, key: str) -> Any:
        rep = links.get(href) or {}
        return rep.get(key)

    pct_raw = g("/operational/state/vs/0", "x.com.samsung.da.progressPercentage")
    try:
        pct = int(pct_raw) if pct_raw is not None else None
    except (TypeError, ValueError):
        pct = None

    wh_raw = g("/energy/consumption/vs/0", "x.com.samsung.da.cumulativePower")
    try:
        wh = int(float(wh_raw)) if wh_raw is not None else None
    except (TypeError, ValueError):
        wh = None

    course = None
    for ks in KIND_SPECS.values():
        course = course_code(g(ks.course_href, ks.course_key))
        if course:
            break

    kids = g("/kidslock/vs/0", "x.com.samsung.da.kidsLock")
    opts = course_options(links)

    return ApplianceState(
        power=_s(g("/power/vs/0", "x.com.samsung.da.power")),
        machine_state=_s(g("/operational/state/vs/0", "x.com.samsung.da.state")),
        progress=_s(g("/operational/state/vs/0", "x.com.samsung.da.progress")),
        progress_pct=pct,
        remaining_s=parse_hms(g("/operational/state/vs/0", "x.com.samsung.da.remainingTime")),
        delay_end_s=parse_hms(g("/operational/state/vs/0", "x.com.samsung.da.delayEndTime")),
        course=course,
        water_temp=_s(g("/washer/vs/0", "x.com.samsung.da.waterTemperature")),
        spin=_s(g("/washer/vs/0", "x.com.samsung.da.spinLevel")),
        rinse=_s(g("/washer/vs/0", "x.com.samsung.da.rinseCycles")),
        dry_level=_s(g("/washer/vs/0", "x.com.samsung.da.dryLevel")),
        dry_time_s=parse_hms(g("/washer/vs/0", "x.com.samsung.da.dryTime")),
        wrinkle_prevent=_to_bool(g("/washer/vs/0", "x.com.samsung.da.wrinklePrevent")),
        remote_control=_to_bool(g("/remotectrl/vs/0", "x.com.samsung.da.remoteControlEnabled")),
        # Samsung reports 'Ready' when the lock is off; anything else is on.
        child_lock=None if kids is None else kids != "Ready",
        alarms=_flatten_alarms(links.get(ALARMS_HREF)),
        job_begin_status=_s(g("/wm/jobbeginingstatus/vs/0", "x.com.samsung.da.currentStatus")),
        energy_wh=wh,
        washes_since_drum_clean=_to_int(opts.get("WashingTimes")),
        drum_clean_due_at=_to_int(opts.get("DrumCleanProposal")),
        last_drum_clean=_newest_stamp(opts.get("DrumCleanLog")),
    )


def is_active(links: Mapping[str, Mapping[str, Any]]) -> bool:
    """PollScheduler hook: tighten the hot tier while a cycle runs."""
    rep = links.get("/operational/state/vs/0") or {}
    return rep.get("x.com.samsung.da.state") in RUNNING_STATES
