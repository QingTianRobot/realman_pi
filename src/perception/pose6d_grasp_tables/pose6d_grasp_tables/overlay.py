"""Operator edits layered over the generated grasp table.

``draft_auto/`` holds what the generator produced. ``manual.json`` holds the operator's annotations (inputs only;
their rows are recomputed on every rebuild, so a mesh or gripper change is picked up) and ``excluded.json`` the
grasps the operator deleted, recorded by geometry so they survive regeneration. ``rebuild_draft`` writes
``draft/`` = auto rows + manual rows; excluded rows stay in the table with ``closure_ok=false`` and
``reject_reason="manual_excluded"`` so the page can show and restore them. Enabling still copies ``draft/``.
Both edit files pin the ``mesh_sha256`` they were made on, so a replaced mesh can be detected (they are kept but
block enabling until the operator removes them). Every rebuild stamps ``meta["revision"]``, a fresh token the page
echoes back when it excludes rows by index, so a selection made on an older draft is refused.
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
# Manual neighbours are 10 deg apart about the closing axis, so the approach match must stay well under that to
# delete one row without its neighbours; generated rows are 30 deg apart (approach_steps 12), so 5 deg still finds
# the same grasp after regeneration.
MATCH_AXIS_DEG = 10.0
MATCH_APPROACH_DEG = 5.0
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


def read_exclusions(model_dir) -> dict:
    """{"mesh_sha256": str | None, "excluded": [...]}; empty when missing, ValueError when malformed.

    Files written before the sha was kept read as mesh_sha256 None (unknown, never stale)."""
    path = Path(model_dir) / EXCLUSIONS_FILE
    if not path.exists():
        return {"mesh_sha256": None, "excluded": []}
    value = read_json(path)
    items = value.get("excluded") if isinstance(value, dict) else None
    if not isinstance(items, list):
        raise ValueError(f"{EXCLUSIONS_FILE} 格式错误")
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                or not EXCLUSION_ID.fullmatch(item["id"]) or not _vector(item.get("centre"))
                or not _vector(item.get("axis"), nonzero=True) or not _vector(item.get("approach"), nonzero=True)):
            raise ValueError(f"{EXCLUSIONS_FILE} 含无效记录")
    return {"mesh_sha256": value.get("mesh_sha256"), "excluded": items}


def write_exclusions(model_dir, items, mesh_sha=None) -> None:
    write_json(Path(model_dir) / EXCLUSIONS_FILE, {"mesh_sha256": mesh_sha, "excluded": list(items)})


def exclusion_record(T) -> dict:
    T = np.asarray(T, dtype=np.float64)
    return {"centre": T[:3, 3].tolist(), "axis": T[:3, 1].tolist(), "approach": T[:3, 2].tolist()}


def excluded_mask(T_O_G, records) -> np.ndarray:
    """Rows matching any record: centre within MATCH_DISTANCE_M, closing axis within MATCH_AXIS_DEG (sign ignored:
    both rolls) and approach within MATCH_APPROACH_DEG."""
    T = np.asarray(T_O_G, dtype=np.float64).reshape(-1, 4, 4)
    mask = np.zeros(len(T), dtype=bool)
    cos_axis = math.cos(math.radians(MATCH_AXIS_DEG))
    cos_approach = math.cos(math.radians(MATCH_APPROACH_DEG))
    for record in records:
        centre = np.asarray(record["centre"], dtype=np.float64)
        axis = np.asarray(record["axis"], dtype=np.float64)
        approach = np.asarray(record["approach"], dtype=np.float64)
        axis, approach = axis / np.linalg.norm(axis), approach / np.linalg.norm(approach)
        near = np.linalg.norm(T[:, :3, 3] - centre, axis=1) <= MATCH_DISTANCE_M + 1e-9
        same_axis = np.abs(T[:, :3, 1] @ axis) >= cos_axis
        same_approach = T[:, :3, 2] @ approach >= cos_approach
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
    exclusions = read_exclusions(model_dir)["excluded"]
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
        return {"passing": 0, "rejected": 0, "manual": 0, "excluded": 0, "pairs": {}, "rejected_by": {}}
    grasps = {key: np.concatenate([part[key] for part in parts]) for key in ROW_KEYS}
    grasps["stage"] = grasps["stage"].astype("<U16")
    grasps["source_id"] = grasps["source_id"].astype("<U16")
    # only passing rows can be deleted: rows the generator rejected keep their own reason
    mask = excluded_mask(grasps["T_O_G"], exclusions) & grasps["closure_ok"].astype(bool)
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
                overlay={"annotations": len(annotations), "exclusions": len(exclusions)}, rebuilt_at=now(), revision=uuid.uuid4().hex)
    staging = model_dir / f".draft.{uuid.uuid4().hex}"
    retired = model_dir / f".draft-old.{uuid.uuid4().hex}"
    try:
        write_table(staging, grasps, meta)
        if draft.exists():
            os.replace(draft, retired)
        try:
            os.replace(staging, draft)
        except OSError:
            if retired.exists():
                os.replace(retired, draft)
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(retired, ignore_errors=True)
    return counts
