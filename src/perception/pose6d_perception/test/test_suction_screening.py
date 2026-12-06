import numpy as np
import pytest

from pose6d_perception.suction_screening import (
    classify_wapr_results,
    rotate_contact_about_local_z,
    screen_suction_grasps,
    validate_suction_selection_config,
    weighted_joint_travel,
)


def _screening_inputs():
    K = np.array([[100.0, 0.0, 40.0], [0.0, 100.0, 40.0], [0.0, 0.0, 1.0]])
    obs = {"depth_m": np.ones((80, 80), dtype=np.float32), "K": K,
           "T_base_camera": np.eye(4)}
    motion = {"prepare_distance_m": .04, "contact_offset_m": 0.0,
              "T_contact_tcp": np.eye(4), "workspace_m": [[-1., -1., 0.], [1., 1., 2.]],
              "collision_margin_m": .001, "tool_name": "tcpsuck"}
    suction = {"cup_diameter_m": .01, "body_radius_m": .005, "body_length_m": .01}
    collision = {"start_distance_m": .005, "end_distance_m": .1,
                 "minimum_cluster_pixels": 3, "minimum_observed_fraction": .8,
                 "maximum_roi_pixels": 100000, "depth_tolerance_m": .002}
    annotation = {"grasps": [{"grasp_id": "top", "status": "reliable",
                                "contact_region": {"center_obj": [0., 0., .5],
                                                   "normal_obj": [0., 0., 1.],
                                                   "tangent_ref_obj": [1., 0., 0.],
                                                   "radius_m": .005}}]}
    return obs, motion, suction, collision, annotation


def test_roll_generation_preserves_contact_origin_and_suction_axis():
    contact = np.eye(4)
    contact[:3, :3] = np.diag([1., -1., -1.])
    contact[:3, 3] = [.1, .2, .3]

    rolled = rotate_contact_about_local_z(contact, 90)

    np.testing.assert_allclose(rolled[:3, 3], contact[:3, 3])
    np.testing.assert_allclose(rolled[:3, 2], contact[:3, 2])
    np.testing.assert_allclose(rolled[:3, :3].T @ rolled[:3, :3], np.eye(3), atol=1e-8)


def test_empty_suction_annotation_is_reported_as_the_rejected_stage():
    obs, motion, suction, collision, _ = _screening_inputs()
    _, discarded = screen_suction_grasps(
        obs, np.eye(4), {"grasps": []}, motion_config=motion, suction=suction,
        collision_config=collision, ik_port=object(), T_flange_tcp=np.eye(4),
        joint_reference_degrees=[0.] * 6, joint_limits_degrees=([-180.] * 6, [180.] * 6),
        selection_config={})
    assert discarded == [{"grasp_id": "*", "status": "deprecated", "reason": "NO_SUCTION_ANNOTATIONS"}]


def test_selection_config_defaults_to_sdk_equal_joint_weights():
    config = validate_suction_selection_config()
    assert config["maximum_down_angle_deg"] == 60.
    assert config["joint_travel_weights"] == [1.] * 6
    assert weighted_joint_travel([10, 0, 0, 0, 0, 0], [0] * 6, [2, 1, 1, 1, 1, 1]) == 20.


def test_wapr_reliability_classification_marks_low_poses_deprecated_first():
    source = [{"status": "ok", "within_group": 10.0},
              {"status": "ok", "within_group": 9.99}, {"status": "failed"}]

    classified = classify_wapr_results(source, 10.0)

    assert [item.get("selection_status") for item in classified] == [None, "deprecated", "failed"]
    assert classified[0]["pose_reliable"] is True
    assert classified[1]["selection_reason"] == "WITHIN_GROUP_BELOW_THRESHOLD"
    assert "pose_reliable" not in source[0]


