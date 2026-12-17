# pose6d pick: overhead capture pose, bin out of the workspace (design)

Date: 2026-12-17. Arm: SJD `r`. Tree: `config/behavior-trees/pose6d_pick.xml`. Config:
`config/ros/pose6d_perception.yaml` (`profiles.right_wrist`).

## Goal

Find a grasp on the first look more often. Today the first viewpoint (the old capture pose) found a target in 34
of 77 looks (runs 60–113); the rest went on to the left/right viewpoints (about 5 s each) or a nudge. From the
old capture pose the pile sits at the bottom edge of the image, partly behind the two gripper fingers.

Also stop plugs that are already in the drop bin from being grasp candidates.

## Evidence (2026-12-17)

- The user put r by hand in a pose right above the pile: joints `40.35, 29.55, 98.97, -4.26, 50.20, -118.80`
  (read from `/r/joint_states`). One detection from there (camera only, no motion; bundle
  `20261217T063904_775Z-0f059de7`): camera at r base (-0.325, -0.161, 0.167), 3.5° off straight down, the pile in
  the middle of the image and clear of the fingers, 12 instances, a grasp found in 4.9 s, the path from this pose
  to the grasp passed the arm-clearance check (34 mm).
- Old capture pose `25.99, 28.98, 105.06, 5.48, 38.98, -13.19`: camera at (-0.188, -0.078, 0.135).
- Plugs already in the blue bin are segmented and screened like belt plugs. Bundle `20261217T063029_089Z-062968b6`
  instances 1, 4, 5 and bundle `...063904...` instance 9 lie at y 0.15–0.22, z -0.22 to -0.23 (r base) and were
  rejected only by later checks (path collision, covered), not as out of reach.
- Height profile across y at x -0.40 to -0.15 (depth of `...063029...`): belt at z about -0.195 for y < 0.07,
  rail at z about -0.16 for y 0.07–0.09, bin floor at z -0.22 to -0.24 from y 0.09. Belt plug tops are at z -0.165
  to -0.18.
- `workspace_m` today only bounds the prepare TCP and gripper body (`assess_prepare_pose`), the nudge path and the
  nudge landing raster; object origins are not checked against it.

## Changes

### 1. New capture pose P

`P = 40.35,29.55,98.97,-4.26,50.20,-118.80`. In `pose6d_pick.xml` every use of the old capture pose becomes P:
`view_default_pose`, `capture_back`, `capture_after_drop`, `capture_after_search`, `nudge_from_capture`.

### 2. Viewpoint order: P, old capture pose, left, right

The `viewpoints` Fallback in `FindTarget` gets four entries, tried in this order:

| Entry | MoveJ name | Joints | Detection leaf | Notes |
|---|---|---|---|---|
| view_default | `view_default_pose` | P | `detect_default` | keeps `plan_nudge="true"` and the nudge ports |
| view_previous | `view_previous_pose` | `25.99,28.98,105.06,5.48,38.98,-13.19` | `detect_previous` | same ports as `detect_left` |
| view_left | `view_left_pose` | `40.99,28.98,105.06,5.48,38.98,-13.19` | `detect_left` | unchanged |
| view_right | `view_right_pose` | `10.99,28.98,105.06,5.48,38.98,-13.19` | `detect_right` | unchanged |

`detect_previous` writes `objects_seen="{seen_previous}"`. The "every viewpoint saw no object" check that sets
`belt_empty` covers all four `seen_*` keys, and `seen_previous` is set to true at the start of each round like
the others. `view_previous_pose` is unguarded like the left/right moves (a failed move only skips that viewpoint).

Cost: one more viewpoint (~5 s) only in rounds where P finds nothing graspable; worst case per round 4 looks
instead of 3.

### 3. Object origin must be inside the workspace box

pose6d drops an instance before grasp screening when its object origin (translation of `t_base_object`, r base)
is outside `profiles.<profile>.workspace_m`: selection status `unavailable`, selection reason
`OBJECT_OUTSIDE_WORKSPACE` (like `AVOIDED`), shown in the bundle and on `/pose6d.html` like the other reasons. Such instances do
not count toward `candidate_count` and do not count as objects seen: when every instance is outside the box the
result is `no_object`, so a cleared belt next to a full bin still ends as `belt_empty`, not
`no_graspable_object`. They are also left out of nudge planning (not pushed, not treated as pile).

Review follow-up (2026-12-17): (1) instances without a reliable pose (pose failed or `within_group` below the
threshold) have no trustworthy origin, so they are judged by the per-axis median of their base-frame depth cloud
instead (`grasp_block_reason` "物体点云中位点在工作区外（…）", pose fields kept; no usable cloud -> not judged).
The recorded data had 28 such bin plugs and 6 detections where they would have blocked `belt_empty`. The clouds
are built only when such a row exists. (2) Outside instances are left out of `instance_count` in every outcome
after screening (`ok`, `no_candidate`, `ik_unavailable`), not only in the all-outside `no_object` case
(`instance_count` 0 there); `vision_failed` and `tool_mismatch` happen before screening and keep the usable count.

### 4. `right_wrist.workspace_m` y upper bound 0.213348 -> 0.08

The rail centre. With change 3 this keeps bin plugs (y >= 0.12, origin below z -0.21 as well) out. It also
bounds the prepare TCP/gripper body check and the nudge landing raster (minus `nudge.margin_m` 0.02, so pushes
stop at y 0.06, before the rail). Applies to the repo config and the SJD host's uncommitted yaml.

## Unchanged

Drop pose, speeds, current limits, the left/right joints, screening thresholds. The detection's return-path
check still ends at the capture-time joints, which are now P after a normal cycle.

## Error handling

- A failed MoveJ to P as the first viewpoint only skips that viewpoint (as today for view_default).
- A failed `capture_back` / `capture_after_drop` / `capture_after_search` to P is a motion fault, as today.
- Config: `workspace_m` validation is unchanged (min < max per axis).

## Tests

- `test_pose6d_pick_tree.py`: `CAPTURE` becomes P; the viewpoint order is
  `view_default_pose, view_previous_pose, view_left_pose, view_right_pose` with the joints above;
  `detect_default` alone has `plan_nudge="true"`; the belt_empty check reads all four `seen_*` keys.
- `test_pose6d_pick_end.cpp`: scenarios that count detections per round or fail viewpoint moves account for the
  fourth viewpoint (`detect_previous`, `view_previous_pose`).
- pose6d Python: an instance whose origin is outside the box gets `OBJECT_OUTSIDE_WORKSPACE` and no screening;
  one inside is screened as before; only outside instances -> `no_object`; outside instances are not nudge
  targets; config test for the new `right_wrist` y bound.

## Verification

1. Offline replay of the newest bundles on SJD (the replay recipe from the nudge work) with the new workspace and
   filter: bin instances get `OBJECT_OUTSIDE_WORKSPACE`; report any belt grasp chosen before that is now lost.
2. Deploy (XML + yaml + pose6d code: image rebuild, recreate bringup and pose6d_perception), dry run.
3. Live picks with the user's go-ahead: count first-look hits at P against the old 34/77, and time per pick.

## Docs

`website/docs/development/pose6d-perception.md`: capture pose row, the viewpoint list (four entries), the new
rejection reason, the workspace bound and why.
