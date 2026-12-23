"""What is never put on the wire.

XML-RPC's <double> has no "not a number" and no infinity, and its <int> is
32 bits. Python's client library refuses an integer beyond that with an
OverflowError, which no caller expects, and it writes nan and inf all the
same, as <double>nan</double>. What a controller makes of that is not
known, and a command that moves an arm is no way to find out.

JSON as Python reads it has NaN and Infinity, 1e999 reads as infinity, and
arithmetic makes both from ordinary numbers. So this is asked once, where
every call passes: see RobotDriver._call.
"""
from __future__ import annotations

import math
from typing import Any

#: The range of XML-RPC's <int>, which is also xmlrpc.client's own limit.
INT_MIN, INT_MAX = -(2 ** 31), 2 ** 31 - 1

Where = tuple[int | str, ...]


def _float(value: float) -> str | None:
    if math.isfinite(value):
        return None
    return f"{value!r} is not a finite number"


def _int(value: int) -> str | None:
    if INT_MIN <= value <= INT_MAX:
        return None
    return (f"{value} does not fit XML-RPC's 32-bit integer "
            f"({INT_MIN} to {INT_MAX})")


def unsendable(value: Any) -> tuple[Where, str] | None:
    """The first number in `value` that cannot be sent, as where it is and
    why, or None when everything can go.

    Where is the path to it, outermost first: for the arguments of a call,
    (1, 3) is element 3 of argument 1, and () is `value` itself. Lists,
    tuples and the values of a dict are searched; text is text, whatever it
    spells."""
    kind = type(value)
    why: str | None
    if kind is float:
        why = _float(value)
        return ((), why) if why else None
    if kind is bool or kind is str or value is None:
        return None
    if kind is int:
        why = _int(value)
        return ((), why) if why else None
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found = unsendable(item)
            if found is not None:
                return (index, *found[0]), found[1]
        return None
    if isinstance(value, dict):
        for key, item in value.items():
            found = unsendable(item)
            if found is not None:
                return (str(key), *found[0]), found[1]
        return None
    if isinstance(value, float):
        why = _float(value)
        return ((), why) if why else None
    if isinstance(value, int):
        why = _int(value)
        return ((), why) if why else None
    return None
