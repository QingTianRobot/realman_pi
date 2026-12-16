import ast
import importlib
import importlib.util
import json
import math
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from realman_robot_driver.coordinate_manager import CoordinateManager, CoordinatePolicy
from realman_robot_driver.coordinate_services import CoordinateOperationResult


NODE_PATH = (
    Path(__file__).resolve().parents[1]
    / "realman_robot_driver"
    / "realman_driver_node.py"
)
PACKAGE_ROOT = NODE_PATH.parents[1]
REPOSITORY_ROOT = NODE_PATH.parents[4]
SINGLE_LAUNCH_PATH = PACKAGE_ROOT / "launch" / "realman_driver.launch.py"
THREE_LAUNCH_PATH = PACKAGE_ROOT / "launch" / "three_realman_drivers.launch.py"
SYSTEM_LAUNCH_PATH = REPOSITORY_ROOT / "src" / "realman_bringup" / "launch" / "system.launch.py"
COORDINATES_CONFIG_PATH = REPOSITORY_ROOT / "config" / "ros" / "realman_coordinates.yaml"


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _coordinate_services_module():
    try:
        return importlib.import_module("realman_robot_driver.coordinate_services")
    except ModuleNotFoundError:
        pytest.fail("coordinate service handler module is not implemented")


class FakeCoordinateAdapter:
    def __init__(self) -> None:
        self.arm_id = "l"
        self._tool = _controller_tool("other")
        self._work = _controller_work("other")
        self.calls: list[tuple[object, ...]] = []

    @property
    def tool(self):
        return self._tool

    @tool.setter
    def tool(self, value):
        self._tool = _controller_tool(value) if isinstance(value, str) else value

    @property
    def work(self):
        return self._work

    @work.setter
    def work(self, value):
        self._work = _controller_work(value) if isinstance(value, str) else value

    def current_tool_frame(self):
        self.calls.append(("current_tool_frame",))
        return 0, self._tool

    def current_work_frame(self):
        self.calls.append(("current_work_frame",))
        return 0, self._work

    def set_tool_frame(self, frame):
        self.calls.append(("set_tool_frame", frame))
        self._tool = frame
        return 0

    def set_work_frame(self, frame):
        self.calls.append(("set_work_frame", frame))
        self._work = frame
        return 0

    def change_tool_frame(self, name):
        self.calls.append(("change_tool_frame", name))
        self._tool = _controller_tool(name)
        return 0

    def change_work_frame(self, name):
        self.calls.append(("change_work_frame", name))
        self._work = _controller_work(name)
        return 0

    def disconnect(self):
        self.calls.append(("disconnect",))
        return 0

    def shutdown(self):
        self.calls.append(("shutdown",))
        return 0


def _controller_tool(name: str):
    if name == "tcpgrip":
        return SimpleNamespace(
            controller_name=name,
            xyz_m=(0.0, 0.0, 0.212),  # arm l tcpgrip in config/ros/realman_coordinates.yaml
            quaternion_wxyz=(1.0, 0.0, 0.0, 0.0),
            payload_kg=0.80,
            center_of_mass_m=(0.0, 0.0, 0.060),
        )
    return SimpleNamespace(
        controller_name=name,
        xyz_m=(0.0, 0.0, 0.0),
        quaternion_wxyz=(1.0, 0.0, 0.0, 0.0),
        payload_kg=0.0,
        center_of_mass_m=(0.0, 0.0, 0.0),
    )


def _controller_work(name: str):
    return SimpleNamespace(
        controller_name=name,
        xyz_m=(0.0, 0.0, 0.0),
        quaternion_wxyz=(1.0, 0.0, 0.0, 0.0),
        payload_kg=None,
        center_of_mass_m=None,
    )


class FakeArmOwnership:
    def __init__(self) -> None:
        self.owner: str | None = None

    def is_busy(self, arm: str) -> bool:
        assert arm == "l"
        return self.owner is not None

    def acquire(self, arm: str) -> bool:
        assert arm == "l"
        if self.owner is not None:
            return False
        self.owner = "coordinate"
        return True

    def release(self, arm: str) -> None:
        assert arm == "l"
        assert self.owner is not None
        self.owner = None


class RaisingArmOwnership(FakeArmOwnership):
    def __init__(self, failure: str) -> None:
        super().__init__()
        self.failure = failure

    def acquire(self, arm: str) -> bool:
        if self.failure == "acquire":
            raise RuntimeError("forced acquire failure")
        return super().acquire(arm)

    def release(self, arm: str) -> None:
        super().release(arm)
        if self.failure == "release":
            raise RuntimeError("forced release failure")


def _coordinate_context():
    adapter = FakeCoordinateAdapter()
    ownership = FakeArmOwnership()
    manager = CoordinateManager.from_yaml(
        COORDINATES_CONFIG_PATH,
        is_arm_busy=ownership.is_busy,
        acquire_arm=ownership.acquire,
        release_arm=ownership.release,
    )
    return manager, adapter, ownership


def _launch_calls(path: Path, function_name: str) -> list[ast.Call]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    function = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == function_name
    )
    return [node for node in ast.walk(function) if isinstance(node, ast.Call)]


def _declared_launch_arguments(path: Path) -> set[str]:
    return {
        call.args[0].value
        for call in _launch_calls(path, "generate_launch_description")
        if isinstance(call.func, ast.Name)
        and call.func.id == "DeclareLaunchArgument"
        and call.args
        and isinstance(call.args[0], ast.Constant)
        and isinstance(call.args[0].value, str)
    }


def _dict_keys_in_calls(path: Path, function_name: str, call_name: str) -> list[set[str]]:
    result = []
    for call in _launch_calls(path, function_name):
        if not isinstance(call.func, ast.Name) or call.func.id != call_name:
            continue
        keys: set[str] = set()
        for node in ast.walk(call):
            if isinstance(node, ast.Dict):
                keys.update(
                    key.value
                    for key in node.keys
                    if isinstance(key, ast.Constant) and isinstance(key.value, str)
                )
        result.append(keys)
    return result


ROS_ACTION_RUNTIME_AVAILABLE = all(
    _has_module(name)
    for name in (
        "rclpy",
        "sensor_msgs.msg",
        "realman_msgs.action",
        "realman_msgs.srv",
    )
)

if ROS_ACTION_RUNTIME_AVAILABLE:
    import rclpy

    from rclpy.action import get_action_names_and_types
    from rclpy.callback_groups import ReentrantCallbackGroup
    from realman_msgs.srv import SelectFrame, VerifyCoordinates
    from realman_robot_driver.realman_driver_node import RealManDriverNode
    from realman_robot_driver.realman_sdk_adapter import RobotState
    from sensor_msgs.msg import JointState
else:
    rclpy = None
    get_action_names_and_types = None
    ReentrantCallbackGroup = None
    RealManDriverNode = None
    RobotState = None
    JointState = None
    SelectFrame = None
    VerifyCoordinates = None


