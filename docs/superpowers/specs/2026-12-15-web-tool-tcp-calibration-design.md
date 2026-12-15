# 网页端工具坐标系（TCP）多点标定设计

日期：2026-12-15
分支：`feat/web-tool-tcp-calibration`（基于 main 0538fc3d）

## 目标

在 :8765 新增一个页面，让操作者用**多点碰尖法**标定某条臂某个工具的 TCP 位置：把工具尖端以多种姿态碰同一个固定尖点，逐点采样，后端用最小二乘求出工具相对法兰的偏移 `xyz_m`，确认后**持久化**到 `config/ros/realman_coordinates.yaml`，并**立即生效**（驱动对这条臂重新写入、选择、回读该工具，无需重启）。

不在本次范围：

- 工具姿态标定。`quaternion_wxyz` 保持 yaml 现值（目前三臂均与法兰一致）。
- 负载、质心的标定或编辑。
- 新建工具名。只能改 yaml 里已存在的工具。
- 控制器自带六点法（`rm_set_auto_tool_frame` / `rm_generate_auto_tool_frame`）。
- 工作坐标系标定。
- 采样会话持久化。会话只存在于 web_control 进程内存，页面刷新或进程重启即丢失。
- 移动机械臂。臂怎么摆到每个采样姿态（示教器、拖动示教、:8765 点动）与本功能无关，页面只负责读位姿。

## 架构

```text
/tool-calib.html (web/src/tool_calib.ts)
   │ HTTP JSON（写操作需 REALMAN_WEB_CONTROL_TOKEN）
   ▼
web_server.py 路由 ──► tool_tcp_calibration.py（纯 Python，无 ROS 依赖）
   │                     ├─ ToolCalibrationSession：样本列表、排除标记
   │                     ├─ solve_tcp()：线性最小二乘 + 质量指标
   │                     └─ write_tool_xyz()：按行改 yaml，保留注释，sha 防冲突，备份
   ▼
web_control_node.py（ROS 客户端）
   ├─ /<arm>/coordinates/verify   （每次采样前：控制器工具 == yaml）
   ├─ /<arm>/get_current_pose     （采样：当前 TCP 位姿，BASE 系）
   └─ /<arm>/coordinates/reload_tool    （新增，应用后调用）
          ▼
realman_driver_node.py ──► coordinate_manager.reload_tool(name)
          重新读 yaml → rm_update_tool_frame → change_tool_frame → 回读比对
```

yaml 是唯一配置来源。网页从不把数值直接交给驱动；驱动永远从文件读取。这保证"控制器里的值"和"下次重启后的值"不会分叉。

## 采样与法兰位姿换算

`GetCurrentPose` 返回的是**当前生效工具**的 TCP 位姿，不是法兰位姿。求解需要法兰位姿，所以每个样本这样采：

1. 调 `/<arm>/coordinates/verify`。`matched` 必须为真（控制器当前工具 == yaml 的 `default_tool` 且数值一致），否则拒绝采样并提示原因。
2. 调 `/<arm>/get_current_pose`（`reference_type = BASE`），得到 `T_base_tcp`。
3. 读 yaml 中当前生效工具的位姿 `T_flange_tool`，计算 `T_base_flange = T_base_tcp · T_flange_tool⁻¹`。
4. 样本记录：`T_base_flange`、关节角、采样时间、当时 yaml 文件的 sha256、当时生效工具名。

会话绑定一个 yaml sha。若 yaml 在会话中途被改（包括本页面自己应用了一次），旧样本的换算基准失效：会话标记为过期，页面提示清空重采。

换算方向（左乘还是右乘、法兰还是 TCP）必须用真实控制器读数确认一次：在同一姿态下分别以控制器内置的法兰工具（名称以控制器工具列表为准，通常为 `Arm_Tip`）和 `tcpgrip` 为工具读位姿，验证换算结果与法兰读数一致（误差 < 0.1 mm）。这一步写进实施计划的硬件验证项，不能只靠推导。

## 求解

