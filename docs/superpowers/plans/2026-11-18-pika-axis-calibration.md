# :8770 Pika 坐标轴标定 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A **坐标轴标定** button in the :8770 Pika panel re-captures the mapper's Pika base axes on demand and then walks the operator through a check that right = +Y and forward = −X.

**Architecture:** The pika_teleop mapper gets a `std_srvs/Trigger` service that clears its frozen Pika base frame (the existing tick then captures a new one), plus three standard-type topics: the calibration and each Pika's position in that frame. realman_pi's enine helper exposes the service as `POST /calibrate_axes` (a fixed argv from its json), :8770 calls it through the existing tunnel, subscribes to the forwarded topics, and runs the guided check in the browser.

**Tech Stack:** ROS 2 Humble rclpy (pika_teleop mapper), Python stdlib (helper), aiohttp + rclpy (realman_recording), TypeScript + Vite (page), pytest, Playwright.

Spec: `docs/superpowers/specs/2026-11-18-pika-axis-calibration-design.md`.

## Global Constraints

- Axis definition is unchanged: Z+ = up (`pika_vertical_axis_in_teleop_frame_xyz`), Y+ = horizontal left Pika → right Pika, X = Y × Z.
- Mapper service: `/pika_realman_mapper/calibrate_base`, type `std_srvs/srv/Trigger`; refusal text `Pika 会话进行中（<sides>），不能标定` where `<sides>` is `left`, `right` or `left/right`; success message `started`.
- Topic `/pika_base/calibration`: `geometry_msgs/PoseStamped`, RELIABLE + TRANSIENT_LOCAL, depth 1, `frame_id` `pika_teleop_frame`, position = origin, orientation = `base_from_teleop`.
- Topics `/pika_base/position_l`, `/pika_base/position_r`: `geometry_msgs/PointStamped`, BEST_EFFORT, 10 Hz, `frame_id` `pika_base`.
- Helper route `POST /calibrate_axes`; optional config key `calibrate_axes` (argv list); missing → 404 `calibrate_axes not configured`.
- :8770 route `POST /api/pika/calibrate-axes`; refusals 409 `录制进行中，不能标定坐标轴` and `Pika 速度指令进行中（<sides>），不能标定坐标轴`.
- Manifest flag `pika_axis_calibration`; button id `pika-axis-calibrate`, label `坐标轴标定`; status line id `pika-axis-line`.
- Thresholds: calibration wait 20 s; each check step 30 s; pass/fail at ±0.10 m; position stale after 1000 ms.
- Page texts (verbatim): confirm `站在机械臂后方、面向工作区；左 Pika 放左边、右 Pika 放右边，间隔 ≥ 20 cm，放好后不要碰。继续？`; timeout `未完成：请把两个 Pika 静止放好，间隔 ≥ 20 cm`; step ① `把右 Pika 向右移约 15 cm`; step ② `把右 Pika 向前（工作区方向）移约 15 cm`; Y fail `Y 反了：确认左右 Pika 没放反、人站在机械臂后方，再标定一次`; X fail `X 反了：确认人站在机械臂后方、面向工作区，再标定一次`; stale `Pika 无数据`; done `坐标轴正确`.
- Do not change the existing **重标定** button, its route or its texts.
- Never publish host secrets or private IPs into repo docs/config (CLAUDE.md).

## Repos, branches, test commands

- **pika_teleop**: `/Users/miakho/Organizations/pika_teleop`. Create branch `feat/base-calibrate-service` from `origin/main` (8b65b9d). Its tests need ROS, so run them on enine:
  ```bash
  rsync -a --delete /Users/miakho/Organizations/pika_teleop/src/pika_realman_mapper/ enine:/tmp/pika_mapper_dev/
  ssh enine 'source /opt/ros/humble/setup.bash && source ~/pika_teleop_ws/install/setup.bash && cd /tmp/pika_mapper_dev && PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest -q test'
  ```
  (`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` is required: a user-site anyio plugin breaks pytest on enine.)
- **realman_pi**: worktree `/Users/miakho/Organizations/realman_pi-pika-axis-cal`, branch `feat/pika-axis-calibration`. Python tests run locally:
  ```bash
  cd /Users/miakho/Organizations/realman_pi-pika-axis-cal
  PYTHONPATH=src/recording/realman_recording uv run --no-project --with pytest --with aiohttp --with pyarrow --with numpy --with pyyaml python -m pytest -q <files>
  ```

## File Structure

pika_teleop:
- Modify `src/pika_realman_mapper/pika_realman_mapper/pika_base.py` — add `PikaBaseCalibrator.reset()`.
- Create `src/pika_realman_mapper/pika_realman_mapper/base_calibration.py` — pure helpers: refusal text, throttle, quaternion of the frozen frame.
- Modify `src/pika_realman_mapper/pika_realman_mapper/node.py` — service, calibration publisher, position publishers.
- Modify `src/pika_realman_mapper/package.xml` — `std_srvs` exec_depend.
- Create `src/pika_realman_mapper/test/test_pika_base_reset.py`, `src/pika_realman_mapper/test/test_base_calibration.py`.
- Modify `src/pika_realman_mapper/README.md` — service + topics.

realman_pi:
- Modify `scripts/pika_process_helper.py`, `config/docker/pika_helper.json`, `tests/test_pika_process_helper.py`.
- Modify `src/recording/realman_recording/realman_recording/pika_recalibrate.py` — shared guard + `calibrate_axes` helper action.
- Create `src/recording/realman_recording/realman_recording/pika_axis_calibration.py` — guard + call for the new route.
- Create `src/recording/realman_recording/realman_recording/pika_axes.py` — `PikaAxesCache`.
- Modify `src/recording/realman_recording/realman_recording/web_bridge_node.py`, `.../web_server.py`, `config/ros/recording.yaml`.
- Create `src/recording/realman_recording/test/test_pika_axis_calibration.py`, `.../test/test_pika_axes.py`; modify `.../test/test_web_pika_recalibrate.py`.
- Create `src/recording/realman_recording/web/src/pika-axis-check.ts`, `.../web/src/pika-axis-calibrate.ts`; modify `.../web/index.html`, `.../web/src/main.ts`, `.../web/src/styles.css`; rebuild `.../realman_recording/static/`.
- Create `website/tests/recording-pika-axis.spec.ts`; modify `config/recording/playwright.config.mjs`.
- Modify `website/docs/development/pika-teleop.md`.

---

## Part A — pika_teleop

### Task 1: Resettable Pika base calibrator + pure helpers

**Files:**
- Modify: `src/pika_realman_mapper/pika_realman_mapper/pika_base.py` (class `PikaBaseCalibrator`)
- Create: `src/pika_realman_mapper/pika_realman_mapper/base_calibration.py`
- Test: `src/pika_realman_mapper/test/test_pika_base_reset.py`, `src/pika_realman_mapper/test/test_base_calibration.py`

**Interfaces:**
- Produces: `PikaBaseCalibrator.reset() -> None`; `base_calibration.calibrate_refusal(enabled_by_side: Mapping[str, bool]) -> Optional[str]`; `base_calibration.due(last_ns: Optional[int], now_ns: int, period_ns: int) -> bool`.

- [ ] **Step 1: Create the branch**

```bash
cd /Users/miakho/Organizations/pika_teleop
git fetch origin
git switch -c feat/base-calibrate-service origin/main
```

- [ ] **Step 2: Write the failing tests**

`src/pika_realman_mapper/test/test_pika_base_reset.py`:

```python
import pytest
from geometry_msgs.msg import Pose

from pika_realman_mapper.pika_base import PikaBaseCalibrator

VERTICAL = (-1.0, 0.0, 0.0)  # raw base +Z is -X in pika_teleop_frame


def pose(x, y, z):
    value = Pose()
    value.position.x, value.position.y, value.position.z = x, y, z
    value.orientation.w = 1.0
    return value


def feed(calibrator, left, right, first_key):
    done = False
    for key in range(first_key, first_key + calibrator.stable_samples):
        done = calibrator.add_sample(pose(*left), pose(*right), key)
    return done


def make():
    return PikaBaseCalibrator(3, 0.01, 0.10, VERTICAL)


def test_reset_forgets_the_frozen_frame():
    calibrator = make()
    assert feed(calibrator, (0.0, 0.0, 0.0), (0.0, 0.3, 0.0), 0)
    calibrator.reset()
    assert not calibrator.calibrated
    assert calibrator.origin is None
    assert calibrator.x_axis is None and calibrator.y_axis is None and calibrator.z_axis is None


def test_reset_recaptures_a_swapped_pair_with_x_and_y_flipped():
    calibrator = make()
    assert feed(calibrator, (0.0, 0.0, 0.0), (0.0, 0.3, 0.0), 0)
    assert calibrator.y_axis == pytest.approx((0.0, 1.0, 0.0))
    assert calibrator.x_axis == pytest.approx((0.0, 0.0, 1.0))
    calibrator.reset()
    # Starts at the last key used before the reset: reset must forget it too.
    assert feed(calibrator, (0.0, 0.3, 0.0), (0.0, 0.0, 0.0), 2)
    assert calibrator.y_axis == pytest.approx((0.0, -1.0, 0.0))
    assert calibrator.x_axis == pytest.approx((0.0, 0.0, -1.0))
    assert calibrator.z_axis == pytest.approx((-1.0, 0.0, 0.0))


def test_add_sample_after_calibration_is_ignored_until_reset():
    calibrator = make()
    assert feed(calibrator, (0.0, 0.0, 0.0), (0.0, 0.3, 0.0), 0)
    assert not feed(calibrator, (0.0, 0.3, 0.0), (0.0, 0.0, 0.0), 10)
    assert calibrator.y_axis == pytest.approx((0.0, 1.0, 0.0))
```

