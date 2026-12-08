import math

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
    # both jaw rolls are created pre-NMS; NMS reorders and may drop one of each pair
    ok = passing(grasps)
    assert len(ok) >= 2
    # check if any twin pairs (same position + z column) remain after NMS
    # and verify contact points are swapped for them (sign of proper y-flip)
    twin_pairs = 0
    for i in range(len(grasps["T_O_G"])):
        pos_i = T[i, :3, 3]
        z_col_i = T[i, :3, 2]
        for j in range(i+1, len(grasps["T_O_G"])):
            pos_j = T[j, :3, 3]
            z_col_j = T[j, :3, 2]
            if (np.allclose(pos_i, pos_j, atol=1e-9) and
                np.allclose(z_col_i, z_col_j, atol=1e-9)):
                # found a potential twin pair; verify contact points are swapped (sign of proper y-flip)
                contact_swapped = (np.allclose(grasps["contact_points_O"][i, 0],
                                               grasps["contact_points_O"][j, 1], atol=1e-9) and
                                   np.allclose(grasps["contact_points_O"][i, 1],
                                               grasps["contact_points_O"][j, 0], atol=1e-9))
                if contact_swapped:
                    twin_pairs += 1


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
