"""aiohttp server running on a dedicated asyncio thread."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import shutil
import threading
from typing import Any, Callable
from urllib.parse import urlsplit
import uuid

import yaml

from .bt_library import list_trees, set_favorite
from .bt_runtime import UNAVAILABLE as BT_RUNTIME_UNAVAILABLE, compact_runtime_snapshot
from .model_manifest import resolve_model_asset
from .param_tuning import ChangeError, ConflictError, ParamWriteError
from .protocol import ProtocolError, parse_message
from .tool_tcp_calibration import ToolCalibrationError, ToolCalibrationUnavailable
from .tool_tcp_config import CoordinatesConflict, CoordinatesFileError


# pose6d_perception debug bundles (see pose6d_perception/debug_bundle.py).
POSE6D_RUN_ID = re.compile(r"\d{8}T\d{6}_\d{3}Z-[0-9a-f]{8}")
POSE6D_RUN_FILES = frozenset({"report.json", "rgb.jpg", "yolo.jpg", "sam.jpg", "pose.jpg", "depth.jpg"})


@dataclass(frozen=True)
class WebServerConfig:
    bind_host: str
    port: int
    allowed_origins: tuple[str, ...]
    max_clients: int
    max_message_bytes: int
    discovery_period_sec: float
    web_override_timeout_sec: float
    # Read-only behavior-tree monitor proxied at /api/bt/runtime; empty disables it.
    bt_monitor_url: str = ""
    bt_monitor_timeout_sec: float = 0.5
    bt_monitor_stale_after_sec: float = 5.0
    # How often the server re-reads the monitor while a browser is connected; changes go out over /ws.
    bt_monitor_poll_period_sec: float = 0.05
    # bt_launcher in the bringup container starts trees; empty URL hides the start menu.
    bt_launcher_url: str = ""
    bt_launcher_timeout_sec: float = 2.0
    bt_tree_dir: Path | None = None
    bt_favorites_file: Path | None = None
    # Host-side docker_restart_helper restarts this Compose service; empty URL hides the button.
    docker_restart_url: str = ""
    docker_restart_timeout_sec: float = 2.0
    docker_restart_service: str = ""
    # Host-side pika_process_helper starts/stops the Pika stack; empty URL hides the switch.
    pika_helper_url: str = ""
    pika_helper_timeout_sec: float = 40.0
    pika_input_fresh_ms: float = 500.0
    pika_input_wait_timeout_sec: float = 30.0
    pika_status_poll_sec: float = 2.0
    pika_mode_switch_timeout_sec: float = 150.0
    pika_off_mode_timeout_sec: float = 10.0
    pika_mode: str = "pikavelocity"
    pika_off_mode: str = "none"
    # Catalog of the /params.html parameter page; None disables the page and its /api/params* routes.
    param_catalog_file: Path | None = None
    param_readback_timeout_sec: float = 0.5


def load_server_config(path: str | Path) -> WebServerConfig:
    with Path(path).open("r", encoding="utf-8") as stream:
        document = yaml.safe_load(stream)
    if not isinstance(document, dict) or not isinstance(document.get("server"), dict):
        raise ValueError("web control config must contain a server mapping")
    server = document["server"]
    input_mode = document.get("input_mode")
    if not isinstance(input_mode, dict):
        raise ValueError("web control config must contain an input_mode mapping")
    timing = {}
    for field in ("discovery_period_sec", "web_override_timeout_sec"):
        value = input_mode.get(field)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value <= 0):
            raise ValueError(f"input_mode.{field} must be finite and positive")
        timing[field] = float(value)
    bt_monitor = document.get("behavior_tree_monitor", {})
    if not isinstance(bt_monitor, dict):
        raise ValueError("behavior_tree_monitor must be a mapping")
    bt_monitor_url = bt_monitor.get("url", "")
    if not isinstance(bt_monitor_url, str) or (
        bt_monitor_url and urlsplit(bt_monitor_url).scheme not in ("http", "https")
    ):
        raise ValueError("behavior_tree_monitor.url must be an http(s) URL or empty")
    for field, default in (("timeout_sec", 0.5), ("stale_after_sec", 5.0), ("poll_period_sec", 0.05)):
        value = bt_monitor.get(field, default)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value <= 0):
            raise ValueError(f"behavior_tree_monitor.{field} must be finite and positive")
        timing[f"bt_monitor_{field}"] = float(value)
    launcher = document.get("behavior_tree_launcher", {})
    if not isinstance(launcher, dict):
        raise ValueError("behavior_tree_launcher must be a mapping")
    launcher_url = launcher.get("url", "")
    if not isinstance(launcher_url, str) or (
        launcher_url and urlsplit(launcher_url).scheme not in ("http", "https")
    ):
        raise ValueError("behavior_tree_launcher.url must be an http(s) URL or empty")
    launcher_timeout = launcher.get("timeout_sec", 2.0)
    if (isinstance(launcher_timeout, bool) or not isinstance(launcher_timeout, (int, float))
            or not math.isfinite(launcher_timeout) or launcher_timeout <= 0):
        raise ValueError("behavior_tree_launcher.timeout_sec must be finite and positive")
    # Relative paths are under the config root (the parent of this file's ros/ directory).
    config_root = Path(path).resolve().parent.parent
    launcher_paths: dict[str, Path | None] = {}
    for field in ("tree_dir", "favorites_file"):
        value = launcher.get(field)
        if launcher_url and (not isinstance(value, str) or not value):
            raise ValueError(f"behavior_tree_launcher.{field} must be a path")
        launcher_paths[field] = (config_root / value) if isinstance(value, str) and value else None
    restart = document.get("docker_restart", {})
    if not isinstance(restart, dict):
        raise ValueError("docker_restart must be a mapping")
    restart_url = restart.get("url", "")
    if not isinstance(restart_url, str) or (
        restart_url and urlsplit(restart_url).scheme not in ("http", "https")
    ):
        raise ValueError("docker_restart.url must be an http(s) URL or empty")
    restart_timeout = restart.get("timeout_sec", 2.0)
    if (isinstance(restart_timeout, bool) or not isinstance(restart_timeout, (int, float))
            or not math.isfinite(restart_timeout) or restart_timeout <= 0):
        raise ValueError("docker_restart.timeout_sec must be finite and positive")
    restart_service = restart.get("service", "")
    if restart_url and (not isinstance(restart_service, str) or not restart_service):
        raise ValueError("docker_restart.service must name a Compose service")
    pika = document.get("pika_switch", {})
    if not isinstance(pika, dict):
        raise ValueError("pika_switch must be a mapping")
    pika_url = pika.get("helper_url", "")
    if not isinstance(pika_url, str) or (pika_url and urlsplit(pika_url).scheme not in ("http", "https")):
        raise ValueError("pika_switch.helper_url must be an http(s) URL or empty")
    pika_numbers: dict[str, float] = {}
    for field, default in (("helper_timeout_sec", 40.0), ("input_fresh_ms", 500.0),
                           ("input_wait_timeout_sec", 30.0), ("status_poll_sec", 2.0),
                           ("mode_switch_timeout_sec", 150.0), ("off_mode_timeout_sec", 10.0)):
        value = pika.get(field, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"pika_switch.{field} must be finite and positive")
        pika_numbers[field] = float(value)
    pika_modes: dict[str, str] = {}
    for field, default in (("mode", "pikavelocity"), ("off_mode", "none")):
        value = pika.get(field, default)
        if not isinstance(value, str) or re.fullmatch(r"[a-z][a-z0-9]*", value) is None:
            raise ValueError(f"pika_switch.{field} must be a lower-case input mode id")
        pika_modes[field] = value
    tuning = document.get("param_tuning", {})
    if not isinstance(tuning, dict):
        raise ValueError("param_tuning must be a mapping")
    catalog_file = tuning.get("catalog_file", "")
    if not isinstance(catalog_file, str):
        raise ValueError("param_tuning.catalog_file must be a path or empty")
    readback_timeout = tuning.get("readback_timeout_sec", 0.5)
    if (isinstance(readback_timeout, bool) or not isinstance(readback_timeout, (int, float))
            or not math.isfinite(readback_timeout) or not 0 < readback_timeout <= 5):
        raise ValueError("param_tuning.readback_timeout_sec must be above 0 and at most 5")
    bind_host = server.get("bind_host")
    origins = server.get("allowed_origins")
    if not isinstance(bind_host, str) or not bind_host:
        raise ValueError("server.bind_host must be a non-empty string")
    if not isinstance(origins, list) or not origins or not all(
        isinstance(origin, str) and origin for origin in origins
    ):
        raise ValueError("server.allowed_origins must contain one or more strings")
    config = WebServerConfig(
        bind_host=bind_host,
        port=int(server.get("port", 8765)),
        allowed_origins=tuple(origins),
        max_clients=int(server.get("max_clients", 8)),
        max_message_bytes=int(server.get("max_message_bytes", 65536)),
        bt_monitor_url=bt_monitor_url.rstrip("/"),
        bt_launcher_url=launcher_url.rstrip("/"),
        bt_launcher_timeout_sec=float(launcher_timeout),
        bt_tree_dir=launcher_paths["tree_dir"],
        bt_favorites_file=launcher_paths["favorites_file"],
        docker_restart_url=restart_url.rstrip("/"),
        docker_restart_timeout_sec=float(restart_timeout),
        docker_restart_service=restart_service if isinstance(restart_service, str) else "",
        pika_helper_url=pika_url.rstrip("/"),
        pika_helper_timeout_sec=pika_numbers["helper_timeout_sec"],
        pika_input_fresh_ms=pika_numbers["input_fresh_ms"],
        pika_input_wait_timeout_sec=pika_numbers["input_wait_timeout_sec"],
        pika_status_poll_sec=pika_numbers["status_poll_sec"],
        pika_mode_switch_timeout_sec=pika_numbers["mode_switch_timeout_sec"],
        pika_off_mode_timeout_sec=pika_numbers["off_mode_timeout_sec"],
        pika_mode=pika_modes["mode"],
        pika_off_mode=pika_modes["off_mode"],
        param_catalog_file=(config_root / catalog_file) if catalog_file else None,
        param_readback_timeout_sec=float(readback_timeout),
        **timing,
    )
    if not 1 <= config.port <= 65535:
        raise ValueError("server.port must be from 1 through 65535")
    if not 1 <= config.max_clients <= 128:
        raise ValueError("server.max_clients must be from 1 through 128")
    if not 1024 <= config.max_message_bytes <= 1_048_576:
        raise ValueError("server.max_message_bytes must be from 1024 through 1048576")
    return config


class WebControlServer:
    """Serve the UI and move validated WebSocket messages into the ROS thread."""

    def __init__(
        self,
        *,
        config: WebServerConfig,
        manifest: dict[str, Any],
        static_root: str | Path,
        description_root: str | Path,
        calibration_config_file: str | Path,
        calibration_log_root: str | Path,
        on_command: Callable[[str, dict[str, Any]], None],
        pose6d_config_file: str | Path | None = None,
        pose6d_model_root: str | Path | None = None,
        on_client_connected: Callable[[str], None] | None,
        logger: Any,
        param_store: Any = None,
        param_store_error: str = "",
        param_reader: Callable[[dict[str, list[str]]], dict[str, Any]] | None = None,
        link_reader: Callable[[], dict[str, Any]] | None = None,
        tool_calibration_store: Any = None,
    ) -> None:
        self.config = config
        self.manifest = manifest
        self.static_root = Path(static_root).resolve()
        self.description_root = Path(description_root).resolve()
        self.calibration_config_file = Path(calibration_config_file).resolve()
        self.calibration_log_root = Path(calibration_log_root).resolve()
        # /pose6d.html: detection bundles live under <log root>/<debug.output_subdirectory>/<run_id>/.
        self.pose6d_config_file = Path(pose6d_config_file).resolve() if pose6d_config_file else None
        self.on_command = on_command
        self.on_client_connected = on_client_connected
        self.logger = logger
        # param_tuning.ParamStore (None when the catalog is disabled or broken) and the ROS readback.
        self.param_store = param_store
        self.param_store_error = param_store_error
        self.param_reader = param_reader
        # Topbar link strip (GET /api/links); None answers "unavailable".
        self.link_reader = link_reader
        # /tool-calib.html sessions (tool_tcp_calibration.ToolCalibrationStore); None disables the page API.
        self.tool_calibration_store = tool_calibration_store
        self.pose6d_models: Any = None
        if pose6d_model_root is not None:
            self.set_pose6d_model_root(pose6d_model_root)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._startup_error: BaseException | None = None
        self._clients: dict[str, Any] = {}
        self._runner: Any = None
        self._bt_session: Any = None
        # Last pushed behavior-tree view; new sockets get it right after hello.
        self._bt_runtime_latest: dict[str, Any] = dict(BT_RUNTIME_UNAVAILABLE)
        self._bt_runtime_task: asyncio.Task[None] | None = None
        self._bt_clients_present: asyncio.Event | None = None

    def set_pose6d_model_root(self, root: str | Path) -> None:
        from .pose6d_models import ModelStore

        self.pose6d_models = ModelStore(root, self.pose6d_config_file)

    @property
    def read_only(self) -> bool:
        return False

    def start(self, timeout_sec: float = 5.0) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._thread_main,
            name="realman-web-control",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(timeout_sec):
            raise RuntimeError("web control server startup timed out")
        if self._startup_error is not None:
            raise RuntimeError(f"web control server failed: {self._startup_error}")

    def stop(self, timeout_sec: float = 5.0) -> None:
        loop = self._loop
        thread = self._thread
        if loop is None or thread is None:
            return
        future = asyncio.run_coroutine_threadsafe(self._shutdown(), loop)
        try:
            future.result(timeout=timeout_sec)
        except Exception as error:
            self.logger.error(f"Web control shutdown failed: {error}")
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=timeout_sec)
        self._thread = None

    def send_event(self, event: dict[str, Any], client_id: str | None = None) -> None:
        loop = self._loop
        if loop is None or not loop.is_running():
            return
        asyncio.run_coroutine_threadsafe(self._send_event(event, client_id), loop)

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._start_async())
        except BaseException as error:
            self._startup_error = error
            self._ready.set()
            return
        self._ready.set()
        loop.run_forever()
        loop.close()

    async def _start_async(self) -> None:
        try:
            from aiohttp import web
        except ImportError as error:
            raise RuntimeError("python3-aiohttp is required") from error
        if not (self.static_root / "index.html").is_file():
            raise RuntimeError(f"Web UI is not built under {self.static_root}")
        app = web.Application(client_max_size=self.config.max_message_bytes)
        app.router.add_get("/healthz", self._health)
        app.router.add_get("/api/layout", self._layout)
        app.router.add_get("/api/links", self._links)
        app.router.add_get("/api/bt/runtime", self._bt_runtime)
        app.router.add_get("/api/bt/trees", self._bt_trees)
        app.router.add_post("/api/bt/favorites", self._bt_favorite)
        app.router.add_post("/api/bt/start", self._bt_start)
        app.router.add_get("/api/docker/restart", self._docker_restart_status)
        app.router.add_post("/api/docker/restart", self._docker_restart)
        app.router.add_get("/api/params", self._params)
        app.router.add_get("/api/params/readback", self._params_readback)
        app.router.add_get("/api/params/history", self._params_history)
        app.router.add_get("/api/params/export", self._params_export)
        app.router.add_post("/api/params/apply", self._params_apply)
        app.router.add_post("/api/params/revert", self._params_revert)
        app.router.add_post("/api/params/baseline/reset", self._params_baseline_reset)
        app.router.add_post("/api/params/pending/clear", self._params_pending_clear)
        app.router.add_get("/api/tool-calib/state", self._tool_calib_state)
        app.router.add_post("/api/tool-calib/select", self._tool_calib_select)
        app.router.add_post("/api/tool-calib/sample", self._tool_calib_sample)
        app.router.add_post("/api/tool-calib/exclude", self._tool_calib_exclude)
        app.router.add_post("/api/tool-calib/delete", self._tool_calib_delete)
        app.router.add_post("/api/tool-calib/apply", self._tool_calib_apply)
        app.router.add_post("/api/tool-calib/reload", self._tool_calib_reload)
        app.router.add_post("/api/tool-calib/save-as", self._tool_calib_save_as)
        app.router.add_post("/api/tool-calib/activate", self._tool_calib_activate)
        app.router.add_post("/api/tool-calib/set-default", self._tool_calib_set_default)
        app.router.add_post("/api/tool-calib/verify-sample", self._tool_calib_verify_sample)
        app.router.add_post("/api/tool-calib/verify-clear", self._tool_calib_verify_clear)
        app.router.add_get("/api/calibration", self._calibration)
        app.router.add_get("/api/calibration/sessions", self._calibration_sessions)
        app.router.add_delete(
            "/api/calibration/sessions/{session_id}", self._delete_calibration_session
        )
        app.router.add_get("/api/calibration/preview/{path:.*}", self._calibration_preview)
        app.router.add_get("/api/pose6d/config", self._pose6d_config)
        app.router.add_get("/api/pose6d/runs", self._pose6d_runs)
        app.router.add_get("/api/pose6d/runs/{run_id}/{name}", self._pose6d_run_file)
        app.router.add_get("/api/pose6d/models", self._pose6d_models)
        app.router.add_post("/api/pose6d/models", self._pose6d_model_upload)
        app.router.add_get("/api/pose6d/models/{object_id}", self._pose6d_model)
        app.router.add_get("/api/pose6d/models/{object_id}/mesh.obj", self._pose6d_model_mesh)
        app.router.add_get("/api/pose6d/models/{object_id}/table", self._pose6d_model_table)
        app.router.add_post("/api/pose6d/models/{object_id}/generate", self._pose6d_model_generate)
        app.router.add_post("/api/pose6d/models/{object_id}/enable", self._pose6d_model_enable)
        app.router.add_get("/api/pose6d/models/{object_id}/manual", self._pose6d_manual_list)
        app.router.add_post("/api/pose6d/models/{object_id}/manual", self._pose6d_manual_add)
        app.router.add_post("/api/pose6d/models/{object_id}/manual/preview", self._pose6d_manual_preview)
        app.router.add_delete("/api/pose6d/models/{object_id}/manual/{item_id}", self._pose6d_manual_delete)
        app.router.add_get("/api/pose6d/models/{object_id}/excluded", self._pose6d_excluded_list)
        app.router.add_post("/api/pose6d/models/{object_id}/excluded", self._pose6d_exclude)
        app.router.add_delete("/api/pose6d/models/{object_id}/excluded/{item_id}", self._pose6d_restore)
        app.router.add_get("/ws", self._websocket)
        app.router.add_get("/models/{path:.*}", self._model_asset)
        app.router.add_get("/{path:.*}", self._static_asset)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.config.bind_host, self.config.port)
        await site.start()
        if self.config.bt_monitor_url:
            self._bt_clients_present = asyncio.Event()
            self._bt_runtime_task = asyncio.create_task(self._push_bt_runtime())

    async def _shutdown(self) -> None:
        if self._bt_runtime_task is not None:
            self._bt_runtime_task.cancel()
            await asyncio.gather(self._bt_runtime_task, return_exceptions=True)
            self._bt_runtime_task = None
        clients = list(self._clients.values())
        if clients:
            await asyncio.gather(
                *(client.close(code=1001, message=b"server shutdown") for client in clients),
                return_exceptions=True,
            )
        if self._bt_session is not None:
            await self._bt_session.close()
            self._bt_session = None
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def _health(self, _request: Any) -> Any:
        from aiohttp import web

        return web.json_response({"status": "ok", "read_only": self.read_only})

    async def _layout(self, _request: Any) -> Any:
        from aiohttp import web

        return web.json_response(self.manifest)

    async def _links(self, _request: Any) -> Any:
        """Arm / camera / gripper connection snapshot for the topbar; reads sysfs off the loop."""
        from aiohttp import web

        headers = {"Cache-Control": "no-store"}
        if self.link_reader is None:
            return web.json_response({"type": "link_status", "groups": [], "error": "unavailable"}, headers=headers)
        try:
            snapshot = await asyncio.to_thread(self.link_reader)
        except Exception as error:  # a broken snapshot must not take the page down
            self.logger.warning(f"link status failed: {error}")
            return web.json_response({"type": "link_status", "groups": [], "error": str(error)}, headers=headers)
        return web.json_response(snapshot, headers=headers)

    async def _bt_runtime(self, _request: Any) -> Any:
        """One-shot read of the tree view; the page itself gets ``bt_runtime`` pushes over /ws."""
        from aiohttp import web

        return web.json_response(await self._read_bt_runtime(), headers={"Cache-Control": "no-store"})

    async def _read_bt_runtime(self) -> dict[str, Any]:
        """Fetch and compact the executor's snapshot; any failure reads as "no tree running"."""
        import time

        import aiohttp

        if not self.config.bt_monitor_url:
            return dict(BT_RUNTIME_UNAVAILABLE)
        if self._bt_session is None:
            self._bt_session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.config.bt_monitor_timeout_sec)
            )
        try:
            async with self._bt_session.get(f"{self.config.bt_monitor_url}/api/runtime") as response:
                if response.status != 200:
                    return dict(BT_RUNTIME_UNAVAILABLE)
                document = await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            # bt-start stops the monitor when the tree exits, so a refused connection is normal.
            return dict(BT_RUNTIME_UNAVAILABLE)
        return compact_runtime_snapshot(
            document, int(time.time() * 1000), int(self.config.bt_monitor_stale_after_sec * 1000)
        )

    async def _push_bt_runtime(self) -> None:
        """Watch the monitor while browsers are connected and push each visible change.

        The executor rewrites its snapshot every tick, so ``timestamp_ms`` and ``sequence``
        change constantly; only a change in what the tree view draws is sent.
        """
        assert self._bt_clients_present is not None
        last_view: dict[str, Any] | None = None
        while True:
            if not self._clients:
                # Nobody is watching: stop reading, and do not greet the next page with an old tree.
                self._bt_runtime_latest = dict(BT_RUNTIME_UNAVAILABLE)
                self._bt_clients_present.clear()
                await self._bt_clients_present.wait()
                last_view = None
            payload = await self._read_bt_runtime()
            view = {key: value for key, value in payload.items() if key not in ("timestamp_ms", "sequence")}
            if view != last_view:
                last_view = view
                self._bt_runtime_latest = payload
                message = json.dumps({"type": "bt_runtime", "runtime": payload}, separators=(",", ":"))
                # Send to each socket on its own: one closing mid-send must not cost the others
                # this change (it is not resent) nor end the watcher; its handler cleans it up.
                await asyncio.gather(
                    *(socket.send_str(message) for socket in list(self._clients.values()) if not socket.closed),
                    return_exceptions=True,
                )
            await asyncio.sleep(self.config.bt_monitor_poll_period_sec)

    def _bt_launcher_enabled(self) -> bool:
        return bool(self.config.bt_launcher_url and self.config.bt_tree_dir and self.config.bt_favorites_file)

    async def _bt_launcher_call(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        return await self._helper_call(
            f"{self.config.bt_launcher_url}{path}", method, self.config.bt_launcher_timeout_sec, body,
            "behavior-tree launcher is not reachable",
        )

    async def _helper_call(
        self, url: str, method: str, timeout_sec: float, body: dict[str, Any] | None, unreachable: str,
    ) -> tuple[int, dict[str, Any]]:
        """JSON request to a localhost helper; an unreachable helper becomes 503."""
        import aiohttp

        if self._bt_session is None:
            self._bt_session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.config.bt_monitor_timeout_sec)
            )
        try:
            async with self._bt_session.request(
                method, url, json=body, timeout=aiohttp.ClientTimeout(total=timeout_sec),
            ) as response:
                payload = await response.json(content_type=None)
                return response.status, payload if isinstance(payload, dict) else {}
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return 503, {"ok": False, "error": unreachable}

    async def _bt_trees(self, _request: Any) -> Any:
        """Startable tree files (favorites first) and what the launcher is doing."""
        from aiohttp import web

        headers = {"Cache-Control": "no-store"}
        if not self._bt_launcher_enabled():
            return web.json_response({"available": False}, headers=headers)
        status_code, status = await self._bt_launcher_call("GET", "/status")
        trees = await asyncio.to_thread(list_trees, self.config.bt_tree_dir, self.config.bt_favorites_file)
        return web.json_response({
            "available": status_code == 200,
            "launcher": status if status_code == 200 else {"error": status.get("error", "")},
            "trees": trees,
        }, headers=headers)

    async def _bt_json_body(self, request: Any) -> dict[str, Any]:
        from aiohttp import web

        if not self._origin_allowed(request):
            raise web.HTTPForbidden(text="origin is not allowed")
        if not self._bt_launcher_enabled():
            raise web.HTTPNotFound(text="behavior-tree launcher is disabled")
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="request body must be a JSON object")
        return body

    async def _bt_favorite(self, request: Any) -> Any:
        from aiohttp import web

        body = await self._bt_json_body(request)
        try:
            await asyncio.to_thread(
                set_favorite, self.config.bt_tree_dir, self.config.bt_favorites_file,
                body.get("name"), body.get("favorite"),
            )
        except ValueError as error:
            return web.json_response({"ok": False, "error": str(error)}, status=400)
        except OSError as error:
            self.logger.error(f"cannot write behavior-tree favorites: {error}")
            return web.json_response({"ok": False, "error": "favorites file is not writable"}, status=500)
        trees = await asyncio.to_thread(list_trees, self.config.bt_tree_dir, self.config.bt_favorites_file)
        return web.json_response({"ok": True, "trees": trees})

    async def _bt_start(self, request: Any) -> Any:
        from aiohttp import web

        body = await self._bt_json_body(request)
        tree, dry_run = body.get("tree"), body.get("dry_run")
        status_code, payload = await self._bt_launcher_call("POST", "/start", {"tree": tree, "dry_run": dry_run})
        log = getattr(self.logger, "warning", None) or self.logger.error
        log(f"Web start of behavior tree {tree!r} (dry_run={dry_run}) -> {status_code} {payload.get('error', '')}")
        return web.json_response(payload, status=status_code)

    async def _docker_restart_call(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        return await self._helper_call(
            f"{self.config.docker_restart_url}{path}", method, self.config.docker_restart_timeout_sec, body,
            "host restart helper is not reachable (./rm65 restart-helper install)",
        )

    async def _docker_restart_status(self, _request: Any) -> Any:
        """Whether the restart button can work and what the last restart did."""
        from aiohttp import web

        headers = {"Cache-Control": "no-store"}
        if not self.config.docker_restart_url:
            return web.json_response({"available": False}, headers=headers)
        status_code, status = await self._docker_restart_call("GET", "/status")
        return web.json_response({
            "available": status_code == 200,
            "service": self.config.docker_restart_service,
            **({"helper": status} if status_code == 200 else {"error": status.get("error", "")}),
        }, headers=headers)

    async def _docker_restart(self, request: Any) -> Any:
        """Restart the configured Compose service; the browser cannot pick another one."""
        from aiohttp import web

        if not self._origin_allowed(request):
            raise web.HTTPForbidden(text="origin is not allowed")
        if not self.config.docker_restart_url:
            raise web.HTTPNotFound(text="docker restart is disabled")
        service = self.config.docker_restart_service
        status_code, payload = await self._docker_restart_call("POST", "/restart", {"service": service})
        if status_code == 200 and self.param_store is not None:
            # The parameter page's "needs a bringup restart" list is satisfied by this restart.
            await asyncio.to_thread(self.param_store.clear_pending)
        log = getattr(self.logger, "warning", None) or self.logger.error
        log(f"Web restart of Docker service {service!r} from {request.remote} -> {status_code} {payload.get('error', '')}")
        return web.json_response(payload, status=status_code)

    def _param_store_or_raise(self) -> Any:
        from aiohttp import web

        if self.config.param_catalog_file is None:
            raise web.HTTPNotFound(text="parameter tuning is disabled")
        if self.param_store is None:
            raise web.HTTPServiceUnavailable(text=self.param_store_error or "parameter catalog unavailable")
        return self.param_store

    async def _params(self, _request: Any) -> Any:
        from aiohttp import web

        store = self._param_store_or_raise()
        snapshot = await asyncio.to_thread(store.snapshot)
        return web.json_response(snapshot, headers={"Cache-Control": "no-store"})

    async def _params_readback(self, _request: Any) -> Any:
        from aiohttp import web

        store = self._param_store_or_raise()
        result = await asyncio.to_thread(store.readback, self.param_reader)
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def _params_history(self, _request: Any) -> Any:
        from aiohttp import web

        store = self._param_store_or_raise()
        entries = await asyncio.to_thread(store.history)
        return web.json_response({"entries": entries}, headers={"Cache-Control": "no-store"})

    async def _params_export(self, _request: Any) -> Any:
        from aiohttp import web

        store = self._param_store_or_raise()
        patch = await asyncio.to_thread(store.export_patch)
        return web.Response(
            text=patch,
            content_type="text/x-diff",
            headers={"Content-Disposition": 'attachment; filename="param-tuning.patch"', "Cache-Control": "no-store"},
        )

    async def _params_body(self, request: Any) -> tuple[Any, dict[str, Any]]:
        from aiohttp import web

        if not self._origin_allowed(request):
            raise web.HTTPForbidden(text="origin is not allowed")
        store = self._param_store_or_raise()
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="request body must be a JSON object")
        return store, body

    async def _params_write(self, request: Any, action: str, call: Callable[[], dict[str, Any]], dry_run: bool) -> Any:
        from aiohttp import web

        try:
            result = await asyncio.to_thread(call)
        except ChangeError as error:
            return web.json_response({"error": str(error), "errors": error.errors}, status=400)
        except ConflictError as error:
            return web.json_response({"error": str(error), "files": error.files}, status=409)
        except ParamWriteError as error:
            self.logger.error(f"Parameter page {action} failed: {error}")
            return web.json_response({"error": str(error)}, status=500)
        if not dry_run:
            summary = ", ".join(f"{c['id']}={c['before']!r}->{c['after']!r}" for c in result.get("changes", []))
            log = getattr(self.logger, "warning", None) or self.logger.error
            log(f"Parameter page {action} {result.get('id')} from {request.remote}: {summary}")
        return web.json_response(result)

    async def _params_apply(self, request: Any) -> Any:
        store, body = await self._params_body(request)
        dry_run = body.get("dry_run") is True
        return await self._params_write(
            request, "write", lambda: store.apply(body.get("changes"), body.get("expected_sha"), dry_run), dry_run,
        )

    async def _params_revert(self, request: Any) -> Any:
        store, body = await self._params_body(request)
        dry_run = body.get("dry_run") is True
        return await self._params_write(
            request, "revert", lambda: store.revert(body.get("entry"), body.get("expected_sha"), dry_run), dry_run,
        )

    async def _params_baseline_reset(self, request: Any) -> Any:
        from aiohttp import web

        store, _body = await self._params_body(request)
        result = await asyncio.to_thread(store.reset_baseline)
        log = getattr(self.logger, "warning", None) or self.logger.error
        log(f"Parameter page baseline reset from {request.remote}: {result['files']}")
        return web.json_response(result)

    async def _params_pending_clear(self, request: Any) -> Any:
        from aiohttp import web

        store, _body = await self._params_body(request)
        return web.json_response(await asyncio.to_thread(store.clear_pending))

    def _tool_calib_store_or_raise(self) -> Any:
        from aiohttp import web

        if self.tool_calibration_store is None:
            raise web.HTTPNotFound(text="tool calibration is disabled")
        return self.tool_calibration_store

    async def _tool_calib_body(self, request: Any) -> tuple[Any, dict[str, Any]]:
        from aiohttp import web

        if not self._origin_allowed(request):
            raise web.HTTPForbidden(text="origin is not allowed")
        store = self._tool_calib_store_or_raise()
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="request body must be a JSON object")
        return store, body

    async def _tool_calib_run(self, call: Callable[[], dict[str, Any]]) -> Any:
        from aiohttp import web

        try:
            result = await asyncio.to_thread(call)
        except ToolCalibrationError as error:
            return web.json_response({"error": str(error)}, status=400)
        except CoordinatesConflict as error:
            return web.json_response({"error": str(error)}, status=409)
        except (ToolCalibrationUnavailable, CoordinatesFileError) as error:
            return web.json_response({"error": str(error)}, status=503)
        except OSError as error:
            self.logger.error(f"Tool calibration file write failed: {error}")
            return web.json_response({"error": f"file write failed: {error}"}, status=500)
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def _tool_calib_state(self, request: Any) -> Any:
        store = self._tool_calib_store_or_raise()
        arm = request.query.get("arm", "")
        return await self._tool_calib_run(lambda: store.state(arm))

    async def _tool_calib_select(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.select(body.get("arm"), body.get("tool")))

    async def _tool_calib_sample(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.sample(body.get("arm"), body.get("tool")))

    async def _tool_calib_exclude(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(
            lambda: store.set_excluded(body.get("arm"), body.get("index"), body.get("excluded")))

    async def _tool_calib_delete(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.delete(body.get("arm"), body.get("index")))

    async def _tool_calib_apply(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        response = await self._tool_calib_run(
            lambda: store.apply(body.get("arm"), body.get("tool"), body.get("expected_sha")))
        if response.status == 200:
            result = json.loads(response.text)
            log = getattr(self.logger, "warning", None) or self.logger.error
            log(f"Tool calibration apply {body.get('arm')}/{body.get('tool')} from {request.remote}: "
                f"{result.get('write', {}).get('before')} -> {result.get('write', {}).get('after')}, "
                f"reload={result.get('reload', {}).get('success')}")
        return response

    async def _tool_calib_reload(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.reload(body.get("arm"), body.get("tool")))

    def _tool_calib_log(self, message: str) -> None:
        log = getattr(self.logger, "warning", None) or self.logger.error
        log(message)

    async def _tool_calib_save_as(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        response = await self._tool_calib_run(
            lambda: store.save_as(body.get("arm"), body.get("name"), body.get("expected_sha")))
        if response.status == 200:
            result = json.loads(response.text)
            self._tool_calib_log(
                f"Tool calibration save-as {body.get('arm')}/{body.get('name')} from {request.remote}: "
                f"{result.get('write', {}).get('after')}, reload={result.get('reload', {}).get('success')}")
        return response

    async def _tool_calib_activate(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.activate(body.get("arm"), body.get("tool")))

    async def _tool_calib_set_default(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        response = await self._tool_calib_run(
            lambda: store.set_default(body.get("arm"), body.get("tool"), body.get("expected_sha")))
        if response.status == 200:
            result = json.loads(response.text)
            self._tool_calib_log(
                f"Tool calibration set-default {body.get('arm')}/{body.get('tool')} from {request.remote}: "
                f"{result.get('write', {}).get('before')} -> {result.get('write', {}).get('after')}, "
                f"select={result.get('select', {}).get('success')}")
        return response

    async def _tool_calib_verify_sample(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.verify_sample(body.get("arm")))

    async def _tool_calib_verify_clear(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.verify_clear(body.get("arm")))

    async def _calibration(self, _request: Any) -> Any:
        from aiohttp import web

        try:
            with self.calibration_config_file.open(encoding="utf-8") as stream:
                config = yaml.safe_load(stream) or {}
        except OSError as error:
            self.logger.error(f"Calibration config could not be read: {error}")
            raise web.HTTPServiceUnavailable(text="calibration configuration unavailable") from error
        return web.json_response(config)

    def _calibration_sessions_root(self) -> Path:
        return (self.calibration_log_root / "camera_calibration").resolve()

    @staticmethod
    def _valid_calibration_session_id(session_id: str) -> bool:
        return bool(re.fullmatch(r"session-[0-9TZ.\-]+", session_id))

    def _calibration_session_directory(self, session_id: str) -> Path | None:
        """Return one direct session child, never a caller-selected filesystem path."""
        if not self._valid_calibration_session_id(session_id):
            return None
        root = self._calibration_sessions_root()
        candidate = (root / session_id).resolve()
        return candidate if candidate.parent == root else None

    def _calibration_sample_keys(self) -> tuple[list[str], list[str]]:
        """Return (required arms, fixed camera ids) from the calibration config; l/m/r if unreadable."""
        try:
            with self.calibration_config_file.open(encoding="utf-8") as stream:
                config = yaml.safe_load(stream) or {}
            arms = [str(arm) for arm in config.get("sampling", {}).get("required_arms", ["l", "m", "r"])]
            fixed = [
                str(camera_id)
                for camera_id, camera in (config.get("cameras") or {}).items()
                if isinstance(camera, dict) and camera.get("fixed")
            ]
            return arms, fixed
        except (OSError, AttributeError, yaml.YAMLError):
            return ["l", "m", "r"], []

    def _calibration_session_summary(self, directory: Path) -> dict[str, Any] | None:
        session_id = directory.name
        if not self._valid_calibration_session_id(session_id):
            return None
        arms, fixed = self._calibration_sample_keys()
        sample_counts = {key: 0 for key in [*arms, *fixed]}
        try:
            for metadata_path in (directory / "batches").glob("*/*.json"):
                try:
                    sample = json.loads(metadata_path.read_text(encoding="utf-8"))
                    sample_id = str(sample.get("sample_id", ""))
                    key = sample_id.split("-", 1)[0]
                    if key not in sample_counts:
                        continue
                    # Arm samples carry the end-effector TF; fixed-camera samples carry the link TF.
                    marker = "base_to_tool" if key in arms else "link_to_optical"
                    if isinstance(sample.get(marker), list):
                        sample_counts[key] += 1
                except (OSError, ValueError, json.JSONDecodeError):
                    continue
            return {
                "session_id": session_id,
                "created_at": datetime.fromtimestamp(
                    directory.stat().st_mtime, tz=timezone.utc
                ).isoformat(),
                "sample_counts": sample_counts,
                "solved": (directory / "calibration_result.json").is_file(),
            }
        except OSError:
            # A concurrent capture may replace a batch while it is being inspected.
            return None

    def _list_calibration_sessions(self, delete_empty: bool = False) -> tuple[list[dict[str, Any]], list[str]]:
        """Return valid sessions and optionally remove only sessions with no accepted samples."""
        root = self._calibration_sessions_root()
        try:
            directories = [path for path in root.iterdir() if path.is_dir()]
        except FileNotFoundError:
            return [], []
        sessions: list[dict[str, Any]] = []
        deleted: list[str] = []
        for directory in directories:
            summary = self._calibration_session_summary(directory)
            if summary is None:
                continue
            if delete_empty and not any(summary["sample_counts"].values()):
                try:
                    shutil.rmtree(directory)
                    deleted.append(summary["session_id"])
                except OSError as error:
                    self.logger.error(
                        f"Empty calibration session {summary['session_id']} could not be deleted: {error}"
                    )
                continue
            sessions.append(summary)
        sessions.sort(key=lambda item: item["session_id"], reverse=True)
        return sessions, deleted

    async def _calibration_sessions(self, request: Any) -> Any:
        """List recoverable sessions and optionally prune sessions with no accepted samples."""
        from aiohttp import web

        try:
            delete_empty = request.query.get("delete_empty", "false").lower() == "true"
            sessions, deleted = self._list_calibration_sessions(delete_empty)
        except OSError as error:
            self.logger.error(f"Calibration sessions could not be read: {error}")
            raise web.HTTPServiceUnavailable(text="calibration sessions unavailable") from error
        return web.json_response({"sessions": sessions, "deleted_session_ids": deleted})

    async def _delete_calibration_session(self, request: Any) -> Any:
        """Delete one operator-selected session after the browser's explicit confirmation."""
        from aiohttp import web

        session_id = request.match_info["session_id"]
        directory = self._calibration_session_directory(session_id)
        if directory is None or not directory.is_dir():
            raise web.HTTPNotFound(text="calibration session does not exist")
        try:
            shutil.rmtree(directory)
        except OSError as error:
            self.logger.error(f"Calibration session {session_id} could not be deleted: {error}")
            raise web.HTTPServiceUnavailable(text="calibration session could not be deleted") from error
        return web.json_response({"deleted_session_id": session_id})

    async def _calibration_preview(self, request: Any) -> Any:
        from aiohttp import web

        relative = Path(request.match_info["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise web.HTTPNotFound()
        candidate = (self.calibration_log_root / relative).resolve()
        root = self.calibration_log_root
        if candidate != root and root not in candidate.parents:
            raise web.HTTPNotFound()
        if not candidate.is_file() or candidate.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
            raise web.HTTPNotFound()
        return web.FileResponse(candidate)

    def _pose6d_settings(self) -> dict[str, Any]:
        """The parts of pose6d_perception.yaml the page needs; raises when unreadable."""
        if self.pose6d_config_file is None:
            raise FileNotFoundError("pose6d perception config is not configured")
        with self.pose6d_config_file.open(encoding="utf-8") as stream:
            raw = yaml.safe_load(stream) or {}
        profiles = raw.get("profiles") or {}
        default_profile = str(raw.get("default_profile", ""))
        debug = raw.get("debug") or {}
        models = raw.get("models") or {}
        # The node serves served_profiles (default_profile alone when absent); other arms get invalid_goal.
        served = raw.get("served_profiles")
        served = served if isinstance(served, list) and served else [default_profile]
        served_arms = [str((profiles.get(name) or {}).get("arm", "")) for name in served if isinstance(profiles.get(name), dict)]
        return {
            "default_profile": default_profile,
            "served_profiles": [str(name) for name in served],
            "default_arm": str((profiles.get(default_profile) or {}).get("arm", "")),
            "arms": sorted({arm for arm in served_arms if arm}),
            "profiles": {
                name: {key: profile.get(key) for key in ("arm", "base_frame", "color_topic", "depth_topic")}
                for name, profile in profiles.items() if isinstance(profile, dict)
            },
            "default_object_id": str(raw.get("default_object_id", "")),
            "object_ids": sorted(str(key) for key in models) if isinstance(models, dict) else [],
            "tool_name": str((raw.get("grasp_target") or {}).get("tool_name", "")),
            "debug_enabled": bool(debug.get("enabled", True)),
            "output_subdirectory": str(debug.get("output_subdirectory", "pose6d")),
            "keep_runs": int(debug.get("keep_runs", 50)),
        }

    def _pose6d_root(self) -> Path:
        try:
            subdirectory = self._pose6d_settings()["output_subdirectory"]
        except (OSError, ValueError, yaml.YAMLError):
            subdirectory = "pose6d"
        if not re.fullmatch(r"[A-Za-z0-9_\-]+", subdirectory):
            subdirectory = "pose6d"
        return (self.calibration_log_root / subdirectory).resolve()

    async def _pose6d_config(self, _request: Any) -> Any:
        from aiohttp import web

        try:
            payload = self._pose6d_settings()
        except (OSError, ValueError, yaml.YAMLError) as error:
            raise web.HTTPServiceUnavailable(text=f"pose6d configuration unavailable: {error}") from error
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    @staticmethod
    def _pose6d_run_summary(report: dict[str, Any]) -> dict[str, Any]:
        outcome = report.get("outcome") or {}
        return {
            "run_id": report.get("run_id"),
            "started_at": report.get("started_at"),
            "duration_sec": report.get("duration_sec"),
            "arm_id": report.get("arm_id"),
            "object_id": report.get("object_id"),
            "reason": outcome.get("reason"),
            "message": outcome.get("message"),
            "instance_count": len(report.get("instances") or []),
            "candidate_count": outcome.get("candidate_count"),
            "images": report.get("images") or [],
        }

    async def _pose6d_runs(self, request: Any) -> Any:
        from aiohttp import web

        root = self._pose6d_root()
        limit = 50
        try:
            limit = max(1, min(200, int(request.query.get("limit", "50"))))
        except ValueError:
            pass
        runs: list[dict[str, Any]] = []
        if root.is_dir():
            directories = sorted(
                (path for path in root.iterdir() if path.is_dir() and POSE6D_RUN_ID.fullmatch(path.name)),
                key=lambda path: path.name,
                reverse=True,
            )
            for directory in directories:
                if len(runs) >= limit:
                    break
                try:
                    report = json.loads((directory / "report.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue  # still being written, or damaged
                runs.append(self._pose6d_run_summary(report))
        return web.json_response({"runs": runs}, headers={"Cache-Control": "no-store"})

    async def _pose6d_run_file(self, request: Any) -> Any:
        from aiohttp import web

        run_id = request.match_info["run_id"]
        name = request.match_info["name"]
        if not POSE6D_RUN_ID.fullmatch(run_id) or name not in POSE6D_RUN_FILES:
            raise web.HTTPNotFound()
        candidate = self._pose6d_root() / run_id / name
        if not candidate.is_file():
            raise web.HTTPNotFound()
        if name == "report.json":
            return web.FileResponse(candidate, headers={"Cache-Control": "no-store", "Content-Type": "application/json"})
        # Bundles are immutable once report.json exists.
        return web.FileResponse(candidate, headers={"Cache-Control": "max-age=3600"})

    async def _pose6d_models_json(self, call: Callable[[Any], Any]) -> Any:
        from aiohttp import web

        from .pose6d_models import ModelError

        headers = {"Cache-Control": "no-store"}
        if self.pose6d_models is None:
            return web.json_response({"error": "pose6d 模型目录未配置"}, status=503, headers=headers)
        try:
            payload = await asyncio.get_running_loop().run_in_executor(None, call, self.pose6d_models)
        except ModelError as error:
            return web.json_response({"error": error.message}, status=error.status, headers=headers)
        return web.json_response(payload, headers=headers)

    def _pose6d_write_allowed(self, request: Any) -> None:
        from aiohttp import web

        if not self._origin_allowed(request):
            raise web.HTTPForbidden(text="origin is not allowed")

    async def _pose6d_models(self, _request: Any) -> Any:
        return await self._pose6d_models_json(lambda store: store.list_models())

    async def _pose6d_model(self, request: Any) -> Any:
        object_id = request.match_info["object_id"]
        return await self._pose6d_models_json(lambda store: store.summary(object_id))

    async def _pose6d_model_upload(self, request: Any) -> Any:
        from aiohttp import web

        from .pose6d_models import MAX_UPLOAD_BYTES

        self._pose6d_write_allowed(request)
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.content.iter_chunked(1 << 16):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                return web.json_response({"error": "文件超过 50 MB"}, status=413,
                                         headers={"Cache-Control": "no-store"})
            chunks.append(chunk)
        data = b"".join(chunks)
        query = request.query
        return await self._pose6d_models_json(lambda store: store.create(
            query.get("object_id", ""), query.get("label", ""), query.get("unit", "m"), data,
            query.get("replace") == "1"))

    async def _pose6d_model_generate(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id = request.match_info["object_id"]
        return await self._pose6d_models_json(lambda store: store.start_job(object_id))

    async def _pose6d_model_enable(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id = request.match_info["object_id"]
        return await self._pose6d_models_json(lambda store: store.enable(object_id))

    async def _pose6d_model_table(self, request: Any) -> Any:
        object_id = request.match_info["object_id"]
        which = request.query.get("which", "draft")
        try:
            top = int(request.query.get("top", "50"))
        except ValueError:
            top = 50
        include_excluded = request.query.get("include_excluded") == "1"
        return await self._pose6d_models_json(
            lambda store: store.table_preview(object_id, which, top, include_excluded))

    @staticmethod
    async def _pose6d_json_body(request: Any) -> Any:
        """The request's JSON object, or None (the store answers 400 for a missing or non-object body)."""
        try:
            body = await request.json()
        except Exception:
            return None
        return body if isinstance(body, dict) else None

    async def _pose6d_manual_list(self, request: Any) -> Any:
        object_id = request.match_info["object_id"]
        return await self._pose6d_models_json(lambda store: store.manual_list(object_id))

    async def _pose6d_manual_preview(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id = request.match_info["object_id"]
        body = await self._pose6d_json_body(request)
        return await self._pose6d_models_json(lambda store: store.manual_preview(object_id, body))

    async def _pose6d_manual_add(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id = request.match_info["object_id"]
        body = await self._pose6d_json_body(request)
        return await self._pose6d_models_json(lambda store: store.manual_add(object_id, body))

    async def _pose6d_manual_delete(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id, item_id = request.match_info["object_id"], request.match_info["item_id"]
        return await self._pose6d_models_json(lambda store: store.manual_delete(object_id, item_id))

    async def _pose6d_excluded_list(self, request: Any) -> Any:
        object_id = request.match_info["object_id"]
        return await self._pose6d_models_json(lambda store: store.excluded_list(object_id))

    async def _pose6d_exclude(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id = request.match_info["object_id"]
        body = await self._pose6d_json_body(request)
        return await self._pose6d_models_json(lambda store: store.exclude(object_id, body))

    async def _pose6d_restore(self, request: Any) -> Any:
        self._pose6d_write_allowed(request)
        object_id, item_id = request.match_info["object_id"], request.match_info["item_id"]
        return await self._pose6d_models_json(lambda store: store.restore(object_id, item_id))

    async def _pose6d_model_mesh(self, request: Any) -> Any:
        from aiohttp import web

        from .pose6d_models import ModelError

        if self.pose6d_models is None:
            raise web.HTTPNotFound()
        try:
            path = self.pose6d_models.mesh_path(request.match_info["object_id"])
        except ModelError as error:
            raise web.HTTPNotFound(text=error.message) from error
        return web.FileResponse(path, headers={"Cache-Control": "no-store", "Content-Type": "text/plain"})

    def _origin_allowed(self, request: Any) -> bool:
        origin = request.headers.get("Origin")
        if not origin:
            return True
        if origin in self.config.allowed_origins:
            return True
        if "same-origin" not in self.config.allowed_origins:
            return False
        parsed = urlsplit(origin)
        return parsed.scheme == request.scheme and parsed.netloc == request.host

    async def _websocket(self, request: Any) -> Any:
        from aiohttp import WSMsgType, web

        if not self._origin_allowed(request):
            raise web.HTTPForbidden(text="WebSocket origin is not allowed")
        if len(self._clients) >= self.config.max_clients:
            raise web.HTTPServiceUnavailable(text="maximum WebSocket clients reached")
        socket = web.WebSocketResponse(
            heartbeat=20.0,
            max_msg_size=self.config.max_message_bytes,
            autoping=True,
        )
        await socket.prepare(request)
        client_id = uuid.uuid4().hex
        self._clients[client_id] = socket
        await socket.send_json(
            {
                "type": "hello",
                "client_id": client_id,
                "read_only": self.read_only,
                "layout": self.manifest,
            }
        )
        await socket.send_json({"type": "bt_runtime", "runtime": self._bt_runtime_latest})
        if self._bt_clients_present is not None:
            self._bt_clients_present.set()
        if self.on_client_connected is not None:
            self.on_client_connected(client_id)
        try:
            async for incoming in socket:
                if incoming.type != WSMsgType.TEXT:
                    if incoming.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                        break
                    await socket.send_json(
                        ProtocolError("invalid_message", "only text JSON messages are accepted").event()
                    )
                    continue
                try:
                    message = parse_message(
                        incoming.data,
                        max_bytes=self.config.max_message_bytes,
                    )
                    if message["type"] == "ping":
                        await socket.send_json({"type": "pong"})
                        continue
                    self.on_command(client_id, message)
                except ProtocolError as error:
                    await socket.send_json(error.event())
        finally:
            self._clients.pop(client_id, None)
            self.on_command(client_id, {"type": "client_disconnected"})
        return socket

    async def _model_asset(self, request: Any) -> Any:
        from aiohttp import web

        try:
            path = resolve_model_asset(self.description_root, request.match_info["path"])
        except ValueError as error:
            raise web.HTTPNotFound() from error
        return web.FileResponse(path)

    async def _static_asset(self, request: Any) -> Any:
        from aiohttp import web

        relative = request.match_info["path"] or "index.html"
        requested = Path(relative)
        if requested.is_absolute() or ".." in requested.parts:
            raise web.HTTPNotFound()
        candidate = self.static_root / requested
        if candidate.is_file():
            return web.FileResponse(candidate)
        if "." not in requested.name:
            index_file = self.static_root / "index.html"
            if index_file.is_file():
                return web.FileResponse(index_file)
        raise web.HTTPNotFound()

    async def _send_event(self, event: dict[str, Any], client_id: str | None) -> None:
        payload = json.dumps(event, ensure_ascii=True, separators=(",", ":"))
        targets = (
            [self._clients[client_id]]
            if client_id is not None and client_id in self._clients
            else list(self._clients.values()) if client_id is None else []
        )
        for socket in targets:
            if not socket.closed:
                await socket.send_str(payload)