`src/pika_realman_mapper/test/test_base_calibration.py`:

```python
from pika_realman_mapper.base_calibration import calibrate_refusal, due


def test_no_session_allows_calibration():
    assert calibrate_refusal({'left': False, 'right': False}) is None
    assert calibrate_refusal({}) is None


def test_active_sessions_are_named():
    assert calibrate_refusal({'left': True, 'right': False}) == 'Pika 会话进行中（left），不能标定'
    assert calibrate_refusal({'left': True, 'right': True}) == 'Pika 会话进行中（left/right），不能标定'


def test_due_throttles_by_period():
    assert due(None, 5, 100)
    assert not due(0, 99, 100)
    assert due(0, 100, 100)
```

- [ ] **Step 3: Run the tests to see them fail**

Run the pika_teleop test command from "Repos, branches, test commands".
Expected: FAIL — `AttributeError: 'PikaBaseCalibrator' object has no attribute 'reset'` and `ModuleNotFoundError: No module named 'pika_realman_mapper.base_calibration'`.

- [ ] **Step 4: Implement**

In `pika_base.py`, add to `PikaBaseCalibrator` right after the `calibrated` property:

```python
    def reset(self) -> None:
        """Forget the frozen frame so the next still pair is captured again."""
        self._samples.clear()
        self._last_pair_key = None
        self.origin = None
        self.x_axis = None
        self.y_axis = None
        self.z_axis = None
        self.base_from_teleop = None
```

Create `base_calibration.py`:

```python
"""Pure helpers for on-demand Pika base re-calibration (no ROS imports)."""

from typing import Mapping, Optional

SIDE_ORDER = ('left', 'right')


def calibrate_refusal(enabled_by_side: Mapping[str, bool]) -> Optional[str]:
    """Why a re-calibration must wait, or None when no Pika session is enabled."""
    active = [side for side in SIDE_ORDER if enabled_by_side.get(side)]
    if active:
        return f"Pika 会话进行中（{'/'.join(active)}），不能标定"
    return None


def due(last_ns: Optional[int], now_ns: int, period_ns: int) -> bool:
    """True when a throttled publish should run now."""
    return last_ns is None or now_ns - last_ns >= period_ns
```

- [ ] **Step 5: Run the tests to see them pass**

Run the pika_teleop test command. Expected: `6 passed`.

- [ ] **Step 6: Commit**

```bash
cd /Users/miakho/Organizations/pika_teleop
git add src/pika_realman_mapper/pika_realman_mapper/pika_base.py src/pika_realman_mapper/pika_realman_mapper/base_calibration.py src/pika_realman_mapper/test
git commit -m "feat(mapper): resettable Pika base calibrator and refusal helper

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

### Task 2: Mapper service and calibration/position topics

**Files:**
- Modify: `src/pika_realman_mapper/pika_realman_mapper/node.py`
- Modify: `src/pika_realman_mapper/package.xml`
- Modify: `src/pika_realman_mapper/README.md`

**Interfaces:**
- Consumes: `PikaBaseCalibrator.reset()`, `calibrate_refusal`, `due` (Task 1).
- Produces: ROS service `/pika_realman_mapper/calibrate_base` (Trigger), topics `/pika_base/calibration` (PoseStamped, latched), `/pika_base/position_l|r` (PointStamped 10 Hz). Later tasks (helper, :8770) rely on these exact names.

- [ ] **Step 1: Add the dependency**

In `package.xml`, after `<exec_depend>std_msgs</exec_depend>` add:

```xml
  <exec_depend>std_srvs</exec_depend>
```

- [ ] **Step 2: Imports**

In `node.py` change the geometry import and add the new ones:

```python
from geometry_msgs.msg import (
    Pose,
    PointStamped,
    PoseStamped,
    TransformStamped,
    TwistStamped,
)
```

```python
from std_srvs.srv import Trigger
```

```python
from .base_calibration import calibrate_refusal, due
```

and add a module constant next to `NANOSECONDS_PER_SECOND`:

```python
BASE_POSITION_RATE_HZ = 10.0
```

- [ ] **Step 3: Publishers and service in `__init__`**

Directly after the `self._state_subscriptions = [...]` block (before `self._command_timer`), add:

```python
        calibration_qos = QoSProfile(
            history=HistoryPolicy.KEEP_LAST,
            depth=1,
            reliability=ReliabilityPolicy.RELIABLE,
            durability=DurabilityPolicy.TRANSIENT_LOCAL,
        )
        self._calibration_publisher = self.create_publisher(
            PoseStamped, '/pika_base/calibration', calibration_qos
        )
        position_qos = QoSProfile(
            history=HistoryPolicy.KEEP_LAST,
            depth=1,
            reliability=ReliabilityPolicy.BEST_EFFORT,
            durability=DurabilityPolicy.VOLATILE,
        )
        self._base_position_publishers = {
            side: self.create_publisher(
                PointStamped,
                f'/pika_base/position_{self.runtime[side].short_name}',
                position_qos,
            )
            for side in self.SIDES
        }
        self._base_position_period_ns = int(
            NANOSECONDS_PER_SECOND / BASE_POSITION_RATE_HZ
        )
        self._base_position_last_ns: Optional[int] = None
        self._calibrate_service = self.create_service(
            Trigger,
            '/pika_realman_mapper/calibrate_base',
            self._calibrate_base,
        )
```

- [ ] **Step 4: Service callback**

Add as a method of `PikaRealManMapper` (before `_update_pika_base_calibration`):

```python
    def _calibrate_base(self, _request, response):
        """Clear the frozen Pika base; the command tick captures a new one."""
        enabled = {
            side: bool(
                self.runtime[side].latest_state is not None
                and self.runtime[side].latest_state.enabled
            )
            for side in self.SIDES
        }
        refusal = calibrate_refusal(enabled)
        if refusal is not None:
            response.success = False
            response.message = refusal
            self.get_logger().warning(f'PIKA BASE CALIBRATE REFUSED: {refusal}')
            return response
        self._pika_base.reset()
        response.success = True
        response.message = 'started'
        self.get_logger().info(
            'PIKA BASE CALIBRATE REQUESTED: waiting for a still Pika pair'
        )
        return response
```

- [ ] **Step 5: Publish the calibration**

In `_update_pika_base_calibration`, inside `if calibrated_now:` after the existing `self.get_logger().info(...)` call, add:

```python
            message = PoseStamped()
            message.header.stamp = self.get_clock().now().to_msg()
            message.header.frame_id = 'pika_teleop_frame'
            (
                message.pose.position.x,
                message.pose.position.y,
                message.pose.position.z,
            ) = self._pika_base.origin
            (
                message.pose.orientation.x,
                message.pose.orientation.y,
                message.pose.orientation.z,
                message.pose.orientation.w,
            ) = self._pika_base.base_from_teleop
            self._calibration_publisher.publish(message)
```

- [ ] **Step 6: Publish base positions**

Add a method:

```python
    def _publish_base_positions(self, now_ns: int, stamp) -> None:
        """Each fresh Pika's position in the calibrated base, sessions or not."""
        if not self._pika_base.calibrated:
            return
        if not due(
            self._base_position_last_ns, now_ns, self._base_position_period_ns
        ):
            return
        self._base_position_last_ns = now_ns
        for side in self.SIDES:
            runtime = self.runtime[side]
            if (
                runtime.latest_state is None
                or runtime.last_receipt_ns is None
                or now_ns - runtime.last_receipt_ns > self._state_timeout_ns
            ):
                continue
            try:
                position, _ = pose_values(
                    self._pika_base.transform_pose(runtime.latest_state.pose)
                )
            except (ValueError, RuntimeError):
                continue
            message = PointStamped()
            message.header.stamp = stamp
            message.header.frame_id = 'pika_base'
            message.point.x, message.point.y, message.point.z = position
            self._base_position_publishers[side].publish(message)
```

In `_command_tick`, right after `self._update_pika_base_calibration(now_ns)` add:

```python
        self._publish_base_positions(now_ns, command_stamp)
