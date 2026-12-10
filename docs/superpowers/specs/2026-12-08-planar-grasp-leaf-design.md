# 2D 俯视平面抓取：行为树叶子与识别服务对接文档

- 日期：2026-12-08
- 状态：接口已定稿，交外包实现
- 基线：`main` @ `2c2a8ad1`（PR #137 之后）。所有引用的文件路径以该提交为准。

## 0. 一句话

在机械臂停在俯视拍照位时，用**腕部 RGB-D 相机**拍一帧，由**可替换的 2D 检测器**在图像里给出抓取点和夹爪角度，服务端把它变成**夹爪竖直向下**的抓取位姿（x, y, z, yaw）并求好逆解；行为树叶子 `DetectPlanarGraspTarget` 调用这个服务，把结果写到黑板，**输出端口与现有 6D 叶子 `DetectPose6dTarget` 完全相同**，因此树里后续的 `MoveJ`、夹爪节点不用改，换一个节点名就能在 6D 抓取和 2D 抓取之间切换。

识别过程**不让机械臂运动**；运动由树里后续节点完成。

## 1. 交付范围

### 1.1 必须交付

| # | 内容 | 位置 |
|---|---|---|
| D1 | Action 定义 `DetectPlanarGrasp.action`（第 4 节，逐字采用） | `src/driver/realman_msgs/action/` + 该包 `CMakeLists.txt` |
| D2 | 识别服务 ROS 2 Python 包 `planar_grasp_perception`（第 5、6 节） | `src/perception/planar_grasp_perception/` |
| D3 | 检测器插件接口 + `stub` 检测器（第 5 节） | 同上 |
| D4 | 服务配置文件（第 7 节） | `config/ros/planar_grasp_perception.yaml` |
| D5 | BT 叶子 `DetectPlanarGraspTarget`（第 8 节）并在执行器注册 | `src/behavior/realman_bt/` |
| D6 | launch 文件与 Docker Compose 接入，方式照搬 `pose6d_perception` | `src/perception/planar_grasp_perception/launch/`、`config/docker/compose.yaml` |
| D7 | 测试（第 10 节） | 各包 `test/` |
| D8 | 开发者文档（第 11 节） | `website/docs/development/` 等 |

### 1.2 不在本次范围

- 真正的检测模型（YOLO/SAM2 最小外接矩形、GG-CNN 等）。本次只交 `stub`，但接口必须能让后续模型**不改服务端其它代码**接入。
- 全局 D435 相机；斜向（非竖直向下）抓取；抓取后的运动、夹爪控制、抓取成功判断（树里已有 `MoveJ`、`GripperReady`、`WhileGraspHeld`）。
- `:8765` 网页上的 2D 结果可视化。
- 真机标定与现场调参（由我方完成）。

## 2. 必读参考（照着写，风格保持一致）

| 参考 | 用途 |
|---|---|
| `src/driver/realman_msgs/action/DetectGraspTarget.action` | 6D 版 action，字段命名、`reason` 风格的模板（全文见附录 A.4） |
| `src/behavior/realman_bt/include/realman_bt/detect_pose6d_target_node.hpp`、`src/.../detect_pose6d_target_node.cpp` | **叶子实现模板**：发送/轮询/超时宽限/服务忙重发/halt 取消/被丢弃 goal 的取消，全部照搬 |
| `src/behavior/realman_bt/test/test_detect_pose6d_target_node.cpp` | 叶子测试模板（假 action server） |
| `src/behavior/realman_bt/src/realman_bt_executor_node.cpp` | 节点注册：`factory_.registerNodeType<...>("...")` |
| `src/perception/pose6d_perception/pose6d_perception/capture.py`、`rgbd.py`、`frames.py`、`ik.py`、`config.py`、`node.py` | 冻结帧采集、深度配准、位姿/矩阵工具、IK 端口、配置加载、节点结构。**优先 import 复用，不要复制粘贴** |
| `config/ros/pose6d_perception.yaml` | 配置风格、相机 profile、夹爪几何、IK 关节限位 |
| `config/ros/camera_extrinsics.yaml` | 手眼标定（`T_flange_color`） |
| `website/docs/development/pose6d-perception.md` | 文档写法模板 |
| `CLAUDE.md`、`website/docs/development/index.md` | 仓库约定（配置位置、日志、文档即功能的一部分） |

## 3. 总体结构与数据流

```
BT: DetectPlanarGraspTarget ──goal──▶ /planar_grasp_perception/detect_planar_grasp (action)
                                          │
              ┌───────────────────────────┴──────────────────────────────┐
              │ planar_grasp_perception 节点                                │
              │ 1 capture : 冻结一帧 RGB + 配准深度 + 拍照时关节角（复用 pose6d capture）│
              │ 2 detect  : detector.detect(rgb, depth, K, object_class)      │
              │             → [PlanarGraspCandidate(u, v, 角度, 宽度px, 分数)]    │
              │ 3 project : 像素 → base 坐标、yaw、物理宽度、grasp/prepare 位姿    │
              │ 4 ik      : /<arm>/solve_ik，yaw 与 yaw+π 两个解都试              │
              │ 5 select  : 过滤 + 排序，返回最好的一个                           │
              └───────────────────────────┬──────────────────────────────┘
BT 黑板 ◀── prepare_pose / prepare_joint_degrees / grasp_pose / grasp_joint_degrees / grasp_width_m / reason
```

