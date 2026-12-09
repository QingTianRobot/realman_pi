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
    assert report["depth_file"] == "depth.npz"
    with np.load(directory / "depth.npz") as data:
        assert data["depth_m"].dtype == np.float16 and data["depth_m"].shape == (40, 40)
        ids = list(data["instance_ids"])
        assert str(data["arm_id"]) == "r"
        assert len(ids) == 1 and ids[0].endswith(":0")
        assert ids == list(trace["instances"].keys())
        assert data["mask_0"].dtype == np.uint8 and data["mask_0"].sum() == 100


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


def test_table_grasps_become_markers_and_a_table_summary(tmp_path):
    import numpy as np
    from pose6d_perception.debug_bundle import build_report

    K = np.array([[500., 0, 320], [0, 500., 240], [0, 0, 1]])
    pose = np.eye(4)
    pose[2, 3] = .5
    contact = pose.copy()
    frame = {"rgb": np.zeros((480, 640, 3), np.uint8), "K": K, "camera_frame": "cam", "T_base_camera": None}
    stats = {"grasps_total": 40, "passed_cheap": 3, "rejected_by": {"DOWN_ANGLE_EXCEEDED": 37},
             "covered": {"pixels": 4, "rejected": False},
             "checked": [{"grasp_id": "t4", "T_camera_contact": contact.tolist(), "status": "candidate", "reason": None},
                         {"grasp_id": "t1", "T_camera_contact": contact.tolist(), "status": "rejected",
                          "reason": "GRASP_PATH_COLLISION", "part": "finger"}]}
    trace = {"frame": frame, "instances": {"o:0": {"status": "ok"}},
             "poses": [{"instance_id": "o:0", "status": "ok", "pose_reliable": True, "pose_camera_object": pose.tolist()}],
             "rows": [{"instance_id": "o:0"}], "table": {"o:0": stats},
             "selected": ({"instance_id": "o:0"}, {"grasp_id": "t4", "table_score": .8})}
    report = build_report({"run_id": "x"}, trace, None)
    row = report["instances"][0]
    assert row["table"] == {"grasps_total": 40, "passed_cheap": 3, "checked": 2, "rejected_by": {"DOWN_ANGLE_EXCEEDED": 37},
                            "best": {"grasp_id": "t4", "table_score": .8, "joint_travel": None},
                            "covered": {"pixels": 4, "rejected": False}}
    assert row["grasps"][1]["reason"] == "GRASP_PATH_COLLISION" and row["grasps"][1]["part"] == "finger"
    assert row["grasps"][0]["pixel"] == [320, 240]
    assert report["grasp"]["table_score"] == .8
    assert report.get("table_problem") is None


def test_unreliable_pose_on_table_object_emits_no_disc_markers():
    import numpy as np
    from pose6d_perception.debug_bundle import build_report

    K = np.array([[500., 0, 320], [0, 500., 240], [0, 0, 1]])
    pose = np.eye(4)
    pose[2, 3] = .5
    annotation = {"grasps": [{"grasp_id": "top", "status": "reliable",
                               "contact_region": {"center_obj": [0, 0, 0], "normal_obj": [0, 0, -1],
                                                  "tangent_ref_obj": [1, 0, 0], "radius_m": .004}}]}
    frame_data = {"rgb": np.zeros((480, 640, 3), np.uint8), "K": K, "camera_frame": "cam", "T_base_camera": None}
    trace = {
        "frame": frame_data,
        "instances": {"o:0": {"status": "ok"}},
        "poses": [{"instance_id": "o:0", "status": "ok", "pose_reliable": False,
                   "pose_camera_object": pose.tolist()}],
        "rows": [{"instance_id": "o:0", "pose_reliable": False}],
        "annotation": annotation,
        "uses_table": True,
        "selected": None,
    }
    report = build_report({"run_id": "x"}, trace, None)
    row = report["instances"][0]
    # Unreliable pose on a table object: no disc annotation markers emitted
    assert not row.get("grasps")


def test_table_failure_is_reported_per_instance():
    from pose6d_perception.debug_bundle import build_report

    trace = {"instances": {"o:0": {"status": "ok"}, "o:1": {"status": "ok"}},
             "poses": [{"instance_id": "o:0", "status": "ok"}, {"instance_id": "o:1", "status": "ok"}],
             "rows": [{"instance_id": "o:0", "selection_status": "unavailable", "selection_reason": "GRASP_TABLE_FAILED",
                       "table_problem": "RuntimeError: a"},
                      {"instance_id": "o:1", "selection_status": "unavailable", "selection_reason": "GRASP_TABLE_FAILED",
                       "table_problem": "RuntimeError: b"}],
             "table_problem": "o:0: RuntimeError: a; o:1: RuntimeError: b",
             "table_problems": {"o:0": "RuntimeError: a", "o:1": "RuntimeError: b"}}
    report = build_report({"run_id": "x"}, trace, None)
    assert [row["table_problem"] for row in report["instances"]] == ["RuntimeError: a", "RuntimeError: b"]
    assert report["table_problems"] == {"o:0": "RuntimeError: a", "o:1": "RuntimeError: b"}
    assert report["table_problem"] == "o:0: RuntimeError: a; o:1: RuntimeError: b"
