"""Adapt the driver's /<arm>/solve_ik service to the screening module's solve_preferred interface.

The driver solves for the controller's ACTIVE tool, so the target handed here is the gripper TCP pose in
BASE and T_flange_tcp is not applied again. Detection checks that the active tool is grasp_target.tool_name
(tcpgrip) right before the IK screening.

The SDK solver is local: from one seed it converges to the nearest branch or reports no solution, even when
another arm configuration reaches the pose inside the joint limits. With retry_seeds the port then tries a
few more seeds (J1 turned toward the target, a usual pick posture and its wrist flip, the capture pose with
J6 turned half a turn) and keeps the in-limits solution with the least weighted joint travel from q_ref.
The motion planner does not use it: it seeds each step from the last one to detect branch jumps.
"""

import copy
import math
from typing import Callable

import numpy as np

from .frames import to_pose
from .geometry import rigid

SDK_IK_NO_SOLUTION = 1  # rm_algo_inverse_kinematics: 0 ok, 1 no solution, -1 bad seed, -2 bad quaternion

SolveFn = Callable[[list, list, list], tuple]

# RM65 (modified DH offsets in config): at J1 = 0 the arm reaches along base -x, so J1 = atan2(y, x) + 180 deg
# faces a target at (x, y). PICK_POSTURE is J2..J5 of a real top-down pick on the belt (SJD 2026-12-09).
PICK_POSTURE = (55.0, 115.0, 0.0, 10.0)


def _unknown(reason: str) -> dict:
    return {"checked": False, "reachable": None, "valid_solution_count": None, "reason": reason,
            "joint_solution_degrees": None}


class MemoIkPort:
    """Wrap an IK port for one capture: a repeated ``solve_preferred`` call with the same arguments returns the
    stored answer instead of asking the driver again (a second screening profile re-checks the same grasps, and
    the motion planner re-solves the same approach points). Only checked answers are stored: a service error or
    timeout is asked again. Each caller gets its own copy."""

    def __init__(self, port):
        self._port = port
        self._memo = {}

    def solve_preferred(self, T_base_camera, T_camera_tcp, T_flange_tcp, q_ref_degrees,
                        minimum, maximum, weights, *, retry_seeds=False) -> dict:
        try:
            key = (np.asarray(T_base_camera, dtype=np.float64).tobytes(),
                   np.asarray(T_camera_tcp, dtype=np.float64).tobytes(),
                   np.asarray(T_flange_tcp, dtype=np.float64).tobytes(),
                   tuple(float(v) for v in q_ref_degrees), tuple(float(v) for v in minimum),
                   tuple(float(v) for v in maximum), tuple(float(v) for v in weights), bool(retry_seeds))
        except (TypeError, ValueError):
            key = None                          # let the port report the bad input
        if key is not None and key in self._memo:
            return copy.deepcopy(self._memo[key])
        result = self._port.solve_preferred(T_base_camera, T_camera_tcp, T_flange_tcp, q_ref_degrees, minimum,
                                            maximum, weights, retry_seeds=retry_seeds)
        if key is not None and result.get("checked") is True:
            self._memo[key] = copy.deepcopy(result)
        return result


class DriverIkPort:
    def __init__(self, solve: SolveFn):
        self._solve = solve

    def solve_preferred(self, T_base_camera, T_camera_tcp, T_flange_tcp, q_ref_degrees,
                        minimum, maximum, weights, *, retry_seeds=False) -> dict:
        try:
            position, quaternion = to_pose(rigid(T_base_camera) @ rigid(T_camera_tcp))
        except (TypeError, ValueError) as error:
            return _unknown(f"INVALID_TARGET_POSE: {error}")
        first = self._solve_seed(position, quaternion, [float(v) for v in q_ref_degrees], minimum, maximum)
        if not retry_seeds or first["reachable"] is not False:
            return first                        # solved, or unavailable (no point asking again)
        best, travel = None, math.inf
        for seed in fallback_seeds(position, q_ref_degrees, minimum, maximum):
            result = self._solve_seed(position, quaternion, seed, minimum, maximum)
            if result["checked"] is not True:
                return result
            if result["reachable"]:
                cost = float(np.sum(np.asarray(weights, dtype=np.float64)
                                    * np.abs(np.asarray(result["joint_solution_degrees"]) - np.asarray(q_ref_degrees))))
                if cost < travel:
                    best, travel = result, cost
        if best is None:
            return first
        return {**best, "seed": "fallback"}

    def _solve_seed(self, position, quaternion, seed, minimum, maximum) -> dict:
        try:
            success, status, joints, message = self._solve(list(position), list(quaternion), list(seed))
        except Exception as error:  # timeout, service gone, executor shutdown
            return _unknown(f"IK_SERVICE_ERROR: {type(error).__name__}: {error}")
        if not success:
            if status == SDK_IK_NO_SOLUTION:
                return {"checked": True, "reachable": False, "valid_solution_count": 0,
                        "reason": "SDK_NO_SOLUTION", "joint_solution_degrees": None}
            return _unknown(f"IK_FAILED_API2_{status}: {message}")
        joints = [float(v) for v in joints]
        if len(joints) != 6 or not all(math.isfinite(v) for v in joints):
            return _unknown("INVALID_IK_SOLUTION")
        if np.any(np.asarray(joints) < np.asarray(minimum)) or np.any(np.asarray(joints) > np.asarray(maximum)):
            return {"checked": True, "reachable": False, "valid_solution_count": 0,
                    "reason": "SOLUTION_OUT_OF_JOINT_LIMITS", "joint_solution_degrees": None}
        return {"checked": True, "reachable": True, "valid_solution_count": 1, "reason": None,
                "joint_solution_degrees": joints}


def _wrap(angle):
    return (float(angle) + 180.0) % 360.0 - 180.0


def fallback_seeds(position, q_ref_degrees, minimum, maximum) -> list:
    """Extra IK seeds after the capture seed failed, clipped into the joint limits, duplicates dropped."""
    q = [float(v) for v in q_ref_degrees]
    aim = _wrap(math.degrees(math.atan2(float(position[1]), float(position[0]))) + 180.0)
    j2, j3, j4, j5 = PICK_POSTURE
    flip6 = q[5] - 180.0 if q[5] > 0 else q[5] + 180.0
    seeds = [[aim] + q[1:],
             [aim, j2, j3, j4, j5, q[5]],
             [aim, j2, j3, j4 + 180.0, -j5, flip6],
             q[:5] + [flip6]]
    lo, hi = np.asarray(minimum, dtype=np.float64), np.asarray(maximum, dtype=np.float64)
    out = []
    for seed in seeds:
        clipped = np.clip(np.asarray([_wrap(v) if i < 5 else v for i, v in enumerate(seed)]), lo, hi).tolist()
        if clipped != q and clipped not in out:
            out.append(clipped)
    return out
