#undef NDEBUG
#include <cassert>
#include <atomic>
#include <chrono>
#include <memory>
#include <string>
#include <thread>

#include "rclcpp/rclcpp.hpp"
#include "rclcpp_action/rclcpp_action.hpp"
#include "realman_bt/detect_pose6d_target_node.hpp"
#include "realman_bt/move_j_node.hpp"
#include "realman_bt/runtime_snapshot.hpp"

namespace {

using Node = realman_bt::DetectPose6dTargetNode;
using Action = Node::Action;
using ServerGoalHandle = rclcpp_action::ServerGoalHandle<Action>;

struct Fixture {
  bt_core::Blackboard::Ptr blackboard = bt_core::Blackboard::create();
  realman_bt::RuntimeDiagnostics diagnostics;

  bt_core::NodeConfig config(rclcpp::Node* ros_node, bool dry_run, const std::string& timeout = "3") {
    blackboard->set<rclcpp::Node*>(realman_bt::kRosNodeBlackboardKey, ros_node);
    blackboard->set<realman_bt::RuntimeDiagnostics*>(realman_bt::kRuntimeDiagnosticsBlackboardKey, &diagnostics);
    bt_core::NodeConfig result;
    result.blackboard = blackboard;
    result.port_values = {{"arm_id", "r"}, {"object_id", ""}, {"dry_run", dry_run ? "true" : "false"},
                          {"timeout_sec", timeout}};
    result.port_remap = {{"prepare_pose", "prepare_pose"}, {"prepare_joint_degrees", "prepare_joints"},
                         {"contact_pose", "contact_pose"}, {"contact_joint_degrees", "contact_joints"},
                         {"reason", "detect_reason"}};
    return result;
  }
  std::string read(const std::string& key) { return blackboard->get<std::string>(key).value_or("<unset>"); }
};

bt_core::NodeStatus tickUntilDone(Node& node, std::chrono::milliseconds limit) {
  const auto deadline = std::chrono::steady_clock::now() + limit;
  auto status = bt_core::NodeStatus::RUNNING;
  while (status == bt_core::NodeStatus::RUNNING && std::chrono::steady_clock::now() < deadline) {
    status = node.executeTick();
    std::this_thread::sleep_for(std::chrono::milliseconds(5));
  }
  return status;
}

struct ServerState {
  std::atomic<int> mode{0};  // 0 ok, 1 no_candidate, 2 hold until canceled
  std::atomic<int> cancels{0};
  std::atomic<int> goals{0};
};

}  // namespace