requires_ros_action_runtime = pytest.mark.skipif(
    not ROS_ACTION_RUNTIME_AVAILABLE,
    reason="generated realman_msgs and the ROS 2 Python runtime are required",
)


def _destroy_ros_nodes_and_shutdown(*nodes) -> None:
    try:
        for node in nodes:
            if node is not None:
                node.destroy_node()
    finally:
        if rclpy is not None and rclpy.ok():
            rclpy.shutdown()


def test_coordinates_verify_reports_mismatch_without_writes():
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()

    result = module.run_coordinate_operation(
        manager, adapter, ownership, "l", "verify"
    )

    assert result.success is True
    assert result.matched is False
    assert result.api2_status == 0
    assert adapter.calls == [("current_tool_frame",), ("current_work_frame",)]


def test_coordinates_apply_writes_then_reads_back():
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()

    result = module.run_coordinate_operation(
        manager, adapter, ownership, "l", "apply"
    )

    assert result.success is True
    assert result.matched is True
    assert result.api2_status == 0
    assert [call[0] for call in adapter.calls] == [
        "set_tool_frame",
        "set_work_frame",
        "change_tool_frame",
        "change_work_frame",
        "current_tool_frame",
        "current_work_frame",
    ]


def test_coordinates_select_tool_selects_configured_frame():
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()
    adapter.work = "cell"

    result = module.run_coordinate_operation(
        manager, adapter, ownership, "l", "select_tool", "tcpgrip"
    )

    assert result.success is True
    assert result.matched is True
    assert result.active_name == "tcpgrip"
    assert ("change_tool_frame", "tcpgrip") in adapter.calls


def test_coordinates_verify_preserves_api2_read_status():
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()

    def failed_tool_read():
        adapter.calls.append(("current_tool_frame",))
        return 37, None

    adapter.current_tool_frame = failed_tool_read

    result = module.run_coordinate_operation(
        manager, adapter, ownership, "l", "verify"
    )

    assert result.success is False
    assert result.matched is False
    assert result.api2_status == 37


@pytest.mark.parametrize(
    ("operation", "name"),
    [
        ("verify", ""),
        ("apply", ""),
        ("select_tool", "tcpgrip"),
        ("select_work", "cell"),
    ],
)
def test_coordinates_operations_reject_busy_arm_without_adapter_calls(
    operation: str, name: str
):
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()
    assert ownership.acquire("l") is True

    result = module.run_coordinate_operation(
        manager, adapter, ownership, "l", operation, name
    )

    assert result.success is False
    assert result.matched is False
    assert result.api2_status != 0
    assert "busy" in result.message
    assert adapter.calls == []


@pytest.mark.parametrize(
    ("operation", "name"),
    [
        ("verify", ""),
        ("apply", ""),
        ("select_tool", "tcpgrip"),
        ("select_work", "cell"),
    ],
)
def test_coordinates_publish_active_references_before_releasing_ownership(
    operation: str, name: str
):
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()
    adapter.tool = "tcpgrip"
    adapter.work = "cell"
    published = []

    def publish(result):
        assert ownership.acquire("l") is False
        published.append(result)

    result = module.run_coordinate_operation(
        manager,
        adapter,
        ownership,
        "l",
        operation,
        name,
        publish_result=publish,
    )

    assert result.success is True
    assert published == [result]
    assert ownership.owner is None


def test_coordinates_publisher_exception_fails_closed_and_releases_ownership():
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()

    def fail_publication(_result):
        raise RuntimeError("forced publication failure")

    result = module.run_coordinate_operation(
        manager,
        adapter,
        ownership,
        "l",
        "apply",
        publish_result=fail_publication,
    )

    assert result.success is False
    assert result.api2_status == -1
    assert "publication" in result.message
    assert manager.motion_allowed("l") is False
    assert ownership.owner is None


@pytest.mark.parametrize("failure", ["acquire", "release"])
def test_coordinates_ownership_exceptions_are_structured_failures(failure: str):
    module = _coordinate_services_module()
    adapter = FakeCoordinateAdapter()
    ownership = RaisingArmOwnership(failure)
    manager = CoordinateManager.from_yaml(
        COORDINATES_CONFIG_PATH,
        acquire_arm=ownership.acquire,
        release_arm=ownership.release,
    )

    result = module.run_coordinate_operation(
        manager, adapter, ownership, "l", "verify"
    )

    assert result.success is False
    assert result.api2_status == -1
    assert failure in result.message
    assert manager.motion_allowed("l") is False
    assert ownership.owner is None


def test_startup_mismatch_is_automatically_applied_even_with_verify_policy():
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()

    result = module.run_startup_coordinate_policy(manager, adapter, ownership, "l")

    assert result.success is True
    assert result.matched is True
    assert [call[0] for call in adapter.calls] == [
        "current_tool_frame",
        "current_work_frame",
        "set_tool_frame",
        "set_work_frame",
        "change_tool_frame",
        "change_work_frame",
        "current_tool_frame",
        "current_work_frame",
    ]


def test_startup_read_failure_does_not_write_controller_frames():
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()

    def failed_tool_read():
        adapter.calls.append(("current_tool_frame",))
        return 37, None

    adapter.current_tool_frame = failed_tool_read
    result = module.run_startup_coordinate_policy(manager, adapter, ownership, "l")

    assert result.success is False
    assert result.api2_status == 37
    assert adapter.calls == [("current_tool_frame",), ("current_work_frame",)]


def test_startup_reconciles_when_recovery_already_holds_ownership():
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()
    assert ownership.acquire("l") is True

    result = module.run_startup_coordinate_policy(
        manager,
        adapter,
        ownership,
        "l",
        ownership_already_acquired=True,
    )

    assert result.success is True
    assert result.matched is True
    assert ownership.owner == "coordinate"
    assert "set_tool_frame" in [call[0] for call in adapter.calls]
    ownership.release("l")


def test_explicit_apply_startup_verifies_before_writing_and_reading_back():
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()
    manager.policy = CoordinatePolicy("apply", "block_motion")

    result = module.run_startup_coordinate_policy(manager, adapter, ownership, "l")

    assert result.success is True
    assert [call[0] for call in adapter.calls] == [
        "current_tool_frame",
        "current_work_frame",
        "set_tool_frame",
        "set_work_frame",
        "change_tool_frame",
        "change_work_frame",
        "current_tool_frame",
        "current_work_frame",
    ]


def test_explicit_apply_startup_does_not_write_when_verify_already_matches():
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()
    manager.policy = CoordinatePolicy("apply", "block_motion")
    adapter.tool = "tcpgrip"
    adapter.work = "cell"

    result = module.run_startup_coordinate_policy(manager, adapter, ownership, "l")

    assert result.success is True
    assert result.matched is True
    assert adapter.calls == [("current_tool_frame",), ("current_work_frame",)]


def test_startup_rejects_busy_arm_without_adapter_calls():
    module = _coordinate_services_module()
    manager, adapter, ownership = _coordinate_context()
    assert ownership.acquire("l") is True

    result = module.run_startup_coordinate_policy(manager, adapter, ownership, "l")

    assert result.success is False
    assert result.api2_status == -1
    assert "busy" in result.message
    assert adapter.calls == []


