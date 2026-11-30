"""ROS-neutral cache of the mapper's Pika base axes for the :8770 坐标轴标定 check.

Inputs (forwarded from the Pika host):
* ``/pika_base/calibration`` — PoseStamped: origin + ``base_from_teleop``; the rows of
  its rotation matrix are the base X/Y/Z axes expressed in ``pika_teleop_frame``.
* ``/pika_base/position_<side>`` — PointStamped: that Pika's position in the base.
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

Vector = tuple[float, float, float]


def _finite(values: Iterable[float], length: int) -> tuple[float, ...] | None:
    items = tuple(float(value) for value in values)
    if len(items) != length or not all(math.isfinite(value) for value in items):
        return None
    return items


def axes_from_quaternion(xyzw: Iterable[float]) -> tuple[Vector, Vector, Vector] | None:
    """Rows of the rotation matrix of a unit quaternion (x, y, z, w)."""
    values = _finite(xyzw, 4)
    if values is None:
        return None
    norm = math.sqrt(sum(value * value for value in values))
    if norm < 1e-9:
        return None
    x, y, z, w = (value / norm for value in values)
    return (
        (1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
        (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
        (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)),
    )


class PikaAxesCache:
    def __init__(self, sides: Sequence[str]) -> None:
        self._sides = tuple(str(side) for side in sides if str(side))
        self._axes: dict[str, Any] | None = None
        self._positions: dict[str, tuple[Vector, int]] = {}

    def update_calibration(self, *, stamp_ms: int, origin: Iterable[float],
                           orientation_xyzw: Iterable[float]) -> None:
        rows = axes_from_quaternion(orientation_xyzw)
        point = _finite(origin, 3)
        if rows is None or point is None:
            return
        if self._axes is None or self._axes["calibrated_ms"] != int(stamp_ms):
            # New axes: cached positions are in the old base frame, so drop them until
            # the mapper publishes positions in the new frame.
            self._positions.clear()
        self._axes = {"calibrated_ms": int(stamp_ms), "origin": list(point),
                      "x": list(rows[0]), "y": list(rows[1]), "z": list(rows[2])}

    def update_position(self, side: str, *, position: Iterable[float], received_ns: int) -> None:
        if side not in self._sides:
            return
        point = _finite(position, 3)
        if point is None:
            return
        self._positions[side] = (point, int(received_ns))  # type: ignore[assignment]

    def snapshot(self, now_ns: int) -> dict[str, Any]:
        positions: dict[str, Any] = {}
        for side in self._sides:
            entry = self._positions.get(side)
            positions[side] = None if entry is None else {
                "position_m": list(entry[0]), "age_ms": max(0, int((now_ns - entry[1]) / 1e6)),
            }
        return {"axes": dict(self._axes) if self._axes else None, "base_positions": positions}
