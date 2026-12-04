#pragma once

#include <array>
#include <atomic>
#include <chrono>
#include <future>
#include <memory>
#include <string>

#include "bt_core/leaf_node.hpp"
#include "rclcpp/rclcpp.hpp"
#include "rclcpp_action/rclcpp_action.hpp"
#include "realman_msgs/action/detect_suction_target.hpp"

namespace realman_bt {

// "x,y,z,qw,qx,qy,qz" (metres, quaternion w first), the format MoveL-style leaves will read.
std::string formatPose(const std::array<double, 3>& position, const std::array<double, 4>& quaternion_wxyz);
// "a,b,c,d,e,f" in degrees, the format MoveJ's joint_degrees port parses.
std::string formatJoints(const std::array<double, 6>& joints);

// Runs one 6D pose detection through /pose6d_perception/detect_suction_target and writes the
// selected suction target to the blackboard. Nothing moves.
//
// SUCCESS: reason=ok; all pose/joint outputs are written.
// FAILURE with reason no_object / no_candidate: the scene has nothing to pick (normal end of a loop).
// FAILURE otherwise: server missing/timeout, vision, calibration, tool or IK problems; the reason and
//   message also go to policy_failure_reason.
// Outputs are cleared at the start of every run, so a failure never leaves an old target behind.
// Halt cancels the goal and does not wait for its result.
// dry_run=true validates the ports, sends nothing and succeeds with empty outputs.
class DetectPose6dTargetNode final : public bt_core::ActionNode {
 public:
  using bt_core::ActionNode::ActionNode;
  using Action = realman_msgs::action::DetectSuctionTarget;
  using Client = rclcpp_action::Client<Action>;
  using GoalHandle = Client::GoalHandle;
  static constexpr const char* kActionName = "/pose6d_perception/detect_suction_target";
  // Extra time after timeout_sec for the server to deliver its own timeout result.
  static constexpr double kResultGraceSec = 2.0;

  static bt_core::PortsList providedPorts();
  bt_core::NodeStatus tick() override;
  void onHalted() override;

 private:
  bt_core::NodeStatus start();
  bt_core::NodeStatus poll();
  bt_core::NodeStatus fail(const std::string& reason);
  void writeOutputs(const std::string& prepare_pose, const std::string& prepare_joints,
                    const std::string& contact_pose, const std::string& contact_joints);
  void cancelGoal();
  void reset();

  rclcpp::Node* ros_node_{nullptr};
  Client::SharedPtr client_;
  Action::Goal goal_;
  bool started_{false};
  bool sent_{false};
  std::shared_future<GoalHandle::SharedPtr> goal_future_;
  GoalHandle::SharedPtr goal_handle_;
  std::shared_future<GoalHandle::WrappedResult> result_future_;
  std::chrono::steady_clock::time_point deadline_{};
  // Throttle: time of the most recent async_send_goal call (zero before first send).
  std::chrono::steady_clock::time_point last_send_time_{};
  // Abandoned-goal cancellation: set to true in cancelGoal() when the goal response is still
  // pending, so the goal_response_callback can call async_cancel_goal on the accepted handle.
  // A new shared_ptr is created on every reset() so that in-flight callbacks never capture `this`.
  std::shared_ptr<std::atomic<bool>> abandoned_{std::make_shared<std::atomic<bool>>(false)};
};

}  // namespace realman_bt
