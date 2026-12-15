import math

import numpy as np
import pytest

from realman_web_control.tool_tcp_solver import Thresholds, rotation_matrix, solve_tcp

TOOL = np.array([0.010, -0.005, 0.230])
TIP = np.array([0.40, 0.10, 0.20])


def _quaternion(axis, degrees):
    axis = np.asarray(axis, dtype=float)
    axis = axis / np.linalg.norm(axis)
    half = math.radians(degrees) / 2
    return (math.cos(half), *(axis * math.sin(half)))


def _poses(quaternions, noise_m=0.0, seed=0):
    rng = np.random.default_rng(seed)
    poses = []
    for quaternion in quaternions:
        rotation = rotation_matrix(quaternion)
        position = TIP - rotation @ TOOL + rng.normal(scale=noise_m, size=3)
        poses.append((position.tolist(), list(quaternion)))
    return poses


SPREAD = [
    _quaternion((1, 0, 0), 0.001),
    _quaternion((1, 0, 0), 35),
    _quaternion((0, 1, 0), 35),
    _quaternion((1, 1, 0), -40),
    _quaternion((0, 1, 1), 30),
    _quaternion((1, 0, 1), -30),
]


def test_recovers_tool_offset_from_noisy_samples():
    result = solve_tcp(_poses(SPREAD, noise_m=0.0002), [0.0, 0.0, 0.25], Thresholds())
    assert result["solved"] and result["applicable"]
    assert np.linalg.norm(np.array(result["xyz_m"]) - TOOL) < 0.001
    assert np.linalg.norm(np.array(result["tip_base_m"]) - TIP) < 0.001
    assert result["rms_mm"] < 0.5
    assert result["delta_m"] == pytest.approx((TOOL - [0.0, 0.0, 0.25]).tolist(), abs=0.001)
    assert len(result["residuals_mm"]) == 6
    assert result["max_rotation_spread_deg"] > 30


def test_single_axis_rotation_is_not_applicable():
    poses = _poses([_quaternion((0, 0, 1), angle) for angle in (1, 30, 60, 90, 120, 150)])
    result = solve_tcp(poses, [0.0, 0.0, 0.23], Thresholds())
    assert not result["checks"]["condition"]["ok"]
    assert not result["applicable"]


def test_outlier_fails_rms_until_excluded():
    poses = _poses(SPREAD)
    poses[2] = ([poses[2][0][0] + 0.005, *poses[2][0][1:]], poses[2][1])
    with_outlier = solve_tcp(poses, [0.0, 0.0, 0.23], Thresholds())
    assert not with_outlier["checks"]["rms_mm"]["ok"]
    assert max(range(6), key=lambda i: with_outlier["residuals_mm"][i]) == 2
    without = solve_tcp(poses[:2] + poses[3:], [0.0, 0.0, 0.23], Thresholds())
    assert without["applicable"]


def test_large_change_from_current_value_is_blocked():
    result = solve_tcp(_poses(SPREAD), [0.0, 0.0, 0.0], Thresholds())
    assert not result["checks"]["delta_m"]["ok"]
    assert not result["applicable"]


def test_too_few_samples():
    result = solve_tcp(_poses(SPREAD[:2]), [0.0, 0.0, 0.23], Thresholds())
    assert not result["solved"] and not result["applicable"]
    assert result["checks"]["min_samples"] == {"ok": False, "value": 2, "limit": 4}
    three = solve_tcp(_poses(SPREAD[:3]), [0.0, 0.0, 0.23], Thresholds())
    assert three["solved"] and not three["applicable"]


def test_rotation_matrix_rejects_zero_quaternion():
    with pytest.raises(ValueError):
        rotation_matrix((0.0, 0.0, 0.0, 0.0))
