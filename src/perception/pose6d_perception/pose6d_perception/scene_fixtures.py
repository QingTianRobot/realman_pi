"""Synthetic depth scenes for tests: boxes ray-cast into a pinhole depth image (no rclpy, no cv2)."""

from __future__ import annotations

import math

import numpy as np

from .gripper_sweep import camera_rays, ray_box_intervals

K = np.array([[500.0, 0.0, 100.0], [0.0, 500.0, 100.0], [0.0, 0.0, 1.0]])   # 1 mm per pixel at 0.5 m
SHAPE = (200, 200)
# Camera 1 m above the base origin looking straight down (camera +Z = base -Z).
BASE_CAMERA = np.array([[1., 0, 0, 0], [0, -1., 0, 0], [0, 0, -1., 1.], [0, 0, 0, 1.]])


def pose(xyz=(0.0, 0.0, 0.5), yaw_deg: float = 0.0, pitch_deg: float = 0.0) -> np.ndarray:
    """4x4 pose in the camera frame: rotation about camera z by ``yaw_deg``, then about the new y by ``pitch_deg``."""
    c, s = math.cos(math.radians(yaw_deg)), math.sin(math.radians(yaw_deg))
    cp, sp = math.cos(math.radians(pitch_deg)), math.sin(math.radians(pitch_deg))
    T = np.eye(4)
    T[:3, :3] = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]]) @ np.array([[cp, 0, sp], [0, 1, 0], [-sp, 0, cp]])
    T[:3, 3] = xyz
    return T


def object_box(T_camera_object, size_m):
    """(T_camera_box, size) of a box object whose frame sits on the centre of its camera-facing face, the body
    extending along object +z (object z from 0 to size z), like the pose6d test meshes."""
    shift = np.eye(4)
    shift[2, 3] = 0.5 * size_m[2]
    return np.asarray(T_camera_object, dtype=np.float64) @ shift, tuple(size_m)


def render(boxes, *, K=K, shape=SHAPE, floor_m=None):
    """Depth (float32, 0 = no return) and labels (int16: box index, -1 floor, -2 nothing) of ``boxes`` given as
    (T_camera_box, size_m) with each box centred on its frame; ``floor_m`` adds a plane at that camera depth."""
    rays = camera_rays(K, shape)
    depth = np.full(shape, np.inf)
    labels = np.full(shape, -2, np.int16)
    if floor_m is not None:
        depth[:] = floor_m
        labels[:] = -1
    for index, (T, size) in enumerate(boxes):
        T = np.asarray(T, dtype=np.float64)
        half = 0.5 * np.asarray(size, dtype=np.float64)
        near, far = ray_box_intervals(-T[:3, :3].T @ T[:3, 3], rays @ T[:3, :3], -half, half)
        hit = (far > near) & (near > 0) & (near < depth)
        depth[hit] = near[hit]
        labels[hit] = index
    depth[~np.isfinite(depth)] = 0
    return depth.astype(np.float32), labels
