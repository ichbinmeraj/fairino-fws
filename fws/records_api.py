"""The durable history: alarms, and who commanded what.

    GET /api/v1/alarms               latched faults, newest first
    GET /api/v1/alarms/summary       faults by code over a period (Pareto)
    GET /api/v1/alarms/{alarm_id}    one fault with everything known about it
    GET /api/v1/history              every command and state change, by cursor
    GET /api/v1/history/motion       only what moved the arm, with the pose
                                     it was in when the command was accepted

All of it is read from server.data_dir/records.sqlite3, so it survives a
restart. `GET /api/v1/events` remains the in-memory audit trail; this is the
same trail plus the edges, kept.

Reading by cursor: pass the largest `id` you have seen as `after` and you get
only newer rows, oldest first. Ids never repeat and never go backwards across
restarts, so a consumer that stores one integer cannot miss or double-read.
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from .faults import describe_fault

PREFIX = "/api/v1"


def build(get_records, get_recorder) -> APIRouter:
    router = APIRouter(prefix=PREFIX, tags=["history"])

    def _page(rows: list[dict[str, Any]], after: int) -> dict[str, Any]:
        store = get_records()
        return {
            "count": len(rows),
            # What to pass as `after` next time. Unchanged when nothing new.
            "next_after": max([after] + [r["id"] for r in rows]),
            "durable": store.health()["durable"],
        }

    @router.get("/alarms")
    def list_alarms(
            after: int = Query(default=0, ge=0, description=(
                "only alarms with a larger id; with it, rows come oldest "
                "first so a cursor can walk forward")),
            active: bool | None = Query(default=None, description=(
                "true = still latched, false = cleared, unset = both")),
            limit: int = Query(default=100, ge=1, le=1000)):
        """Every fault the gateway has seen latch, with its meaning, how long
        it lasted, and how it was cleared."""
        rows = get_records().alarms(after=after, limit=limit, active=active,
                                    newest_first=after == 0)
        return {**_page(rows, after), "alarms": rows}

    @router.get("/alarms/summary")
    def alarm_summary(days: float = Query(default=30.0, gt=0, le=3650)):
        """Faults by code over the last `days`, most frequent first."""
        since = time.time() - days * 86400.0
        codes = get_records().summary(since)
        return {
            "days": days, "since": since,
            "total": sum(c["count"] for c in codes),
            "codes": codes,
            "reading": ("count says which fault to fix first; "
                        "total_duration_s says which one costs the most "
                        "standing time. An alarm still latched counts its "
                        "duration up to now."),
        }

    @router.get("/alarms/{alarm_id}")
    def one_alarm(alarm_id: int):
        """One fault: code, meaning, the arm's pose and program when it
        latched, the commands of the 30 s before, and the telemetry dump."""
        a = get_records().alarm(alarm_id)
        if a is None:
            raise HTTPException(404, f"no alarm {alarm_id}")
        fault = describe_fault(a["main"] or 0, a["sub"] or 0)
        explain = {"fault": fault}
        if a["main"]:
            explain["main"] = {"code": a["main"], "description": fault["group"],
                               "known": fault["group"] is not None}
        if a["sub"]:
            explain["sub"] = {"code": a["sub"],
                              "description": fault["description"],
                              "known": fault["known"]}
        dump = None
        if a["recording"]:
            names = {r["name"] for r in get_recorder().list()}
            dump = {
                "name": a["recording"],
                "available": a["recording"] in names,
                "download": f"{PREFIX}/recordings/{a['recording']}",
                "holds": ("the last minute of 10 Hz telemetry before the "
                          "fault: joints, TCP, force, joint torque"),
            }
        return {**a, "explain": explain, "recording": dump}

    def _events(after: int, limit: int, kind: str | None, motion: bool,
                newest_first: bool) -> dict[str, Any]:
        rows = get_records().events(after=after, limit=limit, kind=kind,
                                    motion=motion, newest_first=newest_first)
        return {**_page(rows, after), "events": rows}

    @router.get("/history")
    def history(
            after: int = Query(default=0, ge=0, description=(
                "only events with a larger id (a cursor)")),
            kind: str | None = Query(default=None, description=(
                "an exact kind (`motion.jog`) or a family (`motion`, "
                "`program`, `fault`)"), max_length=80),
            newest_first: bool = Query(default=False),
            limit: int = Query(default=200, ge=1, le=2000)):
        """Every audited command (`source: command`) and every state change
        the gateway noticed (`source: edge`), kept across restarts."""
        return _events(after, limit, kind, False, newest_first)

    @router.get("/history/motion")
    def motion_history(
            after: int = Query(default=0, ge=0),
            newest_first: bool = Query(default=True),
            limit: int = Query(default=200, ge=1, le=2000)):
        """Only what could move the arm: jogs, moves, program runs, stops,
        enable, mode and speed changes. Each row's `data.at` is the pose the
        arm was in when the command was accepted -- the "before" that a
        command alone does not tell you."""
        return _events(after, limit, None, True, newest_first)

    return router
