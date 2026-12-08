# Vendored poseMarker

Source: https://github.com/Mafumaful/poseMarker, commit 87d3103, directory `src/posemarker/`.

Copied unchanged except for a one-line header: `io.py` (OBJ reader, `GraspAsset` with `select()` NMS,
`load_asset`, the `grasps.npz` schema and its validation) and `gripper.py` (schematic gripper segments).

Left out: `viz.py` and `cli.py` (need plotly), `cupclass.py` (cup classes, unused here).
The server-side generator package `fbg` (ps-wkc) is not part of the repository and is not vendored;
`pose6d_grasp_tables.generator` replaces it for the AG2F90-C.

To update: copy the two files from a newer commit, keep the header line, update the commit above and run
the package tests.
