"""`fws --simulator`: a working gateway with no hardware."""
from __future__ import annotations

import contextlib
import os
import pathlib
import socket
import subprocess
import sys
import types

import pytest

from fws import cli


class TestSimulatorFlag:
    def test_the_flag_exists_under_both_names(self):
        p = cli.build_parser()
        assert p.parse_args(["--simulator"]).simulator is True
        assert p.parse_args(["--sim"]).simulator is True
        assert p.parse_args([]).simulator is False

    def test_help_leads_with_it(self):
        """--help mentions the simulator flag."""
        assert "--simulator" in cli.build_parser().format_help()

    def test_the_banner_says_no_robot_is_connected(self):
        """The banner must make clear no robot is connected."""
        assert "SIMULATOR" in cli.SIM_BANNER
        assert "No robot is connected" in cli.SIM_BANNER
        assert "nothing will move" in cli.SIM_BANNER


class TestSimulatorWiring:
    """Verify the simulator's config wiring."""

    def test_check_mode_starts_a_simulator_and_points_the_gateway_at_it(
            self, capsys):
        rc = cli.main(["--simulator", "--check"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "SIMULATOR" in out
        assert "configuration OK" in out
        # The gateway must be pointed at loopback, not the default robot IP.
        assert "192.168.57.2" not in out, (
            "simulator mode left the gateway aimed at a real controller")
        assert "127.0.0.1" in out

    def test_every_port_override_is_a_real_settings_key(self):
        """A typo here would silently leave one channel aimed at the robot."""
        from fws import config as config_mod
        robot = config_mod.load().robot
        for key in ("ip", "rpc_port", "telemetry_port",
                    "upload_port", "download_port"):
            assert hasattr(robot, key), f"robot.{key} is not a settings field"

    def test_the_simulator_serves_a_real_api(self):
        """End to end: the fake answers the gateway's own routes."""
        from fastapi.testclient import TestClient

        from fws import app as app_mod
        from fws import config as config_mod
        from fws.testing.fake_controller import FakeController

        sim = FakeController()
        sim.start()
        try:
            settings = config_mod.load(**{
                "robot.ip": sim.host,
                "robot.rpc_port": sim.rpc_port,
                "robot.telemetry_port": sim.stream_port,
                "robot.upload_port": sim.upload_port,
                "robot.download_port": sim.download_port,
            })
            app_mod.create_app(settings)
            with TestClient(app_mod.app) as c:
                assert c.get("/api/v1/system/version").status_code == 200
                st = c.get("/api/v1/state")
                assert st.status_code == 200
                assert len(st.json()["joints"]) == 6
                up = c.put("/api/v1/programs/sim.lua",
                           json={"content": "WaitMs(1)\n", "overwrite": True})
                assert up.status_code == 200
        finally:
            sim.stop()


class TestTheArmItMoves:
    """`--arm` picks the FR arm the simulator moves; FR5 by default."""

    def test_the_default_is_the_fr5(self, capsys):
        assert cli.main(["--simulator", "--check"]) == 0
        assert "simulator        FR5 (measured chain)" in capsys.readouterr().out

    def test_an_fr20(self, capsys):
        assert cli.main(["--simulator", "--arm", "fr20", "--check"]) == 0
        assert "simulator        FR20 (measured chain)" in capsys.readouterr().out

    def test_an_arm_known_only_from_its_published_lengths_says_so(
            self, capsys):
        assert cli.main(["--simulator", "--arm", "fr10", "--check"]) == 0
        assert ("simulator        FR10 (published lengths, not measured)"
                in capsys.readouterr().out)

    def test_an_unknown_arm_is_refused_before_anything_starts(self, capsys):
        assert cli.main(["--simulator", "--arm", "fr99", "--check"]) == 2
        err = capsys.readouterr().err
        assert "--arm" in err and "fr99" in err and "fr20" in err


class TestBothUploadRoutesExplainThemselves:
    """Both Lua upload routes must explain a rejection, not return a bare -1."""

    def test_a_rejected_program_upload_is_422_not_502(self, fake):
        from fastapi.testclient import TestClient

        from fws import app as app_mod
        from fws import config as config_mod
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port,
        }))
        with TestClient(app_mod.app) as c:
            r = c.put("/api/v1/programs/bad.lua",
                      json={"content": "NoSuchThing(1)\n", "overwrite": True})
            assert r.status_code == 422, "a compiler rejection is not a 502"
            d = r.json()["detail"]
            assert "compiler rejected" in d["message"]
            assert "overwritten" in d["file_state"], (
                "the caller must be told the old program is gone")

    @pytest.mark.parametrize("route", ["/api/v1/programs/x.lua",
                                       "/api/v1/files/lua/x.lua"])
    def test_a_valid_program_succeeds_on_both(self, fake, route):
        from fastapi.testclient import TestClient

        from fws import app as app_mod
        from fws import config as config_mod
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port,
        }))
        with TestClient(app_mod.app) as c:
            r = c.put(route, json={"content": "WaitMs(1)\n", "overwrite": True})
            assert r.status_code == 200


