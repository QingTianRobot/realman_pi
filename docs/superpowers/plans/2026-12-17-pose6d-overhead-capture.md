# pose6d Overhead Capture Pose Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the pose the user set right above the pile (P) the first viewpoint and the pose the arm returns to, keep the old capture pose as the second viewpoint, and stop plugs in the drop bin from being grasp or nudge candidates.

**Architecture:** pose6d drops an instance before grasp screening when its object origin is outside the profile's `workspace_m` (new reason `OBJECT_OUTSIDE_WORKSPACE`); such instances are not "seen" and not nudged. `right_wrist.workspace_m` y max goes to the rail centre 0.08. The pick tree swaps the capture joints for P everywhere and gets a fourth viewpoint (`view_previous`) with the old capture joints.

**Tech Stack:** Python 3.10 (pose6d_perception, pytest), BehaviorTree XML (`config/behavior-trees/pose6d_pick.xml`), C++ end-to-end test (`realman_bt`, built on SJD), VitePress docs.

Spec: `docs/superpowers/specs/2026-12-17-pose6d-overhead-capture-design.md`.

## Global Constraints

- New capture pose P, exactly: `40.35,29.55,98.97,-4.26,50.20,-118.80`.
- Old capture pose, exactly: `25.99,28.98,105.06,5.48,38.98,-13.19` (becomes the second viewpoint `view_previous_pose`).
- Left/right joints unchanged: `40.99,28.98,105.06,5.48,38.98,-13.19` and `10.99,28.98,105.06,5.48,38.98,-13.19`.
- Viewpoint order in `FindTarget`: `view_default` (P, `plan_nudge="true"`), `view_previous`, `view_left`, `view_right`.
- New reason code, exactly: `OBJECT_OUTSIDE_WORKSPACE` (row `selection_status="unavailable"`, like `AVOIDED`).
- When every screened row has `OBJECT_OUTSIDE_WORKSPACE`, the result is `no_object` with `instance_count` 0.
- `right_wrist.workspace_m` becomes `[[-0.498187, -0.33, -0.21], [0.167103, 0.08, 0.359098]]` (only y max changes).
- Python tests: `PY=/private/tmp/claude-501/s/336537786258/scratchpad/venv/bin/python; PYTHONPATH=src/perception/pose6d_perception:src/perception/pose6d_grasp_tables $PY -m pytest -q -p no:anyio <files>` from the worktree root `/Users/miakho/Organizations/realman_pi-nudge`.
- Tree tests: `$PY -m pytest -q -p no:anyio src/behavior/realman_bt/test/test_pose6d_pick_tree.py`.
- C++ end-to-end test runs only on SJD (recipe in Task 3, Step 6). `ROS_DOMAIN_ID=99` is required.
- Every commit message ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Never push the SJD deploy branch; never touch SJD in Tasks 1–4.

---

### Task 1: pose6d skips objects outside the workspace box

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/pipeline.py` (`_screen_all` ~L193-271, `detect` ~L383-397, new helper after `avoided_by` ~L297)
- Modify: `src/perception/pose6d_perception/pose6d_perception/selection.py` (`batch_rejection_summary` ~L57)
- Modify: `src/perception/pose6d_perception/pose6d_perception/nudge.py` (`plan_nudge` ~L498)
- Test: `src/perception/pose6d_perception/test/test_pipeline.py`, `src/perception/pose6d_perception/test/test_nudge.py`, `src/perception/pose6d_perception/test/test_selection.py`

**Interfaces:**
- Produces: `pipeline.outside_workspace(base_object, workspace_m) -> str | None` (None when the origin of the 4x4 `base_object` is inside the box, bounds inclusive; else `"x=0.000, y=0.000, z=0.500"`). Rows of `_screen_all` for such instances: `selection_status="unavailable"`, `selection_reason="OBJECT_OUTSIDE_WORKSPACE"`, `grasp_block_reason="物体原点在工作区外（x=…, y=…, z=…）"`.

- [ ] **Step 1: Write the failing tests**

Append to `src/perception/pose6d_perception/test/test_pipeline.py` (after `test_the_avoid_radius_is_inclusive_and_configurable`):

```python
# 2026-12-17 SJD r: plugs already in the drop bin were screened like belt plugs. FakeVision's object origin is at
# base (0, 0, 0.5).
def test_outside_workspace_is_none_inside_and_inclusive_on_the_bounds():
    from pose6d_perception.pipeline import outside_workspace
    pose = np.eye(4)
    pose[:3, 3] = [0.0, 0.08, 0.5]
    assert outside_workspace(pose, [[-1, -1, -1], [1, 0.08, 1]]) is None
    pose[1, 3] = 0.081
    assert outside_workspace(pose, [[-1, -1, -1], [1, 0.08, 1]]) == "x=0.000, y=0.081, z=0.500"


