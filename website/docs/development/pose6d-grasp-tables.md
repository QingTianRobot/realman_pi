---
title: 6D 抓取表
description: 为每个物体生成并启用抓取表，替代手工标注的四个接触圆盘：OBJ 上传、后台生成、3D 草稿预览、一键启用；识别时用表筛选、位姿不可用时回落到接触圆盘。
---

# 6D 抓取表

抓取表（grasp table）以 poseMarker 格式存储了一个物体所有可行的平行夹爪位姿，由 `pose6d_grasp_tables` 包在线下对网格生成。识别时 `pose6d_perception` 按物体 ID 加载表，在真实场景下筛选出最优抓取；没有启用抓取表的物体继续使用手工标注的四个接触圆盘。

## 用途

每个物体生成一份抓取表后，`pose6d_perception` 在夹爪抓取筛选阶段直接从表里选，而不再从标注接触区逐角度搜索闭合方向。表里保存了每个抓取的完整 G 系位姿、接触宽度、进入深度和得分，筛选时只需做廉价的宽度 / 下压角 / 工作区过滤加极少量 IK，不再为每个接触圆盘穷举朝向角。

**回落机制：** 物体没有启用抓取表时，或者抓取表无法读取、sha256 与网格不符、筛选过程抛出异常时——若该物体有接触圆盘标注，则自动回落到标注路径；若没有标注，则返回 `no_candidate`，诊断信息为 `抓取表不可用：<原因>`。

## 操作流程

打开 `:8765/pose6d.html`，页面顶部出现「物体模型」面板。

### 上传网格

点击「上传」，填写物体 ID（`^[a-z0-9_]{1,48}$`）、显示名称和网格单位（m / cm / mm），选择 OBJ 文件（≤ 50 MB）。上传成功后该物体出现在列表中，`model.json` 里的 `source` 字段为 `upload`。

**替换网格：** 勾选「替换网格」可覆盖同 ID 的已有上传（会清除 `draft`、`enabled` 和已生成的所有副本，只删上传相关条目，不改动目录里的其他文件）。配置文件 `pose6d_perception.yaml` 中的 `models:` 条目不能在网页上替换。

**注意：** `pose6d_perception` 在启动时读取每个物体网格的顶点和 sha256。替换已上传物体的网格后（替换会删除 `enabled`），即使重新生成并启用了新表，识别仍按启动时的旧 sha 判断，报告「网格已变更」并回落到接触圆盘，直到重启 `pose6d_perception`。只有对网格未变的物体启用新表才无需重启。

**上传失败原因：**

- 页面（提交前，客户端检查）：文件扩展名不是 `.obj`
- 服务端：文件超过 50 MB、OBJ 无法解析（含非有限顶点）、ID 格式不合法、ID 已存在且未勾选替换
- 物体 ID 与已配置物体的网格目录名冲突
- `pose6d_perception.yaml` 无法读取（返回 503）

### 生成抓取表

点击「生成抓取表」按钮，后端启动 `python3 -m pose6d_grasp_tables.job <model_dir> --config <pose6d_perception.yaml>`，同一时刻只能有一个物体在生成（全局串行）。页面以 `GET /api/pose6d/models/<id>` 轮询 `job.json` 进度，实时显示进度条和阶段消息。生成结果写到 `draft/`；`enabled/` 在生成期间不受影响——生成失败留下之前的草稿。

配置物体（已在 `pose6d_perception.yaml` 的 `models:` 中注册，如 `eu_plug_1124`）同样可以生成；启动前后端会根据当前配置和网格 sha256 重建 `model.json`，网格文件不会被移动。

WAPR 列显示该 ID 是否已被 WAPR 位姿服务器识别（每 30 s 探测一次；WAPR 不响应时显示「未知」）。**新物体要在识别中被使用，还需要在 YOLO 训练集里加入该类、在 `pose6d-vision/compose.yaml` 的 WAPR 服务里用 `--model id=obj` 注册，并重启 `pose6d_perception`；上述操作超出本页面范围，需要单独进行。**

### 预览草稿

生成完成后，点击「预览草稿」（或「预览启用」），列表下方出现全宽 3D 预览区（位于事件日志之上）：画布内物体网格与夹爪线框叠加（颜色越绿分数越高），画布下方一行显示通过数量和生成时淘汰计数。

