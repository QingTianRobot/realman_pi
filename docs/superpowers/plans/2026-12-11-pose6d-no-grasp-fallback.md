# pose6d pick: automatic fallback when there is no grasp — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When pose6d finds no grasp, the pick tree changes strategy on its own (relaxed screening, other viewpoints, nudging the pile) and ends with `belt_empty` or `no_graspable_object`, never asking a person to rearrange the scene.

**Architecture:** pose6d_perception gains named screening profiles (tried in order on one observation) and a nudge planner that returns a checked push path with a `no_candidate` result. `DetectPose6dTarget` passes the profiles, asks for a nudge plan and writes it to the blackboard. `pose6d_pick.xml` becomes the escalation chain: three viewpoints per round, a nudge between rounds, at most three rounds, then a reported end.

**Tech Stack:** Python 3.10 + numpy (pose6d_perception, pytest), ROS 2 Humble actions (realman_msgs), C++17 bt_core leaves (realman_bt, plain-assert tests), BT XML.

Spec: `docs/superpowers/specs/2026-12-11-pose6d-no-grasp-fallback-design.md`.

## Global Constraints

- Relaxed profile changes only `grasp_collision.minimum_cluster_pixels` 3 → 15; tilt stays 40°.
- Never relaxed, refused in any profile at config load: fingertip–belt clearance `support_clearance_m` (10 mm), arm clearance / workspace / IK (`motion_plan`, `workspace_m`), covered-object rejection (`cover_*`), minimum width 12 mm (`grasp_tables.min_width_m`).
- Nudge: gripper fully closed, jaw broad side facing the push; start 30 mm behind the target and 15 cm up; down until the fingertips are 15 mm above the belt plane; straight push 60 mm; straight up. Whole path IK-solved, through the `motion_plan` arm-clearance check, and inside the workspace box with a 20 mm margin.
- Nudge target order: a detected object within 25 mm of an avoid position, then a covered object, then the centre of the densest cluster (most neighbours within 40 mm). Direction toward the emptiest free belt area, not the previous nudge direction.
- At most 2 nudges per cycle; at most 3 rounds × 3 viewpoints = 9 detections per cycle (spec cap: 10).
- End: `belt_empty` (no object detected at any of the three viewpoints in the last round, tree SUCCESS) or `no_graspable_object` (tree FAILURE); back at the capture pose either way.
- Detection errors other than `no_object` / `no_candidate` keep stopping the run at once (`policy_fault`).
- Live robot steps (Task 9) move the arm: only with the user's go-ahead, one step at a time.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never put private IPs or credentials in docs or config.

## Deviations from the spec (decided while planning; tell the user)

1. **No `NudgePile` C++ leaf.** The push is a `<BehaviorTree ID="NudgePile">` subtree of existing nodes (`MoveJ`, `MoveL`, `GripperOpenTo opening_m="0.001"` closes the jaws). Same motions, nothing new to test in C++.
2. **No separate `detected_count`.** The existing result field `instance_count` (segmented instances with valid depth) already tells `no_object` from objects present; the BT node turns it into an `objects_seen` output.
3. **Nudge planned only at the default viewpoint** (goal `plan_nudge: true` there), the view the workspace limits were tuned for. The previous direction is remembered inside that BT node and sent with the next goal (no blackboard round-trip).
4. **A motion failure in the nudge stops the run** (`policy_fault`, reason in the snapshot) instead of "lift and count as a used nudge": there is no node that lifts straight up from an unknown pose, and a stopped push usually means the driver has quarantined the arm. A failed MoveJ to an alternate viewpoint only skips that viewpoint.
5. **Detection limit** follows from the tree shape (9 detections), no counter node.

## File structure

| File | Responsibility |
|---|---|
| `src/driver/realman_msgs/action/DetectGraspTarget.action` | New goal fields (`screening_profiles`, `plan_nudge`, `previous_nudge_direction`) and result fields (`screening_profile`, `nudge_*`) |
| `config/ros/pose6d_perception.yaml` | `screening_profiles:` and `nudge:` sections |
| `src/perception/pose6d_perception/pose6d_perception/profiles.py` (new) | Validate profiles, refuse never-relaxed keys, apply a profile to settings |
| `src/perception/pose6d_perception/pose6d_perception/config.py` | Load both sections into `Settings` |
| `src/perception/pose6d_perception/pose6d_perception/motion_plan.py` | `MotionPlanner.plan_waypoints` for a multi-segment Cartesian path |
| `src/perception/pose6d_perception/pose6d_perception/nudge.py` (new) | Nudge target, direction, poses and checked plan |
| `src/perception/pose6d_perception/pose6d_perception/pipeline.py` | Screen per profile; plan a nudge on `no_candidate`; new outcome fields |
| `src/perception/pose6d_perception/pose6d_perception/node.py` | Pass the new goal fields to `detect` |
| `src/behavior/realman_bt/{include/realman_bt,src}/detect_pose6d_target_node.*` | New ports |
| `config/behavior-trees/pose6d_pick.xml` | Escalation chain |
| `src/behavior/realman_bt/test/test_pose6d_pick_tree.py` (new) | Structure test of the tree |
| Docs: `website/docs/development/pose6d-perception.md`, `behavior-tree-nodes.md`, `pose6d-grasp-tables.md`, `.agents/skills/developing-realman-behavior-trees/SKILL.md` | |

## Test commands

- **Perception (Mac, no ROS):**
  `cd /Users/miakho/Organizations/realman_pi-clutter-grasps && PYTHONPATH=src/perception/pose6d_perception:src/perception/pose6d_grasp_tables /private/tmp/claude-501/s/695168601066/scratchpad/p6venv/bin/python -m pytest src/perception/pose6d_perception/test -q`
  Baseline before Task 1: `284 passed, 1 skipped`. ROS node tests (`test_node.py`) skip without rclpy.
- **realman_msgs / realman_bt / ROS node tests:** in the `rm65-humble-rviz:local` image on SJDrealman, the recipe of `docs/superpowers/plans/2026-12-03-pose6d-perception-bt.md` Steps 2–3: rsync the worktree to `~/scratch/pose6d/repo` (`rsync -rlc --delete --exclude website --exclude node_modules --exclude 'sensor/OrbbecSDK_ROS2' --exclude 'sensor/realsense' ./ SJDrealman:~/scratch/pose6d/repo/`), then
  ```bash
  ssh SJDrealman 'docker run --rm --network none -v ~/scratch/pose6d/repo:/w/repo -w /w rm65-humble-rviz:local bash -lc "source /opt/ros/humble/setup.bash && source /opt/rm65_ws/install/setup.bash && colcon build --base-paths /w/repo/src/driver/realman_msgs /w/repo/src/perception /w/repo/src/behavior/realman_bt /w/repo/third_party/behavior_tree_cpp --packages-up-to realman_bt pose6d_perception --cmake-args -DBUILD_TESTING=ON > /w/build.log 2>&1; tail -5 /w/build.log; colcon test --packages-select realman_bt pose6d_perception --pytest-args -q > /w/test.log 2>&1; colcon test-result --verbose | tail -30"' < /dev/null
  ```
  The scratch dir is only build input; it touches no running container. Check free disk first (`df -h ~`); the 12-08 builds hit a full disk.

---

### Task 1: Action fields

**Files:**
- Modify: `src/driver/realman_msgs/action/DetectGraspTarget.action`

**Interfaces:**
- Produces (Python `DetectGraspTarget.Goal/Result`, C++ `realman_msgs::action::DetectGraspTarget`):
  - Goal: `string[] screening_profiles`, `bool plan_nudge`, `float64[] previous_nudge_direction`
  - Result: `string screening_profile`, `bool nudge_available`, `string nudge_reason`, `string nudge_instance_id`, `float64[3] nudge_target_m`, `float64[3] nudge_direction`, `float64[4] nudge_quaternion_wxyz`, `float64[6] nudge_transit_joint_degrees`, `float64[6] nudge_above_joint_degrees`, `float64[3] nudge_down_position_m`, `float64[3] nudge_end_position_m`, `float64[3] nudge_up_position_m`

- [ ] **Step 1: Add the goal fields** after the `avoid_radius_m` line (before the first `---`):

```text
string[] screening_profiles  # screening profiles tried in order on one observation (pose6d_perception.yaml
                             # screening_profiles); empty = the configured order (strict, then relaxed)
bool plan_nudge              # on no_candidate with objects detected, also plan a nudge of the pile (nudge_* fields)
float64[] previous_nudge_direction  # empty, or x,y,z (base) of the last nudge: the next one pushes another way
```

- [ ] **Step 2: Add the result fields** after `float64 arm_clearance_m` (before the second `---`):

```text
string screening_profile             # profile that produced the candidate (or the last one tried)
# Nudge plan, filled only for no_candidate when plan_nudge was set and a checked push exists. Execution:
# close the gripper, MoveJ capture pose -> nudge_transit_joint_degrees -> nudge_above_joint_degrees, MoveL down,
# MoveL push to the end, MoveL up, MoveJ transit. All TCP poses share nudge_quaternion_wxyz (tool tcpgrip, base).
bool nudge_available
string nudge_reason                  # failed_object | covered_object | densest_cluster
string nudge_instance_id
float64[3] nudge_target_m            # pushed object's centre in base (m)
float64[3] nudge_direction           # unit push direction in base (z = 0)
float64[4] nudge_quaternion_wxyz
float64[6] nudge_transit_joint_degrees
float64[6] nudge_above_joint_degrees # TCP above_m over the push start
float64[3] nudge_down_position_m     # push start, fingertips tip_clearance_m above the belt plane
float64[3] nudge_end_position_m      # push end, push_m along nudge_direction
float64[3] nudge_up_position_m       # above_m over the push end
```

- [ ] **Step 3: Build realman_msgs** with the container command (Test commands), `--packages-up-to realman_msgs` only. Expected: `Summary: 1 package finished`.

- [ ] **Step 4: Commit**

```bash
git add src/driver/realman_msgs/action/DetectGraspTarget.action
git commit -m "feat(msgs): DetectGraspTarget screening profiles and nudge plan

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Screening profiles in config

**Files:**
- Create: `src/perception/pose6d_perception/pose6d_perception/profiles.py`
- Modify: `src/perception/pose6d_perception/pose6d_perception/config.py` (`Settings`, `_profile_settings`)
- Modify: `config/ros/pose6d_perception.yaml` (new section after `grasp_collision:`)
- Test: `src/perception/pose6d_perception/test/test_profiles.py` (new), `test_config.py`

**Interfaces:**
- Produces:
  - `profiles.validate_screening_profiles(raw_section: dict | None) -> dict` returning `{"order": [str, ...], "profiles": {name: {"grasp_collision": {...}, "grasp_selection": {...}}}}`; `None` gives `{"order": ["strict"], "profiles": {"strict": {}}}`.
  - `profiles.with_profile(settings, overrides: dict) -> settings` (copy with `raw["grasp_collision"]` and `selection` overlaid; works for the `Settings` dataclass and for `SimpleNamespace` test settings).
  - `Settings.screening_profiles: dict` (the validated dict above), default when the section is missing.

- [ ] **Step 1: Write the failing tests** `test/test_profiles.py`:

```python
from types import SimpleNamespace as NS

import pytest

