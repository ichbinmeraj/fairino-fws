"""Which requests get a line in the gateway's log.

The web server writes a line for every request. A cell's own programs read
the gateway many times a second, so nearly all of those lines are reads that
went well, and they push the rest out. On an FR20 cell the journal of the
gateway's computer reached back less than ten hours when it was read on
1 Jan 2027 (by the site's notes because of the request lines). Whether the
gateway had written anything the evening before, when a device's feed was
lost, could not be read there any more.

So a site can leave out the line of a request that is routine and went
well: `server.access_log = "changes"`. It is a setting a site turns on, and
not what a gateway does unless told. The lines are read by programs too: at
that cell a client looks through the last half minute of them before it
starts a program, to see whether a console page is open or another client
is reading. With no line for a read it would find nothing and take that for
quiet. So nothing changes under a site that did not ask for it.
"""
from __future__ import annotations

import ast
import contextlib
import io
import itertools
import json
import logging
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from fws import app as app_mod
from fws import cli, logsafe, request_log
from fws import config as config_mod
from fws.testing import harness

#: Routine, and answered well.
QUIET = [
    ("GET", "/api/v1/state", 200),
    ("GET", "/api/v1/robot/speed?fresh=1", 200),
    ("HEAD", "/api/v1/system/health", 200),
    ("OPTIONS", "/api/v1/control", 200),
    ("GET", "/console/js/main.js", 304),
    ("GET", "/console", 307),
    ("POST", "/api/v1/control/heartbeat", 200),
    ("POST", "/api/v1/control/heartbeat?ttl_s=5", 200),
]
#: Able to change something.
CHANGES = [
    ("POST", "/api/v1/execution/run", 200),
    ("POST", "/api/v1/motion/stop", 200),
    ("POST", "/api/v1/control", 201),
    ("PUT", "/api/v1/programs/a.lua", 200),
    ("PATCH", "/api/v1/zones/1", 200),
    ("DELETE", "/api/v1/control", 204),
    # Not the keep-alive: a path that only begins like it.
    ("POST", "/api/v1/control/heartbeat/x", 200),
]
#: Refused, or failed.
WENT_WRONG = [
    ("GET", "/api/v1/state", 503),
    ("GET", "/api/v1/no-such-route", 404),
    ("GET", "/api/v1/robot/payload", 401),
    ("HEAD", "/api/v1/system/health", 500),
    ("POST", "/api/v1/control/heartbeat", 404),
    ("POST", "/api/v1/execution/run", 428),
]


class TestWhichRequestsGetALine:
    @pytest.mark.parametrize("method,path,status", QUIET)
    def test_a_read_or_a_keep_alive_that_went_well_gets_none(
            self, method, path, status):
        assert not request_log.keeps("changes", method, path, status)

    @pytest.mark.parametrize("method,path,status", CHANGES)
    def test_a_request_that_can_change_something_gets_one(
            self, method, path, status):
        assert request_log.keeps("changes", method, path, status)

    @pytest.mark.parametrize("method,path,status", WENT_WRONG)
    def test_a_request_that_was_refused_or_failed_gets_one(
            self, method, path, status):
        assert request_log.keeps("changes", method, path, status)

    @pytest.mark.parametrize("method,path,status",
                             QUIET + CHANGES + WENT_WRONG)
    def test_all_is_every_request_and_off_is_none(self, method, path, status):
        assert request_log.keeps("all", method, path, status)
        assert not request_log.keeps("off", method, path, status)

    def test_a_method_in_small_letters_is_the_same_method(self):
        assert not request_log.keeps("changes", "get", "/api/v1/state", 200)
        assert request_log.keeps("changes", "post", "/api/v1/motion/stop", 200)


class TestTheSetting:
    def test_a_gateway_writes_every_request_unless_told(self):
        """As every version before this setting did. A program that reads
        the lines finds them after an update as it did before."""
        assert config_mod.load().server.access_log == "all"
        assert request_log.MODES[0] == "all"

    @pytest.mark.parametrize("word", request_log.MODES)
    def test_it_takes_each_of_the_three_words(self, word):
        got = config_mod.load(**{"server.access_log": word})
        assert got.server.access_log == word

    def test_and_no_other(self):
        with pytest.raises(ValidationError):
            config_mod.load(**{"server.access_log": "some"})

    def test_the_words_are_the_ones_the_module_knows(self):
        field = config_mod.ServerSettings.model_fields["access_log"]
        assert set(field.annotation.__args__) == set(request_log.MODES)


