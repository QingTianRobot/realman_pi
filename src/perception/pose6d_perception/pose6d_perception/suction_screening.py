"""ROS-free suction candidate screening and local-axis roll selection."""

import math

import numpy as np

from .geometry import (angle_to_vertical_down_degrees, configured_transform, rigid,
                       suction_pose, tcp_target, tcp_targets)
from .scoring import assess_prepare_pose
from .suction_collision import check_suction_path


def validate_suction_selection_config(config=None):
    values = {"maximum_down_angle_deg": 60.0,
              "joint_travel_weights": [1.0] * 6, **(config or {})}
    maximum_angle = values["maximum_down_angle_deg"]
    weights = np.asarray(values["joint_travel_weights"], dtype=np.float64)
    if (type(maximum_angle) not in (int, float) or not math.isfinite(maximum_angle)
            or not 0 <= maximum_angle <= 180):
        raise ValueError("suction_selection.maximum_down_angle_deg must be in 0..180 degrees")
    if weights.shape != (6,) or not np.isfinite(weights).all() or np.any(weights <= 0):
        raise ValueError("suction_selection.joint_travel_weights must contain six positive weights")
    values["maximum_down_angle_deg"] = float(maximum_angle)
    values["joint_travel_weights"] = weights.tolist()
    return values


def rotate_contact_about_local_z(contact, angle_degrees):
    """Roll a contact frame about suction axis +Z without moving its origin."""
    result = rigid(contact).copy()
    angle = math.radians(float(angle_degrees))
    c, s = math.cos(angle), math.sin(angle)
    local_rotation = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    result[:3, :3] = result[:3, :3] @ local_rotation
    return rigid(result)


def weighted_joint_travel(joint_target_degrees, joint_reference_degrees, weights):
    target = np.asarray(joint_target_degrees, dtype=np.float64)
    reference = np.asarray(joint_reference_degrees, dtype=np.float64)
    weights = np.asarray(weights, dtype=np.float64)
    if (target.shape != (6,) or reference.shape != (6,) or weights.shape != (6,)
            or not np.isfinite(target).all() or not np.isfinite(reference).all()
            or not np.isfinite(weights).all() or np.any(weights <= 0)):
        raise ValueError("joint travel score requires six finite joints and positive weights")
    return float(np.sum(weights * np.abs(target - reference)))


def classify_wapr_results(results, minimum_within_group):
    """Apply the reliability gate before downstream candidate screening."""
    if (type(minimum_within_group) not in (int, float) or not math.isfinite(minimum_within_group)
            or minimum_within_group < 0):
        raise ValueError("minimum_within_group must be finite and non-negative")
    classified = []
    for item in results:
        entry = dict(item)
        if entry.get("status") != "ok":
            entry["selection_status"] = "failed"
            classified.append(entry)
            continue
        within_group = entry.get("within_group")
        if (type(within_group) not in (int, float) or not math.isfinite(within_group)):
            entry["pose_reliable"] = False
            entry["selection_status"] = "deprecated"
            entry["selection_reason"] = "INVALID_WITHIN_GROUP"
        else:
            entry["pose_reliable"] = within_group >= minimum_within_group
            if not entry["pose_reliable"]:
                entry["selection_status"] = "deprecated"
                entry["selection_reason"] = "WITHIN_GROUP_BELOW_THRESHOLD"
        entry["reliability_threshold"] = float(minimum_within_group)
        classified.append(entry)
    return classified


def _discard(grasp_id, reason, **details):
    return {"grasp_id": grasp_id, "status": "deprecated", "reason": reason, **details}


