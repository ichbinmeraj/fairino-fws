"""The base of every model the gateway reads from outside.

A request body, the settings and a stored recipe are read by pydantic, and
pydantic takes NaN and the infinities for numbers. They come as the tokens
NaN and Infinity, which Python's JSON reader accepts although they are not
JSON; as a number too large to hold, such as 1e999; and as text ("nan",
"inf"), which a model reads as the number where a number is asked for.

NaN compares false with everything, so a NaN limit limits nothing and a NaN
target is inside every range it is checked against. An infinity passes
every "at least" check. The driver sends neither to a controller
(fws/protocol/wire_values.py), but a route that makes two calls has made
the first by the time the second is refused, and a setting is never sent
at all: it is compared with.

So a number that is not finite is refused where it comes in, by every model
at once. A model in this package is a FiniteModel;
tests/test_numbers_from_outside.py asks every number of every request body
and of the settings.

What the gateway reads from a controller is a different matter
(fws/finite.py), and so is what it writes to one.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class FiniteModel(BaseModel):
    """A pydantic model in which no number is NaN or an infinity."""

    model_config = ConfigDict(allow_inf_nan=False)
