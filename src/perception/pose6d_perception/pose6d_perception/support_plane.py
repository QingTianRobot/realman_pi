"""The surface the objects rest on (a belt or table), fitted to one depth frame (pure numpy, no rclpy).

A wrist camera's depth on a dark belt scatters by +-2 cm pixel to pixel, too much to tell whether a fingertip
clears the belt by a few millimetres. One plane fitted to the whole frame averages that out. The plane is
``normal . p + offset = 0`` in the camera frame with ``normal`` pointing toward the camera, so
``height_above`` is positive above the belt.
"""

from __future__ import annotations

import math

import numpy as np

INLIER_M = 0.015            # RANSAC inlier band (wider than a mm-accurate plane: the depth noise is large)
ITERATIONS = 200
STRIDE = 4                  # fit on every 4th pixel in each direction
MINIMUM_FRACTION = 0.15     # of the sampled valid pixels on the plane (the belt is ~30% of an SJD wrist frame)
MAXIMUM_TILT_DEG = 60.0     # a support seen more edge-on than this from the camera is not trusted
MINIMUM_POINTS = 50
SEED = 0
TARGET_HEIGHT_M = (-0.01, 0.08)   # the target's median height above a plane that carries it


def height_above(plane, point) -> float:
    """Signed distance (m) of a camera-frame point above the plane."""
    return float(np.dot(plane["normal"], np.asarray(point, dtype=np.float64)) + plane["offset"])


def fit_support_plane(depth_m, K, exclude=None, minimum_depth_m=0.0):
    """Dominant plane of the frame or None: RANSAC on a pixel grid, then a least-squares refit on its inliers.

    ``exclude`` (H, W bool) removes pixels from the fit (the detected objects); pixels nearer than
    ``minimum_depth_m`` (the robot's own gripper in a wrist camera) are ignored too. Returns
    {"normal", "offset", "inliers", "fraction"}.
    """
    depth = np.asarray(depth_m, dtype=np.float64)
    K = np.asarray(K, dtype=np.float64)
    keep = np.isfinite(depth) & (depth > max(0.001, float(minimum_depth_m)))
    if exclude is not None:
        keep &= ~np.asarray(exclude, bool)
    vs, us = np.nonzero(keep[::STRIDE, ::STRIDE])
    vs, us = vs * STRIDE, us * STRIDE
    if len(vs) < MINIMUM_POINTS:
        return None
    z = depth[vs, us]
    points = np.stack([(us - K[0, 2]) / K[0, 0] * z, (vs - K[1, 2]) / K[1, 1] * z, z], -1)
    rng = np.random.default_rng(SEED)
    best_count, best = 0, None
    for _ in range(ITERATIONS):
        a, b, c = points[rng.choice(len(points), 3, replace=False)]
        normal = np.cross(b - a, c - a)
        length = np.linalg.norm(normal)
        if length < 1e-9:
            continue
        normal /= length
        count = int((np.abs(points @ normal - normal @ a) < INLIER_M).sum())
        if count > best_count:
            best_count, best = count, (normal, -normal @ a)
    if best is None or best_count < max(MINIMUM_POINTS, MINIMUM_FRACTION * len(points)):
        return None
    normal, offset = best
    inliers = points[np.abs(points @ normal + offset) < INLIER_M]
    centre = inliers.mean(axis=0)
    normal = np.linalg.svd(inliers - centre, full_matrices=False)[2][-1]
    if normal[2] > 0:
        normal = -normal                       # toward the camera (the camera looks along +z)
    if math.degrees(math.acos(min(1.0, -normal[2]))) > MAXIMUM_TILT_DEG:
        return None
    offset = -float(normal @ centre)
    return {"normal": normal.tolist(), "offset": offset, "inliers": int(len(inliers)),
            "fraction": float(len(inliers)) / len(points)}


def supports(plane, depth_m, K, mask) -> bool:
    """Whether ``plane`` lies under the target: the median height of its valid mask pixels above the plane
    is within TARGET_HEIGHT_M. Keeps a wall, the floor beside the belt or a shelf from standing in for it."""
    depth = np.asarray(depth_m, dtype=np.float64)
    keep = np.asarray(mask, bool) & np.isfinite(depth) & (depth > 0.001)
    vs, us = np.nonzero(keep)
    if not len(vs):
        return False
    K = np.asarray(K, dtype=np.float64)
    z = depth[vs, us]
    points = np.stack([(us - K[0, 2]) / K[0, 0] * z, (vs - K[1, 2]) / K[1, 1] * z, z], -1)
    height = float(np.median(points @ np.asarray(plane["normal"], dtype=np.float64) + plane["offset"]))
    return TARGET_HEIGHT_M[0] <= height <= TARGET_HEIGHT_M[1]
