import numpy as np

from pose6d_perception.arm_clearance import ArmScene, tcp_position
from pose6d_perception.frames import from_pose
from pose6d_perception.motion_plan import MotionPlanner
from test_arm_clearance import DH, LAYOUT, R_PARKED, START, config

LIMITS = ([-178, -130, -135, -178, -128, -360], [178, 130, 135, 178, 128, 360])
QUAT = [0.22279049969040288, -0.9678211716575291, -0.10208584576543656, 0.0571406425716739]
PREPARE_XYZ = [-0.25736, 0.11645, -0.04119]
GRASP_XYZ = [-0.27608, 0.16679, -0.14848]
# SJD 2026-12-09: seeded IK chain prepare -> grasp, and the transit above the prepare.
CHAIN = [[9.2653, 27.2297, 128.2001, -56.2807, 31.8753, 47.7788], [7.4, 30.9, 128.4, -63.0, 29.3, 53.6],
         [5.6, 34.7, 128.2, -70.4, 27.4, 60.1], [3.8, 38.5, 127.7, -78.3, 26.0, 67.0],
         [2.1, 42.3, 127.0, -86.2, 25.2, 73.9], [0.4, 46.1, 126.0, -93.8, 24.9, 80.4],
         [-1.3, 49.8, 124.6, -100.6, 25.0, 86.1], [-2.9, 53.5, 123.0, -106.6, 25.4, 90.9],
         [-4.5178, 57.0452, 121.2102, -111.6741, 25.9039, 94.7402]]
TRANSIT = [9.2653, 1.3904, 107.8726, -28.3043, 67.8732, 7.4099]


class ChainIk:
    """Answers with the recorded SJD solution closest to the requested TCP position."""

    def __init__(self, unreachable_z=None, jump=False):
        self.calls = []
        self.unreachable_z = unreachable_z
        self.jump = jump

    def solve_preferred(self, T_base_camera, T_camera_tcp, T_flange_tcp, seed, minimum, maximum, weights):
        target = (np.asarray(T_base_camera) @ np.asarray(T_camera_tcp))[:3, 3]
        self.calls.append((target.copy(), list(seed)))
        if self.unreachable_z is not None and target[2] > self.unreachable_z:
            return {"checked": True, "reachable": False, "reason": "SDK_NO_SOLUTION", "joint_solution_degrees": None}
        options = CHAIN + [TRANSIT]
        best = min(options, key=lambda q: np.linalg.norm(tcp_position(q, .212, DH) - target))
        if self.jump and best is CHAIN[4]:
            best = [v + 40 for v in best]
        return {"checked": True, "reachable": True, "reason": None, "joint_solution_degrees": list(best)}


def planner(ik, r_state=None, **overrides):
    cfg = config(**overrides)
    states = {"r": r_state or {"joint_degrees": R_PARKED, "age_sec": .1}}
    scene = ArmScene.from_layout(LAYOUT, "l", states, cfg)
    return MotionPlanner(cfg, scene, ik, np.eye(4), from_pose([0, 0, .212], [1, 0, 0, 0]), START, LIMITS)


def poses():
    return from_pose(PREPARE_XYZ, QUAT), from_pose(GRASP_XYZ, QUAT)


def test_plan_returns_transit_approach_chain_and_clearance():
    ik = ChainIk()
    prepare, grasp = poses()
    plan, reason, _ = planner(ik).plan(prepare, grasp, CHAIN[0])
    assert reason is None
    assert np.allclose(plan["transit_joint_degrees"], TRANSIT)
    assert np.allclose(plan["transit_position_m"], [PREPARE_XYZ[0], PREPARE_XYZ[1], PREPARE_XYZ[2] + .15])
    assert np.allclose(plan["grasp_joint_degrees"], CHAIN[-1])
    assert len(plan["approach_joint_degrees"]) == 9
    assert plan["arm_clearance_m"] > .02 and .02 < plan["movej_approach_deviation_m"] < .03
    # Every approach IK is seeded with the previous solution, the transit with the prepare solution.
    assert np.allclose(ik.calls[1][1], plan["approach_joint_degrees"][1])
    assert np.allclose(ik.calls[-1][1], CHAIN[0])


def test_an_approach_branch_jump_is_rejected():
    prepare, grasp = poses()
    plan, reason, details = planner(ChainIk(jump=True)).plan(prepare, grasp, CHAIN[0])
    assert plan is None and reason == "APPROACH_BRANCH_JUMP" and details["joint_jump_deg"] > 20


