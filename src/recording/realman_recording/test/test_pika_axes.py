import math

import pytest

from realman_recording.pika_axes import PikaAxesCache, axes_from_quaternion

S = math.sqrt(0.5)


def test_identity_quaternion_gives_unit_rows():
    x, y, z = axes_from_quaternion((0.0, 0.0, 0.0, 1.0))
    assert x == pytest.approx((1.0, 0.0, 0.0))
    assert y == pytest.approx((0.0, 1.0, 0.0))
    assert z == pytest.approx((0.0, 0.0, 1.0))


def test_yaw_90_rows_are_the_rotated_axes():
    x, y, z = axes_from_quaternion((0.0, 0.0, S, S))
    assert x == pytest.approx((0.0, -1.0, 0.0))
    assert y == pytest.approx((1.0, 0.0, 0.0))
    assert z == pytest.approx((0.0, 0.0, 1.0))


def test_bad_quaternion_is_rejected():
    assert axes_from_quaternion((0.0, 0.0, 0.0, 0.0)) is None
    assert axes_from_quaternion((math.nan, 0.0, 0.0, 1.0)) is None


def test_snapshot_before_anything_arrives():
    cache = PikaAxesCache(["l", "r"])
    assert cache.snapshot(0) == {"axes": None, "base_positions": {"l": None, "r": None}}


def test_calibration_and_positions_with_age():
    cache = PikaAxesCache(["l", "r"])
    cache.update_calibration(stamp_ms=1795000800000, origin=(0.1, 0.2, 0.3), orientation_xyzw=(0, 0, 0, 1))
    cache.update_position("r", position=(0.01, 0.2, -0.03), received_ns=1_000_000_000)
    cache.update_position("x", position=(1, 1, 1), received_ns=1)  # unknown side ignored
    snap = cache.snapshot(1_250_000_000)
    assert snap["axes"]["calibrated_ms"] == 1795000800000
    assert snap["axes"]["origin"] == pytest.approx([0.1, 0.2, 0.3])
    assert snap["axes"]["y"] == pytest.approx([0.0, 1.0, 0.0])
    assert snap["base_positions"]["l"] is None
    assert snap["base_positions"]["r"] == {"position_m": pytest.approx([0.01, 0.2, -0.03]), "age_ms": 250}


def test_non_finite_position_is_ignored():
    cache = PikaAxesCache(["r"])
    cache.update_position("r", position=(math.inf, 0, 0), received_ns=5)
    assert cache.snapshot(10)["base_positions"]["r"] is None


def test_position_received_after_the_snapshot_clock_has_zero_age():
    cache = PikaAxesCache(["r"])
    cache.update_position("r", position=(0.0, 0.0, 0.0), received_ns=2_000_000_000)
    assert cache.snapshot(1_990_000_000)["base_positions"]["r"]["age_ms"] == 0


def test_new_calibration_clears_old_frame_positions_but_redelivery_and_rejects_do_not():
    cache = PikaAxesCache(["l", "r"])
    cache.update_calibration(stamp_ms=1000, origin=(0, 0, 0), orientation_xyzw=(0, 0, 0, 1))
    cache.update_position("r", position=(0.0, 0.15, 0.0), received_ns=1_000_000_000)
    cache.update_position("l", position=(0.0, -0.15, 0.0), received_ns=1_000_000_000)

    # The latched calibration re-received (same stamp) keeps the positions.
    cache.update_calibration(stamp_ms=1000, origin=(0, 0, 0), orientation_xyzw=(0, 0, 0, 1))
    assert cache.snapshot(1_100_000_000)["base_positions"]["r"] is not None

    # A rejected calibration (bad quaternion) keeps them too.
    cache.update_calibration(stamp_ms=2000, origin=(0, 0, 0), orientation_xyzw=(0, 0, 0, 0))
    snap = cache.snapshot(1_100_000_000)
    assert snap["axes"]["calibrated_ms"] == 1000
    assert snap["base_positions"]["r"] is not None

    # New axes: old-frame positions must not be offered as new-frame ones.
    cache.update_calibration(stamp_ms=2000, origin=(0, 0, 0), orientation_xyzw=(0, 0, 0, 1))
    snap = cache.snapshot(1_100_000_000)
    assert snap["axes"]["calibrated_ms"] == 2000
    assert snap["base_positions"] == {"l": None, "r": None}

    cache.update_position("r", position=(0.0, 0.2, 0.0), received_ns=1_200_000_000)
    assert cache.snapshot(1_200_000_000)["base_positions"]["r"]["position_m"] == pytest.approx([0.0, 0.2, 0.0])