def test_launches_declare_coordinate_and_motion_config_paths():
    expected = {"coordinates_config_file", "motion_config_file"}

    assert expected <= _declared_launch_arguments(SINGLE_LAUNCH_PATH)
    assert expected <= _declared_launch_arguments(THREE_LAUNCH_PATH)
    assert expected <= _declared_launch_arguments(SYSTEM_LAUNCH_PATH)


def test_driver_launches_pass_coordinate_and_motion_parameters_to_nodes():
    expected = {"coordinates_config_file", "motion_config_file"}

    assert any(
        expected <= keys
        for keys in _dict_keys_in_calls(SINGLE_LAUNCH_PATH, "_launch_node", "Node")
    )
    assert any(
        expected <= keys
        for keys in _dict_keys_in_calls(THREE_LAUNCH_PATH, "_launch_nodes", "Node")
    )


def test_system_launch_forwards_coordinate_and_motion_config_paths():
    expected = {"coordinates_config_file", "motion_config_file"}

    assert any(
        expected <= keys
        for keys in _dict_keys_in_calls(
            SYSTEM_LAUNCH_PATH,
            "generate_launch_description",
            "IncludeLaunchDescription",
        )
    )


def test_launch_config_defaults_follow_root_config_override():
    for path in (SINGLE_LAUNCH_PATH, THREE_LAUNCH_PATH, SYSTEM_LAUNCH_PATH):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        generate = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "generate_launch_description"
        )
        assignments = {
            target.id: value
            for node in generate.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
            for value in (node.value,)
        }

        for default_name in ("default_coordinates_config", "default_motion_config"):
            default = assignments[default_name]
            referenced_names = {
                node.id for node in ast.walk(default) if isinstance(node, ast.Name)
            }
            assert any(
                name in assignments
                and "REALMAN_CONFIG_ROOT" in ast.unparse(assignments[name])
                for name in referenced_names
            )


def test_main_uses_multithreaded_executor_instead_of_rclpy_spin():
    tree = ast.parse(NODE_PATH.read_text(encoding="utf-8"))
    imported_names = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    calls = [node.func for node in ast.walk(tree) if isinstance(node, ast.Call)]

    assert "MultiThreadedExecutor" in imported_names
    assert any(
        isinstance(function, ast.Name) and function.id == "MultiThreadedExecutor"
        for function in calls
    )
    assert not any(
        isinstance(function, ast.Attribute)
        and isinstance(function.value, ast.Name)
        and function.value.id == "rclpy"
        and function.attr == "spin"
        for function in calls
    )


def test_node_source_registers_execute_motion_action_with_all_lifecycle_callbacks():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert "ActionServer(" in source
    assert '"execute_motion"' in source
    assert "execute_callback=self.motion_coordinator.execute" in source
    assert "goal_callback=self.motion_coordinator.goal_callback" in source
    assert "cancel_callback=self.motion_coordinator.cancel_callback" in source
    assert "handle_accepted_callback=self.motion_coordinator.accepted_callback" in source
    assert "callback_group=self.motion_callback_group" in source


def test_node_source_registers_connected_trajectory_and_recovery_interfaces():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert '"execute_trajectory"' in source
    assert "execute_callback=self.motion_coordinator.execute_trajectory" in source
    assert "goal_callback=self.motion_coordinator.trajectory_goal_callback" in source
    assert "cancel_callback=self.motion_coordinator.cancel_callback" in source
    assert '"recover_motion"' in source
    assert "self._recover_event_channel()" in source


def test_node_source_passes_the_velocity_start_trace_parameter_to_the_session():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert 'declare_parameter("velocity_start_trace", False)' in source
    assert "start_trace=self.velocity_start_trace" in source


def test_node_source_wires_the_passthrough_reanchor_hook_and_settle_parameters():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert 'declare_parameter("passthrough_reanchor_mode", "canfd_current")' in source
    assert 'declare_parameter("velocity_init_settle_ms", 0.0)' in source
    assert "reanchor_mode=self.passthrough_reanchor_mode" in source
    assert "init_settle_ms=self.velocity_init_settle_ms" in source
    assert "before_motion=lambda: self.velocity_session.prepare_for_ordinary_motion()" in source


def test_node_source_registers_cartesian_velocity_action_and_command_topic():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert "from realman_msgs.action import CartesianPose, CartesianVelocity" in source
    assert "from geometry_msgs.msg import PoseStamped, TwistStamped" in source
    assert '"cartesian_velocity"' in source
    assert "execute_callback=self.velocity_session.execute" in source
    assert "goal_callback=self.velocity_session.goal_callback" in source
    assert "cancel_callback=self.velocity_session.cancel_callback" in source
    assert "handle_accepted_callback=self.velocity_session.accepted_callback" in source
    assert '"cartesian_velocity/command"' in source
    assert "self.velocity_session.accept_command" in source


def test_node_source_registers_cartesian_velocity_state_topic_and_estimator():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert "CartesianVelocityState" in source
    assert "PoseVelocityEstimator" in source
    assert '"cartesian_velocity/state"' in source
    assert "measured_valid" in source


def test_node_source_registers_cartesian_pose_action_and_command_topic():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert "from realman_msgs.action import CartesianPose" in source
    assert '"cartesian_pose"' in source
    assert "execute_callback=self.pose_session.execute" in source
    assert "goal_callback=self.pose_session.goal_callback" in source
    assert '"cartesian_pose/command"' in source
    assert "self.pose_session.accept_command" in source


def test_velocity_command_uses_dedicated_serial_qos_and_freshness_boundary():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert "MutuallyExclusiveCallbackGroup" in source
    assert "self.velocity_command_callback_group" in source
    assert "QoSProfile" in source
    assert "QoSHistoryPolicy.KEEP_LAST" in source
    assert "QoSDurabilityPolicy.VOLATILE" in source
    assert "No lifespan" in source
    assert "header.stamp" in source or "stamp" in source


@requires_ros_action_runtime
def test_coordinate_state_replays_latest_sample_to_late_transient_subscriber():
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.node import Node
    from rclpy.qos import QoSDurabilityPolicy, QoSProfile, QoSReliabilityPolicy
    from std_msgs.msg import String

    rclpy.init()
    driver = None
    peer = None
    executor = SingleThreadedExecutor()
    received = []
    try:
        driver = RealManDriverNode(
            namespace="l",
            parameter_overrides=[
                rclpy.parameter.Parameter("robot_ip", value="127.0.0.1"),
                rclpy.parameter.Parameter("mock_mode", value=True),
                rclpy.parameter.Parameter("auto_connect", value=False),
            ],
        )
        driver._publish_coordinate_state()
        peer = Node("late_coordinate_state_subscriber")
        peer.create_subscription(
            String,
            "/l/coordinates/state",
            received.append,
            QoSProfile(
                depth=1,
                reliability=QoSReliabilityPolicy.RELIABLE,
                durability=QoSDurabilityPolicy.TRANSIENT_LOCAL,
            ),
        )
        executor.add_node(driver)
        executor.add_node(peer)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not received:
            executor.spin_once(timeout_sec=0.02)

        assert received
        payload = json.loads(received[-1].data)
        assert payload["arm"] == "l"
        assert payload["type"] == "coordinate_state"
    finally:
        for node in (peer, driver):
            if node is not None:
                executor.remove_node(node)
                node.destroy_node()
        executor.shutdown()
        if rclpy.ok():
            rclpy.shutdown()


