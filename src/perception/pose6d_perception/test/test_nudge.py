import math

import numpy as np
import pytest

from pose6d_perception.nudge import (belt_height, nudge_poses, nudge_targets, plan_nudge, push_directions,
                                     rank_directions, spread_candidates, start_distance, validate_nudge_config)
from pose6d_perception.scene_fixtures import BASE_CAMERA, K as SCENE_K, object_box, pose as scene_pose, render

CFG = validate_nudge_config({"enabled": True, "start_margin_m": 0.005, "max_reach_m": 0.045, "push_m": 0.06,
                             "above_m": 0.15,
                             "tip_clearance_m": 0.015, "cluster_radius_m": 0.04, "margin_m": 0.02,
                             "directions": 8, "min_turn_deg": 45.0, "spread_radius_m": 0.10,
                             "corridor_half_width_m": 0.025, "corridor_max_points": 30,
                             "occupied_height_m": 0.008, "contact_m": 0.04, "contact_min_points": 60,
                             "max_plans": 12})
WORKSPACE = [[-0.5, -0.33, -0.21], [0.17, 0.21, 0.36]]

# A flat belt at z=-0.12 represented as plane info for _fit_belt_plane monkeypatching.
_FLAT_BELT_AT_NEG012 = {"point_b": np.array([0.0, 0.0, -0.12]), "normal_b": np.array([0.0, 0.0, 1.0])}
GRIPPER = {"max_opening_m": 0.09, "finger_depth_m": 0.04, "finger_thickness_m": 0.012, "clearance_m": 0.005,
           "closing_axis": "y"}


def _settings(nudge=None, workspace=None, self_view=0.25):
    return type("S", (), {"nudge": CFG if nudge is None else nudge, "profile": {"workspace_m": workspace or WORKSPACE},
                          "tip_below_tcp_m": 0.03, "gripper": GRIPPER,
                          "raw": {"grasp_collision": {"self_view_max_depth_m": self_view}}})()


def _clouds(points):
    """Monkeypatched instance clouds: one point per instance (no extent)."""
    return {iid: np.asarray(p, dtype=np.float64)[None, :] for iid, p in points.items()}


def _square(centre, half):
    """A flat square cloud of side 2*half around centre (base frame)."""
    g = np.linspace(-half, half, 9)
    x, y = np.meshgrid(g, g)
    return np.stack([x.ravel() + centre[0], y.ravel() + centre[1], np.full(x.size, centre[2])], axis=1)


@pytest.fixture(autouse=True)
def _plane_supports_every_target(monkeypatch):
    """Monkeypatched planes carry no camera-frame plane: treat them as under every target. Observations without
    depth (monkeypatched instances) have no tall depth points."""
    import pose6d_perception.nudge as nudge

    original = nudge._supports_target
    monkeypatch.setattr(nudge, "_supports_target",
                        lambda plane, obs, iid: True if "plane_c" not in plane else original(plane, obs, iid))
    tall = nudge._tall_points_xy
    monkeypatch.setattr(nudge, "_tall_points_xy",
                        lambda obs, *a: tall(obs, *a) if "depth_m" in obs else np.empty((0, 2)))


def test_missing_section_disables_nudging():
    assert validate_nudge_config(None) == {"enabled": False}


@pytest.mark.parametrize("key,value", [("push_m", 0), ("directions", 2), ("tip_clearance_m", -0.01),
                                       ("start_margin_m", -0.001)])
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
    assert order[2][1] == "spread_pile" and order[2][0] in ("a", "b")


def test_push_goes_to_the_empty_side_and_not_back_the_previous_way():
    points = {"t": np.array([0.0, 0.0, 0.0]), "n": np.array([0.06, 0.0, 0.0])}
    best = push_directions(np.zeros(2), points, WORKSPACE, None, CFG, 0.03)[0]
    assert best[0] < -0.5                       # away from the neighbour at +x
    turned = push_directions(np.zeros(2), points, WORKSPACE, np.array([-1.0, 0.0, 0.0]), CFG, 0.03)
    assert all(np.dot(d, [-1.0, 0.0]) < np.cos(np.radians(45.0)) + 1e-9 for d in turned)


