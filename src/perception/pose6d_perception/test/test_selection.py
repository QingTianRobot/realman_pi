"""Tests for arm_collision_text and batch_rejection_summary in selection.py."""
from pose6d_perception.selection import arm_collision_text, batch_rejection_summary


def test_arm_collision_text_arm_part():
    text = arm_collision_text("wrist", "l.gripper", 0.015)
    assert "腕部" in text and "l 臂" in text and "15 mm" in text


def test_arm_collision_text_fence():
    text = arm_collision_text("camera", "fence.rail")
    assert "电子围栏" in text and "腕部相机" in text


def test_arm_collision_text_pedestal():
    text = arm_collision_text("finger", "pedestal")
    assert "底座台面" in text


def test_batch_rejection_arm_path_collision_without_return_path():
    result = batch_rejection_summary([{
        "grasp_screening_rejections": [{
            "grasp_id": "g1", "reason": "ARM_PATH_COLLISION",
            "own_part": "camera", "obstacle": "r.gripper",
            "arm_clearance_m": -0.023, "return_path": False,
        }]
    }])
    assert "回程" not in result
    assert "腕部相机" in result


def test_batch_rejection_arm_path_collision_with_return_path():
    result = batch_rejection_summary([{
        "grasp_screening_rejections": [{
            "grasp_id": "g1", "reason": "ARM_PATH_COLLISION",
            "own_part": "camera", "obstacle": "r.gripper",
            "arm_clearance_m": -0.023, "return_path": True,
        }]
    }])
    assert "回程到放料位" in result
    assert "腕部相机" in result


def test_an_object_outside_the_workspace_is_explained():
    text = batch_rejection_summary([{"instance_id": "o:3", "selection_status": "unavailable",
                                     "selection_reason": "OBJECT_OUTSIDE_WORKSPACE",
                                     "grasp_block_reason": "物体原点在工作区外（x=-0.250, y=0.160, z=-0.230）"}])
    assert text == "实例 #3：跳过：物体原点在工作区外（x=-0.250, y=0.160, z=-0.230）"