def test_screening_checks_eight_rolls_and_keeps_unknown_collision_marked():
    obs, motion, suction, collision, annotation = _screening_inputs()
    obs["depth_m"][:] = 0.0

    class FakeIk:
        calls = 0

        def solve_preferred(self, *_args):
            self.calls += 1
            joints = [0.] * 6
            if self.calls % 2 == 0:
                joints = [
                    [2., 0., 0., 0., 0., 0.], [0., 3., 0., 0., 0., 0.],
                    [1., 0., 0., 0., 0., 0.], [0., 4., 0., 0., 0., 0.],
                    [0., 5., 0., 0., 0., 0.], [0., 6., 0., 0., 0., 0.],
                    [0., 7., 0., 0., 0., 0.], [0., 8., 0., 0., 0., 0.],
                ][self.calls // 2 - 1]
            return {"checked": True, "reachable": True, "valid_solution_count": 1,
                    "joint_solution_degrees": joints, "reason": None}

    ik = FakeIk()
    grasps, discarded = screen_suction_grasps(
        obs, np.eye(4), annotation, motion_config=motion, suction=suction,
        collision_config=collision, ik_port=ik, T_flange_tcp=np.eye(4),
        joint_reference_degrees=[0.] * 6,
        joint_limits_degrees=([-180.] * 6, [180.] * 6),
        selection_config={"maximum_down_angle_deg": 60.,
                          "joint_travel_weights": [10., 1., 1., 1., 1., 1.]},
        base_frame="r/base_link")

    assert discarded == []
    assert len(grasps) == 1
    assert ik.calls == 16  # Eight local-Z rolls, each needs contact and prepare IK.
    assert grasps[0]["roll_degrees"] == 45
    # Roll 90 has less unweighted travel (1 degree), but roll 45 wins under weights [10, 1, ...].
    assert grasps[0]["joint_travel_score_deg"] == pytest.approx(3.)
    assert grasps[0]["suction_collision"]["status"] == "unknown"
    assert grasps[0]["workspace_valid"] is True


def test_down_angle_rejects_annotation_before_collision_or_ik():
    obs, motion, suction, collision, annotation = _screening_inputs()
    angle = np.deg2rad(70.)
    annotation["grasps"][0]["contact_region"]["normal_obj"] = [np.sin(angle), 0., np.cos(angle)]

    class NeverIk:
        def solve_preferred(self, *_args):
            raise AssertionError("IK must not run after the angle gate rejects the candidate")

    grasps, discarded = screen_suction_grasps(
        obs, np.eye(4), annotation, motion_config=motion, suction=suction,
        collision_config=collision, ik_port=NeverIk(), T_flange_tcp=np.eye(4),
        joint_reference_degrees=[0.] * 6,
        joint_limits_degrees=([-180.] * 6, [180.] * 6),
        selection_config={"maximum_down_angle_deg": 60., "joint_travel_weights": [1.] * 6})

    assert grasps == []
    assert discarded[0]["reason"] == "DOWN_ANGLE_EXCEEDED"
    assert discarded[0]["down_angle_deg"] > discarded[0]["maximum_down_angle_deg"] == 60.


def test_confirmed_collision_rejects_candidate_before_any_ik(monkeypatch):
    import pose6d_perception.suction_screening as screening

    obs, motion, suction, collision, annotation = _screening_inputs()
    monkeypatch.setattr(screening, "check_suction_path",
                        lambda *_args: {"status": "collision", "reason": "hit"})

    class NeverIk:
        def solve_preferred(self, *_args):
            raise AssertionError("IK must not run after a confirmed collision")

    grasps, discarded = screening.screen_suction_grasps(
        obs, np.eye(4), annotation, motion_config=motion, suction=suction,
        collision_config=collision, ik_port=NeverIk(), T_flange_tcp=np.eye(4),
        joint_reference_degrees=[0.] * 6,
        joint_limits_degrees=([-180.] * 6, [180.] * 6),
        selection_config={"maximum_down_angle_deg": 60., "joint_travel_weights": [1.] * 6})

    assert grasps == []
    assert discarded[0]["reason"] == "SUCTION_PATH_COLLISION"
    assert discarded[0]["suction_collision"]["reason"] == "hit"


@pytest.mark.parametrize("checked,reason,expected", [
    (False, "SDK_UNAVAILABLE", "SUCTION_CHECK_UNAVAILABLE"),
    (False, "SDK_ERROR", "SUCTION_CHECK_UNAVAILABLE"),
    (True, "SDK_NO_SOLUTION", "NO_ROLL_WITH_CONTACT_AND_PREPARE_IK"),
])
def test_unknown_ik_is_distinct_from_confirmed_no_solution(checked, reason, expected):
    obs, motion, suction, collision, annotation = _screening_inputs()
    obs["depth_m"][:] = 0
    from types import SimpleNamespace
    ik = SimpleNamespace(solve_preferred=lambda *args: {"checked": checked, "reachable": False if checked else None,
                                                       "reason": reason})
    grasps, discarded = screen_suction_grasps(
        obs, np.eye(4), annotation, motion_config=motion, suction=suction,
        collision_config=collision, ik_port=ik, T_flange_tcp=np.eye(4),
        joint_reference_degrees=[0.] * 6, joint_limits_degrees=([-180.] * 6, [180.] * 6),
        selection_config={})
    assert not grasps and discarded[0]["reason"] == expected
    if expected == "NO_ROLL_WITH_CONTACT_AND_PREPARE_IK":
        assert discarded[0]["roll_rejections"]["contact_ik_unreachable_rolls"] == list(range(0, 360, 45))


def test_unavailable_ik_reports_which_roll_and_endpoint_check_failed():
    obs, motion, suction, collision, annotation = _screening_inputs()
    obs["depth_m"][:] = 0
    calls = 0
    roll_index = 0
    checking_prepare = False

    class FakeIk:
        def solve_preferred(self, *_args):
            nonlocal calls, roll_index, checking_prepare
            calls += 1
            roll_degrees = roll_index * 45
            if not checking_prepare and roll_degrees % 90 == 45:
                checking_prepare = True
                return {"checked": True, "reachable": True}
            if checking_prepare:
                checking_prepare = False
                roll_index += 1
                stage = "PREPARE"
            else:
                roll_index += 1
                stage = "CONTACT"
            return {"checked": False, "reachable": None, "reason": f"{stage}_SDK_UNAVAILABLE"}

    _, discarded = screen_suction_grasps(
        obs, np.eye(4), annotation, motion_config=motion, suction=suction,
        collision_config=collision, ik_port=FakeIk(), T_flange_tcp=np.eye(4),
        joint_reference_degrees=[0.] * 6, joint_limits_degrees=([-180.] * 6, [180.] * 6),
        selection_config={})

    assert discarded[0]["reason"] == "SUCTION_CHECK_UNAVAILABLE"
    failures = discarded[0]["check_failures"]
    assert failures[0] == {"stage": "contact_ik", "roll_degrees": 0, "reason": "CONTACT_SDK_UNAVAILABLE"}
    assert failures[1] == {"stage": "prepare_ik", "roll_degrees": 45, "reason": "PREPARE_SDK_UNAVAILABLE"}
    assert discarded[0]["roll_rejections"]["prepare_workspace_invalid_rolls"] == []
