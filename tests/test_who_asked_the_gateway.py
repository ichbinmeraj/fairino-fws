"""Who asked the gateway what, and what is open now.

One gateway has several clients: a program that starts jobs, a panel, a page
in a browser, a script someone left running. A client that is about to start
something may have to know that nobody else is asking. Until now the only
place that said so was the web server's log, and a log is no interface: it
is a setting of the computer how long it reaches back, and which requests
get a line is a setting of the gateway.

`GET /api/v1/system/clients` says it. These tests hold it to four things:

- it names a route as the API description writes it and leaves out every
  value a request carried, a key above all;
- what is open now is in it however long ago it was opened;
- it says how far back it reaches, so that "nothing seen" is never read
  from a time the gateway has no record of;
- noting a request never holds one up and never fails one, a stop least of
  all.
"""
from __future__ import annotations

import asyncio
import types

import pytest
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from fws import clients_seen
from fws.clients_seen import ClientsSeen


class Clock:
    """A clock a test sets."""

    def __init__(self, at: float = 1000.0) -> None:
        self.at = at

    def __call__(self) -> float:
        return self.at

    def pass_(self, seconds: float) -> None:
        self.at += seconds


def _scope(path: str = "/api/v1/state", *, method: str = "GET",
           kind: str = "http", address: str | None = "192.0.2.10",
           name: str | None = None, headers=(), subprotocols=(),
           query: str = "", route: str | None = "as the path") -> dict:
    """A request as the server hands it to the app, after the app has found
    its route. `route` is the route's own text; None is a path that has
    none."""
    got = [(k.lower().encode(), v.encode()) for k, v in headers]
    if name is not None:
        got.append((b"x-fws-client", name.encode()))
    scope = {
        "type": kind, "path": path, "root_path": "",
        "query_string": query.encode(), "headers": got,
        "client": None if address is None else (address, 40000),
    }
    if kind == "http":
        scope["method"] = method
    else:
        scope["subprotocols"] = list(subprotocols)
    if route is not None:
        scope["route"] = types.SimpleNamespace(
            path=path if route == "as the path" else route)
    return scope


def _answered(seen: ClientsSeen, scope: dict, status: int = 200):
    """One request from its arrival to its end."""
    asked = seen.arrived(scope)
    seen.said(asked, {"type": "http.response.start", "status": status})
    seen.left(asked)
    return asked


def _client(told: dict, *, address: str = "192.0.2.10",
            name: str | None = None) -> dict:
    found = [c for c in told["clients"]
             if c["address"] == address and c["name"] == name]
    assert len(found) == 1, (address, name, told["clients"])
    return found[0]


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def seen(clock):
    """A store that has run for an hour, so that an answer is complete
    unless the test makes it otherwise."""
    store = ClientsSeen(clock=clock)
    clock.pass_(3600.0)
    return store


class TestTheNameAClientGivesItself:
    """A label and nothing more: what a client calls itself, so that a site
    can tell its own programs from anything else that asks."""

    def test_a_header_names_a_client(self):
        assert clients_seen.name_of(_scope(name="cell-runner")) == (
            "cell-runner", False)

    def test_a_stream_from_a_browser_names_itself_in_a_subprotocol(self):
        """A browser cannot set a header on a WebSocket. A subprotocol
        travels in one."""
        scope = _scope("/ws/state", kind="websocket",
                       subprotocols=["fws.v1", "fws.client.a-page"])
        assert clients_seen.name_of(scope) == ("a-page", False)

    def test_a_stream_from_a_program_uses_the_header(self):
        scope = _scope("/ws/state", kind="websocket", name="state-reader")
        assert clients_seen.name_of(scope) == ("state-reader", False)

    def test_the_header_comes_before_the_subprotocol(self):
        scope = _scope("/ws/state", kind="websocket", name="by-header",
                       subprotocols=["fws.client.by-subprotocol"])
        assert clients_seen.name_of(scope) == ("by-header", False)

    def test_a_subprotocol_names_nothing_on_a_plain_request(self):
        scope = _scope(headers=[("Sec-WebSocket-Protocol",
                                 "fws.client.not-a-stream")])
        scope["subprotocols"] = ["fws.client.not-a-stream"]
        assert clients_seen.name_of(scope) == (None, False)

    def test_no_name_is_no_name_that_was_not_taken(self):
        assert clients_seen.name_of(_scope()) == (None, False)

    def test_a_name_may_be_64_long(self):
        name = "a" * 64
        assert clients_seen.name_of(_scope(name=name)) == (name, False)

    @pytest.mark.parametrize("offered", [
        "", " ", "two words", "a" * 65, "line\nfeed", "trailing\n",
        "slash/ed", "<b>", "ümlaut", "-dash-first", ".dot-first",
        "semi;colon", 'quo"te', "tab\tbed",
    ])
    def test_what_is_no_name_is_not_taken_and_that_is_said(self, offered):
        """It goes into an answer and may go into a page and a log, so a
        name is letters, digits, dot, underscore and dash. A client that
        sent something else is unnamed, and the answer can say that a
        name was offered."""
        assert clients_seen.name_of(_scope(name=offered)) == (None, True)

    def test_a_subprotocol_that_is_no_name_is_not_taken(self):
        scope = _scope("/ws/state", kind="websocket",
                       subprotocols=["fws.client.two words"])
        assert clients_seen.name_of(scope) == (None, True)

    def test_a_header_that_cannot_be_read_as_text_is_not_taken(self):
        scope = _scope()
        scope["headers"].append((b"x-fws-client", b"\xff\xfe"))
        assert clients_seen.name_of(scope) == (None, True)