def test_push_prefers_inward_direction_over_workspace_edge_trap():
    # Near y_min = -0.33 (target at y = -0.24): pushing -y lands at -0.30 (only 3 cm from edge),
    # whereas pushing +y lands at -0.18 (well inside the workspace). Inward must rank first.
    target = np.array([-0.25, -0.24, -0.18])
    points = {"t": target}
    best = push_directions(target[:2], points, WORKSPACE, None, CFG, 0.03)[0]
    assert best[1] >= 0.0                       # never shoves toward the y_min=-0.33 edge first


def test_directions_that_leave_the_workspace_are_dropped():
    # x=0.14: only 10 mm from hi_x=0.15, so +x-ward directions are dropped.
    edge = np.array([0.14, 0.0])
    kept = push_directions(edge, {"t": np.array([0.14, 0.0, 0.0])}, WORKSPACE, None, CFG, 0.03)
    assert kept and len(kept) < CFG["directions"]    # strictly fewer than 8
    assert not any(d[0] > 0.5 for d in kept)        # no direction with strong +x component
    for d in kept:
        assert edge[0] + (CFG["start_margin_m"] + CFG["push_m"] - 0.03) * d[0] <= WORKSPACE[1][0] - CFG["margin_m"] + 1e-9
    assert push_directions(np.array([0.16, 0.0]), {}, WORKSPACE, None, CFG, 0.03) == []   # target past the margin


def test_poses_close_axis_faces_the_push_and_heights_follow_the_belt():
    above, down, end, up = nudge_poses(np.array([0.1, 0.0, -0.1]), np.array([0.0, 1.0]), -0.12, 0.03, CFG, 0.03)
    for pose in (above, down, end, up):
        assert np.allclose(pose[:3, 2], [0, 0, -1])      # TCP z straight down
        assert np.allclose(pose[:3, 1], [0, 1, 0])       # closing axis y along the push
    assert np.isclose(down[2, 3], -0.12 + 0.015 + 0.03)
    assert np.allclose(down[:2, 3], [0.1, -0.03]) and np.allclose(end[:2, 3], [0.1, 0.035])   # margin + push_m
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
        self.calls, self.refuse, self.lifts = [], refuse, []

    def plan_waypoints(self, poses, *, transit_lift_m=None):
        self.calls.append(poses)
        self.lifts.append(transit_lift_m)
        if len(self.calls) <= self.refuse:
            return None, "WAYPOINT_IK_UNREACHABLE", {}
        return {"transit_joint_degrees": [1] * 6, "waypoint_joint_degrees": [[2] * 6, [3] * 6, [4] * 6, [5] * 6],
                "arm_clearance_m": 0.05, "transit_position_m": [0, 0, 0], "transit_quaternion_wxyz": [1, 0, 0, 0]}, None, {}


def test_plan_nudge_tries_the_next_direction_after_a_refused_plan(monkeypatch):
    import pose6d_perception.nudge as nudge

    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: _clouds({"a": np.array([0.0, 0.0, -0.1]),
                                                                     "b": np.array([0.03, 0.0, -0.1])}))
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    settings = _settings()
    planner = FakePlanner(refuse=1)
    out = plan_nudge({}, [], settings, planner, [], 0.025, None)
    assert out["reason"] == "spread_pile" and len(planner.calls) == 2
    assert out["above_joint_degrees"] == [2] * 6 and out["transit_joint_degrees"] == [1] * 6
    assert np.isclose(np.linalg.norm(out["direction"][:2]), 1.0) and out["direction"][2] == 0.0


