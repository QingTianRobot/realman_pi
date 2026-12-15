# 网页端工具坐标系（TCP）多点标定 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 :8765 新增 `/tool-calib.html`：多点碰尖采样 → 最小二乘求工具 TCP 的 `xyz_m` → 写回 `config/ros/realman_coordinates.yaml` 并让驱动立即生效。

**Architecture:** 驱动新增两个服务：`coordinates/flange_pose` 用控制器回读的当前工具值，把 FK 得到的 TCP 位姿换算回法兰位姿；`coordinates/reload_tool` 重新读 yaml，只替换一个工具，写入控制器并回读校验。web_control 新增三个 ROS 无关的模块：求解器、yaml 按行写入器、会话存储，外加一个 rclpy 无关的服务客户端封装和 6 条 HTTP 路由。前端是一个独立的 Vite 页面。yaml 是唯一配置来源。

**Tech Stack:** Python 3.10（ROS 2 Humble）、numpy、PyYAML、aiohttp、rclpy；TypeScript + Vite；Playwright；VitePress 文档。

**Spec:** `docs/superpowers/specs/2026-12-15-web-tool-tcp-calibration-design.md`

## Global Constraints

- 工作目录：worktree `/Users/miakho/Organizations/realman_pi-tool-calib`，分支 `feat/web-tool-tcp-calibration`（基于 main 0538fc3d）。所有路径相对这个 worktree。
- 只标位置：只改 `robots.<arm>.tools.<tool>.pose.xyz_m`；四元数、负载、质心、`controller_name` 一律不动。
- 默认门槛：`min_samples: 4`、`max_rms_mm: 1.0`、`max_condition: 20`、`max_delta_m: 0.05`。全部满足才允许应用，不提供强制应用。
- 写入 xyz 用 4 位小数；行尾注释 `# tool-calib <YYYY-MM-DD HH:MM> rms <x.xx> mm n=<N>`。
- 备份到 `config/ros/.backups/realman_coordinates.yaml.<YYYYMMDD_HHMMSS>`；`config/ros/.backups/` 不入库。
- 写接口与 `/params.html` 一致：只做 Origin 校验（`WebControlServer._origin_allowed`），没有 token。
- 配置只放在 `config/` 下（`project-config-layout` 约定）。
- 文档是功能的一部分：开发手册新页面 `tool-tcp-calibration`，并加进 `website/tests/site.spec.ts`。
- 纯 Python 测试在 Mac 上跑，需先建一个一次性 venv（Mac 自带 python3 没有 yaml/numpy/aiohttp）：

  ```bash
  python3 -m venv ~/.cache/realman-test-venv && ~/.cache/realman-test-venv/bin/pip install -q pytest pyyaml numpy aiohttp
  ```

  下文 `PY` 指 `~/.cache/realman-test-venv/bin/python`。依赖 rclpy 的测试（驱动节点）在 Docker 的 `realman_driver_test` 里跑（Task 4）。
- 提交信息用 Conventional Commit，结尾加：

  ```text
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  ```

## File Structure

| 文件 | 动作 | 职责 |
| --- | --- | --- |
| `src/driver/realman_msgs/srv/GetFlangePose.srv` | 新建 | 法兰位姿查询接口 |
| `src/driver/realman_msgs/srv/ReloadToolFrame.srv` | 新建 | 单工具重载接口 |
| `src/driver/realman_msgs/CMakeLists.txt` | 改 | 注册两个 srv |
| `src/driver/realman_msgs/test/test_interface_files.py` | 改 | 两个 srv 的字段契约 |
| `src/driver/realman_robot_driver/realman_robot_driver/flange_pose.py` | 新建 | TCP 位姿 + 工具值 → 法兰位姿（纯函数） |
| `src/driver/realman_robot_driver/realman_robot_driver/coordinate_manager.py` | 改 | `reload_tool()` |
| `src/driver/realman_robot_driver/realman_robot_driver/coordinate_services.py` | 改 | `CoordinateOperation.RELOAD_TOOL` |
| `src/driver/realman_robot_driver/realman_robot_driver/realman_driver_node.py` | 改 | 两个服务回调 |
| `src/driver/realman_robot_driver/test/test_flange_pose.py` | 新建 | 换算测试 |
| `src/driver/realman_robot_driver/test/test_coordinate_manager.py` | 改 | reload 测试 |
| `src/driver/realman_robot_driver/test/test_realman_driver_node.py` | 改 | 服务名 |
| `src/driver/realman_web_control/realman_web_control/tool_tcp_solver.py` | 新建 | 最小二乘与质量指标 |
| `src/driver/realman_web_control/realman_web_control/tool_tcp_config.py` | 新建 | 读工具、按行写 xyz、sha、备份 |
| `src/driver/realman_web_control/realman_web_control/tool_tcp_calibration.py` | 新建 | 配置加载 + 每臂会话存储 + 应用编排 |
| `src/driver/realman_web_control/realman_web_control/tool_calibration_ros.py` | 新建 | 两个服务的同步调用封装（不 import rclpy） |
| `src/driver/realman_web_control/realman_web_control/web_server.py` | 改 | 6 条路由 |
| `src/driver/realman_web_control/realman_web_control/web_control_node.py` | 改 | 建 client、建 store、注入 server |
| `src/driver/realman_web_control/package.xml` | 改 | `python3-numpy` |
| `src/driver/realman_web_control/test/test_tool_tcp_solver.py` 等 4 个 | 新建 | 对应模块测试 |
| `config/ros/realman_web_control.yaml` | 改 | `tool_calibration:` 段 |
| `.gitignore` | 改 | `config/ros/.backups/` |
| `src/driver/realman_web_control/web/tool-calib.html`、`web/src/tool_calib.ts`、`web/src/tool_calib.css` | 新建 | 页面 |
| `config/web-control/vite.config.mjs` | 改 | 新入口 |
| `web/src/main.ts`、`web/src/params.ts`、`web/src/calibration.ts` | 改 | 顶栏入口 |
| `src/driver/realman_web_control/realman_web_control/static/**` | 重新生成 | 构建产物（入库） |
| `website/tests/web-control/tool-calib.spec.ts` | 新建 | Playwright |
| `website/docs/development/tool-tcp-calibration.md` 等 | 新建/改 | 文档 |

---

### Task 1: 新增 `GetFlangePose` 与 `ReloadToolFrame` 接口

**Files:**
- Create: `src/driver/realman_msgs/srv/GetFlangePose.srv`
- Create: `src/driver/realman_msgs/srv/ReloadToolFrame.srv`
- Modify: `src/driver/realman_msgs/CMakeLists.txt`（`"srv/SolveCalibration.srv"` 之后）
- Test: `src/driver/realman_msgs/test/test_interface_files.py`

**Interfaces:**
- Produces: `realman_msgs/srv/GetFlangePose`（请求为空；响应 `success, api2_status, current_joint_degrees[6], flange_position_m[3], flange_quaternion_wxyz[4], active_tool, active_tool_xyz_m[3], message`）、`realman_msgs/srv/ReloadToolFrame`（请求 `name`；响应 `success, api2_status, active_name, applied_xyz_m[3], message`）。

- [ ] **Step 1: 写失败测试**

在 `test_interface_files.py` 末尾追加：

```python
def test_tool_calibration_service_contracts_are_exact():
    _assert_interface_contract(
        ROOT / "srv/GetFlangePose.srv",
        [
            [],
            [
                "bool success",
                "int32 api2_status",
                "float64[6] current_joint_degrees",
                "float64[3] flange_position_m",
                "float64[4] flange_quaternion_wxyz",
                "string active_tool",
                "float64[3] active_tool_xyz_m",
                "string message",
            ],
        ],
    )
    _assert_interface_contract(
        ROOT / "srv/ReloadToolFrame.srv",
        [
            ["string name"],
            [
                "bool success",
                "int32 api2_status",
                "string active_name",
                "float64[3] applied_xyz_m",
                "string message",
            ],
        ],
    )
    cmake = (ROOT / "CMakeLists.txt").read_text()
    assert '"srv/GetFlangePose.srv"' in cmake
    assert '"srv/ReloadToolFrame.srv"' in cmake
```

- [ ] **Step 2: 运行，确认失败**

Run: `$PY -m pytest -q src/driver/realman_msgs/test/test_interface_files.py::test_tool_calibration_service_contracts_are_exact`
Expected: FAIL（`FileNotFoundError` … `GetFlangePose.srv`）

- [ ] **Step 3: 新建两个 srv 并注册**

`src/driver/realman_msgs/srv/GetFlangePose.srv`：

```text
# Flange pose of this arm in BASE, from FK of the controller's active tool TCP
# and the active tool frame read back from the controller (not from YAML).
---
bool success
int32 api2_status
float64[6] current_joint_degrees
float64[3] flange_position_m
float64[4] flange_quaternion_wxyz
string active_tool
float64[3] active_tool_xyz_m
string message
```

`src/driver/realman_msgs/srv/ReloadToolFrame.srv`：

```text
# Re-read config/ros/realman_coordinates.yaml and push one configured tool to
# the controller (write, reselect when active, read back). Refused while busy.
string name
---
bool success
int32 api2_status
string active_name
float64[3] applied_xyz_m
string message
```

`CMakeLists.txt`：在 `"srv/SolveCalibration.srv"` 那一行之后加两行：

```cmake
  "srv/GetFlangePose.srv"
  "srv/ReloadToolFrame.srv"
```

- [ ] **Step 4: 运行，确认通过**

Run: `$PY -m pytest -q src/driver/realman_msgs/test/test_interface_files.py`
Expected: 全部 PASS

- [ ] **Step 5: 提交**

```bash
git add src/driver/realman_msgs
git commit -m "feat(msgs): add GetFlangePose and ReloadToolFrame services"
```

---

### Task 2: 法兰位姿换算（驱动侧纯函数）

**Files:**
- Create: `src/driver/realman_robot_driver/realman_robot_driver/flange_pose.py`
- Test: `src/driver/realman_robot_driver/test/test_flange_pose.py`

**Interfaces:**
- Consumes: `pose_math.compose_pose(first, first_q, second, second_q)`、`pose_math.invert_pose(position, quaternion)`、`pose_math.euler_to_quaternion(roll, pitch, yaw)`（均为米与 wxyz）。
- Produces: `flange_from_tcp(base_pose: Sequence[float], tool_xyz_m: Sequence[float], tool_quaternion_wxyz: Sequence[float]) -> tuple[tuple[float, float, float], tuple[float, float, float, float]]`。

- [ ] **Step 1: 写失败测试**

```python
import math

import pytest

from realman_robot_driver.flange_pose import flange_from_tcp
from realman_robot_driver.pose_math import compose_pose, euler_to_quaternion


def test_flange_is_tcp_minus_rotated_tool_offset():
    # TCP points straight down (180 deg about X): the flange sits 0.25 m above it.
    position, quaternion = flange_from_tcp(
        [0.3, 0.0, 0.5, math.pi, 0.0, 0.0], (0.0, 0.0, 0.25), (1.0, 0.0, 0.0, 0.0)
    )
    assert position == pytest.approx((0.3, 0.0, 0.75), abs=1e-9)
    assert abs(quaternion[1]) == pytest.approx(1.0, abs=1e-9)


def test_flange_composed_with_tool_returns_the_tcp():
    tcp = [0.41, -0.12, 0.33, 0.3, -0.7, 1.1]
    tool_xyz = (0.012, -0.004, 0.231)
    tool_q = (0.9659258, 0.0, 0.2588190, 0.0)
    flange_position, flange_q = flange_from_tcp(tcp, tool_xyz, tool_q)
    position, quaternion = compose_pose(flange_position, flange_q, tool_xyz, tool_q)
    expected_q = euler_to_quaternion(*tcp[3:])
    assert position == pytest.approx(tuple(tcp[:3]), abs=1e-9)
    sign = 1.0 if quaternion[0] * expected_q[0] >= 0 else -1.0
    assert tuple(sign * value for value in quaternion) == pytest.approx(expected_q, abs=1e-9)


def test_rejects_short_pose():
    with pytest.raises(ValueError):
        flange_from_tcp([0.0, 0.0, 0.0], (0.0, 0.0, 0.1), (1.0, 0.0, 0.0, 0.0))
```

- [ ] **Step 2: 运行，确认失败**

Run: `PYTHONPATH=src/driver/realman_robot_driver $PY -m pytest -q src/driver/realman_robot_driver/test/test_flange_pose.py`
Expected: FAIL（`ModuleNotFoundError: realman_robot_driver.flange_pose`）

- [ ] **Step 3: 实现**

```python
"""Flange pose from the FK pose of the controller's active tool (ROS- and SDK-neutral).

``rm_algo_forward_kinematics`` returns the TCP of the tool the controller currently
has selected, so the flange is ``T_base_flange = T_base_tcp * T_flange_tool^-1``.
The tool values must be the controller readback, not the YAML profile.
"""

from __future__ import annotations

import math
from typing import Sequence

from .pose_math import compose_pose, euler_to_quaternion, invert_pose


def flange_from_tcp(
    base_pose: Sequence[float],
    tool_xyz_m: Sequence[float],
    tool_quaternion_wxyz: Sequence[float],
) -> tuple[tuple[float, float, float], tuple[float, float, float, float]]:
    """Return the BASE flange pose for a ``[x, y, z, rx, ry, rz]`` TCP pose in m/rad."""
    values = [float(value) for value in base_pose]
    if len(values) != 6 or not all(math.isfinite(value) for value in values):
        raise ValueError("base_pose must contain six finite values")
    tcp_quaternion = euler_to_quaternion(*values[3:6])
    inverse_position, inverse_quaternion = invert_pose(tool_xyz_m, tool_quaternion_wxyz)
    return compose_pose(values[:3], tcp_quaternion, inverse_position, inverse_quaternion)
```

- [ ] **Step 4: 运行，确认通过**

Run: `PYTHONPATH=src/driver/realman_robot_driver $PY -m pytest -q src/driver/realman_robot_driver/test/test_flange_pose.py`
Expected: 3 passed

- [ ] **Step 5: 提交**

```bash
git add src/driver/realman_robot_driver/realman_robot_driver/flange_pose.py src/driver/realman_robot_driver/test/test_flange_pose.py
git commit -m "feat(driver): convert active-tool FK pose back to the flange"
```

---

### Task 3: `CoordinateManager.reload_tool()` 与 `RELOAD_TOOL` 操作

**Files:**
- Modify: `src/driver/realman_robot_driver/realman_robot_driver/coordinate_manager.py`
- Modify: `src/driver/realman_robot_driver/realman_robot_driver/coordinate_services.py`
- Test: `src/driver/realman_robot_driver/test/test_coordinate_manager.py`

