import numpy as np
import pytest

from pose6d_grasp_tables.fixtures import hand_built_table
from pose6d_grasp_tables.table import read_table, write_table
from pose6d_perception.bin_check import validate_bin_config
from pose6d_perception.grasp_screening import validate_gripper_config, validate_grasp_selection_config
from pose6d_perception.ik import DriverIkPort
from pose6d_perception.scene_fixtures import BASE_CAMERA, K, object_box, pose, render
from pose6d_perception.table_screening import screen_table_grasps, select_table_candidate

GRIPPER = validate_gripper_config({"max_opening_m": .09, "finger_depth_m": .04, "finger_thickness_m": .012,
                                   "clearance_m": .005, "closing_axis": "y"})
MOTION = {"tool_name": "tcpgrip", "T_grasp_tcp": {"xyz_m": [0, 0, 0], "rpy_rad": [0, 0, 0]},
          "prepare_distance_m": .04, "workspace_m": [[-2, -2, -2], [2, 2, 2]], "collision_margin_m": .001}
COLLISION = {"start_distance_m": .01, "end_distance_m": .1, "depth_tolerance_m": .002, "minimum_cluster_pixels": 3,
             "minimum_observed_fraction": .8, "maximum_roi_pixels": 100000}
# The camera hangs 1 m above the base looking down (camera +Z = base -Z). The target's camera-facing face is
# 0.5 m in front of the camera with its frame aligned to the camera, so object +z is base down; it is 40 mm
# along x, 20 mm along y (the closing width) and 30 mm deep. The floor is far behind it unless a test moves it.
CAMERA_OBJECT = pose((0, 0, .5))
TARGET = (.04, .02, .03)


def scene(*extra, floor=.6):
    depth, labels = render([object_box(CAMERA_OBJECT, TARGET), *extra], floor_m=floor)
    return {"depth_m": depth, "K": K.copy(), "T_base_camera": BASE_CAMERA.copy()}, labels == 0


def obs():
    return scene()[0]


def top(z=.01):
    """Approach along object +z (base down), closing along object y, centre z below the camera-facing face."""
    grasp = np.eye(4)
    grasp[2, 3] = z
    return grasp


def side():
    """Approach along object +x: 90 deg from base down."""
    grasp = np.eye(4)
    grasp[:3, :3] = np.array([[0, 0, 1], [0, 1, 0], [-1, 0, 0]], dtype=float)
    grasp[:3, 3] = [-.02, 0, .01]
    return grasp


def tilted(degrees, z=.01):
    """Approach tilted about the closing axis (object y) by *degrees* from base down."""
    grasp = pose((0, 0, z), pitch_deg=degrees)
    return grasp


def table(tmp_path, poses, widths, scores, entry, offsets=None):
    grasps, meta = hand_built_table(poses, widths=widths, scores=scores, entry_depths=entry, pad_offsets=offsets)
    write_table(tmp_path / "t", grasps, meta)
    return read_table(tmp_path / "t")


class CountingIk:
    def __init__(self, answer=(True, 0, [1, 2, 3, 4, 5, 6], "ok")):
        self.calls = 0
        self.answer = answer
        self.port = DriverIkPort(self._solve)

    def _solve(self, position, quaternion, seed):
        self.calls += 1
        return self.answer


def screen(grasp_table, ik, check_limit=20, scene_=None, bin_config=None, min_width=0.0):
    observation, own = scene_ or scene()
    return screen_table_grasps(
        observation, CAMERA_OBJECT, grasp_table, motion_config=MOTION, gripper=GRIPPER, collision_config=COLLISION,
        ik_port=ik.port, T_flange_tcp=np.eye(4), joint_reference_degrees=[0] * 6,
        joint_limits_degrees=([-178.] * 6, [178.] * 6), selection_config=validate_grasp_selection_config({}),
        check_limit=check_limit, base_frame="r/base_link", self_mask=own, bin_config=bin_config, min_width=min_width)


def test_cheap_filters_count_their_reasons_and_the_good_grasp_passes(tmp_path):
    grasp_table = table(tmp_path, [top(), side(), top()], widths=[.085, .02, .02], scores=[.9, .8, .7],
                        entry=[.01, .01, .01])
    candidates, rejected, stats = screen(grasp_table, CountingIk())
    assert stats["grasps_total"] == 3 and stats["passed_cheap"] == 1
    assert stats["rejected_by"] == {"WIDTH_EXCEEDS_GRIPPER": 1, "DOWN_ANGLE_EXCEEDED": 1}
    assert [c["grasp_id"] for c in candidates] == ["t2"] and rejected == []
    assert stats["checked"][0]["status"] == "candidate"


