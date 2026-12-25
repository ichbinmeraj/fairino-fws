"""FWS to ROS 2, as plain Python.

Everything that decides what the bridge publishes lives here, with no ROS
import, so it is tested with plain pytest on any machine. The rclpy node
(node.py) only copies these results into messages.

The rules, all from FWS's own contract (WEBSOCKETS.md):

* A value FWS reports as None is not trusted on this firmware. Nothing is
  published for it: no zeros, no last value. `force` in particular is None
  until FWS has confirmed the force block on this frame layout; the
  `ft_unconfirmed` field is never used.
* The tool pose is published only while the controller's active work frame
  is 0, or the source does not name it. See work_frame_reason().
* Stale is unknown. A sample older than `stale_after_s`, or one sent while
  the gateway's robot link is down, publishes no joints, pose or wrench, and
  the diagnostics say STALE.
* The socket can repeat a frame (it sends on a timer, the controller on its
  own clock). A repeat is dropped, so every message on /joint_states is a
  distinct controller frame.
* A stamp the bridge works out itself is newer than the one before it. See
  stamp_in_order().

Units: FWS sends degrees and millimetres; ROS wants radians and metres.
Fairino's rx, ry, rz compose as R = Rz . Ry . Rx (fws/setup_math.py,
checked against a controller's forward kinematics), which is exactly ROS's
roll, pitch, yaw.
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

DEFAULT_JOINT_NAMES = ("j1", "j2", "j3", "j4", "j5", "j6")

# diagnostic_msgs/DiagnosticStatus levels
OK, WARN, ERROR, STALE = 0, 1, 2, 3


@dataclass(frozen=True)
class BridgeConfig:
    base_frame: str = "base_link"
    tcp_frame: str = "fws_tcp"
    wrench_frame: str = "fws_tcp"
    frame_prefix: str = ""
    stale_after_s: float = 0.5        # FWS's own FRESH_S
    # "receive": local clock minus the frame's age (immune to clock skew
    # between the gateway and this machine). "frame": the gateway's own
    # timestamp, for when both share a clock and exact stamps matter.
    stamp: str = "receive"
    hardware_id: str = "fairino"

    def frame(self, name: str) -> str:
        return f"{self.frame_prefix}{name}"


@dataclass(frozen=True)
class JointSample:
    stamp_s: float
    names: tuple[str, ...]
    positions_rad: tuple[float, ...]
    efforts_nm: tuple[float, ...] = ()


@dataclass(frozen=True)
class PoseSample:
    stamp_s: float
    frame_id: str
    child_frame_id: str
    position_m: tuple[float, float, float]
    orientation_xyzw: tuple[float, float, float, float]


@dataclass(frozen=True)
class WrenchSample:
    stamp_s: float
    frame_id: str
    force_n: tuple[float, float, float]
    torque_nm: tuple[float, float, float]


@dataclass
class StateOutputs:
    """What one /ws/state message turns into. `reason` says why a part is
    missing, for the diagnostics and the log. `stamp_s` is the one stamp
    every part carries; `stamp_moved` says it was put after the stamp
    before it (stamp_in_order)."""
    fresh: bool
    reason: str = ""
    stamp_s: float | None = None
    stamp_moved: bool = False
    joints: JointSample | None = None
    pose: PoseSample | None = None
    wrench: WrenchSample | None = None
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DiagStatus:
    level: int
    name: str
    message: str
    hardware_id: str
    values: tuple[tuple[str, str], ...] = ()


# --- maths -----------------------------------------------------------------

def quaternion_from_rpy_deg(rx: float, ry: float, rz: float
                            ) -> tuple[float, float, float, float]:
    """R = Rz(rz) . Ry(ry) . Rx(rx), degrees in, (x, y, z, w) out."""
    r, p, y = (math.radians(v) / 2.0 for v in (rx, ry, rz))
    cr, sr = math.cos(r), math.sin(r)
    cp, sp = math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    return (sr * cp * cy - cr * sp * sy,
            cr * sp * cy + sr * cp * sy,
            cr * cp * sy - sr * sp * cy,
            cr * cp * cy + sr * sp * sy)


# --- the URDF --------------------------------------------------------------

def joint_names_from_urdf(urdf: str) -> tuple[str, ...]:
    """The movable joints of the URDF FWS serves, in chain order. Falls
    back to j1..j6 when the text does not parse or has not six of them."""
    try:
        root = ET.fromstring(urdf)
    except ET.ParseError:
        return DEFAULT_JOINT_NAMES
    names = tuple(j.get("name", "") for j in root.iter("joint")
                  if j.get("type") in ("revolute", "continuous"))
    return names if len(names) == 6 and all(names) else DEFAULT_JOINT_NAMES


def robot_name_from_urdf(urdf: str) -> str | None:
    m = re.search(r"<robot\s+name=\"([^\"]+)\"", urdf)
    return m.group(1) if m else None


# --- one state message -----------------------------------------------------

def frame_key(msg: dict[str, Any]) -> tuple[Any, Any]:
    """Identifies a controller frame: the gateway's frame counter and the
    frame's timestamp. Equal keys mean the socket repeated a frame."""
    return (msg.get("frames"), msg.get("ts"))