int main(int argc, char** argv) {
  assert(realman_bt::formatPose({{0.1, -0.2, 0.3}}, {{1, 0, 0, 0}}) == "0.1,-0.2,0.3,1,0,0,0");
  assert(realman_bt::formatJoints({{1, 2.5, -3, 4, 5, 6}}) == "1,2.5,-3,4,5,6");

  rclcpp::init(argc, argv);
  auto ros_node = std::make_shared<rclcpp::Node>("detect_pose6d_test");
  rclcpp::executors::MultiThreadedExecutor executor;
  executor.add_node(ros_node);
  std::thread spin([&executor]() { executor.spin(); });

  // Invalid ports fail before any ROS traffic.
  for (const auto& [port, value] : std::vector<std::pair<std::string, std::string>>{
           {"arm_id", "x"}, {"timeout_sec", "0"}, {"timeout_sec", "nan"}, {"dry_run", "maybe"}}) {
    Fixture f;
    auto config = f.config(ros_node.get(), false);
    config.port_values[port] = value;
    Node node("bad", config);
    assert(node.executeTick() == bt_core::NodeStatus::FAILURE);
    assert(!node.failureReason().empty());
  }

  // Dry run: SUCCESS, outputs written empty.
  {
    Fixture f;
    Node node("dry", f.config(ros_node.get(), true));
    assert(node.executeTick() == bt_core::NodeStatus::SUCCESS);
    assert(f.read("prepare_pose").empty() && f.read("contact_joints").empty());
  }

  // No server: waits until timeout_sec, then FAILURE with vision_failed.
  {
    Fixture f;
    Node node("no_server", f.config(ros_node.get(), false, "0.5"));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(node.failureReason().find("unavailable") != std::string::npos);
    assert(f.read("detect_reason") == "vision_failed");
  }

  ServerState state;
  auto server = rclcpp_action::create_server<Action>(
      ros_node, Node::kActionName,
      [&state](const rclcpp_action::GoalUUID&, std::shared_ptr<const Action::Goal> goal) {
        assert(goal->arm_id == "r");
        ++state.goals;
        return rclcpp_action::GoalResponse::ACCEPT_AND_EXECUTE;
      },
      [&state](const std::shared_ptr<ServerGoalHandle>) {
        ++state.cancels;
        return rclcpp_action::CancelResponse::ACCEPT;
      },
      [&state](const std::shared_ptr<ServerGoalHandle> handle) {
        std::thread([&state, handle]() {
          auto result = std::make_shared<Action::Result>();
          if (state.mode == 2) {
            while (!handle->is_canceling()) std::this_thread::sleep_for(std::chrono::milliseconds(5));
            result->reason = "canceled";
            handle->canceled(result);
            return;
          }
          if (state.mode == 1) {
            result->reason = "no_candidate";
            result->message = "nothing reachable";
          } else {
            result->reason = "ok";
            result->prepare_position_m = {0.1, 0.2, 0.3};
            result->prepare_quaternion_wxyz = {1, 0, 0, 0};
            result->prepare_joint_degrees = {1, 2, 3, 4, 5, 6};
            result->contact_position_m = {0.1, 0.2, 0.25};
            result->contact_quaternion_wxyz = {0, 1, 0, 0};
            result->contact_joint_degrees = {6, 5, 4, 3, 2, 1};
          }
          handle->succeed(result);
        }).detach();
      });

  // ok: SUCCESS and every output written.
  {
    Fixture f;
    Node node("ok", f.config(ros_node.get(), false));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    assert(f.read("prepare_pose") == "0.1,0.2,0.3,1,0,0,0");
    assert(f.read("prepare_joints") == "1,2,3,4,5,6");
    assert(f.read("contact_pose") == "0.1,0.2,0.25,0,1,0,0");
    assert(f.read("contact_joints") == "6,5,4,3,2,1");
    assert(f.read("detect_reason") == "ok");
  }

  // no_candidate: FAILURE, outputs cleared even though a previous run had filled them.
  {
    Fixture f;
    f.blackboard->set<std::string>("prepare_pose", "stale");
    state.mode = 1;
    Node node("empty", f.config(ros_node.get(), false));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(f.read("prepare_pose").empty());
    assert(f.read("detect_reason") == "no_candidate");
  }

  // Timeout: the leaf cancels the goal and fails.
  {
    Fixture f;
    state.mode = 2;
    const int before = state.cancels;
    Node node("slow", f.config(ros_node.get(), false, "0.3"));
    assert(tickUntilDone(node, std::chrono::seconds(8)) == bt_core::NodeStatus::FAILURE);
    assert(node.failureReason().find("timed out") != std::string::npos);
    const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (state.cancels == before && std::chrono::steady_clock::now() < until) {
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    assert(state.cancels > before);
  }

  // Halt: cancels the running goal.
  {
    Fixture f;
    state.mode = 2;
    const int before = state.cancels;
    Node node("halted", f.config(ros_node.get(), false, "10"));
    for (int i = 0; i < 40; ++i) {
      assert(node.executeTick() == bt_core::NodeStatus::RUNNING);
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    node.halt();
    const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (state.cancels == before && std::chrono::steady_clock::now() < until) {
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    assert(state.cancels > before);
  }

  executor.cancel();
  spin.join();
  rclcpp::shutdown();
  return 0;
}
