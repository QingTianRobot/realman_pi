"""Whole-arm clearance along joint paths: capsules for this arm's links, wrist camera and gripper against the
other arms (live joint states), unknown arms (a conservative column), keep-out fence boxes (fixed fixtures such as
the rail between the arms), fixed vertical columns standing at an arm's base (the middle column r hit on
2026-12-14 while m was left out of the check) and the shared pedestal.

Everything is pure numpy in the planning arm's BASE frame (metres, joint angles in degrees). Kinematics is the
controller's modified DH (``rm_get_DH_data``), so flange poses match the driver's forward kinematics. The body
model is deliberately coarse (capsules a few centimetres fat); ``minimum_clearance_m`` is the margin on top.

The 2026-12-09 SJD collision is the reference case: a MoveJ from the capture pose to a prepare pose swung arm l's
wrist camera into arm r's parked gripper. Neither pose screening nor the depth sweep looks at other arms.
"""

import math

import numpy as np

LINK_PARTS = ("base", "upper", "fore", "wrist")
PEDESTAL_PARTS = ("fore", "wrist", "gripper", "camera")   # base/upper sit on the pedestal by design
FENCE_PARTS = ("upper", "fore", "wrist", "gripper", "camera")  # the base column never moves


def _positive(section, key, name):
    value = section.get(key)
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"motion_plan.{name} must be a positive finite number")
    return float(value)


def validate_motion_plan_config(raw) -> dict:
    """Validated copy of the ``motion_plan`` section (pose6d_perception.yaml)."""
    if not isinstance(raw, dict):
        raise ValueError("motion_plan must be a mapping")
    value = dict(raw)
    if type(value.get("enabled")) is not bool:
        raise ValueError("motion_plan.enabled must be true or false")
    for key in ("transit_lift_m", "approach_max_joint_step_deg", "path_step_deg", "maximum_arm_state_age_sec"):
        value[key] = _positive(value, key, key)
    # Optional (older host configs lack it): straight moves keep J5 this far from the wrist singularity.
    margin = value.get("wrist_singularity_margin_deg", 10.0)
    if type(margin) not in (int, float) or not math.isfinite(margin) or margin < 0:
        raise ValueError("motion_plan.wrist_singularity_margin_deg must be finite and non-negative")
    value["wrist_singularity_margin_deg"] = float(margin)
    if type(value.get("approach_steps")) is not int or not 2 <= value["approach_steps"] <= 50:
        raise ValueError("motion_plan.approach_steps must be an integer from 2 through 50")
    if type(value.get("check_pedestal")) is not bool:
        raise ValueError("motion_plan.check_pedestal must be true or false")
    value["fences"] = _validate_fences(value.get("fences", []))
    value["columns"] = _validate_columns(value.get("columns", []))
    ignored = value.get("ignore_arms", [])
    if not isinstance(ignored, list) or not all(isinstance(name, str) and name for name in ignored):
        raise ValueError("motion_plan.ignore_arms must be a list of arm names")
    value["ignore_arms"] = list(ignored)
    clearance = value.get("minimum_clearance_m")
    if type(clearance) not in (int, float) or not math.isfinite(clearance) or clearance < 0:
        raise ValueError("motion_plan.minimum_clearance_m must be finite and non-negative")
    if not isinstance(value.get("layout_file"), str) or not value["layout_file"]:
        raise ValueError("motion_plan.layout_file is required")
    column = value.get("unknown_arm_column") or {}
    value["unknown_arm_column"] = {key: _positive(column, key, f"unknown_arm_column.{key}")
                                   for key in ("radius_m", "height_m")}
    dh = value.get("dh") or {}
    try:
        parsed = {key: np.asarray(dh[key], dtype=np.float64) for key in ("a_m", "alpha_deg", "d_m", "offset_deg")}
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"motion_plan.dh needs a_m, alpha_deg, d_m, offset_deg: {error}") from error
    if any(array.shape != (6,) or not np.isfinite(array).all() for array in parsed.values()):
        raise ValueError("motion_plan.dh entries must be six finite numbers each")
    value["dh"] = {key: array.tolist() for key, array in parsed.items()}
    radii = value.get("link_radii_m") or {}
    value["link_radii_m"] = {part: _positive(radii, part, f"link_radii_m.{part}") for part in LINK_PARTS}
    gripper = value.get("gripper") or {}
    if "length_m" in gripper:
        raise ValueError("motion_plan.gripper.length_m was replaced by tip_beyond_tcp_m: the flange-to-fingertip "
                         "length is each arm's grasp tool TCP z + tip_beyond_tcp_m")
    value["gripper"] = {key: _positive(gripper, key, f"gripper.{key}") for key in ("tip_beyond_tcp_m", "radius_m")}
    lengths = gripper.get("length_by_arm_m")
    if lengths is not None:   # filled in by the settings loader from realman_coordinates.yaml
        value["gripper"]["length_by_arm_m"] = {str(arm): _positive(lengths, arm, f"gripper.length_by_arm_m.{arm}")
                                               for arm in lengths}
    camera = value.get("camera") or {}
    xyz = np.asarray(camera.get("flange_xyz_m"), dtype=np.float64)
    if xyz.shape != (3,) or not np.isfinite(xyz).all():
        raise ValueError("motion_plan.camera.flange_xyz_m must be three finite numbers")
    value["camera"] = {"flange_xyz_m": xyz.tolist(), "radius_m": _positive(camera, "radius_m", "camera.radius_m")}
    return value


