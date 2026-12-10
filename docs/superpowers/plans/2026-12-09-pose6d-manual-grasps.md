# pose6d Models Subpage, Manual Grasp Annotation and Grasp Deletion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the "物体模型与抓取表" panel to its own page `/pose6d-models.html`, let the operator annotate a grasp by clicking two surface points plus an approach (the server adds feasible nearby poses), and let the operator delete unusable grasps; manual grasps are screened first at detection time.

**Architecture:** A pure-numpy `pose6d_grasp_tables.manual` turns (p, q, approach) into grasps using the generator's ray caster and `GripperModel.classify`. `pose6d_grasp_tables.overlay` stores operator edits (`manual.json`, `excluded.json`) next to the generated table (now `draft_auto/`) and rebuilds `draft/` = auto rows + manual rows with geometry-matched exclusions marked `closure_ok=false`. `ModelStore` (web_control) exposes preview/save/delete/exclude/restore; the browser page draws everything with a new `PreviewScene` (three.js) that supports clicking the mesh and the grasp wireframes. `GraspTable.passing_order` and `table_screening` put `stage == "manual"` rows first.

**Tech Stack:** Python 3.10, numpy, pyyaml, pytest, aiohttp; TypeScript + three.js + Vite; Playwright.

**Spec:** `docs/superpowers/specs/2026-12-09-pose6d-manual-grasps-design.md`

## Global Constraints

- Work in the worktree `/Users/miakho/Organizations/realman_pi-manual-grasps`, branch `feat/pose6d-manual-grasps` (based on `feat/pose6d-clutter-grasps` 3b0b98f8). All paths below are relative to it.
- Object frame O in metres. G frame: +y closing toward contact 0, +z approach, origin between the pads (same as the generator).
- Manual rows: `stage="manual"`, extra field `source_id` = annotation id (`m-<8 hex>`); auto rows `source_id=""`.
- Neighbour sampling: approach offsets `{-30,-20,-10,0,10,20,30}°` about the closing axis × centre shift `{-3,0,3} mm` along G x; at most 8 neighbours; score `1 - 0.05 × rank` (primary rank 0); both jaw rolls emitted.
- Exclusion match: centre distance ≤ 2 mm, closing axis angle (sign ignored) ≤ 10°, approach angle ≤ 10°; matched rows get `closure_ok=false`, `reject_reason="manual_excluded"`.
- Draft layout: `draft_auto/` (generator output), `manual.json`, `excluded.json`, `draft/` (rebuilt). Enabling still copies `draft/`. Edits are refused with HTTP 409 while that object's generation job runs.
- Operator-facing text is Chinese; code comments and identifiers English.
- Test commands (Mac, numpy + pyyaml + pytest + aiohttp installed; create a venv with `python3 -m venv /tmp/pose6d-venv && /tmp/pose6d-venv/bin/pip install -q numpy pyyaml pytest aiohttp msgpack websockets opencv-python-headless` if `python3 -c "import numpy, yaml, aiohttp"` fails, then use `/tmp/pose6d-venv/bin/python` in place of `python3`):
  - Tables: `(cd src/perception/pose6d_grasp_tables && PYTHONPATH=. python3 -m pytest -q -p no:cacheprovider <files>)`
  - Perception: `(cd src/perception/pose6d_perception && PYTHONPATH=".:../pose6d_grasp_tables" python3 -m pytest -q -p no:cacheprovider <files>)`
  - Web: `(cd src/driver/realman_web_control && PYTHONPATH=".:../../perception/pose6d_grasp_tables" python3 -m pytest -q -p no:cacheprovider <files>)`
  - Playwright: `(cd website && npm ci && PLAYWRIGHT_CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" npm run test:web-control -- pose6d-models.spec.ts)`
- Coordination with `feat/pose6d-clutter-grasps` (agreed 2026-12-09, base now 02014503):
  - Manual priority applies **within one instance only** (inside `screen_table_grasps`). Instance order (top-down clearing via `pipeline.select_across_instances`, `OBJECT_COVERED` skips) stays untouched.
  - Manual rows go through every check unchanged (width, down angle, prepare workspace, sweep, bin, IK); only the sort key changes, keeping the 10° tilt bins then score inside each group.
  - Manual rows carry `pad_offset_m` (the smallest passing configured offset).
  - `table_check_limit` truncates after sorting, so many manual rows can use up the auto rows' check slots — intended; document it.
  - In `pose6d.ts` keep the clutter branch's `graspVerdict` / reason texts when removing the panel. In `pose6d-grasp-tables.md` add to the clutter branch's sections (堆叠场景, reason 表, replay), do not rewrite them. `static/` is rebuilt, never hand-merged.
  - Web tests: `(cd src/driver/realman_web_control && PYTHONPATH=".:../../perception/pose6d_grasp_tables:../../perception/pose6d_perception" python3 -m pytest -q -p no:cacheprovider test/)` (baseline 370 passed, 1 skipped); perception baseline 244 passed, 1 skipped.
- Commit messages: Conventional Commits, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

---

### Task 1: Manual grasp geometry (`manual.py`)

**Files:**
- Create: `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/manual.py`
- Test: `src/perception/pose6d_grasp_tables/test/test_manual.py`

**Interfaces:**
- Consumes: `generator.first_hits`, `generator.prepare_mesh`, `generator.sample_surface`, `GeneratorParams`, `GripperModel.classify`.
- Produces: `STAGE`, `REASON_TEXT: dict[str, str]`, `MAX_NEIGHBOURS = 8`, `AnnotationError(ValueError)`, `vector3(value, name) -> np.ndarray`, `ManualContext`, `prepare(vertices_m, faces, gripper, params) -> ManualContext`, `ManualGrasp` (fields `T_O_G, contacts, normals, width_m, opening_m, pad_offset_m, entry_depth_m, antipodal_margin, angle_deg, shift_m, reason`; property `feasible`), `evaluate(ctx, p, q, approach, angle_deg=0.0, shift_m=0.0) -> ManualGrasp`, `annotate(ctx, p, q, approach) -> tuple[ManualGrasp, list[ManualGrasp]]`, `manual_rows(grasps, source_id, gripper) -> dict[str, np.ndarray]`.

- [ ] **Step 1: Write the failing tests**

`src/perception/pose6d_grasp_tables/test/test_manual.py`:

```python
import numpy as np
import pytest

from pose6d_grasp_tables.fixtures import box_obj
from pose6d_grasp_tables.generator import GeneratorParams
from pose6d_grasp_tables.gripper_model import GripperModel
from pose6d_grasp_tables.manual import MAX_NEIGHBOURS, AnnotationError, annotate, evaluate, manual_rows, prepare
from pose6d_grasp_tables.posemarker.io import _validate_grasps, load_obj

GRIPPER = GripperModel(max_opening_m=0.09, finger_thickness_m=0.012, clearance_m=0.005)
PARAMS = GeneratorParams(n_dense=6000)
TOP = ([.02, 0, 0], [-.02, 0, 0], [0, 0, -1])     # across a 40 mm cube, approaching from above


def context(tmp_path, size_mm):
    path = tmp_path / "mesh.obj"
    path.write_text(box_obj(*size_mm))
    mesh = load_obj(path)
    return prepare(mesh.vertices * 0.001, mesh.faces, GRIPPER, PARAMS)


def test_top_grasp_on_a_cube_is_feasible_with_neighbours(tmp_path):
    primary, neighbours = annotate(context(tmp_path, (40, 40, 40)), *TOP)
    assert primary.feasible and primary.reason == ""
    assert primary.width_m == pytest.approx(0.04, abs=1e-6)
    R = primary.T_O_G[:3, :3]
    assert np.allclose(R[:, 1], [1, 0, 0]) and np.allclose(R[:, 2], [0, 0, -1])
    assert np.allclose(R.T @ R, np.eye(3)) and np.linalg.det(R) == pytest.approx(1.0)
    assert np.allclose(primary.T_O_G[:3, 3], 0, atol=1e-9)
    assert np.allclose(primary.contacts, [[.02, 0, 0], [-.02, 0, 0]], atol=1e-9)
    assert primary.pad_offset_m == 0.0 and primary.antipodal_margin == pytest.approx(1.0)
    assert len(neighbours) == MAX_NEIGHBOURS and all(g.feasible for g in neighbours)
    assert [(g.angle_deg, g.shift_m) for g in neighbours[:2]] == [(0.0, -0.003), (0.0, 0.003)]


def test_contacts_come_from_the_jaws_not_from_the_clicks(tmp_path):
    grasp = evaluate(context(tmp_path, (40, 40, 40)), [.019, .005, 0], [-.021, .005, 0], [0, 0, -1])
    assert grasp.feasible and grasp.width_m == pytest.approx(0.04, abs=1e-6)
    assert np.allclose(grasp.T_O_G[:3, 3], [0, .005, 0], atol=1e-9)


def test_neighbours_turn_about_the_closing_axis(tmp_path):
    ctx = context(tmp_path, (40, 40, 40))
    turned = evaluate(ctx, *TOP, angle_deg=30.0)
    assert np.allclose(turned.T_O_G[:3, 1], [1, 0, 0])
    assert turned.T_O_G[:3, 2] @ np.array([0, 0, -1]) == pytest.approx(np.cos(np.radians(30)))


def test_object_wider_than_the_jaws_is_reported(tmp_path):
    primary, neighbours = annotate(context(tmp_path, (100, 20, 20)), [.05, 0, 0], [-.05, 0, 0], [0, 0, -1])
    assert not primary.feasible and primary.reason == "width_out_of_range" and neighbours == []


def test_palm_hitting_a_long_bar_is_reported(tmp_path):
    grasp = evaluate(context(tmp_path, (300, 30, 30)), [0, .015, 0], [0, -.015, 0], [1, 0, 0])
    assert grasp.reason == "palm_object_clearance"


@pytest.mark.parametrize("p, q, approach, text", [
    ([0, 0, 0], [0, 0, 0.0005], [0, 0, -1], "太近"),
    ([.02, 0, 0], [-.02, 0, 0], [1, 0, 0], "平行"),
    ([.02, 0], [-.02, 0, 0], [0, 0, -1], "p"),
    ([.02, 0, 0], [-.02, 0, float("nan")], [0, 0, -1], "q"),
])
def test_bad_input_raises(tmp_path, p, q, approach, text):
    with pytest.raises(AnnotationError, match=text):
        evaluate(context(tmp_path, (40, 40, 40)), p, q, approach)


def test_manual_rows_follow_the_table_schema(tmp_path):
    ctx = context(tmp_path, (40, 40, 40))
    primary, neighbours = annotate(ctx, *TOP)
    rows = manual_rows([primary, *neighbours], "m-0000abcd", GRIPPER)
    _validate_grasps(rows, "rows")
    n = 1 + len(neighbours)
    assert len(rows["grasp_id"]) == 2 * n and rows["entry_depth_m"].shape == (2 * n,)
    assert set(rows["stage"]) == {"manual"} and set(rows["source_id"]) == {"m-0000abcd"}
    assert rows["closure_ok"].all() and set(rows["reject_reason"]) == {""}
    assert rows["score"][0] == rows["score"][1] == 1.0 and rows["score"][2] == pytest.approx(0.95)
    first, twin = rows["T_O_G"][0], rows["T_O_G"][1]
    assert np.allclose(twin[:3, 1], -first[:3, 1]) and np.allclose(twin[:3, 2], first[:3, 2])
    assert np.allclose(rows["contact_points_O"][1], rows["contact_points_O"][0][::-1])


def test_manual_rows_drop_infeasible_grasps(tmp_path):
    bad = evaluate(context(tmp_path, (100, 20, 20)), [.05, 0, 0], [-.05, 0, 0], [0, 0, -1])
    rows = manual_rows([bad], "m-0000abcd", GRIPPER)
    assert rows["T_O_G"].shape == (0, 4, 4) and rows["source_id"].shape == (0,)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `(cd src/perception/pose6d_grasp_tables && PYTHONPATH=. python3 -m pytest -q -p no:cacheprovider test/test_manual.py)`
Expected: FAIL — `ModuleNotFoundError: No module named 'pose6d_grasp_tables.manual'`.

- [ ] **Step 3: Implement `manual.py`**

`src/perception/pose6d_grasp_tables/pose6d_grasp_tables/manual.py`:

```python
"""Operator-annotated grasps: one grasp from two clicked surface points and an approach, plus feasible neighbours.

Object frame O, metres. The operator clicks contact points p and q and picks an approach direction. The closing
axis is +y = (p - q)/|p - q| (toward contact 0, as in the generator) and the approach +z is the given direction
made perpendicular to y. The jaws close from outside: rays start half the maximum opening out along +-y and travel
inward, and the first surface each one meets is that jaw's contact, so the clicks only need to be roughly right.
Collisions use the generator's GripperModel.classify at the configured pad offsets (the smallest passing offset
wins). Neighbours turn the approach about the closing axis and slide the centre along the pad width; only feasible
ones are kept, nearest first.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from .generator import GeneratorParams, first_hits, prepare_mesh, sample_surface
from .gripper_model import GripperModel

STAGE = "manual"
ANGLE_OFFSETS_DEG = (-30.0, -20.0, -10.0, 0.0, 10.0, 20.0, 30.0)
SHIFT_OFFSETS_M = (-0.003, 0.0, 0.003)
MAX_NEIGHBOURS = 8
SCORE_STEP = 0.05
REASON_TEXT = {
    "no_surface": "两侧夹爪之间找不到物体表面",
    "width_out_of_range": "宽度超出夹爪范围",
    "closing_blocked": "夹爪先碰到其他表面",
    "finger_overlaps_object_when_open": "张开的手指与物体重叠",
    "palm_object_clearance": "掌部碰到物体",
}


class AnnotationError(ValueError):
    """The clicked points or the approach cannot define a grasp; the message is shown to the operator."""


def vector3(value, name: str) -> np.ndarray:
    """A finite 3-vector from a JSON list, or AnnotationError naming *name*."""
    array = None
    if isinstance(value, (list, tuple)):
        try:
            array = np.asarray(value, dtype=np.float64)
        except (TypeError, ValueError):
            array = None
    if array is None or array.shape != (3,) or not np.isfinite(array).all():
        raise AnnotationError(f"{name} 必须是 3 个有限数")
    return array


@dataclass(frozen=True)
class ManualContext:
    triangles: np.ndarray      # (F, 3, 3), outward facing
    face_normals: np.ndarray   # (F, 3)
    dense: np.ndarray          # (N, 3) surface sample for the collision check
    gripper: GripperModel
    params: GeneratorParams


def prepare(vertices_m, faces, gripper: GripperModel, params: GeneratorParams) -> ManualContext:
    """Check and orient the mesh (MeshError when unusable) and sample it once for repeated evaluations."""
    vertices, faces, _ = prepare_mesh(vertices_m, faces)
    triangles = vertices[faces]
    cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    dense, _ = sample_surface(vertices, faces, params.n_dense, np.random.default_rng(params.seed))
    return ManualContext(triangles, cross / np.linalg.norm(cross, axis=1, keepdims=True), dense, gripper, params)


@dataclass(frozen=True)
class ManualGrasp:
    T_O_G: np.ndarray
    contacts: np.ndarray        # (2, 3): +y jaw (contact 0), -y jaw
    normals: np.ndarray         # (2, 3) outward face normals at the contacts
    width_m: float
    opening_m: float
    pad_offset_m: float
    entry_depth_m: float
    antipodal_margin: float
    angle_deg: float
    shift_m: float
    reason: str                 # "" when feasible

    @property
    def feasible(self) -> bool:
        return self.reason == ""


def base_frame(p, q, approach) -> np.ndarray:
    """3x3 [x y z]: y = (p - q)/|p - q|, z = approach made perpendicular to y, x = y x z."""
    p, q, approach = vector3(p, "p"), vector3(q, "q"), vector3(approach, "approach")
    axis = p - q
    if np.linalg.norm(axis) < 1e-3:
        raise AnnotationError("两个接触点太近（< 1 mm）")
    y = axis / np.linalg.norm(axis)
    z = approach - (approach @ y) * y
    if np.linalg.norm(z) < 1e-3 * max(1.0, float(np.linalg.norm(approach))):
        raise AnnotationError("接近方向不能与闭合轴平行")
    z = z / np.linalg.norm(z)
    return np.stack([np.cross(y, z), y, z], axis=1)


def turn(R: np.ndarray, degrees: float) -> np.ndarray:
    """Turn the approach about the closing axis: z' = z cos a + x sin a."""
    a = math.radians(degrees)
    y = R[:, 1]
    z = R[:, 2] * math.cos(a) + R[:, 0] * math.sin(a)
    return np.stack([np.cross(y, z), y, z], axis=1)


def evaluate(ctx: ManualContext, p, q, approach, angle_deg: float = 0.0, shift_m: float = 0.0) -> ManualGrasp:
    """The grasp for clicks p, q and *approach*, turned *angle_deg* and shifted *shift_m* along G x."""
    R = turn(base_frame(p, q, approach), angle_deg)
    centre = 0.5 * (vector3(p, "p") + vector3(q, "q")) + shift_m * R[:, 0]
    return _grasp(ctx, R, centre, float(angle_deg), float(shift_m))


