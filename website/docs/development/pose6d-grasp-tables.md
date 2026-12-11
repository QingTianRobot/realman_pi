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

打开 `:8765/pose6d-models.html`（`/pose6d.html` 顶栏「物体模型与抓取表」按钮）。上传、生成、预览、人工标注、删除和启用都在这个页面。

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

点击「生成抓取表」按钮，后端启动 `python3 -m pose6d_grasp_tables.job <model_dir> --config <pose6d_perception.yaml>`，同一时刻只能有一个物体在生成（全局串行）。页面以 `GET /api/pose6d/models/<id>` 轮询 `job.json` 进度，实时显示进度条和阶段消息。生成结果写到 `draft_auto/`，随后由它加上人工标注、减去人工删除重建 `draft/`；`enabled/` 在生成期间不受影响——生成失败留下之前的草稿。若生成成功但重建草稿失败（例如 `manual.json` 损坏），任务以 failed 结束，消息为「生成成功但重建草稿失败：…」，`draft_auto/` 已是新表，`draft/` 仍是旧草稿。

配置物体（已在 `pose6d_perception.yaml` 的 `models:` 中注册，如 `eu_plug_1124`）同样可以生成；启动前后端会根据当前配置和网格 sha256 重建 `model.json`，网格文件不会被移动。

WAPR 列显示该 ID 是否已被 WAPR 位姿服务器识别（每 30 s 探测一次；WAPR 不响应时显示「未知」）。**新物体要在识别中被使用，还需要在 YOLO 训练集里加入该类、在 `pose6d-vision/compose.yaml` 的 WAPR 服务里用 `--model id=obj` 注册，并重启 `pose6d_perception`；上述操作超出本页面范围，需要单独进行。**

### 预览草稿

生成完成后，点击「预览草稿」（或「预览启用」），列表下方出现全宽 3D 预览区（位于事件日志之上）：画布内物体网格与夹爪线框叠加（颜色越绿分数越高），画布下方一行显示通过数量和生成时淘汰计数。

预览中自动抓取按分数着色（越绿越高），人工标注的抓取为蓝色，已删除的为灰色（取消「显示已删除」可隐藏）。

预览只画分数最高的前 N 个（滑块最多 2000）。分数只看几何（摩擦裕量、指垫接触等），宽面往往分高，所以低分的一类（例如欧规插头 14 mm 的颈部抓取，分数全部低于 40 mm 本体抓取）在不过滤时排不进前 N。「宽度」下拉框按接触宽度（取整到 mm）过滤，括号里是该宽度的通过数量；过滤先于取前 N，所以选 14 mm 就能看到全部颈部抓取。换物体时过滤会复位为「全部」。

### 人工标注

点「人工标注」（列表行或预览上方）进入标注模式：

1. 在模型表面点第一个接触点，再点第二个。两点连线就是夹爪闭合方向；接触点不必点得很准——服务端让两侧夹爪从张口最大处向内闭合，各自碰到的第一个表面才是真正的接触点。
2. 接近方向默认取点第二个点时的视角方向（去掉沿闭合轴的分量）。用「接近角」滑条绕闭合轴旋转；转动视角后点「按当前视角」重新取默认方向。
3. 页面实时显示服务端的检查结果：深绿 = 可行，红 = 不可行（原因：两侧找不到表面、宽度超出夹爪、夹爪先碰到其他表面、张开的手指与物体重叠、掌部碰到物体）；浅绿是附近另外找到的可行位姿——接近角 ±10°/±20°/±30°、中心沿指腹宽度方向 ±3 mm 的组合中可行的，按与标注的接近程度取前 8 个。
4. 「保存标注」后，草稿立即重建：标注本身和附近位姿各出两种夹爪朝向（绕接近轴 180°），全部排在自动抓取之前。不可行的标注不能保存。

`manual.json` 只记录点和方向；每次重建都按当前网格和夹爪参数重新计算。在新网格上不再可行的标注会被跳过，并写进草稿的 caveats。

**替换网格之后：** `manual.json` 和 `excluded.json` 各自记下保存时网格的 `mesh_sha256`。网格被替换后，旧的标注和删除记录都保留，列表分别标出「网格已变更，请检查标注」「网格已变更，请检查删除记录」，但**草稿不能启用**（409「网格已更换：请先检查并删除旧的人工标注和删除记录，再启用」）——旧网格上的标注会以最高优先级进入识别，删除记录也可能删错位置。同时，**新标注和新删除操作也会被拒绝**（409）：`manual.json` 过期时「保存标注」按钮禁用，`excluded.json` 过期时「删除所选」按钮禁用。逐条删除旧标注、恢复旧删除记录后，文件不再过期，新编辑记下新网格，即可正常启用；最后一条删掉时 sha256 一并清除。本功能之前写的 `excluded.json` 没有 sha256，视为未知（不算过期），下一次删除时补写。

### 删除不可用的抓取

