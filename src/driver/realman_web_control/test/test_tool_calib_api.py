import asyncio
import json

import pytest
from aiohttp import web

from realman_web_control.tool_tcp_calibration import ToolCalibrationError, ToolCalibrationUnavailable
from realman_web_control.tool_tcp_config import CoordinatesConflict
from realman_web_control.web_server import WebControlServer, WebServerConfig


class FakeLogger:
    def __init__(self):
        self.lines = []

    def error(self, message):
        self.lines.append(message)

    def warning(self, message):
        self.lines.append(message)


class FakeRequest:
    def __init__(self, body=None, origin=None, query=None):
        self.headers = {"Origin": origin} if origin else {}
        self.scheme = "http"
        self.host = "robot:8765"
        self.remote = "10.0.0.9"
        self.query = query or {}
        self._body = body

    async def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class FakeStore:
    def __init__(self):
        self.calls = []
        self.raise_error = None

    def _record(self, name, *args):
        self.calls.append((name, *args))
        if self.raise_error is not None:
            raise self.raise_error
        return {"call": name}

    def state(self, arm):
        return self._record("state", arm)

    def select(self, arm, tool):
        return self._record("select", arm, tool)

    def sample(self, arm, tool):
        return self._record("sample", arm, tool)

    def set_excluded(self, arm, index, excluded):
        return self._record("set_excluded", arm, index, excluded)

    def delete(self, arm, index):
        return self._record("delete", arm, index)

    def apply(self, arm, tool, expected_sha):
        result = self._record("apply", arm, tool, expected_sha)
        return {**result, "write": {"before": [0, 0, 0.25], "after": [0, 0, 0.231]},
                "reload": {"success": False, "message": "busy"}}

    def reload(self, arm, tool):
        return self._record("reload", arm, tool)

    def save_as(self, arm, name, expected_sha):
        result = self._record("save_as", arm, name, expected_sha)
        return {**result, "write": {"name": name, "after": [0, 0, 0.2]}, "reload": {"success": True}}

    def activate(self, arm, tool):
        return self._record("activate", arm, tool)

    def set_default(self, arm, tool, expected_sha):
        result = self._record("set_default", arm, tool, expected_sha)
        return {**result, "write": {"before": "tcpgrip", "after": tool}, "select": {"success": True}}

    def verify_sample(self, arm):
        return self._record("verify_sample", arm)

    def verify_clear(self, arm):
        return self._record("verify_clear", arm)


def _server(tmp_path, store):
    config = WebServerConfig(
        bind_host="127.0.0.1", port=8765, allowed_origins=("same-origin",), max_clients=8,
        max_message_bytes=65536, discovery_period_sec=1.0, web_override_timeout_sec=5.0,
    )
    return WebControlServer(
        config=config, manifest={}, static_root=tmp_path, description_root=tmp_path,
        calibration_config_file=tmp_path / "c.yaml", calibration_log_root=tmp_path,
        on_command=lambda *_: None, on_client_connected=None, logger=FakeLogger(),
        tool_calibration_store=store,
    )


def body(response):
    return json.loads(response.text)


def test_state_and_posts_reach_the_store(tmp_path):
    store = FakeStore()
    server = _server(tmp_path, store)
    assert body(asyncio.run(server._tool_calib_state(FakeRequest(query={"arm": "l"})))) == {"call": "state"}
    asyncio.run(server._tool_calib_select(FakeRequest({"arm": "l", "tool": "tcpgrip"})))
    asyncio.run(server._tool_calib_sample(FakeRequest({"arm": "l", "tool": "tcpgrip"})))
    asyncio.run(server._tool_calib_exclude(FakeRequest({"arm": "l", "index": 2, "excluded": True})))
    asyncio.run(server._tool_calib_delete(FakeRequest({"arm": "l", "index": None})))
    applied = body(asyncio.run(server._tool_calib_apply(FakeRequest({"arm": "l", "tool": "tcpgrip", "expected_sha": "s"}))))
    asyncio.run(server._tool_calib_reload(FakeRequest({"arm": "l", "tool": "tcpgrip"})))
    assert [call[0] for call in store.calls] == ["state", "select", "sample", "set_excluded", "delete", "apply", "reload"]
    assert store.calls[3] == ("set_excluded", "l", 2, True)
    assert applied["reload"]["success"] is False
    assert any("Tool calibration apply" in line for line in server.logger.lines)


def test_cross_origin_post_is_forbidden(tmp_path):
    server = _server(tmp_path, FakeStore())
    with pytest.raises(web.HTTPForbidden):
        asyncio.run(server._tool_calib_sample(FakeRequest({"arm": "l", "tool": "tcpgrip"}, "http://evil.example")))


@pytest.mark.parametrize("error, status", [
    (ToolCalibrationError("bad"), 400),
    (CoordinatesConflict("changed"), 409),
    (ToolCalibrationUnavailable("driver"), 503),
])
def test_errors_map_to_status(tmp_path, error, status):
    store = FakeStore()
    store.raise_error = error
    response = asyncio.run(_server(tmp_path, store)._tool_calib_sample(FakeRequest({"arm": "l", "tool": "t"})))
    assert response.status == status and body(response)["error"]


def test_disabled_store_is_not_found(tmp_path):
    with pytest.raises(web.HTTPNotFound):
        asyncio.run(_server(tmp_path, None)._tool_calib_state(FakeRequest(query={"arm": "l"})))


def test_named_tool_and_verify_routes_reach_the_store(tmp_path):
    store = FakeStore()
    server = _server(tmp_path, store)
    saved = body(asyncio.run(server._tool_calib_save_as(FakeRequest({"arm": "r", "name": "pen", "expected_sha": "s"}))))
    asyncio.run(server._tool_calib_activate(FakeRequest({"arm": "r", "tool": "pen"})))
    asyncio.run(server._tool_calib_set_default(FakeRequest({"arm": "r", "tool": "pen", "expected_sha": "s"})))
    asyncio.run(server._tool_calib_verify_sample(FakeRequest({"arm": "r"})))
    asyncio.run(server._tool_calib_verify_clear(FakeRequest({"arm": "r"})))
    assert store.calls == [("save_as", "r", "pen", "s"), ("activate", "r", "pen"),
                           ("set_default", "r", "pen", "s"), ("verify_sample", "r"), ("verify_clear", "r")]
    assert saved["write"]["name"] == "pen"
    assert any("Tool calibration save-as r/pen" in line for line in server.logger.lines)
    assert any("Tool calibration set-default r/pen" in line for line in server.logger.lines)


@pytest.mark.parametrize("handler", ["_tool_calib_save_as", "_tool_calib_activate", "_tool_calib_set_default",
                                     "_tool_calib_verify_sample", "_tool_calib_verify_clear"])
def test_new_routes_check_origin_and_map_errors(tmp_path, handler):
    store = FakeStore()
    server = _server(tmp_path, store)
    with pytest.raises(web.HTTPForbidden):
        asyncio.run(getattr(server, handler)(FakeRequest({"arm": "r"}, "http://evil.example")))
    store.raise_error = CoordinatesConflict("changed")
    assert asyncio.run(getattr(server, handler)(FakeRequest({"arm": "r", "tool": "pen", "name": "pen"}))).status == 409
