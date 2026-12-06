# 6D 位姿识别行为树叶子 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 study fork 的 6D 位姿识别（采集 → YOLO+SAM2 分割 → WAPR 位姿 → 吸取点筛选 → 选择）移植成 main 上的 ROS action `DetectSuctionTarget`，并提供行为树叶子 `DetectPose6dTarget` 把结果写进黑板。

**Architecture:** 新增 ament_python 包 `src/perception/pose6d_perception`，分三层：
- 纯 Python 模块：从 study 原样拷贝的几何、观测和筛选模块，加上新写的 `config`、`vision`、`ik`、`capture`、`pipeline`，全部能在 Mac 上用 pytest 测；
- 一个薄的 rclpy 节点 `node.py`：订阅话题、查 TF、调 `/solve_ik`，并提供 action server；
- C++ 叶子 `DetectPose6dTargetNode`：异步 action client，挂在 `realman_bt` 的 `perception_nodes` 库里。

**Tech Stack:** ROS 2 Humble、rclpy、rclcpp_action、numpy、OpenCV、msgpack、websockets（只用 `websockets.sync`，≥11）、PyYAML、pytest，C++17 assert 风格测试。

**Spec:** `docs/superpowers/specs/2026-12-03-pose6d-perception-bt-design.md`

## Global Constraints

- 位姿统一在 BASE 系（`<arm>/base_link`），单位 m，四元数顺序 **WXYZ**；端口字符串格式：位姿 `x,y,z,qw,qx,qy,qz`，关节 `a,b,c,d,e,f`（度）。
- 只有驱动调用 SDK：IK 一律走 `/<arm>/solve_ik`，`reference_type=BASE`，`reference_name="base"`。驱动按控制器**当前工具**求解，所以节点必须先确认 `/<arm>/coordinates/state` 的 `current_tool == suction_target.tool_name` 且 `tool_matched == true`，否则返回 `tool_mismatch`。
- result `reason` 只允许以下取值：`ok | no_object | no_candidate | vision_failed | calibration_unavailable | capture_failed | tool_mismatch | ik_unavailable | invalid_goal | canceled`。
- 配置都放在仓库根目录 `config/` 下（`project-config-layout` 技能），包里不放配置。
- 不提交真实标定值、私网 IP 或密钥。`camera_extrinsics.yaml` 只提交 `null` 模板，主机上的实际值靠 `git update-index --skip-worktree` 保留。
- C++ 日志只用 `RCLCPP_*`；新的 C++ 测试文件第一行写 `#undef NDEBUG`；每个 ROS 测试都要设 `ROS_DOMAIN_ID` 和 `ROS_LOCALHOST_ONLY=1`。
- Mac 没有 ROS：纯 Python 测试在 venv 里跑，ROS 部分（msgs、节点、C++ 叶子）在装了 `rm65-humble-rviz:local` 镜像的 Humble 主机上跑（见 Task 0）。
- study 仓库源码统一通过 `git show study/main:<path>` 读取。主仓库里已经有 `refs/remotes/study/main`；如果没有，先执行 `git fetch /Users/miakho/study/realman_pi main:refs/remotes/study/main`。
- 不改 `policy_bridge` 用的 websockets 版本约束（目前是 `>=11.0`），新代码只用 11.0 就有的 `websockets.sync.client.connect(..., open_timeout=, max_size=, compression=None)` 和 `ws.recv(timeout=)`。

## 文件结构

| 文件 | 职责 |
|---|---|
| `src/driver/realman_msgs/action/DetectSuctionTarget.action` | 接口 |
| `src/perception/pose6d_perception/package.xml`、`setup.py`、`setup.cfg`、`resource/pose6d_perception` | 包骨架 |
| `pose6d_perception/frames.py` | ← study `grasp_bridge/geometry.py`（`transform`、`from_pose`、`to_pose`） |
| `pose6d_perception/rgbd.py` | ← study `grasp_bridge/rgbd.py` |
| `pose6d_perception/wire.py` | ← study `grasp_protocol/wire.py` |
| `pose6d_perception/geometry.py`、`observation.py`、`scoring.py`、`path.py`、`suction_collision.py`、`suction_screening.py` | ← study `pose6d/*.py`，只改 import |
| `pose6d_perception/selection.py` | ← study `continuous.py` 的 `select_highest_suction_candidate` 和 `batch_rejection_summary` |
| `pose6d_perception/config.py` | 读取并校验 `pose6d_perception.yaml`、外参、工具、模型 |
| `pose6d_perception/vision.py` | YOLO/SAM2/WAPR 的 WebSocket 客户端和响应校验 |
| `pose6d_perception/ik.py` | 把 `/solve_ik` 适配成 `solve_preferred` 接口 |
| `pose6d_perception/capture.py` | 停稳判定 + 从一组 ROS 消息冻结 RGB-D（纯函数） |
| `pose6d_perception/pipeline.py` | 一次识别的编排和 reason 映射（纯 Python） |
| `pose6d_perception/node.py` | rclpy 节点：订阅、TF、工具状态、IK 客户端、action server |
| `launch/pose6d_perception.launch.py` | 启动文件 |
| `config/ros/pose6d_perception.yaml` | 权威配置 |
| `config/ros/camera_extrinsics.yaml` | 手眼外参模板（全 null） |
| `config/ros/realman_coordinates.yaml` | 给 r 臂加 `tcpsuck` |
| `src/behavior/realman_bt/include/realman_bt/detect_pose6d_target_node.hpp`、`src/detect_pose6d_target_node.cpp`、`test/test_detect_pose6d_target_node.cpp` | BT 叶子 |
| `config/docker/compose.yaml` | `pose6d_perception` 服务（profile `pose6d`） |
| `website/docs/development/pose6d-perception.md` 等 | 文档 |

---

### Task 0: 准备 ROS 测试主机和 Mac venv

**Files:** 无（只搭环境）

- [ ] **Step 1: Mac 上建纯 Python 测试用的 venv**

```bash
python3 -m venv /tmp/pose6d-venv
/tmp/pose6d-venv/bin/pip install -q numpy opencv-python-headless pyyaml msgpack "websockets>=11,<16" pytest
```

- [ ] **Step 2: 找一台有 `rm65-humble-rviz:local` 镜像的主机**

生产主机是 SJDrealman（见 memory `production-host-sjdrealman`）；server5090 正在退役，但如果还在，也可以用。在那台主机上建一个和仓库同形的 scratch 目录：`~/scratch/pose6d/repo`，下面放 `src/`、`third_party/behavior_tree_cpp`、`config/`。用下面的命令同步（必须带 `-c`，不能带 `-t`，原因见 memory `realman-bt-cpp-test-recipe`）：

```bash
rsync -rlc --delete --exclude website --exclude node_modules --exclude 'sensor/OrbbecSDK_ROS2' --exclude 'sensor/realsense' ./ <host>:~/scratch/pose6d/repo/
```

- [ ] **Step 3: 写下容器里的构建命令，之后每个任务都用这一条**

```bash
ssh <host> 'docker run --rm --network none -v ~/scratch/pose6d/repo:/w/repo -w /w rm65-humble-rviz:local bash -lc "source /opt/ros/humble/setup.bash && colcon build --base-paths /w/repo/src/driver/realman_msgs /w/repo/src/perception /w/repo/src/behavior/realman_bt --packages-select realman_msgs pose6d_perception realman_bt --cmake-args -DBUILD_TESTING=ON > /w/build.log 2>&1; tail -5 /w/build.log"' < /dev/null
```

`--network none` 的作用是让测试走不到真实机器人。`realman_bt` 还依赖 `realman_recording_msgs`：镜像里的 `/opt/rm65_ws/install` 已经有了，所以构建前要多 source 一行 `source /opt/rm65_ws/install/setup.bash`，放在 `/opt/ros` 那行之后。之后各任务里写的"在 ROS 主机上构建"都指这一条命令（按需改 `--packages-select`）。

---

### Task 1: `DetectSuctionTarget` action

**Files:**
- Create: `src/driver/realman_msgs/action/DetectSuctionTarget.action`
- Modify: `src/driver/realman_msgs/CMakeLists.txt`（在 `"action/ExecuteTrajectory.action"` 后加一行）

**Interfaces:**
- Produces: `realman_msgs/action/DetectSuctionTarget`（Python `realman_msgs.action.DetectSuctionTarget`，C++ `realman_msgs::action::DetectSuctionTarget`），字段见下。

- [ ] **Step 1: 写 action 文件**

```text
# One 6D pose detection: capture one wrist RGB-D frame, segment, estimate object poses, screen the
# annotated suction regions and pick the highest reachable contact. Nothing moves.
# Poses are in <arm>/base_link, metres, quaternion order w,x,y,z (same as ExecuteMotion).
string arm_id            # l, m or r; must match the configured camera profile's arm
string object_id         # empty = default_object_id in config/ros/pose6d_perception.yaml
float64 timeout_sec      # whole detection budget, > 0
---
# ok | no_object | no_candidate | vision_failed | calibration_unavailable | capture_failed |
# tool_mismatch | ik_unavailable | invalid_goal | canceled
string reason
string message
string observation_id
string instance_id
string suction_grasp_id
float64 score            # WAPR within-group score; a ranking, not a probability
float64[16] t_base_object            # row-major 4x4
float64[3] prepare_position_m        # suction TCP at prepare_distance_m along the outward normal
float64[4] prepare_quaternion_wxyz
float64[6] prepare_joint_degrees     # /solve_ik solution seeded from the capture-time joints
float64[3] contact_position_m        # suction TCP at the contact, contact_offset_m into the surface
float64[4] contact_quaternion_wxyz
float64[6] contact_joint_degrees
int32 candidate_count                # instances with a screened, reachable suction candidate
int32 instance_count                 # segmented instances with enough valid depth
---
string stage             # capture | segment | pose | screen | select
```

- [ ] **Step 2: 在 `src/driver/realman_msgs/CMakeLists.txt` 注册**

在 `"action/ExecuteTrajectory.action"` 下面加一行：

```cmake
  "action/DetectSuctionTarget.action"
```

- [ ] **Step 3: 在 ROS 主机上构建，确认生成了接口**

先同步，再运行 Task 0 的构建命令，`--packages-select realman_msgs`，命令最后追加：

```bash
source /w/install/setup.bash && ros2 interface show realman_msgs/action/DetectSuctionTarget | head -3
```

Expected：输出 `string arm_id` 开头的三行，构建日志里没有 `error`。

- [ ] **Step 4: Commit**

```bash
git add src/driver/realman_msgs/action/DetectSuctionTarget.action src/driver/realman_msgs/CMakeLists.txt
git commit -m "feat(msgs): add DetectSuctionTarget action for 6D pose perception"
```

---

### Task 2: 包骨架 + 从 study 搬纯模块和测试

**Files:**
- Create: `src/perception/pose6d_perception/{package.xml,setup.py,setup.cfg,resource/pose6d_perception}`
- Create: `src/perception/pose6d_perception/pose6d_perception/{__init__,frames,rgbd,wire,geometry,observation,scoring,path,suction_collision,suction_screening,selection}.py`
- Create: `src/perception/pose6d_perception/test/{test_suction_screening,test_suction_collision,test_geometry_and_observation}.py`、`test/data/*`

**Interfaces:**
- Produces（后面各任务会 import 这些）：
  - `frames.transform(T)`、`frames.from_pose(position, quaternion_wxyz) -> 4x4`、`frames.to_pose(T) -> (list[3], list[4] wxyz)`
  - `rgbd.CameraModel`、`rgbd.image_array(msg, depth=False)`、`rgbd.register_depth(depth_m, depth_model, color_model, T_color_depth)`、`rgbd.rectify_color(bgr, model)`、`rgbd.validate_timing(stamps_ns, now_ns, skew_sec=, age_sec=)`
  - `wire.packb`、`wire.unpackb`、`wire.MAX_MESSAGE_BYTES`
  - `geometry.rigid`、`geometry.configured_transform`
  - `observation.ObservationStore`：`freeze(...)`、`set_instances(...)`、`batch_request(oid, object_id=, model_sha256=) -> (generation, request)`、`get(oid)`
  - `suction_screening.classify_wapr_results(results, minimum_within_group)`、`screen_suction_grasps(obs, T_camera_object, annotation, *, motion_config, suction, collision_config, ik_port, T_flange_tcp, joint_reference_degrees, joint_limits_degrees, selection_config, base_frame)`、`validate_suction_selection_config(cfg)`
  - `selection.select_highest_suction_candidate(candidates)`、`selection.batch_rejection_summary(results)`

- [ ] **Step 1: 包骨架**

`src/perception/pose6d_perception/package.xml`：

```xml
<?xml version="1.0"?>
<?xml-model href="http://download.ros.org/schema/package_format3.xsd" schematypens="http://www.w3.org/2001/XMLSchema"?>
<package format="3">
  <name>pose6d_perception</name>
  <version>0.1.0</version>
  <description>Single-frame wrist RGB-D 6D pose detection and suction target selection, served as a ROS action.</description>
  <maintainer email="maintainer@example.com">RealMan maintainers</maintainer>
  <license>BSD-3-Clause</license>

  <buildtool_depend>ament_python</buildtool_depend>

  <exec_depend>ament_index_python</exec_depend>
  <exec_depend>rclpy</exec_depend>
  <exec_depend>realman_msgs</exec_depend>
  <exec_depend>sensor_msgs</exec_depend>
  <exec_depend>std_msgs</exec_depend>
  <exec_depend>tf2_ros</exec_depend>
  <exec_depend>python3-numpy</exec_depend>
  <exec_depend>python3-opencv</exec_depend>
  <exec_depend>python3-yaml</exec_depend>

  <test_depend>python3-pytest</test_depend>

  <export>
    <build_type>ament_python</build_type>
  </export>
</package>
```

`setup.py`：

```python
from glob import glob
from setuptools import find_packages, setup

package_name = "pose6d_perception"

setup(
    name=package_name,
    version="0.1.0",
    packages=find_packages(exclude=["test"]),
    data_files=[
        ("share/ament_index/resource_index/packages", [f"resource/{package_name}"]),
        (f"share/{package_name}", ["package.xml"]),
        (f"share/{package_name}/launch", glob("launch/*.launch.py")),
    ],
    install_requires=["setuptools"],
    # colcon selects its pytest runner from setuptools' required test adapter.
    tests_require=["pytest"],
    zip_safe=True,
    maintainer="RealMan maintainers",
    maintainer_email="maintainer@example.com",
    description="Single-frame wrist RGB-D 6D pose detection served as a ROS action.",
    license="BSD-3-Clause",
    entry_points={"console_scripts": [
        "pose6d_perception_node = pose6d_perception.node:main",
    ]},
)
```

`setup.cfg`：

```ini
[develop]
script_dir=$base/lib/pose6d_perception
[install]
install_scripts=$base/lib/pose6d_perception
```

`resource/pose6d_perception` 建成空文件。`pose6d_perception/__init__.py` 里只写一行 docstring：`"""6D pose perception for the RealMan behavior tree."""`。

- [ ] **Step 2: 从 study 拷贝模块并改 import**

在仓库根目录执行（`P` 是包目录）：

```bash
P=src/perception/pose6d_perception/pose6d_perception
git show study/main:src/grasp/grasp_bridge/grasp_bridge/geometry.py > $P/frames.py
git show study/main:src/grasp/grasp_bridge/grasp_bridge/rgbd.py > $P/rgbd.py
git show study/main:src/grasp/grasp_protocol/wire.py > $P/wire.py
for m in geometry observation scoring path suction_collision suction_screening; do
  git show study/main:src/pose6d/pose6d/$m.py > $P/$m.py
done
sed -i '' 's/^from grasp_bridge\.geometry import/from .frames import/' $P/path.py $P/rgbd.py
grep -n "^from \|^import " $P/*.py | grep -v -E "from \.|import (math|json|time|uuid|threading|itertools|hashlib|os|struct)$|import numpy|import cv2|import msgpack|from dataclasses|from pathlib|import yaml"
```

最后一条 grep 应该没有输出。如果有，说明某个 import 还指向 `grasp_bridge` 或 `pose6d`，要改成同包的相对 import（`from .frames import ...`）。`frames.py` 里 `restricted_waypoints`、`adjust_geometry_response` 这类夹爪函数留着不用，不删，方便以后和 study 做 diff。

- [ ] **Step 3: 写 `selection.py`**

`selection.py` 用 study `continuous.py` 第 42–131 行（`batch_rejection_summary` 和 `select_highest_suction_candidate`）。先把源码打印出来看：

```bash
git show study/main:src/pose6d/pose6d/continuous.py | sed -n '1,7p;42,131p'
```

然后新建 `$P/selection.py`：开头放模块 docstring `"""Pick the suction target from screened WAPR batch results (no cooldown, no agitation)."""` 和 `import math`，再把上面两个函数**原样**粘进去。第 1–7 行只用来确认它们依赖哪些 import，`from .geometry import rigid` 只有冷却类在用，不要带过来。粘完跑一下：

```bash
/tmp/pose6d-venv/bin/python -c "import ast,sys; ast.parse(open('$P/selection.py').read())"
```

- [ ] **Step 4: 拷贝测试**

```bash
T=src/perception/pose6d_perception/test
mkdir -p $T/data
git show study/main:src/pose6d/tests/data/README.md > $T/data/README.md
git show study/main:src/pose6d/tests/data/suction_contact_depth_offsets.npz > $T/data/suction_contact_depth_offsets.npz
git show study/main:src/pose6d/tests/test_suction_screening.py > $T/test_suction_screening.py
git show study/main:src/pose6d/tests/test_suction_collision.py > $T/test_suction_collision.py
sed -i '' 's/from pose6d\./from pose6d_perception./; s/from grasp_bridge\.geometry import/from pose6d_perception.frames import/' $T/test_suction_screening.py $T/test_suction_collision.py
```

