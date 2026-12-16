# 标定页：命名工具与分步引导设计

日期：2026-12-15
分支：`feat/web-tool-tcp-calibration`（PR #147 的后续，同一分支）
前置：`2026-12-15-web-tool-tcp-calibration-design.md`（多点碰尖法标定页）

## 目标

/tool-calib.html 目前只能覆盖 yaml 里已有工具（如 `tcpgrip`）的 `xyz_m`。本次让操作者：

1. 把一次标定结果**另存为新工具**，自己起名（如 `pen`、`probe`），新工具写进 `config/ros/realman_coordinates.yaml`，并**立即加载**进控制器（不切换、不重启）。
2. 在页面上把某个工具**切换为当前工具**（立即生效，驱动重启后回到默认工具）。
3. 在页面上把某个工具**设为默认**（写 yaml 的 `default_tool` 并立即切换；IK 和 TOOL 速度坐标系在驱动重启后跟随）。
4. 标定全程**分步引导**：页面始终告诉操作者现在该做什么、刚才那一步做得好不好、下一步是什么（见"分步引导"）。

不在本次范围：

- 删除工具、重命名工具。
- 工具姿态标定；负载、质心的编辑（新工具从源工具复制，需要时手改 yaml）。
- 运行时更换驱动的默认工具（IK 重建、速度 TOOL 坐标系、重连后重选的工具都在启动时确定，见"设为默认"）。
- 行为树启动器、pose6d、3D 视图的热加载。它们只在启动时读工具列表，页面列出需要重启的服务。

## 命名规则

- 名字 = yaml 里的逻辑键 = `controller_name`。
- 正则 `^[A-Za-z][A-Za-z0-9_]{0,8}$`：字母开头（`ros_frame_id` 每段须字母开头），只含字母、数字、下划线，长度 1–9（控制器名字限 9 个可用 ASCII 字符）。
- 必须被 YAML 读成字符串：`yes`、`no`、`on`、`off`、`true`、`false`、`null` 及其大小写变体等会被读成布尔/空值的名字拒绝（PyYAML 不把 `y`、`n` 当布尔）。
- 同一条臂内不能与已有工具的逻辑键或 `controller_name` 重复，也不能与该臂工作坐标系的 `controller_name` 重复（控制器里是两张表，但驱动按名字查帧，避免歧义）。
- `ros_frame_id` 固定为 `<arm>/tool/<name>`，须在该臂内唯一（驱动加载时已校验）。
- 前后端都校验；后端是准绳。

## 新工具的内容

```yaml
      pen:
        # tool-calib 2026-12-15 16:05 rms 0.42 mm n=6 (from tcpgrip)
        controller_name: pen
        ros_frame_id: r/tool/pen
        pose:
          xyz_m: [0.0012, -0.0004, 0.1873]
          quaternion_wxyz: [1.0, 0.0, 0.0, 0.0]
        payload_kg: 0.80
        center_of_mass_m: [0.0, 0.0, 0.060]
```

- `xyz_m`：本次标定解，4 位小数，同覆盖流程。
- `quaternion_wxyz`、`payload_kg`、`center_of_mass_m`：从**源工具**复制。源工具 = 页面上当前选中的工具（采样会话所属的工具，采样时一般就是控制器当前工具）。数值按 yaml 读出的值原样写出（列表写成流式 `[a, b, c]`）。
- 注释记录时间、残差、样本数、源工具名。

## 检查门限

与覆盖相同：`min_samples`、`max_rms_mm`、`max_condition`。

不同：另存为新工具时**不检查** `max_delta_m`（新工具本来就可能比源工具长很多），改为检查 `|xyz| ≤ max_new_tool_offset_m`（默认 0.5 m，配置在 `realman_web_control.yaml` 的 `tool_calibration:` 段），拦下明显离谱的解。解的检查结果里两项都列出，页面按所选保存方式显示适用的那一项。

## 架构与数据流

```text
/tool-calib.html
   ├─ 保存方式：覆盖 <tool> | 另存为新工具 [name]
   ├─ 工具列表：每行 [切换为当前工具] [设为默认]，标出"当前""默认"
   ▼
web_server.py
   ├─ POST /api/tool-calib/apply       {arm, tool, expected_sha}              （已有，覆盖）
   ├─ POST /api/tool-calib/save-as     {arm, name, expected_sha}              （新）
   ├─ POST /api/tool-calib/activate    {arm, tool}                            （新，切换为当前工具）
   └─ POST /api/tool-calib/set-default {arm, tool, expected_sha}              （新）
   ▼
ToolCalibrationStore（tool_tcp_calibration.py）
   ├─ save_as：校验名字与门限 → add_tool()（tool_tcp_config.py，插入 yaml 段）→ reload_tool(name)
   ├─ activate：select_tool(tool)
   └─ set_default：write_default_tool()（tool_tcp_config.py，单行改写）→ select_tool(tool)
   ▼
ToolCalibrationRos（tool_calibration_ros.py）
   ├─ /<arm>/coordinates/reload_tool   （已有；驱动扩展为可加载新名字）
   ├─ /<arm>/coordinates/select_tool   （已有 SelectFrame 服务）
   └─ /<arm>/coordinates/state         （已有 latched String/JSON 话题；读当前工具）
   ▼
realman_driver_node.py / coordinate_manager.py
```

