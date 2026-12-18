// The end of a pose6d pick search, ticked on the real config/behavior-trees/pose6d_pick.xml with the real
// control nodes (Sequence, Fallback, Retry, RetryUnlessFault, SetBool, CheckBool, Parallel, Repeat,
// ForceSuccess) and stub leaves for every motion, gripper and detection node: a stub motion succeeds
// unless the scenario names it as failing, a stub detection writes objects_seen / fault / nudge_available
// like DetectPose6dTarget does (objects_seen=false first, then the result). No ROS: the tree is built by
// bt_core::XmlParser directly. The tree now loops: Repeat(30) × PickOne clears the whole belt; after
// transit_back a Parallel "drop_and_look" runs detect_next beside the drop; next_transit moves from the
// drop pose to the next target; park_at_capture parks at P after the cap.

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
#include "bt_nodes/control/parallel_node.hpp"
#include "bt_nodes/decorator/force_success_node.hpp"
#include "bt_nodes/decorator/repeat_node.hpp"
#include "bt_nodes/decorator/retry_node.hpp"
#include "realman_bt/retry_unless_fault_node.hpp"

namespace {

using bt_core::NodeStatus;

struct DetectResult {
  bool seen{true};
  bool fault{false};
  bool nudge{false};
  bool found{false};         // a graspable target: the detection succeeds
  std::string object_position;  // written to object_position port on success (empty = do not write)
};

// What the stubs do in one scenario, and what they saw.
struct World {
  std::set<std::string> failing_motions;
  std::map<std::string, int> fail_first;                   // motion -> how many of its first ticks fail
  std::map<std::string, std::set<int>> fail_calls;         // motion -> which of its calls (1-based) fail
  int delays{0};                                           // Delay leaves ticked (instant in this test)
  std::function<DetectResult(const std::string& name, int call)> detect =
      [](const std::string&, int) { return DetectResult{}; };
  std::vector<std::string> motions;             // motion/gripper leaves ticked, in order
  std::vector<std::string> detections;          // detection leaves ticked, in order
  std::vector<std::string> avoid_positions_seen; // avoid_positions each detection saw, in order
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
    auto calls = world->fail_calls.find(name());
    if (calls != world->fail_calls.end() &&
        calls->second.count(static_cast<int>(std::count(world->motions.begin(), world->motions.end(), name())))) {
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
  NodeStatus tick() override {
    const NodeStatus base = MotionStub::tick();
    if (base != NodeStatus::SUCCESS) return base;
    const std::string position = getInput<std::string>("position").value_or("");
    if (!position.empty()) {
      const std::string list = getInput<std::string>("list").value_or("");
      setOutput<std::string>("list", list.empty() ? position : list + ";" + position);
    }
    return NodeStatus::SUCCESS;
  }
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
                        "grasp_pose", "required_opening_m", "grasp_width_m", "drop_joint_degrees",
                        "plan_start_joint_degrees", "holding_object", "captured"});
  }
  NodeStatus tick() override {
    const bool plans = getInput<std::string>("plan_nudge").value_or("false") == "true";
    setOutput<bool>("objects_seen", false);
    if (plans) setOutput<bool>("nudge_available", false);
    world->detections.push_back(name());
    world->avoid_positions_seen.push_back(getInput<std::string>("avoid_positions").value_or(""));
    if (config().port_remap.count("captured")) setOutput<bool>("captured", true);
    const DetectResult result = world->detect(name(), static_cast<int>(world->detections.size()));
    if (result.fault) {
      setOutput<bool>("fault", true);
      return NodeStatus::FAILURE;
    }
    setOutput<bool>("objects_seen", result.seen);
    if (plans && result.nudge) setOutput<bool>("nudge_available", true);
    if (result.found && !result.object_position.empty()) setOutput<std::string>("object_position", result.object_position);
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
                                     "capture_move_failed", "nudge_motion_failed", "stopped_on_motion_fault",
                                     "stopped_no_push_plan"};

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
  factory.registerNodeType<bt_nodes::ParallelNode>("Parallel");
  factory.registerNodeType<bt_nodes::RepeatNode>("Repeat");
  factory.registerNodeType<bt_nodes::ForceSuccessNode>("ForceSuccess");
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

