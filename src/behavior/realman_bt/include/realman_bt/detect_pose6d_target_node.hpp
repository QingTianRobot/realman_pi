#pragma once

#include <array>
#include <atomic>
#include <chrono>
#include <future>
#include <memory>
#include <string>
#include <vector>

#include "bt_core/leaf_node.hpp"
#include "rclcpp/rclcpp.hpp"
#include "rclcpp_action/rclcpp_action.hpp"
#include "realman_msgs/action/detect_grasp_target.hpp"

namespace realman_bt {

// "x,y,z,qw,qx,qy,qz" (metres, quaternion w first), the format MoveL-style leaves will read.
std::string formatPose(const std::array<double, 3>& position, const std::array<double, 4>& quaternion_wxyz);
// "a,b,c,d,e,f" in degrees, the format MoveJ's joint_degrees port parses.
std::string formatJoints(const std::array<double, 6>& joints);

// "x,y,z;x,y,z" (metres, base frame) -> flat x,y,z list for DetectGraspTarget.avoid_positions_m. Empty -> empty.
// Throws std::invalid_argument on anything else (a triple without 3 finite numbers).
std::vector<double> parseAvoidPositions(const std::string& text);

// "a,b,c,d,e,f" (deg) -> 6 values; empty/blank -> {}; anything else throws std::invalid_argument.
std::vector<double> parseJointDegreesList(const std::string& text);

// Runs one 6D pose detection through /pose6d_perception/detect_grasp_target and writes the
// selected gripper grasp target to the blackboard. Nothing moves.
//
// SUCCESS: reason=ok; all pose/joint outputs are written. The intended motion is MoveJ transit_joint_degrees,
//   MoveJ prepare_joint_degrees, MoveL grasp_pose: pose6d checked that path against the other arms.
// FAILURE with reason motion_unchecked: the server returned a target without that check (motion_plan off)
//   and require_motion_check is true (default); no outputs are written.
// FAILURE with reason no_object / no_candidate: the scene has nothing to pick (normal end of a loop).
//   When plan_nudge=true and a checked nudge plan is returned, the nudge_* output ports are written.
// FAILURE otherwise: server missing/timeout, vision, calibration, tool or IK problems; the reason and
//   message also go to policy_failure_reason. The fault output port is set true (never cleared).
// Outputs are cleared at the start of every run (fault is never cleared).
// Halt cancels the goal and does not wait for its result.
// dry_run=true validates the ports, sends nothing and succeeds (objects_seen=true, nudge_available=false).
// avoid_positions ("x,y,z;..." in base) makes pose6d skip objects near those points; object_position is the selected
// object's origin in base, which RememberAvoidPosition appends to that list after a failed grasp.
// screening_profiles: comma list of profiles (from pose6d_perception.yaml) tried in order; empty = configured order.
// last_nudge_direction_: the direction of the last plan the tree executed (nudge_executed=true at the next start,
// or every returned plan when nudge_executed is not remapped); sent as previous_nudge_direction in each goal.
class DetectPose6dTargetNode final : public bt_core::ActionNode {
 public:
  using bt_core::ActionNode::ActionNode;
  using Action = realman_msgs::action::DetectGraspTarget;
  using Client = rclcpp_action::Client<Action>;
  using GoalHandle = Client::GoalHandle;
  static constexpr const char* kActionName = "/pose6d_perception/detect_grasp_target";
  // Extra time after timeout_sec for the server to deliver its own timeout result.
  static constexpr double kResultGraceSec = 2.0;
  // Each send carries the time left (deadline - now - grace), never less than this.
  static constexpr double kMinimumGoalTimeoutSec = 0.1;

  static bt_core::PortsList providedPorts();
  bt_core::NodeStatus tick() override;
  void onHalted() override;

 private:
  bt_core::NodeStatus start();
  bt_core::NodeStatus poll();
  bt_core::NodeStatus fail(const std::string& reason);
  // Cancel the current goal; resend it with a fresh budget while transient retries are left, else fail.
  bt_core::NodeStatus retryOrFail(const std::string& reason);
  void markCaptured();
  void writeOutputs(const std::string& prepare_pose, const std::string& prepare_joints,
                    const std::string& grasp_pose, const std::string& grasp_joints,
                    const std::string& grasp_width, const std::string& transit_pose = "",
                    const std::string& transit_joints = "", const std::string& arm_clearance = "",
                    const std::string& required_opening = "");
  void cancelGoal();
  void reset();

  rclcpp::Node* ros_node_{nullptr};
  Client::SharedPtr client_;
  Action::Goal goal_;
  bool require_motion_check_{true};
  bool require_drop_pose_{false};
  double timeout_sec_{0.0};  // timeout_sec port value of the current run
  int retries_left_{0};                  // transient resends left in the current run
  double goal_response_timeout_sec_{5.0};
  // Direction of the last nudge plan the tree executed; sent as previous_nudge_direction in every goal so
  // the server picks a different direction.
  std::vector<double> last_nudge_direction_;
  // Direction of the plan the last run returned; becomes last_nudge_direction_ at the next start only if the
  // tree reports it executed that plan (nudge_executed).
  std::vector<double> pending_nudge_direction_;
  // Set by the feedback callback (executor thread) once pose6d reports a stage after "capture"; one per run, so a
  // transient resend keeps it.
  std::shared_ptr<std::atomic<bool>> captured_state_{std::make_shared<std::atomic<bool>>(false)};
  bool started_{false};
  bool sent_{false};
  std::shared_future<GoalHandle::SharedPtr> goal_future_;
  GoalHandle::SharedPtr goal_handle_;
  std::shared_future<GoalHandle::WrappedResult> result_future_;
  std::chrono::steady_clock::time_point deadline_{};
  // Throttle: time of the most recent async_send_goal call (zero before first send).
  std::chrono::steady_clock::time_point last_send_time_{};
  // Shared state for abandoned-goal cancellation.  One instance per send; a new instance is
  // created by reset() so an in-flight callback from a previous send never observes the state
  // of a later send, and no raw pointer to `this` is ever captured by the callback.
  //
  // abandoned  – set by cancelGoal() before the goal_handle_ has been fetched from the
  //              shared_future.  The goal_response_callback checks this and sends the cancel
  //              when the server's accept arrives.
  // cancel_sent – guards against a double cancel: set atomically by whoever (cancelGoal or the
  //              callback) first decides to cancel; the other path skips.
  struct AbandonedGoalState {
    std::atomic<bool> abandoned{false};
    std::atomic<bool> cancel_sent{false};
  };
  std::shared_ptr<AbandonedGoalState> cancel_state_{std::make_shared<AbandonedGoalState>()};
};

// Appends position ("x,y,z") to the "x,y,z;x,y,z" list on the blackboard key behind the list port, so the next
// DetectPose6dTarget (avoid_positions="{same key}") skips that object. A missing key counts as an empty list.
// An empty position (dry run: detection wrote none) changes nothing and succeeds; a malformed one fails.
class RememberAvoidPositionNode final : public bt_core::ActionNode {
 public:
  using bt_core::ActionNode::ActionNode;
  static bt_core::PortsList providedPorts();
  bt_core::NodeStatus tick() override;
};

}  // namespace realman_bt
