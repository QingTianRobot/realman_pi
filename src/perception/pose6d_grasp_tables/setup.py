from setuptools import find_packages, setup

package_name = "pose6d_grasp_tables"

setup(
    name=package_name,
    version="0.1.0",
    packages=find_packages(exclude=["test"]),
    data_files=[
        ("share/ament_index/resource_index/packages", [f"resource/{package_name}"]),
        (f"share/{package_name}", ["package.xml"]),
    ],
    install_requires=["setuptools"],
    # Same colcon/pytest note as pose6d_perception/setup.py.
    tests_require=["pytest"],
    extras_require={"test": ["pytest"]},
    zip_safe=True,
    maintainer="RealMan maintainers",
    maintainer_email="maintainer@example.com",
    description="Per-object parallel-gripper grasp tables (poseMarker format) and their AG2F90-C generator.",
    license="BSD-3-Clause",
    entry_points={"console_scripts": [
        "pose6d_grasp_tables_job = pose6d_grasp_tables.job:main",
    ]},
)