### 启用

预览确认后，点击「启用」：后端把 `draft/` 复制为 `tables/<时间戳>/`，然后原子地将 `enabled` 软链接切换到新目录（旧链接先写临时名再 `os.replace`）。已启用的抓取表最多保留最近 3 份。**下一次识别立即使用新表，不需要重启任何进程。**

## 文件布局

模型目录挂载路径由环境变量 `POSE6D_MODEL_DIR` 指定，在容器内为 `/models`。`web_control` 以读写方式挂载，`pose6d_perception` 以只读方式挂载。

```
<POSE6D_MODEL_DIR>/
  <object_id>/
    model.json              {object_id, label, mesh_file, mesh_scale_to_m, mesh_sha256, source, created_at, ...}
    mesh.obj                上传的网格（字节不变）
    job.json                {state: queued|running|done|failed, progress, message, started_at, finished_at, ...}
    draft/
      grasps.npz            最新生成的抓取表
      meta.json             表的元数据
    tables/
      <时间戳>/             历史启用副本（保留最近 3 份）
        grasps.npz
        meta.json
    enabled -> tables/<时间戳>    相对软链接，原子切换
    .draft.<hex>/           生成中的暂存目录（生成完成后重命名为 draft/，失败则删除）
```

配置物体（`eu_plug_1124` 等）的 `mesh_dir` 指向另一个路径，`model.json` / `draft` / `enabled` 写在该 `mesh_dir` 下，网格文件原地引用不移动。

**`pose6d_perception` 启动时的注册：** 除配置文件里的条目外，节点还扫描 `POSE6D_MODEL_DIR` 下的每个子目录，读取 `model.json` 自动注册未列出的上传物体。以 `.` 开头的隐藏目录跳过；`model.json` 中的 `object_id` 与目录名不一致时打印 WARNING 并跳过。配置文件条目优先，同 ID 不会被上传目录覆盖。

## 抓取表格式

`grasps.npz` 遵循 poseMarker `posemarker.grasp_asset/1` 格式（由 `pose6d_grasp_tables.posemarker.io` 加载和校验），新增了一个本包专有字段。

### poseMarker GRASP_FIELDS

| 字段 | 形状 | 类型 | 说明 |
|------|------|------|------|
| `grasp_id` | (N,) | int64 | 抓取编号（0 起） |
| `T_O_G` | (N, 4, 4) | float64 | 物体系→抓取系 G 的变换（行优先，米） |
| `contact_points_O` | (N, 2, 3) | float64 | 两个接触点在物体系中的位置（m） |
| `contact_normals_O` | (N, 2, 3) | float64 | 两个接触点的外法向（物体系） |
| `approach_O` | (N, 3) | float64 | G 系在物体系中的 +z 轴方向（即接近方向在物体系的单位向量） |
| `contact_width_m` | (N,) | float64 | 两接触点间距（m） |
| `pregrasp_opening_m` | (N,) | float64 | 建议的预开口距离（m） |
| `pad_offset_m` | (N,) | float64 | 指腹偏移量；本包恒为 0 |
| `approach_angle_from_down_deg` | (N,) | float64 | 接近方向与 −z 的夹角（格式兼容；真实场景取自实时位姿） |
| `antipodal_margin` | (N,) | float64 | 对掌裕量（摩擦锥余裕） |
| `pad_edge_margin_m` | (N,) | float64 | 距指腹边缘的余量；本包等于 `pad_width_m / 2` |
| `score` | (N,) | float64 | 综合得分（0–1） |
| `closure_ok` | (N,) | bool | 通过全部碰撞筛选时为 True |
| `stage` | (N,) | str | 生成阶段标识（本包为 `antipodal`） |
| `reject_reason` | (N,) | str | 拒绝原因 token；通过时为空字符串 |

### 本包新增字段

| 字段 | 形状 | 类型 | 说明 |
|------|------|------|------|
| `entry_depth_m` | (N,) | float64 | 物体在夹爪柱内从抓取中心向掌部方向延伸的深度（m）；接近通道和准备位从此处往回退 |

### G 系约定

