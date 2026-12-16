"""Test helpers shared by pose6d_grasp_tables, pose6d_perception and realman_web_control tests."""

from __future__ import annotations

import math

import numpy as np

from .posemarker.io import SCHEMA


def _obj(vertices, faces) -> str:
    lines = [f"v {x:.9g} {y:.9g} {z:.9g}" for x, y, z in vertices]
    lines += ["f " + " ".join(str(i + 1) for i in face) for face in faces]
    return "\n".join(lines) + "\n"


def box_obj(sx: float, sy: float, sz: float, center=(0.0, 0.0, 0.0)) -> str:
    """Closed axis-aligned box centred on *center*, outward-facing quads (OBJ text)."""
    cx, cy, cz = center
    vertices = [(cx + x, cy + y, cz + z)
                for x in (-sx / 2, sx / 2) for y in (-sy / 2, sy / 2) for z in (-sz / 2, sz / 2)]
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


def hand_built_table(poses, *, widths, scores, entry_depths=None, closure_ok=None, mesh_sha256="0" * 64, pad_offsets=None):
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
        "pad_offset_m": np.zeros(n) if pad_offsets is None else np.asarray(pad_offsets, dtype=np.float64).reshape(n),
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
