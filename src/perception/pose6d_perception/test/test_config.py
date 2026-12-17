import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
import yaml

from pose6d_perception.config import load_served_settings, load_settings, read_yaml

REPO_CONFIG = Path(__file__).resolve().parents[4] / "config"


# A 30 x 60 x 20 mm box in metres; the annotated top face is z = 0.01.
MESH = "".join(f"v {x} {y} {z}\n" for x in (-.015, .015) for y in (-.03, .03) for z in (-.01, .01)).encode()


def write_models(root: Path):
    mesh_dir = root / "eu_plug"
    mesh_dir.mkdir(parents=True)
    (mesh_dir / "mesh.obj").write_bytes(MESH)
    (mesh_dir / "grasps.json").write_text(json.dumps({
        "object_id": "eu_plug", "normal_convention": "outward_surface",
        "grasps": [{"grasp_id": "top", "status": "reliable", "contact_region": {
            "center_obj": [0, 0, .01], "normal_obj": [0, 0, 1], "tangent_ref_obj": [1, 0, 0], "radius_m": .004}}]}))
    return hashlib.sha256(MESH).hexdigest()


def config_tree(tmp_path, *, calibration=None, mutate=None):
    root = tmp_path / "config"
    (root / "ros").mkdir(parents=True)
    for name in ("pose6d_perception.yaml", "realman_coordinates.yaml", "three_robots.yaml"):
        (root / "ros" / name).write_text((REPO_CONFIG / "ros" / name).read_text())
    extrinsics = yaml.safe_load((REPO_CONFIG / "ros/camera_extrinsics.yaml").read_text())
    # A robot host keeps its real calibration in this file; start every test from none.
    for key in ("calibration_id", "camera_serial", "intrinsics_sha256", "result_file", "T_flange_color"):
        for name in ("right_wrist", "left_wrist"):
            extrinsics["calibrations"][name][key] = None
    if calibration:
        extrinsics["calibrations"]["right_wrist"].update(calibration)
    (root / "ros/camera_extrinsics.yaml").write_text(yaml.safe_dump(extrinsics))
    settings = yaml.safe_load((root / "ros/pose6d_perception.yaml").read_text())
    settings["models"] = {"eu_plug": {"label": "plug", "mesh_dir": "eu_plug", "mesh_file": "mesh.obj",
                                      "annotation_file": "grasps.json", "grasp_enabled": True}}
    settings["default_object_id"] = "eu_plug"
    if mutate:
        mutate(settings)
    (root / "ros/pose6d_perception.yaml").write_text(yaml.safe_dump(settings))
    models = tmp_path / "models"
    digest = write_models(models)
    return root, models, digest


def test_repo_config_has_the_documented_sections():
    settings = read_yaml(REPO_CONFIG / "ros/pose6d_perception.yaml")
    for key in ("default_profile", "profiles", "capture", "vision", "wapr_reliability", "grasp_selection",
                "grasp_collision", "gripper", "grasp_target", "ik", "models", "default_object_id", "grasp_tables",
                "screening_profiles", "nudge"):
        assert key in settings, key
    assert settings["grasp_target"]["tool_name"] == "tcpgrip"
    robots = read_yaml(REPO_CONFIG / "ros/realman_coordinates.yaml")["robots"]
    # Pad centre at flange +0.200 m since the reworked gripper (2026-12-16); r 0.195 since 2026-12-17.
    tcp_length = {"l": 0.2, "m": 0.2, "r": 0.195}
    for arm, robot in robots.items():
        assert robot["default_tool"] == "tcpgrip", arm
        assert robot["tools"]["tcpgrip"]["pose"]["xyz_m"] == [0.0, 0.0, tcp_length[arm]], arm
        assert "tcpsuck" not in robot["tools"], arm


