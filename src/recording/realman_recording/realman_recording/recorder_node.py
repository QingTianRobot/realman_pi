"""Recording-first ROS 2 node: subscribe, persist locally, and expose session control.

This node is the only owner of recording session state.  It never opens a RealMan SDK,
never commands a robot, never decodes preview images, and never serves browser traffic.
The intentional separation means a browser/client/camera-preview failure cannot block
driver subscriptions or the durable state writer.
"""
from __future__ import annotations

import importlib.util
import json
import queue
import os
import shutil
import threading
import time
from hashlib import sha256
from pathlib import Path
from typing import Any

import rclpy
from rclpy.callback_groups import MutuallyExclusiveCallbackGroup, ReentrantCallbackGroup
from rclpy.clock import Clock, ClockType
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from sensor_msgs.msg import Image

from realman_recording_msgs.msg import AttemptEvent, QualityMark, RecordingStatus
from realman_recording_msgs.srv import ManageRecording as ManageRecordingService

from .attempt_recording import (
    NO_RESULT,
    attempt_goal,
    attempt_tags,
    dataset_routing_error,
    finished_attempt,
    parse_profile_repo_ids,
    repo_id_for_profile,
    started_attempt,
)
from .camera_workers import (
    CameraSource,
    RosImageArchive,
    camera_summary_error_count,
    load_camera_sources,
)
from .lerobot_exporter import ExportRequest, LeRobotExporter
from .export_queue import SerialExportWorker, should_auto_export
from .kinematics import urdf_joint_limits
from .lerobot_schema import schema_from_parameters, session_velocity_topics
from .preflight import PreflightChecker, PreflightRequirements, PreflightResult, configured_required_topics
from .synthetic_arms import parse_synthetic_arms, preflight_arms, preflight_topics
from .provenance import snapshot_optional_file
from .quality_events import MARK_KINDS, LiveQualityTracker, load_quality_reasons
from .session_guard import describe_request, effective_duration_sec, low_disk_stop_reason
from .session_store import SessionState, SessionStore
from .state_archive import McapStateArchive
from .topic_catalog import build_topic_catalog


# rclpy infers an empty Python list default as a byte_array parameter, so these
# string-array parameters use a one-element [""] default to pin the type to
# string_array. The params file supplies the real values at runtime.
_STATUS_CODE = {
    SessionState.IDLE: RecordingStatus.IDLE,
    SessionState.PREPARING: RecordingStatus.PREPARING,
    SessionState.ARMED: RecordingStatus.ARMED,
    SessionState.SCHEDULED: RecordingStatus.SCHEDULED,
    SessionState.COUNTDOWN: RecordingStatus.COUNTDOWN,
    SessionState.RECORDING: RecordingStatus.RECORDING,
    SessionState.FINALIZING: RecordingStatus.FINALIZING,
    SessionState.EXPORTING: RecordingStatus.EXPORTING,
    SessionState.EXPORTED: RecordingStatus.EXPORTED,
    SessionState.READY: RecordingStatus.READY,
    SessionState.FAILED: RecordingStatus.FAILED,
}


