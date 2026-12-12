# pose6d clutter grasps Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pick grasps in a cluttered bin by checking the real open-gripper shape against depth (target's own
points excluded), rejecting covered objects, checking a configured bin, clearing the pile top-down, and letting
the generator place the contact nearer the fingertips.

**Architecture:** Three new ROS-free modules in `pose6d_perception` (`gripper_sweep.py` ray test,
`object_render.py` posed-mesh z-buffer, `bin_check.py` oriented-box SAT) replace the corridor cylinder on the
table path only. The generator gains pad offsets (`pad_offset_m`), which detection, the bin check and the web
preview honour. The debug bundle gains `depth.npz` and a `replay` CLI for offline tuning.

**Tech Stack:** Python 3.10, numpy, OpenCV (`cv2`), pytest; TypeScript + three.js (web preview), Vite.

**Spec:** `docs/superpowers/specs/2026-12-09-pose6d-clutter-grasps-design.md` (read §0–§6 before starting).

## Global Constraints

- Worktree `/Users/miakho/Organizations/realman_pi-clutter-grasps`, branch `feat/pose6d-clutter-grasps`
  (based on `feat/pose6d-grasp-tables`, PR #141). All paths below are relative to the worktree root.
- Grasp frame G: +y closing, +z approach toward the fingertips, origin between the pads; `T_grasp_tcp` is
  identity. The gripper body sits `pad_offset_m` back along −z: TCP = `T_C_G · Tz(−pad_offset_m)`.
- Defaults (exact): `pad_offsets_m` `[0.0, 0.010, 0.020]`; tip penalty `score × (1 − 0.3 · offset / (pad_length_m/2))`;
  `self_mask_dilation_px` 5; `self_tolerance_m` 0.004; `cover_tolerance_m` 0.006; `cover_minimum_pixels` 30;
  `near_plane_m` 0.05; bin `margin_m` 0.010, `floor_margin_m` 0.003; tilt bins 10°; `table_check_limit` 20.
- Reason codes (exact): `GRASP_PATH_COLLISION` (rejected_by key `GRASP_PATH_COLLISION:finger|palm|wrist`),
  `DEPTH_MISSING_OR_OCCLUDED`, `BIN_COLLISION` (key `BIN_COLLISION:<wall>`, walls `floor`, `wall_x_neg`,
  `wall_x_pos`, `wall_y_neg`, `wall_y_pos`, `prepare_outside_bin`), `OBJECT_COVERED`, `POSE_OUTSIDE_IMAGE`.
- No rclpy in the new modules; `cv2` imported inside functions (matching `debug_bundle.py`).
- Contact-disc path (`grasp_collision.check_grasp_path`, `screen_gripper_grasps`) is unchanged.
- Never put private IPs, hostnames or secrets in docs/config. Docs are part of the feature (CLAUDE.md).
- Every commit message ends with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

**Test commands** (run from the worktree root):

- Tables: `(cd src/perception/pose6d_grasp_tables && PYTHONPATH=. python3 -m pytest -q -p no:cacheprovider <files>)`
- Perception: `(cd src/perception/pose6d_perception && PYTHONPATH=".:../pose6d_grasp_tables" python3 -m pytest -q -p no:cacheprovider <files>)`
- Web: `(cd src/driver/realman_web_control && PYTHONPATH=".:../../perception/pose6d_grasp_tables" python3 -m pytest -q -p no:cacheprovider <files>)`

## File Structure

| File | Responsibility |
|---|---|
| `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/gripper_model.py` | `classify(..., offsets)`, new `boxes_G(opening, offset)` (shared shape) |
| `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/generator.py` | `pad_offsets_m` param, per-offset classification, tip penalty, offset rows |
| `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/fixtures.py` | `box_obj(center=)`, `hand_built_table(pad_offsets=)` |
| `src/perception/pose6d_perception/pose6d_perception/gripper_sweep.py` (new) | swept boxes, ray/slab test against depth |
| `src/perception/pose6d_perception/pose6d_perception/scene_fixtures.py` (new) | synthetic box scenes for tests |
| `src/perception/pose6d_perception/pose6d_perception/object_render.py` (new) | dense samples, z-buffer render, self pixels, covered check, top z, clutter config |
| `src/perception/pose6d_perception/pose6d_perception/bin_check.py` (new) | bin config, wall OBBs, SAT, prepare-in-opening |
| `src/perception/pose6d_perception/pose6d_perception/table_screening.py` | sweep + bin + tilt order + offset-aware TCP |
| `src/perception/pose6d_perception/pose6d_perception/grasp_screening.py` | `wrist_boxes` validation |
| `src/perception/pose6d_perception/pose6d_perception/config.py` | `mesh_path`, profile `bin`, clutter keys |
| `src/perception/pose6d_perception/pose6d_perception/pipeline.py` | render/covered/self per instance, top-z ranking |
| `src/perception/pose6d_perception/pose6d_perception/selection.py` | Chinese texts for the new reasons |
| `src/perception/pose6d_perception/pose6d_perception/debug_bundle.py` | `depth.npz`, report fields, overlays |
| `src/perception/pose6d_perception/pose6d_perception/replay.py` (new) | offline replay CLI |
| `src/driver/realman_web_control/realman_web_control/pose6d_models.py`, `web/src/pose6d_models.ts`, `web/src/pose6d.ts` | preview offset, reason texts |
| `config/ros/pose6d_perception.yaml` | new keys |
| `website/docs/development/pose6d-grasp-tables.md` | "堆叠场景" section |

---

### Task 1: Pad offsets in the gripper model, generator and preview

**Files:**
- Modify: `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/gripper_model.py`
- Modify: `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/generator.py` (`GeneratorParams`, `generate`)
- Modify: `src/perception/pose6d_grasp_tables/pose6d_grasp_tables/fixtures.py`
- Modify: `src/driver/realman_web_control/realman_web_control/pose6d_models.py:391-393`
- Modify: `src/driver/realman_web_control/web/src/pose6d_models.ts` (`PreviewGrasp` type near line 14, matrix near line 203)
- Modify: `config/ros/pose6d_perception.yaml` (`grasp_tables:`)
- Test: `src/perception/pose6d_grasp_tables/test/test_generator.py`, `src/driver/realman_web_control/test/test_pose6d_models.py`

**Interfaces:**
- Produces: `GripperModel.classify(points_G, widths, openings, offsets=None) -> (reasons, entry)`;
  `GripperModel.boxes_G(opening: float, offset: float = 0.0) -> {"finger_pos"|"finger_neg"|"palm": (lo ndarray(3), hi ndarray(3))}`;
  `GeneratorParams.pad_offsets_m: tuple[float, ...]`; `fixtures.box_obj(sx, sy, sz, center=(0,0,0))`;
  `fixtures.hand_built_table(..., pad_offsets=None)`; preview grasps carry `"pad_offset_m"`.

- [ ] **Step 1: Write the failing tests** — append to `src/perception/pose6d_grasp_tables/test/test_generator.py`
  (add `from dataclasses import asdict` to the imports):

```python
def test_classify_moves_the_body_back_by_the_pad_offset():
    widths, openings = np.array([.03, .03]), np.array([.04, .04])
    points = np.zeros((2, 1, 3))
    points[:, 0] = [0, .025, .025]          # in the open finger slab, 25 mm past the grasp centre
    reasons, entry = GRIPPER.classify(points, widths, openings, np.array([0.0, .01]))
    assert reasons.tolist() == ["finger_overlaps_object_when_open", ""]   # tip at 30 mm vs 20 mm
    assert entry.tolist() == [0.0, 0.0]


def test_boxes_match_classify_and_follow_the_offset():
    boxes = GRIPPER.boxes_G(.04, .01)
    lo, hi = boxes["finger_pos"]
    assert np.allclose(lo, [-.0115, .02, -.133]) and np.allclose(hi, [.0115, .032, .02])
    lo, hi = boxes["finger_neg"]
    assert np.allclose(lo, [-.0115, -.032, -.133]) and np.allclose(hi, [.0115, -.02, .02])
    lo, hi = boxes["palm"]
    assert np.allclose(lo, [-.0375, -.0375, -.26]) and np.allclose(hi, [.0375, .0375, -.133])


def test_params_read_and_check_pad_offsets():
    assert GeneratorParams().pad_offsets_m == (0.0, .01, .02)
    assert GeneratorParams.from_config({"pad_offsets_m": [0, .015]}).pad_offsets_m == (0.0, .015)
    for bad in ([], [.01, 0], [.03], [0, 0], "0.01", [0, float("nan")], [0, .01, .02, .022, .024, .026]):
        with pytest.raises(ValueError, match="pad_offsets_m"):
            GeneratorParams.from_config({"pad_offsets_m": bad})


def test_offset_rows_share_the_pose_and_pay_a_tip_penalty(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.03, .05, .02))
    grasps, report = generate(vertices, faces, GRIPPER, FAST)
    ok = passing(grasps)
    assert report["passing"] == len(ok)
    offsets = set(np.round(grasps["pad_offset_m"][ok], 6))
    assert offsets <= {0.0, .01, .02} and len(offsets) > 1
    by_pose = {}
    for k in ok:
        key = tuple(np.round(grasps["T_O_G"][k].ravel(), 9))
        by_pose.setdefault(key, {})[round(float(grasps["pad_offset_m"][k]), 6)] = float(grasps["score"][k])
    pairs = [scores for scores in by_pose.values() if 0.0 in scores and .01 in scores]
    assert pairs
    for scores in pairs:
        assert math.isclose(scores[.01], scores[0.0] * (1 - .3 * .01 / .03), rel_tol=1e-9)


def test_a_single_zero_offset_keeps_every_row_centred(tmp_path):
    vertices, faces = mesh(tmp_path, box_obj(.03, .05, .02))
    params = GeneratorParams(**{**asdict(FAST), "pad_offsets_m": (0.0,)})
    grasps, _ = generate(vertices, faces, GRIPPER, params)
    assert len(grasps["pad_offset_m"]) > 0 and np.all(grasps["pad_offset_m"] == 0)
```

- [ ] **Step 2: Run them to verify they fail**

Run: Tables command with `test/test_generator.py`
Expected: FAIL — `classify() takes 4 positional arguments`, `'GripperModel' object has no attribute 'boxes_G'`, `pad_offsets_m`.

- [ ] **Step 3: Implement `GripperModel`** — in `gripper_model.py` replace `classify` and add `boxes_G`:

```python
    def classify(self, points_G: np.ndarray, widths: np.ndarray, openings: np.ndarray, offsets=None):
        """Per grasp k: the collision reason ('' when clear) and the entry depth.

        ``points_G`` (K, N, 3) are object surface points in each grasp's G frame; ``widths`` the contact widths and
        ``openings`` the open jaw gaps. ``offsets`` (K,) are the pad offsets: the gripper body sits that far back
        along -z, so the contact at G is that far from the pad centre toward the fingertip. The entry depth is how
        far object points reach back (toward -z) from G inside the jaw column |x| <= pad/2, |y| <= opening/2;
        0 when nothing is behind the grasp centre. It does not depend on the offset.
        """
        x, y, z = points_G[..., 0], points_G[..., 1], points_G[..., 2]
        shift = np.zeros(len(points_G)) if offsets is None else np.asarray(offsets, dtype=np.float64)
        zb = z + shift[:, None]                       # z in the gripper body frame (pad centre at 0)
        ax, ay = np.abs(x), np.abs(y)
        inner = 0.5 * np.asarray(openings, dtype=np.float64)[:, None]
        half_width = 0.5 * np.asarray(widths, dtype=np.float64)[:, None]
        in_pad_x = ax <= 0.5 * self.pad_width_m
        closing = (in_pad_x & (np.abs(zb) <= 0.5 * self.pad_length_m)
                   & (ay > half_width + CONTACT_TOLERANCE_M) & (ay < inner))
        finger = (in_pad_x & (zb >= -self.palm_face_m) & (zb <= 0.5 * self.pad_length_m)
                  & (ay >= inner) & (ay <= inner + self.finger_thickness_m))
        palm = ((ax <= self.palm_half_m) & (ay <= self.palm_half_m)
                & (zb <= -self.palm_face_m) & (zb >= -self.palm_back_m))
        reasons = np.full(len(points_G), "", dtype="<U40")
        reasons[closing.any(axis=1)] = "closing_blocked"
        reasons[finger.any(axis=1)] = "finger_overlaps_object_when_open"
        reasons[palm.any(axis=1)] = "palm_object_clearance"
        column = in_pad_x & (ay <= inner) & (z <= 0)
        entry = np.where(column, -z, 0.0).max(axis=1)
        return reasons, entry

    def boxes_G(self, opening: float, offset: float = 0.0) -> dict:
        """Open-jaw finger and palm boxes in G as {name: (lo, hi)}: the shapes ``classify`` tests against."""
        inner, thickness = 0.5 * float(opening), self.finger_thickness_m
        half_x, half_palm = 0.5 * self.pad_width_m, self.palm_half_m
        tip = 0.5 * self.pad_length_m - offset
        face = -self.palm_face_m - offset
        back = -self.palm_back_m - offset
        return {"finger_pos": (np.array([-half_x, inner, face]), np.array([half_x, inner + thickness, tip])),
                "finger_neg": (np.array([-half_x, -inner - thickness, face]), np.array([half_x, -inner, tip])),
                "palm": (np.array([-half_palm, -half_palm, back]), np.array([half_palm, half_palm, face]))}
```

Also add to the module docstring: "``pad_offset_m`` moves the body back along -z so the contact sits nearer
the fingertip (see the clutter spec §0)."

- [ ] **Step 4: Implement `GeneratorParams.pad_offsets_m`** — in `generator.py` add the field after `seed`:

```python
    pad_offsets_m: tuple = (0.0, 0.010, 0.020)
```

add this helper above the class:

```python
def _pad_offsets(value) -> tuple:
    """1 to 5 increasing offsets in metres, each in [0, 0.03) (a 60 mm pad's half length)."""
    if (not isinstance(value, (list, tuple)) or not 1 <= len(value) <= 5
            or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v < 0.03 for v in value)
            or list(value) != sorted(set(value))):
        raise ValueError("grasp_tables.pad_offsets_m must be 1 to 5 increasing offsets in metres, each 0 <= v < 0.03")
    return tuple(float(v) for v in value)
```

and in `from_config`, directly after `value, default = section[field.name], field.default`:

```python
            if field.name == "pad_offsets_m":
                values[field.name] = _pad_offsets(value)
                continue
```

Add the module constant `TIP_PENALTY = 0.3  # score x (1 - 0.3 * offset / half pad length)` next to `STAGE`.

- [ ] **Step 5: Implement offset rows in `generate`** — replace everything from `reasons = np.empty(len(R), dtype="<U40")`
  to the end of `generate` with:

```python
    offsets = np.asarray(params.pad_offsets_m, dtype=np.float64)
    reasons = np.empty((len(offsets), len(R)), dtype="<U40")
    entry = np.empty(len(R))
    chunk = max(1, 2_000_000 // len(dense))
    for start in range(0, len(R), chunk):
        stop = min(len(R), start + chunk)
        local = (dense[None, :, :] - centre[start:stop, None, :]) @ R[start:stop]
        for j, offset in enumerate(offsets):
            # the entry depth is measured from G, so every offset returns the same value
            reasons[j, start:stop], entry[start:stop] = gripper.classify(
                local, width[start:stop], opening[start:stop], np.full(stop - start, offset))
        report_progress(0.55 + 0.35 * stop / len(R), "检查夹爪碰撞")

    def rep(name):
        return np.repeat(pairs[name], steps, axis=0)

    p, q, n_p, n_q, friction = rep("p"), rep("q"), rep("n_p"), rep("n_q"), rep("friction")
    flipped = R.copy()
    flipped[:, :, :2] *= -1                      # roll 180 deg about z: +y toward q
    cos_limit = math.cos(math.atan(params.friction_mu))
    friction_margin = np.clip((friction - cos_limit) / (1 - cos_limit), 0, 1)
    span = gripper.max_width_m - params.min_width_m
    width_margin = np.clip(np.minimum(width - params.min_width_m, gripper.max_width_m - width) / (0.5 * span), 0, 1)
    palm_margin = np.clip(1 - entry / gripper.palm_face_m, 0, 1)
    score = 0.5 * friction_margin + 0.3 * width_margin + 0.2 * palm_margin
    penalty = 1 - TIP_PENALTY * offsets / (0.5 * gripper.pad_length_m)
    passing = reasons == ""                      # (offsets, poses)
    best = np.argmax(passing, axis=0)            # smallest passing offset (offsets increase); 0 when none pass

    def rows(pose, off, roll):
        """Table rows for pose indices ``pose`` at offset indices ``off`` and jaw roll 0/1 ``roll``."""
        swap = (roll == 1)[:, None, None]
        T = np.tile(np.eye(4), (len(pose), 1, 1))
        T[:, :3, :3] = np.where(swap, flipped[pose], R[pose])
        T[:, :3, 3] = centre[pose]
        approach = T[:, :3, 2]
        contacts = np.stack([p[pose], q[pose]], 1)
        normals = np.stack([n_p[pose], n_q[pose]], 1)
        return {
            "grasp_id": np.arange(len(pose), dtype=np.int64),
            "T_O_G": T,
            "contact_points_O": np.where(swap, contacts[:, ::-1], contacts),
            "contact_normals_O": np.where(swap, normals[:, ::-1], normals),
            "approach_O": approach.copy(),
            "contact_width_m": width[pose],
            "pregrasp_opening_m": opening[pose],
            "pad_offset_m": offsets[off],
            "approach_angle_from_down_deg": np.degrees(np.arccos(np.clip(-approach[:, 2], -1, 1))),
            "antipodal_margin": friction_margin[pose],
            "pad_edge_margin_m": np.full(len(pose), 0.5 * gripper.pad_width_m),
            "score": score[pose] * penalty[off],
            "closure_ok": passing[off, pose],
            "stage": np.full(len(pose), STAGE, dtype="<U16"),
            "reject_reason": reasons[off, pose],
            "entry_depth_m": entry[pose],
        }

    # NMS compares closing axes without sign, so it would drop each grasp's roll twin; it also must not drop a
    # pose's other offsets. Select on one row per pose (first roll, best passing offset), then emit every
    # passing offset of each kept pose with both rolls.
    n = len(R)
    first = rows(np.arange(n), best, np.zeros(n, dtype=np.int64))
    asset = GraspAsset(name="", root=Path("."), mesh=Mesh(vertices, faces), collision=None, grasps=first, meta={})
    kept = asset.select(closure_ok=True, top_k=params.max_grasps // 2, diverse=True,
                        min_dist_m=params.nms_distance_m, min_angle_deg=params.nms_angle_deg)
    kept_pose = np.array([i for i in kept for _ in np.flatnonzero(passing[:, i])], dtype=np.int64)
    kept_off = np.array([j for i in kept for j in np.flatnonzero(passing[:, i])], dtype=np.int64)
    failed = ~passing.any(axis=0)
    rejected = np.flatnonzero(failed)
    rejected = rejected[np.argsort(-score[rejected], kind="stable")][:params.max_rejected // 2]
    pose = np.repeat(np.concatenate([kept_pose, rejected]), 2).astype(np.int64)
    off = np.repeat(np.concatenate([kept_off, np.zeros(len(rejected), np.int64)]), 2).astype(np.int64)
    roll = np.tile(np.array([0, 1], dtype=np.int64), len(pose) // 2)
    result = rows(pose, off, roll)
    failed_reasons = reasons[0][failed]
    report.update(passing=int(2 * len(kept_pose)), rejected=int(2 * len(rejected)),
                  rejected_by={reason: 2 * int(np.count_nonzero(failed_reasons == reason))  # both roll variants
                               for reason in REASONS if np.any(failed_reasons == reason)})
    report_progress(1.0, "完成")
    return result, report
```

- [ ] **Step 6: Fixtures** — in `fixtures.py` change `box_obj` and `hand_built_table`:

```python
def box_obj(sx: float, sy: float, sz: float, center=(0.0, 0.0, 0.0)) -> str:
    """Closed axis-aligned box centred on *center*, outward-facing quads (OBJ text)."""
    cx, cy, cz = center
    vertices = [(cx + x, cy + y, cz + z)
                for x in (-sx / 2, sx / 2) for y in (-sy / 2, sy / 2) for z in (-sz / 2, sz / 2)]
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return _obj(vertices, quads)
```

`hand_built_table(poses, *, widths, scores, entry_depths=None, closure_ok=None, mesh_sha256="0" * 64, pad_offsets=None)`
with `"pad_offset_m": np.zeros(n) if pad_offsets is None else np.asarray(pad_offsets, dtype=np.float64).reshape(n),`.

- [ ] **Step 7: Run the table tests**

Run: Tables command with `test/` (whole suite).
Expected: PASS, including the existing `test_frame_contract_holds_for_every_grasp` and `test_job.py`.

- [ ] **Step 8: Preview carries the offset** — failing test first. In
  `src/driver/realman_web_control/test/test_pose6d_models.py::test_table_preview_returns_the_best_first` add
  after the `T_O_G` assertion:

```python
    assert preview["grasps"][0]["pad_offset_m"] == 0.0
```

Run: Web command with `test/test_pose6d_models.py` → FAIL (`KeyError: 'pad_offset_m'`). Then in
`pose6d_models.py` (the dict built at line 391) add `"pad_offset_m": float(grasps["pad_offset_m"][i]),`
after `"entry_depth_m"`. Rerun → PASS.

- [ ] **Step 9: Preview draws the offset** — in `web/src/pose6d_models.ts` add `pad_offset_m?: number;` to the
  `PreviewGrasp` type and replace the two lines that set the matrix:

```ts
      const m = grasp.T_O_G, o = grasp.pad_offset_m ?? 0;
      lines.matrixAutoUpdate = false;
      // The gripper body sits pad_offset_m back along the approach (-z of G): translate by -o * z axis.
      lines.matrix.set(m[0][0], m[0][1], m[0][2], m[0][3] - o * m[0][2], m[1][0], m[1][1], m[1][2], m[1][3] - o * m[1][2],
        m[2][0], m[2][1], m[2][2], m[2][3] - o * m[2][2], 0, 0, 0, 1);
```

Rebuild the served bundle: `(cd website && npm ci && npm run build:web-control)`. Expected: build succeeds and
rewrites files under `src/driver/realman_web_control/realman_web_control/static/`.

- [ ] **Step 10: Config** — in `config/ros/pose6d_perception.yaml` under `grasp_tables:` add:

```yaml
  # Contact positions along the 60 mm pad, measured from the pad centre toward the fingertip. Each grasp
  # pose is checked at every offset; offsets > 0 keep the fingertips off the bin floor (score x 0.9, x 0.8).
  pad_offsets_m: [0.0, 0.010, 0.020]
```

Run: Tables command with `test/test_job.py`, Perception command with `test/test_config.py` → PASS.

- [ ] **Step 11: Commit**

```bash
git add src/perception/pose6d_grasp_tables config/ros/pose6d_perception.yaml src/driver/realman_web_control
git commit -m "feat(pose6d): generate grasp rows with pad offsets toward the fingertip

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Gripper swept-volume ray test and synthetic scenes

**Files:**
- Create: `src/perception/pose6d_perception/pose6d_perception/gripper_sweep.py`
- Create: `src/perception/pose6d_perception/pose6d_perception/scene_fixtures.py`
- Test: `src/perception/pose6d_perception/test/test_gripper_sweep.py`

**Interfaces:**
- Consumes: `GripperModel.boxes_G` (Task 1).
- Produces:
  - `gripper_sweep.DEFAULTS: dict`
  - `swept_boxes(gripper_model, opening_m, pad_offset_m, back_m, wrist_boxes=()) -> list[(part: str, lo, hi)]` (part ∈ finger|palm|wrist)
  - `camera_rays(K, shape) -> ndarray(H, W, 3)` (z = 1)
  - `ray_box_intervals(origin, directions, lo, hi) -> (near, far)`
  - `check_sweep(depth_m, K, T_camera_grasp, boxes, self_mask=None, config=None) -> {"status": "clear"|"collision"|"unobserved", "part", "pixels", "observed_fraction", "reason"}`
  - `scene_fixtures.K`, `SHAPE`, `BASE_CAMERA`, `pose(xyz, yaw_deg=0, pitch_deg=0)`, `object_box(T_camera_object, size_m)`, `render(boxes, *, K, shape, floor_m) -> (depth float32, labels int16)`

- [ ] **Step 1: Write the failing tests** — `src/perception/pose6d_perception/test/test_gripper_sweep.py`:

```python
import time

import numpy as np

from pose6d_grasp_tables.gripper_model import GripperModel
from pose6d_perception.gripper_sweep import check_sweep, swept_boxes
from pose6d_perception.scene_fixtures import K, object_box, pose, render

MODEL = GripperModel.from_config({"max_opening_m": .09, "finger_thickness_m": .012, "clearance_m": .005})
TARGET = (.02, .02, .03)            # face toward the camera at z = 0.5, closes either way at 20 mm


def scene(*extra, floor=.6):
    depth, labels = render([object_box(pose((0, 0, .5)), TARGET), *extra], floor_m=floor)
    return depth, labels == 0


def grasp(z=.51, yaw=0.0):
    """Approach straight away from the camera (camera +z), G z mm below the target's top face."""
    return pose((0, 0, z), yaw)


def boxes(offset=0.0, back=.05):
    return swept_boxes(MODEL, .03, offset, back)


def test_swept_boxes_stretch_back_and_place_the_wrist_in_the_tcp_frame():
    parts = swept_boxes(MODEL, .03, .01, .05, [{"name": "w", "center_m": [0, 0, -.28], "size_m": [.1, .1, .08]}])
    assert [part for part, _, _ in parts] == ["finger", "finger", "palm", "wrist"]
    _, lo, hi = parts[0]
    assert np.allclose(lo, [-.0115, .015, -.123 - .01 - .05]) and np.allclose(hi, [.0115, .027, .02])
    _, lo, hi = parts[3]
    assert np.allclose(lo, [-.05, -.05, -.38]) and np.allclose(hi, [.05, .05, -.25])


def test_target_alone_is_clear():
    depth, own = scene()
    result = check_sweep(depth, K, grasp(), boxes(), own)
    assert result["status"] == "clear" and result["observed_fraction"] > .8


def test_own_points_inside_the_sweep_are_ignored():
    depth, own = scene(floor=.8)
    deep = grasp(.625)                  # palm face 2 mm below the target's top face
    assert check_sweep(depth, K, deep, boxes(), None)["status"] == "collision"
    assert check_sweep(depth, K, deep, boxes(), own)["status"] == "clear"


def test_neighbour_in_a_finger_path_collides_and_the_rotated_grasp_slips_past():
    neighbour = object_box(pose((0, .03, .49)), (.06, .02, .04))       # 10 mm gap on +y, 10 mm higher
    depth, own = scene(neighbour)
    result = check_sweep(depth, K, grasp(), boxes(), own)
    assert result["status"] == "collision" and result["part"] == "finger" and result["pixels"] >= 3
    assert check_sweep(depth, K, grasp(yaw=90), boxes(), own)["status"] == "clear"


def test_fingertips_reach_the_floor_unless_the_pad_is_offset():
    depth, own = scene(floor=.53)                                       # the target rests on the floor
    result = check_sweep(depth, K, grasp(), boxes(0.0), own)            # tips at 0.54
    assert result["status"] == "collision" and result["part"] == "finger"
    assert check_sweep(depth, K, grasp(), boxes(.02), own)["status"] == "clear"   # tips at 0.52


def test_missing_depth_over_the_fingers_is_unobserved():
    depth, own = scene()
    depth[~own] = 0
    result = check_sweep(depth, K, grasp(), boxes(), own)
    assert result["status"] == "unobserved" and result["reason"] == "DEPTH_MISSING_OR_OCCLUDED"


def test_parts_behind_the_near_plane_are_ignored():
    depth, own = scene()
    wrist = [{"name": "w", "center_m": [0, 0, -.45], "size_m": [.2, .2, .1]}]   # wrist around the camera
    parts = swept_boxes(MODEL, .03, 0.0, .05, wrist)
    assert check_sweep(depth, K, grasp(), parts, own)["status"] == "clear"


def test_a_vga_check_stays_under_20_ms():
    K640 = np.array([[600., 0, 320], [0, 600., 240], [0, 0, 1]])
    depth = np.full((480, 640), .6, np.float32)
    parts = boxes(back=.11)
    check_sweep(depth, K640, grasp(), parts)                            # warm the ray cache
    start = time.perf_counter()
    for _ in range(10):
        check_sweep(depth, K640, grasp(), parts)
    assert (time.perf_counter() - start) / 10 < .020
```

- [ ] **Step 2: Run to verify failure**

Run: Perception command with `test/test_gripper_sweep.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'pose6d_perception.gripper_sweep'`.

- [ ] **Step 3: Implement `gripper_sweep.py`**

```python
"""Swept-volume check of the open gripper against one depth image (pure numpy + cv2, no rclpy).

Boxes are axis-aligned in the grasp frame G (+y closing, +z approach toward the fingertips, origin between the
pads). Each box is stretched back along -z by the approach distance, so one box covers the straight approach
from the prepare pose to the grasp. Every pixel ray through a box is compared with the measured depth: a valid
depth at or in front of the box's far side is a hit (something in the path, or standing above it), unless the
pixel is the target's own surface. Box parts nearer than ``near_plane_m`` (or behind the camera) are not
observable and are ignored, like the wrist when it leaves the image.
"""

from __future__ import annotations

from functools import lru_cache
import math

import numpy as np

DEFAULTS = {"depth_tolerance_m": 0.002, "minimum_cluster_pixels": 3, "minimum_observed_fraction": 0.8,
            "maximum_roi_pixels": 100000, "near_plane_m": 0.05}
OBSERVED_PARTS = ("finger", "palm")


def swept_boxes(gripper_model, opening_m, pad_offset_m, back_m, wrist_boxes=()):
    """[(part, lo, hi)] in G: fingers and palm of ``GripperModel.boxes_G`` plus the TCP-frame wrist boxes
    (TCP = G Tz(-pad_offset_m)), each stretched ``back_m`` toward -z."""
    boxes = []
    for name, (lo, hi) in gripper_model.boxes_G(opening_m, pad_offset_m).items():
        boxes.append(("finger" if name.startswith("finger") else "palm", lo, hi))
    for box in wrist_boxes:
        centre = np.asarray(box["center_m"], dtype=np.float64) - np.array([0.0, 0.0, pad_offset_m])
        half = 0.5 * np.asarray(box["size_m"], dtype=np.float64)
        boxes.append(("wrist", centre - half, centre + half))
    back = np.array([0.0, 0.0, float(back_m)])
    return [(part, np.asarray(lo, dtype=np.float64) - back, np.asarray(hi, dtype=np.float64)) for part, lo, hi in boxes]


@lru_cache(maxsize=4)
def _rays(K_bytes: bytes, height: int, width: int) -> np.ndarray:
    K = np.frombuffer(K_bytes, dtype=np.float64).reshape(3, 3)
    u, v = np.meshgrid(np.arange(width, dtype=np.float64), np.arange(height, dtype=np.float64))
    rays = np.stack([(u - K[0, 2]) / K[0, 0], (v - K[1, 2]) / K[1, 1], np.ones_like(u)], axis=-1)
    rays.setflags(write=False)
    return rays


def camera_rays(K, shape) -> np.ndarray:
    """(H, W, 3) ray directions with z = 1, so a ray parameter equals the camera z depth."""
    return _rays(np.ascontiguousarray(K, dtype=np.float64).tobytes(), int(shape[0]), int(shape[1]))


def ray_box_intervals(origin, directions, lo, hi):
    """Slab test of rays ``origin + t * directions`` against the box [lo, hi]: (near, far), near >= far = miss."""
    directions = np.where(np.abs(directions) < 1e-12, 1e-12, directions)
    inverse = 1.0 / directions
    t1 = (np.asarray(lo) - origin) * inverse
    t2 = (np.asarray(hi) - origin) * inverse
    return np.minimum(t1, t2).max(axis=-1), np.maximum(t1, t2).min(axis=-1)


def _roi(K, T, boxes, near_plane, shape):
    """(v0, v1, u0, u1) covering every box's projection; the whole image when a corner is behind the near plane."""
    height, width = shape
    corners = []
    for _, lo, hi in boxes:
        grid = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
        corners.append(grid @ T[:3, :3].T + T[:3, 3])
    points = np.concatenate(corners)
    if np.any(points[:, 2] < near_plane):
        return 0, height, 0, width
    u = K[0, 0] * points[:, 0] / points[:, 2] + K[0, 2]
    v = K[1, 1] * points[:, 1] / points[:, 2] + K[1, 2]
    u0, u1 = max(0, int(math.floor(u.min()))), min(width, int(math.ceil(u.max())) + 1)
    v0, v1 = max(0, int(math.floor(v.min()))), min(height, int(math.ceil(v.max())) + 1)
    if u0 >= u1 or v0 >= v1:
        return None
    return v0, v1, u0, u1


def _largest_cluster(cv2, hit) -> int:
    if not hit.any():
        return 0
    _, _, stats, _ = cv2.connectedComponentsWithStats(hit.astype(np.uint8), connectivity=8)
    return int(stats[1:, cv2.CC_STAT_AREA].max())


def check_sweep(depth_m, K, T_camera_grasp, boxes, self_mask=None, config=None) -> dict:
    """Ray-test the swept ``boxes`` (from ``swept_boxes``) at grasp pose ``T_camera_grasp`` against ``depth_m``.

    ``self_mask`` (H, W bool) marks the target's own pixels, which never count. Returns ``status`` clear,
    collision (``part`` = the part with the largest hit cluster, ``pixels`` its size) or unobserved (too little
    valid depth over the finger and palm silhouettes)."""
    import cv2

    cfg = {**DEFAULTS, **(config or {})}
    depth = np.asarray(depth_m, dtype=np.float64)
    K = np.asarray(K, dtype=np.float64)
    T = np.asarray(T_camera_grasp, dtype=np.float64)
    near_plane = float(cfg["near_plane_m"])
    result = {"status": "unobserved", "part": None, "pixels": 0, "observed_fraction": 0.0,
              "reason": "DEPTH_MISSING_OR_OCCLUDED"}
    roi = _roi(K, T, boxes, near_plane, depth.shape)
    if roi is None:
        return result
    v0, v1, u0, u1 = roi
    stride = max(1, math.ceil(math.sqrt((v1 - v0) * (u1 - u0) / cfg["maximum_roi_pixels"])))
    window = (slice(v0, v1, stride), slice(u0, u1, stride))
    rays = camera_rays(K, depth.shape)[window]
    d = depth[window]
    own = np.zeros(d.shape, bool) if self_mask is None else np.asarray(self_mask, bool)[window]
    valid = np.isfinite(d) & (d > 0.001)
    R = T[:3, :3]
    origin = -R.T @ T[:3, 3]                    # camera centre in G
    directions = rays @ R                       # R^T r for every ray (row form)
    tolerance = float(cfg["depth_tolerance_m"])
    hits, crossed = {}, {}
    for part, lo, hi in boxes:
        near, far = ray_box_intervals(origin, directions, lo, hi)
        through = far > np.maximum(near, near_plane)
        hits[part] = hits.get(part, np.zeros(d.shape, bool)) | (through & valid & ~own & (d <= far + tolerance))
        crossed[part] = crossed.get(part, np.zeros(d.shape, bool)) | through
    sizes = {part: _largest_cluster(cv2, hit) for part, hit in hits.items()}
    part = max(sizes, key=sizes.get, default=None)
    if part is not None and sizes[part] >= cfg["minimum_cluster_pixels"]:
        return {**result, "status": "collision", "part": part, "pixels": sizes[part], "reason": "GRASP_PATH_COLLISION"}
    silhouette = np.zeros(d.shape, bool)
    for name in OBSERVED_PARTS:
        silhouette |= crossed.get(name, False)
    total = int(silhouette.sum())
    fraction = float((silhouette & (valid | own)).sum()) / total if total else 0.0
    result["observed_fraction"] = fraction
    if fraction < cfg["minimum_observed_fraction"]:
        return result
    return {**result, "status": "clear", "reason": None}
```

- [ ] **Step 4: Implement `scene_fixtures.py`**

```python
"""Synthetic depth scenes for tests: boxes ray-cast into a pinhole depth image (no rclpy, no cv2)."""

from __future__ import annotations

import math

import numpy as np

from .gripper_sweep import camera_rays, ray_box_intervals

K = np.array([[500.0, 0.0, 100.0], [0.0, 500.0, 100.0], [0.0, 0.0, 1.0]])   # 1 mm per pixel at 0.5 m
SHAPE = (200, 200)
# Camera 1 m above the base origin looking straight down (camera +Z = base -Z).
BASE_CAMERA = np.array([[1., 0, 0, 0], [0, -1., 0, 0], [0, 0, -1., 1.], [0, 0, 0, 1.]])


def pose(xyz=(0.0, 0.0, 0.5), yaw_deg: float = 0.0, pitch_deg: float = 0.0) -> np.ndarray:
    """4x4 pose in the camera frame: rotation about camera z by ``yaw_deg``, then about the new y by ``pitch_deg``."""
    c, s = math.cos(math.radians(yaw_deg)), math.sin(math.radians(yaw_deg))
    cp, sp = math.cos(math.radians(pitch_deg)), math.sin(math.radians(pitch_deg))
    T = np.eye(4)
    T[:3, :3] = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]]) @ np.array([[cp, 0, sp], [0, 1, 0], [-sp, 0, cp]])
    T[:3, 3] = xyz
    return T


