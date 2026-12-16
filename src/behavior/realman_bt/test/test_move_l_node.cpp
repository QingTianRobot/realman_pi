// Assert-style test: keep assert() (and the calls inside it) in Release builds.
#ifdef NDEBUG
#undef NDEBUG
#endif
#include <array>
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
#include "sensor_msgs/msg/joint_state.hpp"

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
  std::atomic<bool> hold{false};       // keep the goal running until it is cancelled
  std::atomic<bool> cancelled{false};
  std::atomic<int> accept_delay_ms{0};  // delay the goal response (a lost/late acceptance)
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

  // parseCurrentLimits: empty = guard off; six positive finite numbers; anything else throws.
  {
    assert(!realman_bt::MoveJNode::parseCurrentLimits("").has_value());
    const auto limits = realman_bt::MoveJNode::parseCurrentLimits("4000,7000,8000,6000,7500,3000");
    assert(limits.has_value() && (*limits)[2] == 8000.0);
    for (const std::string bad : {"1,2,3", "1,2,3,4,5,6,7", "1,2,3,4,5,0", "1,2,3,4,5,-1", "a,2,3,4,5,6", "1,,3,4,5,6"}) {
      bool threw = false;
      try {
        (void)realman_bt::MoveJNode::parseCurrentLimits(bad);
      } catch (const std::invalid_argument&) {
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
           {"velocity_percent", "101"}, {"timeout_sec", "0"}, {"reference_name", ""}, {"offset_z_m", "0.5"}, {"offset_tool_z_m", "-0.3"},
           {"current_limits_ma", "1,2,3"}, {"current_sustain_sec", "-1"}, {"goal_response_timeout_sec", "0"}}) {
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
  // The server lives on its own node so a delayed goal callback does not block the leaf's subscriptions.
  auto server_node = std::make_shared<rclcpp::Node>("move_l_test_server");
  auto server = rclcpp_action::create_server<Action>(
      server_node, "/r/execute_motion",
      [&state](const rclcpp_action::GoalUUID&, std::shared_ptr<const Action::Goal>) {
        const int delay = state.accept_delay_ms.load();
        if (delay > 0) std::this_thread::sleep_for(std::chrono::milliseconds(delay));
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
          if (state.hold) {
            const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(4);
            while (!goal_handle->is_canceling() && std::chrono::steady_clock::now() < deadline) {
              std::this_thread::sleep_for(std::chrono::milliseconds(5));
            }
            if (goal_handle->is_canceling()) {
              state.cancelled = true;
              result->success = false;
              result->message = "stopped";
              goal_handle->canceled(result);
              return;
            }
          }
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
  executor.add_node(server_node);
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

  // offset_tool_z_m moves the target along the pose's own tool z axis (the approach line), by its length.
  {
    realman_bt::RuntimeDiagnostics diagnostics;
    auto plain = config(ros_node.get(), &diagnostics, false);
    realman_bt::MoveLNode reference("reference_move_l", plain);
    assert(tickUntilDone(reference, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    std::array<double, 3> at{};
    {
      std::lock_guard<std::mutex> lock(state.mutex);
      for (size_t i = 0; i < 3; ++i) at[i] = state.goals.back().pose_position_m[i];
    }
    auto backed = config(ros_node.get(), &diagnostics, false);
    backed.port_values["offset_tool_z_m"] = "-0.03";
    realman_bt::MoveLNode node("approach_move_l", backed);
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    std::lock_guard<std::mutex> lock(state.mutex);
    const auto& goal = state.goals.back();
    const double qw = goal.pose_quaternion_wxyz[0], qx = goal.pose_quaternion_wxyz[1];
    const double qy = goal.pose_quaternion_wxyz[2], qz = goal.pose_quaternion_wxyz[3];
    const std::array<double, 3> tool_z{2.0 * (qx * qz + qw * qy), 2.0 * (qy * qz - qw * qx),
                                       1.0 - 2.0 * (qx * qx + qy * qy)};
    double moved = 0.0;
    for (size_t i = 0; i < 3; ++i) {
      const double delta = goal.pose_position_m[i] - at[i];
      assert(std::abs(delta - -0.03 * tool_z[i]) < 1e-9);
      moved += delta * delta;
    }
    assert(std::abs(std::sqrt(moved) - 0.03) < 1e-9);
    assert(tool_z[2] < 0.0);   // the test grasp points down, so backing off raises the target
    assert(goal.pose_position_m[2] > at[2]);
  }

  // Joint-current guard: a joint held above its limit stops the motion (goal cancelled) with an overcurrent
  // reason; currents below the limits, or a spike shorter than current_sustain_sec, leave it running.
  {
    auto publisher = ros_node->create_publisher<sensor_msgs::msg::JointState>("/r/joint_currents",
                                                                              rclcpp::SensorDataQoS());
    auto publish = [&publisher](double j3) {
      sensor_msgs::msg::JointState message;
      message.effort = {-70.0, -1448.0, j3, -239.0, 0.0, 92.0};
      publisher->publish(message);
    };
    state.hold = true;
    state.cancelled = false;
    realman_bt::RuntimeDiagnostics diagnostics;
    auto guarded = config(ros_node.get(), &diagnostics, false);
    guarded.port_values["current_limits_ma"] = "4000,7000,8000,6000,7500,3000";
    guarded.port_values["current_sustain_sec"] = "0.1";
    realman_bt::MoveLNode node("guarded_move_l", guarded);
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    auto status = bt_core::NodeStatus::RUNNING;
    int ticks = 0;
    while (status == bt_core::NodeStatus::RUNNING && std::chrono::steady_clock::now() < deadline) {
      // ~0.3 s normal, one 50 ms spike, ~0.3 s normal, then J3 held at 9000 mA (-9000 counts: absolute value).
      const int phase = ticks++;
      publish(phase < 60 ? -1441.0 : phase < 70 ? -9000.0 : phase < 130 ? -1441.0 : -9000.0);
      if (phase == 129) assert(!state.cancelled);   // the spike did not stop it
      status = node.executeTick();
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    assert(status == bt_core::NodeStatus::FAILURE);
    assert(state.cancelled);
    assert(node.failureReason().find("overcurrent") != std::string::npos);
    assert(node.failureReason().find("J3 9000 mA > 8000 mA") != std::string::npos);
    bool saw_peak = false;
    for (const auto& event : diagnostics.snapshot().events) {
      if (event.phase == "currents" && event.detail.find("peak |current| mA 70,1448,9000") != std::string::npos) {
        saw_peak = true;
      }
    }
    assert(saw_peak);
    state.hold = false;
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

  // Lost goal response (SJD 2026-12-16 run 47). The pending response goes to the cancellation drain sink.
  {
    auto joint_publisher = ros_node->create_publisher<sensor_msgs::msg::JointState>("/r/joint_states", 10);
    auto publish_joints = [&joint_publisher](double j1_degrees) {
      sensor_msgs::msg::JointState message;
      message.position = {j1_degrees * M_PI / 180.0, 0.0, 1.0 * M_PI / 180.0, 0.0, 0.0, 0.0};
      joint_publisher->publish(message);
    };
    auto move_j = [&](const std::string& name, const std::string& timeout_sec,
                      std::vector<std::shared_ptr<realman_bt::MoveJCancellationDrain>>* drains,
                      realman_bt::RuntimeDiagnostics* diagnostics) {
      bt_core::NodeConfig result;
      result.blackboard = bt_core::Blackboard::create();
      result.blackboard->set<rclcpp::Node*>(realman_bt::kRosNodeBlackboardKey, ros_node.get());
      result.blackboard->set<realman_bt::RuntimeDiagnostics*>(realman_bt::kRuntimeDiagnosticsBlackboardKey,
                                                             diagnostics);
      result.blackboard->set<realman_bt::MoveJCancellationDrainSink>(
          realman_bt::kMoveJCancellationDrainSinkBlackboardKey,
          [drains](std::shared_ptr<realman_bt::MoveJCancellationDrain> drain) { drains->push_back(drain); });
      result.port_values = {{"arm_id", "r"}, {"dry_run", "false"}, {"joint_degrees", "10,0,1,0,0,0"},
                            {"timeout_sec", timeout_sec}, {"goal_response_timeout_sec", "0.5"}};
      return std::make_unique<realman_bt::MoveJNode>(name, result);
    };
    auto run = [&](realman_bt::MoveJNode& node, double j1_degrees, std::chrono::milliseconds limit) {
      const auto deadline = std::chrono::steady_clock::now() + limit;
      auto status = bt_core::NodeStatus::RUNNING;
      while (status == bt_core::NodeStatus::RUNNING && std::chrono::steady_clock::now() < deadline) {
        publish_joints(j1_degrees);
        status = node.executeTick();
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
      }
      return status;
    };

    // Arm already at the target: SUCCESS once goal_response_timeout_sec passes, long before timeout_sec.
    {
      state.accept_delay_ms = 2500;
      std::vector<std::shared_ptr<realman_bt::MoveJCancellationDrain>> drains;
      realman_bt::RuntimeDiagnostics diagnostics;
      auto node = move_j("lost_at_target", "20", &drains, &diagnostics);
      const auto begin = std::chrono::steady_clock::now();
      assert(run(*node, 10.05, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
      assert(std::chrono::steady_clock::now() - begin < std::chrono::milliseconds(2000));
      assert(drains.size() == 1);
      bool saw_lost = false;
      for (const auto& event : diagnostics.snapshot().events) {
        if (event.detail.find("goal response lost") != std::string::npos) saw_lost = true;
      }
      assert(saw_lost);
      std::this_thread::sleep_for(std::chrono::milliseconds(3000));   // let the delayed acceptance land
    }

    // Arm elsewhere: keep waiting, then FAILURE at timeout_sec instead of waiting for the response forever.
    {
      state.accept_delay_ms = 4000;
      std::vector<std::shared_ptr<realman_bt::MoveJCancellationDrain>> drains;
      realman_bt::RuntimeDiagnostics diagnostics;
      auto node = move_j("lost_elsewhere", "1.5", &drains, &diagnostics);
      const auto begin = std::chrono::steady_clock::now();
      assert(run(*node, 30.0, std::chrono::seconds(6)) == bt_core::NodeStatus::FAILURE);
      assert(std::chrono::steady_clock::now() - begin > std::chrono::milliseconds(1400));
      assert(std::chrono::steady_clock::now() - begin < std::chrono::milliseconds(3000));
      assert(node->failureReason().find("no goal response") != std::string::npos);
      assert(drains.size() == 1);
      std::this_thread::sleep_for(std::chrono::milliseconds(4500));
    }
    state.accept_delay_ms = 0;
  }

  executor.cancel();
  spin_thread.join();
  rclcpp::shutdown();
  return 0;
}