class TestWhatIsCounted:
    def test_a_request_is_counted_for_its_client_and_its_route(self, seen):
        _answered(seen, _scope("/api/v1/state"))
        told = seen.told(60.0)
        client = _client(told)
        assert client["requests"] == 1
        assert client["asked"] == [{
            "method": "GET", "path": "/api/v1/state", "query": {},
            "count": 1, "last_age_s": 0.0, "last_status": 200}]

    def test_one_entry_for_a_route_however_often_it_is_asked(
            self, seen, clock):
        for status in (200, 200, 503):
            _answered(seen, _scope("/api/v1/errors"), status)
            clock.pass_(2.0)
        [entry] = _client(seen.told(60.0))["asked"]
        assert entry["count"] == 3
        assert entry["last_age_s"] == 2.0
        assert entry["last_status"] == 503

    def test_a_method_is_an_entry_of_its_own(self, seen):
        _answered(seen, _scope("/api/v1/control"))
        _answered(seen, _scope("/api/v1/control", method="POST"), 201)
        asked = _client(seen.told(60.0))["asked"]
        assert [(a["method"], a["count"]) for a in asked] == [
            ("GET", 1), ("POST", 1)]

    def test_another_address_is_another_client(self, seen):
        _answered(seen, _scope(address="192.0.2.10"))
        _answered(seen, _scope(address="192.0.2.11"))
        told = seen.told(60.0)
        assert sorted(c["address"] for c in told["clients"]) == [
            "192.0.2.10", "192.0.2.11"]

    def test_a_name_makes_a_client_of_its_own_at_one_address(self, seen):
        """Two programs on one computer, or behind one proxy, have one
        address. Their names tell them apart."""
        _answered(seen, _scope(name="cell-runner"))
        _answered(seen, _scope(name="state-reader"))
        _answered(seen, _scope())
        told = seen.told(60.0)
        assert [c["name"] for c in told["clients"]] == [
            None, "cell-runner", "state-reader"]
        assert told["unnamed"] == 1

    def test_the_port_a_client_came_from_is_not_part_of_it(self, seen):
        first, second = _scope(), _scope()
        second["client"] = ("192.0.2.10", 40001)
        _answered(seen, first)
        _answered(seen, second)
        assert _client(seen.told(60.0))["requests"] == 2

    def test_a_client_without_an_address_is_still_a_client(self, seen):
        """A server on a Unix socket hands over no address."""
        _answered(seen, _scope(address=None))
        [client] = seen.told(60.0)["clients"]
        assert client["address"] is None
        assert client["requests"] == 1

    def test_what_arrived_before_the_window_is_not_counted(
            self, seen, clock):
        _answered(seen, _scope("/api/v1/errors"))
        clock.pass_(61.0)
        _answered(seen, _scope("/api/v1/state"))
        [entry] = _client(seen.told(60.0))["asked"]
        assert entry["path"] == "/api/v1/state"
        both = _client(seen.told(120.0))["asked"]
        assert [e["path"] for e in both] == [
            "/api/v1/errors", "/api/v1/state"]

    def test_a_client_that_asked_nothing_in_the_window_is_not_in_it(
            self, seen, clock):
        _answered(seen, _scope())
        clock.pass_(61.0)
        assert seen.told(60.0)["clients"] == []

    def test_the_status_is_the_one_the_answer_began_with(self, seen):
        asked = seen.arrived(_scope())
        seen.said(asked, {"type": "http.response.start", "status": 503})
        seen.said(asked, {"type": "http.response.body", "body": b"{}"})
        seen.said(asked, {"type": "http.response.start", "status": 200})
        seen.left(asked)
        [entry] = _client(seen.told(60.0))["asked"]
        assert entry["last_status"] == 503

    def test_a_request_with_no_answer_yet_has_no_status(self, seen):
        seen.arrived(_scope())
        [entry] = _client(seen.told(60.0))["asked"]
        assert entry["last_status"] is None
        assert entry["count"] == 1

    def test_the_last_status_is_of_the_last_one_that_was_answered(
            self, seen, clock):
        """Of two requests the later one is still being answered: the
        entry keeps what the earlier one got, and does not read None for a
        route that answered."""
        _answered(seen, _scope(), 200)
        clock.pass_(1.0)
        seen.arrived(_scope())
        [entry] = _client(seen.told(60.0))["asked"]
        assert entry["count"] == 2
        assert entry["last_status"] == 200

    def test_a_name_that_was_not_taken_is_counted(self, seen):
        _answered(seen, _scope(name="two words"))
        _answered(seen, _scope(name="fine"))
        told = seen.told(60.0)
        assert told["names_not_taken"] == 1
        assert [c["name"] for c in told["clients"]] == [None, "fine"]

    def test_ages_are_seconds_since_the_request_arrived(self, seen, clock):
        _answered(seen, _scope())
        clock.pass_(12.3456)
        client = _client(seen.told(60.0))
        assert client["last_age_s"] == 12.346
        assert client["asked"][0]["last_age_s"] == 12.346


class TestWhatIsOpenNow:
    def test_a_request_is_open_until_it_ends(self, seen, clock):
        asked = seen.arrived(_scope("/api/v1/events/stream"))
        seen.said(asked, {"type": "http.response.start", "status": 200})
        clock.pass_(5.0)
        assert _client(seen.told(60.0))["open"] == [{
            "method": "GET", "path": "/api/v1/events/stream", "query": {},
            "age_s": 5.0, "this": False}]
        seen.left(asked)
        assert _client(seen.told(60.0))["open"] == []

    def test_a_stream_reads_as_a_websocket(self, seen):
        asked = seen.arrived(_scope("/ws/state", kind="websocket"))
        seen.said(asked, {"type": "websocket.accept"})
        client = _client(seen.told(60.0))
        assert client["open"][0]["method"] == "WEBSOCKET"
        assert client["open"][0]["path"] == "/ws/state"
        assert client["asked"][0]["last_status"] == 101

    def test_a_stream_that_was_refused_reads_403_and_is_not_open(self, seen):
        """What the server answers when the app closes a stream it has not
        accepted."""
        asked = seen.arrived(_scope("/ws/state", kind="websocket"))
        seen.said(asked, {"type": "websocket.close", "code": 1008})
        seen.left(asked)
        client = _client(seen.told(60.0))
        assert client["open"] == []
        assert client["asked"][0]["last_status"] == 403

    def test_a_stream_refused_with_an_answer_of_its_own_reads_that(
            self, seen):
        asked = seen.arrived(_scope("/ws/state", kind="websocket"))
        seen.said(asked, {"type": "websocket.http.response.start",
                          "status": 401})
        seen.left(asked)
        assert _client(seen.told(60.0))["asked"][0]["last_status"] == 401

    def test_what_was_opened_before_the_window_is_still_open(
            self, seen, clock):
        """The point of the list: a page that was opened an hour ago and
        asks nothing is still there."""
        asked = seen.arrived(_scope("/ws/state", kind="websocket",
                                    name="a-page"))
        seen.said(asked, {"type": "websocket.accept"})
        clock.pass_(3000.0)
        told = seen.told(60.0)
        client = _client(told, name="a-page")
        assert client["requests"] == 0
        assert client["asked"] == []
        assert client["last_age_s"] is None
        assert client["open"] == [{
            "method": "WEBSOCKET", "path": "/ws/state", "query": {},
            "age_s": 3000.0, "this": False}]

    def test_an_unnamed_client_with_only_a_stream_open_is_unnamed(
            self, seen, clock):
        seen.arrived(_scope("/ws/state", kind="websocket"))
        clock.pass_(3000.0)
        assert seen.told(60.0)["unnamed"] == 1

    def test_the_oldest_comes_first(self, seen, clock):
        seen.arrived(_scope("/ws/state", kind="websocket"))
        clock.pass_(10.0)
        seen.arrived(_scope("/ws/events", kind="websocket"))
        clock.pass_(1.0)
        opened = _client(seen.told(60.0))["open"]
        assert [(o["path"], o["age_s"]) for o in opened] == [
            ("/ws/state", 11.0), ("/ws/events", 1.0)]

    def test_the_request_that_asks_is_marked(self, seen):
        """Its own request is open while the answer is written. A client
        that looks for anything else in flight can leave it out."""
        other = seen.arrived(_scope("/api/v1/robot/payload"))
        asking = seen.arrived(_scope("/api/v1/system/clients",
                                     name="cell-runner"))
        told = seen.told(60.0, asking)
        assert told["asked_by"] == {
            "address": "192.0.2.10", "name": "cell-runner", "key": None}
        [mine] = _client(told, name="cell-runner")["open"]
        assert mine["this"] is True
        [theirs] = _client(told)["open"]
        assert theirs["this"] is False
        seen.left(other)

    def test_without_a_note_of_the_asking_request_nobody_is_named(
            self, seen):
        assert seen.told(60.0)["asked_by"] is None

    def test_a_request_that_ends_twice_ends_once(self, seen):
        asked = seen.arrived(_scope())
        seen.left(asked)
        seen.left(asked)
        assert _client(seen.told(60.0))["open"] == []