所有写 yaml 的操作沿用现有约束：每臂一把锁，写文件时再拿全局文件锁（顺序：臂锁 → 文件锁）；sha 防冲突（页面持有的 sha 与文件当前 sha 不一致返回 409）；写前备份到 `config/ros/.backups/realman_coordinates.yaml.<YYYYMMDD_HHMMSS>`。

## yaml 改写（tool_tcp_config.py）

继续按文本行改写，保留所有注释与格式。

`add_tool(path, arm, name, xyz_m, source_tool, expected_sha, backup_dir, note, now)`：

1. 读一次文件，算 sha，比对 `expected_sha`。
2. 用 yaml 解析结果校验：臂存在、`source_tool` 存在、`name` 未被占用（规则见上）。
3. 在文本里定位 `robots.<arm>.tools` 下**最后一个工具块**的末行（缩进大于工具键缩进的连续行的最后一行，跳过块尾空行），在其后插入新工具块；缩进与同级工具键一致（从现有工具键的缩进推出，不写死 8 个空格）。
4. 写回前用 yaml 重新解析整个新文本，确认 `robots.<arm>.tools.<name>` 的值与预期一致、其他臂和其他键不变；不一致则不写，返回 500 并保留原文件。
5. 原子写（临时文件 + rename，与 `write_tool_xyz` 相同），返回新 sha、备份路径。

`write_default_tool(path, arm, tool, expected_sha, backup_dir, now)`：

1. 同样的 sha 校验；`tool` 必须是该臂已有工具。
2. 定位 `robots.<arm>.default_tool:` 行，只替换值，保留行尾注释（与 `write_tool_xyz` 的注释规则相同）。
3. 解析回读校验、原子写、备份。

## 驱动：reload_tool 加载新工具

`CoordinateManager.reload_tool(adapter, arm, name, config_path)` 现在对内存里没有的名字直接拒绝。改为：

- 名字已存在：行为不变（重读该工具 → 写控制器 → 重选当前工具 → 回读核对）。
- 名字不存在：
  1. 从 yaml 重新加载该臂完整 profile（已有的 `from_yaml` 校验整份文件：名字、唯一性、四元数、负载）。
  2. 新 profile 里没有该名字 → 拒绝（"not configured"）。
  3. 内存里的某个已有工具在新 profile 里被删掉，或其 `controller_name`、`ros_frame_id` 与内存不同 → 拒绝，提示重启驱动（只允许"新增"这一种变化）。**不比较 `default_tool`**："设为默认"会先改 yaml 的默认工具而驱动内存不变，比较它会让之后的每次另存都被拒绝。
  4. 在臂的所有权锁内：`set_tool_frame(新工具)` 写进控制器（SDK 对不存在的工具名走新增），成功后把新工具加进内存 profile，再 `change_tool_frame(当前选中工具)` 重选，最后 `verify`。
  5. 控制器写入失败（如超出控制器能存的工具数）：返回 SDK 的 API2 状态与错误文本，内存 profile 不变；与已有规则一致，写失败阻止运动直到下次核对。
- 新工具不是默认工具，所以不重建 IK。
- 驱动按 `controller_name` 查 TF 帧的函数（`_frame_for_controller`）从内存 profile 查，新工具加入后即可被 `select_tool` 和 TOOL 参考使用。

`ReloadToolFrame.srv` 不变（`active_name` 仍是重载后控制器当前工具；`applied_xyz_m` 是新工具的值）。

## 切换为当前工具

- web 调现有 `/<arm>/coordinates/select_tool`（`SelectFrame`），臂忙时驱动会拒绝，页面原样显示原因。
- 驱动已有行为：选中后 TOOL 参考与 TOOL 速度坐标系跟随当前工具（`_active_references` 按核对结果更新）。
- IK：自定义 IK 仍按默认工具构建；每个位姿会话开始时 `_custom_ik_matches_sdk` 比对自定义 IK 与 SDK FK，不一致就回退到 SDK IK，所以切到非默认工具是安全的，只是不用自定义 IK。
- 驱动重启或断线重连后回到 `default_tool`（现有行为）。页面在当前工具 ≠ 默认工具时显示提示。

