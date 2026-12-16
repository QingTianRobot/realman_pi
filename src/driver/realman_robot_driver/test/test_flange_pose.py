import math

import pytest

from realman_robot_driver.flange_pose import flange_from_tcp
from realman_robot_driver.pose_math import compose_pose, euler_to_quaternion


def test_flange_is_tcp_minus_rotated_tool_offset():
    # TCP points straight down (180 deg about X): the flange sits 0.25 m above it.
    position, quaternion = flange_from_tcp(
        [0.3, 0.0, 0.5, math.pi, 0.0, 0.0], (0.0, 0.0, 0.25), (1.0, 0.0, 0.0, 0.0)
    )
    assert position == pytest.approx((0.3, 0.0, 0.75), abs=1e-9)
    assert abs(quaternion[1]) == pytest.approx(1.0, abs=1e-9)


def test_flange_composed_with_tool_returns_the_tcp():
    tcp = [0.41, -0.12, 0.33, 0.3, -0.7, 1.1]
    tool_xyz = (0.012, -0.004, 0.231)
    tool_q = (0.9659258, 0.0, 0.2588190, 0.0)
    flange_position, flange_q = flange_from_tcp(tcp, tool_xyz, tool_q)
    position, quaternion = compose_pose(flange_position, flange_q, tool_xyz, tool_q)
    expected_q = euler_to_quaternion(*tcp[3:])
    assert position == pytest.approx(tuple(tcp[:3]), abs=1e-9)
    sign = 1.0 if quaternion[0] * expected_q[0] >= 0 else -1.0
    assert tuple(sign * value for value in quaternion) == pytest.approx(expected_q, abs=1e-9)


def test_rejects_short_pose():
    with pytest.raises(ValueError):
        flange_from_tcp([0.0, 0.0, 0.0], (0.0, 0.0, 0.1), (1.0, 0.0, 0.0, 0.0))
