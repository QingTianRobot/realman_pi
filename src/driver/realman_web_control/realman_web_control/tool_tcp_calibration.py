"""Per-arm sampling sessions for /tool-calib.html and the save flows (ROS-neutral).

Samples are flange poses in BASE read from the driver; they stay valid when tool values
change, so a session survives a save. A saved value can be re-tested: sample the same
fixed point again and check that the tips computed with the saved offset coincide.
Sessions live only in this process.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import math
from pathlib import Path
import threading
from typing import Any, Callable

import numpy as np
import yaml

from .tool_tcp_config import (
    TOOL_NAME, ArmTools, CoordinatesFileError, add_tool, name_loads_as_string, read_arm_tools,
    write_default_tool, write_tool_xyz,
)
from .tool_tcp_solver import NEW_TOOL_GATES, OVERWRITE_GATES, Thresholds, closest_poses, rotation_matrix, solve_tcp

ARMS = ("l", "m", "r")
RESTART_NEEDED = [
    "pose6d_perception",
    "realman_bt 行为树启动器（新工具名重启后才能在树里使用）",
    "bringup 控制路由（control_router 启动时读取工具和 default_tool）",
    "web_control 3D 视图（刷新模型清单需重启 web_control）",
]

FlangeReader = Callable[[str], dict]
ToolReloader = Callable[[str, str], dict]
ToolSelector = Callable[[str, str], dict]
ActiveToolReader = Callable[[str], Any]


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
    min_pose_angle_deg: float = 20.0
    verify_max_spread_mm: float = 0.5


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
        max_new_tool_offset_m=_positive(section, "max_new_tool_offset_m", 0.5),
    )
    return ToolCalibrationConfig(
        coordinates_file=Path(coordinates_file).resolve(),
        backup_dir=path.parent.parent / backup_dir,
        thresholds=thresholds,
        flange_timeout_sec=_positive(section, "flange_timeout_sec", 2.0),
        reload_timeout_sec=_positive(section, "reload_timeout_sec", 10.0),
        min_pose_angle_deg=_positive(section, "min_pose_angle_deg", 20.0),
        verify_max_spread_mm=_positive(section, "verify_max_spread_mm", 0.5),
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


@dataclass
class _VerifySample:
    time: str
    position_m: list[float]
    quaternion_wxyz: list[float]


@dataclass
class _Verify:
    """Re-test of the value last saved on this arm (tool name)."""

    tool: str
    samples: list[_VerifySample] = field(default_factory=list)


def _override_active(state: dict[str, Any], select: dict[str, Any], arm_tools: ArmTools) -> dict[str, Any]:
    """Return a copy of *state* with active_tool and is_active patched from a successful select.

    The latched ROS topic for active_tool may not have updated by the time ``_state()``
    runs; after a successful select we override the returned state so the page immediately
    reflects the new active tool.
    """
    active = select.get("active_name") or ""
    if not active:
        # Fall back to looking up the tool's controller_name from the yaml.
        active = next((e.controller_name for e in arm_tools.tools.values()), "")
    state = dict(state)
    state["active_tool"] = active if active else state.get("active_tool")
    state["tool_entries"] = [
        dict(entry, is_active=entry["controller_name"] == active)
        for entry in state.get("tool_entries", [])
    ]
    return state


class ToolCalibrationStore:
    def __init__(self, config: ToolCalibrationConfig, flange_reader: FlangeReader, tool_reloader: ToolReloader,
                 clock: Callable[[], datetime] = datetime.now, *, tool_selector: ToolSelector | None = None,
                 active_tool_reader: ActiveToolReader | None = None) -> None:
        self.config = config
        self._read_flange = flange_reader
        self._reload_tool = tool_reloader
        self._select_tool = tool_selector
        self._active_tool = active_tool_reader
        self._clock = clock
        self._arm_locks = {arm: threading.Lock() for arm in ARMS}
        self._file_lock = threading.Lock()
        self._sessions = {arm: _Session() for arm in ARMS}
        self._verify: dict[str, _Verify | None] = {arm: None for arm in ARMS}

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
            reply = self._flange(arm)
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
            self._require_sha(expected_sha)
            solution = self._gated_solution(arm, tool, OVERWRITE_GATES, "applicable")
            with self._file_lock:  # serialises writes across arms; arm lock → file lock order
                write = write_tool_xyz(self.config.coordinates_file, arm, tool, solution["xyz_m"], expected_sha,
                                       self.config.backup_dir, self._note(arm, solution), self._clock())
            reload = self._reload_tool(arm, tool)  # blocking (up to reload_timeout_sec), held intentionally
            self._verify[arm] = _Verify(tool)
            return {"state": self._state(arm), "write": write, "reload": reload, "restart_needed": RESTART_NEEDED}

    def save_as(self, arm: Any, name: Any, expected_sha: Any) -> dict[str, Any]:
        arm = self._arm(arm)
        with self._arm_locks[arm]:
            self._check_new_name(arm, name)
            self._require_sha(expected_sha)
            source = self._session_tool(arm)
            solution = self._gated_solution(arm, source, NEW_TOOL_GATES, "applicable_new")
            note = f"{self._note(arm, solution)} (from {source})"
            with self._file_lock:
                write = add_tool(self.config.coordinates_file, arm, name, solution["xyz_m"], source, expected_sha,
                                 self.config.backup_dir, note, self._clock())
            reload = self._reload_tool(arm, name)  # loads the new tool; the selected tool is kept
            self._verify[arm] = _Verify(name)
            return {"state": self._state(arm), "write": write, "reload": reload, "restart_needed": RESTART_NEEDED}

    def activate(self, arm: Any, tool: Any) -> dict[str, Any]:
        arm = self._arm(arm)
        with self._arm_locks[arm]:
            tool = self._tool(arm, tool)
            select = self._selector()(arm, tool)  # blocking, held intentionally
            state = self._state(arm)
            if select["success"]:
                state = _override_active(state, select, self._tools(arm))
            return {"state": state, "select": select}

    def set_default(self, arm: Any, tool: Any, expected_sha: Any) -> dict[str, Any]:
        arm = self._arm(arm)
        with self._arm_locks[arm]:
            tool = self._tool(arm, tool)
            self._require_sha(expected_sha)
            selector = self._selector()  # refuse before writing when selection is impossible
            with self._file_lock:
                write = write_default_tool(self.config.coordinates_file, arm, tool, expected_sha,
                                           self.config.backup_dir, self._clock())
            select = selector(arm, tool)
            state = self._state(arm)
            if select["success"]:
                state = _override_active(state, select, self._tools(arm))
            return {"state": state, "write": write, "select": select, "restart_needed": RESTART_NEEDED}

    def verify_sample(self, arm: Any) -> dict[str, Any]:
        arm = self._arm(arm)
        with self._arm_locks[arm]:
            verify = self._verify[arm]
            if verify is None:
                raise ToolCalibrationError("save a calibration first; the re-test checks the value just saved")
            reply = self._flange(arm)
            verify.samples.append(_VerifySample(
                time=self._clock().isoformat(timespec="seconds"),
                position_m=[float(v) for v in reply["position_m"]],
                quaternion_wxyz=[float(v) for v in reply["quaternion_wxyz"]],
            ))
            return self._state(arm)

    def verify_clear(self, arm: Any) -> dict[str, Any]:
        arm = self._arm(arm)
        with self._arm_locks[arm]:
            if self._verify[arm] is not None:
                self._verify[arm].samples.clear()
            return self._state(arm)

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

    @staticmethod
    def _require_sha(expected_sha: Any) -> None:
        if not isinstance(expected_sha, str):
            raise ToolCalibrationError("expected_sha is required")

    def _flange(self, arm: str) -> dict:
        reply = self._read_flange(arm)  # blocking (up to flange_timeout_sec), held intentionally
        if not reply.get("success"):
            raise ToolCalibrationUnavailable(
                f"flange pose unavailable (API2 {reply.get('api2_status')}): {reply.get('message', '')}")
        return reply

    def _selector(self) -> ToolSelector:
        if self._select_tool is None:
            raise ToolCalibrationUnavailable("tool selection service is not configured")
        return self._select_tool

    def _tools(self, arm: str) -> ArmTools:
        try:
            return read_arm_tools(self.config.coordinates_file, arm)
        except CoordinatesFileError as error:
            raise ToolCalibrationUnavailable(str(error)) from error

    def _tool(self, arm: str, tool: Any) -> str:
        if not isinstance(tool, str) or tool not in self._tools(arm).tools:
            raise ToolCalibrationError(f"unknown tool for arm {arm}: {tool}")
        return tool

    def _check_new_name(self, arm: str, name: Any) -> None:
        if not isinstance(name, str) or not TOOL_NAME.fullmatch(name):
            raise ToolCalibrationError("tool name must start with a letter and use 1-9 letters, digits or _")
        if not name_loads_as_string(name):
            raise ToolCalibrationError(f"tool name {name} would be read by YAML as a boolean or null")
        arm_tools = self._tools(arm)
        taken = set(arm_tools.tools) | {entry.controller_name for entry in arm_tools.tools.values()}
        taken |= set(arm_tools.work_controller_names)
        if name in taken:
            raise ToolCalibrationError(f"name {name} is already used on arm {arm}")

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

    def _gated_solution(self, arm: str, tool: str, gates: tuple[str, ...], flag: str) -> dict[str, Any]:
        solution = self._solve(arm, tool)
        if not solution[flag]:
            failed = [gate for gate in gates if not solution["checks"].get(gate, {"ok": False})["ok"]]
            raise ToolCalibrationError(f"calibration gates not met: {', '.join(failed)}")
        return solution

    def _note(self, arm: str, solution: dict[str, Any]) -> str:
        valid = [sample for sample in self._sessions[arm].samples if not sample.excluded]
        return f"rms {solution['rms_mm']:.2f} mm n={len(valid)}"

    def _active(self, arm: str) -> str | None:
        if self._active_tool is None:
            return None
        value = self._active_tool(arm)
        return value if isinstance(value, str) and value else None

    def _verify_state(self, arm: str, arm_tools: ArmTools) -> dict[str, Any] | None:
        verify = self._verify[arm]
        entry = arm_tools.tools.get(verify.tool) if verify is not None else None
        if verify is None or entry is None:
            return None
        offset = np.asarray(entry.xyz_m, dtype=float)
        tips = [rotation_matrix(s.quaternion_wxyz) @ offset + np.asarray(s.position_m, dtype=float)
                for s in verify.samples]
        spread_max = spread_rms = None
        if len(tips) >= 2:
            center = np.mean(tips, axis=0)
            distances = [float(np.linalg.norm(tip - center)) * 1000.0 for tip in tips]
            spread_max = max(distances)
            spread_rms = math.sqrt(sum(d * d for d in distances) / len(distances))
        minimum = max(2, self.config.thresholds.min_samples)
        passed = None if len(tips) < minimum else bool(spread_max <= self.config.verify_max_spread_mm)
        return {
            "tool": verify.tool, "xyz_m": list(entry.xyz_m), "count": len(tips), "min_samples": minimum,
            "samples": [{"index": i, "time": s.time, "tip_m": tip.tolist()}
                        for i, (s, tip) in enumerate(zip(verify.samples, tips))],
            "spread_max_mm": spread_max, "spread_rms_mm": spread_rms, "passed": passed,
        }

    def _state(self, arm: str) -> dict[str, Any]:
        arm_tools = self._tools(arm)
        tool = self._session_tool(arm)
        solution = self._solve(arm, tool)
        session_samples = self._sessions[arm].samples
        valid_indices = [index for index, sample in enumerate(session_samples) if not sample.excluded]
        closest = closest_poses([session_samples[index].quaternion_wxyz for index in valid_indices])
        pose_info: dict[int, tuple[float | None, int | None]] = {}
        for position, index in enumerate(valid_indices):
            best = closest[position]
            pose_info[index] = (None, None) if best is None else (best[0], valid_indices[best[1]])
        residuals = iter(solution["residuals_mm"])
        samples = []
        for index, sample in enumerate(session_samples):
            residual = None if sample.excluded or not solution["solved"] else next(residuals)
            angle, partner = pose_info.get(index, (None, None))
            samples.append({"index": index, **asdict(sample), "residual_mm": residual,
                            "min_angle_deg": angle, "closest_index": partner})
        current = arm_tools.tools[tool]
        active = self._active(arm)
        entries = [
            {"name": name, "controller_name": entry.controller_name, "xyz_m": list(entry.xyz_m),
             "is_default": name == arm_tools.default_tool,
             "is_active": active is not None and entry.controller_name == active,
             "calibration": entry.calibration}
            for name, entry in sorted(arm_tools.tools.items())
        ]
        return {
            "arm": arm, "tools": sorted(arm_tools.tools), "default_tool": arm_tools.default_tool, "tool": tool,
            "active_tool": active, "tool_entries": entries,
            "current": {"xyz_m": list(current.xyz_m), "quaternion_wxyz": list(current.quaternion_wxyz)},
            "sha": arm_tools.sha, "samples": samples, "solution": solution,
            "thresholds": asdict(self.config.thresholds),
            "guidance": {"min_pose_angle_deg": self.config.min_pose_angle_deg,
                         "verify_max_spread_mm": self.config.verify_max_spread_mm},
            "verify": self._verify_state(arm, arm_tools),
            "restart_needed": RESTART_NEEDED,
        }
