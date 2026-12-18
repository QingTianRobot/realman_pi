"""Screen an enabled grasp table against one live object pose (pure, no rclpy).

Each table grasp is a full gripper pose T_O_G (G: +y closing, +z approach, origin between the pads). In camera
coordinates T_C_G = T_C_O T_O_G. The gripper body sits ``pad_offset_m`` back along -z, so the TCP (pad centre)
is T_C_G Tz(-pad_offset_m). The approach enters the object ``entry_depth_m`` behind G along -z: that entry frame
is the reported "contact" and the start of the prepare pose. Cheap filters (width, down angle, prepare
workspace) run on every passing grasp. The survivors are ordered operator (stage "manual") grasps first, then
by tilt from vertical in 10 deg bins, then by table score; the first ``check_limit`` get the open-gripper sweep
against depth (the target's own pixels excluded), the bin walls when a bin is configured, and grasp + prepare IK.
The first that passes everything is the candidate, unless its roll twin (the same grasp turned 180 deg about the
approach axis: the parallel jaws hold the same way) also passes with less joint travel from the reference pose
(2026-12-17: tables list both rolls with equal scores, so the first of the pair always won and a third of the SJD
picks turned the wrist 130-160 deg on the way down).
"""

import numpy as np

from pose6d_grasp_tables.gripper_model import GripperModel

from .bin_check import check_bin, wall_boxes
from .geometry import angle_to_vertical_down_degrees, configured_transform, rigid, tcp_targets
from .grasp_screening import (_discard, gripper_envelope, validate_gripper_config,
                              validate_grasp_selection_config, weighted_joint_travel)
from .gripper_sweep import VERDICT_KEYS, fingertip_clearance, measure_sweep, swept_boxes, sweep_verdict
from .scoring import assess_prepare_pose

TILT_BIN_DEG = 10.0


def _count(stats, key):
    stats["rejected_by"][key] = stats["rejected_by"].get(key, 0) + 1


def _back(distance):
    """Tz(-distance): from G to the gripper body's pad centre."""
    T = np.eye(4)
    T[2, 3] = -float(distance)
    return T


def _twin_index(grasps, index):
    """The table row holding ``index`` rolled 180 deg about its approach axis (same origin and approach, closing
    axis reversed), or None."""
    poses = np.asarray(grasps["T_O_G"], dtype=np.float64)
    pose = poses[index]
    same = (np.all(np.abs(poses[:, :3, 3] - pose[:3, 3]) < 1e-6, axis=1)
            & (np.einsum("nk,k->n", poses[:, :3, 2], pose[:3, 2]) > 1 - 1e-6)
            & (np.einsum("nk,k->n", poses[:, :3, 1], pose[:3, 1]) < -1 + 1e-6)
            & np.isclose(np.asarray(grasps["pad_offset_m"], dtype=np.float64), float(grasps["pad_offset_m"][index])))
    found = np.flatnonzero(same)
    return int(found[0]) if len(found) else None


def _solve(ik_port, T_base_camera, T_camera_tcp, T_flange_tcp, q_ref, minimum, maximum, weights):
    return ik_port.solve_preferred(T_base_camera, T_camera_tcp, T_flange_tcp, q_ref.tolist(), minimum.tolist(),
                                   maximum.tolist(), weights.tolist(), retry_seeds=True)


