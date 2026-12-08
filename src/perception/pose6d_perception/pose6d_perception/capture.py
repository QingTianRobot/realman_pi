"""Freeze one aligned RGB-D frame plus its capture-time base transform (pure, no rclpy).

Ported from the study fork's pose6d_bridge.capture()/base_camera() and grasp_bridge's stop check.
"""

import hashlib
import json

import cv2
import numpy as np

from .frames import transform
from .rgbd import CameraModel, image_array, rectify_color, register_depth, validate_timing


class CaptureNotReady(ValueError):
    """The inputs do not yet allow a trustworthy frame; the caller keeps trying until its deadline."""


def stamp_ns(message) -> int:
    return int(message.header.stamp.sec) * 1_000_000_000 + int(message.header.stamp.nanosec)


def camera_model(message) -> CameraModel:
    return CameraModel(message.width, message.height, message.header.frame_id,
                       np.array(message.k, dtype=float).reshape(3, 3), np.array(message.d, dtype=float),
                       message.distortion_model).validate()


def camera_identity(model: CameraModel) -> str:
    # Same fingerprint as the calibration session's raw CameraInfo identity.
    payload = {"width": model.width, "height": model.height, "k": np.asarray(model.K).reshape(-1).tolist(),
               "d": np.asarray(model.D).tolist(), "distortion_model": model.distortion_model}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def arm_stopped(messages, now_ns: int, capture: dict) -> bool:
    if len(messages) < 2:
        return False
    if any(stamp_ns(m) <= 0 or stamp_ns(m) > now_ns + 10_000_000 for m in messages):
        return False
    settle_ns = capture["settle_sec"] * 1e9
    max_age_ns = capture["maximum_joint_state_age_sec"] * 1e9
    recent = [m for m in messages if now_ns - stamp_ns(m) <= settle_ns + .3e9]
    if len(recent) < 2 or now_ns - stamp_ns(recent[-1]) > max_age_ns:
        return False
    if stamp_ns(recent[-1]) - stamp_ns(recent[0]) < settle_ns:
        return False
    if any(list(m.name) != list(recent[-1].name) or len(m.position) != 6 or len(set(m.name)) != 6 for m in recent):
        return False
    times = np.array([stamp_ns(m) for m in recent], dtype=float) * 1e-9
    positions = np.array([m.position for m in recent], dtype=float)
    dt = np.diff(times)
    if not np.isfinite(positions).all() or np.any(dt <= 0) or np.max(dt) > capture["maximum_joint_state_age_sec"]:
        return False
    return bool(np.max(np.abs(np.diff(positions, axis=0) / dt[:, None])) <= capture["maximum_joint_velocity_rad_sec"])


def _base_camera(settings, lookup, stamp):
    if settings.calibration_problem:
        return None, settings.calibration_problem
    try:
        base_flange = lookup(settings.profile["base_frame"], settings.profile["flange_frame"], stamp)
        return transform(base_flange) @ settings.T_flange_color, "available"
    except Exception as error:  # TF gap at the capture stamp: never fall back to latest or identity
        return None, f"capture-time TF {settings.profile['base_frame']} <- {settings.profile['flange_frame']}: {error}"


def _newest_rgbd_set(streams: dict, now_ns: int, not_before_ns: int, capture: dict):
    """Return the newest colour frame (not older than the request) whose depth and CameraInfo twins arrived.

    The colour and depth drivers stamp each frame pair alike but publish depth later (on the SJD Orbbec
    wrist cameras more than one 30 Hz frame later), so the newest colour frame usually has no depth yet.
    The reported problem is the one met by the newest colour frame.
    """
    problem = None
    for color in reversed(streams["color"]):
        stamp = stamp_ns(color)
        if stamp < not_before_ns:
            break
        depth, color_info, depth_info = [min(streams[k], key=lambda item: abs(stamp_ns(item) - stamp))
                                         for k in ("depth", "color_info", "depth_info")]
        if stamp_ns(depth) < not_before_ns:
            problem = problem or "waiting for a new depth image"
            continue
        try:
            validate_timing([stamp_ns(m) for m in (color, depth, color_info, depth_info)], now_ns,
                            skew_sec=capture["maximum_pair_skew_sec"], age_sec=capture["maximum_capture_age_sec"])
        except ValueError as error:
            problem = problem or str(error)
            continue
        return color, depth, color_info, depth_info
    raise CaptureNotReady(problem or "waiting for a new image")


def freeze_frame(streams: dict, now_ns: int, not_before_ns: int, settings, lookup) -> dict:
    capture = settings.raw["capture"]
    missing = [name for name in ("color", "depth", "color_info", "depth_info", "joints") if not streams.get(name)]
    if missing:
        raise CaptureNotReady(f"waiting for sensor input: missing {', '.join(missing)}")
    if not arm_stopped(streams["joints"], now_ns, capture):
        raise CaptureNotReady("arm is moving or joint feedback is stale")
    joint_positions = np.asarray(streams["joints"][-1].position, dtype=np.float64)
    if joint_positions.shape != (6,) or not np.isfinite(joint_positions).all():
        raise CaptureNotReady("joint feedback must contain six finite radians")
    if stamp_ns(streams["color"][-1]) < not_before_ns:
        raise CaptureNotReady("waiting for a new image")
    color, depth, color_info, depth_info = _newest_rgbd_set(streams, now_ns, not_before_ns, capture)
    stamp = stamp_ns(color)
    color_model, depth_model = camera_model(color_info), camera_model(depth_info)
    profile = settings.profile
    if (color_model.frame != profile["color_frame"] or color.header.frame_id != color_model.frame
            or depth_model.frame != profile["depth_frame"] or depth.header.frame_id != depth_model.frame):
        raise CaptureNotReady("camera frame mismatch with the configured profile")
    expected = settings.calibration.get("intrinsics_sha256")
    if expected and camera_identity(color_model) != expected:
        raise CaptureNotReady("camera intrinsics differ from the hand-eye calibration")
    try:
        color_depth = transform(lookup(color_model.frame, depth_model.frame, stamp_ns(depth)))
    except Exception as error:
        raise CaptureNotReady(f"colour-depth TF at capture time: {error}") from error
    bgr = rectify_color(image_array(color), color_model)
    aligned = register_depth(image_array(depth, depth=True), depth_model, color_model, color_depth).astype(np.float32)
    base_camera, detail = _base_camera(settings, lookup, stamp)
    return {"rgb": cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), "depth_m": aligned, "K": color_model.K,
            "timestamp_ns": stamp, "camera_frame": color_model.frame, "T_base_camera": base_camera,
            "calibration_detail": detail, "joint_positions_rad": tuple(float(v) for v in joint_positions)}
