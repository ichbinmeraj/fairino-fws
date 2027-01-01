"""How hard a sanding tool pushes, where another program owns the value.

A job page or run program beside the gateway may own the push of its
sanding jobs: it knows the limits, keeps the values and puts them into the
next run. Without this module the console could show none of that, and a
second value kept here would sooner or later differ from the one that is
used.

So nothing is kept here. The owner OFFERS its values and limits and renews
the offer while it runs. The console shows the offer. A change that a
person makes there is held for the owner, who fetches it with the next
renewal, takes or refuses it, and says which. What the console shows next
is again what the owner says.

- The gateway asks the controller nothing for this and sends it nothing.
- It calls nobody: the owner comes to the gateway, so there is no address
  and no password of another program here.
- An offer lapses by itself, and so does a change nobody fetched: a value
  chosen a while ago must not come into force later, unseen.
- It is kept in memory. After a restart the owner offers again.
"""
from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from typing import Any

from pydantic import Field, field_validator, model_validator

from .finite_model import FiniteModel
from .start_notice import plain_line

#: How long an offer stands unless its owner says otherwise.
DEFAULT_TTL_S = 10.0
#: The longest: an owner that is busy says once that it is locked, and then
#: need not come back before its run is over.
MAX_TTL_S = 14400.0
#: How long a change waits for the owner.
CHANGE_LIFE_S = 15.0
MAX_PARTS = 12
#: How far off a step a value may be, in steps: rounding, and no more.
_ROUNDING = 1e-6


def _plain(text: str | None, most: int) -> str | None:
    if text is None:
        return None
    text = plain_line(text)
    if len(text) > most:
        raise ValueError(f"at most {most} characters")
    return text


class PushPart(FiniteModel):
    """The push of one part of the job, in N."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    label: str = Field(description="the name a person reads")
    min: float = Field(gt=0, le=500)
    max: float = Field(gt=0, le=500)
    step: float = Field(gt=0, le=500)
    default: float
    value: float = Field(description="what the next run uses")
    last_set: float | None = Field(
        default=None, description="what the last measured run was set to")
    last_median: float | None = Field(
        default=None, description="what that run measured: the median")
    last_max: float | None = Field(
        default=None, description="and the largest")

    @field_validator("label")
    @classmethod
    def _label(cls, text: str) -> str:
        return _plain(text, 40) or ""

    @model_validator(mode="after")
    def _inside(self) -> PushPart:
        for name in ("default", "value"):
            why = self.refuses(getattr(self, name))
            if why:
                raise ValueError(f"{name}: {why}")
        return self

    def refuses(self, value: float) -> str | None:
        """Why `value` cannot be set, or None."""
        steps = (value - self.min) / self.step
        if (self.min <= value <= self.max
                and abs(steps - round(steps)) < _ROUNDING):
            return None
        return (f"{self.label} takes {self.min:g} to {self.max:g} N in "
                f"steps of {self.step:g} N, not {value:g} N")


class PushAnswer(FiniteModel):
    """What the owner did with a change."""

    id: str = Field(max_length=64)
    taken: bool
    message: str | None = None

    @field_validator("message")
    @classmethod
    def _message(cls, text: str | None) -> str | None:
        return _plain(text, 300)


class PushOffer(FiniteModel):
    owner: str = Field(description="who keeps the values, for a person")
    parts: list[PushPart] = Field(min_length=1, max_length=MAX_PARTS)
    locked: str | None = Field(
        default=None,
        description="why nothing can be changed now, for example a run")
    ttl_s: float = Field(default=DEFAULT_TTL_S, gt=0, le=MAX_TTL_S,
                         description="seconds until the offer lapses")
    answer: PushAnswer | None = Field(
        default=None, description="to the change that was fetched last")

    @field_validator("owner")
    @classmethod
    def _owner(cls, text: str) -> str:
        return _plain(text, 60) or ""

    @field_validator("locked")
    @classmethod
    def _locked(cls, text: str | None) -> str | None:
        return _plain(text, 200)

    @model_validator(mode="after")
    def _once(self) -> PushOffer:
        ids = [p.id for p in self.parts]
        if len(set(ids)) != len(ids):
            raise ValueError("a part is offered twice")
        return self


class PushRefused(Exception):
    """A change that is not held for the owner, and why. `status` is the
    HTTP status that says it."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


class PushSetting:
    """The one offer that stands, and the one change that waits for it."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._offer: PushOffer | None = None
        self._until = 0.0
        self._change: dict[str, Any] | None = None
        self._change_until = 0.0
        self._answer: dict[str, Any] | None = None

    def _drop_lapsed(self) -> None:
        now = self._clock()
        if self._offer is not None and now >= self._until:
            self._offer = None
        if self._change is not None and now >= self._change_until:
            self._answer = {
                "id": self._change["id"], "taken": False,
                "message": "The program that keeps the values did not "
                           "answer. Nothing was changed."}
            self._change = None

    def offer(self, offer: PushOffer) -> dict[str, Any] | None:
        """Put `offer` in place of the one that stands. Returns the change
        that waits for the owner, or None. It is returned again until it is
        answered, so that an answer lost on the way loses no change."""
        with self._lock:
            self._drop_lapsed()
            answer = offer.answer
            if (answer is not None and self._change is not None
                    and answer.id == self._change["id"]):
                self._answer = answer.model_dump()
                self._change = None
            self._offer = offer
            self._until = self._clock() + offer.ttl_s
            return dict(self._change) if self._change else None

    def ask(self, values: dict[str, float], by: str) -> dict[str, Any]:
        """Hold a change for the owner. Raises PushRefused."""
        with self._lock:
            self._drop_lapsed()
            offer = self._offer
            if offer is None:
                raise PushRefused("No program offers a push setting now.")
            if offer.locked:
                raise PushRefused(offer.locked)
            if self._change is not None:
                raise PushRefused("Another change is still on its way.")
            parts = {p.id: p for p in offer.parts}
            for name, value in values.items():
                if name not in parts:
                    raise PushRefused(f"There is no part {name!r}.", 422)
                why = parts[name].refuses(value)
                if why:
                    raise PushRefused(why, 422)
            self._change = {"id": secrets.token_hex(6),
                            "values": dict(values), "by": by}
            self._change_until = self._clock() + CHANGE_LIFE_S
            return dict(self._change)

    def view(self) -> dict[str, Any]:
        with self._lock:
            self._drop_lapsed()
            offer = self._offer
            return {
                "offer": offer.model_dump(exclude={"answer", "ttl_s"})
                if offer else None,
                "change": dict(self._change) if self._change else None,
                "answer": dict(self._answer) if self._answer else None,
            }