def screen_table_grasps(obs, T_camera_object, table, *, motion_config, gripper, collision_config, ik_port,
                        T_flange_tcp, joint_reference_degrees, joint_limits_degrees, selection_config, check_limit,
                        base_frame="base", self_mask=None, bin_config=None, support_plane=None, motion_planner=None,
                        min_width=0.0, sweep_cache=None, travel_reference_degrees=None):
    """Screen ``table`` against one object pose (see the module docstring).

    ``sweep_cache`` (a dict kept by the caller for one instance of one capture) stores each grasp's depth sweep
    measurement, so a second screening profile that only relaxes ``gripper_sweep.VERDICT_KEYS`` re-judges the
    stored measurements instead of ray-testing the depth image again."""
    selection = validate_grasp_selection_config(selection_config)
    gripper = validate_gripper_config(gripper)
    # Grasp tables assume +y is the closing axis.  Any other configuration means the table was generated
    # for a different gripper and cannot be used safely.
    if gripper.get("closing_axis") != "y":
        raise ValueError(
            f"grasp table path requires gripper.closing_axis = y; "
            f"configured value is {gripper.get('closing_axis')!r}"
        )
    stats = {"grasps_total": int(len(table)), "passed_cheap": 0, "rejected_by": {}, "checked": []}
    T_base_camera = obs.get("T_base_camera")
    if T_base_camera is None:
        return [], [_discard("*", "MISSING_BASE_CAMERA")], stats
    minimum = np.asarray(joint_limits_degrees[0], dtype=np.float64)
    maximum = np.asarray(joint_limits_degrees[1], dtype=np.float64)
    q_ref = np.asarray(joint_reference_degrees, dtype=np.float64)
    # Joint travel is scored from where the next pick starts (the pick loop: the drop pose); IK stays seeded at q_ref.
    q_travel = q_ref if travel_reference_degrees is None else np.asarray(travel_reference_degrees, dtype=np.float64)
    weights = np.asarray(selection["joint_travel_weights"], dtype=np.float64)
    grasp_tcp = configured_transform(motion_config["T_grasp_tcp"])
    prepare_distance = float(motion_config["prepare_distance_m"])
    envelope = gripper_envelope(gripper)
    model = GripperModel.from_config(gripper)
    walls = wall_boxes(bin_config) if bin_config else None
    base_camera = rigid(T_base_camera)
    camera_object = rigid(T_camera_object)
    max_width = gripper["max_opening_m"] - 2 * gripper["clearance_m"]
    grasps = table.grasps

    def cheap_item(index, count=True):
        """The cheap filters for one table row: its frames, or None (counted in stats when ``count``)."""
        def drop(key):
            if count:
                _count(stats, key)
        width = float(grasps["contact_width_m"][index])
        if not np.isfinite(width) or width <= 0 or width > max_width:
            return drop("WIDTH_EXCEEDS_GRIPPER")
        if width < min_width:                       # pins and thin ribs: tables made before min_width_m was raised
            return drop("WIDTH_BELOW_MINIMUM")
        offset = float(grasps["pad_offset_m"][index])
        entry_depth = float(grasps["entry_depth_m"][index])
        camera_grasp = camera_object @ rigid(grasps["T_O_G"][index])
        approach = camera_grasp[:3, 2]
        entry = camera_grasp.copy()
        entry[:3, 3] -= entry_depth * approach
        prepare_contact = entry.copy()
        prepare_contact[:3, 3] -= prepare_distance * approach
        prepare_tcp = prepare_contact @ _back(offset) @ grasp_tcp
        down_angle = angle_to_vertical_down_degrees(base_camera @ prepare_contact)
        if down_angle > selection["maximum_down_angle_deg"]:
            return drop("DOWN_ANGLE_EXCEEDED")
        assessment = assess_prepare_pose(T_base_camera, prepare_contact, prepare_tcp, motion_config, envelope)
        if assessment.get("workspace_valid") is not True:
            return drop("PREPARE_WORKSPACE_INVALID")
        opening = min(width + 2 * gripper["clearance_m"], gripper["max_opening_m"])
        if support_plane is not None:
            # A few corner heights, no pixels: done here so grasps into the belt never use up check_limit.
            fingers = [("finger", lo, hi) for name, (lo, hi) in model.boxes_G(opening, offset).items()
                       if name.startswith("finger")]
            clearance = fingertip_clearance(camera_grasp, fingers, support_plane)
            if clearance is not None and clearance < float(collision_config["support_clearance_m"]):
                return drop("GRASP_PATH_COLLISION:support")
        return {"index": int(index), "grasp_id": f"t{int(grasps['grasp_id'][index])}", "width": width,
                "score": float(grasps["score"][index]), "camera_grasp": camera_grasp, "entry": entry,
                "prepare_contact": prepare_contact, "prepare_tcp": prepare_tcp, "down_angle": down_angle,
                "offset": offset, "opening": opening,
                "back": entry_depth + prepare_distance, "manual": str(grasps["stage"][index]) == "manual"}

    cheap = [item for item in (cheap_item(index) for index in table.passing_order()) if item is not None]
    stats["passed_cheap"] = len(cheap)
    # passing_order() is manual first, then highest score; a stable sort keeps that order inside each group.
    cheap.sort(key=lambda item: (not item["manual"], int(item["down_angle"] // TILT_BIN_DEG)))

    candidates, rejected = [], []

    def checked_row(item, status, reason, **details):
        return {"grasp_id": item["grasp_id"], "T_camera_contact": item["entry"].tolist(), "status": status,
                "reason": reason, "part": details.get("part"), "wall": details.get("wall"),
                "T_camera_grasp": item["camera_grasp"].tolist(), "pad_offset_m": item["offset"],
                "opening_m": item["opening"]}

    def reject(item, reason, key=None, **details):
        rejected.append(_discard(item["grasp_id"], reason, **details))
        _count(stats, key or reason)
        stats["checked"].append(checked_row(item, "rejected", reason, **details))

    # Everything the measurement depends on besides the grasp itself: the depth-side collision settings.
    sweep_settings = repr(sorted((key, value) for key, value in collision_config.items() if key not in VERDICT_KEYS))
    def check(item):
        """The expensive checks for one cheap item: its candidate dict, or None (rejection recorded)."""
        boxes = swept_boxes(model, item["opening"], item["offset"], item["back"], gripper.get("wrist_boxes", []))
        key = (item["index"], item["opening"], item["offset"], item["back"], sweep_settings)
        measure = None if sweep_cache is None else sweep_cache.get(key)
        if measure is None:
            measure = measure_sweep(obs["depth_m"], obs["K"], item["camera_grasp"], boxes, self_mask, collision_config)
            if sweep_cache is not None:
                sweep_cache[key] = measure
        sweep = sweep_verdict(measure, collision_config)
        if sweep["status"] == "collision":
            reject(item, "GRASP_PATH_COLLISION", f"GRASP_PATH_COLLISION:{sweep['part']}",
                   grasp_collision=sweep, part=sweep["part"])
            return None
        if sweep["status"] != "clear":
            reject(item, "DEPTH_MISSING_OR_OCCLUDED", grasp_collision=sweep)
            return None
        verdict = None
        if walls is not None:
            verdict = check_bin(base_camera @ item["camera_grasp"], boxes, base_camera @ item["prepare_tcp"],
                                bin_config, walls)
            if verdict["status"] == "collision":
                reject(item, "BIN_COLLISION", f"BIN_COLLISION:{verdict['wall']}", wall=verdict["wall"],
                       part=verdict["part"])
                return None
        grasp_target = item["camera_grasp"] @ _back(item["offset"]) @ grasp_tcp
        grasp_ik = _solve(ik_port, T_base_camera, grasp_target, T_flange_tcp, q_ref, minimum, maximum, weights)
        if grasp_ik.get("checked") is not True or type(grasp_ik.get("reachable")) is not bool:
            reason = grasp_ik.get("reason") or "GRASP_IK_UNAVAILABLE"
            reject(item, "GRASP_CHECK_UNAVAILABLE", check_errors=[reason],
                   check_failures=[{"stage": "grasp_ik", "roll_degrees": 0, "reason": reason}])
            return None
        if grasp_ik["reachable"] is not True:
            reject(item, "GRASP_IK_UNREACHABLE")
            return None
        prepare_ik = _solve(ik_port, T_base_camera, item["prepare_tcp"], T_flange_tcp, q_ref, minimum, maximum, weights)
        if prepare_ik.get("checked") is not True or type(prepare_ik.get("reachable")) is not bool:
            reason = prepare_ik.get("reason") or "PREPARE_IK_UNAVAILABLE"
            reject(item, "GRASP_CHECK_UNAVAILABLE", check_errors=[reason],
                   check_failures=[{"stage": "prepare_ik", "roll_degrees": 0, "reason": reason}])
            return None
        if prepare_ik["reachable"] is not True:
            reject(item, "PREPARE_IK_UNREACHABLE")
            return None
        try:
            travel = weighted_joint_travel(prepare_ik["joint_solution_degrees"], q_travel, weights)
        except (KeyError, TypeError, ValueError):
            reject(item, "GRASP_CHECK_UNAVAILABLE", check_errors=["INVALID_IK_JOINT_SOLUTION"], check_failures=[])
            return None
        plan = None
        if motion_planner is not None:
            plan, reason, details = motion_planner.plan(item["prepare_tcp"], grasp_target,
                                                        prepare_ik["joint_solution_degrees"])
            if plan is None:
                key = reason
                if reason == "ARM_PATH_COLLISION":
                    key = f"ARM_PATH_COLLISION:{details.get('own_part')}~{details.get('obstacle')}"
                reject(item, reason, key, **details)
                return None
            grasp_ik = {**grasp_ik, "joint_solution_degrees": plan["grasp_joint_degrees"]}
        stats["checked"].append(checked_row(item, "candidate", None))
        return {
            "grasp_id": item["grasp_id"], "status": "candidate", "source": "table", "table_index": item["index"],
            "table_score": item["score"], "contact_region": None,
            "T_camera_contact": item["entry"].tolist(),
            "normal_camera": (-item["camera_grasp"][:3, 2]).tolist(),
            "closing_direction_camera": item["camera_grasp"][:3, 1].tolist(),
            "object_width_m": item["width"], "required_opening_m": item["opening"],
            "pad_offset_m": item["offset"], "T_camera_grasp": item["camera_grasp"].tolist(),
            "tool_name": motion_config.get("tool_name", "tcpgrip"),
            "grasp_ik": grasp_ik, "pregrasp_ik": prepare_ik, "grasp_collision": sweep, "bin": verdict,
            "tcp_targets": tcp_targets(T_base_camera, grasp_target, item["prepare_tcp"], base_frame),
            "T_camera_grasp_tcp": grasp_target.tolist(),
            "T_camera_prepare_contact": item["prepare_contact"].tolist(),
            "T_camera_prepare_tcp": item["prepare_tcp"].tolist(),
            "vertical_down_angle_deg": item["down_angle"], "workspace_valid": True, "workspace_reason": None,
            "roll_degrees": 0, "joint_travel_score_deg": travel, "motion_plan": plan,
        }

    for item in cheap[:check_limit]:
        best = check(item)
        if best is None:
            continue
        twin_index = _twin_index(grasps, item["index"])
        twin = None if twin_index is None else cheap_item(twin_index, count=False)
        if twin is not None:
            other = check(twin)
            if other is not None and other["joint_travel_score_deg"] < best["joint_travel_score_deg"]:
                best = other
        candidates.append(best)
        break
    if not candidates:
        rejected.append(_discard("*", "TABLE_FILTERED", grasps_total=stats["grasps_total"],
                                 passed_cheap=stats["passed_cheap"], checked=len(stats["checked"]),
                                 rejected_by=dict(stats["rejected_by"])))
    return candidates, rejected, stats


def select_table_candidate(candidates):
    """Screening stops at the first grasp that passes, so this is that grasp (or None)."""
    return min(candidates, key=lambda item: (-float(item["table_score"]), float(item["joint_travel_score_deg"]),
                                             str(item["grasp_id"])), default=None)
