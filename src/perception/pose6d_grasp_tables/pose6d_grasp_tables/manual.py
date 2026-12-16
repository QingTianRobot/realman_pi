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
    """A finite 3-vector from a JSON list or array, or AnnotationError naming *name*."""
    array = None
    if isinstance(value, (list, tuple, np.ndarray)):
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
    p, q = vector3(p, "p"), vector3(q, "q")
    R = turn(base_frame(p, q, approach), angle_deg)
    centre = 0.5 * (p + q) + shift_m * R[:, 0]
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
        return ManualGrasp(T_O_G=T.copy(), angle_deg=angle_deg, shift_m=shift_m, reason=reason, **fields)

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
    # each 10 deg turn counts as much as a 3 mm shift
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
