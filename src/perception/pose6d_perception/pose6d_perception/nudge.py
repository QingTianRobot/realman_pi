"""Nudge the pile when nothing can be grasped (pure numpy + the injected motion planner, no rclpy).

Target: a detected object a grasp already failed on (within avoid_radius_m of an avoid position), else a covered
object, else the object with the most neighbours within cluster_radius_m. Direction: of `directions` evenly spaced
headings, those whose push stays inside the workspace box (margin_m) and turns at least min_turn_deg from the
previous push, ordered by free space probe_m along the push (distance to the nearest other object). Path: closed
jaws, broad side (TCP closing axis y) facing the push, TCP z straight down: above -> down -> end -> up.
"""

import math

import cv2
import numpy as np

from .frames import to_pose
from .support_plane import fit_support_plane

_POSITIVE = ("behind_m", "push_m", "above_m", "cluster_radius_m", "probe_m")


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


def belt_height(obs, xy, minimum_depth_m=0.0):
    """Belt plane z (base) under xy, fitted with every instance left out; None when no plane fits."""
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
    point_b = base_camera @ np.append(-plane["offset"] * normal_c, 1.0)
    normal_b = base_camera[:3, :3] @ normal_c
    if abs(normal_b[2]) < 0.5:
        return None                                  # not a belt (a wall or the floor seen edge-on)
    return float(point_b[2] - (normal_b[0] * (xy[0] - point_b[0]) + normal_b[1] * (xy[1] - point_b[1])) / normal_b[2])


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


def plan_nudge(obs, rows, settings, planner, avoid_positions_m, avoid_radius_m, previous_direction):
    config = settings.nudge
    if not config.get("enabled") or planner is None:
        return None
    points = instance_points_base(obs)
    tries = 0
    for iid, reason in nudge_targets(points, rows, avoid_positions_m, avoid_radius_m, config["cluster_radius_m"]):
        target = points[iid]
        belt_z = belt_height(obs, target[:2])
        if belt_z is None:
            return None
        for d in push_directions(target[:2], points, settings.profile["workspace_m"], previous_direction, config):
            if tries >= config["max_plans"]:
                return None
            tries += 1
            poses = nudge_poses(target, d, belt_z, settings.tip_below_tcp_m, config)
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