`test_geometry_and_observation.py` 从 study 的 `test_pose6d.py` 里按函数名抽测试。下面的脚本会把列出的顶层测试连同它们调用的同文件 helper 一起抽出来：

```bash
git show study/main:src/pose6d/tests/test_pose6d.py > /tmp/test_pose6d_src.py
/tmp/pose6d-venv/bin/python - <<'EOF'
import ast
src = open("/tmp/test_pose6d_src.py").read()
tree = ast.parse(src)
wanted = {"test_contact_transform_and_signed_distance", "test_configured_transform_accepts_xyz_rpy_mapping",
          "test_prepare_score_measures_directed_angle_to_vertical_down",
          "test_prepare_assessment_keeps_angle_and_checks_workspace_envelope", "test_reject_invalid_geometry",
          "test_observation_freezes_data_and_rejects_stale_result",
          "test_wapr_batch_request_accepts_one_valid_segmented_instance",
          "test_wapr_batch_omits_segment_masks_with_insufficient_valid_depth",
          "test_observation_store_clear_invalidates_cached_instances",
          "test_instance_cache_rejects_non_binary_wrong_size_and_unbounded_masks",
          "test_suction_workspace_checks_body_and_tcp"}
defs = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
keep, todo = set(), list(wanted)
while todo:
    name = todo.pop()
    if name in keep or name not in defs:
        continue
    keep.add(name)
    todo += [n.id for n in ast.walk(defs[name]) if isinstance(n, ast.Name) and n.id in defs]
missing = wanted - keep
assert not missing, missing
header = ("import numpy as np\nimport pytest\n\n"
          "from pose6d_perception.frames import from_pose\n"
          "from pose6d_perception.geometry import angle_to_vertical_down_degrees, configured_transform, rigid, suction_pose, tcp_target\n"
          "from pose6d_perception.observation import ObservationStore\n"
          "from pose6d_perception.path import screen_workspace\n"
          "from pose6d_perception.scoring import assess_prepare_pose\n\n\n")
lines = src.splitlines()


def segment(node):
    start = (node.decorator_list[0].lineno if node.decorator_list else node.lineno) - 1
    return "\n".join(lines[start:node.end_lineno])


body = "\n\n\n".join(segment(n) for n in tree.body
                     if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in keep)
open("src/perception/pose6d_perception/test/test_geometry_and_observation.py", "w").write(header + body + "\n")
print(sorted(keep))
EOF
```

- [ ] **Step 5: 跑测试**

```bash
cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test
```

Expected：全部 PASS。可能遇到的问题和处理：
- 某个抽出来的测试用到了 `MotionController`、`JogSession` 或 `validate_config`（属于运动模块，不在本次范围）：把这个测试从 `wanted` 里删掉，重新执行 Step 4 的脚本，并在提交信息里写明删了哪个。
- 出现 `NameError`：可能是 header 少了 import，也可能是测试用到了脚本没抽的模块级常量（`X = ...` 这种赋值）。前者补 import；后者从 `/tmp/test_pose6d_src.py` 里找到对应的赋值，粘到 header 后面。

- [ ] **Step 6: Commit**

```bash
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): port pure 6D pose geometry, observation and suction screening from the study fork"
```

---

### Task 3: 配置文件 + `config.py`

**Files:**
- Create: `config/ros/pose6d_perception.yaml`、`config/ros/camera_extrinsics.yaml`
- Modify: `config/ros/realman_coordinates.yaml`（在 `robots.r.tools` 下加 `tcpsuck`）
- Create: `src/perception/pose6d_perception/pose6d_perception/config.py`
- Test: `src/perception/pose6d_perception/test/test_config.py`

**Interfaces:**
- Produces：
  - `config.default_config_root() -> Path`
  - `config.read_yaml(path) -> dict`（会深合并同名 `.local.yaml`）
  - `config.load_settings(root: Path, model_root: Path | None = None) -> Settings`
  - `Settings` 是 frozen dataclass，字段有：`raw: dict`、`profile: dict`（选中的相机 profile，另外带 `name` 键）、`calibration: dict`、`calibration_problem: str | None`、`T_flange_color: np.ndarray | None`、`models: dict[str, dict]`（每项含 `model_sha256: str`、`annotation: dict | None`、`suction_enabled: bool`）、`default_object_id: str`、`tool_name: str`、`T_flange_tcp: np.ndarray`、`selection: dict`、`joint_limits_degrees: tuple[list[float], list[float]]`

- [ ] **Step 1: 写失败测试 `test/test_config.py`**

```python
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
import yaml

from pose6d_perception.config import load_settings, read_yaml

REPO_CONFIG = Path(__file__).resolve().parents[4] / "config"


def write_models(root: Path):
    mesh_dir = root / "eu_plug"
    mesh_dir.mkdir(parents=True)
    (mesh_dir / "mesh.obj").write_bytes(b"v 0 0 0\n")
    (mesh_dir / "grasps.json").write_text(json.dumps({
        "object_id": "eu_plug", "normal_convention": "outward_surface",
        "grasps": [{"grasp_id": "top", "status": "reliable", "contact_region": {
            "center_obj": [0, 0, .01], "normal_obj": [0, 0, 1], "tangent_ref_obj": [1, 0, 0], "radius_m": .004}}]}))
    return hashlib.sha256(b"v 0 0 0\n").hexdigest()


def config_tree(tmp_path, *, calibration=None, mutate=None):
    root = tmp_path / "config"
    (root / "ros").mkdir(parents=True)
    for name in ("pose6d_perception.yaml", "realman_coordinates.yaml"):
        (root / "ros" / name).write_text((REPO_CONFIG / "ros" / name).read_text())
    extrinsics = yaml.safe_load((REPO_CONFIG / "ros/camera_extrinsics.yaml").read_text())
    if calibration:
        extrinsics["calibrations"]["right_wrist"].update(calibration)
    (root / "ros/camera_extrinsics.yaml").write_text(yaml.safe_dump(extrinsics))
    settings = yaml.safe_load((root / "ros/pose6d_perception.yaml").read_text())
    settings["models"] = {"eu_plug": {"label": "plug", "mesh_dir": "eu_plug", "mesh_file": "mesh.obj",
                                      "annotation_file": "grasps.json", "suction_enabled": True}}
    settings["default_object_id"] = "eu_plug"
    if mutate:
        mutate(settings)
    (root / "ros/pose6d_perception.yaml").write_text(yaml.safe_dump(settings))
    models = tmp_path / "models"
    digest = write_models(models)
    return root, models, digest


def test_repo_config_has_the_documented_sections():
    settings = read_yaml(REPO_CONFIG / "ros/pose6d_perception.yaml")
    for key in ("default_profile", "profiles", "capture", "vision", "wapr_reliability", "suction_selection",
                "suction_collision", "suction", "suction_target", "ik", "models", "default_object_id"):
        assert key in settings, key
    tools = read_yaml(REPO_CONFIG / "ros/realman_coordinates.yaml")["robots"]["r"]["tools"]
    assert "tcpsuck" in tools


def test_loads_models_profile_and_tool(tmp_path):
    root, models, digest = config_tree(tmp_path)
    settings = load_settings(root, model_root=models)
    assert settings.profile["name"] == "right_wrist" and settings.profile["arm"] == "r"
    assert settings.models["eu_plug"]["model_sha256"] == digest
    assert settings.models["eu_plug"]["annotation"]["grasps"][0]["grasp_id"] == "top"
    assert settings.tool_name == "tcpsuck"
    assert settings.T_flange_tcp.shape == (4, 4)
    minimum, maximum = settings.joint_limits_degrees
    assert len(minimum) == len(maximum) == 6 and all(a < b for a, b in zip(minimum, maximum))


def test_null_extrinsics_load_but_report_the_problem(tmp_path):
    root, models, _ = config_tree(tmp_path)
    settings = load_settings(root, model_root=models)
    assert settings.T_flange_color is None
    assert "calibration_id" in settings.calibration_problem


def test_complete_extrinsics_are_accepted(tmp_path):
    root, models, _ = config_tree(tmp_path, calibration={
        "calibration_id": "cal-1", "intrinsics_sha256": "abc", "result_file": "x.json",
        "T_flange_color": np.eye(4).tolist()})
    settings = load_settings(root, model_root=models)
    assert settings.calibration_problem is None
    assert np.allclose(settings.T_flange_color, np.eye(4))


@pytest.mark.parametrize("mutate, message", [
    (lambda s: s.update(default_object_id="missing"), "default_object_id"),
    (lambda s: s["suction_target"].update(tool_name="nope"), "tool"),
    (lambda s: s["ik"].update(joint_limits_degrees=[[0] * 6, [0] * 6]), "joint_limits_degrees"),
    (lambda s: s["vision"].update(max_detections=0), "max_detections"),
])
def test_invalid_settings_are_rejected(tmp_path, mutate, message):
    root, models, _ = config_tree(tmp_path, mutate=mutate)
    with pytest.raises(ValueError, match=message):
        load_settings(root, model_root=models)


def test_annotation_identity_must_match(tmp_path):
    root, models, _ = config_tree(tmp_path)
    (models / "eu_plug/grasps.json").write_text(json.dumps({"object_id": "other", "normal_convention": "outward_surface"}))
    with pytest.raises(ValueError, match="annotation"):
        load_settings(root, model_root=models)
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test/test_config.py`
Expected：FAIL，报 `ModuleNotFoundError: pose6d_perception.config` 或缺少 yaml 文件。

- [ ] **Step 3: 写 `config/ros/camera_extrinsics.yaml`**

```yaml
# Wrist hand-eye results used by pose6d_perception. T_flange_color maps the colour optical frame to
# the flange frame (row-major 4x4, metres). This tracked file is a template: every value is null.
# A robot host writes its own calibrated values here and keeps them with
#   git update-index --skip-worktree config/ros/camera_extrinsics.yaml
# Never commit real calibration values. intrinsics_sha256 is the CameraInfo fingerprint the
# calibration was solved with (pose6d_perception.rgbd camera identity); a mismatch blocks capture.
version: 1
calibrations:
  right_wrist:
    calibration_id: null
    camera_serial: null
    mount_id: right_wrist_1
    flange_frame: r/link_6
    color_frame: camera_right_color_optical_frame
    intrinsics_sha256: null
    result_file: null
    T_flange_color: null
  left_wrist:
    calibration_id: null
    camera_serial: null
    mount_id: left_wrist_1
    flange_frame: l/link_6
    color_frame: camera_left_color_optical_frame
    intrinsics_sha256: null
    result_file: null
    T_flange_color: null
```

- [ ] **Step 4: 在 `config/ros/realman_coordinates.yaml` 的 `robots.r.tools` 里加 `tcpsuck`**

先看清现有 `r` 臂的 `tcpgrip` 条目（`grep -n "^  r:" -A30 config/ros/realman_coordinates.yaml`）。把下面这段放在 `tcpgrip` 后面，和它同一级缩进；`default_tool` 不改，仍是 `tcpgrip`：

```yaml
      tcpsuck:
        # Suction-cup contact centre for 6D pose suction (pose6d_perception). Values copied from the
        # study fork's measured install; re-measure on this robot before any motion uses them.
        controller_name: tcpsuck
        ros_frame_id: r/tool/tcpsuck
        pose:
          xyz_m: [0.0, 0.0, 0.140]
          quaternion_wxyz: [0.70710678, 0.0, 0.0, 0.70710678]
        payload_kg: 0.10
        center_of_mass_m: [0.0, 0.0, 0.060]
```

然后跑现有的坐标配置测试，确认新条目不会破坏校验：

```bash
grep -rln "realman_coordinates.yaml" src/*/*/test src/behavior/*/test | head
```

对列出来的每个 pytest 文件，在 ROS 主机上用 `colcon test --packages-select <pkg>` 跑一遍，等到 Task 8 一起跑也行。

- [ ] **Step 5: 写 `config/ros/pose6d_perception.yaml`**

```yaml
# 6D pose perception (DetectSuctionTarget action, BT leaf DetectPose6dTarget).
# Units: metres, radians unless the key says _deg / _degrees, seconds.
version: 1
default_profile: right_wrist

# Wrist RGB-D profiles. Topics/frames must match config/ros/cameras_ros2.yaml; NOTE the wrist cameras
# currently run colour-only (wrist_cameras.mode: color), so depth topics stay silent until depth is
# enabled on site and capture returns capture_failed (missing depth).
profiles:
  right_wrist:
    arm: r
    base_frame: r/base_link
    flange_frame: r/link_6
    color_topic: /camera_right/color/image_raw
    color_info_topic: /camera_right/color/camera_info
    depth_topic: /camera_right/depth/image_raw
    depth_info_topic: /camera_right/depth/camera_info
    color_frame: camera_right_color_optical_frame
    depth_frame: camera_right_depth_optical_frame
    joint_topic: /r/joint_states
    calibration: right_wrist        # key in config/ros/camera_extrinsics.yaml
  left_wrist:
    arm: l
    base_frame: l/base_link
    flange_frame: l/link_6
    color_topic: /camera_left/color/image_raw
    color_info_topic: /camera_left/color/camera_info
    depth_topic: /camera_left/depth/image_raw
    depth_info_topic: /camera_left/depth/camera_info
    color_frame: camera_left_color_optical_frame
    depth_frame: camera_left_depth_optical_frame
    joint_topic: /l/joint_states
    calibration: left_wrist

# Frozen-frame admission (same meaning as the study grasp bridge).
capture:
  capture_timeout_sec: 5.0
  maximum_pair_skew_sec: 0.02          # colour/depth/CameraInfo stamps
  maximum_capture_age_sec: 0.75
  settle_sec: 0.5                      # joints must be still this long
  maximum_joint_velocity_rad_sec: 0.01
  maximum_joint_state_age_sec: 0.25

# Local GPU WebSocket services from the FoundationPose/WAPR and realman_pose_vision repositories.
# They are not part of this repository; the hashes are the model files those services advertise.
vision:
  pose_ws_uri: ws://127.0.0.1:8092
  yolo_ws_uri: ws://127.0.0.1:8093
  sam2_ws_uri: ws://127.0.0.1:8094
  connect_timeout_sec: 5.0
  pose_timeout_sec: 90.0
  yolo_timeout_sec: 45.0
  sam2_timeout_sec: 90.0
  yolo_model_sha256: fcc66bc2fa3fb605948704f26535ed6b9fe15cb13286496209b39dd075eac9ef
  sam2_model_sha256: 7402e0d864fa82708a20fbd15bc84245c2f26dff0eb43a4b5b93452deb34be69
  confidence_threshold: 0.5
  max_detections: 16                   # 1..16
  max_image_pixels: 1000000
  max_mask_bytes: 16777216

wapr_reliability:
  minimum_within_group: 10.0           # below this a pose is not used for suction

suction_selection:
  maximum_down_angle_deg: 40.0
  joint_travel_weights: [0.001, 0.001, 0.001, 0.001, 0.001, 1.0]

# Depth corridor along the outward normal, checked on the frozen frame only (no arm links).
suction_collision:
  start_distance_m: 0.01
  end_distance_m: 0.100
  depth_tolerance_m: 0.002
  minimum_cluster_pixels: 3
  minimum_observed_fraction: 0.8
  maximum_roi_pixels: 100000

suction:
  cup_diameter_m: 0.010
  body_radius_m: 0.005
  body_length_m: 0.010

# Target geometry handed to the screening functions (their motion_config).
suction_target:
  tool_name: tcpsuck                   # must be the controller's active tool for /solve_ik
  T_contact_tcp:
    xyz_m: [0, 0, 0]                   # controller TCP is the suction contact centre
    rpy_rad: [0, 0, 0]
  prepare_distance_m: 0.04
  contact_offset_m: 0.005              # contact target goes this far into the estimated surface
  workspace_m: [[-0.498187, -0.252385, -0.15], [0.167103, 0.213348, 0.359098]]  # study fork values; re-measure
  collision_margin_m: 0.003
  cartesian_sample_step_m: 0.005
  angular_sample_step_rad: 0.05

ik:
  service_timeout_sec: 2.0
  # RM65 joint ranges in degrees [[min x6], [max x6]]; keep within the controller soft limits.
  joint_limits_degrees: [[-178, -130, -135, -178, -128, -360], [178, 130, 135, 178, 128, 360]]

# Meshes and suction annotations live outside the repository, under POSE6D_MODEL_ROOT
# (default /models in the container). mesh_dir is relative to that root.
default_object_id: eu_plug_1124
models:
  eu_plug_1124:
    label: 欧规插头 1124
    mesh_dir: eu_plug_1124
    mesh_file: eu-plug-1124mtl.obj
    annotation_file: eu-plug-1124mtl_grasps.json
    annotation_object_id: eu-plug-1124mtl
    suction_enabled: true
```

- [ ] **Step 6: 写 `config.py`**

