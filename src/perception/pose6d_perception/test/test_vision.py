import threading
import time
from types import SimpleNamespace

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
    client = VisionClient({**settings(SimpleNamespace(uri="ws://127.0.0.1:9"), None, None), "connect_timeout_sec": .5})
    with pytest.raises(VisionError):
        client.detect_and_segment("obs1", rgb)


def test_batch_register_checks_backend_and_model():
    pose = FakeService({"type": "hello", "ready": True, "algorithms": ["wapr"],
                        "models": {"plug": {"model_sha256": POSE_HASH}}},
                       lambda r: {"type": "batch_result", "results": [
                           {"instance_id": "obs1:0", "status": "ok", "within_group": 12.0, "score": 3.0,
                            "pose_camera_object": np.eye(4).tolist()}]})
    try:
        results = VisionClient(settings(SimpleNamespace(uri=""), None, pose)).batch_register(
            {"request_id": "r", "observation_id": "obs1"}, "plug", POSE_HASH)
        assert results[0]["within_group"] == 12.0
        with pytest.raises(VisionError, match="model identity"):
            VisionClient(settings(SimpleNamespace(uri=""), None, pose)).batch_register(
                {"request_id": "r", "observation_id": "obs1"}, "plug", "q" * 64)
    finally:
        pose.close()


def _slow(seconds, handler):
    def answer(request):
        time.sleep(seconds)
        return handler(request)
    return answer


def test_slow_service_is_cut_off_at_the_remaining_goal_budget(rgb):
    yolo = FakeService({"type": "hello", "version": 1, "ready": True, "service": "pose6d_yolo",
                        "model_sha256": YOLO_HASH}, _slow(3.0, yolo_ok))
    try:
        client = VisionClient({**settings(yolo, None, None), "yolo_timeout_sec": 10.0, "connect_timeout_sec": 10.0})
        started = time.monotonic()
        with pytest.raises(VisionError):
            client.detect_and_segment("obs1", rgb, deadline=started + 0.6)
        assert time.monotonic() - started < 1.5
    finally:
        yolo.close()


def test_expired_deadline_fails_before_connecting(rgb):
    yolo = FakeService({"type": "hello", "version": 1, "ready": True, "service": "pose6d_yolo",
                        "model_sha256": YOLO_HASH}, yolo_ok)
    try:
        with pytest.raises(VisionError, match="deadline"):
            VisionClient(settings(yolo, None, None)).detect_and_segment("obs1", rgb, deadline=time.monotonic() - 1)
        with pytest.raises(VisionError, match="deadline"):
            VisionClient(settings(SimpleNamespace(uri=""), None, yolo)).batch_register(
                {"request_id": "r", "observation_id": "obs1"}, "plug", POSE_HASH, deadline=time.monotonic() - 1)
        assert yolo.requests == []
    finally:
        yolo.close()


def test_slow_pose_backend_is_cut_off_at_the_remaining_goal_budget():
    pose = FakeService({"type": "hello", "ready": True, "algorithms": ["wapr"],
                        "models": {"plug": {"model_sha256": POSE_HASH}}},
                       _slow(3.0, lambda r: {"type": "batch_result", "results": []}))
    try:
        client = VisionClient({**settings(SimpleNamespace(uri=""), None, pose), "pose_timeout_sec": 10.0})
        started = time.monotonic()
        with pytest.raises(VisionError):
            client.batch_register({"request_id": "r", "observation_id": "obs1"}, "plug", POSE_HASH,
                                  deadline=started + 0.6)
        assert time.monotonic() - started < 1.5
    finally:
        pose.close()