@requires_ros_action_runtime
def test_coordinate_state_is_republished_for_late_volatile_subscriber():
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.node import Node
    from rclpy.qos import QoSDurabilityPolicy, QoSProfile, QoSReliabilityPolicy
    from std_msgs.msg import String

    rclpy.init()
    driver = None
    peer = None
    executor = SingleThreadedExecutor()
    received = []
    try:
        driver = RealManDriverNode(
            namespace="l",
            parameter_overrides=[
                rclpy.parameter.Parameter("robot_ip", value="127.0.0.1"),
                rclpy.parameter.Parameter("mock_mode", value=True),
                rclpy.parameter.Parameter("auto_connect", value=False),
                rclpy.parameter.Parameter(
                    "coordinate_state_publish_rate", value=20.0
                ),
            ],
        )
        driver._publish_coordinate_state()
        peer = Node("late_volatile_coordinate_state_subscriber")
        peer.create_subscription(
            String,
            "/l/coordinates/state",
            received.append,
            QoSProfile(
                depth=1,
                reliability=QoSReliabilityPolicy.RELIABLE,
                durability=QoSDurabilityPolicy.VOLATILE,
            ),
        )
        executor.add_node(driver)
        executor.add_node(peer)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not received:
            executor.spin_once(timeout_sec=0.02)

        assert received
        payload = json.loads(received[-1].data)
        assert payload["arm"] == "l"
        assert payload["type"] == "coordinate_state"
    finally:
        for node in (peer, driver):
            if node is not None:
                executor.remove_node(node)
                node.destroy_node()
        executor.shutdown()
        if rclpy.ok():
            rclpy.shutdown()


@requires_ros_action_runtime
def test_coordinate_state_republish_preserves_latest_verification_result():
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.node import Node
    from rclpy.qos import QoSDurabilityPolicy, QoSProfile, QoSReliabilityPolicy
    from std_msgs.msg import String

    rclpy.init()
    driver = None
    peer = None
    executor = SingleThreadedExecutor()
    received = []
    try:
        driver = RealManDriverNode(
            namespace="l",
            parameter_overrides=[
                rclpy.parameter.Parameter("robot_ip", value="127.0.0.1"),
                rclpy.parameter.Parameter("mock_mode", value=True),
                rclpy.parameter.Parameter("auto_connect", value=False),
                rclpy.parameter.Parameter(
                    "coordinate_state_publish_rate", value=20.0
                ),
            ],
        )
        driver._publish_coordinate_state(
            CoordinateOperationResult(
                success=True,
                matched=False,
                tool_matched=True,
                work_matched=False,
                api2_status=0,
                active_name="",
                expected_tool="tcpgrip",
                current_tool="tcpgrip",
                expected_work="cell",
                current_work="unexpected_work",
                message="controller work frame does not match the desired profile",
            )
        )
        peer = Node("coordinate_state_result_republish_subscriber")
        peer.create_subscription(
            String,
            "/l/coordinates/state",
            received.append,
            QoSProfile(
                depth=1,
                reliability=QoSReliabilityPolicy.RELIABLE,
                durability=QoSDurabilityPolicy.VOLATILE,
            ),
        )
        executor.add_node(driver)
        executor.add_node(peer)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not received:
            executor.spin_once(timeout_sec=0.02)

        assert received
        payload = json.loads(received[-1].data)
        assert payload["current_work"] == "unexpected_work"
        assert payload["expected_work"] == "cell"
        assert payload["work_matched"] is False
        assert payload["message"] == (
            "controller work frame does not match the desired profile"
        )
    finally:
        for node in (peer, driver):
            if node is not None:
                executor.remove_node(node)
                node.destroy_node()
        executor.shutdown()
        if rclpy.ok():
            rclpy.shutdown()


@requires_ros_action_runtime
def test_coordinate_state_publish_rate_must_be_positive():
    rclpy.init()
    try:
        with pytest.raises(
            ValueError, match="coordinate_state_publish_rate must be positive"
        ):
            RealManDriverNode(
                namespace="l",
                parameter_overrides=[
                    rclpy.parameter.Parameter("robot_ip", value="127.0.0.1"),
                    rclpy.parameter.Parameter("mock_mode", value=True),
                    rclpy.parameter.Parameter("auto_connect", value=False),
                    rclpy.parameter.Parameter(
                        "coordinate_state_publish_rate", value=0.0
                    ),
                ],
            )
    finally:
        if rclpy.ok():
            rclpy.shutdown()


@requires_ros_action_runtime
def test_mock_node_velocity_command_has_depth_one_volatile_watchdog_qos():
    from rclpy.callback_groups import MutuallyExclusiveCallbackGroup
    from rclpy.qos import QoSDurabilityPolicy

    rclpy.init()
    node = None
    try:
        node = RealManDriverNode(
            namespace="l",
            parameter_overrides=[
                rclpy.parameter.Parameter("robot_ip", value="127.0.0.1"),
                rclpy.parameter.Parameter("mock_mode", value=True),
                rclpy.parameter.Parameter("auto_connect", value=False),
            ],
        )
        subscription = node.cartesian_velocity_command_subscription
        qos = subscription.qos_profile

        assert isinstance(node.velocity_command_callback_group, MutuallyExclusiveCallbackGroup)
        assert node.velocity_command_callback_group is not node.motion_callback_group
        assert qos.depth == 1
        assert qos.durability == QoSDurabilityPolicy.VOLATILE
        assert qos.lifespan.nanoseconds == 0  # wall-clock lifespan removed (drift-safe)
    finally:
        _destroy_ros_nodes_and_shutdown(node)


def test_node_uses_namespaced_base_link_for_base_velocity_commands():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert 'ReferenceType.BASE: ("base", f"{self.arm_id}/base_link")' in source


def test_node_shutdown_stops_velocity_before_disconnect():
    source = NODE_PATH.read_text(encoding="utf-8")
    destroy_source = source[source.index("    def destroy_node"):]
    assert destroy_source.index("self.velocity_session.shutdown()") < destroy_source.index(
        "self.adapter.disconnect()"
    )


