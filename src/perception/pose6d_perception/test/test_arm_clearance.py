import math

import numpy as np
import pytest

from pose6d_perception.arm_clearance import (ArmScene, arm_capsules, flange_frames, path_clearance,
                                             segment_distance, straight_line_deviation, validate_motion_plan_config)

# The RM65 DH of the controllers (rm_get_DH_data), the shape the config section carries.
DH = {"a_m": [0, 0, .256, 0, 0, 0], "alpha_deg": [0, 90, 0, 90, -90, 90], "d_m": [.2405, 0, 0, .21, 0, .144],
      "offset_deg": [0, 90, 90, 0, 0, 0]}


def config(**overrides):
    value = {"enabled": True, "transit_lift_m": .15, "approach_steps": 8, "approach_max_joint_step_deg": 20.0, "check_pedestal": False, "minimum_clearance_m": .02,
             "path_step_deg": 2.0, "layout_file": "ros/three_robots.yaml", "maximum_arm_state_age_sec": 1.0,
             "unknown_arm_column": {"radius_m": .10, "height_m": .5}, "dh": DH,
             "link_radii_m": {"base": .065, "upper": .055, "fore": .05, "wrist": .045},
             "gripper": {"tip_beyond_tcp_m": .03, "radius_m": .05,
                         "length_by_arm_m": {"l": .242, "m": .242, "r": .242}},
             "camera": {"flange_xyz_m": [.098, -.008, .028], "radius_m": .05}}
    value.update(overrides)
    return validate_motion_plan_config(value)


LAYOUT = {"robots": {"l": {"x": -1.0, "y": 0.0, "z": 0.0, "roll": 0.0, "pitch": 0.0, "yaw": 0.0},
                     "m": {"x": -0.951, "y": .195, "z": -.019, "roll": 0.0, "pitch": 0.0, "yaw": -3.108},
                     "r": {"x": -0.991, "y": .354, "z": 0.0, "roll": 0.0, "pitch": 0.0, "yaw": -.025}},
          "pedestal": {"frame": "world", "center_xy": [-.981, .195], "size_xy": [.36, .62], "top_z": -.019,
                       "bottom_z": -.206}}
R_PARKED = list(np.degrees([-0.1753, 0.3206, 1.3834, 0.0493, 1.2730, -0.1074]))   # SJD 2026-12-09
START = [12.171, 25.221, 73.055, -16.701, 80.307, 14.455]


def test_flange_frames_match_the_controller_forward_kinematics():
    # /l/forward_kinematics on SJD: prepare joints -> TCP (tcpgrip 0.212 m) at (-0.2980, 0.2397, -0.0189).
    flange = flange_frames([-38.6408, 44.4017, 69.9303, -0.2014, 63.7473, -129.5677], DH)[-1]
    tcp = flange[:3, 3] + .212 * flange[:3, 2]
    assert np.allclose(tcp, [-.2980, .2397, -.0189], atol=5e-4)


def test_segment_distance_handles_parallel_crossing_and_point_segments():
    assert segment_distance([0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]) == pytest.approx(1.0)
    assert segment_distance([0, 0, 0], [1, 0, 0], [.5, -1, 1], [.5, 1, 1]) == pytest.approx(1.0)
    assert segment_distance([0, 0, 0], [1, 0, 0], [2, 0, 0], [2, 0, 0]) == pytest.approx(1.0)
    assert segment_distance([0, 0, 0], [0, 0, 0], [0, 3, 4], [0, 3, 4]) == pytest.approx(5.0)


def test_arm_capsules_put_the_camera_off_the_flange_axis():
    caps = {cap[0]: cap for cap in arm_capsules(START, np.eye(4), config(), .242)}
    assert set(caps) == {"base", "upper", "fore", "wrist", "gripper", "camera"}
    flange = flange_frames(START, DH)[-1]
    camera = caps["camera"][1]
    assert np.allclose(camera, flange[:3, :3] @ [.098, -.008, .028] + flange[:3, 3])
    assert np.allclose(caps["gripper"][2], flange[:3, 3] + .242 * flange[:3, 2])


def scene(**states):
    arm_states = {"r": {"joint_degrees": R_PARKED, "age_sec": .1}, "m": None}
    arm_states.update(states)
    return ArmScene.from_layout(LAYOUT, "l", arm_states, config())


def test_the_2026_12_09_collision_path_is_rejected_against_the_parked_right_arm():
    # Live: l swung from START to the t980 prepare pose and its wrist camera hit r's parked gripper.
    result = path_clearance(scene(), [START, [-38.6408, 44.4017, 69.9303, -0.2014, 63.7473, -129.5677]], config())
    assert result["clearance_m"] < 0
    assert result["own_part"] == "camera" and result["obstacle"] == "r.gripper"


def test_the_successful_transit_path_is_clear():
    transit = [9.2653, 1.3904, 107.8726, -28.3043, 67.8732, 7.4099]
    prepare = [9.2653, 27.2297, 128.2001, -56.2807, 31.8753, 47.7788]
    grasp = [-4.5178, 57.0452, 121.2102, -111.6741, 25.9039, 94.7402]
    result = path_clearance(scene(), [START, transit, prepare, grasp], config())
    assert result["clearance_m"] > .02
    assert result["checked_poses"] > 20


