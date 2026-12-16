# pose6d Grasp Tables Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Generate a per-object grasp table (poseMarker `grasps.npz` format) for the AG2F90-C gripper from an uploaded OBJ on `:8765/pose6d.html`, and make `pose6d_perception` pick its grasp from the enabled table, keeping the contact-disc path as fallback.

**Architecture:** A new ROS-free package `pose6d_grasp_tables` holds the vendored poseMarker loader, the table file layout (`table.py`), the AG2F90-C box model, the numpy generator and a CLI job. The `:8765` web backend (`realman_web_control/pose6d_models.py`) stores uploads in the pose6d models directory, starts the job as a child process and swaps the enabled table in with a symlink. `pose6d_perception` discovers uploaded models, loads enabled tables through a cache, screens them (`table_screening.py`) and reports them in the debug bundle.

**Tech Stack:** Python 3.10 + numpy (+ PyYAML), aiohttp, pytest; TypeScript + three.js 0.185 (OBJLoader, OrbitControls) built by Vite; Playwright.

**Spec:** `docs/superpowers/specs/2026-12-08-pose6d-grasp-tables-design.md`

## Global Constraints

- Table format `posemarker.grasp_asset/1`; G frame: +y closing toward contact 0, +z approach (fingertips toward +z), origin between the pads; `T_O_G` maps G into O; metres.
- Extra npz field `entry_depth_m` (float, per grasp) is required by our reader; other poseMarker readers ignore it.
- poseMarker is vendored as plain source from github.com/Mafumaful/poseMarker @87d3103 (`src/posemarker/io.py`, `gripper.py`), not a submodule; only a header line is added.
- `object_id` matches `^[a-z0-9_]{1,48}$`. Upload: OBJ only, ≤ 50 MB, unit m / cm / mm, scaled bounding-box diagonal 5–500 mm.
- Gripper (config `gripper:`): `max_opening_m` 0.090, `finger_thickness_m` 0.012, `clearance_m` 0.005 → usable width ≤ 0.080 m. Friction μ 0.5.
- Detection filter order: width → down angle ≤ `grasp_selection.maximum_down_angle_deg` → prepare workspace (profile `workspace_m`) → corridor + IK on at most `grasp_tables.table_check_limit` (20). Instance: highest table score, tie by joint travel. Across instances: highest contact z, then joint travel (unchanged).
- A job never touches `enabled`; only the Enable endpoint does, by atomically replacing the `enabled` symlink.
- All runtime config lives in `config/` (CLAUDE.md). Docs are part of the feature: new page `website/docs/development/pose6d-grasp-tables.md`, route added to `website/tests/site.spec.ts`.
- Operator-facing messages are Chinese; code, comments and logs English.
- Python lint: `ruff check --config config/python/ruff.toml src` must stay clean (the vendored `posemarker/` directory is excluded like other vendored trees).
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Environment (every task)

- Worktree: `/Users/miakho/Organizations/realman_pi-grasp-tables`, branch `feat/pose6d-grasp-tables`. All paths below are relative to it.
- Python venv: `VENV=/private/tmp/claude-501/s/695168601066/scratchpad/p6venv`. If it is missing:
  `python3 -m venv $VENV && $VENV/bin/pip install -q numpy opencv-python-headless pyyaml pytest aiohttp msgpack websockets ruff`
- Test commands (run from the worktree root):
  - grasp tables: `(cd src/perception/pose6d_grasp_tables && PYTHONPATH=. $VENV/bin/pytest test -q)`
  - perception: `(cd src/perception/pose6d_perception && PYTHONPATH=.:../pose6d_grasp_tables $VENV/bin/pytest test -q --ignore=test/test_node.py)`
  - web control: `(cd src/driver/realman_web_control && PYTHONPATH=.:../../perception/pose6d_grasp_tables $VENV/bin/pytest test/test_web_server.py test/test_pose6d_models.py -q)`
- The eu_plug mesh for manual checks: `/private/tmp/claude-501/s/695168601066/scratchpad/screen/eu_plug_1124/eu-plug-1124mtl.obj` (metres).
- poseMarker checkout: `/private/tmp/claude-501/s/695168601066/scratchpad/ext/poseMarker` (at 87d3103). If missing: `git clone https://github.com/Mafumaful/poseMarker.git <that path> && git -C <that path> checkout 87d3103`.

## File Structure

| File | Responsibility |
|---|---|
| `src/perception/pose6d_grasp_tables/package.xml`, `setup.py`, `setup.cfg`, `resource/pose6d_grasp_tables` | ament_python package |
| `.../pose6d_grasp_tables/posemarker/{__init__,io,gripper}.py`, `VENDORED.md` | vendored poseMarker loader, schema, NMS, schematic gripper |
| `.../pose6d_grasp_tables/table.py` | model dir layout: model.json, job.json, draft/enabled tables, `promote()`, `TableCache` |
| `.../pose6d_grasp_tables/fixtures.py` | OBJ text for boxes/cylinders and a hand-built table (tests of three packages use it) |
| `.../pose6d_grasp_tables/gripper_model.py` | AG2F90-C boxes in G, collision classification, entry depth |
| `.../pose6d_grasp_tables/generator.py` | mesh checks, sampling, ray casting, antipodal pairs, approaches, scoring, NMS |
| `.../pose6d_grasp_tables/job.py` | `python3 -m pose6d_grasp_tables.job <model_dir> --config <yaml>` |
| `src/perception/pose6d_perception/pose6d_perception/config.py` | discover uploaded models, `table_dir`, `grasp_tables` validation |
| `src/perception/pose6d_perception/pose6d_perception/table_screening.py` | table grasps → cheap filters → corridor + IK → candidates |
| `src/perception/pose6d_perception/pose6d_perception/pipeline.py` | table-first, disc fallback |
| `src/perception/pose6d_perception/pose6d_perception/selection.py` | Chinese texts for new reason codes |
| `src/perception/pose6d_perception/pose6d_perception/debug_bundle.py` | markers + `instances[].table` for table grasps |
| `src/driver/realman_web_control/realman_web_control/pose6d_models.py` | `ModelStore`: list/upload/generate/enable/preview, WAPR probe |
| `src/driver/realman_web_control/realman_web_control/web_server.py` | thin `/api/pose6d/models…` routes |
| `src/driver/realman_web_control/realman_web_control/web_control_node.py` | pass `POSE6D_MODEL_ROOT` |
| `src/driver/realman_web_control/web/src/pose6d_models.ts` | "物体模型" panel + three.js preview |
| `src/driver/realman_web_control/web/src/pose6d.ts`, `pose6d.css` | mount the panel, new reason texts |
| `config/ros/pose6d_perception.yaml` | `grasp_tables:` section |
| `config/docker/compose.yaml`, `config/docker/ros2-humble-rviz.Dockerfile`, `config/python/ruff.toml` | models mount for web_control, colcon test list, ruff exclude |
| `website/docs/development/pose6d-grasp-tables.md`, `pose6d-perception.md`, `config/website/vitepress.config.mts`, `website/tests/site.spec.ts` | docs |

---

### Task 0: Base the branch on the per-arm workspace change

Detection uses `settings.profile["workspace_m"]`, which only exists in PR #138 (`feat/pose6d-per-arm-workspace`, not merged yet).

**Files:** none (git only)

- [ ] **Step 1: Rebase the spec commit onto #138**

```bash
cd /Users/miakho/Organizations/realman_pi-grasp-tables
git fetch -q origin
git rebase origin/feat/pose6d-per-arm-workspace
git log --oneline -4
```
Expected: the spec/plan commits sit on top of `feat(pose6d): one grasp workspace box per arm`. If #138 has been merged into `origin/main` by now, rebase onto `origin/main` instead.

- [ ] **Step 2: Baseline tests pass**

Run the perception test command from "Environment" (without the grasp-tables path it is the same suite).
Expected: all pass. Record the count; later tasks must not lower it.

---

### Task 1: Package scaffold, vendored poseMarker, table layout

**Files:**
- Create: `src/perception/pose6d_grasp_tables/package.xml`, `setup.py`, `setup.cfg`, `resource/pose6d_grasp_tables`
- Create: `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/__init__.py`
- Create: `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/posemarker/{__init__.py,io.py,gripper.py,VENDORED.md}`
- Create: `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/table.py`, `fixtures.py`
- Modify: `config/python/ruff.toml` (extend-exclude)
- Test: `src/perception/pose6d_grasp_tables/test/test_table.py`

**Interfaces:**
- Produces (`pose6d_grasp_tables.table`):
  - `SCHEMA = "posemarker.grasp_asset/1"`, `OBJECT_ID: re.Pattern`, `UNIT_SCALE = {"m": 1.0, "cm": 0.01, "mm": 0.001}`, `MODEL_KEYS`
  - `class GraspTable(grasps: dict[str, np.ndarray], meta: dict)` with `__len__()` and `passing_order() -> np.ndarray`
  - `write_json(path, value)`, `read_json(path)`, `mesh_sha256(path) -> str`
  - `write_table(directory, grasps: dict, meta: dict) -> None`, `read_table(directory) -> GraspTable` (raises `ValueError`/`OSError`)
  - `read_model(model_dir) -> dict` (raises `ValueError`/`OSError`)
  - `write_job(model_dir, **fields) -> dict`, `read_job(model_dir) -> dict | None`
  - `promote(model_dir) -> Path` (draft → `tables/<stamp>`, `enabled` symlink swap)
  - `class TableCache` with `get(directory, expected_mesh_sha256: str) -> tuple[GraspTable | None, str | None]`
- Produces (`pose6d_grasp_tables.fixtures`): `box_obj(sx, sy, sz) -> str`, `cylinder_obj(radius, length, segments=48) -> str`, `hand_built_table(poses, *, widths, scores, entry_depths=None, closure_ok=None, mesh_sha256="0"*64) -> tuple[dict, dict]`
- Produces (`pose6d_grasp_tables.posemarker.io`): upstream `GRASP_FIELDS`, `SCHEMA`, `Mesh`, `GraspAsset`, `load_obj`, `load_asset`, `_validate_grasps`

- [ ] **Step 1: Package files**

`src/perception/pose6d_grasp_tables/package.xml`:
```xml
<?xml version="1.0"?>
<?xml-model href="http://download.ros.org/schema/package_format3.xsd" schematypens="http://www.w3.org/2001/XMLSchema"?>
<package format="3">
  <name>pose6d_grasp_tables</name>
  <version>0.1.0</version>
  <description>Per-object parallel-gripper grasp tables (poseMarker format) and their AG2F90-C generator; ROS-free.</description>
  <maintainer email="maintainer@example.com">RealMan maintainers</maintainer>
  <license>BSD-3-Clause</license>

  <buildtool_depend>ament_python</buildtool_depend>

  <exec_depend>python3-numpy</exec_depend>
  <exec_depend>python3-yaml</exec_depend>

  <test_depend>python3-pytest</test_depend>

  <export>
    <build_type>ament_python</build_type>
  </export>
</package>
```

`setup.py`:
```python
from setuptools import find_packages, setup

package_name = "pose6d_grasp_tables"

setup(
    name=package_name,
    version="0.1.0",
    packages=find_packages(exclude=["test"]),
    data_files=[
        ("share/ament_index/resource_index/packages", [f"resource/{package_name}"]),
        (f"share/{package_name}", ["package.xml"]),
    ],
    install_requires=["setuptools"],
    # Same colcon/pytest note as pose6d_perception/setup.py.
    tests_require=["pytest"],
    extras_require={"test": ["pytest"]},
    zip_safe=True,
    maintainer="RealMan maintainers",
    maintainer_email="maintainer@example.com",
    description="Per-object parallel-gripper grasp tables (poseMarker format) and their AG2F90-C generator.",
    license="BSD-3-Clause",
    entry_points={"console_scripts": [
        "pose6d_grasp_tables_job = pose6d_grasp_tables.job:main",
    ]},
)
```

`setup.cfg`:
```ini
[develop]
script_dir=$base/lib/pose6d_grasp_tables
[install]
install_scripts=$base/lib/pose6d_grasp_tables
```

`resource/pose6d_grasp_tables`: empty file. `pose6d_grasp_tables/__init__.py`:
```python
"""Per-object grasp tables for pose6d_perception (see website/docs/development/pose6d-grasp-tables.md)."""
```

- [ ] **Step 2: Vendor poseMarker**

```bash
PM=/private/tmp/claude-501/s/695168601066/scratchpad/ext/poseMarker
DST=src/perception/pose6d_grasp_tables/pose6d_grasp_tables/posemarker
mkdir -p $DST
for f in io.py gripper.py; do
  { echo "# Vendored from github.com/Mafumaful/poseMarker @87d3103 src/posemarker/$f; see VENDORED.md."; cat $PM/src/posemarker/$f; } > $DST/$f
done
```

`posemarker/__init__.py`:
```python
"""Vendored subset of github.com/Mafumaful/poseMarker @87d3103 (src/posemarker); see VENDORED.md."""
```

`posemarker/VENDORED.md`:
```markdown
# Vendored poseMarker

Source: https://github.com/Mafumaful/poseMarker, commit 87d3103, directory `src/posemarker/`.

Copied unchanged except for a one-line header: `io.py` (OBJ reader, `GraspAsset` with `select()` NMS,
`load_asset`, the `grasps.npz` schema and its validation) and `gripper.py` (schematic gripper segments).

Left out: `viz.py` and `cli.py` (need plotly), `cupclass.py` (cup classes, unused here).
The server-side generator package `fbg` (ps-wkc) is not part of the repository and is not vendored;
`pose6d_grasp_tables.generator` replaces it for the AG2F90-C.

To update: copy the two files from a newer commit, keep the header line, update the commit above and run
the package tests.
```

In `config/python/ruff.toml`, add to `extend-exclude`:
```toml
  "src/perception/pose6d_grasp_tables/pose6d_grasp_tables/posemarker",
```

- [ ] **Step 3: Write the failing table tests**

`src/perception/pose6d_grasp_tables/test/test_table.py`:
```python
import os

import numpy as np
import pytest

from pose6d_grasp_tables.fixtures import box_obj, hand_built_table
from pose6d_grasp_tables.posemarker.io import load_asset, load_obj
from pose6d_grasp_tables.table import (OBJECT_ID, TableCache, mesh_sha256, promote, read_job, read_model,
                                       read_table, write_job, write_json, write_table)


def top_grasp(z=0.01):
    pose = np.eye(4)
    pose[2, 3] = z
    return pose


def test_hand_built_table_round_trips_and_poseMarker_loads_it(tmp_path):
    grasps, meta = hand_built_table([top_grasp(), top_grasp(.02)], widths=[.03, .02], scores=[.4, .9],
                                    entry_depths=[.01, .02])
    write_table(tmp_path / "t", grasps, meta)
    table = read_table(tmp_path / "t")
    assert len(table) == 2
    assert table.passing_order().tolist() == [1, 0]
    assert np.allclose(table.grasps["entry_depth_m"], [.01, .02])
    # The vendored poseMarker loader accepts the same files next to a mesh.obj.
    (tmp_path / "t" / "mesh.obj").write_text(box_obj(.04, .04, .04))
    asset = load_asset(tmp_path / "t")
    assert len(asset) == 2 and asset.select(closure_ok=True, top_k=1).tolist() == [1]


def test_hand_built_contacts_follow_the_frame_contract():
    grasps, _ = hand_built_table([top_grasp()], widths=[.03], scores=[1.0])
    T = grasps["T_O_G"][0]
    contact0, contact1 = grasps["contact_points_O"][0]
    assert np.isclose((contact0 - T[:3, 3]) @ T[:3, 1], .015)   # +y points toward contact 0
    assert np.isclose((contact1 - T[:3, 3]) @ T[:3, 1], -.015)
    assert np.allclose(grasps["approach_O"][0], T[:3, 2])


def test_read_table_rejects_a_foreign_schema_and_a_missing_entry_depth(tmp_path):
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[1.0])
    write_table(tmp_path / "a", grasps, meta)
    write_json(tmp_path / "a" / "meta.json", {**meta, "schema": "other/1"})
    with pytest.raises(ValueError, match="schema"):
        read_table(tmp_path / "a")
    del grasps["entry_depth_m"]
    write_table(tmp_path / "b", grasps, meta)
    with pytest.raises(ValueError, match="entry_depth_m"):
        read_table(tmp_path / "b")


def test_write_table_validates_shapes(tmp_path):
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[1.0])
    grasps["score"] = np.array([1.0, 2.0])
    with pytest.raises(ValueError):
        write_table(tmp_path / "t", grasps, meta)


def test_object_id_pattern():
    assert OBJECT_ID.fullmatch("eu_plug_1124")
    for bad in ("", "EU", "a-b", "a" * 49, "../x"):
        assert not OBJECT_ID.fullmatch(bad)


def test_read_model_requires_keys_and_a_positive_scale(tmp_path):
    record = {"object_id": "box", "label": "盒子", "mesh_file": "mesh.obj", "mesh_scale_to_m": 0.001,
              "mesh_sha256": "0" * 64}
    write_json(tmp_path / "model.json", record)
    assert read_model(tmp_path)["label"] == "盒子"
    write_json(tmp_path / "model.json", {**record, "mesh_scale_to_m": 0})
    with pytest.raises(ValueError, match="mesh_scale_to_m"):
        read_model(tmp_path)
    write_json(tmp_path / "model.json", {k: v for k, v in record.items() if k != "mesh_file"})
    with pytest.raises(ValueError, match="mesh_file"):
        read_model(tmp_path)


def test_job_json_merges_fields(tmp_path):
    assert read_job(tmp_path) is None
    write_job(tmp_path, state="running", progress=0.1)
    write_job(tmp_path, progress=0.5, message="m")
    assert read_job(tmp_path) == {"state": "running", "progress": 0.5, "message": "m"}


def test_promote_swaps_the_enabled_symlink_and_keeps_three_copies(tmp_path):
    for score in (.1, .2, .3, .4):
        grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[score])
        write_table(tmp_path / "draft", grasps, meta)
        promote(tmp_path)
    enabled = tmp_path / "enabled"
    assert enabled.is_symlink() and not os.path.isabs(os.readlink(enabled))
    assert np.isclose(read_table(enabled).grasps["score"][0], .4)
    assert len(list((tmp_path / "tables").iterdir())) == 3


def test_promote_refuses_a_broken_draft_and_leaves_enabled_alone(tmp_path):
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[.5])
    write_table(tmp_path / "draft", grasps, meta)
    promote(tmp_path)
    (tmp_path / "draft" / "meta.json").write_text("{")
    with pytest.raises(ValueError):
        promote(tmp_path)
    assert np.isclose(read_table(tmp_path / "enabled").grasps["score"][0], .5)


def test_promote_moves_a_real_enabled_directory_aside(tmp_path):
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[.5])
    write_table(tmp_path / "enabled", grasps, meta)
    write_table(tmp_path / "draft", grasps, meta)
    promote(tmp_path)
    assert (tmp_path / "enabled").is_symlink()
    assert any(p.name.startswith("legacy-") for p in (tmp_path / "tables").iterdir())


def test_table_cache_reloads_on_change_and_checks_the_mesh(tmp_path):
    cache = TableCache()
    assert cache.get(tmp_path / "enabled", "a" * 64) == (None, None)
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[.5], mesh_sha256="a" * 64)
    write_table(tmp_path / "draft", grasps, meta)
    promote(tmp_path)
    table, problem = cache.get(tmp_path / "enabled", "a" * 64)
    assert problem is None and np.isclose(table.grasps["score"][0], .5)
    assert cache.get(tmp_path / "enabled", "a" * 64)[0] is table          # cached
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[.7], mesh_sha256="a" * 64)
    write_table(tmp_path / "draft", grasps, meta)
    promote(tmp_path)
    assert np.isclose(cache.get(tmp_path / "enabled", "a" * 64)[0].grasps["score"][0], .7)
    table, problem = cache.get(tmp_path / "enabled", "b" * 64)
    assert table is None and "网格" in problem
    (tmp_path / "enabled" / "meta.json").write_text("{")
    table, problem = cache.get(tmp_path / "enabled", "a" * 64)
    assert table is None and problem


def test_fixture_meshes_parse(tmp_path):
    path = tmp_path / "box.obj"
    path.write_text(box_obj(.04, .02, .01))
    mesh = load_obj(path)
    assert mesh.vertices.shape == (8, 3) and mesh.faces.shape == (12, 3)
    assert np.allclose(mesh.vertices.max(0) - mesh.vertices.min(0), [.04, .02, .01])
    assert len(mesh_sha256(path)) == 64
```

