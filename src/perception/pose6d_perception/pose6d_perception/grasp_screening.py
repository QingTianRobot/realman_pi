"""ROS-free parallel-gripper candidate screening.

Each annotated contact region (centre + outward normal on the object mesh) becomes one gripper grasp:
the gripper approaches along the inward normal, its jaws close across the direction in which the mesh is
narrowest within finger depth of the contact, and its TCP sits ``grasp_depth_m`` below the surface. A
parallel gripper is symmetric about its approach axis, so only the two jaw orientations 0 and 180 degrees
are tried, and the one with the smaller weighted joint travel from the capture-time joints is kept.
"""

import math

import numpy as np

from .geometry import (angle_to_vertical_down_degrees, configured_transform, gripper_grasp_frame,
                       jaw_closing_direction, rigid, surface_contact_pose, tcp_target, tcp_targets)
from .grasp_collision import check_grasp_path
from .scoring import assess_prepare_pose

JAW_ROLLS_DEGREES = (0, 180)


def validate_grasp_selection_config(config=None):
    values = {"maximum_down_angle_deg": 60.0, "preferred_down_angle_deg": None,
              "joint_travel_weights": [1.0] * 6, "held_object_exclusion_m": 0.08, **(config or {})}
    maximum_angle = values["maximum_down_angle_deg"]
    weights = np.asarray(values["joint_travel_weights"], dtype=np.float64)
    if (type(maximum_angle) not in (int, float) or not math.isfinite(maximum_angle)
            or not 0 <= maximum_angle <= 180):
        raise ValueError("grasp_selection.maximum_down_angle_deg must be in 0..180 degrees")
    if weights.shape != (6,) or not np.isfinite(weights).all() or np.any(weights <= 0):
        raise ValueError("grasp_selection.joint_travel_weights must contain six positive weights")
    values["maximum_down_angle_deg"] = float(maximum_angle)
    preferred = values["preferred_down_angle_deg"]
    if preferred is not None:
        if (type(preferred) not in (int, float) or not math.isfinite(preferred)
                or not 0 <= preferred <= maximum_angle):
            raise ValueError("grasp_selection.preferred_down_angle_deg must be in 0..maximum_down_angle_deg degrees")
        values["preferred_down_angle_deg"] = float(preferred)
    held = values["held_object_exclusion_m"]
    if type(held) not in (int, float) or not math.isfinite(held) or held <= 0:
        raise ValueError("grasp_selection.held_object_exclusion_m must be a positive distance in metres")
    values["held_object_exclusion_m"] = float(held)
    values["joint_travel_weights"] = weights.tolist()
    return values


def validate_gripper_config(gripper):
    """Check the gripper geometry and return it with float values."""
    if not isinstance(gripper, dict):
        raise ValueError("gripper must be a mapping")
    values = dict(gripper)
    for key in ("max_opening_m", "finger_depth_m", "finger_thickness_m"):
        value = values.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"gripper.{key} must be a positive finite number")
        values[key] = float(value)
    clearance = values.get("clearance_m", 0.0)
    if type(clearance) not in (int, float) or not math.isfinite(clearance) or clearance < 0:
        raise ValueError("gripper.clearance_m must be finite and non-negative")
    values["clearance_m"] = float(clearance)
    if values.get("closing_axis") not in ("x", "y"):
        raise ValueError("gripper.closing_axis must be x or y (the TCP axis the jaws close along)")
    boxes = values.get("wrist_boxes", [])
    if not isinstance(boxes, list):
        raise ValueError("gripper.wrist_boxes must be a list of {name, center_m, size_m}")
    checked = []
    for index, box in enumerate(boxes):
        where = f"gripper.wrist_boxes[{index}]"
        if not isinstance(box, dict) or not isinstance(box.get("name"), str) or not box["name"]:
            raise ValueError(f"{where} needs a name")
        try:
            center = np.asarray(box.get("center_m"), dtype=np.float64)
            size = np.asarray(box.get("size_m"), dtype=np.float64)
        except (TypeError, ValueError):
            raise ValueError(f"{where} center_m and size_m must be three numbers") from None
        if (center.shape != (3,) or size.shape != (3,) or not np.isfinite(center).all()
                or not np.isfinite(size).all() or np.any(size <= 0)):
            raise ValueError(f"{where} center_m and size_m must be three numbers, sizes positive")
        checked.append({"name": box["name"], "center_m": center.tolist(), "size_m": size.tolist()})
    values["wrist_boxes"] = checked
    return values


def gripper_envelope(gripper):
    """Open-gripper body used for the workspace check: radius = half span, length = finger depth."""
    return {"body_radius_m": gripper["max_opening_m"] / 2 + gripper["finger_thickness_m"],
            "body_length_m": gripper["finger_depth_m"]}


