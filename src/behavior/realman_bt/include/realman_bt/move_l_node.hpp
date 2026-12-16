#pragma once

#include <array>
#include <string>

#include "realman_bt/move_j_node.hpp"

namespace realman_bt {

// Straight-line TCP move (ExecuteMotion MOVEL) to a pose in the format DetectPose6dTarget writes:
// "x,y,z,qw,qx,qy,qz", metres, in the arm base. Everything after the goal (wait for the server, timeout,
// cancel, halt hand-off, dry run) is MoveJNode's. offset_z_m shifts the target along base z, e.g. to set an object down
// a few millimetres above the height it was picked at.
//
// reference_type/reference_name pick the frame the controller reads the pose in. The default WORK "cell" is the
// identity work frame on every arm (config/ros/realman_coordinates.yaml), so a base pose is used as it is; the
// driver rejects a reference that is not the controller's active frame.
class MoveLNode final : public MoveJNode {
 public:
  using MoveJNode::MoveJNode;

  static bt_core::PortsList providedPorts();

 protected:
  bool readGoal(Action::Goal* goal) override;
};

// Parses "x,y,z,qw,qx,qy,qz" (7 finite numbers, quaternion of unit length within 1e-3, normalised).
// Throws std::invalid_argument otherwise.
std::array<double, 7> parsePose(const std::string& text);

}  // namespace realman_bt
