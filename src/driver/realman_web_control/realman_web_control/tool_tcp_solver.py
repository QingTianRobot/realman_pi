"""Least-squares tool tip (TCP) from flange poses that all touch one fixed point.

Every sample i gives the flange pose (R_i, p_i) in BASE. The tool offset t (flange
frame) and the fixed tip P (BASE) satisfy R_i t + p_i = P, stacked as
[R_i  -I] [t; P] = -p_i and solved with numpy.linalg.lstsq.
"""

from __future__ import annotations

from dataclasses import dataclass
import itertools
import math
from typing import Any, Sequence

import numpy as np


@dataclass(frozen=True)
class Thresholds:
    min_samples: int = 4
    max_rms_mm: float = 1.0
    max_condition: float = 20.0
    max_delta_m: float = 0.05
    max_new_tool_offset_m: float = 0.5


# Gates that decide "overwrite this tool" and "save as a new tool". The new-tool list swaps
# the change-from-current check for a distance-from-flange check: a new tool can be much
# longer than the tool it was sampled with.
# rms_mm is NOT a gate: it is computed and returned as information only (see checks["rms_mm"]),
# so the operator can see the residual, but a large rms does not block saving.
OVERWRITE_GATES = ("min_samples", "condition", "delta_m")
NEW_TOOL_GATES = ("min_samples", "condition", "offset_m")


def rotation_matrix(quaternion_wxyz: Sequence[float]) -> np.ndarray:
    w, x, y, z = (float(value) for value in quaternion_wxyz)
    norm = math.sqrt(w * w + x * x + y * y + z * z)
    if not math.isfinite(norm) or norm < 1e-9:
        raise ValueError("quaternion must be finite and non-zero")
    w, x, y, z = w / norm, x / norm, y / norm, z / norm
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ])


def _relative_angle_deg(first: np.ndarray, second: np.ndarray) -> float:
    cosine = (float(np.trace(first.T @ second)) - 1.0) / 2.0
    return math.degrees(math.acos(max(-1.0, min(1.0, cosine))))


def closest_poses(quaternions: Sequence[Sequence[float]]) -> list[tuple[float, int] | None]:
    """For each pose: (smallest rotation angle in degrees to another pose, that pose's position)."""
    rotations = [rotation_matrix(quaternion) for quaternion in quaternions]
    result: list[tuple[float, int] | None] = []
    for index, rotation in enumerate(rotations):
        best: tuple[float, int] | None = None
        for other_index, other in enumerate(rotations):
            if other_index == index:
                continue
            angle = _relative_angle_deg(rotation, other)
            if best is None or angle < best[0]:
                best = (angle, other_index)
        result.append(best)
    return result


def solve_tcp(
    poses: Sequence[tuple[Sequence[float], Sequence[float]]],
    current_xyz_m: Sequence[float],
    thresholds: Thresholds,
) -> dict[str, Any]:
    count = len(poses)
    checks: dict[str, dict[str, Any]] = {
        "min_samples": {"ok": count >= thresholds.min_samples, "value": count, "limit": thresholds.min_samples},
    }
    if count < 3:
        return {"solved": False, "applicable": False, "applicable_new": False, "checks": checks, "residuals_mm": []}
    rotations = [rotation_matrix(quaternion) for _, quaternion in poses]
    positions = [np.asarray(position, dtype=float).reshape(3) for position, _ in poses]
    matrix = np.vstack([np.hstack([rotation, -np.eye(3)]) for rotation in rotations])
    vector = -np.concatenate(positions)
    solution, *_ = np.linalg.lstsq(matrix, vector, rcond=None)
    tool, tip = solution[:3], solution[3:]
    residuals = [float(np.linalg.norm(rotation @ tool + position - tip)) * 1000.0
                 for rotation, position in zip(rotations, positions)]
    rms = math.sqrt(sum(value * value for value in residuals) / count)
    condition = float(np.linalg.cond(matrix))
    condition_value = condition if math.isfinite(condition) else None
    spread = max(_relative_angle_deg(a, b) for a, b in itertools.combinations(rotations, 2))
    delta = tool - np.asarray(current_xyz_m, dtype=float).reshape(3)
    delta_norm = float(np.linalg.norm(delta))
    checks["rms_mm"] = {"ok": rms <= thresholds.max_rms_mm, "value": rms, "limit": thresholds.max_rms_mm}
    checks["condition"] = {
        "ok": condition_value is not None and condition_value <= thresholds.max_condition,
        "value": condition_value, "limit": thresholds.max_condition,
    }
    checks["delta_m"] = {"ok": delta_norm <= thresholds.max_delta_m, "value": delta_norm,
                         "limit": thresholds.max_delta_m}
    offset = float(np.linalg.norm(tool))
    checks["offset_m"] = {"ok": offset <= thresholds.max_new_tool_offset_m, "value": offset,
                          "limit": thresholds.max_new_tool_offset_m}
    return {
        "solved": True,
        "applicable": all(checks[gate]["ok"] for gate in OVERWRITE_GATES),
        "applicable_new": all(checks[gate]["ok"] for gate in NEW_TOOL_GATES),
        "checks": checks,
        "xyz_m": tool.tolist(),
        "tip_base_m": tip.tolist(),
        "delta_m": delta.tolist(),
        "offset_m": offset,
        "residuals_mm": residuals,
        "rms_mm": rms,
        "max_mm": max(residuals),
        "condition": condition_value,
        "max_rotation_spread_deg": spread,
    }