**Interfaces:**
- Consumes: 已有的 `CoordinateManager.from_yaml`、`_write_frame(adapter, method_name, value) -> (status, error)`、`_adapter_identity_error(adapter, arm) -> str`、`_run_mutation`、`_release_mutation`、`verify`。
- Produces:
  - `CoordinateManager.reload_tool(adapter, arm: str, name: str, config_path: str | Path, *, verified_result_callback=None, ownership_already_acquired: bool = False) -> CoordinateVerification`。被拒绝（工具未知、文件坏、`controller_name` 被改、臂忙、未配置所有权）时 `status == -1`，运动许可**不变**；SDK 写失败时 `status != 0`，运动被阻止。
  - `CoordinateOperation.RELOAD_TOOL = "reload_tool"`；`run_coordinate_operation(..., config_path: str | Path | None = None)`；RELOAD_TOOL 的 `success = status == 0 and matched`，`active_name = current_tool or ""`。

- [ ] **Step 1: 写失败测试**

在 `test_coordinate_manager.py` 末尾追加（`profile_data`、`FakeAdapter`、`AtomicOwner`、`yaml` 都是这个文件里已有的）：

```python
def _reload_setup(tmp_path: Path):
    path = tmp_path / "coordinates.yaml"
    path.write_text(yaml.safe_dump(profile_data()), encoding="ascii")
    owner = AtomicOwner()
    manager = CoordinateManager.from_yaml(path, acquire_arm=owner.acquire, release_arm=owner.release)
    adapter = FakeAdapter()
    assert manager.apply(adapter, "l").matched
    return path, owner, manager, adapter


def _rewrite(path: Path, **changes: object) -> None:
    data = profile_data()
    tool = data["robots"]["l"]["tools"]["tcpgrip"]
    for key, value in changes.items():
        if key == "xyz_m":
            tool["pose"]["xyz_m"] = value
        else:
            tool[key] = value
    path.write_text(yaml.safe_dump(data), encoding="ascii")


def test_reload_tool_writes_selects_and_reads_back_new_offset(tmp_path: Path):
    path, owner, manager, adapter = _reload_setup(tmp_path)
    _rewrite(path, xyz_m=[0.0, 0.0, 0.2])
    adapter.calls.clear()

    result = manager.reload_tool(adapter, "l", "tcpgrip", path)

    assert result.status == 0 and result.matched
    assert manager.profiles["l"].tools["tcpgrip"].xyz_m == (0.0, 0.0, 0.2)
    assert adapter.tool_frames["tcpgrip"].xyz_m == (0.0, 0.0, 0.2)
    assert [call[0] for call in adapter.calls][:2] == ["set_tool_frame", "change_tool_frame"]
    assert manager.profiles["l"].tools["camera"].xyz_m == (0.0, 0.0, 0.2)
    assert owner.owned == set() and owner.released[-1] == "l"
    assert manager.motion_allowed("l")


def test_reload_of_unselected_tool_does_not_change_selection(tmp_path: Path):
    path, _owner, manager, adapter = _reload_setup(tmp_path)
    adapter.calls.clear()

    result = manager.reload_tool(adapter, "l", "camera", path)

    assert result.status == 0
    assert "change_tool_frame" not in [call[0] for call in adapter.calls]
    assert adapter.tool[1].controller_name == "tcpgrip"


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (lambda path: path.write_text("robots: [", encoding="ascii"), "reload"),
        (lambda path: _rewrite(path, controller_name="tcpnew"), "controller_name"),
    ],
)
def test_reload_refusals_keep_profile_and_motion(tmp_path: Path, mutate, expected):
    path, _owner, manager, adapter = _reload_setup(tmp_path)
    mutate(path)
    adapter.calls.clear()

    result = manager.reload_tool(adapter, "l", "tcpgrip", path)

    assert result.status == -1 and expected in result.message
    assert adapter.calls == []
    assert manager.profiles["l"].tools["tcpgrip"].xyz_m == (0.0, 0.0, 0.1)
    assert manager.motion_allowed("l")


def test_reload_unknown_tool_is_refused(tmp_path: Path):
    path, _owner, manager, adapter = _reload_setup(tmp_path)
    result = manager.reload_tool(adapter, "l", "missing", path)
    assert result.status == -1 and "unknown configured tool frame" in result.message
    assert manager.motion_allowed("l")


def test_reload_is_refused_while_arm_is_owned(tmp_path: Path):
    path, owner, manager, adapter = _reload_setup(tmp_path)
    _rewrite(path, xyz_m=[0.0, 0.0, 0.2])
    owner.owned.add("l")
    adapter.calls.clear()

    result = manager.reload_tool(adapter, "l", "tcpgrip", path)

    assert result.status == -1 and "busy" in result.message
    assert adapter.calls == []
    assert manager.motion_allowed("l")
    assert owner.owned == {"l"}


def test_reload_sdk_write_failure_blocks_motion_and_keeps_profile(tmp_path: Path):
    path, _owner, manager, adapter = _reload_setup(tmp_path)
    _rewrite(path, xyz_m=[0.0, 0.0, 0.2])
    adapter.raise_from = "set_tool_frame"

    result = manager.reload_tool(adapter, "l", "tcpgrip", path)

    assert result.status != 0 and not result.matched
    assert manager.profiles["l"].tools["tcpgrip"].xyz_m == (0.0, 0.0, 0.1)
    assert not manager.motion_allowed("l")


def test_run_coordinate_operation_reload_tool_reports_success(tmp_path: Path):
    from realman_robot_driver.coordinate_services import CoordinateOperation, run_coordinate_operation

    path, owner, manager, adapter = _reload_setup(tmp_path)
    _rewrite(path, xyz_m=[0.0, 0.0, 0.2])

    result = run_coordinate_operation(
        manager, adapter, owner, "l", CoordinateOperation.RELOAD_TOOL, "tcpgrip", config_path=path
    )

    assert result.success and result.active_name == "tcpgrip"
```

注：`profile_data()` 里 `l` 臂 tcpgrip 的 xyz 是 `[0, 0, 0.1]`，camera 是 `[0, 0, 0.2]`。

- [ ] **Step 2: 运行，确认失败**

Run: `PYTHONPATH=src/driver/realman_robot_driver $PY -m pytest -q src/driver/realman_robot_driver/test/test_coordinate_manager.py -k reload`
Expected: FAIL（`AttributeError: 'CoordinateManager' object has no attribute 'reload_tool'`）

- [ ] **Step 3: 实现 `reload_tool`**

`coordinate_manager.py` 顶部把 `from dataclasses import dataclass` 改为：

```python
from dataclasses import dataclass, replace
```

在 `select_work` 方法之后、`motion_allowed` 之前插入：

```python
    def reload_tool(
        self,
        adapter: CoordinateAdapter,
        arm: str,
        name: str,
        config_path: str | Path,
        *,
        verified_result_callback: Callable[[CoordinateVerification], None] | None = None,
        ownership_already_acquired: bool = False,
    ) -> CoordinateVerification:
        """Re-read one configured tool from YAML and push it to the controller.

        Refusals (unknown tool, unreadable profile, renamed controller frame, busy
        arm) touch neither the controller nor the motion permission. A failed
        controller write blocks motion, the same as a failed startup apply.
        """
        profile = self._profile(arm)
        if name not in profile.tools:
            return self._refusal(arm, f"unknown configured tool frame: {name}")
        try:
            fresh_profile = CoordinateManager.from_yaml(config_path).profiles[arm]
        except (OSError, ValueError, yaml.YAMLError) as error:
            return self._refusal(arm, f"coordinate profile reload failed: {error}")
        fresh_tool = fresh_profile.tools.get(name)
        if fresh_tool is None:
            return self._refusal(arm, f"tool frame {name} is no longer configured; restart the driver")
        if fresh_tool.controller_name != profile.tools[name].controller_name:
            return self._refusal(
                arm, f"tool frame {name} controller_name changed; restart the driver to apply it"
            )

        def operation() -> CoordinateVerification:
            identity_error = _adapter_identity_error(adapter, arm)
            if identity_error:
                return self._refusal(arm, identity_error)
            status, error = _write_frame(adapter, "set_tool_frame", fresh_tool)
            if status != 0:
                return self._failure(arm, status, error)
            self._replace_tool(arm, name, fresh_tool)
            if self._selected_tools[arm] == name:
                status, error = _write_frame(adapter, "change_tool_frame", fresh_tool.controller_name)
                if status != 0:
                    return self._failure(arm, status, error)
            return self.verify(adapter, arm)

        if not ownership_already_acquired:
            if self._acquire_arm is None or self._release_arm is None:
                return self._refusal(arm, f"arm {arm} atomic ownership is not configured; tool reload refused")
            try:
                acquired = self._acquire_arm(arm)
            except Exception as error:
                return self._refusal(arm, f"arm {arm} ownership acquire failed: {error}")
            if not acquired:
                return self._refusal(arm, f"arm {arm} is busy; tool reload refused")
        result = self._run_mutation(
            arm, operation, verified_result_callback, ownership_already_acquired=True
        )
        if not ownership_already_acquired:
            try:
                self._release_mutation(arm)
            except Exception as error:
                return self._failure(arm, -1, f"ownership release failed: {error}")
        return result

    def _replace_tool(self, arm: str, name: str, tool: ToolFrame) -> None:
        profile = self.profiles[arm]
        tools = dict(profile.tools)
        tools[name] = tool
        profiles = dict(self.profiles)
        profiles[arm] = replace(profile, tools=MappingProxyType(tools))
        self.profiles = MappingProxyType(profiles)

    def _refusal(self, arm: str, message: str) -> CoordinateVerification:
        """A refused request: like _failure, but the motion permission is left as it was."""
        profile = self._profile(arm)
        return CoordinateVerification(
            arm,
            profile.tools[self._selected_tools[arm]].controller_name,
            None,
            profile.works[self._selected_works[arm]].controller_name,
            None,
            False,
            False,
            False,
            -1,
            message,
        )
```

- [ ] **Step 4: 在 `coordinate_services.py` 加 `RELOAD_TOOL`**

枚举加一项：

```python
class CoordinateOperation(str, Enum):
    VERIFY = "verify"
    APPLY = "apply"
    SELECT_TOOL = "select_tool"
    SELECT_WORK = "select_work"
    RELOAD_TOOL = "reload_tool"
```

`run_coordinate_operation` 的签名在 `ownership_already_acquired: bool = False,` 之后加：

```python
    config_path: Any = None,
```

把末尾的 `else:`（select_work 分支）改为：

```python
    elif selected_operation is CoordinateOperation.SELECT_WORK:
        verification = manager.select_work(
            adapter,
            arm,
            name,
            verified_result_callback=publish_verification,
            ownership_already_acquired=ownership_already_acquired,
        )
    else:
        if config_path is None:
            raise ValueError("reload_tool requires config_path")
        verification = manager.reload_tool(
            adapter,
            arm,
            name,
            config_path,
            verified_result_callback=publish_verification,
            ownership_already_acquired=ownership_already_acquired,
        )
```

`_operation_result` 里 `elif operation is CoordinateOperation.SELECT_WORK:` 分支之后插入：

```python
    elif operation is CoordinateOperation.RELOAD_TOOL:
        success = verification.status == 0 and verification.matched
        active_name = verification.current_tool or ""
```

- [ ] **Step 5: 运行，确认通过**

Run: `PYTHONPATH=src/driver/realman_robot_driver $PY -m pytest -q src/driver/realman_robot_driver/test/test_coordinate_manager.py src/driver/realman_robot_driver/test/test_coordinate_services.py`
Expected: 全部 PASS（`test_coordinate_services.py` 若不存在，只跑第一个文件）

- [ ] **Step 6: 提交**

```bash
git add src/driver/realman_robot_driver
git commit -m "feat(driver): reload one configured tool frame from YAML without restart"
```

---

### Task 4: 驱动节点挂上两个服务

**Files:**
- Modify: `src/driver/realman_robot_driver/realman_robot_driver/realman_driver_node.py`
- Test: `src/driver/realman_robot_driver/test/test_realman_driver_node.py`（约 1508 行的服务名集合）

**Interfaces:**
- Consumes: Task 1 的 srv、Task 2 的 `flange_from_tcp`、Task 3 的 `CoordinateOperation.RELOAD_TOOL` 与 `config_path`。
- Produces: 服务 `/<arm>/coordinates/flange_pose`（`GetFlangePose`）、`/<arm>/coordinates/reload_tool`（`ReloadToolFrame`）。

- [ ] **Step 1: 写失败测试**

在 `test_realman_driver_node.py` 的服务名集合里（`"coordinates/select_work",` 之后）加两项：

```python
            "coordinates/flange_pose",
            "coordinates/reload_tool",
```

- [ ] **Step 2: 实现**

1. 导入：把 `from realman_msgs.srv import (...)` 改为按字母序包含 `GetFlangePose`、`ReloadToolFrame`：

```python
from realman_msgs.srv import (
    ForwardKinematics,
    GetCurrentPose,
    GetFlangePose,
    RecoverMotion,
    ReloadToolFrame,
    SelectFrame,
    SolveIk,
    VerifyCoordinates,
)
```

并在 `from .coordinate_manager import CoordinateManager` 之后加：

```python
from .flange_pose import flange_from_tcp
```

2. 在 `self._services = [...]` 里 `coordinates/select_work` 那个 `create_service(...)` 之后加：

```python
            self.create_service(
                GetFlangePose,
                "coordinates/flange_pose",
                self._get_flange_pose,
            ),
            self.create_service(
                ReloadToolFrame,
                "coordinates/reload_tool",
                self._reload_tool_frame,
            ),
```

3. 在 `_select_work_frame` 方法之后加两个回调：

```python
    def _reload_tool_frame(
        self,
        request: ReloadToolFrame.Request,
        response: ReloadToolFrame.Response,
    ) -> ReloadToolFrame.Response:
        result = self._run_coordinate_operation(
            CoordinateOperation.RELOAD_TOOL, request.name
        )
        response.success = result.success
        response.api2_status = result.api2_status
        response.active_name = result.active_name
        response.message = result.message
        tool = self.coordinate_manager.profiles[self.arm_id].tools.get(request.name)
        if result.success and tool is not None:
            response.applied_xyz_m = list(tool.xyz_m)
        return response

    def _get_flange_pose(
        self,
        _request: GetFlangePose.Request,
        response: GetFlangePose.Response,
    ) -> GetFlangePose.Response:
        """Flange pose in BASE: FK of the active tool TCP, undone with the controller's tool readback."""
        response.success = False
        try:
            state = self.adapter.get_state()
            if state.error_code != 0 or not state.joint_degrees:
                response.api2_status = int(state.error_code or -1)
                response.message = "current joint state is unavailable"
                return response
            joints = list(state.joint_degrees)
            if len(joints) == 6:
                response.current_joint_degrees = joints
            status, base_pose = self.adapter.forward_kinematics(joints)
            if status != 0:
                response.api2_status = int(status)
                response.message = f"forward kinematics failed with API2 status {status}"
                return response
            tool_status, tool = _unpack_frame_result(self.adapter.current_tool_frame())
            if tool_status != 0 or tool is None:
                response.api2_status = int(tool_status or -1)
                response.message = "active tool frame is unavailable"
                return response
            position, quaternion = flange_from_tcp(base_pose, tool.xyz_m, tool.quaternion_wxyz)
            response.success = True
            response.api2_status = 0
            response.flange_position_m = list(position)
            response.flange_quaternion_wxyz = list(quaternion)
            response.active_tool = str(tool.controller_name)
            response.active_tool_xyz_m = [float(value) for value in tool.xyz_m]
            response.message = "flange pose read"
            return response
        except Exception as error:
            self.get_logger().error(f"RealMan flange pose service failed: {error}")
            response.api2_status = -1
            response.message = "flange pose query failed"
            return response
```

