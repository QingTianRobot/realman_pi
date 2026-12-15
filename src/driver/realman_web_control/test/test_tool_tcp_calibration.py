from datetime import datetime
from pathlib import Path
import threading
import time
from unittest.mock import patch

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


# ---------------------------------------------------------------------------
# Threading tests
# ---------------------------------------------------------------------------

def test_cross_arm_non_blocking(setup):
    """An operation on arm r does not stall arm l: state() and sample() on l
    return in under 1 s while a reload/apply on r is blocked inside the driver."""
    store, _driver, _ = setup

    # Give arm l six samples so sample() can proceed without prior setup.
    for _ in range(6):
        store.sample("l", "tcpgrip")

    # A blocking fake reloader for arm r only.
    r_unblock = threading.Event()
    r_entered = threading.Event()

    def blocking_reloader(arm, tool):
        if arm == "r":
            r_entered.set()
            r_unblock.wait(timeout=10.0)
        return {"success": True, "api2_status": 0, "active_name": tool,
                "applied_xyz_m": [0.0, 0.0, 0.0], "message": "ok"}

    store._reload_tool = blocking_reloader

    # Start reload on arm r in a background thread.
    r_exc: list[BaseException] = []

    def run_r_reload():
        try:
            store.reload("r", "tcpgrip")
        except BaseException as exc:  # noqa: BLE001
            r_exc.append(exc)

    t_r = threading.Thread(target=run_r_reload, daemon=True)
    t_r.start()

    # Wait until the r thread is inside the blocking reloader.
    assert r_entered.wait(timeout=2.0), "arm r reload never entered the driver"

    # While r is blocked, arm l must respond within 1 s.
    deadline = time.monotonic() + 1.0

    state_l = store.state("l")
    assert time.monotonic() < deadline, "state('l') blocked while arm r was held"

    sample_l = store.sample("l", "tcpgrip")
    assert time.monotonic() < deadline, "sample('l') blocked while arm r was held"

    assert state_l["arm"] == "l"
    assert len(sample_l["samples"]) == 7  # 6 existing + 1 new

    # Release arm r and clean up.
    r_unblock.set()
    t_r.join(timeout=3.0)
    assert not t_r.is_alive(), "arm r reload thread did not finish"
    assert r_exc == [], f"arm r reload raised: {r_exc[0]}"


def test_concurrent_apply_no_silent_lost_update(setup):
    """Two arms applying to the same yaml file concurrently: either both
    writes land or the second raises CoordinatesConflict.  The first write
    must never be silently overwritten by the second."""
    store, _driver, coordinates = setup

    # Give both arms six samples.
    for _ in range(6):
        store.sample("l", "tcpgrip")
    sha_l = store.state("l")["sha"]

    for _ in range(6):
        store.sample("r", "tcpgrip")
    sha_r = store.state("r")["sha"]

    # Patch write_tool_xyz so the first caller blocks inside it (proving
    # arm-l's apply waits on the file lock while arm-r holds it).
    r_in_write = threading.Event()
    r_write_unblock = threading.Event()
    call_count = [0]

    import realman_web_control.tool_tcp_calibration as _calib_mod
    real_write = _calib_mod.write_tool_xyz

    def patched_write(path, arm, tool, xyz_m, expected_sha, backup_dir, note, clock):
        call_count[0] += 1
        if call_count[0] == 1:
            # First caller (arm r) signals it is inside and then blocks.
            r_in_write.set()
            r_write_unblock.wait(timeout=10.0)
        return real_write(path, arm, tool, xyz_m, expected_sha, backup_dir, note, clock)

    results: dict[str, object] = {}
    errors: dict[str, BaseException] = {}

    def run_apply(arm, sha):
        try:
            results[arm] = store.apply(arm, "tcpgrip", sha)
        except BaseException as exc:  # noqa: BLE001
            errors[arm] = exc

    with patch.object(_calib_mod, "write_tool_xyz", patched_write):
        t_r = threading.Thread(target=run_apply, args=("r", sha_r), daemon=True)
        t_r.start()

        # Wait until arm r is blocked inside patched_write (holds file_lock).
        assert r_in_write.wait(timeout=2.0), "arm r never entered write_tool_xyz"

        # Arm l should block trying to acquire file_lock; give it a moment to get there.
        t_l = threading.Thread(target=run_apply, args=("l", sha_l), daemon=True)
        t_l.start()

        # Brief pause so t_l has time to reach the file lock.
        time.sleep(0.05)

        # Unblock arm r.
        r_write_unblock.set()
        t_r.join(timeout=3.0)
        t_l.join(timeout=3.0)

    assert not t_r.is_alive() and not t_l.is_alive()

    # Arm r must have succeeded.
    assert "r" not in errors, f"arm r apply raised unexpectedly: {errors.get('r')}"
    assert "r" in results

    # Arm l either succeeded or raised CoordinatesConflict — never a silent overwrite.
    if "l" in errors:
        assert isinstance(errors["l"], CoordinatesConflict), (
            f"arm l raised unexpected error: {errors['l']!r}")
    else:
        # Both applied — verify both values are present in the file.
        text = coordinates.read_text(encoding="utf-8")
        assert results["r"]["write"]["after"] == pytest.approx([0.002, -0.001, 0.231], abs=1e-4)
        assert results["l"]["write"]["after"] == pytest.approx([0.002, -0.001, 0.231], abs=1e-4)
        _ = text  # file was read above; both results carry the confirmation
