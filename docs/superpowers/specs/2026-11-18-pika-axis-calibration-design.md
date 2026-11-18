# :8770 Pika 坐标轴标定 — Design

Date: 2026-11-18. Status: design approved in chat, spec under review.

## Goal

One button in the :8770 Pika panel re-captures the Pika base axes that the
mapper uses to turn Pika motion into arm motion. A guided check right after it
proves that moving the right Pika to the operator's right moves it along +Y and
moving it forward moves it along −X.

Why: on 2026-11-18 Pika teleop moved the arms with X and Y reversed while Z was
right. The mapper (`pika_teleop`, `PikaBaseCalibrator`) builds the Pika base
frame once per mapper start, from the first still pair of Pika positions:

- Z = up, against gravity (`pika_vertical_axis_in_teleop_frame_xyz`).
- Y = horizontal direction from the left Pika to the right Pika.
- X = Y × Z.

The frame is then frozen and treated as identical to each arm's `base_link`
(identity `base_from_pika`, identity `work/pikabase`). On realman_ts and SJD both
arms have yaw ≈ 0, l→r is +Y and the workspace is at −X, so the mapping is right
only if, at that snapshot, the left Pika lay to the operator's left of the right
Pika, with the operator standing behind the arms facing the workspace. The 18:36
snapshot was ~90° off; a stack restart at 19:20 with the Pikas placed correctly
fixed it and a hand check confirmed right = +Y, forward = −X, up = +Z. Today the
only way to redo the snapshot is to restart the whole Pika stack over ssh.

Non-goals:
- The libsurvive base-station recalibration (existing **重标定** button, PR #115).
  Different problem, different button.
- Changing the axis definition. Z+ = up and Y+ = left Pika → right Pika stay.
- Driving an arm during the check. The check only reads Pika positions.
- Persisting the axes across mapper restarts.

## Components

### 1. pika_teleop — mapper (`pika_realman_mapper`, on enine)

- **Service** `/pika_realman_mapper/calibrate_base` (`std_srvs/srv/Trigger`).
  - Refuses (`success=false`, message `Pika 会话进行中（left/right），不能标定`) when
    either side's latest `PikaTeleopState` has `enabled=true`.
  - Otherwise calls `PikaBaseCalibrator.reset()` (new: clears samples, origin,
    axes, `base_from_teleop`) and returns `success=true`, message `started`.
  - Returns immediately; the existing `_update_pika_base_calibration` tick then
    captures a new frame with the existing rules (10 paired still samples,
    spread ≤ 1 cm, horizontal separation ≥ 10 cm). While uncalibrated the
    mapper already refuses to start a session.
- **Topic** `/pika_base/calibration` (`geometry_msgs/PoseStamped`, reliable,
  transient_local, depth 1). Published once per successful calibration:
  `header.stamp` = calibration time, `header.frame_id` = `pika_teleop_frame`,
  position = origin, orientation = `base_from_teleop` (the rows of its rotation
  matrix are X/Y/Z expressed in the teleop frame). Standard type, so SJD needs
  no pika_teleop interfaces.
- **Topics** `/pika_base/position_l`, `/pika_base/position_r`
  (`geometry_msgs/PointStamped`, best_effort, 10 Hz, `frame_id` = `pika_base`).
  Each Pika's position after `transform_pose`, published whenever the frame is
  calibrated and that side's state is fresh, whether or not a session runs.
- Startup calibration is unchanged.

### 2. realman_pi — helper (`scripts/pika_process_helper.py`, on enine)

- New `POST /calibrate_axes`. Runs the configured `calibrate_axes` command list
  from the helper json (e.g. `bash -lc "source …; ROS_DOMAIN_ID=75 ros2 service
  call /pika_realman_mapper/calibrate_base std_srvs/srv/Trigger"`), under the
  same action lock and timeout as the other actions. The helper stays ROS-free.
- Returns `ok=true` only if the command exits 0 and its output contains
  `success=True`; otherwise `ok=false` with the output tail (so the mapper's
  refusal text reaches the page). Missing `calibrate_axes` config → the existing
  "not configured" answer.
- enine `pika_domain_bridge.yaml` forwards the three new topics 75 → 65 with
  matching QoS (calibration: reliable + transient_local).

### 3. realman_pi — :8770 (`realman_recording`, on SJD)

- `pika_axis_calibration.py` (ROS-neutral, next to `pika_recalibrate.py`):
  guard + helper call for `POST /api/pika/calibrate-axes`. Same guard as
  recalibrate: 409 while recording (COUNTDOWN/RECORDING/FINALIZING) or while any
  Pika side has `command_active`. Shares `call_helper`.
- `web_bridge_node` subscribes to `/pika_base/calibration` and
  `/pika_base/position_{l,r}` and adds to the Pika snapshot:
  `axes: {stamp_ms, x, y, z}` (null until first seen) and per side
  `base_position: [x, y, z]` with its age. Manifest flag
  `pika_axis_calibration` = helper URL configured.
- Page: **坐标轴标定** button in the Pika panel next to **重标定**, hidden when the
  manifest flag is false.
  1. Confirm dialog: "站在机械臂后方、面向工作区；左 Pika 放左边、右 Pika 放右边，间隔 ≥ 20 cm，放好后不要碰".
  2. POST the route. On refusal show the error.
  3. Wait up to 20 s for `axes.stamp_ms` to change. Timeout → "未完成：请把两个 Pika 静止放好，间隔 ≥ 20 cm".
  4. Show the calibration time and X/Y/Z (3 decimals).
  5. Guided check on the right Pika, live dX/dY/dZ from `base_position`:
     - ① "把右 Pika 向右移约 15 cm": baseline at step start; pass at dY ≥ +0.10,
       fail at dY ≤ −0.10 ("Y 反了：确认左右 Pika 没放反、人站在机械臂后方，再标定一次").
     - ② "把右 Pika 向前（工作区方向）移约 15 cm": new baseline; pass at
       dX ≤ −0.10, fail at dX ≥ +0.10 ("X 反了…").
     - Each step times out after 30 s; stale position (> 1 s) shows "Pika 无数据".
     - Both pass → green "坐标轴正确".
  - The step logic is a pure TS module (`pika-axis-check.ts`): input = step,
    baseline, current position; output = pending/pass/fail + text.

## Error handling

- Helper unreachable / non-zero exit → 502 with the output tail.
- Mapper refusal (session active) → shown verbatim.
- No new calibration within 20 s → page message; the mapper keeps waiting and
  will still calibrate once the Pikas are still (no session can start meanwhile).
- Position topics stale → check pauses with "Pika 无数据".

## Testing

- pika_teleop: pytest for `PikaBaseCalibrator.reset()` and recapture, and for
  the refuse-while-enabled decision (pure function); colcon build on enine.
- Helper: pytest for `/calibrate_axes` (configured / not configured / exit code
  / `success=False` output).
- Recording: pytest for the route guard; vitest-style unit test for
  `pika-axis-check.ts`; Playwright on the Pika panel with a fake snapshot.
- Live: on enine + SJD, run the button and the guided check, and confirm a wrong
  placement (Pikas swapped) fails step ①.

## Docs

- Developer manual :8770 Pika section: the two buttons, what each fixes, the
  placement rule, the check.
- pika_teleop README: the service and the three topics.

## Deployment

- enine: pull + colcon build `pika_realman_mapper`, update helper code/json and
  bridge yaml, restart the helper unit, the bridge and the Pika stack.
- SJD: rebuild the image from main, recreate only `realman_recording`.
- Backups and a rollback script per host, as in earlier Pika deploys.
