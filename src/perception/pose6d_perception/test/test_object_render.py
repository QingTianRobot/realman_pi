import numpy as np
import pytest

from pose6d_grasp_tables.fixtures import box_obj
from pose6d_perception.object_render import (covered_check, dense_samples, object_top_z, render_depth,
                                             self_pixels, validate_clutter_config)
from pose6d_perception.scene_fixtures import BASE_CAMERA, K, SHAPE, object_box, pose, render

TARGET = (.02, .04, .03)
CONFIG = validate_clutter_config({})


def box_model(tmp_path, size=TARGET, sha="a" * 64):
    path = tmp_path / f"{sha[:4]}.obj"
    path.write_text(box_obj(*size, center=(0, 0, size[2] / 2)))     # object z from 0 (camera-facing) to size z
    return {"model_sha256": sha, "mesh_scale_to_m": 1.0, "mesh_path": path}


def test_config_defaults_and_validation():
    assert CONFIG["self_mask_dilation_px"] == 5 and CONFIG["cover_minimum_pixels"] == 30
    assert CONFIG["self_tolerance_m"] == .004 and CONFIG["cover_tolerance_m"] == .006 and CONFIG["near_plane_m"] == .05
    assert validate_clutter_config({"depth_tolerance_m": .002})["depth_tolerance_m"] == .002
    assert CONFIG["self_view_max_depth_m"] == 0.0             # off unless a camera sees the robot itself
    assert CONFIG["self_edge_px"] == 0 and CONFIG["self_edge_min_height_m"] == .008
    assert CONFIG["observed_tip_length_m"] == 0.0 and CONFIG["support_clearance_m"] == 0.0
    assert CONFIG["self_edge_max_rise_m"] == 0.0              # off unless configured
    assert validate_clutter_config({"self_view_max_depth_m": .25})["self_view_max_depth_m"] == .25
    for key, bad in (("self_mask_dilation_px", 0), ("cover_minimum_pixels", 1.5), ("self_tolerance_m", -1),
                     ("cover_tolerance_m", float("nan")), ("near_plane_m", 0),
                     ("self_view_max_depth_m", -.1), ("self_view_max_depth_m", float("inf")),
                     ("self_edge_px", -1), ("self_edge_px", 2.5), ("self_edge_min_height_m", 0),
                     ("observed_tip_length_m", -.01), ("support_clearance_m", float("nan")),
                     ("self_edge_max_rise_m", -.001)):
        with pytest.raises(ValueError, match=f"grasp_collision.{key}"):
            validate_clutter_config({key: bad})


def test_dense_samples_are_cached_and_lie_on_the_box(tmp_path):
    model = box_model(tmp_path)
    samples = dense_samples(model)
    assert dense_samples(model) is samples and samples.shape == (30000, 3)
    assert np.all(samples.min(axis=0) >= [-.01 - 1e-9, -.02 - 1e-9, -1e-9])
    assert np.all(samples.max(axis=0) <= [.01 + 1e-9, .02 + 1e-9, .03 + 1e-9])


def test_render_puts_the_face_at_its_depth(tmp_path):
    rendered = render_depth(dense_samples(box_model(tmp_path)), pose((0, 0, .5)), K, SHAPE)
    assert abs(rendered[100, 100] - .5) < .001
    assert np.isinf(rendered[10, 10])
    assert np.isfinite(rendered[85:115, 92:108]).all()          # 40 x 20 mm face, gaps closed


def test_self_pixels_follow_the_rendered_target_only(tmp_path):
    neighbour = object_box(pose((.02, 0, .488)), (.02, .04, .042))     # touching on +x, 12 mm higher
    depth, labels = render([object_box(pose((0, 0, .5)), TARGET), neighbour], floor_m=.53)
    rendered = render_depth(dense_samples(box_model(tmp_path)), pose((0, 0, .5)), K, SHAPE)
    own = self_pixels(depth, rendered, labels == 0, CONFIG)
    assert own[labels == 0].mean() > .95
    neighbour_top = (labels == 1) & (depth < .495)                      # its top face, 12 mm above the target's
    assert neighbour_top.sum() > 500 and not own[neighbour_top].any()
    assert not own[labels == -1].any()