- [ ] **Step 4: Run to verify they fail**

Run the grasp-tables test command. Expected: collection error, `ModuleNotFoundError: pose6d_grasp_tables.table`.

- [ ] **Step 5: Implement `table.py`**

`src/perception/pose6d_grasp_tables/pose6d_grasp_tables/table.py`:
```python
"""Per-object grasp tables on disk.

One directory per object under the pose6d models root (``/models`` in the containers)::

    <object_id>/model.json        {object_id, label, mesh_file, mesh_scale_to_m, mesh_sha256, created_at}
    <object_id>/job.json          {state: queued|running|done|failed, progress, message, started_at, finished_at}
    <object_id>/draft/            last generated table (grasps.npz + meta.json)
    <object_id>/tables/<stamp>/   enabled copies (newest three kept)
    <object_id>/enabled           relative symlink to tables/<stamp>, swapped atomically by promote()

``grasps.npz`` follows poseMarker ``posemarker.grasp_asset/1`` plus ``entry_depth_m`` (how far the object reaches
back from the grasp centre toward the palm inside the jaw column).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import threading
import uuid

import numpy as np

from .posemarker.io import SCHEMA, _validate_grasps

OBJECT_ID = re.compile(r"[a-z0-9_]{1,48}")
UNIT_SCALE = {"m": 1.0, "cm": 0.01, "mm": 0.001}
MODEL_KEYS = ("object_id", "label", "mesh_file", "mesh_scale_to_m", "mesh_sha256")
TABLE_FILES = ("grasps.npz", "meta.json")
KEEP_ENABLED_COPIES = 3

__all__ = ["SCHEMA", "OBJECT_ID", "UNIT_SCALE", "MODEL_KEYS", "GraspTable", "TableCache", "mesh_sha256",
           "promote", "read_job", "read_json", "read_model", "read_table", "write_job", "write_json",
           "write_table"]


@dataclass(frozen=True)
class GraspTable:
    grasps: dict
    meta: dict

    def __len__(self) -> int:
        return int(len(self.grasps["grasp_id"]))

    def passing_order(self) -> np.ndarray:
        """Indices of closure_ok grasps, highest score first (stable for equal scores)."""
        index = np.flatnonzero(self.grasps["closure_ok"])
        return index[np.argsort(-self.grasps["score"][index], kind="stable")]


def write_json(path, value) -> None:
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def mesh_sha256(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_table(directory, grasps: dict, meta: dict) -> None:
    """Validate against the poseMarker schema, then replace grasps.npz and meta.json (each atomically)."""
    directory = Path(directory)
    arrays = {key: np.asarray(value) for key, value in grasps.items()}
    _validate_grasps(arrays, str(directory))
    if meta.get("schema") != SCHEMA:
        raise ValueError(f"meta.schema must be {SCHEMA}")
    directory.mkdir(parents=True, exist_ok=True)
    tmp = directory / f".grasps.{uuid.uuid4().hex}.npz"
    np.savez_compressed(tmp, **arrays)
    os.replace(tmp, directory / "grasps.npz")
    write_json(directory / "meta.json", meta)


def read_table(directory) -> GraspTable:
    directory = Path(directory)
    meta = read_json(directory / "meta.json")
    if not isinstance(meta, dict) or meta.get("schema") != SCHEMA:
        raise ValueError(f"{directory}: schema {meta.get('schema') if isinstance(meta, dict) else None!r}, "
                         f"expected {SCHEMA!r}")
    with np.load(directory / "grasps.npz", allow_pickle=False) as data:
        grasps = {key: data[key] for key in data.files}
    _validate_grasps(grasps, str(directory))
    entry = grasps.get("entry_depth_m")
    if entry is None or entry.shape != grasps["score"].shape:
        raise ValueError(f"{directory}: grasps.npz lacks entry_depth_m (not made by pose6d_grasp_tables)")
    return GraspTable(grasps=grasps, meta=meta)


def read_model(model_dir) -> dict:
    record = read_json(Path(model_dir) / "model.json")
    if not isinstance(record, dict):
        raise ValueError("model.json must be an object")
    missing = [key for key in MODEL_KEYS if key not in record]
    if missing:
        raise ValueError(f"model.json lacks {', '.join(missing)}")
    if not isinstance(record["object_id"], str) or not OBJECT_ID.fullmatch(record["object_id"]):
        raise ValueError("model.json object_id must match [a-z0-9_]{1,48}")
    scale = record["mesh_scale_to_m"]
    if type(scale) not in (int, float) or not math.isfinite(scale) or scale <= 0:
        raise ValueError("model.json mesh_scale_to_m must be a positive number")
    if not isinstance(record["mesh_file"], str) or "/" in record["mesh_file"] or record["mesh_file"].startswith("."):
        raise ValueError("model.json mesh_file must be a plain file name")
    return record


def read_job(model_dir) -> dict | None:
    try:
        value = read_json(Path(model_dir) / "job.json")
    except (FileNotFoundError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def write_job(model_dir, **fields) -> dict:
    current = read_job(model_dir) or {}
    current.update(fields)
    write_json(Path(model_dir) / "job.json", current)
    return current


def promote(model_dir) -> Path:
    """Enable the draft: copy it to tables/<stamp> and point the ``enabled`` symlink there atomically.

    A reader therefore sees the old table or the new one, never a mix or nothing. Raises ValueError/OSError
    (enabled unchanged) when the draft does not load.
    """
    model_dir = Path(model_dir)
    read_table(model_dir / "draft")
    tables = model_dir / "tables"
    tables.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:8]
    shutil.copytree(model_dir / "draft", tables / stamp)
    enabled = model_dir / "enabled"
    if enabled.is_dir() and not enabled.is_symlink():
        os.replace(enabled, tables / f"legacy-{stamp}")
    link = model_dir / f".enabled.{uuid.uuid4().hex}"
    os.symlink(Path("tables") / stamp, link)
    os.replace(link, enabled)
    copies = sorted(p for p in tables.iterdir() if p.is_dir() and not p.name.startswith("legacy-"))
    for old in copies[:-KEEP_ENABLED_COPIES]:
        shutil.rmtree(old, ignore_errors=True)
    return tables / stamp


class TableCache:
    """Enabled tables by directory, reloaded when the files or the symlink target change (thread-safe)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict = {}

    def get(self, directory, expected_mesh_sha256: str):
        """Return (table, None), (None, problem) or (None, None) when there is no enabled table."""
        directory = Path(directory)
        try:
            stamp = (str(directory.resolve()),) + tuple((directory / name).stat().st_mtime_ns for name in TABLE_FILES)
        except FileNotFoundError:
            return None, None
        key = (str(directory), expected_mesh_sha256)
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None and cached[0] == stamp:
                return cached[1], cached[2]
        try:
            table, problem = read_table(directory), None
            if table.meta.get("mesh_sha256") != expected_mesh_sha256:
                table, problem = None, "网格已变更，需要重新生成并启用抓取表"
        except (OSError, ValueError, KeyError) as error:
            table, problem = None, f"{type(error).__name__}: {error}"
        with self._lock:
            self._entries[key] = (stamp, table, problem)
        return table, problem
```

- [ ] **Step 6: Implement `fixtures.py`**

`src/perception/pose6d_grasp_tables/pose6d_grasp_tables/fixtures.py`:
```python
"""Test helpers shared by pose6d_grasp_tables, pose6d_perception and realman_web_control tests."""

from __future__ import annotations

import math

import numpy as np

from .posemarker.io import SCHEMA


def _obj(vertices, faces) -> str:
    lines = [f"v {x:.9g} {y:.9g} {z:.9g}" for x, y, z in vertices]
    lines += ["f " + " ".join(str(i + 1) for i in face) for face in faces]
    return "\n".join(lines) + "\n"


def box_obj(sx: float, sy: float, sz: float) -> str:
    """Closed axis-aligned box centred on the origin, outward-facing quads (OBJ text)."""
    vertices = [(x, y, z) for x in (-sx / 2, sx / 2) for y in (-sy / 2, sy / 2) for z in (-sz / 2, sz / 2)]
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return _obj(vertices, quads)


def cylinder_obj(radius: float, length: float, segments: int = 48) -> str:
    """Closed cylinder along z, centred on the origin, outward-facing triangles (OBJ text)."""
    ring = [(radius * math.cos(2 * math.pi * k / segments), radius * math.sin(2 * math.pi * k / segments))
            for k in range(segments)]
    vertices = [(x, y, -length / 2) for x, y in ring] + [(x, y, length / 2) for x, y in ring]
    bottom, top = 2 * segments, 2 * segments + 1
    vertices += [(0.0, 0.0, -length / 2), (0.0, 0.0, length / 2)]
    faces = []
    for k in range(segments):
        n = (k + 1) % segments
        faces += [(k, n, segments + n), (k, segments + n, segments + k)]
        faces += [(top, segments + k, segments + n), (bottom, n, k)]
    return _obj(vertices, faces)


def hand_built_table(poses, *, widths, scores, entry_depths=None, closure_ok=None, mesh_sha256="0" * 64):
    """(grasps, meta) for a table whose grasps are given as T_O_G poses; contacts at ±width/2 along +y."""
    T = np.asarray(poses, dtype=np.float64).reshape(-1, 4, 4)
    n = len(T)
    widths = np.asarray(widths, dtype=np.float64).reshape(n)
    y, centre = T[:, :3, 1], T[:, :3, 3]
    ok = np.ones(n, bool) if closure_ok is None else np.asarray(closure_ok, bool).reshape(n)
    grasps = {
        "grasp_id": np.arange(n, dtype=np.int64),
        "T_O_G": T,
        "contact_points_O": np.stack([centre + .5 * widths[:, None] * y, centre - .5 * widths[:, None] * y], axis=1),
        "contact_normals_O": np.stack([y, -y], axis=1),
        "approach_O": T[:, :3, 2].copy(),
        "contact_width_m": widths,
        "pregrasp_opening_m": widths + 0.01,
        "pad_offset_m": np.zeros(n),
        "approach_angle_from_down_deg": np.degrees(np.arccos(np.clip(-T[:, 2, 2], -1, 1))),
        "antipodal_margin": np.ones(n),
        "pad_edge_margin_m": np.full(n, 0.0115),
        "score": np.asarray(scores, dtype=np.float64).reshape(n),
        "closure_ok": ok,
        "stage": np.array(["antipodal"] * n, dtype="<U16"),
        "reject_reason": np.array(["" if good else "finger_overlaps_object_when_open" for good in ok], dtype="<U40"),
        "entry_depth_m": np.zeros(n) if entry_depths is None else np.asarray(entry_depths, dtype=np.float64).reshape(n),
    }
    meta = {"schema": SCHEMA, "units": "m", "mesh_sha256": mesh_sha256,
            "counts": {"passing": int(ok.sum()), "rejected": int((~ok).sum()), "rejected_by": {}}}
    return grasps, meta
```

- [ ] **Step 7: Run the tests**

Run the grasp-tables test command. Expected: all pass. Also `$VENV/bin/ruff check --config config/python/ruff.toml src/perception/pose6d_grasp_tables` → no findings.

- [ ] **Step 8: Commit**

```bash
git add src/perception/pose6d_grasp_tables config/python/ruff.toml
git commit -m "feat(pose6d): grasp table package with vendored poseMarker loader

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: AG2F90-C gripper model and the antipodal generator

**Files:**
- Create: `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/gripper_model.py`, `generator.py`
- Test: `src/perception/pose6d_grasp_tables/test/test_generator.py`

**Interfaces:**
- Consumes: `posemarker.io.GraspAsset`, `Mesh`, `GRASP_FIELDS`; `fixtures.box_obj`, `cylinder_obj`
- Produces (`gripper_model`): `GripperModel(max_opening_m, finger_thickness_m, clearance_m, pad_width_m=0.023, pad_length_m=0.060, palm_face_m=0.123, palm_back_m=0.250, palm_half_m=0.0375)`, `.max_width_m`, `GripperModel.from_config(gripper: dict)`, `.classify(points_G (K,N,3), widths (K,), openings (K,)) -> (reasons (K,) str, entry_depth (K,))`
- Produces (`generator`): `MeshError(ValueError)`, `GeneratorParams` (fields below) with `from_config(section)`, `prepare_mesh(vertices, faces) -> (vertices, faces, caveats)`, `generate(vertices_m, faces, gripper, params, progress=None) -> (grasps: dict, report: dict)`; `report = {"pairs": {...}, "passing": int, "rejected": int, "rejected_by": {...}, "caveats": [...]}`

- [ ] **Step 1: Write the failing generator tests**

`src/perception/pose6d_grasp_tables/test/test_generator.py`:
```python
import math

import numpy as np
import pytest

from pose6d_grasp_tables.fixtures import box_obj, cylinder_obj
from pose6d_grasp_tables.generator import GeneratorParams, MeshError, generate, prepare_mesh
from pose6d_grasp_tables.gripper_model import GripperModel
from pose6d_grasp_tables.posemarker.io import GRASP_FIELDS, load_obj

GRIPPER = GripperModel.from_config({"max_opening_m": .09, "finger_thickness_m": .012, "clearance_m": .005})
FAST = GeneratorParams(n_samples=600, n_dense=4000, max_pairs=200, approach_steps=6)


def mesh(tmp_path, text, name="m.obj"):
    path = tmp_path / name
    path.write_text(text)
    loaded = load_obj(path)
    return loaded.vertices, loaded.faces


def passing(grasps):
    return np.flatnonzero(grasps["closure_ok"])


def test_gripper_from_config_and_width_limit():
    assert math.isclose(GRIPPER.max_width_m, .08)
    with pytest.raises(ValueError, match="max_opening_m"):
        GripperModel.from_config({"finger_thickness_m": .012})


def test_classify_finds_finger_palm_and_closing_overlaps():
    widths, openings = np.array([.03] * 4), np.array([.04] * 4)
    points = np.zeros((4, 1, 3))
    points[0, 0] = [0, 0, 0]              # between the pads: fine
    points[1, 0] = [0, .025, 0]           # inside the open finger (inner face at .02, outer .032)
    points[2, 0] = [0, 0, -.2]            # inside the palm
    points[3, 0] = [0, .018, .01]         # between contact (.015) and open jaw (.02) on the pad
    reasons, entry = GRIPPER.classify(points, widths, openings)
    assert reasons.tolist() == ["", "finger_overlaps_object_when_open", "palm_object_clearance", "closing_blocked"]
    assert np.isclose(entry[0], 0.0) and np.isclose(entry[2], .2)   # the palm point is also inside the jaw column
    entry_points = np.array([[[0, 0, -.012], [0, .001, .02]]])
    _, depth = GRIPPER.classify(entry_points, np.array([.03]), np.array([.04]))
    assert np.isclose(depth[0], .012)


def test_params_from_config_ignore_runtime_keys_and_validate():
    params = GeneratorParams.from_config({"n_samples": 100, "friction_mu": .4, "table_check_limit": 20})
    assert params.n_samples == 100 and math.isclose(params.friction_mu, .4)
    with pytest.raises(ValueError, match="n_samples"):
        GeneratorParams.from_config({"n_samples": 0})
    with pytest.raises(ValueError, match="friction_mu"):
        GeneratorParams.from_config({"friction_mu": "x"})


def test_prepare_mesh_flips_inverted_meshes_and_checks_size(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.04, .04, .04))
    _, fixed, caveats = prepare_mesh(vertices, faces[:, [0, 2, 1]])
    assert np.array_equal(fixed, faces) and caveats == []
    with pytest.raises(MeshError, match="5"):
        prepare_mesh(vertices * 100, faces)          # 6.9 m diagonal
    _, _, caveats = prepare_mesh(vertices, faces[:-1])
    assert any("封闭" in c for c in caveats)


def test_cube_grasps_close_along_face_normals_at_the_cube_width(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.04, .04, .04))
    grasps, report = generate(vertices, faces, GRIPPER, FAST)
    ok = passing(grasps)
    assert report["passing"] == len(ok) > 0
    assert np.allclose(grasps["contact_width_m"][ok], .04, atol=1e-6)
    axes = np.abs(grasps["T_O_G"][ok][:, :3, 1])
    assert np.all(axes.max(axis=1) > .999)          # closing axis along a face normal
    for key in GRASP_FIELDS:
        assert key in grasps
    assert np.all(grasps["score"][ok] > 0) and np.all(grasps["score"] <= 1)


def test_frame_contract_holds_for_every_grasp(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.03, .05, .02))
    grasps, _ = generate(vertices, faces, GRIPPER, FAST)
    T = grasps["T_O_G"]
    R = T[:, :3, :3]
    assert np.allclose(R @ R.transpose(0, 2, 1), np.eye(3), atol=1e-9)
    assert np.allclose(np.linalg.det(R), 1)
    half = .5 * grasps["contact_width_m"]
    to_contact0 = np.einsum("ij,ij->i", grasps["contact_points_O"][:, 0] - T[:, :3, 3], T[:, :3, 1])
    assert np.allclose(to_contact0, half, atol=1e-6)
    assert np.allclose(grasps["approach_O"], T[:, :3, 2])
    # both jaw rolls are present: for each passing grasp the y-flipped twin exists
    ok = passing(grasps)
    assert len(ok) >= 2


def test_cylinder_is_grasped_across_the_diameter_only(tmp_path):
    vertices, faces = mesh(tmp_path, cylinder_obj(.015, .1))
    grasps, report = generate(vertices, faces, GRIPPER, FAST)
    ok = passing(grasps)
    assert len(ok) > 0
    assert np.all(np.abs(grasps["T_O_G"][ok][:, 2, 1]) < .1)        # closing axis perpendicular to z
    assert np.all(grasps["contact_width_m"][ok] < .031)
    assert report["pairs"]["width_out_of_range"] > 0                  # the 100 mm axial pairs


def test_object_wider_than_the_gripper_has_no_passing_grasp(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.12, .12, .12))
    grasps, report = generate(vertices, faces, GRIPPER, FAST)
    assert report["passing"] == 0 and len(passing(grasps)) == 0
    assert report["pairs"]["width_out_of_range"] > 0


def test_generation_is_reproducible(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.04, .03, .02))
    first, _ = generate(vertices, faces, GRIPPER, FAST)
    second, _ = generate(vertices, faces, GRIPPER, FAST)
    assert np.array_equal(first["T_O_G"], second["T_O_G"])


def test_progress_is_reported_in_order(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.04, .04, .04))
    seen = []
    generate(vertices, faces, GRIPPER, FAST, progress=lambda fraction, message: seen.append(fraction))
    assert seen == sorted(seen) and seen[0] == 0.0 and seen[-1] == 1.0
