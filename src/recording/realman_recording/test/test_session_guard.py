"""Unit coverage for the recorder's runaway-session guards and lifecycle request log line."""
from __future__ import annotations

from types import SimpleNamespace

from realman_recording.session_guard import describe_request, effective_duration_sec, low_disk_stop_reason


def _request(**fields):
    base = dict(command=0, session_id="", profile="", task="", duration_sec=0,
                record_cameras=True, start_at_walltime_ns=0)
    base.update(fields)
    return SimpleNamespace(**base)


def test_unlimited_request_is_capped_at_the_session_limit():
    assert effective_duration_sec(0, 1800) == (1800, True)


def test_request_longer_than_the_limit_is_capped():
    assert effective_duration_sec(7200, 1800) == (1800, True)


def test_request_within_the_limit_is_kept():
    assert effective_duration_sec(120, 1800) == (120, False)


def test_zero_limit_keeps_the_old_unbounded_behaviour():
    assert effective_duration_sec(0, 0) == (0, False)
    assert effective_duration_sec(90, 0) == (90, False)


def test_negative_values_are_treated_as_zero():
    assert effective_duration_sec(-5, -1) == (0, False)


def test_low_disk_reason_only_below_the_floor():
    gb = 1_000_000_000
    assert low_disk_stop_reason(free_bytes=11 * gb, stop_free_space_bytes=10 * gb) is None
    assert low_disk_stop_reason(free_bytes=10 * gb, stop_free_space_bytes=10 * gb) is None
    reason = low_disk_stop_reason(free_bytes=9 * gb, stop_free_space_bytes=10 * gb)
    assert reason == "free disk space 9.0 GB is below the 10.0 GB stop floor"


def test_zero_floor_disables_the_disk_stop():
    assert low_disk_stop_reason(free_bytes=0, stop_free_space_bytes=0) is None


def test_start_request_line_names_parameters_and_clients():
    line = describe_request(
        _request(command=0, profile="teleop", task="pick", duration_sec=0, record_cameras=True),
        ["/pika_episode_trigger", "/_ros2cli_4242"],
    )
    assert line == (
        "recording service START profile='teleop' task='pick' duration_sec=0 (unlimited) "
        "record_cameras=true clients=[/_ros2cli_4242, /pika_episode_trigger]"
    )


def test_scheduled_start_shows_the_wall_time():
    line = describe_request(_request(command=0, duration_sec=30, start_at_walltime_ns=5), [])
    assert "duration_sec=30 " in line
    assert "start_at_walltime_ns=5" in line
    assert line.endswith("clients=[none visible]")


def test_stop_line_carries_only_the_session_id():
    line = describe_request(_request(command=1, session_id="20261210T015516Z-dcd5af7392"), ["/x"])
    assert line == "recording service STOP session_id=20261210T015516Z-dcd5af7392 clients=[/x]"


def test_unknown_command_is_named_by_number():
    assert describe_request(_request(command=9), []).startswith("recording service command 9 ")