class TestHowFarBackItReaches:
    """"Nobody asked" is only worth something for a time the gateway has
    a record of."""

    def test_a_complete_answer_reaches_back_the_whole_window(self, seen):
        told = seen.told(60.0)
        assert told["window_s"] == 60.0
        assert told["reaches_back_s"] == 60.0
        assert told["complete"] is True
        assert told["kept_s"] == clients_seen.KEPT_S

    def test_it_reaches_back_no_further_than_the_run(self, clock):
        store = ClientsSeen(clock=clock)
        clock.pass_(10.0)
        told = store.told(60.0)
        assert told["reaches_back_s"] == 10.0
        assert told["complete"] is False
        clock.pass_(50.0)
        assert store.told(60.0)["complete"] is True

    def test_a_run_starts_told_nothing(self, seen, clock):
        """As the process does. A gateway that is started again in one
        process (a test suite) does not count what the run before it was
        asked."""
        before = seen.arrived(_scope("/ws/state", kind="websocket"))
        _answered(seen, _scope())
        seen.missed()
        seen.begin()
        told = seen.told(60.0)
        assert told["clients"] == []
        assert told["not_counted"] == 0
        assert told["reaches_back_s"] == 0.0
        assert told["complete"] is False
        # What the run before left open ends without a word.
        seen.said(before, {"type": "websocket.accept"})
        seen.left(before)
        assert seen.told(60.0)["clients"] == []

    def test_requests_that_were_let_go_for_room_make_it_incomplete(
            self, clock):
        store = ClientsSeen(clock=clock, kept=3)
        clock.pass_(3600.0)
        for _ in range(5):
            _answered(store, _scope())
            clock.pass_(1.0)
        told = store.told(60.0)
        # Five arrived 5, 4, 3, 2 and 1 s ago; the two oldest were let go.
        assert _client(told)["requests"] == 3
        assert told["complete"] is False
        assert told["reaches_back_s"] == 4.0
        # A window that ends after the newest one that was let go has
        # lost nothing.
        short = store.told(3.5)
        assert short["complete"] is True
        assert _client(short)["requests"] == 3

    def test_what_is_older_than_the_longest_window_is_let_go(
            self, seen, clock):
        for _ in range(10):
            _answered(seen, _scope())
        assert seen.holds() == 10
        clock.pass_(clients_seen.KEPT_S + 1.0)
        _answered(seen, _scope())
        assert seen.holds() == 1
        # That is age and not room: the answer is complete.
        assert seen.told(clients_seen.KEPT_S)["complete"] is True

    def test_an_arrival_lets_only_so_many_old_ones_go(self, clock):
        """Letting old requests go is work under the lock, and the request
        that arrives first after a quiet time would do it for all of
        them: measured, 1.7 ms for 20 000. A stop is a request like any
        other here. So an arrival lets a fixed number go at most, and the
        arrivals after it go on."""
        store = ClientsSeen(clock=clock)
        many = clients_seen.LET_GO_AT_ONCE * 3
        for _ in range(many):
            _answered(store, _scope())
        clock.pass_(clients_seen.KEPT_S + 1.0)
        _answered(store, _scope())
        assert store.holds() == many - clients_seen.LET_GO_AT_ONCE + 1
        # The old ones that are still kept are in no answer,
        told = store.told(clients_seen.KEPT_S)
        assert _client(told)["requests"] == 1
        assert told["complete"] is True
        # and the next arrivals let the rest go.
        for _ in range(3):
            _answered(store, _scope())
        assert store.holds() == 4

    def test_an_answer_lets_nothing_go(self, clock):
        """An answer holds the lock for one copy of what is kept, and
        does no other work under it."""
        store = ClientsSeen(clock=clock)
        for _ in range(5):
            _answered(store, _scope())
        clock.pass_(clients_seen.KEPT_S + 1.0)
        told = store.told(clients_seen.KEPT_S)
        assert told["clients"] == []
        assert store.holds() == 5

    def test_what_is_open_is_kept_however_old(self, seen, clock):
        seen.arrived(_scope("/ws/state", kind="websocket"))
        clock.pass_(clients_seen.KEPT_S * 10)
        _answered(seen, _scope())
        assert len(_client(seen.told(60.0))["open"]) == 1

    def test_a_request_that_could_not_be_noted_makes_it_incomplete(
            self, seen, clock):
        """The gateway answers a request whether or not it could note it.
        An answer that left one out says so for as long as its window
        holds that moment."""
        seen.missed()
        clock.pass_(20.0)
        told = seen.told(60.0)
        assert told["not_counted"] == 1
        assert told["complete"] is False
        assert told["reaches_back_s"] == 20.0
        clock.pass_(41.0)
        later = seen.told(60.0)
        assert later["complete"] is True
        assert later["not_counted"] == 1

    @pytest.mark.parametrize("window", [
        0.0, -1.0, clients_seen.KEPT_S + 0.001, float("inf"), float("nan")])
    def test_a_window_the_store_cannot_answer_for_is_an_error(
            self, seen, window):
        with pytest.raises(ValueError):
            seen.told(window)


