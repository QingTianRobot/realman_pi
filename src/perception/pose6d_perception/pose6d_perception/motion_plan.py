"""The motion a detection hands back, checked before a candidate is accepted.

Execution order (all in the arm's BASE frame, tool tcpgrip):
  capture pose --MoveJ--> transit --MoveJ--> prepare --MoveL--> grasp

* transit: the prepare TCP raised ``transit_lift_m`` along BASE +z, IK seeded from the prepare solution, so the
  long swing from the capture pose happens high above the work surface;
* approach: ``approach_steps`` IK solutions along the straight prepare -> grasp line, each seeded from the
  previous one. The chain proves a MoveL stays on one IK branch (no joint jumps over
  ``approach_max_joint_step_deg``) and its last solution becomes the returned grasp joints;
* clearance: ``arm_clearance.path_clearance`` over the whole joint path against the other arms.

A candidate that fails any step is rejected with a reason and screening moves on to the next one.

``plan_waypoints`` extends this to a multi-segment Cartesian path:
  capture --MoveJ--> transit (above poses[0]) --MoveJ--> poses[0] --MoveL--> poses[1] --MoveL--> ... --MoveJ--> transit --MoveJ--> capture.
"""

import copy
import math

import numpy as np

from .arm_clearance import path_clearance, straight_line_deviation
from .frames import to_pose
from .geometry import rigid


def _rotation_angle_deg(Ra, Rb) -> float:
    cosine = (np.trace(Ra.T @ Rb) - 1.0) / 2.0
    return math.degrees(math.acos(min(1.0, max(-1.0, cosine))))


