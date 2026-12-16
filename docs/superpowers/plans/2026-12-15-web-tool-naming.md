# Named Tools and Step-by-Step Guidance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let /tool-calib.html save a calibration as a new named tool (loaded into the controller immediately), switch or set the default tool, re-test after saving, and guide the operator through every step.

**Architecture:** web_control keeps writing `config/ros/realman_coordinates.yaml` line by line (now also inserting a tool block and rewriting `default_tool`), then asks the driver to load the tool (`reload_tool`, extended to accept a tool newly added to the file) or select it (existing `select_tool`). The store adds a per-arm re-test session and per-sample pose-similarity data; the page derives the current guidance step from the server state plus a few page flags in a pure TypeScript module.

**Tech Stack:** Python 3.10 (numpy, PyYAML, aiohttp), ROS 2 Humble rclpy services, TypeScript + Vite 5.4.21, Playwright.

Spec: `docs/superpowers/specs/2026-12-15-web-tool-naming-design.md`. Worktree: `/Users/miakho/Organizations/realman_pi-tool-calib`, branch `feat/web-tool-tcp-calibration`. All paths below are relative to the worktree root.

## Global Constraints

- Tool name regex `^[A-Za-z][A-Za-z0-9_]{0,8}$`, and `yaml.safe_load(name)` must return the same string (rejects `yes`/`no`/`on`/`off`/`true`/`false`/`null` and their case variants). The name is the yaml key and the `controller_name`; `ros_frame_id` is `<arm>/tool/<name>`.
- A name is taken when it equals any tool key, tool `controller_name` or work-frame `controller_name` of that arm.
- A new tool copies `quaternion_wxyz`, `payload_kg` and `center_of_mass_m` from the source tool = the tool the sampling session belongs to.
- `xyz_m` is written with 4 decimals (`-0.0000` → `0.0000`). The new block's comment line is `# tool-calib <YYYY-MM-DD HH:MM> rms <x.xx> mm n=<N> (from <source>)`.
- Every yaml write: sha256 guard (`CoordinatesConflict` → HTTP 409), backup to `config/ros/.backups/realman_coordinates.yaml.<YYYYMMDD_HHMMSS>` first, re-parse check, atomic write via `write_preserving`. Lock order: arm lock, then the store's `_file_lock` held only around the file write.
- Gates: overwrite uses `min_samples`, `rms_mm`, `condition`, `delta_m`; save-as-new uses `min_samples`, `rms_mm`, `condition`, `offset_m` (`|xyz| ≤ max_new_tool_offset_m`).
- New config defaults in `tool_calibration:`: `max_new_tool_offset_m: 0.5`, `min_pose_angle_deg: 20`, `verify_max_spread_mm: 0.5`.
- A newly added tool is loaded into the controller but not selected. When adding a tool the driver refuses only if a loaded tool was removed or its `controller_name`/`ros_frame_id` changed; it does NOT compare `default_tool`.
- Write routes check only the Origin (same as the existing tool-calib routes). Error mapping: `ToolCalibrationError` 400, `CoordinatesConflict` 409, `ToolCalibrationUnavailable`/`CoordinatesFileError` 503, `OSError` 500, store unset 404.
- Page text is Chinese; every server-provided string goes through `escapeHtml` before `innerHTML`.
- Static assets are rebuilt only with the pinned Vite: `cd website && npm run build:web-control` (never `npx vite@latest`).
- Python tests run on the Mac with `~/.cache/realman-test-venv/bin/python -m pytest` and `PYTHONPATH` set to the package directory (commands given per task).
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## File Structure

| File | Change | Responsibility |
|---|---|---|
| `src/driver/realman_web_control/realman_web_control/tool_tcp_solver.py` | modify | `offset_m` gate, `applicable_new`, gate lists, `closest_poses()` |
| `src/driver/realman_web_control/realman_web_control/tool_tcp_config.py` | modify | `TOOL_NAME`, `name_loads_as_string()`, `ArmTools.work_controller_names`, `add_tool()`, `write_default_tool()` |
| `src/driver/realman_robot_driver/realman_robot_driver/coordinate_manager.py` | modify | `reload_tool` accepts a tool newly added to the file |
| `src/driver/realman_msgs/srv/ReloadToolFrame.srv` | modify | comment only |
| `src/driver/realman_web_control/realman_web_control/tool_tcp_calibration.py` | modify | config keys, `save_as`, `activate`, `set_default`, re-test session, pose similarity, active tool, tool entries |
| `src/driver/realman_web_control/realman_web_control/tool_calibration_ros.py` | modify | `select_tool()` |
| `src/driver/realman_web_control/realman_web_control/web_server.py` | modify | 5 new routes |
| `src/driver/realman_web_control/realman_web_control/web_control_node.py` | modify | `SelectFrame` clients, active-tool reader |
| `config/ros/realman_web_control.yaml` | modify | 3 new keys |
| `src/driver/realman_web_control/web/src/tool_calib_guide.ts` | create | pure guidance logic and text |
| `src/driver/realman_web_control/web/src/tool_calib.ts` | rewrite | page |
| `src/driver/realman_web_control/web/src/tool_calib.css` | modify | stepper, guide, tool list styles |
| `website/tests/web-control/tool-calib.spec.ts` | rewrite | Playwright |
| `src/driver/realman_web_control/realman_web_control/static/**` | regenerate | built assets |
| `website/docs/development/tool-tcp-calibration.md`, `website/docs/development/realman-driver-scaffold.md` | modify | docs |

---

### Task 1: Solver — new-tool gate and pose similarity

**Files:**
- Modify: `src/driver/realman_web_control/realman_web_control/tool_tcp_solver.py`
- Test: `src/driver/realman_web_control/test/test_tool_tcp_solver.py`

**Interfaces:**
- Produces: `Thresholds(min_samples=4, max_rms_mm=1.0, max_condition=20.0, max_delta_m=0.05, max_new_tool_offset_m=0.5)`; `OVERWRITE_GATES = ("min_samples", "rms_mm", "condition", "delta_m")`; `NEW_TOOL_GATES = ("min_samples", "rms_mm", "condition", "offset_m")`; `solve_tcp(...)` result gains `"applicable_new": bool`, `checks["offset_m"]`, `"offset_m": float`; `closest_poses(quaternions: Sequence[Sequence[float]]) -> list[tuple[float, int] | None]` (per pose: smallest rotation angle in degrees to any other pose and that pose's position in the input list; `None` when there is no other pose).

- [ ] **Step 1: Write the failing tests**

Append to `src/driver/realman_web_control/test/test_tool_tcp_solver.py` (and change its import line to `from realman_web_control.tool_tcp_solver import NEW_TOOL_GATES, OVERWRITE_GATES, Thresholds, closest_poses, rotation_matrix, solve_tcp`):

```python
def test_new_tool_gate_ignores_delta_and_limits_offset():
    result = solve_tcp(_poses(SPREAD), [0.0, 0.0, 0.0], Thresholds())
    assert not result["checks"]["delta_m"]["ok"]          # 0.23 m from the current value
    assert not result["applicable"]
    assert result["checks"]["offset_m"]["ok"] and result["applicable_new"]
    assert result["offset_m"] == pytest.approx(float(np.linalg.norm(TOOL)), abs=1e-9)

    tight = solve_tcp(_poses(SPREAD), [0.0, 0.0, 0.0], Thresholds(max_new_tool_offset_m=0.1))
    assert not tight["checks"]["offset_m"]["ok"] and not tight["applicable_new"]


def test_gate_lists_match_checks():
    result = solve_tcp(_poses(SPREAD), [0.0, 0.0, 0.25], Thresholds())
    assert set(OVERWRITE_GATES) | set(NEW_TOOL_GATES) == set(result["checks"])
    assert result["applicable"] == all(result["checks"][gate]["ok"] for gate in OVERWRITE_GATES)


def test_too_few_samples_are_not_applicable_as_new_tool():
    result = solve_tcp(_poses(SPREAD[:2]), [0.0, 0.0, 0.25], Thresholds())
    assert result["applicable_new"] is False and result["applicable"] is False


def test_closest_poses_reports_smallest_angle_and_partner():
    quaternions = [_quaternion((1, 0, 0), 0.001), _quaternion((1, 0, 0), 5), _quaternion((0, 1, 0), 60)]
    closest = closest_poses(quaternions)
    assert closest[0][1] == 1 and closest[0][0] == pytest.approx(5.0, abs=0.01)
    assert closest[1][1] == 0
    assert closest[2][1] in (0, 1) and closest[2][0] > 55
    assert closest_poses([quaternions[0]]) == [None]
    assert closest_poses([]) == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src/driver/realman_web_control ~/.cache/realman-test-venv/bin/python -m pytest -q src/driver/realman_web_control/test/test_tool_tcp_solver.py`
Expected: ImportError on `NEW_TOOL_GATES` (collection error).

- [ ] **Step 3: Implement**

In `tool_tcp_solver.py`:

Replace the `Thresholds` dataclass with:

```python
@dataclass(frozen=True)
class Thresholds:
    min_samples: int = 4
    max_rms_mm: float = 1.0
    max_condition: float = 20.0
    max_delta_m: float = 0.05
    max_new_tool_offset_m: float = 0.5


# Gates that decide "overwrite this tool" and "save as a new tool". The new-tool list swaps
# the change-from-current check for a distance-from-flange check: a new tool can be much
# longer than the tool it was sampled with.
OVERWRITE_GATES = ("min_samples", "rms_mm", "condition", "delta_m")
NEW_TOOL_GATES = ("min_samples", "rms_mm", "condition", "offset_m")
```

Add after `_relative_angle_deg`:

```python
def closest_poses(quaternions: Sequence[Sequence[float]]) -> list[tuple[float, int] | None]:
    """For each pose: (smallest rotation angle in degrees to another pose, that pose's position)."""
    rotations = [rotation_matrix(quaternion) for quaternion in quaternions]
    result: list[tuple[float, int] | None] = []
    for index, rotation in enumerate(rotations):
        best: tuple[float, int] | None = None
        for other_index, other in enumerate(rotations):
            if other_index == index:
                continue
            angle = _relative_angle_deg(rotation, other)
            if best is None or angle < best[0]:
                best = (angle, other_index)
        result.append(best)
    return result
```

In `solve_tcp`, change the early return to:

```python
    if count < 3:
        return {"solved": False, "applicable": False, "applicable_new": False, "checks": checks, "residuals_mm": []}
```

After the `checks["delta_m"] = ...` statement add:

```python
    offset = float(np.linalg.norm(tool))
    checks["offset_m"] = {"ok": offset <= thresholds.max_new_tool_offset_m, "value": offset,
                          "limit": thresholds.max_new_tool_offset_m}
```

and replace the returned dict's first lines so it reads:

```python
    return {
        "solved": True,
        "applicable": all(checks[gate]["ok"] for gate in OVERWRITE_GATES),
        "applicable_new": all(checks[gate]["ok"] for gate in NEW_TOOL_GATES),
        "checks": checks,
        "xyz_m": tool.tolist(),
        "tip_base_m": tip.tolist(),
        "delta_m": delta.tolist(),
        "offset_m": offset,
        "residuals_mm": residuals,
        "rms_mm": rms,
        "max_mm": max(residuals),
        "condition": condition_value,
        "max_rotation_spread_deg": spread,
    }
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src/driver/realman_web_control ~/.cache/realman-test-venv/bin/python -m pytest -q src/driver/realman_web_control/test/test_tool_tcp_solver.py src/driver/realman_web_control/test/test_tool_tcp_calibration.py`
Expected: all pass (the store tests still pass: their `applicable` meaning is unchanged).

- [ ] **Step 5: Commit**

```bash
git add src/driver/realman_web_control/realman_web_control/tool_tcp_solver.py src/driver/realman_web_control/test/test_tool_tcp_solver.py
git commit -m "feat(web-control): new-tool offset gate and closest-pose data in the TCP solver

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: yaml — insert a named tool block and rewrite default_tool

**Files:**
- Modify: `src/driver/realman_web_control/realman_web_control/tool_tcp_config.py`
- Test: `src/driver/realman_web_control/test/test_tool_tcp_config.py`

**Interfaces:**
- Produces:
  - `TOOL_NAME: re.Pattern` = `^[A-Za-z][A-Za-z0-9_]{0,8}$`
  - `name_loads_as_string(name: str) -> bool`
  - `ArmTools.work_controller_names: tuple[str, ...]` (new last field, default `()`)
  - `add_tool(path: Path, arm: str, name: str, xyz_m: Sequence[float], source_tool: str, expected_sha: str, backup_dir: Path, note: str, now: datetime) -> dict` returning `{"name", "source", "after": [x, y, z] (rounded), "sha", "backup"}`; raises `CoordinatesConflict` (stale sha) or `CoordinatesFileError` (bad name, name taken, unknown source, bad values, re-parse mismatch).
  - `write_default_tool(path: Path, arm: str, tool: str, expected_sha: str, backup_dir: Path, now: datetime) -> dict` returning `{"before": str, "after": str, "sha", "backup"}`; same exceptions.

- [ ] **Step 1: Write the failing tests**

Append to `src/driver/realman_web_control/test/test_tool_tcp_config.py`; change its import to:

```python
from realman_web_control.tool_tcp_config import (
    CoordinatesConflict, CoordinatesFileError, TOOL_NAME, add_tool, name_loads_as_string, read_arm_tools,
    write_default_tool, write_tool_xyz,
)
```

```python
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


def test_name_rules():
    assert TOOL_NAME.fullmatch("pen") and TOOL_NAME.fullmatch("P_1234567")
    assert not TOOL_NAME.fullmatch("1pen") and not TOOL_NAME.fullmatch("toolong123")
    assert name_loads_as_string("pen") and not name_loads_as_string("on") and not name_loads_as_string("NULL")


def test_read_arm_tools_lists_work_controller_names(coordinates):
    assert "cell" in read_arm_tools(coordinates, "r").work_controller_names
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src/driver/realman_web_control ~/.cache/realman-test-venv/bin/python -m pytest -q src/driver/realman_web_control/test/test_tool_tcp_config.py`
Expected: ImportError on `TOOL_NAME`.

- [ ] **Step 3: Implement**

In `tool_tcp_config.py`:

Update the module docstring's first paragraph to:

```python
"""Read tool frames from realman_coordinates.yaml and rewrite it line by line.

Three edits are supported, each changing only its own lines: one tool's
``xyz_m: [x, y, z]`` line, a new tool block appended after an arm's last tool, and an
arm's ``default_tool:`` value. Comments, other arms, quaternions and payloads are kept.
Every write is refused when the file changed since the caller read it (sha256), is
re-parsed to prove nothing else changed, and copies the old file to a timestamped backup.
"""
```

Add `import copy` to the imports. Add after `_XYZ`:

```python
_DEFAULT = re.compile(r"^(?P<indent>\s*)default_tool:\s*(?P<value>[^\s#]+)(?P<rest>.*)$")
TOOL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,8}$")
```

Replace `ArmTools` with:

```python
@dataclass(frozen=True)
class ArmTools:
    default_tool: str
    tools: dict[str, ToolEntry]
    sha: str
    work_controller_names: tuple[str, ...] = ()
