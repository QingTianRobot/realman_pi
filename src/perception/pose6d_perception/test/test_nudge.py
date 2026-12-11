import math

import numpy as np
import pytest

from pose6d_perception.nudge import (belt_height, nudge_poses, nudge_targets, plan_nudge, push_directions,
                                     validate_nudge_config)

CFG = validate_nudge_config({"enabled": True, "behind_m": 0.03, "push_m": 0.06, "above_m": 0.15,
                             "tip_clearance_m": 0.015, "cluster_radius_m": 0.04, "margin_m": 0.02,
                             "directions": 8, "min_turn_deg": 45.0, "probe_m": 0.10, "max_plans": 12})
WORKSPACE = [[-0.5, -0.33, -0.21], [0.17, 0.21, 0.36]]

# A flat belt at z=-0.12 represented as plane info for _fit_belt_plane monkeypatching.
_FLAT_BELT_AT_NEG012 = {"point_b": np.array([0.0, 0.0, -0.12]), "normal_b": np.array([0.0, 0.0, 1.0])}
GRIPPER = {"max_opening_m": 0.09, "finger_depth_m": 0.04, "finger_thickness_m": 0.012, "clearance_m": 0.005,
           "closing_axis": "y"}


def _settings(nudge=None, workspace=None, self_view=0.25):
    return type("S", (), {"nudge": CFG if nudge is None else nudge, "profile": {"workspace_m": workspace or WORKSPACE},
                          "tip_below_tcp_m": 0.03, "gripper": GRIPPER,
                          "raw": {"grasp_collision": {"self_view_max_depth_m": self_view}}})()


@pytest.fixture(autouse=True)
def _plane_supports_every_target(monkeypatch):
    """Monkeypatched planes carry no camera-frame plane: treat them as under every target."""
    import pose6d_perception.nudge as nudge

    original = nudge._supports_target
    monkeypatch.setattr(nudge, "_supports_target",
                        lambda plane, obs, iid: True if "plane_c" not in plane else original(plane, obs, iid))


def test_missing_section_disables_nudging():
    assert validate_nudge_config(None) == {"enabled": False}


@pytest.mark.parametrize("key,value", [("push_m", 0), ("directions", 2), ("tip_clearance_m", -0.01)])
def test_invalid_nudge_config_is_rejected(key, value):
    with pytest.raises(ValueError, match=key):
        validate_nudge_config({**CFG, key: value})


def test_failed_object_comes_first_then_covered_then_densest():
    points = {"a": np.array([0.0, 0.0, 0.0]), "b": np.array([0.03, 0.0, 0.0]),
              "c": np.array([0.2, 0.1, 0.0]), "d": np.array([-0.2, -0.1, 0.0])}
    rows = [{"instance_id": "c", "grasp_screening_rejections": [{"reason": "OBJECT_COVERED"}]},
            {"instance_id": "d", "selection_reason": "AVOIDED"}]
    order = nudge_targets(points, rows, [[-0.2, -0.1, 0.0]], 0.025, 0.04)
    assert order[0] == ("d", "failed_object")
    assert order[1] == ("c", "covered_object")
    assert order[2][1] == "densest_cluster" and order[2][0] in ("a", "b")


def test_push_goes_to_the_empty_side_and_not_back_the_previous_way():
    points = {"t": np.array([0.0, 0.0, 0.0]), "n": np.array([0.06, 0.0, 0.0])}
    best = push_directions(np.zeros(2), points, WORKSPACE, None, CFG)[0]
    assert best[0] < -0.5                       # away from the neighbour at +x
    turned = push_directions(np.zeros(2), points, WORKSPACE, np.array([-1.0, 0.0, 0.0]), CFG)
    assert all(np.dot(d, [-1.0, 0.0]) < np.cos(np.radians(45.0)) + 1e-9 for d in turned)


def test_directions_that_leave_the_workspace_are_dropped():
    # x=0.14: only 10 mm from hi_x=0.15, so +x-ward directions are dropped.
    edge = np.array([0.14, 0.0])
    kept = push_directions(edge, {"t": np.array([0.14, 0.0, 0.0])}, WORKSPACE, None, CFG)
    assert kept and len(kept) < CFG["directions"]    # strictly fewer than 8
    assert not any(d[0] > 0.5 for d in kept)        # no direction with strong +x component
    for d in kept:
        assert edge[0] + (CFG["push_m"] - CFG["behind_m"]) * d[0] <= WORKSPACE[1][0] - CFG["margin_m"] + 1e-9
    assert push_directions(np.array([0.16, 0.0]), {}, WORKSPACE, None, CFG) == []   # target past the margin