**分工原则**：检测器只负责“图像里哪里、什么角度、多宽”（纯像素层面）；所有几何（反投影、坐标变换、yaw、物理宽度、位姿、IK、筛选）都在服务端统一完成，检测器不接触 ROS、TF、标定、IK。


### 3.1 用到的全部 ROS 接口

标 ★ 的是**非 ROS 2 官方类型**（或官方类型里装了自定义内容），完整定义见**附录 A**；其余为 ROS 2 Humble 自带类型，不再展开。

| 接口 | 方向（相对识别服务） | 类型 | 说明 |
|---|---|---|---|
| `/planar_grasp_perception/detect_planar_grasp` | 提供（action server） | ★ `realman_msgs/action/DetectPlanarGrasp` | **本次新增**，定义见第 4 节 / 附录 A.1 |
| `/<arm>/solve_ik` | 调用（service client） | ★ `realman_msgs/srv/SolveIk` | 机械臂驱动提供的逆解，附录 A.2 |
| `/<arm>/coordinates/state` | 订阅 | ★ `std_msgs/msg/String`，`data` 是驱动自定义的 JSON | 当前工具/工件坐标系状态，用于 `tool_mismatch` 检查，附录 A.3 |
| profile 的 `color_topic` / `depth_topic` | 订阅 | `sensor_msgs/msg/Image` | 彩色 `rgb8`/`bgr8`，深度 `16UC1`（毫米）或 `32FC1`（米），复用 `rgbd.image_array` 处理。注意它返回的彩色图是 **BGR** 顺序，交给检测器前要转成 RGB（第 5 节） |
| profile 的 `color_info_topic` / `depth_info_topic` | 订阅 | `sensor_msgs/msg/CameraInfo` | 内参 |
| profile 的 `joint_topic`（`/<arm>/joint_states`） | 订阅 | `sensor_msgs/msg/JointState` | 拍照时关节角、静止判断 |
| TF | 查询 | `tf2_ros` | 彩色/深度光学坐标系之间的变换，复用 pose6d 的 capture |
| BT 叶子 → 识别服务 | 叶子是 action client | ★ `realman_msgs/action/DetectPlanarGrasp` | 同第一行 |

仅作**参考模板**、实现中不需要调用的 ★ 类型：`realman_msgs/action/DetectGraspTarget`（6D 版，附录 A.4）。

## 4. Action：`realman_msgs/action/DetectPlanarGrasp.action`（逐字采用）

```
# One top-down planar grasp detection for a parallel gripper: capture one wrist RGB-D frame while the arm
# is parked at a top-down view, let the configured 2D detector propose grasp centres/angles/widths in the
# image, back-project them with depth into <arm>/base_link, build a vertical (TCP +Z pointing down) grasp
# rotated by yaw about base Z, solve IK and pick the best reachable one. Nothing moves.
# Poses are the gripper TCP (tool tcpgrip, flange +Z 0.25 m) in <arm>/base_link, metres, quaternion
# order w,x,y,z (same as ExecuteMotion and DetectGraspTarget).
string arm_id            # l, m or r; must match a served camera profile's arm
string object_class      # empty = any label; otherwise only candidates with this detector label
float64 timeout_sec      # whole detection budget, > 0
---
# ok | no_object | no_candidate | capture_failed | calibration_unavailable | detector_failed |
# depth_invalid | tool_mismatch | ik_unavailable | invalid_goal | canceled
string reason
string message
string observation_id
string detector                       # configured detector name that produced the candidates
string label                          # detector label of the selected candidate
float64 score                         # detector ranking score; not a probability
float64[2] grasp_pixel_uv             # selected grasp centre in the rectified colour image (px)
float64 grasp_yaw_rad                 # jaw closing direction about base +Z, after the +-pi choice
float64[3] prepare_position_m         # gripper TCP prepare_distance_m straight above the grasp (base +Z)
float64[4] prepare_quaternion_wxyz
float64[6] prepare_joint_degrees
float64[3] grasp_position_m           # gripper TCP at the grasp, grasp_depth_m below the top surface
float64[4] grasp_quaternion_wxyz
float64[6] grasp_joint_degrees
float64 object_width_m                # object extent along the jaw closing direction (opening needed)
int32 candidate_count                 # candidates that passed every check and have both IK solutions
int32 detection_count                 # detector candidates with valid depth at the grasp centre
---
string stage             # capture | detect | project | ik | select
```

### 4.1 `reason` 取值与含义