def test_disconnect_stops_velocity_then_motion_before_adapter_disconnect():
    tree = ast.parse(NODE_PATH.read_text(encoding="utf-8"))
    disconnect = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_disconnect"
    )
    calls = [
        ast.unparse(node.func)
        for node in ast.walk(disconnect)
        if isinstance(node, ast.Call)
    ]

    assert calls.index("self.velocity_session.shutdown") < calls.index(
        "self.motion_coordinator.shutdown"
    ) < calls.index("self.adapter.disconnect")
    source = ast.unparse(disconnect)
    assert "velocity_shutdown_status" in source
    assert "motion_shutdown_status" in source
    assert "velocity_shutdown_status == 0" in source
    assert "motion_shutdown_status == 0" in source
    assert "code == 0" in source


def test_node_source_stops_coordinator_before_adapter_disconnect():
    tree = ast.parse(NODE_PATH.read_text(encoding="utf-8"))
    destroy = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "destroy_node"
    )
    calls = [
        ast.unparse(node.func)
        for node in ast.walk(destroy)
        if isinstance(node, ast.Call)
    ]

    assert calls.index("self.motion_coordinator.shutdown") < calls.index(
        "self.adapter.disconnect"
    )


def test_node_destroys_the_sdk_only_in_destroy_node_after_disconnect():
    tree = ast.parse(NODE_PATH.read_text(encoding="utf-8"))
    shutdown_owners = []
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef):
            continue
        lines = {}
        for node in ast.walk(function):
            if isinstance(node, ast.Call):
                lines.setdefault(ast.unparse(node.func), node.lineno)
        if "self.adapter.shutdown" in lines:
            shutdown_owners.append(function.name)
            assert lines["self.adapter.disconnect"] < lines["self.adapter.shutdown"]
    # Every other path only releases the handle, so the arm can reconnect.
    assert shutdown_owners == ["destroy_node"]
    assert not any(
        isinstance(node, ast.Attribute) and node.attr == "rm_destroy"
        for node in ast.walk(tree)
    )


def test_node_source_clears_lockouts_only_after_successful_disconnect():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert (
        "if code == 0:\n"
        "            velocity_clear_ok = (\n"
        "                self.velocity_session.clear_lockout_after_disconnect()\n"
        "            )\n"
        "            self.motion_coordinator.clear_lockout_after_disconnect()"
    ) in source
    assert (
        "if self.adapter.disconnect() == 0:\n"
        "            velocity_clear_ok = (\n"
        "                self.velocity_session.clear_lockout_after_disconnect()\n"
        "            )\n"
        "            self.motion_coordinator.clear_lockout_after_disconnect()"
    ) in source


def test_disconnect_service_exposes_all_shutdown_failures_when_sdk_disconnect_succeeds():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert "velocity_shutdown_status = self.velocity_session.shutdown()" in source
    assert "motion_shutdown_status = self.motion_coordinator.shutdown()" in source
    assert (
        "response.success = (\n"
        "            velocity_shutdown_status == 0\n"
        "            and motion_shutdown_status == 0\n"
        "            and code == 0\n"
        "            and velocity_clear_ok\n"
        "        )"
    ) in source
    assert "velocity shutdown failed" in source
    assert "motion shutdown failed" in source
    assert "velocity lockout cleanup failed" in source


@requires_ros_action_runtime
def test_disconnect_succeeds_when_velocity_historical_error_is_safely_inactive():
    errors = []
    velocity = SimpleNamespace(
        result=SimpleNamespace(api2_status=23),
        shutdown=lambda: 0,
        clear_lockout_after_disconnect=lambda: True,
    )
    motion = SimpleNamespace(
        shutdown=lambda: 0,
        clear_lockout_after_disconnect=lambda: None,
    )
    adapter = SimpleNamespace(disconnect=lambda: 0)
    node = SimpleNamespace(
        velocity_session=velocity,
        motion_coordinator=motion,
        adapter=adapter,
        get_logger=lambda: SimpleNamespace(error=errors.append),
    )
    response = SimpleNamespace(success=False, message="")

    result = RealManDriverNode._disconnect(node, None, response)

    assert result.success is True
    assert result.message == "disconnected"
    assert errors == []


def test_destroy_node_logs_velocity_lockout_cleanup_failure():
    tree = ast.parse(NODE_PATH.read_text(encoding="utf-8"))
    destroy = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "destroy_node"
    )
    source = ast.unparse(destroy)

    assert "velocity_clear_ok = self.velocity_session.clear_lockout_after_disconnect()" in source
    assert "if not velocity_clear_ok:" in source
    assert "self.get_logger().error" in source
    assert "velocity lockout cleanup failed" in source


def test_connect_reconciles_physical_lockout_with_read_only_trajectory_state():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert "was_connected = self.adapter.connected" in source
    assert "connection_reset=event_recovery or not was_connected" in source
    assert "recover_event_channel=lambda: self._recover_event_channel()" in source
    assert "self.motion_coordinator.event_channel_recovery_required" in source
    assert "self.adapter.disconnect()" in source
    publish_state = source[source.index("    def _publish_state"):]
    assert "self._maybe_reconnect()" in publish_state


@requires_ros_action_runtime
def test_publish_state_retries_quarantined_event_channel_without_direct_connect():
    recovery_calls = []
    connect_calls = []
    published = []
    state = RobotState((), False, "RM65-B", -1)
    node = SimpleNamespace(
        adapter=SimpleNamespace(
            connected=True,
            get_state=lambda: state,
        ),
        motion_coordinator=SimpleNamespace(event_channel_recovery_required=True),
        auto_connect=True,
        reconnect_interval=5.0,
        _last_connect_attempt=0.0,
        _last_event_recovery_attempt=0.0,
        _recover_event_channel=lambda: recovery_calls.append(True) or False,
        _connect_to_robot=lambda: connect_calls.append(True),
        connected_publisher=SimpleNamespace(publish=published.append),
        _report_state_error=lambda _state: None,
    )
    node.get_clock = lambda: SimpleNamespace(
        now=lambda: SimpleNamespace(nanoseconds=1),
    )
    node._maybe_reconnect = lambda: RealManDriverNode._maybe_reconnect(node)

    RealManDriverNode._publish_state(node)

    assert recovery_calls == [True]
    assert connect_calls == []
    assert published and published[0].data is False


@requires_ros_action_runtime
def test_event_channel_recovery_serializes_disconnect_delay_and_reconnect():
    events = []
    coordinator = SimpleNamespace(event_channel_recovery_required=True)

    class Adapter:
        connected = True

        def disconnect(self):
            events.append("disconnect")
            self.connected = False
            return 0

    def connect(*, event_recovery=False):
        assert event_recovery is True
        events.append("connect")
        coordinator.event_channel_recovery_required = False
        return 0

    class Ownership:
        busy = False

        def acquire(self, arm):
            assert arm == "l"
            if self.busy:
                return False
            self.busy = True
            events.append("ownership_acquire")
            return True

        def release(self, arm):
            assert arm == "l"
            self.busy = False
            events.append("ownership_release")

    node = SimpleNamespace(
        arm_id="l",
        arm_ownership=Ownership(),
        motion_coordinator=coordinator,
        adapter=Adapter(),
        _event_recovery_lock=__import__("threading").Lock(),
        _last_event_recovery_attempt=0.0,
        _event_recovery_delay_sec=0.0,
        _event_recovery_retry_interval_sec=0.0,
        _connect_to_robot=connect,
        get_logger=lambda: SimpleNamespace(
            warn=lambda _message: None,
            error=lambda _message: None,
        ),
    )

    assert RealManDriverNode._recover_event_channel(node) is True
    assert events == [
        "ownership_acquire",
        "connect",
        "ownership_release",
    ]