```python
"""Load config/ros/pose6d_perception.yaml and everything it points at, and fail fast on bad values."""

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path

import numpy as np
import yaml

from .frames import from_pose, transform
from .suction_screening import validate_suction_selection_config

CALIBRATION_KEYS = ("calibration_id", "intrinsics_sha256", "T_flange_color")


def default_config_root() -> Path:
    if os.environ.get("REALMAN_CONFIG_ROOT"):
        return Path(os.environ["REALMAN_CONFIG_ROOT"])
    source = Path(__file__).resolve().parents[4] / "config"
    if source.is_dir():
        return source
    from ament_index_python.packages import get_package_share_directory
    return Path(get_package_share_directory("pose6d_perception")) / "config"


def _merge(base, override):
    result = dict(base)
    for key, value in override.items():
        result[key] = _merge(result[key], value) if isinstance(value, dict) and isinstance(result.get(key), dict) else value
    return result


def read_yaml(path) -> dict:
    path = Path(path)
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected mapping: {path}")
    local = path.with_suffix(".local.yaml")
    if local.is_file():
        override = yaml.safe_load(local.read_text(encoding="utf-8")) or {}
        if not isinstance(override, dict):
            raise ValueError(f"expected mapping: {local}")
        value = _merge(value, override)
    return value


@dataclass(frozen=True)
class Settings:
    raw: dict
    profile: dict
    calibration: dict
    calibration_problem: str | None
    T_flange_color: np.ndarray | None
    models: dict
    default_object_id: str
    tool_name: str
    T_flange_tcp: np.ndarray
    selection: dict
    joint_limits_degrees: tuple


def _positive(section: dict, key: str, name: str) -> float:
    value = section.get(key)
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name}.{key} must be a positive finite number")
    return float(value)


def _calibration(profile: dict, extrinsics: dict):
    calibration = dict(extrinsics.get("calibrations", {}).get(profile["calibration"]) or {})
    missing = [key for key in CALIBRATION_KEYS if not calibration.get(key)]
    if missing:
        return calibration, f"hand-eye calibration {profile['calibration']} is incomplete: missing {', '.join(missing)}", None
    for key in ("flange_frame", "color_frame"):
        if calibration.get(key) != profile[f"{key}"]:
            return calibration, f"hand-eye calibration {key} {calibration.get(key)} != profile {profile[key]}", None
    try:
        return calibration, None, transform(calibration["T_flange_color"])
    except (TypeError, ValueError) as error:
        return calibration, f"hand-eye T_flange_color is invalid: {error}", None


def _models(raw: dict, model_root: Path) -> dict:
    configured = raw.get("models")
    if not isinstance(configured, dict) or not configured:
        raise ValueError("models must be a non-empty mapping")
    models = {}
    for object_id, spec in configured.items():
        if not isinstance(spec, dict) or not isinstance(spec.get("mesh_dir"), str) or not isinstance(spec.get("mesh_file"), str):
            raise ValueError(f"model {object_id} needs mesh_dir and mesh_file")
        mesh_dir = model_root / spec["mesh_dir"]
        mesh_path = mesh_dir / spec["mesh_file"]
        if not mesh_path.is_file():
            raise ValueError(f"mesh for {object_id} does not exist: {mesh_path}")
        annotation = None
        if spec.get("annotation_file"):
            annotation = json.loads((mesh_dir / spec["annotation_file"]).read_text(encoding="utf-8"))
            if (annotation.get("object_id") != spec.get("annotation_object_id", object_id)
                    or annotation.get("normal_convention") != "outward_surface"):
                raise ValueError(f"suction annotation identity or normal convention mismatch for {object_id}")
        models[object_id] = {"label": spec.get("label", object_id), "annotation": annotation,
                             "suction_enabled": spec.get("suction_enabled", True) is True,
                             "model_sha256": hashlib.sha256(mesh_path.read_bytes()).hexdigest()}
    return models


def load_settings(root: Path, model_root: Path | None = None) -> Settings:
    root = Path(root)
    raw = read_yaml(root / "ros/pose6d_perception.yaml")
    model_root = Path(model_root or os.environ.get("POSE6D_MODEL_ROOT", "/models"))

    name = raw.get("default_profile")
    profile = dict((raw.get("profiles") or {}).get(name) or {})
    if not profile:
        raise ValueError(f"default_profile {name} is not in profiles")
    if profile.get("arm") not in ("l", "m", "r"):
        raise ValueError("profile arm must be l, m or r")
    for key in ("base_frame", "flange_frame", "color_topic", "color_info_topic", "depth_topic",
                "depth_info_topic", "color_frame", "depth_frame", "joint_topic", "calibration"):
        if not isinstance(profile.get(key), str) or not profile[key]:
            raise ValueError(f"profile {name} missing {key}")
    profile["name"] = name

    for key in ("capture_timeout_sec", "maximum_pair_skew_sec", "maximum_capture_age_sec", "settle_sec",
                "maximum_joint_velocity_rad_sec", "maximum_joint_state_age_sec"):
        _positive(raw.get("capture", {}), key, "capture")
    vision = raw.get("vision", {})
    for key in ("connect_timeout_sec", "pose_timeout_sec", "yolo_timeout_sec", "sam2_timeout_sec"):
        _positive(vision, key, "vision")
    if type(vision.get("max_detections")) is not int or not 1 <= vision["max_detections"] <= 16:
        raise ValueError("vision.max_detections must be an integer from 1 through 16")
    for key in ("pose_ws_uri", "yolo_ws_uri", "sam2_ws_uri", "yolo_model_sha256", "sam2_model_sha256"):
        if not isinstance(vision.get(key), str) or not vision[key]:
            raise ValueError(f"vision.{key} is required")
    minimum_within_group = raw.get("wapr_reliability", {}).get("minimum_within_group")
    if type(minimum_within_group) not in (int, float) or not math.isfinite(minimum_within_group) or minimum_within_group < 0:
        raise ValueError("wapr_reliability.minimum_within_group must be finite and non-negative")
    _positive(raw.get("ik", {}), "service_timeout_sec", "ik")
    limits = np.asarray(raw.get("ik", {}).get("joint_limits_degrees"), dtype=np.float64)
    if limits.shape != (2, 6) or not np.isfinite(limits).all() or np.any(limits[0] >= limits[1]):
        raise ValueError("ik.joint_limits_degrees must be [[min x6], [max x6]] with min < max")

    target = raw.get("suction_target", {})
    coordinates = read_yaml(root / "ros/realman_coordinates.yaml")["robots"][profile["arm"]]
    tool_name = target.get("tool_name")
    if tool_name not in coordinates.get("tools", {}):
        raise ValueError(f"suction_target.tool_name {tool_name} is not a registered tool of arm {profile['arm']}")
    tool_pose = coordinates["tools"][tool_name]["pose"]

    calibration, problem, T_flange_color = _calibration(profile, read_yaml(root / "ros/camera_extrinsics.yaml"))
    models = _models(raw, model_root)
    if raw.get("default_object_id") not in models:
        raise ValueError("default_object_id must name a configured model")
    return Settings(raw=raw, profile=profile, calibration=calibration, calibration_problem=problem,
                    T_flange_color=T_flange_color, models=models, default_object_id=raw["default_object_id"],
                    tool_name=tool_name, T_flange_tcp=from_pose(tool_pose["xyz_m"], tool_pose["quaternion_wxyz"]),
                    selection=validate_suction_selection_config(raw.get("suction_selection", {})),
                    joint_limits_degrees=(limits[0].tolist(), limits[1].tolist()))
```

- [ ] **Step 7: 跑测试**

Run: `cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test/test_config.py`
Expected：8 passed（参数化的那个测试算 4 项）。

- [ ] **Step 8: Commit**

```bash
git add config/ros/pose6d_perception.yaml config/ros/camera_extrinsics.yaml config/ros/realman_coordinates.yaml src/perception/pose6d_perception
git commit -m "feat(pose6d): add perception config, extrinsics template and tcpsuck tool"
```

---

### Task 4: 视觉服务客户端 `vision.py`

**Files:**
- Create: `src/perception/pose6d_perception/pose6d_perception/vision.py`
- Test: `src/perception/pose6d_perception/test/test_vision.py`

**Interfaces:**
- Consumes：`wire.packb/unpackb/MAX_MESSAGE_BYTES`，以及 `Settings.raw["vision"]`。
- Produces：
  - `class VisionError(RuntimeError)`
  - `class VisionClient(vision: dict)`
  - `VisionClient.detect_and_segment(observation_id: str, rgb: np.ndarray) -> dict[str, dict]`：返回 `{instance_id: {"status": "ok"|"error", "mask": np.ndarray|None, "detection_id", "class_name", "confidence", "bbox", "message"}}`，其中 `instance_id = f"{observation_id}:{detection_id}"`
  - `VisionClient.batch_register(request: dict, object_id: str, model_sha256: str) -> list[dict]`：返回 WAPR 的 `results` 列表，每项至少有 `instance_id`、`status`，`status == "ok"` 时还有 `within_group`、`score`、`pose_camera_object`

- [ ] **Step 1: 写失败测试 `test/test_vision.py`**

```python
import threading

import numpy as np
import pytest
from websockets.sync.server import serve

from pose6d_perception.vision import VisionClient, VisionError
from pose6d_perception.wire import MAX_MESSAGE_BYTES, packb, unpackb

YOLO_HASH, SAM_HASH, POSE_HASH = "y" * 64, "s" * 64, "p" * 64


class FakeService:
    """A one-port WebSocket service: hello, then answer each request with handler(request)."""

    def __init__(self, hello, handler):
        self.requests = []

        def run(ws):
            ws.send(packb(hello))
            request = unpackb(ws.recv())
            self.requests.append(request)
            ws.send(packb(handler(request)))

        self.server = serve(run, "127.0.0.1", 0, max_size=MAX_MESSAGE_BYTES, compression=None)
        self.uri = f"ws://127.0.0.1:{self.server.socket.getsockname()[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


def settings(yolo, sam, pose):
    return {"pose_ws_uri": pose.uri if pose else "ws://127.0.0.1:9", "yolo_ws_uri": yolo.uri,
            "sam2_ws_uri": sam.uri if sam else "ws://127.0.0.1:9", "connect_timeout_sec": 2.0,
            "pose_timeout_sec": 2.0, "yolo_timeout_sec": 2.0, "sam2_timeout_sec": 2.0,
            "yolo_model_sha256": YOLO_HASH, "sam2_model_sha256": SAM_HASH, "confidence_threshold": .5,
            "max_detections": 4, "max_image_pixels": 1_000_000, "max_mask_bytes": 1 << 24}


def yolo_ok(request):
    return {"type": "result", "request_id": request["request_id"], "observation_id": request["observation_id"],
            "model_sha256": YOLO_HASH, "image_size": [8, 6],
            "detections": [{"detection_id": "0", "class_name": "plug", "confidence": .9, "bbox": [1, 1, 5, 5]}]}


def sam_ok(request):
    mask = np.zeros((6, 8), np.uint8)
    mask[1:5, 1:5] = 1
    return {"type": "result", "request_id": request["request_id"], "observation_id": request["observation_id"],
            "model_sha256": SAM_HASH, "image_size": [8, 6],
            "results": [{"detection_id": "0", "status": "ok", "mask": mask}]}


@pytest.fixture
def rgb():
    return np.zeros((6, 8, 3), np.uint8)


def test_detect_and_segment_returns_binary_masks_per_instance(rgb):
    yolo = FakeService({"type": "hello", "version": 1, "ready": True, "service": "pose6d_yolo",
                        "model_sha256": YOLO_HASH}, yolo_ok)
    sam = FakeService({"type": "hello", "version": 1, "ready": True, "service": "pose6d_sam2",
                       "model_sha256": SAM_HASH}, sam_ok)
    try:
        instances = VisionClient(settings(yolo, sam, None)).detect_and_segment("obs1", rgb)
    finally:
        yolo.close(), sam.close()
    assert list(instances) == ["obs1:0"]
    assert instances["obs1:0"]["status"] == "ok" and instances["obs1:0"]["mask"].sum() == 16
    assert yolo.requests[0]["max_detections"] == 4


def test_no_detections_skips_sam(rgb):
    yolo = FakeService({"type": "hello", "version": 1, "ready": True, "service": "pose6d_yolo",
                        "model_sha256": YOLO_HASH}, lambda r: {**yolo_ok(r), "detections": []})
    try:
        assert VisionClient(settings(yolo, None, None)).detect_and_segment("obs1", rgb) == {}
    finally:
        yolo.close()


@pytest.mark.parametrize("hello, handler, message", [
    ({"type": "hello", "version": 1, "ready": True, "service": "pose6d_yolo", "model_sha256": "x" * 64},
     yolo_ok, "identity or readiness"),
    ({"type": "hello", "version": 1, "ready": False, "service": "pose6d_yolo", "model_sha256": YOLO_HASH},
     yolo_ok, "identity or readiness"),
    ({"type": "hello", "version": 1, "ready": True, "service": "pose6d_yolo", "model_sha256": YOLO_HASH},
     lambda r: {**yolo_ok(r), "request_id": "other"}, "response identity"),
    ({"type": "hello", "version": 1, "ready": True, "service": "pose6d_yolo", "model_sha256": YOLO_HASH},
     lambda r: {**yolo_ok(r), "image_size": [4, 4]}, "image dimensions"),
])
def test_yolo_identity_and_shape_are_checked(rgb, hello, handler, message):
    yolo = FakeService(hello, handler)
    try:
        with pytest.raises(VisionError, match=message):
            VisionClient(settings(yolo, None, None)).detect_and_segment("obs1", rgb)
    finally:
        yolo.close()


def test_unreachable_service_is_a_vision_error(rgb):
    client = VisionClient({**settings(type("S", (), {"uri": "ws://127.0.0.1:9"}), None, None), "connect_timeout_sec": .5})
    with pytest.raises(VisionError):
        client.detect_and_segment("obs1", rgb)


def test_batch_register_checks_backend_and_model():
    pose = FakeService({"type": "hello", "ready": True, "algorithms": ["wapr"],
                        "models": {"plug": {"model_sha256": POSE_HASH}}},
                       lambda r: {"type": "batch_result", "results": [
                           {"instance_id": "obs1:0", "status": "ok", "within_group": 12.0, "score": 3.0,
                            "pose_camera_object": np.eye(4).tolist()}]})
    try:
        results = VisionClient(settings(type("S", (), {"uri": ""}), None, pose)).batch_register(
            {"request_id": "r", "observation_id": "obs1"}, "plug", POSE_HASH)
        assert results[0]["within_group"] == 12.0
        with pytest.raises(VisionError, match="model identity"):
            VisionClient(settings(type("S", (), {"uri": ""}), None, pose)).batch_register(
                {"request_id": "r", "observation_id": "obs1"}, "plug", "q" * 64)
    finally:
        pose.close()
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test/test_vision.py`
Expected：FAIL，`ModuleNotFoundError: pose6d_perception.vision`

- [ ] **Step 3: 写 `vision.py`**