def object_box(T_camera_object, size_m):
    """(T_camera_box, size) of a box object whose frame sits on the centre of its camera-facing face, the body
    extending along object +z (object z from 0 to size z), like the pose6d test meshes."""
    shift = np.eye(4)
    shift[2, 3] = 0.5 * size_m[2]
    return np.asarray(T_camera_object, dtype=np.float64) @ shift, tuple(size_m)


def render(boxes, *, K=K, shape=SHAPE, floor_m=None):
    """Depth (float32, 0 = no return) and labels (int16: box index, -1 floor, -2 nothing) of ``boxes`` given as
    (T_camera_box, size_m) with each box centred on its frame; ``floor_m`` adds a plane at that camera depth."""
    rays = camera_rays(K, shape)
    depth = np.full(shape, np.inf)
    labels = np.full(shape, -2, np.int16)
    if floor_m is not None:
        depth[:] = floor_m
        labels[:] = -1
    for index, (T, size) in enumerate(boxes):
        T = np.asarray(T, dtype=np.float64)
        half = 0.5 * np.asarray(size, dtype=np.float64)
        near, far = ray_box_intervals(-T[:3, :3].T @ T[:3, 3], rays @ T[:3, :3], -half, half)
        hit = (far > near) & (near > 0) & (near < depth)
        depth[hit] = near[hit]
        labels[hit] = index
    depth[~np.isfinite(depth)] = 0
    return depth.astype(np.float32), labels
