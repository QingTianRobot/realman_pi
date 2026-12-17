"""Load config/ros/pose6d_perception.yaml and everything it points at, and fail fast on bad values."""

import dataclasses
from dataclasses import dataclass
import hashlib
import json
import logging
import math
import os
from pathlib import Path

import numpy as np
import yaml

from .bin_check import validate_bin_config
from .frames import from_pose, transform
from .grasp_screening import validate_gripper_config, validate_grasp_selection_config
from .arm_clearance import validate_motion_plan_config
from .nudge import validate_nudge_config
from .object_render import validate_clutter_config
from .profiles import validate_screening_profiles
from pose6d_grasp_tables.generator import GeneratorParams
from pose6d_grasp_tables.table import read_model

CALIBRATION_KEYS = ("calibration_id", "intrinsics_sha256", "T_flange_color")


def default_config_root() -> Path:
    if os.environ.get("REALMAN_CONFIG_ROOT"):
        return Path(os.environ["REALMAN_CONFIG_ROOT"])
    source = Path(__file__).resolve().parents[4] / "config"
    if source.is_dir():
        return source
    from ament_index_python.packages import get_package_share_directory
    return Path(get_package_share_directory("pose6d_perception")) / "config"


def _merge(base, override):
    result = dict(base)
    for key, value in override.items():
        result[key] = _merge(result[key], value) if isinstance(value, dict) and isinstance(result.get(key), dict) else value
    return result


def read_yaml(path) -> dict:
    path = Path(path)
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected mapping: {path}")
    local = path.with_suffix(".local.yaml")
    if local.is_file():
        override = yaml.safe_load(local.read_text(encoding="utf-8")) or {}
        if not isinstance(override, dict):
            raise ValueError(f"expected mapping: {local}")
        value = _merge(value, override)
    return value


@dataclass(frozen=True)
class Settings:
    raw: dict
    profile: dict
    calibration: dict
    calibration_problem: str | None
    T_flange_color: np.ndarray | None
    models: dict
    default_object_id: str
    tool_name: str
    T_flange_tcp: np.ndarray
    selection: dict
    gripper: dict
    joint_limits_degrees: tuple
    grasp_tables: dict
    # Validated ``motion_plan`` section plus its parsed ``layout`` (three_robots.yaml); None when not configured.
    motion_plan: dict | None = None
    # Validated screening_profiles section: {"order": [str, ...], "profiles": {name: overrides}}.
    screening_profiles: dict = dataclasses.field(
        default_factory=lambda: {"order": ["strict"], "profiles": {"strict": {}}})
    # Validated nudge section; {"enabled": False} when the section is absent.
    nudge: dict = dataclasses.field(default_factory=lambda: {"enabled": False})
    # Flange-to-fingertip length minus flange-to-TCP length: gap between the TCP origin and the fingertips.
    tip_below_tcp_m: float = 0.0


def _positive(section: dict, key: str, name: str) -> float:
    value = section.get(key)
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name}.{key} must be a positive finite number")
    return float(value)


def _calibration(profile: dict, extrinsics: dict):
    calibration = dict(extrinsics.get("calibrations", {}).get(profile["calibration"]) or {})
    missing = [key for key in CALIBRATION_KEYS if not calibration.get(key)]
    if missing:
        return calibration, f"hand-eye calibration {profile['calibration']} is incomplete: missing {', '.join(missing)}", None
    for key in ("flange_frame", "color_frame"):
        if calibration.get(key) != profile[f"{key}"]:
            return calibration, f"hand-eye calibration {key} {calibration.get(key)} != profile {profile[key]}", None
    try:
        return calibration, None, transform(calibration["T_flange_color"])
    except (TypeError, ValueError) as error:
        return calibration, f"hand-eye T_flange_color is invalid: {error}", None


def read_obj_vertices(path: Path, scale: float) -> np.ndarray:
    """Return the ``v`` lines of a Wavefront OBJ as an N x 3 array in metres."""
    vertices = []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("v "):
            parts = line.split()
            vertices.append([float(parts[1]), float(parts[2]), float(parts[3])])
    array = np.asarray(vertices, dtype=np.float64).reshape(-1, 3) * scale
    if len(array) < 3 or not np.isfinite(array).all():
        raise ValueError(f"mesh {path} has fewer than three finite vertices")
    return array


def _check_annotation_on_mesh(object_id: str, annotation: dict, vertices: np.ndarray) -> None:
    """Annotation centres must lie on the mesh (within 5 mm of its bounding box): catches a mesh in mm."""
    low, high = vertices.min(axis=0) - 0.005, vertices.max(axis=0) + 0.005
    for grasp in annotation.get("grasps", []):
        center = np.asarray((grasp.get("contact_region") or {}).get("center_obj", []), dtype=np.float64)
        if center.shape == (3,) and (np.any(center < low) or np.any(center > high)):
            raise ValueError(f"annotation {grasp.get('grasp_id')} of {object_id} lies outside its mesh "
                             f"bounding box; check mesh_scale_to_m")