def _six(v: Any) -> list[float] | None:
    if not isinstance(v, (list, tuple)) or len(v) < 6:
        return None
    try:
        out = [float(x) for x in v[:6]]
    except (TypeError, ValueError):
        return None
    return out if all(math.isfinite(x) for x in out) else None


def freshness(msg: dict[str, Any], cfg: BridgeConfig) -> tuple[bool, str]:
    if not msg.get("connected", False):
        return False, "FWS has no link to the controller"
    if msg.get("ts") is None or msg.get("age_s") is None:
        return False, "no frame from the controller yet"
    if msg.get("fresh") is False:
        return False, "FWS reports the frame as not fresh"
    age = float(msg["age_s"])
    if age > cfg.stale_after_s:
        return False, f"frame is {age:.2f} s old"
    return True, ""


def stamp_for(msg: dict[str, Any], cfg: BridgeConfig, now_s: float) -> float:
    if cfg.stamp == "frame" and msg.get("ts") is not None:
        return float(msg["ts"])
    return now_s - float(msg.get("age_s") or 0.0)


#: How far after the stamp before it a stamp is put. A double holds today's
#: date to about a quarter of a microsecond, so a whole microsecond survives
#: both that and the split into seconds and nanoseconds.
STAMP_STEP_S = 1e-6


def stamp_in_order(t: float, last_s: float | None, cfg: BridgeConfig) -> float:
    """`t`, or the instant just after `last_s` when `t` is not newer than it.

    A "receive" stamp is the local clock minus the frame's age. A bridge
    that was held up handles the frames that waited for it within a
    millisecond of each other, and a frame can have waited longer at the
    gateway than the one before it. Its stamp then comes out a few
    milliseconds older than the one before, though the frame is newer.

    Two fresh frames cannot be further the wrong way round than
    `stale_after_s`. A larger step back is the clock's own, and is followed:
    holding the stamps at the old time would give every frame since the
    same instant."""
    if last_s is None or t > last_s or last_s - t > cfg.stale_after_s:
        return t
    return last_s + STAMP_STEP_S


def sec_nanosec(t: float) -> tuple[int, int]:
    """A stamp as the seconds and nanoseconds of a ROS time."""
    sec = int(t)
    return sec, min(int((t - sec) * 1e9), 999_999_999)


