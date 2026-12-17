import math
from types import SimpleNamespace

import numpy as np
import pytest

from pose6d_perception.geometry import gripper_grasp_frame, jaw_closing_direction
from pose6d_perception.grasp_screening import (
    classify_wapr_results,
    rotate_about_local_z,
    screen_gripper_grasps,
    validate_grasp_selection_config,
    validate_gripper_config,
    weighted_joint_travel,
)

GRIPPER = {"max_opening_m": .09, "finger_depth_m": .04, "finger_thickness_m": .012, "clearance_m": .005,
           "closing_axis": "y"}
# Camera 1 m above the base origin looking straight down (camera +Z = base -Z).
BASE_CAMERA = np.array([[1., 0, 0, 0], [0, -1., 0, 0], [0, 0, -1., 1.], [0, 0, 0, 1.]])


def box_vertices(size_x, size_y, size_z, z_low=0.0):
    return np.array([[sx * size_x / 2, sy * size_y / 2, z_low + sz * size_z]
                     for sx in (-1, 1) for sy in (-1, 1) for sz in (0, 1)], dtype=np.float64)


def _screening_inputs():
    # The contact faces the camera 0.5 m away (outward normal = camera -Z); the body lies behind it.
    K = np.array([[100.0, 0.0, 40.0], [0.0, 100.0, 40.0], [0.0, 0.0, 1.0]])
    obs = {"depth_m": np.ones((80, 80), dtype=np.float32), "K": K, "T_base_camera": BASE_CAMERA.copy()}
    motion = {"prepare_distance_m": .04, "grasp_depth_m": .01,
              "T_grasp_tcp": np.eye(4), "workspace_m": [[-1., -1., 0.], [1., 1., 2.]],
              "collision_margin_m": .001, "tool_name": "tcpgrip"}
    collision = {"start_distance_m": .005, "end_distance_m": .1,
                 "minimum_cluster_pixels": 3, "minimum_observed_fraction": .8,
                 "maximum_roi_pixels": 100000, "depth_tolerance_m": .002}
    annotation = {"grasps": [{"grasp_id": "top", "status": "reliable",
                              "contact_region": {"center_obj": [0., 0., .5],
                                                 "normal_obj": [0., 0., -1.],
                                                 "tangent_ref_obj": [1., 0., 0.],
                                                 "radius_m": .005}}]}
    # 60 mm along object X, 20 mm along object Y, 30 mm deep behind the face at z = 0.5.
    vertices = box_vertices(.06, .02, .03, z_low=.5)
    return obs, motion, collision, annotation, vertices


def screen(obs, motion, collision, annotation, vertices, ik, gripper=GRIPPER, selection=None, **kwargs):
    return screen_gripper_grasps(
        obs, np.eye(4), annotation, vertices, motion_config=motion, gripper=gripper,
        collision_config=collision, ik_port=ik, T_flange_tcp=np.eye(4),
        joint_reference_degrees=[0.] * 6, joint_limits_degrees=([-180.] * 6, [180.] * 6),
        selection_config=selection or {}, **kwargs)


def reachable_ik(joints=None):
    return SimpleNamespace(solve_preferred=lambda *_args: {
        "checked": True, "reachable": True, "valid_solution_count": 1,
        "joint_solution_degrees": joints or [0.] * 6, "reason": None})


def never_ik():
    def fail(*_args):
        raise AssertionError("IK must not run")
    return SimpleNamespace(solve_preferred=fail)


def test_jaw_direction_is_the_narrow_side_within_finger_depth():
    region = {"center_obj": [0., 0., 0.], "normal_obj": [0., 0., -1.], "tangent_ref_obj": [1., 0., 0.]}
    direction, width = jaw_closing_direction(box_vertices(.06, .02, .03), region, .04)
    assert np.isclose(abs(direction[1]), 1.0) and np.isclose(width, .02)


def test_jaw_direction_ignores_vertices_deeper_than_the_fingers():
    region = {"center_obj": [0., 0., 0.], "normal_obj": [0., 0., -1.], "tangent_ref_obj": [1., 0., 0.]}
    # Narrow along X near the surface; a wide flange 50 mm down that the fingers never reach.
    vertices = np.vstack([box_vertices(.02, .06, .03), box_vertices(.2, .2, .01, z_low=.05)])
    direction, width = jaw_closing_direction(vertices, region, .04)
    assert np.isclose(abs(direction[0]), 1.0) and np.isclose(width, .02)


def test_jaw_direction_needs_vertices_near_the_contact():
    region = {"center_obj": [0., 0., 1.], "normal_obj": [0., 0., -1.], "tangent_ref_obj": [1., 0., 0.]}
    with pytest.raises(ValueError, match="finger depth"):
        jaw_closing_direction(box_vertices(.06, .02, .03), region, .04)