@requires_ros_action_runtime
def test_event_channel_recovery_connect_clears_quarantine_on_live_handle(monkeypatch):
    # Recovery replaces the SDK handle in place, so the adapter still reports
    # connected before the reconnect. The fresh callback channel must still be
    # reconciled as a connection reset, or the quarantine is never cleared and
    # every later motion goal is rejected.
    reconcile_calls = []

    class Adapter:
        connected = True
        last_error_message = ""

        def reconnect(self):
            return 0

        def stop(self):
            return 0

        def register_event_callback(self, _callback):
            return 0

    def reconcile_after_connect(**kwargs):
        reconcile_calls.append(kwargs)
        return True

    monkeypatch.setattr(
        "realman_robot_driver.realman_driver_node.time.sleep", lambda _seconds: None
    )
    node = SimpleNamespace(
        adapter=Adapter(),
        motion_coordinator=SimpleNamespace(
            handle_event=lambda _event: None,
            reconcile_after_connect=reconcile_after_connect,
        ),
        _last_connect_attempt=0.0,
        get_logger=lambda: SimpleNamespace(
            info=lambda _message: None,
            warn=lambda _message: None,
            error=lambda _message: None,
        ),
    )

    assert RealManDriverNode._connect_to_robot(node, event_recovery=True) == 0
    assert reconcile_calls == [
        {"connection_reset": True, "recovery_owns_arm": True}
    ]


@requires_ros_action_runtime
def test_event_channel_recovery_refuses_busy_arm_before_disconnect():
    events = []
    coordinator = SimpleNamespace(event_channel_recovery_required=True)
    ownership = SimpleNamespace(
        acquire=lambda arm: False,
        release=lambda arm: events.append(("release", arm)),
    )
    node = SimpleNamespace(
        arm_id="m",
        arm_ownership=ownership,
        motion_coordinator=coordinator,
        adapter=SimpleNamespace(
            connected=True,
            disconnect=lambda: events.append("disconnect"),
        ),
        _event_recovery_lock=__import__("threading").Lock(),
        _last_event_recovery_attempt=0.0,
        _event_recovery_delay_sec=0.0,
        _event_recovery_retry_interval_sec=0.0,
        get_logger=lambda: SimpleNamespace(
            warn=lambda message: events.append(message),
            error=lambda message: events.append(message),
        ),
    )

    assert RealManDriverNode._recover_event_channel(node) is False
    assert "disconnect" not in events
    assert ("release", "m") not in events


def _lost_link_reconnect_node(events, *, stop_status=0, ever_connected=True):
    """A node whose adapter lost its link while a velocity session ran."""

    class Adapter:
        connected = False
        last_error_message = ""

        def connect(self):
            events.append("connect")
            self.connected = True
            return 0

        def register_event_callback(self, _callback):
            events.append("register")
            return 0

        def stop(self):
            events.append("stop")
            return stop_status

        def disconnect(self):
            events.append("disconnect")
            self.connected = False
            return 0

    def clearer(name, result=True):
        def clear():
            events.append(f"clear_{name}")
            return result

        return clear

    def reconcile_after_connect(**kwargs):
        events.append(("reconcile", kwargs))
        return True

    node = SimpleNamespace(
        arm_id="l",
        adapter=Adapter(),
        arm_ownership=object(),
        coordinate_manager=object(),
        velocity_session=SimpleNamespace(
            clear_lockout_after_disconnect=clearer("velocity")
        ),
        pose_session=SimpleNamespace(clear_lockout_after_disconnect=clearer("pose")),
        motion_coordinator=SimpleNamespace(
            handle_event=lambda _event: None,
            reconcile_after_connect=reconcile_after_connect,
            clear_lockout_after_disconnect=clearer("motion", None),
        ),
        _ever_connected=ever_connected,
        _last_connect_attempt=0.0,
        _update_active_references=lambda _verification: None,
        _publish_coordinate_state=lambda _verification: events.append("published"),
        get_logger=lambda: SimpleNamespace(
            info=lambda message: events.append(("info", message)),
            warn=lambda message: events.append(("warn", message)),
            error=lambda message: events.append(("error", message)),
        ),
    )
    node._release_lockouts_after_lost_link = lambda: (
        RealManDriverNode._release_lockouts_after_lost_link(node)
    )
    return node


@requires_ros_action_runtime
def test_reconnect_after_lost_link_stops_then_releases_stale_session_lockouts(
    monkeypatch,
):
    # SJDrealman 2026-11-13: one joint-read timeout (-2) dropped the link while a
    # Pika velocity session ran. Its zero/slow-stop failed on the dead handle, so
    # it kept ownership in lockout; the reconnect then refused coordinate startup
    # ("arm l is busy") and every later goal until the container restarted.
    events = []
    node = _lost_link_reconnect_node(events)
    monkeypatch.setattr(
        "realman_robot_driver.realman_driver_node.run_startup_coordinate_policy",
        lambda *args, **kwargs: (
            events.append("coordinate_startup")
            or SimpleNamespace(api2_status=0, matched=True, message="")
        ),
    )

    assert RealManDriverNode._connect_to_robot(node) == 0
    names = [event if isinstance(event, str) else event[0] for event in events]
    assert names.index("connect") < names.index("stop")
    assert names.index("stop") < names.index("clear_velocity")
    assert {"clear_velocity", "clear_pose", "clear_motion"} <= set(names)
    assert names.index("clear_motion") < names.index("reconcile")
    assert names.index("reconcile") < names.index("coordinate_startup")
    assert "disconnect" not in names


@requires_ros_action_runtime
def test_reconnect_keeps_lockouts_and_retries_when_fresh_stop_fails(monkeypatch):
    events = []
    node = _lost_link_reconnect_node(events, stop_status=-2)
    monkeypatch.setattr(
        "realman_robot_driver.realman_driver_node.run_startup_coordinate_policy",
        lambda *args, **kwargs: pytest.fail("coordinates must wait for a clean stop"),
    )

    assert RealManDriverNode._connect_to_robot(node) == -2
    names = [event if isinstance(event, str) else event[0] for event in events]
    assert not {"clear_velocity", "clear_pose", "clear_motion"} & set(names)
    # Leaving the adapter connected would stop the reconnect timer for good.
    assert "disconnect" in names
    assert node.adapter.connected is False


@requires_ros_action_runtime
def test_first_connect_does_not_issue_a_stop(monkeypatch):
    events = []
    node = _lost_link_reconnect_node(events, ever_connected=False)
    monkeypatch.setattr(
        "realman_robot_driver.realman_driver_node.run_startup_coordinate_policy",
        lambda *args, **kwargs: SimpleNamespace(api2_status=0, matched=True, message=""),
    )

    assert RealManDriverNode._connect_to_robot(node) == 0
    assert "stop" not in events
    assert node._ever_connected is True


