#include "realman_bt/detect_pose6d_target_node.hpp"

#include <cmath>
#include <sstream>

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
}  // namespace

std::string formatPose(const std::array<double, 3>& position, const std::array<double, 4>& quaternion_wxyz) {
  return join(position) + "," + join(quaternion_wxyz);
}

std::string formatJoints(const std::array<double, 6>& joints) { return join(joints); }

bt_core::PortsList DetectPose6dTargetNode::providedPorts() {
  return bt_core::makePorts(
      bt_core::InputPort<std::string>("arm_id", "r", "Arm whose wrist camera and suction tool are used: l, m or r"),
      bt_core::InputPort<std::string>("object_id", "", "Model id; empty uses default_object_id"),
      bt_core::InputPort<bool>("dry_run", "true", "Validate ports only; send no goal"),
      bt_core::InputPort<double>("timeout_sec", "60", "Whole detection budget in seconds"),
      bt_core::OutputPort<std::string>("prepare_pose", "Prepare TCP pose x,y,z,qw,qx,qy,qz in base (m)"),
      bt_core::OutputPort<std::string>("prepare_joint_degrees", "Prepare joints a,b,c,d,e,f (deg), MoveJ format"),
      bt_core::OutputPort<std::string>("contact_pose", "Contact TCP pose x,y,z,qw,qx,qy,qz in base (m)"),
      bt_core::OutputPort<std::string>("contact_joint_degrees", "Contact joints a,b,c,d,e,f (deg)"),
      bt_core::OutputPort<std::string>("reason", "DetectSuctionTarget result reason"));
}

void DetectPose6dTargetNode::writeOutputs(const std::string& prepare_pose, const std::string& prepare_joints,
                                          const std::string& contact_pose, const std::string& contact_joints) {
  setOutput<std::string>("prepare_pose", prepare_pose);
  setOutput<std::string>("prepare_joint_degrees", prepare_joints);
  setOutput<std::string>("contact_pose", contact_pose);
  setOutput<std::string>("contact_joint_degrees", contact_joints);
}

bt_core::NodeStatus DetectPose6dTargetNode::fail(const std::string& reason) {
  setFailureReason(reason);
  recordPolicyFailureReason(blackboard(), reason);
  recordPolicyEvent(blackboard(), "ERROR", name(), "detect", reason);
  if (ros_node_) RCLCPP_ERROR(ros_node_->get_logger(), "[%s] %s", name().c_str(), reason.c_str());
  reset();
  return bt_core::NodeStatus::FAILURE;
}

bt_core::NodeStatus DetectPose6dTargetNode::start() {
  try {
    ros_node_ = &requireRosNode(blackboard());
  } catch (const std::exception& error) {
    setFailureReason(error.what());
    return bt_core::NodeStatus::FAILURE;
  }
  writeOutputs("", "", "", "");
  setOutput<std::string>("reason", "");
  const auto dry_literal = config().port_values.find("dry_run");
  if (dry_literal != config().port_values.end() && !isBoolLiteral(dry_literal->second)) {
    return fail("dry_run must be true or false");
  }
  const auto arm = getInput<std::string>("arm_id").value_or("r");
  if (arm != "l" && arm != "m" && arm != "r") return fail("arm_id must be l, m or r");
  const auto timeout = getInput<double>("timeout_sec");
  if (!timeout.has_value() || !std::isfinite(timeout.value()) || timeout.value() <= 0) {
    return fail("timeout_sec must be a positive finite number");
  }
  if (getInput<bool>("dry_run").value_or(true)) {
    recordPolicyEvent(blackboard(), "INFO", name(), "detect", "dry-run: no detection goal sent");
    return bt_core::NodeStatus::SUCCESS;
  }
  goal_ = Action::Goal();
  goal_.arm_id = arm;
  goal_.object_id = getInput<std::string>("object_id").value_or("");
  goal_.timeout_sec = timeout.value();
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
  if (std::chrono::steady_clock::now() > deadline_) {
    if (!sent_) {
      setOutput<std::string>("reason", "vision_failed");
      return fail(std::string("vision_failed: action server ") + kActionName + " unavailable");
    }
    cancelGoal();
    setOutput<std::string>("reason", "vision_failed");
    return fail("pose6d detection timed out after " + std::to_string(goal_.timeout_sec) + " s");
  }
  if (!sent_) {
    if (!client_->wait_for_action_server(0ms)) return bt_core::NodeStatus::RUNNING;
    goal_future_ = client_->async_send_goal(goal_);
    sent_ = true;
    return bt_core::NodeStatus::RUNNING;
  }
  if (!goal_handle_) {
    if (goal_future_.wait_for(0ms) != std::future_status::ready) return bt_core::NodeStatus::RUNNING;
    goal_handle_ = goal_future_.get();
    if (!goal_handle_) {
      setOutput<std::string>("reason", "vision_failed");
      return fail("pose6d detection goal rejected (another detection is running)");
    }
    result_future_ = client_->async_get_result(goal_handle_);
  }
  if (result_future_.wait_for(0ms) != std::future_status::ready) return bt_core::NodeStatus::RUNNING;
  const auto wrapped = result_future_.get();
  if (!wrapped.result) {
    setOutput<std::string>("reason", "vision_failed");
    return fail("pose6d detection returned no result");
  }
  const auto& result = *wrapped.result;
  setOutput<std::string>("reason", result.reason);
  if (wrapped.code == rclcpp_action::ResultCode::SUCCEEDED && result.reason == "ok") {
    writeOutputs(formatPose(result.prepare_position_m, result.prepare_quaternion_wxyz),
                 formatJoints(result.prepare_joint_degrees),
                 formatPose(result.contact_position_m, result.contact_quaternion_wxyz),
                 formatJoints(result.contact_joint_degrees));
    const std::string detail = "target " + result.instance_id + " / " + result.suction_grasp_id + ": " + result.message;
    recordPolicyEvent(blackboard(), "INFO", name(), "detect", detail);
    RCLCPP_INFO(ros_node_->get_logger(), "[%s] %s", name().c_str(), detail.c_str());
    reset();
    return bt_core::NodeStatus::SUCCESS;
  }
  if (result.reason == "no_object" || result.reason == "no_candidate") {
    const std::string detail = result.reason + ": " + result.message;
    setFailureReason(detail);
    recordPolicyEvent(blackboard(), "INFO", name(), "detect", detail);
    RCLCPP_INFO(ros_node_->get_logger(), "[%s] %s", name().c_str(), detail.c_str());
    reset();
    return bt_core::NodeStatus::FAILURE;
  }
  return fail(result.reason + ": " + result.message);
}

bt_core::NodeStatus DetectPose6dTargetNode::tick() { return started_ ? poll() : start(); }

void DetectPose6dTargetNode::cancelGoal() {
  if (!client_) return;
  if (goal_handle_) {
    (void)client_->async_cancel_goal(goal_handle_);
  } else if (sent_) {
    // The goal response is still pending. The server runs one detection at a time, so cancelling
    // all of its goals can only hit ours.
    (void)client_->async_cancel_all_goals();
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
}

}  // namespace realman_bt