```

- [ ] **Step 2: Run to verify they fail**

Run the grasp-tables test command. Expected: `ModuleNotFoundError: pose6d_grasp_tables.generator`.

- [ ] **Step 3: Implement `gripper_model.py`**

`src/perception/pose6d_grasp_tables/pose6d_grasp_tables/gripper_model.py`:
```python
"""Changingtek AG2F90-C as boxes in the grasp frame G (+y closing, +z approach, origin between the pads).

Dimensions measured once from the vendored URDF meshes (src/rm65_description/meshes/ctag2f90c):
Left_Pad_Link.STL bounding box 23 x 60 x 8.5 mm -> pad 23 mm wide (G x) and 60 mm long (G z, centred on the
contact); base_link.STL 74.8 x 75 x 127 mm -> palm half-size 37.5 mm. tcpgrip sits 0.25 m in front of the
flange (config/ros/realman_coordinates.yaml) and the base body ends 0.127 m in front of it, so the palm face is
0.25 - 0.127 = 0.123 m behind the grasp centre and the palm reaches back to 0.25 m. Opening, finger thickness
and clearance come from config/ros/pose6d_perception.yaml ``gripper:``.

The fingers are modelled as straight 23 mm x finger_thickness slabs from the palm face to the pad tip, outside
the open jaw; the linkage's real shape is ignored.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

CONTACT_TOLERANCE_M = 0.0005


@dataclass(frozen=True)
class GripperModel:
    max_opening_m: float
    finger_thickness_m: float
    clearance_m: float
    pad_width_m: float = 0.023
    pad_length_m: float = 0.060
    palm_face_m: float = 0.123
    palm_back_m: float = 0.250
    palm_half_m: float = 0.0375

    @property
    def max_width_m(self) -> float:
        """Widest object the jaws take with clearance on both sides."""
        return self.max_opening_m - 2 * self.clearance_m

    @classmethod
    def from_config(cls, gripper: dict | None) -> "GripperModel":
        gripper = gripper or {}
        values = {}
        for key in ("max_opening_m", "finger_thickness_m"):
            value = gripper.get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"gripper.{key} must be a positive finite number")
            values[key] = float(value)
        clearance = gripper.get("clearance_m", 0.0)
        if type(clearance) not in (int, float) or not math.isfinite(clearance) or clearance < 0:
            raise ValueError("gripper.clearance_m must be finite and non-negative")
        values["clearance_m"] = float(clearance)
        return cls(**values)

    def classify(self, points_G: np.ndarray, widths: np.ndarray, openings: np.ndarray):
        """Per grasp k: the collision reason ('' when clear) and the entry depth.

        ``points_G`` (K, N, 3) are object surface points in each grasp's G frame; ``widths`` the contact widths and
        ``openings`` the open jaw gaps. The entry depth is how far object points reach back (toward -z) inside the
        jaw column |x| <= pad/2, |y| <= opening/2; 0 when nothing is behind the grasp centre.
        """
        x, y, z = points_G[..., 0], points_G[..., 1], points_G[..., 2]
        ax, ay = np.abs(x), np.abs(y)
        inner = 0.5 * np.asarray(openings, dtype=np.float64)[:, None]
        half_width = 0.5 * np.asarray(widths, dtype=np.float64)[:, None]
        in_pad_x = ax <= 0.5 * self.pad_width_m
        closing = (in_pad_x & (np.abs(z) <= 0.5 * self.pad_length_m)
                   & (ay > half_width + CONTACT_TOLERANCE_M) & (ay < inner))
        finger = (in_pad_x & (z >= -self.palm_face_m) & (z <= 0.5 * self.pad_length_m)
                  & (ay >= inner) & (ay <= inner + self.finger_thickness_m))
        palm = ((ax <= self.palm_half_m) & (ay <= self.palm_half_m)
                & (z <= -self.palm_face_m) & (z >= -self.palm_back_m))
        reasons = np.full(len(points_G), "", dtype="<U40")
        reasons[closing.any(axis=1)] = "closing_blocked"
        reasons[finger.any(axis=1)] = "finger_overlaps_object_when_open"
        reasons[palm.any(axis=1)] = "palm_object_clearance"
        column = in_pad_x & (ay <= inner) & (z <= 0)
        entry = np.where(column, -z, 0.0).max(axis=1)
        return reasons, entry
```

- [ ] **Step 4: Implement `generator.py`**

`src/perception/pose6d_grasp_tables/pose6d_grasp_tables/generator.py`:
```python
"""Antipodal grasp generator for the AG2F90-C parallel gripper (pure numpy).

In the object frame O, metres: check and orient the mesh, sample its surface, pair every sample with the
surface straight through the body (ray along the inward normal), keep pairs inside the friction cone and the
gripper's width range, de-duplicate pairs, enumerate approach directions around each closing axis, reject jaw
and palm overlaps against a dense surface sample, score, de-duplicate with the vendored poseMarker NMS and return
poseMarker grasps.npz arrays plus ``entry_depth_m``. Both jaw rolls (+y toward either contact) are emitted.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
import math
from pathlib import Path

import numpy as np

from .gripper_model import GripperModel
from .posemarker.io import GRASP_FIELDS, GraspAsset, Mesh

STAGE = "antipodal"
REASONS = ("closing_blocked", "finger_overlaps_object_when_open", "palm_object_clearance")
PAIR_NMS_DISTANCE_M = 0.002
PAIR_NMS_ANGLE_DEG = 10.0


class MeshError(ValueError):
    """The mesh cannot be used; the message is shown to the operator."""


@dataclass(frozen=True)
class GeneratorParams:
    n_samples: int = 4000
    n_dense: int = 30000
    max_pairs: int = 800
    approach_steps: int = 12
    min_width_m: float = 0.002
    friction_mu: float = 0.5
    max_grasps: int = 500
    max_rejected: int = 1000
    nms_distance_m: float = 0.005
    nms_angle_deg: float = 10.0
    seed: int = 0

    @classmethod
    def from_config(cls, section: dict | None) -> "GeneratorParams":
        """Read the generator keys of config ``grasp_tables:``; other keys (table_check_limit) are ignored."""
        values = {}
        for field in fields(cls):
            if field.name not in (section or {}):
                continue
            value, default = section[field.name], field.default
            if isinstance(default, int):
                low = 0 if field.name == "seed" else 1
                if type(value) is not int or value < low:
                    raise ValueError(f"grasp_tables.{field.name} must be an integer >= {low}")
            else:
                if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                    raise ValueError(f"grasp_tables.{field.name} must be a positive number")
                value = float(value)
            values[field.name] = value
        return cls(**values)