@pytest.fixture
def started(monkeypatch):
    """Every simulator and Modbus device that is started while the test
    runs. Whatever the test finds, none of them is left up after it."""
    from fws.testing.fake_controller import FakeController
    from fws.testing.fake_modbus import FakeModbusDevice
    seen = []
    for cls in (FakeController, FakeModbusDevice):
        def start(self, _start=cls.start):
            seen.append(self)
            return _start(self)
        monkeypatch.setattr(cls, "start", start)
    yield seen
    for thing in seen:
        thing.stop()


def _listens_here(port: int) -> bool | None:
    """Whether a listening socket on the port belongs to this process.
    None where that cannot be read (no /proc, so not on Linux)."""
    try:
        rows = [line.split() for line in
                pathlib.Path("/proc/net/tcp").read_text().splitlines()[1:]]
        with contextlib.suppress(OSError):       # a host without IPv6
            rows += [line.split() for line in
                     pathlib.Path("/proc/net/tcp6").read_text().splitlines()[1:]]
        # local address, state (0A is LISTEN) and inode of each socket
        inodes = {r[9] for r in rows
                  if r[3] == "0A" and int(r[1].rsplit(":", 1)[1], 16) == port}
        mine = set()
        for fd in os.listdir("/proc/self/fd"):
            with contextlib.suppress(OSError):   # closed while we looked
                mine.add(os.readlink(f"/proc/self/fd/{fd}"))
    except OSError:
        return None
    return any(f"socket:[{inode}]" in mine for inode in inodes)


def _still_listening(started) -> list[str]:
    """Which of them still take a connection.

    A port number is not the thing that had it. With several test processes
    at work, another of them can be given the number a stopped simulator has
    just freed, and a connection to it is then taken by a stranger. So a
    port that takes a connection counts only when the socket listening on
    it belongs to this process."""
    up = []
    for thing in started:
        port = getattr(thing, "rpc_port", None) or thing.port
        try:
            socket.create_connection((thing.host, port), timeout=0.5).close()
        except OSError:
            continue
        if _listens_here(port) is False:
            continue
        up.append(f"{type(thing).__name__} on port {port}")
    return up


#: A process of its own that listens on a port, prints the number and waits.
_A_STRANGER = (
    "import socket, sys\n"
    "s = socket.socket()\n"
    "s.bind(('127.0.0.1', 0))\n"
    "s.listen()\n"
    "print(s.getsockname()[1], flush=True)\n"
    "sys.stdin.read()\n")