def test_plan_nudge_gives_up_after_max_plans(monkeypatch):
    import pose6d_perception.nudge as nudge

    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: _clouds({"a": np.array([0.0, 0.0, -0.1])}))
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    settings = _settings({**CFG, "max_plans": 5})
    planner = FakePlanner(refuse=999)
    assert plan_nudge({}, [], settings, planner, [], 0.025, None) is None
    assert len(planner.calls) == 5              # 8 directions possible, capped at max_plans


def test_disabled_or_no_belt_plane_plans_nothing(monkeypatch):
    import pose6d_perception.nudge as nudge

    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: _clouds({"a": np.array([0.0, 0.0, -0.1])}))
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
    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: _clouds({"a": np.array([0.0, 0.0, LOW_BELT_Z + 0.02])}))
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: low_plane)
    planner = FakePlanner()
    assert plan_nudge({}, [], _settings(), planner, [], 0.025, None) is None and len(planner.calls) == 0
    poses = nudge.nudge_poses(np.array([0.0, 0.0]), np.array([1.0, 0.0]), LOW_BELT_Z, 0.03, CFG, 0.03)
    assert nudge._poses_in_workspace(poses, WORKSPACE, CFG["margin_m"])   # only the belt-range check rejects


def test_plan_nudge_skips_direction_when_poses_leave_z_box(monkeypatch):
    """Belt z near workspace zmax: above/up exceed the z margin → all directions skipped, zero planner calls."""
    import pose6d_perception.nudge as nudge

    # down_z = belt_z + tip_clearance_m + tip_below_tcp_m = belt_z + 0.045
    # For down_z to exceed hi_z_margin=0.34: belt_z > 0.295; use 0.31 (within workspace z [-0.21,0.36])
    HIGH_BELT_Z = 0.31
    high_plane = {"point_b": np.array([0.0, 0.0, HIGH_BELT_Z]), "normal_b": np.array([0.0, 0.0, 1.0])}
    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: _clouds({"a": np.array([0.0, 0.0, HIGH_BELT_Z - 0.05])}))
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: high_plane)
    settings = _settings()
    planner = FakePlanner()
    result = plan_nudge({}, [], settings, planner, [], 0.025, None)
    assert result is None and len(planner.calls) == 0


def test_out_of_box_directions_do_not_consume_max_plans(monkeypatch):
    """Target at x=0.14: 6 of 8 directions exit workspace in xy (pre-filtered by push_directions).
    Those 6 rejections must NOT count against max_plans; only the 2 in-box directions consume tries."""
    import pose6d_perception.nudge as nudge

    # At x=0.14 with a 30 mm start distance and push_m=0.06, only d=[0,±1] fit inside workspace (hi_x=0.15 with margin).
    n_in_box = 2
    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: _clouds({"a": np.array([0.14, 0.0, -0.1])}))
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    # start_margin_m 17.5 mm + half the closed jaws (12.5 mm) puts a point target's push start 30 mm behind it.
    settings = _settings({**CFG, "start_margin_m": 0.0175, "max_plans": n_in_box})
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

    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: _clouds({"a": np.array([0.0, 0.0, -0.1]),
                                                                     "b": np.array([-0.1, 0.1, -0.1])}))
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
    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: _clouds({"a": np.array([0.0, 0.0, -0.1])}))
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


def test_the_old_fixed_start_distance_is_refused():
    with pytest.raises(ValueError, match="behind_m"):
        validate_nudge_config({**CFG, "behind_m": 0.03})


def test_start_distance_grows_with_target_extent():
    import pose6d_perception.nudge as nudge

    half_along, _ = nudge.closed_jaw_half_extents(GRIPPER)
    assert np.isclose(half_along, 0.0005 + 0.012)            # closed gap + one finger thickness
    d = np.array([1.0, 0.0])
    small = start_distance(_square([0, 0, 0], 0.01)[:, :2], [0, 0], d, half_along, 0.005, 0.045)
    large = start_distance(_square([0, 0, 0], 0.02)[:, :2], [0, 0], d, half_along, 0.005, 0.045)
    assert np.isclose(small, 0.01 + half_along + 0.005) and np.isclose(large, 0.02 + half_along + 0.005)


