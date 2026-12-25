"""GET /openapi.json never holds the event loop.

The web framework builds the description of every route at the first
GET /openapi.json of a process, inside that request and on the event loop.
For this gateway that is some 250 paths and a quarter of a megabyte of JSON.
While it is being built the loop serves nothing: no status frame goes out on
/ws/state, and a stop request waits its turn.

Measured on a Raspberry Pi 5 on 24 Dec 2026, gateway 0.1.0a22, with the
stream of an FR20 at 125 Hz: the first request of the process took 0.307 s,
the gateway's own watch counted one stall of 0.282 s, and the largest gap
between two frames of a recording was 0.305 s (38 frames) where it is 8 ms.
A second request took 0.013 s, which is the cached description being
serialised on the loop again.

Nobody has to ask for /docs to cause it. The console asks for /openapi.json
itself, the first time its command palette is opened and in its API
explorer, so a person at the console could put that pause into a run.

So the gateway serves the description itself: built in a thread of its own
when the gateway starts, once, and sent as stored bytes. Each build here is
made slow enough that one on the event loop would be a stall the gateway's
own watch counts.
"""
from __future__ import annotations

import asyncio
import sys
import threading
import time

import fastapi.applications
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from fws import api_description
from fws import app as app_mod
from fws import config as config_mod

#: How much longer each build takes in these tests. Twice what the watch
#: counts as a stall.
SLOW_S = 2 * app_mod.LOOP_STALL_S


