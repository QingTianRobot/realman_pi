"""Per-arm sampling sessions for /tool-calib.html and the apply flow (ROS-neutral).

Samples are flange poses in BASE read from the driver; they stay valid when tool values
change, so a session survives an apply. Sessions live only in this process.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import math
from pathlib import Path
import threading
from typing import Any, Callable

import yaml

from .tool_tcp_config import CoordinatesFileError, read_arm_tools, write_tool_xyz
from .tool_tcp_solver import Thresholds, solve_tcp

ARMS = ("l", "m", "r")
RESTART_NEEDED = ["pose6d_perception", "web_control 3D 视图（刷新模型清单需重启 web_control）"]

FlangeReader = Callable[[str], dict]
ToolReloader = Callable[[str, str], dict]


class ToolCalibrationError(ValueError):
    """Invalid request (HTTP 400)."""


class ToolCalibrationUnavailable(RuntimeError):
    """The driver could not answer (HTTP 503)."""


@dataclass(frozen=True)
class ToolCalibrationConfig:
    coordinates_file: Path
    backup_dir: Path
    thresholds: Thresholds
    flange_timeout_sec: float
    reload_timeout_sec: float


def _positive(section: dict, key: str, default: float) -> float:
    value = section.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"tool_calibration.{key} must be finite and positive")
    return float(value)


def load_tool_calibration_config(web_config_file: str | Path, coordinates_file: str | Path) -> ToolCalibrationConfig | None:
    path = Path(web_config_file).resolve()
    with path.open(encoding="utf-8") as stream:
        document = yaml.safe_load(stream) or {}
    section = document.get("tool_calibration", {})
    if not isinstance(section, dict):
        raise ValueError("tool_calibration must be a mapping")
    if section.get("enabled", False) is not True:
        return None
    backup_dir = section.get("backup_dir", "ros/.backups")
    if not isinstance(backup_dir, str) or not backup_dir:
        raise ValueError("tool_calibration.backup_dir must be a path")
    thresholds = Thresholds(
        min_samples=int(_positive(section, "min_samples", 4)),
        max_rms_mm=_positive(section, "max_rms_mm", 1.0),
        max_condition=_positive(section, "max_condition", 20.0),
        max_delta_m=_positive(section, "max_delta_m", 0.05),
    )
    return ToolCalibrationConfig(
        coordinates_file=Path(coordinates_file).resolve(),
        backup_dir=path.parent.parent / backup_dir,
        thresholds=thresholds,
        flange_timeout_sec=_positive(section, "flange_timeout_sec", 2.0),
        reload_timeout_sec=_positive(section, "reload_timeout_sec", 10.0),
    )


@dataclass
class _Sample:
    time: str
    joints_deg: list[float]
    position_m: list[float]
    quaternion_wxyz: list[float]
    active_tool: str
    excluded: bool = False


@dataclass
class _Session:
    tool: str | None = None
    samples: list[_Sample] = field(default_factory=list)


class ToolCalibrationStore:
    def __init__(self, config: ToolCalibrationConfig, flange_reader: FlangeReader, tool_reloader: ToolReloader,
                 clock: Callable[[], datetime] = datetime.now) -> None:
        self.config = config
        self._read_flange = flange_reader
        self._reload_tool = tool_reloader
        self._clock = clock
        self._arm_locks = {arm: threading.Lock() for arm in ARMS}
        self._file_lock = threading.Lock()
        self._sessions = {arm: _Session() for arm in ARMS}

    # -- public API -------------------------------------------------------------------------
    def state(self, arm: Any) -> dict[str, Any]:
        arm = self._arm(arm)
        with self._arm_locks[arm]:
            return self._state(arm)

    def select(self, arm: Any, tool: Any) -> dict[str, Any]:
        arm = self._arm(arm)
        with self._arm_locks[arm]:
            self._select(arm, self._tool(arm, tool))
            return self._state(arm)

    def sample(self, arm: Any, tool: Any) -> dict[str, Any]:
        arm = self._arm(arm)
        with self._arm_locks[arm]:
            self._select(arm, self._tool(arm, tool))
            reply = self._read_flange(arm)  # blocking (up to flange_timeout_sec), held intentionally
            if not reply.get("success"):
                raise ToolCalibrationUnavailable(
                    f"flange pose unavailable (API2 {reply.get('api2_status')}): {reply.get('message', '')}")
            self._sessions[arm].samples.append(_Sample(
                time=self._clock().isoformat(timespec="seconds"),
                joints_deg=[float(v) for v in reply.get("joints_deg", [])],
                position_m=[float(v) for v in reply["position_m"]],
                quaternion_wxyz=[float(v) for v in reply["quaternion_wxyz"]],
                active_tool=str(reply.get("active_tool", "")),
            ))
            return self._state(arm)

    def set_excluded(self, arm: Any, index: Any, excluded: Any) -> dict[str, Any]:
        arm = self._arm(arm)
        with self._arm_locks[arm]:
            self._sessions[arm].samples[self._index(arm, index)].excluded = excluded is True
            return self._state(arm)

    def delete(self, arm: Any, index: Any) -> dict[str, Any]:
        arm = self._arm(arm)
        with self._arm_locks[arm]:
            if index is None:
                self._sessions[arm].samples.clear()
            else:
                del self._sessions[arm].samples[self._index(arm, index)]
            return self._state(arm)

    def apply(self, arm: Any, tool: Any, expected_sha: Any) -> dict[str, Any]:
        arm = self._arm(arm)
        with self._arm_locks[arm]:
            tool = self._tool(arm, tool)
            if self._session_tool(arm) != tool:
                raise ToolCalibrationError(f"the samples belong to tool {self._session_tool(arm)}, not {tool}")
            if not isinstance(expected_sha, str):
                raise ToolCalibrationError("expected_sha is required")
            solution = self._solve(arm, tool)
            if not solution["applicable"]:
                failed = [name for name, check in solution["checks"].items() if not check["ok"]]
                raise ToolCalibrationError(f"calibration gates not met: {', '.join(failed)}")
            valid = [sample for sample in self._sessions[arm].samples if not sample.excluded]
            note = f"rms {solution['rms_mm']:.2f} mm n={len(valid)}"
            with self._file_lock:  # serialises writes across arms; arm lock → file lock order
                write = write_tool_xyz(self.config.coordinates_file, arm, tool, solution["xyz_m"], expected_sha,
                                       self.config.backup_dir, note, self._clock())
            reload = self._reload_tool(arm, tool)  # blocking (up to reload_timeout_sec), held intentionally
            return {"state": self._state(arm), "write": write, "reload": reload, "restart_needed": RESTART_NEEDED}

    def reload(self, arm: Any, tool: Any) -> dict[str, Any]:
        arm = self._arm(arm)
        with self._arm_locks[arm]:
            tool = self._tool(arm, tool)
            reload = self._reload_tool(arm, tool)  # blocking (up to reload_timeout_sec), held intentionally
            return {"state": self._state(arm), "reload": reload, "restart_needed": RESTART_NEEDED}

    # -- helpers --------------------------------------------------------------------------
    @staticmethod
    def _arm(arm: Any) -> str:
        if arm not in ARMS:
            raise ToolCalibrationError("arm must be l, m or r")
        return arm

    def _tools(self, arm: str):
        try:
            return read_arm_tools(self.config.coordinates_file, arm)
        except CoordinatesFileError as error:
            raise ToolCalibrationUnavailable(str(error)) from error

    def _tool(self, arm: str, tool: Any) -> str:
        if not isinstance(tool, str) or tool not in self._tools(arm).tools:
            raise ToolCalibrationError(f"unknown tool for arm {arm}: {tool}")
        return tool

    def _session_tool(self, arm: str) -> str:
        return self._sessions[arm].tool or self._tools(arm).default_tool

    def _select(self, arm: str, tool: str) -> None:
        session = self._sessions[arm]
        if self._session_tool(arm) != tool:
            session.samples.clear()
        session.tool = tool

    def _index(self, arm: str, index: Any) -> int:
        samples = self._sessions[arm].samples
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(samples):
            raise ToolCalibrationError("sample index is out of range")
        return index

    def _solve(self, arm: str, tool: str) -> dict[str, Any]:
        current = self._tools(arm).tools[tool]
        valid = [sample for sample in self._sessions[arm].samples if not sample.excluded]
        return solve_tcp([(s.position_m, s.quaternion_wxyz) for s in valid], current.xyz_m, self.config.thresholds)

    def _state(self, arm: str) -> dict[str, Any]:
        arm_tools = self._tools(arm)
        tool = self._session_tool(arm)
        solution = self._solve(arm, tool)
        residuals = iter(solution["residuals_mm"])
        samples = []
        for index, sample in enumerate(self._sessions[arm].samples):
            residual = None if sample.excluded or not solution["solved"] else next(residuals)
            samples.append({"index": index, **asdict(sample), "residual_mm": residual})
        current = arm_tools.tools[tool]
        return {
            "arm": arm, "tools": sorted(arm_tools.tools), "default_tool": arm_tools.default_tool, "tool": tool,
            "current": {"xyz_m": list(current.xyz_m), "quaternion_wxyz": list(current.quaternion_wxyz)},
            "sha": arm_tools.sha, "samples": samples, "solution": solution,
            "thresholds": asdict(self.config.thresholds), "restart_needed": RESTART_NEEDED,
        }
