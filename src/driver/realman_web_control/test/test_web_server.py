import asyncio
import json
from pathlib import Path

import pytest
import yaml
from aiohttp import web

from realman_web_control.web_server import WebControlServer, WebServerConfig, load_server_config


def test_input_mode_timing_is_loaded_from_root_config_without_runtime_defaults(tmp_path):
    config_file = Path(__file__).resolve().parents[4] / "config/ros/realman_web_control.yaml"
    document = yaml.safe_load(config_file.read_text())
    document["input_mode"] = {"discovery_period_sec": 0.75, "web_override_timeout_sec": 2.5}
    path = tmp_path / "web.yaml"
    path.write_text(yaml.safe_dump(document))
    config = load_server_config(path)
    assert config.discovery_period_sec == 0.75
    assert config.web_override_timeout_sec == 2.5


@pytest.mark.parametrize("field", ["discovery_period_sec", "web_override_timeout_sec"])
@pytest.mark.parametrize("value", [None, 0, -1, float("nan"), float("inf"), True, "1.0"])
def test_input_mode_timing_rejects_missing_nonfinite_and_nonpositive_values(tmp_path, field, value):
    document = {"server": {"bind_host": "127.0.0.1", "allowed_origins": ["same-origin"]},
                "input_mode": {"discovery_period_sec": 1.0, "web_override_timeout_sec": 5.0}}
    if value is None:
        del document["input_mode"][field]
    else:
        document["input_mode"][field] = value
    path = tmp_path / "web.yaml"
    path.write_text(yaml.safe_dump(document))
    with pytest.raises(ValueError, match=field):
        load_server_config(path)


class FakeLogger:
    def error(self, _message):
        pass


class FakeRequest:
    def __init__(self, path: str = "", query: dict[str, str] | None = None):
        self.match_info = {"path": path}
        self.query = query or {}


def _server(static_root: Path) -> WebControlServer:
    config = WebServerConfig(
        bind_host="127.0.0.1",
        port=8765,
        allowed_origins=("same-origin",),
        max_clients=8,
        max_message_bytes=65536,
        discovery_period_sec=1.0,
        web_override_timeout_sec=5.0,
    )
    return WebControlServer(
        config=config,
        manifest={"robots": []},
        static_root=static_root,
        description_root=static_root,
        calibration_config_file=static_root / "calibration.yaml",
        calibration_log_root=static_root / "logs",
        on_command=lambda *_args: None,
        on_client_connected=None,
        logger=FakeLogger(),
    )


def test_static_root_serves_index_when_index_is_symlink(tmp_path):
    static_root = tmp_path / "static"
    static_root.mkdir()
    target_dir = tmp_path / "built"
    target_dir.mkdir()
    (target_dir / "index.html").write_text("ok", encoding="utf-8")
    (static_root / "index.html").symlink_to(target_dir / "index.html")

    response = asyncio.run(_server(static_root)._static_asset(FakeRequest("")))

    assert response.status == 200


def test_web_control_is_open_without_browser_authentication(tmp_path):
    static_root = tmp_path / "static"
    static_root.mkdir()
    (static_root / "index.html").write_text("ok", encoding="utf-8")

    assert _server(static_root).read_only is False


def test_static_root_rejects_parent_traversal(tmp_path):
    static_root = tmp_path / "static"
    static_root.mkdir()
    (static_root / "index.html").write_text("ok", encoding="utf-8")

    with pytest.raises(web.HTTPNotFound):
        asyncio.run(_server(static_root)._static_asset(FakeRequest("../package.xml")))


def test_calibration_preview_is_limited_to_log_root(tmp_path):
    static_root = tmp_path / "static"
    static_root.mkdir()
    (static_root / "index.html").write_text("ok", encoding="utf-8")
    logs = static_root / "logs" / "session-1"
    logs.mkdir(parents=True)
    preview = logs / "l-preview.png"
    preview.write_bytes(b"png")
    response = asyncio.run(
        _server(static_root)._calibration_preview(FakeRequest("session-1/l-preview.png"))
    )
    assert response.status == 200

    with pytest.raises(web.HTTPNotFound):
        asyncio.run(_server(static_root)._calibration_preview(FakeRequest("../index.html")))


