"""Guard and helper call behind the :8770 Pika 坐标轴标定 button (no ROS needed)."""
import pytest

from realman_recording.pika_axis_calibration import calibrate_axes
from realman_recording.pika_recalibrate import BUSY_RECORDING_STATES

IDLE_PIKA = {"sides": {"l": {"state": "live", "command_active": False},
                       "r": {"state": "live", "command_active": False}}}
URL = "http://127.0.0.1:8783"


class _Calls:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def __call__(self, url, action, timeout):
        self.calls.append((url, action, timeout))
        return self.answer


@pytest.mark.parametrize("state", sorted(BUSY_RECORDING_STATES))
def test_busy_recorder_is_refused(state):
    calls = _Calls((200, {"ok": True}))
    status, body = calibrate_axes(URL, 20.0, state, IDLE_PIKA, call=calls)
    assert (status, body["error"]) == (409, "录制进行中，不能标定坐标轴")
    assert calls.calls == []


def test_active_pika_command_is_refused():
    calls = _Calls((200, {"ok": True}))
    pika = {"sides": {"l": {"command_active": True}, "r": {"command_active": True}}}
    status, body = calibrate_axes(URL, 20.0, 0, pika, call=calls)
    assert (status, body["error"]) == (409, "Pika 速度指令进行中（l、r），不能标定坐标轴")
    assert calls.calls == []


@pytest.mark.parametrize(("sides", "named"), [
    ({"l": {"state": "stale", "command_active": False}, "r": {"state": "live", "command_active": False}}, "l"),
    ({"l": {"state": "no_data", "command_active": False}, "r": {"state": "stale", "command_active": False}}, "l、r"),
    ({}, "无数据"),
])
def test_pika_not_all_live_is_refused(sides, named):
    calls = _Calls((200, {"ok": True}))
    status, body = calibrate_axes(URL, 20.0, 0, {"sides": sides}, call=calls)
    assert (status, body["error"]) == (409, f"Pika 未全部在线（{named}），不能标定坐标轴")
    assert calls.calls == []


def test_missing_snapshot_is_refused():
    calls = _Calls((200, {"ok": True}))
    status, body = calibrate_axes(URL, 20.0, 0, None, call=calls)
    assert (status, body["error"]) == (409, "Pika 未全部在线（无数据），不能标定坐标轴")
    assert calls.calls == []


def test_idle_calls_the_helper_action():
    calls = _Calls((200, {"ok": True, "action": "calibrate_axes"}))
    status, body = calibrate_axes(URL, 20.0, 0, IDLE_PIKA, call=calls)
    assert (status, body["ok"]) == (200, True)
    assert calls.calls == [(URL, "calibrate_axes", 20.0)]


def test_helper_failure_carries_the_output_tail():
    tail = ["std_srvs.srv.Trigger_Response(success=False, message='Pika 会话进行中（left），不能标定')"]
    calls = _Calls((500, {"ok": False, "error": "calibrate_axes failed with exit 1", "output_tail": tail}))
    status, body = calibrate_axes(URL, 20.0, 0, IDLE_PIKA, call=calls)
    assert (status, body["error"], body["output_tail"]) == (502, "calibrate_axes failed with exit 1", tail)


def test_helper_busy_stays_409():
    calls = _Calls((409, {"ok": False, "error": "start is already running"}))
    status, _body = calibrate_axes(URL, 20.0, 0, IDLE_PIKA, call=calls)
    assert status == 409


def test_helper_not_configured_is_502_with_its_text():
    calls = _Calls((404, {"ok": False, "error": "calibrate_axes not configured"}))
    status, body = calibrate_axes(URL, 20.0, 0, IDLE_PIKA, call=calls)
    assert (status, body["error"]) == (502, "calibrate_axes not configured")
