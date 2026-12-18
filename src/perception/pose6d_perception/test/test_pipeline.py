from types import SimpleNamespace as NS

import numpy as np
import pytest

from pose6d_perception.ik import DriverIkPort
from pose6d_perception.pipeline import Canceled, detect
from pose6d_perception.grasp_screening import validate_gripper_config, validate_grasp_selection_config
from pose6d_perception.vision import VisionError

ANNOTATION = {"grasps": [{"grasp_id": "top", "status": "reliable", "contact_region": {
    "center_obj": [0., 0., .0], "normal_obj": [0., 0., -1.], "tangent_ref_obj": [1., 0., 0.], "radius_m": .004}}]}



def box_vertices(size_x, size_y, size_z, z_low=0.0):
    """Eight corners of an axis-aligned box centred on x/y, spanning z_low..z_low+size_z (object frame)."""
    return np.array([[sx * size_x / 2, sy * size_y / 2, z_low + sz * size_z]
                     for sx in (-1, 1) for sy in (-1, 1) for sz in (0, 1)], dtype=np.float64)


# The contact is on the camera-facing face (object z = 0, normal -Z); the body extends to +Z, 60 mm along
# object X and 20 mm along object Y, so the jaws must close along object Y with a 20 mm width.
VERTICES = box_vertices(.06, .02, .03)
GRIPPER = validate_gripper_config({"max_opening_m": .09, "finger_depth_m": .04, "finger_thickness_m": .012,
                                   "clearance_m": .005, "closing_axis": "y"})


def settings(annotation=ANNOTATION):
    raw = {"wapr_reliability": {"minimum_within_group": 10.0},
           "grasp_collision": {"start_distance_m": .01, "end_distance_m": .1, "depth_tolerance_m": .002,
                                 "minimum_cluster_pixels": 3, "minimum_observed_fraction": .8,
                                 "maximum_roi_pixels": 100000},
           "grasp_target": {"tool_name": "tcpgrip", "T_grasp_tcp": {"xyz_m": [0, 0, 0], "rpy_rad": [0, 0, 0]},
                              "prepare_distance_m": .04, "grasp_depth_m": .015,
                              "collision_margin_m": .001,
                              "cartesian_sample_step_m": .005, "angular_sample_step_rad": .05},
           "vision": {"max_detections": 16, "max_mask_bytes": 1 << 24}}
    return NS(raw=raw, profile={"base_frame": "r/base_link", "workspace_m": [[-2, -2, -2], [2, 2, 2]]}, tool_name="tcpgrip", T_flange_tcp=np.eye(4),
              models={"plug": {"model_sha256": "p" * 64, "annotation": annotation, "grasp_enabled": True,
                               "vertices_obj": VERTICES, "table_dir": None}},
              default_object_id="plug", selection=validate_grasp_selection_config({}), gripper=GRIPPER,
              joint_limits_degrees=([-178.0] * 6, [178.0] * 6),
              grasp_tables={"table_check_limit": 20})


# The camera hangs 1 m above the base origin looking straight down (camera +Z = base -Z), so a
# contact whose +Z points away from the camera approaches vertically and passes the 40 deg limit.
BASE_CAMERA = np.array([[1., 0, 0, 0], [0, -1., 0, 0], [0, 0, -1., 1.], [0, 0, 0, 1.]])


def frame(base_camera=True):
    # A flat surface 0.5 m from the camera: the 10-100 mm corridor in front of it is clear.
    return {"rgb": np.zeros((40, 40, 3), np.uint8), "depth_m": np.full((40, 40), .5, np.float32),
            "K": np.array([[50., 0, 20], [0, 50., 20], [0, 0, 1]]), "timestamp_ns": 1, "camera_frame": "cam",
            "T_base_camera": BASE_CAMERA.copy() if base_camera else None, "calibration_detail": "available",
            "joint_positions_rad": (0.0,) * 6}


class FakeVision:
    def __init__(self, instances=None, results=None, fail=None):
        mask = np.zeros((40, 40), np.uint8)
        mask[15:25, 15:25] = 1
        self.instances = instances if instances is not None else {"o:0": {"status": "ok", "mask": mask}}
        object_pose = np.eye(4)
        object_pose[:3, 3] = [0, 0, .5]
        self.results = results if results is not None else [
            {"instance_id": None, "status": "ok", "within_group": 12.0, "score": 4.0,
             "pose_camera_object": object_pose.tolist()}]
        self.fail = fail
        self.deadlines = []
        self.segment_calls = 0

    def detect_and_segment(self, observation_id, rgb, deadline=None):
        self.deadlines.append(deadline)
        self.segment_calls += 1
        if self.fail == "segment":
            raise VisionError("yolo down")
        return {f"{observation_id}:0": item for item in self.instances.values()}

    def batch_register(self, request, object_id, model_sha256, deadline=None):
        self.deadlines.append(deadline)
        if self.fail == "pose":
            raise VisionError("wapr down")
        return [{**r, "instance_id": r["instance_id"] or request["instances"][0]["instance_id"]} for r in self.results]


def ik(answer=(True, 0, [1, 2, 3, 4, 5, 6], "ok")):
    return DriverIkPort(lambda position, quaternion, seed: answer)


def test_ok_returns_base_poses_and_joints():
    stages = []
    outcome = detect(frame(), "plug", settings(), FakeVision(), ik(), on_stage=stages.append)
    assert outcome.reason == "ok", outcome.message
    assert outcome.instance_count == 1 and outcome.candidate_count == 1
    assert outcome.grasp_id == "top" and outcome.score == 4.0
    # Object surface at camera z 0.5 = base z 0.5; the outward normal points up towards the camera.
    assert np.isclose(outcome.prepare_position_m[2], .5 + .04)   # prepare_distance_m above the surface
    assert np.isclose(outcome.grasp_position_m[2], .5 - .015)    # grasp_depth_m below the surface
    assert np.isclose(outcome.object_width_m, .02) and np.isclose(outcome.required_opening_m, .03)
    # Jaws close along TCP Y, which must lie along object Y (camera Y = base -Y): the narrow side.
    w, x, y, z = outcome.grasp_quaternion_wxyz
    tcp_y = np.array([2 * (x * y - w * z), 1 - 2 * (x * x + z * z), 2 * (y * z + w * x)])
    assert np.isclose(abs(tcp_y[1]), 1.0)
    tcp_z = np.array([2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)])
    assert np.allclose(tcp_z, [0, 0, -1])                         # approach straight down
    assert outcome.prepare_joint_degrees == [1, 2, 3, 4, 5, 6]
    assert stages == ["segment", "pose", "screen", "select"]


