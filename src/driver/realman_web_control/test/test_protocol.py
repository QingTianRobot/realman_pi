import json

import pytest

from realman_web_control.protocol import ProtocolError, parse_message


def test_keyboard_state_uses_l_r_physical_codes_and_safe_sequence():
    message = {"type": "keyboard_state", "arm": "l", "keys": ["KeyW", "KeyD"], "sequence": 42}
    assert parse_message(json.dumps(message)) == message


def test_keyboard_state_accepts_full_arm_and_gripper_set_but_not_arbitrary_codes():
    keys = ["KeyW", "KeyS", "KeyA", "KeyD", "KeyR", "KeyF", "KeyQ", "KeyE",
            "KeyZ", "KeyC", "KeyX", "KeyV", "Digit1", "Digit2"]
    message = {"type": "keyboard_state", "arm": "l", "keys": keys, "sequence": 4}
    assert parse_message(json.dumps(message)) == message
    for invalid in (["1"], ["Numpad1"], ["Digit1", "Digit1"], ["ControlLeft"]):
        with pytest.raises(ProtocolError):
            parse_message(json.dumps({**message, "keys": invalid}))


@pytest.mark.parametrize("message", [
    {"type": "keyboard_state", "arm": "m", "keys": [], "sequence": 1},
    {"type": "keyboard_state", "arm": "l", "keys": ["w"], "sequence": 1},
    {"type": "keyboard_state", "arm": "l", "keys": ["KeyW", "KeyW"], "sequence": 1},
    {"type": "keyboard_state", "arm": "r", "keys": [], "sequence": -1},
])
def test_keyboard_state_rejects_unsafe_values(message):
    with pytest.raises(ProtocolError):
        parse_message(json.dumps(message))


def test_select_input_mode_is_global_and_validates_syntax_only():
    assert parse_message(
        '{"type":"select_input_mode","request_id":"mode-1","mode_id":"policy"}'
    ) == {"type": "select_input_mode", "request_id": "mode-1", "mode_id": "policy"}
    for mode in ("web", "futuremode2"):
        assert parse_message(json.dumps({
            "type": "select_input_mode", "request_id": "mode-2", "mode_id": mode,
        }))["mode_id"] == mode


def test_stop_behavior_tree_is_global_and_needs_only_a_request_id():
    assert parse_message('{"type":"stop_behavior_tree","request_id":"bt-1"}') == {
        "type": "stop_behavior_tree", "request_id": "bt-1",
    }
    # No arm: the executor owns every arm of the tree it runs.
    assert "arm" not in parse_message('{"type":"stop_behavior_tree","request_id":"bt-1","arm":"l"}')
    with pytest.raises(ProtocolError):
        parse_message('{"type":"stop_behavior_tree"}')


@pytest.mark.parametrize("mode", ["", "Policy", "pika!", "a-b", "a_b", "2policy", "策略", "a" * 97])
def test_select_input_mode_rejects_invalid_identifiers(mode):
    with pytest.raises(ProtocolError, match="mode_id"):
        parse_message(json.dumps({
            "type": "select_input_mode", "request_id": "mode-1", "mode_id": mode,
        }))


@pytest.mark.parametrize("browser_id", [None, "", "x" * 97])
def test_select_input_mode_requires_bounded_browser_request_id(browser_id):
    message = {"type": "select_input_mode", "mode_id": "policy"}
    if browser_id is not None:
        message["request_id"] = browser_id
    with pytest.raises(ProtocolError, match="request_id"):
        parse_message(json.dumps(message))


def valid_motion():
    return {
        "type": "execute_motion",
        "request_id": "move-1",
        "arm": "l",
        "goal": {
            "command": 0,
            "reference_type": 0,
            "reference_name": "base",
            "joint_degrees": [0, 1, 2, 3, 4, 5],
            "pose_position_m": [0, 0, 0],
            "pose_quaternion_wxyz": [1, 0, 0, 0],
            "velocity_percent": 20,
            "blend_radius_percent": 0,
            "timeout_sec": 5,
        },
    }


def test_motion_message_is_normalized_and_finite():
    parsed = parse_message(json.dumps(valid_motion()))
    assert parsed["arm"] == "l"
    assert parsed["goal"]["joint_degrees"] == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]


