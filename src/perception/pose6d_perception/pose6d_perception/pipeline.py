"""One detection: segment, estimate poses, screen gripper grasps and pick the target (pure, no rclpy)."""

from dataclasses import dataclass, field

import numpy as np

from .arm_clearance import ArmScene
from .frames import to_pose
from .ik import MemoIkPort
from .motion_plan import MotionPlanner
from .nudge import instance_clouds_base, plan_nudge as _plan_nudge_path
from .observation import ObservationStore
from .grasp_screening import _discard, classify_wapr_results, screen_gripper_grasps
from .profiles import with_profile
from .selection import batch_rejection_summary, select_highest_grasp_candidate
from .table_screening import screen_table_grasps, select_table_candidate
from .vision import VisionError
from .object_render import covered_check, dense_samples, object_top_z, render_depth, self_pixels, validate_clutter_config
from .support_plane import fit_support_plane, supports
from pose6d_grasp_tables.table import TableCache

TABLES = TableCache()

REASONS = ("ok", "no_object", "no_candidate", "vision_failed", "calibration_unavailable", "capture_failed",
           "tool_mismatch", "ik_unavailable", "invalid_goal", "canceled")


class Canceled(Exception):
    """Raised by check_cancel when the goal was canceled."""


@dataclass
class DetectionOutcome:
    reason: str
    message: str
    observation_id: str = ""
    instance_id: str = ""
    grasp_id: str = ""
    score: float = 0.0
    t_base_object: list = field(default_factory=lambda: [0.0] * 16)
    prepare_position_m: list = field(default_factory=lambda: [0.0] * 3)
    prepare_quaternion_wxyz: list = field(default_factory=lambda: [1.0, 0.0, 0.0, 0.0])
    prepare_joint_degrees: list = field(default_factory=lambda: [0.0] * 6)
    grasp_position_m: list = field(default_factory=lambda: [0.0] * 3)
    grasp_quaternion_wxyz: list = field(default_factory=lambda: [1.0, 0.0, 0.0, 0.0])
    grasp_joint_degrees: list = field(default_factory=lambda: [0.0] * 6)
    object_width_m: float = 0.0
    required_opening_m: float = 0.0
    candidate_count: int = 0
    instance_count: int = 0
    # The checked path capture -> transit -> prepare -> grasp (motion_plan); zeros when the check did not run.
    transit_position_m: list = field(default_factory=lambda: [0.0] * 3)
    transit_quaternion_wxyz: list = field(default_factory=lambda: [1.0, 0.0, 0.0, 0.0])
    transit_joint_degrees: list = field(default_factory=lambda: [0.0] * 6)
    arm_clearance_m: float = 0.0
    drop_joint_degrees: list = field(default_factory=list)   # profile drop pose on "ok"; empty otherwise
    motion_checked: bool = False
    screening_profile: str = ""
    nudge_available: bool = False
    nudge_reason: str = ""
    nudge_instance_id: str = ""
    nudge_target_m: list = field(default_factory=lambda: [0.0] * 3)
    nudge_direction: list = field(default_factory=lambda: [0.0] * 3)
    nudge_quaternion_wxyz: list = field(default_factory=lambda: [1.0, 0.0, 0.0, 0.0])
    nudge_transit_joint_degrees: list = field(default_factory=lambda: [0.0] * 6)
    nudge_above_joint_degrees: list = field(default_factory=lambda: [0.0] * 6)
    nudge_down_position_m: list = field(default_factory=lambda: [0.0] * 3)
    nudge_end_position_m: list = field(default_factory=lambda: [0.0] * 3)
    nudge_up_position_m: list = field(default_factory=lambda: [0.0] * 3)


