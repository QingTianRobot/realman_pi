# pose6d pick: faster motion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cut a default-view pose6d pick on SJD arm `r` from about 25 s to about 18 s by carrying a held object straight to the drop pose (no `capture_back`) and raising free-space and lift speeds.

**Architecture:** The drop joints move from the tree into the pose6d profile config. pose6d checks the return path (transit → drop → capture) at detection time and returns the drop joints in the `DetectGraspTarget` result; the `DetectPose6dTarget` leaf writes them to the blackboard; `pose6d_pick.xml` uses them and skips `capture_back` when an object is held. Speeds change in the XML only.

**Tech Stack:** Python 3.10 (pose6d_perception, pytest), ROS 2 Humble interfaces (`realman_msgs`), C++17 BehaviorTree leaf (`realman_bt`, plain-assert tests), BT XML.

Spec: `docs/superpowers/specs/2026-12-17-pose6d-faster-pick-motion-design.md`.

## Global Constraints

- Worktree `/Users/miakho/Organizations/realman_pi-nudge`, branch `feat/pose6d-faster-motion` (from `origin/main` 5619830e). Never work on `main`.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; commit with `git -c user.name=mafumaful commit`.
- Drop pose taught on SJD r 2026-12-17: `-58.58, 27.72, 102.91, -4.16, 49.57, -11.98` (deg).
- Speeds: MoveJ `transit`, `prepare`, `transit_back`, `capture_back`, `drop_pose`, `capture_after_drop`, `capture_after_search`, `view_default_pose`, `view_left_pose`, `view_right_pose` → 40 %. MoveL `descend_fast`, `lift` → 30 %; `lift_clear` → 20 %. Unchanged: `descend` 10 %, `back_off_up` 5 %, every nudge move (MoveJ 25 %, MoveL as today).
- Current limits are NOT changed in this branch (`current_limits_ma` 2500,6000,7000,2500,3000,2500; `current_limits_belt_ma` 1500,4000,4500,1500,2000,1500).
- A failed `capture_back`, `drop_pose`, `drop_release` or `capture_after_drop` must end the run at `stopped_on_motion_fault`, never fall through to another move.
- Without `drop_joint_degrees` in a profile, planning and results behave exactly as today (result field empty).
- Python tests: `PY=/private/tmp/claude-501/s/336537786258/scratchpad/venv/bin/python; PYTHONPATH=src/perception/pose6d_perception:src/perception/pose6d_grasp_tables $PY -m pytest -q -p no:anyio <files>` from the worktree root.
- C++ tests and `realman_msgs` need ROS: build in a scratch copy inside the SJD bringup container (Task 4 gives the exact commands). Never touch the running SJD stack outside Task 7.
- Never publish private IPs, credentials or host secrets in docs or config.

---

### Task 1: `drop_joint_degrees` in the pose6d profile config

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/config.py` (`_profile_settings`, new `_drop_joints`)
- Modify: `config/ros/pose6d_perception.yaml` (`profiles.right_wrist`)
- Test: `src/perception/pose6d_perception/test/test_config.py`

**Interfaces:**
- Produces: `settings.profile["drop_joint_degrees"]` — `list[float]` of 6, or `None` when the profile has no such key.

- [ ] **Step 1: Write the failing tests** — append to `test_config.py`:

```python
DROP = [-58.58, 27.72, 102.91, -4.16, 49.57, -11.98]


def test_the_right_wrist_drop_pose_is_loaded(tmp_path):
    root, models, _ = config_tree(tmp_path)
    settings = load_settings(root, model_root=models)
    assert settings.profile["drop_joint_degrees"] == DROP


def test_a_profile_without_a_drop_pose_loads_none(tmp_path):
    root, models, _ = config_tree(tmp_path, mutate=lambda s: s["profiles"]["right_wrist"].pop("drop_joint_degrees"))
    assert load_settings(root, model_root=models).profile["drop_joint_degrees"] is None


@pytest.mark.parametrize("value, message", [
    (DROP[:5], "six finite"),
    (DROP[:5] + [float("nan")], "six finite"),
    (DROP[:1] + [200.0] + DROP[2:], "outside ik.joint_limits_degrees"),
    ("home", "six finite"),
])
def test_an_invalid_drop_pose_is_rejected(tmp_path, value, message):
    root, models, _ = config_tree(tmp_path,
                                  mutate=lambda s: s["profiles"]["right_wrist"].update(drop_joint_degrees=value))
    with pytest.raises(ValueError, match=message):
        load_settings(root, model_root=models)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `$PY -m pytest -q -p no:anyio src/perception/pose6d_perception/test/test_config.py -k drop`