```

- [ ] **Step 5: Run the tests**

Run: Perception command with `test/test_gripper_sweep.py`
Expected: PASS (8 tests). If the speed test fails on the dev machine, report the measured time — do not
raise the limit without telling the controller.

- [ ] **Step 6: Commit**

```bash
git add src/perception/pose6d_perception/pose6d_perception/gripper_sweep.py src/perception/pose6d_perception/pose6d_perception/scene_fixtures.py src/perception/pose6d_perception/test/test_gripper_sweep.py
git commit -m "feat(pose6d): ray-test the swept open gripper against depth

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Posed-mesh render, self pixels, covered check, object top

**Files:**
- Create: `src/perception/pose6d_perception/pose6d_perception/object_render.py`
- Test: `src/perception/pose6d_perception/test/test_object_render.py`

**Interfaces:**
- Consumes: `pose6d_grasp_tables.generator.{GeneratorParams, prepare_mesh, sample_surface}`, `pose6d_grasp_tables.posemarker.io.load_obj`, `scene_fixtures` (Task 2).
- Produces:
  - `object_render.DEFAULTS`
  - `validate_clutter_config(section) -> dict` — the `grasp_collision` section with the clutter keys filled in and checked
  - `dense_samples(model, generator_section=None) -> ndarray(N, 3)` (object frame, metres; model needs `mesh_path`, `model_sha256`, optional `mesh_scale_to_m`; cached)
  - `render_depth(samples_O, T_camera_object, K, shape) -> float32 (inf = no surface)`
  - `self_pixels(depth_m, rendered, mask, config) -> bool (H, W)`
  - `covered_check(depth_m, rendered, mask, config) -> {"pixels": int, "rejected": bool}`
  - `object_top_z(samples_O, T_base_object) -> float`

- [ ] **Step 1: Write the failing tests** — `src/perception/pose6d_perception/test/test_object_render.py`:

```python
import numpy as np
import pytest

from pose6d_grasp_tables.fixtures import box_obj
from pose6d_perception.object_render import (DEFAULTS, covered_check, dense_samples, object_top_z, render_depth,
                                             self_pixels, validate_clutter_config)
from pose6d_perception.scene_fixtures import BASE_CAMERA, K, SHAPE, object_box, pose, render

TARGET = (.02, .04, .03)
CONFIG = validate_clutter_config({})


def box_model(tmp_path, size=TARGET, sha="a" * 64):
    path = tmp_path / f"{sha[:4]}.obj"
    path.write_text(box_obj(*size, center=(0, 0, size[2] / 2)))     # object z from 0 (camera-facing) to size z
    return {"model_sha256": sha, "mesh_scale_to_m": 1.0, "mesh_path": path}


def test_config_defaults_and_validation():
    assert CONFIG["self_mask_dilation_px"] == 5 and CONFIG["cover_minimum_pixels"] == 30
    assert CONFIG["self_tolerance_m"] == .004 and CONFIG["cover_tolerance_m"] == .006 and CONFIG["near_plane_m"] == .05
    assert validate_clutter_config({"depth_tolerance_m": .002})["depth_tolerance_m"] == .002
    for key, bad in (("self_mask_dilation_px", 0), ("cover_minimum_pixels", 1.5), ("self_tolerance_m", -1),
                     ("cover_tolerance_m", float("nan")), ("near_plane_m", 0)):
        with pytest.raises(ValueError, match=f"grasp_collision.{key}"):
            validate_clutter_config({key: bad})


def test_dense_samples_are_cached_and_lie_on_the_box(tmp_path):
    model = box_model(tmp_path)
    samples = dense_samples(model)
    assert dense_samples(model) is samples and samples.shape == (30000, 3)
    assert np.all(samples.min(axis=0) >= [-.01 - 1e-9, -.02 - 1e-9, -1e-9])
    assert np.all(samples.max(axis=0) <= [.01 + 1e-9, .02 + 1e-9, .03 + 1e-9])


def test_render_puts_the_face_at_its_depth(tmp_path):
    rendered = render_depth(dense_samples(box_model(tmp_path)), pose((0, 0, .5)), K, SHAPE)
    assert abs(rendered[100, 100] - .5) < .001
    assert np.isinf(rendered[10, 10])
    assert np.isfinite(rendered[85:115, 92:108]).all()          # 40 x 20 mm face, gaps closed


def test_self_pixels_follow_the_rendered_target_only(tmp_path):
    neighbour = object_box(pose((.02, 0, .488)), (.02, .04, .042))     # touching on +x, 12 mm higher
    depth, labels = render([object_box(pose((0, 0, .5)), TARGET), neighbour], floor_m=.53)
    rendered = render_depth(dense_samples(box_model(tmp_path)), pose((0, 0, .5)), K, SHAPE)
    own = self_pixels(depth, rendered, labels == 0, CONFIG)
    assert own[labels == 0].mean() > .95
    assert not own[labels == 1].any() and not own[labels == -1].any()


def test_a_bar_lying_across_the_target_covers_it(tmp_path):
    bar = object_box(pose((0, 0, .49)), (.06, .01, .01))               # 10 mm bar on the top face, across x
    depth, labels = render([object_box(pose((0, 0, .5)), TARGET), bar], floor_m=.53)
    rendered = render_depth(dense_samples(box_model(tmp_path)), pose((0, 0, .5)), K, SHAPE)
    result = covered_check(depth, rendered, labels == 0, CONFIG)
    assert result["rejected"] and result["pixels"] >= 30


def test_a_touching_higher_neighbour_and_a_4_mm_pose_error_do_not_cover(tmp_path):
    neighbour = object_box(pose((.02, 0, .488)), (.02, .04, .042))
    depth, labels = render([object_box(pose((0, 0, .5)), TARGET), neighbour], floor_m=.53)
    rendered = render_depth(dense_samples(box_model(tmp_path)), pose((.004, 0, .504)), K, SHAPE)
    assert not covered_check(depth, rendered, labels == 0, CONFIG)["rejected"]


def test_object_top_is_the_highest_sample_in_base(tmp_path):
    samples = dense_samples(box_model(tmp_path))
    assert abs(object_top_z(samples, BASE_CAMERA @ pose((0, 0, .5))) - .5) < 1e-6
```

