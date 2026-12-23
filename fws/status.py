"""One honest answer to "what state is the robot in".

Everything here is read from the status frame and judged twice before it is
shown: is the frame fresh, and is the field's position trusted on this
firmware. A value that fails either test is None with the reason beside it.
Unknown is never dressed up as a safe value.

motion_refusal() is the guard motion-starting routes call. It only ever
refuses on what is known: a stale frame, an untrusted position, an active
E-stop, drag mode, or a mode the gateway did not set. It never
refuses a stop, a disable, or a mode change.
"""
from __future__ import annotations

from typing import Any

from . import frames

MODES = {0: "auto", 1: "manual", 2: "drag"}
PROGRAM_STATES = {1: "stopped", 2: "running", 3: "paused", 4: "drag"}

NOT_IN_FRAME = (
    "this status frame does not carry it, and the firmware has no call that "
    "reports it")


def _item(snap: dict[str, Any], key: str, value: Any = ...,
          trust_key: str | None = None) -> dict[str, Any]:
    """value/trust/why for one field of the status frame."""
    level = (snap.get("trust") or {}).get(trust_key or key)
    raw = (snap.get("status") or {}).get(key) if value is ... else value
    if not snap.get("fresh"):
        return {"value": None, "trust": level,
                "why": "no fresh status frame, so the present value is unknown"}
    if level is None or raw is None:
        return {"value": None, "trust": level,
                "why": "this firmware's status frame does not carry it"}
    out: dict[str, Any] = {"value": raw, "trust": level}
    if level == frames.CONTRADICTED:
        out["value"] = None
        out["why"] = ("the frame did not agree with the controller here, so "
                      "the value is not shown")
    elif level == frames.DOCUMENTED:
        out["why"] = ("read from the position the vendor manual gives; not "
                      "yet confirmed on this firmware, so not used by any "
                      "guard")
    return out


def robot_status(snap: dict[str, Any], *, last_set_mode: str | None,
                 safe_outputs=()) -> dict[str, Any]:
    """The status document served at GET /api/v1/robot/status."""
    mode = _item(snap, "robot_mode")
    if mode["value"] is not None:
        mode["value"] = MODES.get(mode["value"], f"unknown ({mode['value']})")
    mode["last_set_by_gateway"] = last_set_mode
    mode["agrees"] = (None if mode["value"] is None or last_set_mode is None
                      else mode["value"] == last_set_mode)

    estop = _item(snap, "estop")
    if estop["value"] is not None:
        estop["value"] = bool(estop["value"])

    prog = _item(snap, "program_state", snap.get("program_state"))
    if prog["value"] is not None:
        prog["value"] = PROGRAM_STATES.get(prog["value"],
                                           f"unknown ({prog['value']})")

    fault = _item(snap, "main_errcode", trust_key="error_codes")
    if fault["value"] is not None:
        st = snap["status"]
        fault["value"] = {"main": st["main_errcode"], "sub": st["sub_errcode"],
                          "faulted": bool(st["main_errcode"]
                                          or st["sub_errcode"])}

    moving = _item(snap, "motion_done")
    if moving["value"] is not None:
        moving["value"] = not moving["value"]

    dout = _item(snap, "digital_out")
    din = _item(snap, "digital_in")
    for it in (dout, din):
        if it["value"] is not None:
            it["value"] = [(it["value"] >> i) & 1 for i in range(16)]

    tool_do = _item(snap, "tool_do")
    outputs = []
    for o in safe_outputs:
        if o.kind == "digital":
            now = None if dout["value"] is None else dout["value"][o.index]
        elif o.kind == "tool_digital":
            now = (None if tool_do["value"] is None
                   else (tool_do["value"] >> o.index) & 1)
        else:
            continue
        outputs.append({
            "name": o.name or f"{o.kind} output {o.index}", "index": o.index,
            "kind": o.kind,
            "safe_value": int(o.safe_value), "value": now,
            "safe": None if now is None else now == int(o.safe_value)})

    joints_trust = (snap.get("trust") or {}).get("joints")
    return {
        "fresh": bool(snap.get("fresh")),
        "age_s": snap.get("age_s"),
        "stream_connected": bool(snap.get("connected")),
        "frame_len": snap.get("frame_len"),
        "layout": snap.get("layout"),
        "stream_error": snap.get("error"),
        "dropped_frames": snap.get("dropped_frames"),
        "counter_step": snap.get("counter_step"),
        "frame_hz": snap.get("frame_hz"),
        "mode": mode,
        "estop": estop,
        "program_state": prog,
        "fault": fault,
        "moving": moving,
        "position": {
            "trust": joints_trust,
            "joints": snap.get("joints") if snap.get("fresh") else None,
            "tcp": snap.get("tcp") if snap.get("fresh") else None,
        },
        # Readings withheld in the newest frame because a number in them is
        # NaN or an infinity, and how many frames so far withheld one. A
        # position that is null although it is trusted is named here.
        "not_finite": list(snap.get("not_finite") or []),
        "not_finite_frames": snap.get("not_finite_frames", 0),
        "digital_outputs": dout,
        "digital_inputs": din,
        "safe_outputs": outputs,
        # Said out loud, because a blank here reads as "fine". The CNDE
        # source (fws/cnde.py) carries these; the 8083 frame does not.
        "enabled": _enabled(snap),
        "safety_inputs": _safety_inputs(snap),
        "collision": _collision(snap),
        "program": _program(snap),
        "note": ("Software reading of the controller's own report. It is "
                 "not a safety function and does not replace looking at "
                 "the cell."),
    }