```

- [ ] **Step 7: Run the unit tests and a lint pass**

Run the pika_teleop test command. Expected: `6 passed`.
Then:
```bash
ssh enine 'cd /tmp/pika_mapper_dev && python3 -m pyflakes pika_realman_mapper/node.py || python3 -m py_compile pika_realman_mapper/node.py && echo compiled'
```
Expected: no pyflakes warnings (or `compiled` if pyflakes is absent).

- [ ] **Step 8: Smoke-test the node on an isolated domain**

Domain 76 keeps it away from the live stack (75) and the robots (65).
```bash
rsync -a --delete /Users/miakho/Organizations/pika_teleop/src/pika_realman_mapper/ enine:/tmp/pika_mapper_dev/
ssh enine 'source /opt/ros/humble/setup.bash && source ~/pika_teleop_ws/install/setup.bash && export ROS_DOMAIN_ID=76 && cd /tmp/pika_mapper_dev && (PYTHONPATH=/tmp/pika_mapper_dev timeout 25 python3 -m pika_realman_mapper.node > /tmp/mapper_smoke.log 2>&1 &) && sleep 6 && timeout 10 ros2 service call /pika_realman_mapper/calibrate_base std_srvs/srv/Trigger; sleep 1; ros2 topic list | grep pika_base; tail -5 /tmp/mapper_smoke.log'
```
Expected: `success=True, message='started'`, topics `/pika_base/calibration`, `/pika_base/position_l`, `/pika_base/position_r` listed, log contains `PIKA BASE CALIBRATE REQUESTED`. If the node fails to start for want of parameters, add `--ros-args --params-file ~/pika_teleop_ws/src/pika_teleop_bringup/config/ros/pika_bag_config.yam` (the real file name ends in `.yam`) and repeat.

- [ ] **Step 9: README**

In `src/pika_realman_mapper/README.md`, under `## 接口与发布条件`, append:

```markdown
### 坐标轴重新标定

- 服务 `/pika_realman_mapper/calibrate_base`（`std_srvs/srv/Trigger`）：任一侧会话 `enabled` 时拒绝
  （`Pika 会话进行中（left/right），不能标定`）；否则清掉当前 Pika 基准并立即返回 `started`。之后沿用
  启动时的规则重新取样：两个 Pika 静止 10 帧、水平间隔 ≥ 10 cm。新基准就绪前不会启动会话。
- `/pika_base/calibration`（`PoseStamped`，可靠 + transient_local）：每次标定成功发一次。stamp 为
  标定时间，position 为原点，orientation 为 `base_from_teleop`（其旋转矩阵的三行即 X/Y/Z 在
  `pika_teleop_frame` 中的方向）。
- `/pika_base/position_l`、`/pika_base/position_r`（`PointStamped`，best_effort，10 Hz，frame
  `pika_base`）：已标定且该侧状态新鲜时，发布 Pika 在基准中的位置，与会话是否开启无关。
- 正确摆放：人站在机械臂后方面向工作区，左 Pika 在左、右 Pika 在右。此时右 = +Y、前 = −X、上 = +Z。
```

- [ ] **Step 10: Commit and push**

```bash
cd /Users/miakho/Organizations/pika_teleop
git add src/pika_realman_mapper/pika_realman_mapper/node.py src/pika_realman_mapper/package.xml src/pika_realman_mapper/README.md
git commit -m "feat(mapper): calibrate_base service and Pika base topics

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push -u origin feat/base-calibrate-service
```

---

## Part B — realman_pi

### Task 3: Helper `POST /calibrate_axes`

**Files:**
- Modify: `scripts/pika_process_helper.py`
- Modify: `config/docker/pika_helper.json`
- Test: `tests/test_pika_process_helper.py`

**Interfaces:**
- Consumes: the mapper service name from Task 2 (inside the configured argv only).
- Produces: `PikaProcess.calibrate_axes() -> dict` (raises `NotConfigured`, `Busy`, `ActionFailed`); HTTP `POST /calibrate_axes` → 200 `{"ok": true, "action": "calibrate_axes", ...}`, 404 not configured, 409 busy, 500 failed with `output_tail`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_pika_process_helper.py` before `if __name__ == "__main__":`:

```python
CALIBRATE_ARGV = ["bash", "-lc", "ros2 service call /pika_realman_mapper/calibrate_base std_srvs/srv/Trigger"]


class FakeCalibrateRunner(FakeTmux):
    """FakeTmux plus a scripted answer for the calibrate_axes argv."""

    def __init__(self, answer=(0, "response:\nstd_srvs.srv.Trigger_Response(success=True, message='started')"), **kwargs):
        super().__init__(**kwargs)
        self.answer = answer

    def __call__(self, command, timeout_sec):
        if list(command) == CALIBRATE_ARGV:
            self.calls.append(list(command))
            return self.answer
        return super().__call__(command, timeout_sec)


def make_axes(runner):
    config = {**CONFIG, "calibrate_axes": CALIBRATE_ARGV}
    return helper.PikaProcess(config, runner=runner, sleep=FakeSleep(), home="/home/op")


class CalibrateAxesTest(unittest.TestCase):
    def test_runs_the_configured_argv_when_the_stack_runs(self):
        runner = FakeCalibrateRunner(running=True)
        result = make_axes(runner).calibrate_axes()
        self.assertEqual((result["ok"], result["action"]), (True, "calibrate_axes"))
        self.assertIn(CALIBRATE_ARGV, runner.calls)

    def test_stack_not_running_fails_without_calling(self):
        runner = FakeCalibrateRunner(running=False)
        with self.assertRaises(helper.ActionFailed) as caught:
            make_axes(runner).calibrate_axes()
        self.assertNotIn(CALIBRATE_ARGV, runner.calls)
        self.assertTrue(any("Pika stack is not running" in line for line in caught.exception.output_tail))

    def test_mapper_refusal_is_a_failure_with_its_text(self):
        refusal = "std_srvs.srv.Trigger_Response(success=False, message='Pika 会话进行中（left），不能标定')"
        runner = FakeCalibrateRunner(running=True, answer=(0, refusal))
        with self.assertRaises(helper.ActionFailed) as caught:
            make_axes(runner).calibrate_axes()
        self.assertTrue(any("Pika 会话进行中（left），不能标定" in line for line in caught.exception.output_tail))

    def test_command_timeout_is_a_failure(self):
        runner = FakeCalibrateRunner(running=True, answer=(124, "waiting for service to become available...\ntimed out"))
        with self.assertRaises(helper.ActionFailed):
            make_axes(runner).calibrate_axes()

    def test_not_configured(self):
        with self.assertRaises(helper.NotConfigured):
            make(FakeTmux(running=True)).calibrate_axes()

    def test_config_validation(self):
        for broken in ([], "ros2 service call", [""], [5]):
            with self.assertRaises(ValueError):
                helper.validate_config({**CONFIG, "calibrate_axes": broken})
        helper.validate_config({**CONFIG, "calibrate_axes": CALIBRATE_ARGV})

    def test_repo_config_enables_calibrate_axes(self):
        config = helper.load_config(ROOT / "config/docker/pika_helper.json")
        self.assertIn("/pika_realman_mapper/calibrate_base", " ".join(config["calibrate_axes"]))


class CalibrateAxesHttpTest(unittest.TestCase):
    def setUp(self):
        self.servers = []
        self.with_key = self._serve(make_axes(FakeCalibrateRunner(running=True)))
        self.without_key = self._serve(make(FakeTmux(running=True)))

    def _serve(self, process):
        server = ThreadingHTTPServer(("127.0.0.1", 0), helper.make_handler(process))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def tearDown(self):
        for server in self.servers:
            server.shutdown()
            server.server_close()

    def post(self, base, path):
        request = Request(base + path, data=b"{}", method="POST")
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    def test_route(self):
        status, payload = self.post(self.with_key, "/calibrate_axes")
        self.assertEqual((status, payload["ok"], payload["action"]), (200, True, "calibrate_axes"))

    def test_route_without_config_is_404(self):
        status, payload = self.post(self.without_key, "/calibrate_axes")
        self.assertEqual((status, payload["error"]), (404, "calibrate_axes not configured"))
```

- [ ] **Step 2: Run them to see them fail**

```bash
cd /Users/miakho/Organizations/realman_pi-pika-axis-cal
PYTHONPATH=src/recording/realman_recording uv run --no-project --with pytest --with aiohttp --with pyarrow --with numpy --with pyyaml python -m pytest -q tests/test_pika_process_helper.py
```
Expected: FAIL — `AttributeError: 'PikaProcess' object has no attribute 'calibrate_axes'` (and the repo-config test fails on a missing key).

- [ ] **Step 3: Implement**

In `scripts/pika_process_helper.py`:

1. Extend the module docstring after the `POST /recalibrate` sentence:
```python
`POST /calibrate_axes` (only when `calibrate_axes` is set) runs that argv, which
asks the running mapper to re-capture its Pika base axes (the :8770 坐标轴标定
button). It succeeds only if the argv exits 0 and prints `success=True`.
```
2. Add a constant below `NOT_RUNNING_EXIT`:
```python
# `ros2 service call` prints the Trigger response; the mapper's verdict is in it.
CALIBRATE_SUCCESS_MARK = "success=True"
```
3. In `validate_config`, after the `libsurvive_config` block (before `return document`):
```python
    if "calibrate_axes" in document:
        command = document["calibrate_axes"]
        if not isinstance(command, list) or not command or not all(isinstance(part, str) and part for part in command):
            raise ValueError("calibrate_axes must be a non-empty argv list of strings")
```
4. In `PikaProcess.__init__`, after `self.calibration_path = (...)`:
```python
        axes = config.get("calibrate_axes")
        self.calibrate_axes_command = (
            [home + part[1:] if part.startswith("~/") else part for part in axes] if axes else None
        )
