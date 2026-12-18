import json
import threading
import time

import pytest

rclpy = pytest.importorskip("rclpy")

from rclpy.action import ActionClient  # noqa: E402
from rclpy.executors import MultiThreadedExecutor  # noqa: E402
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy  # noqa: E402
from std_msgs.msg import String  # noqa: E402

from realman_msgs.action import DetectGraspTarget  # noqa: E402
from realman_msgs.srv import SolveIk  # noqa: E402

from pose6d_perception.node import Pose6dPerceptionNode  # noqa: E402
from pose6d_perception.pipeline import Canceled, DetectionOutcome  # noqa: E402
from test_config import config_tree  # noqa: E402  (reuses the Task 3 fixture builder)


@pytest.fixture
def graph(tmp_path, monkeypatch):
    root, models, _ = config_tree(tmp_path)
    monkeypatch.setenv("REALMAN_CONFIG_ROOT", str(root))
    monkeypatch.setenv("POSE6D_MODEL_ROOT", str(models))
    # Isolate from any live robot graph on the network
    monkeypatch.setenv("ROS_DOMAIN_ID", "231")
    monkeypatch.setenv("ROS_LOCALHOST_ONLY", "1")
    rclpy.init()
    try:
        node = Pose6dPerceptionNode()
        helper = rclpy.create_node("pose6d_test_client")
        executor = MultiThreadedExecutor()
        executor.add_node(node)
        executor.add_node(helper)
        thread = threading.Thread(target=executor.spin, daemon=True)
        thread.start()
    except Exception:
        rclpy.shutdown()
        raise
    yield node, helper
    executor.shutdown()
    node.destroy_node()
    helper.destroy_node()
    rclpy.shutdown()


def send(helper, goal_fields):
    client = ActionClient(helper, DetectGraspTarget, "/pose6d_perception/detect_grasp_target")
    assert client.wait_for_server(timeout_sec=5)
    goal = DetectGraspTarget.Goal(**goal_fields)
    handle_future = client.send_goal_async(goal)
    deadline = time.monotonic() + 10
    while not handle_future.done() and time.monotonic() < deadline:
        time.sleep(.02)
    handle = handle_future.result()
    return client, handle


def wait_result(handle, seconds=10):
    future = handle.get_result_async()
    deadline = time.monotonic() + seconds
    while not future.done() and time.monotonic() < deadline:
        time.sleep(.02)
    return future.result().result


def publish_tool(helper, tool, matched=True, arm="r"):
    qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)
    publisher = helper.create_publisher(String, f"/{arm}/coordinates/state", qos)
    publisher.publish(String(data=json.dumps({"type": "coordinate_state", "current_tool": tool,
                                              "tool_matched": matched})))
    time.sleep(.3)
    return publisher


def test_node_serves_every_served_profile_arm(graph):
    node, _ = graph
    assert list(node.channels) == ["r", "l"] and node.default_arm == "r"
    assert node.channels["l"].settings.profile["color_topic"] == "/camera_left/color/image_raw"


def test_unserved_arm_is_invalid_goal(graph):
    _, helper = graph
    _, handle = send(helper, {"arm_id": "m", "object_id": "", "timeout_sec": 2.0})
    result = wait_result(handle)
    assert result.reason == "invalid_goal" and "serves arms r, l" in result.message


def test_left_arm_goal_uses_the_left_channel(graph):
    # Only the left tool state is published, and no camera runs: the goal reaches capture on the left
    # channel and fails there instead of being rejected as another arm's goal.
    node, helper = graph
    keep = publish_tool(helper, "tcpgrip", arm="l")
    assert node.channels["l"].tool_state["current_tool"] == "tcpgrip" and node.channels["r"].tool_state is None
    _, handle = send(helper, {"arm_id": "l", "object_id": "", "timeout_sec": 1.5})
    result = wait_result(handle)
    assert result.reason == "capture_failed" and "missing" in result.message
    del keep


def test_outcomes_of_both_severities_can_be_logged_in_turn(graph):
    # 2026-12-09 SJD: a warning outcome followed by an info one raised inside the action callback.
    node, _ = graph
    for reason in ("invalid_goal", "ok", "capture_failed", "no_candidate"):
        node._log_outcome(DetectionOutcome(reason, "test"))


def test_bad_timeout_is_invalid_goal(graph):
    _, helper = graph
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 0.0})
    assert wait_result(handle).reason == "invalid_goal"


@pytest.mark.parametrize("fields", [{"avoid_positions_m": [0.1, 0.2]},
                                    {"avoid_positions_m": [0.1, 0.2, float("nan")]},
                                    {"avoid_radius_m": -0.01},
                                    {"previous_nudge_direction": [1.0, 0.0]},
                                    {"plan_start_joint_degrees": [1.0, 2.0, 3.0]},
                                    {"plan_start_joint_degrees": [1.0, 2.0, 3.0, 4.0, 5.0, float("nan")]}])
def test_bad_avoid_list_is_invalid_goal(graph, fields):
    _, helper = graph
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 5.0, **fields})
    assert wait_result(handle).reason == "invalid_goal"


def test_wrong_tool_does_not_block_capture(graph):
    # The tool is checked inside detect() right before grasp IK, so perception (and its debug bundle)
    # still runs with another tool; without camera input this goal therefore ends in capture_failed.
    _, helper = graph
    keep = publish_tool(helper, "tcpother")
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 2.0})
    assert wait_result(handle).reason == "capture_failed"
    del keep