```python
"""Blocking WebSocket clients for the YOLO, SAM2 and WAPR services (one request per connection)."""

import os
import hashlib

import numpy as np

from .wire import MAX_MESSAGE_BYTES, packb, unpackb


class VisionError(RuntimeError):
    """A vision service was unreachable, not ready, or answered something we cannot trust."""


def _request_id() -> str:
    return hashlib.sha256(os.urandom(32)).hexdigest()


class VisionClient:
    def __init__(self, vision: dict):
        self.settings = vision

    def _exchange(self, uri, check_hello, request, timeout_sec):
        from websockets.sync.client import connect

        connect_timeout = self.settings["connect_timeout_sec"]
        try:
            with connect(uri, open_timeout=connect_timeout, max_size=MAX_MESSAGE_BYTES, compression=None) as ws:
                check_hello(unpackb(ws.recv(timeout=connect_timeout)))
                ws.send(packb(request))
                response = unpackb(ws.recv(timeout=timeout_sec))
        except VisionError:
            raise
        except Exception as error:  # connection refused, timeout, closed socket, bad msgpack
            raise VisionError(f"{uri}: {type(error).__name__}: {error}") from error
        if not isinstance(response, dict):
            raise VisionError(f"{uri} returned a non-mapping response")
        return response

    def _call(self, uri, service, expected_hash, request, timeout_sec):
        def check(hello):
            if (not isinstance(hello, dict) or hello.get("type") != "hello" or hello.get("version") != 1
                    or not hello.get("ready") or hello.get("service") != service
                    or hello.get("model_sha256") != expected_hash):
                raise VisionError(f"{service} backend identity or readiness mismatch")

        response = self._exchange(uri, check, request, timeout_sec)
        if (response.get("request_id") != request["request_id"]
                or response.get("observation_id") != request["observation_id"]):
            raise VisionError(f"{service} response identity mismatch")
        if response.get("type") != "result":
            raise VisionError(response.get("message", f"{service} inference failed"))
        if response.get("model_sha256") != expected_hash:
            raise VisionError(f"{service} response model identity mismatch")
        return response

    def detect_and_segment(self, observation_id: str, rgb: np.ndarray) -> dict:
        s = self.settings
        height, width = rgb.shape[:2]
        if width * height > s["max_image_pixels"]:
            raise VisionError(f"image has {width * height} pixels; configured maximum is {s['max_image_pixels']}")
        detections = self._call(s["yolo_ws_uri"], "pose6d_yolo", s["yolo_model_sha256"], {
            "type": "detect", "version": 1, "request_id": _request_id(), "observation_id": observation_id,
            "rgb": rgb, "confidence_threshold": float(s["confidence_threshold"]),
            "max_detections": s["max_detections"]}, s["yolo_timeout_sec"])
        if detections.get("image_size") != [width, height]:
            raise VisionError("YOLO image dimensions differ from the frozen observation")
        rows = detections.get("detections")
        if not isinstance(rows, list) or len(rows) > s["max_detections"]:
            raise VisionError("YOLO returned an invalid detection count")
        for row in rows:
            bbox = row.get("bbox") if isinstance(row, dict) else None
            if (not isinstance(bbox, list) or len(bbox) != 4 or any(type(v) is not int for v in bbox)
                    or not (0 <= bbox[0] < bbox[2] <= width and 0 <= bbox[1] < bbox[3] <= height)
                    or not isinstance(row.get("detection_id"), str) or not isinstance(row.get("class_name"), str)
                    or isinstance(row.get("confidence"), bool) or not isinstance(row.get("confidence"), (int, float))
                    or not 0 <= row["confidence"] <= 1):
                raise VisionError("YOLO returned an invalid detection")
        if not rows:
            return {}
        masks = self._call(s["sam2_ws_uri"], "pose6d_sam2", s["sam2_model_sha256"], {
            "type": "segment", "version": 1, "request_id": _request_id(), "observation_id": observation_id,
            "rgb": rgb, "detections": rows}, s["sam2_timeout_sec"])
        if masks.get("image_size") != [width, height]:
            raise VisionError("SAM2 image dimensions differ from the frozen observation")
        results = masks.get("results")
        if not isinstance(results, list) or len(results) != len(rows):
            raise VisionError("SAM2 result count differs from YOLO detections")
        by_id = {item.get("detection_id"): item for item in results if isinstance(item, dict)}
        if len(by_id) != len(rows):
            raise VisionError("SAM2 returned duplicate or invalid detection IDs")
        instances, total_bytes = {}, 0
        for row in rows:
            item = by_id.get(row["detection_id"])
            if item is None:
                raise VisionError("SAM2 omitted a detection result")
            entry = {key: row.get(key) for key in ("detection_id", "class_name", "confidence", "bbox")}
            entry["message"] = item.get("message", "")
            if item.get("status") == "ok":
                mask = item.get("mask")
                if not isinstance(mask, np.ndarray) or mask.dtype != np.uint8 or mask.shape != (height, width):
                    raise VisionError("SAM2 mask dimensions or dtype are invalid")
                if not np.isin(mask, (0, 1)).all():
                    raise VisionError("SAM2 mask must contain only zero and one")
                total_bytes += mask.nbytes
                if total_bytes > s["max_mask_bytes"]:
                    raise VisionError("SAM2 masks exceed vision.max_mask_bytes")
                entry.update(status="ok", mask=mask)
            else:
                entry.update(status="error", mask=None)
            instances[f"{observation_id}:{row['detection_id']}"] = entry
        return instances

    def batch_register(self, request: dict, object_id: str, model_sha256: str) -> list:
        def check(hello):
            algorithms = hello.get("algorithms") if isinstance(hello, dict) else None
            if (not isinstance(hello, dict) or hello.get("type") != "hello" or not hello.get("ready")
                    or not isinstance(algorithms, list) or "wapr" not in algorithms):
                raise VisionError("pose backend does not support WAPR batch inference")
            registered = hello.get("models")
            registered_hash = registered.get(object_id, {}).get("model_sha256") if isinstance(registered, dict) else None
            if registered_hash != model_sha256:
                raise VisionError("pose backend model identity mismatch")

        result = self._exchange(self.settings["pose_ws_uri"], check, request, self.settings["pose_timeout_sec"])
        if result.get("type") != "batch_result" or not isinstance(result.get("results"), list):
            raise VisionError(result.get("message", "pose backend batch inference failed"))
        return result["results"]
```

- [ ] **Step 4: 跑测试**

Run: `cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test/test_vision.py`
Expected：全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): add YOLO/SAM2/WAPR WebSocket client with identity checks"
```

---

### Task 5: IK 适配 `ik.py`

**Files:**
- Create: `src/perception/pose6d_perception/pose6d_perception/ik.py`
- Test: `src/perception/pose6d_perception/test/test_ik.py`

**Interfaces:**
- Consumes：`frames.to_pose`、`geometry.rigid`
- Produces：
  - `SolveFn = Callable[[list[float], list[float], list[float]], tuple[bool, int, list[float], str]]`，参数是 `(position_m, quaternion_wxyz, seed_degrees)`，返回 `(success, api2_status, joint_degrees, message)`
  - `class DriverIkPort(solve: SolveFn)`，提供 `solve_preferred(T_base_camera, T_camera_tcp, T_flange_tcp, q_ref_degrees, minimum, maximum, weights) -> dict`。返回 dict 的结构和 study 的 `NativeIkSdkPort` 一样：`{"checked", "reachable", "valid_solution_count", "reason", "joint_solution_degrees"}`
  - `SDK_IK_NO_SOLUTION = 1`

- [ ] **Step 1: 写失败测试 `test/test_ik.py`**

```python
import numpy as np

from pose6d_perception.ik import DriverIkPort

LIMITS = ([-178.0] * 6, [178.0] * 6)


def port(answer):
    calls = []

    def solve(position, quaternion, seed):
        calls.append((position, quaternion, seed))
        return answer if not callable(answer) else answer()

    return DriverIkPort(solve), calls


def run(ik, T_camera_tcp=np.eye(4)):
    base_camera = np.eye(4)
    base_camera[:3, 3] = [.1, .2, .3]
    return ik.solve_preferred(base_camera, T_camera_tcp, np.eye(4), [1, 2, 3, 4, 5, 6], *LIMITS, [1] * 6)


def test_solution_is_reported_with_base_pose_and_capture_seed():
    ik, calls = port((True, 0, [10, 20, 30, 40, 50, 60], "ok"))
    result = run(ik)
    assert result == {"checked": True, "reachable": True, "valid_solution_count": 1, "reason": None,
                      "joint_solution_degrees": [10, 20, 30, 40, 50, 60]}
    position, quaternion, seed = calls[0]
    assert np.allclose(position, [.1, .2, .3]) and np.allclose(quaternion, [1, 0, 0, 0])
    assert seed == [1, 2, 3, 4, 5, 6]


def test_sdk_no_solution_is_unreachable_not_unavailable():
    result = run(port((False, 1, [], "inverse kinematics failed with API2 status 1"))[0])
    assert result["checked"] is True and result["reachable"] is False and result["reason"] == "SDK_NO_SOLUTION"


def test_other_failures_are_unavailable():
    result = run(port((False, -1, [], "arm not connected"))[0])
    assert result["checked"] is False and "arm not connected" in result["reason"]


def test_service_exception_is_unavailable():
    def boom():
        raise TimeoutError("solve_ik timed out")
    result = run(port(boom)[0])
    assert result["checked"] is False and "solve_ik timed out" in result["reason"]


def test_solution_outside_configured_limits_is_unreachable():
    result = run(port((True, 0, [179, 0, 0, 0, 0, 0], "ok"))[0])
    assert result["reachable"] is False and result["reason"] == "SOLUTION_OUT_OF_JOINT_LIMITS"


def test_invalid_solution_is_unavailable():
    result = run(port((True, 0, [0, 0, float("nan"), 0, 0, 0], "ok"))[0])
    assert result["checked"] is False and result["reason"] == "INVALID_IK_SOLUTION"
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test/test_ik.py`
Expected：FAIL，`ModuleNotFoundError`

- [ ] **Step 3: 写 `ik.py`**

```python
"""Adapt the driver's /<arm>/solve_ik service to the screening module's solve_preferred interface.

The driver solves for the controller's ACTIVE tool, so the target handed here is the suction TCP pose in
BASE and T_flange_tcp is not applied again. The node checks that the active tool is the suction tool
before any detection runs.
"""

import math
from typing import Callable

import numpy as np

from .frames import to_pose
from .geometry import rigid

SDK_IK_NO_SOLUTION = 1  # rm_algo_inverse_kinematics: 0 ok, 1 no solution, -1 bad seed, -2 bad quaternion

SolveFn = Callable[[list, list, list], tuple]


def _unknown(reason: str) -> dict:
    return {"checked": False, "reachable": None, "valid_solution_count": None, "reason": reason,
            "joint_solution_degrees": None}


class DriverIkPort:
    def __init__(self, solve: SolveFn):
        self._solve = solve

    def solve_preferred(self, T_base_camera, T_camera_tcp, T_flange_tcp, q_ref_degrees,
                        minimum, maximum, weights) -> dict:
        try:
            position, quaternion = to_pose(rigid(T_base_camera) @ rigid(T_camera_tcp))
        except (TypeError, ValueError) as error:
            return _unknown(f"INVALID_TARGET_POSE: {error}")
        try:
            success, status, joints, message = self._solve(list(position), list(quaternion),
                                                           [float(v) for v in q_ref_degrees])
        except Exception as error:  # timeout, service gone, executor shutdown
            return _unknown(f"IK_SERVICE_ERROR: {type(error).__name__}: {error}")
        if not success:
            if status == SDK_IK_NO_SOLUTION:
                return {"checked": True, "reachable": False, "valid_solution_count": 0,
                        "reason": "SDK_NO_SOLUTION", "joint_solution_degrees": None}
            return _unknown(f"IK_FAILED_API2_{status}: {message}")
        joints = [float(v) for v in joints]
        if len(joints) != 6 or not all(math.isfinite(v) for v in joints):
            return _unknown("INVALID_IK_SOLUTION")
        if np.any(np.asarray(joints) < np.asarray(minimum)) or np.any(np.asarray(joints) > np.asarray(maximum)):
            return {"checked": True, "reachable": False, "valid_solution_count": 0,
                    "reason": "SOLUTION_OUT_OF_JOINT_LIMITS", "joint_solution_degrees": None}
        return {"checked": True, "reachable": True, "valid_solution_count": 1, "reason": None,
                "joint_solution_degrees": joints}
```

- [ ] **Step 4: 跑测试**

Run: `cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test/test_ik.py`
Expected：6 passed

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): solve suction IK through the driver's solve_ik service"
```

---

### Task 6: 冻结一帧 `capture.py`

**Files:**
- Create: `src/perception/pose6d_perception/pose6d_perception/capture.py`
- Test: `src/perception/pose6d_perception/test/test_capture.py`

**Interfaces:**
- Consumes：`rgbd.*`、`frames.transform`、`config.Settings`
- Produces：
  - `class CaptureNotReady(ValueError)`
  - `stamp_ns(msg) -> int`
  - `camera_model(info_msg) -> rgbd.CameraModel`
  - `camera_identity(model) -> str`
  - `arm_stopped(joint_msgs, now_ns, capture: dict) -> bool`
  - `freeze_frame(streams: dict, now_ns: int, not_before_ns: int, settings: Settings, lookup) -> dict`，返回 `{"rgb", "depth_m", "K", "timestamp_ns", "camera_frame", "T_base_camera" (None 或 4x4), "calibration_detail": str, "joint_positions_rad"}`。`streams` 的键是 `color / depth / color_info / depth_info / joints`，每个值都是消息列表，最新的在最后。`lookup(parent, child, stamp_ns) -> 4x4`，查不到时抛异常。

- [ ] **Step 1: 写失败测试 `test/test_capture.py`**

```python
from types import SimpleNamespace as NS

import numpy as np
import pytest

from pose6d_perception.capture import CaptureNotReady, arm_stopped, camera_identity, camera_model, freeze_frame

CAPTURE = {"capture_timeout_sec": 5.0, "maximum_pair_skew_sec": .02, "maximum_capture_age_sec": .75,
           "settle_sec": .5, "maximum_joint_velocity_rad_sec": .01, "maximum_joint_state_age_sec": .25}
NOW = 10_000_000_000
K = [50.0, 0, 4, 0, 50.0, 4, 0, 0, 1]  # CameraModel.validate needs width and height >= 8


def header(frame, stamp):
    return NS(frame_id=frame, stamp=NS(sec=stamp // 1_000_000_000, nanosec=stamp % 1_000_000_000))


def info(frame, stamp):
    return NS(header=header(frame, stamp), width=8, height=8, k=K, d=[0.0] * 5, distortion_model="plumb_bob")


def color(stamp):
    return NS(header=header("cam_color", stamp), encoding="bgr8", is_bigendian=0, width=8, height=8, step=24,
              data=bytes(np.full((8, 8, 3), 100, np.uint8).tobytes()))


def depth(stamp):
    return NS(header=header("cam_depth", stamp), encoding="16UC1", is_bigendian=0, width=8, height=8, step=16,
              data=np.full((8, 8), 500, "<u2").tobytes())


def joints(stamp, value=0.0):
    return NS(header=header("", stamp), name=[f"j{i}" for i in range(6)], position=[value] * 6)


def settings(calibration_problem=None, intrinsics=None):
    profile = {"color_frame": "cam_color", "depth_frame": "cam_depth", "base_frame": "r/base_link",
               "flange_frame": "r/link_6"}
    calibration = {"intrinsics_sha256": intrinsics}
    return NS(raw={"capture": CAPTURE}, profile=profile, calibration=calibration,
              calibration_problem=calibration_problem,
              T_flange_color=None if calibration_problem else np.eye(4))


def streams(stamp=NOW - 100_000_000):
    return {"color": [color(stamp)], "depth": [depth(stamp)], "color_info": [info("cam_color", stamp)],
            "depth_info": [info("cam_depth", stamp)],
            "joints": [joints(NOW - 600_000_000 + i * 100_000_000) for i in range(7)]}


def lookup(parent, child, stamp):
    return np.eye(4)


def test_arm_stopped_needs_settle_window_and_low_velocity():
    still = [joints(NOW - 600_000_000 + i * 100_000_000) for i in range(7)]
    assert arm_stopped(still, NOW, CAPTURE)
    assert not arm_stopped(still[-2:], NOW, CAPTURE)  # 0.1 s of history < settle_sec
    moving = [joints(NOW - 600_000_000 + i * 100_000_000, value=i * .01) for i in range(7)]
    assert not arm_stopped(moving, NOW, CAPTURE)


def test_freeze_frame_aligns_depth_to_colour_in_metres_and_rgb_order():
    frame = freeze_frame(streams(), NOW, 0, settings(), lookup)
    assert frame["rgb"].shape == (8, 8, 3) and frame["rgb"].dtype == np.uint8
    assert frame["depth_m"].dtype == np.float32 and np.isclose(frame["depth_m"][4, 4], .5)
    assert frame["camera_frame"] == "cam_color" and frame["calibration_detail"] == "available"
    assert np.allclose(frame["T_base_camera"], np.eye(4))
    assert frame["joint_positions_rad"] == (0.0,) * 6


def test_missing_depth_is_not_ready():
    data = streams()
    data["depth"] = []
    with pytest.raises(CaptureNotReady, match="depth"):
        freeze_frame(data, NOW, 0, settings(), lookup)


def test_stale_frame_is_not_ready():
    with pytest.raises(CaptureNotReady, match="stale"):
        freeze_frame(streams(stamp=NOW - 2_000_000_000), NOW, 0, settings(), lookup)


def test_frame_older_than_request_is_not_ready():
    with pytest.raises(CaptureNotReady, match="new image"):
        freeze_frame(streams(), NOW, NOW - 50_000_000, settings(), lookup)


def test_calibration_problem_keeps_the_frame_without_base_transform():
    frame = freeze_frame(streams(), NOW, 0, settings(calibration_problem="incomplete"), lookup)
    assert frame["T_base_camera"] is None and frame["calibration_detail"] == "incomplete"


def test_intrinsics_mismatch_is_not_ready():
    with pytest.raises(CaptureNotReady, match="intrinsics"):
        freeze_frame(streams(), NOW, 0, settings(intrinsics="0" * 64), lookup)


def test_intrinsics_fingerprint_matches_when_configured():
    expected = camera_identity(camera_model(info("cam_color", NOW)))
    frame = freeze_frame(streams(), NOW, 0, settings(intrinsics=expected), lookup)
    assert frame["calibration_detail"] == "available"


def test_tf_failure_at_capture_time_drops_the_base_transform():
    def failing(parent, child, stamp):
        if parent == "r/base_link":
            raise RuntimeError("no transform")
        return np.eye(4)
    frame = freeze_frame(streams(), NOW, 0, settings(), failing)
    assert frame["T_base_camera"] is None and "no transform" in frame["calibration_detail"]
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test/test_capture.py`
Expected：FAIL，`ModuleNotFoundError`

- [ ] **Step 3: 写 `capture.py`**