def test_loads_models_profile_and_tool(tmp_path):
    root, models, digest = config_tree(tmp_path)
    settings = load_settings(root, model_root=models)
    assert settings.profile["name"] == "right_wrist" and settings.profile["arm"] == "r"
    assert settings.models["eu_plug"]["model_sha256"] == digest
    assert settings.models["eu_plug"]["annotation"]["grasps"][0]["grasp_id"] == "top"
    assert settings.tool_name == "tcpgrip"
    assert np.allclose(settings.T_flange_tcp[:3, 3], [0, 0, .195])   # r tcpgrip (2026-12-17)
    assert settings.models["eu_plug"]["vertices_obj"].shape == (8, 3)
    assert settings.gripper["closing_axis"] == "y"
    assert np.asarray(settings.profile["workspace_m"]).shape == (2, 3)
    minimum, maximum = settings.joint_limits_degrees
    assert len(minimum) == len(maximum) == 6 and all(a < b for a, b in zip(minimum, maximum))
    tcp_z = settings.T_flange_tcp[2][3]
    assert settings.nudge["enabled"] is True and settings.tip_below_tcp_m == pytest.approx(0.03)
    # Flange to fingertips follows each arm's tool: TCP z + tip_beyond_tcp_m.
    assert settings.motion_plan["gripper"]["length_by_arm_m"] == pytest.approx({"l": .23, "m": .23, "r": tcp_z + .03})


def test_gripper_length_follows_a_recalibrated_tool(tmp_path):
    root, models, _ = config_tree(tmp_path)
    path = root / "ros/realman_coordinates.yaml"
    coordinates = read_yaml(path)
    coordinates["robots"]["r"]["tools"]["tcpgrip"]["pose"]["xyz_m"] = [0.0, 0.0, 0.215]
    path.write_text(yaml.safe_dump(coordinates))
    settings = load_settings(root, model_root=models)
    assert settings.motion_plan["gripper"]["length_by_arm_m"]["r"] == pytest.approx(.245)
    assert settings.tip_below_tcp_m == pytest.approx(.03)


def test_a_fixed_gripper_length_is_refused_at_load(tmp_path):
    root, models, _ = config_tree(tmp_path, mutate=lambda s: s["motion_plan"]["gripper"].update(length_m=0.261))
    with pytest.raises(ValueError, match="tip_beyond_tcp_m"):
        load_settings(root, model_root=models)


def test_nudge_with_jaws_closing_along_x_is_refused_at_load(tmp_path):
    root, models, _ = config_tree(tmp_path, mutate=lambda s: s["gripper"].update(closing_axis="x"))
    with pytest.raises(ValueError, match="closing_axis"):
        load_settings(root, model_root=models)


def test_served_settings_cover_both_wrists_and_share_models(tmp_path):
    root, models, _ = config_tree(tmp_path)
    served = load_served_settings(root, model_root=models)
    assert list(served) == ["r", "l"]
    assert served["l"].profile["name"] == "left_wrist" and served["l"].profile["base_frame"] == "l/base_link"
    assert served["l"].models is served["r"].models
    assert "left_wrist" in served["l"].calibration_problem
    # Each arm screens against its own box (the conveyors sit on opposite sides).
    assert served["l"].profile["workspace_m"] != served["r"].profile["workspace_m"]


def test_without_served_profiles_only_the_default_is_served(tmp_path):
    root, models, _ = config_tree(tmp_path, mutate=lambda s: s.pop("served_profiles"))
    assert list(load_served_settings(root, model_root=models)) == ["r"]


def test_served_profiles_put_default_first(tmp_path):
    root, models, _ = config_tree(tmp_path, mutate=lambda s: s.update(served_profiles=["left_wrist", "right_wrist"]))
    assert list(load_served_settings(root, model_root=models)) == ["r", "l"]


@pytest.mark.parametrize("served, message", [
    (["left_wrist"], "must include default_profile"),
    (["right_wrist", "right_wrist"], "twice"),
    (["right_wrist", "nope"], "nope is not in profiles"),
    ([], "non-empty"),
])
def test_invalid_served_profiles_are_rejected(tmp_path, served, message):
    root, models, _ = config_tree(tmp_path, mutate=lambda s: s.update(served_profiles=served))
    with pytest.raises(ValueError, match=message):
        load_served_settings(root, model_root=models)