## 设为默认

1. web 改写 yaml 的 `default_tool`（见上）。
2. 调 `select_tool` 立即切换。
3. 页面提示："已设为默认并已切换。自定义 IK、重连后的默认选择在驱动重启后才使用新工具。" 并列出需要重启的服务。

yaml 写成功但切换失败（臂忙等）：返回 200，`select` 字段带失败原因，页面显示"已设为默认，但切换失败：…"。

## 读当前工具

web_control_node 订阅三条臂的 `/<arm>/coordinates/state`（latched JSON），缓存每臂的当前工具名；`GET /api/tool-calib/state` 返回 `active_tool`（控制器名）与 `default_tool`（yaml）。话题没有消息时 `active_tool` 为 `null`，页面显示"未知"。

## 页面

- 保存区：单选"覆盖 `<当前选中工具>`" / "另存为新工具"，后者带名字输入框（输入时即时校验格式和重名，按钮禁用并显示原因）。
- 检查项随保存方式切换：覆盖显示 `max_delta_m`，另存显示 `max_new_tool_offset_m`。
- 工具列表：每臂所有工具，列出名字、xyz、标记"当前""默认"；每行"切换为当前工具""设为默认"两个按钮（已是当前/默认时禁用）。
- 另存成功后列表刷新，新工具出现；采样会话保留（可以继续另存或覆盖）。
- 所有服务器文本照旧经 `escapeHtml`。

## 分步引导

页面顶部是一个步骤条，下面一块"现在该做什么"提示框。当前步骤由会话状态自动推出，操作者不用自己判断走到哪一步；也可以点已完成的步骤回看说明。每一步的提示都给出：要做的动作、为什么、做完的判断标准。

| 步骤 | 进入条件 | 提示内容（要点） | 页面反馈 |
|---|---|---|---|
| 1 选臂和工具 | 打开页面 | 选要标定的臂；选"基于哪个工具"（新工具从它复制姿态和负载）。说明：采样读的是法兰位姿，控制器当前用哪个工具不影响结果。 | 显示该臂当前工具、默认工具；驱动不可达时提示先检查 bringup |
| 2 准备参考尖点 | 选好工具、0 个样本 | 在臂的工作范围内固定一个尖的参考点（顶针、锥尖），确保不会被碰动；工具尖端要能从多个方向接近它。尖点越尖、固定越牢，结果越准。 | "已准备好"按钮进入下一步（只是确认，不记状态） |
| 3 第一个样本 | 0 个样本 | 用示教器、拖动示教或 :8765 点动，把工具尖端轻轻对准尖点（刚接触、不要压弯），停稳后点"采样"。 | 采样成功显示法兰位置和当前工具 |
| 4 换姿态继续采样 | 1–3 个样本 | 抬起工具，**绕尖点转一个明显不同的姿态**再对准同一尖点：每次至少转 30°，并且换着绕不同的轴（前后倾、左右倾、绕工具轴转）。还差 N 个样本。 | 每个新样本显示它与已有样本的**最小姿态差角**；< 20° 时黄色警告"和第 k 个样本太像，这个样本几乎不提供信息，建议删除后换个姿态重采" |
| 5 检查结果 | ≥ 4 个有效样本 | 看解出的 xyz、残差、条件数。逐项说明没通过的门限该怎么办（见下表）。全部通过后进入保存。 | 每个样本显示残差；残差最大且超过 `max_rms_mm` 的样本高亮，提示"可能没对准，排除或删除后重采" |
| 6 保存 | 门限全部通过 | 选"覆盖 `<tool>`"或"另存为新工具"，说明两者区别；另存时说明命名规则。保存即写 yaml 并加载进控制器。 | 成功后显示写入的值、备份文件名、加载结果 |
| 7 复测 | 保存成功 | 新值已生效。用**同一个尖点**再采 4 个不同姿态，页面用刚保存的值计算尖端位置的离散度，判断标定是否真的生效。 | 复测会话独立于标定会话；4 个样本后显示"尖端位置离散 x.xx mm"，< 0.5 mm 绿色"通过"，否则红色并提示"检查 `flange_pose` 与示教器法兰读数，不要直接再标一次" |
| 8 收尾 | 复测通过或跳过 | 列出需要重启才能用上新值的服务（pose6d、行为树启动器、3D 视图）；新工具时提示可以"切换为当前工具""设为默认"。 | — |

门限未通过时的提示：

