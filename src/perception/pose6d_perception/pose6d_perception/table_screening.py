"""Screen an enabled grasp table against one live object pose (pure, no rclpy).

Each table grasp is a full gripper pose T_O_G (G: +y closing, +z approach, origin between the pads). In camera
coordinates T_C_G = T_C_O T_O_G. The approach enters the object ``entry_depth_m`` behind G along -z: that entry
frame is the "contact" for the depth corridor and the start of the prepare pose. Cheap filters (width, down
angle, prepare workspace) run on every passing grasp; the corridor and IK run on the best ``check_limit`` only,
best score first, and stop once a grasp passes and the next score is lower.
"""

import numpy as np

from .geometry import angle_to_vertical_down_degrees, configured_transform, rigid, tcp_targets
from .grasp_collision import check_grasp_path
from .grasp_screening import (_discard, approach_corridor, gripper_envelope, validate_gripper_config,
                              validate_grasp_selection_config, weighted_joint_travel)
from .scoring import assess_prepare_pose


def _count(stats, reason):
    stats["rejected_by"][reason] = stats["rejected_by"].get(reason, 0) + 1


def _solve(ik_port, T_base_camera, T_camera_tcp, T_flange_tcp, q_ref, minimum, maximum, weights):
    return ik_port.solve_preferred(T_base_camera, T_camera_tcp, T_flange_tcp, q_ref.tolist(), minimum.tolist(),
                                   maximum.tolist(), weights.tolist())


