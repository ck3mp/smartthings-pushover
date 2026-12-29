from smartthings_pushover import appliance

# Trimmed from a real /device/0 read of a WW80CGC04DAEEU (DA_WM_TP1_21_COMMON).
IDLE_LINKS = {
    "/power/vs/0": {"x.com.samsung.da.power": "Off"},
    "/operational/state/vs/0": {
        "x.com.samsung.da.state": "Ready",
        "x.com.samsung.da.remainingTime": "02:36:00",
        "x.com.samsung.da.progressPercentage": "1",
        "x.com.samsung.da.progress": "None",
        "x.com.samsung.da.delayEndTime": "00:00:00",
    },
    "/washer/vs/0": {
        "x.com.samsung.da.waterTemperature": "40",
        "x.com.samsung.da.spinLevel": "1400",
        "x.com.samsung.da.rinseCycles": "2",
    },
    "/st/washercourse/vs/0": {
        "x.com.samsung.da.st.washerMode": "Table_02_Course_1C",
        "x.com.samsung.da.st.courseTable": "Table_02",
    },
    "/remotectrl/vs/0": {"x.com.samsung.da.remoteControlEnabled": "false"},
    "/kidslock/vs/0": {"x.com.samsung.da.kidsLock": "Ready"},
    "/alarms/vs/0": {},
    "/wm/jobbeginingstatus/vs/0": {"x.com.samsung.da.currentStatus": "None"},
    "/energy/consumption/vs/0": {"x.com.samsung.da.cumulativePower": "113300"},
}


def with_state(links, state, progress="None", remaining="02:36:00", **extra):
    links = {k: dict(v) for k, v in links.items()}
    op = links["/operational/state/vs/0"]
    op["x.com.samsung.da.state"] = state
    op["x.com.samsung.da.progress"] = progress
    op["x.com.samsung.da.remainingTime"] = remaining
    for href, rep in extra.items():
        links[href] = rep
    return links


def test_flatten_idle():
    s = appliance.flatten(IDLE_LINKS)
    assert s.power == "Off"
    assert s.machine_state == "Ready"
    assert s.progress == "None"
    assert s.progress_pct == 1
    assert s.remaining_s == 2 * 3600 + 36 * 60
    assert s.remaining_hms() == "02:36:00"
    assert s.delay_end_s == 0
    assert s.course == "1C"
    assert s.water_temp == "40" and s.spin == "1400" and s.rinse == "2"
    assert s.remote_control is False
    assert s.child_lock is False
    assert s.alarms == ()
    assert s.energy_wh == 113300
    assert not s.running and not s.paused and not s.in_cycle and not s.finished


def test_flatten_running_and_active_hook():
    links = with_state(IDLE_LINKS, "Run", "Wash", "01:10:00")
    s = appliance.flatten(links)
    assert s.running and s.in_cycle and not s.finished
    assert appliance.is_active(links)
    assert not appliance.is_active(IDLE_LINKS)


def test_flatten_tolerates_missing_and_garbage():
    s = appliance.flatten({})
    assert s == appliance.ApplianceState()
    s = appliance.flatten({"/operational/state/vs/0": {
        "x.com.samsung.da.progressPercentage": "abc",
        "x.com.samsung.da.remainingTime": "soon"}})
    assert s.progress_pct is None and s.remaining_s is None


def test_alarms_flatten_sorted_and_stripped():
    links = dict(IDLE_LINKS)
    links["/alarms/vs/0"] = {
        "x.com.samsung.da.items": [{"x.com.samsung.da.code": "4C",
                                    "x.com.samsung.da.alarmType": "Water"}],
        "x.com.samsung.da.count": 1,
    }
    s = appliance.flatten(links)
    assert s.alarms == (("count", "1"),
                        ("items", "{code=4C, alarmType=Water}"))


def test_course_code_shapes():
    assert appliance.course_code("Table_02_Course_1C") == "1C"
    assert appliance.course_code("Course_1b") == "1B"
    assert appliance.course_code("Cotton") == "Cotton"
    assert appliance.course_code(None) is None
    assert appliance.course_code("") is None


def test_poll_tiers_use_vendor_paths_only():
    tiers = appliance.poll_tiers("washer")
    for t in tiers:
        for p in t.paths:
            assert p == appliance.SEED_PATH or p[-2:] == ("vs", "0"), p
    for p in appliance.observe_paths("washer"):
        assert p[-2:] == ("vs", "0"), p


