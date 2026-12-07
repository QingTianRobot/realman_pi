import numpy as np
import yaml

from realman_camera_calibration.calibration_math import rpy_transform, transform_matrix
from realman_camera_calibration.camera_tf_update import camera_link_world_values, update_camera_tf_file


def test_link_pose_composes_world_base_optical_and_driver_extrinsics():
    world_to_base = rpy_transform(0.0, 0.0, 0.3, [-1.0, 0.2, 0.0])
    base_to_optical = rpy_transform(-2.0, 0.1, 1.2, [0.4, -0.3, 0.8])
    link_to_optical = rpy_transform(-1.5708, 0.0, -1.5708, [0.0, 0.015, 0.0])
    values = camera_link_world_values(world_to_base, base_to_optical, link_to_optical)
    rebuilt = rpy_transform(values["roll"], values["pitch"], values["yaw"], [values["x"], values["y"], values["z"]])
    assert np.allclose(rebuilt @ link_to_optical, world_to_base @ base_to_optical, atol=1.0e-9)


def _values():
    return {"x": 0.1, "y": -0.2, "z": 1.3, "roll": -2.0, "pitch": 0.05, "yaw": 1.5}


def test_write_back_keeps_other_keys_and_leading_comments(tmp_path):
    path = tmp_path / "cameras_ros2.local.yaml"
    path.write_text(
        "# site override\n"
        "wrist_cameras:\n  devices:\n    left:\n      serial: \"CV2T66100096\"\n"
        "global_camera:\n  serial_no: \"262322074840\"\n",
        encoding="utf-8",
    )
    backup = update_camera_tf_file(
        path, "global_camera.tf", _values(), parent_frame="world", child_frame="d435_link", note="from session-x"
    )
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    assert text.startswith("# site override\n# camera_calibration: from session-x\n")
    assert data["wrist_cameras"]["devices"]["left"]["serial"] == "CV2T66100096"
    assert data["global_camera"]["serial_no"] == "262322074840"  # still a string, not an int
    assert data["global_camera"]["tf"] == {"parent_frame": "world", "child_frame": "d435_link", **_values()}
    assert backup is not None and "serial_no" in backup.read_text(encoding="utf-8")

    update_camera_tf_file(path, "global_camera.tf", _values(), parent_frame="world", child_frame="d435_link", note="again")
    assert path.read_text(encoding="utf-8").count("# camera_calibration:") == 1


def test_write_back_creates_a_missing_file(tmp_path):
    path = tmp_path / "cameras_ros2.local.yaml"
    assert update_camera_tf_file(path, "global_camera.tf", _values(), parent_frame="world", child_frame="d435_link") is None
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["global_camera"]["tf"]["z"] == 1.3


def test_write_back_rejects_non_finite_values(tmp_path):
    bad = _values() | {"x": float("nan")}
    try:
        update_camera_tf_file(tmp_path / "f.yaml", "global_camera.tf", bad, parent_frame="world", child_frame="d435_link")
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_identity_extrinsics_give_the_optical_pose():
    values = camera_link_world_values(np.eye(4), transform_matrix(np.eye(3), [1.0, 2.0, 3.0]), np.eye(4))
    assert (values["x"], values["y"], values["z"]) == (1.0, 2.0, 3.0)


def test_update_keeps_file_mode(tmp_path):
    import os, stat
    target = tmp_path / "cameras_ros2.local.yaml"
    target.write_text("global_camera:\n  serial_no: '1'\n", encoding="utf-8")
    os.chmod(target, 0o664)
    values = {"x": 0.0, "y": 0.0, "z": 1.0, "roll": 0.0, "pitch": 0.0, "yaw": 0.0}
    update_camera_tf_file(target, "global_camera.tf", values, parent_frame="world", child_frame="d435_link")
    assert stat.S_IMODE(target.stat().st_mode) == 0o664
    assert stat.S_IMODE((tmp_path / "cameras_ros2.local.yaml.bak").stat().st_mode) == 0o664
    assert not list(tmp_path.glob(".*.tmp"))