| reason | 何时返回 | BT 视角 |
|---|---|---|
| `ok` | 选出了目标，所有输出字段已填 | 成功 |
| `no_object` | 检测器没有给出任何（符合 `object_class` 的）候选 | **正常结束**：桌上没东西 |
| `no_candidate` | 有候选，但全部被筛掉（太宽、出工作空间、IK 无解） | **正常结束**：没有能抓的 |
| `capture_failed` | 规定时间内拿不到合格的冻结帧（无图像、无深度、时间戳超差、机械臂未静止） | 故障 |
| `calibration_unavailable` | 该 profile 的手眼标定缺失或与相机内参不符 | 故障 |
| `detector_failed` | 检测器抛异常、超时、输出不合法（NaN、越出图像） | 故障 |
| `depth_invalid` | 检测器给出了候选，但没有一个在抓取点处有有效深度（第 6 节第 1 步），典型原因是深度流未开启或被遮挡 | 故障 |
| `tool_mismatch` | 控制器当前工具不是 `tcpgrip` | 故障 |
| `ik_unavailable` | `/<arm>/solve_ik` 服务不存在或超时（与“无解”区分：无解属于 `no_candidate`） | 故障 |
| `invalid_goal` | `arm_id` 不是服务的臂、`timeout_sec <= 0` 等 | 故障 |
| `canceled` | goal 被取消 | — |

`message` 用一句人能读懂的话说明具体原因（例如 `3 candidates: 2 wider than 0.080 m, 1 out of workspace`）。

### 4.2 服务端行为约定

- 节点名 `planar_grasp_perception`，action 名 `~/detect_planar_grasp`，即全名 `/planar_grasp_perception/detect_planar_grasp`。
- 同一时刻只处理一个 goal；忙时**拒绝**新 goal（叶子会自行节流重发，见第 8 节）。
- 必须遵守 `timeout_sec`：超时按所处阶段结束——`capture` → `capture_failed`，`detect` → `detector_failed`，`ik` → `ik_unavailable`，`project`/`select` → `detector_failed`；`message` 写明 `timeout in <stage>`。
- 取消请求必须在当前阶段内尽快响应（检测器调用中可等它返回后再结束），结果 `reason=canceled`。
- 每进入一个阶段发一次 feedback（`stage`）。
- 支持一个节点服务多个 profile（左、右腕），与 `pose6d_perception` 的 `served_profiles` 相同；由 goal 的 `arm_id` 选 profile。

## 5. 检测器插件接口（Python）

放在 `planar_grasp_perception/detector.py`，**这是后续接入真实模型的唯一接缝**。

```python
from dataclasses import dataclass
from typing import Protocol
import numpy as np


@dataclass(frozen=True)
class PlanarGraspCandidate:
    u: float                 # grasp centre, column, px, in the rectified colour image
    v: float                 # grasp centre, row, px
    angle_image_rad: float   # jaw closing direction in the image: 0 = +u (right), +pi/2 = +v (down)
    width_px: float          # object extent along the closing direction, px, > 0
    score: float             # larger is better; only used for ranking
    label: str = ""          # class name; compared with goal.object_class
    mask: np.ndarray | None = None   # optional HxW bool, debug only; never required


class PlanarGraspDetector(Protocol):
    name: str

    def detect(self, rgb: np.ndarray, depth_m: np.ndarray, K: np.ndarray,
               object_class: str) -> list[PlanarGraspCandidate]:
        """rgb: HxWx3 uint8, RGB order, rectified.
        depth_m: HxW float32 metres registered to the colour image; 0 or NaN = no depth.
        K: 3x3 colour intrinsics. object_class: goal.object_class ('' = any).
        Return candidates in any order; [] when nothing is found. Raise on internal errors.
        Must not block longer than the configured detector timeout."""
```

规则：

- 检测器由配置按名字选择：`detector.name`；实现一个注册表 `make_detector(name, params: dict) -> PlanarGraspDetector`，未知名字在**启动时**报错退出。
- `params` 原样来自配置 `detector.params`，服务端不解释其内容。
- 检测器不得 import `rclpy`、不得读写 TF/标定/IK，以便离线单测。
- 服务端负责校验返回值：坐标在图像内、`width_px > 0`、数值有限；不合法 → `detector_failed`。
- 服务端负责 `object_class` 过滤（检测器可以提前过滤，但服务端仍会再过滤一次）。

### 5.1 `stub` 检测器

- `name = "stub"`，从 `params.candidates` 读一组固定候选（字段同 `PlanarGraspCandidate`，不含 `mask`）原样返回；`params.candidates` 为空则返回 `[]`。
- 测试里也可直接构造实例注入候选。
- 作用：不依赖任何模型即可端到端跑通服务和 BT。

## 6. 服务端几何处理（必须按此实现）

记号：`T_base_camera` 为拍照时刻 base → 彩色光学坐标系的变换（由拍照时关节角 FK × 手眼标定得到，复用 pose6d 的 `capture.freeze_frame` 结果）。光学坐标系约定：+Z 朝前，+X 朝右，+Y 朝下。