在草稿预览里点夹爪线框选中（Shift 多选），选中项显示来源、分数和宽度。「删除所选」把它们写进 `excluded.json`，「撤销」恢复刚才那次删除，「已删除」列表里可以逐条恢复。选中人工抓取时还可以「删除整条标注」（连同它的附近位姿）。

页面按行号提交选择，同时带上预览时草稿的版本（`draft_version`，每次重建草稿都会变）。如果在此期间草稿已被重建（生成任务完成、另一个标签页修改了标注或删除），服务端返回 409「草稿已更新，请刷新预览后重新选择」，不会删错行。正在预览的物体生成完成时，页面会自动重新加载预览。

删除按几何记录（抓取中心、闭合轴、接近方向），不按编号：中心相距 ≤ 2 mm、闭合轴夹角（不分正负）≤ 10°、接近方向夹角 ≤ 5° 的行都算同一个抓取，所以两种夹爪朝向一起删除，重新生成抓取表后也仍然删除。接近方向只容差 5°：人工标注的附近位姿彼此相隔 10°，删除其中一个不会连带删掉相邻的；自动抓取的接近方向相隔 30°，重新生成后仍能匹配。只有通过筛选的行会被删除标记，生成时已淘汰的行保留原来的淘汰原因。被删除的行留在表里，`closure_ok = false`、`reject_reason = "manual_excluded"`，识别时不使用。

人工标注和删除都只改草稿；点「启用」后下一次识别才生效。生成任务运行期间不能修改（409）。

### 启用

预览确认后，点击「启用」：后端把 `draft/` 复制为 `tables/<时间戳>/`，然后原子地将 `enabled` 软链接切换到新目录（旧链接先写临时名再 `os.replace`）。已启用的抓取表最多保留最近 3 份。**下一次识别立即使用新表，不需要重启任何进程。** 启用的是重建后的 `draft/`，人工标注与删除随之生效。

## 文件布局

模型目录挂载路径由环境变量 `POSE6D_MODEL_DIR` 指定，在容器内为 `/models`。`web_control` 以读写方式挂载，`pose6d_perception` 以只读方式挂载。

```
<POSE6D_MODEL_DIR>/
  <object_id>/
    model.json              {object_id, label, mesh_file, mesh_scale_to_m, mesh_sha256, source, created_at, ...}
    mesh.obj                上传的网格（字节不变）
    job.json                {state: queued|running|done|failed, progress, message, started_at, finished_at, counts, ...}
    draft_auto/             生成器输出（grasps.npz + meta.json）
    manual.json             人工标注 {mesh_sha256, annotations: [{id, p, q, approach, created_at, rows}]}
    excluded.json           人工删除 {mesh_sha256, excluded: [{id, centre, axis, approach, stage, created_at}]}
    draft/                  draft_auto + 人工标注行 − 人工删除（每次修改后重建）
      grasps.npz
      meta.json             counts 含 manual / excluded；overlay = {annotations, exclusions}；rebuilt_at、revision（每次重建换新）
    tables/
      <时间戳>/             历史启用副本（保留最近 3 份）
        grasps.npz
        meta.json
    enabled -> tables/<时间戳>    相对软链接，原子切换
    .draft.<hex>/           写入中的暂存目录（完成后重命名，失败则删除）
    .draft-old.<hex>/       重建时换下的旧草稿（换好后删除；替换网格时一并清理）
```

配置物体（`eu_plug_1124` 等）的 `mesh_dir` 指向另一个路径，`model.json` / `draft` / `enabled` 写在该 `mesh_dir` 下，网格文件原地引用不移动。在本功能之前生成的 `draft/` 第一次被修改时复制为 `draft_auto/`。替换网格会删除 `draft_auto/`、`draft/`、`tables/`、`enabled`，但保留 `manual.json` 与 `excluded.json`。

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
| `pad_offset_m` | (N,) | float64 | 指腹偏移量（m）；从指腹中心向指尖方向偏移，使 TCP 后退 `Tz(−pad_offset_m)`；取值来自 `grasp_tables.pad_offsets_m`（配置为 `[0.0, 0.010, 0.020, 0.025]`） |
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
| `source_id` | (N,) | `<U16` | 人工标注行为标注 ID（`m-xxxxxxxx`），生成的行为空串。`stage = "manual"` 标记操作员添加的行。 |

**`pad_offset_m` 在本包中已填充：** 该字段记录从指腹中心向指尖方向的接触距离（m），由 `grasp_tables.pad_offsets_m`（配置为 `[0.0, 0.010, 0.020, 0.025]`）驱动。25 mm 让接触点离指尖只剩 5 mm：传送带上平躺的插头（约 16 mm 高）需要它，较小的偏移会让指尖碰到带面。每个通过 NMS 的姿态会为每个偏移量各生成一行；相应的 TCP 位姿为 `T_O_G · Tz(−pad_offset_m)`，即夹爪整体沿接近方向后退该偏移量，使指腹更深处接触物体。

### G 系约定

