"""The motion a detection hands back, checked before a candidate is accepted.

Execution order (all in the arm's BASE frame, tool tcpgrip):
  capture pose --MoveJ--> transit --MoveJ--> prepare --MoveL--> grasp
  ... grasp --MoveL--> prepare --MoveJ--> transit --MoveJ--> drop --MoveJ--> capture (when the profile has drop_joint_degrees; that return path is checked too)

* transit: the prepare TCP raised ``transit_lift_m`` along BASE +z, IK seeded from the prepare solution, so the
  long swing from the capture pose happens high above the work surface;
* approach: ``approach_steps`` IK solutions along the straight prepare -> grasp line, each seeded from the
  previous one. The chain proves a MoveL stays on one IK branch (no joint jumps over
  ``approach_max_joint_step_deg``) and its last solution becomes the returned grasp joints. The chain must also
  keep J5 at least ``wrist_singularity_margin_deg`` from 0 (and not cross 0 between two solutions): near the wrist
  singularity a straight line needs J4/J6 to spin, and the controller aborts the MoveL (SJD 2026-12-16 runs 63/64,
  J5 21.0 -> 3.2 and 16.9 -> -2.8 deg, the only 2 of 20 accepted targets that day that came this close);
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


WRIST_JOINT = 4  # J5: the RM65 wrist singularity is at J5 = 0


def wrist_singularity_distance_deg(chain) -> tuple[float, int]:
    """(smallest |J5| along a joint chain, index of that solution). A sign change of J5 between two neighbouring
    solutions means the straight line between them passes J5 = 0: distance 0 at the later one."""
    best, where = math.inf, 0
    for index, joints in enumerate(chain):
        value = float(joints[WRIST_JOINT])
        distance = abs(value)
        if index and value * float(chain[index - 1][WRIST_JOINT]) < 0:
            distance = 0.0
        if distance < best:
            best, where = distance, index
    return best, where


def _rotation_angle_deg(Ra, Rb) -> float:
    cosine = (np.trace(Ra.T @ Rb) - 1.0) / 2.0
    return math.degrees(math.acos(min(1.0, max(-1.0, cosine))))


class MotionPlanner:
    def __init__(self, config, scene, ik_port, T_base_camera, T_flange_tcp, start_joint_degrees, joint_limits_degrees,
                 drop_joint_degrees=None):
        self.config = config
        self.scene = scene
        self.ik_port = ik_port
        self.T_base_camera = rigid(T_base_camera)
        self.T_flange_tcp = rigid(T_flange_tcp)
        self.tool_length_m = float(self.T_flange_tcp[2, 3])
        self.start = [float(v) for v in start_joint_degrees]
        self.minimum, self.maximum = ([float(v) for v in limits] for limits in joint_limits_degrees)
        self._plans = {}                        # plan() answers for this capture (a later profile re-asks them)
        # Held object's way out (2026-12-17): grasp -> prepare -> transit -> drop -> start. The approach chain
        # already covers prepare <-> transit; the return check adds transit -> drop -> start.
        # The return leg ends at self.start (the given plan start, which is the drop pose when the caller
        # passes plan_start_joint_degrees, or the capture-time joints when it does not). After a side-view
        # MoveJ the capture-time joints differ from the default capture pose in J1.
        self.drop = None if drop_joint_degrees is None else [float(v) for v in drop_joint_degrees]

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
        distance, step = wrist_singularity_distance_deg(chain)
        if distance < config["wrist_singularity_margin_deg"]:
            return None, "APPROACH_WRIST_SINGULARITY", {"approach_step": step, "wrist_j5_min_abs_deg": distance}

        transit_pose = prepare.copy()
        transit_pose[2, 3] += config["transit_lift_m"]
        result = self._solve(transit_pose, chain[0])
        failure = self._failure(result)
        if failure is not False:
            reason, details = failure
            return None, reason or "TRANSIT_IK_UNREACHABLE", details
        transit = [float(v) for v in result["joint_solution_degrees"]]

        clearance = path_clearance(self.scene, [self.start, transit] + chain, config)
        checked_poses = clearance["checked_poses"]
        return_path = False
        if self.drop is not None:
            back = path_clearance(self.scene, [transit, self.drop, self.start], config)
            checked_poses += back["checked_poses"]
            if back["clearance_m"] < clearance["clearance_m"]:
                clearance, return_path = back, True
        details = {"arm_clearance_m": clearance["clearance_m"], "own_part": clearance["own_part"],
                   "obstacle": clearance["obstacle"], "segment": clearance["segment"],
                   "at_joint_degrees": clearance["joint_degrees"], "return_path": return_path}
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
            "checked_poses": checked_poses,
            "return_checked": self.drop is not None,
            **details,
        }, None, {}

    def plan_waypoints(self, poses_base, *, transit_lift_m=None):
        """Checked capture -> transit -> poses_base[0] (MoveJ) -> each next pose (MoveL) -> transit -> capture.
        ``transit_lift_m`` overrides ``config['transit_lift_m']``; when 0, ``poses_base[0]`` itself is the transit
        pose (useful for nudge paths whose ``above`` pose is already lifted above the belt).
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
            segment_start = len(chain) - 1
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
            distance, step = wrist_singularity_distance_deg(chain[segment_start:])
            if distance < config["wrist_singularity_margin_deg"]:
                return None, "WAYPOINT_WRIST_SINGULARITY", {"waypoint": index, "step": step,
                                                            "wrist_j5_min_abs_deg": distance}
            waypoints.append(chain[-1])

        lift_m = float(config["transit_lift_m"] if transit_lift_m is None else transit_lift_m)
        transit_pose = poses[0].copy()
        if lift_m > 0.0:
            transit_pose[2, 3] += lift_m
            result = self._solve(transit_pose, chain[0])
            failure = self._failure(result)
            if failure is not False:
                reason, details = failure
                return None, reason or "TRANSIT_IK_UNREACHABLE", details
            transit = [float(v) for v in result["joint_solution_degrees"]]
            checked_path = [self.start, transit] + chain + [transit, self.start]
        else:
            transit = list(chain[0])
            # No separate transit above poses[0]: verify direct capture -> above -> ... -> up -> capture.
            checked_path = [self.start] + chain + [self.start]

        clearance = path_clearance(self.scene, checked_path, config)
        details = {"arm_clearance_m": clearance["clearance_m"], "own_part": clearance["own_part"],
                   "obstacle": clearance["obstacle"], "segment": clearance["segment"],
                   "at_joint_degrees": clearance["joint_degrees"]}
        if not clearance["clearance_m"] >= config["minimum_clearance_m"]:
            return None, "ARM_PATH_COLLISION", details
        position, quaternion = to_pose(transit_pose)
        return {"transit_joint_degrees": transit, "transit_position_m": [float(v) for v in position],
                "transit_quaternion_wxyz": [float(v) for v in quaternion], "waypoint_joint_degrees": waypoints,
                **details}, None, {}
