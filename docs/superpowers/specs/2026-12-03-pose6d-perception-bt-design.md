# 6D 位姿识别行为树叶子设计

日期：2026-12-03
分支：`feat/pose6d-perception-bt`（基于 main 70d8f40c）

## 目标

SYXiao2002/realman_pi fork（下称 study，从本仓库约 PR #49 分叉，领先 216 个提交）里的 `src/pose6d` 实现了单臂腕部 RGB-D 6D 位姿识别和吸盘吸取。这次只把其中的**识别**部分移植到 main，做成一个行为树叶子 `DetectPose6dTarget`：执行一次识别，把选中目标的吸取准备位和接触位写入黑板。

不在本次范围：吸取运动（准备位 MOVEL、接近、吸气、提升、真空验证、放置）、驱动轨迹流式追加、真空 IO、柔振器 `flexible_feeder`、`/6d_pose.html` 网页、视觉服务本身（FoundationPose/WAPR、YOLO、SAM2 都在外部仓库，以 GPU Docker 的 WebSocket 服务运行，本次只移植客户端）。

## 架构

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

每个 action goal 独立：重新采集一帧，跑完整条流程，然后返回。节点不保存跨 goal 的状态，也没有 owner、心跳或运动会话这类浏览器相关概念。同一时刻只接受一个 goal；第二个直接拒绝。

## 接口

### `realman_msgs/action/DetectSuctionTarget.action`

```text
# goal
string arm_id            # l / m / r，需与配置的相机 profile 一致
string object_id         # 空 = 配置中的 default_object_id
float64 timeout_sec
---
# result
string reason            # ok | no_object | no_candidate | vision_failed |
                         # calibration_unavailable | capture_failed | ik_unavailable |
                         # tool_mismatch | invalid_goal | canceled
string message           # 人可读的诊断，带具体原因
string observation_id
string instance_id
string suction_grasp_id
float64 score            # WAPR within-group 分数，不是概率
float64[16] t_base_object            # 行优先 4x4，单位 m
float64[3] prepare_position_m        # 准备位 TCP（接触点沿外法向 prepare_distance_m）
float64[4] prepare_quaternion_wxyz
float64[6] prepare_joint_degrees     # /solve_ik 解，种子为采集时的关节角
float64[3] contact_position_m        # 接触位 TCP（沿法向压入 contact_offset_m）
float64[4] contact_quaternion_wxyz
float64[6] contact_joint_degrees
int32 candidate_count                # 通过全部筛选的候选数
int32 instance_count                 # 有效分割实例数
---
# feedback
string stage             # capture | segment | pose | screen | select
```

吸取失败后的目标冷却需要运动结果，识别节点拿不到，所以这次不做。以后接上运动叶子时，再给 goal 加一个排除位置列表。

位姿统一用 BASE 系（`<arm>/base_link`），单位 m，四元数顺序 WXYZ，和现有 `ExecuteMotion` 一致。study 内部的 XYZW（pose2suc 约定）只在节点内部转换。

### BT 叶子 `DetectPose6dTarget`

| 端口 | 方向 | 类型 | 默认 | 说明 |
|---|---|---|---|---|
| `arm_id` | in | string | `r` | |
| `object_id` | in | string | 空 | 空 = 配置默认模型 |
| `dry_run` | in | bool | `true` | 只校验端口，不访问 action，返回 SUCCESS，输出端口全写空串 |
| `timeout_sec` | in | double | `60` | 等结果的上限；超时取消 goal |
| `prepare_pose` | out | string | | `x,y,z,qw,qx,qy,qz`（m） |
| `prepare_joint_degrees` | out | string | | `a,b,c,d,e,f`，可以直接接到 `MoveJ joint_degrees` |
| `contact_pose` | out | string | | 同上 |
| `contact_joint_degrees` | out | string | | |
| `reason` | out | string | | goal 以 SUCCEEDED 结束时为 action 的 `reason`；server 不在、超时、没有结果或非 SUCCEEDED 时为 `vision_failed` |

返回状态：
- `reason=ok` → SUCCESS，所有输出端口都写入。
- `no_object`、`no_candidate` → FAILURE。这是"场景里没东西可吸"的正常结果，树可以据此结束 Repeat、触发柔振或者等待。
- 其他 reason、action server 不可用、超时 → FAILURE，同时写 `policy_failure_reason`。
- halt：取消进行中的 goal，不等待结果。