def test_default_object_is_used_for_empty_object_id():
    assert detect(frame(), "", settings(), FakeVision(), ik()).reason == "ok"


def test_unknown_object_is_invalid_goal():
    assert detect(frame(), "nope", settings(), FakeVision(), ik()).reason == "invalid_goal"


def test_no_base_transform_is_calibration_unavailable():
    assert detect(frame(base_camera=False), "plug", settings(), FakeVision(), ik()).reason == "calibration_unavailable"


def test_no_segments_is_no_object():
    outcome = detect(frame(), "plug", settings(), FakeVision(instances={}), ik())
    assert outcome.reason == "no_object" and outcome.instance_count == 0


@pytest.mark.parametrize("stage", ["segment", "pose"])
def test_vision_failures_are_vision_failed(stage):
    outcome = detect(frame(), "plug", settings(), FakeVision(fail=stage), ik())
    assert outcome.reason == "vision_failed" and "down" in outcome.message


def test_unreliable_pose_is_no_candidate():
    vision = FakeVision(results=[{"instance_id": None, "status": "ok", "within_group": 2.0, "score": 1.0,
                                  "pose_camera_object": np.eye(4).tolist()}])
    assert detect(frame(), "plug", settings(), vision, ik()).reason == "no_candidate"


def test_prepare_pose_is_checked_against_the_profile_workspace():
    cramped = settings()
    cramped.profile["workspace_m"] = [[-.01, -.01, .49], [.01, .01, .51]]
    trace = {}
    outcome = detect(frame(), "plug", cramped, FakeVision(), ik(), trace=trace)
    assert outcome.reason == "no_candidate" and "workspace" in outcome.message
    [row] = trace["rows"]
    assert [r["reason"] for r in row["grasp_screening_rejections"]] == ["PREPARE_WORKSPACE_INVALID"]


def test_unreachable_everywhere_is_no_candidate():
    assert detect(frame(), "plug", settings(), FakeVision(), ik((False, 1, [], "no solution"))).reason == "no_candidate"


def test_wrong_tool_stops_before_ik_but_keeps_perception():
    calls = []
    port = DriverIkPort(lambda position, quaternion, seed: calls.append(position) or (True, 0, [0] * 6, "ok"))
    stages, trace = [], {}
    outcome = detect(frame(), "plug", settings(), FakeVision(), port, on_stage=stages.append, trace=trace,
                     tool_problem=lambda: "active tool is tcpgrip")
    assert outcome.reason == "tool_mismatch" and "tcpgrip" in outcome.message
    assert outcome.instance_count == 1 and outcome.observation_id
    assert stages == ["segment", "pose", "screen"] and not calls
    assert trace["instances"] and trace["poses"]


def test_ik_service_down_is_ik_unavailable():
    outcome = detect(frame(), "plug", settings(), FakeVision(), ik((False, -1, [], "arm not connected")))
    assert outcome.reason == "ik_unavailable" and "arm not connected" in outcome.message


def test_model_without_annotation_is_no_candidate_with_reason():
    outcome = detect(frame(), "plug", settings(annotation=None), FakeVision(), ik())
    assert outcome.reason == "no_candidate" and "抓取标注" in outcome.message


def test_cancel_between_stages():
    calls = []

    def check():
        calls.append(1)
        if len(calls) == 2:
            raise Canceled()
    assert detect(frame(), "plug", settings(), FakeVision(), ik(), check_cancel=check).reason == "canceled"


def test_goal_deadline_reaches_every_vision_call():
    vision = FakeVision()
    assert detect(frame(), "plug", settings(), vision, ik(), deadline=123.5).reason == "ok"
    assert vision.deadlines == [123.5, 123.5]


def test_model_with_grasp_disabled_is_no_candidate_with_reason():
    config = settings()
    config.models["plug"]["grasp_enabled"] = False
    outcome = detect(frame(), "plug", config, FakeVision(), ik())
    assert outcome.reason == "no_candidate" and "禁用抓取" in outcome.message


def test_object_wider_than_gripper_is_no_candidate_with_reason():
    config = settings()
    config.models["plug"]["vertices_obj"] = box_vertices(.12, .10, .03)
    outcome = detect(frame(), "plug", config, FakeVision(), ik())
    assert outcome.reason == "no_candidate" and "最大开口" in outcome.message


from pose6d_grasp_tables.fixtures import box_obj, hand_built_table
from pose6d_grasp_tables.table import write_table
from pose6d_perception.pipeline import select_across_instances
from pose6d_perception.scene_fixtures import K as SCENE_K, SHAPE, object_box, pose, render

OBJECT_POSE = pose((0, 0, .5))


def table_settings(tmp_path, annotation=ANNOTATION, mesh_sha256="p" * 64, grasp_enabled=True,
                   poses=None, scores=(.9,), offsets=None):
    poses = poses or [np.eye(4)]
    for grasp in poses:
        grasp[2, 3] = grasp[2, 3] or .01   # approach along object +z = base down; entry on the z = 0 face
    grasps, meta = hand_built_table(poses, widths=[.02] * len(poses), scores=list(scores),
                                    entry_depths=[.01] * len(poses), mesh_sha256=mesh_sha256, pad_offsets=offsets)
    write_table(tmp_path / "enabled", grasps, meta)
    mesh = tmp_path / "plug.obj"
    mesh.write_text(box_obj(.06, .02, .03, center=(0, 0, .015)))       # VERTICES as a closed mesh
    value = settings(annotation)
    value.models["plug"].update(table_dir=tmp_path / "enabled", grasp_enabled=grasp_enabled, mesh_path=mesh)
    return value


