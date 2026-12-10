// Assert-style test: keep assert() (and the calls inside it) in Release builds.
#ifdef NDEBUG
#undef NDEBUG
#endif
#include <cassert>
#include <atomic>
#include <chrono>
#include <cmath>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include "realman_bt/move_j_node.hpp"
#include "realman_bt/move_l_node.hpp"
#include "realman_bt/runtime_snapshot.hpp"
#include "rclcpp/rclcpp.hpp"
#include "rclcpp_action/rclcpp_action.hpp"

namespace {

using Action = realman_bt::MoveLNode::Action;
using ServerGoalHandle = rclcpp_action::ServerGoalHandle<Action>;

constexpr char kGraspPose[] = "-0.32235,-0.08296,-0.1464,0.02107,0.89356,-0.44608,0.04595";

bt_core::NodeConfig config(rclcpp::Node* ros_node, realman_bt::RuntimeDiagnostics* diagnostics,
                           bool dry_run) {
  bt_core::NodeConfig result;
  result.blackboard = bt_core::Blackboard::create();
  result.blackboard->set<rclcpp::Node*>(realman_bt::kRosNodeBlackboardKey, ros_node);
  result.blackboard->set<realman_bt::RuntimeDiagnostics*>(realman_bt::kRuntimeDiagnosticsBlackboardKey,
                                                         diagnostics);
  result.port_values = {
      {"arm_id", "r"}, {"dry_run", dry_run ? "true" : "false"}, {"pose", kGraspPose},
      {"velocity_percent", "5"}, {"timeout_sec", "5"},
  };
  return result;
}

bt_core::NodeStatus tickUntilDone(bt_core::TreeNode& node, std::chrono::milliseconds timeout) {
  const auto deadline = std::chrono::steady_clock::now() + timeout;
  auto status = bt_core::NodeStatus::RUNNING;
  while (std::chrono::steady_clock::now() < deadline) {
    status = node.executeTick();
    if (status != bt_core::NodeStatus::RUNNING) return status;
    std::this_thread::sleep_for(std::chrono::milliseconds(5));
  }
  return status;
}

struct ServerState {
  std::mutex mutex;
  std::vector<Action::Goal> goals;
  std::atomic<bool> fail{false};
};

}  // namespace

