"""The routes of the push setting that another program owns (push_setting.py)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import Field

from .control import LeaseRefused
from .finite_model import FiniteModel
from .push_setting import MAX_PARTS, PushOffer, PushRefused

PATH = "/api/v1/sanding/push-setting"


class PushChange(FiniteModel):
    values: dict[str, float] = Field(
        min_length=1, max_length=MAX_PARTS,
        description="the new push in N, by the id of the part")


def build(get_setting, get_control, audit) -> APIRouter:
    api = APIRouter(tags=["sanding"])

    def _actor(request: Request) -> str:
        return getattr(request.state, "api_key_label", None) or "anonymous"

    @api.get(PATH)
    def read_push_setting() -> dict[str, Any]:
        """The push setting another program offers, or `offer: null`.

        `change` is one that still waits for that program, `answer` what
        became of the latest one. Asks the controller nothing."""
        return get_setting().view()

    @api.put(PATH)
    def offer_push_setting(body: PushOffer) -> dict[str, Any]:
        """For the program that owns the values: offer them, and fetch a change.

        Send it again before `ttl_s` is up, or the offer lapses. `change` in
        the answer is what a person asked for, or null: check it, take it or
        refuse it, and offer again with `answer` and the values as they are
        then. It comes again until it is answered, and lapses after 15 s.
        Needs no control, because it changes nothing in the cell. Sends
        nothing to the controller."""
        return {"change": get_setting().offer(body)}

    @api.post(PATH + "/change")
    def change_push_setting(
            body: PushChange, request: Request,
            x_fws_control_token: str | None = Header(default=None)):
        """Ask the program that owns the values to change them.

        The change is held for that program and is not in force yet: read
        the route until `answer.id` is the `id` given here. Refused with 409
        while no program offers a setting, while it is locked and while
        another change waits, and with 422 for a value outside the limits.
        Sends nothing to the controller."""
        try:
            get_control().gate("config", x_fws_control_token)
        except LeaseRefused as e:
            raise HTTPException(e.status, str(e)) from e
        try:
            change = get_setting().ask(body.values, _actor(request))
        except PushRefused as e:
            raise HTTPException(e.status, str(e)) from e
        audit("sanding.push_setting.change", actor=change["by"],
              values=change["values"])
        return change

    return api
