from glob import glob
from setuptools import find_packages, setup

package_name = "pose6d_perception"

setup(
    name=package_name,
    version="0.1.0",
    packages=find_packages(exclude=["test"]),
    data_files=[
        ("share/ament_index/resource_index/packages", [f"resource/{package_name}"]),
        (f"share/{package_name}", ["package.xml"]),
        (f"share/{package_name}/launch", glob("launch/*.launch.py")),
    ],
    install_requires=["setuptools"],
    # colcon selects its pytest runner from setuptools' required test adapter.
    tests_require=["pytest"],
    zip_safe=True,
    maintainer="RealMan maintainers",
    maintainer_email="maintainer@example.com",
    description="Single-frame wrist RGB-D 6D pose detection served as a ROS action.",
    license="BSD-3-Clause",
    entry_points={"console_scripts": [
        "pose6d_perception_node = pose6d_perception.node:main",
    ]},
)