# ---------------------------------------------------------------------------
# The layer, on an app small enough to read in one look.

def _wait_until(true, what: str, within_s: float = 3.0) -> None:
    import time
    deadline = time.monotonic() + within_s
    while not true():
        assert time.monotonic() < deadline, f"not within {within_s:g} s: {what}"
        time.sleep(0.01)


@pytest.fixture
def small(tmp_path):
    """An app with the layer on it: a route with a value in its path and
    two query parameters, one of them a switch; a route that fails; a
    stream; a folder of files as a mount; and a route that says who asked.
    """
    (tmp_path / "page.html").write_text("<p>a page</p>")
    seen = ClientsSeen()
    app = FastAPI()

    @app.get("/things/{name}")
    def thing(name: str, detail: bool = True, limit: int = 10):
        return {"name": name, "detail": detail, "limit": limit}

    @app.get("/broken")
    def broken():
        raise RuntimeError("a bug in a route")

    @app.get("/told")
    def told(request: Request, window_s: float = 60.0):
        return seen.told(window_s, request.scope.get(clients_seen.IN_SCOPE))

    @app.websocket("/stream")
    async def stream(ws: WebSocket):
        await ws.accept()
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass

    app.mount("/files", StaticFiles(directory=tmp_path), name="files")
    app.add_middleware(clients_seen.Layer, seen=seen)
    return types.SimpleNamespace(
        app=app, seen=seen,
        client=TestClient(app, raise_server_exceptions=False))


def _asked(small, path: str | None) -> dict:
    """The one entry for `path` among what the test's client asked."""
    [client] = small.seen.told(60.0)["clients"]
    found = [a for a in client["asked"] if a["path"] == path]
    assert len(found) == 1, (path, client["asked"])
    return found[0]


class TestWhatARequestIsKnownBy:
    def test_a_route_is_named_as_it_is_written(self, small):
        assert small.client.get("/things/job-0815").status_code == 200
        entry = _asked(small, "/things/{name}")
        assert (entry["method"], entry["count"], entry["last_status"]) == (
            "GET", 1, 200)
        assert "job-0815" not in small.client.get("/told").text

    def test_a_file_under_a_mount_reads_as_the_mount(self, small):
        assert small.client.get("/files/page.html").status_code == 200
        assert small.client.get("/files/not-there.js").status_code == 404
        entry = _asked(small, "/files/*")
        assert (entry["count"], entry["last_status"]) == (2, 404)
        assert "page.html" not in small.client.get("/told").text

    def test_a_path_with_no_route_has_none_and_is_not_repeated(self, small):
        """Such a path is whatever a client typed."""
        r = small.client.get("/nothing/like/this-one?key=hunter2")
        assert r.status_code == 404
        entry = _asked(small, None)
        assert (entry["method"], entry["last_status"]) == ("GET", 404)
        said = small.client.get("/told").text
        assert "this-one" not in said
        assert "hunter2" not in said

    def test_a_wrong_method_on_a_route_names_the_route(self, small):
        assert small.client.delete("/things/x").status_code == 405
        entry = _asked(small, "/things/{name}")
        assert (entry["method"], entry["last_status"]) == ("DELETE", 405)

    def test_an_app_that_is_served_under_a_prefix_is_no_mount(self, small):
        """A server can be told that the whole app lies under a prefix.
        That is not a mount: a path without a route stays one."""
        under = TestClient(small.app, root_path="/prefix")
        assert under.get("/prefix/nothing-here").status_code == 404
        assert under.get("/prefix/files/page.html").status_code == 200
        assert under.get("/prefix/things/x").status_code == 200
        [client] = small.seen.told(60.0)["clients"]
        assert sorted(str(a["path"]) for a in client["asked"]) == [
            "/files/*", "/things/{name}", "None"]

    @pytest.mark.parametrize("query, shown", [
        ("", {}),
        ("detail=false", {"detail": False}),
        ("detail=true", {"detail": True}),
        ("detail=FALSE", {"detail": False}),
        # Another spelling of a switch, and a number: a value, left out.
        ("detail=0", {"detail": None}),
        ("limit=5", {"limit": None}),
        ("limit=5&detail=false", {"detail": False, "limit": None}),
        # A name the route does not declare is not repeated at all.
        ("key=hunter2", {}),
        ("detail=false&key=hunter2&colour=true", {"detail": False}),
        # Said twice: the same is the same, and two answers are none.
        ("detail=false&detail=false", {"detail": False}),
        ("detail=false&detail=true", {"detail": None}),
        ("detail=true&detail=false&detail=false", {"detail": None}),
        ("detail=", {"detail": None}),
        ("det%61il=false", {"detail": False}),
    ])
    def test_of_the_query_the_declared_names_and_the_switches(
            self, small, query, shown):
        small.client.get(f"/things/x?{query}")
        assert _asked(small, "/things/{name}")["query"] == shown
        assert "hunter2" not in small.client.get("/told").text

    def test_two_requests_that_differ_in_a_switch_are_two_entries(
            self, small):
        """What a check looks for: the read with the switch off is not the
        read without it."""
        small.client.get("/things/x?detail=false")
        small.client.get("/things/x?detail=false")
        small.client.get("/things/x")
        [client] = small.seen.told(60.0)["clients"]
        assert [(a["query"], a["count"]) for a in client["asked"]] == [
            ({}, 1), ({"detail": False}, 2)]

    def test_the_header_is_read_whatever_its_case(self, small):
        small.client.get("/things/x", headers={"X-Fws-CLIENT": "panel.2"})
        [client] = small.seen.told(60.0)["clients"]
        assert client["name"] == "panel.2"

    def test_the_request_that_asks_is_in_its_own_answer(self, small):
        told = small.client.get(
            "/told", headers={"X-FWS-Client": "cell-runner"}).json()
        assert told["asked_by"] == {
            "address": "testclient", "name": "cell-runner", "key": None}
        [client] = told["clients"]
        assert client["requests"] == 1
        assert client["asked"][0]["last_status"] is None
        [mine] = client["open"]
        assert (mine["path"], mine["this"]) == ("/told", True)
        # And once it is answered it is open no longer.
        assert small.seen.told(60.0)["clients"][0]["open"] == []

    def test_a_stream_is_open_until_it_is_closed(self, small):
        with small.client.websocket_connect(
                "/stream", subprotocols=["fws.client.a-page"]):
            told = small.client.get("/told").json()
            page = _client(told, address="testclient", name="a-page")
            [stream] = page["open"]
            assert (stream["method"], stream["path"]) == (
                "WEBSOCKET", "/stream")
            assert page["asked"][0]["last_status"] == 101
        _wait_until(
            lambda: not _client(small.seen.told(60.0), address="testclient",
                                name="a-page")["open"],
            "the stream is open no longer")

    def test_a_route_that_fails_is_counted_and_the_error_goes_on(
            self, small):
        """The layer is around the app: what the app raises is the
        server's to log, and is not kept from it."""
        assert small.client.get("/broken").status_code == 500
        entry = _asked(small, "/broken")
        assert entry["last_status"] == 500
        assert small.seen.told(60.0)["clients"][0]["open"] == []
        with pytest.raises(RuntimeError, match="a bug in a route"):
            TestClient(small.app).get("/broken")

    def test_what_is_neither_a_request_nor_a_stream_is_handed_on(
            self, small):
        """The start and the end of the app come the same way."""
        with TestClient(small.app):
            pass
        assert small.seen.holds() == 0