def _grasp(ctx: ManualContext, R: np.ndarray, centre: np.ndarray, angle_deg: float, shift_m: float) -> ManualGrasp:
    gripper, params = ctx.gripper, ctx.params
    y = R[:, 1]
    T = np.eye(4)
    T[:3, :3] = R
    T[:3, 3] = centre

    def result(reason, **values):
        fields = dict(contacts=np.zeros((2, 3)), normals=np.zeros((2, 3)), width_m=0.0, opening_m=0.0,
                      pad_offset_m=0.0, entry_depth_m=0.0, antipodal_margin=0.0)
        fields.update(values)
        return ManualGrasp(T_O_G=T, angle_deg=angle_deg, shift_m=shift_m, reason=reason, **fields)

    half = 0.5 * gripper.max_opening_m
    origins = np.stack([centre + half * y, centre - half * y])
    t, face = first_hits(origins, np.stack([-y, y]), ctx.triangles, t_min=0.0)
    if not np.isfinite(t).all():
        return result("no_surface")
    contacts = np.stack([centre + (half - t[0]) * y, centre - (half - t[1]) * y])
    width = float((contacts[0] - contacts[1]) @ y)
    if not params.min_width_m <= width <= gripper.max_width_m:
        return result("width_out_of_range", contacts=contacts, width_m=width)
    T[:3, 3] = 0.5 * (contacts[0] + contacts[1])
    normals = ctx.face_normals[face]
    opening = min(width + 2 * gripper.clearance_m, gripper.max_opening_m)
    cos_limit = math.cos(math.atan(params.friction_mu))
    friction = min(1.0, float(-(normals[0] @ normals[1])))
    margin = float(np.clip((friction - cos_limit) / (1 - cos_limit), 0, 1))
    local = ((ctx.dense - T[:3, 3]) @ R)[None]
    first_reason, entry = None, 0.0
    for offset in params.pad_offsets_m:
        reasons, depth = gripper.classify(local, np.array([width]), np.array([opening]), np.array([offset]))
        entry = float(depth[0])
        first_reason = str(reasons[0]) if first_reason is None else first_reason
        if reasons[0] == "":
            return result("", contacts=contacts, normals=normals, width_m=width, opening_m=opening,
                          pad_offset_m=float(offset), entry_depth_m=entry, antipodal_margin=margin)
    return result(first_reason, contacts=contacts, normals=normals, width_m=width, opening_m=opening,
                  pad_offset_m=float(params.pad_offsets_m[0]), entry_depth_m=entry, antipodal_margin=margin)


def annotate(ctx: ManualContext, p, q, approach) -> tuple[ManualGrasp, list[ManualGrasp]]:
    """The operator's grasp (feasible or not) and up to MAX_NEIGHBOURS feasible neighbours, nearest first."""
    primary = evaluate(ctx, p, q, approach)
    neighbours = []
    for angle in ANGLE_OFFSETS_DEG:
        for shift in SHIFT_OFFSETS_M:
            if angle == 0 and shift == 0:
                continue
            grasp = evaluate(ctx, p, q, approach, angle, shift)
            if grasp.feasible:
                neighbours.append(grasp)
    neighbours.sort(key=lambda g: (abs(g.angle_deg) / 10 + abs(g.shift_m) / 0.003, abs(g.angle_deg),
                                   g.angle_deg, g.shift_m))
    return primary, neighbours[:MAX_NEIGHBOURS]


def manual_rows(grasps, source_id: str, gripper: GripperModel) -> dict:
    """Table rows (poseMarker fields + entry_depth_m + source_id) for the feasible grasps, in order, both rolls."""
    keep = [g for g in grasps if g.feasible]
    n = len(keep)
    T = np.stack([g.T_O_G for g in keep]) if n else np.zeros((0, 4, 4))
    flipped = T.copy()
    flipped[:, :3, :2] *= -1                      # roll 180 deg about z: +y toward the other contact
    contacts = np.stack([g.contacts for g in keep]) if n else np.zeros((0, 2, 3))
    normals = np.stack([g.normals for g in keep]) if n else np.zeros((0, 2, 3))
    poses = np.stack([T, flipped], axis=1).reshape(-1, 4, 4)
    approach = poses[:, :3, 2]

    def twice(values):
        return np.repeat(np.asarray(values, dtype=np.float64), 2)

    return {
        "grasp_id": np.arange(2 * n, dtype=np.int64),
        "T_O_G": poses,
        "contact_points_O": np.stack([contacts, contacts[:, ::-1]], axis=1).reshape(-1, 2, 3),
        "contact_normals_O": np.stack([normals, normals[:, ::-1]], axis=1).reshape(-1, 2, 3),
        "approach_O": approach.copy(),
        "contact_width_m": twice([g.width_m for g in keep]),
        "pregrasp_opening_m": twice([g.opening_m for g in keep]),
        "pad_offset_m": twice([g.pad_offset_m for g in keep]),
        "approach_angle_from_down_deg": np.degrees(np.arccos(np.clip(-approach[:, 2], -1, 1))),
        "antipodal_margin": twice([g.antipodal_margin for g in keep]),
        "pad_edge_margin_m": np.full(2 * n, 0.5 * gripper.pad_width_m),
        "score": twice(np.maximum(0.05, 1.0 - SCORE_STEP * np.arange(n))),
        "closure_ok": np.ones(2 * n, dtype=bool),
        "stage": np.full(2 * n, STAGE, dtype="<U16"),
        "reject_reason": np.full(2 * n, "", dtype="<U40"),
        "entry_depth_m": twice([g.entry_depth_m for g in keep]),
        "source_id": np.full(2 * n, source_id, dtype="<U16"),
    }
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `(cd src/perception/pose6d_grasp_tables && PYTHONPATH=. python3 -m pytest -q -p no:cacheprovider test/test_manual.py)`
Expected: 11 passed. If `test_palm_hitting_a_long_bar_is_reported` reports `finger_overlaps_object_when_open` instead, check the bar is 30 mm wide (|y| ≤ 15 mm) and the opening is (30 + 10)/2 = 20 mm: fingers then start at |y| = 20 mm, outside the bar, so only the palm can hit.

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_grasp_tables/pose6d_grasp_tables/manual.py src/perception/pose6d_grasp_tables/test/test_manual.py
git commit -m "feat(pose6d): compute manual grasps and feasible neighbours from two clicked points

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Operator edits overlay and manual-first ordering

**Files:**
- Create: `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/overlay.py`
- Modify: `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/table.py` (`GraspTable.passing_order`)
- Test: `src/perception/pose6d_grasp_tables/test/test_overlay.py`, `src/perception/pose6d_grasp_tables/test/test_table.py`

**Interfaces:**
- Consumes: Task 1 `annotate`, `manual_rows`, `prepare`, `AnnotationError`; `table.read_table/write_table/read_model/read_json/write_json/mesh_sha256/SCHEMA`.
- Produces: `AUTO_DIR = "draft_auto"`, `ANNOTATIONS_FILE = "manual.json"`, `EXCLUSIONS_FILE = "excluded.json"`, `EXCLUDED_REASON = "manual_excluded"`, `now() -> str`, `new_id(prefix) -> str`, `read_annotations(model_dir) -> {"mesh_sha256": str|None, "annotations": list[dict]}`, `write_annotations(model_dir, annotations, mesh_sha)`, `read_exclusions(model_dir) -> list[dict]`, `write_exclusions(model_dir, items)`, `exclusion_record(T) -> {"centre","axis","approach"}`, `excluded_mask(T_O_G, records) -> np.ndarray[bool]`, `rebuild_draft(model_dir, config_file) -> dict` (the new `meta.counts`: `passing, rejected, manual, excluded, rejected_by, ...`). `GraspTable.passing_order()` returns manual rows first.

- [ ] **Step 1: Write the failing ordering test**

Append to `src/perception/pose6d_grasp_tables/test/test_table.py` (it already imports `np`, `hand_built_table`, `read_table`, `write_table`; add any that are missing at the top):

```python
def test_passing_order_puts_manual_rows_first(tmp_path):
    grasps, meta = hand_built_table([np.eye(4)] * 4, widths=[.02] * 4, scores=[.9, .5, .8, .7],
                                    closure_ok=[True, True, True, False])
    grasps["stage"] = np.array(["antipodal", "manual", "antipodal", "manual"], dtype="<U16")
    write_table(tmp_path / "t", grasps, meta)
    assert read_table(tmp_path / "t").passing_order().tolist() == [1, 0, 2]
```

- [ ] **Step 2: Write the failing overlay tests**

`src/perception/pose6d_grasp_tables/test/test_overlay.py`:

```python
from pathlib import Path

import numpy as np
import pytest
import yaml

from pose6d_grasp_tables.fixtures import box_obj, hand_built_table
from pose6d_grasp_tables.overlay import (EXCLUDED_REASON, exclusion_record, rebuild_draft, write_annotations,
                                         write_exclusions)
from pose6d_grasp_tables.table import mesh_sha256, read_table, write_json, write_table

REPO_YAML = Path(__file__).resolve().parents[4] / "config/ros/pose6d_perception.yaml"
TOP = {"id": "m-0000abcd", "p": [.02, 0, 0], "q": [-.02, 0, 0], "approach": [0, 0, -1], "created_at": "x"}
FLIP = np.diag([-1.0, -1.0, 1.0, 1.0])     # roll twin of the identity grasp


def config(tmp_path):
    raw = yaml.safe_load(REPO_YAML.read_text(encoding="utf-8"))
    raw["grasp_tables"].update(n_samples=600, n_dense=4000, max_pairs=200, approach_steps=6)
    path = tmp_path / "pose6d_perception.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return path


def model(tmp_path, size_mm=40):
    directory = tmp_path / "models" / "box"
    directory.mkdir(parents=True)
    (directory / "mesh.obj").write_text(box_obj(size_mm, size_mm, size_mm))   # millimetres
    write_json(directory / "model.json", {"object_id": "box", "label": "盒子", "mesh_file": "mesh.obj",
                                          "mesh_scale_to_m": 0.001, "mesh_sha256": mesh_sha256(directory / "mesh.obj")})
    return directory


def shifted(z):
    T = np.eye(4)
    T[2, 3] = z
    return T


def auto_table(directory, poses, where="draft_auto"):
    grasps, meta = hand_built_table(poses, widths=[.04] * len(poses), scores=[.9 - .1 * i for i in range(len(poses))],
                                    mesh_sha256=mesh_sha256(directory / "mesh.obj"))
    meta["mesh_scale_to_m"] = 0.001
    write_table(directory / where, grasps, meta)


def test_rebuild_without_edits_copies_the_auto_table(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4), shifted(.005), shifted(.01)])
    counts = rebuild_draft(directory, config(tmp_path))
    draft = read_table(directory / "draft")
    assert len(draft) == 3 and counts["passing"] == 3 and counts["manual"] == 0 and counts["excluded"] == 0
    assert draft.grasps["source_id"].tolist() == [""] * 3 and draft.meta["overlay"] == {"annotations": 0, "exclusions": 0}


def test_manual_rows_come_first(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4), shifted(.005), shifted(.01)])
    write_annotations(directory, [TOP], None)
    counts = rebuild_draft(directory, config(tmp_path))
    draft = read_table(directory / "draft")
    first = draft.passing_order()[0]
    assert counts["manual"] == 18 and len(draft) == 3 + 18
    assert draft.grasps["stage"][first] == "manual" and draft.grasps["source_id"][first] == "m-0000abcd"
    assert draft.grasps["grasp_id"].tolist() == list(range(21))


def test_exclusions_match_both_rolls_and_survive_regeneration(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4), FLIP, shifted(.01)])
    write_exclusions(directory, [{"id": "x-0000abcd", **exclusion_record(np.eye(4)), "created_at": "x"}])
    counts = rebuild_draft(directory, config(tmp_path))
    draft = read_table(directory / "draft")
    assert draft.grasps["closure_ok"].tolist() == [False, False, True]
    assert draft.grasps["reject_reason"][0] == EXCLUDED_REASON
    assert counts["excluded"] == 2 and counts["rejected_by"][EXCLUDED_REASON] == 2
    auto_table(directory, [shifted(.01), np.eye(4), FLIP])          # "regenerated": new order, same poses
    rebuild_draft(directory, config(tmp_path))
    assert read_table(directory / "draft").grasps["closure_ok"].tolist() == [True, False, False]


def test_exclusion_tolerance(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [shifted(.0015), shifted(.0030)])
    write_exclusions(directory, [{"id": "x-0000abcd", **exclusion_record(np.eye(4)), "created_at": "x"}])
    rebuild_draft(directory, config(tmp_path))
    assert read_table(directory / "draft").grasps["closure_ok"].tolist() == [False, True]


def test_only_manual_rows_without_an_auto_table(tmp_path):
    directory = model(tmp_path)
    write_annotations(directory, [TOP], None)
    counts = rebuild_draft(directory, config(tmp_path))
    draft = read_table(directory / "draft")
    assert counts["manual"] == len(draft) == 18
    assert draft.meta["mesh_sha256"] == mesh_sha256(directory / "mesh.obj") and draft.meta["mesh_scale_to_m"] == 0.001
    assert draft.meta["generator"]["name"] == "pose6d_grasp_tables.manual"


def test_infeasible_annotation_is_skipped_with_a_caveat(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4)])
    write_annotations(directory, [{**TOP, "approach": [1, 0, 0]}], None)    # parallel to the closing axis
    counts = rebuild_draft(directory, config(tmp_path))
    draft = read_table(directory / "draft")
    assert len(draft) == 1 and counts["manual"] == 0
    assert any("m-0000abcd" in caveat for caveat in draft.meta["caveats"])


def test_nothing_to_write_removes_the_draft(tmp_path):
    directory = model(tmp_path)
    (directory / "draft").mkdir()
    counts = rebuild_draft(directory, config(tmp_path))
    assert counts["passing"] == 0 and not (directory / "draft").exists()


def test_a_draft_from_before_edits_is_adopted_as_the_auto_table(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4)], where="draft")
    rebuild_draft(directory, config(tmp_path))
    assert (directory / "draft_auto" / "meta.json").is_file()
    assert "overlay" in read_table(directory / "draft").meta


def test_malformed_edits_raise_and_keep_the_draft(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4)])
    rebuild_draft(directory, config(tmp_path))
    write_json(directory / "manual.json", {"annotations": [{"id": "bad"}]})
    with pytest.raises(ValueError):
        rebuild_draft(directory, config(tmp_path))
    write_json(directory / "manual.json", {"annotations": []})
    write_json(directory / "excluded.json", {"excluded": [{"id": "x-0000abcd", "centre": [0, 0, 0],
                                                            "axis": [0, 0, 0], "approach": [0, 0, 1]}]})
    with pytest.raises(ValueError):
        rebuild_draft(directory, config(tmp_path))
    assert len(read_table(directory / "draft")) == 1
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `(cd src/perception/pose6d_grasp_tables && PYTHONPATH=. python3 -m pytest -q -p no:cacheprovider test/test_overlay.py test/test_table.py)`
Expected: FAIL — `No module named 'pose6d_grasp_tables.overlay'`, and `test_passing_order_puts_manual_rows_first` fails with `[0, 2, 1] != [1, 0, 2]`.

- [ ] **Step 4: Make `passing_order` put manual rows first**

In `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/table.py` replace `GraspTable.passing_order`:

```python
    def passing_order(self) -> np.ndarray:
        """Indices of closure_ok grasps: operator (stage "manual") rows first, then highest score first.

        np.lexsort is stable, so equal keys keep table order."""
        index = np.flatnonzero(self.grasps["closure_ok"])
        automatic = self.grasps["stage"][index] != "manual"
        return index[np.lexsort((-self.grasps["score"][index], automatic))]