# Verbatim from /course/vs/0 on the WW80CGC04DAEEU (Table_02, 14 courses).
SUPPORTED_OPTIONS_BLOB = (
    "31C8410923FA67F1B847E923FA67F25843E933FA57F20857E943FA67F088000913FA67F"
    "7485209204A5208780009000A00006841E930FA30F7F841E920FA30F65841E943FA57F"
    "8F8102923FA57F96841E920FA37F34841E923FA67FA0811E933FA33F")


def test_supported_course_codes():
    links = {"/course/vs/0": {
        "x.com.samsung.da.supportedOptions": [SUPPORTED_OPTIONS_BLOB]}}
    assert appliance.supported_course_codes(links) == [
        "1C", "1B", "25", "20", "08", "74", "87", "06", "7F", "65", "8F",
        "96", "34", "A0"]
    # plain string works too; header digit is the per-record field count
    assert appliance.supported_course_codes(
        {"/course/vs/0": {"x.com.samsung.da.supportedOptions":
                          SUPPORTED_OPTIONS_BLOB[:15]}}) == ["1C"]
    assert appliance.supported_course_codes(
        {"/course/vs/0": {"x.com.samsung.da.supportedOptions":
                          "1" + "1C8410" + "1B8000"}}) == ["1C", "1B"]


def test_supported_course_codes_bad_shapes():
    assert appliance.supported_course_codes({}) == []
    assert appliance.supported_course_codes({"/course/vs/0": {}}) == []
    assert appliance.supported_course_codes(
        {"/course/vs/0": {"x.com.samsung.da.supportedOptions": ["zz"]}}) == []
    assert appliance.supported_course_codes(
        {"/course/vs/0": {"x.com.samsung.da.supportedOptions": ["31C8410923FA6"]}}) == []
    assert appliance.supported_course_codes(
        {"/course/vs/0": {"x.com.samsung.da.supportedOptions": ["0"]}}) == []


# Trimmed from a real /device/0 read of a DV80CGC0B0AEEU (DA_WM_TP1_21_COMMON_DV5000C).
DRYER_LINKS = {
    "/power/vs/0": {"x.com.samsung.da.power": "Off"},
    "/operational/state/vs/0": {
        "x.com.samsung.da.state": "Ready",
        "x.com.samsung.da.remainingTime": "03:10:00",
        "x.com.samsung.da.progressPercentage": "1",
        "x.com.samsung.da.progress": "None",
        "x.com.samsung.da.delayEndTime": "00:00:00",
        "x.com.samsung.da.supportedProgress": ["None", "Drying", "Cooling", "Finish"],
    },
    "/washer/vs/0": {
        "x.com.samsung.da.wrinklePrevent": "Off",
        "x.com.samsung.da.dryLevel": "Normal",
        "x.com.samsung.da.dryTime": "00:00:00",
        "x.com.samsung.da.dryerType": "Electricity",
    },
    "/st/dryercourse/vs/0": {
        "x.com.samsung.da.st.dryerMode": "Table_03_Course_16",
        "x.com.samsung.da.st.courseTable": "Table_03",
    },
    "/remotectrl/vs/0": {"x.com.samsung.da.remoteControlEnabled": "false"},
    "/kidslock/vs/0": {"x.com.samsung.da.kidsLock": "Ready"},
    "/alarms/vs/0": {},
    "/wm/jobbeginingstatus/vs/0": {"x.com.samsung.da.currentStatus": "None"},
    # The dryer reports instantaneous power only, no cumulativePower.
    "/energy/consumption/vs/0": {"x.com.samsung.da.instantaneousPower": "-500"},
    "/course/vs/0": {"x.com.samsung.da.supportedOptions": [
        "216D20EE0001FD20EE00019D204E00020D102E0001AD102E0001DD204E0001BD204E00"
        "01ED204E00043D204E00024D000E10E25D000E10E27D000E37E23D000E00018D20EE000"]},
}


def test_flatten_dryer():
    s = appliance.flatten(DRYER_LINKS)
    assert s.course == "16"
    assert s.dry_level == "Normal" and s.dry_time_s == 0
    assert s.wrinkle_prevent is False
    assert s.water_temp is None and s.spin is None and s.rinse is None
    assert s.energy_wh is None
    assert s.remaining_s == 3 * 3600 + 10 * 60
    assert not s.in_cycle


