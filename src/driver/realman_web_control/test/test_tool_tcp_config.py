import re
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from realman_web_control.tool_tcp_config import (
    CoordinatesConflict, CoordinatesFileError, TOOL_NAME, add_tool, name_loads_as_string, read_arm_tools,
    write_default_tool, write_tool_xyz,
)

ROOT = Path(__file__).resolve().parents[4]
REAL = ROOT / "config/ros/realman_coordinates.yaml"
NOW = datetime(2026, 12, 15, 14, 30, 5)


def _first_l_xyz_line(text):
    """The first robot's (l) tool xyz_m line, whatever values this checkout's yaml holds."""
    match = re.search(r"^          xyz_m: \[[^\]\n]*\]\n", text, re.MULTILINE)
    assert match is not None
    return match.group(0)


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
    text = coordinates.read_text(encoding="utf-8")
    text = text.replace(
        _first_l_xyz_line(text), "          xyz_m:\n            - 0.0\n            - 0.0\n            - 0.25\n", 1)
    coordinates.write_text(text, encoding="utf-8")
    with pytest.raises(CoordinatesFileError):
        write_tool_xyz(coordinates, "l", "tcpgrip", [0, 0, 0.2], read_arm_tools(coordinates, "l").sha,
                       tmp_path / "b", "n", NOW)


def test_rejects_non_finite_values(coordinates, tmp_path):
    sha = read_arm_tools(coordinates, "l").sha
    with pytest.raises(CoordinatesFileError):
        write_tool_xyz(coordinates, "l", "tcpgrip", [0, float("nan"), 0.2], sha, tmp_path / "b", "n", NOW)


def test_preserves_non_calib_comment(coordinates, tmp_path):
    """Test that trailing comments other than # tool-calib are preserved."""
    # Add a comment to the xyz_m line
    text = coordinates.read_text(encoding="utf-8")
    line = _first_l_xyz_line(text)
    text = text.replace(line, line.rstrip("\n") + "  # nominal from drawing\n", 1)
    coordinates.write_text(text, encoding="utf-8")

    sha = read_arm_tools(coordinates, "l").sha
    write_tool_xyz(coordinates, "l", "tcpgrip", [0.1, 0.2, 0.21], sha, tmp_path / "b", "rms 0.10 mm n=4", NOW)

    result_text = coordinates.read_text(encoding="utf-8")
    tool_lines = [line for line in result_text.splitlines() if "xyz_m:" in line and "0.1000" in line]
    assert len(tool_lines) > 0
    # The line should preserve the original comment
    tool_line = tool_lines[0]
    assert "# tool-calib 2026-12-15 14:30 rms 0.10 mm n=4; nominal from drawing" in tool_line

    # Second write should preserve the comment only once (not duplicate it)
    sha2 = read_arm_tools(coordinates, "l").sha
    now2 = datetime(2026, 12, 15, 14, 31, 5)
    write_tool_xyz(coordinates, "l", "tcpgrip", [0.15, 0.25, 0.212], sha2, tmp_path / "b", "rms 0.05 mm n=5", now2)
    result_text2 = coordinates.read_text(encoding="utf-8")
    tool_lines2 = [line for line in result_text2.splitlines() if "xyz_m:" in line and "0.1500" in line]
    assert len(tool_lines2) > 0
    tool_line2 = tool_lines2[0]
    # Should have exactly one instance of the original comment
    assert tool_line2.count("nominal from drawing") == 1
    assert "# tool-calib 2026-12-15 14:31 rms 0.05 mm n=5; nominal from drawing" in tool_line2


def test_single_file_read_during_write(coordinates, tmp_path, monkeypatch):
    """Test that the file is read exactly once per write_tool_xyz call."""
    read_count = 0
    original_read_text = Path.read_text

    def counting_read_text(self, *args, **kwargs):
        nonlocal read_count
        read_count += 1
        return original_read_text(self, *args, **kwargs)

    sha = read_arm_tools(coordinates, "l").sha
    read_count = 0  # Reset after initial read_arm_tools call

    monkeypatch.setattr(Path, "read_text", counting_read_text)
    write_tool_xyz(coordinates, "l", "tcpgrip", [0.05, 0.1, 0.22], sha, tmp_path / "b", "rms 0.15 mm n=3", NOW)

    # Should read the file exactly once (the initial _load call)
    assert read_count == 1