class TestWhenARequestHasEnded:
    """A request is open until its answer is complete, and not until the
    gateway has finished with it. A client has its whole answer a moment
    before that, and one that asks again at once must not find its last
    request still open: it would read as somebody who is still asking."""

    @staticmethod
    def _through(seen, app, scope) -> list[tuple[str, int]]:
        """Calls `app` behind the layer. For each message the server is
        handed: its type, and how many requests are open at that moment."""
        handed = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            handed.append((message["type"],
                           len(_client(seen.told(60.0))["open"])))

        asyncio.run(clients_seen.Layer(app, seen=seen)(scope, receive, send))
        return handed

    def test_it_is_open_no_longer_when_the_end_of_its_answer_is_handed_on(
            self, seen):
        afterwards = []

        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200,
                        "headers": []})
            await send({"type": "http.response.body", "body": b"{}"})
            # The app has not returned yet, and the answer is out.
            afterwards.append(_client(seen.told(60.0)))

        handed = self._through(seen, app, _scope("/api/v1/state"))
        assert handed == [("http.response.start", 1),
                          ("http.response.body", 0)]
        [client] = afterwards
        assert client["open"] == []
        # What it asked is kept as it is for a request that has ended.
        assert client["asked"] == [{
            "method": "GET", "path": "/api/v1/state", "query": {},
            "count": 1, "last_age_s": 0.0, "last_status": 200}]

    def test_an_answer_in_parts_is_open_until_the_last_part(self, seen):
        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200,
                        "headers": []})
            await send({"type": "http.response.body", "body": b"one",
                        "more_body": True})
            await send({"type": "http.response.body", "body": b"two",
                        "more_body": True})
            await send({"type": "http.response.body", "body": b"",
                        "more_body": False})

        assert self._through(seen, app, _scope()) == [
            ("http.response.start", 1), ("http.response.body", 1),
            ("http.response.body", 1), ("http.response.body", 0)]

    def test_a_stream_the_gateway_closes_is_open_no_longer(self, seen):
        async def app(scope, receive, send):
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.send", "text": "{}"})
            await send({"type": "websocket.close", "code": 1000})

        scope = _scope("/ws/state", kind="websocket")
        assert self._through(seen, app, scope) == [
            ("websocket.accept", 1), ("websocket.send", 1),
            ("websocket.close", 0)]
        # It was accepted, and the close changes nothing of that.
        assert _client(seen.told(60.0))["asked"][0]["last_status"] == 101

    def test_an_app_that_ends_without_an_answer_is_open_no_longer(
            self, seen):
        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200,
                        "headers": []})

        assert self._through(seen, app, _scope()) == [
            ("http.response.start", 1)]
        assert _client(seen.told(60.0))["open"] == []


class TestNotingNeverCostsARequest:
    """Whatever goes wrong in here, the request is answered as it would
    have been."""

    def test_a_request_is_answered_when_its_arrival_cannot_be_noted(
            self, small, monkeypatch):
        def fails(scope):
            raise RuntimeError("a bug in the note")
        monkeypatch.setattr(small.seen, "arrived", fails)
        r = small.client.get("/things/x")
        assert (r.status_code, r.json()["name"]) == (200, "x")
        told = small.seen.told(60.0)
        assert told["not_counted"] == 1
        assert told["complete"] is False
        assert told["clients"] == []

    def test_a_request_is_answered_when_its_answer_cannot_be_noted(
            self, small, monkeypatch):
        def fails(asked, message):
            raise RuntimeError("a bug in the note")
        monkeypatch.setattr(small.seen, "said", fails)
        r = small.client.get("/things/x")
        assert (r.status_code, r.json()["name"]) == (200, "x")
        assert _asked(small, "/things/{name}")["last_status"] is None

    def test_a_request_is_answered_when_its_end_cannot_be_noted(
            self, small, monkeypatch):
        def fails(asked):
            raise RuntimeError("a bug in the note")
        monkeypatch.setattr(small.seen, "left", fails)
        r = small.client.get("/things/x")
        assert (r.status_code, r.json()["name"]) == (200, "x")
        # It still reads as open, which it is not: the answer says that
        # something went wrong.
        told = small.seen.told(60.0)
        assert told["not_counted"] == 1
        assert told["complete"] is False

    def test_a_stream_is_served_when_it_cannot_be_noted(
            self, small, monkeypatch):
        def fails(scope):
            raise RuntimeError("a bug in the note")
        monkeypatch.setattr(small.seen, "arrived", fails)
        with small.client.websocket_connect("/stream") as ws:
            ws.send_text("still here")
        assert small.seen.told(60.0)["not_counted"] == 1

    def test_the_route_that_answers_works_without_a_note_of_itself(
            self, small, monkeypatch):
        def fails(scope):
            raise RuntimeError("a bug in the note")
        monkeypatch.setattr(small.seen, "arrived", fails)
        told = small.client.get("/told").json()
        assert told["asked_by"] is None
        assert told["not_counted"] == 1


