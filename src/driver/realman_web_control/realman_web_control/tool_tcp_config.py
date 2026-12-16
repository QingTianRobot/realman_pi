"""Read tool frames from realman_coordinates.yaml and rewrite it line by line.

Three edits are supported, each changing only its own lines: one tool's
``xyz_m: [x, y, z]`` line, a new tool block appended after an arm's last tool, and an
arm's ``default_tool:`` value. Comments, other arms, quaternions and payloads are kept.
Every write is refused when the file changed since the caller read it (sha256), is
re-parsed to prove nothing else changed, and copies the old file to a timestamped backup.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime
import math
from pathlib import Path
import re
import shutil
from typing import Any, Sequence

import yaml

from .param_tuning import sha256_text, write_preserving

_KEY = re.compile(r"^(\s*)([A-Za-z0-9_.\-]+):")
_XYZ = re.compile(r"^(?P<indent>\s*)xyz_m:\s*\[[^\]]*\](?P<rest>.*)$")
_DEFAULT = re.compile(r"^(?P<indent>\s*)default_tool:\s*(?P<value>[^\s#]+)(?P<rest>.*)$")
_CALIB_RE = re.compile(
    r"tool-calib (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) rms ([0-9.]+) mm n=(\d+)"
    r"(?: \(from ([A-Za-z0-9_]+)\))?"
)
TOOL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,8}$")


class CoordinatesFileError(ValueError):
    """The coordinates file is unreadable or not in the expected shape."""


class CoordinatesConflict(RuntimeError):
    """The file changed after the caller read it."""


@dataclass(frozen=True)
class ToolEntry:
    name: str
    controller_name: str
    xyz_m: tuple[float, float, float]
    quaternion_wxyz: tuple[float, float, float, float]
    calibration: dict | None = None


@dataclass(frozen=True)
class ArmTools:
    default_tool: str
    tools: dict[str, ToolEntry]
    sha: str
    work_controller_names: tuple[str, ...] = ()


def _load(path: Path) -> tuple[str, dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
    except (OSError, yaml.YAMLError) as error:
        raise CoordinatesFileError(f"{path.name}: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("robots"), dict):
        raise CoordinatesFileError(f"{path.name}: robots mapping is missing")
    return text, data


def _parse_calibration(lines: list[str], tool_line: int) -> dict | None:
    """Scan lines from tool_line forward (up to the next sibling key) for a tool-calib annotation.

    Returns the last matching annotation as a dict with keys time/rms_mm/samples/source,
    or None if no annotation is found.
    """
    if tool_line < 0 or tool_line >= len(lines):
        return None
    tool_indent_match = _KEY.match(lines[tool_line])
    if tool_indent_match is None:
        return None
    tool_indent = len(tool_indent_match.group(1))
    last_match: re.Match | None = None
    for line in lines[tool_line + 1:]:
        stripped = line.strip()
        if not stripped:
            continue
        m = _KEY.match(line)
        if m is not None:
            indent = len(m.group(1))
            if indent <= tool_indent:
                break  # reached next sibling or parent
        cm = _CALIB_RE.search(line)
        if cm is not None:
            last_match = cm
    if last_match is None:
        return None
    return {
        "time": last_match.group(1),
        "rms_mm": float(last_match.group(2)),
        "samples": int(last_match.group(3)),
        "source": last_match.group(4),  # None when not present
    }


def read_arm_tools(path: Path, arm: str) -> ArmTools:
    text, data = _load(path)
    robot = data["robots"].get(arm)
    if not isinstance(robot, dict) or not isinstance(robot.get("tools"), dict):
        raise CoordinatesFileError(f"robots.{arm}.tools is missing")
    lines = text.splitlines(keepends=True)
    tools: dict[str, ToolEntry] = {}
    for name, tool in robot["tools"].items():
        try:
            pose = tool["pose"]
            # Find the tool's key line to scan its block for a calibration annotation.
            try:
                tool_line = _find_line(lines, ["robots", arm, "tools", str(name)])
            except CoordinatesFileError:
                tool_line = -1
            calibration = _parse_calibration(lines, tool_line)
            tools[str(name)] = ToolEntry(
                str(name), str(tool["controller_name"]),
                tuple(float(value) for value in pose["xyz_m"]),
                tuple(float(value) for value in pose["quaternion_wxyz"]),
                calibration,
            )
        except (KeyError, TypeError, ValueError) as error:
            raise CoordinatesFileError(f"robots.{arm}.tools.{name} is malformed: {error}") from error
    default_tool = str(robot.get("default_tool", ""))
    if default_tool not in tools:
        raise CoordinatesFileError(f"robots.{arm}.default_tool is not a configured tool")
    works = robot.get("work_frames") if isinstance(robot.get("work_frames"), dict) else {}
    work_names = tuple(str(work.get("controller_name")) for work in works.values()
                       if isinstance(work, dict) and work.get("controller_name") is not None)
    return ArmTools(default_tool, tools, sha256_text(text), work_names)


def _find_line(lines: list[str], key_path: list[str]) -> int:
    stack: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _KEY.match(line)
        if match is None:
            continue
        indent = len(match.group(1))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, match.group(2)))
        if [key for _, key in stack] == key_path:
            return index
    raise CoordinatesFileError(f"{'.'.join(key_path)} is not in the file")


def _format(value: float) -> str:
    text = f"{value:.4f}"
    return "0.0000" if text == "-0.0000" else text


def _backup_path(backup_dir: Path, name: str, now: datetime) -> Path:
    candidate = backup_dir / f"{name}.{now:%Y%m%d_%H%M%S}"
    counter = 1
    while candidate.exists():
        candidate = backup_dir / f"{name}.{now:%Y%m%d_%H%M%S}_{counter}"
        counter += 1
    return candidate


def write_tool_xyz(
    path: Path, arm: str, tool: str, xyz_m: Sequence[float], expected_sha: str,
    backup_dir: Path, note: str, now: datetime,
) -> dict[str, Any]:
    values = [float(value) for value in xyz_m]
    if len(values) != 3 or not all(math.isfinite(value) for value in values):
        raise CoordinatesFileError("xyz_m must be three finite numbers")
    text, before_data = _load(path)
    if sha256_text(text) != expected_sha:
        raise CoordinatesConflict(f"{path.name} changed since it was read; reload the page")
    # Check tool exists from already-loaded before_data to avoid a second file read
    if not isinstance(before_data.get("robots", {}).get(arm, {}).get("tools"), dict) or tool not in before_data["robots"][arm]["tools"]:
        raise CoordinatesFileError(f"robots.{arm}.tools.{tool} is not configured")
    lines = text.splitlines(keepends=True)
    index = _find_line(lines, ["robots", arm, "tools", tool, "pose", "xyz_m"])
    ending = "\n" if lines[index].endswith("\n") else ""
    match = _XYZ.match(lines[index].rstrip("\r\n"))
    if match is None:
        raise CoordinatesFileError(f"robots.{arm}.tools.{tool}.pose.xyz_m must be an inline [x, y, z] list")
    rounded = [float(_format(value)) for value in values]
    stamp = f"{now:%Y-%m-%d %H:%M}"
    # Preserve any existing trailing comment, whether from a previous tool-calib or other source
    rest = match.group('rest').strip()
    original_comment = ""
    if rest:
        if rest.startswith("# tool-calib"):
            # Extract the original comment from a previous tool-calib line (after the ';')
            # Format: # tool-calib TIMESTAMP NOTE; ORIGINAL_COMMENT
            if ";" in rest:
                original_comment = rest.split(";", 1)[1].strip()
        else:
            # It's a non-tool-calib comment, extract everything after '#'
            original_comment = rest.lstrip("#").strip()

    if original_comment:
        new_comment = f"# tool-calib {stamp} {note}; {original_comment}"
    else:
        new_comment = f"# tool-calib {stamp} {note}"
    lines[index] = (f"{match.group('indent')}xyz_m: [{', '.join(_format(v) for v in values)}]"
                    f"  {new_comment}{ending}")
    new_text = "".join(lines)
    after_data = yaml.safe_load(new_text)
    before = list(before_data["robots"][arm]["tools"][tool]["pose"]["xyz_m"])
    before_data["robots"][arm]["tools"][tool]["pose"]["xyz_m"] = rounded
    if after_data != before_data:
        raise CoordinatesFileError("rewrite changed more than the target xyz_m; nothing written")
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = _backup_path(backup_dir, path.name, now)
    shutil.copy2(path, backup)
    write_preserving(path, new_text)
    return {"before": [float(v) for v in before], "after": rounded, "sha": sha256_text(new_text),
            "backup": str(backup)}


def name_loads_as_string(name: str) -> bool:
    """True when YAML reads the bare word back as the same string (not a bool or null)."""
    try:
        return yaml.safe_load(name) == name
    except yaml.YAMLError:
        return False


def _number(value: Any) -> str:
    """Format a float for YAML so it always reads back as a float, not a string.

    ``repr`` can produce scientific notation without a decimal point (e.g. ``1e-05``),
    which PyYAML 5 reads as a string.  Inserting ``.0`` before the exponent marker
    (``1e-05`` → ``1.0e-05``) ensures the value round-trips as a float.
    ``inf`` and ``nan`` cannot appear here because ``add_tool`` validates that all
    source-copied values are finite before calling us.
    """
    s = repr(float(value))
    # If the repr is in scientific notation but has no decimal point, add ".0".
    if "e" in s and "." not in s:
        s = s.replace("e", ".0e", 1)
    return s


def _commit(path: Path, text: str, new_text: str, backup_dir: Path, now: datetime) -> tuple[str, str]:
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = _backup_path(backup_dir, path.name, now)
    shutil.copy2(path, backup)
    write_preserving(path, new_text)
    return sha256_text(new_text), str(backup)


def _tools_block_end(lines: list[str], tools_index: int) -> tuple[int, int]:
    """(index of the last line inside the arm's tools block, indent of its tool keys)."""
    tools_indent = len(lines[tools_index]) - len(lines[tools_index].lstrip(" "))
    child_indent = None
    last = tools_index
    for index in range(tools_index + 1, len(lines)):
        stripped = lines[index].strip()
        if not stripped:
            continue
        indent = len(lines[index]) - len(lines[index].lstrip(" "))
        if indent <= tools_indent:
            break
        if child_indent is None and not stripped.startswith("#"):
            child_indent = indent
        last = index
    if child_indent is None:
        raise CoordinatesFileError("the tools block has no tool to copy the layout from")
    return last, child_indent


def add_tool(
    path: Path, arm: str, name: str, xyz_m: Sequence[float], source_tool: str, expected_sha: str,
    backup_dir: Path, note: str, now: datetime,
) -> dict[str, Any]:
    values = [float(value) for value in xyz_m]
    if len(values) != 3 or not all(math.isfinite(value) for value in values):
        raise CoordinatesFileError("xyz_m must be three finite numbers")
    if not isinstance(name, str) or not TOOL_NAME.fullmatch(name) or not name_loads_as_string(name):
        raise CoordinatesFileError("tool name must start with a letter, use 1-9 letters, digits or _, "
                                   "and not be a YAML boolean or null word")
    text, before_data = _load(path)
    if sha256_text(text) != expected_sha:
        raise CoordinatesConflict(f"{path.name} changed since it was read; reload the page")
    robot = before_data["robots"].get(arm)
    if not isinstance(robot, dict) or not isinstance(robot.get("tools"), dict):
        raise CoordinatesFileError(f"robots.{arm}.tools is missing")
    tools = robot["tools"]
    works = robot.get("work_frames") if isinstance(robot.get("work_frames"), dict) else {}
    taken = set(map(str, tools))
    taken |= {str(tool.get("controller_name")) for tool in tools.values() if isinstance(tool, dict)}
    taken |= {str(work.get("controller_name")) for work in works.values() if isinstance(work, dict)}
    if name in taken:
        raise CoordinatesFileError(f"name {name} is already used on arm {arm}")
    if source_tool not in tools:
        raise CoordinatesFileError(f"robots.{arm}.tools.{source_tool} is not configured")
    try:
        source = tools[source_tool]
        quaternion = [float(value) for value in source["pose"]["quaternion_wxyz"]]
        payload = float(source["payload_kg"])
        center = [float(value) for value in source["center_of_mass_m"]]
    except (KeyError, TypeError, ValueError) as error:
        raise CoordinatesFileError(f"robots.{arm}.tools.{source_tool} is malformed: {error}") from error

    lines = text.splitlines(keepends=True)
    tools_index = _find_line(lines, ["robots", arm, "tools"])
    last, indent = _tools_block_end(lines, tools_index)
    if not lines[last].endswith("\n"):
        lines[last] += "\n"
    rounded = [float(_format(value)) for value in values]
    pad, inner, deep = " " * indent, " " * (indent + 2), " " * (indent + 4)
    block = [
        f"{pad}{name}:\n",
        f"{inner}# tool-calib {now:%Y-%m-%d %H:%M} {note}\n",
        f"{inner}controller_name: {name}\n",
        f"{inner}ros_frame_id: {arm}/tool/{name}\n",
        f"{inner}pose:\n",
        f"{deep}xyz_m: [{', '.join(_format(value) for value in values)}]\n",
        f"{deep}quaternion_wxyz: [{', '.join(_number(value) for value in quaternion)}]\n",
        f"{inner}payload_kg: {_number(payload)}\n",
        f"{inner}center_of_mass_m: [{', '.join(_number(value) for value in center)}]\n",
    ]
    new_text = "".join(lines[: last + 1] + block + lines[last + 1:])

    expected = copy.deepcopy(before_data)
    expected["robots"][arm]["tools"][name] = {
        "controller_name": name, "ros_frame_id": f"{arm}/tool/{name}",
        "pose": {"xyz_m": rounded, "quaternion_wxyz": quaternion},
        "payload_kg": payload, "center_of_mass_m": center,
    }
    if yaml.safe_load(new_text) != expected:
        raise CoordinatesFileError("inserting the tool changed more than the new block; nothing written")
    sha, backup = _commit(path, text, new_text, backup_dir, now)
    return {"name": name, "source": source_tool, "after": rounded, "sha": sha, "backup": backup}


def write_default_tool(
    path: Path, arm: str, tool: str, expected_sha: str, backup_dir: Path, now: datetime,
) -> dict[str, Any]:
    text, before_data = _load(path)
    if sha256_text(text) != expected_sha:
        raise CoordinatesConflict(f"{path.name} changed since it was read; reload the page")
    robot = before_data["robots"].get(arm)
    if not isinstance(robot, dict) or not isinstance(robot.get("tools"), dict) or tool not in robot["tools"]:
        raise CoordinatesFileError(f"robots.{arm}.tools.{tool} is not configured")
    lines = text.splitlines(keepends=True)
    index = _find_line(lines, ["robots", arm, "default_tool"])
    ending = "\n" if lines[index].endswith("\n") else ""
    match = _DEFAULT.match(lines[index].rstrip("\r\n"))
    if match is None:
        raise CoordinatesFileError(f"robots.{arm}.default_tool must be a plain value")
    lines[index] = f"{match.group('indent')}default_tool: {tool}{match.group('rest')}{ending}"
    new_text = "".join(lines)
    expected = copy.deepcopy(before_data)
    before = str(expected["robots"][arm]["default_tool"])
    expected["robots"][arm]["default_tool"] = tool
    if yaml.safe_load(new_text) != expected:
        raise CoordinatesFileError("rewrite changed more than default_tool; nothing written")
    sha, backup = _commit(path, text, new_text, backup_dir, now)
    return {"before": before, "after": tool, "sha": sha, "backup": backup}