from pose6d_perception.profiles import validate_screening_profiles, with_profile


def test_missing_section_is_strict_only():
    assert validate_screening_profiles(None) == {"order": ["strict"], "profiles": {"strict": {}}}


def test_relaxed_profile_is_kept():
    out = validate_screening_profiles({"order": ["strict", "relaxed"], "profiles": {
        "strict": {}, "relaxed": {"grasp_collision": {"minimum_cluster_pixels": 15}}}})
    assert out["order"] == ["strict", "relaxed"]
    assert out["profiles"]["relaxed"] == {"grasp_collision": {"minimum_cluster_pixels": 15}}


@pytest.mark.parametrize("section,key,value", [
    ("grasp_collision", "support_clearance_m", 0.0),
    ("grasp_collision", "cover_tolerance_m", 0.02),
    ("grasp_collision", "cover_minimum_pixels", 300),
    ("grasp_tables", "min_width_m", 0.004),
    ("motion_plan", "minimum_clearance_m", 0.0),
    ("profile", "workspace_m", [[0, 0, 0], [1, 1, 1]]),
])
def test_never_relaxed_keys_are_refused(section, key, value):
    with pytest.raises(ValueError, match="never relaxed"):
        validate_screening_profiles({"order": ["bad"], "profiles": {"bad": {section: {key: value}}}})


@pytest.mark.parametrize("raw,message", [
    ({"order": ["missing"], "profiles": {"strict": {}}}, "unknown profile"),
    ({"order": [], "profiles": {"strict": {}}}, "order"),
    ({"order": ["r"], "profiles": {"r": {"grasp_collision": {"minimum_cluster_pixels": 0}}}}, "minimum_cluster_pixels"),
    ({"order": ["r"], "profiles": {"r": {"grasp_selection": {"maximum_down_angle_deg": 95}}}}, "maximum_down_angle_deg"),
])
def test_invalid_profiles_are_rejected(raw, message):
    with pytest.raises(ValueError, match=message):
        validate_screening_profiles(raw)


def test_with_profile_overlays_without_touching_the_original():
    settings = NS(raw={"grasp_collision": {"minimum_cluster_pixels": 3, "support_clearance_m": 0.01}, "x": 1},
                  selection={"maximum_down_angle_deg": 40.0})
    out = with_profile(settings, {"grasp_collision": {"minimum_cluster_pixels": 15}})
    assert out.raw["grasp_collision"] == {"minimum_cluster_pixels": 15, "support_clearance_m": 0.01}
    assert out.raw["x"] == 1 and out.selection == {"maximum_down_angle_deg": 40.0}
    assert settings.raw["grasp_collision"]["minimum_cluster_pixels"] == 3
    assert with_profile(settings, {}) is settings
```

- [ ] **Step 2: Run them, expect FAIL** (`ModuleNotFoundError: pose6d_perception.profiles`):
  `... -m pytest src/perception/pose6d_perception/test/test_profiles.py -q`

- [ ] **Step 3: Write `profiles.py`**

```python
"""Screening profiles: named, ordered overrides of the grasp screening limits (pure, no rclpy).

A detection screens one observation with each profile in order and stops at the first that yields a candidate.
Only the keys in RELAXABLE may change. Everything that keeps the gripper off the belt and the arm out of the
cell (support clearance, covered-object rejection, minimum width, workspace, IK, arm clearance) is never relaxed.
"""

import dataclasses
from types import SimpleNamespace

from .grasp_screening import validate_grasp_selection_config
from .object_render import validate_clutter_config

RELAXABLE = {
    "grasp_collision": {"minimum_cluster_pixels", "minimum_observed_fraction", "depth_tolerance_m"},
    "grasp_selection": {"maximum_down_angle_deg"},
}
DEFAULT = {"order": ["strict"], "profiles": {"strict": {}}}


def _check(name, profile):
    if not isinstance(profile, dict):
        raise ValueError(f"screening profile {name} must be a mapping")
    for section, keys in profile.items():
        allowed = RELAXABLE.get(section, set())
        for key in (keys or {}):
            if key not in allowed:
                raise ValueError(f"screening profile {name} may not change {section}.{key} (never relaxed)")
    collision = profile.get("grasp_collision") or {}
    if collision:
        validate_clutter_config({**collision})
    selection = profile.get("grasp_selection") or {}
    if selection:
        validate_grasp_selection_config({**selection})


def validate_screening_profiles(raw):
    if raw is None:
        return {"order": list(DEFAULT["order"]), "profiles": {"strict": {}}}
    profiles = dict(raw.get("profiles") or {})
    order = list(raw.get("order") or [])
    if not order:
        raise ValueError("screening_profiles.order must list at least one profile")
    for name in order:
        if name not in profiles:
            raise ValueError(f"screening_profiles.order names unknown profile {name}")
    cleaned = {}
    for name, profile in profiles.items():
        profile = profile or {}
        _check(name, profile)
        cleaned[name] = {section: dict(keys) for section, keys in profile.items() if keys}
    return {"order": order, "profiles": cleaned}


def with_profile(settings, overrides):
    """settings with the profile's overrides laid over raw['grasp_collision'] and selection."""
    if not overrides:
        return settings
    raw = dict(settings.raw)
    raw["grasp_collision"] = {**raw["grasp_collision"], **overrides.get("grasp_collision", {})}
    selection = {**settings.selection, **overrides.get("grasp_selection", {})}
    if dataclasses.is_dataclass(settings):
        return dataclasses.replace(settings, raw=raw, selection=selection)
    return SimpleNamespace(**{**vars(settings), "raw": raw, "selection": selection})
```

Before writing `_check`, open `object_render.validate_clutter_config` and `grasp_screening.validate_grasp_selection_config`: if either requires keys a partial profile lacks, validate the profile merged over the module's defaults (`{**DEFAULTS, **collision}` / `{**defaults, **selection}`) instead, so `minimum_cluster_pixels: 0` and `maximum_down_angle_deg: 95` still fail with messages naming the key. Adjust the test `match=` strings to the real messages only if they do not contain the key name.

- [ ] **Step 4: Run test_profiles.py, expect PASS.**

- [ ] **Step 5: Load the section into Settings.** In `config.py`:
  - `from .profiles import validate_screening_profiles`
  - in `class Settings` add, as the last field: `screening_profiles: dict = dataclasses.field(default_factory=lambda: {"order": ["strict"], "profiles": {"strict": {}}})` (import `dataclasses` if only `dataclass` is imported).
  - in `_profile_settings(...)`'s `Settings(...)` call add `screening_profiles=validate_screening_profiles(raw.get("screening_profiles"))`.

- [ ] **Step 6: Add the section to `config/ros/pose6d_perception.yaml`** right after the `grasp_collision:` block:

```yaml
# Screening profiles, tried in this order on ONE observation (no new capture); the first that yields a candidate
# wins. Only grasp_collision.{minimum_cluster_pixels, minimum_observed_fraction, depth_tolerance_m} and
# grasp_selection.maximum_down_angle_deg may change; everything that keeps the fingers off the belt and the arm
# out of the cell is never relaxed (refused at load). relaxed: a replay of 25 recorded SJD r scenes (196 posed
# plugs, 2026-12-11) gave 19 plugs with a grasp at 3 px and 40 at 15 px (the fingers' path touching a neighbour's
# edge); a 55 deg tilt limit added none, so the tilt stays.
screening_profiles:
  order: [strict, relaxed]
  profiles:
    strict: {}
    relaxed:
      grasp_collision: {minimum_cluster_pixels: 15}
```

- [ ] **Step 7: Config tests.** In `test_config.py`:
  - extend `test_repo_config_has_the_documented_sections` with `assert "screening_profiles" in raw` (use the variable that test already loads the repo yaml into);
  - add:

```python
def test_screening_profiles_load_into_settings(tmp_path):
    root = config_tree(tmp_path, mutate=lambda raw: raw.update(screening_profiles={
        "order": ["strict", "relaxed"],
        "profiles": {"strict": {}, "relaxed": {"grasp_collision": {"minimum_cluster_pixels": 15}}}}))
    settings = load_settings(root)
    assert settings.screening_profiles["order"] == ["strict", "relaxed"]


def test_a_never_relaxed_key_in_a_profile_fails_loading(tmp_path):
    root = config_tree(tmp_path, mutate=lambda raw: raw.update(screening_profiles={
        "order": ["bad"], "profiles": {"bad": {"grasp_collision": {"support_clearance_m": 0.0}}}}))
    with pytest.raises(ValueError, match="never relaxed"):
        load_settings(root)
```

  Use whatever loader name and `mutate` signature the existing `test_loads_models_profile_and_tool` uses (read that test first; replace `load_settings(root)` accordingly).

- [ ] **Step 8: Run the whole perception suite, expect `29x passed`, no failures.**

- [ ] **Step 9: Commit**

```bash
git add src/perception/pose6d_perception/pose6d_perception/profiles.py src/perception/pose6d_perception/pose6d_perception/config.py src/perception/pose6d_perception/test/test_profiles.py src/perception/pose6d_perception/test/test_config.py config/ros/pose6d_perception.yaml
git commit -m "feat(pose6d): screening profiles, never-relaxed keys refused at load

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Screen each profile in order

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/pipeline.py`
- Test: `src/perception/pose6d_perception/test/test_pipeline.py`

**Interfaces:**
- Consumes: `profiles.with_profile`, `Settings.screening_profiles` (Task 2).
- Produces:
  - `detect(..., screening_profiles=())`: names to try; empty = `settings.screening_profiles["order"]` (`["strict"]` when the settings object has no `screening_profiles`). Unknown name → `DetectionOutcome("invalid_goal", "unknown screening profile <name>")`.
  - `DetectionOutcome.screening_profile: str = ""` (profile that gave the candidate, or the last one tried).
  - `trace["screening"]`: list of `{"profile": name, "eligible": int}` per profile tried.
  - `_screen_all(classified, obs, model, table, table_problem, settings, ik_port, planner, avoid_positions_m, avoid_radius_m, trace, check_cancel) -> (eligible, unavailable, rows)` — the current per-instance loop, moved verbatim.

- [ ] **Step 1: Write the failing test** in `test_pipeline.py` (table section, after `test_table_without_a_reachable_grasp_explains_the_filters`). It records the `minimum_cluster_pixels` each screening call sees and makes only the relaxed one succeed:

```python
def test_profiles_are_tried_in_order_on_one_observation(tmp_path, monkeypatch):
    import pose6d_perception.pipeline as pl

    s = table_settings(tmp_path)
    s.screening_profiles = {"order": ["strict", "relaxed"], "profiles": {
        "strict": {}, "relaxed": {"grasp_collision": {"minimum_cluster_pixels": 15}}}}
    seen = []
    real = pl._screen_table_instance

    def spy(item, obs, table, settings, ik_port, model, planner=None):
        seen.append(settings.raw["grasp_collision"]["minimum_cluster_pixels"])
        if settings.raw["grasp_collision"]["minimum_cluster_pixels"] < 15:
            return [], [{"grasp_id": "*", "reason": "GRASP_PATH_COLLISION"}], {}
        return real(item, obs, table, settings, ik_port, model, planner)

    monkeypatch.setattr(pl, "_screen_table_instance", spy)
    vision = FakeVision()      # same construction the other table tests use
    trace = {}
    out = detect(scene_frame(), "", s, vision, ik(), trace=trace)
    assert out.reason == "ok" and out.screening_profile == "relaxed"
    assert seen[0] == 3 and seen[-1] == 15
    assert [row["profile"] for row in trace["screening"]] == ["strict", "relaxed"]
    assert vision.segment_calls == 1          # one capture, one segmentation for both profiles


