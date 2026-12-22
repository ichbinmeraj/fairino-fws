# ROS 2 Jazzy with the FWS bridge built in. Build from the repository root:
#
#   docker build -f ros2/Dockerfile -t fairino-fws-bridge .
#
# Run it next to a gateway on the same machine (FWS binds to loopback, so
# the container shares the host's network):
#
#   docker run --rm --network host fairino-fws-bridge \
#     ros2 launch fairino_fws_bridge bridge.launch.py fws_url:=http://127.0.0.1:8000
#
# The bridge only reads from FWS. It cannot command the arm.
ARG ROS_DISTRO=jazzy
FROM ros:${ROS_DISTRO}-ros-base

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      python3-websockets python3-pytest \
      ros-${ROS_DISTRO}-robot-state-publisher \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /ws
COPY ros2/fairino_fws_bridge src/fairino_fws_bridge
RUN . /opt/ros/${ROS_DISTRO}/setup.sh \
 && colcon build --packages-select fairino_fws_bridge \
 && printf '#!/bin/bash\nset -e\nsource /opt/ros/%s/setup.bash\nsource /ws/install/setup.bash\nexec "$@"\n' "${ROS_DISTRO}" > /entrypoint.sh \
 && chmod +x /entrypoint.sh

ENTRYPOINT ["/entrypoint.sh"]
CMD ["ros2", "launch", "fairino_fws_bridge", "bridge.launch.py"]
