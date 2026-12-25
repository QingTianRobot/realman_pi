"""config/behavior-trees/pose6d_pick.xml: escalation chain when nothing can be grasped."""
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).parents[4]
TREE = ROOT / "config/behavior-trees/pose6d_pick.xml"
CAPTURE = "40.35,29.55,98.97,-4.26,50.20,-118.80"
PREVIOUS = "25.99,28.98,105.06,5.48,38.98,-13.19"


def _trees():
    return {bt.attrib["ID"]: bt for bt in ET.parse(TREE).getroot().findall("BehaviorTree")}


def _pick():
    return _trees()["PickOne"]


def _detects(tree):
    return list(tree.iter("DetectPose6dTarget"))


def test_four_viewpoints_each_with_its_own_seen_flag_and_the_fault_flag():
    detects = _detects(_trees()["FindTarget"])
    assert [d.attrib["objects_seen"] for d in detects] == ["{seen_default}", "{seen_previous}", "{seen_left}",
                                                           "{seen_right}"]
    assert all(d.attrib["fault"] == "{policy_fault}" for d in detects)
    assert all(d.attrib["screening_profiles"] == "strict,relaxed" for d in detects)
    assert [d.attrib.get("plan_nudge", "false") for d in detects] == ["true", "false", "false", "false"]


def test_all_detect_leaves_require_a_drop_pose():
    """Every DetectPose6dTarget in pose6d_pick.xml must have require_drop_pose="true" so a profile
    without drop_joint_degrees fails early (no_drop_pose) instead of silently moving to an empty pose."""
    detects = _detects(_trees()["FindTarget"])
    assert all(d.attrib.get("require_drop_pose") == "true" for d in detects), (
        [d.attrib["name"] for d in detects if d.attrib.get("require_drop_pose") != "true"])


def test_only_detect_default_has_nudge_ports():
    """detect_left and detect_right must not remap any nudge_* port: unremapped setOutput calls
    would otherwise resolve to the shared blackboard keys and silently erase detect_default's plan."""
    detects = _detects(_trees()["FindTarget"])
    nudge_attrs = {"nudge_available", "nudge_executed", "nudge_transit_joint_degrees", "nudge_above_joint_degrees",
                   "nudge_down_pose", "nudge_end_pose", "nudge_up_pose"}
    for detect in detects[1:]:  # detect_previous, detect_left, detect_right
        assert nudge_attrs.isdisjoint(detect.attrib), (
            f"{detect.attrib.get('name')} must not have nudge_* attributes")


def test_every_viewpoint_is_guarded_by_the_fault_flag():
    views = _trees()["FindTarget"].find(".//Fallback[@name='viewpoints']")
    for view in views:
        assert view[0].tag == "CheckBool" and view[0].attrib == {"key": "policy_fault", "expected": "false"}


def test_at_most_three_rounds_and_the_nudge_runs_only_when_planned():
    find = _trees()["FindTarget"]
    retry = find.find(".//Retry[@name='look_rounds']")
    assert retry.attrib["num_attempts"] == "3"
    gate = retry.find(".//Fallback[@name='nudge_if_planned']")
    assert gate[0].attrib == {"key": "nudge_available", "expected": "false"}
    assert gate[1].tag == "SubTree" and gate[1].attrib["ID"] == "NudgePile"


def test_viewpoints_start_overhead_then_the_previous_capture_pose_then_left_and_right():
    """2026-12-17: P (set by hand right above the pile) is the first look; the old capture pose is the second."""
    views = _trees()["FindTarget"].find(".//Fallback[@name='viewpoints']")
    moves = [(seq.attrib["name"], seq.find("MoveJ").attrib["name"], seq.find("MoveJ").attrib["joint_degrees"],
              seq.find("DetectPose6dTarget").attrib["name"]) for seq in views if seq.attrib["name"] != "mark_empty_round"]
    assert views[-1].attrib["name"] == "mark_empty_round"   # after every viewpoint failed
    assert moves == [
        ("view_default", "view_default_pose", CAPTURE, "detect_default"),
        ("view_previous", "view_previous_pose", PREVIOUS, "detect_previous"),
        ("view_left", "view_left_pose", "40.99,28.98,105.06,5.48,38.98,-13.19", "detect_left"),
        ("view_right", "view_right_pose", "10.99,28.98,105.06,5.48,38.98,-13.19", "detect_right"),
    ]
    plans = [d.attrib["name"] for d in _detects(_trees()["FindTarget"]) if d.attrib.get("plan_nudge") == "true"]
    assert plans == ["detect_default"]


