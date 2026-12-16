import math
from dataclasses import asdict

import numpy as np
import pytest

from pose6d_grasp_tables.fixtures import box_obj, cylinder_obj
from pose6d_grasp_tables.generator import GeneratorParams, MeshError, generate, prepare_mesh
from pose6d_grasp_tables.gripper_model import GripperModel
from pose6d_grasp_tables.posemarker.io import GRASP_FIELDS, load_obj

GRIPPER = GripperModel.from_config({"max_opening_m": .09, "finger_thickness_m": .012, "clearance_m": .005})
FAST = GeneratorParams(n_samples=600, n_dense=4000, max_pairs=200, approach_steps=6)


def mesh(tmp_path, text, name="m.obj"):
    path = tmp_path / name
    path.write_text(text)
    loaded = load_obj(path)
    return loaded.vertices, loaded.faces


def passing(grasps):
    return np.flatnonzero(grasps["closure_ok"])


def test_gripper_from_config_and_width_limit():
    assert math.isclose(GRIPPER.max_width_m, .08)
    with pytest.raises(ValueError, match="max_opening_m"):
        GripperModel.from_config({"finger_thickness_m": .012})


def test_classify_finds_finger_palm_and_closing_overlaps():
    widths, openings = np.array([.03] * 4), np.array([.04] * 4)
    points = np.zeros((4, 1, 3))
    points[0, 0] = [0, 0, 0]              # between the pads: fine
    points[1, 0] = [0, .025, 0]           # inside the open finger (inner face at .02, outer .032)
    points[2, 0] = [0, 0, -.2]            # inside the palm
    points[3, 0] = [0, .018, .01]         # between contact (.015) and open jaw (.02) on the pad
    reasons, entry = GRIPPER.classify(points, widths, openings)
    assert reasons.tolist() == ["", "finger_overlaps_object_when_open", "palm_object_clearance", "closing_blocked"]
    assert np.isclose(entry[0], 0.0) and np.isclose(entry[2], .2)   # the palm point is also inside the jaw column
    entry_points = np.array([[[0, 0, -.012], [0, .001, .02]]])
    _, depth = GRIPPER.classify(entry_points, np.array([.03]), np.array([.04]))
    assert np.isclose(depth[0], .012)


def test_params_from_config_ignore_runtime_keys_and_validate():
    params = GeneratorParams.from_config({"n_samples": 100, "friction_mu": .4, "table_check_limit": 20})
    assert params.n_samples == 100 and math.isclose(params.friction_mu, .4)
    with pytest.raises(ValueError, match="n_samples"):
        GeneratorParams.from_config({"n_samples": 0})
    with pytest.raises(ValueError, match="friction_mu"):
        GeneratorParams.from_config({"friction_mu": "x"})


def test_prepare_mesh_flips_inverted_meshes_and_checks_size(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.04, .04, .04))
    _, fixed, caveats = prepare_mesh(vertices, faces[:, [0, 2, 1]])
    assert np.array_equal(fixed, faces) and caveats == []
    with pytest.raises(MeshError, match="5"):
        prepare_mesh(vertices * 100, faces)          # 6.9 m diagonal
    _, _, caveats = prepare_mesh(vertices, faces[:-1])
    assert any("封闭" in c for c in caveats)


def test_cube_grasps_close_along_face_normals_at_the_cube_width(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.04, .04, .04))
    grasps, report = generate(vertices, faces, GRIPPER, FAST)
    ok = passing(grasps)
    assert report["passing"] == len(ok) > 0
    assert np.allclose(grasps["contact_width_m"][ok], .04, atol=1e-6)
    axes = np.abs(grasps["T_O_G"][ok][:, :3, 1])
    assert np.all(axes.max(axis=1) > .999)          # closing axis along a face normal
    for key in GRASP_FIELDS:
        assert key in grasps
    assert np.all(grasps["score"][ok] > 0) and np.all(grasps["score"] <= 1)


