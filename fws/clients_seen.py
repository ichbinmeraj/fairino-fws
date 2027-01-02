"""Who asked the gateway what, and what is open now.

One gateway has several clients: a program that starts jobs, a panel, a page
in a browser, a script someone left running. A client that is about to start
something may have to know that nobody else is asking. The web server's log
has a line for every request, but a log is no interface: how far back it
reaches is a setting of the computer, which requests get a line is a setting
of the gateway, and what it says of a client is an address.

So the gateway notes each request as it arrives and says it on request
(`GET /api/v1/system/clients`): for the last seconds, which clients asked
which routes how often, and what is being served right now, a stream that
was opened hours ago included.

What a note holds, and what it leaves out:

- The route as the API description writes it, `/api/v1/programs/{name}`,
  and never the path that was asked. A path carries names, and a path that
  has no route can be anything a client typed. The files under a mount read
  as the mount, `/console/*`.
- Of the query, only the names the route declares, and a value only where
  it is `true` or `false`: a switch changes what a request does, every
  other value says what it is about. A key in a query is neither.
- The client's address, the label of its API key where it sent one the
  gateway knows, and the name it gave itself.

The name is a label and nothing more. A client sends it in the header
`X-FWS-Client`; a page in a browser, which cannot set a header on a
WebSocket, offers the subprotocol `fws.client.<name>`. Nothing is allowed
or refused for a name, and a client without one is counted as unnamed.

An answer says how far back it reaches. A gateway that has run for ten
seconds knows nothing of the minute before, and one that had to let
requests go for room, or failed to note one, knows less than it was asked
for. "Nobody asked" is only read from a time the gateway has a record of.

Noting never holds a request up and never fails one: the layer waits for
nothing, and an error in here is counted and the request goes on.
"""
from __future__ import annotations

import collections
import contextlib
import math
import re
import threading
import time
import typing
import urllib.parse
import weakref

#: The longest window an answer can be asked for, and how long a request is
#: kept for it.
KEPT_S = 300.0
#: At most this many requests are kept. One that has to go for room before
#: it is KEPT_S old makes every answer that would have held it incomplete.
KEPT = 20_000

#: An arrival lets at most this many old requests go. Measured, letting
#: 20 000 go at once took 1.7 ms under the lock, and the request that does
#: it is whichever arrives first after a quiet time.
LET_GO_AT_ONCE = 64

#: The header a client names itself in, as the server hands it over.
NAME_HEADER = b"x-fws-client"
#: The subprotocol a page in a browser names itself in, on a WebSocket.
WS_NAME_PREFIX = "fws.client."
#: What a name is. It goes into an answer, and from there into a page or a
#: log, so it is letters, digits, dot, underscore and dash, 64 at most, and
#: begins with a letter or a digit.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")

#: What a stream reads as where a request has its method.
WEBSOCKET = "WEBSOCKET"
#: Where the layer leaves its note of a request, for the route that answers
#: with it.
IN_SCOPE = "fws.asked"

Scope = typing.MutableMapping[str, typing.Any]
Query = tuple[tuple[str, bool | None], ...]


def name_of(scope: Scope) -> tuple[str | None, bool]:
    """(the name the client gave itself, whether it offered one that was
    not taken).

    The header comes first. The subprotocol is read on a WebSocket only:
    that is where a browser has no header to set."""
    offered: str | None = None
    for key, value in scope.get("headers") or ():
        if key == NAME_HEADER:
            try:
                offered = bytes(value).decode("ascii")
            except UnicodeDecodeError:
                return None, True
            break
    if offered is None and scope.get("type") == "websocket":
        for proto in scope.get("subprotocols") or ():
            if isinstance(proto, str) and proto.startswith(WS_NAME_PREFIX):
                offered = proto[len(WS_NAME_PREFIX):]
                break
    if offered is None:
        return None, False
    if _NAME.match(offered):
        return offered, False
    return None, True