def test_dryer_course_codes():
    assert appliance.supported_course_codes(DRYER_LINKS) == [
        "16", "1F", "19", "20", "1A", "1D", "1B", "1E", "43", "24", "25", "27",
        "23", "18"]


def test_paths_per_kind():
    assert ("st", "dryercourse", "vs", "0") in appliance.observe_paths("dryer")
    assert ("st", "washercourse", "vs", "0") not in appliance.observe_paths("dryer")
    assert ("st", "washercourse", "vs", "0") in appliance.warm_paths("washer")
    # Re-read before a start is announced: power, settings, programme.
    assert appliance.start_paths("dryer") == (
        ("power", "vs", "0"), ("washer", "vs", "0"), ("st", "dryercourse", "vs", "0"))
    for kind in appliance.KINDS:
        for tier in appliance.poll_tiers(kind):
            for path in tier.paths:
                assert path[-2:] == ("vs", "0") or path == appliance.SEED_PATH


def test_to_bool_rejects_garbage():
    assert appliance._to_bool("true") is True and appliance._to_bool("Off") is False
    assert appliance._to_bool("maybe") is None and appliance._to_bool(None) is None


def test_delay_waiting():
    # As captured on the WW80: Run, progress None, remaining == delayEnd.
    S = appliance.ApplianceState
    assert S(machine_state="Run", progress="None", remaining_s=14400, delay_end_s=14400).delay_waiting
    assert S(machine_state="Run", progress="Delaywash", remaining_s=14400, delay_end_s=14400).delay_waiting
    # Normal start: delayEnd 00:00:00.
    assert not S(machine_state="Run", progress="None", remaining_s=1200, delay_end_s=0).delay_waiting
    # Delay armed but not started, or the wait is over and washing has begun.
    assert not S(machine_state="Ready", progress="None", remaining_s=14400, delay_end_s=14400).delay_waiting
    assert not S(machine_state="Run", progress="Wash", remaining_s=9000, delay_end_s=9000).delay_waiting


def test_kind_registry_drives_paths():
    for kind in appliance.KINDS:
        assert appliance.warm_paths(kind)[-1] == appliance.observe_paths(kind)[-2]


# ---- change log ------------------------------------------------------------
# Verbatim `x.com.samsung.da.options` of /course/vs/0 on the WW80CGC04DAEEU,
# read on 2026-12-08: 36 washes since the last Drum Clean, one proposed at 40.
WW80_COURSE_OPTIONS = [
    "DeviceType_0167",
    "UpdateAllow_NotAllowed",
    "Course_1C",
    "LaundryOutTime_0",
    "SeamlessControl_Enable",
    "KidsLockBypass_On",
    "WashingTimes_36",
    "DrumCleanProposal_40",
    "DetergentOnce_0",
    "DetergentLeft_0",
    "DetergentBase_0",
    "DetergentAlarm_Off",
    "DetergentType_0",
    "DetergentTotal_0",
    "SoftenerOnce_0",
    "SoftenerLeft_0",
    "SoftenerBase_0",
    "SoftenerAlarm_Off",
    "SoftenerType_0",
    "SoftenerTotal_0",
    "SpecialFunction_4",
    "AvailableDelayTime_156",
    "BubbleSoak_Off",
    "LaundryPlannerUserSetTime_0",
    "ProgressTimeSet_4208708204E6A20378",
    "SendToDevice_Off",
    "GMT_00",
    "PreWashSetting_Off",
    "IntensiveSetting_Off",
    "CloudCourse_00040A0649404D134AB84C0035F004F005F0AC00",
    "CloudExtraCourse_0A5C286B2D0C55301A",
    "OneTimeCloudCourse_FFFF1B0049004D004A804C0035F004F005F0AC00",
    "BubbleSoakSet_00F0F0F00000F0F000000000F000",
    "EnergyLevelSet_050304040501050404030201020401",
    "MostUsed_1B841E923FA67F00000000000000",
    "PreWashAvailableSet_F0F0F0F00000F0F000F0F000F000",
    "IntensiveAvailableSet_F0F0F0F00000F0F000F0F000F000",
    "TextureLevel_None",
    "SavingModeCondition_010102151C1BA0961C8F251C0A061A207F5C55656B0C2D3034030149035E2830",
    "SavingMode_Off",
    "WelcomeLighting_1",
    "SupportedWelcomeLighting_000102",
    "GeoFenceAlarm",
    "UsagesDB_ok",
    "EnergyKW_396",
    "DrumCleanLog_2025-12-03T14:54:35|2026-03-12T12:17:18|2026-06-10T17:10:12"
    "|2026-09-05T18:21:15|2026-09-24T18:33:21",
    "TimeSync_NotSupported",
]