def test_unknown_profile_is_invalid_goal(tmp_path):
    out = detect(scene_frame(), "", table_settings(tmp_path), FakeVision(), ik(), screening_profiles=["nope"])
    assert out.reason == "invalid_goal" and "nope" in out.message
```

  Read `FakeVision` and `test_enabled_table_is_used_before_contact_discs` first and build `FakeVision`/`scene_frame` exactly as those tests do. If `FakeVision` has no call counter, add `self.segment_calls = 0` in its `__init__` and `self.segment_calls += 1` in `detect_and_segment`. `table_settings` returns a `SimpleNamespace`, so setting `s.screening_profiles` works.

- [ ] **Step 2: Run, expect FAIL** (`unexpected keyword argument 'screening_profiles'` / no attribute `screening_profile`).

- [ ] **Step 3: Implement.** In `pipeline.py`:
  1. `from .profiles import with_profile`; add `screening_profile: str = ""` to `DetectionOutcome` (after `motion_checked`).
  2. Move the `for item in classified:` loop body (from `eligible, unavailable, rows = [], [], []` through `rows.append(row)` at the end of the loop) into:

```python
def _screen_all(classified, obs, model, table, table_problem, settings, ik_port, planner,
                avoid_positions_m, avoid_radius_m, trace, check_cancel):
    """Screen every reliable pose with one settings object; (eligible, unavailable, rows)."""
    eligible, unavailable, rows = [], [], []
    for item in classified:
        ...  # the existing loop body, unchanged
    return eligible, unavailable, rows
```

  3. In `detect`, add the parameter `screening_profiles=()`, and before `store = ObservationStore()` resolve the names:

```python
    configured = getattr(settings, "screening_profiles", None) or {"order": ["strict"], "profiles": {"strict": {}}}
    names = list(screening_profiles) or list(configured["order"])
    unknown = [name for name in names if name not in configured["profiles"]]
    if unknown:
        return DetectionOutcome("invalid_goal", f"unknown screening profile {unknown[0]}")
```

  4. Replace the moved loop in `detect` with:

```python
        trace["screening"] = []
        for name in names:
            profiled = with_profile(settings, configured["profiles"][name])
            eligible, unavailable, rows = _screen_all(classified, obs, model, table, table_problem, profiled, ik_port,
                                                      planner, avoid_positions_m, avoid_radius_m, trace, check_cancel)
            trace["screening"].append({"profile": name, "eligible": len(eligible)})
            if eligible or unavailable:
                break
        trace["screening_profile"] = name
```

  5. Every `DetectionOutcome(...)` built after screening (the `ik_unavailable`, `no_candidate` returns and `_outcome`) gets `screening_profile=name`: pass `name` into `_outcome` as a new last parameter `screening_profile` and set it there.

- [ ] **Step 4: Run the whole perception suite, expect all PASS** (the old tests use the default `["strict"]`).

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception/pose6d_perception/pipeline.py src/perception/pose6d_perception/test/test_pipeline.py
git commit -m "feat(pose6d): screen one observation with each profile in order

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: `MotionPlanner.plan_waypoints`

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/motion_plan.py`
- Test: `src/perception/pose6d_perception/test/test_motion_plan.py`

**Interfaces:**
- Produces: `MotionPlanner.plan_waypoints(poses_base: list[np.ndarray 4x4]) -> (plan: dict, None, {}) | (None, reason: str, details: dict)`.
  - The arm goes capture → transit (first pose raised `transit_lift_m`) → `poses_base[0]` (MoveJ) → each next pose by MoveL → back to transit → capture.
  - `plan` keys: `transit_joint_degrees`, `transit_position_m`, `transit_quaternion_wxyz`, `waypoint_joint_degrees` (one per pose), `arm_clearance_m`.
  - Reasons: `WAYPOINT_IK_UNREACHABLE` (details `waypoint`), `WAYPOINT_BRANCH_JUMP`, `TRANSIT_IK_UNREACHABLE`, `ARM_PATH_COLLISION`, `GRASP_CHECK_UNAVAILABLE`.

- [ ] **Step 1: Write the failing tests** (append to `test_motion_plan.py`):

```python
def test_plan_waypoints_chains_every_segment_and_returns_to_transit():
    ik = ChainIk()
    prepare, grasp = poses()
    plan, reason, _ = planner(ik).plan_waypoints([prepare, grasp, prepare])
    assert reason is None
    assert len(plan["waypoint_joint_degrees"]) == 3
    assert plan["transit_position_m"][2] > prepare[2, 3]
    assert plan["arm_clearance_m"] >= 0.0
    # each MoveL segment is solved in approach_steps pieces, each seeded from the previous solution
    assert len(ik.calls) >= 1 + 2 * planner(ChainIk()).config["approach_steps"]


def test_plan_waypoints_rejects_an_unreachable_waypoint():
    prepare, grasp = poses()
    plan, reason, details = planner(ChainIk(unreachable_z=-0.2)).plan_waypoints([from_pose([-0.25, 0.1, 0.1], QUAT), grasp])
    assert plan is None and reason in ("WAYPOINT_IK_UNREACHABLE", "TRANSIT_IK_UNREACHABLE")


def test_plan_waypoints_rejects_a_branch_jump():
    prepare, grasp = poses()
    plan, reason, _ = planner(ChainIk(jump=True)).plan_waypoints([prepare, grasp])
    assert plan is None and reason == "WAYPOINT_BRANCH_JUMP"
```

- [ ] **Step 2: Run, expect FAIL** (`AttributeError: plan_waypoints`).

- [ ] **Step 3: Implement** (method of `MotionPlanner`, after `plan`):

```python
    def plan_waypoints(self, poses_base):
        """Checked capture -> transit -> poses_base[0] (MoveJ) -> each next pose (MoveL) -> transit -> capture.
        (plan, None, {}) or (None, reason, details)."""
        config = self.config
        poses = [rigid(pose) for pose in poses_base]
        result = self._solve(poses[0], self.start)
        failure = self._failure(result)
        if failure is not False:
            reason, details = failure
            return None, reason or "WAYPOINT_IK_UNREACHABLE", {**details, "waypoint": 0}
        chain = [[float(v) for v in result["joint_solution_degrees"]]]
        waypoints = [chain[0]]
        for index in range(1, len(poses)):
            start, end = poses[index - 1], poses[index]
            for k in range(1, config["approach_steps"] + 1):
                target = end.copy()
                target[:3, 3] = start[:3, 3] + (end[:3, 3] - start[:3, 3]) * k / config["approach_steps"]
                result = self._solve(target, chain[-1])
                failure = self._failure(result)
                if failure is not False:
                    reason, details = failure
                    return None, reason or "WAYPOINT_IK_UNREACHABLE", {**details, "waypoint": index, "step": k}
                joints = [float(v) for v in result["joint_solution_degrees"]]
                jump = float(np.max(np.abs(np.subtract(joints, chain[-1]))))
                if jump > config["approach_max_joint_step_deg"]:
                    return None, "WAYPOINT_BRANCH_JUMP", {"waypoint": index, "step": k, "joint_jump_deg": jump}
                chain.append(joints)
            waypoints.append(chain[-1])

        transit_pose = poses[0].copy()
        transit_pose[2, 3] += config["transit_lift_m"]
        result = self._solve(transit_pose, chain[0])
        failure = self._failure(result)
        if failure is not False:
            reason, details = failure
            return None, reason or "TRANSIT_IK_UNREACHABLE", details
        transit = [float(v) for v in result["joint_solution_degrees"]]

        clearance = path_clearance(self.scene, [self.start, transit] + chain + [transit, self.start], config)
        details = {"arm_clearance_m": clearance["clearance_m"], "own_part": clearance["own_part"],
                   "obstacle": clearance["obstacle"], "segment": clearance["segment"],
                   "at_joint_degrees": clearance["joint_degrees"]}
        if not clearance["clearance_m"] >= config["minimum_clearance_m"]:
            return None, "ARM_PATH_COLLISION", details
        position, quaternion = to_pose(transit_pose)
        return {"transit_joint_degrees": transit, "transit_position_m": [float(v) for v in position],
                "transit_quaternion_wxyz": [float(v) for v in quaternion], "waypoint_joint_degrees": waypoints,
                **details}, None, {}
```

  The ChainIk fixture only knows the recorded SJD chain, so `test_plan_waypoints_rejects_an_unreachable_waypoint` uses a pose above `unreachable_z`; if ChainIk answers the first waypoint anyway, pick the z so the first `_solve` is refused (any z above `-0.2`).

- [ ] **Step 4: Run test_motion_plan.py, expect PASS.**

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception/pose6d_perception/motion_plan.py src/perception/pose6d_perception/test/test_motion_plan.py
git commit -m "feat(pose6d): plan a checked multi-segment Cartesian path

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Nudge planner

**Files:**
- Create: `src/perception/pose6d_perception/pose6d_perception/nudge.py`
- Modify: `config/ros/pose6d_perception.yaml` (new `nudge:` section after `motion_plan:`), `config.py` (`Settings.nudge`)
- Test: `src/perception/pose6d_perception/test/test_nudge.py` (new)

**Interfaces:**
- Consumes: `MotionPlanner.plan_waypoints` (Task 4); `support_plane.fit_support_plane(depth_m, K, exclude, minimum_depth_m)` → `{"normal": [3], "offset": float, ...}` in the camera frame, or None.
- Produces:
  - `validate_nudge_config(raw: dict | None) -> dict` (None → `{"enabled": False}`).
  - `instance_points_base(obs) -> dict[str, np.ndarray(3)]`: median back-projected masked depth of each instance with a mask and ≥ 4 valid depth pixels, in base.
  - `nudge_targets(points, rows, avoid_positions_m, avoid_radius_m, cluster_radius_m) -> list[(instance_id, reason)]`.
  - `push_directions(target_xy, points, workspace_m, previous, config) -> list[np.ndarray(2)]`, best first.
  - `nudge_poses(target, direction, belt_z, tip_below_tcp_m, config) -> list[4x4]` = `[above, down, end, up]` in base.
  - `plan_nudge(obs, rows, settings, planner, avoid_positions_m, avoid_radius_m, previous_direction) -> dict | None` with keys `reason, instance_id, target_m, direction, quaternion_wxyz, transit_joint_degrees, above_joint_degrees, down_position_m, end_position_m, up_position_m`.

- [ ] **Step 1: Config section** (after the `motion_plan:` block):