Expected: FAIL (`KeyError: 'drop_joint_degrees'` / no ValueError raised).

- [ ] **Step 3: Implement** — in `config.py`, add above `_profile_settings`:

```python
def _drop_joints(profile: dict, limits: np.ndarray):
    """profiles.<name>.drop_joint_degrees: where a held object is carried and let go (MoveJ), or None."""
    raw = profile.get("drop_joint_degrees")
    if raw is None:
        return None
    try:
        values = np.asarray(raw, dtype=np.float64)
    except (TypeError, ValueError):
        values = np.empty(0)
    if values.shape != (6,) or not np.isfinite(values).all():
        raise ValueError(f"profile {profile['name']} drop_joint_degrees must be six finite joint angles (deg)")
    if np.any(values < limits[0]) or np.any(values > limits[1]):
        raise ValueError(f"profile {profile['name']} drop_joint_degrees is outside ik.joint_limits_degrees")
    return values.tolist()
```

and at the top of `_profile_settings` (first line of the body):

```python
    profile = {**profile, "drop_joint_degrees": _drop_joints(profile, limits)}
```

- [ ] **Step 4: Add the key to the repo config** — in `config/ros/pose6d_perception.yaml`, under `profiles.right_wrist`, after `workspace_m:`:

```yaml
    # Where a picked object is carried and let go (MoveJ, holding it): taught by hand on SJD r 2026-12-17 (TCP about
    # x -0.129, y 0.247, z -0.013 m in r/base_link, jaws down). Detection checks transit -> here -> capture for
    # clearance and returns it as drop_joint_degrees. Leave out for no drop pose.
    drop_joint_degrees: [-58.58, 27.72, 102.91, -4.16, 49.57, -11.98]
```

- [ ] **Step 5: Run the config tests**

Run: `$PY -m pytest -q -p no:anyio src/perception/pose6d_perception/test/test_config.py`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add config/ros/pose6d_perception.yaml src/perception/pose6d_perception/pose6d_perception/config.py src/perception/pose6d_perception/test/test_config.py
git -c user.name=mafumaful commit -m "feat(pose6d): drop_joint_degrees per profile

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: The planner checks the return path to the drop pose

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/motion_plan.py` (`MotionPlanner.__init__`, `_plan`, module docstring)
- Modify: `src/perception/pose6d_perception/pose6d_perception/pipeline.py` (`_motion_planner`)
- Test: `src/perception/pose6d_perception/test/test_motion_plan.py`

**Interfaces:**
- Consumes: `settings.profile["drop_joint_degrees"]` (Task 1).
- Produces: `MotionPlanner(config, scene, ik_port, T_base_camera, T_flange_tcp, start_joint_degrees, joint_limits_degrees, drop_joint_degrees=None)`; a plan dict gains `"return_checked": bool`; on a blocked return path `plan()` returns `(None, "ARM_PATH_COLLISION", details)` with `details["return_path"] is True`.

- [ ] **Step 1: Write the failing tests** — append to `test_motion_plan.py`:

```python
import pose6d_perception.motion_plan as motion_plan_module

DROP = [-58.58, 27.72, 102.91, -4.16, 49.57, -11.98]


def _recording_clearance(monkeypatch, gaps):
    """path_clearance stub: answers gaps[i] for the i-th call and records each checked path."""
    calls = []

    def fake(scene, path, config):
        calls.append([list(map(float, q)) for q in path])
        gap = gaps[len(calls) - 1]
        return {"clearance_m": gap, "own_part": "wrist", "obstacle": "fence:rail", "segment": 1,
                "joint_degrees": list(path[-1]), "checked_poses": 10}
    monkeypatch.setattr(motion_plan_module, "path_clearance", fake)
    return calls


def drop_planner(ik, drop):
    cfg = config()
    scene = ArmScene.from_layout(LAYOUT, "l", {"r": {"joint_degrees": R_PARKED, "age_sec": .1}}, cfg)
    return MotionPlanner(cfg, scene, ik, np.eye(4), from_pose([0, 0, .212], [1, 0, 0, 0]), START, LIMITS,
                         drop_joint_degrees=drop)