```
5. Add methods after `recalibrate`:
```python
    def _calibrate_axes_locked(self) -> tuple[int, str]:
        if not self._running():
            return 1, "not calibrated: Pika stack is not running"
        assert self.calibrate_axes_command is not None
        exit_code, output = self._runner(self.calibrate_axes_command, self.timeout_sec)
        if exit_code == 0 and CALIBRATE_SUCCESS_MARK not in output:
            return 1, output
        return exit_code, output

    def calibrate_axes(self) -> dict[str, Any]:
        """Ask the running mapper to re-capture its Pika base axes."""
        if self.calibrate_axes_command is None:
            raise NotConfigured("calibrate_axes not configured")
        return self._guarded("calibrate_axes", self._calibrate_axes_locked)
```
6. In `do_POST`, extend the actions dict:
```python
            actions = {"/start": process.start, "/stop": process.stop, "/recalibrate": process.recalibrate,
                       "/calibrate_axes": process.calibrate_axes}
```

In `config/docker/pika_helper.json`, add after `"libsurvive_config"` (keep valid JSON — add a comma to the previous line):
```json
  "calibrate_axes": ["bash", "-c", "source /opt/ros/humble/setup.bash && source ~/pika_teleop_ws/install/setup.bash && ROS_DOMAIN_ID=75 RMW_IMPLEMENTATION=rmw_fastrtps_cpp FASTRTPS_DEFAULT_PROFILES_FILE=$HOME/pika_teleop_ws/fastdds_enine.xml timeout 10 ros2 service call /pika_realman_mapper/calibrate_base std_srvs/srv/Trigger"]
```
(`~/` inside the bash string is expanded by bash, not by the helper; that is fine. `$HOME` is used where `~` would not expand after `=`.)

- [ ] **Step 4: Run the tests to see them pass**

Same command as Step 2. Expected: all pass (previous count + 9).

- [ ] **Step 5: Commit**

```bash
git add scripts/pika_process_helper.py config/docker/pika_helper.json tests/test_pika_process_helper.py
git commit -m "feat(pika-helper): POST /calibrate_axes asks the mapper to re-capture its axes

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

### Task 4: :8770 guard and helper call for the new route

**Files:**
- Modify: `src/recording/realman_recording/realman_recording/pika_recalibrate.py`
- Create: `src/recording/realman_recording/realman_recording/pika_axis_calibration.py`
- Test: `src/recording/realman_recording/test/test_pika_axis_calibration.py`

**Interfaces:**
- Consumes: helper `POST /calibrate_axes` (Task 3).
- Produces: `pika_recalibrate.refusal(recording_state, pika_snapshot, verb: str) -> tuple[int, dict] | None`; `pika_axis_calibration.calibrate_axes(helper_url: str, timeout_sec: float, recording_state, pika_snapshot, call=call_helper) -> tuple[int, dict]`.

- [ ] **Step 1: Write the failing tests**

`src/recording/realman_recording/test/test_pika_axis_calibration.py`:

```python
"""Guard and helper call behind the :8770 Pika 坐标轴标定 button (no ROS needed)."""
import pytest

from realman_recording.pika_axis_calibration import calibrate_axes
from realman_recording.pika_recalibrate import BUSY_RECORDING_STATES

IDLE_PIKA = {"sides": {"l": {"command_active": False}, "r": {"command_active": False}}}
URL = "http://127.0.0.1:8783"


class _Calls:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def __call__(self, url, action, timeout):
        self.calls.append((url, action, timeout))
        return self.answer


@pytest.mark.parametrize("state", sorted(BUSY_RECORDING_STATES))
def test_busy_recorder_is_refused(state):
    calls = _Calls((200, {"ok": True}))
    status, body = calibrate_axes(URL, 20.0, state, IDLE_PIKA, call=calls)
    assert (status, body["error"]) == (409, "录制进行中，不能标定坐标轴")
    assert calls.calls == []


def test_active_pika_command_is_refused():
    calls = _Calls((200, {"ok": True}))
    pika = {"sides": {"l": {"command_active": True}, "r": {"command_active": True}}}
    status, body = calibrate_axes(URL, 20.0, 0, pika, call=calls)
    assert (status, body["error"]) == (409, "Pika 速度指令进行中（l、r），不能标定坐标轴")
    assert calls.calls == []


def test_idle_calls_the_helper_action():
    calls = _Calls((200, {"ok": True, "action": "calibrate_axes"}))
    status, body = calibrate_axes(URL, 20.0, 0, IDLE_PIKA, call=calls)
    assert (status, body["ok"]) == (200, True)
    assert calls.calls == [(URL, "calibrate_axes", 20.0)]


def test_helper_failure_carries_the_output_tail():
    tail = ["std_srvs.srv.Trigger_Response(success=False, message='Pika 会话进行中（left），不能标定')"]
    calls = _Calls((500, {"ok": False, "error": "calibrate_axes failed with exit 1", "output_tail": tail}))
    status, body = calibrate_axes(URL, 20.0, 0, IDLE_PIKA, call=calls)
    assert (status, body["error"], body["output_tail"]) == (502, "calibrate_axes failed with exit 1", tail)


def test_helper_busy_stays_409():
    calls = _Calls((409, {"ok": False, "error": "start is already running"}))
    status, _body = calibrate_axes(URL, 20.0, 0, IDLE_PIKA, call=calls)
    assert status == 409


def test_helper_not_configured_is_502_with_its_text():
    calls = _Calls((404, {"ok": False, "error": "calibrate_axes not configured"}))
    status, body = calibrate_axes(URL, 20.0, 0, IDLE_PIKA, call=calls)
    assert (status, body["error"]) == (502, "calibrate_axes not configured")
```

- [ ] **Step 2: Run to see it fail**

```bash
PYTHONPATH=src/recording/realman_recording uv run --no-project --with pytest --with aiohttp --with pyarrow --with numpy --with pyyaml python -m pytest -q src/recording/realman_recording/test/test_pika_axis_calibration.py
```
Expected: FAIL — `ModuleNotFoundError: No module named 'realman_recording.pika_axis_calibration'`.

- [ ] **Step 3: Implement**

In `pika_recalibrate.py`:

1. Extend `_METHODS`:
```python
_METHODS = {"status": "GET", "recalibrate": "POST", "calibrate_axes": "POST"}
```
2. Add a shared guard above `recalibrate` and use it there:
```python
def refusal(recording_state: Any, pika_snapshot: Mapping[str, Any] | None,
            verb: str) -> tuple[int, dict[str, Any]] | None:
    """409 answer when restarting or re-calibrating Pika would cut a take or a teleop stream."""
    if recording_state in BUSY_RECORDING_STATES:
        return 409, {"ok": False, "error": f"录制进行中，不能{verb}"}
    sides = (pika_snapshot or {}).get("sides") or {}
    active = sorted(side for side, data in sides.items() if isinstance(data, Mapping) and data.get("command_active"))
    if active:
        return 409, {"ok": False, "error": f"Pika 速度指令进行中（{'、'.join(active)}），不能{verb}"}
    return None


def helper_answer(status: int, payload: Mapping[str, Any], action: str) -> tuple[int, dict[str, Any]]:
    """Pass a helper success through; map a failure to 409 (busy) or 502."""
    if status == 200 and payload.get("ok"):
        return 200, dict(payload)
    body = {"ok": False, "error": payload.get("error") or f"Pika helper answered HTTP {status}",
            "output_tail": payload.get("output_tail", [])}
    return (409 if status == 409 else 502), body
```
and replace the body of `recalibrate` with:
```python
    refused = refusal(recording_state, pika_snapshot, "重标定")
    if refused is not None:
        return refused
    status, payload = call(helper_url, "recalibrate", timeout_sec)
    return helper_answer(status, payload, "recalibrate")
```
(The existing recalibrate texts stay identical: `录制进行中，不能重标定`, `Pika 速度指令进行中（l），不能重标定`.)

Create `pika_axis_calibration.py`:
```python
"""Guarded :8770 Pika 坐标轴标定: asks the mapper (via the host helper) to re-capture its axes.

ROS-neutral like pika_recalibrate: the bridge passes in the recorder state and the
Pika snapshot. The new axes arrive on /pika_base/calibration, not in this answer.
"""

from __future__ import annotations

from typing import Any, Mapping

from .pika_recalibrate import HelperCall, call_helper, helper_answer, refusal


def calibrate_axes(helper_url: str, timeout_sec: float, recording_state: Any,
                   pika_snapshot: Mapping[str, Any] | None,
                   call: HelperCall = call_helper) -> tuple[int, dict[str, Any]]:
    """Return (HTTP status, JSON body) for POST /api/pika/calibrate-axes."""
    refused = refusal(recording_state, pika_snapshot, "标定坐标轴")
    if refused is not None:
        return refused
    status, payload = call(helper_url, "calibrate_axes", timeout_sec)
    return helper_answer(status, payload, "calibrate_axes")
```

- [ ] **Step 4: Run new and old tests**

```bash
PYTHONPATH=src/recording/realman_recording uv run --no-project --with pytest --with aiohttp --with pyarrow --with numpy --with pyyaml python -m pytest -q src/recording/realman_recording/test/test_pika_axis_calibration.py src/recording/realman_recording/test/test_pika_recalibrate.py
```
Expected: all pass (existing recalibrate tests unchanged).

