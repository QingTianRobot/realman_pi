"""Swept-volume check of the open gripper against one depth image (pure numpy + cv2, no rclpy).

Boxes are axis-aligned in the grasp frame G (+y closing, +z approach toward the fingertips, origin between the
pads). Each box is stretched back along -z by the approach distance, so one box covers the straight approach
from the prepare pose to the grasp. Every pixel ray through a box is compared with the measured depth: a valid
depth at or in front of the box's far side is a hit (something in the path, or standing above it), unless the
pixel is the target's own surface. Box parts nearer than ``near_plane_m`` (or behind the camera) are not
observable and are ignored, like the wrist when it leaves the image. A wrist camera also sees the robot's own
jaws and bracket a few centimetres away: pixels nearer than ``self_view_max_depth_m`` (0 = off) are treated
like the target's own pixels, never a hit and counted as observed.

With ``observed_tip_length_m`` > 0 only that fingertip end of the finger boxes must have depth (the palm and
the back of the approach often look at holes in a dark belt); 0 checks the whole finger and palm sweep. Given a
``support_plane`` (``support_plane.fit_support_plane``), a fingertip corner less than ``support_clearance_m``
above it is a ``support`` collision whatever the depth pixels say: the belt's own depth is too noisy for that.
"""

from __future__ import annotations

from functools import lru_cache
import math

import numpy as np

DEFAULTS = {"depth_tolerance_m": 0.002, "minimum_cluster_pixels": 3, "minimum_observed_fraction": 0.8,
            "maximum_roi_pixels": 100000, "near_plane_m": 0.05, "self_view_max_depth_m": 0.0,
            "observed_tip_length_m": 0.0, "support_clearance_m": 0.0}
OBSERVED_PARTS = ("finger", "palm")


def swept_boxes(gripper_model, opening_m, pad_offset_m, back_m, wrist_boxes=()):
    """[(part, lo, hi)] in G: fingers and palm of ``GripperModel.boxes_G`` plus the TCP-frame wrist boxes
    (TCP = G Tz(-pad_offset_m)), each stretched ``back_m`` toward -z."""
    boxes = []
    for name, (lo, hi) in gripper_model.boxes_G(opening_m, pad_offset_m).items():
        boxes.append(("finger" if name.startswith("finger") else "palm", lo, hi))
    for box in wrist_boxes:
        centre = np.asarray(box["center_m"], dtype=np.float64) - np.array([0.0, 0.0, pad_offset_m])
        half = 0.5 * np.asarray(box["size_m"], dtype=np.float64)
        boxes.append(("wrist", centre - half, centre + half))
    back = np.array([0.0, 0.0, float(back_m)])
    return [(part, np.asarray(lo, dtype=np.float64) - back, np.asarray(hi, dtype=np.float64)) for part, lo, hi in boxes]


@lru_cache(maxsize=4)
def _rays(K_bytes: bytes, height: int, width: int) -> np.ndarray:
    K = np.frombuffer(K_bytes, dtype=np.float64).reshape(3, 3)
    u, v = np.meshgrid(np.arange(width, dtype=np.float64), np.arange(height, dtype=np.float64))
    rays = np.stack([(u - K[0, 2]) / K[0, 0], (v - K[1, 2]) / K[1, 1], np.ones_like(u)], axis=-1)
    rays.setflags(write=False)
    return rays


def camera_rays(K, shape) -> np.ndarray:
    """(H, W, 3) ray directions with z = 1, so a ray parameter equals the camera z depth."""
    return _rays(np.ascontiguousarray(K, dtype=np.float64).tobytes(), int(shape[0]), int(shape[1]))


def ray_box_intervals(origin, directions, lo, hi):
    """Slab test of rays ``origin + t * directions`` against the box [lo, hi]: (near, far), near >= far = miss."""
    directions = np.where(np.abs(directions) < 1e-12, 1e-12, directions)
    inverse = 1.0 / directions
    t1 = (np.asarray(lo) - origin) * inverse
    t2 = (np.asarray(hi) - origin) * inverse
    return np.minimum(t1, t2).max(axis=-1), np.maximum(t1, t2).min(axis=-1)


def _roi(K, T, boxes, near_plane, shape):
    """(v0, v1, u0, u1) covering every box's projection; the whole image when a corner is behind the near plane."""
    height, width = shape
    corners = []
    for _, lo, hi in boxes:
        grid = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
        corners.append(grid @ T[:3, :3].T + T[:3, 3])
    points = np.concatenate(corners)
    if np.any(points[:, 2] < near_plane):
        return 0, height, 0, width
    u = K[0, 0] * points[:, 0] / points[:, 2] + K[0, 2]
    v = K[1, 1] * points[:, 1] / points[:, 2] + K[1, 2]
    u0, u1 = max(0, int(math.floor(u.min()))), min(width, int(math.ceil(u.max())) + 1)
    v0, v1 = max(0, int(math.floor(v.min()))), min(height, int(math.ceil(v.max())) + 1)
    if u0 >= u1 or v0 >= v1:
        return None
    return v0, v1, u0, u1