def _r_section(text):
    start = text.index("\n  r:\n")
    return start, text[start:]


def test_add_tool_inserts_a_block_after_the_last_tool(coordinates, tmp_path):
    before_l = read_arm_tools(coordinates, "l")
    sha = read_arm_tools(coordinates, "r").sha

    result = add_tool(coordinates, "r", "pen", [0.00123, -0.0, 0.18731], "tcpgrip", sha,
                      tmp_path / "b", "rms 0.42 mm n=6 (from tcpgrip)", NOW)

    arm = read_arm_tools(coordinates, "r")
    assert arm.tools["pen"].xyz_m == (0.0012, 0.0, 0.1873)
    assert arm.tools["pen"].controller_name == "pen"
    assert arm.tools["pen"].quaternion_wxyz == arm.tools["tcpgrip"].quaternion_wxyz
    assert arm.default_tool == "tcpgrip"
    assert read_arm_tools(coordinates, "l").tools == before_l.tools
    text = coordinates.read_text(encoding="utf-8")
    start, section = _r_section(text)
    assert section.index("      pen:\n") < section.index("    work_frames:")
    assert section.index("      tcpgrip:\n") < section.index("      pen:\n")
    assert "        # tool-calib 2026-12-15 14:30 rms 0.42 mm n=6 (from tcpgrip)\n" in section
    assert "        ros_frame_id: r/tool/pen\n" in section
    assert "          xyz_m: [0.0012, 0.0000, 0.1873]\n" in section
    assert result["name"] == "pen" and result["source"] == "tcpgrip"
    assert result["after"] == [0.0012, 0.0, 0.1873] and result["sha"] == arm.sha
    assert len(list((tmp_path / "b").iterdir())) == 1


def test_add_tool_copies_payload_and_keeps_other_arms(coordinates, tmp_path):
    before = yaml.safe_load(coordinates.read_text(encoding="utf-8"))
    add_tool(coordinates, "r", "pen", [0.0, 0.0, 0.2], "tcpgrip", read_arm_tools(coordinates, "r").sha,
             tmp_path / "b", "n", NOW)
    after = yaml.safe_load(coordinates.read_text(encoding="utf-8"))
    pen = after["robots"]["r"]["tools"].pop("pen")
    source = before["robots"]["r"]["tools"]["tcpgrip"]
    assert pen["payload_kg"] == source["payload_kg"]
    assert pen["center_of_mass_m"] == source["center_of_mass_m"]
    assert pen["pose"]["quaternion_wxyz"] == source["pose"]["quaternion_wxyz"]
    assert after == before


@pytest.mark.parametrize("name", ["tcpgrip", "cell", "1pen", "toolong123", "on", "No", "null", "a-b", ""])
def test_add_tool_rejects_bad_or_taken_names(coordinates, tmp_path, name):
    sha = read_arm_tools(coordinates, "r").sha
    before = coordinates.read_text(encoding="utf-8")
    with pytest.raises(CoordinatesFileError):
        add_tool(coordinates, "r", name, [0.0, 0.0, 0.2], "tcpgrip", sha, tmp_path / "b", "n", NOW)
    assert coordinates.read_text(encoding="utf-8") == before


def test_add_tool_rejects_unknown_source_stale_sha_and_bad_values(coordinates, tmp_path):
    sha = read_arm_tools(coordinates, "r").sha
    with pytest.raises(CoordinatesFileError):
        add_tool(coordinates, "r", "pen", [0.0, 0.0, 0.2], "missing", sha, tmp_path / "b", "n", NOW)
    with pytest.raises(CoordinatesFileError):
        add_tool(coordinates, "r", "pen", [0.0, float("nan"), 0.2], "tcpgrip", sha, tmp_path / "b", "n", NOW)
    with pytest.raises(CoordinatesConflict):
        add_tool(coordinates, "r", "pen", [0.0, 0.0, 0.2], "tcpgrip", "0" * 64, tmp_path / "b", "n", NOW)