def _motion_planner(frame, settings, ik_port, obs, start_joint_degrees=None):
    """The arm-clearance planner for this capture, or None when motion_plan is off or the frame has no arm states
    (replayed bundles). ``start_joint_degrees`` (6 values) is where the arm starts and ends the checked path; None
    = the capture-time joints."""
    config = getattr(settings, "motion_plan", None)
    if config is None or not config["enabled"] or frame.get("arm_states") is None:
        return None
    scene = ArmScene.from_layout(config["layout"], settings.profile["arm"], frame["arm_states"], config)
    start = (np.rad2deg(obs["joint_positions_rad"]).tolist() if start_joint_degrees is None
             else [float(v) for v in start_joint_degrees])
    return MotionPlanner(config, scene, ik_port, obs["T_base_camera"], settings.T_flange_tcp, start,
                         settings.joint_limits_degrees, drop_joint_degrees=settings.profile.get("drop_joint_degrees"))


def _plan_candidates(candidates, rejected, planner):
    """Contact-disc candidates: keep those whose transit/approach/clearance plan passes."""
    if planner is None:
        return candidates
    kept = []
    for grasp in candidates:
        plan, reason, details = planner.plan(grasp["T_camera_prepare_tcp"], grasp["T_camera_grasp_tcp"],
                                             grasp["pregrasp_ik"]["joint_solution_degrees"])
        if plan is None:
            rejected.append(_discard(grasp["grasp_id"], reason, roll_degrees=grasp.get("roll_degrees"), **details))
            continue
        grasp["grasp_ik"] = {**grasp["grasp_ik"], "joint_solution_degrees": plan["grasp_joint_degrees"]}
        grasp["motion_plan"] = plan
        kept.append(grasp)
    return kept


def _screen_instance(item, obs, model, settings, ik_port, planner=None):
    """Return (screened candidates, rejection rows) for one reliable WAPR pose."""
    raw = settings.raw
    candidates, rejected = screen_gripper_grasps(
        obs, np.asarray(item["pose_camera_object"], dtype=np.float64), model["annotation"], model["vertices_obj"],
        motion_config={**raw["grasp_target"], "workspace_m": settings.profile["workspace_m"]}, gripper=settings.gripper, collision_config=raw["grasp_collision"],
        ik_port=ik_port, T_flange_tcp=settings.T_flange_tcp,
        joint_reference_degrees=np.rad2deg(obs["joint_positions_rad"]).tolist(),
        joint_limits_degrees=settings.joint_limits_degrees, selection_config=settings.selection,
        base_frame=settings.profile["base_frame"],
        travel_reference_degrees=None if planner is None else planner.start)
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    kept = []
    for grasp in candidates:
        if grasp.get("grasp_collision", {}).get("status") not in ("clear", "unknown"):
            continue
        grasp["contact_z_base_m"] = float((base_camera @ np.asarray(grasp["T_camera_contact"]))[2, 3])
        kept.append(grasp)
    return _plan_candidates(kept, rejected, planner), rejected


def _instance_mask(obs, instance_id, shape):
    instances = obs.get("instances") or {}
    item = instances.get(instance_id) or instances.get(str(instance_id)) or {}
    mask = item.get("mask")
    return np.zeros(shape, np.uint8) if mask is None else np.asarray(mask, np.uint8)


def _other_instances(obs, instance_id, shape):
    """Union of every other detected instance's mask: never the target's own, never fitted as the belt."""
    others = np.zeros(shape, bool)
    for key, other in (obs.get("instances") or {}).items():
        if str(key) != str(instance_id) and other.get("mask") is not None:
            others |= np.asarray(other["mask"], bool)
    return others