- [ ] **Step 5: Commit**

```bash
git add src/recording/realman_recording/realman_recording/pika_recalibrate.py src/recording/realman_recording/realman_recording/pika_axis_calibration.py src/recording/realman_recording/test/test_pika_axis_calibration.py
git commit -m "feat(recording): guard and helper call for Pika 坐标轴标定

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

### Task 5: `PikaAxesCache`

**Files:**
- Create: `src/recording/realman_recording/realman_recording/pika_axes.py`
- Test: `src/recording/realman_recording/test/test_pika_axes.py`

**Interfaces:**
- Produces: `PikaAxesCache(sides: Sequence[str])` with
  `update_calibration(*, stamp_ms: int, origin: Iterable[float], orientation_xyzw: Iterable[float]) -> None`,
  `update_position(side: str, *, position: Iterable[float], received_ns: int) -> None`,
  `snapshot(now_ns: int) -> dict` returning
  `{"axes": None | {"calibrated_ms": int, "origin": [3], "x": [3], "y": [3], "z": [3]}, "base_positions": {side: None | {"position_m": [3], "age_ms": int}}}`;
  module function `axes_from_quaternion(xyzw) -> tuple[tuple3, tuple3, tuple3] | None`.

- [ ] **Step 1: Write the failing tests**

`src/recording/realman_recording/test/test_pika_axes.py`:

```python
import math

import pytest

from realman_recording.pika_axes import PikaAxesCache, axes_from_quaternion

S = math.sqrt(0.5)


def test_identity_quaternion_gives_unit_rows():
    assert axes_from_quaternion((0.0, 0.0, 0.0, 1.0)) == pytest.approx(((1, 0, 0), (0, 1, 0), (0, 0, 1)))


def test_yaw_90_rows_are_the_rotated_axes():
    x, y, z = axes_from_quaternion((0.0, 0.0, S, S))
    assert x == pytest.approx((0.0, -1.0, 0.0))
    assert y == pytest.approx((1.0, 0.0, 0.0))
    assert z == pytest.approx((0.0, 0.0, 1.0))


def test_bad_quaternion_is_rejected():
    assert axes_from_quaternion((0.0, 0.0, 0.0, 0.0)) is None
    assert axes_from_quaternion((math.nan, 0.0, 0.0, 1.0)) is None


def test_snapshot_before_anything_arrives():
    cache = PikaAxesCache(["l", "r"])
    assert cache.snapshot(0) == {"axes": None, "base_positions": {"l": None, "r": None}}


def test_calibration_and_positions_with_age():
    cache = PikaAxesCache(["l", "r"])
    cache.update_calibration(stamp_ms=1795000800000, origin=(0.1, 0.2, 0.3), orientation_xyzw=(0, 0, 0, 1))
    cache.update_position("r", position=(0.01, 0.2, -0.03), received_ns=1_000_000_000)
    cache.update_position("x", position=(1, 1, 1), received_ns=1)  # unknown side ignored
    snap = cache.snapshot(1_250_000_000)
    assert snap["axes"]["calibrated_ms"] == 1795000800000
    assert snap["axes"]["origin"] == pytest.approx([0.1, 0.2, 0.3])
    assert snap["axes"]["y"] == pytest.approx([0.0, 1.0, 0.0])
    assert snap["base_positions"]["l"] is None
    assert snap["base_positions"]["r"] == {"position_m": pytest.approx([0.01, 0.2, -0.03]), "age_ms": 250}


def test_non_finite_position_is_ignored():
    cache = PikaAxesCache(["r"])
    cache.update_position("r", position=(math.inf, 0, 0), received_ns=5)
    assert cache.snapshot(10)["base_positions"]["r"] is None
