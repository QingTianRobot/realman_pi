"""ROS services for ChArUco capture, hand-eye solve, arm registration and fixed cameras."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import threading
import time
from typing import Any

import cv2
from diagnostic_msgs.msg import DiagnosticArray, DiagnosticStatus, KeyValue
import numpy as np
import rclpy
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.duration import Duration
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from rclpy.time import Time
from rclpy.qos import qos_profile_sensor_data
from realman_msgs.srv import CaptureCalibrationSample, SolveCalibration
from sensor_msgs.msg import CameraInfo, Image
from std_msgs.msg import String
import tf2_ros
import yaml

from .calibration_math import (
    BoardObservation,
    decode_image,
    detect_charuco,
    fixed_camera_base_pose,
    pose_outlier_indices,
    make_charuco_board,
    matrix_json,
    annotate_charuco,
    mean_transform_and_spread,
    relative_pose_from_board_poses,
    solve_hand_eye,
    transform_matrix,
)
from .camera_tf_update import camera_link_world_values, update_camera_tf_file
from .config import REFERENCE_ARM, arm_cameras, fixed_cameras, load_config, required_arms
from .layout_update import robot_world_transform, update_layout_file
from .input_health import classify_camera_input




@dataclass
class LatestFrame:
    image_message: Image | None = None
    image: np.ndarray | None = None
    image_received_monotonic: float = 0.0
    camera_info: CameraInfo | None = None
    camera_info_received_monotonic: float = 0.0


@dataclass
class CameraAttempt:
    """One camera's result within a capture attempt."""

    status: str
    message: str
    latest_path: str = ""
    image: np.ndarray | None = None
    image_message: Image | None = None
    observation: BoardObservation | None = None


def _quaternion_rotation(w: float, x: float, y: float, z: float) -> np.ndarray:
    norm = float(np.sqrt(w * w + x * x + y * y + z * z))
    if norm < 1.0e-12:
        raise ValueError("TF quaternion has zero magnitude")
    w, x, y, z = (value / norm for value in (w, x, y, z))
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def _transform_message_matrix(transform: Any) -> np.ndarray:
    rotation = transform.transform.rotation
    translation = transform.transform.translation
    return transform_matrix(
        _quaternion_rotation(rotation.w, rotation.x, rotation.y, rotation.z),
        [translation.x, translation.y, translation.z],
    )


