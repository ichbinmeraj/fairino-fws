"""These tests need no ROS. They run with plain pytest from this folder or
from the repository root: `pytest ros2/fairino_fws_bridge/test`."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