def _validate_fences(raw) -> list:
    """Keep-out boxes [{"name", "min_m", "max_m"}] in the layout's world frame."""
    if not isinstance(raw, list):
        raise ValueError("motion_plan.fences must be a list")
    fences, names = [], set()
    for entry in raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]:
            raise ValueError("motion_plan.fences entries need a name")
        name = entry["name"]
        lo = np.asarray(entry.get("min_m"), dtype=np.float64)
        hi = np.asarray(entry.get("max_m"), dtype=np.float64)
        if lo.shape != (3,) or hi.shape != (3,) or not np.isfinite(lo).all() or not np.isfinite(hi).all() \
                or np.any(lo >= hi):
            raise ValueError(f"motion_plan.fences.{name}: min_m and max_m must be three finite numbers, min < max")
        if name in names:
            raise ValueError(f"motion_plan.fences.{name} is listed twice")
        names.add(name)
        fences.append({"name": name, "min_m": lo.tolist(), "max_m": hi.tolist()})
    return fences


def _validate_columns(raw) -> list:
    """Fixed vertical keep-out cylinders [{"name", "arm", "radius_m", "height_m"}] standing on a layout arm's base
    position (world z up from that base), kept whatever that arm's state is or whether it is ignored."""
    if not isinstance(raw, list):
        raise ValueError("motion_plan.columns must be a list")
    columns, names = [], set()
    for entry in raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]:
            raise ValueError("motion_plan.columns entries need a name")
        name = entry["name"]
        if not isinstance(entry.get("arm"), str) or not entry["arm"]:
            raise ValueError(f"motion_plan.columns.{name}.arm must name a layout arm")
        if name in names:
            raise ValueError(f"motion_plan.columns.{name} is listed twice")
        names.add(name)
        columns.append({"name": name, "arm": entry["arm"],
                        "radius_m": _positive(entry, "radius_m", f"columns.{name}.radius_m"),
                        "height_m": _positive(entry, "height_m", f"columns.{name}.height_m")})
    return columns


def flange_frames(joint_degrees, dh) -> list:
    """[T_base_frame0 .. T_base_flange]: seven 4x4 frames of the modified-DH chain."""
    q = np.radians(np.asarray(joint_degrees, dtype=np.float64)) + np.radians(dh["offset_deg"])
    alpha = np.radians(dh["alpha_deg"])
    T = np.eye(4)
    frames = [T.copy()]
    for i in range(6):
        ca, sa, ct, st = math.cos(alpha[i]), math.sin(alpha[i]), math.cos(q[i]), math.sin(q[i])
        T = T @ np.array([[ct, -st, 0, dh["a_m"][i]],
                          [st * ca, ct * ca, -sa, -sa * dh["d_m"][i]],
                          [st * sa, ct * sa, ca, ca * dh["d_m"][i]],
                          [0, 0, 0, 1]])
        frames.append(T.copy())
    return frames


def tcp_position(joint_degrees, tool_length_m, dh) -> np.ndarray:
    flange = flange_frames(joint_degrees, dh)[-1]
    return flange[:3, 3] + float(tool_length_m) * flange[:3, 2]


def gripper_length_m(config, arm) -> float:
    """Flange to fingertips of `arm`: its grasp tool TCP z + gripper.tip_beyond_tcp_m (see config.py)."""
    lengths = config["gripper"].get("length_by_arm_m") or {}
    if arm not in lengths:
        raise ValueError(f"no gripper length for arm {arm}: it has no grasp tool in realman_coordinates.yaml")
    return lengths[arm]


