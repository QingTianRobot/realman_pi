import pytest

from realman_camera_calibration.profile_switch import ColorProfileSwitcher, profile_size


class FakeCamera:
    def __init__(self, profile="640x480x30"):
        self.profile = profile
        self.calls = []

    def get(self, name):
        self.calls.append(("get", name))
        return self.profile

    def set(self, name, value):
        self.calls.append(("set", name, value))
        if name == "rgb_camera.color_profile":
            self.profile = value


def make(camera, clock):
    return ColorProfileSwitcher(
        get_parameter=camera.get,
        set_parameter=camera.set,
        calibration_profile="1920x1080x30",
        production_profile="640x480x30",
        idle_restore_sec=600.0,
        clock=clock,
    )


def test_profile_size():
    assert profile_size("1920x1080x30") == (1920, 1080)


def test_switch_sets_profile_then_toggles_the_colour_stream():
    camera, now = FakeCamera(), [0.0]
    switcher = make(camera, lambda: now[0])
    assert switcher.ensure_calibration() is True
    assert camera.calls == [
        ("get", "rgb_camera.color_profile"),
        ("set", "rgb_camera.color_profile", "1920x1080x30"),
        ("set", "enable_color", False),
        ("set", "enable_color", True),
    ]
    camera.calls.clear()
    assert switcher.ensure_calibration() is False
    assert camera.calls == []


def test_restore_is_a_no_op_when_already_on_production():
    camera, now = FakeCamera(), [0.0]
    switcher = make(camera, lambda: now[0])
    assert switcher.restore_production() is False
    assert [call[0] for call in camera.calls] == ["get"]
    assert switcher.active_profile == "640x480x30"


def test_start_up_restores_a_camera_left_on_calibration():
    camera, now = FakeCamera("1920x1080x30"), [0.0]
    switcher = make(camera, lambda: now[0])
    assert switcher.restore_production() is True
    assert camera.profile == "640x480x30"


def test_idle_restore_only_after_the_timeout():
    camera, now = FakeCamera(), [100.0]
    switcher = make(camera, lambda: now[0])
    switcher.ensure_calibration()
    now[0] = 650.0
    assert switcher.idle_restore_due() is False
    now[0] = 701.0
    assert switcher.idle_restore_due() is True
    switcher.restore_production()
    assert switcher.idle_restore_due() is False


def test_failed_switch_propagates_and_keeps_state_unknown_for_retry():
    class Broken(FakeCamera):
        def set(self, name, value):
            raise RuntimeError("service unavailable")

    switcher = make(Broken(), lambda: 0.0)
    with pytest.raises(RuntimeError):
        switcher.ensure_calibration()
    assert switcher.active_profile == "640x480x30"
