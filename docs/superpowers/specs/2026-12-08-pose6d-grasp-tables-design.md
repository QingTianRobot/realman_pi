# pose6d grasp tables (poseMarker format, AG2F90-C generator) — design

Date: 2026-12-08. Status: approved in conversation, awaiting spec review.

## Goal

Replace the four hand-placed contact discs per object with a per-object **grasp table**: many full
parallel-gripper poses in the object frame, generated from the object's mesh for our gripper. At detection
time `pose6d_perception` looks the table up by `object_id`, filters it against the live scene and arm, and
returns the best grasp. An operator uploads an OBJ on `:8765/pose6d.html`, generates the table, previews it
and enables it.

## Decisions (from the 2026-12-08 conversation)

| Topic | Decision |
|---|---|
| Table format | poseMarker `posemarker.grasp_asset/1` (`grasps.npz` + `meta.json`), so the poseMarker loader and conventions apply |
| poseMarker code | Vendored as plain source (not a git submodule) into realman_pi |
| Generator | Our own pure-numpy generator for the Changingtek AG2F90-C (90 mm). poseMarker's real screening lives in the ps-wkc `fbg` package (R1Pro pads, coal), which is not in the poseMarker repo and not reachable |
| Where it runs | Child process started by the `:8765` web backend (approach A) |
| Upload | OBJ only; the operator picks the unit (m / cm / mm) |
| Going live | Generate → 3D preview → **Enable** click; next detection uses it, no restart |
| Old annotations | Table first; objects without an enabled table keep the contact-disc path |
| Best grasp | Topmost object first (as today), then highest table score, then least joint travel |

## Out of scope

- Teaching YOLO a new class or registering a mesh in the WAPR server. Both are fixed at service start
  (`--model <id>=<obj>` in `pose6d-vision/compose.yaml`; YOLO weights with fixed classes). A table for an
  object YOLO/WAPR do not know is stored and previewable but never used; the page says so.
- STL/PLY upload, physics simulation of grasps, multiple gripper types.

## 1. Layout

### New package `src/perception/pose6d_grasp_tables/` (ament_python, ROS-free)

```
pose6d_grasp_tables/
  posemarker/          vendored from github.com/Mafumaful/poseMarker @87d3103 (src/posemarker):
    io.py              OBJ reader, GraspAsset (incl. select(): score sort + position/orientation NMS),
                       load_asset, grasps.npz schema + validation (unchanged)
    gripper.py         schematic gripper segments for previews (unchanged)
    VENDORED.md        source commit, what was copied, what was left out (viz.py/cli.py need plotly)
  gripper_model.py     AG2F90-C finger/palm boxes in the grasp frame G
  generator.py         antipodal sampling, screening, scoring -> poseMarker arrays
  table.py             write/read a model directory (draft/enabled), model.json, sha256
  job.py               `python3 -m pose6d_grasp_tables.job <model_dir>`: runs generator, writes job.json
test/                  pytest, Mac-runnable (numpy only)
```

Vendored files keep their module docstrings and get a one-line header naming the upstream commit. Only
import paths change (`posemarker.` -> `pose6d_grasp_tables.posemarker.`).

### Models directory

`POSE6D_MODEL_DIR` (SJD: `~/code/jiexiebiall/pose6d-models`), mounted `/models` read-only in
`pose6d_perception` (as today) and newly read-write in `realman_web_control`.

```
<object_id>/
  mesh.obj             uploaded mesh, bytes unchanged
  model.json           {object_id, label, mesh_file, mesh_scale_to_m, mesh_sha256, created_at}
  job.json             {state: queued|running|done|failed, progress 0..1, message, started_at, finished_at}
  draft/grasps.npz, draft/meta.json      latest generated table
  tables/<stamp>/                        copies of enabled drafts (newest 3 kept)
  enabled -> tables/<stamp>              relative symlink, swapped atomically on Enable
```

`grasps.npz` carries one extra field beside the poseMarker ones: `entry_depth_m`, how far the object reaches
back from G toward the palm inside the jaw column. Detection starts the approach corridor and the prepare
pose there.

`object_id` matches `^[a-z0-9_]{1,48}$`. Existing models (`eu_plug_1124/` with its own file names) gain
`model.json`/`draft/`/`enabled/` beside their files; their mesh is referenced by `mesh_file`, never moved.