def test_calibration_sessions_list_only_valid_sessions_and_sample_counts(tmp_path):
    static_root = tmp_path / "static"
    static_root.mkdir()
    (static_root / "index.html").write_text("ok", encoding="utf-8")
    session = static_root / "logs" / "camera_calibration" / "session-20260821T102303.053863Z"
    batch = session / "batches" / "20260821T102303.053863Z"
    batch.mkdir(parents=True)
    for arm in ("l", "m", "r"):
        (batch / f"{arm}-0000.json").write_text(
            json.dumps({"sample_id": f"{arm}-0000-example", "base_to_tool": [[1.0]]}),
            encoding="utf-8",
        )
    (session / "calibration_result.json").write_text("{}", encoding="utf-8")
    ignored = static_root / "logs" / "camera_calibration" / "not-a-session"
    ignored.mkdir()

    response = asyncio.run(_server(static_root)._calibration_sessions(FakeRequest()))

    payload = json.loads(response.body)
    assert len(payload["sessions"]) == 1
    listed = payload["sessions"][0]
    assert listed["session_id"] == "session-20260821T102303.053863Z"
    assert listed["sample_counts"] == {"l": 1, "m": 1, "r": 1}
    assert listed["solved"] is True
    assert listed["created_at"].endswith("+00:00")


def test_calibration_session_counts_follow_the_configured_arms_and_fixed_cameras(tmp_path):
    static_root = tmp_path / "static"
    static_root.mkdir()
    (static_root / "index.html").write_text("ok", encoding="utf-8")
    (static_root / "calibration.yaml").write_text(
        "sampling: {required_arms: [l, r]}\n"
        "cameras:\n  left: {arm_id: l}\n  right: {arm_id: r}\n  global: {fixed: true}\n",
        encoding="utf-8",
    )
    batch = static_root / "logs" / "camera_calibration" / "session-20261207T102303.053863Z" / "batches" / "b1"
    batch.mkdir(parents=True)
    samples = {
        "l-0000-b1": {"base_to_tool": [[1.0]]},
        "r-0000-b1": {"base_to_tool": [[1.0]]},
        "global-0000-b1": {"link_to_optical": [[1.0]]},
        "global-0001-b1": {},  # incomplete fixed-camera sample is not counted
        "m-0000-b1": {"base_to_tool": [[1.0]]},  # arm outside this calibration is not counted
    }
    for sample_id, body in samples.items():
        (batch / f"{sample_id}.json").write_text(json.dumps({"sample_id": sample_id, **body}), encoding="utf-8")

    response = asyncio.run(_server(static_root)._calibration_sessions(FakeRequest()))

    listed = json.loads(response.body)["sessions"][0]
    assert listed["sample_counts"] == {"l": 1, "r": 1, "global": 1}


def test_calibration_session_cleanup_and_explicit_delete_are_scoped_to_sessions(tmp_path):
    static_root = tmp_path / "static"
    static_root.mkdir()
    (static_root / "index.html").write_text("ok", encoding="utf-8")
    sessions_root = static_root / "logs" / "camera_calibration"
    empty = sessions_root / "session-20260821T100000.000000Z"
    kept = sessions_root / "session-20260821T100001.000000Z"
    (empty / "attempts").mkdir(parents=True)
    batch = kept / "batches" / "batch-1"
    batch.mkdir(parents=True)
    (batch / "l-0000.json").write_text(
        json.dumps({"sample_id": "l-0000-example", "base_to_tool": [[1.0]]}),
        encoding="utf-8",
    )
    server = _server(static_root)

    response = asyncio.run(server._calibration_sessions(FakeRequest(query={"delete_empty": "true"})))

    payload = json.loads(response.body)
    assert payload["deleted_session_ids"] == [empty.name]
    assert [session["session_id"] for session in payload["sessions"]] == [kept.name]
    assert not empty.exists()
    deleted = asyncio.run(
        server._delete_calibration_session(
            type("Request", (), {"match_info": {"session_id": kept.name}})()
        )
    )
    assert json.loads(deleted.body) == {"deleted_session_id": kept.name}
    assert not kept.exists()

    with pytest.raises(web.HTTPNotFound):
        asyncio.run(
            server._delete_calibration_session(
                type("Request", (), {"match_info": {"session_id": "../outside"}})()
            )
        )


def _write_config(tmp_path, extra):
    document = {
        "server": {"bind_host": "127.0.0.1", "port": 8765, "allowed_origins": ["same-origin"]},
        "input_mode": {"discovery_period_sec": 1.0, "web_override_timeout_sec": 5.0},
        **extra,
    }
    path = tmp_path / "web.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def test_pika_switch_is_hidden_without_a_block(tmp_path):
    assert load_server_config(_write_config(tmp_path, {})).pika_helper_url == ""