def test_the_targets_smeared_edge_is_its_own_but_not_the_belt_or_a_neighbour(tmp_path):
    import cv2

    neighbour = object_box(pose((.035, 0, .51)), (.02, .04, .04))      # 15 mm gap on +x
    depth, labels = render([object_box(pose((0, 0, .5)), TARGET), neighbour], floor_m=.53)
    target = labels == 0
    ring = (cv2.dilate(target.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0) & ~target
    depth[ring] = .51                                   # the depth camera smears the target 3 px outward
    rendered = render_depth(dense_samples(box_model(tmp_path)), pose((0, 0, .5)), K, SHAPE)
    belt = {"normal": [0.0, 0.0, -1.0], "offset": .53}
    config = validate_clutter_config({"self_edge_px": 5, "self_edge_min_height_m": .008})
    outside = ring & ~np.isfinite(rendered)
    assert outside.sum() > 100
    assert not self_pixels(depth, rendered, target, config)[outside].any()          # needs the belt plane
    own = self_pixels(depth, rendered, target, config, K=K, support_plane=belt, others=labels == 1)
    assert own[outside].mean() > .95
    band = (cv2.dilate(target.astype(np.uint8), np.ones((11, 11), np.uint8)) > 0) & (labels == -1) & ~ring
    assert band.sum() > 100 and not own[band].any()                                  # the belt beside it
    assert not own[labels == 1].any()
    smeared_neighbour = labels == 1
    depth2 = np.where(smeared_neighbour, np.float32(.495), depth)                    # within the target's band
    own2 = self_pixels(depth2, rendered, target, config, K=K, support_plane=belt, others=smeared_neighbour)
    assert not own2[smeared_neighbour].any()


def test_an_undetected_neighbour_taller_than_the_target_is_not_its_smeared_edge(tmp_path):
    # SJD run 14 (2026-12-12): a neighbour no detector found stood 2-17 mm above the target, 2-15 px outside it,
    # and the edge band took it for the target's smear, so the outer finger's path read clear.
    neighbour = object_box(pose((.015, 0, .494)), (.006, .04, .036))   # 2 mm gap on +x, 6 mm above the target
    depth, labels = render([object_box(pose((0, 0, .5)), TARGET), neighbour], floor_m=.53)
    rendered = render_depth(dense_samples(box_model(tmp_path)), pose((0, 0, .5)), K, SHAPE)
    belt = {"normal": [0.0, 0.0, -1.0], "offset": .53}
    target, undetected = labels == 0, labels == 1
    assert undetected.sum() > 100
    sjd = {"self_edge_px": 12, "self_tolerance_m": .012}                 # the SJD values
    old = self_pixels(depth, rendered, target, validate_clutter_config(sjd), K=K, support_plane=belt)
    assert old[undetected & (depth < .497)].mean() > .5  # the band alone takes most of its top for the target's own
    config = validate_clutter_config({**sjd, "self_edge_max_rise_m": .003})
    own = self_pixels(depth, rendered, target, config, K=K, support_plane=belt)
    top = undetected & (depth < .497)                    # its top face; its side wall below that reads like a smear
    assert top.sum() > 100 and not own[top].any()
    import cv2
    ring = (cv2.dilate(target.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0) & ~target & (labels == -1)
    smeared = np.where(ring, np.float32(.502), depth)  # a smear 2 mm below the target's top stays its own
    own = self_pixels(smeared, rendered, target, config, K=K, support_plane=belt)
    assert own[ring & ~np.isfinite(rendered)].mean() > .95


def test_a_bar_lying_across_the_target_covers_it(tmp_path):
    bar = object_box(pose((0, 0, .49)), (.06, .01, .01))               # 10 mm bar on the top face, across x
    depth, labels = render([object_box(pose((0, 0, .5)), TARGET), bar], floor_m=.53)
    rendered = render_depth(dense_samples(box_model(tmp_path)), pose((0, 0, .5)), K, SHAPE)
    result = covered_check(depth, rendered, labels == 0, CONFIG)
    assert result["rejected"] and result["pixels"] >= 30


def test_a_touching_higher_neighbour_and_a_4_mm_pose_error_do_not_cover(tmp_path):
    neighbour = object_box(pose((.02, 0, .488)), (.02, .04, .042))
    depth, labels = render([object_box(pose((0, 0, .5)), TARGET), neighbour], floor_m=.53)
    rendered = render_depth(dense_samples(box_model(tmp_path)), pose((.004, 0, .504)), K, SHAPE)
    assert not covered_check(depth, rendered, labels == 0, CONFIG)["rejected"]


def test_mask_beyond_the_rendered_object_is_not_covered(tmp_path):
    import cv2
    depth, labels = render([object_box(pose((0, 0, .5)), TARGET)], floor_m=.53)
    rendered = render_depth(dense_samples(box_model(tmp_path)), pose((0, 0, .5)), K, SHAPE)
    assert np.isinf(rendered[0, 0]) and np.isinf(rendered).sum() > 30000
    wide = cv2.dilate((labels == 0).astype(np.uint8), np.ones((17, 17), np.uint8))   # SAM mask 8 px too wide
    assert not covered_check(depth, rendered, wide, CONFIG)["rejected"]


def test_object_top_is_the_highest_sample_in_base(tmp_path):
    samples = dense_samples(box_model(tmp_path))
    assert abs(object_top_z(samples, BASE_CAMERA @ pose((0, 0, .5))) - .5) < 1e-6


@pytest.mark.parametrize("pitch", [20, 35])
@pytest.mark.parametrize("error", [(.004, 0, 0), (-.004, 0, 0), (0, .004, 0), (0, -.004, 0)])
def test_an_oblique_view_with_a_4_mm_pose_error_does_not_cover(tmp_path, pitch, error):
    """Camera tilted from the approach: the rendered side face lands on the measured top when the pose is off."""
    truth = pose((0, 0, .5), pitch_deg=pitch)
    depth, labels = render([object_box(truth, TARGET)], floor_m=.53)
    shifted = truth.copy()
    shifted[:3, 3] = truth[:3, :3] @ np.asarray(error) + truth[:3, 3]
    rendered = render_depth(dense_samples(box_model(tmp_path)), shifted, K, SHAPE)
    result = covered_check(depth, rendered, labels == 0, CONFIG)
    assert not result["rejected"], result


@pytest.mark.parametrize("pitch", [20, 35])
def test_an_oblique_view_with_a_6_mm_error_along_object_z_does_not_cover(tmp_path, pitch):
    truth = pose((0, 0, .5), pitch_deg=pitch)
    depth, labels = render([object_box(truth, TARGET)], floor_m=.53)
    for dz in (.006, -.006):
        shifted = truth.copy()
        shifted[:3, 3] = truth[:3, :3] @ np.array([0, 0, dz]) + truth[:3, 3]
        rendered = render_depth(dense_samples(box_model(tmp_path)), shifted, K, SHAPE)
        assert not covered_check(depth, rendered, labels == 0, CONFIG)["rejected"], dz


@pytest.mark.parametrize("pitch", [20, 35])
def test_an_oblique_view_still_sees_a_bar_lying_on_the_target(tmp_path, pitch):
    truth = pose((0, 0, .5), pitch_deg=pitch)
    bar_pose = truth.copy()
    bar_pose[:3, 3] = truth[:3, :3] @ np.array([0, 0, -.01]) + truth[:3, 3]       # 10 mm bar on the top face
    depth, labels = render([object_box(truth, TARGET), object_box(bar_pose, (.06, .01, .01))], floor_m=.53)
    for error in ((0, 0, 0), (.004, 0, 0), (0, .004, 0)):
        shifted = truth.copy()
        shifted[:3, 3] = truth[:3, :3] @ np.asarray(error) + truth[:3, 3]
        rendered = render_depth(dense_samples(box_model(tmp_path)), shifted, K, SHAPE)
        result = covered_check(depth, rendered, labels == 0, CONFIG)
        assert result["rejected"] and result["pixels"] >= 30, (error, result)
