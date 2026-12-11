"""Nudge the pile when nothing can be grasped (pure numpy + the injected motion planner, no rclpy).

Target: a detected object a grasp already failed on (within avoid_radius_m of an avoid position), else a covered
object, else the object with the most neighbours within cluster_radius_m. Direction: of `directions` evenly spaced
headings, those whose push stays inside the workspace box (margin_m) and turns at least min_turn_deg from the
previous push, ordered by free space probe_m along the push (distance to the nearest other object). Path: closed
jaws, broad side (TCP closing axis y) facing the push, TCP z straight down: above -> down -> end -> up.
"""

import math

import numpy as np

from pose6d_grasp_tables.gripper_model import GripperModel

from .frames import to_pose
from .object_render import validate_clutter_config
from .support_plane import fit_support_plane, supports

_POSITIVE = ("behind_m", "push_m", "above_m", "cluster_radius_m", "probe_m")
# Belt plane rejected if its base-frame normal is more than this from vertical: the fingertip height is taken
# from the plane up to ~10 cm from the target, and 5° there is ~9 mm, about the measured height error.
_MAX_TILT_DEG = 5.0
# NudgePile closes the jaws with GripperOpenTo opening_m="0.001" (config/behavior-trees/pose6d_pick.xml).
CLOSED_OPENING_M = 0.001


def validate_nudge_config(raw):
    if raw is None:
        return {"enabled": False}
    out = dict(raw)
    if type(out.get("enabled")) is not bool:
        raise ValueError("nudge.enabled must be true or false")
    if not out["enabled"]:
        return {"enabled": False}
    for key in _POSITIVE:
        if not (isinstance(out.get(key), (int, float)) and math.isfinite(out[key]) and out[key] > 0):
            raise ValueError(f"nudge.{key} must be > 0")
    for key in ("tip_clearance_m", "margin_m", "min_turn_deg"):
        if not (isinstance(out.get(key), (int, float)) and math.isfinite(out[key]) and out[key] >= 0):
            raise ValueError(f"nudge.{key} must be >= 0")
    if type(out.get("directions")) is not int or out["directions"] < 4:
        raise ValueError("nudge.directions must be an integer >= 4")
    if type(out.get("max_plans")) is not int or out["max_plans"] < 1:
        raise ValueError("nudge.max_plans must be an integer >= 1")
    return out


def _back_project(depth, K, mask):
    v, u = np.nonzero(mask)
    z = depth[v, u]
    ok = np.isfinite(z) & (z > 0)
    if ok.sum() < 4:
        return None
    u, v, z = u[ok], v[ok], z[ok]
    K = np.asarray(K, dtype=np.float64)
    x = (u - K[0, 2]) * z / K[0, 0]
    y = (v - K[1, 2]) * z / K[1, 1]
    return np.median(np.stack([x, y, z], axis=1), axis=0)


def instance_points_base(obs):
    depth = np.asarray(obs["depth_m"], dtype=np.float64)
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    points = {}
    for iid, item in (obs.get("instances") or {}).items():
        if item.get("mask") is None:
            continue
        p = _back_project(depth, obs["K"], np.asarray(item["mask"], bool))
        if p is not None:
            points[str(iid)] = (base_camera @ np.append(p, 1.0))[:3]
    return points


def closed_jaw_half_extents(gripper):
    """(along, across): half size of the closed jaws' footprint along the push (TCP y, the closing axis: both
    fingers' thickness plus the closed gap) and across it (the pad width), from the gripper model."""
    model = GripperModel.from_config(gripper)
    return 0.5 * CLOSED_OPENING_M + model.finger_thickness_m, 0.5 * model.pad_width_m


def _footprint_corners(centre_xy, d, half_along, half_across):
    perp = np.array([-d[1], d[0]])
    return [centre_xy + a * half_along * d + c * half_across * perp for a in (-1, 1) for c in (-1, 1)]


def _supports_target(plane, obs, iid):
    """The pipeline's guard: the fitted plane lies under this target (supports() on its mask)."""
    mask = (obs.get("instances") or {}).get(iid, {}).get("mask")
    if mask is None:
        return False
    return supports(plane["plane_c"], obs["depth_m"], obs["K"], np.asarray(mask, bool))