def test_no_camera_input_is_capture_failed(graph):
    _, helper = graph
    keep = publish_tool(helper, "tcpgrip")
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 1.5})
    result = wait_result(handle)
    assert result.reason == "capture_failed" and "missing" in result.message
    del keep


def test_second_goal_is_rejected_while_one_runs(graph):
    _, helper = graph
    keep = publish_tool(helper, "tcpgrip")
    _, first = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 3.0})
    assert first.accepted
    _, second = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 3.0})
    assert not second.accepted
    wait_result(first)
    del keep


def test_cancel_returns_canceled(graph):
    _, helper = graph
    keep = publish_tool(helper, "tcpgrip")
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 5.0})
    time.sleep(.3)
    handle.cancel_goal_async()
    assert wait_result(handle).reason == "canceled"
    del keep


# ---------------------------------------------------------------------------
# Per-goal IK deadline and cancel tests (Finding 1)
# ---------------------------------------------------------------------------

def _slow_ik_service(helper, sleep_sec):
    """Register a fake /r/solve_ik service that sleeps before answering."""
    def handle(req, resp):
        time.sleep(sleep_sec)
        resp.success = True
        resp.api2_status = 0
        resp.joint_degrees = [0.0] * 6
        resp.message = "ok"
        return resp
    return helper.create_service(SolveIk, "/r/solve_ik", handle)


def test_solve_fails_fast_with_expired_deadline(graph):
    """_solve must raise within ~0.4 s when the per-goal deadline is already past.

    Before the fix: _solve ignores _goal_check_cancel, calls wait_for_service(2 s)
    then done.wait(2 s) → takes ~2 s.  After the fix: _goal_check_cancel() raises
    TimeoutError immediately → returns in << 0.1 s.
    """
    node, helper = graph
    svc = _slow_ik_service(helper, 5.0)

    node._goal_deadline = time.monotonic() - 0.5  # already expired
    node._goal_ik_service = "unknown"

    def check_cancel():
        if time.monotonic() > node._goal_deadline:
            raise TimeoutError("deadline already passed")

    node._goal_check_cancel = check_cancel

    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        node._solve([0.0, 0.0, 0.3], [1.0, 0.0, 0.0, 0.0], [0.0] * 6)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.4, f"_solve took {elapsed:.2f} s with expired deadline, expected < 0.4 s"
    del svc


def test_solve_respects_remaining_budget(graph):
    """_solve must time out in ~1 s when only ~1 s of goal budget remains,
    not the full 2 s service_timeout_sec.

    Before the fix: done.wait(2.0) → takes ~2 s.
    After the fix: done.wait(min(remaining, 2.0)) with remaining≈1 s → takes ~1 s.
    """
    node, helper = graph
    svc = _slow_ik_service(helper, 5.0)
    # Ensure the service is advertised before we set the tight deadline
    assert node.channels["r"].ik_client.wait_for_service(timeout_sec=5.0), "/r/solve_ik did not appear within 5 s"

    deadline = time.monotonic() + 1.0
    node._goal_deadline = deadline
    node._goal_ik_service = "unknown"  # trigger service check; service is already up

    def check_cancel():
        if time.monotonic() > deadline:
            raise TimeoutError("deadline passed")

    node._goal_check_cancel = check_cancel

    t0 = time.monotonic()
    try:
        node._solve([0.0, 0.0, 0.3], [1.0, 0.0, 0.0, 0.0], [0.0] * 6)
    except (TimeoutError, Exception):
        pass
    elapsed = time.monotonic() - t0
    assert elapsed < 1.5, f"_solve took {elapsed:.2f} s with ~1 s remaining, expected < 1.5 s"
    del svc


def test_solve_fails_fast_on_cancel(graph):
    """_solve must raise Canceled within ~0.4 s when cancel is requested.

    Before the fix: _solve ignores _goal_check_cancel, done.wait(2 s) takes ~2 s.
    After the fix: _goal_check_cancel() raises Canceled immediately → returns in << 0.1 s.
    """
    node, helper = graph
    svc = _slow_ik_service(helper, 5.0)

    node._goal_deadline = time.monotonic() + 100.0  # far future, no deadline pressure
    node._goal_ik_service = "ok"  # skip service check so only the cancel path is tested

    def check_cancel():
        raise Canceled()

    node._goal_check_cancel = check_cancel

    t0 = time.monotonic()
    with pytest.raises(Canceled):
        node._solve([0.0, 0.0, 0.3], [1.0, 0.0, 0.0, 0.0], [0.0] * 6)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.4, f"_solve took {elapsed:.2f} s on cancel, expected < 0.4 s"
    del svc


def test_unavailable_ik_service_fails_fast_for_the_rest_of_the_goal(graph):
    """With /r/solve_ik missing, only the first IK call of a goal waits for the service.

    Before the fix every call waited service_timeout_sec again, so a goal with the driver down ran to its
    full timeout and ended as vision_failed instead of ik_unavailable.
    """
    node, _ = graph
    node._goal_deadline = time.monotonic() + 100.0
    node._goal_check_cancel = lambda: None
    node._goal_ik_service = "unknown"

    with pytest.raises(TimeoutError, match="not available"):
        node._solve([0.0, 0.0, 0.3], [1.0, 0.0, 0.0, 0.0], [0.0] * 6)
    assert node._goal_ik_service == "unavailable"
    for _ in range(5):
        started = time.monotonic()
        with pytest.raises(TimeoutError, match="not available"):
            node._solve([0.0, 0.0, 0.3], [1.0, 0.0, 0.0, 0.0], [0.0] * 6)
        assert time.monotonic() - started < 0.1