def test_push_starts_clear_of_the_target_and_still_runs_push_m_through_it(monkeypatch):
    import pose6d_perception.nudge as nudge

    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: {"a": _square([0, 0, -0.1], 0.02)})
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    out = plan_nudge({}, [], _settings(), FakePlanner(), [], 0.025, None)
    d = np.array(out["direction"][:2])
    down, end = np.array(out["down_position_m"][:2]), np.array(out["end_position_m"][:2])
    behind = float(-(down @ d))
    reach = 0.02 * (abs(d[0]) + abs(d[1]))                    # the square's corner along -d
    assert np.isclose(behind, reach + 0.0125 + 0.005) and np.isclose(out["start_distance_m"], behind)
    # the jaws reach the target after start_margin_m, then push it push_m: through the centre
    assert np.isclose(np.linalg.norm(end - down), CFG["start_margin_m"] + CFG["push_m"]) and end @ d > 0


def test_points_beyond_max_reach_do_not_move_the_start_back():
    """A covered target's mask also holds the plug lying on it: those far points must not push the start past
    that plug, where a 60 mm push would stop short of the target (SJD scene 20261210T062319)."""
    d = np.array([1.0, 0.0])
    half_along = 0.0125
    target = _square([0, 0, 0], 0.02)[:, :2]
    occluder = _square([-0.07, 0, 0], 0.02)[:, :2]            # 50-90 mm behind the centre
    alone = start_distance(target, [0, 0], d, half_along, 0.005, 0.045)
    with_occluder = start_distance(np.concatenate([target, occluder]), [0, 0], d, half_along, 0.005, 0.045)
    assert np.isclose(alone, 0.02 + half_along + 0.005) and np.isclose(with_occluder, alone)
    travel = 0.005 + 0.06
    assert travel - with_occluder + half_along > 0.0            # the jaws' front face still passes the centre


def test_max_reach_is_required():
    with pytest.raises(ValueError, match="max_reach_m"):
        validate_nudge_config({k: v for k, v in CFG.items() if k != "max_reach_m"})


def test_a_neighbour_right_behind_the_target_rejects_that_direction(monkeypatch):
    """The emptiest side is +x, but a neighbour sits where the closed jaws would come down for a +x push: that
    direction is dropped and a free one is planned."""
    import pose6d_perception.nudge as nudge

    clouds = {"t": _square([0, 0, -0.1], 0.02), "n": _square([-0.05, 0, -0.1], 0.01)}
    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: clouds)
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    points = {k: np.median(v, axis=0) for k, v in clouds.items()}
    assert np.allclose(push_directions(np.zeros(2), points, WORKSPACE, None, CFG, 0.03)[0], [1, 0])
    planner = FakePlanner()
    out = plan_nudge({}, [], _settings(), planner, [[0.0, 0.0, -0.1]], 0.025, None)   # t: a grasp failed on it
    assert out["instance_id"] == "t" and out["reason"] == "failed_object"
    d = np.array(out["direction"][:2])
    assert not np.allclose(d, [1, 0])
    assert all(not np.allclose(p[2][:2, 1], [1, 0]) for p in planner.calls)    # +x never planned
    half_along, half_across = nudge.closed_jaw_half_extents(GRIPPER)
    start = -out["start_distance_m"] * d
    assert nudge._footprint_blocked(start, d, half_along, half_across, 0.005, clouds["n"][:, :2],
                                    np.empty((0, 2))) == ""
    plus_x = -start_distance(clouds["t"][:, :2], [0, 0], np.array([1.0, 0.0]), half_along, 0.005, 0.045) * np.array([1, 0])
    assert nudge._footprint_blocked(plus_x, np.array([1.0, 0.0]), half_along, half_across, 0.005,
                                    clouds["n"][:, :2], np.empty((0, 2))) == "neighbour"


