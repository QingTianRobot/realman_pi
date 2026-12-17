"""Pick the gripper target from screened WAPR batch results (no cooldown, no agitation)."""

PART_TEXTS = {"finger": "手指", "palm": "掌部", "wrist": "腕部", "support": "指尖"}
ARM_PART_TEXTS = {"base": "底座", "upper": "大臂", "fore": "小臂", "wrist": "腕部", "gripper": "夹爪", "camera": "腕部相机",
                  "column": "立柱（无关节状态）"}
MOTION_TEXTS = {"APPROACH_IK_UNREACHABLE": "直线接近路径 IK 无解", "APPROACH_BRANCH_JUMP": "直线接近时 IK 换解（关节跳变）",
                "APPROACH_NOT_LINEAR": "准备位与抓取位姿态不同，无法直线接近", "TRANSIT_IK_UNREACHABLE": "过渡位 IK 无解",
                "APPROACH_WRIST_SINGULARITY": "直线接近经过腕部奇异点（J5 接近 0°）"}


def arm_collision_text(own_part, obstacle, clearance=None):
    """'腕部相机碰到 r 臂夹爪（-23 mm）' for an ARM_PATH_COLLISION."""
    arm, _, part = (obstacle or "").partition(".")
    if arm == "pedestal" or obstacle == "pedestal":
        target = "底座台面"
    elif arm == "fence":
        target = f"电子围栏 {part}"
    else:
        target = f"{arm} 臂{ARM_PART_TEXTS.get(part, part)}"
    gap = f"（间隙 {clearance * 1000:.0f} mm）" if type(clearance) in (int, float) else ""
    return f"路径上{ARM_PART_TEXTS.get(own_part, own_part or '?')}碰到{target}{gap}"


WALL_TEXTS = {"floor": "箱底", "wall_x_neg": "x− 箱壁", "wall_x_pos": "x+ 箱壁", "wall_y_neg": "y− 箱壁",
              "wall_y_pos": "y+ 箱壁", "prepare_outside_bin": "准备位不在箱口内"}