抓取系 G：**+y** 为闭合方向（指向接触点 0）、**+z** 为接近方向（指尖朝 +z）、原点在两指腹接触中点。`tcpgrip` 的 TCP 位于法兰 +Z 轴 0.25 m 处，`T_grasp_tcp` 恒等（参见 `config/ros/pose6d_perception.yaml`），因此 `T_B_TCP = T_B_C · T_C_O · T_O_G`。

### 加载器与更新方式

vendored 加载器位于 `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/posemarker/`（从 github.com/Mafumaful/poseMarker @87d3103 的 `src/posemarker/` 复制）。详见该目录下的 `VENDORED.md`：说明了复制的文件、省略的文件（`viz.py`、`cli.py` 需要 plotly；`cupclass.py` 未使用）以及更新步骤。

## 生成算法

生成器 (`pose6d_grasp_tables.generator`) 对已缩放到米的网格执行以下步骤：

### 步骤 1：网格检查

- 至少 4 个有效三角面，所有顶点坐标有限
- 包围盒对角线在 5 mm–500 mm 之间（以所选单位换算后）
- 通过有符号体积判断法线方向（体积 < 0 时翻转所有面以确保法线朝外）
- 非封闭网格允许通过，但在 `meta.caveats` 中记录警告

### 步骤 2：表面采样

用面积加权随机采样生成两组样本（固定随机种子 `seed`，可复现）：

| 配置键 | 默认值 | 用途 |
|--------|--------|------|
| `n_samples` | 4000 | 用于对掌配对 |
| `n_dense` | 30000 | 用于夹爪碰撞检查 |

### 步骤 3：对掌配对

从每个样本 p（法向 n）沿 −n 射出光线（向量化 Möller–Trumbore 分块计算），取第一个在 0.5 mm 以外的交点 q（法向 n_q）。保留条件：

- 宽度 `width = |q − p|` 在 [`min_width_m` 0.002, `max_opening_m − 2·clearance_m`]
- 两端法向均在摩擦锥内：`min(n·y, −n_q·y) ≥ cos(atan μ)` 其中 `μ = friction_mu`（默认 0.5）

| 配置键 | 默认值 | 说明 |
|--------|--------|------|
| `min_width_m` | 0.002 | 最小夹持宽度（m） |
| `friction_mu` | 0.5 | 摩擦系数（用于摩擦锥判断） |

配对后以摩擦裕量降序做 NMS（距离 2 mm、角度 10°），保留最多 `max_pairs`（默认 800）个配对。

### 步骤 4：接近方向枚举

以每个配对中点为原点、闭合轴 y 为基，生成 `approach_steps`（默认 12，间隔 30°）个接近方向。每个方向再生成**两种夹爪翻转**（jaw roll）：+y 朝向接触点 0 和 +y 朝向接触点 1（即绕 z 轴翻转 180°），两种变体以相邻行存入表中（每对翻转互为相邻行）。因此一个配对最多贡献 `approach_steps × 2` 行。

### 步骤 5：夹爪碰撞筛选（张口状态）

夹爪几何由 `gripper_model.py` 中的 `GripperModel` 表示（尺寸从 AG2F90-C URDF 网格测量一次后作为常量存储，与配置中的 `gripper:` 节对应）。在每个抓取的 G 系中，对密集点集检查以下区域：

| 拒绝 token | 检查区域 |
|-----------|---------|
| `closing_blocked` | 夹爪张开时两指腹之间（闭合行程内）有物体点 |
| `finger_overlaps_object_when_open` | 张开的手指（23 mm 宽、`finger_thickness_m` 厚的直板，从掌面延伸到指尖）与物体重叠 |
| `palm_object_clearance` | 掌部盒（G 系 −z 方向 0.123 m–0.250 m 之间、|x|/|y| ≤ 37.5 mm）内有物体点 |

夹爪参数（来自 `config/ros/pose6d_perception.yaml` 的 `gripper:` 节）：

| 配置键 | 说明 |
|--------|------|
| `max_opening_m` | 最大开口 |
| `finger_depth_m` | 指深（指尖能伸到接触面以下多深；用于工作区检查） |
| `finger_thickness_m` | 手指厚度 |
| `clearance_m` | 每侧余量 |

### 步骤 6：评分

