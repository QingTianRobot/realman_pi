"""Configuration loading kept independent from ROS for easy unit testing."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import yaml


ARM_IDS = ("l", "m", "r")
# The left arm is the relative-pose reference and the fixed anchor of the layout write-back.
REFERENCE_ARM = "l"
_PROFILE_PATTERN = re.compile(r"^\d+x\d+x\d+$")


def _non_empty_string(mapping: dict[str, Any], key: str, owner: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{owner} requires a non-empty {key}")
    return value


def is_fixed_camera(camera: dict[str, Any]) -> bool:
    """Return whether a camera is a fixed (eye-to-hand) input rather than an arm's wrist camera."""

    return bool(camera.get("fixed", False))


def arm_cameras(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return the wrist (eye-in-hand) cameras keyed by camera id."""

    return {key: camera for key, camera in config["cameras"].items() if not is_fixed_camera(camera)}


def fixed_cameras(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return the fixed (eye-to-hand) cameras keyed by camera id."""

    return {key: camera for key, camera in config["cameras"].items() if is_fixed_camera(camera)}


def required_arms(config: dict[str, Any]) -> tuple[str, ...]:
    """Return the arms every capture batch and solve must include, in configured order."""

    return tuple(str(arm) for arm in config["sampling"]["required_arms"])


def _validate_profile_switch(camera_id: str, switch: Any) -> None:
    owner = f"cameras.{camera_id}.profile_switch"
    if not isinstance(switch, dict):
        raise ValueError(f"{owner} must be a mapping")
    _non_empty_string(switch, "parameter_node", owner)
    for key in ("calibration_color_profile", "production_color_profile"):
        if not _PROFILE_PATTERN.fullmatch(str(switch.get(key, ""))):
            raise ValueError(f"{owner}.{key} must look like WIDTHxHEIGHTxFPS")
    if float(switch.get("idle_restore_sec", 0.0)) <= 0.0:
        raise ValueError(f"{owner}.idle_restore_sec must be positive")
    if float(switch.get("settle_timeout_sec", 0.0)) <= 0.0:
        raise ValueError(f"{owner}.settle_timeout_sec must be positive")


def _validate_tf_write_back(camera_id: str, write_back: Any) -> None:
    owner = f"cameras.{camera_id}.tf_write_back"
    if not isinstance(write_back, dict):
        raise ValueError(f"{owner} must be a mapping")
    file_name = _non_empty_string(write_back, "file", owner)
    if Path(file_name).name != file_name:
        raise ValueError(f"{owner}.file must be a file name inside the config/ros directory")
    key = _non_empty_string(write_back, "key", owner)
    if not all(part for part in key.split(".")):
        raise ValueError(f"{owner}.key must be a dotted mapping path")


def _validate_cameras(config: dict[str, Any]) -> dict[str, Any]:
    """Validate the camera inputs: at most one wrist camera per arm plus optional fixed cameras."""

    cameras = config.get("cameras")
    if not isinstance(cameras, dict) or not cameras:
        raise ValueError("camera calibration config must define at least one camera")
    camera_arm_ids: list[str] = []
    for camera_id, camera in cameras.items():
        if not isinstance(camera, dict):
            raise ValueError(f"camera '{camera_id}' must be a mapping")
        if camera_id in ARM_IDS or not re.fullmatch(r"[a-z][a-z0-9_]*", str(camera_id)):
            # Sample ids are '<arm or camera id>-<index>-<batch>'; a camera id must never read as an arm.
            raise ValueError(f"camera id '{camera_id}' must be lowercase snake_case and not l, m or r")
        for key in ("image_topic", "camera_info_topic"):
            _non_empty_string(camera, key, f"camera '{camera_id}'")
        if is_fixed_camera(camera):
            if "arm_id" in camera:
                raise ValueError(f"fixed camera '{camera_id}' must not set arm_id")
            if camera.get("reference_arm") not in ARM_IDS:
                raise ValueError(f"fixed camera '{camera_id}' reference_arm must be l, m or r")
            if int(camera.get("minimum_samples", 0)) < 1:
                raise ValueError(f"fixed camera '{camera_id}' minimum_samples must be at least 1")
            for key in ("link_frame", "optical_frame"):
                _non_empty_string(camera, key, f"fixed camera '{camera_id}'")
            if "profile_switch" in camera:
                _validate_profile_switch(camera_id, camera["profile_switch"])
            if "tf_write_back" in camera:
                _validate_tf_write_back(camera_id, camera["tf_write_back"])
            continue
        arm_id = camera.get("arm_id")
        if arm_id not in ARM_IDS:
            raise ValueError(f"camera '{camera_id}' arm_id must be l, m or r")
        camera_arm_ids.append(arm_id)
    if len(camera_arm_ids) != len(set(camera_arm_ids)):
        raise ValueError("cameras must map at most one wrist input to each arm")

    return cameras


def _validate_board(config: dict[str, Any]) -> None:
    """Validate the ChArUco board geometry."""

    board = config.get("board", {})
    if not isinstance(board, dict):
        raise ValueError("board must be a mapping")
    if board.get("type") != "charuco":
        raise ValueError("board.type must be charuco")
    if not isinstance(board.get("dictionary"), str):
        raise ValueError("board.dictionary must be a string")
    for key in ("squares_x", "squares_y"):
        if int(board.get(key, 0)) < 2:
            raise ValueError(f"board.{key} must be at least 2")
    for key in ("square_length_m", "marker_length_m"):
        if float(board.get(key, 0.0)) <= 0.0:
            raise ValueError(f"board.{key} must be positive")
    if float(board["marker_length_m"]) >= float(board["square_length_m"]):
        raise ValueError("board.marker_length_m must be smaller than square_length_m")


def _validate_robots(config: dict[str, Any], cameras: dict[str, Any]) -> None:
    """Validate per-arm frames and that each arm names its own wrist camera."""

    robots = config.get("robots")
    if not isinstance(robots, dict) or not robots or not set(robots) <= set(ARM_IDS):
        raise ValueError("robots must be a mapping keyed by l, m and/or r")
    for arm, robot in robots.items():
        if not isinstance(robot, dict):
            raise ValueError(f"robots.{arm} must be a mapping")
        for key in ("camera_id", "base_frame", "end_effector_frame"):
            _non_empty_string(robot, key, f"robots.{arm}")
        camera = cameras.get(robot["camera_id"])
        if camera is None or is_fixed_camera(camera) or camera.get("arm_id") != arm:
            raise ValueError(f"robots.{arm}.camera_id must name the wrist camera whose arm_id is {arm}")


def _validate_sampling(config: dict[str, Any]) -> None:
    """Validate the arm subset, capture timing and sample-count limits."""

    sampling = config.get("sampling", {})
    if not isinstance(sampling, dict):
        raise ValueError("sampling must be a mapping")
    arms = sampling.setdefault("required_arms", list(ARM_IDS))
    if (
        not isinstance(arms, list)
        or not arms
        or len(arms) != len(set(arms))
        or not set(arms) <= set(ARM_IDS)
        or REFERENCE_ARM not in arms
    ):
        raise ValueError("sampling.required_arms must be distinct arms from l, m, r and include l")
    robots = config.get("robots", {})
    for arm in arms:
        if arm not in robots:
            raise ValueError(f"sampling.required_arms includes {arm} but robots.{arm} is not configured")
    for key in (
        "maximum_message_age_sec",
        "maximum_inter_camera_skew_sec",
        "maximum_timestamp_delay_sec",
        "tf_timeout_sec",
    ):
        if float(sampling.get(key, 0.0)) <= 0.0:
            raise ValueError(f"sampling.{key} must be positive")
    if int(sampling.get("minimum_samples_per_arm", 0)) < 3:
        raise ValueError("sampling.minimum_samples_per_arm must be at least 3")
    for camera_id, camera in fixed_cameras(config).items():
        if camera["reference_arm"] not in arms:
            raise ValueError(f"fixed camera '{camera_id}' reference_arm must be one of sampling.required_arms")


def _validate_solver(config: dict[str, Any]) -> None:
    """Validate the hand-eye solver method and residual limits."""

    solver = config.get("solver", {})
    if not isinstance(solver, dict):
        raise ValueError("solver must be a mapping")
    if not isinstance(solver.get("hand_eye_method"), str) or not solver["hand_eye_method"]:
        raise ValueError("solver.hand_eye_method must be a non-empty string")
    for key in ("maximum_hand_eye_residual", "maximum_relative_translation_spread_m", "maximum_relative_rotation_spread_rad"):
        if float(solver.get(key, 0.0)) <= 0.0:
            raise ValueError(f"solver.{key} must be positive")


def load_config(path: str | Path) -> dict[str, Any]:
    """Load and validate the small, project-owned calibration YAML contract."""

    config_path = Path(path)
    with config_path.open(encoding="utf-8") as stream:
        config = yaml.safe_load(stream) or {}
    if not isinstance(config, dict):
        raise ValueError("camera calibration config must contain a YAML mapping")

    cameras = _validate_cameras(config)
    _validate_board(config)
    _validate_robots(config, cameras)
    _validate_sampling(config)
    _validate_solver(config)
    return config