对每个合格候选：

1. **抓取点深度**：在 `(u, v)` 周围 `depth.patch_px × depth.patch_px` 的窗口内取有效深度（>0 且有限）的**中值** `d`；有效像素占比 < `depth.minimum_valid_fraction` 则该候选深度无效（不计入 `detection_count`）。
2. **反投影**：`p_cam = d · K⁻¹ [u, v, 1]ᵀ`，`p_top = T_base_camera · p_cam`（物体顶面上的点，base 坐标）。
3. **方向与宽度**：在图像里取 `(u, v) ± (width_px/2)·(cos a, sin a)` 两个端点，各自的相机射线与水平面 `z = p_top.z` 求交，得到 base 中的两点 `e1, e2`；
   - `object_width_m = |e2 − e1|`；
   - `yaw0 = atan2((e2 − e1).y, (e2 − e1).x)`。
4. **抓取姿态**（夹爪竖直向下）：TCP +Z = base `(0, 0, −1)`；夹爪闭合轴（配置 `gripper.closing_axis`，现场为 `y`）= base `(cos yaw, sin yaw, 0)`；
   - `closing_axis: y` 时：x = `(−sin yaw, cos yaw, 0)`，y = `(cos yaw, sin yaw, 0)`，z = `(0, 0, −1)`；
   - `closing_axis: x` 时：x = `(cos yaw, sin yaw, 0)`，y = `(sin yaw, −cos yaw, 0)`，z = `(0, 0, −1)`；
   - 旋转矩阵列为 `[x y z]`，转成四元数 `w,x,y,z` 输出（可用 `frames.to_pose`）。
5. **抓取位置**：`grasp = (p_top.x, p_top.y, p_top.z − grasp_target.grasp_depth_m)`，要求 `grasp_depth_m ≤ gripper.finger_depth_m`（启动时校验）。
6. **预备位**：`prepare = grasp + (0, 0, grasp_target.prepare_distance_m)`，姿态与抓取相同。
7. **筛选**（任一不满足即淘汰，并计入 `message` 的统计）：
   - `object_width_m + 2·gripper.clearance_m ≤ gripper.max_opening_m`；
   - `grasp` 与 `prepare` 都在 `grasp_target.workspace_m` 包围盒内。
8. **±π 对称**：二指夹爪 `yaw` 与 `yaw + π` 等价。两个都送 IK（第 9 步），保留按 `grasp_selection.joint_travel_weights` 计算的、相对拍照时关节角加权移动量更小的那个；输出的 `grasp_yaw_rad` 归一化到 `(−π, π]`。
9. **IK**：对 `prepare` 和 `grasp` 分别调用 `/<arm>/solve_ik`（★ `realman_msgs/srv/SolveIk`，定义与返回值解释见附录 A.2，`reference_type = BASE`），seed 为拍照时关节角；`grasp` 的 seed 用 `prepare` 的解。复用 `pose6d_perception.ik` 的端口和工具检查方式（工具检查读 ★ `/<arm>/coordinates/state`，见附录 A.3；工具不是 `tcpgrip` → `tool_mismatch`；服务不可用/超时 → `ik_unavailable`；无解 → 淘汰该候选），解必须在 `ik.joint_limits_degrees` 内。
10. **选择**：在通过全部检查且两个 IK 都有解的候选中取 `score` 最大者；分数相同取关节移动量小者。检测器没有候选 → `no_object`；有候选但全部深度无效 → `depth_invalid`；有深度有效的候选但全被淘汰 → `no_candidate`。

`observation_id`：每次识别生成唯一 id（与 pose6d 相同的格式即可）。

调试产物（可选，建议）：若实现，照 pose6d 的 `debug` 段落把 RGB、候选叠加图、`report.json` 写到 `$REALMAN_LOG_ROOT/planar_grasp/<run_id>/` 并限制保留数；不得写到仓库内。

## 7. 配置：`config/ros/planar_grasp_perception.yaml`

所有运行时配置只能放在仓库根 `config/` 下（仓库约定，详见 `.agents/skills/project-config-layout/SKILL.md`）。结构如下，默认值即为初版取值：