def convert_state(msg: dict[str, Any], cfg: BridgeConfig, now_s: float,
                  joint_names: tuple[str, ...] = DEFAULT_JOINT_NAMES,
                  last_stamp_s: float | None = None) -> StateOutputs:
    """`last_stamp_s` is the stamp of the message published before this
    one, when there was one."""
    fresh, why = freshness(msg, cfg)
    if not fresh:
        return StateOutputs(fresh=False, reason=why)
    out = StateOutputs(fresh=True)
    t = stamp_for(msg, cfg, now_s)
    if cfg.stamp != "frame":
        # The bridge's own estimate. With "frame" the stamp is the
        # gateway's, and not the bridge's to alter.
        worked_out, t = t, stamp_in_order(t, last_stamp_s, cfg)
        out.stamp_moved = t != worked_out
    out.stamp_s = t

    joints = _six(msg.get("joints"))
    if joints is None:
        out.notes.append("joints not trusted on this firmware")
    else:
        torque = _six(msg.get("joint_torque"))
        out.joints = JointSample(
            stamp_s=t, names=tuple(joint_names),
            positions_rad=tuple(math.radians(v) for v in joints),
            efforts_nm=tuple(torque) if torque is not None else ())

    tcp = _six(msg.get("tcp"))
    wobj = active_work_frame(msg)
    if tcp is None:
        out.notes.append("TCP pose not trusted on this firmware")
    elif wobj not in (None, 0):
        out.notes.append(work_frame_reason(wobj))
    else:
        out.pose = PoseSample(
            stamp_s=t, frame_id=cfg.frame(cfg.base_frame),
            child_frame_id=cfg.frame(cfg.tcp_frame),
            position_m=(tcp[0] / 1000.0, tcp[1] / 1000.0, tcp[2] / 1000.0),
            orientation_xyzw=quaternion_from_rpy_deg(tcp[3], tcp[4], tcp[5]))

    # `force` only: FWS sets it once the force block is confirmed on this
    # layout. `ft_unconfirmed` is the same bytes before that, never used.
    ft = _six(msg.get("force"))
    if ft is None:
        out.notes.append("force not trusted on this firmware")
    else:
        out.wrench = WrenchSample(
            stamp_s=t, frame_id=cfg.frame(cfg.wrench_frame),
            force_n=(ft[0], ft[1], ft[2]), torque_nm=(ft[3], ft[4], ft[5]))
    return out


def active_work_frame(msg: dict[str, Any]) -> Any:
    """The controller's active work frame number when the source names it
    (CNDE does, the 8083 frame does not), else None."""
    status = msg.get("status")
    return status.get("wobj_num") if isinstance(status, dict) else None


def work_frame_reason(wobj: Any) -> str:
    """Whether the reported pose is in the base frame or in the active work
    frame has only been seen with work frame 0, where the two are the same.
    Under any other work frame the pose's frame is unknown, so no pose and
    no transform are published."""
    return (f"work frame {wobj} is active: the frame of the reported tool "
            "pose is not established, so no pose or TF is published")


# --- diagnostics -----------------------------------------------------------

def _v(d: dict[str, Any], *keys: str) -> tuple[tuple[str, str], ...]:
    return tuple((k, "" if d.get(k) is None else str(d.get(k)))
                 for k in keys if k in d)