对通过碰撞筛选的抓取（`closure_ok = True`）计算综合得分（0–1）：

```
score = 0.5 × friction_margin + 0.3 × width_margin + 0.2 × palm_margin
```

其中：

- `friction_margin = clip((friction − cos_limit) / (1 − cos_limit), 0, 1)`，`cos_limit = cos(atan μ)`
- `width_margin = clip(min(width − min_width_m, max_width_m − width) / (0.5 × span), 0, 1)`
- `palm_margin = clip(1 − entry_depth_m / palm_face_m, 0, 1)`，`palm_face_m = 0.123 m`

### 步骤 7：去重与截断

vendored NMS（`GraspAsset.select`，距离阈值 `nms_distance_m`，角度 `nms_angle_deg`）仅在**第一种翻转的候选**中运行，取得分最高的 `max_grasps // 2` 个；随后每个被保留的抓取都附上其相邻配对的翻转副本，两者一起输出。**因此 `max_grasps` 实际上限制了两种翻转合计的通过抓取数。** 被拒绝的抓取保留得分最高的 `max_rejected // 2` 个（同样附上相邻翻转副本），供预览展示。

| 配置键 | 默认值 | 说明 |
|--------|--------|------|
| `max_pairs` | 800 | 配对 NMS 后保留的配对数 |
| `approach_steps` | 12 | 每个配对的接近方向数 |
| `max_grasps` | 500 | 通过抓取保留上限（含两种翻转） |
| `max_rejected` | 1000 | 拒绝样例保留上限（含两种翻转） |
| `nms_distance_m` | 0.005 | NMS 距离阈值（m） |
| `nms_angle_deg` | 10.0 | NMS 角度阈值（度） |
| `seed` | 0 | 随机种子（保证可复现） |

### 输出

通过和拒绝抓取按上述顺序拼合，写入 `draft/grasps.npz`；`meta.json` 记录 schema、单位、坐标系、物体 ID、网格 sha256、夹爪参数、生成参数、各阶段计数和 caveats。

## 识别时如何使用

`pose6d_perception` 在夹爪抓取筛选阶段（`screen`）对每个可靠位姿实例调用 `screen_table_grasps`（`pose6d_perception.table_screening`）。

### 廉价过滤（全量通过抓取）

对 `closure_ok = True` 的抓取按得分降序依次判断：

1. **宽度**：`contact_width_m ≤ max_opening_m − 2·clearance_m`，否则 `WIDTH_EXCEEDS_GRIPPER`
2. **下压角**：准备位接近方向与重力方向夹角 ≤ `grasp_selection.maximum_down_angle_deg`，否则 `DOWN_ANGLE_EXCEEDED`
3. **工作区**：准备位 TCP 和张开的夹爪本体须在该臂的 `workspace_m` 内，否则 `PREPARE_WORKSPACE_INVALID`

### IK 检查（Top-N）

通过廉价过滤的前 `table_check_limit`（默认 20）个候选进行完整检查：

1. 接近通道深度碰撞检查（`check_grasp_path`，与接触圆盘路径相同）
2. 抓取位 IK（`/<arm>/solve_ik`）
3. 准备位 IK

**早停：** 一旦找到一个通过的候选，且下一个候选的得分低于它，立即停止后续 IK 调用。

### 实例最优选择

在所有通过 IK 的候选中：**得分最高优先**，同分时取加权关节行程最小者（`select_table_candidate`）。跨实例选择仍沿用原规则：BASE 系接触点 Z 最高者优先，平局时取关节行程小者。

### 坐标系与位置

抓取位和准备位基于 `entry_depth_m` 计算：

- **入口帧（entry frame）**：`T_B_entry = T_B_C · T_C_O · T_O_G`，原点再沿 −z 退 `entry_depth_m`；对应接触面深度方向的入口，接近通道从此处起算
- **准备位**：从入口帧再沿 −z 退 `prepare_distance_m`

### 回落规则