- [ ] **Step 2: Run to verify failure**

Run: Perception command with `test/test_object_render.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'pose6d_perception.object_render'`.

- [ ] **Step 3: Implement `object_render.py`**

```python
"""The target's own surface in the depth image (pure numpy + cv2, no rclpy).

Dense surface samples of the object mesh (the grasp generator's area-weighted sampler with its ``n_dense`` and
``seed``) are posed with the WAPR pose and splatted into a min-depth z-buffer. The render marks the target's own
depth pixels (ignored by the gripper sweep), finds objects lying on the target (inside the convex hull of its
SAM mask, measured depth clearly in front of the rendered surface) and gives the object's top in the base frame.
"""

from __future__ import annotations

import math

import numpy as np

from pose6d_grasp_tables.generator import GeneratorParams, prepare_mesh, sample_surface
from pose6d_grasp_tables.posemarker.io import load_obj

DEFAULTS = {"self_mask_dilation_px": 5, "self_tolerance_m": 0.004, "cover_tolerance_m": 0.006,
            "cover_minimum_pixels": 30, "near_plane_m": 0.05}
_SAMPLES: dict = {}


def validate_clutter_config(section) -> dict:
    """Return ``grasp_collision`` with the clutter keys filled from DEFAULTS and checked."""
    values = {**DEFAULTS, **(section or {})}
    for key in ("self_mask_dilation_px", "cover_minimum_pixels"):
        if type(values[key]) is not int or values[key] < 1:
            raise ValueError(f"grasp_collision.{key} must be an integer >= 1")
    for key in ("self_tolerance_m", "cover_tolerance_m", "near_plane_m"):
        value = values[key]
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"grasp_collision.{key} must be a positive finite number")
        values[key] = float(value)
    return values


def dense_samples(model: dict, generator_section=None) -> np.ndarray:
    """(N, 3) surface samples in the object frame (metres), cached per mesh hash, scale, count and seed."""
    params = GeneratorParams.from_config(generator_section)
    scale = float(model.get("mesh_scale_to_m") or 1.0)
    key = (model["model_sha256"], scale, params.n_dense, params.seed)
    if key not in _SAMPLES:
        mesh = load_obj(model["mesh_path"])
        vertices, faces, _ = prepare_mesh(mesh.vertices * scale, mesh.faces)
        points, _ = sample_surface(vertices, faces, params.n_dense, np.random.default_rng(params.seed))
        points.setflags(write=False)
        _SAMPLES[key] = points
    return _SAMPLES[key]


def render_depth(samples_O, T_camera_object, K, shape) -> np.ndarray:
    """Min-depth z-buffer of the posed samples (inf where there is no surface), gaps closed by a 3x3 min filter."""
    import cv2

    T = np.asarray(T_camera_object, dtype=np.float64)
    K = np.asarray(K, dtype=np.float64)
    points = np.asarray(samples_O, dtype=np.float64) @ T[:3, :3].T + T[:3, 3]
    points = points[points[:, 2] > 1e-3]
    u = np.round(K[0, 0] * points[:, 0] / points[:, 2] + K[0, 2]).astype(np.int64)
    v = np.round(K[1, 1] * points[:, 1] / points[:, 2] + K[1, 2]).astype(np.int64)
    inside = (u >= 0) & (u < shape[1]) & (v >= 0) & (v < shape[0])
    depth = np.full(shape, np.inf, np.float32)
    np.minimum.at(depth, (v[inside], u[inside]), points[inside, 2].astype(np.float32))
    return cv2.erode(depth, np.ones((3, 3), np.uint8))


def self_pixels(depth_m, rendered, mask, config) -> np.ndarray:
    """Pixels near the target's mask whose measured depth matches the rendered surface."""
    import cv2

    size = 2 * int(config["self_mask_dilation_px"]) + 1
    near_mask = cv2.dilate(np.asarray(mask, np.uint8), np.ones((size, size), np.uint8)) > 0
    depth = np.asarray(depth_m, dtype=np.float64)
    return (near_mask & np.isfinite(rendered) & (depth > 0.001)
            & (np.abs(depth - rendered) <= config["self_tolerance_m"]))


def _hull(cv2, mask) -> np.ndarray:
    hull = np.zeros(np.shape(mask), np.uint8)
    points = cv2.findNonZero(np.asarray(mask, np.uint8))
    if points is not None:
        cv2.fillConvexPoly(hull, cv2.convexHull(points), 1)
    return hull > 0


def covered_check(depth_m, rendered, mask, config) -> dict:
    """Largest cluster of pixels inside the mask's convex hull that are clearly in front of the rendered target."""
    import cv2

    depth = np.asarray(depth_m, dtype=np.float64)
    on_top = (_hull(cv2, mask) & np.isfinite(rendered) & (depth > 0.001)
              & (depth < rendered - config["cover_tolerance_m"]))
    pixels = 0
    if on_top.any():
        _, _, stats, _ = cv2.connectedComponentsWithStats(on_top.astype(np.uint8), connectivity=8)
        pixels = int(stats[1:, cv2.CC_STAT_AREA].max())
    return {"pixels": pixels, "rejected": pixels >= config["cover_minimum_pixels"]}


def object_top_z(samples_O, T_base_object) -> float:
    """Highest sample of the posed object along base z."""
    T = np.asarray(T_base_object, dtype=np.float64)
    return float((np.asarray(samples_O) @ T[:3, :3].T + T[:3, 3])[:, 2].max())
```

- [ ] **Step 4: Run the tests**

Run: Perception command with `test/test_object_render.py`
Expected: PASS (7 tests).

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception/pose6d_perception/object_render.py src/perception/pose6d_perception/test/test_object_render.py
git commit -m "feat(pose6d): render the posed mesh to find own pixels and covered objects

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Bin walls

**Files:**
- Create: `src/perception/pose6d_perception/pose6d_perception/bin_check.py`
- Test: `src/perception/pose6d_perception/test/test_bin_check.py`

**Interfaces:**
- Consumes: `gripper_sweep.swept_boxes` (Task 2) in tests.
- Produces:
  - `validate_bin_config(section, profile_name) -> dict` (keys `pose_base{x,y,z,yaw_deg}`, `inner_size_m`, `wall_thickness_m`, `margin_m`, `floor_margin_m`)
  - `bin_frame(cfg) -> 4x4`
  - `wall_boxes(cfg) -> list[(name, T_base_box, half_extents)]`
  - `obb_overlap(T_a, half_a, T_b, half_b) -> bool`
  - `check_bin(T_base_grasp, boxes_G, T_base_prepare_tcp, cfg, walls=None) -> {"status": "clear"|"collision", "wall", "part"}`

- [ ] **Step 1: Write the failing tests** — `src/perception/pose6d_perception/test/test_bin_check.py`:

```python
import numpy as np
import pytest

from pose6d_grasp_tables.gripper_model import GripperModel
from pose6d_perception.bin_check import check_bin, obb_overlap, validate_bin_config, wall_boxes
from pose6d_perception.gripper_sweep import swept_boxes

MODEL = GripperModel.from_config({"max_opening_m": .09, "finger_thickness_m": .012, "clearance_m": .005})
BIN = validate_bin_config({"pose_base": {"x": .5, "y": 0, "z": 0, "yaw_deg": 0},
                           "inner_size_m": [.30, .20, .15], "wall_thickness_m": .01}, "right_wrist")
DOWN = np.diag([1.0, -1.0, -1.0])              # G z = base -z: vertical approach, closing along base -y


def grasp_at(x, y, z):
    T = np.eye(4)
    T[:3, :3] = DOWN
    T[:3, 3] = [x, y, z]
    return T


def prepare_at(x, y, z):
    return grasp_at(x, y, z)


def test_validation_fills_margins_and_rejects_bad_sizes():
    assert BIN["margin_m"] == .01 and BIN["floor_margin_m"] == .003
    with pytest.raises(ValueError, match="right_wrist bin.inner_size_m"):
        validate_bin_config({**BIN, "inner_size_m": [.3, 0, .1]}, "right_wrist")
    with pytest.raises(ValueError, match="bin.pose_base.yaw_deg"):
        validate_bin_config({**BIN, "pose_base": {"x": 0, "y": 0, "z": 0}}, "right_wrist")
    with pytest.raises(ValueError, match="bin.wall_thickness_m"):
        validate_bin_config({**BIN, "wall_thickness_m": -1}, "right_wrist")


def test_wall_boxes_are_grown_by_their_margins():
    walls = {name: (T, half) for name, T, half in wall_boxes(BIN)}
    T, half = walls["floor"]
    assert np.isclose(T[2, 3] + half[2], .003)                       # floor top + floor margin
    T, half = walls["wall_x_pos"]
    assert np.isclose(T[0, 3] - half[0], .5 + .15 - .01)             # inner face - margin


def test_obb_overlap_uses_the_cross_axes():
    a = np.eye(4)
    b = np.eye(4)
    b[:3, 3] = [1.9, 0, 0]
    assert obb_overlap(a, np.ones(3), b, np.ones(3))
    b[:3, 3] = [2.1, 0, 0]
    assert not obb_overlap(a, np.ones(3), b, np.ones(3))
    c, s = np.cos(np.pi / 4), np.sin(np.pi / 4)
    b[:3, :3] = [[c, -s, 0], [s, c, 0], [0, 0, 1]]
    b[:3, 3] = [2.3, 0, 0]                                           # rotated corner reaches 2.3 - 1.414 < 1
    assert obb_overlap(a, np.ones(3), b, np.ones(3))


def test_fingertips_hit_the_floor_unless_offset():
    boxes0 = swept_boxes(MODEL, .03, 0.0, .12)
    verdict = check_bin(grasp_at(.5, 0, .02), boxes0, prepare_at(.5, 0, .2), BIN)
    assert verdict == {"status": "collision", "wall": "floor", "part": "finger"}
    boxes2 = swept_boxes(MODEL, .03, .02, .12)
    assert check_bin(grasp_at(.5, 0, .02), boxes2, prepare_at(.5, 0, .2), BIN)["status"] == "clear"


def test_a_grasp_beside_a_wall_collides_with_that_wall():
    boxes = swept_boxes(MODEL, .03, .02, .12)
    verdict = check_bin(grasp_at(.63, 0, .05), boxes, prepare_at(.63, 0, .2), BIN)
    assert verdict["status"] == "collision" and verdict["wall"] == "wall_x_pos"


def test_prepare_pose_must_be_inside_the_opening_and_above_the_rim():
    boxes = swept_boxes(MODEL, .03, .02, .12)
    assert check_bin(grasp_at(.5, 0, .05), boxes, prepare_at(.5, 0, .10), BIN)["wall"] == "prepare_outside_bin"
    assert check_bin(grasp_at(.5, 0, .05), boxes, prepare_at(.5, .095, .2), BIN)["wall"] == "prepare_outside_bin"
```

- [ ] **Step 2: Run to verify failure**

Run: Perception command with `test/test_bin_check.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'pose6d_perception.bin_check'`.

- [ ] **Step 3: Implement `bin_check.py`**

```python
"""A fixed bin as oriented boxes in <arm>/base_link and the gripper's swept boxes against it (pure numpy).

The bin frame sits at the centre of the inner floor, z up, yawed by ``yaw_deg``. The floor and four walls are
boxes grown by ``floor_margin_m`` and ``margin_m``; each swept gripper box (axis-aligned in G) is tested
against them with the separating-axis test for oriented boxes. The prepare TCP must lie inside the opening
(shrunk by ``margin_m``) and above the rim.
"""

from __future__ import annotations

import math

import numpy as np


def _number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def validate_bin_config(section, profile_name: str) -> dict:
    """Check one profile's ``bin:`` block and return it with float values and default margins."""
    where = f"profile {profile_name} bin"
    if not isinstance(section, dict):
        raise ValueError(f"{where} must be a mapping")
    pose = section.get("pose_base")
    if not isinstance(pose, dict):
        raise ValueError(f"{where}.pose_base must be a mapping with x, y, z, yaw_deg")
    for key in ("x", "y", "z", "yaw_deg"):
        if not _number(pose.get(key)):
            raise ValueError(f"{where}.pose_base.{key} must be a finite number")
    size = section.get("inner_size_m")
    if (not isinstance(size, (list, tuple)) or len(size) != 3
            or not all(_number(value) and value > 0 for value in size)):
        raise ValueError(f"{where}.inner_size_m must be three positive numbers [x, y, depth]")
    thickness = section.get("wall_thickness_m")
    if not _number(thickness) or thickness <= 0:
        raise ValueError(f"{where}.wall_thickness_m must be a positive number")
    margins = {}
    for key, default in (("margin_m", 0.010), ("floor_margin_m", 0.003)):
        value = section.get(key, default)
        if not _number(value) or value < 0:
            raise ValueError(f"{where}.{key} must be a finite non-negative number")
        margins[key] = float(value)
    return {"pose_base": {key: float(pose[key]) for key in ("x", "y", "z", "yaw_deg")},
            "inner_size_m": [float(value) for value in size], "wall_thickness_m": float(thickness), **margins}


def bin_frame(cfg: dict) -> np.ndarray:
    pose = cfg["pose_base"]
    yaw = math.radians(pose["yaw_deg"])
    T = np.eye(4)
    T[:3, :3] = [[math.cos(yaw), -math.sin(yaw), 0], [math.sin(yaw), math.cos(yaw), 0], [0, 0, 1]]
    T[:3, 3] = [pose["x"], pose["y"], pose["z"]]
    return T


def wall_boxes(cfg: dict) -> list:
    """[(name, T_base_box, half_extents)] of the floor and four walls, grown by their margins."""
    T_bin = bin_frame(cfg)
    lx, ly, lz = cfg["inner_size_m"]
    t, margin, floor_margin = cfg["wall_thickness_m"], cfg["margin_m"], cfg["floor_margin_m"]
    specs = [("floor", (0, 0, -t / 2), (lx / 2 + t, ly / 2 + t, t / 2), floor_margin),
             ("wall_x_neg", (-(lx + t) / 2, 0, lz / 2), (t / 2, ly / 2 + t, lz / 2), margin),
             ("wall_x_pos", ((lx + t) / 2, 0, lz / 2), (t / 2, ly / 2 + t, lz / 2), margin),
             ("wall_y_neg", (0, -(ly + t) / 2, lz / 2), (lx / 2 + t, t / 2, lz / 2), margin),
             ("wall_y_pos", (0, (ly + t) / 2, lz / 2), (lx / 2 + t, t / 2, lz / 2), margin)]
    boxes = []
    for name, centre, half, grow in specs:
        T = T_bin.copy()
        T[:3, 3] = T_bin[:3, :3] @ np.asarray(centre, dtype=np.float64) + T_bin[:3, 3]
        boxes.append((name, T, np.asarray(half, dtype=np.float64) + grow))
    return boxes


def obb_overlap(T_a, half_a, T_b, half_b) -> bool:
    """Separating-axis test for two oriented boxes (centre and axes from the 4x4 poses)."""
    A, B = np.asarray(T_a)[:3, :3], np.asarray(T_b)[:3, :3]
    d = np.asarray(T_b)[:3, 3] - np.asarray(T_a)[:3, 3]
    axes = [A[:, i] for i in range(3)] + [B[:, i] for i in range(3)]
    axes += [np.cross(A[:, i], B[:, j]) for i in range(3) for j in range(3)]
    for axis in axes:
        norm = np.linalg.norm(axis)
        if norm < 1e-9:
            continue
        axis = axis / norm
        if abs(d @ axis) > np.abs(A.T @ axis) @ half_a + np.abs(B.T @ axis) @ half_b:
            return False
    return True


def check_bin(T_base_grasp, boxes_G, T_base_prepare_tcp, cfg, walls=None) -> dict:
    """First wall hit by a swept gripper box, else whether the prepare TCP is inside the opening."""
    walls = wall_boxes(cfg) if walls is None else walls
    T_grasp = np.asarray(T_base_grasp, dtype=np.float64)
    for part, lo, hi in boxes_G:
        T = T_grasp.copy()
        T[:3, 3] = T_grasp[:3, :3] @ (0.5 * (np.asarray(lo) + np.asarray(hi))) + T_grasp[:3, 3]
        half = 0.5 * (np.asarray(hi) - np.asarray(lo))
        for name, T_wall, half_wall in walls:
            if obb_overlap(T, half, T_wall, half_wall):
                return {"status": "collision", "wall": name, "part": part}
    local = np.linalg.inv(bin_frame(cfg)) @ np.asarray(T_base_prepare_tcp, dtype=np.float64)[:, 3]
    lx, ly, lz = cfg["inner_size_m"]
    margin = cfg["margin_m"]
    if abs(local[0]) > lx / 2 - margin or abs(local[1]) > ly / 2 - margin or local[2] < lz:
        return {"status": "collision", "wall": "prepare_outside_bin", "part": None}
    return {"status": "clear", "wall": None, "part": None}
```

