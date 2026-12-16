import os

import numpy as np
import pytest

from pose6d_grasp_tables.fixtures import box_obj, hand_built_table
from pose6d_grasp_tables.posemarker.io import load_asset, load_obj
from pose6d_grasp_tables.table import (OBJECT_ID, TableCache, mesh_sha256, promote, read_job, read_model,
                                       read_table, write_job, write_json, write_table)


def top_grasp(z=0.01):
    pose = np.eye(4)
    pose[2, 3] = z
    return pose


def test_hand_built_table_round_trips_and_poseMarker_loads_it(tmp_path):
    grasps, meta = hand_built_table([top_grasp(), top_grasp(.02)], widths=[.03, .02], scores=[.4, .9],
                                    entry_depths=[.01, .02])
    write_table(tmp_path / "t", grasps, meta)
    table = read_table(tmp_path / "t")
    assert len(table) == 2
    assert table.passing_order().tolist() == [1, 0]
    assert np.allclose(table.grasps["entry_depth_m"], [.01, .02])
    # The vendored poseMarker loader accepts the same files next to a mesh.obj.
    (tmp_path / "t" / "mesh.obj").write_text(box_obj(.04, .04, .04))
    asset = load_asset(tmp_path / "t")
    assert len(asset) == 2 and asset.select(closure_ok=True, top_k=1).tolist() == [1]


def test_hand_built_contacts_follow_the_frame_contract():
    grasps, _ = hand_built_table([top_grasp()], widths=[.03], scores=[1.0])
    T = grasps["T_O_G"][0]
    contact0, contact1 = grasps["contact_points_O"][0]
    assert np.isclose((contact0 - T[:3, 3]) @ T[:3, 1], .015)   # +y points toward contact 0
    assert np.isclose((contact1 - T[:3, 3]) @ T[:3, 1], -.015)
    assert np.allclose(grasps["approach_O"][0], T[:3, 2])


def test_read_table_rejects_a_foreign_schema_and_a_missing_entry_depth(tmp_path):
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[1.0])
    write_table(tmp_path / "a", grasps, meta)
    write_json(tmp_path / "a" / "meta.json", {**meta, "schema": "other/1"})
    with pytest.raises(ValueError, match="schema"):
        read_table(tmp_path / "a")
    # Create a bad table by writing normally and then overwriting grasps.npz without entry_depth_m
    write_table(tmp_path / "b", grasps, meta)
    grasps_filtered = {k: v for k, v in grasps.items() if k != "entry_depth_m"}
    np.savez_compressed(tmp_path / "b" / "grasps.npz", **grasps_filtered)
    with pytest.raises(ValueError, match="entry_depth_m"):
        read_table(tmp_path / "b")


def test_write_table_rejects_missing_entry_depth(tmp_path):
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[1.0])
    del grasps["entry_depth_m"]
    with pytest.raises(ValueError, match="entry_depth_m"):
        write_table(tmp_path / "t", grasps, meta)


def test_write_table_validates_shapes(tmp_path):
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[1.0])
    grasps["score"] = np.array([1.0, 2.0])
    with pytest.raises(ValueError):
        write_table(tmp_path / "t", grasps, meta)


def test_object_id_pattern():
    assert OBJECT_ID.fullmatch("eu_plug_1124")
    for bad in ("", "EU", "a-b", "a" * 49, "../x"):
        assert not OBJECT_ID.fullmatch(bad)


def test_read_model_requires_keys_and_a_positive_scale(tmp_path):
    record = {"object_id": "box", "label": "盒子", "mesh_file": "mesh.obj", "mesh_scale_to_m": 0.001,
              "mesh_sha256": "0" * 64}
    write_json(tmp_path / "model.json", record)
    assert read_model(tmp_path)["label"] == "盒子"
    write_json(tmp_path / "model.json", {**record, "mesh_scale_to_m": 0})
    with pytest.raises(ValueError, match="mesh_scale_to_m"):
        read_model(tmp_path)
    write_json(tmp_path / "model.json", {k: v for k, v in record.items() if k != "mesh_file"})
    with pytest.raises(ValueError, match="mesh_file"):
        read_model(tmp_path)


def test_job_json_merges_fields(tmp_path):
    assert read_job(tmp_path) is None
    write_job(tmp_path, state="running", progress=0.1)
    write_job(tmp_path, progress=0.5, message="m")
    assert read_job(tmp_path) == {"state": "running", "progress": 0.5, "message": "m"}


def test_promote_swaps_the_enabled_symlink_and_keeps_three_copies(tmp_path):
    for score in (.1, .2, .3, .4):
        grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[score])
        write_table(tmp_path / "draft", grasps, meta)
        promote(tmp_path)
    enabled = tmp_path / "enabled"
    assert enabled.is_symlink() and not os.path.isabs(os.readlink(enabled))
    assert np.isclose(read_table(enabled).grasps["score"][0], .4)
    assert len(list((tmp_path / "tables").iterdir())) == 3