抓取系 G：**+y** 为闭合方向（指向接触点 0）、**+z** 为接近方向（指尖朝 +z）、原点在两指腹接触中点。`tcpgrip` 的 TCP 应位于指垫中心（`l` 臂为法兰 +Z 0.212 m，见 `config/ros/realman_coordinates.yaml`），`T_grasp_tcp` 恒等（参见 `config/ros/pose6d_perception.yaml`），因此 `T_B_TCP = T_B_C · T_C_O · T_O_G`。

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

夹爪几何由 `gripper_model.py` 中的 `GripperModel` 表示（尺寸从 AG2F90-C URDF 网格测量一次后作为常量存储，与配置中的 `gripper:` 节对应）。每个接近方向在 **`pad_offsets_m` 中的每个偏移量**处分别检查一次，每次夹爪整体沿 −z 后退相应偏移量（`GripperModel.classify` 的 `offsets` 参数）。在每个抓取的 G 系中，对密集点集检查以下区域：

| 拒绝 token | 检查区域 |
|-----------|---------|
| `closing_blocked` | 夹爪张开时两指腹之间（闭合行程内）有物体点 |
| `finger_overlaps_object_when_open` | 张开的手指（23 mm 宽、`finger_thickness_m` 厚的直板，从掌面延伸到指尖）与物体重叠 |
| `palm_object_clearance` | 掌部盒（G 系 −z 方向 0.123 m–0.250 m 之间、|x|/|y| ≤ 37.5 mm）内有物体点 |
| `manual_excluded` | 操作员在草稿预览中手动删除（`excluded.json` 记录）；`closure_ok = false`，识别时跳过 |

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

**指尖惩罚：** 偏移量 > 0 时，得分乘以衰减系数 `score × (1 − 0.3 · offset / 0.03)`，使离指腹中心更远的接触点得分略低。

### 步骤 7：去重与截断

vendored NMS（`GraspAsset.select`，距离阈值 `nms_distance_m`，角度 `nms_angle_deg`）仅在**每个姿态偏移量 0 的第一种翻转候选**中运行，取得分最高的 `max_grasps // 2` 个（NMS 保留每个姿态一行）；随后每个被保留的姿态都附上其 **所有偏移量** 和两种翻转的全部行一起输出（每个姿态最多输出 `len(pad_offsets_m) × 2` 行）。**因此最终通过行数上限约为 `max_grasps × len(pad_offsets_m)`。** 被拒绝的抓取保留得分最高的 `max_rejected // 2` 个（同样附上相邻翻转副本），供预览展示。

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

人工优先只在同一实例内部生效，实例之间仍按"先清上层"排序；人工行照样经过宽度、朝下角度、准备位工作空间、扫掠、料箱和 IK 检查；`table_check_limit` 在排序后截断，人工行多时会占用自动行的检查名额。

### 廉价过滤（全量通过抓取）

对 `closure_ok = True` 的抓取依次判断，人工标注（`stage = "manual"`）在前，其余按得分降序：

1. **宽度**：`contact_width_m ≤ max_opening_m − 2·clearance_m`，否则 `WIDTH_EXCEEDS_GRIPPER`
2. **下压角**：准备位接近方向与重力方向夹角 ≤ `grasp_selection.maximum_down_angle_deg`，否则 `DOWN_ANGLE_EXCEEDED`
3. **工作区**：准备位 TCP 和张开的夹爪本体须在该臂的 `workspace_m` 内，否则 `PREPARE_WORKSPACE_INVALID`

### IK 检查（Top-N）

通过廉价过滤的候选先按 **10° 仰角分档**（`tilt_bin = floor(tilt_deg / 10)`）升序排列，同档内按得分降序，取前 `table_check_limit`（默认 20）个进行完整检查。人工抓取整体排在自动抓取之前，组内再按 10° 倾角分档和分数排序。对每个候选依次执行：

1. **夹爪扫掠**：指/掌/腕盒沿接近通道拉长后对深度图做射线检测（见 `## 堆叠场景`）
2. **料箱墙壁碰撞**（若在配置中启用了 `bin:` 节）
3. **抓取位 IK**（`/<arm>/solve_ik`）
4. **准备位 IK**

**首通即停：** 一旦某个候选通过所有四步，立即返回，不再检查后续候选。

### 实例最优选择

**实例内：首个通过的抓取胜出。** 同一实例内不再比较多个可行抓取：候选按上面的顺序（10° 倾角分档升序，同档内得分降序）逐个检查，第一个通过全部检查的抓取就是该实例的结果（`select_table_candidate` 只是取出这一个）。

**跨实例：物体最高点（base z）优先，然后关节行程最小。** 各实例的结果之间按 BASE 系物体最高点 z 降序排列，同值时取加权关节行程最小者（`select_across_instances`），即从料堆顶层往下清。没有抓取表、走接触圆盘的实例用接触点 z 代替物体最高点。

### 坐标系与位置

抓取位和准备位基于 `entry_depth_m` 计算：

