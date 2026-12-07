---
title: 6D 位姿识别
description: 腕部 RGB-D 6D 位姿识别服务：DetectSuctionTarget action、行为树叶子 DetectPose6dTarget、配置、前提条件与限制。
---

# 6D 位姿识别

`pose6d_perception` 节点提供腕部 RGB-D 6D 位姿识别能力：采集一帧彩色与深度图像，经 YOLO + SAM2 实例分割、WAPR 位姿估计，筛选出最优吸取候选，以 `realman_msgs/action/DetectSuctionTarget` 返回结果。

节点**只负责识别**，不运动、不控制吸气。准备位和接触位的 MoveL/MoveJ、吸气控制、真空验证均不在本次范围；识别结果通过黑板传给后续运动叶节点。

设计依据与评审记录见 [`2026-12-03-pose6d-perception-bt-design.md`](https://github.com/QingTianRobot/realman_pi/blob/main/docs/superpowers/specs/2026-12-03-pose6d-perception-bt-design.md)。

## 数据流

```text
DetectPose6dTarget (C++ BT 叶子, realman_bt)
   │ realman_msgs/action/DetectSuctionTarget
   ▼
pose6d_perception (Python ROS 节点, 新包)
   ├─ 冻结观测：RGB/Depth/CameraInfo/关节/TF → D2C 对齐 → T_base_camera
   ├─ 分割：YOLO ws:8093 + SAM2 ws:8094 → 每个实例一张 mask
   ├─ 位姿：WAPR batch ws:8092 → 每个实例 T_camera_object
   ├─ 吸取点筛选：可靠度 → 标注吸取点 → 下压角 → 工作区 → 吸盘圆柱碰撞 → IK
   │     IK 调用 /<arm>/solve_ik（驱动已有服务），不直接调用 SDK
   └─ 选择：BASE 系接触点 Z 最高者，以加权关节行程作为平局判定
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

### 吸盘工具 `tcpsuck`

`config/ros/realman_coordinates.yaml` 中 `r` 臂已定义工具帧 `tcpsuck`。识别过程中，驱动需已执行 `VerifyCoordinates`，使 `/<arm>/coordinates/state` 中的 `tool_matched` 为 `true`，且 `current_tool` 为 `tcpsuck`。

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

网格和吸取点标注文件位于容器内 `POSE6D_MODEL_ROOT`（默认 `/models`），不随仓库提交。模型路径在 `pose6d_perception.yaml` 的 `models` 注册表中配置（`mesh_dir` 相对于 `POSE6D_MODEL_ROOT`）。

Compose 服务把宿主机目录 `POSE6D_MODEL_DIR` 只读挂载到容器的 `/models`。`POSE6D_MODEL_DIR` 默认是 `../pose6d-models`，相对于仓库根目录（即仓库旁边的 `pose6d-models` 目录）；放在别处时在仓库根目录的 `.env` 里设置该变量。

## Action 接口 DetectSuctionTarget

**Action 名称：** `/pose6d_perception/detect_suction_target`

**类型：** `realman_msgs/action/DetectSuctionTarget`

### Goal 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `arm_id` | `string` | `l` / `m` / `r`，需与配置的相机 profile 一致 |
| `object_id` | `string` | 模型 ID；空字符串使用 `default_object_id` |
| `timeout_sec` | `float64` | 整个识别流程的时限（秒） |

### Result 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `reason` | `string` | 见下方 reason 表 |
| `message` | `string` | 人可读的诊断，含具体原因 |
| `observation_id` | `string` | 本次采集帧 ID |
| `instance_id` | `string` | 选中的分割实例 ID |
| `suction_grasp_id` | `string` | 选中的吸取点 ID |
| `score` | `float64` | WAPR within-group 分数（非概率） |
| `t_base_object` | `float64[16]` | BASE 系行优先 4×4 变换，单位 m |
| `prepare_position_m` | `float64[3]` | 准备位 TCP 位置（接触点沿外法向 `prepare_distance_m`） |
| `prepare_quaternion_wxyz` | `float64[4]` | 准备位 TCP 姿态，WXYZ 顺序 |
| `prepare_joint_degrees` | `float64[6]` | 准备位关节角（`/solve_ik` 解，种子为采集时关节角） |
| `contact_position_m` | `float64[3]` | 接触位 TCP 位置（沿法向压入 `contact_offset_m`） |
| `contact_quaternion_wxyz` | `float64[4]` | 接触位 TCP 姿态，WXYZ 顺序 |
| `contact_joint_degrees` | `float64[6]` | 接触位关节角 |
| `candidate_count` | `int32` | 通过全部筛选的候选数 |
| `instance_count` | `int32` | 有效分割实例数 |

### Feedback 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `stage` | `string` | `capture` / `segment` / `pose` / `screen` / `select` |

### Reason 表

| reason | 触发条件 |
|---|---|
| `ok` | 识别成功，位姿和关节角已写入 result |
| `no_object` | 分割阶段没有可用实例（没有检测框，或没有带有效深度的 mask） |
| `no_candidate` | 有可用实例，但没有候选通过：位姿不可靠（WAPR within-group 低于阈值）、模型没有吸取标注或禁用吸取，或全部吸取点被筛掉（下压角、工作区、碰撞或 IK 无解） |
| `vision_failed` | 视觉服务握手失败、响应身份不符、连接或响应超时（每次等待取配置超时与 goal 剩余时间的较小值）、服务端返回错误，或整个 goal 超过 `timeout_sec` |
| `calibration_unavailable` | `camera_extrinsics.yaml` 中该 profile 的标定字段为空或无效、帧名与 profile 不一致，或采集时刻查不到 BASE ← 法兰的 TF，无法将相机系目标转到 BASE 系 |
| `capture_failed` | 采集帧不满足要求：关节未停稳、RGB-D 时间戳差或帧龄超限、话题无数据（深度流未启用）、彩色内参指纹与 `intrinsics_sha256` 不同 |
| `tool_mismatch` | `/<arm>/coordinates/state` 显示当前工具不是 `tcpsuck`（`current_tool` 不符或 `tool_matched` 为 false）。在位姿估计之后、吸取 IK 之前检查，所以 YOLO/SAM/位姿结果仍会记录，可在 `/pose6d.html` 查看 |
| `ik_unavailable` | `/<arm>/solve_ik` 服务不可用或 IK 检查无法完成；服务不在时只在本 goal 第一次调用时等待 `ik.service_timeout_sec`，之后的调用立即失败 |
| `invalid_goal` | goal 字段无效（未知 arm_id、超时为负等） |
| `canceled` | goal 被 cancel |

## 行为树叶子 DetectPose6dTarget

叶子是异步 action client，每次 tick 轮询一次结果。**每次运行开头先清空全部输出端口**，避免后续节点读到上一轮的旧位姿。

### 端口表

| 端口 | 方向 | 类型 | 默认 | 说明 |
|---|---|---|---|---|
| `arm_id` | in | `string` | `r` | 使用哪只臂的腕部相机和吸盘工具：`l`、`m` 或 `r` |
| `object_id` | in | `string` | 空 | 模型 ID；空字符串使用配置的 `default_object_id` |
| `dry_run` | in | `bool` | `true` | 只校验端口，不发 goal；返回 SUCCESS，输出端口全写空串 |
| `timeout_sec` | in | `double` | `60` | 整个识别的时限（秒）；超时后取消 goal |
| `prepare_pose` | out | `string` | | `x,y,z,qw,qx,qy,qz`（m，BASE 系） |
| `prepare_joint_degrees` | out | `string` | | `a,b,c,d,e,f`（度），可直接接 `MoveJ joint_degrees` |
| `contact_pose` | out | `string` | | 同 `prepare_pose` 格式 |
| `contact_joint_degrees` | out | `string` | | 同 `prepare_joint_degrees` 格式 |
| `reason` | out | `string` | | goal 以 SUCCEEDED 结束时为 action result 的 `reason`（如 `ok`、`no_candidate`、`tool_mismatch`、`capture_failed`）；action server 不在、超时、没有结果或 goal 未以 SUCCEEDED 结束时为 `vision_failed` |

### 返回状态

- **SUCCESS**：`reason=ok`，所有输出端口已写入。
- **FAILURE**（`no_object` / `no_candidate`）：场景里没有可吸的目标——正常结束循环，不写 `policy_failure_reason`。
- **FAILURE**（其他 reason）：服务端给出的标定、采集、工具、IK 等原因原样写到 `reason` 端口；action server 不可用、超时或 goal 未以 SUCCEEDED 结束时 `reason` 为 `vision_failed`。这些失败都同时写 `policy_failure_reason`。
- **RUNNING**：等待识别结果，最长 `timeout_sec + 2 s`（2 s 为服务端自行超时后交付结果的宽限期）。
- **halt**：取消进行中的 goal，不等待结果。若 goal 已被服务端接受但取消请求尚未到达，`goal_response_callback` 会在收到接受回应后立即发出取消。

若服务端因繁忙拒绝 goal，叶子在 deadline 内会每隔约 200 ms 重新发送 goal，直到被接受或超时。每次发送的 `timeout_sec` 是剩余时间（deadline − 当前 − 2 s 宽限，至少 0.1 s），而不是完整的 `timeout_sec`，所以重发后服务端也不会超出叶子自己的时限。

### XML 示例

> **警告：IK 关节解尚未在真机上验证，不要直接送去运动。** 驱动的 `SolveIk` 走 SDK 算法库（`rm_algo_*`），它是否跟随运行时 `select` 的 `tcpsuck` 工具帧还没有人验证过。在真机上验证之前（选中 `tcpsuck` 后，用算法库正解 / `rm_algo_get_curr_toolframe` 与 `get_current_pose` 对比，确认二者一致），`prepare_joint_degrees` / `contact_joint_degrees` 不得接到会运动的 `MoveJ`；下面的示例只说明端口如何连接。
>
> 另外，示例在 `dry_run=true` 下会失败：`DetectPose6dTarget` 演练时只把输出写成空串，`MoveJ` 无法解析空的 `joint_degrees`，于是返回 FAILURE。演练只能单独运行识别叶子。

```xml
<Sequence name="pose6d_pick_prepare">
  <DetectPose6dTarget arm_id="r" dry_run="{dry_run}" timeout_sec="60"
                      prepare_joint_degrees="{suction_prepare_joints}"
                      contact_pose="{suction_contact_pose}"/>
  <MoveJ arm_id="r" dry_run="{dry_run}" joint_degrees="{suction_prepare_joints}"
         velocity_percent="10" timeout_sec="30"/>
</Sequence>
```

`MoveJ` 到准备位走的是关节空间，路径不保证是直线；接触段需要以后的 MoveL 叶子，本次不提供。

## 配置

配置文件 `config/ros/pose6d_perception.yaml`，各节说明如下：

**`default_profile`**：选用哪个相机 profile（默认 `right_wrist`）。

**`profiles`**：腕部相机 profile。每个 profile 包含 RGB/深度话题名称、坐标系名称、关节话题、`flange_frame`（法兰坐标系）和 `calibration`（`camera_extrinsics.yaml` 中的 calibration key）。

**`capture`**：采集帧准入条件：RGB-D 时间差（`maximum_pair_skew_sec`）、帧龄（`maximum_capture_age_sec`）、关节静止时间（`settle_sec`）、关节速度上限（`maximum_joint_velocity_rad_sec`）。

**`vision`**：三个视觉服务的 WebSocket URI（`pose_ws_uri` / `yolo_ws_uri` / `sam2_ws_uri`）、连接超时、推理超时，以及各服务的模型 SHA-256 校验值（握手时验证）。

**`wapr_reliability`**：`minimum_within_group`——WAPR within-group 分数阈值，低于此值的位姿直接舍弃。

**`suction_selection`**：`maximum_down_angle_deg`——允许吸盘法向与重力方向的最大夹角；`joint_travel_weights`——IK 解加权关节行程（平局时用于排序）。

**`suction_collision`**：吸盘圆柱通道碰撞检查参数：通道起止距离（`start_distance_m` / `end_distance_m`）、深度容差（`depth_tolerance_m`）、最小聚簇像素数（`minimum_cluster_pixels`）等。

**`suction`**：吸盘几何（`cup_diameter_m` / `body_radius_m` / `body_length_m`）。

**`suction_target`**：`tool_name`（必须是控制器的当前工具）、`T_contact_tcp`（接触中心相对 TCP 的变换）、`prepare_distance_m`（准备位沿外法向的距离）、`contact_offset_m`（接触位沿法向压入表面的量）、`workspace_m`（工作区 AABB，`[[xmin,ymin,zmin],[xmax,ymax,zmax]]`，BASE 系，单位 m）。

**`ik`**：`service_timeout_sec`（每次 IK 调用的超时，同时受 goal 剩余时间限制）、`joint_limits_degrees`（逐关节角度范围：`/solve_ik` 返回的解超出范围即判为不可达并淘汰该候选；不用于生成种子，种子始终是采集时的关节角）。

**`debug`**：识别记录。`enabled`（默认开）时每次 goal 结束都写一份记录；`output_subdirectory`（默认 `pose6d`，位于 `$REALMAN_LOG_ROOT` 下）；`keep_runs`（只保留最近多少次，默认 50）。

**`default_object_id` / `models`**：`models` 注册表每条包含 `mesh_dir`（相对于 `POSE6D_MODEL_ROOT`）、`mesh_file`、`annotation_file`、`annotation_object_id`、`suction_enabled`。

## 启动与验证

启动感知服务（需先确认三个 GPU 视觉服务已运行）：

```
docker compose --profile pose6d up -d pose6d_perception
```

只读验证（不运动）——发一次 goal 并查看日志：

```
ros2 action send_goal /pose6d_perception/detect_suction_target \
  realman_msgs/action/DetectSuctionTarget \
  "{arm_id: r, object_id: '', timeout_sec: 60}" --feedback
```

## 监控网页 /pose6d.html

`:8765` 控制界面顶栏的「6DoF 识别」按钮打开 `/pose6d.html`。这个页面只用来观察和测试，不会让机械臂运动。

| 面板 | 内容 | 数据来源 |
| --- | --- | --- |
| 行为树运行 | 当前树及各节点状态；`DetectPose6dTarget`（以及名称含 pose6d/suction 的节点）被单独列出并高亮 | WS `bt_runtime` |
| 识别流水线 | 采集 → YOLO+SAM2 → WAPR 位姿 → 吸取面筛选 → 选择抓取，每段耗时和最终 reason | WS `pose6d_event` |
| 执行一次识别 | 选臂、物体、超时，发一次 `DetectSuctionTarget` goal（只做感知） | WS 命令 `detect_pose6d` |
| 识别画面 | 6D 位姿与抓取、YOLO 检测、SAM 分割、深度、原图五张叠加图 | 识别记录 |
| 生成的抓取位置 | 预备点/接触点的位置（mm，`<arm>/base_link`）、四元数、关节角，WAPR 得分，roll，候选数 | 识别记录 `report.json` |
| 实例明细 | 每个实例的类别、置信度、掩码与有效深度像素、位姿状态、within-group / 阈值、候选数、淘汰原因 | 识别记录 `report.json` |
| 识别记录 | 最近 `keep_runs` 次识别，点击切换 | `GET /api/pose6d/runs` |

「6D 位姿与抓取」图例：粗坐标轴为可靠位姿，细坐标轴为未通过 within-group 阈值的位姿；灰点为候选吸取点，红点为选中的接触点，黄箭头从预备点指向接触点。

行为树里的 `DetectPose6dTarget` 和网页上的测试按钮走同一个 Action，所以两种来源的识别都会出现在流水线和识别记录里。

### 识别记录

每次 goal 结束（无论成败），节点在 `$REALMAN_LOG_ROOT/pose6d/<run_id>/` 写一份记录。`run_id` 形如 `20261207T055853_788Z-0d0d0d0d`（UTC 时间 + 随机后缀），按名字排序就是时间顺序。

| 文件 | 内容 |
| --- | --- |
| `report.json` | 运行信息（臂、物体、各阶段 `elapsed_sec`/`duration_sec`、总耗时）、`outcome`（与 Action Result 同字段）、`instances`、`grasp`、`T_base_camera`；最后写入，存在即表示记录完整 |
| `rgb.jpg` | 采集到的原图 |
| `yolo.jpg` | YOLO 检测框、类别和置信度 |
| `sam.jpg` | SAM2 掩码，颜色与实例明细里的色块一致 |
| `pose.jpg` | WAPR 位姿坐标轴、候选吸取点、选中的接触点和预备点 |
| `depth.jpg` | 伪彩色深度 |

采集前就失败的识别只有 `report.json`，网页上对应的图片标签会变灰。

### 接口

| 接口 | 说明 |
| --- | --- |
| 话题 `/pose6d_perception/events`（`std_msgs/String`，JSON） | `pose6d_stage`：`run_id`、`stage`（`start`/`capture`/`segment`/`pose`/`screen`/`select`）、`elapsed_sec`；`pose6d_result`：`run_id`、`bundle`、`reason`、`message`、`duration_sec`、`instance_count`、`candidate_count` |
| WS 命令 `detect_pose6d` | `{arm_id, object_id, timeout_sec}`，`timeout_sec` 默认 20、上限 120；结果以 `pose6d_detect_result` 返回，Action 不可用时返回错误码 `pose6d_unavailable` |
| `GET /api/pose6d/config` | 页面下拉框用的臂、物体、工具名和记录设置，来自 `config/ros/pose6d_perception.yaml` |
| `GET /api/pose6d/runs?limit=N` | 最近的识别记录摘要，最新在前 |
| `GET /api/pose6d/runs/<run_id>/<文件>` | 只允许上表里的六个文件名 |

页面要有内容，需要 `pose6d_perception` 节点、三个 GPU 视觉服务和腕部深度流都在运行。

## 限制

- **碰撞检查覆盖范围有限**：吸盘圆柱通道碰撞检查只看接触点外法向 10–100 mm 的深度通道，基于采集帧点云，不包含整臂的运动路径碰撞。
- **识别成功不保证位姿准确**：WAPR 估计有误差，物体反光或遮挡时误差更大；识别通过只代表流程完整，不代表可以直接执行吸取。
- **IK 耗时未实测**：逐候选串行调用 `/<arm>/solve_ik`，候选数多时可能接近 `timeout_sec`；若实测超出可接受范围，可考虑在驱动里加批量 IK 服务。
