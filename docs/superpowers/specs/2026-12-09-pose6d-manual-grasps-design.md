# pose6d 物体模型子页面、人工抓取标注与抓取删除

日期：2026-12-09
基线：`feat/pose6d-clutter-grasps`（3b0b98f8，含 PR #141 抓取表与 clutter 筛选）
分支：`feat/pose6d-manual-grasps`

## 目标

1. 把 `/pose6d.html` 的"物体模型与抓取表"面板拆成独立子页面。
2. 人工标注：在模型表面点两个接触点、指定接近方向，生成一个人工抓取，并在它附近采样若干可行位姿。
3. 人工删除：在预览里选中生成的抓取（自动或人工），标记为不可用。

人工抓取在识别时优先；人工删除与人工标注都在"启用"后才影响识别，重新生成抓取表后仍然保留。

## 1. 子页面

- 新页面 `src/driver/realman_web_control/web/pose6d-models.html`，入口脚本 `src/pose6d_models_page.ts`，
  在 `config/web-control/vite.config.mjs` 注册为第 5 个 rollup 入口 `pose6d_models`。
- 面板 HTML 与逻辑仍在 `pose6d_models.ts`；`pose6d.ts` 不再挂载面板，改为页头一个"物体模型与抓取表 →"链接。
- 后端路由不变，`/pose6d-models.html` 由现有静态文件服务提供（与 `params.html` 相同方式）。

## 2. 人工标注

### 交互

1. 在模型行点"人工标注"，打开该物体的 3D 视图并进入标注模式（预览中的自动抓取默认淡显）。
2. 依次点击模型表面两点 p、q（three.js raycast 命中网格，坐标换算到物体坐标系 O，单位米）。
   闭合轴 `y = (q - p) / |q - p|`，宽度 `w = |q - p|`，中心 `c = (p + q) / 2`。
3. 接近方向 `z`：默认取当前相机视线方向 `d`（从相机指向物体）在垂直于 `y` 的平面上的投影并归一化；
   若投影过短（视线与闭合轴近乎平行）则取与 `y` 正交的任意方向。滑条 `接近角 ±180°` 绕 `y` 旋转该默认方向。
4. 每次 p、q 或角度变化，前端向 `POST /api/pose6d/models/{id}/manual/preview` 请求结果（节流 150 ms），
   3D 中画出主抓取（绿=可行，红=不可行并在下方写原因）与附近可行位姿（浅绿）。
5. "保存标注"写入；"重选"清空 p、q。

### 附近位姿采样（`pose6d_grasp_tables/manual.py`，纯 numpy）

输入：网格（米）、`GripperModel`、`GeneratorParams`、p、q、接近向量 z。

- 候选：接近角偏移 `{-30, -20, -10, 0, 10, 20, 30}°`（绕闭合轴）× 中心沿 G 的 x 轴偏移 `{-3, 0, 3} mm`。
- 每个候选：从中心沿 ±y 打射线（复用 `generator.first_hits`），重新求两侧接触点与宽度；
  宽度须在 `[min_width_m, gripper.max_width_m]`；不检查摩擦锥（人工意图优先）。
- 碰撞：用 `GripperModel.classify` 对 `n_dense` 表面点检查，pad offset 取配置中第一个通过的值（与自动生成相同规则）。
- 主抓取（偏移 0, 0）无论是否可行都返回，带 `reason`；附近位姿只返回可行的，按与主抓取的距离
  （角度差 / 10° + 平移 / 3 mm）排序，最多 8 个。每个位姿输出两种 roll，共最多 18 行（含主抓取）。
- 行字段与自动表相同（poseMarker grasp_asset/1 + `entry_depth_m`），`stage="manual"`，
  `score` 取 `1 - 0.05 * 排序序号`（仅用于人工行内部排序），`antipodal_margin` 照常计算供参考。

### 存储

`<object_id>/manual.json`：

```json
{"annotations": [{"id": "m-<8 hex>", "p": [x,y,z], "q": [x,y,z], "approach": [x,y,z],
                  "created_at": "...", "rows": 12}]}
```

只存输入，行在重建草稿时由 `manual.py` 重新计算（网格或夹爪参数变了也一致）。主抓取不可行时拒绝保存（HTTP 400 + 原因）。

## 3. 删除不可用的抓取

### 交互

- 预览中点击某个夹爪线框即选中（加粗高亮，下方显示分数、宽度、接近角、来源 自动/人工）；Shift 多选。
- "删除所选"、"撤销上一次"、"已删除 N 个 · 查看"列表（可单条恢复）。
- 选中人工行时提供"删除整条标注"（从 `manual.json` 移除）与"只删除此位姿"两种操作。
- 已删除的行在预览中以灰色显示，可切换隐藏。

