"""ROS wrapper: inputs, capture-time TF, active-tool check, /solve_ik client and the detection action."""

from collections import deque
import json
import math
import os
from pathlib import Path
import threading
import time

import numpy as np
import rclpy
from rclpy.action import ActionServer, CancelResponse, GoalResponse
from rclpy.callback_groups import MutuallyExclusiveCallbackGroup, ReentrantCallbackGroup
from rclpy.duration import Duration
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy, qos_profile_sensor_data
from rclpy.time import Time
from sensor_msgs.msg import CameraInfo, Image, JointState
from std_msgs.msg import String
from tf2_ros import Buffer, TransformListener

from realman_msgs.action import DetectGraspTarget
from realman_msgs.srv import SolveIk

from .capture import CaptureNotReady, freeze_frame
from .debug_bundle import new_run_id, write_bundle
from .config import default_config_root, load_served_settings
from .frames import from_pose
from .ik import DriverIkPort
from .pipeline import DEFAULT_AVOID_RADIUS_M, Canceled, DetectionOutcome, detect
from .vision import VisionClient

ACTION_NAME = "~/detect_grasp_target"
EVENTS_TOPIC = "~/events"


class ArmChannel:
    """Everything one served arm needs: its profile settings, wrist RGB-D + joint inputs, tool state and IK client."""

    def __init__(self, settings):
        self.settings = settings
        self.arm = settings.profile["arm"]
        self.inputs = {name: deque(maxlen=30) for name in ("color", "depth", "color_info", "depth_info", "joints")}
        self.inputs_lock = threading.Lock()
        self.tool_state = None
        self.ik_client = None


