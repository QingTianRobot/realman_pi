#include "realman_bt/gripper_width_nodes.hpp"

#include <algorithm>
#include <cmath>
#include <sstream>
#include <stdexcept>
#include <tuple>
#include <utility>

#include "realman_bt/policy_task_blackboard.hpp"
#include "realman_bt/policy_task_config.hpp"

namespace realman_bt {
namespace {

std::string gripperForArm(const bt_core::Blackboard::Ptr& blackboard, const std::string& arm) {
  if (arm != "l" && arm != "m" && arm != "r") throw std::invalid_argument("arm_id must be l, m, or r");
  const auto& config = requirePolicyTaskConfig(blackboard);
  const auto gripper = config.gripper_for_arm.find(arm);
  if (gripper == config.gripper_for_arm.end() || gripper->second.empty()) {
    throw std::invalid_argument("policy_task.gripper_for_arm has no gripper for arm " + arm);
  }
  return gripper->second;
}

double parseNumber(const std::string& text, const std::string& port) {
  size_t used = 0;
  double value = 0.0;
  try {
    value = std::stod(text, &used);
  } catch (const std::exception&) {
    throw std::invalid_argument(port + " must be a number, got '" + text + "'");
  }
  if (used != text.size() || !std::isfinite(value)) {
    throw std::invalid_argument(port + " must be a finite number, got '" + text + "'");
  }
  return value;
}

std::string formatNumber(double value) {
  std::ostringstream out;
  out << value;
  return out.str();
}

}  // namespace

// ---------------------------------------------------------------------------------------------------------------
// GripperOpenTo

bt_core::PortsList GripperOpenToNode::providedPorts() {
  return bt_core::makePorts(
      bt_core::InputPort<std::string>("arm_id", "r", "Arm whose gripper opens: l, m or r"),
      bt_core::InputPort<bool>("dry_run", "true", "Validate without touching the gripper"),
      bt_core::InputPort<std::string>("opening_m", "", "Jaw opening in metres, e.g. {required_opening_m}"),
      bt_core::InputPort<double>("full_opening_m", "0.0965", "Jaw opening at percentage 1 (fully open), metres"),
      bt_core::InputPort<double>("timeout_sec", "25", "Whole budget for the move, seconds"));
}

double GripperOpenToNode::percentageFor(double opening_m, double full_opening_m) {
  if (!std::isfinite(opening_m) || opening_m <= 0.0) throw std::invalid_argument("opening_m must be positive");
  if (!std::isfinite(full_opening_m) || full_opening_m <= 0.0) {
    throw std::invalid_argument("full_opening_m must be positive");
  }
  return std::clamp(opening_m / full_opening_m, 0.0, 1.0);
}

void GripperOpenToNode::reset() {
  started_ = false;
  call_.reset();
}

bt_core::NodeStatus GripperOpenToNode::fail(const std::string& reason) {
  setFailureReason(reason);
  recordPolicyEvent(blackboard(), "ERROR", name(), "fail", reason);
  reset();
  return bt_core::NodeStatus::FAILURE;
}

bt_core::NodeStatus GripperOpenToNode::tick() {
  double percentage = 0.0;
  double timeout = 0.0;
  std::string gripper;
  bool dry_run = true;
  try {
    dry_run = getInput<bool>("dry_run").value_or(true);
    gripper = gripperForArm(blackboard(), getInput<std::string>("arm_id").value_or("r"));
    const double full = getInput<double>("full_opening_m").value_or(0.0965);
    const std::string opening_text = getInput<std::string>("opening_m").value_or("");
    timeout = getInput<double>("timeout_sec").value_or(25.0);
    if (!std::isfinite(timeout) || timeout <= 0.0) throw std::invalid_argument("timeout_sec must be positive");
    if (dry_run && opening_text.empty() && config().port_remap.count("opening_m") != 0) {
      // Wired to an output (e.g. DetectPose6dTarget's) that only a live run fills.
      (void)percentageFor(full, full);
      recordPolicyEvent(blackboard(), "INFO", name(), "dry_run",
                        "would call /" + gripper + "/percentage with the opening known only in a live run");
      return bt_core::NodeStatus::SUCCESS;
    }
    percentage = percentageFor(parseNumber(opening_text, "opening_m"), full);
  } catch (const std::exception& error) {
    return fail(error.what());
  }

  if (dry_run) {
    recordPolicyEvent(blackboard(), "INFO", name(), "dry_run",
                      "would call /" + gripper + "/percentage " + formatNumber(percentage));
    return bt_core::NodeStatus::SUCCESS;
  }

  if (!client_ || gripper != gripper_) {
    gripper_ = gripper;
    client_ = requireRosNode(blackboard()).create_client<Percentage>("/" + gripper_ + "/percentage");
  }
  const auto now = std::chrono::steady_clock::now();
  if (!started_) {
    started_ = true;
    started_at_ = now;
  }
  if (call_ && call_->done) {
    const auto call = call_;
    reset();
    if (!call->success) return fail("/" + gripper_ + "/percentage refused: " + call->message);
    recordPolicyEvent(blackboard(), "INFO", name(), "result", call->message);
    return bt_core::NodeStatus::SUCCESS;
  }
  if (!call_ && client_->service_is_ready()) {
    auto call = std::make_shared<GripperCall>();
    auto request = std::make_shared<Percentage::Request>();
    request->percentage = static_cast<float>(percentage);
    client_->async_send_request(request, [call](rclcpp::Client<Percentage>::SharedFuture future) {
      const auto response = future.get();
      call->success = response->success;
      call->message = response->message;
      call->done = true;
    });
    call_ = std::move(call);
    recordPolicyEvent(blackboard(), "INFO", name(), "send",
                      "/" + gripper_ + "/percentage " + formatNumber(percentage));
  }
  if (std::chrono::duration<double>(now - started_at_).count() > timeout) {
    return fail(call_ ? "/" + gripper_ + "/percentage did not answer within " + formatNumber(timeout) + " s"
                      : "/" + gripper_ + "/percentage is not available");
  }
  return bt_core::NodeStatus::RUNNING;
}

void GripperOpenToNode::onHalted() { reset(); }

// ---------------------------------------------------------------------------------------------------------------
// GripperCloseCheck

bt_core::PortsList GripperCloseCheckNode::providedPorts() {
  return bt_core::makePorts(
      bt_core::InputPort<std::string>("arm_id", "r", "Arm whose gripper closes: l, m or r"),
      bt_core::InputPort<bool>("dry_run", "true", "Validate without touching the gripper"),
      bt_core::InputPort<double>("min_position", "7600", "Lowest raw stop position that counts as a grasp"),
      bt_core::InputPort<double>("max_position", "8100", "Highest raw stop position that counts as a grasp"),
      bt_core::InputPort<std::string>("object_width_m", "",
                                      "Object width between the jaws (m), e.g. {grasp_width_m}; when set, the "
                                      "window comes from it and the squeeze range instead of min/max_position"),
      bt_core::InputPort<double>("min_squeeze_m", "0.003", "Least the soft pads must squeeze the object (m)"),
      bt_core::InputPort<double>("max_squeeze_m", "0.012", "Most the pads may squeeze it before it counts as missed (m)"),
      bt_core::InputPort<double>("max_squeeze_ratio", "0",
                                 "Also cap the squeeze at this fraction of object_width_m (0 = off); a thin grasp "
                                 "that closes nearly flat has pinched an edge"),
      bt_core::InputPort<bool>("require_torque", "true",
                               "Fail when the jaws reach the closed target without the torque stop (empty), "
                               "whatever the position"),
      bt_core::InputPort<double>("full_opening_m", "0.0965", "Jaw opening at percentage 1 (fully open), metres"),
      bt_core::InputPort<double>("open_raw", "50", "Raw position of the fully open jaws (gripper open_position)"),
      bt_core::InputPort<double>("closed_raw", "8500", "Raw position of the fully closed jaws (close_position)"),
      bt_core::InputPort<double>("settle_sec", "0.3", "Read the position this long after the close reply"),
      bt_core::InputPort<double>("timeout_sec", "25", "Whole budget for close and reading, seconds"),
      bt_core::OutputPort<std::string>("close_position", "Raw position the jaws stopped at"));
}

std::pair<double, double> GripperCloseCheckNode::windowForWidth(double object_width_m, double min_squeeze_m,
                                                                double max_squeeze_m, double full_opening_m,
                                                                double open_raw, double closed_raw,
                                                                double max_squeeze_ratio) {
  if (!std::isfinite(object_width_m) || object_width_m <= 0.0) {
    throw std::invalid_argument("object_width_m must be positive");
  }
  if (!std::isfinite(min_squeeze_m) || !std::isfinite(max_squeeze_m) || min_squeeze_m < 0.0 ||
      min_squeeze_m > max_squeeze_m) {
    throw std::invalid_argument("squeeze range must satisfy 0 <= min_squeeze_m <= max_squeeze_m");
  }
  if (!std::isfinite(max_squeeze_ratio) || max_squeeze_ratio < 0.0) {
    throw std::invalid_argument("max_squeeze_ratio must be >= 0 (0 = off)");
  }
  if (max_squeeze_ratio > 0.0) {
    max_squeeze_m = std::max(min_squeeze_m, std::min(max_squeeze_m, max_squeeze_ratio * object_width_m));
  }
  if (!std::isfinite(full_opening_m) || full_opening_m <= 0.0) {
    throw std::invalid_argument("full_opening_m must be positive");
  }
  if (!std::isfinite(open_raw) || !std::isfinite(closed_raw) || open_raw >= closed_raw) {
    throw std::invalid_argument("open_raw must be below closed_raw");
  }
  const auto raw = [&](double gap) {
    return closed_raw - std::max(0.0, gap) / full_opening_m * (closed_raw - open_raw);
  };
  // Less squeeze = a wider gap = a lower raw position.
  return {raw(object_width_m - min_squeeze_m), raw(object_width_m - max_squeeze_m)};
}

bool GripperCloseCheckNode::closedWithoutTorque(const std::string& reply) {
  return reply.rfind("close: position", 0) == 0;
}

void GripperCloseCheckNode::initialize() {
  const std::string gripper = gripperForArm(blackboard(), getInput<std::string>("arm_id").value_or("r"));
  if (client_ && gripper == gripper_) return;
  gripper_ = gripper;
  auto& node = requireRosNode(blackboard());
  client_ = node.create_client<Trigger>("/" + gripper_ + "/close");
  subscription_ = node.create_subscription<std_msgs::msg::Float64>(
      "/" + gripper_ + "/position", rclcpp::QoS(10).best_effort(),
      [this](std_msgs::msg::Float64::ConstSharedPtr message) {
        std::lock_guard<std::mutex> lock(mutex_);
        position_ = message->data;
        position_at_ = Clock::now();
        have_position_ = true;
      });
}

void GripperCloseCheckNode::reset() {
  started_ = false;
  replied_ = false;
  call_.reset();
}

bt_core::NodeStatus GripperCloseCheckNode::fail(const std::string& reason) {
  setFailureReason(reason);
  recordPolicyEvent(blackboard(), "ERROR", name(), "fail", reason);
  reset();
  return bt_core::NodeStatus::FAILURE;
}

bt_core::NodeStatus GripperCloseCheckNode::tick() {
  double min_position = 0.0, max_position = 0.0, settle = 0.0, timeout = 0.0;
  bool require_torque = true;
  try {
    min_position = getInput<double>("min_position").value_or(7600.0);
    max_position = getInput<double>("max_position").value_or(8100.0);
    settle = getInput<double>("settle_sec").value_or(0.3);
    timeout = getInput<double>("timeout_sec").value_or(25.0);
    require_torque = getInput<bool>("require_torque").value_or(true);
    const bool dry_run = getInput<bool>("dry_run").value_or(true);
    const std::string width_text = getInput<std::string>("object_width_m").value_or("");
    const bool width_wired = config().port_remap.count("object_width_m") != 0;
    if (!width_text.empty() || (width_wired && !dry_run)) {
      std::tie(min_position, max_position) = windowForWidth(
          parseNumber(width_text, "object_width_m"), getInput<double>("min_squeeze_m").value_or(0.003),
          getInput<double>("max_squeeze_m").value_or(0.012), getInput<double>("full_opening_m").value_or(0.0965),
          getInput<double>("open_raw").value_or(50.0), getInput<double>("closed_raw").value_or(8500.0),
          getInput<double>("max_squeeze_ratio").value_or(0.0));
    }
    if (!std::isfinite(min_position) || !std::isfinite(max_position) || min_position > max_position) {
      throw std::invalid_argument("min_position must not exceed max_position");
    }
    if (!std::isfinite(settle) || settle < 0.0) throw std::invalid_argument("settle_sec must not be negative");
    if (!std::isfinite(timeout) || timeout <= 0.0) throw std::invalid_argument("timeout_sec must be positive");
    if (dry_run) {
      const std::string gripper = gripperForArm(blackboard(), getInput<std::string>("arm_id").value_or("r"));
      if (width_text.empty() && width_wired) {
        // Wired to an output (e.g. DetectPose6dTarget's grasp_width_m) that only a live run fills.
        recordPolicyEvent(blackboard(), "INFO", name(), "dry_run",
                          "would call /" + gripper + "/close with the window known only in a live run");
        return bt_core::NodeStatus::SUCCESS;
      }
      recordPolicyEvent(blackboard(), "INFO", name(), "dry_run",
                        "would call /" + gripper + "/close and accept a stop in [" + formatNumber(min_position) +
                            ", " + formatNumber(max_position) + "]");
      return bt_core::NodeStatus::SUCCESS;
    }
    initialize();
  } catch (const std::exception& error) {
    return fail(error.what());
  }

  const auto now = Clock::now();
  if (!started_) {
    started_ = true;
    started_at_ = now;
  }
  if (call_ && call_->done && !replied_) {
    if (!call_->success) return fail("/" + gripper_ + "/close refused: " + call_->message);
    replied_ = true;
    replied_at_ = now;
    recordPolicyEvent(blackboard(), "INFO", name(), "closed", call_->message);
    if (require_torque && closedWithoutTorque(call_->message)) {
      // SJD 2026-12-12 run 17: a 9 mm grasp read 8450 after the lift, inside its window, but the jaws had simply
      // reached the closed target with nothing between them.
      return fail("jaws closed without gripping anything (" + call_->message + ")");
    }
  }
  if (replied_ && std::chrono::duration<double>(now - replied_at_).count() >= settle) {
    double position = 0.0;
    bool fresh = false;
    {
      std::lock_guard<std::mutex> lock(mutex_);
      position = position_;
      fresh = have_position_ && position_at_ >= replied_at_;
    }
    if (fresh) {
      setOutput<std::string>("close_position", formatNumber(position));
      reset();
      if (position < min_position || position > max_position) {
        return fail("gripper stopped at " + formatNumber(position) + ", outside the grasp window [" +
                    formatNumber(min_position) + ", " + formatNumber(max_position) + "]");
      }
      recordPolicyEvent(blackboard(), "INFO", name(), "result",
                        "grasp held: gripper stopped at " + formatNumber(position));
      return bt_core::NodeStatus::SUCCESS;
    }
  }
  if (!call_ && client_->service_is_ready()) {
    auto call = std::make_shared<GripperCall>();
    client_->async_send_request(std::make_shared<Trigger::Request>(),
                                [call](rclcpp::Client<Trigger>::SharedFuture future) {
                                  const auto response = future.get();
                                  call->success = response->success;
                                  call->message = response->message;
                                  call->done = true;
                                });
    call_ = std::move(call);
    recordPolicyEvent(blackboard(), "INFO", name(), "send", "/" + gripper_ + "/close");
  }
  if (std::chrono::duration<double>(now - started_at_).count() > timeout) {
    if (!call_) return fail("/" + gripper_ + "/close is not available");
    if (!replied_) return fail("/" + gripper_ + "/close did not answer within " + formatNumber(timeout) + " s");
    return fail("no /" + gripper_ + "/position reading after the close");
  }
  return bt_core::NodeStatus::RUNNING;
}

void GripperCloseCheckNode::onHalted() { reset(); }

}  // namespace realman_bt
