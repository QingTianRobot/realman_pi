---
title: 工具坐标系（TCP）标定
description: 在 :8765 的 /tool-calib.html 用多点碰尖法标定某条臂某个工具的 TCP 位置，结果写回 config/ros/realman_coordinates.yaml，驱动立即重载无需重启。
---

::: warning 未在真机上验证
本页描述的接口与流程已通过代码审查和单元测试，但尚未在真实机械臂上完整运行过一次。已知行为标注为「代码行为」；测量精度、条件数阈值在真机上的感受和建议姿态数均有待现场确认。
:::

# 工具坐标系（TCP）标定

在 :8765 的 **工具标定** 页面（`/tool-calib.html`）用多点碰尖法标定某条臂某个工具的 TCP 位置，结果写回 `config/ros/realman_coordinates.yaml`，并让驱动立即重载该工具，无需重启。

只标位置：`pose.xyz_m` 会被改写；四元数、负载、质心、控制器坐标系名保持不变。

## 原理

每次采样，驱动服务 `/<arm>/coordinates/flange_pose`（`realman_msgs/srv/GetFlangePose`）返回法兰在 BASE 下的位姿 (Rᵢ, pᵢ)。驱动先做 FK 得到控制器**当前工具**的 TCP，再用控制器回读的工具值换算回法兰，所以采样与当前工具设置无关。尖端固定在同一点 P，工具偏移 t 满足：

```text
Rᵢ · t + pᵢ = P
```

把所有样本叠起来，最小二乘同时解出 t 与 P（`numpy.linalg.lstsq`）；每个样本的残差 ‖Rᵢt + pᵢ − P‖ 表示这一点贴合得好不好。

## 操作步骤

页面顶部的步骤条会根据当前样本自动显示“现在该做什么”，每一步都写明动作、原因和做完的判断标准；点已完成的步骤可以回看说明。

1. **选臂和工具**：选要标定的臂，以及“基于哪个工具”（另存为新工具时，新工具的姿态和负载从它复制）。采样读的是法兰位姿，控制器当前用哪个工具不影响结果。
2. **准备参考尖点**：在工作范围内固定一个尖的参考点（顶针、锥尖），确保不会被碰动。
3. **第一个样本**：用示教器、拖动示教或 :8765 点动，把工具尖端轻轻对准尖点，停稳后点 **采样当前位姿**。
4. **换姿态继续采样**：绕尖点转到明显不同的姿态再对准同一点、再采样；每次至少转 30°，换着绕不同的轴。表格的“与最近姿态差”列显示每个样本和最像的那个样本差多少度，小于 `min_pose_angle_deg`（默认 20°）时标黄，页面提示删除重采。
5. **检查结果**：没通过的检查会给出处理办法（排除残差最大的样本、补一个绕新轴的姿态等）。
6. **保存**：选 **覆盖**（写进当前工具）或 **另存为新工具**（见下节）。
7. **复测**：用同一个尖点再采 4 个姿态，页面用刚保存的值算出尖端位置，离散 ≤ `verify_max_spread_mm`（默认 0.5 mm）为通过。不通过时先核对 `flange_pose`（见“硬件核对”），不要直接再标一次。可以跳过。
8. **收尾**：页面列出需要重启才会用新值的服务。

> **切换“基于工具”会清空当前会话**：已采的样本全部清空，重新开始。会话和复测都保存在内存里，重启 web_control 容器后丢失。

## 另存为新工具

在“求解与保存”里选 **另存为新工具** 并输入名字：

- 名字字母开头，只含字母、数字、下划线，最多 9 个字符；不能是 `yes`、`no`、`on`、`off`、`true`、`false`、`null` 这类会被 YAML 读成布尔或空值的词；不能和该臂已有工具、工作坐标系重名。
- 名字同时作为 yaml 键和 `controller_name`，`ros_frame_id` 为 `<臂>/tool/<名字>`；`quaternion_wxyz`、`payload_kg`、`center_of_mass_m` 从“基于工具”复制，负载不同时请手改 yaml。
- 新工具块插在该臂最后一个工具后面，首行注释 `# tool-calib <时间> rms <x.xx> mm n=<N> (from <源工具>)`。
- 保存后驱动立即把新工具写进控制器，**不切换**当前工具。
- 门槛用 `offset_m`（|xyz| ≤ `max_new_tool_offset_m`，默认 0.5 m）代替“与现值差”，因为新工具可能比源工具长很多。

## 切换与设为默认

页面底部的工具列表标出“当前”（控制器正在用的）和“默认”（yaml 的 `default_tool`）：