def test_with_a_drop_pose_the_return_path_is_checked_too(monkeypatch):
    calls = _recording_clearance(monkeypatch, [0.10, 0.08])
    prepare, grasp = poses()
    plan, reason, _ = drop_planner(ChainIk(), DROP).plan(prepare, grasp, CHAIN[0])
    assert reason is None and plan["return_checked"] is True
    assert len(calls) == 2
    assert np.allclose(calls[1], [TRANSIT, DROP, START])
    assert plan["arm_clearance_m"] == 0.08 and plan["checked_poses"] == 20


def test_a_blocked_return_path_rejects_the_grasp(monkeypatch):
    _recording_clearance(monkeypatch, [0.10, 0.001])
    prepare, grasp = poses()
    plan, reason, details = drop_planner(ChainIk(), DROP).plan(prepare, grasp, CHAIN[0])
    assert plan is None and reason == "ARM_PATH_COLLISION"
    assert details["return_path"] is True and details["obstacle"] == "fence:rail"


def test_without_a_drop_pose_only_the_approach_is_checked(monkeypatch):
    calls = _recording_clearance(monkeypatch, [0.10])
    prepare, grasp = poses()
    plan, reason, _ = drop_planner(ChainIk(), None).plan(prepare, grasp, CHAIN[0])
    assert reason is None and plan["return_checked"] is False and len(calls) == 1
```

- [ ] **Step 2: Run them to verify they fail**

Run: `$PY -m pytest -q -p no:anyio src/perception/pose6d_perception/test/test_motion_plan.py -k "drop or return"`
Expected: FAIL with `TypeError: ... unexpected keyword argument 'drop_joint_degrees'`.

- [ ] **Step 3: Implement** — in `motion_plan.py`:

`__init__` signature and body addition:

```python
    def __init__(self, config, scene, ik_port, T_base_camera, T_flange_tcp, start_joint_degrees, joint_limits_degrees,
                 drop_joint_degrees=None):
        ...existing lines...
        # Held object's way out (2026-12-17): grasp -> prepare -> transit -> drop -> capture. The approach chain
        # already covers prepare <-> transit; the return check adds transit -> drop -> capture.
        self.drop = None if drop_joint_degrees is None else [float(v) for v in drop_joint_degrees]
```

In `_plan`, replace the block from `clearance = path_clearance(self.scene, [self.start, transit] + chain, config)` through `return None, "ARM_PATH_COLLISION", details` with:

```python
        clearance = path_clearance(self.scene, [self.start, transit] + chain, config)
        checked_poses = clearance["checked_poses"]
        return_path = False
        if self.drop is not None:
            back = path_clearance(self.scene, [transit, self.drop, self.start], config)
            checked_poses += back["checked_poses"]
            if back["clearance_m"] < clearance["clearance_m"]:
                clearance, return_path = back, True
        details = {"arm_clearance_m": clearance["clearance_m"], "own_part": clearance["own_part"],
                   "obstacle": clearance["obstacle"], "segment": clearance["segment"],
                   "at_joint_degrees": clearance["joint_degrees"], "return_path": return_path}
        if not clearance["clearance_m"] >= config["minimum_clearance_m"]:
            return None, "ARM_PATH_COLLISION", details
```

and in the returned plan dict replace `"checked_poses": clearance["checked_poses"],` with:

```python
            "checked_poses": checked_poses,
            "return_checked": self.drop is not None,
```

Update the module docstring's "Execution order" paragraph: add the line
`  ... grasp --MoveL--> prepare --MoveJ--> transit --MoveJ--> drop --MoveJ--> capture (when the profile has drop_joint_degrees; that return path is checked too)`.

In `pipeline.py` `_motion_planner`, pass the drop joints:

```python
    return MotionPlanner(config, scene, ik_port, obs["T_base_camera"], settings.T_flange_tcp,
                         np.rad2deg(obs["joint_positions_rad"]).tolist(), settings.joint_limits_degrees,
                         drop_joint_degrees=settings.profile.get("drop_joint_degrees"))