```yaml
# Nudging the pile when a detection finds nothing to grasp (planned at the default viewpoint, executed by
# pose6d_pick.xml). The jaws are closed; their broad side (TCP closing axis) faces the push. Plugs are 12-23 mm
# tall, so fingertips 15 mm above the belt plane push the plug bodies without touching the belt.
nudge:
  enabled: true
  behind_m: 0.03          # push starts this far behind the target centre
  push_m: 0.06            # straight push length (through the target)
  above_m: 0.15           # approach / leave height above the push start / end
  tip_clearance_m: 0.015  # fingertips above the fitted belt plane during the push
  cluster_radius_m: 0.04  # neighbours closer than this make a cluster
  margin_m: 0.02          # every TCP waypoint stays this far inside the profile workspace_m box (x, y)
  directions: 8           # push directions tried, evenly spaced
  min_turn_deg: 45.0      # a push differs from the previous one by at least this
  probe_m: 0.10           # free space is measured this far along the push from the target
  max_plans: 12           # IK/clearance plans tried before giving up
```

- [ ] **Step 2: Write the failing tests** `test/test_nudge.py`:

```python
import numpy as np
import pytest

from pose6d_perception.nudge import (nudge_poses, nudge_targets, plan_nudge, push_directions,
                                     validate_nudge_config)

CFG = validate_nudge_config({"enabled": True, "behind_m": 0.03, "push_m": 0.06, "above_m": 0.15,
                             "tip_clearance_m": 0.015, "cluster_radius_m": 0.04, "margin_m": 0.02,
                             "directions": 8, "min_turn_deg": 45.0, "probe_m": 0.10, "max_plans": 12})
WORKSPACE = [[-0.5, -0.33, -0.21], [0.17, 0.21, 0.36]]


def test_missing_section_disables_nudging():
    assert validate_nudge_config(None) == {"enabled": False}


@pytest.mark.parametrize("key,value", [("push_m", 0), ("directions", 2), ("tip_clearance_m", -0.01)])
def test_invalid_nudge_config_is_rejected(key, value):
    with pytest.raises(ValueError, match=key):
        validate_nudge_config({**CFG, key: value})


def test_failed_object_comes_first_then_covered_then_densest():
    points = {"a": np.array([0.0, 0.0, 0.0]), "b": np.array([0.03, 0.0, 0.0]),
              "c": np.array([0.2, 0.1, 0.0]), "d": np.array([-0.2, -0.1, 0.0])}
    rows = [{"instance_id": "c", "grasp_screening_rejections": [{"reason": "OBJECT_COVERED"}]},
            {"instance_id": "d", "selection_reason": "AVOIDED"}]
    order = nudge_targets(points, rows, [[-0.2, -0.1, 0.0]], 0.025, 0.04)
    assert order[0] == ("d", "failed_object")
    assert order[1] == ("c", "covered_object")
    assert order[2][1] == "densest_cluster" and order[2][0] in ("a", "b")


def test_push_goes_to_the_empty_side_and_not_back_the_previous_way():
    points = {"t": np.array([0.0, 0.0, 0.0]), "n": np.array([0.06, 0.0, 0.0])}
    best = push_directions(np.zeros(2), points, WORKSPACE, None, CFG)[0]
    assert best[0] < -0.5                       # away from the neighbour at +x
    turned = push_directions(np.zeros(2), points, WORKSPACE, np.array([-1.0, 0.0, 0.0]), CFG)
    assert all(np.dot(d, [-1.0, 0.0]) < np.cos(np.radians(45.0)) + 1e-9 for d in turned)


def test_directions_that_leave_the_workspace_are_dropped():
    edge = np.array([0.12, 0.0])                # 50 mm from the +x workspace face
    kept = push_directions(edge, {"t": np.array([0.12, 0.0, 0.0])}, WORKSPACE, None, CFG)
    assert kept and len(kept) < CFG["directions"] + 1
    for d in kept:
        assert edge[0] + (CFG["push_m"] - CFG["behind_m"]) * d[0] <= WORKSPACE[1][0] - CFG["margin_m"] + 1e-9
    assert push_directions(np.array([0.16, 0.0]), {}, WORKSPACE, None, CFG) == []   # target past the margin


def test_poses_close_axis_faces_the_push_and_heights_follow_the_belt():
    above, down, end, up = nudge_poses(np.array([0.1, 0.0, -0.1]), np.array([0.0, 1.0]), -0.12, 0.03, CFG)
    for pose in (above, down, end, up):
        assert np.allclose(pose[:3, 2], [0, 0, -1])      # TCP z straight down
        assert np.allclose(pose[:3, 1], [0, 1, 0])       # closing axis y along the push
    assert np.isclose(down[2, 3], -0.12 + 0.015 + 0.03)
    assert np.allclose(down[:2, 3], [0.1, -0.03]) and np.allclose(end[:2, 3], [0.1, 0.03])
    assert np.isclose(above[2, 3], down[2, 3] + 0.15) and np.isclose(up[2, 3], end[2, 3] + 0.15)


class FakePlanner:
    def __init__(self, refuse=0):
        self.calls, self.refuse = [], refuse

    def plan_waypoints(self, poses):
        self.calls.append(poses)
        if len(self.calls) <= self.refuse:
            return None, "WAYPOINT_IK_UNREACHABLE", {}
        return {"transit_joint_degrees": [1] * 6, "waypoint_joint_degrees": [[2] * 6, [3] * 6, [4] * 6, [5] * 6],
                "arm_clearance_m": 0.05, "transit_position_m": [0, 0, 0], "transit_quaternion_wxyz": [1, 0, 0, 0]}, None, {}


def test_plan_nudge_tries_the_next_direction_after_a_refused_plan(monkeypatch):
    import pose6d_perception.nudge as nudge

    monkeypatch.setattr(nudge, "instance_points_base", lambda obs: {"a": np.array([0.0, 0.0, -0.1]),
                                                                     "b": np.array([0.03, 0.0, -0.1])})
    monkeypatch.setattr(nudge, "belt_height", lambda obs, xy: -0.12)
    settings = type("S", (), {"nudge": CFG, "profile": {"workspace_m": WORKSPACE}, "tip_below_tcp_m": 0.03})()
    planner = FakePlanner(refuse=1)
    out = plan_nudge({}, [], settings, planner, [], 0.025, None)
    assert out["reason"] == "densest_cluster" and len(planner.calls) == 2
    assert out["above_joint_degrees"] == [2] * 6 and out["transit_joint_degrees"] == [1] * 6
    assert np.isclose(np.linalg.norm(out["direction"][:2]), 1.0) and out["direction"][2] == 0.0


def test_plan_nudge_gives_up_after_max_plans(monkeypatch):
    import pose6d_perception.nudge as nudge

    monkeypatch.setattr(nudge, "instance_points_base", lambda obs: {"a": np.array([0.0, 0.0, -0.1])})
    monkeypatch.setattr(nudge, "belt_height", lambda obs, xy: -0.12)
    settings = type("S", (), {"nudge": {**CFG, "max_plans": 5}, "profile": {"workspace_m": WORKSPACE},
                              "tip_below_tcp_m": 0.03})()
    planner = FakePlanner(refuse=999)
    assert plan_nudge({}, [], settings, planner, [], 0.025, None) is None
    assert len(planner.calls) == 5              # 8 directions possible, capped at max_plans


def test_disabled_or_no_belt_plane_plans_nothing(monkeypatch):
    import pose6d_perception.nudge as nudge

    monkeypatch.setattr(nudge, "instance_points_base", lambda obs: {"a": np.array([0.0, 0.0, -0.1])})
    monkeypatch.setattr(nudge, "belt_height", lambda obs, xy: None)
    settings = type("S", (), {"nudge": CFG, "profile": {"workspace_m": WORKSPACE}, "tip_below_tcp_m": 0.03})()
    assert plan_nudge({}, [], settings, FakePlanner(), [], 0.025, None) is None
    settings.nudge = {"enabled": False}
    assert plan_nudge({}, [], settings, FakePlanner(), [], 0.025, None) is None
```

- [ ] **Step 3: Run, expect FAIL** (`ModuleNotFoundError: pose6d_perception.nudge`).

- [ ] **Step 4: Write `nudge.py`**