def _screen_table_instance(item, obs, table, settings, ik_port, model, planner=None, sweep_cache=None):
    """Return (candidates, rejection rows, stats) for one reliable WAPR pose against the enabled table.

    The posed mesh is rendered first: an instance with something lying on it is rejected OBJECT_COVERED before
    any grasp is checked, and the rendered surface marks the target's own depth pixels for the gripper sweep.
    """
    raw = settings.raw
    clutter = validate_clutter_config(raw["grasp_collision"])
    camera_object = np.asarray(item["pose_camera_object"], dtype=np.float64)
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    if "mesh_path" not in model:
        raise KeyError("mesh_path")
    samples = dense_samples(model, raw.get("grasp_tables"))
    depth = np.asarray(obs["depth_m"], dtype=np.float64)
    rendered = render_depth(samples, camera_object, obs["K"], depth.shape)
    empty = {"grasps_total": int(len(table)), "passed_cheap": 0, "rejected_by": {}, "checked": []}
    if not np.isfinite(rendered).any():
        return [], [_discard("*", "POSE_OUTSIDE_IMAGE")], {**empty, "covered": None}
    mask = _instance_mask(obs, item.get("instance_id"), depth.shape)
    covered = covered_check(depth, rendered, mask, clutter)
    if covered["rejected"]:
        return [], [_discard("*", "OBJECT_COVERED", pixels=covered["pixels"])], {**empty, "covered": covered}
    others = _other_instances(obs, item.get("instance_id"), depth.shape)
    plane = None
    if clutter["support_clearance_m"] > 0 or clutter["self_edge_px"] > 0:
        import cv2

        objects = cv2.dilate((others | (mask > 0) | np.isfinite(rendered)).astype(np.uint8),
                             np.ones((41, 41), np.uint8)) > 0
        plane = fit_support_plane(depth, obs["K"], objects, clutter["self_view_max_depth_m"])
        if plane is not None and not supports(plane, depth, obs["K"], mask > 0):
            plane = None                        # fitted something else (a wall, the floor beside the belt)
    candidates, rejected, stats = screen_table_grasps(
        obs, camera_object, table,
        motion_config={**raw["grasp_target"], "workspace_m": settings.profile["workspace_m"]},
        gripper=settings.gripper, collision_config=clutter, ik_port=ik_port,
        T_flange_tcp=settings.T_flange_tcp, joint_reference_degrees=np.rad2deg(obs["joint_positions_rad"]).tolist(),
        joint_limits_degrees=settings.joint_limits_degrees, selection_config=settings.selection,
        check_limit=settings.grasp_tables["table_check_limit"], base_frame=settings.profile["base_frame"],
        self_mask=self_pixels(depth, rendered, mask, clutter, K=obs["K"], support_plane=plane, others=others),
        bin_config=settings.profile.get("bin"),
        support_plane=plane if clutter["support_clearance_m"] > 0 else None, motion_planner=planner,
        min_width=settings.grasp_tables.get("min_width_m", 0.0), sweep_cache=sweep_cache,
        travel_reference_degrees=None if planner is None else planner.start)
    stats["covered"] = covered
    stats["support_plane"] = plane
    top = object_top_z(samples, base_camera @ camera_object)
    kept = []
    for grasp in candidates:
        if grasp.get("grasp_collision", {}).get("status") != "clear":
            continue
        grasp["contact_z_base_m"] = float((base_camera @ np.asarray(grasp["T_camera_contact"]))[2, 3])
        grasp["object_top_z_base_m"] = top
        kept.append(grasp)
    return kept, rejected, stats