def batch_rejection_summary(results):
    """Explain why each WAPR instance or annotated grasp region was rejected."""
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

        if item.get("selection_status") == "unavailable" and not item.get("grasp_screening_rejections"):
            reason_code = item.get("selection_reason")
            if reason_code == "CONTROLLER_SOFT_LIMITS_UNAVAILABLE":
                reason = f"控制器软限位检查不可用（{item.get('grasp_block_reason') or '未能读取软限位'}）"
            elif reason_code == "GRASP_ANNOTATION_UNAVAILABLE":
                reason = "抓取标注不可用"
            elif reason_code == "GRASP_DISABLED_FOR_MODEL":
                reason = "模型配置已禁用抓取"
            elif reason_code == "GRASP_TABLE_UNAVAILABLE":
                reason = f"抓取表不可用（{item.get('grasp_block_reason') or '原因未知'}）"
            elif reason_code == "AVOIDED":
                reason = f"跳过：{item.get('grasp_block_reason') or '在避开位置附近'}"
            elif reason_code == "HELD_OBJECT":
                reason = f"跳过：{item.get('grasp_block_reason') or '夹爪正拿着的物体'}"
            elif reason_code == "OBJECT_OUTSIDE_WORKSPACE":
                reason = f"跳过：{item.get('grasp_block_reason') or '物体在工作区外'}"
            elif reason_code == "GRASP_TABLE_FAILED":
                reason = (f"抓取表不可用或筛选出错（{item.get('grasp_block_reason') or '原因未知'}），"
                          "已配置料箱，不回退到接触圆盘")
            else:
                reason = f"抓取检查不可用（{item.get('grasp_block_reason') or reason_code or '原因未知'}）"
            summaries.append(f"{label}{reason}")
            continue

        for rejection in item.get("grasp_screening_rejections", []):
            grasp_id = rejection.get("grasp_id")
            grasp = f"抓取位 {grasp_id} " if grasp_id and grasp_id != "*" else ""
            reason_code = rejection.get("reason")
            if reason_code == "DOWN_ANGLE_EXCEEDED":
                reason = (f"下压角 {number(rejection.get('down_angle_deg'))}° 超过上限 "
                          f"{number(rejection.get('maximum_down_angle_deg'))}°")
            elif reason_code == "PREPARE_WORKSPACE_INVALID":
                reason = f"准备位工作区未通过（{rejection.get('workspace_reason') or 'TCP 或夹爪本体越界'}）"
            elif reason_code == "GRASP_PATH_COLLISION":
                collision = rejection.get("grasp_collision") or {}
                part = PART_TEXTS.get(rejection.get("part"))
                if rejection.get("part") == "support":
                    clearance = collision.get("support_clearance_m")
                    depth = f"（指尖最低点离带面 {clearance * 1000:.0f} mm）" if type(clearance) in (int, float) else ""
                    reason = f"夹爪指尖会碰到带面{depth}"
                elif part:
                    reason = f"夹爪{part}路径有障碍（{collision.get('pixels', '?')} 像素）"
                else:
                    reason = f"夹爪接近通道碰撞（{collision.get('reason') or '检测到障碍物'}）"
            elif reason_code == "DEPTH_MISSING_OR_OCCLUDED":
                reason = "夹爪路径深度缺失或被遮挡"
            elif reason_code == "ARM_PATH_COLLISION":
                reason = arm_collision_text(rejection.get("own_part"), rejection.get("obstacle"),
                                            rejection.get("arm_clearance_m"))
                if rejection.get("return_path"):
                    reason += "（回程到放料位）"
            elif reason_code in MOTION_TEXTS:
                reason = MOTION_TEXTS[reason_code]
            elif reason_code == "BIN_COLLISION":
                wall = rejection.get("wall")
                reason = f"与料箱碰撞（{WALL_TEXTS.get(wall, wall or '未知')}）"
            elif reason_code == "OBJECT_COVERED":
                reason = f"物体被压住（{rejection.get('pixels', '?')} 像素）"
            elif reason_code == "POSE_OUTSIDE_IMAGE":
                reason = "位姿投影不在图像内"
            elif reason_code == "GRASP_CHECK_UNAVAILABLE":
                failures = rejection.get("check_failures") or []
                details = []
                for failure in failures:
                    stage = "抓取位 IK" if failure.get("stage") == "grasp_ik" else "准备位 IK"
                    details.append(f"{stage} roll {failure.get('roll_degrees', '?')}°：{failure.get('reason', '检查不可用')}")
                reason = "IK 可达性检查未完成（" + ("；".join(details) or
                        "、".join(rejection.get("check_errors") or ["检查服务不可用"])) + "）"
            elif reason_code == "NO_GRASP_ANNOTATIONS":
                reason = "没有配置任何抓取标注"
            elif reason_code == "MESH_VERTICES_UNAVAILABLE":
                reason = "缺少模型网格顶点，无法确定夹爪方向"
            elif reason_code == "JAW_AXIS_UNAVAILABLE":
                reason = "接触点附近网格顶点不足，无法确定夹爪闭合方向"
            elif reason_code == "OBJECT_WIDER_THAN_GRIPPER":
                reason = (f"物体宽度 {number((rejection.get('object_width_m') or 0) * 1000)} mm 加余量超过夹爪最大开口 "
                          f"{number((rejection.get('max_opening_m') or 0) * 1000)} mm")
            elif reason_code == "NO_ROLL_WITH_GRASP_AND_PREPARE_IK":
                rolls = rejection.get("roll_rejections") or {}
                failures = []
                for key, stage in (("prepare_workspace_invalid_rolls", "准备位工作区"),
                                   ("grasp_ik_unreachable_rolls", "抓取位 IK 无解"),
                                   ("prepare_ik_unreachable_rolls", "准备位 IK 无解"),
                                   ("invalid_ik_joint_solution_rolls", "IK 关节解无效")):
                    angles = rolls.get(key) or []
                    if angles:
                        angle_list = "、".join(f"{angle}°" for angle in angles)
                        failures.append(f"{stage}：{angle_list}")
                reason = "两种夹爪朝向均未通过（" + ("；".join(failures) or "抓取位/准备位 IK 不可达") + "）"
            elif reason_code == "GRASP_IK_UNREACHABLE":
                reason = "抓取位 IK 无解"
            elif reason_code == "PREPARE_IK_UNREACHABLE":
                reason = "准备位 IK 无解"
            elif reason_code == "TABLE_FILTERED":
                texts = {"WIDTH_EXCEEDS_GRIPPER": "宽度超限", "WIDTH_BELOW_MINIMUM": "宽度过窄", "DOWN_ANGLE_EXCEEDED": "下压角超限",
                         "PREPARE_WORKSPACE_INVALID": "准备位越界", "DEPTH_MISSING_OR_OCCLUDED": "深度缺失",
                         "GRASP_IK_UNREACHABLE": "抓取位 IK 无解", "PREPARE_IK_UNREACHABLE": "准备位 IK 无解",
                         "GRASP_CHECK_UNAVAILABLE": "检查不可用"}

                def text(key, texts=texts):
                    code, _, detail = key.partition(":")
                    if code == "GRASP_PATH_COLLISION":
                        if detail == "support":
                            return "夹爪指尖碰带面"
                        return f"夹爪{PART_TEXTS.get(detail, detail)}碰撞"
                    if code == "BIN_COLLISION":
                        return f"料箱碰撞（{WALL_TEXTS.get(detail, detail)}）"
                    if code == "ARM_PATH_COLLISION":
                        own, _, obstacle = detail.partition("~")
                        return arm_collision_text(own, obstacle)
                    if code in MOTION_TEXTS:
                        return MOTION_TEXTS[code]
                    return texts.get(key, key)

                counts = "，".join(f"{text(key)} {value}"
                                  for key, value in (rejection.get("rejected_by") or {}).items())
                reason = (f"抓取表 {rejection.get('grasps_total', 0)} 个抓取：{counts or '无粗筛淘汰'}；"
                          f"逐个检查 {rejection.get('checked', 0)} 个均未通过")
            elif reason_code == "ANNOTATION_DEPRECATED":
                reason = "抓取标注已弃用"
            elif reason_code == "INVALID_CONTACT_OR_PREPARE_POSE":
                reason = "抓取位/准备位几何无效"
            else:
                reason = f"筛选未通过（{reason_code or '原因未知'}）"
            summaries.append(f"{label}{grasp}{reason}")

        if item.get("selection_status") == "no_candidate" and not item.get("grasp_screening_rejections"):
            summaries.append(f"{label}抓取筛选未通过（后端未提供具体原因）")

    return "；".join(summaries) or "WAPR 未返回具体淘汰原因"


def select_highest_grasp_candidate(candidates):
    """Prefer the highest BASE-frame contact point, then lower joint travel."""
    return min(candidates, key=lambda item: (
        -float(item["contact_z_base_m"]),
        float(item["joint_travel_score_deg"]),
        str(item.get("instance_id") or item.get("grasp_id", "")),
    ), default=None)