def test_add_tool_when_tools_is_the_last_block_without_trailing_newline(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text(
        "robots:\n"
        "  l:\n"
        "    default_tool: t\n"
        "    work_frames:\n"
        "      cell: {controller_name: cell}\n"
        "    tools:\n"
        "      t:\n"
        "        controller_name: t\n"
        "        pose:\n"
        "          xyz_m: [0.0, 0.0, 0.1]\n"
        "          quaternion_wxyz: [1.0, 0.0, 0.0, 0.0]\n"
        "        payload_kg: 0.5\n"
        "        center_of_mass_m: [0.0, 0.0, 0.0]", encoding="utf-8")
    add_tool(path, "l", "pen", [0.0, 0.0, 0.2], "t", read_arm_tools(path, "l").sha, tmp_path / "b", "n", NOW)
    tools = yaml.safe_load(path.read_text(encoding="utf-8"))["robots"]["l"]["tools"]
    assert list(tools) == ["t", "pen"] and tools["pen"]["pose"]["xyz_m"] == [0.0, 0.0, 0.2]


def test_write_default_tool_keeps_the_comment(coordinates, tmp_path):
    add_tool(coordinates, "r", "pen", [0.0, 0.0, 0.2], "tcpgrip", read_arm_tools(coordinates, "r").sha,
             tmp_path / "b", "n", NOW)
    text = coordinates.read_text(encoding="utf-8")
    start, section = _r_section(text)
    section = section.replace("    default_tool: tcpgrip\n", "    default_tool: tcpgrip  # gripper\n", 1)
    coordinates.write_text(text[:start] + section, encoding="utf-8")

    result = write_default_tool(coordinates, "r", "pen", read_arm_tools(coordinates, "r").sha, tmp_path / "b", NOW)

    assert read_arm_tools(coordinates, "r").default_tool == "pen"
    assert read_arm_tools(coordinates, "l").default_tool == "tcpgrip"
    assert "    default_tool: pen  # gripper\n" in coordinates.read_text(encoding="utf-8")
    assert result["before"] == "tcpgrip" and result["after"] == "pen"


def test_write_default_tool_rejects_unknown_tool_and_stale_sha(coordinates, tmp_path):
    sha = read_arm_tools(coordinates, "r").sha
    with pytest.raises(CoordinatesFileError):
        write_default_tool(coordinates, "r", "missing", sha, tmp_path / "b", NOW)
    with pytest.raises(CoordinatesConflict):
        write_default_tool(coordinates, "r", "tcpgrip", "0" * 64, tmp_path / "b", NOW)


def test_calibration_parsed_after_write_tool_xyz(coordinates, tmp_path):
    """After write_tool_xyz, the tool entry has calibration parsed from the inline comment."""
    sha = read_arm_tools(coordinates, "r").sha
    write_tool_xyz(coordinates, "r", "tcpgrip", [0.001, 0.0, 0.230], sha,
                   tmp_path / "b", "rms 0.42 mm n=6", NOW)
    arm = read_arm_tools(coordinates, "r")
    calib = arm.tools["tcpgrip"].calibration
    assert calib is not None
    assert calib["time"] == "2026-12-15 14:30"
    assert abs(calib["rms_mm"] - 0.42) < 1e-9
    assert calib["samples"] == 6
    assert calib["source"] is None


def test_calibration_parsed_after_add_tool_with_source(coordinates, tmp_path):
    """After add_tool with 'rms 0.42 mm n=6 (from tcpgrip)', calibration has source."""
    sha = read_arm_tools(coordinates, "r").sha
    add_tool(coordinates, "r", "pen", [0.001, 0.0, 0.18], "tcpgrip", sha,
             tmp_path / "b", "rms 0.42 mm n=6 (from tcpgrip)", NOW)
    arm = read_arm_tools(coordinates, "r")
    calib = arm.tools["pen"].calibration
    assert calib is not None
    assert calib["time"] == "2026-12-15 14:30"
    assert abs(calib["rms_mm"] - 0.42) < 1e-9
    assert calib["samples"] == 6
    assert calib["source"] == "tcpgrip"


def test_calibration_none_when_no_comment(coordinates):
    """A tool without a tool-calib comment has calibration=None."""
    arm = read_arm_tools(coordinates, "r")
    # The real yaml has no tool-calib comment yet, so calibration should be None
    assert arm.tools["tcpgrip"].calibration is None


def test_calibration_does_not_affect_tools_equality_across_arms(coordinates, tmp_path):
    """Writing one arm's calibration comment does not change the other arm's tools equality."""
    before_l = read_arm_tools(coordinates, "l")
    sha_r = read_arm_tools(coordinates, "r").sha
    write_tool_xyz(coordinates, "r", "tcpgrip", [0.0, 0.0, 0.25], sha_r,
                   tmp_path / "b", "rms 0.10 mm n=5", NOW)
    # l arm tools should be unchanged
    after_l = read_arm_tools(coordinates, "l")
    assert after_l.tools == before_l.tools


def test_name_rules():
    assert TOOL_NAME.fullmatch("pen") and TOOL_NAME.fullmatch("P_1234567")
    assert not TOOL_NAME.fullmatch("1pen") and not TOOL_NAME.fullmatch("toolong123")
    assert name_loads_as_string("pen") and not name_loads_as_string("on") and not name_loads_as_string("NULL")


def test_read_arm_tools_lists_work_controller_names(coordinates):
    assert "cell" in read_arm_tools(coordinates, "r").work_controller_names


def test_add_tool_with_tiny_float_writes_valid_yaml(tmp_path):
    """payload_kg or center_of_mass values written via _number must round-trip as floats.

    Scientific notation without a decimal point (e.g. ``1e-05``) is read back as a string
    by PyYAML; the _number formatter must insert ``.0`` before the exponent marker.
    """
    coordinates = tmp_path / "ros/realman_coordinates.yaml"
    coordinates.parent.mkdir(exist_ok=True)
    # Build a minimal coordinates file where the source tool has payload_kg = 1e-05.
    source_yaml = (
        "robots:\n"
        "  r:\n"
        "    default_tool: tcpgrip\n"
        "    tools:\n"
        "      tcpgrip:\n"
        "        controller_name: tcpgrip\n"
        "        ros_frame_id: r/tool/tcpgrip\n"
        "        pose:\n"
        "          xyz_m: [0.0, 0.0, 0.25]\n"
        "          quaternion_wxyz: [1.0, 0.0, 0.0, 0.0]\n"
        "        payload_kg: 1e-05\n"
        "        center_of_mass_m: [0.0, 1e-05, 0.0]\n"
    )
    coordinates.write_text(source_yaml, encoding="utf-8")
    sha = read_arm_tools(coordinates, "r").sha

    result = add_tool(coordinates, "r", "pen", [0.0, 0.0, 0.1], "tcpgrip", sha,
                      tmp_path / "b", "rms 0.10 mm n=4 (from tcpgrip)", NOW)

    # The written file must load without errors and the new tool's fields must be floats.
    after = yaml.safe_load(coordinates.read_text(encoding="utf-8"))
    pen = after["robots"]["r"]["tools"]["pen"]
    assert isinstance(pen["payload_kg"], float), (
        f"payload_kg should be float but got {type(pen['payload_kg'])}: {pen['payload_kg']!r}")
    assert all(isinstance(v, float) for v in pen["center_of_mass_m"]), (
        f"center_of_mass_m has non-float: {pen['center_of_mass_m']!r}")
    assert isinstance(pen["pose"]["quaternion_wxyz"][0], float)
    assert result["name"] == "pen"