@pytest.mark.parametrize("axis, column", [("x", 0), ("y", 1)])
def test_grasp_frame_puts_the_configured_axis_on_the_closing_direction(axis, column):
    contact = np.eye(4)
    contact[:3, :3] = np.diag([1., -1., -1.])
    frame = gripper_grasp_frame(contact, [0., 1., 0.], axis)
    np.testing.assert_allclose(frame[:3, column], [0., 1., 0.], atol=1e-9)
    np.testing.assert_allclose(frame[:3, 2], contact[:3, 2])
    assert np.isclose(np.linalg.det(frame[:3, :3]), 1.0)


def test_gripper_config_is_validated():
    assert validate_gripper_config(GRIPPER)["clearance_m"] == .005
    with pytest.raises(ValueError, match="closing_axis"):
        validate_gripper_config({**GRIPPER, "closing_axis": "z"})
    with pytest.raises(ValueError, match="max_opening_m"):
        validate_gripper_config({**GRIPPER, "max_opening_m": -1})


def test_roll_preserves_origin_and_approach_axis():
    contact = np.eye(4)
    contact[:3, :3] = np.diag([1., -1., -1.])
    contact[:3, 3] = [.1, .2, .3]
    rolled = rotate_about_local_z(contact, 180)
    np.testing.assert_allclose(rolled[:3, 3], contact[:3, 3])
    np.testing.assert_allclose(rolled[:3, 2], contact[:3, 2])
    np.testing.assert_allclose(rolled[:3, 1], -contact[:3, 1], atol=1e-9)


def test_empty_annotation_and_missing_mesh_are_reported():
    obs, motion, collision, _, vertices = _screening_inputs()
    _, discarded = screen(obs, motion, collision, {"grasps": []}, vertices, never_ik())
    assert discarded == [{"grasp_id": "*", "status": "deprecated", "reason": "NO_GRASP_ANNOTATIONS"}]
    obs, motion, collision, annotation, _ = _screening_inputs()
    _, discarded = screen(obs, motion, collision, annotation, None, never_ik())
    assert discarded[0]["reason"] == "MESH_VERTICES_UNAVAILABLE"


def test_selection_config_defaults_to_sdk_equal_joint_weights():
    config = validate_grasp_selection_config()
    assert config["maximum_down_angle_deg"] == 60.
    assert config["joint_travel_weights"] == [1.] * 6
    assert weighted_joint_travel([10, 0, 0, 0, 0, 0], [0] * 6, [2, 1, 1, 1, 1, 1]) == 20.


def test_preferred_down_angle_is_optional_and_within_the_maximum():
    assert validate_grasp_selection_config()["preferred_down_angle_deg"] is None
    assert validate_grasp_selection_config({"maximum_down_angle_deg": 40, "preferred_down_angle_deg": 20}
                                           )["preferred_down_angle_deg"] == 20.
    for bad in (-1, 41, float("nan"), "20", True):
        with pytest.raises(ValueError, match="preferred_down_angle_deg"):
            validate_grasp_selection_config({"maximum_down_angle_deg": 40, "preferred_down_angle_deg": bad})


def test_wapr_reliability_classification_marks_low_poses_deprecated_first():
    source = [{"status": "ok", "within_group": 10.0},
              {"status": "ok", "within_group": 9.99}, {"status": "failed"}]
    classified = classify_wapr_results(source, 10.0)
    assert [item.get("selection_status") for item in classified] == [None, "deprecated", "failed"]
    assert classified[0]["pose_reliable"] is True
    assert classified[1]["selection_reason"] == "WITHIN_GROUP_BELOW_THRESHOLD"
    assert "pose_reliable" not in source[0]


def test_screening_tries_both_jaw_rolls_and_keeps_the_lower_travel():
    obs, motion, collision, annotation, vertices = _screening_inputs()
    obs["depth_m"][:] = 0.0  # no depth evidence: the corridor stays unknown and is kept
    answers = iter([[0.] * 6, [0., 9., 0., 0., 0., 0.], [0.] * 6, [0., 2., 0., 0., 0., 0.]])
    calls = []

    def solve(*args):
        calls.append(args[1])
        return {"checked": True, "reachable": True, "valid_solution_count": 1,
                "joint_solution_degrees": next(answers), "reason": None}

    grasps, discarded = screen(obs, motion, collision, annotation, vertices, SimpleNamespace(solve_preferred=solve),
                               base_frame="r/base_link")
    assert discarded == []
    assert len(calls) == 4  # two jaw rolls, each needs grasp and prepare IK
    best = grasps[0]
    assert best["roll_degrees"] == 180 and best["joint_travel_score_deg"] == pytest.approx(2.)
    assert best["grasp_collision"]["status"] == "unknown"
    assert np.isclose(best["object_width_m"], .02) and np.isclose(best["required_opening_m"], .03)
    grasp_tcp = np.asarray(best["T_camera_grasp_tcp"])
    # Approach along camera +Z (into the surface), TCP 10 mm below the face, jaws along object Y.
    np.testing.assert_allclose(grasp_tcp[:3, 2], [0, 0, 1], atol=1e-9)
    assert np.isclose(grasp_tcp[2, 3], .51)
    assert np.isclose(abs(grasp_tcp[1, 1]), 1.0)
    assert np.isclose(np.asarray(best["T_camera_prepare_tcp"])[2, 3], .46)
    assert best["tool_name"] == "tcpgrip" and set(best["tcp_targets"]) == {"frame", "grasp", "prepare"}


