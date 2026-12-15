"""Blocking calls to /<arm>/coordinates/{flange_pose,reload_tool,select_tool}.

web_control_node creates the rclpy clients and hands them in; this module never imports
rclpy, so it is unit-testable with fakes. Calls run on aiohttp's worker threads
(asyncio.to_thread) while the node's MultiThreadedExecutor completes the futures.
"""

from __future__ import annotations

import contextlib
import threading
from typing import Any, Callable


def _floats(values: Any) -> list[float]:
    return [float(value) for value in values]


class ToolCalibrationRos:
    def __init__(self, flange_clients: dict[str, Any], flange_request: Callable[[], Any],
                 reload_clients: dict[str, Any], reload_request: Callable[[], Any],
                 flange_timeout_sec: float, reload_timeout_sec: float, *,
                 select_clients: dict[str, Any] | None = None,
                 select_request: Callable[[], Any] | None = None) -> None:
        self._flange_clients = dict(flange_clients)
        self._flange_request = flange_request
        self._reload_clients = dict(reload_clients)
        self._reload_request = reload_request
        self._select_clients = dict(select_clients or {})
        self._select_request = select_request
        self._flange_timeout = float(flange_timeout_sec)
        self._reload_timeout = float(reload_timeout_sec)

    @staticmethod
    def _call(client: Any, request: Any, timeout: float) -> tuple[Any, str]:
        if client is None or not client.service_is_ready():
            return None, "service not available"
        done = threading.Event()
        future = client.call_async(request)
        future.add_done_callback(lambda _future: done.set())
        if not done.wait(timeout):
            remove = getattr(client, "remove_pending_request", None)
            if remove is not None:
                with contextlib.suppress(Exception):
                    remove(future)
            return None, f"service call timed out after {timeout:g} s"
        try:
            return future.result(), ""
        except Exception as error:  # noqa: BLE001 - reported to the page as a failure
            return None, f"service call failed: {error}"

    def read_flange(self, arm: str) -> dict[str, Any]:
        response, error = self._call(self._flange_clients.get(arm), self._flange_request(), self._flange_timeout)
        if response is None:
            return {"success": False, "api2_status": -1, "message": f"/{arm}/coordinates/flange_pose: {error}"}
        return {
            "success": bool(response.success), "api2_status": int(response.api2_status),
            "joints_deg": _floats(response.current_joint_degrees),
            "position_m": _floats(response.flange_position_m),
            "quaternion_wxyz": _floats(response.flange_quaternion_wxyz),
            "active_tool": str(response.active_tool), "active_tool_xyz_m": _floats(response.active_tool_xyz_m),
            "message": str(response.message),
        }

    def select_tool(self, arm: str, tool: str) -> dict[str, Any]:
        """Select a configured tool now (SelectFrame); uses the reload timeout."""
        failure = {"success": False, "api2_status": -1, "active_name": ""}
        if self._select_request is None:
            return {**failure, "message": f"/{arm}/coordinates/select_tool: service not available"}
        request = self._select_request()
        request.name = tool
        response, error = self._call(self._select_clients.get(arm), request, self._reload_timeout)
        if response is None:
            return {**failure, "message": f"/{arm}/coordinates/select_tool: {error}"}
        return {"success": bool(response.success), "api2_status": int(response.api2_status),
                "active_name": str(response.active_name), "message": str(response.message)}

    def reload_tool(self, arm: str, tool: str) -> dict[str, Any]:
        request = self._reload_request()
        request.name = tool
        response, error = self._call(self._reload_clients.get(arm), request, self._reload_timeout)
        if response is None:
            return {"success": False, "api2_status": -1, "active_name": "", "applied_xyz_m": [],
                    "message": f"/{arm}/coordinates/reload_tool: {error}"}
        return {
            "success": bool(response.success), "api2_status": int(response.api2_status),
            "active_name": str(response.active_name), "applied_xyz_m": _floats(response.applied_xyz_m),
            "message": str(response.message),
        }
