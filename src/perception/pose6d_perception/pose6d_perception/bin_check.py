"""A fixed bin as oriented boxes in <arm>/base_link and the gripper's swept boxes against it (pure numpy).

The bin frame sits at the centre of the inner floor, z up, yawed by ``yaw_deg``. The floor and four walls are
boxes grown by ``floor_margin_m`` and ``margin_m``; each swept gripper box (axis-aligned in G) is tested
against them with the separating-axis test for oriented boxes. The prepare TCP must lie inside the opening
(shrunk by ``margin_m``) and above the rim.
"""

from __future__ import annotations

import math

import numpy as np


def _number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def validate_bin_config(section, profile_name: str) -> dict:
    """Check one profile's ``bin:`` block and return it with float values and default margins."""
    where = f"profile {profile_name} bin"
    if not isinstance(section, dict):
        raise ValueError(f"{where} must be a mapping")
    pose = section.get("pose_base")
    if not isinstance(pose, dict):
        raise ValueError(f"{where}.pose_base must be a mapping with x, y, z, yaw_deg")
    for key in ("x", "y", "z", "yaw_deg"):
        if not _number(pose.get(key)):
            raise ValueError(f"{where}.pose_base.{key} must be a finite number")
    size = section.get("inner_size_m")
    if (not isinstance(size, (list, tuple)) or len(size) != 3
            or not all(_number(value) and value > 0 for value in size)):
        raise ValueError(f"{where}.inner_size_m must be three positive numbers [x, y, depth]")
    thickness = section.get("wall_thickness_m")
    if not _number(thickness) or thickness <= 0:
        raise ValueError(f"{where}.wall_thickness_m must be a positive number")
    margins = {}
    for key, default in (("margin_m", 0.010), ("floor_margin_m", 0.003)):
        value = section.get(key, default)
        if not _number(value) or value < 0:
            raise ValueError(f"{where}.{key} must be a finite non-negative number")
        margins[key] = float(value)
    return {"pose_base": {key: float(pose[key]) for key in ("x", "y", "z", "yaw_deg")},
            "inner_size_m": [float(value) for value in size], "wall_thickness_m": float(thickness), **margins}


def bin_frame(cfg: dict) -> np.ndarray:
    pose = cfg["pose_base"]
    yaw = math.radians(pose["yaw_deg"])
    T = np.eye(4)
    T[:3, :3] = [[math.cos(yaw), -math.sin(yaw), 0], [math.sin(yaw), math.cos(yaw), 0], [0, 0, 1]]
    T[:3, 3] = [pose["x"], pose["y"], pose["z"]]
    return T


def wall_boxes(cfg: dict) -> list:
    """[(name, T_base_box, half_extents)] of the floor and four walls, grown by their margins."""
    T_bin = bin_frame(cfg)
    lx, ly, lz = cfg["inner_size_m"]
    t, margin, floor_margin = cfg["wall_thickness_m"], cfg["margin_m"], cfg["floor_margin_m"]
    specs = [("floor", (0, 0, -t / 2), (lx / 2 + t, ly / 2 + t, t / 2), floor_margin),
             ("wall_x_neg", (-(lx + t) / 2, 0, lz / 2), (t / 2, ly / 2 + t, lz / 2), margin),
             ("wall_x_pos", ((lx + t) / 2, 0, lz / 2), (t / 2, ly / 2 + t, lz / 2), margin),
             ("wall_y_neg", (0, -(ly + t) / 2, lz / 2), (lx / 2 + t, t / 2, lz / 2), margin),
             ("wall_y_pos", (0, (ly + t) / 2, lz / 2), (lx / 2 + t, t / 2, lz / 2), margin)]
    boxes = []
    for name, centre, half, grow in specs:
        T = T_bin.copy()
        T[:3, 3] = T_bin[:3, :3] @ np.asarray(centre, dtype=np.float64) + T_bin[:3, 3]
        boxes.append((name, T, np.asarray(half, dtype=np.float64) + grow))
    return boxes


def obb_overlap(T_a, half_a, T_b, half_b) -> bool:
    """Separating-axis test for two oriented boxes (centre and axes from the 4x4 poses)."""
    A, B = np.asarray(T_a)[:3, :3], np.asarray(T_b)[:3, :3]
    d = np.asarray(T_b)[:3, 3] - np.asarray(T_a)[:3, 3]
    axes = [A[:, i] for i in range(3)] + [B[:, i] for i in range(3)]
    axes += [np.cross(A[:, i], B[:, j]) for i in range(3) for j in range(3)]
    for axis in axes:
        norm = np.linalg.norm(axis)
        if norm < 1e-9:
            continue
        axis = axis / norm
        if abs(d @ axis) > np.abs(A.T @ axis) @ half_a + np.abs(B.T @ axis) @ half_b:
            return False
    return True


def check_bin(T_base_grasp, boxes_G, T_base_prepare_tcp, cfg, walls=None) -> dict:
    """First wall hit by a swept gripper box, else whether the prepare TCP is inside the opening."""
    walls = wall_boxes(cfg) if walls is None else walls
    T_grasp = np.asarray(T_base_grasp, dtype=np.float64)
    for part, lo, hi in boxes_G:
        T = T_grasp.copy()
        T[:3, 3] = T_grasp[:3, :3] @ (0.5 * (np.asarray(lo) + np.asarray(hi))) + T_grasp[:3, 3]
        half = 0.5 * (np.asarray(hi) - np.asarray(lo))
        for name, T_wall, half_wall in walls:
            if obb_overlap(T, half, T_wall, half_wall):
                return {"status": "collision", "wall": name, "part": part}
    local = np.linalg.inv(bin_frame(cfg)) @ np.asarray(T_base_prepare_tcp, dtype=np.float64)[:, 3]
    lx, ly, lz = cfg["inner_size_m"]
    margin = cfg["margin_m"]
    if abs(local[0]) > lx / 2 - margin or abs(local[1]) > ly / 2 - margin or local[2] < lz:
        return {"status": "collision", "wall": "prepare_outside_bin", "part": None}
    return {"status": "clear", "wall": None, "part": None}