```python
"""Freeze one aligned RGB-D frame plus its capture-time base transform (pure, no rclpy).

Ported from the study fork's pose6d_bridge.capture()/base_camera() and grasp_bridge's stop check.
"""

import hashlib
import json

import cv2
import numpy as np

from .frames import transform
from .rgbd import CameraModel, image_array, rectify_color, register_depth, validate_timing


class CaptureNotReady(ValueError):
    """The inputs do not yet allow a trustworthy frame; the caller keeps trying until its deadline."""


def stamp_ns(message) -> int:
    return int(message.header.stamp.sec) * 1_000_000_000 + int(message.header.stamp.nanosec)


def camera_model(message) -> CameraModel:
    return CameraModel(message.width, message.height, message.header.frame_id,
                       np.array(message.k, dtype=float).reshape(3, 3), np.array(message.d, dtype=float),
                       message.distortion_model).validate()


def camera_identity(model: CameraModel) -> str:
    # Same fingerprint as the calibration session's raw CameraInfo identity.
    payload = {"width": model.width, "height": model.height, "k": np.asarray(model.K).reshape(-1).tolist(),
               "d": np.asarray(model.D).tolist(), "distortion_model": model.distortion_model}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def arm_stopped(messages, now_ns: int, capture: dict) -> bool:
    if len(messages) < 2:
        return False
    if any(stamp_ns(m) <= 0 or stamp_ns(m) > now_ns + 10_000_000 for m in messages):
        return False
    settle_ns = capture["settle_sec"] * 1e9
    max_age_ns = capture["maximum_joint_state_age_sec"] * 1e9
    recent = [m for m in messages if now_ns - stamp_ns(m) <= settle_ns + .3e9]
    if len(recent) < 2 or now_ns - stamp_ns(recent[-1]) > max_age_ns:
        return False
    if stamp_ns(recent[-1]) - stamp_ns(recent[0]) < settle_ns:
        return False
    if any(list(m.name) != list(recent[-1].name) or len(m.position) != 6 or len(set(m.name)) != 6 for m in recent):
        return False
    times = np.array([stamp_ns(m) for m in recent], dtype=float) * 1e-9
    positions = np.array([m.position for m in recent], dtype=float)
    dt = np.diff(times)
    if not np.isfinite(positions).all() or np.any(dt <= 0) or np.max(dt) > capture["maximum_joint_state_age_sec"]:
        return False
    return bool(np.max(np.abs(np.diff(positions, axis=0) / dt[:, None])) <= capture["maximum_joint_velocity_rad_sec"])


def _base_camera(settings, lookup, stamp):
    if settings.calibration_problem:
        return None, settings.calibration_problem
    try:
        base_flange = lookup(settings.profile["base_frame"], settings.profile["flange_frame"], stamp)
        return transform(base_flange) @ settings.T_flange_color, "available"
    except Exception as error:  # TF gap at the capture stamp: never fall back to latest or identity
        return None, f"capture-time TF {settings.profile['base_frame']} <- {settings.profile['flange_frame']}: {error}"


def freeze_frame(streams: dict, now_ns: int, not_before_ns: int, settings, lookup) -> dict:
    capture = settings.raw["capture"]
    missing = [name for name in ("color", "depth", "color_info", "depth_info", "joints") if not streams.get(name)]
    if missing:
        raise CaptureNotReady(f"waiting for sensor input: missing {', '.join(missing)}")
    if not arm_stopped(streams["joints"], now_ns, capture):
        raise CaptureNotReady("arm is moving or joint feedback is stale")
    joint_positions = np.asarray(streams["joints"][-1].position, dtype=np.float64)
    if joint_positions.shape != (6,) or not np.isfinite(joint_positions).all():
        raise CaptureNotReady("joint feedback must contain six finite radians")
    color = streams["color"][-1]
    stamp = stamp_ns(color)
    if stamp < not_before_ns:
        raise CaptureNotReady("waiting for a new image")
    depth, color_info, depth_info = [min(streams[k], key=lambda item: abs(stamp_ns(item) - stamp))
                                     for k in ("depth", "color_info", "depth_info")]
    if stamp_ns(depth) < not_before_ns:
        raise CaptureNotReady("waiting for a new depth image")
    try:
        validate_timing([stamp_ns(m) for m in (color, depth, color_info, depth_info)], now_ns,
                        skew_sec=capture["maximum_pair_skew_sec"], age_sec=capture["maximum_capture_age_sec"])
    except ValueError as error:
        raise CaptureNotReady(str(error)) from error
    color_model, depth_model = camera_model(color_info), camera_model(depth_info)
    profile = settings.profile
    if (color_model.frame != profile["color_frame"] or color.header.frame_id != color_model.frame
            or depth_model.frame != profile["depth_frame"] or depth.header.frame_id != depth_model.frame):
        raise CaptureNotReady("camera frame mismatch with the configured profile")
    expected = settings.calibration.get("intrinsics_sha256")
    if expected and camera_identity(color_model) != expected:
        raise CaptureNotReady("camera intrinsics differ from the hand-eye calibration")
    color_depth = transform(lookup(color_model.frame, depth_model.frame, stamp_ns(depth)))
    bgr = rectify_color(image_array(color), color_model)
    aligned = register_depth(image_array(depth, depth=True), depth_model, color_model, color_depth).astype(np.float32)
    base_camera, detail = _base_camera(settings, lookup, stamp)
    return {"rgb": cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), "depth_m": aligned, "K": color_model.K,
            "timestamp_ns": stamp, "camera_frame": color_model.frame, "T_base_camera": base_camera,
            "calibration_detail": detail, "joint_positions_rad": tuple(float(v) for v in joint_positions)}
```

注意：`camera_identity` 必须和标定会话算出来的指纹逐字节一致。写完后对照 study 的实现：`git show study/main:src/grasp/grasp_bridge/grasp_bridge/profiles.py | sed -n 38,56p`，看它的 `digest()` 怎么序列化 JSON。如果 `sort_keys`、`separators` 和这里不同，以 study 为准改掉这里，再把 `test_intrinsics_fingerprint_matches_when_configured` 跑一遍。

- [ ] **Step 4: 跑测试**

Run: `cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test/test_capture.py`
Expected：9 passed

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): freeze an aligned RGB-D frame with its capture-time base transform"
```

---

### Task 7: 识别编排 `pipeline.py`

**Files:**
- Create: `src/perception/pose6d_perception/pose6d_perception/pipeline.py`
- Test: `src/perception/pose6d_perception/test/test_pipeline.py`

**Interfaces:**
- Consumes：`ObservationStore`、`VisionClient`/`VisionError`（Task 4）、`DriverIkPort`（Task 5）、`classify_wapr_results`、`screen_suction_grasps`、`select_highest_suction_candidate`、`batch_rejection_summary`、`frames.to_pose`、`config.Settings`
- Produces：
  - `REASONS`：Global Constraints 里那 10 个 reason 组成的 tuple
  - `@dataclass DetectionOutcome`，字段：`reason: str`、`message: str`、`observation_id: str = ""`、`instance_id: str = ""`、`suction_grasp_id: str = ""`、`score: float = 0.0`、`t_base_object: list = 16 个 0`、`prepare_position_m: list = 3 个 0`、`prepare_quaternion_wxyz: list = [1,0,0,0]`、`prepare_joint_degrees: list = 6 个 0`、`contact_position_m`、`contact_quaternion_wxyz`、`contact_joint_degrees`（默认值同上）、`candidate_count: int = 0`、`instance_count: int = 0`
  - `class Canceled(Exception)`
  - `detect(frame: dict, object_id: str, settings, vision, ik_port, *, on_stage=lambda stage: None, check_cancel=lambda: None) -> DetectionOutcome`。`frame` 是 `freeze_frame` 的返回值；`check_cancel()` 在需要取消时抛 `Canceled`。

- [ ] **Step 1: 写失败测试 `test/test_pipeline.py`**

```python
from types import SimpleNamespace as NS

import numpy as np
import pytest

from pose6d_perception.ik import DriverIkPort
from pose6d_perception.pipeline import Canceled, detect
from pose6d_perception.suction_screening import validate_suction_selection_config
from pose6d_perception.vision import VisionError

ANNOTATION = {"grasps": [{"grasp_id": "top", "status": "reliable", "contact_region": {
    "center_obj": [0., 0., .0], "normal_obj": [0., 0., -1.], "tangent_ref_obj": [1., 0., 0.], "radius_m": .004}}]}


def settings(annotation=ANNOTATION):
    raw = {"wapr_reliability": {"minimum_within_group": 10.0},
           "suction_collision": {"start_distance_m": .01, "end_distance_m": .1, "depth_tolerance_m": .002,
                                 "minimum_cluster_pixels": 3, "minimum_observed_fraction": .8,
                                 "maximum_roi_pixels": 100000},
           "suction": {"cup_diameter_m": .01, "body_radius_m": .005, "body_length_m": .01},
           "suction_target": {"tool_name": "tcpsuck", "T_contact_tcp": {"xyz_m": [0, 0, 0], "rpy_rad": [0, 0, 0]},
                              "prepare_distance_m": .04, "contact_offset_m": .005,
                              "workspace_m": [[-2, -2, -2], [2, 2, 2]], "collision_margin_m": .001,
                              "cartesian_sample_step_m": .005, "angular_sample_step_rad": .05},
           "vision": {"max_detections": 16, "max_mask_bytes": 1 << 24}}
    return NS(raw=raw, profile={"base_frame": "r/base_link"}, tool_name="tcpsuck", T_flange_tcp=np.eye(4),
              models={"plug": {"model_sha256": "p" * 64, "annotation": annotation, "suction_enabled": True}},
              default_object_id="plug", selection=validate_suction_selection_config({}),
              joint_limits_degrees=([-178.0] * 6, [178.0] * 6))


# The camera hangs 1 m above the base origin looking straight down (camera +Z = base -Z), so a
# contact whose +Z points away from the camera approaches vertically and passes the 40 deg limit.
BASE_CAMERA = np.array([[1., 0, 0, 0], [0, -1., 0, 0], [0, 0, -1., 1.], [0, 0, 0, 1.]])


def frame(base_camera=True):
    # A flat surface 0.5 m from the camera: the 10-100 mm corridor in front of it is clear.
    return {"rgb": np.zeros((40, 40, 3), np.uint8), "depth_m": np.full((40, 40), .5, np.float32),
            "K": np.array([[50., 0, 20], [0, 50., 20], [0, 0, 1]]), "timestamp_ns": 1, "camera_frame": "cam",
            "T_base_camera": BASE_CAMERA.copy() if base_camera else None, "calibration_detail": "available",
            "joint_positions_rad": (0.0,) * 6}


class FakeVision:
    def __init__(self, instances=None, results=None, fail=None):
        mask = np.zeros((40, 40), np.uint8)
        mask[15:25, 15:25] = 1
        self.instances = instances if instances is not None else {"o:0": {"status": "ok", "mask": mask}}
        object_pose = np.eye(4)
        object_pose[:3, 3] = [0, 0, .5]
        self.results = results if results is not None else [
            {"instance_id": None, "status": "ok", "within_group": 12.0, "score": 4.0,
             "pose_camera_object": object_pose.tolist()}]
        self.fail = fail

    def detect_and_segment(self, observation_id, rgb):
        if self.fail == "segment":
            raise VisionError("yolo down")
        return {f"{observation_id}:0": item for item in self.instances.values()}

    def batch_register(self, request, object_id, model_sha256):
        if self.fail == "pose":
            raise VisionError("wapr down")
        return [{**r, "instance_id": r["instance_id"] or request["instances"][0]["instance_id"]} for r in self.results]


def ik(answer=(True, 0, [1, 2, 3, 4, 5, 6], "ok")):
    return DriverIkPort(lambda position, quaternion, seed: answer)


def test_ok_returns_base_poses_and_joints():
    stages = []
    outcome = detect(frame(), "plug", settings(), FakeVision(), ik(), on_stage=stages.append)
    assert outcome.reason == "ok", outcome.message
    assert outcome.instance_count == 1 and outcome.candidate_count == 1
    assert outcome.suction_grasp_id == "top" and outcome.score == 4.0
    # Object surface at camera z 0.5 = base z 0.5; the outward normal points up towards the camera.
    assert np.isclose(outcome.prepare_position_m[2], .5 + .04)   # prepare_distance_m above the surface
    assert np.isclose(outcome.contact_position_m[2], .5 - .005)  # contact_offset_m into the surface
    assert outcome.prepare_joint_degrees == [1, 2, 3, 4, 5, 6]
    assert stages == ["segment", "pose", "screen", "select"]


def test_default_object_is_used_for_empty_object_id():
    assert detect(frame(), "", settings(), FakeVision(), ik()).reason == "ok"


def test_unknown_object_is_invalid_goal():
    assert detect(frame(), "nope", settings(), FakeVision(), ik()).reason == "invalid_goal"


def test_no_base_transform_is_calibration_unavailable():
    assert detect(frame(base_camera=False), "plug", settings(), FakeVision(), ik()).reason == "calibration_unavailable"


def test_no_segments_is_no_object():
    outcome = detect(frame(), "plug", settings(), FakeVision(instances={}), ik())
    assert outcome.reason == "no_object" and outcome.instance_count == 0


@pytest.mark.parametrize("stage", ["segment", "pose"])
def test_vision_failures_are_vision_failed(stage):
    outcome = detect(frame(), "plug", settings(), FakeVision(fail=stage), ik())
    assert outcome.reason == "vision_failed" and "down" in outcome.message


def test_unreliable_pose_is_no_candidate():
    vision = FakeVision(results=[{"instance_id": None, "status": "ok", "within_group": 2.0, "score": 1.0,
                                  "pose_camera_object": np.eye(4).tolist()}])
    assert detect(frame(), "plug", settings(), vision, ik()).reason == "no_candidate"


def test_unreachable_everywhere_is_no_candidate():
    assert detect(frame(), "plug", settings(), FakeVision(), ik((False, 1, [], "no solution"))).reason == "no_candidate"


def test_ik_service_down_is_ik_unavailable():
    outcome = detect(frame(), "plug", settings(), FakeVision(), ik((False, -1, [], "arm not connected")))
    assert outcome.reason == "ik_unavailable" and "arm not connected" in outcome.message


def test_model_without_annotation_is_no_candidate_with_reason():
    outcome = detect(frame(), "plug", settings(annotation=None), FakeVision(), ik())
    assert outcome.reason == "no_candidate" and "annotation" in outcome.message


def test_cancel_between_stages():
    calls = []

    def check():
        calls.append(1)
        if len(calls) == 2:
            raise Canceled()
    assert detect(frame(), "plug", settings(), FakeVision(), ik(), check_cancel=check).reason == "canceled"
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test/test_pipeline.py`
Expected：FAIL，`ModuleNotFoundError`

- [ ] **Step 3: 写 `pipeline.py`**

```python
"""One detection: segment, estimate poses, screen suction regions and pick the target (pure, no rclpy)."""

from dataclasses import dataclass, field

import numpy as np

from .frames import to_pose
from .observation import ObservationStore
from .selection import batch_rejection_summary, select_highest_suction_candidate
from .suction_screening import classify_wapr_results, screen_suction_grasps
from .vision import VisionError

REASONS = ("ok", "no_object", "no_candidate", "vision_failed", "calibration_unavailable", "capture_failed",
           "tool_mismatch", "ik_unavailable", "invalid_goal", "canceled")


class Canceled(Exception):
    """Raised by check_cancel when the goal was canceled."""


@dataclass
class DetectionOutcome:
    reason: str
    message: str
    observation_id: str = ""
    instance_id: str = ""
    suction_grasp_id: str = ""
    score: float = 0.0
    t_base_object: list = field(default_factory=lambda: [0.0] * 16)
    prepare_position_m: list = field(default_factory=lambda: [0.0] * 3)
    prepare_quaternion_wxyz: list = field(default_factory=lambda: [1.0, 0.0, 0.0, 0.0])
    prepare_joint_degrees: list = field(default_factory=lambda: [0.0] * 6)
    contact_position_m: list = field(default_factory=lambda: [0.0] * 3)
    contact_quaternion_wxyz: list = field(default_factory=lambda: [1.0, 0.0, 0.0, 0.0])
    contact_joint_degrees: list = field(default_factory=lambda: [0.0] * 6)
    candidate_count: int = 0
    instance_count: int = 0


def _screen_instance(item, obs, model, settings, ik_port):
    """Return (screened candidates, rejection rows) for one reliable WAPR pose."""
    raw = settings.raw
    candidates, rejected = screen_suction_grasps(
        obs, np.asarray(item["pose_camera_object"], dtype=np.float64), model["annotation"],
        motion_config=raw["suction_target"], suction=raw["suction"], collision_config=raw["suction_collision"],
        ik_port=ik_port, T_flange_tcp=settings.T_flange_tcp,
        joint_reference_degrees=np.rad2deg(obs["joint_positions_rad"]).tolist(),
        joint_limits_degrees=settings.joint_limits_degrees, selection_config=settings.selection,
        base_frame=settings.profile["base_frame"])
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    kept = []
    for grasp in candidates:
        if grasp.get("suction_collision", {}).get("status") not in ("clear", "unknown"):
            continue
        grasp["suction_contact_z_base_m"] = float((base_camera @ np.asarray(grasp["T_camera_contact"]))[2, 3])
        kept.append(grasp)
    return kept, rejected