4. 在 `_run_coordinate_operation` 调 `run_coordinate_operation(...)` 的地方，`ownership_already_acquired=ownership_already_acquired,` 之后加：

```python
            config_path=self.coordinates_config_file,
```

- [ ] **Step 3: 在 Docker 里跑驱动全部测试**

Run（worktree 根目录）：

```bash
docker compose build realman_driver_test
```

```bash
docker compose run --rm --no-deps realman_driver_test bash -lc 'source /opt/ros/humble/setup.bash && source /opt/rm65_ws/install/setup.bash && cd /opt/rm65_ws && PYTHONPATH=/opt/rm65_ws/src/driver/realman_robot_driver python3 -m pytest -q src/driver/realman_msgs/test src/driver/realman_robot_driver/test'
```

Expected: 全部 PASS（镜像构建时会 colcon build 新 srv；构建失败先看 CMakeLists 的 srv 列表）。

- [ ] **Step 4: 提交**

```bash
git add src/driver/realman_robot_driver
git commit -m "feat(driver): serve coordinates/flange_pose and coordinates/reload_tool"
```

---

### Task 5: TCP 求解器（web_control）

**Files:**
- Create: `src/driver/realman_web_control/realman_web_control/tool_tcp_solver.py`
- Modify: `src/driver/realman_web_control/package.xml`（`python3-yaml` 之后加 `<exec_depend>python3-numpy</exec_depend>`）
- Test: `src/driver/realman_web_control/test/test_tool_tcp_solver.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Thresholds: min_samples: int = 4; max_rms_mm: float = 1.0; max_condition: float = 20.0; max_delta_m: float = 0.05`
  - `rotation_matrix(quaternion_wxyz) -> numpy.ndarray`（3×3）
  - `solve_tcp(poses: Sequence[tuple[Sequence[float], Sequence[float]]], current_xyz_m: Sequence[float], thresholds: Thresholds) -> dict`。`poses` 是 `(flange_position_m, flange_quaternion_wxyz)` 列表。返回键：`solved: bool`、`applicable: bool`、`checks: {min_samples|rms_mm|condition|delta_m: {ok: bool, value: float|int|None, limit: float|int}}`、`residuals_mm: list[float]`（与输入同序），`solved` 为真时另有 `xyz_m`、`tip_base_m`、`delta_m`（均为 3 元素 list）、`rms_mm`、`max_mm`、`condition`（非有限时为 `None`）、`max_rotation_spread_deg`。少于 3 个样本时 `solved=False`。

- [ ] **Step 1: 写失败测试**

```python
import math

import numpy as np
import pytest

from realman_web_control.tool_tcp_solver import Thresholds, rotation_matrix, solve_tcp

TOOL = np.array([0.010, -0.005, 0.230])
TIP = np.array([0.40, 0.10, 0.20])


def _quaternion(axis, degrees):
    axis = np.asarray(axis, dtype=float)
    axis = axis / np.linalg.norm(axis)
    half = math.radians(degrees) / 2
    return (math.cos(half), *(axis * math.sin(half)))


def _poses(quaternions, noise_m=0.0, seed=0):
    rng = np.random.default_rng(seed)
    poses = []
    for quaternion in quaternions:
        rotation = rotation_matrix(quaternion)
        position = TIP - rotation @ TOOL + rng.normal(scale=noise_m, size=3)
        poses.append((position.tolist(), list(quaternion)))
    return poses


SPREAD = [
    _quaternion((1, 0, 0), 0.001),
    _quaternion((1, 0, 0), 35),
    _quaternion((0, 1, 0), 35),
    _quaternion((1, 1, 0), -40),
    _quaternion((0, 1, 1), 30),
    _quaternion((1, 0, 1), -30),
]


def test_recovers_tool_offset_from_noisy_samples():
    result = solve_tcp(_poses(SPREAD, noise_m=0.0002), [0.0, 0.0, 0.25], Thresholds())
    assert result["solved"] and result["applicable"]
    assert np.linalg.norm(np.array(result["xyz_m"]) - TOOL) < 0.0003
    assert np.linalg.norm(np.array(result["tip_base_m"]) - TIP) < 0.0003
    assert result["rms_mm"] < 0.5
    assert result["delta_m"] == pytest.approx((TOOL - [0.0, 0.0, 0.25]).tolist(), abs=0.0003)
    assert len(result["residuals_mm"]) == 6
    assert result["max_rotation_spread_deg"] > 30


def test_single_axis_rotation_is_not_applicable():
    poses = _poses([_quaternion((0, 0, 1), angle) for angle in (1, 30, 60, 90, 120, 150)])
    result = solve_tcp(poses, [0.0, 0.0, 0.23], Thresholds())
    assert not result["checks"]["condition"]["ok"]
    assert not result["applicable"]


def test_outlier_fails_rms_until_excluded():
    poses = _poses(SPREAD)
    poses[2] = ([poses[2][0][0] + 0.005, *poses[2][0][1:]], poses[2][1])
    with_outlier = solve_tcp(poses, [0.0, 0.0, 0.23], Thresholds())
    assert not with_outlier["checks"]["rms_mm"]["ok"]
    assert max(range(6), key=lambda i: with_outlier["residuals_mm"][i]) == 2
    without = solve_tcp(poses[:2] + poses[3:], [0.0, 0.0, 0.23], Thresholds())
    assert without["applicable"]


def test_large_change_from_current_value_is_blocked():
    result = solve_tcp(_poses(SPREAD), [0.0, 0.0, 0.0], Thresholds())
    assert not result["checks"]["delta_m"]["ok"]
    assert not result["applicable"]


def test_too_few_samples():
    result = solve_tcp(_poses(SPREAD[:2]), [0.0, 0.0, 0.23], Thresholds())
    assert not result["solved"] and not result["applicable"]
    assert result["checks"]["min_samples"] == {"ok": False, "value": 2, "limit": 4}
    three = solve_tcp(_poses(SPREAD[:3]), [0.0, 0.0, 0.23], Thresholds())
    assert three["solved"] and not three["applicable"]


def test_rotation_matrix_rejects_zero_quaternion():
    with pytest.raises(ValueError):
        rotation_matrix((0.0, 0.0, 0.0, 0.0))
```

- [ ] **Step 2: 运行，确认失败**

Run: `PYTHONPATH=src/driver/realman_web_control $PY -m pytest -q src/driver/realman_web_control/test/test_tool_tcp_solver.py`
Expected: FAIL（`ModuleNotFoundError`）

- [ ] **Step 3: 实现**

```python
"""Least-squares tool tip (TCP) from flange poses that all touch one fixed point.

Every sample i gives the flange pose (R_i, p_i) in BASE. The tool offset t (flange
frame) and the fixed tip P (BASE) satisfy R_i t + p_i = P, stacked as
[R_i  -I] [t; P] = -p_i and solved with numpy.linalg.lstsq.
"""

from __future__ import annotations

from dataclasses import dataclass
import itertools
import math
from typing import Any, Sequence

import numpy as np


@dataclass(frozen=True)
class Thresholds:
    min_samples: int = 4
    max_rms_mm: float = 1.0
    max_condition: float = 20.0
    max_delta_m: float = 0.05


def rotation_matrix(quaternion_wxyz: Sequence[float]) -> np.ndarray:
    w, x, y, z = (float(value) for value in quaternion_wxyz)
    norm = math.sqrt(w * w + x * x + y * y + z * z)
    if not math.isfinite(norm) or norm < 1e-9:
        raise ValueError("quaternion must be finite and non-zero")
    w, x, y, z = w / norm, x / norm, y / norm, z / norm
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ])


def _relative_angle_deg(first: np.ndarray, second: np.ndarray) -> float:
    cosine = (float(np.trace(first.T @ second)) - 1.0) / 2.0
    return math.degrees(math.acos(max(-1.0, min(1.0, cosine))))


def solve_tcp(
    poses: Sequence[tuple[Sequence[float], Sequence[float]]],
    current_xyz_m: Sequence[float],
    thresholds: Thresholds,
) -> dict[str, Any]:
    count = len(poses)
    checks: dict[str, dict[str, Any]] = {
        "min_samples": {"ok": count >= thresholds.min_samples, "value": count, "limit": thresholds.min_samples},
    }
    if count < 3:
        return {"solved": False, "applicable": False, "checks": checks, "residuals_mm": []}
    rotations = [rotation_matrix(quaternion) for _, quaternion in poses]
    positions = [np.asarray(position, dtype=float).reshape(3) for position, _ in poses]
    matrix = np.vstack([np.hstack([rotation, -np.eye(3)]) for rotation in rotations])
    vector = -np.concatenate(positions)
    solution, *_ = np.linalg.lstsq(matrix, vector, rcond=None)
    tool, tip = solution[:3], solution[3:]
    residuals = [float(np.linalg.norm(rotation @ tool + position - tip)) * 1000.0
                 for rotation, position in zip(rotations, positions)]
    rms = math.sqrt(sum(value * value for value in residuals) / count)
    condition = float(np.linalg.cond(matrix))
    condition_value = condition if math.isfinite(condition) else None
    spread = max(_relative_angle_deg(a, b) for a, b in itertools.combinations(rotations, 2))
    delta = tool - np.asarray(current_xyz_m, dtype=float).reshape(3)
    delta_norm = float(np.linalg.norm(delta))
    checks["rms_mm"] = {"ok": rms <= thresholds.max_rms_mm, "value": rms, "limit": thresholds.max_rms_mm}
    checks["condition"] = {
        "ok": condition_value is not None and condition_value <= thresholds.max_condition,
        "value": condition_value, "limit": thresholds.max_condition,
    }
    checks["delta_m"] = {"ok": delta_norm <= thresholds.max_delta_m, "value": delta_norm,
                         "limit": thresholds.max_delta_m}
    return {
        "solved": True,
        "applicable": all(check["ok"] for check in checks.values()),
        "checks": checks,
        "xyz_m": tool.tolist(),
        "tip_base_m": tip.tolist(),
        "delta_m": delta.tolist(),
        "residuals_mm": residuals,
        "rms_mm": rms,
        "max_mm": max(residuals),
        "condition": condition_value,
        "max_rotation_spread_deg": spread,
    }
```

- [ ] **Step 4: 运行，确认通过**

Run: `PYTHONPATH=src/driver/realman_web_control $PY -m pytest -q src/driver/realman_web_control/test/test_tool_tcp_solver.py`
Expected: 6 passed

- [ ] **Step 5: 提交**

```bash
git add src/driver/realman_web_control/realman_web_control/tool_tcp_solver.py src/driver/realman_web_control/test/test_tool_tcp_solver.py src/driver/realman_web_control/package.xml
git commit -m "feat(web-control): least-squares TCP solve with quality gates"
```

---

### Task 6: 坐标系文件读取与按行写入（web_control）

**Files:**
- Create: `src/driver/realman_web_control/realman_web_control/tool_tcp_config.py`
- Modify: `.gitignore`（`config/ros/*.yaml.bak` 之后加 `config/ros/.backups/`）
- Test: `src/driver/realman_web_control/test/test_tool_tcp_config.py`

**Interfaces:**
- Consumes: `param_tuning.write_preserving(path, text)`、`param_tuning.sha256_text(text)`。
- Produces:
  - `class CoordinatesFileError(ValueError)`、`class CoordinatesConflict(RuntimeError)`
  - `@dataclass(frozen=True) class ToolEntry: name: str; controller_name: str; xyz_m: tuple[float, float, float]; quaternion_wxyz: tuple[float, float, float, float]`
  - `@dataclass(frozen=True) class ArmTools: default_tool: str; tools: dict[str, ToolEntry]; sha: str`
  - `read_arm_tools(path: Path, arm: str) -> ArmTools`
  - `write_tool_xyz(path: Path, arm: str, tool: str, xyz_m: Sequence[float], expected_sha: str, backup_dir: Path, note: str, now: datetime) -> dict`，返回 `{"before": [3], "after": [3], "sha": str, "backup": str}`。

- [ ] **Step 1: 写失败测试**

```python
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from realman_web_control.tool_tcp_config import (
    CoordinatesConflict, CoordinatesFileError, read_arm_tools, write_tool_xyz,
)

ROOT = Path(__file__).resolve().parents[4]
REAL = ROOT / "config/ros/realman_coordinates.yaml"
NOW = datetime(2026, 12, 15, 14, 30, 5)


@pytest.fixture
def coordinates(tmp_path):
    path = tmp_path / "ros/realman_coordinates.yaml"
    path.parent.mkdir()
    path.write_text(REAL.read_text(encoding="utf-8"), encoding="utf-8")
    return path


def test_reads_tools_of_one_arm(coordinates):
    arm = read_arm_tools(coordinates, "r")
    assert arm.default_tool == "tcpgrip"
    assert arm.tools["tcpgrip"].controller_name == "tcpgrip"
    assert len(arm.tools["tcpgrip"].xyz_m) == 3
    assert len(arm.sha) == 64


def test_writes_only_the_target_line(coordinates, tmp_path):
    before_text = coordinates.read_text(encoding="utf-8")
    arm = read_arm_tools(coordinates, "r")

    result = write_tool_xyz(coordinates, "r", "tcpgrip", [0.00123, -0.0, 0.23149], arm.sha,
                            tmp_path / "ros/.backups", "rms 0.42 mm n=6", NOW)

    after_text = coordinates.read_text(encoding="utf-8")
    changed = [(a, b) for a, b in zip(before_text.splitlines(), after_text.splitlines()) if a != b]
    assert len(changed) == 1
    assert changed[0][1].strip() == "xyz_m: [0.0012, 0.0000, 0.2315]  # tool-calib 2026-12-15 14:30 rms 0.42 mm n=6"
    assert len(before_text.splitlines()) == len(after_text.splitlines())
    before_data, after_data = yaml.safe_load(before_text), yaml.safe_load(after_text)
    before_data["robots"]["r"]["tools"]["tcpgrip"]["pose"]["xyz_m"] = [0.0012, 0.0, 0.2315]
    assert after_data == before_data
    assert result["after"] == [0.0012, 0.0, 0.2315]
    assert Path(result["backup"]).read_text(encoding="utf-8") == before_text
    assert Path(result["backup"]).name == "realman_coordinates.yaml.20261215_143005"
    assert result["sha"] == read_arm_tools(coordinates, "r").sha


def test_second_write_replaces_previous_calibration_comment(coordinates, tmp_path):
    sha = read_arm_tools(coordinates, "l").sha
    first = write_tool_xyz(coordinates, "l", "tcpgrip", [0, 0, 0.21], sha, tmp_path / "b", "rms 0.50 mm n=5", NOW)
    write_tool_xyz(coordinates, "l", "tcpgrip", [0, 0, 0.212], first["sha"], tmp_path / "b", "rms 0.30 mm n=7",
                   datetime(2026, 12, 15, 14, 30, 5))
    lines = [line for line in coordinates.read_text(encoding="utf-8").splitlines() if "tool-calib" in line]
    assert len(lines) == 1 and lines[0].strip().startswith("xyz_m: [0.0000, 0.0000, 0.2120]  # tool-calib")
    assert len(list((tmp_path / "b").iterdir())) == 2


def test_stale_sha_is_a_conflict(coordinates, tmp_path):
    with pytest.raises(CoordinatesConflict):
        write_tool_xyz(coordinates, "l", "tcpgrip", [0, 0, 0.2], "0" * 64, tmp_path / "b", "n", NOW)


def test_unknown_tool_and_non_flow_list_are_rejected(coordinates, tmp_path):
    sha = read_arm_tools(coordinates, "l").sha
    with pytest.raises(CoordinatesFileError):
        write_tool_xyz(coordinates, "l", "missing", [0, 0, 0.2], sha, tmp_path / "b", "n", NOW)
    text = coordinates.read_text(encoding="utf-8").replace(
        "          xyz_m: [0.0, 0.0, 0.250]\n", "          xyz_m:\n            - 0.0\n            - 0.0\n            - 0.25\n", 1)
    coordinates.write_text(text, encoding="utf-8")
    with pytest.raises(CoordinatesFileError):
        write_tool_xyz(coordinates, "l", "tcpgrip", [0, 0, 0.2], read_arm_tools(coordinates, "l").sha,
                       tmp_path / "b", "n", NOW)


def test_rejects_non_finite_values(coordinates, tmp_path):
    sha = read_arm_tools(coordinates, "l").sha
    with pytest.raises(CoordinatesFileError):
        write_tool_xyz(coordinates, "l", "tcpgrip", [0, float("nan"), 0.2], sha, tmp_path / "b", "n", NOW)
```