def test_an_object_outside_the_workspace_is_skipped_and_is_no_object():
    boxed = settings()
    boxed.profile["workspace_m"] = [[-1, -1, -1], [1, 1, 0.4]]     # origin z 0.5 is above the box
    trace = {}
    outcome = detect(frame(), "plug", boxed, FakeVision(), ik(), trace=trace)
    assert outcome.reason == "no_object" and outcome.instance_count == 0
    [row] = trace["rows"]
    assert row["selection_status"] == "unavailable"
    assert row["selection_reason"] == "OBJECT_OUTSIDE_WORKSPACE"
    assert row["grasp_block_reason"] == "物体原点在工作区外（x=0.000, y=0.000, z=0.500）"
    assert "工作区外" in outcome.message
```

Append to `src/perception/pose6d_perception/test/test_selection.py`:

```python
def test_an_object_outside_the_workspace_is_explained():
    text = batch_rejection_summary([{"instance_id": "o:3", "selection_status": "unavailable",
                                     "selection_reason": "OBJECT_OUTSIDE_WORKSPACE",
                                     "grasp_block_reason": "物体原点在工作区外（x=-0.250, y=0.160, z=-0.230）"}])
    assert text == "实例 #3：跳过：物体原点在工作区外（x=-0.250, y=0.160, z=-0.230）"
```

(If `batch_rejection_summary` is not yet imported in `test_selection.py`, add `from pose6d_perception.selection import batch_rejection_summary` at the top. If the function joins summaries with a separator or adds a prefix, keep the assertion to `"跳过：物体原点在工作区外" in text` instead of equality — check the existing `AVOIDED` output format first by reading `selection.py` L28-100.)

Append to `src/perception/pose6d_perception/test/test_nudge.py` (after `test_plan_nudge_picks_the_pile_edge_object_and_pushes_it_outwards`):

```python
def test_plan_nudge_leaves_objects_outside_the_workspace_alone(monkeypatch):
    """2026-12-17: plugs in the drop bin (rows marked OBJECT_OUTSIDE_WORKSPACE) are neither pushed nor pile. With
    the row's end plugs r0 and r4 marked outside, the plan must take a new end plug, r1 or r3."""
    import pose6d_perception.nudge as nudge

    row = _row_of(5, 0.0, 0.0, step=0.05)
    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: _clouds(row))
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    rows = [{"instance_id": "r0", "selection_reason": "OBJECT_OUTSIDE_WORKSPACE"},
            {"instance_id": "r4", "selection_reason": "OBJECT_OUTSIDE_WORKSPACE"}]
    out = plan_nudge({}, rows, _settings(), FakePlanner(), [], 0.025, None)
    assert out is not None and out["instance_id"] in {"r1", "r3"}
```

Change the existing `test_prepare_pose_is_checked_against_the_profile_workspace` in `test_pipeline.py` so the object origin (0, 0, 0.5) stays inside the box and only the prepare pose leaves it:

```python
    cramped.profile["workspace_m"] = [[-.01, -.01, .49], [.01, .01, .51]]