- [ ] **Step 4: Run the tests**

Run: Perception command with `test/test_bin_check.py`
Expected: PASS (6 tests).

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception/pose6d_perception/bin_check.py src/perception/pose6d_perception/test/test_bin_check.py
git commit -m "feat(pose6d): check the swept gripper against configured bin walls

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Config keys and table screening with sweep, bin, tilt order and pad offsets

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/grasp_screening.py` (`validate_gripper_config`)
- Modify: `src/perception/pose6d_perception/pose6d_perception/config.py` (`_load_one_model`, `_profile`, `_validate_common`)
- Modify: `src/perception/pose6d_perception/pose6d_perception/table_screening.py` (whole module)
- Modify: `config/ros/pose6d_perception.yaml`
- Test: `src/perception/pose6d_perception/test/test_table_screening.py`, `test/test_config.py`

**Interfaces:**
- Consumes: Tasks 1–4.
- Produces: `validate_gripper_config(...)["wrist_boxes"]: list[{name, center_m, size_m}]`; model dicts carry
  `mesh_path`; `profile["bin"]` (validated dict) when configured; `raw["grasp_collision"]` has the clutter keys;
  `screen_table_grasps(..., self_mask=None, bin_config=None)`. Candidate dicts gain `pad_offset_m`,
  `T_camera_grasp`, `bin`; `stats["checked"]` rows gain `part`, `wall`, `T_camera_grasp`, `pad_offset_m`,
  `opening_m`; `stats["rejected_by"]` also counts check-stage keys (`GRASP_PATH_COLLISION:<part>`,
  `BIN_COLLISION:<wall>`, `DEPTH_MISSING_OR_OCCLUDED`, IK reasons).

- [ ] **Step 1: Config tests first** — append to `test/test_config.py` (its `config_tree(tmp_path, mutate=...)` helper
  passes the raw `pose6d_perception.yaml` dict to `mutate` and returns `(root, models, digest)`; import
  `load_settings` from `pose6d_perception.config` if the file does not already):

```python
def test_clutter_keys_wrist_boxes_bin_and_mesh_path(tmp_path):
    def mutate(raw):
        raw["gripper"]["wrist_boxes"] = [{"name": "wrist", "center_m": [0, 0, -.28], "size_m": [.17, .17, .08]}]
        raw["profiles"]["right_wrist"]["bin"] = {"pose_base": {"x": .4, "y": 0, "z": -.1, "yaw_deg": 0},
                                                 "inner_size_m": [.3, .2, .15], "wall_thickness_m": .01}
    root, models, _ = config_tree(tmp_path, mutate=mutate)
    settings = load_settings(root, models)
    assert settings.gripper["wrist_boxes"][0]["size_m"] == [.17, .17, .08]
    assert settings.profile["bin"]["margin_m"] == .01
    assert settings.raw["grasp_collision"]["cover_minimum_pixels"] == 30
    assert all(model["mesh_path"].is_file() for model in settings.models.values())


@pytest.mark.parametrize("mutate, message", [
    (lambda raw: raw["gripper"].update(wrist_boxes=[{"name": "w", "center_m": [0, 0], "size_m": [1, 1, 1]}]),
     "wrist_boxes"),
    (lambda raw: raw["profiles"]["right_wrist"].update(bin={"inner_size_m": [1, 1, 1]}), "bin.pose_base"),
    (lambda raw: raw["grasp_collision"].update(cover_minimum_pixels=0), "cover_minimum_pixels"),
])
def test_bad_clutter_config_fails_at_start(tmp_path, mutate, message):
    root, models, _ = config_tree(tmp_path, mutate=mutate)
    with pytest.raises(ValueError, match=message):
        load_settings(root, models)
```

Run: Perception command with `test/test_config.py` → FAIL (`KeyError: 'wrist_boxes'` / no ValueError).

- [ ] **Step 2: Implement the config pieces**

In `grasp_screening.validate_gripper_config`, before `return values`:

```python
    boxes = values.get("wrist_boxes", [])
    if not isinstance(boxes, list):
        raise ValueError("gripper.wrist_boxes must be a list of {name, center_m, size_m}")
    checked = []
    for index, box in enumerate(boxes):
        where = f"gripper.wrist_boxes[{index}]"
        if not isinstance(box, dict) or not isinstance(box.get("name"), str) or not box["name"]:
            raise ValueError(f"{where} needs a name")
        try:
            center = np.asarray(box.get("center_m"), dtype=np.float64)
            size = np.asarray(box.get("size_m"), dtype=np.float64)
        except (TypeError, ValueError):
            raise ValueError(f"{where} center_m and size_m must be three numbers") from None
        if (center.shape != (3,) or size.shape != (3,) or not np.isfinite(center).all()
                or not np.isfinite(size).all() or np.any(size <= 0)):
            raise ValueError(f"{where} center_m and size_m must be three numbers, sizes positive")
        checked.append({"name": box["name"], "center_m": center.tolist(), "size_m": size.tolist()})
    values["wrist_boxes"] = checked
```

In `config.py`:
- `_load_one_model`: add `"mesh_path": mesh_path,` to the returned dict.
- `_profile`: before `profile["name"] = name` add
  `if profile.get("bin") is not None:\n        profile["bin"] = validate_bin_config(profile["bin"], name)`.
- `_validate_common`: first line `raw["grasp_collision"] = validate_clutter_config(raw.get("grasp_collision"))`.
- Imports: `from .bin_check import validate_bin_config` and `from .object_render import validate_clutter_config`.

In `config/ros/pose6d_perception.yaml`:
- under `grasp_collision:` add
  ```yaml
  # Table path (clutter): the target's own pixels are those near its SAM mask whose depth matches the posed
  # mesh render within self_tolerance_m; an instance with >= cover_minimum_pixels pixels more than
  # cover_tolerance_m in front of its rendered surface (inside the mask's convex hull) is OBJECT_COVERED.
  # Gripper box parts nearer than near_plane_m to the camera are not observable and are ignored.
  self_mask_dilation_px: 5
  self_tolerance_m: 0.004
  cover_tolerance_m: 0.006
  cover_minimum_pixels: 30
  near_plane_m: 0.05
  ```
- under `gripper:` add
  ```yaml
  # Parts behind the flange in the TCP frame (tcpgrip is 0.25 m in front of the flange). Conservative
  # estimate covering RM65 link 6 and the wrist camera bracket on either side; re-measure on the robot.
  wrist_boxes:
    - {name: wrist, center_m: [0.0, 0.0, -0.28], size_m: [0.17, 0.17, 0.08]}
  ```
- under each of `profiles.right_wrist` and `profiles.left_wrist` add the commented example (no live `bin:` until
  measured on the robot):
  ```yaml
    # bin:                                  # fixed bin, centre of the inner floor in this arm's base_link
    #   pose_base: {x: 0.0, y: 0.0, z: 0.0, yaw_deg: 0.0}
    #   inner_size_m: [0.30, 0.20, 0.15]    # inner length x, width y, depth (floor to rim)
    #   wall_thickness_m: 0.01
    #   margin_m: 0.010                     # walls
    #   floor_margin_m: 0.003               # floor
  ```

Run: Perception command with `test/test_config.py` → PASS.

- [ ] **Step 3: Rewrite the table-screening test helpers** — in `test/test_table_screening.py` replace the block
  from the imports through the end of `def screen(...)` with:

```python
import numpy as np
import pytest

from pose6d_grasp_tables.fixtures import hand_built_table
from pose6d_grasp_tables.table import read_table, write_table
from pose6d_perception.bin_check import validate_bin_config
from pose6d_perception.grasp_screening import validate_gripper_config, validate_grasp_selection_config
from pose6d_perception.ik import DriverIkPort
from pose6d_perception.scene_fixtures import BASE_CAMERA, K, object_box, pose, render
from pose6d_perception.table_screening import screen_table_grasps, select_table_candidate

GRIPPER = validate_gripper_config({"max_opening_m": .09, "finger_depth_m": .04, "finger_thickness_m": .012,
                                   "clearance_m": .005, "closing_axis": "y"})
MOTION = {"tool_name": "tcpgrip", "T_grasp_tcp": {"xyz_m": [0, 0, 0], "rpy_rad": [0, 0, 0]},
          "prepare_distance_m": .04, "workspace_m": [[-2, -2, -2], [2, 2, 2]], "collision_margin_m": .001}
COLLISION = {"start_distance_m": .01, "end_distance_m": .1, "depth_tolerance_m": .002, "minimum_cluster_pixels": 3,
             "minimum_observed_fraction": .8, "maximum_roi_pixels": 100000}
# The camera hangs 1 m above the base looking down (camera +Z = base -Z). The target's camera-facing face is
# 0.5 m in front of the camera with its frame aligned to the camera, so object +z is base down; it is 40 mm
# along x, 20 mm along y (the closing width) and 30 mm deep. The floor is far behind it unless a test moves it.
CAMERA_OBJECT = pose((0, 0, .5))
TARGET = (.04, .02, .03)


def scene(*extra, floor=.6):
    depth, labels = render([object_box(CAMERA_OBJECT, TARGET), *extra], floor_m=floor)
    return {"depth_m": depth, "K": K.copy(), "T_base_camera": BASE_CAMERA.copy()}, labels == 0


def obs():
    return scene()[0]


def top(z=.01):
    """Approach along object +z (base down), closing along object y, centre z below the camera-facing face."""
    grasp = np.eye(4)
    grasp[2, 3] = z
    return grasp


def side():
    """Approach along object +x: 90 deg from base down."""
    grasp = np.eye(4)
    grasp[:3, :3] = np.array([[0, 0, 1], [0, 1, 0], [-1, 0, 0]], dtype=float)
    grasp[:3, 3] = [-.02, 0, .01]
    return grasp


def tilted(degrees, z=.01):
    """Approach tilted about the closing axis (object y) by *degrees* from base down."""
    grasp = pose((0, 0, z), pitch_deg=degrees)
    return grasp


def table(tmp_path, poses, widths, scores, entry, offsets=None):
    grasps, meta = hand_built_table(poses, widths=widths, scores=scores, entry_depths=entry, pad_offsets=offsets)
    write_table(tmp_path / "t", grasps, meta)
    return read_table(tmp_path / "t")


class CountingIk:
    def __init__(self, answer=(True, 0, [1, 2, 3, 4, 5, 6], "ok")):
        self.calls = 0
        self.answer = answer
        self.port = DriverIkPort(self._solve)

    def _solve(self, position, quaternion, seed):
        self.calls += 1
        return self.answer


def screen(grasp_table, ik, check_limit=20, scene_=None, bin_config=None):
    observation, own = scene_ or scene()
    return screen_table_grasps(
        observation, CAMERA_OBJECT, grasp_table, motion_config=MOTION, gripper=GRIPPER, collision_config=COLLISION,
        ik_port=ik.port, T_flange_tcp=np.eye(4), joint_reference_degrees=[0] * 6,
        joint_limits_degrees=([-178.] * 6, [178.] * 6), selection_config=validate_grasp_selection_config({}),
        check_limit=check_limit, base_frame="r/base_link", self_mask=own, bin_config=bin_config)
```

Then change these existing tests:

```python
def test_first_passing_grasp_wins_even_on_equal_scores(tmp_path):
    grasp_table = table(tmp_path, [top()] * 2, widths=[.02] * 2, scores=[.9, .9], entry=[.01] * 2)
    candidates, _, stats = screen(grasp_table, CountingIk())
    assert [c["grasp_id"] for c in candidates] == ["t0"] and len(stats["checked"]) == 1
    assert select_table_candidate(candidates)["grasp_id"] == "t0"


def test_neighbour_in_the_finger_path_rejects_before_ik(tmp_path):
    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01])
    neighbour = object_box(pose((0, .03, .49)), (.06, .02, .04))
    ik = CountingIk()
    _, rejected, stats = screen(grasp_table, ik, scene_=scene(neighbour))
    assert rejected[0]["reason"] == "GRASP_PATH_COLLISION" and rejected[0]["part"] == "finger" and ik.calls == 0
    assert stats["checked"][0]["reason"] == "GRASP_PATH_COLLISION" and stats["checked"][0]["part"] == "finger"
    assert stats["rejected_by"]["GRASP_PATH_COLLISION:finger"] == 1
