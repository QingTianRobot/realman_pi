"""Write one detection's intermediate results as a browsable bundle (pure numpy/cv2, no rclpy).

A bundle is ``<root>/<run_id>/`` with ``report.json`` plus, when a frame was captured, ``rgb.jpg``,
``yolo.jpg`` (YOLO boxes), ``sam.jpg`` (SAM2 masks), ``pose.jpg`` (WAPR object axes, the gripper
grasp / prepare points and the jaw line), ``depth.jpg`` and ``depth.npz`` (float16 depth with masks
for offline replay). The :8765 /pose6d.html page lists and shows them.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import shutil
from typing import Any

import numpy as np

from .geometry import surface_contact_pose

IMAGE_NAMES = ("rgb.jpg", "yolo.jpg", "sam.jpg", "pose.jpg", "depth.jpg")
RUN_ID_PATTERN = re.compile(r"^\d{8}T\d{6}_\d{3}Z-[0-9a-f]{8}$")
# BGR; one colour per instance, cycled.
PALETTE = ((60, 180, 255), (80, 200, 80), (255, 140, 60), (200, 80, 220), (40, 220, 220), (90, 90, 255),
           (255, 200, 80), (160, 160, 160))


def new_run_id(now: datetime | None = None, token: str = "") -> str:
    now = now or datetime.now(timezone.utc)
    suffix = (re.sub(r"[^0-9a-f]", "", token.lower()) + "00000000")[:8]
    return now.strftime("%Y%m%dT%H%M%S_") + f"{now.microsecond // 1000:03d}Z-{suffix}"


def _finite(value: Any) -> Any:
    """JSON-safe copy: numpy to lists, NaN/inf to None, unknown objects to str."""
    if isinstance(value, np.ndarray):
        return _finite(value.tolist())
    if isinstance(value, (np.floating, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, dict):
        return {str(key): _finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(item) for item in value]
    if value is None or isinstance(value, (bool, int, str)):
        return value
    return str(value)


def _project(K: np.ndarray, points_camera: np.ndarray) -> list[tuple[int, int]] | None:
    points = np.asarray(points_camera, dtype=np.float64).reshape(-1, 3)
    if (points[:, 2] <= 1e-6).any():
        return None
    uv = (K @ (points / points[:, 2:3]).T).T
    return [(int(round(u)), int(round(v))) for u, v, _ in uv]


def _axes(cv2, image, K, T_camera_x, length_m, thickness=2):
    T = np.asarray(T_camera_x, dtype=np.float64)
    origin = T[:3, 3]
    points = _project(K, np.vstack([origin] + [origin + T[:3, axis] * length_m for axis in range(3)]))
    if points is None:
        return
    for axis, colour in enumerate(((0, 0, 255), (0, 200, 0), (255, 0, 0))):  # x red, y green, z blue
        cv2.line(image, points[0], points[axis + 1], colour, thickness, cv2.LINE_AA)


def _label(cv2, image, text, origin, colour):
    x, y = origin
    y = max(y, 14)
    (width, height), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
    cv2.rectangle(image, (x, y - height - 4), (x + width + 4, y + 2), colour, -1)
    cv2.putText(image, text, (x + 2, y - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 1, cv2.LINE_AA)


def _instance_rows(trace: dict) -> list[dict]:
    instances = trace.get("instances") or {}
    poses = {str(item.get("instance_id")): item for item in trace.get("poses") or []}
    verdicts = {str(row.get("instance_id")): row for row in trace.get("rows") or []}
    candidates = trace.get("candidates") or {}
    selected = trace.get("selected")
    selected_id = str(selected[0].get("instance_id")) if selected else None
    rows = []
    for index, (instance_id, item) in enumerate(instances.items()):
        pose = poses.get(instance_id, {})
        verdict = verdicts.get(instance_id, {})
        rejections = verdict.get("grasp_screening_rejections") or []
        rows.append({
            "instance_id": instance_id,
            "colour_index": index % len(PALETTE),
            "detection_id": item.get("detection_id"),
            "class_name": item.get("class_name"),
            "confidence": item.get("confidence"),
            "bbox": item.get("bbox"),
            "segmentation_status": item.get("status"),
            "segmentation_message": item.get("message", ""),
            "mask_pixels": item.get("mask_pixels", 0),
            "valid_depth_pixels": item.get("valid_depth_pixels", 0),
            "pose_status": pose.get("status"),
            "pose_score": pose.get("score"),
            "within_group": pose.get("within_group"),
            "pose_reliable": pose.get("pose_reliable"),
            "reliability_threshold": pose.get("reliability_threshold"),
            "pose_camera_object": pose.get("pose_camera_object"),
            "selection_status": verdict.get("selection_status") or pose.get("selection_status"),
            "selection_reason": verdict.get("selection_reason") or pose.get("selection_reason"),
            "grasp_block_reason": verdict.get("grasp_block_reason"),
            "table_problem": verdict.get("table_problem"),
            "candidate_count": len(candidates.get(instance_id, [])),
            "rejection_reasons": sorted({str(r.get("reason")) for r in rejections if r.get("reason")}),
            "selected": instance_id == selected_id,
        })
    return rows


GRASP_NORMAL_MARKER_M = 0.03  # drawn length of a grasp's outward normal


def _table_markers(stats: dict, instance_id: str, chosen, K) -> list[dict]:
    markers = []
    for checked in stats.get("checked") or []:
        try:
            contact = np.asarray(checked["T_camera_contact"], dtype=np.float64)
        except (KeyError, TypeError, ValueError):
            continue
        normal = -contact[:3, 2]
        points = _project(K, np.vstack([contact[:3, 3], contact[:3, 3] + GRASP_NORMAL_MARKER_M * normal]))
        if points is None:
            continue
        marker = {"grasp_id": checked["grasp_id"], "pixel": list(points[0]), "normal_tip_pixel": list(points[1]),
                  "status": "selected" if chosen == (instance_id, checked["grasp_id"]) else checked["status"]}
        if checked.get("reason"):
            marker["reason"] = checked["reason"]
            for key in ("part", "wall"):
                if checked.get(key):
                    marker[key] = checked[key]
        markers.append(marker)
    return markers


def _grasp_markers(trace: dict, rows: list[dict], K) -> None:
    """Give each posed instance one marker per grasp: annotated regions, or the checked table grasps.

    ``status`` is ``selected``, ``candidate``, ``rejected`` (with ``reason`` and the screening details) or
    ``unscreened`` (the pose failed the reliability gate, so the region was never screened). Instances screened
    against a grasp table also get ``table`` (counts) and markers for the grasps that reached the corridor/IK
    checks only.
    """
    tables = trace.get("table") or {}
    selected = trace.get("selected")
    chosen = (str(selected[0].get("instance_id")), selected[1].get("grasp_id")) if selected else None
    for row in rows:
        stats = tables.get(row["instance_id"])
        if stats is None:
            continue
        if selected and str(selected[0].get("instance_id")) == row["instance_id"]:
            b = selected[1]
            best_info = {"grasp_id": b.get("grasp_id"), "table_score": b.get("table_score"),
                         "joint_travel": b.get("joint_travel_score_deg")}
        else:
            best_info = None
        row["table"] = {"grasps_total": stats.get("grasps_total", 0), "passed_cheap": stats.get("passed_cheap", 0),
                        "checked": len(stats.get("checked") or []), "rejected_by": dict(stats.get("rejected_by") or {}),
                        "best": best_info, "covered": stats.get("covered")}
        if K is not None:
            row["grasps"] = _table_markers(stats, row["instance_id"], chosen, K)
    annotation = trace.get("annotation") or {}
    regions = [grasp for grasp in annotation.get("grasps", []) if isinstance(grasp, dict)]
    if K is None or not regions:
        return
    verdicts = {str(row.get("instance_id")): row for row in trace.get("rows") or []}
    candidates = trace.get("candidates") or {}
    for row in rows:
        if row["instance_id"] in tables:
            continue
        if trace.get("uses_table") and row.get("pose_reliable") is not True:
            continue  # table object with unreliable pose: don't emit disc annotation markers
        T = row.get("pose_camera_object")
        if T is None or row.get("pose_status") != "ok":
            continue
        instance_id = row["instance_id"]
        rejections = verdicts.get(instance_id, {}).get("grasp_screening_rejections") or []
        rejected = {r.get("grasp_id"): r for r in rejections}
        passed = {c.get("grasp_id") for c in candidates.get(instance_id, [])}
        markers = []
        for region in regions:
            grasp_id = region.get("grasp_id", "")
            try:
                contact, normal = surface_contact_pose(T, region["contact_region"])
            except (KeyError, TypeError, ValueError, np.linalg.LinAlgError):
                continue
            points = _project(K, np.vstack([contact[:3, 3], contact[:3, 3] + GRASP_NORMAL_MARKER_M * normal]))
            if points is None:
                continue
            marker = {"grasp_id": grasp_id, "pixel": list(points[0]), "normal_tip_pixel": list(points[1])}
            rejection = rejected.get(grasp_id) or rejected.get("*")
            if chosen == (instance_id, grasp_id):
                marker["status"] = "selected"
            elif grasp_id in passed:
                marker["status"] = "candidate"
            elif rejection is not None:
                marker.update(status="rejected", reason=rejection.get("reason"))
                for key in ("down_angle_deg", "maximum_down_angle_deg", "workspace_reason"):
                    if rejection.get(key) is not None:
                        marker[key] = rejection[key]
            elif row.get("pose_reliable") is not True:
                marker["status"] = "unscreened"
            else:
                marker["status"] = "unknown"
            markers.append(marker)
        row["grasps"] = markers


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


def build_report(run: dict, trace: dict, outcome: Any) -> dict:
    """The JSON half of a bundle: run metadata, per-stage timing, instances and the chosen grasp."""
    outcome_fields = dict(outcome.__dict__) if outcome is not None else {}
    selected = trace.get("selected")
    grasp = None
    if selected:
        item, best = selected
        grasp = {
            "instance_id": str(item.get("instance_id")),
            "grasp_id": best.get("grasp_id"),
            "roll_degrees": best.get("roll_degrees"),
            "contact_z_base_m": best.get("contact_z_base_m"),
            "object_width_m": best.get("object_width_m"),
            "closing_direction_camera": best.get("closing_direction_camera"),
            "joint_travel_score_deg": best.get("joint_travel_score_deg"),
            "table_score": best.get("table_score"),
            "T_camera_contact": best.get("T_camera_contact"),
            "T_camera_grasp_tcp": best.get("T_camera_grasp_tcp"),
            "T_camera_prepare_tcp": best.get("T_camera_prepare_tcp"),
            "pad_offset_m": best.get("pad_offset_m"),
            "object_top_z_base_m": best.get("object_top_z_base_m"),
            "T_camera_grasp": best.get("T_camera_grasp"),
            "required_opening_m": best.get("required_opening_m"),
        }
    frame = trace.get("frame")
    rows = _instance_rows(trace)
    _grasp_markers(trace, rows, np.asarray(frame["K"], dtype=np.float64) if frame and frame.get("K") is not None else None)
    report = {
        **run,
        "object_id": trace.get("object_id") or run.get("object_id", ""),
        "outcome": outcome_fields,
        "instances": rows,
        "grasp": grasp,
        "table_problem": trace.get("table_problem"),
        "table_problems": trace.get("table_problems"),
        "screening": trace.get("screening"),
        "nudge": trace.get("nudge"),
        "image_size": list(frame["rgb"].shape[1::-1]) if frame else None,
        "camera_frame": frame.get("camera_frame") if frame else None,
        "T_base_camera": frame.get("T_base_camera") if frame else None,
        # Other arms' joints at capture (motion_plan clearance check); absent in replayed frames.
        "arm_states": frame.get("arm_states") if frame else None,
        "motion_plan_checked": trace.get("motion_plan_checked"),
        "images": [],
    }
    return _finite(report)


def render_images(trace: dict, report: dict) -> dict[str, np.ndarray]:
    """BGR overlays keyed by file name; empty when no frame was captured."""
    import cv2

    frame = trace.get("frame")
    if not frame or frame.get("rgb") is None:
        return {}
    rgb = np.asarray(frame["rgb"], dtype=np.uint8)
    K = np.asarray(frame["K"], dtype=np.float64)
    base = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    instances = trace.get("instances") or {}
    rows = {row["instance_id"]: row for row in report["instances"]}
    images = {"rgb.jpg": base.copy()}

    yolo = base.copy()
    for instance_id, item in instances.items():
        row = rows.get(instance_id, {})
        colour = PALETTE[row.get("colour_index", 0)]
        bbox = item.get("bbox")
        if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
            x0, y0, x1, y1 = (int(v) for v in bbox)
            cv2.rectangle(yolo, (x0, y0), (x1, y1), colour, 2)
            confidence = item.get("confidence")
            text = f"{item.get('class_name', '?')} {confidence:.2f}" if isinstance(confidence, (int, float)) else str(item.get("class_name", "?"))
            _label(cv2, yolo, text, (x0, y0), colour)
    images["yolo.jpg"] = yolo

    sam = (base * 0.55).astype(np.uint8)
    for instance_id, item in instances.items():
        mask = item.get("mask")
        if mask is None:
            continue
        colour = np.array(PALETTE[rows.get(instance_id, {}).get("colour_index", 0)], dtype=np.float32)
        region = np.asarray(mask).astype(bool)
        sam[region] = (base[region] * 0.45 + colour * 0.55).astype(np.uint8)
        contours, _ = cv2.findContours(region.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(sam, contours, -1, tuple(int(c) for c in colour), 2)
    images["sam.jpg"] = sam

    pose = sam.copy()
    for item in trace.get("poses") or []:
        T = item.get("pose_camera_object")
        if T is None or item.get("status") != "ok":
            continue
        length = 0.04 if item.get("pose_reliable") else 0.02
        _axes(cv2, pose, K, T, length, 3 if item.get("pose_reliable") else 1)
    grasp = report.get("grasp")
    # Every annotated region of a reliable pose: filled grey = candidate, hollow instance colour = rejected.
    for row in report["instances"]:
        if row.get("pose_reliable") is not True:
            continue
        colour = PALETTE[row.get("colour_index", 0)]
        for marker in row.get("grasps") or []:
            if marker["status"] == "selected":
                continue
            point, tip = tuple(marker["pixel"]), tuple(marker["normal_tip_pixel"])
            cv2.line(pose, point, tip, colour, 1, cv2.LINE_AA)
            if marker["status"] == "candidate":
                cv2.circle(pose, point, 4, (200, 200, 200), -1, cv2.LINE_AA)
            else:
                cv2.circle(pose, point, 4, colour, 1, cv2.LINE_AA)
    if grasp:
        contact = _project(K, np.asarray(grasp["T_camera_grasp_tcp"], dtype=np.float64)[:3, 3]) if grasp.get("T_camera_grasp_tcp") else None
        prepare = _project(K, np.asarray(grasp["T_camera_prepare_tcp"], dtype=np.float64)[:3, 3]) if grasp.get("T_camera_prepare_tcp") else None
        if contact and prepare:
            cv2.arrowedLine(pose, prepare[0], contact[0], (0, 255, 255), 2, cv2.LINE_AA, tipLength=0.25)
        if prepare:
            cv2.circle(pose, prepare[0], 6, (0, 255, 255), 2, cv2.LINE_AA)
            _label(cv2, pose, "prepare", (prepare[0][0] + 8, prepare[0][1]), (0, 255, 255))
        if contact:
            cv2.circle(pose, contact[0], 7, (0, 0, 255), -1, cv2.LINE_AA)
            _label(cv2, pose, f"grasp {grasp.get('grasp_id')}", (contact[0][0] + 8, contact[0][1] + 16), (0, 200, 255))
        if grasp.get("T_camera_grasp_tcp") and grasp.get("closing_direction_camera") and grasp.get("object_width_m"):
            centre = np.asarray(grasp["T_camera_grasp_tcp"], dtype=np.float64)[:3, 3]
            half = 0.5 * float(grasp["object_width_m"]) * np.asarray(grasp["closing_direction_camera"], dtype=np.float64)
            jaws = [_project(K, centre + sign * half) for sign in (-1.0, 1.0)]
            if all(jaws):
                cv2.line(pose, jaws[0][0], jaws[1][0], (255, 0, 255), 2, cv2.LINE_AA)
                for jaw in jaws:
                    cv2.circle(pose, jaw[0], 4, (255, 0, 255), -1, cv2.LINE_AA)
        if grasp.get("T_camera_grasp_tcp"):
            _axes(cv2, pose, K, grasp["T_camera_grasp_tcp"], 0.03, 2)
    _draw_bin_and_gripper(cv2, pose, K, trace, report)
    images["pose.jpg"] = pose

    depth = np.asarray(frame.get("depth_m"), dtype=np.float32) if frame.get("depth_m") is not None else None
    if depth is not None and depth.shape == rgb.shape[:2]:
        valid = depth > 0
        scaled = np.zeros(depth.shape, np.uint8)
        if valid.any():
            low, high = np.percentile(depth[valid], (2, 98))
            span = max(float(high - low), 1e-3)
            scaled[valid] = np.clip((depth[valid] - low) / span * 254 + 1, 1, 255).astype(np.uint8)
        coloured = cv2.applyColorMap(255 - scaled, cv2.COLORMAP_TURBO)
        coloured[~valid] = 0
        images["depth.jpg"] = coloured
    return images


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


def write_bundle(root: str | Path, run_id: str, run: dict, trace: dict, outcome: Any, *, keep_runs: int = 50) -> Path:
    """Write ``report.json`` (last, so a listed run is complete) and the overlays; prune old runs."""
    import cv2

    if not RUN_ID_PATTERN.match(run_id):
        raise ValueError(f"invalid run id {run_id!r}")
    directory = Path(root) / run_id
    directory.mkdir(parents=True, exist_ok=True)
    report = build_report({**run, "run_id": run_id}, trace, outcome)
    try:
        images = render_images(trace, report)
    except Exception as error:  # noqa: BLE001 - the report is still worth keeping
        images = {}
        report["render_error"] = f"{type(error).__name__}: {error}"
    for name, image in images.items():
        if cv2.imwrite(str(directory / name), image, [cv2.IMWRITE_JPEG_QUALITY, 85]):
            report["images"].append(name)
    try:
        if _write_depth(directory, run, trace):
            report["depth_file"] = "depth.npz"
    except Exception as error:  # noqa: BLE001 - the report is still worth keeping
        report["depth_error"] = f"{type(error).__name__}: {error}"
    temporary = directory / ".report.json.tmp"
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(directory / "report.json")
    prune_runs(root, keep_runs)
    return directory


def prune_runs(root: str | Path, keep_runs: int) -> list[str]:
    """Delete the oldest run directories beyond ``keep_runs``; return the removed ids."""
    root = Path(root)
    if keep_runs < 1 or not root.is_dir():
        return []
    runs = sorted((path for path in root.iterdir() if path.is_dir() and RUN_ID_PATTERN.match(path.name)),
                  key=lambda path: path.name)
    removed = []
    for path in runs[:-keep_runs]:
        shutil.rmtree(path, ignore_errors=True)
        removed.append(path.name)
    return removed