def screen_table_grasps(obs, T_camera_object, table, *, motion_config, gripper, collision_config, ik_port,
                        T_flange_tcp, joint_reference_degrees, joint_limits_degrees, selection_config, check_limit,
                        base_frame="base"):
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
    weights = np.asarray(selection["joint_travel_weights"], dtype=np.float64)
    grasp_tcp = configured_transform(motion_config["T_grasp_tcp"])
    prepare_distance = float(motion_config["prepare_distance_m"])
    envelope, corridor = gripper_envelope(gripper), approach_corridor(gripper)
    base_camera = rigid(T_base_camera)
    camera_object = rigid(T_camera_object)
    max_width = gripper["max_opening_m"] - 2 * gripper["clearance_m"]
    grasps = table.grasps

    cheap = []
    for index in table.passing_order():
        width = float(grasps["contact_width_m"][index])
        if not np.isfinite(width) or width <= 0 or width > max_width:
            _count(stats, "WIDTH_EXCEEDS_GRIPPER")
            continue
        camera_grasp = camera_object @ rigid(grasps["T_O_G"][index])
        approach = camera_grasp[:3, 2]
        entry = camera_grasp.copy()
        entry[:3, 3] -= float(grasps["entry_depth_m"][index]) * approach
        prepare_contact = entry.copy()
        prepare_contact[:3, 3] -= prepare_distance * approach
        prepare_tcp = prepare_contact @ grasp_tcp
        down_angle = angle_to_vertical_down_degrees(base_camera @ prepare_contact)
        if down_angle > selection["maximum_down_angle_deg"]:
            _count(stats, "DOWN_ANGLE_EXCEEDED")
            continue
        assessment = assess_prepare_pose(T_base_camera, prepare_contact, prepare_tcp, motion_config, envelope)
        if assessment.get("workspace_valid") is not True:
            _count(stats, "PREPARE_WORKSPACE_INVALID")
            continue
        cheap.append({"index": int(index), "grasp_id": f"t{int(grasps['grasp_id'][index])}", "width": width,
                      "score": float(grasps["score"][index]), "camera_grasp": camera_grasp, "entry": entry,
                      "prepare_contact": prepare_contact, "prepare_tcp": prepare_tcp, "down_angle": down_angle})
    stats["passed_cheap"] = len(cheap)

    candidates, rejected = [], []

    def reject(item, reason, **details):
        rejected.append(_discard(item["grasp_id"], reason, **details))
        stats["checked"].append({"grasp_id": item["grasp_id"], "T_camera_contact": item["entry"].tolist(),
                                 "status": "rejected", "reason": reason})

    for item in cheap[:check_limit]:
        if candidates and item["score"] < candidates[0]["table_score"]:
            break
        collision = check_grasp_path(obs, item["entry"], None, corridor, collision_config)
        if collision.get("status") == "collision":
            reject(item, "GRASP_PATH_COLLISION", grasp_collision=collision)
            continue
        grasp_target = item["camera_grasp"] @ grasp_tcp
        grasp_ik = _solve(ik_port, T_base_camera, grasp_target, T_flange_tcp, q_ref, minimum, maximum, weights)
        if grasp_ik.get("checked") is not True or type(grasp_ik.get("reachable")) is not bool:
            reason = grasp_ik.get("reason") or "GRASP_IK_UNAVAILABLE"
            reject(item, "GRASP_CHECK_UNAVAILABLE", check_errors=[reason],
                   check_failures=[{"stage": "grasp_ik", "roll_degrees": 0, "reason": reason}])
            continue
        if grasp_ik["reachable"] is not True:
            reject(item, "GRASP_IK_UNREACHABLE")
            continue
        prepare_ik = _solve(ik_port, T_base_camera, item["prepare_tcp"], T_flange_tcp, q_ref, minimum, maximum, weights)
        if prepare_ik.get("checked") is not True or type(prepare_ik.get("reachable")) is not bool:
            reason = prepare_ik.get("reason") or "PREPARE_IK_UNAVAILABLE"
            reject(item, "GRASP_CHECK_UNAVAILABLE", check_errors=[reason],
                   check_failures=[{"stage": "prepare_ik", "roll_degrees": 0, "reason": reason}])
            continue
        if prepare_ik["reachable"] is not True:
            reject(item, "PREPARE_IK_UNREACHABLE")
            continue
        try:
            travel = weighted_joint_travel(prepare_ik["joint_solution_degrees"], q_ref, weights)
        except (KeyError, TypeError, ValueError):
            reject(item, "GRASP_CHECK_UNAVAILABLE", check_errors=["INVALID_IK_JOINT_SOLUTION"], check_failures=[])
            continue
        stats["checked"].append({"grasp_id": item["grasp_id"], "T_camera_contact": item["entry"].tolist(),
                                 "status": "candidate", "reason": None})
        candidates.append({
            "grasp_id": item["grasp_id"], "status": "candidate", "source": "table", "table_index": item["index"],
            "table_score": item["score"], "contact_region": None,
            "T_camera_contact": item["entry"].tolist(),
            "normal_camera": (-item["camera_grasp"][:3, 2]).tolist(),
            "closing_direction_camera": item["camera_grasp"][:3, 1].tolist(),
            "object_width_m": item["width"], "required_opening_m": item["width"] + 2 * gripper["clearance_m"],
            "tool_name": motion_config.get("tool_name", "tcpgrip"),
            "grasp_ik": grasp_ik, "pregrasp_ik": prepare_ik, "grasp_collision": collision,
            "tcp_targets": tcp_targets(T_base_camera, grasp_target, item["prepare_tcp"], base_frame),
            "T_camera_grasp_tcp": grasp_target.tolist(),
            "T_camera_prepare_contact": item["prepare_contact"].tolist(),
            "T_camera_prepare_tcp": item["prepare_tcp"].tolist(),
            "vertical_down_angle_deg": item["down_angle"], "workspace_valid": True, "workspace_reason": None,
            "roll_degrees": 0, "joint_travel_score_deg": travel,
        })
    if not candidates:
        rejected.append(_discard("*", "TABLE_FILTERED", grasps_total=stats["grasps_total"],
                                 passed_cheap=stats["passed_cheap"], checked=len(stats["checked"]),
                                 rejected_by=dict(stats["rejected_by"])))
    return candidates, rejected, stats


def select_table_candidate(candidates):
    """Highest table score, then lower joint travel."""
    return min(candidates, key=lambda item: (-float(item["table_score"]), float(item["joint_travel_score_deg"]),
                                             str(item["grasp_id"])), default=None)
