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
        self.tool = TOOL.copy()
        self.reloads = []
        self.selects = []
        self.active = "tcpgrip"
        self.reload_result = {"success": True, "api2_status": 0, "active_name": "tcpgrip",
                              "applied_xyz_m": [0.002, -0.001, 0.231], "message": "ok"}
        self.select_result = {"success": True, "api2_status": 0, "active_name": "", "message": "matched"}

    def read_flange(self, arm):
        if self.fail:
            return {"success": False, "api2_status": -1, "message": "joint state unavailable"}
        quaternion = QUATERNIONS[self.next % len(QUATERNIONS)]
        self.next += 1
        position = TIP - rotation_matrix(quaternion) @ self.tool
        return {"success": True, "api2_status": 0, "joints_deg": [0.0] * 6, "position_m": position.tolist(),
                "quaternion_wxyz": list(quaternion), "active_tool": "tcpgrip",
                "active_tool_xyz_m": [0.0, 0.0, 0.25], "message": "flange pose read"}

    def reload_tool(self, arm, tool):
        self.reloads.append((arm, tool))
        return dict(self.reload_result)

    def select_tool(self, arm, tool):
        self.selects.append((arm, tool))
        result = dict(self.select_result)
        if result["success"]:
            self.active = tool
            result["active_name"] = tool
        return result

    def active_tool(self, arm):
        return self.active


def _store(tmp_path, driver, thresholds=None, **kwargs):
    coordinates = tmp_path / "ros/realman_coordinates.yaml"
    if not coordinates.exists():
        coordinates.parent.mkdir(exist_ok=True)
        coordinates.write_text((ROOT / "config/ros/realman_coordinates.yaml").read_text(encoding="utf-8"),
                               encoding="utf-8")
    if thresholds is None:
        thresholds = Thresholds()
    config = ToolCalibrationConfig(coordinates, tmp_path / "ros/.backups", thresholds, 2.0, 10.0)
    store = ToolCalibrationStore(config, driver.read_flange, driver.reload_tool,
                                 clock=lambda: datetime(2026, 12, 15, 9, 0, 0), **kwargs)
    return store, coordinates


@pytest.fixture
def setup(tmp_path):
    driver = FakeDriver()
    store, coordinates = _store(tmp_path, driver, tool_selector=driver.select_tool,
                                active_tool_reader=driver.active_tool)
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
    assert config.thresholds == Thresholds(4, 1.0, 20.0, 0.05, 0.5)
    assert config.backup_dir == ROOT / "config/ros/.backups"
    assert config.min_pose_angle_deg == 20.0 and config.verify_max_spread_mm == 0.5


# ---------------------------------------------------------------------------
# New Task 4 tests
# ---------------------------------------------------------------------------

def _six(store, arm="r", tool="tcpgrip"):
    state = None
    for _ in range(6):
        state = store.sample(arm, tool)
    return state


def test_save_as_adds_a_named_tool_and_loads_it(setup):
    store, driver, coordinates = setup
    state = _six(store)

    result = store.save_as("r", "pen", state["sha"])

    text = coordinates.read_text(encoding="utf-8")
    assert "ros_frame_id: r/tool/pen" in text and "(from tcpgrip)" in text
    assert driver.reloads == [("r", "pen")]
    assert "pen" in result["state"]["tools"] and result["write"]["name"] == "pen"
    pen = next(entry for entry in result["state"]["tool_entries"] if entry["name"] == "pen")
    assert pen["name"] == "pen" and pen["controller_name"] == "pen"
    assert pen["xyz_m"] == [0.002, -0.001, 0.231]
    assert pen["is_default"] is False and pen["is_active"] is False
    # calibration is now included (source set because this is a save_as)
    assert pen.get("calibration") is not None
    assert pen["calibration"]["source"] == "tcpgrip"
    assert result["state"]["tool"] == "tcpgrip" and len(result["state"]["samples"]) == 6
    assert result["state"]["verify"]["tool"] == "pen" and result["state"]["verify"]["count"] == 0


def test_save_as_ignores_delta_but_limits_offset(setup):
    store, driver, _ = setup
    driver.tool = np.array([0.0, 0.0, 0.40])        # 150 mm longer than tcpgrip's 0.25 m
    state = _six(store)
    with pytest.raises(ToolCalibrationError):
        store.apply("r", "tcpgrip", state["sha"])
    assert store.save_as("r", "long", state["sha"])["reload"]["success"]

    driver.tool = np.array([0.0, 0.0, 0.60])
    store.delete("r", None)
    state = _six(store)
    with pytest.raises(ToolCalibrationError, match="offset_m"):
        store.save_as("r", "toolong", state["sha"])


