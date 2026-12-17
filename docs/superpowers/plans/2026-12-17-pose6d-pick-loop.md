# pose6d Pick Loop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `config/behavior-trees/pose6d_pick.xml` clear the whole belt in one run, taking the next photo at the transit pose while holding the current object and computing the next grasp during the drop.

**Architecture:** The detection action gets a plan start pose (the drop pose) and a "holding an object" flag; pose6d checks the path from/to that pose, scores joint travel from it and skips the held object. The `DetectPose6dTarget` leaf passes both and reports `captured` once the photo is taken. The tree becomes `Repeat(30){PickOne}`; inside `PickOne`, after `transit_back`, a `Parallel` runs the next detection and the drop (the drop waits for `captured`); the next pick starts straight from the drop pose. The executor's terminal exit stops waiting on lost cancellations after `shutdown_drain_timeout_sec`.

**Tech Stack:** ROS 2 Humble, C++17 (rclcpp, vendored bt_core/bt_nodes), Python 3 (pose6d_perception, pytest), BT XML.

Spec: `docs/superpowers/specs/2026-12-17-pose6d-pick-loop-design.md`.

## Global Constraints

- Worktree `/Users/miakho/Organizations/realman_pi-nudge`, branch `feat/pose6d-pick-loop` (from origin/main e15ddf7c). Never commit to `main`.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- `held_object_exclusion_m: 0.08` (m), validated > 0 and finite.
- Loop cap: 30 picks (`Repeat num_cycles="30"`); at the cap the run ends SUCCESS with the arm at P.
- P = `40.35,29.55,98.97,-4.26,50.20,-118.80`.
- The drop moves (`transit_back`, `drop_pose`, `capture_after_drop`, new `park_at_capture`) use `current_limits_drop_ma` and `velocity_percent="60"`; the new `next_transit` (drop pose -> next transit) uses `current_limits_ma` and `velocity_percent="60"`; every guarded move has `current_sustain_sec="0.05"`.
- The transit-pose detection (`detect_next`) has `plan_nudge` off, `screening_profiles="strict,relaxed"`, `require_drop_pose="true"`, `timeout_sec="90"`.
- No credentials, private IPs or host names in code, config or docs.
- Docs are Chinese, in `website/docs/development/` (feature is incomplete without them).

### Test commands

- pose6d (Mac): from `src/perception/pose6d_perception`:
  `PY=/private/tmp/claude-501/s/336537786258/scratchpad/venv/bin/python; PYTHONPATH=.:../pose6d_grasp_tables $PY -m pytest -q -p no:anyio test`
  (`test_node.py` needs rclpy and is skipped on the Mac; it runs in the image build.)
- Tree structure (Mac), from the repo root: `$PY -m pytest -q -p no:anyio src/behavior/realman_bt/test/test_pose6d_pick_tree.py`
- C++ (`test_terminal_exit_policy`, `test_detect_pose6d_target_node`, `test_pose6d_pick_end`): no ROS/tinyxml2 on the Mac. The controller runs them on SJDrealman in the bringup container ("SJD scratch build", below); implementers write the code and say in their report that the C++ tests are pending that build.

### SJD scratch build (controller only)

```bash
cd /Users/miakho/Organizations/realman_pi-nudge
COPYFILE_DISABLE=1 tar --no-xattrs -czf /private/tmp/claude-501/s/336537786258/scratchpad/loopws.tgz \
  src/driver/realman_msgs src/behavior/realman_bt third_party/behavior_tree_cpp config/behavior-trees
scp /private/tmp/claude-501/s/336537786258/scratchpad/loopws.tgz SJDrealman:/tmp/loopws.tgz
ssh SJDrealman 'docker cp /tmp/loopws.tgz realman_pi-realman_bringup_remote-1:/tmp/loopws.tgz && docker exec realman_pi-realman_bringup_remote-1 bash -c "rm -rf /tmp/loopws && mkdir -p /tmp/loopws && cd /tmp/loopws && tar -xzf /tmp/loopws.tgz && source /opt/ros/humble/setup.bash && source /opt/rm65_ws/install/setup.bash && colcon build --packages-select realman_msgs realman_bt --cmake-args -DBUILD_TESTING=ON 2>&1 | tail -5 && colcon test --packages-select realman_bt --ctest-args -R \"test_terminal_exit_policy|test_detect_pose6d_target_node|test_pose6d_pick_end\" 2>&1 | tail -5; colcon test-result --verbose | tail -20"'
```

Expected: build finishes, the three ctests (all registered in `realman_bt/CMakeLists.txt`) pass: `0 errors, 0 failures`. The executor's cancellation-drain timer keeps running after `stop()`, so Task 1's deadline is re-checked every 50 ms while a drain is pending.

---

### Task 1: Executor exits after a terminal tree even when a cancellation is lost; registers Parallel and ForceSuccess

Run 145 (2026-12-17): the tree reached SUCCESS but the executor waited 4+ minutes on a MoveJ cancellation drain whose goal response never came. `shutdown_drain_timeout_sec` (10 s) only bounded the `/shutdown` service path.

**Files:**
- Modify: `src/behavior/realman_bt/include/realman_bt/terminal_exit_policy.hpp`
- Modify: `src/behavior/realman_bt/include/realman_bt/realman_bt_executor_node.hpp` (members near line 90)
- Modify: `src/behavior/realman_bt/src/realman_bt_executor_node.cpp` (includes ~line 12-22, registrations ~line 172-182, terminal branch ~line 342-348, `requestProcessExitIfReady` ~line 574)
- Test: `src/behavior/realman_bt/test/test_terminal_exit_policy.cpp`
- Test: `src/behavior/realman_bt/test/test_pose6d_pick_tree.py`
- Docs: `website/docs/development/behavior-tree-control.md` (paragraph at ~line 299 about `shutdown_drain_timeout_sec`)

**Interfaces:**
- Produces: `TerminalExitPolicy::shouldExit(std::size_t pending_cancellation_drains, bool drain_timed_out = false) const`; node types `"Parallel"` (`bt_nodes::ParallelNode`, ports `success_count`, `failure_count`) and `"ForceSuccess"` (`bt_nodes::ForceSuccessNode`) available to every tree run by `realman_bt_executor`.

- [ ] **Step 1: Write the failing tests**

Append to `main()` in `test/test_terminal_exit_policy.cpp`, before `return 0;`:

```cpp
  // 2026-12-17 run 145: a lost MoveJ goal response left a drain pending forever; after the drain
  // deadline a terminal tree exits anyway.
  realman_bt::TerminalExitPolicy stuck(true);
  stuck.markTerminal(true);
  if (stuck.shouldExit(1)) return 12;
  if (stuck.shouldExit(1, false)) return 13;
  if (!stuck.shouldExit(1, true)) return 14;
  realman_bt::TerminalExitPolicy not_terminal(true);
  if (not_terminal.shouldExit(1, true)) return 15;
  realman_bt::TerminalExitPolicy disabled_late(false);
  disabled_late.markTerminal(true);
  if (disabled_late.shouldExit(1, true)) return 16;
```

Append to `src/behavior/realman_bt/test/test_pose6d_pick_tree.py`:

```python
import re

EXECUTOR = ROOT / "src/behavior/realman_bt/src/realman_bt_executor_node.cpp"


def _registered_node_types():
    return set(re.findall(r'registerNodeType<[^>]+>\("(\w+)"\)', EXECUTOR.read_text()))


def test_the_executor_registers_parallel_and_force_success():
    """The loop tree runs the next detection beside the drop (Parallel) and never lets the photo wait fail
    the drop (ForceSuccess)."""
    assert {"Parallel", "ForceSuccess"} <= _registered_node_types()


def test_the_executor_registers_every_node_the_pick_tree_uses():
    used = {node.tag for node in ET.parse(TREE).getroot().iter()} - {"root", "BehaviorTree", "SubTree"}
    assert used <= _registered_node_types(), sorted(used - _registered_node_types())
```

- [ ] **Step 2: Run the Python test to verify it fails**

Run: `$PY -m pytest -q -p no:anyio src/behavior/realman_bt/test/test_pose6d_pick_tree.py -k executor`
Expected: `test_the_executor_registers_parallel_and_force_success` FAILS (`Parallel`, `ForceSuccess` missing); the other passes.

- [ ] **Step 3: Implement**

`terminal_exit_policy.hpp`, replace `shouldExit`:

```cpp
  // drain_timed_out: the executor's shutdown_drain_timeout_sec has passed since the terminal tick; a
  // cancellation whose goal response was lost then no longer keeps the process alive.
  bool shouldExit(std::size_t pending_cancellation_drains, bool drain_timed_out = false) const {
    return enabled_ && terminal_ && (pending_cancellation_drains == 0 || drain_timed_out);
  }
```