# ---------------------------------------------------------------------------
# On the gateway, against the simulator.

WHO = "/api/v1/system/clients"


def _gateway(fake, **more):
    from fws import app as app_mod
    from fws import config as config_mod
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        **more,
    }))
    return app_mod


@pytest.fixture
def gate(fake):
    """A gateway that runs, and a client of it with no name."""
    app_mod = _gateway(fake)
    with TestClient(app_mod.app) as client:
        client.app_mod = app_mod
        yield client


@pytest.fixture
def secured(fake, tmp_path):
    """The same with two keys, one of them labelled."""
    keyfile = tmp_path / "keys"
    keyfile.write_text("secret-key-one  ci-runner\nsecret-key-two\n")
    app_mod = _gateway(fake, **{"auth.api_keys_file": str(keyfile)})
    with TestClient(app_mod.app) as client:
        client.app_mod = app_mod
        yield client


RUNNER = {"X-FWS-Client": "cell-runner"}
KEY = {"X-API-Key": "secret-key-one"}


def _told(client, window_s: float | None = None, **headers) -> dict:
    """The answer, asked under the name cell-runner unless told otherwise."""
    r = client.get(WHO if window_s is None else f"{WHO}?window_s={window_s}",
                   headers={**RUNNER, **headers})
    assert r.status_code == 200, r.text
    return r.json()


def _entry(client: dict, path: str | None, method: str = "GET") -> dict:
    found = [a for a in client["asked"]
             if a["path"] == path and a["method"] == method]
    assert len(found) == 1, (method, path, client["asked"])
    return found[0]


class TestOnTheGateway:
    def test_a_read_is_in_the_answer(self, gate):
        assert gate.get("/api/v1/state").status_code == 200
        assert gate.get("/api/v1/state").status_code == 200
        told = _told(gate)
        other = _client(told, address="testclient")
        entry = _entry(other, "/api/v1/state")
        assert (entry["count"], entry["last_status"]) == (2, 200)
        assert told["unnamed"] == 1
        assert told["asked_by"] == {
            "address": "testclient", "name": "cell-runner", "key": None}

    def test_the_name_of_a_program_is_not(self, gate):
        r = gate.post("/api/v1/programs/job-0815.lua/validate")
        assert r.status_code != 404, r.text
        told = _told(gate)
        _entry(_client(told, address="testclient"),
               "/api/v1/programs/{name}/validate", "POST")
        assert "job-0815" not in gate.get(WHO).text

    def test_a_path_with_no_route_and_a_key_in_a_query_are_not_repeated(
            self, gate):
        assert gate.get("/api/v1/no/such-thing?key=hunter2").status_code == 404
        entry = _entry(_client(_told(gate), address="testclient"), None)
        assert entry["last_status"] == 404
        said = gate.get(WHO).text
        assert "such-thing" not in said
        assert "hunter2" not in said

    def test_the_read_with_a_switch_off_is_told_from_the_one_without(
            self, gate):
        """The hand-guide read asks the controller unless it is told not
        to. A client that must know which was asked can read it here."""
        assert gate.get("/api/v1/handguide?detail=false").status_code == 200
        assert gate.get("/api/v1/handguide").status_code == 200
        asked = _client(_told(gate), address="testclient")["asked"]
        assert [(a["path"], a["query"]) for a in asked] == [
            ("/api/v1/handguide", {}),
            ("/api/v1/handguide", {"detail": False})]

    def test_the_default_window_is_a_minute(self, gate):
        told = gate.get(WHO).json()
        assert told["window_s"] == 60.0
        assert told["kept_s"] == clients_seen.KEPT_S

    @pytest.mark.parametrize("window", ["1", "0.5", "120", "300"])
    def test_a_window_up_to_what_is_kept_is_answered(self, gate, window):
        r = gate.get(f"{WHO}?window_s={window}")
        assert r.status_code == 200
        assert r.json()["window_s"] == float(window)

    @pytest.mark.parametrize("window", [
        "0", "-1", "300.001", "3600", "inf", "nan", "a-minute", ""])
    def test_a_window_the_gateway_has_no_record_of_is_refused_not_cut(
            self, gate, window):
        """A client that asked for an hour and got five minutes without
        a word would read "nobody asked" for 55 minutes nobody looked at.
        """
        assert gate.get(f"{WHO}?window_s={window}").status_code == 422

    def test_a_run_starts_told_nothing(self, gate):
        gate.get("/api/v1/state")
        assert len(_told(gate)["clients"]) == 2
        with TestClient(gate.app_mod.app) as again:
            told = _told(again)
        [only] = told["clients"]
        assert only["name"] == "cell-runner"
        assert only["requests"] == 1
        assert told["complete"] is False
        assert told["reaches_back_s"] < 60.0

    def test_it_is_complete_once_the_gateway_has_run_for_the_window(
            self, gate):
        _wait_until(lambda: _told(gate, 0.05)["complete"],
                    "an answer for the last 0.05 s is complete")
        told = _told(gate, 0.05)
        assert told["reaches_back_s"] == 0.05

    def test_a_stop_is_counted_like_any_request(self, gate):
        assert gate.post("/api/v1/motion/stop").status_code == 200
        entry = _entry(_client(_told(gate), address="testclient"),
                       "/api/v1/motion/stop", "POST")
        assert entry["last_status"] == 200

    def test_what_a_read_only_gateway_refused_is_counted(self, fake):
        """It is refused before the gateway looks for its route, so it has
        no route to be named by. The status says what became of it."""
        app_mod = _gateway(fake, **{"server.read_only": True})
        with TestClient(app_mod.app) as client:
            assert client.post("/api/v1/motion/stop").status_code == 403
            entry = _entry(_client(_told(client), address="testclient"),
                           None, "POST")
        assert (entry["count"], entry["last_status"]) == (1, 403)

    def test_a_stream_is_open_until_it_closes(self, gate):
        with gate.websocket_connect(
                "/ws/events",
                subprotocols=["fws.v1", "fws.client.a-page"]) as ws:
            # The name is offered and not chosen: a browser drops a stream
            # for which the server chose something it did not expect.
            assert ws.accepted_subprotocol == "fws.v1"
            page = _client(_told(gate), address="testclient", name="a-page")
            assert [(o["method"], o["path"]) for o in page["open"]] == [
                ("WEBSOCKET", "/ws/events")]
            assert _entry(page, "/ws/events", "WEBSOCKET")["last_status"] == 101
        _wait_until(
            lambda: not _client(_told(gate), address="testclient",
                                name="a-page")["open"],
            "the stream is open no longer")

    def test_the_state_stream_is_open_like_any_other(self, gate):
        """A page that holds nothing but the state stream is a page."""
        with gate.websocket_connect("/ws/state") as ws:
            ws.receive_text()
            unnamed = _client(_told(gate), address="testclient")
            assert [(o["method"], o["path"]) for o in unnamed["open"]] == [
                ("WEBSOCKET", "/ws/state")]


