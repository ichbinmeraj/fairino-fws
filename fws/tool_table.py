"""Does the controller's tool table agree with the tool it is using?

Measured on the FR20 after its upgrade to 3.9.8 (17 Dec 2026): the upgrade
reset the per-slot tool table (slots 0 and 2-14 read zero by number) while
the active tool number and offset survived in user.config. Forward
kinematics and the TCP looked right, but GetInverseKinRef appears to use the
slot table, and inverse kinematics came out 128 mm low: the length of the
sander.

So before anything solves joints for a Cartesian pose, the active tool's
offset (GetTCPOffset) is compared with its slot read by number
(GetToolCoordWithID, from 3.8.6). Disagreement refuses the work. A
firmware without the lookup gives `None`: not checked, and said so.

Reads only.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

#: Same tool within this much, mm for x/y/z and degrees for rx/ry/rz.
TOL_MM = 0.5
TOL_DEG = 0.1


def _six(reply: Any) -> list[float] | None:
    """[0, a, b, c, d, e, f] -> [a..f]; anything else -> None."""
    if not isinstance(reply, list) or not reply or reply[0] != 0:
        return None
    vals = reply[1:7] if len(reply) >= 7 else (
        reply[1] if len(reply) == 2 and isinstance(reply[1], list) else None)
    if not vals or len(vals) < 6:
        return None
    try:
        return [float(v) for v in vals[:6]]
    except (TypeError, ValueError):
        return None


def check(call: Callable[..., Any]) -> dict[str, Any]:
    """`call(method, *args)` is the driver's raw call. Returns
    {"agrees": True | False | None, "active", "offset", "slot_value",
    "detail"}. Never raises for a controller that does not answer."""
    def read(method: str, *args: Any) -> Any:
        try:
            return call(method, *args)
        except Exception:
            return None

    num = read("GetActualTCPNum", 0)
    active = (int(num[1]) if isinstance(num, list) and len(num) > 1
              and num[0] == 0 else None)
    offset = _six(read("GetTCPOffset", 0))
    out: dict[str, Any] = {"agrees": None, "active": active,
                           "offset": offset, "slot_value": None}
    if active is None or offset is None:
        out["detail"] = ("the active tool or its offset could not be read, "
                         "so the tool table was not checked")
        return out
    slot = _six(read("GetToolCoordWithID", active))
    out["slot_value"] = slot
    if slot is None:
        out["detail"] = ("this controller does not read a tool slot by "
                         "number (GetToolCoordWithID, from 3.8.6), so the "
                         "tool table was not checked")
        return out
    worst_mm = max(abs(a - b) for a, b in zip(offset[:3], slot[:3],
                                               strict=True))
    worst_deg = max(abs(a - b) for a, b in zip(offset[3:], slot[3:],
                                                strict=True))
    out["agrees"] = worst_mm <= TOL_MM and worst_deg <= TOL_DEG
    out["detail"] = (
        f"tool {active}: the active offset and slot {active} agree"
        if out["agrees"] else
        f"tool {active} is active with offset "
        f"{[round(v, 1) for v in offset]}, but slot {active} reads "
        f"{[round(v, 1) for v in slot]} (up to {worst_mm:.1f} mm and "
        f"{worst_deg:.1f} deg apart). The controller's inverse kinematics "
        f"use the slot, so joints solved now would be wrong by that much. "
        f"Write the tool to slot {active} again (Setup > Tools > apply), "
        f"then retry. Seen after the FR20's upgrade to 3.9.8, which reset "
        f"the tool table")
    return out


def refusal(call: Callable[..., Any]) -> str | None:
    """Why joints must not be solved now, or None. Only a disagreement
    refuses; an unchecked table does not."""
    c = check(call)
    return c["detail"] if c["agrees"] is False else None
