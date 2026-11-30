"""Read-only ROS-to-Web bridge for recording operations and lightweight visualization.

It independently subscribes to the live driver/clipper outputs and sends only a
coalesced snapshot at ``web_state_hz``.  It is not on the recorder's write path: losing
this node, a WebSocket client, or a low-resolution preview must leave recording intact.
The Three.js visualization should reuse only the existing Web Control live URDF model.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

from ament_index_python.packages import get_package_share_directory
import rclpy
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.clock import Clock, ClockType
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from geometry_msgs.msg import PointStamped, PoseStamped, TwistStamped
from rclpy.qos import QoSDurabilityPolicy, QoSProfile, QoSReliabilityPolicy, qos_profile_sensor_data
from sensor_msgs.msg import Image, JointState
from std_msgs.msg import Bool, Float64, Int32, String

from gripper_ros2_msgs.msg import GripperLimits

from realman_msgs.msg import CartesianVelocityState
from realman_recording_msgs.msg import RecordingStatus
from realman_recording_msgs.srv import ManageRecording
from .camera_rate import CameraRateTracker, expected_fps_by_camera
from .camera_workers import LatestFramePreview, PreviewFrame, downscale_jpeg, image_to_jpeg, load_camera_sources
from .layout_manifest import build_recording_manifest
from .pika_axes import PikaAxesCache
from .pika_axis_calibration import calibrate_axes
from .pika_motion import PikaMotionCache
from .pika_recalibrate import call_helper, recalibrate, validate_helper_url
from .quality_events import load_quality_reasons
from .rerun_adapter import RerunVisualizationAdapter
from .web_server import RecordingWebServer
from .web_protocol import safe_coordinate_subset


# rclpy infers an empty Python list default as a byte_array parameter, so these
# string-array parameters use a one-element [""] default to pin the type to
# string_array. The params file supplies the real values at runtime.
class RecordingWebBridgeNode(Node):
    """Serve only recording controls and live read-only state to browser clients."""

    def __init__(self) -> None:
        super().__init__("recording_web_bridge")
        package_share = Path(get_package_share_directory("realman_recording"))
        config_root = Path(os.environ.get("REALMAN_CONFIG_ROOT", str(Path.cwd() / "config")))
        description_root = get_package_share_directory("rm65_description")
        self.declare_parameter("layout_config_file", str(config_root / "ros" / "three_robots.yaml"))
        self.declare_parameter("description_root", description_root)
        self.declare_parameter("bind_host", "127.0.0.1")
        self.declare_parameter("port", 8770)
        self.declare_parameter("web_state_hz", 10.0)
        self.declare_parameter("rerun_enabled", False)
        self.declare_parameter("rerun_hz", 10.0)
        self.declare_parameter("rerun_spawn", False)
        self.declare_parameter("rerun_application_id", "realman_recording")
        self.declare_parameter("preview_enabled", False)
        self.declare_parameter("preview_width", 640)
        self.declare_parameter("preview_height", 360)
        self.declare_parameter("preview_fps", 5.0)
        self.declare_parameter("camera_ids", [""])
        self.declare_parameter("camera_image_topics", [""])
        # Per-camera receive-rate health on the live tiles. One expected fps applies to
        # every camera, or give one per camera_ids entry; <= 0 disables the low-rate flag.
        self.declare_parameter("camera_expected_fps", [30.0])
        self.declare_parameter("camera_rate_window_sec", 2.0)
        self.declare_parameter("camera_stale_after_sec", 1.0)
        self.declare_parameter("camera_low_fps_ratio", 0.7)
        self.declare_parameter("arm_namespaces", ["l", "m", "r"])
        self.declare_parameter("arm_velocity_topics", [""])
        self.declare_parameter("gripper_position_topics", [""])
        self.declare_parameter("gripper_torque_topics", [""])
        self.declare_parameter("gripper_alarm_topics", [""])
        # gripper_manager publishes each gripper's effective open/close limits
        # (gripper.yaml plus :8765 overrides) latched on /<gripper>/limits; the
        # dashboard's 开合度 is computed from these, never from hardcoded values.
        self.declare_parameter("gripper_limits_topics", [""])
        # Pika tracker poses (PoseStamped) and the teleop velocity command
        # (TwistStamped, published only while a side is STARTed), shown read-only.
        self.declare_parameter("pika_sides", [""])
        self.declare_parameter("pika_pose_topics", [""])
        self.declare_parameter("pika_command_velocity_topics", [""])
        # Mapper Pika base axes for the :8770 坐标轴标定 button; "" hides it.
        self.declare_parameter("pika_axes_calibration_topic", "")
        self.declare_parameter("pika_base_position_topics", [""])
        # Host pika_process_helper reached over a loopback tunnel; "" hides the :8770 重标定 button.
        self.declare_parameter("pika_helper_url", "")
        self.declare_parameter("pika_helper_timeout_sec", 90.0)
        self.declare_parameter("static_root", str(package_share / "static"))
        self.declare_parameter("recording_root", "/data/realman-recordings")
        self.declare_parameter("lerobot_export_dir", "/data/realman-recordings/lerobot")
        # Deviation reasons shown and accepted by the replay editor (same file as the recorder).
        self.declare_parameter("quality_reasons_path", str(config_root / "recording" / "quality_reasons.yaml"))

        self._callback_group = ReentrantCallbackGroup()
        # Explicitly retain the same ROS 2 SYSTEM_TIME domain used by the recorder.
        # This viewer timestamp is observability metadata only; it never enters MCAP.
        self._wall_clock = Clock(clock_type=ClockType.SYSTEM_TIME)
        self._arms = tuple(str(item) for item in self.get_parameter("arm_namespaces").value)
        velocity_topics = tuple(
            str(item) for item in self.get_parameter("arm_velocity_topics").value if str(item)
        )
        if velocity_topics and len(velocity_topics) != len(self._arms):
            raise ValueError("arm_velocity_topics must be empty or match arm_namespaces length")
        self._velocity_topics_by_arm = dict(zip(self._arms, velocity_topics))
        self._joint_positions: dict[str, list[float]] = {}
        self._connections: dict[str, bool] = {}
        self._coordinates: dict[str, dict[str, Any]] = {}
        self._cartesian_velocity: dict[str, dict[str, Any]] = {}
        self._gripper: dict[str, dict[str, float | bool | int]] = {}
        self._gripper_limits: dict[str, dict[str, int]] = {}
        self._recording_status: dict[str, Any] = {
            "state": "IDLE",
            "diagnostics_json": "{}",
            "scheduled_start_walltime_ns": 0,
        }
        self._preview_lock = threading.Lock()
        self._preview_frames: dict[str, PreviewFrame] = {}
        self._rerun_preview_wall_ns: dict[str, int] = {}
        # Keep every configured camera visible in the dashboard, even when preview
        # decoding is disabled or a source has not produced its first frame yet.
        self._camera_sources = load_camera_sources(self)
        self._preview_worker: LatestFramePreview | None = self._create_preview_worker()
        camera_ids = [source.camera_id for source in self._camera_sources]
        self._camera_rates = CameraRateTracker(
            camera_ids,
            expected_fps=expected_fps_by_camera(camera_ids, self.get_parameter("camera_expected_fps").value),
            window_sec=float(self.get_parameter("camera_rate_window_sec").value),
            stale_after_sec=float(self.get_parameter("camera_stale_after_sec").value),
            low_fps_ratio=float(self.get_parameter("camera_low_fps_ratio").value),
        )
        # Full-resolution camera images are only needed for the lossy preview.
        # When preview is disabled, skip these subscriptions entirely: deserialising
        # ~4 x 640x480 frames per second would otherwise saturate the executor and
        # starve the snapshot timer.
        if self._preview_worker is not None:
            for source in self._camera_sources:
                self.create_subscription(
                    Image, source.image_topic,
                    lambda message, selected=source.camera_id: self._preview_image(selected, message),
                    10, callback_group=self._callback_group,
                )
        self._rerun = RerunVisualizationAdapter(
            application_id=str(self.get_parameter("rerun_application_id").value),
            spawn=bool(self.get_parameter("rerun_spawn").value),
        ) if bool(self.get_parameter("rerun_enabled").value) else None
        if self._rerun is not None and not self._rerun.enabled:
            self.get_logger().warn(
                "Rerun is enabled in configuration but rerun-sdk is unavailable; "
                "continuing without Rerun visualization"
            )

        for arm in self._arms:
            self.create_subscription(
                JointState, f"/{arm}/joint_states", lambda message, selected=arm: self._joint_state(selected, message),
                10, callback_group=self._callback_group,
            )
            self.create_subscription(
                Bool, f"/{arm}/connected", lambda message, selected=arm: self._connection(selected, message),
                10, callback_group=self._callback_group,
            )
            self.create_subscription(
                String, f"/{arm}/coordinates/state", lambda message, selected=arm: self._coordinates_message(selected, message),
                10, callback_group=self._callback_group,
            )
            velocity_topic = self._velocity_topics_by_arm.get(arm)
            if velocity_topic:
                self.create_subscription(
                    CartesianVelocityState, velocity_topic,
                    lambda message, selected=arm: self._cartesian_velocity_message(selected, message),
                    10, callback_group=self._callback_group,
                )
        self._register_gripper_subscriptions()
        self._pika = PikaMotionCache(
            self.get_parameter("pika_sides").value,
            self.get_parameter("pika_pose_topics").value,
            self.get_parameter("pika_command_velocity_topics").value,
        )
        self._register_pika_subscriptions()
        self._pika_axes = PikaAxesCache(self.get_parameter("pika_sides").value)
        self._pika_axes_topic = str(self.get_parameter("pika_axes_calibration_topic").value)
        self._register_pika_axes_subscriptions()
        self.create_subscription(
            RecordingStatus, "recording/status", self._recording_status_message,
            10, callback_group=self._callback_group,
        )
        self._manifest = build_recording_manifest(self.get_parameter("layout_config_file").value)
        self._pika_helper_url = validate_helper_url(str(self.get_parameter("pika_helper_url").value))
        self._pika_helper_timeout_sec = float(self.get_parameter("pika_helper_timeout_sec").value)
        if self._pika_helper_timeout_sec <= 0.0:
            raise ValueError("pika_helper_timeout_sec must be positive")
        self._manifest["pika_recalibrate"] = bool(self._pika_helper_url)
        self._manifest["pika_axis_calibration"] = bool(self._pika_helper_url and self._pika_axes_topic)
        self._recording_client = self.create_client(ManageRecording, "/recording/manage")
        try:
            quality_reasons = load_quality_reasons(str(self.get_parameter("quality_reasons_path").value))
        except Exception as error:  # noqa: BLE001 - replay still works without reasons
            self.get_logger().error(f"deviation reasons unavailable: {error}")
            quality_reasons = ()
        self._server = RecordingWebServer(
            bind_host=str(self.get_parameter("bind_host").value),
            port=int(self.get_parameter("port").value),
            static_root=str(self.get_parameter("static_root").value),
            manifest=self._manifest,
            description_root=self.get_parameter("description_root").value,
            recording_root=self.get_parameter("recording_root").value,
            lerobot_export_dir=self.get_parameter("lerobot_export_dir").value,
            logger=self.get_logger(),
            export_all=self._export_all,
            quality_reasons=quality_reasons,
            pika_recalibrate=self._pika_recalibrate if self._pika_helper_url else None,
            pika_calibrate_axes=self._pika_calibrate_axes if self._manifest["pika_axis_calibration"] else None,
            pika_helper_status=self._pika_helper_status if self._pika_helper_url else None,
        )
        self._server.start()
        if self._preview_worker is not None:
            self._preview_worker.start()
        rate = float(self.get_parameter("web_state_hz").value)
        if rate <= 0.0:
            raise ValueError("web_state_hz must be positive")
        self._snapshot_timer = self.create_timer(1.0 / rate, self._send_snapshot, callback_group=self._callback_group)
        self._rerun_timer = None
        if self._rerun is not None:
            rerun_rate = float(self.get_parameter("rerun_hz").value)
            if rerun_rate <= 0.0:
                raise ValueError("rerun_hz must be positive when rerun_enabled is true")
            self._rerun_timer = self.create_timer(
                1.0 / rerun_rate,
                self._send_rerun_snapshot,
                callback_group=self._callback_group,
            )
        self.get_logger().info("Recording Web bridge ready: read-only robot and recording status view")

    def destroy_node(self) -> bool:
        if self._preview_worker is not None:
            self._preview_worker.stop()
        if self._rerun is not None:
            self._rerun.close()
        self._server.stop()
        return super().destroy_node()

    def _export_all(self) -> dict[str, Any]:
        """Adopt and queue every pending session via the recorder's ADOPT_ALL command.

        Called on the web server's aiohttp thread: it blocks only that thread on
        ``future.result`` while the main MultiThreadedExecutor completes the response,
        so live snapshot WebSockets are unaffected by a slow recorder.
        """
        deadline = time.monotonic() + 3.0
        while not self._recording_client.service_is_ready() and time.monotonic() < deadline:
            time.sleep(0.1)
        if not self._recording_client.service_is_ready():
            raise RuntimeError("/recording/manage service is not available")
        request = ManageRecording.Request()
        request.command = ManageRecording.Request.ADOPT_ALL
        future = self._recording_client.call_async(request)
        try:
            # rclpy's Future.result() takes no ``timeout`` kwarg (unlike
            # concurrent.futures), so wait for completion with a bounded poll and
            # then read the result with no arguments.
            deadline = time.monotonic() + 30.0
            while not future.done() and time.monotonic() < deadline:
                time.sleep(0.05)
            if not future.done():
                future.cancel()
                raise RuntimeError("batch export timed out")
            response = future.result()
        except Exception as error:  # noqa: BLE001 - surface a stable web error
            raise RuntimeError(f"batch export failed: {error}") from error
        return {"ok": bool(response.success), "message": response.message, "state": response.state}

    def _pika_recalibrate(self) -> tuple[int, dict[str, Any]]:
        """Runs on the aiohttp worker thread; blocks only it for up to pika_helper_timeout_sec."""
        return recalibrate(
            self._pika_helper_url, self._pika_helper_timeout_sec,
            self._recording_status.get("state"), self._pika.snapshot(time.monotonic_ns()),
        )

    def _pika_calibrate_axes(self) -> tuple[int, dict[str, Any]]:
        """Runs on the aiohttp worker thread; blocks only it for up to pika_helper_timeout_sec."""
        return calibrate_axes(
            self._pika_helper_url, self._pika_helper_timeout_sec,
            self._recording_status.get("state"), self._pika.snapshot(time.monotonic_ns()),
        )

    def _pika_helper_status(self) -> tuple[int, dict[str, Any]]:
        return call_helper(self._pika_helper_url, "status", 5.0)

    def _create_preview_worker(self) -> LatestFramePreview | None:
        """Build a one-slot ROS-image preview compressor when enabled."""
        if not bool(self.get_parameter("preview_enabled").value):
            return None
        width = int(self.get_parameter("preview_width").value)
        height = int(self.get_parameter("preview_height").value)
        # Downscale on the raw frame before the JPEG encode (in _preview_image), so the
        # worker's transform is a no-op fallback for the already-sized frame.
        self._preview_width = width
        self._preview_height = height
        return LatestFramePreview(
            self._preview_frame,
            transform=lambda frame: downscale_jpeg(frame, width=width, height=height),
        )

    def _preview_image(self, camera_id: str, message: Image) -> None:
        """Count the frame for the tile's rate/age, then JPEG-encode it for the preview.

        The receive time is taken before any decode so the rate reflects the image
        topic as this bridge receives it, not how fast the preview keeps up.
        """
        self._camera_rates.record(camera_id, time.monotonic_ns())
        if self._preview_worker is None:
            return
        try:
            jpeg = image_to_jpeg(
                message,
                width=getattr(self, "_preview_width", None),
                height=getattr(self, "_preview_height", None),
            )
        except ValueError:
            return
        self._preview_worker.offer(PreviewFrame(
            camera_id=camera_id,
            capture_monotonic_ns=time.monotonic_ns(),
            capture_wall_ns=self._wall_clock.now().nanoseconds,
            jpeg=jpeg,
        ))

    def _preview_frame(self, frame: PreviewFrame) -> None:
        """Accept the newest decoder output; no recorder or WebSocket work happens here."""
        with self._preview_lock:
            self._preview_frames[frame.camera_id] = frame
        self._server.set_preview(frame.camera_id, frame.jpeg)

    def _register_gripper_subscriptions(self) -> None:
        """Subscribe gripper position/torque/alarm topics into the per-topic cache."""
        for topic in self.get_parameter("gripper_position_topics").value:
            self.create_subscription(
                Float64, str(topic), lambda message, selected=str(topic): self._gripper_value(selected, "position", message.data),
                10, callback_group=self._callback_group,
            )
        for topic in self.get_parameter("gripper_torque_topics").value:
            self.create_subscription(
                Bool, str(topic), lambda message, selected=str(topic): self._gripper_value(selected, "torque_reached", message.data),
                10, callback_group=self._callback_group,
            )
        for topic in self.get_parameter("gripper_alarm_topics").value:
            self.create_subscription(
                Int32, str(topic), lambda message, selected=str(topic): self._gripper_value(selected, "alarm", message.data),
                10, callback_group=self._callback_group,
            )

        latched = QoSProfile(
            depth=1,
            reliability=QoSReliabilityPolicy.RELIABLE,
            durability=QoSDurabilityPolicy.TRANSIENT_LOCAL,
        )
        for topic in self.get_parameter("gripper_limits_topics").value:
            if not str(topic):
                continue
            self.create_subscription(
                GripperLimits, str(topic), lambda message, selected=str(topic): self._gripper_limits_message(selected, message),
                latched, callback_group=self._callback_group,
            )

    def _gripper_limits_message(self, topic: str, message: GripperLimits) -> None:
        """Cache limits under the gripper name, e.g. /gripper_left/limits -> gripper_left."""
        name = topic.strip("/").split("/", 1)[0]
        self._gripper_limits[name] = {
            "open_position": int(message.open_position),
            "close_position": int(message.close_position),
            "min_position": int(message.min_position),
            "max_position": int(message.max_position),
        }

    def _register_pika_subscriptions(self) -> None:
        """Subscribe best-effort so either a reliable or best-effort Pika publisher matches."""
        for side, (pose_topic, command_topic) in self._pika.sides.items():
            self.create_subscription(
                PoseStamped, pose_topic, lambda message, selected=side: self._pika_pose(selected, message),
                qos_profile_sensor_data, callback_group=self._callback_group,
            )
            if command_topic:
                self.create_subscription(
                    TwistStamped, command_topic, lambda message, selected=side: self._pika_command(selected, message),
                    qos_profile_sensor_data, callback_group=self._callback_group,
                )

    def _register_pika_axes_subscriptions(self) -> None:
        if not self._pika_axes_topic:
            return
        latched = QoSProfile(depth=1, reliability=QoSReliabilityPolicy.RELIABLE,
                             durability=QoSDurabilityPolicy.TRANSIENT_LOCAL)
        self.create_subscription(PoseStamped, self._pika_axes_topic, self._pika_axes_message,
                                 latched, callback_group=self._callback_group)
        sides = [str(side) for side in self.get_parameter("pika_sides").value if str(side)]
        topics = [str(topic) for topic in self.get_parameter("pika_base_position_topics").value if str(topic)]
        if len(topics) != len(sides):
            raise ValueError("pika_base_position_topics must match pika_sides length")
        for side, topic in zip(sides, topics):
            self.create_subscription(
                PointStamped, topic,
                lambda message, selected=side: self._pika_axes.update_position(
                    selected, position=(message.point.x, message.point.y, message.point.z),
                    received_ns=time.monotonic_ns()),
                qos_profile_sensor_data, callback_group=self._callback_group,
            )

    def _pika_axes_message(self, message: PoseStamped) -> None:
        stamp = message.header.stamp
        position, orientation = message.pose.position, message.pose.orientation
        self._pika_axes.update_calibration(
            stamp_ms=int(stamp.sec) * 1000 + int(stamp.nanosec) // 1_000_000,
            origin=(position.x, position.y, position.z),
            orientation_xyzw=(orientation.x, orientation.y, orientation.z, orientation.w),
        )

    def _pika_pose(self, side: str, message: PoseStamped) -> None:
        position, orientation = message.pose.position, message.pose.orientation
        self._pika.update_pose(
            side,
            frame_id=message.header.frame_id,
            position=(position.x, position.y, position.z),
            orientation_xyzw=(orientation.x, orientation.y, orientation.z, orientation.w),
            received_ns=time.monotonic_ns(),
        )

    def _pika_command(self, side: str, message: TwistStamped) -> None:
        linear, angular = message.twist.linear, message.twist.angular
        self._pika.update_command(
            side,
            frame_id=message.header.frame_id,
            linear=(linear.x, linear.y, linear.z),
            angular=(angular.x, angular.y, angular.z),
            received_ns=time.monotonic_ns(),
        )

    def _joint_state(self, arm: str, message: JointState) -> None:
        """Cache joint_1..joint_6 positions only when the full set is present."""
        positions = dict(zip(message.name, message.position))
        expected = [f"joint_{index}" for index in range(1, 7)]
        if all(name in positions for name in expected):
            self._joint_positions[arm] = [float(positions[name]) for name in expected]

    def _connection(self, arm: str, message: Bool) -> None:
        self._connections[arm] = bool(message.data)

    def _coordinates_message(self, arm: str, message: String) -> None:
        """Cache only the documented numeric coordinate subset for read-only display."""
        self._coordinates[arm] = safe_coordinate_subset(message.data)

    def _cartesian_velocity_message(self, arm: str, message: CartesianVelocityState) -> None:
        """Cache driver command and measured Cartesian velocity without estimating either.

        The browser uses ``measured_*`` only for the actual-speed arrow.  Both command
        and measured vectors are kept in the driver's declared ``measured_frame_id`` so
        the dashboard can compare control intent with the physical result honestly.
        """
        self._cartesian_velocity[arm] = {
            "commanded_linear_velocity_mps": [float(value) for value in message.commanded_linear_velocity_mps],
            "commanded_angular_velocity_radps": [float(value) for value in message.commanded_angular_velocity_radps],
            "measured_frame_id": str(message.measured_frame_id),
            "measured_linear_velocity_mps": [float(value) for value in message.measured_linear_velocity_mps],
            "measured_angular_velocity_radps": [float(value) for value in message.measured_angular_velocity_radps],
            "measured_valid": bool(message.measured_valid),
            "measured_age_ms": int(message.measured_age_ms),
        }

    def _gripper_value(self, topic: str, field: str, value: Any) -> None:
        self._gripper.setdefault(topic, {})[field] = value

    def _recording_status_message(self, message: RecordingStatus) -> None:
        self._recording_status = {
            "session_id": message.session_id,
            "state": int(message.state),
            "elapsed_sec": float(message.elapsed_sec),
            "remaining_sec": float(message.remaining_sec),
            "accepted_samples": int(message.accepted_samples),
            "dropped_samples": int(message.dropped_samples),
            "cameras_healthy": bool(message.cameras_healthy),
            "detail": message.detail,
            "diagnostics_json": message.diagnostics_json,
            "scheduled_start_walltime_ns": int(message.scheduled_start_walltime_ns),
            "export_progress": float(message.export_progress),
            "export_dir": message.export_dir,
            "export_error": message.export_error,
        }

    def _send_snapshot(self) -> None:
        """Emit at most one lightweight snapshot per timer tick, regardless of driver rate."""
        with self._preview_lock:
            preview_cameras = {
                source.camera_id: self._preview_frames[source.camera_id].capture_wall_ns
                if source.camera_id in self._preview_frames else 0
                for source in self._camera_sources
            }
        pika_now_ns = time.monotonic_ns()
        self._server.send_snapshot(
            {
                "type": "recording_snapshot",
                "recording": self._recording_status,
                "arms": {
                    arm: {
                        "positions_rad": self._joint_positions.get(arm, []),
                        "connected": self._connections.get(arm, False),
                        "coordinate_state": self._coordinates.get(arm, {}),
                        "cartesian_velocity": self._cartesian_velocity.get(arm, {}),
                    }
                    for arm in self._arms
                },
                "grippers": self._gripper,
                "gripper_limits": self._gripper_limits,
                "preview_cameras": preview_cameras,
                # Rates exist only while the preview subscribes to the image topics.
                "camera_stats_enabled": self._preview_worker is not None,
                "camera_stats": self._camera_stats(),
                "pika": {**self._pika.snapshot(pika_now_ns), **self._pika_axes.snapshot(pika_now_ns)},
            }
        )

    def _camera_stats(self) -> dict[str, dict[str, Any]]:
        """Rate/age per camera plus its image topic, so an empty tile can name it."""
        stats = self._camera_rates.snapshot(time.monotonic_ns())
        return {
            source.camera_id: {**stats[source.camera_id], "topic": source.image_topic}
            for source in self._camera_sources
        }

    def _send_rerun_snapshot(self) -> None:
        """Log only timer-coalesced numeric state; Rerun is outside recording's data path."""
        if self._rerun is None:
            return
        try:
            timestamp_ns = self._wall_clock.now().nanoseconds
            self._rerun.offer_snapshot(
                timestamp_ns=timestamp_ns,
                arms={arm: list(values) for arm, values in self._joint_positions.items()},
                grippers={topic: dict(values) for topic, values in self._gripper.items()},
            )
            self._rerun.offer_recording_status(
                timestamp_ns=timestamp_ns,
                state=int(self._recording_status.get("state", 0)),
                elapsed_sec=float(self._recording_status.get("elapsed_sec", 0.0)),
                remaining_sec=float(self._recording_status.get("remaining_sec", 0.0)),
                dropped_samples=int(self._recording_status.get("dropped_samples", 0)),
            )
            with self._preview_lock:
                previews = tuple(self._preview_frames.values())
            for preview in previews:
                if self._rerun_preview_wall_ns.get(preview.camera_id) == preview.capture_wall_ns:
                    continue
                self._rerun.offer_preview(
                    camera_id=preview.camera_id,
                    timestamp_ns=preview.capture_wall_ns,
                    jpeg=preview.jpeg,
                )
                self._rerun_preview_wall_ns[preview.camera_id] = preview.capture_wall_ns
        except Exception as error:  # noqa: BLE001 - Rerun must be a removable observer
            self.get_logger().error(f"Disabling Rerun after visualization error: {error}")
            self._rerun.close()
            self._rerun = None



def main(args: list[str] | None = None) -> None:
    rclpy.init(args=args)
    node = RecordingWebBridgeNode()
    executor = MultiThreadedExecutor()
    executor.add_node(node)
    try:
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        executor.shutdown()
        node.destroy_node()
        rclpy.shutdown()
