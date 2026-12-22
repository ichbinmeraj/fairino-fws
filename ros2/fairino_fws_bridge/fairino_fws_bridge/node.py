"""The ROS 2 node: copies what fairino_fws_bridge.core decides into messages.

Read-only. It creates publishers and nothing else: no subscription, no
service, no action. It reads three GET routes of FWS and never sends a
command, so it cannot move the arm, and it needs no control lease.
"""
from __future__ import annotations

import os
import threading

import rclpy
from diagnostic_msgs.msg import DiagnosticArray, DiagnosticStatus, KeyValue
from geometry_msgs.msg import PoseStamped, TransformStamped, WrenchStamped
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import JointState
from std_msgs.msg import String
from tf2_ros import TransformBroadcaster

from . import convert, stream
from .convert import BridgeConfig, StateOutputs
from .core import BridgeCore

URDF_RETRY_S = 5.0
URDF_REREAD_S = 30.0


def _stamp(t: float):
    from builtin_interfaces.msg import Time
    sec = int(t)
    return Time(sec=sec, nanosec=min(int((t - sec) * 1e9), 999_999_999))


class FwsBridge(Node):
    def __init__(self) -> None:
        super().__init__("fairino_fws_bridge")
        p = self.declare_parameter
        self.url = str(p("fws_url", "http://127.0.0.1:8000").value)
        # A key is a secret: prefer the FWS_API_KEY environment variable,
        # which no `ros2 param dump` or launch log prints.
        self.api_key = (str(p("api_key", "").value)
                        or os.environ.get("FWS_API_KEY") or None)
        self.rate_hz = float(p("rate_hz", 125.0).value)
        self.cfg = BridgeConfig(
            base_frame=str(p("base_frame", "base_link").value),
            tcp_frame=str(p("tcp_frame", "fws_tcp").value),
            wrench_frame=str(p("wrench_frame", "fws_tcp").value),
            frame_prefix=str(p("frame_prefix", "").value),
            stale_after_s=float(p("stale_after_s", 0.5).value),
            stamp=str(p("stamp", "receive").value),
            hardware_id=str(p("hardware_id", "fairino").value))
        self.publish_tf = bool(p("publish_tf", True).value)
        self.publish_description = bool(
            p("publish_robot_description", True).value)
        self.urdf_visuals = str(p("urdf_visuals", "primitives").value)

        self.core = BridgeCore(self.cfg)
        self.pub_joints = self.create_publisher(JointState, "joint_states", 10)
        self.pub_pose = self.create_publisher(PoseStamped, "tcp_pose", 10)
        self.pub_wrench = self.create_publisher(WrenchStamped, "wrench", 10)
        self.pub_diag = self.create_publisher(
            DiagnosticArray, "/diagnostics", 10)
        latched = QoSProfile(depth=1,
                             durability=DurabilityPolicy.TRANSIENT_LOCAL,
                             reliability=ReliabilityPolicy.RELIABLE)
        self.pub_urdf = (self.create_publisher(
            String, "robot_description", latched)
            if self.publish_description else None)
        self.tf = TransformBroadcaster(self) if self.publish_tf else None

        self._done = threading.Event()
        self._fetching_errors = threading.Lock()
        self._notes: tuple[str, ...] = ()
        self.create_timer(1.0, self._on_diag_timer)
        self._urdf_thread = threading.Thread(
            target=self._urdf_loop, daemon=True, name="fws-urdf")
        self._urdf_thread.start()
        self.stream = stream.StateStream(
            self.url, hz=self.rate_hz, api_key=self.api_key,
            on_message=self._on_message,
            on_status=self.core.on_socket_status).start()
        self.get_logger().info(
            f"reading {self.stream.url} (read-only; publishes only)")

    def _now(self) -> float:
        return self.get_clock().now().nanoseconds / 1e9

    # -- stream thread -----------------------------------------------------
    def _on_message(self, msg: dict) -> None:
        if self._done.is_set():
            return
        out = self.core.on_message(msg, self._now())
        if out is not None:
            self._publish(out)

    def _publish(self, out: StateOutputs) -> None:
        if tuple(out.notes) != self._notes:
            self._notes = tuple(out.notes)
            for n in out.notes:
                self.get_logger().warning(f"not publishing: {n}")
        if out.joints is not None:
            m = JointState()
            m.header.stamp = _stamp(out.joints.stamp_s)
            m.name = list(out.joints.names)
            m.position = list(out.joints.positions_rad)
            m.effort = list(out.joints.efforts_nm)
            self.pub_joints.publish(m)
        if out.pose is not None:
            ps = PoseStamped()
            ps.header.stamp = _stamp(out.pose.stamp_s)
            ps.header.frame_id = out.pose.frame_id
            (ps.pose.position.x, ps.pose.position.y,
             ps.pose.position.z) = out.pose.position_m
            (ps.pose.orientation.x, ps.pose.orientation.y,
             ps.pose.orientation.z, ps.pose.orientation.w
             ) = out.pose.orientation_xyzw
            self.pub_pose.publish(ps)
            if self.tf is not None:
                t = TransformStamped()
                t.header = ps.header
                t.child_frame_id = out.pose.child_frame_id
                (t.transform.translation.x, t.transform.translation.y,
                 t.transform.translation.z) = out.pose.position_m
                t.transform.rotation = ps.pose.orientation
                self.tf.sendTransform(t)
        if out.wrench is not None:
            w = WrenchStamped()
            w.header.stamp = _stamp(out.wrench.stamp_s)
            w.header.frame_id = out.wrench.frame_id
            (w.wrench.force.x, w.wrench.force.y,
             w.wrench.force.z) = out.wrench.force_n
            (w.wrench.torque.x, w.wrench.torque.y,
             w.wrench.torque.z) = out.wrench.torque_nm
            self.pub_wrench.publish(w)

    # -- timers and helper threads ----------------------------------------
    def _on_diag_timer(self) -> None:
        if self.core.errors_wanted() and self._fetching_errors.acquire(
                blocking=False):
            threading.Thread(target=self._fetch_errors, daemon=True).start()
        arr = DiagnosticArray()
        arr.header.stamp = self.get_clock().now().to_msg()
        for s in self.core.diagnostics(self._now()):
            arr.status.append(DiagnosticStatus(
                level=bytes([s.level]), name=s.name, message=s.message,
                hardware_id=s.hardware_id,
                values=[KeyValue(key=k, value=v) for k, v in s.values]))
        self.pub_diag.publish(arr)

    def _fetch_errors(self) -> None:
        try:
            self.core.set_errors(stream.fetch_errors(self.url, self.api_key))
        except Exception as e:
            self.get_logger().warning(f"could not read the fault text: {e}",
                                      throttle_duration_sec=30.0)
        finally:
            self._fetching_errors.release()

    def _urdf_loop(self) -> None:
        """The joint names and robot_description come from FWS, which
        measures the model on the connected controller. Until FWS answers,
        joints go out as j1..j6, the names FWS uses for every arm.

        Read again every URDF_REREAD_S: after its own start the gateway
        asks the controller and can replace a built-in chain or correct the
        flange, or answer 404 until it has fitted one."""
        wait_s = URDF_RETRY_S
        while not self._done.is_set():
            try:
                urdf = stream.fetch_urdf(self.url, self.api_key,
                                         self.urdf_visuals)
            except Exception as e:
                if wait_s == URDF_RETRY_S:      # none read yet
                    self.get_logger().warning(
                        f"no URDF from FWS yet ({e}); retrying",
                        throttle_duration_sec=30.0)
                self._done.wait(wait_s)
                continue
            what = self.core.set_urdf(urdf)
            if what != "same":
                if self.pub_urdf is not None:
                    self.pub_urdf.publish(String(data=urdf))
                self.get_logger().info(
                    f"URDF for {convert.robot_name_from_urdf(urdf)} from "
                    f"FWS, joints {', '.join(self.core.joint_names)}")
            if what == "changed":
                self.get_logger().warning(
                    "FWS now serves a different model of this arm. A "
                    "robot_state_publisher started earlier still has the "
                    "old one: restart it (or the launch file) to pick up "
                    "the new model.")
            wait_s = URDF_REREAD_S
            self._done.wait(wait_s)

    def close(self) -> None:
        self._done.set()
        self.stream.stop()


def main(args: list[str] | None = None) -> None:
    rclpy.init(args=args)
    node = FwsBridge()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, rclpy.executors.ExternalShutdownException):
        pass
    finally:
        node.close()
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