def test_every_return_to_the_capture_pose_goes_to_p():
    moves = {m.attrib["name"]: m.attrib.get("joint_degrees") for m in ET.parse(TREE).getroot().iter("MoveJ")}
    for name in ("capture_back", "capture_after_drop", "capture_after_search", "nudge_from_capture",
                 "view_default_pose", "park_at_capture"):
        assert moves[name] == CAPTURE, name


def test_nudge_available_and_nudge_failed_reset_per_pick_attempt():
    """nudge_available and nudge_failed must be reset inside pick_attempt (not just at MainTree start)
    so a nudge plan from attempt N never bleeds into attempt N+1."""
    main = _trees()["MainTree"]
    attempt = _pick().find(".//Sequence[@name='pick_attempt']")
    set_bools = {c.attrib["key"]: c.attrib["value"] for c in attempt if c.tag == "SetBool"}
    assert set_bools.get("nudge_available") == "false", "nudge_available must be reset in pick_attempt"
    assert set_bools.get("nudge_failed") == "false", "nudge_failed must be reset in pick_attempt"
    # Also verify MainTree-level init (belt_empty row is unique to MainTree top-level sequence).
    top = main.find("Sequence[@name='pose6d_pick_run']")
    top_bools = {c.attrib["key"]: c.attrib["value"] for c in top if c.tag == "SetBool"}
    assert top_bools.get("nudge_available") == "false"
    assert top_bools.get("nudge_failed") == "false"


def test_nudge_closes_the_jaws_pushes_slowly_and_stops_the_run_if_a_motion_fails():
    nudge = _trees()["NudgePile"]
    ok, failed = list(nudge.find("Fallback"))
    assert ok[0].tag == "Parallel" and ok[0].attrib == {
        "name": "nudge_prepare_and_close", "success_count": "-1", "failure_count": "1"}
    par_children = [(c.tag, c.attrib.get("name")) for c in ok[0]]
    assert par_children == [("MoveJ", "nudge_from_capture"), ("GripperOpenTo", "close_for_nudge")]
    assert ok[0].find("GripperOpenTo").attrib["opening_m"] == "0.001"
    moves = [c for c in ok if c.tag == "MoveL"]
    # 2026-12-25: down fast to 30 mm above the push start at 30 %, the last 30 mm at 10 %, push at 15 %, back up at 30 %.
    assert [(m.attrib["name"], m.attrib["pose"], m.attrib.get("offset_tool_z_m"), m.attrib["velocity_percent"])
            for m in moves] == [("nudge_down_fast", "{nudge_down_pose}", "-0.03", "30"),
                                ("nudge_down", "{nudge_down_pose}", None, "10"),
                                ("nudge_push", "{nudge_end_pose}", None, "15"),
                                ("nudge_up", "{nudge_up_pose}", None, "30")]
    assert any(c.tag == "SetBool" and c.attrib == {"key": "policy_fault", "value": "true"} for c in failed)
    # nudge_failed=true must be set so nothing_to_pick can skip the capture return move.
    assert any(c.tag == "SetBool" and c.attrib == {"key": "nudge_failed", "value": "true"} for c in failed)


def test_capture_move_skipped_after_failed_nudge():
    """After a failed nudge the arm is stopped mid-push; moving to capture is unsafe.
    capture_or_stay must be a Fallback whose first child is CheckBool nudge_failed expected=true."""
    end = _trees()["FindTarget"].find(".//Sequence[@name='nothing_to_pick']")
    capture_fb = end.find("Fallback[@name='capture_or_stay']")
    assert capture_fb is not None, "nothing_to_pick must have a Fallback[@name='capture_or_stay']"
    guard, move = list(capture_fb)[:2]
    assert guard.tag == "CheckBool" and guard.attrib == {"key": "nudge_failed", "expected": "true"}
    assert move.tag == "MoveJ" and move.attrib.get("name") == "capture_after_search"
    assert move.attrib["joint_degrees"] == CAPTURE


def test_search_fault_classification_and_stopped_on_fault_in_nothing_to_pick():
    """nothing_to_pick must classify search_fault (a pre-existing policy_fault from the search),
    then end with stopped_on_fault → no_graspable_object → stop_search."""
    end = _trees()["FindTarget"].find(".//Sequence[@name='nothing_to_pick']")
    # classify_fault Fallback sets search_fault before the final SetBool policy_fault=true.
    classify_fb = end.find("Fallback[@name='classify_fault']")
    assert classify_fb is not None
    seq, fallback_set = list(classify_fb)
    assert seq.tag == "Sequence"
    checks = list(seq)
    assert checks[0].attrib == {"key": "policy_fault", "expected": "true"}
    assert checks[1].attrib == {"key": "search_fault", "value": "true"}
    assert fallback_set.attrib == {"key": "search_fault", "value": "false"}
    # Terminal sequence: stopped_on_fault → no_graspable_object → stop_search.
    children = list(end)
    names = [c.attrib.get("name") for c in children if c.tag == "CheckBool"]
    assert "stopped_on_fault" in names
    assert names.index("stopped_on_fault") < names.index("no_graspable_object") < names.index("stop_search")
    stopped = end.find("CheckBool[@name='stopped_on_fault']")
    assert stopped.attrib == {"name": "stopped_on_fault", "key": "search_fault", "expected": "false"}