def test_pika_switch_block_is_loaded(tmp_path):
    config = load_server_config(_write_config(tmp_path, {"pika_switch": {
        "helper_url": "http://127.0.0.1:8783/", "helper_timeout_sec": 25.0, "input_fresh_ms": 400,
        "input_wait_timeout_sec": 30.0, "status_poll_sec": 2.0, "mode_switch_timeout_sec": 150.0,
        "mode": "pikavelocity", "off_mode": "none",
    }}))
    assert config.pika_helper_url == "http://127.0.0.1:8783"
    assert config.pika_input_fresh_ms == 400.0
    assert (config.pika_mode, config.pika_off_mode) == ("pikavelocity", "none")
    assert config.pika_off_mode_timeout_sec == 10.0  # default


def test_pika_off_mode_timeout_is_loaded(tmp_path):
    config = load_server_config(_write_config(tmp_path, {"pika_switch": {
        "helper_url": "http://127.0.0.1:8783", "off_mode_timeout_sec": 7,
    }}))
    assert config.pika_off_mode_timeout_sec == 7.0


@pytest.mark.parametrize("bad", [
    {"helper_url": "ftp://x"}, {"helper_url": "http://127.0.0.1:8783", "input_fresh_ms": 0},
    {"helper_url": "http://127.0.0.1:8783", "mode": "Pika Velocity"},
    {"helper_url": "http://127.0.0.1:8783", "off_mode_timeout_sec": 0},
    {"helper_url": "http://127.0.0.1:8783", "off_mode_timeout_sec": True},
])
def test_pika_switch_block_is_validated(tmp_path, bad):
    with pytest.raises(ValueError, match="pika_switch"):
        load_server_config(_write_config(tmp_path, {"pika_switch": bad}))


def test_repo_config_enables_the_pika_switch():
    from pathlib import Path
    root = Path(__file__).resolve().parents[4]
    config = load_server_config(root / "config/ros/realman_web_control.yaml")
    assert config.pika_helper_url == "http://127.0.0.1:8783"
    # Worst helper start: status_timeout_sec 5 + timeout_sec 20 + status 5 (config/docker/pika_helper.json).
    assert config.pika_helper_timeout_sec > 30
    assert config.pika_off_mode_timeout_sec == 10.0


def _pose6d_server(tmp_path: Path) -> WebControlServer:
    static_root = tmp_path / "static"
    static_root.mkdir()
    server = _server(static_root)
    config = Path(__file__).resolve().parents[4] / "config/ros/pose6d_perception.yaml"
    server.pose6d_config_file = config
    return server


class FakeRunRequest:
    def __init__(self, run_id: str, name: str):
        self.match_info = {"run_id": run_id, "name": name}
        self.query = {}


def test_pose6d_config_lists_arms_objects_and_debug_settings(tmp_path):
    response = asyncio.run(_pose6d_server(tmp_path)._pose6d_config(FakeRequest()))
    payload = json.loads(response.body)
    assert payload["default_arm"] in payload["arms"]
    assert payload["arms"] == ["l", "r"] and payload["served_profiles"] == ["right_wrist", "left_wrist"]
    assert payload["default_object_id"] in payload["object_ids"]
    assert payload["output_subdirectory"] == "pose6d" and payload["debug_enabled"] is True


def test_pose6d_runs_list_newest_complete_bundles_and_serve_whitelisted_files(tmp_path):
    server = _pose6d_server(tmp_path)
    root = tmp_path / "static" / "logs" / "pose6d"
    older, newer, partial = "20261207T010000_000Z-aaaaaaaa", "20261207T020000_000Z-bbbbbbbb", "20261207T030000_000Z-cccccccc"
    for run_id, reason in ((older, "no_object"), (newer, "ok")):
        (root / run_id).mkdir(parents=True)
        (root / run_id / "report.json").write_text(json.dumps({
            "run_id": run_id, "arm_id": "r", "object_id": "plug", "duration_sec": 1.5,
            "outcome": {"reason": reason, "message": "m", "candidate_count": 1},
            "instances": [{"instance_id": "x"}], "images": ["yolo.jpg"]}), encoding="utf-8")
        (root / run_id / "yolo.jpg").write_bytes(b"\xff\xd8jpeg")
    (root / partial).mkdir()  # no report.json yet
    (root / "not-a-run").mkdir()

    payload = json.loads(asyncio.run(server._pose6d_runs(FakeRequest())).body)
    assert [run["run_id"] for run in payload["runs"]] == [newer, older]
    assert payload["runs"][0]["reason"] == "ok" and payload["runs"][0]["instance_count"] == 1

    response = asyncio.run(server._pose6d_run_file(FakeRunRequest(newer, "yolo.jpg")))
    assert Path(response._path).name == "yolo.jpg"
    for run_id, name in ((newer, "../report.json"), (newer, "secret.txt"), ("../x", "report.json"), (partial, "report.json")):
        with pytest.raises(web.HTTPNotFound):
            asyncio.run(server._pose6d_run_file(FakeRunRequest(run_id, name)))


