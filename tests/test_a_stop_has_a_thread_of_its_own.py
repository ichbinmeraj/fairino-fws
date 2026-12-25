"""A stop does not wait for a worker thread.

The web framework runs a route that is a plain function on a worker thread,
and all routes together have forty of those (anyio's default). A request
that asks the controller something keeps its thread while it waits for the
one link to it, for up to ten seconds. With forty such requests waiting, a
stop that arrived had no thread to run on: it got as far as the link only
when one of the forty was done, however that stop is treated once it is at
the link (tests/test_a_stop_passes_a_read.py).

The driver has said the same of a controller that is gone since its
circuit breaker was written: the worker threads filled up and the gateway
stopped answering, measured on a cell with the arm unplugged. A controller
that answers late does not open that breaker.

So the two stop routes run on threads that are kept for stops.
"""
from __future__ import annotations

import asyncio
import contextvars
import inspect
import pathlib
import re
import threading
import time

import pytest
from fastapi.testclient import TestClient

import fws
from fws import app as app_mod
from fws import config as config_mod
from fws import stopping
from fws.stopping import (
    STOP_THREADS,
    TOOL_OFF_THREADS,
    on_a_stop_thread,
    on_a_tool_off_thread,
)

API = "/api/v1"
SLOW_READ = "GetTargetPayload"
#: How late the simulator answers the read. A stop that has to wait for a
#: worker thread waits at least this long, for the first of them to be done.
KEPT_BACK_S = 4.0
#: anyio's default for the threads that run plain route functions.
WORKERS = 40