```

(`test_equal_scores_are_all_checked_and_travel_breaks_the_tie` is replaced by the first;
`test_blocked_corridor_rejects_before_ik` by the second.) Keep every other existing test. Add:

```python
def test_fingertips_on_the_floor_fall_back_to_the_offset_row(tmp_path):
    grasp_table = table(tmp_path, [top()] * 2, widths=[.02] * 2, scores=[.9, .84], entry=[.01] * 2, offsets=[0, .02])
    (best,), rejected, stats = screen(grasp_table, CountingIk(), scene_=scene(floor=.53))
    assert rejected[0]["reason"] == "GRASP_PATH_COLLISION" and best["grasp_id"] == "t1" and best["pad_offset_m"] == .02
    assert np.isclose(np.asarray(best["T_camera_grasp_tcp"])[2, 3], .49)       # G .51 moved back 20 mm
    assert np.isclose(np.asarray(best["T_camera_prepare_tcp"])[2, 3], .44)
    assert np.allclose(best["T_camera_grasp"], CAMERA_OBJECT @ top())


def test_near_vertical_grasps_are_checked_before_higher_scoring_tilted_ones(tmp_path):
    grasp_table = table(tmp_path, [tilted(25), tilted(5)], widths=[.02] * 2, scores=[.9, .8], entry=[.01] * 2)
    (best,), _, stats = screen(grasp_table, CountingIk())
    assert best["grasp_id"] == "t1" and stats["checked"][0]["grasp_id"] == "t1"


def test_missing_depth_is_unobserved(tmp_path):
    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01])
    observation, own = scene()
    observation["depth_m"][~own] = 0
    _, rejected, stats = screen(grasp_table, CountingIk(), scene_=(observation, own))
    assert rejected[0]["reason"] == "DEPTH_MISSING_OR_OCCLUDED"
    assert stats["rejected_by"]["DEPTH_MISSING_OR_OCCLUDED"] == 1


def test_bin_wall_beside_the_jaws_rejects(tmp_path):
    grasp_table = table(tmp_path, [top()], widths=[.02], scores=[.9], entry=[.01], offsets=[.02])
    # base frame: the target's face is at base z .5, its body down to .47; the bin floor sits lower at .44
    near_wall = validate_bin_config({"pose_base": {"x": -.13, "y": 0, "z": .44, "yaw_deg": 0},
                                     "inner_size_m": [.30, .20, .05], "wall_thickness_m": .01}, "t")
    _, rejected, stats = screen(grasp_table, CountingIk(), bin_config=near_wall)
    assert rejected[0]["reason"] == "BIN_COLLISION" and rejected[0]["wall"] == "wall_x_pos"
    assert stats["rejected_by"]["BIN_COLLISION:wall_x_pos"] == 1
    centred = {**near_wall, "pose_base": {**near_wall["pose_base"], "x": 0.0}}
    (best,), _, _ = screen(grasp_table, CountingIk(), bin_config=centred)
    assert best["bin"]["status"] == "clear"
```

Run: Perception command with `test/test_table_screening.py` → FAIL (`unexpected keyword argument 'self_mask'`).

- [ ] **Step 4: Rewrite `table_screening.py`**

```python
"""Screen an enabled grasp table against one live object pose (pure, no rclpy).

Each table grasp is a full gripper pose T_O_G (G: +y closing, +z approach, origin between the pads). In camera
coordinates T_C_G = T_C_O T_O_G. The gripper body sits ``pad_offset_m`` back along -z, so the TCP (pad centre)
is T_C_G Tz(-pad_offset_m). The approach enters the object ``entry_depth_m`` behind G along -z: that entry frame
is the reported "contact" and the start of the prepare pose. Cheap filters (width, down angle, prepare
workspace) run on every passing grasp. The survivors are ordered by tilt from vertical in 10 deg bins, then by
table score; the first ``check_limit`` get the open-gripper sweep against depth (the target's own pixels
excluded), the bin walls when a bin is configured, and grasp + prepare IK. The first that passes everything is
the candidate.
"""

import numpy as np

from pose6d_grasp_tables.gripper_model import GripperModel

from .bin_check import check_bin, wall_boxes
from .geometry import angle_to_vertical_down_degrees, configured_transform, rigid, tcp_targets
from .grasp_screening import (_discard, gripper_envelope, validate_gripper_config,
                              validate_grasp_selection_config, weighted_joint_travel)
from .gripper_sweep import check_sweep, swept_boxes
from .scoring import assess_prepare_pose

TILT_BIN_DEG = 10.0


def _count(stats, key):
    stats["rejected_by"][key] = stats["rejected_by"].get(key, 0) + 1


def _back(distance):
    """Tz(-distance): from G to the gripper body's pad centre."""
    T = np.eye(4)
    T[2, 3] = -float(distance)
    return T


def _solve(ik_port, T_base_camera, T_camera_tcp, T_flange_tcp, q_ref, minimum, maximum, weights):
    return ik_port.solve_preferred(T_base_camera, T_camera_tcp, T_flange_tcp, q_ref.tolist(), minimum.tolist(),
                                   maximum.tolist(), weights.tolist())