def test_belt_empty_only_without_a_fault_and_with_nothing_seen():
    end = _trees()["FindTarget"].find(".//Sequence[@name='nothing_to_pick']")
    why = end.find(".//Sequence[@name='belt_is_empty']")
    checks = [c.attrib for c in why if c.tag == "CheckBool"]
    assert checks[0] == {"key": "policy_fault", "expected": "false"}
    assert {"key": "seen_default", "expected": "false"} in checks and {"key": "seen_right", "expected": "false"} in checks
    assert {"key": "seen_previous", "expected": "false"} in checks and {"key": "seen_left", "expected": "false"} in checks
    main = _trees()["MainTree"]
    top = main.find("Sequence/Fallback")
    assert top[-1].attrib == {"name": "belt_empty", "key": "belt_empty", "expected": "true"}
    resets = [s.attrib["key"] for s in _trees()["FindTarget"].find(".//Sequence[@name='look_round']")
              if s.tag == "SetBool"]
    assert resets == ["seen_default", "seen_previous", "seen_left", "seen_right"]


def test_the_search_starts_and_ends_at_the_capture_pose():
    find = _trees()["FindTarget"]
    assert find.find(".//MoveJ[@name='view_default_pose']").attrib["joint_degrees"] == CAPTURE
    assert find.find(".//MoveJ[@name='capture_after_search']").attrib["joint_degrees"] == CAPTURE


def test_fault_is_set_before_the_return_move_so_a_failed_return_still_ends_the_run():
    """A failed capture_after_search must not let RetryUnlessFault restart the search: belt_empty and
    search_fault are classified and policy_fault=true is set before capture_or_stay runs."""
    end = _trees()["FindTarget"].find(".//Sequence[@name='nothing_to_pick']")
    order = [c.attrib.get("name") or f"{c.tag}:{c.attrib.get('key')}={c.attrib.get('value')}" for c in end]
    assert order[:4] == ["why_nothing", "classify_fault", "SetBool:policy_fault=true", "capture_or_stay"]
    assert order[4:] == ["mark_no_graspable", "stopped_on_fault", "no_graspable_object", "stop_search"]


def test_a_failed_return_move_is_a_fault_not_an_empty_belt():
    """capture_or_stay: when the return MoveJ fails, belt_empty is withdrawn (no false SUCCESS with the arm
    away from the capture pose) and the end is stopped_on_fault."""
    end = _trees()["FindTarget"].find(".//Sequence[@name='nothing_to_pick']")
    failed = end.find("Fallback[@name='capture_or_stay']/Sequence[@name='capture_failed']")
    assert failed is not None
    sets = [c.attrib for c in failed if c.tag == "SetBool"]
    assert {"key": "belt_empty", "value": "false"} in sets and {"key": "search_fault", "value": "true"} in sets
    assert failed[-1].tag == "CheckBool"            # the branch itself fails


def test_a_viewpoint_counts_as_empty_only_after_its_detection_ran():
    """seen_* start true each round: a viewpoint whose MoveJ failed never ran its detection (which writes
    objects_seen=false first), so it cannot make the round look empty."""
    round_ = _trees()["FindTarget"].find(".//Sequence[@name='look_round']")
    inits = {c.attrib["key"]: c.attrib["value"] for c in round_ if c.tag == "SetBool"}
    assert inits == {"seen_default": "true", "seen_previous": "true", "seen_left": "true", "seen_right": "true"}


def test_only_an_executed_push_becomes_the_previous_direction():
    """NudgePile reports a finished push through nudge_executed; detect_default reads it (and resets it), so a
    plan that was never pushed does not steer the next direction. Reset per pick attempt."""
    trees = _trees()
    assert _detects(trees["FindTarget"])[0].attrib["nudge_executed"] == "{nudge_executed}"
    ok = trees["NudgePile"].find("Fallback/Sequence[@name='nudge']")
    assert ok[-1].attrib == {"key": "nudge_executed", "value": "true"}
    attempt = trees["PickOne"].find(".//Sequence[@name='pick_attempt']")
    assert {"key": "nudge_executed", "value": "false"} in [c.attrib for c in attempt if c.tag == "SetBool"]