def detect(frame, object_id, settings, vision, ik_port, *, on_stage=lambda stage: None,
           check_cancel=lambda: None) -> DetectionOutcome:
    object_id = object_id or settings.default_object_id
    model = settings.models.get(object_id)
    if model is None:
        return DetectionOutcome("invalid_goal", f"unknown object_id {object_id}")
    if frame["T_base_camera"] is None:
        return DetectionOutcome("calibration_unavailable", frame["calibration_detail"])
    store = ObservationStore()
    oid = store.freeze(rgb=frame["rgb"], depth_m=frame["depth_m"], K=frame["K"], timestamp_ns=frame["timestamp_ns"],
                       camera_frame=frame["camera_frame"], T_base_camera=frame["T_base_camera"],
                       object_id=object_id, joint_positions_rad=frame["joint_positions_rad"])
    try:
        check_cancel()
        on_stage("segment")
        try:
            instances = vision.detect_and_segment(oid, frame["rgb"])
        except VisionError as error:
            return DetectionOutcome("vision_failed", f"segmentation: {error}", observation_id=oid)
        vision_limits = settings.raw["vision"]
        store.set_instances(oid, instances, {}, max_count=vision_limits["max_detections"],
                            max_bytes=vision_limits["max_mask_bytes"])
        usable = [iid for iid, item in store.get(oid)["instances"].items()
                  if item.get("status") == "ok" and item.get("valid_depth_pixels", 0) >= 4]
        if not usable:
            return DetectionOutcome("no_object", f"{len(instances)} detections, none with a mask and valid depth",
                                    observation_id=oid)

        check_cancel()
        on_stage("pose")
        _, request = store.batch_request(oid, object_id=object_id, model_sha256=model["model_sha256"])
        try:
            results = vision.batch_register(request, object_id, model["model_sha256"])
        except VisionError as error:
            return DetectionOutcome("vision_failed", f"pose: {error}", observation_id=oid, instance_count=len(usable))

        check_cancel()
        on_stage("screen")
        classified = classify_wapr_results(results, settings.raw["wapr_reliability"]["minimum_within_group"])
        obs = store.get(oid)
        eligible, unavailable, rows = [], [], []
        for item in classified:
            row = {"instance_id": item.get("instance_id"), "status": item.get("status"),
                   "selection_status": item.get("selection_status"), "selection_reason": item.get("selection_reason")}
            if item.get("status") == "ok" and item.get("pose_reliable") is True:
                if model["annotation"] is None or not model["suction_enabled"]:
                    row.update(selection_status="unavailable", selection_reason="SUCTION_ANNOTATION_UNAVAILABLE")
                else:
                    check_cancel()
                    candidates, rejected = _screen_instance(item, obs, model, settings, ik_port)
                    best = select_highest_suction_candidate(candidates)
                    if best is not None:
                        eligible.append((item, best))
                        row.update(selection_status="eligible", suction_ready=True)
                    else:
                        reasons = [r.get("reason") for r in rejected]
                        if "SUCTION_CHECK_UNAVAILABLE" in reasons:
                            unavailable.append(next(r for r in rejected if r.get("reason") == "SUCTION_CHECK_UNAVAILABLE"))
                        row.update(selection_status="no_candidate", suction_screening_rejections=rejected)
            rows.append(row)

        check_cancel()
        on_stage("select")
        if not eligible:
            if unavailable:
                errors = sorted({e for r in unavailable for e in r.get("check_errors", [])})
                return DetectionOutcome("ik_unavailable", "suction IK checks could not run: " + "; ".join(errors),
                                        observation_id=oid, instance_count=len(usable))
            detail = ("model has no suction annotation" if model["annotation"] is None
                      else batch_rejection_summary(rows))
            return DetectionOutcome("no_candidate", detail, observation_id=oid, instance_count=len(usable))
        item, best = min(eligible, key=lambda pair: (-pair[1]["suction_contact_z_base_m"],
                                                     pair[1]["joint_travel_score_deg"], str(pair[0]["instance_id"])))
        return _outcome(oid, item, best, obs, len(usable), len(eligible))
    except Canceled:
        return DetectionOutcome("canceled", "detection canceled", observation_id=oid)


def _floats(values) -> list:
    return [float(v) for v in values]


def _outcome(oid, item, best, obs, instance_count, candidate_count) -> DetectionOutcome:
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    prepare_position, prepare_quaternion = to_pose(base_camera @ np.asarray(best["T_camera_prepare_tcp"]))
    contact_position, contact_quaternion = to_pose(base_camera @ np.asarray(best["T_camera_suction_tcp"]))
    base_object = base_camera @ np.asarray(item["pose_camera_object"], dtype=np.float64)
    return DetectionOutcome(
        "ok", f"instance {item['instance_id']} grasp {best['grasp_id']} roll {best['roll_degrees']} deg, "
              f"contact z {best['suction_contact_z_base_m'] * 1000:.1f} mm in base",
        observation_id=oid, instance_id=str(item["instance_id"]), suction_grasp_id=str(best["grasp_id"]),
        score=float(item.get("score", 0.0)), t_base_object=base_object.reshape(-1).tolist(),
        prepare_position_m=_floats(prepare_position), prepare_quaternion_wxyz=_floats(prepare_quaternion),
        prepare_joint_degrees=_floats(best["pregrasp_ik"]["joint_solution_degrees"]),
        contact_position_m=_floats(contact_position), contact_quaternion_wxyz=_floats(contact_quaternion),
        contact_joint_degrees=_floats(best["analytic_ik"]["joint_solution_degrees"]),
        candidate_count=candidate_count, instance_count=instance_count)
```

注：`batch_rejection_summary` 原本吃的是 study 网页事件里的结果行。这里传入的 `rows` 只带它会读的那几个键（`selection_status`、`selection_reason`、`suction_screening_rejections`）。如果它要读其他键并因此报 `KeyError`，就到 `selection.py` 里看它读了哪些键，把这些键补进 `rows`，不要改 `selection.py`。

- [ ] **Step 4: 跑测试**

Run: `cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test/test_pipeline.py`
Expected：13 passed（vision 失败的那个参数化测试算 2 项）。如果 `test_ok_returns_base_poses_and_joints` 失败，先打印 `outcome.message`，以及 `screen_suction_grasps` 返回的 rejected 行：
- reason 是 `DOWN_ANGLE_EXCEEDED`，说明 `BASE_CAMERA` 没有让接触点的 +Z 朝向 base −Z；
- reason 是 `PREPARE_WORKSPACE_INVALID`，就核对 workspace。
不要为了让测试通过去改断言里的方向约定。

- [ ] **Step 5: 跑整个包的测试并 commit**

```bash
cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test && cd -
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): orchestrate one detection and map every outcome to a result reason"
```

---

### Task 8: ROS 节点 + action server + launch

**Files:**
- Create: `src/perception/pose6d_perception/pose6d_perception/node.py`
- Create: `src/perception/pose6d_perception/launch/pose6d_perception.launch.py`
- Test: `src/perception/pose6d_perception/test/test_node.py`（只在 ROS 主机上跑，Mac 上会因为没有 `rclpy` 而 skip）

**Interfaces:**
- Consumes：Task 3–7 的全部接口，`realman_msgs.action.DetectSuctionTarget`，`realman_msgs.srv.SolveIk`
- Produces：
  - 节点名 `pose6d_perception`
  - action `/pose6d_perception/detect_suction_target`
  - 订阅 profile 里的 5 个话题，以及 `/<arm>/coordinates/state`（`std_msgs/String`，TRANSIENT_LOCAL）
  - 客户端 `/<arm>/solve_ik`

- [ ] **Step 1: 写失败测试 `test/test_node.py`**

```python
import json
import threading
import time

import pytest

rclpy = pytest.importorskip("rclpy")

from rclpy.action import ActionClient  # noqa: E402
from rclpy.executors import MultiThreadedExecutor  # noqa: E402
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy  # noqa: E402
from std_msgs.msg import String  # noqa: E402

from realman_msgs.action import DetectSuctionTarget  # noqa: E402

from pose6d_perception.node import Pose6dPerceptionNode  # noqa: E402
from test_config import config_tree  # noqa: E402  (reuses the Task 3 fixture builder)


@pytest.fixture
def graph(tmp_path, monkeypatch):
    root, models, _ = config_tree(tmp_path)
    monkeypatch.setenv("REALMAN_CONFIG_ROOT", str(root))
    monkeypatch.setenv("POSE6D_MODEL_ROOT", str(models))
    rclpy.init()
    node = Pose6dPerceptionNode()
    helper = rclpy.create_node("pose6d_test_client")
    executor = MultiThreadedExecutor()
    executor.add_node(node)
    executor.add_node(helper)
    thread = threading.Thread(target=executor.spin, daemon=True)
    thread.start()
    yield node, helper
    executor.shutdown()
    node.destroy_node()
    helper.destroy_node()
    rclpy.shutdown()


def send(helper, goal_fields):
    client = ActionClient(helper, DetectSuctionTarget, "/pose6d_perception/detect_suction_target")
    assert client.wait_for_server(timeout_sec=5)
    goal = DetectSuctionTarget.Goal(**goal_fields)
    handle_future = client.send_goal_async(goal)
    deadline = time.monotonic() + 10
    while not handle_future.done() and time.monotonic() < deadline:
        time.sleep(.02)
    handle = handle_future.result()
    return client, handle


def wait_result(handle, seconds=10):
    future = handle.get_result_async()
    deadline = time.monotonic() + seconds
    while not future.done() and time.monotonic() < deadline:
        time.sleep(.02)
    return future.result().result


def publish_tool(helper, tool, matched=True):
    qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)
    publisher = helper.create_publisher(String, "/r/coordinates/state", qos)
    publisher.publish(String(data=json.dumps({"type": "coordinate_state", "current_tool": tool,
                                              "tool_matched": matched})))
    time.sleep(.3)
    return publisher


def test_wrong_arm_is_invalid_goal(graph):
    _, helper = graph
    _, handle = send(helper, {"arm_id": "l", "object_id": "", "timeout_sec": 2.0})
    assert wait_result(handle).reason == "invalid_goal"


def test_bad_timeout_is_invalid_goal(graph):
    _, helper = graph
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 0.0})
    assert wait_result(handle).reason == "invalid_goal"


def test_tool_mismatch_before_capture(graph):
    _, helper = graph
    keep = publish_tool(helper, "tcpgrip")
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 2.0})
    result = wait_result(handle)
    assert result.reason == "tool_mismatch" and "tcpgrip" in result.message
    del keep


def test_no_camera_input_is_capture_failed(graph):
    _, helper = graph
    keep = publish_tool(helper, "tcpsuck")
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 1.5})
    result = wait_result(handle)
    assert result.reason == "capture_failed" and "missing" in result.message
    del keep


def test_second_goal_is_rejected_while_one_runs(graph):
    _, helper = graph
    keep = publish_tool(helper, "tcpsuck")
    _, first = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 3.0})
    assert first.accepted
    _, second = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 3.0})
    assert not second.accepted
    wait_result(first)
    del keep


def test_cancel_returns_canceled(graph):
    _, helper = graph
    keep = publish_tool(helper, "tcpsuck")
    _, handle = send(helper, {"arm_id": "r", "object_id": "", "timeout_sec": 5.0})
    time.sleep(.3)
    handle.cancel_goal_async()
    assert wait_result(handle).reason == "canceled"
    del keep
```

- [ ] **Step 2: 写 `node.py`**

```python
"""ROS wrapper: inputs, capture-time TF, active-tool check, /solve_ik client and the detection action."""

from collections import deque
import json
import threading
import time

import numpy as np
import rclpy
from rclpy.action import ActionServer, CancelResponse, GoalResponse
from rclpy.callback_groups import MutuallyExclusiveCallbackGroup, ReentrantCallbackGroup
from rclpy.duration import Duration
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy, qos_profile_sensor_data
from rclpy.time import Time
from sensor_msgs.msg import CameraInfo, Image, JointState
from std_msgs.msg import String
from tf2_ros import Buffer, TransformListener

from realman_msgs.action import DetectSuctionTarget
from realman_msgs.srv import SolveIk

from .capture import CaptureNotReady, freeze_frame
from .config import default_config_root, load_settings
from .frames import from_pose
from .ik import DriverIkPort
from .pipeline import Canceled, DetectionOutcome, detect
from .vision import VisionClient

ACTION_NAME = "~/detect_suction_target"


class Pose6dPerceptionNode(Node):
    def __init__(self):
        super().__init__("pose6d_perception")
        self.settings = load_settings(default_config_root())
        profile = self.settings.profile
        self.arm = profile["arm"]
        self.vision = VisionClient(self.settings.raw["vision"])
        self.inputs = {name: deque(maxlen=30) for name in ("color", "depth", "color_info", "depth_info", "joints")}
        self.inputs_lock = threading.Lock()
        self.tool_state = None
        self.busy = threading.Lock()
        self.tf = Buffer(cache_time=Duration(seconds=60))
        self.tf_listener = TransformListener(self.tf, self)

        sensors = MutuallyExclusiveCallbackGroup()
        for name, topic_key, message_type in (("color", "color_topic", Image), ("depth", "depth_topic", Image),
                                              ("color_info", "color_info_topic", CameraInfo),
                                              ("depth_info", "depth_info_topic", CameraInfo),
                                              ("joints", "joint_topic", JointState)):
            self.create_subscription(message_type, profile[topic_key],
                                     lambda message, name=name: self._receive(name, message),
                                     qos_profile_sensor_data, callback_group=sensors)
        latched = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.create_subscription(String, f"/{self.arm}/coordinates/state", self._coordinates, latched,
                                 callback_group=sensors)
        self.services = ReentrantCallbackGroup()
        self.ik_client = self.create_client(SolveIk, f"/{self.arm}/solve_ik", callback_group=self.services)
        self.server = ActionServer(self, DetectSuctionTarget, ACTION_NAME, self._execute,
                                   goal_callback=self._accept, cancel_callback=lambda _: CancelResponse.ACCEPT,
                                   callback_group=ReentrantCallbackGroup())
        self.get_logger().info(
            f"pose6d perception ready: profile {profile['name']} arm {self.arm}, models {sorted(self.settings.models)}, "
            f"calibration {self.settings.calibration_problem or 'available'}")

    def _receive(self, name, message):
        with self.inputs_lock:
            self.inputs[name].append(message)

    def _coordinates(self, message):
        try:
            self.tool_state = json.loads(message.data)
        except ValueError:
            self.get_logger().warning("ignoring malformed coordinates/state message")

    def _accept(self, _goal):
        # One detection at a time; the lock is released when _execute returns.
        return GoalResponse.ACCEPT if self.busy.acquire(blocking=False) else GoalResponse.REJECT

    def _lookup(self, parent, child, stamp):
        tf = self.tf.lookup_transform(parent, child, Time(nanoseconds=stamp), timeout=Duration(seconds=.25))
        p, q = tf.transform.translation, tf.transform.rotation
        return from_pose([p.x, p.y, p.z], [q.w, q.x, q.y, q.z])

    def _solve(self, position, quaternion, seed):
        timeout = self.settings.raw["ik"]["service_timeout_sec"]
        if not self.ik_client.wait_for_service(timeout_sec=timeout):
            raise TimeoutError(f"/{self.arm}/solve_ik is not available")
        request = SolveIk.Request(reference_type=SolveIk.Request.BASE, reference_name="base",
                                  seed_joint_degrees=seed, pose_position_m=position, pose_quaternion_wxyz=quaternion)
        done = threading.Event()
        future = self.ik_client.call_async(request)
        future.add_done_callback(lambda _: done.set())
        if not done.wait(timeout):
            future.cancel()
            raise TimeoutError(f"/{self.arm}/solve_ik did not answer within {timeout} s")
        response = future.result()
        return response.success, response.api2_status, list(response.joint_degrees), response.message

    def _tool_problem(self):
        state = self.tool_state
        wanted = self.settings.tool_name
        if not isinstance(state, dict):
            return f"no /{self.arm}/coordinates/state received; cannot confirm the active tool is {wanted}"
        if state.get("current_tool") != wanted or state.get("tool_matched") is not True:
            return (f"active tool is {state.get('current_tool')} (matched={state.get('tool_matched')}); "
                    f"select {wanted} before detecting")
        return None

    def _capture(self, deadline, check_cancel):
        not_before = self.get_clock().now().nanoseconds
        problem = "waiting for RGB-D and a stationary arm"
        while time.monotonic() < deadline:
            check_cancel()
            with self.inputs_lock:
                streams = {name: list(values) for name, values in self.inputs.items()}
            try:
                return freeze_frame(streams, self.get_clock().now().nanoseconds, not_before, self.settings, self._lookup)
            except CaptureNotReady as error:
                problem = str(error)
            time.sleep(.02)
        raise TimeoutError(problem)

    def _execute(self, goal_handle):
        try:
            outcome = self._run(goal_handle)
        except Exception as error:  # never leave a goal without a result
            self.get_logger().error(f"detection crashed: {type(error).__name__}: {error}")
            outcome = DetectionOutcome("vision_failed", f"internal error: {type(error).__name__}: {error}")
        finally:
            self.busy.release()
        result = DetectSuctionTarget.Result()
        for key, value in outcome.__dict__.items():
            setattr(result, key, value)
        if outcome.reason == "canceled" and goal_handle.is_cancel_requested:
            goal_handle.canceled()
        else:
            goal_handle.succeed()
        level = self.get_logger().info if outcome.reason in ("ok", "no_object", "no_candidate") else self.get_logger().warning
        level(f"detection {outcome.reason}: {outcome.message}")
        return result

    def _run(self, goal_handle):
        goal = goal_handle.request
        if goal.arm_id != self.arm:
            return DetectionOutcome("invalid_goal", f"this node serves arm {self.arm}, not {goal.arm_id!r}")
        if not (goal.timeout_sec > 0 and np.isfinite(goal.timeout_sec)):
            return DetectionOutcome("invalid_goal", "timeout_sec must be positive and finite")
        if goal.object_id and goal.object_id not in self.settings.models:
            return DetectionOutcome("invalid_goal", f"unknown object_id {goal.object_id}")
        deadline = time.monotonic() + goal.timeout_sec

        def check_cancel():
            if goal_handle.is_cancel_requested:
                raise Canceled()
            if time.monotonic() > deadline:
                raise TimeoutError(f"detection exceeded timeout_sec {goal.timeout_sec}")

        def stage(name):
            feedback = DetectSuctionTarget.Feedback(stage=name)
            goal_handle.publish_feedback(feedback)

        try:
            problem = self._tool_problem()
            if problem:
                return DetectionOutcome("tool_mismatch", problem)
            stage("capture")
            try:
                frame = self._capture(min(deadline, time.monotonic() + self.settings.raw["capture"]["capture_timeout_sec"]),
                                      check_cancel)
            except TimeoutError as error:
                return DetectionOutcome("capture_failed", f"capture failed: {error}")
            return detect(frame, goal.object_id, self.settings, self.vision, DriverIkPort(self._solve),
                          on_stage=stage, check_cancel=check_cancel)
        except Canceled:
            return DetectionOutcome("canceled", "detection canceled")
        except TimeoutError as error:
            return DetectionOutcome("vision_failed", str(error))