```

- [ ] **Step 2: Run the tests to verify the new ones fail**

Run: `PYTHONPATH=src/perception/pose6d_perception:src/perception/pose6d_grasp_tables $PY -m pytest -q -p no:anyio src/perception/pose6d_perception/test/test_pipeline.py src/perception/pose6d_perception/test/test_nudge.py src/perception/pose6d_perception/test/test_selection.py`
Expected: FAIL — `ImportError: cannot import name 'outside_workspace'`, the `no_object` test, the summary test and the nudge test (picks r0 or r4).

- [ ] **Step 3: Implement**

In `pipeline.py`, add after `avoided_by`:

```python
def outside_workspace(base_object, workspace_m):
    """None when the object origin (base frame) lies inside workspace_m (bounds inclusive), else its coordinates as
    text. 2026-12-17 SJD r: plugs already in the drop bin were screened like belt plugs."""
    origin = np.asarray(base_object, dtype=np.float64)[:3, 3]
    bounds = np.asarray(workspace_m, dtype=np.float64)
    if np.all(origin >= bounds[0]) and np.all(origin <= bounds[1]):
        return None
    return ", ".join(f"{axis}={value:.3f}" for axis, value in zip("xyz", origin))
```

In `_screen_all`, replace the block that computes `avoided` (from `avoided = None` up to and including the `if avoided is not None:` branch's `row.update(...)`) with:

```python
        avoided = outside = None
        if item.get("status") == "ok" and item.get("pose_reliable") is True:
            base_object = np.asarray(obs["T_base_camera"], dtype=np.float64) @ np.asarray(
                item["pose_camera_object"], dtype=np.float64)
            outside = outside_workspace(base_object, settings.profile["workspace_m"])
            if outside is None and len(avoid_positions_m):
                avoided = avoided_by(base_object, avoid_positions_m, avoid_radius_m)
        if outside is not None:
            row.update(selection_status="unavailable", selection_reason="OBJECT_OUTSIDE_WORKSPACE",
                       grasp_block_reason=f"物体原点在工作区外（{outside}）")
        elif avoided is not None:
            row.update(selection_status="unavailable", selection_reason="AVOIDED",
                       grasp_block_reason=f"位于第 {avoided + 1} 个避开位置 {avoid_radius_m * 1000:.0f} mm 内（之前抓取失败）")
```

Keep the following `elif item.get("status") == "ok" and item.get("pose_reliable") is True:` branch exactly as it is.

In `detect`, right after `trace["eligible"] = eligible` and before `check_cancel()` / `on_stage("select")`, add:

```python
        if rows and all(row.get("selection_reason") == "OBJECT_OUTSIDE_WORKSPACE" for row in rows):
            # Only plugs outside the box (e.g. in the drop bin): the belt itself is empty.
            return DetectionOutcome("no_object", f"{len(rows)} 个物体都在工作区外（例如已在料箱里）",
                                    observation_id=oid, screening_profile=name)
```

In `selection.py` `batch_rejection_summary`, after the `AVOIDED` branch add:

```python
            elif reason_code == "OBJECT_OUTSIDE_WORKSPACE":
                reason = f"跳过：{item.get('grasp_block_reason') or '物体在工作区外'}"
```

In `nudge.py` `plan_nudge`, replace `clouds = instance_clouds_base(obs)` with:

```python
    outside = {str(row.get("instance_id")) for row in rows
               if row.get("selection_reason") == "OBJECT_OUTSIDE_WORKSPACE"}
    # Plugs outside the workspace box (the drop bin) are neither pushed nor part of the pile.
    clouds = {iid: cloud for iid, cloud in instance_clouds_base(obs).items() if str(iid) not in outside}
```

- [ ] **Step 4: Run the pose6d suite**

Run: `PYTHONPATH=src/perception/pose6d_perception:src/perception/pose6d_grasp_tables $PY -m pytest -q -p no:anyio src/perception/pose6d_perception/test`
Expected: all pass (1 skipped as before).

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): skip objects whose origin is outside the workspace box

Plugs already in the drop bin were segmented and screened like belt plugs.
An instance whose object origin is outside the profile's workspace_m is now
skipped before grasp screening (OBJECT_OUTSIDE_WORKSPACE), is not nudged or
counted as pile, and when nothing else is there the result is no_object.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: right_wrist workspace ends at the rail

**Files:**
- Modify: `config/ros/pose6d_perception.yaml:31` (`profiles.right_wrist.workspace_m`)
- Test: `src/perception/pose6d_perception/test/test_config.py`

**Interfaces:**
- Consumes: Task 1's filter reads `settings.profile["workspace_m"]`.

- [ ] **Step 1: Write the failing test**

Append to `test_config.py`:

```python
def test_the_right_wrist_workspace_ends_at_the_rail():
    """2026-12-17 SJD r: belt at y < 0.07, rail 0.07-0.09, drop bin beyond; y max at the rail centre keeps bin plugs
    out (with the object-origin check)."""
    settings = read_yaml(REPO_CONFIG / "ros/pose6d_perception.yaml")
    assert settings["profiles"]["right_wrist"]["workspace_m"] == [[-0.498187, -0.33, -0.21],
                                                                   [0.167103, 0.08, 0.359098]]