class TestWhereKeysAreSet:
    def test_the_answer_needs_a_key(self, secured):
        assert secured.get(WHO).status_code == 401
        assert secured.get(WHO, headers=KEY).status_code == 200

    def test_the_label_of_a_key_is_told_and_the_key_is_not(self, secured):
        r = secured.get(WHO, headers={**KEY, **RUNNER})
        told = r.json()
        assert told["asked_by"] == {
            "address": "testclient", "name": "cell-runner",
            "key": "ci-runner"}
        assert "secret-key-one" not in r.text

    def test_a_key_without_a_label_reads_as_the_gateway_calls_it(
            self, secured):
        told = secured.get(
            WHO, headers={"X-API-Key": "secret-key-two"}).json()
        assert told["asked_by"]["key"] == "unlabelled"

    def test_a_request_refused_for_its_key_is_counted(self, secured):
        """Whoever asks with no key or a wrong one is somebody who asks.
        The request is refused before the gateway looks for its route, so
        it is counted without one: the status says why."""
        assert secured.get("/api/v1/state").status_code == 401
        assert secured.get(
            "/api/v1/state", headers={"X-API-Key": "wrong"}).status_code == 401
        told = _told(secured, **KEY)
        refused = _client(told, address="testclient")
        assert refused["key"] is None
        entry = _entry(refused, None)
        assert (entry["count"], entry["last_status"]) == (2, 401)
        assert "wrong" not in secured.get(WHO, headers=KEY).text

    def test_the_same_name_with_another_key_is_another_client(self, secured):
        """The name is what a client says of itself, the label what the
        gateway checked. One does not stand in for the other."""
        secured.get("/api/v1/state", headers={**RUNNER, **KEY})
        secured.get("/api/v1/state",
                    headers={**RUNNER, "X-API-Key": "secret-key-two"})
        told = _told(secured, **KEY)
        assert sorted(c["key"] for c in told["clients"]
                      if c["name"] == "cell-runner") == [
            "ci-runner", "unlabelled"]

    def test_a_stream_carries_the_label_of_its_key(self, secured):
        from fws import logsafe
        offered = [logsafe.WS_PROTOCOL,
                   logsafe.encode_ws_key("secret-key-one"),
                   "fws.client.a-page"]
        with secured.websocket_connect("/ws/state",
                                       subprotocols=offered) as ws:
            ws.receive_text()
            told = _told(secured, **KEY)
            [page] = [c for c in told["clients"] if c["name"] == "a-page"]
            assert page["key"] == "ci-runner"
            assert [o["path"] for o in page["open"]] == ["/ws/state"]

    @pytest.mark.parametrize("path", ["/ws/state", "/ws/events"])
    def test_a_stream_refused_for_its_key_is_counted_and_not_open(
            self, secured, path):
        with pytest.raises(WebSocketDisconnect), \
                secured.websocket_connect(path):
            pass
        refused = _client(_told(secured, **KEY), address="testclient")
        assert refused["key"] is None
        assert refused["open"] == []
        assert _entry(refused, path, "WEBSOCKET")["last_status"] == 403


class TestAStopIsNotHeldUp:
    """The stop is answered 200 whatever else is wrong. A note of who
    asked is one more thing that can be wrong."""

    @pytest.mark.parametrize("step", ["arrived", "said", "left", "raised"])
    def test_a_stop_is_answered_when_a_note_fails(
            self, gate, monkeypatch, step):
        def fails(*args, **kwargs):
            raise RuntimeError("a bug in the note")
        monkeypatch.setattr(gate.app_mod.seen_clients, step, fails)
        r = gate.post("/api/v1/motion/stop")
        assert r.status_code == 200
        assert r.json()["results"]["ImmStopJOG"] == "ok"

    def test_the_moment_a_request_arrived_is_still_read_first(self, gate):
        """A command is not sent when a stop has run since the request
        for it arrived (`_WhenAsked`), so that moment is read before a
        request has waited for anything in the gateway. The note of who
        asked takes a lock, and stands behind it."""
        stack = gate.app_mod.app.user_middleware      # the outermost first
        own = [m for m in stack if m.cls in (
            gate.app_mod._WhenAsked, clients_seen.Layer)]
        assert [m.cls for m in own] == [
            gate.app_mod._WhenAsked, clients_seen.Layer]
        # And the note stands in front of the layers that refuse a
        # request, so that a refused one is counted.
        behind = stack[stack.index(own[1]) + 1:]
        refusing = {getattr(m.kwargs.get("dispatch"), "__name__", None)
                    for m in behind}
        assert {"_auth_middleware", "_read_only_middleware"} <= refusing


# ---------------------------------------------------------------------------
# Through a real server and real sockets. The tests above hand the app what
# a test client makes up; these hold the note to what a server hands it.

@pytest.fixture(scope="class")
def running():
    """A gateway on a port of its own, for the tests of one class."""
    from fws.testing import gateway
    with gateway() as g:
        yield g


