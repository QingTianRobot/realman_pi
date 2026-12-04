import json
import threading
import time

import pytest

rclpy = pytest.importorskip("rclpy")

from rclpy.action import ActionClient  # noqa: E402
from rclpy.executors import MultiThreadedExecutor  # noqa: E402
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy  # noqa: E402
from std_msgs.msg import String  # noqa: E402

from realman_msgs.action import DetectSuctionTarget  # noqa: E402

from pose6d_perception.node import Pose6dPerceptionNode  # noqa: E402
from test_config import config_tree  # noqa: E402  (reuses the Task 3 fixture builder)


@pytest.fixture
def graph(tmp_path, monkeypatch):
    root, models, _ = config_tree(tmp_path)
    monkeypatch.setenv("REALMAN_CONFIG_ROOT", str(root))
    monkeypatch.setenv("POSE6D_MODEL_ROOT", str(models))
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
    client = ActionClient(helper, DetectSuctionTarget, "/pose6d_perception/detect_suction_target")
    assert client.wait_for_server(timeout_sec=5)
    goal = DetectSuctionTarget.Goal(**goal_fields)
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


def publish_tool(helper, tool, matched=True):
    qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)
    publisher = helper.create_publisher(String, "/r/coordinates/state", qos)
    publisher.publish(String(data=json.dumps({"type": "coordinate_state", "current_tool": tool,
                                              "tool_matched": matched})))
    time.sleep(.3)
    return publisher


def test_wrong_arm_is_invalid_goal(graph):
    _, helper = graph
    _, handle = send(helper, {"arm_id": "l", "object_id": "", "timeout_sec": 2.0})
    assert wait_result(handle).reason == "invalid_goal"


def test_bad_timeout_is_invalid_goal(graph):
    _, helper = graph
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 0.0})
    assert wait_result(handle).reason == "invalid_goal"


def test_tool_mismatch_before_capture(graph):
    _, helper = graph
    keep = publish_tool(helper, "tcpgrip")
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 2.0})
    result = wait_result(handle)
    assert result.reason == "tool_mismatch" and "tcpgrip" in result.message
    del keep


def test_no_camera_input_is_capture_failed(graph):
    _, helper = graph
    keep = publish_tool(helper, "tcpsuck")
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 1.5})
    result = wait_result(handle)
    assert result.reason == "capture_failed" and "missing" in result.message
    del keep


def test_second_goal_is_rejected_while_one_runs(graph):
    _, helper = graph
    keep = publish_tool(helper, "tcpsuck")
    _, first = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 3.0})
    assert first.accepted
    _, second = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 3.0})
    assert not second.accepted
    wait_result(first)
    del keep


def test_cancel_returns_canceled(graph):
    _, helper = graph
    keep = publish_tool(helper, "tcpsuck")
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 5.0})
    time.sleep(.3)
    handle.cancel_goal_async()
    assert wait_result(handle).reason == "canceled"
    del keep
