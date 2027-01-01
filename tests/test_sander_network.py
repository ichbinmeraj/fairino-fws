"""The sander behind an OnRobot Compute Box, switched over the network.

The box here is the stand-in of `fws.testing` (fake_sander_box.py, which
says what it has from a real one): start and stop are plain GETs, and the
sander's state only comes back on a socket.io feed. Its own tests are in
test_the_stand_in_for_the_sanders_box.py.

What is pinned: a start is only sent to a sander the gateway can see, a
start is confirmed from the feed and not assumed, switching off needs
neither lease nor confirmation, and every gateway stop tells the box to stop
without waiting for it.
"""
from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from fws import app as app_mod
from fws import config as config_mod
from fws import onrobot, sanding_api, stopping
from fws.sanding import SandingHardware
from fws.testing import FakeSanderBox

P = "/api/v1/sanding"


@pytest.fixture
def box():
    # Three times the real feed's rate, so that the waits here are short.
    with FakeSanderBox(feed_interval_s=0.03) as b:
        yield b


def _client(fake, tmp_path):
    settings = config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        "safety.require_lease_for_writes": True,
    })
    app_mod.create_app(settings)
    return TestClient(app_mod.app)


def _lease(c, *domains):
    r = c.post("/api/v1/control", json={"client_id": "test",
                                        "domains": list(domains)})
    assert r.status_code == 201, r.text
    return {"X-FWS-Control-Token": r.json()["token"]}


def _setup(c, port, **over):
    hw = SandingHardware(
        compliance="robot_ft", device="OnRobot Sander",
        force_min_n=5, force_max_n=100, tool_mass_kg=3,
        pad_diameter_mm=127, orbit_mm=5,
        speed_min_rpm=1000, speed_max_rpm=10000,
        sander_link={"host": "127.0.0.1", "port": port}, **over)
    h = _lease(c, "config", "motion")
    r = c.put(f"{P}/hardware", headers=h, json={
        "hardware": hw.model_dump(), "confirm": True, "reason": "test setup"})
    assert r.status_code == 200, r.text
    return h


