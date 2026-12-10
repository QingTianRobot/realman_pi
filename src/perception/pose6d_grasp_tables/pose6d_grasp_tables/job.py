"""Generate one object's draft grasp table: python3 -m pose6d_grasp_tables.job <model_dir> --config <yaml>.

Started by the :8765 web backend. Progress and the result go to <model_dir>/job.json; the generated table goes to
<model_dir>/draft_auto/ and draft/ is rebuilt from it plus the operator's edits (overlay.py). The enabled table is never touched here.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import sys
import uuid

import yaml

from .generator import GeneratorParams, MeshError, generate
from .gripper_model import GripperModel
from .overlay import AUTO_DIR, rebuild_draft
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
    parts += [f"{REASON_TEXT.get(key, key)} {count}" for key, count in report["rejected_by"].items()]
    return "，".join(parts) or "没有可用接触对"


def run(model_dir, config_file) -> dict:
    model_dir = Path(model_dir)
    if not model_dir.is_dir():
        raise FileNotFoundError(f"model directory {model_dir} does not exist")
    write_job(model_dir, state="running", progress=0.0, message="读取网格", started_at=_now(), finished_at=None,
              pid=os.getpid())
    staging = model_dir / f".draft.{uuid.uuid4().hex}"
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
        # Write the generated table beside draft_auto/, then swap, so a failure never leaves a half-written table;
        # draft/ is then rebuilt from it plus the operator's annotations and exclusions.
        write_table(staging, grasps, meta)
        shutil.rmtree(model_dir / AUTO_DIR, ignore_errors=True)
        os.replace(staging, model_dir / AUTO_DIR)
        try:
            counts = rebuild_draft(model_dir, config_file)
        except Exception as error:
            raise RuntimeError(f"生成成功但重建草稿失败：{error}") from error
    except Exception as error:  # the job must always end in a final state the page can show
        shutil.rmtree(staging, ignore_errors=True)
        return write_job(model_dir, state="failed", message=str(error) or type(error).__name__, finished_at=_now())
    message = f"{report['passing']} 个抓取通过，{report['rejected']} 个淘汰样例"
    if counts.get("manual"):
        message += f"，人工 {counts['manual']} 个"
    return write_job(model_dir, state="done", progress=1.0, finished_at=_now(), message=message,
                     counts=counts, caveats=report["caveats"])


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