def _json_safe(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


def _stamp_ns(message: Any) -> int:
    if message is None:
        return 0
    stamp = message.header.stamp
    return int(stamp.sec) * 1_000_000_000 + int(stamp.nanosec)


class CameraCalibrationNode(Node):
    """A deep service interface over the ChArUco/TF calibration implementation."""

    def __init__(self) -> None:
        super().__init__("camera_calibration")
        self._callback_group = ReentrantCallbackGroup()
        self._lock = threading.RLock()
        # One capture or solve at a time: they share the in-memory session.
        self._operation_lock = threading.Lock()
        self.declare_parameter("config_file", self._default_config_file())
        self.declare_parameter("layout_config_file", self._default_layout_config_file())
        self.declare_parameter("update_layout_after_solve", True)
        config_file = str(self.get_parameter("config_file").value)
        self._layout_config_file = Path(str(self.get_parameter("layout_config_file").value))
        update_layout_value = self.get_parameter("update_layout_after_solve").value
        if isinstance(update_layout_value, str):
            self._update_layout_after_solve = update_layout_value.strip().lower() in {"1", "true", "yes", "on"}
        else:
            self._update_layout_after_solve = bool(update_layout_value)
        self._config = load_config(config_file)
        self._arms = required_arms(self._config)
        self._fixed_cameras = fixed_cameras(self._config)
        self._board = make_charuco_board(self._config["board"])
        self._frames = {
            camera_id: LatestFrame() for camera_id in self._config["cameras"]
        }
        self._samples: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self._session_id = ""
        self._subscriptions: list[Any] = []
        self._tf_buffer = tf2_ros.Buffer()
        self._tf_listener = tf2_ros.TransformListener(self._tf_buffer, self)

        for camera_id, camera in self._config["cameras"].items():
            self._subscriptions.append(
                self.create_subscription(
                    Image,
                    camera["image_topic"],
                    lambda message, key=camera_id: self._on_image(key, message),
                    qos_profile_sensor_data,
                    callback_group=self._callback_group,
                )
            )
            self._subscriptions.append(
                self.create_subscription(
                    CameraInfo,
                    camera["camera_info_topic"],
                    lambda message, key=camera_id: self._on_camera_info(key, message),
                    qos_profile_sensor_data,
                    callback_group=self._callback_group,
                )
            )

        services = self._config.get("services", {})
        self._capture_service = self.create_service(
            CaptureCalibrationSample,
            str(services.get("capture", "/camera_calibration/capture_sample")),
            self._capture,
            callback_group=self._callback_group,
        )
        self._solve_service = self.create_service(
            SolveCalibration,
            str(services.get("solve", "/camera_calibration/solve")),
            self._solve,
            callback_group=self._callback_group,
        )
        self._diagnostics = self.create_publisher(
            DiagnosticArray,
            str(self._config.get("diagnostics_topic", "/camera_calibration/diagnostics")),
            10,
        )
        self._camera_health = self.create_publisher(
            String,
            str(self._config.get("camera_health_topic", "/camera_calibration/camera_health")),
            10,
        )
        self._diagnostic_timer = self.create_timer(
            1.0, self._publish_diagnostics, callback_group=self._callback_group
        )
        self.get_logger().info(
            f"ChArUco calibration services ready for arms {list(self._arms)} and fixed cameras "
            f"{list(self._fixed_cameras)}; capture is atomic over the arms and solve requires every arm"
        )

    def _default_config_file(self) -> str:
        override = os.environ.get("REALMAN_CAMERA_CALIBRATION_CONFIG_FILE", "")
        if override:
            return override
        root = os.environ.get("REALMAN_CONFIG_ROOT", str(Path.cwd() / "config"))
        return str(Path(root) / "ros" / "camera_calibration.yaml")

    def _default_layout_config_file(self) -> str:
        override = os.environ.get("REALMAN_LAYOUT_CONFIG_FILE", "")
        if override:
            return override
        root = os.environ.get("REALMAN_CONFIG_ROOT", str(Path.cwd() / "config"))
        return str(Path(root) / "ros" / "three_robots.yaml")

    def _on_image(self, camera_id: str, message: Image) -> None:
        try:
            image = decode_image(message)
        except ValueError as error:
            self.get_logger().warn(f"Ignoring {camera_id} image: {error}")
            return
        with self._lock:
            frame = self._frames[camera_id]
            frame.image_message = message
            frame.image = image
            frame.image_received_monotonic = time.monotonic()

    def _on_camera_info(self, camera_id: str, message: CameraInfo) -> None:
        with self._lock:
            frame = self._frames[camera_id]
            frame.camera_info = message
            frame.camera_info_received_monotonic = time.monotonic()

    # -- capture -----------------------------------------------------------------------------

    @staticmethod
    def _set_capture_diagnostics(
        response: CaptureCalibrationSample.Response,
        attempts: list[tuple[str, CameraAttempt]],
    ) -> None:
        response.camera_ids = [camera_id for camera_id, _attempt in attempts]
        response.latest_image_paths = [attempt.latest_path for _camera_id, attempt in attempts]
        response.detection_statuses = [attempt.status for _camera_id, attempt in attempts]
        response.detection_messages = [attempt.message for _camera_id, attempt in attempts]

    def _observe(self, camera_id: str, label: str, attempt_dir: Path) -> CameraAttempt:
        """Detect the board in one camera's freshest frame (up to eight quick retries).

        Whatever happens, the newest frame the node holds for this camera is written to
        ``attempt_dir`` so the operator always sees what the camera saw.
        """
        max_age = float(self._config["sampling"]["maximum_message_age_sec"])
        expected = self._expected_size(camera_id)
        best_error = ""
        detect_error = ""
        status = "missing_input"
        shown: np.ndarray | None = None
        detected_frame: np.ndarray | None = None
        image = image_message = observation = None
        for _ in range(8):
            now = time.monotonic()
            with self._lock:
                frame = self._frames[camera_id]
                image = image_message = info = None
                if frame.image is not None:
                    shown = frame.image.copy()
                if frame.image is None or frame.camera_info is None:
                    best_error = f"{label}: image or CameraInfo has not arrived"
                    status = "missing_input"
                elif now - frame.image_received_monotonic > max_age:
                    best_error = f"{label}: image is older than {max_age:.2f}s"
                    status = "stale"
                elif now - frame.camera_info_received_monotonic > max_age:
                    best_error = f"{label}: CameraInfo is older than {max_age:.2f}s"
                    status = "stale"
                elif (
                    frame.image.shape[1] != frame.camera_info.width
                    or frame.image.shape[0] != frame.camera_info.height
                ):
                    best_error = f"{label}: image and CameraInfo sizes differ (profile change in progress)"
                    status = "stale"
                else:
                    best_error = ""
                    image = shown
                    image_message = frame.image_message
                    info = frame.camera_info
            if image is None:
                time.sleep(0.06)
                continue
            try:
                observation = detect_charuco(
                    image,
                    np.asarray(info.k, dtype=np.float64).reshape(3, 3),
                    np.asarray(info.d, dtype=np.float64),
                    self._board,
                    int(self._config["board"]["minimum_corners"]),
                )
            except Exception as error:
                # A real detection verdict outranks a later stale/missing retry.
                detect_error = f"{label}: {error}"
                detected_frame = image
                time.sleep(0.06)
                continue
            break
        if observation is None and detect_error:
            best_error = detect_error
            status = "not_detected"
            shown = detected_frame

        size_note = ""
        if expected is not None and shown is not None and (shown.shape[1], shown.shape[0]) != expected:
            size_note = (
                f" (frames are {shown.shape[1]}x{shown.shape[0]}, calibration expects {expected[0]}x{expected[1]}:"
                f" start the cameras with realsense_color_profile:={expected[0]}x{expected[1]}x30)"
            )
        latest = ""
        if shown is not None:
            if observation is not None:
                shown = annotate_charuco(shown, observation, float(self._config["board"]["square_length_m"]) * 2.0)
            latest_path = attempt_dir / f"{camera_id}.png"
            latest = str(latest_path) if cv2.imwrite(str(latest_path), shown) else ""
        if observation is None:
            return CameraAttempt(
                status=status,
                message=(best_error or f"{label}: ChArUco board not visible") + size_note,
                latest_path=latest,
                image=image,
                image_message=image_message,
            )
        return CameraAttempt(
            status="detected",
            message=f"{label}: detected {len(observation.ids)} ChArUco corners{size_note}",
            latest_path=latest,
            image=image,
            image_message=image_message,
            observation=observation,
        )

    def _lookup(self, target: str, source: str, stamp: Any) -> np.ndarray:
        transform = self._tf_buffer.lookup_transform(
            target,
            source,
            stamp,
            timeout=Duration(seconds=float(self._config["sampling"]["tf_timeout_sec"])),
        )
        return _transform_message_matrix(transform)

    def _capture(self, request: CaptureCalibrationSample.Request, response: CaptureCalibrationSample.Response) -> CaptureCalibrationSample.Response:
        requested = tuple(request.arm_ids) if request.arm_ids else self._arms
        if len(requested) != len(self._arms) or set(requested) != set(self._arms):
            response.message = f"capture requires arm_ids {', '.join(self._arms)} together"
            with self._operation_lock:
                attempt_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
                self._observe_only(response, self._unsessioned_attempt_dir(attempt_id))
            return response
        with self._operation_lock:
            try:
                return self._capture_locked(request, response)
            except Exception as error:  # noqa: BLE001 - always answer with whatever the cameras show
                response.success = False
                response.message = f"capture failed: {error}"
                self.get_logger().error(response.message)
                if not response.camera_ids:
                    attempt_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
                    self._observe_only(response, self._unsessioned_attempt_dir(attempt_id))
                return response

    def _expected_size(self, camera_id: str) -> tuple[int, int] | None:
        profile = self._config["cameras"][camera_id].get("calibration_color_profile")
        if not profile:
            return None
        width, height, _fps = (int(part) for part in str(profile).split("x"))
        return width, height

    def _unsessioned_attempt_dir(self, attempt_id: str) -> Path:
        root = Path(os.environ.get("REALMAN_LOG_ROOT", str(Path.cwd() / "logs")))
        subdirectory = str(self._config.get("storage", {}).get("output_subdirectory", "camera_calibration"))
        # Not a session-* directory, so session listing and pruning never see it.
        path = root / subdirectory / "unsessioned-attempts" / attempt_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _observe_only(self, response: CaptureCalibrationSample.Response, attempt_dir: Path) -> None:
        """Fill the preview fields from every camera without touching any session."""
        attempts: list[tuple[str, CameraAttempt]] = []
        for arm in self._arms:
            camera_id = self._camera_for_arm(arm)
            attempts.append((camera_id, self._observe(camera_id, arm, attempt_dir)))
        for camera_id in self._fixed_cameras:
            attempts.append((camera_id, self._observe(camera_id, camera_id, attempt_dir)))
        self._set_capture_diagnostics(response, attempts)
        response.fixed_camera_ids = list(self._fixed_cameras)

    def _capture_locked(self, request: CaptureCalibrationSample.Request, response: CaptureCalibrationSample.Response) -> CaptureCalibrationSample.Response:
        attempt_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        if request.start_new_session or not self._session_id:
            self._start_session()
        elif request.session_id and request.session_id != self._session_id:
            if not self._load_session(request.session_id):
                # Still show the operator what every camera sees right now.
                response.message = f"unknown calibration session: {request.session_id}"
                self._observe_only(response, self._unsessioned_attempt_dir(attempt_id))
                return response
        session_id = self._session_id
        response.session_id = session_id
        attempt_dir = self._session_directory(session_id) / "attempts" / attempt_id
        attempt_dir.mkdir(parents=True, exist_ok=True)
        attempts: list[tuple[str, CameraAttempt]] = []
        arm_observations: dict[str, dict[str, Any]] = {}
        fixed_observations: dict[str, dict[str, Any]] = {}
        try:
            for arm in self._arms:
                camera_id = self._camera_for_arm(arm)
                attempt = self._observe(camera_id, arm, attempt_dir)
                attempts.append((camera_id, attempt))
                if attempt.observation is None:
                    continue
                tf_config = self._config["robots"][arm]
                try:
                    base_to_tool = self._lookup(
                        tf_config["base_frame"],
                        tf_config["end_effector_frame"],
                        Time.from_msg(attempt.image_message.header.stamp),
                    )
                except Exception as error:
                    attempt.status = "tf_unavailable"
                    attempt.message = f"{arm}: {error}"
                    continue
                arm_observations[arm] = {
                    "camera_id": camera_id,
                    "attempt": attempt,
                    "base_to_tool": base_to_tool,
                    "captured_at": datetime.now(timezone.utc).isoformat(),
                    "stamp_ns": _stamp_ns(attempt.image_message),
                }
            for camera_id, camera in self._fixed_cameras.items():
                attempt = self._observe(camera_id, camera_id, attempt_dir)
                attempts.append((camera_id, attempt))
                if attempt.observation is None:
                    continue
                try:
                    # Static driver extrinsics: the latest value is the value.
                    link_to_optical = self._lookup(camera["link_frame"], camera["optical_frame"], Time())
                except Exception as error:
                    attempt.status = "tf_unavailable"
                    attempt.message = f"{camera_id}: {error}"
                    continue
                fixed_observations[camera_id] = {
                    "attempt": attempt,
                    "link_to_optical": link_to_optical,
                    "captured_at": datetime.now(timezone.utc).isoformat(),
                }
            if len(arm_observations) != len(self._arms):
                raise ValueError(
                    "; ".join(
                        attempt.message
                        for camera_id, attempt in attempts
                        if attempt.status != "detected" and camera_id not in self._fixed_cameras
                    )
                    or "one or more cameras failed"
                )
            stamps = [item["stamp_ns"] for item in arm_observations.values()]
            if any(stamp <= 0 for stamp in stamps):
                raise ValueError("camera images must carry non-zero ROS timestamps")
            skew_sec = (max(stamps) - min(stamps)) / 1_000_000_000.0
            maximum_skew = float(
                self._config["sampling"]["maximum_inter_camera_skew_sec"]
            )
            if skew_sec > maximum_skew:
                raise ValueError(
                    f"inter-camera image skew {skew_sec:.3f}s exceeds {maximum_skew:.3f}s"
                )
        except Exception as error:
            self._set_capture_diagnostics(response, attempts)
            self._set_fixed_counts(response, session_id)
            response.message = f"capture rejected atomically: {error}"
            self.get_logger().warn(response.message)
            return response

        batch_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        output_dir = self._session_directory(session_id)
        batch_root = output_dir / "batches"
        batch_root.mkdir(parents=True, exist_ok=True)
        final_batch_dir = batch_root / batch_id
        staging_dir = batch_root / f".{batch_id}.tmp"
        staging_dir.mkdir(parents=False, exist_ok=False)
        pending: list[tuple[str, dict[str, Any]]] = []
        session_samples = self._samples.setdefault(session_id, {})
        try:
            entries = [(arm, item) for arm, item in arm_observations.items()] + [
                (camera_id, item) for camera_id, item in fixed_observations.items()
            ]
            for key, item in entries:
                attempt: CameraAttempt = item["attempt"]
                observation = attempt.observation
                sample_index = len(session_samples.setdefault(key, []))
                sample_id = f"{key}-{sample_index:04d}-{batch_id}"
                staged_image = staging_dir / f"{sample_id}.png"
                staged_preview = staging_dir / f"{sample_id}-preview.png"
                staged_metadata = staging_dir / f"{sample_id}.json"
                if not cv2.imwrite(str(staged_image), attempt.image):
                    raise OSError(f"failed to write {staged_image}")
                preview = annotate_charuco(
                    attempt.image,
                    observation,
                    float(self._config["board"]["square_length_m"]) * 2.0,
                )
                if not cv2.imwrite(str(staged_preview), preview):
                    raise OSError(f"failed to write {staged_preview}")
                sample: dict[str, Any] = {
                    "sample_id": sample_id,
                    "image_path": str(final_batch_dir / staged_image.name),
                    "preview_image_path": str(final_batch_dir / staged_preview.name),
                    "target_to_camera": observation.target_to_camera.tolist(),
                    "reprojection_error_px": observation.reprojection_error_px,
                    "charuco_ids": observation.ids.reshape(-1).tolist(),
                    "image_size": [int(attempt.image.shape[1]), int(attempt.image.shape[0])],
                    "captured_at": item["captured_at"],
                }
                if "base_to_tool" in item:
                    sample["base_to_tool"] = item["base_to_tool"].tolist()
                else:
                    sample["camera_id"] = key
                    sample["link_to_optical"] = item["link_to_optical"].tolist()
                staged_metadata.write_text(json.dumps(sample, indent=2), encoding="utf-8")
                pending.append((key, sample))
            staging_dir.replace(final_batch_dir)
            for key, sample in pending:
                session_samples[key].append(sample)
        except Exception as error:
            self._set_capture_diagnostics(response, attempts)
            self._set_fixed_counts(response, session_id)
            response.message = f"capture rejected atomically while writing files: {error}"
            self.get_logger().error(response.message)
            if staging_dir.is_dir():
                for path in staging_dir.glob("*"):
                    path.unlink(missing_ok=True)
                staging_dir.rmdir()
            return response

        arm_samples = [(key, sample) for key, sample in pending if key in self._arms]
        response.success = True
        response.batch_id = batch_id
        response.captured_arm_ids = list(self._arms)
        response.sample_counts = [len(session_samples[arm]) for arm in self._arms]
        response.sample_ids = [sample["sample_id"] for _key, sample in arm_samples]
        response.image_paths = [sample["image_path"] for _key, sample in arm_samples]
        response.preview_image_paths = [sample["preview_image_path"] for _key, sample in arm_samples]
        self._set_capture_diagnostics(response, attempts)
        self._set_fixed_counts(response, session_id)
        missed = [camera_id for camera_id in self._fixed_cameras if camera_id not in fixed_observations]
        response.message = f"captured ChArUco image, board pose and end-effector TF for arms {'/'.join(self._arms)}"
        if self._fixed_cameras:
            response.message += (
                "; fixed cameras: "
                + ", ".join(
                    f"{camera_id} {'skipped (board not detected)' if camera_id in missed else 'recorded'}"
                    for camera_id in self._fixed_cameras
                )
            )
        self.get_logger().info(f"Captured calibration batch {batch_id} for session {session_id}: {response.message}")
        return response

    def _set_fixed_counts(self, response: Any, session_id: str) -> None:
        session_samples = self._samples.get(session_id, {})
        response.fixed_camera_ids = list(self._fixed_cameras)
        response.fixed_sample_counts = [len(session_samples.get(camera_id, [])) for camera_id in self._fixed_cameras]

    # -- solve -------------------------------------------------------------------------------

    def _solve(self, request: SolveCalibration.Request, response: SolveCalibration.Response) -> SolveCalibration.Response:
        with self._operation_lock:
            return self._solve_locked(request, response)

    def _solve_locked(self, request: SolveCalibration.Request, response: SolveCalibration.Response) -> SolveCalibration.Response:
        session_id = request.session_id or self._session_id
        response.session_id = session_id
        if session_id and session_id not in self._samples:
            self._load_session(session_id)
        if not session_id or session_id not in self._samples:
            response.message = "no active calibration session"
            return response
        samples = self._samples[session_id]
        minimum = int(self._config["sampling"]["minimum_samples_per_arm"])
        response.sample_counts = [len(samples.get(arm, [])) for arm in self._arms]
        self._set_fixed_counts(response, session_id)
        if any(count < minimum for count in response.sample_counts):
            response.message = f"each arm ({', '.join(self._arms)}) needs at least {minimum} atomic samples"
            return response
        for camera_id, count in zip(response.fixed_camera_ids, response.fixed_sample_counts):
            needed = int(self._fixed_cameras[camera_id]["minimum_samples"])
            if count < needed:
                response.message = f"fixed camera {camera_id} needs at least {needed} board detections, has {count}"
                return response
        results: dict[str, Any] = {}
        base_to_board: dict[str, np.ndarray] = {}
        residual_limit = float(self._config["solver"]["maximum_hand_eye_residual"])
        translation_limit = float(self._config["solver"]["maximum_relative_translation_spread_m"])
        rotation_limit = float(self._config["solver"]["maximum_relative_rotation_spread_rad"])
        fixed_results: dict[str, Any] = {}
        try:
            for arm in self._arms:
                solved = solve_hand_eye(
                    samples[arm],
                    str(self._config["solver"]["hand_eye_method"]),
                )
                if solved["mean_residual_m"] > residual_limit:
                    raise ValueError(
                        f"{arm} hand-eye residual {solved['mean_residual_m']:.4f}m exceeds {residual_limit:.4f}m"
                    )
                tool_to_camera = solved["tool_to_camera"]
                board_poses = [
                    np.asarray(sample["base_to_tool"]) @ tool_to_camera @ np.asarray(sample["target_to_camera"])
                    for sample in samples[arm]
                ]
                mean_board_pose, translation_spread, rotation_spread = mean_transform_and_spread(board_poses)
                if translation_spread > translation_limit or rotation_spread > rotation_limit:
                    raise ValueError(
                        f"{arm} board-pose spread is {translation_spread:.4f}m/"
                        f"{rotation_spread:.4f}rad; limits are {translation_limit:.4f}m/"
                        f"{rotation_limit:.4f}rad"
                    )
                base_to_board[arm] = mean_board_pose
                results[arm] = {
                    "sample_count": solved["sample_count"],
                    "mean_hand_eye_residual_m": solved["mean_residual_m"],
                    "tool_to_camera": matrix_json(tool_to_camera),
                    "base_to_board": matrix_json(mean_board_pose),
                    "translation_spread_m": translation_spread,
                    "rotation_spread_rad": rotation_spread,
                }
            for camera_id, camera in self._fixed_cameras.items():
                reference_arm = str(camera["reference_arm"])
                all_samples = samples[camera_id]
                # Views with a partly occluded board give poorly conditioned rotations; drop clear
                # outliers, then require enough inliers that agree within the spread limits.
                outliers = set(
                    pose_outlier_indices([np.asarray(sample["target_to_camera"]) for sample in all_samples])
                )
                camera_samples = [sample for index, sample in enumerate(all_samples) if index not in outliers]
                needed = int(camera["minimum_samples"])
                if len(camera_samples) < needed:
                    raise ValueError(
                        f"{camera_id} has {len(camera_samples)} consistent board detections after dropping "
                        f"{len(outliers)} outliers; needs {needed}"
                    )
                base_to_optical, camera_to_board, translation_spread, rotation_spread = fixed_camera_base_pose(
                    base_to_board[reference_arm],
                    [np.asarray(sample["target_to_camera"]) for sample in camera_samples],
                )
                if translation_spread > translation_limit or rotation_spread > rotation_limit:
                    raise ValueError(
                        f"{camera_id} board-pose spread is {translation_spread:.4f}m/{rotation_spread:.4f}rad "
                        f"after dropping {len(outliers)} outliers (the camera or the board moved during the session)"
                    )
                fixed_results[camera_id] = {
                    "sample_count": len(camera_samples),
                    "rejected_sample_ids": [all_samples[index].get("sample_id", str(index)) for index in sorted(outliers)],
                    "reference_arm": reference_arm,
                    "reference_base_frame": self._config["robots"][reference_arm]["base_frame"],
                    "optical_frame": camera["optical_frame"],
                    "link_frame": camera["link_frame"],
                    "image_size": camera_samples[-1].get("image_size", []),
                    "mean_reprojection_error_px": float(
                        np.mean([sample["reprojection_error_px"] for sample in camera_samples])
                    ),
                    "camera_to_board": matrix_json(camera_to_board),
                    "base_to_camera": matrix_json(base_to_optical),
                    "link_to_optical": matrix_json(np.asarray(camera_samples[-1]["link_to_optical"])),
                    "translation_spread_m": translation_spread,
                    "rotation_spread_rad": rotation_spread,
                }
        except Exception as error:
            response.message = f"calibration solve rejected: {error}"
            self.get_logger().error(response.message)
            return response

        result: dict[str, Any] = {
            "session_id": session_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "board": self._config["board"],
            "required_arms": list(self._arms),
            "hand_eye": results,
            "relative_base_poses": relative_pose_from_board_poses(base_to_board, REFERENCE_ARM),
            "fixed_cameras": fixed_results,
        }

        backup_path: Path | None = None
        camera_files: list[str] = []
        camera_backups: list[str] = []
        if self._update_layout_after_solve:
            try:
                # Compute every write before touching any file: the layout anchor (l) is never moved.
                layout = yaml.safe_load(self._layout_config_file.read_text(encoding="utf-8"))
                camera_writes: list[tuple[Path, str, dict[str, float], str, str]] = []
                for camera_id, camera in self._fixed_cameras.items():
                    write_back = camera.get("tf_write_back")
                    if not write_back:
                        continue
                    reference_arm = fixed_results[camera_id]["reference_arm"]
                    values = camera_link_world_values(
                        robot_world_transform(layout, reference_arm),
                        np.asarray(fixed_results[camera_id]["base_to_camera"]),
                        np.asarray(fixed_results[camera_id]["link_to_optical"]),
                    )
                    parent = str(layout["robots"][reference_arm].get("parent_frame", "world"))
                    fixed_results[camera_id]["world_link_pose"] = {"parent_frame": parent, **values}
                    camera_writes.append(
                        (
                            self._layout_config_file.parent / str(write_back["file"]),
                            str(write_back["key"]),
                            values,
                            parent,
                            str(camera["link_frame"]),
                        )
                    )
                if result["relative_base_poses"]:
                    backup_path = update_layout_file(
                        self._layout_config_file,
                        result["relative_base_poses"],
                    )
                for path, key, values, parent, child in camera_writes:
                    backup = update_camera_tf_file(
                        path,
                        key,
                        values,
                        parent_frame=parent,
                        child_frame=child,
                        note=f"{key} written by camera calibration session {session_id}",
                    )
                    camera_files.append(str(path))
                    camera_backups.append(str(backup) if backup else "")
            except Exception as error:
                response.message = (
                    "calibration solved but writing the layout/camera TF failed; no success reported"
                    f" (files written so far: {[str(backup_path)] if backup_path else []}{camera_files}): {error}"
                )
                self.get_logger().error(response.message)
                return response
        result["layout_update"] = {
            "enabled": self._update_layout_after_solve,
            "updated": self._update_layout_after_solve and bool(result["relative_base_poses"]),
            "layout_file": str(self._layout_config_file),
            "backup_file": str(backup_path) if backup_path else "",
            "camera_tf_files": camera_files,
            "camera_tf_backup_files": camera_backups,
        }
        result_path = self._session_directory(session_id) / "calibration_result.json"
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text(json.dumps(_json_safe(result), indent=2), encoding="utf-8")
        response.success = True
        response.all_arms_solved = True
        response.result_file = str(result_path)
        response.result_json = json.dumps(_json_safe(result), separators=(",", ":"))
        response.mean_reprojection_error_px = float(
            np.mean([sample["reprojection_error_px"] for arm in self._arms for sample in samples[arm]])
        )
        response.layout_updated = bool(result["layout_update"]["updated"])
        response.layout_backup_file = str(backup_path) if backup_path else ""
        response.camera_tf_updated = bool(camera_files)
        response.camera_tf_files = camera_files
        response.camera_tf_backup_files = camera_backups
        arms_text = "/".join(self._arms)
        if self._update_layout_after_solve:
            response.message = (
                f"hand-eye calibration succeeded for {arms_text}; relative base poses written to "
                f"{self._layout_config_file}"
            )
            if camera_files:
                response.message += (
                    f"; fixed camera TF written to {', '.join(camera_files)} (restart the cameras to publish it)"
                )
        else:
            response.message = f"hand-eye calibration succeeded for {arms_text}; layout/camera TF write-back is disabled"
        self.get_logger().info(response.message)
        return response

    # -- sessions ----------------------------------------------------------------------------

    def _sample_keys(self) -> tuple[str, ...]:
        return self._arms + tuple(self._fixed_cameras)

    def _start_session(self) -> None:
        self._session_id = datetime.now(timezone.utc).strftime("session-%Y%m%dT%H%M%S.%fZ")
        self._samples[self._session_id] = {key: [] for key in self._sample_keys()}
        self._session_directory(self._session_id).mkdir(parents=True, exist_ok=True)

    def _load_session(self, session_id: str) -> bool:
        """Restore sample metadata so a service client can continue after restart."""
        if not re.fullmatch(r"session-[0-9TZ.\-]+", session_id):
            return False
        directory = self._session_directory(session_id)
        if not directory.is_dir():
            return False
        restored: dict[str, list[dict[str, Any]]] = {key: [] for key in self._sample_keys()}
        try:
            for metadata_path in sorted(directory.rglob("*.json")):
                if metadata_path.name == "calibration_result.json":
                    continue
                relative_metadata = metadata_path.relative_to(directory)
                if any(part.startswith(".") for part in relative_metadata.parts):
                    continue
                sample = json.loads(metadata_path.read_text(encoding="utf-8"))
                key = str(sample["sample_id"]).split("-", 1)[0]
                if key not in restored or not isinstance(sample.get("target_to_camera"), list):
                    continue
                if key in self._arms and not isinstance(sample.get("base_to_tool"), list):
                    continue
                if key in self._fixed_cameras and not isinstance(sample.get("link_to_optical"), list):
                    continue
                restored[key].append(sample)
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            return False
        if not any(restored[arm] for arm in self._arms):
            return False
        self._session_id = session_id
        self._samples[session_id] = restored
        return True

    def _camera_for_arm(self, arm: str) -> str:
        for camera_id, camera in arm_cameras(self._config).items():
            if str(camera["arm_id"]) == arm:
                return camera_id
        raise ValueError(f"no camera configured for arm {arm}")

    def _session_directory(self, session_id: str) -> Path:
        if not re.fullmatch(r"session-[0-9TZ.\-]+", session_id):
            raise ValueError("invalid calibration session id")
        root = Path(os.environ.get("REALMAN_LOG_ROOT", str(Path.cwd() / "logs")))
        subdirectory = str(self._config.get("storage", {}).get("output_subdirectory", "camera_calibration"))
        return root / subdirectory / session_id

    # -- health ------------------------------------------------------------------------------

    def _publish_diagnostics(self) -> None:
        array = DiagnosticArray()
        array.header.stamp = self.get_clock().now().to_msg()
        now_monotonic = time.monotonic()
        now_ns = self.get_clock().now().nanoseconds
        health_inputs: list[dict[str, Any]] = []
        with self._lock:
            for camera_id, frame in self._frames.items():
                health = self._camera_health_state(camera_id, frame, now_monotonic, now_ns)
                health_inputs.append(health)
                status = DiagnosticStatus()
                status.name = f"camera_calibration/{camera_id}"
                status.hardware_id = camera_id
                status.level = DiagnosticStatus.OK if health["status"] == "healthy" else DiagnosticStatus.WARN
                status.message = str(health["message"])
                status.values = [
                    KeyValue(key=key, value=self._health_value(value))
                    for key, value in health.items()
                    if key not in {"camera_id", "arm_id", "status", "message"}
                ] + [
                    KeyValue(key="session_id", value=self._session_id),
                ]
                array.status.append(status)
        self._diagnostics.publish(array)
        self._camera_health.publish(
            String(data=json.dumps({"type": "camera_health", "inputs": health_inputs}))
        )

    def _camera_health_state(
        self,
        camera_id: str,
        frame: LatestFrame,
        now_monotonic: float,
        now_ns: int,
    ) -> dict[str, Any]:
        camera = self._config["cameras"][camera_id]
        image_age = now_monotonic - frame.image_received_monotonic if frame.image_received_monotonic else None
        info_age = now_monotonic - frame.camera_info_received_monotonic if frame.camera_info_received_monotonic else None
        image_stamp_ns = _stamp_ns(frame.image_message)
        info_stamp_ns = _stamp_ns(frame.camera_info)
        health = classify_camera_input(
            camera_id=camera_id,
            arm_id=str(camera.get("arm_id", "")),
            image_age_sec=image_age,
            camera_info_age_sec=info_age,
            image_timestamp_delay_sec=self._timestamp_delay_sec(now_ns, image_stamp_ns),
            camera_info_timestamp_delay_sec=self._timestamp_delay_sec(now_ns, info_stamp_ns),
            image_camera_info_skew_sec=(abs(image_stamp_ns - info_stamp_ns) / 1_000_000_000.0)
            if image_stamp_ns and info_stamp_ns
            else None,
            maximum_message_age_sec=float(self._config["sampling"]["maximum_message_age_sec"]),
            maximum_timestamp_delay_sec=float(self._config["sampling"]["maximum_timestamp_delay_sec"]),
            maximum_inter_camera_skew_sec=float(self._config["sampling"]["maximum_inter_camera_skew_sec"]),
            image_width=int(frame.image.shape[1]) if frame.image is not None else 0,
            image_height=int(frame.image.shape[0]) if frame.image is not None else 0,
        )
        health["fixed"] = camera_id in self._fixed_cameras
        health["required"] = camera_id in self._fixed_cameras or camera.get("arm_id") in self._arms
        expected = self._expected_size(camera_id)
        if expected is not None:
            health["expected_image_size"] = f"{expected[0]}x{expected[1]}"
        return health

    @staticmethod
    def _timestamp_delay_sec(now_ns: int, stamp_ns: int) -> float | None:
        if stamp_ns <= 0:
            return None
        return (now_ns - stamp_ns) / 1_000_000_000.0

    @staticmethod
    def _health_value(value: Any) -> str:
        return f"{value:.3f}" if isinstance(value, float) else str(value)


def main(args: list[str] | None = None) -> None:
    rclpy.init(args=args)
    node = CameraCalibrationNode()
    executor = MultiThreadedExecutor(num_threads=4)
    executor.add_node(node)
    try:
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        executor.shutdown()
        node.destroy_node()
        rclpy.shutdown()