def prepare_mesh(vertices, faces):
    """Return (vertices, outward faces, caveats); raise MeshError for unusable meshes."""
    v = np.asarray(vertices, dtype=np.float64)
    f = np.asarray(faces, dtype=np.int64)
    if v.ndim != 2 or v.shape[1] != 3 or not np.isfinite(v).all():
        raise MeshError("顶点坐标无效")
    if f.ndim != 2 or f.shape[1] != 3 or len(f) < 4:
        raise MeshError("网格至少需要 4 个三角面")
    tri = v[f]
    area2 = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    f = f[area2 > 1e-12]
    if len(f) < 4:
        raise MeshError("有效三角面少于 4 个")
    used = v[np.unique(f)]
    diagonal = float(np.linalg.norm(used.max(axis=0) - used.min(axis=0)))
    if not 0.005 <= diagonal <= 0.5:
        raise MeshError(f"包围盒对角线 {diagonal * 1000:.1f} mm 不在 5–500 mm 范围内，请检查单位")
    caveats = []
    edges = np.sort(np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
    _, counts = np.unique(edges, axis=0, return_counts=True)
    if np.any(counts != 2):
        caveats.append("网格不封闭：部分接触点可能找不到对侧")
    tri = v[f]
    volume = float(np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum() / 6)
    if abs(volume) < 1e-12:
        caveats.append("网格体积为零：无法确定法线朝外")
    elif volume < 0:
        f = f[:, [0, 2, 1]]
    return v, f, caveats


def sample_surface(vertices, faces, count, rng):
    """Area-weighted points with their face normals."""
    tri = vertices[faces]
    cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area2 = np.linalg.norm(cross, axis=1)
    index = rng.choice(len(faces), size=count, p=area2 / area2.sum())
    r1, r2 = rng.random(count), rng.random(count)
    s = np.sqrt(r1)
    points = ((1 - s)[:, None] * tri[index, 0] + (s * (1 - r2))[:, None] * tri[index, 1]
              + (s * r2)[:, None] * tri[index, 2])
    return points, cross[index] / area2[index, None]


def first_hits(origins, directions, triangles, t_min=5e-4, progress=None):
    """Möller–Trumbore: distance to and index of the first triangle hit beyond t_min (inf / -1 on a miss)."""
    v0 = triangles[:, 0]
    e1, e2 = triangles[:, 1] - v0, triangles[:, 2] - v0
    n = len(origins)
    best_t, best_face = np.full(n, np.inf), np.full(n, -1, dtype=np.int64)
    chunk = max(1, 1_000_000 // max(1, len(triangles)))
    for start in range(0, n, chunk):
        stop = min(n, start + chunk)
        d, o = directions[start:stop, None, :], origins[start:stop, None, :]
        pvec = np.cross(d, e2[None])
        det = (pvec * e1[None]).sum(-1)
        valid = np.abs(det) > 1e-14
        inv = np.divide(1.0, det, out=np.zeros_like(det), where=valid)
        tvec = o - v0[None]
        u = (tvec * pvec).sum(-1) * inv
        qvec = np.cross(tvec, e1[None])
        v = (d * qvec).sum(-1) * inv
        t = (e2[None] * qvec).sum(-1) * inv
        hit = valid & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (t > t_min)
        t = np.where(hit, t, np.inf)
        j = np.argmin(t, axis=1)
        nearest = t[np.arange(stop - start), j]
        best_t[start:stop] = nearest
        best_face[start:stop] = np.where(np.isfinite(nearest), j, -1)
        if progress:
            progress(stop / n)
    return best_t, best_face


def antipodal_pairs(vertices, faces, points, normals, gripper, params, progress=None):
    tri = vertices[faces]
    cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    face_normals = cross / np.linalg.norm(cross, axis=1, keepdims=True)
    t, face = first_hits(points, -normals, tri, progress=progress)
    hit = np.isfinite(t)
    t, face = np.where(hit, t, 0.0), np.where(hit, face, 0)
    q = points - normals * t[:, None]
    n_q = face_normals[face]
    # The closing axis is the sample normal itself (q lies straight through), so p always sits on its cone axis.
    friction = np.minimum(1.0, -(n_q * normals).sum(axis=1))
    cos_limit = math.cos(math.atan(params.friction_mu))
    width_ok = (t >= params.min_width_m) & (t <= gripper.max_width_m)
    friction_ok = friction >= cos_limit
    counts = {"samples": int(len(points)), "no_opposite_surface": int(np.count_nonzero(~hit)),
              "width_out_of_range": int(np.count_nonzero(hit & ~width_ok)),
              "friction_cone": int(np.count_nonzero(hit & width_ok & ~friction_ok))}
    ok = hit & width_ok & friction_ok
    return {"p": points[ok], "q": q[ok], "n_p": normals[ok], "n_q": n_q[ok], "axis": normals[ok],
            "width": t[ok], "friction": friction[ok]}, counts


def _dedupe_pairs(mid, axis, order, cap):
    cos_angle = math.cos(math.radians(PAIR_NMS_ANGLE_DEG))
    keep = []
    for i in order:
        if keep:
            k = np.asarray(keep)
            far = np.linalg.norm(mid[k] - mid[i], axis=1) >= PAIR_NMS_DISTANCE_M
            turned = np.abs(axis[k] @ axis[i]) <= cos_angle
            if not np.all(far | turned):
                continue
        keep.append(i)
        if len(keep) >= cap:
            break
    return np.asarray(keep, dtype=np.int64)


def approach_frames(axis, steps):
    """(P, steps, 3, 3) rotations [x y z] with y = axis and z turning around it; x = y x z."""
    reference = np.eye(3)[np.argmin(np.abs(axis), axis=1)]
    a = reference - (reference * axis).sum(1, keepdims=True) * axis
    a /= np.linalg.norm(a, axis=1, keepdims=True)
    b = np.cross(axis, a)
    angles = 2 * np.pi * np.arange(steps) / steps
    z = np.cos(angles)[None, :, None] * a[:, None, :] + np.sin(angles)[None, :, None] * b[:, None, :]
    y = np.broadcast_to(axis[:, None, :], z.shape)
    return np.stack([np.cross(y, z), y, z], axis=-1)


def _empty():
    grasps = {key: np.zeros((0, *tail), dtype={"i": np.int64, "f": np.float64, "b": bool, "U": "<U40"}[kind])
              for key, (tail, kind) in GRASP_FIELDS.items()}
    grasps["entry_depth_m"] = np.zeros(0)
    return grasps


def generate(vertices_m, faces, gripper: GripperModel, params: GeneratorParams, progress=None):
    """Return (grasps.npz arrays, report) for a mesh already scaled to metres."""
    report_progress = progress or (lambda fraction, message: None)
    vertices, faces, caveats = prepare_mesh(vertices_m, faces)
    rng = np.random.default_rng(params.seed)
    report_progress(0.0, "采样表面")
    points, normals = sample_surface(vertices, faces, params.n_samples, rng)
    dense, _ = sample_surface(vertices, faces, params.n_dense, rng)
    pairs, pair_counts = antipodal_pairs(vertices, faces, points, normals, gripper, params,
                                         lambda f: report_progress(0.05 + 0.5 * f, "寻找对侧接触点"))
    mid = 0.5 * (pairs["p"] + pairs["q"])
    keep = _dedupe_pairs(mid, pairs["axis"], np.argsort(-pairs["friction"], kind="stable"), params.max_pairs)
    pair_counts["kept"] = int(len(keep))
    report = {"pairs": pair_counts, "passing": 0, "rejected": 0, "rejected_by": {}, "caveats": caveats}
    if len(keep) == 0:
        report_progress(1.0, "完成")
        return _empty(), report
    pairs = {key: value[keep] for key, value in pairs.items()}
    mid = mid[keep]
    steps = params.approach_steps
    R = approach_frames(pairs["axis"], steps).reshape(-1, 3, 3)
    centre = np.repeat(mid, steps, axis=0)
    width = np.repeat(pairs["width"], steps)
    opening = np.minimum(width + 2 * gripper.clearance_m, gripper.max_opening_m)
    reasons = np.empty(len(R), dtype="<U40")
    entry = np.empty(len(R))
    chunk = max(1, 2_000_000 // len(dense))
    for start in range(0, len(R), chunk):
        stop = min(len(R), start + chunk)
        local = (dense[None, :, :] - centre[start:stop, None, :]) @ R[start:stop]
        reasons[start:stop], entry[start:stop] = gripper.classify(local, width[start:stop], opening[start:stop])
        report_progress(0.55 + 0.35 * stop / len(R), "检查夹爪碰撞")

    def rep(name):
        return np.repeat(pairs[name], steps, axis=0)

    p, q, n_p, n_q, friction = rep("p"), rep("q"), rep("n_p"), rep("n_q"), rep("friction")
    flipped = R.copy()
    flipped[:, :, :2] *= -1                      # roll 180 deg about z: +y toward q
    T = np.tile(np.eye(4), (2 * len(R), 1, 1))
    T[:, :3, :3] = np.concatenate([R, flipped])
    T[:, :3, 3] = np.concatenate([centre, centre])
    cos_limit = math.cos(math.atan(params.friction_mu))
    friction_margin = np.clip((friction - cos_limit) / (1 - cos_limit), 0, 1)
    span = gripper.max_width_m - params.min_width_m
    width_margin = np.clip(np.minimum(width - params.min_width_m, gripper.max_width_m - width) / (0.5 * span), 0, 1)
    palm_margin = np.clip(1 - entry / gripper.palm_face_m, 0, 1)
    score = 0.5 * friction_margin + 0.3 * width_margin + 0.2 * palm_margin

    def both(value):
        return np.concatenate([value, value])

    approach = T[:, :3, 2]
    grasps = {
        "grasp_id": np.arange(len(T), dtype=np.int64),
        "T_O_G": T,
        "contact_points_O": np.concatenate([np.stack([p, q], 1), np.stack([q, p], 1)]),
        "contact_normals_O": np.concatenate([np.stack([n_p, n_q], 1), np.stack([n_q, n_p], 1)]),
        "approach_O": approach.copy(),
        "contact_width_m": both(width),
        "pregrasp_opening_m": both(opening),
        "pad_offset_m": np.zeros(len(T)),
        "approach_angle_from_down_deg": np.degrees(np.arccos(np.clip(-approach[:, 2], -1, 1))),
        "antipodal_margin": both(friction_margin),
        "pad_edge_margin_m": np.full(len(T), 0.5 * gripper.pad_width_m),
        "score": both(score),
        "closure_ok": both(reasons == ""),
        "stage": np.full(len(T), STAGE, dtype="<U16"),
        "reject_reason": both(reasons),
        "entry_depth_m": both(entry),
    }
    asset = GraspAsset(name="", root=Path("."), mesh=Mesh(vertices, faces), collision=None, grasps=grasps, meta={})
    kept = asset.select(closure_ok=True, top_k=params.max_grasps, diverse=True,
                        min_dist_m=params.nms_distance_m, min_angle_deg=params.nms_angle_deg)
    rejected = np.flatnonzero(~grasps["closure_ok"])
    rejected = rejected[np.argsort(-grasps["score"][rejected], kind="stable")][:params.max_rejected]
    order = np.concatenate([kept, rejected]).astype(np.int64)
    result = {key: value[order] for key, value in grasps.items()}
    result["grasp_id"] = np.arange(len(order), dtype=np.int64)
    report.update(passing=int(len(kept)), rejected=int(len(rejected)),
                  rejected_by={reason: int(np.count_nonzero(reasons == reason)) * 2 for reason in REASONS
                               if np.any(reasons == reason)})
    report_progress(1.0, "完成")
    return result, report
```

- [ ] **Step 5: Run the tests**

Run the grasp-tables test command. Expected: all pass. If `test_cube…` fails on the axis assertion, print `axes.max(axis=1).min()` and check `approach_frames`/`flipped` before touching tolerances.

- [ ] **Step 6: Time it on the eu_plug mesh**

```bash
cd src/perception/pose6d_grasp_tables
PYTHONPATH=. $VENV/bin/python - <<'EOF'
import time
from pose6d_grasp_tables.generator import GeneratorParams, generate
from pose6d_grasp_tables.gripper_model import GripperModel
from pose6d_grasp_tables.posemarker.io import load_obj
m = load_obj("/private/tmp/claude-501/s/695168601066/scratchpad/screen/eu_plug_1124/eu-plug-1124mtl.obj")
g = GripperModel.from_config({"max_opening_m": .09, "finger_thickness_m": .012, "clearance_m": .005})
t = time.time(); grasps, report = generate(m.vertices, m.faces, g, GeneratorParams()); dt = time.time() - t
print(len(m.faces), "faces", round(dt, 1), "s", report["passing"], "passing", report["pairs"], report["rejected_by"], report["caveats"])
print("max width", grasps["contact_width_m"][grasps["closure_ok"]].max())
EOF
cd -
```
Expected: `passing` ≥ 1, max width ≤ 0.080, runtime well under 60 s on the Mac. Note the numbers for the PR description.

- [ ] **Step 7: Commit**

```bash
git add src/perception/pose6d_grasp_tables
git commit -m "feat(pose6d): antipodal AG2F90-C grasp table generator

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Generation job and the `grasp_tables` config section

**Files:**
- Create: `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/job.py`
- Modify: `config/ros/pose6d_perception.yaml` (new `grasp_tables:` section after `gripper:`)
- Test: `src/perception/pose6d_grasp_tables/test/test_job.py`

**Interfaces:**
- Consumes: `table.read_model/write_job/write_table/mesh_sha256`, `generator.generate/GeneratorParams/MeshError`, `GripperModel.from_config`, `posemarker.io.load_obj`
- Produces: `job.run(model_dir, config_file) -> dict` (final job record), `job.main(argv=None) -> int` (0 done, 1 failed); job.json states `running` → `done|failed` with `progress`, `message`, `started_at`, `finished_at`, `counts` (done only)

- [ ] **Step 1: Add the config section**

In `config/ros/pose6d_perception.yaml`, after the `gripper:` block:
```yaml
# Grasp tables generated on :8765/pose6d.html (pose6d_grasp_tables.job) and used by detection when an
# object's table is enabled. Generator keys (n_samples ... seed) take effect at the next generation; detection
# reads table_check_limit at node start.
grasp_tables:
  table_check_limit: 20        # grasps per instance that go through the depth corridor and IK, best score first
  n_samples: 4000              # surface samples paired through the body
  n_dense: 30000               # surface samples for the gripper collision check
  max_pairs: 800               # contact pairs kept after de-duplication (x approach_steps x 2 rolls)
  approach_steps: 12           # approach directions around each closing axis (30 deg apart)
  min_width_m: 0.002
  friction_mu: 0.5
  max_grasps: 500              # passing grasps kept after NMS
  max_rejected: 1000           # rejected grasps kept for the preview
  nms_distance_m: 0.005
  nms_angle_deg: 10.0
  seed: 0
```

- [ ] **Step 2: Write the failing job tests**

`src/perception/pose6d_grasp_tables/test/test_job.py`:
```python
import os
from pathlib import Path

import numpy as np
import yaml

from pose6d_grasp_tables.fixtures import box_obj, hand_built_table
from pose6d_grasp_tables.job import main, run
from pose6d_grasp_tables.table import mesh_sha256, read_job, read_table, write_json, write_table

REPO_YAML = Path(__file__).resolve().parents[4] / "config/ros/pose6d_perception.yaml"


def config(tmp_path):
    raw = yaml.safe_load(REPO_YAML.read_text(encoding="utf-8"))
    raw["grasp_tables"].update(n_samples=600, n_dense=4000, max_pairs=200, approach_steps=6)
    path = tmp_path / "pose6d_perception.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return path


def model(tmp_path, size_mm, object_id="box"):
    directory = tmp_path / "models" / object_id
    directory.mkdir(parents=True)
    (directory / "mesh.obj").write_text(box_obj(size_mm, size_mm, size_mm))   # millimetres
    write_json(directory / "model.json", {"object_id": object_id, "label": "盒子", "mesh_file": "mesh.obj",
                                          "mesh_scale_to_m": 0.001, "mesh_sha256": mesh_sha256(directory / "mesh.obj")})
    return directory


def test_repo_config_has_grasp_tables():
    section = yaml.safe_load(REPO_YAML.read_text(encoding="utf-8"))["grasp_tables"]
    assert section["table_check_limit"] == 20 and section["friction_mu"] == 0.5


def test_job_writes_a_draft_and_finishes_done(tmp_path):
    directory = model(tmp_path, 40)
    record = run(directory, config(tmp_path))
    assert record["state"] == "done" and record["progress"] == 1.0
    assert record["counts"]["passing"] > 0
    table = read_table(directory / "draft")
    assert table.meta["object_id"] == "box" and table.meta["mesh_sha256"] == mesh_sha256(directory / "mesh.obj")
    assert np.allclose(table.grasps["contact_width_m"][table.grasps["closure_ok"]], .04, atol=1e-6)
    assert not (directory / "enabled").exists()
    assert read_job(directory)["finished_at"]


def test_job_fails_without_passing_grasps_and_never_touches_enabled(tmp_path):
    directory = model(tmp_path, 120)
    grasps, meta = hand_built_table([np.eye(4)], widths=[.03], scores=[.5])
    write_table(directory / "enabled", grasps, meta)
    before = (directory / "enabled" / "grasps.npz").read_bytes()
    record = run(directory, config(tmp_path))
    assert record["state"] == "failed" and "没有通过筛选的抓取" in record["message"]
    assert not (directory / "draft").exists()
    assert (directory / "enabled" / "grasps.npz").read_bytes() == before


def test_job_fails_when_the_mesh_changed_since_upload(tmp_path):
    directory = model(tmp_path, 40)
    (directory / "mesh.obj").write_text(box_obj(30, 30, 30))
    record = run(directory, config(tmp_path))
    assert record["state"] == "failed" and "sha256" in record["message"]


def test_main_exit_code(tmp_path):
    directory = model(tmp_path, 40)
    assert main([str(directory), "--config", str(config(tmp_path))]) == 0
    assert main([str(tmp_path / "missing"), "--config", str(config(tmp_path))]) == 1
    assert os.path.isfile(directory / "job.json")
```

- [ ] **Step 3: Run to verify they fail**

Run the grasp-tables test command. Expected: `ModuleNotFoundError: pose6d_grasp_tables.job`.

- [ ] **Step 4: Implement `job.py`**

`src/perception/pose6d_grasp_tables/pose6d_grasp_tables/job.py`:
```python
"""Generate one object's draft grasp table: python3 -m pose6d_grasp_tables.job <model_dir> --config <yaml>.

Started by the :8765 web backend. Progress and the result go to <model_dir>/job.json; the table goes to
<model_dir>/draft/. The enabled table is never touched here.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import os
from pathlib import Path
import sys

import yaml

from .generator import GeneratorParams, MeshError, generate
from .gripper_model import GripperModel
from .posemarker.io import load_obj
from .table import SCHEMA, mesh_sha256, read_model, write_job, write_table

PAIR_TEXT = {"no_opposite_surface": "找不到对侧", "width_out_of_range": "宽度超出夹爪", "friction_cone": "超出摩擦锥"}
REASON_TEXT = {"closing_blocked": "夹爪先碰到其他表面", "finger_overlaps_object_when_open": "张开的手指与物体重叠",
               "palm_object_clearance": "掌部碰到物体"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _describe(report: dict) -> str:
    pairs = report["pairs"]
    parts = [f"{text} {pairs[key]}" for key, text in PAIR_TEXT.items() if pairs.get(key)]
    parts += [f"{REASON_TEXT[key]} {count}" for key, count in report["rejected_by"].items()]
    return "，".join(parts) or "没有可用接触对"


def run(model_dir, config_file) -> dict:
    model_dir = Path(model_dir)
    if not model_dir.is_dir():
        raise FileNotFoundError(f"model directory {model_dir} does not exist")
    write_job(model_dir, state="running", progress=0.0, message="读取网格", started_at=_now(), finished_at=None,
              pid=os.getpid())
    try:
        raw = yaml.safe_load(Path(config_file).read_text(encoding="utf-8")) or {}
        gripper = GripperModel.from_config(raw.get("gripper"))
        params = GeneratorParams.from_config(raw.get("grasp_tables"))
        model = read_model(model_dir)
        mesh_path = model_dir / model["mesh_file"]
        digest = mesh_sha256(mesh_path)
        if digest != model["mesh_sha256"]:
            raise MeshError("网格文件与 model.json 记录的 sha256 不一致，请重新上传")
        mesh = load_obj(mesh_path)

        def progress(fraction, message):
            write_job(model_dir, progress=round(0.05 + 0.9 * fraction, 3), message=message)

        grasps, report = generate(mesh.vertices * float(model["mesh_scale_to_m"]), mesh.faces, gripper, params,
                                  progress=progress)
        if report["passing"] == 0:
            raise MeshError("没有通过筛选的抓取：" + _describe(report))
        meta = {
            "schema": SCHEMA, "units": "m",
            "frames": {"O": "object mesh frame scaled to metres",
                       "G": "+y closing toward contact 0, +z approach, origin between the pads"},
            "object_id": model["object_id"], "mesh_file": model["mesh_file"], "mesh_sha256": digest,
            "mesh_scale_to_m": model["mesh_scale_to_m"],
            "gripper": {"name": "Changingtek AG2F90-C", **asdict(gripper)},
            "generator": {"name": "pose6d_grasp_tables.generator", **asdict(params)},
            "counts": {"passing": report["passing"], "rejected": report["rejected"], "pairs": report["pairs"],
                       "rejected_by": report["rejected_by"]},
            "caveats": report["caveats"],
            "extra_fields": {"entry_depth_m": "object depth behind the grasp centre inside the jaw column (m)"},
            "created_at": _now(),
        }
        write_table(model_dir / "draft", grasps, meta)
    except Exception as error:  # the job must always end in a final state the page can show
        return write_job(model_dir, state="failed", message=str(error) or type(error).__name__, finished_at=_now())
    return write_job(model_dir, state="done", progress=1.0, finished_at=_now(),
                     message=f"{report['passing']} 个抓取通过，{report['rejected']} 个淘汰样例",
                     counts=meta["counts"], caveats=report["caveats"])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model_dir")
    parser.add_argument("--config", required=True)
    args = parser.parse_args(argv)
    try:
        record = run(args.model_dir, args.config)
    except OSError as error:
        print(f"pose6d_grasp_tables.job: {error}", file=sys.stderr)
        return 1
    return 0 if record.get("state") == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 5: Run the tests**

Run the grasp-tables test command. Expected: all pass.

- [ ] **Step 6: Run the job on the eu_plug mesh**

```bash
D=$(mktemp -d)/eu_plug_1124 && mkdir -p $D
cp /private/tmp/claude-501/s/695168601066/scratchpad/screen/eu_plug_1124/eu-plug-1124mtl.obj $D/
SHA=$(shasum -a 256 $D/eu-plug-1124mtl.obj | cut -d' ' -f1)
printf '{"object_id":"eu_plug_1124","label":"欧规插头 1124","mesh_file":"eu-plug-1124mtl.obj","mesh_scale_to_m":1.0,"mesh_sha256":"%s"}' $SHA > $D/model.json
(cd src/perception/pose6d_grasp_tables && time PYTHONPATH=. $VENV/bin/python -m pose6d_grasp_tables.job $D --config ../../../config/ros/pose6d_perception.yaml; cat $D/job.json)
```
Expected: exit 0, `state: done`, a non-zero passing count.

- [ ] **Step 7: Commit**

```bash
git add src/perception/pose6d_grasp_tables config/ros/pose6d_perception.yaml
git commit -m "feat(pose6d): grasp table generation job and grasp_tables config

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: pose6d_perception discovers uploaded models and knows their table directory

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/config.py`
- Modify: `src/perception/pose6d_perception/package.xml` (exec_depend `pose6d_grasp_tables`)
- Test: `src/perception/pose6d_perception/test/test_config.py`

**Interfaces:**
- Consumes: `pose6d_grasp_tables.table.read_model`, `generator.GeneratorParams.from_config`
- Produces: every `settings.models[id]` gains `"table_dir": Path` (= `<model_root>/<mesh_dir>/enabled`); uploaded models (`<model_root>/<dir>/model.json`, id not in config) appear in `settings.models` with `annotation=None`, `grasp_enabled=True`; `Settings.grasp_tables: dict` = `{"table_check_limit": int}`; `validate_grasp_tables_config(section) -> dict`

- [ ] **Step 1: Write the failing tests** (append to `test/test_config.py`)

```python
from pose6d_grasp_tables.fixtures import box_obj
from pose6d_grasp_tables.table import mesh_sha256 as table_mesh_sha256, write_json


def write_uploaded(models: Path, object_id="cube", record=None):
    directory = models / object_id
    directory.mkdir(parents=True)
    (directory / "mesh.obj").write_text(box_obj(40, 40, 40))
    write_json(directory / "model.json", record or {
        "object_id": object_id, "label": "方块", "mesh_file": "mesh.obj", "mesh_scale_to_m": 0.001,
        "mesh_sha256": table_mesh_sha256(directory / "mesh.obj")})
    return directory


def test_uploaded_models_are_registered_next_to_configured_ones(tmp_path):
    root, models, _ = config_tree(tmp_path)
    directory = write_uploaded(models)
    settings = load_settings(root, model_root=models)
    cube = settings.models["cube"]
    assert cube["label"] == "方块" and cube["annotation"] is None and cube["grasp_enabled"] is True
    assert np.allclose(np.ptp(cube["vertices_obj"], axis=0), .04)
    assert cube["table_dir"] == directory / "enabled"
    assert settings.models["eu_plug"]["table_dir"] == models / "eu_plug" / "enabled"


def test_config_entry_wins_over_an_uploaded_model_with_the_same_id(tmp_path):
    root, models, _ = config_tree(tmp_path)
    write_json(models / "eu_plug" / "model.json", {"object_id": "eu_plug", "label": "上传", "mesh_file": "mesh.obj",
                                                   "mesh_scale_to_m": 1.0, "mesh_sha256": "0" * 64})
    assert load_settings(root, model_root=models).models["eu_plug"]["label"] == "plug"


def test_a_broken_upload_is_skipped(tmp_path):
    root, models, _ = config_tree(tmp_path)
    directory = models / "broken"
    directory.mkdir()
    (directory / "model.json").write_text("{")
    assert "broken" not in load_settings(root, model_root=models).models


def test_grasp_tables_section_is_validated(tmp_path):
    root, models, _ = config_tree(tmp_path)
    assert load_settings(root, model_root=models).grasp_tables == {"table_check_limit": 20}
    for index, bad in enumerate(({"table_check_limit": 0}, {"table_check_limit": 1.5}, {"n_samples": -1})):
        root2, models2, _ = config_tree(tmp_path / f"case{index}",
                                        mutate=lambda s, bad=bad: s["grasp_tables"].update(bad))
        with pytest.raises(ValueError, match="grasp_tables"):
            load_settings(root2, model_root=models2)
```

Also add `"grasp_tables"` to the key list in `test_repo_config_has_the_documented_sections`.

- [ ] **Step 2: Run to verify they fail**

Run the perception test command. Expected: `KeyError: 'cube'` / `AttributeError: grasp_tables`.

- [ ] **Step 3: Implement**

In `config.py` add imports:
```python
from pose6d_grasp_tables.generator import GeneratorParams
from pose6d_grasp_tables.table import read_model
```

Add `grasp_tables: dict` as the last field of `Settings`.

Add above `_models`:
```python
def validate_grasp_tables_config(section) -> dict:
    """Detection keys of ``grasp_tables:``; the generator keys are checked here too so a typo fails at start."""
    section = dict(section or {})
    limit = section.get("table_check_limit", 20)
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("grasp_tables.table_check_limit must be an integer from 1 through 200")
    GeneratorParams.from_config(section)      # raises "grasp_tables.<key> ..." for bad generator keys
    return {"table_check_limit": limit}


def _uploaded_models(model_root: Path, configured_ids) -> dict:
    """Specs for <model_root>/<dir>/model.json objects that the config does not list (uploaded on :8765)."""
    found = {}
    if not model_root.is_dir():
        return found
    for directory in sorted(path for path in model_root.iterdir() if path.is_dir()):
        if not (directory / "model.json").is_file():
            continue
        try:
            record = read_model(directory)
        except (OSError, ValueError):
            continue  # a half-written or broken upload must not stop the node
        if record["object_id"] in configured_ids or record["object_id"] in found:
            continue
        if not (directory / record["mesh_file"]).is_file():
            continue
        found[record["object_id"]] = {"label": record["label"], "mesh_dir": directory.name,
                                      "mesh_file": record["mesh_file"], "mesh_scale_to_m": record["mesh_scale_to_m"]}
    return found
```

In `_models`, after the non-empty check, replace the loop header so uploaded models are included and add `table_dir`:
```python
    specs = {**_uploaded_models(model_root, set(configured)), **configured}
    models = {}
    for object_id, spec in specs.items():
        ...  # existing body unchanged up to the models[object_id] assignment
        models[object_id] = {"label": spec.get("label", object_id), "annotation": annotation,
                             "vertices_obj": vertices,
                             "grasp_enabled": spec.get("grasp_enabled", True) is True,
                             "model_sha256": hashlib.sha256(mesh_path.read_bytes()).hexdigest(),
                             "table_dir": mesh_dir / "enabled"}
```

In `_profile_settings` pass `grasp_tables=validate_grasp_tables_config(raw.get("grasp_tables"))` to `Settings(...)`.
Check nothing else builds `Settings(...)`: `grep -rn "Settings(" src/perception/pose6d_perception` → only `config.py`.

In `src/perception/pose6d_perception/package.xml` add after `python3-yaml`:
```xml
  <exec_depend>pose6d_grasp_tables</exec_depend>
```

- [ ] **Step 4: Run the tests**

Run the perception test command. Expected: all pass (earlier count + 4).

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): register uploaded models and their enabled grasp table directory

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Screen table grasps against the live scene

**Files:**
- Create: `src/perception/pose6d_perception/pose6d_perception/table_screening.py`
- Test: `src/perception/pose6d_perception/test/test_table_screening.py`

**Interfaces:**
- Consumes: `GraspTable` (`grasps["T_O_G"|"contact_width_m"|"score"|"entry_depth_m"|"grasp_id"]`, `passing_order()`); `geometry.rigid/configured_transform/angle_to_vertical_down_degrees/tcp_targets`; `grasp_screening.validate_*`, `gripper_envelope`, `approach_corridor`, `weighted_joint_travel`, `_discard`; `scoring.assess_prepare_pose`; `grasp_collision.check_grasp_path`; `ik_port.solve_preferred(T_base_camera, T_camera_tcp, T_flange_tcp, q_ref, minimum, maximum, weights) -> dict`
- Produces:
  - `screen_table_grasps(obs, T_camera_object, table, *, motion_config, gripper, collision_config, ik_port, T_flange_tcp, joint_reference_degrees, joint_limits_degrees, selection_config, check_limit, base_frame="base") -> (candidates: list[dict], rejected: list[dict], stats: dict)`
  - candidate keys: same as `screen_gripper_grasps` candidates plus `table_score: float`, `table_index: int`, `source: "table"`; `grasp_id = f"t{grasp_id}"`, `roll_degrees = 0`
  - rejection reasons: `WIDTH_EXCEEDS_GRIPPER`, `DOWN_ANGLE_EXCEEDED`, `PREPARE_WORKSPACE_INVALID` (counted only), `GRASP_PATH_COLLISION`, `GRASP_IK_UNREACHABLE`, `PREPARE_IK_UNREACHABLE`, `GRASP_CHECK_UNAVAILABLE` (per checked grasp), `TABLE_FILTERED` (one `"*"` summary row when nothing passed)
  - `stats = {"grasps_total", "passed_cheap", "rejected_by": {reason: n}, "checked": [{"grasp_id", "T_camera_contact", "status": "candidate"|"rejected", "reason"}]}`
  - `select_table_candidate(candidates) -> dict | None`

- [ ] **Step 1: Write the failing tests**

`src/perception/pose6d_perception/test/test_table_screening.py`:
```python
import numpy as np

from pose6d_grasp_tables.fixtures import hand_built_table
from pose6d_grasp_tables.table import read_table, write_table
from pose6d_perception.grasp_screening import validate_gripper_config, validate_grasp_selection_config
from pose6d_perception.ik import DriverIkPort
from pose6d_perception.table_screening import screen_table_grasps, select_table_candidate

GRIPPER = validate_gripper_config({"max_opening_m": .09, "finger_depth_m": .04, "finger_thickness_m": .012,
                                   "clearance_m": .005, "closing_axis": "y"})
MOTION = {"tool_name": "tcpgrip", "T_grasp_tcp": {"xyz_m": [0, 0, 0], "rpy_rad": [0, 0, 0]},
          "prepare_distance_m": .04, "workspace_m": [[-2, -2, -2], [2, 2, 2]], "collision_margin_m": .001}
COLLISION = {"start_distance_m": .01, "end_distance_m": .1, "depth_tolerance_m": .002, "minimum_cluster_pixels": 3,
             "minimum_observed_fraction": .8, "maximum_roi_pixels": 100000}
# Camera 1 m above the base looking down (camera +Z = base -Z); the object sits 0.5 m in front of the camera
# with its frame aligned to the camera, so object +z is base down.
BASE_CAMERA = np.array([[1., 0, 0, 0], [0, -1., 0, 0], [0, 0, -1., 1.], [0, 0, 0, 1.]])
CAMERA_OBJECT = np.eye(4)
CAMERA_OBJECT[2, 3] = .5


def obs():
    return {"depth_m": np.full((40, 40), .5, np.float32), "K": np.array([[50., 0, 20], [0, 50., 20], [0, 0, 1]]),
            "T_base_camera": BASE_CAMERA.copy()}


def top(z=.01):
    """Approach along object +z (base down), closing along object y, centre z below the camera-facing face."""
    pose = np.eye(4)
    pose[2, 3] = z
    return pose


def side():
    """Approach along object +x: 90 deg from base down."""
    pose = np.eye(4)
    pose[:3, :3] = np.array([[0, 0, 1], [0, 1, 0], [-1, 0, 0]], dtype=float)
    pose[:3, 3] = [-.02, 0, .01]
    return pose


def table(tmp_path, poses, widths, scores, entry):
    grasps, meta = hand_built_table(poses, widths=widths, scores=scores, entry_depths=entry)
    write_table(tmp_path / "t", grasps, meta)
    return read_table(tmp_path / "t")


class CountingIk:
    def __init__(self, answer=(True, 0, [1, 2, 3, 4, 5, 6], "ok")):
        self.calls = 0
        self.answer = answer
        self.port = DriverIkPort(self._solve)

    def _solve(self, position, quaternion, seed):
        self.calls += 1
        return self.answer


def screen(grasp_table, ik, check_limit=20):
    return screen_table_grasps(
        obs(), CAMERA_OBJECT, grasp_table, motion_config=MOTION, gripper=GRIPPER, collision_config=COLLISION,
        ik_port=ik.port, T_flange_tcp=np.eye(4), joint_reference_degrees=[0] * 6,
        joint_limits_degrees=([-178.] * 6, [178.] * 6), selection_config=validate_grasp_selection_config({}),
        check_limit=check_limit, base_frame="r/base_link")


def test_cheap_filters_count_their_reasons_and_the_good_grasp_passes(tmp_path):
    grasp_table = table(tmp_path, [top(), side(), top()], widths=[.085, .02, .02], scores=[.9, .8, .7],
                        entry=[.01, .01, .01])
    candidates, rejected, stats = screen(grasp_table, CountingIk())
    assert stats["grasps_total"] == 3 and stats["passed_cheap"] == 1
    assert stats["rejected_by"] == {"WIDTH_EXCEEDS_GRIPPER": 1, "DOWN_ANGLE_EXCEEDED": 1}
    assert [c["grasp_id"] for c in candidates] == ["t2"] and rejected == []
    assert stats["checked"][0]["status"] == "candidate"


def test_frames_follow_the_table_pose_and_entry_depth(tmp_path):
    grasp_table = table(tmp_path, [top(.012)], widths=[.02], scores=[.9], entry=[.012])
    (best,), _, _ = screen(grasp_table, CountingIk())
    grasp_tcp = np.asarray(best["T_camera_grasp_tcp"])
    assert np.allclose(grasp_tcp, CAMERA_OBJECT @ top(.012))
    contact = np.asarray(best["T_camera_contact"])
    assert np.allclose(contact[:3, 3], [0, 0, .5])                      # entry point on the camera-facing face
    assert np.allclose(contact[:3, :3], grasp_tcp[:3, :3])
    assert np.allclose(np.asarray(best["T_camera_prepare_tcp"])[:3, 3], [0, 0, .46])
    assert np.allclose(best["normal_camera"], [0, 0, -1])
    assert np.allclose(best["closing_direction_camera"], [0, 1, 0])
    assert best["object_width_m"] == .02 and best["table_score"] == .9 and best["roll_degrees"] == 0
    assert best["grasp_ik"]["reachable"] and best["pregrasp_ik"]["reachable"]


def test_checking_stops_after_the_first_pass_when_scores_drop(tmp_path):
    grasp_table = table(tmp_path, [top()] * 3, widths=[.02] * 3, scores=[.9, .8, .7], entry=[.01] * 3)
    ik = CountingIk()
    candidates, _, stats = screen(grasp_table, ik)
    assert [c["grasp_id"] for c in candidates] == ["t0"] and ik.calls == 2 and len(stats["checked"]) == 1


def test_equal_scores_are_all_checked_and_travel_breaks_the_tie(tmp_path):
    grasp_table = table(tmp_path, [top()] * 2, widths=[.02] * 2, scores=[.9, .9], entry=[.01] * 2)
    candidates, _, _ = screen(grasp_table, CountingIk())
    assert len(candidates) == 2
    candidates[1]["joint_travel_score_deg"] = -1.0
    assert select_table_candidate(candidates)["grasp_id"] == "t1"


def test_check_limit_bounds_the_ik_calls_and_a_summary_row_explains(tmp_path):
    grasp_table = table(tmp_path, [top()] * 5, widths=[.02] * 5, scores=[.9, .8, .7, .6, .5], entry=[.01] * 5)
    ik = CountingIk((False, 1, [], "no solution"))
    candidates, rejected, stats = screen(grasp_table, ik, check_limit=2)
    assert candidates == [] and ik.calls == 2
    assert [r["reason"] for r in rejected] == ["GRASP_IK_UNREACHABLE", "GRASP_IK_UNREACHABLE", "TABLE_FILTERED"]
    assert rejected[-1]["grasps_total"] == 5 and rejected[-1]["checked"] == 2


def test_ik_service_down_is_check_unavailable(tmp_path):
    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01])
    ik = CountingIk((False, -3, [], "timeout"))
    _, rejected, _ = screen(grasp_table, ik)
    assert rejected[0]["reason"] == "GRASP_CHECK_UNAVAILABLE" and rejected[0]["check_errors"]
    assert rejected[0]["check_failures"][0]["stage"] == "grasp_ik"


def test_blocked_corridor_rejects_before_ik(tmp_path):
    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01])
    observation = obs()
    observation["depth_m"][:] = .45                                     # something 5 cm above the face
    ik = CountingIk()
    _, rejected, stats = screen_table_grasps(
        observation, CAMERA_OBJECT, grasp_table, motion_config=MOTION, gripper=GRIPPER, collision_config=COLLISION,
        ik_port=ik.port, T_flange_tcp=np.eye(4), joint_reference_degrees=[0] * 6,
        joint_limits_degrees=([-178.] * 6, [178.] * 6), selection_config=validate_grasp_selection_config({}),
        check_limit=20)
    assert rejected[0]["reason"] == "GRASP_PATH_COLLISION" and ik.calls == 0
    assert stats["checked"][0]["reason"] == "GRASP_PATH_COLLISION"