注：第二个测试的 `l` 与 `r` 臂 tcpgrip 行在仓库里是 `          xyz_m: [0.0, 0.0, 0.250]`（10 个空格缩进）。若实施时 main 上的值已变，按文件实际值调整测试里的 replace 源字符串。

- [ ] **Step 2: 运行，确认失败**

Run: `PYTHONPATH=src/driver/realman_web_control $PY -m pytest -q src/driver/realman_web_control/test/test_tool_tcp_config.py`
Expected: FAIL（`ModuleNotFoundError`）

- [ ] **Step 3: 实现**

```python
"""Read tool frames from realman_coordinates.yaml and rewrite one tool's xyz_m line in place.

Only the single ``robots.<arm>.tools.<tool>.pose.xyz_m: [x, y, z]`` line changes; every
other byte (comments, other arms, quaternions, payload) is kept. The write is refused when
the file changed since the caller read it (sha256), and the old file is copied to a
timestamped backup first.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
from pathlib import Path
import re
import shutil
from typing import Any, Sequence

import yaml

from .param_tuning import sha256_text, write_preserving

_KEY = re.compile(r"^(\s*)([A-Za-z0-9_.\-]+):")
_XYZ = re.compile(r"^(?P<indent>\s*)xyz_m:\s*\[[^\]]*\](?P<rest>.*)$")


class CoordinatesFileError(ValueError):
    """The coordinates file is unreadable or not in the expected shape."""


class CoordinatesConflict(RuntimeError):
    """The file changed after the caller read it."""


@dataclass(frozen=True)
class ToolEntry:
    name: str
    controller_name: str
    xyz_m: tuple[float, float, float]
    quaternion_wxyz: tuple[float, float, float, float]


@dataclass(frozen=True)
class ArmTools:
    default_tool: str
    tools: dict[str, ToolEntry]
    sha: str


def _load(path: Path) -> tuple[str, dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
    except (OSError, yaml.YAMLError) as error:
        raise CoordinatesFileError(f"{path.name}: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("robots"), dict):
        raise CoordinatesFileError(f"{path.name}: robots mapping is missing")
    return text, data


def read_arm_tools(path: Path, arm: str) -> ArmTools:
    text, data = _load(path)
    robot = data["robots"].get(arm)
    if not isinstance(robot, dict) or not isinstance(robot.get("tools"), dict):
        raise CoordinatesFileError(f"robots.{arm}.tools is missing")
    tools: dict[str, ToolEntry] = {}
    for name, tool in robot["tools"].items():
        try:
            pose = tool["pose"]
            tools[str(name)] = ToolEntry(
                str(name), str(tool["controller_name"]),
                tuple(float(value) for value in pose["xyz_m"]),
                tuple(float(value) for value in pose["quaternion_wxyz"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise CoordinatesFileError(f"robots.{arm}.tools.{name} is malformed: {error}") from error
    default_tool = str(robot.get("default_tool", ""))
    if default_tool not in tools:
        raise CoordinatesFileError(f"robots.{arm}.default_tool is not a configured tool")
    return ArmTools(default_tool, tools, sha256_text(text))


def _find_line(lines: list[str], key_path: list[str]) -> int:
    stack: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _KEY.match(line)
        if match is None:
            continue
        indent = len(match.group(1))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, match.group(2)))
        if [key for _, key in stack] == key_path:
            return index
    raise CoordinatesFileError(f"{'.'.join(key_path)} is not in the file")


def _format(value: float) -> str:
    text = f"{value:.4f}"
    return "0.0000" if text == "-0.0000" else text


def _backup_path(backup_dir: Path, name: str, now: datetime) -> Path:
    candidate = backup_dir / f"{name}.{now:%Y%m%d_%H%M%S}"
    counter = 1
    while candidate.exists():
        candidate = backup_dir / f"{name}.{now:%Y%m%d_%H%M%S}_{counter}"
        counter += 1
    return candidate


def write_tool_xyz(
    path: Path, arm: str, tool: str, xyz_m: Sequence[float], expected_sha: str,
    backup_dir: Path, note: str, now: datetime,
) -> dict[str, Any]:
    values = [float(value) for value in xyz_m]
    if len(values) != 3 or not all(math.isfinite(value) for value in values):
        raise CoordinatesFileError("xyz_m must be three finite numbers")
    text, before_data = _load(path)
    if sha256_text(text) != expected_sha:
        raise CoordinatesConflict(f"{path.name} changed since it was read; reload the page")
    if tool not in read_arm_tools(path, arm).tools:
        raise CoordinatesFileError(f"robots.{arm}.tools.{tool} is not configured")
    lines = text.splitlines(keepends=True)
    index = _find_line(lines, ["robots", arm, "tools", tool, "pose", "xyz_m"])
    ending = "\n" if lines[index].endswith("\n") else ""
    match = _XYZ.match(lines[index].rstrip("\n"))
    if match is None:
        raise CoordinatesFileError(f"robots.{arm}.tools.{tool}.pose.xyz_m must be an inline [x, y, z] list")
    rounded = [float(_format(value)) for value in values]
    stamp = f"{now:%Y-%m-%d %H:%M}"
    lines[index] = (f"{match.group('indent')}xyz_m: [{', '.join(_format(v) for v in values)}]"
                    f"  # tool-calib {stamp} {note}{ending}")
    new_text = "".join(lines)
    after_data = yaml.safe_load(new_text)
    before = list(before_data["robots"][arm]["tools"][tool]["pose"]["xyz_m"])
    before_data["robots"][arm]["tools"][tool]["pose"]["xyz_m"] = rounded
    if after_data != before_data:
        raise CoordinatesFileError("rewrite changed more than the target xyz_m; nothing written")
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = _backup_path(backup_dir, path.name, now)
    shutil.copy2(path, backup)
    write_preserving(path, new_text)
    return {"before": [float(v) for v in before], "after": rounded, "sha": sha256_text(new_text),
            "backup": str(backup)}
```

- [ ] **Step 4: 运行，确认通过**

Run: `PYTHONPATH=src/driver/realman_web_control $PY -m pytest -q src/driver/realman_web_control/test/test_tool_tcp_config.py`
Expected: 6 passed

- [ ] **Step 5: 提交**

```bash
git add .gitignore src/driver/realman_web_control/realman_web_control/tool_tcp_config.py src/driver/realman_web_control/test/test_tool_tcp_config.py
git commit -m "feat(web-control): rewrite one tool xyz_m line with sha guard and backup"
```

---

### Task 7: 会话存储与应用编排（web_control）

**Files:**
- Create: `src/driver/realman_web_control/realman_web_control/tool_tcp_calibration.py`
- Modify: `config/ros/realman_web_control.yaml`（文件末尾追加 `tool_calibration:` 段）
- Test: `src/driver/realman_web_control/test/test_tool_tcp_calibration.py`

**Interfaces:**
- Consumes: Task 5 的 `Thresholds`、`solve_tcp`；Task 6 的 `read_arm_tools`、`write_tool_xyz`、`CoordinatesFileError`、`CoordinatesConflict`。
- Produces:
  - `class ToolCalibrationError(ValueError)`：请求无效，对应 HTTP 400。
  - `@dataclass(frozen=True) class ToolCalibrationConfig: coordinates_file: Path; backup_dir: Path; thresholds: Thresholds; flange_timeout_sec: float; reload_timeout_sec: float`
  - `load_tool_calibration_config(web_config_file: str | Path, coordinates_file: str | Path) -> ToolCalibrationConfig | None`：读 `tool_calibration:` 段，`enabled: false` 时返回 None，`backup_dir` 相对 config 根目录。
  - `FlangeReader = Callable[[str], dict]`：返回 `{success, api2_status, joints_deg, position_m, quaternion_wxyz, active_tool, active_tool_xyz_m, message}`。
  - `ToolReloader = Callable[[str, str], dict]`：返回 `{success, api2_status, active_name, applied_xyz_m, message}`。
  - `ToolCalibrationStore(config, flange_reader, tool_reloader, clock=datetime.now)`，方法均返回可直接 JSON 化的 dict：
    - `state(arm) -> State`
    - `select(arm, tool) -> State`（换工具即清空该臂样本）
    - `sample(arm, tool) -> State`
    - `set_excluded(arm, index, excluded) -> State`
    - `delete(arm, index | None) -> State`
    - `apply(arm, tool, expected_sha) -> {"state", "write", "reload", "restart_needed"}`
    - `reload(arm, tool) -> {"state", "reload", "restart_needed"}`
  - State 形状：`{"arm", "tools": [names], "default_tool", "tool", "current": {"xyz_m", "quaternion_wxyz"}, "sha", "samples": [{"index", "time", "joints_deg", "position_m", "quaternion_wxyz", "active_tool", "excluded", "residual_mm"}], "solution": <solve_tcp 返回值>, "thresholds": {...}, "restart_needed": [...]}`。
  - 驱动侧失败（flange 读不到）抛 `ToolCalibrationUnavailable(RuntimeError)`，对应 HTTP 503。

- [ ] **Step 1: 写失败测试**

```python
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from realman_web_control.tool_tcp_calibration import (
    ToolCalibrationConfig, ToolCalibrationError, ToolCalibrationStore, ToolCalibrationUnavailable,
    load_tool_calibration_config,
)
from realman_web_control.tool_tcp_config import CoordinatesConflict
from realman_web_control.tool_tcp_solver import Thresholds, rotation_matrix

ROOT = Path(__file__).resolve().parents[4]
TOOL = np.array([0.002, -0.001, 0.231])
TIP = np.array([0.4, 0.1, 0.2])
QUATERNIONS = [
    (1.0, 0.0, 0.0, 0.0),
    (0.9537, 0.3007, 0.0, 0.0),
    (0.9537, 0.0, 0.3007, 0.0),
    (0.9397, -0.2418, -0.2418, 0.0),
    (0.9659, 0.0, 0.1830, 0.1830),
    (0.9659, -0.1830, 0.0, -0.1830),
]


class FakeDriver:
    def __init__(self):
        self.next = 0
        self.fail = False
        self.reloads = []
        self.reload_result = {"success": True, "api2_status": 0, "active_name": "tcpgrip",
                              "applied_xyz_m": [0.002, -0.001, 0.231], "message": "ok"}

    def read_flange(self, arm):
        if self.fail:
            return {"success": False, "api2_status": -1, "message": "joint state unavailable"}
        quaternion = QUATERNIONS[self.next % len(QUATERNIONS)]
        self.next += 1
        position = TIP - rotation_matrix(quaternion) @ TOOL
        return {"success": True, "api2_status": 0, "joints_deg": [0.0] * 6, "position_m": position.tolist(),
                "quaternion_wxyz": list(quaternion), "active_tool": "tcpgrip",
                "active_tool_xyz_m": [0.0, 0.0, 0.25], "message": "flange pose read"}

    def reload_tool(self, arm, tool):
        self.reloads.append((arm, tool))
        return dict(self.reload_result)


@pytest.fixture
def setup(tmp_path):
    coordinates = tmp_path / "ros/realman_coordinates.yaml"
    coordinates.parent.mkdir()
    coordinates.write_text((ROOT / "config/ros/realman_coordinates.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    config = ToolCalibrationConfig(coordinates, tmp_path / "ros/.backups", Thresholds(), 2.0, 10.0)
    driver = FakeDriver()
    store = ToolCalibrationStore(config, driver.read_flange, driver.reload_tool,
                                 clock=lambda: datetime(2026, 12, 15, 9, 0, 0))
    return store, driver, coordinates


def test_initial_state_uses_default_tool(setup):
    store, _driver, _ = setup
    state = store.state("r")
    assert state["tool"] == "tcpgrip" and state["default_tool"] == "tcpgrip"
    assert state["samples"] == [] and not state["solution"]["solved"]
    assert "pose6d_perception" in state["restart_needed"]


def test_samples_solve_and_apply(setup):
    store, driver, coordinates = setup
    for _ in range(6):
        state = store.sample("r", "tcpgrip")
    assert state["solution"]["applicable"]
    assert state["samples"][0]["residual_mm"] < 0.1

    result = store.apply("r", "tcpgrip", state["sha"])

    assert result["write"]["after"] == [0.002, -0.001, 0.231]
    assert result["reload"]["success"] and driver.reloads == [("r", "tcpgrip")]
    assert "tool-calib 2026-12-15 09:00 rms" in coordinates.read_text(encoding="utf-8")
    assert result["state"]["current"]["xyz_m"] == [0.002, -0.001, 0.231]


def test_apply_refuses_when_gates_fail(setup):
    store, driver, _ = setup
    store.sample("r", "tcpgrip")
    with pytest.raises(ToolCalibrationError):
        store.apply("r", "tcpgrip", store.state("r")["sha"])
    assert driver.reloads == []


def test_apply_with_stale_sha_conflicts(setup):
    store, _driver, _ = setup
    for _ in range(6):
        store.sample("r", "tcpgrip")
    with pytest.raises(CoordinatesConflict):
        store.apply("r", "tcpgrip", "0" * 64)


def test_reload_failure_is_reported_after_file_write(setup):
    store, driver, coordinates = setup
    for _ in range(6):
        state = store.sample("r", "tcpgrip")
    driver.reload_result = {"success": False, "api2_status": -1, "active_name": "",
                            "applied_xyz_m": [0, 0, 0], "message": "arm r is busy; tool reload refused"}
    result = store.apply("r", "tcpgrip", state["sha"])
    assert not result["reload"]["success"]
    assert "0.2310" in coordinates.read_text(encoding="utf-8")


def test_exclude_delete_and_select(setup):
    store, _driver, _ = setup
    for _ in range(5):
        store.sample("r", "tcpgrip")
    state = store.set_excluded("r", 1, True)
    assert state["samples"][1]["excluded"] and state["samples"][1]["residual_mm"] is None
    assert state["solution"]["checks"]["min_samples"]["value"] == 4
    state = store.delete("r", 0)
    assert [sample["index"] for sample in state["samples"]] == [0, 1, 2, 3]
    assert store.delete("r", None)["samples"] == []
    store.sample("r", "tcpgrip")
    with pytest.raises(ToolCalibrationError):
        store.select("r", "missing")


def test_driver_failure_and_bad_input(setup):
    store, driver, _ = setup
    driver.fail = True
    with pytest.raises(ToolCalibrationUnavailable):
        store.sample("r", "tcpgrip")
    with pytest.raises(ToolCalibrationError):
        store.state("x")
    with pytest.raises(ToolCalibrationError):
        store.set_excluded("r", 7, True)


def test_loads_root_config():
    config = load_tool_calibration_config(
        ROOT / "config/ros/realman_web_control.yaml", ROOT / "config/ros/realman_coordinates.yaml")
    assert config is not None
    assert config.thresholds == Thresholds(4, 1.0, 20.0, 0.05)
    assert config.backup_dir == ROOT / "config/ros/.backups"
```