```python
"""Nudge the pile when nothing can be grasped (pure numpy + the injected motion planner, no rclpy).

Target: a detected object a grasp already failed on (within avoid_radius_m of an avoid position), else a covered
object, else the object with the most neighbours within cluster_radius_m. Direction: of `directions` evenly spaced
headings, those whose push stays inside the workspace box (margin_m) and turns at least min_turn_deg from the
previous push, ordered by free space probe_m along the push (distance to the nearest other object). Path: closed
jaws, broad side (TCP closing axis y) facing the push, TCP z straight down: above -> down -> end -> up.
"""

import math

import cv2
import numpy as np

from .frames import to_pose
from .support_plane import fit_support_plane

_POSITIVE = ("behind_m", "push_m", "above_m", "cluster_radius_m", "probe_m")


def validate_nudge_config(raw):
    if raw is None:
        return {"enabled": False}
    out = dict(raw)
    if type(out.get("enabled")) is not bool:
        raise ValueError("nudge.enabled must be true or false")
    if not out["enabled"]:
        return {"enabled": False}
    for key in _POSITIVE:
        if not (isinstance(out.get(key), (int, float)) and math.isfinite(out[key]) and out[key] > 0):
            raise ValueError(f"nudge.{key} must be > 0")
    for key in ("tip_clearance_m", "margin_m", "min_turn_deg"):
        if not (isinstance(out.get(key), (int, float)) and math.isfinite(out[key]) and out[key] >= 0):
            raise ValueError(f"nudge.{key} must be >= 0")
    if type(out.get("directions")) is not int or out["directions"] < 4:
        raise ValueError("nudge.directions must be an integer >= 4")
    if type(out.get("max_plans")) is not int or out["max_plans"] < 1:
        raise ValueError("nudge.max_plans must be an integer >= 1")
    return out


def _back_project(depth, K, mask):
    v, u = np.nonzero(mask)
    z = depth[v, u]
    ok = np.isfinite(z) & (z > 0)
    if ok.sum() < 4:
        return None
    u, v, z = u[ok], v[ok], z[ok]
    K = np.asarray(K, dtype=np.float64)
    x = (u - K[0, 2]) * z / K[0, 0]
    y = (v - K[1, 2]) * z / K[1, 1]
    return np.median(np.stack([x, y, z], axis=1), axis=0)


def instance_points_base(obs):
    depth = np.asarray(obs["depth_m"], dtype=np.float64)
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    points = {}
    for iid, item in (obs.get("instances") or {}).items():
        if item.get("mask") is None:
            continue
        p = _back_project(depth, obs["K"], np.asarray(item["mask"], bool))
        if p is not None:
            points[str(iid)] = (base_camera @ np.append(p, 1.0))[:3]
    return points


def belt_height(obs, xy, minimum_depth_m=0.0):
    """Belt plane z (base) under xy, fitted with every instance left out; None when no plane fits."""
    depth = np.asarray(obs["depth_m"], dtype=np.float64)
    objects = np.zeros(depth.shape, np.uint8)
    for item in (obs.get("instances") or {}).values():
        if item.get("mask") is not None:
            objects |= np.asarray(item["mask"], np.uint8)
    objects = cv2.dilate(objects, np.ones((41, 41), np.uint8)) > 0
    plane = fit_support_plane(depth, obs["K"], objects, minimum_depth_m)
    if plane is None:
        return None
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    normal_c = np.asarray(plane["normal"], dtype=np.float64)
    point_b = base_camera @ np.append(-plane["offset"] * normal_c, 1.0)
    normal_b = base_camera[:3, :3] @ normal_c
    if abs(normal_b[2]) < 0.5:
        return None                                  # not a belt (a wall or the floor seen edge-on)
    return float(point_b[2] - (normal_b[0] * (xy[0] - point_b[0]) + normal_b[1] * (xy[1] - point_b[1])) / normal_b[2])


def nudge_targets(points, rows, avoid_positions_m, avoid_radius_m, cluster_radius_m):
    order, used = [], set()
    for iid, p in points.items():
        if any(np.linalg.norm(p - np.asarray(a, dtype=np.float64)) <= avoid_radius_m for a in avoid_positions_m):
            order.append((iid, "failed_object"))
            used.add(iid)
    for row in rows:
        iid = str(row.get("instance_id"))
        if iid in points and iid not in used and any(
                r.get("reason") == "OBJECT_COVERED" for r in row.get("grasp_screening_rejections") or []):
            order.append((iid, "covered_object"))
            used.add(iid)
    def neighbours(iid):
        return sum(1 for j, q in points.items() if j != iid and np.linalg.norm((q - points[iid])[:2]) < cluster_radius_m)
    rest = sorted((iid for iid in points if iid not in used), key=lambda iid: (-neighbours(iid), iid))
    return order + [(iid, "densest_cluster") for iid in rest]


def push_directions(target_xy, points, workspace_m, previous, config):
    lo = np.asarray(workspace_m[0][:2], dtype=np.float64) + config["margin_m"]
    hi = np.asarray(workspace_m[1][:2], dtype=np.float64) - config["margin_m"]
    target_xy = np.asarray(target_xy, dtype=np.float64)[:2]
    previous_xy = None
    if previous is not None and np.linalg.norm(np.asarray(previous)[:2]) > 0:
        previous_xy = np.asarray(previous, dtype=np.float64)[:2] / np.linalg.norm(np.asarray(previous)[:2])
    others = [q[:2] for q in points.values() if np.linalg.norm(q[:2] - target_xy) > 1e-6]
    scored = []
    for k in range(config["directions"]):
        angle = 2 * math.pi * k / config["directions"]
        d = np.array([math.cos(angle), math.sin(angle)])
        if previous_xy is not None and np.dot(d, previous_xy) >= math.cos(math.radians(config["min_turn_deg"])) - 1e-9:
            continue
        start = target_xy - config["behind_m"] * d
        end = start + config["push_m"] * d
        if not (np.all(start >= lo) and np.all(start <= hi) and np.all(end >= lo) and np.all(end <= hi)):
            continue
        probe = target_xy + config["probe_m"] * d
        free = min((np.linalg.norm(probe - q) for q in others), default=float("inf"))
        scored.append((-free, k, d))
    return [d for _, _, d in sorted(scored, key=lambda s: (s[0], s[1]))]


def nudge_poses(target, direction, belt_z, tip_below_tcp_m, config):
    d = np.array([direction[0], direction[1], 0.0])
    d /= np.linalg.norm(d)
    z = np.array([0.0, 0.0, -1.0])
    rotation = np.column_stack([np.cross(d, z), d, z])
    down_z = belt_z + config["tip_clearance_m"] + tip_below_tcp_m
    start = np.array([target[0], target[1], down_z]) - config["behind_m"] * d
    end = start + config["push_m"] * d
    def pose(p):
        T = np.eye(4)
        T[:3, :3], T[:3, 3] = rotation, p
        return T
    lift = np.array([0.0, 0.0, config["above_m"]])
    return [pose(start + lift), pose(start), pose(end), pose(end + lift)]


def plan_nudge(obs, rows, settings, planner, avoid_positions_m, avoid_radius_m, previous_direction):
    config = settings.nudge
    if not config.get("enabled") or planner is None:
        return None
    points = instance_points_base(obs)
    tries = 0
    for iid, reason in nudge_targets(points, rows, avoid_positions_m, avoid_radius_m, config["cluster_radius_m"]):
        target = points[iid]
        belt_z = belt_height(obs, target[:2])
        if belt_z is None:
            return None
        for d in push_directions(target[:2], points, settings.profile["workspace_m"], previous_direction, config):
            if tries >= config["max_plans"]:
                return None
            tries += 1
            poses = nudge_poses(target, d, belt_z, settings.tip_below_tcp_m, config)
            plan, _, _ = planner.plan_waypoints(poses)
            if plan is None:
                continue
            _, quaternion = to_pose(poses[0])
            joints = plan["waypoint_joint_degrees"]
            return {"reason": reason, "instance_id": iid, "target_m": [float(v) for v in target],
                    "direction": [float(d[0]), float(d[1]), 0.0], "quaternion_wxyz": [float(v) for v in quaternion],
                    "transit_joint_degrees": plan["transit_joint_degrees"], "above_joint_degrees": joints[0],
                    "down_position_m": [float(v) for v in poses[1][:3, 3]],
                    "end_position_m": [float(v) for v in poses[2][:3, 3]],
                    "up_position_m": [float(v) for v in poses[3][:3, 3]]}
    return None
```

  Check `frames.to_pose`'s return (position, quaternion wxyz) before relying on it; `pipeline._outcome` already uses it that way.

- [ ] **Step 5: Settings fields.** In `config.py`: `from .nudge import validate_nudge_config`; add to `Settings` (after `screening_profiles`): `nudge: dict = dataclasses.field(default_factory=lambda: {"enabled": False})` and `tip_below_tcp_m: float = 0.0`; in `_profile_settings` pass `nudge=validate_nudge_config(raw.get("nudge"))` and `tip_below_tcp_m = motion_plan gripper length_m - T_flange_tcp[2, 3]`:

```python
    tip_below_tcp_m = float(raw["motion_plan"]["gripper"]["length_m"]) - float(T_flange_tcp[2, 3]) \
        if raw.get("motion_plan") else 0.0
```

  (use the local variable `_profile_settings` already computes `T_flange_tcp` into; on r: 0.261 − 0.231 = 0.030 m).

- [ ] **Step 6: Run the whole perception suite, expect all PASS.** Add to `test_config.py`: `assert settings.nudge["enabled"] is True and abs(settings.tip_below_tcp_m - (0.261 - tcp_z)) < 1e-9` in the repo-config test, with `tcp_z` the repo profile's tcpgrip z the test can read from settings (`settings.T_flange_tcp[2][3]`).

- [ ] **Step 7: Commit**

```bash
git add src/perception/pose6d_perception/pose6d_perception/nudge.py src/perception/pose6d_perception/pose6d_perception/config.py src/perception/pose6d_perception/test/test_nudge.py src/perception/pose6d_perception/test/test_config.py config/ros/pose6d_perception.yaml
git commit -m "feat(pose6d): plan a checked nudge of the pile

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Detection returns the nudge plan

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/pipeline.py`, `node.py`
- Test: `src/perception/pose6d_perception/test/test_pipeline.py`, `test_node.py`

**Interfaces:**
- Consumes: `nudge.plan_nudge` (Task 5), `_screen_all` / profile loop (Task 3), action fields (Task 1).
- Produces:
  - `detect(..., plan_nudge=False, previous_nudge_direction=None)`.
  - `DetectionOutcome` fields with defaults: `nudge_available=False`, `nudge_reason=""`, `nudge_instance_id=""`, `nudge_target_m=[0]*3`, `nudge_direction=[0]*3`, `nudge_quaternion_wxyz=[1,0,0,0]`, `nudge_transit_joint_degrees=[0]*6`, `nudge_above_joint_degrees=[0]*6`, `nudge_down_position_m=[0]*3`, `nudge_end_position_m=[0]*3`, `nudge_up_position_m=[0]*3`.
  - `trace["nudge"]`: the plan dict or None.

- [ ] **Step 1: Write the failing tests** (`test_pipeline.py`):

```python
def test_no_candidate_with_plan_nudge_returns_the_plan(tmp_path, monkeypatch):
    import pose6d_perception.pipeline as pl

    plan = {"reason": "densest_cluster", "instance_id": "0", "target_m": [0.1, 0.0, -0.1],
            "direction": [0.0, 1.0, 0.0], "quaternion_wxyz": [0, 1, 0, 0], "transit_joint_degrees": [1] * 6,
            "above_joint_degrees": [2] * 6, "down_position_m": [0.1, -0.03, -0.075],
            "end_position_m": [0.1, 0.03, -0.075], "up_position_m": [0.1, 0.03, 0.075]}
    calls = []
    monkeypatch.setattr(pl, "_plan_nudge_path", lambda *a, **k: calls.append(a) or plan)
    s = table_settings(tmp_path)
    s.nudge = {"enabled": True}
    blocked = ...  # a scene_frame() whose plugs all fail screening: reuse the setup of
                   # test_table_without_a_reachable_grasp_explains_the_filters
    out = detect(blocked, "", s, FakeVision(), ik(), plan_nudge=True, previous_nudge_direction=[1.0, 0.0, 0.0])
    assert out.reason == "no_candidate" and out.nudge_available
    assert out.nudge_reason == "densest_cluster" and out.nudge_up_position_m == [0.1, 0.03, 0.075]
    assert list(calls[0][6]) == [1.0, 0.0, 0.0]   # previous direction reaches the planner


def test_no_nudge_unless_asked_or_planned(tmp_path, monkeypatch):
    import pose6d_perception.pipeline as pl

    monkeypatch.setattr(pl, "_plan_nudge_path", lambda *a, **k: None)
    s = table_settings(tmp_path)
    s.nudge = {"enabled": True}
    blocked = ...  # same scene as above
    out = detect(blocked, "", s, FakeVision(), ik(), plan_nudge=True)
    assert out.reason == "no_candidate" and not out.nudge_available
    monkeypatch.setattr(pl, "_plan_nudge_path", lambda *a, **k: pytest.fail("planned without plan_nudge"))
    assert not detect(blocked, "", s, FakeVision(), ik()).nudge_available
```

  Replace both `...` with the exact frame/settings construction of `test_table_without_a_reachable_grasp_explains_the_filters` (copy it; do not leave `...`).

- [ ] **Step 2: Run, expect FAIL.**

- [ ] **Step 3: Implement** in `pipeline.py`:
  - Add the outcome fields listed above.
  - `detect` gets `plan_nudge=False, previous_nudge_direction=None` (keyword-only, after `avoid_radius_m`). The parameter name shadows the function, so import it as `from .nudge import plan_nudge as _plan_nudge_path` and call `_plan_nudge_path(...)` (the tests patch `pl._plan_nudge_path`). In the tests the frame has no arm states, so `planner` is None; the patched function ignores that. The real `plan_nudge` returns None without a planner.
  - In the `no_candidate` branch (after `detail` is computed), before returning:

```python
            outcome = DetectionOutcome("no_candidate", detail, observation_id=oid, instance_count=len(usable),
                                       screening_profile=name)
            if plan_nudge:
                plan = _plan_nudge_path(obs, rows, settings, planner, list(avoid_positions_m), avoid_radius_m,
                                        previous_nudge_direction)
                trace["nudge"] = plan
                if plan is not None:
                    outcome = _with_nudge(outcome, plan)
            return outcome
```

  and