def main():
    rclpy.init()
    node = Pose6dPerceptionNode()
    executor = MultiThreadedExecutor()
    executor.add_node(node)
    try:
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        executor.shutdown()
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
```

注：action 名 `~/detect_suction_target` 会展开成 `/pose6d_perception/detect_suction_target`，C++ 叶子用的就是这个完整名字。

- [ ] **Step 3: 写 launch 文件 `launch/pose6d_perception.launch.py`**

```python
from launch import LaunchDescription
from launch_ros.actions import Node


def generate_launch_description():
    # Configuration comes from REALMAN_CONFIG_ROOT/ros/pose6d_perception.yaml (see config.default_config_root).
    return LaunchDescription([
        Node(package="pose6d_perception", executable="pose6d_perception_node", name="pose6d_perception",
             output="screen", emulate_tty=True),
    ])
```

- [ ] **Step 4: 在 ROS 主机上构建并测试**

同步仓库，用 Task 0 的构建命令（`--packages-select realman_msgs pose6d_perception`），然后执行：

```bash
source /w/install/setup.bash && cd /w/repo/src/perception/pose6d_perception && ROS_DOMAIN_ID=231 ROS_LOCALHOST_ONLY=1 POSE6D_MODEL_ROOT=/tmp python3 -m pytest -q test
```

Expected：所有测试 PASS，包括 `test_node.py` 的 6 项。如果容器里的 Python 没装 `websockets.sync`（websockets < 11），`test_vision.py` 会报 ImportError，这时在提交信息里记下镜像里的版本，再按 Global Constraints 的约定处理。另外在 Mac 上再跑一次 `pytest -q test`：`test_node.py` 应该被 skip，其余全部通过。

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): serve DetectSuctionTarget from a ROS node with tool, capture and IK wiring"
```

---

### Task 9: BT 叶子 `DetectPose6dTarget`

**Files:**
- Create: `src/behavior/realman_bt/include/realman_bt/detect_pose6d_target_node.hpp`
- Create: `src/behavior/realman_bt/src/detect_pose6d_target_node.cpp`
- Create: `src/behavior/realman_bt/test/test_detect_pose6d_target_node.cpp`
- Modify: `src/behavior/realman_bt/CMakeLists.txt`（新增库 `perception_nodes`，链接进 executor 和 install，新增测试）
- Modify: `src/behavior/realman_bt/src/realman_bt_executor_node.cpp`（加 include 和注册）

**Interfaces:**
- Consumes：`realman_msgs::action::DetectSuctionTarget`、`requireRosNode`、`recordPolicyEvent`、`recordPolicyFailureReason`（`policy_task_blackboard.hpp`）、`kRosNodeBlackboardKey`（`move_j_node.hpp`）
- Produces：XML 标签 `DetectPose6dTarget`。端口：`arm_id`、`object_id`、`dry_run`、`timeout_sec`（输入）；`prepare_pose`、`prepare_joint_degrees`、`contact_pose`、`contact_joint_degrees`、`reason`（输出，都是 string）。另外导出纯函数 `formatPose(position, quaternion)` 和 `formatJoints(joints)`。

- [ ] **Step 1: 写头文件**

```cpp
#pragma once

#include <array>
#include <chrono>
#include <future>
#include <string>

#include "bt_core/leaf_node.hpp"
#include "rclcpp/rclcpp.hpp"
#include "rclcpp_action/rclcpp_action.hpp"
#include "realman_msgs/action/detect_suction_target.hpp"

namespace realman_bt {

// "x,y,z,qw,qx,qy,qz" (metres, quaternion w first), the format MoveL-style leaves will read.
std::string formatPose(const std::array<double, 3>& position, const std::array<double, 4>& quaternion_wxyz);
// "a,b,c,d,e,f" in degrees, the format MoveJ's joint_degrees port parses.
std::string formatJoints(const std::array<double, 6>& joints);

// Runs one 6D pose detection through /pose6d_perception/detect_suction_target and writes the
// selected suction target to the blackboard. Nothing moves.
//
// SUCCESS: reason=ok; all pose/joint outputs are written.
// FAILURE with reason no_object / no_candidate: the scene has nothing to pick (normal end of a loop).
// FAILURE otherwise: server missing/timeout, vision, calibration, tool or IK problems; the reason and
//   message also go to policy_failure_reason.
// Outputs are cleared at the start of every run, so a failure never leaves an old target behind.
// Halt cancels the goal and does not wait for its result.
// dry_run=true validates the ports, sends nothing and succeeds with empty outputs.
class DetectPose6dTargetNode final : public bt_core::ActionNode {
 public:
  using bt_core::ActionNode::ActionNode;
  using Action = realman_msgs::action::DetectSuctionTarget;
  using Client = rclcpp_action::Client<Action>;
  using GoalHandle = Client::GoalHandle;
  static constexpr const char* kActionName = "/pose6d_perception/detect_suction_target";
  // Extra time after timeout_sec for the server to deliver its own timeout result.
  static constexpr double kResultGraceSec = 2.0;

  static bt_core::PortsList providedPorts();
  bt_core::NodeStatus tick() override;
  void onHalted() override;

 private:
  bt_core::NodeStatus start();
  bt_core::NodeStatus poll();
  bt_core::NodeStatus fail(const std::string& reason);
  void writeOutputs(const std::string& prepare_pose, const std::string& prepare_joints,
                    const std::string& contact_pose, const std::string& contact_joints);
  void cancelGoal();
  void reset();

  rclcpp::Node* ros_node_{nullptr};
  Client::SharedPtr client_;
  Action::Goal goal_;
  bool started_{false};
  bool sent_{false};
  std::shared_future<GoalHandle::SharedPtr> goal_future_;
  GoalHandle::SharedPtr goal_handle_;
  std::shared_future<GoalHandle::WrappedResult> result_future_;
  std::chrono::steady_clock::time_point deadline_{};
};

}  // namespace realman_bt
```

- [ ] **Step 2: 写失败测试 `test/test_detect_pose6d_target_node.cpp`**

```cpp
#undef NDEBUG
#include <cassert>
#include <atomic>
#include <chrono>
#include <memory>
#include <string>
#include <thread>

#include "rclcpp/rclcpp.hpp"
#include "rclcpp_action/rclcpp_action.hpp"
#include "realman_bt/detect_pose6d_target_node.hpp"
#include "realman_bt/move_j_node.hpp"
#include "realman_bt/runtime_snapshot.hpp"

namespace {

using Node = realman_bt::DetectPose6dTargetNode;
using Action = Node::Action;
using ServerGoalHandle = rclcpp_action::ServerGoalHandle<Action>;

struct Fixture {
  bt_core::Blackboard::Ptr blackboard = bt_core::Blackboard::create();
  realman_bt::RuntimeDiagnostics diagnostics;

  bt_core::NodeConfig config(rclcpp::Node* ros_node, bool dry_run, const std::string& timeout = "3") {
    blackboard->set<rclcpp::Node*>(realman_bt::kRosNodeBlackboardKey, ros_node);
    blackboard->set<realman_bt::RuntimeDiagnostics*>(realman_bt::kRuntimeDiagnosticsBlackboardKey, &diagnostics);
    bt_core::NodeConfig result;
    result.blackboard = blackboard;
    result.port_values = {{"arm_id", "r"}, {"object_id", ""}, {"dry_run", dry_run ? "true" : "false"},
                          {"timeout_sec", timeout}};
    result.port_remap = {{"prepare_pose", "prepare_pose"}, {"prepare_joint_degrees", "prepare_joints"},
                         {"contact_pose", "contact_pose"}, {"contact_joint_degrees", "contact_joints"},
                         {"reason", "detect_reason"}};
    return result;
  }
  std::string read(const std::string& key) { return blackboard->get<std::string>(key).value_or("<unset>"); }
};

bt_core::NodeStatus tickUntilDone(Node& node, std::chrono::milliseconds limit) {
  const auto deadline = std::chrono::steady_clock::now() + limit;
  auto status = bt_core::NodeStatus::RUNNING;
  while (status == bt_core::NodeStatus::RUNNING && std::chrono::steady_clock::now() < deadline) {
    status = node.executeTick();
    std::this_thread::sleep_for(std::chrono::milliseconds(5));
  }
  return status;
}

struct ServerState {
  std::atomic<int> mode{0};  // 0 ok, 1 no_candidate, 2 hold until canceled
  std::atomic<int> cancels{0};
  std::atomic<int> goals{0};
};

}  // namespace

int main(int argc, char** argv) {
  assert(realman_bt::formatPose({{0.1, -0.2, 0.3}}, {{1, 0, 0, 0}}) == "0.1,-0.2,0.3,1,0,0,0");
  assert(realman_bt::formatJoints({{1, 2.5, -3, 4, 5, 6}}) == "1,2.5,-3,4,5,6");

  rclcpp::init(argc, argv);
  auto ros_node = std::make_shared<rclcpp::Node>("detect_pose6d_test");
  rclcpp::executors::MultiThreadedExecutor executor;
  executor.add_node(ros_node);
  std::thread spin([&executor]() { executor.spin(); });

  // Invalid ports fail before any ROS traffic.
  for (const auto& [port, value] : std::vector<std::pair<std::string, std::string>>{
           {"arm_id", "x"}, {"timeout_sec", "0"}, {"timeout_sec", "nan"}, {"dry_run", "maybe"}}) {
    Fixture f;
    auto config = f.config(ros_node.get(), false);
    config.port_values[port] = value;
    Node node("bad", config);
    assert(node.executeTick() == bt_core::NodeStatus::FAILURE);
    assert(!node.failureReason().empty());
  }

  // Dry run: SUCCESS, outputs written empty.
  {
    Fixture f;
    Node node("dry", f.config(ros_node.get(), true));
    assert(node.executeTick() == bt_core::NodeStatus::SUCCESS);
    assert(f.read("prepare_pose").empty() && f.read("contact_joints").empty());
  }

  // No server: waits until timeout_sec, then FAILURE with vision_failed.
  {
    Fixture f;
    Node node("no_server", f.config(ros_node.get(), false, "0.5"));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(node.failureReason().find("unavailable") != std::string::npos);
    assert(f.read("detect_reason") == "vision_failed");
  }

  ServerState state;
  auto server = rclcpp_action::create_server<Action>(
      ros_node, Node::kActionName,
      [&state](const rclcpp_action::GoalUUID&, std::shared_ptr<const Action::Goal> goal) {
        assert(goal->arm_id == "r");
        ++state.goals;
        return rclcpp_action::GoalResponse::ACCEPT_AND_EXECUTE;
      },
      [&state](const std::shared_ptr<ServerGoalHandle>) {
        ++state.cancels;
        return rclcpp_action::CancelResponse::ACCEPT;
      },
      [&state](const std::shared_ptr<ServerGoalHandle> handle) {
        std::thread([&state, handle]() {
          auto result = std::make_shared<Action::Result>();
          if (state.mode == 2) {
            while (!handle->is_canceling()) std::this_thread::sleep_for(std::chrono::milliseconds(5));
            result->reason = "canceled";
            handle->canceled(result);
            return;
          }
          if (state.mode == 1) {
            result->reason = "no_candidate";
            result->message = "nothing reachable";
          } else {
            result->reason = "ok";
            result->prepare_position_m = {0.1, 0.2, 0.3};
            result->prepare_quaternion_wxyz = {1, 0, 0, 0};
            result->prepare_joint_degrees = {1, 2, 3, 4, 5, 6};
            result->contact_position_m = {0.1, 0.2, 0.25};
            result->contact_quaternion_wxyz = {0, 1, 0, 0};
            result->contact_joint_degrees = {6, 5, 4, 3, 2, 1};
          }
          handle->succeed(result);
        }).detach();
      });

  // ok: SUCCESS and every output written.
  {
    Fixture f;
    Node node("ok", f.config(ros_node.get(), false));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    assert(f.read("prepare_pose") == "0.1,0.2,0.3,1,0,0,0");
    assert(f.read("prepare_joints") == "1,2,3,4,5,6");
    assert(f.read("contact_pose") == "0.1,0.2,0.25,0,1,0,0");
    assert(f.read("contact_joints") == "6,5,4,3,2,1");
    assert(f.read("detect_reason") == "ok");
  }

  // no_candidate: FAILURE, outputs cleared even though a previous run had filled them.
  {
    Fixture f;
    f.blackboard->set<std::string>("prepare_pose", "stale");
    state.mode = 1;
    Node node("empty", f.config(ros_node.get(), false));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(f.read("prepare_pose").empty());
    assert(f.read("detect_reason") == "no_candidate");
  }

  // Timeout: the leaf cancels the goal and fails.
  {
    Fixture f;
    state.mode = 2;
    const int before = state.cancels;
    Node node("slow", f.config(ros_node.get(), false, "0.3"));
    assert(tickUntilDone(node, std::chrono::seconds(8)) == bt_core::NodeStatus::FAILURE);
    assert(node.failureReason().find("timed out") != std::string::npos);
    const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (state.cancels == before && std::chrono::steady_clock::now() < until) {
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    assert(state.cancels > before);
  }

  // Halt: cancels the running goal.
  {
    Fixture f;
    state.mode = 2;
    const int before = state.cancels;
    Node node("halted", f.config(ros_node.get(), false, "10"));
    for (int i = 0; i < 40; ++i) {
      assert(node.executeTick() == bt_core::NodeStatus::RUNNING);
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    node.haltNode();
    const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (state.cancels == before && std::chrono::steady_clock::now() < until) {
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    assert(state.cancels > before);
  }

  executor.cancel();
  spin.join();
  rclcpp::shutdown();
  return 0;
}
```

注：如果 bt_core 里的 halt 入口不叫 `haltNode()`，先执行 `grep -n "void halt" third_party/behavior_tree_cpp/bt_core/include/bt_core/tree_node.hpp` 查到实际名字，再替换。`test_rotate_joint_node.cpp` 里调 halt 的写法可以作参考。

- [ ] **Step 3: 写 `src/detect_pose6d_target_node.cpp`**