def _gateway(fake, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    return app_mod.app


def _the_start_is_over() -> None:
    """Wait for the build a gateway makes at its start to end."""
    for t in threading.enumerate():
        if t.name == api_description.AT_START:
            t.join(10)


@pytest.fixture
def client(fake, tmp_path):
    """A gateway that holds no description: one that is asked before the
    build of its start has ended, or whose description was dropped."""
    with TestClient(_gateway(fake, tmp_path)) as c:
        _the_start_is_over()
        app_mod.app.openapi_schema = None
        yield c
    app_mod.app.openapi_schema = None


@pytest.fixture
def builds(monkeypatch):
    """One entry for every build of the description from here on: True when
    it ran on an event loop's thread. Each build takes SLOW_S longer."""
    real = fastapi.applications.get_openapi
    seen: list[bool] = []

    def get_openapi(**kw):
        try:
            asyncio.get_running_loop()
            seen.append(True)
        except RuntimeError:
            seen.append(False)
        time.sleep(SLOW_S)
        return real(**kw)

    monkeypatch.setattr(fastapi.applications, "get_openapi", get_openapi)
    return seen


def _stalls(client) -> int:
    return client.get("/api/v1/system/health").json()[
        "event_loop_stalls"]["count"]


class TestAtTheStart:
    def test_it_is_built_before_anyone_asks(self, fake, tmp_path, builds,
                                            no_collection):
        """A gateway is normally started while the arm is idle. That is the
        time to pay for the description, so that the first person to open the
        console's command palette in the middle of a run costs the stream
        nothing: built in a worker thread when asked, the build still takes
        its share of the interpreter from the loop (a gap of 13 to 20 ms
        between frames that are 8 ms apart, measured on the simulator)."""
        app = _gateway(fake, tmp_path)
        app.openapi_schema = None                 # as in a new process
        try:
            with TestClient(app) as c:
                deadline = time.monotonic() + 5
                while not app.openapi_schema and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert builds == [False]
                before = _stalls(c)
                assert c.get("/openapi.json").status_code == 200
                assert builds == [False]
                assert _stalls(c) == before
        finally:
            _the_start_is_over()
            app.openapi_schema = None

    def test_a_gateway_that_is_stopped_does_not_wait_for_the_build(
            self, fake, tmp_path, monkeypatch):
        real = fastapi.applications.get_openapi
        building, go_on = threading.Event(), threading.Event()

        def get_openapi(**kw):
            building.set()
            go_on.wait(10)
            return real(**kw)

        monkeypatch.setattr(fastapi.applications, "get_openapi", get_openapi)
        app = _gateway(fake, tmp_path)
        app.openapi_schema = None
        try:
            with TestClient(app):
                assert building.wait(5), "nothing was built at the start"
            # The gateway has stopped, and the build has not ended.
            assert not app.openapi_schema
        finally:
            go_on.set()
            _the_start_is_over()
            app.openapi_schema = None


class TestTheFirstRequest:
    def test_it_is_not_built_on_the_event_loop(self, client, builds):
        r = client.get("/openapi.json")
        assert r.status_code == 200
        assert "/api/v1/safety/stop" in r.json()["paths"]
        assert builds == [False]

    def test_the_gateway_s_own_watch_counts_no_stall(self, client, builds,
                                                     no_collection):
        """`no_collection`: a pause of this test process that is not the
        gateway's is not counted against it (tests/conftest.py)."""
        before = _stalls(client)
        assert client.get("/openapi.json").status_code == 200
        assert builds, "the description was not built in this test"
        assert _stalls(client) == before

    def test_a_stop_is_answered_while_it_is_being_built(self, client, builds):
        """The request that matters most must not wait for the one that
        matters least."""
        done: dict[str, float] = {}

        def describe():
            client.get("/openapi.json")
            done["description"] = time.monotonic()

        asking = threading.Thread(target=describe)
        asking.start()
        deadline = time.monotonic() + 5
        while not builds and time.monotonic() < deadline:
            time.sleep(0.01)
        assert builds, "the build did not start"
        r = client.post("/api/v1/safety/stop")
        done["stop"] = time.monotonic()
        asking.join(10)
        assert r.status_code == 200, r.text
        assert done["stop"] < done["description"]

    def test_two_first_requests_build_it_once(self, client, builds):
        answers = []

        def describe():
            answers.append(client.get("/openapi.json").content)

        both = [threading.Thread(target=describe) for _ in range(2)]
        for t in both:
            t.start()
        for t in both:
            t.join(10)
        assert len(answers) == 2 and answers[0] == answers[1]
        assert builds == [False]


class TestEveryLaterRequest:
    def test_it_is_built_once(self, client, builds):
        first = client.get("/openapi.json")
        for _ in range(3):
            again = client.get("/openapi.json")
            assert again.content == first.content
        assert builds == [False]

    def test_what_is_sent_is_what_the_framework_would_send(self, client):
        """Byte for byte, with the same content type: the route is the
        gateway's own, the description is not."""
        r = client.get("/openapi.json")
        would = JSONResponse(app_mod.app.openapi())
        assert r.content == would.body
        assert r.headers["content-type"] == would.headers["content-type"]

    def test_a_description_that_was_dropped_is_built_again(
            self, client, builds):
        """fws/contract.py drops the cache to describe the app as it is
        now. What is served afterwards must not be the bytes of before."""
        first = client.get("/openapi.json").content
        app_mod.app.openapi_schema = None
        app_mod.app.title = "Another title"
        try:
            again = client.get("/openapi.json")
        finally:
            app_mod.app.title = "Fairino Web Services"
        assert again.json()["info"]["title"] == "Another title"
        assert again.content != first
        assert builds == [False, False]


class TestUnderAPathPrefix:
    def test_the_answer_is_the_framework_s_and_still_built_off_the_loop(
            self, fake, tmp_path, builds):
        """Served under a prefix, the framework adds the prefix to `servers`.
        This gateway is not started that way; an app that mounts it is."""
        try:
            with TestClient(_gateway(fake, tmp_path),
                            root_path="/cell7") as c:
                _the_start_is_over()
                app_mod.app.openapi_schema = None
                builds.clear()
                r = c.get("/openapi.json")
                assert r.status_code == 200, r.text
                assert {"url": "/cell7"} in r.json()["servers"]
                assert builds == [False]
                # The prefix is in the answer, not in what is kept.
                assert "servers" not in app_mod.app.openapi()
        finally:
            app_mod.app.openapi_schema = None


class TestThePagesThatUseIt:
    def test_the_interactive_pages_are_still_served(self, client):
        for page in ("/docs", "/redoc"):
            r = client.get(page)
            assert r.status_code == 200, page
            assert "/openapi.json" in r.text

    def test_the_route_is_the_gateway_s_own(self):
        """If the framework ever stops registering its route where this
        gateway replaces it, this says so before a robot does."""
        from fws import api_description

        (route,) = [r for r in app_mod.app.router.routes
                    if getattr(r, "path", None) == "/openapi.json"]
        assert route.endpoint.__module__ == api_description.__name__


class TestWhileItIsBeingBuilt:
    """A thread that works without a pause shares the interpreter with the
    event loop, and Python lets a thread keep it for 5 ms at a time. Each
    time the loop has let go of the interpreter, for a write or a wait, it
    gets it back up to 5 ms later. Measured on the simulator: a build at
    the start made the loop 0.09 to 0.28 s late once in its first second,
    in 3 of 6 starts more than the 0.25 s the gateway's own watch counts as
    a stall, and a build during a recording left two to six gaps over
    20 ms. With turns of half a millisecond while the build runs: 0.00 to
    0.05 s, and no gap over 20 ms."""

    def test_threads_take_turns_ten_times_as_often(self, monkeypatch):
        real = fastapi.applications.get_openapi
        during = []

        def get_openapi(**kw):
            during.append(sys.getswitchinterval())
            return real(**kw)

        monkeypatch.setattr(fastapi.applications, "get_openapi", get_openapi)
        usual = sys.getswitchinterval()
        api_description.install(FastAPI())()
        assert during == [pytest.approx(usual / 10)]
        assert sys.getswitchinterval() == pytest.approx(usual)

    def test_a_build_that_fails_at_the_start_is_logged_and_the_turns_are_back(
            self, monkeypatch, caplog):
        def get_openapi(**kw):
            raise RuntimeError("a route this cannot describe")

        monkeypatch.setattr(fastapi.applications, "get_openapi", get_openapi)
        usual = sys.getswitchinterval()
        api_description.install(FastAPI())()
        assert sys.getswitchinterval() == pytest.approx(usual)
        assert "a route this cannot describe" in caplog.text


class TestAnAppItDoesNotFit:
    """The handler is put where the web framework keeps its own. A framework
    that keeps it elsewhere must cost a cell its description's speed, not
    its gateway."""

    def test_an_app_without_the_framework_s_route_is_left_as_it_is(self):
        app = FastAPI()
        app.router.routes[:] = [r for r in app.router.routes
                                if getattr(r, "path", None) != "/openapi.json"]
        before = list(app.router.routes)
        build_now = api_description.install(app)
        assert app.router.routes == before
        build_now()
        assert app.openapi_schema

    def test_an_app_that_serves_no_description_gets_none(self):
        app = FastAPI(openapi_url=None)
        before = list(app.router.routes)
        api_description.install(app)()
        assert app.router.routes == before
        assert app.openapi_schema is None