def validate_grasp_tables_config(section) -> dict:
    """Detection keys of ``grasp_tables:``; the generator keys are checked here too so a typo fails at start."""
    section = dict(section or {})
    limit = section.get("table_check_limit", 20)
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("grasp_tables.table_check_limit must be an integer from 1 through 200")
    params = GeneratorParams.from_config(section)      # raises "grasp_tables.<key> ..." for bad generator keys
    # min_width_m also filters at detection, so tables generated with a smaller minimum obey a raised one.
    return {"table_check_limit": limit, "min_width_m": params.min_width_m}


def _uploaded_models(model_root: Path, configured_ids) -> dict:
    """Specs for <model_root>/<dir>/model.json objects that the config does not list (uploaded on :8765)."""
    found = {}
    if not model_root.is_dir():
        return found
    for directory in sorted(path for path in model_root.iterdir() if path.is_dir() and not path.name.startswith(".")):
        if not (directory / "model.json").is_file():
            continue
        try:
            record = read_model(directory)
        except (OSError, ValueError) as error:
            # a half-written or broken upload must not stop the node
            logging.getLogger(__name__).warning("skipping uploaded model %s: %s", directory, error)
            continue
        if record["object_id"] != directory.name:
            logging.getLogger(__name__).warning("skipping uploaded model %s: object_id %r differs from the directory",
                                                directory, record["object_id"])
            continue
        if record["object_id"] in configured_ids or record["object_id"] in found:
            continue
        if not (directory / record["mesh_file"]).is_file():
            continue
        found[record["object_id"]] = {"label": record["label"], "mesh_dir": directory.name,
                                      "mesh_file": record["mesh_file"], "mesh_scale_to_m": record["mesh_scale_to_m"]}
    return found


def _load_one_model(object_id: str, spec: dict, model_root: Path) -> dict:
    """Validate and load a single model spec; raises ValueError or OSError on bad data."""
    if not isinstance(spec, dict) or not isinstance(spec.get("mesh_dir"), str) or not isinstance(spec.get("mesh_file"), str):
        raise ValueError(f"model {object_id} needs mesh_dir and mesh_file")
    mesh_dir = model_root / spec["mesh_dir"]
    mesh_path = mesh_dir / spec["mesh_file"]
    if not mesh_path.is_file():
        raise ValueError(f"mesh for {object_id} does not exist: {mesh_path}")
    scale = spec.get("mesh_scale_to_m", 1.0)
    if type(scale) not in (int, float) or not math.isfinite(scale) or scale <= 0:
        raise ValueError(f"model {object_id} mesh_scale_to_m must be a positive number")
    vertices = read_obj_vertices(mesh_path, float(scale))
    annotation = None
    if spec.get("annotation_file"):
        annotation = json.loads((mesh_dir / spec["annotation_file"]).read_text(encoding="utf-8"))
        if (annotation.get("object_id") != spec.get("annotation_object_id", object_id)
                or annotation.get("normal_convention") != "outward_surface"):
            raise ValueError(f"grasp annotation identity or normal convention mismatch for {object_id}")
        _check_annotation_on_mesh(object_id, annotation, vertices)
    return {"label": spec.get("label", object_id), "annotation": annotation,
            "vertices_obj": vertices,
            "grasp_enabled": spec.get("grasp_enabled", True) is True,
            "model_sha256": hashlib.sha256(mesh_path.read_bytes()).hexdigest(),
            "mesh_scale_to_m": float(scale),
            "mesh_path": mesh_path,
            "table_dir": mesh_dir / "enabled"}


def _models(raw: dict, model_root: Path) -> dict:
    configured = raw.get("models")
    if not isinstance(configured, dict) or not configured:
        raise ValueError("models must be a non-empty mapping")
    configured_set = set(configured)
    models = {}
    # Uploaded models (not in config): load best-effort — a single bad upload must not kill the node.
    for object_id, spec in _uploaded_models(model_root, configured_set).items():
        try:
            models[object_id] = _load_one_model(object_id, spec, model_root)
        except (OSError, ValueError) as error:
            logging.getLogger(__name__).warning("skipping uploaded model %s: %s", object_id, error)
    # Configured models: fail fast so a typo in the YAML is caught at startup.
    for object_id, spec in configured.items():
        models[object_id] = _load_one_model(object_id, spec, model_root)
    return models