GUARDED = {"transit", "prepare", "descend_fast", "descend", "lift_clear", "lift",
           "nudge_transit", "nudge_down_fast", "nudge_down", "nudge_push", "nudge_up",
           # return moves, guarded since the 2026-12-14 middle-column hit
           "transit_back", "capture_back", "capture_after_search", "nudge_from_capture",
           # the drop pose from the detection (2026-12-17)
           "drop_pose", "capture_after_drop",
           # the pick loop (2026-12-17): drop pose -> next transit, and P after the 30-pick cap
           "next_transit", "park_at_capture",
           # back to P before planning the push for a stuck object (2026-12-18)
           "push_view_pose"}
DROP_MOVES = {"transit_back", "drop_pose", "capture_after_drop", "park_at_capture"}   # 60 %, J2 limit 7500


def _all_moves():
    root = ET.parse(TREE).getroot()
    return [m for tag in ("MoveJ", "MoveL") for m in root.iter(tag)]


AT_THE_BELT = {"descend_fast", "descend", "nudge_down_fast", "nudge_down", "nudge_push"}


def test_moves_near_the_belt_carry_the_shared_current_limit_settings():
    main = _trees()["MainTree"]
    values = {}
    for key in ("current_limits_ma", "current_limits_belt_ma", "current_limits_drop_ma"):
        found = [c for c in main.iter("SetBlackboard") if c.attrib["output_key"] == key]
        assert len(found) == 1
        values[key] = [float(v) for v in found[0].attrib["value"].split(",")]
        assert len(values[key]) == 6
    # The belt limits are tighter on every joint.
    assert all(b < a for a, b in zip(values["current_limits_ma"], values["current_limits_belt_ma"]))
    guarded = {m.attrib["name"]: m.attrib["current_limits_ma"] for m in _all_moves() if "current_limits_ma" in m.attrib}
    assert set(guarded) == GUARDED
    for name, value in guarded.items():
        expected = ("{current_limits_belt_ma}" if name in AT_THE_BELT else
                    "{current_limits_drop_ma}" if name in DROP_MOVES else "{current_limits_ma}")
        assert value == expected, name
    # The drop limits differ only on J2 (7500 for the 60 % moves; 4647 mA at 40 % holding a plug, 2026-12-17).
    assert values["current_limits_drop_ma"] == [values["current_limits_ma"][0], 7500.0] + values["current_limits_ma"][2:]
    # Every guarded move stops after the shared short sustain (0.05 s) instead of the 0.2 s node default.
    # A literal: a SetBlackboard value is a string and the port reads a double (the dry run rejects the goal).
    assert all(m.attrib.get("current_sustain_sec") == "0.05" for m in _all_moves() if "current_limits_ma" in m.attrib)


def test_back_off_retries_with_a_wait_and_is_not_guarded():
    back_off = _pick().find(".//Sequence[@name='back_off']")
    retry = back_off.find("Retry[@name='back_off_up_retry']")
    up = retry.find(".//MoveL[@name='back_off_up']")
    assert "current_limits_ma" not in up.attrib
    assert up.attrib["velocity_percent"] == "10"
    delay = retry.find(".//Delay")
    assert delay is not None and retry.find(".//AlwaysFailure") is not None
    # Short waits (the driver rejects goals ~1.5 s after a current stop) but still about a minute in all.
    assert int(delay.attrib["delay_ms"]) <= 1000
    assert int(retry.attrib["num_attempts"]) * int(delay.attrib["delay_ms"]) >= 60000


def test_a_motion_failure_after_the_target_was_found_is_a_fault():
    attempt = _pick().find(".//Sequence[@name='pick_attempt']")
    stop = attempt.find("Fallback[@name='pick_or_stop']")
    names = [c.attrib.get("name") for c in stop.find("Sequence[@name='pick_motion']")]
    assert names[:2] == ["transit_and_open", "prepare"]
    assert names[-3:] == ["transit_back", "capture_if_not_held", "drop_if_held"]
    fault = stop.find("Sequence[@name='motion_fault']")
    assert fault[0].attrib == {"key": "policy_fault", "value": "true"}
    assert fault[1].attrib["name"] == "stopped_on_motion_fault"


def test_only_the_first_close_caps_the_squeeze_and_both_need_torque():
    checks = {c.attrib["name"]: c.attrib for c in _pick().iter("GripperCloseCheck")}
    assert checks["close_on_object"].get("max_squeeze_ratio") == "0.75"
    # The re-close after the lift squeezes further on a held object (2026-12-14: 8107 -> 8244 on torque).
    assert "max_squeeze_ratio" not in checks["still_held"]
    assert all(attrib.get("require_torque", "true") == "true" for attrib in checks.values())


