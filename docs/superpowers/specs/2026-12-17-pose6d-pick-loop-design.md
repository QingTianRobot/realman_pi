# pose6d pick loop with an asynchronous next-target detection

Date: 2026-12-17. Arm: `r` on SJDrealman. Status: design approved in conversation, not implemented.

## Goal

Clear the belt in one behavior-tree run, and hide the next detection behind the drop of the current object.
A clean pick today takes 20-25 s (SJD runs 141-144): 1.5 s executor start, 3-5 s detection at the capture
pose P, about 5 s of approach, 3.5 s of grasp and lift, and 5-6 s of drop and return to P. The loop takes the
next photo at the transit pose while holding the current object, computes the next grasp while the arm moves
to the drop pose and releases, and goes from the drop pose straight to the next object's transit pose.
Expected: about 13-15 s per clean pick.

## Decisions (user, 2026-12-17)

- The photo is taken at the transit pose of the current pick (the prepare TCP raised `transit_lift_m`, 0.15 m),
  where the arm already passes on its way to the drop; not at the end of the lift, not at a separate pose.
- The loop runs until the belt is empty (or a fault, or the safety cap below).
- After the drop the arm goes straight to the next target's transit pose; only without a next target does it
  return to P and run the full search.
- `config/behavior-trees/pose6d_pick.xml` itself becomes the loop (no second tree file). Every run of it,
  including `pick_series_1216.sh` and the :8765 start button, now clears the whole belt.

## Tree flow (`pose6d_pick.xml`)

```
init: limits, flags, picks = 0
loop until belt empty | fault | 30 picks
  next target from the previous photo?
    yes: MoveJ drop pose -> that target's transit pose (shared limits, 60 %)
    no:  (arm at P) FindTarget as today: P, previous capture pose, left, right; up to 3 rounds,
         one round that saw nothing ends the search; belt empty -> SUCCESS, nothing graspable -> FAILURE
  pick: open, transit, prepare, descend_fast, descend, close + check, lift_clear, lift, still_held
    failed (empty jaws, overcurrent stop, slip): back off, remember the position, MoveJ to P,
    clear the next target, full search next loop; 3 failed attempts in a row -> FAILURE
  transit_back (60 %, drop limits): arm at the transit pose, holding the object
  Parallel (both must finish):
    detection: DetectPose6dTarget with plan_start_joint_degrees = drop pose, holding_object = true,
               plan_nudge = false, screening strict then relaxed -> next target or none
    drop:      wait until captured = true, MoveJ drop pose (60 %, drop limits), open to release
  picks + 1; no next target: MoveJ to P (60 %, drop limits)
```

Unchanged: FindTarget and its empty-round stop (PR #169), NudgePile (only planned and executed inside the full
search), back-off with retries, current guards (`current_limits_ma`, `current_limits_belt_ma`,
`current_limits_drop_ma`), the near-vertical preference across objects (PR #168).

The counter of failed attempts resets after every successful pick (today's `RetryUnlessFault(3)` covers one
pick; in the loop it covers consecutive failures).

## pose6d and interface changes

`realman_msgs/action/DetectGraspTarget.action`, goal:

- `float64[] plan_start_joint_degrees`: empty = today (the capture-time joints). Six values: the motion plan
  starts and ends there (approach check `[start, transit, prepare, grasp]`, return check
  `[transit, drop, start]`, which with start = drop is transit -> drop), and joint travel (the roll-twin
  choice and the tie-break) is scored from it. The IK seeds stay as they are.
- `bool holding_object`: true = skip every instance whose object origin lies within `held_object_exclusion_m`
  of the gripper pad centre (the grasp TCP from the capture-time joints) before screening, with a new reason
  `HELD_OBJECT` in the report and the summary. The existing `self_view_max_depth_m` (0.25 m) filter stays.

`config/ros/pose6d_perception.yaml`: `held_object_exclusion_m: 0.08` (new, validated > 0).

`motion_plan.py`: the start comes from the goal when given. `pipeline.py` / `node.py`: pass both fields
through, apply the exclusion next to `OBJECT_OUTSIDE_WORKSPACE`. Nothing else in screening changes.

`DetectPose6dTarget` (realman_bt): input ports `plan_start_joint_degrees` (string, empty = none) and
`holding_object` (bool, default false); output port `captured` (bool): false when a goal is sent, true when a
feedback stage other than `capture` arrives or the result arrives.

## Error handling

- Lost MoveJ goal response (run 145, 2026-12-17): the node already succeeds when the arm is at the target, but
  the pending response it hands to the cancellation drain kept the executor from exiting after the tree
  finished (4+ min, SIGINT needed; `shutdown_drain_timeout_sec` 10 s only applied to the signal path). Fixed
  first: terminal exit waits at most `shutdown_drain_timeout_sec` for pending drains, then exits. A loop runs
  much longer, so this must not hang it.
- Detection error (not no_object / no_candidate) during the Parallel: the drop branch finishes first (never stop
  the arm mid-move holding an object), then the run ends at `stopped_on_fault`, as today.
- A failed drop move: motion fault (`stopped_on_motion_fault`); the still-running detection is cancelled.
- A failed MoveJ drop pose -> next transit, or drop pose -> P: motion fault.
- The cap: 30 picks end the run with SUCCESS at P (`max_picks_reached`), so a bad loop cannot run forever.
- `captured` never turns true (the detection fails before the photo): the drop branch also continues when the
  detection branch has finished, so the drop never waits on a dead detection.

## Tests

- pose6d pytest: the goal's start drives the approach and return checks and joint travel; empty start = today
  (existing tests unchanged); `holding_object` skips an instance at the pad centre and keeps one 0.1 m away;
  config validation of `held_object_exclusion_m`.
- realman_bt gtest: `captured` false on send, true after a `segment` feedback and on a result; the two inputs
  reach the goal.
- `test_pose6d_pick_tree.py`: the loop, the Parallel, the drop waiting on `captured`, the limits on the new
  moves, the cap, `plan_nudge` only in the full search.
- `test_pose6d_pick_end.cpp` (real control nodes, stub leaves), new scenarios: three objects each found from the
  transit-pose photo, then an empty belt (3 picks, SUCCESS, 1 full search at the start + 1 at the end); no next
  target (back to P, full search); a failed pick inside the loop; a detection error during the drop; a failed
  drop move; the cap. The existing single-pick scenarios are rewritten for the loop where their counts change.
- Executor: terminal exit with a pending drain ends within `shutdown_drain_timeout_sec`.

## Rollout

One PR. Needs an image rebuild (action, node, pose6d). Deploy to SJD (backups and rollback script as for
PR #168), dry run, then one live run on a full belt. Report picks, seconds per pick, and how often the
transit-pose photo gave the next target. Docs: `website/docs/development/pose6d-perception.md` (tree section,
new goal fields, new config key, new reason).