def test_tall_depth_points_where_the_jaws_come_down_reject_that_direction(monkeypatch):
    """An object nobody segmented still blocks the descent spot through its depth points above the belt: one
    point inside the jaw footprint is enough; one just outside it is not."""
    import pose6d_perception.nudge as nudge

    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: {"t": _square([0, 0, -0.1], 0.02)})
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    first = plan_nudge({}, [], _settings(), FakePlanner(), [], 0.025, None)
    d = np.array(first["direction"][:2])
    spot = -first["start_distance_m"] * d
    half_along, _ = nudge.closed_jaw_half_extents(GRIPPER)
    for offset, blocked in ((half_along - 0.001, True), (half_along + 0.001, False)):
        tall = (spot - offset * d)[None, :]
        monkeypatch.setattr(nudge, "_tall_points_xy", lambda obs, *a, tall=tall: tall)
        out = plan_nudge({}, [], _settings(), FakePlanner(), [], 0.025, None)
        assert np.allclose(out["direction"][:2], d) != blocked


def test_tall_points_are_what_stands_above_the_belt_in_the_fingers_column():
    """Synthetic scene: belt 0.5 m below the camera, an unsegmented 20 mm block and a 5 mm flat part. Only the
    block's top is above belt + tip_clearance_m (15 mm)."""
    import pose6d_perception.nudge as nudge

    block = object_box(scene_pose((0.03, 0.0, 0.48)), (0.02, 0.02, 0.02))
    flat = object_box(scene_pose((-0.03, 0.0, 0.495)), (0.02, 0.02, 0.005))
    depth, _ = render([block, flat], floor_m=0.5)
    obs = {"depth_m": depth, "K": SCENE_K, "T_base_camera": BASE_CAMERA, "instances": {}}
    plane = nudge._fit_belt_plane(obs, 0.25)
    assert plane is not None and np.isclose(nudge._eval_belt_z(plane, [0, 0]), 0.5, atol=1e-3)
    tall = nudge._tall_points_xy(obs, plane, 0.25, CFG)
    assert len(tall) > 100
    assert np.all(np.abs(tall[:, 0] - 0.03) <= 0.011) and np.all(np.abs(tall[:, 1]) <= 0.011)


def test_nudge_needs_the_jaws_closing_along_tcp_y():
    """The push faces the jaws' broad side along TCP y; a gripper closing along x is refused at load."""
    raw = {**CFG}
    with pytest.raises(ValueError, match="closing_axis"):
        validate_nudge_config(raw, {**GRIPPER, "closing_axis": "x"})
    assert validate_nudge_config(raw, GRIPPER)["enabled"]
    assert validate_nudge_config({"enabled": False}, {**GRIPPER, "closing_axis": "x"}) == {"enabled": False}


def test_probe_m_is_refused_with_its_replacement_named():
    with pytest.raises(ValueError, match="spread_radius_m"):
        validate_nudge_config({**CFG, "probe_m": 0.10})


def _row_of(n, x0, y, step=0.03):
    return {f"r{i}": np.array([x0 + i * step, y, -0.1]) for i in range(n)}


def test_push_runs_from_the_dense_side_to_the_empty_side():
    """Pile to +x of the target, empty belt to -x: the best push is straight -x (pile right behind it), not
    sideways, even though the sideways directions are just as empty ahead."""
    points = {"t": np.array([0.0, 0.0, -0.1]), **_row_of(3, 0.03, 0.0), "u": np.array([0.03, 0.03, -0.1]),
              "v": np.array([0.03, -0.03, -0.1])}
    ranked = rank_directions(np.zeros(2), points, WORKSPACE, None, CFG, 0.03)
    assert np.allclose(ranked[0][1], [-1.0, 0.0])
    blocked, edge_risk, behind, _, _ = ranked[0][0]
    assert not blocked and not edge_risk and -behind > 1.0
    sideways = [key for key, d in ranked if abs(d[0]) < 1e-9]
    assert all(key[2] > ranked[0][0][2] for key in sideways)      # less pile behind a sideways push


