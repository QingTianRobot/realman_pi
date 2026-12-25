#include "realman_bt/detect_pose6d_target_node.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <sstream>
#include <optional>
#include <stdexcept>
#include <vector>

#include "realman_bt/policy_task_blackboard.hpp"

namespace realman_bt {

namespace {
template <std::size_t N>
std::string join(const std::array<double, N>& values) {
  std::ostringstream out;
  out.precision(10);
  for (std::size_t i = 0; i < N; ++i) out << (i ? "," : "") << values[i];
  return out.str();
}
bool isBoolLiteral(const std::string& value) {
  return value == "true" || value == "false" || value == "1" || value == "0";
}
std::string actionResultCode(rclcpp_action::ResultCode code) {
  switch (code) {
    case rclcpp_action::ResultCode::SUCCEEDED: return "SUCCEEDED";
    case rclcpp_action::ResultCode::ABORTED:   return "ABORTED";
    case rclcpp_action::ResultCode::CANCELED:  return "CANCELED";
    case rclcpp_action::ResultCode::UNKNOWN:   return "UNKNOWN";
  }
  return "UNKNOWN";
}
}  // namespace

std::vector<double> parseAvoidPositions(const std::string& text) {
  std::vector<double> values;
  if (text.find_first_not_of(" \t") == std::string::npos) return values;
  // getline drops a trailing empty field, so "1,2,3;" and "1,2," would otherwise pass.
  const auto last = text.find_last_not_of(" \t");
  if (text[last] == ';' || text[last] == ',') {
    throw std::invalid_argument("avoid_positions: '" + text + "' ends with a separator");
  }
  std::stringstream triples(text);
  std::string triple;
  while (std::getline(triples, triple, ';')) {
    std::stringstream numbers(triple);
    std::string number;
    int count = 0;
    while (std::getline(numbers, number, ',')) {
      std::size_t used = 0;
      double value = 0.0;
      try {
        value = std::stod(number, &used);
      } catch (const std::exception&) {
        throw std::invalid_argument("avoid_positions: '" + triple + "' is not x,y,z");
      }
      if (number.find_first_not_of(" \t", used) != std::string::npos || !std::isfinite(value)) {
        throw std::invalid_argument("avoid_positions: '" + triple + "' is not x,y,z");
      }
      values.push_back(value);
      ++count;
    }
    if (count != 3) throw std::invalid_argument("avoid_positions: '" + triple + "' is not x,y,z");
  }
  return values;
}

std::vector<double> parseJointDegreesList(const std::string& text) {
  std::vector<double> values;
  if (text.find_first_not_of(" \t") == std::string::npos) return values;
  const std::invalid_argument bad("plan_start_joint_degrees must be empty or six joint degrees a,b,c,d,e,f");
  if (text.back() == ',') throw bad;
  std::istringstream stream(text);
  std::string item;
  while (std::getline(stream, item, ',')) {
    std::size_t used = 0;
    double value = 0.0;
    try {
      value = std::stod(item, &used);
    } catch (const std::exception&) {
      throw bad;
    }
    if (item.find_first_not_of(" \t", used) != std::string::npos || !std::isfinite(value)) throw bad;
    values.push_back(value);
  }
  if (values.size() != 6) throw bad;
  return values;
}

std::string formatPose(const std::array<double, 3>& position, const std::array<double, 4>& quaternion_wxyz) {
  return join(position) + "," + join(quaternion_wxyz);
}

std::string formatJoints(const std::array<double, 6>& joints) { return join(joints); }

std::string formatJointList(const std::vector<double>& joints) {
  std::string text;
  for (std::size_t i = 0; i < joints.size(); ++i) {
    std::array<double, 1> one{joints[i]};
    text += (i ? "," : "") + join(one);
  }
  return text;
}

bt_core::PortsList DetectPose6dTargetNode::providedPorts() {
  return bt_core::makePorts(
      bt_core::InputPort<std::string>("arm_id", "r", "Arm whose wrist camera and gripper tool (tcpgrip) are used: l, m or r"),
      bt_core::InputPort<std::string>("object_id", "", "Model id; empty uses default_object_id"),
      bt_core::InputPort<bool>("dry_run", "true", "Validate ports only; send no goal"),
      bt_core::InputPort<double>("timeout_sec", "60", "Whole detection budget in seconds"),
      bt_core::InputPort<int>("transient_retries", "1",
                              "Resends after a transient failure (ik_unavailable, no goal response, no result before "
                              "the deadline); each resend gets a fresh timeout_sec. 0 = fail at once"),
      bt_core::InputPort<double>("goal_response_timeout_sec", "5",
                                 "A sent goal not accepted or rejected within this long counts as lost (transient)"),
      bt_core::InputPort<bool>("require_motion_check", "true",
                               "Fail (motion_unchecked) unless pose6d checked transit, approach and arm clearance"),
      bt_core::InputPort<bool>("require_drop_pose", "false",
                               "Fail (no_drop_pose) on an ok result with empty drop_joint_degrees; does not move the arm"),
      bt_core::InputPort<std::string>("avoid_positions", "",
                                      "x,y,z;x,y,z in base (m): skip objects whose origin is near one (failed grasps)"),
      bt_core::InputPort<double>("avoid_radius_m", "0", "Skip radius around each avoid position (m); 0 = pose6d default 0.025"),
      bt_core::InputPort<std::string>("screening_profiles", "",
                                      "Screening profiles to try in order, comma list; empty = pose6d's configured order"),
      bt_core::InputPort<bool>("plan_nudge", "false", "On no_candidate also plan a nudge of the pile (default viewpoint only)"),
      bt_core::InputPort<std::string>("plan_start_joint_degrees", "",
                                      "a,b,c,d,e,f (deg): pose6d checks the path from and back to these joints and "
                                      "scores joint travel from them; empty = the joints at the photo"),
      bt_core::InputPort<bool>("holding_object", "false",
                               "True while the gripper holds an object: pose6d skips objects within "
                               "held_object_exclusion_m of the pads"),
      bt_core::OutputPort<bool>("captured",
                                "False when a detection starts, true once pose6d reports a stage after capture or "
                                "a result arrives (the photo is taken: the arm may move). Written only when remapped"),
      bt_core::BidirectionalPort<bool>("nudge_executed",
                                       "Set true by the tree after it pushed along the last nudge plan; read and reset "
                                       "to false at the next start. Unremapped: every returned plan counts as executed"),
      bt_core::OutputPort<std::string>("object_position", "Selected object's origin x,y,z in base (m)"),
      bt_core::OutputPort<std::string>("transit_pose", "Transit TCP pose above the prepare pose, x,y,z,qw,qx,qy,qz in base (m)"),
      bt_core::OutputPort<std::string>("transit_joint_degrees", "Transit joints a,b,c,d,e,f (deg): MoveJ here first"),
      bt_core::OutputPort<std::string>("drop_joint_degrees",
                                       "Drop joints a,b,c,d,e,f (deg): MoveJ here holding the object, then open; "
                                       "empty when the pose6d profile has no drop pose"),
      bt_core::OutputPort<std::string>("arm_clearance_m", "Smallest gap to the other arms along the checked path (m)"),
      bt_core::OutputPort<std::string>("prepare_pose", "Prepare TCP pose x,y,z,qw,qx,qy,qz in base (m)"),
      bt_core::OutputPort<std::string>("prepare_joint_degrees", "Prepare joints a,b,c,d,e,f (deg), MoveJ format"),
      bt_core::OutputPort<std::string>("grasp_pose", "Grasp TCP pose x,y,z,qw,qx,qy,qz in base (m), tool tcpgrip"),
      bt_core::OutputPort<std::string>("grasp_joint_degrees", "Grasp joints a,b,c,d,e,f (deg), MoveJ format"),
      bt_core::OutputPort<std::string>("grasp_width_m", "Object width between the jaws (m); open the gripper wider than this"),
      bt_core::OutputPort<std::string>("required_opening_m",
                                       "Jaw gap to open to before the descent (m); the pads drop ~20 mm closing from fully open"),
      bt_core::OutputPort<std::string>("reason", "Action result reason; vision_failed when the server is missing, times out or does not succeed"),
      bt_core::OutputPort<std::string>("screening_profile", "Profile that produced the result"),
      bt_core::OutputPort<bool>("objects_seen", "True when pose6d segmented at least one object with depth"),
      bt_core::OutputPort<bool>("fault", "Set true on any failure other than no_object/no_candidate; never written false"),
      bt_core::OutputPort<bool>("nudge_available", "A checked nudge plan was returned"),
      bt_core::OutputPort<std::string>("nudge_transit_joint_degrees", "Nudge transit joints, MoveJ format"),
      bt_core::OutputPort<std::string>("nudge_above_joint_degrees", "Joints above the push start, MoveJ format"),
      bt_core::OutputPort<std::string>("nudge_down_pose", "Push start pose, MoveL format"),
      bt_core::OutputPort<std::string>("nudge_end_pose", "Push end pose, MoveL format"),
      bt_core::OutputPort<std::string>("nudge_up_pose", "Pose above the push end, MoveL format"));
}

void DetectPose6dTargetNode::writeOutputs(const std::string& prepare_pose, const std::string& prepare_joints,
                                          const std::string& grasp_pose, const std::string& grasp_joints,
                                          const std::string& grasp_width, const std::string& transit_pose,
                                          const std::string& transit_joints, const std::string& arm_clearance,
                                          const std::string& required_opening) {
  setOutput<std::string>("transit_pose", transit_pose);
  setOutput<std::string>("transit_joint_degrees", transit_joints);
  setOutput<std::string>("arm_clearance_m", arm_clearance);
  setOutput<std::string>("prepare_pose", prepare_pose);
  setOutput<std::string>("prepare_joint_degrees", prepare_joints);
  setOutput<std::string>("grasp_pose", grasp_pose);
  setOutput<std::string>("grasp_joint_degrees", grasp_joints);
  setOutput<std::string>("grasp_width_m", grasp_width);
  setOutput<std::string>("required_opening_m", required_opening);
}

void DetectPose6dTargetNode::markCaptured() {
  if (config().port_remap.count("captured")) setOutput<bool>("captured", true);
}

bt_core::NodeStatus DetectPose6dTargetNode::fail(const std::string& reason) {
  setFailureReason(reason);
  setOutput<bool>("fault", true);
  recordPolicyFailureReason(blackboard(), reason);
  recordPolicyEvent(blackboard(), "ERROR", name(), "detect", reason);
  if (ros_node_) RCLCPP_ERROR(ros_node_->get_logger(), "[%s] %s", name().c_str(), reason.c_str());
  reset();
  return bt_core::NodeStatus::FAILURE;
}

bt_core::NodeStatus DetectPose6dTargetNode::start() {
  // Fix 5: clear outputs and reason before requireRosNode so a failure there never
  // leaves stale values from a previous run. fault is never cleared (true-only flag).
  writeOutputs("", "", "", "", "");
  setOutput<std::string>("object_position", "");
  setOutput<std::string>("drop_joint_degrees", "");
  setOutput<std::string>("reason", "");
  setOutput<std::string>("screening_profile", "");
  setOutput<bool>("objects_seen", false);
  captured_state_ = std::make_shared<std::atomic<bool>>(false);
  if (config().port_remap.count("captured")) setOutput<bool>("captured", false);
  // Only clear the nudge plan outputs when this node is a plan_nudge=true node: detect_left and
  // detect_right have plan_nudge=false and no nudge port remaps, so their unremapped setOutput
  // calls would resolve to the shared blackboard keys and silently overwrite the plan written by
  // detect_default.  Nodes with plan_nudge=false must never touch those keys.
  if (getInput<bool>("plan_nudge").value_or(false)) {
    setOutput<bool>("nudge_available", false);
    setOutput<std::string>("nudge_transit_joint_degrees", "");
    setOutput<std::string>("nudge_above_joint_degrees", "");
    setOutput<std::string>("nudge_down_pose", "");
    setOutput<std::string>("nudge_end_pose", "");
    setOutput<std::string>("nudge_up_pose", "");
    // The previous nudge direction is the one the tree actually pushed along. A returned plan is only
    // pending: the tree may never execute it (a later viewpoint found a target, or it was the last round).
    // The tree reports execution through nudge_executed (NudgePile sets it true); the node reads and resets
    // it here. Unremapped (older trees): every returned plan counts as executed.
    if (!pending_nudge_direction_.empty()) {
      const bool reported = config().port_remap.count("nudge_executed") != 0;
      if (!reported || getInput<bool>("nudge_executed").value_or(false)) {
        last_nudge_direction_ = pending_nudge_direction_;
      }
      pending_nudge_direction_.clear();
    }
    if (config().port_remap.count("nudge_executed")) setOutput<bool>("nudge_executed", false);
  }
  try {
    ros_node_ = &requireRosNode(blackboard());
  } catch (const std::exception& error) {
    // ros_node_ is still null; fail() guards RCLCPP_ERROR with if (ros_node_).
    return fail(error.what());
  }
  const auto dry_literal = config().port_values.find("dry_run");
  if (dry_literal != config().port_values.end() && !isBoolLiteral(dry_literal->second)) {
    return fail("dry_run must be true or false");
  }
  const auto check_literal = config().port_values.find("require_motion_check");
  if (check_literal != config().port_values.end() && !isBoolLiteral(check_literal->second)) {
    return fail("require_motion_check must be true or false");
  }
  require_motion_check_ = getInput<bool>("require_motion_check").value_or(true);
  const auto drop_literal = config().port_values.find("require_drop_pose");
  if (drop_literal != config().port_values.end() && !isBoolLiteral(drop_literal->second)) {
    return fail("require_drop_pose must be true or false");
  }
  require_drop_pose_ = getInput<bool>("require_drop_pose").value_or(false);
  const auto arm = getInput<std::string>("arm_id").value_or("r");
  if (arm != "l" && arm != "m" && arm != "r") return fail("arm_id must be l, m or r");
  const auto timeout = getInput<double>("timeout_sec");
  if (!timeout.has_value() || !std::isfinite(timeout.value()) || timeout.value() <= 0) {
    return fail("timeout_sec must be a positive finite number");
  }
  // bt_core does not apply a port's declared default when the XML leaves the port out: read only given ports.
  const auto given = [this](const char* port) {
    return config().port_values.count(port) != 0 || config().port_remap.count(port) != 0;
  };
  const auto retries = given("transient_retries") ? getInput<int>("transient_retries") : std::optional<int>(1);
  if (!retries.has_value() || retries.value() < 0) return fail("transient_retries must be an integer >= 0");
  const auto response_timeout = given("goal_response_timeout_sec") ? getInput<double>("goal_response_timeout_sec")
                                                                   : std::optional<double>(5.0);
  if (!response_timeout.has_value() || !std::isfinite(response_timeout.value()) || response_timeout.value() <= 0) {
    return fail("goal_response_timeout_sec must be a positive finite number");
  }
  retries_left_ = retries.value();
  goal_response_timeout_sec_ = response_timeout.value();
  std::vector<double> avoid;
  try {
    avoid = parseAvoidPositions(getInput<std::string>("avoid_positions").value_or(""));
  } catch (const std::exception& error) {
    return fail(error.what());
  }
  const auto avoid_radius = config().port_values.count("avoid_radius_m") || config().port_remap.count("avoid_radius_m")
                                ? getInput<double>("avoid_radius_m")
                                : std::optional<double>(0.0);
  if (!avoid_radius.has_value() || !std::isfinite(avoid_radius.value()) || avoid_radius.value() < 0) {
    return fail("avoid_radius_m must be a finite number >= 0");
  }
  std::vector<double> plan_start;
  try {
    plan_start = parseJointDegreesList(
        given("plan_start_joint_degrees") ? getInput<std::string>("plan_start_joint_degrees").value_or("") : "");
  } catch (const std::exception& error) {
    return fail(error.what());
  }
  const auto holding_literal = config().port_values.find("holding_object");
  if (holding_literal != config().port_values.end() && !isBoolLiteral(holding_literal->second)) {
    return fail("holding_object must be true or false");
  }
  const bool holding = given("holding_object") && getInput<bool>("holding_object").value_or(false);
  if (getInput<bool>("dry_run").value_or(true)) {
    setOutput<bool>("objects_seen", true);
    markCaptured();
    recordPolicyEvent(blackboard(), "INFO", name(), "detect", "dry-run: no detection goal sent");
    return bt_core::NodeStatus::SUCCESS;
  }
  // Split screening_profiles on comma, trim whitespace, drop empties.
  const auto profiles_str = getInput<std::string>("screening_profiles").value_or("");
  std::vector<std::string> profiles;
  {
    std::istringstream profiles_stream(profiles_str);
    std::string token;
    while (std::getline(profiles_stream, token, ',')) {
      const auto s = token.find_first_not_of(" \t");
      const auto e = token.find_last_not_of(" \t");
      if (s != std::string::npos) profiles.push_back(token.substr(s, e - s + 1));
    }
  }

  goal_ = Action::Goal();
  goal_.arm_id = arm;
  goal_.object_id = getInput<std::string>("object_id").value_or("");
  goal_.timeout_sec = timeout.value();
  goal_.avoid_positions_m = avoid;
  goal_.avoid_radius_m = avoid_radius.value();
  goal_.screening_profiles = profiles;
  goal_.plan_nudge = getInput<bool>("plan_nudge").value_or(false);
  goal_.previous_nudge_direction = last_nudge_direction_;
  goal_.plan_start_joint_degrees = plan_start;
  goal_.holding_object = holding;
  timeout_sec_ = timeout.value();
  if (!client_) {
    client_ = rclcpp_action::create_client<Action>(
        ros_node_->get_node_base_interface(), ros_node_->get_node_graph_interface(),
        ros_node_->get_node_logging_interface(), ros_node_->get_node_waitables_interface(), kActionName);
  }
  deadline_ = std::chrono::steady_clock::now() +
              std::chrono::duration_cast<std::chrono::steady_clock::duration>(
                  std::chrono::duration<double>(timeout.value() + kResultGraceSec));
  started_ = true;
  recordPolicyEvent(blackboard(), "INFO", name(), "detect", std::string("waiting for ") + kActionName);
  return poll();
}

bt_core::NodeStatus DetectPose6dTargetNode::poll() {
  using namespace std::chrono_literals;
  if (captured_state_->load()) markCaptured();

  // Fix 3: check result readiness before the deadline check so a result that arrives
  // on the same tick as the deadline is used rather than discarded.
  if (goal_handle_ && result_future_.valid() &&
      result_future_.wait_for(0ms) == std::future_status::ready) {
    const auto wrapped = result_future_.get();
    markCaptured();
    if (!wrapped.result) {
      setOutput<std::string>("reason", "vision_failed");
      return fail("pose6d detection returned no result");
    }
    const auto& result = *wrapped.result;
    // Set on every result path so callers always see the latest profile and object count.
    setOutput<std::string>("screening_profile", result.screening_profile);
    setOutput<bool>("objects_seen", result.instance_count > 0);
    if (wrapped.code == rclcpp_action::ResultCode::SUCCEEDED && result.reason == "ok") {
      if (!result.motion_checked && require_motion_check_) {
        setOutput<std::string>("reason", "motion_unchecked");
        return fail("motion_unchecked: pose6d returned " + result.instance_id + " / " + result.grasp_id +
                    " without the transit/arm-clearance check (motion_plan disabled?)");
      }
      if (require_drop_pose_ && result.drop_joint_degrees.empty()) {
        setOutput<std::string>("reason", "no_drop_pose");
        return fail("no_drop_pose: pose6d profile has no drop_joint_degrees; set profiles.<profile>.drop_joint_degrees");
      }
      setOutput<std::string>("reason", result.reason);
      writeOutputs(formatPose(result.prepare_position_m, result.prepare_quaternion_wxyz),
                   formatJoints(result.prepare_joint_degrees),
                   formatPose(result.grasp_position_m, result.grasp_quaternion_wxyz),
                   formatJoints(result.grasp_joint_degrees), join(std::array<double, 1>{result.object_width_m}),
                   result.motion_checked ? formatPose(result.transit_position_m, result.transit_quaternion_wxyz) : "",
                   result.motion_checked ? formatJoints(result.transit_joint_degrees) : "",
                   result.motion_checked ? join(std::array<double, 1>{result.arm_clearance_m}) : "",
                   join(std::array<double, 1>{result.required_opening_m}));
      setOutput<std::string>("drop_joint_degrees", formatJointList(result.drop_joint_degrees));
      setOutput<std::string>("object_position",
                             join(std::array<double, 3>{result.t_base_object[3], result.t_base_object[7],
                                                        result.t_base_object[11]}));
      const std::string detail = "target " + result.instance_id + " / " + result.grasp_id + ": " + result.message +
                                 (goal_.avoid_positions_m.empty()
                                      ? ""
                                      : " (avoided " + std::to_string(goal_.avoid_positions_m.size() / 3) + " position(s))");
      recordPolicyEvent(blackboard(), "INFO", name(), "detect", detail);
      RCLCPP_INFO(ros_node_->get_logger(), "[%s] %s", name().c_str(), detail.c_str());
      // A graspable target was found: the pile is about to change, so any previous nudge direction is stale.
      last_nudge_direction_.clear();
      pending_nudge_direction_.clear();
      reset();
      return bt_core::NodeStatus::SUCCESS;
    }
    if (wrapped.code != rclcpp_action::ResultCode::SUCCEEDED) {
      // Aborted/canceled/unknown: the server did not finish the detection, whatever reason it set.
      setOutput<std::string>("reason", "vision_failed");
      return fail("vision_failed [" + actionResultCode(wrapped.code) + "]: " +
                  result.reason + ": " + result.message);
    }
    if (result.reason == "no_object" || result.reason == "no_candidate") {
      const std::string detail = result.reason + ": " + result.message;
      setOutput<std::string>("reason", result.reason);
      setFailureReason(detail);
      if (result.nudge_available && goal_.plan_nudge) {
        setOutput<bool>("nudge_available", true);
        setOutput<std::string>("nudge_transit_joint_degrees", formatJoints(result.nudge_transit_joint_degrees));
        setOutput<std::string>("nudge_above_joint_degrees", formatJoints(result.nudge_above_joint_degrees));
        setOutput<std::string>("nudge_down_pose", formatPose(result.nudge_down_position_m, result.nudge_quaternion_wxyz));
        setOutput<std::string>("nudge_end_pose", formatPose(result.nudge_end_position_m, result.nudge_quaternion_wxyz));
        setOutput<std::string>("nudge_up_pose", formatPose(result.nudge_up_position_m, result.nudge_quaternion_wxyz));
        pending_nudge_direction_.assign(result.nudge_direction.begin(), result.nudge_direction.end());
      }
      recordPolicyEvent(blackboard(), "INFO", name(), "detect", detail);
      RCLCPP_INFO(ros_node_->get_logger(), "[%s] %s", name().c_str(), detail.c_str());
      reset();
      return bt_core::NodeStatus::FAILURE;
    }
    // SUCCEEDED with a server-side failure reason (tool_mismatch, capture_failed, ik_unavailable, ...):
    // keep the action's reason on the port and record it as the policy failure reason.
    setOutput<std::string>("reason", result.reason.empty() ? std::string("vision_failed") : result.reason);
    // ik_unavailable: /<arm>/solve_ik did not answer in time; SJD 2026-12-16 runs 39-41 lost a whole run to it
    // while the service answered 150 probe calls within 20 ms right after. Worth one more detection.
    if (result.reason == "ik_unavailable") return retryOrFail(result.reason + ": " + result.message);
    // Transient TF lag after a MoveJ (SJD 2026-12-25 runs 1 & 5: capture-time TF lagged 0.14-0.84 s behind
    // image stamp): retry once instead of aborting the whole pick session.
    if (result.reason == "calibration_unavailable" &&
        result.message.find("extrapolation into the future") != std::string::npos) {
      return retryOrFail(result.reason + ": " + result.message);
    }
    return fail(result.reason + ": " + result.message);
  }

  if (std::chrono::steady_clock::now() > deadline_) {
    if (!sent_) {
      setOutput<std::string>("reason", "vision_failed");
      if (last_send_time_ != std::chrono::steady_clock::time_point{}) {
        return fail("vision_failed: perception server stayed busy until deadline");
      }
      return fail(std::string("vision_failed: action server ") + kActionName + " unavailable");
    }
    setOutput<std::string>("reason", "vision_failed");
    return retryOrFail("pose6d detection timed out after " + std::to_string(timeout_sec_) + " s");
  }

  if (!sent_) {
    if (!client_->wait_for_action_server(0ms)) return bt_core::NodeStatus::RUNNING;
    // Fix 1: throttle resends after a goal was rejected (server busy): wait ~200 ms.
    if (last_send_time_ != std::chrono::steady_clock::time_point{} &&
        (std::chrono::steady_clock::now() - last_send_time_) < std::chrono::milliseconds(200)) {
      return bt_core::NodeStatus::RUNNING;
    }
    // Attach a goal_response_callback that cancels the goal if the leaf was abandoned
    // (halted or timed out) while the response was still pending.
    // The callback captures shared_ptr values only — never `this` — so it is safe
    // even if the leaf is destroyed before the response arrives.
    // cancel_state_ is replaced by reset(), so each send has its own independent state.
    rclcpp_action::Client<Action>::SendGoalOptions options;
    auto cancel_state = cancel_state_;  // shared_ptr copy
    auto client_cap = client_;          // shared_ptr copy
    options.goal_response_callback = [cancel_state, client_cap](GoalHandle::SharedPtr handle) {
      if (handle && cancel_state->abandoned.load()) {
        // Exchange prevents a double cancel if cancelGoal() already sent one.
        if (!cancel_state->cancel_sent.exchange(true)) {
          (void)client_cap->async_cancel_goal(handle);
        }
      }
    };
    auto captured = captured_state_;
    options.feedback_callback = [captured](GoalHandle::SharedPtr,
                                           const std::shared_ptr<const Action::Feedback> feedback) {
      if (feedback && feedback->stage != "capture") captured->store(true);
    };
    // Send only the budget that is left: after busy retries (or a late server) the full
    // timeout_sec would let the server run past this leaf's own deadline.
    const double remaining =
        std::chrono::duration<double>(deadline_ - std::chrono::steady_clock::now()).count() - kResultGraceSec;
    goal_.timeout_sec = std::max(remaining, kMinimumGoalTimeoutSec);
    goal_future_ = client_->async_send_goal(goal_, options);
    last_send_time_ = std::chrono::steady_clock::now();
    sent_ = true;
    return bt_core::NodeStatus::RUNNING;
  }

  if (!goal_handle_) {
    if (goal_future_.wait_for(0ms) != std::future_status::ready) {
      // SJD 2026-12-14 run 29: pose6d finished the detection but its goal response never reached the client
      // ("failed to send response (timeout)"), and the leaf waited out the whole 90 s budget.
      if (std::chrono::duration<double>(std::chrono::steady_clock::now() - last_send_time_).count() >
          goal_response_timeout_sec_) {
        setOutput<std::string>("reason", "vision_failed");
        std::ostringstream text;
        text << "vision_failed: no goal response within " << goal_response_timeout_sec_ << " s";
        return retryOrFail(text.str());
      }
      return bt_core::NodeStatus::RUNNING;
    }
    GoalHandle::SharedPtr handle;
    try {
      handle = goal_future_.get();
    } catch (const std::exception& error) {
      setOutput<std::string>("reason", "vision_failed");
      return fail(std::string("vision_failed: cannot receive goal response: ") + error.what());
    }
    if (!handle) {
      // Fix 1: null handle means the server rejected the goal (busy). If the deadline
      // has not passed, clear the send state and retry after the throttle interval.
      sent_ = false;
      goal_future_ = {};
      recordPolicyEvent(blackboard(), "INFO", name(), "detect",
                        "goal rejected (server busy); will retry");
      RCLCPP_INFO(ros_node_->get_logger(), "[%s] detection goal rejected (server busy); will retry",
                  name().c_str());
      return bt_core::NodeStatus::RUNNING;
    }
    goal_handle_ = handle;
    result_future_ = client_->async_get_result(goal_handle_);
  }

  return bt_core::NodeStatus::RUNNING;
}

bt_core::NodeStatus DetectPose6dTargetNode::retryOrFail(const std::string& reason) {
  using namespace std::chrono_literals;
  // Note on transient resends after capture (captured=true): a resend re-photographs from wherever
  // the arm is when still (usually the drop pose for detect_next). This is benign: the stillness
  // check prevents motion blur, the workspace filter and plan start (plan_start_joint_degrees) for
  // the approach / return checks are anchored to the values in the goal, not the arm's live pose.
  // A goal whose result already arrived (ik_unavailable) is finished: nothing to cancel.
  const bool finished = result_future_.valid() && result_future_.wait_for(0ms) == std::future_status::ready;
  if (!finished) cancelGoal();
  if (retries_left_ <= 0) return fail(reason);
  --retries_left_;
  // Same state reset() leaves for a new send, but stay started with the same goal and a fresh budget.
  sent_ = false;
  goal_handle_.reset();
  goal_future_ = {};
  result_future_ = {};
  last_send_time_ = {};
  cancel_state_ = std::make_shared<AbandonedGoalState>();
  deadline_ = std::chrono::steady_clock::now() +
              std::chrono::duration_cast<std::chrono::steady_clock::duration>(
                  std::chrono::duration<double>(timeout_sec_ + kResultGraceSec));
  const std::string detail = "transient failure, resending the detection (" + std::to_string(retries_left_) +
                             " retr" + (retries_left_ == 1 ? "y" : "ies") + " left): " + reason;
  recordPolicyEvent(blackboard(), "WARN", name(), "detect", detail);
  if (ros_node_) RCLCPP_WARN(ros_node_->get_logger(), "[%s] %s", name().c_str(), detail.c_str());
  return bt_core::NodeStatus::RUNNING;
}

bt_core::NodeStatus DetectPose6dTargetNode::tick() { return started_ ? poll() : start(); }

void DetectPose6dTargetNode::cancelGoal() {
  if (!client_) return;
  if (goal_handle_) {
    // The handle is already in hand; cancel directly, guarded by cancel_sent so a concurrent
    // goal_response_callback (possible if the future arrived between the tick that stored
    // goal_handle_ and this cancelGoal() call) does not double-cancel.
    if (!cancel_state_->cancel_sent.exchange(true)) {
      (void)client_->async_cancel_goal(goal_handle_);
    }
  } else if (sent_) {
    // The goal response may still be in transit, OR it may have arrived between the last tick
    // (which left goal_handle_ null because poll() had not fetched it yet) and this call.
    // rclcpp_action sets the shared_future's value BEFORE calling goal_response_callback
    // (confirmed: promise->set_value at line 454, callback at line 456 in client.hpp), so
    // once the callback has run the future is already ready.
    //
    // Strategy:
    //   1. Set abandoned first so a callback that fires AFTER this point sees the flag.
    //   2. If the future is already ready (callback has fired or the response arrived without
    //      the callback observing abandoned=true), fetch the handle and cancel now.
    //      cancel_sent guards against a double cancel with the callback.
    cancel_state_->abandoned.store(true);
    using namespace std::chrono_literals;
    if (goal_future_.valid() &&
        goal_future_.wait_for(0ms) == std::future_status::ready) {
      GoalHandle::SharedPtr handle;
      try { handle = goal_future_.get(); } catch (...) {}
      if (handle && !cancel_state_->cancel_sent.exchange(true)) {
        (void)client_->async_cancel_goal(handle);
      }
    }
  }
}

void DetectPose6dTargetNode::onHalted() {
  if (started_) {
    cancelGoal();
    recordPolicyEvent(blackboard(), "INFO", name(), "detect", "halted: detection goal canceled");
  }
  reset();
}

void DetectPose6dTargetNode::reset() {
  started_ = false;
  sent_ = false;
  goal_handle_.reset();
  goal_future_ = {};
  result_future_ = {};
  last_send_time_ = {};
  // Create a fresh cancel_state so any in-flight goal_response_callback keeps its
  // own (now-stale) instance while the next send starts with a clean state.
  cancel_state_ = std::make_shared<AbandonedGoalState>();
}

bt_core::PortsList RememberAvoidPositionNode::providedPorts() {
  return bt_core::makePorts(
      bt_core::InputPort<std::string>("position", "", "x,y,z to append (DetectPose6dTarget object_position)"),
      bt_core::BidirectionalPort<std::string>("list", "x,y,z;x,y,z list to append to (DetectPose6dTarget avoid_positions)"));
}

bt_core::NodeStatus RememberAvoidPositionNode::tick() {
  const auto position = getInput<std::string>("position").value_or("");
  if (position.empty()) {
    recordPolicyEvent(blackboard(), "INFO", name(), "avoid", "no object position (dry run?): list unchanged");
    return bt_core::NodeStatus::SUCCESS;
  }
  try {
    if (parseAvoidPositions(position).size() != 3) throw std::invalid_argument("position must be one x,y,z");
    const auto list = getInput<std::string>("list").value_or("");
    parseAvoidPositions(list);
    const std::string updated = list.empty() ? position : list + ";" + position;
    setOutput<std::string>("list", updated);
    recordPolicyEvent(blackboard(), "INFO", name(), "avoid", "avoid next time: " + updated);
    return bt_core::NodeStatus::SUCCESS;
  } catch (const std::exception& error) {
    setFailureReason(error.what());
    recordPolicyEvent(blackboard(), "ERROR", name(), "avoid", error.what());
    return bt_core::NodeStatus::FAILURE;
  }
}

}  // namespace realman_bt
