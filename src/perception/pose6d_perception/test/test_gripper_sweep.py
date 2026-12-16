import time

import numpy as np

from pose6d_grasp_tables.gripper_model import GripperModel
from pose6d_perception.gripper_sweep import check_sweep, swept_boxes
from pose6d_perception.scene_fixtures import K, object_box, pose, render

MODEL = GripperModel.from_config({"max_opening_m": .09, "finger_thickness_m": .012, "clearance_m": .005})
TARGET = (.02, .02, .03)            # face toward the camera at z = 0.5, closes either way at 20 mm


def scene(*extra, floor=.6):
    depth, labels = render([object_box(pose((0, 0, .5)), TARGET), *extra], floor_m=floor)
    return depth, labels == 0


def grasp(z=.51, yaw=0.0):
    """Approach straight away from the camera (camera +z), G z mm below the target's top face."""
    return pose((0, 0, z), yaw)


def boxes(offset=0.0, back=.05):
    return swept_boxes(MODEL, .03, offset, back)


def test_swept_boxes_stretch_back_and_place_the_wrist_in_the_tcp_frame():
    parts = swept_boxes(MODEL, .03, .01, .05, [{"name": "w", "center_m": [0, 0, -.28], "size_m": [.1, .1, .08]}])
    assert [part for part, _, _ in parts] == ["finger", "finger", "palm", "wrist"]
    _, lo, hi = parts[0]
    assert np.allclose(lo, [-.0115, .015, -.123 - .01 - .05]) and np.allclose(hi, [.0115, .027, .02])
    _, lo, hi = parts[3]
    assert np.allclose(lo, [-.05, -.05, -.38]) and np.allclose(hi, [.05, .05, -.25])


def test_target_alone_is_clear():
    depth, own = scene()
    result = check_sweep(depth, K, grasp(), boxes(), own)
    assert result["status"] == "clear" and result["observed_fraction"] > .8


def test_own_points_inside_the_sweep_are_ignored():
    depth, own = scene(floor=.8)
    deep = grasp(.625)                  # palm face 2 mm below the target's top face
    assert check_sweep(depth, K, deep, boxes(), None)["status"] == "collision"
    assert check_sweep(depth, K, deep, boxes(), own)["status"] == "clear"


def test_neighbour_in_a_finger_path_collides_and_the_rotated_grasp_slips_past():
    neighbour = object_box(pose((0, .03, .49)), (.06, .02, .04))       # 10 mm gap on +y, 10 mm higher
    depth, own = scene(neighbour)
    result = check_sweep(depth, K, grasp(), boxes(), own)
    assert result["status"] == "collision" and result["part"] == "finger" and result["pixels"] >= 3
    assert check_sweep(depth, K, grasp(yaw=90), boxes(), own)["status"] == "clear"


def test_fingertips_reach_the_floor_unless_the_pad_is_offset():
    depth, own = scene(floor=.53)                                       # the target rests on the floor
    result = check_sweep(depth, K, grasp(), boxes(0.0), own)            # tips at 0.54
    assert result["status"] == "collision" and result["part"] == "finger"
    assert check_sweep(depth, K, grasp(), boxes(.02), own)["status"] == "clear"   # tips at 0.52


def test_the_robots_own_gripper_near_the_camera_is_not_an_obstacle():
    # A wrist camera always sees the robot's own jaws and bracket a few cm away, in front of the palm sweep.
    depth, own = scene(object_box(pose((.01, 0, .15)), (.006, .006, .006)))
    assert check_sweep(depth, K, grasp(), boxes(), own)["status"] == "collision"
    result = check_sweep(depth, K, grasp(), boxes(), own, {"self_view_max_depth_m": .25})
    assert result["status"] == "clear" and result["observed_fraction"] > .8


def test_a_real_obstacle_beyond_the_self_view_depth_still_collides():
    depth, own = scene(object_box(pose((.01, 0, .3)), (.012, .012, .012)))
    result = check_sweep(depth, K, grasp(), boxes(), own, {"self_view_max_depth_m": .25})
    assert result["status"] == "collision" and result["part"] == "palm"


def beside_the_fingertips(depth):
    """Keep depth only in a strip around the target and the fingertips (closing along image v)."""
    kept = np.zeros(depth.shape, bool)
    kept[40:161, 80:121] = True
    return np.where(kept, depth, 0)