def _shown(out: str) -> str:
    """What the `access_log` line of the command's output says."""
    found = re.findall(r"^  access_log +(.*)$", out, re.M)
    assert len(found) == 1, f"{len(found)} access_log lines in:\n{out}"
    return found[0]


class TestWhereItIsShown:
    """A log with no line for a read can be taken for a gateway that nobody
    asked. So every place that shows the settings says which requests get a
    line: `fws --check`, the lines at a start, and
    `GET /api/v1/system/health`."""

    @pytest.mark.parametrize("mode", request_log.MODES)
    def test_the_summary_says_it_in_words(self, mode):
        settings = config_mod.load(**{"server.access_log": mode})
        said = settings.summary()["access_log"]
        assert said == request_log.SAYS[mode]
        assert dict(settings.summary_lines())["access_log"] == said

    def test_each_word_says_what_it_keeps(self):
        assert set(request_log.SAYS) == set(request_log.MODES)
        assert len(set(request_log.SAYS.values())) == len(request_log.MODES)
        for mode, said in request_log.SAYS.items():
            assert said.lower().startswith(mode), said
        assert "read" in request_log.SAYS["changes"]
        # Where every request is written, the line names the other word:
        # a site finds the setting where it looks at its own log.
        assert '"changes"' in request_log.SAYS["all"]

    def test_check_shows_it(self, capsys):
        assert cli.main(["--check"]) == 0
        assert _shown(capsys.readouterr().out) == request_log.SAYS["all"]

    def test_check_shows_what_the_file_asks_for(self, tmp_path, capsys):
        path = tmp_path / "fws.toml"
        path.write_text('[server]\naccess_log = "off"\n', encoding="utf-8")
        assert cli.main(["--config", str(path), "--check"]) == 0
        assert _shown(capsys.readouterr().out) == request_log.SAYS["off"]

    def test_health_shows_it(self):
        with harness.gateway(**{"server.access_log": "changes"}) as g:
            config = g.get("/api/v1/system/health").json()["config"]
        assert config["access_log"] == request_log.SAYS["changes"]


class _Held(io.StringIO):
    """A stream that keeps what is written until it is flushed, as the pipe
    to a journal does. `out` is what has reached the other end."""

    out = ""

    def flush(self):
        self.out = self.getvalue()
        super().flush()


class TestTheStart:
    def test_its_lines_are_out_before_the_server_takes_over(self, monkeypatch):
        """The lines of a start stand in a buffer until something flushes
        it. The server does, with its first request line. Where a read has
        no line nothing does for as long as nothing changes, so the start
        flushes its own lines."""
        import uvicorn
        stream = _Held()
        seen = {}
        monkeypatch.setattr(sys, "stdout", stream)
        monkeypatch.setattr(
            uvicorn, "run", lambda *a, **kw: seen.update(out=stream.out))
        assert cli.main(["--simulator"]) == 0
        assert _shown(seen["out"]) == request_log.SAYS["all"]
        assert "  try " in seen["out"], "the last line of a simulator start"


ROOT = pathlib.Path(__file__).resolve().parent.parent