def test_straight_moves_are_fast_except_the_last_30_mm_at_the_object():
    """2026-12-17: straight moves 30 % (lift_clear 20 %) except the 30 mm next to the object at 10 %;
    free-space MoveJ 40 % (nudge moves 25 %)."""
    pick = _pick().find(".//Sequence[@name='pick_and_hold']")
    moves = [(m.attrib["name"], m.attrib["pose"], m.attrib.get("offset_tool_z_m"), m.attrib.get("offset_z_m"),
              m.attrib["velocity_percent"]) for m in pick if m.tag == "MoveL"]
    assert moves == [
        ("descend_fast", "{grasp_pose}", "-0.03", None, "30"),
        ("descend", "{grasp_pose}", None, None, "10"),
        ("lift_clear", "{grasp_pose}", "-0.03", None, "20"),
        ("lift", "{prepare_pose}", None, None, "30"),
    ]
    # The grasp check closes right after the slow descend, and lift_clear comes straight after the close.
    names = [c.attrib.get("name") for c in pick]
    assert names[names.index("descend") + 1] == "close_on_object"
    assert names[names.index("close_on_object") + 1] == "lift_clear"
    speeds = {m.attrib["name"]: m.attrib["velocity_percent"] for m in ET.parse(TREE).getroot().iter("MoveJ")}
    fast_60 = DROP_MOVES | {"next_transit", "capture_after_search", "view_default_pose", "view_left_pose",
                            "view_right_pose", "view_previous_pose", "push_view_pose"}
    fast_40 = {"transit", "prepare", "capture_back", "nudge_from_capture", "nudge_transit"}
    assert {name: speeds[name] for name in fast_60} == {name: "60" for name in fast_60}
    assert {name: speeds[name] for name in fast_40} == {name: "40" for name in fast_40}
    assert set(speeds) == fast_60 | fast_40


def test_a_held_object_is_dropped_while_the_next_target_is_detected():
    """2026-12-17 pick loop: holding the object, transit_back -> Parallel(detect_next, wait for the photo -> drop
    pose -> release); without a next target the arm returns to P, with one it stays at the drop pose."""
    pick = _pick()
    assert not [c for c in _trees()["MainTree"].iter("SetBlackboard") if c.attrib["output_key"] == "drop_joint_degrees"]
    pick_motion = pick.find(".//Sequence[@name='pick_motion']")
    capture_if, drop_if = pick_motion[-2], pick_motion[-1]
    held, capture = list(capture_if)
    assert (held.attrib["key"], held.attrib["expected"], capture.attrib["name"]) == ("pose6d_pick_ok", "true", "capture_back")
    skip, drop = list(drop_if)
    assert (skip.attrib["key"], skip.attrib["expected"]) == ("pose6d_pick_ok", "false")
    assert [(c.tag, c.attrib.get("key"), c.attrib.get("value")) for c in drop[:2]] == [
        ("SetBool", "next_captured", "false"), ("SetBool", "next_done", "false")]
    parallel = drop.find("Parallel[@name='drop_and_look']")
    assert parallel.attrib == {"name": "drop_and_look", "success_count": "-1", "failure_count": "1"}
    look, drop_now = list(parallel)
    assert (look.attrib["name"], drop_now.attrib["name"]) == ("look_next", "drop_now")
    detect = look.find(".//DetectPose6dTarget")
    assert detect.attrib["name"] == "detect_next"
    assert detect.attrib["plan_start_joint_degrees"] == "{drop_joint_degrees}"
    assert detect.attrib["holding_object"] == "true"
    assert detect.attrib.get("plan_nudge", "false") == "false"
    assert detect.attrib["captured"] == "{next_captured}" and detect.attrib["fault"] == "{next_fault}"
    assert detect.attrib["screening_profiles"] == "strict,relaxed" and detect.attrib["require_drop_pose"] == "true"
    for port in ("object_position", "transit_joint_degrees", "prepare_joint_degrees", "prepare_pose", "grasp_pose",
                 "required_opening_m", "grasp_width_m", "drop_joint_degrees"):
        assert detect.attrib[port] == "{next_" + port + "}", port
    assert look[-1].attrib == {"key": "next_done", "value": "true"}
    wait = drop_now[0]
    assert wait.tag == "ForceSuccess" and wait[0].tag == "Retry"
    checks = [c.attrib for c in wait.iter("CheckBool")]
    assert checks == [{"key": "next_captured", "expected": "true"}, {"key": "next_done", "expected": "true"}]
    assert [(c.tag, c.attrib["name"]) for c in drop_now[1:]] == [("MoveJ", "drop_pose"), ("GripperOpenTo", "drop_release")]
    assert drop_now[1].attrib["joint_degrees"] == "{drop_joint_degrees}"
    no_next = drop.find("Fallback[@name='capture_if_no_next']")
    assert no_next[0].attrib == {"key": "have_next", "expected": "true"}
    assert no_next[1].attrib["name"] == "capture_after_drop" and no_next[1].attrib["joint_degrees"] == CAPTURE
    for found in _trees()["FindTarget"].iter("DetectPose6dTarget"):
        assert found.attrib.get("drop_joint_degrees") == "{drop_joint_degrees}", found.attrib["name"]


