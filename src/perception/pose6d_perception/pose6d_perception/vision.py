"""Blocking WebSocket clients for the YOLO, SAM2 and WAPR services (one request per connection)."""

import hashlib
import os
import time

import numpy as np

from .wire import MAX_MESSAGE_BYTES, packb, unpackb


class VisionError(RuntimeError):
    """A vision service was unreachable, not ready, or answered something we cannot trust."""


def _request_id() -> str:
    return hashlib.sha256(os.urandom(32)).hexdigest()


class VisionClient:
    def __init__(self, vision: dict):
        self.settings = vision

    @staticmethod
    def _budget(uri, configured_sec, deadline):
        """The configured wait, shortened to what is left of the goal (deadline is time.monotonic())."""
        if deadline is None:
            return configured_sec
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VisionError(f"{uri}: detection deadline reached")
        return min(configured_sec, remaining)

    def _exchange(self, uri, check_hello, request, timeout_sec, deadline=None):
        from websockets.sync.client import connect

        connect_timeout = self.settings["connect_timeout_sec"]
        open_timeout = self._budget(uri, connect_timeout, deadline)
        try:
            with connect(uri, open_timeout=open_timeout, max_size=MAX_MESSAGE_BYTES, compression=None) as ws:
                check_hello(unpackb(ws.recv(timeout=self._budget(uri, connect_timeout, deadline))))
                ws.send(packb(request))
                response = unpackb(ws.recv(timeout=self._budget(uri, timeout_sec, deadline)))
        except VisionError:
            raise
        except Exception as error:  # connection refused, timeout, closed socket, bad msgpack
            raise VisionError(f"{uri}: {type(error).__name__}: {error}") from error
        if not isinstance(response, dict):
            raise VisionError(f"{uri} returned a non-mapping response")
        return response

    def _call(self, uri, service, expected_hash, request, timeout_sec, deadline=None):
        def check(hello):
            if (not isinstance(hello, dict) or hello.get("type") != "hello" or hello.get("version") != 1
                    or not hello.get("ready") or hello.get("service") != service
                    or hello.get("model_sha256") != expected_hash):
                raise VisionError(f"{service} backend identity or readiness mismatch")

        response = self._exchange(uri, check, request, timeout_sec, deadline)
        if (response.get("request_id") != request["request_id"]
                or response.get("observation_id") != request["observation_id"]):
            raise VisionError(f"{service} response identity mismatch")
        if response.get("type") != "result":
            raise VisionError(response.get("message", f"{service} inference failed"))
        if response.get("model_sha256") != expected_hash:
            raise VisionError(f"{service} response model identity mismatch")
        return response

    def detect_and_segment(self, observation_id: str, rgb: np.ndarray, deadline: float | None = None) -> dict:
        """YOLO then SAM2. deadline (time.monotonic()) caps every connect and receive wait."""
        s = self.settings
        height, width = rgb.shape[:2]
        if width * height > s["max_image_pixels"]:
            raise VisionError(f"image has {width * height} pixels; configured maximum is {s['max_image_pixels']}")
        detections = self._call(s["yolo_ws_uri"], "pose6d_yolo", s["yolo_model_sha256"], {
            "type": "detect", "version": 1, "request_id": _request_id(), "observation_id": observation_id,
            "rgb": rgb, "confidence_threshold": float(s["confidence_threshold"]),
            "max_detections": s["max_detections"]}, s["yolo_timeout_sec"], deadline)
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
            "rgb": rgb, "detections": rows}, s["sam2_timeout_sec"], deadline)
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

    def batch_register(self, request: dict, object_id: str, model_sha256: str, deadline: float | None = None) -> list:
        """WAPR batch registration. deadline (time.monotonic()) caps every connect and receive wait."""
        def check(hello):
            algorithms = hello.get("algorithms") if isinstance(hello, dict) else None
            if (not isinstance(hello, dict) or hello.get("type") != "hello" or not hello.get("ready")
                    or not isinstance(algorithms, list) or "wapr" not in algorithms):
                raise VisionError("pose backend does not support WAPR batch inference")
            registered = hello.get("models")
            registered_hash = registered.get(object_id, {}).get("model_sha256") if isinstance(registered, dict) else None
            if registered_hash != model_sha256:
                raise VisionError("pose backend model identity mismatch")

        result = self._exchange(self.settings["pose_ws_uri"], check, request, self.settings["pose_timeout_sec"],
                                deadline)
        if result.get("type") != "batch_result" or not isinstance(result.get("results"), list):
            raise VisionError(result.get("message", "pose backend batch inference failed"))
        return result["results"]