```

- [ ] **Step 5: Implement `overlay.py`**

`src/perception/pose6d_grasp_tables/pose6d_grasp_tables/overlay.py`:

```python
"""Operator edits layered over the generated grasp table.

``draft_auto/`` holds what the generator produced. ``manual.json`` holds the operator's annotations (inputs only;
their rows are recomputed on every rebuild, so a mesh or gripper change is picked up) and ``excluded.json`` the
grasps the operator deleted, recorded by geometry so they survive regeneration. ``rebuild_draft`` writes
``draft/`` = auto rows + manual rows; excluded rows stay in the table with ``closure_ok=false`` and
``reject_reason="manual_excluded"`` so the page can show and restore them. Enabling still copies ``draft/``.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import re
import shutil
import uuid

import numpy as np
import yaml

from .generator import GeneratorParams
from .gripper_model import GripperModel
from .manual import AnnotationError, annotate, manual_rows, prepare
from .posemarker.io import GRASP_FIELDS, load_obj
from .table import SCHEMA, mesh_sha256, read_json, read_model, read_table, write_json, write_table

AUTO_DIR = "draft_auto"
ANNOTATIONS_FILE = "manual.json"
EXCLUSIONS_FILE = "excluded.json"
EXCLUDED_REASON = "manual_excluded"
MATCH_DISTANCE_M = 0.002
MATCH_ANGLE_DEG = 10.0
ROW_KEYS = tuple(GRASP_FIELDS) + ("entry_depth_m", "source_id")
ANNOTATION_ID = re.compile(r"^m-[0-9a-f]{8}$")
EXCLUSION_ID = re.compile(r"^x-[0-9a-f]{8}$")
CAVEAT_PREFIX = "人工标注 "


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _vector(value, nonzero: bool = False) -> bool:
    if (not isinstance(value, list) or len(value) != 3
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in value)):
        return False
    return not nonzero or any(v != 0 for v in value)


def read_annotations(model_dir) -> dict:
    """{"mesh_sha256": str | None, "annotations": [...]}; empty when missing, ValueError when malformed."""
    path = Path(model_dir) / ANNOTATIONS_FILE
    if not path.exists():
        return {"mesh_sha256": None, "annotations": []}
    value = read_json(path)
    items = value.get("annotations") if isinstance(value, dict) else None
    if not isinstance(items, list):
        raise ValueError(f"{ANNOTATIONS_FILE} 格式错误")
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                or not ANNOTATION_ID.fullmatch(item["id"])
                or not all(_vector(item.get(key)) for key in ("p", "q", "approach"))):
            raise ValueError(f"{ANNOTATIONS_FILE} 含无效标注")
    return {"mesh_sha256": value.get("mesh_sha256"), "annotations": items}


def write_annotations(model_dir, annotations, mesh_sha) -> None:
    write_json(Path(model_dir) / ANNOTATIONS_FILE, {"mesh_sha256": mesh_sha, "annotations": list(annotations)})


def read_exclusions(model_dir) -> list:
    """The exclusion records; [] when missing, ValueError when malformed."""
    path = Path(model_dir) / EXCLUSIONS_FILE
    if not path.exists():
        return []
    value = read_json(path)
    items = value.get("excluded") if isinstance(value, dict) else None
    if not isinstance(items, list):
        raise ValueError(f"{EXCLUSIONS_FILE} 格式错误")
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                or not EXCLUSION_ID.fullmatch(item["id"]) or not _vector(item.get("centre"))
                or not _vector(item.get("axis"), nonzero=True) or not _vector(item.get("approach"), nonzero=True)):
            raise ValueError(f"{EXCLUSIONS_FILE} 含无效记录")
    return items


def write_exclusions(model_dir, items) -> None:
    write_json(Path(model_dir) / EXCLUSIONS_FILE, {"excluded": list(items)})


def exclusion_record(T) -> dict:
    T = np.asarray(T, dtype=np.float64)
    return {"centre": T[:3, 3].tolist(), "axis": T[:3, 1].tolist(), "approach": T[:3, 2].tolist()}


def excluded_mask(T_O_G, records) -> np.ndarray:
    """Rows within MATCH_DISTANCE_M and MATCH_ANGLE_DEG of any record (closing axis sign ignored: both rolls)."""
    T = np.asarray(T_O_G, dtype=np.float64).reshape(-1, 4, 4)
    mask = np.zeros(len(T), dtype=bool)
    cos_limit = math.cos(math.radians(MATCH_ANGLE_DEG))
    for record in records:
        centre = np.asarray(record["centre"], dtype=np.float64)
        axis = np.asarray(record["axis"], dtype=np.float64)
        approach = np.asarray(record["approach"], dtype=np.float64)
        axis, approach = axis / np.linalg.norm(axis), approach / np.linalg.norm(approach)
        near = np.linalg.norm(T[:, :3, 3] - centre, axis=1) <= MATCH_DISTANCE_M + 1e-9
        same_axis = np.abs(T[:, :3, 1] @ axis) >= cos_limit
        same_approach = T[:, :3, 2] @ approach >= cos_limit
        mask |= near & same_axis & same_approach
    return mask


def _load_config(config_file):
    raw = yaml.safe_load(Path(config_file).read_text(encoding="utf-8")) or {}
    return GripperModel.from_config(raw.get("gripper")), GeneratorParams.from_config(raw.get("grasp_tables"))


def _migrate(model_dir: Path) -> None:
    """A draft written before operator edits existed is the generator's table: keep a copy as draft_auto/."""
    draft, auto = model_dir / "draft", model_dir / AUTO_DIR
    if auto.exists() or not (draft / "meta.json").is_file():
        return
    if "overlay" in read_json(draft / "meta.json"):
        return
    shutil.copytree(draft, auto)


def _auto_rows(table) -> dict:
    rows = {key: table.grasps[key] for key in ROW_KEYS if key != "source_id"}
    rows["source_id"] = np.full(len(table), "", dtype="<U16")
    return rows


def _fresh_meta(model: dict, model_dir: Path, gripper: GripperModel, params: GeneratorParams) -> dict:
    return {
        "schema": SCHEMA, "units": "m",
        "frames": {"O": "object mesh frame scaled to metres",
                   "G": "+y closing toward contact 0, +z approach, origin between the pads"},
        "object_id": model["object_id"], "mesh_file": model["mesh_file"],
        "mesh_sha256": mesh_sha256(model_dir / model["mesh_file"]),
        "mesh_scale_to_m": model["mesh_scale_to_m"],
        "gripper": {"name": "Changingtek AG2F90-C", **asdict(gripper)},
        "generator": {"name": "pose6d_grasp_tables.manual", **asdict(params)},
        "counts": {"passing": 0, "rejected": 0, "pairs": {}, "rejected_by": {}},
        "caveats": [],
        "extra_fields": {"entry_depth_m": "object depth behind the grasp centre inside the jaw column (m)",
                         "source_id": "manual annotation id for operator rows, empty for generated rows"},
        "created_at": now(),
    }


def rebuild_draft(model_dir, config_file) -> dict:
    """Write draft/ = draft_auto/ + manual.json rows, with excluded.json applied; return the new meta counts.

    Raises ValueError/OSError (draft/ unchanged) when an input cannot be read. With nothing to write the draft is
    removed. Annotations that are no longer feasible (mesh or gripper changed) are skipped with a caveat.
    """
    model_dir = Path(model_dir)
    gripper, params = _load_config(config_file)
    model = read_model(model_dir)
    annotations = read_annotations(model_dir)["annotations"]
    exclusions = read_exclusions(model_dir)
    _migrate(model_dir)
    auto = model_dir / AUTO_DIR
    base = read_table(auto) if (auto / "meta.json").is_file() else None
    parts, caveats = [], []
    if base is not None:
        parts.append(_auto_rows(base))
    if annotations:
        mesh = load_obj(model_dir / model["mesh_file"])
        context = prepare(mesh.vertices * float(model["mesh_scale_to_m"]), mesh.faces, gripper, params)
        for annotation in annotations:
            try:
                primary, neighbours = annotate(context, annotation["p"], annotation["q"], annotation["approach"])
            except AnnotationError:
                primary, neighbours = None, []
            if primary is None or not primary.feasible:
                caveats.append(f"{CAVEAT_PREFIX}{annotation['id']} 在当前网格上不可行，已跳过")
                continue
            parts.append(manual_rows([primary, *neighbours], annotation["id"], gripper))
    draft = model_dir / "draft"
    if sum(len(part["grasp_id"]) for part in parts) == 0:
        shutil.rmtree(draft, ignore_errors=True)
        return {"passing": 0, "rejected": 0, "manual": 0, "excluded": 0, "rejected_by": {}}
    grasps = {key: np.concatenate([part[key] for part in parts]) for key in ROW_KEYS}
    grasps["stage"] = grasps["stage"].astype("<U16")
    grasps["source_id"] = grasps["source_id"].astype("<U16")
    mask = excluded_mask(grasps["T_O_G"], exclusions)
    grasps["closure_ok"] = grasps["closure_ok"].astype(bool) & ~mask
    grasps["reject_reason"] = np.where(mask, EXCLUDED_REASON, grasps["reject_reason"]).astype("<U40")
    grasps["grasp_id"] = np.arange(len(mask), dtype=np.int64)
    ok, manual = grasps["closure_ok"], grasps["stage"] == "manual"
    meta = dict(base.meta) if base is not None else _fresh_meta(model, model_dir, gripper, params)
    counts = dict(meta.get("counts") or {})
    rejected_by = {key: value for key, value in (counts.get("rejected_by") or {}).items() if key != EXCLUDED_REASON}
    if mask.any():
        rejected_by[EXCLUDED_REASON] = int(mask.sum())
    counts.update(passing=int(ok.sum()), rejected=int((~ok).sum()), manual=int((manual & ok).sum()),
                  excluded=int(mask.sum()), rejected_by=rejected_by)
    meta.update(counts=counts,
                caveats=[c for c in meta.get("caveats") or [] if not c.startswith(CAVEAT_PREFIX)] + caveats,
                overlay={"annotations": len(annotations), "exclusions": len(exclusions)}, rebuilt_at=now())
    staging = model_dir / f".draft.{uuid.uuid4().hex}"
    try:
        write_table(staging, grasps, meta)
        shutil.rmtree(draft, ignore_errors=True)
        os.replace(staging, draft)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return counts
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `(cd src/perception/pose6d_grasp_tables && PYTHONPATH=. python3 -m pytest -q -p no:cacheprovider test)`
Expected: all pass (existing + 9 overlay + 1 table test). `test_eu_plug.py` skips without `POSE6D_EU_PLUG_OBJ`.

- [ ] **Step 7: Commit**

```bash
git add src/perception/pose6d_grasp_tables
git commit -m "feat(pose6d): rebuild the draft from generated rows, manual annotations and exclusions

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Generation writes `draft_auto/` and rebuilds the draft

**Files:**
- Modify: `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/job.py` (`run`)
- Test: `src/perception/pose6d_grasp_tables/test/test_job.py`

**Interfaces:**
- Consumes: Task 2 `AUTO_DIR`, `rebuild_draft`.
- Produces: `job.json` `counts` are the rebuilt draft counts (include `manual`, `excluded`).

- [ ] **Step 1: Write the failing test**

Append to `src/perception/pose6d_grasp_tables/test/test_job.py` and add `from pose6d_grasp_tables.overlay import write_annotations` to its imports:

```python
def test_job_keeps_manual_annotations_in_the_draft(tmp_path):
    directory = model(tmp_path, 40)
    write_annotations(directory, [{"id": "m-0000abcd", "p": [.02, 0, 0], "q": [-.02, 0, 0],
                                   "approach": [0, 0, -1], "created_at": "x"}], None)
    record = run(directory, config(tmp_path))
    assert record["state"] == "done" and "人工" in record["message"] and record["counts"]["manual"] == 18
    assert (directory / "draft_auto" / "grasps.npz").is_file()
    draft = read_table(directory / "draft")
    assert draft.grasps["stage"][draft.passing_order()[0]] == "manual"
    assert len(draft) == len(read_table(directory / "draft_auto")) + 18
```

- [ ] **Step 2: Run it to verify it fails**

Run: `(cd src/perception/pose6d_grasp_tables && PYTHONPATH=. python3 -m pytest -q -p no:cacheprovider test/test_job.py)`
Expected: the new test FAILS (`draft_auto` missing / no manual rows); the others pass.

- [ ] **Step 3: Implement**

In `job.py` add the import `from .overlay import AUTO_DIR, rebuild_draft`, then replace the end of `run` from `# Write the whole table beside draft/, then swap` to the final `return`:

```python
        # Write the generated table beside draft_auto/, then swap, so a failure never leaves a half-written table;
        # draft/ is then rebuilt from it plus the operator's annotations and exclusions.
        write_table(staging, grasps, meta)
        shutil.rmtree(model_dir / AUTO_DIR, ignore_errors=True)
        os.replace(staging, model_dir / AUTO_DIR)
        counts = rebuild_draft(model_dir, config_file)
    except Exception as error:  # the job must always end in a final state the page can show
        shutil.rmtree(staging, ignore_errors=True)
        return write_job(model_dir, state="failed", message=str(error) or type(error).__name__, finished_at=_now())
    message = f"{report['passing']} 个抓取通过，{report['rejected']} 个淘汰样例"
    if counts.get("manual"):
        message += f"，人工 {counts['manual']} 个"
    return write_job(model_dir, state="done", progress=1.0, finished_at=_now(), message=message,
                     counts=counts, caveats=report["caveats"])
```

Also update the module docstring line `Progress and the result go to <model_dir>/job.json; the table goes to <model_dir>/draft/.` to: `Progress and the result go to <model_dir>/job.json; the generated table goes to <model_dir>/draft_auto/ and draft/ is rebuilt from it plus the operator's edits (overlay.py).`

- [ ] **Step 4: Run the tests to verify they pass**

Run: `(cd src/perception/pose6d_grasp_tables && PYTHONPATH=. python3 -m pytest -q -p no:cacheprovider test)`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_grasp_tables
git commit -m "feat(pose6d): keep manual annotations when the grasp table is regenerated

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Detection screens manual grasps first

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/table_screening.py`
- Test: `src/perception/pose6d_perception/test/test_table_screening.py`

**Interfaces:**
- Consumes: `GraspTable.passing_order` (Task 2), table field `stage`.
- Produces: screening order = manual rows first, then 10° tilt bins, then score.

- [ ] **Step 1: Write the failing test**

Append to `src/perception/pose6d_perception/test/test_table_screening.py`:

```python
def test_manual_grasps_are_checked_before_better_automatic_ones(tmp_path):
    grasps, meta = hand_built_table([tilted(25), tilted(5)], widths=[.02] * 2, scores=[.5, .9],
                                    entry_depths=[.01] * 2)
    grasps["stage"] = np.array(["manual", "antipodal"], dtype="<U16")
    write_table(tmp_path / "t", grasps, meta)
    (best,), _, stats = screen(read_table(tmp_path / "t"), CountingIk())
    assert best["grasp_id"] == "t0" and stats["checked"][0]["grasp_id"] == "t0"