def test_missing_base_transform(tmp_path):
    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01])
    observation = obs()
    observation["T_base_camera"] = None
    _, rejected, _ = screen_table_grasps(
        observation, CAMERA_OBJECT, grasp_table, motion_config=MOTION, gripper=GRIPPER, collision_config=COLLISION,
        ik_port=CountingIk().port, T_flange_tcp=np.eye(4), joint_reference_degrees=[0] * 6,
        joint_limits_degrees=([-178.] * 6, [178.] * 6), selection_config=validate_grasp_selection_config({}),
        check_limit=20)
    assert rejected[0]["reason"] == "MISSING_BASE_CAMERA"
```

- [ ] **Step 2: Run to verify they fail**

Run the perception test command. Expected: `ModuleNotFoundError: pose6d_perception.table_screening`.

- [ ] **Step 3: Implement `table_screening.py`**

```python
"""Screen an enabled grasp table against one live object pose (pure, no rclpy).

Each table grasp is a full gripper pose T_O_G (G: +y closing, +z approach, origin between the pads). In camera
coordinates T_C_G = T_C_O T_O_G. The approach enters the object ``entry_depth_m`` behind G along -z: that entry
frame is the "contact" for the depth corridor and the start of the prepare pose. Cheap filters (width, down
angle, prepare workspace) run on every passing grasp; the corridor and IK run on the best ``check_limit`` only,
best score first, and stop once a grasp passes and the next score is lower.
"""

import numpy as np

from .geometry import angle_to_vertical_down_degrees, configured_transform, rigid, tcp_targets
from .grasp_collision import check_grasp_path
from .grasp_screening import (_discard, approach_corridor, gripper_envelope, validate_gripper_config,
                              validate_grasp_selection_config, weighted_joint_travel)
from .scoring import assess_prepare_pose


def _count(stats, reason):
    stats["rejected_by"][reason] = stats["rejected_by"].get(reason, 0) + 1


def _solve(ik_port, T_base_camera, T_camera_tcp, T_flange_tcp, q_ref, minimum, maximum, weights):
    return ik_port.solve_preferred(T_base_camera, T_camera_tcp, T_flange_tcp, q_ref.tolist(), minimum.tolist(),
                                   maximum.tolist(), weights.tolist())


def screen_table_grasps(obs, T_camera_object, table, *, motion_config, gripper, collision_config, ik_port,
                        T_flange_tcp, joint_reference_degrees, joint_limits_degrees, selection_config, check_limit,
                        base_frame="base"):
    selection = validate_grasp_selection_config(selection_config)
    gripper = validate_gripper_config(gripper)
    stats = {"grasps_total": int(len(table)), "passed_cheap": 0, "rejected_by": {}, "checked": []}
    T_base_camera = obs.get("T_base_camera")
    if T_base_camera is None:
        return [], [_discard("*", "MISSING_BASE_CAMERA")], stats
    minimum = np.asarray(joint_limits_degrees[0], dtype=np.float64)
    maximum = np.asarray(joint_limits_degrees[1], dtype=np.float64)
    q_ref = np.asarray(joint_reference_degrees, dtype=np.float64)
    weights = np.asarray(selection["joint_travel_weights"], dtype=np.float64)
    grasp_tcp = configured_transform(motion_config["T_grasp_tcp"])
    prepare_distance = float(motion_config["prepare_distance_m"])
    envelope, corridor = gripper_envelope(gripper), approach_corridor(gripper)
    base_camera = rigid(T_base_camera)
    camera_object = rigid(T_camera_object)
    max_width = gripper["max_opening_m"] - 2 * gripper["clearance_m"]
    grasps = table.grasps

    cheap = []
    for index in table.passing_order():
        width = float(grasps["contact_width_m"][index])
        if width > max_width:
            _count(stats, "WIDTH_EXCEEDS_GRIPPER")
            continue
        camera_grasp = camera_object @ rigid(grasps["T_O_G"][index])
        approach = camera_grasp[:3, 2]
        entry = camera_grasp.copy()
        entry[:3, 3] -= float(grasps["entry_depth_m"][index]) * approach
        prepare_contact = entry.copy()
        prepare_contact[:3, 3] -= prepare_distance * approach
        prepare_tcp = prepare_contact @ grasp_tcp
        down_angle = angle_to_vertical_down_degrees(base_camera @ prepare_contact)
        if down_angle > selection["maximum_down_angle_deg"]:
            _count(stats, "DOWN_ANGLE_EXCEEDED")
            continue
        assessment = assess_prepare_pose(T_base_camera, prepare_contact, prepare_tcp, motion_config, envelope)
        if assessment.get("workspace_valid") is not True:
            _count(stats, "PREPARE_WORKSPACE_INVALID")
            continue
        cheap.append({"index": int(index), "grasp_id": f"t{int(grasps['grasp_id'][index])}", "width": width,
                      "score": float(grasps["score"][index]), "camera_grasp": camera_grasp, "entry": entry,
                      "prepare_contact": prepare_contact, "prepare_tcp": prepare_tcp, "down_angle": down_angle})
    stats["passed_cheap"] = len(cheap)

    candidates, rejected = [], []

    def reject(item, reason, **details):
        rejected.append(_discard(item["grasp_id"], reason, **details))
        stats["checked"].append({"grasp_id": item["grasp_id"], "T_camera_contact": item["entry"].tolist(),
                                 "status": "rejected", "reason": reason})

    for item in cheap[:check_limit]:
        if candidates and item["score"] < candidates[0]["table_score"]:
            break
        collision = check_grasp_path(obs, item["entry"], None, corridor, collision_config)
        if collision.get("status") == "collision":
            reject(item, "GRASP_PATH_COLLISION", grasp_collision=collision)
            continue
        grasp_target = item["camera_grasp"] @ grasp_tcp
        grasp_ik = _solve(ik_port, T_base_camera, grasp_target, T_flange_tcp, q_ref, minimum, maximum, weights)
        if grasp_ik.get("checked") is not True or type(grasp_ik.get("reachable")) is not bool:
            reason = grasp_ik.get("reason") or "GRASP_IK_UNAVAILABLE"
            reject(item, "GRASP_CHECK_UNAVAILABLE", check_errors=[reason],
                   check_failures=[{"stage": "grasp_ik", "roll_degrees": 0, "reason": reason}])
            continue
        if grasp_ik["reachable"] is not True:
            reject(item, "GRASP_IK_UNREACHABLE")
            continue
        prepare_ik = _solve(ik_port, T_base_camera, item["prepare_tcp"], T_flange_tcp, q_ref, minimum, maximum, weights)
        if prepare_ik.get("checked") is not True or type(prepare_ik.get("reachable")) is not bool:
            reason = prepare_ik.get("reason") or "PREPARE_IK_UNAVAILABLE"
            reject(item, "GRASP_CHECK_UNAVAILABLE", check_errors=[reason],
                   check_failures=[{"stage": "prepare_ik", "roll_degrees": 0, "reason": reason}])
            continue
        if prepare_ik["reachable"] is not True:
            reject(item, "PREPARE_IK_UNREACHABLE")
            continue
        try:
            travel = weighted_joint_travel(prepare_ik["joint_solution_degrees"], q_ref, weights)
        except (KeyError, TypeError, ValueError):
            reject(item, "GRASP_CHECK_UNAVAILABLE", check_errors=["INVALID_IK_JOINT_SOLUTION"], check_failures=[])
            continue
        stats["checked"].append({"grasp_id": item["grasp_id"], "T_camera_contact": item["entry"].tolist(),
                                 "status": "candidate", "reason": None})
        candidates.append({
            "grasp_id": item["grasp_id"], "status": "candidate", "source": "table", "table_index": item["index"],
            "table_score": item["score"], "contact_region": None,
            "T_camera_contact": item["entry"].tolist(),
            "normal_camera": (-item["camera_grasp"][:3, 2]).tolist(),
            "closing_direction_camera": item["camera_grasp"][:3, 1].tolist(),
            "object_width_m": item["width"], "required_opening_m": item["width"] + 2 * gripper["clearance_m"],
            "tool_name": motion_config.get("tool_name", "tcpgrip"),
            "grasp_ik": grasp_ik, "pregrasp_ik": prepare_ik, "grasp_collision": collision,
            "tcp_targets": tcp_targets(T_base_camera, grasp_target, item["prepare_tcp"], base_frame),
            "T_camera_grasp_tcp": grasp_target.tolist(),
            "T_camera_prepare_contact": item["prepare_contact"].tolist(),
            "T_camera_prepare_tcp": item["prepare_tcp"].tolist(),
            "vertical_down_angle_deg": item["down_angle"], "workspace_valid": True, "workspace_reason": None,
            "roll_degrees": 0, "joint_travel_score_deg": travel,
        })
    if not candidates:
        rejected.append(_discard("*", "TABLE_FILTERED", grasps_total=stats["grasps_total"],
                                 passed_cheap=stats["passed_cheap"], checked=len(stats["checked"]),
                                 rejected_by=dict(stats["rejected_by"])))
    return candidates, rejected, stats


def select_table_candidate(candidates):
    """Highest table score, then lower joint travel."""
    return min(candidates, key=lambda item: (-float(item["table_score"]), float(item["joint_travel_score_deg"]),
                                             str(item["grasp_id"])), default=None)
```

- [ ] **Step 4: Run the tests**

Run the perception test command. Expected: all pass. If `test_frames…` fails on the prepare position, recheck the sign: the object's camera-facing face is at camera z 0.5, approach is camera +z, so prepare = entry − 0.04·(+z) = 0.46.

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): screen enabled grasp tables against the live scene

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Detection uses the table first; texts and debug bundle

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/pipeline.py`, `selection.py`, `debug_bundle.py`
- Test: `src/perception/pose6d_perception/test/test_pipeline.py`, `test/test_debug_bundle.py`

**Interfaces:**
- Consumes: `screen_table_grasps`, `select_table_candidate` (Task 5), `TableCache` (Task 1), `settings.grasp_tables["table_check_limit"]` and `model["table_dir"]` (Task 4)
- Produces: `trace["table"][instance_id] = stats`, `trace["table_problem"]`; report rows gain `table: {grasps_total, passed_cheap, checked, rejected_by}` and `grasps` markers with ids `t<n>`; `report["grasp"]["table_score"]`; new `selection_reason` `GRASP_TABLE_UNAVAILABLE`

- [ ] **Step 1: Write the failing pipeline tests** (append to `test/test_pipeline.py`)