def test_nan_and_wrong_arm_are_rejected():
    message = valid_motion()
    message["goal"]["joint_degrees"][0] = float("nan")
    with pytest.raises(ProtocolError, match="finite"):
        parse_message(json.dumps(message, allow_nan=True))
    message = valid_motion()
    message["arm"] = "center"
    with pytest.raises(ProtocolError, match="arm"):
        parse_message(json.dumps(message))


def test_unknown_messages_and_oversized_payloads_are_rejected():
    with pytest.raises(ProtocolError, match="unsupported"):
        parse_message('{"type":"launch_missiles","arm":"l"}')
    with pytest.raises(ProtocolError, match="exceeds"):
        parse_message("x" * 32, max_bytes=16)


def test_calibration_capture_accepts_an_arm_subset_and_defaults_to_config():
    capture = parse_message(
        '{"type":"capture_calibration_sample","request_id":"cap-3","arm_ids":["l","r"]}'
    )
    assert capture["arm_ids"] == ["l", "r"]
    default = parse_message('{"type":"capture_calibration_sample","request_id":"cap-4"}')
    assert default["arm_ids"] == []
    for bad in ('["l","l"]', '["x"]', '"l"'):
        with pytest.raises(ProtocolError, match="arm_ids"):
            parse_message(
                '{"type":"capture_calibration_sample","request_id":"cap-5","arm_ids":' + bad + "}"
            )


def test_calibration_messages_accept_all_three_arms():
    capture = parse_message(
        '{"type":"capture_calibration_sample","request_id":"cap-1",'
        '"session_id":"","start_new_session":true,"arm_ids":["l","m","r"]}'
    )
    assert capture["arm_ids"] == ["l", "m", "r"]
    solved = parse_message(
        '{"type":"solve_calibration","request_id":"solve-1","session_id":"session-1"}'
    )
    assert solved == {
        "type": "solve_calibration",
        "request_id": "solve-1",
        "session_id": "session-1",
    }


def test_kinematics_messages_are_normalized():
    current = parse_message(
        '{"type":"get_current_pose","request_id":"pose-1","arm":"m"}'
    )
    assert current == {
        "type": "get_current_pose",
        "request_id": "pose-1",
        "arm": "m",
    }
    solved = parse_message(
        json.dumps(
            {
                "type": "solve_ik",
                "request_id": "ik-1",
                "arm": "m",
                "goal": {
                    "reference_type": 1,
                    "reference_name": "cell",
                    "seed_joint_degrees": [0, 1, 2, 3, 4, 5],
                    "pose_position_m": [0.1, 0.2, 0.3],
                    "pose_quaternion_wxyz": [1, 0, 0, 0],
                },
            }
        )
    )
    assert solved["goal"]["seed_joint_degrees"] == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]


def test_joint_record_messages_are_normalized():
    listed = parse_message(
        '{"type":"list_joint_records","request_id":"list-1","arm":"l"}'
    )
    saved = parse_message(
        '{"type":"save_joint_record","request_id":"save-1","arm":"m","label":"ready pose"}'
    )
    applied = parse_message(
        '{"type":"apply_joint_record","request_id":"apply-1","arm":"r","record_id":"ready-pose","command":2}'
    )
    deleted = parse_message(
        '{"type":"delete_joint_record","request_id":"delete-1","arm":"l","record_id":"ready-pose"}'
    )

    assert listed == {
        "type": "list_joint_records",
        "request_id": "list-1",
        "arm": "l",
    }
    assert saved == {
        "type": "save_joint_record",
        "request_id": "save-1",
        "arm": "m",
        "label": "ready pose",
    }
    assert applied == {
        "type": "apply_joint_record",
        "request_id": "apply-1",
        "arm": "r",
        "record_id": "ready-pose",
        "command": 2,
    }
    assert deleted == {
        "type": "delete_joint_record",
        "request_id": "delete-1",
        "arm": "l",
        "record_id": "ready-pose",
    }


def test_joint_record_messages_reject_missing_fields():
    with pytest.raises(ProtocolError, match="label"):
        parse_message('{"type":"save_joint_record","request_id":"save-1","arm":"l"}')
    with pytest.raises(ProtocolError, match="command"):
        parse_message(
            '{"type":"apply_joint_record","request_id":"apply-1","arm":"l","record_id":"ready","command":4}'
        )