def _fit_belt_plane(obs, minimum_depth_m):
    """Fit support plane excluding all instance masks; return {"point_b", "normal_b", "plane_c"} or None.

    ``minimum_depth_m``: pixels nearer than this (the wrist camera's view of the robot's own jaws and bracket)
    are left out, like the pipeline's grasp_collision.self_view_max_depth_m. Rejects planes whose base-frame
    normal is more than _MAX_TILT_DEG degrees from vertical; normal_b points up.
    cv2 is imported lazily here so importing nudge does not load OpenCV.
    """
    import cv2  # noqa: PLC0415 — lazy to avoid pulling OpenCV at import time
    depth = np.asarray(obs["depth_m"], dtype=np.float64)
    objects = np.zeros(depth.shape, np.uint8)
    for item in (obs.get("instances") or {}).values():
        if item.get("mask") is not None:
            objects |= np.asarray(item["mask"], np.uint8)
    objects = cv2.dilate(objects, np.ones((41, 41), np.uint8)) > 0
    plane = fit_support_plane(depth, obs["K"], objects, minimum_depth_m)
    if plane is None:
        return None
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    normal_c = np.asarray(plane["normal"], dtype=np.float64)
    point_b = (base_camera @ np.append(-plane["offset"] * normal_c, 1.0))[:3]
    normal_b = base_camera[:3, :3] @ normal_c
    if abs(normal_b[2]) < math.cos(math.radians(_MAX_TILT_DEG)):
        return None                              # more than 5° from vertical — not trusted as the belt
    if normal_b[2] < 0:
        normal_b = -normal_b
    return {"point_b": point_b, "normal_b": normal_b, "plane_c": plane}


def _eval_belt_z(info, xy):
    """Evaluate the fitted belt plane z (base frame) at xy."""
    point_b, normal_b = info["point_b"], info["normal_b"]
    return float(point_b[2] - (normal_b[0] * (xy[0] - point_b[0]) + normal_b[1] * (xy[1] - point_b[1])) / normal_b[2])


def belt_height(obs, xy, minimum_depth_m=0.0):
    """Belt plane z (base) under xy, fitted with every instance left out; None when no plane fits."""
    info = _fit_belt_plane(obs, minimum_depth_m)
    if info is None:
        return None
    return _eval_belt_z(info, xy)


def nudge_targets(points, rows, avoid_positions_m, avoid_radius_m, cluster_radius_m):
    order, used = [], set()
    for iid, p in points.items():
        if any(np.linalg.norm(p - np.asarray(a, dtype=np.float64)) <= avoid_radius_m for a in avoid_positions_m):
            order.append((iid, "failed_object"))
            used.add(iid)
    for row in rows:
        iid = str(row.get("instance_id"))
        if iid in points and iid not in used and any(
                r.get("reason") == "OBJECT_COVERED" for r in row.get("grasp_screening_rejections") or []):
            order.append((iid, "covered_object"))
            used.add(iid)
    def neighbours(iid):
        return sum(1 for j, q in points.items() if j != iid and np.linalg.norm((q - points[iid])[:2]) < cluster_radius_m)
    rest = sorted((iid for iid in points if iid not in used), key=lambda iid: (-neighbours(iid), iid))
    return order + [(iid, "densest_cluster") for iid in rest]


def push_directions(target_xy, points, workspace_m, previous, config):
    lo = np.asarray(workspace_m[0][:2], dtype=np.float64) + config["margin_m"]
    hi = np.asarray(workspace_m[1][:2], dtype=np.float64) - config["margin_m"]
    target_xy = np.asarray(target_xy, dtype=np.float64)[:2]
    previous_xy = None
    if previous is not None and np.linalg.norm(np.asarray(previous)[:2]) > 0:
        previous_xy = np.asarray(previous, dtype=np.float64)[:2] / np.linalg.norm(np.asarray(previous)[:2])
    others = [q[:2] for q in points.values() if np.linalg.norm(q[:2] - target_xy) > 1e-6]
    scored = []
    for k in range(config["directions"]):
        angle = 2 * math.pi * k / config["directions"]
        d = np.array([math.cos(angle), math.sin(angle)])
        if previous_xy is not None and np.dot(d, previous_xy) >= math.cos(math.radians(config["min_turn_deg"])) - 1e-9:
            continue
        start = target_xy - config["behind_m"] * d
        end = start + config["push_m"] * d
        if not (np.all(start >= lo) and np.all(start <= hi) and np.all(end >= lo) and np.all(end <= hi)):
            continue
        probe = target_xy + config["probe_m"] * d
        free = min((np.linalg.norm(probe - q) for q in others), default=float("inf"))
        scored.append((-free, k, d))
    return [d for _, _, d in sorted(scored, key=lambda s: (s[0], s[1]))]


