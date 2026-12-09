import numpy as np
import pytest

from pose6d_grasp_tables.fixtures import box_obj
from pose6d_grasp_tables.generator import GeneratorParams
from pose6d_grasp_tables.gripper_model import GripperModel
from pose6d_grasp_tables.manual import MAX_NEIGHBOURS, AnnotationError, annotate, evaluate, manual_rows, prepare
from pose6d_grasp_tables.posemarker.io import _validate_grasps, load_obj

GRIPPER = GripperModel(max_opening_m=0.09, finger_thickness_m=0.012, clearance_m=0.005)
PARAMS = GeneratorParams(n_dense=6000)
TOP = ([.02, 0, 0], [-.02, 0, 0], [0, 0, -1])     # across a 40 mm cube, approaching from above


def context(tmp_path, size_mm):
    path = tmp_path / "mesh.obj"
    path.write_text(box_obj(*size_mm))
    mesh = load_obj(path)
    return prepare(mesh.vertices * 0.001, mesh.faces, GRIPPER, PARAMS)


def test_top_grasp_on_a_cube_is_feasible_with_neighbours(tmp_path):
    primary, neighbours = annotate(context(tmp_path, (40, 40, 40)), *TOP)
    assert primary.feasible and primary.reason == ""
    assert primary.width_m == pytest.approx(0.04, abs=1e-6)
    R = primary.T_O_G[:3, :3]
    assert np.allclose(R[:, 1], [1, 0, 0]) and np.allclose(R[:, 2], [0, 0, -1])
    assert np.allclose(R.T @ R, np.eye(3)) and np.linalg.det(R) == pytest.approx(1.0)
    assert np.allclose(primary.T_O_G[:3, 3], 0, atol=1e-9)
    assert np.allclose(primary.contacts, [[.02, 0, 0], [-.02, 0, 0]], atol=1e-9)
    assert primary.pad_offset_m == 0.0 and primary.antipodal_margin == pytest.approx(1.0)
    assert len(neighbours) == MAX_NEIGHBOURS and all(g.feasible for g in neighbours)
    assert [(g.angle_deg, g.shift_m) for g in neighbours[:2]] == [(0.0, -0.003), (0.0, 0.003)]


def test_contacts_come_from_the_jaws_not_from_the_clicks(tmp_path):
    grasp = evaluate(context(tmp_path, (40, 40, 40)), [.019, .005, 0], [-.021, .005, 0], [0, 0, -1])
    assert grasp.feasible and grasp.width_m == pytest.approx(0.04, abs=1e-6)
    assert np.allclose(grasp.T_O_G[:3, 3], [0, .005, 0], atol=1e-9)


def test_neighbours_turn_about_the_closing_axis(tmp_path):
    ctx = context(tmp_path, (40, 40, 40))
    turned = evaluate(ctx, *TOP, angle_deg=30.0)
    assert np.allclose(turned.T_O_G[:3, 1], [1, 0, 0])
    assert turned.T_O_G[:3, 2] @ np.array([0, 0, -1]) == pytest.approx(np.cos(np.radians(30)))


def test_object_wider_than_the_jaws_is_reported(tmp_path):
    primary, neighbours = annotate(context(tmp_path, (100, 20, 20)), [.05, 0, 0], [-.05, 0, 0], [0, 0, -1])
    assert not primary.feasible and primary.reason == "width_out_of_range" and neighbours == []


def test_palm_hitting_a_long_bar_is_reported(tmp_path):
    grasp = evaluate(context(tmp_path, (300, 30, 30)), [0, .015, 0], [0, -.015, 0], [1, 0, 0])
    assert grasp.reason == "palm_object_clearance"


@pytest.mark.parametrize("p, q, approach, text", [
    ([0, 0, 0], [0, 0, 0.0005], [0, 0, -1], "太近"),
    ([.02, 0, 0], [-.02, 0, 0], [1, 0, 0], "平行"),
    ([.02, 0], [-.02, 0, 0], [0, 0, -1], "p"),
    ([.02, 0, 0], [-.02, 0, float("nan")], [0, 0, -1], "q"),
])
def test_bad_input_raises(tmp_path, p, q, approach, text):
    with pytest.raises(AnnotationError, match=text):
        evaluate(context(tmp_path, (40, 40, 40)), p, q, approach)


def test_manual_rows_follow_the_table_schema(tmp_path):
    ctx = context(tmp_path, (40, 40, 40))
    primary, neighbours = annotate(ctx, *TOP)
    rows = manual_rows([primary, *neighbours], "m-0000abcd", GRIPPER)
    _validate_grasps(rows, "rows")
    n = 1 + len(neighbours)
    assert len(rows["grasp_id"]) == 2 * n and rows["entry_depth_m"].shape == (2 * n,)
    assert set(rows["stage"]) == {"manual"} and set(rows["source_id"]) == {"m-0000abcd"}
    assert rows["closure_ok"].all() and set(rows["reject_reason"]) == {""}
    assert rows["score"][0] == rows["score"][1] == 1.0 and rows["score"][2] == pytest.approx(0.95)
    first, twin = rows["T_O_G"][0], rows["T_O_G"][1]
    assert np.allclose(twin[:3, 1], -first[:3, 1]) and np.allclose(twin[:3, 2], first[:3, 2])
    assert np.allclose(rows["contact_points_O"][1], rows["contact_points_O"][0][::-1])


def test_manual_rows_drop_infeasible_grasps(tmp_path):
    bad = evaluate(context(tmp_path, (100, 20, 20)), [.05, 0, 0], [-.05, 0, 0], [0, 0, -1])
    rows = manual_rows([bad], "m-0000abcd", GRIPPER)
    assert rows["T_O_G"].shape == (0, 4, 4) and rows["source_id"].shape == (0,)


def test_vector_inputs_may_be_arrays(tmp_path):
    ctx = context(tmp_path, (40, 40, 40))
    grasp = evaluate(ctx, np.array([.02, 0, 0]), np.array([-.02, 0, 0]), np.array([0, 0, -1]))
    assert grasp.feasible
    grasp.T_O_G[0, 3] = 99.0
    assert evaluate(ctx, *TOP).T_O_G[0, 3] != 99.0


@pytest.mark.parametrize("approach", [[0, 0, -1], [0, 1, -1], [0, -1, -2], [0, .3, -1], [0, -1, 0]])
def test_excluding_the_primary_row_keeps_every_neighbour(tmp_path, approach):
    """Neighbours sit exactly 10 deg apart, so the approach match must be tighter than that."""
    from pose6d_grasp_tables.overlay import excluded_mask, exclusion_record

    primary, neighbours = annotate(context(tmp_path, (40, 40, 40)), [.02, 0, 0], [-.02, 0, 0], approach)
    assert primary.feasible and any(g.angle_deg != 0 for g in neighbours)
    rows = manual_rows([primary, *neighbours], "m-0000abcd", GRIPPER)
    mask = excluded_mask(rows["T_O_G"], [exclusion_record(rows["T_O_G"][0])])
    assert mask.tolist() == [True, True] + [False] * (len(mask) - 2)
