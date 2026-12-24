"""GET /openapi.json, served without holding the event loop.

FastAPI builds the description of every route the first time it is asked
for, inside that request and on the event loop, and at every later request
it serialises the cached description on the loop again. For this gateway
that is some 250 paths and a quarter of a megabyte of JSON. While either
runs the loop serves nothing: no status frame goes out, and a stop request
waits its turn.

Measured on a Raspberry Pi 5 with the stream of an FR20 at 125 Hz (24 Dec
2026, gateway 0.1.0a22): the first request of a process took 0.307 s, the
gateway's own watch counted one stall of 0.282 s, and 38 frames in a row
were missing from a recording. A later request took 0.013 s. The console
asks for this URL the first time its command palette is opened, so nobody
had to open /docs to cause it.

`install(app)` puts the gateway's own handler where the framework's was. It
builds the description in a worker thread, once, and answers with the
stored bytes. The description is still the framework's (`app.openapi()`)
and so are the bytes (`JSONResponse`), so nothing a client reads changes.
The /docs and /redoc pages are the framework's; they only name this URL.

A worker thread shares the interpreter with the loop, so a build still
costs the loop some of its time while it runs. So the gateway does not wait
to be asked: `install(app)` returns the function that builds the description
now, and the gateway runs it in a thread of its own when it starts. A
gateway is normally started while the arm is idle, and a request in the
middle of a run then finds the bytes ready. While a build runs, threads take
turns of half a millisecond and not Python's five (TURN_S), which is what
keeps the loop on time at the start.

Measured on the simulator (five new processes each, Python 3.13, a stream
asked at 125 Hz, the first request three seconds into a recording). The
largest gap between two frames after the request, and what the request
took:

    built on the loop, as before          279 to 297 ms    280 to 293 ms
    built in a thread when asked           13 to  20 ms    305 to 357 ms
    built at the start                      9 to  11 ms      3 to   4 ms

With nothing asked the same recordings have gaps of 9 to 11 ms. Not
measured on a robot's computer.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

log = logging.getLogger(__name__)

#: The name of the thread the gateway builds the description in at its start.
AT_START = "fws-api-description"

#: How long a thread keeps the interpreter while the description is being
#: built, in seconds. Python's own 5 ms is the usual value, and it is put
#: back afterwards. The build works without a pause, and each time the event
#: loop has let go of the interpreter, for a write or a wait, it gets it
#: back only when the build's turn is over. Measured on the simulator with
#: turns of 5 ms: a build at the start made the loop 0.09 to 0.28 s late
#: once in its first second (in 3 of 6 starts more than the 0.25 s the
#: gateway's own watch counts as a stall), and a build during a recording
#: left two to six gaps over 20 ms, the largest 27 to 51 ms. With turns of
#: 0.5 ms: 0.00 to 0.05 s in 14 starts, and gaps of 13 to 20 ms.
TURN_S = 0.0005


def install(app: FastAPI) -> Callable[[], None]:
    """Replace the framework's handler for `app.openapi_url` with one that
    never builds or serialises the description on the event loop.

    Returns the function that builds the description in the thread that
    calls it, unless it is built. The gateway calls it once at its start, in
    a thread of its own.
    """
    if not app.openapi_url:
        return lambda: None

    one_at_a_time = threading.Lock()
    # The bytes, and the description object they were made from. The cache
    # of the description itself is the framework's (app.openapi_schema), and
    # fws/contract.py drops that one to describe the app as it is now.
    stored: dict[str, Any] = {"schema": None, "body": b""}

    def build() -> bytes:
        """Runs in a worker thread. A second caller waits for the first and
        takes its result."""
        with one_at_a_time:
            usual = sys.getswitchinterval()
            sys.setswitchinterval(TURN_S)
            try:
                schema = app.openapi()
                if stored["schema"] is not schema:
                    stored["body"] = JSONResponse(schema).body
                    stored["schema"] = schema
                return stored["body"]
            finally:
                sys.setswitchinterval(usual)

    def now() -> None:
        try:
            build()
        except Exception as e:
            # Nobody asked yet. The request that does gets the same error
            # as its answer.
            log.warning("the API description could not be built at the "
                        "start: %s", e)

    theirs = next((r for r in app.router.routes
                   if isinstance(r, Route) and r.path == app.openapi_url),
                  None)
    if theirs is None:
        # A framework that keeps its handler somewhere else. The gateway
        # runs as it did before this module: the description is built at
        # the start all the same, and the framework's handler serialises
        # it on the loop at each request.
        log.warning("no route at %s to replace: the API description is "
                    "served by the web framework's own handler",
                    app.openapi_url)
        return now

    async def openapi(request: Request) -> Response:
        schema = app.openapi_schema
        if schema and schema is stored["schema"]:
            body = stored["body"]
        else:
            body = await asyncio.to_thread(build)
        if (request.scope.get("root_path", "").rstrip("/")
                and app.root_path_in_servers):
            # Served under a path prefix, the framework adds the prefix to
            # `servers`. That answer is left to its own handler, which finds
            # the description built. This gateway is not started that way.
            return await theirs.endpoint(request)
        return Response(body, media_type="application/json")

    app.router.routes[app.router.routes.index(theirs)] = Route(
        app.openapi_url, openapi, include_in_schema=False)
    return now
