# pose6d grasp selection in cluttered bins (gripper swept-volume check) — design

Date: 2026-12-09. Status: approved in conversation; §0 and the near-plane, ROI-stride and convex-hull points
added while planning.
Branch `feat/pose6d-clutter-grasps`, based on `feat/pose6d-grasp-tables` (PR #141).

## Problem

Live run `20261209T032322_316Z-41189454` (SJD, arm r, `eu_plug_1124`): two plugs touching, centres 4.9 cm
apart, the neighbour 1.2 cm higher. The enabled grasp table gave 22 grasps that passed the cheap filters; all
20 checked were rejected `GRASP_PATH_COLLISION`. The table path checks a cylinder of diameter
`max_opening_m + 2·finger_thickness_m` = 114 mm from 1 cm to 10 cm above the grasp entry, and every depth
point inside it counts, including the neighbour and the target itself. In a bin pile almost every grasp
fails this way. The orientation of the jaws never matters, so a grasp whose fingers would slip between
neighbours is rejected like any other.

## Decisions (from the 2026-12-09 conversation)

| Topic | Decision |
|---|---|
| Scene | Deep pile in a bin |
| Scope | Grasp selection only; perception quality in piles (YOLO misses, WAPR poses) gets its own spec later |
| Bin | Fixed bin at a known place per arm, configured; gripper checked against its walls explicitly |
| Tilt | Keep `grasp_selection.maximum_down_angle_deg` (40°); prefer near-vertical grasps |
| Covered objects | Not allowed: an object with anything resting on it is rejected; the pile is cleared top-down |
| Approach | A: gripper-shaped swept-volume check against depth, target's own points excluded via the posed mesh |
| Fingertips vs support | Generator emits pad offsets (contact nearer the fingertip), stored in poseMarker's `pad_offset_m`; tables are regenerated |

## Out of scope

- Detection and pose quality in piles; the contact-disc fallback path (keeps the cylinder); generator changes
  other than pad offsets (§0); motion, BT changes, or strategies for "nothing graspable" (shaking, pushing).

## 0. Pad offsets (generator)

Found while planning: the generator models the 60 mm AG2F90-C pads centred on the contact, so the fingertips
reach 30 mm past the grasp centre. On `eu_plug_1124` (40 × 40 × 51 mm) the grasp centre of every
object-axis-aligned approach is only 6–25 mm (median 20–25 mm) from the object's far side, so when the plug
rests on that side the fingertips would go 5–24 mm into the belt or bin floor. An honest gripper check
(§1) would reject almost every grasp in a bin.

- `pad_offset_m` (existing poseMarker field, so far always 0): the gripper body sits `pad_offset_m` back
  along −z from G, so the contact is that far from the pad centre toward the fingertip. The fingertips then
  reach `pad_length_m/2 − pad_offset_m` past G. The TCP (pad centre) is `T_O_G · Tz(−pad_offset_m)`.
- New generator key `grasp_tables.pad_offsets_m` [`[0.0, 0.010, 0.020]`]: each grasp pose is checked at
  every offset (finger, palm and closing checks shifted with the body); every passing offset is a table row.
- Score gains a fingertip penalty: `score × (1 − 0.3 · pad_offset_m / (pad_length_m/2))`.
- NMS runs on one representative per pose (its best passing offset, first roll); every passing offset of a
  kept pose is emitted, with both rolls. `max_grasps` counts poses per roll, so a table holds up to
  `max_grasps × len(pad_offsets_m)` rows.
- Detection: grasp TCP `T_C_G · Tz(−pad_offset)`; prepare TCP `prepare_contact · Tz(−pad_offset)`.
- The `/pose6d.html` preview draws each gripper shifted by its `pad_offset_m`.
- Generation time grows about ×3 (`eu_plug_1124`: 22 s → about 65 s on SJD). Existing tables (all offsets 0)
  stay valid; `eu_plug_1124` is regenerated at deploy.

## 1. Gripper swept-volume check (table path)

New module `pose6d_perception/gripper_sweep.py`, ROS-free, numpy + cv2 only.

### Gripper boxes

All boxes are axis-aligned in the grasp frame G (+y closing toward contact 0, +z approach toward the
fingertips, origin between the pads; `T_grasp_tcp` is identity, see the grasp tables design):

- **fingers** (two) and **palm**: exactly the open-jaw boxes (shifted by the row's `pad_offset_m`) `pose6d_grasp_tables.gripper_model.GripperModel`
  builds for the generator's collision step at the grasp's width (pad faces at ±(width/2 + clearance)), so
  detection checks the same shape the generator screened against the mesh;
- **wrist**: new config `gripper.wrist_boxes`, a list of `{name, center_m: [x,y,z], size_m: [x,y,z]}` in the
  TCP frame, for the parts behind the flange (RM65 link 6, the wrist camera and its bracket). Defaults are
  measured from `src/rm65_description` meshes when the module is written and must be re-measured on the
  robot; values are stored in `config/ros/pose6d_perception.yaml`.

`GripperModel` is shared with the generator, so detection and generation use one gripper. Finger and palm
values in `config/ros/pose6d_perception.yaml` `gripper:` stay authoritative where they overlap.

### Sweep

The gripper moves in a straight line along its approach axis from the prepare pose to the grasp. The prepare
pose backs off `grasp_target.prepare_distance_m` from the entry point, which is `entry_depth_m` behind G, so
the swept volume of each box is the same box extended by `entry_depth_m + prepare_distance_m` along −z. No
path sampling.

### Ray test

For the image ROI that the swept boxes project to (the whole image when a box corner lies behind the near
plane). An ROI larger than `maximum_roi_pixels` is sampled on a pixel stride so at most that many rays are
tested (found while planning: from the wrist camera the palm and wrist sweep come within a few cm of the
camera or pass behind it, so their ROI is most of the image; rejecting would reject every grasp).

1. Each pixel's ray is intersected with every swept box (slab method in G), giving an interval
   [near, far] per box; near is clamped to `grasp_collision.near_plane_m` [0.05]. A box part closer than that
   (or behind the camera) is not observable and is ignored like the wrist.
2. A pixel with valid depth d and an interval:
   - **self** (see below) → ignored;
   - near − tol ≤ d ≤ far + tol → **hit** for that box (something occupies the gripper's path);
   - d < near − tol → **hit** (something stands above the path, between the camera and the gripper);
   - d > far + tol → free along that ray.
3. Hits are grouped into 8-connected clusters per box part; a cluster of at least `minimum_cluster_pixels`
   pixels → `GRASP_PATH_COLLISION` with `part` = finger | palm | wrist (the part with the largest cluster).
4. Pixels whose ray crosses a box but has no valid depth are unobserved. If the observed fraction of the
   finger + palm silhouettes is below `minimum_observed_fraction` → `DEPTH_MISSING_OR_OCCLUDED`. The wrist
   boxes do not need observation (they are far above the pile and often outside the image).

`tol` = `grasp_collision.depth_tolerance_m` (existing, 2 mm).

### Target's own points

The posed mesh is rendered once per instance into a depth image: dense surface samples of the object (drawn
with the generator's area-weighted sampler, `n_dense` points and its per-object seed, cached per object id +
mesh sha256) are transformed by `T_camera_object`,
projected and splatted into a z-buffer (min depth per pixel, 3×3 dilation to close gaps). A pixel is **self**
when it lies in the target's SAM mask dilated by `self_mask_dilation_px` [5] and its depth is within
`self_tolerance_m` [0.004] of the rendered depth. Self pixels are ignored by the ray test: the generator
already guaranteed the open gripper clears the mesh.

## 2. Covered objects and the bin

### Covered check

Run once per instance, after the `within_group` reliability check passes and before any grasp is checked:
inside the convex hull of the target's SAM mask, pixels where the rendered mesh has depth and the measured
depth is more than `cover_tolerance_m` [0.006] closer to the camera than the rendered surface are "on top".
(The hull, not the mask: SAM masks the visible target only, so an object lying across it is outside the mask
but inside the hull; a touching neighbour beside the target stays outside the hull even with a few mm of pose
error.) A cluster
of at least `cover_minimum_pixels` [30] such pixels → the instance is rejected `OBJECT_COVERED`
("物体被压住"), with the pixel count in the report.

### Bin

New optional block per camera profile in `config/ros/pose6d_perception.yaml`:

```yaml
bin:
  pose_base: {x: 0.0, y: 0.0, z: 0.0, yaw_deg: 0.0}   # centre of the inner floor, in <arm>/base_link
  inner_size_m: [0.30, 0.20, 0.15]                    # inner length (x), width (y), depth (z, floor to rim)
  wall_thickness_m: 0.01
  margin_m: 0.010                                     # walls
  floor_margin_m: 0.003                               # floor (fingertips may come close to it)
```

Five oriented boxes (floor and four walls) in `<arm>/base_link`. For each grasp that passes the depth test:

- each swept gripper box (finger, palm, wrist), moved to base, is tested against each wall box with the
  separating-axis test for oriented boxes, walls grown by `margin_m` and the floor by `floor_margin_m` → `BIN_COLLISION` with the wall name;
- the prepare TCP must lie inside the opening (inner footprint shrunk by `margin_m`) and above the rim →
  otherwise `BIN_COLLISION` (`prepare_outside_bin`).

Without a `bin:` block only the depth test runs (belt/table setups, today's behaviour apart from the new
check). Config validation rejects non-finite or non-positive sizes at start.

## 3. Ranking

- **Across instances**: highest object top first — the maximum z in `<arm>/base_link` of the posed mesh's
  dense samples — then least joint travel. Replaces "highest contact z" on the table path, so the pile is
  cleared strictly top-down.
- **Within an instance**: grasps that pass the cheap filters (width, down angle, prepare workspace) are sorted
  by tilt from vertical in 10° bins, then by table score. The first `table_check_limit` [20] in that order get
  the depth test, the bin test and grasp + prepare IK; the first that passes all wins.

## 4. Debugging and replay

- Each debug bundle adds `depth.npz`: float16 depth (m), K, `T_base_camera`, mask per instance (uint8), about
  300 KB. Pruning (`keep_runs` 50) is unchanged.
- `python3 -m pose6d_perception.replay <bundle_dir> [--config <yaml>]` re-runs screening offline from the bundle
  (report poses, depth, config) and prints the per-instance result; used on the Mac to tune tolerances
  against real pile scenes.
- `report.json` per instance: `covered: {pixels, rejected}`; `table.rejected_by` gains `OBJECT_COVERED`,
  `BIN_COLLISION`, and `GRASP_PATH_COLLISION` split as `GRASP_PATH_COLLISION:finger|palm|wrist`; each checked
  grasp keeps its reason plus `part`/`wall`.
- `pose.jpg` draws the bin rim (when configured) and the outline of the chosen grasp's finger + palm boxes,
  or of the best rejected grasp when none passed.
- `/pose6d.html` shows the new reasons in Chinese, one per line, as today.

## 5. Errors

- Missing or unreadable dense samples for an object → that instance's table path reports
  `GRASP_TABLE_UNAVAILABLE` with the reason and falls back as today (contact discs if annotated).
- Render with no pixels (object outside the image) → the instance is rejected `POSE_OUTSIDE_IMAGE`.
- Finger and palm silhouettes with too little valid depth (including all of them behind the near plane) →
  `GRASP_PATH_COLLISION` is not claimed; the grasp is rejected `DEPTH_MISSING_OR_OCCLUDED` (conservative).

## 6. Tests

Mac pytest on synthetic scenes: boxes rendered into a 640×480 pinhole depth image, the target as a mesh box
with its own dense samples.

- target alone → clear; target's own points never cause a hit;
- neighbour inside a finger's path → `GRASP_PATH_COLLISION:finger`;
- same neighbour, grasp rotated 90° so the jaws close past it → clear;
- object lying on the target → `OBJECT_COVERED`; a 4 mm pose error does not trigger it;
- bin wall beside the jaws → `BIN_COLLISION`, with and without depth on the wall; prepare pose outside the
  opening → `BIN_COLLISION`;
- missing depth over the fingers → `DEPTH_MISSING_OR_OCCLUDED`;
- ranking: higher object wins over a lower one with a better score; within an instance a 5° grasp is checked
  before a 25° one with a higher score;
- replay round trip: bundle written by `write_bundle` → `replay` reproduces the same reasons;
- speed: ≤ 20 ms per checked grasp on 640×480 (rays for the image cached per K; 20 checked grasps ≤ 0.4 s).
- generator: offset rows exist and share the pose, fingertip reach is `pad_length/2 − offset`, a box on a
  floor plane gets fingertip-offset grasps that a centred pad would not.

On SJD: deploy `pose6d_perception` only, measure the bin and wrist boxes into config, run detections on a real
pile with r and l. No motion.

## Rollout

1. PR on top of #141: pad offsets in the generator and preview, module, config, ranking, bundle depth + replay, page reason strings, docs
   (`website/docs/development/pose6d-grasp-tables.md` gains a "堆叠场景" section).
2. Deploy to SJD (`pose6d_perception` and `realman_web_control`), regenerate and enable `eu_plug_1124`,
   configure the bin, live pile detections on r and l.