def scene_frame(*extra, floor=.6):
    """A 200 x 200 scene (1 mm per pixel at 0.5 m) with the plug at OBJECT_POSE and its SAM mask."""
    depth, labels = render([object_box(OBJECT_POSE, (.06, .02, .03)), *extra], floor_m=floor)
    value = {"rgb": np.zeros((*SHAPE, 3), np.uint8), "depth_m": depth, "K": SCENE_K.copy(), "timestamp_ns": 1,
             "camera_frame": "cam", "T_base_camera": BASE_CAMERA.copy(), "calibration_detail": "available",
             "joint_positions_rad": (0.0,) * 6}
    return value, FakeVision(instances={"o:0": {"status": "ok", "mask": (labels == 0).astype(np.uint8)}})


def test_enabled_table_is_used_before_contact_discs(tmp_path):
    trace = {}
    frame_, vision = scene_frame()
    outcome = detect(frame_, "plug", table_settings(tmp_path), vision, ik(), trace=trace)
    assert outcome.reason == "ok" and outcome.grasp_id == "t0"
    stats = next(iter(trace["table"].values()))
    assert stats["grasps_total"] == 1 and stats["checked"][0]["status"] == "candidate"
    assert np.isclose(outcome.object_width_m, .02) and np.isclose(outcome.required_opening_m, .03)


def test_table_for_another_mesh_falls_back_to_discs(tmp_path):
    trace = {}
    outcome = detect(frame(), "plug", table_settings(tmp_path, mesh_sha256="q" * 64), FakeVision(), ik(), trace=trace)
    assert outcome.reason == "ok" and outcome.grasp_id == "top"
    assert "网格" in trace["table_problem"]


def test_unusable_table_without_discs_is_no_candidate_with_the_reason(tmp_path):
    outcome = detect(frame(), "plug", table_settings(tmp_path, annotation=None, mesh_sha256="q" * 64), FakeVision(), ik())
    assert outcome.reason == "no_candidate" and "抓取表不可用" in outcome.message


def test_grasp_disabled_blocks_the_table_too(tmp_path):
    outcome = detect(frame(), "plug", table_settings(tmp_path, grasp_enabled=False), FakeVision(), ik())
    assert outcome.reason == "no_candidate" and "禁用" in outcome.message


def test_table_without_a_reachable_grasp_explains_the_filters(tmp_path):
    frame_, vision = scene_frame()
    outcome = detect(frame_, "plug", table_settings(tmp_path, annotation=None), vision,
                     ik((False, 1, [], "no solution")))
    assert outcome.reason == "no_candidate" and "抓取表" in outcome.message and "IK 无解" in outcome.message


def test_profiles_are_tried_in_order_on_one_observation(tmp_path, monkeypatch):
    import pose6d_perception.pipeline as pl

    s = table_settings(tmp_path)
    s.screening_profiles = {"order": ["strict", "relaxed"], "profiles": {
        "strict": {}, "relaxed": {"grasp_collision": {"minimum_cluster_pixels": 15}}}}
    seen = []
    real = pl._screen_table_instance

    def spy(item, obs, table, settings, ik_port, model, planner=None, sweep_cache=None):
        seen.append(settings.raw["grasp_collision"]["minimum_cluster_pixels"])
        if settings.raw["grasp_collision"]["minimum_cluster_pixels"] < 15:
            return [], [{"grasp_id": "*", "reason": "GRASP_PATH_COLLISION"}], {}
        return real(item, obs, table, settings, ik_port, model, planner, sweep_cache)

    monkeypatch.setattr(pl, "_screen_table_instance", spy)
    frame_, vision = scene_frame()
    trace = {}
    out = detect(frame_, "", s, vision, ik(), trace=trace)
    assert out.reason == "ok" and out.screening_profile == "relaxed"
    assert seen[0] == 3 and seen[-1] == 15
    assert [row["profile"] for row in trace["screening"]] == ["strict", "relaxed"]
    assert vision.segment_calls == 1          # one capture, one segmentation for both profiles


def test_unknown_profile_is_invalid_goal(tmp_path):
    out = detect(scene_frame()[0], "", table_settings(tmp_path), FakeVision(), ik(), screening_profiles=["nope"])
    assert out.reason == "invalid_goal" and "nope" in out.message


def test_no_candidate_with_plan_nudge_returns_the_plan(tmp_path, monkeypatch):
    import pose6d_perception.pipeline as pl

    plan = {"reason": "densest_cluster", "instance_id": "0", "target_m": [0.1, 0.0, -0.1],
            "direction": [0.0, 1.0, 0.0], "quaternion_wxyz": [0, 1, 0, 0], "transit_joint_degrees": [1] * 6,
            "above_joint_degrees": [2] * 6, "down_position_m": [0.1, -0.03, -0.075],
            "end_position_m": [0.1, 0.03, -0.075], "up_position_m": [0.1, 0.03, 0.075]}
    calls = []
    monkeypatch.setattr(pl, "_plan_nudge_path", lambda *a, **k: calls.append(a) or plan)
    s = table_settings(tmp_path, annotation=None)
    s.nudge = {"enabled": True}
    frame_, vision = scene_frame()
    blocked = frame_
    out = detect(blocked, "", s, vision, ik((False, 1, [], "no solution")), plan_nudge=True,
                 previous_nudge_direction=[1.0, 0.0, 0.0])
    assert out.reason == "no_candidate" and out.nudge_available
    assert out.nudge_reason == "densest_cluster" and out.nudge_up_position_m == [0.1, 0.03, 0.075]
    assert list(calls[0][6]) == [1.0, 0.0, 0.0]   # previous direction reaches the planner


def test_no_nudge_unless_asked_or_planned(tmp_path, monkeypatch):
    import pose6d_perception.pipeline as pl

    monkeypatch.setattr(pl, "_plan_nudge_path", lambda *a, **k: None)
    s = table_settings(tmp_path, annotation=None)
    s.nudge = {"enabled": True}
    frame_, vision = scene_frame()
    blocked = frame_
    out = detect(blocked, "", s, vision, ik((False, 1, [], "no solution")), plan_nudge=True)
    assert out.reason == "no_candidate" and not out.nudge_available
    monkeypatch.setattr(pl, "_plan_nudge_path", lambda *a, **k: pytest.fail("planned without plan_nudge"))
    assert not detect(blocked, "", s, vision, ik((False, 1, [], "no solution"))).nudge_available