def test_object_wider_than_the_open_gripper_is_rejected_before_ik():
    obs, motion, collision, annotation, _ = _screening_inputs()
    grasps, discarded = screen(obs, motion, collision, annotation, box_vertices(.2, .1, .03, z_low=.5), never_ik())
    assert grasps == [] and discarded[0]["reason"] == "OBJECT_WIDER_THAN_GRIPPER"
    assert np.isclose(discarded[0]["object_width_m"], .1)


def test_down_angle_rejects_annotation_before_collision_or_ik():
    obs, motion, collision, annotation, vertices = _screening_inputs()
    angle = np.deg2rad(70.)
    annotation["grasps"][0]["contact_region"]["normal_obj"] = [np.sin(angle), 0., -np.cos(angle)]
    grasps, discarded = screen(obs, motion, collision, annotation, vertices, never_ik(),
                               selection={"maximum_down_angle_deg": 60., "joint_travel_weights": [1.] * 6})
    assert grasps == []
    assert discarded[0]["reason"] == "DOWN_ANGLE_EXCEEDED"
    assert discarded[0]["down_angle_deg"] > discarded[0]["maximum_down_angle_deg"] == 60.


def test_confirmed_collision_rejects_candidate_before_any_ik(monkeypatch):
    import pose6d_perception.grasp_screening as screening

    obs, motion, collision, annotation, vertices = _screening_inputs()
    corridors = []
    monkeypatch.setattr(screening, "check_grasp_path",
                        lambda _obs, _contact, _ik, corridor, _config: corridors.append(corridor)
                        or {"status": "collision", "reason": "hit"})
    grasps, discarded = screen(obs, motion, collision, annotation, vertices, never_ik())
    assert grasps == []
    assert discarded[0]["reason"] == "GRASP_PATH_COLLISION"
    assert discarded[0]["grasp_collision"]["reason"] == "hit"
    assert corridors == [{"diameter_m": pytest.approx(.09 + 2 * .012)}]


@pytest.mark.parametrize("checked,reason,expected", [
    (False, "SDK_UNAVAILABLE", "GRASP_CHECK_UNAVAILABLE"),
    (True, "SDK_NO_SOLUTION", "NO_ROLL_WITH_GRASP_AND_PREPARE_IK"),
])
def test_unknown_ik_is_distinct_from_confirmed_no_solution(checked, reason, expected):
    obs, motion, collision, annotation, vertices = _screening_inputs()
    obs["depth_m"][:] = 0
    ik = SimpleNamespace(solve_preferred=lambda *args: {"checked": checked, "reachable": False if checked else None,
                                                       "reason": reason})
    grasps, discarded = screen(obs, motion, collision, annotation, vertices, ik)
    assert not grasps and discarded[0]["reason"] == expected
    if expected == "NO_ROLL_WITH_GRASP_AND_PREPARE_IK":
        assert discarded[0]["roll_rejections"]["grasp_ik_unreachable_rolls"] == [0, 180]
    else:
        assert discarded[0]["check_failures"][0] == {"stage": "grasp_ik", "roll_degrees": 0,
                                                     "reason": "SDK_UNAVAILABLE"}


def test_a_rotated_tool_offset_is_applied_after_the_grasp_frame():
    obs, motion, collision, annotation, vertices = _screening_inputs()
    obs["depth_m"][:] = 0
    motion["T_grasp_tcp"] = {"xyz_m": [0, 0, 0], "rpy_rad": [0, 0, math.pi / 2]}
    grasps, _ = screen(obs, motion, collision, annotation, vertices, reachable_ik())
    tcp = np.asarray(grasps[0]["T_camera_grasp_tcp"])
    assert np.isclose(abs(tcp[1, 0]), 1.0)  # jaws (object Y) now lie along TCP X


def test_held_object_exclusion_defaults_to_8_cm_and_must_be_positive():
    assert validate_grasp_selection_config({})["held_object_exclusion_m"] == 0.08
    assert validate_grasp_selection_config({"held_object_exclusion_m": 0.05})["held_object_exclusion_m"] == 0.05
    for bad in (0, -0.01, float("nan"), "0.1"):
        with pytest.raises(ValueError, match="held_object_exclusion_m"):
            validate_grasp_selection_config({"held_object_exclusion_m": bad})
