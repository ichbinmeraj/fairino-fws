"""Does the joint torque in the status data hold what the controller's own
call answers?

Where the status data carries joint torque (over CNDE, and in the 657-byte
frame on 8083), the gateway shows it as the controller reports it, labelled
"unconfirmed", and relies on it for nothing. This module is the judgement
behind one sentence about that reading: that it is the number
GetJointTorques answers. fws/app.py asks the question while the arm is
still and reports the verdict to the trust store (fws/trust.py,
fws/cnde.py).

What the comparison can show is where the number comes from: the same
quantity as the controller's own call, on the same scale and in the same
order. On the 8083 frame of robot software 3.8 it did not at first: the
frame carries a thousand times what the call answers. That is the kind of
error to find. Three comparisons in a row that are far apart mean the
gateway reads something else, and the reading is taken off the screen.

What it cannot show is what the number measures, so a match never confirms
the reading. The manual calls both N·m. On an FR20 with robot software
3.9.8 the call answered the number the stream carries, and one unit of that
number was about 140 N·m at the joint (docs/joint-torque.md). Only a person
who compared the reading with a known torque can say what it is, and that
is what an attestation is for.

Nothing here names a unit, and no threshold is one. "The same" and "far
apart" are shares of the largest of the numbers compared, so the judgement
holds on whatever scale a controller reports. One floor is a plain number,
LOADED: below it six numbers are all near zero, and near zero agrees with
near zero on any scale and in any order.

The reading moves at rest. So the stream is read twice, before and after
the controller answers. If its own two readings are not the same, the
answer between them proves nothing either way.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

#: Two readings are the same when no joint differs by more than this share
#: of the largest of the numbers compared. On the FR20 the reading of
#: joint 2 wandered over 0.19 at rest around 2.4, which is 8 %.
SAME_WITHIN = 0.10
#: They are far apart when a joint differs by more than this share: a wrong
#: sign, two joints changed over, another scale. Between the two shares
#: nothing is settled, so that noise or a reading that lags can never take
#: a reading off the screen.
APART_FROM = 0.50
#: The largest of the numbers must be at least this for a comparison to
#: count at all. Five times the wander of the FR20's largest joints at
#: rest; an arm whose numbers stay below it is never compared.
LOADED = 1.0
#: After a comparison that settled nothing, the controller is asked again
#: only once a joint has moved this far: the reading at rest depends on the
#: pose, so the same pose would say the same thing.
SAME_POSE_DEG = 1.0

#: The verdicts of judge().
MATCH = "match"            # the same, and large enough to count: agreement
MISMATCH = "mismatch"      # far apart: the gateway reads something else
UNCLEAR = "unclear"        # neither the same nor far apart: nothing
UNLOADED = "unloaded"      # all near zero: nothing
UNSTEADY = "unsteady"      # the stream moved between its readings: nothing

ATTEST = ("POST /api/v1/telemetry/trust/joint_torque/attest, and only "
          "after comparing the reading with a torque that is known in N·m "
          "at the joint: the arm's own weight on joint 2 or 3 in a pose "
          "where it can be worked out, or a known weight held at a known "
          "distance. That the reading follows the arm is not enough: a "
          "number on any scale does that")


#: Why the reading has no unit until a person gives it one.
NO_UNIT = ("The controller's manual gives this reading in N·m. Nothing has "
           "shown that on this arm, and on the one arm where it was "
           "compared with the arm's own weight (an FR20, robot software "
           "3.9.8) one unit of it was about 140 N·m at the joint: "
           "docs/joint-torque.md. So the numbers stand as the controller "
           "reports them, without a unit.")

#: What attesting this reading claims, for the route that takes it.
ATTESTING = ("this makes the gateway report the reading in N·m at the "
             "joint, and the metric, the recorder and the ROS bridge take "
             "it as that. Resend with confirm=true only after comparing it "
             "with a torque that is known in N·m at the joint: the arm's "
             "own weight on joint 2 or 3 in a pose where it can be worked "
             "out, or a known weight held at a known distance. That the "
             "reading follows the arm is not enough: a number on any scale "
             "does that (docs/joint-torque.md)")


@dataclass(frozen=True)
class Verdict:
    kind: str
    detail: str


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


def _n(v: float) -> str:
    """A reading as the stream shows it: four decimals at most (its
    smallest steps are thousandths), and never an exponent."""
    text = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _shown(values: Sequence[float]) -> str:
    return "[" + ", ".join(_n(v) for v in values) + "]"


def judge(before: Sequence[float], after: Sequence[float],
          controller: Sequence[float]) -> Verdict:
    """Compare the stream's joint torque with the controller's answer.

    `before` and `after` are the stream's readings on either side of the
    answer, all three as six finite numbers as reported.
    """
    scale = max(abs(v) for v in (*before, *after, *controller))
    if scale < LOADED:
        return Verdict(UNLOADED, (
            f"the largest of them is {_n(scale)}, and a comparison counts "
            f"from {LOADED:g}"))
    same, apart = SAME_WITHIN * scale, APART_FROM * scale
    for i, (b, a) in enumerate(zip(before, after, strict=True)):
        if abs(a - b) > same:
            return Verdict(UNSTEADY, (
                f"joint {i + 1} read {_n(b)} then {_n(a)} in the stream "
                f"while the controller was asked"))
    worst, worst_by = 0, 0.0
    for i, (b, a, c) in enumerate(zip(before, after, controller,
                                      strict=True)):
        # How far the answer lies outside what the stream read around it.
        outside = max(min(a, b) - c, c - max(a, b), 0.0)
        if outside > worst_by:
            worst, worst_by = i, outside
    both = (f"joint {worst + 1}: stream {_n(after[worst])}, controller "
            f"{_n(controller[worst])}; stream {_shown(after)}, controller "
            f"{_shown(controller)}")
    if worst_by > apart:
        return Verdict(MISMATCH, both)
    if worst_by > same:
        return Verdict(UNCLEAR, both)
    return Verdict(MATCH, (
        f"largest difference {_n(worst_by)} with up to {_n(scale)} on a "
        f"joint"))


def same_pose(a: Sequence[float] | None, b: Sequence[float] | None) -> bool:
    """Whether two sets of joint angles are one pose for this purpose."""
    if a is None or b is None or len(a) != len(b):
        return False
    return all(abs(x - y) <= SAME_POSE_DEG for x, y in zip(a, b, strict=True))


class Asked:
    """What one gateway knows about asking its controller: whether the
    controller answers the call at all, what the last turn said, and where
    the arm stood when a comparison last settled nothing."""

    def __init__(self) -> None:
        #: Why the controller cannot be asked, once it has said so with a
        #: fault. A fact about that controller, so it lasts as long as the
        #: gateway is pointed at it.
        self.unanswered: str | None = None
        self.last: str | None = None
        #: The joint angles of the last comparison that was unloaded or
        #: unclear. None after one that settled something.
        self.nothing_at: list[float] | None = None

    def said(self, what: str) -> str:
        self.last = what
        return what


def what_is_known(*, agrees: bool, comparing: bool,
                  unanswered: str | None) -> str:
    """The sentences for a reading nobody has confirmed: what the
    comparison with the controller has shown, and what would confirm it.
    `agrees` is whether the stream was found to hold the controller's own
    answer; `comparing` whether the gateway's comparisons run at all
    (safety.cross_check_s)."""
    if agrees:
        compared = ("It was compared with the controller's own answer "
                    "(GetJointTorques) and holds the same number. That "
                    "shows where the number comes from, not what it "
                    "measures.")
    elif unanswered:
        compared = (f"This controller does not answer GetJointTorques "
                    f"({unanswered}), so the gateway cannot compare the "
                    f"reading with it.")
    elif not comparing:
        compared = ("The gateway's comparisons with the controller are "
                    "switched off (safety.cross_check_s is 0).")
    else:
        compared = ("The gateway compares it with the controller's own "
                    "answer (GetJointTorques) while the arm is still. "
                    "Three matches show where the number comes from, not "
                    "what it measures.")
    return f"{compared} A person can confirm the unit: {ATTEST}."
