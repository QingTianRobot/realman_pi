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
          response->message = success ? "close: torque" : "gripper disabled";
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
  rclcpp::shutdown();
  return 0;
}
