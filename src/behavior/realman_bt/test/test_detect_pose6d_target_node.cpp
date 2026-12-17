#undef NDEBUG
#include <cassert>
#include <atomic>
#include <chrono>
#include <memory>
#include <string>
#include <stdexcept>
#include <thread>
#include <vector>

#include "rclcpp/rclcpp.hpp"
#include "rclcpp_action/rclcpp_action.hpp"
#include "realman_bt/detect_pose6d_target_node.hpp"
#include "realman_bt/move_j_node.hpp"
#include "realman_bt/policy_task_config.hpp"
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
                         {"grasp_pose", "grasp_pose"}, {"grasp_joint_degrees", "grasp_joints"},
                         {"grasp_width_m", "grasp_width"}, {"reason", "detect_reason"},
                         {"required_opening_m", "required_opening"},
                         {"transit_pose", "transit_pose"}, {"transit_joint_degrees", "transit_joints"},
                         {"arm_clearance_m", "arm_clearance"}, {"object_position", "object_position"},
                         {"screening_profile", "screening_profile"},
                         {"objects_seen", "objects_seen"},
                         {"nudge_available", "nudge_available"},
                         {"nudge_transit_joint_degrees", "nudge_transit"},
                         {"nudge_above_joint_degrees", "nudge_above"},
                         {"nudge_down_pose", "nudge_down"},
                         {"nudge_end_pose", "nudge_end"},
                         {"nudge_up_pose", "nudge_up"},
                         {"fault", "fault"},
                         {"drop_joint_degrees", "drop_joints"}};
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

// Wait up to `limit` for `busy` to become false. Returns true if it cleared in time.
bool waitFree(const std::atomic<bool>& busy, std::chrono::seconds limit) {
  const auto deadline = std::chrono::steady_clock::now() + limit;
  while (busy.load() && std::chrono::steady_clock::now() < deadline) {
    std::this_thread::sleep_for(std::chrono::milliseconds(10));
  }
  return !busy.load();
}

struct ServerState {
  // 0 ok, 1 no_candidate, 2 hold until canceled, 3 abort with reason=ok, 4 succeed with tool_mismatch,
  // 5 ok without motion_checked, 6 no_candidate with nudge plan, 8 ok without drop_joint_degrees
  std::atomic<int> mode{0};
  std::atomic<int> cancels{0};
  std::atomic<int> goals{0};
  std::atomic<int> rejects{0};
  // busy: set by execute thread while a goal is running; cleared when done.
  // The goal callback rejects new goals while busy is true (like the real perception server).
  std::atomic<bool> busy{false};
  // goal_response_delay_ms: extra sleep in the goal callback before returning, to simulate
  // a slow server response (used to test halt-while-pending behaviour).
  std::atomic<int> goal_response_delay_ms{0};
  // delay_once_ms: sleep this long in the next goal callback only (a goal response that arrives too late).
  std::atomic<int> delay_once_ms{0};
  // mode 7: SUCCEEDED with reason ik_unavailable while ik_failures_left > 0 (decremented per goal), then ok.
  std::atomic<int> ik_failures_left{0};
  // timeout_sec of the most recently accepted goal.
  std::atomic<double> last_accepted_timeout{0.0};
  std::atomic<int> last_avoid_count{-1};
  std::atomic<double> last_avoid_radius{-1.0};
  // Task 7: new goal fields recorded by the goal callback.
  std::atomic<int> last_profiles{-1};
  std::atomic<bool> last_plan_nudge{false};
  std::atomic<int> last_previous_size{-1};
  std::atomic<int> last_plan_start_size{-1};
  std::atomic<bool> last_holding{false};
  // mode 9: publish "capture", hold until release_capture, publish "segment", hold until release_result, then ok.
  std::atomic<bool> release_capture{false};
  std::atomic<bool> release_result{false};
};

}  // namespace