| 情形 | 行为 |
|------|------|
| 物体没有启用的抓取表 | 使用接触圆盘标注（若有）|
| `enabled` 软链接目标不存在（悬空链接）| 记为 `table_problem`；有标注则回落，无则 `GRASP_TABLE_UNAVAILABLE` |
| `grasps.npz` / `meta.json` 不可读或 schema 不合法 | 同上 |
| 任意浮点字段含非有限值 | 同上 |
| `meta.mesh_sha256` ≠ `model["model_sha256"]` | 同上（提示"网格已变更，需要重新生成并启用"） |
| `meta.mesh_scale_to_m` ≠ `model["mesh_scale_to_m"]` | 同上（提示"抓取表的网格单位与当前配置不一致，请重新生成"）|
| 筛选过程抛出异常 | 同上 |
| 有标注但抓取表通过了载入，只是全部抓取被过滤掉 | `no_candidate`（不再回落到圆盘） |

### 诊断信息（debug bundle）

`report.json` 中与抓取表相关的字段：

| 字段 | 位置 | 说明 |
|------|------|------|
| `table_problem` | 顶层 | 抓取表无法使用时的原因字符串 |
| `instances[].table` | 每个实例 | `{grasps_total, passed_cheap, checked, rejected_by, best}` |
| `instances[].table.best` | 嵌套 | 被选中的最优抓取的 `{grasp_id, table_score, ...}` |
| `instances[].grasp_block_reason` | 每个实例 | 抓取表不可用时的具体原因 |
| `grasp.table_score` | 顶层 `grasp` | 最终选中抓取的得分 |
| markers `t<n>` | 识别图 | 经过接近通道和 IK 检查的抓取位标记 |

### 新增 reason / status 值

| 值 | 触发 | 中文描述 |
|----|------|---------|
| `GRASP_TABLE_UNAVAILABLE` | 抓取表无法加载且没有标注可回落 | 抓取表不可用：`<原因>` |
| `TABLE_FILTERED` | 表载入正常但全部抓取被廉价过滤或 IK 淘汰 | （含各拒绝计数） |
| `WIDTH_EXCEEDS_GRIPPER` | 廉价过滤：宽度超出夹爪 | — |
| `DOWN_ANGLE_EXCEEDED` | 廉价过滤：下压角超限 | — |
| `PREPARE_WORKSPACE_INVALID` | 廉价过滤：准备位在工作区外 | — |
| `GRASP_IK_UNREACHABLE` | IK 检查：抓取位不可达 | — |
| `PREPARE_IK_UNREACHABLE` | IK 检查：准备位不可达 | — |

## 已知限制

- **没有承托面检查：** 识别时不检查物体下方是否有支撑平面（桌面、托盘），与接触圆盘路径一致。
- **手指建模为直板：** `gripper_model.py` 把手指简化为 23 mm × `finger_thickness_m` 的矩形截面直板，忽略了真实连杆的曲线形状；遮挡可能估计不足。
- **YOLO / WAPR 注册在本页面之外：** 新物体的 YOLO 训练和 WAPR `--model id=obj` 注册需要单独进行，完成前该物体在识别中不会被检测到（WAPR 列显示「未知」或不包含该 ID）。
- **表不检查摩擦、重心和动态稳定性：** 得分仅基于几何（摩擦锥余量、宽度余量、掌部余量），没有考虑重心投影、夹持稳定性和物体材质。

## API

以下七个接口由 `:8765` 的 `aiohttp` 服务端提供。需要写权限的接口在请求 Origin 不合法时返回 403（非同源请求被拒绝）。

### `GET /api/pose6d/models`

返回模型目录下所有物体的列表（配置物体 + 上传物体），以及 WAPR 位姿服务器当前已注册的 ID 列表。

**响应**

```json
{
  "root": "/models",
  "models": [
    {
      "object_id": "cube_01",
      "label": "方块",
      "mesh_file": "mesh.obj",
      "mesh_scale_to_m": 0.001,
      "configured": false,
      "registered": false,
      "mesh_present": true,
      "job": null,
      "draft": null,
      "enabled": {"passing": 42, "rejected": 15, "created_at": "2026-12-08T10:00:00+00:00", "stale": false}
    }
  ],
  "pose_server_models": null
}
```

`enabled` / `draft` 为 null 表示该表不存在；`stale: true` 表示网格已更新，需要重新生成。

### `POST /api/pose6d/models`

上传 OBJ 文件，创建新物体模型。

**查询参数**