```

- [ ] **Step 2: Run it to verify it fails**

Run: `... -m pytest -q -p no:anyio src/perception/pose6d_perception/test/test_config.py -k rail`
Expected: FAIL (0.213348 != 0.08).

- [ ] **Step 3: Change the config**

In `config/ros/pose6d_perception.yaml`, `profiles.right_wrist`, replace the `workspace_m` line with:

```yaml
    # y max at the rail centre (2026-12-17 depth profile: belt y < 0.07, rail 0.07-0.09, drop bin beyond): object
    # origins outside this box are skipped (OBJECT_OUTSIDE_WORKSPACE), so plugs already in the bin are never picked.
    workspace_m: [[-0.498187, -0.33, -0.21], [0.167103, 0.08, 0.359098]]
```

- [ ] **Step 4: Run the config tests and the pose6d suite**

Run: `... -m pytest -q -p no:anyio src/perception/pose6d_perception/test`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add config/ros/pose6d_perception.yaml src/perception/pose6d_perception/test/test_config.py
git commit -m "feat(pose6d): end the right-arm workspace at the rail, before the drop bin

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: pick tree — capture pose P and a fourth viewpoint

**Files:**
- Modify: `config/behavior-trees/pose6d_pick.xml` (header comment L2-52, `capture_back` ~L138-141, `capture_after_drop` ~L148-151, `FindTarget` L168-275, `nudge_from_capture` ~L294-297)
- Test: `src/behavior/realman_bt/test/test_pose6d_pick_tree.py`, `src/behavior/realman_bt/test/test_pose6d_pick_end.cpp`

**Interfaces:**
- Produces: MoveJ `view_previous_pose`, leaf `detect_previous`, blackboard key `seen_previous`.

- [ ] **Step 1: Write the failing tree tests**

In `test_pose6d_pick_tree.py`:

Change the constant to `CAPTURE = "40.35,29.55,98.97,-4.26,50.20,-118.80"` and add below it:

```python
PREVIOUS = "25.99,28.98,105.06,5.48,38.98,-13.19"
```

Replace `test_three_viewpoints_each_with_its_own_seen_flag_and_the_fault_flag`'s first assertion line with:

```python
    assert [d.attrib["objects_seen"] for d in detects] == ["{seen_default}", "{seen_previous}", "{seen_left}",
                                                           "{seen_right}"]
```

(rename the test to `test_four_viewpoints_each_with_its_own_seen_flag_and_the_fault_flag`; keep its other assertions.)

Add:

```python
def test_viewpoints_start_overhead_then_the_previous_capture_pose_then_left_and_right():
    """2026-12-17: P (set by hand right above the pile) is the first look; the old capture pose is the second."""
    views = _trees()["FindTarget"].find(".//Fallback[@name='viewpoints']")
    moves = [(seq.attrib["name"], seq.find("MoveJ").attrib["name"], seq.find("MoveJ").attrib["joint_degrees"],
              seq.find("DetectPose6dTarget").attrib["name"]) for seq in views]
    assert moves == [
        ("view_default", "view_default_pose", CAPTURE, "detect_default"),
        ("view_previous", "view_previous_pose", PREVIOUS, "detect_previous"),
        ("view_left", "view_left_pose", "40.99,28.98,105.06,5.48,38.98,-13.19", "detect_left"),
        ("view_right", "view_right_pose", "10.99,28.98,105.06,5.48,38.98,-13.19", "detect_right"),
    ]
    plans = [d.attrib["name"] for d in _detects(_trees()["FindTarget"]) if d.attrib.get("plan_nudge") == "true"]
    assert plans == ["detect_default"]


