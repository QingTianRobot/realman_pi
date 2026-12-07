"""Write a calibrated fixed-camera mounting pose into a camera-launch YAML override."""

from __future__ import annotations

from pathlib import Path
import shutil
import tempfile
from typing import Any

import numpy as np
import yaml

from .calibration_math import matrix_to_rpy


TF_FIELDS = ("x", "y", "z", "roll", "pitch", "yaw")
NOTE_PREFIX = "# camera_calibration: "


def camera_link_world_values(
    world_to_base: np.ndarray,
    base_to_optical: np.ndarray,
    link_to_optical: np.ndarray,
) -> dict[str, float]:
    """Return x/y/z/roll/pitch/yaw of the camera's mounting link in the world frame.

    ``T_world_link = T_world_base . T_base_optical . inverse(T_link_optical)``; the driver keeps
    publishing its own link-to-optical extrinsics, so only the link pose is configured.
    """
    world_to_link = (
        np.asarray(world_to_base, dtype=np.float64)
        @ np.asarray(base_to_optical, dtype=np.float64)
        @ np.linalg.inv(np.asarray(link_to_optical, dtype=np.float64))
    )
    if not np.all(np.isfinite(world_to_link)):
        raise ValueError("camera transform contains a non-finite value")
    roll, pitch, yaw = matrix_to_rpy(world_to_link)
    return {
        "x": float(world_to_link[0, 3]),
        "y": float(world_to_link[1, 3]),
        "z": float(world_to_link[2, 3]),
        "roll": float(roll),
        "pitch": float(pitch),
        "yaw": float(yaw),
    }


def _leading_comments(source: str) -> str:
    lines: list[str] = []
    for line in source.splitlines(keepends=True):
        if line.startswith(NOTE_PREFIX):
            continue  # replaced by the newest note on every write
        if line.startswith("#") or not line.strip():
            lines.append(line)
            continue
        break
    return "".join(lines)


def update_camera_tf_file(
    path: str | Path,
    key: str,
    values: dict[str, float],
    *,
    parent_frame: str,
    child_frame: str,
    note: str = "",
    create_backup: bool = True,
) -> Path | None:
    """Atomically set ``key`` (a dotted mapping path) to the given TF in a YAML override file.

    Other keys are kept; the leading comment block is preserved (comments inside the mapping are
    not, because the file is re-serialised). A missing file is created. Returns the ``.bak`` path
    when an existing file was backed up.
    """
    if set(values) != set(TF_FIELDS) or not all(np.isfinite(float(value)) for value in values.values()):
        raise ValueError("camera TF must provide finite x, y, z, roll, pitch and yaw")
    target = Path(path).expanduser()
    source = target.read_text(encoding="utf-8") if target.is_file() else ""
    document = yaml.safe_load(source) if source.strip() else {}
    if document is None:
        document = {}
    if not isinstance(document, dict):
        raise ValueError(f"{target} must contain a YAML mapping")
    parts = key.split(".")
    node: dict[str, Any] = document
    for part in parts[:-1]:
        child = node.setdefault(part, {})
        if not isinstance(child, dict):
            raise ValueError(f"{target}: {part} must be a mapping")
        node = child
    node[parts[-1]] = {
        "parent_frame": parent_frame,
        "child_frame": child_frame,
        **{field: round(float(values[field]), 9) for field in TF_FIELDS},
    }
    header = _leading_comments(source)
    if note:
        header += f"{NOTE_PREFIX}{note}\n"
    text = header + yaml.safe_dump(document, allow_unicode=True, sort_keys=False, default_flow_style=False)

    backup_path = target.with_suffix(target.suffix + ".bak") if create_backup and target.is_file() else None
    if backup_path is not None:
        shutil.copy2(target, backup_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent, prefix=f".{target.name}.", suffix=".tmp", delete=False
        ) as stream:
            stream.write(text)
            stream.flush()
            temp_path = stream.name
        Path(temp_path).replace(target)
    finally:
        if temp_path is not None:
            Path(temp_path).unlink(missing_ok=True)
    return backup_path
