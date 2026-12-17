// The end of a pose6d pick search, ticked on the real config/behavior-trees/pose6d_pick.xml with the real
// control nodes (Sequence, Fallback, Retry, RetryUnlessFault, SetBool, CheckBool) and stub leaves for every
// motion, gripper and detection node: a stub motion succeeds unless the scenario names it as failing, a stub
// detection writes objects_seen / fault / nudge_available like DetectPose6dTarget does (objects_seen=false
// first, then the result). No ROS: the tree is built by bt_core::XmlParser directly.

// A Release build defines NDEBUG, which would turn every assert below into a no-op.
#ifdef NDEBUG
#undef NDEBUG
#endif

#include <algorithm>
#include <cassert>
#include <filesystem>
#include <fstream>
#include <functional>
#include <initializer_list>
#include <iostream>
#include <iterator>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "bt_core/leaf_node.hpp"
#include "bt_core/node_factory.hpp"
#include "bt_core/xml_parser.hpp"
#include "bt_nodes/action/always_failure_node.hpp"
#include "bt_nodes/control/fallback_node.hpp"
#include "bt_nodes/control/sequence_node.hpp"
#include "bt_nodes/data/check_bool_node.hpp"
#include "bt_nodes/data/set_blackboard_node.hpp"
#include "bt_nodes/data/set_bool_node.hpp"
#include "bt_nodes/decorator/retry_node.hpp"
#include "realman_bt/retry_unless_fault_node.hpp"