// A belt with `objects` plugs: every detection (the full search, and detect_next taken holding the last lifted one)
// sees and finds a target while fewer than `objects` were lifted; after that the belt looks empty.
std::function<DetectResult(const std::string&, int)> beltWith(int objects) {
  return [objects](const std::string&, int) {
    const bool left = static_cast<int>(count(world->motions, "lift")) < objects;
    return DetectResult{left, false, false, left};
  };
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

// Objects seen but nothing graspable: the search ends at no_graspable_object, the object is stuck, one more
// detection at P plans a push (2026-12-18); with no push plan either the run ends at stopped_no_push_plan.
void testObjectsSeenEndAtNoGraspableObject() {
  World w;
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(!r.belt_empty && r.policy_fault);
  assert(w.detections.size() == 13);
  assert(w.detections.back() == "detect_push_plan");
  assert(w.motions.back() == "push_view_pose");
  assert(count(w.motions, "capture_after_search") == 1);
  assert(count(w.motions, "nudge_push") == 0);
  assert((r.failed_ends == std::vector<std::string>{"no_graspable_object", "stopped_no_push_plan"}));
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
  assert(w.detections.size() == 4);   // detect_default once per round, then the push-planning detection
  assert(w.detections.back() == "detect_push_plan");
  assert(count(w.motions, "nudge_push") == 0);   // it saw nothing to push
  assert((r.failed_ends == std::vector<std::string>{"no_graspable_object", "stopped_no_push_plan"}));
}

// A pick move stopped on contact (e.g. the joint-current guard on descend): back off, skip that object, try
// again; three such attempts end without a fault (no stopped_on_motion_fault), never cycling the viewpoints
// after a motion fault. The object is then stuck: 2 push rounds (2026-12-18), each planned at P; here the
// planning detection finds a graspable target, so nothing is pushed and PickOne simply runs again.
void testStoppedDescendBacksOffAndTriesAgain() {
  World w;
  w.failing_motions = {"descend"};
  w.detect = [](const std::string&, int) { return DetectResult{true, false, false, true}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(!r.policy_fault && !r.belt_empty);
  assert(count(w.motions, "descend") == 9);
  assert(count(w.motions, "back_off_up") == 9);
  assert(count(w.motions, "skip_next_time") == 9);
  assert(count(w.motions, "capture_back") == 9);
  assert(count(w.motions, "push_view_pose") == 2);
  assert(count(w.motions, "nudge_push") == 0);
  std::vector<std::string> expected(3, "detect_default");
  expected.push_back("detect_push_plan");
  expected.insert(expected.end(), 3, "detect_default");
  expected.push_back("detect_push_plan");
  expected.insert(expected.end(), 3, "detect_default");
  assert(w.detections == expected);
  assert(r.failed_ends.empty());
}

// 2026-12-18: three failed grasps on one object, then one push planned at P (failed_object), then PickOne again
// picks it; the belt is then empty.
void testStuckObjectIsPushedAndPickedAgain() {
  World w;
  w.fail_calls = {{"descend", {1, 2, 3}}};
  w.detect = [](const std::string& name, int) {
    if (name == "detect_push_plan") return DetectResult{true, false, true, false};
    const bool left = count(world->motions, "lift") < 1;
    return DetectResult{left, false, false, left, "0.1,0.2,0.3"};
  };
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  assert(count(w.detections, "detect_push_plan") == 1);
  assert(count(w.motions, "nudge_push") == 1);
  assert(count(w.motions, "descend") == 4);
  assert(count(w.motions, "drop_pose") == 1);
  // The push comes after the third back-off and before the fourth descend.
  const auto push = std::find(w.motions.begin(), w.motions.end(), "nudge_push");
  assert(std::count(w.motions.begin(), push, "back_off_up") == 3);
  assert(std::count(w.motions.begin(), push, "descend") == 3);
  // The push is planned with the object's failed positions (pushed first); the retried PickOne starts with an
  // empty avoid list again.
  const auto plan = std::find(w.detections.begin(), w.detections.end(), "detect_push_plan");
  const auto index = static_cast<std::size_t>(plan - w.detections.begin());
  assert(w.avoid_positions_seen[index] == "0.1,0.2,0.3;0.1,0.2,0.3;0.1,0.2,0.3");
  assert(w.avoid_positions_seen[index + 1].empty());
}

// The object stays stuck through both push rounds: exactly 2 pushes, then the run ends FAILURE (no fault,
// not an empty belt).
void testObjectStuckAfterTwoPushesEndsTheRun() {
  World w;
  w.failing_motions = {"descend"};
  w.detect = [](const std::string& name, int) {
    return name == "detect_push_plan" ? DetectResult{true, false, true, false} : DetectResult{true, false, false, true};
  };
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(!r.belt_empty && !r.policy_fault);
  assert(count(w.detections, "detect_push_plan") == 2);
  assert(count(w.motions, "nudge_push") == 2);
  assert(count(w.motions, "descend") == 9);
  assert(count(w.motions, "drop_pose") == 0);
}

// Nothing graspable anywhere (no_graspable, not a fault): pushed, then the object is picked.
void testNothingGraspableIsPushedAndPicked() {
  World w;
  w.detect = [](const std::string& name, int) {
    if (name == "detect_push_plan") return DetectResult{true, false, true, false};
    const bool left = count(world->motions, "lift") < 1;
    const bool pushed = count(world->motions, "nudge_push") > 0;
    return DetectResult{left, false, false, left && pushed};
  };
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  assert(count(w.detections, "detect_push_plan") == 1);
  assert(count(w.motions, "nudge_push") == 1);
  assert(count(w.motions, "drop_pose") == 1);
  assert(count(w.motions, "back_off_up") == 0);
  // The first search ran its 3 rounds (12 detections) before the push was planned.
  const auto plan = std::find(w.detections.begin(), w.detections.end(), "detect_push_plan");
  assert(plan - w.detections.begin() == 12);
}

// The back-off move is rejected while the driver reconnects (controller collision stop): it waits and tries
// again, then carries on with the pick cycle.
void testBackOffWaitsForTheDriverToComeBack() {
  World w;
  w.fail_first = {{"descend", 1}, {"back_off_up", 4}};
  w.detect = beltWith(1);
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  assert(count(w.motions, "back_off_up") == 5);
  assert(w.delays == 4);
  assert(count(w.motions, "skip_next_time") == 1);
  assert(count(w.motions, "descend") == 2);   // the second attempt picked
  assert(count(w.motions, "drop_pose") == 1);
  assert(count(w.motions, "capture_back") == 1);
  const auto drop = std::find(w.motions.begin(), w.motions.end(), "drop_pose");
  assert((std::vector<std::string>(drop - 1, drop + 3) ==
          std::vector<std::string>{"transit_back", "drop_pose", "drop_release", "capture_after_drop"}));
  assert(w.motions.back() == "capture_after_search");
  assert(r.failed_ends == std::vector<std::string>{"stop_search"});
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
  struct Case { const char* motion; int objects; std::size_t detections; };
  for (const Case c : {Case{"open_to_width", 1, 1}, Case{"transit", 1, 1}, Case{"prepare", 1, 1},
                       Case{"transit_back", 1, 1}, Case{"drop_pose", 1, 2}, Case{"drop_release", 1, 2},
                       Case{"capture_after_drop", 1, 2}, Case{"next_transit", 2, 2}}) {
    World w;
    w.failing_motions = {c.motion};
    w.detect = beltWith(c.objects);
    const Run r = run(w);
    assert(r.status == NodeStatus::FAILURE);
    assert(r.policy_fault);
    assert(w.motions.back() == c.motion);
    assert(w.detections.size() == c.detections);
    assert(r.failed_ends == std::vector<std::string>{"stopped_on_motion_fault"});
    assert(count(w.detections, "detect_push_plan") == 0);  // a fault never pushes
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

// Three plugs: the first is found by the full search, the next two by the photo at the transit pose; the photo
// taken holding the third finds nothing, so the arm returns to P and one empty round ends the run.
void testThreeObjectsAreClearedInOneRun() {
  World w;
  w.detect = beltWith(3);
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  assert((w.detections == std::vector<std::string>{"detect_default", "detect_next", "detect_next", "detect_next",
                                                   "detect_default", "detect_previous", "detect_left",
                                                   "detect_right"}));
  assert(count(w.motions, "drop_pose") == 3);
  assert(count(w.motions, "next_transit") == 2);
  assert(count(w.motions, "capture_after_drop") == 1);
  assert(w.motions.back() == "capture_after_search");
  assert(r.failed_ends == std::vector<std::string>{"stop_search"});
}

// The transit-pose photo finds no grasp: back to P after every drop and search there.
void testNoNextTargetGoesBackToTheFullSearch() {
  World w;
  const auto belt = beltWith(2);
  w.detect = [belt](const std::string& name, int n) {
    return name == "detect_next" ? DetectResult{true, false, false, false} : belt(name, n);
  };
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  assert((w.detections == std::vector<std::string>{"detect_default", "detect_next", "detect_default", "detect_next",
                                                   "detect_default", "detect_previous", "detect_left",
                                                   "detect_right"}));
  assert(count(w.motions, "next_transit") == 0);
  assert(count(w.motions, "capture_after_drop") == 2);
}

// The pick of a next target fails (empty jaws): back off, back to P, and the retry searches there.
void testFailedPickOfANextTargetSearchesAgain() {
  World w;
  w.detect = beltWith(2);
  w.fail_calls = {{"descend", {2}}};
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  assert(count(w.motions, "next_transit") == 1);
  assert(count(w.motions, "capture_back") == 1);
  assert(count(w.motions, "drop_pose") == 2);
  assert((w.detections == std::vector<std::string>{"detect_default", "detect_next", "detect_default", "detect_next",
                                                   "detect_default", "detect_previous", "detect_left",
                                                   "detect_right"}));
}

// A detection error at the transit pose: the drop finishes, the arm returns to P, the run stops at stopped_on_fault.
void testDetectionErrorWhileDroppingStopsAfterTheDrop() {
  World w;
  const auto belt = beltWith(3);
  w.detect = [belt](const std::string& name, int n) {
    return name == "detect_next" ? DetectResult{true, true, false, false} : belt(name, n);
  };
  const Run r = run(w);
  assert(r.status == NodeStatus::FAILURE);
  assert(r.policy_fault && !r.belt_empty);
  assert(w.detections.size() == 2);
  const std::vector<std::string> tail(w.motions.end() - 3, w.motions.end());
  assert((tail == std::vector<std::string>{"drop_pose", "drop_release", "capture_after_drop"}));
  assert(r.failed_ends == std::vector<std::string>{"stopped_on_fault"});
}

// Every detection finds a target: the run stops after 30 picks and parks at P.
void testThirtyPicksEndAtTheCapturePose() {
  World w;
  w.detect = [](const std::string&, int) { return DetectResult{true, false, false, true}; };
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(!r.belt_empty);
  assert(count(w.motions, "drop_pose") == 30);
  assert(count(w.motions, "next_transit") == 29);
  assert(w.detections.size() == 31);
  assert(w.motions.back() == "park_at_capture");
  assert(r.failed_ends.empty());
}

// Pick 1 attempt 1 fails (back-off), remembers the object position in failed_positions; that
// position is visible to remaining attempts inside pick 1 (same PickOne). Pick 2 starts a new
// PickOne, so pick_one_reset clears failed_positions to "" before RetryUnlessFault, meaning the
// backed-off position from pick 1 is NOT in avoid_positions for pick 2's detection.
void testFailedPositionsResetBetweenPicks() {
  static const std::string kObjectPos = "0.42,0.0,0.05";
  World w;
  // Two objects at the same representative position: pick 1 backs off (descend fails on call 1),
  // then succeeds on call 2; pick 2 also succeeds; the final drop finds no next target.
  w.detect = [](const std::string& name, int) {
    const bool left = static_cast<int>(count(world->motions, "lift")) < 2;
    return DetectResult{left, false, false, left, left ? kObjectPos : ""};
  };
  // descend fails on call 1 (pick 1 attempt 1 -> back-off); succeeds on call 2 (pick 1 attempt 2).
  w.fail_calls = {{"descend", {1}}};
  const Run r = run(w);
  assert(r.status == NodeStatus::SUCCESS);
  assert(r.belt_empty);
  // skip_next_time ran once (the back-off in pick 1 attempt 1 set failed_positions to kObjectPos).
  assert(count(w.motions, "skip_next_time") == 1);
  // Within pick 1 attempt 2, avoid_positions is still kObjectPos (not yet reset for pick 1).
  // After pick 1 completes (pick_one_reset fires before pick 2's RetryUnlessFault), pick 2's
  // detect_default sees avoid_positions="" — the key assertion of this test.
  // detections[0]: detect_default, pick 1 attempt 1 → avoid_positions="" (before back-off)
  // detections[1]: detect_default, pick 1 attempt 2 → avoid_positions=kObjectPos (from back-off)
  // detections[2]: detect_next, pick 1 drop    → avoid_positions=kObjectPos
  // detections[3]: detect_next, pick 2 drop    → avoid_positions="" (pick 2 reset at start)
  // detections[4..7]: full search for pick 3   → avoid_positions="" (pick 3 reset at start)
  assert(w.avoid_positions_seen[0].empty());                       // pick 1 attempt 1 starts fresh
  assert(w.avoid_positions_seen[1] == kObjectPos);                 // pick 1 attempt 2 sees back-off
  assert(w.avoid_positions_seen[3].empty());                       // pick 2 reset clears it
  assert(r.failed_ends == std::vector<std::string>{"stop_search"});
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
  testThreeObjectsAreClearedInOneRun();
  testNoNextTargetGoesBackToTheFullSearch();
  testFailedPickOfANextTargetSearchesAgain();
  testDetectionErrorWhileDroppingStopsAfterTheDrop();
  testThirtyPicksEndAtTheCapturePose();
  testFailedPositionsResetBetweenPicks();
  testStuckObjectIsPushedAndPickedAgain();
  testObjectStuckAfterTwoPushesEndsTheRun();
  testNothingGraspableIsPushedAndPicked();
  std::cout << "test_pose6d_pick_end: 21 scenarios passed\n";
  return 0;
}
