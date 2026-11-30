"""Guarded :8770 Pika 坐标轴标定: asks the mapper (via the host helper) to re-capture its axes.

ROS-neutral like pika_recalibrate: the bridge passes in the recorder state and the
Pika snapshot. The new axes arrive on /pika_base/calibration, not in this answer.
"""

from __future__ import annotations

from typing import Any, Mapping

from .pika_recalibrate import HelperCall, call_helper, helper_answer, refusal


def calibrate_axes(helper_url: str, timeout_sec: float, recording_state: Any,
                   pika_snapshot: Mapping[str, Any] | None,
                   call: HelperCall = call_helper) -> tuple[int, dict[str, Any]]:
    """Return (HTTP status, JSON body) for POST /api/pika/calibrate-axes."""
    refused = refusal(recording_state, pika_snapshot, "标定坐标轴")
    if refused is not None:
        return refused
    sides = (pika_snapshot or {}).get("sides") or {}
    offline = sorted(side for side, data in sides.items()
                     if not isinstance(data, Mapping) or data.get("state") != "live")
    if offline or not sides:
        named = "、".join(offline) if sides else "无数据"
        return 409, {"ok": False, "error": f"Pika 未全部在线（{named}），不能标定坐标轴"}
    status, payload = call(helper_url, "calibrate_axes", timeout_sec)
    return helper_answer(status, payload)