def test_promote_refuses_a_broken_draft_and_leaves_enabled_alone(tmp_path):
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[.5])
    write_table(tmp_path / "draft", grasps, meta)
    promote(tmp_path)
    (tmp_path / "draft" / "meta.json").write_text("{")
    with pytest.raises(ValueError):
        promote(tmp_path)
    assert np.isclose(read_table(tmp_path / "enabled").grasps["score"][0], .5)


def test_promote_moves_a_real_enabled_directory_aside(tmp_path):
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[.5])
    write_table(tmp_path / "enabled", grasps, meta)
    write_table(tmp_path / "draft", grasps, meta)
    promote(tmp_path)
    assert (tmp_path / "enabled").is_symlink()
    assert any(p.name.startswith("legacy-") for p in (tmp_path / "tables").iterdir())


def test_table_cache_reloads_on_change_and_checks_the_mesh(tmp_path):
    cache = TableCache()
    assert cache.get(tmp_path / "enabled", "a" * 64) == (None, None)
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[.5], mesh_sha256="a" * 64)
    write_table(tmp_path / "draft", grasps, meta)
    promote(tmp_path)
    table, problem = cache.get(tmp_path / "enabled", "a" * 64)
    assert problem is None and np.isclose(table.grasps["score"][0], .5)
    assert cache.get(tmp_path / "enabled", "a" * 64)[0] is table          # cached
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[.7], mesh_sha256="a" * 64)
    write_table(tmp_path / "draft", grasps, meta)
    promote(tmp_path)
    assert np.isclose(cache.get(tmp_path / "enabled", "a" * 64)[0].grasps["score"][0], .7)
    table, problem = cache.get(tmp_path / "enabled", "b" * 64)
    assert table is None and "网格" in problem
    (tmp_path / "enabled" / "meta.json").write_text("{")
    table, problem = cache.get(tmp_path / "enabled", "a" * 64)
    assert table is None and problem


def test_fixture_meshes_parse(tmp_path):
    path = tmp_path / "box.obj"
    path.write_text(box_obj(.04, .02, .01))
    mesh = load_obj(path)
    assert mesh.vertices.shape == (8, 3) and mesh.faces.shape == (12, 3)
    assert np.allclose(mesh.vertices.max(0) - mesh.vertices.min(0), [.04, .02, .01])
    assert len(mesh_sha256(path)) == 64


def _write_nan_table(directory, field_name):
    """Write a valid table then overwrite grasps.npz with NaN in one field, bypassing write_table validation."""
    import json as _json
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[.5], mesh_sha256="a" * 64)
    directory.mkdir(parents=True, exist_ok=True)
    arrays = {k: np.asarray(v, dtype=float) if np.asarray(v).dtype.kind == "f" else np.asarray(v)
              for k, v in grasps.items()}
    arr = arrays[field_name].copy().astype(float)
    arr.flat[0] = np.nan
    arrays[field_name] = arr
    np.savez_compressed(directory / "grasps.npz", **arrays)
    (directory / "meta.json").write_text(_json.dumps(meta))


def test_read_table_rejects_non_finite_values(tmp_path):
    for field_name in ("T_O_G", "contact_width_m", "score", "entry_depth_m"):
        d = tmp_path / f"nan_{field_name}"
        _write_nan_table(d, field_name)
        with pytest.raises(ValueError, match=field_name):
            read_table(d)


def test_table_cache_returns_problem_for_truncated_npz(tmp_path):
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[.5], mesh_sha256="a" * 64)
    write_table(tmp_path / "enabled", grasps, meta)
    data = (tmp_path / "enabled" / "grasps.npz").read_bytes()
    (tmp_path / "enabled" / "grasps.npz").write_bytes(data[:len(data) // 2])
    table, problem = TableCache().get(tmp_path / "enabled", "a" * 64)
    assert table is None and problem


def test_table_cache_returns_problem_for_enabled_as_file(tmp_path):
    enabled = tmp_path / "enabled"
    enabled.write_text("x")
    table, problem = TableCache().get(enabled, "a" * 64)
    assert table is None and problem


def test_table_cache_returns_problem_for_missing_meta(tmp_path):
    grasps, meta = hand_built_table([top_grasp()], widths=[.03], scores=[.5], mesh_sha256="a" * 64)
    write_table(tmp_path / "enabled", grasps, meta)
    (tmp_path / "enabled" / "meta.json").unlink()
    table, problem = TableCache().get(tmp_path / "enabled", "a" * 64)
    assert table is None and problem


def test_table_cache_reports_a_dangling_enabled_link(tmp_path):
    import os
    from pose6d_grasp_tables.table import TableCache
    os.symlink("tables/gone", tmp_path / "enabled")
    table, problem = TableCache().get(tmp_path / "enabled", "a" * 64)
    assert table is None and "链接目标不存在" in problem


def test_passing_order_puts_manual_rows_first(tmp_path):
    grasps, meta = hand_built_table([np.eye(4)] * 4, widths=[.02] * 4, scores=[.9, .5, .8, .7],
                                    closure_ok=[True, True, True, False])
    grasps["stage"] = np.array(["antipodal", "manual", "antipodal", "manual"], dtype="<U16")
    write_table(tmp_path / "t", grasps, meta)
    assert read_table(tmp_path / "t").passing_order().tolist() == [1, 0, 2]
