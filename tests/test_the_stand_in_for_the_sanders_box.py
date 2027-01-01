"""The stand-in for a sander's box that ships in `fws.testing`.

What is pinned: it speaks what `fws/onrobot.py` speaks (the two commands
and the feed), it keeps what a real box was seen to keep (the speed last
set, after a stop), each scenario switch does what its name says, and the
way `docs/testing.md` puts it behind a simulated gateway works.
"""
from __future__ import annotations

import pathlib
import time

import pytest

from fws import onrobot
from fws.testing import FakeSanderBox

START = "/api/dc/sdr/start/0/{}"
STOP = "/api/dc/sdr/stop/0"


@pytest.fixture
def box():
    with FakeSanderBox(feed_interval_s=0.03) as b:
        yield b


def _link(box, **kw):
    return onrobot.OnRobotSander(box.host, box.port, **kw)


def _values(box):
    return box.message()["devices"][0]["variable"]


def _until(what, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.02)
    return False


class TestTheBox:
    def test_it_takes_the_two_commands_and_keeps_them_in_order(self, box):
        link = _link(box, feed=False)
        assert (box.running, box.rpm, box.set_rpm) == (False, 0, 0)
        link.start(3000)
        assert (box.running, box.rpm, box.set_rpm) == (True, 3000, 3000)
        link.start(4000)                             # a new speed, running
        assert (box.running, box.rpm, box.set_rpm) == (True, 4000, 4000)
        link.stop()
        assert (box.running, box.rpm) == (False, 0)
        assert box.calls == [START.format(3000), START.format(4000), STOP]

    def test_after_a_stop_the_feed_still_names_the_speed_last_set(self, box):
        """As a Sander of firmware 2.0.2 was seen to (the class's own
        docstring has the measurement)."""
        link = _link(box, feed=False)
        link.start(4000)
        link.stop()
        v = _values(box)
        assert v["target_rpm"] == 4000 and box.set_rpm == 4000
        assert v["current_rpm"] == 0
        assert (v["motor_stopped"], v["motor_running"]) == (True, False)

    def test_its_feed_is_what_the_gateways_own_client_reads(self, box):
        link = _link(box)
        try:
            assert _until(lambda: link.status()["fresh"])
            st = link.status()
            assert st["stopped"] is True and st["running"] is False
            assert st["firmware"] == "2.0.2"
            link.start(4000)
            st = link.wait_for(lambda s: s.get("running"), 2.0)
            assert st["running"] is True and st["current_rpm"] == 4000
            told = time.monotonic()
            link.stop()
            st, stands = link.wait_stopped(told, 2.0)
            assert stands is True and st["target_rpm"] == 4000
        finally:
            link.close()

    def test_it_stands_at_once_unless_it_is_given_a_run_down(self, box):
        """With one, its flags are at once what a real box's were seen to
        be while the speed still read 1939 and 3689 rpm: stopped, not
        running, and neither ramping flag. Only the speed falls."""
        link = _link(box, feed=False)
        link.start(4000)
        box.run_down_s = 0.4
        link.stop()
        v = _values(box)
        assert v["motor_running"] is False           # at once, as recorded
        assert v["motor_stopped"] is True
        assert 0 < v["current_rpm"] <= 4000 and v["target_rpm"] == 4000
        assert v["motor_ramping_down"] is False
        assert v["motor_ramping_up"] is False
        assert box.running is False and 0 < box.rpm <= 4000
        assert _until(lambda: _values(box)["current_rpm"] == 0, 1.0)
        assert _values(box)["motor_stopped"] is True and box.rpm == 0

    def test_a_start_ends_a_run_down(self, box):
        link = _link(box, feed=False)
        link.start(4000)
        box.run_down_s = 5.0
        link.stop()
        link.start(2000)
        assert (box.running, box.rpm) == (True, 2000)
        assert _values(box)["motor_stopped"] is False

    def test_a_second_stop_does_not_start_the_run_down_again(self, box):
        link = _link(box, feed=False)
        link.start(4000)
        box.run_down_s = 5.0
        link.stop()
        time.sleep(0.1)
        before = box.rpm
        link.stop()
        assert 0 < box.rpm <= before < 4000

    def test_it_can_refuse_its_commands(self, box):
        link = _link(box, feed=False)
        link.start(3000)
        box.answer_commands = False
        with pytest.raises(onrobot.SanderLinkError, match="503"):
            link.stop()
        assert box.calls[-1] == STOP                 # it saw the command
        assert (box.running, box.rpm) == (True, 3000)

    def test_a_path_it_does_not_know_is_not_carried_out(self, box):
        link = _link(box, feed=False)
        for path in ("api/dc/sdr/start/0", "api/dc/sdr/start/0/fast",
                     "api/dc/sdr/halt/0", "api/dc/other"):
            with pytest.raises(onrobot.SanderLinkError, match="404"):
                link._get(path)
        assert box.running is False
        assert len(box.calls) == 4                   # and it kept them

    def test_a_command_for_another_device_is_not_carried_out(self, box):
        other = onrobot.OnRobotSander(box.host, box.port, device_id=1,
                                      feed=False)
        with pytest.raises(onrobot.SanderLinkError, match="404"):
            other.start(3000)
        _link(box, feed=False).start(3000)
        with pytest.raises(onrobot.SanderLinkError, match="404"):
            other.stop()
        assert (box.running, box.rpm) == (True, 3000)

    def test_a_box_can_hold_another_device_than_the_first(self):
        with FakeSanderBox(device_id=2) as box:
            link = onrobot.OnRobotSander(box.host, box.port, device_id=2,
                                         feed=False)
            link.start(3000)
            assert box.running is True
            assert link.feed_message(box.message()) is True
            assert box.message()["devices"][0]["deviceId"] == 2

    def test_a_paused_feed_keeps_its_connection_and_says_nothing(self, box):
        link = _link(box)
        try:
            assert _until(lambda: link.status()["fresh"])
            box.feed_paused = True
            time.sleep(0.5)
            st = link.status(max_age_s=0.3)
            assert st["fresh"] is False and st["age_s"] >= 0.3
            assert st["feed"] == "connected"
            box.feed_paused = False
            assert _until(lambda: link.status(max_age_s=0.3)["fresh"])
        finally:
            link.close()

    def test_its_faults_and_its_warning_are_the_tests_to_set(self, box):
        box.error_flags, box.warning = 0x009, 32
        v = _values(box)
        assert (v["error_flags"], v["warning"]) == (0x009, 32)

    def test_closed_it_is_off_the_network(self, box):
        link = _link(box, feed=False)
        box.close()
        box.close()                                  # twice is fine
        with pytest.raises(onrobot.SanderLinkError, match="did not answer"):
            link.stop()

    def test_two_boxes_do_not_share_a_port(self):
        with FakeSanderBox() as one, FakeSanderBox() as two:
            assert one.port != two.port and one.host == "127.0.0.1"
            assert one.feed_interval_s == 0.1        # about ten a second


def _the_example_in_the_docs() -> str:
    page = (pathlib.Path(__file__).parent.parent / "docs" / "testing.md"
            ).read_text(encoding="utf-8")
    section = page.split("\n## A sander on the network\n", 1)[1]
    return section.split("```python\n", 1)[1].split("```", 1)[0]


class TestBehindASimulatedGateway:
    def test_the_example_in_the_docs_runs(self):
        """`docs/testing.md`, "A sander on the network": a gateway on the
        simulator is given the box's address, switches the sander on and
        off, and both are confirmed from the feed. The example's own
        asserts are the test."""
        source = _the_example_in_the_docs()
        assert "FakeSanderBox() as box" in source
        assert source.count("assert ") == 3
        exec(compile(source, "docs/testing.md", "exec"), {})
