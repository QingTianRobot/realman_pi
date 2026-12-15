from types import SimpleNamespace

from realman_web_control.tool_calibration_ros import ToolCalibrationRos


class Future:
    def __init__(self, result):
        self._result = result

    def add_done_callback(self, callback):
        callback(self)

    def result(self):
        return self._result

    def done(self):
        return True


class Client:
    def __init__(self, response, ready=True):
        self.response = response
        self.ready = ready
        self.requests = []

    def service_is_ready(self):
        return self.ready

    def call_async(self, request):
        self.requests.append(request)
        return Future(self.response)


def _ros(flange, reload):
    return ToolCalibrationRos({"l": flange}, SimpleNamespace, {"l": reload}, SimpleNamespace, 0.1, 0.1)


def test_read_flange_converts_response():
    response = SimpleNamespace(success=True, api2_status=0, current_joint_degrees=[1, 2, 3, 4, 5, 6],
                               flange_position_m=[0.1, 0.2, 0.3], flange_quaternion_wxyz=[1, 0, 0, 0],
                               active_tool="tcpgrip", active_tool_xyz_m=[0, 0, 0.25], message="ok")
    result = _ros(Client(response), Client(None)).read_flange("l")
    assert result == {"success": True, "api2_status": 0, "joints_deg": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
                      "position_m": [0.1, 0.2, 0.3], "quaternion_wxyz": [1.0, 0.0, 0.0, 0.0],
                      "active_tool": "tcpgrip", "active_tool_xyz_m": [0.0, 0.0, 0.25], "message": "ok"}


def test_reload_sends_tool_name():
    reload = Client(SimpleNamespace(success=True, api2_status=0, active_name="tcpgrip",
                                    applied_xyz_m=[0, 0, 0.231], message="matched"))
    result = _ros(Client(None), reload).reload_tool("l", "tcpgrip")
    assert reload.requests[0].name == "tcpgrip"
    assert result["success"] and result["applied_xyz_m"] == [0.0, 0.0, 0.231]


def test_unready_or_unknown_service_fails_closed():
    assert not _ros(Client(None, ready=False), Client(None)).read_flange("l")["success"]
    assert "not available" in _ros(Client(None), Client(None)).read_flange("m")["message"]


def test_select_sends_tool_name_with_the_reload_timeout():
    select = Client(SimpleNamespace(success=True, api2_status=0, active_name="pen", message="matched"))
    ros = ToolCalibrationRos({"l": Client(None)}, SimpleNamespace, {"l": Client(None)}, SimpleNamespace, 0.1, 0.1,
                             select_clients={"l": select}, select_request=SimpleNamespace)
    result = ros.select_tool("l", "pen")
    assert select.requests[0].name == "pen"
    assert result == {"success": True, "api2_status": 0, "active_name": "pen", "message": "matched"}


def test_select_without_clients_fails_closed():
    result = _ros(Client(None), Client(None)).select_tool("l", "pen")
    assert result["success"] is False and "select_tool" in result["message"]
