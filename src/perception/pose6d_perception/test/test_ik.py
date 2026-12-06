import numpy as np

from pose6d_perception.ik import DriverIkPort

LIMITS = ([-178.0] * 6, [178.0] * 6)


def port(answer):
    calls = []

    def solve(position, quaternion, seed):
        calls.append((position, quaternion, seed))
        return answer if not callable(answer) else answer()

    return DriverIkPort(solve), calls


def run(ik, T_camera_tcp=np.eye(4)):
    base_camera = np.eye(4)
    base_camera[:3, 3] = [.1, .2, .3]
    return ik.solve_preferred(base_camera, T_camera_tcp, np.eye(4), [1, 2, 3, 4, 5, 6], *LIMITS, [1] * 6)


def test_solution_is_reported_with_base_pose_and_capture_seed():
    ik, calls = port((True, 0, [10, 20, 30, 40, 50, 60], "ok"))
    result = run(ik)
    assert result == {"checked": True, "reachable": True, "valid_solution_count": 1, "reason": None,
                      "joint_solution_degrees": [10, 20, 30, 40, 50, 60]}
    position, quaternion, seed = calls[0]
    assert np.allclose(position, [.1, .2, .3]) and np.allclose(quaternion, [1, 0, 0, 0])
    assert seed == [1, 2, 3, 4, 5, 6]


def test_sdk_no_solution_is_unreachable_not_unavailable():
    result = run(port((False, 1, [], "inverse kinematics failed with API2 status 1"))[0])
    assert result["checked"] is True and result["reachable"] is False and result["reason"] == "SDK_NO_SOLUTION"


def test_other_failures_are_unavailable():
    result = run(port((False, -1, [], "arm not connected"))[0])
    assert result["checked"] is False and "arm not connected" in result["reason"]


def test_service_exception_is_unavailable():
    def boom():
        raise TimeoutError("solve_ik timed out")
    result = run(port(boom)[0])
    assert result["checked"] is False and "solve_ik timed out" in result["reason"]


def test_solution_outside_configured_limits_is_unreachable():
    result = run(port((True, 0, [179, 0, 0, 0, 0, 0], "ok"))[0])
    assert result["reachable"] is False and result["reason"] == "SOLUTION_OUT_OF_JOINT_LIMITS"


def test_invalid_solution_is_unavailable():
    result = run(port((True, 0, [0, 0, float("nan"), 0, 0, 0], "ok"))[0])
    assert result["checked"] is False and result["reason"] == "INVALID_IK_SOLUTION"
