# pose6d pick: automatic fallback when there is no grasp — design

Date: 2026-12-11. Status: approved in conversation (three sections, approach A).
Branch `feat/pose6d-clutter-grasps` (PR #142), on top of the pick tree `config/behavior-trees/pose6d_pick.xml`.

## Problem

The pick runs in a factory with nobody to rearrange the scene. Today a detection that returns
`no_candidate` ends `pose6d_pick.xml` at once (it sets `policy_fault`), and a grasp that slips leaves the
object wherever it fell. Run 7 on SJD (2026-12-11, arm r, `eu_plug_1124`): the only free-standing plug had
slipped out in run 6 and fallen on its side, YOLO no longer found it, and all 14 plugs in the pile failed
screening. The tree stopped; the only way on was a person putting the plug back up. That defeats the point
of automation: when there is no grasp the system must change its own strategy first.

Replay of 25 recorded r scenes (196 reliably posed plugs, `scene_relax.py` over the enabled table):

| Screening | Plugs with a grasp | Run 7 scene |
|---|---|---|
| Current (strict) | 19 | 0 |
| `maximum_down_angle_deg` 40 → 55 | 19 | 0 |
| Finger-path obstacle `minimum_cluster_pixels` 3 → 15 | 40 | 1 |
| Both | 40 | 1 |

What blocks piles is the finger-sweep check rejecting a grasp when a neighbour's edge puts a handful of
pixels (6–8 in run 7) in the fingers' path, not the tilt limit.

## Decisions

| Topic | Decision |
|---|---|
| Allowed recovery actions | Other viewpoints, relaxed screening, nudging the pile with the closed gripper. Not the belt (not controllable here). |
| Where the strategy lives | A: an escalation chain in the behavior tree; perception gains screening profiles and nudge planning |
| Relaxed profile | Only `grasp_collision.minimum_cluster_pixels` 3 → 15; tilt stays 40° (no gain in replay) |
| Never relaxed | Fingertip–belt clearance 10 mm, arm clearance / workspace / IK, covered-object rejection, minimum width 12 mm |
| Viewpoints | Default capture pose plus 2 fixed alternates (left and right of the pile, ~20–25° tilt, similar distance), joint angles in the tree, chosen live on SJD |
| Nudge planner | pose6d_perception plans it from the same observation and returns it with a `no_candidate` result |
| End when all fail | Report and stop: `belt_empty` (nothing detected from any viewpoint, tree SUCCESS) or `no_graspable_object` (objects seen, none graspable after the nudges, tree FAILURE); back at the capture pose either way |

## Flow (one pick cycle)

1. **Look.** Capture at the current viewpoint and screen with the strict profile. With no candidate, screen
   the same observation again with the relaxed profile (no new capture).
2. **Other viewpoints.** Still none: move to alternate viewpoint 1, then 2, and repeat step 1 at each.
3. **Nudge.** Still none, but plugs were detected: run the nudge returned by the last detection, go back to
   the default viewpoint and start again at step 1. At most 2 nudges per cycle.
4. **Stop and report** as in the decisions table. `belt_empty` needs `detected_count` 0 at all three
   viewpoints in the same pass.

A grasp that fails after the close (slip, empty close) keeps today's handling: open, back off, remember the
object's position (`RememberAvoidPosition`), and the next detection skips it for grasping. A failed object that is
still there (detected within 25 mm of an avoid position) is the preferred nudge target, since its pose is
likely bad. One cycle runs at most 10 detections.

## Components

### realman_msgs

`DetectGraspTarget.action`:

- Goal: `string[] screening_profiles`, tried in order on one observation (empty = the configured default
  order, which is `[strict, relaxed]`). The result names the profile that produced the candidate.
- Result: `string screening_profile`, and the nudge plan filled only for `no_candidate` with at least one
  detected object: `bool nudge_available`, `string nudge_reason` (`failed_object`, `covered_object`,
  `densest_cluster`), `float64[3] nudge_target_m`, `float64[3] nudge_direction`, and the checked motion as
  poses and joints: transit, start (above), start (down), end, lift — `*_position_m`, `*_quaternion_wxyz`,
  `*_joint_degrees`, as the grasp path already is. `int32 detected_count` (all instances, reliable or not)
  lets the tree tell `belt_empty` from `no_graspable_object`.

### pose6d_perception

- Config `screening_profiles:` in `pose6d_perception.yaml`, each a partial override of the screening keys
  (`grasp_collision`, `grasp_selection`); `strict` is empty, `relaxed` sets `minimum_cluster_pixels: 15`.
  Keys listed under "never relaxed" are refused in a profile at config load.
- Screening runs per profile over the same observation and stops at the first profile with a candidate.
- Nudge planner (new module), from the observation, the fitted belt plane, all instances and the goal's
  `avoid_positions_m`:
  - Target order: a detected object within 25 mm of an avoid position (a grasp failed on it), then a covered
    object, then the centre of the densest cluster (most neighbours within 40 mm).
  - Direction: from the target toward the emptiest free belt area inside the workspace (no instances),
    and not the direction of the previous nudge (the goal passes the previous direction).
  - Motion: gripper fully closed, jaw broad side facing the push; start 30 mm behind the target, 15 cm up;
    straight down until the fingertips are 15 mm above the belt plane (plugs are 12–23 mm tall); straight
    push 60 mm through the target; straight up. Every pose is IK-solved and the whole path goes through the
    existing `motion_plan` arm-clearance check and the workspace box with a 20 mm margin from belt edges
    and walls. If a target fails, the next one is tried; none left → `nudge_available` false.

### realman_bt

- `DetectPose6dTarget`: input `screening_profiles` (comma list), `previous_nudge_direction`; outputs
  `screening_profile`, `detected_count`, the nudge plan (poses as the existing grasp pose strings).
- `NudgePile` (new action leaf): closes the gripper, MoveJ transit, MoveL down at 5 %, MoveL push at 5 %,
  MoveL up; any motion failure lifts back up before returning FAILURE. dry_run like the other motion nodes.
- Counters on the blackboard with the existing `SetBool` / `CheckBool` style nodes, or a small counter node
  if those are not enough (decided in the plan).

### pose6d_pick.xml

The tree becomes the flow above: viewpoint loop (default, alt 1, alt 2) around detect; nudge branch with a
limit of 2; the existing grasp, hold check, set-down and back-off; terminal reasons `belt_empty` /
`no_graspable_object` written to the runtime snapshot. The alternate viewpoint joint angles are measured on
SJD (move there, capture, check the whole belt is in view and the arm clears everything) before they go
into the tree; that step moves the arm and needs the user's go-ahead.

### Docs

`website/docs/development/pose6d-perception.md` (profiles, nudge fields, flow),
`website/docs/development/pose6d-grasp-tables.md` (profile note on screening), node docs for
`DetectPose6dTarget` and `NudgePile`, `.agents/skills/developing-realman-behavior-trees` node list.

## Error handling

- Any motion failure inside the nudge or a viewpoint move: lift, return to the default capture pose, count
  it as a used nudge; a second motion failure in one cycle stops with `no_graspable_object` and the motion
  error in the snapshot.
- Detection errors that are not `no_candidate` (camera, pose server, calibration) keep today's behaviour:
  `policy_fault`, stop at once. They need a person and must not be retried blindly.
- The 10-detection limit per cycle ends with `no_graspable_object`.

## Testing

- Perception: profile loading (refusal of never-relaxed keys), per-profile screening order on a recorded
  bundle, nudge target order, direction choice and workspace/clearance refusal (pytest, offline replay).
- Replay acceptance: the 25 recorded r scenes give 40 plugs with a grasp under `[strict, relaxed]`, and run
  7's bundle yields a nudge plan.
- BT: gtest for `NudgePile` (goal sequence, failure lifts back up, dry run) and the new detect ports; a
  dry-run of the whole tree with a mocked detection that returns no_candidate → nudge → candidate.
- Live on SJD, each step with the user's go-ahead: alternate viewpoints captured; one nudge on a small
  cluster at reduced stroke, watching the effect before the full stroke; then full cycles on the pile.

## Out of scope

- YOLO missing side-lying plugs (needs training data; separate work).
- Per-width close window for 40 mm body grasps (`GripperCloseCheck` is tuned for the 14 mm neck).
- Where picked plugs go in production (the tree still sets the plug back down as in today's test flow).
- Belt motion.
