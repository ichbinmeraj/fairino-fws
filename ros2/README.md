# ROS 2 bridge for FWS

`fairino_fws_bridge` publishes what an FWS gateway knows as standard ROS 2
topics: `joint_states`, `tcp_pose`, TF, `wrench` (only when FWS trusts the
force), `/diagnostics` and `robot_description`. It is read-only and cannot
command the arm.

Full page: [docs/ros2.md](../docs/ros2.md).

```bash
fws --simulator                       # or a gateway on a robot
docker build -f ros2/Dockerfile -t fairino-fws-bridge .       # from the repository root
docker run --rm --network host fairino-fws-bridge \
  ros2 launch fairino_fws_bridge bridge.launch.py fws_url:=http://127.0.0.1:8000
```

Tests that need no ROS: `pytest ros2/fairino_fws_bridge/test`.
Check of a running bridge from the ROS side: `python3 ros2/e2e_check.py`.

Tested on the simulator only, on ROS 2 Jazzy. Not yet run against a real arm.