def test_an_arm_without_a_fresh_state_becomes_an_unknown_column():
    near = scene(r={"joint_degrees": R_PARKED, "age_sec": 5.0})
    names = [obstacle[0] for obstacle in near.obstacles]
    assert "r.column" in names and "m.column" in names and not any(name.startswith("r.gripper") for name in names)


def test_the_layout_pedestal_is_checked_only_when_enabled():
    # The layout's pedestal is an approximation from another host: on SJD the grasp that worked live puts the
    # wrist camera inside it, so the check is opt-in.
    grasp = [-4.5178, 57.0452, 121.2102, -111.6741, 25.9039, 94.7402]
    assert scene().pedestal is None
    on = ArmScene.from_layout(LAYOUT, "l", {"r": {"joint_degrees": R_PARKED, "age_sec": .1}}, config(check_pedestal=True))
    result = path_clearance(on, [grasp, grasp], config(check_pedestal=True))
    assert result["obstacle"] == "pedestal" and result["own_part"] == "camera"


def test_straight_line_deviation_of_a_joint_path():
    prepare = [9.2653, 27.2297, 128.2001, -56.2807, 31.8753, 47.7788]
    grasp = [-4.5178, 57.0452, 121.2102, -111.6741, 25.9039, 94.7402]
    # Same IK branch (seeded chain on SJD), yet a MoveJ still bows ~26 mm off the 0.12 m approach line: the
    # approach is a MoveL, and the deviation is only reported.
    assert .02 < straight_line_deviation(prepare, grasp, .212, DH) < .03
    assert straight_line_deviation(prepare, prepare, .212, DH) == 0.0


def test_config_validation():
    with pytest.raises(ValueError, match="transit_lift_m"):
        config(transit_lift_m=-.1)
    with pytest.raises(ValueError, match="approach_steps"):
        config(approach_steps=1)
    with pytest.raises(ValueError, match="dh"):
        config(dh={**DH, "a_m": [0, 0]})
    assert config(enabled=False)["enabled"] is False
    assert math.isclose(config()["minimum_clearance_m"], .02)


def test_a_fence_box_rejects_a_path_through_it_and_names_it():
    grasp = [-4.5178, 57.0452, 121.2102, -111.6741, 25.9039, 94.7402]
    tip = arm_capsules(grasp, np.eye(4), config(), .242)[4][2]          # gripper fingertip in l's base = world + (1, 0, 0)
    world = tip + np.array([-1.0, 0.0, 0.0])
    fence = {"name": "rail", "min_m": (world + [-.02, -.02, -.02]).tolist(), "max_m": (world + [.02, .02, .02]).tolist()}
    cfg = config(fences=[fence])
    near = ArmScene.from_layout(LAYOUT, "l", {"r": {"joint_degrees": R_PARKED, "age_sec": .1}}, cfg)
    result = path_clearance(near, [grasp, grasp], cfg)
    assert result["obstacle"] == "fence.rail" and result["clearance_m"] < 0


def test_fence_validation():
    with pytest.raises(ValueError, match="min < max"):
        config(fences=[{"name": "rail", "min_m": [0, 0, 0], "max_m": [0, 1, 1]}])
    with pytest.raises(ValueError, match="twice"):
        box = {"name": "rail", "min_m": [0, 0, 0], "max_m": [1, 1, 1]}
        config(fences=[box, box])
    assert config()["fences"] == []


def test_ignored_arms_are_left_out_of_the_scene():
    cfg = config(ignore_arms=["m"])
    scene = ArmScene.from_layout(LAYOUT, "l", {"r": {"joint_degrees": R_PARKED, "age_sec": .1}}, cfg)
    names = {name.split(".")[0] for name, *_ in scene.obstacles}
    assert names == {"r"}
    assert {name.split(".")[0] for name, *_ in ArmScene.from_layout(LAYOUT, "l", {}, config()).obstacles} == {"m", "r"}
    with pytest.raises(ValueError, match="ignore_arms"):
        config(ignore_arms="m")


def test_a_fixed_column_at_an_ignored_arm_rejects_the_2026_12_14_transit():
    # SJD run 23: r swung J1 26 -> 83 deg toward the middle column at m's base while m was ignored; the forearm
    # hit it near J1 66 deg. The capture pose and a transit that ran clear the same day stay accepted.
    capture = [25.99, 28.98, 105.06, 5.48, 38.98, -13.19]
    hit = [capture, [83.2, 2.6, 109.6, -34.2, 61.4, -138.7], [83.2, 30.1, 128.2, -72.1, 31.3, -87.4]]
    ran = [capture, [33.3, 1.4, 106.3, 15.6, 48.5, 104.6], [33.3, 26.0, 127.4, 82.0, 11.8, 33.3]]
    l_parked = {"l": {"joint_degrees": list(np.degrees([.5477, .4965, 1.0785, .0363, 1.5854, -.0538])), "age_sec": .1}}
    ignored = config(ignore_arms=["m"])
    assert path_clearance(ArmScene.from_layout(LAYOUT, "r", l_parked, ignored), hit, ignored)["clearance_m"] > .02
    cfg = config(ignore_arms=["m"], columns=[{"name": "middle", "arm": "m", "radius_m": .06, "height_m": .9}])
    scene = ArmScene.from_layout(LAYOUT, "r", l_parked, cfg)
    result = path_clearance(scene, hit, cfg)
    assert result["obstacle"] == "column.middle" and result["own_part"] in ("upper", "fore") and result["clearance_m"] < 0
    assert path_clearance(scene, ran, cfg)["clearance_m"] > .02
    assert scene.pose_clearance(capture, cfg)[0] > .02