def build_diagnostics(msg: dict[str, Any] | None,
                      msg_received_s: float | None,
                      errors_doc: dict[str, Any] | None,
                      cfg: BridgeConfig, now_s: float,
                      socket_error: str = "") -> list[DiagStatus]:
    """Four statuses: the telemetry link, the controller's fault, whether
    the force sensor is trusted, and whether the tool pose is published.
    Built from the last /ws/state message and the last GET /api/v1/errors
    answer."""
    hw = cfg.hardware_id
    silent = (msg is None or msg_received_s is None
              or now_s - msg_received_s > cfg.stale_after_s)
    if silent:
        detail = socket_error or "no message from FWS"
        return [
            DiagStatus(STALE, "fws: telemetry", f"stale: {detail}", hw),
            DiagStatus(STALE, "fws: fault", "unknown: telemetry is stale", hw),
            DiagStatus(STALE, "fws: force", "unknown: telemetry is stale", hw),
            DiagStatus(STALE, "fws: tool pose", "unknown: telemetry is stale",
                       hw),
        ]

    fresh, why = freshness(msg, cfg)
    link_vals = _v(msg, "source", "layout", "frame_len", "frame_hz", "age_s",
                   "frames", "bad_checksum", "dropped_frames")
    if fresh:
        link = DiagStatus(OK, "fws: telemetry", "fresh", hw, link_vals)
    elif not msg.get("connected", False):
        link = DiagStatus(ERROR, "fws: telemetry", why, hw, link_vals)
    else:
        link = DiagStatus(STALE, "fws: telemetry", why, hw, link_vals)
    if not fresh:
        return [link,
                DiagStatus(STALE, "fws: fault", f"unknown: {why}", hw),
                DiagStatus(STALE, "fws: force", f"unknown: {why}", hw),
                DiagStatus(STALE, "fws: tool pose", f"unknown: {why}", hw)]

    return [link, _fault_status(msg, errors_doc, hw), _force_status(msg, hw),
            _pose_status(msg, hw)]


def _fault_status(msg: dict[str, Any], errors_doc: dict[str, Any] | None,
                  hw: str) -> DiagStatus:
    main, sub = msg.get("error_main"), msg.get("error_sub")
    if main is None or sub is None:
        return DiagStatus(STALE, "fws: fault",
                          "unknown: FWS has not read the fault code yet", hw)
    vals: list[tuple[str, str]] = [("main", str(main)), ("sub", str(sub))]
    if main == 0 and sub == 0:
        return DiagStatus(OK, "fws: fault", "no fault", hw, tuple(vals))
    text = f"fault {main}/{sub}"
    fault = (errors_doc or {}).get("fault") or {}
    # Only use the description if it is for the same code; the errors
    # answer is polled and can lag the stream.
    if fault.get("main") == main and fault.get("sub") == sub:
        if fault.get("description"):
            text += f": {fault['description']}"
        for k in ("group", "resettable", "what_to_do", "observed"):
            if fault.get(k) is not None:
                vals.append((k, str(fault[k])))
        if (errors_doc or {}).get("caveat"):
            vals.append(("caveat", str(errors_doc["caveat"])))
    return DiagStatus(ERROR, "fws: fault", text, hw, tuple(vals))


def _force_status(msg: dict[str, Any], hw: str) -> DiagStatus:
    if _six(msg.get("force")) is not None:
        return DiagStatus(OK, "fws: force", "trusted; publishing wrench", hw)
    return DiagStatus(WARN, "fws: force",
                      "not trusted on this firmware; no wrench published", hw)


def _pose_status(msg: dict[str, Any], hw: str) -> DiagStatus:
    name = "fws: tool pose"
    wobj = active_work_frame(msg)
    vals = (("work_frame", "not reported" if wobj is None else str(wobj)),)
    if _six(msg.get("tcp")) is None:
        return DiagStatus(WARN, name, "not trusted on this firmware; no "
                          "pose or TF published", hw, vals)
    if wobj not in (None, 0):
        return DiagStatus(WARN, name, work_frame_reason(wobj), hw, vals)
    return DiagStatus(OK, name, "publishing pose and TF", hw, vals)


# --- reconnect -------------------------------------------------------------

BACKOFF_FIRST_S = 0.5
BACKOFF_MAX_S = 10.0


def next_backoff(prev_s: float | None) -> float:
    """500 ms doubling to 10 s, as WEBSOCKETS.md asks of every client."""
    if prev_s is None:
        return BACKOFF_FIRST_S
    return min(prev_s * 2.0, BACKOFF_MAX_S)


def state_ws_url(base_url: str, hz: float) -> str:
    base = base_url.rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    return f"{base}/ws/state?hz={hz:g}"