def arm_capsules(joint_degrees, T_frame_base, config, gripper_length) -> list:
    """[(part, p0, p1, radius)] for one arm, in the frame T_frame_base maps that arm's base into; gripper_length is
    that arm's flange-to-fingertip length (gripper_length_m)."""
    frames = [T_frame_base @ frame for frame in flange_frames(joint_degrees, config["dh"])]
    point = lambda index: frames[index][:3, 3]   # noqa: E731
    flange = frames[6]
    at = lambda xyz: flange[:3, :3] @ np.asarray(xyz, dtype=np.float64) + flange[:3, 3]   # noqa: E731
    radii = config["link_radii_m"]
    camera = at(config["camera"]["flange_xyz_m"])
    return [("base", point(0), point(1), radii["base"]),
            ("upper", point(2), point(3), radii["upper"]),
            ("fore", point(3), point(5), radii["fore"]),
            ("wrist", point(5), point(6), radii["wrist"]),
            ("gripper", point(6), at([0.0, 0.0, gripper_length]), config["gripper"]["radius_m"]),
            ("camera", camera, camera, config["camera"]["radius_m"])]


def segment_distance(p0, p1, q0, q1) -> float:
    """Closest distance between segments p0-p1 and q0-q1 (either may be a point)."""
    p0, p1, q0, q1 = (np.asarray(v, dtype=np.float64) for v in (p0, p1, q0, q1))
    d1, d2, r = p1 - p0, q1 - q0, p0 - q0
    a, e, f = d1 @ d1, d2 @ d2, d2 @ r
    eps = 1e-12
    if a <= eps and e <= eps:
        return float(np.linalg.norm(r))
    if a <= eps:
        s, t = 0.0, min(max(f / e, 0.0), 1.0)
    else:
        c = d1 @ r
        if e <= eps:
            s, t = min(max(-c / a, 0.0), 1.0), 0.0
        else:
            b = d1 @ d2
            denom = a * e - b * b
            s = min(max((b * f - c * e) / denom, 0.0), 1.0) if denom > eps else 0.0
            t = (b * s + f) / e
            if t < 0.0:
                s, t = min(max(-c / a, 0.0), 1.0), 0.0
            elif t > 1.0:
                s, t = min(max((b - c) / a, 0.0), 1.0), 1.0
    return float(np.linalg.norm(p0 + d1 * s - (q0 + d2 * t)))


def _box_distance(p0, p1, lo, hi, spacing_m=0.005) -> float:
    """Distance from segment p0-p1 to an axis-aligned box, sampled every spacing_m along the segment."""
    samples = max(2, int(math.ceil(float(np.linalg.norm(p1 - p0)) / spacing_m)) + 1)
    best = math.inf
    for t in np.linspace(0.0, 1.0, samples):
        p = p0 + (p1 - p0) * t
        best = min(best, float(np.linalg.norm(np.maximum(np.maximum(lo - p, 0.0), p - hi))))
    return best


def _pose_matrix(entry) -> np.ndarray:
    roll, pitch, yaw = (float(entry.get(key, 0.0)) for key in ("roll", "pitch", "yaw"))
    cr, sr, cp, sp, cy, sy = math.cos(roll), math.sin(roll), math.cos(pitch), math.sin(pitch), math.cos(yaw), math.sin(yaw)
    T = np.eye(4)
    T[:3, :3] = np.array([[cy, -sy, 0], [sy, cy, 0], [0, 0, 1]]) @ np.array([[cp, 0, sp], [0, 1, 0], [-sp, 0, cp]]) \
        @ np.array([[1, 0, 0], [0, cr, -sr], [0, sr, cr]])
    T[:3, 3] = [float(entry.get(key, 0.0)) for key in ("x", "y", "z")]
    return T