class TestAPortNumberIsNotTheSimulator:
    """`_still_listening` is asked right after a stop. With several test
    processes at work, another of them can be given the port number the
    simulator has just freed: it happened 48, 65 and 108 ms after the stop
    in 1200 runs beside the whole suite, each time with the simulator's own
    socket closed and another test process listening. A connection to that
    number then reaches a stranger, and the check blamed a simulator that
    had stopped."""

    def test_a_port_another_process_took_is_not_ours(self):
        stranger = subprocess.Popen(
            [sys.executable, "-c", _A_STRANGER],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            port = int(stranger.stdout.readline())
            stopped = types.SimpleNamespace(host="127.0.0.1", port=port)
            socket.create_connection(("127.0.0.1", port), timeout=2).close()
            assert _still_listening([stopped]) == []
        finally:
            stranger.kill()
            stranger.wait()
            stranger.stdin.close()
            stranger.stdout.close()

    def test_a_port_this_process_listens_on_is(self):
        with socket.socket() as mine:
            mine.bind(("127.0.0.1", 0))
            mine.listen()
            port = mine.getsockname()[1]
            running = types.SimpleNamespace(host="127.0.0.1", port=port)
            assert _still_listening([running]) == [
                f"SimpleNamespace on port {port}"]

    def test_a_port_nobody_listens_on_is_not(self):
        with socket.socket() as gone:
            gone.bind(("127.0.0.1", 0))
            port = gone.getsockname()[1]
        stopped = types.SimpleNamespace(host="127.0.0.1", port=port)
        assert _still_listening([stopped]) == []


class TestWhatTheFlagStartedEndsWithTheCall:
    """`--simulator` starts a simulator, and without a config file a Modbus
    device, before the settings are read. A call that returns without
    serving must stop both. As a command it made no difference, the process
    ended; a program that calls main() goes on, and so does this suite, where
    each such call left three threads and a Modbus server for the rest of
    the run."""

    @pytest.mark.parametrize("argv, code", [
        (["--simulator", "--check"], 0),
        (["--simulator", "--print-config"], 0),
        (["--simulator", "--port", "0"], 2),       # the settings do not load
    ])
    def test_a_call_that_returns_early_stops_both(
            self, started, capsys, argv, code):
        assert cli.main(argv) == code
        assert len(started) == 2, "a simulator and its Modbus device"
        assert _still_listening(started) == []

    def test_so_does_one_with_a_config_file_that_is_not_there(
            self, started, capsys, tmp_path):
        """With a config file no Modbus device is added; the simulator is
        started all the same, before the file is looked for."""
        rc = cli.main(["--simulator", "--config", str(tmp_path / "no.toml")])
        assert rc == 2
        assert len(started) == 1
        assert _still_listening(started) == []

    def test_so_does_a_start_that_is_refused(
            self, started, capsys, monkeypatch):
        monkeypatch.setattr("fws.config.Settings.check_safe_to_start",
                            lambda self: ["a deliberate problem"])
        assert cli.main(["--simulator"]) == 3
        assert len(started) == 2
        assert _still_listening(started) == []

    def test_a_server_that_ends_stops_both_as_before(
            self, started, capsys, monkeypatch):
        import uvicorn
        up_while_serving = []
        monkeypatch.setattr(
            uvicorn, "run",
            lambda *a, **kw: up_while_serving.extend(_still_listening(started)))
        assert cli.main(["--simulator"]) == 0
        assert len(up_while_serving) == 2, "both are up while it serves"
        assert _still_listening(started) == []

    def test_a_server_that_fails_stops_both_as_before(
            self, started, capsys, monkeypatch):
        import uvicorn

        def fail(*a, **kw):
            raise OSError("address already in use")
        monkeypatch.setattr(uvicorn, "run", fail)
        with pytest.raises(OSError):
            cli.main(["--simulator"])
        assert len(started) == 2
        assert _still_listening(started) == []


class TestVersionFlag:
    def test_it_prints_the_installed_version_and_exits(self, capsys):
        import re

        import pytest

        from fws.cli import build_parser

        with pytest.raises(SystemExit) as stop:
            build_parser().parse_args(["--version"])
        assert stop.value.code == 0
        assert re.fullmatch(r"fws \d+\.\d+\.\d+\S*\n", capsys.readouterr().out)