def test_an_unreachable_transit_is_rejected():
    prepare, grasp = poses()
    plan, reason, _ = planner(ChainIk(unreachable_z=0.0)).plan(prepare, grasp, CHAIN[0])
    assert plan is None and reason == "TRANSIT_IK_UNREACHABLE"


def test_a_path_into_another_arm_is_rejected():
    # Park r where l's transit swing passes: its gripper at l's transit height.
    prepare, grasp = poses()
    plan, reason, details = planner(ChainIk(), minimum_clearance_m=0.5).plan(prepare, grasp, CHAIN[0])
    assert plan is None and reason == "ARM_PATH_COLLISION"
    assert details["obstacle"].startswith(("r.", "m.")) and details["arm_clearance_m"] < .5


def test_a_tilted_approach_with_changing_orientation_is_refused():
    prepare, _ = poses()
    grasp = from_pose(GRASP_XYZ, [1, 0, 0, 0])
    plan, reason, _ = planner(ChainIk()).plan(prepare, grasp, CHAIN[0])
    assert plan is None and reason == "APPROACH_NOT_LINEAR"


def test_plan_waypoints_chains_every_segment_and_returns_to_transit():
    ik = ChainIk()
    prepare, grasp = poses()
    plan, reason, _ = planner(ik).plan_waypoints([prepare, grasp, prepare])
    assert reason is None
    assert len(plan["waypoint_joint_degrees"]) == 3
    assert plan["transit_position_m"][2] > prepare[2, 3]
    assert plan["arm_clearance_m"] >= 0.0
    # each MoveL segment is solved in approach_steps pieces, each seeded from the previous solution
    assert len(ik.calls) >= 1 + 2 * planner(ChainIk()).config["approach_steps"]


def test_plan_waypoints_rejects_an_unreachable_waypoint():
    prepare, grasp = poses()
    plan, reason, details = planner(ChainIk(unreachable_z=-0.2)).plan_waypoints([from_pose([-0.25, 0.1, 0.1], QUAT), grasp])
    assert plan is None and reason in ("WAYPOINT_IK_UNREACHABLE", "TRANSIT_IK_UNREACHABLE")


def test_plan_waypoints_rejects_a_branch_jump():
    prepare, grasp = poses()
    plan, reason, _ = planner(ChainIk(jump=True)).plan_waypoints([prepare, grasp])
    assert plan is None and reason == "WAYPOINT_BRANCH_JUMP"


class WristIk(ChainIk):
    """The recorded chain with J5 shifted, so the approach runs toward or through the wrist singularity."""

    def __init__(self, shift):
        super().__init__()
        self.shift = shift

    def solve_preferred(self, *args):
        result = super().solve_preferred(*args)
        joints = list(result["joint_solution_degrees"])
        joints[4] += self.shift
        return {**result, "joint_solution_degrees": joints}


def test_wrist_singularity_distance_counts_a_crossing_of_zero():
    from pose6d_perception.motion_plan import wrist_singularity_distance_deg
    assert wrist_singularity_distance_deg([[0, 0, 0, 0, 21.0, 0], [0, 0, 0, 0, 3.2, 0]]) == (3.2, 1)
    # 16.9 -> -2.8 (SJD run 64): the line passes J5 = 0 between the two solutions.
    assert wrist_singularity_distance_deg([[0, 0, 0, 0, 16.9, 0], [0, 0, 0, 0, -12.0, 0]]) == (0.0, 1)
    assert wrist_singularity_distance_deg([[0, 0, 0, 0, -30.0, 0], [0, 0, 0, 0, -13.2, 0]]) == (13.2, 1)


def test_an_approach_near_the_wrist_singularity_is_rejected():
    prepare, grasp = poses()
    # The recorded chain keeps J5 at 24.9..31.9 deg: accepted. Shifted by -22 it comes within 3 deg of 0.
    assert planner(ChainIk()).plan(prepare, grasp, CHAIN[0])[1] is None
    shifted = [*CHAIN[0][:4], CHAIN[0][4] - 22, CHAIN[0][5]]
    plan, reason, details = planner(WristIk(-22)).plan(prepare, grasp, shifted)
    assert plan is None and reason == "APPROACH_WRIST_SINGULARITY"
    assert details["wrist_j5_min_abs_deg"] < 10 and 0 <= details["approach_step"] <= 8
    # Shifted by -28 the chain crosses J5 = 0.
    crossing = [*CHAIN[0][:4], CHAIN[0][4] - 28, CHAIN[0][5]]
    plan, reason, details = planner(WristIk(-28)).plan(prepare, grasp, crossing)
    assert reason == "APPROACH_WRIST_SINGULARITY" and details["wrist_j5_min_abs_deg"] == 0.0
    # The margin is configurable; 0 turns the check off.
    assert planner(WristIk(-22), wrist_singularity_margin_deg=0.0).plan(prepare, grasp, shifted)[1] is None