class ArmScene:
    """Obstacles around one planning arm, in that arm's base frame."""

    def __init__(self, obstacles, pedestal, fences=(), arm=None):
        self.arm = arm                   # the planning arm (its gripper length is used for its own capsules)
        self.obstacles = obstacles       # [(name, p0, p1, radius)]
        self.pedestal = pedestal         # (lo, hi) box or None
        self.fences = list(fences)       # [(name, lo, hi)] boxes in this base frame

    @classmethod
    def from_layout(cls, layout, arm, arm_states, config):
        """layout: three_robots.yaml; arm_states: {arm: {"joint_degrees", "age_sec"} or None} for the others."""
        robots = layout.get("robots") or {}
        if arm not in robots:
            raise ValueError(f"arm {arm} is not in the layout")
        T_base_world = np.linalg.inv(_pose_matrix(robots[arm]))
        column = config["unknown_arm_column"]
        obstacles = []
        for other, entry in robots.items():
            if other == arm or other in config["ignore_arms"]:
                continue
            T_base_other = T_base_world @ _pose_matrix(entry)
            state = (arm_states or {}).get(other)
            fresh = (state is not None and state.get("joint_degrees") is not None
                     and len(state["joint_degrees"]) == 6 and float(state.get("age_sec", math.inf))
                     <= config["maximum_arm_state_age_sec"])
            if fresh:
                obstacles += [(f"{other}.{part}", p0, p1, radius)
                              for part, p0, p1, radius in arm_capsules(state["joint_degrees"], T_base_other, config,
                                                                       gripper_length_m(config, other))]
            else:
                foot = T_base_other[:3, 3]
                obstacles.append((f"{other}.column", foot, foot + T_base_other[:3, 2] * column["height_m"],
                                  column["radius_m"]))
        for column in config.get("columns", []):
            if column["arm"] not in robots:
                raise ValueError(f"motion_plan.columns.{column['name']}: arm {column['arm']} is not in the layout")
            foot = _pose_matrix(robots[column["arm"]])[:3, 3]
            ends = np.array([[*foot, 1.0], [*(foot + [0.0, 0.0, column["height_m"]]), 1.0]])
            local = (T_base_world @ ends.T).T[:, :3]
            obstacles.append((f"column.{column['name']}", local[0], local[1], column["radius_m"]))
        pedestal = None
        block = layout.get("pedestal") if config["check_pedestal"] else None
        if block:
            cx, cy = block["center_xy"]
            sx, sy = block["size_xy"]
            corners = np.array([[cx + dx * sx / 2, cy + dy * sy / 2, z, 1.0]
                                for dx in (-1, 1) for dy in (-1, 1) for z in (block["bottom_z"], block["top_z"])])
            local = (T_base_world @ corners.T).T[:, :3]
            pedestal = (local.min(axis=0), local.max(axis=0))
        fences = []
        for fence in config["fences"]:
            lo, hi = fence["min_m"], fence["max_m"]
            corners = np.array([[x, y, z, 1.0] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
            local = (T_base_world @ corners.T).T[:, :3]
            fences.append((f"fence.{fence['name']}", local.min(axis=0), local.max(axis=0)))   # AABB of the rotated box
        return cls(obstacles, pedestal, fences, arm)

    def pose_clearance(self, joint_degrees, config):
        """(clearance_m, own_part, obstacle) for one pose of the planning arm."""
        best = (math.inf, None, None)
        for part, p0, p1, radius in arm_capsules(joint_degrees, np.eye(4), config, gripper_length_m(config, self.arm)):
            for name, q0, q1, other_radius in self.obstacles:
                if part == "base" and name.endswith(".column"):
                    continue
                gap = segment_distance(p0, p1, q0, q1) - radius - other_radius
                if gap < best[0]:
                    best = (gap, part, name)
            if part in FENCE_PARTS:
                for name, lo, hi in self.fences:
                    gap = _box_distance(p0, p1, lo, hi) - radius
                    if gap < best[0]:
                        best = (gap, part, name)
            if self.pedestal is not None and part in PEDESTAL_PARTS:
                gap = _box_distance(p0, p1, *self.pedestal) - radius
                if gap < best[0]:
                    best = (gap, part, "pedestal")
        return best

    def pose_clearances(self, joint_degrees, config):
        """pose_clearance for N poses at once: (gaps (N,), own parts, obstacle names) with the same tie-breaking
        (parts in order; per part the other-arm capsules, then the fences, then the pedestal; first minimum wins)."""
        parts, P0, P1, rad = batch_own_capsules(joint_degrees, config, gripper_length_m(config, self.arm))
        count = P0.shape[0]
        names = [name for name, *_ in self.obstacles]
        if self.obstacles:
            Q0 = np.array([q0 for _, q0, _, _ in self.obstacles], dtype=np.float64)
            Q1 = np.array([q1 for _, _, q1, _ in self.obstacles], dtype=np.float64)
            other = np.array([r for *_, r in self.obstacles], dtype=np.float64)
            column = np.array([name.endswith(".column") for name in names])
        blocks, labels = [], []
        for index, part in enumerate(parts):
            if self.obstacles:
                gaps = batch_segment_distance(P0[:, index, None, :], P1[:, index, None, :], Q0, Q1) - rad[index] - other
                if part == "base":
                    gaps = np.where(column, np.inf, gaps)
                blocks.append(gaps)
                labels += [(part, name) for name in names]
            if part in FENCE_PARTS:
                for name, lo, hi in self.fences:
                    blocks.append((batch_box_distance(P0[:, index], P1[:, index], lo, hi) - rad[index])[:, None])
                    labels.append((part, name))
            if self.pedestal is not None and part in PEDESTAL_PARTS:
                blocks.append((batch_box_distance(P0[:, index], P1[:, index], *self.pedestal) - rad[index])[:, None])
                labels.append((part, "pedestal"))
        if not blocks:
            return np.full(count, np.inf), [None] * count, [None] * count
        table = np.concatenate(blocks, axis=1)
        first = np.argmin(table, axis=1)
        gaps = table[np.arange(count), first]
        found = np.isfinite(gaps)
        return (gaps, [labels[i][0] if ok else None for i, ok in zip(first, found)],
                [labels[i][1] if ok else None for i, ok in zip(first, found)])


def batch_flange_frames(joint_degrees, dh) -> np.ndarray:
    """(N, 7, 4, 4): flange_frames for N joint poses at once."""
    q = np.radians(np.asarray(joint_degrees, dtype=np.float64).reshape(-1, 6)) + np.radians(dh["offset_deg"])
    alpha = np.radians(dh["alpha_deg"])
    count = q.shape[0]
    frames = np.empty((count, 7, 4, 4))
    T = np.broadcast_to(np.eye(4), (count, 4, 4)).copy()
    frames[:, 0] = T
    for i in range(6):
        ca, sa = math.cos(alpha[i]), math.sin(alpha[i])
        ct, st = np.cos(q[:, i]), np.sin(q[:, i])
        A = np.zeros((count, 4, 4))
        A[:, 0, 0], A[:, 0, 1], A[:, 0, 3] = ct, -st, dh["a_m"][i]
        A[:, 1, 0], A[:, 1, 1], A[:, 1, 2], A[:, 1, 3] = st * ca, ct * ca, -sa, -sa * dh["d_m"][i]
        A[:, 2, 0], A[:, 2, 1], A[:, 2, 2], A[:, 2, 3] = st * sa, ct * sa, ca, ca * dh["d_m"][i]
        A[:, 3, 3] = 1.0
        T = T @ A
        frames[:, i + 1] = T
    return frames


def batch_own_capsules(joint_degrees, config, gripper_length):
    """(parts, P0 (N,6,3), P1 (N,6,3), radii (6,)): arm_capsules of the planning arm (identity base) for N poses."""
    frames = batch_flange_frames(joint_degrees, config["dh"])
    point = lambda index: frames[:, index, :3, 3]   # noqa: E731
    rotation, origin = frames[:, 6, :3, :3], frames[:, 6, :3, 3]
    at = lambda xyz: rotation @ np.asarray(xyz, dtype=np.float64) + origin   # noqa: E731
    camera = at(config["camera"]["flange_xyz_m"])
    radii = config["link_radii_m"]
    parts = ("base", "upper", "fore", "wrist", "gripper", "camera")
    P0 = np.stack([point(0), point(2), point(3), point(5), point(6), camera], axis=1)
    P1 = np.stack([point(1), point(3), point(5), point(6), at([0.0, 0.0, gripper_length]), camera], axis=1)
    rad = np.array([radii["base"], radii["upper"], radii["fore"], radii["wrist"], config["gripper"]["radius_m"],
                    config["camera"]["radius_m"]])
    return parts, P0, P1, rad


def batch_segment_distance(p0, p1, q0, q1) -> np.ndarray:
    """segment_distance broadcast over the leading axes of (..., 3) endpoint arrays, branch for branch."""
    d1, d2, r = p1 - p0, q1 - q0, p0 - q0
    a = np.einsum("...i,...i->...", d1, d1)
    e = np.einsum("...i,...i->...", d2, d2)
    f = np.einsum("...i,...i->...", d2, r)
    c = np.einsum("...i,...i->...", d1, r)
    b = np.einsum("...i,...i->...", d1, d2)
    eps = 1e-12
    with np.errstate(divide="ignore", invalid="ignore"):
        a_small, e_small = a <= eps, e <= eps
        denom = a * e - b * b
        s_gen = np.where(denom > eps, np.clip((b * f - c * e) / denom, 0.0, 1.0), 0.0)
        t_gen = (b * s_gen + f) / e
        s_low, s_high = np.clip(-c / a, 0.0, 1.0), np.clip((b - c) / a, 0.0, 1.0)
        s = np.where(t_gen < 0.0, s_low, np.where(t_gen > 1.0, s_high, s_gen))
        t = np.where(t_gen < 0.0, 0.0, np.where(t_gen > 1.0, 1.0, t_gen))
        # the degenerate cases, applied in reverse precedence so segment_distance's first branch wins
        s, t = np.where(e_small, s_low, s), np.where(e_small, 0.0, t)
        s, t = np.where(a_small, 0.0, s), np.where(a_small, np.clip(f / e, 0.0, 1.0), t)
        both = a_small & e_small
        s, t = np.where(both, 0.0, s), np.where(both, 0.0, t)
    gap = p0 + d1 * s[..., None] - (q0 + d2 * t[..., None])
    return np.sqrt(np.einsum("...i,...i->...", gap, gap))


def batch_box_distance(p0, p1, lo, hi, spacing_m=0.005) -> np.ndarray:
    """_box_distance for (..., 3) segments against one box, with the same per-segment sample count."""
    length = np.sqrt(np.einsum("...i,...i->...", p1 - p0, p1 - p0))
    samples = np.maximum(2, np.ceil(length / spacing_m).astype(np.int64) + 1)
    k = np.arange(int(samples.max()))
    t = k * (1.0 / (samples - 1))[..., None]
    t = np.where(k == (samples - 1)[..., None], 1.0, t)        # np.linspace ends exactly on stop
    points = p0[..., None, :] + (p1 - p0)[..., None, :] * t[..., None]
    outside = np.maximum(np.maximum(np.asarray(lo) - points, 0.0), points - np.asarray(hi))
    distance = np.sqrt(np.einsum("...i,...i->...", outside, outside))
    return np.where(k < samples[..., None], distance, np.inf).min(axis=-1)


def interpolate(waypoints, step_deg) -> list:
    """Joint poses along consecutive MoveJ segments, at most step_deg apart in any joint."""
    poses = [np.asarray(waypoints[0], dtype=np.float64)]
    for start, end in zip(waypoints[:-1], waypoints[1:]):
        start, end = np.asarray(start, dtype=np.float64), np.asarray(end, dtype=np.float64)
        count = max(1, int(math.ceil(float(np.max(np.abs(end - start))) / step_deg)))
        poses += [start + (end - start) * k / count for k in range(1, count + 1)]
    return poses


def path_clearance(scene, waypoints, config) -> dict:
    """Smallest clearance over the MoveJ path through ``waypoints`` (joint degrees)."""
    best = {"clearance_m": math.inf, "own_part": None, "obstacle": None, "segment": None, "joint_degrees": None,
            "checked_poses": 0}
    segment_of = []
    for index, (start, end) in enumerate(zip(waypoints[:-1], waypoints[1:])):
        count = max(1, int(math.ceil(float(np.max(np.abs(np.subtract(end, start)))) / config["path_step_deg"])))
        segment_of += [index] * count
    poses = np.asarray(interpolate(waypoints, config["path_step_deg"]))
    # Every pose at once (2026-12-16: the per-pose Python loop over pose_clearance was ~44% of screening time in
    # a cluttered pile). Same answer: the first pose with the smallest gap.
    gaps, parts, obstacles = scene.pose_clearances(poses, config)
    best["checked_poses"] = len(poses)
    number = int(np.argmin(gaps))
    if gaps[number] < best["clearance_m"]:
        best.update(clearance_m=float(gaps[number]), own_part=parts[number], obstacle=obstacles[number],
                    joint_degrees=poses[number].tolist(), segment=segment_of[number - 1] if number else 0)
    return best


def straight_line_deviation(start_degrees, end_degrees, tool_length_m, dh, samples=24) -> float:
    """Largest TCP distance from the straight start->end TCP line along the MoveJ between two joint poses."""
    start, end = np.asarray(start_degrees, dtype=np.float64), np.asarray(end_degrees, dtype=np.float64)
    a, b = tcp_position(start, tool_length_m, dh), tcp_position(end, tool_length_m, dh)
    worst = 0.0
    for t in np.linspace(0.0, 1.0, samples + 1):
        p = tcp_position(start + (end - start) * t, tool_length_m, dh)
        worst = max(worst, segment_distance(p, p, a, b))
    return worst