First update the `settings()` helper in that file: add `grasp_tables={"table_check_limit": 20}` to the `NS(...)` call and give the model dict a `"table_dir": None` key. After Task 0 its `profile` carries `workspace_m` (added by #138); if it does not, add `"workspace_m": [[-2, -2, -2], [2, 2, 2]]` to it. Then append:
```python
from pose6d_grasp_tables.fixtures import hand_built_table
from pose6d_grasp_tables.table import write_table


def table_settings(tmp_path, annotation=ANNOTATION, mesh_sha256="p" * 64, grasp_enabled=True):
    pose = np.eye(4)
    pose[2, 3] = .01                       # approach along object +z = base down; entry on the z = 0 face
    grasps, meta = hand_built_table([pose], widths=[.02], scores=[.9], entry_depths=[.01], mesh_sha256=mesh_sha256)
    write_table(tmp_path / "enabled", grasps, meta)
    value = settings(annotation)
    value.models["plug"].update(table_dir=tmp_path / "enabled", grasp_enabled=grasp_enabled)
    return value


def test_enabled_table_is_used_before_contact_discs(tmp_path):
    trace = {}
    outcome = detect(frame(), "plug", table_settings(tmp_path), FakeVision(), ik(), trace=trace)
    assert outcome.reason == "ok" and outcome.grasp_id == "t0"
    stats = next(iter(trace["table"].values()))
    assert stats["grasps_total"] == 1 and stats["checked"][0]["status"] == "candidate"
    assert np.isclose(outcome.object_width_m, .02)


def test_table_for_another_mesh_falls_back_to_discs(tmp_path):
    trace = {}
    outcome = detect(frame(), "plug", table_settings(tmp_path, mesh_sha256="q" * 64), FakeVision(), ik(), trace=trace)
    assert outcome.reason == "ok" and outcome.grasp_id == "top"
    assert "网格" in trace["table_problem"]


def test_unusable_table_without_discs_is_no_candidate_with_the_reason(tmp_path):
    outcome = detect(frame(), "plug", table_settings(tmp_path, annotation=None, mesh_sha256="q" * 64), FakeVision(), ik())
    assert outcome.reason == "no_candidate" and "抓取表不可用" in outcome.message


def test_grasp_disabled_blocks_the_table_too(tmp_path):
    outcome = detect(frame(), "plug", table_settings(tmp_path, grasp_enabled=False), FakeVision(), ik())
    assert outcome.reason == "no_candidate" and "禁用" in outcome.message


def test_table_without_a_reachable_grasp_explains_the_filters(tmp_path):
    outcome = detect(frame(), "plug", table_settings(tmp_path, annotation=None), FakeVision(),
                     ik((False, 1, [], "no solution")))
    assert outcome.reason == "no_candidate" and "抓取表" in outcome.message and "IK 无解" in outcome.message
```

- [ ] **Step 2: Write the failing debug-bundle test** (append to `test/test_debug_bundle.py`)

```python
def test_table_grasps_become_markers_and_a_table_summary(tmp_path):
    import numpy as np
    from pose6d_perception.debug_bundle import build_report

    K = np.array([[500., 0, 320], [0, 500., 240], [0, 0, 1]])
    pose = np.eye(4)
    pose[2, 3] = .5
    contact = pose.copy()
    frame = {"rgb": np.zeros((480, 640, 3), np.uint8), "K": K, "camera_frame": "cam", "T_base_camera": None}
    stats = {"grasps_total": 40, "passed_cheap": 3, "rejected_by": {"DOWN_ANGLE_EXCEEDED": 37},
             "checked": [{"grasp_id": "t4", "T_camera_contact": contact.tolist(), "status": "candidate", "reason": None},
                         {"grasp_id": "t1", "T_camera_contact": contact.tolist(), "status": "rejected",
                          "reason": "GRASP_PATH_COLLISION"}]}
    trace = {"frame": frame, "instances": {"o:0": {"status": "ok"}},
             "poses": [{"instance_id": "o:0", "status": "ok", "pose_reliable": True, "pose_camera_object": pose.tolist()}],
             "rows": [{"instance_id": "o:0"}], "table": {"o:0": stats},
             "selected": ({"instance_id": "o:0"}, {"grasp_id": "t4", "table_score": .8})}
    report = build_report({"run_id": "x"}, trace, None)
    row = report["instances"][0]
    assert row["table"] == {"grasps_total": 40, "passed_cheap": 3, "checked": 2, "rejected_by": {"DOWN_ANGLE_EXCEEDED": 37}}
    assert [(m["grasp_id"], m["status"]) for m in row["grasps"]] == [("t4", "selected"), ("t1", "rejected")]
    assert row["grasps"][1]["reason"] == "GRASP_PATH_COLLISION"
    assert row["grasps"][0]["pixel"] == [320, 240]
    assert report["grasp"]["table_score"] == .8
```

- [ ] **Step 3: Run to verify they fail**

Run the perception test command. Expected: the new tests fail (`grasp_id == "top"`, missing `table`).

- [ ] **Step 4: Implement the pipeline change**

In `pipeline.py` add imports and a module cache:
```python
from pose6d_grasp_tables.table import TableCache

from .table_screening import screen_table_grasps, select_table_candidate

TABLES = TableCache()
```

Add after `_screen_instance`:
```python
def _screen_table_instance(item, obs, table, settings, ik_port):
    """Return (candidates, rejection rows, stats) for one reliable WAPR pose against the enabled table."""
    raw = settings.raw
    candidates, rejected, stats = screen_table_grasps(
        obs, np.asarray(item["pose_camera_object"], dtype=np.float64), table,
        motion_config={**raw["grasp_target"], "workspace_m": settings.profile["workspace_m"]},
        gripper=settings.gripper, collision_config=raw["grasp_collision"], ik_port=ik_port,
        T_flange_tcp=settings.T_flange_tcp, joint_reference_degrees=np.rad2deg(obs["joint_positions_rad"]).tolist(),
        joint_limits_degrees=settings.joint_limits_degrees, selection_config=settings.selection,
        check_limit=settings.grasp_tables["table_check_limit"], base_frame=settings.profile["base_frame"])
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    kept = []
    for grasp in candidates:
        if grasp.get("grasp_collision", {}).get("status") not in ("clear", "unknown"):
            continue
        grasp["contact_z_base_m"] = float((base_camera @ np.asarray(grasp["T_camera_contact"]))[2, 3])
        kept.append(grasp)
    return kept, rejected, stats


def _enabled_table(model):
    if model.get("table_dir") is None:
        return None, None
    return TABLES.get(model["table_dir"], model["model_sha256"])
```

In `detect`, after `trace["annotation"] = model["annotation"]`:
```python
    table, table_problem = _enabled_table(model)
    trace["table_problem"] = table_problem
```

Replace the per-instance branch inside `if item.get("status") == "ok" and item.get("pose_reliable") is True:` with:
```python
                if not model["grasp_enabled"]:
                    row.update(selection_status="unavailable", selection_reason="GRASP_DISABLED_FOR_MODEL")
                elif table is not None or model["annotation"] is not None:
                    check_cancel()
                    if table is not None:
                        candidates, rejected, stats = _screen_table_instance(item, obs, table, settings, ik_port)
                        trace.setdefault("table", {})[str(item.get("instance_id"))] = stats
                        best = select_table_candidate(candidates)
                    else:
                        candidates, rejected = _screen_instance(item, obs, model, settings, ik_port)
                        best = select_highest_grasp_candidate(candidates)
                    trace.setdefault("candidates", {})[str(item.get("instance_id"))] = candidates
                    if best is not None:
                        eligible.append((item, best))
                        row.update(selection_status="eligible", grasp_ready=True)
                    else:
                        reasons = [r.get("reason") for r in rejected]
                        if "GRASP_CHECK_UNAVAILABLE" in reasons:
                            unavailable.append(next(r for r in rejected if r.get("reason") == "GRASP_CHECK_UNAVAILABLE"))
                        row.update(selection_status="no_candidate", grasp_screening_rejections=rejected)
                elif table_problem:
                    row.update(selection_status="unavailable", selection_reason="GRASP_TABLE_UNAVAILABLE",
                               grasp_block_reason=table_problem)
                else:
                    row.update(selection_status="unavailable", selection_reason="GRASP_ANNOTATION_UNAVAILABLE")
```

And the no-eligible detail:
```python
            if model["annotation"] is None and table is None:
                detail = (f"抓取表不可用：{table_problem}" if table_problem
                          else "model has no grasp annotation or enabled grasp table")
            else:
                detail = batch_rejection_summary(rows)
```
Check the existing test `test_model_without_annotation_is_no_candidate_with_reason` for the old message text and update its expected substring if it asserted the exact English text (keep `"annotation"` in the new message so a substring check still passes).

`_outcome`: in the message use `best.get('roll_degrees', 0)` unchanged; nothing else changes — the candidate dict carries every key `_outcome` reads.

- [ ] **Step 5: Implement the texts** (`selection.py`)

In the `selection_status == "unavailable"` branch add before the final `else`:
```python
            elif reason_code == "GRASP_TABLE_UNAVAILABLE":
                reason = f"抓取表不可用（{item.get('grasp_block_reason') or '原因未知'}）"
```
In the rejection loop add before the final `else`:
```python
            elif reason_code == "GRASP_IK_UNREACHABLE":
                reason = "抓取位 IK 无解"
            elif reason_code == "PREPARE_IK_UNREACHABLE":
                reason = "准备位 IK 无解"
            elif reason_code == "TABLE_FILTERED":
                texts = {"WIDTH_EXCEEDS_GRIPPER": "宽度超限", "DOWN_ANGLE_EXCEEDED": "下压角超限",
                         "PREPARE_WORKSPACE_INVALID": "准备位越界"}
                counts = "，".join(f"{texts.get(key, key)} {value}"
                                  for key, value in (rejection.get("rejected_by") or {}).items())
                reason = (f"抓取表 {rejection.get('grasps_total', 0)} 个抓取：{counts or '无粗筛淘汰'}；"
                          f"逐个检查 {rejection.get('checked', 0)} 个均未通过")
```

- [ ] **Step 6: Implement the bundle change** (`debug_bundle.py`)

In `build_report`, add `"table_score": best.get("table_score"),` to the `grasp` dict.

Replace the start of `_grasp_markers` so tables are handled before the annotation early return:
```python
def _table_markers(stats: dict, instance_id: str, chosen, K) -> list[dict]:
    markers = []
    for checked in stats.get("checked") or []:
        try:
            contact = np.asarray(checked["T_camera_contact"], dtype=np.float64)
        except (KeyError, TypeError, ValueError):
            continue
        normal = -contact[:3, 2]
        points = _project(K, np.vstack([contact[:3, 3], contact[:3, 3] + GRASP_NORMAL_MARKER_M * normal]))
        if points is None:
            continue
        marker = {"grasp_id": checked["grasp_id"], "pixel": list(points[0]), "normal_tip_pixel": list(points[1]),
                  "status": "selected" if chosen == (instance_id, checked["grasp_id"]) else checked["status"]}
        if checked.get("reason"):
            marker["reason"] = checked["reason"]
        markers.append(marker)
    return markers


def _grasp_markers(trace: dict, rows: list[dict], K) -> None:
    """Give each posed instance one marker per grasp: annotated regions, or the checked table grasps.

    ``status`` is ``selected``, ``candidate``, ``rejected`` (with ``reason`` and the screening details) or
    ``unscreened`` (the pose failed the reliability gate, so the region was never screened). Instances screened
    against a grasp table also get ``table`` (counts) and markers for the grasps that reached the corridor/IK
    checks only.
    """
    tables = trace.get("table") or {}
    selected = trace.get("selected")
    chosen = (str(selected[0].get("instance_id")), selected[1].get("grasp_id")) if selected else None
    for row in rows:
        stats = tables.get(row["instance_id"])
        if stats is None:
            continue
        row["table"] = {"grasps_total": stats.get("grasps_total", 0), "passed_cheap": stats.get("passed_cheap", 0),
                        "checked": len(stats.get("checked") or []), "rejected_by": dict(stats.get("rejected_by") or {})}
        if K is not None:
            row["grasps"] = _table_markers(stats, row["instance_id"], chosen, K)
    annotation = trace.get("annotation") or {}
    regions = [grasp for grasp in annotation.get("grasps", []) if isinstance(grasp, dict)]
    if K is None or not regions:
        return
    verdicts = {str(row.get("instance_id")): row for row in trace.get("rows") or []}
    candidates = trace.get("candidates") or {}
    for row in rows:
        if row["instance_id"] in tables:
            continue
        ...  # existing per-row body unchanged from `T = row.get("pose_camera_object")` on
```
(Remove the old `selected`/`chosen` lines that the new header replaces; keep the rest of the loop as it was.)

`_instance_rows` uses `trace["rows"]` verdicts for `rejection_reasons`; table rows keep that behaviour, so the instance table shows `TABLE_FILTERED` etc. as reasons.

- [ ] **Step 7: Run the tests**

Run the perception test command. Expected: all pass. Then
`$VENV/bin/ruff check --config config/python/ruff.toml src/perception`. Expected: clean.

- [ ] **Step 8: Commit**

```bash
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): pick grasps from the enabled table, contact discs as fallback

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Web backend for object models

**Files:**
- Create: `src/driver/realman_web_control/realman_web_control/pose6d_models.py`
- Modify: `src/driver/realman_web_control/realman_web_control/web_server.py` (constructor arg + routes + handlers)
- Modify: `src/driver/realman_web_control/realman_web_control/web_control_node.py` (pass the model root)
- Modify: `src/driver/realman_web_control/package.xml` (exec_depend `pose6d_grasp_tables`)
- Modify: `config/docker/compose.yaml` (web_control models mount), `config/docker/ros2-humble-rviz.Dockerfile` (colcon test list)
- Test: `src/driver/realman_web_control/test/test_pose6d_models.py`, `test/test_web_server.py`

**Interfaces:**
- Consumes: `pose6d_grasp_tables.table.*` (Task 1), `fixtures.*`, job CLI (Task 3)
- Produces:
  - `ModelError(status: int, message: str)`; `MAX_UPLOAD_BYTES = 50 MiB`
  - `ModelStore(root, config_file, job_command=None)` with `list_models() -> dict`, `summary(object_id) -> dict`, `create(object_id, label, unit, data: bytes, replace: bool) -> dict`, `start_job(object_id) -> dict`, `enable(object_id) -> dict`, `table_preview(object_id, which, top) -> dict`, `mesh_path(object_id) -> Path`, `pose_server_models() -> list[str] | None`
  - summary shape: `{object_id, label, mesh_file, mesh_scale_to_m, configured, registered, mesh_present, job, draft, enabled}`, table part `{passing, rejected, created_at, stale}` or `None`
  - list shape: `{"root": str, "models": [summary…], "pose_server_models": [...] | None}`
  - preview shape: `{"which", "meta", "mesh_scale_to_m", "grasps": [{"index", "T_O_G", "width_m", "score", "entry_depth_m"}], "rejected_by"}`
  - HTTP: `GET /api/pose6d/models`, `POST /api/pose6d/models?object_id=&label=&unit=&replace=0|1` (body = raw OBJ bytes), `GET /api/pose6d/models/{id}`, `GET /api/pose6d/models/{id}/mesh.obj`, `GET /api/pose6d/models/{id}/table?which=draft|enabled&top=N`, `POST /api/pose6d/models/{id}/generate`, `POST /api/pose6d/models/{id}/enable`; errors are `{"error": "<中文>"}` with the ModelError status

- [ ] **Step 1: Write the failing store tests**

`src/driver/realman_web_control/test/test_pose6d_models.py`:
```python
import sys
import time

import numpy as np
import pytest
import yaml

from pose6d_grasp_tables.fixtures import box_obj, hand_built_table
from pose6d_grasp_tables.table import mesh_sha256, read_json, read_table, write_table
from realman_web_control.pose6d_models import ModelError, ModelStore


def config(tmp_path, models=None):
    path = tmp_path / "pose6d_perception.yaml"
    path.write_text(yaml.safe_dump({"models": models or {}, "vision": {"pose_ws_uri": "ws://127.0.0.1:9"}}))
    return path


def stub(script):
    return lambda directory, config_file: [sys.executable, "-c", script, str(directory)]


DONE = ("import json,sys,pathlib; d=pathlib.Path(sys.argv[1]); "
        "(d/'job.json').write_text(json.dumps({'state':'done','progress':1.0,'message':'ok'}))")


def store(tmp_path, models=None, script=DONE):
    root = tmp_path / "models"
    root.mkdir()
    return ModelStore(root, config(tmp_path, models), job_command=stub(script))


def wait_job(model_store, object_id, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = model_store.summary(object_id)["job"]
        if job and job["state"] in ("done", "failed"):
            return job
        time.sleep(.05)
    raise AssertionError("job did not finish")


def test_upload_registers_a_model_and_lists_it(tmp_path):
    s = store(tmp_path)
    summary = s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    assert summary["registered"] and summary["mesh_scale_to_m"] == .001 and summary["draft"] is None
    record = read_json(s.root / "cube" / "model.json")
    assert record["mesh_sha256"] == mesh_sha256(s.root / "cube" / "mesh.obj") and record["label"] == "方块"
    listing = s.list_models()
    assert [m["object_id"] for m in listing["models"]] == ["cube"] and listing["pose_server_models"] is None


@pytest.mark.parametrize("args, status, text", [
    (("Bad-Id", "x", "mm", b"v 0 0 0"), 400, "物体 ID"),
    (("cube", "x", "inch", b"v 0 0 0"), 400, "单位"),
    (("cube", "x", "mm", b""), 400, "空"),
    (("cube", "x", "mm", b"\xff\xfe\x00garbage"), 400, "OBJ"),
    (("cube", "x", "m", None), 400, "5–500"),
])
def test_upload_errors(tmp_path, args, status, text):
    s = store(tmp_path)
    object_id, label, unit, data = args
    data = box_obj(1, 1, 1).encode() if data is None else data
    with pytest.raises(ModelError) as error:
        s.create(object_id, label, unit, data, False)
    assert error.value.status == status and text in error.value.message
    assert not any(p.name.endswith(".obj") for p in s.root.iterdir())    # no stray upload file


def test_existing_id_needs_replace_and_replace_clears_tables(tmp_path):
    s = store(tmp_path)
    s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    with pytest.raises(ModelError) as error:
        s.create("cube", "方块", "mm", box_obj(30, 30, 30).encode(), False)
    assert error.value.status == 409
    (s.root / "cube" / "draft").mkdir()
    s.create("cube", "方块", "mm", box_obj(30, 30, 30).encode(), True)
    assert not (s.root / "cube" / "draft").exists()


def test_configured_models_cannot_be_replaced_but_can_be_generated(tmp_path):
    s = store(tmp_path, {"plug": {"label": "插头", "mesh_dir": "plug_dir", "mesh_file": "p.obj"}})
    (s.root / "plug_dir").mkdir()
    (s.root / "plug_dir" / "p.obj").write_text(box_obj(.03, .02, .01))
    with pytest.raises(ModelError) as error:
        s.create("plug", "x", "m", box_obj(.03, .02, .01).encode(), True)
    assert error.value.status == 409
    summary = s.start_job("plug")
    assert summary["configured"] and summary["job"]["state"] in ("queued", "running", "done")
    record = read_json(s.root / "plug_dir" / "model.json")
    assert record["object_id"] == "plug" and record["mesh_file"] == "p.obj" and record["mesh_scale_to_m"] == 1.0
    assert wait_job(s, "plug")["state"] == "done"


def test_only_one_job_runs_at_a_time(tmp_path):
    s = store(tmp_path, script="import time; time.sleep(2)")
    for name in ("a", "b"):
        s.create(name, name, "mm", box_obj(40, 40, 40).encode(), False)
    s.start_job("a")
    with pytest.raises(ModelError) as error:
        s.start_job("b")
    assert error.value.status == 409 and "a" in error.value.message


def test_a_crashed_job_is_reported_failed(tmp_path):
    s = store(tmp_path, script="import sys; sys.exit(3)")
    s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    s.start_job("cube")
    job = wait_job(s, "cube")
    assert job["state"] == "failed" and "3" in job["message"]


def draft(s, object_id, sha=None, scores=(.5, .9)):
    poses = [np.eye(4)] * len(scores)
    grasps, meta = hand_built_table(poses, widths=[.03] * len(scores), scores=list(scores),
                                    mesh_sha256=sha or mesh_sha256(s.root / object_id / "mesh.obj"))
    write_table(s.root / object_id / "draft", grasps, meta)


def test_enable_promotes_the_draft_and_refuses_a_stale_one(tmp_path):
    s = store(tmp_path)
    s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    with pytest.raises(ModelError) as error:
        s.enable("cube")
    assert error.value.status == 409
    draft(s, "cube")
    summary = s.enable("cube")
    assert summary["enabled"]["passing"] == 2 and (s.root / "cube" / "enabled").is_symlink()
    assert len(read_table(s.root / "cube" / "enabled")) == 2
    draft(s, "cube", sha="f" * 64)
    assert s.summary("cube")["draft"]["stale"] is True
    with pytest.raises(ModelError) as error:
        s.enable("cube")
    assert error.value.status == 409 and "网格" in error.value.message


def test_table_preview_returns_the_best_first(tmp_path):
    s = store(tmp_path)
    s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    draft(s, "cube", scores=(.2, .9, .5))
    preview = s.table_preview("cube", "draft", 2)
    assert [g["score"] for g in preview["grasps"]] == [.9, .5]
    assert len(preview["grasps"][0]["T_O_G"]) == 4 and preview["mesh_scale_to_m"] == .001
    with pytest.raises(ModelError) as error:
        s.table_preview("cube", "enabled", 10)
    assert error.value.status == 404
    with pytest.raises(ModelError):
        s.table_preview("cube", "other", 10)


def test_missing_models_root_is_service_unavailable(tmp_path):
    s = ModelStore(tmp_path / "absent", config(tmp_path))
    assert s.list_models()["models"] == []
    with pytest.raises(ModelError) as error:
        s.create("cube", "x", "mm", box_obj(40, 40, 40).encode(), False)
    assert error.value.status == 503
```

- [ ] **Step 2: Add the failing route test** (append to `test/test_web_server.py`)

```python
class FakeContent:
    def __init__(self, data: bytes):
        self.data = data

    async def iter_chunked(self, size):
        for start in range(0, len(self.data), size):
            yield self.data[start:start + size]


class FakeUploadRequest:
    def __init__(self, data: bytes, query: dict[str, str], object_id: str = ""):
        self.content = FakeContent(data)
        self.query = query
        self.headers = {}
        self.match_info = {"object_id": object_id}


def test_pose6d_model_routes_upload_list_and_report_errors(tmp_path):
    from pose6d_grasp_tables.fixtures import box_obj

    server = _pose6d_server(tmp_path)
    models_root = tmp_path / "models"
    models_root.mkdir()
    server.set_pose6d_model_root(models_root)
    response = asyncio.run(server._pose6d_model_upload(FakeUploadRequest(
        box_obj(40, 40, 40).encode(), {"object_id": "cube", "label": "方块", "unit": "mm"})))
    assert response.status == 200 and json.loads(response.body)["object_id"] == "cube"
    listing = json.loads(asyncio.run(server._pose6d_models(FakeRequest())).body)
    assert "cube" in [m["object_id"] for m in listing["models"]]
    response = asyncio.run(server._pose6d_model_upload(FakeUploadRequest(b"", {"object_id": "BAD"})))
    assert response.status == 400 and "物体 ID" in json.loads(response.body)["error"]
    response = asyncio.run(server._pose6d_model_enable(FakeUploadRequest(b"", {}, "cube")))
    assert response.status == 409
```

- [ ] **Step 3: Run to verify they fail**

Run the web-control test command. Expected: `ModuleNotFoundError: realman_web_control.pose6d_models` and `AttributeError: set_pose6d_model_root`.

- [ ] **Step 4: Implement `pose6d_models.py`**

```python
"""Object models for pose6d grasp tables: list, upload, generate (child process), preview, enable.

State lives in the pose6d models directory (POSE6D_MODEL_ROOT, /models in the containers; the host directory
is POSE6D_MODEL_DIR). Layout: pose6d_grasp_tables.table. Objects listed in config/ros/pose6d_perception.yaml
``models:`` keep their mesh directory and cannot be replaced here, but can get a generated table.
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable
import uuid

import numpy as np
import yaml

from pose6d_grasp_tables.posemarker.io import load_obj
from pose6d_grasp_tables.table import (OBJECT_ID, UNIT_SCALE, mesh_sha256, promote, read_job, read_json,
                                       read_model, read_table, write_job, write_json)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MESH_FILE = "mesh.obj"
POSE_PROBE_TTL_SEC = 30.0


class ModelError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _default_job_command(directory: Path, config_file: Path) -> list[str]:
    return [sys.executable, "-m", "pose6d_grasp_tables.job", str(directory), "--config", str(config_file)]


def probe_pose_models(uri: str, timeout: float = 1.5) -> list[str] | None:
    """Object ids the WAPR pose server registered (its hello ``models``), or None when it does not answer."""
    try:
        import msgpack
        from websockets.sync.client import connect

        with connect(uri, open_timeout=timeout, close_timeout=timeout, max_size=None) as ws:
            hello = msgpack.unpackb(ws.recv(timeout=timeout), raw=False)
    except Exception:
        return None
    models = hello.get("models") if isinstance(hello, dict) else None
    if isinstance(models, (dict, list)):
        return sorted(str(name) for name in models)
    return None


class ModelStore:
    def __init__(self, root, config_file, job_command: Callable[[Path, Path], list[str]] | None = None) -> None:
        self.root = Path(root)
        self.config_file = Path(config_file) if config_file else None
        self.job_command = job_command or _default_job_command
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._process_id: str | None = None
        self._probe: tuple[float, list[str] | None] = (0.0, None)

    # -- configuration ---------------------------------------------------------------------------------
    def _raw(self) -> dict:
        if self.config_file is None:
            return {}
        try:
            value = yaml.safe_load(self.config_file.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            return {}
        return value if isinstance(value, dict) else {}

    def _configured(self) -> dict:
        models = self._raw().get("models")
        return {str(k): v for k, v in models.items() if isinstance(v, dict)} if isinstance(models, dict) else {}

    @staticmethod
    def _check_id(object_id) -> str:
        if not isinstance(object_id, str) or not OBJECT_ID.fullmatch(object_id):
            raise ModelError(400, "物体 ID 只能用小写字母、数字和下划线（1–48 个字符）")
        return object_id

    def _model_dir(self, object_id: str) -> Path:
        spec = self._configured().get(self._check_id(object_id))
        return self.root / str(spec["mesh_dir"]) if spec and spec.get("mesh_dir") else self.root / object_id

    def _record(self, object_id: str) -> dict | None:
        """model.json, or the record the configured entry implies (without a sha)."""
        directory = self._model_dir(object_id)
        try:
            return read_model(directory)
        except (OSError, ValueError):
            pass
        spec = self._configured().get(object_id)
        if spec is None:
            return None
        return {"object_id": object_id, "label": str(spec.get("label", object_id)),
                "mesh_file": str(spec.get("mesh_file", "")), "mesh_scale_to_m": float(spec.get("mesh_scale_to_m", 1.0)),
                "mesh_sha256": None}

    # -- summaries -------------------------------------------------------------------------------------
    def _table_summary(self, directory: Path, current_sha: str | None) -> dict | None:
        try:
            meta = read_json(directory / "meta.json")
        except (OSError, ValueError):
            return None
        counts = meta.get("counts") or {}
        return {"passing": int(counts.get("passing", 0)), "rejected": int(counts.get("rejected", 0)),
                "created_at": meta.get("created_at"),
                "stale": current_sha is not None and meta.get("mesh_sha256") != current_sha}

    def _reconcile(self, object_id: str, directory: Path, job: dict | None) -> dict | None:
        if not job or job.get("state") not in ("queued", "running"):
            return job
        with self._lock:
            process = self._process if self._process_id == object_id else None
        if process is None:
            return write_job(directory, state="failed", message="生成中断（网页服务重启或进程丢失），请重新生成",
                             finished_at=_now())
        code = process.poll()
        if code is None:
            return job
        job = read_job(directory) or job      # the process may have finished it just now
        if job.get("state") in ("queued", "running"):
            job = write_job(directory, state="failed", finished_at=_now(),
                            message=f"生成进程意外退出（退出码 {code}），详见 {directory.name}/job.log")
        return job

    def summary(self, object_id: str) -> dict:
        record = self._record(object_id)
        if record is None:
            raise ModelError(404, f"没有物体 {object_id}")
        directory = self._model_dir(object_id)
        mesh = directory / record["mesh_file"]
        current_sha = mesh_sha256(mesh) if mesh.is_file() else None
        return {"object_id": object_id, "label": record["label"], "mesh_file": record["mesh_file"],
                "mesh_scale_to_m": record["mesh_scale_to_m"], "configured": object_id in self._configured(),
                "registered": (directory / "model.json").is_file(), "mesh_present": mesh.is_file(),
                "job": self._reconcile(object_id, directory, read_job(directory)),
                "draft": self._table_summary(directory / "draft", current_sha),
                "enabled": self._table_summary(directory / "enabled", current_sha)}

    def pose_server_models(self) -> list[str] | None:
        stamp, value = self._probe
        if time.monotonic() - stamp < POSE_PROBE_TTL_SEC and stamp:
            return value
        uri = (self._raw().get("vision") or {}).get("pose_ws_uri")
        value = probe_pose_models(uri) if isinstance(uri, str) and uri else None
        self._probe = (time.monotonic(), value)
        return value

    def list_models(self) -> dict:
        ids = set(self._configured())
        if self.root.is_dir():
            for directory in self.root.iterdir():
                if directory.is_dir() and (directory / "model.json").is_file():
                    try:
                        ids.add(read_model(directory)["object_id"])
                    except (OSError, ValueError):
                        continue
        models = []
        for object_id in sorted(ids):
            try:
                models.append(self.summary(object_id))
            except ModelError:
                continue
        return {"root": str(self.root), "models": models, "pose_server_models": self.pose_server_models()}

    # -- actions ---------------------------------------------------------------------------------------
    def _job_busy(self) -> str | None:
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return self._process_id
        return None

    def create(self, object_id, label, unit, data: bytes, replace: bool) -> dict:
        object_id = self._check_id(object_id)
        if object_id in self._configured():
            raise ModelError(409, "该物体在 pose6d_perception.yaml 中配置，网格不能在网页上替换")
        if unit not in UNIT_SCALE:
            raise ModelError(400, "单位只能是 m、cm 或 mm")
        if not data:
            raise ModelError(400, "文件为空")
        if len(data) > MAX_UPLOAD_BYTES:
            raise ModelError(413, "文件超过 50 MB")
        if not self.root.is_dir():
            raise ModelError(503, f"模型目录 {self.root} 不存在（检查 POSE6D_MODEL_DIR 挂载）")
        directory = self.root / object_id
        if directory.exists() and not replace:
            raise ModelError(409, "物体 ID 已存在；勾选“替换网格”可覆盖（会清除已生成和启用的抓取表）")
        if self._job_busy() == object_id:
            raise ModelError(409, "该物体正在生成抓取表")
        upload = self.root / f".upload-{uuid.uuid4().hex}.obj"
        upload.write_bytes(data)
        try:
            try:
                mesh = load_obj(upload)
            except (ValueError, UnicodeDecodeError, IndexError) as error:
                raise ModelError(400, f"OBJ 解析失败：{error}") from error
            vertices = mesh.vertices[np.unique(mesh.faces)] * UNIT_SCALE[unit]
            diagonal = float(np.linalg.norm(vertices.max(axis=0) - vertices.min(axis=0)))
            if not 0.005 <= diagonal <= 0.5:
                raise ModelError(400, f"按所选单位，包围盒对角线 {diagonal * 1000:.1f} mm 不在 5–500 mm 范围内")
            if directory.exists():
                shutil.rmtree(directory)
            directory.mkdir(parents=True)
            os.replace(upload, directory / MESH_FILE)
        finally:
            upload.unlink(missing_ok=True)
        write_json(directory / "model.json", {
            "object_id": object_id, "label": (str(label).strip() or object_id)[:64], "mesh_file": MESH_FILE,
            "mesh_scale_to_m": UNIT_SCALE[unit], "mesh_sha256": mesh_sha256(directory / MESH_FILE),
            "unit": unit, "created_at": _now()})
        return self.summary(object_id)

    def _ensure_model_json(self, object_id: str, directory: Path) -> None:
        record = self._record(object_id)
        if record is None:
            raise ModelError(404, f"没有物体 {object_id}")
        mesh = directory / record["mesh_file"]
        if not mesh.is_file():
            raise ModelError(404, f"找不到网格 {mesh}")
        if record["mesh_sha256"] is None or (directory / "model.json").is_file() is False:
            write_json(directory / "model.json", {**record, "mesh_sha256": mesh_sha256(mesh), "created_at": _now()})

    def start_job(self, object_id) -> dict:
        object_id = self._check_id(object_id)
        directory = self._model_dir(object_id)
        if self.config_file is None:
            raise ModelError(503, "pose6d 配置文件未设置")
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                raise ModelError(409, f"{self._process_id} 正在生成抓取表，请等待完成")
            self._ensure_model_json(object_id, directory)
            write_job(directory, state="queued", progress=0.0, message="等待启动", started_at=_now(), finished_at=None)
            with (directory / "job.log").open("wb") as log:
                self._process = subprocess.Popen(self.job_command(directory, self.config_file),
                                                 stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            self._process_id = object_id
        return self.summary(object_id)

    def enable(self, object_id) -> dict:
        object_id = self._check_id(object_id)
        directory = self._model_dir(object_id)
        if self._job_busy() == object_id:
            raise ModelError(409, "抓取表生成中，完成后再启用")
        summary = self.summary(object_id)
        if summary["draft"] is None:
            raise ModelError(409, "还没有生成好的抓取表")
        if summary["draft"]["stale"]:
            raise ModelError(409, "网格已变更，请重新生成后再启用")
        try:
            promote(directory)
        except (OSError, ValueError) as error:
            raise ModelError(400, f"草稿不可用：{error}") from error
        return self.summary(object_id)

    def table_preview(self, object_id, which: str, top: int) -> dict:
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
        return {"which": which, "meta": table.meta, "mesh_scale_to_m": record["mesh_scale_to_m"],
                "rejected_by": (table.meta.get("counts") or {}).get("rejected_by", {}),
                "grasps": [{"index": int(i), "T_O_G": grasps["T_O_G"][i].tolist(),
                            "width_m": float(grasps["contact_width_m"][i]), "score": float(grasps["score"][i]),
                            "entry_depth_m": float(grasps["entry_depth_m"][i])} for i in order]}

    def mesh_path(self, object_id) -> Path:
        record = self._record(self._check_id(object_id))
        if record is None:
            raise ModelError(404, f"没有物体 {object_id}")
        path = self._model_dir(object_id) / record["mesh_file"]
        if not path.is_file():
            raise ModelError(404, "网格文件不存在")
        return path

```

- [ ] **Step 5: Wire the routes** (`web_server.py`)

Constructor: add keyword `pose6d_model_root: str | Path | None = None` after `pose6d_config_file`, and at the end of `__init__`:
```python
        self.pose6d_models: Any = None
        if pose6d_model_root is not None:
            self.set_pose6d_model_root(pose6d_model_root)
```
Method:
```python
    def set_pose6d_model_root(self, root: str | Path) -> None:
        from .pose6d_models import ModelStore

        self.pose6d_models = ModelStore(root, self.pose6d_config_file)
```
Routes, after the `/api/pose6d/runs/{run_id}/{name}` line:
```python
        app.router.add_get("/api/pose6d/models", self._pose6d_models)
        app.router.add_post("/api/pose6d/models", self._pose6d_model_upload)
        app.router.add_get("/api/pose6d/models/{object_id}", self._pose6d_model)
        app.router.add_get("/api/pose6d/models/{object_id}/mesh.obj", self._pose6d_model_mesh)
        app.router.add_get("/api/pose6d/models/{object_id}/table", self._pose6d_model_table)
        app.router.add_post("/api/pose6d/models/{object_id}/generate", self._pose6d_model_generate)
        app.router.add_post("/api/pose6d/models/{object_id}/enable", self._pose6d_model_enable)
```
Handlers, after `_pose6d_run_file`:
```python
    async def _pose6d_models_json(self, call: Callable[[Any], Any]) -> Any:
        from aiohttp import web

        from .pose6d_models import ModelError

        headers = {"Cache-Control": "no-store"}
        if self.pose6d_models is None:
            return web.json_response({"error": "pose6d 模型目录未配置"}, status=503, headers=headers)
        try:
            payload = await asyncio.get_running_loop().run_in_executor(None, call, self.pose6d_models)
        except ModelError as error:
            return web.json_response({"error": error.message}, status=error.status, headers=headers)
        return web.json_response(payload, headers=headers)

    def _pose6d_write_allowed(self, request: Any) -> None:
        from aiohttp import web

        if not self._origin_allowed(request):
            raise web.HTTPForbidden(text="origin is not allowed")

    async def _pose6d_models(self, _request: Any) -> Any:
        return await self._pose6d_models_json(lambda store: store.list_models())

    async def _pose6d_model(self, request: Any) -> Any:
        object_id = request.match_info["object_id"]
        return await self._pose6d_models_json(lambda store: store.summary(object_id))

    async def _pose6d_model_upload(self, request: Any) -> Any:
        from aiohttp import web

        from .pose6d_models import MAX_UPLOAD_BYTES

        self._pose6d_write_allowed(request)
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.content.iter_chunked(1 << 16):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                return web.json_response({"error": "文件超过 50 MB"}, status=413)
            chunks.append(chunk)
        data = b"".join(chunks)
        query = request.query
        return await self._pose6d_models_json(lambda store: store.create(
            query.get("object_id", ""), query.get("label", ""), query.get("unit", "m"), data,
            query.get("replace") == "1"))

    async def _pose6d_model_generate(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id = request.match_info["object_id"]
        return await self._pose6d_models_json(lambda store: store.start_job(object_id))

    async def _pose6d_model_enable(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id = request.match_info["object_id"]
        return await self._pose6d_models_json(lambda store: store.enable(object_id))

    async def _pose6d_model_table(self, request: Any) -> Any:
        object_id = request.match_info["object_id"]
        which = request.query.get("which", "draft")
        try:
            top = int(request.query.get("top", "50"))
        except ValueError:
            top = 50
        return await self._pose6d_models_json(lambda store: store.table_preview(object_id, which, top))

    async def _pose6d_model_mesh(self, request: Any) -> Any:
        from aiohttp import web

        from .pose6d_models import ModelError

        if self.pose6d_models is None:
            raise web.HTTPNotFound()
        try:
            path = self.pose6d_models.mesh_path(request.match_info["object_id"])
        except ModelError as error:
            raise web.HTTPNotFound(text=error.message) from error
        return web.FileResponse(path, headers={"Cache-Control": "no-store", "Content-Type": "text/plain"})
```

`web_control_node.py`: in the `WebControlServer(...)` call add
```python
            pose6d_model_root=os.environ.get("POSE6D_MODEL_ROOT", "/models"),
```

`src/driver/realman_web_control/package.xml`: add `<exec_depend>pose6d_grasp_tables</exec_depend>` after `python3-yaml`.

`config/docker/compose.yaml`, service `realman_web_control` volumes, after the `./logs` line:
```yaml
      # /pose6d.html object models: uploads, generated grasp tables and the enabled-table switch. Same host
      # directory pose6d_perception mounts read-only.
      - ${POSE6D_MODEL_DIR:-../pose6d-models}:/models:rw
```

`config/docker/ros2-humble-rviz.Dockerfile`: append ` pose6d_grasp_tables` to both the `--packages-up-to` list and the `colcon test --packages-select` list (lines ~199–200).

- [ ] **Step 6: Run the tests**

Run the web-control test command, then the full web-control suite once:
`(cd src/driver/realman_web_control && PYTHONPATH=.:../../perception/pose6d_grasp_tables $VENV/bin/pytest test -q)` — tests that need rclpy may be skipped/erroring on the Mac exactly as before this change; compare with a run on `HEAD~` if unsure. Expected: the two new test files pass.

- [ ] **Step 7: Commit**

```bash
git add src/driver/realman_web_control config/docker
git commit -m "feat(web-control): upload, generate and enable pose6d grasp tables over /api/pose6d/models

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 8: "物体模型" panel with 3D preview on /pose6d.html

**Files:**
- Create: `src/driver/realman_web_control/web/src/pose6d_models.ts`
- Modify: `src/driver/realman_web_control/web/src/pose6d.ts` (insert panel, mount it, new reason texts), `pose6d.css`
- Modify (build output): `src/driver/realman_web_control/realman_web_control/static/**` via `npm run build:web-control`
- Test: `website/tests/web-control/pose6d-models.spec.ts`

**Interfaces:**
- Consumes: HTTP API of Task 7
- Produces: `export const MODELS_PANEL_HTML: string`, `export function mountModelsPanel(log: (message: string) => void): void`, `export function gripperSegments(width: number): number[][]` (pairs of points in G, metres)

- [ ] **Step 1: Write the failing Playwright test**

`website/tests/web-control/pose6d-models.spec.ts`:
```ts
import { expect, test } from "@playwright/test";

const CUBE_OBJ = [
  "v -0.02 -0.02 -0.02", "v -0.02 -0.02 0.02", "v -0.02 0.02 -0.02", "v -0.02 0.02 0.02",
  "v 0.02 -0.02 -0.02", "v 0.02 -0.02 0.02", "v 0.02 0.02 -0.02", "v 0.02 0.02 0.02",
  "f 1 2 4 3", "f 5 7 8 6", "f 1 5 6 2", "f 3 4 8 7", "f 1 3 7 5", "f 2 6 8 4",
].join("\n");
const IDENTITY = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]];

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    class QuietSocket { readyState = 0; addEventListener() {} send() {} close() {} }
    (window as any).WebSocket = QuietSocket;
  });
  await page.route("**/api/pose6d/config", (route) => route.fulfill({ json: {
    default_arm: "r", arms: ["r"], default_object_id: "eu_plug_1124", object_ids: ["eu_plug_1124"], tool_name: "tcpgrip", debug_enabled: true, keep_runs: 50,
  } }));
  await page.route("**/api/pose6d/runs?**", (route) => route.fulfill({ json: { runs: [] } }));
});

function summary(overrides: Record<string, any> = {}) {
  return { object_id: "cube", label: "方块", mesh_file: "mesh.obj", mesh_scale_to_m: 0.001, configured: false, registered: true,
    mesh_present: true, job: null, draft: null, enabled: null, ...overrides };
}

test("models panel uploads, generates with progress, previews and enables", async ({ page }) => {
  let state = summary();
  let polls = 0;
  const posts: string[] = [];
  await page.route((url) => url.pathname === "/api/pose6d/models", async (route) => {
    if (route.request().method() === "POST") {
      posts.push(route.request().url());
      return route.fulfill({ json: state });
    }
    if (state.job?.state === "running" && ++polls >= 2) {
      state = summary({ job: { state: "done", progress: 1, message: "12 个抓取通过" }, draft: { passing: 12, rejected: 30, stale: false } });
    }
    return route.fulfill({ json: { root: "/models", pose_server_models: ["eu_plug_1124"], models: [
      summary({ object_id: "eu_plug_1124", label: "欧规插头", configured: true, mesh_scale_to_m: 1, enabled: { passing: 40, rejected: 0, stale: false } }),
      state] } });
  });
  await page.route("**/api/pose6d/models/cube/generate", (route) => {
    posts.push(route.request().url());
    state = summary({ job: { state: "running", progress: 0.4, message: "寻找对侧接触点" } });
    return route.fulfill({ json: state });
  });
  await page.route("**/api/pose6d/models/cube/enable", (route) => {
    posts.push(route.request().url());
    state = { ...state, enabled: { passing: 12, rejected: 30, stale: false } };
    return route.fulfill({ json: state });
  });
  await page.route("**/api/pose6d/models/cube/mesh.obj", (route) => route.fulfill({ body: CUBE_OBJ, contentType: "text/plain" }));
  await page.route("**/api/pose6d/models/cube/table?**", (route) => route.fulfill({ json: {
    which: "draft", mesh_scale_to_m: 1, rejected_by: { finger_overlaps_object_when_open: 30 }, meta: {},
    grasps: [{ index: 0, T_O_G: IDENTITY, width_m: 0.04, score: 0.9, entry_depth_m: 0.01 }] } }));

  await page.goto("pose6d.html");
  const rows = page.locator("#models tbody tr");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText("欧规插头");
  await expect(rows.nth(0)).toContainText("已注册");
  await expect(rows.nth(1)).toContainText("未注册");

  await page.locator("#model-file").setInputFiles({ name: "cube.obj", mimeType: "text/plain", buffer: Buffer.from(CUBE_OBJ) });
  await page.locator("#model-id").fill("cube");
  await page.locator("#model-label").fill("方块");
  await page.locator("#model-upload button[type=submit]").click();
  await expect.poll(() => posts.some((url) => url.includes("object_id=cube") && url.includes("unit=mm"))).toBe(true);

  await rows.nth(1).getByRole("button", { name: "生成抓取表" }).click();
  await expect(rows.nth(1)).toContainText("40%");
  await expect(rows.nth(1)).toContainText("12 通过", { timeout: 5000 });

  await rows.nth(1).getByRole("button", { name: "预览草稿" }).click();
  await expect(page.locator("#model-preview")).toBeVisible();
  await expect(page.locator("#preview-stats")).toContainText("1 个抓取");
  await expect(page.locator("#preview-stats")).toContainText("张开的手指与物体重叠 30");

  page.once("dialog", (dialog) => dialog.accept());
  await rows.nth(1).getByRole("button", { name: "启用" }).click();
  await expect.poll(() => posts.some((url) => url.endsWith("/cube/enable"))).toBe(true);
  await expect(rows.nth(1)).toContainText("启用中 12");
});

test("models panel shows upload errors from the server", async ({ page }) => {
  await page.route((url) => url.pathname === "/api/pose6d/models", (route) => route.request().method() === "POST"
    ? route.fulfill({ status: 400, json: { error: "OBJ 解析失败：bad" } })
    : route.fulfill({ json: { root: "/models", pose_server_models: null, models: [] } }));
  await page.goto("pose6d.html");
  await page.locator("#model-file").setInputFiles({ name: "x.obj", mimeType: "text/plain", buffer: Buffer.from("junk") });
  await page.locator("#model-id").fill("x");
  await page.locator("#model-upload button[type=submit]").click();
  await expect(page.locator("#model-message")).toContainText("OBJ 解析失败");
});
```

- [ ] **Step 2: Run to verify it fails**

```bash
cd website
ln -sfn /Users/miakho/Organizations/realman_pi/website/node_modules node_modules
npm run build:web-control
PLAYWRIGHT_CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" npx playwright test --config ../config/web-control/playwright.config.mjs tests/web-control/pose6d-models.spec.ts
```
Expected: FAIL (`#models` not found).

- [ ] **Step 3: Implement `pose6d_models.ts`**

```ts
// /pose6d.html "物体模型" panel: upload an OBJ, generate its grasp table on the server, preview the table in
// 3D and enable it for detection. API: /api/pose6d/models (realman_web_control/pose6d_models.py).
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { OBJLoader } from "three/examples/jsm/loaders/OBJLoader.js";

type TableSummary = { passing: number; rejected: number; created_at?: string; stale?: boolean } | null;
type Job = { state: string; progress?: number; message?: string } | null;
type ModelSummary = {
  object_id: string; label: string; mesh_scale_to_m: number; configured: boolean; registered: boolean; mesh_present: boolean;
  job: Job; draft: TableSummary; enabled: TableSummary;
};
type ModelList = { root: string; models: ModelSummary[]; pose_server_models: string[] | null };
type PreviewGrasp = { index: number; T_O_G: number[][]; width_m: number; score: number; entry_depth_m: number };
type Preview = { which: string; mesh_scale_to_m: number; rejected_by: Record<string, number>; grasps: PreviewGrasp[] };

const REJECT_TEXT: Record<string, string> = {
  closing_blocked: "夹爪先碰到其他表面", finger_overlaps_object_when_open: "张开的手指与物体重叠", palm_object_clearance: "掌部碰到物体",
};
const JOB_TEXT: Record<string, string> = { queued: "排队", running: "生成中", done: "完成", failed: "失败" };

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
    <p id="model-message" class="hint">上传 OBJ 后点“生成抓取表”，预览确认后“启用”，下一次识别即使用。YOLO 与 WAPR 只认启动时注册的物体：新物体还需另行训练 YOLO、在 WAPR 注册网格并重启 pose6d_perception。</p>
    <div class="table-wrap"><table id="models"><thead><tr><th>物体</th><th>WAPR</th><th>生成</th><th>草稿</th><th>启用</th><th></th></tr></thead><tbody><tr><td colspan="6" class="hint">读取中…</td></tr></tbody></table></div>
    <div id="model-preview" class="model-preview" hidden>
      <div class="preview-head"><strong id="preview-title"></strong><label>显示前 <input id="preview-top" type="range" min="1" max="200" value="30" /> <span id="preview-top-value">30</span> 个</label></div>
      <canvas id="preview-canvas"></canvas>
      <p id="preview-stats" class="hint"></p>
    </div>
  </section>`;

const PAD_WIDTH = 0.023, PAD_LENGTH = 0.06, FINGER = 0.012, PALM_FACE = 0.123;

/** Line segments of the AG2F90-C in its grasp frame G (+y closing, +z approach), jaws at the contact width. */
export function gripperSegments(width: number): number[][] {
  const segments: number[][] = [];
  const box = (lo: number[], hi: number[]) => {
    const c = [0, 1].flatMap((i) => [0, 1].flatMap((j) => [0, 1].map((k) => [i ? hi[0] : lo[0], j ? hi[1] : lo[1], k ? hi[2] : lo[2]])));
    for (const [a, b] of [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]]) segments.push(c[a], c[b]);
  };
  const half = width / 2, hx = PAD_WIDTH / 2;
  for (const sign of [1, -1]) {
    const inner = sign * half, outer = sign * (half + FINGER);
    box([-hx, Math.min(inner, outer), -PALM_FACE], [hx, Math.max(inner, outer), PAD_LENGTH / 2]);
  }
  box([-hx, -(half + FINGER), -PALM_FACE - 0.012], [hx, half + FINGER, -PALM_FACE]);
  segments.push([0, 0, -PALM_FACE - 0.012], [0, 0, -PALM_FACE - 0.06]);
  return segments;
}

export function mountModelsPanel(log: (message: string) => void) {
  const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
  const body = $("#models").querySelector("tbody")!;
  const message = $<HTMLParagraphElement>("#model-message");
  const preview = $<HTMLDivElement>("#model-preview");
  const canvas = $<HTMLCanvasElement>("#preview-canvas");
  const topInput = $<HTMLInputElement>("#preview-top");
  let pollTimer: number | undefined;
  let current: { id: string; which: string } | undefined;
  let renderer: THREE.WebGLRenderer | undefined;

  const escape = (value: unknown) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
  async function api(path: string, init?: RequestInit) {
    const response = await fetch(path, { cache: "no-store", ...init });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    return payload;
  }
  const tableText = (table: TableSummary, prefix = "") => table ? `${prefix}${table.passing} 通过${table.stale ? "（网格已变更）" : ""}` : "—";

  function render(list: ModelList) {
    const running = list.models.some((m) => m.job && (m.job.state === "queued" || m.job.state === "running"));
    body.innerHTML = list.models.length ? list.models.map((model) => {
      const wapr = list.pose_server_models === null ? `<span class="status">未知</span>`
        : list.pose_server_models.includes(model.object_id) ? `<span class="status ok">已注册</span>` : `<span class="status warn">未注册</span>`;
      const job = model.job ? `${JOB_TEXT[model.job.state] ?? model.job.state}${model.job.state === "running" ? ` ${Math.round((model.job.progress ?? 0) * 100)}%` : ""}<br><small>${escape(model.job.message)}</small>` : "—";
      const actions = [
        `<button class="button ghost" data-action="generate" ${running || !model.mesh_present ? "disabled" : ""}>生成抓取表</button>`,
        model.draft ? `<button class="button ghost" data-action="preview" data-which="draft">预览草稿</button>` : "",
        model.draft && !model.draft.stale ? `<button class="button primary" data-action="enable">启用</button>` : "",
        model.enabled ? `<button class="button ghost" data-action="preview" data-which="enabled">预览启用</button>` : "",
      ].join("");
      return `<tr data-id="${escape(model.object_id)}"><td><strong>${escape(model.label)}</strong><br><small>${escape(model.object_id)}${model.configured ? " · 配置文件" : ""}</small></td><td>${wapr}</td><td>${job}</td><td>${tableText(model.draft)}</td><td>${tableText(model.enabled, "启用中 ")}</td><td class="actions">${actions}</td></tr>`;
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
    const query = new URLSearchParams({ object_id: $<HTMLInputElement>("#model-id").value.trim(), label: $<HTMLInputElement>("#model-label").value.trim(),
      unit: $<HTMLSelectElement>("#model-unit").value, replace: $<HTMLInputElement>("#model-replace").checked ? "1" : "0" });
    try {
      await api(`/api/pose6d/models?${query}`, { method: "POST", body: file, headers: { "Content-Type": "application/octet-stream" } });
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
      } else if (button.dataset.action === "preview") {
        current = { id, which: button.dataset.which ?? "draft" };
        await showPreview();
      }
    } catch (error) { message.textContent = `${button.textContent}失败：${(error as Error).message}`; }
  });

  topInput.addEventListener("input", () => { $("#preview-top-value").textContent = topInput.value; void showPreview(); });
  $("#models-refresh").addEventListener("click", () => void refresh());

  async function showPreview() {
    if (!current) return;
    const { id, which } = current;
    const [meshText, table] = await Promise.all([
      fetch(`/api/pose6d/models/${id}/mesh.obj`, { cache: "no-store" }).then((r) => r.text()),
      api(`/api/pose6d/models/${id}/table?which=${which}&top=${topInput.value}`) as Promise<Preview>,
    ]);
    preview.hidden = false;
    $("#preview-title").textContent = `${id} · ${which === "draft" ? "草稿" : "启用中"}`;
    const rejected = Object.entries(table.rejected_by).map(([key, count]) => `${REJECT_TEXT[key] ?? key} ${count}`).join("，");
    $("#preview-stats").textContent = `显示 ${table.grasps.length} 个抓取（颜色越绿分数越高）。淘汰：${rejected || "无"}。`;
    draw(meshText, table);
  }

  function draw(meshText: string, table: Preview) {
    const width = canvas.clientWidth || 640, height = 360;
    try {
      renderer ??= new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
    } catch {
      $("#preview-stats").textContent += " 浏览器不支持 WebGL，无法显示 3D 预览。";
      return;
    }
    renderer.setSize(width, height, false);
    const scene = new THREE.Scene();
    scene.add(new THREE.AmbientLight(0xffffff, 0.7));
    const light = new THREE.DirectionalLight(0xffffff, 0.8);
    light.position.set(1, 1, 2);
    scene.add(light);
    const object = new OBJLoader().parse(meshText);
    object.scale.setScalar(table.mesh_scale_to_m);
    object.traverse((child) => { if ((child as THREE.Mesh).isMesh) (child as THREE.Mesh).material = new THREE.MeshStandardMaterial({ color: 0x9aa4b2, transparent: true, opacity: 0.85 }); });
    scene.add(object);
    const best = table.grasps[0]?.score ?? 1, worst = table.grasps[table.grasps.length - 1]?.score ?? 0;
    for (const grasp of table.grasps) {
      const points = gripperSegments(grasp.width_m).map(([x, y, z]) => new THREE.Vector3(x, y, z));
      const t = best > worst ? (grasp.score - worst) / (best - worst) : 1;
      const lines = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(points),
        new THREE.LineBasicMaterial({ color: new THREE.Color().setHSL(0.33 * t, 0.8, 0.45) }));
      const m = grasp.T_O_G;
      lines.matrixAutoUpdate = false;
      lines.matrix.set(m[0][0], m[0][1], m[0][2], m[0][3], m[1][0], m[1][1], m[1][2], m[1][3], m[2][0], m[2][1], m[2][2], m[2][3], 0, 0, 0, 1);
      scene.add(lines);
    }
    const bounds = new THREE.Box3().setFromObject(object);
    const sphere = bounds.getBoundingSphere(new THREE.Sphere());
    const camera = new THREE.PerspectiveCamera(40, width / height, 0.001, 10);
    camera.position.copy(sphere.center).add(new THREE.Vector3(1, 0.8, 1.2).multiplyScalar(Math.max(sphere.radius, 0.02) * 4));
    const controls = new OrbitControls(camera, canvas);
    controls.target.copy(sphere.center);
    controls.update();
    const frame = () => renderer!.render(scene, camera);
    controls.addEventListener("change", frame);
    frame();
  }

  void refresh();
}
```

- [ ] **Step 4: Mount the panel** (`pose6d.ts`, `pose6d.css`)

In `pose6d.ts`:
```ts
import { MODELS_PANEL_HTML, mountModelsPanel } from "./pose6d_models";
```
In the `app.innerHTML` template, insert `${MODELS_PANEL_HTML}` right before `<section class="panel log-panel">`. After the existing startup calls at the end of the file (where `loadConfig()`/`connect()` are invoked), add:
```ts
mountModelsPanel(writeLog);
```
Extend `GRASP_REASON_TEXT` with:
```ts
  GRASP_IK_UNREACHABLE: "抓取位 IK 无解", PREPARE_IK_UNREACHABLE: "准备位 IK 无解",
```

In `pose6d.css` append:
```css
.models-panel { grid-column: 1 / -1; }
.model-upload { display: flex; flex-wrap: wrap; align-items: end; gap: 10px; margin: 10px 0; font-size: 12px; }
.model-upload label { display: grid; gap: 4px; }
.model-upload label.check { display: flex; align-items: center; gap: 6px; }
#models td.actions { display: flex; flex-wrap: wrap; gap: 6px; }
#models small { color: var(--text-3); }
.model-preview { margin-top: 12px; }
.preview-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; font-size: 12px; }
#preview-canvas { display: block; width: 100%; height: 360px; margin-top: 8px; border: 1px solid var(--line); border-radius: 10px; background: var(--card-sub); }
```
And inside the existing `@media (max-width: 960px)` block change the log order and add the panel: `.models-panel { order: 8; } .log-panel { order: 9; }` (replace the existing `.log-panel { order: 8; }`).

- [ ] **Step 5: Build and run the Playwright tests**

```bash
cd website
npm run build:web-control
PLAYWRIGHT_CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" npx playwright test --config ../config/web-control/playwright.config.mjs tests/web-control/pose6d-models.spec.ts tests/web-control/pose6d.spec.ts
```
Expected: all pass (the older pose6d spec must still pass: it does not mock `/api/pose6d/models`, so the panel shows its "读取模型失败" hint there, which is fine). If `status ok`/`status warn` classes do not exist in `calibration.css`, use the existing class names from that file for green/amber pills.

- [ ] **Step 6: Look at it**

Start the existing mock preview (`.claude/launch.json` entry `pose6d-mock`, port 8799) or `npm run dev` for the web-control page and take a screenshot of the panel with the routes mocked, to check layout in light and dark themes.

- [ ] **Step 7: Commit** (remove the symlink first)

```bash
rm website/node_modules
git add src/driver/realman_web_control/web src/driver/realman_web_control/realman_web_control/static website/tests/web-control/pose6d-models.spec.ts
git commit -m "feat(web-control): object model panel with grasp table preview on /pose6d.html

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 9: Documentation

**Files:**
- Create: `website/docs/development/pose6d-grasp-tables.md`
- Modify: `website/docs/development/pose6d-perception.md`, `config/website/vitepress.config.mts`, `website/tests/site.spec.ts`

- [ ] **Step 1: Write the page**

`website/docs/development/pose6d-grasp-tables.md` (Chinese, like the sibling pages). Sections and the facts each must state:
1. **用途** — per-object grasp tables replace the four contact discs; contact discs remain the fallback.
2. **操作流程** — `/pose6d.html` → 物体模型: upload OBJ (≤ 50 MB, unit mm/cm/m, id `[a-z0-9_]`), 生成抓取表 (background job, one at a time, progress), 预览草稿 (3D: mesh + top-N gripper wireframes, colour = score), 启用 (next detection uses it, no restart). New objects additionally need YOLO training, WAPR `--model id=obj` registration (`pose6d-vision/compose.yaml`) and a `pose6d_perception` restart; the WAPR column shows whether the pose server knows the id.
3. **文件布局** — the `<object_id>/` tree from `pose6d_grasp_tables/table.py`, the `enabled` symlink, `POSE6D_MODEL_DIR` mounted rw in web_control and ro in pose6d_perception.
4. **抓取表格式** — poseMarker `posemarker.grasp_asset/1` fields, G frame contract, extra `entry_depth_m`, vendored loader location and update procedure (`posemarker/VENDORED.md`).
5. **生成算法** — the steps of `generator.py`, gripper box dimensions and their source, rejection tokens, score formula, every `grasp_tables:` key with its default.
6. **识别时如何使用** — filter order, `table_check_limit`, early stop, selection rule, frames (entry frame, prepare pose), fallback rules (no table / sha mismatch / grasp disabled), report fields (`instances[].table`, markers `t<n>`, `grasp.table_score`), new reason codes and their Chinese texts.
7. **已知限制** — no support-plane (table) check for fingertips (same as contact discs), fingers modelled as straight slabs, YOLO/WAPR registration outside the page.
8. **API** — the seven `/api/pose6d/models…` routes with request/response shapes.
9. **测试** — the three pytest commands and the Playwright spec.

- [ ] **Step 2: Link it**

- `config/website/vitepress.config.mts`: after `{ text: "6D 位姿识别", link: "/development/pose6d-perception" },` add `{ text: "6D 抓取表", link: "/development/pose6d-grasp-tables" },`.
- `website/tests/site.spec.ts`: after `"development/pose6d-perception",` add `"development/pose6d-grasp-tables",`.
- `website/docs/development/pose6d-perception.md`: in the grasp screening section add one paragraph: objects with an enabled grasp table are screened from the table (link to the new page); `models:` may be extended by uploads (`<model_root>/<id>/model.json`); config entries win.

- [ ] **Step 3: Build and test the site**

```bash
cd website
ln -sfn /Users/miakho/Organizations/realman_pi/website/node_modules node_modules
npm run build
PLAYWRIGHT_CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" npx playwright test --config ../config/website/playwright.config.mjs tests/site.spec.ts
rm node_modules
```
Expected: build succeeds, site tests pass (the new route included). If the site build fails on a generated-data rule (see `realman-site-deploy` skill), follow that skill.

- [ ] **Step 4: Commit**

```bash
git add website/docs config/website website/tests/site.spec.ts
git commit -m "docs(pose6d): grasp tables page

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 10: Full verification

**Files:** none

- [ ] **Step 1: All Python suites and lint**

Run the three test commands from "Environment" and
`$VENV/bin/ruff check --config config/python/ruff.toml src`.
Expected: all pass, ruff clean. Perception count ≥ Task 0 baseline + new tests.

- [ ] **Step 2: Web build is committed and current**

```bash
cd website && ln -sfn /Users/miakho/Organizations/realman_pi/website/node_modules node_modules && npm run build:web-control && rm node_modules && cd ..
git status --short src/driver/realman_web_control/realman_web_control/static
```
Expected: no changes (the committed bundle matches the sources).

- [ ] **Step 3: Spec coverage check**

Walk the spec sections (Layout, Generator 1–8, Detection 1–4, Page, Errors, Tests) and confirm each is implemented; note any deliberate deviation in the PR description.

- [ ] **Step 4: Hand back**

Report to the user: commits, test counts, eu_plug generation numbers (passing count, runtime), and that nothing is deployed. Ask before pushing / opening the PR (base: `main` if #138 is merged, else `feat/pose6d-per-arm-workspace`). Deployment to SJD (rm65 image rebuild, recreate `realman_web_control` and `pose6d_perception`, generate + enable `eu_plug_1124`, live detections on r and l) is a separate step after review.
