from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from realman_web_control.tool_tcp_calibration import (
    ToolCalibrationConfig, ToolCalibrationError, ToolCalibrationStore, ToolCalibrationUnavailable,
    load_tool_calibration_config,
)
from realman_web_control.tool_tcp_config import CoordinatesConflict
from realman_web_control.tool_tcp_solver import Thresholds, rotation_matrix

ROOT = Path(__file__).resolve().parents[4]
TOOL = np.array([0.002, -0.001, 0.231])
TIP = np.array([0.4, 0.1, 0.2])
QUATERNIONS = [
    (1.0, 0.0, 0.0, 0.0),
    (0.9537, 0.3007, 0.0, 0.0),
    (0.9537, 0.0, 0.3007, 0.0),
    (0.9397, -0.2418, -0.2418, 0.0),
    (0.9659, 0.0, 0.1830, 0.1830),
    (0.9659, -0.1830, 0.0, -0.1830),
]


class FakeDriver:
    def __init__(self):
        self.next = 0
        self.fail = False
        self.reloads = []
        self.reload_result = {"success": True, "api2_status": 0, "active_name": "tcpgrip",
                              "applied_xyz_m": [0.002, -0.001, 0.231], "message": "ok"}

    def read_flange(self, arm):
        if self.fail:
            return {"success": False, "api2_status": -1, "message": "joint state unavailable"}
        quaternion = QUATERNIONS[self.next % len(QUATERNIONS)]
        self.next += 1
        position = TIP - rotation_matrix(quaternion) @ TOOL
        return {"success": True, "api2_status": 0, "joints_deg": [0.0] * 6, "position_m": position.tolist(),
                "quaternion_wxyz": list(quaternion), "active_tool": "tcpgrip",
                "active_tool_xyz_m": [0.0, 0.0, 0.25], "message": "flange pose read"}

    def reload_tool(self, arm, tool):
        self.reloads.append((arm, tool))
        return dict(self.reload_result)


@pytest.fixture
def setup(tmp_path):
    coordinates = tmp_path / "ros/realman_coordinates.yaml"
    coordinates.parent.mkdir()
    coordinates.write_text((ROOT / "config/ros/realman_coordinates.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    config = ToolCalibrationConfig(coordinates, tmp_path / "ros/.backups", Thresholds(), 2.0, 10.0)
    driver = FakeDriver()
    store = ToolCalibrationStore(config, driver.read_flange, driver.reload_tool,
                                 clock=lambda: datetime(2026, 12, 15, 9, 0, 0))
    return store, driver, coordinates


def test_initial_state_uses_default_tool(setup):
    store, _driver, _ = setup
    state = store.state("r")
    assert state["tool"] == "tcpgrip" and state["default_tool"] == "tcpgrip"
    assert state["samples"] == [] and not state["solution"]["solved"]
    assert "pose6d_perception" in state["restart_needed"]


def test_samples_solve_and_apply(setup):
    store, driver, coordinates = setup
    for _ in range(6):
        state = store.sample("r", "tcpgrip")
    assert state["solution"]["applicable"]
    assert state["samples"][0]["residual_mm"] < 0.1

    result = store.apply("r", "tcpgrip", state["sha"])

    assert result["write"]["after"] == [0.002, -0.001, 0.231]
    assert result["reload"]["success"] and driver.reloads == [("r", "tcpgrip")]
    assert "tool-calib 2026-12-15 09:00 rms" in coordinates.read_text(encoding="utf-8")
    assert result["state"]["current"]["xyz_m"] == [0.002, -0.001, 0.231]


def test_apply_refuses_when_gates_fail(setup):
    store, driver, _ = setup
    store.sample("r", "tcpgrip")
    with pytest.raises(ToolCalibrationError):
        store.apply("r", "tcpgrip", store.state("r")["sha"])
    assert driver.reloads == []


def test_apply_with_stale_sha_conflicts(setup):
    store, _driver, _ = setup
    for _ in range(6):
        store.sample("r", "tcpgrip")
    with pytest.raises(CoordinatesConflict):
        store.apply("r", "tcpgrip", "0" * 64)


def test_reload_failure_is_reported_after_file_write(setup):
    store, driver, coordinates = setup
    for _ in range(6):
        state = store.sample("r", "tcpgrip")
    driver.reload_result = {"success": False, "api2_status": -1, "active_name": "",
                            "applied_xyz_m": [0, 0, 0], "message": "arm r is busy; tool reload refused"}
    result = store.apply("r", "tcpgrip", state["sha"])
    assert not result["reload"]["success"]
    assert "0.2310" in coordinates.read_text(encoding="utf-8")


def test_exclude_delete_and_select(setup):
    store, _driver, _ = setup
    for _ in range(5):
        store.sample("r", "tcpgrip")
    state = store.set_excluded("r", 1, True)
    assert state["samples"][1]["excluded"] and state["samples"][1]["residual_mm"] is None
    assert state["solution"]["checks"]["min_samples"]["value"] == 4
    state = store.delete("r", 0)
    assert [sample["index"] for sample in state["samples"]] == [0, 1, 2, 3]
    assert store.delete("r", None)["samples"] == []
    store.sample("r", "tcpgrip")
    with pytest.raises(ToolCalibrationError):
        store.select("r", "missing")


def test_driver_failure_and_bad_input(setup):
    store, driver, _ = setup
    driver.fail = True
    with pytest.raises(ToolCalibrationUnavailable):
        store.sample("r", "tcpgrip")
    with pytest.raises(ToolCalibrationError):
        store.state("x")
    with pytest.raises(ToolCalibrationError):
        store.set_excluded("r", 7, True)


def test_loads_root_config():
    config = load_tool_calibration_config(
        ROOT / "config/ros/realman_web_control.yaml", ROOT / "config/ros/realman_coordinates.yaml")
    assert config is not None
    assert config.thresholds == Thresholds(4, 1.0, 20.0, 0.05)
    assert config.backup_dir == ROOT / "config/ros/.backups"