```

- [ ] **Step 4: Run the planner and pipeline tests**

Run: `$PY -m pytest -q -p no:anyio src/perception/pose6d_perception/test/test_motion_plan.py src/perception/pose6d_perception/test/test_pipeline.py`
Expected: all pass (the existing `test_plan_returns_transit_approach_chain_and_clearance` still passes: no drop pose there).

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception/pose6d_perception/motion_plan.py src/perception/pose6d_perception/pose6d_perception/pipeline.py src/perception/pose6d_perception/test/test_motion_plan.py
git -c user.name=mafumaful commit -m "feat(pose6d): check the held object's way to the drop pose

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: `drop_joint_degrees` in the detection result

**Files:**
- Modify: `src/driver/realman_msgs/action/DetectGraspTarget.action` (result section)
- Modify: `src/perception/pose6d_perception/pose6d_perception/pipeline.py` (`DetectionOutcome`, `detect`)
- Test: `src/perception/pose6d_perception/test/test_pipeline.py`

**Interfaces:**
- Consumes: `settings.profile["drop_joint_degrees"]` (Task 1).
- Produces: action result field `float64[] drop_joint_degrees`; `DetectionOutcome.drop_joint_degrees: list` (empty unless reason is `ok` and the profile has a drop pose). `node.py` copies every `DetectionOutcome` attribute onto the result by name, so no node change.

- [ ] **Step 1: Write the failing test** — append to `test_pipeline.py`:

```python
def test_an_ok_result_carries_the_profiles_drop_pose():
    s = settings()
    s.profile["drop_joint_degrees"] = [-58.58, 27.72, 102.91, -4.16, 49.57, -11.98]
    outcome = detect(frame(), "plug", s, FakeVision(), ik())
    assert outcome.reason == "ok", outcome.message
    assert outcome.drop_joint_degrees == [-58.58, 27.72, 102.91, -4.16, 49.57, -11.98]


def test_without_a_drop_pose_the_result_field_is_empty():
    outcome = detect(frame(), "plug", settings(), FakeVision(), ik())
    assert outcome.reason == "ok" and outcome.drop_joint_degrees == []
```

- [ ] **Step 2: Run to verify they fail**

Run: `$PY -m pytest -q -p no:anyio src/perception/pose6d_perception/test/test_pipeline.py -k drop`
Expected: FAIL with `AttributeError: 'DetectionOutcome' object has no attribute 'drop_joint_degrees'`.

- [ ] **Step 3: Implement**

`DetectionOutcome`, after `arm_clearance_m: float = 0.0`:

```python
    drop_joint_degrees: list = field(default_factory=list)   # profile drop pose on "ok"; empty otherwise
```

In `detect`, replace `return _outcome(oid, item, best, obs, len(usable), len(eligible), name)` with:

```python
        outcome = _outcome(oid, item, best, obs, len(usable), len(eligible), name)
        outcome.drop_joint_degrees = _floats(settings.profile.get("drop_joint_degrees") or [])
        return outcome
```

`DetectGraspTarget.action`, result section, after the `float64 arm_clearance_m ...` line:

```
float64[] drop_joint_degrees         # profiles.<profile>.drop_joint_degrees on "ok" (empty: none configured): carry a
                                     # held object here (MoveJ from transit) and open; transit -> drop -> capture checked
```

- [ ] **Step 4: Run the pose6d suite**

Run: `$PY -m pytest -q -p no:anyio src/perception/pose6d_perception/test`
Expected: all pass (369+ passed, 1 skipped).

- [ ] **Step 5: Commit**

```bash
git add src/driver/realman_msgs/action/DetectGraspTarget.action src/perception/pose6d_perception/pose6d_perception/pipeline.py src/perception/pose6d_perception/test/test_pipeline.py
git -c user.name=mafumaful commit -m "feat(pose6d): return the drop pose with each target

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: `DetectPose6dTarget` writes `drop_joint_degrees`

**Files:**
- Modify: `src/behavior/realman_bt/src/detect_pose6d_target_node.cpp` (ports, ok branch, a vector join helper)
- Test: `src/behavior/realman_bt/test/test_detect_pose6d_target_node.cpp`

**Interfaces:**
- Consumes: result field `drop_joint_degrees` (Task 3).
- Produces: output port `drop_joint_degrees` (string, `a,b,c,d,e,f`; empty string when the result field is empty), written on every `ok` result.

- [ ] **Step 1: Write the failing test** — in `test_detect_pose6d_target_node.cpp`:
  - in `Fixture::config` `port_remap`, add `{"drop_joint_degrees", "drop_joints"},`;
  - in the mock server's `mode 0` result block (next to `result->grasp_joint_degrees = {6, 5, 4, 3, 2, 1};`), add `result->drop_joint_degrees = {7, 7, 7, 7, 7, 7};`;
  - in the `// ok: SUCCESS and every output written.` block, after `assert(f.read("transit_joints") == "1,1,1,1,1,1");`, add `assert(f.read("drop_joints") == "7,7,7,7,7,7");`.

