import numpy as np

from pose6d_perception.scene_fixtures import K, object_box, pose, render
from pose6d_perception.support_plane import fit_support_plane, height_above, supports


def test_a_noisy_belt_with_objects_on_it_is_found():
    depth, labels = render([object_box(pose((0, 0, .58)), (.04, .04, .04)),
                            object_box(pose((.05, .03, .585)), (.03, .03, .03))], floor_m=.6)
    noisy = depth + np.random.default_rng(1).normal(0, .006, depth.shape).astype(np.float32)
    plane = fit_support_plane(noisy, K)
    assert plane is not None and plane["fraction"] > .5
    assert np.allclose(plane["normal"], [0, 0, -1], atol=.02)       # toward the camera
    assert abs(height_above(plane, [0, 0, .6])) < .002              # the belt itself
    assert abs(height_above(plane, [0, 0, .58]) - .02) < .002       # 20 mm above it


def test_a_tilted_belt_and_excluded_pixels():
    us, vs = np.meshgrid(np.arange(200), np.arange(200))
    rays = np.stack([(us - K[0, 2]) / K[0, 0], (vs - K[1, 2]) / K[1, 1], np.ones(us.shape)], -1)
    n = np.array([.3, 0, -1.0]) / np.linalg.norm([.3, 0, -1.0])
    depth = (.55 / -(rays @ n)).astype(np.float32)                  # n . p + .55 = 0 on the belt
    depth[:60] = .3                                                 # a box filling the top rows ...
    exclude = np.zeros(depth.shape, bool)
    exclude[:60] = True                                             # ... that the caller masks out
    plane = fit_support_plane(depth, K, exclude)
    assert np.allclose(plane["normal"], n, atol=.01) and abs(plane["offset"] - .55) < .002


def test_no_plane_without_enough_depth_or_when_it_faces_away():
    depth, _ = render([], floor_m=.6)
    depth[:, :] = 0
    depth[:5, :5] = .6
    assert fit_support_plane(depth, K) is None
    us, vs = np.meshgrid(np.arange(200), np.arange(200))
    wall = (.4 + .002 * us).astype(np.float32)                      # seen almost edge-on: not a support
    assert fit_support_plane(wall, K) is None


def test_the_plane_must_be_under_the_target():
    depth, labels = render([object_box(pose((0, 0, .58)), (.04, .04, .04))], floor_m=.6)
    target = labels == 0
    assert supports({"normal": [0.0, 0.0, -1.0], "offset": .6}, depth, K, target)
    assert not supports({"normal": [0.0, 0.0, -1.0], "offset": .9}, depth, K, target)   # 30 cm below it
    assert not supports({"normal": [0.0, 0.0, -1.0], "offset": .5}, depth, K, target)   # above it
    assert not supports({"normal": [0.0, 0.0, -1.0], "offset": .6}, depth, K, np.zeros_like(target))