def test_every_return_to_the_capture_pose_goes_to_p():
    moves = {m.attrib["name"]: m.attrib.get("joint_degrees") for m in ET.parse(TREE).getroot().iter("MoveJ")}
    for name in ("capture_back", "capture_after_drop", "capture_after_search", "nudge_from_capture",
                 "view_default_pose"):
        assert moves[name] == CAPTURE, name
```

In `test_belt_empty_only_without_a_fault_and_with_nothing_seen`, add after the existing `seen_*` assertion:

```python
    assert {"key": "seen_previous", "expected": "false"} in checks and {"key": "seen_left", "expected": "false"} in checks
```

and add a check that every round resets all four flags — append to the same test:

```python
    resets = [s.attrib["key"] for s in _trees()["FindTarget"].find(".//Sequence[@name='look_round']")
              if s.tag == "SetBool"]
    assert resets == ["seen_default", "seen_previous", "seen_left", "seen_right"]
```

In the speed test, add `"view_previous_pose"` to the `fast` set.

- [ ] **Step 2: Run them to verify they fail**

Run: `$PY -m pytest -q -p no:anyio src/behavior/realman_bt/test/test_pose6d_pick_tree.py`
Expected: FAIL in the new/changed tests (old capture joints, no `view_previous`).

- [ ] **Step 3: Change the tree**

In `config/behavior-trees/pose6d_pick.xml`:

1. Replace `joint_degrees="25.99,28.98,105.06,5.48,38.98,-13.19"` with `joint_degrees="40.35,29.55,98.97,-4.26,50.20,-118.80"` on exactly these five MoveJ: `capture_back`, `capture_after_drop`, `view_default_pose`, `capture_after_search`, `nudge_from_capture`.
2. In `look_round`, after `<SetBool key="seen_default" value="true"/>` add `<SetBool key="seen_previous" value="true"/>`.
3. In `Fallback name="viewpoints"`, insert between the `view_default` and `view_left` Sequences:

```xml
            <!-- 2026-12-17: the capture pose before P; second look when P finds nothing graspable. -->
            <Sequence name="view_previous">
              <CheckBool key="policy_fault" expected="false"/>
              <MoveJ name="view_previous_pose" arm_id="r" dry_run="{dry_run}"
                     joint_degrees="25.99,28.98,105.06,5.48,38.98,-13.19"
                     velocity_percent="40" blend_radius_percent="0" timeout_sec="120"/>
              <DetectPose6dTarget name="detect_previous" arm_id="r" dry_run="{dry_run}" timeout_sec="90"
                                  screening_profiles="strict,relaxed" require_drop_pose="true"
                                  objects_seen="{seen_previous}" fault="{policy_fault}"
                                  avoid_positions="{failed_positions}" object_position="{object_position}"
                                  transit_joint_degrees="{transit_joint_degrees}"
                                  prepare_joint_degrees="{prepare_joint_degrees}"
                                  prepare_pose="{prepare_pose}" grasp_pose="{grasp_pose}"
                                  required_opening_m="{required_opening_m}"
                                  grasp_width_m="{grasp_width_m}"
                                  drop_joint_degrees="{drop_joint_degrees}"/>
            </Sequence>