每个有效样本 i 给出法兰位姿 (Rᵢ, pᵢ)。尖端在法兰系的偏移 t、尖点在基座系的位置 P 满足：

```text
Rᵢ · t + pᵢ = P        →        [Rᵢ  −I] · [t; P] = −pᵢ
```

把所有样本堆成 3N×6 线性方程，`numpy.linalg.lstsq` 求解。

输出与质量指标：

- `xyz_m`：解出的 t；`delta_m`：与 yaml 现值之差。
- `tip_base_m`：P。
- 每个样本残差 `‖Rᵢ·t + pᵢ − P‖`（mm），以及 RMS 与最大值。
- `condition`：系数矩阵条件数，衡量姿态分散度（姿态太相似时 t 不可观）。
- `max_rotation_spread_deg`：样本间最大相对转角，便于操作者理解。

可应用门槛（全部满足才允许应用，阈值可配置）：

| 项 | 默认 | 含义 |
| --- | --- | --- |
| `min_samples` | 4 | 有效样本数下限（页面建议 ≥ 6） |
| `max_rms_mm` | 1.0 | 残差 RMS 上限 |
| `max_condition` | 100 | 条件数上限 |
| `max_delta_m` | 0.05 | 与现值之差上限，防误操作 |

阈值放在 `config/ros/realman_web_control.yaml` 新增的 `tool_calibration:` 段。不过门槛时页面显示具体哪项未过，"应用"按钮禁用；不提供强制应用。

操作者可勾选排除个别样本（例如残差明显偏大的点），排除后立即重算。

## 持久化

`write_tool_xyz(path, arm, tool, xyz_m, expected_sha)`：

- 只替换 `robots.<arm>.tools.<tool>.pose.xyz_m` 那一行的数值，其余文本（注释、其他臂、其他工具、四元数、负载）逐字节不变。写完后用 yaml 解析结果再核对：只有这一个值变了。
- 当前文件 sha 与 `expected_sha` 不一致时拒绝写入（另一个页面或人改过），返回冲突。
- 写前把原文件复制到 `config/ros/.backups/realman_coordinates.yaml.<YYYYMMDD_HHMMSS>`（目录不存在则创建）；用 `param_tuning.write_preserving()` 原子替换并保留属主和权限。
- 数值写成 4 位小数（0.1 mm 分辨率），在该行末尾追加注释 `# tool-calib <YYYY-MM-DD HH:MM> rms <x.xx> mm n=<N>`，替换该行已有的同类注释。

web_control 已经以读写方式挂载 `./config/ros`（参数页依赖它），不需要改 compose。

## 立即生效：`ReloadToolFrame`

新增 `realman_msgs/srv/ReloadToolFrame.srv`：

```text
string name            # 工具名（yaml 中的键）
---
bool success
int32 api2_status
string active_name
float64[3] applied_xyz_m
string message
```

驱动 `/<arm>/coordinates/reload_tool` 的行为：

1. 臂有活动 goal（普通运动、轨迹、笛卡尔速度会话）时直接拒绝，`message` 说明原因。
2. 重新加载 `coordinates_config_file`，只取这条臂、这个工具。文件解析失败或工具不存在时拒绝，内存中的旧配置不变。
3. 经 `realman_sdk_adapter` 执行 `rm_update_tool_frame`，若该工具是当前默认工具则 `change_tool_frame`，然后回读比对（与启动时同一套 verify 逻辑）。
4. 成功后更新内存中的 profile 和发布的 TF（`<arm>/tool/<name>`）。失败时 `success=false`，保留 SDK 返回码。此时控制器可能处于中间状态，`message` 提示重启驱动以按文件恢复。

web_control 的"应用"顺序：写 yaml → 调 reload → 返回两步各自的结果。yaml 已写但 reload 失败时，页面明确显示"文件已保存，控制器未生效"，并给出重试 reload 按钮。

## 页面 `/tool-calib.html`

沿用 :8765 现有主题（`theme.css`、`arm_icon`），Vite 新入口 `tool_calib.ts` / `tool_calib.css`。`/calibration.html` 和 `/params.html` 顶栏加入口链接。

