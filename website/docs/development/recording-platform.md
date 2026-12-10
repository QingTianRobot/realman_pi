---
title: 独立数据录制平台
description: RealMan 驱动输出的隔离录制、预检、低清展示与 LeRobot 导出边界。
---

# 独立数据录制平台

<Glance :items="[{ label: '角色', value: '只订阅，不发命令' }, { label: '格式', value: 'MCAP → LeRobot v3' }, { label: '回放页', value: ':8770（回环）' }, { label: '控制入口', value: '/recording/manage' }]" />

`realman_recording` 是一个**订阅式数据录制与回放** ROS 2 节点组：它只订阅已有的驱动与夹爪输出，不创建 `Robotic_Arm`/RealMan SDK 客户端，也不发布机械臂运动命令。`./rm65 up` 通过 `realman_recording` 容器随生产 ROS 图一起启动它（默认开启）；正常实时展示继续由 `realman_web_control` 提供。recording 自带网页仅用于录制与已导出 episode 的只读回放，不发起任何录制控制；上游系统通过 `/recording/manage` Service 控制录制生命周期，不能复用或代理 `realman_web_control` 的运动面板。

录制和数据集转换是两个阶段：停止时只原子收尾原始 MCAP/JPEG 帧 session；转换由独立的 LeRobot worker 完成。`config/ros/recording.yaml` 的 `auto_export_on_stop`（默认 `true`）让**干净收尾**的 session 在 STOP 后自动采用并入队导出（并行与加速见下文 [LeRobot 转换并行](#lerobot-转换并行)）；有 MCAP 或相机写错误的 `FAILED` session 永远不会自动导出。设为 `false` 恢复手动 `ADOPT`。转换占用的 CPU、GPU、图像解码或失败均不得减慢下一次 ROS 数据录制。

MCAP 状态写入、ROS `Image` 有界 JPEG 录制、低清 JPEG 预览、夹爪/相机健康状态、Three.js/URDF 三臂展示、预检和预约控制已经接入。`ADOPT` 会在 ROS executor 外把完成 session 异步转换为 `lerobot==0.4.4` 的 canonical v3 episode；失败会持久化为 `FAILED`，不会伪造成功的数据集。
MCAP 的 `accepted_samples` 仅在序列化并成功交给 writer 后递增；`enqueued_samples`
和 `dropped_samples` 留在 session manifest 的 summary 中，便于区分内存队列背压与真实落盘。
任何 MCAP 写入或关闭错误都会使 session 进入 `FAILED`，不得作为 LeRobot 导出输入。

## 边界与数据流

```text
既有 RealMan 驱动 / 夹爪话题
                 │ subscribe only
                 ▼
recording_recorder ───────► sessions/<id>/state.mcap
        │                         ├── videos/
        │                         ├── manifest.partial.json → manifest.json
        │                         └── export/lerobot/
        │
        └── recording/status（只读）◄── recording_web_bridge ◄── 浏览器（只读展示）
上游系统 ──► recording/manage Service ──► recording_recorder

ROS Image ──► bounded JPEG archive ──► videos/
   └─────► independent lossy preview ──► /preview/<camera>.jpg ──► 浏览器
```

目前的 `/recording/manage` 上游有三个：人工命令行（`recording_service_client`）、行为树 PolicyRun（经 `/recording/attempt`），以及 Pika 键盘一键采集节点 `pika_episode_trigger`（见 [Pika 遥操作](./pika-teleop.md#键盘一键采集-pika-episode-trigger)），它只 START 自己的 session；录制端的 STOP 不看 `session_id`、会停掉当前任何活动 session，所以节点只在 `/recording/status` 显示自己的 session 仍在 COUNTDOWN/RECORDING 时才发 STOP（还没收到状态、或状态仍是更早的空闲 session 时也照发），别人的 session 在录就不发。

持久化状态写入、原始相机录制、低清预览、浏览器 WebSocket 分别属于不同 worker。展示端只接收限频的小型状态快照；不得在 ROS 状态话题或该快照中传输 JPEG/WebP。浏览器断开、慢客户端、预览解码失败或相机单路失败均不应阻塞驱动订阅与状态归档。

录制可选配置 `calibration_snapshot_path` 指向已解算的相机标定结果。配置后，START 会将该文件复制入 session metadata 并写入 SHA-256/version；未配置时 metadata 明确标为 `UNAVAILABLE`，不会把占位内参/外参当成真实几何数据。

网页保留两个互不混合的 3D 组件：`三臂 3D 姿态` 只提取 `realman_web_control` 的 Three.js/URDF 实时关节模型，不带运动控制按钮、动作协议、SDK 调用或末端运动标记；独立的 `末端运动 3D` 显示三臂 FK 末端位置点和轨迹。实时页只读订阅 ROS 快照：末端位置由 `/<arm>/joint_states` 在浏览器 URDF 中做 FK，`/<arm>/cartesian_velocity/state` 的 `commanded_*` 和 `measured_*` 直接透传为 2D 控制/实际速度曲线。末端运动 3D 从同一 FK 末端点绘制两支线速度箭头：蓝色是 `commanded_linear_velocity_mps` 控制输入，绿色是 `measured_linear_velocity_mps` 实测结果；方向表示向量方向、长度按模长缩放。实测箭头仅在 `measured_valid=true` 且 `measured_frame_id=<arm>/base_link` 时绘制。绝不以浏览器帧差分估算速度。实时页中 `connected=false` 的机械臂不显示 URDF（`#viewer` 的 `data-hidden-arms` 列出被隐藏的 arm），连接恢复后重新显示；回放始终显示三臂。回放页布局见下文「回放与整理」：左侧 episode/待转换列表，右侧同步相机一行、时间轴、Canonical 字段曲线与当前帧检视器，配色与 :8765 共用同一套浅色 token。回放通过 `/api/lerobot`、`/api/lerobot/<session>/summary`、`/api/lerobot/<session>/frames` 和相机 JPEG endpoint 读取已导出的 LeRobot v3 episode。回放绝对时间根据 receipt 的 `first_walltime_ns`、帧索引和固定 `fps` 网格重建，不以 LeRobot 浮点 `timestamp` 反推；单个源时间戳可用该帧策略时间加 `quality.sync_error_ns` 中对应 source 的偏差恢复。摘要将 receipt 的 `quality_sync_source_ids` 暴露给字段检视器，为同步误差向量显示相机/topic 名；帧 API 提供 `source_timestamps_ns` 十进制字符串映射，保留 Unix epoch 纳秒的整数精度。source ID 与向量宽度不一致时拒绝返回猜测结果。Rerun 离线回放不属于当前验收范围。
向量字段检视器提供独立分量选择，时间序列和当前帧 selected value 同步更新；joint、EE pose/velocity、Cartesian command 优先用 receipt 中的关节名和 frame 为分量命名，其他向量显示索引。
帧 API 根据数据集 schema 动态返回所有非图像标量/向量字段，包含可选 `action.command.gripper`，因此后续追加数值或布尔 Canonical feature 时不需再为每个字段修改 API；图像仍通过独立的按需 JPEG endpoint 读取。

LeRobot v3 的每个向量 feature 都在 `features.<key>.names` 中声明分量名，作为 Studio 风格检视器的维度标签唯一优先来源：关节按配置的机械臂顺序展开为 `<arm>.<joint>`，末端位置按 `x/y/z`、末端姿态按 `qx/qy/qz/qw`、末端线速度按 `vx/vy/vz`、末端角速度按 `wx/wy/wz` 展开，控制动作与执行动作按 `vx/vy/vz/wx/wy/wz` 展开，夹爪使用 topic namespace 名称，同步误差使用 `quality_sync_source_ids` 顺序。回放前端先读 feature metadata；旧数据没有 `names` 时才从 receipt canonical metadata 推导兼容标签。布尔质量字段在原始值检视器中仍显示 `true/false`，图表按 `1/0` 绘制。

此行为参考 [LeRobot Studio 的图表数据模型](https://github.com/ioai-tech/lerobot-studio/blob/main/src/react/components/panels/ChartPanel/chartPanelModel.ts)：保留其 feature metadata 驱动维度命名、任意 observation/action 数值字段进入检视器的做法，但沿用本项目现有 Web 工作台和 `/api/lerobot` 只读 API，不引入 Studio 的 React 应用或额外服务。
回放页现在用 `<video>` 同步播放导出的 LeRobot 视频（`/api/lerobot/<session>/video/<camera>`，支持 HTTP Range），不再逐帧拉 JPEG；按帧 JPEG endpoint 仍保留，按请求缩放至 640×360、quality 65，只影响 Web 预览传输，不修改 LeRobot 原视频。

## 实时页：Pika 运动 3D 与相机预览

`三臂 3D 姿态` 右侧是 `Pika 运动 3D` 窗口（窄屏时自动换到下一行），只读显示左右两只 Pika 追踪器：

| 数据 | 话题（`config/ros/recording.yaml`） | 说明 |
| --- | --- | --- |
| 追踪器位姿 | `pika_pose_topics: [/pika_pose_l, /pika_pose_r]`，`geometry_msgs/PoseStamped` | 主机原生 Pika 栈（tmux `pika`）在追踪器定位后约 125 Hz 发布，与是否遥操作无关 |
| 遥操作命令 | `pika_command_velocity_topics: [/pika/l/cartesian_velocity, /pika/r/cartesian_velocity]`，`TwistStamped` | 只有该侧 START（双击 Pika 夹爪）后才发布，没有数据是正常状态 |

`pika_sides` 与两个列表逐项对应；全部留空（`[""]`）即关闭该窗口的数据。桥接节点以 best-effort QoS 订阅（可匹配 reliable 或 best-effort 发布端），在 ROS 无关的 `pika_motion.py` 中缓存最新位姿，并随 `web_state_hz` 快照下发 `pika.sides.<l|r>`：

- `state`：`live`（1 s 内有新位姿）、`stale`（曾经收到但超过 1 s 未更新，通常是追踪器丢失定位）、`no_data`（从未收到）；
- `position_m`、`orientation_xyzw`、`frame_id`、`pose_age_ms`；`speed_mps` 是追踪器位置在 ≥100 ms 窗口内的差分速度，仅在 `live` 时给出；
- `command_active` 及 `command_linear_mps`/`command_angular_radps`：最近 0.5 s 内收到命令才视为遥操作中。

3D 场景画在追踪器自己的坐标系（页脚显示 `frame_id`），不是机器人 world，因此与三臂场景分开。`live` 一侧显示彩色点、姿态坐标轴与轨迹（蓝=左，橙=右），视角自动跟随；拖动后停止跟随，点 `居中` 恢复。`stale` 一侧保留最后位姿并变暗，卡片写明多久未更新。两侧都没有实时数据时，窗口覆盖空状态提示：从未收到时提示等待的话题并让操作员检查主机 tmux `pika` 与追踪器定位；数据中断时提示"Pika 位姿已停止更新"。

`相机预览` 不再在面板内滚动：所有已配置相机同时铺满面板，前端按面板尺寸选出 16:9 画面最大的行列数（`#previews` 的 `data-camera-layout`，如 `3x1`），画面 `object-fit: contain`。拖大或拖小面板即可整体缩放全部画面。

### 相机帧率与新鲜度

每个相机格子左下角显示该路的状态、帧率和最新一帧的年龄，例如 `LIVE 29.8 fps / 30 · 21 ms`。这些数在**服务端**统计：桥接节点在每个 ROS `Image` 订阅回调一进入、JPEG 压缩之前，就用单调时钟（`time.monotonic_ns()`）记下接收时间（`camera_rate.py` 的 `CameraRateTracker`）。帧率是最近 `camera_rate_window_sec` 秒窗口内的帧数除以窗口跨度，年龄是现在减去最后一帧的接收时间。它们和浏览器实际刷新了多少张预览图无关（预览图本身每 3 秒才刷新一次）。快照里以 `camera_stats.<camera_id>` 下发，字段为 `state`、`fps`、`age_ms`、`expected_fps`、`frames_total`、`topic`；`camera_stats_enabled` 表示桥接是否订阅了图像话题。

| 状态 | 角标 | 条件 | 样式 |
| --- | --- | --- | --- |
| `ok` | `LIVE` | 正常 | 绿点 |
| `warming` | `STARTING` | 刚开始（或中断后恢复）收帧的前 0.5 s，帧率还不可信，显示 `— fps` | 蓝点 |
| `low_fps` | `LOW FPS` | 帧率 < `camera_expected_fps` × `camera_low_fps_ratio` | 琥珀色描边 |
| `stale` | `STALE` | 超过 `camera_stale_after_sec` 没有新帧 | 红色描边，最后一帧画面变灰变暗 |
| `no_data` | `NO DATA` | 桥接启动后从未收到这一路的帧 | 红色描边，格子写"未收到图像帧"和要检查的话题 |
| — | `PREVIEW OFF` | `preview_enabled=false`，桥接不订阅图像，没有统计 | 灰点 |

面板标题在有异常相机时变为琥珀色的"N 路 · M 路异常"（`warming` 不计入）。例如 11-16 左相机启动后约一分钟只有 5 Hz，会显示 `LOW FPS 5.0 fps / 30`；PCIe USB 卡掉线时相机完全不发布，会显示 `NO DATA`，中途停止则为 `STALE`。

注意这是"桥接收到的帧率"：它能反映相机驱动、DDS 链路和话题本身的问题，但如果 Web bridge 进程自身过载而丢帧，数字也会偏低。要区分时用 `ros2 topic hz` 在主机上对照，或看录制 session `media-index.json` 里每路的 `accepted/dropped`。

`机械臂状态`、`末端运动 · 2D`、`夹爪状态` 三个状态面板（`index.html` 中带 `fit-content` 类）同样不在面板内滚动：前端用 `ResizeObserver` 监听其内容，内容或宽度变化时把面板高度设为恰好容纳全部卡片的行数，并锁定该高度（这三个面板的高度不能手动拖动，宽度和位置仍可调整）。窄屏单列时卡片纵向排列，面板随之变高，整页向下滚动即可看到。为让面板底部贴近内容，网格行高为 20 px（`index.html` 里的 `gs-h` 是 3 的倍数），布局缓存键为 `recording-layout-v5`，旧的自定义拖拽布局会被重置一次；只保存桌面 12 列布局。

`夹爪状态` 的开合度不再写死行程：桥接节点以 reliable + transient-local QoS 订阅 `gripper_limits_topics`（默认 `/gripper_{left,mid,right}/limits`，`gripper_ros2_msgs/GripperLimits`），这是 `gripper_manager` 当前生效的开/闭位（`gripper.yaml` 加 :8765 写入的覆盖值），快照中以 `gripper_limits.<夹爪名>` 下发。开合度 = `(close_position − 位置) / (close_position − open_position)`，限制在 0–100%；卡片同时显示原始位置与开/闭位。尚未收到某夹爪的限位时只显示原始位置和"等待 /<夹爪>/limits"，不再猜测百分比。回放帧使用同一组当前限位计算。

## 回放与整理（Phase 2）

回放页是只读展示加**整理**操作：整理只改元数据，不删除任何原始文件。所有端点都挂在 `:8770`（默认只绑定回环地址，无认证），`session_id` 先解析到录制根目录下并拒绝目录穿越。

| 端点 | 作用 |
| --- | --- |
| `GET /api/lerobot` | 已导出 episode 目录（不含被隐藏的） |
| `GET /api/lerobot/queue` | 导出队列：每个 session 的 `QUEUED` / `RUNNING` / `SUCCEEDED` / `FAILED`，不暴露文件系统路径 |
| `GET /api/lerobot/<id>/summary`、`/frames` | 摘要与动态字段帧数据（见上文） |
| `GET /api/lerobot/<id>/video/<camera>` | 导出视频，支持 `Range`（返回 `206`） |
| `GET /api/lerobot/<id>/frames/<n>/cameras/<camera>` | 单帧 JPEG（调试用，前端不再使用） |
| `GET /api/lerobot/<id>/raw/replay?fps=15` | **待转换** session 的内联回放数据：读 `state.mcap` 与原始 JPEG 时间戳，按固定网格返回 `frames[]`（`features`、`state`、每路相机该帧的 JPEG 名 `camera_frames`）和字段名；结果按 manifest/MCAP mtime 缓存 4 个 |
| `GET /api/lerobot/<id>/raw/image/<camera>/<file>.jpg?w=640` | 待转换 session 的一张原始 JPEG，`w` 为服务端缩放宽度 |
| `POST /api/lerobot/<id>/delete` | **软隐藏**一个 episode（"回收站"），原始文件保留 |
| `GET /api/lerobot/trash` | 列出被隐藏的 episode |
| `POST /api/lerobot/<id>/restore` | 把隐藏的 episode 恢复回目录 |
| `POST /api/lerobot/<id>/task` | 请求体 `{"task": "…"}`，原子改写该 episode 的 `metadata.task`；空字符串返回 `400` |
| `GET` / `POST /api/lerobot/<id>/subtasks` | 读取 / 整体替换子任务标注 |

**子任务标注**：请求体 `{"subtasks": [{"index", "label", "start_frame", "end_frame"}, …]}`，要求 `index` 严格递增、`label` 非空、`0 ≤ start_frame ≤ end_frame < 帧数`、片段互不重叠，否则拒绝。标注原子写入，并在导出时进入 LeRobot v3 数据集：schema 声明 `subtask_index` 特征，同时导出一张子任务标签表（写在 `save_episode` 之前）。同一 session 被重复导出时有防止多 episode 标注互相覆盖的保护。

**前端**（`web/`，`npm run build:recording` 构建）：页面与 :8765 是同一套设计系统——`theme.css`（hue 250 的 oklch token、白色卡片、按钮/输入样式）、机械臂图标和 favicon 都直接从 `realman_web_control/web` 引入（Vite 别名 `@web-control`），不复制；三维视图的浅色背景、网格和每臂颜色（l 青、m 橙、r 灰）也与 :8765 一致。顶栏是同款粘性毛玻璃 header，「录制 / 回放 · 转换」两个分段标签。

「回放 · 转换」页左侧是已转换 episode 侧栏（搜索、标签筛选、隐藏/恢复、编辑任务）和待转换列表（批量转换、转换进度）；右侧依次是同步相机、播放条与时间轴、动作/状态曲线和当前帧检视器。**已转换 episode 和待转换 session 都在这里内联回放，不再弹窗**：

- 已转换：每路相机一个 `<video>`（LeRobot mp4），曲线来自 parquet 帧；可标注子任务、编辑偏离区间。
- 待转换：点击行即回放。前端取 `/raw/replay`，每路相机一个 `<img>`，按帧显示服务端选好的原始 JPEG；播放按时钟推进，每个画面上一张加载完才请求下一张，慢网络下丢帧而不排队。曲线显示关节、夹爪、Cartesian 控制/实测速度。某个话题在首个样本之前是空值（曲线留空），不是 0。这是检查用的对齐（采样保持），不是导出对齐，标注与偏离编辑在转换后才可用。`state.mcap` 读不出时相机仍可回放，并提示原因。

所有相机在宽度允许时（每格 ≥ 260 px）排成一行，以便曲线留在同一屏；窄屏改为纵向堆叠。回放渲染循环被限频，图表做了记忆化，选择范围被钳制。

训练端（server5090 的 `realman-train`）只读这些标签：pull 时把 `episode_meta.json` 里本数据集的行快照成
`episode_tags.json`，`realman-train tags refresh` 更新，`clean --where` 按标签选数据。见[训练命令行](./training-cli-walkthrough.md)。

## ROS 接口

节点名为 `/recording_recorder` 与 `/recording_web_bridge`。前者订阅如下已有输出：

- `/<arm>/joint_states` (`sensor_msgs/msg/JointState`)
- `/<arm>/connected` (`std_msgs/msg/Bool`)
- `/<arm>/coordinates/state` (`std_msgs/msg/String`)
- `/<arm>/cartesian_velocity/state` (`realman_msgs/msg/CartesianVelocityState`；由 `arm_velocity_topics` 与 `arm_namespaces` 一一对应，读取 `commanded_*`、`measured_*`、`measured_valid`、`measured_age_ms` 和 `measured_frame_id`)
- `arm_action_topics` 中配置的 `geometry_msgs/msg/TwistStamped` 控制目标（只读采集）
- `/tf` (`tf2_msgs/msg/TFMessage`)
- `gripper_*_topics` 中配置的夹爪位置、力矩到位与告警话题。

两个 ROS 节点的订阅实体由 `rclpy.Node` 自身登记和销毁；不要覆盖或重复 append
`self._subscriptions`。在 Humble 中重复登记同一个 Subscription 会导致节点退出时二次销毁并抛出异常。

`/recording/manage` 是人工和 Pika 的会话控制入口，类型为 `realman_recording_msgs/srv/ManageRecording`。策略尝试另走 `/recording/attempt`（见下文“策略尝试自动录制与偏离打点”）。录制平台不提供 `recording/manage_session` Action；网页也只读取状态，不发起录制控制：

| 命令 | 所需字段 | 行为 |
| --- | --- | --- |
| `PREPARE` | 可选 `record_cameras`（默认应为 `true`） | 只返回所有设备预检诊断，不创建 session；供上游在 START 前展示/诊断。 |
| `START` | `profile`，可选 `task`、`duration_sec`、`record_cameras`、`start_at_walltime_ns` | 服务端始终自行执行与本次请求相符的预检；独立 `PREPARE` 不是强制前置。零时间戳立即开始，非零时间戳预约到 ROS 2 `SYSTEM_TIME`，届时自动重新预检。`duration_sec=0` 表示录到 STOP，但仍受 `max_session_sec` 上限约束（见下文“防止录制失控”）。 |
| `STOP` | 无 | 停止当前原始录制并收尾 MCAP。 |
| `ADOPT` | `session_id` | 仅接受 `READY` 且无 MCAP 写错误的 session；立刻返回，并异步请求 LeRobot 转换。导出器完成前，该任务会明确记录失败而非伪造数据集。 |
| `DISCARD` | `session_id` | 标记 session 为 `DISCARDED`，禁止导出；原始文件保留用于审计和人工复核。 |

Service 的采用返回表示“导出任务已接受”，不是“数据集已生成”。最终状态存于对应 `manifest.json` 的 `export.state`（`QUEUED`、`RUNNING`、`SUCCEEDED` 或 `FAILED`）。在 LeRobot 导出器落地前，`FAILED` 是预期且诚实的结果。

所有 raw receipt、MCAP record time，以及 session 创建/结束、ADOPT 和导出审计字段都使用 ROS 2 `SYSTEM_TIME` epoch nanoseconds；仅倒计时使用本地单调时钟，不能用于跨传感器或离线数据对齐。

相机 JPEG 有界队列的 `dropped` 是可审计的质量指标，不会阻塞采集；但 JPEG 编码或文件写入的 `errors` 是 durability failure。任一路出现该错误，STOP 会将 session 标记为 `FAILED`，因而不能 ADOPT/export。

session manifest、相机 `media-index.json` 和 LeRobot `lerobot-v3.json` receipt 都采用原子 JSON 替换；掉电或进程中断不会留下被回放器当作有效结果的截断 JSON。

### 防止录制失控

2026-12-08 到 12-10 连续三个 `duration_sec=0` 的会话没人停，分别录了约 16 小时、1 天、5 小时，带相机时每小时约 18 GB，三次都把 SJDrealman 的硬盘写满。发起方没能查到，因为 recorder 当时不记录请求。现在有三道保护：

- **请求日志**：`/recording/manage` 的每个命令都以 INFO 写一行 `recording service <命令> ... clients=[...]`。START/PREPARE 带上 `profile`、`task`、`duration_sec`（0 标注 `unlimited`）、`record_cameras` 和预约时间；`clients` 列出当时持有该服务客户端的节点。Humble 的服务回调拿不到调用方，所以这里列的是“可能的调用方”：常驻的 `/recording_web_bridge`、`/pika_episode_trigger`，以及 `ros2 service call` 临时建的 `/_ros2cli_requester_realman_recording_msgs_ManageRecording`；用 `python3 -m realman_recording.recording_service_client` 发的请求显示为 `/recording_service_client`。会话开始和停止也各写一行，停止那行带原因（`upstream stopped recording`、`countdown elapsed`、`max_session_sec (1800 s) reached` 或磁盘不足）。
- **最长时长 `max_session_sec`**（仓库配置 1800 s）：所有会话，包括 `duration_sec=0` 和策略尝试自动录制，都在这个时间后自动停止，停止后是正常的 `READY`。设为 0 关闭。
- **磁盘下限 `stop_free_space_bytes`**（仓库配置 10 GB）：录制中每 5 s 检查一次 `recording_root` 所在磁盘的剩余空间，低于下限就停止会话并记 WARN。它必须小于开始录制的预检门限 `min_free_space_bytes`（仓库配置 20 GB），否则刚通过预检的会话会在第一次检查时就被停掉，节点启动时会对此告警。设为 0 关闭。

排查谁开始了录制：在录制容器里看 `docker logs realman_pi-realman_recording-1 | grep "recording service START"`。

`/recording/status` (`RecordingStatus`) 是网页状态的唯一权威来源。倒计时由 recorder 的单调时钟计算，浏览器仅显示它，不能用前端定时器决定结束录制。

网页控制台与 :8765 共用浅色设计系统：顶部显示连接与 session 状态，上方为低清相机网格，下方按机械臂展示连接状态与关节值。坐标状态只允许有限的数值字段进入浏览器，非法 JSON、未知字段和非有限值会被丢弃。预览图片按时间戳增量刷新，不会随每次状态快照重复重载；WebSocket 断开时只影响操作台，不影响录制节点。

## 策略尝试自动录制与偏离打点

行为树 PolicyRun 每次尝试在 `/recording/attempt` 上发两条 `AttemptEvent`：预检通过、准备激活策略时发 `START`，尝试结束（或被 halt）时发 `RESULT`。recorder 收到 `START` 后，用 `auto_record_profile`（默认 `policy_rollout`）走和 `/recording/manage` 相同的串行 START 路径开录，`duration_sec` 设为尝试的 `max_duration_sec` 加 `auto_record_stop_margin_sec`；收到同一个 `attempt_id` 的 `RESULT` 后写结果并停录，`auto_record_adopt_on_stop` 打开时立即 ADOPT 导出。

- 已经有 session 在录（人工或 Pika 开的）时，这次尝试不录，计数 `auto_record.ignored_busy`；预检失败也不录，原因写在 status 的 `auto_record_last_error`。尝试本身照常运行。
- 没收到 `RESULT` 就停录（超时、手动 STOP、节点退出）时，结果记为 `no_result`。
- `lerobot_profile_repo_ids` 按 profile 选导出数据集：`policy_rollout` 导出到 `realman/pi05-policy-rollouts`，其余 profile 仍用 `lerobot_repo_id`，策略数据不会混进遥操作数据集。每个数据集是 `lerobot_export_dir` 下以 repo_id 命名的子目录；如果 `lerobot_export_dir` 本身就是一个数据集（直接含有 `meta/info.json`），导出器会把任何 episode 都追加进它，所以这时路由到其他数据集的 session 一律导出失败（export `FAILED`，说明里写明原因），不会写进遥操作数据集，需要把 `lerobot_export_dir` 改成上一级目录。

录制期间，:8765 的现场打点以 `QualityMark` 发到 `/recording/quality_mark`。recorder 把每条打点原样写进 MCAP，同时合成偏离区间，实时写进 `manifest.partial.json` 的 `quality` 块。尝试结果写进 `quality.attempt`，并作为机器写入的 `auto` 标签（`success`、`failure_reason`、`policy_task`、`attempt_id`）出现在标签编辑器里；人工标签仍然优先。派生标签 `deviation_count` 是区间条数，只读。完整的标注规范、回放修改方法和 sidecar 格式见[策略运行偏离标注](./quality-annotation)。

## 配置和运行

权威配置是仓库根目录的 `config/ros/recording.yaml`，其中：

- `recording_root` 是运行时 session 根目录；容器默认 `/data/realman-recordings`；
- `max_state_queue` 是有界内存队列容量，满时必须计入丢失而不能阻塞订阅回调；
- `arm_namespaces` 与夹爪 topic 列表决定订阅集合；
- `preflight_required_topics` 决定非相机的 PREPARE 硬门限；可按任务加入力控、报警或 action topic，未列出的录制 topic 不会阻止开始；
- `synthetic_arms` 与 `synthetic_arm_joint_degrees`（每臂六个角度，按 `synthetic_arms` 顺序）声明**停放的机械臂**：
  在 `arm_namespaces` 里、但这台机器不录（例如 SJDrealman 的 m 臂断电）。三臂 schema 不变，数据仍可与真实三臂数据合并；
  该臂不再参与 PREPARE 的连接检查，它的 `/<arm>/joint_states` 也从必需 topic 中去掉（夹爪等其它 topic 照旧）。
  录制时停放位姿（弧度）写进 session 元数据 `synthetic_arms`；导出时只有该臂**完全没有样本**的流才被填充：
  `/<arm>/joint_states` 填停放位姿、`/<arm>/cartesian_velocity/state` 填零速度，时间轴取第一条真实臂的关节流；
  真实数据始终优先。导出回执 `export/lerobot-v3.json` 的 `synthetic_streams` 列出被填充的流。仓库默认不停放任何臂；
  没有这项设置时，断电臂会让 PREPARE 报 `topic_stale:/m/joint_states, arm_disconnected:m`，而导出也会报
  `required LeRobot v3 stream has no samples: /m/joint_states`；
- `preflight_alignment_trigger_sec` 是仅用于请求离线对齐的 receipt-walltime 差阈值；`alignment_enabled` 关闭时仍保留检测结论，但不请求后处理；
- `camera_ids` 和 `camera_image_topics` 必须一一对应；后者必须是 `sensor_msgs/msg/Image` 的绝对 topic 名称；
- `web_state_hz` 是网页快照上限，不是采样或图像帧率。
- `preflight_max_age_sec`、`preflight_valid_sec` 和 `min_free_space_bytes` 是开始录制前的硬性预检阈值；
- `max_session_sec` 和 `stop_free_space_bytes` 是录制中的失控保护（见“防止录制失控”），0 关闭；
- `cartesian_command_frames` 必须与上游 `TwistStamped.header.frame_id` 一致；当前三臂控制器使用
  `l/m/r/work/cell`，若控制器切换 base/tool frame，必须同步修改配置，导出器会拒绝混用；
- `gripper_limits_topics` 提供 `夹爪状态` 开合度所用的实时开/闭位，留空（`[""]`）时网页只显示原始位置；
- `preview_*` 是 Web 独立预览限制，`preview_enabled=true` 才启动低清 JPEG 重压缩 worker；
- `camera_expected_fps`（一个值用于所有相机，或与 `camera_ids` 一一对应；≤0 表示不判低帧率，默认 `[30.0]`）、`camera_rate_window_sec`（默认 2.0）、`camera_stale_after_sec`（默认 1.0）、`camera_low_fps_ratio`（默认 0.7）决定相机格子的帧率/新鲜度判定，只影响网页显示，依赖 `preview_enabled=true`；
- `pika_sides`、`pika_pose_topics`、`pika_command_velocity_topics` 是 `Pika 运动 3D` 窗口的只读输入，长度须一致（命令列表可为空），不进入录制数据；
- LeRobot Web 回放已接入；Rerun 离线回放暂缓，不影响实时展示、原始数据录制或 LeRobot 导出。

默认随 `./rm65 up` 一起启动（`realman_recording` 容器）；回放页在 `http://127.0.0.1:8770/`。Compose 将仓库
`recordings/` 挂载为容器 `/data/realman-recordings`，同时保留 `logs/` 挂载。网页默认绑定 `127.0.0.1:8770`，
在认证与反向代理完成前不要直接暴露到不可信网络。

仅需录制测试、且已有驱动 ROS 图运行时，也可单独启动：

```bash
source install/setup.bash
ros2 launch realman_recording recording.launch.py \
  recording_root:=/absolute/path/to/sessions
```

独立容器入口为：

```bash
docker compose up realman_recording
```

独立 launch 会创建 `logs/YYYYMMDD_HHMMSS/` 并设置 ROS 2 官方节点日志目录；使用 rcutils 彩色输出，不应添加自定义日志重定向。

## LeRobot 转换并行

一个 episode 的转换时间几乎都花在图像上：每帧每路相机先解码一张归档 JPEG，再由 SDK 的 `add_frame` 重编码成临时 PNG，最后才交给视频编码器。串行跑时三路 640×480 约 30 ms/帧。并行分三层，参数都在 `config/ros/recording.yaml`：

| 层 | 参数 | 作用 |
| --- | --- | --- |
| session 之间 | `export_workers`（3） | 多个 session 同时做 MCAP 读取、对齐和 FK；同一数据集的追加（帧写入、`save_episode`、`finalize`）仍由数据集旁的 `fcntl` 锁串行，不同 `repo_id` 的数据集互不阻塞。 |
| episode 内图像 | `export_image_workers`（8） | `lerobot_image_pipeline.py`：线程池按帧序预解码 JPEG（最多领先 2×workers 帧），同时开启 LeRobot 自带的线程版 `AsyncImageWriter` 并行写 PNG。Pillow 编解码时释放 GIL，因此线程比进程快（进程要 pickle 每帧约 1 MB 的数组）。`0` 恢复原来的完全串行。 |
| 视频编码 | 无（SDK 内置） | `save_episode(parallel_encoding=True)` 已经是每路相机一个进程。 |

两处保护：SDK 的 PNG 队列没有上限，导出器在队列超过 `4 × workers × 相机数` 张时等待，内存不随 episode 长度增长；SDK 的 `write_image` 写失败只打印不抛错，所以 `save_episode` 前会检查每一张暂存 PNG 都存在且非空，缺帧直接让导出 `FAILED`，而不是让编码器悄悄少一帧。

本地实测（Apple M 系列 10 核，LeRobot 0.4.4，3 路 640×480、1200 帧，走真实 `_add_v3_frames` + `save_episode`）：串行 57.1 s（图像暂存 34.8 s + AV1 编码 22.4 s），`export_image_workers: 8` 为 27.9 s（暂存 7.0 s + 编码 20.8 s）；两种方式的 PNG 像素、parquet 表和每路视频帧数（1200）完全一致。剩下的大头是 AV1 编码，已经按相机并行。

不使用 SDK 的 `streaming_encoding`（边加帧边编码、跳过 PNG）：同一基准里它更快（15 s），但其中一路相机的视频只有 1199 帧，训练数据不能接受丢帧。

## 实现状态与后续清单

下列核心边界已经实现；剩余条目是必须在 Humble、LeRobot SDK 和真实设备
环境完成的集成验证，不应通过伪造依赖标记为成功：

1. `state_archive.py`（已接入）：用 `rosbag2_py` 的 `SequentialWriter` 以 `storage_id="mcap"` 建 topic、序列化消息并在收尾时关闭 writer；bag 记录时间取 receipt wall-clock 纳秒。session manifest 的成对 wall/monotonic 起始锚点供导出换算媒体时间轴；没有 `header.stamp` 的话题只可使用 receipt 时间。
2. `camera_workers.py`（已接入）：每路 ROS `Image` 回调只把原始消息放入独立有界队列，JPEG 编码和落盘均在 archive worker 中执行；STOP 时按每帧 receipt 及每路 `accepted/dropped/errors` 统计写入 `media-index.json`。低清预览使用另一个限 FPS、限分辨率、只保留最新 JPEG 的 worker。录制平台不支持 RTSP/ffmpeg 输入。
3. `web_server.py` 与 `static/index.html`（已接入）：预览使用独立 endpoint；只读 Three.js/URDF 三臂 viewer 已实现（参考 web_control 的 urdf-loader 方案，把 `/l|m|r/joint_states` 实时套到 URDF 模型）。回放页只读取已完成的 LeRobot v3，前端源在 `web/`，经 `npm run build:recording`（Vite，`config/recording/vite.config.mjs`）构建到 `static/`。
4. `lerobot_exporter.py`：ADOPT 后在 ROS executor 外读取 MCAP/JPEG，以配置的 SYSTEM_TIME 网格对齐，使用 `lerobot==0.4.4` 追加 canonical v3 episode。它保存关节位置/派生速度、URDF FK EE pose/velocity、夹爪位置、真实 Cartesian command 和 quality；EE 速度优先用驱动实测的 `/<arm>/cartesian_velocity/state`：话题列表取自该 session 录制时写进 manifest 的 `canonical_config.arm_velocity_topics`（空列表就是空，不会被今天的配置补上；只有没有这个键的旧 manifest 才退回 `recording.yaml`），没有实测流时才用 FK 最短弧差分估计，回执 `generator_versions.ee_velocity` 分别记为 `driver_measured_v1` / `quaternion_shortest_arc_v1`。2026-11-18 之前 recorder 的 ADOPT 导出漏传了这些话题，所以此前的 episode 都是 FK 估计；同一数据集里两种来源会并存，按回执区分。不会把 π0.5 的 state/action 向量当作原始事实。某一臂的 `arm_action_topics` 流在整段 episode 内没有样本（从未被下发指令）时，导出器按「指令速度恒为零」补齐该臂 6D 动作，而不是拒绝导出：手动录制三臂皆空、双主臂遥操作时非遥操作臂皆空都据此通过；关节/夹爪/实测速度等状态流仍是硬性必需，缺失依旧报错。集合导出目录会按 `repo_id` 选择稳定子目录，已初始化的 `meta/info.json` 则原地续写。训练读取图像时应显式选择 `video_backend=\"pyav\"`；当前容器已验证 SDK reload 和 π0.5 adapter smoke，OpenPI one-batch 仍待训练环境。
5. `lerobot_web_replay.py`：提供只读 LeRobot episode catalog 和按需图像解码；默认最多缓存 4 个空闲 dataset 句柄，按 LRU 淘汰；同一 episode 的 SDK 读取经独立锁串行化，正在使用的句柄固定到读取结束。高并发时活跃句柄可令缓存暂时超过 4 个，读操作结束后重新收敛。Web handler 将 SDK 读取和 JPEG 解码移到工作线程，避免慢回放请求阻塞实时快照；`replay.py`（已并入 `realman_recording` 包）仍是后续 Rerun 回放实验骨架，当前不作为验收路径。
6. 已在工控机临时 recording 容器完成 colcon、recorder/Web bridge 启动、`/healthz`、空数据集 `/api/lerobot`、失败 PREPARE 边界和 Domain 65 下 3 秒 state-only MCAP 录制（819 条消息、无 drop/write error）；另有隔离 ROS graph 的合成 Service→MCAP→DISCARD 集成测试、SIGKILL 活跃 recorder 后由新 recorder ROS 节点恢复 manifest 的进程级测试，以及用 LeRobot SDK fixture 完成 HTTP list/summary/frame/JPEG 回读。WebSocket 慢客户端自动回归使用独立 asyncio loop 和阻塞 client，验证 producer 非阻塞、快照合并及超时清理。待真机验收包括四路相机成功录制和真实 episode ADOPT/导出/回放；待故障注入包括真实磁盘耗尽（当前仅有 writer `OSError` 注入）。

录制包由基础镜像 `rm65-humble-rviz:local` 直接构建：`config/docker/ros2-humble-rviz.Dockerfile` 已把
`realman_recording` / `realman_recording_msgs` 加入 colcon 构建清单，并安装 ffmpeg、MCAP storage
plugin、CPU PyTorch、LeRobot、Pillow 与 PyArrow。没有独立的 `rm65-recording` overlay 镜像；
`./rm65 up` 会把录制 recorder 与回放网页随三臂驱动、Web control 一起启动：

```bash
./rm65 build    # 重建 rm65-humble-rviz:local（含录制包与全部依赖）
./rm65 up       # 启动三臂驱动、Web control、录制 recorder + 回放网页（127.0.0.1:8770）
```

启动前用 `ros2 bag list storage | grep -x mcap` 检查插件；回放/导出环境还需确认 Python 能导入
`lerobot`、`PIL` 和 `pyarrow`。

在安装了 `website/` npm 依赖和 Playwright Chromium 的开发机上，可运行回放浏览器回归（桌面与窄屏各一例）：

```bash
cd website
node_modules/.bin/playwright test --config ../config/recording/playwright.config.mjs
```

## LeRobot 对齐策略（以图像为基准）

不同数据流频率不同，导出以图像曝光/到达时间戳为主轴，逐帧反推其余流。MCAP 的记录时间是 ROS 2 callback receipt wall time；session manifest 保存同一时刻的 wall/monotonic 锚点，导出器在需要媒体单调时间轴时从该映射换算：

| 数据种类 | 典型频率 | 对齐策略 |
| --- | --- | --- |
| 图像（RGB） | 每路 15 Hz（当前配置） | 基准（anchor），导出帧时间轴；多路相机不会合并成更高频率。默认配置录制左、右腕部相机和全局 D435 三路，middle 相机恢复后在 `config/ros/recording.yaml` 的 `camera_ids` / `camera_image_topics` 补回即为四路。 |
| 机械臂（State/Action） | 约 30 Hz（驱动 `state_publish_rate`） | 线性插值；仅在相邻样本间隔不超过 `max_gap_ns` 时允许。 |
| 夹爪（Gripper） | 约 20 Hz（当前驱动） | 开关量默认 `FORWARD_FILL`（最后一个因果状态）；可显式选 `NEAREST`；连续力控夹爪用线性插值。 |

所有 anchor 和样本时间戳均为 ROS 2 `SYSTEM_TIME` wall-time 纳秒，必须非空且严格递增；重复、乱序、非整数时间戳会拒绝导出。线性流要求每个样本具有相同的有限数值维度，避免关节向量静默截断。`max_gap_ns` 由 exporter 按数据流配置：超过间隔的插值或保持会失败，调用方必须舍弃该图像帧或把它显式标为缺失，而不能伪造训练观测。

实现位于 `realman_recording/lerobot_align.py`：`align_series()` 对单流按策略对齐，
`align_streams()` 把多流对齐到同一组图像 anchor 生成逐帧行；`STREAM_POLICIES` 在
`lerobot_exporter.py` 中声明默认策略。

## 验证基线

实现 TODO 前只能验证接口与隔离边界：

```bash
python3 -m compileall src/recording
python3 -m pytest src/recording/realman_recording/test
docker compose config
```

实现完成后应在 Humble 容器运行 `colcon build`/`colcon test`，然后确认：MCAP 可由 rosbag2 读取、JPEG 帧与 media-index receipt 一致、关闭浏览器不会增加状态队列丢失、导出的 LeRobot 数据集可被目标版本加载。

## 真实 ROS 图只读探针

在工控机或 Humble 容器中可用 `recording_runtime_probe` 检查录制服务是否存在、图像/机械臂/夹爪 topic 是否持续到达及其接收频率。该命令只创建订阅和 service client，从不发送 `ManageRecording` 请求，因此不会改变录制状态：

```bash
source /opt/ros/humble/setup.bash
source /opt/rm65_ws/install/setup.bash
ROS_DOMAIN_ID=65 recording_runtime_probe --duration-sec 5 \
  --image-topic /camera_left/color/image_raw \
  --image-topic /camera_middle/color/image_raw \
  --image-topic /camera_right/color/image_raw \
  --image-topic /camera_global/d435/color/image_raw \
  --arm-topic /l/joint_states --arm-topic /m/joint_states --arm-topic /r/joint_states \
  --gripper-topic /gripper_left/position \
  --gripper-topic /gripper_mid/position \
  --gripper-topic /gripper_right/position \
  --device-status-topic /camera_left/device_status \
  --device-status-topic /camera_middle/device_status \
  --device-status-topic /camera_right/device_status
```

输出为 JSON，包含 `/recording/manage` 是否可用、最近的 `RecordingStatus`、每个 topic 的样本数和接收频率；服务不可用时退出码为 `2`。实际 topic 名称应以 `ros2 topic list` 和 `config/ros/recording.yaml` 为准。该探针不能替代 PREPARE：PREPARE 仍负责新鲜度、连接状态、磁盘、MCAP backend 和配置化 `preflight_required_topics` 的准入判断。

`--device-status-topic` 仅用于 Orbbec 的可选诊断，输出每路 `device_online`、
`connection_type` 和 `color_frame_rate_cur`；D435 不提供该消息时不要传此参数。

真机部署还必须确认运行中的节点已经切换到当前接口。执行 `ros2 node info
/recording_recorder` 时应看到 `/recording/manage` Service，不能再看到旧的
`/recording/manage_session` Action；若旧 Action 仍存在，表示工控机仍在运行旧的
install，需要重新构建并 source `realman_recording` 与 `realman_recording_msgs`。
相机健康也不能只依据 publisher 数量：应同时读取每路 Orbbec 的
`/<camera>/device_status`，确认 `device_online=true` 且
`color_frame_rate_cur>0`，再确认 `color/image_raw` 能收到真实帧。多路相机全部降为
USB2 480M 时可能出现节点存在但某一路实际帧率为 0 的带宽问题；应先恢复独立 USB3
链路，再运行 recorder PREPARE。