```python
def _with_nudge(outcome, plan):
    outcome.nudge_available = True
    outcome.nudge_reason = plan["reason"]
    outcome.nudge_instance_id = str(plan["instance_id"])
    outcome.nudge_target_m = _floats(plan["target_m"])
    outcome.nudge_direction = _floats(plan["direction"])
    outcome.nudge_quaternion_wxyz = _floats(plan["quaternion_wxyz"])
    outcome.nudge_transit_joint_degrees = _floats(plan["transit_joint_degrees"])
    outcome.nudge_above_joint_degrees = _floats(plan["above_joint_degrees"])
    outcome.nudge_down_position_m = _floats(plan["down_position_m"])
    outcome.nudge_end_position_m = _floats(plan["end_position_m"])
    outcome.nudge_up_position_m = _floats(plan["up_position_m"])
    outcome.message += f"; nudge {plan['reason']} instance {plan['instance_id']}"
    return outcome
```

  Settings objects in old tests may lack `nudge`: `plan_nudge` in nudge.py reads `settings.nudge`, so guard in pipeline: `if plan_nudge and getattr(settings, "nudge", {}).get("enabled"):`.
  - In `node.py` `_run`: validate and pass the goal fields:

```python
        previous = [float(v) for v in goal.previous_nudge_direction]
        if previous and (len(previous) != 3 or not np.all(np.isfinite(previous))):
            return DetectionOutcome("invalid_goal", "previous_nudge_direction must be empty or x,y,z")
```

  and in the `detect(...)` call add `screening_profiles=list(goal.screening_profiles), plan_nudge=bool(goal.plan_nudge), previous_nudge_direction=previous or None`. The result is filled from `outcome.__dict__` already; every new outcome field name matches a result field.
  - Debug bundle: `debug_bundle.py` writes `trace` entries it knows; add `"screening": trace.get("screening")` and `"nudge": trace.get("nudge")` to the `report.json` dict it builds (find where `"rows"` is written and add beside it, JSON-safe lists only).

- [ ] **Step 4: Node test** (`test_node.py`, runs only with rclpy — in the container): add to the parametrized `test_bad_avoid_list_is_invalid_goal` style a case `{"previous_nudge_direction": [1.0, 0.0]}` → `invalid_goal`.

- [ ] **Step 5: Run the perception suite on the Mac (all PASS), then the container command (node tests PASS).**

- [ ] **Step 6: Commit**