int main(int argc, char** argv) {
  assert(realman_bt::formatPose({{0.1, -0.2, 0.3}}, {{1, 0, 0, 0}}) == "0.1,-0.2,0.3,1,0,0,0");
  assert(realman_bt::formatJoints({{1, 2.5, -3, 4, 5, 6}}) == "1,2.5,-3,4,5,6");
  assert(realman_bt::parseAvoidPositions("").empty() && realman_bt::parseAvoidPositions("  ").empty());
  assert((realman_bt::parseAvoidPositions("0.1,0.2,-0.15;1,2,3") ==
          std::vector<double>{0.1, 0.2, -0.15, 1, 2, 3}));
  for (const char* bad : {"0.1,0.2", "0.1,0.2,0.3,0.4", "a,b,c", "0.1,0.2,nan", "1,2,3;", "1,2,3x"}) {
    bool threw = false;
    try { realman_bt::parseAvoidPositions(bad); } catch (const std::invalid_argument&) { threw = true; }
    assert(threw);
  }
  assert(realman_bt::parseJointDegreesList("").empty() && realman_bt::parseJointDegreesList("  ").empty());
  assert((realman_bt::parseJointDegreesList("-58.58,27.72,102.91,-4.16,49.57,-11.98") ==
          std::vector<double>{-58.58, 27.72, 102.91, -4.16, 49.57, -11.98}));
  for (const char* bad : {"1,2,3", "1,2,3,4,5,6,7", "1,2,3,4,5,x", "1,2,3,4,5,nan", "1,2,3,4,5,6,", "1,2,3,4,5,6x"}) {
    bool threw = false;
    try { realman_bt::parseJointDegreesList(bad); } catch (const std::invalid_argument&) { threw = true; }
    assert(threw);
  }

  rclcpp::init(argc, argv);
  auto ros_node = std::make_shared<rclcpp::Node>("detect_pose6d_test");
  rclcpp::executors::MultiThreadedExecutor executor;
  executor.add_node(ros_node);
  std::thread spin([&executor]() { executor.spin(); });

  // Invalid ports fail before any ROS traffic.
  for (const auto& [port, value] : std::vector<std::pair<std::string, std::string>>{
           {"arm_id", "x"}, {"timeout_sec", "0"}, {"timeout_sec", "nan"}, {"dry_run", "maybe"},
           {"avoid_positions", "0.1,0.2"}, {"avoid_radius_m", "-0.01"}, {"transient_retries", "-1"},
           {"goal_response_timeout_sec", "0"}, {"plan_start_joint_degrees", "1,2,3"}, {"holding_object", "maybe"}}) {
    Fixture f;
    auto config = f.config(ros_node.get(), false);
    config.port_values[port] = value;
    Node node("bad", config);
    assert(node.executeTick() == bt_core::NodeStatus::FAILURE);
    assert(!node.failureReason().empty());
  }

  // Task 7: missing ROS node handle: FAILURE with fault=true (configuration error, not retryable).
  {
    Fixture f;
    Node node("no_ros_node", f.config(nullptr, false));
    assert(node.executeTick() == bt_core::NodeStatus::FAILURE);
    assert(!node.failureReason().empty());
    assert(f.blackboard->get<bool>("fault").value_or(false));
  }

  // Dry run: SUCCESS, outputs written empty.
  {
    Fixture f;
    Node node("dry", f.config(ros_node.get(), true));
    assert(node.executeTick() == bt_core::NodeStatus::SUCCESS);
    assert(f.read("prepare_pose").empty() && f.read("grasp_joints").empty());
  }

  // No server: waits until timeout_sec, then FAILURE with vision_failed.
  {
    Fixture f;
    Node node("no_server", f.config(ros_node.get(), false, "0.5"));
    assert(tickUntilDone(node, std::chrono::seconds(10)) == bt_core::NodeStatus::FAILURE);
    assert(node.failureReason().find("unavailable") != std::string::npos);
    assert(f.read("detect_reason") == "vision_failed");
  }

  ServerState state;
  auto server = rclcpp_action::create_server<Action>(
      ros_node, Node::kActionName,
      [&state](const rclcpp_action::GoalUUID&, std::shared_ptr<const Action::Goal> goal) {
        assert(goal->arm_id == "r");
        // Simulate a slow goal callback if requested (used to test halt-while-pending).
        int delay = state.goal_response_delay_ms.load() + state.delay_once_ms.exchange(0);
        if (delay > 0) {
          std::this_thread::sleep_for(std::chrono::milliseconds(delay));
        }
        // Reject while a goal is already executing (like the real perception server).
        if (state.busy.load()) {
          ++state.rejects;
          return rclcpp_action::GoalResponse::REJECT;
        }
        state.last_accepted_timeout = goal->timeout_sec;
        state.last_avoid_count = static_cast<int>(goal->avoid_positions_m.size());
        state.last_avoid_radius = goal->avoid_radius_m;
        state.last_profiles = static_cast<int>(goal->screening_profiles.size());
        state.last_plan_nudge = goal->plan_nudge;
        state.last_previous_size = static_cast<int>(goal->previous_nudge_direction.size());
        state.last_plan_start_size = static_cast<int>(goal->plan_start_joint_degrees.size());
        state.last_holding = goal->holding_object;
        ++state.goals;
        return rclcpp_action::GoalResponse::ACCEPT_AND_EXECUTE;
      },
      [&state](const std::shared_ptr<ServerGoalHandle>) {
        ++state.cancels;
        return rclcpp_action::CancelResponse::ACCEPT;
      },
      [&state](const std::shared_ptr<ServerGoalHandle> handle) {
        std::thread([&state, handle]() {
          state.busy = true;
          auto result = std::make_shared<Action::Result>();
          if (state.mode == 9) {
            auto feedback = std::make_shared<Action::Feedback>();
            const auto limit = std::chrono::steady_clock::now() + std::chrono::seconds(10);
            feedback->stage = "capture";
            handle->publish_feedback(feedback);
            while (!state.release_capture.load() && std::chrono::steady_clock::now() < limit) {
              std::this_thread::sleep_for(std::chrono::milliseconds(5));
            }
            feedback->stage = "segment";
            handle->publish_feedback(feedback);
            while (!state.release_result.load() && std::chrono::steady_clock::now() < limit) {
              std::this_thread::sleep_for(std::chrono::milliseconds(5));
            }
          }
          if (state.mode == 2) {
            // Hold until canceled; apply a generous wall-clock limit so the execute
            // thread always terminates even if is_canceling() is slow.
            const auto exec_limit = std::chrono::steady_clock::now() + std::chrono::seconds(15);
            while (!handle->is_canceling() &&
                   std::chrono::steady_clock::now() < exec_limit) {
              std::this_thread::sleep_for(std::chrono::milliseconds(5));
            }
            // Hold busy for ~400 ms after seeing the cancel, to simulate the real server
            // that takes time to wind down between detection stages.  This exercises the
            // Fix-1 retry path: the re-ticked node gets REJECT replies while busy is still
            // true, then succeeds once busy clears.
            std::this_thread::sleep_for(std::chrono::milliseconds(400));
            state.busy = false;
            if (handle->is_canceling()) {
              result->reason = "canceled";
              handle->canceled(result);
            } else {
              // 15 s safety guard fired before the goal was canceled; use abort so we
              // don't call canceled() on a non-canceling goal (which would throw).
              result->reason = "timeout";
              handle->abort(result);
            }
            return;
          }
          if (state.mode == 3) {
            // mode 3: ABORT with reason="ok" to test Fix 4 (non-SUCCEEDED code -> vision_failed).
            state.busy = false;
            result->reason = "ok";
            handle->abort(result);
            return;
          }
          if (state.mode == 7 && state.ik_failures_left.load() > 0) {
            --state.ik_failures_left;
            result->reason = "ik_unavailable";
            result->message = "grasp IK checks could not run: IK_SERVICE_ERROR: TimeoutError";
          } else if (state.mode == 4) {
            // A SUCCEEDED result whose reason is a server-side refusal, not vision.
            result->reason = "tool_mismatch";
            result->message = "active tool is tcpother";
          } else if (state.mode == 6) {
            // no_candidate with a checked nudge plan.
            result->reason = "no_candidate";
            result->instance_count = 5;
            result->screening_profile = "relaxed";
            result->nudge_available = true;
            result->nudge_direction = {0, 1, 0};
            result->nudge_quaternion_wxyz = {0, 1, 0, 0};
            result->nudge_transit_joint_degrees = {1, 1, 1, 1, 1, 1};
            result->nudge_above_joint_degrees = {2, 2, 2, 2, 2, 2};
            result->nudge_down_position_m = {0.1, -0.03, -0.075};
            result->nudge_end_position_m = {0.1, 0.03, -0.075};
            result->nudge_up_position_m = {0.1, 0.03, 0.075};
          } else if (state.mode == 1) {
            result->reason = "no_candidate";
            result->message = "nothing reachable";
          } else {
            result->reason = "ok";
            result->prepare_position_m = {0.1, 0.2, 0.3};
            result->prepare_quaternion_wxyz = {1, 0, 0, 0};
            result->prepare_joint_degrees = {1, 2, 3, 4, 5, 6};
            result->grasp_position_m = {0.1, 0.2, 0.25};
            result->grasp_quaternion_wxyz = {0, 1, 0, 0};
            result->grasp_joint_degrees = {6, 5, 4, 3, 2, 1};
            if (state.mode != 8) result->drop_joint_degrees = {7, 7, 7, 7, 7, 7};
            result->object_width_m = 0.031;
            result->required_opening_m = 0.041;
            result->t_base_object = {1, 0, 0, 0.4, 0, 1, 0, -0.2, 0, 0, 1, -0.15, 0, 0, 0, 1};
            // mode 5: a target pose6d did not check (motion_plan disabled).
            result->motion_checked = state.mode != 5;
            if (result->motion_checked) {
              result->transit_position_m = {0.1, 0.2, 0.45};
              result->transit_quaternion_wxyz = {1, 0, 0, 0};
              result->transit_joint_degrees = {1, 1, 1, 1, 1, 1};
              result->arm_clearance_m = 0.05;
            }
          }
          state.busy = false;
          handle->succeed(result);
        }).detach();
      });

  // ok: SUCCESS and every output written.
  {
    Fixture f;
    state.mode = 0;
    Node node("ok", f.config(ros_node.get(), false));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    assert(f.read("prepare_pose") == "0.1,0.2,0.3,1,0,0,0");
    assert(f.read("prepare_joints") == "1,2,3,4,5,6");
    assert(f.read("grasp_pose") == "0.1,0.2,0.25,0,1,0,0");
    assert(f.read("grasp_joints") == "6,5,4,3,2,1");
    assert(f.read("grasp_width") == "0.031");
    assert(f.read("required_opening") == "0.041");
    assert(f.read("transit_pose") == "0.1,0.2,0.45,1,0,0,0");
    assert(f.read("transit_joints") == "1,1,1,1,1,1");
    assert(f.read("drop_joints") == "7,7,7,7,7,7");
    assert(f.read("arm_clearance") == "0.05");
    assert(f.read("detect_reason") == "ok");
    assert(f.read("object_position") == "0.4,-0.2,-0.15");
    assert(state.last_avoid_count == 0 && state.last_avoid_radius == 0.0);
  }

  // captured: false while pose6d is still at the capture stage, true once a later stage is reported (before the
  // result); the plan start and holding flag reach the goal.
  {
    Fixture f;
    state.mode = 9;
    state.release_capture = false;
    state.release_result = false;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    auto config = f.config(ros_node.get(), false, "10");
    config.port_values["plan_start_joint_degrees"] = "1,2,3,4,5,6";
    config.port_values["holding_object"] = "true";
    config.port_remap["captured"] = "captured";
    Node node("captured", config);
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (!state.busy.load() && std::chrono::steady_clock::now() < deadline) {
      assert(node.executeTick() == bt_core::NodeStatus::RUNNING);
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    assert(state.busy.load());
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    assert(node.executeTick() == bt_core::NodeStatus::RUNNING);
    assert(!f.blackboard->get<bool>("captured").value_or(true));
    assert(state.last_plan_start_size == 6 && state.last_holding);
    state.release_capture = true;
    deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (!f.blackboard->get<bool>("captured").value_or(false) && std::chrono::steady_clock::now() < deadline) {
      assert(node.executeTick() == bt_core::NodeStatus::RUNNING);
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    assert(f.blackboard->get<bool>("captured").value_or(false));
    state.release_result = true;
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    state.mode = 0;
  }

  // Without the new ports the goal carries an empty start and holding_object=false.
  {
    Fixture f;
    state.mode = 0;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    Node node("defaults", f.config(ros_node.get(), false));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    assert(state.last_plan_start_size == 0 && !state.last_holding);
    assert(!f.blackboard->get<bool>("captured").has_value());   // unremapped: never written
  }

  // avoid_positions from the blackboard go into the goal; RememberAvoidPosition appends object_position.
  {
    Fixture f;
    state.mode = 0;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    f.blackboard->set<std::string>("failed_positions", "0.1,0.2,0.3");
    auto config = f.config(ros_node.get(), false);
    config.port_remap["avoid_positions"] = "failed_positions";
    config.port_values["avoid_radius_m"] = "0.03";
    Node node("avoid", config);
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    assert(state.last_avoid_count == 3 && state.last_avoid_radius == 0.03);

    bt_core::NodeConfig remember_config;
    remember_config.blackboard = f.blackboard;
    remember_config.port_remap = {{"position", "object_position"}, {"list", "failed_positions"}};
    realman_bt::RememberAvoidPositionNode remember("remember", remember_config);
    assert(remember.executeTick() == bt_core::NodeStatus::SUCCESS);
    assert(f.read("failed_positions") == "0.1,0.2,0.3;0.4,-0.2,-0.15");

    // A missing list key starts a new list; an empty position (dry run) changes nothing.
    f.blackboard->set<std::string>("object_position", "1,2,3");
    remember_config.port_remap["list"] = "fresh_list";
    realman_bt::RememberAvoidPositionNode fresh("fresh", remember_config);
    assert(fresh.executeTick() == bt_core::NodeStatus::SUCCESS && f.read("fresh_list") == "1,2,3");
    f.blackboard->set<std::string>("object_position", "");
    realman_bt::RememberAvoidPositionNode empty("empty", remember_config);
    assert(empty.executeTick() == bt_core::NodeStatus::SUCCESS && f.read("fresh_list") == "1,2,3");
    f.blackboard->set<std::string>("object_position", "1,2");
    realman_bt::RememberAvoidPositionNode bad("bad", remember_config);
    assert(bad.executeTick() == bt_core::NodeStatus::FAILURE && f.read("fresh_list") == "1,2,3");
  }

  // ok without the arm-clearance check: FAILURE motion_unchecked by default, nothing written.
  {
    Fixture f;
    state.mode = 5;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    Node node("unchecked", f.config(ros_node.get(), false));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(f.read("detect_reason") == "motion_unchecked");
    assert(f.read("grasp_joints").empty() && f.read("transit_joints").empty());
    assert(f.read(realman_bt::kPolicyFailureReasonKey).find("motion_unchecked") != std::string::npos);
  }

  // require_motion_check=false accepts it, with empty transit outputs.
  {
    Fixture f;
    state.mode = 5;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    auto config = f.config(ros_node.get(), false);
    config.port_values["require_motion_check"] = "false";
    Node node("unchecked_allowed", config);
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    assert(f.read("grasp_joints") == "6,5,4,3,2,1" && f.read("transit_joints").empty());
  }

  // A non-boolean require_motion_check is a port error.
  {
    Fixture f;
    auto config = f.config(ros_node.get(), true);
    config.port_values["require_motion_check"] = "maybe";
    Node node("bad_check", config);
    assert(node.executeTick() == bt_core::NodeStatus::FAILURE);
    assert(node.failureReason().find("require_motion_check") != std::string::npos);
  }

  // ok without drop_joint_degrees: FAILURE no_drop_pose when require_drop_pose=true (mirrors mode-5 motion_unchecked).
  {
    Fixture f;
    state.mode = 8;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    auto config = f.config(ros_node.get(), false);
    config.port_values["require_drop_pose"] = "true";
    Node node("no_drop", config);
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(f.read("detect_reason") == "no_drop_pose");
    assert(f.read("grasp_joints").empty() && f.read("drop_joints").empty());
    assert(f.read(realman_bt::kPolicyFailureReasonKey).find("no_drop_pose") != std::string::npos);
  }

  // require_drop_pose=false (default) accepts ok with empty drop_joint_degrees; drop_joints reads "".
  {
    Fixture f;
    state.mode = 8;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    Node node("no_drop_allowed", f.config(ros_node.get(), false));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::SUCCESS);
    assert(f.read("grasp_joints") == "6,5,4,3,2,1" && f.read("drop_joints").empty());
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
    // An empty scene is a normal loop end, not a policy failure.
    assert(f.read(realman_bt::kPolicyFailureReasonKey) == "<unset>");
  }

  // SUCCEEDED with a reason other than ok/no_object/no_candidate: FAILURE, the server's reason is kept
  // on the reason port (not vision_failed) and recorded as the policy failure reason.
  {
    Fixture f;
    state.mode = 4;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    Node node("tool_mismatch", f.config(ros_node.get(), false));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(f.read("detect_reason") == "tool_mismatch");
    assert(f.read("prepare_pose").empty());
    assert(f.read(realman_bt::kPolicyFailureReasonKey).find("tool_mismatch") != std::string::npos);
    assert(f.read(realman_bt::kPolicyFailureReasonKey).find("tcpother") != std::string::npos);
  }

  // Timeout: the leaf cancels the goal and fails.
  {
    Fixture f;
    state.mode = 2;
    const int before = state.cancels;
    auto slow_config = f.config(ros_node.get(), false, "0.3");
    slow_config.port_values["transient_retries"] = "0";
    Node node("slow", slow_config);
    assert(tickUntilDone(node, std::chrono::seconds(8)) == bt_core::NodeStatus::FAILURE);
    assert(node.failureReason().find("timed out") != std::string::npos);
    const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (state.cancels == before && std::chrono::steady_clock::now() < until) {
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    assert(state.cancels > before);
    assert(waitFree(state.busy, std::chrono::seconds(10)));
  }

  // Timeout with the default single transient retry: the goal is canceled, resent with a fresh budget (after the
  // server's busy rejects), times out again, and only then the leaf fails.
  {
    Fixture f;
    state.mode = 2;
    assert(waitFree(state.busy, std::chrono::seconds(10)));
    const int before_goals = state.goals;
    Node node("slow_retried", f.config(ros_node.get(), false, "0.3"));
    assert(tickUntilDone(node, std::chrono::seconds(12)) == bt_core::NodeStatus::FAILURE);
    assert(node.failureReason().find("timed out") != std::string::npos);
    assert(state.goals == before_goals + 2);
    assert(f.read("detect_reason") == "vision_failed" && f.blackboard->get<bool>("fault").value_or(false));
    assert(waitFree(state.busy, std::chrono::seconds(10)));
  }

  // ik_unavailable once (SJD 2026-12-16): the leaf resends and the second detection succeeds; no fault.
  {
    Fixture f;
    state.mode = 7;
    state.ik_failures_left = 1;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    const int before_goals = state.goals;
    Node node("ik_once", f.config(ros_node.get(), false));
    assert(tickUntilDone(node, std::chrono::seconds(8)) == bt_core::NodeStatus::SUCCESS);
    assert(state.goals == before_goals + 2);
    assert(f.read("detect_reason") == "ok" && f.read("grasp_joints") == "6,5,4,3,2,1");
    assert(!f.blackboard->get<bool>("fault").has_value());
  }

  // ik_unavailable twice: one retry only, then FAILURE with the server's reason and fault.
  {
    Fixture f;
    state.mode = 7;
    state.ik_failures_left = 2;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    const int before_goals = state.goals;
    Node node("ik_twice", f.config(ros_node.get(), false));
    assert(tickUntilDone(node, std::chrono::seconds(8)) == bt_core::NodeStatus::FAILURE);
    assert(state.goals == before_goals + 2);
    assert(f.read("detect_reason") == "ik_unavailable" && f.blackboard->get<bool>("fault").value_or(false));
    assert(node.failureReason().find("ik_unavailable") != std::string::npos);
  }

  // transient_retries=0 keeps the old behaviour: the first ik_unavailable fails.
  {
    Fixture f;
    state.mode = 7;
    state.ik_failures_left = 1;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    auto config = f.config(ros_node.get(), false);
    config.port_values["transient_retries"] = "0";
    Node node("ik_no_retry", config);
    assert(tickUntilDone(node, std::chrono::seconds(8)) == bt_core::NodeStatus::FAILURE);
    assert(f.read("detect_reason") == "ik_unavailable");
    state.ik_failures_left = 0;
  }

  // A goal response that does not arrive within goal_response_timeout_sec (SJD 2026-12-14 run 29) counts as
  // lost: the leaf abandons that goal, resends, and succeeds without waiting out timeout_sec.
  {
    Fixture f;
    state.mode = 0;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    state.delay_once_ms = 1500;
    const int before_goals = state.goals;
    auto config = f.config(ros_node.get(), false, "20");
    // The test server handles goal requests one at a time: the resend (sent at 1.0 s) is answered only after the
    // delayed first one (1.5 s), so the timeout must leave room for that.
    config.port_values["goal_response_timeout_sec"] = "1.0";
    Node node("lost_response", config);
    const auto begin = std::chrono::steady_clock::now();
    assert(tickUntilDone(node, std::chrono::seconds(8)) == bt_core::NodeStatus::SUCCESS);
    assert(std::chrono::steady_clock::now() - begin < std::chrono::seconds(5));
    const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(3);
    while (state.goals < before_goals + 2 && std::chrono::steady_clock::now() < until) {
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    assert(state.goals == before_goals + 2);   // the late-accepted first goal and the resend
    assert(waitFree(state.busy, std::chrono::seconds(5)));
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
    assert(waitFree(state.busy, std::chrono::seconds(10)));
  }

  // NEW (finding 3): Goal accepted between ticks — leaf halted before poll() fetches the handle.
  //
  // After async_send_goal the shared_future is fulfilled and the goal_response_callback fires
  // (in this order: confirmed in rclcpp_action client.hpp, promise->set_value before callback).
  // If halt() is called after the callback fired (abandoned==false at that moment) but before
  // the next tick (which would fetch goal_handle_ from the future), the original code only set
  // abandoned=true with no cancel.  The fixed cancelGoal() additionally checks whether the
  // future is already ready and, if so, fetches the handle and cancels it directly.
  {
    Fixture f;
    state.mode = 2;
    assert(waitFree(state.busy, std::chrono::seconds(5)));

    const int before_goals = state.goals;
    const int before_cancels = state.cancels;
    Node node("accepted_between_ticks", f.config(ros_node.get(), false, "10"));

    // Tick exactly once to send the goal; goal_handle_ is not yet set by poll().
    assert(node.executeTick() == bt_core::NodeStatus::RUNNING);

    // Wait — WITHOUT ticking — until the server has accepted and started executing.
    // state.goals increases when ACCEPT_AND_EXECUTE is returned.
    {
      const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(3);
      while (state.goals == before_goals && std::chrono::steady_clock::now() < until) {
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
      }
      assert(state.goals > before_goals);
    }
    // Give the accept time to reach the client (future ready, callback run) before halting, so the
    // halt deterministically takes the "accepted but not yet fetched" path.
    std::this_thread::sleep_for(std::chrono::milliseconds(200));

    // At this point goal_response_callback has already fired (future ready, abandoned=false).
    // goal_handle_ is still null in the leaf (no tick since sending).
    // The fix must detect the ready future in cancelGoal() and cancel the handle directly.
    node.halt();

    {
      const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(3);
      while (state.cancels == before_cancels && std::chrono::steady_clock::now() < until) {
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
      }
      assert(state.cancels > before_cancels);
    }

    assert(waitFree(state.busy, std::chrono::seconds(10)));
  }

  // NEW: Halt then re-tick — the same node must recover and succeed.
  // The server holds busy ~400 ms after seeing the cancel (like the real server, which
  // notices cancel late).  During that window the re-ticked node receives REJECT replies
  // (rejects counter increases); once busy clears the node ends SUCCESS.
  {
    Fixture f;
    state.mode = 2;  // server holds until canceled
    // Wait for the server to be free before starting this test.
    assert(waitFree(state.busy, std::chrono::seconds(5)));

    const int before_rejects = state.rejects;
    Node node("halt_retick", f.config(ros_node.get(), false, "15"));

    // Tick for ~500 ms to ensure the goal is in-flight (sent or accepted).
    for (int i = 0; i < 50; ++i) {
      assert(node.executeTick() == bt_core::NodeStatus::RUNNING);
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }

    // Halt: sends async_cancel_goal if the goal was accepted, or sets the abandoned_
    // flag for the goal_response_callback if the response is still pending.
    node.halt();

    // Switch to success mode and re-tick the SAME node.
    // Fix 1 retries the goal while the server is still busy processing the cancel;
    // once the server becomes free it accepts the new goal and the node succeeds.
    // During the busy window the goal-callback issues REJECT → rejects counter rises.
    state.mode = 0;
    assert(tickUntilDone(node, std::chrono::seconds(15)) == bt_core::NodeStatus::SUCCESS);

    // The 400 ms busy hold ensures the re-ticked node sees at least one REJECT.
    assert(state.rejects > before_rejects);
    // The goal resent after the rejects carries only the time left, not the full 15 s again.
    assert(state.last_accepted_timeout.load() > 0.0);
    assert(state.last_accepted_timeout.load() < 15.0 - 0.15);

    assert(waitFree(state.busy, std::chrono::seconds(5)));
  }

  // NEW: Halt while goal response is still pending.
  // The server's goal callback sleeps ~1000 ms before accepting, creating a window in
  // which the leaf can be halted while the goal_future_ is not yet resolved.
  // The leaf must arrange for the accepted goal to be cancelled via the
  // goal_response_callback abandoned mechanism, within ~3 s.
  {
    Fixture f;
    state.mode = 2;
    // Ensure the server is free before this test.
    assert(waitFree(state.busy, std::chrono::seconds(5)));

    state.goal_response_delay_ms = 1000;
    const int before_cancels = state.cancels;
    Node node("pending_halt", f.config(ros_node.get(), false, "10"));

    // Tick exactly once to ensure the goal is sent into the pending-response window
    // (the server callback sleeps 1000 ms, so the response has not arrived yet).
    assert(node.executeTick() == bt_core::NodeStatus::RUNNING);

    // Halt while the goal response is still pending: sets abandoned_=true.
    node.halt();
    state.goal_response_delay_ms = 0;  // reset for subsequent tests

    // The abandoned goal_response_callback fires when the server accepts at ~1000 ms
    // and calls async_cancel_goal(handle), which triggers the server cancel callback.
    const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(3);
    while (state.cancels == before_cancels && std::chrono::steady_clock::now() < until) {
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    assert(state.cancels > before_cancels);

    assert(waitFree(state.busy, std::chrono::seconds(10)));
  }

  // NEW: Non-SUCCEEDED result code -> FAILURE with reason port "vision_failed".
  // The server aborts the goal but sets result.reason="ok"; the server's string must
  // NOT appear in the reason port — vision_failed must appear instead (Fix 4).
  {
    Fixture f;
    state.mode = 3;  // abort with reason="ok"
    // Ensure the server is free before this test.
    assert(waitFree(state.busy, std::chrono::seconds(5)));

    Node node("aborted", f.config(ros_node.get(), false, "3"));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(f.read("detect_reason") == "vision_failed");
    assert(node.failureReason().find("vision_failed") != std::string::npos);
    // The failure message must include the result code so callers can diagnose the problem.
    assert(node.failureReason().find("ABORTED") != std::string::npos);
    assert(f.blackboard->get<bool>("fault").value_or(false));
  }

  // Task 7: no_candidate with a nudge plan: FAILURE, plan on the blackboard, fault untouched.
  // The second run of the same node carries the planned direction as previous_nudge_direction.
  {
    Fixture f;
    state.mode = 6;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    auto config = f.config(ros_node.get(), false);
    config.port_values["plan_nudge"] = "true";
    config.port_values["screening_profiles"] = "strict,relaxed";
    Node node("nudge", config);
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(state.last_profiles == 2 && state.last_plan_nudge && state.last_previous_size == 0);
    assert(f.blackboard->get<bool>("nudge_available").value_or(false));
    assert(f.blackboard->get<bool>("objects_seen").value_or(false));
    assert(!f.blackboard->get<bool>("fault").has_value());
    assert(f.read("screening_profile") == "relaxed");
    assert(f.read("nudge_above") == "2,2,2,2,2,2" && f.read("nudge_transit") == "1,1,1,1,1,1");
    assert(f.read("nudge_down") == "0.1,-0.03,-0.075,0,1,0,0");
    assert(f.read("nudge_end") == "0.1,0.03,-0.075,0,1,0,0");
    assert(f.read("nudge_up") == "0.1,0.03,0.075,0,1,0,0");
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(state.last_previous_size == 3);
  }

  // With nudge_executed remapped, only a plan the tree reports as executed becomes the previous direction:
  // a plan left unused (the search ended, a target was found elsewhere) is forgotten, and the node resets the
  // flag once it has read it.
  {
    Fixture f;
    state.mode = 6;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    auto config = f.config(ros_node.get(), false);
    config.port_values["plan_nudge"] = "true";
    config.port_remap["nudge_executed"] = "nudge_executed";
    Node node("nudge_executed", config);
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(state.last_previous_size == 0);
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    f.blackboard->set<bool>("nudge_executed", false);           // plan not used
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(state.last_previous_size == 0);
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    f.blackboard->set<bool>("nudge_executed", true);            // NudgePile pushed along the last plan
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(state.last_previous_size == 3);
    assert(!f.blackboard->get<bool>("nudge_executed").value_or(true));
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    f.blackboard->set<bool>("nudge_executed", false);           // the executed direction is kept
    assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(state.last_previous_size == 3);
  }

  // Task 7: a server-side refusal sets fault; no_candidate with plan_nudge=false does NOT clear
  // nudge_available (the fix: only plan_nudge=true nodes touch nudge outputs).
  {
    Fixture f;
    state.mode = 4;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    Node refused("refused", f.config(ros_node.get(), false));
    assert(tickUntilDone(refused, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    assert(f.blackboard->get<bool>("fault").value_or(false));
    assert(!f.blackboard->get<bool>("objects_seen").value_or(true));
    state.mode = 1;
    assert(waitFree(state.busy, std::chrono::seconds(5)));
    f.blackboard->set<bool>("nudge_available", true);
    Node plain("plain", f.config(ros_node.get(), false));
    assert(tickUntilDone(plain, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
    // plan_nudge not set → false; nudge_available must remain true (not cleared).
    assert(f.blackboard->get<bool>("nudge_available").value_or(false));
  }

  // plan_nudge=false does not write nudge outputs in start() or poll(): preset keys survive
  // regardless of the server result (no nudge plan in mode 1; full nudge plan in mode 6).
  {
    // mode 1: no_candidate, server returns no nudge plan.
    {
      Fixture f;
      state.mode = 1;
      assert(waitFree(state.busy, std::chrono::seconds(5)));
      f.blackboard->set<bool>("nudge_available", true);
      f.blackboard->set<std::string>("nudge_down", "0.1,0.2,0.3,1,0,0,0");
      Node node("plan_false_m1", f.config(ros_node.get(), false));
      assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
      assert(f.blackboard->get<bool>("nudge_available").value_or(false));
      assert(f.read("nudge_down") == "0.1,0.2,0.3,1,0,0,0");
    }
    // mode 6: no_candidate, server returns a full nudge plan — with plan_nudge=false it must NOT
    // be written (detect_left / detect_right must never overwrite detect_default's plan).
    {
      Fixture f;
      state.mode = 6;
      assert(waitFree(state.busy, std::chrono::seconds(5)));
      f.blackboard->set<bool>("nudge_available", true);
      f.blackboard->set<std::string>("nudge_down", "0.1,0.2,0.3,1,0,0,0");
      Node node("plan_false_m6", f.config(ros_node.get(), false));
      assert(tickUntilDone(node, std::chrono::seconds(5)) == bt_core::NodeStatus::FAILURE);
      assert(f.blackboard->get<bool>("nudge_available").value_or(false));
      assert(f.read("nudge_down") == "0.1,0.2,0.3,1,0,0,0");
    }
  }

  executor.cancel();
  spin.join();
  rclcpp::shutdown();
  return 0;
}
