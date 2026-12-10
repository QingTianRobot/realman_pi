"""ROS integration: an unlimited START is still stopped by max_session_sec or the disk floor."""
from __future__ import annotations

import json
import os
import threading
import time

import pytest


def _run_guarded_session(tmp_path, extra_parameters, *, wait_sec):
    """Start a state-only session with duration_sec=0 and return (session_id, final state, manifest)."""
    rclpy = pytest.importorskip("rclpy")
    try:
        from rclpy.executors import MultiThreadedExecutor
        from rclpy.node import Node
        from rclpy.parameter import Parameter
        from sensor_msgs.msg import JointState
        from std_msgs.msg import Bool
        from realman_recording.recorder_node import RecordingRecorderNode
        from realman_recording_msgs.srv import ManageRecording
    except ImportError as error:  # pragma: no cover - only available in Humble test images
        pytest.skip(f"ROS recording runtime is unavailable: {error}")

    previous_domain = os.environ.get("ROS_DOMAIN_ID")
    domain_id = (os.getpid() % 200) + 20
    os.environ["ROS_DOMAIN_ID"] = str(219 if domain_id == 65 else domain_id)
    rclpy.init(args=[])
    recorder = test_driver = executor = spin_thread = None
    try:
        parameters = [
            Parameter("recording_root", value=str(tmp_path / "sessions")),
            Parameter("lerobot_export_dir", value=str(tmp_path / "lerobot")),
            Parameter("arm_namespaces", value=["qa"]),
            Parameter("preflight_required_topics", value=["/qa/joint_states"]),
            Parameter("min_free_space_bytes", value=0),
            Parameter("auto_export_on_stop", value=False),
            Parameter("auto_record_enabled", value=False),
            *[Parameter(name, value=value) for name, value in extra_parameters.items()],
        ]
        recorder = RecordingRecorderNode(parameter_overrides=parameters)
        recorder._disk_check_interval_sec = 0.2
        logged: list[str] = []
        real_logger = recorder.get_logger()

        # rclpy pins one severity per call site, so each level forwards from its own line.
        class CapturingLogger:
            def info(self, message):
                logged.append(message)
                return real_logger.info(message)

            def warning(self, message):
                logged.append(message)
                return real_logger.warning(message)

            def error(self, message):
                logged.append(message)
                return real_logger.error(message)

        recorder.get_logger = lambda: CapturingLogger()
        test_driver = Node("recording_guard_test_driver")
        joint_pub = test_driver.create_publisher(JointState, "/qa/joint_states", 10)
        connected_pub = test_driver.create_publisher(Bool, "/qa/connected", 10)
        client = test_driver.create_client(ManageRecording, "/recording/manage")
        joint_message = JointState()
        joint_message.name = [f"joint_{index}" for index in range(1, 7)]
        joint_message.position = [0.0] * 6
        test_driver.create_timer(
            0.05, lambda: (joint_pub.publish(joint_message), connected_pub.publish(Bool(data=True)))
        )
        executor = MultiThreadedExecutor(num_threads=3)
        executor.add_node(recorder)
        executor.add_node(test_driver)
        spin_thread = threading.Thread(target=executor.spin, name="recording-guard-test", daemon=True)
        spin_thread.start()
        assert client.wait_for_service(timeout_sec=5.0)
        deadline = time.monotonic() + 5.0
        while (
            "/qa/joint_states" not in recorder._last_receipt_wall_ns
            or recorder._arm_connected.get("qa") is not True
        ) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert recorder._arm_connected.get("qa") is True

        start = ManageRecording.Request()
        start.command = ManageRecording.Request.START
        start.profile = "guard-test"
        start.duration_sec = 0
        start.record_cameras = False
        future = client.call_async(start)
        deadline = time.monotonic() + 8.0
        while not future.done() and time.monotonic() < deadline:
            time.sleep(0.01)
        started = future.result()
        assert started.success is True, started.message
        assert started.state == "RECORDING"

        deadline = time.monotonic() + wait_sec
        while recorder._state.value != "READY" and time.monotonic() < deadline:
            time.sleep(0.05)
        manifest_path = tmp_path / "sessions" / started.session_id / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
        start_lines = [line for line in logged if line.startswith("recording service START")]
        assert start_lines and "duration_sec=0 (unlimited)" in start_lines[0]
        assert "/recording_guard_test_driver" in start_lines[0]
        return started.session_id, recorder._state.value, manifest
    finally:
        if executor is not None:
            executor.shutdown()
        if spin_thread is not None:
            spin_thread.join(timeout=2.0)
        if test_driver is not None:
            test_driver.destroy_node()
        if recorder is not None:
            recorder.destroy_node()
        rclpy.shutdown()
        if previous_domain is None:
            os.environ.pop("ROS_DOMAIN_ID", None)
        else:
            os.environ["ROS_DOMAIN_ID"] = previous_domain


def test_unlimited_start_stops_at_max_session_sec(tmp_path):
    session_id, state, manifest = _run_guarded_session(
        tmp_path, {"max_session_sec": 1, "stop_free_space_bytes": 0}, wait_sec=6.0
    )
    assert session_id
    assert state == "READY"
    assert manifest["state"] == "READY"


def test_unlimited_start_stops_below_the_disk_floor(tmp_path):
    # No disk has an exabyte free, so the floor trips on the first check.
    session_id, state, manifest = _run_guarded_session(
        tmp_path, {"max_session_sec": 0, "stop_free_space_bytes": 10**18}, wait_sec=6.0
    )
    assert session_id
    assert state == "READY"
    assert manifest["state"] == "READY"
