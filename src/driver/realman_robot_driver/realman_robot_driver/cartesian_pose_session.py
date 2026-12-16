"""Cancellable, watchdog-protected Cartesian pose streaming session.

Each tick solves IK for the latest target and streams the joint result with
``rm_movej_canfd`` passthrough. Passthrough executes immediately and does no
planning, so the session itself bounds how far every joint may move per tick
(``pose_max_joint_speed_dps`` in realman_motion.yaml). The previous
``rm_movej(..., connect=1)`` stream never moved the arm: connect=1 plans a
trajectory together with the next one and does not execute it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
import math
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from .validation import positive_int
from .motion_types import MotionSettings, ReferenceType
from .quaternion_math import conjugate, multiply, normalize
from .pose_math import euler_to_quaternion, quaternion_to_euler


class PoseTerminalState(IntEnum):
    SUCCEEDED = 0
    CANCELED = 1
    ABORTED = 2
    WATCHDOG_STOP = 3


class PoseFeedbackPhase(IntEnum):
    VALIDATING = 0
    EXECUTING = 1
    STOPPING = 2


@dataclass(frozen=True)
class PoseResult:
    success: bool
    terminal_state: PoseTerminalState
    api2_status: int
    message: str


@dataclass(frozen=True)
class _Goal:
    reference_type: ReferenceType
    reference_name: str
    ros_frame_id: str
    control_period_ms: int
    watchdog_ms: int
    max_linear_speed_mps: float
    max_angular_speed_radps: float
    max_linear_accel_mps2: float
    max_angular_accel_radps2: float
    follow: bool
    trajectory_mode: int
    radio: int
    velocity_percent: int
    blend_radius_percent: int


_ZERO_POSE = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0, 0.0))
# The custom IK must place the TCP where SDK FK (get_current_pose) does; a larger
# gap means a different tool or flange, and targets anchored on SDK FK would jump.
_TCP_MATCH_POSITION_M = 0.002
_TCP_MATCH_ANGLE_RAD = math.radians(1.0)


def step_towards(
    current: Sequence[float], target: Sequence[float], max_step_deg: float
) -> list[float]:
    """Move each joint toward ``target`` by at most ``max_step_deg``."""
    limit = max(0.0, float(max_step_deg))
    return [
        float(c) + max(-limit, min(limit, float(t) - float(c)))
        for c, t in zip(current, target)
    ]


def _valid_joints(values: Any) -> list[float] | None:
    try:
        joints = [float(value) for value in values]
    except (TypeError, ValueError):
        return None
    if len(joints) != 6 or not all(math.isfinite(value) for value in joints):
        return None
    return joints


class CartesianPoseSession:
    """Own one arm while repeatedly transmitting an absolute target pose."""

    def __init__(
        self,
        *,
        arm_id: str,
        adapter: Any,
        ownership: Any,
        settings: MotionSettings,
        active_frame: Callable[[ReferenceType], Any] | Mapping[Any, Any],
        coordinate_manager: Any | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        ros_time_now_ns: Callable[[], int] | None = None,
        logger: Any | None = None,
        ik_solver: Any | None = None,
    ) -> None:
        if arm_id not in {"l", "m", "r"}:
            raise ValueError("arm_id must be one of l, m, or r")
        self.arm_id = arm_id
        self.adapter = adapter
        self.ownership = ownership
        self.settings = settings
        self._active_frame = active_frame
        self._coordinate_manager = coordinate_manager
        self._monotonic = monotonic
        self._ros_time_now_ns = ros_time_now_ns
        self._logger = logger
        self._ik_solver = ik_solver
        self._condition = threading.Condition(threading.RLock())
        self._stop_event = threading.Event()
        self._done_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._safety_thread: threading.Thread | None = None
        self._goal: _Goal | None = None
        self._running = False
        self._owns_ownership = False
        self._result: PoseResult | None = None
        self._target_position, self._target_quaternion = _ZERO_POSE
        self._limited_position, self._limited_quaternion = _ZERO_POSE
        self._command_received_at = 0.0
        self._command_received = False
        self._session_epoch_ns: int | None = None
        self._last_command_stamp_ns: int | None = None
        self._last_tick_at = 0.0
        self._last_ik_failure_log = 0.0
        # None until the custom IK's TCP is compared with SDK FK in this session.
        self._custom_ik_verified: bool | None = None
        # Joint target most recently accepted by the controller; the next step
        # starts here and the next IK solve is seeded from it.
        self._commanded_joints: list[float] | None = None
        self._last_api2_status = 0
        self._phase = PoseFeedbackPhase.VALIDATING
        self._move_in_progress = False
        self._stop_in_progress = False
        self._lockout = False

    @property
    def running(self) -> bool:
        with self._condition:
            return self._running

    def replace_ik_solver(self, ik_solver: Any | None) -> None:
        """Swap the IK solver, serialized with session tick/command handling.

        The swap is serialized with the session's tick and command handling via
        this session's lock, so it is safe to call while a session is running.
        The new solver takes effect on the next IK solve. This method resets the
        per-session TCP-match cache (_custom_ik_verified) so the new solver is
        re-verified against SDK FK before it is trusted.
        """
        with self._condition:
            self._ik_solver = ik_solver
            self._custom_ik_verified = None

    @property
    def result(self) -> PoseResult:
        with self._condition:
            return self._result or PoseResult(False, PoseTerminalState.ABORTED, -1, "not started")

    def start(self, goal: Any) -> bool:
        with self._condition:
            if self._running or self._stop_in_progress or self._owns_ownership or self._lockout:
                return False
            if not self.ownership.acquire(self.arm_id):
                return False
            self._owns_ownership = True
            try:
                if self._coordinate_manager is not None and not self._coordinate_manager.motion_allowed(self.arm_id):
                    raise ValueError("active coordinates are not verified")
                self._goal = self._validate_goal(goal)
                # Passthrough steps are relative to the last command, so the
                # first one must start from where the arm actually is.
                current = self._read_current_joints()
                if current is None:
                    raise ValueError("current joint state is unavailable")
            except Exception as error:
                self.ownership.release(self.arm_id)
                self._owns_ownership = False
                self._result = PoseResult(False, PoseTerminalState.ABORTED, -1, str(error))
                return False
            now = self._monotonic()
            self._running = True
            self._result = None
            self._phase = PoseFeedbackPhase.EXECUTING
            self._target_position, self._target_quaternion = _ZERO_POSE
            self._limited_position, self._limited_quaternion = _ZERO_POSE
            self._command_received_at = now
            self._command_received = False
            self._last_tick_at = now
            self._commanded_joints = current
            self._session_epoch_ns = None
            self._last_command_stamp_ns = None
            # The active tool can change between sessions, so verify per session.
            self._custom_ik_verified = None
            self._stop_event.clear()
            self._done_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop, name=f"realman-{self.arm_id}-cartesian-pose", daemon=True
            )
            self._safety_thread = threading.Thread(
                target=self._run_safety, name=f"realman-{self.arm_id}-cartesian-pose-safety", daemon=True
            )
            self._thread.start()
            self._safety_thread.start()
            return True

    def accept_command(self, command: Any) -> bool:
        position, quaternion, frame_id, stamp_ns = _pose_values(command)
        with self._condition:
            if not self._running or self._goal is None:
                raise RuntimeError("session is not running")
            if frame_id != self._goal.ros_frame_id:
                raise ValueError(
                    f"PoseStamped header.frame_id must equal active frame_id {self._goal.ros_frame_id!r}"
                )
            if self._ros_time_now_ns is not None:
                if stamp_ns <= 0:
                    raise ValueError("PoseStamped header.stamp must be set")
                if self._session_epoch_ns is None:
                    self._session_epoch_ns = stamp_ns
                elif stamp_ns < self._session_epoch_ns:
                    raise ValueError("PoseStamped stamp belongs to a previous session")
                if self._last_command_stamp_ns is not None and stamp_ns <= self._last_command_stamp_ns:
                    raise ValueError("PoseStamped stamp must be newer than the last accepted command")
                self._last_command_stamp_ns = stamp_ns
            self._target_position = position
            self._target_quaternion = normalize(quaternion)
            if not self._command_received:
                self._limited_position = position
                self._limited_quaternion = normalize(quaternion)
            self._command_received_at = self._monotonic()
            self._command_received = True
            self._condition.notify_all()
            return True

    def tick(self) -> PoseResult | None:
        with self._condition:
            if not self._running or self._goal is None:
                return self._result
            now = self._monotonic()
            if now - self._command_received_at >= self._goal.watchdog_ms / 1000.0:
                expired = True
            else:
                expired = False
            if not expired:
                if self._move_in_progress:
                    return None
                if not self._command_received or self._commanded_joints is None:
                    return None
                self._move_in_progress = True
                goal = self._goal
                position = self._target_position
                quaternion = self._target_quaternion
                seed = list(self._commanded_joints)
                # A stalled tick must not turn into one large unplanned step.
                dt = min(max(now - self._last_tick_at, 0.0), 2.0 * goal.control_period_ms / 1000.0)
                self._last_tick_at = now
        if expired:
            return self._stop_and_join(PoseTerminalState.WATCHDOG_STOP, "pose command watchdog expired")
        command = seed
        try:
            solution = self._solve_ik(position, quaternion, seed)
            if solution is not None:
                command = step_towards(
                    seed, solution, self.settings.pose_max_joint_speed_dps * dt
                )
            # IK failure (singularity / unreachable) re-sends the previous
            # target, which holds the arm and keeps the passthrough stream alive.
            status = int(
                self.adapter.movej_canfd(command, goal.follow, goal.trajectory_mode, goal.radio)
            )
        except Exception:
            status = -1
        with self._condition:
            self._move_in_progress = False
            if not self._running or self._goal is not goal:
                return self._result
            if status == 0:
                self._commanded_joints = command
            self._limited_position = position
            self._limited_quaternion = quaternion
            self._last_api2_status = status
            self._condition.notify_all()
        if status != 0:
            return self._stop_and_join(PoseTerminalState.ABORTED, "Cartesian pose command failed", api2_status=status)
        return None

    def _read_current_joints(self) -> list[float] | None:
        try:
            state = self.adapter.get_state()
        except Exception:
            return None
        if getattr(state, "error_code", -1) != 0:
            return None
        return _valid_joints(getattr(state, "joint_degrees", None))

    def _solve_ik(
        self,
        position: tuple[float, float, float],
        quaternion: tuple[float, float, float, float],
        seed_joint_degrees: list[float],
    ) -> list[float] | None:
        """Solve IK toward the target, seeded from the last commanded joints.

        Seeding from the command instead of reading the arm every tick keeps the
        solution on the current branch and spares one controller round trip per
        tick. Returns ``None`` on failure; the caller then holds the arm.
        """
        if self._ik_solver is not None and self._custom_ik_matches_sdk(seed_joint_degrees):
            try:
                joints = self._ik_solver.solve(
                    position, quaternion, seed_joint_degrees=seed_joint_degrees
                )
            except Exception:
                joints = None
            solution = _valid_joints(joints) if joints is not None else None
            if solution is None:
                self._log_ik_failure(-1)
            return solution
        pose_euler = [*position, *quaternion_to_euler(quaternion)]
        try:
            status, joints = self.adapter.inverse_kinematics(list(seed_joint_degrees), pose_euler)
        except Exception:
            self._log_ik_failure(-1)
            return None
        solution = _valid_joints(joints) if status == 0 and joints else None
        if solution is None:
            self._log_ik_failure(status)
        return solution

    def _custom_ik_matches_sdk(self, joint_degrees: Sequence[float]) -> bool:
        """Compare the custom IK's TCP with SDK FK once per session.

        Both are evaluated at the same joints (the seed, which starts the session
        at the measured joints), so any gap is a TCP definition mismatch.

        The session target is expressed in the SDK FK frame (Pika Mixed anchors
        it on get_current_pose), so a custom IK with a different tool offset
        would move the arm by that offset. On a mismatch or a failed check the
        session uses the SDK IK instead.
        """
        if self._custom_ik_verified is not None:
            return self._custom_ik_verified
        reason = ""
        try:
            status, sdk_pose = self.adapter.forward_kinematics(list(joint_degrees))
            if status != 0 or len(sdk_pose) != 6:
                reason = f"SDK forward kinematics failed (api2_status={status})"
            else:
                ik_position, ik_quaternion = self._ik_solver.forward_kinematics(list(joint_degrees))
                sdk_quaternion = euler_to_quaternion(*sdk_pose[3:])
                distance = math.dist(ik_position, sdk_pose[:3])
                delta = multiply(conjugate(sdk_quaternion), normalize(ik_quaternion))
                angle = 2.0 * math.acos(min(1.0, abs(delta[0])))
                if distance > _TCP_MATCH_POSITION_M or angle > _TCP_MATCH_ANGLE_RAD:
                    reason = (
                        f"custom IK TCP differs from SDK FK by {distance * 1000.0:.1f} mm "
                        f"and {math.degrees(angle):.2f} deg"
                    )
        except Exception as error:
            reason = f"TCP check failed: {type(error).__name__}: {error}"
        self._custom_ik_verified = not reason
        if self._logger is not None:
            if reason:
                self._logger.error(
                    f"{reason} for {self.arm_id}; using the RealMan SDK IK for this pose session"
                )
            else:
                self._logger.info(f"Custom IK TCP matches SDK FK for {self.arm_id}")
        return self._custom_ik_verified

    def _log_ik_failure(self, status: int) -> None:
        now = self._monotonic()
        if now - self._last_ik_failure_log < 1.0:
            return
        self._last_ik_failure_log = now
        if self._logger is not None:
            self._logger.warning(
                f"Inverse kinematics failed for {self.arm_id} "
                f"(api2_status={status}); holding the previous joint target"
            )

    def cancel(self) -> PoseResult:
        return self._stop_and_join(PoseTerminalState.CANCELED, "pose session canceled")

    def shutdown(self) -> int:
        return self._stop_and_join(PoseTerminalState.CANCELED, "pose session shutdown").api2_status

    def clear_lockout_after_disconnect(self) -> bool:
        with self._condition:
            if self._thread is not None or self._safety_thread is not None or self._running or self._stop_in_progress:
                return False
            self._goal = None
            self._result = None
            self._lockout = False
            self._release_locked()
            return True

    def fast_stop_if_owned(self) -> int | None:
        with self._condition:
            if not self._owns_ownership:
                return None
            if self._stop_in_progress:
                while self._stop_in_progress:
                    self._condition.wait()
                return self._result.api2_status if self._result is not None else -1
            self._stop_in_progress = True
            self._running = False
            self._stop_event.set()
        try:
            status = int(self.adapter.stop())
        except Exception:
            status = -1
        self._join_threads()
        with self._condition:
            self._result = PoseResult(False, PoseTerminalState.ABORTED, status, "pose session fast-stopped")
            self._stop_in_progress = False
            self._lockout = status != 0
            if not self._lockout:
                self._release_locked()
            self._done_event.set()
            self._condition.notify_all()
        return status

    # rclpy ActionServer lifecycle -----------------------------------------
    def goal_callback(self, goal_request: Any) -> Any:
        try:
            from rclpy.action import GoalResponse
            accepted = GoalResponse.ACCEPT if self.start(goal_request) else GoalResponse.REJECT
        except ImportError:
            accepted = self.start(goal_request)
        return accepted

    def cancel_callback(self, _goal_handle: Any) -> Any:
        try:
            from rclpy.action import CancelResponse
            return CancelResponse.ACCEPT
        except ImportError:
            return True

    def accepted_callback(self, goal_handle: Any) -> None:
        goal_handle.execute()

    def execute(self, goal_handle: Any) -> Any:
        period = max(0.1, (self._goal.control_period_ms / 1000.0) if self._goal else 0.02)
        while self.running:
            if getattr(goal_handle, "is_cancel_requested", False):
                self.cancel()
                break
            self._publish_feedback(goal_handle)
            self._done_event.wait(period)
        result = self.result
        if result.terminal_state == PoseTerminalState.CANCELED:
            goal_handle.canceled()
        elif result.terminal_state in (PoseTerminalState.ABORTED, PoseTerminalState.WATCHDOG_STOP):
            goal_handle.abort()
        else:
            goal_handle.succeed()
        return _ros_result(result)

    def _validate_goal(self, goal: Any) -> _Goal:
        reference_type = ReferenceType(int(_field(goal, "reference_type")))
        if reference_type is not ReferenceType.BASE:
            raise ValueError("Cartesian pose streaming currently requires BASE reference")
        reference_name = _field(goal, "reference_name")
        expected = self._active_frame(reference_type) if callable(self._active_frame) else self._active_frame[reference_type]
        controller, ros_frame = _frame_value(expected)
        if reference_name != controller:
            raise ValueError(f"reference_name must equal active verified frame {controller!r}")
        period = positive_int(_field(goal, "control_period_ms"), "control_period_ms")
        if period > self.settings.velocity_watchdog_ms:
            raise ValueError("control_period_ms must not exceed the configured watchdog")
        watchdog = positive_int(_field(goal, "watchdog_ms"), "watchdog_ms")
        if watchdog > self.settings.velocity_watchdog_ms:
            raise ValueError("watchdog_ms exceeds the configured watchdog")
        linear_speed = _bounded_positive(_field(goal, "max_linear_speed_mps"), self.settings.max_linear_speed_mps, "max_linear_speed_mps")
        angular_speed = _bounded_positive(_field(goal, "max_angular_speed_radps"), self.settings.max_angular_speed_radps, "max_angular_speed_radps")
        linear_accel = _bounded_positive(_field(goal, "max_linear_accel_mps2"), self.settings.max_linear_accel_mps2, "max_linear_accel_mps2")
        angular_accel = _bounded_positive(_field(goal, "max_angular_accel_radps2"), self.settings.max_angular_accel_radps2, "max_angular_accel_radps2")
        velocity_percent = _percent(_field(goal, "velocity_percent"), 50, "velocity_percent")
        blend_radius_percent = _percent(_field(goal, "blend_radius_percent"), 100, "blend_radius_percent")
        trajectory_mode = int(_field(goal, "trajectory_mode"))
        radio = int(_field(goal, "radio"))
        if trajectory_mode not in {0, 1, 2} or not 0 <= radio <= {0: 0, 1: 100, 2: 1000}[trajectory_mode]:
            raise ValueError("trajectory_mode/radio is invalid")
        return _Goal(reference_type, reference_name, ros_frame, period, watchdog, linear_speed, angular_speed, linear_accel, angular_accel, bool(_field(goal, "follow")), trajectory_mode, radio, velocity_percent, blend_radius_percent)

    def _run_loop(self) -> None:
        goal = self._goal
        if goal is None:
            return
        deadline = self._monotonic()
        try:
            while not self._stop_event.is_set():
                deadline += goal.control_period_ms / 1000.0
                if self._stop_event.wait(max(0.0, deadline - self._monotonic())):
                    break
                self.tick()
                if self._monotonic() > deadline:
                    deadline = self._monotonic()
        except Exception as error:
            self._stop_and_join(PoseTerminalState.ABORTED, f"pose loop failed: {error}", api2_status=-1)

    def _run_safety(self) -> None:
        try:
            while self.running:
                with self._condition:
                    goal = self._goal
                    deadline = self._command_received_at + (goal.watchdog_ms / 1000.0 if goal else 0.0)
                    remaining = deadline - self._monotonic()
                    if remaining > 0:
                        self._condition.wait(timeout=remaining)
                        continue
                self._stop_and_join(PoseTerminalState.WATCHDOG_STOP, "pose command watchdog expired")
                return
        except Exception as error:
            self._stop_and_join(PoseTerminalState.ABORTED, f"pose safety supervisor failed: {error}", api2_status=-1)

    def _stop_and_join(self, state: PoseTerminalState, message: str, *, api2_status: int = 0) -> PoseResult:
        with self._condition:
            if not self._owns_ownership:
                return self._result or PoseResult(False, state, api2_status, message)
            if self._stop_in_progress:
                while self._stop_in_progress:
                    self._condition.wait()
                return self._result or PoseResult(False, state, api2_status, message)
            self._stop_in_progress = True
            self._running = False
            self._phase = PoseFeedbackPhase.STOPPING
            self._stop_event.set()
            self._condition.notify_all()
        try:
            stop_status = int(self.adapter.slow_stop())
        except Exception:
            stop_status = -1
        self._join_threads()
        final_status = stop_status if stop_status != 0 else api2_status
        result = PoseResult(False, state, final_status, message)
        with self._condition:
            self._result = result
            self._stop_in_progress = False
            self._lockout = stop_status != 0
            if not self._lockout:
                self._release_locked()
            self._done_event.set()
            self._condition.notify_all()
        return result

    def _join_threads(self) -> None:
        current = threading.current_thread()
        for thread in (self._thread, self._safety_thread):
            if thread is not None and thread is not current:
                thread.join(timeout=self.settings.stop_timeout_sec)
        self._thread = None
        self._safety_thread = None

    def _release_locked(self) -> None:
        if self._owns_ownership:
            self.ownership.release(self.arm_id)
            self._owns_ownership = False

    def _read_ros_time_ns(self) -> int:
        return int(self._ros_time_now_ns()) if self._ros_time_now_ns is not None else 0

    def _publish_feedback(self, goal_handle: Any) -> None:
        if not hasattr(goal_handle, "publish_feedback"):
            return
        feedback_type = getattr(getattr(goal_handle, "request", None), "__class__", None)
        del feedback_type


def _pose_values(message: Any) -> tuple[tuple[float, float, float], tuple[float, float, float, float], str, int]:
    header = getattr(message, "header", None)
    stamp = getattr(header, "stamp", None)
    pose = getattr(message, "pose", None)
    position = getattr(pose, "position", None)
    orientation = getattr(pose, "orientation", None)
    values = (float(position.x), float(position.y), float(position.z))
    quaternion = (float(orientation.w), float(orientation.x), float(orientation.y), float(orientation.z))
    if not all(math.isfinite(value) for value in (*values, *quaternion)):
        raise ValueError("PoseStamped must contain finite values")
    normalized = normalize(quaternion)
    norm = math.sqrt(sum(value * value for value in quaternion))
    if abs(norm - 1.0) > 1.0e-3:
        raise ValueError("PoseStamped must contain a unit quaternion")
    stamp_ns = int(getattr(stamp, "sec", 0)) * 1_000_000_000 + int(getattr(stamp, "nanosec", 0))
    return values, normalized, str(getattr(header, "frame_id", "")), stamp_ns


def _frame_value(value: Any) -> tuple[str, str]:
    if isinstance(value, str):
        return value, value
    if isinstance(value, Sequence) and len(value) == 2:
        return str(value[0]), str(value[1])
    return str(getattr(value, "controller_name")), str(getattr(value, "ros_frame_id"))


def _field(value: Any, name: str) -> Any:
    return value.get(name) if isinstance(value, Mapping) else getattr(value, name)


def _bounded_positive(value: Any, maximum: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) <= 0 or float(value) > maximum:
        raise ValueError(f"{name} exceeds configured limit")
    return float(value)


def _percent(value: Any, default: int, name: str) -> int:
    if value is None or value == 0:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 100:
        raise ValueError(f"{name} must be an integer in 1..100")
    return value


def _limit_position(current: Sequence[float], target: Sequence[float], maximum_delta: float) -> tuple[float, float, float]:
    delta = [float(target[i]) - float(current[i]) for i in range(3)]
    distance = math.sqrt(sum(value * value for value in delta))
    if distance <= maximum_delta or distance == 0.0:
        return tuple(float(value) for value in target)  # type: ignore[return-value]
    scale = maximum_delta / distance
    return tuple(float(current[i]) + delta[i] * scale for i in range(3))  # type: ignore[return-value]


def _limit_quaternion(current: Sequence[float], target: Sequence[float], maximum_angle: float) -> tuple[float, float, float, float]:
    # Component interpolation is deliberately conservative; the vendor adapter
    # receives a normalized quaternion and the angular speed cap is an upper bound.
    delta = [float(target[i]) - float(current[i]) for i in range(4)]
    distance = math.sqrt(sum(value * value for value in delta))
    if distance == 0.0 or maximum_angle >= distance:
        return normalize(target)
    scale = maximum_angle / distance
    return normalize(tuple(float(current[i]) + delta[i] * scale for i in range(4)))


def _ros_result(result: PoseResult) -> Any:
    try:
        from realman_msgs.action import CartesianPose
        message = CartesianPose.Result()
        message.success = result.success
        message.terminal_state = int(result.terminal_state)
        message.api2_status = result.api2_status
        message.message = result.message
        return message
    except ImportError:
        return result


__all__ = ["CartesianPoseSession", "PoseFeedbackPhase", "PoseResult", "PoseTerminalState"]
