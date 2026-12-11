"""config/behavior-trees/pose6d_pick.xml: escalation chain when nothing can be grasped."""
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).parents[4]
TREE = ROOT / "config/behavior-trees/pose6d_pick.xml"
CAPTURE = "25.99,28.98,105.06,5.48,38.98,-13.19"


def _trees():
    return {bt.attrib["ID"]: bt for bt in ET.parse(TREE).getroot().findall("BehaviorTree")}


def _detects(tree):
    return list(tree.iter("DetectPose6dTarget"))


def test_three_viewpoints_each_with_its_own_seen_flag_and_the_fault_flag():
    detects = _detects(_trees()["FindTarget"])
    assert [d.attrib["objects_seen"] for d in detects] == ["{seen_default}", "{seen_left}", "{seen_right}"]
    assert all(d.attrib["fault"] == "{policy_fault}" for d in detects)
    assert all(d.attrib["screening_profiles"] == "strict,relaxed" for d in detects)
    assert [d.attrib.get("plan_nudge", "false") for d in detects] == ["true", "false", "false"]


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


def test_nudge_closes_the_jaws_pushes_slowly_and_stops_the_run_if_a_motion_fails():
    nudge = _trees()["NudgePile"]
    ok, failed = list(nudge.find("Fallback"))
    tags = [(c.tag, c.attrib.get("name")) for c in ok]
    assert tags[:2] == [("MoveJ", "nudge_from_capture"), ("GripperOpenTo", "close_for_nudge")]
    assert ok.find("GripperOpenTo").attrib["opening_m"] == "0.001"
    moves = [c for c in ok if c.tag == "MoveL"]
    assert [m.attrib["pose"] for m in moves] == ["{nudge_down_pose}", "{nudge_end_pose}", "{nudge_up_pose}"]
    assert all(m.attrib["velocity_percent"] == "5" for m in moves)
    assert any(c.tag == "SetBool" and c.attrib == {"key": "policy_fault", "value": "true"} for c in failed)


def test_belt_empty_only_without_a_fault_and_with_nothing_seen():
    end = _trees()["FindTarget"].find(".//Sequence[@name='nothing_to_pick']")
    why = end.find(".//Sequence[@name='belt_is_empty']")
    checks = [c.attrib for c in why if c.tag == "CheckBool"]
    assert checks[0] == {"key": "policy_fault", "expected": "false"}
    assert {"key": "seen_default", "expected": "false"} in checks and {"key": "seen_right", "expected": "false"} in checks
    main = _trees()["MainTree"]
    top = main.find("Sequence/Fallback")
    assert top[-1].attrib == {"name": "belt_empty", "key": "belt_empty", "expected": "true"}


def test_the_search_starts_and_ends_at_the_capture_pose():
    find = _trees()["FindTarget"]
    assert find.find(".//MoveJ[@name='view_default_pose']").attrib["joint_degrees"] == CAPTURE
    assert find.find(".//MoveJ[@name='capture_after_search']").attrib["joint_degrees"] == CAPTURE
