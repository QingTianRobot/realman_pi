"""Integration test: generate a grasp table for the eu_plug_1124 mesh.

Requires the env var POSE6D_EU_PLUG_OBJ pointing to the eu_plug OBJ file (in metres, scale 1.0).
Skipped when the env var is unset so the test suite runs offline.
"""

import os
from pathlib import Path

import numpy as np
import pytest

from pose6d_grasp_tables.generator import GeneratorParams, generate
from pose6d_grasp_tables.gripper_model import GripperModel
from pose6d_grasp_tables.posemarker.io import load_asset, load_obj
from pose6d_grasp_tables.table import write_table

GRIPPER = GripperModel.from_config({"max_opening_m": .09, "finger_thickness_m": .012, "clearance_m": .005})


@pytest.fixture
def eu_plug_path():
    path = os.environ.get("POSE6D_EU_PLUG_OBJ")
    if not path:
        pytest.skip("POSE6D_EU_PLUG_OBJ not set; set it to the eu_plug OBJ path (in metres, scale 1.0)")
    return Path(path)


def test_eu_plug_1124_generates_passing_grasps(eu_plug_path, tmp_path):
    """Generate a table from the eu_plug mesh and verify ≥1 passing grasp within gripper limits.

    Loads the OBJ at scale 1.0 (metres), runs the default GeneratorParams, writes the table to a tmp
    dir, and verifies that load_asset (the vendored poseMarker loader) accepts the result.
    """
    mesh = load_obj(eu_plug_path)
    vertices = mesh.vertices  # scale 1.0: OBJ coordinates are already in metres
    grasps, report = generate(vertices, mesh.faces, GRIPPER, GeneratorParams())

    passing_mask = grasps["closure_ok"]
    n_passing = int(np.count_nonzero(passing_mask))
    assert n_passing >= 1, f"expected ≥1 passing grasp; got {n_passing} (report: {report})"

    # All passing grasps must fit within the gripper opening minus clearance on both sides.
    passing_widths = grasps["contact_width_m"][passing_mask]
    assert np.all(passing_widths <= GRIPPER.max_width_m), (
        f"some passing widths exceed max_width_m={GRIPPER.max_width_m}: {passing_widths[passing_widths > GRIPPER.max_width_m]}"
    )

    # Write the table, place the mesh as mesh.obj, and verify load_asset accepts it.
    table_dir = tmp_path / "eu_plug_1124"
    table_dir.mkdir()
    import hashlib
    sha = hashlib.sha256(eu_plug_path.read_bytes()).hexdigest()
    from pose6d_grasp_tables.posemarker.io import SCHEMA
    meta = {
        "schema": SCHEMA,
        "units": "m",
        "mesh_sha256": sha,
        "mesh_scale_to_m": 1.0,
        "counts": {"passing": n_passing, "rejected": int(np.count_nonzero(~passing_mask)), "rejected_by": {}},
    }
    write_table(table_dir, grasps, meta)
    import shutil
    shutil.copy(eu_plug_path, table_dir / "mesh.obj")
    asset = load_asset(table_dir)
    assert len(asset.grasps["grasp_id"]) == len(grasps["grasp_id"])
