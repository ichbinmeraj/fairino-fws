# ROS 2 bridge

`ros2/fairino_fws_bridge` is a ROS 2 node that publishes what the gateway already knows as standard topics, so RViz, MoveIt's planning scene, rosbag and any other ROS 2 tool can follow the arm. It is read-only: it has publishers and nothing else. It reads three GET routes of FWS and cannot command the arm, so it needs no control lease and is safe to run next to a program.

!!! warning "Tested on the simulator only"
    Everything on this page was run against `fws --simulator` and simulated controllers on ROS 2 Jazzy. It has not run against a real arm yet. The section [What is not tested](#what-is-not-tested) lists what that leaves open.

## What it publishes

| Topic | Type | From | Notes |
|---|---|---|---|
| `joint_states` | `sensor_msgs/JointState` | `/ws/state` `joints`, `joint_torque` | radians; names from the URDF FWS serves (`j1`..`j6`); `effort` in N·m once a person has confirmed the joint torque ([Joint torque](joint-torque.md)), else empty; `velocity` always empty |
| `tcp_pose` | `geometry_msgs/PoseStamped` | `/ws/state` `tcp` | metres, stamped `base_link`; **only while work frame 0 is active**, or the source does not name the work frame |
| `/tf` | `base_link` → `fws_tcp` | `/ws/state` `tcp` | the tool pose as the controller reports it; same condition as `tcp_pose` |
| `wrench` | `geometry_msgs/WrenchStamped` | `/ws/state` `force` | **only when FWS trusts the force on this firmware** |
| `/diagnostics` | `diagnostic_msgs/DiagnosticArray` | `/ws/state`, `GET /api/v1/errors` | 1 Hz: `fws: telemetry`, `fws: fault`, `fws: force`, `fws: tool pose` |
| `robot_description` | `std_msgs/String`, latched | `GET /api/v1/model/urdf` | from `robot_state_publisher` when the launch file is used, else from the bridge |

`robot_state_publisher`, started by the launch file, turns `joint_states` and the URDF into the link frames (`base_link` … `flange_link`).

## The rules it follows

These are FWS's own rules ([WebSockets](websockets.md)), applied to ROS:

- **Nothing untrusted is published.** FWS sends `null` for a value whose place in the status frame is not confirmed on this firmware. The bridge then publishes nothing for it: no zeros, no last value. For force this means no `wrench` topic traffic at all until FWS trusts the force block, and `fws: force` in the diagnostics is a warning that says so. `ft_unconfirmed` is never used.
- **No pose under a work frame.** Whether the controller reports the tool pose in the base frame or in the active work frame has not been established on a real arm; everything seen so far was with work frame 0, where the two are the same. So when the stream names the active work frame (CNDE does, as `status.wobj_num`; the 8083 frame does not) and it is not 0, the bridge publishes no `tcp_pose` and no TF, and `fws: tool pose` is a warning that says why. Joint states and the link frames from `robot_state_publisher` carry on.
- **Stale is unknown.** A sample older than `stale_after_s` (0.5 s), or one sent while the gateway has no link to the controller, publishes no joints, pose or wrench. The diagnostics go to STALE with the reason, and the fault status says "unknown", not "no fault".
- **Each controller frame goes out once.** `/ws/state` sends on a timer and can repeat a frame. Repeats are dropped, so `joint_states` runs at the controller's frame rate: 10 Hz on the 8083 stream, up to 125 Hz on [CNDE](cnde.md).
- **Stamps are the frame's time**, not the time of arrival: the local clock minus the frame's `age_s`. Set `stamp:=frame` to use the gateway's own timestamp when both machines share a clock.
- **Each stamp is newer than the one before.** A bridge that was held up handles the frames that waited for it within a millisecond of each other, and a frame can have waited longer at the gateway than the one before it: worked out as above, its stamp would be a few milliseconds older, though the frame is newer. The bridge puts such a stamp one microsecond after the one before it and counts it (`stamps_put_in_order` in the `fws: telemetry` diagnostics). A step back of more than `stale_after_s` is the clock's own and is followed. With `stamp:=frame` the stamps are the gateway's and are passed on unchanged, so they step back if the gateway's clock does.
- **It says who it is.** The bridge's stream and its two reads carry the node's name in the header `X-FWS-Client: fairino_fws_bridge`, and FWS lists it under that name among [the clients that ask it](events-and-observability.md#get-apiv1systemclients-who-is-asking). The name is a label and gives the bridge no right. A gateway older than that list takes no notice of the header.
- **Joint velocity is left empty.** CNDE carries joint speeds, but their units have not been compared on a real arm ([CNDE](cnde.md#dynamics)).

Angles: Fairino's `rx, ry, rz` compose as R = Rz·Ry·Rx, which is ROS's roll, pitch, yaw. A test compares the bridge's quaternion with the matrix FWS itself uses.

## Run it

FWS must be running first. Without a robot:

```bash
fws --simulator
```

### With Docker

```bash
docker build -f ros2/Dockerfile -t fairino-fws-bridge .
docker run --rm --network host fairino-fws-bridge \
  ros2 launch fairino_fws_bridge bridge.launch.py fws_url:=http://127.0.0.1:8000
```

`--network host` because FWS binds to loopback by default. Keep it that way: run the bridge on the machine that runs FWS, or reach FWS through an SSH tunnel. Do not bind FWS wider for the bridge.

### In a ROS 2 workspace

```bash
sudo apt install python3-websockets ros-$ROS_DISTRO-robot-state-publisher
cd ~/ros2_ws/src && ln -s /path/to/fairino-fws/ros2/fairino_fws_bridge .
cd ~/ros2_ws && colcon build --packages-select fairino_fws_bridge
source install/setup.bash
ros2 launch fairino_fws_bridge bridge.launch.py fws_url:=http://127.0.0.1:8000
```

Then, in a sourced shell:

```bash
ros2 topic hz /joint_states
ros2 topic echo --once /diagnostics
python3 ros2/e2e_check.py --fws-url http://127.0.0.1:8000    # checks every topic against FWS
rviz2    # add RobotModel (description topic /robot_description) and TF, fixed frame base_link
```

### Getting every frame at 125 Hz

The bridge asks `/ws/state` for 125 messages a second; the gateway caps that at `server.state_stream_max_hz` (50 by default). For every CNDE frame set, on the gateway:

```toml
[robot]
telemetry_source = "cnde"
cnde_period_ms = 8
[server]
state_stream_max_hz = 125
```

Against a simulated 3.9.8 controller this gave 120 Hz on `joint_states` and `/tf`, at under a tenth of one CPU core for the bridge.

## Parameters

| Parameter | Default | |
|---|---|---|
| `fws_url` | `http://127.0.0.1:8000` | the gateway |
| `api_key` | empty | prefer the `FWS_API_KEY` environment variable, which no parameter dump prints; sent as the `X-API-Key` header, never in the URL |
| `rate_hz` | `125.0` | what to ask `/ws/state` for |
| `stale_after_s` | `0.5` | older than this is unknown |
| `stamp` | `receive` | `receive` or `frame` |
| `base_frame`, `tcp_frame`, `wrench_frame` | `base_link`, `fws_tcp`, `fws_tcp` | frame names |
| `frame_prefix` | empty | put before every frame name the bridge writes, for several arms in one TF tree |
| `publish_tf` | `true` | `base_link` → `fws_tcp` |
| `publish_robot_description` | `true` | the launch file sets it false; `robot_state_publisher` publishes it |
| `urdf_visuals` | `primitives` | passed to `GET /api/v1/model/urdf` |

## Things to know before relying on it

- **`fws_tcp` is not `flange_link`.** `fws_tcp` is the pose the controller reports for its active tool; `flange_link` comes from the URDF. Which frame the controller reports that pose in under a work frame other than 0 is an open question (see below), and the bridge publishes no pose then. On the 8083 source the bridge cannot see the work frame at all: keep work frame 0 active there, or do not rely on `tcp_pose`. With tool 0 and work frame 0 the two frames should coincide on a real arm when the model fits. The simulator moves the same model FWS serves, so there `fws_tcp` is `flange_link` plus the active tool (tool 1, 50 mm along the flange's z): a check that they agree there tests the bridge, not the arm.
- **The wrench frame is a parameter, not a fact.** The force in the status frame is the sensor reading in the frame set with `FT_SetRCS`, with the tool's weight in it. The bridge cannot read that setting back, so `wrench_frame` defaults to `fws_tcp` and must be set to match the cell.
- **The model can change after the gateway starts.** FWS asks the controller after its own start and can replace a built-in chain, correct the flange, or answer 404 while it holds no checked chain for the connected arm (it fits one a few seconds after start, and asks again every 60 s after a refused fit). The bridge reads the URDF again every 30 s, uses its joint names, and republishes `robot_description` when it publishes that topic itself. A `robot_state_publisher` started by the launch file keeps the model it was started with: the bridge logs a warning when the model has changed, and the launch file must then be restarted. The launch file waits about 20 s on that 404 before it gives up, and then shows the gateway's own reason.
- **MoveIt can read, not execute.** `joint_states` and `robot_description` are enough for RViz and for MoveIt's planning scene to follow the arm. There is no command topic, service or trajectory action, on purpose: motion goes through FWS's lease and confirmations.
- **Nothing here is a safety function.** A ROS node that stops seeing the arm tells you the telemetry is stale. It does not stop anything.

## How it is built and tested

| Part | File | Needs ROS |
|---|---|---|
| FWS to ROS conversion, trust and staleness rules, diagnostics | `fairino_fws_bridge/convert.py`, `core.py` | no |
| The WebSocket reader with reconnect (500 ms doubling to 10 s) | `fairino_fws_bridge/stream.py` | no |
| The node: copies results into messages | `fairino_fws_bridge/node.py` | yes |

```bash
pip install -e ".[dev]"
pytest ros2/fairino_fws_bridge/test     # 73 tests, no ROS, against the simulator
```

The tests run a real gateway on the simulated controller, including one on robot software 3.9.8 with CNDE at 125 Hz (force not trusted: no wrench) and one on the 657-byte 8083 frame before FWS has confirmed it (joints not trusted: no joint states).

## What is not tested

- **A real arm.** Nothing here has run against an FR5 or FR20. First check on a robot: `python3 ros2/e2e_check.py`, then compare `flange_link` with `fws_tcp` at a few poses with tool 0 selected.
- **Which frame the reported tool pose is in under a work frame.** Base frame or active work frame: not established on our arms, where every observation was with work frame 0. Until it is, the bridge publishes no pose when it can see a work frame other than 0, and on the 8083 source it cannot see it. To settle it: select a work frame with a known offset on a real arm, with the arm still, and compare `tcp` in `/ws/state` before and after.
- **A model that changes on a real gateway.** The re-read is tested against a changed text, not against a gateway that corrects its model after start.
- **Joint direction and zero against the real URDF.** The simulator cannot show whether the model in RViz stands as the real arm stands.
- **The wrench frame and sign** on a real sensor.
- **The Docker image build.** The build environment used for this work could not reach the Ubuntu package servers, so `ros2/Dockerfile` was not built there; the same steps were run by hand in the `ros:jazzy-ros-base` image. The CI job builds the package in that image.
- **ROS 2 Humble.** Only Jazzy was run. The code avoids APIs newer than Humble, and the WebSocket reader was run with both websockets 10.4 (Ubuntu 24.04's package) and 17.
- **A gateway with API keys**, and a gateway on another machine.