```

4. In `belt_is_empty`, after `<CheckBool key="seen_default" expected="false"/>` add `<CheckBool key="seen_previous" expected="false"/>`.
5. Update the comments that describe the search: header L2-4 ("at most 3 rounds of up to 4 viewpoints each … then tries P (overhead), the previous capture pose, left and right viewpoints"), L13 ("tries 4 viewpoints"), the FindTarget comment ~L169 (same wording), and add one header line: `Capture pose P 40.35,29.55,98.97,-4.26,50.20,-118.80 (set by hand right above the pile, 2026-12-17); the old capture pose 25.99,28.98,105.06,5.48,38.98,-13.19 is the second viewpoint.`

- [ ] **Step 4: Run the tree tests**

Run: `$PY -m pytest -q -p no:anyio src/behavior/realman_bt/test/test_pose6d_pick_tree.py`
Expected: all pass.

- [ ] **Step 5: Update the C++ end-to-end test**

In `src/behavior/realman_bt/test/test_pose6d_pick_end.cpp` (3 rounds x 4 viewpoints now):
- L201 comment: `(12 detections)`; L208, L219, L261: `w.detections.size() == 12`.
- `testFailedNudgeStopsWhereTheArmIs` L236: `== 4);              // round 1 only`.
- `testFailedViewpointMoveIsNotAnEmptyBelt` L270: `w.failing_motions = {"view_previous_pose", "view_left_pose", "view_right_pose"};` (L275 stays `== 3`, detect_default once per round).
- No other count changes: scenarios that find a target at `detect_default` are unaffected. Grep the file for `detections` and check each remaining assertion against 4 viewpoints per round.

- [ ] **Step 6: Build and run the C++ test on SJD (scratch copy, live system untouched)**

```bash
cd /Users/miakho/Organizations/realman_pi-nudge
tar czf /private/tmp/claude-501/s/336537786258/scratchpad/btws.tgz src/behavior/realman_bt src/driver/realman_msgs config/behavior-trees third_party/behavior_tree_cpp
scp -q /private/tmp/claude-501/s/336537786258/scratchpad/btws.tgz SJDrealman:~/scratch/btws-overhead.tgz
ssh SJDrealman 'C=realman_pi-realman_bringup_remote-1; docker cp ~/scratch/btws-overhead.tgz $C:/tmp/ && docker exec $C bash -c "rm -rf /tmp/btws && mkdir -p /tmp/btws && cd /tmp/btws && tar xzf /tmp/btws-overhead.tgz 2>/dev/null; source /opt/ros/humble/setup.bash && source /opt/rm65_ws/install/setup.bash && colcon build --base-paths src third_party --packages-select realman_bt --cmake-args -DCMAKE_BUILD_TYPE=Debug -DBUILD_TESTING=ON --cmake-target test_pose6d_pick_end > /tmp/btws/build.log 2>&1; echo BUILD=\$?; export ROS_DOMAIN_ID=99; timeout 300 ./build/realman_bt/test_pose6d_pick_end; echo TEST=\$?"'
```

Expected: `BUILD=0`, `test_pose6d_pick_end: 11 scenarios passed`, `TEST=0`. Do not run any other SJD command.

- [ ] **Step 7: Commit**

```bash
git add config/behavior-trees/pose6d_pick.xml src/behavior/realman_bt/test/test_pose6d_pick_tree.py src/behavior/realman_bt/test/test_pose6d_pick_end.cpp
git commit -m "feat(bt): pose6d pick looks from overhead first, old capture pose second

P (40.35,29.55,98.97,-4.26,50.20,-118.80, set by hand right above the pile)
is the first viewpoint and the pose every return goes to; from the old
capture pose the pile sat at the bottom edge behind the gripper fingers.
The old pose is the second viewpoint (view_previous), before left/right.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: docs

**Files:**
- Modify: `website/docs/development/pose6d-perception.md` (step-table row 1 ~L290; viewpoint list ~L420-430; the paragraph listing rejection reasons / `AVOIDED`; the profiles/workspace description)

- [ ] **Step 1: Update the page**

- Step-table row 1: capture pose `40.35,29.55,98.97,-4.26,50.20,-118.80`, "2026-12-17 手动放在料堆正上方，相机几乎竖直向下（偏 3.5°），料堆在画面中间、不被夹爪手指挡住；之前的采集位 `25.99,…` 料堆在画面底边、部分在两根手指后面".
- Viewpoint list (~L424-427): four entries — a. 正上方 P（plan_nudge=true） b. 之前的采集位 `25.99,28.98,105.06,5.48,38.98,-13.19` c. 左 `40.99,…` d. 右 `10.99,…`; each round now up to 4 looks; `belt_empty` needs all four `seen_*` false. Add the evidence: runs 60–113 the old capture pose found a target 34/77 looks.
- Next to where `AVOIDED` is described (grep `之前抓取失败`): new reason `OBJECT_OUTSIDE_WORKSPACE`: 物体原点在 `workspace_m` 外的实例在抓取筛选前跳过，不参与推拨、不算"看到物体"；全部在外时结果为 `no_object`（belt_empty 照常成立）。Why: 2026-12-17 已放进料箱的插头被当作带面插头筛选。
- Where `workspace_m` is described: right_wrist y 上限 0.213348 → 0.08（导轨中线；深度剖面：带面 y < 0.07、导轨 0.07–0.09、料箱从 0.09 起，箱底 z −0.22 至 −0.24）.

- [ ] **Step 2: Check the site builds the page**

Run: `cd website && npm run build 2>&1 | tail -5`
Expected: build completes without errors. (If `node_modules` is missing, run `npm ci` first.)

- [ ] **Step 3: Commit**

```bash
git add website/docs/development/pose6d-perception.md
git commit -m "docs(pose6d): overhead capture pose, four viewpoints, objects outside the workspace

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5 (controller, not a subagent): offline check against real bundles