class RecordingRecorderNode(Node):
    """Record selected existing ROS observations into an isolated local session."""

    def __init__(self, *, parameter_overrides: list[Any] | None = None) -> None:
        """Create the recorder node, optionally injecting ROS parameters in tests."""
        super().__init__("recording_recorder", parameter_overrides=parameter_overrides)
        self.declare_parameter("recording_root", "/data/realman-recordings")
        self.declare_parameter("lerobot_export_dir", "/data/realman-recordings/lerobot")
        self.declare_parameter("max_state_queue", 10_000)
        self.declare_parameter("arm_namespaces", ["l", "m", "r"])
        self.declare_parameter("arm_action_topics", [""])
        self.declare_parameter("arm_velocity_topics", [""])
        self.declare_parameter("gripper_action_topics", [""])
        self.declare_parameter("lerobot_repo_id", "realman/pi05-three-arm")
        self.declare_parameter("embodiment_id", "realman-rm65-b-three-arm-v1")
        self.declare_parameter("urdf_package", "rm65_description")
        self.declare_parameter("urdf_relative_path", "urdf/RM65-B.urdf")
        self.declare_parameter("urdf_base_link", "base_link")
        self.declare_parameter("base_frames", ["l/base_link", "m/base_link", "r/base_link"])
        self.declare_parameter("ee_links", ["link_6", "link_6", "link_6"])
        self.declare_parameter("joint_names", ["joint_1", "joint_2", "joint_3", "joint_4", "joint_5", "joint_6"])
        self.declare_parameter("cartesian_command_representation", "velocity")
        self.declare_parameter("cartesian_command_frames", ["l/base_link", "m/base_link", "r/base_link"])
        # Path to a solved, immutable calibration result. It is optional for 2D
        # behavior-cloning capture, but must be supplied for geometric datasets.
        self.declare_parameter("calibration_snapshot_path", "")
        self.declare_parameter("calibration_version", "")
        self.declare_parameter("gripper_position_topics", [""])
        self.declare_parameter("gripper_torque_topics", [""])
        self.declare_parameter("gripper_alarm_topics", [""])
        # Explicit PREPARE gate. Keep optional force/alarm/action topics out unless a
        # recording profile genuinely requires them to be live before START.
        self.declare_parameter("preflight_required_topics", [""])
        # Parked ("synthetic") arms: configured arms that are not recorded, e.g. powered off.
        # They keep the three-arm schema but no longer block PREPARE, and export fills their
        # joint states with this parked pose (six degrees per arm) and zero velocity.
        self.declare_parameter("synthetic_arms", [""])
        self.declare_parameter("synthetic_arm_joint_degrees", [0.0])
        self.declare_parameter("camera_ids", [""])
        self.declare_parameter("camera_image_topics", [""])
        # Per-recorder bounded queue for raw ROS image messages; conversion to
        # JPEG and file I/O happen in the archive worker, never in this callback.
        # Full queues drop frames and count the loss without blocking ROS.
        self.declare_parameter("max_camera_image_queue", 64)
        self.declare_parameter("export_target_fps", 10.0)
        self.declare_parameter("export_max_gap_sec", 2.0)
        self.declare_parameter("auto_export_on_stop", True)
        self.declare_parameter("export_workers", 3)
        self.declare_parameter("export_image_workers", 4)
        self.declare_parameter("preflight_max_age_sec", 2.0)
        # A larger fresh-data skew requests asynchronous post-record alignment; it
        # never masks a stale/disconnected sensor, which remains a hard PREPARE fail.
        self.declare_parameter("preflight_alignment_trigger_sec", 0.2)
        self.declare_parameter("alignment_enabled", True)
        self.declare_parameter("preflight_valid_sec", 10.0)
        self.declare_parameter("min_free_space_bytes", 5_000_000_000)
        # Runaway guards (session_guard.py): every session, including duration_sec=0
        # ("until STOP"), ends after max_session_sec, and a running session stops once free
        # space on recording_root falls below stop_free_space_bytes. 0 disables either guard.
        # Keep stop_free_space_bytes below min_free_space_bytes, or a START that just passed
        # preflight is stopped on the next disk check.
        self.declare_parameter("max_session_sec", 1800)
        self.declare_parameter("stop_free_space_bytes", 2_000_000_000)
        # Live deviation marks from :8765 (realman_recording_msgs/QualityMark). They are archived
        # to MCAP like any input and folded into the session's quality.intervals; an empty topic
        # disables the subscription.
        self.declare_parameter("quality_mark_topic", "/recording/quality_mark")
        # config/recording/quality_reasons.yaml: the reason ids a mark may carry.
        self.declare_parameter(
            "quality_reasons_path",
            str(Path(os.environ.get("REALMAN_CONFIG_ROOT", "/opt/rm65_ws/config")) / "recording" / "quality_reasons.yaml"),
        )
        # One session per policy attempt, driven by realman_bt PolicyRun on attempt_topic. Besides
        # /recording/manage this is the only lifecycle input; it takes the same serialized START/STOP
        # path and never interrupts a session someone else started (that attempt is not recorded).
        self.declare_parameter("auto_record_enabled", True)
        self.declare_parameter("attempt_topic", "/recording/attempt")
        self.declare_parameter("auto_record_profile", "policy_rollout")
        self.declare_parameter("auto_record_stop_margin_sec", 10)
        self.declare_parameter("auto_record_adopt_on_stop", True)
        # Camera-less test graphs set this false; on the robot attempts are recorded with cameras.
        self.declare_parameter("auto_record_cameras", True)
        # profile=owner/dataset entries; a profile not listed exports to lerobot_repo_id.
        self.declare_parameter("lerobot_profile_repo_ids", [""])

        self._root = Path(str(self.get_parameter("recording_root").value)).expanduser().resolve()
        # Explicit SYSTEM_TIME ignores simulated ROS time: bag records have one stable
        # wall-time domain for cross-process data alignment and ordinary rosbag tooling.
        self._receipt_wall_clock = Clock(clock_type=ClockType.SYSTEM_TIME)
        self._arms = tuple(str(item) for item in self.get_parameter("arm_namespaces").value)
        self._synthetic_arms = parse_synthetic_arms(
            self._arms,
            self.get_parameter("synthetic_arms").value,
            self.get_parameter("synthetic_arm_joint_degrees").value,
        )
        if self._synthetic_arms:
            self.get_logger().warning(
                "synthetic (parked) arms, not required by PREPARE and filled on export: "
                + ", ".join(sorted(self._synthetic_arms))
            )
        self._lock = threading.RLock()
        # Service callbacks use a reentrant ROS callback group so status/subscription
        # work can continue, but lifecycle commands themselves must be serialized:
        # START consumes the PREPARE result and a concurrent PREPARE must not replace
        # it between admission and writer creation.
        self._service_lock = threading.RLock()
        self._callback_group = ReentrantCallbackGroup()
        for recovered in SessionStore.recover_orphaned_sessions(self._root):
            self.get_logger().warning(
                f"recovered interrupted session {recovered['session_id']} as {recovered['state']}"
            )
        self._store: SessionStore | None = None
        self._archive: McapStateArchive | None = None
        self._camera_worker: RosImageArchive | None = None
        self._cameras_requested = False
        self._state = SessionState.IDLE
        self._deadline_monotonic_ns: int | None = None
        # Why the countdown stops the session: the caller's duration or max_session_sec.
        self._deadline_reason = "countdown elapsed"
        self._disk_check_interval_sec = 5.0
        self._next_disk_check_monotonic = 0.0
        self._guard_stop_pending = False
        self._recorded_topics: set[str] = set()
        # Keep a completed session visible to status consumers after ownership of
        # its writers has been released.  This is metadata only, never a writer.
        self._last_session_id = ""
        self._last_archive_stats = None
        # Preserve the terminal camera result after writers are released.  The
        # status timer must not report a healthy session as unhealthy merely
        # because ``_camera_worker`` has been cleared during finalization.
        self._last_camera_summary: dict[str, dict[str, Any]] = {}
        self._decision_lock = threading.RLock()
        self._last_receipt_wall_ns: dict[str, int] = {}
        self._arm_connected: dict[str, bool] = {}
        self._last_preflight: PreflightResult | None = None
        self._last_alignment_required = False
        self._preflight_valid_until_wall_ns = 0
        self._prepared_cameras = False
        self._scheduled_goal: Any | None = None
        self._scheduled_start_wall_ns = 0
        self._scheduled_starting = False
        # LeRobot export state relayed through /recording/status for the web dashboard.
        self._export_progress = 0.0
        self._export_dir = ""
        self._export_error = ""
        # One daemon worker serializes every adopted session's export so conversions
        # never overlap and never run on the ROS executor.  START/STOP never block.
        self._export_worker = SerialExportWorker(
            self._run_export_job,
            on_error=self._on_export_job_error,
            max_workers=int(self.get_parameter("export_workers").value),
        )
        self._export_worker.start()

        self._quality_topic = str(self.get_parameter("quality_mark_topic").value)
        try:
            self._quality_reasons = tuple(
                reason.id for reason in load_quality_reasons(str(self.get_parameter("quality_reasons_path").value))
            )
        except Exception as error:  # noqa: BLE001 - a bad reason file must not stop recording
            self.get_logger().error(f"deviation reasons unavailable, marks carry no reason: {error}")
            self._quality_reasons = ()
        # Marks are applied in arrival order: a reentrant group could run D and its reason at once.
        self._quality_callback_group = MutuallyExclusiveCallbackGroup()
        # Live marks of the active session; None while nothing records.
        self._quality_tracker: LiveQualityTracker | None = None
        self._dropped_marks = 0
        # Counts OSError failures writing the partial manifest; recording continues.
        self._quality_write_errors = 0
        self._session_profile = ""
        # The policy attempt the active session records (auto_record_* parameters, Task 7).
        self._attempt: dict[str, Any] | None = None
        self._attempt_open = False  # the attempt still waits for its RESULT
        self._auto_session = False  # the active session was opened for an attempt
        self._auto_record_last_error = ""
        self._auto_record_counters = {"ignored_busy": 0, "start_failed": 0, "result_ignored": 0}
        self._profile_repo_ids = parse_profile_repo_ids(self.get_parameter("lerobot_profile_repo_ids").value)

        self._topic_types: dict[str, str] = {}
        self._register_subscriptions()
        self._register_camera_subscriptions()
        self._status_publisher = self.create_publisher(RecordingStatus, "recording/status", 10)
        self._status_timer = self.create_timer(0.1, self._tick, callback_group=self._callback_group)
        self._upstream_service = self.create_service(
            ManageRecordingService,
            "recording/manage",
            self._manage_service,
            callback_group=self._callback_group,
        )
        # Attempt events are handled in arrival order on one worker that takes the same lifecycle
        # lock as /recording/manage, so an attempt START never races a service STOP.
        self._attempt_events: queue.Queue[Any] = queue.Queue()
        self._attempt_worker = threading.Thread(
            target=self._attempt_worker_main, name="recording-attempt-worker", daemon=True,
        )
        self._attempt_worker.start()
        stop_floor = int(self.get_parameter("stop_free_space_bytes").value)
        if stop_floor > 0 and stop_floor >= int(self.get_parameter("min_free_space_bytes").value):
            self.get_logger().warning(
                "stop_free_space_bytes is not below min_free_space_bytes: a session admitted near "
                "the preflight floor is stopped on its first disk check"
            )
        if bool(self.get_parameter("auto_record_enabled").value):
            self.create_subscription(
                AttemptEvent, str(self.get_parameter("attempt_topic").value), self._attempt_events.put, 10,
                callback_group=self._quality_callback_group,
            )
        self.get_logger().info(
            "Recording recorder ready: subscribes only to existing ROS outputs; no RealMan SDK ownership."
        )

    def destroy_node(self) -> bool:
        self._attempt_events.put(None)
        self._stop_session(success=False, reason="recording node shutdown")
        return super().destroy_node()

    def _manage_service(
        self, request: ManageRecordingService.Request, response: ManageRecordingService.Response
    ) -> ManageRecordingService.Response:
        """Serialize lifecycle commands while keeping sensor callbacks concurrent."""
        with self._service_lock:
            return self._manage_service_serial(request, response)

    def _manage_service_serial(
        self, request: ManageRecordingService.Request, response: ManageRecordingService.Response
    ) -> ManageRecordingService.Response:
        """Handle bounded upstream lifecycle requests; export work remains asynchronous."""
        self.get_logger().info(describe_request(request, self._manage_client_nodes()))
        adopted: int | None = None
        try:
            if request.command == ManageRecordingService.Request.PREPARE:
                session_id = self._prepare(request)
            elif request.command == ManageRecordingService.Request.START:
                # START runs admission checks internally; no separate PREPARE is required.
                self._prepare(request)
                if self._last_preflight is None or not self._last_preflight.ready:
                    summary = self._last_preflight.summary if self._last_preflight else "preflight unavailable"
                    raise RuntimeError(f"preflight failed: {summary}")
                session_id = self._start_session(request)
            elif request.command == ManageRecordingService.Request.STOP:
                session_id = self._stop_or_cancel(reason="upstream stopped recording")
                if session_id is None:
                    raise RuntimeError("no active recording session to stop")
            elif request.command == ManageRecordingService.Request.ADOPT:
                session_id = self._adopt_session(request.session_id)
            elif request.command == ManageRecordingService.Request.DISCARD:
                session_id = self._discard_session(request.session_id)
            elif request.command == ManageRecordingService.Request.ADOPT_ALL:
                adopted = self._adopt_all_sessions()
                session_id = ""
            else:
                raise ValueError("unsupported recording service command")
            response.success = not (
                request.command == ManageRecordingService.Request.PREPARE
                and (self._last_preflight is None or not self._last_preflight.ready)
            )
            response.session_id = session_id
            response.state = self._state.value
            if request.command == ManageRecordingService.Request.PREPARE and self._last_preflight:
                response.message = self._last_preflight.summary
            elif request.command == ManageRecordingService.Request.STOP:
                response.message = "recording stopped; raw session is READY for ADOPT"
            elif request.command == ManageRecordingService.Request.ADOPT_ALL:
                response.message = f"adopted {adopted} pending session(s)"
            else:
                response.message = "accepted"
        except Exception as error:  # noqa: BLE001 - ROS service callers need a stable error payload
            self.get_logger().error(f"Recording service request failed: {error}")
            response.success = False
            response.session_id = request.session_id
            response.state = self._state.value
            response.message = str(error)
        return response

    def _manage_client_nodes(self) -> list[str]:
        """Nodes holding a client of this recorder's /recording/manage service.

        ROS 2 Humble does not hand the service callback its caller, so the request log names
        every node that could have sent it; a one-shot ``ros2 service call`` shows up as
        ``/_ros2cli_requester_realman_recording_msgs_ManageRecording``.
        """
        service_name = self._upstream_service.srv_name
        if not service_name.startswith("/"):
            # srv_name stays relative ("recording/manage"); the graph reports absolute names.
            service_name = f"{self.get_namespace().rstrip('/')}/{service_name}"
        clients: list[str] = []
        try:
            nodes = self.get_node_names_and_namespaces()
        except Exception:  # noqa: BLE001 - logging must never fail a lifecycle request
            return clients
        for name, namespace in nodes:
            try:
                services = self.get_client_names_and_types_by_node(name, namespace)
            except Exception:  # noqa: BLE001 - a node can leave the graph mid-query
                continue
            if any(service == service_name for service, _types in services):
                clients.append(f"{namespace.rstrip('/')}/{name}")
        return clients

    def _register_subscriptions(self) -> None:
        """Subscribe to every configured input; one callback archives samples to MCAP."""
        catalog = build_topic_catalog(
            self._arms,
            arm_action_topics=self.get_parameter("arm_action_topics").value,
            arm_velocity_topics=self.get_parameter("arm_velocity_topics").value,
            gripper_position_topics=self.get_parameter("gripper_position_topics").value,
            gripper_action_topics=self.get_parameter("gripper_action_topics").value,
            gripper_torque_topics=self.get_parameter("gripper_torque_topics").value,
            gripper_alarm_topics=self.get_parameter("gripper_alarm_topics").value,
            quality_mark_topic=self._quality_topic,
        )
        self._topic_types = {spec.topic: spec.type_name for spec in catalog.values()}
        for spec in catalog.values():
            if spec.topic == self._quality_topic:
                self.create_subscription(
                    spec.message_type, spec.topic, self._record_quality_mark, 50,
                    callback_group=self._quality_callback_group,
                )
                continue
            connected_arm = _connected_arm_from_topic(spec.topic)
            self.create_subscription(
                spec.message_type,
                spec.topic,
                lambda message, selected=spec.topic, arm=connected_arm: self._record_message(
                    selected, message, arm
                ),
                10,
                callback_group=self._callback_group,
            )
        # Canonical v1 records the configured calibration snapshot as immutable camera
        # provenance.  It deliberately does not archive live CameraInfo or /tf_static:
        # adding either requires a versioned topic contract and an exporter that proves
        # it used the same calibration as the raw images, rather than a best-effort
        # runtime transform lookup.

    def _register_camera_subscriptions(self) -> None:
        """Subscribe the driver's raw image topics without entering the state MCAP path."""
        for source in self._camera_sources():
            self.create_subscription(
                Image,
                source.image_topic,
                lambda message, selected=source: self._record_camera_image(selected, message),
                10,
                callback_group=self._callback_group,
            )

    def _record_camera_image(self, source: CameraSource, message: Image) -> None:
        """Queue a raw frame only while recording; encoding and I/O stay off-callback."""
        receipt_wall_ns = self._receipt_wall_clock.now().nanoseconds
        with self._lock:
            self._last_receipt_wall_ns[source.image_topic] = receipt_wall_ns
            archive = self._camera_worker if self._state is SessionState.RECORDING else None
        if archive is not None:
            archive.offer_image(source.camera_id, receipt_wall_ns, message)

    def _prepare(self, request: Any, *, preserve_scheduled_state: bool = False) -> str:
        """Run admission checks without creating a session or opening a writer."""
        with self._lock:
            if self._store is not None or self._state in {SessionState.FINALIZING, SessionState.EXPORTING}:
                raise RuntimeError("cannot preflight while a recording lifecycle is active")
            if self._state is SessionState.SCHEDULED and not preserve_scheduled_state:
                raise RuntimeError("cannot preflight while a recording lifecycle is active")
            if not preserve_scheduled_state:
                self._state = SessionState.PREPARING
            record_cameras = bool(request.record_cameras)
            requirements = self._preflight_requirements(record_cameras)
            now_wall_ns = self._receipt_wall_clock.now().nanoseconds
            last_receipt_wall_ns = dict(self._last_receipt_wall_ns)
            arm_connected = dict(self._arm_connected)

        # Disk inspection is external work. Do not hold the node lock while it runs:
        # driver callbacks must continue updating freshness observations during PREPARE.
        result = PreflightChecker(requirements).evaluate(
            now_wall_ns=now_wall_ns,
            last_receipt_wall_ns=last_receipt_wall_ns,
            arm_connected=arm_connected,
            free_space_bytes=self._free_space_bytes(),
            mcap_available=importlib.util.find_spec("rosbag2_py") is not None,
            camera_available=self._probe_cameras() if record_cameras else {},
        )
        with self._lock:
            if preserve_scheduled_state and self._state is not SessionState.SCHEDULED:
                return ""  # reservation was cancelled while external checks ran
            self._last_preflight = result
            self._last_alignment_required = result.alignment_required
            self._prepared_cameras = record_cameras
            if result.ready:
                valid_sec = float(self.get_parameter("preflight_valid_sec").value)
                if valid_sec <= 0.0:
                    raise ValueError("preflight_valid_sec must be positive")
                self._preflight_valid_until_wall_ns = now_wall_ns + int(valid_sec * 1e9)
                if not preserve_scheduled_state:
                    self._state = SessionState.ARMED
            else:
                self._preflight_valid_until_wall_ns = 0
                if not preserve_scheduled_state:
                    self._state = SessionState.IDLE
            return ""

    def _start_session(self, goal: Any, *, scheduled_execution: bool = False) -> str:
        """Open a session/MCAP writer now, or park a future start as SCHEDULED.

        ``scheduled_execution`` marks a re-entry after the requested wall-time, when a
        reservation already exists; otherwise a positive ``start_at_walltime_ns`` only
        arms the SCHEDULED state and returns without opening any writer.
        """
        with self._lock:
            if self._store is not None:
                raise RuntimeError("a recording session is already active")
            if self._state in {SessionState.FINALIZING, SessionState.EXPORTING}:
                raise RuntimeError("previous recording session is still finalizing")
            now_wall_ns = self._receipt_wall_clock.now().nanoseconds
            scheduled_at = int(getattr(goal, "start_at_walltime_ns", 0))
            if scheduled_execution and (
                self._state is not SessionState.SCHEDULED or self._scheduled_goal is not goal
            ):
                raise RuntimeError("scheduled recording was cancelled before writers started")
            self._require_valid_preflight(now_wall_ns, record_cameras=bool(goal.record_cameras))
            if not scheduled_execution:
                if scheduled_at > now_wall_ns:
                    self._scheduled_goal = goal
                    self._scheduled_start_wall_ns = scheduled_at
                    self._scheduled_starting = False
                    self._state = SessionState.SCHEDULED
                    return ""
                if scheduled_at and scheduled_at < now_wall_ns:
                    raise ValueError("start_at_walltime_ns is in the past")
            # Validate camera configuration before allocating a session/MCAP writer.
            camera_sources = self._camera_sources() if goal.record_cameras else ()
            store = SessionStore(self._root)
            session = store.create(
                {
                    "profile": goal.profile.strip(),
                    "task": goal.task.strip(),
                    "record_cameras": bool(goal.record_cameras),
                    "duration_sec": int(goal.duration_sec),
                    "start_at_walltime_ns": scheduled_at,
                    "topic_types": self._topic_types,
                    "preflight": self._preflight_payload(),
                    # Parked arms of this session: the exporter fills their joint states with
                    # this pose and their velocity with zero, and lists what it synthesized.
                    "synthetic_arms": {
                        arm: {"joint_positions_rad": list(pose), "velocity": "zero",
                              "source": "synthetic_arms parameter (arm not recorded)"}
                        for arm, pose in self._synthetic_arms.items()
                    },
                    "alignment": {
                        "enabled": bool(self.get_parameter("alignment_enabled").value),
                        "required": self._last_alignment_required,
                        "state": (
                            "REQUESTED" if self._last_alignment_required and bool(self.get_parameter("alignment_enabled").value)
                            else "NOT_REQUIRED"
                        ),
                    },
                    "canonical_config": {
                        "repo_id": repo_id_for_profile(
                            goal.profile, self._profile_repo_ids, str(self.get_parameter("lerobot_repo_id").value)
                        ),
                        "arms": list(self._arms),
                        "arm_action_topics": [str(item) for item in self.get_parameter("arm_action_topics").value if str(item)],
                        "arm_velocity_topics": [str(item) for item in self.get_parameter("arm_velocity_topics").value if str(item)],
                        "gripper_position_topics": [str(item) for item in self.get_parameter("gripper_position_topics").value if str(item)],
                        "gripper_action_topics": [str(item) for item in self.get_parameter("gripper_action_topics").value if str(item)],
                        "camera_ids": [str(item) for item in self.get_parameter("camera_ids").value if str(item)],
                    },
                },
                started_realtime_ns=now_wall_ns,
                started_monotonic_ns=time.monotonic_ns(),
            )
            try:
                # FK must use the exact robot model that applied when raw data was
                # recorded.  A later package upgrade must not silently alter export.
                urdf_source = self._resolve_urdf_source()
                snapshot = session.directory / "metadata" / "robot.urdf"
                snapshot.parent.mkdir(mode=0o750)
                shutil.copy2(urdf_source, snapshot)
                calibration = snapshot_optional_file(
                    str(self.get_parameter("calibration_snapshot_path").value),
                    session.directory / "metadata", "camera_calibration.yaml",
                    version=str(self.get_parameter("calibration_version").value),
                )
                store.update_metadata(canonical={
                    "embodiment_id": str(self.get_parameter("embodiment_id").value),
                    "urdf_package": str(self.get_parameter("urdf_package").value),
                    "urdf_relative_path": str(self.get_parameter("urdf_relative_path").value),
                    "urdf_base_link": str(self.get_parameter("urdf_base_link").value),
                    "urdf_snapshot": "metadata/robot.urdf",
                    "urdf_sha256": sha256(snapshot.read_bytes()).hexdigest(),
                    "joint_names": list(self.get_parameter("joint_names").value),
                    "joint_limits": urdf_joint_limits(
                        snapshot, self.get_parameter("joint_names").value
                    ),
                    "base_frames": list(self.get_parameter("base_frames").value),
                    "ee_links": list(self.get_parameter("ee_links").value),
                    "cartesian_command_representation": str(self.get_parameter("cartesian_command_representation").value),
                    "cartesian_command_frames": list(self.get_parameter("cartesian_command_frames").value),
                    "calibration": calibration,
                    "capabilities": {
                        "joint_velocity": "derived_from_position",
                        "joint_effort": "not_recorded_by_current_driver",
                        "action_executed": "not_available",
                    },
                })
            except Exception as error:
                store.finalize(
                    False,
                    ended_realtime_ns=self._receipt_wall_clock.now().nanoseconds,
                    reason=f"canonical URDF snapshot failed: {error}",
                )
                raise
            archive = McapStateArchive(int(self.get_parameter("max_state_queue").value))
            try:
                archive.start(session.directory / "state.mcap", self._topic_types)
            except Exception as error:
                # Session creation precedes bag opening, so close its manifest on a
                # storage/plugin/permission failure instead of leaving COUNTDOWN data.
                store.finalize(
                    False,
                    ended_realtime_ns=self._receipt_wall_clock.now().nanoseconds,
                    reason=f"MCAP archive startup failed: {error}",
                )
                raise
            self._store = store
            self._archive = archive
            self._cameras_requested = bool(goal.record_cameras)
            self._recorded_topics = set(self._topic_types)
            self._state = SessionState.RECORDING
            store.transition(self._state)
            self._session_profile = goal.profile.strip()
            self._attempt = None
            self._attempt_open = False
            self._auto_session = False
            self._quality_tracker = LiveQualityTracker(session_start_ns=now_wall_ns, reasons=self._quality_reasons)
            duration_sec, capped = effective_duration_sec(
                int(goal.duration_sec), int(self.get_parameter("max_session_sec").value)
            )
            self._deadline_monotonic_ns = (
                time.monotonic_ns() + duration_sec * 1_000_000_000 if duration_sec > 0 else None
            )
            self._deadline_reason = (
                f"max_session_sec ({duration_sec} s) reached" if capped else "countdown elapsed"
            )
            self._guard_stop_pending = False
            self._next_disk_check_monotonic = 0.0
            self._scheduled_goal = None
            self._scheduled_start_wall_ns = 0
            self._scheduled_starting = False
            self._last_camera_summary = {}
            if goal.record_cameras:
                camera_worker = RosImageArchive(
                    camera_sources,
                    queue_size=int(self.get_parameter("max_camera_image_queue").value),
                )
                self._camera_worker = camera_worker
                try:
                    camera_worker.start(session.directory / "videos")
                except Exception as error:  # noqa: BLE001 - close every writer on admission failure
                    camera_summary = camera_worker.stop()
                    self._camera_worker = None
                    archive_stats = archive.stop()
                    store.finalize(
                        False,
                        ended_realtime_ns=self._receipt_wall_clock.now().nanoseconds,
                        reason=f"camera writer startup failed: {error}",
                        enqueued_samples=archive_stats.enqueued,
                        accepted_samples=archive_stats.accepted,
                        dropped_samples=archive_stats.dropped,
                        write_errors=archive_stats.write_errors,
                        cameras=camera_summary,
                    )
                    self._store = None
                    self._archive = None
                    self._quality_tracker = None
                    self._session_profile = ""
                    self._state = SessionState.FAILED
                    raise
        limit = (
            f"{duration_sec} s, capped by max_session_sec" if capped
            else (f"{duration_sec} s" if duration_sec else "until STOP (no max_session_sec)")
        )
        self.get_logger().info(
            f"recording session {session.session_id} started: profile={goal.profile.strip()!r} "
            f"task={goal.task.strip()!r} cameras={bool(goal.record_cameras)} limit={limit}"
        )
        return session.session_id

    def _preflight_requirements(self, record_cameras: bool) -> PreflightRequirements:
        """Assemble the admission inputs (topics, arms, cameras, limits) from parameters."""
        max_age_sec = float(self.get_parameter("preflight_max_age_sec").value)
        if max_age_sec <= 0.0:
            raise ValueError("preflight_max_age_sec must be positive")
        max_skew_sec = float(self.get_parameter("preflight_alignment_trigger_sec").value)
        if max_skew_sec < 0.0:
            raise ValueError("preflight_alignment_trigger_sec must be non-negative")
        # The declared [""] default is a type-inference sentinel, not a topic.
        base_topics = configured_required_topics(
            tuple(str(topic) for topic in self.get_parameter("preflight_required_topics").value),
            tuple(f"/{arm}/joint_states" for arm in self._arms)
            + tuple(str(topic) for topic in self.get_parameter("gripper_position_topics").value if str(topic))
        )
        # A parked arm publishes nothing; only its joint stream and driver are skipped.
        required_topics = preflight_topics(base_topics, self._synthetic_arms) + (
            tuple(source.image_topic for source in self._camera_sources()) if record_cameras else ()
        )
        camera_ids = tuple(str(item) for item in self.get_parameter("camera_ids").value) if record_cameras else ()
        return PreflightRequirements(
            required_topics=required_topics,
            required_arms=preflight_arms(self._arms, self._synthetic_arms),
            required_cameras=camera_ids,
            max_age_ns=int(max_age_sec * 1e9),
            min_free_space_bytes=int(self.get_parameter("min_free_space_bytes").value),
            alignment_trigger_ns=int(max_skew_sec * 1e9),
        )

    def _low_disk_reason(self) -> str | None:
        """Disk-floor verdict for the running session; a failed probe never stops it."""
        try:
            free_bytes = self._free_space_bytes()
        except OSError:
            return None
        return low_disk_stop_reason(
            free_bytes=free_bytes,
            stop_free_space_bytes=int(self.get_parameter("stop_free_space_bytes").value),
        )

    def _free_space_bytes(self) -> int:
        """Report free space on the nearest existing ancestor of ``recording_root``."""
        candidate = self._root
        while not candidate.exists() and candidate != candidate.parent:
            candidate = candidate.parent
        return shutil.disk_usage(candidate).free

    def _probe_cameras(self) -> dict[str, bool]:
        """Use recent ROS image receipts as camera readiness."""
        now_wall_ns = self._receipt_wall_clock.now().nanoseconds
        max_age_ns = int(float(self.get_parameter("preflight_max_age_sec").value) * 1e9)
        with self._lock:
            return {
                source.camera_id: now_wall_ns - self._last_receipt_wall_ns.get(source.image_topic, 0) <= max_age_ns
                for source in self._camera_sources()
            }

    def _require_valid_preflight(self, now_wall_ns: int, *, record_cameras: bool) -> None:
        """Enforce the fresh, camera-compatible admission check run for this START."""
        if self._last_preflight is None or not self._last_preflight.ready:
            raise RuntimeError("recording admission check did not succeed")
        if now_wall_ns > self._preflight_valid_until_wall_ns:
            raise RuntimeError("successful recording admission check has expired")
        if record_cameras and not self._prepared_cameras:
            raise RuntimeError("START requests cameras but its admission check did not probe cameras")

    def _preflight_payload(self) -> dict[str, Any]:
        result = self._last_preflight
        return {
            "checked_wall_ns": result.checked_wall_ns if result else 0,
            "diagnostics": [item.__dict__ for item in result.diagnostics] if result else [],
        }

    def _diagnostics_json(self) -> str:
        """Preflight diagnostics plus the live marking state; callers hold ``self._lock``."""
        payload = self._preflight_payload()
        payload["quality"] = self._quality_status_locked()
        return json.dumps(payload, separators=(",", ":"))

    def _stop_session(self, *, success: bool, reason: str) -> str | None:
        """Finalize the session: stop archive/camera writers and write the final manifest.

        The durable writers are stopped outside the lock so a slow archive/rosbag close
        cannot block subscription callbacks.  The final READY/FAILED state reflects both
        the requested ``success`` and whether the archive reported write errors.  An attempt
        session that ends before its RESULT (countdown, service STOP, shutdown) records the
        outcome ``no_result``.
        """
        with self._lock:
            store, archive, camera_worker = self._store, self._archive, self._camera_worker
            if store is None or store.session is None:
                return None
            session_id = store.session.session_id
            self.get_logger().info(f"recording session {session_id} stopping: {reason}")
            self._state = SessionState.FINALIZING
            store.transition(self._state)
            self._store = None
            self._archive = None
            self._camera_worker = None
            self._deadline_monotonic_ns = None
            self._quality_tracker = None
            self._session_profile = ""
            unanswered = self._attempt if self._attempt_open else None
            auto_session = self._auto_session
            self._attempt_open = False
            self._auto_session = False
        archive_stats = archive.stop() if archive is not None else None
        camera_summary = camera_worker.stop() if camera_worker is not None else {}
        archive_write_errors = archive_stats.write_errors if archive_stats else 1
        camera_write_errors = camera_summary_error_count(camera_summary)
        final_success = success and archive_write_errors == 0 and camera_write_errors == 0
        final_reason = reason if final_success else (
            f"{reason}; MCAP write/close errors: {archive_write_errors}; "
            f"camera JPEG write errors: {camera_write_errors}"
        )
        if unanswered is not None:
            finished = finished_attempt(unanswered, outcome=NO_RESULT, succeeded=False, reason=reason)
            try:
                store.record_attempt_outcome(finished, auto_tags=attempt_tags(finished))
            except Exception as error:  # noqa: BLE001 - bad data must not wedge FINALIZING
                if isinstance(error, OSError):
                    with self._lock:
                        self._quality_write_errors += 1
                self.get_logger().error(
                    f"attempt outcome write failed for {session_id}: {error}"
                )
        store.finalize(
            final_success,
            ended_realtime_ns=self._receipt_wall_clock.now().nanoseconds,
            reason=final_reason,
            enqueued_samples=archive_stats.enqueued if archive_stats else 0,
            accepted_samples=archive_stats.accepted if archive_stats else 0,
            dropped_samples=archive_stats.dropped if archive_stats else 0,
            write_errors=archive_write_errors,
            camera_write_errors=camera_write_errors,
            cameras=camera_summary,
        )
        with self._lock:
            self._last_session_id = session_id
            self._last_archive_stats = archive_stats
            self._last_camera_summary = camera_summary
            self._state = SessionState.READY if final_success else SessionState.FAILED
        # Auto-export enqueues a clean STOP for conversion; a FAILED session (write
        # errors) is never adopted.  auto_export_on_stop=false restores the manual
        # ADOPT-only flow; attempt sessions follow auto_record_adopt_on_stop instead.
        if should_auto_export(
            auto_export_on_stop=bool(self.get_parameter("auto_export_on_stop").value)
            or (auto_session and bool(self.get_parameter("auto_record_adopt_on_stop").value)),
            final_success=final_success,
        ):
            self._adopt_session(session_id)
        return session_id

    def _stop_or_cancel(self, *, reason: str) -> str | None:
        """Stop durable writers, or cancel a scheduled start before any writer exists."""
        with self._lock:
            if self._state is SessionState.SCHEDULED:
                self._scheduled_goal = None
                self._scheduled_start_wall_ns = 0
                self._scheduled_starting = False
                self._state = SessionState.ARMED
                self.get_logger().info(f"scheduled recording cancelled: {reason}")
                return ""
        return self._stop_session(success=True, reason=reason)

    def _session_directory(self, session_id: str) -> Path:
        """Resolve one generated ID beneath recording_root without path traversal."""
        if not session_id or Path(session_id).name != session_id:
            raise ValueError("session_id must be one recording session directory name")
        directory = (self._root / session_id).resolve()
        if directory.parent != self._root or not directory.is_dir():
            raise ValueError("recording session does not exist beneath recording_root")
        return directory

    def _adopt_session(self, session_id: str) -> str:
        """Mark a clean finalized session adopted and queue its exporter worker."""
        directory = self._session_directory(session_id)
        with self._decision_lock:
            SessionStore.adopt_final_session(
                directory,
                requested_realtime_ns=self._receipt_wall_clock.now().nanoseconds,
            )
        self._queue_export(directory, session_id)
        return session_id

    def _adopt_all_sessions(self) -> int:
        """Adopt and queue every still-PENDING session, skipping any that cannot adopt.

        Each session is adopted independently so one bad manifest (write errors, wrong
        state) never aborts the batch: the offending session is logged and left PENDING
        for manual handling, while the rest continue to export.
        """
        adopted = 0
        for session_id in SessionStore.pending_session_ids(self._root):
            try:
                self._adopt_session(session_id)
                adopted += 1
            except Exception as error:  # noqa: BLE001 - one bad session must not stop the batch
                self.get_logger().warning(f"adopt-all skipped {session_id}: {error}")
        return adopted

    def _queue_export(self, directory: Path, session_id: str) -> None:
        """Enqueue the session for the single serialized worker after adoption."""
        self._export_worker.enqueue(session_id)

    def _run_export_job(self, session_id: str) -> None:
        """Worker callback: resolve the session id and run one export."""
        self._export_adopted_session(self._session_directory(session_id))

    def _on_export_job_error(self, session_id: str, error: BaseException) -> None:
        """Log a worker-thread failure so a bad job never kills the queue silently."""
        self.get_logger().error(f"LeRobot export worker failed for {session_id}: {error}")

    def _discard_session(self, session_id: str) -> str:
        """Logically discard a finalized session while retaining raw artifacts for audit."""
        directory = self._session_directory(session_id)
        with self._decision_lock:
            SessionStore.discard_final_session(
                directory,
                discarded_realtime_ns=self._receipt_wall_clock.now().nanoseconds,
            )
        return session_id

    def _export_adopted_session(self, directory: Path) -> None:
        """Run expensive LeRobot conversion away from every ROS callback/executor thread."""
        export_root = Path(str(self.get_parameter("lerobot_export_dir").value))
        # This is one append-only v3 dataset.  A session becomes one episode, rather
        # than creating a v2-shaped dataset directory per session.
        output_dir = export_root
        # Re-check DISCARDED atomically with the RUNNING mark.  DISCARD also takes
        # ``_decision_lock``, so it can only land before this critical section (skip)
        # or after it (rejected: the session is already RUNNING); it can never
        # interleave the re-check and the mark to slip a discarded session into export.
        profile = ""
        session_manifest: dict = {}
        with self._decision_lock:
            try:
                manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
                session_manifest = manifest if isinstance(manifest, dict) else {}
                decision = manifest.get("decision") if isinstance(manifest, dict) else None
                metadata = manifest.get("metadata") if isinstance(manifest, dict) else None
                profile = str(metadata.get("profile", "")) if isinstance(metadata, dict) else ""
            except (OSError, json.JSONDecodeError):
                decision = None
            if decision == "DISCARDED":
                self.get_logger().info(f"LeRobot export skipped: {directory.name} was discarded")
                return
            self._export_progress = 0.0
            self._export_dir = ""
            self._export_error = ""
            SessionStore.update_final_manifest(
                directory,
                export={
                    "state": "RUNNING",
                    "started_realtime_ns": self._receipt_wall_clock.now().nanoseconds,
                },
            )
        try:
            default_repo_id = str(self.get_parameter("lerobot_repo_id").value)
            repo_id = repo_id_for_profile(profile, self._profile_repo_ids, default_repo_id)
            routing_error = dataset_routing_error(output_dir, repo_id, default_repo_id)
            if routing_error:
                raise RuntimeError(routing_error)
            result = LeRobotExporter().export(
                ExportRequest(
                    session_dir=directory,
                    output_dir=output_dir,
                    target_fps=float(self.get_parameter("export_target_fps").value),
                    max_gap_sec=float(self.get_parameter("export_max_gap_sec").value),
                    schema=schema_from_parameters(
                        repo_id=repo_id,
                        fps=float(self.get_parameter("export_target_fps").value),
                        arms=self._arms,
                        arm_action_topics=self.get_parameter("arm_action_topics").value,
                        # Measured EE velocity as recorded in this session (else the
                        # exporter silently falls back to the FK shortest-arc estimate).
                        arm_velocity_topics=session_velocity_topics(
                            session_manifest, self.get_parameter("arm_velocity_topics").value
                        ),
                        gripper_position_topics=self.get_parameter("gripper_position_topics").value,
                        gripper_action_topics=self.get_parameter("gripper_action_topics").value,
                        camera_ids=self.get_parameter("camera_ids").value,
                        joint_names=self.get_parameter("joint_names").value,
                        embodiment_id=str(self.get_parameter("embodiment_id").value),
                        urdf_package=str(self.get_parameter("urdf_package").value),
                        urdf_relative_path=str(self.get_parameter("urdf_relative_path").value),
                        urdf_base_link=str(self.get_parameter("urdf_base_link").value),
                        base_frames=self.get_parameter("base_frames").value,
                        ee_links=self.get_parameter("ee_links").value,
                        cartesian_command_representation=str(self.get_parameter("cartesian_command_representation").value),
                        cartesian_command_frames=self.get_parameter("cartesian_command_frames").value,
                    ),
                    progress_callback=self._export_progress_callback,
                    image_workers=int(self.get_parameter("export_image_workers").value),
                )
            )
        except Exception as error:  # noqa: BLE001 - failure is persisted for upstream polling
            with self._decision_lock:
                self._export_progress = 0.0
                self._export_error = str(error)
                SessionStore.update_final_manifest(
                    directory,
                    export={
                        "state": "FAILED",
                        "message": str(error),
                        "ended_realtime_ns": self._receipt_wall_clock.now().nanoseconds,
                    },
                )
            self.get_logger().error(f"LeRobot export failed for {directory.name}: {error}")
        else:
            with self._decision_lock:
                self._export_progress = 1.0
                self._export_dir = str(result)
                self._export_error = ""
                SessionStore.update_final_manifest(
                    directory,
                    export={
                        "state": "SUCCEEDED",
                        "result": str(result),
                        "ended_realtime_ns": self._receipt_wall_clock.now().nanoseconds,
                    },
                )

    def _resolve_urdf_source(self) -> Path:
        """Resolve the installed description package before a session is opened."""
        try:
            from ament_index_python.packages import get_package_share_directory
        except ImportError as error:
            raise RuntimeError("ament_index_python is required to snapshot the configured URDF") from error
        package = str(self.get_parameter("urdf_package").value)
        relative = str(self.get_parameter("urdf_relative_path").value)
        candidate = Path(get_package_share_directory(package)) / relative
        if not candidate.is_file():
            raise RuntimeError(f"configured URDF does not exist: {candidate}")
        return candidate.resolve()

    def _export_progress_callback(self, done: int, total: int) -> None:
        """Relay exporter frame progress to the status publisher (and web dashboard)."""
        with self._decision_lock:
            self._export_progress = (done / total) if total > 0 else 1.0

    def _record_message(self, topic: str, message: Any, connected_arm: str | None = None) -> None:
        """Freshness/receipt bookkeeping plus a non-blocking archive enqueue."""
        receipt_wall_ns = self._receipt_wall_clock.now().nanoseconds
        with self._lock:
            self._last_receipt_wall_ns[topic] = receipt_wall_ns
            if connected_arm is not None:
                self._arm_connected[connected_arm] = bool(message.data)
            archive = self._archive
            should_record = self._state is SessionState.RECORDING and topic in self._recorded_topics
        if archive is not None and should_record:
            # MCAP/rosbag2 record time is the same epoch-based ROS SYSTEM_TIME receipt
            # domain used by the JPEG archive and LeRobot exporter alignment.
            archive.enqueue(topic, message, receipt_wall_ns)

    def _record_quality_mark(self, message: QualityMark) -> None:
        """Archive a live mark like any input, then fold it into the session's intervals."""
        self._record_message(self._quality_topic, message)
        receipt_wall_ns = self._receipt_wall_clock.now().nanoseconds
        stamp_ns = message.stamp.sec * 1_000_000_000 + message.stamp.nanosec
        kind = MARK_KINDS[message.kind] if message.kind < len(MARK_KINDS) else ""
        with self._lock:
            tracker, store = self._quality_tracker, self._store
            if tracker is None or store is None:
                self._dropped_marks += 1
                return
            tracker.apply(kind, stamp_ns, message.reason, now_ns=receipt_wall_ns)
            # Rejected marks change rejected_marks, so the partial is rewritten either way.
            try:
                store.update_quality(self._quality_payload_locked())
            except OSError as error:
                self._quality_write_errors += 1
                self.get_logger().error(
                    f"quality mark write failed for {store.session.session_id}: {error}"
                )

    def _quality_payload_locked(self) -> dict[str, Any]:
        """The active session's quality block; callers hold ``self._lock``."""
        tracker = self._quality_tracker
        return {
            "revision": 0,
            "attempt": self._attempt,
            "intervals": tracker.intervals() if tracker is not None else [],
            "rejected_marks": tracker.rejected if tracker is not None else 0,
        }

    def _quality_status_locked(self) -> dict[str, Any]:
        """Marking state for /recording/status (the :8765 strip); callers hold ``self._lock``."""
        tracker = self._quality_tracker
        current = tracker.open_interval() if tracker is not None else None
        attempt = self._attempt if self._store is not None else None
        return {
            "profile": self._session_profile,
            "attempt_id": str((attempt or {}).get("attempt_id", "")),
            "deviating": current is not None,
            "deviation_start_ns": "" if current is None else str(current["start_ns"]),
            "reason": "" if current is None or current["reason"] is None else current["reason"],
            "rejected_marks": tracker.rejected if tracker is not None else 0,
            "dropped_marks": self._dropped_marks,
            "quality_write_errors": self._quality_write_errors,
            "auto_record_last_error": self._auto_record_last_error,
            "auto_record": dict(self._auto_record_counters),
        }

    def _attempt_worker_main(self) -> None:
        """Handle /recording/attempt events one at a time, in arrival order."""
        while True:
            message = self._attempt_events.get()
            if message is None:
                return
            try:
                with self._service_lock:
                    if message.kind == AttemptEvent.START:
                        self._attempt_started(message)
                    elif message.kind == AttemptEvent.RESULT:
                        self._attempt_finished(message)
            except Exception as error:  # noqa: BLE001 - one bad event must not stop the worker
                self.get_logger().error(f"policy attempt event failed: {error}")

    def _attempt_started(self, message: AttemptEvent) -> None:
        """Open one session for a policy attempt, unless something else is recording."""
        # A countdown stop runs on its own thread; give its finalization a moment to finish.
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            with self._lock:
                if self._state is not SessionState.FINALIZING:
                    break
            time.sleep(0.05)
        with self._lock:
            busy = self._store is not None or self._state in {SessionState.SCHEDULED, SessionState.FINALIZING}
            if busy:
                self._auto_record_counters["ignored_busy"] += 1
        if busy:
            self.get_logger().warning(f"policy attempt {message.attempt_id} not recorded: another session is active")
            return
        try:
            attempt = started_attempt(
                attempt_id=message.attempt_id, task=message.task, arm=message.arm, prompt=message.prompt,
                stamp_ns=message.stamp.sec * 1_000_000_000 + message.stamp.nanosec,
            )
            goal = attempt_goal(
                task=message.task,
                max_duration_sec=int(message.max_duration_sec),
                profile=str(self.get_parameter("auto_record_profile").value),
                stop_margin_sec=int(self.get_parameter("auto_record_stop_margin_sec").value),
                record_cameras=bool(self.get_parameter("auto_record_cameras").value),
            )
            self._prepare(goal)
            if self._last_preflight is None or not self._last_preflight.ready:
                summary = self._last_preflight.summary if self._last_preflight else "preflight unavailable"
                raise RuntimeError(f"preflight failed: {summary}")
            self._start_session(goal)
        except Exception as error:  # noqa: BLE001 - an unrecorded attempt still runs
            with self._lock:
                self._auto_record_counters["start_failed"] += 1
                self._auto_record_last_error = str(error)
            self.get_logger().warning(f"policy attempt {message.attempt_id} not recorded: {error}")
            return
        with self._lock:
            self._attempt = attempt
            self._attempt_open = True
            self._auto_session = True
            self._auto_record_last_error = ""
            if self._store is not None:
                try:
                    self._store.update_quality(self._quality_payload_locked())
                except OSError as error:
                    self._quality_write_errors += 1
                    self.get_logger().error(
                        f"attempt quality write failed for {self._store.session.session_id}: {error}"
                    )
        self.get_logger().info(f"recording policy attempt {message.attempt_id}")

    def _attempt_finished(self, message: AttemptEvent) -> None:
        """Write the attempt's outcome into its own session, then stop that session."""
        with self._lock:
            store, attempt = self._store, self._attempt
            if (store is None or attempt is None or not self._attempt_open
                    or attempt["attempt_id"] != message.attempt_id):
                self._auto_record_counters["result_ignored"] += 1
                return
            finished = finished_attempt(
                attempt, outcome=message.outcome, succeeded=message.succeeded, reason=message.reason,
            )
            self._attempt = finished
            self._attempt_open = False
            try:
                store.record_attempt_outcome(finished, auto_tags=attempt_tags(finished))
            except Exception as error:  # noqa: BLE001 - bad data must not skip the stop
                if isinstance(error, OSError):
                    self._quality_write_errors += 1
                self.get_logger().error(
                    f"attempt outcome write failed for {store.session.session_id}: {error}"
                )
        self._stop_session(success=True, reason=f"policy attempt ended: {finished['outcome']}")

    def _tick(self) -> None:
        """Periodic timer: fire due scheduled starts and countdown stops, then publish.

        Heavy work (session stop/start) is pushed to daemon threads so the timer callback
        itself never blocks the executor.
        """
        scheduled_goal = None
        with self._lock:
            if (
                self._state is SessionState.SCHEDULED
                and self._scheduled_goal is not None
                and not self._scheduled_starting
            ):
                if self._receipt_wall_clock.now().nanoseconds >= self._scheduled_start_wall_ns:
                    scheduled_goal = self._scheduled_goal
                    self._scheduled_starting = True
            if self._state is SessionState.RECORDING and self._deadline_monotonic_ns is not None:
                if time.monotonic_ns() >= self._deadline_monotonic_ns:
                    # Timer callback is the authoritative countdown; browser timers are display-only.
                    self._deadline_monotonic_ns = None
                    self._guard_stop_pending = True
                    threading.Thread(
                        target=self._stop_session,
                        kwargs={"success": True, "reason": self._deadline_reason},
                        daemon=True,
                    ).start()
            if (
                self._state is SessionState.RECORDING
                and self._store is not None
                and not self._guard_stop_pending
                and time.monotonic() >= self._next_disk_check_monotonic
            ):
                self._next_disk_check_monotonic = time.monotonic() + self._disk_check_interval_sec
                reason = self._low_disk_reason()
                if reason is not None:
                    self._guard_stop_pending = True
                    self._deadline_monotonic_ns = None
                    self.get_logger().warning(f"stopping recording: {reason}")
                    threading.Thread(
                        target=self._stop_session,
                        kwargs={"success": True, "reason": reason},
                        daemon=True,
                    ).start()
            self._publish_status_locked()
        if scheduled_goal is not None:
            threading.Thread(
                target=self._start_scheduled_session,
                args=(scheduled_goal,),
                name="recording-scheduled-start",
                daemon=True,
            ).start()

    def _start_scheduled_session(self, goal: Any) -> None:
        """Serialize a due scheduled start against explicit lifecycle requests."""
        with self._service_lock:
            self._start_scheduled_session_serial(goal)

    def _start_scheduled_session_serial(self, goal: Any) -> None:
        """Re-check health at the requested wall-time without blocking ROS callbacks."""
        try:
            self._prepare(goal, preserve_scheduled_state=True)
            with self._lock:
                if self._state is not SessionState.SCHEDULED or self._scheduled_goal is not goal:
                    return  # STOP cancelled the reservation while PREPARE was running.
                if self._last_preflight is None or not self._last_preflight.ready:
                    raise RuntimeError("scheduled PREPARE failed")
            self._start_session(goal, scheduled_execution=True)
        except Exception as error:  # noqa: BLE001 - publish lifecycle failure to every client
            with self._lock:
                if self._state is SessionState.SCHEDULED and self._scheduled_goal is goal:
                    self._scheduled_goal = None
                    self._scheduled_start_wall_ns = 0
                    self._state = SessionState.FAILED
            self.get_logger().error(f"scheduled recording start failed: {error}")
        finally:
            with self._lock:
                self._scheduled_starting = False

    def _publish_status_locked(self) -> None:
        """Publish one RecordingStatus snapshot; callers hold ``self._lock``."""
        status = RecordingStatus()
        status.header.stamp = self._receipt_wall_clock.now().to_msg()
        status.state = _STATUS_CODE[self._state]
        if self._store is not None and self._store.session is not None:
            status.session_id = self._store.session.session_id
            status.elapsed_sec = max(0.0, (time.monotonic_ns() - self._store.session.started_monotonic_ns) / 1e9)
            archive_stats = self._archive.stats if self._archive is not None else None
            status.accepted_samples = archive_stats.accepted if archive_stats else 0
            status.dropped_samples = archive_stats.dropped if archive_stats else 0
        else:
            status.session_id = self._last_session_id
            status.accepted_samples = self._last_archive_stats.accepted if self._last_archive_stats else 0
            status.dropped_samples = self._last_archive_stats.dropped if self._last_archive_stats else 0
        status.remaining_sec = self._remaining_sec()
        if not self._cameras_requested:
            status.cameras_healthy = True
        elif self._camera_worker is not None:
            status.cameras_healthy = self._camera_worker.healthy
        else:
            # A finalized session has no live worker; use its persisted per
            # camera summary instead of treating normal STOP as unhealthy.
            status.cameras_healthy = not self._last_camera_summary or all(
                str(item.get("state", "")) == "stopped"
                for item in self._last_camera_summary.values()
            )
        status.detail = self._state.value
        status.diagnostics_json = self._diagnostics_json()
        status.scheduled_start_walltime_ns = self._scheduled_start_wall_ns
        status.export_progress = self._export_progress
        status.export_dir = self._export_dir
        status.export_error = self._export_error
        self._status_publisher.publish(status)

    def _remaining_sec(self) -> float:
        """Seconds until the recorder-owned countdown deadline, if one is active."""
        if self._deadline_monotonic_ns is None:
            return 0.0
        return max(0.0, (self._deadline_monotonic_ns - time.monotonic_ns()) / 1e9)

    def _camera_sources(self) -> tuple[CameraSource, ...]:
        return load_camera_sources(self)

    def _require_state(self, expected: SessionState) -> None:
        """Raise unless the node is in exactly ``expected``."""
        if self._state is not expected:
            raise RuntimeError(f"expected {expected.value}, current state is {self._state.value}")


def _connected_arm_from_topic(topic: str) -> str | None:
    """Return the arm name for a ``/{arm}/connected`` topic, else ``None``."""
    parts = topic.split("/")
    if len(parts) == 3 and parts[0] == "" and parts[2] == "connected":
        return parts[1]
    return None


def main(args: list[str] | None = None) -> None:
    rclpy.init(args=args)
    node = RecordingRecorderNode()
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