### Registration in `pose6d_perception`

Objects come from `config/ros/pose6d_perception.yaml` `models:` (as today) **plus** every
`<model_root>/<id>/model.json` not already in the config. Config entries win for overlapping keys, so
`eu_plug_1124` keeps label, sha and annotation file and additionally gets `enabled/` if present.

## 2. Generator (AG2F90-C)

Inputs: mesh (scaled to metres), gripper model, parameters (defaults in brackets, all in
`config/ros/pose6d_perception.yaml` under a new `grasp_tables:` section).

1. **Mesh checks.** ≥ 4 faces, finite, scaled bounding-box diagonal 5 mm–500 mm, outward orientation from
   the signed volume (flip all faces if negative). Non-watertight meshes are allowed but flagged in
   `meta.caveats` (ray pairing may miss the far side).
2. **Surface samples.** Area-weighted points with face normals [`n_samples` 4000] and a dense set for
   collision checks [`n_dense` 30000], fixed seed per object (reproducible).
3. **Antipodal pairs.** From each sample p (normal n) cast a ray along −n; first hit q beyond 0.5 mm with
   normal n_q. Keep when `width = |q − p|` lies in [`min_width_m` 0.002, `max_opening_m − 2·clearance_m`]
   and both normals lie in the friction cone of the closing axis `y = (p − q)/|p − q|`:
   `min(n·y, −n_q·y) ≥ cos(atan μ)` [μ 0.5, as in poseMarker]. Ray–triangle intersection is vectorised
   Möller–Trumbore over face chunks.
4. **Approach enumeration.** Grasp centre c = (p + q)/2; for k in 0..`approach_steps`−1 [12] rotate a
   reference axis about y to get the approach +z (⟂ y); x = y × z. G origin = c (pad centre, `pad_offset_m`
   = 0). Each pair is emitted twice, once with +y toward p and once toward q (jaw roll 180°), so the table
   holds both roll variants and detection needs no roll loop.
5. **Gripper collision (open jaws).** `gripper_model.py` gives axis-aligned boxes in G for the two open
   fingers (pad faces at ±(width/2 + clearance)), finger thickness / width / depth and the palm behind the
   fingers. Box sizes come from the AG2F90-C URDF finger meshes
   (`src/rm65_description/meshes/ctag2f90c/*Pad_Link.STL`, `*_2_Link.STL`, `base_link.STL`) measured once
   when the module is written and stored as constants with their source; `config gripper:` values
   (`max_opening_m`, `finger_depth_m`, `finger_thickness_m`, `clearance_m`) stay authoritative where they
   overlap. Reject when any dense point lies inside a finger or the palm box (`palm_object_clearance`,
   `finger_overlaps_object_when_open`), or inside the pad area between the open jaw and the contact
   (`closing_blocked`: the pads would touch another surface first). Contacts always sit at the pad centre
   (G origin = contact midpoint), so there is no separate pad-edge check.
6. **Score** in [0, 1]: 0.5 × friction margin (cone slack) + 0.3 × width margin (distance from both opening
   limits) + 0.2 × palm margin (1 − `entry_depth_m` / palm distance). Passing grasps get `closure_ok = True`.
7. **De-duplicate and cap.** Vendored NMS (5 mm, 10°), keep the best `max_grasps` [500] passing grasps and
   up to 1000 rejected ones (highest score) with `reject_reason` tokens.
8. **Output.** All `GRASP_FIELDS` of the poseMarker schema; `approach_angle_from_down_deg` against object
   −z (meaningless after the live pose, kept for format compatibility); `meta.json` with schema, units,
   frames, counts, gripper parameters, generator parameters, mesh sha256, caveats. The vendored
   `load_asset` must accept the result (tested).

Frame contract: G +y closing toward contact 0, +z approach (fingertips toward +z), origin between the pads.
Our `tcpgrip` TCP closes along y (`gripper.closing_axis: y`) and approaches along +z with its origin at the
grasp centre, so `T_grasp_tcp` stays identity: `T_B_TCP = T_B_C · T_C_O · T_O_G`.

