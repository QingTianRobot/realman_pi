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
TIP_PENALTY = 0.3  # score x (1 - 0.3 * offset / half pad length)


class MeshError(ValueError):
    """The mesh cannot be used; the message is shown to the operator."""


def _pad_offsets(value) -> tuple:
    """1 to 5 increasing offsets in metres, each in [0, 0.03) (a 60 mm pad's half length)."""
    if (not isinstance(value, (list, tuple)) or not 1 <= len(value) <= 5
            or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v < 0.03 for v in value)
            or list(value) != sorted(set(value))):
        raise ValueError("grasp_tables.pad_offsets_m must be 1 to 5 increasing offsets in metres, each 0 <= v < 0.03")
    return tuple(float(v) for v in value)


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
    pad_offsets_m: tuple = (0.0, 0.010, 0.020)

    @classmethod
    def from_config(cls, section: dict | None) -> "GeneratorParams":
        """Read the generator keys of config ``grasp_tables:``; other keys (table_check_limit) are ignored."""
        values = {}
        for field in fields(cls):
            if field.name not in (section or {}):
                continue
            value, default = section[field.name], field.default
            if field.name == "pad_offsets_m":
                values[field.name] = _pad_offsets(value)
                continue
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
    offsets = np.asarray(params.pad_offsets_m, dtype=np.float64)
    reasons = np.empty((len(offsets), len(R)), dtype="<U40")
    entry = np.empty(len(R))
    chunk = max(1, 2_000_000 // len(dense))
    for start in range(0, len(R), chunk):
        stop = min(len(R), start + chunk)
        local = (dense[None, :, :] - centre[start:stop, None, :]) @ R[start:stop]
        for j, offset in enumerate(offsets):
            # the entry depth is measured from G, so every offset returns the same value
            reasons[j, start:stop], entry[start:stop] = gripper.classify(
                local, width[start:stop], opening[start:stop], np.full(stop - start, offset))
        report_progress(0.55 + 0.35 * stop / len(R), "检查夹爪碰撞")

    def rep(name):
        return np.repeat(pairs[name], steps, axis=0)

    p, q, n_p, n_q, friction = rep("p"), rep("q"), rep("n_p"), rep("n_q"), rep("friction")
    flipped = R.copy()
    flipped[:, :, :2] *= -1                      # roll 180 deg about z: +y toward q
    cos_limit = math.cos(math.atan(params.friction_mu))
    friction_margin = np.clip((friction - cos_limit) / (1 - cos_limit), 0, 1)
    span = gripper.max_width_m - params.min_width_m
    width_margin = np.clip(np.minimum(width - params.min_width_m, gripper.max_width_m - width) / (0.5 * span), 0, 1)
    palm_margin = np.clip(1 - entry / gripper.palm_face_m, 0, 1)
    score = 0.5 * friction_margin + 0.3 * width_margin + 0.2 * palm_margin
    penalty = 1 - TIP_PENALTY * offsets / (0.5 * gripper.pad_length_m)
    passing = reasons == ""                      # (offsets, poses)
    best = np.argmax(passing, axis=0)            # smallest passing offset (offsets increase); 0 when none pass

    def rows(pose, off, roll):
        """Table rows for pose indices ``pose`` at offset indices ``off`` and jaw roll 0/1 ``roll``."""
        swap = (roll == 1)[:, None, None]
        T = np.tile(np.eye(4), (len(pose), 1, 1))
        T[:, :3, :3] = np.where(swap, flipped[pose], R[pose])
        T[:, :3, 3] = centre[pose]
        approach = T[:, :3, 2]
        contacts = np.stack([p[pose], q[pose]], 1)
        normals = np.stack([n_p[pose], n_q[pose]], 1)
        return {
            "grasp_id": np.arange(len(pose), dtype=np.int64),
            "T_O_G": T,
            "contact_points_O": np.where(swap, contacts[:, ::-1], contacts),
            "contact_normals_O": np.where(swap, normals[:, ::-1], normals),
            "approach_O": approach.copy(),
            "contact_width_m": width[pose],
            "pregrasp_opening_m": opening[pose],
            "pad_offset_m": offsets[off],
            "approach_angle_from_down_deg": np.degrees(np.arccos(np.clip(-approach[:, 2], -1, 1))),
            "antipodal_margin": friction_margin[pose],
            "pad_edge_margin_m": np.full(len(pose), 0.5 * gripper.pad_width_m),
            "score": score[pose] * penalty[off],
            "closure_ok": passing[off, pose],
            "stage": np.full(len(pose), STAGE, dtype="<U16"),
            "reject_reason": reasons[off, pose],
            "entry_depth_m": entry[pose],
        }

    # NMS compares closing axes without sign, so it would drop each grasp's roll twin; it also must not drop a
    # pose's other offsets. Select on one row per pose (first roll, best passing offset), then emit every
    # passing offset of each kept pose with both rolls.
    n = len(R)
    first = rows(np.arange(n), best, np.zeros(n, dtype=np.int64))
    asset = GraspAsset(name="", root=Path("."), mesh=Mesh(vertices, faces), collision=None, grasps=first, meta={})
    kept = asset.select(closure_ok=True, top_k=params.max_grasps // 2, diverse=True,
                        min_dist_m=params.nms_distance_m, min_angle_deg=params.nms_angle_deg)
    kept_pose = np.array([i for i in kept for _ in np.flatnonzero(passing[:, i])], dtype=np.int64)
    kept_off = np.array([j for i in kept for j in np.flatnonzero(passing[:, i])], dtype=np.int64)
    failed = ~passing.any(axis=0)
    rejected = np.flatnonzero(failed)
    rejected = rejected[np.argsort(-score[rejected], kind="stable")][:params.max_rejected // 2]
    pose = np.repeat(np.concatenate([kept_pose, rejected]), 2).astype(np.int64)
    off = np.repeat(np.concatenate([kept_off, np.zeros(len(rejected), np.int64)]), 2).astype(np.int64)
    roll = np.tile(np.array([0, 1], dtype=np.int64), len(pose) // 2)
    result = rows(pose, off, roll)
    failed_reasons = reasons[0][failed]
    report.update(passing=int(2 * len(kept_pose)), rejected=int(2 * len(rejected)),
                  rejected_by={reason: 2 * int(np.count_nonzero(failed_reasons == reason))  # both roll variants
                               for reason in REASONS if np.any(failed_reasons == reason)})
    report_progress(1.0, "完成")
    return result, report