def nudge_poses(target, direction, belt_z, tip_below_tcp_m, config):
    d = np.array([direction[0], direction[1], 0.0])
    d /= np.linalg.norm(d)
    z = np.array([0.0, 0.0, -1.0])
    rotation = np.column_stack([np.cross(d, z), d, z])
    down_z = belt_z + config["tip_clearance_m"] + tip_below_tcp_m
    start = np.array([target[0], target[1], down_z]) - config["behind_m"] * d
    end = start + config["push_m"] * d
    def pose(p):
        T = np.eye(4)
        T[:3, :3], T[:3, 3] = rotation, p
        return T
    lift = np.array([0.0, 0.0, config["above_m"]])
    return [pose(start + lift), pose(start), pose(end), pose(end + lift)]


def _poses_in_workspace(poses, workspace_m, margin_m):
    """True when every TCP position is inside workspace_m shrunk by margin_m on all axes."""
    lo = np.asarray(workspace_m[0], dtype=np.float64) + margin_m
    hi = np.asarray(workspace_m[1], dtype=np.float64) - margin_m
    return all(np.all(pose[:3, 3] >= lo) and np.all(pose[:3, 3] <= hi) for pose in poses)


def plan_nudge(obs, rows, settings, planner, avoid_positions_m, avoid_radius_m, previous_direction):
    config = settings.nudge
    if not config.get("enabled") or planner is None:
        return None
    minimum_depth = validate_clutter_config(settings.raw.get("grasp_collision"))["self_view_max_depth_m"]
    plane_info = _fit_belt_plane(obs, minimum_depth)
    if plane_info is None:
        return None
    points = instance_points_base(obs)
    half_along, half_across = closed_jaw_half_extents(settings.gripper)
    workspace = settings.profile["workspace_m"]
    tries = 0
    for iid, reason in nudge_targets(points, rows, avoid_positions_m, avoid_radius_m, config["cluster_radius_m"]):
        target = points[iid]
        belt_z = _eval_belt_z(plane_info, target[:2])
        if not (workspace[0][2] <= belt_z <= workspace[1][2]):
            return None                          # belt plane is at an implausible height
        if not _supports_target(plane_info, obs, iid):
            continue                             # the plane is not under this target (pipeline's supports())
        for d in push_directions(target[:2], points, workspace, previous_direction, config):
            start_xy = target[:2] - config["behind_m"] * d
            end_xy = start_xy + config["push_m"] * d
            # Fingertips clear the highest belt point under the closed jaws anywhere along the push.
            corners = _footprint_corners(start_xy, d, half_along, half_across) + \
                _footprint_corners(end_xy, d, half_along, half_across)
            push_belt_z = max(_eval_belt_z(plane_info, c) for c in corners)
            poses = nudge_poses(target, d, push_belt_z, settings.tip_below_tcp_m, config)
            if not _poses_in_workspace(poses, workspace, config["margin_m"]):
                continue                         # out of workspace — skip without counting as a try
            if tries >= config["max_plans"]:
                return None
            tries += 1
            plan, _, _ = planner.plan_waypoints(poses)
            if plan is None:
                continue
            _, quaternion = to_pose(poses[0])
            joints = plan["waypoint_joint_degrees"]
            return {"reason": reason, "instance_id": iid, "target_m": [float(v) for v in target],
                    "direction": [float(d[0]), float(d[1]), 0.0], "quaternion_wxyz": [float(v) for v in quaternion],
                    "transit_joint_degrees": plan["transit_joint_degrees"], "above_joint_degrees": joints[0],
                    "down_position_m": [float(v) for v in poses[1][:3, 3]],
                    "end_position_m": [float(v) for v in poses[2][:3, 3]],
                    "up_position_m": [float(v) for v in poses[3][:3, 3]]}
    return None