def test_nan_contact_width_counts_as_WIDTH_EXCEEDS_GRIPPER(tmp_path):
    """NaN contact_width_m must be rejected as WIDTH_EXCEEDS_GRIPPER in the cheap filter."""
    from pose6d_grasp_tables.table import GraspTable
    from pose6d_perception.table_screening import screen_table_grasps
    grasps, meta = hand_built_table([np.eye(4)], widths=[.02], scores=[.9], entry_depths=[.01])
    grasps_arrays = {k: np.asarray(v) for k, v in grasps.items()}
    grasps_arrays["contact_width_m"] = np.array([np.nan])
    table = GraspTable(grasps=grasps_arrays, meta=meta)
    s = settings()
    obs = {"T_base_camera": np.eye(4), "joint_positions_rad": [0.0] * 6,
           "rgb": None, "depth_m": None, "K": None}
    _, _, stats = screen_table_grasps(
        obs, np.eye(4), table,
        motion_config={**s.raw["grasp_target"], "workspace_m": [[-2, -2, -2], [2, 2, 2]]},
        gripper=s.gripper, collision_config=s.raw["grasp_collision"],
        ik_port=ik(), T_flange_tcp=np.eye(4),
        joint_reference_degrees=[0.0] * 6, joint_limits_degrees=s.joint_limits_degrees,
        selection_config=s.selection, check_limit=20, base_frame="base")
    assert stats["rejected_by"].get("WIDTH_EXCEEDS_GRIPPER", 0) == 1
    assert stats["passed_cheap"] == 0


def test_table_screening_error_falls_back_to_annotation(tmp_path, monkeypatch):
    """A runtime exception in _screen_table_instance must fall back to annotation disc screening."""
    import pose6d_perception.pipeline as pl

    def raise_error(*a, **kw):
        raise RuntimeError("forced screening error")

    monkeypatch.setattr(pl, "_screen_table_instance", raise_error)
    s = table_settings(tmp_path, annotation=ANNOTATION)
    trace = {}
    outcome = detect(frame(), "plug", s, FakeVision(), ik(), trace=trace)
    assert outcome.reason == "ok" and outcome.grasp_id == "top"
    assert trace.get("table_problem") is not None


def test_table_screening_error_without_annotation_becomes_unavailable(tmp_path, monkeypatch):
    """A runtime exception in _screen_table_instance with no annotation → GRASP_TABLE_UNAVAILABLE."""
    import pose6d_perception.pipeline as pl

    def raise_error(*a, **kw):
        raise RuntimeError("forced screening error")

    monkeypatch.setattr(pl, "_screen_table_instance", raise_error)
    s = table_settings(tmp_path, annotation=None)
    outcome = detect(frame(), "plug", s, FakeVision(), ik())
    assert outcome.reason == "no_candidate" and "抓取表不可用" in outcome.message


BIN = {"pose_base": {"x": 0, "y": 0, "z": .3, "yaw_deg": 0}, "inner_size_m": [.3, .2, .15],
       "wall_thickness_m": .01, "margin_m": .01}


def test_table_screening_error_records_the_problem_per_instance(tmp_path, monkeypatch):
    """Without a bin the disc fallback stays, and the instance keeps its own table failure."""
    import pose6d_perception.pipeline as pl

    def raise_error(item, *a, **kw):
        raise RuntimeError(f"forced screening error {item['instance_id']}")

    monkeypatch.setattr(pl, "_screen_table_instance", raise_error)
    s = table_settings(tmp_path, annotation=ANNOTATION)
    trace = {}
    outcome = detect(frame(), "plug", s, FakeVision(), ik(), trace=trace)
    assert outcome.reason == "ok" and outcome.grasp_id == "top"
    row = trace["rows"][0]
    instance_id = str(row["instance_id"])
    assert trace["table_problems"] == {instance_id: f"RuntimeError: forced screening error {instance_id}"}
    assert row["table_problem"] == trace["table_problems"][instance_id]
    assert trace["table_problem"] == f"{instance_id}: RuntimeError: forced screening error {instance_id}"
    assert row["selection_status"] == "eligible"


def test_table_screening_errors_of_two_instances_are_both_kept(tmp_path, monkeypatch):
    import pose6d_perception.pipeline as pl

    def raise_error(item, *a, **kw):
        raise RuntimeError(f"forced screening error {item['instance_id']}")

    monkeypatch.setattr(pl, "_screen_table_instance", raise_error)
    object_pose = np.eye(4)
    object_pose[:3, 3] = [0, 0, .5]
    results = [{"instance_id": iid, "status": "ok", "within_group": 12.0, "score": 4.0,
                "pose_camera_object": object_pose.tolist()} for iid in ("a:0", "a:1")]
    s = table_settings(tmp_path, annotation=None)
    s.profile["bin"] = dict(BIN)
    trace = {}
    outcome = detect(frame(), "plug", s, FakeVision(results=results), ik(), trace=trace)
    assert outcome.reason == "no_candidate"
    assert set(trace["table_problems"]) == {"a:0", "a:1"}
    assert "a:0" in trace["table_problem"] and "a:1" in trace["table_problem"]
    assert [row["table_problem"] for row in trace["rows"]] == [
        "RuntimeError: forced screening error a:0", "RuntimeError: forced screening error a:1"]


