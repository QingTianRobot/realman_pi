"""Nudge the pile when nothing can be grasped (pure numpy + the injected motion planner, no rclpy).

What to push, in order (2026-12-17; before, the object with the most neighbours was pushed towards the free space
at one probe point ahead, so pushes often ran along the heap or into it):
  1. failed_object / covered_object: a detected object a grasp already failed on (within avoid_radius_m of an
     avoid position), else a covered object. Its directions are ranked by rank_directions: corridor clear first,
     then the most pile behind, then the longest free run.
  2. spread_pile: spread_candidates searches free landing spots (no object chosen first; in a heap the jaws can
     rarely land on an object's pile side) with heap behind, heap right ahead of the jaws and an empty, seen lane
     beyond, and pushes the heap's edge out onto empty belt. The pile is read from the depth image (undetected plugs
     count), limited to regions connected to and near a detected instance.
  3. spread_pile fallback without a depth raster or a free spot: single objects, best ranked push first.
Directions are `directions` evenly spaced headings that turn at least min_turn_deg from the previous push and keep
the jaws and the pushed objects inside the workspace box (margin_m). Path: closed jaws, broad side (TCP closing
axis y) facing the push, TCP z straight down: above -> down -> end -> up.

The push starts clear of the target: start distance = how far the target's points reach back along -d from its
centre (only points within max_reach_m of the centre count: a covered target's mask also holds the object lying on
it) + half the closed jaws' thickness along d + start_margin_m. The jaws travel start_margin_m + push_m: they meet
the target after start_margin_m and then move it push_m. A direction is skipped when the closed jaws
would land on something at the descent spot: any other instance's point within the jaw footprint grown by
start_margin_m, or any depth point inside the footprint between tip_clearance_m and tip_clearance_m + above_m above
the belt plane (the fingertips' column from the above pose down to the push height).
"""

import math

import numpy as np

from pose6d_grasp_tables.gripper_model import GripperModel

from .frames import to_pose
from .object_render import validate_clutter_config
from .support_plane import fit_support_plane, supports

_POSITIVE = ("push_m", "above_m", "cluster_radius_m", "max_reach_m", "spread_radius_m", "corridor_half_width_m",
             "contact_m")
# Belt plane rejected if its base-frame normal is more than this from vertical: the fingertip height is taken
# from the plane up to ~10 cm from the target, and 5° there is ~9 mm, about the measured height error.
_MAX_TILT_DEG = 5.0
# NudgePile closes the jaws with GripperOpenTo opening_m="0.001" (config/behavior-trees/pose6d_pick.xml).
CLOSED_OPENING_M = 0.001


def validate_nudge_config(raw, gripper=None):
    """Checked ``nudge:`` section; {"enabled": False} when absent or disabled. With ``gripper`` (the ``gripper:``
    section) an enabled nudge also requires gripper.closing_axis = y: the poses face the jaws' broad side, TCP y,
    along the push, and the footprint is measured that way."""
    if raw is None:
        return {"enabled": False}
    out = dict(raw)
    if type(out.get("enabled")) is not bool:
        raise ValueError("nudge.enabled must be true or false")
    if not out["enabled"]:
        return {"enabled": False}
    if "behind_m" in out:
        raise ValueError("nudge.behind_m was replaced by nudge.start_margin_m: the push now starts clear of the "
                         "target (its extent + half the closed jaws + start_margin_m); remove behind_m")
    if "probe_m" in out:
        raise ValueError("nudge.probe_m was replaced by spread_radius_m and corridor_half_width_m: pushes are now "
                         "ranked by the pile behind the target and a clear corridor ahead; remove probe_m")
    for key in _POSITIVE:
        if not (isinstance(out.get(key), (int, float)) and math.isfinite(out[key]) and out[key] > 0):
            raise ValueError(f"nudge.{key} must be > 0")
    for key in ("tip_clearance_m", "margin_m", "min_turn_deg", "start_margin_m"):
        if not (isinstance(out.get(key), (int, float)) and math.isfinite(out[key]) and out[key] >= 0):
            raise ValueError(f"nudge.{key} must be >= 0")
    if type(out.get("directions")) is not int or out["directions"] < 4:
        raise ValueError("nudge.directions must be an integer >= 4")
    if type(out.get("max_plans")) is not int or out["max_plans"] < 1:
        raise ValueError("nudge.max_plans must be an integer >= 1")
    for key in ("corridor_max_points", "contact_min_points"):
        if type(out.get(key)) is not int or out[key] < 0:
            raise ValueError(f"nudge.{key} must be an integer >= 0")
    if not (isinstance(out.get("occupied_height_m"), (int, float)) and 0 < out["occupied_height_m"] < out["above_m"]):
        raise ValueError("nudge.occupied_height_m must be > 0 and below above_m")
    if gripper is not None and gripper.get("closing_axis") != "y":
        raise ValueError("nudge needs gripper.closing_axis = y (the push faces the jaws' broad side along TCP y); "
                         f"configured {gripper.get('closing_axis')!r}; set nudge.enabled false or fix the gripper")
    return out