def _screen_all(classified, obs, model, table, table_problem, settings, ik_port, planner,
                avoid_positions_m, avoid_radius_m, trace, check_cancel, memo=None,
                held_centre_m=None, held_radius_m=0.0):
    """Screen every reliable pose with one settings object; (eligible, unavailable, rows).

    ``memo`` (a dict kept for one capture across screening profiles) holds each instance's sweep measurements."""
    eligible, unavailable, rows = [], [], []
    for item in classified:
        row = {"instance_id": item.get("instance_id"), "status": item.get("status"),
               "selection_status": item.get("selection_status"), "selection_reason": item.get("selection_reason"),
               "pose_reliable": item.get("pose_reliable"), "within_group": item.get("within_group"),
               "reliability_threshold": item.get("reliability_threshold")}
        avoided = outside = held = None
        if item.get("status") == "ok" and item.get("pose_reliable") is True:
            base_object = np.asarray(obs["T_base_camera"], dtype=np.float64) @ np.asarray(
                item["pose_camera_object"], dtype=np.float64)
            outside = outside_workspace(base_object, settings.profile["workspace_m"])
            if outside is None and held_centre_m is not None:
                held = held_distance(base_object, held_centre_m, held_radius_m)
            if outside is None and held is None and len(avoid_positions_m):
                avoided = avoided_by(base_object, avoid_positions_m, avoid_radius_m)
        if outside is not None:
            row.update(selection_status="unavailable", selection_reason="OBJECT_OUTSIDE_WORKSPACE",
                       grasp_block_reason=f"物体原点在工作区外（{outside}）")
        elif held is not None:
            row.update(selection_status="unavailable", selection_reason="HELD_OBJECT",
                       grasp_block_reason=f"夹爪正拿着的物体（距夹爪中心 {held * 1000:.0f} mm）")
        elif avoided is not None:
            row.update(selection_status="unavailable", selection_reason="AVOIDED",
                       grasp_block_reason=f"位于第 {avoided + 1} 个避开位置 {avoid_radius_m * 1000:.0f} mm 内（之前抓取失败）")
        elif item.get("status") == "ok" and item.get("pose_reliable") is True:
            if not model["grasp_enabled"]:
                row.update(selection_status="unavailable", selection_reason="GRASP_DISABLED_FOR_MODEL")
            elif table is None and table_problem and settings.profile.get("bin"):
                # Table-enabled object whose table cannot be loaded: discs ignore the bin, so no fallback.
                trace.setdefault("table_problems", {})[str(item.get("instance_id"))] = table_problem
                row.update(selection_status="unavailable", selection_reason="GRASP_TABLE_FAILED",
                           grasp_block_reason=table_problem, table_problem=table_problem)
            elif table is not None or model["annotation"] is not None:
                check_cancel()
                if table is not None:
                    try:
                        sweep_cache = None if memo is None else memo.setdefault(str(item.get("instance_id")), {})
                        candidates, rejected, stats = _screen_table_instance(item, obs, table, settings, ik_port, model,
                                                                           planner, sweep_cache)
                        trace.setdefault("table", {})[str(item.get("instance_id"))] = stats
                        best = select_table_candidate(candidates)
                    except (Canceled, TimeoutError):
                        raise
                    except Exception as exc:
                        # Recorded per instance: a later instance must not overwrite an earlier failure.
                        screening_problem = f"{type(exc).__name__}: {exc}"
                        failures = trace.setdefault("table_problems", {})
                        failures[str(item.get("instance_id"))] = screening_problem
                        trace["table_problem"] = "; ".join(f"{iid}: {text}" for iid, text in failures.items())
                        row["table_problem"] = screening_problem
                        if settings.profile.get("bin"):
                            # Contact discs ignore the bin walls and the clutter checks: no fallback in a bin.
                            row.update(selection_status="unavailable", selection_reason="GRASP_TABLE_FAILED",
                                       grasp_block_reason=screening_problem)
                            rows.append(row)
                            continue
                        if model["annotation"] is not None:
                            candidates, rejected = _screen_instance(item, obs, model, settings, ik_port, planner)
                            best = select_highest_grasp_candidate(candidates)
                        else:
                            row.update(selection_status="unavailable",
                                       selection_reason="GRASP_TABLE_UNAVAILABLE",
                                       grasp_block_reason=screening_problem)
                            rows.append(row)
                            continue
                else:
                    candidates, rejected = _screen_instance(item, obs, model, settings, ik_port, planner)
                    best = select_highest_grasp_candidate(candidates)
                trace.setdefault("candidates", {})[str(item.get("instance_id"))] = candidates
                if best is not None:
                    eligible.append((item, best))
                    row.update(selection_status="eligible", grasp_ready=True)
                else:
                    reasons = [r.get("reason") for r in rejected]
                    if "GRASP_CHECK_UNAVAILABLE" in reasons:
                        unavailable.append(next(r for r in rejected if r.get("reason") == "GRASP_CHECK_UNAVAILABLE"))
                    row.update(selection_status="no_candidate", grasp_screening_rejections=rejected)
            elif table_problem:
                row.update(selection_status="unavailable", selection_reason="GRASP_TABLE_UNAVAILABLE",
                           grasp_block_reason=table_problem)
            else:
                row.update(selection_status="unavailable", selection_reason="GRASP_ANNOTATION_UNAVAILABLE")
        rows.append(row)
    return eligible, unavailable, rows