| 门限 | 提示 |
|---|---|
| `min_samples` | 还差 N 个样本，回到第 4 步 |
| `max_rms_mm` | 至少有一个样本没对准尖点（或尖点被碰动了）。先排除残差最大的样本看是否通过；若尖点动过，清空重来 |
| `max_condition` | 姿态变化不够，解不稳定。再加 1–2 个绕**之前没用过的轴**转出来的姿态（例如前面都是前后倾，就加左右倾） |
| `max_delta_m`（覆盖） | 结果与现值相差超过 50 mm，通常是采样时尖点不是同一个点，或者选错了工具；确认后重采 |
| `max_new_tool_offset_m`（另存） | 结果离法兰超过 0.5 m，几乎肯定是采样出错 |

实现：

- 后端在每个样本里多返回 `min_angle_deg`（与其他有效样本旋转差角的最小值，`acos((trace(RᵢᵀRⱼ)−1)/2)`）和 `closest_index`（差角最小的那个样本的序号），在 `_state` 里计算；排除的样本两项都是 `null`；警告阈值 `min_pose_angle_deg`（默认 20）放在 `tool_calibration:` 配置段。
- 复测：`ToolCalibrationStore` 每臂再加一个复测会话（`verify_sample`、`verify_clear`），用刚保存的工具 xyz 把每个法兰位姿换算成尖端位置，返回离散度（尖端位置到均值的最大距离与 RMS）；阈值 `verify_max_spread_mm`（默认 0.5）放在配置段。新路由 `POST /api/tool-calib/verify-sample`、`POST /api/tool-calib/verify-clear`，状态并入 `GET /api/tool-calib/state`。
- 步骤推导与提示文案全部在前端（`tool_calib.ts` 内的纯函数 `currentStep(state)` 与文案表），便于单测；文案为中文。

测试补充：`min_angle_deg` 计算（相同姿态 0°、绕轴转 90°）；复测离散度（精确值 0、加噪声）；`currentStep` 对各状态的推导；Playwright 走一遍 1→8 的提示切换与"姿态太像"警告。

## 错误处理

| 情况 | HTTP | 说明 |
|---|---|---|
| 名字不合法、重名、源工具不存在、门限不满足 | 400 | 不写文件 |
| sha 不一致 | 409 | 页面提示刷新 |
| 写 yaml 后回读校验不通过 | 500 | 原文件不变 |
| 驱动拒绝或控制器写失败 | 200 | yaml 已写，`reload`/`select` 字段带失败原因与 API2 状态；页面显示"已保存到 yaml，但加载失败：…"，可在列表里用重载重试 |
| 驱动服务不可达/超时 | 503（只读操作）或 200+失败字段（已写 yaml 的操作） | 同现有规则 |

## 测试

- `tool_tcp_config`：`add_tool` 插入位置与缩进（含块尾空行、注释行）、回读一致、其他臂不变、重名/非法名/源工具缺失、sha 冲突、备份；`write_default_tool` 单行改写、保留注释、未知工具。
- 名字校验：合法/超长/非法字符/与工作坐标系同名。
- `ToolCalibrationStore`：`save_as` 门限（不查 `max_delta_m`，查 `max_new_tool_offset_m`）、成功后调用 `reload_tool(name)`、`set_default` 写失败与切换失败两种结果、锁顺序。
- `CoordinateManager.reload_tool`：新名字成功（控制器收到 set + change，内存新增，选中工具不变）、yaml 里改了已有工具时拒绝、控制器写失败时内存不变、未配置名字拒绝。
- 新工具加载后 `select_tool` 可选中（在 `CoordinateManager` 层测试；驱动节点的 `_frame_for_controller` 直接查内存 profile，无需改动）。
- web 路由：三个新路由的 200/400/404/409/503 与 Origin 校验。
- Playwright：另存为新工具（名字校验、成功后列表出现）、切换为当前工具、设为默认。

## 硬件验证（之后在 SJDrealman 做）

0. 按页面引导完整走一遍 1→8，确认每一步提示与实际操作一致、复测离散度 < 0.5 mm。

1. 另存一个测试工具，确认控制器示教器里出现该工具、当前工具未变。
2. 切换为该工具，`flange_pose` 回读的 `active_tool` 与 xyz 正确；切回 `tcpgrip`。
3. 设为默认后重启驱动，确认启动后选中的是新默认工具、核对通过。
4. 控制器工具数上限：记录实际上限与报错文本，写进文档。

## 文档

`website/docs/development/tool-tcp-calibration.md` 增加"分步引导""另存为新工具""切换与设为默认"三节（原有的手工复测步骤改为指向页面第 7 步）、命名规则、需要重启的服务；`realman-driver-scaffold.md` 的 reload_tool 段落补充"可加载新增工具"。