@pytest.mark.parametrize("annotation", [ANNOTATION, None])
def test_table_screening_error_in_a_bin_does_not_fall_back_to_discs(tmp_path, monkeypatch, annotation):
    """Contact discs ignore the bin walls, so with a bin configured a table failure leaves no candidate."""
    import pose6d_perception.pipeline as pl

    def raise_error(*a, **kw):
        raise RuntimeError("forced screening error")

    monkeypatch.setattr(pl, "_screen_table_instance", raise_error)
    s = table_settings(tmp_path, annotation=annotation)
    s.profile["bin"] = dict(BIN)
    trace = {}
    outcome = detect(frame(), "plug", s, FakeVision(), ik(), trace=trace)
    assert outcome.reason == "no_candidate"
    assert "不回退到接触圆盘" in outcome.message and "料箱" in outcome.message
    assert "forced screening error" in outcome.message
    assert "candidates" not in trace
    row = trace["rows"][0]
    assert row["selection_status"] == "unavailable" and row["selection_reason"] == "GRASP_TABLE_FAILED"
    assert "forced screening error" in row["table_problem"]


@pytest.mark.parametrize("annotation", [ANNOTATION, None])
def test_unloadable_table_in_a_bin_does_not_fall_back_to_discs(tmp_path, annotation):
    """A table-enabled object whose table cannot be loaded gets no disc candidate inside a bin."""
    s = table_settings(tmp_path, annotation=annotation, mesh_sha256="q" * 64)     # table for another mesh
    s.profile["bin"] = dict(BIN)
    trace = {}
    outcome = detect(frame(), "plug", s, FakeVision(), ik(), trace=trace)
    assert outcome.reason == "no_candidate"
    assert "不回退到接触圆盘" in outcome.message and "网格" in outcome.message
    assert "candidates" not in trace
    row = trace["rows"][0]
    instance_id = str(row["instance_id"])
    assert row["selection_status"] == "unavailable" and row["selection_reason"] == "GRASP_TABLE_FAILED"
    assert "网格" in row["table_problem"] and trace["table_problems"] == {instance_id: row["table_problem"]}
    assert "网格" in trace["table_problem"]


def test_unloadable_table_without_a_bin_still_falls_back_to_discs(tmp_path):
    trace = {}
    outcome = detect(frame(), "plug", table_settings(tmp_path, mesh_sha256="q" * 64), FakeVision(), ik(), trace=trace)
    assert outcome.reason == "ok" and outcome.grasp_id == "top"
    assert "网格" in trace["table_problem"] and "table_problems" not in trace


def test_disc_only_object_in_a_bin_keeps_the_disc_path():
    s = settings(ANNOTATION)
    s.profile["bin"] = dict(BIN)
    trace = {}
    outcome = detect(frame(), "plug", s, FakeVision(), ik(), trace=trace)
    assert outcome.reason == "ok" and outcome.grasp_id == "top"
    assert trace["table_problem"] is None and "table_problems" not in trace


def test_table_scale_mismatch_falls_back_to_discs(tmp_path):
    """An enabled table whose meta.mesh_scale_to_m differs from the model's configured scale is rejected."""
    pose = np.eye(4)
    pose[2, 3] = .01
    grasps, meta = hand_built_table([pose], widths=[.02], scores=[.9], entry_depths=[.01], mesh_sha256="p" * 64)
    meta = dict(meta)
    meta["mesh_scale_to_m"] = 0.001   # table was generated with scale 0.001
    write_table(tmp_path / "enabled", grasps, meta)
    s = settings(ANNOTATION)
    s.models["plug"].update(table_dir=tmp_path / "enabled", mesh_scale_to_m=0.01)  # config now says 0.01
    trace = {}
    outcome = detect(frame(), "plug", s, FakeVision(), ik(), trace=trace)
    # Must fall back to contact disc, not use the table
    assert outcome.reason == "ok" and outcome.grasp_id == "top"
    assert "网格单位" in trace["table_problem"]


def test_covered_object_is_rejected_before_any_grasp(tmp_path):
    bar = object_box(pose((0, 0, .49)), (.01, .06, .01))                # lying across the plug's top face
    frame_, vision = scene_frame(bar)
    trace = {}
    outcome = detect(frame_, "plug", table_settings(tmp_path, annotation=None), vision, ik(), trace=trace)
    assert outcome.reason == "no_candidate" and "物体被压住" in outcome.message
    stats = next(iter(trace["table"].values()))
    assert stats["covered"]["rejected"] and stats["checked"] == []


def test_fingertips_on_the_floor_take_the_offset_row(tmp_path):
    frame_, vision = scene_frame(floor=.53)                             # the plug rests on the floor
    s = table_settings(tmp_path, annotation=None, poses=[np.eye(4), np.eye(4)], scores=(.9, .84), offsets=[0, .02])
    outcome = detect(frame_, "plug", s, vision, ik())
    assert outcome.reason == "ok" and outcome.grasp_id == "t1"


def test_fingertips_below_the_fitted_belt_are_a_support_collision(tmp_path):
    frame_, vision = scene_frame(floor=.53)                             # the plug rests on the belt
    s = table_settings(tmp_path, annotation=None)                       # offset 0 only: tips 10 mm into it
    s.raw["grasp_collision"].update(support_clearance_m=.003, observed_tip_length_m=.03)
    trace = {}
    outcome = detect(frame_, "plug", s, vision, ik(), trace=trace)
    assert outcome.reason == "no_candidate" and "带面" in outcome.message
    stats = next(iter(trace["table"].values()))
    assert stats["rejected_by"] == {"GRASP_PATH_COLLISION:support": 1}
    assert stats["checked"] == []                       # rejected before the per-pixel budget
    assert abs(stats["support_plane"]["offset"] - .53) < .002


def test_grasps_into_the_belt_do_not_use_up_the_check_budget(tmp_path):
    frame_, vision = scene_frame(floor=.53)
    s = table_settings(tmp_path, annotation=None, poses=[np.eye(4), np.eye(4)], scores=(.9, .84), offsets=[0, .02])
    s.raw["grasp_collision"].update(support_clearance_m=.003, observed_tip_length_m=.03)
    s.grasp_tables["table_check_limit"] = 1             # t0 (tips into the belt) ranks first
    outcome = detect(frame_, "plug", s, vision, ik())
    assert outcome.reason == "ok" and outcome.grasp_id == "t1"