class TestOnARunningServer:
    def _told(self, running, name: str = "cell-runner") -> dict:
        r = running.get(WHO, headers={"X-FWS-Client": name})
        assert r.status_code == 200, r.text
        return r.json()

    def test_the_address_is_the_one_the_request_came_from(self, running):
        told = self._told(running)
        assert told["asked_by"] == {
            "address": "127.0.0.1", "name": "cell-runner", "key": None}

    def test_a_request_that_says_it_was_forwarded_is_listed_as_it_says(
            self, running):
        """The address is the one the web server gives a request. Where a
        request comes from the gateway's own computer, uvicorn takes its
        `X-Forwarded-For` at its word (its default, FORWARDED_ALLOW_IPS):
        a proxy on that computer is seen through, and a program on that
        computer can be listed under any address. The docs say so, and
        this holds them to it."""
        for_ = {"X-FWS-Client": "behind-a-proxy",
                "X-Forwarded-For": "203.0.113.7"}
        assert running.get("/api/v1/state", headers=for_).status_code == 200
        told = self._told(running)
        [there] = [c for c in told["clients"]
                   if c["name"] == "behind-a-proxy"]
        assert there["address"] == "203.0.113.7"
        assert told["asked_by"]["address"] == "127.0.0.1"

    def test_an_event_stream_is_open_for_as_long_as_it_is_read(
            self, running):
        """It is a request that is answered for hours. It arrived long
        before any window, and it is somebody listening."""
        import urllib.request
        request = urllib.request.Request(
            running.url + "/api/v1/events/stream",
            headers={"X-FWS-Client": "event-reader"})
        with urllib.request.urlopen(request, timeout=10) as stream:
            assert stream.readline().startswith(b":")
            reader = _client(self._told(running), address="127.0.0.1",
                             name="event-reader")
            assert [(o["method"], o["path"], o["this"])
                    for o in reader["open"]] == [
                ("GET", "/api/v1/events/stream", False)]
            assert reader["asked"][0]["last_status"] == 200
        _wait_until(
            lambda: not _client(self._told(running), address="127.0.0.1",
                                name="event-reader")["open"],
            "the event stream is open no longer", within_s=10.0)

    def test_a_stream_of_a_program_is_named_by_its_header(self, running):
        from websockets.sync.client import connect
        address = running.url.replace("http://", "ws://") + "/ws/state"
        named = {"X-FWS-Client": "state-reader"}
        with connect(address, additional_headers=named) as ws:
            ws.recv(timeout=10)
            reader = _client(self._told(running), address="127.0.0.1",
                             name="state-reader")
            assert [(o["method"], o["path"]) for o in reader["open"]] == [
                ("WEBSOCKET", "/ws/state")]
            assert reader["asked"][0]["last_status"] == 101
        _wait_until(
            lambda: not _client(self._told(running), address="127.0.0.1",
                                name="state-reader")["open"],
            "the stream is open no longer", within_s=10.0)

    def test_a_stream_of_a_page_is_named_by_its_subprotocol(self, running):
        from websockets.sync.client import connect
        address = running.url.replace("http://", "ws://") + "/ws/events"
        with connect(address,
                     subprotocols=["fws.v1", "fws.client.a-page"]) as ws:
            assert ws.subprotocol == "fws.v1"
            page = _client(self._told(running), address="127.0.0.1",
                           name="a-page")
            assert [(o["method"], o["path"]) for o in page["open"]] == [
                ("WEBSOCKET", "/ws/events")]

    def test_a_request_that_waits_is_open_while_it_waits(self, running):
        """A read the controller is slow to answer holds the one link to
        it. Whoever is about to start something wants to see it while it
        is still under way, not once it is over."""
        import threading
        running.controller.answer_late("GetSoftwareVersion", 1.5)
        done = threading.Event()

        def ask():
            running.get("/api/v1/system/version",
                        headers={"X-FWS-Client": "slow-reader"})
            done.set()

        thread = threading.Thread(target=ask, daemon=True)
        thread.start()
        try:
            def under_way():
                told = self._told(running)
                return [c for c in told["clients"]
                        if c["name"] == "slow-reader" and c["open"]]
            _wait_until(lambda: bool(under_way()),
                        "the read shows as open while it waits")
            [reader] = under_way()
            assert [(o["method"], o["path"]) for o in reader["open"]] == [
                ("GET", "/api/v1/system/version")]
            assert reader["asked"][0]["last_status"] is None
        finally:
            running.controller.answer_late("GetSoftwareVersion", 0)
            assert done.wait(15.0)
            thread.join(5.0)
        reader = _client(self._told(running), address="127.0.0.1",
                         name="slow-reader")
        assert reader["open"] == []
        assert reader["asked"][0]["last_status"] == 200


# ---------------------------------------------------------------------------
# The clients that ship with the gateway name themselves.

class TestThePythonClient:
    def test_a_client_with_a_name_sends_it_with_every_request(self, running):
        from fws.client import FwsClient
        with FwsClient(running.url, name="cell-runner.py") as fws:
            fws.state()                         # JSON
            fws.model_urdf(visuals="none")      # a document that is not
            told = fws.clients()
        assert told["asked_by"]["name"] == "cell-runner.py"
        mine = _client(told, address="127.0.0.1", name="cell-runner.py")
        assert {a["path"] for a in mine["asked"]} == {
            "/api/v1/state", "/api/v1/model/urdf", WHO}

    def test_its_event_stream_carries_the_name(self, running):
        import threading

        from fws.client import FwsClient
        got: list[dict] = []
        with FwsClient(running.url, name="event-reader.py") as fws:
            def read():
                for event in fws.events(topics=["audit"]):
                    got.append(event)
                    break

            thread = threading.Thread(target=read, daemon=True)
            thread.start()

            def reading():
                return [c for c in fws.clients()["clients"]
                        if c["name"] == "event-reader.py" and any(
                            o["path"] == "/api/v1/events/stream"
                            for o in c["open"])]
            _wait_until(lambda: bool(reading()),
                        "the event stream is open under the client's name")
            # Something for it to read, so that it ends.
            fws.stop()
            thread.join(10.0)
        assert got, "the stream delivered no event"

    def test_a_client_without_a_name_sends_none(self, running):
        from fws.client import FwsClient
        with FwsClient(running.url) as fws:
            assert fws.clients()["asked_by"]["name"] is None

    def test_the_window_is_passed_on(self, running):
        from fws.client import FwsClient, Refused
        with FwsClient(running.url, name="cell-runner.py") as fws:
            assert fws.clients()["window_s"] == 60.0
            assert fws.clients(window_s=120)["window_s"] == 120.0
            with pytest.raises(Refused) as refused:
                fws.clients(window_s=3600)
            assert refused.value.status == 422

    @pytest.mark.parametrize("name", [
        "", "two words", "a" * 65, "line\nfeed", "ümlaut", "-dash-first"])
    def test_what_is_no_name_is_refused_when_the_client_is_made(self, name):
        """The gateway would count such a client as unnamed and say
        nothing to it. Whoever wrote the name finds out here."""
        from fws.client import FwsClient
        with pytest.raises(ValueError, match="X-FWS-Client"):
            FwsClient("http://localhost:8000", name=name)

    def test_the_client_and_the_gateway_agree_on_what_a_name_is(self):
        """The client has no import from the gateway's side, on purpose:
        it is one file with no dependency. So the rule is written twice,
        and held together here."""
        from fws import client
        assert client._NAME.pattern == clients_seen._NAME.pattern