### 存储与匹配

`<object_id>/excluded.json`：

```json
{"mesh_sha256": "...", "excluded": [{"id": "x-<8 hex>", "centre": [x,y,z], "axis": [x,y,z], "approach": [x,y,z], "created_at": "..."}]}
```

重建草稿时，一行匹配某条记录的条件：中心距离 ≤ 2 mm、闭合轴夹角（不计符号）≤ 10°、接近方向夹角 ≤ 5°
（人工附近位姿相隔 10°，不能连带删除；自动抓取接近方向相隔 30°，重新生成后仍匹配）。只标记 `closure_ok=true` 的行。
两种 roll 一起匹配。匹配到的行置 `closure_ok=false`、`reject_reason="manual_excluded"`，保留在表中。
按几何匹配而非 `grasp_id`，因此重新生成后仍有效。

## 4. 草稿重建

新函数 `pose6d_grasp_tables.overlay.rebuild_draft(model_dir, config)`：

1. 读取自动生成的基础表 `draft_auto/`（job 生成结果改写到这里；旧的 `draft/` 首次读取时视为基础表）。
2. 追加 `manual.json` 中全部标注的行。
3. 应用 `excluded.json`。
4. 重新编号 `grasp_id`，写 `draft/`（原子替换），`meta.counts` 增加 `manual`、`excluded`。

触发：生成任务完成、保存/删除标注、删除/恢复抓取。没有自动表但有人工标注时，草稿只含人工行。
`enable` 流程不变（复制 `draft/`）。

## 5. 识别侧优先级

`pose6d_perception/table_screening.py` 排序改为：先 `stage == "manual"` 的行（内部仍按倾角分档、分数），
再自动行。`manual_excluded` 行因 `closure_ok=false` 不参与筛选。

## 6. 接口

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| POST | `/api/pose6d/models/{id}/manual/preview` | `{p, q, approach}` → 主抓取 + 附近位姿（不写盘） |
| POST | `/api/pose6d/models/{id}/manual` | 保存标注，重建草稿 |
| DELETE | `/api/pose6d/models/{id}/manual/{annotation_id}` | 删除标注，重建草稿 |
| GET | `/api/pose6d/models/{id}/manual` | 标注列表 |
| POST | `/api/pose6d/models/{id}/excluded` | `{grasp_indices, draft_version}` → 新增删除记录，重建草稿；`draft_version` 与当前草稿不符时 409 |
| DELETE | `/api/pose6d/models/{id}/excluded/{exclusion_id}` | 恢复，重建草稿 |
| GET | `/api/pose6d/models/{id}/excluded` | 删除列表 |

`table` 预览接口每行增加 `stage`、`excluded` 字段，并可用 `include_excluded=1` 返回灰色行，并返回 `draft_version`（`meta.revision`，每次重建草稿换新）。
写操作沿用现有模型接口的鉴权与生成任务互斥（任务运行中返回 409）。

## 7. 错误处理

- p、q 距离超出夹爪宽度、射线找不到对侧、主抓取碰撞：preview 返回 `feasible=false` 与中文原因，保存返回 400。
- `manual.json` / `excluded.json` 损坏：列表接口报错并提示，不影响自动表；重建草稿失败时保留旧 `draft/`。
- 网格被替换（sha256 变化）：标注与删除记录保留（两个文件都记下保存时的 `mesh_sha256`），页面提示"网格已变更"，
  并且在删除这些旧记录之前不能启用（409）。最后一条删除时清除记下的 sha256。

## 8. 测试

- `test_manual.py`：方块网格上两对面点 → 主抓取可行、附近位姿全部可行且宽度正确；
  点在超宽方向 → 不可行原因；接近方向与闭合轴正交。
- `test_overlay.py`：人工行排在最前、删除匹配（含 roll 与重新生成后仍生效）、只有人工行时的草稿。
- web_control `test_pose6d_models.py`：新接口的成功、400、409 路径。
- perception `test_table_screening.py`：人工行优先于倾角更好的自动行。
- Playwright：`/pose6d-models.html` 路由可打开，`/pose6d.html` 有链接。

## 9. 文档

更新 `website/docs/development/` 中 pose6d 抓取表页面：子页面地址、人工标注与删除流程、存储文件、优先级规则。

## 不做

- 不在页面上编辑自动生成参数。
- 不做框选/套索批量删除（Shift 多选够用，后续需要再加）。
- 不改 YOLO / WAPR 注册流程。