def test_neighbour_in_the_finger_path_explains_the_part(tmp_path):
    neighbour = object_box(pose((0, .03, .49)), (.06, .02, .04))
    frame_, vision = scene_frame(neighbour)
    outcome = detect(frame_, "plug", table_settings(tmp_path, annotation=None), vision, ik())
    assert outcome.reason == "no_candidate" and "手指" in outcome.message


def test_table_without_mesh_path_falls_back_to_discs(tmp_path):
    s = table_settings(tmp_path)
    del s.models["plug"]["mesh_path"]
    trace = {}
    outcome = detect(frame(), "plug", s, FakeVision(), ik(), trace=trace)
    assert outcome.reason == "ok" and outcome.grasp_id == "top" and "mesh_path" in trace["table_problem"]


def test_highest_object_wins_then_travel():
    low = ({"instance_id": "a"}, {"object_top_z_base_m": .40, "contact_z_base_m": .9, "joint_travel_score_deg": 1.0})
    high = ({"instance_id": "b"}, {"object_top_z_base_m": .45, "contact_z_base_m": .1, "joint_travel_score_deg": 50.0})
    disc = ({"instance_id": "c"}, {"contact_z_base_m": .44, "joint_travel_score_deg": 0.0})
    assert select_across_instances([low, high, disc])[0]["instance_id"] == "b"


def test_near_vertical_grasp_beats_a_higher_steep_one():
    # SJD run 133 (2026-12-17): the top object only had 39 deg neck grasps, a 16 mm lower one a 1 deg grasp;
    # the steep grasp folded r's wrist into its own base column on the lift.
    steep = ({"instance_id": "top"}, {"object_top_z_base_m": -.142, "contact_z_base_m": -.143,
                                      "joint_travel_score_deg": 5.0, "vertical_down_angle_deg": 39.1})
    level = ({"instance_id": "low"}, {"object_top_z_base_m": -.158, "contact_z_base_m": -.16,
                                      "joint_travel_score_deg": 9.0, "vertical_down_angle_deg": 1.0})
    assert select_across_instances([steep, level], preferred_down_angle_deg=20.0)[0]["instance_id"] == "low"
    assert select_across_instances([steep, level])[0]["instance_id"] == "top"     # no preference: top-down only


def test_preferred_tilt_keeps_top_down_among_near_vertical_and_falls_back_when_none_is():
    def cand(name, top, tilt):
        return ({"instance_id": name}, {"object_top_z_base_m": top, "contact_z_base_m": top,
                                        "joint_travel_score_deg": 1.0, "vertical_down_angle_deg": tilt})
    assert select_across_instances([cand("a", .40, 5.0), cand("b", .45, 20.0), cand("c", .50, 35.0)],
                                   preferred_down_angle_deg=20.0)[0]["instance_id"] == "b"
    assert select_across_instances([cand("a", .40, 25.0), cand("b", .45, 38.0), cand("c", .42, None)],
                                   preferred_down_angle_deg=20.0)[0]["instance_id"] == "b"


def motion_settings(value=None, **overrides):
    from test_arm_clearance import LAYOUT, config as motion_config
    value = value or settings()
    # The fake IK answers [1, 2, 3, 4, 5, 6] everywhere (J5 = 5 deg): no wrist margin unless a test asks for one.
    overrides.setdefault("wrist_singularity_margin_deg", 0.0)
    value.motion_plan = {**motion_config(**overrides), "layout": LAYOUT}
    value.profile["arm"] = "l"
    return value


def motion_frame():
    from test_arm_clearance import R_PARKED
    value = frame()
    value["arm_states"] = {"r": {"joint_degrees": R_PARKED, "age_sec": .1}}
    return value


def test_detect_returns_the_checked_transit_pose_and_clearance():
    outcome = detect(motion_frame(), "plug", motion_settings(), FakeVision(), ik())
    assert outcome.reason == "ok", outcome.message
    assert outcome.motion_checked is True and outcome.arm_clearance_m > .02
    assert np.isclose(outcome.transit_position_m[2], outcome.prepare_position_m[2] + .15)
    assert outcome.transit_joint_degrees == [1, 2, 3, 4, 5, 6] and "via transit" in outcome.message


def test_a_path_too_close_to_another_arm_rejects_the_candidate():
    outcome = detect(motion_frame(), "plug", motion_settings(minimum_clearance_m=5.0), FakeVision(), ik())
    assert outcome.reason == "no_candidate"
    assert "路径上" in outcome.message and "碰到" in outcome.message


def test_an_approach_through_the_wrist_singularity_rejects_the_candidate():
    # The fake IK keeps J5 at 5 deg along the whole approach, inside a 10 deg margin.
    outcome = detect(motion_frame(), "plug", motion_settings(wrist_singularity_margin_deg=10.0), FakeVision(), ik())
    assert outcome.reason == "no_candidate"
    assert "腕部奇异点" in outcome.message


def test_a_frame_without_arm_states_is_not_checked_and_says_so():
    outcome = detect(frame(), "plug", motion_settings(), FakeVision(), ik())
    assert outcome.reason == "ok" and outcome.motion_checked is False
    assert outcome.transit_joint_degrees == [0.0] * 6 and "NOT checked" in outcome.message


def test_table_screening_moves_past_a_grasp_whose_arm_path_collides(tmp_path):
    trace = {}
    frame_, vision = scene_frame()
    frame_["arm_states"] = {}
    value = motion_settings(table_settings(tmp_path), minimum_clearance_m=5.0)
    outcome = detect(frame_, "plug", value, vision, ik(), trace=trace)
    assert outcome.reason == "no_candidate"
    stats = next(iter(trace["table"].values()))
    assert any(key.startswith("ARM_PATH_COLLISION:") for key in stats["rejected_by"])
    assert "碰到" in outcome.message


# 2026-12-10 SJD r: two grasps in a row failed on the same plug; the pick tree now passes the failed objects'
# base positions so the next detection picks another one. FakeVision's object sits at base (0, 0, 0.5).
def test_an_object_near_an_avoid_point_is_skipped():
    outcome = detect(frame(), "plug", settings(), FakeVision(), ik(), avoid_positions_m=[[0.01, 0.0, 0.5]])
    assert outcome.reason == "no_candidate"
    assert "跳过" in outcome.message and "之前抓取失败" in outcome.message