class Pose6dPerceptionNode(Node):
    def __init__(self):
        super().__init__("pose6d_perception")
        # One channel per served profile (served_profiles in pose6d_perception.yaml); the first is default_profile.
        self.channels = {arm: ArmChannel(settings) for arm, settings in load_served_settings(default_config_root()).items()}
        self.default_arm = next(iter(self.channels))
        self.settings = self.channels[self.default_arm].settings  # arm-independent sections (raw, models, ...)
        self.vision = VisionClient(self.settings.raw["vision"])
        # One detection at a time across all arms: they share the YOLO / SAM2 / WAPR servers.
        self.busy = threading.Lock()
        self.tf = Buffer(cache_time=Duration(seconds=60))
        self.tf_listener = TransformListener(self.tf, self)

        sensors = MutuallyExclusiveCallbackGroup()
        latched = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.service_group = ReentrantCallbackGroup()
        for channel in self.channels.values():
            profile = channel.settings.profile
            for name, topic_key, message_type in (("color", "color_topic", Image), ("depth", "depth_topic", Image),
                                                  ("color_info", "color_info_topic", CameraInfo),
                                                  ("depth_info", "depth_info_topic", CameraInfo),
                                                  ("joints", "joint_topic", JointState)):
                self.create_subscription(message_type, profile[topic_key],
                                         lambda message, channel=channel, name=name: self._receive(channel, name, message),
                                         qos_profile_sensor_data, callback_group=sensors)
            self.create_subscription(String, f"/{channel.arm}/coordinates/state",
                                     lambda message, channel=channel: self._coordinates(channel, message), latched,
                                     callback_group=sensors)
            channel.ik_client = self.create_client(SolveIk, f"/{channel.arm}/solve_ik", callback_group=self.service_group)
        # Every layout arm's joints, for the motion_plan clearance check against the other arms.
        self.arm_joints = {}               # arm -> (JointState, time.monotonic() at receipt)
        self.arm_joints_lock = threading.Lock()
        plan = self.settings.motion_plan
        for arm in sorted((plan or {}).get("layout", {}).get("robots", {})) if plan and plan["enabled"] else ():
            self.create_subscription(JointState, f"/{arm}/joint_states",
                                     lambda message, arm=arm: self._arm_joints(arm, message),
                                     qos_profile_sensor_data, callback_group=sensors)
        self._goal_channel = None         # the ArmChannel of the executing goal
        # Per-goal state: set in _run, cleared in _run's finally, used by _solve.
        # Only valid while a goal is executing (self.busy is held).
        self._goal_deadline = None        # time.monotonic() deadline; None outside a goal
        self._goal_check_cancel = None    # callable; raises Canceled or TimeoutError
        # /solve_ik availability this goal: "unknown" until checked, then "ok" or "unavailable".
        # Once "unavailable", every later IK call of the same goal fails at once (ik_unavailable)
        # instead of waiting service_timeout_sec again until the goal times out.
        self._goal_ik_service = "unknown"
        debug = self.settings.raw.get("debug", {}) or {}
        self.debug_enabled = bool(debug.get("enabled", True))
        self.debug_keep_runs = int(debug.get("keep_runs", 50))
        self.debug_root = Path(os.environ.get("REALMAN_LOG_ROOT", str(Path.cwd() / "logs"))) / str(
            debug.get("output_subdirectory", "pose6d"))
        self._run_context = None  # (run_id, run, stages, started) while a goal executes
        # Live stage/result events for the :8765 /pose6d.html page (one JSON object per message).
        self.events = self.create_publisher(String, EVENTS_TOPIC, QoSProfile(
            depth=20, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.VOLATILE))
        self.server = ActionServer(self, DetectGraspTarget, ACTION_NAME, self._execute,
                                   goal_callback=self._accept, cancel_callback=lambda _: CancelResponse.ACCEPT,
                                   callback_group=ReentrantCallbackGroup())
        served = ", ".join(f"{arm} (profile {channel.settings.profile['name']}, calibration "
                           f"{channel.settings.calibration_problem or 'available'})"
                           for arm, channel in self.channels.items())
        self.get_logger().info(f"pose6d perception ready: arms {served}; models {sorted(self.settings.models)}")

    def _receive(self, channel, name, message):
        with channel.inputs_lock:
            channel.inputs[name].append(message)

    def _arm_joints(self, arm, message):
        with self.arm_joints_lock:
            self.arm_joints[arm] = (message, time.monotonic())

    def _arm_states(self, own_arm):
        """{arm: {"joint_degrees", "age_sec"}} of the other arms; an arm never heard from is left out."""
        now = time.monotonic()
        with self.arm_joints_lock:
            latest = dict(self.arm_joints)
        states = {}
        for arm, (message, received) in latest.items():
            positions = list(message.position)[:6]
            if arm == own_arm or len(positions) != 6 or not all(math.isfinite(v) for v in positions):
                continue
            states[arm] = {"joint_degrees": [math.degrees(v) for v in positions], "age_sec": now - received}
        return states

    def _coordinates(self, channel, message):
        try:
            channel.tool_state = json.loads(message.data)
        except ValueError:
            self.get_logger().warning(f"ignoring malformed /{channel.arm}/coordinates/state message")

    def _channel(self):
        """The executing goal's arm; outside a goal (tests) the default arm."""
        return self._goal_channel or self.channels[self.default_arm]

    def _accept(self, _goal):
        # One detection at a time; the lock is released when _execute returns.
        return GoalResponse.ACCEPT if self.busy.acquire(blocking=False) else GoalResponse.REJECT

    def _lookup(self, parent, child, stamp):
        tf = self.tf.lookup_transform(parent, child, Time(nanoseconds=stamp), timeout=Duration(seconds=1.0))
        p, q = tf.transform.translation, tf.transform.rotation
        return from_pose([p.x, p.y, p.z], [q.w, q.x, q.y, q.z])

    def _solve(self, position, quaternion, seed):
        configured_timeout = self.settings.raw["ik"]["service_timeout_sec"]

        # Fail fast if the goal's deadline has passed or cancel was requested.
        # Raises Canceled or TimeoutError; DriverIkPort.solve_preferred swallows these
        # so the next check_cancel() in pipeline.detect propagates them correctly.
        if self._goal_check_cancel is not None:
            self._goal_check_cancel()
        channel = self._channel()

        # Clamp the wait budget to the remaining goal time.
        if self._goal_deadline is not None:
            remaining = self._goal_deadline - time.monotonic()
            budget = max(0.0, min(remaining, configured_timeout))
        else:
            budget = configured_timeout

        # Check service availability once per goal (not on every IK call).
        if self._goal_ik_service == "unavailable":
            raise TimeoutError(f"/{channel.arm}/solve_ik is not available")
        if self._goal_ik_service == "unknown":
            if not channel.ik_client.wait_for_service(timeout_sec=budget):
                self._goal_ik_service = "unavailable"
                raise TimeoutError(f"/{channel.arm}/solve_ik is not available")
            self._goal_ik_service = "ok"
            # Recompute remaining budget after the (potentially blocking) service check.
            if self._goal_deadline is not None:
                remaining = self._goal_deadline - time.monotonic()
                budget = max(0.0, min(remaining, configured_timeout))

        request = SolveIk.Request(reference_type=SolveIk.Request.BASE, reference_name="base",
                                  seed_joint_degrees=seed, pose_position_m=position, pose_quaternion_wxyz=quaternion)
        done = threading.Event()
        future = channel.ik_client.call_async(request)
        future.add_done_callback(lambda _: done.set())
        if not done.wait(budget):
            future.cancel()
            raise TimeoutError(f"/{channel.arm}/solve_ik did not answer within {budget:.1f} s")
        response = future.result()
        return response.success, response.api2_status, list(response.joint_degrees), response.message

    def _tool_problem(self):
        channel = self._channel()
        state = channel.tool_state
        wanted = channel.settings.tool_name
        if not isinstance(state, dict):
            return f"no /{channel.arm}/coordinates/state received; cannot confirm the active tool is {wanted}"
        if state.get("current_tool") != wanted or state.get("tool_matched") is not True:
            return (f"active tool is {state.get('current_tool')} (matched={state.get('tool_matched')}); "
                    f"select {wanted} before detecting")
        return None

    def _capture(self, channel, deadline, check_cancel):
        not_before = self.get_clock().now().nanoseconds
        problem = "waiting for RGB-D and a stationary arm"
        while time.monotonic() < deadline:
            check_cancel()
            with channel.inputs_lock:
                streams = {name: list(values) for name, values in channel.inputs.items()}
            try:
                return freeze_frame(streams, self.get_clock().now().nanoseconds, not_before, channel.settings,
                                    self._lookup)
            except CaptureNotReady as error:
                problem = str(error)
            time.sleep(.02)
        raise TimeoutError(problem)

    def _emit(self, payload):
        try:
            self.events.publish(String(data=json.dumps(payload, separators=(",", ":"))))
        except Exception as error:  # noqa: BLE001 - monitoring must never break a detection
            self.get_logger().warning(f"pose6d event publish failed: {error}")

    def _execute(self, goal_handle):
        goal = goal_handle.request
        started = time.monotonic()
        run_id = new_run_id(token=os.urandom(4).hex())
        trace = {}
        stages = []
        run = {"arm_id": goal.arm_id, "object_id": goal.object_id, "timeout_sec": goal.timeout_sec,
               "avoid_positions_m": [float(v) for v in goal.avoid_positions_m], "avoid_radius_m": goal.avoid_radius_m,
               "started_at": time.time(), "stages": stages}
        self._run_context = (run_id, run, stages, started)
        self._emit({"type": "pose6d_stage", "run_id": run_id, "stage": "start", "arm_id": goal.arm_id,
                    "object_id": goal.object_id, "elapsed_sec": 0.0})
        try:
            outcome = self._run(goal_handle, trace)
        except Exception as error:  # never leave a goal without a result
            self.get_logger().error(f"detection crashed: {type(error).__name__}: {error}")
            outcome = DetectionOutcome("vision_failed", f"internal error: {type(error).__name__}: {error}")
        finally:
            self._run_context = None
            self.busy.release()
        run["duration_sec"] = time.monotonic() - started
        if stages:
            stages[-1]["duration_sec"] = run["duration_sec"] - stages[-1]["elapsed_sec"]
        bundle = ""
        if self.debug_enabled:
            try:
                bundle = write_bundle(self.debug_root, run_id, run, trace, outcome, keep_runs=self.debug_keep_runs).name
            except Exception as error:  # noqa: BLE001 - the detection result matters more than its record
                self.get_logger().warning(f"pose6d debug bundle not written: {type(error).__name__}: {error}")
        self._emit({"type": "pose6d_result", "run_id": run_id, "bundle": bundle, "arm_id": goal.arm_id,
                    "object_id": trace.get("object_id", goal.object_id), "reason": outcome.reason,
                    "message": outcome.message, "duration_sec": run["duration_sec"],
                    "instance_count": outcome.instance_count, "candidate_count": outcome.candidate_count})
        result = DetectGraspTarget.Result()
        for key, value in outcome.__dict__.items():
            setattr(result, key, value)
        if outcome.reason == "canceled" and goal_handle.is_cancel_requested:
            goal_handle.canceled()
        else:
            goal_handle.succeed()
        self._log_outcome(outcome)
        return result

    def _log_outcome(self, outcome):
        # Two call sites: rclpy refuses one call site logging at different severities
        # ("Logger severity cannot be changed between calls"), which failed every goal after the first warning.
        text = f"detection {outcome.reason}: {outcome.message}"
        if outcome.reason in ("ok", "no_object", "no_candidate"):
            self.get_logger().info(text)
        else:
            self.get_logger().warning(text)

    def _run(self, goal_handle, trace=None):
        goal = goal_handle.request
        channel = self.channels.get(goal.arm_id)
        if channel is None:
            return DetectionOutcome("invalid_goal", f"this node serves arms {', '.join(self.channels)}, not {goal.arm_id!r}"
                                    " (add its profile to served_profiles in pose6d_perception.yaml)")
        if not (goal.timeout_sec > 0 and np.isfinite(goal.timeout_sec)):
            return DetectionOutcome("invalid_goal", "timeout_sec must be positive and finite")
        if goal.object_id and goal.object_id not in self.settings.models:
            return DetectionOutcome("invalid_goal", f"unknown object_id {goal.object_id}")
        avoid = np.asarray(goal.avoid_positions_m, dtype=np.float64)
        if avoid.size % 3 or not np.all(np.isfinite(avoid)):
            return DetectionOutcome("invalid_goal", "avoid_positions_m must be finite x,y,z triples")
        if not (np.isfinite(goal.avoid_radius_m) and goal.avoid_radius_m >= 0):
            return DetectionOutcome("invalid_goal", "avoid_radius_m must be >= 0 and finite")
        previous = [float(v) for v in goal.previous_nudge_direction]
        if previous and (len(previous) != 3 or not np.all(np.isfinite(previous))):
            return DetectionOutcome("invalid_goal", "previous_nudge_direction must be empty or x,y,z")
        start = [float(v) for v in goal.plan_start_joint_degrees]
        if start and (len(start) != 6 or not np.all(np.isfinite(start))):
            return DetectionOutcome("invalid_goal", "plan_start_joint_degrees must be empty or six joint degrees")
        avoid_radius = goal.avoid_radius_m or DEFAULT_AVOID_RADIUS_M
        deadline = time.monotonic() + goal.timeout_sec

        def check_cancel():
            if goal_handle.is_cancel_requested:
                raise Canceled()
            if time.monotonic() > deadline:
                raise TimeoutError(f"detection exceeded timeout_sec {goal.timeout_sec}")

        def stage(name):
            feedback = DetectGraspTarget.Feedback(stage=name)
            goal_handle.publish_feedback(feedback)
            context = self._run_context
            if context is not None:
                run_id, _run, stages, started = context
                elapsed = time.monotonic() - started
                if stages:
                    stages[-1]["duration_sec"] = elapsed - stages[-1]["elapsed_sec"]
                stages.append({"stage": name, "elapsed_sec": elapsed})
                self._emit({"type": "pose6d_stage", "run_id": run_id, "stage": name, "elapsed_sec": elapsed})

        # Publish per-goal state for _solve so it can bound its waits.
        # Cleared in the finally block even if an exception propagates.
        self._goal_channel = channel
        self._goal_deadline = deadline
        self._goal_check_cancel = check_cancel
        self._goal_ik_service = "unknown"
        try:
            try:
                # The tool is checked inside detect(), right before grasp IK, so perception still runs.
                stage("capture")
                try:
                    frame = self._capture(channel, min(deadline, time.monotonic() + self.settings.raw["capture"]["capture_timeout_sec"]),
                                          check_cancel)
                except TimeoutError as error:
                    return DetectionOutcome("capture_failed", f"capture failed: {error}")
                plan = channel.settings.motion_plan
                if plan is not None and plan["enabled"]:
                    frame["arm_states"] = self._arm_states(channel.arm)
                return detect(frame, goal.object_id, channel.settings, self.vision, DriverIkPort(self._solve),
                              on_stage=stage, check_cancel=check_cancel, deadline=deadline, trace=trace,
                              tool_problem=self._tool_problem, avoid_positions_m=avoid.reshape(-1, 3),
                              avoid_radius_m=avoid_radius,
                              screening_profiles=list(goal.screening_profiles),
                              plan_nudge=bool(goal.plan_nudge),
                              previous_nudge_direction=previous or None,
                              plan_start_joint_degrees=start or None,
                              holding_object=bool(goal.holding_object))
            except Canceled:
                return DetectionOutcome("canceled", "detection canceled")
            except TimeoutError as error:
                return DetectionOutcome("vision_failed", str(error))
        finally:
            self._goal_channel = None
            self._goal_deadline = None
            self._goal_check_cancel = None
            self._goal_ik_service = "unknown"


def main():
    rclpy.init()
    node = Pose6dPerceptionNode()
    executor = MultiThreadedExecutor()
    executor.add_node(node)
    try:
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        executor.shutdown()
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