def _until(pred, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def client(fake, tmp_path):
    """A gateway on the simulator, started, its first sweep done."""
    fake.state.payload_kg = 2.5
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    with TestClient(app_mod.app) as c:
        app_mod.control._leases.clear()
        assert _until(lambda: app_mod.telemetry.snapshot().get("fresh"))
        assert _until(lambda: app_mod.capabilities.probed_at is not None,
                      timeout=10.0), "the first sweep never ended"
        yield c
        app_mod.control._leases.clear()


@pytest.fixture
def on_threads(client):
    """Requests sent from threads of their own, every one of them answered
    before the gateway is closed.

    Starlette's test client does not come back from its close while a
    request made on another thread is still being answered (1.7.0; a script
    of twenty lines with no gateway in it shows the same). A test here that
    failed with requests open ended its run with a hang, not a failure.
    """
    started: list[threading.Thread] = []

    def start(target, *args):
        t = threading.Thread(target=target, args=args, daemon=True)
        started.append(t)
        t.start()
        return t

    yield start
    for t in started:
        t.join(60)


@pytest.fixture
def every_worker_waits(client, fake, monkeypatch, on_threads):
    """Five more requests for the arm's payload than there are worker
    threads, with the controller late on that read. One has the link, the
    others that have a thread wait for it, and five have no thread yet."""
    fake.answer_late(SLOW_READ, KEPT_BACK_S)
    at_the_driver: list[int] = []
    real = app_mod.driver._call

    def counted(method, *args, **kwargs):
        if method == SLOW_READ:
            at_the_driver.append(threading.get_ident())
        return real(method, *args, **kwargs)

    monkeypatch.setattr(app_mod.driver, "_call", counted)
    answers: list[int] = []

    def ask():
        answers.append(client.get(f"{API}/robot/payload").status_code)

    for _ in range(WORKERS + 5):
        on_threads(ask)
    assert _until(lambda: len(at_the_driver) == WORKERS, timeout=8.0), (
        f"{len(at_the_driver)} requests got a thread")
    assert _until(lambda: fake.unanswered == 1), "the read never went out"
    time.sleep(0.3)
    # The five that are left have no thread: every worker is taken.
    assert len(at_the_driver) == WORKERS
    yield answers
    # Answered at once from here on, so that what still waits is soon done.
    fake.answer_late(SLOW_READ, 0)


@pytest.mark.parametrize("route", ["/motion/stop", "/safety/stop",
                                   "/execution/stop"])
def test_a_stop_is_through_while_every_worker_waits_for_the_link(
        client, fake, every_worker_waits, route):
    t0 = time.monotonic()
    r = client.post(f"{API}{route}")
    took = time.monotonic() - t0
    assert r.status_code == 200, r.text
    assert took < KEPT_BACK_S / 2, (
        f"the stop took {took:.2f} s with every worker thread taken")
    assert r.json()["link"]["waited_s"] < 0.5


def _timed(client, path, box):
    t0 = time.monotonic()
    r = client.post(path)
    box.append((r.status_code, time.monotonic() - t0))


def test_several_stops_at_once_are_all_through(client, fake,
                                               every_worker_waits,
                                               on_threads):
    """Watchers, a driver and a console can all stop at the same moment."""
    answers: list[tuple[int, float]] = []
    stops = [on_threads(_timed, client, f"{API}{route}", answers)
             for route in ("/motion/stop", "/safety/stop", "/execution/stop",
                           "/motion/stop", "/motion/stop")]
    for t in stops:
        t.join(KEPT_BACK_S)
    assert [code for code, _ in answers] == [200] * 5
    slowest = max(took for _, took in answers)
    assert slowest < KEPT_BACK_S / 2, f"the slowest took {slowest:.2f} s"


SANDER = {"compliance": "active_flange", "device": "test flange",
          "force_min_n": 5, "force_max_n": 100, "stroke_mm": 35,
          "tool_mass_kg": 5.2, "robot_payload_kg": 20,
          "pad_diameter_mm": 127, "orbit_mm": 5,
          "speed_min_rpm": 1000, "speed_max_rpm": 10000,
          "sander_output": {"kind": "digital", "index": 3},
          "extraction_input": None}


@pytest.fixture
def a_sander(client):
    """A sander on digital output 3, as the sanding page sets one up."""
    r = client.post(f"{API}/control", json={
        "client_id": "test", "domains": ["config", "motion"]})
    assert r.status_code == 201, r.text
    held = {"X-FWS-Control-Token": r.json()["token"]}
    r = client.put(f"{API}/sanding/hardware", headers=held, json={
        "hardware": SANDER, "confirm": True, "reason": "test setup"})
    assert r.status_code == 200, r.text
    return held


class TestSwitchingTheSanderOff:
    def test_it_is_through_while_every_worker_waits(self, client, fake,
                                                    a_sander,
                                                    every_worker_waits):
        fake.calls.clear()
        t0 = time.monotonic()
        r = client.post(f"{API}/sanding/sander/off")
        took = time.monotonic() - t0
        assert r.status_code == 200, r.text
        assert r.json()["result"] == "ok"
        assert took < KEPT_BACK_S / 2, f"it took {took:.2f} s"
        assert [tuple(c[1][:2]) for c in fake.calls
                if c[0] == "SetDO"] == [(3, 0)]

    def test_with_no_sander_it_still_says_so(self, client):
        """What the route raises on its thread is what the caller gets."""
        r = client.post(f"{API}/sanding/sander/off")
        assert r.status_code == 409
        assert "no sander output or network link is configured" in r.text

    def test_a_dozen_of_them_do_not_keep_a_stop_waiting(
            self, client, fake, a_sander, every_worker_waits, on_threads,
            monkeypatch):
        """Each can wait seconds for the sander's own box to say that it
        has stopped. Here all twelve are kept on it until the stop has been
        answered: more of them than a stop has threads, and each with a
        thread of its own."""
        real = app_mod.driver.set_safe_digital
        inside = threading.Semaphore(0)
        let_go = threading.Event()

        def kept(index, value):
            inside.release()
            let_go.wait(8.0)
            return real(index, value)

        monkeypatch.setattr(app_mod.driver, "set_safe_digital", kept)
        offs: list[tuple[int, float]] = []
        try:
            for _ in range(12):
                on_threads(_timed, client, f"{API}/sanding/sander/off", offs)
            assert STOP_THREADS < 12 <= TOOL_OFF_THREADS
            for n in range(12):
                assert inside.acquire(timeout=2.0), (
                    f"{n} of the twelve got a thread")
            # What the stop itself switches off is not kept.
            monkeypatch.setattr(app_mod.driver, "set_safe_digital", real)
            t0 = time.monotonic()
            r = client.post(f"{API}/motion/stop")
            took = time.monotonic() - t0
        finally:
            let_go.set()
        assert r.status_code == 200, r.text
        assert took < KEPT_BACK_S / 2, (
            f"the stop took {took:.2f} s beside them")
        assert _until(lambda: len(offs) == 12, timeout=10.0), offs
        assert [code for code, _ in offs] == [200] * 12


@pytest.fixture
def a_lease(client):
    r = client.post(f"{API}/control", json={
        "client_id": "a driver", "domains": ["motion"]})
    assert r.status_code == 201, r.text
    return {"X-FWS-Control-Token": r.json()["token"]}


class TestTheHeartbeatOfALease:
    """It keeps a lease alive, and a lease that lapses stops the arm. A
    heartbeat that waits for a worker thread is a run ended by the
    gateway's own load."""

    def test_it_is_through_while_every_worker_waits(self, client, fake,
                                                    a_lease,
                                                    every_worker_waits):
        before = app_mod.control.find(
            a_lease["X-FWS-Control-Token"]).renewals
        t0 = time.monotonic()
        r = client.post(f"{API}/control/heartbeat", headers=a_lease)
        took = time.monotonic() - t0
        assert r.status_code == 200, r.text
        assert took < KEPT_BACK_S / 2, f"it took {took:.2f} s"
        assert r.json()["renewals"] == before + 1

    def test_one_with_no_lease_is_still_told_so(self, client):
        r = client.post(f"{API}/control/heartbeat",
                        headers={"X-FWS-Control-Token": "nobody"})
        assert r.status_code == 404
        assert "no lease for that token" in r.text


def test_the_requests_that_waited_are_answered_afterwards(
        client, fake, every_worker_waits):
    """The stop takes nothing from them but the read it ended: each is
    answered, with the payload or with the reason it was not read."""
    client.post(f"{API}/motion/stop")
    fake.answer_late(SLOW_READ, 0)
    assert _until(lambda: len(every_worker_waits) == WORKERS + 5,
                  timeout=30.0), f"{len(every_worker_waits)} were answered"
    assert set(every_worker_waits) <= {200, 503}
    assert 200 in every_worker_waits


class TestTheThreadsKeptForStops:
    def test_it_runs_on_one_of_them_and_not_on_the_event_loop(self):
        async def main():
            here = threading.get_ident()
            name, there = await on_a_stop_thread(
                lambda: (threading.current_thread().name,
                         threading.get_ident()))
            return here, name, there

        here, name, there = asyncio.run(main())
        assert name.startswith("fws-stop")
        assert there != here

    def test_the_event_loop_runs_meanwhile(self):
        """A stop that takes its time holds no other request up."""
        async def main():
            turns = 0

            async def turn():
                nonlocal turns
                while True:
                    await asyncio.sleep(0.01)
                    turns += 1

            task = asyncio.create_task(turn())
            await on_a_stop_thread(lambda: time.sleep(0.3))
            task.cancel()
            return turns

        assert asyncio.run(main()) >= 10

    def test_what_the_request_carried_is_there(self):
        who: contextvars.ContextVar[str | None] = contextvars.ContextVar(
            "who", default=None)

        async def main():
            who.set("the request")
            return await on_a_stop_thread(who.get)

        assert asyncio.run(main()) == "the request"

    def test_what_it_gives_back_and_what_it_raises_reach_the_route(self):
        async def main():
            assert await on_a_stop_thread(lambda: {"ok": True}) == {"ok": True}
            with pytest.raises(ZeroDivisionError):
                await on_a_stop_thread(lambda: 1 / 0)

        asyncio.run(main())

    def test_one_stop_more_than_there_are_threads_waits_for_one(self):
        """Then it waits behind stops and behind nothing else, which is
        what it would do at the link in any case."""
        running, most = 0, 0
        guard = threading.Lock()

        def stop():
            nonlocal running, most
            with guard:
                running += 1
                most = max(most, running)
            time.sleep(0.2)
            with guard:
                running -= 1
            return True

        async def main():
            return await asyncio.gather(
                *(on_a_stop_thread(stop) for _ in range(STOP_THREADS + 1)))

        assert asyncio.run(main()) == [True] * (STOP_THREADS + 1)
        assert most == STOP_THREADS


class TestARequestThatEndsEarly:
    """A client that hangs up has still asked for a stop. So has one whose
    request the server gives up on."""

    @staticmethod
    def _with_every_thread_taken(then):
        let_go = threading.Event()

        async def main():
            taken = [asyncio.ensure_future(
                on_a_stop_thread(lambda: let_go.wait(5.0)))
                for _ in range(STOP_THREADS)]
            await asyncio.sleep(0.1)
            try:
                return await then(let_go)
            finally:
                let_go.set()
                await asyncio.gather(*taken)

        return asyncio.run(main())

    def test_a_stop_that_waits_for_a_thread_is_still_sent(self):
        sent = []

        async def then(let_go):
            waiting = asyncio.ensure_future(
                on_a_stop_thread(lambda: sent.append("stop")))
            await asyncio.sleep(0.1)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            let_go.set()
            for _ in range(100):
                if sent:
                    break
                await asyncio.sleep(0.02)

        self._with_every_thread_taken(then)
        assert sent == ["stop"]

    def test_one_that_has_begun_goes_on_to_its_end(self):
        steps = []

        def stop():
            steps.append("ProgramStop")
            time.sleep(0.3)
            steps.append("StopMotion")

        async def main():
            running = asyncio.ensure_future(on_a_stop_thread(stop))
            await asyncio.sleep(0.1)
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
            await asyncio.sleep(0.4)

        asyncio.run(main())
        assert steps == ["ProgramStop", "StopMotion"]

    def test_what_it_raises_with_nobody_left_to_hear_is_not_a_loose_end(self):
        """asyncio writes "Future exception was never retrieved" for one
        that is: a line in the log about a stop that says nothing."""
        import gc
        said = []

        def fails():
            time.sleep(0.2)
            raise RuntimeError("the controller is gone")

        async def main():
            asyncio.get_running_loop().set_exception_handler(
                lambda loop, context: said.append(context["message"]))
            running = asyncio.ensure_future(on_a_stop_thread(fails))
            await asyncio.sleep(0.05)
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
            await asyncio.sleep(0.4)
            del running
            gc.collect()
            await asyncio.sleep(0.05)

        asyncio.run(main())
        assert said == []


def _route_functions(routes):
    """Every route of the app as (path, function). A newer release of the
    framework keeps a router that was included as one entry, an older one
    lists its routes with the app's own."""
    for route in routes:
        included = getattr(route, "original_router", None)
        if included is not None:
            yield from _route_functions(included.routes)
        elif hasattr(route, "endpoint"):
            yield route.path, route.endpoint


class TestWhatRunsOnThem:
    def test_both_stop_routes(self, client):
        found = {path: fn for path, fn in _route_functions(app_mod.app.routes)
                 if path.endswith("/stop")}
        assert sorted(found) == ["/api/v1/execution/stop",
                                 "/api/v1/motion/stop", "/api/v1/safety/stop"]
        for path, fn in found.items():
            # A route that is a coroutine is not put on a shared worker
            # thread by the framework; what it awaits is the stop's own.
            assert inspect.iscoroutinefunction(fn), path
            assert "on_a_stop_thread(now)" in inspect.getsource(fn), path

    def test_and_nothing_else(self):
        """One request of another kind on these threads and a stop waits
        for it, which is what they are there to prevent."""
        calls = {}
        for path in sorted(pathlib.Path(fws.__file__).parent.rglob("*.py")):
            found = len(re.findall(r"(?<!def )on_a_stop_thread\(",
                                   path.read_text()))
            if found:
                calls[path.name] = found
        assert calls == {"app.py": 1, "control_api.py": 1,
                         "programs_api.py": 1}

    def test_the_pool_is_the_stops_alone(self):
        """Neither the event loop's own pool nor the framework's, and not
        the one a tool is switched off on."""
        async def main():
            loop = asyncio.get_running_loop()
            ours = await on_a_stop_thread(threading.current_thread)
            theirs = await loop.run_in_executor(
                None, threading.current_thread)
            tool = await on_a_tool_off_thread(threading.current_thread)
            return ours.name, theirs.name, tool.name

        ours, theirs, tool = asyncio.run(main())
        assert ours.startswith("fws-stop")
        assert not theirs.startswith("fws-stop")
        assert tool.startswith("fws-tool-off")
        assert stopping._stop_threads._max_workers == STOP_THREADS
        assert stopping._tool_off_threads._max_workers == TOOL_OFF_THREADS
        assert stopping._tool_off_threads is not stopping._stop_threads

    def test_switching_the_sander_off_has_the_other_threads(self, client):
        found = {path: fn for path, fn in _route_functions(app_mod.app.routes)
                 if path.endswith("/sander/off")}
        assert sorted(found) == ["/api/v1/sanding/sander/off"]
        fn = found["/api/v1/sanding/sander/off"]
        assert inspect.iscoroutinefunction(fn)
        assert "on_a_tool_off_thread(now)" in inspect.getsource(fn)
        calls = {}
        for path in sorted(pathlib.Path(fws.__file__).parent.rglob("*.py")):
            n = len(re.findall(r"(?<!def )on_a_tool_off_thread\(",
                               path.read_text()))
            if n:
                calls[path.name] = n
        assert calls == {"sanding_api.py": 1}

    def test_the_heartbeat_runs_on_no_thread_at_all(self, client):
        """It is a coroutine with nothing in it to wait for: answered by
        the event loop itself."""
        found = {path: fn for path, fn in _route_functions(app_mod.app.routes)
                 if path.endswith("/control/heartbeat")}
        assert sorted(found) == ["/api/v1/control/heartbeat"]
        fn = found["/api/v1/control/heartbeat"]
        assert inspect.iscoroutinefunction(fn)
        assert "await" not in inspect.getsource(fn)