`realman_bt_executor_node.hpp`: add `#include <optional>` with the other includes and, after `std::chrono::steady_clock::time_point shutdown_deadline_;`:

```cpp
  // Set at the terminal tick: requestProcessExitIfReady() stops waiting for pending cancellation drains
  // after shutdown_drain_timeout_sec (the drain timer keeps calling it every 50 ms while drains are pending).
  std::optional<std::chrono::steady_clock::time_point> terminal_drain_deadline_;
```

`realman_bt_executor_node.cpp`:
- includes, after `#include "bt_nodes/control/fallback_node.hpp"`: `#include "bt_nodes/control/parallel_node.hpp"`; after `#include "bt_nodes/decorator/repeat_node.hpp"`: `#include "bt_nodes/decorator/force_success_node.hpp"`.
- registrations, after `factory_.registerNodeType<bt_nodes::FallbackNode>("Fallback");`:
  ```cpp
  factory_.registerNodeType<bt_nodes::ParallelNode>("Parallel");
  factory_.registerNodeType<bt_nodes::ForceSuccessNode>("ForceSuccess");
  ```
- terminal branch: right after `terminal_exit_policy_.markTerminal(status == bt_core::NodeStatus::SUCCESS);` add
  ```cpp
    terminal_drain_deadline_ = std::chrono::steady_clock::now() +
                               std::chrono::duration_cast<std::chrono::steady_clock::duration>(
                                   std::chrono::duration<double>(shutdown_drain_timeout_sec_));
  ```
- replace `requestProcessExitIfReady()`:
  ```cpp
  void RealmanBtExecutorNode::requestProcessExitIfReady() {
    const std::size_t pending = pendingCancellationCount();
    const bool drain_timed_out = terminal_drain_deadline_.has_value() &&
                                 std::chrono::steady_clock::now() >= *terminal_drain_deadline_;
    if (!terminal_exit_policy_.shouldExit(pending, drain_timed_out)) return;
    if (pending > 0) {
      RCLCPP_WARN(get_logger(),
                  "exiting with %zu cancellation drain(s) still pending %.1f s after the tree finished",
                  pending, shutdown_drain_timeout_sec_);
    }
    flushSnapshot();
    RCLCPP_INFO(get_logger(), "terminal cleanup complete; exiting behavior-tree executor");
    get_node_base_interface()->get_context()->shutdown(
        "behavior tree reached a terminal state");
  }
  ```

Docs, `behavior-tree-control.md` ~line 299: add one sentence after the existing description: 树自己结束（SUCCESS/FAILURE，`exit_on_terminal=true`）时同样最多等 `shutdown_drain_timeout_sec`：2026-12-17 run 145 一个 MoveJ 的 goal 回复丢失，取消排队一直挂着，进程在树结束后 4 分钟仍未退出；现在超时后告警并退出。

- [ ] **Step 4: Run tests**

Run: `$PY -m pytest -q -p no:anyio src/behavior/realman_bt/test/test_pose6d_pick_tree.py`
Expected: all pass. `test_terminal_exit_policy` runs in the SJD scratch build (controller).

- [ ] **Step 5: Commit**

```bash
git add src/behavior/realman_bt website/docs/development/behavior-tree-control.md
git commit -m "fix(bt): exit after a finished tree even when a cancellation drain is stuck; register Parallel and ForceSuccess

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Detection goal carries a plan start pose; pose6d plans and scores travel from it

**Files:**
- Modify: `src/driver/realman_msgs/action/DetectGraspTarget.action` (goal section, after `previous_nudge_direction`)
- Modify: `src/perception/pose6d_perception/pose6d_perception/node.py` (goal validation ~line 289-297, `detect(...)` call ~line 335-342)
- Modify: `src/perception/pose6d_perception/pose6d_perception/pipeline.py` (`_motion_planner` line 72, `_screen_instance` line 101, `_screen_table_instance` line 137, `detect` line 343)
- Modify: `src/perception/pose6d_perception/pose6d_perception/grasp_screening.py` (`screen_gripper_grasps` line 143, travel line 267)
- Modify: `src/perception/pose6d_perception/pose6d_perception/table_screening.py` (`screen_table_grasps` line 59, travel line 199)
- Test: `src/perception/pose6d_perception/test/test_pipeline.py`, `src/perception/pose6d_perception/test/test_node.py`

**Interfaces:**
- Produces (action goal): `float64[] plan_start_joint_degrees` and `bool holding_object` (the latter is used in Task 3).
- Produces (Python): `detect(..., plan_start_joint_degrees=None, holding_object=False)`; `trace["plan_start_joint_degrees"]` = the planner start (list of 6 floats) or None without a planner; `_motion_planner(frame, settings, ik_port, obs, start_joint_degrees=None)`; `screen_gripper_grasps(..., travel_reference_degrees=None)`, `screen_table_grasps(..., travel_reference_degrees=None)`.

- [ ] **Step 1: Write the failing tests**

Append to `test/test_pipeline.py` (after `test_a_frame_without_arm_states_is_not_checked_and_says_so`):

```python
# 2026-12-17 pick loop: the next detection runs at the transit pose holding the last object, but the arm will start
# the next pick from the drop pose, so the path check and the joint-travel scores start there.
def test_the_plan_starts_at_the_capture_joints_by_default():
    trace = {}
    outcome = detect(motion_frame(), "plug", motion_settings(), FakeVision(), ik(), trace=trace)
    assert outcome.reason == "ok", outcome.message
    assert trace["plan_start_joint_degrees"] == pytest.approx(np.rad2deg(motion_frame()["joint_positions_rad"]).tolist())