def select_across_instances(eligible, preferred_down_angle_deg=None):
    """Clear the pile top-down: highest object first (table candidates: object top z in base; contact-disc
    candidates: contact z), then least joint travel. With ``preferred_down_angle_deg`` only the objects whose
    grasp is at most that far from vertical take part while any is; steeper grasps are the fallback (2026-12-17:
    a 39 deg neck grasp on the top object beat a 1 deg grasp on one 16 mm lower and folded r's wrist into its
    own base column on the lift)."""
    if preferred_down_angle_deg is not None:
        level = [pair for pair in eligible if pair[1].get("vertical_down_angle_deg") is not None
                 and float(pair[1]["vertical_down_angle_deg"]) <= preferred_down_angle_deg]
        eligible = level or eligible
    return min(eligible, key=lambda pair: (-float(pair[1].get("object_top_z_base_m", pair[1]["contact_z_base_m"])),
                                           float(pair[1]["joint_travel_score_deg"]), str(pair[0]["instance_id"])))


def _enabled_table(model):
    if model.get("table_dir") is None:
        return None, None
    return TABLES.get(model["table_dir"], model["model_sha256"], model.get("mesh_scale_to_m"))


DEFAULT_AVOID_RADIUS_M = 0.025


def avoided_by(base_object, avoid_positions_m, radius_m):
    """Index of the first avoid point within radius_m of the object origin (base frame), else None."""
    origin = np.asarray(base_object, dtype=np.float64)[:3, 3]
    for index, point in enumerate(avoid_positions_m):
        if np.linalg.norm(origin - np.asarray(point, dtype=np.float64)) <= radius_m:
            return index
    return None


def held_pad_centre(T_base_camera, T_flange_color, T_flange_tcp):
    """Base-frame position of the gripper pad centre (the tool TCP) at the photo: base<-camera, camera<-flange,
    flange<-tcp."""
    base_tcp = (np.asarray(T_base_camera, dtype=np.float64) @ np.linalg.inv(np.asarray(T_flange_color, dtype=np.float64))
                @ np.asarray(T_flange_tcp, dtype=np.float64))
    return base_tcp[:3, 3]


def held_distance(base_object, centre_m, radius_m):
    """Distance (m) from the object origin to the pad centre when it is within radius_m, else None."""
    distance = float(np.linalg.norm(np.asarray(base_object, dtype=np.float64)[:3, 3] - np.asarray(centre_m)))
    return distance if distance <= radius_m else None


def outside_workspace(base_object, workspace_m):
    """None when the object origin (base frame) lies inside workspace_m (bounds inclusive), else its coordinates as
    text. 2026-12-17 SJD r: plugs already in the drop bin were screened like belt plugs."""
    origin = np.asarray(base_object, dtype=np.float64)[:3, 3]
    bounds = np.asarray(workspace_m, dtype=np.float64)
    if np.all(origin >= bounds[0]) and np.all(origin <= bounds[1]):
        return None
    return ", ".join(f"{axis}={value:.3f}" for axis, value in zip("xyz", origin))


def _mark_outside_by_cloud(rows, obs, workspace_m):
    """Mark rows without a reliable pose (never origin-checked in _screen_all) OBJECT_OUTSIDE_WORKSPACE when the
    per-axis median of their base-frame depth cloud lies outside workspace_m. Rows without a usable cloud stay
    as they are; the clouds are built only when such a row exists. 2026-12-17 SJD r: 28 bin plugs had no
    reliable pose and still counted as objects seen, so the pick tree never saw the belt empty."""
    pending = [row for row in rows if not (row.get("status") == "ok" and row.get("pose_reliable") is True)
               and row.get("selection_reason") != "OBJECT_OUTSIDE_WORKSPACE"]
    if not pending:
        return
    clouds = instance_clouds_base(obs)
    for row in pending:
        cloud = clouds.get(str(row.get("instance_id")))
        if cloud is None:
            continue
        centre = np.eye(4)
        centre[:3, 3] = np.median(cloud, axis=0)
        outside = outside_workspace(centre, workspace_m)
        if outside is not None:
            row.update(selection_status="unavailable", selection_reason="OBJECT_OUTSIDE_WORKSPACE",
                       grasp_block_reason=f"物体点云中位点在工作区外（{outside}）")


