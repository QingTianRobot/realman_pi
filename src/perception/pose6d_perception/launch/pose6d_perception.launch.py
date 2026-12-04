from launch import LaunchDescription
from launch_ros.actions import Node


def generate_launch_description():
    # Configuration comes from REALMAN_CONFIG_ROOT/ros/pose6d_perception.yaml (see config.default_config_root).
    return LaunchDescription([
        Node(package="pose6d_perception", executable="pose6d_perception_node", name="pose6d_perception",
             output="screen", emulate_tty=True),
    ])