def test_poses_close_axis_faces_the_push_and_heights_follow_the_belt():
    above, down, end, up = nudge_poses(np.array([0.1, 0.0, -0.1]), np.array([0.0, 1.0]), -0.12, 0.03, CFG)
    for pose in (above, down, end, up):
        assert np.allclose(pose[:3, 2], [0, 0, -1])      # TCP z straight down
        assert np.allclose(pose[:3, 1], [0, 1, 0])       # closing axis y along the push
    assert np.isclose(down[2, 3], -0.12 + 0.015 + 0.03)
    assert np.allclose(down[:2, 3], [0.1, -0.03]) and np.allclose(end[:2, 3], [0.1, 0.03])
    assert np.isclose(above[2, 3], down[2, 3] + 0.15) and np.isclose(up[2, 3], end[2, 3] + 0.15)


def test_steep_plane_normal_gives_belt_height_none(monkeypatch):
    """A belt plane more than 5° from vertical is rejected; patch nudge.fit_support_plane (the bound name)."""
    import pose6d_perception.nudge as nudge_module

    tilt = math.radians(6)                        # 6° > 5° max tilt → rejected
    # Normal pointing toward camera, tilted 30° from -z (camera looks along +z)
    steep = [math.sin(tilt), 0.0, -math.cos(tilt)]
    monkeypatch.setattr(nudge_module, "fit_support_plane",
                        lambda *a, **kw: {"normal": steep, "offset": -0.5, "inliers": 100, "fraction": 0.3})
    obs = {"depth_m": np.ones((10, 10)) * 0.5,
           "K": np.array([[100.0, 0.0, 5.0], [0.0, 100.0, 5.0], [0.0, 0.0, 1.0]]),
           "T_base_camera": np.eye(4), "instances": {}}
    assert belt_height(obs, [0.0, 0.0]) is None


def test_flat_plane_gives_finite_belt_height(monkeypatch):
    """A 4° tilted plane passes the vertical check and returns a finite z; counterpart to the steep test."""
    import pose6d_perception.nudge as nudge_module

    tilt = math.radians(4)                        # 4° < 5° max tilt → accepted
    flat = [math.sin(tilt), 0.0, -math.cos(tilt)]
    monkeypatch.setattr(nudge_module, "fit_support_plane",
                        lambda *a, **kw: {"normal": flat, "offset": -0.5, "inliers": 100, "fraction": 0.3})
    obs = {"depth_m": np.ones((10, 10)) * 0.5,
           "K": np.array([[100.0, 0.0, 5.0], [0.0, 100.0, 5.0], [0.0, 0.0, 1.0]]),
           "T_base_camera": np.eye(4), "instances": {}}
    z = belt_height(obs, [0.0, 0.0])
    assert z is not None and math.isfinite(z)


class FakePlanner:
    def __init__(self, refuse=0):
        self.calls, self.refuse = [], refuse

    def plan_waypoints(self, poses):
        self.calls.append(poses)
        if len(self.calls) <= self.refuse:
            return None, "WAYPOINT_IK_UNREACHABLE", {}
        return {"transit_joint_degrees": [1] * 6, "waypoint_joint_degrees": [[2] * 6, [3] * 6, [4] * 6, [5] * 6],
                "arm_clearance_m": 0.05, "transit_position_m": [0, 0, 0], "transit_quaternion_wxyz": [1, 0, 0, 0]}, None, {}


def test_plan_nudge_tries_the_next_direction_after_a_refused_plan(monkeypatch):
    import pose6d_perception.nudge as nudge

    monkeypatch.setattr(nudge, "instance_points_base", lambda obs: {"a": np.array([0.0, 0.0, -0.1]),
                                                                     "b": np.array([0.03, 0.0, -0.1])})
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    settings = _settings()
    planner = FakePlanner(refuse=1)
    out = plan_nudge({}, [], settings, planner, [], 0.025, None)
    assert out["reason"] == "densest_cluster" and len(planner.calls) == 2
    assert out["above_joint_degrees"] == [2] * 6 and out["transit_joint_degrees"] == [1] * 6
    assert np.isclose(np.linalg.norm(out["direction"][:2]), 1.0) and out["direction"][2] == 0.0


