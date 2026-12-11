"""Object models for pose6d grasp tables: list, upload, generate (child process), preview, annotate, exclude, enable.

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

from pose6d_grasp_tables.generator import GeneratorParams
from pose6d_grasp_tables.gripper_model import GripperModel
from pose6d_grasp_tables.manual import REASON_TEXT, AnnotationError, annotate, prepare, vector3
from pose6d_grasp_tables.overlay import (EXCLUDED_REASON, exclusion_record, excluded_mask, new_id,
                                         read_annotations, read_exclusions, rebuild_draft, write_annotations,
                                         write_exclusions)
from pose6d_grasp_tables.posemarker.io import load_obj
from pose6d_grasp_tables.table import (OBJECT_ID, UNIT_SCALE, mesh_sha256, promote, read_job, read_json,
                                       read_model, read_table, write_job, write_json)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_EXCLUDE = 500
MESH_FILE = "mesh.obj"
POSE_PROBE_TTL_SEC = 30.0


UPLOAD_SOURCE = "upload"
UPLOAD_ENTRIES = ("mesh.obj", "model.json", "job.json", "job.log", "draft", "draft_auto", "tables", "enabled")


def _remove_upload_entries(directory: Path) -> None:
    """Remove what a web upload and its jobs created; anything else in the directory is left alone."""
    leftovers = list(directory.glob(".draft.*")) + list(directory.glob(".draft-old.*"))
    for path in [directory / name for name in UPLOAD_ENTRIES] + leftovers:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)


# Most grasps the preview draws at once (a dense table has a few thousand).
PREVIEW_LIMIT = 2000

class ModelError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _draft_version(meta: dict) -> str:
    """Token that changes on every draft rebuild (older drafts: their timestamps)."""
    return str(meta.get("revision") or meta.get("rebuilt_at") or meta.get("created_at") or "")


def _stale(state: dict, key: str, current_sha: str | None) -> bool:
    """Edits pinned to a mesh other than the current one; an unknown pin (None) is never stale."""
    return bool(state[key]) and state["mesh_sha256"] not in (None, current_sha)


STALE_EDITS = "网格已更换：请先检查并删除旧的人工标注和删除记录，再启用"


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
        self._manual_cache: tuple | None = None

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

    def _configured_strict(self) -> dict:
        """Configured models for destructive actions: an unreadable config refuses instead of reading as empty."""
        try:
            raw = yaml.safe_load(self.config_file.read_text(encoding="utf-8")) if self.config_file else None
        except (OSError, yaml.YAMLError) as error:
            raise ModelError(503, "无法读取 pose6d_perception.yaml，暂不能上传") from error
        models = raw.get("models") if isinstance(raw, dict) else None
        if not isinstance(models, dict):
            raise ModelError(503, "pose6d_perception.yaml 没有 models 段，暂不能上传")
        return {str(k): v for k, v in models.items() if isinstance(v, dict)}

    @staticmethod
    def _check_id(object_id) -> str:
        if not isinstance(object_id, str) or not OBJECT_ID.fullmatch(object_id):
            raise ModelError(400, "物体 ID 只能用小写字母、数字和下划线（1–48 个字符）")
        return object_id

    def _model_dir(self, object_id: str) -> Path:
        spec = self._configured().get(self._check_id(object_id))
        return self.root / str(spec["mesh_dir"]) if spec and spec.get("mesh_dir") else self.root / object_id

    def _record(self, object_id: str) -> dict | None:
        """Config spec for configured IDs; model.json for uploaded IDs.

        For configured IDs the record is always built from the current config (never from a potentially
        stale model.json) so that label/mesh_file/mesh_scale_to_m changes in the config are picked up
        immediately. mesh_sha256 is left as None; _ensure_model_json writes it when a job starts.
        """
        spec = self._configured().get(object_id)
        if spec is not None:
            return {"object_id": object_id, "label": str(spec.get("label", object_id)),
                    "mesh_file": str(spec.get("mesh_file", "")),
                    "mesh_scale_to_m": float(spec.get("mesh_scale_to_m", 1.0)),
                    "mesh_sha256": None}
        directory = self._model_dir(object_id)
        try:
            return read_model(directory)
        except (OSError, ValueError):
            return None

    # -- summaries -------------------------------------------------------------------------------------
    def _table_summary(self, directory: Path, current_sha: str | None, scale: float | None = None) -> dict | None:
        try:
            meta = read_json(directory / "meta.json")
        except (OSError, ValueError):
            return None
        counts = meta.get("counts") or {}
        return {"passing": int(counts.get("passing", 0)), "rejected": int(counts.get("rejected", 0)),
                "created_at": meta.get("created_at"),
                "stale": (current_sha is not None and meta.get("mesh_sha256") != current_sha)
                or (scale is not None and meta.get("mesh_scale_to_m") != scale)}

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
        # For configured models, reflect current config values in summary
        spec = self._configured().get(object_id)
        if spec is not None:
            label = str(spec.get("label", object_id))
            mesh_scale_to_m = float(spec.get("mesh_scale_to_m", 1.0))
            mesh_file = str(spec.get("mesh_file", record.get("mesh_file", "")))
        else:
            label = record["label"]
            mesh_scale_to_m = record["mesh_scale_to_m"]
            mesh_file = record["mesh_file"]
        mesh = directory / mesh_file
        current_sha = mesh_sha256(mesh) if mesh.is_file() else None
        try:
            manual = len(read_annotations(directory)["annotations"])
        except (OSError, ValueError):
            manual = None
        try:
            excluded = len(read_exclusions(directory)["excluded"])
        except (OSError, ValueError):
            excluded = None
        return {"object_id": object_id, "label": label, "mesh_file": mesh_file,
                "mesh_scale_to_m": mesh_scale_to_m, "configured": spec is not None,
                "registered": (directory / "model.json").is_file(), "mesh_present": mesh.is_file(),
                "job": self._reconcile(object_id, directory, read_job(directory)),
                "draft": self._table_summary(directory / "draft", current_sha, mesh_scale_to_m),
                "enabled": self._table_summary(directory / "enabled", current_sha, mesh_scale_to_m),
                "manual": manual, "excluded": excluded}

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
    def create(self, object_id, label, unit, data: bytes, replace: bool) -> dict:
        object_id = self._check_id(object_id)
        configured = self._configured_strict()
        # Refuse ids that equal any configured key OR the first component of any configured mesh_dir
        configured_dirs = {Path(str(v["mesh_dir"])).parts[0] for v in configured.values()
                           if v.get("mesh_dir") and Path(str(v["mesh_dir"])).parts}
        if object_id in configured:
            raise ModelError(409, "该物体在 pose6d_perception.yaml 中配置，网格不能在网页上替换")
        if object_id in configured_dirs:
            raise ModelError(409, "该目录名是已配置物体的网格目录，不能覆盖")
        if unit not in UNIT_SCALE:
            raise ModelError(400, "单位只能是 m、cm 或 mm")
        if not data:
            raise ModelError(400, "文件为空")
        if len(data) > MAX_UPLOAD_BYTES:
            raise ModelError(413, "文件超过 50 MB")
        if not self.root.is_dir():
            raise ModelError(503, f"模型目录 {self.root} 不存在（检查 POSE6D_MODEL_DIR 挂载）")
        # Parse and validate OBJ before acquiring lock (CPU-intensive)
        upload = self.root / f".upload-{uuid.uuid4().hex}.obj"
        upload.write_bytes(data)
        try:
            try:
                mesh = load_obj(upload)
            except (ValueError, UnicodeDecodeError, IndexError) as error:
                # Strip absolute temp path prefix from error message
                msg = str(error)
                if ": " in msg:
                    msg = msg.split(": ", 1)[1]
                raise ModelError(400, f"OBJ 解析失败：{msg}") from error
            # Reject non-finite vertices anywhere in the file (including vertices not referenced by faces).
            if not np.isfinite(mesh.vertices).all():
                raise ModelError(400, "OBJ 含有非有限顶点（NaN 或 Inf），请修正后重新上传")
            vertices = mesh.vertices[np.unique(mesh.faces)] * UNIT_SCALE[unit]
            diagonal = float(np.linalg.norm(vertices.max(axis=0) - vertices.min(axis=0)))
            if not 0.005 <= diagonal <= 0.5:
                raise ModelError(400, f"按所选单位，包围盒对角线 {diagonal * 1000:.1f} mm 不在 5–500 mm 范围内")
            # Hold lock across existence check, delete, mkdir, and write
            with self._lock:
                if (self._process is not None and self._process.poll() is None
                        and self._process_id == object_id):
                    raise ModelError(409, "该物体正在生成抓取表")
                directory = self.root / object_id
                if directory.is_symlink():
                    raise ModelError(409, f"目录 {object_id} 是符号链接，无法覆盖")
                if directory.exists() and not replace:
                    raise ModelError(409, '物体 ID 已存在；勾选"替换网格"可覆盖（会清除已生成和启用的抓取表）')
                if directory.exists():
                    # Only a web upload (model.json marked source=upload, same id, our mesh name) may be replaced,
                    # and only the entries the upload and its jobs created are removed -- never the whole dir.
                    try:
                        existing = read_model(directory)
                    except (OSError, ValueError):
                        raise ModelError(409, f"目录 {object_id} 不是网页上传的模型，无法覆盖")
                    if (existing.get("source") != UPLOAD_SOURCE or existing.get("object_id") != object_id
                            or existing.get("mesh_file") != MESH_FILE):
                        raise ModelError(409, f"目录 {object_id} 不是网页上传的模型，无法覆盖")
                    _remove_upload_entries(directory)
                directory.mkdir(parents=True, exist_ok=True)
                os.replace(upload, directory / MESH_FILE)
                write_json(directory / "model.json", {
                    "object_id": object_id, "label": (str(label).strip() or object_id)[:64],
                    "mesh_file": MESH_FILE, "mesh_scale_to_m": UNIT_SCALE[unit],
                    "mesh_sha256": mesh_sha256(directory / MESH_FILE), "unit": unit, "source": UPLOAD_SOURCE,
                    "created_at": _now()})
        finally:
            upload.unlink(missing_ok=True)
        return self.summary(object_id)

    def _ensure_model_json(self, object_id: str, directory: Path) -> None:
        """Write (or rebuild for configured models) model.json before spawning a job."""
        spec = self._configured().get(object_id)
        if spec is not None:
            # Configured model: build directly from the current config spec — never read a potentially
            # stale model.json.  This ensures that mesh_file/mesh_scale_to_m/label changes in the config
            # reach the next job without an operator having to clear the old model.json manually.
            mesh_file = str(spec.get("mesh_file", ""))
            mesh = directory / mesh_file
            if not mesh.is_file():
                raise ModelError(404, f"找不到网格 {mesh.name}")
            write_json(directory / "model.json", {
                "object_id": object_id,
                "label": str(spec.get("label", object_id)),
                "mesh_file": mesh_file,
                "mesh_scale_to_m": float(spec.get("mesh_scale_to_m", 1.0)),
                "mesh_sha256": mesh_sha256(mesh),
                "created_at": _now(),
            })
            return
        # Uploaded model: write only if model.json is absent or sha is missing
        record = self._record(object_id)
        if record is None:
            raise ModelError(404, f"没有物体 {object_id}")
        mesh = directory / record["mesh_file"]
        if not mesh.is_file():
            raise ModelError(404, f"找不到网格 {mesh.name}")
        if record["mesh_sha256"] is None or not (directory / "model.json").is_file():
            write_json(directory / "model.json", {**record, "mesh_sha256": mesh_sha256(mesh), "created_at": _now()})

    def start_job(self, object_id) -> dict:
        object_id = self._check_id(object_id)
        directory = self._model_dir(object_id)
        if self.config_file is None:
            raise ModelError(503, "pose6d 配置文件未设置")
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                raise ModelError(409, f"{self._process_id} 正在生成抓取表，请等待完成")
            try:
                self._ensure_model_json(object_id, directory)
                write_job(directory, state="queued", progress=0.0, message="等待启动", started_at=_now(),
                          finished_at=None)
            except OSError as error:
                raise ModelError(503, f"无法写入模型目录：{error.strerror or type(error).__name__}") from error
            try:
                with (directory / "job.log").open("wb") as log:
                    self._process = subprocess.Popen(self.job_command(directory, self.config_file),
                                                     stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                self._process_id = object_id
            except Exception as error:
                write_job(directory, state="failed", finished_at=_now(),
                          message=f"无法启动生成进程：{error}")
                raise ModelError(503, f"无法启动生成进程：{error}") from error
        return self.summary(object_id)

    def enable(self, object_id) -> dict:
        object_id = self._check_id(object_id)
        directory = self._model_dir(object_id)
        with self._lock:
            if (self._process is not None and self._process.poll() is None
                    and self._process_id == object_id):
                raise ModelError(409, "抓取表生成中，完成后再启用")
            # Inspect draft directly (can't call summary() — would deadlock via _reconcile)
            record = self._record(object_id)
            if record is None:
                raise ModelError(404, f"没有物体 {object_id}")
            spec = self._configured().get(object_id)
            mesh_file = str(spec.get("mesh_file", record.get("mesh_file", ""))) if spec else record["mesh_file"]
            scale = float(spec.get("mesh_scale_to_m", 1.0)) if spec else record["mesh_scale_to_m"]
            mesh = directory / mesh_file
            current_sha = mesh_sha256(mesh) if mesh.is_file() else None
            draft_summary = self._table_summary(directory / "draft", current_sha, scale)
            if draft_summary is None:
                raise ModelError(409, "还没有生成好的抓取表")
            if draft_summary["stale"]:
                raise ModelError(409, "网格或单位已变更，请重新生成后再启用")
            if (_stale(self._edits(directory, read_annotations), "annotations", current_sha)
                    or _stale(self._edits(directory, read_exclusions), "excluded", current_sha)):
                raise ModelError(409, STALE_EDITS)
            try:
                promote(directory)
            except (OSError, ValueError) as error:
                raise ModelError(400, f"草稿不可用：{error}") from error
        return self.summary(object_id)

    def table_preview(self, object_id, which: str, top: int, include_excluded: bool = False,
                      width_mm: int | None = None) -> dict:
        """The best `top` (at most PREVIEW_LIMIT) passing grasps for the 3D preview, optionally only those whose
        contact width rounds to `width_mm`. The filter applies before the cut, so low-scoring families stay
        reachable; `width_counts` counts every passing grasp per rounded width for the page's filter."""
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
        widths = np.rint(np.asarray(grasps["contact_width_m"], dtype=float) * 1000).astype(int)
        order = table.passing_order()
        width_counts = {str(w): int(n) for w, n in zip(*np.unique(widths[order], return_counts=True))}
        if width_mm is not None:
            order = order[widths[order] == int(width_mm)]
        order = order[:max(1, min(PREVIEW_LIMIT, int(top)))]
        excluded = grasps["reject_reason"] == EXCLUDED_REASON
        if include_excluded:
            shown_excluded = excluded if width_mm is None else excluded & (widths == int(width_mm))
            order = np.concatenate([order, np.flatnonzero(shown_excluded)])
        source = grasps.get("source_id")
        # Use the scale the table was actually generated with; fall back to the record as a last resort.
        scale = table.meta.get("mesh_scale_to_m") or record["mesh_scale_to_m"]
        return {"which": which, "meta": table.meta, "mesh_scale_to_m": float(scale),
                "draft_version": _draft_version(table.meta) if which == "draft" else None,
                "rejected_by": (table.meta.get("counts") or {}).get("rejected_by", {}),
                "width_counts": width_counts, "width_mm": width_mm,
                "grasps": [{"index": int(i), "T_O_G": grasps["T_O_G"][i].tolist(),
                            "width_m": float(grasps["contact_width_m"][i]), "score": float(grasps["score"][i]),
                            "entry_depth_m": float(grasps["entry_depth_m"][i]),
                            "pad_offset_m": float(grasps["pad_offset_m"][i]), "stage": str(grasps["stage"][i]),
                            "excluded": bool(excluded[i]),
                            "source_id": str(source[i]) if source is not None else ""} for i in order]}

    def mesh_path(self, object_id) -> Path:
        record = self._record(self._check_id(object_id))
        if record is None:
            raise ModelError(404, f"没有物体 {object_id}")
        path = self._model_dir(object_id) / record["mesh_file"]
        if not path.is_file():
            raise ModelError(404, "网格文件不存在")
        return path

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
        return {"annotations": state["annotations"], "stale": _stale(state, "annotations", current)}

    def manual_add(self, object_id, body) -> dict:
        object_id = self._check_id(object_id)
        directory = self._model_dir(object_id)
        (p, q, approach), primary, neighbours = self._annotate(object_id, body)
        if not primary.feasible:
            raise ModelError(400, f"该抓取不可行：{REASON_TEXT.get(primary.reason, primary.reason)}")
        with self._lock:
            self._check_idle(object_id)
            current = mesh_sha256(self.mesh_path(object_id))  # under lock: prevent concurrent replace from pinning wrong sha
            state = self._edits(directory, read_annotations)
            if _stale(state, "annotations", current):
                raise ModelError(409, "网格已更换：请先删除旧的人工标注，再添加新的标注")
            annotation = {"id": new_id("m"), "p": p.tolist(), "q": q.tolist(), "approach": approach.tolist(),
                          "created_at": _now(), "rows": 2 * (1 + len(neighbours))}
            sha = state["mesh_sha256"] if state["annotations"] and state["mesh_sha256"] else current
            write_annotations(directory, state["annotations"] + [annotation], sha)
            try:
                counts = self._rebuild(object_id, directory)
            except ModelError:
                write_annotations(directory, state["annotations"], state["mesh_sha256"])
                raise
            manual_list_result = self.manual_list(object_id)
        return {"annotation": annotation, **manual_list_result, "counts": counts}

    def manual_delete(self, object_id, annotation_id) -> dict:
        object_id = self._check_id(object_id)
        directory = self._model_dir(object_id)
        with self._lock:
            self._check_idle(object_id)
            state = self._edits(directory, read_annotations)
            kept = [a for a in state["annotations"] if a["id"] != annotation_id]
            if len(kept) == len(state["annotations"]):
                raise ModelError(404, f"没有标注 {annotation_id}")
            write_annotations(directory, kept, state["mesh_sha256"] if kept else None)
            try:
                counts = self._rebuild(object_id, directory)
            except ModelError:
                write_annotations(directory, state["annotations"], state["mesh_sha256"])
                raise
            manual_list_result = self.manual_list(object_id)
        return {**manual_list_result, "counts": counts}

    def excluded_list(self, object_id) -> dict:
        object_id = self._check_id(object_id)
        state = self._edits(self._model_dir(object_id), read_exclusions)
        current = mesh_sha256(self.mesh_path(object_id))
        return {"excluded": state["excluded"], "stale": _stale(state, "excluded", current)}

    def exclude(self, object_id, body) -> dict:
        object_id = self._check_id(object_id)
        directory = self._model_dir(object_id)
        indices = body.get("grasp_indices") if isinstance(body, dict) else None
        if (not isinstance(indices, list) or not 1 <= len(indices) <= MAX_EXCLUDE
                or any(type(i) is not int for i in indices)):
            raise ModelError(400, f"grasp_indices 必须是 1–{MAX_EXCLUDE} 个整数")
        seen_version = body.get("draft_version")
        if not isinstance(seen_version, str):
            raise ModelError(400, "缺少 draft_version：请刷新预览后重新选择")
        with self._lock:
            self._check_idle(object_id)
            current = mesh_sha256(self.mesh_path(object_id))  # under lock: prevent concurrent replace from pinning wrong sha
            try:
                table = read_table(directory / "draft")
            except FileNotFoundError as error:
                raise ModelError(404, "还没有草稿") from error
            except (OSError, ValueError) as error:
                raise ModelError(400, f"草稿不可用：{error}") from error
            if _draft_version(table.meta) != seen_version:
                raise ModelError(409, "草稿已更新，请刷新预览后重新选择")
            if any(not 0 <= i < len(table) for i in indices):
                raise ModelError(400, "grasp_indices 超出草稿范围")
            state = self._edits(directory, read_exclusions)
            if _stale(state, "excluded", current):
                raise ModelError(409, "网格已更换：请先恢复旧的删除记录，再删除新的抓取")
            existing = state["excluded"]
            added = []
            for i in dict.fromkeys(indices):
                T = table.grasps["T_O_G"][i]
                if excluded_mask(T[None], existing + added).any():
                    continue
                added.append({"id": new_id("x"), **exclusion_record(T), "stage": str(table.grasps["stage"][i]),
                              "created_at": _now()})
            sha = state["mesh_sha256"] if existing and state["mesh_sha256"] else current
            write_exclusions(directory, existing + added, sha if existing + added else None)
            try:
                counts = self._rebuild(object_id, directory)
            except ModelError:
                write_exclusions(directory, existing, state["mesh_sha256"])
                raise
        return {"added": [item["id"] for item in added], "excluded": existing + added, "counts": counts}

    def restore(self, object_id, exclusion_id) -> dict:
        object_id = self._check_id(object_id)
        directory = self._model_dir(object_id)
        with self._lock:
            self._check_idle(object_id)
            state = self._edits(directory, read_exclusions)
            existing = state["excluded"]
            kept = [item for item in existing if item["id"] != exclusion_id]
            if len(kept) == len(existing):
                raise ModelError(404, f"没有删除记录 {exclusion_id}")
            write_exclusions(directory, kept, state["mesh_sha256"] if kept else None)
            try:
                counts = self._rebuild(object_id, directory)
            except ModelError:
                write_exclusions(directory, existing, state["mesh_sha256"])
                raise
        return {"excluded": kept, "counts": counts}