def screen_table_grasps(obs, T_camera_object, table, *, motion_config, gripper, collision_config, ik_port,
                        T_flange_tcp, joint_reference_degrees, joint_limits_degrees, selection_config, check_limit,
                        base_frame="base", self_mask=None, bin_config=None):
    selection = validate_grasp_selection_config(selection_config)
    gripper = validate_gripper_config(gripper)
    # Grasp tables assume +y is the closing axis.  Any other configuration means the table was generated
    # for a different gripper and cannot be used safely.
    if gripper.get("closing_axis") != "y":
        raise ValueError(
            f"grasp table path requires gripper.closing_axis = y; "
            f"configured value is {gripper.get('closing_axis')!r}"
        )
    stats = {"grasps_total": int(len(table)), "passed_cheap": 0, "rejected_by": {}, "checked": []}
    T_base_camera = obs.get("T_base_camera")
    if T_base_camera is None:
        return [], [_discard("*", "MISSING_BASE_CAMERA")], stats
    minimum = np.asarray(joint_limits_degrees[0], dtype=np.float64)
    maximum = np.asarray(joint_limits_degrees[1], dtype=np.float64)
    q_ref = np.asarray(joint_reference_degrees, dtype=np.float64)
    weights = np.asarray(selection["joint_travel_weights"], dtype=np.float64)
    grasp_tcp = configured_transform(motion_config["T_grasp_tcp"])
    prepare_distance = float(motion_config["prepare_distance_m"])
    envelope = gripper_envelope(gripper)
    model = GripperModel.from_config(gripper)
    walls = wall_boxes(bin_config) if bin_config else None
    base_camera = rigid(T_base_camera)
    camera_object = rigid(T_camera_object)
    max_width = gripper["max_opening_m"] - 2 * gripper["clearance_m"]
    grasps = table.grasps

    cheap = []
    for index in table.passing_order():
        width = float(grasps["contact_width_m"][index])
        if not np.isfinite(width) or width <= 0 or width > max_width:
            _count(stats, "WIDTH_EXCEEDS_GRIPPER")
            continue
        offset = float(grasps["pad_offset_m"][index])
        entry_depth = float(grasps["entry_depth_m"][index])
        camera_grasp = camera_object @ rigid(grasps["T_O_G"][index])
        approach = camera_grasp[:3, 2]
        entry = camera_grasp.copy()
        entry[:3, 3] -= entry_depth * approach
        prepare_contact = entry.copy()
        prepare_contact[:3, 3] -= prepare_distance * approach
        prepare_tcp = prepare_contact @ _back(offset) @ grasp_tcp
        down_angle = angle_to_vertical_down_degrees(base_camera @ prepare_contact)
        if down_angle > selection["maximum_down_angle_deg"]:
            _count(stats, "DOWN_ANGLE_EXCEEDED")
            continue
        assessment = assess_prepare_pose(T_base_camera, prepare_contact, prepare_tcp, motion_config, envelope)
        if assessment.get("workspace_valid") is not True:
            _count(stats, "PREPARE_WORKSPACE_INVALID")
            continue
        cheap.append({"index": int(index), "grasp_id": f"t{int(grasps['grasp_id'][index])}", "width": width,
                      "score": float(grasps["score"][index]), "camera_grasp": camera_grasp, "entry": entry,
                      "prepare_contact": prepare_contact, "prepare_tcp": prepare_tcp, "down_angle": down_angle,
                      "offset": offset, "opening": min(width + 2 * gripper["clearance_m"], gripper["max_opening_m"]),
                      "back": entry_depth + prepare_distance})
    stats["passed_cheap"] = len(cheap)
    # passing_order() is highest score first; a stable sort keeps that order inside each tilt bin.
    cheap.sort(key=lambda item: int(item["down_angle"] // TILT_BIN_DEG))

    candidates, rejected = [], []

    def checked_row(item, status, reason, **details):
        return {"grasp_id": item["grasp_id"], "T_camera_contact": item["entry"].tolist(), "status": status,
                "reason": reason, "part": details.get("part"), "wall": details.get("wall"),
                "T_camera_grasp": item["camera_grasp"].tolist(), "pad_offset_m": item["offset"],
                "opening_m": item["opening"]}

    def reject(item, reason, key=None, **details):
        rejected.append(_discard(item["grasp_id"], reason, **details))
        _count(stats, key or reason)
        stats["checked"].append(checked_row(item, "rejected", reason, **details))

    for item in cheap[:check_limit]:
        boxes = swept_boxes(model, item["opening"], item["offset"], item["back"], gripper.get("wrist_boxes", []))
        sweep = check_sweep(obs["depth_m"], obs["K"], item["camera_grasp"], boxes, self_mask, collision_config)
        if sweep["status"] == "collision":
            reject(item, "GRASP_PATH_COLLISION", f"GRASP_PATH_COLLISION:{sweep['part']}",
                   grasp_collision=sweep, part=sweep["part"])
            continue
        if sweep["status"] != "clear":
            reject(item, "DEPTH_MISSING_OR_OCCLUDED", grasp_collision=sweep)
            continue
        verdict = None
        if walls is not None:
            verdict = check_bin(base_camera @ item["camera_grasp"], boxes, base_camera @ item["prepare_tcp"],
                                bin_config, walls)
            if verdict["status"] == "collision":
                reject(item, "BIN_COLLISION", f"BIN_COLLISION:{verdict['wall']}", wall=verdict["wall"],
                       part=verdict["part"])
                continue
        grasp_target = item["camera_grasp"] @ _back(item["offset"]) @ grasp_tcp
        grasp_ik = _solve(ik_port, T_base_camera, grasp_target, T_flange_tcp, q_ref, minimum, maximum, weights)
        if grasp_ik.get("checked") is not True or type(grasp_ik.get("reachable")) is not bool:
            reason = grasp_ik.get("reason") or "GRASP_IK_UNAVAILABLE"
            reject(item, "GRASP_CHECK_UNAVAILABLE", check_errors=[reason],
                   check_failures=[{"stage": "grasp_ik", "roll_degrees": 0, "reason": reason}])
            continue
        if grasp_ik["reachable"] is not True:
            reject(item, "GRASP_IK_UNREACHABLE")
            continue
        prepare_ik = _solve(ik_port, T_base_camera, item["prepare_tcp"], T_flange_tcp, q_ref, minimum, maximum, weights)
        if prepare_ik.get("checked") is not True or type(prepare_ik.get("reachable")) is not bool:
            reason = prepare_ik.get("reason") or "PREPARE_IK_UNAVAILABLE"
            reject(item, "GRASP_CHECK_UNAVAILABLE", check_errors=[reason],
                   check_failures=[{"stage": "prepare_ik", "roll_degrees": 0, "reason": reason}])
            continue
        if prepare_ik["reachable"] is not True:
            reject(item, "PREPARE_IK_UNREACHABLE")
            continue
        try:
            travel = weighted_joint_travel(prepare_ik["joint_solution_degrees"], q_ref, weights)
        except (KeyError, TypeError, ValueError):
            reject(item, "GRASP_CHECK_UNAVAILABLE", check_errors=["INVALID_IK_JOINT_SOLUTION"], check_failures=[])
            continue
        stats["checked"].append(checked_row(item, "candidate", None))
        candidates.append({
            "grasp_id": item["grasp_id"], "status": "candidate", "source": "table", "table_index": item["index"],
            "table_score": item["score"], "contact_region": None,
            "T_camera_contact": item["entry"].tolist(),
            "normal_camera": (-item["camera_grasp"][:3, 2]).tolist(),
            "closing_direction_camera": item["camera_grasp"][:3, 1].tolist(),
            "object_width_m": item["width"], "required_opening_m": item["opening"],
            "pad_offset_m": item["offset"], "T_camera_grasp": item["camera_grasp"].tolist(),
            "tool_name": motion_config.get("tool_name", "tcpgrip"),
            "grasp_ik": grasp_ik, "pregrasp_ik": prepare_ik, "grasp_collision": sweep, "bin": verdict,
            "tcp_targets": tcp_targets(T_base_camera, grasp_target, item["prepare_tcp"], base_frame),
            "T_camera_grasp_tcp": grasp_target.tolist(),
            "T_camera_prepare_contact": item["prepare_contact"].tolist(),
            "T_camera_prepare_tcp": item["prepare_tcp"].tolist(),
            "vertical_down_angle_deg": item["down_angle"], "workspace_valid": True, "workspace_reason": None,
            "roll_degrees": 0, "joint_travel_score_deg": travel,
        })
        break
    if not candidates:
        rejected.append(_discard("*", "TABLE_FILTERED", grasps_total=stats["grasps_total"],
                                 passed_cheap=stats["passed_cheap"], checked=len(stats["checked"]),
                                 rejected_by=dict(stats["rejected_by"])))
    return candidates, rejected, stats


def select_table_candidate(candidates):
    """Screening stops at the first grasp that passes, so this is that grasp (or None)."""
    return min(candidates, key=lambda item: (-float(item["table_score"]), float(item["joint_travel_score_deg"]),
                                             str(item["grasp_id"])), default=None)
```

Note: `required_opening_m` was `width + 2·clearance` and is now capped at `max_opening_m` (same value for every
width that passes the width filter).

- [ ] **Step 5: Run the screening and config tests**

Run: Perception command with `test/test_table_screening.py test/test_config.py`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add config/ros/pose6d_perception.yaml src/perception/pose6d_perception
git commit -m "feat(pose6d): screen table grasps with the gripper sweep, bin walls and tilt order

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Pipeline — covered check, own pixels, top-down ranking, reason texts

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/pipeline.py` (`_screen_table_instance`, its call site, final selection)
- Modify: `src/perception/pose6d_perception/pose6d_perception/selection.py`
- Modify: `src/driver/realman_web_control/web/src/pose6d.ts` (`GRASP_REASON_TEXT`, `graspVerdict`)
- Test: `src/perception/pose6d_perception/test/test_pipeline.py`

**Interfaces:**
- Consumes: Tasks 3 and 5.
- Produces: `pipeline._screen_table_instance(item, obs, table, settings, ik_port, model) -> (candidates, rejected, stats)`
  where `stats["covered"]` is `{"pixels", "rejected"}` or None and candidates carry `object_top_z_base_m`;
  `pipeline.select_across_instances(eligible) -> (item, best)`; `trace["bin"]`, `trace["gripper"]`.

- [ ] **Step 1: Write the failing tests** — in `test/test_pipeline.py` add imports

```python
from pose6d_grasp_tables.fixtures import box_obj
from pose6d_perception.pipeline import select_across_instances
from pose6d_perception.scene_fixtures import K as SCENE_K, SHAPE, object_box, pose, render
```

replace `table_settings` with

```python
OBJECT_POSE = pose((0, 0, .5))


def table_settings(tmp_path, annotation=ANNOTATION, mesh_sha256="p" * 64, grasp_enabled=True,
                   poses=None, scores=(.9,), offsets=None):
    poses = poses or [np.eye(4)]
    for grasp in poses:
        grasp[2, 3] = grasp[2, 3] or .01   # approach along object +z = base down; entry on the z = 0 face
    grasps, meta = hand_built_table(poses, widths=[.02] * len(poses), scores=list(scores),
                                    entry_depths=[.01] * len(poses), mesh_sha256=mesh_sha256, pad_offsets=offsets)
    write_table(tmp_path / "enabled", grasps, meta)
    mesh = tmp_path / "plug.obj"
    mesh.write_text(box_obj(.06, .02, .03, center=(0, 0, .015)))       # VERTICES as a closed mesh
    value = settings(annotation)
    value.models["plug"].update(table_dir=tmp_path / "enabled", grasp_enabled=grasp_enabled, mesh_path=mesh)
    return value


def scene_frame(*extra, floor=.6):
    """A 200 x 200 scene (1 mm per pixel at 0.5 m) with the plug at OBJECT_POSE and its SAM mask."""
    depth, labels = render([object_box(OBJECT_POSE, (.06, .02, .03)), *extra], floor_m=floor)
    value = {"rgb": np.zeros((*SHAPE, 3), np.uint8), "depth_m": depth, "K": SCENE_K.copy(), "timestamp_ns": 1,
             "camera_frame": "cam", "T_base_camera": BASE_CAMERA.copy(), "calibration_detail": "available",
             "joint_positions_rad": (0.0,) * 6}
    return value, FakeVision(instances={"o:0": {"status": "ok", "mask": (labels == 0).astype(np.uint8)}})
```

Switch `test_enabled_table_is_used_before_contact_discs` and `test_table_without_a_reachable_grasp_explains_the_filters`
to the scene (`frame_, vision = scene_frame()` and pass them instead of `frame()`, `FakeVision()`). Then add:

```python
def test_covered_object_is_rejected_before_any_grasp(tmp_path):
    bar = object_box(pose((0, 0, .49)), (.01, .06, .01))                # lying across the plug's top face
    frame_, vision = scene_frame(bar)
    trace = {}
    outcome = detect(frame_, "plug", table_settings(tmp_path, annotation=None), vision, ik(), trace=trace)
    assert outcome.reason == "no_candidate" and "物体被压住" in outcome.message
    stats = next(iter(trace["table"].values()))
    assert stats["covered"]["rejected"] and stats["checked"] == []


def test_fingertips_on_the_floor_take_the_offset_row(tmp_path):
    frame_, vision = scene_frame(floor=.53)                             # the plug rests on the floor
    s = table_settings(tmp_path, annotation=None, poses=[np.eye(4), np.eye(4)], scores=(.9, .84), offsets=[0, .02])
    outcome = detect(frame_, "plug", s, vision, ik())
    assert outcome.reason == "ok" and outcome.grasp_id == "t1"


def test_neighbour_in_the_finger_path_explains_the_part(tmp_path):
    neighbour = object_box(pose((0, .03, .49)), (.06, .02, .04))
    frame_, vision = scene_frame(neighbour)
    outcome = detect(frame_, "plug", table_settings(tmp_path, annotation=None), vision, ik())
    assert outcome.reason == "no_candidate" and "手指" in outcome.message


def test_table_without_mesh_path_falls_back_to_discs(tmp_path):
    s = table_settings(tmp_path)
    del s.models["plug"]["mesh_path"]
    trace = {}
    outcome = detect(frame(), "plug", s, FakeVision(), ik(), trace=trace)
    assert outcome.reason == "ok" and outcome.grasp_id == "top" and "mesh_path" in trace["table_problem"]


def test_highest_object_wins_then_travel():
    low = ({"instance_id": "a"}, {"object_top_z_base_m": .40, "contact_z_base_m": .9, "joint_travel_score_deg": 1.0})
    high = ({"instance_id": "b"}, {"object_top_z_base_m": .45, "contact_z_base_m": .1, "joint_travel_score_deg": 50.0})
    disc = ({"instance_id": "c"}, {"contact_z_base_m": .44, "joint_travel_score_deg": 0.0})
    assert select_across_instances([low, high, disc])[0]["instance_id"] == "b"
```

Run: Perception command with `test/test_pipeline.py` → FAIL (`cannot import name 'select_across_instances'`).

- [ ] **Step 2: Implement the pipeline changes** — in `pipeline.py` add imports

```python
from .grasp_screening import _discard
from .object_render import covered_check, dense_samples, object_top_z, render_depth, self_pixels, validate_clutter_config
```

(merge `_discard` into the existing `from .grasp_screening import ...` line), replace `_screen_table_instance` with

```python
def _instance_mask(obs, instance_id, shape):
    instances = obs.get("instances") or {}
    item = instances.get(instance_id) or instances.get(str(instance_id)) or {}
    mask = item.get("mask")
    return np.zeros(shape, np.uint8) if mask is None else np.asarray(mask, np.uint8)


def _screen_table_instance(item, obs, table, settings, ik_port, model):
    """Return (candidates, rejection rows, stats) for one reliable WAPR pose against the enabled table.

    The posed mesh is rendered first: an instance with something lying on it is rejected OBJECT_COVERED before
    any grasp is checked, and the rendered surface marks the target's own depth pixels for the gripper sweep.
    """
    raw = settings.raw
    clutter = validate_clutter_config(raw["grasp_collision"])
    camera_object = np.asarray(item["pose_camera_object"], dtype=np.float64)
    base_camera = np.asarray(obs["T_base_camera"], dtype=np.float64)
    samples = dense_samples(model, raw.get("grasp_tables"))
    depth = np.asarray(obs["depth_m"], dtype=np.float64)
    rendered = render_depth(samples, camera_object, obs["K"], depth.shape)
    empty = {"grasps_total": int(len(table)), "passed_cheap": 0, "rejected_by": {}, "checked": []}
    if not np.isfinite(rendered).any():
        return [], [_discard("*", "POSE_OUTSIDE_IMAGE")], {**empty, "covered": None}
    mask = _instance_mask(obs, item.get("instance_id"), depth.shape)
    covered = covered_check(depth, rendered, mask, clutter)
    if covered["rejected"]:
        return [], [_discard("*", "OBJECT_COVERED", pixels=covered["pixels"])], {**empty, "covered": covered}
    candidates, rejected, stats = screen_table_grasps(
        obs, camera_object, table,
        motion_config={**raw["grasp_target"], "workspace_m": settings.profile["workspace_m"]},
        gripper=settings.gripper, collision_config=clutter, ik_port=ik_port,
        T_flange_tcp=settings.T_flange_tcp, joint_reference_degrees=np.rad2deg(obs["joint_positions_rad"]).tolist(),
        joint_limits_degrees=settings.joint_limits_degrees, selection_config=settings.selection,
        check_limit=settings.grasp_tables["table_check_limit"], base_frame=settings.profile["base_frame"],
        self_mask=self_pixels(depth, rendered, mask, clutter), bin_config=settings.profile.get("bin"))
    stats["covered"] = covered
    top = object_top_z(samples, base_camera @ camera_object)
    kept = []
    for grasp in candidates:
        if grasp.get("grasp_collision", {}).get("status") != "clear":
            continue
        grasp["contact_z_base_m"] = float((base_camera @ np.asarray(grasp["T_camera_contact"]))[2, 3])
        grasp["object_top_z_base_m"] = top
        kept.append(grasp)
    return kept, rejected, stats


def select_across_instances(eligible):
    """Clear the pile top-down: highest object first (table candidates: object top z in base; contact-disc
    candidates: contact z), then least joint travel."""
    return min(eligible, key=lambda pair: (-float(pair[1].get("object_top_z_base_m", pair[1]["contact_z_base_m"])),
                                           float(pair[1]["joint_travel_score_deg"]), str(pair[0]["instance_id"])))
```

In `detect`: pass `model` at the call site (`_screen_table_instance(item, obs, table, settings, ik_port, model)`),
add `trace["bin"] = settings.profile.get("bin")` and `trace["gripper"] = settings.gripper` right after
`trace["uses_table"] = table is not None`, and replace the final `item, best = min(eligible, key=...)` with
`item, best = select_across_instances(eligible)`.

- [ ] **Step 3: Reason texts** — in `selection.py` add module constants

```python
PART_TEXTS = {"finger": "手指", "palm": "掌部", "wrist": "腕部"}
WALL_TEXTS = {"floor": "箱底", "wall_x_neg": "x− 箱壁", "wall_x_pos": "x+ 箱壁", "wall_y_neg": "y− 箱壁",
              "wall_y_pos": "y+ 箱壁", "prepare_outside_bin": "准备位不在箱口内"}
```

replace the `GRASP_PATH_COLLISION` branch with

```python
            elif reason_code == "GRASP_PATH_COLLISION":
                collision = rejection.get("grasp_collision") or {}
                part = PART_TEXTS.get(rejection.get("part"))
                if part:
                    reason = f"夹爪{part}路径有障碍（{collision.get('pixels', '?')} 像素）"
                else:
                    reason = f"夹爪接近通道碰撞（{collision.get('reason') or '检测到障碍物'}）"
            elif reason_code == "DEPTH_MISSING_OR_OCCLUDED":
                reason = "夹爪路径深度缺失或被遮挡"
            elif reason_code == "BIN_COLLISION":
                wall = rejection.get("wall")
                reason = f"与料箱碰撞（{WALL_TEXTS.get(wall, wall or '未知')}）"
            elif reason_code == "OBJECT_COVERED":
                reason = f"物体被压住（{rejection.get('pixels', '?')} 像素）"
            elif reason_code == "POSE_OUTSIDE_IMAGE":
                reason = "位姿投影不在图像内"
```

and in the `TABLE_FILTERED` branch replace the `texts`/`counts` lines with

```python
                texts = {"WIDTH_EXCEEDS_GRIPPER": "宽度超限", "DOWN_ANGLE_EXCEEDED": "下压角超限",
                         "PREPARE_WORKSPACE_INVALID": "准备位越界", "DEPTH_MISSING_OR_OCCLUDED": "深度缺失",
                         "GRASP_IK_UNREACHABLE": "抓取位 IK 无解", "PREPARE_IK_UNREACHABLE": "准备位 IK 无解",
                         "GRASP_CHECK_UNAVAILABLE": "检查不可用"}

                def text(key):
                    code, _, detail = key.partition(":")
                    if code == "GRASP_PATH_COLLISION":
                        return f"夹爪{PART_TEXTS.get(detail, detail)}碰撞"
                    if code == "BIN_COLLISION":
                        return f"料箱碰撞（{WALL_TEXTS.get(detail, detail)}）"
                    return texts.get(key, key)

                counts = "，".join(f"{text(key)} {value}"
                                  for key, value in (rejection.get("rejected_by") or {}).items())
```

- [ ] **Step 4: Run the pipeline tests**

Run: Perception command with `test/test_pipeline.py`
Expected: PASS. If any other existing test that calls `table_settings(` now fails with
`GRASP_PATH_COLLISION`/`DEPTH_MISSING_OR_OCCLUDED`, it reached the sweep on the old flat 40×40 `frame()`:
switch it to `scene_frame()` like Step 1 and keep its assertions.

- [ ] **Step 5: Page verdicts** — in `web/src/pose6d.ts` add to `GRASP_REASON_TEXT`:
  `DEPTH_MISSING_OR_OCCLUDED: "深度缺失或遮挡", BIN_COLLISION: "料箱碰撞", OBJECT_COVERED: "物体被压住", POSE_OUTSIDE_IMAGE: "位姿不在图像内",`
  and in `graspVerdict`, before the final `return`:

```ts
  const PARTS: Record<string, string> = { finger: "手指", palm: "掌部", wrist: "腕部" };
  if (marker.reason === "GRASP_PATH_COLLISION" && marker.part) return `夹爪${PARTS[marker.part] ?? marker.part}路径有障碍`;
  if (marker.reason === "BIN_COLLISION" && marker.wall) return `料箱碰撞（${marker.wall}）`;
```

Rebuild: `(cd website && npm run build:web-control)` → succeeds.

- [ ] **Step 6: Commit**

```bash
git add src/perception/pose6d_perception src/driver/realman_web_control
git commit -m "feat(pose6d): reject covered objects and clear the pile top-down

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Debug bundle depth, report fields, overlays and offline replay

**Files:**
- Modify: `src/perception/pose6d_perception/pose6d_perception/debug_bundle.py` (`_table_markers`, `_grasp_markers`, `build_report`, `render_images`, `write_bundle`)
- Create: `src/perception/pose6d_perception/pose6d_perception/replay.py`
- Test: `src/perception/pose6d_perception/test/test_debug_bundle.py`, create `test/test_replay.py`

**Interfaces:**
- Consumes: Task 6 (`_screen_table_instance`, `trace["bin"]`, `trace["gripper"]`, checked rows with `T_camera_grasp`).
- Produces: `<run>/depth.npz` with `depth_m` (float16), `K`, `T_base_camera`, `joint_positions_rad`, `arm_id`,
  `object_id`, `instance_ids`, `mask_<i>` (uint8); `report["depth_file"] == "depth.npz"`; `row["table"]["covered"]`;
  markers carry `part`/`wall`; `report["grasp"]` gains `pad_offset_m`, `object_top_z_base_m`, `T_camera_grasp`,
  `required_opening_m`; `replay.load_bundle(dir) -> (report, obs, arm)`; `replay.replay(dir, settings) -> list[dict]`;
  `python3 -m pose6d_perception.replay <bundle_dir> [--config-root] [--model-root] [--arm]`.

- [ ] **Step 1: Write the failing tests**

In `test/test_debug_bundle.py::test_ok_detection_writes_report_and_overlays` add at the end:

```python
    assert report["depth_file"] == "depth.npz"
    with np.load(directory / "depth.npz") as data:
        assert data["depth_m"].dtype == np.float16 and data["depth_m"].shape == (40, 40)
        assert str(data["arm_id"]) == "r" and list(data["instance_ids"]) == ["o:0"]
        assert data["mask_0"].dtype == np.uint8 and data["mask_0"].sum() == 100
```

In `test_table_grasps_become_markers_and_a_table_summary`: give the rejected checked row `"part": "finger"`,
add `"covered": {"pixels": 4, "rejected": False}` to `stats`, and change the expectations to

```python
    assert row["table"] == {"grasps_total": 40, "passed_cheap": 3, "checked": 2, "rejected_by": {"DOWN_ANGLE_EXCEEDED": 37},
                            "best": {"grasp_id": "t4", "table_score": .8, "joint_travel": None},
                            "covered": {"pixels": 4, "rejected": False}}
    assert row["grasps"][1]["reason"] == "GRASP_PATH_COLLISION" and row["grasps"][1]["part"] == "finger"
```

Create `test/test_replay.py`:

```python
from pose6d_perception.debug_bundle import new_run_id, write_bundle
from pose6d_perception.pipeline import detect
from pose6d_perception.replay import load_bundle, replay
from pose6d_perception.scene_fixtures import object_box, pose

from test_pipeline import ik, scene_frame, table_settings


def test_replay_reproduces_the_detection_from_the_bundle(tmp_path):
    neighbour = object_box(pose((0, .03, .49)), (.06, .02, .04))
    frame_, vision = scene_frame(neighbour)
    s = table_settings(tmp_path, annotation=None)
    trace = {}
    outcome = detect(frame_, "plug", s, vision, ik(), trace=trace)
    directory = write_bundle(tmp_path / "runs", new_run_id(token="0a0b0c0d"), {"arm_id": "r"}, trace, outcome)
    report, obs, arm = load_bundle(directory)
    assert arm == "r" and obs["depth_m"].shape == (200, 200)
    [result] = replay(directory, s)
    stats = next(iter(trace["table"].values()))
    assert result["rejected_by"] == stats["rejected_by"]
    assert "GRASP_PATH_COLLISION:finger" in result["rejected_by"] and result["grasp_id"] is None
```

Run: Perception command with `test/test_debug_bundle.py test/test_replay.py` → FAIL.

- [ ] **Step 2: Implement the bundle changes** in `debug_bundle.py`:

- `_table_markers`: after `marker["reason"] = checked["reason"]` add
  `for key in ("part", "wall"):\n                if checked.get(key):\n                    marker[key] = checked[key]`
  (inside the `if checked.get("reason"):` block).
- `_grasp_markers`: in the dict assigned to `row["table"]`, add `"covered": stats.get("covered"),`.
- `build_report`: add to the `grasp` dict
  `"pad_offset_m": best.get("pad_offset_m"), "object_top_z_base_m": best.get("object_top_z_base_m"),`
  `"T_camera_grasp": best.get("T_camera_grasp"), "required_opening_m": best.get("required_opening_m"),`.
- Add helpers:

```python
BOX_EDGES = ((0, 1), (0, 2), (0, 4), (1, 3), (1, 5), (2, 3), (2, 6), (3, 7), (4, 5), (4, 6), (5, 7), (6, 7))


def _box_outline(cv2, image, K, T_camera_frame, lo, hi, colour):
    T = np.asarray(T_camera_frame, dtype=np.float64)
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    pixels = _project(K, corners @ T[:3, :3].T + T[:3, 3])
    if pixels is None:
        return
    for a, b in BOX_EDGES:
        cv2.line(image, pixels[a], pixels[b], colour, 1, cv2.LINE_AA)


def _gripper_to_draw(trace, report):
    """(T_camera_grasp, opening, offset, BGR colour) of the chosen grasp, else the first checked table grasp."""
    grasp = report.get("grasp") or {}
    if grasp.get("T_camera_grasp") and grasp.get("required_opening_m"):
        return grasp["T_camera_grasp"], grasp["required_opening_m"], grasp.get("pad_offset_m") or 0.0, (0, 255, 0)
    for stats in (trace.get("table") or {}).values():
        for row in stats.get("checked") or []:
            if row.get("T_camera_grasp") and row.get("opening_m"):
                return row["T_camera_grasp"], row["opening_m"], row.get("pad_offset_m") or 0.0, (0, 0, 255)
    return None


def _draw_bin_and_gripper(cv2, image, K, trace, report):
    frame = trace.get("frame") or {}
    cfg = trace.get("bin")
    if cfg and frame.get("T_base_camera") is not None:
        from .bin_check import bin_frame

        lx, ly, lz = cfg["inner_size_m"]
        rim = np.array([[sx * lx / 2, sy * ly / 2, lz, 1.0] for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
        camera_bin = np.linalg.inv(np.asarray(frame["T_base_camera"], dtype=np.float64)) @ bin_frame(cfg)
        pixels = _project(K, (rim @ camera_bin.T)[:, :3])
        if pixels is not None:
            cv2.polylines(image, [np.array(pixels, np.int32)], True, (255, 255, 0), 2, cv2.LINE_AA)
    drawn = _gripper_to_draw(trace, report)
    if drawn and trace.get("gripper"):
        from pose6d_grasp_tables.gripper_model import GripperModel

        T, opening, offset, colour = drawn
        for lo, hi in GripperModel.from_config(trace["gripper"]).boxes_G(opening, offset).values():
            _box_outline(cv2, image, K, T, lo, hi, colour)
```

  and in `render_images` call `_draw_bin_and_gripper(cv2, pose, K, trace, report)` right before
  `images["pose.jpg"] = pose`.
- Add the depth writer and call it in `write_bundle` after the image loop:

```python
def _write_depth(directory: Path, run: dict, trace: dict) -> bool:
    """depth.npz for offline replay: float16 depth (m), K, T_base_camera, joints, ids and one uint8 mask each."""
    frame = trace.get("frame")
    if not frame or frame.get("depth_m") is None:
        return False
    pairs = [(str(iid), item["mask"]) for iid, item in (trace.get("instances") or {}).items()
             if item.get("mask") is not None]
    base_camera = frame.get("T_base_camera")
    np.savez_compressed(
        directory / "depth.npz",
        depth_m=np.asarray(frame["depth_m"], dtype=np.float16),
        K=np.asarray(frame["K"], dtype=np.float64),
        T_base_camera=np.asarray(base_camera if base_camera is not None else np.full((4, 4), np.nan), dtype=np.float64),
        joint_positions_rad=np.asarray(frame.get("joint_positions_rad") or [np.nan] * 6, dtype=np.float64),
        arm_id=np.array(str(run.get("arm_id", ""))),
        object_id=np.array(str(trace.get("object_id") or run.get("object_id", ""))),
        instance_ids=np.array([iid for iid, _ in pairs], dtype=str),
        **{f"mask_{index}": np.asarray(mask, dtype=np.uint8) for index, (_, mask) in enumerate(pairs)})
    return True
```

```python
    try:
        if _write_depth(directory, run, trace):
            report["depth_file"] = "depth.npz"
    except Exception as error:  # noqa: BLE001 - the report is still worth keeping
        report["depth_error"] = f"{type(error).__name__}: {error}"
```

Update the module docstring's file list with `depth.npz`.

- [ ] **Step 3: Implement `replay.py`**

```python
"""Re-run table screening offline from a debug bundle: ``python3 -m pose6d_perception.replay <bundle_dir>``.

Reads ``report.json`` (object id, per-instance WAPR poses) and ``depth.npz`` (depth, K, T_base_camera, SAM
masks), loads the config tree and models like the node does, and prints one JSON line per reliable instance:
covered check, rejection counts and the chosen grasp. IK is not available offline: every IK call answers
reachable, so the result shows what the depth, bin and ranking stages decide. Use it on the Mac to tune
``grasp_collision`` tolerances against real pile scenes copied from the robot.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np

from .config import load_served_settings
from .ik import DriverIkPort
from .pipeline import _enabled_table, _screen_table_instance

OFFLINE_IK = DriverIkPort(lambda position, quaternion, seed: (True, 0, [0.0] * 6, "offline"))


def load_bundle(bundle_dir):
    """(report, obs, arm_id) from a bundle written by ``debug_bundle.write_bundle``."""
    bundle = Path(bundle_dir)
    report = json.loads((bundle / "report.json").read_text(encoding="utf-8"))
    with np.load(bundle / "depth.npz") as data:
        ids = [str(value) for value in data["instance_ids"]]
        obs = {"depth_m": data["depth_m"].astype(np.float32), "K": data["K"].copy(),
               "T_base_camera": data["T_base_camera"].copy(),
               "joint_positions_rad": data["joint_positions_rad"].tolist(),
               "instances": {iid: {"mask": data[f"mask_{index}"].copy()} for index, iid in enumerate(ids)}}
        arm = str(data["arm_id"])
    return report, obs, arm


def replay(bundle_dir, settings) -> list:
    report, obs, _ = load_bundle(bundle_dir)
    model = settings.models[report["object_id"]]
    table, problem = _enabled_table(model)
    if table is None:
        raise ValueError(f"no enabled grasp table for {report['object_id']}: {problem}")
    results = []
    for row in report.get("instances") or []:
        if row.get("pose_reliable") is not True or not row.get("pose_camera_object"):
            continue
        item = {"instance_id": row["instance_id"], "pose_camera_object": row["pose_camera_object"]}
        candidates, rejected, stats = _screen_table_instance(item, obs, table, settings, OFFLINE_IK, model)
        results.append({"instance_id": row["instance_id"], "covered": stats.get("covered"),
                        "rejected_by": dict(stats.get("rejected_by") or {}),
                        "reasons": sorted({str(r.get("reason")) for r in rejected}),
                        "grasp_id": candidates[0]["grasp_id"] if candidates else None,
                        "object_top_z_base_m": candidates[0]["object_top_z_base_m"] if candidates else None})
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m pose6d_perception.replay", description=__doc__.splitlines()[0])
    parser.add_argument("bundle_dir")
    parser.add_argument("--config-root", default="config", help="repo config/ directory (default: ./config)")
    parser.add_argument("--model-root", default=None, help="pose6d models root (default: $POSE6D_MODEL_ROOT or /models)")
    parser.add_argument("--arm", default=None, help="served arm to use (default: the bundle's arm)")
    args = parser.parse_args(argv)
    _, _, bundle_arm = load_bundle(args.bundle_dir)
    served = load_served_settings(Path(args.config_root), Path(args.model_root) if args.model_root else None)
    arm = args.arm or bundle_arm
    if arm not in served:
        parser.error(f"arm {arm!r} is not served by {args.config_root}; pass --arm")
    for result in replay(args.bundle_dir, served[arm]):
        print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Run the tests**

Run: Perception command with `test/test_debug_bundle.py test/test_replay.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/perception/pose6d_perception
git commit -m "feat(pose6d): save depth in debug bundles and replay screening offline

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 8: Docs, import test, full suites

**Files:**
- Modify: `website/docs/development/pose6d-grasp-tables.md`
- Modify: `src/perception/pose6d_perception/test/test_imports.py`

- [ ] **Step 1: Import test** — add `"gripper_sweep", "object_render", "bin_check", "table_screening",
  "scene_fixtures", "replay", "debug_bundle"` to the parametrize list in `test/test_imports.py` (skip names
  already present). Run: Perception command with `test/test_imports.py` → PASS.

- [ ] **Step 2: Docs** — in `website/docs/development/pose6d-grasp-tables.md`:
  - in "### 本包新增字段" state that `pad_offset_m` is now filled: contact distance from the pad centre toward
    the fingertip, from `grasp_tables.pad_offsets_m` (default `[0.0, 0.010, 0.020]`); the TCP is
    `T_O_G · Tz(−pad_offset_m)`;
  - in "### 步骤 5" add that every approach is classified at each offset with the gripper body moved back;
    in "### 步骤 6" the tip penalty `score × (1 − 0.3 · offset / 0.03)`; in "### 步骤 7" that NMS keeps one row
    per pose and then emits every passing offset with both rolls (up to `max_grasps × len(pad_offsets_m)` rows);
  - replace "### IK 检查（Top-N）" text about the corridor cylinder with the new order (tilt bins 10°, then
    score; first 20; sweep → bin → grasp IK → prepare IK; first pass wins) and "### 实例最优选择" with
    "物体最高点（base z）优先，然后关节行程";
  - add a new `## 堆叠场景` section before `## 已知限制` covering: why (live run 2026-12-09, two touching plugs,
    all 20 checked grasps rejected by the 114 mm cylinder); 夹爪扫掠检查 (finger/palm boxes = generator boxes,
    `gripper.wrist_boxes` in the TCP frame, stretched by `entry_depth_m + prepare_distance_m`, ray rule, clusters,
    `near_plane_m`, ROI stride, observed fraction); 目标自身像素 (dense samples, z-buffer, `self_mask_dilation_px`,
    `self_tolerance_m`); 被压住 (`OBJECT_COVERED`, convex hull of the mask, `cover_tolerance_m`,
    `cover_minimum_pixels`); 料箱 (`profiles.<name>.bin` keys, wall names, `prepare_outside_bin`, how to measure
    the bin in base_link); 调参 (`depth.npz`, `python3 -m pose6d_perception.replay <bundle_dir> --config-root config --model-root <models>`);
  - in "### 新增 reason / status 值" add `OBJECT_COVERED`, `BIN_COLLISION`, `DEPTH_MISSING_OR_OCCLUDED` (table
    path), `POSE_OUTSIDE_IMAGE`, and the `GRASP_PATH_COLLISION:<part>` / `BIN_COLLISION:<wall>` rejected_by keys;
  - in "### 诊断信息（debug bundle）" add `depth.npz`, `row.table.covered`, the marker `part`/`wall`, and the
    bin rim + gripper outline on `pose.jpg`;
  - in "## 测试" list the new test files.
  No IPs, hostnames or tokens.

- [ ] **Step 3: Build the site** — `(cd website && npm run build)`. Expected: build succeeds (dead links fail the build).

- [ ] **Step 4: Full suites**

Run: Tables command with `test/`; Perception command with `test/`; Web command with `test/`.
Expected: all PASS. Record the counts in the report.

- [ ] **Step 5: Commit**

```bash
git add website/docs/development/pose6d-grasp-tables.md src/perception/pose6d_perception/test/test_imports.py
git commit -m "docs(pose6d): document grasp selection in cluttered bins

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

## After the plan (not tasks for implementers)

- Push, open the PR against `feat/pose6d-grasp-tables` (or `main` once #141 merges), watch CI.
- Deploy to SJD per the rollout in the spec: check the host branch, backups and other sessions first; rebuild
  the image; regenerate and enable `eu_plug_1124`; measure the bin and the wrist boxes; run pile detections on
  r and l (no motion); tune with `replay` on the bundles.