```bash
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): no_candidate carries a checked nudge plan when asked

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: `DetectPose6dTarget` ports

**Files:**
- Modify: `src/behavior/realman_bt/include/realman_bt/detect_pose6d_target_node.hpp`, `src/behavior/realman_bt/src/detect_pose6d_target_node.cpp`
- Test: `src/behavior/realman_bt/test/test_detect_pose6d_target_node.cpp`

**Interfaces:**
- Consumes: Task 1 action fields.
- Produces (ports):
  - Inputs: `screening_profiles` (string, default `""`, comma list → goal), `plan_nudge` (bool, default `false`).
  - Outputs: `screening_profile` (string), `objects_seen` (bool: `instance_count > 0` on ok/no_object/no_candidate; false otherwise), `nudge_available` (bool), `nudge_transit_joint_degrees`, `nudge_above_joint_degrees` (MoveJ format), `nudge_down_pose`, `nudge_end_pose`, `nudge_up_pose` (MoveL format `x,y,z,qw,qx,qy,qz`).
  - Bidirectional-free fault flag: output `fault` (bool) written **true only** on a failure other than `no_object` / `no_candidate`; never written false.
  - Member `std::vector<double> last_nudge_direction_`: set from `result.nudge_direction` whenever a plan is returned; sent as `goal_.previous_nudge_direction` (empty before the first plan).
  - Dry run: writes `objects_seen=true`, `nudge_available=false`, empty nudge strings, succeeds as before.

- [ ] **Step 1: Failing tests.** In the fake server's execute lambda add mode 6: `result->reason = "no_candidate"; result->instance_count = 5; result->screening_profile = "relaxed"; result->nudge_available = true; result->nudge_direction = {0, 1, 0}; result->nudge_quaternion_wxyz = {0, 1, 0, 0}; result->nudge_transit_joint_degrees = {1,1,1,1,1,1}; result->nudge_above_joint_degrees = {2,2,2,2,2,2}; result->nudge_down_position_m = {0.1, -0.03, -0.075}; result->nudge_end_position_m = {0.1, 0.03, -0.075}; result->nudge_up_position_m = {0.1, 0.03, 0.075};` and record the goal into `ServerState`: `std::atomic<int> last_profiles{-1}; std::atomic<bool> last_plan_nudge{false}; std::atomic<int> last_previous_size{-1};` set in the goal callback from `goal->screening_profiles.size()`, `goal->plan_nudge`, `goal->previous_nudge_direction.size()`. Add the remaps the tests read to `Fixture::config` (`screening_profile`, `objects_seen`, `nudge_available`, `nudge_transit`, `nudge_above`, `nudge_down`, `nudge_end`, `nudge_up`, `fault` → same-named keys), then:

```cpp
  // no_candidate with a nudge plan: FAILURE, the plan on the blackboard, fault untouched; the next goal of the
  // same node carries the planned direction as previous_nudge_direction.
  {
    Fixture f;
    state.mode = 6;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    auto config = f.config(ros_node.get(), false);
    config.port_values["plan_nudge"] = "true";
    config.port_values["screening_profiles"] = "strict,relaxed";
    Node node("nudge", config);
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(state.last_profiles == 2 && state.last_plan_nudge && state.last_previous_size == 0);
    assert(f.blackboard->get<bool>("nudge_available").value_or(false));
    assert(f.blackboard->get<bool>("objects_seen").value_or(false));
    assert(!f.blackboard->get<bool>("fault").has_value());
    assert(f.read("screening_profile") == "relaxed");
    assert(f.read("nudge_above") == "2,2,2,2,2,2" && f.read("nudge_transit") == "1,1,1,1,1,1");
    assert(f.read("nudge_down") == "0.1,-0.03,-0.075,0,1,0,0");
    assert(f.read("nudge_up") == "0.1,0.03,0.075,0,1,0,0");
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(state.last_previous_size == 3);
  }

  // A server-side refusal sets fault; no_candidate without a plan clears nudge_available.
  {
    Fixture f;
    state.mode = 4;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    Node refused("refused", f.config(ros_node.get(), false));
    assert(tickUntilDone(refused, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(f.blackboard->get<bool>("fault").value_or(false));
    assert(!f.blackboard->get<bool>("objects_seen").value_or(true));
    state.mode = 1;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    f.blackboard->set<bool>("nudge_available", true);
    Node plain("plain", f.config(ros_node.get(), false));
    assert(tickUntilDone(plain, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(!f.blackboard->get<bool>("nudge_available").value_or(true));
  }
```

  Read `Fixture` first: if it builds `config.port_remap` from a fixed list, add the new names there; `f.read` reads strings, booleans are read with `f.blackboard->get<bool>`.

- [ ] **Step 2: Build in the container, expect the test to fail** (unknown ports / asserts).

- [ ] **Step 3: Implement.**
  - `providedPorts()`: add

```cpp
      bt_core::InputPort<std::string>("screening_profiles", "",
                                      "Screening profiles to try in order, comma list; empty = pose6d's configured order"),
      bt_core::InputPort<bool>("plan_nudge", "false", "On no_candidate also plan a nudge of the pile (default viewpoint only)"),
      bt_core::OutputPort<std::string>("screening_profile", "Profile that produced the result"),
      bt_core::OutputPort<bool>("objects_seen", "True when pose6d segmented at least one object with depth"),
      bt_core::OutputPort<bool>("fault", "Set true on any failure other than no_object/no_candidate; never written false"),
      bt_core::OutputPort<bool>("nudge_available", "A checked nudge plan was returned"),
      bt_core::OutputPort<std::string>("nudge_transit_joint_degrees", "Nudge transit joints, MoveJ format"),
      bt_core::OutputPort<std::string>("nudge_above_joint_degrees", "Joints above the push start, MoveJ format"),
      bt_core::OutputPort<std::string>("nudge_down_pose", "Push start pose, MoveL format"),
      bt_core::OutputPort<std::string>("nudge_end_pose", "Push end pose, MoveL format"),
      bt_core::OutputPort<std::string>("nudge_up_pose", "Pose above the push end, MoveL format"),
```

  - In the clear-outputs block at the start of a run (where `object_position` and `reason` are cleared) add: `setOutput<std::string>("screening_profile", ""); setOutput<bool>("objects_seen", false); setOutput<bool>("nudge_available", false);` and the five nudge strings `""`.
  - In `start()` after the avoid parsing: split `screening_profiles` on `,` (trim spaces, drop empties) into `goal_.screening_profiles`; `goal_.plan_nudge = getInput<bool>("plan_nudge").value_or(false); goal_.previous_nudge_direction = last_nudge_direction_;`.
  - Dry run branch: also `setOutput<bool>("objects_seen", true);`.
  - On every received result (ok, no_object/no_candidate, refusal): `setOutput<std::string>("screening_profile", result.screening_profile);` and `setOutput<bool>("objects_seen", result.instance_count > 0);`.
  - In the `no_object || no_candidate` branch, before `reset()`:

```cpp
      if (result.nudge_available) {
        setOutput<bool>("nudge_available", true);
        setOutput<std::string>("nudge_transit_joint_degrees", formatJoints(result.nudge_transit_joint_degrees));
        setOutput<std::string>("nudge_above_joint_degrees", formatJoints(result.nudge_above_joint_degrees));
        setOutput<std::string>("nudge_down_pose", formatPose(result.nudge_down_position_m, result.nudge_quaternion_wxyz));
        setOutput<std::string>("nudge_end_pose", formatPose(result.nudge_end_position_m, result.nudge_quaternion_wxyz));
        setOutput<std::string>("nudge_up_pose", formatPose(result.nudge_up_position_m, result.nudge_quaternion_wxyz));
        last_nudge_direction_.assign(result.nudge_direction.begin(), result.nudge_direction.end());
      }
```

  - `fail(reason)` is used for every hard failure: add `setOutput<bool>("fault", true);` inside `fail()`, and make the `no_object/no_candidate` branch keep using `setFailureReason` directly (it already does), so it never sets `fault`. Check that no other path calls `fail()` for a no_candidate.
  - Header: `std::vector<double> last_nudge_direction_;` and update the class comment (new ports, fault semantics).

- [ ] **Step 4: Build + test in the container, expect PASS** (`test_detect_pose6d_target_node` and the whole `realman_bt` suite; note any test already red on main per memory `realman-bt-cpp-test-recipe` and compare against main, not zero).

- [ ] **Step 5: Docs.** `website/docs/development/behavior-tree-nodes.md`, the `DetectPose6dTarget` section: add the new ports to its port table and one paragraph on `fault` (true only for errors a person must look at), `objects_seen` and the nudge outputs. `.agents/skills/developing-realman-behavior-trees/SKILL.md`: extend the `DetectPose6dTarget` line with "screening profiles, nudge plan".

- [ ] **Step 6: Commit**

```bash
git add src/behavior/realman_bt website/docs/development/behavior-tree-nodes.md .agents/skills/developing-realman-behavior-trees/SKILL.md
git commit -m "feat(bt): DetectPose6dTarget passes screening profiles and writes the nudge plan

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 8: Escalation chain in `pose6d_pick.xml`

**Files:**
- Modify: `config/behavior-trees/pose6d_pick.xml`
- Create: `src/behavior/realman_bt/test/test_pose6d_pick_tree.py`
- Modify: `src/behavior/realman_bt/CMakeLists.txt` only if Python tree tests are listed there one by one (check how `test_control_pick_tree.py` is registered and do the same)
- Modify docs: `website/docs/development/pose6d-perception.md`, `pose6d-grasp-tables.md`

**Interfaces:**
- Consumes: Task 7 ports. Blackboard keys used: `policy_fault`, `belt_empty`, `nudge_available`, `seen_default`, `seen_left`, `seen_right`, `failed_positions`, `pose6d_pick_ok`, plus the existing grasp keys.
- Alternate viewpoints (first values; Task 9 measures and may replace them): left = capture with J1 +15°, right = capture with J1 −15°:
  - default `25.99,28.98,105.06,5.48,38.98,-13.19`
  - left `40.99,28.98,105.06,5.48,38.98,-13.19`
  - right `10.99,28.98,105.06,5.48,38.98,-13.19`

- [ ] **Step 1: Write the failing structure test** `test_pose6d_pick_tree.py`:

```python
"""config/behavior-trees/pose6d_pick.xml: escalation chain when nothing can be grasped."""
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).parents[4]
TREE = ROOT / "config/behavior-trees/pose6d_pick.xml"
CAPTURE = "25.99,28.98,105.06,5.48,38.98,-13.19"


def _trees():
    return {bt.attrib["ID"]: bt for bt in ET.parse(TREE).getroot().findall("BehaviorTree")}


def _detects(tree):
    return list(tree.iter("DetectPose6dTarget"))


def test_three_viewpoints_each_with_its_own_seen_flag_and_the_fault_flag():
    detects = _detects(_trees()["FindTarget"])
    assert [d.attrib["objects_seen"] for d in detects] == ["{seen_default}", "{seen_left}", "{seen_right}"]
    assert all(d.attrib["fault"] == "{policy_fault}" for d in detects)
    assert all(d.attrib["screening_profiles"] == "strict,relaxed" for d in detects)
    assert [d.attrib.get("plan_nudge", "false") for d in detects] == ["true", "false", "false"]


def test_every_viewpoint_is_guarded_by_the_fault_flag():
    views = _trees()["FindTarget"].find(".//Fallback[@name='viewpoints']")
    for view in views:
        assert view[0].tag == "CheckBool" and view[0].attrib == {"key": "policy_fault", "expected": "false"}


def test_at_most_three_rounds_and_the_nudge_runs_only_when_planned():
    find = _trees()["FindTarget"]
    retry = find.find(".//Retry[@name='look_rounds']")
    assert retry.attrib["num_attempts"] == "3"
    gate = retry.find(".//Fallback[@name='nudge_if_planned']")
    assert gate[0].attrib == {"key": "nudge_available", "expected": "false"}
    assert gate[1].tag == "SubTree" and gate[1].attrib["ID"] == "NudgePile"


def test_nudge_closes_the_jaws_pushes_slowly_and_stops_the_run_if_a_motion_fails():
    nudge = _trees()["NudgePile"]
    ok, failed = list(nudge.find("Fallback"))
    tags = [(c.tag, c.attrib.get("name")) for c in ok]
    assert tags[:2] == [("MoveJ", "nudge_from_capture"), ("GripperOpenTo", "close_for_nudge")]
    assert ok.find("GripperOpenTo").attrib["opening_m"] == "0.001"
    moves = [c for c in ok if c.tag == "MoveL"]
    assert [m.attrib["pose"] for m in moves] == ["{nudge_down_pose}", "{nudge_end_pose}", "{nudge_up_pose}"]
    assert all(m.attrib["velocity_percent"] == "5" for m in moves)
    assert any(c.tag == "SetBool" and c.attrib == {"key": "policy_fault", "value": "true"} for c in failed)


def test_belt_empty_only_without_a_fault_and_with_nothing_seen():
    end = _trees()["FindTarget"].find(".//Sequence[@name='nothing_to_pick']")
    why = end.find(".//Sequence[@name='belt_is_empty']")
    checks = [c.attrib for c in why if c.tag == "CheckBool"]
    assert checks[0] == {"key": "policy_fault", "expected": "false"}
    assert {"key": "seen_default", "expected": "false"} in checks and {"key": "seen_right", "expected": "false"} in checks
    main = _trees()["MainTree"]
    top = main.find("Sequence/Fallback")
    assert top[-1].attrib == {"name": "belt_empty", "key": "belt_empty", "expected": "true"}


def test_the_search_starts_and_ends_at_the_capture_pose():
    find = _trees()["FindTarget"]
    assert find.find(".//MoveJ[@name='view_default_pose']").attrib["joint_degrees"] == CAPTURE
    assert find.find(".//MoveJ[@name='capture_after_search']").attrib["joint_degrees"] == CAPTURE
```

- [ ] **Step 2: Run** `... -m pytest src/behavior/realman_bt/test/test_pose6d_pick_tree.py -q` (plain pytest works on the Mac, the test only parses XML). Expect FAIL (`KeyError: 'FindTarget'`).

- [ ] **Step 3: Rewrite the tree.** Keep the header comment, updated to describe the chain (replace "A failed detection ... ends the run at once" by the escalation description and the two end reasons). Body:

```xml
<root main_tree_to_execute="MainTree"
      realman_arm_id="r"
      realman_required_arms="r"
      realman_launch="arm_move"
      realman_stop_on_terminal="true"
      realman_exit_on_terminal="true">
  <BehaviorTree ID="MainTree">
    <Sequence name="pose6d_pick_run">
      <SetBool key="policy_fault" value="false"/>
      <SetBool key="belt_empty" value="false"/>
      <SetBool key="nudge_available" value="false"/>
      <Fallback name="pick_or_report">
        <RetryUnlessFault name="pose6d_pick" num_attempts="3">
          <Sequence name="pick_attempt">
            <SetBool key="pose6d_pick_ok" value="false"/>
            <SubTree ID="FindTarget"/>
            <GripperOpenTo name="open_to_width" arm_id="r" dry_run="{dry_run}" opening_m="{required_opening_m}"/>
            <MoveJ name="transit" arm_id="r" dry_run="{dry_run}" joint_degrees="{transit_joint_degrees}"
                   velocity_percent="10" blend_radius_percent="0" timeout_sec="120"/>
            <MoveJ name="prepare" arm_id="r" dry_run="{dry_run}" joint_degrees="{prepare_joint_degrees}"
                   velocity_percent="10" blend_radius_percent="0" timeout_sec="120"/>
            <!-- pick_or_back_off: unchanged from the previous version of this file -->
            <Fallback name="pick_or_back_off">
              ... (copy the existing pick_and_put_back and back_off sequences verbatim) ...
            </Fallback>
            <MoveJ name="transit_back" arm_id="r" dry_run="{dry_run}" joint_degrees="{transit_joint_degrees}"
                   velocity_percent="10" blend_radius_percent="0" timeout_sec="120"/>
            <MoveJ name="capture_back" arm_id="r" dry_run="{dry_run}"
                   joint_degrees="25.99,28.98,105.06,5.48,38.98,-13.19"
                   velocity_percent="10" blend_radius_percent="0" timeout_sec="120"/>
            <CheckBool key="pose6d_pick_ok" expected="true"/>
          </Sequence>
        </RetryUnlessFault>
        <CheckBool name="belt_empty" key="belt_empty" expected="true"/>
      </Fallback>
    </Sequence>
  </BehaviorTree>

  <!-- Look for a grasp: up to 3 rounds; each round nudges the pile first when the previous round planned a
       nudge, then tries the default, left and right viewpoints (strict, then relaxed screening on each).
       Nothing found: back to the capture pose, policy_fault set (no more pick attempts), belt_empty set when no
       viewpoint of the last round saw any object and no detection error happened. -->
  <BehaviorTree ID="FindTarget">
    <Fallback name="find_target">
      <Retry name="look_rounds" num_attempts="3">
        <Sequence name="look_round">
          <CheckBool key="policy_fault" expected="false"/>
          <SetBool key="seen_default" value="false"/>
          <SetBool key="seen_left" value="false"/>
          <SetBool key="seen_right" value="false"/>
          <Fallback name="nudge_if_planned">
            <CheckBool key="nudge_available" expected="false"/>
            <SubTree ID="NudgePile"/>
          </Fallback>
          <Fallback name="viewpoints">
            <Sequence name="view_default">
              <CheckBool key="policy_fault" expected="false"/>
              <MoveJ name="view_default_pose" arm_id="r" dry_run="{dry_run}"
                     joint_degrees="25.99,28.98,105.06,5.48,38.98,-13.19"
                     velocity_percent="10" blend_radius_percent="0" timeout_sec="120"/>
              <DetectPose6dTarget name="detect_default" arm_id="r" dry_run="{dry_run}" timeout_sec="90"
                                  screening_profiles="strict,relaxed" plan_nudge="true"
                                  objects_seen="{seen_default}" fault="{policy_fault}"
                                  nudge_available="{nudge_available}"
                                  nudge_transit_joint_degrees="{nudge_transit_joint_degrees}"
                                  nudge_above_joint_degrees="{nudge_above_joint_degrees}"
                                  nudge_down_pose="{nudge_down_pose}" nudge_end_pose="{nudge_end_pose}"
                                  nudge_up_pose="{nudge_up_pose}"
                                  avoid_positions="{failed_positions}" object_position="{object_position}"
                                  transit_joint_degrees="{transit_joint_degrees}"
                                  prepare_joint_degrees="{prepare_joint_degrees}"
                                  prepare_pose="{prepare_pose}" grasp_pose="{grasp_pose}"
                                  required_opening_m="{required_opening_m}"/>
            </Sequence>
            <Sequence name="view_left">
              <CheckBool key="policy_fault" expected="false"/>
              <MoveJ name="view_left_pose" arm_id="r" dry_run="{dry_run}"
                     joint_degrees="40.99,28.98,105.06,5.48,38.98,-13.19"
                     velocity_percent="10" blend_radius_percent="0" timeout_sec="120"/>
              <DetectPose6dTarget name="detect_left" arm_id="r" dry_run="{dry_run}" timeout_sec="90"
                                  screening_profiles="strict,relaxed"
                                  objects_seen="{seen_left}" fault="{policy_fault}"
                                  avoid_positions="{failed_positions}" object_position="{object_position}"
                                  transit_joint_degrees="{transit_joint_degrees}"
                                  prepare_joint_degrees="{prepare_joint_degrees}"
                                  prepare_pose="{prepare_pose}" grasp_pose="{grasp_pose}"
                                  required_opening_m="{required_opening_m}"/>
            </Sequence>
            <Sequence name="view_right">
              <CheckBool key="policy_fault" expected="false"/>
              <MoveJ name="view_right_pose" arm_id="r" dry_run="{dry_run}"
                     joint_degrees="10.99,28.98,105.06,5.48,38.98,-13.19"
                     velocity_percent="10" blend_radius_percent="0" timeout_sec="120"/>
              <DetectPose6dTarget name="detect_right" arm_id="r" dry_run="{dry_run}" timeout_sec="90"
                                  screening_profiles="strict,relaxed"
                                  objects_seen="{seen_right}" fault="{policy_fault}"
                                  avoid_positions="{failed_positions}" object_position="{object_position}"
                                  transit_joint_degrees="{transit_joint_degrees}"
                                  prepare_joint_degrees="{prepare_joint_degrees}"
                                  prepare_pose="{prepare_pose}" grasp_pose="{grasp_pose}"
                                  required_opening_m="{required_opening_m}"/>
            </Sequence>
          </Fallback>
        </Sequence>
      </Retry>
      <Sequence name="nothing_to_pick">
        <MoveJ name="capture_after_search" arm_id="r" dry_run="{dry_run}"
               joint_degrees="25.99,28.98,105.06,5.48,38.98,-13.19"
               velocity_percent="10" blend_radius_percent="0" timeout_sec="120"/>
        <Fallback name="why_nothing">
          <Sequence name="belt_is_empty">
            <CheckBool key="policy_fault" expected="false"/>
            <CheckBool key="seen_default" expected="false"/>
            <CheckBool key="seen_left" expected="false"/>
            <CheckBool key="seen_right" expected="false"/>
            <SetBool key="belt_empty" value="true"/>
          </Sequence>
          <SetBool key="belt_empty" value="false"/>
        </Fallback>
        <SetBool key="policy_fault" value="true"/>
        <CheckBool name="no_graspable_object" key="belt_empty" expected="true"/>
        <CheckBool name="stop_search" key="policy_fault" expected="false"/>
      </Sequence>
    </Fallback>
  </BehaviorTree>

  <!-- Push the pile once along the plan of the last default-viewpoint detection: closed jaws, 5 %, then back.
       Any motion failure stops the run (policy_fault): a stopped push usually means the arm is quarantined. -->
  <BehaviorTree ID="NudgePile">
    <Fallback name="nudge_or_stop">
      <Sequence name="nudge">
        <MoveJ name="nudge_from_capture" arm_id="r" dry_run="{dry_run}"
               joint_degrees="25.99,28.98,105.06,5.48,38.98,-13.19"
               velocity_percent="10" blend_radius_percent="0" timeout_sec="120"/>
        <GripperOpenTo name="close_for_nudge" arm_id="r" dry_run="{dry_run}" opening_m="0.001"/>
        <MoveJ name="nudge_transit" arm_id="r" dry_run="{dry_run}" joint_degrees="{nudge_transit_joint_degrees}"
               velocity_percent="10" blend_radius_percent="0" timeout_sec="120"/>
        <MoveJ name="nudge_above" arm_id="r" dry_run="{dry_run}" joint_degrees="{nudge_above_joint_degrees}"
               velocity_percent="10" blend_radius_percent="0" timeout_sec="120"/>
        <MoveL name="nudge_down" arm_id="r" dry_run="{dry_run}" pose="{nudge_down_pose}" velocity_percent="5" timeout_sec="60"/>
        <MoveL name="nudge_push" arm_id="r" dry_run="{dry_run}" pose="{nudge_end_pose}" velocity_percent="5" timeout_sec="60"/>
        <MoveL name="nudge_up" arm_id="r" dry_run="{dry_run}" pose="{nudge_up_pose}" velocity_percent="5" timeout_sec="60"/>
        <MoveJ name="nudge_transit_back" arm_id="r" dry_run="{dry_run}" joint_degrees="{nudge_transit_joint_degrees}"
               velocity_percent="10" blend_radius_percent="0" timeout_sec="120"/>
        <SetBool key="nudge_available" value="false"/>
      </Sequence>
      <Sequence name="nudge_failed">
        <SetBool key="nudge_available" value="false"/>
        <SetBool key="policy_fault" value="true"/>
        <CheckBool name="nudge_motion_failed" key="policy_fault" expected="false"/>
      </Sequence>
    </Fallback>
  </BehaviorTree>
</root>
```

  Replace the `...` line in `pick_or_back_off` with the two existing sequences, copied unchanged from the current file. Notes for the implementer:
  - `nothing_to_pick` always fails (belt empty: `stop_search` fails because `policy_fault` is now true; otherwise `no_graspable_object` fails first and names the end in the snapshot). `RetryUnlessFault` then stops on `policy_fault`, and `pick_or_report` turns `belt_empty=true` into SUCCESS.
  - The test's `test_belt_empty_only_without_a_fault_and_with_nothing_seen` expects `MainTree/Sequence/Fallback` last child `CheckBool name=belt_empty`; keep that shape.
  - Check the `Retry` node's port name in `third_party/behavior_tree_cpp` (`num_attempts` per the `RetryUnlessFault` doc comment); fix the XML and the test if it differs.
  - `GripperOpenTo` dry run with a literal `opening_m` validates it (`0.001` > 0), fine.
  - The dry run succeeds through `view_default` (detect dry run succeeds), so the nudge path is covered only by the structure test.

- [ ] **Step 4: Run the structure test (PASS), then the container suite** — `testPose6dPickTreeDryRunSucceeds` in `test_input_mode_executor.cpp` must still pass (the tree loads with every node registered and a dry run reaches SUCCESS). Also run `test_tree_contract.py` / `test_tree_startup_metadata.py` if they glob all trees.

- [ ] **Step 5: Docs.** `website/docs/development/pose6d-perception.md`: new section "没有可抓取时的自动策略" (write in the page's language) covering: screening profiles (what relaxed changes and the 19 → 40 replay, what is never relaxed), the nudge plan (target order, direction, motion, checks, config keys), the tree flow (rounds, viewpoints, nudge, `belt_empty` / `no_graspable_object`, `policy_fault` for detection errors and failed nudge motions), and that the alternate viewpoints are J1 ±15° from the capture pose until measured. `pose6d-grasp-tables.md`: one sentence where screening is described, pointing to the profiles section. No new routes, so `website/tests/site.spec.ts` is unchanged.

- [ ] **Step 6: Commit**

```bash
git add config/behavior-trees/pose6d_pick.xml src/behavior/realman_bt/test/test_pose6d_pick_tree.py src/behavior/realman_bt/CMakeLists.txt website/docs/development/pose6d-perception.md website/docs/development/pose6d-grasp-tables.md
git commit -m "feat(bt): pose6d pick escalates on no grasp: relaxed screening, viewpoints, nudge

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 9: Replay acceptance, deploy, live verification

Offline parts need no approval. **Every step that moves the arm or changes SJD needs the user's go-ahead first** (deploy, viewpoint check, nudge, full run). Before deploying: check the host branch, take backups, write ROLLBACK.txt, and check for other sessions working on SJD (standing rules).

- [ ] **Step 1: Replay acceptance (read-only).** Copy the new `pose6d_perception` package into a scratch dir on SJD and run the replay inside the pose6d container with `PYTHONPATH` pointing at the scratch copy (do not overwrite the container's code). Use `/private/tmp/claude-501/s/695168601066/scene_relax.py` as the base: screen each instance through `pipeline._screen_all` with `with_profile` for `strict` then `relaxed` (first profile with candidates wins), over `$(cat /tmp/bundles_r.txt /tmp/bundles_today.txt)` and the enabled table.
  Expected: `TOTAL instances with a grasp: 40 of 196` (strict alone: 19).
  For the run-7 bundle `20261211T023717_135Z-82ef10cb`, call `nudge.plan_nudge` with a planner whose `plan_waypoints` uses the replay's offline IK (`replay.OFFLINE_IK`) and an `ArmScene` with no other arms. Expected: a plan with reason `densest_cluster` or `covered_object`, and an end pose inside `workspace_m`. Report the target instance and direction, and render the push line onto the bundle's `rgb.jpg` for the user.

- [ ] **Step 2: Deploy (user go-ahead).** Hot-copy, same as the 12-11 deploys:
  - pose6d_perception package files and `config/ros/pose6d_perception.yaml` into the pose6d container; restart only that node.
  - realman_msgs and realman_bt rebuilt in the bringup container: action fields changed, so pose6d and bringup must both run the new interface.
  - `pose6d_pick.xml` into `/opt/rm65_ws/config/behavior-trees/`.
  - Backups and ROLLBACK.txt in `~/deploy-backups/no-grasp-fallback-20261211/`.
  - A host tag `pre-deploy-no-grasp-fallback-20261211`.

- [ ] **Step 3: Viewpoints (user go-ahead).**
  - For left and right, check the path offline first: `MotionPlanner` clearance from the capture pose, with live arm states.
  - Then on the robot: MoveJ at 10 % from the capture pose to that viewpoint, grab a frame (`/tmp/grab.py`), and check the whole belt is in view.
  - Run one detection there (`/pose6d_perception/detect_grasp_target` goal with `screening_profiles: [strict, relaxed]`) and send the user the images.
  - If a viewpoint misses the belt or comes near anything, change J1 (and J5 if needed) in steps of 5°. Update the XML, the structure test, and the docs with the measured joints, then commit.

- [ ] **Step 4: First nudge (user go-ahead).**
  - Pick a small cluster. Run one default-viewpoint detection with `plan_nudge: true` and show the user the planned push drawn on the image.
  - Run the `NudgePile` steps by hand, with `push_m` temporarily set to 0.03 in the host yaml.
  - Watch the effect, then restore 0.06.
  - Record what moved, and adjust `tip_clearance_m` / `push_m` only with data.

- [ ] **Step 5: Full cycles (user go-ahead).**
  - Run the tree on the pile with the manual executor command:
    `ros2 run realman_bt realman_bt_executor --ros-args -p tree_file:=/opt/rm65_ws/config/behavior-trees/pose6d_pick.xml -p dry_run:=false -p autostart:=true -p exit_on_terminal:=true -p stop_on_terminal:=true -p arm_id:=r -p runtime_snapshot_file:=/opt/rm65_ws/logs/pose6d_pick/runN.json`
  - Report per run: viewpoints tried, the profile that found the grasp, nudges done, and the end reason.
  - Update memory `sjd-clutter-grasps-deploy-20261209.md` with the results.

- [ ] **Step 6: Push the branch** (`git push origin feat/pose6d-clutter-grasps`) and update the PR #142 body with a section on this feature. Merging stays the user's call.

---

## Self-review (done while writing)

- **Spec coverage:**

  | Spec item | Task |
  |---|---|
  | Profiles, never-relaxed refusal | 2 |
  | Per-profile screening on one observation | 3 |
  | Nudge planner: target order, direction, motion, checks | 4–5 |
  | Result fields | 1, 6 |
  | BT ports | 7 |
  | Flow, end reasons | 8 |
  | Viewpoint measurement, live nudge, full runs | 9 |
  | Docs | 7, 8 |
  | Error handling: detection errors keep stopping the run | 7 (`fault`), 8 (guards) |
  | Error handling: a nudge motion failure stops the run | 8 (deviation 4, told to the user) |
  | Replay acceptance: 40/196 and a nudge plan for run 7 | 9 Step 1 |

- **Placeholders:** the `...` in Task 6 Step 1 and Task 8 Step 3 are explicit copy instructions pointing at named existing code, not open design.
- **Names checked across tasks:**
  - `plan_waypoints` (4 → 5).
  - `validate_screening_profiles` / `with_profile` (2 → 3).
  - `_plan_nudge_path` (6).
  - Port names (7 ↔ 8 XML ↔ test).
  - Result field names (1 ↔ 6 `_with_nudge` ↔ 7 C++).
