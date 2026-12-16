#pragma once

#include <chrono>
#include <memory>
#include <mutex>
#include <string>
#include <utility>

#include "bt_core/leaf_node.hpp"
#include "gripper_ros2_msgs/srv/gripper_percentage.hpp"
#include "rclcpp/rclcpp.hpp"
#include "std_msgs/msg/float64.hpp"
#include "std_srvs/srv/trigger.hpp"

namespace realman_bt {

// Result of one asynchronous gripper service call. The callback may land after a halt; the node drops its
// pointer on reset, so a late reply never leaks into the next run.
struct GripperCall {
  bool done{false};
  bool success{false};
  std::string message;
};

// Opens the arm's gripper to a width instead of all the way, e.g. to DetectPose6dTarget's required_opening_m
// so the jaws clear the object but not its neighbours in a pile.
//
// Calls /<gripper>/percentage once with percentage = opening_m / full_opening_m clamped to [0, 1] (1 = open) and
// returns SUCCESS when the service reports the move done. The gripper manager answers only after the jaws stop, so
// no position check is needed. A missing service, a refused move or a timeout is FAILURE with a failure reason.
// dry_run=true only records the percentage it would send.
class GripperOpenToNode final : public bt_core::ActionNode {
 public:
  using bt_core::ActionNode::ActionNode;
  using Percentage = gripper_ros2_msgs::srv::GripperPercentage;

  static bt_core::PortsList providedPorts();
  bt_core::NodeStatus tick() override;
  void onHalted() override;

  // opening_m / full_opening_m clamped to [0, 1]; throws std::invalid_argument on a non-finite or non-positive input.
  static double percentageFor(double opening_m, double full_opening_m);

 private:
  bt_core::NodeStatus fail(const std::string& reason);
  void reset();

  rclcpp::Client<Percentage>::SharedPtr client_;
  std::string gripper_;
  std::shared_ptr<GripperCall> call_;
  std::chrono::steady_clock::time_point started_at_{};
  bool started_{false};
};

// Closes the gripper and judges the grasp from where the jaws stopped. /grasp_check alone is not enough: an early
// torque stop on a corner reads as grasped. On SJD (2026-12-10, 14 mm plug neck) good closes stopped at raw
// 7700-7950, an empty close goes to ~8500 and an early stop on a corner at ~6700.
//
// Calls /<gripper>/close once, then reads /<gripper>/position for settle_sec after the reply and takes the last
// fresh reading. SUCCESS if it is within [min_position, max_position]; otherwise FAILURE with the reading in the
// failure reason. The reading is written to close_position either way. dry_run=true touches nothing.
class GripperCloseCheckNode final : public bt_core::ActionNode {
 public:
  using bt_core::ActionNode::ActionNode;
  using Trigger = std_srvs::srv::Trigger;

  static bt_core::PortsList providedPorts();
  bt_core::NodeStatus tick() override;
  void onHalted() override;

  // Raw stop window {min, max} for an object object_width_m wide: the jaw gap after the soft pads squeeze it by
  // min_squeeze_m .. max_squeeze_m, converted the way the gripper driver maps an opening to a raw position
  // (raw = closed_raw - gap / full_opening_m * (closed_raw - open_raw)); a gap below 0 counts as 0. With
  // max_squeeze_ratio > 0 the squeeze is also capped at that fraction of the width, so a thin grasp that closes
  // nearly flat (pinching an edge) is not counted as held.
  static std::pair<double, double> windowForWidth(double object_width_m, double min_squeeze_m, double max_squeeze_m,
                                                  double full_opening_m, double open_raw, double closed_raw,
                                                  double max_squeeze_ratio = 0.0);
  // True when the /close reply says the jaws reached their closed target without the torque stop (nothing between
  // them), e.g. "close: position (pos_fb=8450)" from gripper_manager.
  static bool closedWithoutTorque(const std::string& reply);

 private:
  using Clock = std::chrono::steady_clock;

  void initialize();
  bt_core::NodeStatus fail(const std::string& reason);
  void reset();

  rclcpp::Client<Trigger>::SharedPtr client_;
  rclcpp::Subscription<std_msgs::msg::Float64>::SharedPtr subscription_;
  std::string gripper_;
  std::shared_ptr<GripperCall> call_;
  Clock::time_point started_at_{};
  Clock::time_point replied_at_{};
  bool started_{false};
  bool replied_{false};

  std::mutex mutex_;
  double position_{0.0};
  Clock::time_point position_at_{};
  bool have_position_{false};
};

}  // namespace realman_bt
