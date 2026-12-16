import numpy as np
import pytest

from pose6d_perception.geometry import angle_to_vertical_down_degrees, configured_transform, rigid, surface_contact_pose, tcp_target
from pose6d_perception.observation import ObservationStore
from pose6d_perception.scoring import assess_prepare_pose


def test_contact_transform_and_signed_distance():
    T = np.array([[0, -1, 0, .1], [1, 0, 0, .2], [0, 0, 1, .3], [0, 0, 0, 1.]])
    region = {"center_obj": [.01, 0, 0], "normal_obj": [1, 0, 0], "tangent_ref_obj": [0, 1, 0]}
    contact, normal = surface_contact_pose(T, region)
    np.testing.assert_allclose(contact[:3, 3], [.1, .21, .3])
    np.testing.assert_allclose(normal, [0, 1, 0])
    offset = np.eye(4)
    offset[2, 3] = -.02
    for distance in (.04, 0, -.005):
        target = tcp_target(contact, normal, distance, offset)
        np.testing.assert_allclose(target[:3, 3], [.1, .21 + distance + .02, .3])
        rigid(target)


def test_configured_transform_accepts_xyz_rpy_mapping():
    transform = configured_transform({"xyz_m": [.012, -.003, .02], "rpy_rad": [0, 0, np.pi / 2]})
    np.testing.assert_allclose(transform[:3, 3], [.012, -.003, .02])
    np.testing.assert_allclose(transform[:3, :3], [[0, -1, 0], [1, 0, 0], [0, 0, 1]], atol=1e-7)
    np.testing.assert_allclose(configured_transform(transform.tolist()), transform)
    with pytest.raises(ValueError, match="three finite"):
        configured_transform({"xyz_m": [0, 0, 0], "rpy_rad": [0, np.nan, 0]})


def test_prepare_score_measures_directed_angle_to_vertical_down():
    downward = np.diag([1., -1., -1., 1.])
    horizontal = np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1.]])
    upward = np.eye(4)
    assert angle_to_vertical_down_degrees(downward) == pytest.approx(0)
    assert angle_to_vertical_down_degrees(horizontal) == pytest.approx(90)
    assert angle_to_vertical_down_degrees(upward) == pytest.approx(180)


def test_prepare_assessment_keeps_angle_and_checks_workspace_envelope():
    config = {"workspace_m": [[-1, -1, -1], [1, 1, 1]], "T_grasp_tcp": np.eye(4).tolist(),
              "collision_margin_m": .001}
    envelope = {"body_radius_m": .01, "body_length_m": .02}
    pose = np.diag([1., -1., -1., 1.])
    assess = assess_prepare_pose(np.eye(4), pose, pose, config, envelope)
    assert assess["vertical_down_angle_deg"] == pytest.approx(0)
    assert assess["workspace_valid"] is True
    assert assess["workspace_reason"] is None

    outside = pose.copy(); outside[0, 3] = .995
    assess = assess_prepare_pose(np.eye(4), outside, outside, config, envelope)
    assert assess["vertical_down_angle_deg"] == pytest.approx(0)
    assert assess["workspace_valid"] is False
    assert "超出 workspace" in assess["workspace_reason"]

    assess = assess_prepare_pose(None, pose, pose, config, envelope)
    assert assess["vertical_down_angle_deg"] is None
    assert assess["workspace_valid"] is None
    assert "BASE-相机" in assess["workspace_reason"]


def test_reject_invalid_geometry():
    with pytest.raises(ValueError):
        rigid(np.diag([-1, 1, 1, 1]))
    with pytest.raises(ValueError):
        surface_contact_pose(np.eye(4), {"center_obj": [0, 0, 0], "normal_obj": [1, 0, 0], "tangent_ref_obj": [1, 0, 0]})


def test_observation_freezes_data_and_rejects_stale_result():
    store = ObservationStore()
    rgb = np.zeros((2, 2, 3), np.uint8)
    depth = np.ones((2, 2), np.float32)
    oid = store.freeze(rgb=rgb, depth_m=depth, K=np.eye(3), timestamp_ns=1, camera_frame="optical")
    rgb[0, 0, 0] = 255
    assert store.get(oid)["rgb"][0, 0, 0] == 0
    store.set_mask(oid, np.full((2, 2), 255, np.uint8))
    generation, request = store.request(oid, object_id="eu_plug", model_sha256="hash")
    result = {key: request[key] for key in ("request_id", "observation_id", "object_id", "model_sha256")}
    result.update(type="result", T_camera_object=np.eye(4).tolist())
    store.set_mask(oid, np.ones((2, 2), np.uint8))
    with pytest.raises(ValueError, match="changed"):
        store.accept_result(generation, request, result)
    generation, request = store.request(oid, object_id="eu_plug", model_sha256="hash")
    result = {key: request[key] for key in ("request_id", "observation_id", "object_id", "model_sha256")}
    result.update(type="result", T_camera_object=np.eye(4).tolist())
    store.request(oid, object_id="eu_plug", model_sha256="hash")
    with pytest.raises(ValueError, match="changed"):
        store.accept_result(generation, request, result)
    new_id = store.freeze(rgb=rgb, depth_m=depth, K=np.eye(3), timestamp_ns=2, camera_frame="optical")
    assert new_id != oid
    with pytest.raises(ValueError, match="replaced"):
        store.get(oid)