@requires_ros_action_runtime
def test_coordinate_startup_failure_disconnects_so_the_timer_retries(monkeypatch):
    events = []
    node = _lost_link_reconnect_node(events, ever_connected=False)
    monkeypatch.setattr(
        "realman_robot_driver.realman_driver_node.run_startup_coordinate_policy",
        lambda *args, **kwargs: SimpleNamespace(
            api2_status=-1,
            matched=False,
            message="arm l is busy; coordinate operation refused",
        ),
    )

    assert RealManDriverNode._connect_to_robot(node) == -1
    assert node.adapter.connected is False


def test_connect_returns_coordinate_api_failure_instead_of_ready_status():
    tree = ast.parse(NODE_PATH.read_text(encoding="utf-8"))
    connect = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_connect_to_robot"
    )
    returns = [
        ast.unparse(node.value)
        for node in ast.walk(connect)
        if isinstance(node, ast.Return) and node.value is not None
    ]

    assert "verification.api2_status" in returns


def test_recovery_connect_reconciles_coordinates_while_holding_recovery_ownership():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert "ownership_already_acquired=event_recovery" in source


def test_mock_coordinate_profile_is_configured_before_auto_connect():
    source = NODE_PATH.read_text(encoding="utf-8")

    configure_index = source.index(
        "self.adapter.configure_mock_coordinate_profile(profile)"
    )
    auto_connect_index = source.index("if self.auto_connect:")

    assert configure_index < auto_connect_index


def test_stop_service_delegates_fast_stop_to_coordinator():
    tree = ast.parse(NODE_PATH.read_text(encoding="utf-8"))
    stop = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_stop"
    )
    calls = [ast.unparse(node.func) for node in ast.walk(stop) if isinstance(node, ast.Call)]

    assert "self.velocity_session.fast_stop_if_owned" in calls
    assert "self.motion_coordinator.fast_stop" in calls
    assert "self.adapter.stop" not in calls


def test_node_source_passes_motion_completion_and_stop_safety_limits():
    source = NODE_PATH.read_text(encoding="utf-8")

    assert "stop_timeout_sec=self.motion_settings.stop_timeout_sec" in source
    assert (
        "joint_goal_tolerance_deg=self.motion_settings.joint_goal_tolerance_deg"
        in source
    )


@requires_ros_action_runtime
def test_mock_node_constructs_and_exposes_services():
    rclpy.init()
    node = None
    try:
        node = RealManDriverNode(
            namespace="l",
            parameter_overrides=[
                rclpy.parameter.Parameter("robot_ip", value="127.0.0.1"),
                rclpy.parameter.Parameter("mock_mode", value=True),
                rclpy.parameter.Parameter("auto_connect", value=False),
            ]
        )
        service_names = {service.srv_name for service in node.services}

        assert node.get_name() == "realman_driver"
        assert {
            "connect",
            "disconnect",
            "stop",
            "recover_motion",
            "status",
            "coordinates/verify",
            "coordinates/apply",
            "coordinates/select_tool",
            "coordinates/select_work",
            "coordinates/flange_pose",
            "coordinates/reload_tool",
            "forward_kinematics",
            "get_current_pose",
            "solve_ik",
        } <= service_names
        assert node.adapter.arm_id == "l"
        assert isinstance(node.motion_callback_group, ReentrantCallbackGroup)
        actions = get_action_names_and_types(node)
        assert ("/l/execute_motion", ["realman_msgs/action/ExecuteMotion"]) in actions
        assert (
            "/l/execute_trajectory",
            ["realman_msgs/action/ExecuteTrajectory"],
        ) in actions
        assert (
            "/l/cartesian_velocity",
            ["realman_msgs/action/CartesianVelocity"],
        ) in actions
        assert (
            "/l/cartesian_pose",
            ["realman_msgs/action/CartesianPose"],
        ) in actions
    finally:
        _destroy_ros_nodes_and_shutdown(node)


@requires_ros_action_runtime
def test_coordinate_callbacks_fill_generated_service_responses():
    rclpy.init()
    node = None
    try:
        node = RealManDriverNode(
            namespace="l",
            parameter_overrides=[
                rclpy.parameter.Parameter("robot_ip", value="127.0.0.1"),
                rclpy.parameter.Parameter("mock_mode", value=True),
                rclpy.parameter.Parameter("auto_connect", value=False),
            ],
        )
        adapter = FakeCoordinateAdapter()
        adapter.work = "cell"
        node.adapter = adapter

        verify = node._verify_coordinates(
            VerifyCoordinates.Request(), VerifyCoordinates.Response()
        )
        select_request = SelectFrame.Request()
        select_request.name = "tcpgrip"
        selected = node._select_tool_frame(select_request, SelectFrame.Response())

        assert verify.success is True
        assert verify.matched is False
        assert verify.api2_status == 0
        assert selected.success is True
        assert selected.api2_status == 0
        assert selected.active_name == "tcpgrip"
        assert selected.message

        adapter.calls.clear()
        assert node.arm_ownership.acquire("l") is True
        busy = node._apply_coordinates(
            VerifyCoordinates.Request(), VerifyCoordinates.Response()
        )
        node.arm_ownership.release("l")

        assert busy.success is False
        assert busy.matched is False
        assert busy.api2_status != 0
        assert "busy" in busy.message
        assert adapter.calls == []
    finally:
        _destroy_ros_nodes_and_shutdown(node)

@requires_ros_action_runtime
def test_vendor_degrees_are_published_as_ros_radians():
    rclpy.init()
    node = None
    listener = None
    try:
        node = RealManDriverNode(
            namespace="l",
            parameter_overrides=[
                rclpy.parameter.Parameter("robot_ip", value="192.0.2.123"),
                rclpy.parameter.Parameter("mock_mode", value=True),
                rclpy.parameter.Parameter("auto_connect", value=False),
            ]
        )
        listener = rclpy.create_node("joint_state_test_listener")
        received = []
        listener.create_subscription(
            JointState,
            "/l/joint_states",
            received.append,
            10,
        )
        node.adapter.get_state = lambda: RobotState(
            (0.0, 90.0, -90.0, 180.0, 45.0, -45.0),
            True,
            "RM65-B",
            0,
        )

        node._publish_state()
        for _ in range(10):
            rclpy.spin_once(listener, timeout_sec=0.1)
            if received:
                break

        assert received
        assert received[0].name == [f"joint_{index}" for index in range(1, 7)]
        assert received[0].position == pytest.approx(
            [0.0, math.pi / 2, -math.pi / 2, math.pi, math.pi / 4, -math.pi / 4]
        )
    finally:
        _destroy_ros_nodes_and_shutdown(listener, node)

