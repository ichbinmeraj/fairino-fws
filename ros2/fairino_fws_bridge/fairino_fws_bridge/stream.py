"""The FWS side of the bridge: the state WebSocket and two GET routes.

No ROS import, so it is tested with plain pytest against the FWS simulator.
Everything here only reads. The bridge never sends a command to FWS: it
opens GET /ws/state, GET /api/v1/model/urdf and GET /api/v1/errors, and
nothing else.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from .convert import next_backoff, state_ws_url

try:                                    # websockets 13 and later
    from websockets.asyncio.client import connect as _connect
    _HEADERS_KW = "additional_headers"
except ImportError:                     # 9.x to 12.x, as packaged by Ubuntu
    from websockets import connect as _connect  # type: ignore[no-redef]
    _HEADERS_KW = "extra_headers"

# What the bridge calls itself to FWS, which lists who asked it what
# (GET /api/v1/system/clients): the node's own name, in the header
# X-FWS-Client on its stream and on its two reads. A label and no right; a
# gateway older than that list takes no notice of it.
CLIENT_NAME = "fairino_fws_bridge"
NAME_HEADER = "X-FWS-Client"

HTTP_TIMEOUT_S = 5.0
# WEBSOCKETS.md: more than 500 ms of silence is stale. The socket is kept;
# the node's diagnostics turn STALE from the time of the last message.
RECV_TIMEOUT_S = 2.0


def http_get(base_url: str, path: str, api_key: str | None = None,
             timeout_s: float = HTTP_TIMEOUT_S) -> str:
    req = urllib.request.Request(base_url.rstrip("/") + path, method="GET")
    req.add_header(NAME_HEADER, CLIENT_NAME)
    if api_key:
        req.add_header("X-API-Key", api_key)
    with urllib.request.urlopen(req, timeout=timeout_s) as r:
        return r.read().decode("utf-8")


def fetch_urdf(base_url: str, api_key: str | None = None,
               visuals: str = "primitives") -> str:
    return http_get(base_url, f"/api/v1/model/urdf?visuals={visuals}", api_key)


class ModelNotReady(RuntimeError):
    """FWS is up but has no model of this arm to serve yet."""


def _detail_message(e: urllib.error.HTTPError) -> str:
    """FWS's own words from a refusal: `detail.message`, or `detail`."""
    try:
        detail = json.loads(e.read().decode("utf-8")).get("detail")
    except Exception:
        return ""
    if isinstance(detail, dict):
        return str(detail.get("message") or "")
    return str(detail or "")


def fetch_urdf_when_ready(base_url: str, api_key: str | None = None,
                          visuals: str = "primitives", *,
                          wait_s: float = 20.0, step_s: float = 1.0,
                          fetch: Callable[..., str] = fetch_urdf,
                          sleep: Callable[[float], None] = time.sleep,
                          clock: Callable[[], float] = time.monotonic) -> str:
    """The URDF, waiting while FWS answers 404: while the gateway holds no
    chain it has checked against the connected arm it refuses with 404 and
    a `detail.message` that says why (fws/model_api.py). It fits one after
    its own start, which takes a few seconds. Any other failure is raised
    at once."""
    end = clock() + wait_s
    while True:
        try:
            return fetch(base_url, api_key, visuals)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            if clock() >= end:
                said = _detail_message(e)
                raise ModelNotReady(
                    f"FWS at {base_url} has no model for this arm yet "
                    f"(HTTP 404 for {wait_s:g} s)"
                    + (f". FWS says: {said}" if said else "")
                    + ". See GET /api/v1/model on the gateway.") from e
        sleep(step_s)


def fetch_errors(base_url: str, api_key: str | None = None) -> dict[str, Any]:
    return json.loads(http_get(base_url, "/api/v1/errors", api_key))


class StateStream:
    """Reads /ws/state on its own thread and hands each message, parsed, to
    `on_message`. Reconnects with capped backoff. `on_status` gets a short
    text whenever the connection changes, "" when it is up."""

    def __init__(self, base_url: str, *, hz: float = 125.0,
                 api_key: str | None = None,
                 on_message: Callable[[dict[str, Any]], None],
                 on_status: Callable[[str], None] | None = None) -> None:
        self.url = state_ws_url(base_url, hz)
        self._api_key = api_key
        self._on_message = on_message
        self._on_status = on_status or (lambda _s: None)
        self._stop = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="fws-state-stream")
        self.connects = 0

    def start(self) -> StateStream:
        self._thread.start()
        return self

    def stop(self, timeout_s: float = 3.0) -> None:
        self._stop.set()
        loop = self._loop
        if loop is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(lambda: None)
        self._thread.join(timeout_s)

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        try:
            self._loop.run_until_complete(self._main())
        finally:
            self._loop.close()

    async def _main(self) -> None:
        backoff: float | None = None
        while not self._stop.is_set():
            try:
                kw: dict[str, Any] = {"open_timeout": HTTP_TIMEOUT_S,
                                      "max_size": 2 ** 20}
                kw[_HEADERS_KW] = {NAME_HEADER: CLIENT_NAME}
                if self._api_key:
                    kw[_HEADERS_KW]["X-API-Key"] = self._api_key
                async with _connect(self.url, **kw) as ws:
                    self.connects += 1
                    backoff = None
                    self._on_status("")
                    await self._read(ws)
            except Exception as e:
                self._on_status(f"{type(e).__name__}: {e}"[:200])
            if self._stop.is_set():
                return
            backoff = next_backoff(backoff)
            await self._sleep(backoff)

    async def _read(self, ws: Any) -> None:
        while not self._stop.is_set():
            try:
                text = await asyncio.wait_for(ws.recv(), RECV_TIMEOUT_S)
            except TimeoutError:
                self._on_status("FWS is connected but sends nothing")
                continue
            try:
                msg = json.loads(text)
            except ValueError:
                continue
            if isinstance(msg, dict):
                self._on_message(msg)

    async def _sleep(self, seconds: float) -> None:
        end = asyncio.get_running_loop().time() + seconds
        while (not self._stop.is_set()
               and asyncio.get_running_loop().time() < end):
            await asyncio.sleep(0.05)