def _wait_live(c, want=True, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        s = c.get(f"{P}/sander").json()
        if bool(s["live"] and s["live"]["fresh"]) == want:
            return s
        time.sleep(0.05)
    raise AssertionError(f"feed never became fresh={want}")


class TestTheLink:
    def test_the_address_must_be_a_private_ipv4_literal(self):
        for bad in ("sander.local", "8.8.8.8", "fe80::1", ""):
            with pytest.raises(ValueError):
                onrobot.check_host(bad)
        assert onrobot.check_host("192.168.1.1") == "192.168.1.1"
        with pytest.raises(ValidationError):
            SandingHardware(sander_link={"host": "example.com"})

    def test_a_speed_the_box_would_refuse_is_never_sent(self, box):
        link = onrobot.OnRobotSander("127.0.0.1", box.port, feed=False)
        for rpm in (0, 999, 10001, 2500.5):
            with pytest.raises(onrobot.SanderLinkError):
                link.start(rpm)
        assert box.calls == []
        link.start(3000)
        assert box.calls == ["/api/dc/sdr/start/0/3000"]

    def test_frames_and_the_sanders_own_object_are_picked_out(self):
        assert onrobot.parse_frame("0{}")[0] == "open"
        assert onrobot.parse_frame("2")[0] == "ping"
        assert onrobot.parse_frame('42["message",{"a":1}]') == (
            "event", ["message", {"a": 1}])
        assert onrobot.parse_frame("42{broken")[0] == "other"
        other = {"devices": [{"deviceId": 0, "deviceType": 3, "variable": {}}]}
        assert onrobot.pick_sander(other, 0) is None
        assert onrobot.decode_errors(0x009) == ["rpm deviation", "temperature"]

    def test_only_what_the_feed_said_after_a_moment_says_it_stands(self, box):
        link = onrobot.OnRobotSander("127.0.0.1", box.port, feed=False)
        link.feed_message(box.message())             # it stands
        told = time.monotonic()
        st, stands = link.wait_stopped(told, 0.2)
        assert stands is False                       # nothing heard since
        assert st["fresh"] is True and st["stopped"] is True
        link.feed_message(box.message())
        st, stands = link.wait_stopped(told, 0.2)
        assert stands is True and st["stopped"] is True

    def test_a_sander_that_runs_after_that_moment_does_not_stand(self, box):
        link = onrobot.OnRobotSander("127.0.0.1", box.port, feed=False)
        link.start(3000)
        told = time.monotonic()
        link.feed_message(box.message())             # heard after: it runs
        t0 = time.monotonic()
        st, stands = link.wait_stopped(told, 0.2)
        assert stands is False and st["stopped"] is False
        assert time.monotonic() - t0 >= 0.2          # it waited its time

    def test_a_feed_that_was_never_heard_says_nothing(self, box):
        link = onrobot.OnRobotSander("127.0.0.1", box.port, feed=False)
        st, stands = link.wait_stopped(time.monotonic(), 0.1)
        assert stands is False and st["fresh"] is False

    def test_status_says_when_it_is_only_history(self, box):
        link = onrobot.OnRobotSander("127.0.0.1", box.port, feed=False)
        assert link.status()["fresh"] is False
        link.feed_message(box.message())
        assert link.status()["fresh"] is True
        assert link.status(max_age_s=0)["fresh"] is False


class TestRoutes:
    def test_start_is_confirmed_from_the_sanders_own_feed(
            self, fake, tmp_path, box):
        c = _client(fake, tmp_path)
        h = _setup(c, box.port)
        s = _wait_live(c)
        assert s["speed_control"] == "network"
        assert s["speed_range_rpm"] == [1000, 10000]
        r = c.post(f"{P}/sander/on", headers=h,
                   json={"speed_rpm": 4000, "confirm": True})
        assert r.status_code == 200, r.text
        assert r.json()["confirmed"] is True
        assert r.json()["live"]["target_rpm"] == 4000
        assert box.calls[-1] == "/api/dc/sdr/start/0/4000"

    def test_start_needs_confirm_a_lease_and_a_speed_in_range(
            self, fake, tmp_path, box):
        c = _client(fake, tmp_path)
        h = _setup(c, box.port)
        _wait_live(c)
        on = f"{P}/sander/on"
        assert c.post(on, headers=h, json={"speed_rpm": 4000}).status_code == 422
        assert c.post(on, headers=h, json={"confirm": True}).status_code == 422
        for rpm in (500, 12000, 4000.5):
            assert c.post(on, headers=h, json={
                "speed_rpm": rpm, "confirm": True}).status_code == 422
        assert c.post(on, json={"speed_rpm": 4000,
                                "confirm": True}).status_code in (401, 428)
        assert box.calls == []

    def test_a_sander_that_cannot_be_seen_is_not_started(
            self, fake, tmp_path, box):
        c = _client(fake, tmp_path)
        box.close()
        h = _setup(c, box.port)
        r = c.post(f"{P}/sander/on", headers=h,
                   json={"speed_rpm": 4000, "confirm": True})
        assert r.status_code == 503 and "not answering" in r.text
        ready = {i["id"]: i for i in c.get(f"{P}/readiness").json()["items"]}
        assert ready["sander_output"]["state"] == "blocked"

    def test_a_sander_reporting_a_fault_is_not_started(
            self, fake, tmp_path, box):
        box.error_flags = 0x008
        c = _client(fake, tmp_path)
        h = _setup(c, box.port)
        _wait_live(c)
        r = c.post(f"{P}/sander/on", headers=h,
                   json={"speed_rpm": 4000, "confirm": True})
        assert r.status_code == 409 and "temperature" in r.text
        assert box.calls == []

    def test_a_warning_is_handed_on_as_its_number(self, fake, tmp_path, box):
        """The box's feed has a number called `warning` beside its fault
        flags. A sander on firmware 2.0.2 read 32 there while it was off
        and reported no fault. What the number means is not documented, so
        the gateway hands it on as it came, and beside it what it would
        mean if the box used its fault flags for warnings: a guess, under a
        name that says so."""
        box.warning = 32
        c = _client(fake, tmp_path)
        _setup(c, box.port)
        live = _wait_live(c)["live"]
        assert live["warning"] == 32
        assert live["warning_guess"] == ["30 V supply"]
        assert live["error_flags"] == 0 and live["errors"] == []

    def test_a_warning_alone_does_not_refuse_a_start(
            self, fake, tmp_path, box):
        """The gateway refuses on a fault flag. It does not know what a
        warning means, so it shows the warning and leaves the decision to
        the person or the program that starts the sander."""
        box.warning = 32
        c = _client(fake, tmp_path)
        h = _setup(c, box.port)
        _wait_live(c)
        r = c.post(f"{P}/sander/on", headers=h,
                   json={"speed_rpm": 4000, "confirm": True})
        assert r.status_code == 200, r.text
        assert box.calls == ["/api/dc/sdr/start/0/4000"]

    def test_no_warning_has_no_guess(self, fake, tmp_path, box):
        c = _client(fake, tmp_path)
        _setup(c, box.port)
        live = _wait_live(c)["live"]
        assert live["warning"] == 0 and live["warning_guess"] == []

    @pytest.mark.parametrize("sent", ["supply low", True, 2.5, -32],
                             ids=["text", "yes", "fraction", "negative"])
    def test_a_warning_that_is_not_a_count_of_flags_gets_no_guess(
            self, fake, tmp_path, box, sent):
        box.warning = sent
        c = _client(fake, tmp_path)
        _setup(c, box.port)
        live = _wait_live(c)["live"]
        assert live["warning"] == sent and live["warning_guess"] == []

    def test_off_needs_no_lease_and_is_confirmed(self, fake, tmp_path, box):
        c = _client(fake, tmp_path)
        h = _setup(c, box.port)
        _wait_live(c)
        c.post(f"{P}/sander/on", headers=h,
               json={"speed_rpm": 3000, "confirm": True})
        r = c.post(f"{P}/sander/off")
        assert r.status_code == 200, r.text
        assert r.json()["result"] == "ok" and r.json()["confirmed"] is True
        assert box.calls[-1] == "/api/dc/sdr/stop/0" and box.rpm == 0

    def test_off_is_answered_when_the_sander_stands_not_three_seconds_later(
            self, fake, tmp_path, box):
        """The feed's `target_rpm` is the speed last set, and a stop does
        not bring it to 0 (FakeSanderBox). The "off" waited for that 0 until its
        three seconds were up, every time."""
        c = _client(fake, tmp_path)
        h = _setup(c, box.port)
        _wait_live(c)
        c.post(f"{P}/sander/on", headers=h,
               json={"speed_rpm": 3000, "confirm": True})
        t0 = time.monotonic()
        r = c.post(f"{P}/sander/off")
        took = time.monotonic() - t0
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["result"] == "ok" and body["confirmed"] is True
        assert body["live"]["stopped"] is True
        assert body["live"]["target_rpm"] == 3000
        assert took < 1.5, f"the off was answered after {took:.1f} s"

    def test_off_does_not_wait_for_the_pad_to_stand(
            self, fake, tmp_path, box):
        """The answer comes when the feed says "stopped", which is the
        box's word that it took the stop. This test used to wait for a
        feed that says so only when the pad stands, and a real box does
        not: on a cell its answer came 0.07 s after the request, at
        1939 rpm. What the answer then says of the pad is in
        tests/test_the_sander_is_at_rest_when_its_speed_reads_0.py."""
        c = _client(fake, tmp_path)
        h = _setup(c, box.port)
        _wait_live(c)
        c.post(f"{P}/sander/on", headers=h,
               json={"speed_rpm": 3000, "confirm": True})
        box.run_down_s = 30.0
        t0 = time.monotonic()
        r = c.post(f"{P}/sander/off")
        took = time.monotonic() - t0
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["result"] == "ok" and body["confirmed"] is True
        assert body["live"]["stopped"] is True
        assert 0 < body["live"]["current_rpm"] <= 3000
        assert took < 2.0, f"the off was answered after {took:.2f} s"

    def test_off_is_not_confirmed_by_what_the_feed_said_before_it(
            self, fake, tmp_path, box, monkeypatch):
        """The sander stands and its feed goes quiet. An "off" is sent and
        the box answers it. What the feed said before the command proves
        nothing about the sander after it."""
        monkeypatch.setattr(sanding_api, "SANDER_OFF_CONFIRM_S", 0.5)
        c = _client(fake, tmp_path)
        _setup(c, box.port)
        _wait_live(c)
        box.feed_paused = True
        time.sleep(0.2)                  # a message on its way has arrived
        t0 = time.monotonic()
        r = c.post(f"{P}/sander/off")
        took = time.monotonic() - t0
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["result"] == "ok"
        assert body["live"]["stopped"] is True       # the last it heard
        assert body["confirmed"] is False
        assert 0.5 <= took < 2.0, f"it waited {took:.1f} s for the feed"

    def test_every_gateway_stop_stops_the_sander(self, fake, tmp_path, box):
        c = _client(fake, tmp_path)
        h = _setup(c, box.port)
        _wait_live(c)
        c.post(f"{P}/sander/on", headers=h,
               json={"speed_rpm": 3000, "confirm": True})
        r = c.post("/api/v1/motion/stop")            # the open stop route
        assert r.status_code == 200, r.text
        assert "/api/dc/sdr/stop/0" in box.calls and box.rpm == 0
        assert c.get(f"{P}/sander").json()["last_command"]["commanded"] == "off"

    def test_a_running_sander_the_stop_cannot_reach_is_a_failed_stop(
            self, fake, tmp_path, box):
        c = _client(fake, tmp_path)
        h = _setup(c, box.port)
        _wait_live(c)
        c.post(f"{P}/sander/on", headers=h,
               json={"speed_rpm": 3000, "confirm": True})
        box.answer_commands = False
        out = stopping.safe_stop(app_mod.driver, ())
        assert str(out["results"]["SanderStop"]).startswith("error")
        assert "SanderStop" in out["failed"] and out["ok"] is False
        box.answer_commands = True                   # leave it switched off
        assert c.post(f"{P}/sander/off").json()["result"] == "ok"

    def test_a_box_that_is_off_does_not_fail_stops_of_an_idle_cell(
            self, fake, tmp_path, box):
        c = _client(fake, tmp_path)
        box.close()
        _setup(c, box.port)
        out = stopping.safe_stop(app_mod.driver, ())
        assert "SanderStop" not in out["failed"]
        assert "not reached" in out["results"]["SanderStop"]

    def test_a_silent_box_does_not_delay_the_stop(self, fake, tmp_path,
                                                  monkeypatch):
        slow = threading.Event()
        monkeypatch.setattr(stopping, "FIRST_ON_STOP",
                            [("Slow", lambda: slow.wait(5) and "ok")])
        monkeypatch.setattr(stopping, "FIRST_ON_STOP_WAIT_S", 0.2)
        _client(fake, tmp_path)
        t0 = time.monotonic()
        out = stopping.safe_stop(app_mod.driver, ())
        slow.set()
        assert time.monotonic() - t0 < 2.0
        assert out["results"]["Slow"].startswith("error: no answer")
        assert out["results"]["StopMotion"] == "ok"


class TestSanderStateSummary:
    def test_a_lost_link_is_unknown_never_off(self, fake, tmp_path, box):
        c = _client(fake, tmp_path)
        h = _setup(c, box.port)
        _wait_live(c)
        assert c.post(f"{P}/sander/on", headers=h, json={
            "speed_rpm": 4000, "confirm": True}).status_code == 200
        assert c.get(f"{P}/sander").json()["state"]["value"] == "on"
        box.close()                                  # the box drops off
        s = _wait_live(c, want=False, timeout=6.0)
        assert s["state"]["value"] == "unknown"
        assert "never read as off" in s["state"]["source"]
        assert s["state"]["last_command"] == "on"
