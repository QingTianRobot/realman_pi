from pathlib import Path

import pytest

from realman_camera_calibration.config import fixed_cameras, load_config, required_arms


CONFIG = Path(__file__).parents[4] / "config" / "ros" / "camera_calibration.yaml"


def test_project_calibration_config_has_wrist_and_fixed_inputs():
    config = load_config(CONFIG)
    assert list(config["cameras"]) == ["left", "middle", "right", "global"]
    assert required_arms(config) == ("l", "r")
    assert list(fixed_cameras(config)) == ["global"]
    global_camera = config["cameras"]["global"]
    assert global_camera["reference_arm"] == "l"
    assert global_camera["profile_switch"]["calibration_color_profile"] == "1920x1080x30"
    assert global_camera["profile_switch"]["production_color_profile"] == "640x480x30"
    assert global_camera["tf_write_back"] == {"file": "cameras_ros2.local.yaml", "key": "global_camera.tf"}
    assert config["board"]["square_length_m"] > 0
    assert config["board"]["type"] == "charuco"
    assert config["board"]["dictionary"] == "DICT_5X5_100"
    assert config["board"]["squares_x"] == 12
    assert config["board"]["squares_y"] == 9
    assert config["board"]["square_length_m"] == 0.015
    assert config["board"]["marker_length_m"] == 0.01125
    assert config["sampling"]["minimum_samples_per_arm"] == 30


def test_invalid_calibration_config_is_rejected(tmp_path):
    path = tmp_path / "invalid.yaml"
    path.write_text("cameras: {left: {image_topic: /image}}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="camera_info_topic"):
        load_config(path)


def _write_variant(tmp_path, old, new, name="variant.yaml"):
    source = CONFIG.read_text(encoding="utf-8")
    assert old in source
    path = tmp_path / name
    path.write_text(source.replace(old, new, 1), encoding="utf-8")
    return path


def test_two_wrist_cameras_cannot_share_an_arm(tmp_path):
    path = _write_variant(tmp_path, "arm_id: m", "arm_id: l")
    with pytest.raises(ValueError, match="at most one wrist input"):
        load_config(path)


def test_required_arms_must_include_the_left_reference(tmp_path):
    path = _write_variant(tmp_path, "required_arms: [l, r]", "required_arms: [m, r]")
    with pytest.raises(ValueError, match="include l"):
        load_config(path)


def test_all_three_arms_remain_supported(tmp_path):
    path = _write_variant(tmp_path, "required_arms: [l, r]", "required_arms: [l, m, r]")
    assert required_arms(load_config(path)) == ("l", "m", "r")


def test_fixed_camera_reference_must_be_a_required_arm(tmp_path):
    path = _write_variant(tmp_path, "    reference_arm: l\n", "    reference_arm: m\n")
    with pytest.raises(ValueError, match="reference_arm must be one of"):
        load_config(path)


def test_fixed_camera_profiles_are_validated(tmp_path):
    path = _write_variant(tmp_path, "calibration_color_profile: 1920x1080x30", "calibration_color_profile: 1080p")
    with pytest.raises(ValueError, match="WIDTHxHEIGHTxFPS"):
        load_config(path)


def test_fixed_camera_write_back_stays_in_the_config_directory(tmp_path):
    path = _write_variant(tmp_path, "file: cameras_ros2.local.yaml", "file: ../cameras_ros2.local.yaml")
    with pytest.raises(ValueError, match="inside the config/ros directory"):
        load_config(path)


def test_camera_ids_cannot_look_like_arms(tmp_path):
    path = _write_variant(tmp_path, "  global:\n    fixed: true", "  l:\n    fixed: true")
    with pytest.raises(ValueError, match="not l, m or r"):
        load_config(path)