- [ ] **Step 2: 运行，确认失败**

Run: `PYTHONPATH=src/driver/realman_web_control $PY -m pytest -q src/driver/realman_web_control/test/test_tool_tcp_calibration.py`
Expected: FAIL（`ModuleNotFoundError`）

- [ ] **Step 3: 追加配置段**

`config/ros/realman_web_control.yaml` 文件末尾追加：

```yaml

# /tool-calib.html: multi-point tool TCP calibration. Applying rewrites one tool's
# pose.xyz_m in config/ros/realman_coordinates.yaml (backup first) and asks the arm
# driver to reload it. Writes need ./config/ros mounted read-write.
tool_calibration:
  enabled: true
  backup_dir: ros/.backups          # Relative to the config root; gitignored.
  min_samples: 4                    # Valid (not excluded) samples needed before apply.
  max_rms_mm: 1.0                   # Residual RMS limit.
  max_condition: 20                 # lstsq condition limit; ~22 at 10 deg spread, ~7 at 30 deg.
  max_delta_m: 0.05                 # Largest allowed change from the current xyz_m.
  flange_timeout_sec: 2.0           # Wait for /<arm>/coordinates/flange_pose.
  reload_timeout_sec: 10.0          # Wait for /<arm>/coordinates/reload_tool.
```

- [ ] **Step 4: 实现**

```python
"""Per-arm sampling sessions for /tool-calib.html and the apply flow (ROS-neutral).

Samples are flange poses in BASE read from the driver; they stay valid when tool values
change, so a session survives an apply. Sessions live only in this process.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import math
from pathlib import Path
import threading
from typing import Any, Callable

import yaml

from .tool_tcp_config import CoordinatesFileError, read_arm_tools, write_tool_xyz
from .tool_tcp_solver import Thresholds, solve_tcp

ARMS = ("l", "m", "r")
RESTART_NEEDED = ["pose6d_perception", "web_control 3D 视图（刷新模型清单需重启 web_control）"]

FlangeReader = Callable[[str], dict]
ToolReloader = Callable[[str, str], dict]


class ToolCalibrationError(ValueError):
    """Invalid request (HTTP 400)."""


class ToolCalibrationUnavailable(RuntimeError):
    """The driver could not answer (HTTP 503)."""


@dataclass(frozen=True)
class ToolCalibrationConfig:
    coordinates_file: Path
    backup_dir: Path
    thresholds: Thresholds
    flange_timeout_sec: float
    reload_timeout_sec: float


def _positive(section: dict, key: str, default: float) -> float:
    value = section.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"tool_calibration.{key} must be finite and positive")
    return float(value)


def load_tool_calibration_config(web_config_file: str | Path, coordinates_file: str | Path) -> ToolCalibrationConfig | None:
    path = Path(web_config_file).resolve()
    with path.open(encoding="utf-8") as stream:
        document = yaml.safe_load(stream) or {}
    section = document.get("tool_calibration", {})
    if not isinstance(section, dict):
        raise ValueError("tool_calibration must be a mapping")
    if section.get("enabled", False) is not True:
        return None
    backup_dir = section.get("backup_dir", "ros/.backups")
    if not isinstance(backup_dir, str) or not backup_dir:
        raise ValueError("tool_calibration.backup_dir must be a path")
    thresholds = Thresholds(
        min_samples=int(_positive(section, "min_samples", 4)),
        max_rms_mm=_positive(section, "max_rms_mm", 1.0),
        max_condition=_positive(section, "max_condition", 20.0),
        max_delta_m=_positive(section, "max_delta_m", 0.05),
    )
    return ToolCalibrationConfig(
        coordinates_file=Path(coordinates_file).resolve(),
        backup_dir=path.parent.parent / backup_dir,
        thresholds=thresholds,
        flange_timeout_sec=_positive(section, "flange_timeout_sec", 2.0),
        reload_timeout_sec=_positive(section, "reload_timeout_sec", 10.0),
    )


@dataclass
class _Sample:
    time: str
    joints_deg: list[float]
    position_m: list[float]
    quaternion_wxyz: list[float]
    active_tool: str
    excluded: bool = False


@dataclass
class _Session:
    tool: str | None = None
    samples: list[_Sample] = field(default_factory=list)


class ToolCalibrationStore:
    def __init__(self, config: ToolCalibrationConfig, flange_reader: FlangeReader, tool_reloader: ToolReloader,
                 clock: Callable[[], datetime] = datetime.now) -> None:
        self.config = config
        self._read_flange = flange_reader
        self._reload_tool = tool_reloader
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions = {arm: _Session() for arm in ARMS}

    # -- public API -------------------------------------------------------------------------
    def state(self, arm: Any) -> dict[str, Any]:
        with self._lock:
            return self._state(self._arm(arm))

    def select(self, arm: Any, tool: Any) -> dict[str, Any]:
        with self._lock:
            arm = self._arm(arm)
            self._select(arm, self._tool(arm, tool))
            return self._state(arm)

    def sample(self, arm: Any, tool: Any) -> dict[str, Any]:
        with self._lock:
            arm = self._arm(arm)
            self._select(arm, self._tool(arm, tool))
            reply = self._read_flange(arm)
            if not reply.get("success"):
                raise ToolCalibrationUnavailable(
                    f"flange pose unavailable (API2 {reply.get('api2_status')}): {reply.get('message', '')}")
            self._sessions[arm].samples.append(_Sample(
                time=self._clock().isoformat(timespec="seconds"),
                joints_deg=[float(v) for v in reply.get("joints_deg", [])],
                position_m=[float(v) for v in reply["position_m"]],
                quaternion_wxyz=[float(v) for v in reply["quaternion_wxyz"]],
                active_tool=str(reply.get("active_tool", "")),
            ))
            return self._state(arm)

    def set_excluded(self, arm: Any, index: Any, excluded: Any) -> dict[str, Any]:
        with self._lock:
            arm = self._arm(arm)
            self._sessions[arm].samples[self._index(arm, index)].excluded = excluded is True
            return self._state(arm)

    def delete(self, arm: Any, index: Any) -> dict[str, Any]:
        with self._lock:
            arm = self._arm(arm)
            if index is None:
                self._sessions[arm].samples.clear()
            else:
                del self._sessions[arm].samples[self._index(arm, index)]
            return self._state(arm)

    def apply(self, arm: Any, tool: Any, expected_sha: Any) -> dict[str, Any]:
        with self._lock:
            arm = self._arm(arm)
            tool = self._tool(arm, tool)
            if self._session_tool(arm) != tool:
                raise ToolCalibrationError(f"the samples belong to tool {self._session_tool(arm)}, not {tool}")
            if not isinstance(expected_sha, str):
                raise ToolCalibrationError("expected_sha is required")
            solution = self._solve(arm, tool)
            if not solution["applicable"]:
                failed = [name for name, check in solution["checks"].items() if not check["ok"]]
                raise ToolCalibrationError(f"calibration gates not met: {', '.join(failed)}")
            valid = [sample for sample in self._sessions[arm].samples if not sample.excluded]
            note = f"rms {solution['rms_mm']:.2f} mm n={len(valid)}"
            write = write_tool_xyz(self.config.coordinates_file, arm, tool, solution["xyz_m"], expected_sha,
                                   self.config.backup_dir, note, self._clock())
            reload = self._reload_tool(arm, tool)
            return {"state": self._state(arm), "write": write, "reload": reload, "restart_needed": RESTART_NEEDED}

    def reload(self, arm: Any, tool: Any) -> dict[str, Any]:
        with self._lock:
            arm = self._arm(arm)
            tool = self._tool(arm, tool)
            reload = self._reload_tool(arm, tool)
            return {"state": self._state(arm), "reload": reload, "restart_needed": RESTART_NEEDED}

    # -- helpers --------------------------------------------------------------------------
    @staticmethod
    def _arm(arm: Any) -> str:
        if arm not in ARMS:
            raise ToolCalibrationError("arm must be l, m or r")
        return arm

    def _tools(self, arm: str):
        try:
            return read_arm_tools(self.config.coordinates_file, arm)
        except CoordinatesFileError as error:
            raise ToolCalibrationUnavailable(str(error)) from error

    def _tool(self, arm: str, tool: Any) -> str:
        if not isinstance(tool, str) or tool not in self._tools(arm).tools:
            raise ToolCalibrationError(f"unknown tool for arm {arm}: {tool}")
        return tool

    def _session_tool(self, arm: str) -> str:
        return self._sessions[arm].tool or self._tools(arm).default_tool

    def _select(self, arm: str, tool: str) -> None:
        session = self._sessions[arm]
        if self._session_tool(arm) != tool:
            session.samples.clear()
        session.tool = tool

    def _index(self, arm: str, index: Any) -> int:
        samples = self._sessions[arm].samples
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(samples):
            raise ToolCalibrationError("sample index is out of range")
        return index

    def _solve(self, arm: str, tool: str) -> dict[str, Any]:
        current = self._tools(arm).tools[tool]
        valid = [sample for sample in self._sessions[arm].samples if not sample.excluded]
        return solve_tcp([(s.position_m, s.quaternion_wxyz) for s in valid], current.xyz_m, self.config.thresholds)

    def _state(self, arm: str) -> dict[str, Any]:
        arm_tools = self._tools(arm)
        tool = self._session_tool(arm)
        solution = self._solve(arm, tool)
        residuals = iter(solution["residuals_mm"])
        samples = []
        for index, sample in enumerate(self._sessions[arm].samples):
            residual = None if sample.excluded or not solution["solved"] else next(residuals)
            samples.append({"index": index, **asdict(sample), "residual_mm": residual})
        current = arm_tools.tools[tool]
        return {
            "arm": arm, "tools": sorted(arm_tools.tools), "default_tool": arm_tools.default_tool, "tool": tool,
            "current": {"xyz_m": list(current.xyz_m), "quaternion_wxyz": list(current.quaternion_wxyz)},
            "sha": arm_tools.sha, "samples": samples, "solution": solution,
            "thresholds": asdict(self.config.thresholds), "restart_needed": RESTART_NEEDED,
        }
```

- [ ] **Step 5: 运行，确认通过**

Run: `PYTHONPATH=src/driver/realman_web_control $PY -m pytest -q src/driver/realman_web_control/test/test_tool_tcp_calibration.py`
Expected: 8 passed

- [ ] **Step 6: 提交**

```bash
git add config/ros/realman_web_control.yaml src/driver/realman_web_control/realman_web_control/tool_tcp_calibration.py src/driver/realman_web_control/test/test_tool_tcp_calibration.py
git commit -m "feat(web-control): tool calibration sessions and apply flow"
```

---

### Task 8: 服务客户端封装、HTTP 路由与节点接线

**Files:**
- Create: `src/driver/realman_web_control/realman_web_control/tool_calibration_ros.py`
- Modify: `src/driver/realman_web_control/realman_web_control/web_server.py`
- Modify: `src/driver/realman_web_control/realman_web_control/web_control_node.py`
- Test: `src/driver/realman_web_control/test/test_tool_calibration_ros.py`、`src/driver/realman_web_control/test/test_tool_calib_api.py`

**Interfaces:**
- Consumes: Task 7 的 `ToolCalibrationStore`、`ToolCalibrationError`、`ToolCalibrationUnavailable`、`load_tool_calibration_config`；Task 6 的 `CoordinatesConflict`、`CoordinatesFileError`；Task 1 的 srv。
- Produces:
  - `ToolCalibrationRos(flange_clients: dict[str, Any], flange_request: Callable[[], Any], reload_clients: dict[str, Any], reload_request: Callable[[], Any], flange_timeout_sec: float, reload_timeout_sec: float)`，方法 `read_flange(arm) -> dict`、`reload_tool(arm, tool) -> dict`（形状见 Task 7 的 `FlangeReader` / `ToolReloader`）。
  - `WebControlServer(..., tool_calibration_store: Any = None)`；路由 `GET /api/tool-calib/state?arm=`、`POST /api/tool-calib/{select,sample,exclude,delete,apply,reload}`。

- [ ] **Step 1: 写客户端封装的失败测试**

`test_tool_calibration_ros.py`：

```python
from types import SimpleNamespace

from realman_web_control.tool_calibration_ros import ToolCalibrationRos


class Future:
    def __init__(self, result):
        self._result = result

    def add_done_callback(self, callback):
        callback(self)

    def result(self):
        return self._result

    def done(self):
        return True


class Client:
    def __init__(self, response, ready=True):
        self.response = response
        self.ready = ready
        self.requests = []

    def service_is_ready(self):
        return self.ready

    def call_async(self, request):
        self.requests.append(request)
        return Future(self.response)


def _ros(flange, reload):
    return ToolCalibrationRos({"l": flange}, SimpleNamespace, {"l": reload}, SimpleNamespace, 0.1, 0.1)


def test_read_flange_converts_response():
    response = SimpleNamespace(success=True, api2_status=0, current_joint_degrees=[1, 2, 3, 4, 5, 6],
                               flange_position_m=[0.1, 0.2, 0.3], flange_quaternion_wxyz=[1, 0, 0, 0],
                               active_tool="tcpgrip", active_tool_xyz_m=[0, 0, 0.25], message="ok")
    result = _ros(Client(response), Client(None)).read_flange("l")
    assert result == {"success": True, "api2_status": 0, "joints_deg": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
                      "position_m": [0.1, 0.2, 0.3], "quaternion_wxyz": [1.0, 0.0, 0.0, 0.0],
                      "active_tool": "tcpgrip", "active_tool_xyz_m": [0.0, 0.0, 0.25], "message": "ok"}


def test_reload_sends_tool_name():
    reload = Client(SimpleNamespace(success=True, api2_status=0, active_name="tcpgrip",
                                    applied_xyz_m=[0, 0, 0.231], message="matched"))
    result = _ros(Client(None), reload).reload_tool("l", "tcpgrip")
    assert reload.requests[0].name == "tcpgrip"
    assert result["success"] and result["applied_xyz_m"] == [0.0, 0.0, 0.231]


def test_unready_or_unknown_service_fails_closed():
    assert not _ros(Client(None, ready=False), Client(None)).read_flange("l")["success"]
    assert "not available" in _ros(Client(None), Client(None)).read_flange("m")["message"]
```