def detect(frame, object_id, settings, vision, ik_port, *, on_stage=lambda stage: None,
           check_cancel=lambda: None, deadline=None, trace=None, tool_problem=lambda: None,
           avoid_positions_m=(), avoid_radius_m=DEFAULT_AVOID_RADIUS_M,
           screening_profiles=(), plan_nudge=False, previous_nudge_direction=None,
           plan_start_joint_degrees=None, holding_object=False) -> DetectionOutcome:
    """Run one detection. deadline (time.monotonic(), or None) caps every vision service wait.

    ``trace`` (a dict, optional) receives the intermediate results for the debug bundle:
    ``frame``, ``instances`` (YOLO box/class/confidence + SAM mask), ``poses`` (WAPR results),
    ``rows`` (per-instance screening verdicts), ``annotation`` (the model's grasp regions), ``eligible`` and
    ``selected``. ``table_problem`` is why the grasp table is not usable for this model, or, when screening an
    instance against the table raised, every instance's failure joined into one line; ``table_problems`` maps
    each such instance id to its failure (also in that row's ``table_problem``). A table failure falls back to
    contact discs only when the profile has no ``bin``: discs ignore the bin walls and the clutter checks, so in a
    bin the instance becomes ``unavailable`` / ``GRASP_TABLE_FAILED``. The same holds for a table-enabled object
    whose table cannot be loaded (that problem is then also recorded per instance in ``table_problems``);
    objects with no grasp table at all keep the disc path.

    ``avoid_positions_m`` (base-frame x,y,z points) skips every instance whose object origin lies within
    ``avoid_radius_m`` of one (selection_reason AVOIDED, no grasp screening): a pick tree passes the objects a
    grasp already failed on, so the next detection picks another one.

    ``tool_problem`` returns why the controller's active tool cannot be used (or None). It is checked after
    the poses, right before grasp IK screening, so a wrong tool still yields YOLO/SAM/pose results.

    ``plan_start_joint_degrees`` (6 values, or None = the capture-time joints) is where the arm starts the next pick:
    the motion plan checks the path from and back to it, and joint travel is scored from it (the IK seeds stay
    the capture-time joints). ``holding_object`` skips every instance whose object origin lies within
    ``grasp_selection.held_object_exclusion_m`` of the pad centre at the photo (selection_reason HELD_OBJECT,
    no screening).
    """
    trace = {} if trace is None else trace
    trace["frame"] = frame
    object_id = object_id or settings.default_object_id
    trace["object_id"] = object_id
    model = settings.models.get(object_id)
    if model is None:
        return DetectionOutcome("invalid_goal", f"unknown object_id {object_id}")
    trace["annotation"] = model["annotation"]
    table, table_problem = _enabled_table(model)
    trace["table_problem"] = table_problem
    trace["uses_table"] = table is not None
    trace["bin"] = settings.profile.get("bin")
    trace["gripper"] = settings.gripper
    if frame["T_base_camera"] is None:
        return DetectionOutcome("calibration_unavailable", frame["calibration_detail"])
    held_centre = None
    if holding_object:
        T_flange_color = getattr(settings, "T_flange_color", None)
        if T_flange_color is None:
            return DetectionOutcome("invalid_goal", "holding_object needs the hand-eye calibration T_flange_color")
        held_centre = held_pad_centre(frame["T_base_camera"], T_flange_color, settings.T_flange_tcp)
    configured = getattr(settings, "screening_profiles", None) or {"order": ["strict"], "profiles": {"strict": {}}}
    names = list(screening_profiles) or list(configured["order"])
    unknown = [name for name in names if name not in configured["profiles"]]
    if unknown:
        return DetectionOutcome("invalid_goal", f"unknown screening profile {unknown[0]}")
    store = ObservationStore()
    oid = store.freeze(rgb=frame["rgb"], depth_m=frame["depth_m"], K=frame["K"], timestamp_ns=frame["timestamp_ns"],
                       camera_frame=frame["camera_frame"], T_base_camera=frame["T_base_camera"],
                       object_id=object_id, joint_positions_rad=frame["joint_positions_rad"])
    try:
        check_cancel()
        on_stage("segment")
        try:
            instances = vision.detect_and_segment(oid, frame["rgb"], deadline=deadline)
        except VisionError as error:
            return DetectionOutcome("vision_failed", f"segmentation: {error}", observation_id=oid)
        vision_limits = settings.raw["vision"]
        store.set_instances(oid, instances, {}, max_count=vision_limits["max_detections"],
                            max_bytes=vision_limits["max_mask_bytes"])
        trace["instances"] = store.get(oid)["instances"]
        usable = [iid for iid, item in store.get(oid)["instances"].items()
                  if item.get("status") == "ok" and item.get("valid_depth_pixels", 0) >= 4]
        if not usable:
            return DetectionOutcome("no_object", f"{len(instances)} detections, none with a mask and valid depth",
                                    observation_id=oid)

        check_cancel()
        on_stage("pose")
        _, request = store.batch_request(oid, object_id=object_id, model_sha256=model["model_sha256"])
        try:
            results = vision.batch_register(request, object_id, model["model_sha256"], deadline=deadline)
        except VisionError as error:
            return DetectionOutcome("vision_failed", f"pose: {error}", observation_id=oid, instance_count=len(usable))

        check_cancel()
        on_stage("screen")
        classified = classify_wapr_results(results, settings.raw["wapr_reliability"]["minimum_within_group"])
        trace["poses"] = classified
        problem = tool_problem()
        if problem:
            return DetectionOutcome("tool_mismatch", problem, observation_id=oid, instance_count=len(usable))
        obs = store.get(oid)
        # One capture, so one answer per IK question: a later profile (and the planner) re-asks the same ones.
        ik_port = MemoIkPort(ik_port)
        planner = _motion_planner(frame, settings, ik_port, obs, plan_start_joint_degrees)
        trace["plan_start_joint_degrees"] = None if planner is None else list(planner.start)
        memo = {}
        trace["motion_plan_checked"] = planner is not None
        trace["screening"] = []
        for name in names:
            profiled = with_profile(settings, configured["profiles"][name])
            eligible, unavailable, rows = _screen_all(classified, obs, model, table, table_problem, profiled, ik_port,
                                                      planner, avoid_positions_m, avoid_radius_m, trace, check_cancel,
                                                      memo, held_centre_m=held_centre,
                                                      held_radius_m=settings.selection["held_object_exclusion_m"])
            trace["screening"].append({"profile": name, "eligible": len(eligible)})
            if eligible or unavailable:
                break
        trace["screening_profile"] = name
        _mark_outside_by_cloud(rows, obs, settings.profile["workspace_m"])
        trace["rows"] = rows
        trace["eligible"] = eligible

        outside = sum(row.get("selection_reason") == "OBJECT_OUTSIDE_WORKSPACE" for row in rows)
        if rows and outside == len(rows):
            # Only plugs outside the box (e.g. in the drop bin): the belt itself is empty.
            return DetectionOutcome("no_object", f"{len(rows)} 个物体都在工作区外（例如已在料箱里）",
                                    observation_id=oid, instance_count=0, screening_profile=name)
        # Objects outside the box are not "seen": a pick tree ends the run (belt empty) on instance_count 0.
        seen = len(usable) - outside

        check_cancel()
        on_stage("select")
        if not eligible:
            if unavailable:
                errors = sorted({e for r in unavailable for e in r.get("check_errors", [])})
                return DetectionOutcome("ik_unavailable", "grasp IK checks could not run: " + "; ".join(errors),
                                        observation_id=oid, instance_count=seen, screening_profile=name)
            if model["annotation"] is None and table is None and not (table_problem and settings.profile.get("bin")):
                detail = (f"抓取表不可用：{table_problem}" if table_problem
                          else "模型没有抓取标注，也没有启用的抓取表")
            else:
                detail = batch_rejection_summary(rows)
            outcome = DetectionOutcome("no_candidate", detail, observation_id=oid, instance_count=seen,
                                       screening_profile=name)
            if plan_nudge and getattr(settings, "nudge", {}).get("enabled"):
                plan = _plan_nudge_path(obs, rows, settings, planner, list(avoid_positions_m), avoid_radius_m,
                                        previous_nudge_direction)
                trace["nudge"] = plan
                if plan is not None:
                    outcome = _with_nudge(outcome, plan)
            return outcome
        item, best = select_across_instances(eligible, settings.selection.get("preferred_down_angle_deg"))
        trace["selected"] = (item, best)
        outcome = _outcome(oid, item, best, obs, seen, len(eligible), name)
        outcome.drop_joint_degrees = _floats(settings.profile.get("drop_joint_degrees") or [])
        return outcome
    except Canceled:
        return DetectionOutcome("canceled", "detection canceled", observation_id=oid)


