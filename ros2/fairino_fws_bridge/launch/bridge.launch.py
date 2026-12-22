"""Start the bridge and robot_state_publisher.

robot_state_publisher needs the URDF when it starts, so this file reads it
from FWS (GET /api/v1/model/urdf) at launch. FWS must be running first.
Without it, run only the bridge: `ros2 run fairino_fws_bridge bridge`.
"""
from fairino_fws_bridge import stream
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def _start(context):
    url = LaunchConfiguration("fws_url").perform(context)
    visuals = LaunchConfiguration("urdf_visuals").perform(context)
    rate = float(LaunchConfiguration("rate_hz").perform(context))
    import os
    try:
        urdf = stream.fetch_urdf_when_ready(
            url, os.environ.get("FWS_API_KEY"), visuals)
    except stream.ModelNotReady as e:
        raise RuntimeError(str(e)) from e
    except Exception as e:
        raise RuntimeError(
            f"could not read the URDF from FWS at {url}: {e}. Start FWS "
            "first (fws --simulator to try without a robot).") from e
    return [
        Node(package="fairino_fws_bridge", executable="bridge",
             name="fairino_fws_bridge", output="screen",
             parameters=[{"fws_url": url, "rate_hz": rate,
                          "urdf_visuals": visuals,
                          # robot_state_publisher publishes it
                          "publish_robot_description": False}]),
        Node(package="robot_state_publisher",
             executable="robot_state_publisher", output="screen",
             parameters=[{"robot_description":
                          ParameterValue(urdf, value_type=str),
                          "publish_frequency": rate}]),
    ]


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument("fws_url", default_value="http://127.0.0.1:8000"),
        DeclareLaunchArgument("rate_hz", default_value="125.0"),
        DeclareLaunchArgument("urdf_visuals", default_value="primitives"),
        OpaqueFunction(function=_start),
    ])