def _prints_that_do_not_flush(path: pathlib.Path) -> list[int]:
    """The lines of `path` with a print() that leaves its text in the
    buffer."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "print"):
            flush = next((k.value for k in node.keywords
                          if k.arg == "flush"), None)
            if not (isinstance(flush, ast.Constant) and flush.value is True):
                found.append(node.lineno)
    return found


class TestTheGatewaysOwnLines:
    def test_each_goes_out_by_itself(self):
        """Where the output is a pipe, a line printed without a flush
        stands in a buffer until something else is written and flushed.
        A request line is, within the second. Without a line for a read,
        hours can pass, and a line that says what happened would come out after
        them, or not at all if the process is killed first. That holds
        where a site has set `changes` or `off`.

        The command's own lines are the exception: it flushes once before
        the server takes over (TestTheStart), and every other one of its
        prints is the last thing the process does."""
        found = {}
        for package in ("fws", "fws_console"):
            for path in sorted((ROOT / package).rglob("*.py")):
                if path == ROOT / "fws" / "cli.py":
                    continue
                lines = _prints_that_do_not_flush(path)
                if lines:
                    found[str(path.relative_to(ROOT))] = lines
        assert found == {}, f"print() without flush=True: {found}"

    def test_the_check_finds_one(self, tmp_path):
        """The check above, held to a file that has one of each."""
        path = tmp_path / "some.py"
        path.write_text(
            'print("kept back")\n'
            'print("out", flush=True)\n'
            'print("kept back too", flush=False)\n'
            'import sys\n'
            'print("to the other stream", file=sys.stderr)\n',
            encoding="utf-8")
        assert _prints_that_do_not_flush(path) == [1, 3, 5]


class _Log:
    """The server's request logger, for a test.

    `install(mode)` does what a gateway's run does at its start, and the
    run is left again when the test ends. `lines(*requests)` is what the
    logger writes for those requests, each logged as the web server builds
    the record: five arguments, the path with its query string among them.
    """

    def __init__(self):
        self.logger = logging.getLogger("uvicorn.access")
        self.runs = []

    def install(self, mode):
        run = request_log.install(mode)
        self.runs.append(run)
        return run

    @contextlib.contextmanager
    def written(self):
        """What the logger writes inside the block, as a list of lines that
        is filled when the block ends."""
        out = io.StringIO()
        lines: list[str] = []
        handler = logging.StreamHandler(out)
        self.logger.addHandler(handler)
        # Every time: a gateway started in this process sets the level of
        # this logger to its own.
        self.logger.setLevel(logging.INFO)
        try:
            yield lines
        finally:
            self.logger.removeHandler(handler)
            lines.extend(out.getvalue().splitlines())

    def lines(self, *requests):
        with self.written() as lines:
            for method, path, status in requests:
                self.logger.info('%s - "%s %s HTTP/%s" %d', "10.10.10.10:5",
                                 method, path, "1.1", status)
        return lines

    def filters(self):
        return [f for f in self.logger.filters
                if isinstance(f, request_log.KeepWhatMatters)]


@pytest.fixture
def log():
    it = _Log()
    level = it.logger.level
    yield it
    for run in it.runs:
        request_log.leave(run)
    it.logger.setLevel(level)


class TestTheServersOwnLines:
    def test_only_the_lines_that_are_kept_are_written(self, log):
        log.install("changes")
        got = log.lines(*QUIET, *CHANGES, *WENT_WRONG)
        assert got == [f'10.10.10.10:5 - "{m} {p} HTTP/1.1" {s}'
                       for m, p, s in CHANGES + WENT_WRONG]

    def test_all_writes_each_and_off_writes_none(self, log):
        every = QUIET + CHANGES + WENT_WRONG
        log.install("all")
        assert len(log.lines(*every)) == len(every)
        log.install("off")
        assert log.lines(*every) == []

    def test_a_line_that_is_no_request_line_is_written(self, log):
        """Whatever else reaches that logger is not this module's to judge:
        a record of another shape is let through, whichever word is set."""
        for mode in request_log.MODES:
            log.install(mode)
            with log.written() as lines:
                log.logger.info("a line of %s", "another kind")
                log.logger.info("three %s %s %s", "GET", "/api/v1/state", 200)
                log.logger.info('%s - "%s %s HTTP/%s" %s', "10.10.10.10:5",
                                "GET", "/api/v1/state", "1.1", "200 OK")
            assert len(lines) == 3, mode

    def test_an_error_in_judging_a_line_writes_it_and_raises_nothing(
            self, log, monkeypatch):
        """The server writes the line while it answers the request. An
        error from here would go up into that answer, a stop's too."""
        def broken(*_):
            raise RuntimeError("an error of this module's own")

        monkeypatch.setattr(request_log, "keeps", broken)
        for mode in request_log.MODES:
            log.install(mode)
            assert len(log.lines(QUIET[0])) == 1, mode

    def test_a_key_is_struck_out_of_a_line_that_is_kept(self, log):
        logsafe.install()
        log.install("changes")
        got = log.lines(("POST", "/api/v1/motion/stop?key=secret-key-one", 200))
        assert got == ['10.10.10.10:5 - "POST /api/v1/motion/stop?'
                       'key=REDACTED HTTP/1.1" 200']

    def test_a_mode_that_is_not_one_is_refused(self, log):
        with pytest.raises(ValueError, match="some"):
            log.install("some")
        assert log.filters() == []