- **入口帧（entry frame）**：`T_B_entry = T_B_C · T_C_O · T_O_G`，原点再沿 −z 退 `entry_depth_m`；对应接触面深度方向的入口，接近通道从此处起算
- **准备位**：从入口帧再沿 −z 退 `prepare_distance_m`

### 回落规则

| 情形 | 行为 |
|------|------|
| 物体没有启用的抓取表 | 使用接触圆盘标注（若有）|
| `enabled` 软链接目标不存在（悬空链接）| 记为 `table_problem`；有标注则回落，无则 `GRASP_TABLE_UNAVAILABLE`（profile 配置了 `bin:` 时见本表最后一行） |
| `grasps.npz` / `meta.json` 不可读或 schema 不合法 | 同上 |
| 任意浮点字段含非有限值 | 同上 |
| `meta.mesh_sha256` ≠ `model["model_sha256"]` | 同上（提示"网格已变更，需要重新生成并启用"） |
| `meta.mesh_scale_to_m` ≠ `model["mesh_scale_to_m"]` | 同上（提示"抓取表的网格单位与当前配置不一致，请重新生成"）|
| 筛选过程抛出异常，profile **没有** `bin:` | 该实例的原因记入 `table_problem`（见下文诊断信息）；有标注则回落到圆盘，无则 `GRASP_TABLE_UNAVAILABLE` |
| 筛选过程抛出异常，profile **配置了** `bin:` | **不回落**：接触圆盘不检查料箱壁、扫掠和被压住，回落等于绕过料箱检查。该实例记为 `unavailable` / `GRASP_TABLE_FAILED`，`grasp_block_reason` 与 `table_problem` 给出异常 |
| 物体配置了抓取表但表无法载入（上面任一载入问题），profile **配置了** `bin:` | 同样**不回落**：每个实例记为 `unavailable` / `GRASP_TABLE_FAILED`，原因写入该实例的 `table_problem` 和顶层 `table_problems`（顶层 `table_problem` 仍是载入问题本身）。完全没有配置抓取表的纯接触圆盘物体不受影响，在料箱里照常走圆盘 |
| 有标注但抓取表通过了载入，只是全部抓取被过滤掉 | `no_candidate`（不再回落到圆盘） |

### 诊断信息（debug bundle）

`report.json` 中与抓取表相关的字段：

| 字段 | 位置 | 说明 |
|------|------|------|
| `table_problem` | 顶层 | 抓取表无法使用时的原因字符串；若是逐实例筛选抛出异常，则为所有失败实例的 `实例 ID: 原因` 用 `; ` 连接 |
| `table_problems` | 顶层 | 逐实例的抓取表问题：`{实例 ID: 原因}`（筛选异常；配置了 `bin:` 时也包括表无法载入），每个实例各自保留，不会被后一个实例覆盖 |
| `instances[].table_problem` | 每个实例 | 该实例的抓取表问题（同上） |
| `instances[].table` | 每个实例 | `{grasps_total, passed_cheap, checked, rejected_by, best, covered}` |
| `instances[].table.best` | 嵌套 | 被选中的最优抓取的 `{grasp_id, table_score, ...}` |
| `instances[].table.covered` | 嵌套 | 被压住检查结果 `{pixels, rejected}`，`null` 表示未执行 |
| `instances[].grasp_block_reason` | 每个实例 | 抓取表不可用时的具体原因 |
| `grasp.table_score` | 顶层 `grasp` | 最终选中抓取的得分 |
| `depth_file` | 顶层 | 离线回放用深度快照文件名（`"depth.npz"`） |
| markers `tN` | 识别图 | 经过扫掠和 IK 检查的抓取位标记（N = 0, 1, …）；`reason` 字段携带拒绝原因，`part`/`wall` 细化为碰撞部件或墙壁名 |

**`depth.npz` 内容：**

| 数组 | 类型 | 说明 |
|------|------|------|
| `depth_m` | float16 | 冻结帧深度图（m） |
| `K` | float64 | 相机内参矩阵 3×3 |
| `T_base_camera` | float64 | base_link→相机变换 4×4 |
| `joint_positions_rad` | float64 | 冻结帧关节角（rad） |
| `arm_id` | str | 机械臂 ID（`l`/`r`） |
| `object_id` | str | 目标物体 ID |
| `instance_ids` | str[] | 每个实例的 ID |
| `mask_N` | uint8 | 第 N 个实例的 SAM 掩码（N = 0, 1, …） |

**`pose.jpg` 新增叠加层：** 若在配置中启用了 `bin:` 节，则在图上画出料箱口四边形（黄色）；若当前有最优抓取，画出夹爪体素盒轮廓（绿色：已选中，红色：首个被检查但未通过的候选）。

### 新增 reason / status 值

