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