def test_wait_for_photo_bound_is_20_s_at_20_hz_with_no_delay():
    """wait_for_photo: Retry(400) over Fallback{CheckBool next_captured, CheckBool next_done, AlwaysFailure}.
    No Delay inside the Fallback: DelayNode returns RUNNING on its first tick, which would make each attempt
    cost 2-3 ticks (~100-150 ms at 20 Hz) and push the bound to ~40-60 s. Without it, one tick per attempt gives
    400 ticks ÷ 20 Hz ≈ 20 s. 20 Hz is the executor's default tick_rate_hz (src/realman_bt_executor_node.cpp
    declare_parameter default; bt-start passes no YAML override for pose6d_pick runs)."""
    retry = _trees()["PickOne"].find(".//Retry[@name='wait_for_photo']")
    assert retry.attrib["num_attempts"] == "400"
    fallback = retry[0]
    assert fallback.tag == "Fallback"
    # No Delay child anywhere inside wait_for_photo (would double the ticks per attempt).
    assert fallback.find(".//Delay") is None
    # The fallback's children: two CheckBool gates and AlwaysFailure to consume the attempt.
    assert [c.tag for c in fallback] == ["CheckBool", "CheckBool", "AlwaysFailure"]


def test_a_round_that_saw_nothing_ends_the_search():
    """2026-12-17: an empty belt used to be looked at for all 3 rounds (~20 s more). mark_empty_round sets
    empty_round only when no fault happened and every viewpoint ran its detection and saw nothing; the next
    round then fails at once, so nothing_to_pick sees the same empty flags and reports belt_empty."""
    find = _trees()["FindTarget"]
    search = find.find("Fallback/Sequence[@name='search']")
    assert search[0].attrib == {"key": "empty_round", "value": "false"}
    first = [c.attrib for c in find.find(".//Sequence[@name='look_round']")][:2]
    assert first[1] == {"name": "previous_round_saw_objects", "key": "empty_round", "expected": "false"}
    mark = find.find(".//Sequence[@name='mark_empty_round']")
    checks = [c.attrib for c in mark if c.tag == "CheckBool"]
    assert checks == [{"key": k, "expected": "false"} for k in
                      ("policy_fault", "seen_default", "seen_previous", "seen_left", "seen_right")]
    assert [c.tag for c in mark][-2:] == ["SetBool", "AlwaysFailure"]


import re

EXECUTOR = ROOT / "src/behavior/realman_bt/src/realman_bt_executor_node.cpp"


def _registered_node_types():
    return set(re.findall(r'registerNodeType<[^>]+>\("(\w+)"\)', EXECUTOR.read_text()))


def test_the_executor_registers_parallel_and_force_success():
    """The loop tree runs the next detection beside the drop (Parallel) and never lets the photo wait fail
    the drop (ForceSuccess)."""
    assert {"Parallel", "ForceSuccess"} <= _registered_node_types()


def test_the_executor_registers_every_node_the_pick_tree_uses():
    used = {node.tag for node in ET.parse(TREE).getroot().iter()} - {"root", "BehaviorTree", "SubTree"}
    assert used <= _registered_node_types(), sorted(used - _registered_node_types())


def test_the_run_repeats_one_pick_until_the_belt_is_empty_or_30_picks():
    main = _trees()["MainTree"]
    report = main.find(".//Fallback[@name='pick_or_report']")
    loop_and_park, belt = list(report)
    repeat = loop_and_park.find("Repeat[@name='pick_loop']")
    assert repeat.attrib["num_cycles"] == "30"
    assert [(c.tag, c.attrib.get("ID")) for c in repeat] == [("SubTree", "PickWithPush")]
    park = loop_and_park.find("Fallback[@name='park_after_cap']")
    assert park[0].attrib == {"key": "have_next", "expected": "false"}
    assert park[1].attrib["name"] == "park_at_capture" and park[1].attrib["joint_degrees"] == CAPTURE
    assert belt.attrib == {"name": "belt_empty", "key": "belt_empty", "expected": "true"}
    top = {c.attrib["key"]: c.attrib["value"] for c in main.find("Sequence[@name='pose6d_pick_run']") if c.tag == "SetBool"}
    assert top["have_next"] == "false"
    assert top["max_picks_reached"] == "false"