def test_plan_nudge_gives_up_after_max_plans(monkeypatch):
    import pose6d_perception.nudge as nudge

    monkeypatch.setattr(nudge, "instance_points_base", lambda obs: {"a": np.array([0.0, 0.0, -0.1])})
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    settings = _settings({**CFG, "max_plans": 5})
    planner = FakePlanner(refuse=999)
    assert plan_nudge({}, [], settings, planner, [], 0.025, None) is None
    assert len(planner.calls) == 5              # 8 directions possible, capped at max_plans


def test_disabled_or_no_belt_plane_plans_nothing(monkeypatch):
    import pose6d_perception.nudge as nudge

    monkeypatch.setattr(nudge, "instance_points_base", lambda obs: {"a": np.array([0.0, 0.0, -0.1])})
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: None)
    settings = _settings()
    assert plan_nudge({}, [], settings, FakePlanner(), [], 0.025, None) is None
    settings.nudge = {"enabled": False}
    assert plan_nudge({}, [], settings, FakePlanner(), [], 0.025, None) is None


def test_plan_nudge_belt_z_outside_workspace_gives_none(monkeypatch):
    """Belt 10 mm below workspace zmin: rejected by the belt-range check alone, zero planner calls. The push poses
    themselves would fit (down = -0.22 + 0.015 + 0.03 = -0.175 >= zmin + margin = -0.19), so without the
    belt-range check a plan would be returned."""
    import pose6d_perception.nudge as nudge

    LOW_BELT_Z = -0.22
    low_plane = {"point_b": np.array([0.0, 0.0, LOW_BELT_Z]), "normal_b": np.array([0.0, 0.0, 1.0])}
    monkeypatch.setattr(nudge, "instance_points_base", lambda obs: {"a": np.array([0.0, 0.0, LOW_BELT_Z + 0.02])})
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: low_plane)
    planner = FakePlanner()
    assert plan_nudge({}, [], _settings(), planner, [], 0.025, None) is None and len(planner.calls) == 0
    poses = nudge.nudge_poses(np.array([0.0, 0.0]), np.array([1.0, 0.0]), LOW_BELT_Z, 0.03, CFG)
    assert nudge._poses_in_workspace(poses, WORKSPACE, CFG["margin_m"])   # only the belt-range check rejects


def test_plan_nudge_skips_direction_when_poses_leave_z_box(monkeypatch):
    """Belt z near workspace zmax: above/up exceed the z margin → all directions skipped, zero planner calls."""
    import pose6d_perception.nudge as nudge

    # down_z = belt_z + tip_clearance_m + tip_below_tcp_m = belt_z + 0.045
    # For down_z to exceed hi_z_margin=0.34: belt_z > 0.295; use 0.31 (within workspace z [-0.21,0.36])
    HIGH_BELT_Z = 0.31
    high_plane = {"point_b": np.array([0.0, 0.0, HIGH_BELT_Z]), "normal_b": np.array([0.0, 0.0, 1.0])}
    monkeypatch.setattr(nudge, "instance_points_base",
                        lambda obs: {"a": np.array([0.0, 0.0, HIGH_BELT_Z - 0.05])})
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: high_plane)
    settings = _settings()
    planner = FakePlanner()
    result = plan_nudge({}, [], settings, planner, [], 0.025, None)
    assert result is None and len(planner.calls) == 0


def test_out_of_box_directions_do_not_consume_max_plans(monkeypatch):
    """Target at x=0.14: 6 of 8 directions exit workspace in xy (pre-filtered by push_directions).
    Those 6 rejections must NOT count against max_plans; only the 2 in-box directions consume tries."""
    import pose6d_perception.nudge as nudge

    # At x=0.14 with behind_m=0.03/push_m=0.06, only d=[0,±1] fit inside workspace (hi_x=0.15 with margin).
    n_in_box = 2
    monkeypatch.setattr(nudge, "instance_points_base",
                        lambda obs: {"a": np.array([0.14, 0.0, -0.1])})
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    settings = _settings({**CFG, "max_plans": n_in_box})
    planner = FakePlanner(refuse=999)
    result = plan_nudge({}, [], settings, planner, [], 0.025, None)
    assert result is None and len(planner.calls) == n_in_box