int main(int argc, char** argv) {
  // parsePose: seven finite numbers, unit quaternion (normalised), anything else throws.
  {
    const auto pose = realman_bt::parsePose("1,2,3,1,0,0,0");
    assert(pose[0] == 1 && pose[2] == 3 && pose[3] == 1);
    const auto almost = realman_bt::parsePose("0,0,0,0.9999,0,0,0");
    assert(std::abs(almost[3] - 1.0) < 1e-12);
    for (const std::string bad : {"", "1,2,3", "1,2,3,1,0,0,0,0", "1,2,3,2,0,0,0", "1,2,nan,1,0,0,0",
                                  "1,,3,1,0,0,0", "a,2,3,1,0,0,0"}) {
      bool threw = false;
      try {
        (void)realman_bt::parsePose(bad);
      } catch (const std::exception&) {
        threw = true;
      }
      assert(threw);
    }
  }

  rclcpp::init(argc, argv);
  auto ros_node = std::make_shared<rclcpp::Node>("move_l_test");

  // Invalid ports fail before any goal or event.
  for (const auto& [port, value] : std::vector<std::pair<std::string, std::string>>{
           {"arm_id", "x"}, {"pose", ""}, {"pose", "1,2,3"}, {"velocity_percent", "0"},
           {"velocity_percent", "101"}, {"timeout_sec", "0"}, {"reference_name", ""}, {"offset_z_m", "0.5"}}) {
    realman_bt::RuntimeDiagnostics diagnostics;
    auto bad = config(ros_node.get(), &diagnostics, false);
    bad.port_values[port] = value;
    realman_bt::MoveLNode node("bad_move_l", bad);
    assert(node.executeTick() == bt_core::NodeStatus::FAILURE);
    assert(!node.failureReason().empty());
  }

  // Dry run succeeds without a server.
  {
    realman_bt::RuntimeDiagnostics diagnostics;
    realman_bt::MoveLNode node("dry_move_l", config(ros_node.get(), &diagnostics, true));
    assert(node.executeTick() == bt_core::NodeStatus::SUCCESS);
  }

  // Dry run with the pose wired to a blackboard key that only a live detection fills: SUCCESS, nothing sent.
  // A literal empty pose still fails, and so does a wired empty pose in a live run.
  {
    realman_bt::RuntimeDiagnostics diagnostics;
    auto wired = config(ros_node.get(), &diagnostics, true);
    wired.port_values.erase("pose");
    wired.port_remap["pose"] = "grasp_pose";
    wired.blackboard->set<std::string>("grasp_pose", "");
    realman_bt::MoveLNode dry("wired_dry", wired);
    assert(dry.executeTick() == bt_core::NodeStatus::SUCCESS);

    wired.port_values["dry_run"] = "false";
    realman_bt::MoveLNode live("wired_live", wired);
    assert(live.executeTick() == bt_core::NodeStatus::FAILURE);
  }

  // MoveJ keeps the same rule for a wired joint_degrees.
  {
    realman_bt::RuntimeDiagnostics diagnostics;
    bt_core::NodeConfig move_j;
    move_j.blackboard = bt_core::Blackboard::create();
    move_j.blackboard->set<rclcpp::Node*>(realman_bt::kRosNodeBlackboardKey, ros_node.get());
    move_j.blackboard->set<std::string>("prepare_joint_degrees", "");
    move_j.port_values = {{"arm_id", "r"}, {"dry_run", "true"}};
    move_j.port_remap["joint_degrees"] = "prepare_joint_degrees";
    realman_bt::MoveJNode dry("move_j_wired_dry", move_j);
    assert(dry.executeTick() == bt_core::NodeStatus::SUCCESS);
    move_j.port_values["joint_degrees"] = "";
    move_j.port_remap.clear();
    realman_bt::MoveJNode literal("move_j_literal_empty", move_j);
    assert(literal.executeTick() == bt_core::NodeStatus::FAILURE);
  }

  ServerState state;
  auto server = rclcpp_action::create_server<Action>(
      ros_node, "/r/execute_motion",
      [](const rclcpp_action::GoalUUID&, std::shared_ptr<const Action::Goal>) {
        return rclcpp_action::GoalResponse::ACCEPT_AND_EXECUTE;
      },
      [](const std::shared_ptr<ServerGoalHandle>) { return rclcpp_action::CancelResponse::ACCEPT; },
      [&state](const std::shared_ptr<ServerGoalHandle> goal_handle) {
        std::thread([&state, goal_handle]() {
          {
            std::lock_guard<std::mutex> lock(state.mutex);
            state.goals.push_back(*goal_handle->get_goal());
          }
          auto result = std::make_shared<Action::Result>();
          result->success = !state.fail;
          result->message = state.fail ? "IK failed" : "done";
          if (state.fail) {
            goal_handle->abort(result);
          } else {
            goal_handle->succeed(result);
          }
        }).detach();
      });
  rclcpp::executors::MultiThreadedExecutor executor;
  executor.add_node(ros_node);
  std::thread spin_thread([&executor]() { executor.spin(); });

  // Live: a MOVEL goal in WORK "cell" with the pose as given.
  {
    realman_bt::RuntimeDiagnostics diagnostics;
    realman_bt::MoveLNode node("live_move_l", config(ros_node.get(), &diagnostics, false));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    std::lock_guard<std::mutex> lock(state.mutex);
    assert(state.goals.size() == 1);
    const auto& goal = state.goals.back();
    assert(goal.command == Action::Goal::MOVEL);
    assert(goal.reference_type == Action::Goal::WORK);
    assert(goal.reference_name == "cell");
    assert(goal.velocity_percent == 5);
    assert(std::abs(goal.pose_position_m[2] - -0.1464) < 1e-9);
    assert(std::abs(goal.pose_quaternion_wxyz[1] - 0.89356) < 1e-3);
  }

  // offset_z_m lifts the target along base z.
  {
    realman_bt::RuntimeDiagnostics diagnostics;
    auto lifted = config(ros_node.get(), &diagnostics, false);
    lifted.port_values["offset_z_m"] = "0.003";
    realman_bt::MoveLNode node("place_move_l", lifted);
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    std::lock_guard<std::mutex> lock(state.mutex);
    assert(std::abs(state.goals.back().pose_position_m[2] - (-0.1464 + 0.003)) < 1e-9);
  }

  // A failed motion is FAILURE with the server's message and a MoveL label.
  {
    state.fail = true;
    realman_bt::RuntimeDiagnostics diagnostics;
    realman_bt::MoveLNode node("failing_move_l", config(ros_node.get(), &diagnostics, false));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(node.failureReason().find("IK failed") != std::string::npos);
    bool saw_movel = false;
    for (const auto& event : diagnostics.snapshot().events) {
      if (event.detail.find("MoveL goal sent") != std::string::npos) saw_movel = true;
    }
    assert(saw_movel);
    state.fail = false;
  }

  executor.cancel();
  spin_thread.join();
  rclcpp::shutdown();
  return 0;
}