@requires_ros_action_runtime
@pytest.mark.parametrize("enabled", [True, False])
def test_joint_currents_are_published_next_to_joint_states_unless_disabled(enabled):
    rclpy.init()
    node = None
    listener = None
    try:
        node = RealManDriverNode(
            namespace="l",
            parameter_overrides=[
                rclpy.parameter.Parameter("robot_ip", value="192.0.2.123"),
                rclpy.parameter.Parameter("mock_mode", value=True),
                rclpy.parameter.Parameter("auto_connect", value=False),
                rclpy.parameter.Parameter("publish_joint_currents", value=enabled),
            ]
        )
        listener = rclpy.create_node("joint_current_test_listener")
        received = []
        listener.create_subscription(JointState, "/l/joint_currents", received.append, 10)
        node.adapter.get_state = lambda: RobotState((0.0,) * 6, True, "RM65-B", 0)
        node.adapter.joint_currents = lambda: (812.0, -2440.0, 1503.0, 95.0, -310.0, 12.0)

        for _ in range(10):
            node._publish_state()
            rclpy.spin_once(listener, timeout_sec=0.1)
            if received:
                break

        if enabled:
            assert received
            assert received[0].name == [f"joint_{index}" for index in range(1, 7)]
            assert list(received[0].effort) == [812.0, -2440.0, 1503.0, 95.0, -310.0, 12.0]
            assert list(received[0].position) == []
        else:
            assert received == []
    finally:
        _destroy_ros_nodes_and_shutdown(listener, node)


@requires_ros_action_runtime
def test_unreadable_joint_currents_do_not_stop_joint_states():
    rclpy.init()
    node = None
    listener = None
    try:
        node = RealManDriverNode(
            namespace="l",
            parameter_overrides=[
                rclpy.parameter.Parameter("robot_ip", value="192.0.2.123"),
                rclpy.parameter.Parameter("mock_mode", value=True),
                rclpy.parameter.Parameter("auto_connect", value=False),
            ]
        )
        listener = rclpy.create_node("joint_current_failure_listener")
        states = []
        currents = []
        listener.create_subscription(JointState, "/l/joint_states", states.append, 10)
        listener.create_subscription(JointState, "/l/joint_currents", currents.append, 10)
        node.adapter.get_state = lambda: RobotState((0.0,) * 6, True, "RM65-B", 0)

        def unreadable():
            raise RuntimeError("vendor exception")

        node.adapter.joint_currents = unreadable
        for _ in range(10):
            node._publish_state()
            rclpy.spin_once(listener, timeout_sec=0.1)
            if states:
                break

        assert states
        assert currents == []
    finally:
        _destroy_ros_nodes_and_shutdown(listener, node)


@requires_ros_action_runtime
def test_auto_connect_mock_mode_publishes_zero_state():
    rclpy.init()
    node = None
    listener = None
    try:
        node = RealManDriverNode(
            namespace="l",
            parameter_overrides=[
                rclpy.parameter.Parameter("robot_ip", value="192.0.2.123"),
                rclpy.parameter.Parameter("mock_mode", value=True),
                rclpy.parameter.Parameter("auto_connect", value=True),
            ]
        )
        listener = rclpy.create_node("mock_joint_state_test_listener")
        received = []
        listener.create_subscription(
            JointState,
            "/l/joint_states",
            received.append,
            10,
        )

        node._publish_state()
        for _ in range(10):
            rclpy.spin_once(listener, timeout_sec=0.1)
            if received:
                break

        assert node.adapter.connected
        assert node.adapter._event_callback == node.motion_coordinator.handle_event
        assert received
        assert received[0].position == pytest.approx([0.0] * 6)
    finally:
        _destroy_ros_nodes_and_shutdown(listener, node)


@requires_ros_action_runtime
def test_node_fails_closed_for_unknown_namespace_and_nontriple_thread_mode():
    rclpy.init()
    nodes = []
    try:
        with pytest.raises(ValueError, match="namespace"):
            nodes.append(
                RealManDriverNode(
                    namespace="unknown",
                    parameter_overrides=[
                        rclpy.parameter.Parameter("robot_ip", value="192.0.2.123"),
                        rclpy.parameter.Parameter("mock_mode", value=True),
                        rclpy.parameter.Parameter("auto_connect", value=False),
                    ],
                )
            )
        with pytest.raises(ValueError, match="RM_TRIPLE_MODE_E"):
            nodes.append(
                RealManDriverNode(
                    namespace="l",
                    parameter_overrides=[
                        rclpy.parameter.Parameter("robot_ip", value="192.0.2.123"),
                        rclpy.parameter.Parameter("thread_mode", value="RM_DUAL_MODE_E"),
                        rclpy.parameter.Parameter("mock_mode", value=True),
                        rclpy.parameter.Parameter("auto_connect", value=False),
                    ],
                )
            )
    finally:
        _destroy_ros_nodes_and_shutdown(*nodes)


@requires_ros_action_runtime
def test_controller_info_service_returns_adapter_getters_as_json():
    info = {"rm_get_arm_software_info": {"status": 0, "value": {"plan_version": "4.3.8"}}}
    node = SimpleNamespace(
        arm_id="r",
        robot_ip="192.0.2.124",
        adapter=SimpleNamespace(connected=True, controller_info=lambda: info),
        get_logger=lambda: SimpleNamespace(error=lambda message: None),
    )
    response = SimpleNamespace(success=False, message="")

    result = RealManDriverNode._controller_info(node, SimpleNamespace(), response)

    assert result.success is True
    payload = json.loads(result.message)
    assert payload == {"arm": "r", "robot_ip": "192.0.2.124", "info": info}


@requires_ros_action_runtime
def test_controller_info_service_reports_adapter_errors_without_raising():
    def boom():
        raise RuntimeError("sdk exploded")

    messages = []
    node = SimpleNamespace(
        arm_id="r",
        robot_ip="192.0.2.124",
        adapter=SimpleNamespace(connected=True, controller_info=boom),
        get_logger=lambda: SimpleNamespace(error=messages.append),
    )
    response = SimpleNamespace(success=True, message="")

    result = RealManDriverNode._controller_info(node, SimpleNamespace(), response)

    assert result.success is False
    assert json.loads(result.message)["error"] == "sdk exploded"
    assert messages


@requires_ros_action_runtime
def test_timed_solve_ik_warns_only_about_slow_calls():
    warnings = []
    answer = SimpleNamespace(success=True, api2_status=0)
    node = SimpleNamespace(
        SLOW_SOLVE_IK_SEC=RealManDriverNode.SLOW_SOLVE_IK_SEC,
        get_logger=lambda: SimpleNamespace(warning=warnings.append),
        _solve_ik=lambda request, response: answer,
    )

    assert RealManDriverNode._timed_solve_ik(node, None, None) is answer
    assert warnings == []

    def slow(request, response):
        time.sleep(RealManDriverNode.SLOW_SOLVE_IK_SEC + 0.05)
        return answer

    node._solve_ik = slow
    assert RealManDriverNode._timed_solve_ik(node, None, None) is answer
    assert len(warnings) == 1 and warnings[0].startswith("slow solve_ik: ")