```

- [ ] **Step 2: Run it to verify it fails**

Run: `(cd src/perception/pose6d_perception && PYTHONPATH=".:../pose6d_grasp_tables" python3 -m pytest -q -p no:cacheprovider test/test_table_screening.py)`
Expected: the new test FAILS (`t1` is checked first because it is near vertical).

- [ ] **Step 3: Implement**

In `table_screening.py`:

1. In the docstring, replace `The survivors are ordered by tilt from vertical in 10 deg bins, then by table score;` with `The survivors are ordered operator (stage "manual") grasps first, then by tilt from vertical in 10 deg bins, then by table score;`.
2. In the `cheap.append({...})` dict add the key `"manual": str(grasps["stage"][index]) == "manual",`.
3. Replace the sort:

```python
    # passing_order() is manual first, then highest score; a stable sort keeps that order inside each group.
    cheap.sort(key=lambda item: (not item["manual"], int(item["down_angle"] // TILT_BIN_DEG)))
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `(cd src/perception/pose6d_perception && PYTHONPATH=".:../pose6d_grasp_tables" python3 -m pytest -q -p no:cacheprovider test/test_table_screening.py test/test_pipeline.py)`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): screen operator-annotated grasps before generated ones

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: ModelStore manual / exclusion operations

**Files:**
- Modify: `src/driver/realman_web_control/realman_web_control/pose6d_models.py`
- Test: `src/driver/realman_web_control/test/test_pose6d_models.py`

**Interfaces:**
- Consumes: Task 1 `REASON_TEXT, AnnotationError, annotate, prepare, vector3`; Task 2 `EXCLUDED_REASON, exclusion_record, excluded_mask, new_id, read_annotations, read_exclusions, rebuild_draft, write_annotations, write_exclusions`.
- Produces (all raise `ModelError(status, message)`):
  - `manual_preview(object_id, body) -> {"feasible", "reason", "reason_text", "primary": G, "neighbours": [G]}` with `G = {"T_O_G", "width_m", "pad_offset_m", "feasible", "reason", "reason_text", "angle_deg", "shift_m"}`
  - `manual_list(object_id) -> {"annotations": [...], "stale": bool}`
  - `manual_add(object_id, body) -> {"annotation": {...}, "annotations": [...], "stale": bool, "counts": {...}}`
  - `manual_delete(object_id, annotation_id) -> {"annotations", "stale", "counts"}`
  - `excluded_list(object_id) -> {"excluded": [...]}`
  - `exclude(object_id, body) -> {"added": [ids], "excluded": [...], "counts": {...}}` (`body = {"grasp_indices": [int, ...]}`, indices into `draft/`)
  - `restore(object_id, exclusion_id) -> {"excluded": [...], "counts": {...}}`
  - `summary()` gains `"manual": int | None`, `"excluded": int | None`
  - `table_preview(object_id, which, top, include_excluded=False)`; each grasp gains `"stage"`, `"excluded"`, `"source_id"`.

- [ ] **Step 1: Write the failing tests**

Append to `src/driver/realman_web_control/test/test_pose6d_models.py` (add `from pathlib import Path` to the imports):

```python
REPO_YAML = Path(__file__).resolve().parents[4] / "config/ros/pose6d_perception.yaml"
TOP = {"p": [.02, 0, 0], "q": [-.02, 0, 0], "approach": [0, 0, -1]}


def manual_store(tmp_path, script=DONE):
    raw = yaml.safe_load(REPO_YAML.read_text(encoding="utf-8"))
    raw["models"] = {}
    raw["vision"] = {"pose_ws_uri": "ws://127.0.0.1:9"}
    raw["grasp_tables"].update(n_samples=600, n_dense=4000, max_pairs=200, approach_steps=6)
    path = tmp_path / "pose6d_perception.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    root = tmp_path / "models"
    root.mkdir()
    s = ModelStore(root, path, job_command=stub(script))
    s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    return s


def auto_draft(s, poses):
    directory = s.root / "cube"
    grasps, meta = hand_built_table(poses, widths=[.04] * len(poses), scores=[.9] * len(poses),
                                    mesh_sha256=mesh_sha256(directory / "mesh.obj"))
    meta["mesh_scale_to_m"] = .001
    write_table(directory / "draft", grasps, meta)


def test_manual_preview_reports_the_grasp_and_neighbours_without_writing(tmp_path):
    s = manual_store(tmp_path)
    payload = s.manual_preview("cube", TOP)
    assert payload["feasible"] is True and payload["reason_text"] == ""
    assert abs(payload["primary"]["width_m"] - .04) < 1e-6 and len(payload["neighbours"]) == 8
    assert np.allclose(np.asarray(payload["primary"]["T_O_G"])[:3, 2], [0, 0, -1])
    assert not (s.root / "cube" / "manual.json").exists()


@pytest.mark.parametrize("body, text", [
    ({"p": [0, 0], "q": [-.02, 0, 0], "approach": [0, 0, -1]}, "p"),
    ("not an object", "JSON"),
    ({**TOP, "approach": [1, 0, 0]}, "平行"),
])
def test_manual_preview_rejects_bad_input(tmp_path, body, text):
    s = manual_store(tmp_path)
    with pytest.raises(ModelError) as error:
        s.manual_preview("cube", body)
    assert error.value.status == 400 and text in error.value.message


def test_saving_and_deleting_an_annotation_rebuilds_the_draft(tmp_path):
    s = manual_store(tmp_path)
    saved = s.manual_add("cube", TOP)
    annotation_id = saved["annotation"]["id"]
    assert annotation_id.startswith("m-") and saved["counts"]["manual"] == 18 and saved["stale"] is False
    preview = s.table_preview("cube", "draft", 5)
    assert preview["grasps"][0]["stage"] == "manual" and preview["grasps"][0]["source_id"] == annotation_id
    assert s.summary("cube")["manual"] == 1 and s.summary("cube")["draft"]["passing"] == 18
    deleted = s.manual_delete("cube", annotation_id)
    assert deleted["annotations"] == [] and deleted["counts"]["manual"] == 0
    assert s.summary("cube")["draft"] is None
    with pytest.raises(ModelError) as error:
        s.manual_delete("cube", annotation_id)
    assert error.value.status == 404


def test_an_infeasible_annotation_is_not_saved(tmp_path):
    s = manual_store(tmp_path)
    with pytest.raises(ModelError) as error:
        # beside the cube: the jaws close on empty space (clicks far *across* the cube would still find it)
        s.manual_add("cube", {"p": [.2, .2, 0], "q": [.1, .2, 0], "approach": [0, 0, -1]})
    assert error.value.status == 400 and "表面" in error.value.message
    assert s.manual_list("cube")["annotations"] == []


def test_excluding_and_restoring_grasps(tmp_path):
    s = manual_store(tmp_path)
    moved = np.eye(4)
    moved[2, 3] = .01
    auto_draft(s, [np.eye(4), moved])
    result = s.exclude("cube", {"grasp_indices": [0, 0]})
    assert len(result["added"]) == 1 and result["counts"]["excluded"] == 1
    preview = s.table_preview("cube", "draft", 10, include_excluded=True)
    assert [(g["index"], g["excluded"]) for g in preview["grasps"]] == [(1, False), (0, True)]
    assert len(s.table_preview("cube", "draft", 10)["grasps"]) == 1
    assert s.exclude("cube", {"grasp_indices": [0]})["added"] == []          # already excluded
    restored = s.restore("cube", result["added"][0])
    assert restored["excluded"] == [] and len(s.table_preview("cube", "draft", 10)["grasps"]) == 2
    assert s.summary("cube")["excluded"] == 0


@pytest.mark.parametrize("body", [{"grasp_indices": []}, {"grasp_indices": [99]}, {"grasp_indices": ["0"]}, None])
def test_exclude_validates_indices(tmp_path, body):
    s = manual_store(tmp_path)
    auto_draft(s, [np.eye(4)])
    with pytest.raises(ModelError) as error:
        s.exclude("cube", body)
    assert error.value.status == 400


def test_exclude_without_a_draft_is_404(tmp_path):
    s = manual_store(tmp_path)
    with pytest.raises(ModelError) as error:
        s.exclude("cube", {"grasp_indices": [0]})
    assert error.value.status == 404


def test_edits_wait_for_a_running_job(tmp_path):
    s = manual_store(tmp_path, script="import time; time.sleep(2)")
    s.start_job("cube")
    try:
        with pytest.raises(ModelError) as error:
            s.manual_add("cube", TOP)
        assert error.value.status == 409
    finally:
        s._process.terminate()
        s._process.wait(timeout=5)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `(cd src/driver/realman_web_control && PYTHONPATH=".:../../perception/pose6d_grasp_tables" python3 -m pytest -q -p no:cacheprovider test/test_pose6d_models.py)`
Expected: the new tests FAIL with `AttributeError: 'ModelStore' object has no attribute 'manual_preview'`.

- [ ] **Step 3: Implement**

In `pose6d_models.py`:

1. Imports (add):

```python
from pose6d_grasp_tables.generator import GeneratorParams
from pose6d_grasp_tables.gripper_model import GripperModel
from pose6d_grasp_tables.manual import REASON_TEXT, AnnotationError, annotate, prepare, vector3
from pose6d_grasp_tables.overlay import (EXCLUDED_REASON, exclusion_record, excluded_mask, new_id,
                                         read_annotations, read_exclusions, rebuild_draft, write_annotations,
                                         write_exclusions)
```

2. Constants: add `MAX_EXCLUDE = 500`; change `UPLOAD_ENTRIES` to also contain `"draft_auto"` (keep `manual.json` / `excluded.json`: a replaced mesh keeps its annotations, which the page then flags as stale):

```python
UPLOAD_ENTRIES = ("mesh.obj", "model.json", "job.json", "job.log", "draft", "draft_auto", "tables", "enabled")
```

3. Update the module docstring's first line to: `"""Object models for pose6d grasp tables: list, upload, generate (child process), preview, annotate, exclude, enable.`

4. In `ModelStore.__init__` add `self._manual_cache: tuple | None = None`.

5. In `summary()`, before the `return`, read the edit counts and add them to the returned dict:

```python
        try:
            manual = len(read_annotations(directory)["annotations"])
        except (OSError, ValueError):
            manual = None
        try:
            excluded = len(read_exclusions(directory))
        except (OSError, ValueError):
            excluded = None
```

and add `"manual": manual, "excluded": excluded` to the returned dict.

6. Replace `table_preview` with:

```python
    def table_preview(self, object_id, which: str, top: int, include_excluded: bool = False) -> dict:
        object_id = self._check_id(object_id)
        if which not in ("draft", "enabled"):
            raise ModelError(400, "which 只能是 draft 或 enabled")
        record = self._record(object_id)
        if record is None:
            raise ModelError(404, f"没有物体 {object_id}")
        try:
            table = read_table(self._model_dir(object_id) / which)
        except FileNotFoundError as error:
            raise ModelError(404, "没有这张抓取表") from error
        except (OSError, ValueError) as error:
            raise ModelError(400, f"抓取表不可用：{error}") from error
        grasps = table.grasps
        order = table.passing_order()[:max(1, min(500, int(top)))]
        excluded = grasps["reject_reason"] == EXCLUDED_REASON
        if include_excluded:
            order = np.concatenate([order, np.flatnonzero(excluded)])
        source = grasps.get("source_id")
        # Use the scale the table was actually generated with; fall back to the record as a last resort.
        scale = table.meta.get("mesh_scale_to_m") or record["mesh_scale_to_m"]
        return {"which": which, "meta": table.meta, "mesh_scale_to_m": float(scale),
                "rejected_by": (table.meta.get("counts") or {}).get("rejected_by", {}),
                "grasps": [{"index": int(i), "T_O_G": grasps["T_O_G"][i].tolist(),
                            "width_m": float(grasps["contact_width_m"][i]), "score": float(grasps["score"][i]),
                            "entry_depth_m": float(grasps["entry_depth_m"][i]),
                            "pad_offset_m": float(grasps["pad_offset_m"][i]), "stage": str(grasps["stage"][i]),
                            "excluded": bool(excluded[i]),
                            "source_id": str(source[i]) if source is not None else ""} for i in order]}
```

7. Add the manual / exclusion section after `table_preview`:

```python
    # -- operator edits ----------------------------------------------------------------------------------
    def _scale(self, object_id: str, record: dict) -> float:
        spec = self._configured().get(object_id)
        return float(spec.get("mesh_scale_to_m", 1.0)) if spec else float(record["mesh_scale_to_m"])

    def _manual_context(self, object_id: str):
        record = self._record(object_id)
        if record is None:
            raise ModelError(404, f"没有物体 {object_id}")
        path = self.mesh_path(object_id)
        scale = self._scale(object_id, record)
        raw = self._raw()
        key = (str(path), path.stat().st_mtime_ns, scale, repr(raw.get("gripper")), repr(raw.get("grasp_tables")))
        cached = self._manual_cache
        if cached is not None and cached[0] == key:
            return cached[1]
        try:
            gripper = GripperModel.from_config(raw.get("gripper"))
            params = GeneratorParams.from_config(raw.get("grasp_tables"))
        except ValueError as error:
            raise ModelError(503, f"pose6d_perception.yaml 配置无效：{error}") from error
        try:
            mesh = load_obj(path)
            context = prepare(mesh.vertices * scale, mesh.faces, gripper, params)
        except ValueError as error:
            raise ModelError(400, f"网格不可用：{error}") from error
        self._manual_cache = (key, context)
        return context

    @staticmethod
    def _grasp_json(grasp) -> dict:
        return {"T_O_G": grasp.T_O_G.tolist(), "width_m": grasp.width_m, "pad_offset_m": grasp.pad_offset_m,
                "feasible": grasp.feasible, "reason": grasp.reason,
                "reason_text": REASON_TEXT.get(grasp.reason, grasp.reason),
                "angle_deg": grasp.angle_deg, "shift_m": grasp.shift_m}

    def _annotate(self, object_id: str, body):
        if not isinstance(body, dict):
            raise ModelError(400, "请求体必须是 JSON 对象")
        try:
            p, q, approach = vector3(body.get("p"), "p"), vector3(body.get("q"), "q"), vector3(body.get("approach"), "approach")
            primary, neighbours = annotate(self._manual_context(object_id), p, q, approach)
        except AnnotationError as error:
            raise ModelError(400, str(error)) from error
        return (p, q, approach), primary, neighbours

    @staticmethod
    def _edits(directory: Path, read):
        try:
            return read(directory)
        except (OSError, ValueError) as error:
            raise ModelError(400, f"人工编辑文件不可用：{error}") from error

    def _check_idle(self, object_id: str) -> None:
        """Call with self._lock held."""
        if self._process is not None and self._process.poll() is None and self._process_id == object_id:
            raise ModelError(409, "抓取表生成中，完成后再修改")

    def _rebuild(self, object_id: str, directory: Path) -> dict:
        """Call with self._lock held."""
        if self.config_file is None:
            raise ModelError(503, "pose6d 配置文件未设置")
        try:
            self._ensure_model_json(object_id, directory)
            return rebuild_draft(directory, self.config_file)
        except (OSError, ValueError) as error:
            raise ModelError(400, f"重建草稿失败：{error}") from error

    def manual_preview(self, object_id, body) -> dict:
        object_id = self._check_id(object_id)
        _, primary, neighbours = self._annotate(object_id, body)
        return {"feasible": primary.feasible, "reason": primary.reason,
                "reason_text": REASON_TEXT.get(primary.reason, primary.reason),
                "primary": self._grasp_json(primary), "neighbours": [self._grasp_json(g) for g in neighbours]}

    def manual_list(self, object_id) -> dict:
        object_id = self._check_id(object_id)
        state = self._edits(self._model_dir(object_id), read_annotations)
        current = mesh_sha256(self.mesh_path(object_id))
        return {"annotations": state["annotations"],
                "stale": bool(state["annotations"]) and state["mesh_sha256"] not in (None, current)}

    def manual_add(self, object_id, body) -> dict:
        object_id = self._check_id(object_id)
        directory = self._model_dir(object_id)
        (p, q, approach), primary, neighbours = self._annotate(object_id, body)
        if not primary.feasible:
            raise ModelError(400, f"该抓取不可行：{REASON_TEXT.get(primary.reason, primary.reason)}")
        current = mesh_sha256(self.mesh_path(object_id))
        with self._lock:
            self._check_idle(object_id)
            state = self._edits(directory, read_annotations)
            annotation = {"id": new_id("m"), "p": p.tolist(), "q": q.tolist(), "approach": approach.tolist(),
                          "created_at": _now(), "rows": 2 * (1 + len(neighbours))}
            sha = state["mesh_sha256"] if state["annotations"] and state["mesh_sha256"] else current
            write_annotations(directory, state["annotations"] + [annotation], sha)
            try:
                counts = self._rebuild(object_id, directory)
            except ModelError:
                write_annotations(directory, state["annotations"], state["mesh_sha256"])
                raise
        return {"annotation": annotation, **self.manual_list(object_id), "counts": counts}

    def manual_delete(self, object_id, annotation_id) -> dict:
        object_id = self._check_id(object_id)
        directory = self._model_dir(object_id)
        with self._lock:
            self._check_idle(object_id)
            state = self._edits(directory, read_annotations)
            kept = [a for a in state["annotations"] if a["id"] != annotation_id]
            if len(kept) == len(state["annotations"]):
                raise ModelError(404, f"没有标注 {annotation_id}")
            write_annotations(directory, kept, state["mesh_sha256"])
            try:
                counts = self._rebuild(object_id, directory)
            except ModelError:
                write_annotations(directory, state["annotations"], state["mesh_sha256"])
                raise
        return {**self.manual_list(object_id), "counts": counts}

    def excluded_list(self, object_id) -> dict:
        object_id = self._check_id(object_id)
        return {"excluded": self._edits(self._model_dir(object_id), read_exclusions)}

    def exclude(self, object_id, body) -> dict:
        object_id = self._check_id(object_id)
        directory = self._model_dir(object_id)
        indices = body.get("grasp_indices") if isinstance(body, dict) else None
        if (not isinstance(indices, list) or not 1 <= len(indices) <= MAX_EXCLUDE
                or any(type(i) is not int for i in indices)):
            raise ModelError(400, f"grasp_indices 必须是 1–{MAX_EXCLUDE} 个整数")
        with self._lock:
            self._check_idle(object_id)
            try:
                table = read_table(directory / "draft")
            except FileNotFoundError as error:
                raise ModelError(404, "还没有草稿") from error
            except (OSError, ValueError) as error:
                raise ModelError(400, f"草稿不可用：{error}") from error
            if any(not 0 <= i < len(table) for i in indices):
                raise ModelError(400, "grasp_indices 超出草稿范围")
            existing = self._edits(directory, read_exclusions)
            added = []
            for i in dict.fromkeys(indices):
                T = table.grasps["T_O_G"][i]
                if excluded_mask(T[None], existing + added).any():
                    continue
                added.append({"id": new_id("x"), **exclusion_record(T), "stage": str(table.grasps["stage"][i]),
                              "created_at": _now()})
            write_exclusions(directory, existing + added)
            try:
                counts = self._rebuild(object_id, directory)
            except ModelError:
                write_exclusions(directory, existing)
                raise
        return {"added": [item["id"] for item in added], "excluded": existing + added, "counts": counts}

    def restore(self, object_id, exclusion_id) -> dict:
        object_id = self._check_id(object_id)
        directory = self._model_dir(object_id)
        with self._lock:
            self._check_idle(object_id)
            existing = self._edits(directory, read_exclusions)
            kept = [item for item in existing if item["id"] != exclusion_id]
            if len(kept) == len(existing):
                raise ModelError(404, f"没有删除记录 {exclusion_id}")
            write_exclusions(directory, kept)
            try:
                counts = self._rebuild(object_id, directory)
            except ModelError:
                write_exclusions(directory, existing)
                raise
        return {"excluded": kept, "counts": counts}
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `(cd src/driver/realman_web_control && PYTHONPATH=".:../../perception/pose6d_grasp_tables" python3 -m pytest -q -p no:cacheprovider test/test_pose6d_models.py)`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/driver/realman_web_control/realman_web_control/pose6d_models.py src/driver/realman_web_control/test/test_pose6d_models.py
git commit -m "feat(web-control): preview, save and delete manual grasps and exclusions in the model store

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: HTTP routes

**Files:**
- Modify: `src/driver/realman_web_control/realman_web_control/web_server.py` (route table near line 355; handlers after `_pose6d_model_enable`; `_pose6d_model_table`)
- Test: `src/driver/realman_web_control/test/test_web_server.py`

**Interfaces:**
- Consumes: Task 5 store methods.
- Produces: `GET/POST /api/pose6d/models/{object_id}/manual`, `POST .../manual/preview`, `DELETE .../manual/{item_id}`, `GET/POST .../excluded`, `DELETE .../excluded/{item_id}`; `GET .../table?include_excluded=1`. Handlers `_pose6d_manual_list`, `_pose6d_manual_preview`, `_pose6d_manual_add`, `_pose6d_manual_delete`, `_pose6d_excluded_list`, `_pose6d_exclude`, `_pose6d_restore`.

- [ ] **Step 1: Write the failing tests**

Append to `src/driver/realman_web_control/test/test_web_server.py`:

```python
class FakeJsonRequest:
    scheme = "http"
    host = "127.0.0.1:8765"

    def __init__(self, body, object_id="cube", item_id="", origin=None):
        self._body = body
        self.query = {}
        self.headers = {"Origin": origin} if origin else {}
        self.match_info = {"object_id": object_id, "item_id": item_id}

    async def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def test_pose6d_manual_and_exclusion_routes(tmp_path):
    server, _ = _pose6d_server_with_models(tmp_path)
    top = {"p": [.02, 0, 0], "q": [-.02, 0, 0], "approach": [0, 0, -1]}
    preview = json.loads(asyncio.run(server._pose6d_manual_preview(FakeJsonRequest(top))).body)
    assert preview["feasible"] is True and len(preview["neighbours"]) == 8
    response = asyncio.run(server._pose6d_manual_preview(FakeJsonRequest(ValueError("not json"))))
    assert response.status == 400 and "JSON" in json.loads(response.body)["error"]
    saved = json.loads(asyncio.run(server._pose6d_manual_add(FakeJsonRequest(top))).body)
    annotation_id = saved["annotation"]["id"]
    listing = json.loads(asyncio.run(server._pose6d_manual_list(FakeJsonRequest(None))).body)
    assert [a["id"] for a in listing["annotations"]] == [annotation_id]
    excluded = json.loads(asyncio.run(server._pose6d_exclude(FakeJsonRequest({"grasp_indices": [0]}))).body)
    assert len(excluded["added"]) == 1
    listed = json.loads(asyncio.run(server._pose6d_excluded_list(FakeJsonRequest(None))).body)
    assert [x["id"] for x in listed["excluded"]] == excluded["added"]
    req = type("R", (), {"match_info": {"object_id": "cube"},
                         "query": {"which": "draft", "top": "50", "include_excluded": "1"}})()
    table = json.loads(asyncio.run(server._pose6d_model_table(req)).body)
    assert table["grasps"][0]["stage"] == "manual" and any(g["excluded"] for g in table["grasps"])
    restored = json.loads(asyncio.run(server._pose6d_restore(
        FakeJsonRequest(None, item_id=excluded["added"][0]))).body)
    assert restored["excluded"] == []
    assert asyncio.run(server._pose6d_manual_delete(FakeJsonRequest(None, item_id=annotation_id))).status == 200
    assert asyncio.run(server._pose6d_manual_delete(FakeJsonRequest(None, item_id="m-00000000"))).status == 404


def test_pose6d_edit_routes_reject_bad_origin(tmp_path):
    from aiohttp import web

    server, _ = _pose6d_server_with_models(tmp_path)
    evil = "http://evil.example.com"
    for handler, body in ((server._pose6d_manual_preview, {}), (server._pose6d_manual_add, {}),
                          (server._pose6d_manual_delete, None), (server._pose6d_exclude, {}),
                          (server._pose6d_restore, None)):
        with pytest.raises(web.HTTPForbidden):
            asyncio.run(handler(FakeJsonRequest(body, item_id="m-00000000", origin=evil)))
```

(`pytest` and `json` are already imported in this file; add `import pytest` if missing.)

- [ ] **Step 2: Run them to verify they fail**

Run: `(cd src/driver/realman_web_control && PYTHONPATH=".:../../perception/pose6d_grasp_tables" python3 -m pytest -q -p no:cacheprovider test/test_web_server.py -k "pose6d")`
Expected: the two new tests FAIL with `AttributeError: ... has no attribute '_pose6d_manual_preview'`.

- [ ] **Step 3: Implement**

1. Register routes right after `app.router.add_post("/api/pose6d/models/{object_id}/enable", self._pose6d_model_enable)`:

```python
        app.router.add_get("/api/pose6d/models/{object_id}/manual", self._pose6d_manual_list)
        app.router.add_post("/api/pose6d/models/{object_id}/manual", self._pose6d_manual_add)
        app.router.add_post("/api/pose6d/models/{object_id}/manual/preview", self._pose6d_manual_preview)
        app.router.add_delete("/api/pose6d/models/{object_id}/manual/{item_id}", self._pose6d_manual_delete)
        app.router.add_get("/api/pose6d/models/{object_id}/excluded", self._pose6d_excluded_list)
        app.router.add_post("/api/pose6d/models/{object_id}/excluded", self._pose6d_exclude)
        app.router.add_delete("/api/pose6d/models/{object_id}/excluded/{item_id}", self._pose6d_restore)
```

2. In `_pose6d_model_table`, pass the flag:

```python
        include_excluded = request.query.get("include_excluded") == "1"
        return await self._pose6d_models_json(
            lambda store: store.table_preview(object_id, which, top, include_excluded))
```

3. Add handlers after `_pose6d_model_enable`:

```python
    @staticmethod
    async def _pose6d_json_body(request: Any) -> Any:
        """The request's JSON object, or None (the store answers 400 for a missing or non-object body)."""
        try:
            body = await request.json()
        except Exception:
            return None
        return body if isinstance(body, dict) else None

    async def _pose6d_manual_list(self, request: Any) -> Any:
        object_id = request.match_info["object_id"]
        return await self._pose6d_models_json(lambda store: store.manual_list(object_id))

    async def _pose6d_manual_preview(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id = request.match_info["object_id"]
        body = await self._pose6d_json_body(request)
        return await self._pose6d_models_json(lambda store: store.manual_preview(object_id, body))

    async def _pose6d_manual_add(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id = request.match_info["object_id"]
        body = await self._pose6d_json_body(request)
        return await self._pose6d_models_json(lambda store: store.manual_add(object_id, body))

    async def _pose6d_manual_delete(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id, item_id = request.match_info["object_id"], request.match_info["item_id"]
        return await self._pose6d_models_json(lambda store: store.manual_delete(object_id, item_id))

    async def _pose6d_excluded_list(self, request: Any) -> Any:
        object_id = request.match_info["object_id"]
        return await self._pose6d_models_json(lambda store: store.excluded_list(object_id))

    async def _pose6d_exclude(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id = request.match_info["object_id"]
        body = await self._pose6d_json_body(request)
        return await self._pose6d_models_json(lambda store: store.exclude(object_id, body))

    async def _pose6d_restore(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id, item_id = request.match_info["object_id"], request.match_info["item_id"]
        return await self._pose6d_models_json(lambda store: store.restore(object_id, item_id))
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `(cd src/driver/realman_web_control && PYTHONPATH=".:../../perception/pose6d_grasp_tables" python3 -m pytest -q -p no:cacheprovider test/test_web_server.py test/test_pose6d_models.py)`
Expected: all pass (tests needing rclpy behave as on the base branch).

- [ ] **Step 5: Commit**

```bash
git add src/driver/realman_web_control/realman_web_control/web_server.py src/driver/realman_web_control/test/test_web_server.py
git commit -m "feat(web-control): HTTP routes for manual grasps and grasp exclusions

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Object models subpage

**Files:**
- Create: `src/driver/realman_web_control/web/pose6d-models.html`
- Create: `src/driver/realman_web_control/web/src/pose6d_models_page.ts`
- Create: `src/driver/realman_web_control/web/src/pose6d_models.css`
- Modify: `src/driver/realman_web_control/web/src/pose6d.ts` (imports, topbar, remove panel + mount)
- Modify: `src/driver/realman_web_control/web/src/pose6d.css` (remove models rules)
- Modify: `config/web-control/vite.config.mjs` (rollup input)
- Test: `website/tests/web-control/pose6d-models.spec.ts`

**Interfaces:**
- Consumes: `MODELS_PANEL_HTML`, `mountModelsPanel(log)` from `pose6d_models.ts` (unchanged in this task).
- Produces: page `/pose6d-models.html` with `#models-panel` and `#log`; `/pose6d.html` topbar link `a[href="/pose6d-models.html"]`.

- [ ] **Step 1: Point the Playwright tests at the new page and add a link test**

In `website/tests/web-control/pose6d-models.spec.ts` replace every `await page.goto("pose6d.html");` with `await page.goto("pose6d-models.html");` and append:

```ts
test("pose6d.html links to the object models page instead of embedding it", async ({ page }) => {
  await page.route((url) => url.pathname === "/api/pose6d/models", (route) =>
    route.fulfill({ json: { root: "/models", pose_server_models: null, models: [] } }));
  await page.goto("pose6d.html");
  await expect(page.locator("#models-panel")).toHaveCount(0);
  const link = page.locator('.topbar a[href="/pose6d-models.html"]');
  await expect(link).toHaveText("物体模型与抓取表");
  await link.click();
  await expect(page).toHaveURL(/pose6d-models\.html$/);
  await expect(page.locator("#models-panel")).toBeVisible();
  await expect(page.locator('.topbar a[href="/pose6d.html"]')).toBeVisible();
});
```

- [ ] **Step 2: Run them to verify they fail**

Run: `(cd website && PLAYWRIGHT_CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" npm run test:web-control -- pose6d-models.spec.ts)`
Expected: FAIL — `pose6d-models.html` is a 404 on the Vite dev server, and the link is missing.

- [ ] **Step 3: Create the page**

`src/driver/realman_web_control/web/pose6d-models.html`:

```html
<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <meta name="theme-color" content="#eef1f6" />
    <link rel="icon" type="image/svg+xml" href="/favicon.svg" />
    <title>RealMan Object Models &amp; Grasp Tables</title>
  </head>
  <body>
    <main id="app"></main>
    <script type="module" src="/src/pose6d_models_page.ts"></script>
  </body>
</html>
```

`src/driver/realman_web_control/web/src/pose6d_models_page.ts`:

```ts
// /pose6d-models.html: object meshes and their grasp tables (upload, generate, preview, annotate, delete, enable).
import "./theme.css";
import "./calibration.css";
import "./pose6d_models.css";
import { ARM_ICON_SVG } from "./arm_icon";
import { MODELS_PANEL_HTML, mountModelsPanel } from "./pose6d_models";

const app = document.querySelector<HTMLDivElement>("#app")!;
app.innerHTML = `
  <header class="topbar">
    <div class="brand"><span class="brand-mark">${ARM_ICON_SVG}</span><div><span class="eyebrow">REALMAN / POSE6D</span><h1>物体模型与抓取表</h1><p>上传网格 · 生成抓取表 · 人工标注与删除 · 启用</p></div></div>
    <div class="top-actions"><a href="/pose6d.html" class="button ghost">返回 6DoF 识别</a><a href="/" class="button ghost">返回控制界面</a></div>
  </header>
  <main class="models-page">
    ${MODELS_PANEL_HTML}
    <section class="panel log-panel"><div class="panel-title"><div><span class="eyebrow">EVENTS</span><h2>操作记录</h2></div></div><pre id="log"></pre></section>
  </main>
`;

const logElement = document.querySelector<HTMLPreElement>("#log")!;

function writeLog(message: string) {
  const line = `${new Date().toLocaleTimeString()}  ${message}\n`;
  logElement.textContent = (line + (logElement.textContent ?? "")).slice(0, 20000);
}

mountModelsPanel(writeLog);
```

`src/driver/realman_web_control/web/src/pose6d_models.css` (the models rules move here from `pose6d.css`; the canvas is taller on its own page):

```css
/* /pose6d-models.html; shared topbar/panel/status styles come from calibration.css. */
.models-page { display: grid; gap: 16px; max-width: 1440px; margin: 0 auto; padding: 20px clamp(16px, 3vw, 42px) 36px; }
.models-page > .panel { margin: 0; }
.status.warn { color: var(--warn); background: var(--warn-bg); }
#models { width: 100%; border-collapse: collapse; font-size: 11.5px; }
#models th { padding: 6px 8px; border-bottom: 1px solid var(--line-strong); color: var(--text-3); font-size: 10.5px; font-weight: 600; text-align: left; white-space: nowrap; }
#models td { padding: 7px 8px; border-bottom: 1px solid var(--line); color: var(--text-2); vertical-align: top; }
.model-upload { display: flex; flex-wrap: wrap; align-items: end; gap: 10px; margin: 10px 0; font-size: 12px; }
.model-upload label { display: grid; gap: 4px; flex-shrink: 0; }
.model-upload label.check { display: flex; align-items: center; gap: 6px; }
/* OBJ label text must not be clipped; each upload label is atomic and should not shrink */
.model-upload label > :first-child { white-space: nowrap; }
/* Buttons must not stretch to 100% (calibration.css sets width:100% on .button.primary/secondary) */
.models-panel .button.primary, .models-panel .button.secondary { width: auto; }
#models td.actions { display: flex; flex-wrap: wrap; gap: 6px; }
#models small { color: var(--text-3); }
.model-preview { margin-top: 12px; }
.preview-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; font-size: 12px; }
/* Keep the "显示前 N 个" slider row on a single line */
.preview-head label { display: flex; align-items: center; gap: 4px; white-space: nowrap; flex-wrap: nowrap; }
#preview-top { display: inline-block; width: auto; min-width: 80px; }
#preview-canvas { display: block; width: 100%; height: 480px; margin-top: 8px; border: 1px solid var(--line); border-radius: 10px; background: var(--card-sub); touch-action: none; }
.log-panel pre#log { max-height: 220px; margin: 0; overflow: auto; font-size: 11px; white-space: pre-wrap; }
```

- [ ] **Step 4: Remove the panel from `/pose6d.html` and link to the new page**

In `src/driver/realman_web_control/web/src/pose6d.ts`:
- delete the line `import { MODELS_PANEL_HTML, mountModelsPanel } from "./pose6d_models";`
- delete the line `    ${MODELS_PANEL_HTML}` from the `app.innerHTML` template
- delete the final line `mountModelsPanel(writeLog);`
- replace the topbar actions line with:

```ts
    <div class="top-actions"><a href="/pose6d-models.html" class="button ghost">物体模型与抓取表</a><a href="/" class="button ghost">返回控制界面</a><span id="connection" class="status offline">OFFLINE</span></div>
```

In `src/driver/realman_web_control/web/src/pose6d.css` delete the rules from `.models-panel { grid-column: 1 / -1; }` through `#preview-canvas { ... }` (the block now in `pose6d_models.css`) but keep `.status.warn { ... }`; in the `@media (max-width: 960px)` block change `.history-panel { order: 7; } .models-panel { order: 8; } .log-panel { order: 9; }` to `.history-panel { order: 7; } .log-panel { order: 8; }`.

In `config/web-control/vite.config.mjs` add the entry to `rollupOptions.input`:

```js
        pose6d_models: resolve(webDirectory, "pose6d-models.html"),
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `(cd website && PLAYWRIGHT_CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" npm run test:web-control -- pose6d-models.spec.ts pose6d.spec.ts)`
Expected: all pass on both projects (desktop, mobile). (`pose6d.spec.ts` may not exist; drop it from the command if so.)

- [ ] **Step 6: Commit**

```bash
git add src/driver/realman_web_control/web config/web-control/vite.config.mjs website/tests/web-control/pose6d-models.spec.ts
git commit -m "feat(web-control): move object models and grasp tables to /pose6d-models.html

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 8: Preview scene, click-to-annotate and grasp deletion UI

**Files:**
- Create: `src/driver/realman_web_control/web/src/pose6d_models_viewer.ts`
- Modify (rewrite): `src/driver/realman_web_control/web/src/pose6d_models.ts`
- Modify: `src/driver/realman_web_control/web/src/pose6d_models.css` (append)
- Test: `website/tests/web-control/pose6d-models.spec.ts`

**Interfaces:**
- Consumes: Task 6 routes; table preview fields `stage`, `excluded`, `source_id`; summary fields `manual`, `excluded`.
- Produces: `PreviewScene` (`setMesh(text, scale)`, `setGrasps(ViewGrasp[])`, `setOverlay(ViewGrasp[])`, `setMarkers(Vec3[])`, `pickSurface(x, y)`, `pickGrasp(x, y)`, `viewDirection()`, `resize()`, `render()`, `webgl`), `approachFrom(p, q, view, degrees)`, `gripperSegments(width)`. DOM ids: `#annotate-start`, `#annotate-bar`, `#annotate-step`, `#annotate-angle`, `#annotate-view`, `#annotate-reset`, `#annotate-save`, `#annotate-exit`, `#annotate-result`, `#edit-bar`, `#selection-info`, `#exclude-selected`, `#annotation-delete`, `#exclude-undo`, `#show-excluded`, `#edit-lists`, `#edit-summary`, `#annotation-list`, `#excluded-list`.

- [ ] **Step 1: Write the failing Playwright tests**

Append to `website/tests/web-control/pose6d-models.spec.ts`:

```ts
const MANUAL_ROW = { index: 0, T_O_G: IDENTITY, width_m: 0.04, score: 1, entry_depth_m: 0, pad_offset_m: 0, stage: "manual", excluded: false, source_id: "m-0000abcd" };
const AUTO_ROW = { index: 0, T_O_G: IDENTITY, width_m: 0.04, score: 0.9, entry_depth_m: 0, pad_offset_m: 0, stage: "antipodal", excluded: false, source_id: "" };

async function cubeWithDraft(page: any, tableRows: () => any[], edits: { annotations: () => any[]; excluded: () => any[] }) {
  await page.route((url: URL) => url.pathname === "/api/pose6d/models", (route: any) => route.fulfill({ json: {
    root: "/models", pose_server_models: ["cube"], models: [summary({ mesh_scale_to_m: 1, draft: { passing: 1, rejected: 0, stale: false }, manual: edits.annotations().length, excluded: edits.excluded().length })] } }));
  await page.route("**/api/pose6d/models/cube/mesh.obj", (route: any) => route.fulfill({ body: CUBE_OBJ, contentType: "text/plain" }));
  await page.route("**/api/pose6d/models/cube/table?**", (route: any) => route.fulfill({ json: {
    which: "draft", mesh_scale_to_m: 1, rejected_by: {}, meta: {}, grasps: tableRows() } }));
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/manual" , async (route: any) => route.request().method() === "GET"
    ? route.fulfill({ json: { annotations: edits.annotations(), stale: false } }) : route.fallback());
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/excluded", async (route: any) => route.request().method() === "GET"
    ? route.fulfill({ json: { excluded: edits.excluded() } }) : route.fallback());
}

async function clickCanvas(page: any, dx = 0, dy = 0) {
  const box = (await page.locator("#preview-canvas").boundingBox())!;
  await page.mouse.click(box.x + box.width / 2 + dx, box.y + box.height / 2 + dy);
}

test("clicking two surface points previews a manual grasp and saves it", async ({ page }) => {
  const annotations: any[] = [];
  let previewBody: any;
  let saved = false;
  await cubeWithDraft(page, () => saved ? [MANUAL_ROW, { ...AUTO_ROW, index: 1 }] : [AUTO_ROW], { annotations: () => annotations, excluded: () => [] });
  await page.route("**/api/pose6d/models/cube/manual/preview", (route) => {
    previewBody = route.request().postDataJSON();
    return route.fulfill({ json: { feasible: true, reason: "", reason_text: "",
      primary: { T_O_G: IDENTITY, width_m: 0.04, pad_offset_m: 0, feasible: true, reason: "", reason_text: "" }, neighbours: [] } });
  });
  await page.route((url) => url.pathname === "/api/pose6d/models/cube/manual", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    saved = true;
    annotations.push({ id: "m-0000abcd", created_at: "2026-12-09T00:00:00+00:00", rows: 2 });
    return route.fulfill({ json: { annotation: annotations[0], annotations, stale: false, counts: { manual: 2 } } });
  });

  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "人工标注" }).click();
  await expect(page.locator("#annotate-bar")).toBeVisible();
  await expect(page.locator("#annotate-step")).toContainText("第一个");
  await clickCanvas(page);
  await expect(page.locator("#annotate-step")).toContainText("第二个");
  await clickCanvas(page, 20, 12);
  await expect(page.locator("#annotate-result")).toContainText("可行");
  const { p, q, approach } = previewBody;
  const axis = p.map((v: number, i: number) => v - q[i]);
  const dot = axis.reduce((sum: number, v: number, i: number) => sum + v * approach[i], 0);
  expect(Math.abs(dot)).toBeLessThan(1e-6);
  expect(Math.hypot(...approach)).toBeCloseTo(1, 6);

  await page.locator("#annotate-angle").fill("30");
  await expect.poll(() => previewBody.approach).not.toEqual(approach);

  await page.locator("#annotate-save").click();
  await expect.poll(() => saved).toBe(true);
  await expect(page.locator("#edit-summary")).toContainText("人工标注 1");
  await expect(page.locator("#annotate-step")).toContainText("第一个");
});

test("selecting a grasp deletes it, undo restores it, and a manual row offers deleting its annotation", async ({ page }) => {
  const excluded: any[] = [];
  const deletes: string[] = [];
  let excludeBody: any;
  await cubeWithDraft(page, () => excluded.length ? [{ ...MANUAL_ROW, excluded: true }] : [MANUAL_ROW], { annotations: () => [{ id: "m-0000abcd" }], excluded: () => excluded });
  await page.route((url) => url.pathname === "/api/pose6d/models/cube/excluded", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    excludeBody = route.request().postDataJSON();
    excluded.push({ id: "x-0000abcd", stage: "manual" });
    return route.fulfill({ json: { added: ["x-0000abcd"], excluded, counts: {} } });
  });
  await page.route("**/api/pose6d/models/cube/excluded/x-0000abcd", (route) => {
    deletes.push(route.request().method());
    excluded.length = 0;
    return route.fulfill({ json: { excluded: [], counts: {} } });
  });

  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "预览草稿" }).click();
  await expect(page.locator("#model-preview")).toBeVisible();
  await clickCanvas(page);
  await expect(page.locator("#selection-info")).toContainText("#0");
  await expect(page.locator("#selection-info")).toContainText("人工");
  await expect(page.locator("#annotation-delete")).toBeVisible();
  await page.locator("#exclude-selected").click();
  await expect.poll(() => excludeBody).toEqual({ grasp_indices: [0] });
  await expect(page.locator("#edit-summary")).toContainText("已删除 1");
  await page.locator("#exclude-undo").click();
  await expect.poll(() => deletes).toEqual(["DELETE"]);
  await expect(page.locator("#edit-summary")).toContainText("已删除 0");
});

test("the enabled table preview has no editing controls", async ({ page }) => {
  await cubeWithDraft(page, () => [AUTO_ROW], { annotations: () => [], excluded: () => [] });
  await page.route((url) => url.pathname === "/api/pose6d/models", (route) => route.fulfill({ json: {
    root: "/models", pose_server_models: null, models: [summary({ mesh_scale_to_m: 1, enabled: { passing: 1, rejected: 0, stale: false } })] } }));
  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "预览启用" }).click();
  await expect(page.locator("#model-preview")).toBeVisible();
  await expect(page.locator("#edit-bar")).toBeHidden();
  await expect(page.locator("#edit-lists")).toBeHidden();
});
```

- [ ] **Step 2: Run them to verify they fail**

Run: `(cd website && PLAYWRIGHT_CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" npm run test:web-control -- pose6d-models.spec.ts)`
Expected: the three new tests FAIL (no "人工标注" button, no `#edit-bar`).

- [ ] **Step 3: Create the preview scene**

`src/driver/realman_web_control/web/src/pose6d_models_viewer.ts`:

```ts
// Three.js scene for the /pose6d-models.html preview: the object mesh, grasp wireframes, clicking on the mesh
// surface and on grasps. Picking works without WebGL (only drawing is skipped then), which the tests rely on.
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { OBJLoader } from "three/examples/jsm/loaders/OBJLoader.js";

export type Vec3 = [number, number, number];
export type Mat4 = number[][];
export type ViewGrasp = { key: number; T_O_G: Mat4; width_m: number; pad_offset_m?: number; color: string; opacity?: number };

const PAD_WIDTH = 0.023, PAD_LENGTH = 0.06, FINGER = 0.012, PALM_FACE = 0.123, CLEARANCE = 0.005;

/** Line segments of the AG2F90-C in its grasp frame G (+y closing toward contact 0, +z approach).
 *  Draws the pre-grasp open jaw: pad faces at ±(width/2 + CLEARANCE), finger outer edges at ±(width/2 + CLEARANCE + FINGER). */
export function gripperSegments(width: number): number[][] {
  const segments: number[][] = [];
  const box = (lo: number[], hi: number[]) => {
    const c = [0, 1].flatMap((i) => [0, 1].flatMap((j) => [0, 1].map((k) => [i ? hi[0] : lo[0], j ? hi[1] : lo[1], k ? hi[2] : lo[2]])));
    for (const [a, b] of [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]]) segments.push(c[a], c[b]);
  };
  const half = width / 2, hx = PAD_WIDTH / 2;
  for (const sign of [1, -1]) {
    const inner = sign * (half + CLEARANCE), outer = sign * (half + CLEARANCE + FINGER);
    box([-hx, Math.min(inner, outer), -PALM_FACE], [hx, Math.max(inner, outer), PAD_LENGTH / 2]);
  }
  box([-hx, -(half + CLEARANCE + FINGER), -PALM_FACE - 0.012], [hx, half + CLEARANCE + FINGER, -PALM_FACE]);
  segments.push([0, 0, -PALM_FACE - 0.012], [0, 0, -PALM_FACE - 0.06]);
  return segments;
}

const add = (a: Vec3, b: Vec3): Vec3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const sub = (a: Vec3, b: Vec3): Vec3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const scale = (a: Vec3, s: number): Vec3 => [a[0] * s, a[1] * s, a[2] * s];
const dot = (a: Vec3, b: Vec3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a: Vec3, b: Vec3): Vec3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const unit = (a: Vec3): Vec3 => scale(a, 1 / Math.hypot(...a));

/** Approach for the grasp closing along p - q: the view direction made perpendicular to the closing axis, then
 *  turned `degrees` about it (z' = z cos a + x sin a with x = y × z, the turn the server applies to neighbours). */
export function approachFrom(p: Vec3, q: Vec3, view: Vec3, degrees: number): Vec3 {
  const y = unit(sub(p, q));
  let z = sub(view, scale(y, dot(view, y)));
  if (Math.hypot(...z) < 1e-6) {
    const reference: Vec3 = Math.abs(y[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
    z = sub(reference, scale(y, dot(reference, y)));
  }
  z = unit(z);
  const x = cross(y, z), a = (degrees * Math.PI) / 180;
  return unit(add(scale(z, Math.cos(a)), scale(x, Math.sin(a))));
}

function graspMatrix(T: Mat4, offset: number): THREE.Matrix4 {
  // The gripper body sits pad_offset_m back along the approach (-z of G).
  return new THREE.Matrix4().set(
    T[0][0], T[0][1], T[0][2], T[0][3] - offset * T[0][2],
    T[1][0], T[1][1], T[1][2], T[1][3] - offset * T[1][2],
    T[2][0], T[2][1], T[2][2], T[2][3] - offset * T[2][2],
    0, 0, 0, 1);
}

function disposeTree(root: THREE.Object3D) {
  root.traverse((child) => {
    const item = child as THREE.Mesh;
    item.geometry?.dispose();
    const material = item.material;
    if (Array.isArray(material)) material.forEach((m) => m.dispose());
    else material?.dispose();
  });
}

export class PreviewScene {
  readonly webgl: boolean;
  private readonly renderer?: THREE.WebGLRenderer;
  private readonly scene = new THREE.Scene();
  private readonly camera = new THREE.PerspectiveCamera(40, 16 / 9, 0.001, 10);
  private readonly controls: OrbitControls;
  private readonly graspLayer = new THREE.Group();
  private readonly overlayLayer = new THREE.Group();
  private readonly markerLayer = new THREE.Group();
  private object?: THREE.Object3D;
  private pickable: { key: number; points: THREE.Vector3[] }[] = [];
  private radius = 0.05;

  constructor(private readonly canvas: HTMLCanvasElement) {
    let renderer: THREE.WebGLRenderer | undefined;
    try { renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true }); } catch { renderer = undefined; }
    this.renderer = renderer;
    this.webgl = renderer !== undefined;
    this.scene.add(new THREE.AmbientLight(0xffffff, 0.7));
    const light = new THREE.DirectionalLight(0xffffff, 0.8);
    light.position.set(1, 1, 2);
    this.scene.add(light, this.graspLayer, this.overlayLayer, this.markerLayer);
    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.addEventListener("change", () => this.render());
  }

  setMesh(meshText: string, scaleToM: number) {
    if (this.object) { this.scene.remove(this.object); disposeTree(this.object); }
    const object = new OBJLoader().parse(meshText);
    object.scale.setScalar(scaleToM);
    object.traverse((child) => {
      if ((child as THREE.Mesh).isMesh) (child as THREE.Mesh).material = new THREE.MeshStandardMaterial({ color: 0x9aa4b2, transparent: true, opacity: 0.85, side: THREE.DoubleSide });
    });
    this.scene.add(object);
    object.updateMatrixWorld(true);
    this.object = object;
    const sphere = new THREE.Box3().setFromObject(object).getBoundingSphere(new THREE.Sphere());
    this.radius = Math.max(sphere.radius, 0.02);
    this.resize();
    this.camera.position.copy(sphere.center).add(new THREE.Vector3(1, 0.8, 1.2).multiplyScalar(this.radius * 4));
    this.controls.target.copy(sphere.center);
    this.controls.update();
    this.render();
  }

  resize() {
    const width = this.canvas.clientWidth || 640, height = this.canvas.clientHeight || 480;
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    this.renderer?.setSize(width, height, false);
  }

  private lines(grasp: ViewGrasp): { group: THREE.LineSegments; points: THREE.Vector3[] } {
    const matrix = graspMatrix(grasp.T_O_G, grasp.pad_offset_m ?? 0);
    const local = gripperSegments(grasp.width_m).map(([x, y, z]) => new THREE.Vector3(x, y, z));
    const opacity = grasp.opacity ?? 1;
    const group = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(local),
      new THREE.LineBasicMaterial({ color: new THREE.Color(grasp.color), transparent: opacity < 1, opacity }));
    group.matrixAutoUpdate = false;
    group.matrix.copy(matrix);
    // Pick points: every segment end plus the grasp centre G (pad_offset_m ahead of the drawn body origin).
    const T = grasp.T_O_G;
    const points = local.map((point) => point.clone().applyMatrix4(matrix));
    points.push(new THREE.Vector3(T[0][3], T[1][3], T[2][3]));
    return { group, points };
  }

  private clear(layer: THREE.Group) {
    for (const child of [...layer.children]) { layer.remove(child); disposeTree(child); }
  }

  setGrasps(grasps: ViewGrasp[]) {
    this.clear(this.graspLayer);
    this.pickable = grasps.map((grasp) => {
      const { group, points } = this.lines(grasp);
      this.graspLayer.add(group);
      return { key: grasp.key, points };
    });
    this.render();
  }

  setOverlay(grasps: ViewGrasp[]) {
    this.clear(this.overlayLayer);
    for (const grasp of grasps) this.overlayLayer.add(this.lines(grasp).group);
    this.render();
  }

  setMarkers(points: Vec3[]) {
    this.clear(this.markerLayer);
    points.forEach((point, index) => {
      const marker = new THREE.Mesh(new THREE.SphereGeometry(this.radius * 0.03, 16, 12),
        new THREE.MeshBasicMaterial({ color: index === 0 ? 0xe5484d : 0x2f80ed }));
      marker.position.set(...point);
      this.markerLayer.add(marker);
    });
    this.render();
  }

  private ndc(clientX: number, clientY: number): THREE.Vector2 {
    const rect = this.canvas.getBoundingClientRect();
    return new THREE.Vector2(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
  }

  /** The mesh surface point under the pointer in the object frame O (metres), or null. */
  pickSurface(clientX: number, clientY: number): Vec3 | null {
    if (!this.object) return null;
    this.camera.updateMatrixWorld();
    const raycaster = new THREE.Raycaster();
    raycaster.setFromCamera(this.ndc(clientX, clientY), this.camera);
    const hit = raycaster.intersectObject(this.object, true)[0];
    return hit ? [hit.point.x, hit.point.y, hit.point.z] : null;
  }

  /** Key of the grasp wireframe nearest the pointer within `tolerance` pixels, or null. */
  pickGrasp(clientX: number, clientY: number, tolerance = 10): number | null {
    this.camera.updateMatrixWorld();
    const rect = this.canvas.getBoundingClientRect();
    const px = clientX - rect.left, py = clientY - rect.top;
    let best: number | null = null, bestDistance = tolerance;
    for (const item of this.pickable) {
      for (const point of item.points) {
        const p = point.clone().project(this.camera);
        if (p.z < -1 || p.z > 1) continue;
        const distance = Math.hypot(((p.x + 1) / 2) * rect.width - px, ((1 - p.y) / 2) * rect.height - py);
        if (distance < bestDistance) { bestDistance = distance; best = item.key; }
      }
    }
    return best;
  }

  /** Unit direction the camera looks along, in O. */
  viewDirection(): Vec3 {
    this.camera.updateMatrixWorld();
    const d = this.camera.getWorldDirection(new THREE.Vector3());
    return [d.x, d.y, d.z];
  }

  render() {
    this.renderer?.render(this.scene, this.camera);
  }
}
```

- [ ] **Step 4: Rewrite the panel**

Replace the whole of `src/driver/realman_web_control/web/src/pose6d_models.ts` with:

```ts
// /pose6d-models.html panel: upload an OBJ, generate its grasp table on the server, preview it in 3D, annotate grasps
// by hand (two surface clicks + approach), delete unusable grasps and enable the table for detection.
// API: /api/pose6d/models (realman_web_control/pose6d_models.py).
import { PreviewScene, approachFrom, type Mat4, type Vec3, type ViewGrasp } from "./pose6d_models_viewer";

export { gripperSegments } from "./pose6d_models_viewer";

type TableSummary = { passing: number; rejected: number; created_at?: string; stale?: boolean } | null;
type Job = { state: string; progress?: number; message?: string } | null;
type ModelSummary = {
  object_id: string; label: string; mesh_scale_to_m: number; configured: boolean; registered: boolean; mesh_present: boolean;
  job: Job; draft: TableSummary; enabled: TableSummary; manual?: number | null; excluded?: number | null;
};
type ModelList = { root: string; models: ModelSummary[]; pose_server_models: string[] | null };
type PreviewGrasp = {
  index: number; T_O_G: Mat4; width_m: number; score: number; entry_depth_m: number; pad_offset_m?: number;
  stage?: string; excluded?: boolean; source_id?: string;
};
type Preview = { which: string; mesh_scale_to_m: number; rejected_by: Record<string, number>; grasps: PreviewGrasp[] };
type ManualGrasp = { T_O_G: Mat4; width_m: number; pad_offset_m: number; feasible: boolean; reason: string; reason_text: string };
type ManualPreview = { feasible: boolean; reason_text: string; primary: ManualGrasp; neighbours: ManualGrasp[] };
type Annotation = { id: string; created_at?: string; rows?: number };
type Exclusion = { id: string; stage?: string; created_at?: string };

const REJECT_TEXT: Record<string, string> = {
  closing_blocked: "夹爪先碰到其他表面", finger_overlaps_object_when_open: "张开的手指与物体重叠", palm_object_clearance: "掌部碰到物体",
  manual_excluded: "人工删除",
};
const JOB_TEXT: Record<string, string> = { queued: "排队", running: "生成中", done: "完成", failed: "失败" };
const MANUAL_COLOR = "#2f80ed", SELECTED_COLOR = "#d6336c", EXCLUDED_COLOR = "#9aa4b2";
const HINT_SELECT = "点击夹爪线框选中，Shift 多选。";

export const MODELS_PANEL_HTML = `
  <section class="panel models-panel" id="models-panel">
    <div class="panel-title"><div><span class="eyebrow">OBJECT MODELS</span><h2>物体模型与抓取表</h2></div><button id="models-refresh" class="button ghost" type="button">刷新</button></div>
    <form id="model-upload" class="model-upload">
      <label>OBJ 文件<input id="model-file" type="file" accept=".obj" required /></label>
      <label>物体 ID<input id="model-id" pattern="[a-z0-9_]{1,48}" required placeholder="eu_plug_2" /></label>
      <label>名称<input id="model-label" placeholder="欧规插头 2" /></label>
      <label>单位<select id="model-unit"><option value="mm" selected>毫米</option><option value="cm">厘米</option><option value="m">米</option></select></label>
      <label class="check"><input id="model-replace" type="checkbox" />替换网格</label>
      <button class="button primary" type="submit">上传</button>
    </form>
    <p id="model-message" class="hint">上传 OBJ 后点"生成抓取表"，可以人工标注或删除抓取，预览确认后"启用"，下一次识别即使用。YOLO 与 WAPR 只认启动时注册的物体：新物体还需另行训练 YOLO、在 WAPR 注册网格并重启 pose6d_perception。</p>
    <div class="table-wrap"><table id="models"><thead><tr><th>物体</th><th>WAPR</th><th>生成</th><th>草稿</th><th>启用</th><th></th></tr></thead><tbody><tr><td colspan="6" class="hint">读取中…</td></tr></tbody></table></div>
    <div id="model-preview" class="model-preview" hidden>
      <div class="preview-head"><strong id="preview-title"></strong>
        <label>显示前 <input id="preview-top" type="range" min="1" max="500" value="200" /> <span id="preview-top-value">200</span> 个</label>
        <label class="check"><input id="show-excluded" type="checkbox" checked />显示已删除</label></div>
      <div id="edit-bar" class="edit-bar">
        <button id="annotate-start" class="button ghost" type="button">人工标注</button>
        <span id="selection-info" class="hint">${HINT_SELECT}</span>
        <button id="exclude-selected" class="button ghost" type="button" disabled>删除所选</button>
        <button id="annotation-delete" class="button ghost" type="button" hidden>删除整条标注</button>
        <button id="exclude-undo" class="button ghost" type="button" disabled>撤销</button>
      </div>
      <div id="annotate-bar" class="annotate-bar" hidden>
        <strong id="annotate-step"></strong>
        <label>接近角 <input id="annotate-angle" type="range" min="-180" max="180" step="5" value="0" /> <span id="annotate-angle-value">0°</span></label>
        <button id="annotate-view" class="button ghost" type="button">按当前视角</button>
        <button id="annotate-reset" class="button ghost" type="button">重选</button>
        <button id="annotate-save" class="button primary" type="button" disabled>保存标注</button>
        <button id="annotate-exit" class="button ghost" type="button">退出标注</button>
        <p id="annotate-result" class="hint"></p>
      </div>
      <canvas id="preview-canvas"></canvas>
      <p id="preview-stats" class="hint"></p>
      <details id="edit-lists" class="edit-lists"><summary id="edit-summary">人工标注 0 · 已删除 0</summary>
        <div class="edit-columns"><div><h3>人工标注</h3><ul id="annotation-list"></ul></div><div><h3>已删除</h3><ul id="excluded-list"></ul></div></div>
      </details>
    </div>
  </section>`;

export function mountModelsPanel(log: (message: string) => void) {
  const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
  const body = $("#models").querySelector("tbody")!;
  const message = $<HTMLParagraphElement>("#model-message");
  const preview = $<HTMLDivElement>("#model-preview");
  const canvas = $<HTMLCanvasElement>("#preview-canvas");
  const topInput = $<HTMLInputElement>("#preview-top");
  const showExcluded = $<HTMLInputElement>("#show-excluded");
  const editBar = $<HTMLDivElement>("#edit-bar");
  const selectionInfo = $<HTMLSpanElement>("#selection-info");
  const excludeButton = $<HTMLButtonElement>("#exclude-selected");
  const undoButton = $<HTMLButtonElement>("#exclude-undo");
  const annotationDelete = $<HTMLButtonElement>("#annotation-delete");
  const annotateBar = $<HTMLDivElement>("#annotate-bar");
  const annotateStep = $<HTMLElement>("#annotate-step");
  const angleInput = $<HTMLInputElement>("#annotate-angle");
  const saveButton = $<HTMLButtonElement>("#annotate-save");
  const resultText = $<HTMLParagraphElement>("#annotate-result");
  const editLists = $<HTMLDetailsElement>("#edit-lists");
  const annotationList = $<HTMLUListElement>("#annotation-list");
  const excludedList = $<HTMLUListElement>("#excluded-list");

  let pollTimer: number | undefined;
  let listing: ModelList | undefined;
  let current: { id: string; which: string } | undefined;
  let scene: PreviewScene | undefined;
  let sceneId: string | undefined;
  let meshCache: { id: string; text: string } | undefined;
  let table: Preview | undefined;
  const selected = new Set<number>();
  let lastExcluded: string[] = [];
  let annotation: { p?: Vec3; q?: Vec3; view?: Vec3 } | undefined;
  let annotationVersion = 0;
  let previewTimer: number | undefined;

  const escape = (value: unknown) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
  async function api(path: string, init?: RequestInit) {
    const response = await fetch(path, { cache: "no-store", ...init });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw Object.assign(new Error(payload.error || `HTTP ${response.status}`), { status: response.status });
    return payload;
  }
  const post = (path: string, payload: unknown) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  const remove = (path: string) => api(path, { method: "DELETE" });
  const tableText = (table: TableSummary, prefix = "") => table ? `${prefix}${table.passing} 通过${table.stale ? "（网格已变更）" : ""}` : "—";

  function render(list: ModelList) {
    listing = list;
    const running = list.models.some((m) => m.job && (m.job.state === "queued" || m.job.state === "running"));
    body.innerHTML = list.models.length ? list.models.map((model) => {
      const wapr = list.pose_server_models === null ? `<span class="status">未知</span>`
        : list.pose_server_models.includes(model.object_id) ? `<span class="status ready">已注册</span>` : `<span class="status warn">未注册</span>`;
      const job = model.job ? `${JOB_TEXT[model.job.state] ?? escape(model.job.state)}${model.job.state === "running" ? ` ${Math.round((model.job.progress ?? 0) * 100)}%` : ""}<br><small>${escape(model.job.message)}</small>` : "—";
      const edits = [model.manual ? `人工标注 ${model.manual} 条` : "", model.excluded ? `已删除 ${model.excluded} 个` : ""].filter(Boolean).join(" · ");
      const actions = [
        `<button class="button ghost" data-action="generate" ${running || !model.mesh_present ? "disabled" : ""}>生成抓取表</button>`,
        `<button class="button ghost" data-action="annotate" ${!model.mesh_present ? "disabled" : ""}>人工标注</button>`,
        model.draft ? `<button class="button ghost" data-action="preview" data-which="draft">预览草稿</button>` : "",
        model.draft && !model.draft.stale ? `<button class="button primary" data-action="enable">启用</button>` : "",
        model.enabled ? `<button class="button ghost" data-action="preview" data-which="enabled">预览启用</button>` : "",
      ].join("");
      return `<tr data-id="${escape(model.object_id)}"><td><strong>${escape(model.label)}</strong><br><small>${escape(model.object_id)}${model.configured ? " · 配置文件" : ""}</small></td><td>${wapr}</td><td>${job}</td><td>${tableText(model.draft)}${edits ? `<br><small>${edits}</small>` : ""}</td><td>${tableText(model.enabled, "启用中 ")}</td><td class="actions">${actions}</td></tr>`;
    }).join("") : `<tr><td colspan="6" class="hint">${escape(list.root)} 里还没有模型。</td></tr>`;
    window.clearTimeout(pollTimer);
    if (running) pollTimer = window.setTimeout(refresh, 1000);
  }

  async function refresh() {
    try { render(await api("/api/pose6d/models")); } catch (error) { message.textContent = `读取模型失败：${(error as Error).message}`; }
  }

  $<HTMLFormElement>("#model-upload").addEventListener("submit", async (event) => {
    event.preventDefault();
    const file = $<HTMLInputElement>("#model-file").files?.[0];
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".obj")) { message.textContent = "请上传 .obj 文件"; return; }
    const query = new URLSearchParams({ object_id: $<HTMLInputElement>("#model-id").value.trim(), label: $<HTMLInputElement>("#model-label").value.trim(),
      unit: $<HTMLSelectElement>("#model-unit").value, replace: $<HTMLInputElement>("#model-replace").checked ? "1" : "0" });
    try {
      await api(`/api/pose6d/models?${query}`, { method: "POST", body: file, headers: { "Content-Type": "application/octet-stream" } });
      if (meshCache?.id === query.get("object_id")) { meshCache = undefined; sceneId = undefined; }   // a replaced mesh must be refetched
      message.textContent = `已上传 ${query.get("object_id")}，可以生成抓取表。`;
      log(`上传模型 ${query.get("object_id")}`);
      await refresh();
    } catch (error) { message.textContent = `上传失败：${(error as Error).message}`; }
  });

  body.addEventListener("click", async (event) => {
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>("button[data-action]");
    const id = button?.closest<HTMLTableRowElement>("tr")?.dataset.id;
    if (!button || !id) return;
    try {
      if (button.dataset.action === "generate") {
        await api(`/api/pose6d/models/${id}/generate`, { method: "POST" });
        log(`开始生成 ${id} 的抓取表`);
        await refresh();
      } else if (button.dataset.action === "enable") {
        if (!window.confirm(`启用 ${id} 的抓取表？下一次识别起生效。`)) return;
        await api(`/api/pose6d/models/${id}/enable`, { method: "POST" });
        log(`已启用 ${id} 的抓取表`);
        await refresh();
      } else if (button.dataset.action === "preview" || button.dataset.action === "annotate") {
        if (current?.id !== id) lastExcluded = [];
        current = { id, which: button.dataset.action === "annotate" ? "draft" : (button.dataset.which ?? "draft") };
        stopAnnotation();
        await showPreview();
        if (button.dataset.action === "annotate") startAnnotation();
      }
    } catch (error) { message.textContent = `${button.textContent}失败：${(error as Error).message}`; }
  });

  topInput.addEventListener("input", () => { $("#preview-top-value").textContent = topInput.value; void showPreview(); });
  showExcluded.addEventListener("change", () => void showPreview());
  $("#models-refresh").addEventListener("click", () => void refresh());
  window.addEventListener("resize", () => { scene?.resize(); scene?.render(); });

  // -- preview ----------------------------------------------------------------------------------------
  async function loadTable(): Promise<Preview> {
    const { id, which } = current!;
    try {
      return await api(`/api/pose6d/models/${id}/table?which=${which}&top=${topInput.value}&include_excluded=${showExcluded.checked ? 1 : 0}`);
    } catch (error) {
      if ((error as { status?: number }).status === 404) return { which, mesh_scale_to_m: NaN, rejected_by: {}, grasps: [] };
      throw error;
    }
  }

  async function showPreview() {
    if (!current) return;
    const { id, which } = current;
    try {
      const meshPromise = meshCache?.id === id ? Promise.resolve(meshCache.text)
        : fetch(`/api/pose6d/models/${id}/mesh.obj`, { cache: "no-store" }).then((r) => { if (!r.ok) throw new Error(`网格 HTTP ${r.status}`); return r.text(); });
      const [meshText, loaded] = await Promise.all([meshPromise, loadTable()]);
      meshCache = { id, text: meshText };
      table = loaded;
      selected.clear();
      preview.hidden = false;
      const editable = which === "draft";
      editBar.hidden = !editable;
      editLists.hidden = !editable;
      $("#preview-title").textContent = `${id} · ${editable ? "草稿" : "启用中"}`;
      const shown = table.grasps.filter((g) => !g.excluded).length;
      const rejected = Object.entries(table.rejected_by).map(([key, count]) => `${REJECT_TEXT[key] ?? key} ${count}`).join("，");
      $("#preview-stats").textContent = table.grasps.length
        ? `显示 ${shown} 个抓取（颜色越绿分数越高，蓝色为人工标注${showExcluded.checked ? "，灰色为已删除" : ""}）。生成时淘汰：${rejected || "无"}。`
        : "还没有草稿：可以先人工标注，或点“生成抓取表”。";
      scene ??= new PreviewScene(canvas);
      if (!scene.webgl) $("#preview-stats").textContent += " 浏览器不支持 WebGL，无法显示 3D 预览（仍可点选）。";
      if (sceneId !== id) {
        const scale = Number.isFinite(table.mesh_scale_to_m) ? table.mesh_scale_to_m
          : listing?.models.find((m) => m.object_id === id)?.mesh_scale_to_m ?? 1;
        scene.setMesh(meshText, scale);
        sceneId = id;
      }
      drawGrasps();
      updateSelection();
      if (editable) await loadEdits();
    } catch (error) { message.textContent = `预览失败：${(error as Error).message}`; }
  }

  function drawGrasps() {
    if (!scene || !table) return;
    const automatic = table.grasps.filter((g) => !g.excluded && g.stage !== "manual");
    const best = automatic[0]?.score ?? 1, worst = automatic[automatic.length - 1]?.score ?? 0;
    scene.setGrasps(table.grasps.map((grasp): ViewGrasp => {
      let color: string;
      if (selected.has(grasp.index)) color = SELECTED_COLOR;
      else if (grasp.excluded) color = EXCLUDED_COLOR;
      else if (grasp.stage === "manual") color = MANUAL_COLOR;
      else color = `hsl(${Math.round(119 * (best > worst ? (grasp.score - worst) / (best - worst) : 1))}, 80%, 45%)`;
      return { key: grasp.index, T_O_G: grasp.T_O_G, width_m: grasp.width_m, pad_offset_m: grasp.pad_offset_m, color, opacity: grasp.excluded ? 0.35 : 1 };
    }));
  }

  async function loadEdits() {
    if (!current) return;
    const id = current.id;
    const [manual, excluded] = await Promise.all([api(`/api/pose6d/models/${id}/manual`), api(`/api/pose6d/models/${id}/excluded`)]) as
      [{ annotations: Annotation[]; stale: boolean }, { excluded: Exclusion[] }];
    $("#edit-summary").textContent = `人工标注 ${manual.annotations.length} · 已删除 ${excluded.excluded.length}${manual.stale ? " · 网格已变更，请检查标注" : ""}`;
    annotationList.innerHTML = manual.annotations.map((a) => `<li><span>${escape(a.id)} <small>${escape(a.created_at)}</small></span><button class="button ghost" type="button" data-annotation="${escape(a.id)}">删除</button></li>`).join("") || `<li class="hint">无</li>`;
    excludedList.innerHTML = excluded.excluded.map((x) => `<li><span>${escape(x.id)} <small>${x.stage === "manual" ? "人工" : "自动"} · ${escape(x.created_at)}</small></span><button class="button ghost" type="button" data-exclusion="${escape(x.id)}">恢复</button></li>`).join("") || `<li class="hint">无</li>`;
  }

  async function afterEdit() {
    await showPreview();
    await refresh();
  }

  // -- selection and deletion -------------------------------------------------------------------------
  function updateSelection() {
    const rows = table?.grasps.filter((g) => selected.has(g.index)) ?? [];
    excludeButton.disabled = rows.length === 0;
    undoButton.disabled = lastExcluded.length === 0;
    const manualIds = [...new Set(rows.filter((g) => g.stage === "manual" && g.source_id).map((g) => g.source_id!))];
    annotationDelete.hidden = manualIds.length !== 1;
    annotationDelete.dataset.id = manualIds.length === 1 ? manualIds[0] : "";
    if (rows.length === 0) selectionInfo.textContent = HINT_SELECT;
    else if (rows.length === 1) {
      const g = rows[0];
      selectionInfo.textContent = `#${g.index} · ${g.stage === "manual" ? `人工 ${g.source_id}` : "自动"} · 分数 ${g.score.toFixed(2)} · 宽度 ${(g.width_m * 1000).toFixed(1)} mm`;
    } else selectionInfo.textContent = `已选 ${rows.length} 个抓取`;
  }

  function pickGrasp(x: number, y: number, additive: boolean) {
    if (current?.which !== "draft" || !table || !scene) return;
    const key = scene.pickGrasp(x, y);
    const grasp = key === null ? undefined : table.grasps.find((g) => g.index === key);
    if (!additive) selected.clear();
    if (grasp && !grasp.excluded) {
      if (additive && selected.has(grasp.index)) selected.delete(grasp.index);
      else selected.add(grasp.index);
    }
    drawGrasps();
    updateSelection();
  }

  excludeButton.addEventListener("click", async () => {
    if (!current || selected.size === 0) return;
    try {
      const result = await post(`/api/pose6d/models/${current.id}/excluded`, { grasp_indices: [...selected] });
      lastExcluded = result.added;
      log(`删除 ${current.id} 的 ${result.added.length} 个抓取`);
      await afterEdit();
    } catch (error) { message.textContent = `删除失败：${(error as Error).message}`; }
  });

  undoButton.addEventListener("click", async () => {
    if (!current || lastExcluded.length === 0) return;
    try {
      for (const id of lastExcluded) await remove(`/api/pose6d/models/${current.id}/excluded/${id}`);
      log(`撤销删除 ${lastExcluded.join(", ")}`);
      lastExcluded = [];
      await afterEdit();
    } catch (error) { message.textContent = `撤销失败：${(error as Error).message}`; }
  });

  async function deleteAnnotation(annotationId: string) {
    if (!current || !annotationId) return;
    if (!window.confirm(`删除人工标注 ${annotationId}（含它的全部附近位姿）？`)) return;
    try {
      await remove(`/api/pose6d/models/${current.id}/manual/${annotationId}`);
      log(`删除人工标注 ${annotationId}`);
      await afterEdit();
    } catch (error) { message.textContent = `删除标注失败：${(error as Error).message}`; }
  }

  annotationDelete.addEventListener("click", () => void deleteAnnotation(annotationDelete.dataset.id ?? ""));
  annotationList.addEventListener("click", (event) => {
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>("button[data-annotation]");
    if (button) void deleteAnnotation(button.dataset.annotation ?? "");
  });
  excludedList.addEventListener("click", async (event) => {
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>("button[data-exclusion]");
    if (!button || !current) return;
    try {
      await remove(`/api/pose6d/models/${current.id}/excluded/${button.dataset.exclusion}`);
      log(`恢复 ${button.dataset.exclusion}`);
      lastExcluded = lastExcluded.filter((id) => id !== button.dataset.exclusion);
      await afterEdit();
    } catch (error) { message.textContent = `恢复失败：${(error as Error).message}`; }
  });

  // -- annotation -------------------------------------------------------------------------------------
  const updateAngleText = () => { $("#annotate-angle-value").textContent = `${angleInput.value}°`; };

  function startAnnotation() {
    if (current?.which !== "draft") return;
    annotation = {};
    selected.clear();
    drawGrasps();
    updateSelection();
    annotateBar.hidden = false;
    angleInput.value = "0";
    updateAngleText();
    refreshAnnotation();
  }

  function stopAnnotation() {
    annotation = undefined;
    annotationVersion += 1;
    annotateBar.hidden = true;
    scene?.setOverlay([]);
    scene?.setMarkers([]);
  }

  function approach(): Vec3 | undefined {
    const a = annotation;
    return a?.p && a.q && a.view ? approachFrom(a.p, a.q, a.view, Number(angleInput.value)) : undefined;
  }

  function pickPoint(x: number, y: number) {
    const point = scene?.pickSurface(x, y);
    if (!point || !annotation) return;
    if (!annotation.p || annotation.q) annotation = { p: point };
    else annotation = { ...annotation, q: point, view: scene!.viewDirection() };
    refreshAnnotation();
  }

  function refreshAnnotation() {
    const a = annotation;
    if (!a) return;
    annotationVersion += 1;
    scene?.setMarkers([a.p, a.q].filter((point): point is Vec3 => point !== undefined));
    saveButton.disabled = true;
    window.clearTimeout(previewTimer);
    if (!a.p || !a.q) {
      annotateStep.textContent = a.p ? "点击模型表面选第二个接触点" : "点击模型表面选第一个接触点";
      resultText.textContent = "两个点的连线是夹爪闭合方向；接近方向默认取当前视角。";
      scene?.setOverlay([]);
      return;
    }
    annotateStep.textContent = "调整接近角，确认后保存";
    previewTimer = window.setTimeout(() => void requestManualPreview(annotationVersion), 150);
  }

  async function requestManualPreview(version: number) {
    const a = annotation, direction = approach();
    if (!a?.p || !a.q || !direction || !current) return;
    try {
      const result = await post(`/api/pose6d/models/${current.id}/manual/preview`, { p: a.p, q: a.q, approach: direction }) as ManualPreview;
      if (version !== annotationVersion) return;      // the points or the angle changed meanwhile
      scene?.setOverlay([
        ...result.neighbours.map((g, i): ViewGrasp => ({ key: -2 - i, T_O_G: g.T_O_G, width_m: g.width_m, pad_offset_m: g.pad_offset_m, color: "#7fd07f", opacity: 0.6 })),
        { key: -1, T_O_G: result.primary.T_O_G, width_m: result.primary.width_m || 0.04, pad_offset_m: result.primary.pad_offset_m, color: result.feasible ? "#1a9e3a" : "#e5484d" },
      ]);
      resultText.textContent = result.feasible
        ? `可行：宽度 ${(result.primary.width_m * 1000).toFixed(1)} mm，附近另有 ${result.neighbours.length} 个可行位姿（保存后每个位姿含两种夹爪朝向）。`
        : `不可行：${result.reason_text}`;
      saveButton.disabled = !result.feasible;
    } catch (error) {
      if (version === annotationVersion) resultText.textContent = `不可行：${(error as Error).message}`;
    }
  }

  $("#annotate-start").addEventListener("click", () => startAnnotation());
  $("#annotate-exit").addEventListener("click", () => stopAnnotation());
  $("#annotate-reset").addEventListener("click", () => { if (annotation) { annotation = {}; refreshAnnotation(); } });
  $("#annotate-view").addEventListener("click", () => {
    if (!annotation?.q || !scene) return;
    annotation = { ...annotation, view: scene.viewDirection() };
    angleInput.value = "0";
    updateAngleText();
    refreshAnnotation();
  });
  angleInput.addEventListener("input", () => { updateAngleText(); refreshAnnotation(); });

  saveButton.addEventListener("click", async () => {
    const a = annotation, direction = approach();
    if (!a?.p || !a.q || !direction || !current) return;
    saveButton.disabled = true;
    try {
      const result = await post(`/api/pose6d/models/${current.id}/manual`, { p: a.p, q: a.q, approach: direction });
      log(`保存 ${current.id} 的人工标注 ${result.annotation.id}`);
      annotation = {};
      angleInput.value = "0";
      updateAngleText();
      await afterEdit();
      refreshAnnotation();
    } catch (error) {
      resultText.textContent = `保存失败：${(error as Error).message}`;
      saveButton.disabled = false;
    }
  });

  // A click (pointer barely moved) picks; a drag orbits the camera.
  let down: { x: number; y: number } | undefined;
  canvas.addEventListener("pointerdown", (event) => { down = { x: event.clientX, y: event.clientY }; });
  canvas.addEventListener("pointerup", (event) => {
    const start = down;
    down = undefined;
    if (!start || Math.hypot(event.clientX - start.x, event.clientY - start.y) > 4) return;
    if (annotation) pickPoint(event.clientX, event.clientY);
    else pickGrasp(event.clientX, event.clientY, event.shiftKey);
  });

  void refresh();
}
```

- [ ] **Step 5: Add styles**

Append to `src/driver/realman_web_control/web/src/pose6d_models.css`:

```css
.edit-bar, .annotate-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 10px; font-size: 12px; }
.annotate-bar { padding: 8px 10px; border: 1px solid var(--line); border-left: 4px solid var(--accent-bar); border-radius: 10px; background: var(--card-sub); }
.annotate-bar label { display: flex; align-items: center; gap: 4px; white-space: nowrap; }
.annotate-bar p { flex-basis: 100%; margin: 0; }
#annotate-angle { width: 180px; }
.edit-lists { margin-top: 8px; font-size: 12px; }
.edit-lists summary { cursor: pointer; color: var(--text-2); }
.edit-columns { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; margin-top: 8px; }
.edit-columns h3 { margin: 0 0 6px; font-size: 12px; }
.edit-columns ul { display: grid; gap: 4px; margin: 0; padding: 0; list-style: none; }
.edit-columns li { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.edit-columns small { color: var(--text-3); }
@media (max-width: 960px) { .edit-columns { grid-template-columns: minmax(0, 1fr); } }
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `(cd website && PLAYWRIGHT_CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" npm run test:web-control -- pose6d-models.spec.ts)`
Expected: all pass on desktop and mobile. If a canvas click misses the cube on the mobile viewport, check `#preview-canvas` height is 480 px there (the cube must cover the centre ± 20 px).

Also type-check: `(cd website && npx tsc --noEmit -p ../config/web-control/tsconfig.json)` if that tsconfig exists; otherwise `npm run build:web-control` in the next task fails on type errors.

- [ ] **Step 7: Commit**

```bash
git add src/driver/realman_web_control/web website/tests/web-control/pose6d-models.spec.ts
git commit -m "feat(web-control): annotate grasps by clicking the mesh and delete unusable grasps on /pose6d-models.html

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 9: Build static assets, docs, full verification

**Files:**
- Modify: `src/driver/realman_web_control/realman_web_control/static/**` (generated)
- Modify: `website/docs/development/pose6d-grasp-tables.md`
- Modify: `website/docs/development/pose6d-perception.md:250`
- Modify: `website/docs/development/realman-web-control.md:960`

**Interfaces:**
- Consumes: everything above.
- Produces: committed `static/pose6d-models.html` + assets; manual pages describing the feature.

- [ ] **Step 1: Build the committed static bundle**

Run: `(cd website && npm run build:web-control) && git status --short src/driver/realman_web_control/realman_web_control/static`
Expected: build succeeds (no TypeScript errors); `static/pose6d-models.html` and new `static/assets/pose6d_models-*.js|css` appear; old `pose6d-*.js` assets are replaced.

- [ ] **Step 2: Update `pose6d-grasp-tables.md`**

1. Replace `打开 \`:8765/pose6d.html\`，页面顶部出现「物体模型」面板。` with:

```markdown
打开 `:8765/pose6d-models.html`（`/pose6d.html` 顶栏「物体模型与抓取表」按钮）。上传、生成、预览、人工标注、删除和启用都在这个页面。
```

2. In `### 生成抓取表`, replace `生成结果写到 \`draft/\`；` with `生成结果写到 \`draft_auto/\`，随后由它加上人工标注、减去人工删除重建 \`draft/\`；`.

3. After the `### 预览草稿` section and before `### 启用`, insert:

```markdown
预览中自动抓取按分数着色（越绿越高），人工标注的抓取为蓝色，已删除的为灰色（取消「显示已删除」可隐藏）。

### 人工标注

点「人工标注」（列表行或预览上方）进入标注模式：

1. 在模型表面点第一个接触点，再点第二个。两点连线就是夹爪闭合方向；接触点不必点得很准——服务端让两侧夹爪从张口最大处向内闭合，各自碰到的第一个表面才是真正的接触点。
2. 接近方向默认取点第二个点时的视角方向（去掉沿闭合轴的分量）。用「接近角」滑条绕闭合轴旋转；转动视角后点「按当前视角」重新取默认方向。
3. 页面实时显示服务端的检查结果：深绿 = 可行，红 = 不可行（原因：两侧找不到表面、宽度超出夹爪、夹爪先碰到其他表面、张开的手指与物体重叠、掌部碰到物体）；浅绿是附近另外找到的可行位姿——接近角 ±10°/±20°/±30°、中心沿指腹宽度方向 ±3 mm 的组合中可行的，按与标注的接近程度取前 8 个。
4. 「保存标注」后，草稿立即重建：标注本身和附近位姿各出两种夹爪朝向（绕接近轴 180°），全部排在自动抓取之前。不可行的标注不能保存。

`manual.json` 只记录点和方向；每次重建都按当前网格和夹爪参数重新计算。网格被替换后标注保留，但列表标出「网格已变更，请检查标注」；在新网格上不再可行的标注会被跳过，并写进草稿的 caveats。

### 删除不可用的抓取

在草稿预览里点夹爪线框选中（Shift 多选），选中项显示来源、分数和宽度。「删除所选」把它们写进 `excluded.json`，「撤销」恢复刚才那次删除，「已删除」列表里可以逐条恢复。选中人工抓取时还可以「删除整条标注」（连同它的附近位姿）。

删除按几何记录（抓取中心、闭合轴、接近方向），不按编号：中心相距 ≤ 2 mm、闭合轴夹角（不分正负）≤ 10°、接近方向夹角 ≤ 10° 的行都算同一个抓取，所以两种夹爪朝向一起删除，重新生成抓取表后也仍然删除。被删除的行留在表里，`closure_ok = false`、`reject_reason = "manual_excluded"`，识别时不使用。

人工标注和删除都只改草稿；点「启用」后下一次识别才生效。生成任务运行期间不能修改（409）。
```

4. In `### 启用`, append the sentence: `启用的是重建后的 \`draft/\`，人工标注与删除随之生效。`

5. In `## 文件布局`, replace the code block with:

```
<POSE6D_MODEL_DIR>/
  <object_id>/
    model.json              {object_id, label, mesh_file, mesh_scale_to_m, mesh_sha256, source, created_at, ...}
    mesh.obj                上传的网格（字节不变）
    job.json                {state: queued|running|done|failed, progress, message, started_at, finished_at, counts, ...}
    draft_auto/             生成器输出（grasps.npz + meta.json）
    manual.json             人工标注 {mesh_sha256, annotations: [{id, p, q, approach, created_at, rows}]}
    excluded.json           人工删除 {excluded: [{id, centre, axis, approach, stage, created_at}]}
    draft/                  draft_auto + 人工标注行 − 人工删除（每次修改后重建）
      grasps.npz
      meta.json             counts 含 manual / excluded；overlay = {annotations, exclusions}
    tables/
      <时间戳>/             历史启用副本（保留最近 3 份）
        grasps.npz
        meta.json
    enabled -> tables/<时间戳>    相对软链接，原子切换
    .draft.<hex>/           写入中的暂存目录（完成后重命名，失败则删除）
```

and add after the paragraph about configured models: `在本功能之前生成的 \`draft/\` 第一次被修改时复制为 \`draft_auto/\`。替换网格会删除 \`draft_auto/\`、\`draft/\`、\`tables/\`、\`enabled\`，但保留 \`manual.json\` 与 \`excluded.json\`。`

6. In `### 本包新增字段`, add a row/line for `source_id`（`<U16`）: `人工标注行为标注 ID（m-xxxxxxxx），生成的行为空串。` and note `stage = "manual"` marks operator rows.

7. In `## 识别时如何使用` (keep the clutter branch's text; add, do not rewrite). Also state there: 人工优先只在同一实例内部生效，实例之间仍按"先清上层"排序；人工行照样经过宽度、朝下角度、准备位工作空间、扫掠、料箱和 IK 检查；`table_check_limit` 在排序后截断，人工行多时会占用自动行的检查名额。Then: In `## 识别时如何使用` → `### 廉价过滤（全量通过抓取）`, replace `对 \`closure_ok = True\` 的抓取按得分降序依次判断：` with `对 \`closure_ok = True\` 的抓取依次判断，人工标注（\`stage = "manual"\`）在前，其余按得分降序：`; and wherever the tilt-bin ordering is described in `### IK 检查（Top-N）`, add `人工抓取整体排在自动抓取之前，组内再按 10° 倾角分档和分数排序。`

8. In `## API`, after `### POST /api/pose6d/models/{object_id}/enable`, add:

```markdown
### 人工标注与删除

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/pose6d/models/{object_id}/manual/preview` | 请求 `{p, q, approach}`（物体系，米）；返回 `{feasible, reason, reason_text, primary, neighbours}`，不写盘 |
| GET | `/api/pose6d/models/{object_id}/manual` | `{annotations, stale}` |
| POST | `/api/pose6d/models/{object_id}/manual` | 保存标注并重建草稿；不可行 400，生成中 409 |
| DELETE | `/api/pose6d/models/{object_id}/manual/{annotation_id}` | 删除整条标注并重建草稿；不存在 404 |
| GET | `/api/pose6d/models/{object_id}/excluded` | `{excluded}` |
| POST | `/api/pose6d/models/{object_id}/excluded` | 请求 `{grasp_indices: [...]}`（草稿行号，1–500 个）；返回 `{added, excluded, counts}` |
| DELETE | `/api/pose6d/models/{object_id}/excluded/{exclusion_id}` | 恢复一条删除并重建草稿 |

`GET .../table` 增加 `include_excluded=1`（把已删除行附在末尾），每行增加 `stage`、`excluded`、`source_id`。summary 增加 `manual`、`excluded`（条数；文件损坏时为 null）。写操作与上传相同，校验 Origin。
```

9. In `## 测试`: add `test/test_manual.py`、`test/test_overlay.py` to the generator section's coverage sentence (`人工抓取几何、附近位姿、草稿重建、删除匹配`); add `人工抓取优先` to the 检测管线 coverage; add `人工标注与删除接口` to the Web 接口 coverage; change the Playwright coverage line to `覆盖：子页面路由、上传表单、生成进度轮询、草稿预览、启用按钮、点选标注、选中删除与撤销。`

- [ ] **Step 3: Update the other manual pages**

- `pose6d-perception.md` line ~250: replace `可以在 \`:8765/pose6d.html\` 上生成并启用抓取表` with `可以在 \`:8765/pose6d-models.html\` 上生成、人工标注并启用抓取表`.
- `realman-web-control.md` line ~960: after the sentence about `pose6d.html`, add `\`pose6d-models.html\` 物体模型与抓取表页（上传、生成、人工标注、删除、启用）也用同一个服务，见 [6D 抓取表](./pose6d-grasp-tables.md)。`

- [ ] **Step 4: Full verification**

Run each and confirm it passes:

- `(cd src/perception/pose6d_grasp_tables && PYTHONPATH=. python3 -m pytest -q -p no:cacheprovider test)`
- `(cd src/perception/pose6d_perception && PYTHONPATH=".:../pose6d_grasp_tables" python3 -m pytest -q -p no:cacheprovider test --ignore=test/test_node.py)`
- `(cd src/driver/realman_web_control && PYTHONPATH=".:../../perception/pose6d_grasp_tables" python3 -m pytest -q -p no:cacheprovider test/test_web_server.py test/test_pose6d_models.py)`
- `(cd website && PLAYWRIGHT_CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" npm run test:web-control)`
- `(cd website && npm run build)` — the docs site builds with the edited pages.

Then a manual check in the Vite dev server against a real backend is not possible on the Mac; instead load `http://127.0.0.1:4174/pose6d-models.html` with the dev server (`npm run dev:web-control`) and confirm the page renders, the "人工标注" button is in each row and `/pose6d.html` shows the link (API calls fail there — expected without a backend).

- [ ] **Step 5: Commit**

```bash
git add src/driver/realman_web_control/realman_web_control/static website/docs/development
git commit -m "docs(pose6d): models subpage, manual grasp annotation and deletion; rebuild static bundle

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```
