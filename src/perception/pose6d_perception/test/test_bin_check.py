import numpy as np
import pytest

from pose6d_grasp_tables.gripper_model import GripperModel
from pose6d_perception.bin_check import check_bin, obb_overlap, validate_bin_config, wall_boxes
from pose6d_perception.gripper_sweep import swept_boxes

MODEL = GripperModel.from_config({"max_opening_m": .09, "finger_thickness_m": .012, "clearance_m": .005})
BIN = validate_bin_config({"pose_base": {"x": .5, "y": 0, "z": 0, "yaw_deg": 0},
                           "inner_size_m": [.30, .20, .15], "wall_thickness_m": .01}, "right_wrist")
DOWN = np.diag([1.0, -1.0, -1.0])              # G z = base -z: vertical approach, closing along base -y


def grasp_at(x, y, z):
    T = np.eye(4)
    T[:3, :3] = DOWN
    T[:3, 3] = [x, y, z]
    return T


def prepare_at(x, y, z):
    return grasp_at(x, y, z)


def test_validation_fills_margins_and_rejects_bad_sizes():
    assert BIN["margin_m"] == .01 and BIN["floor_margin_m"] == .003
    with pytest.raises(ValueError, match="right_wrist bin.inner_size_m"):
        validate_bin_config({**BIN, "inner_size_m": [.3, 0, .1]}, "right_wrist")
    with pytest.raises(ValueError, match="bin.pose_base.yaw_deg"):
        validate_bin_config({**BIN, "pose_base": {"x": 0, "y": 0, "z": 0}}, "right_wrist")
    with pytest.raises(ValueError, match="bin.wall_thickness_m"):
        validate_bin_config({**BIN, "wall_thickness_m": -1}, "right_wrist")


def test_wall_boxes_are_grown_by_their_margins():
    walls = {name: (T, half) for name, T, half in wall_boxes(BIN)}
    T, half = walls["floor"]
    assert np.isclose(T[2, 3] + half[2], .003)                       # floor top + floor margin
    T, half = walls["wall_x_pos"]
    assert np.isclose(T[0, 3] - half[0], .5 + .15 - .01)             # inner face - margin


def test_obb_overlap_uses_the_cross_axes():
    a = np.eye(4)
    b = np.eye(4)
    b[:3, 3] = [1.9, 0, 0]
    assert obb_overlap(a, np.ones(3), b, np.ones(3))
    b[:3, 3] = [2.1, 0, 0]
    assert not obb_overlap(a, np.ones(3), b, np.ones(3))
    c, s = np.cos(np.pi / 4), np.sin(np.pi / 4)
    b[:3, :3] = [[c, -s, 0], [s, c, 0], [0, 0, 1]]
    b[:3, 3] = [2.3, 0, 0]                                           # rotated corner reaches 2.3 - 1.414 < 1
    assert obb_overlap(a, np.ones(3), b, np.ones(3))


def test_fingertips_hit_the_floor_unless_offset():
    boxes0 = swept_boxes(MODEL, .03, 0.0, .12)
    verdict = check_bin(grasp_at(.5, 0, .02), boxes0, prepare_at(.5, 0, .2), BIN)
    assert verdict == {"status": "collision", "wall": "floor", "part": "finger"}
    boxes2 = swept_boxes(MODEL, .03, .02, .12)
    assert check_bin(grasp_at(.5, 0, .02), boxes2, prepare_at(.5, 0, .2), BIN)["status"] == "clear"


def test_a_grasp_beside_a_wall_collides_with_that_wall():
    boxes = swept_boxes(MODEL, .03, .02, .12)
    verdict = check_bin(grasp_at(.63, 0, .05), boxes, prepare_at(.63, 0, .2), BIN)
    assert verdict["status"] == "collision" and verdict["wall"] == "wall_x_pos"


def test_prepare_pose_must_be_inside_the_opening_and_above_the_rim():
    boxes = swept_boxes(MODEL, .03, .02, .12)
    assert check_bin(grasp_at(.5, 0, .05), boxes, prepare_at(.5, 0, .10), BIN)["wall"] == "prepare_outside_bin"
    assert check_bin(grasp_at(.5, 0, .05), boxes, prepare_at(.5, .095, .2), BIN)["wall"] == "prepare_outside_bin"