def test_two_profiles_on_one_arm_are_rejected(tmp_path):
    def mutate(settings):
        settings["profiles"]["left_wrist"]["arm"] = "r"
    root, models, _ = config_tree(tmp_path, mutate=mutate)
    with pytest.raises(ValueError, match="one arm"):
        load_served_settings(root, model_root=models)


def test_null_extrinsics_load_but_report_the_problem(tmp_path):
    root, models, _ = config_tree(tmp_path)
    settings = load_settings(root, model_root=models)
    assert settings.T_flange_color is None
    assert "calibration_id" in settings.calibration_problem


def test_complete_extrinsics_are_accepted(tmp_path):
    root, models, _ = config_tree(tmp_path, calibration={
        "calibration_id": "cal-1", "intrinsics_sha256": "abc", "result_file": "x.json",
        "T_flange_color": np.eye(4).tolist()})
    settings = load_settings(root, model_root=models)
    assert settings.calibration_problem is None
    assert np.allclose(settings.T_flange_color, np.eye(4))


@pytest.mark.parametrize("mutate, message", [
    (lambda s: s.update(default_object_id="missing"), "default_object_id"),
    (lambda s: s["grasp_target"].update(tool_name="nope"), "tool"),
    (lambda s: s["gripper"].update(closing_axis="z"), "closing_axis"),
    (lambda s: s["gripper"].update(max_opening_m=0), "max_opening_m"),
    (lambda s: s["models"]["eu_plug"].update(mesh_scale_to_m=0.001), "bounding box"),
    (lambda s: s["ik"].update(joint_limits_degrees=[[0] * 6, [0] * 6]), "joint_limits_degrees"),
    (lambda s: s["vision"].update(max_detections=0), "max_detections"),
    (lambda s: s["profiles"]["right_wrist"].pop("workspace_m"), "right_wrist workspace_m"),
    (lambda s: s["profiles"]["right_wrist"].update(workspace_m=[[0, 0, 0], [0, 1, 1]]), "min < max"),
    (lambda s: s["grasp_target"].update(workspace_m=[[-1, -1, -1], [1, 1, 1]]), "moved to profiles"),
])
def test_invalid_settings_are_rejected(tmp_path, mutate, message):
    root, models, _ = config_tree(tmp_path, mutate=mutate)
    with pytest.raises(ValueError, match=message):
        load_settings(root, model_root=models)


def test_annotation_identity_must_match(tmp_path):
    root, models, _ = config_tree(tmp_path)
    (models / "eu_plug/grasps.json").write_text(json.dumps({"object_id": "other", "normal_convention": "outward_surface"}))
    with pytest.raises(ValueError, match="annotation"):
        load_settings(root, model_root=models)


from pose6d_grasp_tables.fixtures import box_obj
from pose6d_grasp_tables.table import mesh_sha256 as table_mesh_sha256, write_json


def write_uploaded(models: Path, object_id="cube", record=None):
    directory = models / object_id
    directory.mkdir(parents=True)
    (directory / "mesh.obj").write_text(box_obj(40, 40, 40))
    write_json(directory / "model.json", record or {
        "object_id": object_id, "label": "方块", "mesh_file": "mesh.obj", "mesh_scale_to_m": 0.001,
        "mesh_sha256": table_mesh_sha256(directory / "mesh.obj")})
    return directory


def test_uploaded_models_are_registered_next_to_configured_ones(tmp_path):
    root, models, _ = config_tree(tmp_path)
    directory = write_uploaded(models)
    settings = load_settings(root, model_root=models)
    cube = settings.models["cube"]
    assert cube["label"] == "方块" and cube["annotation"] is None and cube["grasp_enabled"] is True
    assert np.allclose(np.ptp(cube["vertices_obj"], axis=0), .04)
    assert cube["table_dir"] == directory / "enabled"
    assert settings.models["eu_plug"]["table_dir"] == models / "eu_plug" / "enabled"


