#!/usr/bin/env python3
"""End-to-end check of the running bridge, from the ROS side.

Start FWS (`fws --simulator`, or a gateway on a robot), start the bridge
launch file, then run this in a sourced ROS 2 shell:

    python3 ros2/e2e_check.py --fws-url http://127.0.0.1:8000

It only listens and reads GET routes. It prints one line per check and
exits 1 if any check fails.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
import time
import urllib.request

import rclpy
from diagnostic_msgs.msg import DiagnosticArray
from geometry_msgs.msg import PoseStamped, WrenchStamped
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from rclpy.time import Time
from sensor_msgs.msg import JointState
from std_msgs.msg import String
from tf2_ros import Buffer, TransformListener

BRIDGE = "fairino_fws_bridge"


def get_json(url: str):
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.loads(r.read())


class Listener(Node):
    def __init__(self) -> None:
        super().__init__("fws_bridge_e2e_check")
        self.joints: list[JointState] = []
        self.poses: list[PoseStamped] = []
        self.wrenches: list[WrenchStamped] = []
        self.diags: list[DiagnosticArray] = []
        self.urdf: str | None = None
        self.create_subscription(JointState, "joint_states",
                                 self.joints.append, 200)
        self.create_subscription(PoseStamped, "tcp_pose",
                                 self.poses.append, 200)
        self.create_subscription(WrenchStamped, "wrench",
                                 self.wrenches.append, 200)
        self.create_subscription(DiagnosticArray, "/diagnostics",
                                 self.diags.append, 10)
        self.create_subscription(
            String, "robot_description",
            lambda m: setattr(self, "urdf", m.data),
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fws-url", default="http://127.0.0.1:8000")
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--expect-no-pose", action="store_true",
                    help="pass only when no tool pose and no TF to fws_tcp "
                         "arrive (a work frame other than 0 is active)")
    ap.add_argument("--expect-wrench", action="store_true",
                    help="fail when no wrench arrives (the simulator "
                         "trusts its force; a real arm may not)")
    args = ap.parse_args()

    rclpy.init()
    node = Listener()
    end = time.monotonic() + args.seconds
    while time.monotonic() < end:
        rclpy.spin_once(node, timeout_sec=0.05)
    state = get_json(args.fws_url.rstrip("/") + "/api/v1/state")

    ok = True

    def check(name: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and passed
        print(f"{'PASS' if passed else 'FAIL'}  {name}"
              + (f"  ({detail})" if detail else ""))

    n = len(node.joints)
    check("joint_states arrive", n > 0, f"{n / args.seconds:.1f} Hz")
    if n:
        js = node.joints[-1]
        check("joint names are j1..j6",
              list(js.name) == [f"j{i}" for i in range(1, 7)],
              ",".join(js.name))
        want = [math.radians(v) for v in state["joints"]]
        err = max(abs(a - b) for a, b in zip(js.position, want, strict=True))
        check("joint positions match FWS, in radians", err < 1e-3,
              f"largest difference {err:.2e} rad")
        stamps = [m.header.stamp.sec + m.header.stamp.nanosec / 1e9
                  for m in node.joints]
        back = [a - b for a, b in itertools.pairwise(stamps) if b <= a]
        check("every joint_states stamp is newer than the one before",
              not back,
              f"{len(back)} of {len(stamps) - 1} are not, by up to "
              f"{max(back) * 1000:.3f} ms" if back else "")
        now = node.get_clock().now().nanoseconds / 1e9
        check("the last stamp is recent", abs(now - stamps[-1]) < 1.0,
              f"{now - stamps[-1]:.3f} s ago")

    if args.expect_no_pose:
        check("no tcp_pose under a work frame", not node.poses,
              f"{len(node.poses)} messages")
        check("no TF to fws_tcp under a work frame",
              not node.tf_buffer.can_transform("base_link", "fws_tcp",
                                               Time()))
    else:
        check("tcp_pose arrives", bool(node.poses))
    if node.poses and not args.expect_no_pose:
        p = node.poses[-1]
        want_m = [v / 1000.0 for v in state["tcp"][:3]]
        got = [p.pose.position.x, p.pose.position.y, p.pose.position.z]
        err = max(abs(a - b) for a, b in zip(got, want_m, strict=True))
        check("tcp_pose matches FWS, in metres", err < 1e-3,
              f"largest difference {err * 1000:.3f} mm")
        check("tcp_pose is in base_link", p.header.frame_id == "base_link",
              p.header.frame_id)

    if not args.expect_no_pose:
        try:
            t = node.tf_buffer.lookup_transform("base_link", "fws_tcp",
                                                Time())
            tr = t.transform.translation
            check("TF base_link -> fws_tcp", True,
                  f"{tr.x:.3f} {tr.y:.3f} {tr.z:.3f} m")
        except Exception as e:
            check("TF base_link -> fws_tcp", False, str(e))
    try:
        t = node.tf_buffer.lookup_transform("base_link", "flange_link", Time())
        tr = t.transform.translation
        check("TF base_link -> flange_link (robot_state_publisher)", True,
              f"{tr.x:.3f} {tr.y:.3f} {tr.z:.3f} m")
        if node.poses:
            p = node.poses[-1].pose.position
            d = math.dist((tr.x, tr.y, tr.z), (p.x, p.y, p.z))
            print(f"INFO  flange from the URDF is {d * 1000:.1f} mm from "
                  "the reported TCP (the tool offset, when the model fits)")
    except Exception as e:
        check("TF base_link -> flange_link (robot_state_publisher)",
              False, str(e))

    check("robot_description is published",
          bool(node.urdf) and "<robot" in (node.urdf or ""))
    if args.expect_wrench:
        check("wrench arrives", bool(node.wrenches))
    else:
        print(f"INFO  wrench messages: {len(node.wrenches)}")

    names = {s.name: s for a in node.diags for s in a.status
             if s.name.startswith("fws: ")}
    check("diagnostics carry telemetry, fault, force and tool pose",
          set(names) == {"fws: telemetry", "fws: fault", "fws: force",
                         "fws: tool pose"},
          "; ".join(f"{k}={v.message}" for k, v in sorted(names.items())))

    # Read-only: the bridge listens to nothing and offers nothing beyond
    # the parameter services every ROS 2 node has.
    subs = [t for t, _ in node.get_subscriber_names_and_types_by_node(
        BRIDGE, "/") if t != "/parameter_events"]
    srvs = [s for s, _ in node.get_service_names_and_types_by_node(
        BRIDGE, "/") if not s.startswith(f"/{BRIDGE}/")]
    check("the bridge has no subscriptions", not subs, ",".join(subs))
    check("the bridge offers no services of its own", not srvs,
          ",".join(srvs))

    node.destroy_node()
    rclpy.shutdown()
    print("ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