def test_kinematics_messages_require_complete_vectors():
    with pytest.raises(ProtocolError, match="seed_joint_degrees"):
        parse_message(
            json.dumps(
                {
                    "type": "solve_ik",
                    "request_id": "ik-1",
                    "arm": "l",
                    "goal": {
                        "reference_type": 0,
                        "reference_name": "base",
                        "seed_joint_degrees": [0, 1],
                        "pose_position_m": [0, 0, 0],
                        "pose_quaternion_wxyz": [1, 0, 0, 0],
                    },
                }
            )
        )


def test_connected_trajectory_and_recovery_messages_are_normalized():
    motion = valid_motion()["goal"]
    parsed = parse_message(
        json.dumps(
            {
                "type": "execute_trajectory",
                "request_id": "trajectory-1",
                "arm": "r",
                "goal": {
                    "reference_type": 0,
                    "reference_name": "base",
                    "waypoints": [motion, motion],
                    "timeout_sec": 12,
                },
            }
        )
    )
    recovery = parse_message(
        '{"type":"recover_motion","request_id":"recover-1","arm":"r"}'
    )

    assert parsed["goal"]["timeout_sec"] == 12.0
    assert len(parsed["goal"]["waypoints"]) == 2
    assert parsed["goal"]["waypoints"][0]["joint_degrees"][1] == 1.0
    assert recovery == {
        "type": "recover_motion",
        "request_id": "recover-1",
        "arm": "r",
    }


def test_connected_trajectory_rejects_short_or_invalid_waypoint_lists():
    message = {
        "type": "execute_trajectory",
        "request_id": "trajectory-1",
        "arm": "l",
        "goal": {
            "reference_type": 0,
            "reference_name": "base",
            "waypoints": [valid_motion()["goal"]],
            "timeout_sec": 5,
        },
    }
    with pytest.raises(ProtocolError, match="2 through 256"):
        parse_message(json.dumps(message))

    message["goal"]["waypoints"] = [
        valid_motion()["goal"],
        {**valid_motion()["goal"], "velocity_percent": 0},
    ]
    with pytest.raises(ProtocolError, match="velocity_percent"):
        parse_message(json.dumps(message))


def test_quality_mark_is_global_and_validates_kind_and_reason():
    message = {"type": "quality_mark", "request_id": "q-1", "kind": "deviate_start", "reason": "grasp_miss"}
    assert parse_message(json.dumps(message)) == message
    assert parse_message(json.dumps({"type": "quality_mark", "request_id": "q-2", "kind": "recover"})) == {
        "type": "quality_mark", "request_id": "q-2", "kind": "recover", "reason": "",
    }


@pytest.mark.parametrize("message", [
    {"type": "quality_mark", "request_id": "q", "kind": "jump"},
    {"type": "quality_mark", "request_id": "q", "kind": "reason"},
    {"type": "quality_mark", "request_id": "q", "kind": "reason", "reason": "Not An Id"},
    {"type": "quality_mark", "request_id": "q", "kind": "recover", "reason": "stall"},
    {"type": "quality_mark", "kind": "deviate_start"},
])
def test_quality_mark_rejects_malformed_commands(message):
    with pytest.raises(ProtocolError):
        parse_message(json.dumps(message))


def test_pika_switch_needs_request_id_and_boolean_enabled():
    assert parse_message('{"type":"pika_switch","request_id":"p-1","enabled":true}') == {
        "type": "pika_switch", "request_id": "p-1", "enabled": True,
    }
    assert parse_message('{"type":"pika_switch","request_id":"p-2","enabled":false}')["enabled"] is False
    for bad in ({"request_id": "p-3"}, {"request_id": "p-3", "enabled": 1}, {"enabled": True},
                {"request_id": "p-3", "enabled": "true"}):
        with pytest.raises(ProtocolError):
            parse_message(json.dumps({"type": "pika_switch", **bad}))


def test_detect_pose6d_is_validated():
    from realman_web_control.protocol import ProtocolError, parse_message
    parsed = parse_message(json.dumps({"type": "detect_pose6d", "request_id": "p1", "arm_id": "r"}))
    assert parsed == {"type": "detect_pose6d", "request_id": "p1", "arm_id": "r", "object_id": "", "timeout_sec": 20.0}
    for bad in ({"arm_id": "x"}, {"arm_id": "r", "timeout_sec": 0}, {"arm_id": "r", "timeout_sec": 500},
                {"arm_id": "r", "object_id": 3}):
        with pytest.raises(ProtocolError) as error:
            parse_message(json.dumps({"type": "detect_pose6d", "request_id": "p2", **bad}))
        assert error.value.request_id == "p2"