def test_config_entry_wins_over_an_uploaded_model_with_the_same_id(tmp_path):
    root, models, _ = config_tree(tmp_path)
    write_json(models / "eu_plug" / "model.json", {"object_id": "eu_plug", "label": "上传", "mesh_file": "mesh.obj",
                                                   "mesh_scale_to_m": 1.0, "mesh_sha256": "0" * 64})
    assert load_settings(root, model_root=models).models["eu_plug"]["label"] == "plug"


def test_a_broken_upload_is_skipped(tmp_path):
    root, models, _ = config_tree(tmp_path)
    directory = models / "broken"
    directory.mkdir()
    (directory / "model.json").write_text("{")
    assert "broken" not in load_settings(root, model_root=models).models


def test_grasp_tables_section_is_validated(tmp_path):
    root, models, _ = config_tree(tmp_path)
    assert load_settings(root, model_root=models).grasp_tables == {"table_check_limit": 60, "min_width_m": 0.008}   # repo config
    for index, bad in enumerate(({"table_check_limit": 0}, {"table_check_limit": 1.5}, {"n_samples": -1})):
        root2, models2, _ = config_tree(tmp_path / f"case{index}",
                                        mutate=lambda s, bad=bad: s["grasp_tables"].update(bad))
        with pytest.raises(ValueError, match="grasp_tables"):
            load_settings(root2, model_root=models2)


def test_uploaded_model_with_nan_vertex_is_skipped(tmp_path):
    """An uploaded model whose OBJ has a non-finite vertex must be silently skipped, not kill the node."""
    root, models, _ = config_tree(tmp_path)
    directory = models / "nan_object"
    directory.mkdir()
    # An OBJ with an unused v nan nan nan (read_obj_vertices raises on non-finite data)
    (directory / "mesh.obj").write_text("v 0 0 0\nv 0.05 0 0\nv 0 0.05 0\nv nan nan nan\nf 1 2 3\n")
    write_json(directory / "model.json", {
        "object_id": "nan_object", "label": "坏网格", "mesh_file": "mesh.obj",
        "mesh_scale_to_m": 1.0, "mesh_sha256": "0" * 64})
    settings = load_settings(root, model_root=models)
    # nan_object must have been skipped (not in models)
    assert "nan_object" not in settings.models
    # Other models are unaffected
    assert "eu_plug" in settings.models


def test_uploaded_model_mesh_scale_to_m_is_stored(tmp_path):
    """Models loaded by _models must carry mesh_scale_to_m so the TableCache scale check can compare it."""
    root, models, _ = config_tree(tmp_path)
    write_uploaded(models, object_id="thing", record={
        "object_id": "thing", "label": "物体", "mesh_file": "mesh.obj",
        "mesh_scale_to_m": 0.001, "mesh_sha256": "0" * 64})
    # Also write a valid mesh.obj for the upload
    (models / "thing" / "mesh.obj").write_text(box_obj(40, 40, 40))
    settings = load_settings(root, model_root=models)
    assert settings.models["thing"]["mesh_scale_to_m"] == 0.001
    # Configured models carry scale too (eu_plug has no explicit scale in config_tree → defaults to 1.0)
    assert settings.models["eu_plug"]["mesh_scale_to_m"] == pytest.approx(1.0)