```

In `read_arm_tools`, replace the final `return` with:

```python
    works = robot.get("work_frames") if isinstance(robot.get("work_frames"), dict) else {}
    work_names = tuple(str(work.get("controller_name")) for work in works.values()
                       if isinstance(work, dict) and work.get("controller_name") is not None)
    return ArmTools(default_tool, tools, sha256_text(text), work_names)
```

Add these functions at the end of the file:

```python
def name_loads_as_string(name: str) -> bool:
    """True when YAML reads the bare word back as the same string (not a bool or null)."""
    try:
        return yaml.safe_load(name) == name
    except yaml.YAMLError:
        return False


def _number(value: Any) -> str:
    return repr(float(value))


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
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src/driver/realman_web_control ~/.cache/realman-test-venv/bin/python -m pytest -q src/driver/realman_web_control/test/test_tool_tcp_config.py src/driver/realman_web_control/test/test_tool_tcp_calibration.py`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/driver/realman_web_control/realman_web_control/tool_tcp_config.py src/driver/realman_web_control/test/test_tool_tcp_config.py
git commit -m "feat(web-control): insert a named tool block and rewrite default_tool in realman_coordinates.yaml

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Driver — reload_tool loads a tool newly added to the file

**Files:**
- Modify: `src/driver/realman_robot_driver/realman_robot_driver/coordinate_manager.py` (`reload_tool`, plus a module-level helper)
- Modify: `src/driver/realman_msgs/srv/ReloadToolFrame.srv` (comment only)
- Test: `src/driver/realman_robot_driver/test/test_coordinate_manager.py`

**Interfaces:**
- Consumes: existing `CoordinateManager.from_yaml`, `_replace_tool`, `_refusal`, `select_tool`.
- Produces: `CoordinateManager.reload_tool(adapter, arm, name, config_path, ...)` now also succeeds for a `name` that is configured in the file but not yet loaded; the tool is written with `set_tool_frame`, added to `profiles[arm].tools`, and the previously selected tool is re-selected. `realman_driver_node.py` needs no change (`_reload_tool_frame` already reads `applied_xyz_m` from the live profile and rebuilds IK only for the default tool; `_frame_for_controller` reads the live profile).

- [ ] **Step 1: Write the failing tests**

Append to `src/driver/realman_robot_driver/test/test_coordinate_manager.py`:

```python
def _write_with_pen(path: Path, change=None) -> None:
    data = profile_data()
    data["robots"]["l"]["tools"]["pen"] = {
        "controller_name": "pen",
        "ros_frame_id": "l/tool/pen",
        "pose": {"xyz_m": [0.0, 0.0, 0.3], "quaternion_wxyz": [1.0, 0.0, 0.0, 0.0]},
        "payload_kg": 0.5,
        "center_of_mass_m": [0.0, 0.0, 0.02],
    }
    if change is not None:
        change(data)
    path.write_text(yaml.safe_dump(data), encoding="ascii")


def test_reload_adds_a_new_tool_without_changing_selection(tmp_path: Path):
    path, owner, manager, adapter = _reload_setup(tmp_path)
    _write_with_pen(path)
    adapter.calls.clear()

    result = manager.reload_tool(adapter, "l", "pen", path)

    assert result.status == 0 and result.matched
    assert manager.profiles["l"].tools["pen"].xyz_m == (0.0, 0.0, 0.3)
    assert adapter.tool_frames["pen"].xyz_m == (0.0, 0.0, 0.3)
    assert [call[0] for call in adapter.calls][:2] == ["set_tool_frame", "change_tool_frame"]
    assert ("change_tool_frame", "tcpgrip") in adapter.calls
    assert adapter.tool[1].controller_name == "tcpgrip"
    assert owner.owned == set() and manager.motion_allowed("l")

    selected = manager.select_tool(adapter, "l", "pen")
    assert selected.matched and adapter.tool[1].controller_name == "pen"


def test_reload_new_tool_ignores_a_changed_default_tool(tmp_path: Path):
    path, _owner, manager, adapter = _reload_setup(tmp_path)
    _write_with_pen(path, lambda data: data["robots"]["l"].update(default_tool="pen"))

    result = manager.reload_tool(adapter, "l", "pen", path)

    assert result.status == 0 and "pen" in manager.profiles["l"].tools
    assert manager.profiles["l"].tool_default == "tcpgrip"


@pytest.mark.parametrize(
    "change, expected",
    [
        (lambda data: data["robots"]["l"]["tools"]["camera"].update(ros_frame_id="l/tool/cam2"), "identity changed"),
        (lambda data: data["robots"]["l"]["tools"].pop("camera"), "removed"),
    ],
)
def test_reload_new_tool_refused_when_a_loaded_tool_changed(tmp_path: Path, change, expected):
    path, _owner, manager, adapter = _reload_setup(tmp_path)
    _write_with_pen(path, change)
    adapter.calls.clear()

    result = manager.reload_tool(adapter, "l", "pen", path)

    assert result.status == -1 and expected in result.message and "restart the driver" in result.message
    assert adapter.calls == []
    assert "pen" not in manager.profiles["l"].tools
    assert manager.motion_allowed("l")


def test_reload_new_tool_controller_write_failure_keeps_profile(tmp_path: Path):
    path, _owner, manager, adapter = _reload_setup(tmp_path)
    _write_with_pen(path)
    adapter.raise_from = "set_tool_frame"

    result = manager.reload_tool(adapter, "l", "pen", path)

    assert result.status != 0 and not result.matched
    assert "pen" not in manager.profiles["l"].tools
    assert not manager.motion_allowed("l")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src/driver/realman_robot_driver ~/.cache/realman-test-venv/bin/python -m pytest -q src/driver/realman_robot_driver/test/test_coordinate_manager.py -k "new_tool or adds_a_new"`
Expected: FAIL — results carry "unknown configured tool frame: pen".

- [ ] **Step 3: Implement**

In `coordinate_manager.py`, replace the start of `reload_tool` — from its docstring through the `controller_name changed` refusal (everything before `def operation()`) — with:

```python
        """Re-read one configured tool from YAML and push it to the controller.

        ``name`` may be a tool that is already loaded, or one newly added to the file (the
        web calibration page's "save as a new tool"): a new tool is written to the controller
        and added to the in-memory profile without being selected. Adding is refused when a
        loaded tool was removed from the file or its controller_name/ros_frame_id changed;
        ``default_tool`` is not compared, because the page can set a new default in the file
        that only takes effect at the next driver start.

        Refusals (unknown tool, unreadable profile, renamed controller frame, busy arm) touch
        neither the controller nor the motion permission. A failed controller write blocks
        motion, the same as a failed startup apply.

        If ``change_tool_frame`` fails after a successful ``set_tool_frame``, the in-memory
        profile has already been updated with the new values (the controller holds them),
        but motion is blocked until the next verification.
        """
        profile = self._profile(arm)
        try:
            fresh_profile = CoordinateManager.from_yaml(config_path).profiles[arm]
        except (OSError, ValueError, yaml.YAMLError) as error:
            return self._refusal(arm, f"coordinate profile reload failed: {error}")
        fresh_tool = fresh_profile.tools.get(name)
        if name not in profile.tools:
            if fresh_tool is None:
                return self._refusal(arm, f"unknown configured tool frame: {name}")
            conflict = _added_tool_conflict(profile, fresh_profile)
            if conflict:
                return self._refusal(arm, conflict)
        elif fresh_tool is None:
            return self._refusal(arm, f"tool frame {name} is no longer configured; restart the driver")
        elif fresh_tool.controller_name != profile.tools[name].controller_name:
            return self._refusal(
                arm, f"tool frame {name} controller_name changed; restart the driver to apply it"
            )
```

Leave `operation()` and the ownership code below it unchanged (`_replace_tool` already inserts a new key).

Add this module-level helper right after the `CoordinateManager` class (before `def _profile_from_data`):

```python
def _added_tool_conflict(
    current: ArmCoordinateDefaults, fresh: ArmCoordinateDefaults
) -> str | None:
    """Why a tool may not be added at runtime, or None: every loaded tool must keep its identity."""
    for existing_name, tool in current.tools.items():
        fresh_tool = fresh.tools.get(existing_name)
        if fresh_tool is None:
            return f"tool frame {existing_name} was removed from the file; restart the driver"
        if (fresh_tool.controller_name, fresh_tool.ros_frame_id) != (tool.controller_name, tool.ros_frame_id):
            return f"tool frame {existing_name} identity changed; restart the driver"
    return None
```

Replace the two comment lines at the top of `src/driver/realman_msgs/srv/ReloadToolFrame.srv` with:

```
# Re-read config/ros/realman_coordinates.yaml and push one configured tool to the
# controller: an already-loaded tool, or one newly added to the file (loaded but not
# selected). The currently selected tool is re-selected, then read back. Refused while busy.
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src/driver/realman_robot_driver ~/.cache/realman-test-venv/bin/python -m pytest -q src/driver/realman_robot_driver/test`
Expected: all pass except the pre-existing Mac-only `test_sdk_reconnect.py::test_lost_connection_recovers_after_invalid_handles_without_restart` if it fails the same way on the base commit (check with `git stash` if unsure). Also run `~/.cache/realman-test-venv/bin/python -m pytest -q src/driver/realman_msgs/test` → 5 passed.

- [ ] **Step 5: Commit**

```bash
git add src/driver/realman_robot_driver/realman_robot_driver/coordinate_manager.py src/driver/realman_robot_driver/test/test_coordinate_manager.py src/driver/realman_msgs/srv/ReloadToolFrame.srv
git commit -m "feat(driver): reload_tool loads a tool newly added to realman_coordinates.yaml

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Store — save as, activate, set default, re-test, pose similarity