def test_grasps_narrower_than_the_minimum_width_are_dropped(tmp_path):
    grasp_table = table(tmp_path, [top(), top()], widths=[.004, .02], scores=[.9, .8], entry=[.01, .01])
    candidates, _, stats = screen(grasp_table, CountingIk(), min_width=.008)
    assert stats["rejected_by"] == {"WIDTH_BELOW_MINIMUM": 1}
    assert [c["grasp_id"] for c in candidates] == ["t1"]


def test_frames_follow_the_table_pose_and_entry_depth(tmp_path):
    grasp_table = table(tmp_path, [top(.012)], widths=[.02], scores=[.9], entry=[.012])
    (best,), _, _ = screen(grasp_table, CountingIk())
    grasp_tcp = np.asarray(best["T_camera_grasp_tcp"])
    assert np.allclose(grasp_tcp, CAMERA_OBJECT @ top(.012))
    contact = np.asarray(best["T_camera_contact"])
    assert np.allclose(contact[:3, 3], [0, 0, .5])                      # entry point on the camera-facing face
    assert np.allclose(contact[:3, :3], grasp_tcp[:3, :3])
    assert np.allclose(np.asarray(best["T_camera_prepare_tcp"])[:3, 3], [0, 0, .46])
    assert np.allclose(best["normal_camera"], [0, 0, -1])
    assert np.allclose(best["closing_direction_camera"], [0, 1, 0])
    assert best["object_width_m"] == .02 and best["table_score"] == .9 and best["roll_degrees"] == 0
    assert best["grasp_ik"]["reachable"] and best["pregrasp_ik"]["reachable"]


def test_checking_stops_after_the_first_pass_when_scores_drop(tmp_path):
    grasp_table = table(tmp_path, [top()] * 3, widths=[.02] * 3, scores=[.9, .8, .7], entry=[.01] * 3)
    ik = CountingIk()
    candidates, _, stats = screen(grasp_table, ik)
    assert [c["grasp_id"] for c in candidates] == ["t0"] and ik.calls == 2 and len(stats["checked"]) == 1


def test_first_passing_grasp_wins_even_on_equal_scores(tmp_path):
    grasp_table = table(tmp_path, [top()] * 2, widths=[.02] * 2, scores=[.9, .9], entry=[.01] * 2)
    candidates, _, stats = screen(grasp_table, CountingIk())
    assert [c["grasp_id"] for c in candidates] == ["t0"] and len(stats["checked"]) == 1
    assert select_table_candidate(candidates)["grasp_id"] == "t0"


def test_check_limit_bounds_the_ik_calls_and_a_summary_row_explains(tmp_path):
    grasp_table = table(tmp_path, [top()] * 5, widths=[.02] * 5, scores=[.9, .8, .7, .6, .5], entry=[.01] * 5)
    ik = CountingIk((False, 1, [], "no solution"))
    candidates, rejected, stats = screen(grasp_table, ik, check_limit=2)
    assert candidates == [] and ik.calls == 2 * 5     # per grasp: the capture seed + 4 fallback seeds
    assert [r["reason"] for r in rejected] == ["GRASP_IK_UNREACHABLE", "GRASP_IK_UNREACHABLE", "TABLE_FILTERED"]
    assert rejected[-1]["grasps_total"] == 5 and rejected[-1]["checked"] == 2


def test_ik_service_down_is_check_unavailable(tmp_path):
    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01])
    ik = CountingIk((False, -3, [], "timeout"))
    _, rejected, _ = screen(grasp_table, ik)
    assert rejected[0]["reason"] == "GRASP_CHECK_UNAVAILABLE" and rejected[0]["check_errors"]
    assert rejected[0]["check_failures"][0]["stage"] == "grasp_ik"


def test_neighbour_in_the_finger_path_rejects_before_ik(tmp_path):
    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01])
    neighbour = object_box(pose((0, .03, .49)), (.06, .02, .04))
    ik = CountingIk()
    _, rejected, stats = screen(grasp_table, ik, scene_=scene(neighbour))
    assert rejected[0]["reason"] == "GRASP_PATH_COLLISION" and rejected[0]["part"] == "finger" and ik.calls == 0
    assert stats["checked"][0]["reason"] == "GRASP_PATH_COLLISION" and stats["checked"][0]["part"] == "finger"
    assert stats["rejected_by"]["GRASP_PATH_COLLISION:finger"] == 1