def approach_corridor(gripper):
    """Cylinder cross-section of the open gripper for the depth corridor check."""
    return {"diameter_m": gripper["max_opening_m"] + 2 * gripper["finger_thickness_m"]}


def rotate_about_local_z(pose, angle_degrees):
    """Roll a frame about its own +Z without moving its origin."""
    result = rigid(pose).copy()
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


def screen_gripper_grasps(obs, T_camera_object, annotation, vertices_obj, *, motion_config, gripper,
                          collision_config, ik_port, T_flange_tcp, joint_reference_degrees,
                          joint_limits_degrees, selection_config, base_frame="base",
                          travel_reference_degrees=None):
    """Turn annotated contact regions into reachable gripper grasps (at most one per region).

    The depth corridor is checked once per region before IK. An ``unknown`` depth result is kept and
    attached to the candidate; an explicit collision removes the region.
    """
    selection = validate_grasp_selection_config(selection_config)
    gripper = validate_gripper_config(gripper)
    annotated_grasps = (annotation or {}).get("grasps", [])
    if not annotated_grasps:
        return [], [_discard("*", "NO_GRASP_ANNOTATIONS")]
    if vertices_obj is None:
        return [], [_discard("*", "MESH_VERTICES_UNAVAILABLE")]
    minimum_joints, maximum_joints = joint_limits_degrees
    minimum_joints = np.asarray(minimum_joints, dtype=np.float64)
    maximum_joints = np.asarray(maximum_joints, dtype=np.float64)
    q_ref = np.asarray(joint_reference_degrees, dtype=np.float64)
    # Joint travel is scored from where the next pick starts (the pick loop: the drop pose); IK stays seeded at q_ref.
    q_travel = q_ref if travel_reference_degrees is None else np.asarray(travel_reference_degrees, dtype=np.float64)
    weights = np.asarray(selection["joint_travel_weights"], dtype=np.float64)
    if (minimum_joints.shape != (6,) or maximum_joints.shape != (6,) or q_ref.shape != (6,)
            or not np.isfinite(minimum_joints).all() or not np.isfinite(maximum_joints).all()
            or not np.isfinite(q_ref).all() or np.any(minimum_joints >= maximum_joints)):
        return [], [_discard("*", "CONTROLLER_LIMITS_OR_JOINT_REFERENCE_INVALID")]

    T_base_camera = obs.get("T_base_camera")
    if T_base_camera is None:
        return [], [_discard("*", "MISSING_BASE_CAMERA")]
    prepare_distance = float(motion_config["prepare_distance_m"])
    grasp_depth = float(motion_config.get("grasp_depth_m", 0.0))
    grasp_tcp = configured_transform(motion_config["T_grasp_tcp"])
    envelope = gripper_envelope(gripper)
    corridor = approach_corridor(gripper)
    object_rotation = rigid(T_camera_object)[:3, :3]
    selected, discarded = [], []

    for grasp in annotated_grasps:
        grasp_id = grasp.get("grasp_id", "")
        if grasp.get("status") == "deprecated":
            discarded.append(_discard(grasp_id, "ANNOTATION_DEPRECATED"))
            continue
        region = grasp.get("contact_region")
        try:
            contact, normal = surface_contact_pose(T_camera_object, region)
        except (KeyError, TypeError, ValueError, np.linalg.LinAlgError):
            discarded.append(_discard(grasp_id, "INVALID_CONTACT_OR_PREPARE_POSE"))
            continue
        try:
            direction_obj, object_width = jaw_closing_direction(vertices_obj, region, gripper["finger_depth_m"])
        except (KeyError, TypeError, ValueError):
            discarded.append(_discard(grasp_id, "JAW_AXIS_UNAVAILABLE"))
            continue
        required_opening = object_width + 2 * gripper["clearance_m"]
        if required_opening > gripper["max_opening_m"]:
            discarded.append(_discard(grasp_id, "OBJECT_WIDER_THAN_GRIPPER", object_width_m=object_width,
                                      required_opening_m=required_opening,
                                      max_opening_m=gripper["max_opening_m"]))
            continue
        try:
            closing_camera = object_rotation @ direction_obj
            frame = gripper_grasp_frame(contact, closing_camera, gripper["closing_axis"])
            prepared_contact = tcp_target(frame, normal, prepare_distance, np.eye(4))
            prepared_tcp = tcp_target(frame, normal, prepare_distance, grasp_tcp)
            down_angle = angle_to_vertical_down_degrees(rigid(T_base_camera) @ rigid(prepared_contact))
        except (KeyError, TypeError, ValueError, np.linalg.LinAlgError):
            discarded.append(_discard(grasp_id, "INVALID_CONTACT_OR_PREPARE_POSE"))
            continue

        if down_angle > selection["maximum_down_angle_deg"]:
            discarded.append(_discard(grasp_id, "DOWN_ANGLE_EXCEEDED", down_angle_deg=down_angle,
                                      maximum_down_angle_deg=selection["maximum_down_angle_deg"]))
            continue
        assessment = assess_prepare_pose(T_base_camera, prepared_contact, prepared_tcp, motion_config, envelope)
        if assessment.get("workspace_valid") is not True:
            discarded.append(_discard(grasp_id, "PREPARE_WORKSPACE_INVALID",
                                      workspace_valid=assessment.get("workspace_valid"),
                                      workspace_reason=assessment.get("workspace_reason")))
            continue

        collision = check_grasp_path(obs, contact, None, corridor, collision_config)
        if collision.get("status") == "collision":
            discarded.append(_discard(grasp_id, "GRASP_PATH_COLLISION", grasp_collision=collision))
            continue

        roll_candidates, check_errors, check_failures = [], [], []
        roll_rejections = {
            "prepare_workspace_invalid_rolls": [],
            "grasp_ik_unreachable_rolls": [],
            "prepare_ik_unreachable_rolls": [],
            "invalid_ik_joint_solution_rolls": [],
        }
        for roll_degrees in JAW_ROLLS_DEGREES:
            rolled = rotate_about_local_z(frame, roll_degrees)
            rolled_grasp_tcp = tcp_target(rolled, normal, -grasp_depth, grasp_tcp)
            rolled_prepare_contact = tcp_target(rolled, normal, prepare_distance, np.eye(4))
            rolled_prepare_tcp = tcp_target(rolled, normal, prepare_distance, grasp_tcp)
            rolled_assessment = assess_prepare_pose(T_base_camera, rolled_prepare_contact,
                                                    rolled_prepare_tcp, motion_config, envelope)
            if rolled_assessment.get("workspace_valid") is not True:
                roll_rejections["prepare_workspace_invalid_rolls"].append(roll_degrees)
                continue
            grasp_ik = ik_port.solve_preferred(
                T_base_camera, rolled_grasp_tcp, T_flange_tcp, q_ref.tolist(),
                minimum_joints.tolist(), maximum_joints.tolist(), weights.tolist())
            if grasp_ik.get("checked") is not True or type(grasp_ik.get("reachable")) is not bool:
                reason = grasp_ik.get("reason") or "GRASP_IK_UNAVAILABLE"
                check_errors.append(reason)
                check_failures.append({"stage": "grasp_ik", "roll_degrees": roll_degrees, "reason": reason})
                continue
            if grasp_ik.get("reachable") is not True:
                roll_rejections["grasp_ik_unreachable_rolls"].append(roll_degrees)
                continue
            prepare_ik = ik_port.solve_preferred(
                T_base_camera, rolled_prepare_tcp, T_flange_tcp, q_ref.tolist(),
                minimum_joints.tolist(), maximum_joints.tolist(), weights.tolist())
            if prepare_ik.get("checked") is not True or type(prepare_ik.get("reachable")) is not bool:
                reason = prepare_ik.get("reason") or "PREPARE_IK_UNAVAILABLE"
                check_errors.append(reason)
                check_failures.append({"stage": "prepare_ik", "roll_degrees": roll_degrees, "reason": reason})
                continue
            if prepare_ik.get("reachable") is not True:
                roll_rejections["prepare_ik_unreachable_rolls"].append(roll_degrees)
                continue
            try:
                travel_score = weighted_joint_travel(prepare_ik["joint_solution_degrees"], q_travel, weights)
            except (KeyError, TypeError, ValueError):
                check_errors.append("INVALID_IK_JOINT_SOLUTION")
                roll_rejections["invalid_ik_joint_solution_rolls"].append(roll_degrees)
                continue
            roll_candidates.append({
                "grasp_id": grasp_id,
                "status": grasp.get("status", "candidate"),
                "contact_region": region,
                "T_camera_contact": rolled.tolist(),
                "normal_camera": normal.tolist(),
                "closing_direction_camera": closing_camera.tolist(),
                "object_width_m": object_width,
                "required_opening_m": required_opening,
                "tool_name": motion_config.get("tool_name", "tcpgrip"),
                "grasp_ik": grasp_ik,
                "pregrasp_ik": prepare_ik,
                "grasp_collision": collision,
                "tcp_targets": tcp_targets(T_base_camera, rolled_grasp_tcp, rolled_prepare_tcp, base_frame),
                "T_camera_grasp_tcp": rolled_grasp_tcp.tolist(),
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
                discarded.append(_discard(grasp_id, "GRASP_CHECK_UNAVAILABLE",
                                          check_errors=sorted(set(check_errors)),
                                          check_failures=check_failures,
                                          roll_rejections=roll_rejections))
            else:
                discarded.append(_discard(grasp_id, "NO_ROLL_WITH_GRASP_AND_PREPARE_IK",
                                          roll_rejections=roll_rejections))
            continue
        selected.append(min(roll_candidates, key=lambda item: item["joint_travel_score_deg"]))
    return selected, discarded