```yaml
# Top-down planar grasp perception for a parallel gripper (DetectPlanarGrasp action,
# BT leaf DetectPlanarGraspTarget). Units: metres, radians unless the key says _deg / _degrees, seconds.
version: 1
default_profile: right_wrist
served_profiles: [right_wrist, left_wrist]

# Camera profiles: same keys and meaning as config/ros/pose6d_perception.yaml (a copy, not a reference).
profiles:
  right_wrist:
    arm: r
    base_frame: r/base_link
    flange_frame: r/link_6
    color_topic: /camera_right/color/image_raw
    color_info_topic: /camera_right/color/camera_info
    depth_topic: /camera_right/depth/image_raw
    depth_info_topic: /camera_right/depth/camera_info
    color_frame: camera_right_color_optical_frame
    depth_frame: camera_right_depth_optical_frame
    joint_topic: /r/joint_states
    calibration: right_wrist        # key in config/ros/camera_extrinsics.yaml
  left_wrist:
    arm: l
    base_frame: l/base_link
    flange_frame: l/link_6
    color_topic: /camera_left/color/image_raw
    color_info_topic: /camera_left/color/camera_info
    depth_topic: /camera_left/depth/image_raw
    depth_info_topic: /camera_left/depth/camera_info
    color_frame: camera_left_color_optical_frame
    depth_frame: camera_left_depth_optical_frame
    joint_topic: /l/joint_states
    calibration: left_wrist

capture:            # same keys as pose6d_perception.yaml capture
  capture_timeout_sec: 5.0
  maximum_pair_skew_sec: 0.02
  maximum_capture_age_sec: 0.75
  settle_sec: 0.5
  maximum_joint_velocity_rad_sec: 0.01
  maximum_joint_state_age_sec: 0.25

detector:
  name: stub
  timeout_sec: 10.0
  params:
    candidates: []    # stub only: list of {u, v, angle_image_rad, width_px, score, label}

depth:
  patch_px: 7
  minimum_valid_fraction: 0.5

gripper:            # same keys as pose6d_perception.yaml gripper
  max_opening_m: 0.090
  finger_depth_m: 0.040
  clearance_m: 0.005
  closing_axis: y

grasp_target:
  tool_name: tcpgrip
  prepare_distance_m: 0.10
  grasp_depth_m: 0.015
  workspace_m: [[-0.50, -0.26, -0.15], [0.17, 0.22, 0.36]]   # re-measured on site by us

grasp_selection:
  joint_travel_weights: [0.001, 0.001, 0.001, 0.001, 0.001, 1.0]

ik:
  service_timeout_sec: 2.0
  joint_limits_degrees: [[-178, -130, -135, -178, -128, -360], [178, 130, 135, 178, 128, 360]]
```

配置在**启动时**完整校验（缺键、类型错误、`grasp_depth_m > finger_depth_m`、未知检测器名、`default_profile` 不在 `served_profiles` 等），失败则节点报错退出，不要等到第一个 goal 才发现。

## 8. BT 叶子：`DetectPlanarGraspTarget`

C++，`realman_bt` 包内，文件 `include/realman_bt/detect_planar_grasp_target_node.hpp`、`src/detect_planar_grasp_target_node.cpp`，在 `realman_bt_executor_node.cpp` 中以 `"DetectPlanarGraspTarget"` 注册。

### 8.1 端口

| 端口 | 方向 | 类型 | 默认值 | 说明 |
|---|---|---|---|---|
| `arm_id` | 入 | string | `r` | `l`、`m` 或 `r` |
| `object_class` | 入 | string | `""` | 空 = 任意类别 |
| `dry_run` | 入 | bool | `true` | 只校验端口，不发 goal，成功并把输出写成空串 |
| `timeout_sec` | 入 | double | `30` | 整次识别预算，> 0 |
| `prepare_pose` | 出 | string | | `x,y,z,qw,qx,qy,qz`（米） |
| `prepare_joint_degrees` | 出 | string | | `a,b,c,d,e,f`（度），`MoveJ` 的 `joint_degrees` 可直接读 |
| `grasp_pose` | 出 | string | | 同 `prepare_pose` |
| `grasp_joint_degrees` | 出 | string | | 同 `prepare_joint_degrees` |
| `grasp_width_m` | 出 | string | | 夹爪需要张开超过这个宽度 |
| `reason` | 出 | string | | action 结果的 `reason`；服务缺失、超时或结果非成功时写对应值 |

**输出端口名、格式必须与 `DetectPose6dTarget` 完全一致**，使用其中已有的 `formatPose`、`formatJoints`，不要另写一份。

### 8.2 状态语义（与 `DetectPose6dTarget` 完全一致）

- `SUCCESS`：`reason=ok`，全部输出已写入。
- `FAILURE` 且 `reason` 为 `no_object` / `no_candidate`：没有可抓的东西，这是循环的正常结束。
- `FAILURE` 其它：服务不存在、超时或服务端故障；`reason` 与 `message` 同时写入 `policy_failure_reason`（`recordPolicyFailureReason`），并记一条 `recordPolicyEvent(..., "ERROR", ...)`。
- **每次开始运行先清空所有输出**，失败绝不留下旧目标。
- 等待结果期间返回 `RUNNING`，不阻塞 tick。
- 叶子总等待时间 = `timeout_sec + kResultGraceSec(2.0)`；每次发送 goal 时带剩余时间，最小 `0.1 s`。
- 服务忙拒绝 goal 时，约 200 ms 后重发，直到截止时间。
- `halt`：取消 goal，不等结果；goal 尚未被接受时，接受后立即取消（照搬 6D 叶子的 `AbandonedGoalState` 处理）。
- 日志只用 `RCLCPP_*` 宏，不用 `printf`/`std::cout`。