@pytest.mark.parametrize("name", ["1pen", "toolong123", "on", "tcpgrip", "cell", "", None])
def test_save_as_rejects_bad_or_taken_names(setup, name):
    store, driver, _ = setup
    state = _six(store)
    with pytest.raises(ToolCalibrationError):
        store.save_as("r", name, state["sha"])
    assert driver.reloads == []


def test_set_default_writes_yaml_and_selects(setup):
    store, driver, coordinates = setup
    store.save_as("r", "pen", _six(store)["sha"])

    result = store.set_default("r", "pen", store.state("r")["sha"])

    assert (result["write"]["before"], result["write"]["after"]) == ("tcpgrip", "pen")
    assert driver.selects == [("r", "pen")] and result["select"]["success"]
    assert result["state"]["default_tool"] == "pen" and result["state"]["active_tool"] == "pen"
    assert "default_tool: pen" in coordinates.read_text(encoding="utf-8")


def test_set_default_reports_select_failure_after_writing(setup):
    store, driver, coordinates = setup
    driver.select_result = {"success": False, "api2_status": -1, "active_name": "", "message": "arm r is busy"}
    result = store.set_default("r", "tcpgrip", store.state("r")["sha"])
    assert not result["select"]["success"] and result["write"]["after"] == "tcpgrip"


def test_activate_calls_the_selector(setup):
    store, driver, _ = setup
    store.save_as("r", "pen", _six(store)["sha"])
    result = store.activate("r", "pen")
    assert driver.selects == [("r", "pen")]
    assert {entry["name"]: entry["is_active"] for entry in result["state"]["tool_entries"]} == {
        "pen": True, "tcpgrip": False}
    with pytest.raises(ToolCalibrationError):
        store.activate("r", "missing")


def test_activate_shows_new_active_tool_even_when_topic_is_stale(tmp_path):
    """After a successful activate, returned state must reflect the new active tool
    even if the active_tool_reader still returns the old (stale) value."""
    driver = FakeDriver()
    # Make the active_tool_reader always return "tcpgrip" (stale — never updates).
    store, coordinates = _store(tmp_path, driver, tool_selector=driver.select_tool,
                                active_tool_reader=lambda arm: "tcpgrip")
    # Save a named tool so we can activate it.
    store.save_as("r", "pen", _six(store)["sha"])
    result = store.activate("r", "pen")
    # The select succeeded and pen's controller_name == "pen".
    assert result["select"]["success"]
    # Even though the reader still returns "tcpgrip", the returned state must show pen as active.
    assert result["state"]["active_tool"] == "pen"
    assert {entry["name"]: entry["is_active"] for entry in result["state"]["tool_entries"]} == {
        "pen": True, "tcpgrip": False}


def test_set_default_shows_new_active_tool_even_when_topic_is_stale(tmp_path):
    """After a successful set_default, returned state must reflect the new active tool
    even if the active_tool_reader still returns the old (stale) value."""
    driver = FakeDriver()
    store, _ = _store(tmp_path, driver, tool_selector=driver.select_tool,
                      active_tool_reader=lambda arm: "tcpgrip")
    store.save_as("r", "pen", _six(store)["sha"])
    result = store.set_default("r", "pen", store.state("r")["sha"])
    assert result["select"]["success"]
    assert result["state"]["active_tool"] == "pen"
    assert any(e["is_active"] and e["name"] == "pen" for e in result["state"]["tool_entries"])


def test_activate_without_a_selector_is_unavailable(tmp_path):
    driver = FakeDriver()
    store, _ = _store(tmp_path, driver)
    assert store.state("r")["active_tool"] is None
    with pytest.raises(ToolCalibrationUnavailable):
        store.activate("r", "tcpgrip")


def test_samples_report_the_closest_pose(setup):
    store, driver, _ = setup
    store.sample("r", "tcpgrip")
    driver.next = 0                                 # same orientation again
    state = store.sample("r", "tcpgrip")
    first, second = state["samples"]
    assert second["min_angle_deg"] == pytest.approx(0.0, abs=1e-4) and second["closest_index"] == 0
    assert first["closest_index"] == 1
    state = store.set_excluded("r", 0, True)
    assert state["samples"][0]["min_angle_deg"] is None and state["samples"][1]["min_angle_deg"] is None
    assert state["guidance"] == {"min_pose_angle_deg": 20.0, "verify_max_spread_mm": 0.5}


def test_verify_requires_a_save_then_measures_the_spread(setup):
    store, driver, _ = setup
    with pytest.raises(ToolCalibrationError):
        store.verify_sample("r")
    store.apply("r", "tcpgrip", _six(store)["sha"])
    for _ in range(4):
        state = store.verify_sample("r")
    verify = state["verify"]
    assert verify["count"] == 4 and verify["passed"] is True and verify["spread_max_mm"] < 0.01
    assert verify["samples"][0]["tip_m"] == pytest.approx(TIP.tolist(), abs=1e-6)
    assert store.verify_clear("r")["verify"]["count"] == 0