def _floats(values) -> list:
    return [float(v) for v in values]


def _outcome(oid, item, best, obs, instance_count, candidate_count, screening_profile="") -> DetectionOutcome:
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    prepare_position, prepare_quaternion = to_pose(base_camera @ np.asarray(best["T_camera_prepare_tcp"]))
    grasp_position, grasp_quaternion = to_pose(base_camera @ np.asarray(best["T_camera_grasp_tcp"]))
    base_object = base_camera @ np.asarray(item["pose_camera_object"], dtype=np.float64)
    return DetectionOutcome(
        "ok", f"instance {item['instance_id']} grasp {best['grasp_id']} roll {best['roll_degrees']} deg, "
              f"width {best['object_width_m'] * 1000:.1f} mm (open to {best['required_opening_m'] * 1000:.0f} mm), contact z {best['contact_z_base_m'] * 1000:.1f} mm in base"
        + (f", arm clearance {best['motion_plan']['arm_clearance_m'] * 1000:.0f} mm via transit"
           if best.get("motion_plan") else ", arm path NOT checked"),
        observation_id=oid, instance_id=str(item["instance_id"]), grasp_id=str(best["grasp_id"]),
        score=float(item.get("score", 0.0)), t_base_object=base_object.reshape(-1).tolist(),
        prepare_position_m=_floats(prepare_position), prepare_quaternion_wxyz=_floats(prepare_quaternion),
        prepare_joint_degrees=_floats(best["pregrasp_ik"]["joint_solution_degrees"]),
        grasp_position_m=_floats(grasp_position), grasp_quaternion_wxyz=_floats(grasp_quaternion),
        grasp_joint_degrees=_floats(best["grasp_ik"]["joint_solution_degrees"]),
        object_width_m=float(best["object_width_m"]),
        required_opening_m=float(best["required_opening_m"]),
        candidate_count=candidate_count, instance_count=instance_count, screening_profile=screening_profile,
        **_motion_fields(best.get("motion_plan")))