### 8.3 实现建议：抽公共模板（推荐，非强制）

`DetectPose6dTarget` 中与 action 无关的 client 逻辑（发送、轮询、宽限、忙重发、halt 取消、被丢弃 goal 取消）可以抽成模板 `GraspDetectionLeaf<ActionT>`，两个叶子只各自实现“goal 怎么填、结果怎么写输出”。若这样做：

- `test_detect_pose6d_target_node.cpp` 必须**不改任何断言**而全部通过；
- 模板自身要有单独的测试。

不抽模板而直接按 6D 叶子写一份也可接受，但行为必须与第 8.2 节逐条一致。

### 8.4 树中用法示例

```xml
<Sequence name="planar_pick_prepare">
  <MoveJ arm_id="r" dry_run="{dry_run}" joint_degrees="{top_view_joints}"/>
  <DetectPlanarGraspTarget arm_id="r" dry_run="{dry_run}" timeout_sec="30"
                           prepare_joint_degrees="{grasp_prepare_joints}"
                           grasp_joint_degrees="{grasp_joints}"
                           grasp_width_m="{grasp_width_m}"/>
  <MoveJ arm_id="r" dry_run="{dry_run}" joint_degrees="{grasp_prepare_joints}"/>
  <MoveJ arm_id="r" dry_run="{dry_run}" joint_degrees="{grasp_joints}"/>
</Sequence>
```

与 6D 相同：`dry_run=true` 时叶子输出为空串，后面的 `MoveJ` 无法解析而失败，所以演练只能单独跑识别叶子。文档里要写明这一点。

## 9. 坐标与单位约定汇总

- 长度米、角度弧度（端口/字段名带 `_deg`/`_degrees` 的除外）、时间秒。
- 位姿都在 `<arm>/base_link`，是**夹爪 TCP**（工具 `tcpgrip`：法兰 +Z 0.25 m、无旋转）的位姿。
- 四元数顺序 `w,x,y,z`。
- 图像坐标：`u` 向右、`v` 向下，原点在左上像素中心；角度 `0` 指向 `+u`，`+π/2` 指向 `+v`。

## 10. 测试要求

全部测试必须能在 ROS 2 Humble 容器中通过 `colcon test` 运行，**不依赖真机、相机或 GPU**。

### 10.1 Python（`planar_grasp_perception/test/`，pytest）

- 几何：用已知 `K` 和 `T_base_camera` 构造场景，验证反投影位置、`yaw0`、`object_width_m`（误差 < 1 mm / 0.5°）。
- 姿态：`closing_axis` 为 x、y 时旋转矩阵正交、右手系、TCP Z 朝下、闭合轴方向正确。
- ±π 选择：构造 J6 接近限位的情况，确认选了移动量小的解，`grasp_yaw_rad ∈ (−π, π]`。
- 深度：窗口内有效像素不足 → 候选无效；中值正确；全部候选深度无效 → `depth_invalid`。
- 筛选：过宽、出工作空间、IK 无解分别被淘汰，`no_object` 与 `no_candidate` 区分正确。
- 检测器：`stub` 返回配置的候选；非法输出（NaN、越界、宽度 ≤ 0、抛异常）→ `detector_failed`；`object_class` 过滤。
- 配置：第 7 节列出的每种非法配置在加载时报错。
- 节点：用假 IK 服务 + 注入的冻结帧跑通一次 goal，覆盖 `ok`、`invalid_goal`、取消、超时、忙时拒绝。

### 10.2 C++（`realman_bt/test/test_detect_planar_grasp_target_node.cpp`，gtest）

照 `test_detect_pose6d_target_node.cpp`，至少覆盖：`ok` 写全部输出且格式正确；`no_object` 失败且输出为空；服务端故障写 `policy_failure_reason`；服务不存在超时；忙拒绝后重发成功；halt 时取消（含 goal 尚未被接受的情况）；`dry_run`；重新运行时先清空旧输出。

### 10.3 回归

- `colcon test --packages-select realman_msgs realman_bt planar_grasp_perception pose6d_perception` 全绿。
- 若抽了公共模板，6D 叶子测试不改断言全绿。
- `website` 的 `npm run build` 与 `npm run test:e2e` 通过。

## 11. 文档要求（功能的一部分，未写文档视为未完成）

- 新页面 `website/docs/development/planar-grasp-perception.md`（中文，结构参照 `pose6d-perception.md`）：用途、action 定义、`reason` 表、检测器接口与如何接入新检测器、配置说明、BT 叶子端口与示例、前提条件（深度需开启、标定、工具 `tcpgrip`、拍照位）、限制。
- 把新路由加到 `website/tests/site.spec.ts`。
- 更新 `website/docs/development/behavior-tree-nodes.md` 与 `website/docs/.vitepress/theme/bt/node-docs.ts`，加入 `DetectPlanarGraspTarget`。
- 文档与配置中不得出现账号、密码、私网 IP、主机名、token。

