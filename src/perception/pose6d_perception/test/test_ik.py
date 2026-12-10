import numpy as np

from pose6d_perception.ik import DriverIkPort, fallback_seeds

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


def retry(ik, position=(-.3, -.2, -.1)):
    T = np.eye(4)
    T[:3, 3] = position
    return ik.solve_preferred(np.eye(4), T, np.eye(4), [-10, 18, 79, 3, 73, -6], *LIMITS, [.001] * 5 + [1],
                              retry_seeds=True)


def test_retry_seeds_finds_another_branch_after_no_solution():
    answers = iter([(False, 1, [], "no solution"), (True, 0, [179.5, 0, 0, 0, 0, 0], "ok"),
                    (True, 0, [33, 52, 104, -5, 17, -5], "ok"), (True, 0, [33, 52, 104, -5, 17, 170], "ok"),
                    (False, 1, [], "no solution")])
    ik, calls = port(lambda: next(answers))
    result = retry(ik)
    assert len(calls) == 5 and calls[0][2] == [-10, 18, 79, 3, 73, -6]
    # out-of-limit answers are skipped; the least J6 travel wins
    assert result["reachable"] is True and result["joint_solution_degrees"] == [33, 52, 104, -5, 17, -5]
    assert result["seed"] == "fallback"


def test_retry_seeds_is_not_used_without_the_flag_or_after_success():
    ik, calls = port((False, 1, [], "no solution"))
    assert run(ik)["reachable"] is False and len(calls) == 1
    ik, calls = port((True, 0, [1, 2, 3, 4, 5, 6], "ok"))
    assert retry(ik)["joint_solution_degrees"] == [1, 2, 3, 4, 5, 6] and len(calls) == 1


def test_retry_seeds_keeps_the_first_answer_when_nothing_solves_and_stops_on_errors():
    ik, calls = port((False, 1, [], "no solution"))
    result = retry(ik)
    assert result["reason"] == "SDK_NO_SOLUTION" and len(calls) == 5
    answers = iter([(False, 1, [], "no solution"), (False, -1, [], "arm not connected")])
    ik, calls = port(lambda: next(answers))
    assert retry(ik)["checked"] is False and len(calls) == 2


def test_fallback_seeds_face_the_target_and_stay_in_limits():
    seeds = fallback_seeds([-.298, -.181, -.15], [-10, 18, 79, 3, 73, -6], *LIMITS)
    assert abs(seeds[0][0] - 31.3) < 0.1 and seeds[0][1:] == [18, 79, 3, 73, -6]
    assert seeds[1] == [seeds[0][0], 55.0, 115.0, 0.0, 10.0, -6]
    assert seeds[2][3:] == [-178.0, -10.0, 174.0]   # J4 0+180 wraps to -180, clipped and seeds[3] == [-10, 18, 79, 3, 73, 174]
    assert all(-178 <= v <= 178 for seed in seeds for v in seed)