def test_missing_base_transform(tmp_path):
    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01])
    observation = obs()
    observation["T_base_camera"] = None
    _, rejected, _ = screen_table_grasps(
        observation, CAMERA_OBJECT, grasp_table, motion_config=MOTION, gripper=GRIPPER, collision_config=COLLISION,
        ik_port=CountingIk().port, T_flange_tcp=np.eye(4), joint_reference_degrees=[0] * 6,
        joint_limits_degrees=([-178.] * 6, [178.] * 6), selection_config=validate_grasp_selection_config({}),
        check_limit=20)
    assert rejected[0]["reason"] == "MISSING_BASE_CAMERA"


def test_closing_axis_x_raises_value_error(tmp_path):
    """screen_table_grasps must raise ValueError when gripper.closing_axis is not 'y'."""
    from pose6d_perception.grasp_screening import validate_gripper_config
    gripper_x = validate_gripper_config({"max_opening_m": .09, "finger_depth_m": .04,
                                         "finger_thickness_m": .012, "clearance_m": .005,
                                         "closing_axis": "x"})
    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01])
    with pytest.raises(ValueError, match="closing_axis"):
        screen_table_grasps(
            obs(), CAMERA_OBJECT, grasp_table, motion_config=MOTION, gripper=gripper_x,
            collision_config=COLLISION, ik_port=CountingIk().port, T_flange_tcp=np.eye(4),
            joint_reference_degrees=[0] * 6, joint_limits_degrees=([-178.] * 6, [178.] * 6),
            selection_config=validate_grasp_selection_config({}), check_limit=20)


def test_fingertips_on_the_floor_fall_back_to_the_offset_row(tmp_path):
    grasp_table = table(tmp_path, [top()] * 2, widths=[.02] * 2, scores=[.9, .84], entry=[.01] * 2, offsets=[0, .02])
    (best,), rejected, stats = screen(grasp_table, CountingIk(), scene_=scene(floor=.53))
    assert rejected[0]["reason"] == "GRASP_PATH_COLLISION" and best["grasp_id"] == "t1" and best["pad_offset_m"] == .02
    assert np.isclose(np.asarray(best["T_camera_grasp_tcp"])[2, 3], .49)       # G .51 moved back 20 mm
    assert np.isclose(np.asarray(best["T_camera_prepare_tcp"])[2, 3], .44)
    assert np.allclose(best["T_camera_grasp"], CAMERA_OBJECT @ top())


def test_near_vertical_grasps_are_checked_before_higher_scoring_tilted_ones(tmp_path):
    grasp_table = table(tmp_path, [tilted(25), tilted(5)], widths=[.02] * 2, scores=[.9, .8], entry=[.01] * 2)
    (best,), _, stats = screen(grasp_table, CountingIk())
    assert best["grasp_id"] == "t1" and stats["checked"][0]["grasp_id"] == "t1"


def test_missing_depth_is_unobserved(tmp_path):
    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01])
    observation, own = scene()
    observation["depth_m"][~own] = 0
    _, rejected, stats = screen(grasp_table, CountingIk(), scene_=(observation, own))
    assert rejected[0]["reason"] == "DEPTH_MISSING_OR_OCCLUDED"
    assert stats["rejected_by"]["DEPTH_MISSING_OR_OCCLUDED"] == 1


def test_bin_wall_beside_the_jaws_rejects(tmp_path):
    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01], offsets=[.02])
    # base frame: the target's face is at base z .5, its body down to .47; the bin floor sits lower at .44
    near_wall = validate_bin_config({"pose_base": {"x": -.13, "y": 0, "z": .44, "yaw_deg": 0},
                                     "inner_size_m": [.30, .20, .05], "wall_thickness_m": .01}, "t")
    _, rejected, stats = screen(grasp_table, CountingIk(), bin_config=near_wall)
    assert rejected[0]["reason"] == "BIN_COLLISION" and rejected[0]["wall"] == "wall_x_pos"
    assert stats["rejected_by"]["BIN_COLLISION:wall_x_pos"] == 1
    centred = {**near_wall, "pose_base": {**near_wall["pose_base"], "x": 0.0}}
    (best,), _, _ = screen(grasp_table, CountingIk(), bin_config=centred)
    assert best["bin"]["status"] == "clear"


