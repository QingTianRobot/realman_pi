"""The target's own surface in the depth image (pure numpy + cv2, no rclpy).

Dense surface samples of the object mesh (the grasp generator's area-weighted sampler with its ``n_dense`` and
``seed``) are posed with the WAPR pose and splatted into a min-depth z-buffer. The render marks the target's own
depth pixels (ignored by the gripper sweep), finds objects lying on the target (inside the convex hull of its
SAM mask, measured depth clearly in front of the rendered surface) and gives the object's top in the base frame.
"""

from __future__ import annotations

import math

import numpy as np

from pose6d_grasp_tables.generator import GeneratorParams, prepare_mesh, sample_surface
from pose6d_grasp_tables.posemarker.io import load_obj

DEFAULTS = {"self_mask_dilation_px": 5, "self_tolerance_m": 0.004, "cover_tolerance_m": 0.006,
            "cover_minimum_pixels": 30, "near_plane_m": 0.05,
            "self_view_max_depth_m": 0.0, "self_edge_px": 0, "self_edge_min_height_m": 0.008,
            "self_edge_max_rise_m": 0.0,
            "observed_tip_length_m": 0.0, "support_clearance_m": 0.0}
_SAMPLES: dict = {}


def validate_clutter_config(section) -> dict:
    """Return ``grasp_collision`` with the clutter keys filled from DEFAULTS and checked."""
    values = {**DEFAULTS, **(section or {})}
    for key in ("self_mask_dilation_px", "cover_minimum_pixels"):
        if type(values[key]) is not int or values[key] < 1:
            raise ValueError(f"grasp_collision.{key} must be an integer >= 1")
    for key in ("self_tolerance_m", "cover_tolerance_m", "near_plane_m"):
        value = values[key]
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"grasp_collision.{key} must be a positive finite number")
        values[key] = float(value)
    for key in ("self_view_max_depth_m", "observed_tip_length_m", "support_clearance_m", "self_edge_max_rise_m"):
        value = values[key]
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"grasp_collision.{key} must be a finite number >= 0 (0 = off)")
        values[key] = float(value)
    if type(values["self_edge_px"]) is not int or values["self_edge_px"] < 0:
        raise ValueError("grasp_collision.self_edge_px must be an integer >= 0 (0 = off)")
    value = values["self_edge_min_height_m"]
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError("grasp_collision.self_edge_min_height_m must be a positive finite number")
    values["self_edge_min_height_m"] = float(value)
    return values


def dense_samples(model: dict, generator_section=None) -> np.ndarray:
    """(N, 3) surface samples in the object frame (metres), cached per mesh hash, scale, count and seed."""
    params = GeneratorParams.from_config(generator_section)
    scale = float(model.get("mesh_scale_to_m") or 1.0)
    key = (model["model_sha256"], scale, params.n_dense, params.seed)
    if key not in _SAMPLES:
        mesh = load_obj(model["mesh_path"])
        vertices, faces, _ = prepare_mesh(mesh.vertices * scale, mesh.faces)
        points, _ = sample_surface(vertices, faces, params.n_dense, np.random.default_rng(params.seed))
        points.setflags(write=False)
        _SAMPLES[key] = points
    return _SAMPLES[key]


def render_depth(samples_O, T_camera_object, K, shape) -> np.ndarray:
    """Min-depth z-buffer of the posed samples (inf where there is no surface), gaps closed by a 3x3 min filter."""
    import cv2

    T = np.asarray(T_camera_object, dtype=np.float64)
    K = np.asarray(K, dtype=np.float64)
    points = np.asarray(samples_O, dtype=np.float64) @ T[:3, :3].T + T[:3, 3]
    points = points[points[:, 2] > 1e-3]
    u = np.round(K[0, 0] * points[:, 0] / points[:, 2] + K[0, 2]).astype(np.int64)
    v = np.round(K[1, 1] * points[:, 1] / points[:, 2] + K[1, 2]).astype(np.int64)
    inside = (u >= 0) & (u < shape[1]) & (v >= 0) & (v < shape[0])
    depth = np.full(shape, np.inf, np.float32)
    np.minimum.at(depth, (v[inside], u[inside]), points[inside, 2].astype(np.float32))
    depth = cv2.erode(depth, np.ones((3, 3), np.uint8))
    depth[depth >= np.finfo(np.float32).max] = np.inf      # cv2.erode saturates inf to FLT_MAX
    return depth