def test_max_picks_reached_is_logged_after_the_cap():
    """max_picks_reached: a SetBool (registered, always succeeds) placed after the Repeat(30) in
    pick_until_empty. It fires only when the safety cap is hit, so the run log distinguishes the
    30-pick cap from a belt-empty exit (belt_empty check in pick_or_report)."""
    main = _trees()["MainTree"]
    seq = main.find(".//Sequence[@name='pick_until_empty']")
    children = list(seq)
    # children[0] = Repeat, children[1] = SetBool max_picks_reached, children[2] = Fallback park_after_cap
    assert children[1].tag == "SetBool" and children[1].attrib["name"] == "max_picks_reached"
    assert children[1].attrib == {"name": "max_picks_reached", "key": "max_picks_reached", "value": "true"}


def test_failed_positions_reset_at_start_of_each_pick():
    """failed_positions is reset to "" before RetryUnlessFault in every PickOne so a position that
    backed off in pick N is not permanently skipped in pick N+1."""
    pick = _trees()["PickOne"]
    root = pick.find("Fallback[@name='pick_one_or_stuck']")[0]
    assert root.tag == "Sequence" and root.attrib.get("name") == "pick_one_reset"
    assert root[0].tag == "SetBlackboard" and root[0].attrib == {"output_key": "failed_positions", "value": ""}
    assert root[1].tag == "RetryUnlessFault" and root[1].attrib.get("name") == "pose6d_pick"


def test_a_next_target_is_used_once_and_moved_to_from_the_drop_pose():
    attempt = _pick().find(".//Sequence[@name='pick_attempt']")
    resets = {c.attrib["key"]: c.attrib["value"] for c in attempt if c.tag == "SetBool"}
    assert resets["next_used"] == "false" and resets["next_fault"] == "false"
    choose = attempt.find("Fallback[@name='target_or_search']")
    use, search = list(choose)
    assert use.attrib["name"] == "use_next_target" and (search.tag, search.attrib["ID"]) == ("SubTree", "FindTarget")
    assert use[0].attrib == {"key": "have_next", "expected": "true"}
    assert use[1].attrib == {"key": "have_next", "value": "false"}
    copies = {c.attrib["output_key"]: c.attrib["value"] for c in use if c.tag == "SetBlackboard"}
    assert copies == {k: "{next_" + k + "}" for k in ("transit_joint_degrees", "prepare_joint_degrees", "prepare_pose",
                                                     "grasp_pose", "required_opening_m", "grasp_width_m",
                                                     "drop_joint_degrees", "object_position")}
    assert use[-1].attrib == {"key": "next_used", "value": "true"}
    par = attempt.find(".//Sequence[@name='pick_motion']")[0]
    assert par.tag == "Parallel" and par.attrib["name"] == "transit_and_open"
    move_seq, open_node = list(par)
    assert move_seq.attrib["name"] == "move_to_transit" and open_node.attrib["name"] == "open_to_width"
    first, second = list(move_seq)
    assert first.attrib["name"] == "next_transit_if_used"
    assert first[0].attrib == {"key": "next_used", "expected": "false"}
    assert first[1].attrib["name"] == "next_transit" and first[1].attrib["joint_degrees"] == "{transit_joint_degrees}"
    assert second.attrib["name"] == "transit_if_not_used"
    assert second[0].attrib == {"key": "next_used", "expected": "true"}
    assert second[1].attrib["name"] == "transit" and second[1].attrib["joint_degrees"] == "{transit_joint_degrees}"


def test_a_failed_next_detection_ends_the_run_after_the_drop():
    attempt = _pick().find(".//Sequence[@name='pick_attempt']")
    names = [c.attrib.get("name") for c in attempt]
    assert names[-2:] == [None, "next_detection_ok"]   # CheckBool pose6d_pick_ok, then the fault check
    check = attempt.find("Fallback[@name='next_detection_ok']")
    assert check[0].attrib == {"key": "next_fault", "expected": "false"}
    assert [c.attrib for c in check[1]] == [{"key": "policy_fault", "value": "true"},
                                           {"name": "stopped_on_fault", "key": "policy_fault", "expected": "false"}]