def test_an_avoid_point_outside_the_radius_changes_nothing():
    trace = {}
    outcome = detect(frame(), "plug", settings(), FakeVision(), ik(), trace=trace,
                     avoid_positions_m=[[0.03, 0.0, 0.5]], avoid_radius_m=0.025)
    assert outcome.reason == "ok", outcome.message
    assert trace["rows"][0]["selection_status"] == "eligible"


def test_the_avoid_radius_is_inclusive_and_configurable():
    near = detect(frame(), "plug", settings(), FakeVision(), ik(), avoid_positions_m=[[0.05, 0.0, 0.5]],
                  avoid_radius_m=0.05)
    assert near.reason == "no_candidate"


def test_a_second_profile_reuses_the_first_ones_sweeps_and_ik_answers(tmp_path, monkeypatch):
    import pose6d_perception.table_screening as ts

    measured = []
    real = ts.measure_sweep
    monkeypatch.setattr(ts, "measure_sweep", lambda *args, **kwargs: measured.append(1) or real(*args, **kwargs))

    def run(order):
        s = table_settings(tmp_path, annotation=None)
        s.screening_profiles = {"order": order, "profiles": {
            "strict": {}, "relaxed": {"grasp_collision": {"minimum_cluster_pixels": 15}}}}
        calls = []
        port = DriverIkPort(lambda position, quaternion, seed: calls.append(1) or (False, 1, [], "no solution"))
        frame_, vision = scene_frame()
        trace = {}
        outcome = detect(frame_, "plug", s, vision, port, trace=trace)
        return outcome, trace, len(calls)

    measured.clear()
    one, _, one_ik = run(["strict"])
    one_sweeps = len(measured)
    measured.clear()
    two, trace, two_ik = run(["strict", "relaxed"])
    assert one.reason == two.reason == "no_candidate" and one_sweeps > 0 and one_ik > 0
    assert [row["profile"] for row in trace["screening"]] == ["strict", "relaxed"]
    assert len(measured) == one_sweeps and two_ik == one_ik      # the relaxed pass asked nothing new


def test_an_ok_result_carries_the_profiles_drop_pose():
    s = settings()
    s.profile["drop_joint_degrees"] = [-58.58, 27.72, 102.91, -4.16, 49.57, -11.98]
    outcome = detect(frame(), "plug", s, FakeVision(), ik())
    assert outcome.reason == "ok", outcome.message
    assert outcome.drop_joint_degrees == [-58.58, 27.72, 102.91, -4.16, 49.57, -11.98]


def test_without_a_drop_pose_the_result_field_is_empty():
    outcome = detect(frame(), "plug", settings(), FakeVision(), ik())
    assert outcome.reason == "ok" and outcome.drop_joint_degrees == []


# 2026-12-17 SJD r: plugs already in the drop bin were screened like belt plugs. FakeVision's object origin is at
# base (0, 0, 0.5).
def test_outside_workspace_is_none_inside_and_inclusive_on_the_bounds():
    from pose6d_perception.pipeline import outside_workspace
    pose = np.eye(4)
    pose[:3, 3] = [0.0, 0.08, 0.5]
    assert outside_workspace(pose, [[-1, -1, -1], [1, 0.08, 1]]) is None
    pose[1, 3] = 0.081
    assert outside_workspace(pose, [[-1, -1, -1], [1, 0.08, 1]]) == "x=0.000, y=0.081, z=0.500"


def test_an_object_outside_the_workspace_is_skipped_and_is_no_object():
    boxed = settings()
    boxed.profile["workspace_m"] = [[-1, -1, -1], [1, 1, 0.4]]     # origin z 0.5 is above the box
    trace = {}
    outcome = detect(frame(), "plug", boxed, FakeVision(), ik(), trace=trace)
    assert outcome.reason == "no_object" and outcome.instance_count == 0
    [row] = trace["rows"]
    assert row["selection_status"] == "unavailable"
    assert row["selection_reason"] == "OBJECT_OUTSIDE_WORKSPACE"
    assert row["grasp_block_reason"] == "物体原点在工作区外（x=0.000, y=0.000, z=0.500）"
    assert "工作区外" in outcome.message


class InstancesVision(FakeVision):
    """One segmentation instance per mask; results[i] is the pose of masks[i]."""

    def __init__(self, masks, results):
        super().__init__(instances={str(i): {"status": "ok", "mask": m} for i, m in enumerate(masks)},
                         results=results)

    def detect_and_segment(self, observation_id, rgb, deadline=None):
        self.segment_calls += 1
        return {f"{observation_id}:{i}": item for i, item in enumerate(self.instances.values())}

    def batch_register(self, request, object_id, model_sha256, deadline=None):
        return [{**r, "instance_id": sent["instance_id"]} for r, sent in zip(self.results, request["instances"])]


def columns_mask(u_from, u_to):
    """Mask of pixel columns u_from..u_to-1 (rows 15-24); at depth 0.5 base x = (u - 20) * 0.01."""
    mask = np.zeros((40, 40), np.uint8)
    mask[15:25, u_from:u_to] = 1
    return mask


def pose_result(x_m, within_group=12.0):
    """WAPR result with the object origin at base (x_m, 0, 0.5); within_group below 10 is unreliable."""
    pose = np.eye(4)
    pose[:3, 3] = [x_m, 0, .5]
    return {"instance_id": None, "status": "ok", "within_group": within_group, "score": 4.0,
            "pose_camera_object": pose.tolist()}


# Workspace ends at base x -0.1: the "bin" is x < -0.1.
X_FROM_MINUS_0_1 = [[-.1, -2, -2], [2, 2, 2]]


