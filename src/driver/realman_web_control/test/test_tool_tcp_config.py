from datetime import datetime
from pathlib import Path

import pytest
import yaml

from realman_web_control.tool_tcp_config import (
    CoordinatesConflict, CoordinatesFileError, read_arm_tools, write_tool_xyz,
)

ROOT = Path(__file__).resolve().parents[4]
REAL = ROOT / "config/ros/realman_coordinates.yaml"
NOW = datetime(2026, 12, 15, 14, 30, 5)


@pytest.fixture
def coordinates(tmp_path):
    path = tmp_path / "ros/realman_coordinates.yaml"
    path.parent.mkdir()
    path.write_text(REAL.read_text(encoding="utf-8"), encoding="utf-8")
    return path


def test_reads_tools_of_one_arm(coordinates):
    arm = read_arm_tools(coordinates, "r")
    assert arm.default_tool == "tcpgrip"
    assert arm.tools["tcpgrip"].controller_name == "tcpgrip"
    assert len(arm.tools["tcpgrip"].xyz_m) == 3
    assert len(arm.sha) == 64


def test_writes_only_the_target_line(coordinates, tmp_path):
    before_text = coordinates.read_text(encoding="utf-8")
    arm = read_arm_tools(coordinates, "r")

    result = write_tool_xyz(coordinates, "r", "tcpgrip", [0.00123, -0.0, 0.23149], arm.sha,
                            tmp_path / "ros/.backups", "rms 0.42 mm n=6", NOW)

    after_text = coordinates.read_text(encoding="utf-8")
    changed = [(a, b) for a, b in zip(before_text.splitlines(), after_text.splitlines()) if a != b]
    assert len(changed) == 1
    assert changed[0][1].strip() == "xyz_m: [0.0012, 0.0000, 0.2315]  # tool-calib 2026-12-15 14:30 rms 0.42 mm n=6"
    assert len(before_text.splitlines()) == len(after_text.splitlines())
    before_data, after_data = yaml.safe_load(before_text), yaml.safe_load(after_text)
    before_data["robots"]["r"]["tools"]["tcpgrip"]["pose"]["xyz_m"] = [0.0012, 0.0, 0.2315]
    assert after_data == before_data
    assert result["after"] == [0.0012, 0.0, 0.2315]
    assert Path(result["backup"]).read_text(encoding="utf-8") == before_text
    assert Path(result["backup"]).name == "realman_coordinates.yaml.20261215_143005"
    assert result["sha"] == read_arm_tools(coordinates, "r").sha


def test_second_write_replaces_previous_calibration_comment(coordinates, tmp_path):
    sha = read_arm_tools(coordinates, "l").sha
    first = write_tool_xyz(coordinates, "l", "tcpgrip", [0, 0, 0.21], sha, tmp_path / "b", "rms 0.50 mm n=5", NOW)
    write_tool_xyz(coordinates, "l", "tcpgrip", [0, 0, 0.212], first["sha"], tmp_path / "b", "rms 0.30 mm n=7",
                   datetime(2026, 12, 15, 14, 30, 5))
    lines = [line for line in coordinates.read_text(encoding="utf-8").splitlines() if "tool-calib" in line]
    assert len(lines) == 1 and lines[0].strip().startswith("xyz_m: [0.0000, 0.0000, 0.2120]  # tool-calib")
    assert len(list((tmp_path / "b").iterdir())) == 2


def test_stale_sha_is_a_conflict(coordinates, tmp_path):
    with pytest.raises(CoordinatesConflict):
        write_tool_xyz(coordinates, "l", "tcpgrip", [0, 0, 0.2], "0" * 64, tmp_path / "b", "n", NOW)


def test_unknown_tool_and_non_flow_list_are_rejected(coordinates, tmp_path):
    sha = read_arm_tools(coordinates, "l").sha
    with pytest.raises(CoordinatesFileError):
        write_tool_xyz(coordinates, "l", "missing", [0, 0, 0.2], sha, tmp_path / "b", "n", NOW)
    text = coordinates.read_text(encoding="utf-8").replace(
        "          xyz_m: [0.0, 0.0, 0.250]\n", "          xyz_m:\n            - 0.0\n            - 0.0\n            - 0.25\n", 1)
    coordinates.write_text(text, encoding="utf-8")
    with pytest.raises(CoordinatesFileError):
        write_tool_xyz(coordinates, "l", "tcpgrip", [0, 0, 0.2], read_arm_tools(coordinates, "l").sha,
                       tmp_path / "b", "n", NOW)


def test_rejects_non_finite_values(coordinates, tmp_path):
    sha = read_arm_tools(coordinates, "l").sha
    with pytest.raises(CoordinatesFileError):
        write_tool_xyz(coordinates, "l", "tcpgrip", [0, float("nan"), 0.2], sha, tmp_path / "b", "n", NOW)
