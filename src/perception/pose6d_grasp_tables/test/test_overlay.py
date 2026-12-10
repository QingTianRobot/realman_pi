from pathlib import Path
import os
from unittest.mock import patch

import numpy as np
import pytest
import yaml

from pose6d_grasp_tables.fixtures import box_obj, hand_built_table
from pose6d_grasp_tables.overlay import (EXCLUDED_REASON, exclusion_record, read_exclusions, rebuild_draft,
                                         write_annotations, write_exclusions)
from pose6d_grasp_tables.table import mesh_sha256, read_table, write_json, write_table

REPO_YAML = Path(__file__).resolve().parents[4] / "config/ros/pose6d_perception.yaml"
TOP = {"id": "m-0000abcd", "p": [.02, 0, 0], "q": [-.02, 0, 0], "approach": [0, 0, -1], "created_at": "x"}
FLIP = np.diag([-1.0, -1.0, 1.0, 1.0])     # roll twin of the identity grasp


def config(tmp_path):
    raw = yaml.safe_load(REPO_YAML.read_text(encoding="utf-8"))
    raw["grasp_tables"].update(n_samples=600, n_dense=4000, max_pairs=200, approach_steps=6)
    path = tmp_path / "pose6d_perception.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return path


def model(tmp_path, size_mm=40):
    directory = tmp_path / "models" / "box"
    directory.mkdir(parents=True)
    (directory / "mesh.obj").write_text(box_obj(size_mm, size_mm, size_mm))   # millimetres
    write_json(directory / "model.json", {"object_id": "box", "label": "盒子", "mesh_file": "mesh.obj",
                                          "mesh_scale_to_m": 0.001, "mesh_sha256": mesh_sha256(directory / "mesh.obj")})
    return directory


def shifted(z):
    T = np.eye(4)
    T[2, 3] = z
    return T


def auto_table(directory, poses, where="draft_auto"):
    grasps, meta = hand_built_table(poses, widths=[.04] * len(poses), scores=[.9 - .1 * i for i in range(len(poses))],
                                    mesh_sha256=mesh_sha256(directory / "mesh.obj"))
    meta["mesh_scale_to_m"] = 0.001
    write_table(directory / where, grasps, meta)


def test_rebuild_without_edits_copies_the_auto_table(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4), shifted(.005), shifted(.01)])
    counts = rebuild_draft(directory, config(tmp_path))
    draft = read_table(directory / "draft")
    assert len(draft) == 3 and counts["passing"] == 3 and counts["manual"] == 0 and counts["excluded"] == 0
    assert draft.grasps["source_id"].tolist() == [""] * 3 and draft.meta["overlay"] == {"annotations": 0, "exclusions": 0}


def test_manual_rows_come_first(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4), shifted(.005), shifted(.01)])
    write_annotations(directory, [TOP], None)
    counts = rebuild_draft(directory, config(tmp_path))
    draft = read_table(directory / "draft")
    first = draft.passing_order()[0]
    assert counts["manual"] == 18 and len(draft) == 3 + 18
    assert draft.grasps["stage"][first] == "manual" and draft.grasps["source_id"][first] == "m-0000abcd"
    assert draft.grasps["grasp_id"].tolist() == list(range(21))


def test_exclusions_match_both_rolls_and_survive_regeneration(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4), FLIP, shifted(.01)])
    write_exclusions(directory, [{"id": "x-0000abcd", **exclusion_record(np.eye(4)), "created_at": "x"}])
    counts = rebuild_draft(directory, config(tmp_path))
    draft = read_table(directory / "draft")
    assert draft.grasps["closure_ok"].tolist() == [False, False, True]
    assert draft.grasps["reject_reason"][0] == EXCLUDED_REASON
    assert counts["excluded"] == 2 and counts["rejected_by"][EXCLUDED_REASON] == 2
    auto_table(directory, [shifted(.01), np.eye(4), FLIP])          # "regenerated": new order, same poses
    rebuild_draft(directory, config(tmp_path))
    assert read_table(directory / "draft").grasps["closure_ok"].tolist() == [True, False, False]


def test_exclusion_tolerance(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [shifted(.0015), shifted(.0030)])
    write_exclusions(directory, [{"id": "x-0000abcd", **exclusion_record(np.eye(4)), "created_at": "x"}])
    rebuild_draft(directory, config(tmp_path))
    assert read_table(directory / "draft").grasps["closure_ok"].tolist() == [False, True]


def test_only_manual_rows_without_an_auto_table(tmp_path):
    directory = model(tmp_path)
    write_annotations(directory, [TOP], None)
    counts = rebuild_draft(directory, config(tmp_path))
    draft = read_table(directory / "draft")
    assert counts["manual"] == len(draft) == 18
    assert draft.meta["mesh_sha256"] == mesh_sha256(directory / "mesh.obj") and draft.meta["mesh_scale_to_m"] == 0.001
    assert draft.meta["generator"]["name"] == "pose6d_grasp_tables.manual"