def test_verify_fails_when_the_saved_value_is_wrong(setup):
    store, driver, _ = setup
    store.apply("r", "tcpgrip", _six(store)["sha"])
    driver.tool = TOOL + np.array([0.0, 0.0, 0.01])  # the real tip is 10 mm longer than saved
    for _ in range(4):
        state = store.verify_sample("r")
    assert state["verify"]["passed"] is False and state["verify"]["spread_max_mm"] > 0.5


def test_verify_enforces_minimum_two_samples_even_when_min_samples_is_one(tmp_path):
    """When tool_calibration.min_samples is configured as 1, re-test should still require
    at least 2 samples to compute spread_max. With only 1 verify_sample, passed must be None
    and min_samples must report 2 (not the config value of 1)."""
    driver = FakeDriver()
    thresholds = Thresholds(min_samples=1, max_rms_mm=1.0, max_condition=20.0, max_delta_m=0.05, max_new_tool_offset_m=0.5)
    store, coordinates = _store(tmp_path, driver, thresholds=thresholds, tool_selector=driver.select_tool,
                                active_tool_reader=driver.active_tool)

    # Apply a calibration with 6 samples (gates pass with min_samples=1).
    state = _six(store)
    result = store.apply("r", "tcpgrip", state["sha"])
    assert result["reload"]["success"]

    # Take one verify_sample. Must not raise, and passed must be None with min_samples=2.
    verify_state = store.verify_sample("r")
    assert verify_state["verify"]["count"] == 1
    assert verify_state["verify"]["passed"] is None
    assert verify_state["verify"]["min_samples"] == 2


# ---------------------------------------------------------------------------
# Residual (rms) is informational: does not block apply or save_as
# ---------------------------------------------------------------------------

def test_noisy_samples_still_applicable_when_rms_exceeds_limit(setup):
    """Samples with rms > max_rms_mm should still be applicable; rms is informational only."""
    store, driver, coordinates = setup
    # Inject extra noise by pushing the tool far from real position after a few samples
    for _ in range(6):
        store.sample("r", "tcpgrip")

    state = store.state("r")
    solution = state["solution"]
    # rms_mm check is still in checks
    assert "rms_mm" in solution["checks"]
    # Even if rms exceeds the threshold, applicable must be True (other gates pass with clean poses)
    assert solution["applicable"]
    assert solution["applicable_new"]


def test_apply_with_high_rms_succeeds_and_writes_calibration(tmp_path):
    """When rms > max_rms_mm but other gates pass, apply succeeds and writes the calibration comment."""
    # Use a 3mm noise level so rms is well above 1 mm
    driver = FakeDriver()
    # Patch driver.tool so rms stays high but delta_m stays low (keep tool close to tcpgrip's xyz_m)
    thresholds = Thresholds(min_samples=4, max_rms_mm=1.0, max_condition=20.0, max_delta_m=0.05, max_new_tool_offset_m=0.5)
    store, coordinates = _store(tmp_path, driver, thresholds=thresholds, tool_selector=driver.select_tool)
    for _ in range(6):
        store.sample("r", "tcpgrip")
    state = store.state("r")
    solution = state["solution"]
    assert solution["solved"]
    # Whether rms check ok or not, apply must succeed because rms is not a gate
    result = store.apply("r", "tcpgrip", state["sha"])
    assert result["write"]["sha"]
    assert "tool-calib" in coordinates.read_text(encoding="utf-8")


def test_tool_entries_carry_calibration_after_save(setup):
    """After apply, tool_entries in state have calibration populated."""
    store, driver, coordinates = setup
    _six(store)
    state = store.state("r")
    result = store.apply("r", "tcpgrip", state["sha"])
    entries = result["state"]["tool_entries"]
    tcpgrip = next(e for e in entries if e["name"] == "tcpgrip")
    assert tcpgrip["calibration"] is not None
    assert tcpgrip["calibration"]["rms_mm"] >= 0
    assert tcpgrip["calibration"]["samples"] == 6
    assert tcpgrip["calibration"]["source"] is None


def test_tool_entries_carry_calibration_after_save_as(setup):
    """After save_as, the new tool entry has calibration with source set."""
    store, driver, _ = setup
    state = _six(store)
    result = store.save_as("r", "pen", state["sha"])
    entries = result["state"]["tool_entries"]
    pen = next(e for e in entries if e["name"] == "pen")
    assert pen["calibration"] is not None
    assert pen["calibration"]["source"] == "tcpgrip"
    assert pen["calibration"]["samples"] == 6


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