PROFILE_KEYS = ("base_frame", "flange_frame", "color_topic", "color_info_topic", "depth_topic",
                "depth_info_topic", "color_frame", "depth_frame", "joint_topic", "calibration")


def _profile(raw: dict, name) -> dict:
    profile = dict((raw.get("profiles") or {}).get(name) or {})
    if not profile:
        raise ValueError(f"profile {name} is not in profiles")
    if profile.get("arm") not in ("l", "m", "r"):
        raise ValueError(f"profile {name} arm must be l, m or r")
    for key in PROFILE_KEYS:
        if not isinstance(profile.get(key), str) or not profile[key]:
            raise ValueError(f"profile {name} missing {key}")
    bounds = np.asarray(profile.get("workspace_m"), dtype=np.float64)
    if bounds.shape != (2, 3) or not np.isfinite(bounds).all() or np.any(bounds[0] >= bounds[1]):
        raise ValueError(f"profile {name} workspace_m must be [[xmin, ymin, zmin], [xmax, ymax, zmax]] "
                         f"in {profile['base_frame']} with min < max")
    profile["workspace_m"] = bounds.tolist()
    if profile.get("bin") is not None:
        profile["bin"] = validate_bin_config(profile["bin"], name)
    profile["name"] = name
    return profile


def served_profile_names(raw: dict) -> list:
    """The profiles one node serves: served_profiles, or just default_profile when that key is absent."""
    default = raw.get("default_profile")
    if (raw.get("profiles") or {}).get(default) is None:
        raise ValueError(f"default_profile {default} is not in profiles")
    names = raw.get("served_profiles")
    if names is None:
        return [default]
    if not isinstance(names, list) or not names or not all(isinstance(name, str) for name in names):
        raise ValueError("served_profiles must be a non-empty list of profile names")
    if len(set(names)) != len(names):
        raise ValueError("served_profiles lists a profile twice")
    if default not in names:
        raise ValueError(f"served_profiles must include default_profile {default}")
    return [default] + [name for name in names if name != default]


def _validate_common(raw: dict) -> np.ndarray:
    raw["grasp_collision"] = validate_clutter_config(raw.get("grasp_collision"))
    for key in ("capture_timeout_sec", "maximum_pair_skew_sec", "maximum_capture_age_sec", "settle_sec",
                "maximum_joint_velocity_rad_sec", "maximum_joint_state_age_sec"):
        _positive(raw.get("capture", {}), key, "capture")
    vision = raw.get("vision", {})
    for key in ("connect_timeout_sec", "pose_timeout_sec", "yolo_timeout_sec", "sam2_timeout_sec"):
        _positive(vision, key, "vision")
    if type(vision.get("max_detections")) is not int or not 1 <= vision["max_detections"] <= 16:
        raise ValueError("vision.max_detections must be an integer from 1 through 16")
    for key in ("pose_ws_uri", "yolo_ws_uri", "sam2_ws_uri", "yolo_model_sha256", "sam2_model_sha256"):
        if not isinstance(vision.get(key), str) or not vision[key]:
            raise ValueError(f"vision.{key} is required")
    minimum_within_group = raw.get("wapr_reliability", {}).get("minimum_within_group")
    if type(minimum_within_group) not in (int, float) or not math.isfinite(minimum_within_group) or minimum_within_group < 0:
        raise ValueError("wapr_reliability.minimum_within_group must be finite and non-negative")
    _positive(raw.get("ik", {}), "service_timeout_sec", "ik")
    limits = np.asarray(raw.get("ik", {}).get("joint_limits_degrees"), dtype=np.float64)
    if limits.shape != (2, 6) or not np.isfinite(limits).all() or np.any(limits[0] >= limits[1]):
        raise ValueError("ik.joint_limits_degrees must be [[min x6], [max x6]] with min < max")
    return limits


def _drop_joints(profile: dict, limits: np.ndarray):
    """profiles.<name>.drop_joint_degrees: where a held object is carried and let go (MoveJ), or None."""
    raw = profile.get("drop_joint_degrees")
    if raw is None:
        return None
    try:
        values = np.asarray(raw, dtype=np.float64)
    except (TypeError, ValueError):
        values = np.empty(0)
    if values.shape != (6,) or not np.isfinite(values).all():
        raise ValueError(f"profile {profile['name']} drop_joint_degrees must be six finite joint angles (deg)")
    if np.any(values < limits[0]) or np.any(values > limits[1]):
        raise ValueError(f"profile {profile['name']} drop_joint_degrees is outside ik.joint_limits_degrees")
    return values.tolist()