def test_wapr_batch_request_accepts_one_valid_segmented_instance():
    store = ObservationStore()
    oid = store.freeze(rgb=np.zeros((8, 8, 3), dtype=np.uint8),
                       depth_m=np.ones((8, 8), dtype=np.float32), K=np.eye(3),
                       timestamp_ns=1, camera_frame="camera")
    mask = np.zeros((8, 8), dtype=np.uint8)
    mask[1:4, 2:5] = 1
    store.set_instances(oid, {f"{oid}:0": {"status": "ok", "mask": mask}}, {})

    _generation, request = store.batch_request(oid, object_id="eu_plug", model_sha256="mesh")

    assert len(request["instances"]) == 1
    assert request["instances"][0]["instance_id"] == f"{oid}:0"


def test_wapr_batch_omits_segment_masks_with_insufficient_valid_depth():
    store = ObservationStore()
    depth = np.ones((8, 8), dtype=np.float32)
    oid = store.freeze(rgb=np.zeros((8, 8, 3), dtype=np.uint8), depth_m=depth, K=np.eye(3),
                       timestamp_ns=1, camera_frame="camera")
    good = np.zeros((8, 8), dtype=np.uint8); good[1:3, 1:3] = 1
    weak = np.zeros((8, 8), dtype=np.uint8); weak[5, 5] = 1
    store.set_instances(oid, {
        f"{oid}:good": {"status": "ok", "mask": good},
        f"{oid}:weak": {"status": "ok", "mask": weak},
    }, {})

    _generation, request = store.batch_request(oid, object_id="eu_plug", model_sha256="mesh")

    assert [item["instance_id"] for item in request["instances"]] == [f"{oid}:good"]


def test_observation_store_clear_invalidates_cached_instances():
    store = ObservationStore()
    oid = store.freeze(rgb=np.zeros((4, 4, 3), np.uint8), depth_m=np.ones((4, 4), np.float32),
                       K=np.eye(3), timestamp_ns=1, camera_frame="optical")
    store.clear()
    with pytest.raises(ValueError, match="unavailable"):
        store.get(oid)


def test_instance_cache_rejects_non_binary_wrong_size_and_unbounded_masks():
    store = ObservationStore()
    oid = store.freeze(rgb=np.zeros((4, 4, 3), np.uint8), depth_m=np.ones((4, 4), np.float32),
                       K=np.eye(3), timestamp_ns=1, camera_frame="optical")
    with pytest.raises(ValueError, match="matching binary"):
        store.set_instances(oid, {"i": {"status": "ok", "mask": np.ones((2, 2), np.uint8)}}, {})
    with pytest.raises(ValueError, match="matching binary"):
        store.set_instances(oid, {"i": {"status": "ok", "mask": np.full((4, 4), 255, np.uint8)}}, {})
    with pytest.raises(ValueError, match="cache limit"):
        store.set_instances(oid, {"i": {"status": "ok", "mask": np.ones((4, 4), np.uint8)}}, {}, max_bytes=4)


def test_rigid_accepts_and_refuses_exactly_like_the_isclose_form():
    from pose6d_perception.geometry import rigid

    def reference(matrix):
        rotation = matrix[:3, :3]
        return bool(np.allclose(matrix[3], [0, 0, 0, 1], atol=1e-6)
                    and np.allclose(rotation.T @ rotation, np.eye(3), atol=1e-5)
                    and np.isclose(np.linalg.det(rotation), 1, atol=1e-5))

    rng = np.random.default_rng(3)
    for index in range(2000):
        T = np.eye(4)
        q, r = np.linalg.qr(rng.normal(size=(3, 3)))
        T[:3, :3] = q * np.sign(np.diag(r)) * np.sign(np.linalg.det(q * np.sign(np.diag(r))))   # a rotation
        T[:3, 3] = rng.normal(size=3)
        kind = index % 4
        if kind == 1:
            T[:3, :3] += rng.normal(scale=10 ** rng.uniform(-7, -4), size=(3, 3))   # around the 1e-5 limit
        elif kind == 2:
            T[3, :] += rng.normal(scale=10 ** rng.uniform(-7, -5), size=4)        # around the 1e-6 limit
        elif kind == 3:
            T[:3, :3] *= -1                                                       # a reflection
        try:
            rigid(T)
            accepted = True
        except ValueError:
            accepted = False
        assert accepted == reference(T), index
