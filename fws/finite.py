"""Numbers that are not finite, where the gateway reads them.

A status frame can carry NaN or an infinity where a number belongs: the
FR20's did, in its force block, during a fault (robot software 3.8.1.1,
16 Dec 2026). Such a value must not travel on. JSON cannot carry it, and
every comparison with NaN is false, so "above the limit", "moved" and
"differs from the controller" all answer no.

The readers (fws/telemetry.py, fws/cnde.py) therefore hand on a reading only
when every number in it is finite. Otherwise the reading is None, as it is
when its place in the frame is not trusted, and its name is in the
snapshot's `not_finite`.

The readers are not the only way in: a controller's answer to a read may
hold NaN too, and so may a number worked out from one. So wherever the
gateway writes JSON for someone else to read, `dumps` below writes null for
such a number, as a browser's JSON.stringify does, and never the tokens NaN
or Infinity, which are not JSON and which a strict parser refuses.

What the gateway writes to a controller has its own check, in
fws/protocol/wire_values.py.
"""
from __future__ import annotations

import json
import math
from typing import Any, TypeVar

T = TypeVar("T")


def finite(value: Any) -> bool:
    """False when the value is NaN or an infinity, or is a list or tuple
    that holds one. Anything that is not a float counts as finite."""
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, (list, tuple)):
        # The readers ask this of every reading of every frame, and a
        # reading is a plain list of numbers: one sum answers for all of
        # them, because a NaN or an infinity anywhere makes the sum one.
        # A sum that is not finite proves nothing (two large numbers
        # overflow), and what cannot be summed is not such a list, so
        # both are looked at number by number.
        try:
            if math.isfinite(sum(value)):
                return True
        except (TypeError, OverflowError):
            pass
        return all(finite(v) for v in value)
    return True


class Withheld:
    """The readings of one frame that are not handed on because a number in
    them is not finite."""

    def __init__(self) -> None:
        self.names: set[str] = set()

    def take(self, name: str, value: T, *, shown: bool = True) -> T | None:
        """The value, or None when a number in it is not finite.

        The name is kept only for a reading that would have been shown.
        Bytes the reader does not show (a place in the frame that nobody
        has confirmed, or that is known to hold something else) may decode
        to NaN on every frame without any reading having gone missing.
        """
        if value is None or finite(value):
            return value
        if shown:
            self.names.add(name)
        return None


def without_non_finite(value: Any) -> Any:
    """A copy in which every NaN and infinity is None, through dicts, lists
    and tuples (a tuple comes back as a list, as JSON writes it). What was
    given is not changed."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: without_non_finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [without_non_finite(v) for v in value]
    return value


def dumps(value: Any, **kw: Any) -> str:
    """json.dumps, except that a NaN or an infinity is written as null.

    The ordinary case costs nothing extra: the value is only walked when
    the standard writer has refused it.
    """
    try:
        return json.dumps(value, allow_nan=False, **kw)
    except ValueError as refused:
        # Also raised for a structure that contains itself, which the walk
        # cannot get through either: then the first refusal stands.
        try:
            cleaned = without_non_finite(value)
        except RecursionError:
            raise refused from None
        return json.dumps(cleaned, allow_nan=False, **kw)