| 值 | 触发 | 中文描述 |
|----|------|---------|
| `GRASP_TABLE_UNAVAILABLE` | 抓取表无法加载且没有标注可回落 | 抓取表不可用：`<原因>` |
| `GRASP_TABLE_FAILED` | 配置了 `bin:` 时抓取表无法载入或筛选时抛出异常（不回落到圆盘） | 抓取表不可用或筛选出错（`<原因>`），已配置料箱，不回退到接触圆盘 |
| `TABLE_FILTERED` | 表载入正常但全部抓取被廉价过滤或 IK 淘汰 | （含各拒绝计数） |
| `WIDTH_EXCEEDS_GRIPPER` | 廉价过滤：宽度超出夹爪 | — |
| `DOWN_ANGLE_EXCEEDED` | 廉价过滤：下压角超限 | — |
| `PREPARE_WORKSPACE_INVALID` | 廉价过滤：准备位在工作区外 | — |
| `GRASP_IK_UNREACHABLE` | IK 检查：抓取位不可达 | — |
| `PREPARE_IK_UNREACHABLE` | IK 检查：准备位不可达 | — |
| `OBJECT_COVERED` | 目标被其他物体压住（凸包内深度更近） | — |
| `BIN_COLLISION` | 夹爪（或准备位）与料箱壁碰撞 | — |
| `DEPTH_MISSING_OR_OCCLUDED` | 表路径：深度图缺失或目标被遮挡，无法做扫掠检查 | — |
| `POSE_OUTSIDE_IMAGE` | 目标位姿投影到图像外，无法渲染自身掩码 | — |

**`rejected_by` 细化键（带冒号的子类型）：**

| 键示例 | 说明 |
|--------|------|
| `GRASP_PATH_COLLISION:finger` / `:palm` / `:wrist` | 夹爪扫掠碰撞，冒号后为碰撞部件名 |
| `BIN_COLLISION:wall_x_neg` | 料箱 x− 侧壁碰撞 |
| `BIN_COLLISION:wall_x_pos` | 料箱 x+ 侧壁碰撞 |
| `BIN_COLLISION:wall_y_neg` | 料箱 y− 侧壁碰撞 |
| `BIN_COLLISION:wall_y_pos` | 料箱 y+ 侧壁碰撞 |
| `BIN_COLLISION:floor` | 料箱底面碰撞 |
| `BIN_COLLISION:prepare_outside_bin` | 准备位不在料箱口内或不在料箱口上方 |

## 堆叠场景

### 背景

2026-12-09 现场测试中，两个相邻欧规插头紧靠放置，`table_check_limit` 设为 20——所有 20 个候选均被接近通道内径 114 mm 的圆柱筛查拒绝，系统报告 `no_candidate`。针对此问题，新增了夹爪体素扫掠、目标自身像素识别、被压住检查和料箱墙壁碰撞，使接近通道筛查更精确，不再把邻近物体误判为阻挡。

### 夹爪扫掠检查

扫掠用的几何来自 `GripperModel` 的手指/掌部盒（按该抓取的张口和 `pad_offset_m` 摆放）和 `gripper.wrist_boxes`（TCP 系下的腕部盒）。没有逐步移动或采样：每个盒沿抓取系 −z 拉长 `entry_depth_m + prepare_distance_m`，一个盒就覆盖了从准备位到抓取位的整段直线接近（`gripper_sweep.py`）。

1. 把所有盒的角点投影到图像，取包围它们的 ROI（若有角点比 `near_plane_m` 更近或在相机后方，则 ROI 为整幅图）。ROI 超过 `maximum_roi_pixels` 时按步长抽稀像素，只为限制计算量。
2. ROI 内每个像素的相机射线与每个盒做 slab 求交，得到进入/离开距离 `near`、`far`。只有 `far > max(near, near_plane_m)` 的射线算穿过该盒：盒在相机后方或离相机不到 `near_plane_m` 的部分被裁掉（看不见，类似腕部离开画面）。
3. 穿过盒的像素若有有效深度 `d` 且 `d ≤ far + depth_tolerance_m`，即为命中：盒前方的任何东西都算，包括站在相机和盒之间、并不在接近通道里的物体。目标自身像素（见下节）永远不算命中；离相机不到 `self_view_max_depth_m` 的像素也不算：腕部相机总能在画面底部看到机器人自己的夹爪和支架（SJD 实测 7–21 cm），它们挡在腕部和掌部扫掠体前面，会让所有抓取都被判为碰撞。这些像素按目标自身像素处理，也计入可观测比例。
4. 按部件（`finger` / `palm` / `wrist`）分别对命中像素做 8 连通聚类；最大簇 ≥ `minimum_cluster_pixels` 时判为碰撞，`part` 取最大簇所在的部件。
5. 没有碰撞时检查可观测性：观测区域内有有效深度或属于目标自身的像素比例须 ≥ `minimum_observed_fraction`，否则拒绝为 `DEPTH_MISSING_OR_OCCLUDED`。`observed_tip_length_m` > 0 时观测区域只是手指盒靠指尖的这一段（配置 0.05 m）；为 0 时是整个手指和掌部扫掠区。腕部不参与这一比例。只看指尖是因为掌部一路拉回准备位，在深色传送带上大片落在没有深度的区域（SJD 实测只有 36–41% 有深度），而插头附近 10 px 内深度缺失不到 1%。