def test_an_unreliable_instance_is_judged_outside_by_its_depth_cloud():
    """2026-12-17: bin plugs without a reliable pose must not count as objects seen (belt empty)."""
    boxed = settings()
    boxed.profile["workspace_m"] = X_FROM_MINUS_0_1
    vision = InstancesVision([columns_mask(15, 25), columns_mask(0, 10)],
                             [pose_result(-.3), pose_result(0.0, within_group=2.0)])
    trace = {}
    outcome = detect(frame(), "plug", boxed, vision, ik(), trace=trace)
    assert outcome.reason == "no_object" and outcome.instance_count == 0, outcome.message
    reliable, unreliable = trace["rows"]
    assert reliable["selection_reason"] == unreliable["selection_reason"] == "OBJECT_OUTSIDE_WORKSPACE"
    assert reliable["grasp_block_reason"].startswith("物体原点在工作区外")
    assert unreliable["grasp_block_reason"] == "物体点云中位点在工作区外（x=-0.155, y=0.005, z=0.500）"
    assert unreliable["selection_status"] == "unavailable"
    assert unreliable["status"] == "ok" and unreliable["pose_reliable"] is False   # pose fields are kept


def test_an_unreliable_instance_inside_the_workspace_is_not_marked():
    boxed = settings()
    boxed.profile["workspace_m"] = X_FROM_MINUS_0_1
    vision = InstancesVision([columns_mask(15, 25)], [pose_result(0.0, within_group=2.0)])
    trace = {}
    outcome = detect(frame(), "plug", boxed, vision, ik(), trace=trace)
    assert outcome.reason == "no_candidate" and outcome.instance_count == 1
    [row] = trace["rows"]
    assert row["selection_reason"] == "WITHIN_GROUP_BELOW_THRESHOLD" and "grasp_block_reason" not in row


def test_outside_instances_are_not_counted_when_an_inside_one_fails_screening():
    boxed = settings()
    boxed.profile["workspace_m"] = X_FROM_MINUS_0_1
    boxed.models["plug"]["grasp_enabled"] = False
    vision = InstancesVision([columns_mask(15, 25), columns_mask(0, 10)], [pose_result(0.0), pose_result(-.3)])
    trace = {}
    outcome = detect(frame(), "plug", boxed, vision, ik(), trace=trace)
    assert outcome.reason == "no_candidate" and outcome.instance_count == 1
    assert [row["selection_reason"] for row in trace["rows"]] == ["GRASP_DISABLED_FOR_MODEL",
                                                                  "OBJECT_OUTSIDE_WORKSPACE"]


def test_outside_instances_are_not_counted_in_an_ok_outcome():
    boxed = settings()
    boxed.profile["workspace_m"] = X_FROM_MINUS_0_1
    vision = InstancesVision([columns_mask(15, 25), columns_mask(0, 10)],
                             [pose_result(0.0), pose_result(0.0, within_group=2.0)])
    outcome = detect(frame(), "plug", boxed, vision, ik())
    assert outcome.reason == "ok" and outcome.instance_count == 1


def test_depth_clouds_are_not_built_when_every_pose_is_reliable(monkeypatch):
    import pose6d_perception.pipeline as pl

    def refuse(obs):
        raise AssertionError("instance clouds built although every pose is reliable")

    monkeypatch.setattr(pl, "instance_clouds_base", refuse)
    assert detect(frame(), "plug", settings(), FakeVision(), ik()).reason == "ok"


# 2026-12-17 pick loop: the next detection runs at the transit pose holding the last object, but the arm will start
# the next pick from the drop pose, so the path check and the joint-travel scores start there.
def test_the_plan_starts_at_the_capture_joints_by_default():
    trace = {}
    outcome = detect(motion_frame(), "plug", motion_settings(), FakeVision(), ik(), trace=trace)
    assert outcome.reason == "ok", outcome.message
    assert trace["plan_start_joint_degrees"] == pytest.approx(np.rad2deg(motion_frame()["joint_positions_rad"]).tolist())


def test_a_given_plan_start_drives_the_plan_and_the_joint_travel():
    trace = {}
    outcome = detect(motion_frame(), "plug", motion_settings(), FakeVision(), ik(), trace=trace,
                     plan_start_joint_degrees=[1, 2, 3, 4, 5, 6])
    assert outcome.reason == "ok", outcome.message
    assert trace["plan_start_joint_degrees"] == [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    # The fake IK answers [1..6] everywhere: from that start no joint has to move.
    travels = [c["joint_travel_score_deg"] for cs in trace["candidates"].values() for c in cs]
    assert travels and all(t == pytest.approx(0.0) for t in travels)
    default = {}
    detect(motion_frame(), "plug", motion_settings(), FakeVision(), ik(), trace=default)
    assert all(c["joint_travel_score_deg"] > 0 for cs in default["candidates"].values() for c in cs)


# 2026-12-17 pick loop: the photo for the next pick is taken holding the last object; FakeVision's object sits at
# base (0, 0, 0.5) and the camera at base (0, 0, 1) looking down. With T_flange_tcp = I the pad centre is the
# flange origin, T_flange_color 0.45 m behind the flange puts it at base z 0.55 (5 cm from the object).
def _holding(behind_m):
    value = settings()
    value.T_flange_color = np.array([[1., 0, 0, 0], [0, 1., 0, 0], [0, 0, 1., -behind_m], [0, 0, 0, 1.]])
    return value


def test_the_held_object_is_skipped():
    trace = {}
    outcome = detect(frame(), "plug", _holding(0.45), FakeVision(), ik(), trace=trace, holding_object=True)
    assert outcome.reason == "no_candidate"
    assert trace["rows"][0]["selection_reason"] == "HELD_OBJECT"
    assert "夹爪正拿着" in outcome.message


def test_an_object_away_from_the_pads_is_kept_while_holding():
    trace = {}
    outcome = detect(frame(), "plug", _holding(0.30), FakeVision(), ik(), trace=trace, holding_object=True)
    assert outcome.reason == "ok", outcome.message
    assert trace["rows"][0]["selection_status"] == "eligible"


def test_not_holding_never_skips_the_object_at_the_pads():
    outcome = detect(frame(), "plug", _holding(0.45), FakeVision(), ik())
    assert outcome.reason == "ok", outcome.message


def test_holding_without_a_hand_eye_calibration_is_an_invalid_goal():
    outcome = detect(frame(), "plug", settings(), FakeVision(), ik(), holding_object=True)
    assert outcome.reason == "invalid_goal" and "T_flange_color" in outcome.message
