"""Adapt the driver's /<arm>/solve_ik service to the screening module's solve_preferred interface.

The driver solves for the controller's ACTIVE tool, so the target handed here is the gripper TCP pose in
BASE and T_flange_tcp is not applied again. Detection checks that the active tool is grasp_target.tool_name
(tcpgrip) right before the IK screening.
"""

import math
from typing import Callable

import numpy as np

from .frames import to_pose
from .geometry import rigid

SDK_IK_NO_SOLUTION = 1  # rm_algo_inverse_kinematics: 0 ok, 1 no solution, -1 bad seed, -2 bad quaternion

SolveFn = Callable[[list, list, list], tuple]


def _unknown(reason: str) -> dict:
    return {"checked": False, "reachable": None, "valid_solution_count": None, "reason": reason,
            "joint_solution_degrees": None}


class DriverIkPort:
    def __init__(self, solve: SolveFn):
        self._solve = solve

    def solve_preferred(self, T_base_camera, T_camera_tcp, T_flange_tcp, q_ref_degrees,
                        minimum, maximum, weights) -> dict:
        try:
            position, quaternion = to_pose(rigid(T_base_camera) @ rigid(T_camera_tcp))
        except (TypeError, ValueError) as error:
            return _unknown(f"INVALID_TARGET_POSE: {error}")
        try:
            success, status, joints, message = self._solve(list(position), list(quaternion),
                                                           [float(v) for v in q_ref_degrees])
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
