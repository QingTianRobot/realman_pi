# pose6d pick: faster motion (design)

Date: 2026-12-17. Arm: SJD `r`. Tree: `config/behavior-trees/pose6d_pick.xml`.

## Goal

Cut a normal pick (target found in the default view) from about 25 s to about 18 s. Motion takes 17–20 s of it
(runs 95, 99, 102); detection is now 1–4 s. Nothing near the object gets faster: the last 30 mm before the
object stays at 10 %.

## Where the time goes today (run 99, 24.8 s)

| Segment | Today |
|---|---|
| transit + prepare (MoveJ 25 %) | 3.2 s |
| descend_fast 20 % + descend 10 % | 3.0 s |
| lift_clear 10 % + lift 20 % | 3.0 s |
| transit_back → capture_back → drop_pose (MoveJ 25 %) | 5.7 s |
| capture_after_drop (MoveJ 25 %) | 2.4 s |

## Changes

### 1. Straight to the drop pose (no capture_back)

- After `transit_back` the arm goes straight to the drop pose; `capture_back` is removed from the pick path. A
  backed-off attempt (nothing held) still returns transit_back → capture_back, as today.
- The drop joints move from the tree into `config/ros/pose6d_perception.yaml`:
  `profiles.<profile>.drop_joint_degrees` (six values, optional). `right_wrist` gets the pose taught on
  2026-12-17: `-58.58, 27.72, 102.91, -4.16, 49.57, -11.98`. Validation: absent, or six finite numbers within the
  joint limits.
- pose6d checks the return path at detection time: `MotionPlanner.plan` checks
  `[start, transit] + approach chain + [transit, drop, start]` instead of `[start, transit] + approach chain` when
  the profile has drop joints. `start` is the capture-time joints. A grasp whose return path is not clear is
  rejected with `ARM_PATH_COLLISION`, the same as an approach that is not clear. Without drop
  joints the check is unchanged.
- `DetectGraspTarget.action` result gains `float64[] drop_joint_degrees`: the profile's drop joints, empty when
  the profile has none. `DetectPose6dTarget` gains output port `drop_joint_degrees` (MoveJ format; empty string
  when the result is empty).
- Tree: the `SetBlackboard drop_joint_degrees` literal goes; `drop_pose` reads `{drop_joint_degrees}` written by
  the detection leaf. `capture_back` runs only when nothing is held (structure below).

### Tree structure

Two sibling Fallbacks after `transit_back`, each skipping itself by a CheckBool. A single Fallback with the drop
and `capture_back` as alternatives was rejected: a failed drop move would fall through into `capture_back`
instead of ending the run as a motion fault.

```
transit_back                                     (MoveJ 40 %)
Fallback capture_if_not_held
  CheckBool held        key pose6d_pick_ok expected true    → SUCCESS (skip) when held
  MoveJ capture_back                                         (runs only when nothing is held)
Fallback drop_if_held
  CheckBool nothing_held key pose6d_pick_ok expected false   → SUCCESS (skip) when nothing is held
  Sequence drop
    MoveJ drop_pose            {drop_joint_degrees}  (40 %)
    GripperOpenTo drop_release
    MoveJ capture_after_drop   capture joints        (40 %)
```

A failure of `capture_back`, `drop_pose`, `drop_release` or `capture_after_drop` fails its Fallback (the
CheckBool already failed), fails `pick_motion`, and ends in `motion_fault` — as today.

### 2. Speeds

| Move | Today | New |
|---|---|---|
| transit, prepare, transit_back, capture_back, drop_pose, capture_after_drop, capture_after_search | MoveJ 25 % | MoveJ 40 % |
| view_default_pose, view_left_pose, view_right_pose | MoveJ 25 % | MoveJ 40 % |
| descend_fast, lift | MoveL 20 % | MoveL 30 % |
| lift_clear (holding the object, first 30 mm up) | MoveL 10 % | MoveL 20 % |
| descend (last 30 mm to the object) | MoveL 10 % | unchanged |
| back_off_up | MoveL 5 % | unchanged |
| nudge moves | as today | unchanged |

### 3. Current limits

The guard limits (`current_limits_ma` 2500,6000,7000,2500,3000,2500; belt 1500,4000,4500,1500,2000,1500) were
set at 1.5–1.8x the peaks of 25 % moves. Faster moves raise the peaks; the limits are not changed in the first
deploy. The first live series is the measurement:

- every live motion already logs its per-joint peaks;
- after the series, per move and joint, compare the new peak to its limit. Where a normal (no contact) peak
  reaches more than 80 % of its limit, raise that joint's limit to 1.5x the highest new normal peak, never above
  the pre-2026-12-14 PolicySupervisor values 4000,7000,8000,6000,7500,3000;
- a false trip on a guarded pick move backs off (no harm); on a transit or return move it stops the run as a
  motion fault with the arm in free space. Either shows in the log with the joint and current.

## Expected result

transit+prepare 3.2 → ~2.2 s, lift_clear+lift 3.0 → ~1.8 s, descend_fast 1.65 → ~1.2 s, return 5.7 → ~2.4 s,
capture_after_drop 2.4 → ~1.6 s: about 6–7 s saved, a default-view pick at about 18 s.

## Tests

- `test_motion_plan.py`: with drop joints the clearance check covers transit → drop → start (a drop pose inside a
  fence or column rejects the grasp with ARM_PATH_COLLISION); without drop joints the checked path is unchanged.
- config validation: `drop_joint_degrees` absent / six numbers within limits accepted; wrong length, non-finite or
  outside the limits rejected.
- action/result plumbing: the result carries the profile's drop joints (node/wire test), the leaf writes the port
  (C++ leaf test).
- `test_pose6d_pick_tree.py`: the speeds above, `capture_back` only in the not-held branch, drop reads
  `{drop_joint_degrees}`, no `SetBlackboard drop_joint_degrees`.
- `test_pose6d_pick_end.cpp`: a held pick runs transit_back → drop_pose → drop_release → capture_after_drop with
  no capture_back; a backed-off attempt runs transit_back → capture_back with no drop; a failure in any of those
  moves is `stopped_on_motion_fault`.
- Docs: `pose6d-perception.md` pick table, speeds, current-limit paragraph, motion_plan section.

## Deploy and verification

- The changed Python modules are hot-copied into the pose6d container. The interface (`realman_msgs`) and the C++
  leaf (`realman_bt`) change, so the bringup and pose6d containers need those packages rebuilt; the
  implementation plan settles whether that is an in-container colcon build or an image rebuild, after checking how
  earlier interface changes were deployed on SJD.
- Host `config/ros/pose6d_perception.yaml` (uncommitted host copy) gets `drop_joint_degrees` under `right_wrist`.
- Dry run, then live picks with the user's go-ahead; the current check above after the first series.

## Out of scope

- Connected (blended) trajectories via `ExecuteTrajectory` — a later round.
- Nudge motion speeds, capture-then-move and multi-view sweep (step 2 A/B).
