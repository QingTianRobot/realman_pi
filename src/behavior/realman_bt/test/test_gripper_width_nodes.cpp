// A Release build defines NDEBUG, which would turn every assert below into a no-op.
#ifdef NDEBUG
#undef NDEBUG
#endif

#include <cassert>
#include <chrono>
#include <cmath>
#include <memory>
#include <string>
#include <thread>
#include <tuple>
#include <array>
#include <unordered_map>

#include "gripper_ros2_msgs/srv/gripper_percentage.hpp"
#include "rclcpp/rclcpp.hpp"
#include "realman_bt/gripper_width_nodes.hpp"
#include "realman_bt/policy_task_blackboard.hpp"
#include "realman_bt/policy_task_config.hpp"
#include "std_msgs/msg/float64.hpp"
#include "std_srvs/srv/trigger.hpp"

namespace {

using namespace std::chrono_literals;
using bt_core::NodeStatus;
using realman_bt::GripperCloseCheckNode;
using realman_bt::GripperOpenToNode;
using realman_bt::PolicyTaskConfig;
using Percentage = gripper_ros2_msgs::srv::GripperPercentage;
using Trigger = std_srvs::srv::Trigger;

// A stand-in for gripper_manager: /gripper_right/{percentage,close} and the position topic.
struct FakeGripper {
  FakeGripper() {
    node = std::make_shared<rclcpp::Node>("fake_gripper_width");
    executor.add_node(node);
    publisher = node->create_publisher<std_msgs::msg::Float64>("/gripper_right/position", 10);
  }
  void serve(bool success = true) {
    percentage_service = node->create_service<Percentage>(
        "/gripper_right/percentage",
        [this, success](const Percentage::Request::SharedPtr request, Percentage::Response::SharedPtr response) {
          ++percentage_calls;
          last_percentage = request->percentage;
          response->success = success;
          response->message = success ? "moved" : "gripper disabled";
        });
    close_service = node->create_service<Trigger>(
        "/gripper_right/close",
        [this, success](const Trigger::Request::SharedPtr, Trigger::Response::SharedPtr response) {
          ++close_calls;
          position = close_stop;
          response->success = success;
          response->message = success ? close_reply : "gripper disabled";
        });
  }
  void spin() {
    if (publishing) {
      std_msgs::msg::Float64 message;
      message.data = position;
      publisher->publish(message);
    }
    executor.spin_some();
  }

  std::shared_ptr<rclcpp::Node> node;
  rclcpp::executors::SingleThreadedExecutor executor;
  rclcpp::Publisher<std_msgs::msg::Float64>::SharedPtr publisher;
  rclcpp::Service<Percentage>::SharedPtr percentage_service;
  rclcpp::Service<Trigger>::SharedPtr close_service;
  double position{6400.0};
  double close_stop{7876.0};
  std::string close_reply{"close: torque (pos_fb=7876)"};
  bool publishing{true};
  int percentage_calls{0};
  int close_calls{0};
  float last_percentage{-1.0f};
};

template <class Node>
struct Fixture {
  explicit Fixture(std::unordered_map<std::string, std::string> ports) {
    bt_core::NodeConfig node_config;
    node_config.blackboard = bt_core::Blackboard::create();
    blackboard = node_config.blackboard;
    blackboard->set<const PolicyTaskConfig*>(realman_bt::kPolicyTaskConfigBlackboardKey, &config);
    blackboard->set<rclcpp::Node*>(realman_bt::kRosNodeBlackboardKey, gripper.node.get());
    node_config.port_values = std::move(ports);
    node = std::make_unique<Node>("node_under_test", node_config);
  }
  NodeStatus run(std::chrono::milliseconds limit) {
    const auto deadline = std::chrono::steady_clock::now() + limit;
    NodeStatus status = NodeStatus::IDLE;
    while (std::chrono::steady_clock::now() < deadline) {
      gripper.spin();
      status = node->executeTick();
      if (status != NodeStatus::RUNNING) return status;
      std::this_thread::sleep_for(5ms);
    }
    return status;
  }