**Files:**
- Modify: `src/driver/realman_web_control/realman_web_control/tool_tcp_calibration.py`
- Modify: `config/ros/realman_web_control.yaml` (`tool_calibration:` section)
- Test: `src/driver/realman_web_control/test/test_tool_tcp_calibration.py`

**Interfaces:**
- Consumes: Task 1 (`Thresholds.max_new_tool_offset_m`, `OVERWRITE_GATES`, `NEW_TOOL_GATES`, `closest_poses`, `rotation_matrix`), Task 2 (`TOOL_NAME`, `name_loads_as_string`, `add_tool`, `write_default_tool`, `ArmTools.work_controller_names`).
- Produces (used by Task 5 routes and Task 6 page):
  - `ToolCalibrationConfig(..., min_pose_angle_deg: float = 20.0, verify_max_spread_mm: float = 0.5)`
  - `ToolCalibrationStore(config, flange_reader, tool_reloader, clock=datetime.now, *, tool_selector: Callable[[str, str], dict] | None = None, active_tool_reader: Callable[[str], str | None] | None = None)`
  - `save_as(arm, name, expected_sha) -> {"state", "write", "reload", "restart_needed"}`
  - `activate(arm, tool) -> {"state", "select"}`
  - `set_default(arm, tool, expected_sha) -> {"state", "write", "select", "restart_needed"}`
  - `verify_sample(arm) -> state`, `verify_clear(arm) -> state`
  - state gains: `"active_tool": str | None`, `"tool_entries": [{"name", "controller_name", "xyz_m", "is_default", "is_active"}]`, `"guidance": {"min_pose_angle_deg", "verify_max_spread_mm"}`, `"verify": None | {"tool", "xyz_m", "count", "min_samples", "samples": [{"index", "time", "tip_m"}], "spread_max_mm", "spread_rms_mm", "passed"}`; each sample gains `"min_angle_deg"` and `"closest_index"`; `thresholds` gains `max_new_tool_offset_m`; `solution` gains `applicable_new`.
  - `select` result shape (from Task 5's ROS helper): `{"success", "api2_status", "active_name", "message"}`.

- [ ] **Step 1: Write the failing tests**

In `src/driver/realman_web_control/test/test_tool_tcp_calibration.py`, replace the `FakeDriver` class with one that has a configurable tool and a selector:

```python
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
```

Replace the `setup` fixture so the store has a selector and active-tool reader, and add a variant without them:

```python
def _store(tmp_path, driver, **kwargs):
    coordinates = tmp_path / "ros/realman_coordinates.yaml"
    if not coordinates.exists():
        coordinates.parent.mkdir(exist_ok=True)
        coordinates.write_text((ROOT / "config/ros/realman_coordinates.yaml").read_text(encoding="utf-8"),
                               encoding="utf-8")
    config = ToolCalibrationConfig(coordinates, tmp_path / "ros/.backups", Thresholds(), 2.0, 10.0)
    store = ToolCalibrationStore(config, driver.read_flange, driver.reload_tool,
                                 clock=lambda: datetime(2026, 12, 15, 9, 0, 0), **kwargs)
    return store, coordinates


@pytest.fixture
def setup(tmp_path):
    driver = FakeDriver()
    store, coordinates = _store(tmp_path, driver, tool_selector=driver.select_tool,
                                active_tool_reader=driver.active_tool)
    return store, driver, coordinates
```

Append the new tests:

```python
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
    assert pen == {"name": "pen", "controller_name": "pen", "xyz_m": [0.002, -0.001, 0.231],
                   "is_default": False, "is_active": False}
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
```

Update `test_loads_root_config` to:

```python
def test_loads_root_config():
    config = load_tool_calibration_config(
        ROOT / "config/ros/realman_web_control.yaml", ROOT / "config/ros/realman_coordinates.yaml")
    assert config is not None
    assert config.thresholds == Thresholds(4, 1.0, 20.0, 0.05, 0.5)
    assert config.backup_dir == ROOT / "config/ros/.backups"
    assert config.min_pose_angle_deg == 20.0 and config.verify_max_spread_mm == 0.5
```

The existing threading tests that build their own store keep working because the new constructor arguments are keyword-only with defaults.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src/driver/realman_web_control ~/.cache/realman-test-venv/bin/python -m pytest -q src/driver/realman_web_control/test/test_tool_tcp_calibration.py`
Expected: TypeError on `tool_selector` (fixture) and failures in the new tests.

- [ ] **Step 3: Implement**

Add to `config/ros/realman_web_control.yaml` inside `tool_calibration:` after `max_delta_m`:

```yaml
  max_new_tool_offset_m: 0.5        # Save as a new tool: largest allowed |xyz| from the flange.
  min_pose_angle_deg: 20            # The page warns when a sample is within this angle of another one.
  verify_max_spread_mm: 0.5         # The re-test after saving passes when the tips agree within this.
```

Replace the whole of `src/driver/realman_web_control/realman_web_control/tool_tcp_calibration.py` with:

```python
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
            return {"state": self._state(arm), "select": select}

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
            return {"state": self._state(arm), "write": write, "select": select, "restart_needed": RESTART_NEEDED}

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
        minimum = self.config.thresholds.min_samples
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
             "is_active": active is not None and entry.controller_name == active}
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
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src/driver/realman_web_control ~/.cache/realman-test-venv/bin/python -m pytest -q src/driver/realman_web_control/test/test_tool_tcp_calibration.py src/driver/realman_web_control/test/test_tool_tcp_config.py src/driver/realman_web_control/test/test_tool_tcp_solver.py`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/driver/realman_web_control/realman_web_control/tool_tcp_calibration.py src/driver/realman_web_control/test/test_tool_tcp_calibration.py config/ros/realman_web_control.yaml
git commit -m "feat(web-control): save as a named tool, switch/set default, re-test and pose similarity in the calibration store

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: ROS select client, HTTP routes, node wiring

**Files:**
- Modify: `src/driver/realman_web_control/realman_web_control/tool_calibration_ros.py`
- Modify: `src/driver/realman_web_control/realman_web_control/web_server.py`
- Modify: `src/driver/realman_web_control/realman_web_control/web_control_node.py`
- Test: `src/driver/realman_web_control/test/test_tool_calibration_ros.py`, `src/driver/realman_web_control/test/test_tool_calib_api.py`

**Interfaces:**
- Consumes: Task 4 store methods `save_as(arm, name, expected_sha)`, `activate(arm, tool)`, `set_default(arm, tool, expected_sha)`, `verify_sample(arm)`, `verify_clear(arm)`; constructor kwargs `tool_selector`, `active_tool_reader`.
- Produces: `ToolCalibrationRos(..., *, select_clients=None, select_request=None)` and `ToolCalibrationRos.select_tool(arm, tool) -> {"success", "api2_status", "active_name", "message"}`; HTTP `POST /api/tool-calib/save-as {arm, name, expected_sha}`, `/activate {arm, tool}`, `/set-default {arm, tool, expected_sha}`, `/verify-sample {arm}`, `/verify-clear {arm}`.

- [ ] **Step 1: Write the failing tests**

Append to `src/driver/realman_web_control/test/test_tool_calibration_ros.py`:

```python
def test_select_sends_tool_name_with_the_reload_timeout():
    select = Client(SimpleNamespace(success=True, api2_status=0, active_name="pen", message="matched"))
    ros = ToolCalibrationRos({"l": Client(None)}, SimpleNamespace, {"l": Client(None)}, SimpleNamespace, 0.1, 0.1,
                             select_clients={"l": select}, select_request=SimpleNamespace)
    result = ros.select_tool("l", "pen")
    assert select.requests[0].name == "pen"
    assert result == {"success": True, "api2_status": 0, "active_name": "pen", "message": "matched"}


def test_select_without_clients_fails_closed():
    result = _ros(Client(None), Client(None)).select_tool("l", "pen")
    assert result["success"] is False and "select_tool" in result["message"]
```

In `src/driver/realman_web_control/test/test_tool_calib_api.py`, add these methods to `FakeStore`:

```python
    def save_as(self, arm, name, expected_sha):
        result = self._record("save_as", arm, name, expected_sha)
        return {**result, "write": {"name": name, "after": [0, 0, 0.2]}, "reload": {"success": True}}

    def activate(self, arm, tool):
        return self._record("activate", arm, tool)

    def set_default(self, arm, tool, expected_sha):
        result = self._record("set_default", arm, tool, expected_sha)
        return {**result, "write": {"before": "tcpgrip", "after": tool}, "select": {"success": True}}

    def verify_sample(self, arm):
        return self._record("verify_sample", arm)

    def verify_clear(self, arm):
        return self._record("verify_clear", arm)
```

and append:

```python
def test_named_tool_and_verify_routes_reach_the_store(tmp_path):
    store = FakeStore()
    server = _server(tmp_path, store)
    saved = body(asyncio.run(server._tool_calib_save_as(FakeRequest({"arm": "r", "name": "pen", "expected_sha": "s"}))))
    asyncio.run(server._tool_calib_activate(FakeRequest({"arm": "r", "tool": "pen"})))
    asyncio.run(server._tool_calib_set_default(FakeRequest({"arm": "r", "tool": "pen", "expected_sha": "s"})))
    asyncio.run(server._tool_calib_verify_sample(FakeRequest({"arm": "r"})))
    asyncio.run(server._tool_calib_verify_clear(FakeRequest({"arm": "r"})))
    assert store.calls == [("save_as", "r", "pen", "s"), ("activate", "r", "pen"),
                           ("set_default", "r", "pen", "s"), ("verify_sample", "r"), ("verify_clear", "r")]
    assert saved["write"]["name"] == "pen"
    assert any("Tool calibration save-as r/pen" in line for line in server.logger.lines)
    assert any("Tool calibration set-default r/pen" in line for line in server.logger.lines)


@pytest.mark.parametrize("handler", ["_tool_calib_save_as", "_tool_calib_activate", "_tool_calib_set_default",
                                     "_tool_calib_verify_sample", "_tool_calib_verify_clear"])
