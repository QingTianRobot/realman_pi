"""Changingtek AG2F90-C as boxes in the grasp frame G (+y closing, +z approach, origin between the pads).

Dimensions measured once from the vendored URDF meshes (src/rm65_description/meshes/ctag2f90c):
Left_Pad_Link.STL bounding box 23 x 60 x 8.5 mm -> pad 23 mm wide (G x) and 60 mm long (G z, centred on the
contact); base_link.STL 74.8 x 75 x 127 mm -> palm half-size 37.5 mm. tcpgrip sits 0.25 m in front of the
flange (config/ros/realman_coordinates.yaml) and the base body ends 0.127 m in front of it, so the palm face is
0.25 - 0.127 = 0.123 m behind the grasp centre and the palm reaches back to 0.25 m. Opening, finger thickness
and clearance come from config/ros/pose6d_perception.yaml ``gripper:``.

The fingers are modelled as straight 23 mm x finger_thickness slabs from the palm face to the pad tip, outside
the open jaw; the linkage's real shape is ignored.

``pad_offset_m`` moves the body back along -z so the contact sits nearer the fingertip (see the clutter spec §0).
"""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

CONTACT_TOLERANCE_M = 0.0005


@dataclass(frozen=True)
class GripperModel:
    max_opening_m: float
    finger_thickness_m: float
    clearance_m: float
    pad_width_m: float = 0.023
    pad_length_m: float = 0.060
    palm_face_m: float = 0.123
    palm_back_m: float = 0.250
    palm_half_m: float = 0.0375

    @property
    def max_width_m(self) -> float:
        """Widest object the jaws take with clearance on both sides."""
        return self.max_opening_m - 2 * self.clearance_m

    @classmethod
    def from_config(cls, gripper: dict | None) -> "GripperModel":
        gripper = gripper or {}
        values = {}
        for key in ("max_opening_m", "finger_thickness_m"):
            value = gripper.get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"gripper.{key} must be a positive finite number")
            values[key] = float(value)
        clearance = gripper.get("clearance_m", 0.0)
        if type(clearance) not in (int, float) or not math.isfinite(clearance) or clearance < 0:
            raise ValueError("gripper.clearance_m must be finite and non-negative")
        values["clearance_m"] = float(clearance)
        return cls(**values)

    def classify(self, points_G: np.ndarray, widths: np.ndarray, openings: np.ndarray, offsets=None):
        """Per grasp k: the collision reason ('' when clear) and the entry depth.

        ``points_G`` (K, N, 3) are object surface points in each grasp's G frame; ``widths`` the contact widths and
        ``openings`` the open jaw gaps. ``offsets`` (K,) are the pad offsets: the gripper body sits that far back
        along -z, so the contact at G is that far from the pad centre toward the fingertip. The entry depth is how
        far object points reach back (toward -z) from G inside the jaw column |x| <= pad/2, |y| <= opening/2;
        0 when nothing is behind the grasp centre. It does not depend on the offset.
        """
        x, y, z = points_G[..., 0], points_G[..., 1], points_G[..., 2]
        shift = np.zeros(len(points_G)) if offsets is None else np.asarray(offsets, dtype=np.float64)
        zb = z + shift[:, None]                       # z in the gripper body frame (pad centre at 0)
        ax, ay = np.abs(x), np.abs(y)
        inner = 0.5 * np.asarray(openings, dtype=np.float64)[:, None]
        half_width = 0.5 * np.asarray(widths, dtype=np.float64)[:, None]
        in_pad_x = ax <= 0.5 * self.pad_width_m
        closing = (in_pad_x & (np.abs(zb) <= 0.5 * self.pad_length_m)
                   & (ay > half_width + CONTACT_TOLERANCE_M) & (ay < inner))
        finger = (in_pad_x & (zb >= -self.palm_face_m) & (zb <= 0.5 * self.pad_length_m)
                  & (ay >= inner) & (ay <= inner + self.finger_thickness_m))
        palm = ((ax <= self.palm_half_m) & (ay <= self.palm_half_m)
                & (zb <= -self.palm_face_m) & (zb >= -self.palm_back_m))
        reasons = np.full(len(points_G), "", dtype="<U40")
        reasons[closing.any(axis=1)] = "closing_blocked"
        reasons[finger.any(axis=1)] = "finger_overlaps_object_when_open"
        reasons[palm.any(axis=1)] = "palm_object_clearance"
        column = in_pad_x & (ay <= inner) & (z <= 0)
        entry = np.where(column, -z, 0.0).max(axis=1)
        return reasons, entry

    def boxes_G(self, opening: float, offset: float = 0.0) -> dict:
        """Open-jaw finger and palm boxes in G as {name: (lo, hi)}: the shapes ``classify`` tests against."""
        inner, thickness = 0.5 * float(opening), self.finger_thickness_m
        half_x, half_palm = 0.5 * self.pad_width_m, self.palm_half_m
        tip = 0.5 * self.pad_length_m - offset
        face = -self.palm_face_m - offset
        back = -self.palm_back_m - offset
        return {"finger_pos": (np.array([-half_x, inner, face]), np.array([half_x, inner + thickness, tip])),
                "finger_neg": (np.array([-half_x, -inner - thickness, face]), np.array([half_x, -inner, tip])),
                "palm": (np.array([-half_palm, -half_palm, back]), np.array([half_palm, half_palm, face]))}