# The query parameters a route declares, read once for each route. It is
# asked from the server's thread and from the thread that writes an answer.
_DECLARED: weakref.WeakKeyDictionary[typing.Any, frozenset[str]] = (
    weakref.WeakKeyDictionary())
_DECLARED_LOCK = threading.Lock()


def _declared(route: typing.Any) -> frozenset[str]:
    with _DECLARED_LOCK, contextlib.suppress(KeyError, TypeError):
        return _DECLARED[route]
    names: set[str] = set()
    todo = [getattr(route, "dependant", None)]
    seen: set[int] = set()
    while todo:
        dependant = todo.pop()
        if dependant is None or id(dependant) in seen:
            continue
        seen.add(id(dependant))
        for field in getattr(dependant, "query_params", None) or ():
            alias = getattr(field, "alias", None)
            if isinstance(alias, str):
                names.add(alias)
        todo.extend(getattr(dependant, "dependencies", None) or ())
    found = frozenset(names)
    with _DECLARED_LOCK, contextlib.suppress(TypeError):
        _DECLARED[route] = found
    return found


def _path(scope: Scope, root_before: str) -> str | None:
    """The route as it is written, the mount for what lies under one, and
    None for a path that has no route."""
    path = getattr(scope.get("route"), "path", None)
    if isinstance(path, str):
        return path
    # A mount hands the request on with its own path added to the root.
    root = scope.get("root_path") or ""
    if (isinstance(root, str) and root != root_before
            and root.startswith(root_before)):
        return root[len(root_before):] + "/*"
    return None


def _query(scope: Scope) -> Query:
    route = scope.get("route")
    raw = scope.get("query_string")
    if route is None or not raw:
        return ()
    declared = _declared(route)
    if not declared:
        return ()
    got: dict[str, bool | None] = {}
    for name, value in urllib.parse.parse_qsl(
            bytes(raw).decode("latin-1"), keep_blank_values=True):
        if name not in declared:
            continue
        word = value.lower()
        switch = True if word == "true" else False if word == "false" else None
        if name in got and got[name] != switch:
            switch = None           # said twice, and not the same
        got[name] = switch
    return tuple(sorted(got.items()))


def _key(scope: Scope) -> str | None:
    """The label of the key the gateway accepted for this request. The
    layer that checks keys leaves it in the request's state."""
    state = scope.get("state")
    label = state.get("api_key_label") if isinstance(state, dict) else None
    return label if isinstance(label, str) else None


class Asked:
    """One request or one stream, from its arrival to its end."""

    __slots__ = ("address", "at", "key", "method", "name", "no", "offered",
                 "path", "query", "root", "scope", "status")

    def __init__(self, scope: Scope) -> None:
        self.no = 0
        self.at = 0.0
        client = scope.get("client")
        self.address: str | None = str(client[0]) if client else None
        self.name, self.offered = name_of(scope)
        self.method = (WEBSOCKET if scope.get("type") == "websocket"
                       else str(scope.get("method") or "").upper())
        root = scope.get("root_path") or ""
        self.root = root if isinstance(root, str) else ""
        # For as long as it is open, what it asked is read from the request
        # itself: the app finds its route after it arrived.
        self.scope: Scope | None = scope
        self.path: str | None = None
        self.query: Query = ()
        self.key: str | None = None
        self.status: int | None = None

    def facts(self) -> tuple[str | None, Query, str | None]:
        """(route, query, key label), as far as they are known by now."""
        scope = self.scope
        if scope is None:
            return self.path, self.query, self.key
        try:
            return _path(scope, self.root), _query(scope), _key(scope)
        except Exception:
            return None, (), None