Runtime target: ≤ 60 s for a 50 k-face mesh on the SJD CPU; `job.json` progress updated per stage.

## 3. Detection, page, errors, tests

### Detection (`pose6d_perception`)

For an instance whose object has `enabled/grasps.npz` (loaded lazily, reloaded when its mtime changes):

1. Take `closure_ok` grasps; to base: `T_B_G = T_B_C · T_C_O · T_O_G`.
2. Cheap filters in order, each recording counts per reason: width ≤ `max_opening_m − 2·clearance_m`;
   down angle of +z ≤ `grasp_selection.maximum_down_angle_deg`; prepare pose (back off
   `prepare_distance_m` along −z) inside the profile `workspace_m` with the gripper body.
3. Top `table_check_limit` [20] by score go through the existing approach-corridor depth check and grasp +
   prepare IK (both jaw rolls are separate table rows, see generator step 4).
4. Instance result = highest score that passes, tie by joint travel. Across instances: existing rule
   (highest contact z, then joint travel).

Objects without an enabled table use the current contact-disc screening unchanged. The debug bundle gains
`instances[].table` = {grasps_total, passed_cheap, checked, rejected_by: {reason: count}, best: {...}} and
markers for the checked grasps (same `grasps` marker list as today, grasp ids `t<index>`), so the hover
inset keeps working.

### `/pose6d.html` "物体模型" section

- List of models (from the models directory): id, label, unit, mesh size, table state (none / draft /
  enabled, counts), WAPR status (id in the pose server's hello `models`, probed at most every 30 s; "未知"
  when the server does not answer). YOLO is a fixed-class model and is not probed; the panel says that new
  objects need YOLO/WAPR work outside this page.
- Upload form: OBJ file (≤ 50 MB), object id, label, unit m/cm/mm. Creates `<id>/` (refuses an existing id
  unless "replace mesh" is ticked, which also clears draft/enabled).
- Generate button → `POST /api/pose6d/models/<id>/generate` starts `python3 -m pose6d_grasp_tables.job`;
  one job at a time per server; page polls `GET /api/pose6d/models/<id>` for `job.json`.
- Preview (three.js, existing bundle): mesh + top-N gripper wire-frames from the draft, score slider, count
  of passing / rejected by reason.
- Enable button → `POST /api/pose6d/models/<id>/enable` copies draft → enabled atomically (temp dir +
  rename).
- Write endpoints follow the existing `:8765` POST endpoints (the server is currently never read-only).

### Errors

- Upload: wrong extension, oversize, unparsable OBJ, bad id, existing id → 4xx with a Chinese message.
- Generation: mesh check failures, object wider than the gripper everywhere, 0 passing grasps → job
  `failed` with the reason; `enabled/` is never touched by a job.
- Detection: unreadable or schema-invalid enabled table, or a table generated from a different mesh
  (sha256 mismatch) → that object falls back to contact discs if it has them, else `no_candidate` with
  "抓取表不可用：<reason>"; the reason is also in the debug bundle. A newly uploaded object is registered
  when `pose6d_perception` restarts; enabling a table for an already registered object needs no restart.

### Tests

- Generator on primitives with known answers: 40 mm cube (widths 40 mm, closing axes along face normals,
  no grasp through the body), 30 mm × 80 mm cylinder (side grasps across the diameter, none along the
  80 mm axis), a 120 mm cube (0 passing: wider than the gripper).
- `eu_plug_1124` mesh: ≥ 1 passing grasp, all widths ≤ 80 mm, `load_asset` accepts the output.
- Vendored loader round trip; frame contract (G +y/+z) on a hand-built grasp.
- Detection: fake table + fake vision/IK (pattern of `test_pipeline.py`): filter order, top-20 limit,
  selection rule, fallback to discs, unreadable table.
- Web: upload/generate/enable/list endpoints with a temp models dir and a stub job; Playwright: upload form,
  job progress, preview, enable.

## Rollout

1. PR with package + generator + detection + page; docs page `website/docs/development/pose6d-grasp-tables.md`
   (new route added to `website/tests/site.spec.ts`), compose mount change.
2. Deploy to SJD (web_control + pose6d_perception), generate and enable `eu_plug_1124`, run live
   detections on r and l (perception only).