def test_a_nudge_segment_near_the_wrist_singularity_is_rejected():
    prepare, grasp = poses()
    plan, reason, details = planner(WristIk(-22)).plan_waypoints([prepare, grasp])
    assert plan is None and reason == "WAYPOINT_WRIST_SINGULARITY" and details["waypoint"] == 1


def test_the_wrist_margin_defaults_to_ten_degrees_and_must_be_non_negative():
    import pytest
    from pose6d_perception.arm_clearance import validate_motion_plan_config
    raw = config()
    raw.pop("wrist_singularity_margin_deg", None)
    assert validate_motion_plan_config({**raw, "layout_file": "ros/three_robots.yaml"})["wrist_singularity_margin_deg"] == 10.0
    with pytest.raises(ValueError, match="wrist_singularity_margin_deg"):
        validate_motion_plan_config({**raw, "wrist_singularity_margin_deg": -1})


import pose6d_perception.motion_plan as motion_plan_module

DROP = [-58.58, 27.72, 102.91, -4.16, 49.57, -11.98]


def _recording_clearance(monkeypatch, gaps):
    """path_clearance stub: answers gaps[i] for the i-th call and records each checked path."""
    calls = []

    def fake(scene, path, config):
        calls.append([list(map(float, q)) for q in path])
        gap = gaps[len(calls) - 1]
        return {"clearance_m": gap, "own_part": "wrist", "obstacle": "fence:rail", "segment": 1,
                "joint_degrees": list(path[-1]), "checked_poses": 10}
    monkeypatch.setattr(motion_plan_module, "path_clearance", fake)
    return calls


def drop_planner(ik, drop):
    cfg = config()
    scene = ArmScene.from_layout(LAYOUT, "l", {"r": {"joint_degrees": R_PARKED, "age_sec": .1}}, cfg)
    return MotionPlanner(cfg, scene, ik, np.eye(4), from_pose([0, 0, .212], [1, 0, 0, 0]), START, LIMITS,
                         drop_joint_degrees=drop)


def test_with_a_drop_pose_the_return_path_is_checked_too(monkeypatch):
    calls = _recording_clearance(monkeypatch, [0.10, 0.08])
    prepare, grasp = poses()
    plan, reason, _ = drop_planner(ChainIk(), DROP).plan(prepare, grasp, CHAIN[0])
    assert reason is None and plan["return_checked"] is True
    assert len(calls) == 2
    assert np.allclose(calls[1], [TRANSIT, DROP, START])
    assert plan["arm_clearance_m"] == 0.08 and plan["checked_poses"] == 20


def test_a_blocked_return_path_rejects_the_grasp(monkeypatch):
    _recording_clearance(monkeypatch, [0.10, 0.001])
    prepare, grasp = poses()
    plan, reason, details = drop_planner(ChainIk(), DROP).plan(prepare, grasp, CHAIN[0])
    assert plan is None and reason == "ARM_PATH_COLLISION"
    assert details["return_path"] is True and details["obstacle"] == "fence:rail"


def test_without_a_drop_pose_only_the_approach_is_checked(monkeypatch):
    calls = _recording_clearance(monkeypatch, [0.10])
    prepare, grasp = poses()
    plan, reason, _ = drop_planner(ChainIk(), None).plan(prepare, grasp, CHAIN[0])
    assert reason is None and plan["return_checked"] is False and len(calls) == 1


def test_plan_waypoints_zero_transit_lift_reuses_first_waypoint_without_double_lift():
    prepare, grasp = poses()
    plan, reason, _ = planner(ChainIk()).plan_waypoints([prepare, grasp], transit_lift_m=0.0)
    assert reason is None
    assert plan["transit_joint_degrees"] == plan["waypoint_joint_degrees"][0]
    assert np.allclose(plan["transit_position_m"], prepare[:3, 3])