class MotionPlanner:
    def __init__(self, config, scene, ik_port, T_base_camera, T_flange_tcp, start_joint_degrees, joint_limits_degrees):
        self.config = config
        self.scene = scene
        self.ik_port = ik_port
        self.T_base_camera = rigid(T_base_camera)
        self.T_flange_tcp = rigid(T_flange_tcp)
        self.tool_length_m = float(self.T_flange_tcp[2, 3])
        self.start = [float(v) for v in start_joint_degrees]
        self.minimum, self.maximum = ([float(v) for v in limits] for limits in joint_limits_degrees)
        self._plans = {}                        # plan() answers for this capture (a later profile re-asks them)

    def _solve(self, T_base_tcp, seed):
        T_camera_tcp = np.linalg.inv(self.T_base_camera) @ T_base_tcp
        return self.ik_port.solve_preferred(self.T_base_camera, T_camera_tcp, self.T_flange_tcp, list(seed),
                                            self.minimum, self.maximum, [1.0] * 6)

    @staticmethod
    def _failure(result):
        """None when solved; otherwise (reason, details) for an unchecked or unreachable solution."""
        if result.get("checked") is not True or type(result.get("reachable")) is not bool:
            return "GRASP_CHECK_UNAVAILABLE", {"check_errors": [result.get("reason") or "IK_UNAVAILABLE"]}
        if result["reachable"] is not True:
            return None, {"ik_reason": result.get("reason")}
        return False

    def plan(self, T_camera_prepare_tcp, T_camera_grasp_tcp, prepare_joint_degrees):
        """(plan, None, {}) or (None, reason, details). The same question asked again (a second screening profile
        re-checks the same grasp) is answered from memory, as a copy, unless it depended on an unchecked IK
        answer."""
        key = (rigid(T_camera_prepare_tcp).tobytes(), rigid(T_camera_grasp_tcp).tobytes(),
               tuple(float(v) for v in prepare_joint_degrees))
        if key in self._plans:
            return copy.deepcopy(self._plans[key])
        answer = self._plan(T_camera_prepare_tcp, T_camera_grasp_tcp, prepare_joint_degrees)
        if answer[1] != "GRASP_CHECK_UNAVAILABLE":
            self._plans[key] = copy.deepcopy(answer)
        return answer

    def _plan(self, T_camera_prepare_tcp, T_camera_grasp_tcp, prepare_joint_degrees):
        config = self.config
        prepare = rigid(self.T_base_camera @ rigid(T_camera_prepare_tcp))
        grasp = rigid(self.T_base_camera @ rigid(T_camera_grasp_tcp))
        if _rotation_angle_deg(prepare[:3, :3], grasp[:3, :3]) > 1.0:
            return None, "APPROACH_NOT_LINEAR", {}

        chain = [[float(v) for v in prepare_joint_degrees]]
        for k in range(1, config["approach_steps"] + 1):
            target = grasp.copy()
            target[:3, 3] = prepare[:3, 3] + (grasp[:3, 3] - prepare[:3, 3]) * k / config["approach_steps"]
            result = self._solve(target, chain[-1])
            failure = self._failure(result)
            if failure is not False:
                reason, details = failure
                return None, reason or "APPROACH_IK_UNREACHABLE", {**details, "approach_step": k}
            joints = [float(v) for v in result["joint_solution_degrees"]]
            jump = float(np.max(np.abs(np.subtract(joints, chain[-1]))))
            if jump > config["approach_max_joint_step_deg"]:
                return None, "APPROACH_BRANCH_JUMP", {"approach_step": k, "joint_jump_deg": jump}
            chain.append(joints)

        transit_pose = prepare.copy()
        transit_pose[2, 3] += config["transit_lift_m"]
        result = self._solve(transit_pose, chain[0])
        failure = self._failure(result)
        if failure is not False:
            reason, details = failure
            return None, reason or "TRANSIT_IK_UNREACHABLE", details
        transit = [float(v) for v in result["joint_solution_degrees"]]

        clearance = path_clearance(self.scene, [self.start, transit] + chain, config)
        details = {"arm_clearance_m": clearance["clearance_m"], "own_part": clearance["own_part"],
                   "obstacle": clearance["obstacle"], "segment": clearance["segment"],
                   "at_joint_degrees": clearance["joint_degrees"]}
        if not clearance["clearance_m"] >= config["minimum_clearance_m"]:
            return None, "ARM_PATH_COLLISION", details
        position, quaternion = to_pose(transit_pose)
        return {
            "transit_joint_degrees": transit,
            "transit_position_m": [float(v) for v in position],
            "transit_quaternion_wxyz": [float(v) for v in quaternion],
            "approach_joint_degrees": chain,
            "grasp_joint_degrees": chain[-1],
            "movej_approach_deviation_m": straight_line_deviation(chain[0], chain[-1], self.tool_length_m,
                                                                  config["dh"]),
            "checked_poses": clearance["checked_poses"],
            **details,
        }, None, {}

    def plan_waypoints(self, poses_base):
        """Checked capture -> transit -> poses_base[0] (MoveJ) -> each next pose (MoveL) -> transit -> capture.
        (plan, None, {}) or (None, reason, details)."""
        config = self.config
        poses = [rigid(pose) for pose in poses_base]
        result = self._solve(poses[0], self.start)
        failure = self._failure(result)
        if failure is not False:
            reason, details = failure
            return None, reason or "WAYPOINT_IK_UNREACHABLE", {**details, "waypoint": 0}
        chain = [[float(v) for v in result["joint_solution_degrees"]]]
        waypoints = [chain[0]]
        for index in range(1, len(poses)):
            start, end = poses[index - 1], poses[index]
            for k in range(1, config["approach_steps"] + 1):
                target = end.copy()
                target[:3, 3] = start[:3, 3] + (end[:3, 3] - start[:3, 3]) * k / config["approach_steps"]
                result = self._solve(target, chain[-1])
                failure = self._failure(result)
                if failure is not False:
                    reason, details = failure
                    return None, reason or "WAYPOINT_IK_UNREACHABLE", {**details, "waypoint": index, "step": k}
                joints = [float(v) for v in result["joint_solution_degrees"]]
                jump = float(np.max(np.abs(np.subtract(joints, chain[-1]))))
                if jump > config["approach_max_joint_step_deg"]:
                    return None, "WAYPOINT_BRANCH_JUMP", {"waypoint": index, "step": k, "joint_jump_deg": jump}
                chain.append(joints)
            waypoints.append(chain[-1])

        transit_pose = poses[0].copy()
        transit_pose[2, 3] += config["transit_lift_m"]
        result = self._solve(transit_pose, chain[0])
        failure = self._failure(result)
        if failure is not False:
            reason, details = failure
            return None, reason or "TRANSIT_IK_UNREACHABLE", details
        transit = [float(v) for v in result["joint_solution_degrees"]]

        clearance = path_clearance(self.scene, [self.start, transit] + chain + [transit, self.start], config)
        details = {"arm_clearance_m": clearance["clearance_m"], "own_part": clearance["own_part"],
                   "obstacle": clearance["obstacle"], "segment": clearance["segment"],
                   "at_joint_degrees": clearance["joint_degrees"]}
        if not clearance["clearance_m"] >= config["minimum_clearance_m"]:
            return None, "ARM_PATH_COLLISION", details
        position, quaternion = to_pose(transit_pose)
        return {"transit_joint_degrees": transit, "transit_position_m": [float(v) for v in position],
                "transit_quaternion_wxyz": [float(v) for v in quaternion], "waypoint_joint_degrees": waypoints,
                **details}, None, {}