带面检查不在这里，而在初筛阶段（和下压角、准备位工作区一起）：配置了 `support_clearance_m`（> 0）且这一帧拟合出了带面平面（见下文「带面平面」）时，抓取位姿下任一指尖角点高出平面不到 `support_clearance_m`，计为 `GRASP_PATH_COLLISION:support`（提示「夹爪指尖碰带面」）。它只算几个角点，不碰像素，所以放在初筛：SJD 实测排在最前面的 66–140 个抓取都是指尖压进带面的，放在逐个检查里会把 `table_check_limit`（20）的名额全部用掉。`check_sweep` 仍接受 `support_plane` 参数，单独调用时同样会判 `support` 碰撞。

| 配置键 | 位置 | 说明 |
|--------|------|------|
| `gripper.wrist_boxes` | `pose6d_perception.yaml` | TCP 系中覆盖腕部的盒列表（`name`, `center_m`, `size_m`） |
| `grasp_collision.near_plane_m` | — | 盒在相机后方或离相机不到此距离的部分被裁掉，不参与检测（m） |
| `grasp_collision.self_view_max_depth_m` | — | 离相机不到此距离的像素视为机器人自身（夹爪、支架），不算命中（m，0 = 关闭；配置 0.25，须明显小于拍照时到物体的距离） |
| `grasp_collision.depth_tolerance_m` | — | 命中判定 `d ≤ far + depth_tolerance_m` 的容差（m） |
| `grasp_collision.minimum_cluster_pixels` | — | 触发碰撞所需的 8 连通命中像素数 |
| `grasp_collision.minimum_observed_fraction` | — | 有效观测覆盖率下限 |
| `grasp_collision.observed_tip_length_m` | — | 只要求手指靠指尖这一段有深度（m，0 = 整个手指和掌部；配置 0.05） |
| `grasp_collision.support_clearance_m` | — | 指尖最低点须高出带面平面的距离（m，0 = 不做带面检查；配置 0.003） |

拒绝原因格式为 `GRASP_PATH_COLLISION:part`，其中 `part` 为 `finger`、`palm`、`wrist` 或 `support`（指尖低于带面平面）之一（所有腕部盒都归为 `wrist`，不使用 `wrist_boxes` 里的 `name`）。

### 目标自身像素

为避免把物体自身的点云误判为阻挡，系统用网格渲染（z-buffer）找出属于目标的深度像素：对 SAM 掩码膨胀 `self_mask_dilation_px` 像素后，深度值与渲染值之差小于 `self_tolerance_m` 的像素视为物体自身，不参与碰撞计数。SJD 上按估计位姿渲染的网格和实测插头表面相差约 10 mm，所以配置为 0.012。

深度相机还会把物体的高度向外「渗」几个像素：插头轮廓外 5–11 px 的空带面读数和插头一样高，正好落在贴着插头下降的手指通道里。`self_edge_px` > 0 且这一帧有带面平面时，渲染轮廓（或 SAM 掩码）外 `self_edge_px` 像素以内、深度不比目标渲染顶面更近（减去 `self_tolerance_m`）、并且高出带面平面至少 `self_edge_min_height_m` 的像素也算目标自身。带面本身（高度不足）不算，所以指尖压到插头旁边的带面仍然是碰撞。其他检测出的实例的掩码永远不算目标自身，紧挨着的邻居仍是障碍。

| 配置键 | 说明 |
|--------|------|
| `grasp_collision.self_mask_dilation_px` | SAM 掩码膨胀量（像素）；被压住检查的渲染最小值滤波也用它作半径 |
| `grasp_collision.self_tolerance_m` | 渲染深度匹配容差（m） |
| `grasp_collision.self_edge_px` | 轮廓外算作目标边缘的像素宽度（0 = 关闭；配置 12） |
| `grasp_collision.self_edge_min_height_m` | 边缘像素须高出带面平面的最小高度（m，配置 0.008） |

### 带面平面

腕部相机在深色传送带上的深度很花：远离物体的空带面，高度在 ±20 mm 之间（5–95 分位），3–6% 的像素高出 20 mm 以上（SJD 2026-12-09 三次拍摄）。插头自身只高 12–23 mm，单个像素分不清带面和插头，也判断不了指尖离带面差几毫米。所以每个实例筛选前对整帧拟合一个平面（`support_plane.py`）：去掉所有检测实例及其周围 20 px、去掉离相机不到 `self_view_max_depth_m` 的像素，在每 4 个像素取一个的网格上做 RANSAC（内点带 15 mm），再用内点最小二乘重拟合。内点不足采样点的 15%（SJD 腕部画面里带面约占 30%），或平面法线与相机光轴夹角超过 60°，或目标掩码像素的中位高度不在平面上方 −1 到 +8 cm 之间（拟合到的是墙、带子旁的地面等，不在目标下面），就当作没有平面：带面检查和边缘规则都不生效，其余检查照旧。拟合结果记在 trace 的 `support_plane`（法线、偏移、内点数和比例）。只有 `support_clearance_m` 或 `self_edge_px` 大于 0 时才拟合。

