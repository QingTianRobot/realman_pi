import json
from datetime import datetime, timezone

import numpy as np

from pose6d_perception.debug_bundle import RUN_ID_PATTERN, new_run_id, prune_runs, write_bundle
from pose6d_perception.pipeline import detect

from test_pipeline import FakeVision, frame, ik, settings


def _instances():
    mask = np.zeros((40, 40), np.uint8)
    mask[15:25, 15:25] = 1
    return {"o:0": {"status": "ok", "mask": mask, "detection_id": "0", "class_name": "plug",
                    "confidence": 0.91, "bbox": [14, 14, 26, 26]}}


def test_run_id_is_sortable_and_validated():
    run_id = new_run_id(datetime(2026, 12, 7, 6, 5, 4, 321000, tzinfo=timezone.utc), "abcdef12ff")
    assert run_id == "20261207T060504_321Z-abcdef12"
    assert RUN_ID_PATTERN.match(run_id)


def test_ok_detection_writes_report_and_overlays(tmp_path):
    trace = {}
    outcome = detect(frame(), "", settings(), FakeVision(instances=_instances()), ik(), trace=trace)
    assert outcome.reason == "ok"
    run_id = new_run_id(token="00ff00ff")
    directory = write_bundle(tmp_path, run_id, {"arm_id": "r", "stages": [{"stage": "segment", "elapsed_sec": 0.1}]},
                             trace, outcome)
    report = json.loads((directory / "report.json").read_text())
    assert report["run_id"] == run_id and report["outcome"]["reason"] == "ok"
    assert set(report["images"]) == {"rgb.jpg", "yolo.jpg", "sam.jpg", "pose.jpg", "depth.jpg"}
    assert all((directory / name).is_file() for name in report["images"])
    [row] = report["instances"]
    assert row["class_name"] == "plug" and row["selected"] is True and row["pose_reliable"] is True
    assert report["grasp"]["instance_id"] == row["instance_id"] and report["grasp"]["T_camera_grasp_tcp"]


def test_failure_without_frame_still_writes_report(tmp_path):
    from pose6d_perception.pipeline import DetectionOutcome

    directory = write_bundle(tmp_path, new_run_id(token="1"), {"arm_id": "r", "stages": []}, {},
                             DetectionOutcome("capture_failed", "no depth"))
    report = json.loads((directory / "report.json").read_text())
    assert report["images"] == [] and report["outcome"]["reason"] == "capture_failed"


def test_prune_keeps_newest(tmp_path):
    ids = [new_run_id(datetime(2026, 12, 7, 6, 0, second, tzinfo=timezone.utc), "a") for second in range(5)]
    for run_id in ids:
        (tmp_path / run_id).mkdir()
    (tmp_path / "not-a-run").mkdir()
    assert prune_runs(tmp_path, 2) == ids[:3]
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted(ids[3:] + ["not-a-run"])


def _markers(tmp_path, port, vision=None):
    trace = {}
    outcome = detect(frame(), "", settings(), vision or FakeVision(instances=_instances()), port, trace=trace)
    directory = write_bundle(tmp_path, new_run_id(token="2"), {"arm_id": "r", "stages": []}, trace, outcome)
    report = json.loads((directory / "report.json").read_text())
    return outcome, report["instances"][0].get("grasps")


def test_selected_grasp_region_gets_a_pixel_marker(tmp_path):
    outcome, [marker] = _markers(tmp_path, ik())
    assert outcome.reason == "ok"
    assert marker["grasp_id"] == "top" and marker["status"] == "selected"
    assert len(marker["pixel"]) == 2 and len(marker["normal_tip_pixel"]) == 2  # normal faces the camera here


def test_rejected_grasp_regions_are_still_marked_with_their_reason(tmp_path):
    outcome, [marker] = _markers(tmp_path, ik((False, 1, [], "no solution")))
    assert outcome.reason == "no_candidate"
    assert marker["status"] == "rejected" and marker["reason"] == "NO_ROLL_WITH_GRASP_AND_PREPARE_IK"