def test_a_direction_whose_corridor_holds_another_object_ranks_after_every_clear_one():
    """Pile at +x, but another plug sits 6 cm out at -x, on the push line: -x would shove the target into it."""
    points = {"t": np.array([0.0, 0.0, -0.1]), **_row_of(3, 0.03, 0.0), "w": np.array([-0.06, 0.0, -0.1])}
    ranked = rank_directions(np.zeros(2), points, WORKSPACE, None, CFG, 0.03)
    minus_x = [key for key, d in ranked if np.allclose(d, [-1.0, 0.0])][0]
    assert minus_x[0] is True
    assert not ranked[0][0][0] and not np.allclose(ranked[0][1], [-1.0, 0.0])
    assert ranked[0][1][0] < 0                                     # still away from the pile


def test_the_corridor_uses_the_other_objects_points_not_only_their_centres():
    """A long plug lying across the push line: its centre is 5 cm off to the side, but its points reach the line."""
    points = {"t": np.array([0.0, 0.0, -0.1]), "w": np.array([-0.06, 0.05, -0.1])}
    clear = rank_directions(np.zeros(2), points, WORKSPACE, None, CFG, 0.03)
    assert not [key for key, d in clear if np.allclose(d, [-1.0, 0.0])][0][0]
    body = np.stack([np.full(11, -0.06), np.linspace(0.0, 0.05, 11)], axis=1)
    ranked = rank_directions(np.zeros(2), points, WORKSPACE, None, CFG, 0.03, others_xy=body)
    assert [key for key, d in ranked if np.allclose(d, [-1.0, 0.0])][0][0] is True


def test_the_pushed_object_must_land_inside_the_workspace():
    """Jaws stay inside, but the target's centre would be pushed past the -x margin."""
    workspace = [[-0.10, -0.33, -0.21], [0.17, 0.21, 0.36]]
    target = np.array([-0.03, 0.0])
    # -x: jaws from x 0.0 to -0.065 (inside -0.08), but the target's centre lands at -0.09.
    ranked = rank_directions(target, {"t": np.array([-0.03, 0.0, -0.1])}, workspace, None, CFG, 0.03)
    assert ranked and not any(np.allclose(d, [-1.0, 0.0]) for _, d in ranked)


def test_plan_nudge_picks_the_pile_edge_object_and_pushes_it_outwards(monkeypatch):
    """A row of plugs 5 cm apart along x: the middle ones have the most neighbours, but only an end plug can be pushed
    away from the rest with a clear corridor; the plan takes an end plug, outwards along -x or +x."""
    import pose6d_perception.nudge as nudge

    row = _row_of(5, 0.0, 0.0, step=0.05)
    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: _clouds(row))
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    out = plan_nudge({}, [], _settings(), FakePlanner(), [], 0.025, None)
    assert out["reason"] == "spread_pile"
    d = np.array(out["direction"][:2])
    if out["instance_id"] == "r0":
        assert np.allclose(d, [-1.0, 0.0])
    else:
        assert out["instance_id"] == "r4" and np.allclose(d, [1.0, 0.0])


def _blob(x0, x1, y0, y1, step=0.0015):
    """Dense occupied points over a rectangle (what the depth raster gives for a heap)."""
    x, y = np.meshgrid(np.arange(x0, x1, step), np.arange(y0, y1, step))
    return np.stack([x.ravel(), y.ravel()], axis=1)


HALF_ALONG, HALF_ACROSS = 0.0125, 0.0115


def _holed_heap():
    """A heap over x -0.2..-0.075, y -0.06..0.065 with a 45 x 45 mm gap at x -0.15..-0.105, y -0.02..0.025: the +x
    rim beyond the gap is 30 mm thick, and the empty belt past it stays inside WORKSPACE."""
    heap = _blob(-0.2, -0.075, -0.06, 0.065)
    hole = (heap[:, 0] >= -0.15) & (heap[:, 0] < -0.105) & (heap[:, 1] >= -0.02) & (heap[:, 1] < 0.025)
    return heap[~hole]