class ClientsSeen:
    """The requests of the last KEPT_S seconds, and what is open."""

    def __init__(self, clock: typing.Callable[[], float] = time.monotonic,
                 kept_s: float = KEPT_S, kept: int = KEPT) -> None:
        self._clock = clock
        self.kept_s = float(kept_s)
        self._lock = threading.Lock()
        self._arrivals: collections.deque[Asked] = collections.deque(
            maxlen=kept)
        self._open: dict[int, Asked] = {}
        self._no = 0
        self._began = 0.0
        self._cut: float | None = None
        self._missed_at: float | None = None
        self._not_counted = 0
        self.begin()

    def begin(self) -> None:
        """A run starts told nothing, as the process does."""
        with self._lock:
            self._arrivals.clear()
            self._open.clear()
            self._began = self._clock()
            # When the newest request arrived that was let go for room.
            self._cut = None
            self._missed_at = None
            self._not_counted = 0

    def _let_go(self, now: float) -> None:
        """Lets the oldest requests go that are older than what is kept,
        LET_GO_AT_ONCE of them at most: the work of one arrival under the
        lock has an end that does not depend on what came before. The ones
        that stay for the next arrival are older than any window, and so
        in no answer."""
        arrivals = self._arrivals
        before = now - self.kept_s
        for _ in range(LET_GO_AT_ONCE):
            if not arrivals or arrivals[0].at >= before:
                return
            arrivals.popleft()

    def arrived(self, scope: Scope) -> Asked:
        asked = Asked(scope)
        with self._lock:
            now = self._clock()
            self._no += 1
            asked.no = self._no
            asked.at = now
            self._let_go(now)
            if len(self._arrivals) == self._arrivals.maxlen:
                self._cut = self._arrivals[0].at
            self._arrivals.append(asked)
            self._open[asked.no] = asked
        return asked

    def said(self, asked: Asked, message: typing.Mapping[str, typing.Any],
             ) -> None:
        """The status an answer began with. For a stream: 101 where it was
        accepted, and 403 where the app closed it before that, which is
        what the server then answers."""
        if asked.status is not None:
            return
        kind = message.get("type")
        if kind in ("http.response.start", "websocket.http.response.start"):
            status = message.get("status")
            if isinstance(status, int):
                asked.status = status
        elif kind == "websocket.accept":
            asked.status = 101
        elif kind == "websocket.close":
            asked.status = 403

    def raised(self, asked: Asked) -> None:
        """The app raised while it handled the request. Where no answer
        had begun, the server answers 500 for it."""
        if asked.status is None and asked.method != WEBSOCKET:
            asked.status = 500

    def left(self, asked: Asked) -> None:
        """The request has ended. What it asked is kept from here on, and
        the request itself is let go."""
        if asked.scope is not None:
            asked.path, asked.query, asked.key = asked.facts()
            asked.scope = None
        with self._lock:
            self._open.pop(asked.no, None)

    def missed(self) -> None:
        """A request could not be noted. It is answered all the same; the
        answers that would have held it say that they are incomplete."""
        with self._lock:
            self._not_counted += 1
            self._missed_at = self._clock()

    def holds(self) -> int:
        """How many requests are kept, the old ones included that no
        arrival has let go yet."""
        with self._lock:
            return len(self._arrivals)

    def told(self, window_s: float, asking: Asked | None = None,
             ) -> dict[str, typing.Any]:
        """Who asked what in the last `window_s` seconds, and what is open.

        `asking` is the note of the request this answers, which is marked
        among what is open."""
        window = float(window_s)
        if not 0.0 < window <= self.kept_s:         # NaN is neither
            raise ValueError(
                f"a window is more than 0 and at most {self.kept_s:g} s, "
                f"which is as long as requests are kept: {window_s!r}")
        # Under the lock: one copy, and nothing else. A request that
        # arrives meanwhile, a stop included, waits for that copy.
        with self._lock:
            now = self._clock()
            arrivals = list(self._arrivals)
            opened = list(self._open.values())
            known_from = max(
                self._began,
                -math.inf if self._cut is None else self._cut,
                -math.inf if self._missed_at is None else self._missed_at)
            not_counted = self._not_counted
        since = now - window

        clients: dict[tuple[typing.Any, ...], dict[str, typing.Any]] = {}

        def client(a: Asked, key: str | None) -> dict[str, typing.Any]:
            return clients.setdefault((a.address, a.name, key), {
                "address": a.address, "name": a.name, "key": key,
                "requests": 0, "last_age_s": None, "asked": {}, "open": []})

        names_not_taken = 0
        for a in arrivals:                          # in order of arrival
            if a.at <= since:
                continue
            path, query, key = a.facts()
            c = client(a, key)
            age = round(now - a.at, 3)
            c["requests"] += 1
            c["last_age_s"] = age
            entry = c["asked"].setdefault((a.method, path, query), {
                "method": a.method, "path": path, "query": dict(query),
                "count": 0, "last_age_s": None, "last_status": None})
            entry["count"] += 1
            entry["last_age_s"] = age
            if a.status is not None:
                entry["last_status"] = a.status
            if a.offered:
                names_not_taken += 1
        for a in opened:                            # the oldest first
            path, query, key = a.facts()
            client(a, key)["open"].append({
                "method": a.method, "path": path, "query": dict(query),
                "age_s": round(now - a.at, 3), "this": a is asking})

        listed = []
        for c in clients.values():
            # By route, then method, then the request without a switch
            # before the ones with.
            c["asked"] = [c["asked"][k] for k in sorted(
                c["asked"],
                key=lambda k: (k[1] or "", k[0], len(k[2]), repr(k[2])))]
            listed.append(c)
        listed.sort(key=lambda c: (c["name"] is not None, c["name"] or "",
                                   c["address"] or "", c["key"] or ""))
        return {
            "window_s": window,
            "kept_s": self.kept_s,
            "reaches_back_s": round(min(window, now - known_from), 3),
            "complete": known_from <= since,
            "not_counted": not_counted,
            "names_not_taken": names_not_taken,
            "unnamed": sum(1 for c in listed if c["name"] is None),
            "asked_by": None if asking is None else {
                "address": asking.address, "name": asking.name,
                "key": asking.facts()[2]},
            "clients": listed,
        }


