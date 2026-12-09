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

OBJECT_ID = re.compile(r"^[a-z0-9_]{1,48}$")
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
        """Indices of closure_ok grasps: operator (stage "manual") rows first, then highest score first.

        np.lexsort is stable, so equal keys keep table order."""
        index = np.flatnonzero(self.grasps["closure_ok"])
        automatic = self.grasps["stage"][index] != "manual"
        return index[np.lexsort((-self.grasps["score"][index], automatic))]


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
    entry = arrays.get("entry_depth_m")
    if entry is None or entry.shape != arrays["score"].shape:
        raise ValueError("grasps must have entry_depth_m with the same shape as score")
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
    # Non-finite values are checked first: the vendored validator would compute determinants of NaN poses.
    for field_name in ("T_O_G", "contact_width_m", "score", "entry_depth_m"):
        arr = grasps.get(field_name)
        if arr is not None and (arr.dtype.kind not in "fiu" or not np.isfinite(arr).all()):
            raise ValueError(f"{directory}: {field_name!r} contains non-finite values")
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

    def get(self, directory, expected_mesh_sha256: str, expected_mesh_scale_to_m: float | None = None):
        """Return (table, None), (None, problem) or (None, None) when there is no enabled table.

        When *expected_mesh_scale_to_m* is supplied the table's ``meta.mesh_scale_to_m`` must match it,
        otherwise the table is treated as unavailable (the operator changed the scale and must regenerate).
        """
        directory = Path(directory)
        try:
            if not directory.is_dir():
                if directory.is_symlink() and not directory.exists():
                    return None, f"enabled 链接目标不存在：{os.readlink(directory)}"
                if directory.exists():
                    return None, f"enabled 路径不是目录：{directory.name}"
                return None, None
            missing = [name for name in TABLE_FILES if not (directory / name).exists()]
            if missing:
                return None, f"enabled 目录缺少文件：{', '.join(missing)}"
            stamp = (str(directory.resolve()),) + tuple((directory / name).stat().st_mtime_ns for name in TABLE_FILES)
        except Exception as exc:
            return None, f"{type(exc).__name__}: {exc}"
        key = (str(directory), expected_mesh_sha256, expected_mesh_scale_to_m)
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None and cached[0] == stamp:
                return cached[1], cached[2]
        try:
            table, problem = read_table(directory), None
            if table.meta.get("mesh_sha256") != expected_mesh_sha256:
                table, problem = None, "网格已变更，需要重新生成并启用抓取表"
            elif (expected_mesh_scale_to_m is not None
                  and table.meta.get("mesh_scale_to_m") != expected_mesh_scale_to_m):
                table, problem = None, "抓取表的网格单位与当前配置不一致，请重新生成"
        except Exception as error:
            table, problem = None, f"{type(error).__name__}: {error}"
        with self._lock:
            self._entries[key] = (stamp, table, problem)
        return table, problem