Read-only on SJD. No arm motion.

- [ ] **Step 1: Count which recorded instances the new box would drop**

```bash
cat > /private/tmp/claude-501/s/336537786258/scratchpad/ws_check.py <<'EOF'
import json, glob, numpy as np
lo = np.array([-0.498187, -0.33, -0.21]); hi = np.array([0.167103, 0.08, 0.359098])
lost, dropped, total = [], 0, 0
for report in sorted(glob.glob("/opt/rm65_ws/logs/pose6d/*/report.json")):
    r = json.load(open(report))
    if r.get("arm_id") != "r" or not r.get("T_base_camera"):
        continue
    T = np.array(r["T_base_camera"])
    for i in r.get("instances", []):
        if not i.get("pose_camera_object"):
            continue
        total += 1
        origin = (T @ np.array(i["pose_camera_object"]))[:3, 3]
        if np.all(origin >= lo) and np.all(origin <= hi):
            continue
        dropped += 1
        if i.get("selected"):
            lost.append((report.split("/")[-2], i["instance_id"], origin.round(3).tolist()))
print("instances", total, "outside new box", dropped)
print("previously selected but now outside:", lost)
EOF
scp -q /private/tmp/claude-501/s/336537786258/scratchpad/ws_check.py SJDrealman:~/scratch/
ssh SJDrealman 'docker cp ~/scratch/ws_check.py realman_pi-realman_bringup_remote-1:/tmp/ && docker exec realman_pi-realman_bringup_remote-1 python3 /tmp/ws_check.py'
```

Expected: some instances outside (bin plugs); `previously selected but now outside: []`. If the list is not empty, stop and report the bundles to the user before deploying.

---

### Task 6 (controller, after merge, each step only with the user's go-ahead): deploy to SJD and pick

Follows the deploy rules in memory (check branch, backups, other sessions; no runnable rollback blocks in chat).

- [ ] Check no BT executor and no build is running on SJD.
- [ ] Back up `config/ros/pose6d_perception.yaml` and `config/behavior-trees/pose6d_pick.xml` to `~/deploy-backups/overhead-capture-20261217/`; tag host commit `pre-deploy-overhead-capture-20261217` and image `rm65-humble-rviz:pre-overhead-capture-20261217`.
- [ ] `git apply --index` the merged diff (without `docs/superpowers` and `website`, and without `config/ros/pose6d_perception.yaml`) on `deploy/sjd-main-20261216`; commit on the host.
- [ ] Hand-edit the host's uncommitted `pose6d_perception.yaml`: `right_wrist.workspace_m` y max 0.213348 → 0.08; grep it.
- [ ] `./rm65 build` (pinned base), tag the new image `rm65-humble-rviz:overhead-capture-20261217`, recreate only `realman_bringup_remote` and `pose6d_perception`, copy `~/scratch/pick_series_1216.sh` back into bringup `/tmp`, write `ROLLBACK.txt`.
- [ ] Dry run (`dry_run:=true`), expect SUCCESS.
- [ ] Live picks with the user's go-ahead: report per run which viewpoint found the target, time per pick, back-offs, peak currents; compare first-look hits at P against 34/77.