def screen_suction_grasps(obs, T_camera_object, annotation, *, motion_config, suction,
                          collision_config, ik_port, T_flange_tcp, joint_reference_degrees,
                          joint_limits_degrees, selection_config, base_frame="base"):
    """Filter annotated grasps, then select one reachable roll per grasp.

    Collision geometry is axisymmetric, so it is checked once before roll
    generation. An ``unknown`` depth result is retained and attached to the
    selected candidate; an explicit collision removes the annotation candidate.
    """
    selection = validate_suction_selection_config(selection_config)
    annotated_grasps = (annotation or {}).get("grasps", [])
    if not annotated_grasps:
        return [], [_discard("*", "NO_SUCTION_ANNOTATIONS")]
    minimum_joints, maximum_joints = joint_limits_degrees
    minimum_joints = np.asarray(minimum_joints, dtype=np.float64)
    maximum_joints = np.asarray(maximum_joints, dtype=np.float64)
    q_ref = np.asarray(joint_reference_degrees, dtype=np.float64)
    weights = np.asarray(selection["joint_travel_weights"], dtype=np.float64)
    if (minimum_joints.shape != (6,) or maximum_joints.shape != (6,) or q_ref.shape != (6,)
            or not np.isfinite(minimum_joints).all() or not np.isfinite(maximum_joints).all()
            or not np.isfinite(q_ref).all() or np.any(minimum_joints >= maximum_joints)):
        return [], [_discard("*", "CONTROLLER_LIMITS_OR_JOINT_REFERENCE_INVALID")]

    T_base_camera = obs.get("T_base_camera")
    if T_base_camera is None:
        return [], [_discard("*", "MISSING_BASE_CAMERA")]
    prepare_distance = float(motion_config["prepare_distance_m"])
    contact_offset = float(motion_config.get("contact_offset_m", 0.0))
    contact_tcp = configured_transform(motion_config["T_contact_tcp"])
    selected, discarded = [], []

    for grasp in annotated_grasps:
        grasp_id = grasp.get("grasp_id", "")
        if grasp.get("status") == "deprecated":
            discarded.append(_discard(grasp_id, "ANNOTATION_DEPRECATED"))
            continue
        try:
            contact, normal = suction_pose(T_camera_object, grasp["contact_region"])
            prepared_contact = tcp_target(contact, normal, prepare_distance, np.eye(4))
            prepared_tcp = tcp_target(contact, normal, prepare_distance, contact_tcp)
            down_angle = angle_to_vertical_down_degrees(
                rigid(T_base_camera) @ rigid(prepared_contact))
        except (KeyError, TypeError, ValueError, np.linalg.LinAlgError):
            discarded.append(_discard(grasp_id, "INVALID_CONTACT_OR_PREPARE_POSE"))
            continue

        if down_angle > selection["maximum_down_angle_deg"]:
            discarded.append(_discard(grasp_id, "DOWN_ANGLE_EXCEEDED", down_angle_deg=down_angle,
                                      maximum_down_angle_deg=selection["maximum_down_angle_deg"]))
            continue
        assessment = assess_prepare_pose(T_base_camera, prepared_contact, prepared_tcp,
                                         motion_config, suction)
        if assessment.get("workspace_valid") is not True:
            discarded.append(_discard(grasp_id, "PREPARE_WORKSPACE_INVALID",
                                      workspace_valid=assessment.get("workspace_valid"),
                                      workspace_reason=assessment.get("workspace_reason")))
            continue

        collision = check_suction_path(obs, contact, None, suction, collision_config)
        if collision.get("status") == "collision":
            discarded.append(_discard(grasp_id, "SUCTION_PATH_COLLISION", suction_collision=collision))
            continue

        roll_candidates, check_errors, check_failures = [], [], []
        roll_rejections = {
            "prepare_workspace_invalid_rolls": [],
            "contact_ik_unreachable_rolls": [],
            "prepare_ik_unreachable_rolls": [],
            "invalid_ik_joint_solution_rolls": [],
        }
        for roll_degrees in range(0, 360, 45):
            rolled_contact = rotate_contact_about_local_z(contact, roll_degrees)
            suction_tcp = tcp_target(rolled_contact, normal, -contact_offset, contact_tcp)
            rolled_prepare_contact = tcp_target(rolled_contact, normal, prepare_distance, np.eye(4))
            rolled_prepare_tcp = tcp_target(rolled_contact, normal, prepare_distance, contact_tcp)
            rolled_assessment = assess_prepare_pose(T_base_camera, rolled_prepare_contact,
                                                    rolled_prepare_tcp, motion_config, suction)
            if rolled_assessment.get("workspace_valid") is not True:
                roll_rejections["prepare_workspace_invalid_rolls"].append(roll_degrees)
                continue
            suction_ik = ik_port.solve_preferred(
                T_base_camera, suction_tcp, T_flange_tcp, q_ref.tolist(),
                minimum_joints.tolist(), maximum_joints.tolist(), weights.tolist())
            if suction_ik.get("checked") is not True or type(suction_ik.get("reachable")) is not bool:
                reason = suction_ik.get("reason") or "CONTACT_IK_UNAVAILABLE"
                check_errors.append(reason)
                check_failures.append({"stage": "contact_ik", "roll_degrees": roll_degrees,
                                       "reason": reason})
                continue
            if suction_ik.get("reachable") is not True:
                roll_rejections["contact_ik_unreachable_rolls"].append(roll_degrees)
                continue
            prepare_ik = ik_port.solve_preferred(
                T_base_camera, rolled_prepare_tcp, T_flange_tcp, q_ref.tolist(),
                minimum_joints.tolist(), maximum_joints.tolist(), weights.tolist())
            if prepare_ik.get("checked") is not True or type(prepare_ik.get("reachable")) is not bool:
                reason = prepare_ik.get("reason") or "PREPARE_IK_UNAVAILABLE"
                check_errors.append(reason)
                check_failures.append({"stage": "prepare_ik", "roll_degrees": roll_degrees,
                                       "reason": reason})
                continue
            if prepare_ik.get("reachable") is not True:
                roll_rejections["prepare_ik_unreachable_rolls"].append(roll_degrees)
                continue
            try:
                travel_score = weighted_joint_travel(
                    prepare_ik["joint_solution_degrees"], q_ref, weights)
            except (KeyError, TypeError, ValueError):
                check_errors.append("INVALID_IK_JOINT_SOLUTION")
                roll_rejections["invalid_ik_joint_solution_rolls"].append(roll_degrees)
                continue
            tangent = rolled_contact[:3, 0]
            roll_candidates.append({
                "grasp_id": grasp_id,
                "status": grasp.get("status", "candidate"),
                "contact_region": grasp["contact_region"],
                "radius_m": grasp["contact_region"]["radius_m"],
                "T_camera_contact": rolled_contact.tolist(),
                "normal_camera": normal.tolist(),
                "tangent_camera": tangent.tolist(),
                "tool_name": motion_config.get("tool_name", "tcpsuck"),
                "analytic_ik": suction_ik,
                "pregrasp_ik": prepare_ik,
                "suction_collision": collision,
                "tcp_targets": tcp_targets(T_base_camera, suction_tcp, rolled_prepare_tcp,
                                           base_frame),
                "T_camera_suction_tcp": suction_tcp.tolist(),
                "T_camera_prepare_contact": rolled_prepare_contact.tolist(),
                "T_camera_prepare_tcp": rolled_prepare_tcp.tolist(),
                "vertical_down_angle_deg": rolled_assessment.get("vertical_down_angle_deg"),
                "workspace_valid": True,
                "workspace_reason": None,
                "roll_degrees": roll_degrees,
                "joint_travel_score_deg": travel_score,
            })

        if not roll_candidates:
            if check_errors:
                discarded.append(_discard(grasp_id, "SUCTION_CHECK_UNAVAILABLE",
                                          check_errors=sorted(set(check_errors)),
                                          check_failures=check_failures,
                                          roll_rejections=roll_rejections))
            else:
                discarded.append(_discard(grasp_id, "NO_ROLL_WITH_CONTACT_AND_PREPARE_IK",
                                          roll_rejections=roll_rejections))
            continue
        selected.append(min(roll_candidates, key=lambda item: item["joint_travel_score_deg"]))
    return selected, discarded