| 参数 | 说明 |
|------|------|
| `object_id` | 物体 ID，`^[a-z0-9_]{1,48}$` |
| `label` | 显示名称 |
| `unit` | 网格单位：`m`、`cm` 或 `mm` |
| `replace` | `1` 表示替换同 ID 的已有上传 |

请求体为 OBJ 文件的原始字节（Content-Type 任意）。

**响应：** 成功返回该物体的 summary（同 `GET /api/pose6d/models/<id>`），失败返回 `{"error": "<中文原因>"}` 加对应 HTTP 状态码（400 / 409 / 413 / 503）。

### `GET /api/pose6d/models/{object_id}`

返回单个物体的 summary，格式同列表里的单条。

### `GET /api/pose6d/models/{object_id}/mesh.obj`

返回该物体的网格文件（OBJ 原始内容，`Content-Type: text/plain`）。

### `GET /api/pose6d/models/{object_id}/table`

返回指定表（`draft` 或 `enabled`）的预览数据：元数据、按得分排名前 `top` 个通过抓取的 `T_O_G` / 宽度 / 得分 / 进入深度，以及各拒绝原因计数。

**查询参数：** `which=draft|enabled`（默认 `draft`），`top=N`（默认 50，上限 500）。

**响应**

```json
{
  "which": "draft",
  "meta": {"schema": "posemarker.grasp_asset/1", "mesh_sha256": "...", "counts": {...}, ...},
  "mesh_scale_to_m": 0.001,
  "rejected_by": {"closing_blocked": 120, "finger_overlaps_object_when_open": 60},
  "grasps": [
    {"index": 0, "T_O_G": [[...]], "width_m": 0.038, "score": 0.87, "entry_depth_m": 0.012}
  ]
}
```

### `POST /api/pose6d/models/{object_id}/generate`

在后台启动生成任务（全局串行，同时只能运行一个）。成功返回该物体的 summary，`job.state` 为 `queued` 或 `running`（若前序任务刚完成立即开始）。

**响应：** 成功 200；已有任务在运行时 409；配置文件不可用时 503。

### `POST /api/pose6d/models/{object_id}/enable`

把 `draft/` 提升为 `enabled`（原子软链接切换）。草稿不存在、草稿已过期（网格 sha256 不符）或任务正在运行时返回 409。

**响应：** 成功返回该物体的 summary；失败返回 `{"error": "..."}` 加对应状态码。

## 测试

### 生成器与 IO（纯 numpy，可在 Mac 运行）

```bash
pytest src/perception/pose6d_grasp_tables/test/
```

覆盖：40 mm 正方体（宽度、闭合轴、无穿体）、30 mm × 100 mm 圆柱（侧面抓取、无轴向抓取）、120 mm 正方体（0 个通过：超出夹爪开口）；vendored 加载器往返读写；G 系约定（+y/+z）。真实网格集成测试需设置环境变量 `POSE6D_EU_PLUG_OBJ=<OBJ 文件路径>`，测试文件为 `test/test_eu_plug.py`（未设置时跳过）。

### 检测管线（无 ROS）

```bash
pytest src/perception/pose6d_perception/test/test_table_screening.py
pytest src/perception/pose6d_perception/test/test_pipeline.py
```

覆盖：过滤顺序、`table_check_limit` 上限、早停、选择规则、回落到圆盘、抓取表不可读时的 fallback。

### Web 接口

```bash
pytest src/driver/realman_web_control/test/test_pose6d_models.py
```

覆盖：上传 / 生成 / 启用 / 列表端点（临时模型目录 + stub job）；配置物体的处理；替换逻辑；`model.json` 重建。

### Playwright 端到端测试（web-control）

```bash
PLAYWRIGHT_CHROME_PATH=<Chrome 路径> \
  npx playwright test --config config/web-control/playwright.config.mjs \
  website/tests/web-control/pose6d-models.spec.ts
```

`<Chrome 路径>` 为系统中 Chrome 或 Chromium 可执行文件的绝对路径（例如通过 `npx playwright install --dry-run chromium` 查看 ms-playwright 缓存路径，或使用系统 `/Applications/Google Chrome.app/...`）。

覆盖：上传表单、生成进度轮询、草稿预览、启用按钮。