- [ ] **Step 2: 写路由的失败测试**

`test_tool_calib_api.py`：

```python
import asyncio
import json

import pytest
from aiohttp import web

from realman_web_control.tool_tcp_calibration import ToolCalibrationError, ToolCalibrationUnavailable
from realman_web_control.tool_tcp_config import CoordinatesConflict
from realman_web_control.web_server import WebControlServer, WebServerConfig


class FakeLogger:
    def __init__(self):
        self.lines = []

    def error(self, message):
        self.lines.append(message)

    def warning(self, message):
        self.lines.append(message)


class FakeRequest:
    def __init__(self, body=None, origin=None, query=None):
        self.headers = {"Origin": origin} if origin else {}
        self.scheme = "http"
        self.host = "robot:8765"
        self.remote = "10.0.0.9"
        self.query = query or {}
        self._body = body

    async def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class FakeStore:
    def __init__(self):
        self.calls = []
        self.raise_error = None

    def _record(self, name, *args):
        self.calls.append((name, *args))
        if self.raise_error is not None:
            raise self.raise_error
        return {"call": name}

    def state(self, arm):
        return self._record("state", arm)

    def select(self, arm, tool):
        return self._record("select", arm, tool)

    def sample(self, arm, tool):
        return self._record("sample", arm, tool)

    def set_excluded(self, arm, index, excluded):
        return self._record("set_excluded", arm, index, excluded)

    def delete(self, arm, index):
        return self._record("delete", arm, index)

    def apply(self, arm, tool, expected_sha):
        result = self._record("apply", arm, tool, expected_sha)
        return {**result, "write": {"before": [0, 0, 0.25], "after": [0, 0, 0.231]},
                "reload": {"success": False, "message": "busy"}}

    def reload(self, arm, tool):
        return self._record("reload", arm, tool)


def _server(tmp_path, store):
    config = WebServerConfig(
        bind_host="127.0.0.1", port=8765, allowed_origins=("same-origin",), max_clients=8,
        max_message_bytes=65536, discovery_period_sec=1.0, web_override_timeout_sec=5.0,
    )
    return WebControlServer(
        config=config, manifest={}, static_root=tmp_path, description_root=tmp_path,
        calibration_config_file=tmp_path / "c.yaml", calibration_log_root=tmp_path,
        on_command=lambda *_: None, on_client_connected=None, logger=FakeLogger(),
        tool_calibration_store=store,
    )


def body(response):
    return json.loads(response.text)


def test_state_and_posts_reach_the_store(tmp_path):
    store = FakeStore()
    server = _server(tmp_path, store)
    assert body(asyncio.run(server._tool_calib_state(FakeRequest(query={"arm": "l"})))) == {"call": "state"}
    asyncio.run(server._tool_calib_select(FakeRequest({"arm": "l", "tool": "tcpgrip"})))
    asyncio.run(server._tool_calib_sample(FakeRequest({"arm": "l", "tool": "tcpgrip"})))
    asyncio.run(server._tool_calib_exclude(FakeRequest({"arm": "l", "index": 2, "excluded": True})))
    asyncio.run(server._tool_calib_delete(FakeRequest({"arm": "l", "index": None})))
    applied = body(asyncio.run(server._tool_calib_apply(FakeRequest({"arm": "l", "tool": "tcpgrip", "expected_sha": "s"}))))
    asyncio.run(server._tool_calib_reload(FakeRequest({"arm": "l", "tool": "tcpgrip"})))
    assert [call[0] for call in store.calls] == ["state", "select", "sample", "set_excluded", "delete", "apply", "reload"]
    assert store.calls[3] == ("set_excluded", "l", 2, True)
    assert applied["reload"]["success"] is False
    assert any("Tool calibration apply" in line for line in server.logger.lines)


def test_cross_origin_post_is_forbidden(tmp_path):
    server = _server(tmp_path, FakeStore())
    with pytest.raises(web.HTTPForbidden):
        asyncio.run(server._tool_calib_sample(FakeRequest({"arm": "l", "tool": "tcpgrip"}, "http://evil.example")))


@pytest.mark.parametrize("error, status", [
    (ToolCalibrationError("bad"), 400),
    (CoordinatesConflict("changed"), 409),
    (ToolCalibrationUnavailable("driver"), 503),
])
def test_errors_map_to_status(tmp_path, error, status):
    store = FakeStore()
    store.raise_error = error
    response = asyncio.run(_server(tmp_path, store)._tool_calib_sample(FakeRequest({"arm": "l", "tool": "t"})))
    assert response.status == status and body(response)["error"]


def test_disabled_store_is_not_found(tmp_path):
    with pytest.raises(web.HTTPNotFound):
        asyncio.run(_server(tmp_path, None)._tool_calib_state(FakeRequest(query={"arm": "l"})))
```

- [ ] **Step 3: 运行，确认失败**

Run: `PYTHONPATH=src/driver/realman_web_control $PY -m pytest -q src/driver/realman_web_control/test/test_tool_calibration_ros.py src/driver/realman_web_control/test/test_tool_calib_api.py`
Expected: FAIL（`ModuleNotFoundError` 与 `TypeError: unexpected keyword argument 'tool_calibration_store'`）

- [ ] **Step 4: 实现 `tool_calibration_ros.py`**

```python
"""Blocking calls to /<arm>/coordinates/flange_pose and /<arm>/coordinates/reload_tool.

web_control_node creates the rclpy clients and hands them in; this module never imports
rclpy, so it is unit-testable with fakes. Calls run on aiohttp's worker threads
(asyncio.to_thread) while the node's MultiThreadedExecutor completes the futures.
"""

from __future__ import annotations

import contextlib
import threading
from typing import Any, Callable


def _floats(values: Any) -> list[float]:
    return [float(value) for value in values]


class ToolCalibrationRos:
    def __init__(self, flange_clients: dict[str, Any], flange_request: Callable[[], Any],
                 reload_clients: dict[str, Any], reload_request: Callable[[], Any],
                 flange_timeout_sec: float, reload_timeout_sec: float) -> None:
        self._flange_clients = dict(flange_clients)
        self._flange_request = flange_request
        self._reload_clients = dict(reload_clients)
        self._reload_request = reload_request
        self._flange_timeout = float(flange_timeout_sec)
        self._reload_timeout = float(reload_timeout_sec)

    @staticmethod
    def _call(client: Any, request: Any, timeout: float) -> tuple[Any, str]:
        if client is None or not client.service_is_ready():
            return None, "service not available"
        done = threading.Event()
        future = client.call_async(request)
        future.add_done_callback(lambda _future: done.set())
        if not done.wait(timeout):
            remove = getattr(client, "remove_pending_request", None)
            if remove is not None:
                with contextlib.suppress(Exception):
                    remove(future)
            return None, f"service call timed out after {timeout:g} s"
        try:
            return future.result(), ""
        except Exception as error:  # noqa: BLE001 - reported to the page as a failure
            return None, f"service call failed: {error}"

    def read_flange(self, arm: str) -> dict[str, Any]:
        response, error = self._call(self._flange_clients.get(arm), self._flange_request(), self._flange_timeout)
        if response is None:
            return {"success": False, "api2_status": -1, "message": f"/{arm}/coordinates/flange_pose: {error}"}
        return {
            "success": bool(response.success), "api2_status": int(response.api2_status),
            "joints_deg": _floats(response.current_joint_degrees),
            "position_m": _floats(response.flange_position_m),
            "quaternion_wxyz": _floats(response.flange_quaternion_wxyz),
            "active_tool": str(response.active_tool), "active_tool_xyz_m": _floats(response.active_tool_xyz_m),
            "message": str(response.message),
        }

    def reload_tool(self, arm: str, tool: str) -> dict[str, Any]:
        request = self._reload_request()
        request.name = tool
        response, error = self._call(self._reload_clients.get(arm), request, self._reload_timeout)
        if response is None:
            return {"success": False, "api2_status": -1, "active_name": "", "applied_xyz_m": [],
                    "message": f"/{arm}/coordinates/reload_tool: {error}"}
        return {
            "success": bool(response.success), "api2_status": int(response.api2_status),
            "active_name": str(response.active_name), "applied_xyz_m": _floats(response.applied_xyz_m),
            "message": str(response.message),
        }
```

- [ ] **Step 5: 在 `web_server.py` 加路由**

1. 顶部导入（`from .param_tuning import ...` 之后）：

```python
from .tool_tcp_calibration import ToolCalibrationError, ToolCalibrationUnavailable
from .tool_tcp_config import CoordinatesConflict, CoordinatesFileError
```

2. `WebControlServer.__init__` 参数表在 `link_reader: ... = None,` 之后加 `tool_calibration_store: Any = None,`，方法体在 `self.link_reader = link_reader` 之后加：

```python
        # /tool-calib.html sessions (tool_tcp_calibration.ToolCalibrationStore); None disables the page API.
        self.tool_calibration_store = tool_calibration_store
```

3. `_start_async` 里 `app.router.add_post("/api/params/pending/clear", ...)` 之后加：

```python
        app.router.add_get("/api/tool-calib/state", self._tool_calib_state)
        app.router.add_post("/api/tool-calib/select", self._tool_calib_select)
        app.router.add_post("/api/tool-calib/sample", self._tool_calib_sample)
        app.router.add_post("/api/tool-calib/exclude", self._tool_calib_exclude)
        app.router.add_post("/api/tool-calib/delete", self._tool_calib_delete)
        app.router.add_post("/api/tool-calib/apply", self._tool_calib_apply)
        app.router.add_post("/api/tool-calib/reload", self._tool_calib_reload)
```

4. 在 `_params_pending_clear` 方法之后加：

```python
    def _tool_calib_store_or_raise(self) -> Any:
        from aiohttp import web

        if self.tool_calibration_store is None:
            raise web.HTTPNotFound(text="tool calibration is disabled")
        return self.tool_calibration_store

    async def _tool_calib_body(self, request: Any) -> tuple[Any, dict[str, Any]]:
        from aiohttp import web

        if not self._origin_allowed(request):
            raise web.HTTPForbidden(text="origin is not allowed")
        store = self._tool_calib_store_or_raise()
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="request body must be a JSON object")
        return store, body

    async def _tool_calib_run(self, call: Callable[[], dict[str, Any]]) -> Any:
        from aiohttp import web

        try:
            result = await asyncio.to_thread(call)
        except ToolCalibrationError as error:
            return web.json_response({"error": str(error)}, status=400)
        except CoordinatesConflict as error:
            return web.json_response({"error": str(error)}, status=409)
        except (ToolCalibrationUnavailable, CoordinatesFileError) as error:
            return web.json_response({"error": str(error)}, status=503)
        except OSError as error:
            self.logger.error(f"Tool calibration file write failed: {error}")
            return web.json_response({"error": f"file write failed: {error}"}, status=500)
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def _tool_calib_state(self, request: Any) -> Any:
        store = self._tool_calib_store_or_raise()
        arm = request.query.get("arm", "")
        return await self._tool_calib_run(lambda: store.state(arm))

    async def _tool_calib_select(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.select(body.get("arm"), body.get("tool")))

    async def _tool_calib_sample(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.sample(body.get("arm"), body.get("tool")))

    async def _tool_calib_exclude(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(
            lambda: store.set_excluded(body.get("arm"), body.get("index"), body.get("excluded")))

    async def _tool_calib_delete(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.delete(body.get("arm"), body.get("index")))

    async def _tool_calib_apply(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        response = await self._tool_calib_run(
            lambda: store.apply(body.get("arm"), body.get("tool"), body.get("expected_sha")))
        if response.status == 200:
            result = json.loads(response.text)
            log = getattr(self.logger, "warning", None) or self.logger.error
            log(f"Tool calibration apply {body.get('arm')}/{body.get('tool')} from {request.remote}: "
                f"{result.get('write', {}).get('before')} -> {result.get('write', {}).get('after')}, "
                f"reload={result.get('reload', {}).get('success')}")
        return response

    async def _tool_calib_reload(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.reload(body.get("arm"), body.get("tool")))
```

`web_server.py` 若还没有 `import json`，在顶部 import 区加上。

- [ ] **Step 6: 运行两个测试文件，确认通过**

Run: `PYTHONPATH=src/driver/realman_web_control $PY -m pytest -q src/driver/realman_web_control/test/test_tool_calibration_ros.py src/driver/realman_web_control/test/test_tool_calib_api.py`
Expected: 全部 PASS

- [ ] **Step 7: 节点接线**

`web_control_node.py`：

1. `from realman_msgs.srv import (...)` 里按字母序加 `GetFlangePose`、`ReloadToolFrame`。
2. 本地导入区（`from .pika_switch import ...` 之后）加：

```python
from .tool_calibration_ros import ToolCalibrationRos
from .tool_tcp_calibration import ToolCalibrationStore, load_tool_calibration_config
```

3. 在 `self._server = WebControlServer(` 之前加：

```python
        tool_calibration_store = None
        tool_calibration_config = load_tool_calibration_config(web_config_file, coordinates_file)
        if tool_calibration_config is not None:
            tool_calibration_ros = ToolCalibrationRos(
                {
                    arm: self.create_client(
                        GetFlangePose, f"/{arm}/coordinates/flange_pose", callback_group=self._callback_group,
                    )
                    for arm in ARMS
                },
                GetFlangePose.Request,
                {
                    arm: self.create_client(
                        ReloadToolFrame, f"/{arm}/coordinates/reload_tool", callback_group=self._callback_group,
                    )
                    for arm in ARMS
                },
                ReloadToolFrame.Request,
                tool_calibration_config.flange_timeout_sec,
                tool_calibration_config.reload_timeout_sec,
            )
            tool_calibration_store = ToolCalibrationStore(
                tool_calibration_config, tool_calibration_ros.read_flange, tool_calibration_ros.reload_tool,
            )
```

4. `WebControlServer(...)` 调用里 `link_reader=self._link_snapshot,` 之后加：

```python
            tool_calibration_store=tool_calibration_store,
```

- [ ] **Step 8: 跑 web_control 全部纯 Python 测试**

Run: `PYTHONPATH=src/driver/realman_web_control $PY -m pytest -q src/driver/realman_web_control/test`
Expected: 新测试全部 PASS；需要 rclpy 的旧测试会被 skip 或报 ImportError（与改动前一致即可，用 `git stash` 对照一次基线确认）。

- [ ] **Step 9: 提交**

```bash
git add src/driver/realman_web_control
git commit -m "feat(web-control): tool calibration HTTP API and driver service clients"
```

---

### Task 9: `/tool-calib.html` 页面