  PolicyTaskConfig config;
  FakeGripper gripper;
  bt_core::Blackboard::Ptr blackboard;
  std::unique_ptr<Node> node;
};

void testPercentageIsTheOpeningOverTheFullOpeningClamped() {
  assert(std::abs(GripperOpenToNode::percentageFor(0.024, 0.096) - 0.25) < 1e-12);
  assert(GripperOpenToNode::percentageFor(0.2, 0.0965) == 1.0);
  for (const double bad : {0.0, -0.01, std::nan("")}) {
    bool threw = false;
    try {
      (void)GripperOpenToNode::percentageFor(bad, 0.0965);
    } catch (const std::invalid_argument&) {
      threw = true;
    }
    assert(threw);
  }
}

void testOpenToSendsThePercentageOnce() {
  Fixture<GripperOpenToNode> f({{"arm_id", "r"}, {"dry_run", "false"}, {"opening_m", "0.024"},
                                {"full_opening_m", "0.096"}, {"timeout_sec", "2"}});
  f.gripper.serve();
  assert(f.run(3s) == NodeStatus::SUCCESS);
  assert(f.gripper.percentage_calls == 1);
  assert(std::abs(f.gripper.last_percentage - 0.25f) < 1e-6);
}

void testOpenToFailsOnARefusalOrAMissingService() {
  {
    Fixture<GripperOpenToNode> f({{"arm_id", "r"}, {"dry_run", "false"}, {"opening_m", "0.03"}, {"timeout_sec", "2"}});
    f.gripper.serve(false);
    assert(f.run(3s) == NodeStatus::FAILURE);
    assert(f.node->failureReason().find("gripper disabled") != std::string::npos);
  }
  {
    Fixture<GripperOpenToNode> f({{"arm_id", "r"}, {"dry_run", "false"}, {"opening_m", "0.03"}, {"timeout_sec", "0.3"}});
    assert(f.run(3s) == NodeStatus::FAILURE);
    assert(f.node->failureReason().find("not available") != std::string::npos);
  }
}

void testOpenToRejectsBadPorts() {
  for (const std::string opening : {"", "abc", "0", "-0.01"}) {
    Fixture<GripperOpenToNode> f({{"arm_id", "r"}, {"dry_run", "true"}, {"opening_m", opening}});
    assert(f.run(1s) == NodeStatus::FAILURE);
  }
  Fixture<GripperOpenToNode> f({{"arm_id", "x"}, {"dry_run", "true"}, {"opening_m", "0.02"}});
  assert(f.run(1s) == NodeStatus::FAILURE);
}

void testOpenToDryRunToleratesAnOpeningOnlyALiveDetectionFills() {
  bt_core::NodeConfig node_config;
  PolicyTaskConfig config;
  FakeGripper gripper;
  gripper.serve();
  node_config.blackboard = bt_core::Blackboard::create();
  node_config.blackboard->set<const PolicyTaskConfig*>(realman_bt::kPolicyTaskConfigBlackboardKey, &config);
  node_config.blackboard->set<rclcpp::Node*>(realman_bt::kRosNodeBlackboardKey, gripper.node.get());
  node_config.blackboard->set<std::string>("required_opening_m", "");
  node_config.port_values = {{"arm_id", "r"}, {"dry_run", "true"}};
  node_config.port_remap["opening_m"] = "required_opening_m";
  GripperOpenToNode dry("dry_open", node_config);
  assert(dry.executeTick() == NodeStatus::SUCCESS);
  assert(gripper.percentage_calls == 0);
}

Fixture<GripperCloseCheckNode>* closeFixture(const std::string& timeout = "2") {
  return new Fixture<GripperCloseCheckNode>({{"arm_id", "r"}, {"dry_run", "false"}, {"min_position", "7600"},
                                             {"max_position", "8100"}, {"settle_sec", "0.05"},
                                             {"timeout_sec", timeout}});
}

void testCloseCheckSucceedsInsideTheWindowAndWritesThePosition() {
  std::unique_ptr<Fixture<GripperCloseCheckNode>> f(closeFixture());
  f->gripper.serve();
  assert(f->run(3s) == NodeStatus::SUCCESS);
  assert(f->gripper.close_calls == 1);
  assert(f->blackboard->get<std::string>("close_position").value_or("") == "7876");
}

void testCloseCheckFailsOnAnEmptyCloseAndOnAnEarlyStop() {
  for (const double stop : {8519.0, 6743.0}) {
    std::unique_ptr<Fixture<GripperCloseCheckNode>> f(closeFixture());
    f->gripper.serve();
    f->gripper.close_stop = stop;
    assert(f->run(3s) == NodeStatus::FAILURE);
    assert(f->node->failureReason().find("outside the grasp window") != std::string::npos);
    assert(f->gripper.close_calls == 1);
  }
}

void testCloseCheckIgnoresReadingsFromBeforeTheClose() {
  // Only the pre-close reading ever arrives: no fresh reading, so it times out instead of judging 6400.
  std::unique_ptr<Fixture<GripperCloseCheckNode>> f(closeFixture("0.5"));
  f->gripper.serve();
  f->gripper.spin();
  f->gripper.publishing = false;
  assert(f->run(3s) == NodeStatus::FAILURE);
  assert(f->node->failureReason().find("no /gripper_right/position reading") != std::string::npos);
}

void testCloseCheckFailsOnARefusedClose() {
  std::unique_ptr<Fixture<GripperCloseCheckNode>> f(closeFixture());
  f->gripper.serve(false);
  assert(f->run(3s) == NodeStatus::FAILURE);
  assert(f->node->failureReason().find("refused") != std::string::npos);
}

void testCloseCheckDryRunTouchesNothing() {
  Fixture<GripperCloseCheckNode> f({{"arm_id", "r"}, {"dry_run", "true"}});
  f.gripper.serve();
  assert(f.run(1s) == NodeStatus::SUCCESS);
  assert(f.gripper.close_calls == 0);
}

void testCloseCheckRejectsAnInvertedWindow() {
  Fixture<GripperCloseCheckNode> f({{"arm_id", "r"}, {"dry_run", "true"}, {"min_position", "8100"},
                                    {"max_position", "7600"}});
  assert(f.run(1s) == NodeStatus::FAILURE);
}

void testWindowForWidthFollowsTheDriverOpeningMap() {
  // 14 mm neck, 3..12 mm squeeze: gap 11..2 mm -> raw 8500 - gap / 0.0965 * 8450.
  const auto neck = GripperCloseCheckNode::windowForWidth(0.014, 0.003, 0.012, 0.0965, 50.0, 8500.0);
  assert(std::abs(neck.first - (8500.0 - 0.011 / 0.0965 * 8450.0)) < 1e-6);
  assert(std::abs(neck.second - (8500.0 - 0.002 / 0.0965 * 8450.0)) < 1e-6);
  // The 2026-12-10 good neck grasps (7700-7950) are inside; 2026-12-11's tip-touched stops (7215, 7241), an empty
  // close (8519) and an early corner stop (6743) are not.
  for (const double good : {7700.0, 7950.0}) assert(good >= neck.first && good <= neck.second);
  for (const double bad : {7215.0, 7241.0, 8519.0, 6743.0}) assert(bad < neck.first || bad > neck.second);
  // 40 mm body: the 2026-12-11 stop at 5842 (9.6 mm squeeze) counts.
  const auto body = GripperCloseCheckNode::windowForWidth(0.040, 0.003, 0.012, 0.0965, 50.0, 8500.0);
  assert(5842.0 >= body.first && 5842.0 <= body.second);
  // A gap below zero is a fully closed jaw.
  assert(GripperCloseCheckNode::windowForWidth(0.005, 0.003, 0.012, 0.0965, 50.0, 8500.0).second == 8500.0);
  for (const auto& bad : {std::array<double, 3>{0.0, 0.003, 0.012}, std::array<double, 3>{0.014, 0.012, 0.003},
                          std::array<double, 3>{0.014, -0.001, 0.012}}) {
    bool threw = false;
    try {
      (void)GripperCloseCheckNode::windowForWidth(bad[0], bad[1], bad[2], 0.0965, 50.0, 8500.0);
    } catch (const std::invalid_argument&) {
      threw = true;
    }
    assert(threw);
  }
}

void testCloseCheckJudgesAgainstTheObjectWidthWindow() {
  for (const auto& [width, stop, expected] :
       {std::tuple<std::string, double, NodeStatus>{"0.014", 7876.0, NodeStatus::SUCCESS},
        std::tuple<std::string, double, NodeStatus>{"0.014", 7215.0, NodeStatus::FAILURE},
        std::tuple<std::string, double, NodeStatus>{"0.040", 5842.0, NodeStatus::SUCCESS},
        std::tuple<std::string, double, NodeStatus>{"0.040", 7876.0, NodeStatus::FAILURE}}) {
    // min/max_position stay at the 14 mm neck values: the width window replaces them.
    Fixture<GripperCloseCheckNode> f({{"arm_id", "r"}, {"dry_run", "false"}, {"object_width_m", width},
                                      {"settle_sec", "0.05"}, {"timeout_sec", "2"}});
    f.gripper.serve();
    f.gripper.close_stop = stop;
    assert(f.run(3s) == expected);
    if (expected == NodeStatus::FAILURE) {
      assert(f.node->failureReason().find("outside the grasp window") != std::string::npos);
    }
  }
}

void testCloseCheckFailsWhenTheJawsCloseWithoutTorque() {
  // SJD 2026-12-12 run 17: still_held read 8450 (inside the 9 mm window) after a "position" stop: empty jaws.
  for (const auto& [reply, require, expected] :
       {std::tuple<std::string, std::string, NodeStatus>{"close: position (pos_fb=8030)", "true", NodeStatus::FAILURE},
        std::tuple<std::string, std::string, NodeStatus>{"close: torque (pos_fb=8030)", "true", NodeStatus::SUCCESS},
        std::tuple<std::string, std::string, NodeStatus>{"close: position (pos_fb=8030)", "false",
                                                         NodeStatus::SUCCESS}}) {
    Fixture<GripperCloseCheckNode> f({{"arm_id", "r"}, {"dry_run", "false"}, {"object_width_m", "0.009"},
                                      {"max_squeeze_ratio", "0.75"}, {"require_torque", require},
                                      {"settle_sec", "0.05"}, {"timeout_sec", "2"}});
    f.gripper.serve();
    f.gripper.close_stop = 8030.0;                     // inside the 9 mm window either way
    f.gripper.close_reply = reply;
    assert(f.run(3s) == expected);
    if (expected == NodeStatus::FAILURE) {
      assert(f.node->failureReason().find("without gripping") != std::string::npos);
    }
  }
  assert(GripperCloseCheckNode::closedWithoutTorque("close: position (pos_fb=8502)"));
  assert(!GripperCloseCheckNode::closedWithoutTorque("close: torque (pos_fb=7987)"));
  assert(!GripperCloseCheckNode::closedWithoutTorque("close: timeout (pos_fb=100)"));
}

void testSqueezeRatioCapsAThinGraspsWindow() {
  // SJD 2026-12-12, 9 mm base-face grasps: held at 7979, 7996, 8244; dropped on the lift after 8399, 8416.
  const auto thin = GripperCloseCheckNode::windowForWidth(0.009, 0.003, 0.012, 0.0965, 50.0, 8500.0, 0.75);
  for (const double held : {7979.0, 7996.0, 8244.0}) assert(held >= thin.first && held <= thin.second);
  for (const double pinched : {8399.0, 8416.0}) assert(pinched > thin.second);
  // The 14 mm neck's good stops (7700-7950) stay inside; the 40 mm window does not change (12 mm < 30 mm).
  const auto neck = GripperCloseCheckNode::windowForWidth(0.014, 0.003, 0.012, 0.0965, 50.0, 8500.0, 0.75);
  for (const double good : {7700.0, 7950.0}) assert(good >= neck.first && good <= neck.second);
  const auto body = GripperCloseCheckNode::windowForWidth(0.040, 0.003, 0.012, 0.0965, 50.0, 8500.0, 0.75);
  const auto body_off = GripperCloseCheckNode::windowForWidth(0.040, 0.003, 0.012, 0.0965, 50.0, 8500.0);
  assert(body == body_off);
  bool threw = false;
  try {
    (void)GripperCloseCheckNode::windowForWidth(0.009, 0.003, 0.012, 0.0965, 50.0, 8500.0, -0.1);
  } catch (const std::invalid_argument&) {
    threw = true;
  }
  assert(threw);
  // still_held runs without the ratio: torque stops after the lift re-close (SJD 2026-12-14: neck 8244,
  // 9 mm disk 8347) pass, while a fully closed 8450 on a 14 mm neck stays out.
  const auto neck_held = GripperCloseCheckNode::windowForWidth(0.014, 0.003, 0.012, 0.0965, 50.0, 8500.0);
  assert(8244.0 <= neck_held.second && 8450.0 > neck_held.second);
  const auto thin_held = GripperCloseCheckNode::windowForWidth(0.009, 0.003, 0.012, 0.0965, 50.0, 8500.0);
  assert(8347.0 <= thin_held.second);
}

void testCloseCheckDryRunToleratesAWidthOnlyALiveDetectionFills() {
  bt_core::NodeConfig node_config;
  PolicyTaskConfig config;
  FakeGripper gripper;
  gripper.serve();
  node_config.blackboard = bt_core::Blackboard::create();
  node_config.blackboard->set<const PolicyTaskConfig*>(realman_bt::kPolicyTaskConfigBlackboardKey, &config);
  node_config.blackboard->set<rclcpp::Node*>(realman_bt::kRosNodeBlackboardKey, gripper.node.get());
  node_config.blackboard->set<std::string>("grasp_width_m", "");
  node_config.port_values = {{"arm_id", "r"}, {"dry_run", "true"}};
  node_config.port_remap["object_width_m"] = "grasp_width_m";
  GripperCloseCheckNode dry("dry_close", node_config);
  assert(dry.executeTick() == NodeStatus::SUCCESS);
  assert(gripper.close_calls == 0);
}

}  // namespace

int main(int argc, char** argv) {
  rclcpp::init(argc, argv);
  testPercentageIsTheOpeningOverTheFullOpeningClamped();
  testOpenToSendsThePercentageOnce();
  testOpenToFailsOnARefusalOrAMissingService();
  testOpenToRejectsBadPorts();
  testOpenToDryRunToleratesAnOpeningOnlyALiveDetectionFills();
  testCloseCheckSucceedsInsideTheWindowAndWritesThePosition();
  testCloseCheckFailsOnAnEmptyCloseAndOnAnEarlyStop();
  testCloseCheckIgnoresReadingsFromBeforeTheClose();
  testCloseCheckFailsOnARefusedClose();
  testCloseCheckDryRunTouchesNothing();
  testCloseCheckRejectsAnInvertedWindow();
  testWindowForWidthFollowsTheDriverOpeningMap();
  testCloseCheckJudgesAgainstTheObjectWidthWindow();
  testCloseCheckDryRunToleratesAWidthOnlyALiveDetectionFills();
  testCloseCheckFailsWhenTheJawsCloseWithoutTorque();
  testSqueezeRatioCapsAThinGraspsWindow();
  rclcpp::shutdown();
  return 0;
}