### 被压住（OBJECT_COVERED）

若另一物体压在目标上方，抓取即使几何可行也会失败。系统先对目标渲染深度做 `(2·self_mask_dilation_px+1)` 见方的最小值滤波，得到每个像素邻域内最近的渲染表面；再取 SAM 掩码的凸包范围，在该区域内统计实测深度比这个最近渲染面还近 `cover_tolerance_m` 以上的像素，最大 8 连通簇 ≥ `cover_minimum_pixels` 时拒绝，reason 为 `OBJECT_COVERED`。

最小值滤波是为了斜视：相机与物体接近方向成 20–35° 时，几毫米的位姿误差会把渲染出的侧面挪到实测顶面的位置，逐像素比较会把一个没被压住的孤立物体判成 `OBJECT_COVERED`（数百像素）。和邻域最近渲染面比较后，4 mm 横向误差或 6 mm 沿物体 z 的误差不再触发，而真正压在上面的物体（如横放在顶面的 10 mm 杆）比邻域最近面还近，仍会被拒绝。

| 配置键 | 说明 |
|--------|------|
| `grasp_collision.cover_tolerance_m` | 判定"在前方"的深度差阈值（m） |
| `grasp_collision.cover_minimum_pixels` | 触发拒绝的最少像素数 |

### 料箱（`bin:` 配置节）

如果物体在已知尺寸的料箱内抓取，可在配置文件中启用料箱检查，防止夹爪撞箱壁。

在 `config/ros/pose6d_perception.yaml` 对应 profile 的 `bin:` 节填写：

| 键 | 默认值 | 说明 |
|-----|--------|------|
| `pose_base` | — | 料箱内底中心在 `base_link` 中的位置（`x`, `y`, `z`, `yaw_deg`） |
| `inner_size_m` | — | 内腔尺寸 `[长 x, 宽 y, 深（底到口）]` |
| `wall_thickness_m` | — | 箱壁厚度 |
| `margin_m` | 0.010 | 四面墙的碰撞余量（m） |
| `floor_margin_m` | 0.003 | 底面碰撞余量（m） |

五面均会检查（`wall_x_neg` / `wall_x_pos` / `wall_y_neg` / `wall_y_pos` / `floor`）。箱系坐标轴由 `pose_base.yaw_deg` 确定：`x−` 为 −x 侧，`x+` 为 +x 侧，`y−` 为 −y 侧，`y+` 为 +y 侧（均在箱系 xy 平面内）。

此外，当配置了 `bin:` 节时，**准备位检查始终执行**：准备 TCP 若不在料箱口内侧（内底投影缩减 `margin_m`）或不在料箱口上方，则返回拒绝原因 `BIN_COLLISION:prepare_outside_bin`，无额外配置开关。

::: warning 深料箱和窄料箱
准备 TCP 必须在箱口范围内并高于箱沿，但它只在抓取位上方约 `entry_depth_m + prepare_distance_m`（默认 0.10 m）+ `pad_offset_m` 处。料箱深于约 0.12–0.14 m 时，底层物体的抓取会全部被拒绝为 `BIN_COLLISION:prepare_outside_bin`，除非加大 `grasp_target.prepare_distance_m`。宽度方向同样吃紧：掌部宽 75 mm，再加每侧 `margin_m`，在 0.20 m 宽的料箱里，低处物体的抓取中心在 y 方向只有约 ±52 mm 的可用范围。准备位的计算方式没有因料箱而改变。
:::

测量方法：在 RViz 中开启 `base_link` 坐标系，用标尺量取料箱四角和底部到 `base_link` 原点的距离，填入 `pose_base` 和 `inner_size_m`。

### 调参（离线回放）

现场抓取失败后，可将 debug bundle 复制到开发机，用 `replay` 脚本离线调整参数（无需 IK 和机器人）：

```bash
python3 -m pose6d_perception.replay <bundle_dir> \
  --config-root config --model-root <models_dir>
```

`bundle_dir` 内的 `depth.npz` 包含冻结帧的深度图（float16）、相机内参 K、`T_base_camera`、关节角和 SAM 掩码。每次修改 `pose6d_perception.yaml` 中的 `grasp_collision` 参数后重新运行，观察输出的 `rejected_by` 分布，直到目标物体能通过。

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

**查询参数：** `which=draft|enabled`（默认 `draft`），`top=N`（默认 50，上限 2000），`width_mm=W`（可选，只返回接触宽度取整后等于 W mm 的抓取，先过滤再取前 `top`；`include_excluded=1` 时已删除的抓取也按同一宽度过滤），`include_excluded=1`（附带已删除的抓取）。

`width_counts`：所有通过抓取按宽度（取整 mm，字符串键）计数，不受 `width_mm` 影响，供页面列出过滤选项；`width_mm` 原样返回（未过滤时为 `null`）。