def test_column_validation():
    good = {"name": "middle", "arm": "m", "radius_m": .06, "height_m": .9}
    assert config(columns=[good])["columns"] == [good] and config()["columns"] == []
    for bad, match in (({**good, "radius_m": 0}, "radius_m"), ({**good, "arm": ""}, "arm"),
                       ({**good, "name": ""}, "name")):
        with pytest.raises(ValueError, match=match):
            config(columns=[bad])
    with pytest.raises(ValueError, match="twice"):
        config(columns=[good, good])
    with pytest.raises(ValueError, match="not in the layout"):
        ArmScene.from_layout(LAYOUT, "r", {}, config(columns=[{**good, "arm": "x"}]))


def _loop_path_clearance(scene, waypoints, cfg):
    """The pre-2026-12-16 path_clearance: one pose_clearance call per interpolated pose."""
    from pose6d_perception.arm_clearance import interpolate
    best = (math.inf, None, None, None)
    for pose in interpolate(waypoints, cfg["path_step_deg"]):
        gap, part, obstacle = scene.pose_clearance(pose, cfg)
        if gap < best[0]:
            best = (gap, part, obstacle, pose.tolist())
    return best


def test_vectorized_clearance_matches_the_per_pose_loop_on_random_poses():
    # Every obstacle kind at once: live arm capsules, an unknown-arm column, a fixed column, a fence and the
    # pedestal. Per pose: same smallest gap (to float noise), same own part, same obstacle.
    rng = np.random.default_rng(20261216)
    fence = {"name": "rail", "min_m": [-1.3, .05, .1], "max_m": [-.7, .12, .4]}
    cfg = config(check_pedestal=True, fences=[fence],
                 columns=[{"name": "middle", "arm": "m", "radius_m": .06, "height_m": .9}])
    for arm, states in (("r", {"l": {"joint_degrees": list(np.degrees([.5477, .4965, 1.0785, .0363, 1.5854, -.0538])),
                                     "age_sec": .1}}),
                        ("l", {"r": {"joint_degrees": R_PARKED, "age_sec": .1}})):
        scene = ArmScene.from_layout(LAYOUT, arm, states, cfg)
        poses = rng.uniform([-170, -60, 0, -170, -120, -180], [170, 120, 150, 170, 120, 180], size=(400, 6))
        gaps, parts, obstacles = scene.pose_clearances(poses, cfg)
        for index, pose in enumerate(poses):
            gap, part, obstacle = scene.pose_clearance(pose, cfg)
            assert gaps[index] == pytest.approx(gap, abs=1e-12)
            assert (parts[index], obstacles[index]) == (part, obstacle)
        for start, end in zip(poses[:-1:20], poses[1::20]):
            expected = _loop_path_clearance(scene, [start, end], cfg)
            result = path_clearance(scene, [start, end], cfg)
            assert result["clearance_m"] == pytest.approx(expected[0], abs=1e-12)
            assert (result["own_part"], result["obstacle"]) == expected[1:3]
            assert result["joint_degrees"] == pytest.approx(expected[3], abs=1e-9)


def test_vectorized_segment_distance_matches_every_branch():
    from pose6d_perception.arm_clearance import batch_segment_distance
    rng = np.random.default_rng(7)
    cases = [([0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]), ([0, 0, 0], [1, 0, 0], [.5, -1, 1], [.5, 1, 1]),
             ([0, 0, 0], [1, 0, 0], [2, 0, 0], [2, 0, 0]), ([0, 0, 0], [0, 0, 0], [0, 3, 4], [0, 3, 4]),
             ([1, 1, 1], [1, 1, 1], [0, 0, 0], [2, 0, 0]), ([0, 0, 0], [1, 0, 0], [3, 1, 0], [5, 1, 0]),
             ([0, 0, 0], [1, 0, 0], [-3, 1, 0], [-1, 1, 0])]
    cases += [tuple(rng.normal(size=(4, 3))) for _ in range(300)]
    p0, p1, q0, q1 = (np.array([case[i] for case in cases], dtype=np.float64) for i in range(4))
    batch = batch_segment_distance(p0, p1, q0, q1)
    for index, case in enumerate(cases):
        assert batch[index] == pytest.approx(segment_distance(*case), abs=1e-12)