## 12. 仓库与提交约定

- 从 `main` 拉分支，例如 `feat/planar-grasp-leaf`；提交信息用 Conventional Commits（`feat(bt): ...`、`feat(perception): ...`）。
- 一个 PR，描述里列出：完成的交付项（D1–D8）、测试命令与结果、与本文档的任何偏离及原因。
- 不要修改 `.env`、`config/ros/realman_driver.yaml` 中的机器地址，不要提交任何机器相关文件。
- C++ 日志只用 `RCLCPP_*`；Python 节点用 `rclpy` logger。

## 13. 验收标准

1. D1–D8 全部交付，第 10 节测试全部通过，CI 绿。
2. Action 文件与第 4 节逐字一致（注释可补充，字段与顺序不变）。
3. 叶子输出端口名、格式、状态语义与 `DetectPose6dTarget` 一致：在第 8.4 节示例中把节点名换成 `DetectPose6dTarget`（并去掉 `object_class`）树仍然合法。
4. 新增一个检测器只需：新写一个实现 `PlanarGraspDetector` 的类、在注册表加一行、改配置 `detector.name`，不需改服务端其它代码。由评审人现场写一个示例检测器验证。
5. 真机验证（标定、工作空间、拍照位、现场调参）由我方在交付后完成；交付方配合修复在此过程中发现的与本文档不符的问题。

## 14. 已知前提与待现场确认（不阻塞开发）

- 腕部相机目前只开彩色（`wrist_cameras.mode: color`），深度需在现场开启；开发和测试一律用注入帧。
- `workspace_m`、`gripper` 尺寸、拍照位关节角由我方现场测量后填入配置。
- 俯视拍照位要求相机光轴大致竖直；第 6 节的水平面求交在相机倾斜时仍然成立，但倾角过大时宽度误差会变大，这属于现场调参，不需要在代码中处理。

## 附录 A：非 ROS 2 官方的接口类型

下列类型都定义在本仓库的 `realman_msgs` 包（`src/driver/realman_msgs/`）里，或者用官方类型承载了本仓库自定义的内容。外包方不需要另装任何第三方消息包；在 Humble 环境里 `colcon build --packages-up-to realman_msgs` 就能生成 Python 和 C++ 代码。

### A.1 `realman_msgs/action/DetectPlanarGrasp`（★ 本次新增）

完整定义见第 4 节，由交付方新建文件 `src/driver/realman_msgs/action/DetectPlanarGrasp.action`，并加进该包 `CMakeLists.txt` 的 `rosidl_generate_interfaces(...)` 列表。

生成后的引用方式：
- Python：`from realman_msgs.action import DetectPlanarGrasp`
- C++：`#include "realman_msgs/action/detect_planar_grasp.hpp"`，类型 `realman_msgs::action::DetectPlanarGrasp`

### A.2 `realman_msgs/srv/SolveIk`（★ 已有，只调用，不修改）

服务名 `/<arm>/solve_ik`（例如 `/r/solve_ik`），由机械臂驱动 `realman_robot_driver` 提供。文件 `src/driver/realman_msgs/srv/SolveIk.srv` 全文：

```
uint8 BASE=0
uint8 WORK=1
uint8 TOOL=2
uint8 reference_type
string reference_name
float64[6] seed_joint_degrees
float64[3] pose_position_m
float64[4] pose_quaternion_wxyz
---
bool success
int32 api2_status
float64[6] joint_degrees
string message
```

| 字段 | 本功能怎么填 / 怎么读 |
|---|---|
| `reference_type` | 填 `BASE`（0）：目标位姿是 `<arm>/base_link` 下的 TCP 位姿 |
| `reference_name` | 填 `"base"`（与 pose6d 的 `node.py` 一致） |
| `seed_joint_degrees` | 逆解种子，单位度：`prepare` 用拍照时关节角，`grasp` 用 `prepare` 的解 |
| `pose_position_m` / `pose_quaternion_wxyz` | 目标 **TCP** 位姿（米；四元数 w,x,y,z）。驱动按控制器**当前激活的工具**求解，所以位姿必须是 `tcpgrip` 的 TCP，不要自己再乘法兰到 TCP 的变换 |
| `success` | `true`：`joint_degrees` 有效（6 个关节，单位度） |
| `api2_status` | RealMan SDK 返回码。`success=false` 且 `api2_status == 1` 表示**无解**（该候选淘汰，计入 `no_candidate`）；其它非零值（-1 种子不合法、-2 四元数不合法等）视为 IK 故障 |
| `message` | 人读说明，放进结果 `message` |

`success=true` 的解还要检查：6 个值都是有限数，并且在配置 `ik.joint_limits_degrees` 之内，否则同样淘汰该候选。服务不存在或在 `ik.service_timeout_sec` 内没有应答 → `ik_unavailable`。这套解释和 `pose6d_perception/ik.py` 的 `DriverIkPort` 完全一致，建议直接复用。

