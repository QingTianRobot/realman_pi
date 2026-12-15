"""Read tool frames from realman_coordinates.yaml and rewrite one tool's xyz_m line in place.

Only the single ``robots.<arm>.tools.<tool>.pose.xyz_m: [x, y, z]`` line changes; every
other byte (comments, other arms, quaternions, payload) is kept. The write is refused when
the file changed since the caller read it (sha256), and the old file is copied to a
timestamped backup first.
"""

from __future__ import annotations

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


@dataclass(frozen=True)
class ArmTools:
    default_tool: str
    tools: dict[str, ToolEntry]
    sha: str


def _load(path: Path) -> tuple[str, dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
    except (OSError, yaml.YAMLError) as error:
        raise CoordinatesFileError(f"{path.name}: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("robots"), dict):
        raise CoordinatesFileError(f"{path.name}: robots mapping is missing")
    return text, data


def read_arm_tools(path: Path, arm: str) -> ArmTools:
    text, data = _load(path)
    robot = data["robots"].get(arm)
    if not isinstance(robot, dict) or not isinstance(robot.get("tools"), dict):
        raise CoordinatesFileError(f"robots.{arm}.tools is missing")
    tools: dict[str, ToolEntry] = {}
    for name, tool in robot["tools"].items():
        try:
            pose = tool["pose"]
            tools[str(name)] = ToolEntry(
                str(name), str(tool["controller_name"]),
                tuple(float(value) for value in pose["xyz_m"]),
                tuple(float(value) for value in pose["quaternion_wxyz"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise CoordinatesFileError(f"robots.{arm}.tools.{name} is malformed: {error}") from error
    default_tool = str(robot.get("default_tool", ""))
    if default_tool not in tools:
        raise CoordinatesFileError(f"robots.{arm}.default_tool is not a configured tool")
    return ArmTools(default_tool, tools, sha256_text(text))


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