def _profile_settings(root: Path, raw: dict, profile: dict, models: dict, limits: np.ndarray) -> Settings:
    profile = {**profile, "drop_joint_degrees": _drop_joints(profile, limits)}
    target = raw.get("grasp_target", {})
    coordinates = read_yaml(root / "ros/realman_coordinates.yaml")["robots"][profile["arm"]]
    tool_name = target.get("tool_name")
    if tool_name not in coordinates.get("tools", {}):
        raise ValueError(f"grasp_target.tool_name {tool_name} is not a registered tool of arm {profile['arm']}")
    tool_pose = coordinates["tools"][tool_name]["pose"]

    calibration, problem, T_flange_color = _calibration(profile, read_yaml(root / "ros/camera_extrinsics.yaml"))
    T_flange_tcp = from_pose(tool_pose["xyz_m"], tool_pose["quaternion_wxyz"])
    # The tool TCP is the pad centre; the fingertips are gripper.tip_beyond_tcp_m further out on every arm, so the
    # flange-to-fingertip length follows the calibrated tool (2026-12-16: a fixed length_m 0.261 left the r nudge
    # 31 mm high after r's tcpgrip moved from 0.231 to 0.200 m, and the push passed over the pile).
    tip_below_tcp_m = float(raw["motion_plan"]["gripper"]["tip_beyond_tcp_m"]) if raw.get("motion_plan") else 0.0
    return Settings(raw=raw, profile=profile, calibration=calibration, calibration_problem=problem,
                    T_flange_color=T_flange_color, models=models, default_object_id=raw["default_object_id"],
                    tool_name=tool_name, T_flange_tcp=T_flange_tcp,
                    selection=validate_grasp_selection_config(raw.get("grasp_selection", {})),
                    gripper=validate_gripper_config(raw.get("gripper")),
                    joint_limits_degrees=(limits[0].tolist(), limits[1].tolist()),
                    grasp_tables=validate_grasp_tables_config(raw.get("grasp_tables")),
                    motion_plan=_motion_plan(root, raw.get("motion_plan"), profile["arm"], tool_name),
                    screening_profiles=validate_screening_profiles(raw.get("screening_profiles")),
                    nudge=validate_nudge_config(raw.get("nudge"), raw.get("gripper")),
                    tip_below_tcp_m=tip_below_tcp_m)


def _motion_plan(root: Path, section, arm: str, tool_name: str):
    if section is None:
        return None
    value = validate_motion_plan_config(section)
    layout = read_yaml(root / value["layout_file"])
    if arm not in (layout.get("robots") or {}):
        raise ValueError(f"motion_plan.layout_file {value['layout_file']} has no arm {arm}")
    value["layout"] = layout
    # Flange to fingertips per arm = that arm's grasp tool TCP z + tip_beyond_tcp_m.
    robots = read_yaml(root / "ros/realman_coordinates.yaml")["robots"]
    lengths = {}
    for name in layout["robots"]:
        tool = (robots.get(name) or {}).get("tools", {}).get(tool_name)
        if tool is None:
            raise ValueError(f"arm {name} in {value['layout_file']} has no tool {tool_name} in realman_coordinates.yaml")
        lengths[name] = float(tool["pose"]["xyz_m"][2]) + value["gripper"]["tip_beyond_tcp_m"]
    value["gripper"]["length_by_arm_m"] = lengths
    return value


def _load(root: Path, model_root: Path | None, names) -> dict:
    root = Path(root)
    raw = read_yaml(root / "ros/pose6d_perception.yaml")
    model_root = Path(model_root or os.environ.get("POSE6D_MODEL_ROOT", "/models"))
    names = served_profile_names(raw) if names is None else names
    profiles = [_profile(raw, name) for name in names]
    arms = [profile["arm"] for profile in profiles]
    if len(set(arms)) != len(arms):
        raise ValueError(f"served profiles {names} map two profiles to one arm")
    if "workspace_m" in (raw.get("grasp_target") or {}):
        raise ValueError("grasp_target.workspace_m moved to profiles.<name>.workspace_m (one box per arm, "
                         "in that arm's base frame); remove it, including from pose6d_perception.local.yaml")
    limits = _validate_common(raw)
    models = _models(raw, model_root)
    if raw.get("default_object_id") not in models:
        raise ValueError("default_object_id must name a configured model")
    return {profile["arm"]: _profile_settings(root, raw, profile, models, limits) for profile in profiles}


def load_settings(root: Path, model_root: Path | None = None) -> Settings:
    """Settings of default_profile alone."""
    raw = read_yaml(Path(root) / "ros/pose6d_perception.yaml")
    return next(iter(_load(root, model_root, [raw.get("default_profile")]).values()))


def load_served_settings(root: Path, model_root: Path | None = None) -> dict:
    """Settings per served arm ({arm: Settings}, default_profile first); meshes are loaded once and shared."""
    return _load(root, model_root, None)
