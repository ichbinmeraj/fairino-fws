"""What the gateway says it last told the sander, after a stop.

A sander on an output of the controller cannot be read back, so "is it
running?" is answered from what the gateway last commanded. The stop
routine switches the sander off without passing through the sander's own
routes, and GET /sanding/sander is where that reaches the record.

It used to look for a stop in the audit log: any entry since the "on"
whose name ends in "stop", among the latest two hundred. Four things have
such a name and switch nothing off: the end of a telemetry recording, the
end of a hand-guided recording, POST /execution/stop and a stop-class
command through the invoker. After each of them the gateway said "off" of
a sander it had started and nothing had stopped. A stop more than two
hundred entries back was not seen, a stop that leaves the sander's output
alone counted as one that switches it off, and the record gave the time
of the question as the time of the stop.

Now the driver counts the runs of the stop routine
(RobotDriver.safe_stops_begun) and an "on" notes how many had begun when
it was let through. What became of a run's command for the sander, and
what the record says where it was not taken, is in
tests/test_the_sanders_record_follows_what_a_stop_did.py.

Everything here runs against the simulator, and the sander on the network
is the stand-in for its box (fws.testing.FakeSanderBox). No sander was
switched.
"""
from __future__ import annotations

import shutil
import threading
import time

import pytest
from fastapi.testclient import TestClient

from fws import access
from fws import app as app_mod
from fws import config as config_mod
from fws.sanding import SandingHardware
from fws.testing import FakeSanderBox

API = "/api/v1"
P = f"{API}/sanding"
OUTPUT = 3
ON = {"confirm": True}


def _gateway(fake, data_dir, *, safe_outputs=(OUTPUT,), **over) -> TestClient:
    settings = config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(data_dir),
        "safety.require_lease_for_writes": True,
        **over,
    })
    settings.safety.safe_outputs = tuple(
        config_mod.SafeOutput(kind="digital", index=i, name="sander")
        for i in safe_outputs)
    app_mod.create_app(settings)
    return TestClient(app_mod.app)


def _lease(c, *domains):
    r = c.post(f"{API}/control", json={"client_id": "test",
                                       "domains": list(domains)})
    assert r.status_code == 201, r.text
    return {"X-FWS-Control-Token": r.json()["token"]}


def _a_sander_on_an_output(c):
    """The hardware profile of a sander on digital output 3, and the lease
    its "on" needs. Returns the lease's header."""
    hw = SandingHardware(
        compliance="active_flange", device="test flange",
        force_min_n=5, force_max_n=100, stroke_mm=35, tool_mass_kg=5.2,
        robot_payload_kg=20, pad_diameter_mm=127, orbit_mm=5,
        speed_min_rpm=1000, speed_max_rpm=10000,
        sander_output={"kind": "digital", "index": OUTPUT})
    h = _lease(c, "config", "motion", "program")
    r = c.put(f"{P}/hardware", headers=h, json={
        "hardware": hw.model_dump(), "confirm": True, "reason": "test setup"})
    assert r.status_code == 200, r.text
    return h


def _a_sander_on_the_network(c, port):
    hw = SandingHardware(
        compliance="robot_ft", device="OnRobot Sander",
        force_min_n=5, force_max_n=100, tool_mass_kg=3,
        pad_diameter_mm=127, orbit_mm=5,
        speed_min_rpm=1000, speed_max_rpm=10000,
        sander_link={"host": "127.0.0.1", "port": port})
    h = _lease(c, "config", "motion")
    r = c.put(f"{P}/hardware", headers=h, json={
        "hardware": hw.model_dump(), "confirm": True, "reason": "test setup"})
    assert r.status_code == 200, r.text
    end = time.monotonic() + 3.0
    while time.monotonic() < end:
        live = c.get(f"{P}/sander").json()["live"]
        if live and live["fresh"]:
            return h
        time.sleep(0.05)
    raise AssertionError("the sander's feed never answered")


def _switch_on(c, h, **body):
    r = c.post(f"{P}/sander/on", headers=h, json={**ON, **body})
    assert r.status_code == 200, r.text


