---
title: 6D 位姿识别
description: 腕部 RGB-D 6D 位姿识别服务（二指夹爪）：DetectGraspTarget action、行为树叶子 DetectPose6dTarget、夹爪工具坐标系、配置、前提条件与限制。
---

# 6D 位姿识别

`pose6d_perception` 节点提供腕部 RGB-D 6D 位姿识别能力：采集一帧彩色与深度图像，经 YOLO + SAM2 实例分割、WAPR 位姿估计，把模型上标注的接触区域变成二指夹爪的抓取位并筛选出最优候选，以 `realman_msgs/action/DetectGraspTarget` 返回结果。

节点**只负责识别**，不运动、不开合夹爪。准备位和抓取位的 MoveL/MoveJ、夹爪开合与抓取确认均不在本次范围；识别结果通过黑板传给后续运动叶节点。

> 2026-12-07 起本服务从吸盘版改为夹爪版：`DetectSuctionTarget` / `/pose6d_perception/detect_suction_target` / 工具 `tcpsuck` 已删除，改为 `DetectGraspTarget` / `/pose6d_perception/detect_grasp_target` / 工具 `tcpgrip`。

设计依据与评审记录见 [`2026-12-03-pose6d-perception-bt-design.md`](https://github.com/QingTianRobot/realman_pi/blob/main/docs/superpowers/specs/2026-12-03-pose6d-perception-bt-design.md)。

## 数据流

```text
DetectPose6dTarget (C++ BT 叶子, realman_bt)
   │ realman_msgs/action/DetectGraspTarget
   ▼
pose6d_perception (Python ROS 节点, 新包)
   ├─ 冻结观测：RGB/Depth/CameraInfo/关节/TF → D2C 对齐 → T_base_camera
   ├─ 分割：YOLO ws:8093 + SAM2 ws:8094 → 每个实例一张 mask
   ├─ 位姿：WAPR batch ws:8092 → 每个实例 T_camera_object
   ├─ 夹爪抓取筛选：可靠度 → 标注接触区 → 夹爪闭合方向与开口 → 下压角 → 工作区
   │     → 夹爪接近通道碰撞 → 两种夹爪朝向（0°/180°）各做抓取位与准备位 IK
   │     IK 调用 /<arm>/solve_ik（驱动已有服务），不直接调用 SDK
   └─ 选择：先只看接近方向离竖直不超过 preferred_down_angle_deg 的物体（都没有时才用更斜的），其中 BASE 系物体顶面 Z 最高者，以加权关节行程作为平局判定
```

每个 goal 独立：重新采集一帧，跑完整流程，然后返回。节点不保存跨 goal 的状态。同一时刻只接受一个 goal；第二个直接拒绝。

## 前提条件

### 腕部深度流

**当前限制：** 腕部相机配置为 `wrist_cameras.mode: color`（`config/ros/cameras_ros2.yaml`），因 USB 拓扑的限制，彩色和深度两路互斥，所以现场暂时拿不到深度图。在此配置下，`capture` 阶段会返回 `capture_failed`（深度话题无数据）。要在现场运行识别，需要先解决深度流，或改用其他 RGB-D 来源。

### 手眼外参 `camera_extrinsics.yaml`

`config/ros/camera_extrinsics.yaml` 存放腕部手眼标定结果（`T_flange_color`、`calibration_id`、内参指纹 `intrinsics_sha256`）。**仓库只跟踪一份所有字段为 null 的模板**，不提交真实标定值。

在机器人主机上标定完成后，将结果写入该文件，然后运行：

```
git update-index --skip-worktree config/ros/camera_extrinsics.yaml
```

以防止 `git pull` 覆盖现场标定结果。各种缺陷的表现不同：

| 情况 | 表现 |
|---|---|
| 文件不存在 | 节点**启动失败**（`load_settings` 抛 `FileNotFoundError`），不会提供 action |
| `calibration_id` / `intrinsics_sha256` / `T_flange_color` 为空，`T_flange_color` 无效，或 `flange_frame` / `color_frame` 与 profile 不一致 | 节点正常启动，每个 goal 返回 `calibration_unavailable` |
| 当前彩色 CameraInfo 的指纹与 `intrinsics_sha256` 不同（换了分辨率或相机） | 采集阶段一直等到超时，返回 `capture_failed`（message 为 `camera intrinsics differ from the hand-eye calibration`） |

`camera_serial` 和 `mount_id` 只作记录，节点不校验。

#### 写入标定值

1. **`T_flange_color`**：用 [相机标定](./camera-calibration) 的 `/camera_calibration/solve` 求解后，取结果文件 `calibration_result.json` 中 `hand_eye.<arm>.tool_to_camera`（右臂为 `hand_eye.r.tool_to_camera`）。它是 `<arm>/link_6` ← 彩色光学帧的 4×4 齐次矩阵（行优先，米），与本文件要求的 `T_flange_color` 含义相同：标定的末端帧为 `<arm>/link_6`，光学帧为 `camera_<side>_color_optical_frame`，与 profile 的 `flange_frame` / `color_frame` 一致。
2. **`intrinsics_sha256`**：彩色 CameraInfo 的指纹，即 `pose6d_perception.capture.camera_identity`：对 `width`、`height`、`k`、`d`、`distortion_model` 组成的 JSON（键排序、无空格）求 SHA-256。相机须以标定时的分辨率运行，然后在已 source 工作空间的容器里执行（右臂话题，左臂换成 `/camera_left/color/camera_info`）：

   ```bash
   python3 - /camera_right/color/camera_info <<'PY'
   import sys, time
   import rclpy
   from rclpy.qos import qos_profile_sensor_data
   from sensor_msgs.msg import CameraInfo
   from pose6d_perception.capture import camera_identity, camera_model
   rclpy.init()
   node = rclpy.create_node("intrinsics_sha256")
   got = []
   node.create_subscription(CameraInfo, sys.argv[1], got.append, qos_profile_sensor_data)
   deadline = time.monotonic() + 10
   while not got and time.monotonic() < deadline:
       rclpy.spin_once(node, timeout_sec=0.5)
   if not got:
       sys.exit(f"no CameraInfo on {sys.argv[1]} within 10 s")
   print(camera_identity(camera_model(got[0])))
   PY
   ```

3. **`calibration_id`**：任意非空标识，建议用标定会话 ID（`session-...`），`result_file` 可记下结果文件路径。

写完后执行上面的 `git update-index --skip-worktree`，并重启 `pose6d_perception`（配置只在启动时读取）。

### 夹爪工具坐标系 `tcpgrip`

所有抓取任务默认使用 `tcpgrip`：**法兰（睿尔曼"末端位姿"所指的末端法兰中心）沿 +Z 平移，姿态与法兰相同**（`quaternion_wxyz: [1, 0, 0, 0]`），原点是夹爪指垫中心。2026-12-16 夹爪机构改造后三条臂都是 0.200 m：`r` 由 12-15 的工具标定和实抓调到 0.200（0.210 时下探不够，再减 10 mm），`l`、`m` 换成同款夹爪后跟随 `r`。2026-12-17 起 `r` 改为 0.195 m：0.200 时 14 mm 的插头颈部抓取能合拢，但在提起时滑脱（当天 6 次中 5 次）；试过 0.190，下探过深（一次指尖接触触发过流停止），最终取中间值，指垫比 0.200 时深 5 mm（此前 `l` 为 URDF 指垫中心加安装偏移的 0.212 m，`m` 为 0.25 m；`r` 在 12-10 曾按尺量指尖约 260 mm 设为 0.231 m）。指尖在 TCP 外 `motion_plan.gripper.tip_beyond_tcp_m`（30 mm，AG2F90-C 60 mm 指垫的一半），所以每条臂法兰到指尖的长度 = 它的 TCP z + 30 mm，随工具标定自动变化，见[碰撞检查](#行为树抓取-pose6d-pick-xml)和推拨高度。pose6d 把 TCP 当作指垫中心，2026-12-09 第一次真机抓取时 `l` 还是 0.25 m，夹爪在插头上方约 38 mm 处合拢，抓空。它是 `l` / `m` / `r` 三条臂在 `config/ros/realman_coordinates.yaml` 中的 `default_tool`，驱动启动时把它写入并切换到控制器（对应睿尔曼 `rm_set_manual_tool_frame(rm_frame_t)` / `rm_change_tool_frame`；控制器坐标系名最多 9 个可用字符）。负载与质心是夹爪本身的物理量，不随 TCP 改变。

改动影响：`tcpgrip` 由 0.12 m 改为 0.25 m 后，所有以工具坐标系表达的运动都以新 TCP 为准——Pika 速度遥操作的旋转中心外移 13 cm、`get_current_pose` / 录制导出的末端位姿与此前数据相差 13 cm、BT 中的笛卡尔目标需按新 TCP 理解。

识别过程中，驱动需已执行 `VerifyCoordinates`，使 `/<arm>/coordinates/state` 中的 `tool_matched` 为 `true`，且 `current_tool` 为 `grasp_target.tool_name`（`tcpgrip`）。

> **注意：** 驱动启动后、`VerifyCoordinates` 执行前，`tool_matched` 反映的是配置中是否定义了该工具帧，而非控制器的实际回读。若此时工具帧已在配置中但尚未写入控制器，`tool_matched` 可能为 `true`，但 IK 解不对应真实 TCP。

### 视觉 GPU 服务

识别需要三个本地 GPU 服务（来自 `FoundationPose/WAPR` 和 `realman_pose_vision` 外部仓库）：

| 服务 | 默认端口 | 配置键 |
|---|---|---|
| WAPR 位姿估计 | `ws://127.0.0.1:8092` | `vision.pose_ws_uri` |
| YOLO 目标检测 | `ws://127.0.0.1:8093` | `vision.yolo_ws_uri` |
| SAM2 实例分割 | `ws://127.0.0.1:8094` | `vision.sam2_ws_uri` |

这三个服务不包含在本仓库的 Compose 文件中，需在识别节点启动前独立运行。

### 模型目录

网格和接触区标注文件位于容器内 `POSE6D_MODEL_ROOT`（默认 `/models`），不随仓库提交。模型路径在 `pose6d_perception.yaml` 的 `models` 注册表中配置（`mesh_dir` 相对于 `POSE6D_MODEL_ROOT`）。

Compose 服务把宿主机目录 `POSE6D_MODEL_DIR` 只读挂载到容器的 `/models`。`POSE6D_MODEL_DIR` 默认是 `../pose6d-models`，相对于仓库根目录（即仓库旁边的 `pose6d-models` 目录）；放在别处时在仓库根目录的 `.env` 里设置该变量。

## Action 接口 DetectGraspTarget

**Action 名称：** `/pose6d_perception/detect_grasp_target`

**类型：** `realman_msgs/action/DetectGraspTarget`

### Goal 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `arm_id` | `string` | `l` / `m` / `r`，须是 `served_profiles` 中某个 profile 的臂；节点按它选用该臂的腕部相机、关节、工具状态和 `/<arm>/solve_ik` |
| `object_id` | `string` | 模型 ID；空字符串使用 `default_object_id` |
| `timeout_sec` | `float64` | 整个识别流程的时限（秒） |
| `avoid_positions_m` | `float64[]` | 基座系 x,y,z 三元组（m），原点落在任一点 `avoid_radius_m` 内的实例直接跳过（不做抓取筛选），用于避开已抓取失败的物体；空表不跳过。长度不是 3 的倍数或含非有限值时 `invalid_goal` |
| `avoid_radius_m` | `float64` | 跳过半径（m），0 = 0.025；负数 `invalid_goal` |
| `plan_start_joint_degrees` | `float64[]` | 空 = 拍照时的关节；6 个值（抓取循环发放料位姿）时路径检查从该位姿出发并回到该位姿，关节行程也从它算；不是 6 个有限值时 `invalid_goal` |
| `holding_object` | `bool` | 夹爪正拿着物体：原点距拍照时夹爪中心 `held_object_exclusion_m` 内的实例跳过，原因「跳过：夹爪正拿着的物体（距夹爪中心 N mm）」；没有手眼标定（`T_flange_color`）时 `invalid_goal` |

### Result 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `reason` | `string` | 见下方 reason 表 |
| `message` | `string` | 人可读的诊断，含具体原因 |
| `observation_id` | `string` | 本次采集帧 ID |
| `instance_id` | `string` | 选中的分割实例 ID |
| `grasp_id` | `string` | 抓取位所基于的标注接触区 ID |
| `score` | `float64` | WAPR within-group 分数（非概率） |
| `t_base_object` | `float64[16]` | BASE 系行优先 4×4 变换，单位 m |
| `prepare_position_m` | `float64[3]` | 准备位 TCP（`tcpgrip`）位置（接触点沿外法向 `prepare_distance_m`） |
| `prepare_quaternion_wxyz` | `float64[4]` | 准备位 TCP 姿态，WXYZ 顺序 |
| `prepare_joint_degrees` | `float64[6]` | 准备位关节角（`/solve_ik` 解，种子先用采集时关节角，无解或超限时再试备用种子，见 `ik`） |
| `grasp_position_m` | `float64[3]` | 抓取位 TCP 位置（接触面以下 `grasp_depth_m`，即两指之间的抓取中心） |
| `grasp_quaternion_wxyz` | `float64[4]` | 抓取位 TCP 姿态，WXYZ 顺序；TCP +Z 为接近方向，`gripper.closing_axis` 轴为夹爪闭合方向 |
| `grasp_joint_degrees` | `float64[6]` | 抓取位关节角；`motion_checked` 时为准备位→抓取位直线上逐点种子链 IK 的终点，与准备位同一 IK 分支 |
| `object_width_m` | `float64` | 两指之间的物体宽度（网格在指深范围内沿闭合方向的跨度）；夹爪开口须大于它 |
| `required_opening_m` | `float64` | 下降前夹爪应张开到的间距：物体宽度加两侧 `gripper.clearance_m`（每侧 10 mm；2026-12-11 前为 5 mm，实跑时指尖下降中蹭到插头把它推偏，定位误差约 8 mm。39 个 SJD r 场景回放：有抓取的插头 65 → 46，有抓取的场景 32 → 29）。筛选只按这个开口检查了指尖与带面、邻近物体的碰撞，**不要全开**再下降（见下文「夹爪的弧形行程」） |
| `candidate_count` | `int32` | 通过全部筛选的候选数 |
| `instance_count` | `int32` | 有效分割实例数 |
| `motion_checked` | `bool` | 是否已做过渡位、直线接近和机械臂间隙检查（见 [运动路径检查](#运动路径检查-motion-plan)）；为 false 时不得运动 |
| `transit_position_m` | `float64[3]` | 过渡位 TCP：准备位沿 BASE +z 抬高 `transit_lift_m` |
| `transit_quaternion_wxyz` | `float64[4]` | 过渡位 TCP 姿态（同准备位） |
| `transit_joint_degrees` | `float64[6]` | 过渡位关节角（`/solve_ik`，种子为准备位解） |
| `arm_clearance_m` | `float64` | 整条路径上本臂与其他机械臂之间的最小间隙（胶囊体表面距离，m） |
| `drop_joint_degrees` | `float64[]` | 配置了 profiles.&lt;profile&gt;.drop_joint_degrees 时在 ok 结果里带回放料位关节角（度），否则为空；过渡位 → 放料位 → 采集位已做间隙检查 |

### Feedback 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `stage` | `string` | `capture` / `segment` / `pose` / `screen` / `select` |

叶子在收到第一个非 `capture` 阶段的反馈、或收到结果时将 `captured` 输出端口置 `true`，表示相机快门已按、手臂可以在拍摄完成后移动。

### Reason 表

| reason | 触发条件 |
|---|---|
| `ok` | 识别成功，位姿和关节角已写入 result |
| `no_object` | 分割阶段没有可用实例（没有检测框，或没有带有效深度的 mask） |
| `no_candidate` | 有可用实例，但没有候选通过：位姿不可靠（WAPR within-group 低于阈值）、模型没有接触区标注或禁用抓取，或全部抓取位被筛掉（物体宽于夹爪开口、下压角、工作区、碰撞或 IK 无解） |
| `vision_failed` | 视觉服务握手失败、响应身份不符、连接或响应超时（每次等待取配置超时与 goal 剩余时间的较小值）、服务端返回错误，或整个 goal 超过 `timeout_sec` |
| `calibration_unavailable` | `camera_extrinsics.yaml` 中该 profile 的标定字段为空或无效、帧名与 profile 不一致，或采集时刻查不到 BASE ← 法兰的 TF，无法将相机系目标转到 BASE 系 |
| `capture_failed` | 采集帧不满足要求：关节未停稳、RGB-D 时间戳差或帧龄超限、话题无数据（深度流未启用）、彩色内参指纹与 `intrinsics_sha256` 不同 |
| `tool_mismatch` | `/<arm>/coordinates/state` 显示当前工具不是 `tcpgrip`（`current_tool` 不符或 `tool_matched` 为 false）。在位姿估计之后、抓取 IK 之前检查，所以 YOLO/SAM/位姿结果仍会记录，可在 `/pose6d.html` 查看 |
| `ik_unavailable` | `/<arm>/solve_ik` 服务不可用或 IK 检查无法完成；服务不在时只在本 goal 第一次调用时等待 `ik.service_timeout_sec`（5 s，2026-12-16 前为 2 s），之后的调用立即失败。驱动对超过 0.5 s 的 `solve_ik` 调用记一条 `slow solve_ik` 警告；`DetectPose6dTarget` 对这个原因会重发一次识别 |
| `invalid_goal` | goal 字段无效（`arm_id` 不在 `served_profiles` 中、超时为负等）；未服务的臂会提示 `this node serves arms r, l, not 'm'` |
| `canceled` | goal 被 cancel |

## 行为树叶子 DetectPose6dTarget

叶子是异步 action client，每次 tick 轮询一次结果。**每次运行开头先清空全部输出端口**，避免后续节点读到上一轮的旧位姿。

### 端口表

| 端口 | 方向 | 类型 | 默认 | 说明 |
|---|---|---|---|---|
| `arm_id` | in | `string` | `r` | 使用哪只臂的腕部相机和夹爪工具 `tcpgrip`：`l`、`m` 或 `r` |
| `object_id` | in | `string` | 空 | 模型 ID；空字符串使用配置的 `default_object_id` |
| `dry_run` | in | `bool` | `true` | 只校验端口，不发 goal；返回 SUCCESS，输出端口全写空串（`objects_seen` 和 `captured` 除外：均为 `true`）|
| `timeout_sec` | in | `double` | `60` | 整个识别的时限（秒）；超时后取消 goal |
| `transient_retries` | in | `int` | `1` | 暂时性失败后重发识别的次数，每次重发重新给满 `timeout_sec`；`0` = 立即失败。暂时性失败指：结果为 `ik_unavailable`、发出的 goal 在 `goal_response_timeout_sec` 内没有被接受或拒绝、goal 被接受后到时限仍没有结果 |
| `goal_response_timeout_sec` | in | `double` | `5` | goal 发出后这么久还没有接受/拒绝应答，就当作应答丢失（暂时性失败） |
| `require_motion_check` | in | `bool` | `true` | 服务端返回的目标没做路径检查（`motion_checked=false`，即 `motion_plan` 关闭）时以 `motion_unchecked` 失败 |
| `avoid_positions` | in | `string` | 空 | `x,y,z;x,y,z`（基座系 m），放进 goal 的 `avoid_positions_m`；通常接 `{failed_positions}`，由 `RememberAvoidPosition` 追加 |
| `avoid_radius_m` | in | `double` | `0` | 跳过半径（m），0 用 pose6d 默认 25 mm |
| `screening_profiles` | in | `string` | 空 | 逗号分隔的筛选方案名（`pose6d_perception.yaml` 中 `screening_profiles`），按顺序依次尝试；空 = 配置的默认顺序（strict、then relaxed） |
| `plan_nudge` | in | `bool` | `false` | 仅在默认视点（`no_candidate`）：同时规划一次推拨路径（nudge_* 端口），goal 带上树最近一次实际执行的推拨方向 |
| `plan_start_joint_degrees` | in | `string` | 空 | `a,b,c,d,e,f`（度）：放进 goal；pose6d 检查从这些关节角出发及返回的路径，并以此为起点计算关节行程评分；空 = 以采集时的关节角为起点 |
| `holding_object` | in | `bool` | `false` | 夹爪正夹持物体：pose6d 跳过采集时刻指垫附近（`held_object_exclusion_m`）的实例；放进 goal |
| `captured` | out | `bool` | — | 每次运行开头、校验端口后写 `false`，收到 capture 之后的阶段反馈或结果时写 `true`（相机快门已按：手臂可以移动）；**只在重映射时写** |
| `nudge_executed` | in/out | `bool` | 未接 | 树在推完一次后置 `true`（`NudgePile`）；叶子在下次开始时读取并写回 `false`，只有为 `true` 时才把上次返回的方向记为"上次推拨方向"。未接时每次返回的方向都算执行过 |
| `object_position` | out | `string` | — | 所选物体原点 `x,y,z`（基座系 m，取自 `t_base_object`） |
| `transit_pose` | out | `string` | | 过渡位 TCP，同 `prepare_pose` 格式；未检查时为空 |
| `transit_joint_degrees` | out | `string` | | 过渡位关节角，先 `MoveJ` 到这里；未检查时为空 |
| `arm_clearance_m` | out | `string` | | 检查过的路径与其他臂的最小间隙（m）；未检查时为空 |
| `prepare_pose` | out | `string` | | `x,y,z,qw,qx,qy,qz`（m，BASE 系） |
| `prepare_joint_degrees` | out | `string` | | `a,b,c,d,e,f`（度），可直接接 `MoveJ joint_degrees` |
| `grasp_pose` | out | `string` | | 抓取位 TCP，同 `prepare_pose` 格式 |
| `grasp_joint_degrees` | out | `string` | | 抓取位关节角，同 `prepare_joint_degrees` 格式 |
| `grasp_width_m` | out | `string` | | 两指之间的物体宽度（m）；夹爪需张开到大于它 |
| `required_opening_m` | out | `string` | | 下降前夹爪张开到的间距（m）；不要全开 |
| `reason` | out | `string` | | goal 以 SUCCEEDED 结束时为 action result 的 `reason`（如 `ok`、`no_candidate`、`tool_mismatch`、`capture_failed`）；action server 不在、超时、没有结果或 goal 未以 SUCCEEDED 结束时为 `vision_failed` |
| `screening_profile` | out | `string` | | 实际生成结果的筛选方案名（`ok` 时为命中的方案，`no_candidate` 时为最后尝试的方案） |
| `objects_seen` | out | `bool` | | `true` = pose6d 至少分割出一个有深度的实例（`instance_count > 0`）；dry run 时固定为 `true`；硬件故障时为 `false` |
| `fault` | out | `bool` | | 仅在硬失败（服务不可用、超时、视觉/标定/工具/IK 错误）时置 `true`；**从不写 `false`**（do not clear）；`no_object` / `no_candidate` 不设此位 |
| `nudge_available` | out | `bool` | | `plan_nudge=true` 且 `no_candidate` 时，服务端返回了完整的推拨路径（见下方 nudge_* 端口） |
| `nudge_transit_joint_degrees` | out | `string` | | 推拨前移至此的过渡位关节角，`a,b,c,d,e,f`（度），MoveJ 格式 |
| `nudge_above_joint_degrees` | out | `string` | | 推拨起点上方的关节角，MoveJ 格式 |
| `nudge_down_pose` | out | `string` | | 推拨起点 TCP，`x,y,z,qw,qx,qy,qz`（m，基座系），MoveL 格式 |
| `nudge_end_pose` | out | `string` | | 推拨终点 TCP，同格式 |
| `nudge_up_pose` | out | `string` | | 推拨终点上方 TCP，同格式 |
| `drop_joint_degrees` | out | `string` | | MoveJ 格式；没有放料位时为空 |
| `require_drop_pose` | in | `bool` | `false` | true 时 ok 结果没有放料位就失败，reason=no_drop_pose，不动手臂；pose6d_pick.xml 设为 true |

**`fault`・`objects_seen`・nudge 输出的语义：**
`fault` 只在需要人工介入的硬错误（服务不可用、超时、视觉/标定/工具/IK 错误，以及端口配置错误）时写 `true`；叶子**从不把它写回 `false`**，所以它一旦在黑板上置位就持续存在，让 `RetryUnlessFault` 能在任意后续检测后立刻放弃重试。`no_object` / `no_candidate` 是正常的"扫了一圈没找到"，不设此位。
`objects_seen` 在每次运行开头清为 `false`，收到结果后按 `instance_count > 0` 更新（有物体轮廓但没有可用抓取候选时为 `true`），dry run 时固定为 `true`。这让上层树区分"真空盘"（`objects_seen=false`）和"有物体但没法抓"（`objects_seen=true, nudge_available=true`）。
`nudge_available=true` 时，`nudge_transit_joint_degrees`、`nudge_above_joint_degrees`（MoveJ 格式）和 `nudge_down_pose`、`nudge_end_pose`、`nudge_up_pose`（MoveL 格式 `x,y,z,qw,qx,qy,qz`）已经过完整 IK 和臂间距检查，可直接接到 `NudgePile` 子树。叶子只把树真正推过的方向作为 `previous_nudge_direction` 发给服务端：返回的方向先记为"待定"，下次开始时 `nudge_executed=true`（`NudgePile` 推完后置位）才转为"上次推拨方向"，否则丢弃（例如别的视点已经找到目标，或这是最后一轮的计划）。

### 返回状态

- **SUCCESS**：`reason=ok`，所有输出端口已写入。
- **FAILURE**（`motion_unchecked`）：识别成功但服务端没做路径检查，且 `require_motion_check=true`；不写任何位姿输出。
- **FAILURE**（`no_object` / `no_candidate`）：场景里没有可抓的目标——正常结束循环，不写 `policy_failure_reason`；若 `plan_nudge=true` 且服务端返回了推拨路径，则 `nudge_available=true`，nudge_* 端口已填写。
- **FAILURE**（其他 reason）：服务端给出的标定、采集、工具、IK 等原因原样写到 `reason` 端口；action server 不可用、超时或 goal 未以 SUCCEEDED 结束时 `reason` 为 `vision_failed`。这些失败都同时写 `policy_failure_reason` 并置 `fault=true`。
- **RUNNING**：等待识别结果，最长 `timeout_sec + 2 s`（2 s 为服务端自行超时后交付结果的宽限期）；暂时性失败重发后重新计时。

**暂时性失败自动重发**（2026-12-16 起）：SJD 上有两类偶发通信问题会让整次实抓直接停下。2026-12-14 第 29 次，pose6d 已经识别成功，但 goal 应答没有回到行为树（`failed to send response (timeout)`），叶子白等了 90 s；2026-12-16 第 39–41 次，识别以 `ik_unavailable` 结束（`/r/solve_ik` 2 s 内没有应答），而紧接着连续 150 次调用都在 20 ms 内返回。现在叶子遇到这三种情况（`ik_unavailable`、`goal_response_timeout_sec` 内无应答、接受后到时限无结果）会取消原 goal 并重发一次（`transient_retries`），日志与事件记一条 WARN `transient failure, resending the detection`；重发仍失败才按原来的方式失败并置 `fault`。其他原因（工具、标定、采集错误等）不重发。
- **halt**：取消进行中的 goal，不等待结果。若 goal 已被服务端接受但取消请求尚未到达，`goal_response_callback` 会在收到接受回应后立即发出取消。

若服务端因繁忙拒绝 goal，叶子在 deadline 内会每隔约 200 ms 重新发送 goal，直到被接受或超时。每次发送的 `timeout_sec` 是剩余时间（deadline − 当前 − 2 s 宽限，至少 0.1 s），而不是完整的 `timeout_sec`，所以重发后服务端也不会超出叶子自己的时限。

### XML 示例

> **警告：** `m` 的 TCP 长度（仍是 0.25 m）和夹爪几何还没核对。下面的片段只说明识别结果如何接到运动节点；完整的抓取流程见下文[行为树抓取](#行为树抓取-pose6d-pick-xml)。
>
> `dry_run=true` 时 `DetectPose6dTarget` 只把输出写成空串。`MoveJ`、`MoveL` 和 `GripperOpenTo` 遇到接在黑板键上、但仍为空的位姿或开口时，只校验其余端口并返回 SUCCESS，因此整棵树可以演练；直接写在 XML 里的空值仍然失败。

```xml
<Sequence name="pose6d_pick_prepare">
  <DetectPose6dTarget arm_id="l" dry_run="{dry_run}" timeout_sec="60"
                      transit_joint_degrees="{grasp_transit_joints}"
                      prepare_joint_degrees="{grasp_prepare_joints}"
                      grasp_pose="{grasp_pose}" grasp_width_m="{grasp_width}"/>
  <MoveJ arm_id="l" dry_run="{dry_run}" joint_degrees="{grasp_transit_joints}"
         velocity_percent="10" timeout_sec="30"/>
  <MoveJ arm_id="l" dry_run="{dry_run}" joint_degrees="{grasp_prepare_joints}"
         velocity_percent="10" timeout_sec="30"/>
</Sequence>
```

必须先到过渡位再到准备位：服务端只检查了「采集位 → 过渡位 → 准备位 → 抓取位」这一条路径，直接 `MoveJ` 到准备位的路径没检查过（2026-12-09 的碰撞就是这样发生的）。从准备位到抓取位要走直线（`MoveL`，TCP 为 `tcpgrip`）；关节空间插值会偏离直线约 2–3 cm。

### 夹爪的弧形行程

AG2F90-C 是四连杆夹爪：两指保持平行，但沿圆弧运动，张开越大指尖越靠近法兰。按 `ctag2f90c.urdf` 正解（加 14 mm 安装偏移），指尖到法兰的距离为：全闭 243 mm、开口 40 mm 时 241 mm、约 72 mm 时 232 mm、全开 96.5 mm 时 222 mm（`r` 的实际夹爪各加约 19 mm，见下文）。也就是从全开合拢到抓取宽度，指尖要往下走约 20 mm，同时向内扫过比筛选时宽得多的范围。

2026-12-10 `r` 臂第一次实抓就是全开下降：合拢到约 1/4 行程就因力矩到位停下（指尖压到带面），`grasp_check` 误报抓到；抬起后夹爪继续合拢，夹住了插头的插脚。所以：

- 下降前把夹爪张开到 `required_opening_m`，不要全开。筛选按这个开口做碰撞检查，此时指尖已接近最终高度，合拢只再下移几毫米。
- `grasp_collision.support_clearance_m` 从 3 mm 提到 15 mm。这次的计划按拟合带面算，指尖离带面约 9 mm，仍然压到了带面，说明手眼标定、深度和机械臂定位误差加起来超过了几毫米。修正 `r` 指长后（见下文「实测指长」）降到 10 mm。

### 实测指长（2026-12-10，`r`）

开口 24 mm 时让 `r` 的 TCP 悬停在相机测得带面上方 80 mm 处（按模型指尖应离带面约 51 mm），用尺子量得：

| 量 | 模型 | 实测 |
|---|---|---|
| 法兰面到指尖 | 约 241 mm | 约 260 mm |
| 指尖到带面 | 约 51 mm | 约 24 mm |

27 mm 的差里 19 mm 是夹爪比模型长，因此 `r` 的 `tcpgrip` 改为 0.231 m，`motion_plan.gripper.length_m` 改为 0.261 m（三条臂共用，对 `l` 偏保守；2026-12-16 起改为由各臂 TCP z + `tip_beyond_tcp_m` 推出，见上文 `tcpgrip`）。剩下约 8 mm 是手眼标定或深度的高度误差，在尺子读数的精度附近，由 `support_clearance_m` 覆盖：先是 15 mm，修正指长后降到 10 mm（留约 2 mm 余量）。在 SJD 一堆 15 个插头的识别记录上离线重放（2026-12-10，`python3 -m pose6d_perception.replay`）：15 mm 和 12 mm 时只有 1 个插头有可用抓取，10 mm 时有 3 个；把 `maximum_down_angle_deg` 从 40° 放宽到 60° 或 70° 不增加任何插头，多出来的斜抓都被带面检查拒掉。`l` 还没量过，量之前不要改它的 TCP。

## 行为树抓取 pose6d_pick.xml

`config/behavior-trees/pose6d_pick.xml` 把 2026-12-10 在 SJD 上手动执行的流程写成一棵树，只用 `r` 臂（采集位关节角和夹爪位置窗口都是在 `r` 上测的）。它抓起一个物体、确认夹住，夹住后经过渡位直接到放料位（关节角来自 pose6d 配置 profiles.right_wrist.drop_joint_degrees），松开后回采集位。

| 步骤 | 节点 | 说明 |
|---|---|---|
| 1 | `MoveJ capture_pose` | 采集位 `40.35,29.55,98.97,-4.26,50.20,-118.80`（2026-12-17 手动放在料堆正上方，相机几乎竖直向下（偏 3.5°），料堆在画面中间、不被夹爪手指挡住；之前的采集位 `25.99,…` 料堆在画面底边、部分在两根手指后面） |
| 2 | `SubTree FindTarget` | 识别并检查路径，写出过渡位、准备位、抓取位、`required_opening_m` 和物体原点 `object_position`；跳过 `failed_positions` 中各点 25 mm 内的物体；找不到抓取时按[没有可抓取时的自动策略](#没有可抓取时的自动策略)换视点、推拨，最后以 `belt_empty`、`no_graspable_object` 或 `stopped_on_fault` 结束 |
| 3 | `GripperOpenTo open_to_width` | 只张开到 `required_opening_m`，不全开（见上文「夹爪的弧形行程」） |
| 4 | `MoveJ transit`、`MoveJ prepare` | 先过渡位再准备位（40 % 速度） |
| 5 | `MoveL descend_fast`、`MoveL descend` | 30 % 速度直线下到抓取位前 30 mm（`offset_tool_z_m="-0.03"`），再以 10 % 走完最后 30 mm |
| 6 | `GripperCloseCheck close_on_object` | 闭合后读数须落在按这次抓取的物体宽度 `grasp_width_m` 算出的窗口里：软指垫把物体压缩 3–12 mm（`min_squeeze_m`、`max_squeeze_m`）后的指间距，按夹爪驱动的开口换算（原始值 = 8500 − 间距 / 0.0965 × 8450）。14 mm 插头颈约为 7537–8325（2026-12-10 夹好的为 7700–7950；空夹约 8500，夹到角上提前停住约 6700），40 mm 本体约为 5260–6048（2026-12-11 实测 5842）。树里还设了 `max_squeeze_ratio="0.75"`：压缩量上限同时不超过物体宽度的 75%，薄的抓取合得太紧（只捏住了边缘）也算没夹住。9 mm 的底座圆盘窗口因此是 7975–8303（2026-12-12 夹住的为 7979、7996、8244，提起就掉的为 8399、8416）；14 mm 颈部为 7537–8194，40 mm 本体不变。夹爪应答是 `close: position`（走到闭合位才停、没有出现力矩停止，说明两指之间没有东西）时一律判为没夹住（`require_torque`，默认 true）：2026-12-12 第 17 次提起后读数 8450 落在 9 mm 窗口里，实际是空夹 |
| 7 | `MoveL lift_clear`、`MoveL lift`、`GripperCloseCheck still_held` | 先以 20 % 沿原路抬起 30 mm，再以 30 % 直线抬回准备位，再闭合一次确认没掉（掉了会合到约 8500，应答为 `close: position`，由 `require_torque` 判失败）。这一步不设 `max_squeeze_ratio`，窗口上限回到默认的 12 mm 压缩（14 mm 颈部 8325，9 mm 圆盘到 8500）：提起后再闭合会再压紧一些，2026-12-14 第 22、26 次两次都是力矩停止在 8347、8244，却被 0.75 的上限判成掉了，白白多试一次 |
| 8 | `MoveJ transit_back`；`Fallback capture_if_not_held` | 经过渡位后，没夹东西时 `MoveJ capture_back` 回采集位 |
| 9 | `Fallback drop_if_held`：`MoveJ drop_pose`（关节角来自识别结果 `drop_joint_degrees`）、`GripperOpenTo drop_release`、`MoveJ capture_after_drop` | 夹着物体时从过渡位直接去放料位，不再先回采集位；张开到 `required_opening_m` 放下，再回采集位。`back_off` 过的尝试什么也没夹，跳过这一步 |
| 10 | `CheckBool` | `pose6d_pick_ok` 决定一次 PickOne 是否成功 |

放料位在 `config/ros/pose6d_perception.yaml` 的 `profiles.right_wrist.drop_joint_degrees`（2026-12-17 在 SJD `r` 上手动示教：`-58.58,27.72,102.91,-4.16,49.57,-11.98`）。识别时把"过渡位 → 放料位 → 采集位"这段返回路径也做手臂间隙检查，走不通的抓取被拒（`ARM_PATH_COLLISION`，`return_path: true`），结果里带回 `drop_joint_degrees`，树直接用它。没有配置放料位时检查和结果与以前相同。

速度（2026-12-25 起）：自由空间无负载的放料与换视点关节运动（`transit_back`、`drop_pose`、`capture_after_drop`、`park_at_capture`、`next_transit`、`view_default_pose`、`view_previous_pose`、`view_left_pose`、`view_right_pose`、`capture_after_search`、`push_view_pose`）用 60%，抓取过渡/准备/退回与推拨过渡（`transit`、`prepare`、`capture_back`、`nudge_from_capture`、`nudge_transit`）用 40%；抓取前 `open_to_width` 与 `next_transit` / `transit` 在 `Parallel`（`transit_and_open`）中并行执行，且使用 `detect_next` 目标时跳过冗余的 `transit`。放料的四段（`transit_back`、`drop_pose`、`capture_after_drop`、`park_at_capture`）单独用 `current_limits_drop_ma`（J2 放到 7500 mA），`next_transit` 用共享的 `current_limits_ma`；离物体 30 mm 以外的直线运动用 30%（夹住后先抬的 30 mm 用 20%），贴近物体的最后 30 mm 仍是 10%。`offset_tool_z_m` 把目标沿该位姿自身的工具 z 轴平移，负值即沿接近方向退回；准备位就是抓取位沿工具 z 轴退回 `prepare_distance_m`、姿态相同（当天 22 次成功识别，偏离该轴不超过 1e-8 m），所以快慢两段都在识别检查过的同一条直线上。`back_off_up`（失败后退回）为 10%，且不带电流保护（`MoveJNode`/`MoveLNode` 仅在 XML 显式绑定或填写 `current_limits_ma` 时才启用电流监控，不再隐式继承同名黑板键）。

步骤 5–7 任一步失败时，`Fallback` 执行 `back_off`：张开到 `required_opening_m`，直线回准备位，再用 `RememberAvoidPosition` 把这个物体的位置追加到 `failed_positions`，然后照常经过渡位回采集位，`CheckBool` 让这次尝试失败。直线回到准备位是安全的，因为下降走的就是这条线。回准备位的 `back_off_up` 被拒绝时每 1 s 重试一次，最多 60 次（约 1 分钟）：控制器碰撞急停后驱动会断线再重连，重连之前的运动都会被拒。电流保护取消下降后，驱动也会重建 SDK 连接，约 1.5 s 内拒绝新运动（日志 `arm r event channel is quarantined`，第 51、54、63、86、94 次实跑），此前每 5 s 重试一次，这里白等约 5 s。

找到目标之后，除了步骤 5–7 由 `back_off` 处理以外，任何运动失败（张开、过渡位、准备位、`back_off_up` 60 次都没成功、回过渡位、回采集位、去放料位、放料时张开、放料后回采集位）都置位 `policy_fault`，在 `stopped_on_motion_fault` 结束整棵树，不再去换视点。这时机械臂停在哪里不确定；2026-12-11 第 3 次实跑下降时撞到底座、驱动断线后，旧的树仍去换视点，每个视点的运动都被立即拒绝，白白转完所有尝试。

### 抓取循环（2026-12-17）

一次运行抓到料带为空（或故障、一个物体推拨 2 轮后仍抓不到、30 次上限）；拿着物体回到过渡位后，下一次识别（`detect_next`，`plan_start_joint_degrees` = 放料位姿，`holding_object=true`，不规划推拨）与放料并行，放料等拍照完成（`captured`）再走；有下一个目标时从放料位姿直接 `next_transit`（MoveJ，60 %，`current_limits_ma`）跳到它的过渡位，没有就 `park_at_capture`（MoveJ，60 %，`current_limits_drop_ma`）回 P 走原来的四视点搜索；`detect_next` 出错时放完料回 P 后以 `stopped_on_fault` 结束；`pick_series` 和 :8765 启动按钮现在每次都会清空整条料带；dry run 时每次识别都"找到"目标，会跑满 30 次。

每次 PickOne 开始时 `failed_positions` 重置为空，因此一个物体的回退记录不会屏蔽下一个物体（同一次 PickOne 的三次重试仍共享同一份列表）。

放料后等待 `detect_next` 拍照完成用 `Retry num_attempts="400"` 轮询 `CheckBool`，不加 `Delay` 节点：每次尝试一个执行器 tick；以默认 20 Hz 计，等待上限约 400 ÷ 20 = 20 s（早期版本有 `Delay delay_ms="50"`，`DelayNode` 第一个 tick 返回 RUNNING、到时后返回 SUCCESS，再由 `AlwaysFailure` 失败，每次尝试消耗 2–3 个 tick，实际上限约 40–60 s）。

30 次抓取到上限时 `Repeat` 成功退出，树随即置 `max_picks_reached=true`，日志里能区分上限退出（`max_picks_reached`）和料带为空退出（`belt_empty`）。之后若 `have_next=true`（`detect_next` 已经找到了下一个目标），仍需 `park_at_capture` 把手臂送回 P；`park_at_capture` 和 `capture_after_drop` 走同一条 P 点路径，但都是固定关节角（不经过识别路径检查）。

#### 卡住的物体推拨后再试（2026-12-18）

一个物体用完 3 次尝试（3 次抓取失败，或失败后搜索在所有视点都找不到可抓的）且没有故障时，`PickOne` 置 `object_stuck=true` 后失败；外层 `PickWithPush` 这时先推一次料堆，再完整地重跑一次 `PickOne`（3 次尝试、清空回避列表），最多 2 轮（用户决定）。只看"没有故障"：运动失败或过流、识别出错、拍照失败、推拨失败都照旧以故障结束，料带为空也照旧成功结束，不会推。

推拨每次都在 P 重新识别一次来规划（`detect_push_plan`，`plan_nudge=true`，回避列表还是这个物体的失败位置，所以规划器先推失败过的物体，原因 `failed_object`）：失败的抓取会在回退时碰动物体，之前的推拨计划可能已经过时。这次识别若直接找到可抓的目标就不推，直接重跑 `PickOne`；既没有目标也没有推拨计划时以 `stopped_no_push_plan` 结束。2 轮之后仍卡住时整棵树失败（不是料带为空）。

第 150 次实跑（2026-12-18）就是这种情况：两次 9 mm 抓取没夹住，回避列表屏蔽了它们，第三次尝试的三轮搜索都没有可抓的目标；最后一轮 P 点识别其实已经规划好推拨失败物体，但搜索轮数已用完，推拨没有执行，整次运行在只抓到 1 个物体后失败。

### 关节电流保护

2026-12-11 第 3 次实跑在下降时碰到了机械臂底座，最后由控制器自己的碰撞检测急停。树里现在也看电流：过渡位、准备位、步骤 5–7 的直线运动和推拨的各段运动都带 `current_limits_ma="{current_limits_ma}"`，运动进行中只要任一关节电流（`/r/joint_currents`，mA，取绝对值，约 30 Hz）持续 `current_sustain_sec`（树里设为 0.05 s，约两个采样）超过限值，就取消这次运动并以 overcurrent 失败。返回运动（`transit_back`、`capture_back`、`capture_after_search`、`nudge_from_capture`）从 2026-12-14 起也带保护，放料的 `drop_pose`、`capture_after_drop`、`park_at_capture` 也带（均用 `current_limits_drop_ma`）；抓取循环跳转 `next_transit` 带共享的 `current_limits_ma`；±15° 的换视角运动不带（它失败只会跳过该视角）。步骤 5–7 的超限按上面的 `back_off` 处理：直线抬回准备位、跳过这个物体、换下一个，不算故障；其他运动超限按运动故障停下。`back_off_up` 不带保护：刚因接触停下时关节还在受力，带保护会马上再次超限。

限值在树开头用 `SetBlackboard` 设一次：`3300,6000,7000,2500,3000,2500`。J2–J6 约为 SJD r 臂 2026-12-11/14 第 1–23 次实跑 428 次正常运动最高峰值（`1375,3739,4664,1287,1700,1234` mA）的 1.5–1.8 倍。之前用的是 `config/ros/policy_task.yaml` 中 `current_guard` 的 `4000,7000,8000,6000,7500,3000`、持续 0.2 s：2026-12-14 第 23 次实跑过渡位 MoveJ 中 r 小臂撞上单元中间的柱子，J1 电流 0.8 → 5.3 → 7.1 → 21.5 A 后保护才停下，r 控制器随后掉线，需要重新上电。用现在的限值和持续时间回放这段电流，会在 7.1 A 那个采样停下。每次真实运动结束都会记一条 `currents` 事件和日志，给出这次运动各关节的电流峰值（例如 `peak |current| mA 70,1448,9000,...`）。2026-12-17 提速后按第一批实跑（第 103–105 次）的峰值重新核对，规则是正常峰值超过限值 80% 的关节改为新峰值的 1.5 倍，不超过 4000,7000,8000,6000,7500,3000。只有 J1 超过：去放料位的 MoveJ 峰值 2191 mA，是原限值 2500 的 87%，所以 J1 改为 3300（2191 的 1.5 倍）；其余关节正常峰值都在限值的 78% 以下，不变。用 3300 回放第 23 次碰撞，仍在 7.1 A 那个采样停下（5.3 A 已超过 3300）。

朝带面去的直线运动（`descend_fast`、`descend`、`nudge_down_fast`、`nudge_down`、`nudge_push`）改用更紧的 `current_limits_belt_ma`：`2200,4000,4500,1500,2000,1500`（J5 在 2026-12-14 由 1500 放宽到 2000：持续时间缩到 0.05 s 后，第 13–23 次下降的 J5 正常峰值 1582 mA 会误停；J1 在 2026-12-25 由 1500 放宽到 2200：SJD 实跑 `nudge_push` J1 峰值达 1299 mA，已占 1500 的 86.6%，2200 约为其 1.7 倍且仍远低于 `current_limits_ma` 的 3300 mA）。取值是 SJD 2026-12-11 第 5–8 次完整抓取中这四段的最高正常峰值（`840,2686,3125,881,961,998` mA）的约 1.5 倍；其他运动的正常峰值高得多（过渡位 MoveJ 的 J3 可到约 4480 mA），仍用宽松限值。紧限值还没有遇到过真实碰撞；如果误停，只会抬起、跳过这个物体。采集位静止时 `r` 的电流约为 `-70,-1448,-1441,-239,0,92` mA。

整次尝试包在 `RetryUnlessFault num_attempts="3"` 里：抓取失败后重新拍照识别，跳过已失败的物体，最多 3 次。2026-12-10 在 SJD 上连续两次失败都落在同一个插头上（换了抓取位也一样），说明那个插头的位姿本身偏了，换别的插头比反复抓它更有用。`FindTarget` 搜索结束仍没有目标时会先置位 `policy_fault` 再回采集位，所以不再重试（换视点和推拨已经在搜索内部做过）。跳过半径 25 mm 是 pose6d 的默认值（`avoid_radius_m`），比相邻插头的中心距小。

新节点：

- **`MoveL`**：向 `/<arm>/execute_motion` 发 MOVEL，`pose` 为 `x,y,z,qw,qx,qy,qz`（与识别输出同格式），参考系为工作系 `cell`（各臂单位变换，即基座系）。等待、超时、取消和 halt 与 `MoveJ` 共用同一实现。
- **`MoveJ` / `MoveL` 的电流保护端口**：`current_limits_ma`（六个正数，mA，按绝对值比较；空 = 不保护）和 `current_sustain_sec`（默认 0.2）。保护触发时按超时的方式取消 goal，失败原因形如 `MoveL stopped on overcurrent: J3 9000 mA > 8000 mA for 0.2 s`。
- **`Delay`、`AlwaysFailure`、`SetBlackboard`**：vendored BehaviorTree 库里现成的节点，执行器从这次起注册它们；`back_off_up` 的等待重试和电流限值设定用到。
- **`GripperOpenTo`**：调用 `/<gripper>/percentage`，`percentage = opening_m / 0.0965`，截断到 [0, 1]。开口与百分比并非严格线性，但 0.25（24 mm）实测可用。
- **`GripperCloseCheck`**：调用 `/<gripper>/close`，应答 0.3 s 后读 `/<gripper>/position`，按窗口判断。接了 `object_width_m` 时窗口由物体宽度和压缩量算出，`min_position`/`max_position` 不再起作用；没接时仍用这两个固定值。`grasp_check` 服务会把提前停住误报为夹住，所以不用它。`max_squeeze_ratio`（默认 0 = 关闭）把压缩量上限再限制到物体宽度的这个比例；`require_torque`（默认 true）在 `/close` 应答以 `close: position` 开头时直接失败，不看读数。2026-12-11 第一次整棵树实跑：两次夹颈停在 7215、7241，按换算指间距约 14.7 mm、几乎没压缩，现场看到是下降时指尖蹭到插头、插头偏了，软指垫再一变形，没有夹正；这种情况仍判为没夹住。
- **`RememberAvoidPosition`**：把 `position`（`x,y,z`）追加到 `list` 指向的黑板键（`x,y,z;x,y,z`，键不存在视为空表）。`position` 为空（dry run）时不改动。`DetectPose6dTarget` 的 `avoid_positions` 读同一个键，放进 goal 的 `avoid_positions_m`；pose6d 对原点（基座系）落在任一点 `avoid_radius_m` 内的实例不做抓取筛选，原因记为「跳过：……之前抓取失败」。

- **`OBJECT_OUTSIDE_WORKSPACE`**：物体原点在 `workspace_m` 外的实例在抓取筛选前跳过，不参与推拨规划；没有可靠位姿的实例（位姿失败或 `within_group` 低于阈值）没有可信的原点，改用该实例深度点云（基座系）的逐轴中位点判断，原因文字为「物体点云中位点在工作区外（x=…）」，位姿相关字段保留；没有可用点云的实例不判断。工作区外的实例在所有结果（`ok`、`no_candidate`、`ik_unavailable`）里都不计入"看到物体"（`instance_count`）；若全部实例均在工作区外，结果为 `no_object`、`instance_count` 为 0（`belt_empty` 条件照常成立）（`selection_status` 为 `unavailable`，与 `AVOIDED` 相同）。背景：2026-12-17 已放进料箱的插头仍被当作带面插头送入筛选。料箱里的插头原点 z 约 −0.22 至 −0.24，低于 `workspace_m` 的 z 下界 −0.21，本来就在框外，以前只是没有按物体原点检查；现在由这项检查在筛选前排除。right_wrist 的 y 上限收紧到 0.08 是额外余量。

位置窗口只对这款插头标定过；换物体前先手动闭合几次，看夹住时停在哪里，再改 XML 里的 `min_position` / `max_position`。

在 :8765 的行为树菜单里选 `pose6d_pick.xml` 启动。执行器默认 `dry_run=true`，什么都不发；真机运行前确认 `r` 的夹爪是空的、带面上有插头，并且 `pose6d_perception` 和 GPU 服务都在运行。

## 没有可抓取时的自动策略

`pose6d_pick.xml`（2026-12-11 重写）在当前视点找不到抓取时不再直接结束，而是按以下顺序自动升级策略。

### 筛选方案（screening profiles）

每次 `DetectPose6dTarget` goal 携带 `screening_profiles="strict,relaxed"`，服务端按顺序依次尝试，第一个能生成抓取的方案命中即返回。

| 方案 | 变化 |
|---|---|
| `strict` | 使用配置的默认参数 |
| `relaxed` | 仅把 `grasp_collision.minimum_cluster_pixels` 从 3 放宽到 15（需要更多像素才算碰撞，更小的深度聚簇不计为障碍）；下压角仍为 40° |

以下参数在任何方案里都**不放宽**（配置加载时拒绝）：带面间隙 `support_clearance_m`（10 mm）、机械臂间距 / 工作区 / IK（`motion_plan`、`workspace_m`）、被压住检查（`cover_*`）、最小宽度 8 mm（`grasp_tables.min_width_m`）。

放宽效果：在 SJD `r` 臂 25 个识别记录（196 个可靠位姿的插头，2026-12-11）的离线重放中，`minimum_cluster_pixels` 从 3 改为 15 后，能生成至少一个抓取的插头数从 19 个增至 40 个。

同一次采集里，后一个方案复用前一个方案的计算（2026-12-16）：夹爪扫掠的深度测量（`gripper_sweep.measure_sweep`）按实例和抓取缓存，`relaxed` 只用新的 `minimum_cluster_pixels` / `minimum_observed_fraction` 重新判定，不再重做射线检测；IK（`ik.MemoIkPort`）和运动路径规划（`MotionPlanner.plan`）对相同问题直接返回上一次的答案。服务报错或超时的 IK 答案不缓存，下次重新调用。

### 筛选耗时

一次识别的耗时主要在“夹爪抓取筛选”这一段。2026-12-16 在 SJD 上重放 `r` 臂当天的 50 个识别记录（接真实 `/r/solve_ik` 服务，其中 35 个跑了 strict 和 relaxed 两遍），改动前后选中的实例、抓取、方案和每个实例的结论全部一致，筛选耗时：

| | 中位数 | P90 | 最长 |
|---|---|---|---|
| 改动前 | 8.1 s | 14.7 s | 21.7 s |
| 改动后 | 2.3 s | 4.0 s | 5.9 s |

改动内容：

- 夹爪扫掠检查：射线与盒子的求交改为逐轴、逐元素的 min/max，每条射线的倒数每次检查只算一次。每次检查约快 5 倍，结果逐位相同。
- `geometry.rigid()`：刚体变换校验每次识别调用约两万次，改为直接按 `np.isclose` 的公式计算，约快 5 倍，接受与拒绝的判定不变。
- `strict` 找不到抓取再试 `relaxed` 时，第二遍几乎不再耗时（见上一节）。

剩下的时间里，扫掠检查约 1 s，IK 和路径规划约 1.3 s（逐候选串行调用驱动）。

同一天下午料堆压在一起时，筛选又回到每次 3–7 s。性能剖析显示其中约 44% 花在机械臂间隙检查上：每条候选路径插值出几十到上百个关节姿态，每个姿态的每对胶囊体都用一次纯 Python 的线段距离计算，4 次识别共调用约 71 万次。现在 `path_clearance` 先对整条路径批量正解，再用 numpy 一次算出所有姿态、所有胶囊对的距离（栏杆和底座的采样距离也同样批量计算）。并列最小值仍取第一个，与逐个姿态检查的结果一致。用同一批 50 个识别记录（当天全部，接真实 `/r/solve_ik`）重放，选中的实例、抓取、方案和每个实例的结论 50/50 一致：

| | 识别筛选中位数 | P90 | 最长 | 其中路径规划中位数 |
|---|---|---|---|---|
| 逐姿态循环 | 2.97 s | 4.45 s | 5.50 s | 1.74 s |
| 批量计算 | 1.87 s | 2.98 s | 3.74 s | 0.57 s |

路径规划剩下的时间基本都是 IK 服务调用。`test_arm_clearance.py` 用随机姿态逐个比较批量结果与逐姿态的 `pose_clearance`（间隙差小于 1e-12 m，部件和障碍物名称相同），覆盖其他臂、未知臂立柱、固定立柱、栏杆和底座。离线重放工具：`python3 -m pose6d_perception.replay <记录目录>`（IK 一律按可达处理）。

### 推拨规划（nudge plan）

默认视点的 `DetectPose6dTarget` 以 `plan_nudge="true"` 发送 goal。服务端在返回 `no_candidate` 时同时规划一条推拨路径，写入 `nudge_*` 黑板端口，并把 `nudge_available` 置 `true`。`NudgePile` 推完后置 `nudge_executed=true`，叶子据此把这次推过的方向作为下一个 goal 的 `previous_nudge_direction`，确保下次推到不同方向；没推过的计划不影响下次的方向；每次成功找到抓取目标（`SUCCESS`）时清空该历史方向。2026-12-25 起，`min_turn_deg` 改为严格大于判定（允许恰好 `min_turn_deg` 如 45° 的转向，不再一次封杀 3/8 方向），且若排除了上次方向后所有候选均无解，服务端会自动放开 `previous_nudge_direction` 再试一次，避免因历史方向陷入死局。

**推什么**（2026-12-17 起，配置在 `config/ros/pose6d_perception.yaml` 的 `nudge:` 节），按顺序：

1. **失败过或被压住的实例**（`failed_object`，25 mm 内靠近某个失败位置；`covered_object`，被其他物体压住）：推这个实例本身，方向按下面的"方向排序"。
2. **摊开料堆**（`spread_pile`）：不先选实例，而是在带面上找夹爪能落下的空位，从料堆密的一侧把料堆边缘推到空的带面上（见下）。
3. 没有深度图或找不到空位时，退回到逐个实例推（`spread_pile`，实例按各自最好的方向排序）。

此前的做法是选邻居最多的实例，朝前方 100 mm 处一个探测点最空的方向推（`probe_m`）。在 SJD 的料堆里，这样往往是横着推，或推进料堆里（2026-12-17 第 86 次，推了三次仍无可抓目标）。用 12 个记录过推拨的场景回放：在料堆里，每个实例的 8 个方向中通常 7–8 个都因夹爪落点压到邻居而不可用，能用的只剩背向空地的一侧，所以光改方向排序推不出去。旧键 `probe_m` 现在加载时拒绝。

**料堆从深度图读出**：深度图中高出带面 `occupied_height_m`（8 mm）到 `occupied_height_m + above_m` 的像素（每隔一行一列取一个），只要与某个检测实例连通、且在图像上离它 30 mm 以内，就算料堆，没检测出来的插头也算在内。与检测实例不相连的东西（带面上方的机壳、侧栏、机器人自己的夹爪）不算料堆，但仍算障碍物。不加这条限制时，回放中机壳下沿被当成料堆，推拨方向指向了墙。

**摊开料堆的落点搜索**（`spread_candidates`）：对 8 个方向，在料堆周围按 2.5 mm 网格逐点检查（用积分图批量计算，12 个场景每个 0.05–0.2 s）。一个"落点 + 方向"要同时满足：

- **能落下**：闭合夹爪的落地范围（外扩 `start_margin_m`）内没有高出带面 `tip_clearance_m` 以上的深度点；
- **前面有料**：夹爪前面 `contact_m`（40 mm）内、指垫宽度范围里，料堆点多于 `contact_min_points`（60 个）。只算指垫宽度，因为用更宽的通道时，贴着料堆侧面推（只擦到边）也会被算进去；
- **后面有料**：落点身后沿推拨线 `spread_radius_m`（100 mm）长、两侧各 `corridor_half_width_m`（25 mm）宽的范围内，料堆点也多于 `contact_min_points`。只擦到料堆一角、身后没有料的落点不算摊开料堆；
- **去处是空的**：被推的料接下来要走的那段通道（`push_m + start_margin_m` 长，两侧各 `corridor_half_width_m`）里，所有障碍物点（含机壳、侧栏）不超过 `corridor_max_points`（30 个，约 70 mm² 的深度噪声），而且通道末端在图像内能看到（离图像边缘 20 px 以上，且有有效深度）；
- **在工作区内**：起点、终点和通道末端都在 `workspace_m` 收缩 `margin_m` 的盒内；不与上次推拨方向夹角小于 `min_turn_deg`。

满足条件的按身后料堆点数从多到少排序，再按前面料堆点数排序；同一方向、起点相距 2 cm 以内的只保留最好的一个。然后依次用 IK 和间隙检查规划，最多 `max_plans` 次。

**方向排序**（失败过或被压住的实例、以及退回时逐个实例推用）：8 个方向中，先去掉与上次夹角小于 `min_turn_deg`、夹爪或被推实例中心落点（沿推拨方向移动 `push_m`）出工作区、以及通道末端不可见的方向，其余依次按：通道（推拨线两侧各 `corridor_half_width_m`，实例中心前方 `push_m + max_reach_m`）内深度障碍物点不超过 `corridor_max_points` 的优先；**落点离工作区 XY 边界至少 60 mm 的向内方向优先**（2026-12-25 起，`spread_candidates` 同步生效，避免连续推料把插头推到传送带边缘死角）；身后 `spread_radius_m` 内料堆越多越好（近处权重高）；通道内空得越远越好。

在 12 个记录过推拨的 SJD 场景上回放（IK 一律按可达）：5 个场景有被压住的实例，仍推它本身（方向按新排序）；4 个场景找到落点，从料堆边缘往外推到空带面上；3 个场景找不到同时满足条件的落点，退回逐个实例推。原来的推拨大多指向料堆内部或沿着料堆。

**推拨运动**：夹爪全闭（`opening_m=0.001`，宽面朝前，要求 `gripper.closing_axis: y`，否则配置加载时拒绝）；从起点上方 150 mm 下到指尖离带面 15 mm；直推 80 mm（`push_m`，2026-12-17 前为 60 mm；2026-12-25 起若 80 mm 在边缘处 IK 无解，自动降级尝试 50 mm 短推程）；直线回原高度。推拨路径规划调用 `MotionPlanner.plan_waypoints(..., transit_lift_m=0.0)`，直接以 `above`（已高出带面 195 mm）作为过渡位，不再叠加 `motion_plan.transit_lift_m`（150 mm），避免传送带边缘因双重抬升（345 mm）触发 `TRANSIT_IK_UNREACHABLE`。

速度（2026-12-25 起，实测从侧视角回 P 完成一次推拨约 10.9–11.5 s；此前 2026-12-17 版约 17–20 s，最早全程 5% 版约 27 s）：`nudge_from_capture` 与 `close_for_nudge` 在 `Parallel`（`nudge_prepare_and_close`）中并行执行；`nudge_transit`（即 `above`，省去冗余的 `nudge_above` 与 `nudge_transit_back`，`plan_waypoints` 直接校验 `up → capture` 臂间距）与 `nudge_from_capture` 为 40%；`nudge_down_fast` 以 30% 下降到起点上方 30 mm（`offset_tool_z_m="-0.03"`，推拨姿态的 TCP z 竖直向下），`nudge_down` 以 10% 走完最后 30 mm，`nudge_push` 以 15% 直推，`nudge_up` 30%。三段带面附近的运动都用更紧的 `current_limits_belt_ma`。整条路径经完整 IK 求解和臂间距检查（`motion_plan`）及工作区盒边界收缩 20 mm（`nudge.margin_m`）。

**起点离开目标**：起点在目标中心后方（沿推拨方向的反方向）的距离按目标和方向逐个计算 = 目标自身分割点云在该方向后方伸出的最远距离 + 闭合夹爪沿推拨方向厚度的一半（闭合间隙 1 mm 加一根手指厚 `gripper.finger_thickness_m`，即 12.5 mm）+ `start_margin_m`（5 mm）。只算离目标中心 `max_reach_m`（45 mm）以内的点：被压住的目标，分割掩码里也包含压在它上面的插头，若把那些点也算进去，起点会退到压着它的插头后面，推完还碰不到目标（2026-12-10 的 SJD 场景 062319 曾算出 100 mm）。40 mm 的插头约为 20 + 12.5 + 5 ≈ 38 mm。夹爪共走 `start_margin_m` + `push_m`（85 mm）：先走 `start_margin_m` 碰到目标，再把它推动 `push_m`（80 mm）。（此前固定 30 mm，手指常落在目标自身边沿或后面的邻居上；旧键 `behind_m` 现在加载时拒绝。）

**落点检查**：在起点处，闭合夹爪的落地范围为 指垫宽（`GripperModel.pad_width_m`，23 mm）× 闭合厚度（25 mm）。以下任一情况跳过这个方向（不计入 `max_plans`）：其他检测实例的任一点落在该范围外扩 `start_margin_m` 之内；或任一深度点（近于 `grasp_collision.self_view_max_depth_m` 的像素除外）落在该范围内，且高出带面 `tip_clearance_m` 到 `tip_clearance_m + above_m` 之间（即指尖从上方下降到推拨高度经过的柱体）——没被分割出来的物体也会挡住。在 5 个 SJD 乱堆识别记录（r、l，2026-12-11）上，每个场景仍有 6–13 个方向通过。

**带面平面**：用整帧（去掉所有实例掩码及其邻域、近于 `self_view_max_depth_m` 的像素）拟合一个平面；与竖直方向夹角超过 5° 时不推拨（在离目标约 10 cm 处 5° 约等于 9 mm，与实测高度误差相当；r 的一个记录为 5.2°，该场景不推拨）；对每个目标还要用与管线相同的 `supports()` 检查这个平面确实在目标下方（目标掩码中位高度在平面上方 −10–80 mm），否则换下一个目标。指尖高度取闭合夹爪在推拨起点和终点覆盖范围内带面的最高点，再加 `tip_clearance_m`（15 mm）；TCP 比指尖高 `motion_plan.gripper.tip_beyond_tcp_m`（30 mm）。2026-12-16 之前这个差值取固定的 `gripper.length_m` 0.261 减 TCP z：`r` 的 TCP 从 0.231 调到 0.200 后差值变成 61 mm，推拨整体高了 31 mm，SJD 第 51 次实抓的推拨从料堆上方空推过去。

相关配置键均在 `config/ros/pose6d_perception.yaml` 的 `nudge:` 节：`start_margin_m`、`max_reach_m`、`push_m`、`above_m`、`tip_clearance_m`、`cluster_radius_m`、`margin_m`、`directions`、`min_turn_deg`、`spread_radius_m`、`corridor_half_width_m`、`corridor_max_points`、`occupied_height_m`、`contact_m`、`contact_min_points`、`max_plans`。

### 升级链流程

`FindTarget` 子树（`Retry` 最多 3 轮）：

```
每轮：
  1. 若上轮规划了推拨 (nudge_available=true)：执行 NudgePile
  2. 视点 Fallback（依次尝试，只要一个找到抓取就跳出）：
     a. 正上方 P  40.35,29.55,98.97,-4.26,50.20,-118.80（plan_nudge=true）
     b. 之前的采集位 25.99,28.98,105.06,5.48,38.98,-13.19
     c. 左视点  40.99,28.98,105.06,5.48,38.98,-13.19（J1 +15°，待实测替换）
     d. 右视点  10.99,28.98,105.06,5.48,38.98,-13.19（J1 −15°，待实测替换）
     每个视点先试 strict，再试 relaxed；任一方案命中即该视点成功
```

每轮最多 4 次识别。第 60–113 次实跑中，旧采集位（现为视点 b）共拍了 77 次，找到目标 34 次；正上方 P 预期覆盖料堆更完整、补足剩余位置的缺口——这只是一次测试识别的结果，有待实跑确认（对比旧采集位的 34/77）。

每个视点被 `CheckBool key="policy_fault" expected="false"` 守护：一旦发生硬失败（见下文），后续视点和轮次全部跳过。

**一轮全空即停**（2026-12-17）：一轮的 4 个视点都实际跑了识别、都没见到物体且没有硬失败时（`mark_empty_round`），置 `empty_round=true`，下一轮一开始就失败，搜索直接进入 `nothing_to_pick` 并判为 `belt_empty`。此前空带也要看满 3 轮，第 137 次实跑在空带上用了 30 s，其中约 20 s 是后两轮重复看同一条空带；现在约 10 s。前一轮见到过物体（只是没有可抓候选）时照常进入下一轮。

**所有轮次都未找到抓取**（`nothing_to_pick`）：先判定结束原因并置位 `policy_fault`，再回采集位（推拨失败后不回），所以回采集位的 MoveJ 失败也不会让 `RetryUnlessFault` 重新开始搜索：

- **`belt_empty`**（**SUCCESS**）：最后一轮（即第一个全空的轮次）4 个视点都实际跑了识别且都没见到物体（`seen_default`、`seen_previous`、`seen_left`、`seen_right` 都为 `false`），没有硬失败，并且已回到采集位。`seen_*` 每轮开始置 `true`，只有真正运行的识别（开始时写 `objects_seen=false`）才能把它清掉；视点 MoveJ 失败的视点算"见到了物体"，不会误报空带。
- **`no_graspable_object`**（FAILURE）：见到了物体但所有轮次都没有可抓候选，已回到采集位。
- **`stopped_on_fault`**（FAILURE）：搜索中发生了硬失败（识别硬错误，或推拨运动失败——此时臂停在原处，不回采集位）。回采集位的 MoveJ 本身失败时撤销 `belt_empty`，同样以 FAILURE 结束（节点名 `capture_move_failed`），因为臂不在采集位。

**最大检测次数**：3 轮 × 4 视点 = 12 次。每次拾取尝试最多 2 次推拨（第 2、3 轮各一次），`nudge_available` 在每次尝试开始时重置。

### 停止条件（policy_fault）

以下情况立即停止（`policy_fault=true`），后续视点和重试均跳过：

- `DetectPose6dTarget` 返回硬失败：服务不可用、超时、视觉 / 标定 / 工具 / IK 错误。
- `NudgePile` 中任一运动节点失败（臂通常已被控制器隔离）。推拨失败时 `nudge_failed=true`，`nothing_to_pick` 跳过回采集位的 MoveJ，以 `stopped_on_fault` 结束——臂停在推拨中途，须人工确认后再运行。

`no_object` 和 `no_candidate` 是正常的"扫了一圈没找到"，不设此位。

## 配置

配置文件 `config/ros/pose6d_perception.yaml`，各节说明如下：

**`default_profile`**：默认相机 profile（`right_wrist`），也是 `/pose6d.html` 下拉框的默认臂。

**`served_profiles`**：一个 `pose6d_perception` 节点同时服务的 profile（当前 `[right_wrist, left_wrist]`，即右臂和左臂）。goal 按 `arm_id` 选用对应 profile 的相机、关节话题、`/<arm>/coordinates/state` 工具检查和 `/<arm>/solve_ik`；识别仍一次只跑一个（两臂共用 YOLO / SAM2 / WAPR 服务），另一臂的 goal 在此期间会被拒绝。必须包含 `default_profile`，每只臂最多一个 profile；省略时只服务 `default_profile`。每个 profile 的手眼标定独立检查，某只臂未标定只影响该臂的 goal（`calibration_unavailable`）。

**`profiles`**：腕部相机 profile。每个 profile 包含 RGB/深度话题名称、坐标系名称、关节话题、`flange_frame`（法兰坐标系）、`calibration`（`camera_extrinsics.yaml` 中的 calibration key）、`workspace_m` 和可选的 `drop_joint_degrees`。

`drop_joint_degrees`：可选，六个关节角（度），须在 `ik.joint_limits_degrees` 内；放料位。配置后识别结果里带回这个值（`ok` result `drop_joint_degrees`），行为树叶子用它执行放料动作；同时把「过渡位 → 放料位 → 采集位」的返回路径也纳入臂间距检查。

`workspace_m` 是该臂的工作区 AABB，`[[xmin,ymin,zmin],[xmax,ymax,zmax]]`，在该 profile 的 `base_frame` 下，单位 m，必填。准备位 TCP 和张开的夹爪本体（半径 = `max_opening_m / 2 + finger_thickness_m`，再加 `collision_margin_m`）都必须在盒内，否则该抓取位以 `PREPARE_WORKSPACE_INVALID` 淘汰。左右臂的传送带在各自基座系的两侧（右臂在 −y，左臂在 +y），所以每臂一个盒子：右臂向 −y 放宽到 −0.33，左臂向 +y 放宽到 +0.35，两臂 z 下界都是 −0.21（插头中心约在 z −0.18 至 −0.19）。这些值由 2026-12-08 SJD 实测识别结果推出，尚未用 TCP 实际点测传送带四角，现场改动前应先点测。right_wrist y 上限 2026-12-17 由 0.213348 收紧至 0.08（导轨中线）；深度剖面：带面 y < 0.07、导轨 0.07–0.09、料箱从 0.09 起，箱底 z 约 −0.22 至 −0.24。旧的全局 `grasp_target.workspace_m` 已删除；配置（包括 `pose6d_perception.local.yaml`）里仍有它时节点拒绝启动，以免它被静默忽略。

### 运动路径检查 (motion_plan)

**`motion_plan`**：识别返回的不只是准备位和抓取位，而是一条检查过的路径：

```text
采集位 --MoveJ--> 过渡位 --MoveJ--> 准备位 --MoveL--> 抓取位
```

2026-12-09 SJD 上 `l` 臂从采集位直接 `MoveJ` 到准备位，腕部相机撞上了停着的 `r` 臂夹爪：之前的筛选只看深度图里的夹爪通道，不看其他机械臂和整条摆动路径。现在每个候选在接受前都要通过下面三步，不通过就淘汰并继续检查下一个候选：

1. **直线接近**：在准备位到抓取位的直线上取 `approach_steps` 个点，逐点 `/solve_ik`，每点的种子是上一点的解。相邻两解任一关节变化超过 `approach_max_joint_step_deg` 视为换了 IK 分支（`APPROACH_BRANCH_JUMP`）；无解为 `APPROACH_IK_UNREACHABLE`；准备位与抓取位姿态不同为 `APPROACH_NOT_LINEAR`。链的终点作为返回的 `grasp_joint_degrees`，所以抓取位与准备位在同一分支上。同一条接近链上 J5 必须离 0° 至少 `wrist_singularity_margin_deg`（默认 10°），相邻两解之间 J5 变号也算经过 0°，否则淘汰（`APPROACH_WRIST_SINGULARITY`，消息为「直线接近经过腕部奇异点（J5 接近 0°）」）。J5 = 0° 是 RM65 的腕部奇异点：末端要走直线，J4、J6 就得快速反向转动，控制器会自己判定轨迹失败并停下（控制器的避奇异模式是关的）。2026-12-16 SJD `r` 臂第 63、64 次实抓就是这样：J5 从 21.0° 到 3.2°、从 16.9° 到 −2.8°，控制器分别在抬起和下降时终止；第 64 次停在 J5 ≈ 0° 附近，退回又连续被拒 8 次。当天 20 次成功识别里离 0° 最近的其余目标是 13°。推拨路径的每段直线（`WAYPOINT_WRIST_SINGULARITY`）做同样的检查。
2. **过渡位**：准备位 TCP 沿 BASE +z 抬高 `transit_lift_m`（0.15 m），种子为准备位解；无解为 `TRANSIT_IK_UNREACHABLE`。从采集位到过渡位的大幅摆动因此发生在工作面上方。
3. **机械臂间隙**：沿「采集位 → 过渡位 → 准备位 → 接近链」的关节插值（每个关节每步不超过 `path_step_deg`），用 `dh` 正解出本臂的胶囊体（底座、大臂、小臂、腕部、夹爪到指尖 0.242 m、腕部相机球），与其他臂的胶囊体求最小距离。其他臂用节点订阅的 `/<arm>/joint_states`（不超过 `maximum_arm_state_age_sec`）；没有关节状态的臂当作基座上的立柱（`unknown_arm_column`）。`ignore_arms` 里的臂完全不参与检查（既不按关节状态，也不按立柱）：中间的 `m` 臂不上电、不使用（2026-12-10 决定），它的立柱曾挡掉 r 臂朝单元中间的全部抓取，所以配置为 `ignore_arms: [m]`。注意 `m` 仍装在原位，被忽略后检查不再保护它。间隙小于 `minimum_clearance_m` 淘汰为 `ARM_PATH_COLLISION`，消息写明哪个部件碰到哪只臂的哪个部件，例如「路径上腕部相机碰到 r 臂夹爪」。配置了 `profiles.<name>.drop_joint_degrees` 时，检查路径延伸到「过渡位 → 放料位 → 采集位」：走不通的候选以 `ARM_PATH_COLLISION`（`return_path: true`）淘汰，结果里带回 `drop_joint_degrees`，树直接用它。

**电子围栏 `fences`**：world 系（`layout_file` 的坐标系）中的禁入长方体，每个写 `name`、`min_m`、`max_m`。本臂除底座立柱外的所有胶囊体（大臂、小臂、腕部、夹爪、腕部相机）整条路径上都要与围栏保持 `minimum_clearance_m`，否则以 `ARM_PATH_COLLISION` 淘汰，消息如「路径上小臂碰到电子围栏 rail」。2026-12-10 `l` 臂从采集位 `MoveJ` 到过渡位时（J1 从 +12° 转到 −42°）撞上两臂中间的栏杆，当时的模型里没有它；`rail` 目前是偏大的临时估计，连 12-09 成功的那条路径也会被它拦下，实测接触点后再缩小。

**固定立柱 `columns`**：每个写 `name`、`arm`（`layout_file` 里的臂名）、`radius_m`、`height_m`，表示立在该臂基座位置、沿 world +z 向上的竖直圆柱。它和臂的状态无关，臂在 `ignore_arms` 里也照样检查，本臂所有胶囊体都要与它保持 `minimum_clearance_m`，否则以 `ARM_PATH_COLLISION` 淘汰，障碍名为 `column.<name>`。2026-12-14 第 23 次实跑 r 臂从采集位 `MoveJ` 到过渡位（J1 26° → 83°）时，小臂在 J1 约 66° 处撞上单元中间的柱子（m 臂基座处）：`ignore_arms: [m]` 把那里清空了，规划算出的间隙是 28 mm。现在配置 `middle`：`arm: m`、半径 0.06 m（由接触时小臂表面离 m 基座轴线约 66–69 mm 估出，加上 `minimum_clearance_m` 后手臂离轴线至少 80 mm）、高 0.9 m（未实测，覆盖手臂可达高度）。用 2026-12-12/14 选中的 24 条 r 路径回放：除第 23 次那条外还会再淘汰 2 条（算出 2 mm 和 16 mm），采集位离柱子 53 mm；l 臂 12-09 成功的路径离柱子 76 mm。

臂的基座位姿取 `layout_file`（`three_robots.yaml`）。该文件的 `pedestal` 底座块是绘图用的近似值，SJD 上成功的那次抓取里腕部相机在它里面，所以默认 `check_pedestal: false`。从调试包重放的识别没有其他臂的关节状态，不做这项检查，结果里 `motion_checked=false`，`message` 结尾写 `arm path NOT checked`。

胶囊半径刻意偏粗（几厘米），`minimum_clearance_m` 是额外余量。这项检查只针对机械臂之间；带面、料箱和物体仍由夹爪通道和指尖检查负责。

**`capture`**：采集帧准入条件：RGB-D 时间差（`maximum_pair_skew_sec`）、帧龄（`maximum_capture_age_sec`）、关节静止时间（`settle_sec`）、关节速度上限（`maximum_joint_velocity_rad_sec`）。

彩色和深度驱动给同一帧打相同的时间戳，但深度帧发布得更晚（SJD 的 Orbbec 腕部相机实测会晚一帧以上，即超过 33 ms），所以最新的彩色帧通常还没有对应的深度帧。采集时从最新的彩色帧往前找，取第一个满足以下条件的：深度图和两路 CameraInfo 都已到达、时间差在 `maximum_pair_skew_sec` 内、且不早于 goal 开始时刻。实测通常往前退一帧。若所有缓存的彩色帧都配不上，按最新那一帧的原因（如 `RGB-D/CameraInfo timestamps are not paired`）继续等待，直到超时返回 `capture_failed`。不要用调大 `maximum_pair_skew_sec` 来绕过：手臂刚停时，跨帧配对可能把两个不同位置的图像拼在一起。

**`vision`**：三个视觉服务的 WebSocket URI（`pose_ws_uri` / `yolo_ws_uri` / `sam2_ws_uri`）、连接超时、推理超时，以及各服务的模型 SHA-256 校验值（握手时验证）。

**`wapr_reliability`**：`minimum_within_group`——WAPR within-group 分数阈值，低于此值的位姿直接舍弃。

**`grasp_selection`**：`maximum_down_angle_deg`——允许夹爪接近方向与重力方向的最大夹角；`preferred_down_angle_deg`（20°）——跨物体选择时，只要有物体的抓取离竖直不超过这个角度，就只在这些物体里按”最高者优先”挑，更斜（到 `maximum_down_angle_deg` 为止）的抓取只作后备。2026-12-17 起由用户决定加入：SJD 第 133 次实跑，最高的插头只剩 39° 的 14 mm 颈部抓取，而低 16 mm 的另一个插头有 1° 的 40 mm 抓取；按旧规则选了 39° 的那个，提起时 `r` 的手腕撞到自己的底座立柱（J3 10.7 A，电流保护停下）。离线重放当天 46 次识别：11 次换了物体，所选抓取的倾角中位数从 13.1° 降到 6.4°，超过 20° 的从 19 次降到 8 次；`joint_travel_weights`——IK 解加权关节行程（选夹爪朝向和平局时用于排序）；`held_object_exclusion_m`（默认 0.08 m，须 > 0）——抓取循环中拍照时夹爪正拿着上一个物体；原点距拍照时夹爪中心（工具 TCP 位置，由手眼标定 `T_flange_color` 推出）不超过此距离的实例以 `HELD_OBJECT` 跳过，不做抓取筛选。

**`grasp_collision`**：夹爪接近通道碰撞检查参数：通道起止距离（`start_distance_m` / `end_distance_m`）、深度容差（`depth_tolerance_m`）、最小聚簇像素数（`minimum_cluster_pixels`）等；通道直径 = 张开的夹爪跨度（`max_opening_m + 2 × finger_thickness_m`）。

**`gripper`**：二指夹爪几何。`max_opening_m`（最大开口）、`finger_depth_m`（指尖能伸到接触面以下多深）、`finger_thickness_m`、`clearance_m`（每侧余量）、`closing_axis`（夹爪沿 TCP 哪个轴闭合：`x` 或 `y`）。默认值取自 `end_effectors.yaml` 的 AG2F90-C 模型（手指在夹爪基座 ±Y，法兰上 rpy 为 0，所以闭合轴为 TCP Y），**需按现场实际夹爪测量修正**。

**`grasp_target`**：`tool_name`（必须是控制器的当前工具，默认 `tcpgrip`）、`T_grasp_tcp`（抓取中心相对 TCP 的变换，默认恒等）、`prepare_distance_m`（准备位沿外法向的距离）、`grasp_depth_m`（抓取位 TCP 在接触面以下的深度）、`collision_margin_m`（工作区检查的余量）。工作区不在这里，按臂配在 `profiles.<name>.workspace_m`。

**抓取位怎么算**：每个标注接触区（`center_obj` + 外法向 `normal_obj`）生成一个抓取位。夹爪沿内法向接近；在垂直于法向的平面内每 5° 试一个方向，取网格在"接触面到指深"这一层里跨度最小的方向作为闭合方向，跨度即 `object_width_m`；`object_width_m + 2 × clearance_m` 大于 `max_opening_m` 时淘汰。二指夹爪绕接近轴转 180° 等效，所以只试 0° 和 180° 两种朝向，取准备位加权关节行程小的那个。

已启用抓取表的物体从表里直接筛选抓取位（不再逐角度搜索闭合方向），详见 [6D 抓取表](./pose6d-grasp-tables)。接触圆盘是回落路径：抓取表不可用或未启用时才使用。`models:` 注册表中的条目可以在 `:8765/pose6d-models.html` 上生成、人工标注并启用抓取表；通过网页上传的物体以 `<POSE6D_MODEL_DIR>/<id>/model.json` 注册，节点启动时自动读取。配置文件条目优先，同 ID 不会被上传目录覆盖。

**`ik`**：`service_timeout_sec`（每次 IK 调用的超时，同时受 goal 剩余时间限制）、`joint_limits_degrees`（逐关节角度范围：`/solve_ik` 返回的解超出范围即判为不可达）。

**IK 备用种子**：睿尔曼 SDK 的 IK 是局部求解，从一个种子出发只会收敛到附近的分支；目标其实能以另一种臂形、在关节范围内到达时，它也可能报无解或给出超限解。抓取表的抓取位和准备位 IK 先用采集时关节角做种子，无解或超限时再依次试 4 个备用种子：J1 转向目标（RM65 的 J1 = 0 指向基座 −x，所以 J1 = atan2(y, x) + 180°），其余关节同采集位；J1 转向目标加带面上真实抓取用过的臂形（J2–J5 = 55°、115°、0°、10°）；同一臂形的腕部翻转；采集位只把 J6 转半圈。所有在关节范围内的解里取加权关节行程（`joint_travel_weights`）最小的。服务不可用时立即停止，不再试其他种子。2026-12-10 SJD r 臂一堆插头的场景回放中，一个插头不碰邻居的 14 个抓取，多种子离线 IK 在关节范围内解出 13 个，而现场单种子在前几个就报准备位 IK 无解。运动路径检查（过渡位和直线接近链）不用备用种子：它逐点用上一点的解做种子，靠这个判断是否换了 IK 分支。

**`debug`**：识别记录。`enabled`（默认开）时每次 goal 结束都写一份记录；`output_subdirectory`（默认 `pose6d`，位于 `$REALMAN_LOG_ROOT` 下）；`keep_runs`（只保留最近多少次，默认 50）。

**`default_object_id` / `models`**：`models` 注册表每条包含 `mesh_dir`（相对于 `POSE6D_MODEL_ROOT`）、`mesh_file`、`annotation_file`、`annotation_object_id`、`grasp_enabled`，可选 `mesh_scale_to_m`（网格单位不是米时设置，如毫米网格设 `0.001`）。节点启动时读取 OBJ 顶点，标注中心落在网格包围盒（外扩 5 mm）之外即拒绝启动，以免单位错误。

## 启动与验证

启动感知服务（需先确认三个 GPU 视觉服务已运行）：

```
docker compose --profile pose6d up -d pose6d_perception
```

只读验证（不运动）——发一次 goal 并查看日志：

```
ros2 action send_goal /pose6d_perception/detect_grasp_target \
  realman_msgs/action/DetectGraspTarget \
  "{arm_id: r, object_id: '', timeout_sec: 60}" --feedback
```

## 监控网页 /pose6d.html

`:8765` 控制界面顶栏的「6DoF 识别」按钮打开 `/pose6d.html`。这个页面只用来观察和测试，不会让机械臂运动。页面只在两种情况下有新数据：单独调试识别模块（用下方「执行一次识别」），或行为树运行到 `DetectPose6dTarget`；其余时间只能翻看历史识别记录。

| 面板 | 内容 | 数据来源 |
| --- | --- | --- |
| 行为树运行 | 当前树及各节点状态；`DetectPose6dTarget`（以及名称含 pose6d/grasp 的节点）被单独列出并高亮 | WS `bt_runtime` |
| 识别流水线 | 采集 → YOLO+SAM2 → WAPR 位姿 → 夹爪抓取筛选 → 选择抓取，每段耗时和最终 reason | WS `pose6d_event` |
| 执行一次识别 | 选臂（只列 `served_profiles` 的臂）、物体、超时，发一次 `DetectGraspTarget` goal（只做感知） | WS 命令 `detect_pose6d` |
| 识别画面 | 6D 位姿与抓取、YOLO 检测、SAM 分割、深度、原图五张叠加图 | 识别记录 |
| 生成的抓取位置 | 预备点/抓取点 TCP 的位置（mm，`<arm>/base_link`）、四元数、关节角，物体宽度，WAPR 得分，夹爪朝向，候选数 | 识别记录 `report.json` |
| 实例明细 | 每个实例的类别、置信度、掩码与有效深度像素、位姿状态、within-group / 阈值、候选数、淘汰原因 | 识别记录 `report.json` |
| 识别记录 | 最近 `keep_runs` 次识别，点击切换 | `GET /api/pose6d/runs` |

「6D 位姿与抓取」图例：粗坐标轴为可靠位姿，细坐标轴为未通过 within-group 阈值的位姿；灰点为候选抓取点，红点为选中的抓取 TCP，紫线为夹爪闭合方向（长度为物体宽度），黄箭头从预备点指向抓取点。

识别失败时，「识别流水线」里的原因按实例、抓取位逐行列出（「生成的抓取位置」只提示未生成，不重复原因），每行前的色块与实例颜色一致。鼠标悬停在某行或实例明细的某一行上，识别画面会用 YOLO 框圈出该实例并压暗其余区域，同一实例的所有行一起高亮；框坐标来自 `report.json` 的 `instances[].bbox` 和 `image_size`。同时图上角会放大显示该实例的每个标注抓取位（编号圆点 = 接触点，短线 = 外法线），下方列出编号对应的抓取位和结论（选中、可行候选、淘汰原因，或位姿不可靠未筛选）；悬停的原因行指向哪个抓取位，就突出哪个。

行为树里的 `DetectPose6dTarget` 和网页上的测试按钮走同一个 Action，所以两种来源的识别都会出现在流水线和识别记录里。

### 识别记录

每次 goal 结束（无论成败），节点在 `$REALMAN_LOG_ROOT/pose6d/<run_id>/` 写一份记录。`run_id` 形如 `20261207T055853_788Z-0d0d0d0d`（UTC 时间 + 随机后缀），按名字排序就是时间顺序。

| 文件 | 内容 |
| --- | --- |
| `report.json` | 运行信息（臂、物体、各阶段 `elapsed_sec`/`duration_sec`、总耗时）、`outcome`（与 Action Result 同字段）、`instances`（每个有位姿的实例带 `grasps`：每个标注抓取位的 `pixel`、`normal_tip_pixel`、`status` = selected/candidate/rejected/unscreened 及淘汰 `reason`）、`grasp`、`T_base_camera`；最后写入，存在即表示记录完整 |
| `rgb.jpg` | 采集到的原图 |
| `yolo.jpg` | YOLO 检测框、类别和置信度 |
| `sam.jpg` | SAM2 掩码，颜色与实例明细里的色块一致 |
| `pose.jpg` | WAPR 位姿坐标轴、可靠位姿的全部标注抓取位（灰点 = 候选，空心圈 = 淘汰，短线 = 外法线）、选中的抓取点、预备点和夹爪闭合线 |
| `depth.jpg` | 伪彩色深度 |

采集前就失败的识别只有 `report.json`，网页上对应的图片标签会变灰。

### 接口

| 接口 | 说明 |
| --- | --- |
| 话题 `/pose6d_perception/events`（`std_msgs/String`，JSON） | `pose6d_stage`：`run_id`、`stage`（`start`/`capture`/`segment`/`pose`/`screen`/`select`）、`elapsed_sec`；`pose6d_result`：`run_id`、`bundle`、`reason`、`message`、`duration_sec`、`instance_count`、`candidate_count` |
| WS 命令 `detect_pose6d` | `{arm_id, object_id, timeout_sec}`，`timeout_sec` 默认 20、上限 120；结果以 `pose6d_detect_result` 返回，Action 不可用时返回错误码 `pose6d_unavailable` |
| `GET /api/pose6d/config` | 页面下拉框用的臂（`arms` = `served_profiles` 的臂，`default_arm` = `default_profile` 的臂）、物体、工具名和记录设置，来自 `config/ros/pose6d_perception.yaml` |
| `GET /api/pose6d/runs?limit=N` | 最近的识别记录摘要，最新在前 |
| `GET /api/pose6d/runs/<run_id>/<文件>` | 只允许上表里的六个文件名 |

页面要有内容，需要 `pose6d_perception` 节点、三个 GPU 视觉服务和腕部深度流都在运行。

## 限制

- **碰撞检查覆盖范围有限**：夹爪接近通道只看接触点外法向 10–100 mm、直径为张开夹爪跨度的深度通道，基于采集帧点云；手指在接触面以下、物体两侧的空间和整臂运动路径都不检查。
- **闭合方向只看网格几何**：取指深范围内跨度最小的方向，不考虑摩擦、重心和抓取稳定性；需要特定抓法的物体以后应改用专门的夹爪抓取标注。
- **识别成功不保证位姿准确**：WAPR 估计有误差，物体反光或遮挡时误差更大；识别通过只代表流程完整，不代表可以直接执行抓取。
- **IK 耗时**：逐候选串行调用 `/<arm>/solve_ik`（SJD 上单次约 2 ms）；单种子无解时每个位姿最多再调 4 次，运动路径规划每个候选还要约 10 次。同一次识别里相同的 IK 问题只问一次（`MemoIkPort`），但不同候选之间仍是串行调用。