def instance_clouds_base(obs):
    """{instance id: (N, 3) base-frame points} of every mask's valid depth pixels (at least 4)."""
    depth = np.asarray(obs["depth_m"], dtype=np.float64)
    K = np.asarray(obs["K"], dtype=np.float64)
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    clouds = {}
    for iid, item in (obs.get("instances") or {}).items():
        if item.get("mask") is None:
            continue
        v, u = np.nonzero(np.asarray(item["mask"], bool))
        z = depth[v, u]
        ok = np.isfinite(z) & (z > 0)
        if ok.sum() < 4:
            continue
        u, v, z = u[ok], v[ok], z[ok]
        camera = np.stack([(u - K[0, 2]) * z / K[0, 0], (v - K[1, 2]) * z / K[1, 1], z], axis=1)
        clouds[str(iid)] = camera @ base_camera[:3, :3].T + base_camera[:3, 3]
    return clouds


def instance_points_base(obs):
    """{instance id: base-frame centre}: the per-axis median of the instance's points."""
    return {iid: np.median(cloud, axis=0) for iid, cloud in instance_clouds_base(obs).items()}


def start_distance(cloud_xy, centre_xy, d, half_along, margin_m, max_reach_m):
    """How far behind the centre (along -d) the closed jaws come down: the target's extent along -d, plus half the
    jaws' thickness along d, plus margin_m. Only points within max_reach_m of the centre count, so an object lying
    on a covered target (inside its mask) does not push the start back past it."""
    offset = np.asarray(centre_xy, dtype=np.float64) - np.asarray(cloud_xy, dtype=np.float64)
    near = offset[np.linalg.norm(offset, axis=1) <= max_reach_m]
    back = near @ np.asarray(d)
    return max(0.0, float(back.max(initial=0.0))) + half_along + margin_m


def push_travel(config):
    """How far the jaws move along the push: start_margin_m to reach the target, then push_m with it."""
    return config["start_margin_m"] + config["push_m"]


def _tall_points_xy(obs, plane_info, minimum_depth_m, config):
    """xy of every depth point (nearer pixels than minimum_depth_m left out) between tip_clearance_m and
    tip_clearance_m + above_m above the belt plane: what the closed fingertips would meet on the way down."""
    depth = np.asarray(obs["depth_m"], dtype=np.float64)
    K = np.asarray(obs["K"], dtype=np.float64)
    v, u = np.nonzero(np.isfinite(depth) & (depth > max(0.001, float(minimum_depth_m))))
    z = depth[v, u]
    camera = np.stack([(u - K[0, 2]) * z / K[0, 0], (v - K[1, 2]) * z / K[1, 1], z], axis=1)
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    points = camera @ base_camera[:3, :3].T + base_camera[:3, 3]
    height = (points - plane_info["point_b"]) @ plane_info["normal_b"]
    low = config["tip_clearance_m"]
    return points[(height > low) & (height <= low + config["above_m"]), :2]


