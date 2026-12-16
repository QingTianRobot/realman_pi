"""Flange pose from the FK pose of the controller's active tool (ROS- and SDK-neutral).

``rm_algo_forward_kinematics`` returns the TCP of the tool the controller currently
has selected, so the flange is ``T_base_flange = T_base_tcp * T_flange_tool^-1``.
The tool values must be the controller readback, not the YAML profile.
"""

from __future__ import annotations

import math
from typing import Sequence

from .pose_math import compose_pose, euler_to_quaternion, invert_pose


def flange_from_tcp(
    base_pose: Sequence[float],
    tool_xyz_m: Sequence[float],
    tool_quaternion_wxyz: Sequence[float],
) -> tuple[tuple[float, float, float], tuple[float, float, float, float]]:
    """Return the BASE flange pose for a ``[x, y, z, rx, ry, rz]`` TCP pose in m/rad."""
    values = [float(value) for value in base_pose]
    if len(values) != 6 or not all(math.isfinite(value) for value in values):
        raise ValueError("base_pose must contain six finite values")
    tcp_quaternion = euler_to_quaternion(*values[3:6])
    inverse_position, inverse_quaternion = invert_pose(tool_xyz_m, tool_quaternion_wxyz)
    return compose_pose(values[:3], tcp_quaternion, inverse_position, inverse_quaternion)