_Asgi = typing.Callable[..., typing.Awaitable[None]]


def _ends(message: typing.Mapping[str, typing.Any]) -> bool:
    """Whether a message is the last of an answer: the end of a body, or
    the app's own close of a stream."""
    kind = message.get("type")
    if kind in ("http.response.body", "websocket.http.response.body"):
        return not message.get("more_body", False)
    return kind == "websocket.close"


class Layer:
    """Around an app: notes each request and each stream with `seen`.

    Plain ASGI, so that a stream is seen as well; the layers a request
    passes as a `Request` are not called for one. It waits for nothing
    before it hands a request on but the lock of `seen`. What goes wrong
    in a note is counted (`ClientsSeen.missed`) and the request goes on as
    if there were no layer; what the app raises is not caught here.

    A request is open until the end of its answer is handed on to the
    server, and not until the app has returned, which is a moment later:
    by then the client has its answer and may be asking again, and it
    would find its last request still open. Where the app returns or
    raises without an end, it is open until that.
    """

    def __init__(self, inner: _Asgi, seen: ClientsSeen) -> None:
        self.inner = inner
        self.seen = seen

    async def __call__(self, scope: Scope, receive: _Asgi, send: _Asgi,
                       ) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.inner(scope, receive, send)
            return
        seen = self.seen
        try:
            asked = seen.arrived(scope)
            scope[IN_SCOPE] = asked
        except Exception:
            with contextlib.suppress(Exception):
                seen.missed()
            await self.inner(scope, receive, send)
            return

        async def noting(message: typing.MutableMapping[str, typing.Any],
                         ) -> None:
            with contextlib.suppress(Exception):
                seen.said(asked, message)
                if _ends(message):
                    seen.left(asked)
            await send(message)

        try:
            await self.inner(scope, receive, noting)
        except Exception:
            with contextlib.suppress(Exception):
                seen.raised(asked)
            raise
        finally:
            try:
                seen.left(asked)
            except Exception:
                with contextlib.suppress(Exception):
                    seen.missed()
