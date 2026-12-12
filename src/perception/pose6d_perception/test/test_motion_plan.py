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