`draft_version`：草稿版本（`meta.revision`，旧草稿取 `rebuilt_at` / `created_at`），删除抓取时原样带回；`which=enabled` 时为 `null`。

**响应**

```json
{
  "which": "draft",
  "meta": {"schema": "posemarker.grasp_asset/1", "mesh_sha256": "...", "counts": {...}, ...},
  "mesh_scale_to_m": 0.001,
  "draft_version": "3f2a…",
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

把 `draft/` 提升为 `enabled`（原子软链接切换）。草稿不存在、草稿已过期（网格 sha256 不符）、人工标注或删除记录是在旧网格上做的、或任务正在运行时返回 409。

**响应：** 成功返回该物体的 summary；失败返回 `{"error": "..."}` 加对应状态码。

### 人工标注与删除

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/pose6d/models/{object_id}/manual/preview` | 请求 `{p, q, approach}`（物体系，米）；返回 `{feasible, reason, reason_text, primary, neighbours}`，不写盘 |
| GET | `/api/pose6d/models/{object_id}/manual` | `{annotations, stale}` |
| POST | `/api/pose6d/models/{object_id}/manual` | 保存标注并重建草稿；不可行 400，生成中 409 |
| DELETE | `/api/pose6d/models/{object_id}/manual/{annotation_id}` | 删除整条标注并重建草稿；不存在 404 |
| GET | `/api/pose6d/models/{object_id}/excluded` | `{excluded, stale}` |
| POST | `/api/pose6d/models/{object_id}/excluded` | 请求 `{grasp_indices: [...], draft_version}`（草稿行号，1–500 个；`draft_version` 取自 `table` 预览）；返回 `{added, excluded, counts}`；缺少 `draft_version` 400，草稿已重建 409 |
| DELETE | `/api/pose6d/models/{object_id}/excluded/{exclusion_id}` | 恢复一条删除并重建草稿 |

`GET .../table` 增加 `include_excluded=1`（把已删除行附在末尾），每行增加 `stage`、`excluded`、`source_id`。summary 增加 `manual`、`excluded`（条数；文件损坏时为 null）。写操作与上传相同，校验 Origin。

## 测试

### 生成器与 IO（纯 numpy，可在 Mac 运行）

```bash
pytest src/perception/pose6d_grasp_tables/test/
```

覆盖：40 mm 正方体（宽度、闭合轴、无穿体）、30 mm × 100 mm 圆柱（侧面抓取、无轴向抓取）、120 mm 正方体（0 个通过：超出夹爪开口）；vendored 加载器往返读写；G 系约定（+y/+z）；`test/test_manual.py`、`test/test_overlay.py`（人工抓取几何、附近位姿、草稿重建、删除匹配）。真实网格集成测试需设置环境变量 `POSE6D_EU_PLUG_OBJ=<OBJ 文件路径>`，测试文件为 `test/test_eu_plug.py`（未设置时跳过）。

### 检测管线（无 ROS）

```bash
pytest src/perception/pose6d_perception/test/test_table_screening.py
pytest src/perception/pose6d_perception/test/test_pipeline.py
pytest src/perception/pose6d_perception/test/test_gripper_sweep.py
pytest src/perception/pose6d_perception/test/test_bin_check.py
pytest src/perception/pose6d_perception/test/test_object_render.py
pytest src/perception/pose6d_perception/test/test_debug_bundle.py
pytest src/perception/pose6d_perception/test/test_replay.py
pytest src/perception/pose6d_perception/test/test_imports.py
```

覆盖：过滤顺序、`table_check_limit` 上限、早停、选择规则、回落到圆盘、抓取表不可读时的 fallback；人工抓取优先；夹爪扫掠碰撞（`gripper_sweep`）；料箱墙壁碰撞（`bin_check`）；目标自身渲染与被压住检查（`object_render`）；debug bundle 写入与 depth.npz 格式（`test_debug_bundle`）；离线回放（`test_replay`）；全量 import 检查（`test_imports`）。

### Web 接口

```bash
pytest src/driver/realman_web_control/test/test_pose6d_models.py
```

覆盖：上传 / 生成 / 启用 / 列表端点（临时模型目录 + stub job）；配置物体的处理；替换逻辑；`model.json` 重建；人工标注与删除接口。

### Playwright 端到端测试（web-control）

```bash
PLAYWRIGHT_CHROME_PATH=<Chrome 路径> \
  npx playwright test --config config/web-control/playwright.config.mjs \
  website/tests/web-control/pose6d-models.spec.ts
```

`<Chrome 路径>` 为系统中 Chrome 或 Chromium 可执行文件的绝对路径（例如通过 `npx playwright install --dry-run chromium` 查看 ms-playwright 缓存路径，或使用系统 `/Applications/Google Chrome.app/...`）。

覆盖：子页面路由、上传表单、生成进度轮询、草稿预览、启用按钮、点选标注、选中删除与撤销。
