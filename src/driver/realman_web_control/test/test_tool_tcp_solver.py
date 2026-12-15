import math

import numpy as np
import pytest

from realman_web_control.tool_tcp_solver import NEW_TOOL_GATES, OVERWRITE_GATES, Thresholds, closest_poses, rotation_matrix, solve_tcp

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


def test_outlier_keeps_rms_check_but_does_not_block_applicable():
    # rms_mm is informational only: a large residual is recorded in checks but does not block saving.
    poses = _poses(SPREAD)
    poses[2] = ([poses[2][0][0] + 0.005, *poses[2][0][1:]], poses[2][1])
    with_outlier = solve_tcp(poses, [0.0, 0.0, 0.23], Thresholds())
    # rms check is still computed (informational)
    assert "rms_mm" in with_outlier["checks"]
    assert not with_outlier["checks"]["rms_mm"]["ok"]   # value exceeds threshold
    assert max(range(6), key=lambda i: with_outlier["residuals_mm"][i]) == 2
    # but applicable and applicable_new are True (rms is not a gate)
    assert with_outlier["applicable"]
    assert with_outlier["applicable_new"]


def test_high_rms_does_not_block_applicable_or_applicable_new():
    # Even with rms > max_rms_mm, as long as other gates pass, the solution is applicable.
    noisy_poses = _poses(SPREAD, noise_m=0.003)  # ~3 mm noise -> rms well above 1.0 mm
    result = solve_tcp(noisy_poses, [0.0, 0.0, 0.25], Thresholds())
    assert result["solved"]
    assert "rms_mm" in result["checks"]
    # rms_mm check ok flag reflects the threshold comparison
    rms_ok = result["checks"]["rms_mm"]["ok"]
    # But applicable/applicable_new must not depend on it
    if result["checks"]["condition"]["ok"] and result["checks"]["delta_m"]["ok"] and result["checks"]["min_samples"]["ok"]:
        assert result["applicable"], "applicable must be True when non-rms gates pass"
    if result["checks"]["condition"]["ok"] and result["checks"]["offset_m"]["ok"] and result["checks"]["min_samples"]["ok"]:
        assert result["applicable_new"], "applicable_new must be True when non-rms gates pass"
    _ = rms_ok  # value is recorded; not used to block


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


def test_new_tool_gate_ignores_delta_and_limits_offset():
    result = solve_tcp(_poses(SPREAD), [0.0, 0.0, 0.0], Thresholds())
    assert not result["checks"]["delta_m"]["ok"]          # 0.23 m from the current value
    assert not result["applicable"]
    assert result["checks"]["offset_m"]["ok"] and result["applicable_new"]
    assert result["offset_m"] == pytest.approx(float(np.linalg.norm(TOOL)), abs=1e-9)

    tight = solve_tcp(_poses(SPREAD), [0.0, 0.0, 0.0], Thresholds(max_new_tool_offset_m=0.1))
    assert not tight["checks"]["offset_m"]["ok"] and not tight["applicable_new"]


def test_gate_lists_match_checks():
    result = solve_tcp(_poses(SPREAD), [0.0, 0.0, 0.25], Thresholds())
    # rms_mm is computed as informational (not a gate), but still appears in checks
    assert set(OVERWRITE_GATES) | set(NEW_TOOL_GATES) | {"rms_mm"} == set(result["checks"])
    assert result["applicable"] == all(result["checks"][gate]["ok"] for gate in OVERWRITE_GATES)


def test_too_few_samples_are_not_applicable_as_new_tool():
    result = solve_tcp(_poses(SPREAD[:2]), [0.0, 0.0, 0.25], Thresholds())
    assert result["applicable_new"] is False and result["applicable"] is False


def test_closest_poses_reports_smallest_angle_and_partner():
    quaternions = [_quaternion((1, 0, 0), 0.001), _quaternion((1, 0, 0), 5), _quaternion((0, 1, 0), 60)]
    closest = closest_poses(quaternions)
    assert closest[0][1] == 1 and closest[0][0] == pytest.approx(5.0, abs=0.01)
    assert closest[1][1] == 0
    assert closest[2][1] in (0, 1) and closest[2][0] > 55
    assert closest_poses([quaternions[0]]) == [None]
    assert closest_poses([]) == []
