"""Is the joint torque in the status data what the controller itself says?

Where the status data carries joint torque that nothing has compared on
this robot software (over CNDE, and in the 657-byte frame on 8083), the
gateway shows it labelled "unconfirmed" and relies on it for nothing. This
module is the judgement that can take the label off: the reading in the
stream beside the controller's answer to GetJointTorques, taken while the
arm is still. fws/app.py asks the question and reports the verdict to the
trust store, which counts (fws/trust.py, fws/cnde.py).

What the comparison can show is that the stream holds the same quantity as
the controller's own call, in the same unit and order. On the 8083 frame of
robot software 3.8 it did not: the frame carries milli-N·m where the call
answers N·m. That is the kind of error to find, and it shows only on a
joint that carries load: six numbers near zero agree with six numbers near
zero in any unit, sign and order.

The reading is an estimate from motor current and it moves. So the stream
is read twice, before and after the controller answers. If its own two
readings differ by more than the tolerance, the answer between them proves
nothing either way, and noise cannot contradict a reading that is right.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

#: Two readings of one joint are the same within this, whichever is larger.
TOL_NM = 1.0
TOL_REL = 0.10
#: A joint that carries at least this makes a match worth counting.
LOADED_NM = 5.0

#: The verdicts of judge().
MATCH = "match"            # the same, and a joint carries load: evidence for
MISMATCH = "mismatch"      # not the same: evidence against
UNLOADED = "unloaded"      # the same, about nothing: no evidence
UNSTEADY = "unsteady"      # the stream moved between its readings: none

ATTEST = ("POST /api/v1/telemetry/trust/joint_torque/attest once someone "
          "at the cell has seen it follow the arm: joints 2 and 3 carry the "
          "arm's weight, so their reading changes with the pose")


@dataclass(frozen=True)
class Verdict:
    kind: str
    detail: str


def tolerance(value_nm: float) -> float:
    """How far two readings of a joint carrying `value_nm` may be apart."""
    return max(TOL_NM, TOL_REL * abs(value_nm))


def six(values: Any) -> list[float] | None:
    """The first six of `values` as finite numbers, or None when they are
    not that: too few, not numbers, NaN or an infinity."""
    if not isinstance(values, (list, tuple)) or len(values) < 6:
        return None
    out = []
    for v in values[:6]:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        if not math.isfinite(v):
            return None
        out.append(float(v))
    return out


def _shown(values: Sequence[float]) -> str:
    return "[" + ", ".join(f"{v:.2f}" for v in values) + "]"


def judge(before: Sequence[float], after: Sequence[float],
          controller: Sequence[float]) -> Verdict:
    """Compare the stream's joint torque with the controller's answer.

    `before` and `after` are the stream's readings on either side of the
    answer, all three as six finite numbers in N·m.
    """
    for i, (b, a, c) in enumerate(zip(before, after, controller,
                                      strict=True)):
        if abs(a - b) > tolerance(c):
            return Verdict(UNSTEADY, (
                f"joint {i + 1} read {b:.2f} then {a:.2f} N·m in the "
                f"stream while the controller was asked"))
    worst, worst_by = None, 0.0
    for i, (b, a, c) in enumerate(zip(before, after, controller,
                                      strict=True)):
        # How far the answer lies outside what the stream read around it.
        outside = max(min(a, b) - c, c - max(a, b), 0.0)
        over = outside - tolerance(c)
        if over > worst_by:
            worst, worst_by = i, over
    if worst is not None:
        return Verdict(MISMATCH, (
            f"joint {worst + 1}: stream {after[worst]:.2f} N·m, controller "
            f"{controller[worst]:.2f} N·m; stream {_shown(after)}, "
            f"controller {_shown(controller)}"))
    largest = max(abs(c) for c in controller)
    apart = max(abs(a - c) for a, c in zip(after, controller, strict=True))
    if largest < LOADED_NM:
        return Verdict(UNLOADED, (
            f"the largest is {largest:.2f} N·m; a match counts from "
            f"{LOADED_NM:g} N·m on a joint"))
    return Verdict(MATCH, (
        f"largest difference {apart:.2f} N·m with up to {largest:.2f} N·m "
        f"on a joint"))


class Asked:
    """What one gateway knows about asking its controller: whether the
    controller answers the call at all, and what the last turn said."""

    def __init__(self) -> None:
        #: Why the controller cannot be asked, once it has said so with a
        #: fault. A fact about that controller, so it lasts as long as the
        #: gateway is pointed at it.
        self.unanswered: str | None = None
        self.last: str | None = None

    def said(self, what: str) -> str:
        self.last = what
        return what


def how_it_is_confirmed(*, comparing: bool, unanswered: str | None) -> str:
    """The sentence for a reading that is still unconfirmed: what will
    confirm it. `comparing` is whether the gateway's comparisons with the
    controller run at all (safety.cross_check_s)."""
    if unanswered:
        return (f"This controller does not answer GetJointTorques "
                f"({unanswered}), so the gateway cannot compare the reading "
                f"with it. Only a person can confirm it: {ATTEST}")
    if not comparing:
        return (f"The gateway's comparisons with the controller are "
                f"switched off (safety.cross_check_s is 0). A person can "
                f"confirm it: {ATTEST}")
    return (f"The gateway compares it with the controller's own answer "
            f"(GetJointTorques) while the arm is still and a joint carries "
            f"at least {LOADED_NM:g} N·m, and confirms it after three "
            f"matches. A person can confirm it sooner: {ATTEST}")