def _motion_fields(plan) -> dict:
    if not plan:
        return {}
    return {"transit_position_m": _floats(plan["transit_position_m"]),
            "transit_quaternion_wxyz": _floats(plan["transit_quaternion_wxyz"]),
            "transit_joint_degrees": _floats(plan["transit_joint_degrees"]),
            "arm_clearance_m": float(plan["arm_clearance_m"]), "motion_checked": True}


def _with_nudge(outcome, plan):
    outcome.nudge_available = True
    outcome.nudge_reason = plan["reason"]
    outcome.nudge_instance_id = str(plan["instance_id"])
    outcome.nudge_target_m = _floats(plan["target_m"])
    outcome.nudge_direction = _floats(plan["direction"])
    outcome.nudge_quaternion_wxyz = _floats(plan["quaternion_wxyz"])
    outcome.nudge_transit_joint_degrees = _floats(plan["transit_joint_degrees"])
    outcome.nudge_above_joint_degrees = _floats(plan["above_joint_degrees"])
    outcome.nudge_down_position_m = _floats(plan["down_position_m"])
    outcome.nudge_end_position_m = _floats(plan["end_position_m"])
    outcome.nudge_up_position_m = _floats(plan["up_position_m"])
    outcome.message += f"; nudge {plan['reason']} instance {plan['instance_id']}"
    return outcome
