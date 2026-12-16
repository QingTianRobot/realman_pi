"""Rigid transforms use column vectors and T_A_B maps B into A."""

import math

import numpy as np


_LAST_ROW = np.array([0.0, 0.0, 0.0, 1.0])
_EYE3 = np.eye(3)
# np.isclose(a, b, atol) is |a - b| <= atol + 1e-5 |b|; written out below because the screening loops call rigid()
# tens of thousands of times per detection and the allclose/isclose wrappers cost far more than the arithmetic.
_LAST_ROW_LIMIT = 1e-6 + 1e-5 * np.abs(_LAST_ROW)
_EYE3_LIMIT = 1e-5 + 1e-5 * np.abs(_EYE3)


def rigid(value):
    matrix = np.asarray(value, dtype=np.float64)
    if matrix.shape != (4, 4) or not np.isfinite(matrix).all():
        raise ValueError("expected a finite 4x4 transform")
    rotation = matrix[:3, :3]
    if (not (np.abs(matrix[3] - _LAST_ROW) <= _LAST_ROW_LIMIT).all()
            or not (np.abs(rotation.T @ rotation - _EYE3) <= _EYE3_LIMIT).all()
            or not abs(np.linalg.det(rotation) - 1.0) <= 1e-5 + 1e-5):
        raise ValueError("transform must be a proper rigid transform")
    return matrix


def matrix_to_xyzrpy(value, tolerance=1e-6):
    """Return [x, y, z, roll, pitch, yaw] using Rz(yaw) Ry(pitch) Rx(roll)."""
    matrix = rigid(value)
    rotation = matrix[:3, :3]
    pitch = float(np.arcsin(np.clip(-rotation[2, 0], -1.0, 1.0)))
    if abs(np.cos(pitch)) > tolerance:
        roll = float(np.arctan2(rotation[2, 1], rotation[2, 2]))
        yaw = float(np.arctan2(rotation[1, 0], rotation[0, 0]))
    else:
        roll = 0.0
        yaw = float(np.arctan2(-rotation[0, 1], rotation[1, 1]))
    return (float(matrix[0, 3]), float(matrix[1, 3]), float(matrix[2, 3]), roll, pitch, yaw)