def _named(node):
    return [c.attrib.get("name") or f"{c.tag}:{c.attrib.get('key') or c.attrib.get('ID')}" for c in node]


def test_a_stuck_object_is_pushed_and_picked_again_at_most_twice():
    """2026-12-18 (user decision): PickOne giving up without a fault marks the object stuck; PickWithPush then
    pushes the pile and runs PickOne again, at most 2 rounds; a fault keeps policy_fault and ends the rounds."""
    one = _trees()["PickWithPush"].find("Sequence[@name='one_object']")
    assert one[0].attrib == {"key": "object_stuck", "value": "false"}
    first, push = list(one.find("Fallback[@name='pick_or_push']"))
    assert (first.tag, first.attrib["ID"]) == ("SubTree", "PickOne")
    assert push[0].attrib == {"name": "object_stuck", "key": "object_stuck", "expected": "true"}
    rounds = push.find("RetryUnlessFault[@name='push_rounds']")
    assert rounds.attrib["num_attempts"] == "2"
    assert _named(rounds.find("Sequence[@name='push_round']")) == [
        "SetBool:object_stuck", "SetBool:policy_fault", "SubTree:PushStuckObject", "pick_after_push"]
    again, still = list(rounds.find(".//Fallback[@name='pick_after_push']"))
    assert (again.tag, again.attrib["ID"]) == ("SubTree", "PickOne")
    assert [c.attrib.get("key") for c in still][:2] == ["object_stuck", "policy_fault"]
    assert still[1].attrib["value"] == "false" and still[2].tag == "AlwaysFailure"


def test_pick_one_marks_the_object_stuck_only_without_a_fault():
    gave_up = _pick().find("Fallback[@name='pick_one_or_stuck']/Sequence[@name='object_stuck']")
    why = gave_up.find("Fallback[@name='why_stuck']")
    assert [c.attrib for c in why] == [
        {"name": "attempts_used_up", "key": "policy_fault", "expected": "false"},
        {"name": "nothing_graspable", "key": "no_graspable", "expected": "true"}]
    assert gave_up[1].attrib == {"key": "object_stuck", "value": "true"} and gave_up[2].tag == "AlwaysFailure"
    attempt = _pick().find(".//Sequence[@name='pick_attempt']")
    assert {c.attrib["key"]: c.attrib["value"] for c in attempt if c.tag == "SetBool"}["no_graspable"] == "false"


def test_no_graspable_is_set_only_without_a_search_fault_on_a_non_empty_belt():
    end = _trees()["FindTarget"].find(".//Sequence[@name='nothing_to_pick']")
    mark = end.find("Fallback[@name='mark_no_graspable']")
    names = _named(end)
    assert names.index("capture_or_stay") < names.index("mark_no_graspable") < names.index("stopped_on_fault")
    seq, otherwise = list(mark)
    assert [c.attrib for c in seq] == [{"key": "search_fault", "expected": "false"},
                                       {"key": "belt_empty", "expected": "false"},
                                       {"key": "no_graspable", "value": "true"}]
    assert otherwise.attrib == {"key": "no_graspable", "value": "false"}


def test_the_push_is_planned_fresh_at_p_with_the_failed_positions():
    push = _trees()["PushStuckObject"].find("Sequence[@name='push_stuck']")
    assert _named(push) == ["SetBool:push_needed", "SetBool:nudge_available", "have_push_plan", "push_if_needed"]
    plan = push.find(".//Sequence[@name='plan_push']")
    assert plan[0].attrib["name"] == "push_view_pose" and plan[0].attrib["joint_degrees"] == CAPTURE
    detect = plan.find(".//DetectPose6dTarget[@name='detect_push_plan']")
    assert detect.attrib["plan_nudge"] == "true" and detect.attrib["fault"] == "{policy_fault}"
    assert detect.attrib["avoid_positions"] == "{failed_positions}"
    assert detect.attrib["nudge_available"] == "{nudge_available}"
    found = plan.find(".//Sequence[@name='push_plan_found']")
    assert [c.attrib for c in found] == [{"key": "policy_fault", "expected": "false"},
                                         {"key": "nudge_available", "expected": "true"}]
    stop = push.find(".//Sequence[@name='no_push_plan']")
    assert stop[0].attrib == {"key": "policy_fault", "value": "true"}
    assert stop[1].attrib["name"] == "stopped_no_push_plan"
    skip, nudge = list(push.find("Fallback[@name='push_if_needed']"))
    assert skip.attrib == {"key": "push_needed", "expected": "false"}
    assert (nudge.tag, nudge.attrib["ID"]) == ("SubTree", "NudgePile")