namespace {

using bt_core::NodeStatus;

struct DetectResult {
  bool seen{true};
  bool fault{false};
  bool nudge{false};
  bool found{false};   // a graspable target: the detection succeeds
};

// What the stubs do in one scenario, and what they saw.
struct World {
  std::set<std::string> failing_motions;
  std::map<std::string, int> fail_first;   // motion -> how many of its first ticks fail
  int delays{0};                           // Delay leaves ticked (instant in this test)
  std::function<DetectResult(const std::string& name, int call)> detect =
      [](const std::string&, int) { return DetectResult{}; };
  std::vector<std::string> motions;     // motion/gripper leaves ticked, in order
  std::vector<std::string> detections;  // detection leaves ticked, in order
};

World* world = nullptr;

bt_core::PortsList stringPorts(std::initializer_list<const char*> names) {
  bt_core::PortsList ports;
  for (const char* name : names) ports.insert(bt_core::InputPort<std::string>(name));
  return ports;
}

class MotionStub : public bt_core::ActionNode {
 public:
  using bt_core::ActionNode::ActionNode;
  NodeStatus tick() override {
    world->motions.push_back(name());
    auto first = world->fail_first.find(name());
    if (first != world->fail_first.end() && first->second > 0) {
      --first->second;
      return NodeStatus::FAILURE;
    }
    return world->failing_motions.count(name()) ? NodeStatus::FAILURE : NodeStatus::SUCCESS;
  }
};

struct MoveJStub final : MotionStub {
  using MotionStub::MotionStub;
  static bt_core::PortsList providedPorts() {
    return stringPorts({"arm_id", "dry_run", "joint_degrees", "velocity_percent", "blend_radius_percent",
                        "timeout_sec", "current_limits_ma", "current_sustain_sec"});
  }
};
struct MoveLStub final : MotionStub {
  using MotionStub::MotionStub;
  static bt_core::PortsList providedPorts() {
    return stringPorts({"arm_id", "dry_run", "pose", "offset_z_m", "offset_tool_z_m", "velocity_percent", "timeout_sec",
                        "current_limits_ma", "current_sustain_sec"});
  }
};
struct GripperOpenToStub final : MotionStub {
  using MotionStub::MotionStub;
  static bt_core::PortsList providedPorts() { return stringPorts({"arm_id", "dry_run", "opening_m"}); }
};
struct GripperCloseCheckStub final : MotionStub {
  using MotionStub::MotionStub;
  static bt_core::PortsList providedPorts() {
    return stringPorts({"arm_id", "dry_run", "object_width_m", "max_squeeze_ratio", "close_position"});
  }
};
// Delay is a real wait in the tree (1 s between back-off tries); here it only counts.
struct DelayStub final : bt_core::ActionNode {
  using bt_core::ActionNode::ActionNode;
  static bt_core::PortsList providedPorts() { return stringPorts({"delay_ms"}); }
  NodeStatus tick() override {
    ++world->delays;
    return NodeStatus::SUCCESS;
  }
};
struct RememberAvoidPositionStub final : MotionStub {
  using MotionStub::MotionStub;
  static bt_core::PortsList providedPorts() { return stringPorts({"position", "list"}); }
};

// Writes its outputs the way DetectPose6dTargetNode does on a no_object / no_candidate / error result.
class DetectStub final : public bt_core::ActionNode {
 public:
  using bt_core::ActionNode::ActionNode;
  static bt_core::PortsList providedPorts() {
    return stringPorts({"arm_id", "dry_run", "timeout_sec", "transient_retries", "goal_response_timeout_sec",
                        "screening_profiles", "plan_nudge", "require_drop_pose", "objects_seen",
                        "fault", "nudge_available", "nudge_executed", "nudge_transit_joint_degrees",
                        "nudge_above_joint_degrees",
                        "nudge_down_pose", "nudge_end_pose", "nudge_up_pose", "avoid_positions",
                        "object_position", "transit_joint_degrees", "prepare_joint_degrees", "prepare_pose",
                        "grasp_pose", "required_opening_m", "grasp_width_m", "drop_joint_degrees"});
  }
  NodeStatus tick() override {
    const bool plans = getInput<std::string>("plan_nudge").value_or("false") == "true";
    setOutput<bool>("objects_seen", false);
    if (plans) setOutput<bool>("nudge_available", false);
    world->detections.push_back(name());
    const DetectResult result = world->detect(name(), static_cast<int>(world->detections.size()));
    if (result.fault) {
      setOutput<bool>("fault", true);
      return NodeStatus::FAILURE;
    }
    setOutput<bool>("objects_seen", result.seen);
    if (plans && result.nudge) setOutput<bool>("nudge_available", true);
    return result.found ? NodeStatus::SUCCESS : NodeStatus::FAILURE;  // else no_object / no_candidate
  }
};

std::string readTree() {
  std::ifstream stream(std::filesystem::path(BT_TEST_CONFIG_DIR) / "pose6d_pick.xml");
  assert(stream.good());
  return {std::istreambuf_iterator<char>(stream), {}};
}

struct Run {
  NodeStatus status{NodeStatus::IDLE};
  std::vector<std::string> failed_ends;  // named end checks that returned FAILURE, in order
  bool belt_empty{false};
  bool policy_fault{false};
};

const std::set<std::string> kEnds = {"stopped_on_fault", "no_graspable_object", "stop_search",
                                     "capture_move_failed", "nudge_motion_failed", "stopped_on_motion_fault"};

Run run(World& scenario) {
  world = &scenario;
  bt_core::NodeFactory factory;
  factory.registerNodeType<bt_nodes::SequenceNode>("Sequence");
  factory.registerNodeType<bt_nodes::FallbackNode>("Fallback");
  factory.registerNodeType<bt_nodes::RetryNode>("Retry");
  factory.registerNodeType<bt_nodes::SetBoolNode>("SetBool");
  factory.registerNodeType<bt_nodes::CheckBoolNode>("CheckBool");
  factory.registerNodeType<bt_nodes::SetBlackboardNode>("SetBlackboard");
  factory.registerNodeType<bt_nodes::AlwaysFailureNode>("AlwaysFailure");
  factory.registerNodeType<DelayStub>("Delay");
  factory.registerNodeType<realman_bt::RetryUnlessFaultNode>("RetryUnlessFault");
  factory.registerNodeType<MoveJStub>("MoveJ");
  factory.registerNodeType<MoveLStub>("MoveL");
  factory.registerNodeType<GripperOpenToStub>("GripperOpenTo");
  factory.registerNodeType<GripperCloseCheckStub>("GripperCloseCheck");
  factory.registerNodeType<RememberAvoidPositionStub>("RememberAvoidPosition");
  factory.registerNodeType<DetectStub>("DetectPose6dTarget");
  bt_core::XmlParser parser(factory);
  auto tree = parser.loadFromText(readTree());
  Run result;
  std::map<uint16_t, std::string> names;
  for (const auto& node : tree.nodes()) names[node->id()] = node->name();
  tree.setStatusCallback([&](uint16_t id, NodeStatus, NodeStatus next) {
    if (next == NodeStatus::FAILURE && kEnds.count(names[id])) result.failed_ends.push_back(names[id]);
  });
  result.status = tree.tickWhileRunning(10000);
  result.belt_empty = tree.blackboard()->get<bool>("belt_empty").value_or(false);
  result.policy_fault = tree.blackboard()->get<bool>("policy_fault").value_or(false);
  world = nullptr;
  return result;
}

std::size_t count(const std::vector<std::string>& items, const std::string& item) {
  return static_cast<std::size_t>(std::count(items.begin(), items.end(), item));
}

// Nothing seen at any viewpoint: belt_empty, root SUCCESS, back at the capture pose, after one round (4
// detections; 2026-12-17: the other two rounds re-looked at an empty belt for ~20 s).
void testEmptyBeltSucceeds() {
  World w;
  w.detect = [](const std::string&, int) { return DetectResult{false, false, false}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  assert(w.detections.size() == 4);
  assert(w.motions.back() == "capture_after_search");
  assert(r.failed_ends == std::vector<std::string>{"stop_search"});
}

// A round that saw objects is followed by another; one that saw nothing ends the search as an empty belt.
void testEmptyRoundAfterObjectsEndsTheSearch() {
  World w;
  w.detect = [](const std::string&, int n) { return DetectResult{n <= 4, false, false}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  assert(w.detections.size() == 8);
  assert(w.motions.back() == "capture_after_search");
}

// Objects seen but nothing graspable: FAILURE ending at no_graspable_object, no second search.
void testObjectsSeenEndAtNoGraspableObject() {
  World w;
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(!r.belt_empty && r.policy_fault);
  assert(w.detections.size() == 12);
  assert(w.motions.back() == "capture_after_search");
  assert(r.failed_ends == std::vector<std::string>{"no_graspable_object"});
}

// A failed nudge motion: stopped_on_fault, and no capture move after the push stopped.
void testFailedNudgeStopsWhereTheArmIs() {
  World w;
  w.failing_motions = {"nudge_down"};
  w.detect = [](const std::string& name, int) { return DetectResult{true, false, name == "detect_default"}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(r.policy_fault);
  const auto failed = std::find(w.motions.begin(), w.motions.end(), "nudge_down");
  assert(failed != w.motions.end());
  assert(std::next(failed) == w.motions.end());  // nothing moved after the failed push, capture included
  assert(count(w.motions, "capture_after_search") == 0);
  assert(w.detections.size() == 4);              // round 1 only
  assert(r.failed_ends.back() == "stopped_on_fault");
}

// A detection error: stopped_on_fault at once (no other viewpoint), back at the capture pose.
void testDetectionErrorStopsTheRun() {
  World w;
  w.detect = [](const std::string&, int) { return DetectResult{true, true, false}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(w.detections == std::vector<std::string>{"detect_default"});
  assert(w.motions.back() == "capture_after_search");
  assert(r.failed_ends == std::vector<std::string>{"stopped_on_fault"});
}

// A failed return move still ends the run (policy_fault set first, no second search) and is never an empty
// belt, whether the belt looked empty or not.
void testFailedReturnMoveStillEndsTheRun() {
  for (const bool seen : {false, true}) {
    World w;
    w.failing_motions = {"capture_after_search"};
    w.detect = [seen](const std::string&, int) { return DetectResult{seen, false, false}; };
    const Run r = run(w);
    assert(r.status == NodeStatus::FAILURE);
    assert(r.policy_fault && !r.belt_empty);
    assert(w.detections.size() == (seen ? 12u : 4u));
    assert(count(w.motions, "capture_after_search") == 1);
    assert(r.failed_ends == std::vector<std::string>{"capture_move_failed"});
  }
}

// A viewpoint whose move failed never ran its detection: the round is not empty, so no belt_empty.
void testFailedViewpointMoveIsNotAnEmptyBelt() {
  World w;
  w.failing_motions = {"view_previous_pose", "view_left_pose", "view_right_pose"};
  w.detect = [](const std::string&, int) { return DetectResult{false, false, false}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(!r.belt_empty);
  assert(w.detections.size() == 3);   // detect_default once per round
  assert(r.failed_ends == std::vector<std::string>{"no_graspable_object"});
}

// A pick move stopped on contact (e.g. the joint-current guard on descend): back off, skip that object, try
// again; three such attempts end without a fault (no stopped_on_motion_fault), never cycling the viewpoints
// after a motion fault.
void testStoppedDescendBacksOffAndTriesAgain() {
  World w;
  w.failing_motions = {"descend"};
  w.detect = [](const std::string&, int) { return DetectResult{true, false, false, true}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(!r.policy_fault);
  assert(count(w.motions, "descend") == 3);
  assert(count(w.motions, "back_off_up") == 3);
  assert(count(w.motions, "skip_next_time") == 3);
  assert(count(w.motions, "capture_back") == 3);
  assert(w.detections == std::vector<std::string>(3, "detect_default"));
  assert(r.failed_ends.empty());
}

// The back-off move is rejected while the driver reconnects (controller collision stop): it waits and tries
// again, then carries on with the pick cycle.
void testBackOffWaitsForTheDriverToComeBack() {
  World w;
  w.fail_first = {{"descend", 1}, {"back_off_up", 4}};
  w.detect = [](const std::string&, int) { return DetectResult{true, false, false, true}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(!r.policy_fault);
  assert(count(w.motions, "back_off_up") == 5);
  assert(w.delays == 4);
  assert(count(w.motions, "skip_next_time") == 1);
  assert(count(w.motions, "descend") == 2);   // the second attempt picked
  // Only the attempt that holds the object drops it, straight from transit_back; the backed-off one went back to
  // the capture pose instead.
  assert(count(w.motions, "drop_pose") == 1);
  assert(count(w.motions, "capture_back") == 1);
  const std::vector<std::string> tail(w.motions.end() - 4, w.motions.end());
  assert((tail == std::vector<std::string>{"transit_back", "drop_pose", "drop_release", "capture_after_drop"}));
}

// A back-off that never gets up is a fault: the run stops where the arm is, with no viewpoint, return or
// further pick move after it.
void testBackOffThatNeverGetsUpStopsTheRun() {
  World w;
  w.failing_motions = {"descend", "back_off_up"};
  w.detect = [](const std::string&, int) { return DetectResult{true, false, false, true}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(r.policy_fault);
  assert(count(w.motions, "back_off_up") == 60);
  assert(w.motions.back() == "back_off_up");
  assert(w.detections.size() == 1);
  assert(r.failed_ends == std::vector<std::string>{"stopped_on_motion_fault"});
}

// Any other motion failure after the target was found (the return moves, the drop pose from the detection) stops the
// run the same way.
void testFailedPickMotionStopsTheRun() {
  for (const char* motion : {"open_to_width", "transit", "prepare", "transit_back", "drop_pose",
                             "drop_release", "capture_after_drop"}) {
    World w;
    w.failing_motions = {motion};
    w.detect = [](const std::string&, int) { return DetectResult{true, false, false, true}; };
    const Run r = run(w);
    assert(r.status == NodeStatus::FAILURE);
    assert(r.policy_fault);
    assert(w.motions.back() == motion);
    assert(w.detections.size() == 1);
    assert(r.failed_ends == std::vector<std::string>{"stopped_on_motion_fault"});
  }
}

// A backed-off attempt that cannot get back to the capture pose stops the run too.
void testFailedCaptureBackAfterABackOffStopsTheRun() {
  World w;
  w.failing_motions = {"descend", "capture_back"};
  w.detect = [](const std::string&, int) { return DetectResult{true, false, false, true}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(r.policy_fault);
  assert(w.motions.back() == "capture_back");
  assert(count(w.motions, "drop_pose") == 0);
  assert(r.failed_ends == std::vector<std::string>{"stopped_on_motion_fault"});
}

}  // namespace

int main() {
  testEmptyBeltSucceeds();
  testEmptyRoundAfterObjectsEndsTheSearch();
  testObjectsSeenEndAtNoGraspableObject();
  testFailedNudgeStopsWhereTheArmIs();
  testDetectionErrorStopsTheRun();
  testFailedReturnMoveStillEndsTheRun();
  testFailedViewpointMoveIsNotAnEmptyBelt();
  testStoppedDescendBacksOffAndTriesAgain();
  testBackOffWaitsForTheDriverToComeBack();
  testBackOffThatNeverGetsUpStopsTheRun();
  testFailedPickMotionStopsTheRun();
  testFailedCaptureBackAfterABackOffStopsTheRun();
  std::cout << "test_pose6d_pick_end: 11 scenarios passed\n";
  return 0;
}