def test_belt_fit_leaves_out_the_robots_own_jaws(monkeypatch):
    """plan_nudge fits the belt with the pipeline's self_view_max_depth_m, so the wrist camera's view of the
    jaws and bracket never enters RANSAC."""
    import pose6d_perception.nudge as nudge

    seen = []
    monkeypatch.setattr(nudge, "fit_support_plane", lambda depth, K, exclude, minimum_depth_m: seen.append(
        minimum_depth_m))
    obs = {"depth_m": np.ones((10, 10)) * 0.5, "K": np.array([[100.0, 0, 5.0], [0, 100.0, 5.0], [0, 0, 1.0]]),
           "T_base_camera": np.eye(4), "instances": {}}
    assert plan_nudge(obs, [], _settings(self_view=0.25), FakePlanner(), [], 0.025, None) is None
    assert seen == [0.25]


def test_a_plane_that_does_not_carry_the_target_skips_it(monkeypatch):
    """Like the pipeline's supports() guard: a fitted plane that is not under the target (a wall, the floor
    beside the belt) is not used for it; the next target is tried."""
    import pose6d_perception.nudge as nudge

    monkeypatch.setattr(nudge, "instance_points_base", lambda obs: {"a": np.array([0.0, 0.0, -0.1]),
                                                                     "b": np.array([-0.1, 0.1, -0.1])})
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    monkeypatch.setattr(nudge, "_supports_target", lambda plane, obs, iid: iid == "b")
    planner = FakePlanner()
    out = plan_nudge({}, [], _settings(), planner, [], 0.025, None)
    assert out["instance_id"] == "b"
    monkeypatch.setattr(nudge, "_supports_target", lambda plane, obs, iid: False)
    assert plan_nudge({}, [], _settings(), FakePlanner(), [], 0.025, None) is None


def test_supports_target_uses_the_target_mask(monkeypatch):
    import pose6d_perception.nudge as nudge

    calls = []
    monkeypatch.setattr(nudge, "supports", lambda plane, depth, K, mask: calls.append((plane, mask.sum())) or True)
    mask = np.zeros((10, 10), bool)
    mask[2:4, 2:4] = True
    obs = {"depth_m": np.ones((10, 10)), "K": np.eye(3), "instances": {"a": {"mask": mask}}}
    assert nudge._supports_target({"plane_c": {"normal": [0, 0, -1], "offset": 1.0}}, obs, "a")
    assert calls == [({"normal": [0, 0, -1], "offset": 1.0}, 4)]


def test_fingertip_height_follows_the_highest_belt_under_the_push(monkeypatch):
    """On a belt rising toward +y the push start and end see different belt heights: the fingertips are kept
    tip_clearance_m above the highest belt point under the closed jaws anywhere along the push."""
    import pose6d_perception.nudge as nudge

    slope = math.tan(math.radians(3))
    normal = np.array([0.0, -slope, 1.0]) / math.hypot(slope, 1.0)
    rising = {"point_b": np.array([0.0, 0.0, -0.12]), "normal_b": normal}
    monkeypatch.setattr(nudge, "instance_points_base", lambda obs: {"a": np.array([0.0, 0.0, -0.1])})
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: rising)
    out = plan_nudge({}, [], _settings(), FakePlanner(), [], 0.025, None)
    down, end = np.array(out["down_position_m"]), np.array(out["end_position_m"])
    d = np.array(out["direction"][:2])
    half_along, half_across = nudge.closed_jaw_half_extents(GRIPPER)
    perp = np.array([-d[1], d[0]])
    corners = [c + sa * half_along * d + sc * half_across * perp
               for c in (down[:2], end[:2]) for sa in (-1, 1) for sc in (-1, 1)]
    highest = max(-0.12 + slope * c[1] for c in corners)
    assert np.isclose(down[2], highest + CFG["tip_clearance_m"] + 0.03)
    assert down[2] > -0.12 + slope * 0.0 + CFG["tip_clearance_m"] + 0.03   # above the belt at the target