- **切换为当前工具**：调用 `/<arm>/coordinates/select_tool`，立即生效；驱动重启或断线重连后回到默认工具。切到非默认工具时，运动用 SDK 的 IK（自定义 IK 按默认工具构建，每次会话会核对，不一致就回退）。切换后的新工具立即可以作为 ExecuteMotion/ExecuteTrajectory 的 TOOL 参考帧使用（驱动按当前内存配置校验参考帧名，不需要重启）。工具名未知或臂忙时切换请求被**拒绝**（refusal），既不写控制器也不影响运动权限；对比之下，控制器写失败（`change_tool_frame` 错误、验证不符）才会阻止运动。
- **设为默认**：改写 yaml 的 `default_tool`（同样先备份、sha 校验），再立即切换。自定义 IK、重连后的默认选择在驱动重启后才使用新工具。成功消息显示备份路径。
- **重载**（每行右侧按钮）：把该工具当前 yaml 值重新推进控制器，不切换当前工具。若切换提示"未知工具"，先点该工具行的"重载"把它加载进控制器，再切换。
- 新工具名要在行为树里使用，需重启行为树启动器；pose6d 和 3D 视图同样只在启动时读工具。

## 应用门槛

| 项 | 默认 | 用于 | 含义 |
| --- | --- | --- | --- |
| 有效样本数 | ≥ 4 | 覆盖、另存 | 未排除的样本 |
| 残差 RMS | 仅记录 | — | 贴合精度；不阻止保存，仅展示供参考 |
| 姿态条件数 | ≤ 20 | 覆盖、另存 | 姿态分散度；~10° 约 22（失败）、~30° 约 7（通过）；只绕一个轴转会发散 |
| 与现值差 | ≤ 50 mm | 覆盖 | 防止误操作；换了全新工具时用”另存为新工具” |
| 离法兰距离 | ≤ 0.5 m | 另存 | 防止明显离谱的解 |

阈值在 `config/ros/realman_web_control.yaml` 的 `tool_calibration:` 段（`min_samples`、`max_rms_mm`、`max_condition`、`max_delta_m`、`max_new_tool_offset_m`）。不提供强制应用。

残差 RMS 是**仅记录**项：超过 `max_rms_mm`（默认 1.0 mm）不会阻止保存，但页面在第 6 步会提示”建议排除残差最大的样本”，求解结果区和检查列表都以灰色提示文字显示当前 RMS。每次保存后，RMS 和样本数写入 `realman_coordinates.yaml` 的注释（覆盖时在 `xyz_m:` 行末，另存时在工具块首行），并在工具列表的”上次标定”列展示。

## 应用之后

- **写文件前**，原文件备份到 `config/ros/.backups/realman_coordinates.yaml.<YYYYMMDD_HHMMSS>`（该目录 gitignored）。
- 被改写的 `xyz_m` 那一行末尾带 `# tool-calib <YYYY-MM-DD HH:MM> rms <x.xx> mm n=<N>`；已有非标定注释保留在分号之后。
- **Apply 分两步上报**：`write`（文件写入结果）和 `reload`（驱动重载结果）分别返回，两者独立。
- 驱动服务 `/<arm>/coordinates/reload_tool`（`realman_msgs/srv/ReloadToolFrame`）重新读文件、写入控制器；随后总是对当前选中的工具重发一次选中（真实 SDK 写工具时可能顺带切换激活工具），再回读校验。重载 `default_tool` 时还会重建自定义 IK solver（失败则回退到 SDK IK，重载本身仍成功）。
- **以下进程在启动时读取工具值**，要重启才会用新值：`pose6d_perception`、`realman_bt` 行为树启动器（新工具名）、`bringup` 控制路由（`control_router` 启动时读取工具和 `default_tool`）、web_control 的 3D 视图模型清单。

## 配置

```yaml
# config/ros/realman_web_control.yaml
tool_calibration:
  enabled: true                 # false 或不设则禁用整页（/api/tool-calib/* 返回 404）
  backup_dir: ros/.backups      # 相对于配置文件目录的父目录（即 config/）
  min_samples: 4
  max_rms_mm: 1.0
  max_condition: 20
  max_delta_m: 0.05
  max_new_tool_offset_m: 0.5    # 另存为新工具时 |xyz| 上限
  min_pose_angle_deg: 20        # 与最近姿态差小于此值时提示重采
  verify_max_spread_mm: 0.5     # 复测通过的尖端离散上限
  flange_timeout_sec: 2.0       # 读法兰位姿等待超时
  reload_timeout_sec: 10.0      # 驱动重载等待超时
```

## 故障处理