def test_new_routes_check_origin_and_map_errors(tmp_path, handler):
    store = FakeStore()
    server = _server(tmp_path, store)
    with pytest.raises(web.HTTPForbidden):
        asyncio.run(getattr(server, handler)(FakeRequest({"arm": "r"}, "http://evil.example")))
    store.raise_error = CoordinatesConflict("changed")
    assert asyncio.run(getattr(server, handler)(FakeRequest({"arm": "r", "tool": "pen", "name": "pen"}))).status == 409
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=src/driver/realman_web_control ~/.cache/realman-test-venv/bin/python -m pytest -q src/driver/realman_web_control/test/test_tool_calibration_ros.py src/driver/realman_web_control/test/test_tool_calib_api.py`
Expected: TypeError (`select_clients`) and AttributeError (`_tool_calib_save_as`).

- [ ] **Step 3: Implement**

`tool_calibration_ros.py` — update the module docstring's first line to `"""Blocking calls to /<arm>/coordinates/{flange_pose,reload_tool,select_tool}.`, replace `__init__` with:

```python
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
```

and add at the end of the class:

```python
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
```

`web_server.py` — after `app.router.add_post("/api/tool-calib/reload", self._tool_calib_reload)` add:

```python
        app.router.add_post("/api/tool-calib/save-as", self._tool_calib_save_as)
        app.router.add_post("/api/tool-calib/activate", self._tool_calib_activate)
        app.router.add_post("/api/tool-calib/set-default", self._tool_calib_set_default)
        app.router.add_post("/api/tool-calib/verify-sample", self._tool_calib_verify_sample)
        app.router.add_post("/api/tool-calib/verify-clear", self._tool_calib_verify_clear)
```

and after the `_tool_calib_reload` handler add:

```python
    def _tool_calib_log(self, message: str) -> None:
        log = getattr(self.logger, "warning", None) or self.logger.error
        log(message)

    async def _tool_calib_save_as(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        response = await self._tool_calib_run(
            lambda: store.save_as(body.get("arm"), body.get("name"), body.get("expected_sha")))
        if response.status == 200:
            result = json.loads(response.text)
            self._tool_calib_log(
                f"Tool calibration save-as {body.get('arm')}/{body.get('name')} from {request.remote}: "
                f"{result.get('write', {}).get('after')}, reload={result.get('reload', {}).get('success')}")
        return response

    async def _tool_calib_activate(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.activate(body.get("arm"), body.get("tool")))

    async def _tool_calib_set_default(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        response = await self._tool_calib_run(
            lambda: store.set_default(body.get("arm"), body.get("tool"), body.get("expected_sha")))
        if response.status == 200:
            result = json.loads(response.text)
            self._tool_calib_log(
                f"Tool calibration set-default {body.get('arm')}/{body.get('tool')} from {request.remote}: "
                f"{result.get('write', {}).get('before')} -> {result.get('write', {}).get('after')}, "
                f"select={result.get('select', {}).get('success')}")
        return response

    async def _tool_calib_verify_sample(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.verify_sample(body.get("arm")))

    async def _tool_calib_verify_clear(self, request: Any) -> Any:
        store, body = await self._tool_calib_body(request)
        return await self._tool_calib_run(lambda: store.verify_clear(body.get("arm")))
```

`web_control_node.py` — add `SelectFrame,` to the `from realman_msgs.srv import (...)` list (alphabetically after `ReloadToolFrame,`). In the `ToolCalibrationRos(...)` call, after the `tool_calibration_config.reload_timeout_sec,` argument add:

```python
                select_clients={
                    arm: self.create_client(
                        SelectFrame, f"/{arm}/coordinates/select_tool", callback_group=self._callback_group,
                    )
                    for arm in ARMS
                },
                select_request=SelectFrame.Request,
```

and replace the `ToolCalibrationStore(...)` construction with:

```python
            tool_calibration_store = ToolCalibrationStore(
                tool_calibration_config, tool_calibration_ros.read_flange, tool_calibration_ros.reload_tool,
                tool_selector=tool_calibration_ros.select_tool,
                # The driver's latched /<arm>/coordinates/state, cached by _coordinate_state_message.
                active_tool_reader=lambda arm: (self._coordinate_state.get(arm) or {}).get("current_tool"),
            )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=src/driver/realman_web_control ~/.cache/realman-test-venv/bin/python -m pytest -q src/driver/realman_web_control/test`
Expected: all pass (same skip count as before). Then syntax-check the node under Python 3.10 semantics:
`~/.cache/realman-test-venv/bin/python -c "import ast,sys; ast.parse(open('src/driver/realman_web_control/realman_web_control/web_control_node.py').read(), feature_version=(3,10)); print('ok')"` → `ok`.

- [ ] **Step 5: Commit**

```bash
git add src/driver/realman_web_control/realman_web_control/tool_calibration_ros.py src/driver/realman_web_control/realman_web_control/web_server.py src/driver/realman_web_control/realman_web_control/web_control_node.py src/driver/realman_web_control/test/test_tool_calibration_ros.py src/driver/realman_web_control/test/test_tool_calib_api.py
git commit -m "feat(web-control): routes for named tools, default tool and re-test; select_tool client

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Page — step guide, save as new tool, tool list, re-test

**Files:**
- Create: `src/driver/realman_web_control/web/src/tool_calib_guide.ts`
- Rewrite: `src/driver/realman_web_control/web/src/tool_calib.ts`
- Modify: `src/driver/realman_web_control/web/src/tool_calib.css`
- Rewrite: `website/tests/web-control/tool-calib.spec.ts`
- Regenerate: `src/driver/realman_web_control/realman_web_control/static/**`

**Interfaces:**
- Consumes: the state shape and routes from Tasks 4–5 (see their Interfaces blocks).
- Produces: element ids used by the Playwright tests: `#stepper [data-step=N]`, `#guide-title`, `#guide-lines`, `#guide-next`, `#guide-back`, `#guide-skip`, `#guide-restart`, `#arm`, `#tool`, `#active-tool`, `#sample`, `#clear`, `#samples`, `#mode-overwrite`, `#mode-new`, `#new-name`, `#name-error`, `#checks [data-check=…]`, `#apply`, `#reload`, `#confirm-dialog`, `#confirm-apply`, `#message`, `#tool-list [data-activate=…]`, `#tool-list [data-default=…]`, `#verify-panel`, `#verify-sample`, `#verify-clear`, `#verify-summary`.

- [ ] **Step 1: Write the failing Playwright tests**

Replace `website/tests/web-control/tool-calib.spec.ts` with:

```ts
import { expect, test } from "@playwright/test";

function check(ok: boolean, value: number, limit: number) { return { ok, value, limit }; }

const TCPGRIP = { name: "tcpgrip", controller_name: "tcpgrip", xyz_m: [0, 0, 0.25], is_default: true, is_active: true };
const PEN = { name: "pen", controller_name: "pen", xyz_m: [0.002, -0.001, 0.231], is_default: false, is_active: false };

function state(applicable: boolean, samples = 6, extra: Record<string, unknown> = {}): any {
  const solved = samples >= 3;
  return {
    arm: "r", tools: ["tcpgrip"], default_tool: "tcpgrip", tool: "tcpgrip", active_tool: "tcpgrip",
    tool_entries: [TCPGRIP],
    current: { xyz_m: [0, 0, 0.25], quaternion_wxyz: [1, 0, 0, 0] }, sha: "sha-1",
    samples: Array.from({ length: samples }, (_, index) => ({
      index, time: `2026-12-15T09:00:0${index}`, joints_deg: [0, 10, 20, 30, 40, 50],
      position_m: [0.4, 0.1, 0.4], quaternion_wxyz: [1, 0, 0, 0], active_tool: "tcpgrip",
      excluded: false, residual_mm: solved ? (index === 2 ? 3.2 : 0.2) : null,
      min_angle_deg: samples > 1 ? 40 : null, closest_index: samples > 1 ? (index === 0 ? 1 : 0) : null,
    })),
    solution: solved ? {
      solved: true, applicable, applicable_new: applicable,
      checks: { min_samples: check(samples >= 4, samples, 4), rms_mm: check(applicable, applicable ? 0.3 : 1.4, 1),
        condition: check(true, 7.1, 20), delta_m: check(true, 0.019, 0.05), offset_m: check(true, 0.231, 0.5) },
      xyz_m: [0.002, -0.001, 0.231], tip_base_m: [0.4, 0.1, 0.2], delta_m: [0.002, -0.001, -0.019],
      residuals_mm: [], rms_mm: applicable ? 0.3 : 1.4, max_mm: 3.2, condition: 7.1, max_rotation_spread_deg: 48,
    } : { solved: false, applicable: false, applicable_new: false, checks: { min_samples: check(false, samples, 4) }, residuals_mm: [] },
    thresholds: { min_samples: 4, max_rms_mm: 1, max_condition: 20, max_delta_m: 0.05, max_new_tool_offset_m: 0.5 },
    guidance: { min_pose_angle_deg: 20, verify_max_spread_mm: 0.5 },
    verify: null, restart_needed: ["pose6d_perception"], ...extra,
  };
}

function verify(count: number, passed: boolean | null, spread: number | null) {
  return { tool: "tcpgrip", xyz_m: [0.002, -0.001, 0.231], count, min_samples: 4,
    samples: Array.from({ length: count }, (_, index) => ({ index, time: `2026-12-15T09:10:0${index}`, tip_m: [0.4, 0.1, 0.2] })),
    spread_max_mm: spread, spread_rms_mm: spread, passed };
}

const OK_RELOAD = { success: true, api2_status: 0, active_name: "tcpgrip", applied_xyz_m: [0.002, -0.001, 0.231], message: "ok" };

test("blocks apply until the gates pass, then writes and reloads", async ({ page }) => {
  let current = state(false);
  const posts: Array<{ url: string; body: any }> = [];
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/exclude", async (route: any) => {
    const reqBody = route.request().postDataJSON();
    posts.push({ url: "exclude", body: reqBody });
    current = state(true, 6);
    current.samples[reqBody.index].excluded = reqBody.excluded;
    await route.fulfill({ json: current });
  });
  await page.route("**/api/tool-calib/apply", async (route: any) => {
    posts.push({ url: "apply", body: route.request().postDataJSON() });
    await route.fulfill({ json: { state: { ...current, verify: verify(0, null, null) },
      write: { before: [0, 0, 0.25], after: [0.002, -0.001, 0.231], backup: "/x/.backups/realman_coordinates.yaml.20261215_090010", sha: "sha-2" },
      reload: OK_RELOAD, restart_needed: ["pose6d_perception"] } });
  });

  await page.goto("/tool-calib.html?arm=r");
  await expect(page.locator("#solution-xyz")).toContainText("231.0");
  await expect(page.locator("#apply")).toBeDisabled();
  await expect(page.locator("[data-check='rms_mm']")).toHaveClass(/fail/);
  await expect(page.locator("[data-check='offset_m']")).toHaveCount(0);

  await page.locator("[data-exclude='2']").check();
  await expect(page.locator("#apply")).toBeEnabled();
  expect(posts[0]).toEqual({ url: "exclude", body: { arm: "r", index: 2, excluded: true } });

  await page.locator("#apply").click();
  await expect(page.locator("#confirm-dialog")).toContainText("250.0");
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#message")).toContainText("已写入");
  await expect(page.locator("#message")).toContainText("控制器已生效");
  await expect(page.locator("#message")).toContainText("pose6d_perception");
  expect(posts[1]).toEqual({ url: "apply", body: { arm: "r", tool: "tcpgrip", expected_sha: "sha-1" } });
});

test("tool name with HTML characters renders as literal text, not as markup", async ({ page }) => {
  const evil = { ...TCPGRIP, name: "<b>x</b>", controller_name: "<b>x</b>", is_default: false, is_active: false };
  const s = { ...state(false), tools: ["<b>x</b>", "tcpgrip"], tool_entries: [evil, TCPGRIP] };
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: s }));
  await page.goto("/tool-calib.html?arm=r");
  await expect(page.locator("#tool option").first()).toHaveText("<b>x</b>");
  await expect(page.locator("#tool b")).toHaveCount(0);
  await expect(page.locator("#tool-list b")).toHaveCount(0);
});

test("shows a retry button when the controller did not take the new value", async ({ page }) => {
  const current = state(true);
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/apply", (route: any) => route.fulfill({ json: { state: current,
    write: { before: [0, 0, 0.25], after: [0.002, -0.001, 0.231], backup: "b", sha: "sha-2" },
    reload: { success: false, api2_status: -1, active_name: "", applied_xyz_m: [], message: "arm r is busy; tool reload refused" },
    restart_needed: [] } }));
  await page.goto("/tool-calib.html?arm=r");
  await page.locator("#apply").click();
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#message")).toContainText("控制器未生效");
  await expect(page.locator("#reload")).toBeVisible();
});

test("saves the result as a new named tool", async ({ page }) => {
  const current = state(true);
  const posts: any[] = [];
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/save-as", async (route: any) => {
    posts.push(route.request().postDataJSON());
    await route.fulfill({ json: {
      state: { ...current, tools: ["pen", "tcpgrip"], tool_entries: [PEN, TCPGRIP], verify: { ...verify(0, null, null), tool: "pen" } },
      write: { name: "pen", source: "tcpgrip", after: [0.002, -0.001, 0.231], backup: "b", sha: "sha-2" },
      reload: OK_RELOAD, restart_needed: ["pose6d_perception"] } });
  });
  await page.goto("/tool-calib.html?arm=r");
  await page.locator("#mode-new").check();
  await expect(page.locator("#apply")).toBeDisabled();
  await expect(page.locator("[data-check='offset_m']")).toBeVisible();
  await expect(page.locator("[data-check='delta_m']")).toHaveCount(0);
  await page.locator("#new-name").fill("1pen");
  await expect(page.locator("#name-error")).toContainText("字母开头");
  await page.locator("#new-name").fill("tcpgrip");
  await expect(page.locator("#name-error")).toContainText("已有");
  await page.locator("#new-name").fill("on");
  await expect(page.locator("#name-error")).toContainText("YAML");
  await page.locator("#new-name").fill("pen");
  await expect(page.locator("#name-error")).toHaveText("");
  await expect(page.locator("#apply")).toBeEnabled();
  await page.locator("#apply").click();
  await expect(page.locator("#confirm-dialog")).toContainText("pen");
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#message")).toContainText("已另存为新工具 pen");
  expect(posts[0]).toEqual({ arm: "r", name: "pen", expected_sha: "sha-1" });
  await expect(page.locator("#tool-list")).toContainText("pen");
  await expect(page.locator("#guide-title")).toContainText("复测");
});

test("switches and sets the default tool from the tool list", async ({ page }) => {
  const current = state(false, 0, { tools: ["pen", "tcpgrip"], tool_entries: [PEN, TCPGRIP] });
  const posts: any[] = [];
  page.on("dialog", (dialog) => dialog.accept());
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/activate", async (route: any) => {
    posts.push({ url: "activate", body: route.request().postDataJSON() });
    await route.fulfill({ json: { state: current, select: { success: true, api2_status: 0, active_name: "pen", message: "matched" } } });
  });
  await page.route("**/api/tool-calib/set-default", async (route: any) => {
    posts.push({ url: "set-default", body: route.request().postDataJSON() });
    await route.fulfill({ json: { state: current, write: { before: "tcpgrip", after: "pen", backup: "b", sha: "sha-2" },
      select: { success: false, api2_status: -1, active_name: "", message: "arm r is busy" }, restart_needed: ["pose6d_perception"] } });
  });
  await page.goto("/tool-calib.html?arm=r");
  await expect(page.locator("#tool-list [data-activate='tcpgrip']")).toBeDisabled();
  await expect(page.locator("#tool-list [data-default='tcpgrip']")).toBeDisabled();
  await page.locator("#tool-list [data-activate='pen']").click();
  await expect(page.locator("#message")).toContainText("已切换为当前工具：pen");
  expect(posts[0]).toEqual({ url: "activate", body: { arm: "r", tool: "pen" } });
  await page.locator("#tool-list [data-default='pen']").click();
  await expect(page.locator("#message")).toContainText("已设为默认");
  await expect(page.locator("#message")).toContainText("切换失败");
  expect(posts[1]).toEqual({ url: "set-default", body: { arm: "r", tool: "pen", expected_sha: "sha-1" } });
});

test("guides the operator step by step", async ({ page }) => {
  let current = state(false, 0);
  let next = state(false, 1);
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/sample", async (route: any) => { current = next; await route.fulfill({ json: current }); });
  await page.goto("/tool-calib.html?arm=r");
  await expect(page.locator("#guide-title")).toContainText("第 1 步");
  await page.locator("#guide-next").click();
  await expect(page.locator("#guide-title")).toContainText("准备参考尖点");
  await page.locator("#guide-next").click();
  await expect(page.locator("#guide-title")).toContainText("第一个样本");
  await expect(page.locator("#stepper [data-step='3']")).toHaveClass(/current/);

  await page.locator("#sample").click();
  await expect(page.locator("#guide-title")).toContainText("换姿态继续采样");
  await expect(page.locator("#guide-lines")).toContainText("还差 3 个样本");

  next = state(false, 2);
  next.samples[1].min_angle_deg = 5;
  next.samples[1].closest_index = 0;
  await page.locator("#sample").click();
  await expect(page.locator("#guide-lines")).toContainText("和第 1 个太像");
  await expect(page.locator("#message")).toContainText("太像");

  next = state(false, 6);
  await page.locator("#sample").click();
  await expect(page.locator("#guide-title")).toContainText("检查结果");
  await expect(page.locator("#guide-lines")).toContainText("没对准");

  await page.locator("#stepper [data-step='2']").click();
  await expect(page.locator("#guide-title")).toContainText("准备参考尖点");
  await page.locator("#guide-back").click();
  await expect(page.locator("#guide-title")).toContainText("检查结果");
});

test("re-test after saving reaches the wrap-up step when the tips agree", async ({ page }) => {
  let current = state(true);
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/apply", async (route: any) => {
    current = { ...current, verify: verify(0, null, null) };
    await route.fulfill({ json: { state: current, write: { before: [0, 0, 0.25], after: [0.002, -0.001, 0.231], backup: "b", sha: "sha-2" },
      reload: OK_RELOAD, restart_needed: ["pose6d_perception"] } });
  });
  await page.route("**/api/tool-calib/verify-sample", async (route: any) => {
    current = { ...current, verify: verify(4, true, 0.21) };
    await route.fulfill({ json: current });
  });
  await page.goto("/tool-calib.html?arm=r");
  await page.locator("#apply").click();
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#guide-title")).toContainText("复测");
  await expect(page.locator("#verify-panel")).toBeVisible();
  await page.locator("#verify-sample").click();
  await expect(page.locator("#guide-title")).toContainText("收尾");
  await expect(page.locator("#guide-lines")).toContainText("0.21");
  await expect(page.locator("#guide-lines")).toContainText("pose6d_perception");
});
```

- [ ] **Step 2: Run the tests to verify they fail**

Run (from `website/`): `PLAYWRIGHT_CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" npx playwright test --config ../config/web-control/playwright.config.mjs tests/web-control/tool-calib.spec.ts`
Expected: the new tests fail (missing `#mode-new`, `#guide-title`, …).

- [ ] **Step 3: Create the guide module**

Create `src/driver/realman_web_control/web/src/tool_calib_guide.ts`:

```ts
// Step-by-step guidance for /tool-calib.html. Pure functions over the server state and the
// page's own flags: the step shown is always derived, never stored.

export type SaveMode = "overwrite" | "new";
export type GuideUi = { targetConfirmed: boolean; pointReady: boolean; saved: boolean; finished: boolean; mode: SaveMode };
export type GuideCheck = { ok: boolean; value: number | null; limit: number };
export type GuideSample = {
  index: number; excluded: boolean; residual_mm: number | null; min_angle_deg: number | null; closest_index: number | null;
};
export type GuideVerify = {
  tool: string; count: number; min_samples: number; spread_max_mm: number | null; spread_rms_mm: number | null; passed: boolean | null;
};
export type GuideState = {
  tool: string;
  samples: GuideSample[];
  solution: { solved: boolean; applicable: boolean; applicable_new: boolean; checks: Record<string, GuideCheck> };
  thresholds: Record<string, number>;
  guidance: { min_pose_angle_deg: number; verify_max_spread_mm: number };
  verify: GuideVerify | null;
  restart_needed: string[];
};
export type Guide = { step: number; title: string; lines: string[]; tone: "info" | "warn" | "ok" };

export const STEPS = ["选臂和工具", "准备参考尖点", "第一个样本", "换姿态继续采样", "检查结果", "保存", "复测", "收尾"];
export const OVERWRITE_GATES = ["min_samples", "rms_mm", "condition", "delta_m"];
export const NEW_GATES = ["min_samples", "rms_mm", "condition", "offset_m"];

export function gatesFor(mode: SaveMode): string[] {
  return mode === "new" ? NEW_GATES : OVERWRITE_GATES;
}

export function validCount(state: GuideState): number {
  return state.samples.filter((sample) => !sample.excluded).length;
}

export function currentStep(state: GuideState | null, ui: GuideUi): number {
  if (!state || !ui.targetConfirmed) return 1;
  if (ui.saved) return ui.finished || state.verify?.passed === true ? 8 : 7;
  const valid = validCount(state);
  if (valid === 0) return ui.pointReady ? 3 : 2;
  if (valid < state.thresholds.min_samples) return 4;
  const ok = ui.mode === "new" ? state.solution.applicable_new : state.solution.applicable;
  return ok ? 6 : 5;
}

export function poseWarning(state: GuideState): string | null {
  const last = [...state.samples].reverse().find((sample) => !sample.excluded);
  if (!last || last.min_angle_deg === null || last.closest_index === null) return null;
  const limit = state.guidance.min_pose_angle_deg;
  if (last.min_angle_deg >= limit) return null;
  return `第 ${last.index + 1} 个样本和第 ${last.closest_index + 1} 个太像（只差 ${last.min_angle_deg.toFixed(0)}°，要求 ≥ ${limit}°），`
    + "几乎不提供信息，建议删除后换个姿态重采。";
}

function worstSample(state: GuideState): GuideSample | null {
  let worst: GuideSample | null = null;
  for (const sample of state.samples) {
    if (sample.excluded || sample.residual_mm === null) continue;
    if (!worst || (worst.residual_mm ?? 0) < sample.residual_mm) worst = sample;
  }
  return worst;
}

export function gateAdvice(state: GuideState, mode: SaveMode): string[] {
  const lines: string[] = [];
  for (const name of gatesFor(mode)) {
    const check = state.solution.checks[name];
    if (!check || check.ok) continue;
    if (name === "min_samples") {
      lines.push(`样本不够：还差 ${check.limit - (check.value ?? 0)} 个，继续换姿态采样。`);
    } else if (name === "rms_mm") {
      const worst = worstSample(state);
      lines.push(`残差偏大：至少有一个样本没对准尖点（或尖点被碰动了）。先排除残差最大的样本${worst ? `（第 ${worst.index + 1} 个）` : ""}看是否通过；如果尖点动过，清空重来。`);
    } else if (name === "condition") {
      lines.push("姿态变化不够，解不稳定：再加 1–2 个绕之前没用过的轴转出来的姿态（例如前面都是前后倾，就加左右倾或绕工具轴转）。");
    } else if (name === "delta_m") {
      lines.push(`结果与现值相差超过 ${(check.limit * 1000).toFixed(0)} mm：通常是采样时不是同一个尖点，或者选错了工具。确认后重采；如果这本来就是另一个工具，改用“另存为新工具”。`);
    } else if (name === "offset_m") {
      lines.push(`结果离法兰超过 ${(check.limit * 1000).toFixed(0)} mm，几乎肯定是采样出错，检查尖点和每个样本。`);
    }
  }
  return lines;
}

export function guideFor(step: number, state: GuideState | null, ui: GuideUi): Guide {
  const title = `第 ${step} 步：${STEPS[step - 1]}`;
  const warning = state ? poseWarning(state) : null;
  switch (step) {
    case 1:
      return { step, title, tone: "info", lines: [
        "在上方选择要标定的臂，以及“基于哪个工具”。另存为新工具时，新工具的姿态和负载从这个工具复制。",
        "采样读的是法兰位姿，控制器当前用哪个工具不影响结果。",
        "确认后点“下一步”。",
      ] };
    case 2:
      return { step, title, tone: "info", lines: [
        "在这条臂的工作范围内固定一个尖的参考点（顶针、锥尖），确保它不会被碰动。",
        "工具尖端要能从多个方向接近这个点。尖点越尖、固定越牢，结果越准。",
        "准备好后点“已准备好”。",
      ] };
    case 3:
      return { step, title, tone: "info", lines: [
        "用示教器、拖动示教或 :8765 点动，把工具尖端轻轻对准尖点：刚接触，不要压弯或顶歪。",
        "停稳后点“采样当前位姿”。",
      ] };
    case 4: {
      const missing = state ? state.thresholds.min_samples - validCount(state) : 0;
      const lines = [
        `抬起工具，绕尖点转到一个明显不同的姿态，再把尖端对准同一个尖点，然后采样。还差 ${missing} 个样本。`,
        "每次至少转 30°，并且换着绕不同的轴：前后倾、左右倾、绕工具轴转。",
      ];
      return { step, title, tone: warning ? "warn" : "info", lines: warning ? [...lines, warning] : lines };
    }
    case 5: {
      const advice = state ? gateAdvice(state, ui.mode) : [];
      const lines = ["看下面的求解结果。没通过的检查和处理办法：", ...advice];
      return { step, title, tone: "warn", lines: warning ? [...lines, warning] : lines };
    }
    case 6:
      return { step, title, tone: "ok", lines: [
        "检查全部通过。选择保存方式：",
        `覆盖：把结果写进当前工具 ${state?.tool ?? ""}。`,
        `另存为新工具：起一个新名字（字母开头，只含字母、数字、下划线，最多 9 个字符），姿态和负载从 ${state?.tool ?? ""} 复制。`,
        "保存会先自动备份，再写入 realman_coordinates.yaml，并立即加载进控制器。",
      ] };
    case 7: {
      const verify = state?.verify ?? null;
      const limit = state?.guidance.verify_max_spread_mm ?? 0.5;
      const lines = ["新值已生效。用同一个尖点再采 4 个不同姿态（下方“复测采样”），检查尖端位置是否重合。"];
      if (verify) lines.push(`已采 ${verify.count}/${verify.min_samples} 个。`);
      if (verify?.passed === false) {
        lines.push(`尖端位置离散 ${(verify.spread_max_mm ?? 0).toFixed(2)} mm，超过 ${limit} mm。先用示教器的法兰读数核对 flange_pose，不要直接再标一次。`);
      }
      lines.push("也可以点“跳过复测”。");
      return { step, title, tone: verify?.passed === false ? "warn" : "info", lines };
    }
    default: {
      const verify = state?.verify ?? null;
      const lines = [
        verify?.passed ? `复测通过：尖端位置离散 ${(verify.spread_max_mm ?? 0).toFixed(2)} mm。` : "已跳过复测。",
        `以下服务要重启才会用新值：${(state?.restart_needed ?? []).join("、")}。`,
        "新工具可以在下方工具列表里“切换为当前工具”或“设为默认”。",
        "点“开始新的标定”可以清空样本重新开始。",
      ];
      return { step, title, tone: "ok", lines };
    }
  }
}

export function guide(state: GuideState | null, ui: GuideUi): Guide {
  return guideFor(currentStep(state, ui), state, ui);
}
```

- [ ] **Step 4: Rewrite the page**

Replace `src/driver/realman_web_control/web/src/tool_calib.ts` with:

```ts
import "./theme.css";
import "./tool_calib.css";
import { ARM_ICON_SVG } from "./arm_icon";
import { STEPS, currentStep, gatesFor, guideFor, poseWarning, type GuideUi, type SaveMode } from "./tool_calib_guide";

// /tool-calib.html: touch one fixed point with the tool tip in several orientations, solve the
// tool offset, then overwrite a tool or save it as a new named tool in
// config/ros/realman_coordinates.yaml; the driver loads it at once. A guide tells the operator
// what to do at every step.

type Check = { ok: boolean; value: number | null; limit: number };
type Solution = {
  solved: boolean; applicable: boolean; applicable_new: boolean; checks: Record<string, Check>; residuals_mm: number[];
  xyz_m?: number[]; tip_base_m?: number[]; delta_m?: number[]; rms_mm?: number; max_mm?: number;
  condition?: number | null; max_rotation_spread_deg?: number;
};
type Sample = {
  index: number; time: string; joints_deg: number[]; position_m: number[]; quaternion_wxyz: number[];
  active_tool: string; excluded: boolean; residual_mm: number | null; min_angle_deg: number | null; closest_index: number | null;
};
type ToolEntry = { name: string; controller_name: string; xyz_m: number[]; is_default: boolean; is_active: boolean };
type Verify = {
  tool: string; xyz_m: number[]; count: number; min_samples: number; samples: { index: number; time: string; tip_m: number[] }[];
  spread_max_mm: number | null; spread_rms_mm: number | null; passed: boolean | null;
};
type State = {
  arm: string; tools: string[]; default_tool: string; tool: string; active_tool: string | null; tool_entries: ToolEntry[];
  current: { xyz_m: number[]; quaternion_wxyz: number[] }; sha: string; samples: Sample[]; solution: Solution;
  thresholds: Record<string, number>; guidance: { min_pose_angle_deg: number; verify_max_spread_mm: number };
  verify: Verify | null; restart_needed: string[];
};
type Reload = { success: boolean; api2_status: number; active_name: string; applied_xyz_m: number[]; message: string };
type Select = { success: boolean; api2_status: number; active_name: string; message: string };
type SaveResult = { state: State; write: { before?: number[]; after: number[]; backup: string; sha: string; name?: string };
  reload: Reload; restart_needed: string[] };

const CHECK_LABELS: Record<string, string> = {
  min_samples: "有效样本数", rms_mm: "残差 RMS (mm)", condition: "姿态条件数", delta_m: "与现值差 (m)", offset_m: "离法兰距离 (m)",
};
const ARMS = ["l", "m", "r"];
const NAME_RULE = /^[A-Za-z][A-Za-z0-9_]{0,8}$/;
// Bare words PyYAML reads as booleans or null (yaml.safe_load(name) != name).
const YAML_WORDS = new Set(["yes", "Yes", "YES", "no", "No", "NO", "true", "True", "TRUE", "false", "False", "FALSE",
  "on", "On", "ON", "off", "Off", "OFF", "null", "Null", "NULL"]);

const app = document.querySelector<HTMLDivElement>("#app")!;
app.innerHTML = `
  <header class="topbar">
    <div class="brand"><span class="brand-mark">${ARM_ICON_SVG}</span><div><span class="eyebrow">REALMAN / TOOL TCP</span><h1>工具坐标系标定</h1><p>多点碰尖 · 最小二乘 · 写入配置并立即生效</p></div></div>
    <div class="top-actions"><a href="/" class="button ghost">运动控制</a><a href="/calibration.html" class="button ghost">相机标定</a><a href="/params.html" class="button ghost">参数调试</a></div>
  </header>
  <main class="tc-main">
    <section class="panel tc-guide">
      <ol id="stepper" class="tc-stepper">${STEPS.map((title, index) => `<li data-step="${index + 1}"><span>${index + 1}</span>${title}</li>`).join("")}</ol>
      <div id="guide" class="tc-guide-box">
        <h2 id="guide-title"></h2>
        <ul id="guide-lines"></ul>
        <div class="tc-row">
          <button id="guide-next" class="button primary" type="button" hidden>下一步</button>
          <button id="guide-back" class="button ghost" type="button" hidden>回到当前步骤</button>
          <button id="guide-skip" class="button ghost" type="button" hidden>跳过复测</button>
          <button id="guide-restart" class="button ghost" type="button" hidden>开始新的标定</button>
        </div>
      </div>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">TARGET</span><h2>选择臂与工具</h2></div><span id="sha" class="muted mono"></span></div>
      <div class="tc-row">
        <label>臂<select id="arm">${ARMS.map((arm) => `<option value="${arm}">${arm}</option>`).join("")}</select></label>
        <label>基于工具<select id="tool"></select></label>
        <div class="tc-current">当前 xyz (mm)：<strong id="current-xyz" class="mono">—</strong></div>
        <div class="tc-current">控制器当前工具：<strong id="active-tool" class="mono">—</strong></div>
      </div>
      <p class="hint">样本只保存在 web_control 进程内，重启即丢失。</p>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">SAMPLES</span><h2>采样</h2></div>
        <div class="tc-row"><button id="sample" class="button primary" type="button">采样当前位姿</button><button id="clear" class="button ghost" type="button">清空</button></div></div>
      <div class="tc-table-wrap"><table class="tc-table"><thead><tr><th>#</th><th>时间</th><th>关节角 (deg)</th><th>法兰位置 (mm)</th><th>残差 (mm)</th><th>与最近姿态差</th><th>排除</th><th></th></tr></thead><tbody id="samples"></tbody></table></div>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">SOLUTION</span><h2>求解与保存</h2></div>
        <div class="tc-row"><button id="apply" class="button primary" type="button" disabled>覆盖保存</button><button id="reload" class="button ghost" type="button" hidden>重试生效</button></div></div>
      <dl class="tc-solution">
        <div><dt>新 xyz (mm)</dt><dd id="solution-xyz" class="mono">—</dd></div>
        <div><dt>与现值差 (mm)</dt><dd id="solution-delta" class="mono">—</dd></div>
        <div><dt>尖点 BASE (mm)</dt><dd id="solution-tip" class="mono">—</dd></div>
        <div><dt>最大残差 / 最大转角</dt><dd id="solution-spread" class="mono">—</dd></div>
      </dl>
      <div class="tc-save">
        <label><input type="radio" name="mode" id="mode-overwrite" value="overwrite" checked /> 覆盖 <strong id="mode-tool"></strong></label>
        <label><input type="radio" name="mode" id="mode-new" value="new" /> 另存为新工具</label>
        <input id="new-name" type="text" maxlength="9" placeholder="新工具名，如 pen" autocomplete="off" disabled />
        <span id="name-error" class="tc-name-error"></span>
      </div>
      <ul id="checks" class="tc-checks"></ul>
      <div id="message" role="status" aria-live="polite"></div>
    </section>
    <section class="panel" id="verify-panel" hidden>
      <div class="panel-title"><div><span class="eyebrow">VERIFY</span><h2>复测</h2></div>
        <div class="tc-row"><button id="verify-sample" class="button primary" type="button">复测采样</button><button id="verify-clear" class="button ghost" type="button">清空复测</button></div></div>
      <p id="verify-summary" class="hint"></p>
      <div class="tc-table-wrap"><table class="tc-table"><thead><tr><th>#</th><th>时间</th><th>尖端 BASE (mm)</th></tr></thead><tbody id="verify-samples"></tbody></table></div>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">TOOLS</span><h2>工具列表</h2></div></div>
      <div class="tc-table-wrap"><table class="tc-table"><thead><tr><th>名字</th><th>xyz (mm)</th><th>状态</th><th></th></tr></thead><tbody id="tool-list"></tbody></table></div>
      <p class="hint">“切换为当前工具”立即生效，驱动重启后回到默认工具。“设为默认”写入 yaml 并立即切换；自定义 IK 和重连后的默认选择在驱动重启后才使用新工具。</p>
    </section>
  </main>
  <dialog id="confirm-dialog" class="confirm-dialog"><form method="dialog" class="tc-dialog">
    <h2 id="confirm-title">写入并生效？</h2><div id="confirm-body"></div>
    <div class="dialog-actions"><button class="button ghost" value="cancel">取消</button><button id="confirm-apply" class="button primary" value="apply">写入并生效</button></div>
  </form></dialog>`;

const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
const query = new URLSearchParams(location.search);
let arm = ARMS.includes(query.get("arm") || "") ? query.get("arm")! : "l";
let current: State | null = null;
let busy = false;
let reloadTarget = "";
let reviewStep: number | null = null;
const freshUi = (): GuideUi => ({ targetConfirmed: false, pointReady: false, saved: false, finished: false, mode: "overwrite" });
let ui = freshUi();

const mm = (values: number[] | undefined) => values ? values.map((value) => (value * 1000).toFixed(1)).join(", ") : "—";
const fmt = (value: number | null | undefined, digits = 2) => value === null || value === undefined ? "—" : value.toFixed(digits);
function escapeHtml(value: unknown): string {
  return String(value).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function showMessage(kind: "ok" | "error" | "warn", lines: string[]) {
  const box = $("#message");
  box.className = kind === "ok" ? "message" : kind === "warn" ? "notice" : "error";
  box.textContent = lines.join("\n");
}

async function call(path: string, body?: unknown): Promise<any> {
  const response = await fetch(path, body === undefined ? { cache: "no-store" } : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({ error: `HTTP ${response.status}` }));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

async function run(action: () => Promise<void>) {
  if (busy) return;
  busy = true;
  render();
  try { await action(); } catch (error) { showMessage("error", [String((error as Error).message || error)]); }
  busy = false;
  render();
}

function setState(state: State) {
  current = state;
  reviewStep = null;
}

function nameError(): string | null {
  if (ui.mode !== "new") return null;
  const name = $<HTMLInputElement>("#new-name").value.trim();
  if (!name) return "请输入新工具名";
  if (!NAME_RULE.test(name)) return "字母开头，只含字母、数字、下划线，最多 9 个字符";
  if (YAML_WORDS.has(name)) return "这个名字会被 YAML 读成布尔或空值，换一个";
  if (current?.tool_entries.some((entry) => entry.name === name || entry.controller_name === name)) {
    return `臂 ${arm} 已有工具 ${name}`;
  }
  return null;
}

function renderGuide(state: State | null) {
  const step = currentStep(state, ui);
  const shown = reviewStep ?? step;
  const view = guideFor(shown, state, ui);
  $("#guide-title").textContent = view.title;
  $("#guide-lines").innerHTML = view.lines.map((line) => `<li>${escapeHtml(line)}</li>`).join("");
  $("#guide").className = `tc-guide-box ${view.tone}`;
  document.querySelectorAll<HTMLLIElement>("#stepper li").forEach((item) => {
    const number = Number(item.dataset.step);
    item.className = number === shown ? "current" : number < step ? "done" : "todo";
  });
  const reviewing = reviewStep !== null;
  const next = $<HTMLButtonElement>("#guide-next");
  next.hidden = reviewing || (step !== 1 && step !== 2);
  next.textContent = step === 2 ? "已准备好" : "下一步";
  next.disabled = busy || !state;
  $("#guide-back").hidden = !reviewing;
  $("#guide-skip").hidden = reviewing || step !== 7;
  $("#guide-restart").hidden = reviewing || step !== 8;
}

function render() {
  const state = current;
  $<HTMLSelectElement>("#arm").value = arm;
  const toolSelect = $<HTMLSelectElement>("#tool");
  if (state) {
    toolSelect.innerHTML = state.tools.map((tool) => `<option value="${escapeHtml(tool)}">${escapeHtml(tool)}${tool === state.default_tool ? "（默认）" : ""}</option>`).join("");
    toolSelect.value = state.tool;
  }
  $("#current-xyz").textContent = state ? mm(state.current.xyz_m) : "—";
  $("#active-tool").textContent = state?.active_tool ?? "未知";
  $("#sha").textContent = state ? `yaml ${state.sha.slice(0, 8)}` : "";
  const minAngle = state?.guidance.min_pose_angle_deg ?? 20;
  $("#samples").innerHTML = (state?.samples || []).map((sample) => `
    <tr class="${sample.excluded ? "excluded" : ""}">
      <td>${sample.index + 1}</td><td class="mono">${escapeHtml(sample.time.slice(11))}</td>
      <td class="mono">${sample.joints_deg.map((value) => value.toFixed(1)).join(", ")}</td>
      <td class="mono">${mm(sample.position_m)}</td>
      <td class="mono ${sample.residual_mm !== null && state && sample.residual_mm > state.thresholds.max_rms_mm ? "bad" : ""}">${fmt(sample.residual_mm)}</td>
      <td class="mono ${sample.min_angle_deg !== null && sample.min_angle_deg < minAngle ? "warn" : ""}">${sample.min_angle_deg === null ? "—" : `${sample.min_angle_deg.toFixed(0)}°（#${(sample.closest_index ?? 0) + 1}）`}</td>
      <td><input type="checkbox" data-exclude="${sample.index}" ${sample.excluded ? "checked" : ""} ${busy ? "disabled" : ""} /></td>
      <td><button class="button ghost small" type="button" data-delete="${sample.index}" ${busy ? "disabled" : ""}>删除</button></td>
    </tr>`).join("") || `<tr><td colspan="8" class="muted">还没有样本</td></tr>`;
  const solution = state?.solution;
  $("#solution-xyz").textContent = solution?.solved ? mm(solution.xyz_m) : "—";
  $("#solution-delta").textContent = solution?.solved ? mm(solution.delta_m) : "—";
  $("#solution-tip").textContent = solution?.solved ? mm(solution.tip_base_m) : "—";
  $("#solution-spread").textContent = solution?.solved
    ? `${fmt(solution.max_mm)} mm / ${fmt(solution.max_rotation_spread_deg, 0)}°` : "—";
  const gates = gatesFor(ui.mode);
  $("#checks").innerHTML = Object.entries(solution?.checks || {}).filter(([name]) => gates.includes(name)).map(([name, check]) => `
    <li data-check="${escapeHtml(name)}" class="${check.ok ? "pass" : "fail"}">${check.ok ? "✓" : "✗"} ${escapeHtml(CHECK_LABELS[name] || name)}：
      <span class="mono">${typeof check.value === "number" ? (Number.isInteger(check.value) ? check.value : check.value.toFixed(3)) : "∞"}</span>
      <span class="muted">（${name === "min_samples" ? "≥" : "≤"} ${check.limit}）</span></li>`).join("");
  $("#mode-tool").textContent = state?.tool ?? "";
  const nameInput = $<HTMLInputElement>("#new-name");
  nameInput.disabled = busy || ui.mode !== "new";
  const error = nameError();
  $("#name-error").textContent = error ?? "";
  const ready = ui.mode === "new" ? Boolean(solution?.applicable_new) && !error : Boolean(solution?.applicable);
  const apply = $<HTMLButtonElement>("#apply");
  apply.textContent = ui.mode === "new" ? "另存为新工具" : "覆盖保存";
  apply.disabled = busy || !ready;
  $<HTMLButtonElement>("#sample").disabled = busy || !state;
  $<HTMLButtonElement>("#clear").disabled = busy || !state?.samples.length;

  const verify = state?.verify ?? null;
  $("#verify-panel").hidden = !verify;
  if (verify) {
    $("#verify-summary").textContent = `复测 ${verify.tool}：已采 ${verify.count}/${verify.min_samples} 个`
      + (verify.spread_max_mm === null ? "" : `，尖端位置离散 ${verify.spread_max_mm.toFixed(2)} mm（RMS ${fmt(verify.spread_rms_mm)} mm）`)
      + (verify.passed === null ? "" : verify.passed ? "，通过" : `，未通过（要求 ≤ ${state!.guidance.verify_max_spread_mm} mm）`);
    $("#verify-samples").innerHTML = verify.samples.map((sample) => `<tr><td>${sample.index + 1}</td>`
      + `<td class="mono">${escapeHtml(sample.time.slice(11))}</td><td class="mono">${mm(sample.tip_m)}</td></tr>`).join("")
      || `<tr><td colspan="3" class="muted">还没有复测样本</td></tr>`;
  }
  $<HTMLButtonElement>("#verify-sample").disabled = busy;
  $<HTMLButtonElement>("#verify-clear").disabled = busy || !verify?.count;

  $("#tool-list").innerHTML = (state?.tool_entries || []).map((entry) => `
    <tr><td class="mono">${escapeHtml(entry.name)}</td><td class="mono">${mm(entry.xyz_m)}</td>
      <td>${entry.is_active ? `<span class="tc-badge active">当前</span>` : ""}${entry.is_default ? `<span class="tc-badge">默认</span>` : ""}</td>
      <td><button class="button ghost small" type="button" data-activate="${escapeHtml(entry.name)}" ${busy || entry.is_active ? "disabled" : ""}>切换为当前工具</button>
        <button class="button ghost small" type="button" data-default="${escapeHtml(entry.name)}" ${busy || entry.is_default ? "disabled" : ""}>设为默认</button></td></tr>`).join("");
  renderGuide(state);
}

async function load() {
  setState(await call(`/api/tool-calib/state?arm=${arm}`));
}

function confirmSave() {
  const state = current!;
  const solution = state.solution;
  const name = $<HTMLInputElement>("#new-name").value.trim();
  const target = ui.mode === "new"
    ? `<li>新工具 <strong>${escapeHtml(name)}</strong>（${escapeHtml(state.arm)}）：<strong class="mono">${mm(solution.xyz_m)}</strong> mm，姿态和负载从 ${escapeHtml(state.tool)} 复制</li>`
    : `<li>${escapeHtml(state.arm)} / ${escapeHtml(state.tool)}：<span class="mono">${mm(state.current.xyz_m)}</span> → <strong class="mono">${mm(solution.xyz_m)}</strong> mm</li>`;
  $("#confirm-title").textContent = ui.mode === "new" ? "另存为新工具？" : "写入并生效？";
  $("#confirm-body").innerHTML = `<ul class="confirm-summary">${target}
    <li>RMS <span class="mono">${fmt(solution.rms_mm)}</span> mm，样本 ${solution.checks.min_samples.value} 个，条件数 <span class="mono">${fmt(solution.condition, 1)}</span></li>
    <li>写入前自动备份；写入后驱动立即${ui.mode === "new" ? "加载新工具（不切换当前工具）" : "重载该工具"}并回读校验。</li></ul>`;
  $<HTMLDialogElement>("#confirm-dialog").showModal();
}

function reportSave(result: SaveResult, mode: SaveMode) {
  setState(result.state);
  ui.saved = true;
  ui.finished = false;
  const restart = result.restart_needed.length ? [`需要重启后才使用新值：${result.restart_needed.join("、")}`] : [];
  const lines = mode === "new"
    ? [`已另存为新工具 ${result.write.name}：${mm(result.write.after)} mm（备份 ${result.write.backup}）`]
    : [`已写入 realman_coordinates.yaml：${mm(result.write.before)} → ${mm(result.write.after)} mm（备份 ${result.write.backup}）`];
  reloadTarget = mode === "new" ? String(result.write.name) : current!.tool;
  if (result.reload.success) {
    $("#reload").hidden = true;
    const loaded = mode === "new"
      ? `已加载进控制器，当前工具仍是 ${result.reload.active_name || "（未知）"}`
      : `控制器已生效：${result.reload.active_name || "（该工具未被选中）"}`;
    showMessage("ok", [...lines, loaded, ...restart]);
  } else {
    $("#reload").hidden = false;
    showMessage("warn", [...lines, `文件已保存，控制器未生效：${result.reload.message}（API2 ${result.reload.api2_status}）`, "停止运动后点“重试生效”，或重启驱动按文件恢复。", ...restart]);
  }
}

$<HTMLSelectElement>("#arm").addEventListener("change", (event) => run(async () => {
  arm = (event.target as HTMLSelectElement).value;
  history.replaceState(null, "", `?arm=${arm}`);
  $("#reload").hidden = true;
  $("#message").textContent = "";
  ui = { ...freshUi(), mode: ui.mode };
  await load();
}));
$<HTMLSelectElement>("#tool").addEventListener("change", (event) => run(async () => {
  const tool = (event.target as HTMLSelectElement).value;
  if (current?.samples.length && !confirm("切换工具会清空本臂已有样本，继续？")) { render(); return; }
  setState(await call("/api/tool-calib/select", { arm, tool }));
}));
$("#sample").addEventListener("click", () => run(async () => {
  setState(await call("/api/tool-calib/sample", { arm, tool: current!.tool }));
  ui.targetConfirmed = true;
  ui.pointReady = true;
  const warning = poseWarning(current!);
  if (warning) showMessage("warn", [warning]);
  else showMessage("ok", [`已采样第 ${current!.samples.length} 个点`]);
}));
$("#clear").addEventListener("click", () => run(async () => {
  if (!confirm("清空本臂全部样本？")) return;
  setState(await call("/api/tool-calib/delete", { arm }));
}));
$("#samples").addEventListener("change", (event) => {
  const input = event.target as HTMLInputElement;
  if (!input.dataset.exclude) return;
  run(async () => { setState(await call("/api/tool-calib/exclude", { arm, index: Number(input.dataset.exclude), excluded: input.checked })); });
});
$("#samples").addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-delete]");
  if (!button) return;
  run(async () => { setState(await call("/api/tool-calib/delete", { arm, index: Number(button.dataset.delete) })); });
});
document.querySelectorAll<HTMLInputElement>("input[name='mode']").forEach((input) => input.addEventListener("change", () => {
  ui.mode = input.value === "new" ? "new" : "overwrite";
  render();
}));
$("#new-name").addEventListener("input", render);
$("#apply").addEventListener("click", confirmSave);
$<HTMLDialogElement>("#confirm-dialog").addEventListener("close", () => {
  if ($<HTMLDialogElement>("#confirm-dialog").returnValue !== "apply") return;
  const mode = ui.mode;
  run(async () => {
    if (mode === "new") {
      reportSave(await call("/api/tool-calib/save-as", { arm, name: $<HTMLInputElement>("#new-name").value.trim(), expected_sha: current!.sha }), "new");
    } else {
      reportSave(await call("/api/tool-calib/apply", { arm, tool: current!.tool, expected_sha: current!.sha }), "overwrite");
    }
  });
});
$("#reload").addEventListener("click", () => run(async () => {
  const result = await call("/api/tool-calib/reload", { arm, tool: reloadTarget || current!.tool });
  setState(result.state);
  if (result.reload.success) { $("#reload").hidden = true; showMessage("ok", [`控制器已生效：${result.reload.active_name}`]); }
  else showMessage("warn", [`控制器仍未生效：${result.reload.message}`]);
}));
$("#verify-sample").addEventListener("click", () => run(async () => {
  setState(await call("/api/tool-calib/verify-sample", { arm }));
}));
$("#verify-clear").addEventListener("click", () => run(async () => {
  setState(await call("/api/tool-calib/verify-clear", { arm }));
}));
$("#tool-list").addEventListener("click", (event) => {
  const activate = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-activate]");
  const makeDefault = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-default]");
  if (activate) {
    const tool = activate.dataset.activate!;
    run(async () => {
      const result: { state: State; select: Select } = await call("/api/tool-calib/activate", { arm, tool });
      setState(result.state);
      if (result.select.success) showMessage("ok", [`已切换为当前工具：${result.select.active_name || tool}。驱动重启后回到默认工具 ${current!.default_tool}。`]);
      else showMessage("error", [`切换失败：${result.select.message}（API2 ${result.select.api2_status}）`]);
    });
  } else if (makeDefault) {
    const tool = makeDefault.dataset.default!;
    if (!confirm(`把 ${tool} 设为臂 ${arm} 的默认工具？会写入 realman_coordinates.yaml 并立即切换。`)) return;
    run(async () => {
      const result: { state: State; select: Select; restart_needed: string[] } = await call("/api/tool-calib/set-default", { arm, tool, expected_sha: current!.sha });
      setState(result.state);
      const restart = `自定义 IK、重连后的默认选择在驱动重启后才使用新工具。需要重启：${result.restart_needed.join("、")}`;
      if (result.select.success) showMessage("ok", [`已设为默认并已切换：${tool}。`, restart]);
      else showMessage("warn", [`已设为默认（yaml 已写），但切换失败：${result.select.message}（API2 ${result.select.api2_status}）`, restart]);
    });
  }
});
$("#stepper").addEventListener("click", (event) => {
  const item = (event.target as HTMLElement).closest<HTMLLIElement>("li[data-step]");
  if (!item) return;
  const step = Number(item.dataset.step);
  const now = currentStep(current, ui);
  reviewStep = step < now ? step : null;
  render();
});
$("#guide-next").addEventListener("click", () => {
  if (currentStep(current, ui) === 1) ui.targetConfirmed = true;
  else ui.pointReady = true;
  render();
});
$("#guide-back").addEventListener("click", () => { reviewStep = null; render(); });
$("#guide-skip").addEventListener("click", () => { ui.finished = true; render(); });
$("#guide-restart").addEventListener("click", () => run(async () => {
  if (!confirm("清空本臂样本和复测，重新开始？")) return;
  await call("/api/tool-calib/verify-clear", { arm });
  setState(await call("/api/tool-calib/delete", { arm }));
  ui = { ...freshUi(), targetConfirmed: true, mode: ui.mode };
  $("#reload").hidden = true;
  $("#message").textContent = "";
}));

run(load);
```

Append to `src/driver/realman_web_control/web/src/tool_calib.css`:

```css
.tc-guide { display: grid; gap: 14px; }
.tc-stepper { display: flex; flex-wrap: wrap; gap: 6px; margin: 0; padding: 0; list-style: none; font-size: 12px; }
.tc-stepper li { display: flex; gap: 6px; align-items: center; padding: 5px 10px; border: 1px solid var(--line); border-radius: 999px; color: var(--text-3); cursor: default; }
.tc-stepper li span { display: inline-grid; place-items: center; width: 18px; height: 18px; border-radius: 50%; background: var(--card-sub); font-weight: 700; }
.tc-stepper li.done { color: var(--ok); cursor: pointer; }
.tc-stepper li.current { color: var(--text); border-color: currentColor; font-weight: 700; }
.tc-guide-box { padding: 12px 14px; border-left: 4px solid var(--line); border-radius: 10px; background: var(--card-sub); }
.tc-guide-box.ok { border-left-color: var(--ok); }
.tc-guide-box.warn { border-left-color: var(--warn); }
.tc-guide-box h2 { margin: 0 0 6px; font-size: 16px; }
.tc-guide-box ul { margin: 0 0 10px; padding-left: 18px; display: grid; gap: 4px; font-size: 13px; }
.tc-table td.warn { color: var(--warn); }
.tc-save { display: flex; flex-wrap: wrap; gap: 10px 16px; align-items: center; margin: 0 0 12px; font-size: 13px; }
.tc-save input[type="text"] { width: 12ch; }
.tc-name-error { color: var(--danger); font-size: 12px; }
.tc-badge { display: inline-block; margin-right: 4px; padding: 1px 8px; border: 1px solid var(--line); border-radius: 999px; font-size: 11px; }
.tc-badge.active { color: var(--ok); border-color: currentColor; }
```

- [ ] **Step 5: Run the Playwright tests to verify they pass**

Run (from `website/`): `PLAYWRIGHT_CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" npx playwright test --config ../config/web-control/playwright.config.mjs tests/web-control/tool-calib.spec.ts`
Expected: all tests pass in both `desktop` and `mobile` projects. Then run the whole web-control suite with the same command minus the file argument; the only allowed failures are the two pre-existing `web-control.spec.ts:1032` failures (they also fail on main: `policy_task.yaml` has `arm: l`).

- [ ] **Step 6: Rebuild static assets with the pinned Vite**

Run: `cd website && npm run build:web-control`
Expected: `✓ built`, `git status` shows changes only under `src/driver/realman_web_control/realman_web_control/static/` (new hashed `tool-calib-*.js`/`.css`, updated `tool-calib.html`, possibly a shared chunk). Running the build twice must produce no further diff.

- [ ] **Step 7: Commit**

```bash
git add src/driver/realman_web_control/web/src/tool_calib_guide.ts src/driver/realman_web_control/web/src/tool_calib.ts src/driver/realman_web_control/web/src/tool_calib.css website/tests/web-control/tool-calib.spec.ts src/driver/realman_web_control/realman_web_control/static
git commit -m "feat(web-control): step-by-step guide, save as named tool, tool list and re-test on /tool-calib.html

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Docs

**Files:**
- Modify: `website/docs/development/tool-tcp-calibration.md`
- Modify: `website/docs/development/realman-driver-scaffold.md`

**Interfaces:**
- Consumes: everything above (routes, config keys, behaviour).

- [ ] **Step 1: Update `tool-tcp-calibration.md`**

Replace the whole `## 操作步骤` section (heading through the `> **切换工具会清空当前会话**…` note) with:

```markdown
## 操作步骤

页面顶部的步骤条会根据当前样本自动显示"现在该做什么"，每一步都写明动作、原因和做完的判断标准；点已完成的步骤可以回看说明。

1. **选臂和工具**：选要标定的臂，以及"基于哪个工具"（另存为新工具时，新工具的姿态和负载从它复制）。采样读的是法兰位姿，控制器当前用哪个工具不影响结果。
2. **准备参考尖点**：在工作范围内固定一个尖的参考点（顶针、锥尖），确保不会被碰动。
3. **第一个样本**：用示教器、拖动示教或 :8765 点动，把工具尖端轻轻对准尖点，停稳后点 **采样当前位姿**。
4. **换姿态继续采样**：绕尖点转到明显不同的姿态再对准同一点、再采样；每次至少转 30°，换着绕不同的轴。表格的"与最近姿态差"列显示每个样本和最像的那个样本差多少度，小于 `min_pose_angle_deg`（默认 20°）时标红，页面提示删除重采。
5. **检查结果**：没通过的检查会给出处理办法（排除残差最大的样本、补一个绕新轴的姿态等）。
6. **保存**：选 **覆盖**（写进当前工具）或 **另存为新工具**（见下节）。
7. **复测**：用同一个尖点再采 4 个姿态，页面用刚保存的值算出尖端位置，离散 ≤ `verify_max_spread_mm`（默认 0.5 mm）为通过。不通过时先核对 `flange_pose`（见"硬件核对"），不要直接再标一次。可以跳过。
8. **收尾**：页面列出需要重启才会用新值的服务。

> **切换"基于工具"会清空当前会话**：已采的样本全部清空，重新开始。会话和复测都保存在内存里，重启 web_control 容器后丢失。

## 另存为新工具

在"求解与保存"里选 **另存为新工具** 并输入名字：

- 名字字母开头，只含字母、数字、下划线，最多 9 个字符；不能是 `yes`、`no`、`on`、`off`、`true`、`false`、`null` 这类会被 YAML 读成布尔或空值的词；不能和该臂已有工具、工作坐标系重名。
- 名字同时作为 yaml 键和 `controller_name`，`ros_frame_id` 为 `<臂>/tool/<名字>`；`quaternion_wxyz`、`payload_kg`、`center_of_mass_m` 从"基于工具"复制，负载不同时请手改 yaml。
- 新工具块插在该臂最后一个工具后面，首行注释 `# tool-calib <时间> rms <x.xx> mm n=<N> (from <源工具>)`。
- 保存后驱动立即把新工具写进控制器，**不切换**当前工具。
- 门槛用 `offset_m`（|xyz| ≤ `max_new_tool_offset_m`，默认 0.5 m）代替"与现值差"，因为新工具可能比源工具长很多。

## 切换与设为默认

页面底部的工具列表标出"当前"（控制器正在用的）和"默认"（yaml 的 `default_tool`）：

- **切换为当前工具**：调用 `/<arm>/coordinates/select_tool`，立即生效；驱动重启或断线重连后回到默认工具。切到非默认工具时，运动用 SDK 的 IK（自定义 IK 按默认工具构建，每次会话会核对，不一致就回退）。
- **设为默认**：改写 yaml 的 `default_tool`（同样先备份、sha 校验），再立即切换。自定义 IK、重连后的默认选择在驱动重启后才使用新工具。
- 新工具名要在行为树里使用，需重启行为树启动器；pose6d 和 3D 视图同样只在启动时读工具。
```

In `## 应用门槛`, replace the table and the paragraph under it with:

```markdown
| 项 | 默认 | 用于 | 含义 |
| --- | --- | --- | --- |
| 有效样本数 | ≥ 4 | 覆盖、另存 | 未排除的样本 |
| 残差 RMS | ≤ 1.0 mm | 覆盖、另存 | 贴合精度 |
| 姿态条件数 | ≤ 20 | 覆盖、另存 | 姿态分散度；~10° 约 22（失败）、~30° 约 7（通过）；只绕一个轴转会发散 |
| 与现值差 | ≤ 50 mm | 覆盖 | 防止误操作；换了全新工具时用"另存为新工具" |
| 离法兰距离 | ≤ 0.5 m | 另存 | 防止明显离谱的解 |

阈值在 `config/ros/realman_web_control.yaml` 的 `tool_calibration:` 段（`min_samples`、`max_rms_mm`、`max_condition`、`max_delta_m`、`max_new_tool_offset_m`）。不提供强制应用。
```

In `## 应用之后`, replace the last bullet with:

```markdown
- **以下进程在启动时读取工具值**，要重启才会用新值：`pose6d_perception`、`realman_bt` 行为树启动器（新工具名）、web_control 的 3D 视图模型清单。
```

In the `## 配置` yaml block, add after `max_delta_m: 0.05`:

```yaml
  max_new_tool_offset_m: 0.5    # 另存为新工具时 |xyz| 上限
  min_pose_angle_deg: 20        # 与最近姿态差小于此值时提示重采
  verify_max_spread_mm: 0.5     # 复测通过的尖端离散上限
```

In `## 故障处理`, add rows:

```markdown
| 另存为新工具提示名字已占用 | 该臂已有同名工具或工作坐标系；换一个名字 |
| 另存后 `reload` 提示 identity changed / removed | yaml 里已有工具被改名或删掉了，驱动拒绝运行时加新工具；重启该臂驱动 |
| 复测离散 > 0.5 mm | 保存的值没生效或 FK 没跟上工具切换；按"硬件核对"检查 `flange_pose`，不要直接再标 |
```

In `## 硬件核对`, replace the last paragraph (starting `上面的对比两边用的是同一个 FK…`) with:

```markdown
上面的对比两边用的是同一个 FK 和同一份工具回读，查不出“控制器的 FK 算法库在重载后仍用旧工具”这种情况。页面第 7 步“复测”就是为此设计的：保存后用同一个尖点换 4 个以上姿态复测，尖端位置离散应 < 0.5 mm。如果明显偏大（尤其接近上次的修正量），说明 FK 没跟上工具切换，此时用示教器上的法兰坐标核对 `flange_pose`，确认之前不要做第二次标定。
```

In `## 接口`, append these rows to the table:

```markdown
| POST | `/api/tool-calib/save-as` | `{arm, name, expected_sha}` — 另存为新工具：检查门槛、插入工具块、驱动加载（不切换） |
| POST | `/api/tool-calib/activate` | `{arm, tool}` — 切换为当前工具（`select_tool`） |
| POST | `/api/tool-calib/set-default` | `{arm, tool, expected_sha}` — 改写 `default_tool` 并切换 |
| POST | `/api/tool-calib/verify-sample` | `{arm}` — 复测采样（需先保存过一次） |
| POST | `/api/tool-calib/verify-clear` | `{arm}` — 清空复测样本 |
```

- [ ] **Step 2: Update `realman-driver-scaffold.md`**

In the paragraph starting `运行时可以不重启地更新某个工具：`, replace the sentence `会重新读取 \`realman_coordinates.yaml\`，只替换这一个工具，` with `会重新读取 \`realman_coordinates.yaml\`，只替换这一个工具（也可以是文件里新加的工具：写进控制器、加入内存配置，但不切换；已加载工具被删或改名时拒绝，不比较 \`default_tool\`），`.

- [ ] **Step 3: Build the docs site**

Run: `cd website && npm run build`
Expected: build succeeds with no dead-link errors.

- [ ] **Step 4: Commit**

```bash
git add website/docs/development/tool-tcp-calibration.md website/docs/development/realman-driver-scaffold.md
git commit -m "docs: guided tool calibration, named tools, switching and re-test

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

## Hardware verification (after merge, on SJDrealman — not part of this plan's tasks)

0. Walk the page guide 1→8 once; the re-test spread must be < 0.5 mm.
1. Save a test tool; the teach pendant lists it and the active tool is unchanged.
2. Switch to it; `flange_pose` reports it as `active_tool` with the right xyz; switch back to `tcpgrip`.
3. Set it as default, restart the driver; it is selected at start and verification passes.
4. Record the controller's tool-count limit and its error text in the docs.
