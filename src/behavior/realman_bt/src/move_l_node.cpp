#include "realman_bt/move_l_node.hpp"

#include <cmath>
#include <sstream>
#include <stdexcept>

namespace realman_bt {

std::array<double, 7> parsePose(const std::string& text) {
  std::array<double, 7> pose{};
  std::stringstream stream(text);
  std::string item;
  size_t index = 0;
  while (std::getline(stream, item, ',')) {
    if (index >= pose.size() || item.empty()) {
      throw std::invalid_argument("pose must be x,y,z,qw,qx,qy,qz (seven values)");
    }
    size_t used = 0;
    pose[index] = std::stod(item, &used);
    if (!std::isfinite(pose[index])) throw std::invalid_argument("pose must contain finite values");
    ++index;
  }
  if (index != pose.size()) throw std::invalid_argument("pose must be x,y,z,qw,qx,qy,qz (seven values)");
  const double norm = std::sqrt(pose[3] * pose[3] + pose[4] * pose[4] + pose[5] * pose[5] + pose[6] * pose[6]);
  if (std::abs(norm - 1.0) > 1e-3) throw std::invalid_argument("pose quaternion must have unit length");
  for (size_t i = 3; i < 7; ++i) pose[i] /= norm;
  return pose;
}

bt_core::PortsList MoveLNode::providedPorts() {
  return bt_core::makePorts(
      bt_core::InputPort<std::string>("arm_id", "r", "RealMan arm namespace: l, m, or r"),
      bt_core::InputPort<bool>("dry_run", "true", "Validate without sending a motion goal"),
      bt_core::InputPort<std::string>("pose", "", "Target TCP pose x,y,z,qw,qx,qy,qz (m), e.g. {grasp_pose}"),
      bt_core::InputPort<std::string>("reference_name", "cell",
                                      "Work frame the pose is in; cell is the identity frame on every arm"),
      bt_core::InputPort<double>("offset_z_m", "0", "Added to the pose's z before the move, metres (e.g. 0.003 to set an object down)"),
      bt_core::InputPort<double>("offset_tool_z_m", "0",
                                 "Moves the target along its own tool z axis, metres; negative = back along the "
                                 "approach (e.g. -0.03 stops 30 mm before a grasp pose, on the same straight line)"),
      bt_core::InputPort<int>("velocity_percent", "10", "MoveL velocity ratio [1, 100]"),
      bt_core::InputPort<std::string>("current_limits_ma", "",
                                      "Six joint-current limits in mA (absolute); empty = no current guard"),
      bt_core::InputPort<double>("current_sustain_sec", "0.2",
                                 "How long a joint must stay above its limit before the motion is stopped"),
      bt_core::InputPort<double>("timeout_sec", "30", "Action timeout in seconds"),
      bt_core::InputPort<double>("goal_response_timeout_sec", "5",
                                 "MoveJ only: with the goal neither accepted nor rejected after this long and the arm "
                                 "already at the target joints, finish SUCCESS (lost goal response)"));
}

bool MoveLNode::readGoal(Action::Goal* goal) {
  if (goal == nullptr) return false;
  label_ = "MoveL";
  const std::string arm_id = getInput<std::string>("arm_id").value_or("");
  if (arm_id != "l" && arm_id != "m" && arm_id != "r") {
    throw std::invalid_argument("arm_id must be l, m, or r");
  }
  const std::string pose_text = getInput<std::string>("pose").value_or("");
  const auto pose = unresolvedInDryRun("pose", pose_text) ? std::array<double, 7>{0, 0, 0, 1, 0, 0, 0}
                                                          : parsePose(pose_text);
  const std::string reference = getInput<std::string>("reference_name").value_or("cell");
  if (reference.empty()) throw std::invalid_argument("reference_name must not be empty");
  const double offset_z = getInput<double>("offset_z_m").value_or(0.0);
  if (!std::isfinite(offset_z) || std::abs(offset_z) > 0.2) throw std::invalid_argument("offset_z_m must be within 0.2 m");
  const double offset_tool = getInput<double>("offset_tool_z_m").value_or(0.0);
  if (!std::isfinite(offset_tool) || std::abs(offset_tool) > 0.2) {
    throw std::invalid_argument("offset_tool_z_m must be within 0.2 m");
  }
  // Tool z axis = third column of R(q), q = (w, x, y, z) already normalised by parsePose.
  const double qw = pose[3], qx = pose[4], qy = pose[5], qz = pose[6];
  const std::array<double, 3> tool_z{2.0 * (qx * qz + qw * qy), 2.0 * (qy * qz - qw * qx),
                                     1.0 - 2.0 * (qx * qx + qy * qy)};
  const int velocity = getInput<int>("velocity_percent").value_or(10);
  timeout_sec_ = getInput<double>("timeout_sec").value_or(30.0);
  if (velocity < 1 || velocity > 100) throw std::invalid_argument("velocity_percent must be in [1, 100]");
  if (!std::isfinite(timeout_sec_) || timeout_sec_ <= 0.0) {
    throw std::invalid_argument("timeout_sec must be positive");
  }

  goal->command = Action::Goal::MOVEL;
  goal->reference_type = Action::Goal::WORK;
  goal->reference_name = reference;
  goal->pose_position_m = {pose[0] + offset_tool * tool_z[0], pose[1] + offset_tool * tool_z[1],
                           pose[2] + offset_tool * tool_z[2] + offset_z};
  goal->pose_quaternion_wxyz = {pose[3], pose[4], pose[5], pose[6]};
  goal->velocity_percent = static_cast<uint32_t>(velocity);
  goal->blend_radius_percent = 0;
  goal->connect = false;
  goal->timeout_sec = static_cast<float>(timeout_sec_);
  action_name_ = "/" + arm_id + "/execute_motion";
  return true;
}

}  // namespace realman_bt