def test_frame_contract_holds_for_every_grasp(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.03, .05, .02))
    grasps, _ = generate(vertices, faces, GRIPPER, FAST)
    T = grasps["T_O_G"]
    R = T[:, :3, :3]
    assert np.allclose(R @ R.transpose(0, 2, 1), np.eye(3), atol=1e-9)
    assert np.allclose(np.linalg.det(R), 1)
    half = .5 * grasps["contact_width_m"]
    to_contact0 = np.einsum("ij,ij->i", grasps["contact_points_O"][:, 0] - T[:, :3, 3], T[:, :3, 1])
    assert np.allclose(to_contact0, half, atol=1e-6)
    assert np.allclose(grasps["approach_O"], T[:, :3, 2])
    # both jaw rolls are present: every grasp has a twin with the same centre and approach,
    # negated closing axis and swapped contacts
    ok = passing(grasps)
    assert len(ok) >= 2
    key = {(tuple(np.round(T[k, :3, 3], 9)), tuple(np.round(T[k, :3, 2], 9)), tuple(np.round(T[k, :3, 1], 9)))
           for k in range(len(T))}
    for k in range(len(T)):
        twin = (tuple(np.round(T[k, :3, 3], 9)), tuple(np.round(T[k, :3, 2], 9)), tuple(np.round(-T[k, :3, 1], 9)))
        assert twin in key, k
    assert np.count_nonzero(grasps["closure_ok"]) % 2 == 0

def test_cylinder_is_grasped_across_the_diameter_only(tmp_path):
    vertices, faces = mesh(tmp_path, cylinder_obj(.015, .1))
    grasps, report = generate(vertices, faces, GRIPPER, FAST)
    ok = passing(grasps)
    assert len(ok) > 0
    assert np.all(np.abs(grasps["T_O_G"][ok][:, 2, 1]) < .1)        # closing axis perpendicular to z
    assert np.all(grasps["contact_width_m"][ok] < .031)
    assert report["pairs"]["width_out_of_range"] > 0                  # the 100 mm axial pairs


def test_object_wider_than_the_gripper_has_no_passing_grasp(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.12, .12, .12))
    grasps, report = generate(vertices, faces, GRIPPER, FAST)
    assert report["passing"] == 0 and len(passing(grasps)) == 0
    assert report["pairs"]["width_out_of_range"] > 0


def test_generation_is_reproducible(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.04, .03, .02))
    first, _ = generate(vertices, faces, GRIPPER, FAST)
    second, _ = generate(vertices, faces, GRIPPER, FAST)
    assert np.array_equal(first["T_O_G"], second["T_O_G"])


def test_progress_is_reported_in_order(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.04, .04, .04))
    seen = []
    generate(vertices, faces, GRIPPER, FAST, progress=lambda fraction, message: seen.append(fraction))
    assert seen == sorted(seen) and seen[0] == 0.0 and seen[-1] == 1.0


def test_classify_moves_the_body_back_by_the_pad_offset():
    widths, openings = np.array([.03, .03]), np.array([.04, .04])
    points = np.zeros((2, 1, 3))
    points[:, 0] = [0, .025, .025]          # in the open finger slab, 25 mm past the grasp centre
    reasons, entry = GRIPPER.classify(points, widths, openings, np.array([0.0, .01]))
    assert reasons.tolist() == ["finger_overlaps_object_when_open", ""]   # tip at 30 mm vs 20 mm
    assert entry.tolist() == [0.0, 0.0]


def test_boxes_match_classify_and_follow_the_offset():
    boxes = GRIPPER.boxes_G(.04, .01)
    lo, hi = boxes["finger_pos"]
    assert np.allclose(lo, [-.0115, .02, -.133]) and np.allclose(hi, [.0115, .032, .02])
    lo, hi = boxes["finger_neg"]
    assert np.allclose(lo, [-.0115, -.032, -.133]) and np.allclose(hi, [.0115, -.02, .02])
    lo, hi = boxes["palm"]
    assert np.allclose(lo, [-.0375, -.0375, -.26]) and np.allclose(hi, [.0375, .0375, -.133])


def test_params_read_and_check_pad_offsets():
    assert GeneratorParams().pad_offsets_m == (0.0, .01, .02)
    assert GeneratorParams.from_config({"pad_offsets_m": [0, .015]}).pad_offsets_m == (0.0, .015)
    for bad in ([], [.01, 0], [.03], [0, 0], "0.01", [0, float("nan")], [0, .01, .02, .022, .024, .026]):
        with pytest.raises(ValueError, match="pad_offsets_m"):
            GeneratorParams.from_config({"pad_offsets_m": bad})


