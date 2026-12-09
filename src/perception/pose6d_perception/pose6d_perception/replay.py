"""Re-run table screening offline from a debug bundle: ``python3 -m pose6d_perception.replay <bundle_dir>``.

Reads ``report.json`` (object id, per-instance WAPR poses) and ``depth.npz`` (depth, K, T_base_camera, SAM
masks), loads the config tree and models like the node does, and prints one JSON line per reliable instance:
covered check, rejection counts and the chosen grasp. IK is not available offline: every IK call answers
reachable, so the result shows what the depth, bin and ranking stages decide. Use it on the Mac to tune
``grasp_collision`` tolerances against real pile scenes copied from the robot.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np

from .config import load_served_settings
from .ik import DriverIkPort
from .pipeline import _enabled_table, _screen_table_instance

OFFLINE_IK = DriverIkPort(lambda position, quaternion, seed: (True, 0, [0.0] * 6, "offline"))


def load_bundle(bundle_dir):
    """(report, obs, arm_id) from a bundle written by ``debug_bundle.write_bundle``."""
    bundle = Path(bundle_dir)
    report = json.loads((bundle / "report.json").read_text(encoding="utf-8"))
    with np.load(bundle / "depth.npz") as data:
        ids = [str(value) for value in data["instance_ids"]]
        obs = {"depth_m": data["depth_m"].astype(np.float32), "K": data["K"].copy(),
               "T_base_camera": data["T_base_camera"].copy(),
               "joint_positions_rad": data["joint_positions_rad"].tolist(),
               "instances": {iid: {"mask": data[f"mask_{index}"].copy()} for index, iid in enumerate(ids)}}
        arm = str(data["arm_id"])
    return report, obs, arm


def replay(bundle_dir, settings) -> list:
    report, obs, _ = load_bundle(bundle_dir)
    model = settings.models[report["object_id"]]
    table, problem = _enabled_table(model)
    if table is None:
        raise ValueError(f"no enabled grasp table for {report['object_id']}: {problem}")
    results = []
    for row in report.get("instances") or []:
        if row.get("pose_reliable") is not True or not row.get("pose_camera_object"):
            continue
        item = {"instance_id": row["instance_id"], "pose_camera_object": row["pose_camera_object"]}
        candidates, rejected, stats = _screen_table_instance(item, obs, table, settings, OFFLINE_IK, model)
        results.append({"instance_id": row["instance_id"], "covered": stats.get("covered"),
                        "rejected_by": dict(stats.get("rejected_by") or {}),
                        "reasons": sorted({str(r.get("reason")) for r in rejected}),
                        "grasp_id": candidates[0]["grasp_id"] if candidates else None,
                        "object_top_z_base_m": candidates[0]["object_top_z_base_m"] if candidates else None})
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m pose6d_perception.replay", description=__doc__.splitlines()[0])
    parser.add_argument("bundle_dir")
    parser.add_argument("--config-root", default="config", help="repo config/ directory (default: ./config)")
    parser.add_argument("--model-root", default=None, help="pose6d models root (default: $POSE6D_MODEL_ROOT or /models)")
    parser.add_argument("--arm", default=None, help="served arm to use (default: the bundle's arm)")
    args = parser.parse_args(argv)
    _, _, bundle_arm = load_bundle(args.bundle_dir)
    served = load_served_settings(Path(args.config_root), Path(args.model_root) if args.model_root else None)
    arm = args.arm or bundle_arm
    if arm not in served:
        parser.error(f"arm {arm!r} is not served by {args.config_root}; pass --arm")
    for result in replay(args.bundle_dir, served[arm]):
        print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