叶子是异步 action client，写法沿用 main 现有叶子的 `requireRosNode(blackboard())`、`recordPolicyEvent` 和 `RCLCPP_*` 日志。失败时清空输出端口，避免后续节点读到上一轮的旧位姿。

## 从 study 移植的内容

新包 `src/perception/pose6d_perception`（ament_python），只放识别需要的模块：

| study 来源 | 去向 | 改动 |
|---|---|---|
| `pose6d/geometry.py`、`observation.py`、`scoring.py`、`path.py`、`suction_collision.py`、`suction_screening.py` | `pose6d_perception/` | 原样搬入；`path.py` 依赖的 `grasp_bridge.geometry` 一起搬 |
| `pose6d/continuous.py` 里的 `select_highest_suction_candidate`、`batch_rejection_summary` | `selection.py` | 只搬选择逻辑，不搬冷却和柔振 |
| `grasp_bridge/rgbd.py`、`profiles.py`、`geometry.py`，以及 `node.py` 里的 `stopped`/`model`/`stamp_ns` | `pose6d_perception/rgbd.py` 等 | 去掉夹爪规划相关部分 |
| `grasp_protocol/wire.py` | `pose6d_perception/wire.py` | msgpack 编解码 |
| `pose6d_bridge/node.py` 的 `capture`、`segment`、`batch_infer`、`_vision_call` | `node.py`（action server） | 去掉浏览器事件、owner、预览图编码和运动会话 |
| `pose6d_bridge/native_ik.py` | 不移植 | 改为调用 `/<arm>/solve_ik` |

只移植和识别路径对应的测试（`test_pose6d.py` 中的几何和观测部分、`test_suction_screening.py`、`test_suction_collision.py`，以及 `tests/data/` 里的 fixture），另外为 action server 新写测试。

## 配置

按 `project-config-layout` 约定，配置都放在仓库根目录 `config/` 下：

- `config/ros/pose6d_perception.yaml`：视觉服务 URI、超时、模型 SHA-256、`models` 注册表、`wapr_reliability`、`suction_selection`、`suction_collision`、`suction` 吸盘几何、`prepare_distance_m`、工作区、`default_profile`。字段从 study 的 `pose6d_bridge.yaml` 和运动配置里挑出识别会用到的部分，注释也一起保留。
- 相机 profile（话题、frame、序列号、mount、`flange_frame`、`tool_name`）：从 study 的 `grasp_profiles.yaml` 里抽 `right_wrist`/`left_wrist` 两段，放进 `pose6d_perception.yaml` 的 `profiles`，不搬夹爪字段。
- 手眼外参：沿用 study 的 `config/ros/camera_extrinsics.yaml` 契约（`calibrations.<name>` 下有 `T_flange_color`、`calibration_id`、`intrinsics_sha256`、`camera_serial`、`mount_id`）。这份文件是现场标定结果，按主机保存，不提交真实数值；仓库只放一份带注释的示例和读取校验逻辑。（实现后修订）文件缺失时节点启动失败（`load_settings` 抛 `FileNotFoundError`）；标定字段为空/无效或帧名与 profile 不一致时节点正常启动，但每个 goal 都返回 `calibration_unavailable`；彩色内参指纹与 `intrinsics_sha256` 不同时采集一直不通过，返回 `capture_failed`。`camera_serial`、`mount_id` 只作记录，不校验。
- 吸盘 TCP `tcpsuck`：main 的 `config/ros/realman_coordinates.yaml` 里还没有这个工具，要从 study 搬过来。识别节点只读取它的名字和接触变换，用来算 TCP 目标，不重复写偏移，也不切换控制器工具。

## 启动

- `src/perception/pose6d_perception/launch/pose6d_perception.launch.py`，参数文件指向 `config/ros/pose6d_perception.yaml`。
- Compose 增加 profile 为 `pose6d` 的可选服务 `pose6d_perception`，复用 ROS 镜像，默认不随 bringup 启动。视觉 GPU 服务的 Compose 不在本次范围，文档写明需要哪三个 WebSocket 端点。
- 行为树执行器只注册叶子类型；action server 不在线时，叶子在 tick 时返回 FAILURE（`vision_failed: action server unavailable`），不阻塞树加载。