```cpp
#include "realman_bt/detect_pose6d_target_node.hpp"

#include <cmath>
#include <sstream>

#include "realman_bt/policy_task_blackboard.hpp"

namespace realman_bt {

namespace {
template <std::size_t N>
std::string join(const std::array<double, N>& values) {
  std::ostringstream out;
  out.precision(10);
  for (std::size_t i = 0; i < N; ++i) out << (i ? "," : "") << values[i];
  return out.str();
}
bool isBoolLiteral(const std::string& value) {
  return value == "true" || value == "false" || value == "1" || value == "0";
}
}  // namespace

std::string formatPose(const std::array<double, 3>& position, const std::array<double, 4>& quaternion_wxyz) {
  return join(position) + "," + join(quaternion_wxyz);
}

std::string formatJoints(const std::array<double, 6>& joints) { return join(joints); }

bt_core::PortsList DetectPose6dTargetNode::providedPorts() {
  return bt_core::makePorts(
      bt_core::InputPort<std::string>("arm_id", "r", "Arm whose wrist camera and suction tool are used: l, m or r"),
      bt_core::InputPort<std::string>("object_id", "", "Model id; empty uses default_object_id"),
      bt_core::InputPort<bool>("dry_run", "true", "Validate ports only; send no goal"),
      bt_core::InputPort<double>("timeout_sec", "60", "Whole detection budget in seconds"),
      bt_core::OutputPort<std::string>("prepare_pose", "Prepare TCP pose x,y,z,qw,qx,qy,qz in base (m)"),
      bt_core::OutputPort<std::string>("prepare_joint_degrees", "Prepare joints a,b,c,d,e,f (deg), MoveJ format"),
      bt_core::OutputPort<std::string>("contact_pose", "Contact TCP pose x,y,z,qw,qx,qy,qz in base (m)"),
      bt_core::OutputPort<std::string>("contact_joint_degrees", "Contact joints a,b,c,d,e,f (deg)"),
      bt_core::OutputPort<std::string>("reason", "DetectSuctionTarget result reason"));
}

void DetectPose6dTargetNode::writeOutputs(const std::string& prepare_pose, const std::string& prepare_joints,
                                          const std::string& contact_pose, const std::string& contact_joints) {
  setOutput<std::string>("prepare_pose", prepare_pose);
  setOutput<std::string>("prepare_joint_degrees", prepare_joints);
  setOutput<std::string>("contact_pose", contact_pose);
  setOutput<std::string>("contact_joint_degrees", contact_joints);
}

bt_core::NodeStatus DetectPose6dTargetNode::fail(const std::string& reason) {
  setFailureReason(reason);
  recordPolicyFailureReason(blackboard(), reason);
  recordPolicyEvent(blackboard(), "ERROR", name(), "detect", reason);
  if (ros_node_) RCLCPP_ERROR(ros_node_->get_logger(), "[%s] %s", name().c_str(), reason.c_str());
  reset();
  return bt_core::NodeStatus::FAILURE;
}

bt_core::NodeStatus DetectPose6dTargetNode::start() {
  try {
    ros_node_ = &requireRosNode(blackboard());
  } catch (const std::exception& error) {
    setFailureReason(error.what());
    return bt_core::NodeStatus::FAILURE;
  }
  writeOutputs("", "", "", "");
  setOutput<std::string>("reason", "");
  const auto dry_literal = config().port_values.find("dry_run");
  if (dry_literal != config().port_values.end() && !isBoolLiteral(dry_literal->second)) {
    return fail("dry_run must be true or false");
  }
  const auto arm = getInput<std::string>("arm_id").value_or("r");
  if (arm != "l" && arm != "m" && arm != "r") return fail("arm_id must be l, m or r");
  const auto timeout = getInput<double>("timeout_sec");
  if (!timeout.has_value() || !std::isfinite(timeout.value()) || timeout.value() <= 0) {
    return fail("timeout_sec must be a positive finite number");
  }
  if (getInput<bool>("dry_run").value_or(true)) {
    recordPolicyEvent(blackboard(), "INFO", name(), "detect", "dry-run: no detection goal sent");
    return bt_core::NodeStatus::SUCCESS;
  }
  goal_ = Action::Goal();
  goal_.arm_id = arm;
  goal_.object_id = getInput<std::string>("object_id").value_or("");
  goal_.timeout_sec = timeout.value();
  if (!client_) {
    client_ = rclcpp_action::create_client<Action>(
        ros_node_->get_node_base_interface(), ros_node_->get_node_graph_interface(),
        ros_node_->get_node_logging_interface(), ros_node_->get_node_waitables_interface(), kActionName);
  }
  deadline_ = std::chrono::steady_clock::now() +
              std::chrono::duration_cast<std::chrono::steady_clock::duration>(
                  std::chrono::duration<double>(timeout.value() + kResultGraceSec));
  started_ = true;
  recordPolicyEvent(blackboard(), "INFO", name(), "detect", std::string("waiting for ") + kActionName);
  return poll();
}

bt_core::NodeStatus DetectPose6dTargetNode::poll() {
  using namespace std::chrono_literals;
  if (std::chrono::steady_clock::now() > deadline_) {
    if (!sent_) {
      setOutput<std::string>("reason", "vision_failed");
      return fail(std::string("vision_failed: action server ") + kActionName + " unavailable");
    }
    cancelGoal();
    setOutput<std::string>("reason", "vision_failed");
    return fail("pose6d detection timed out after " + std::to_string(goal_.timeout_sec) + " s");
  }
  if (!sent_) {
    if (!client_->wait_for_action_server(0ms)) return bt_core::NodeStatus::RUNNING;
    goal_future_ = client_->async_send_goal(goal_);
    sent_ = true;
    return bt_core::NodeStatus::RUNNING;
  }
  if (!goal_handle_) {
    if (goal_future_.wait_for(0ms) != std::future_status::ready) return bt_core::NodeStatus::RUNNING;
    goal_handle_ = goal_future_.get();
    if (!goal_handle_) {
      setOutput<std::string>("reason", "vision_failed");
      return fail("pose6d detection goal rejected (another detection is running)");
    }
    result_future_ = client_->async_get_result(goal_handle_);
  }
  if (result_future_.wait_for(0ms) != std::future_status::ready) return bt_core::NodeStatus::RUNNING;
  const auto wrapped = result_future_.get();
  if (!wrapped.result) {
    setOutput<std::string>("reason", "vision_failed");
    return fail("pose6d detection returned no result");
  }
  const auto& result = *wrapped.result;
  setOutput<std::string>("reason", result.reason);
  if (wrapped.code == rclcpp_action::ResultCode::SUCCEEDED && result.reason == "ok") {
    writeOutputs(formatPose(result.prepare_position_m, result.prepare_quaternion_wxyz),
                 formatJoints(result.prepare_joint_degrees),
                 formatPose(result.contact_position_m, result.contact_quaternion_wxyz),
                 formatJoints(result.contact_joint_degrees));
    const std::string detail = "target " + result.instance_id + " / " + result.suction_grasp_id + ": " + result.message;
    recordPolicyEvent(blackboard(), "INFO", name(), "detect", detail);
    RCLCPP_INFO(ros_node_->get_logger(), "[%s] %s", name().c_str(), detail.c_str());
    reset();
    return bt_core::NodeStatus::SUCCESS;
  }
  if (result.reason == "no_object" || result.reason == "no_candidate") {
    const std::string detail = result.reason + ": " + result.message;
    setFailureReason(detail);
    recordPolicyEvent(blackboard(), "INFO", name(), "detect", detail);
    RCLCPP_INFO(ros_node_->get_logger(), "[%s] %s", name().c_str(), detail.c_str());
    reset();
    return bt_core::NodeStatus::FAILURE;
  }
  return fail(result.reason + ": " + result.message);
}

bt_core::NodeStatus DetectPose6dTargetNode::tick() { return started_ ? poll() : start(); }

void DetectPose6dTargetNode::cancelGoal() {
  if (!client_) return;
  if (goal_handle_) {
    (void)client_->async_cancel_goal(goal_handle_);
  } else if (sent_) {
    // The goal response is still pending. The server runs one detection at a time, so cancelling
    // all of its goals can only hit ours.
    (void)client_->async_cancel_all_goals();
  }
}

void DetectPose6dTargetNode::onHalted() {
  if (started_) {
    cancelGoal();
    recordPolicyEvent(blackboard(), "INFO", name(), "detect", "halted: detection goal canceled");
  }
  reset();
}

void DetectPose6dTargetNode::reset() {
  started_ = false;
  sent_ = false;
  goal_handle_.reset();
  goal_future_ = {};
  result_future_ = {};
}

}  // namespace realman_bt
```

- [ ] **Step 4: 改 CMake 和 executor**

在 `src/behavior/realman_bt/CMakeLists.txt` 里，紧接 `move_j_nodes` 那段 `ament_target_dependencies(...)` 之后加上：

```cmake
add_library(perception_nodes src/detect_pose6d_target_node.cpp)
target_include_directories(perception_nodes PUBLIC
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
  $<INSTALL_INTERFACE:include>)
target_compile_features(perception_nodes PUBLIC cxx_std_17)
target_link_libraries(perception_nodes runtime_snapshot bt::core)
ament_target_dependencies(perception_nodes rclcpp rclcpp_action realman_msgs)
```

在 `target_link_libraries(realman_bt_executor motion_monitor_nodes)` 后面加一行 `target_link_libraries(realman_bt_executor perception_nodes)`。在 `install(TARGETS move_j_nodes ...` 的目标列表里加上 `perception_nodes`。在 `if(BUILD_TESTING)` 块里加上：

```cmake
  add_executable(test_detect_pose6d_target_node test/test_detect_pose6d_target_node.cpp)
  target_include_directories(test_detect_pose6d_target_node PRIVATE
    "${BT_VENDOR_ROOT}" "${BT_VENDOR_ROOT}/bt_nodes")
  target_link_libraries(test_detect_pose6d_target_node perception_nodes move_j_nodes)
  ament_target_dependencies(test_detect_pose6d_target_node rclcpp rclcpp_action realman_msgs)
  add_test(NAME test_detect_pose6d_target_node COMMAND test_detect_pose6d_target_node)
  set_tests_properties(test_detect_pose6d_target_node PROPERTIES
    TIMEOUT 60 ENVIRONMENT "ROS_DOMAIN_ID=224;ROS_LOCALHOST_ONLY=1")
```

`policy_task_blackboard.hpp` 依赖 `policy_task_config.hpp` 和 `retry_unless_fault_node.hpp`。如果链接时报 `policy_task_core` 里的符号找不到，就把 `policy_task_core` 也加进 `perception_nodes` 的 `target_link_libraries`。

在 `src/behavior/realman_bt/src/realman_bt_executor_node.cpp` 的 include 区加 `#include "realman_bt/detect_pose6d_target_node.hpp"`，并在 `registerNodeType<WhiteObjectsRemainNode>("WhiteObjectsRemain");` 后面加一行：

```cpp
  factory_.registerNodeType<DetectPose6dTargetNode>("DetectPose6dTarget");
```

- [ ] **Step 5: 在 ROS 主机上构建并跑测试**

同步仓库，用 Task 0 的构建命令（`--packages-select realman_msgs realman_bt`，`CMAKE_BUILD_TYPE=Release`），然后执行：

```bash
cd /w/build/realman_bt && ctest -R '^test_detect_pose6d_target_node$' --output-on-failure --timeout 60
```

Expected：`100% tests passed`。再做一次变异检查（memory `realman-bt-cpp-test-recipe` 的做法）：在 scratch 副本里把 `cancelGoal()` 的函数体改成直接 `return;`，重新构建、重跑，应该在 timeout 或 halt 那段断言上失败；确认后恢复原文件。

- [ ] **Step 6: 跑一遍 realman_bt 已有的测试，确认没有破坏别的东西**

```bash
cd /w/build/realman_bt && ctest --timeout 20 --output-on-failure 2>&1 | tail -15
```

Expected：除了 memory 里记录的、本来在 main 上就失败的测试以外，没有新增失败。`test_control_pick_tree` 会检查 executor 注册的标签都有文档；如果它因为新标签失败，就把 Task 11 里的 node-docs 改动提前到这里一起做。

- [ ] **Step 7: Commit**

```bash
git add src/behavior/realman_bt
git commit -m "feat(bt): add DetectPose6dTarget leaf that writes the suction target to the blackboard"
```

---

### Task 10: Compose 服务

**Files:**
- Modify: `config/docker/compose.yaml`（在 `policy_bridge` 服务后面加）

- [ ] **Step 1: 加服务**

```yaml
  # 6D pose perception: serves /pose6d_perception/detect_suction_target for the DetectPose6dTarget
  # leaf. Needs the wrist RGB-D topics, hand-eye values in config/ros/camera_extrinsics.yaml, and the
  # YOLO/SAM2/WAPR GPU services on 127.0.0.1:8093/8094/8092 (separate repositories, not started here).
  # Opt-in: docker compose --profile pose6d up -d pose6d_perception
  pose6d_perception:
    <<: *realman-common
    profiles: [pose6d]
    environment:
      REALMAN_CONFIG_ROOT: /opt/rm65_ws/config
      POSE6D_MODEL_ROOT: /models
    volumes:
      - ./config:/opt/rm65_ws/config:ro
      - ${POSE6D_MODEL_DIR:-../pose6d-models}:/models:ro
    command:
      - ros2
      - launch
      - pose6d_perception
      - pose6d_perception.launch.py
```

如果 `*realman-common` 已经定义了 `environment` 或 `volumes`，YAML 的合并键会让这里的值**覆盖**掉那边的整个键，而不是追加。所以要先执行 `sed -n 4,76p config/docker/compose.yaml`，把 common 里已有的 environment 条目和 volume 条目都复制过来，再加上面这两条。

- [ ] **Step 2: 校验**

```bash
docker compose -f config/docker/compose.yaml --profile pose6d config --services | grep pose6d_perception
```

Expected：输出 `pose6d_perception`。Mac 上没装 docker 的话，在 ROS 主机上执行。

- [ ] **Step 3: Commit**

```bash
git add config/docker/compose.yaml
git commit -m "feat(docker): add opt-in pose6d_perception service"
```

---

### Task 11: 文档 + spec 修订

**Files:**
- Create: `website/docs/development/pose6d-perception.md`
- Modify: `website/docs/.vitepress/theme/bt/node-docs.ts`、`website/docs/development/behavior-tree-nodes.md`、`website/docs/reference/ros-interfaces.md`、`website/docs/reference/configuration.md`、`website/tests/site.spec.ts`、侧边栏配置（`grep -rn "policy-task" config/website/*.mts website/docs/.vitepress/*.mts` 找到侧边栏所在文件）
- Modify: `.agents/skills/developing-realman-behavior-trees/SKILL.md`（节点清单）
- Modify: `docs/superpowers/specs/2026-12-03-pose6d-perception-bt-design.md`

- [ ] **Step 1: 修订 spec**

在 spec 里：
- reason 列表里加上 `tool_mismatch`；
- 接触位的说明改成"接触位 TCP（沿法向压入 `contact_offset_m`）"；
- 在"错误处理"一节加一条：IK 按控制器当前工具求解，active tool 不是 `tcpsuck` 时返回 `tool_mismatch`；
- 在"未决事项"里加一条：main 的腕部相机目前 `wrist_cameras.mode: color`，因为 USB 拓扑的限制，彩色和深度两路互斥，所以现场暂时拿不到深度图，capture 会返回 `capture_failed`。要在现场跑起来，得先解决深度流，或者改用别的 RGB-D 源。

- [ ] **Step 2: node-docs.ts 条目**

在 `WhiteObjectsRemain` 条目后面加：

```ts
  DetectPose6dTarget: {
    category: "action",
    summary: "调用 6D 位姿识别（/pose6d_perception/detect_suction_target）：采集一帧腕部 RGB-D，YOLO+SAM2 分割，WAPR 估计位姿，筛选吸取点（下压角、工作区、吸盘通道碰撞、IK），选 BASE 系接触点最高的目标。不运动。",
    success: "reason=ok，把准备位/接触位的位姿和关节角写到黑板",
    failure: "no_object / no_candidate：场景里没有可吸的目标（正常结束循环）；其他 reason（视觉服务、标定、工具、IK、超时）还会写 policy_failure_reason",
    running: "等待识别结果（不超过 timeout_sec + 2 s）",
    halt: "取消识别 goal，不等结果",
    blackboard: "prepare_pose / contact_pose 为 x,y,z,qw,qx,qy,qz；prepare_joint_degrees / contact_joint_degrees 可直接接 MoveJ joint_degrees；每次运行开头先清空",
    page: "./pose6d-perception#行为树叶子-detectpose6dtarget",
  },
```

- [ ] **Step 3: 写 `website/docs/development/pose6d-perception.md`**

页面包含下面几节，内容取自 spec 和本计划，不新造事实：
1. `# 6D 位姿识别`：一段话说明它是什么、不做什么（不运动、不负责吸气）。
2. `## 数据流`：放 spec 里的架构图。
3. `## 前提条件`：
   - 腕部深度流：写明当前 `mode: color` 的限制；
   - 手眼外参 `camera_extrinsics.yaml` 和 skip-worktree 的用法；
   - `tcpsuck` 需要是控制器当前工具；
   - 三个视觉服务的端口和仓库；
   - 模型目录 `POSE6D_MODEL_DIR`。
4. `## Action 接口 DetectSuctionTarget`：goal/result 字段表和 reason 表，每个 reason 说明触发条件。
5. `## 行为树叶子 DetectPose6dTarget`：端口表、返回状态，再给一个 XML 示例：

```xml
<Sequence name="pose6d_pick_prepare">
  <DetectPose6dTarget arm_id="r" dry_run="{dry_run}" timeout_sec="60"
                      prepare_joint_degrees="{suction_prepare_joints}"
                      contact_pose="{suction_contact_pose}"/>
  <MoveJ arm_id="r" dry_run="{dry_run}" joint_degrees="{suction_prepare_joints}"
         velocity_percent="10" timeout_sec="30"/>
</Sequence>
```

   示例后面加一句提醒：MoveJ 到准备位走的是关节空间，路径不保证是直线；接触段需要以后的 MoveL 叶子，本次不提供。
6. `## 配置`：逐节说明 `pose6d_perception.yaml`。
7. `## 启动与验证`：启动命令 `docker compose --profile pose6d up -d pose6d_perception`；只读验证用 `ros2 action send_goal /pose6d_perception/detect_suction_target realman_msgs/action/DetectSuctionTarget "{arm_id: r, object_id: '', timeout_sec: 60}" --feedback`。
8. `## 限制`：碰撞检查只看接触点法向 10–100 mm 的深度通道，基于采集帧，不含整臂；识别成功不保证位姿一定正确；逐候选调用 `/solve_ik` 的耗时还没有实测。

- [ ] **Step 4: 其余文档**

- `behavior-tree-nodes.md`：在节点表里加一行 `DetectPose6dTarget`，链接到新页面；
- `ros-interfaces.md`：加 `DetectSuctionTarget`，以及 action 名 `/pose6d_perception/detect_suction_target`；
- `configuration.md`：加 `pose6d_perception.yaml` 和 `camera_extrinsics.yaml` 两行；
- `site.spec.ts`：在路由列表里加 `/development/pose6d-perception`，格式照着相邻条目；
- 侧边栏：在 `policy-task` 附近加上新页面；
- 技能 `SKILL.md`：节点清单里加 `DetectPose6dTarget`，一句话说明用途并链接到文档。

- [ ] **Step 5: 构建并测试站点**

```bash
cd website && npm ci && npm run build && npx playwright test -c ../config/website tests/site.spec.ts
```

Expected：构建成功，site.spec 全部通过（包括检查每个注册节点都有 node-docs 的用例）。

- [ ] **Step 6: Commit**

```bash
git add website .agents/skills/developing-realman-behavior-trees docs/superpowers/specs config/website
git commit -m "docs(pose6d): document 6D pose perception, its action and the DetectPose6dTarget leaf"
```

---

### Task 12: 收尾检查

- [ ] **Step 1: 全量测试**

- Mac：`cd src/perception/pose6d_perception && /tmp/pose6d-venv/bin/python -m pytest -q test`，`test_node.py` 应该 skip，其余全部通过。
- ROS 主机：同步仓库，构建 `realman_msgs pose6d_perception realman_bt`，跑 `colcon test --packages-select pose6d_perception realman_bt --ctest-args --timeout 20 && colcon test-result --verbose`。逐条记录失败项，并和 memory 里"main 上本来就红"的那份清单比对。
- 代码风格：`ruff check --config config/python/ruff.toml src/perception`，用 Mac venv（先 `pip install ruff`）。

- [ ] **Step 2: 照着 spec 自查**

对 spec 的每一节，确认都能指到实现它的提交。验收标准里的"现场只读验证"这次做不了：缺深度流、缺视觉服务、缺手眼标定。在 PR 描述里把它列为未完成，不要写成"已验证"。

- [ ] **Step 3: 推送分支，开 PR**

只有用户确认后才执行。PR 描述里要写清三点：
- 本次范围：只做识别，不运动；
- 前提条件：深度流、标定、视觉服务、`tcpsuck`；
- 测试矩阵：Mac 上跑了什么、ROS 主机上跑了什么、哪些还没验证。