def fingertip_clearance(T_camera_grasp, boxes, plane):
    """Height (m) of the lowest fingertip corner above ``plane`` at the grasp pose, or None without fingers.

    The fingertip face of each finger box is its +z face (``swept_boxes`` stretches boxes toward -z only)."""
    T = np.asarray(T_camera_grasp, dtype=np.float64)
    normal = np.asarray(plane["normal"], dtype=np.float64)
    heights = [float(normal @ (T[:3, :3] @ np.array([x, y, hi[2]]) + T[:3, 3]) + plane["offset"])
               for part, lo, hi in boxes if part == "finger" for x in (lo[0], hi[0]) for y in (lo[1], hi[1])]
    return min(heights) if heights else None


def _largest_cluster(cv2, hit) -> int:
    if not hit.any():
        return 0
    _, _, stats, _ = cv2.connectedComponentsWithStats(hit.astype(np.uint8), connectivity=8)
    return int(stats[1:, cv2.CC_STAT_AREA].max())


def check_sweep(depth_m, K, T_camera_grasp, boxes, self_mask=None, config=None, support_plane=None) -> dict:
    """Ray-test the swept ``boxes`` (from ``swept_boxes``) at grasp pose ``T_camera_grasp`` against ``depth_m``.

    ``self_mask`` (H, W bool) marks the target's own pixels, which never count; nor do pixels nearer than
    ``self_view_max_depth_m`` (the robot itself in a wrist camera). Returns ``status`` clear,
    collision (``part`` = the part with the largest hit cluster, ``pixels`` its size) or unobserved (too little
    valid depth over the observed silhouette). With ``support_plane``, a fingertip below the support's clearance is
    a ``support`` collision first, and ``support_clearance_m`` reports the lowest fingertip corner's height."""
    import cv2

    cfg = {**DEFAULTS, **(config or {})}
    depth = np.asarray(depth_m, dtype=np.float64)
    K = np.asarray(K, dtype=np.float64)
    T = np.asarray(T_camera_grasp, dtype=np.float64)
    near_plane = float(cfg["near_plane_m"])
    result = {"status": "unobserved", "part": None, "pixels": 0, "observed_fraction": 0.0,
              "reason": "DEPTH_MISSING_OR_OCCLUDED"}
    if support_plane is not None:
        clearance = fingertip_clearance(T, boxes, support_plane)
        result["support_clearance_m"] = clearance
        if clearance is not None and clearance < float(cfg["support_clearance_m"]):
            return {**result, "status": "collision", "part": "support", "reason": "GRASP_PATH_COLLISION"}
    roi = _roi(K, T, boxes, near_plane, depth.shape)
    if roi is None:
        return result
    v0, v1, u0, u1 = roi
    stride = max(1, math.ceil(math.sqrt((v1 - v0) * (u1 - u0) / cfg["maximum_roi_pixels"])))
    window = (slice(v0, v1, stride), slice(u0, u1, stride))
    rays = camera_rays(K, depth.shape)[window]
    d = depth[window]
    own = np.zeros(d.shape, bool) if self_mask is None else np.asarray(self_mask, bool)[window]
    valid = np.isfinite(d) & (d > 0.001)
    self_view = float(cfg["self_view_max_depth_m"])
    if self_view > 0:
        own = own | (valid & (d < self_view))      # the robot's own gripper in a wrist camera's view
    R = T[:3, :3]
    origin = -R.T @ T[:3, 3]                    # camera centre in G
    directions = rays @ R                       # R^T r for every ray (row form)
    tolerance = float(cfg["depth_tolerance_m"])
    tip_length = float(cfg["observed_tip_length_m"])
    hits, crossed, tips = {}, {}, np.zeros(d.shape, bool)
    for part, lo, hi in boxes:
        near, far = ray_box_intervals(origin, directions, lo, hi)
        through = far > np.maximum(near, near_plane)
        hits[part] = hits.get(part, np.zeros(d.shape, bool)) | (through & valid & ~own & (d <= far + tolerance))
        crossed[part] = crossed.get(part, np.zeros(d.shape, bool)) | through
        if part == "finger" and tip_length > 0:
            tip_lo = np.array(lo, dtype=np.float64)
            tip_lo[2] = max(tip_lo[2], float(hi[2]) - tip_length)
            tip_near, tip_far = ray_box_intervals(origin, directions, tip_lo, hi)
            tips |= tip_far > np.maximum(tip_near, near_plane)
    sizes = {part: _largest_cluster(cv2, hit) for part, hit in hits.items()}
    part = max(sizes, key=sizes.get, default=None)
    if part is not None and sizes[part] >= cfg["minimum_cluster_pixels"]:
        return {**result, "status": "collision", "part": part, "pixels": sizes[part], "reason": "GRASP_PATH_COLLISION"}
    silhouette = np.zeros(d.shape, bool)
    for name in OBSERVED_PARTS:
        silhouette |= crossed.get(name, False)
    if tip_length > 0:
        silhouette = tips
    total = int(silhouette.sum())
    fraction = float((silhouette & (valid | own)).sum()) / total if total else 0.0
    result["observed_fraction"] = fraction
    if fraction < cfg["minimum_observed_fraction"]:
        return result
    return {**result, "status": "clear", "reason": None}