def test_offset_rows_share_the_pose_and_pay_a_tip_penalty(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.03, .05, .02))
    grasps, report = generate(vertices, faces, GRIPPER, FAST)
    ok = passing(grasps)
    assert report["passing"] == len(ok)
    offsets = set(np.round(grasps["pad_offset_m"][ok], 6))
    assert offsets <= {0.0, .01, .02} and len(offsets) > 1
    by_pose = {}
    for k in ok:
        key = tuple(np.round(grasps["T_O_G"][k].ravel(), 9))
        by_pose.setdefault(key, {})[round(float(grasps["pad_offset_m"][k]), 6)] = float(grasps["score"][k])
    pairs = [scores for scores in by_pose.values() if 0.0 in scores and .01 in scores]
    assert pairs
    for scores in pairs:
        assert math.isclose(scores[.01], scores[0.0] * (1 - .3 * .01 / .03), rel_tol=1e-9)


def test_a_single_zero_offset_keeps_every_row_centred(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.03, .05, .02))
    params = GeneratorParams(**{**asdict(FAST), "pad_offsets_m": (0.0,)})
    grasps, _ = generate(vertices, faces, GRIPPER, params)
    assert len(grasps["pad_offset_m"]) > 0 and np.all(grasps["pad_offset_m"] == 0)


# Pad-support pairs: a flat pad touches the outermost point under its footprint, which a ray along one surface
# normal rarely finds on a ridge or a rounded edge.

def ridge_obj():
    """A 30 mm-long bar whose +-y sides are 1 mm ridges (rhombus cross-section 10 mm tall, 34 mm wide)."""
    from pose6d_grasp_tables.fixtures import _obj
    section = [(0.0, -.017), (.005, 0.0), (0.0, .017), (-.005, 0.0)]   # (x, y)
    vertices = [(x, y, z) for z in (-.015, .015) for x, y in section]
    faces = [(0, 3, 2), (0, 2, 1), (4, 5, 6), (4, 6, 7)]
    for k in range(4):
        n = (k + 1) % 4
        faces += [(k, n, 4 + n), (k, 4 + n, 4 + k)]
    return _obj(vertices, faces)


SUPPORT = GeneratorParams(n_samples=600, n_dense=4000, max_pairs=2000, approach_steps=6,
                          support_directions=24, support_spacing_m=.003, support_max_grasps=2000)
NO_SUPPORT = GeneratorParams(**{**asdict(SUPPORT), "support_directions": 0})


def test_support_params_default_off_and_validate():
    assert GeneratorParams().support_directions == 0
    params = GeneratorParams.from_config({"support_directions": 0, "support_spacing_m": .004, "support_max_grasps": 10})
    assert params.support_directions == 0 and params.support_max_grasps == 10
    with pytest.raises(ValueError, match="support_directions"):
        GeneratorParams.from_config({"support_directions": -1})
    with pytest.raises(ValueError, match="support_spacing_m"):
        GeneratorParams.from_config({"support_spacing_m": 0})


def test_support_pairs_find_the_ridge_grasp_the_normal_rays_miss(tmp_path):
    vertices, faces = mesh(tmp_path, ridge_obj())
    plain, _ = generate(vertices, faces, GRIPPER, NO_SUPPORT)
    across = lambda g: [i for i in passing(g) if abs(g["T_O_G"][i, 1, 1]) > .9 and g["contact_width_m"][i] > .03]
    assert across(plain) == []                         # the sloped faces' normals never point across the ridges
    grasps, report = generate(vertices, faces, GRIPPER, SUPPORT)
    rows = across(grasps)
    assert rows and report["pairs"]["support"] > 0 and report["pairs"]["support_kept"] > 0
    assert np.allclose(grasps["contact_width_m"][rows], .034, atol=.002)
    assert set(grasps["stage"][rows]) == {"support"}


def test_support_grasps_have_their_own_budget(tmp_path):
    vertices, faces = mesh(tmp_path, ridge_obj())
    alone, _ = generate(vertices, faces, GRIPPER, NO_SUPPORT)
    both, _ = generate(vertices, faces, GRIPPER, SUPPORT)
    anti = lambda g: g["T_O_G"][passing(g)][g["stage"][passing(g)] == "antipodal"]
    assert np.array_equal(anti(alone), anti(both))     # the normal-ray grasps are kept exactly as before
    few, _ = generate(vertices, faces, GRIPPER, GeneratorParams(**{**asdict(SUPPORT), "support_max_grasps": 4}))
    poses = {tuple(np.round(t[:3, 3], 6)) + tuple(np.round(np.abs(t[:3, 1]), 3))
             for t in few["T_O_G"][passing(few)][few["stage"][passing(few)] == "support"]}
    assert 0 < len(poses) <= 2                         # 4 rows = 2 poses x 2 rolls (each at its passing offsets)