def with_options(links, options):
    links = {k: dict(v) for k, v in links.items()}
    links["/course/vs/0"] = {"x.com.samsung.da.options": list(options)}
    return links


def test_watched_resources_skip_mirrors_and_counters():
    links = {
        **IDLE_LINKS,
        "/power/0": {"value": False},
        "/water/consumption/vs/0": {"x.com.samsung.da.cumulativeWater": "12873700"},
        "/otninformation/vs/0": {"x.com.samsung.da.newVersionAvailable": "0"},
    }
    view = appliance.watched_resources(links)
    assert "/power/0" not in view  # OCF mirror of /power/vs/0
    assert "/energy/consumption/vs/0" not in view
    assert "/water/consumption/vs/0" not in view
    assert view["/otninformation/vs/0"] == {"x.com.samsung.da.newVersionAvailable": "0"}
    assert view["/power/vs/0"] == {"x.com.samsung.da.power": "Off"}
    # The countdown fields are dropped; the rest of the state is kept.
    assert view["/operational/state/vs/0"] == {
        "x.com.samsung.da.state": "Ready",
        "x.com.samsung.da.progress": "None",
    }


def test_resource_changes_lines():
    before = appliance.watched_resources(
        {
            **with_options(IDLE_LINKS, WW80_COURSE_OPTIONS),
            "/otninformation/vs/0": {"x.com.samsung.da.newVersionAvailable": "0"},
            "/setting/vs/0": {},
        }
    )
    opts = [o.replace("WashingTimes_36", "WashingTimes_37") for o in WW80_COURSE_OPTIONS]
    after = appliance.watched_resources(
        {
            **with_options(IDLE_LINKS, opts),
            "/otninformation/vs/0": {"x.com.samsung.da.newVersionAvailable": "1"},
            "/setting/vs/0": {"x.com.samsung.da.filterAlarm": "On"},
            "/new/vs/0": {"x.com.samsung.da.items": [{"x.com.samsung.da.id": "0"}]},
        }
    )
    assert appliance.resource_changes(before, after) == [
        "/course/vs/0 options: -WashingTimes_36 +WashingTimes_37",
        "/new/vs/0 appeared: {items={id=0}}",
        "/otninformation/vs/0 newVersionAvailable: '0' -> '1'",
        "/setting/vs/0 filterAlarm: <absent> -> 'On'",
    ]
    assert appliance.resource_changes(after, before)[1] == "/new/vs/0 gone"
    assert appliance.resource_changes(before, before) == []


# ---- drum-clean counter ----------------------------------------------------
def test_course_options_split_at_first_underscore():
    opts = appliance.course_options(with_options(IDLE_LINKS, WW80_COURSE_OPTIONS))
    assert opts["WashingTimes"] == "36"
    assert opts["DrumCleanProposal"] == "40"
    assert opts["GeoFenceAlarm"] == ""
    assert opts["DrumCleanLog"].endswith("|2026-09-24T18:33:21")
    assert appliance.course_options(IDLE_LINKS) == {}
    assert appliance.course_options({"/course/vs/0": {"x.com.samsung.da.options": "x"}}) == {}


def test_flatten_drum_clean_counter_ww80():
    """Captured from the WW80 on 2026-12-08."""
    s = appliance.flatten(with_options(IDLE_LINKS, WW80_COURSE_OPTIONS))
    assert s.washes_since_drum_clean == 36
    assert s.drum_clean_due_at == 40
    assert s.last_drum_clean == "2026-09-24T18:33:21"


def test_flatten_drum_clean_counter_absent_on_dryer():
    """The DV80 (2026-12-08) has `DrumCleanLog_Empty` and no WashingTimes."""
    s = appliance.flatten(with_options(DRYER_LINKS, ["DeviceType_0165", "DrumCleanLog_Empty"]))
    assert s.washes_since_drum_clean is None
    assert s.drum_clean_due_at is None
    assert s.last_drum_clean is None
    garbage = appliance.flatten(with_options(IDLE_LINKS, ["WashingTimes_x", "DrumCleanLog_"]))
    assert garbage.washes_since_drum_clean is None and garbage.last_drum_clean is None