- [ ] **Step 2: Implement** — in `detect_pose6d_target_node.cpp`:
  - after `std::string formatJoints(...)`, add:

```cpp
std::string formatJointList(const std::vector<double>& joints) {
  std::string text;
  for (std::size_t i = 0; i < joints.size(); ++i) {
    std::array<double, 1> one{joints[i]};
    text += (i ? "," : "") + join(one);
  }
  return text;
}
```

  - in `providedPorts()`, after the `transit_joint_degrees` port:

```cpp
      bt_core::OutputPort<std::string>("drop_joint_degrees",
                                       "Drop joints a,b,c,d,e,f (deg): MoveJ here holding the object, then open; "
                                       "empty when the pose6d profile has no drop pose"),
```

  - in the `ok` branch, right after `writeOutputs(...);`:

```cpp
      setOutput<std::string>("drop_joint_degrees", formatJointList(result.drop_joint_degrees));
```

  (`<vector>` and `<array>` are already included by the file's existing code; add `#include <vector>` at the top if the build says otherwise.)

- [ ] **Step 3: Build and run in a scratch copy on SJD** (needs the new `realman_msgs`; does not touch the running stack):

```bash
cd /Users/miakho/Organizations/realman_pi-nudge
tar -czf /private/tmp/claude-501/s/336537786258/scratchpad/bt_src.tgz src/driver/realman_msgs src/behavior/realman_bt config/behavior-trees third_party/behavior_tree_cpp
scp -q /private/tmp/claude-501/s/336537786258/scratchpad/bt_src.tgz SJDrealman:scratch/
ssh SJDrealman 'C=realman_pi-realman_bringup_remote-1; docker exec $C rm -rf /tmp/btws; docker exec $C mkdir -p /tmp/btws; docker cp -q ~/scratch/bt_src.tgz $C:/tmp/btws/; docker exec $C bash -c "cd /tmp/btws && tar -xzf bt_src.tgz 2>/dev/null; source /opt/ros/humble/setup.bash; timeout 1700 colcon build --base-paths src/driver/realman_msgs src/behavior/realman_bt --packages-select realman_msgs realman_bt --cmake-args -DCMAKE_BUILD_TYPE=Debug -DBUILD_TESTING=ON 2>&1 | tail -3; source install/setup.bash; ./build/realman_bt/test_detect_pose6d_target_node && ./build/realman_bt/test_pose6d_pick_end; echo exit=\$?"' < /dev/null
```

Expected: both packages finish; `test_detect_pose6d_target_node` exits 0; `exit=0`. (Before Step 2 the test fails to compile on `drop_joint_degrees`; run once before implementing to see it.) If `realman_bt` needs other workspace packages to configure, add their `src/...` paths to `--base-paths` and `--packages-select` and retry; never `colcon build` in `/opt/rm65_ws`.

- [ ] **Step 4: Commit**

```bash
git add src/behavior/realman_bt/src/detect_pose6d_target_node.cpp src/behavior/realman_bt/test/test_detect_pose6d_target_node.cpp
git -c user.name=mafumaful commit -m "feat(bt): DetectPose6dTarget writes drop_joint_degrees

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Tree — straight to the drop pose, faster moves

**Files:**
- Modify: `config/behavior-trees/pose6d_pick.xml`
- Test: `src/behavior/realman_bt/test/test_pose6d_pick_tree.py`, `src/behavior/realman_bt/test/test_pose6d_pick_end.cpp`

**Interfaces:**
- Consumes: leaf port `drop_joint_degrees` (Task 4).

- [ ] **Step 1: Update the Python tree tests first** (`test_pose6d_pick_tree.py`):
  - In `test_straight_moves_are_fast_except_the_last_30_mm_at_the_object`, expect:

```python
    assert moves == [
        ("descend_fast", "{grasp_pose}", "-0.03", None, "30"),
        ("descend", "{grasp_pose}", None, None, "10"),
        ("lift_clear", "{grasp_pose}", "-0.03", None, "20"),
        ("lift", "{prepare_pose}", None, None, "30"),
    ]
```

  and replace the last line `assert {m.attrib["velocity_percent"] for m in ET.parse(TREE).getroot().iter("MoveJ")} == {"25"}` with:

```python
    speeds = {m.attrib["name"]: m.attrib["velocity_percent"] for m in ET.parse(TREE).getroot().iter("MoveJ")}
    fast = {"transit", "prepare", "transit_back", "capture_back", "drop_pose", "capture_after_drop",
            "capture_after_search", "view_default_pose", "view_left_pose", "view_right_pose"}
    assert {name: speeds[name] for name in fast} == {name: "40" for name in fast}
    assert {speed for name, speed in speeds.items() if name not in fast} == {"25"}   # the nudge moves
```

  - In `test_a_motion_failure_after_the_target_was_found_is_a_fault`, replace the `names[-3:]` assert with `assert names[-3:] == ["transit_back", "capture_if_not_held", "drop_if_held"]`.
  - Replace `test_a_held_object_is_dropped_at_the_taught_pose_after_the_return_to_capture` with:

```python
def test_a_held_object_goes_straight_to_the_drop_pose():
    """2026-12-17: holding the object, the arm goes transit_back -> drop pose (from the detection) without
    capture_back; nothing held (a back-off) returns transit_back -> capture_back and skips the drop."""
    main = _trees()["MainTree"]
    assert not [c for c in main.iter("SetBlackboard") if c.attrib["output_key"] == "drop_joint_degrees"]
    pick_motion = main.find(".//Sequence[@name='pick_motion']")
    capture_if, drop_if = pick_motion[-2], pick_motion[-1]
    held, capture = list(capture_if)
    assert (capture_if.tag, held.tag, held.attrib["key"], held.attrib["expected"]) == (
        "Fallback", "CheckBool", "pose6d_pick_ok", "true")
    assert (capture.tag, capture.attrib["name"]) == ("MoveJ", "capture_back")
    skip, drop = list(drop_if)
    assert (drop_if.tag, skip.attrib["key"], skip.attrib["expected"]) == ("Fallback", "pose6d_pick_ok", "false")
    assert [(c.tag, c.attrib["name"]) for c in drop] == [
        ("MoveJ", "drop_pose"), ("GripperOpenTo", "drop_release"), ("MoveJ", "capture_after_drop")]
    assert drop[0].attrib["joint_degrees"] == "{drop_joint_degrees}"
    assert drop[2].attrib["joint_degrees"] == capture.attrib["joint_degrees"]
    root = ET.parse(TREE).getroot()
    for detect in root.iter("DetectPose6dTarget"):
        assert detect.attrib.get("drop_joint_degrees") == "{drop_joint_degrees}", detect.attrib["name"]
```

- [ ] **Step 2: Run them to verify they fail**

Run: `$PY -m pytest -q -p no:anyio src/behavior/realman_bt/test/test_pose6d_pick_tree.py`
Expected: FAIL on speeds and tree structure.

- [ ] **Step 3: Edit `pose6d_pick.xml`**
  - Delete the `SetBlackboard output_key="drop_joint_degrees"` element and its comment above it.
  - On each of the three `DetectPose6dTarget` leaves (`detect_default`, `detect_left`, `detect_right`), add the attribute `drop_joint_degrees="{drop_joint_degrees}"` next to `transit_joint_degrees="{transit_joint_degrees}"`.
  - Replace the part of `pick_motion` from `<MoveJ name="capture_back" ...` through the closing `</Fallback>` of `drop_if_held` with:

```xml
                <!-- Nothing held (a back-off): back to the capture pose. Holding the object (2026-12-17): straight
                     from transit to the drop pose pose6d returned (transit -> drop -> capture was checked for
                     clearance at detection), open, back to the capture pose. Each Fallback skips itself by its
                     CheckBool, so a failed move in one never falls through into the other: it fails pick_motion,
                     a motion fault. -->
                <Fallback name="capture_if_not_held">
                  <CheckBool name="held" key="pose6d_pick_ok" expected="true"/>
                  <MoveJ name="capture_back" arm_id="r" dry_run="{dry_run}" current_limits_ma="{current_limits_ma}" current_sustain_sec="0.05"
                         joint_degrees="25.99,28.98,105.06,5.48,38.98,-13.19"
                         velocity_percent="40" blend_radius_percent="0" timeout_sec="120"/>
                </Fallback>
                <Fallback name="drop_if_held">
                  <CheckBool name="nothing_held" key="pose6d_pick_ok" expected="false"/>
                  <Sequence name="drop">
                    <MoveJ name="drop_pose" arm_id="r" dry_run="{dry_run}" current_limits_ma="{current_limits_ma}" current_sustain_sec="0.05" joint_degrees="{drop_joint_degrees}"
                           velocity_percent="40" blend_radius_percent="0" timeout_sec="120"/>
                    <GripperOpenTo name="drop_release" arm_id="r" dry_run="{dry_run}" opening_m="{required_opening_m}"/>
                    <MoveJ name="capture_after_drop" arm_id="r" dry_run="{dry_run}" current_limits_ma="{current_limits_ma}" current_sustain_sec="0.05"
                           joint_degrees="25.99,28.98,105.06,5.48,38.98,-13.19"
                           velocity_percent="40" blend_radius_percent="0" timeout_sec="120"/>
                  </Sequence>
                </Fallback>
```

  - Speeds: set `velocity_percent="40"` on MoveJ `transit`, `prepare`, `transit_back`, `capture_after_search`, `view_default_pose`, `view_left_pose`, `view_right_pose`; MoveL `descend_fast` and `lift` → `"30"`, `lift_clear` → `"20"`. Leave every `nudge_*` move and `back_off_up` unchanged.
  - Header comment: step 3 "MoveJ transit+prepare" → mention 40 %; step 5 becomes: "MoveJ transit_back; nothing held: MoveJ capture_back; holding the object: MoveJ drop_pose to the detection's drop_joint_degrees, GripperOpenTo drop_release, MoveJ capture_after_drop; CheckBool pose6d_pick_ok." Update the "Speeds (2026-12-16)" comment in `pick_and_hold` to "Speeds (2026-12-17): straight moves 30 % (lift_clear 20 %) except the 30 mm next to the object at 10 %; free-space MoveJ 40 % (nudge moves 25 %)."

- [ ] **Step 4: Run the Python tree tests**

Run: `$PY -m pytest -q -p no:anyio src/behavior/realman_bt/test/test_pose6d_pick_tree.py`
Expected: all pass.

- [ ] **Step 5: Update the C++ end-to-end tree test** (`test_pose6d_pick_end.cpp`):
  - `DetectStub::providedPorts` list: add `"drop_joint_degrees"`.
  - In `testBackOffWaitsForTheDriverToComeBack`, replace the drop asserts with:

```cpp
  // Only the attempt that holds the object drops it, straight from transit_back; the backed-off one went back to
  // the capture pose instead.
  assert(count(w.motions, "drop_pose") == 1);
  assert(count(w.motions, "capture_back") == 1);
  const std::vector<std::string> tail(w.motions.end() - 4, w.motions.end());
  assert((tail == std::vector<std::string>{"transit_back", "drop_pose", "drop_release", "capture_after_drop"}));
```

  - In `testFailedPickMotionStopsTheRun`, remove `"capture_back"` from the list (a held pick no longer runs it), and add after that function:

```cpp
// A backed-off attempt that cannot get back to the capture pose stops the run too.
void testFailedCaptureBackAfterABackOffStopsTheRun() {
  World w;
  w.failing_motions = {"descend", "capture_back"};
  w.detect = [](const std::string&, int) { return DetectResult{true, false, false, true}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(r.policy_fault);
  assert(w.motions.back() == "capture_back");
  assert(count(w.motions, "drop_pose") == 0);
  assert(r.failed_ends == std::vector<std::string>{"stopped_on_motion_fault"});
}
```

  and call `testFailedCaptureBackAfterABackOffStopsTheRun();` in `main()` next to `testFailedPickMotionStopsTheRun();`.

- [ ] **Step 6: Build and run the C++ tree tests** with the Task 4 Step 3 command (same tarball contents). Expected: `test_pose6d_pick_end: 11 scenarios passed` (or the file's own count line) and `exit=0`.

- [ ] **Step 7: Commit**

```bash
git add config/behavior-trees/pose6d_pick.xml src/behavior/realman_bt/test/test_pose6d_pick_tree.py src/behavior/realman_bt/test/test_pose6d_pick_end.cpp
git -c user.name=mafumaful commit -m "perf(bt): pose6d pick goes straight to the drop pose, faster free moves

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Docs

**Files:**
- Modify: `website/docs/development/pose6d-perception.md`

- [ ] **Step 1: Update the pick tree section** (`config/behavior-trees/pose6d_pick.xml` table and the paragraphs after it):
  - Step 4 row: `MoveJ transit`、`MoveJ prepare` at 40 %.
  - Step 5 row: `descend_fast` 30 %, `descend` 10 %.
  - Step 7 row: `lift_clear` 20 %, `lift` 30 %.
  - Step 8 row becomes `MoveJ transit_back`；`Fallback capture_if_not_held`（没夹东西时 `MoveJ capture_back`）.
  - Step 9 row: `Fallback drop_if_held`: `MoveJ drop_pose`（关节角来自识别结果 `drop_joint_degrees`）、`GripperOpenTo drop_release`、`MoveJ capture_after_drop`；夹着物体时从过渡位直接去放料位，不再先回采集位.
  - Replace the paragraph that starts `放料位在树开头用 SetBlackboard drop_joint_degrees 设一次` with: 放料位在 `config/ros/pose6d_perception.yaml` 的 `profiles.right_wrist.drop_joint_degrees`（2026-12-17 在 SJD `r` 上手动示教：`-58.58,27.72,102.91,-4.16,49.57,-11.98`）。识别时把"过渡位 → 放料位 → 采集位"这段返回路径也做手臂间隙检查，走不通的抓取被拒（`ARM_PATH_COLLISION`，`return_path: true`），结果里带回 `drop_joint_degrees`，树直接用它。没有配置放料位时检查和结果与以前相同。
  - Replace the speed paragraph start `速度（2026-12-16）` with `速度（2026-12-17）：自由空间的关节运动（过渡、准备、回程、放料、换视点）用 40 %，离物体 30 mm 以外的直线运动用 30 %（夹住后先抬的 30 mm 用 20 %），贴近物体的最后 30 mm 仍是 10 %，推拨运动不变。此前为 25 % / 20 % / 10 %，一次默认视点就成功的抓取约 25 s。` and keep the older history sentences after it.
  - In the current-guard paragraph, add one sentence: `2026-12-17 提速后限值暂不变，按第一批实跑的峰值重新核对（正常峰值超过限值 80% 的关节改为新峰值的 1.5 倍，不超过 4000,7000,8000,6000,7500,3000）。`

- [ ] **Step 2: Update the motion_plan description** in the same file (search `motion_plan`): add a sentence that with `drop_joint_degrees` the checked path also covers transit → drop → capture.

- [ ] **Step 3: Commit**

```bash
git add website/docs/development/pose6d-perception.md
git -c user.name=mafumaful commit -m "docs(pose6d): drop pose from config, faster pick speeds

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: PR, deploy and verify (each external step needs the user's go-ahead)

- [ ] **Step 1: Full local checks**: pose6d suite, `test_pose6d_pick_tree.py`, and the Task 4 Step 3 SJD scratch build (both C++ tests). Then push and open a PR (body ends with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`), wait for CI, report to the user. Merging is the user's call.

- [ ] **Step 2: Deploy plan (after merge, with approval).** The action interface changed, so bringup (executor) and pose6d must run the same `realman_msgs`: rebuild the image and recreate both containers; hot copies are not enough.
  1. On SJD, check no BT executor is running (`docker exec realman_pi-realman_bringup_remote-1 bash -c "ps -eo args | grep -v grep | grep -c realman_bt_executor"` → 0) and no other session is deploying.
  2. Back up `config/ros/pose6d_perception.yaml` and `config/behavior-trees/pose6d_pick.xml` to `~/deploy-backups/faster-motion-20261217/`; tag the current image `pre-faster-motion-20261217`; tag the host commit.
  3. Apply the merged diff to the host deploy branch (`git apply --index`, commit; the host keeps uncommitted `.env` and config edits — never `reset --hard`). Add `drop_joint_degrees` under `right_wrist` in the host's uncommitted `config/ros/pose6d_perception.yaml` by hand (the patch skips that file).
  4. Build the image with the pinned base (`./rm65 build`, as on 12-16), then recreate `realman_bringup_remote` and `pose6d_perception` only (not recording, not the WAPR server). Copy `~/scratch/pick_series_1216.sh` back into the bringup container's `/tmp` (recreate wipes it).
  5. Write `~/deploy-backups/faster-motion-20261217/ROLLBACK.txt` (retag the previous image, restore the two files, recreate the two containers) — not as a runnable block in chat.
  6. Check pose6d logs "pose6d perception ready" and a dry run of `pose6d_pick.xml` reaching SUCCESS with `drop_pose` validated.

- [ ] **Step 3: Live picks (with approval):** 3 picks via `pick_series_1216.sh`. Report per-move durations against the spec table, the pick total, and every guarded move's peak currents.

- [ ] **Step 4: Current limits:** for each joint whose highest normal peak (no contact) on a guarded move exceeds 80 % of its limit, propose the new limit = 1.5 x that peak, capped at 4000,7000,8000,6000,7500,3000 (free) — a separate small PR, with the numbers, only if needed.