def test_a_given_plan_start_drives_the_plan_and_the_joint_travel():
    trace = {}
    outcome = detect(motion_frame(), "plug", motion_settings(), FakeVision(), ik(), trace=trace,
                     plan_start_joint_degrees=[1, 2, 3, 4, 5, 6])
    assert outcome.reason == "ok", outcome.message
    assert trace["plan_start_joint_degrees"] == [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    # The fake IK answers [1..6] everywhere: from that start no joint has to move.
    travels = [c["joint_travel_score_deg"] for cs in trace["candidates"].values() for c in cs]
    assert travels and all(t == pytest.approx(0.0) for t in travels)
    default = {}
    detect(motion_frame(), "plug", motion_settings(), FakeVision(), ik(), trace=default)
    assert all(c["joint_travel_score_deg"] > 0 for cs in default["candidates"].values() for c in cs)
```

In `test/test_node.py`, extend the `@pytest.mark.parametrize("fields", [...])` list of `test_bad_avoid_list_is_invalid_goal` with:

```python
                                    {"plan_start_joint_degrees": [1.0, 2.0, 3.0]},
                                    {"plan_start_joint_degrees": [1.0, 2.0, 3.0, 4.0, 5.0, float("nan")]},
```

- [ ] **Step 2: Run to verify they fail**

Run (from `src/perception/pose6d_perception`): `PYTHONPATH=.:../pose6d_grasp_tables $PY -m pytest -q -p no:anyio test/test_pipeline.py -k "plan_start"`
Expected: FAIL (`KeyError: 'plan_start_joint_degrees'` / unexpected keyword argument).

- [ ] **Step 3: Implement**

`DetectGraspTarget.action`, goal section, after the `previous_nudge_direction` line:

```
float64[] plan_start_joint_degrees  # empty = the joints at the photo; else 6 joint degrees (the pick loop sends the
                                    # drop pose): the path is checked from and back to them and joint travel is
                                    # scored from them
bool holding_object                 # the gripper holds an object: skip every instance whose origin lies within
                                    # grasp_selection.held_object_exclusion_m of the pad centre at the photo
```

`node.py`, after the `previous_nudge_direction` check:

```python
        start = [float(v) for v in goal.plan_start_joint_degrees]
        if start and (len(start) != 6 or not np.all(np.isfinite(start))):
            return DetectionOutcome("invalid_goal", "plan_start_joint_degrees must be empty or six joint degrees")
```

and in the `detect(...)` call add `plan_start_joint_degrees=start or None,` after `previous_nudge_direction=previous or None` (keep the closing parenthesis).

`pipeline.py`:

```python
def _motion_planner(frame, settings, ik_port, obs, start_joint_degrees=None):
    """The arm-clearance planner for this capture, or None when motion_plan is off or the frame has no arm states
    (replayed bundles). ``start_joint_degrees`` (6 values) is where the arm starts and ends the checked path; None
    = the capture-time joints."""
    config = getattr(settings, "motion_plan", None)
    if config is None or not config["enabled"] or frame.get("arm_states") is None:
        return None
    scene = ArmScene.from_layout(config["layout"], settings.profile["arm"], frame["arm_states"], config)
    start = (np.rad2deg(obs["joint_positions_rad"]).tolist() if start_joint_degrees is None
             else [float(v) for v in start_joint_degrees])
    return MotionPlanner(config, scene, ik_port, obs["T_base_camera"], settings.T_flange_tcp, start,
                         settings.joint_limits_degrees, drop_joint_degrees=settings.profile.get("drop_joint_degrees"))
```

In `_screen_instance`, add to the `screen_gripper_grasps(...)` call: `travel_reference_degrees=None if planner is None else planner.start,`.
In `_screen_table_instance`, add to the `screen_table_grasps(...)` call: `travel_reference_degrees=None if planner is None else planner.start,`.

`detect` signature: add `plan_start_joint_degrees=None, holding_object=False` after `previous_nudge_direction=None`; docstring paragraph:
```
    ``plan_start_joint_degrees`` (6 values, or None = the capture-time joints) is where the arm starts the next pick:
    the motion plan checks the path from and back to it, and joint travel is scored from it (the IK seeds stay
    the capture-time joints). ``holding_object`` skips the object the gripper holds (see Task 3).
```
Replace `planner = _motion_planner(frame, settings, ik_port, obs)` with:
```python
        planner = _motion_planner(frame, settings, ik_port, obs, plan_start_joint_degrees)
        trace["plan_start_joint_degrees"] = None if planner is None else list(planner.start)
```
(`holding_object` is accepted but unused until Task 3.)

`grasp_screening.py` `screen_gripper_grasps`: add keyword `travel_reference_degrees=None` after `base_frame="base"`; after `q_ref = np.asarray(joint_reference_degrees, dtype=np.float64)` add
```python
    # Joint travel is scored from where the next pick starts (the pick loop: the drop pose); IK stays seeded at q_ref.
    q_travel = q_ref if travel_reference_degrees is None else np.asarray(travel_reference_degrees, dtype=np.float64)
```
and change the travel line to `travel_score = weighted_joint_travel(prepare_ik["joint_solution_degrees"], q_travel, weights)`.

`table_screening.py` `screen_table_grasps`: same keyword after `sweep_cache=None`, same `q_travel` line after `q_ref = ...`, and `travel = weighted_joint_travel(prepare_ik["joint_solution_degrees"], q_travel, weights)`.

- [ ] **Step 4: Run all pose6d tests**

Run: `PYTHONPATH=.:../pose6d_grasp_tables $PY -m pytest -q -p no:anyio test`
Expected: all pass (398 + 2 new, 1+ skipped).

- [ ] **Step 5: Commit**

```bash
git add src/driver/realman_msgs/action/DetectGraspTarget.action src/perception/pose6d_perception
git commit -m "feat(pose6d): plan and score joint travel from a given start pose

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: pose6d skips the object the gripper holds

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/grasp_screening.py` (`validate_grasp_selection_config`, line 22)
- Modify: `src/perception/pose6d_perception/pose6d_perception/pipeline.py` (`_screen_all` line 193, new helpers next to `avoided_by` line 302, `detect`)
- Modify: `src/perception/pose6d_perception/pose6d_perception/selection.py` (unavailable reasons ~line 57)
- Modify: `src/perception/pose6d_perception/pose6d_perception/node.py` (`detect(...)` call)
- Modify: `config/ros/pose6d_perception.yaml` (`grasp_selection:` section)
- Test: `src/perception/pose6d_perception/test/test_pipeline.py`, `src/perception/pose6d_perception/test/test_grasp_screening.py`
- Docs: `website/docs/development/pose6d-perception.md` (Goal 字段 table ~line 123, 配置 section ~line 457)

**Interfaces:**
- Consumes: `detect(..., holding_object=False)` and goal field `holding_object` from Task 2.
- Produces: `settings.selection["held_object_exclusion_m"]` (float, default 0.08); `held_pad_centre(T_base_camera, T_flange_color, T_flange_tcp) -> np.ndarray (3,)`; row `selection_reason == "HELD_OBJECT"`.

- [ ] **Step 1: Write the failing tests**

`test/test_grasp_screening.py` (append):

```python
def test_held_object_exclusion_defaults_to_8_cm_and_must_be_positive():
    assert validate_grasp_selection_config({})["held_object_exclusion_m"] == 0.08
    assert validate_grasp_selection_config({"held_object_exclusion_m": 0.05})["held_object_exclusion_m"] == 0.05
    for bad in (0, -0.01, float("nan"), "0.1"):
        with pytest.raises(ValueError, match="held_object_exclusion_m"):
            validate_grasp_selection_config({"held_object_exclusion_m": bad})
```
(Add `import pytest` / `from pose6d_perception.grasp_screening import validate_grasp_selection_config` at the top if missing.)

`test/test_pipeline.py` (append after the avoid tests):

```python
# 2026-12-17 pick loop: the photo for the next pick is taken holding the last object; FakeVision's object sits at
# base (0, 0, 0.5) and the camera at base (0, 0, 1) looking down. With T_flange_tcp = I the pad centre is the
# flange origin, T_flange_color 0.45 m behind the flange puts it at base z 0.55 (5 cm from the object).
def _holding(behind_m):
    value = settings()
    value.T_flange_color = np.array([[1., 0, 0, 0], [0, 1., 0, 0], [0, 0, 1., -behind_m], [0, 0, 0, 1.]])
    return value


def test_the_held_object_is_skipped():
    trace = {}
    outcome = detect(frame(), "plug", _holding(0.45), FakeVision(), ik(), trace=trace, holding_object=True)
    assert outcome.reason == "no_candidate"
    assert trace["rows"][0]["selection_reason"] == "HELD_OBJECT"
    assert "夹爪正拿着" in outcome.message


def test_an_object_away_from_the_pads_is_kept_while_holding():
    trace = {}
    outcome = detect(frame(), "plug", _holding(0.30), FakeVision(), ik(), trace=trace, holding_object=True)
    assert outcome.reason == "ok", outcome.message
    assert trace["rows"][0]["selection_status"] == "eligible"


def test_not_holding_never_skips_the_object_at_the_pads():
    outcome = detect(frame(), "plug", _holding(0.45), FakeVision(), ik())
    assert outcome.reason == "ok", outcome.message


def test_holding_without_a_hand_eye_calibration_is_an_invalid_goal():
    outcome = detect(frame(), "plug", settings(), FakeVision(), ik(), holding_object=True)
    assert outcome.reason == "invalid_goal" and "T_flange_color" in outcome.message
```

- [ ] **Step 2: Run to verify they fail**

Run: `PYTHONPATH=.:../pose6d_grasp_tables $PY -m pytest -q -p no:anyio test -k "held or holding"`
Expected: FAIL (missing key / no skip).

- [ ] **Step 3: Implement**

`grasp_screening.py` `validate_grasp_selection_config`: add `"held_object_exclusion_m": 0.08,` to the defaults dict, and before `values["joint_travel_weights"] = weights.tolist()`:
```python
    held = values["held_object_exclusion_m"]
    if type(held) not in (int, float) or not math.isfinite(held) or held <= 0:
        raise ValueError("grasp_selection.held_object_exclusion_m must be a positive distance in metres")
    values["held_object_exclusion_m"] = float(held)
```

`pipeline.py`, next to `avoided_by`:
```python
def held_pad_centre(T_base_camera, T_flange_color, T_flange_tcp):
    """Base-frame position of the gripper pad centre (the tool TCP) at the photo: base<-camera, camera<-flange,
    flange<-tcp."""
    base_tcp = (np.asarray(T_base_camera, dtype=np.float64) @ np.linalg.inv(np.asarray(T_flange_color, dtype=np.float64))
                @ np.asarray(T_flange_tcp, dtype=np.float64))
    return base_tcp[:3, 3]


def held_distance(base_object, centre_m, radius_m):
    """Distance (m) from the object origin to the pad centre when it is within radius_m, else None."""
    distance = float(np.linalg.norm(np.asarray(base_object, dtype=np.float64)[:3, 3] - np.asarray(centre_m)))
    return distance if distance <= radius_m else None
```

`_screen_all`: add keyword params `held_centre_m=None, held_radius_m=0.0` at the end of the signature (after `memo=None`). In the loop replace the `avoided = outside = None` block and the following `if outside ... elif avoided` head with:
```python
        avoided = outside = held = None
        if item.get("status") == "ok" and item.get("pose_reliable") is True:
            base_object = np.asarray(obs["T_base_camera"], dtype=np.float64) @ np.asarray(
                item["pose_camera_object"], dtype=np.float64)
            outside = outside_workspace(base_object, settings.profile["workspace_m"])
            if outside is None and held_centre_m is not None:
                held = held_distance(base_object, held_centre_m, held_radius_m)
            if outside is None and held is None and len(avoid_positions_m):
                avoided = avoided_by(base_object, avoid_positions_m, avoid_radius_m)
        if outside is not None:
            row.update(selection_status="unavailable", selection_reason="OBJECT_OUTSIDE_WORKSPACE",
                       grasp_block_reason=f"物体原点在工作区外（{outside}）")
        elif held is not None:
            row.update(selection_status="unavailable", selection_reason="HELD_OBJECT",
                       grasp_block_reason=f"夹爪正拿着的物体（距夹爪中心 {held * 1000:.0f} mm）")
        elif avoided is not None:
```
(the rest of the `elif avoided` branch and below stays.)

`detect`: right after `if frame["T_base_camera"] is None: return ...` add
```python
    held_centre = None
    if holding_object:
        T_flange_color = getattr(settings, "T_flange_color", None)
        if T_flange_color is None:
            return DetectionOutcome("invalid_goal", "holding_object needs the hand-eye calibration T_flange_color")
        held_centre = held_pad_centre(frame["T_base_camera"], T_flange_color, settings.T_flange_tcp)
```
and pass to `_screen_all(...)`: `held_centre_m=held_centre, held_radius_m=settings.selection["held_object_exclusion_m"]`. Extend the docstring sentence about `holding_object`: "skips every instance whose object origin lies within ``grasp_selection.held_object_exclusion_m`` of the pad centre at the photo (selection_reason HELD_OBJECT, no screening)".

`selection.py`, after the `AVOIDED` branch:
```python
            elif reason_code == "HELD_OBJECT":
                reason = f"跳过：{item.get('grasp_block_reason') or '夹爪正拿着的物体'}"
```

`node.py` `detect(...)` call: add `holding_object=bool(goal.holding_object),`.

`config/ros/pose6d_perception.yaml`, in `grasp_selection:` add:
```yaml
  # Pick loop (2026-12-17): the next photo is taken holding the last object at its transit pose; an object whose
  # origin lies within this distance (m) of the pad centre is that held object and is never a target.
  held_object_exclusion_m: 0.08
```

Docs `pose6d-perception.md`: in the Goal 字段 table add rows for `plan_start_joint_degrees`（`float64[]`，空 = 拍照时的关节；6 个值（抓取循环发放料位姿）时路径检查从该位姿出发并回到该位姿，关节行程也从它算；不是 6 个有限值时 `invalid_goal`）and `holding_object`（`bool`，夹爪正拿着物体：原点距拍照时夹爪中心 `held_object_exclusion_m` 内的实例跳过，原因「跳过：夹爪正拿着的物体（距夹爪中心 N mm）」；没有手眼标定时 `invalid_goal`）. In 配置, document `grasp_selection.held_object_exclusion_m`（默认 0.08 m，> 0）.

- [ ] **Step 4: Run all pose6d tests**

Run: `PYTHONPATH=.:../pose6d_grasp_tables $PY -m pytest -q -p no:anyio test`
Expected: all pass (`test_config.py` loads the real `pose6d_perception.yaml`, so it checks the new key validates).

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception config/ros/pose6d_perception.yaml website/docs/development/pose6d-perception.md
git commit -m "feat(pose6d): skip the object the gripper holds

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: DetectPose6dTarget passes the plan start and holding flag and reports `captured`

**Files:**
- Modify: `src/behavior/realman_bt/include/realman_bt/detect_pose6d_target_node.hpp`
- Modify: `src/behavior/realman_bt/src/detect_pose6d_target_node.cpp` (`providedPorts` line 85, `start()` line 160, `poll()` line 287, send options ~line 391)
- Test: `src/behavior/realman_bt/test/test_detect_pose6d_target_node.cpp`
- Docs: `website/docs/development/pose6d-perception.md` (端口表 ~line 186, Feedback 字段 ~line 161)

**Interfaces:**
- Consumes: goal fields `plan_start_joint_degrees`, `holding_object` (Task 2).
- Produces: free function `std::vector<double> realman_bt::parseJointDegreesList(const std::string& text)`; ports `plan_start_joint_degrees` (in, string), `holding_object` (in, bool), `captured` (out, bool, written only when remapped).

- [ ] **Step 1: Write the failing tests**

In `test_detect_pose6d_target_node.cpp`:

1. After the `parseAvoidPositions` asserts at the top of `main()`:
```cpp
  assert(realman_bt::parseJointDegreesList("").empty() && realman_bt::parseJointDegreesList("  ").empty());
  assert((realman_bt::parseJointDegreesList("-58.58,27.72,102.91,-4.16,49.57,-11.98") ==
          std::vector<double>{-58.58, 27.72, 102.91, -4.16, 49.57, -11.98}));
  for (const char* bad : {"1,2,3", "1,2,3,4,5,6,7", "1,2,3,4,5,x", "1,2,3,4,5,nan", "1,2,3,4,5,6,", "1,2,3,4,5,6x"}) {
    bool threw = false;
    try { realman_bt::parseJointDegreesList(bad); } catch (const std::invalid_argument&) { threw = true; }
    assert(threw);
  }
```
2. In the invalid-port list add `{"plan_start_joint_degrees", "1,2,3"}, {"holding_object", "maybe"}`.
3. `ServerState`: add
```cpp
  std::atomic<int> last_plan_start_size{-1};
  std::atomic<bool> last_holding{false};
  // mode 9: publish "capture", hold until release_capture, publish "segment", hold until release_result, then ok.
  std::atomic<bool> release_capture{false};
  std::atomic<bool> release_result{false};
```
In the goal callback, next to `state.last_previous_size = ...`:
```cpp
        state.last_plan_start_size = static_cast<int>(goal->plan_start_joint_degrees.size());
        state.last_holding = goal->holding_object;
```
In the execute thread, right after `auto result = std::make_shared<Action::Result>();`:
```cpp
          if (state.mode == 9) {
            auto feedback = std::make_shared<Action::Feedback>();
            const auto limit = std::chrono::steady_clock::now() + std::chrono::seconds(10);
            feedback->stage = "capture";
            handle->publish_feedback(feedback);
            while (!state.release_capture.load() && std::chrono::steady_clock::now() < limit) {
              std::this_thread::sleep_for(std::chrono::milliseconds(5));
            }
            feedback->stage = "segment";
            handle->publish_feedback(feedback);
            while (!state.release_result.load() && std::chrono::steady_clock::now() < limit) {
              std::this_thread::sleep_for(std::chrono::milliseconds(5));
            }
          }
```
(mode 9 then falls through to the ok result branch.)
4. New block after the `// ok: SUCCESS and every output written.` block:
```cpp
  // captured: false while pose6d is still at the capture stage, true once a later stage is reported (before the
  // result); the plan start and holding flag reach the goal.
  {
    Fixture f;
    state.mode = 9;
    state.release_capture = false;
    state.release_result = false;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    auto config = f.config(ros_node.get(), false, "10");
    config.port_values["plan_start_joint_degrees"] = "1,2,3,4,5,6";
    config.port_values["holding_object"] = "true";
    config.port_remap["captured"] = "captured";
    Node node("captured", config);
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (!state.busy.load() && std::chrono::steady_clock::now() < deadline) {
      assert(node.executeTick() == bt_core::NodeStatus::RUNNING);
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    assert(state.busy.load());
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    assert(node.executeTick() == bt_core::NodeStatus::RUNNING);
    assert(!f.blackboard->get<bool>("captured").value_or(true));
    assert(state.last_plan_start_size == 6 && state.last_holding);
    state.release_capture = true;
    deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (!f.blackboard->get<bool>("captured").value_or(false) && std::chrono::steady_clock::now() < deadline) {
      assert(node.executeTick() == bt_core::NodeStatus::RUNNING);
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    assert(f.blackboard->get<bool>("captured").value_or(false));
    state.release_result = true;
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    state.mode = 0;
  }

  // Without the new ports the goal carries an empty start and holding_object=false.
  {
    Fixture f;
    state.mode = 0;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    Node node("defaults", f.config(ros_node.get(), false));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    assert(state.last_plan_start_size == 0 && !state.last_holding);
    assert(!f.blackboard->get<bool>("captured").has_value());   // unremapped: never written
  }
```

- [ ] **Step 2: Verify the tests fail to build** (controller, SJD scratch build): `parseJointDegreesList` undeclared.

- [ ] **Step 3: Implement**

Header: declare after `parseAvoidPositions`:
```cpp
// "a,b,c,d,e,f" (deg) -> 6 values; empty/blank -> {}; anything else throws std::invalid_argument.
std::vector<double> parseJointDegreesList(const std::string& text);
```
private members: `void markCaptured();` and
```cpp
  // Set by the feedback callback (executor thread) once pose6d reports a stage after "capture"; one per run, so a
  // transient resend keeps it.
  std::shared_ptr<std::atomic<bool>> captured_state_{std::make_shared<std::atomic<bool>>(false)};
```

Source, next to `parseAvoidPositions`:
```cpp
std::vector<double> parseJointDegreesList(const std::string& text) {
  std::vector<double> values;
  if (text.find_first_not_of(" \t") == std::string::npos) return values;
  const std::invalid_argument bad("plan_start_joint_degrees must be empty or six joint degrees a,b,c,d,e,f");
  if (text.back() == ',') throw bad;
  std::istringstream stream(text);
  std::string item;
  while (std::getline(stream, item, ',')) {
    std::size_t used = 0;
    double value = 0.0;
    try {
      value = std::stod(item, &used);
    } catch (const std::exception&) {
      throw bad;
    }
    if (item.find_first_not_of(" \t", used) != std::string::npos || !std::isfinite(value)) throw bad;
    values.push_back(value);
  }
  if (values.size() != 6) throw bad;
  return values;
}
```

`providedPorts()`, after `plan_nudge`:
```cpp
      bt_core::InputPort<std::string>("plan_start_joint_degrees", "",
                                      "a,b,c,d,e,f (deg): pose6d checks the path from and back to these joints and "
                                      "scores joint travel from them; empty = the joints at the photo"),
      bt_core::InputPort<bool>("holding_object", "false",
                               "True while the gripper holds an object: pose6d skips objects within "
                               "held_object_exclusion_m of the pads"),
      bt_core::OutputPort<bool>("captured",
                                "False when a detection starts, true once pose6d reports a stage after capture or "
                                "a result arrives (the photo is taken: the arm may move). Written only when remapped"),
```

`markCaptured()`:
```cpp
void DetectPose6dTargetNode::markCaptured() {
  if (config().port_remap.count("captured")) setOutput<bool>("captured", true);
}
```

`start()`:
- right after `setOutput<bool>("objects_seen", false);`:
```cpp
  captured_state_ = std::make_shared<std::atomic<bool>>(false);
  if (config().port_remap.count("captured")) setOutput<bool>("captured", false);
```
- after the `avoid_radius_m` check (before `if (getInput<bool>("dry_run")...`):
```cpp
  std::vector<double> plan_start;
  try {
    plan_start = parseJointDegreesList(
        given("plan_start_joint_degrees") ? getInput<std::string>("plan_start_joint_degrees").value_or("") : "");
  } catch (const std::exception& error) {
    return fail(error.what());
  }
  const auto holding_literal = config().port_values.find("holding_object");
  if (holding_literal != config().port_values.end() && !isBoolLiteral(holding_literal->second)) {
    return fail("holding_object must be true or false");
  }
  const bool holding = given("holding_object") && getInput<bool>("holding_object").value_or(false);
```
- in the dry-run branch, before `return bt_core::NodeStatus::SUCCESS;`: `markCaptured();`
- after `goal_.previous_nudge_direction = last_nudge_direction_;`:
```cpp
  goal_.plan_start_joint_degrees = plan_start;
  goal_.holding_object = holding;
```

`poll()`:
- first statement after `using namespace std::chrono_literals;`: `if (captured_state_->load()) markCaptured();`
- in the result-ready branch, right after `const auto wrapped = result_future_.get();`: `markCaptured();`
- in the send block, after `options.goal_response_callback = ...;`:
```cpp
    auto captured = captured_state_;
    options.feedback_callback = [captured](GoalHandle::SharedPtr,
                                           const std::shared_ptr<const Action::Feedback> feedback) {
      if (feedback && feedback->stage != "capture") captured->store(true);
    };
```

Docs `pose6d-perception.md` 端口表: add rows `plan_start_joint_degrees`（in，`string`，空，放进 goal）, `holding_object`（in，`bool`，`false`）, `captured`（out，`bool`：goal 开始时 false，收到 capture 之后的阶段反馈或结果时 true；只在重映射时写）. Feedback 字段: one sentence that the leaf turns the first non-`capture` stage into `captured=true`.

- [ ] **Step 4: Run tests** (controller, SJD scratch build): `test_detect_pose6d_target_node` passes.

- [ ] **Step 5: Commit**

```bash
git add src/behavior/realman_bt website/docs/development/pose6d-perception.md
git commit -m "feat(bt): DetectPose6dTarget sends the plan start and holding flag and reports captured

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: pose6d_pick.xml loops until the belt is empty

**Files:**
- Modify: `config/behavior-trees/pose6d_pick.xml` (MainTree; new subtree `PickOne`; header comment)
- Test: `src/behavior/realman_bt/test/test_pose6d_pick_tree.py`
- Docs: `website/docs/development/pose6d-perception.md` (## 行为树抓取 pose6d_pick.xml, ~line 284)

**Interfaces:**
- Consumes: ports from Task 4; node types `Repeat`, `Parallel`, `ForceSuccess` (Task 1).
- Produces blackboard keys: `have_next`, `next_used`, `next_captured`, `next_done`, `next_fault`, `next_seen`, `next_transit_joint_degrees`, `next_prepare_joint_degrees`, `next_prepare_pose`, `next_grasp_pose`, `next_required_opening_m`, `next_grasp_width_m`, `next_object_position`, `next_drop_joint_degrees`; motion names `next_transit`, `park_at_capture`; end name `stopped_on_fault` reused for a failed next detection.

- [ ] **Step 1: Write the failing tests**

In `test_pose6d_pick_tree.py`:

1. Below `_trees()` add:
```python
def _pick():
    return _trees()["PickOne"]
```
2. Replace `_trees()["MainTree"]` with `_pick()` in: `test_nudge_available_and_nudge_failed_reset_per_pick_attempt` (only the `attempt = ...` line; the `top = main.find(...)` part keeps `main = _trees()["MainTree"]`), `test_back_off_retries_with_a_wait_and_is_not_guarded`, `test_a_motion_failure_after_the_target_was_found_is_a_fault`, `test_only_the_first_close_caps_the_squeeze_and_both_need_torque`, and the `pick = ...` line of `test_straight_moves_are_fast_except_the_last_30_mm_at_the_object`.
3. Update sets:
```python
GUARDED = {"transit", "prepare", "descend_fast", "descend", "lift_clear", "lift",
           "nudge_transit", "nudge_above", "nudge_down_fast", "nudge_down", "nudge_push", "nudge_up", "nudge_transit_back",
           # return moves, guarded since the 2026-12-14 middle-column hit
           "transit_back", "capture_back", "capture_after_search", "nudge_from_capture",
           # the drop pose from the detection (2026-12-17)
           "drop_pose", "capture_after_drop",
           # the pick loop (2026-12-17): drop pose -> next transit, and P after the 30-pick cap
           "next_transit", "park_at_capture"}
DROP_MOVES = {"transit_back", "drop_pose", "capture_after_drop", "park_at_capture"}   # 60 %, J2 limit 7500
```
4. In `test_every_return_to_the_capture_pose_goes_to_p` add `"park_at_capture"` to the names tuple.
5. In `test_a_motion_failure_after_the_target_was_found_is_a_fault` change `assert names[:3] == ["open_to_width", "transit", "prepare"]` to `assert names[:4] == ["next_transit_if_used", "open_to_width", "transit", "prepare"]`.
6. In `test_straight_moves_are_fast_except_the_last_30_mm_at_the_object` replace the last assert with:
```python
    assert speeds["next_transit"] == "60"
    assert {speed for name, speed in speeds.items() if name not in fast | DROP_MOVES | {"next_transit"}} == {"25"}
```
7. Replace `test_a_held_object_goes_straight_to_the_drop_pose` with:
```python
def test_a_held_object_is_dropped_while_the_next_target_is_detected():
    """2026-12-17 pick loop: holding the object, transit_back -> Parallel(detect_next, wait for the photo -> drop
    pose -> release); without a next target the arm returns to P, with one it stays at the drop pose."""
    pick = _pick()
    assert not [c for c in _trees()["MainTree"].iter("SetBlackboard") if c.attrib["output_key"] == "drop_joint_degrees"]
    pick_motion = pick.find(".//Sequence[@name='pick_motion']")
    capture_if, drop_if = pick_motion[-2], pick_motion[-1]
    held, capture = list(capture_if)
    assert (held.attrib["key"], held.attrib["expected"], capture.attrib["name"]) == ("pose6d_pick_ok", "true", "capture_back")
    skip, drop = list(drop_if)
    assert (skip.attrib["key"], skip.attrib["expected"]) == ("pose6d_pick_ok", "false")
    assert [(c.tag, c.attrib.get("key"), c.attrib.get("value")) for c in drop[:2]] == [
        ("SetBool", "next_captured", "false"), ("SetBool", "next_done", "false")]
    parallel = drop.find("Parallel[@name='drop_and_look']")
    assert parallel.attrib == {"name": "drop_and_look", "success_count": "-1", "failure_count": "1"}
    look, drop_now = list(parallel)
    assert (look.attrib["name"], drop_now.attrib["name"]) == ("look_next", "drop_now")
    detect = look.find(".//DetectPose6dTarget")
    assert detect.attrib["name"] == "detect_next"
    assert detect.attrib["plan_start_joint_degrees"] == "{drop_joint_degrees}"
    assert detect.attrib["holding_object"] == "true"
    assert detect.attrib.get("plan_nudge", "false") == "false"
    assert detect.attrib["captured"] == "{next_captured}" and detect.attrib["fault"] == "{next_fault}"
    assert detect.attrib["screening_profiles"] == "strict,relaxed" and detect.attrib["require_drop_pose"] == "true"
    for port in ("object_position", "transit_joint_degrees", "prepare_joint_degrees", "prepare_pose", "grasp_pose",
                 "required_opening_m", "grasp_width_m", "drop_joint_degrees"):
        assert detect.attrib[port] == "{next_" + port + "}", port
    assert look[-1].attrib == {"key": "next_done", "value": "true"}
    wait = drop_now[0]
    assert wait.tag == "ForceSuccess" and wait[0].tag == "Retry"
    checks = [c.attrib for c in wait.iter("CheckBool")]
    assert checks == [{"key": "next_captured", "expected": "true"}, {"key": "next_done", "expected": "true"}]
    assert [(c.tag, c.attrib["name"]) for c in drop_now[1:]] == [("MoveJ", "drop_pose"), ("GripperOpenTo", "drop_release")]
    assert drop_now[1].attrib["joint_degrees"] == "{drop_joint_degrees}"
    no_next = drop.find("Fallback[@name='capture_if_no_next']")
    assert no_next[0].attrib == {"key": "have_next", "expected": "true"}
    assert no_next[1].attrib["name"] == "capture_after_drop" and no_next[1].attrib["joint_degrees"] == CAPTURE
    for found in _trees()["FindTarget"].iter("DetectPose6dTarget"):
        assert found.attrib.get("drop_joint_degrees") == "{drop_joint_degrees}", found.attrib["name"]
```
8. Append:
```python
def test_the_run_repeats_one_pick_until_the_belt_is_empty_or_30_picks():
    main = _trees()["MainTree"]
    report = main.find(".//Fallback[@name='pick_or_report']")
    loop_and_park, belt = list(report)
    repeat = loop_and_park.find("Repeat[@name='pick_loop']")
    assert repeat.attrib["num_cycles"] == "30"
    assert [(c.tag, c.attrib.get("ID")) for c in repeat] == [("SubTree", "PickOne")]
    park = loop_and_park.find("Fallback[@name='park_after_cap']")
    assert park[0].attrib == {"key": "have_next", "expected": "false"}
    assert park[1].attrib["name"] == "park_at_capture" and park[1].attrib["joint_degrees"] == CAPTURE
    assert belt.attrib == {"name": "belt_empty", "key": "belt_empty", "expected": "true"}
    top = {c.attrib["key"]: c.attrib["value"] for c in main.find("Sequence[@name='pose6d_pick_run']") if c.tag == "SetBool"}
    assert top["have_next"] == "false"


def test_a_next_target_is_used_once_and_moved_to_from_the_drop_pose():
    attempt = _pick().find(".//Sequence[@name='pick_attempt']")
    resets = {c.attrib["key"]: c.attrib["value"] for c in attempt if c.tag == "SetBool"}
    assert resets["next_used"] == "false" and resets["next_fault"] == "false"
    choose = attempt.find("Fallback[@name='target_or_search']")
    use, search = list(choose)
    assert use.attrib["name"] == "use_next_target" and (search.tag, search.attrib["ID"]) == ("SubTree", "FindTarget")
    assert use[0].attrib == {"key": "have_next", "expected": "true"}
    assert use[1].attrib == {"key": "have_next", "value": "false"}
    copies = {c.attrib["output_key"]: c.attrib["value"] for c in use if c.tag == "SetBlackboard"}
    assert copies == {k: "{next_" + k + "}" for k in ("transit_joint_degrees", "prepare_joint_degrees", "prepare_pose",
                                                     "grasp_pose", "required_opening_m", "grasp_width_m",
                                                     "object_position")}
    assert use[-1].attrib == {"key": "next_used", "value": "true"}
    first = attempt.find(".//Sequence[@name='pick_motion']")[0]
    assert first.attrib["name"] == "next_transit_if_used"
    assert first[0].attrib == {"key": "next_used", "expected": "false"}
    assert first[1].attrib["name"] == "next_transit" and first[1].attrib["joint_degrees"] == "{transit_joint_degrees}"


def test_a_failed_next_detection_ends_the_run_after_the_drop():
    attempt = _pick().find(".//Sequence[@name='pick_attempt']")
    names = [c.attrib.get("name") for c in attempt]
    assert names[-2:] == [None, "next_detection_ok"]   # CheckBool pose6d_pick_ok, then the fault check
    check = attempt.find("Fallback[@name='next_detection_ok']")
    assert check[0].attrib == {"key": "next_fault", "expected": "false"}
    assert [c.attrib for c in check[1]] == [{"key": "policy_fault", "value": "true"},
                                           {"name": "stopped_on_fault", "key": "policy_fault", "expected": "false"}]
```

- [ ] **Step 2: Run to verify they fail**

Run: `$PY -m pytest -q -p no:anyio src/behavior/realman_bt/test/test_pose6d_pick_tree.py`
Expected: the new and edited tests FAIL (`KeyError: 'PickOne'`).

- [ ] **Step 3: Rewrite the tree**

In `pose6d_pick.xml`, replace the whole `<BehaviorTree ID="MainTree">…</BehaviorTree>` with the two trees below (FindTarget and NudgePile stay unchanged). The `pick_or_back_off` Fallback, `transit_back` and `capture_if_not_held` are moved verbatim from the old MainTree (keep their comments).

```xml
  <BehaviorTree ID="MainTree">
    <Sequence name="pose6d_pick_run">
      <SetBool key="policy_fault" value="false"/>
      <SetBool key="belt_empty" value="false"/>
      <SetBool key="nudge_available" value="false"/>
      <SetBool key="nudge_failed" value="false"/>
      <SetBool key="nudge_executed" value="false"/>
      <SetBool key="have_next" value="false"/>
      <!-- (keep the three SetBlackboard current-limit nodes and their comments exactly as they are) -->
      <Fallback name="pick_or_report">
        <!-- 2026-12-17 pick loop: one PickOne per object until the belt is empty (PickOne fails with belt_empty=true),
             a fault or 3 failed attempts in a row (PickOne fails), or 30 picks (Repeat succeeds; the arm may still be
             at the drop pose with a next target, so it parks at P). -->
        <Sequence name="pick_until_empty">
          <Repeat name="pick_loop" num_cycles="30">
            <SubTree ID="PickOne"/>
          </Repeat>
          <Fallback name="park_after_cap">
            <CheckBool key="have_next" expected="false"/>
            <MoveJ name="park_at_capture" arm_id="r" dry_run="{dry_run}" current_limits_ma="{current_limits_drop_ma}" current_sustain_sec="0.05"
                   joint_degrees="40.35,29.55,98.97,-4.26,50.20,-118.80"
                   velocity_percent="60" blend_radius_percent="0" timeout_sec="120"/>
          </Fallback>
        </Sequence>
        <CheckBool name="belt_empty" key="belt_empty" expected="true"/>
      </Fallback>
    </Sequence>
  </BehaviorTree>

  <!-- One object: up to 3 attempts (RetryUnlessFault, reset after every dropped object). The first attempt uses the
       next target from the previous drop when there is one (have_next, consumed at once): MoveJ from the drop pose
       straight to its transit pose (pose6d checked drop -> transit -> ... -> transit -> drop). Otherwise, and on
       every retry, the arm is at P and FindTarget searches as before. Holding the object after transit_back, the
       next detection (detect_next: photo at the transit pose, plan from the drop pose, the held object skipped)
       runs beside the drop; the drop waits until the photo is taken (next_captured) or the detection ended
       (next_done), at most 400 x 50 ms, then MoveJ drop pose and release. No next target: back to P. A detection
       error in detect_next (next_fault) ends the run at stopped_on_fault after the drop and the return to P. -->
  <BehaviorTree ID="PickOne">
    <RetryUnlessFault name="pose6d_pick" num_attempts="3">
      <Sequence name="pick_attempt">
        <SetBool key="pose6d_pick_ok" value="false"/>
        <!-- RetryUnlessFaultNode removes policy_fault from the blackboard at the start of each new
             run; re-set it here so the policy_fault guards inside FindTarget work correctly. -->
        <SetBool key="policy_fault" value="false"/>
        <SetBool key="nudge_available" value="false"/>
        <SetBool key="nudge_failed" value="false"/>
        <SetBool key="nudge_executed" value="false"/>
        <SetBool key="next_used" value="false"/>
        <SetBool key="next_fault" value="false"/>
        <Fallback name="target_or_search">
          <Sequence name="use_next_target">
            <CheckBool key="have_next" expected="true"/>
            <SetBool key="have_next" value="false"/>
            <SetBlackboard output_key="transit_joint_degrees" value="{next_transit_joint_degrees}"/>
            <SetBlackboard output_key="prepare_joint_degrees" value="{next_prepare_joint_degrees}"/>
            <SetBlackboard output_key="prepare_pose" value="{next_prepare_pose}"/>
            <SetBlackboard output_key="grasp_pose" value="{next_grasp_pose}"/>
            <SetBlackboard output_key="required_opening_m" value="{next_required_opening_m}"/>
            <SetBlackboard output_key="grasp_width_m" value="{next_grasp_width_m}"/>
            <SetBlackboard output_key="object_position" value="{next_object_position}"/>
            <SetBool key="next_used" value="true"/>
          </Sequence>
          <SubTree ID="FindTarget"/>
        </Fallback>
        <Fallback name="pick_or_stop">
          <Sequence name="pick_motion">
            <Fallback name="next_transit_if_used">
              <CheckBool key="next_used" expected="false"/>
              <MoveJ name="next_transit" arm_id="r" dry_run="{dry_run}" current_limits_ma="{current_limits_ma}" current_sustain_sec="0.05" joint_degrees="{transit_joint_degrees}"
                     velocity_percent="60" blend_radius_percent="0" timeout_sec="120"/>
            </Fallback>
            <GripperOpenTo name="open_to_width" arm_id="r" dry_run="{dry_run}" opening_m="{required_opening_m}"/>
            <MoveJ name="transit" arm_id="r" dry_run="{dry_run}" current_limits_ma="{current_limits_ma}" current_sustain_sec="0.05" joint_degrees="{transit_joint_degrees}"
                   velocity_percent="40" blend_radius_percent="0" timeout_sec="120"/>
            <MoveJ name="prepare" arm_id="r" dry_run="{dry_run}" current_limits_ma="{current_limits_ma}" current_sustain_sec="0.05" joint_degrees="{prepare_joint_degrees}"
                   velocity_percent="40" blend_radius_percent="0" timeout_sec="120"/>
            <!-- (pick_or_back_off Fallback: moved verbatim from the old MainTree) -->
            <!-- (transit_back MoveJ: moved verbatim) -->
            <!-- (capture_if_not_held Fallback with its comment: moved verbatim) -->
            <Fallback name="drop_if_held">
              <CheckBool name="nothing_held" key="pose6d_pick_ok" expected="false"/>
              <Sequence name="drop">
                <SetBool key="next_captured" value="false"/>
                <SetBool key="next_done" value="false"/>
                <Parallel name="drop_and_look" success_count="-1" failure_count="1">
                  <Sequence name="look_next">
                    <Fallback name="next_or_none">
                      <Sequence name="next_found">
                        <DetectPose6dTarget name="detect_next" arm_id="r" dry_run="{dry_run}" timeout_sec="90"
                                            screening_profiles="strict,relaxed" require_drop_pose="true"
                                            plan_start_joint_degrees="{drop_joint_degrees}" holding_object="true"
                                            captured="{next_captured}" fault="{next_fault}" objects_seen="{next_seen}"
                                            avoid_positions="{failed_positions}" object_position="{next_object_position}"
                                            transit_joint_degrees="{next_transit_joint_degrees}"
                                            prepare_joint_degrees="{next_prepare_joint_degrees}"
                                            prepare_pose="{next_prepare_pose}" grasp_pose="{next_grasp_pose}"
                                            required_opening_m="{next_required_opening_m}"
                                            grasp_width_m="{next_grasp_width_m}"
                                            drop_joint_degrees="{next_drop_joint_degrees}"/>
                        <SetBool key="have_next" value="true"/>
                      </Sequence>
                      <SetBool key="have_next" value="false"/>
                    </Fallback>
                    <SetBool key="next_done" value="true"/>
                  </Sequence>
                  <Sequence name="drop_now">
                    <ForceSuccess>
                      <Retry name="wait_for_photo" num_attempts="400">
                        <Fallback>
                          <CheckBool key="next_captured" expected="true"/>
                          <CheckBool key="next_done" expected="true"/>
                          <Sequence>
                            <Delay delay_ms="50"/>
                            <AlwaysFailure name="photo_wait"/>
                          </Sequence>
                        </Fallback>
                      </Retry>
                    </ForceSuccess>
                    <MoveJ name="drop_pose" arm_id="r" dry_run="{dry_run}" current_limits_ma="{current_limits_drop_ma}" current_sustain_sec="0.05" joint_degrees="{drop_joint_degrees}"
                           velocity_percent="60" blend_radius_percent="0" timeout_sec="120"/>
                    <GripperOpenTo name="drop_release" arm_id="r" dry_run="{dry_run}" opening_m="{required_opening_m}"/>
                  </Sequence>
                </Parallel>
                <Fallback name="capture_if_no_next">
                  <CheckBool key="have_next" expected="true"/>
                  <MoveJ name="capture_after_drop" arm_id="r" dry_run="{dry_run}" current_limits_ma="{current_limits_drop_ma}" current_sustain_sec="0.05"
                         joint_degrees="40.35,29.55,98.97,-4.26,50.20,-118.80"
                         velocity_percent="60" blend_radius_percent="0" timeout_sec="120"/>
                </Fallback>
              </Sequence>
            </Fallback>
          </Sequence>
          <Sequence name="motion_fault">
            <SetBool key="policy_fault" value="true"/>
            <CheckBool name="stopped_on_motion_fault" key="policy_fault" expected="false"/>
          </Sequence>
        </Fallback>
        <CheckBool key="pose6d_pick_ok" expected="true"/>
        <Fallback name="next_detection_ok">
          <CheckBool key="next_fault" expected="false"/>
          <Sequence>
            <SetBool key="policy_fault" value="true"/>
            <CheckBool name="stopped_on_fault" key="policy_fault" expected="false"/>
          </Sequence>
        </Fallback>
      </Sequence>
    </RetryUnlessFault>
  </BehaviorTree>
```

Notes for the implementer:
- `drop_release` keeps `{required_opening_m}`: `detect_next` writes only `next_*` keys, so the value is still the held object's.
- The `look_next` branch never fails (its Fallback ends in a SetBool), so a detection error never halts the drop; only a failed drop move fails the Parallel, which halts (cancels) `detect_next`.
- Update the header comment at the top of the file: describe the loop (Repeat 30 × PickOne; next target from the transit-pose photo; drop waits for the photo; no next target → P + full search; cap → park at P), and list `next_transit` and `park_at_capture` among the guarded moves and drop moves. Keep the existing paragraphs that still hold.

Docs `pose6d-perception.md`, `## 行为树抓取 pose6d_pick.xml`: add a "### 抓取循环（2026-12-17）" subsection: 一次运行抓到料带为空（或故障、连续 3 次失败、30 次上限）；拿着物体回到过渡位后，下一次识别（`detect_next`，`plan_start_joint_degrees` = 放料位姿，`holding_object=true`，不规划推拨）与放料并行，放料等拍照完成（`captured`）再走；有下一个目标时从放料位姿直接 MoveJ 到它的过渡位（60 %），没有就回 P 走原来的四视点搜索；`detect_next` 出错时放完料回 P 后以 `stopped_on_fault` 结束；`pick_series` 和 :8765 启动按钮现在每次都会清空整条料带；dry run 时每次识别都"找到"目标，会跑满 30 次。

- [ ] **Step 4: Run the tree tests**

Run: `$PY -m pytest -q -p no:anyio src/behavior/realman_bt/test/test_pose6d_pick_tree.py`
Expected: all pass (including Task 1's registration test, which now covers `Repeat`, `Parallel`, `ForceSuccess`).

- [ ] **Step 5: Commit**

```bash
git add config/behavior-trees/pose6d_pick.xml src/behavior/realman_bt/test/test_pose6d_pick_tree.py website/docs/development/pose6d-perception.md
git commit -m "feat(bt): pose6d_pick loops until the belt is empty and detects the next target during the drop

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: End-to-end loop scenarios on the real tree

**Files:**
- Modify: `src/behavior/realman_bt/test/test_pose6d_pick_end.cpp`

**Interfaces:**
- Consumes: the tree from Task 5 (node names above), `bt_nodes::ParallelNode`, `bt_nodes::RepeatNode`, `bt_nodes::ForceSuccessNode`.

- [ ] **Step 1: Update the harness**

- Includes: add `#include "bt_nodes/control/parallel_node.hpp"`, `#include "bt_nodes/decorator/force_success_node.hpp"`, `#include "bt_nodes/decorator/repeat_node.hpp"`.
- `World`: add `std::map<std::string, std::set<int>> fail_calls;   // motion -> which of its calls (1-based) fail`.
- `MotionStub::tick()`: after `world->motions.push_back(name());` add
  ```cpp
    auto calls = world->fail_calls.find(name());
    if (calls != world->fail_calls.end() &&
        calls->second.count(static_cast<int>(std::count(world->motions.begin(), world->motions.end(), name())))) {
      return NodeStatus::FAILURE;
    }
  ```
- `DetectStub::providedPorts()`: add `"plan_start_joint_degrees", "holding_object", "captured"` to the list; in `tick()`, after `world->detections.push_back(name());` add `if (config().port_remap.count("captured")) setOutput<bool>("captured", true);`.
- `run()`: register `factory.registerNodeType<bt_nodes::ParallelNode>("Parallel");`, `factory.registerNodeType<bt_nodes::RepeatNode>("Repeat");`, `factory.registerNodeType<bt_nodes::ForceSuccessNode>("ForceSuccess");`.
- After `count(...)`, add:
  ```cpp
  // A belt with `objects` plugs: every detection (the full search, and detect_next taken holding the last lifted one)
  // sees and finds a target while fewer than `objects` were lifted; after that the belt looks empty.
  std::function<DetectResult(const std::string&, int)> beltWith(int objects) {
    return [objects](const std::string&, int) {
      const bool left = static_cast<int>(count(world->motions, "lift")) < objects;
      return DetectResult{left, false, false, left};
    };
  }
  ```
- Update the file's top comment: the tree now loops (Repeat 30 × PickOne) and the stubs include Parallel/Repeat/ForceSuccess as real nodes.

- [ ] **Step 2: Adapt the existing scenarios**

`testBackOffWaitsForTheDriverToComeBack`: use `w.detect = beltWith(1);` and replace its asserts after `const Run r = run(w);` with:
```cpp
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  assert(count(w.motions, "back_off_up") == 5);
  assert(w.delays == 4);
  assert(count(w.motions, "skip_next_time") == 1);
  assert(count(w.motions, "descend") == 2);   // the second attempt picked
  assert(count(w.motions, "drop_pose") == 1);
  assert(count(w.motions, "capture_back") == 1);
  const auto drop = std::find(w.motions.begin(), w.motions.end(), "drop_pose");
  assert((std::vector<std::string>(drop - 1, drop + 3) ==
          std::vector<std::string>{"transit_back", "drop_pose", "drop_release", "capture_after_drop"}));
  assert(w.motions.back() == "capture_after_search");
  assert(r.failed_ends == std::vector<std::string>{"stop_search"});
```
`testFailedPickMotionStopsTheRun`: replace the body with
```cpp
  struct Case { const char* motion; int objects; std::size_t detections; };
  for (const Case c : {Case{"open_to_width", 1, 1}, Case{"transit", 1, 1}, Case{"prepare", 1, 1},
                       Case{"transit_back", 1, 1}, Case{"drop_pose", 1, 2}, Case{"drop_release", 1, 2},
                       Case{"capture_after_drop", 1, 2}, Case{"next_transit", 2, 2}}) {
    World w;
    w.failing_motions = {c.motion};
    w.detect = beltWith(c.objects);
    const Run r = run(w);
    assert(r.status == NodeStatus::FAILURE);
    assert(r.policy_fault);
    assert(w.motions.back() == c.motion);
    assert(w.detections.size() == c.detections);
    assert(r.failed_ends == std::vector<std::string>{"stopped_on_motion_fault"});
  }
```
The other existing scenarios keep their code (they never lift an object, or fail before the loop matters).

- [ ] **Step 3: Add the loop scenarios** (and call each from `main()`, update the printed count to `17 scenarios`)

```cpp
// Three plugs: the first is found by the full search, the next two by the photo at the transit pose; the photo
// taken holding the third finds nothing, so the arm returns to P and one empty round ends the run.
void testThreeObjectsAreClearedInOneRun() {
  World w;
  w.detect = beltWith(3);
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  assert((w.detections == std::vector<std::string>{"detect_default", "detect_next", "detect_next", "detect_next",
                                                   "detect_default", "detect_previous", "detect_left",
                                                   "detect_right"}));
  assert(count(w.motions, "drop_pose") == 3);
  assert(count(w.motions, "next_transit") == 2);
  assert(count(w.motions, "capture_after_drop") == 1);
  assert(w.motions.back() == "capture_after_search");
  assert(r.failed_ends == std::vector<std::string>{"stop_search"});
}

// The transit-pose photo finds no grasp: back to P after every drop and search there.
void testNoNextTargetGoesBackToTheFullSearch() {
  World w;
  const auto belt = beltWith(2);
  w.detect = [belt](const std::string& name, int n) {
    return name == "detect_next" ? DetectResult{true, false, false, false} : belt(name, n);
  };
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  assert((w.detections == std::vector<std::string>{"detect_default", "detect_next", "detect_default", "detect_next",
                                                   "detect_default", "detect_previous", "detect_left",
                                                   "detect_right"}));
  assert(count(w.motions, "next_transit") == 0);
  assert(count(w.motions, "capture_after_drop") == 2);
}

// The pick of a next target fails (empty jaws): back off, back to P, and the retry searches there.
void testFailedPickOfANextTargetSearchesAgain() {
  World w;
  w.detect = beltWith(2);
  w.fail_calls = {{"descend", {2}}};
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  assert(count(w.motions, "next_transit") == 1);
  assert(count(w.motions, "capture_back") == 1);
  assert(count(w.motions, "drop_pose") == 2);
  assert((w.detections == std::vector<std::string>{"detect_default", "detect_next", "detect_default", "detect_next",
                                                   "detect_default", "detect_previous", "detect_left",
                                                   "detect_right"}));
}

// A detection error at the transit pose: the drop finishes, the arm returns to P, the run stops at stopped_on_fault.
void testDetectionErrorWhileDroppingStopsAfterTheDrop() {
  World w;
  const auto belt = beltWith(3);
  w.detect = [belt](const std::string& name, int n) {
    return name == "detect_next" ? DetectResult{true, true, false, false} : belt(name, n);
  };
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(r.policy_fault && !r.belt_empty);
  assert(w.detections.size() == 2);
  const std::vector<std::string> tail(w.motions.end() - 3, w.motions.end());
  assert((tail == std::vector<std::string>{"drop_pose", "drop_release", "capture_after_drop"}));
  assert(r.failed_ends == std::vector<std::string>{"stopped_on_fault"});
}

// Every detection finds a target: the run stops after 30 picks and parks at P.
void testThirtyPicksEndAtTheCapturePose() {
  World w;
  w.detect = [](const std::string&, int) { return DetectResult{true, false, false, true}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(!r.belt_empty);
  assert(count(w.motions, "drop_pose") == 30);
  assert(count(w.motions, "next_transit") == 29);
  assert(w.detections.size() == 31);
  assert(w.motions.back() == "park_at_capture");
  assert(r.failed_ends.empty());
}
```

- [ ] **Step 4: Run** (controller, SJD scratch build; or the manual g++ build): `test_pose6d_pick_end: 17 scenarios passed`.

- [ ] **Step 5: Commit**

```bash
git add src/behavior/realman_bt/test/test_pose6d_pick_end.cpp
git commit -m "test(bt): pose6d pick loop end-to-end scenarios

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Whole-branch checks before the PR (controller)

- [ ] Run the pose6d suite and the tree tests on the Mac (commands above): all pass.
- [ ] Run the SJD scratch build: `test_terminal_exit_policy`, `test_detect_pose6d_target_node`, `test_pose6d_pick_end` pass.
- [ ] `git grep -n "192\.168\|tailscale\|SJDrealman" -- config website src` shows nothing new from this branch.
- [ ] Dry run on SJD after deploy (user approval needed for the deploy): the executor with `dry_run:=true` runs 30 cycles and exits with SUCCESS within `shutdown_drain_timeout_sec` of the last tick.

## After the plan (needs the user's go-ahead)

PR, CI, merge (user's call), image rebuild on SJD (`./rm65 build`; action + leaf + pose6d change), recreate `pose6d_perception` and `realman_bringup_remote` with backups and a rollback script, dry run, then one live run on a full belt. Report picks, seconds per pick, how often `detect_next` gave the next target, and the drop-move currents.