def self_pixels(depth_m, rendered, mask, config, *, K=None, support_plane=None, others=None) -> np.ndarray:
    """Pixels near the target's mask whose measured depth matches the rendered surface.

    With ``self_edge_px`` > 0, a ``support_plane`` and ``K``, pixels up to that far outside the rendered target
    (or its mask) count too when they are no nearer than the target's rendered top (- self_tolerance_m) and at
    least ``self_edge_min_height_m`` above the support: the depth camera smears an object's height a few pixels
    outward, so the belt right beside the target reads as tall as the target. ``others`` (the other detected
    instances' masks) are never the target's own. With ``self_edge_max_rise_m`` > 0, a band pixel must also be
    no more than that nearer the camera than the nearest measured pixel of the target's mask within
    ``self_edge_px``: a smear lies between the target's surface and the belt, never above it, while an
    undetected neighbour standing as tall as the target or taller does (2026-12-12 SJD run 14: such a neighbour
    filled the outer finger's path of a 9 mm base grasp and was taken for the target's edge)."""
    import cv2

    size = 2 * int(config["self_mask_dilation_px"]) + 1
    near_mask = cv2.dilate(np.asarray(mask, np.uint8), np.ones((size, size), np.uint8)) > 0
    depth = np.asarray(depth_m, dtype=np.float64)
    drawn = np.isfinite(rendered)
    valid = depth > 0.001
    own = near_mask & drawn & valid & (np.abs(depth - np.where(drawn, rendered, 0.0)) <= config["self_tolerance_m"])
    edge = int(config.get("self_edge_px", 0))
    if edge > 0 and support_plane is not None and K is not None and drawn.any():
        size = 2 * edge + 1
        band = (cv2.dilate((drawn | np.asarray(mask, bool)).astype(np.uint8), np.ones((size, size), np.uint8)) > 0)
        band &= ~drawn & valid & (depth >= float(rendered[drawn].min()) - config["self_tolerance_m"])
        rise = float(config.get("self_edge_max_rise_m", 0.0))
        if rise > 0:
            measured = np.where(np.asarray(mask, bool) & valid, depth, np.inf).astype(np.float32)
            nearest = cv2.erode(measured, np.ones((size, size), np.uint8))
            nearest[nearest >= np.finfo(np.float32).max] = np.inf      # cv2.erode saturates inf to FLT_MAX
            band &= depth >= nearest - rise
        vs, us = np.nonzero(band)
        if len(vs):
            K = np.asarray(K, dtype=np.float64)
            z = depth[vs, us]
            points = np.stack([(us - K[0, 2]) / K[0, 0] * z, (vs - K[1, 2]) / K[1, 1] * z, z], -1)
            heights = points @ np.asarray(support_plane["normal"], dtype=np.float64) + support_plane["offset"]
            raised = heights >= config["self_edge_min_height_m"]
            own[vs[raised], us[raised]] = True
    if others is not None:
        own &= ~np.asarray(others, bool)
    return own


def _hull(cv2, mask) -> np.ndarray:
    hull = np.zeros(np.shape(mask), np.uint8)
    points = cv2.findNonZero(np.asarray(mask, np.uint8))
    if points is not None:
        cv2.fillConvexPoly(hull, cv2.convexHull(points), 1)
    return hull > 0


def covered_check(depth_m, rendered, mask, config) -> dict:
    """Largest cluster of pixels inside the mask's convex hull that are clearly in front of the rendered target.

    The render is min-filtered over a (2 * self_mask_dilation_px + 1) square first, so a pixel only counts when it
    is in front of the nearest rendered surface in its neighbourhood. On oblique views a few-mm pose error moves
    the rendered side face onto the measured top; the neighbourhood minimum absorbs that shift.
    """
    import cv2

    size = 2 * int(config["self_mask_dilation_px"]) + 1
    nearest = cv2.erode(np.asarray(rendered, np.float32), np.ones((size, size), np.uint8))
    nearest[nearest >= np.finfo(np.float32).max] = np.inf      # cv2.erode saturates inf to FLT_MAX
    depth = np.asarray(depth_m, dtype=np.float64)
    on_top = (_hull(cv2, mask) & np.isfinite(nearest) & (depth > 0.001)
              & (depth < nearest - config["cover_tolerance_m"]))
    pixels = 0
    if on_top.any():
        _, _, stats, _ = cv2.connectedComponentsWithStats(on_top.astype(np.uint8), connectivity=8)
        pixels = int(stats[1:, cv2.CC_STAT_AREA].max())
    return {"pixels": pixels, "rejected": pixels >= config["cover_minimum_pixels"]}


def object_top_z(samples_O, T_base_object) -> float:
    """Highest sample of the posed object along base z."""
    T = np.asarray(T_base_object, dtype=np.float64)
    return float((np.asarray(samples_O) @ T[:3, :3].T + T[:3, 3])[:, 2].max())