def configured_transform(value):
    """Read a rigid transform matrix or an operator-facing xyz/RPY mapping."""
    if not isinstance(value, dict):
        return rigid(value)
    if set(value) != {"xyz_m", "rpy_rad"}:
        raise ValueError("transform mapping must contain only xyz_m and rpy_rad")
    xyz = np.asarray(value["xyz_m"], dtype=np.float64)
    rpy = np.asarray(value["rpy_rad"], dtype=np.float64)
    if xyz.shape != (3,) or rpy.shape != (3,) or not np.isfinite(xyz).all() or not np.isfinite(rpy).all():
        raise ValueError("xyz_m and rpy_rad must each contain three finite values")
    roll, pitch, yaw = rpy
    cr, sr = math.cos(roll), math.sin(roll)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cy, sy = math.cos(yaw), math.sin(yaw)
    rotation = np.array([
        [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
        [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
        [-sp, cp * sr, cp * cr],
    ])
    result = np.eye(4)
    result[:3, :3] = rotation
    result[:3, 3] = xyz
    return rigid(result)


def surface_contact_pose(T_base_object, region):
    """Return the annotated contact pose (+Z into the surface) and the outward unit normal."""
    transform = rigid(T_base_object)
    center = np.asarray(region["center_obj"], dtype=np.float64)
    normal = np.asarray(region["normal_obj"], dtype=np.float64)
    tangent = np.asarray(region["tangent_ref_obj"], dtype=np.float64)
    if any(v.shape != (3,) or not np.isfinite(v).all() for v in (center, normal, tangent)):
        raise ValueError("contact vectors must be finite 3-vectors")
    if not np.isclose(np.linalg.norm(normal), 1.0, atol=1e-4):
        raise ValueError("surface normal must be a unit vector")
    normal = transform[:3, :3] @ normal
    tangent = transform[:3, :3] @ tangent
    z = -normal
    x = tangent - np.dot(tangent, z) * z
    length = np.linalg.norm(x)
    if length <= 1e-3:
        raise ValueError("tangent is parallel to the surface normal")
    x /= length
    result = np.eye(4)
    result[:3, :3] = np.column_stack((x, np.cross(z, x), z))
    result[:3, 3] = transform[:3, :3] @ center + transform[:3, 3]
    return result, normal


def tcp_target(contact, normal, distance_m, T_contact_tcp):
    contact = rigid(contact).copy()
    normal = np.asarray(normal, dtype=np.float64)
    if (normal.shape != (3,) or not np.isfinite(normal).all()
            or not np.isclose(np.linalg.norm(normal), 1, atol=1e-4)
            or not np.isfinite(distance_m)):
        raise ValueError("invalid distance or normal")
    if not np.allclose(contact[:3, 2], -normal, atol=1e-5):
        raise ValueError("contact +Z must point opposite the outward normal")
    contact[:3, 3] += float(distance_m) * normal
    return contact @ rigid(T_contact_tcp)


def angle_to_vertical_down_degrees(T_base_pose):
    """Measure the pose's local +Z approach axis against BASE vertical down."""
    pose = rigid(T_base_pose)
    approach = pose[:3, 2]
    cosine = float(np.clip(np.dot(approach, [0.0, 0.0, -1.0]), -1.0, 1.0))
    return math.degrees(math.acos(cosine))


def tcp_targets(T_base_camera, grasp_tcp, prepare_tcp, base_frame):
    """Return operator-facing target coordinates in mm/degrees."""
    base = rigid(T_base_camera) if T_base_camera is not None else np.eye(4)

    def display(value):
        if value is None:
            return None
        pose = matrix_to_xyzrpy(base @ rigid(value))
        return {"xyz_mm": (np.asarray(pose[:3]) * 1000).tolist(),
                "rpy_deg": np.rad2deg(pose[3:]).tolist()}

    return {"frame": base_frame if T_base_camera is not None else "相机",
            "grasp": display(grasp_tcp), "prepare": display(prepare_tcp)}



def jaw_closing_direction(vertices_obj, region, finger_depth_m, step_degrees=5.0):
    """Pick the in-surface direction across which the object is narrowest near the contact.

    Only mesh vertices from the contact surface down to ``finger_depth_m`` along the inward normal count:
    that is the slab the fingers close on. Directions are tried every ``step_degrees`` over 0..180 in the
    plane perpendicular to the normal, starting from the annotation's tangent. Returns
    ``(direction_obj, width_m)``: the unit closing direction in the object frame and the slab's extent
    along it. Raises ValueError when the slab holds fewer than three vertices.
    """
    vertices = np.asarray(vertices_obj, dtype=np.float64)
    center = np.asarray(region["center_obj"], dtype=np.float64)
    normal = np.asarray(region["normal_obj"], dtype=np.float64)
    tangent = np.asarray(region["tangent_ref_obj"], dtype=np.float64)
    if vertices.ndim != 2 or vertices.shape[1] != 3 or not np.isfinite(vertices).all():
        raise ValueError("mesh vertices must be an N x 3 finite array")
    if not np.isclose(np.linalg.norm(normal), 1.0, atol=1e-4):
        raise ValueError("surface normal must be a unit vector")
    if not (np.isfinite(finger_depth_m) and finger_depth_m > 0 and 0 < step_degrees <= 90):
        raise ValueError("finger depth must be positive and the step 0..90 degrees")
    u = tangent - np.dot(tangent, normal) * normal
    if np.linalg.norm(u) <= 1e-3:
        raise ValueError("tangent is parallel to the surface normal")
    u /= np.linalg.norm(u)
    w = np.cross(normal, u)
    offsets = vertices - center
    depth = -(offsets @ normal)
    slab = offsets[(depth >= -1e-4) & (depth <= finger_depth_m)]
    if len(slab) < 3:
        raise ValueError("fewer than three mesh vertices within finger depth of the contact")
    best = None
    for angle in np.arange(0.0, 180.0, step_degrees):
        radians = math.radians(angle)
        direction = math.cos(radians) * u + math.sin(radians) * w
        projection = slab @ direction
        width = float(projection.max() - projection.min())
        if best is None or width < best[1] - 1e-9:
            best = (direction, width)
    return best


def gripper_grasp_frame(contact, closing_direction, closing_axis):
    """Return the grasp frame at the contact origin: +Z along the contact +Z (into the surface) and the
    gripper's ``closing_axis`` ("x" or "y") along ``closing_direction`` (projected into the surface)."""
    contact = rigid(contact)
    z = contact[:3, 2]
    direction = np.asarray(closing_direction, dtype=np.float64)
    direction = direction - np.dot(direction, z) * z
    if np.linalg.norm(direction) <= 1e-6:
        raise ValueError("closing direction is parallel to the approach axis")
    direction /= np.linalg.norm(direction)
    if closing_axis == "x":
        x = direction
        y = np.cross(z, x)
    elif closing_axis == "y":
        y = direction
        x = np.cross(y, z)
    else:
        raise ValueError("closing_axis must be x or y")
    result = np.eye(4)
    result[:3, :3] = np.column_stack((x, y, z))
    result[:3, 3] = contact[:3, 3]
    return rigid(result)