class TestForAsLongAsAGatewayRuns:
    """The logger is the process's and the word is a gateway's. It holds
    from that gateway's start to its end and not a line longer: a filter
    left behind would drop the lines of whatever uses the logger next."""

    def test_before_any_gateway_every_line_is_written(self, log):
        assert log.filters() == []
        assert len(log.lines(*QUIET)) == len(QUIET)

    def test_when_the_run_ends_every_line_is_written_again(self, log):
        run = log.install("off")
        assert log.lines(QUIET[0]) == []
        request_log.leave(run)
        assert len(log.lines(QUIET[0])) == 1
        assert log.filters() == []

    def test_of_two_runs_the_one_that_started_last_says_it(self, log):
        first = log.install("off")
        second = log.install("all")
        assert len(log.lines(QUIET[0])) == 1
        assert len(log.filters()) == 1
        request_log.leave(second)
        assert log.lines(QUIET[0]) == [], "the first run's word again"
        request_log.leave(first)
        assert len(log.lines(QUIET[0])) == 1

    def test_the_first_may_end_before_the_second(self, log):
        first = log.install("all")
        second = log.install("off")
        request_log.leave(first)
        assert log.lines(QUIET[0]) == []
        request_log.leave(second)
        assert len(log.lines(QUIET[0])) == 1
        assert log.filters() == []

    def test_a_run_that_is_left_twice_takes_no_other_with_it(self, log):
        one = log.install("off")
        log.install("off")
        request_log.leave(one)
        request_log.leave(one)
        assert log.lines(QUIET[0]) == [], "the other run is still up"

    def test_a_gateway_with_no_word_of_its_own_writes_every_line(self, log):
        with harness.gateway():
            assert len(log.lines(QUIET[0])) == 1
        assert log.filters() == []

    def test_a_gateway_holds_it_for_its_own_run(self, log):
        """The gateway itself, in this process: its word is in force while
        it is up, and taken back when it ends."""
        with harness.gateway(**{"server.access_log": "changes"}):
            assert log.lines(QUIET[0]) == []
            assert len(log.lines(CHANGES[0])) == 1
            assert len(log.filters()) == 1
        assert len(log.lines(QUIET[0])) == 1
        assert log.filters() == []

    def test_a_gateway_that_does_not_start_leaves_nothing_behind(
            self, log, fake, tmp_path):
        """A start that is refused ends before the gateway is up, and its
        end is never run."""
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port,
            "server.data_dir": str(tmp_path),
            # Open to the network with no key file: refused.
            "server.bind_host": "0.0.0.0"}))
        with pytest.raises(RuntimeError, match="refuses to start"), \
                TestClient(app_mod.app):
            pass
        assert log.filters() == []
        assert len(log.lines(QUIET[0])) == 1


def _ask(url, method="GET", body=None, token=None):
    """(status, answer) of one request to a running gateway."""
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["X-FWS-Control-Token"] = token
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method,
                                     headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        return e.code, None


SIMULATOR = [sys.executable, "-m", "fws.cli", "--simulator"]

_marks = itertools.count(1)


def _said_up_to_now(url) -> str:
    """Everything the gateway has written for the requests answered so far.

    A request that failed gets a line in every mode but `off`, so one is
    sent to a path of its own and its line is waited for. Requests are
    answered one after the other here: what was written for the ones
    before stands before that line."""
    mark = f"/api/v1/no-such-route-{next(_marks)}"
    assert _ask(f"{url}{mark}")[0] == 404
    line = f'"GET {mark} HTTP/1.1" 404'
    deadline = time.monotonic() + 10
    while line not in (said := url.said()):
        assert time.monotonic() < deadline, f"no line for {mark} in:\n{said}"
        time.sleep(0.02)
    return said.split(line)[0]


@pytest.fixture(scope="module")
def gateway(tmp_path_factory, start_gateway):
    """A gateway whose file asks for the changes only."""
    folder = tmp_path_factory.mktemp("gateway-changes")
    settings = folder / "changes.toml"
    settings.write_text('[server]\naccess_log = "changes"\n', "utf-8")
    with start_gateway([*SIMULATOR, "--config", str(settings)],
                       folder) as url:
        yield url