def test_only_the_fingertip_end_needs_depth():
    depth, own = scene()
    depth = beside_the_fingertips(depth)                # holes where the palm and the approach look
    assert check_sweep(depth, K, grasp(), boxes(back=.1), own)["status"] == "unobserved"
    result = check_sweep(depth, K, grasp(), boxes(back=.1), own, {"observed_tip_length_m": .03})
    assert result["status"] == "clear" and result["observed_fraction"] >= .8


def test_fingertips_below_the_support_plane_are_a_support_collision():
    depth, own = scene(floor=.53)
    depth = beside_the_fingertips(depth)
    belt = {"normal": [0.0, 0.0, -1.0], "offset": .53}
    config = {"observed_tip_length_m": .03, "support_clearance_m": .003}
    result = check_sweep(depth, K, grasp(), boxes(0.0), own, config, support_plane=belt)   # tips at 0.54
    assert result["status"] == "collision" and result["part"] == "support"
    assert abs(result["support_clearance_m"] + .01) < 1e-6
    result = check_sweep(depth, K, grasp(), boxes(.02), own, config, support_plane=belt)   # tips at 0.52
    assert result["status"] == "clear" and abs(result["support_clearance_m"] - .01) < 1e-6
    tight = {**config, "support_clearance_m": .015}
    assert check_sweep(depth, K, grasp(), boxes(.02), own, tight, support_plane=belt)["part"] == "support"


def test_missing_depth_over_the_fingers_is_unobserved():
    depth, own = scene()
    depth[~own] = 0
    result = check_sweep(depth, K, grasp(), boxes(), own)
    assert result["status"] == "unobserved" and result["reason"] == "DEPTH_MISSING_OR_OCCLUDED"


def test_parts_behind_the_near_plane_are_ignored():
    depth, own = scene()
    wrist = [{"name": "w", "center_m": [0, 0, -.45], "size_m": [.2, .2, .1]}]   # wrist around the camera
    parts = swept_boxes(MODEL, .03, 0.0, .05, wrist)
    assert check_sweep(depth, K, grasp(), parts, own)["status"] == "clear"


def test_a_vga_check_stays_under_50_ms():
    K640 = np.array([[600., 0, 320], [0, 600., 240], [0, 0, 1]])
    depth = np.full((480, 640), .6, np.float32)
    parts = boxes(back=.11)
    check_sweep(depth, K640, grasp(), parts)                            # warm the ray cache
    timings = []
    for _ in range(10):
        start = time.perf_counter()
        check_sweep(depth, K640, grasp(), parts)
        timings.append(time.perf_counter() - start)
    # Best of 10 measures the check itself, not a busy build machine. Measured: ~9 ms on an
    # Apple M-series Mac, ~23 ms on the SJD robot host; 50 ms catches a real regression.
    assert min(timings) < .050


def test_slab_intervals_equal_the_reduction_form_bit_for_bit():
    from pose6d_perception.gripper_sweep import inverse_directions, slab_intervals

    rng = np.random.default_rng(7)
    directions = rng.normal(size=(200, 3))
    directions[:5, 0] = 0.0                                 # rays parallel to a slab
    directions[5:10, 1] = 1e-13
    origin, lo, hi = rng.normal(size=3), np.array([-.1, -.2, -.3]), np.array([.2, .1, .05])
    safe = np.where(np.abs(directions) < 1e-12, 1e-12, directions)
    t1, t2 = (lo - origin) * (1.0 / safe), (hi - origin) * (1.0 / safe)      # the former ray_box_intervals
    near, far = slab_intervals(origin, inverse_directions(directions), lo, hi)
    assert np.array_equal(near, np.minimum(t1, t2).max(axis=-1))
    assert np.array_equal(far, np.maximum(t1, t2).min(axis=-1))


def test_one_measurement_serves_every_verdict_limit():
    from pose6d_perception.gripper_sweep import measure_sweep, sweep_verdict

    neighbour = object_box(pose((0, .03, .49)), (.04, .02, .04))
    depth, own = scene(neighbour)
    measure = measure_sweep(depth, K, grasp(), boxes(), own)
    for limits in ({}, {"minimum_cluster_pixels": 10 ** 6}, {"minimum_observed_fraction": .99},
                   {"minimum_cluster_pixels": 10 ** 6, "minimum_observed_fraction": 0.0}):
        assert sweep_verdict(measure, limits) == check_sweep(depth, K, grasp(), boxes(), own, limits)
    assert sweep_verdict(measure)["status"] == "collision"
    assert sweep_verdict(measure, {"minimum_cluster_pixels": 10 ** 6})["status"] != "collision"
