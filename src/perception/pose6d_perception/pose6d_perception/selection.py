"""Pick the suction target from screened WAPR batch results (no cooldown, no agitation)."""


def batch_rejection_summary(results):
    """Explain why each WAPR instance or annotated suction pose was rejected."""
    def number(value, digits=1):
        return f"{value:.{digits}f}" if type(value) in (int, float) else "未知"

    summaries = []
    for item in results:
        instance_id = str(item.get("instance_id") or "?")
        label = f"实例 #{instance_id.rsplit(':', 1)[-1]}："
        if item.get("pose_reliable") is False:
            score = item.get("within_group")
            threshold = item.get("reliability_threshold")
            if type(score) in (int, float) and type(threshold) in (int, float):
                reason = f"位姿可靠性筛选未通过（within_group {score:.3f} < {threshold:.3f}）"
            else:
                reason = "位姿可靠性筛选未通过"
            summaries.append(f"{label}{reason}")
            continue

        if item.get("selection_status") == "unavailable" and not item.get("suction_screening_rejections"):
            reason_code = item.get("selection_reason")
            if reason_code == "CONTROLLER_SOFT_LIMITS_UNAVAILABLE":
                reason = f"控制器软限位检查不可用（{item.get('suction_block_reason') or '未能读取软限位'}）"
            elif reason_code == "SUCTION_ANNOTATION_UNAVAILABLE":
                reason = "吸盘标注不可用"
            elif reason_code == "SUCTION_DISABLED_FOR_MODEL":
                reason = "模型配置已禁用吸取"
            elif reason_code == "SUCTION_MOTION_DISABLED":
                reason = "吸取运动配置未启用"
            else:
                reason = f"吸取检查不可用（{item.get('suction_block_reason') or reason_code or '原因未知'}）"
            summaries.append(f"{label}{reason}")
            continue

        for rejection in item.get("suction_screening_rejections", []):
            grasp_id = rejection.get("grasp_id")
            grasp = f"吸取位 {grasp_id} " if grasp_id and grasp_id != "*" else ""
            reason_code = rejection.get("reason")
            if reason_code == "DOWN_ANGLE_EXCEEDED":
                reason = (f"下压角 {number(rejection.get('down_angle_deg'))}° 超过上限 "
                          f"{number(rejection.get('maximum_down_angle_deg'))}°")
            elif reason_code == "PREPARE_WORKSPACE_INVALID":
                reason = f"准备位工作区未通过（{rejection.get('workspace_reason') or 'TCP 或吸盘本体越界'}）"
            elif reason_code == "SUCTION_PATH_COLLISION":
                collision = rejection.get("suction_collision") or {}
                reason = f"吸取通道碰撞（{collision.get('reason') or '检测到障碍物'}）"
            elif reason_code == "SUCTION_CHECK_UNAVAILABLE":
                failures = rejection.get("check_failures") or []
                details = []
                for failure in failures:
                    stage = "接触位 IK" if failure.get("stage") == "contact_ik" else "准备位 IK"
                    details.append(f"{stage} roll {failure.get('roll_degrees', '?')}°：{failure.get('reason', '检查不可用')}")
                reason = "IK 可达性检查未完成（" + ("；".join(details) or
                        "、".join(rejection.get("check_errors") or ["检查服务不可用"])) + "）"
            elif reason_code == "NO_SUCTION_ANNOTATIONS":
                reason = "没有配置任何吸盘接触位"
            elif reason_code == "NO_ROLL_WITH_CONTACT_AND_PREPARE_IK":
                rolls = rejection.get("roll_rejections") or {}
                failures = []
                for key, stage in (("prepare_workspace_invalid_rolls", "准备位工作区"),
                                   ("contact_ik_unreachable_rolls", "接触位 IK 无解"),
                                   ("prepare_ik_unreachable_rolls", "准备位 IK 无解"),
                                   ("invalid_ik_joint_solution_rolls", "IK 关节解无效")):
                    angles = rolls.get(key) or []
                    if angles:
                        angle_list = "、".join(f"{angle}°" for angle in angles)
                        failures.append(f"{stage}：{angle_list}")
                reason = "八种 roll 均未通过（" + ("；".join(failures) or "接触位/准备位 IK 不可达") + "）"
            elif reason_code == "ANNOTATION_DEPRECATED":
                reason = "吸盘标注已弃用"
            elif reason_code == "INVALID_CONTACT_OR_PREPARE_POSE":
                reason = "接触位/准备位几何无效"
            else:
                reason = f"筛选未通过（{reason_code or '原因未知'}）"
            summaries.append(f"{label}{grasp}{reason}")

        if item.get("selection_status") == "no_candidate" and not item.get("suction_screening_rejections"):
            summaries.append(f"{label}吸取筛选未通过（后端未提供具体原因）")

    return "；".join(summaries) or "WAPR 未返回具体淘汰原因"


def select_highest_suction_candidate(candidates):
    """Prefer the highest BASE-frame contact point, then lower joint travel."""
    return min(candidates, key=lambda item: (
        -float(item["suction_contact_z_base_m"]),
        float(item.get("suction_joint_travel_score_deg", item.get("joint_travel_score_deg"))),
        str(item.get("instance_id") or item.get("grasp_id", "")),
    ), default=None)