@pytest.fixture(scope="module")
def gateway_as_started(tmp_path_factory, start_gateway):
    """A gateway as a person starts it, with no setting of its own."""
    with start_gateway(SIMULATOR,
                       tmp_path_factory.mktemp("gateway-as-started")) as url:
        yield url


class TestAGatewayAsItRuns:
    """The web server itself writes the lines here, so these hold the filter
    to the records that server really builds."""

    def test_its_start_says_which_requests_get_a_line(
            self, gateway, gateway_as_started):
        assert _shown(_said_up_to_now(gateway)) == request_log.SAYS["changes"]
        assert (_shown(_said_up_to_now(gateway_as_started))
                == request_log.SAYS["all"])

    def test_a_read_that_went_well_writes_no_line(self, gateway):
        assert _ask(f"{gateway}/api/v1/state")[0] == 200
        assert _ask(f"{gateway}/api/v1/system/health")[0] == 200
        said = _said_up_to_now(gateway)
        assert '"GET /api/v1/state HTTP/1.1"' not in said
        assert '"GET /api/v1/system/health HTTP/1.1"' not in said

    def test_a_read_that_failed_writes_one(self, gateway):
        assert _ask(f"{gateway}/api/v1/no-such-route")[0] == 404
        assert ('"GET /api/v1/no-such-route HTTP/1.1" 404'
                in _said_up_to_now(gateway))

    def test_taking_control_and_giving_it_back_are_a_line_each(self, gateway):
        status, lease = _ask(f"{gateway}/api/v1/control", "POST",
                             {"client_id": "a test", "domains": ["program"]})
        assert status == 201
        token = lease["token"]
        assert _ask(f"{gateway}/api/v1/control/heartbeat", "POST",
                    token=token)[0] == 200
        assert _ask(f"{gateway}/api/v1/control", "DELETE",
                    token=token)[0] == 204
        said = _said_up_to_now(gateway)
        assert '"POST /api/v1/control HTTP/1.1" 201' in said
        assert '"DELETE /api/v1/control HTTP/1.1" 204' in said
        # The keep-alive between the two went well: no line.
        assert '"POST /api/v1/control/heartbeat HTTP/1.1" 200' not in said

    def test_a_keep_alive_for_a_lease_that_is_gone_writes_one(self, gateway):
        assert _ask(f"{gateway}/api/v1/control/heartbeat", "POST",
                    token="no-such-token")[0] == 404
        assert ('"POST /api/v1/control/heartbeat HTTP/1.1" 404'
                in _said_up_to_now(gateway))

    def test_a_write_that_is_refused_writes_one(self, gateway):
        # No control taken: the gateway refuses, and says so in its log.
        assert _ask(f"{gateway}/api/v1/execution/run", "POST", {})[0] == 428
        assert ('"POST /api/v1/execution/run HTTP/1.1" 428'
                in _said_up_to_now(gateway))

    def test_a_websocket_that_opens_gets_its_line(self, gateway):
        """That line is the server's too, and no request line: it goes to
        another logger and is written whichever word is set."""
        from websockets.sync.client import connect
        with connect("ws" + gateway[len("http"):] + "/ws/events",
                     open_timeout=10):
            pass
        assert ('"WebSocket /ws/events" [accepted]'
                in _said_up_to_now(gateway))

    def test_as_started_a_read_that_went_well_writes_one(
            self, gateway_as_started):
        """What a program that reads these lines relies on: a gateway
        nobody told otherwise writes the line of every request, a read's
        and a keep-alive's too."""
        url = gateway_as_started
        assert _ask(f"{url}/api/v1/state")[0] == 200
        status, lease = _ask(f"{url}/api/v1/control", "POST",
                             {"client_id": "a test", "domains": ["program"]})
        assert status == 201
        assert _ask(f"{url}/api/v1/control/heartbeat", "POST",
                    token=lease["token"])[0] == 200
        assert _ask(f"{url}/api/v1/control", "DELETE",
                    token=lease["token"])[0] == 204
        said = _said_up_to_now(url)
        assert '"GET /api/v1/state HTTP/1.1" 200' in said
        assert '"POST /api/v1/control/heartbeat HTTP/1.1" 200' in said
