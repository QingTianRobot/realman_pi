# Vendored from github.com/Mafumaful/poseMarker @87d3103 src/posemarker/gripper.py; see VENDORED.md.
"""平行夹爪线框，画在抓取系 G 里。

**这是示意几何，不是实测夹爪模型。** 服务器的官方资产只提供加密 USD，拿不到真实指腹网格；
服务器自己的可视化（``fbg.sim.viz.GripperFrame``）同样把 ``pad_len`` / ``pad_thickness`` /
``palm_back`` 标为 schematic。这里沿用同一量级，只保证两件事是真的：

* 两指腹的间距 = ``contact_width_m``（抓取时两个接触点之间的距离）；
* 方向：+y 为闭合轴、+z 为接近方向（指尖朝 +z，掌心/手腕在 -z 一侧）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

__all__ = ["GripperStyle", "gripper_segments_G", "transform_segments"]


@dataclass(frozen=True)
class GripperStyle:
    pad_len: float = 0.045  # 指腹沿接近轴的长度（示意）
    pad_thickness: float = 0.008  # 指片厚度（示意）
    finger_depth: float = 0.018  # 指片沿 x 的宽度（示意）
    palm_thickness: float = 0.012  # 掌横梁沿 z 的厚度（示意）
    handle_len: float = 0.05  # 腕部连杆长度（示意）


def _box_edges(lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """轴对齐盒的 12 条棱，返回 (12, 2, 3)。"""
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    c = np.array(
        [[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
         [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]]
    )
    e = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)]
    return np.stack([c[[a, b]] for a, b in e])


def gripper_segments_G(width: float, style: GripperStyle = GripperStyle()) -> np.ndarray:
    """G 系下夹爪线段 (S, 2, 3)。``width`` 是两指腹内侧间距（米）。"""
    h = 0.5 * float(width)
    s = style
    hx, hz = 0.5 * s.finger_depth, 0.5 * s.pad_len
    parts = []
    for sign in (+1.0, -1.0):  # 两个指片：内侧面正好贴在接触点上
        y_in, y_out = sign * h, sign * (h + s.pad_thickness)
        lo = np.array([-hx, min(y_in, y_out), -hz])
        hi = np.array([hx, max(y_in, y_out), hz])
        parts.append(_box_edges(lo, hi))
    y_o = h + s.pad_thickness  # 掌横梁：连接两指片的背面
    parts.append(_box_edges(np.array([-hx, -y_o, -hz - s.palm_thickness]), np.array([hx, y_o, -hz])))
    z_h = -hz - s.palm_thickness  # 腕部连杆
    parts.append(np.array([[[0.0, 0.0, z_h], [0.0, 0.0, z_h - s.handle_len]]]))
    return np.concatenate(parts, axis=0)


def transform_segments(T: np.ndarray, seg: np.ndarray) -> np.ndarray:
    """用 4x4 位姿变换线段 (S, 2, 3)。"""
    return seg @ T[:3, :3].T + T[:3, 3]