**Files:**
- Create: `src/driver/realman_web_control/web/tool-calib.html`
- Create: `src/driver/realman_web_control/web/src/tool_calib.ts`
- Create: `src/driver/realman_web_control/web/src/tool_calib.css`
- Modify: `config/web-control/vite.config.mjs`（`input` 加 `"tool-calib"`）
- Modify: `src/driver/realman_web_control/web/src/main.ts`（顶栏 `参数调试` 链接之后）、`params.ts`、`calibration.ts`（`top-actions` 内）
- Test: `website/tests/web-control/tool-calib.spec.ts`
- Regenerate: `src/driver/realman_web_control/realman_web_control/static/**`

**Interfaces:**
- Consumes: Task 8 的 HTTP 接口与 Task 7 的 State / apply 返回形状。

- [ ] **Step 1: 写失败的 Playwright 测试**

`website/tests/web-control/tool-calib.spec.ts`：

```ts
import { expect, test } from "@playwright/test";

function check(ok: boolean, value: number, limit: number) { return { ok, value, limit }; }

function state(applicable: boolean, samples = 6) {
  return {
    arm: "r", tools: ["tcpgrip"], default_tool: "tcpgrip", tool: "tcpgrip",
    current: { xyz_m: [0, 0, 0.25], quaternion_wxyz: [1, 0, 0, 0] }, sha: "sha-1",
    samples: Array.from({ length: samples }, (_, index) => ({
      index, time: `2026-12-15T09:00:0${index}`, joints_deg: [0, 10, 20, 30, 40, 50],
      position_m: [0.4, 0.1, 0.4], quaternion_wxyz: [1, 0, 0, 0], active_tool: "tcpgrip",
      excluded: false, residual_mm: index === 2 ? 3.2 : 0.2,
    })),
    solution: {
      solved: true, applicable,
      checks: { min_samples: check(true, samples, 4), rms_mm: check(applicable, applicable ? 0.3 : 1.4, 1),
        condition: check(true, 7.1, 20), delta_m: check(true, 0.019, 0.05) },
      xyz_m: [0.002, -0.001, 0.231], tip_base_m: [0.4, 0.1, 0.2], delta_m: [0.002, -0.001, -0.019],
      residuals_mm: [], rms_mm: applicable ? 0.3 : 1.4, max_mm: 3.2, condition: 7.1, max_rotation_spread_deg: 48,
    },
    thresholds: { min_samples: 4, max_rms_mm: 1, max_condition: 20, max_delta_m: 0.05 },
    restart_needed: ["pose6d_perception"],
  };
}

test("blocks apply until the gates pass, then writes and reloads", async ({ page }) => {
  let current = state(false);
  const posts: Array<{ url: string; body: any }> = [];
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/exclude", async (route: any) => {
    posts.push({ url: "exclude", body: route.request().postDataJSON() });
    current = state(true, 6);
    await route.fulfill({ json: current });
  });
  await page.route("**/api/tool-calib/apply", async (route: any) => {
    posts.push({ url: "apply", body: route.request().postDataJSON() });
    await route.fulfill({ json: { state: current, write: { before: [0, 0, 0.25], after: [0.002, -0.001, 0.231],
      backup: "/x/.backups/realman_coordinates.yaml.20261215_090010", sha: "sha-2" },
      reload: { success: true, api2_status: 0, active_name: "tcpgrip", applied_xyz_m: [0.002, -0.001, 0.231], message: "ok" },
      restart_needed: ["pose6d_perception"] } });
  });

  await page.goto("/tool-calib.html?arm=r");
  await expect(page.locator("#solution-xyz")).toContainText("231.0");
  await expect(page.locator("#apply")).toBeDisabled();
  await expect(page.locator("[data-check='rms_mm']")).toHaveClass(/fail/);

  await page.locator("[data-exclude='2']").check();
  await expect(page.locator("#apply")).toBeEnabled();
  expect(posts[0]).toEqual({ url: "exclude", body: { arm: "r", index: 2, excluded: true } });

  await page.locator("#apply").click();
  await expect(page.locator("#confirm-dialog")).toBeVisible();
  await expect(page.locator("#confirm-dialog")).toContainText("250.0");
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#message")).toContainText("已写入");
  await expect(page.locator("#message")).toContainText("控制器已生效");
  await expect(page.locator("#message")).toContainText("pose6d_perception");
  expect(posts[1]).toEqual({ url: "apply", body: { arm: "r", tool: "tcpgrip", expected_sha: "sha-1" } });
});

test("shows a retry button when the controller did not take the new value", async ({ page }) => {
  const current = state(true);
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/apply", (route: any) => route.fulfill({ json: { state: current,
    write: { before: [0, 0, 0.25], after: [0.002, -0.001, 0.231], backup: "b", sha: "sha-2" },
    reload: { success: false, api2_status: -1, active_name: "", applied_xyz_m: [], message: "arm r is busy; tool reload refused" },
    restart_needed: [] } }));
  await page.goto("/tool-calib.html?arm=r");
  await page.locator("#apply").click();
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#message")).toContainText("控制器未生效");
  await expect(page.locator("#reload")).toBeVisible();
});
```

- [ ] **Step 2: 运行，确认失败**

Run: `cd website && npx playwright test --config ../config/web-control/playwright.config.mjs tool-calib`
Expected: FAIL（页面 404 / 找不到 `#solution-xyz`）。Mac 上需设 `PLAYWRIGHT_CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"`。

- [ ] **Step 3: 新建 HTML 与 Vite 入口**

`src/driver/realman_web_control/web/tool-calib.html`：

```html
<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <meta name="theme-color" content="#eef1f6" />
    <link rel="icon" type="image/svg+xml" href="/favicon.svg" />
    <title>RealMan 工具坐标系标定</title>
  </head>
  <body>
    <div id="app"></div>
    <script type="module" src="/src/tool_calib.ts"></script>
  </body>
</html>
```

`config/web-control/vite.config.mjs` 的 `input` 加一行：

```js
        "tool-calib": resolve(webDirectory, "tool-calib.html"),
```

- [ ] **Step 4: 实现 `tool_calib.ts`**

```ts
import "./theme.css";
import "./tool_calib.css";
import { ARM_ICON_SVG } from "./arm_icon";

// /tool-calib.html: touch one fixed point with the tool tip in several orientations, solve the
// tool offset, write it to config/ros/realman_coordinates.yaml and have the driver reload it.

type Check = { ok: boolean; value: number | null; limit: number };
type Solution = {
  solved: boolean; applicable: boolean; checks: Record<string, Check>; residuals_mm: number[];
  xyz_m?: number[]; tip_base_m?: number[]; delta_m?: number[]; rms_mm?: number; max_mm?: number;
  condition?: number | null; max_rotation_spread_deg?: number;
};
type Sample = {
  index: number; time: string; joints_deg: number[]; position_m: number[]; quaternion_wxyz: number[];
  active_tool: string; excluded: boolean; residual_mm: number | null;
};
type State = {
  arm: string; tools: string[]; default_tool: string; tool: string;
  current: { xyz_m: number[]; quaternion_wxyz: number[] }; sha: string; samples: Sample[]; solution: Solution;
  thresholds: Record<string, number>; restart_needed: string[];
};
type Reload = { success: boolean; api2_status: number; active_name: string; applied_xyz_m: number[]; message: string };
type ApplyResult = { state: State; write: { before: number[]; after: number[]; backup: string; sha: string };
  reload: Reload; restart_needed: string[] };

const CHECK_LABELS: Record<string, string> = {
  min_samples: "有效样本数", rms_mm: "残差 RMS (mm)", condition: "姿态条件数", delta_m: "与现值差 (m)",
};
const ARMS = ["l", "m", "r"];

const app = document.querySelector<HTMLDivElement>("#app")!;
app.innerHTML = `
  <header class="topbar">
    <div class="brand"><span class="brand-mark">${ARM_ICON_SVG}</span><div><span class="eyebrow">REALMAN / TOOL TCP</span><h1>工具坐标系标定</h1><p>多点碰尖 · 最小二乘 · 写入配置并立即生效</p></div></div>
    <div class="top-actions"><a href="/" class="button ghost">运动控制</a><a href="/calibration.html" class="button ghost">相机标定</a><a href="/params.html" class="button ghost">参数调试</a></div>
  </header>
  <main class="tc-main">
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">TARGET</span><h2>选择臂与工具</h2></div><span id="sha" class="muted mono"></span></div>
      <div class="tc-row">
        <label>臂<select id="arm">${ARMS.map((arm) => `<option value="${arm}">${arm}</option>`).join("")}</select></label>
        <label>工具<select id="tool"></select></label>
        <div class="tc-current">当前 xyz (mm)：<strong id="current-xyz" class="mono">—</strong></div>
      </div>
      <p class="hint">尖点固定不动；每个姿态只靠关节运动改变、尖端始终贴住尖点；姿态间转角尽量 ≥ 30°，至少 4 个点，建议 6 个以上。样本只保存在 web_control 进程内，重启即丢失。</p>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">SAMPLES</span><h2>采样</h2></div>
        <div class="tc-row"><button id="sample" class="button primary" type="button">采样当前位姿</button><button id="clear" class="button ghost" type="button">清空</button></div></div>
      <div class="tc-table-wrap"><table class="tc-table"><thead><tr><th>#</th><th>时间</th><th>关节角 (deg)</th><th>法兰位置 (mm)</th><th>残差 (mm)</th><th>排除</th><th></th></tr></thead><tbody id="samples"></tbody></table></div>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">SOLUTION</span><h2>求解结果</h2></div>
        <div class="tc-row"><button id="apply" class="button primary" type="button" disabled>应用</button><button id="reload" class="button ghost" type="button" hidden>重试生效</button></div></div>
      <dl class="tc-solution">
        <div><dt>新 xyz (mm)</dt><dd id="solution-xyz" class="mono">—</dd></div>
        <div><dt>与现值差 (mm)</dt><dd id="solution-delta" class="mono">—</dd></div>
        <div><dt>尖点 BASE (mm)</dt><dd id="solution-tip" class="mono">—</dd></div>
        <div><dt>最大残差 / 最大转角</dt><dd id="solution-spread" class="mono">—</dd></div>
      </dl>
      <ul id="checks" class="tc-checks"></ul>
      <div id="message" role="status" aria-live="polite"></div>
    </section>
  </main>
  <dialog id="confirm-dialog" class="confirm-dialog"><form method="dialog" class="tc-dialog">
    <h2>写入并生效？</h2><div id="confirm-body"></div>
    <div class="dialog-actions"><button class="button ghost" value="cancel">取消</button><button id="confirm-apply" class="button primary" value="apply">写入并生效</button></div>
  </form></dialog>`;

const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
const query = new URLSearchParams(location.search);
let arm = ARMS.includes(query.get("arm") || "") ? query.get("arm")! : "l";
let current: State | null = null;
let busy = false;

const mm = (values: number[] | undefined) => values ? values.map((value) => (value * 1000).toFixed(1)).join(", ") : "—";
const fmt = (value: number | null | undefined, digits = 2) => value === null || value === undefined ? "—" : value.toFixed(digits);

function showMessage(kind: "ok" | "error" | "warn", lines: string[]) {
  const box = $("#message");
  box.className = kind === "ok" ? "message" : kind === "warn" ? "notice" : "error";
  box.textContent = lines.join("\n");
}

async function call(path: string, body?: unknown): Promise<any> {
  const response = await fetch(path, body === undefined ? { cache: "no-store" } : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({ error: `HTTP ${response.status}` }));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

async function run(action: () => Promise<void>) {
  if (busy) return;
  busy = true;
  render();
  try { await action(); } catch (error) { showMessage("error", [String((error as Error).message || error)]); }
  busy = false;
  render();
}

function render() {
  const state = current;
  $<HTMLSelectElement>("#arm").value = arm;
  const toolSelect = $<HTMLSelectElement>("#tool");
  if (state) {
    toolSelect.innerHTML = state.tools.map((tool) => `<option value="${tool}">${tool}${tool === state.default_tool ? "（默认）" : ""}</option>`).join("");
    toolSelect.value = state.tool;
  }
  $("#current-xyz").textContent = state ? mm(state.current.xyz_m) : "—";
  $("#sha").textContent = state ? `yaml ${state.sha.slice(0, 8)}` : "";
  $("#samples").innerHTML = (state?.samples || []).map((sample) => `
    <tr class="${sample.excluded ? "excluded" : ""}">
      <td>${sample.index + 1}</td><td class="mono">${sample.time.slice(11)}</td>
      <td class="mono">${sample.joints_deg.map((value) => value.toFixed(1)).join(", ")}</td>
      <td class="mono">${mm(sample.position_m)}</td>
      <td class="mono ${sample.residual_mm !== null && state && sample.residual_mm > state.thresholds.max_rms_mm ? "bad" : ""}">${fmt(sample.residual_mm)}</td>
      <td><input type="checkbox" data-exclude="${sample.index}" ${sample.excluded ? "checked" : ""} ${busy ? "disabled" : ""} /></td>
      <td><button class="button ghost small" type="button" data-delete="${sample.index}" ${busy ? "disabled" : ""}>删除</button></td>
    </tr>`).join("") || `<tr><td colspan="7" class="muted">还没有样本</td></tr>`;
  const solution = state?.solution;
  $("#solution-xyz").textContent = solution?.solved ? mm(solution.xyz_m) : "—";
  $("#solution-delta").textContent = solution?.solved ? mm(solution.delta_m) : "—";
  $("#solution-tip").textContent = solution?.solved ? mm(solution.tip_base_m) : "—";
  $("#solution-spread").textContent = solution?.solved
    ? `${fmt(solution.max_mm)} mm / ${fmt(solution.max_rotation_spread_deg, 0)}°` : "—";
  $("#checks").innerHTML = Object.entries(solution?.checks || {}).map(([name, check]) => `
    <li data-check="${name}" class="${check.ok ? "pass" : "fail"}">${check.ok ? "✓" : "✗"} ${CHECK_LABELS[name] || name}：
      <span class="mono">${typeof check.value === "number" ? (Number.isInteger(check.value) ? check.value : check.value.toFixed(3)) : "∞"}</span>
      <span class="muted">（${name === "min_samples" ? "≥" : "≤"} ${check.limit}）</span></li>`).join("");
  $<HTMLButtonElement>("#apply").disabled = busy || !solution?.applicable;
  $<HTMLButtonElement>("#sample").disabled = busy || !state;
  $<HTMLButtonElement>("#clear").disabled = busy || !state?.samples.length;
}

async function load() {
  current = await call(`/api/tool-calib/state?arm=${arm}`);
}

function confirmApply() {
  const state = current!;
  const solution = state.solution;
  $("#confirm-body").innerHTML = `<ul class="confirm-summary">
    <li>${state.arm} / ${state.tool}：<span class="mono">${mm(state.current.xyz_m)}</span> → <strong class="mono">${mm(solution.xyz_m)}</strong> mm</li>
    <li>RMS <span class="mono">${fmt(solution.rms_mm)}</span> mm，样本 ${solution.checks.min_samples.value} 个，条件数 <span class="mono">${fmt(solution.condition, 1)}</span></li>
    <li>写入前自动备份；写入后驱动立即重载该工具并回读校验。</li></ul>`;
  $<HTMLDialogElement>("#confirm-dialog").showModal();
}

function reportApply(result: ApplyResult) {
  current = result.state;
  const lines = [`已写入 realman_coordinates.yaml：${mm(result.write.before)} → ${mm(result.write.after)} mm（备份 ${result.write.backup}）`];
  const restart = result.restart_needed.length ? [`需要重启后才使用新值：${result.restart_needed.join("、")}`] : [];
  if (result.reload.success) {
    $("#reload").hidden = true;
    showMessage("ok", [...lines, `控制器已生效：${result.reload.active_name || "（该工具未被选中）"}`, ...restart]);
  } else {
    $("#reload").hidden = false;
    showMessage("warn", [...lines, `文件已保存，控制器未生效：${result.reload.message}（API2 ${result.reload.api2_status}）`, "停止运动后点“重试生效”，或重启驱动按文件恢复。", ...restart]);
  }
}

$<HTMLSelectElement>("#arm").addEventListener("change", (event) => run(async () => {
  arm = (event.target as HTMLSelectElement).value;
  history.replaceState(null, "", `?arm=${arm}`);
  $("#reload").hidden = true;
  $("#message").textContent = "";
  await load();
}));
$<HTMLSelectElement>("#tool").addEventListener("change", (event) => run(async () => {
  const tool = (event.target as HTMLSelectElement).value;
  if (current?.samples.length && !confirm("切换工具会清空本臂已有样本，继续？")) { render(); return; }
  current = await call("/api/tool-calib/select", { arm, tool });
}));
$("#sample").addEventListener("click", () => run(async () => {
  current = await call("/api/tool-calib/sample", { arm, tool: current!.tool });
  showMessage("ok", [`已采样第 ${current!.samples.length} 个点`]);
}));
$("#clear").addEventListener("click", () => run(async () => {
  if (!confirm("清空本臂全部样本？")) return;
  current = await call("/api/tool-calib/delete", { arm, index: null });
}));
$("#samples").addEventListener("change", (event) => {
  const input = event.target as HTMLInputElement;
  if (!input.dataset.exclude) return;
  run(async () => { current = await call("/api/tool-calib/exclude", { arm, index: Number(input.dataset.exclude), excluded: input.checked }); });
});
$("#samples").addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-delete]");
  if (!button) return;
  run(async () => { current = await call("/api/tool-calib/delete", { arm, index: Number(button.dataset.delete) }); });
});
$("#apply").addEventListener("click", confirmApply);
$<HTMLDialogElement>("#confirm-dialog").addEventListener("close", () => {
  if ($<HTMLDialogElement>("#confirm-dialog").returnValue !== "apply") return;
  run(async () => reportApply(await call("/api/tool-calib/apply", { arm, tool: current!.tool, expected_sha: current!.sha })));
});
$("#reload").addEventListener("click", () => run(async () => {
  const result = await call("/api/tool-calib/reload", { arm, tool: current!.tool });
  current = result.state;
  if (result.reload.success) { $("#reload").hidden = true; showMessage("ok", [`控制器已生效：${result.reload.active_name}`]); }
  else showMessage("warn", [`控制器仍未生效：${result.reload.message}`]);
}));

run(load);
```

