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

1. 在工作台上固定一个尖点（顶针、锥尖）。
2. 打开 `http://<机器人主机>:8765/tool-calib.html`，选臂与工具（默认是该臂的 `default_tool`）。
3. 用示教器、拖动示教或 :8765 点动，让工具尖端碰到尖点，点 **采样当前位姿**。
4. 换姿态再碰同一点、再采样。姿态之间转角尽量 ≥ 30°，并且绕不同的轴转；至少 4 个点，建议 6 个以上。
5. 看求解结果：残差明显偏大的点勾 **排除**，或删除后重采。
6. 四项检查全部通过后，点 **应用**，确认新旧值后写入。

> **切换工具会清空当前会话**：在同一次页面会话里切换到另一个工具后，已采的样本全部清空，重新开始。会话保存在内存里，重启 web_control 容器后丢失。

## 应用门槛

| 项 | 默认 | 含义 |
| --- | --- | --- |
| 有效样本数 | ≥ 4 | 未排除的样本 |
| 残差 RMS | ≤ 1.0 mm | 贴合精度 |
| 姿态条件数 | ≤ 20 | 姿态分散度；~10° 约 22（失败）、~30° 约 7（通过）；只绕一个轴转会发散 |
| 与现值差 | ≤ 50 mm | 防止误操作；换了全新工具时，先手动把 yaml 改到大致值 |

阈值在 `config/ros/realman_web_control.yaml` 的 `tool_calibration:` 段（`min_samples`、`max_rms_mm`、`max_condition`、`max_delta_m`）。不提供强制应用。

## 应用之后

- **写文件前**，原文件备份到 `config/ros/.backups/realman_coordinates.yaml.<YYYYMMDD_HHMMSS>`（该目录 gitignored）。
- 被改写的 `xyz_m` 那一行末尾带 `# tool-calib <YYYY-MM-DD HH:MM> rms <x.xx> mm n=<N>`；已有非标定注释保留在分号之后。
- **Apply 分两步上报**：`write`（文件写入结果）和 `reload`（驱动重载结果）分别返回，两者独立。
- 驱动服务 `/<arm>/coordinates/reload_tool`（`realman_msgs/srv/ReloadToolFrame`）重新读文件、写入控制器；随后总是对当前选中的工具重发一次选中（真实 SDK 写工具时可能顺带切换激活工具），再回读校验。重载 `default_tool` 时还会重建自定义 IK solver（失败则回退到 SDK IK，重载本身仍成功）。
- **以下进程在启动时读取工具值**，要重启才会用新值：`pose6d_perception`、web_control 的 3D 视图模型清单。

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
  flange_timeout_sec: 2.0       # 读法兰位姿等待超时
  reload_timeout_sec: 10.0      # 驱动重载等待超时
```

## 故障处理

| 现象 | 原因与处理 |
| --- | --- |
| 采样提示 flange pose unavailable | 驱动未连接或读不到关节；先在主页确认该臂在线 |
| 应用后 `reload` 显示 busy | 臂有运动 goal；停止运动后在标定页点 **重新生效** |
| 应用后 `reload` 显示 API2 错误 | 控制器写入失败，运动已被阻止；重启该臂驱动，按文件重新同步 |
| 应用时 HTTP 409 | 文件在读取和写入之间被改过（别人改或参数页刚写）；刷新页面后重新应用 |
| 条件数总不过 | 姿态分散度不足（角度 < 10° 或只绕一个轴转）；换更大角度、不同轴的姿态重采 |
| 与现值差约 250 mm | FK 换算出的是法兰而不是 TCP；不要放宽门槛，先按下节核对换算 |

## 硬件核对（首次部署时做一次）

在同一个姿态下：`/<arm>/coordinates/flange_pose` 的位置，应等于 `/<arm>/get_current_pose`（BASE）的位置减去 R·tool_xyz，并与示教器显示的法兰坐标一致，误差 < 0.1 mm。

```bash
ros2 service call /r/coordinates/flange_pose realman_msgs/srv/GetFlangePose "{}"
ros2 service call /r/get_current_pose realman_msgs/srv/GetCurrentPose "{reference_type: 0, reference_name: base}"
```

上面的对比两边用的是同一个 FK 和同一份工具回读，查不出“控制器的 FK 算法库在重载后仍用旧工具”这种情况。所以第一次应用并重载之后，还要再做一步：用同一个尖点、换 4 个以上姿态重新采样，新的求解结果与刚写入的值之差应接近 0（< 0.5 mm）。如果差得明显（尤其接近上次的修正量），说明 FK 没跟上工具切换，此时要用示教器上的法兰坐标核对 `flange_pose`，确认之前不要做第二次标定。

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