def test_spread_lands_in_a_free_spot_and_pushes_the_heap_edge_outwards():
    """The jaws come down in the gap (they fit nowhere else) and push the thin +x rim out onto the empty belt,
    with the rest of the heap behind them."""
    heap = _holed_heap()
    found = spread_candidates(heap, heap, HALF_ALONG, HALF_ACROSS, CFG, WORKSPACE, None)
    assert found
    score, start, d = found[0]
    assert -0.15 <= start[0] <= -0.105 and -0.02 <= start[1] <= 0.025
    assert np.allclose(d, [1.0, 0.0])
    assert score > CFG["contact_min_points"]


def test_spread_needs_a_gap_and_pile_behind():
    """A solid heap leaves the jaws nowhere to land inside it, and a start outside it has no pile behind."""
    heap = _blob(0.0, 0.06, -0.03, 0.03)
    assert spread_candidates(heap, heap, HALF_ALONG, HALF_ACROSS, CFG, WORKSPACE, None) == []


def test_spread_never_lands_on_the_heap_or_pushes_into_another_one():
    heap = _holed_heap()
    other = _blob(-0.04, 0.02, -0.03, 0.04)                # a second heap just past the +x rim
    occupied = np.concatenate([heap, other])
    found = spread_candidates(occupied, occupied, HALF_ALONG, HALF_ACROSS, CFG, WORKSPACE, None)
    for _, start, d in found:
        rel = occupied - start
        inside = (np.abs(rel @ d) <= HALF_ALONG + CFG["start_margin_m"]) & \
            (np.abs(rel @ np.array([-d[1], d[0]])) <= HALF_ACROSS + CFG["start_margin_m"])
        assert not inside.any()
        assert not np.allclose(d, [1.0, 0.0])              # +x would shove the rim into the other heap


def test_spread_skips_the_previous_direction_and_unseen_belt():
    heap = _holed_heap()
    turned = spread_candidates(heap, heap, HALF_ALONG, HALF_ACROSS, CFG, WORKSPACE, np.array([1.0, 0.0, 0.0]))
    assert all(np.dot(d, [1.0, 0.0]) < np.cos(np.radians(45.0)) + 1e-9 for _, _, d in turned)
    assert spread_candidates(heap, heap, HALF_ALONG, HALF_ACROSS, CFG, WORKSPACE, None, visible=lambda xy: False) == []
    seen = spread_candidates(heap, heap, HALF_ALONG, HALF_ACROSS, CFG, WORKSPACE, None,
                             visible=lambda xy: xy[0] < -0.05)          # the belt past x -0.05 was not seen
    assert not any(np.allclose(d, [1.0, 0.0]) for _, _, d in seen)


def test_plan_nudge_leaves_objects_outside_the_workspace_alone(monkeypatch):
    """2026-12-17: plugs in the drop bin (rows marked OBJECT_OUTSIDE_WORKSPACE) are neither pushed nor pile. With
    the row's end plugs r0 and r4 marked outside, the plan must take a new end plug, r1 or r3."""
    import pose6d_perception.nudge as nudge

    row = _row_of(5, 0.0, 0.0, step=0.05)
    monkeypatch.setattr(nudge, "instance_clouds_base", lambda obs: _clouds(row))
    monkeypatch.setattr(nudge, "_fit_belt_plane", lambda obs, minimum_depth_m: _FLAT_BELT_AT_NEG012)
    rows = [{"instance_id": "r0", "selection_reason": "OBJECT_OUTSIDE_WORKSPACE"},
            {"instance_id": "r4", "selection_reason": "OBJECT_OUTSIDE_WORKSPACE"}]
    out = plan_nudge({}, rows, _settings(), FakePlanner(), [], 0.025, None)
    assert out is not None and out["instance_id"] in {"r1", "r3"}