- [ ] **Step 5: 实现 `tool_calib.css`**

```css
@import "./params.css";

.tc-main { display: grid; gap: 16px; max-width: 1280px; margin: 0 auto; padding: 20px clamp(16px, 3vw, 42px) 36px; }
.tc-row { display: flex; flex-wrap: wrap; gap: 10px 16px; align-items: center; }
.tc-row label { display: flex; gap: 8px; align-items: center; font-size: 13px; }
.tc-current { font-size: 13px; color: var(--text-2); }
.tc-table-wrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 12px; }
.tc-table { width: 100%; min-width: 760px; border-collapse: collapse; font-size: 12px; }
.tc-table th, .tc-table td { padding: 7px 10px; border-bottom: 1px solid var(--line); text-align: left; white-space: nowrap; }
.tc-table tr.excluded td { opacity: 0.45; }
.tc-table td.bad { color: var(--danger); font-weight: 700; }
.tc-solution { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; margin: 0 0 12px; }
.tc-solution div { padding: 10px 12px; border: 1px solid var(--line); border-radius: 10px; background: var(--card-sub); }
.tc-solution dt { color: var(--text-3); font-size: 11px; }
.tc-solution dd { margin: 4px 0 0; font-size: 15px; }
.tc-checks { display: grid; gap: 6px; margin: 0 0 12px; padding: 0; list-style: none; font-size: 13px; }
.tc-checks .pass { color: var(--ok); }
.tc-checks .fail { color: var(--danger); }
.tc-dialog { display: grid; gap: 14px; padding: 20px; }
.button.small { padding: 4px 10px; font-size: 11px; }
#message { white-space: pre-line; }
```

注：`params.css` 已定义 `.topbar`、`.panel`、`.panel-title`、`.status`、`.muted`、`.hint`、`.error`、`.message`、`.notice`、`.mono`、`.confirm-dialog`、`.confirm-summary`、`.dialog-actions`；若 `@import` 导致 `.params-main` 等无关规则有副作用，改为把用到的规则复制到本文件。

- [ ] **Step 6: 顶栏入口**

- `main.ts`：在 `<a href="/params.html" class="button ghost">参数调试</a>` 之后加 `<a href="/tool-calib.html" class="button ghost">工具标定</a>`。
- `params.ts`：`top-actions` 里 `相机标定` 链接之后加同一个链接。
- `calibration.ts`：`<a href="/" class="button ghost">返回控制界面</a>` 之后加同一个链接。

- [ ] **Step 7: 构建并跑 Playwright**

```bash
cd website && npm ci && npm run build:web-control
```

```bash
cd website && npx playwright test --config ../config/web-control/playwright.config.mjs tool-calib params
```

Expected: `tool-calib.spec.ts` 两个用例在 desktop 与 mobile 两个 project 下都 PASS；`params.spec.ts` 仍 PASS。

- [ ] **Step 8: 提交（含重新生成的 static）**

```bash
git add config/web-control/vite.config.mjs src/driver/realman_web_control/web src/driver/realman_web_control/realman_web_control/static website/tests/web-control/tool-calib.spec.ts
git commit -m "feat(web-control): /tool-calib.html tool TCP calibration page"
```

---

### Task 10: 开发手册

**Files:**
- Create: `website/docs/development/tool-tcp-calibration.md`
- Modify: `config/website/vitepress.config.mts`（"控制与输入" 组，`网页参数调试` 之后）
- Modify: `website/docs/development/index.md`（`网页参数调试` 那一行之后加一行）
- Modify: `website/docs/development/realman-driver-scaffold.md`（坐标系章节，`rm_update_tool_frame()` 段落之后）
- Modify: `website/tests/site.spec.ts`（两个路由列表都在 `"development/web-parameter-tuning",` 之后加 `"development/tool-tcp-calibration",`）

- [ ] **Step 1: 先加路由，确认站点测试失败**

改 `site.spec.ts` 两处后运行：

```bash
cd website && npm run build && npx playwright test --config ../config/website/playwright.config.mjs site
```

Expected: FAIL（新路由 404）。若 `config/website/` 下的 Playwright 配置名不同，以 `npm run test:e2e` 为准。

- [ ] **Step 2: 写文档页**

`website/docs/development/tool-tcp-calibration.md`：

````markdown
# 工具坐标系（TCP）标定

在 :8765 的 **工具标定** 页面（`/tool-calib.html`）用多点碰尖法标定某条臂某个工具的 TCP 位置，结果写回 `config/ros/realman_coordinates.yaml`，并让驱动立即重载该工具，无需重启。

只标位置：`pose.xyz_m` 会被改写；四元数、负载、质心、控制器坐标系名保持不变。

## 原理

每次采样，驱动返回法兰在 BASE 下的位姿 (Rᵢ, pᵢ)。驱动先做 FK，得到控制器**当前工具**的 TCP，再用控制器回读的当前工具值换算回法兰，所以采样与当前工具设置无关。尖端固定在同一点 P，工具偏移 t 满足：

```text
Rᵢ · t + pᵢ = P
```

把所有样本叠起来，最小二乘同时解出 t 与 P；每个样本的残差 ‖Rᵢt + pᵢ − P‖ 表示这一点贴合得好不好。

## 操作步骤

1. 在工作台上固定一个尖点（顶针、锥尖）。
2. 打开 `http://<机器人主机>:8765/tool-calib.html`，选臂与工具（默认是该臂的 `default_tool`）。
3. 用示教器、拖动示教或 :8765 点动，让工具尖端碰到尖点，点 **采样当前位姿**。
4. 换姿态再碰同一点、再采样。姿态之间转角尽量 ≥ 30°，并且绕不同的轴转；至少 4 个点，建议 6 个以上。
5. 看求解结果：残差明显偏大的点勾 **排除**，或删除后重采。
6. 四项检查全部通过后，点 **应用**，确认新旧值后写入。

## 应用门槛

| 项 | 默认 | 含义 |
| --- | --- | --- |
| 有效样本数 | ≥ 4 | 未排除的样本 |
| 残差 RMS | ≤ 1.0 mm | 贴合精度 |
| 姿态条件数 | ≤ 20 | 姿态分散度；10° 左右约 22，30° 左右约 7，只绕一个轴转会发散 |
| 与现值差 | ≤ 50 mm | 防止误操作；换了一个全新工具时，先手动把 yaml 改到大致值 |

阈值在 `config/ros/realman_web_control.yaml` 的 `tool_calibration:` 段。不提供强制应用。

## 应用之后

- 写入前，原文件备份到 `config/ros/.backups/realman_coordinates.yaml.<时间戳>`（不入库）。
- 被改写的那一行末尾带 `# tool-calib <时间> rms <x> mm n=<N>`。
- 驱动服务 `/<arm>/coordinates/reload_tool` 重新读文件，写入控制器（`rm_update_tool_frame`）；若该工具当前处于选中状态，就重新选中它，然后回读校验。
- 以下进程在启动时读取工具值，要重启才会用新值：`pose6d_perception`、web_control 的 3D 视图模型清单。

## 故障处理

| 现象 | 原因与处理 |
| --- | --- |
| 采样提示 flange pose unavailable | 驱动未连接或读不到关节；先在主页确认该臂在线 |
| “文件已保存，控制器未生效：busy” | 臂有运动 goal；停止运动后点 **重试生效** |
| “文件已保存，控制器未生效”且带 API2 码 | 控制器写入失败，运动已被阻止；重启该臂驱动，按文件重新同步 |
| 应用时报 changed since it was read | 别人或参数页刚改过这个文件；刷新页面后重新应用 |
| 与现值差总是约 250 mm | FK 返回的其实是法兰而不是 TCP；不要放宽门槛，先按下节核对换算 |

## 硬件核对（首次部署时做一次）

在同一个姿态下：`/<arm>/coordinates/flange_pose` 的位置，应等于 `/<arm>/get_current_pose`（BASE）的位置减去 R·tool_xyz，并与示教器显示的法兰坐标一致，误差 < 0.1 mm。

```bash
ros2 service call /r/coordinates/flange_pose realman_msgs/srv/GetFlangePose
ros2 service call /r/get_current_pose realman_msgs/srv/GetCurrentPose "{reference_type: 0, reference_name: base}"
```

## 代码位置

| 部分 | 文件 |
| --- | --- |
| 求解 | `src/driver/realman_web_control/realman_web_control/tool_tcp_solver.py` |
| yaml 按行写入 | `src/driver/realman_web_control/realman_web_control/tool_tcp_config.py` |
| 会话与应用 | `src/driver/realman_web_control/realman_web_control/tool_tcp_calibration.py` |
| 驱动重载 | `CoordinateManager.reload_tool`（`coordinate_manager.py`） |
| 法兰换算 | `src/driver/realman_robot_driver/realman_robot_driver/flange_pose.py` |
| 页面 | `src/driver/realman_web_control/web/src/tool_calib.ts` |
````

- [ ] **Step 3: 侧栏、索引、驱动页**

- `vitepress.config.mts`：`{ text: "网页参数调试", link: "/development/web-parameter-tuning" },` 之后加 `{ text: "工具坐标系标定", link: "/development/tool-tcp-calibration" },`。
- `index.md` 表格加一行：`| 在网页上标定工具 TCP 并写回配置 | [工具坐标系标定](./tool-tcp-calibration) | `config/ros/realman_coordinates.yaml`、`config/ros/realman_web_control.yaml` |`
- `realman-driver-scaffold.md` 的坐标系章节追加一段：

```markdown
运行时可以不重启地更新某个工具：`/<arm>/coordinates/reload_tool`（`realman_msgs/srv/ReloadToolFrame`）会重新读取 `realman_coordinates.yaml`，只替换这一个工具，写入控制器，若该工具处于选中状态就重新选中，然后回读。臂忙、文件坏或 `controller_name` 被改时直接拒绝，运动许可不变；控制器写入失败时会阻止运动。`/<arm>/coordinates/flange_pose`（`GetFlangePose`）返回法兰在 BASE 下的位姿：FK 得到当前工具的 TCP，再用控制器回读的工具值换算回法兰。两者都由[工具坐标系标定](./tool-tcp-calibration)页面使用。
```

- [ ] **Step 4: 跑站点测试**

```bash
cd website && npm run build && npm run test:e2e -- site
```

Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add website config/website
git commit -m "docs: tool TCP calibration page in the developer manual"
```

---

### Task 11: 全量回归与交付前检查

- [ ] **Step 1: 纯 Python 测试**

```bash
PYTHONPATH=src/driver/realman_robot_driver $PY -m pytest -q src/driver/realman_robot_driver/test/test_coordinate_manager.py src/driver/realman_robot_driver/test/test_flange_pose.py src/driver/realman_msgs/test
```

```bash
PYTHONPATH=src/driver/realman_web_control $PY -m pytest -q src/driver/realman_web_control/test
```

- [ ] **Step 2: 容器内完整驱动与 web_control 测试**

```bash
docker compose build realman_driver_test
```

```bash
docker compose run --rm --no-deps realman_driver_test bash -lc 'source /opt/ros/humble/setup.bash && source /opt/rm65_ws/install/setup.bash && cd /opt/rm65_ws && colcon test --packages-select realman_msgs realman_robot_driver realman_web_control && colcon test-result --verbose'
```

Expected: 0 failures。若 `realman_driver_test` 镜像不含 `realman_web_control`，web_control 一项改在 bringup 镜像里跑，并在交付说明里注明。

- [ ] **Step 3: 网页构建产物与入库检查**

```bash
cd website && npm run build:web-control && cd .. && git status --short src/driver/realman_web_control/realman_web_control/static
```

Expected: 无未提交改动（Task 9 已提交最新产物）。

- [ ] **Step 4: 写交付说明（不提交）**

列出：已完成的 Task、测试命令与结果、**未做**的硬件验证项（法兰换算核对；用 `tcpgrip` 做一次完整标定，与现值比较；应用后重启驱动确认值保留）。部署到 SJDrealman 另起一步，不在本计划内。