def _the_output(fake):
    """What the simulator was last told about the sander's output: 1 or 0.
    The output itself cannot be asked; this is every SetDO for it, in the
    order they came."""
    told = [x[1][1] for x in fake.calls
            if x[0] == "SetDO" and x[1][0] == OUTPUT]
    assert told, "the sander's output was never set"
    return told[-1]


def _sander(c):
    r = c.get(f"{P}/sander")
    assert r.status_code == 200, r.text
    return r.json()


def _until(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def _sets(fake, value):
    """How often the simulator was told to set the sander's output so."""
    return sum(1 for x in fake.calls
               if x[0] == "SetDO" and tuple(x[1][:2]) == (OUTPUT, value))


@pytest.fixture
def cell(fake, tmp_path):
    """A running gateway with a sander on output 3, which is among the
    safe outputs, switched on. Yields the client and the lease's header."""
    with _gateway(fake, tmp_path) as c:
        # Hand-guiding is refused until the arm's status is known.
        assert _until(lambda: c.get(f"{API}/state").json().get("joints"))
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        assert _the_output(fake) == 1
        assert _sander(c)["last_command"]["commanded"] == "on"
        yield c, h


# --------------------------------------------------------------------------
# Four things whose record ends in "stop" and that switch nothing off.
# --------------------------------------------------------------------------

def _a_recording_ends(c, h, fake):
    r = c.post(f"{API}/recordings/start", headers=h, json={"name": "run"})
    assert r.status_code == 201, r.text
    r = c.post(f"{API}/recordings/finish", headers=h)
    assert r.status_code == 200, r.text
    return "recording.stop"


def _a_hand_guided_recording_ends(c, h, fake):
    r = c.put(f"{API}/robot/mode", headers=h,
              json={"mode": "manual", "confirm": True})
    assert r.status_code == 200, r.text
    r = c.post(f"{API}/handguide/enter", headers=h, json={"confirm": True})
    assert r.status_code == 200, r.text
    r = c.post(f"{API}/handguide/recordings", headers=h, json={"name": "demo"})
    assert r.status_code == 201, r.text
    time.sleep(0.2)
    r = c.post(f"{API}/handguide/recordings/finish", headers=h)
    assert r.status_code == 200, r.text
    assert c.post(f"{API}/handguide/exit", headers=h).status_code == 200
    return "handguide.record.stop"


def _the_program_card_stops_a_program(c, h, fake):
    r = c.post(f"{API}/execution/stop")
    assert r.status_code == 200, r.text
    return "execution.stop"


def _a_stop_class_command_goes_through_the_invoker(c, h, fake):
    r = c.post(f"{API}/invoke/StopMotion", json={})
    assert r.status_code == 200, r.text
    return "invoke.stop"


NOT_THE_ROUTINE = [
    pytest.param(_a_recording_ends, id="the end of a recording"),
    pytest.param(_a_hand_guided_recording_ends,
                 id="the end of a hand-guided recording"),
    pytest.param(_the_program_card_stops_a_program,
                 id="the stop on the program card"),
    pytest.param(_a_stop_class_command_goes_through_the_invoker,
                 id="a stop-class command through the invoker"),
]


class TestWhatSwitchesNothingOff:
    @pytest.mark.parametrize("it_happens", NOT_THE_ROUTINE)
    def test_leaves_the_sander_on_in_the_record(self, cell, fake,
                                                it_happens):
        c, h = cell
        action = it_happens(c, h, fake)
        # The premise: it is in the audit log under a name that ends in
        # "stop", after the "on", and the sander's output was left alone.
        names = [e["action"] for e in app_mod.audit.recent(200)]
        assert action in names
        assert names.index(action) < names.index("sanding.sander.on")
        assert _the_output(fake) == 1
        s = _sander(c)
        assert s["last_command"]["commanded"] == "on"
        assert s["last_command"]["by"] != "a gateway stop"
        assert s["state"] == {
            "value": "on", "at_rest": None,
            "source": "commanded by the gateway, not read back"}

    def test_a_sander_on_the_network_too(self, fake, tmp_path):
        box = FakeSanderBox(feed_interval_s=0.03)
        try:
            c = _gateway(fake, tmp_path, safe_outputs=())
            h = _a_sander_on_the_network(c, box.port)
            _switch_on(c, h, speed_rpm=3000)
            assert c.post(f"{API}/execution/stop").status_code == 200
            assert not [p for p in box.calls if "/sdr/stop/" in p]
            assert box.rpm == 3000
            assert _sander(c)["last_command"]["commanded"] == "on"
            # And the routine does switch it, at the box and in the record.
            assert c.post(f"{API}/motion/stop").status_code == 200
            assert _until(lambda: box.rpm == 0)
            last = _sander(c)["last_command"]
            assert (last["commanded"], last["by"]) == (
                "off", "a gateway stop")
        finally:
            box.close()


# --------------------------------------------------------------------------
# The stop routine, from wherever it is run.
# --------------------------------------------------------------------------

def _the_open_stop_route(c, h):
    assert c.post(f"{API}/motion/stop").status_code == 200


def _the_safety_stop_route(c, h):
    assert c.post(f"{API}/safety/stop",
                  params={"reason": "test"}).status_code == 200


def _the_lease_watchdog(c, h):
    token = h["X-FWS-Control-Token"]
    lease = next(x for x in app_mod.control._leases.values()
                 if x.token == token)
    app_mod._on_lease_lapse("lease expired without renewal", lease)


THE_ROUTINE = [
    pytest.param(_the_open_stop_route, id="POST /motion/stop"),
    pytest.param(_the_safety_stop_route, id="POST /safety/stop"),
    pytest.param(_the_lease_watchdog, id="the lease watchdog"),
]


class TestTheStopRoutine:
    @pytest.mark.parametrize("stop", THE_ROUTINE)
    def test_switches_the_sander_off_in_the_record(self, cell, fake, stop):
        c, h = cell
        stop(c, h)
        assert _the_output(fake) == 0
        s = _sander(c)
        assert s["last_command"]["commanded"] == "off"
        assert s["last_command"]["by"] == "a gateway stop"
        assert s["state"]["value"] == "off"

    def test_however_much_was_recorded_since(self, cell, fake):
        c, h = cell
        _the_open_stop_route(c, h)
        for i in range(201):
            app_mod.audit.record("io.digital.set", index=9, value=i % 2)
        assert "motion.stop" not in [
            e["action"] for e in app_mod.audit.recent(200)]
        assert _sander(c)["last_command"]["commanded"] == "off"

    def test_the_record_says_when_the_stop_began(self, cell, fake):
        c, h = cell
        before = time.time()
        _the_open_stop_route(c, h)
        after = time.time()
        time.sleep(0.3)                 # nobody asks about the sander yet
        last = _sander(c)["last_command"]
        assert last["commanded"] == "off"
        assert before <= last["at"] <= after

    def test_a_stop_before_the_on_leaves_it_on(self, fake, tmp_path):
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _the_open_stop_route(c, h)
        _switch_on(c, h)
        for _ in range(2):
            s = _sander(c)
            assert s["last_command"]["commanded"] == "on"
            assert s["state"]["value"] == "on"
        assert _the_output(fake) == 1

    def test_a_stop_that_begins_while_the_on_is_on_its_way_is_the_later_one(
            self, fake, tmp_path):
        """The "on" has gone to the controller and is not answered yet. A
        stop comes: it waits for that answer, as it does for every command
        on the wire, and then makes the output safe. What the gateway last
        told the sander is "off"."""
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        fake.answer_late("SetDO", 0.3)
        answer: dict = {}
        on = threading.Thread(
            target=lambda: answer.update(r=c.post(
                f"{P}/sander/on", headers=h, json=ON)), daemon=True)
        on.start()
        try:
            assert _until(lambda: [x for x in fake.calls
                                   if x[0] == "SetDO"]), "the on never went"
            _the_open_stop_route(c, h)
        finally:
            on.join(20)
            fake.answer_late("SetDO", 0)
        assert "r" in answer, "the on was never answered"
        assert _the_output(fake) == 0
        last = _sander(c)["last_command"]
        assert (last["commanded"], last["by"]) == ("off", "a gateway stop")


    def test_a_stop_that_begins_as_the_on_is_about_to_go_keeps_it_back(
            self, fake, tmp_path, monkeypatch):
        """The "on" has the link and the driver has just looked for a stop
        and found none. Now one begins. It cannot send before the "on"
        gives the link back, so it would follow the "on" and switch the
        sander off, and the gateway would have counted it as a stop from
        before. The route looks once more after it has counted, and the
        "on" is not sent."""
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        d = app_mod.driver
        real = d.safe_stops_begun
        stop: dict = {}

        def counted_as_a_stop_begins():
            if "thread" not in stop:
                stop["thread"] = threading.Thread(
                    target=lambda: c.post(f"{API}/motion/stop"), daemon=True)
                stop["thread"].start()
                stop["began"] = _until(lambda: real()[0] == 1)
            return real()

        monkeypatch.setattr(d, "safe_stops_begun", counted_as_a_stop_begins)
        r = c.post(f"{P}/sander/on", headers=h, json=ON)
        stop["thread"].join(20)
        assert stop["began"], "the stop never began"
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "overtaken_by_stop"
        assert _sets(fake, 1) == 0
        assert _the_output(fake) == 0
        assert _sander(c)["last_command"]["commanded"] != "on"


class TestTheDriverCountsItsStopRoutines:
    def test_the_one_that_makes_the_outputs_safe_and_no_other(
            self, fake, tmp_path):
        c = _gateway(fake, tmp_path)
        d = app_mod.driver
        assert d.safe_stops_begun() == (0, None)
        # ProgramStop and StopMotion, inside a_stop: no output is driven.
        assert c.post(f"{API}/execution/stop").status_code == 200
        with d.a_stop():
            pass
        assert d.safe_stops_begun() == (0, None)
        before = time.time()
        assert c.post(f"{API}/motion/stop").status_code == 200
        after = time.time()
        runs, began = d.safe_stops_begun()
        assert runs == 1
        assert before <= began <= after
        assert c.post(f"{API}/motion/stop").status_code == 200
        assert d.safe_stops_begun()[0] == 2

    def test_a_run_counts_before_its_first_call_has_gone(self, fake,
                                                         tmp_path):
        c = _gateway(fake, tmp_path)
        d = app_mod.driver
        fake.answer_late("SetDO", 0.5)
        stop = threading.Thread(
            target=lambda: c.post(f"{API}/motion/stop"), daemon=True)
        stop.start()
        try:
            assert _until(lambda: d.safe_stops_begun()[0] == 1)
            # The output is not safe yet: the controller has not answered.
            assert stop.is_alive()
        finally:
            stop.join(20)
            fake.answer_late("SetDO", 0)


class TestOneNoteAtATime:
    """A stop has run and nobody has asked about the sander since. Now
    one client asks, and while the gateway finds that stop and writes
    down that it switched the sander off, another client switches the
    sander. That one is the later command, and it is what the record
    says in the end.

    The moment these tests take is the gateway asking the driver how
    the stops since left the sander's output
    (RobotDriver.safe_stop_left_output): it has read by then what the
    record says."""

    @pytest.fixture
    def as_the_gateway_looks(self, cell, fake, monkeypatch):
        """Call it with a request (method, path, its keywords) and with
        what that request sets the sander's output to. The next time the
        driver is asked how a stop left that output, the request is sent
        first and given 0.3 s. Returns what became of it: `sent`, whether
        it reached the controller, `answered`, whether it was answered
        within those 0.3 s, `r`, its answer, and its `thread`."""
        c, _ = cell
        d = app_mod.driver
        real = d.safe_stop_left_output
        seen: dict = {}

        def arm(method, path, value, **kw):
            def asked(kind, index):
                if "thread" not in seen:
                    sets = _sets(fake, value)
                    t = threading.Thread(
                        target=lambda: seen.update(
                            r=c.request(method, path, **kw)), daemon=True)
                    seen["thread"] = t
                    t.start()
                    seen["sent"] = _until(
                        lambda: _sets(fake, value) > sets)
                    t.join(0.3)
                    seen["answered"] = not t.is_alive()
                return real(kind, index)

            monkeypatch.setattr(d, "safe_stop_left_output", asked)
            return seen

        return arm

    def test_an_on_that_comes_meanwhile_stays(self, cell, fake,
                                              as_the_gateway_looks):
        c, h = cell
        _the_open_stop_route(c, h)
        assert _the_output(fake) == 0
        seen = as_the_gateway_looks("POST", f"{P}/sander/on", 1,
                                    headers=h, json=ON)
        assert c.get(f"{P}/sander").status_code == 200
        seen["thread"].join(20)
        assert seen["sent"], "the on never went to the controller"
        assert seen["r"].status_code == 200, seen["r"].text
        assert not seen["answered"], (
            "the on wrote its note while the gateway was looking for a "
            "stop")
        assert _the_output(fake) == 1
        s = _sander(c)
        assert s["last_command"]["commanded"] == "on"
        assert s["state"]["value"] == "on"

    def test_an_off_that_comes_meanwhile_is_the_one_on_record(
            self, cell, fake, as_the_gateway_looks):
        c, h = cell
        _the_open_stop_route(c, h)
        seen = as_the_gateway_looks("POST", f"{P}/sander/off", 0)
        asked = time.time()
        assert c.get(f"{P}/sander").status_code == 200
        seen["thread"].join(20)
        assert seen["sent"], "the off never went to the controller"
        assert seen["r"].status_code == 200, seen["r"].text
        last = _sander(c)["last_command"]
        assert last["commanded"] == "off"
        assert last["by"] != "a gateway stop"
        assert last["at"] >= asked


class TestAStopThatLeavesTheOutputAlone:
    @pytest.fixture(autouse=True)
    def _guards_back_on(self):
        yield
        access.set_full_access(False)

    def test_leaves_the_sander_on_in_the_record(self, fake, tmp_path):
        """With every guard standing aside a sander can be started on an
        output that no stop makes safe. A stop then leaves it running, and
        the record must not say that the stop switched it off."""
        c = _gateway(fake, tmp_path, safe_outputs=(),
                     **{"features.full_access": True})
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        _the_open_stop_route(c, h)
        assert _the_output(fake) == 1
        s = _sander(c)
        assert s["in_safe_outputs"] is False
        assert s["last_command"]["commanded"] == "on"
        assert s["state"]["value"] == "on"


class TestAcrossARestart:
    """A restart is a new process that reads the same files. Here it is a
    new gateway in the same process on a copy of the first one's files, so
    that nothing in memory carries over."""

    def test_a_stop_after_the_restart_reaches_the_record_from_before_it(
            self, fake, tmp_path):
        first, second = tmp_path / "a", tmp_path / "b"
        first.mkdir()
        c = _gateway(fake, first)
        h = _a_sander_on_an_output(c)
        # The gateway before had stopped once, and the "on" came after
        # that. What it had counted is not what the new one counts.
        _the_open_stop_route(c, h)
        _switch_on(c, h)
        shutil.copytree(first, second)
        c2 = _gateway(fake, second)
        # Before anybody has asked the new gateway about the sander.
        _the_open_stop_route(c2, None)
        assert _the_output(fake) == 0
        last = _sander(c2)["last_command"]
        assert (last["commanded"], last["by"]) == ("off", "a gateway stop")

    def test_the_stops_of_the_gateway_before_are_not_this_ones(
            self, fake, tmp_path):
        first, second = tmp_path / "a", tmp_path / "b"
        first.mkdir()
        c = _gateway(fake, first)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        shutil.copytree(first, second)
        _the_open_stop_route(c, h)      # after the copy: not in its files
        c2 = _gateway(fake, second)
        s = _sander(c2)
        assert s["last_command"]["commanded"] == "on"
        assert "before the gateway's last restart" in s["state"]["source"]