布局自上而下：

1. **选择**：臂（l / m / r）、工具（下拉，默认该臂当前生效工具）、当前 yaml 值、连接与写权限状态。
2. **采样**："采样当前位姿"按钮；样本表（序号、时间、关节角摘要、残差 mm、排除勾选、删除）；"清空"按钮。
3. **结果**：解出的 xyz（mm）、与现值差、RMS / 最大残差、条件数、最大转角，各门槛通过 / 未通过标识。
4. **应用**：按钮打开确认框，列出旧值 → 新值、RMS、样本数；确认后显示写文件与控制器生效两步结果。

页面提示操作要点：尖点固定不动；各姿态间转角尽量大（建议 ≥ 30°）；每次只靠关节运动改变姿态、尖端始终贴住尖点。

没有写权限（未配置 token）时页面只读：可以看当前值，采样和应用按钮禁用。

## HTTP 接口

全部挂在 web_server 现有 aiohttp 应用下，写操作走与参数页相同的 token 校验。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/tool-calib/state?arm=l` | 工具列表、当前 yaml 值、yaml sha、会话样本、最新求解结果 |
| POST | `/api/tool-calib/sample` | `{arm, tool}` → 采一个样本，返回新状态 |
| POST | `/api/tool-calib/exclude` | `{arm, index, excluded}` |
| DELETE | `/api/tool-calib/sample` | `{arm, index}`；`index` 缺省 = 清空 |
| POST | `/api/tool-calib/apply` | `{arm, tool, expected_sha}` → 写 yaml + reload |
| POST | `/api/tool-calib/reload` | `{arm, tool}` → 只重试 reload |

每条臂同一时刻只有一个会话；切换工具会清空该臂会话。

## 错误处理

| 情况 | 行为 |
| --- | --- |
| verify 不匹配 / 服务不可达 | 拒绝采样，显示驱动返回的 message |
| 会话 yaml sha 过期 | 拒绝采样和应用，提示清空重采 |
| 门槛未过 | 应用按钮禁用，标出未过项 |
| yaml sha 冲突 | 拒绝写入，提示刷新 |
| 写文件失败 | 不调 reload，原文件保持不变 |
| reload 被拒（臂忙） | 文件已保存，提示停止运动后点"重试生效" |
| reload 失败（SDK） | 文件已保存，显示 api2_status，建议重启驱动 |

## 测试

- `test_tool_tcp_calibration.py`（web_control，纯 Python）：
  - 合成数据：已知 t、P，随机姿态加 0.2 mm 噪声，解回误差 < 0.3 mm。
  - 姿态退化（全部同姿态或只绕一个轴转）：条件数超限，不可应用。
  - 离群点：一个样本偏 5 mm，RMS 超限；排除后通过。
  - 法兰换算：TCP 位姿经换算后与构造的法兰位姿一致。
  - yaml 写入：只改目标行，注释、其他臂逐字节不变；sha 冲突拒绝；备份文件生成；写入后再解析的值正确。
- web_server 路由测试：无 token 写操作 403；apply 时 reload 失败的返回结构。
- `test_coordinate_manager.py` / `test_realman_driver_node.py`（driver，mock SDK）：reload 成功、工具不存在、臂忙拒绝、SDK 写失败时 api2_status 透传、内存 profile 在失败时不变。
- `test_interface_files.py`：新 srv 字段。
- Playwright（`config/web-control/`）：页面加载、只读模式、mock 后端下采样到应用的流程。
- 硬件验证（SJDrealman，人工）：法兰换算方向确认；用一个尖点对 `tcpgrip` 做一次完整标定，与现值（l 0.212、r 0.231）比较；应用后重启驱动，确认值保留。

## 文档

开发手册新增 `website/docs/development/tool-tcp-calibration.md`：原理、操作步骤、门槛含义、备份位置、故障处理。路由加入 `website/tests/site.spec.ts`。`realman-driver-scaffold.md` 的坐标系章节补一句 `coordinates/reload_tool`。