| 现象 | 原因与处理 |
| --- | --- |
| 采样提示 flange pose unavailable | 驱动未连接或读不到关节；先在主页确认该臂在线 |
| 应用后 `reload` 显示 busy | 臂有运动 goal；停止运动后在标定页点 **重试生效** |
| 应用后 `reload` 显示 API2 错误 | 控制器写入失败，运动已被阻止；重启该臂驱动，按文件重新同步 |
| 应用时 HTTP 409 | 文件在读取和写入之间被改过（别人改或参数页刚写）；刷新页面后重新应用 |
| 条件数总不过 | 姿态分散度不足（角度 < 10° 或只绕一个轴转）；换更大角度、不同轴的姿态重采 |
| 与现值差约 250 mm | FK 换算出的是法兰而不是 TCP；不要放宽门槛，先按下节核对换算 |
| 另存为新工具提示名字已占用 | 该臂已有同名工具或工作坐标系；换一个名字 |
| 另存后 `reload` 提示 identity changed / removed | yaml 里已有工具被改名或删掉了，驱动拒绝运行时加新工具；重启该臂驱动 |
| 复测离散 > 0.5 mm | 保存的值没生效或 FK 没跟上工具切换；按“硬件核对”检查 `flange_pose`，不要直接再标 |

## 硬件核对（首次部署时做一次）

在同一个姿态下：`/<arm>/coordinates/flange_pose` 的位置，应等于 `/<arm>/get_current_pose`（BASE）的位置减去 R·tool_xyz，并与示教器显示的法兰坐标一致，误差 < 0.1 mm。

```bash
ros2 service call /r/coordinates/flange_pose realman_msgs/srv/GetFlangePose "{}"
ros2 service call /r/get_current_pose realman_msgs/srv/GetCurrentPose "{reference_type: 0, reference_name: base}"
```

上面的对比两边用的是同一个 FK 和同一份工具回读，查不出”控制器的 FK 算法库在重载后仍用旧工具”这种情况。页面第 7 步”复测”就是为此设计的：保存后用同一个尖点换 4 个以上姿态复测，尖端位置离散应 < 0.5 mm。如果明显偏大（尤其接近上次的修正量），说明 FK 没跟上工具切换，此时用示教器上的法兰坐标核对 `flange_pose`，确认之前不要做第二次标定。

## 接口

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/api/tool-calib/state?arm=<l\|m\|r>` | 返回当前会话状态、样本、求解结果和阈值 |
| POST | `/api/tool-calib/select` | `{arm, tool}` — 切换工具（会清空样本） |
| POST | `/api/tool-calib/sample` | `{arm, tool}` — 采样当前法兰位姿 |
| POST | `/api/tool-calib/exclude` | `{arm, index, excluded}` — 标记/取消排除某个样本 |
| POST | `/api/tool-calib/delete` | `{arm, index?}` — 删除某个样本；无 `index` 时清空全部 |
| POST | `/api/tool-calib/apply` | `{arm, tool, expected_sha}` — 检查门槛、写文件、重载驱动 |
| POST | `/api/tool-calib/reload` | `{arm, tool}` — 仅重新触发驱动重载，不写文件 |
| POST | `/api/tool-calib/save-as` | `{arm, name, expected_sha}` — 另存为新工具：检查门槛、插入工具块、驱动加载（不切换） |
| POST | `/api/tool-calib/activate` | `{arm, tool}` — 切换为当前工具（`select_tool`） |
| POST | `/api/tool-calib/set-default` | `{arm, tool, expected_sha}` — 改写 `default_tool` 并切换 |
| POST | `/api/tool-calib/verify-sample` | `{arm}` — 复测采样（需先保存过一次） |
| POST | `/api/tool-calib/verify-clear` | `{arm}` — 清空复测样本 |

写接口只做同源校验（`Origin`），与 `/params.html` 一致，不需要口令。`expected_sha` 是页面读到的 `config/ros/realman_coordinates.yaml` sha256；文件已变则返回 409，页面重新读取。503 表示驱动不可达，400 表示请求参数无效或门槛未通过。

## 代码位置

| 部分 | 文件 |
| --- | --- |
| 求解 | `src/driver/realman_web_control/realman_web_control/tool_tcp_solver.py` |
| yaml 按行写入 | `src/driver/realman_web_control/realman_web_control/tool_tcp_config.py` |
| 会话与应用 | `src/driver/realman_web_control/realman_web_control/tool_tcp_calibration.py` |
| HTTP 接口 | `src/driver/realman_web_control/realman_web_control/web_server.py` |
| 驱动重载 | `CoordinateManager.reload_tool`（`coordinate_manager.py`） |
| 法兰换算 | `src/driver/realman_robot_driver/realman_robot_driver/flange_pose.py` |
| 页面 | `src/driver/realman_web_control/web/src/tool_calib.ts` |