def test_manual_grasps_are_checked_before_better_automatic_ones(tmp_path):
    grasps, meta = hand_built_table([tilted(25), tilted(5)], widths=[.02] * 2, scores=[.5, .9],
                                    entry_depths=[.01] * 2)
    grasps["stage"] = np.array(["manual", "antipodal"], dtype="<U16")
    write_table(tmp_path / "t", grasps, meta)
    (best,), _, stats = screen(read_table(tmp_path / "t"), CountingIk())
    assert best["grasp_id"] == "t0" and stats["checked"][0]["grasp_id"] == "t0"


def test_a_sweep_cache_re_judges_stored_measurements_without_new_ray_tests(tmp_path, monkeypatch):
    import pose6d_perception.table_screening as ts

    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01])
    neighbour = object_box(pose((0, .03, .49)), (.06, .02, .04))
    observation, own = scene(neighbour)
    measured = []
    real = ts.measure_sweep
    monkeypatch.setattr(ts, "measure_sweep", lambda *args, **kwargs: measured.append(1) or real(*args, **kwargs))
    cache = {}

    def run(collision):
        return screen_table_grasps(
            observation, CAMERA_OBJECT, grasp_table, motion_config=MOTION, gripper=GRIPPER, collision_config=collision,
            ik_port=CountingIk().port, T_flange_tcp=np.eye(4), joint_reference_degrees=[0] * 6,
            joint_limits_degrees=([-178.] * 6, [178.] * 6), selection_config=validate_grasp_selection_config({}),
            check_limit=20, base_frame="r/base_link", self_mask=own, sweep_cache=cache)

    strict, _, _ = run(COLLISION)
    assert strict == [] and len(measured) == 1
    relaxed, _, _ = run({**COLLISION, "minimum_cluster_pixels": 10 ** 6})
    assert len(relaxed) == 1 and len(measured) == 1            # same depth settings: no new ray test
    run({**COLLISION, "depth_tolerance_m": .01})
    assert len(measured) == 2                                  # a depth-side setting changed: measured again


def _rolled(grasp):
    """The same grasp turned 180 deg about its approach axis (+z): closing axis reversed."""
    twin = np.array(grasp, dtype=float)
    twin[:3, :2] *= -1
    return twin


class WristIk:
    """J6 160 deg for the first orientation it is asked about, ``other_j6`` for any other (None: unreachable)."""

    def __init__(self, other_j6=10.0):
        self.first = None
        self.other_j6 = other_j6
        self.port = DriverIkPort(self._solve)

    def _solve(self, position, quaternion, seed):
        q = tuple(np.round(np.asarray(quaternion, dtype=float), 6))
        if self.first is None:
            self.first = q
        if q == self.first:
            return True, 0, [0, 0, 0, 0, 0, 160.0], "ok"
        if self.other_j6 is None:
            return False, 1, [], "no solution"
        return True, 0, [0, 0, 0, 0, 0, self.other_j6], "ok"


def test_the_roll_twin_with_less_wrist_turn_wins(tmp_path):
    """2026-12-17: the 0 and 180 deg rolls of a grasp score the same; the first listed used to win even when it
    turned the wrist 160 deg and its twin about 10."""
    grasp_table = table(tmp_path, [top(), _rolled(top())], widths=[.02] * 2, scores=[.9] * 2, entry=[.01] * 2)
    candidates, _, _ = screen(grasp_table, WristIk(other_j6=10.0))
    assert len(candidates) == 1
    best = candidates[0]
    assert best["grasp_id"] == "t1"
    assert best["pregrasp_ik"]["joint_solution_degrees"][5] == pytest.approx(10.0)
    assert np.allclose(np.asarray(best["T_camera_grasp"])[:3, 1], -np.asarray(
        screen(grasp_table, WristIk(other_j6=170.0))[0][0]["T_camera_grasp"])[:3, 1])


def test_the_first_roll_stays_when_its_twin_turns_more_or_fails(tmp_path):
    grasp_table = table(tmp_path, [top(), _rolled(top())], widths=[.02] * 2, scores=[.9] * 2, entry=[.01] * 2)
    for ik in (WristIk(other_j6=170.0), WristIk(other_j6=None)):
        candidates, _, _ = screen(grasp_table, ik)
        assert [c["grasp_id"] for c in candidates] == ["t0"]