## 错误处理

- 每个阶段都有超时，总时长受 `goal.timeout_sec` 限制。超时或 cancel 后停止后续阶段；视觉服务的 WebSocket 请求不能中途撤回，等它返回后直接丢弃结果。
- 视觉服务的 hello 握手要校验 `service` 名称、`ready` 和 `model_sha256`，响应要校验 `request_id`/`observation_id`。任一项不匹配都返回 `vision_failed`。
- 采集要求关节停稳、RGB-D 时间差和新鲜度在配置范围内、frame 一致、内参指纹与标定一致，否则返回 `capture_failed`，message 写明具体哪一项不满足。
- 采集时刻没有 TF：可以继续做相机系识别，但不产出 BASE 目标，返回 `calibration_unavailable`。不允许回退到最新 TF 或单位矩阵。
- `/solve_ik` 不可用 → `ik_unavailable`；IK 无解只是筛掉对应候选，全部筛掉就是 `no_candidate`，message 附 `batch_rejection_summary`。
- IK 按控制器当前工具求解。active tool 不是 `tcpsuck` 时返回 `tool_mismatch`。active tool 状态取自驱动发布的 `/<arm>/coordinates/state`（`current_tool` / `tool_matched`，latched）；驱动启动后、`VerifyCoordinates` 执行前，`tool_matched` 反映的是配置中是否定义了该工具帧，而非控制器的实际回读；若此时用的是在配置里定义了但控制器尚未写入的工具，`tool_matched` 可能为真，但实际 IK 解不对应真实 TCP。
- 识别成功不代表位姿一定正确，也不代表路径无碰撞。文档要写明吸盘圆柱碰撞检查的覆盖范围：只看接触点外法向 10–100 mm、基于采集帧点云，不含整臂。

## 测试

- Python（pytest，`colcon test --packages-select pose6d_perception`）：
  - 搬过来的几何、筛选、碰撞测试原样通过。
  - action server：用 fake WebSocket 服务（YOLO/SAM2/WAPR 各一个）、fake `/solve_ik` 和 fixture 图像驱动，覆盖 `ok`、`no_object`、`no_candidate`、`vision_failed`（握手哈希不符、响应身份不符、超时）、`calibration_unavailable`、`capture_failed`、`ik_unavailable`、`invalid_goal`、cancel，以及并发第二个 goal 被拒绝。
- C++（gtest，`realman_bt`）：fake action server 覆盖 SUCCESS 写端口、`no_candidate` → FAILURE 并清空端口、server 不可用、超时会取消 goal、halt 会取消 goal、`dry_run` 不访问 server。端口字符串格式和 `MoveJ joint_degrees` 的解析器做往返测试。
- `realman_msgs` 构建能生成新 action。
- 现场验证（需要 GPU 视觉服务、腕部 RGB-D 和手眼标定，本次不一定具备）：先只读，跑一次叶子，在 RViz 或日志里核对输出位姿；不发运动。

## 文档

- 新页面 `website/docs/development/pose6d-perception.md`：数据流、action 接口、叶子端口、配置字段、视觉服务前提、限制。新路由要加进 `website/tests/site.spec.ts`。
- `behavior-tree-nodes.md` 增加 `DetectPose6dTarget`，`website/docs/.vitepress/theme/bt/node-docs.ts` 同步更新。
- `reference/ros-interfaces.md` 增加 `DetectSuctionTarget`，`reference/configuration.md` 增加 `pose6d_perception.yaml`。
- 项目技能 `developing-realman-behavior-trees` 的节点清单补上这个叶子。

## 未决事项

- 部署在哪台机器、哪只臂：SJDrealman 目前只有左臂在采集，有没有装吸盘、做过腕部手眼标定，还要确认。代码不写死，默认 `default_profile: right_wrist`，和 study 保持一致。
- 用 `/solve_ik` 逐个候选求解会比 study 的本地 ctypes IK 慢。如果候选多、实测超过几秒，再考虑在驱动里加批量 IK 服务。这不在本次范围。
- main 的腕部相机目前 `wrist_cameras.mode: color`，因为 USB 拓扑的限制，彩色和深度两路互斥，所以现场暂时拿不到深度图，`capture` 会返回 `capture_failed`。要在现场跑起来，得先解决深度流，或者改用别的 RGB-D 源。