def _has(snap: dict[str, Any], key: str) -> bool:
    return (snap.get("trust") or {}).get(key) is not None


def _enabled(snap: dict[str, Any]) -> dict[str, Any]:
    if not _has(snap, "enabled"):
        return {"value": None, "why": NOT_IN_FRAME}
    it = _item(snap, "enabled")
    if it["value"] is not None:
        # rbt_enable_state; 1 = enabled per the vendor SDK's state struct.
        it["value"] = bool(it["value"])
    return it


def _safety_inputs(snap: dict[str, Any]) -> dict[str, Any]:
    if not _has(snap, "safety_inputs"):
        return {"value": None, "why": (
            "the two safety stop inputs (SI0, SI1) are not in the 8083 "
            "status frame; " + NOT_IN_FRAME.split(", and ")[1])}
    st = snap.get("status") or {}
    both = (None if st.get("safety_stop0") is None
            or st.get("safety_stop1") is None
            else {"si0": st["safety_stop0"], "si1": st["safety_stop1"]})
    return _item(snap, "safety_inputs", both)


def _collision(snap: dict[str, Any]) -> dict[str, Any]:
    if not _has(snap, "collision_state"):
        return {"value": None, "why": (
            "no collision flag in this frame; a collision shows up as a "
            "fault code")}
    it = _item(snap, "collision_state")
    if it["value"] is not None:
        it["value"] = bool(it["value"])
    return it


def _program(snap: dict[str, Any]) -> dict[str, Any]:
    """The line the running program is on and its file, where the source
    reports them (CNDE line_number and cur_lua_file_name)."""
    st = snap.get("status") or {}
    fresh = bool(snap.get("fresh"))
    return {
        "line": st.get("prog_cur_line") if fresh else None,
        "file": (snap.get("program_file") or snap.get(
            "loaded_program_truncated")) if fresh else None,
        # The controller sends the name in a fixed-width field; a name that
        # fills it may be cut short (FR20, 3.9.8: 20 bytes).
        "file_may_be_cut": (bool(snap.get("program_file_cut"))
                            if fresh else None),
        "abnormal_stop": st.get("abnormal_stop") if fresh else None,
        "motion_queue": st.get("motion_queue_len") if fresh else None,
    }


# After the gateway sets the mode, the next frames may still show the old
# one. A mismatch inside this window is the frame catching up, not a person.
MODE_SETTLE_S = 1.0


def motion_refusal(snap: dict[str, Any], *, last_set_mode: str | None,
                   last_set_mode_at: float | None = None,
                   check_mode: bool = True) -> str | None:
    """Why motion must not be started now, or None when nothing known
    forbids it. Reads only trusted fields from a fresh frame."""
    if not snap.get("connected"):
        return ("the status stream from the controller is not connected, so "
                "the arm's position is unknown")
    if not snap.get("fresh"):
        age = snap.get("age_s")
        return ("the last status frame is "
                + ("missing" if age is None else f"{age:.1f} s old")
                + ", so the arm's position is unknown")
    trust = snap.get("trust") or {}
    if "joints" in (snap.get("not_finite") or ()):
        # Withheld by the reader (fws/finite.py). Said in its own words:
        # the place in the frame is trusted, the numbers in it are not
        # numbers.
        return ("the joint positions in the last status frame are not "
                "finite numbers (NaN or infinity), so the arm's position "
                "is unknown")
    if snap.get("joints") is None:
        return (f"the joint positions in this firmware's status frame "
                f"({snap.get('frame_len')} bytes) are "
                f"{trust.get('joints') or 'not known'}, so the arm's "
                f"position is unknown. See GET /api/v1/telemetry/layout")
    if not check_mode:
        return None
    st = snap.get("status") or {}
    if trust.get("estop") in frames.TRUSTED and st.get("estop"):
        return ("the E-stop is active. Release and reset it at the "
                "cell; the gateway never resets it")
    if trust.get("robot_mode") in frames.TRUSTED:
        mode = MODES.get(st.get("robot_mode"))
        if mode == "drag":
            return ("the robot is in drag mode: someone is guiding it by "
                    "hand at the cell")
        settling = (last_set_mode_at is not None and snap.get("ts") is not None
                    and snap["ts"] - last_set_mode_at < MODE_SETTLE_S)
        if last_set_mode is not None and mode != last_set_mode and not settling:
            return (f"the controller reports {mode} mode, but the gateway "
                    f"last set {last_set_mode}. Someone changed it at the "
                    f"pendant, and the person at the cell is in charge. To "
                    f"take over, set the mode again (PUT /api/v1/robot/mode)")
    return None
