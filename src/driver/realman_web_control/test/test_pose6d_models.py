import sys
import time

import numpy as np
import pytest
import yaml

from pose6d_grasp_tables.fixtures import box_obj, hand_built_table
from pose6d_grasp_tables.table import mesh_sha256, read_json, read_table, write_table
from realman_web_control.pose6d_models import ModelError, ModelStore


def config(tmp_path, models=None):
    path = tmp_path / "pose6d_perception.yaml"
    path.write_text(yaml.safe_dump({"models": models or {}, "vision": {"pose_ws_uri": "ws://127.0.0.1:9"}}))
    return path


def stub(script):
    return lambda directory, config_file: [sys.executable, "-c", script, str(directory)]


DONE = ("import json,sys,pathlib; d=pathlib.Path(sys.argv[1]); "
        "(d/'job.json').write_text(json.dumps({'state':'done','progress':1.0,'message':'ok'}))")


def store(tmp_path, models=None, script=DONE):
    root = tmp_path / "models"
    root.mkdir()
    return ModelStore(root, config(tmp_path, models), job_command=stub(script))


def wait_job(model_store, object_id, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = model_store.summary(object_id)["job"]
        if job and job["state"] in ("done", "failed"):
            return job
        time.sleep(.05)
    raise AssertionError("job did not finish")


def test_upload_registers_a_model_and_lists_it(tmp_path):
    s = store(tmp_path)
    summary = s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    assert summary["registered"] and summary["mesh_scale_to_m"] == .001 and summary["draft"] is None
    record = read_json(s.root / "cube" / "model.json")
    assert record["mesh_sha256"] == mesh_sha256(s.root / "cube" / "mesh.obj") and record["label"] == "方块"
    listing = s.list_models()
    assert [m["object_id"] for m in listing["models"]] == ["cube"] and listing["pose_server_models"] is None


@pytest.mark.parametrize("args, status, text", [
    (("Bad-Id", "x", "mm", b"v 0 0 0"), 400, "物体 ID"),
    (("cube", "x", "inch", b"v 0 0 0"), 400, "单位"),
    (("cube", "x", "mm", b""), 400, "空"),
    (("cube", "x", "mm", b"\xff\xfe\x00garbage"), 400, "OBJ"),
    (("cube", "x", "m", None), 400, "5–500"),
])
def test_upload_errors(tmp_path, args, status, text):
    s = store(tmp_path)
    object_id, label, unit, data = args
    data = box_obj(1, 1, 1).encode() if data is None else data
    with pytest.raises(ModelError) as error:
        s.create(object_id, label, unit, data, False)
    assert error.value.status == status and text in error.value.message
    assert not any(p.name.endswith(".obj") for p in s.root.iterdir())    # no stray upload file


def test_existing_id_needs_replace_and_replace_clears_tables(tmp_path):
    s = store(tmp_path)
    s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    with pytest.raises(ModelError) as error:
        s.create("cube", "方块", "mm", box_obj(30, 30, 30).encode(), False)
    assert error.value.status == 409
    (s.root / "cube" / "draft").mkdir()
    s.create("cube", "方块", "mm", box_obj(30, 30, 30).encode(), True)
    assert not (s.root / "cube" / "draft").exists()


def test_configured_models_cannot_be_replaced_but_can_be_generated(tmp_path):
    s = store(tmp_path, {"plug": {"label": "插头", "mesh_dir": "plug_dir", "mesh_file": "p.obj"}})
    (s.root / "plug_dir").mkdir()
    (s.root / "plug_dir" / "p.obj").write_text(box_obj(.03, .02, .01))
    with pytest.raises(ModelError) as error:
        s.create("plug", "x", "m", box_obj(.03, .02, .01).encode(), True)
    assert error.value.status == 409
    summary = s.start_job("plug")
    assert summary["configured"] and summary["job"]["state"] in ("queued", "running", "done")
    record = read_json(s.root / "plug_dir" / "model.json")
    assert record["object_id"] == "plug" and record["mesh_file"] == "p.obj" and record["mesh_scale_to_m"] == 1.0
    assert wait_job(s, "plug")["state"] == "done"


def test_only_one_job_runs_at_a_time(tmp_path):
    s = store(tmp_path, script="import time; time.sleep(2)")
    for name in ("a", "b"):
        s.create(name, name, "mm", box_obj(40, 40, 40).encode(), False)
    s.start_job("a")
    try:
        with pytest.raises(ModelError) as error:
            s.start_job("b")
        assert error.value.status == 409 and "a" in error.value.message
    finally:
        # Terminate the sleeping child so it does not outlive the test
        if s._process is not None:
            s._process.terminate()
            s._process.wait(timeout=5)


def test_a_crashed_job_is_reported_failed(tmp_path):
    s = store(tmp_path, script="import sys; sys.exit(3)")
    s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    s.start_job("cube")
    job = wait_job(s, "cube")
    assert job["state"] == "failed" and "3" in job["message"]


def draft(s, object_id, sha=None, scores=(.5, .9), scale=None):
    poses = [np.eye(4)] * len(scores)
    grasps, meta = hand_built_table(poses, widths=[.03] * len(scores), scores=list(scores),
                                    mesh_sha256=sha or mesh_sha256(s.root / object_id / "mesh.obj"))
    meta["mesh_scale_to_m"] = s.summary(object_id)["mesh_scale_to_m"] if scale is None else scale
    write_table(s.root / object_id / "draft", grasps, meta)


def test_enable_promotes_the_draft_and_refuses_a_stale_one(tmp_path):
    s = store(tmp_path)
    s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    with pytest.raises(ModelError) as error:
        s.enable("cube")
    assert error.value.status == 409
    draft(s, "cube")
    summary = s.enable("cube")
    assert summary["enabled"]["passing"] == 2 and (s.root / "cube" / "enabled").is_symlink()
    assert len(read_table(s.root / "cube" / "enabled")) == 2
    draft(s, "cube", sha="f" * 64)
    assert s.summary("cube")["draft"]["stale"] is True
    with pytest.raises(ModelError) as error:
        s.enable("cube")
    assert error.value.status == 409 and "网格" in error.value.message


def test_table_preview_returns_the_best_first(tmp_path):
    s = store(tmp_path)
    s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    draft(s, "cube", scores=(.2, .9, .5))
    preview = s.table_preview("cube", "draft", 2)
    assert [g["score"] for g in preview["grasps"]] == [.9, .5]
    assert len(preview["grasps"][0]["T_O_G"]) == 4 and preview["mesh_scale_to_m"] == .001
    assert preview["grasps"][0]["pad_offset_m"] == 0.0
    with pytest.raises(ModelError) as error:
        s.table_preview("cube", "enabled", 10)
    assert error.value.status == 404
    with pytest.raises(ModelError):
        s.table_preview("cube", "other", 10)


def test_missing_models_root_is_service_unavailable(tmp_path):
    s = ModelStore(tmp_path / "absent", config(tmp_path))
    assert s.list_models()["models"] == []
    with pytest.raises(ModelError) as error:
        s.create("cube", "x", "mm", box_obj(40, 40, 40).encode(), False)
    assert error.value.status == 503


def test_create_refuses_configured_mesh_dir_as_id(tmp_path):
    """create() must refuse ids equal to any configured mesh_dir, not just configured keys."""
    s = store(tmp_path, {"plug": {"label": "插头", "mesh_dir": "plug_dir", "mesh_file": "p.obj"}})
    (s.root / "plug_dir").mkdir()
    (s.root / "plug_dir" / "p.obj").write_text(box_obj(.03, .02, .01))
    with pytest.raises(ModelError) as error:
        s.create("plug_dir", "x", "m", box_obj(.03, .02, .01).encode(), True)
    assert error.value.status == 409
    # Vendor mesh must still be intact
    assert (s.root / "plug_dir" / "p.obj").exists()


def test_create_refuses_symlink_directory(tmp_path):
    """create() must not rmtree a symlink directory."""
    s = store(tmp_path)
    target = tmp_path / "external"
    target.mkdir()
    (s.root / "myid").symlink_to(target)
    with pytest.raises(ModelError) as error:
        s.create("myid", "x", "m", box_obj(.03, .02, .01).encode(), True)
    assert error.value.status == 409
    assert (s.root / "myid").is_symlink()   # symlink must still exist


def test_create_refuses_replace_without_model_json(tmp_path):
    """replace=True on a directory that lacks a valid model.json must be refused."""
    s = store(tmp_path)
    (s.root / "foreign").mkdir()
    with pytest.raises(ModelError) as error:
        s.create("foreign", "x", "m", box_obj(.03, .02, .01).encode(), True)
    assert error.value.status == 409


def test_obj_parse_error_does_not_leak_temp_path(tmp_path):
    """ModelError messages from OBJ parse failures must not expose the upload temp path."""
    s = store(tmp_path)
    with pytest.raises(ModelError) as error:
        s.create("x", "x", "m", b"not valid obj\n", False)
    assert "/models/.upload-" not in error.value.message
    assert str(s.root) not in error.value.message


def test_configured_summary_reflects_config_values(tmp_path):
    """summary() for a configured model must use current label/mesh_scale_to_m from config."""
    s = store(tmp_path, {"plug": {"label": "插头", "mesh_dir": "plug_dir",
                                  "mesh_file": "p.obj", "mesh_scale_to_m": 0.001}})
    (s.root / "plug_dir").mkdir()
    (s.root / "plug_dir" / "p.obj").write_text(box_obj(.03, .02, .01))
    summary = s.summary("plug")
    assert summary["label"] == "插头" and summary["mesh_scale_to_m"] == 0.001


def test_configured_model_json_rebuilt_before_job(tmp_path):
    """start_job() for a configured model must rebuild model.json with the current mesh sha."""
    s = store(tmp_path, {"plug": {"label": "插头", "mesh_dir": "plug_dir", "mesh_file": "p.obj"}})
    (s.root / "plug_dir").mkdir()
    mesh = s.root / "plug_dir" / "p.obj"
    mesh.write_text(box_obj(.03, .02, .01))
    # Write a stale model.json with wrong sha
    import json
    (s.root / "plug_dir" / "model.json").write_text(json.dumps({
        "object_id": "plug", "label": "old", "mesh_file": "p.obj",
        "mesh_scale_to_m": 1.0, "mesh_sha256": "deadbeef" * 8}))
    s.start_job("plug")
    record = read_json(s.root / "plug_dir" / "model.json")
    assert record["mesh_sha256"] == mesh_sha256(mesh)
    assert wait_job(s, "plug")["state"] == "done"


def test_default_job_command_shape(tmp_path):
    """_default_job_command returns [sys.executable, '-m', 'pose6d_grasp_tables.job', <dir>, '--config', <cfg>]."""
    from realman_web_control.pose6d_models import _default_job_command

    directory = tmp_path / "mymodel"
    config_file = tmp_path / "config.yaml"
    cmd = _default_job_command(directory, config_file)
    assert cmd == [sys.executable, "-m", "pose6d_grasp_tables.job", str(directory),
                   "--config", str(config_file)]


OBJ = "v 0 0 0\nv 0.05 0 0\nv 0 0.05 0\nv 0 0 0.05\nf 1 2 3\nf 1 2 4\n"


@pytest.mark.parametrize("later_config", [
    "models:\n  eu_plug: [broken\n",                       # YAML error while the file is being edited
    "models: {}\n",                                       # entry removed from the config
    "models:\n  other:\n    label: y\n    mesh_dir: eu_plug/\n    mesh_file: vendor.obj\n",   # trailing slash
])
def test_replace_never_reaches_a_vendor_mesh_dir(tmp_path, later_config):
    s = store(tmp_path, {"eu_plug": {"label": "x", "mesh_dir": "eu_plug", "mesh_file": "vendor.obj"}},
              script="pass")
    vendor = s.root / "eu_plug"
    vendor.mkdir()
    (vendor / "vendor.obj").write_text(OBJ)
    (vendor / "vendor_grasps.json").write_text("{}")
    s.start_job("eu_plug")
    s._process.wait()
    assert (vendor / "model.json").is_file()              # the configured rebuild wrote a model.json
    s.config_file.write_text(later_config)
    with pytest.raises(ModelError) as error:
        s.create("eu_plug", "x", "m", OBJ.encode(), True)
    assert error.value.status in (409, 503)
    assert (vendor / "vendor.obj").read_text() == OBJ and (vendor / "vendor_grasps.json").exists()


def test_replace_of_an_upload_keeps_files_it_did_not_create(tmp_path):
    s = store(tmp_path)
    s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    (s.root / "cube" / "notes.txt").write_text("keep")
    s.create("cube", "方块", "mm", box_obj(30, 30, 30).encode(), True)
    assert (s.root / "cube" / "notes.txt").read_text() == "keep"
    assert read_json(s.root / "cube" / "model.json")["source"] == "upload"


def test_configured_model_json_rebuilt_with_new_scale_before_job(tmp_path):
    """start_job() must rebuild model.json from the current config — not from a stale model.json.

    Reproduces the bug where scale 0.001 stayed 0.001 even after the config changed to 0.01:
    _ensure_model_json used to call _record() first which preferred the old model.json.
    """
    import json
    s = store(tmp_path, {"plug": {"label": "插头", "mesh_dir": "plug_dir",
                                  "mesh_file": "p.obj", "mesh_scale_to_m": 0.01}})
    (s.root / "plug_dir").mkdir()
    mesh = s.root / "plug_dir" / "p.obj"
    mesh.write_text(box_obj(.03, .02, .01))
    # Stale model.json from a previous job with the OLD scale (0.001).
    (s.root / "plug_dir" / "model.json").write_text(json.dumps({
        "object_id": "plug", "label": "插头", "mesh_file": "p.obj",
        "mesh_scale_to_m": 0.001, "mesh_sha256": "deadbeef" * 8}))
    s.start_job("plug")
    record = read_json(s.root / "plug_dir" / "model.json")
    # model.json must now have the new scale from config, not the old 0.001
    assert record["mesh_scale_to_m"] == 0.01
    assert record["mesh_sha256"] == mesh_sha256(mesh)
    assert wait_job(s, "plug")["state"] == "done"


def test_table_preview_scale_comes_from_meta(tmp_path):
    """table_preview() must return the scale stored in meta.json (from generation), not from model.json."""
    s = store(tmp_path, {"plug": {"label": "插头", "mesh_dir": "plug_dir",
                                  "mesh_file": "p.obj", "mesh_scale_to_m": 0.01}})
    (s.root / "plug_dir").mkdir()
    mesh = s.root / "plug_dir" / "p.obj"
    mesh.write_text(box_obj(.03, .02, .01))
    # Write a draft table whose meta says scale=0.001 (the scale used at generation time).
    sha = mesh_sha256(mesh)
    poses = [np.eye(4)]
    grasps, meta = hand_built_table(poses, widths=[.03], scores=[.5], mesh_sha256=sha)
    meta = dict(meta)
    meta["mesh_scale_to_m"] = 0.001   # explicitly set the scale the table was generated with
    write_table(s.root / "plug_dir" / "draft", grasps, meta)
    preview = s.table_preview("plug", "draft", 10)
    assert preview["mesh_scale_to_m"] == 0.001   # from meta, not from config (0.01)


def test_upload_rejects_nan_in_unused_vertex(tmp_path):
    """create() must reject an OBJ that has a NaN vertex, even if it is not used by any face."""
    s = store(tmp_path)
    # A valid triangle plus an unused v nan nan nan
    nan_obj = "v 0 0 0\nv 0.05 0 0\nv 0 0.05 0\nv 0 0 0.05\nv nan nan nan\nf 1 2 3\nf 1 2 4\n"
    with pytest.raises(ModelError) as error:
        s.create("cube", "方块", "m", nan_obj.encode(), False)
    assert error.value.status == 400 and "非有限" in error.value.message


def test_a_draft_generated_at_another_scale_is_stale_and_cannot_be_enabled(tmp_path):
    s = store(tmp_path)
    s.create("cube", "方块", "mm", box_obj(40, 40, 40).encode(), False)
    draft(s, "cube", scale=.01)                            # generated while the unit was cm
    assert s.summary("cube")["draft"]["stale"] is True
    with pytest.raises(ModelError) as error:
        s.enable("cube")
    assert error.value.status == 409 and "单位" in error.value.message