def test_clutter_keys_wrist_boxes_bin_and_mesh_path(tmp_path):
    def mutate(raw):
        raw["gripper"]["wrist_boxes"] = [{"name": "wrist", "center_m": [0, 0, -.28], "size_m": [.17, .17, .08]}]
        raw["profiles"]["right_wrist"]["bin"] = {"pose_base": {"x": .4, "y": 0, "z": -.1, "yaw_deg": 0},
                                                 "inner_size_m": [.3, .2, .15], "wall_thickness_m": .01}
    root, models, _ = config_tree(tmp_path, mutate=mutate)
    settings = load_settings(root, models)
    assert settings.gripper["wrist_boxes"][0]["size_m"] == [.17, .17, .08]
    assert settings.profile["bin"]["margin_m"] == .01
    assert settings.raw["grasp_collision"]["cover_minimum_pixels"] == 30
    assert all(model["mesh_path"].is_file() for model in settings.models.values())


@pytest.mark.parametrize("mutate, message", [
    (lambda raw: raw["gripper"].update(wrist_boxes=[{"name": "w", "center_m": [0, 0], "size_m": [1, 1, 1]}]),
     "wrist_boxes"),
    (lambda raw: raw["profiles"]["right_wrist"].update(bin={"inner_size_m": [1, 1, 1]}), "bin.pose_base"),
    (lambda raw: raw["grasp_collision"].update(cover_minimum_pixels=0), "cover_minimum_pixels"),
])
def test_bad_clutter_config_fails_at_start(tmp_path, mutate, message):
    root, models, _ = config_tree(tmp_path, mutate=mutate)
    with pytest.raises(ValueError, match=message):
        load_settings(root, models)


def test_screening_profiles_load_into_settings(tmp_path):
    root, models, _ = config_tree(tmp_path, mutate=lambda raw: raw.update(screening_profiles={
        "order": ["strict", "relaxed"],
        "profiles": {"strict": {}, "relaxed": {"grasp_collision": {"minimum_cluster_pixels": 15}}}}))
    settings = load_settings(root, model_root=models)
    assert settings.screening_profiles["order"] == ["strict", "relaxed"]


def test_a_never_relaxed_key_in_a_profile_fails_loading(tmp_path):
    root, models, _ = config_tree(tmp_path, mutate=lambda raw: raw.update(screening_profiles={
        "order": ["bad"], "profiles": {"bad": {"grasp_collision": {"support_clearance_m": 0.0}}}}))
    with pytest.raises(ValueError, match="never relaxed"):
        load_settings(root, model_root=models)


DROP = [-58.58, 27.72, 102.91, -4.16, 49.57, -11.98]


def test_the_right_wrist_drop_pose_is_loaded(tmp_path):
    root, models, _ = config_tree(tmp_path)
    settings = load_settings(root, model_root=models)
    assert settings.profile["drop_joint_degrees"] == DROP


def test_a_profile_without_a_drop_pose_loads_none(tmp_path):
    root, models, _ = config_tree(tmp_path, mutate=lambda s: s["profiles"]["right_wrist"].pop("drop_joint_degrees"))
    assert load_settings(root, model_root=models).profile["drop_joint_degrees"] is None


@pytest.mark.parametrize("value, message", [
    (DROP[:5], "six finite"),
    (DROP[:5] + [float("nan")], "six finite"),
    (DROP[:1] + [200.0] + DROP[2:], "outside ik.joint_limits_degrees"),
    ("home", "six finite"),
])
def test_an_invalid_drop_pose_is_rejected(tmp_path, value, message):
    root, models, _ = config_tree(tmp_path,
                                  mutate=lambda s: s["profiles"]["right_wrist"].update(drop_joint_degrees=value))
    with pytest.raises(ValueError, match=message):
        load_settings(root, model_root=models)


def test_the_right_wrist_workspace_ends_at_the_rail():
    """2026-12-17 SJD r: belt at y < 0.07, rail 0.07-0.09, drop bin beyond; y max at the rail centre keeps bin plugs
    out (with the object-origin check)."""
    settings = read_yaml(REPO_CONFIG / "ros/pose6d_perception.yaml")
    assert settings["profiles"]["right_wrist"]["workspace_m"] == [[-0.498187, -0.33, -0.21],
                                                                   [0.167103, 0.08, 0.359098]]