def test_infeasible_annotation_is_skipped_with_a_caveat(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4)])
    write_annotations(directory, [{**TOP, "approach": [1, 0, 0]}], None)    # parallel to the closing axis
    counts = rebuild_draft(directory, config(tmp_path))
    draft = read_table(directory / "draft")
    assert len(draft) == 1 and counts["manual"] == 0
    assert any("m-0000abcd" in caveat for caveat in draft.meta["caveats"])


def test_nothing_to_write_removes_the_draft(tmp_path):
    directory = model(tmp_path)
    (directory / "draft").mkdir()
    counts = rebuild_draft(directory, config(tmp_path))
    assert counts["passing"] == 0 and not (directory / "draft").exists()


def test_a_draft_from_before_edits_is_adopted_as_the_auto_table(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4)], where="draft")
    rebuild_draft(directory, config(tmp_path))
    assert (directory / "draft_auto" / "meta.json").is_file()
    assert "overlay" in read_table(directory / "draft").meta


def test_malformed_edits_raise_and_keep_the_draft(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4)])
    rebuild_draft(directory, config(tmp_path))
    write_json(directory / "manual.json", {"annotations": [{"id": "bad"}]})
    with pytest.raises(ValueError):
        rebuild_draft(directory, config(tmp_path))
    write_json(directory / "manual.json", {"annotations": []})
    write_json(directory / "excluded.json", {"excluded": [{"id": "x-0000abcd", "centre": [0, 0, 0],
                                                            "axis": [0, 0, 0], "approach": [0, 0, 1]}]})
    with pytest.raises(ValueError):
        rebuild_draft(directory, config(tmp_path))
    assert len(read_table(directory / "draft")) == 1


def test_rename_failure_keeps_the_old_draft(tmp_path):
    """When the final rename fails, the old draft survives and no .draft* leftovers remain."""
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4)])
    rebuild_draft(directory, config(tmp_path))
    old_draft = read_table(directory / "draft")
    old_grasps_bytes = (directory / "draft" / "grasps.npz").read_bytes()

    # Add an exclusion so the rebuild would change the draft
    write_exclusions(directory, [{"id": "x-0000abcd", **exclusion_record(np.eye(4)), "created_at": "x"}])

    # Monkeypatch os.replace to fail only when moving staging to draft
    original_replace = os.replace
    def failing_replace(src, dst):
        src_path = Path(src)
        dst_path = Path(dst)
        if dst_path.name == "draft" and src_path.name.startswith(".draft."):
            raise OSError("Simulated rename failure")
        return original_replace(src, dst)

    with patch("os.replace", side_effect=failing_replace):
        with pytest.raises(OSError, match="Simulated rename failure"):
            rebuild_draft(directory, config(tmp_path))

    # Old draft should be intact
    assert (directory / "draft" / "grasps.npz").read_bytes() == old_grasps_bytes
    draft_after_fail = read_table(directory / "draft")
    assert len(draft_after_fail) == len(old_draft) and draft_after_fail.grasps["closure_ok"].tolist() == old_draft.grasps["closure_ok"].tolist()

    # No .draft* leftovers
    draft_files = list(directory.glob(".draft*"))
    assert len(draft_files) == 0, f"Found leftover draft files: {draft_files}"


def test_exclusions_only_apply_to_passing_rows(tmp_path):
    directory = model(tmp_path)
    grasps, meta = hand_built_table([np.eye(4), shifted(.01)], widths=[.04] * 2, scores=[.9, .8],
                                    closure_ok=[False, True], mesh_sha256=mesh_sha256(directory / "mesh.obj"))
    meta["counts"]["rejected_by"] = {"finger_overlaps_object_when_open": 1}
    meta["mesh_scale_to_m"] = 0.001
    write_table(directory / "draft_auto", grasps, meta)
    write_exclusions(directory, [{"id": "x-0000abcd", **exclusion_record(np.eye(4)), "created_at": "x"}])
    counts = rebuild_draft(directory, config(tmp_path))
    draft = read_table(directory / "draft")
    assert draft.grasps["reject_reason"].tolist() == ["finger_overlaps_object_when_open", ""]
    assert counts["excluded"] == 0 and EXCLUDED_REASON not in counts["rejected_by"]
    assert counts["passing"] == 1 and counts["rejected"] == 1


def test_every_rebuild_gets_a_new_revision(tmp_path):
    directory = model(tmp_path)
    auto_table(directory, [np.eye(4)])
    rebuild_draft(directory, config(tmp_path))
    first = read_table(directory / "draft").meta["revision"]
    rebuild_draft(directory, config(tmp_path))
    second = read_table(directory / "draft").meta["revision"]
    assert first and second and first != second


def test_exclusions_record_the_mesh_they_were_made_on(tmp_path):
    directory = model(tmp_path)
    assert read_exclusions(directory) == {"mesh_sha256": None, "excluded": []}
    record = {"id": "x-0000abcd", **exclusion_record(np.eye(4)), "created_at": "x"}
    write_exclusions(directory, [record], "a" * 64)
    assert read_exclusions(directory) == {"mesh_sha256": "a" * 64, "excluded": [record]}
    write_json(directory / "excluded.json", {"excluded": [record]})          # written before the sha was kept
    assert read_exclusions(directory) == {"mesh_sha256": None, "excluded": [record]}