```

- [ ] **Step 2: Run to see it fail**

```bash
PYTHONPATH=src/recording/realman_recording uv run --no-project --with pytest --with aiohttp --with pyarrow --with numpy --with pyyaml python -m pytest -q src/recording/realman_recording/test/test_pika_axes.py
```
Expected: FAIL — `ModuleNotFoundError: No module named 'realman_recording.pika_axes'`.

- [ ] **Step 3: Implement**

`pika_axes.py`:

```python
"""ROS-neutral cache of the mapper's Pika base axes for the :8770 坐标轴标定 check.

Inputs (forwarded from the Pika host):
* ``/pika_base/calibration`` — PoseStamped: origin + ``base_from_teleop``; the rows of
  its rotation matrix are the base X/Y/Z axes expressed in ``pika_teleop_frame``.
* ``/pika_base/position_<side>`` — PointStamped: that Pika's position in the base.
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

Vector = tuple[float, float, float]


def _finite(values: Iterable[float], length: int) -> tuple[float, ...] | None:
    items = tuple(float(value) for value in values)
    if len(items) != length or not all(math.isfinite(value) for value in items):
        return None
    return items


def axes_from_quaternion(xyzw: Iterable[float]) -> tuple[Vector, Vector, Vector] | None:
    """Rows of the rotation matrix of a unit quaternion (x, y, z, w)."""
    values = _finite(xyzw, 4)
    if values is None:
        return None
    norm = math.sqrt(sum(value * value for value in values))
    if norm < 1e-9:
        return None
    x, y, z, w = (value / norm for value in values)
    return (
        (1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
        (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
        (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)),
    )


class PikaAxesCache:
    def __init__(self, sides: Sequence[str]) -> None:
        self._sides = tuple(str(side) for side in sides if str(side))
        self._axes: dict[str, Any] | None = None
        self._positions: dict[str, tuple[Vector, int]] = {}

    def update_calibration(self, *, stamp_ms: int, origin: Iterable[float],
                           orientation_xyzw: Iterable[float]) -> None:
        rows = axes_from_quaternion(orientation_xyzw)
        point = _finite(origin, 3)
        if rows is None or point is None:
            return
        self._axes = {"calibrated_ms": int(stamp_ms), "origin": list(point),
                      "x": list(rows[0]), "y": list(rows[1]), "z": list(rows[2])}

    def update_position(self, side: str, *, position: Iterable[float], received_ns: int) -> None:
        if side not in self._sides:
            return
        point = _finite(position, 3)
        if point is None:
            return
        self._positions[side] = (point, int(received_ns))  # type: ignore[assignment]

    def snapshot(self, now_ns: int) -> dict[str, Any]:
        positions: dict[str, Any] = {}
        for side in self._sides:
            entry = self._positions.get(side)
            positions[side] = None if entry is None else {
                "position_m": list(entry[0]), "age_ms": int((now_ns - entry[1]) / 1e6),
            }
        return {"axes": dict(self._axes) if self._axes else None, "base_positions": positions}
```

- [ ] **Step 4: Run to see it pass**

Same command as Step 2. Expected: `6 passed`.

- [ ] **Step 5: Commit**

```bash
git add src/recording/realman_recording/realman_recording/pika_axes.py src/recording/realman_recording/test/test_pika_axes.py
git commit -m "feat(recording): cache the Pika base axes and base positions

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

### Task 6: Bridge wiring, web route, config

**Files:**
- Modify: `src/recording/realman_recording/realman_recording/web_bridge_node.py`
- Modify: `src/recording/realman_recording/realman_recording/web_server.py`
- Modify: `config/ros/recording.yaml`
- Test: `src/recording/realman_recording/test/test_web_pika_recalibrate.py`

**Interfaces:**
- Consumes: `calibrate_axes` (Task 4), `PikaAxesCache` (Task 5).
- Produces: `RecordingWebServer(..., pika_calibrate_axes: Callable[[], tuple[int, dict]] | None = None)`, route `POST /api/pika/calibrate-axes`; snapshot `pika.axes` and `pika.base_positions`; manifest `pika_axis_calibration: bool`. ROS params `pika_axes_calibration_topic` (str, default `""`) and `pika_base_position_topics` (list, default `[""]`, paired with `pika_sides`).

- [ ] **Step 1: Write the failing route tests**

In `test_web_pika_recalibrate.py`, change `_server` and `_app` to also carry the new handler:

```python
def _server(recalibrate=None, helper_status=None, calibrate_axes=None):
    server = object.__new__(RecordingWebServer)
    server._pika_recalibrate = recalibrate
    server._pika_helper_status = helper_status
    server._pika_calibrate_axes = calibrate_axes
    server._logger = _NullLogger()
    return server


def _app(server):
    from aiohttp import web

    app = web.Application()
    app.router.add_post("/api/pika/recalibrate", server._pika_recalibrate_route)
    app.router.add_get("/api/pika/helper", server._pika_helper_route)
    app.router.add_post("/api/pika/calibrate-axes", server._pika_calibrate_axes_route)
    return app
```

and append:

```python
def test_calibrate_axes_passes_status_and_body_through_off_the_loop():
    pytest.importorskip("aiohttp")
    seen = {}

    def calibrate_axes():
        seen["thread"] = threading.current_thread().name
        return 409, {"ok": False, "error": "录制进行中，不能标定坐标轴"}

    status, body = _request(_app(_server(calibrate_axes=calibrate_axes)), "post", "/api/pika/calibrate-axes")
    assert (status, body["error"]) == (409, "录制进行中，不能标定坐标轴")
    assert seen["thread"] != threading.main_thread().name


def test_calibrate_axes_not_configured_is_404():
    pytest.importorskip("aiohttp")
    status, body = _request(_app(_server()), "post", "/api/pika/calibrate-axes")
    assert status == 404
    assert body["ok"] is False
```

- [ ] **Step 2: Run to see it fail**

```bash
PYTHONPATH=src/recording/realman_recording uv run --no-project --with pytest --with aiohttp --with pyarrow --with numpy --with pyyaml python -m pytest -q src/recording/realman_recording/test/test_web_pika_recalibrate.py
```
Expected: FAIL — `AttributeError: ... has no attribute '_pika_calibrate_axes_route'`.

- [ ] **Step 3: Web server**

In `web_server.py`:
1. Add the constructor parameter after `pika_recalibrate`:
```python
        pika_calibrate_axes: Callable[[], tuple[int, dict[str, Any]]] | None = None,
```
and store it next to `self._pika_recalibrate = pika_recalibrate`:
```python
        self._pika_calibrate_axes = pika_calibrate_axes
```
2. Register the route next to `/api/pika/recalibrate`:
```python
        app.router.add_post("/api/pika/calibrate-axes", self._pika_calibrate_axes_route)
```
3. Add the handler right after `_pika_recalibrate_route` (same style as that handler):
```python
    async def _pika_calibrate_axes_route(self, _request: Any) -> Any:
        """Ask the Pika mapper (via the host helper) to re-capture its base axes."""
        from aiohttp import web
        if self._pika_calibrate_axes is None:
            return web.json_response({"ok": False, "error": "Pika 坐标轴标定未配置"}, status=404)
        status, payload = await asyncio.to_thread(self._pika_calibrate_axes)
        if status != 200:
            self._logger.warning(f"Pika axis calibration refused/failed ({status}): {payload.get('error')}")
        return web.json_response(payload, status=status)
```

- [ ] **Step 4: Bridge node**

In `web_bridge_node.py`:
1. Imports: change line 22 to `from geometry_msgs.msg import PointStamped, PoseStamped, TwistStamped` (line 23 already imports `QoSDurabilityPolicy, QoSProfile, QoSReliabilityPolicy, qos_profile_sensor_data`); next to the existing `from .pika_recalibrate import ...` add
```python
from .pika_axes import PikaAxesCache
from .pika_axis_calibration import calibrate_axes
```
2. Parameters, after `pika_command_velocity_topics`:
```python
        # Mapper Pika base axes for the :8770 坐标轴标定 button; "" hides it.
        self.declare_parameter("pika_axes_calibration_topic", "")
        self.declare_parameter("pika_base_position_topics", [""])
```
3. After `self._register_pika_subscriptions()`:
```python
        self._pika_axes = PikaAxesCache(self.get_parameter("pika_sides").value)
        self._pika_axes_topic = str(self.get_parameter("pika_axes_calibration_topic").value)
        self._register_pika_axes_subscriptions()
```
4. After `self._manifest["pika_recalibrate"] = ...`:
```python
        self._manifest["pika_axis_calibration"] = bool(self._pika_helper_url and self._pika_axes_topic)
```
5. Pass to the server, after `pika_recalibrate=...`:
```python
            pika_calibrate_axes=self._pika_calibrate_axes if self._manifest["pika_axis_calibration"] else None,
```
6. Methods, next to `_pika_recalibrate`:
```python
    def _pika_calibrate_axes(self) -> tuple[int, dict[str, Any]]:
        """Runs on the aiohttp worker thread; the helper's own timeout bounds it."""
        return calibrate_axes(
            self._pika_helper_url, self._pika_helper_timeout_sec,
            self._recording_status.get("state"), self._pika.snapshot(time.monotonic_ns()),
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
```
7. In `_send_snapshot`, define `pika_now_ns = time.monotonic_ns()` just before the `self._server.send_snapshot(` call, and replace the line `"pika": self._pika.snapshot(time.monotonic_ns()),` with:
```python
                "pika": {**self._pika.snapshot(pika_now_ns), **self._pika_axes.snapshot(pika_now_ns)},
```

- [ ] **Step 5: Config**

In `config/ros/recording.yaml`, after `pika_command_velocity_topics`:
```yaml
    # :8770 坐标轴标定: the mapper's Pika base axes (latched) and each Pika's position in
    # that base, forwarded from the Pika host. "" hides the button (it also needs pika_helper_url).
    pika_axes_calibration_topic: /pika_base/calibration
    pika_base_position_topics: [/pika_base/position_l, /pika_base/position_r]
```

- [ ] **Step 6: Run the recording tests**

```bash
PYTHONPATH=src/recording/realman_recording uv run --no-project --with pytest --with aiohttp --with pyarrow --with numpy --with pyyaml python -m pytest -q src/recording/realman_recording/test/test_web_pika_recalibrate.py src/recording/realman_recording/test/test_pika_axis_calibration.py src/recording/realman_recording/test/test_pika_axes.py src/recording/realman_recording/test/test_pika_recalibrate.py
python3 -m py_compile src/recording/realman_recording/realman_recording/web_bridge_node.py && echo compiled
```
Expected: all pass; `compiled`. (The bridge node itself needs ROS; it is exercised in Task 9.)

- [ ] **Step 7: Commit**

```bash
git add src/recording/realman_recording/realman_recording/web_bridge_node.py src/recording/realman_recording/realman_recording/web_server.py config/ros/recording.yaml src/recording/realman_recording/test/test_web_pika_recalibrate.py
git commit -m "feat(recording): /api/pika/calibrate-axes and Pika base axes in the snapshot

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

### Task 7: Page button and guided check

**Files:**
- Create: `src/recording/realman_recording/web/src/pika-axis-check.ts`
- Create: `src/recording/realman_recording/web/src/pika-axis-calibrate.ts`
- Modify: `src/recording/realman_recording/web/index.html`, `.../web/src/main.ts`, `.../web/src/styles.css`, `.../web/src/pika-view.ts` (type only)
- Create: `website/tests/recording-pika-axis.spec.ts`
- Modify: `config/recording/playwright.config.mjs`
- Rebuild: `src/recording/realman_recording/realman_recording/static/`

**Interfaces:**
- Consumes: snapshot `pika.axes`, `pika.base_positions` and manifest `pika_axis_calibration` (Task 6); route `POST /api/pika/calibrate-axes`.
- Produces: `judgeStep(step: AxisStep, baseline: number[], current: number[]): StepResult`; `initPikaAxisCalibrate(button, line) -> { enable(on: boolean): void; observe(snapshot: PikaSnapshot | undefined): void }`.

- [ ] **Step 1: Types**

In `pika-view.ts`, change the `PikaSnapshot` type to:
```ts
export type PikaAxes = { calibrated_ms: number; origin: number[]; x: number[]; y: number[]; z: number[] };
export type PikaBasePosition = { position_m: number[]; age_ms: number } | null;
export type PikaSnapshot = {
  sides: Record<string, PikaSide>;
  axes?: PikaAxes | null;
  base_positions?: Record<string, PikaBasePosition>;
};
```

- [ ] **Step 2: Pure check logic**

`pika-axis-check.ts`:
```ts
// Pure judgement of the 坐标轴标定 hand check: right Pika to the right (+Y), then forward (−X).
export type AxisStep = "right" | "forward";
export type StepResult = { state: "pending" | "pass" | "fail"; text: string };

export const AXIS_THRESHOLD_M = 0.1;

const fmt = (value: number) => `${value >= 0 ? "+" : ""}${value.toFixed(3)}`;

export function deltaText(baseline: number[], current: number[]): string {
  const [dx, dy, dz] = current.map((value, index) => value - baseline[index]);
  return `dX ${fmt(dx)}  dY ${fmt(dy)}  dZ ${fmt(dz)} m`;
}

export function judgeStep(step: AxisStep, baseline: number[], current: number[]): StepResult {
  const delta = current.map((value, index) => value - baseline[index]);
  const text = deltaText(baseline, current);
  if (step === "right") {
    if (delta[1] >= AXIS_THRESHOLD_M) return { state: "pass", text };
    if (delta[1] <= -AXIS_THRESHOLD_M) return { state: "fail", text: `Y 反了：确认左右 Pika 没放反、人站在机械臂后方，再标定一次（${text}）` };
    return { state: "pending", text };
  }
  if (delta[0] <= -AXIS_THRESHOLD_M) return { state: "pass", text };
  if (delta[0] >= AXIS_THRESHOLD_M) return { state: "fail", text: `X 反了：确认人站在机械臂后方、面向工作区，再标定一次（${text}）` };
  return { state: "pending", text };
}
```

- [ ] **Step 3: Controller**

`pika-axis-calibrate.ts`:
```ts
import { judgeStep, type AxisStep } from "./pika-axis-check";
import type { PikaSnapshot } from "./pika-view";

// 坐标轴标定: ask the mapper for new axes, wait for them, then walk the right-Pika hand check.
const CONFIRM = "站在机械臂后方、面向工作区；左 Pika 放左边、右 Pika 放右边，间隔 ≥ 20 cm，放好后不要碰。继续？";
const CALIBRATE_WAIT_MS = 20_000;
const STEP_MS = 30_000;
const STALE_MS = 1_000;
const CHECK_SIDE = "r";
const STEP_PROMPT: Record<AxisStep, string> = {
  right: "① 把右 Pika 向右移约 15 cm",
  forward: "② 把右 Pika 向前（工作区方向）移约 15 cm",
};

type Phase =
  | { kind: "idle" }
  | { kind: "waiting"; previous: number | null; until: number }
  | { kind: "step"; step: AxisStep; baseline: number[] | null; until: number; axesText: string };

type Result = { ok?: boolean; error?: string; output_tail?: string[] };

export function initPikaAxisCalibrate(button: HTMLButtonElement, line: HTMLElement) {
  let phase: Phase = { kind: "idle" };
  let lastAxesMs: number | null = null;

  function show(text: string, tone: "info" | "ok" | "warn" = "info") {
    line.hidden = false;
    line.dataset.tone = tone;
    line.textContent = text;
  }

  function finish(text: string, tone: "ok" | "warn") {
    phase = { kind: "idle" };
    button.disabled = false;
    show(text, tone);
  }

  async function run() {
    if (phase.kind !== "idle" || !window.confirm(CONFIRM)) return;
    button.disabled = true;
    const previous = lastAxesMs;
    show("标定中…");
    let status = 0;
    let result: Result = {};
    try {
      const response = await fetch("/api/pika/calibrate-axes", { method: "POST" });
      status = response.status;
      result = await response.json().catch(() => ({}));
    } catch (error) {
      result = { error: `请求失败：${String(error)}` };
    }
    if (status !== 200 || !result.ok) {
      const tail = result.output_tail?.length ? ` · ${result.output_tail.at(-1)}` : "";
      finish(`坐标轴标定失败：${result.error ?? `HTTP ${status}`}${tail}`, "warn");
      return;
    }
    phase = { kind: "waiting", previous, until: Date.now() + CALIBRATE_WAIT_MS };
    show("等待两个 Pika 静止取样…");
  }

  function axesText(snapshot: PikaSnapshot): string {
    const axes = snapshot.axes!;
    const vector = (values: number[]) => `(${values.map((value) => value.toFixed(3)).join(", ")})`;
    const time = new Date(axes.calibrated_ms).toLocaleTimeString("zh-CN", { hour12: false });
    return `已标定 ${time}  X${vector(axes.x)} Y${vector(axes.y)} Z${vector(axes.z)}`;
  }

  function observe(snapshot: PikaSnapshot | undefined) {
    const axesMs = snapshot?.axes?.calibrated_ms ?? null;
    const now = Date.now();
    if (phase.kind === "waiting") {
      if (snapshot && axesMs !== null && axesMs !== phase.previous) {
        phase = { kind: "step", step: "right", baseline: null, until: now + STEP_MS, axesText: axesText(snapshot) };
      } else if (now > phase.until) {
        finish("未完成：请把两个 Pika 静止放好，间隔 ≥ 20 cm", "warn");
      }
    }
    lastAxesMs = axesMs;
    if (phase.kind !== "step") return;
    const base = snapshot?.base_positions?.[CHECK_SIDE];
    if (!base || base.age_ms > STALE_MS) {
      show(`${phase.axesText}\n${STEP_PROMPT[phase.step]} · Pika 无数据`, "warn");
    } else if (phase.baseline === null) {
      phase.baseline = base.position_m;
      show(`${phase.axesText}\n${STEP_PROMPT[phase.step]}`);
    } else {
      const verdict = judgeStep(phase.step, phase.baseline, base.position_m);
      if (verdict.state === "fail") {
        finish(`${phase.axesText}\n${verdict.text}`, "warn");
        return;
      }
      if (verdict.state === "pass" && phase.step === "right") {
        phase = { kind: "step", step: "forward", baseline: null, until: now + STEP_MS, axesText: phase.axesText };
        show(`${phase.axesText}\n${STEP_PROMPT.forward}`);
        return;
      }
      if (verdict.state === "pass") {
        finish(`${phase.axesText}\n坐标轴正确`, "ok");
        return;
      }
      show(`${phase.axesText}\n${STEP_PROMPT[phase.step]} · ${verdict.text}`);
    }
    if (phase.kind === "step" && now > phase.until) {
      finish(`${phase.axesText}\n${STEP_PROMPT[phase.step]} 超时：没有看到足够的移动`, "warn");
    }
  }

  button.addEventListener("click", () => { void run(); });
  return {
    enable(on: boolean) { button.hidden = !on; },
    observe,
  };
}
```

- [ ] **Step 4: Markup, styles, wiring**

In `web/index.html`, inside `<span class="pika-head">` right after the `#pika-recalibrate` button, add:
```html
<button id="pika-axis-calibrate" class="button ghost small" type="button" hidden title="重新取 Pika 坐标轴（Y = 左 Pika→右 Pika，Z = 上）并引导校验">坐标轴标定</button>
```
and right after the element with `id="pika-recal-line"` add:
```html
<div id="pika-axis-line" class="pika-recal" role="status" hidden></div>
```
(match the tag that `#pika-recal-line` uses; if it is a `<p>`, use `<p>`.)

In `web/src/styles.css`, after the `.pika-recal[data-tone="warn"]` rule add:
```css
#pika-axis-line { white-space: pre-line; }
```

In `web/src/main.ts`:
1. Import: `import { initPikaAxisCalibrate } from "./pika-axis-calibrate";`
2. Manifest type: add `pika_axis_calibration?: boolean` to `Manifest`.
3. After `const pikaRecalibrate = ...`:
```ts
const pikaAxisCalibrate = initPikaAxisCalibrate($<HTMLButtonElement>("#pika-axis-calibrate"), $("#pika-axis-line"));
```
4. After `pikaRecalibrate.observe(payload.pika);`: `pikaAxisCalibrate.observe(payload.pika);`
5. After `pikaRecalibrate.enable(Boolean(manifest.pika_recalibrate));`: `pikaAxisCalibrate.enable(Boolean(manifest.pika_axis_calibration));`

- [ ] **Step 5: Write the Playwright spec**

`website/tests/recording-pika-axis.spec.ts`:
```ts
import { expect, test } from "@playwright/test";

const baseSnapshot = {
  type: "recording_snapshot",
  recording: { state: 0, detail: "实时观测", elapsed_sec: 0, remaining_sec: 0, dropped_samples: 0 },
  arms: {}, grippers: {}, preview_cameras: {},
};
const side = (name: string) => ({
  state: "live", pose_topic: `/pika_pose_${name}`, frame_id: "pika_world", position_m: [0, 0, 0],
  orientation_xyzw: [0, 0, 0, 1], pose_age_ms: 8, speed_mps: 0, command_topic: `/pika/${name}/cartesian_velocity`,
  command_active: false, command_frame_id: "", command_linear_mps: null, command_angular_radps: null, command_age_ms: null,
});
const axes = (ms: number) => ({ calibrated_ms: ms, origin: [0, 0, 0], x: [0, -0.9, 0.44], y: [0, 0.44, 0.9], z: [-1, 0, 0] });
const frame = (ms: number, right: number[]) => JSON.stringify({
  ...baseSnapshot,
  pika: {
    sides: { l: side("l"), r: side("r") }, axes: axes(ms),
    base_positions: { l: { position_m: [0, -0.15, 0], age_ms: 20 }, r: { position_m: right, age_ms: 20 } },
  },
});

async function openWithAxisButton(page: import("@playwright/test").Page) {
  await page.route("**/api/layout", async (route) => {
    const response = await route.fetch();
    route.fulfill({ response, json: { ...(await response.json()), pika_axis_calibration: true } });
  });
  page.on("dialog", (dialog) => dialog.accept());
}

test("judgeStep passes, fails and waits at ±0.10 m", async ({ page }) => {
  await page.goto("/");
  const results = await page.evaluate(async () => {
    const { judgeStep } = await import("/src/pika-axis-check.ts");
    return [
      judgeStep("right", [0, 0, 0], [0, 0.12, 0]).state,
      judgeStep("right", [0, 0, 0], [0, -0.12, 0]).state,
      judgeStep("right", [0, 0, 0], [0.3, 0.05, 0]).state,
      judgeStep("forward", [0, 0, 0], [-0.11, 0, 0]).state,
      judgeStep("forward", [0, 0, 0], [0.11, 0, 0]).state,
    ];
  });
  expect(results).toEqual(["pass", "fail", "pending", "pass", "fail"]);
});

test("坐标轴标定 waits for new axes, then passes right and forward", async ({ page }) => {
  test.setTimeout(30_000);
  let send: (text: string) => void = () => undefined;
  await page.routeWebSocket("/ws", (socket) => { send = (text) => socket.send(text); socket.send(frame(1000, [0, 0.15, 0])); });
  let posted = 0;
  await page.route("**/api/pika/calibrate-axes", (route) => { posted += 1; route.fulfill({ json: { ok: true, action: "calibrate_axes" } }); });
  await openWithAxisButton(page);
  await page.goto("/");

  const button = page.locator("#pika-axis-calibrate");
  const line = page.locator("#pika-axis-line");
  await expect(button).toBeVisible({ timeout: 15_000 });
  await button.click();
  await expect(line).toContainText("等待两个 Pika 静止取样");
  expect(posted).toBe(1);

  send(frame(2000, [0, 0.15, 0]));
  send(frame(2000, [0, 0.15, 0]));
  await expect(line).toContainText("① 把右 Pika 向右移约 15 cm");
  send(frame(2000, [0.01, 0.28, 0]));
  await expect(line).toContainText("② 把右 Pika 向前");
  send(frame(2000, [0.01, 0.28, 0]));
  send(frame(2000, [-0.12, 0.28, 0]));
  await expect(line).toContainText("坐标轴正确");
  await expect(line).toHaveAttribute("data-tone", "ok");
});

test("坐标轴标定 reports reversed Y", async ({ page }) => {
  test.setTimeout(30_000);
  let send: (text: string) => void = () => undefined;
  await page.routeWebSocket("/ws", (socket) => { send = (text) => socket.send(text); socket.send(frame(1000, [0, 0.15, 0])); });
  await page.route("**/api/pika/calibrate-axes", (route) => route.fulfill({ json: { ok: true } }));
  await openWithAxisButton(page);
  await page.goto("/");

  await page.locator("#pika-axis-calibrate").click();
  await expect(page.locator("#pika-axis-line")).toContainText("等待两个 Pika 静止取样");
  send(frame(3000, [0, 0.15, 0]));
  send(frame(3000, [0, 0.15, 0]));
  send(frame(3000, [0, 0.0, 0]));
  await expect(page.locator("#pika-axis-line")).toContainText("Y 反了");
  await expect(page.locator("#pika-axis-line")).toHaveAttribute("data-tone", "warn");
});

test("坐标轴标定 shows a refusal", async ({ page }) => {
  await page.routeWebSocket("/ws", (socket) => socket.send(frame(1000, [0, 0, 0])));
  await page.route("**/api/pika/calibrate-axes", (route) =>
    route.fulfill({ status: 409, json: { ok: false, error: "录制进行中，不能标定坐标轴" } }));
  await openWithAxisButton(page);
  await page.goto("/");
  await page.locator("#pika-axis-calibrate").click();
  await expect(page.locator("#pika-axis-line")).toContainText("录制进行中，不能标定坐标轴");
});
```

In `config/recording/playwright.config.mjs` change `testMatch`:
```js
  testMatch: ["recording-replay.spec.ts", "recording-pika-axis.spec.ts"],
```

- [ ] **Step 6: Run the Playwright spec**

```bash
cd /Users/miakho/Organizations/realman_pi-pika-axis-cal/website
npm ci
npx playwright test --config ../config/recording/playwright.config.mjs recording-pika-axis --project recording-replay
```
Expected: 4 passed. If the bundled Chromium is missing, run `npx playwright install chromium` first (project memory: the recording specs need bundled Chromium). Also run the existing Pika window test to make sure nothing broke:
```bash
npx playwright test --config ../config/recording/playwright.config.mjs recording-replay --project recording-replay -g "Pika window"
```
Expected: 1 passed.

- [ ] **Step 7: Build the committed static bundle**

```bash
cd /Users/miakho/Organizations/realman_pi-pika-axis-cal/website
npm run build:recording
cd .. && git status --short src/recording/realman_recording/realman_recording/static
```
Expected: a new `static/assets/recording-*.js` replaces the old one and `static/index.html` changes.

- [ ] **Step 8: Commit**

```bash
git add src/recording/realman_recording/web src/recording/realman_recording/realman_recording/static website/tests/recording-pika-axis.spec.ts config/recording/playwright.config.mjs
git commit -m "feat(recording): 坐标轴标定 button with a guided right/forward check

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

### Task 8: Developer manual

**Files:**
- Modify: `website/docs/development/pika-teleop.md`

- [ ] **Step 1: Add a section**

Directly after the `## 基站重标定（:8770 一键）` section (before `## 链路与已知问题`), add:

```markdown
## 坐标轴标定（:8770 一键）

**何时用**：Pika 遥操作时机械臂 Z 方向对、X/Y 反了或转了个角度。mapper 的 Pika 基准不是固定的：
它在启动后（或本按钮之后）第一次两个 Pika 都静止时取一次快照——Z = 重力反方向（上），Y = 左 Pika → 右 Pika
的水平方向，X = Y × Z——然后冻结，并直接当作每条臂的 `base_link` 方向使用。机械臂这边 l→r 是 +Y、
工作区在 −X，所以快照时必须：人站在机械臂后方面向工作区，左 Pika 在左、右 Pika 在右。放反时 X、Y
同时反向，Z 不变。2026-11-18 的「X/Y 反了」即此原因。

**按钮做什么**：「Pika 运动 3D」面板的 **坐标轴标定** 调 `POST /api/pika/calibrate-axes` → helper
`POST /calibrate_axes` → mapper 服务 `/pika_realman_mapper/calibrate_base`，清掉当前基准；mapper 随后按
原规则（静止 10 帧、水平间隔 ≥ 10 cm）重新取样，并发布 `/pika_base/calibration`。页面最多等 20 s，显示
标定时间与 X/Y/Z，然后引导校验：

1. 把右 Pika 向右移约 15 cm：dY ≥ +0.10 m 通过，≤ −0.10 m 判「Y 反了」。
2. 把右 Pika 向前（工作区方向）移约 15 cm：dX ≤ −0.10 m 通过，≥ +0.10 m 判「X 反了」。

每步最多 30 s；位置来自 `/pika_base/position_r`（10 Hz，超过 1 s 未更新显示「Pika 无数据」）。

- 录制进行中或任一侧 Pika 速度指令在发时拒绝（409）；任一侧 Pika 会话已开启时 mapper 也拒绝。
- 新基准就绪前 mapper 不会开启会话，不会用旧基准发指令。
- 与 **重标定** 的区别：重标定重启 Pika 栈并让 libsurvive 重新求解基站（解决 STALE / NO DATA）；
  坐标轴标定不重启任何进程，只重新取 Pika→机械臂的方向。
- 启用条件：helper 配置 `calibrate_axes`（`config/docker/pika_helper.json`）；`config/ros/recording.yaml`
  设置 `pika_helper_url` 与 `pika_axes_calibration_topic`；Pika 主机的 domain_bridge 转发
  `/pika_base/calibration`（reliable + transient_local）与 `/pika_base/position_{l,r}`（best_effort）。
```

- [ ] **Step 2: Build the site**

```bash
cd /Users/miakho/Organizations/realman_pi-pika-axis-cal/website
npm run build
```
Expected: build succeeds (no dead-link errors).

- [ ] **Step 3: Commit and push**

```bash
cd /Users/miakho/Organizations/realman_pi-pika-axis-cal
git add website/docs/development/pika-teleop.md
git commit -m "docs(pika): :8770 坐标轴标定 and why X/Y can flip

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
git push -u origin feat/pika-axis-calibration
```

### Task 9: Deploy and verify live (needs the user's go-ahead)

This task changes the production Pika host (enine) and SJDrealman. Ask the user before starting, follow the project deploy pattern (backup → change → verify → rollback script), and never put rollback commands in a runnable `bash` block in messages to the user.

- [ ] **Step 1: enine — mapper.** Back up `~/pika_teleop_ws/src/pika_realman_mapper` to `~/deploy-backups/pika-axis-cal-20261118/`; check out `feat/base-calibrate-service` (or after merge, `main`) in `~/pika_teleop_ws`; `colcon build --symlink-install --packages-select pika_realman_mapper`.
- [ ] **Step 2: enine — helper.** Back up `~/realman_pika_helper/`; copy `scripts/pika_process_helper.py` from the branch; add the `calibrate_axes` key to `~/realman_pika_helper/pika_helper.json` (same argv as the repo config); `systemctl --user restart realman-pika-helper`; `curl -s 127.0.0.1:8783/health`.
- [ ] **Step 3: enine — bridge.** Back up `~/pika_teleop_ws/pika_domain_bridge.yaml`; add:
  ```yaml
    /pika_base/calibration:
      type: geometry_msgs/msg/PoseStamped
      qos:
        reliability: reliable
        durability: transient_local
    /pika_base/position_l:
      type: geometry_msgs/msg/PointStamped
      qos:
        reliability: best_effort
    /pika_base/position_r:
      type: geometry_msgs/msg/PointStamped
      qos:
        reliability: best_effort
  ```
  Restart the long-lived bridge process the same way it was started (find it with `ps -ef | grep domain_bridge`), then restart the Pika stack via the helper (`POST /stop`, `POST /start`).
- [ ] **Step 4: SJD — recording.** On SJDrealman, branch `deploy/pika-axis-cal-20261118` = current deploy branch + this branch; rebuild the image; tag rollback (`pre-deploy-pika-axis-cal-20261118`); recreate only `realman_recording`.
- [ ] **Step 5: Live check.** On :8770: button visible; press it with the Pikas placed correctly; new calibration time appears within 20 s; guided check passes. Then deliberately swap the two Pikas, press again, and confirm step ① reports 「Y 反了」. Put them back and calibrate once more.
- [ ] **Step 6: Record.** Write a memory note (deploy facts, rollback paths) and update `MEMORY.md`.