class FakeContent:
    def __init__(self, data: bytes):
        self.data = data

    async def iter_chunked(self, size):
        for start in range(0, len(self.data), size):
            yield self.data[start:start + size]


class FakeUploadRequest:
    def __init__(self, data: bytes, query: dict[str, str], object_id: str = ""):
        self.content = FakeContent(data)
        self.query = query
        self.headers = {}
        self.match_info = {"object_id": object_id}


def test_pose6d_model_routes_upload_list_and_report_errors(tmp_path):
    from pose6d_grasp_tables.fixtures import box_obj

    server = _pose6d_server(tmp_path)
    models_root = tmp_path / "models"
    models_root.mkdir()
    server.set_pose6d_model_root(models_root)
    response = asyncio.run(server._pose6d_model_upload(FakeUploadRequest(
        box_obj(40, 40, 40).encode(), {"object_id": "cube", "label": "方块", "unit": "mm"})))
    assert response.status == 200 and json.loads(response.body)["object_id"] == "cube"
    listing = json.loads(asyncio.run(server._pose6d_models(FakeRequest())).body)
    assert "cube" in [m["object_id"] for m in listing["models"]]
    response = asyncio.run(server._pose6d_model_upload(FakeUploadRequest(b"", {"object_id": "BAD"})))
    assert response.status == 400 and "物体 ID" in json.loads(response.body)["error"]
    response = asyncio.run(server._pose6d_model_enable(FakeUploadRequest(b"", {}, "cube")))
    assert response.status == 409


class FakeBadOriginRequest(FakeUploadRequest):
    """Like FakeUploadRequest but carries a cross-origin Origin header."""
    scheme = "http"
    host = "127.0.0.1:8765"

    def __init__(self, data: bytes, query: dict[str, str], object_id: str = ""):
        super().__init__(data, query, object_id)
        self.headers = {"Origin": "http://evil.example.com"}


def _pose6d_server_with_models(tmp_path):
    """Return a server that has a model 'cube' already uploaded."""
    from pose6d_grasp_tables.fixtures import box_obj, hand_built_table
    from pose6d_grasp_tables.table import write_table, mesh_sha256

    server = _pose6d_server(tmp_path)
    models_root = tmp_path / "models"
    models_root.mkdir()
    server.set_pose6d_model_root(models_root)
    asyncio.run(server._pose6d_model_upload(FakeUploadRequest(
        box_obj(40, 40, 40).encode(), {"object_id": "cube", "label": "方块", "unit": "mm"})))
    # Write a draft table so table / enable routes can be exercised
    cube_dir = models_root / "cube"
    import numpy as np
    poses = [np.eye(4)]
    grasps, meta = hand_built_table(poses, widths=[.03], scores=[.8],
                                    mesh_sha256=mesh_sha256(cube_dir / "mesh.obj"))
    write_table(cube_dir / "draft", grasps, meta)
    return server, models_root


def test_pose6d_model_mesh_route(tmp_path):
    server, _ = _pose6d_server_with_models(tmp_path)
    response = asyncio.run(server._pose6d_model_mesh(FakeUploadRequest(b"", {}, "cube")))
    # FileResponse — check the path name
    assert Path(response._path).name == "mesh.obj"
    assert response.headers.get("Cache-Control") == "no-store"


def test_pose6d_model_table_route(tmp_path):
    server, _ = _pose6d_server_with_models(tmp_path)
    req = type("R", (), {"match_info": {"object_id": "cube"},
                         "query": {"which": "draft", "top": "10"}})()
    response = asyncio.run(server._pose6d_model_table(req))
    payload = json.loads(response.body)
    assert payload["which"] == "draft" and len(payload["grasps"]) == 1