### A.3 `/<arm>/coordinates/state`：`std_msgs/msg/String` 里装着自定义 JSON（★）

消息类型是官方的 `std_msgs/msg/String`，但 `data` 字段是驱动定义的 **JSON 字符串**，所以单独列出来。

- 发布者：`realman_robot_driver`（`realman_driver_node.py` 的 `_publish_coordinate_state`）
- QoS：`RELIABLE` + `TRANSIENT_LOCAL`，`KEEP_LAST` depth 1（latched）。**订阅端必须用同样的 durability**，否则启动后收不到最后一条状态。
- 发布时机：驱动启动时和每次工具/工件坐标系变化时，并不是周期发布。

`data` 解析后是一个对象，顶层字段如下（本功能**只用** `current_tool` 和 `tool_matched`）：

| 键 | 类型 | 含义 |
|---|---|---|
| `type` | string | 固定为 `"coordinate_state"` |
| `arm` | string | `l` / `m` / `r` |
| `motion_allowed` | bool | 坐标系配置是否允许运动 |
| `current_tool` | string | **控制器当前激活的工具名**，必须等于配置 `grasp_target.tool_name`（`tcpgrip`） |
| `tool_matched` | bool | **当前工具与期望配置是否一致**，必须为 `true` |
| `current_work` | string | 当前工件坐标系名 |
| `expected_tool` / `expected_work` | string | 配置里期望的工具 / 工件坐标系 |
| `matched` / `work_matched` | bool | 整体 / 工件坐标系是否一致 |
| `preferred_reference_type` | int | 0 BASE / 1 WORK / 2 TOOL |
| `preferred_reference_name` | string | |
| `preferred_reference`、`tool`、`work` | object 或 null | 坐标系详情，本功能不用 |
| `api2_status` | int | 最近一次坐标系操作的 SDK 返回码 |
| `message` | string | 说明 |

示例（只列本功能相关的键，实际消息还有上表其余键）：

```json
{"type":"coordinate_state","arm":"r","current_tool":"tcpgrip","tool_matched":true,"motion_allowed":true,"message":""}
```

检查规则（与 `pose6d_perception/node.py` 的 `_tool_problem` 一致）：从没收到过这条消息、JSON 解析失败、`current_tool != tool_name`、`tool_matched` 不是 `true`，任一情况都返回 `tool_mismatch`，并在 `message` 里写明当前工具名。解析失败的消息记一条 warning 后丢弃，不要让节点崩溃。

### A.4 `realman_msgs/action/DetectGraspTarget`（★ 已有，仅作参考）

这是 6D 版识别的 action，由 `pose6d_perception` 提供，`DetectPose6dTarget` 叶子调用它。本次实现**不需要调用它**，列出来只是为了对照命名和语义。文件 `src/driver/realman_msgs/action/DetectGraspTarget.action` 全文：

```
string arm_id            # l, m or r; must match the configured camera profile's arm
string object_id         # empty = default_object_id in config/ros/pose6d_perception.yaml
float64 timeout_sec      # whole detection budget, > 0
---
# ok | no_object | no_candidate | vision_failed | calibration_unavailable | capture_failed |
# tool_mismatch | ik_unavailable | invalid_goal | canceled
string reason
string message
string observation_id
string instance_id
string grasp_id                      # annotated contact region the grasp was built from
float64 score            # WAPR within-group score; a ranking, not a probability
float64[16] t_base_object            # row-major 4x4
float64[3] prepare_position_m
float64[4] prepare_quaternion_wxyz
float64[6] prepare_joint_degrees
float64[3] grasp_position_m
float64[4] grasp_quaternion_wxyz
float64[6] grasp_joint_degrees
float64 object_width_m
int32 candidate_count
int32 instance_count
---
string stage             # capture | segment | pose | screen | select
```

### A.5 BT 黑板（不是 ROS 消息，但属于自定义约定）

叶子之间通过 BT 黑板传递**字符串**，格式由本仓库约定：

| 键（端口） | 格式 | 示例 |
|---|---|---|
| `*_pose` | `x,y,z,qw,qx,qy,qz`（米，四元数 w 在前），由 `formatPose` 生成 | `0.312000,-0.041000,0.152000,0.000000,0.707107,0.707107,0.000000` |
| `*_joint_degrees` | `a,b,c,d,e,f`（度），由 `formatJoints` 生成，`MoveJ` 的 `joint_degrees` 端口直接读 | `-12.5,34.0,80.2,0.0,65.8,-90.0` |
| `grasp_width_m` | 单个小数（米） | `0.034` |
| `policy_failure_reason` | 失败说明字符串，用 `recordPolicyFailureReason(blackboard(), reason)` 写入 | `no_candidate: 3 candidates: 2 wider than 0.080 m, 1 out of workspace` |

小数位数以 `formatPose` / `formatJoints` 的现有实现为准，上面的示例只示意格式。
