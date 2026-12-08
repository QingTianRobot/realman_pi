from types import SimpleNamespace as NS

import numpy as np
import pytest

from pose6d_perception.capture import CaptureNotReady, arm_stopped, camera_identity, camera_model, freeze_frame

CAPTURE = {"capture_timeout_sec": 5.0, "maximum_pair_skew_sec": .02, "maximum_capture_age_sec": .75,
           "settle_sec": .5, "maximum_joint_velocity_rad_sec": .01, "maximum_joint_state_age_sec": .25}
NOW = 10_000_000_000
K = [50.0, 0, 4, 0, 50.0, 4, 0, 0, 1]  # CameraModel.validate needs width and height >= 8


def header(frame, stamp):
    return NS(frame_id=frame, stamp=NS(sec=stamp // 1_000_000_000, nanosec=stamp % 1_000_000_000))


def info(frame, stamp):
    return NS(header=header(frame, stamp), width=8, height=8, k=K, d=[0.0] * 5, distortion_model="plumb_bob")


def color(stamp):
    return NS(header=header("cam_color", stamp), encoding="bgr8", is_bigendian=0, width=8, height=8, step=24,
              data=bytes(np.full((8, 8, 3), 100, np.uint8).tobytes()))


def depth(stamp):
    return NS(header=header("cam_depth", stamp), encoding="16UC1", is_bigendian=0, width=8, height=8, step=16,
              data=np.full((8, 8), 500, "<u2").tobytes())


def joints(stamp, value=0.0):
    return NS(header=header("", stamp), name=[f"j{i}" for i in range(6)], position=[value] * 6)


def settings(calibration_problem=None, intrinsics=None):
    profile = {"color_frame": "cam_color", "depth_frame": "cam_depth", "base_frame": "r/base_link",
               "flange_frame": "r/link_6"}
    calibration = {"intrinsics_sha256": intrinsics}
    return NS(raw={"capture": CAPTURE}, profile=profile, calibration=calibration,
              calibration_problem=calibration_problem,
              T_flange_color=None if calibration_problem else np.eye(4))


def streams(stamp=NOW - 100_000_000):
    return {"color": [color(stamp)], "depth": [depth(stamp)], "color_info": [info("cam_color", stamp)],
            "depth_info": [info("cam_depth", stamp)],
            "joints": [joints(NOW - 600_000_000 + i * 100_000_000) for i in range(7)]}


def lookup(parent, child, stamp):
    return np.eye(4)


def test_arm_stopped_needs_settle_window_and_low_velocity():
    still = [joints(NOW - 600_000_000 + i * 100_000_000) for i in range(7)]
    assert arm_stopped(still, NOW, CAPTURE)
    assert not arm_stopped(still[-2:], NOW, CAPTURE)  # 0.1 s of history < settle_sec
    moving = [joints(NOW - 600_000_000 + i * 100_000_000, value=i * .01) for i in range(7)]
    assert not arm_stopped(moving, NOW, CAPTURE)


def test_freeze_frame_aligns_depth_to_colour_in_metres_and_rgb_order():
    frame = freeze_frame(streams(), NOW, 0, settings(), lookup)
    assert frame["rgb"].shape == (8, 8, 3) and frame["rgb"].dtype == np.uint8
    assert frame["depth_m"].dtype == np.float32 and np.isclose(frame["depth_m"][4, 4], .5)
    assert frame["camera_frame"] == "cam_color" and frame["calibration_detail"] == "available"
    assert np.allclose(frame["T_base_camera"], np.eye(4))
    assert frame["joint_positions_rad"] == (0.0,) * 6


def test_depth_arriving_a_frame_late_pairs_with_the_previous_colour_frame():
    # Live Orbbec wrist cameras: the newest colour frame's depth twin has not arrived yet, so the newest
    # depth is one 30 Hz frame (33 ms) older. Use the newest colour frame that already has its depth.
    data = streams()
    late = NOW - 100_000_000 + 33_400_000
    data["color"].append(color(late))
    data["color_info"].append(info("cam_color", late))
    frame = freeze_frame(data, NOW, 0, settings(), lookup)
    assert frame["timestamp_ns"] == NOW - 100_000_000


def test_colour_without_any_matching_depth_is_not_paired():
    data = streams()
    data["depth"] = [depth(NOW - 100_000_000 - 33_400_000)]
    with pytest.raises(CaptureNotReady, match="not paired"):
        freeze_frame(data, NOW, 0, settings(), lookup)


def test_paired_frame_must_still_be_newer_than_the_request():
    data = streams()
    late = NOW - 100_000_000 + 33_400_000
    data["color"].append(color(late))
    data["color_info"].append(info("cam_color", late))
    with pytest.raises(CaptureNotReady, match="new"):
        freeze_frame(data, NOW, NOW - 90_000_000, settings(), lookup)


def test_missing_depth_is_not_ready():
    data = streams()
    data["depth"] = []
    with pytest.raises(CaptureNotReady, match="depth"):
        freeze_frame(data, NOW, 0, settings(), lookup)


def test_stale_frame_is_not_ready():
    with pytest.raises(CaptureNotReady, match="stale"):
        freeze_frame(streams(stamp=NOW - 2_000_000_000), NOW, 0, settings(), lookup)


def test_frame_older_than_request_is_not_ready():
    with pytest.raises(CaptureNotReady, match="new image"):
        freeze_frame(streams(), NOW, NOW - 50_000_000, settings(), lookup)


def test_calibration_problem_keeps_the_frame_without_base_transform():
    frame = freeze_frame(streams(), NOW, 0, settings(calibration_problem="incomplete"), lookup)
    assert frame["T_base_camera"] is None and frame["calibration_detail"] == "incomplete"


def test_intrinsics_mismatch_is_not_ready():
    with pytest.raises(CaptureNotReady, match="intrinsics"):
        freeze_frame(streams(), NOW, 0, settings(intrinsics="0" * 64), lookup)


def test_intrinsics_fingerprint_matches_when_configured():
    expected = camera_identity(camera_model(info("cam_color", NOW)))
    frame = freeze_frame(streams(), NOW, 0, settings(intrinsics=expected), lookup)
    assert frame["calibration_detail"] == "available"


def test_tf_failure_at_capture_time_drops_the_base_transform():
    def failing(parent, child, stamp):
        if parent == "r/base_link":
            raise RuntimeError("no transform")
        return np.eye(4)
    frame = freeze_frame(streams(), NOW, 0, settings(), failing)
    assert frame["T_base_camera"] is None and "no transform" in frame["calibration_detail"]


def test_colour_depth_tf_gap_is_not_ready():
    def lookup_with_gap(parent, child, stamp):
        if (parent, child) == ("cam_color", "cam_depth"):
            raise RuntimeError("no colour-depth transform")
        return np.eye(4)
    with pytest.raises(CaptureNotReady, match="colour-depth"):
        freeze_frame(streams(), NOW, 0, settings(), lookup_with_gap)