def test_pose6d_model_generate_route(tmp_path):
    server, _ = _pose6d_server_with_models(tmp_path)
    response = asyncio.run(server._pose6d_model_generate(FakeUploadRequest(b"", {}, "cube")))
    payload = json.loads(response.body)
    assert payload["job"]["state"] in ("queued", "running", "done", "failed")
    if server.pose6d_models._process is not None:
        server.pose6d_models._process.terminate()
        server.pose6d_models._process.wait(timeout=5)


def test_pose6d_post_routes_reject_bad_origin(tmp_path):
    server, _ = _pose6d_server_with_models(tmp_path)

    with pytest.raises(web.HTTPForbidden):
        asyncio.run(server._pose6d_model_generate(FakeBadOriginRequest(b"", {}, "cube")))

    with pytest.raises(web.HTTPForbidden):
        asyncio.run(server._pose6d_model_enable(FakeBadOriginRequest(b"", {}, "cube")))

    with pytest.raises(web.HTTPForbidden):
        asyncio.run(server._pose6d_model_upload(FakeBadOriginRequest(b"", {"object_id": "cube"})))


class FakeJsonRequest:
    scheme = "http"
    host = "127.0.0.1:8765"

    def __init__(self, body, object_id="cube", item_id="", origin=None):
        self._body = body
        self.query = {}
        self.headers = {"Origin": origin} if origin else {}
        self.match_info = {"object_id": object_id, "item_id": item_id}

    async def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def test_pose6d_manual_and_exclusion_routes(tmp_path):
    server, _ = _pose6d_server_with_models(tmp_path)
    top = {"p": [.02, 0, 0], "q": [-.02, 0, 0], "approach": [0, 0, -1]}
    preview = json.loads(asyncio.run(server._pose6d_manual_preview(FakeJsonRequest(top))).body)
    assert preview["feasible"] is True and len(preview["neighbours"]) == 8
    response = asyncio.run(server._pose6d_manual_preview(FakeJsonRequest(ValueError("not json"))))
    assert response.status == 400 and "JSON" in json.loads(response.body)["error"]
    saved = json.loads(asyncio.run(server._pose6d_manual_add(FakeJsonRequest(top))).body)
    annotation_id = saved["annotation"]["id"]
    listing = json.loads(asyncio.run(server._pose6d_manual_list(FakeJsonRequest(None))).body)
    assert [a["id"] for a in listing["annotations"]] == [annotation_id]
    req = type("R", (), {"match_info": {"object_id": "cube"}, "query": {"which": "draft", "top": "1"}})()
    draft_version = json.loads(asyncio.run(server._pose6d_model_table(req)).body)["draft_version"]
    response = asyncio.run(server._pose6d_exclude(FakeJsonRequest({"grasp_indices": [0], "draft_version": "old"})))
    assert response.status == 409
    excluded = json.loads(asyncio.run(server._pose6d_exclude(
        FakeJsonRequest({"grasp_indices": [0], "draft_version": draft_version}))).body)
    assert len(excluded["added"]) == 1
    listed = json.loads(asyncio.run(server._pose6d_excluded_list(FakeJsonRequest(None))).body)
    assert [x["id"] for x in listed["excluded"]] == excluded["added"]
    req = type("R", (), {"match_info": {"object_id": "cube"},
                         "query": {"which": "draft", "top": "50", "include_excluded": "1"}})()
    table = json.loads(asyncio.run(server._pose6d_model_table(req)).body)
    assert table["grasps"][0]["stage"] == "manual" and any(g["excluded"] for g in table["grasps"])
    restored = json.loads(asyncio.run(server._pose6d_restore(
        FakeJsonRequest(None, item_id=excluded["added"][0]))).body)
    assert restored["excluded"] == []
    assert asyncio.run(server._pose6d_manual_delete(FakeJsonRequest(None, item_id=annotation_id))).status == 200
    assert asyncio.run(server._pose6d_manual_delete(FakeJsonRequest(None, item_id="m-00000000"))).status == 404


def test_pose6d_edit_routes_reject_bad_origin(tmp_path):
    from aiohttp import web

    server, _ = _pose6d_server_with_models(tmp_path)
    evil = "http://evil.example.com"
    for handler, body in ((server._pose6d_manual_preview, {}), (server._pose6d_manual_add, {}),
                          (server._pose6d_manual_delete, None), (server._pose6d_exclude, {}),
                          (server._pose6d_restore, None)):
        with pytest.raises(web.HTTPForbidden):
            asyncio.run(handler(FakeJsonRequest(body, item_id="m-00000000", origin=evil)))
