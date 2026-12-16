import os
from pathlib import Path

import numpy as np
import yaml

from pose6d_grasp_tables.fixtures import box_obj, hand_built_table
from pose6d_grasp_tables import job
from pose6d_grasp_tables.job import main, run
from pose6d_grasp_tables.table import mesh_sha256, read_job, read_table, write_json, write_table
from pose6d_grasp_tables.overlay import write_annotations

REPO_YAML = Path(__file__).resolve().parents[4] / "config/ros/pose6d_perception.yaml"


def config(tmp_path):
    raw = yaml.safe_load(REPO_YAML.read_text(encoding="utf-8"))
    raw["grasp_tables"].update(n_samples=600, n_dense=4000, max_pairs=200, approach_steps=6)
    path = tmp_path / "pose6d_perception.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return path


def model(tmp_path, size_mm, object_id="box"):
    directory = tmp_path / "models" / object_id
    directory.mkdir(parents=True)
    (directory / "mesh.obj").write_text(box_obj(size_mm, size_mm, size_mm))   # millimetres
    write_json(directory / "model.json", {"object_id": object_id, "label": "盒子", "mesh_file": "mesh.obj",
                                          "mesh_scale_to_m": 0.001, "mesh_sha256": mesh_sha256(directory / "mesh.obj")})
    return directory


def test_repo_config_has_grasp_tables():
    section = yaml.safe_load(REPO_YAML.read_text(encoding="utf-8"))["grasp_tables"]
    assert section["table_check_limit"] == 60 and section["friction_mu"] == 0.5


def test_job_writes_a_draft_and_finishes_done(tmp_path):
    directory = model(tmp_path, 40)
    record = run(directory, config(tmp_path))
    assert record["state"] == "done" and record["progress"] == 1.0
    assert record["counts"]["passing"] > 0
    table = read_table(directory / "draft")
    assert table.meta["object_id"] == "box" and table.meta["mesh_sha256"] == mesh_sha256(directory / "mesh.obj")
    normal_rays = table.grasps["closure_ok"] & (table.grasps["stage"] == "antipodal")   # support grasps: edges too
    assert normal_rays.any() and np.allclose(table.grasps["contact_width_m"][normal_rays], .04, atol=1e-6)
    assert not (directory / "enabled").exists()
    assert read_job(directory)["finished_at"]


def test_job_fails_without_passing_grasps_and_never_touches_enabled(tmp_path):
    directory = model(tmp_path, 120)
    grasps, meta = hand_built_table([np.eye(4)], widths=[.03], scores=[.5])
    write_table(directory / "enabled", grasps, meta)
    before = (directory / "enabled" / "grasps.npz").read_bytes()
    record = run(directory, config(tmp_path))
    assert record["state"] == "failed" and "没有通过筛选的抓取" in record["message"]
    assert not (directory / "draft").exists()
    assert (directory / "enabled" / "grasps.npz").read_bytes() == before


def test_job_fails_when_the_mesh_changed_since_upload(tmp_path):
    directory = model(tmp_path, 40)
    (directory / "mesh.obj").write_text(box_obj(30, 30, 30))
    record = run(directory, config(tmp_path))
    assert record["state"] == "failed" and "sha256" in record["message"]


def test_main_exit_code(tmp_path):
    directory = model(tmp_path, 40)
    assert main([str(directory), "--config", str(config(tmp_path))]) == 0
    assert main([str(tmp_path / "missing"), "--config", str(config(tmp_path))]) == 1
    assert os.path.isfile(directory / "job.json")


def test_a_failed_table_write_leaves_the_previous_draft_and_no_staging(tmp_path, monkeypatch):
    directory = model(tmp_path, 40)
    assert run(directory, config(tmp_path))["state"] == "done"
    before = (directory / "draft" / "grasps.npz").read_bytes()

    def broken(target, grasps, meta):
        Path(target).mkdir(parents=True)
        (Path(target) / "grasps.npz").write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(job, "write_table", broken)
    record = run(directory, config(tmp_path))
    assert record["state"] == "failed" and "disk full" in record["message"]
    assert (directory / "draft" / "grasps.npz").read_bytes() == before
    assert not list(directory.glob(".draft.*"))


def test_job_keeps_manual_annotations_in_the_draft(tmp_path):
    directory = model(tmp_path, 40)
    write_annotations(directory, [{"id": "m-0000abcd", "p": [.02, 0, 0], "q": [-.02, 0, 0],
                                   "approach": [0, 0, -1], "created_at": "x"}], None)
    record = run(directory, config(tmp_path))
    assert record["state"] == "done" and "人工" in record["message"] and record["counts"]["manual"] == 18
    assert (directory / "draft_auto" / "grasps.npz").is_file()
    draft = read_table(directory / "draft")
    assert draft.grasps["stage"][draft.passing_order()[0]] == "manual"
    assert len(draft) == len(read_table(directory / "draft_auto")) + 18


def test_a_failed_rebuild_after_generation_says_so(tmp_path, monkeypatch):
    directory = model(tmp_path, 40)

    def broken(model_dir, config_file):
        raise ValueError("manual.json 格式错误")

    monkeypatch.setattr(job, "rebuild_draft", broken)
    record = run(directory, config(tmp_path))
    assert record["state"] == "failed"
    assert record["message"] == "生成成功但重建草稿失败：manual.json 格式错误"
    assert (directory / "draft_auto" / "grasps.npz").is_file()
