"""Test that all package modules can be imported without errors."""

import importlib
import pytest


@pytest.mark.parametrize(
    "module_name",
    [
        "frames",
        "rgbd",
        "wire",
        "geometry",
        "observation",
        "scoring",
        "path",
        "suction_collision",
        "suction_screening",
        "selection",
        "config",
        "vision",
        "ik",
        "capture",
        "pipeline",
    ],
)
def test_all_modules_import(module_name):
    """Import each module to catch broken intra-package imports."""
    importlib.import_module(f"pose6d_perception.{module_name}")