_OCCUPANCY_STRIDE = 2         # every 2nd pixel row and column: ~77k points at 640x480
_VISIBLE_BORDER_PX = 20       # the corridor's far end must project this far inside the image
_PILE_REACH_M = 0.03          # undetected pile counts within this of a detected instance (in the image)
# Prefer pushes that leave the moved object at least this far inside the workspace XY boundary so repeated
# nudges spread plugs toward the belt interior rather than trapping them against a rail (SJD 2026-12-25 run 7).
_EDGE_KEEP_CLEAR_M = 0.06


def _occupancy(obs, plane_info, minimum_depth_m, config):
    """(xy (N, 2), v (N,), u (N,), pile (N,) bool) of every depth pixel (stride _OCCUPANCY_STRIDE; nearer than
    minimum_depth_m left out) standing occupied_height_m to occupied_height_m + above_m above the belt plane.

    ``pile`` marks the heap, detected or not: pixels connected to a detected instance and within _PILE_REACH_M of
    one. Everything else that stands on the belt (the housing over it, a rail, the robot's own jaws) is not pile but
    still an obstacle for the lane the pushed objects go into: on SJD 2026-12-17 the housing's lower edge passed for
    a heap and drew the push into the wall, and a rail touching the heap in the image joined it. With no instance
    masks every occupied pixel is pile."""
    import cv2  # noqa: PLC0415 — lazy like _fit_belt_plane
    depth = np.asarray(obs["depth_m"], dtype=np.float64)[::_OCCUPANCY_STRIDE, ::_OCCUPANCY_STRIDE]
    K = np.asarray(obs["K"], dtype=np.float64)
    v, u = np.nonzero(np.isfinite(depth) & (depth > max(0.001, float(minimum_depth_m))))
    z = depth[v, u]
    v_full, u_full = v * _OCCUPANCY_STRIDE, u * _OCCUPANCY_STRIDE
    camera = np.stack([(u_full - K[0, 2]) * z / K[0, 0], (v_full - K[1, 2]) * z / K[1, 1], z], axis=1)
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    points = camera @ base_camera[:3, :3].T + base_camera[:3, 3]
    height = (points - plane_info["point_b"]) @ plane_info["normal_b"]
    low = config["occupied_height_m"]
    keep = (height > low) & (height <= low + config["above_m"])
    masks = [np.asarray(item["mask"], bool)[::_OCCUPANCY_STRIDE, ::_OCCUPANCY_STRIDE]
             for item in (obs.get("instances") or {}).values() if item.get("mask") is not None]
    pile = keep.copy()
    if masks:
        grid = np.zeros(depth.shape, np.uint8)
        grid[v[keep], u[keep]] = 1
        # 3 x 3 closing bridges single missing depth pixels inside a plug.
        grid = cv2.morphologyEx(grid, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        _, labels = cv2.connectedComponents(grid, connectivity=8)
        detected = np.zeros(depth.shape, bool)
        for mask in masks:
            detected |= mask
        pile_labels = np.unique(labels[detected & (labels > 0)])
        reach_px = max(1, int(round(_PILE_REACH_M * K[0, 0] / float(np.median(z)) / _OCCUPANCY_STRIDE)))
        near = cv2.dilate(detected.astype(np.uint8), np.ones((2 * reach_px + 1, 2 * reach_px + 1), np.uint8)) > 0
        pile &= np.isin(labels[v, u], pile_labels) & near[v, u]
    return points[keep, :2], v_full[keep], u_full[keep], pile[keep]


def _visible_fn(obs, plane_info):
    """xy -> whether the belt there projects _VISIBLE_BORDER_PX inside the image with a valid depth pixel."""
    depth = np.asarray(obs["depth_m"], dtype=np.float64)
    K = np.asarray(obs["K"], dtype=np.float64)
    camera_base = np.linalg.inv(np.asarray(obs["T_base_camera"], dtype=np.float64))
    height, width = depth.shape

    def visible(xy):
        point = np.array([xy[0], xy[1], _eval_belt_z(plane_info, xy), 1.0])
        x, y, z = (camera_base @ point)[:3]
        if z <= 0:
            return False
        u, v = K[0, 0] * x / z + K[0, 2], K[1, 1] * y / z + K[1, 2]
        if not (_VISIBLE_BORDER_PX <= u < width - _VISIBLE_BORDER_PX and _VISIBLE_BORDER_PX <= v < height - _VISIBLE_BORDER_PX):
            return False
        sample = depth[int(v), int(u)]
        return bool(np.isfinite(sample) and sample > 0)
    return visible


def _footprint_blocked(start_xy, d, half_along, half_across, margin_m, others_xy, tall_xy):
    """Why the closed jaws cannot come down at start_xy ('' when clear): another instance's point inside the jaw
    footprint grown by margin_m, or any tall depth point inside the footprint itself."""
    perp = np.array([-d[1], d[0]])
    if len(others_xy):
        rel = np.asarray(others_xy) - start_xy
        if np.any((np.abs(rel @ d) <= half_along + margin_m) & (np.abs(rel @ perp) <= half_across + margin_m)):
            return "neighbour"
    if len(tall_xy):
        rel = np.asarray(tall_xy) - start_xy
        if np.any((np.abs(rel @ d) <= half_along) & (np.abs(rel @ perp) <= half_across)):
            return "depth"
    return ""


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
    return order + [(iid, "spread_pile") for iid in rest]


def rank_directions(target_xy, points, workspace_m, previous, config, start_m, others_xy=None, occupied_xy=None,
                    visible=None):
    """[(key, d)] for the directions to try, best first; key = (corridor blocked, -pile behind, -free run, index),
    smaller is better (see the module docstring). ``start_m`` is the start distance behind the target, a number or a
    function of the direction.

    What counts as pile: ``occupied_xy`` (xy of every depth point standing on the belt, the target's own left out:
    undetected objects count too) when given, else ``others_xy`` (the other instances' points), else the other
    instances' centres in ``points``. ``visible(xy)``, when given, must be true at the far end of the corridor: a
    push towards a part of the belt the camera did not see would look empty."""
    ws_lo = np.asarray(workspace_m[0][:2], dtype=np.float64)
    ws_hi = np.asarray(workspace_m[1][:2], dtype=np.float64)
    lo = ws_lo + config["margin_m"]
    hi = ws_hi - config["margin_m"]
    target_xy = np.asarray(target_xy, dtype=np.float64)[:2]
    previous_xy = None
    if previous is not None and np.linalg.norm(np.asarray(previous)[:2]) > 0:
        previous_xy = np.asarray(previous, dtype=np.float64)[:2] / np.linalg.norm(np.asarray(previous)[:2])
    if occupied_xy is not None:
        pile = np.asarray(occupied_xy, dtype=np.float64).reshape(-1, 2) - target_xy
    elif others_xy is not None:
        pile = np.asarray(others_xy, dtype=np.float64).reshape(-1, 2) - target_xy
    else:
        pile = np.asarray([np.asarray(q, dtype=np.float64)[:2] for q in points.values()],
                          dtype=np.float64).reshape(-1, 2) - target_xy
        pile = pile[np.linalg.norm(pile, axis=1) > 1e-6]
    distance = np.linalg.norm(pile, axis=1)
    near = (distance < config["spread_radius_m"]) & (distance > 1e-9)
    weights = 1.0 - distance[near] / config["spread_radius_m"]
    units = pile[near] / distance[near, None]
    scale = 1.0 / max(1, len(pile)) if occupied_xy is not None or others_xy is not None else 1.0
    corridor_m = config["push_m"] + config["max_reach_m"]
    ranked = []
    for k in range(config["directions"]):
        angle = 2 * math.pi * k / config["directions"]
        d = np.array([math.cos(angle), math.sin(angle)])
        if previous_xy is not None and np.dot(d, previous_xy) > math.cos(math.radians(config["min_turn_deg"])) + 1e-9:
            continue
        start = target_xy - (start_m(d) if callable(start_m) else float(start_m)) * d
        end = start + push_travel(config) * d
        landed = target_xy + config["push_m"] * d
        if not all(np.all(p >= lo) and np.all(p <= hi) for p in (start, end, landed)):
            continue
        if visible is not None and not visible(target_xy + corridor_m * d):
            continue
        behind = float(np.sum(weights * np.maximum(0.0, -(units @ d)))) * scale
        along = pile @ d
        across = np.abs(pile @ np.array([-d[1], d[0]]))
        ahead = along[(along > 0) & (along <= corridor_m) & (across <= config["corridor_half_width_m"])]
        allowed = config["corridor_max_points"] if occupied_xy is not None else 0      # depth noise on the belt
        blocked = len(ahead) > allowed
        free = float(np.sort(ahead)[allowed]) if blocked else corridor_m
        edge_clear = float(np.min(np.concatenate([landed - ws_lo, ws_hi - landed])))
        edge_risk = edge_clear < _EDGE_KEEP_CLEAR_M
        ranked.append(((bool(blocked), bool(edge_risk), -round(behind, 6), -round(free, 6), k), d))
    return sorted(ranked, key=lambda item: item[0])


def push_directions(target_xy, points, workspace_m, previous, config, start_m, others_xy=None):
    """Directions (unit xy) to try, best first (rank_directions without the keys)."""
    return [d for _, d in rank_directions(target_xy, points, workspace_m, previous, config, start_m, others_xy)]


_SPREAD_CELL_M = 0.0025       # bird's-eye raster cell for the spread search


def _box_sums(counts, a0, a1, c0, c1):
    """For every cell (i, j) of ``counts``: the sum over cells i + a0 .. i + a1 (along) and j + c0 .. j + c1
    (across), inclusive, clipped to the raster."""
    n_a, n_c = counts.shape
    integral = np.zeros((n_a + 1, n_c + 1))
    integral[1:, 1:] = counts.cumsum(0).cumsum(1)
    i = np.arange(n_a)[:, None]
    j = np.arange(n_c)[None, :]
    lo_a, hi_a = np.clip(i + a0, 0, n_a), np.clip(i + a1 + 1, 0, n_a)
    lo_c, hi_c = np.clip(j + c0, 0, n_c), np.clip(j + c1 + 1, 0, n_c)
    return integral[hi_a, hi_c] - integral[lo_a, hi_c] - integral[hi_a, lo_c] + integral[lo_a, lo_c]


def spread_candidates(occupied_xy, tall_xy, half_along, half_across, config, workspace_m, previous, visible=None,
                      obstacle_xy=None):
    """Landing spots and directions that push the pile from where it is dense towards where it is empty, best first:
    [(score, start_xy, d)]. No object is chosen first: the closed jaws come down on any free spot of the belt (no
    tall point inside the footprint grown by start_margin_m) with pile right ahead to push and an empty, seen lane
    beyond it. A push from an object's own pile side is rarely possible in a heap (the jaws would land on the
    neighbours: SJD 2026-12-17, 4 recorded heaps, 7-8 of 8 directions per object blocked), but the gaps at the
    heap's edge are free.

    For each of the `directions` headings d and each raster cell s (spacing _SPREAD_CELL_M) around the pile:
      - land: no tall point within half_along + start_margin_m along and half_across + start_margin_m across;
      - push: more than contact_min_points pile points the jaws' face meets (the pad width) from the front face to
        contact_m ahead of it (a lane wider than the jaws let a push beside the heap, skimming its side, count);
      - beyond: at most corridor_max_points points of ``obstacle_xy`` (everything standing on the belt; the pile
        when None) in the lane over the next push_travel (where the pushed objects go), and visible() true at its
        far end;
      - workspace: start, end and the far end of the pushed objects inside the box shrunk by margin_m;
      - behind: more than contact_min_points pile points behind the start along the push line (a start outside the
        heap that only nicks its corner is not a spreading push);
      - score: the pile points behind the start along the push line (spread_radius_m back, corridor_half_width_m
        either side), then the pile points to push.
    Neighbouring cells give near-identical pushes: a candidate is dropped when a better one with the same direction
    starts within 2 cm."""
    occupied_xy = np.asarray(occupied_xy, dtype=np.float64).reshape(-1, 2)
    tall_xy = np.asarray(tall_xy, dtype=np.float64).reshape(-1, 2)
    obstacle_xy = occupied_xy if obstacle_xy is None else np.asarray(obstacle_xy, dtype=np.float64).reshape(-1, 2)
    if not len(occupied_xy):
        return []
    ws_lo = np.asarray(workspace_m[0][:2], dtype=np.float64)
    ws_hi = np.asarray(workspace_m[1][:2], dtype=np.float64)
    lo_ws = ws_lo + config["margin_m"]
    hi_ws = ws_hi - config["margin_m"]
    previous_xy = None
    if previous is not None and np.linalg.norm(np.asarray(previous)[:2]) > 0:
        previous_xy = np.asarray(previous, dtype=np.float64)[:2] / np.linalg.norm(np.asarray(previous)[:2])
    cell = _SPREAD_CELL_M
    reach = config["spread_radius_m"] + config["contact_m"] + push_travel(config) + 0.05
    centre = occupied_xy.mean(axis=0)

    def cells(metres):
        return int(math.ceil(metres / cell))

    margin = config["start_margin_m"]
    out = []
    for k in range(config["directions"]):
        angle = 2 * math.pi * k / config["directions"]
        d = np.array([math.cos(angle), math.sin(angle)])
        if previous_xy is not None and np.dot(d, previous_xy) > math.cos(math.radians(config["min_turn_deg"])) + 1e-9:
            continue
        perp = np.array([-d[1], d[0]])
        frame = np.stack([d, perp])                      # rows: along, across
        occ = (occupied_xy - centre) @ frame.T
        tall = (tall_xy - centre) @ frame.T if len(tall_xy) else np.empty((0, 2))
        obstacles = (obstacle_xy - centre) @ frame.T if len(obstacle_xy) else np.empty((0, 2))
        lo = occ.min(axis=0) - reach
        n = np.ceil((occ.max(axis=0) + reach - lo) / cell).astype(int) + 1

        def raster(points, lo=lo, n=n):
            counts = np.zeros(n)
            if len(points):
                index = np.floor((points - lo) / cell).astype(int)
                inside = np.all((index >= 0) & (index < n), axis=1)
                np.add.at(counts, (index[inside, 0], index[inside, 1]), 1)
            return counts

        occ_r, tall_r, obstacle_r = raster(occ), raster(tall), raster(obstacles)
        foot_a, foot_c = cells(half_along + margin), cells(half_across + margin)
        lane_c = cells(config["corridor_half_width_m"])
        front = cells(half_along)
        landed = _box_sums(tall_r, -foot_a, foot_a, -foot_c, foot_c) == 0
        pad_c = cells(half_across)
        push = _box_sums(occ_r, front + 1, front + cells(config["contact_m"]), -pad_c, pad_c)
        beyond_from = front + cells(config["contact_m"]) + 1
        beyond = _box_sums(obstacle_r, beyond_from, beyond_from + cells(push_travel(config)), -lane_c, lane_c)
        behind = _box_sums(occ_r, -cells(config["spread_radius_m"]), -front - 1, -lane_c, lane_c)
        ok = landed & (push > config["contact_min_points"]) & (beyond <= config["corridor_max_points"]) & \
            (behind > config["contact_min_points"])     # pile behind the start too: from dense to empty
        for i, j in zip(*np.nonzero(ok)):
            start = centre + (lo[0] + (i + 0.5) * cell) * d + (lo[1] + (j + 0.5) * cell) * perp
            end = start + push_travel(config) * d
            far = start + (half_along + config["contact_m"] + push_travel(config)) * d
            if not all(np.all(p >= lo_ws) and np.all(p <= hi_ws) for p in (start, end, far)):
                continue
            if visible is not None and not visible(far):
                continue
            edge_clear = float(np.min(np.concatenate([far - ws_lo, ws_hi - far])))
            edge_risk = edge_clear < _EDGE_KEEP_CLEAR_M
            out.append((bool(edge_risk), float(behind[i, j]), float(push[i, j]), k, start, d))
    out.sort(key=lambda c: (c[0], -c[1], -c[2], c[3]))
    kept = []
    for _, score, _, k, start, d in out:
        if any(k == other_k and np.linalg.norm(start - other) < 0.02 for _, other, _, other_k in kept):
            continue
        kept.append((score, start, d, k))
    return [(score, start, d) for score, start, d, _ in kept]


def nudge_poses(target, direction, belt_z, tip_below_tcp_m, config, start_m):
    d = np.array([direction[0], direction[1], 0.0])
    d /= np.linalg.norm(d)
    z = np.array([0.0, 0.0, -1.0])
    rotation = np.column_stack([np.cross(d, z), d, z])
    down_z = belt_z + config["tip_clearance_m"] + tip_below_tcp_m
    start = np.array([target[0], target[1], down_z]) - start_m * d
    end = start + push_travel(config) * d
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
    outside = {str(row.get("instance_id")) for row in rows
               if row.get("selection_reason") == "OBJECT_OUTSIDE_WORKSPACE"}
    # Plugs outside the workspace box (the drop bin) are neither pushed nor part of the pile.
    clouds = {iid: cloud for iid, cloud in instance_clouds_base(obs).items() if str(iid) not in outside}
    points = {iid: np.median(cloud, axis=0) for iid, cloud in clouds.items()}
    half_along, half_across = closed_jaw_half_extents(settings.gripper)
    margin = config["start_margin_m"]
    tall_xy = _tall_points_xy(obs, plane_info, minimum_depth, config)
    workspace = settings.profile["workspace_m"]


    def others_of(iid):
        others = [cloud[:, :2] for j, cloud in clouds.items() if j != iid]
        return np.concatenate(others) if others else np.empty((0, 2))

    def start_fn(iid):
        def start_m(d, cloud_xy=clouds[iid][:, :2], centre_xy=points[iid][:2]):
            return start_distance(cloud_xy, centre_xy, d, half_along, margin, config["max_reach_m"])
        return start_m

    occupied = visible = None
    if "depth_m" in obs:
        occupied = _occupancy(obs, plane_info, minimum_depth, config)
        visible = _visible_fn(obs, plane_info)

    def occupied_without(iid):
        if occupied is None:
            return None
        mask = (obs.get("instances") or {}).get(iid, {}).get("mask")
        xy, v, u, _ = occupied
        if mask is None:
            return xy
        import cv2  # noqa: PLC0415 — lazy like _fit_belt_plane
        own = cv2.dilate(np.asarray(mask, np.uint8), np.ones((9, 9), np.uint8)) > 0
        return xy[~own[v, u]]

    def _plan_waypoints(poses):
        # nudge_poses already lifts poses[0] (above) by above_m above the push start; avoid adding
        # motion_plan.transit_lift_m on top (double-lift caused TRANSIT_IK_UNREACHABLE near belt edges).
        try:
            return planner.plan_waypoints(poses, transit_lift_m=0.0)
        except TypeError:
            return planner.plan_waypoints(poses)

    def _run_with_previous(prev_dir):
        def ranked(iid):
            return rank_directions(points[iid][:2], points, workspace, prev_dir, config, start_fn(iid),
                                   others_of(iid), occupied_without(iid), visible)

        tries = [0]

        def try_push(target, d, behind, reason, iid):
            """The plan dict, None when skipped or refused, or "stop" once max_plans plans were tried."""
            push_lengths = [config["push_m"]]
            if config["push_m"] > 0.05:
                push_lengths.append(0.05)
            for push_len in push_lengths:
                step_cfg = config if push_len == config["push_m"] else {**config, "push_m": push_len}
                start_xy = np.asarray(target[:2], dtype=np.float64) - behind * d
                end_xy = start_xy + push_travel(step_cfg) * d
                # Fingertips clear the highest belt point under the closed jaws anywhere along the push.
                corners = _footprint_corners(start_xy, d, half_along, half_across) + \
                    _footprint_corners(end_xy, d, half_along, half_across)
                push_belt_z = max(_eval_belt_z(plane_info, c) for c in corners)
                poses = nudge_poses(target, d, push_belt_z, settings.tip_below_tcp_m, step_cfg, behind)
                if not _poses_in_workspace(poses, workspace, step_cfg["margin_m"]):
                    continue                     # out of workspace — skip without counting as a try
                if tries[0] >= config["max_plans"]:
                    return "stop"
                tries[0] += 1
                plan, _, _ = _plan_waypoints(poses)
                if plan is None:
                    continue
                _, quaternion = to_pose(poses[0])
                joints = plan["waypoint_joint_degrees"]
                return {"reason": reason, "instance_id": iid, "target_m": [float(v) for v in target],
                        "direction": [float(d[0]), float(d[1]), 0.0], "quaternion_wxyz": [float(v) for v in quaternion],
                        "start_distance_m": float(behind),
                        "transit_joint_degrees": plan["transit_joint_degrees"], "above_joint_degrees": joints[0],
                        "down_position_m": [float(v) for v in poses[1][:3, 3]],
                        "end_position_m": [float(v) for v in poses[2][:3, 3]],
                        "up_position_m": [float(v) for v in poses[3][:3, 3]]}
            return None

        def object_pushes(items):
            for iid, reason in items:
                target = points[iid]
                belt_z = _eval_belt_z(plane_info, target[:2])
                if not (workspace[0][2] <= belt_z <= workspace[1][2]):
                    return "stop"                # belt plane is at an implausible height
                if not _supports_target(plane_info, obs, iid):
                    continue                     # the plane is not under this target (pipeline's supports())
                others_xy = others_of(iid)
                start_m = start_fn(iid)
                for _, d in ranked(iid):
                    behind = start_m(d)
                    if _footprint_blocked(target[:2] - behind * d, d, half_along, half_across, margin, others_xy, tall_xy):
                        continue                 # the closed jaws would land on something
                    result = try_push(target, d, behind, reason, iid)
                    if result is not None:
                        return result
            return None

        targets = nudge_targets(points, rows, avoid_positions_m, avoid_radius_m, config["cluster_radius_m"])
        first = [(iid, reason) for iid, reason in targets if reason != "spread_pile"]
        result = object_pushes(first)
        if result is not None:
            return None if result == "stop" else result
        if occupied is not None:
            xy, _, _, pile = occupied
            for _, start_xy, d in spread_candidates(xy[pile], tall_xy, half_along, half_across, config, workspace,
                                                    prev_dir, visible, obstacle_xy=xy):
                belt_z = _eval_belt_z(plane_info, start_xy)
                if not (workspace[0][2] <= belt_z <= workspace[1][2]):
                    return None
                result = try_push(np.array([start_xy[0], start_xy[1], belt_z]), d, 0.0, "spread_pile", "")
                if result is not None:
                    return None if result == "stop" else result
        # No depth raster (or no free spot found): push single objects, the best spreading push first.
        spread = [(iid, reason) for iid, reason in targets if reason == "spread_pile"]
        no_direction = (True, True, 0.0, 0.0, 0)
        best = {iid: next(iter(ranked(iid)), (no_direction, None))[0] for iid, _ in spread}
        spread.sort(key=lambda item: best[item[0]])      # stable: ties keep the most-neighbours order
        result = object_pushes(spread)
        return None if result in (None, "stop") else result

    result = _run_with_previous(previous_direction)
    if result is None and previous_direction is not None and np.linalg.norm(np.asarray(previous_direction)[:2]) > 0:
        # Fallback: never leave a solvable scene with no push plan solely because of previous_direction.
        result = _run_with_previous(None)
    return result
