"""What someone meets in the first minutes with FWS, from the walk through
it as its users on 23 Dec 2026: the terminal when the controller does not
answer, the README's first answer, the Python client's first refusal, the
help of `fws-console`, and a route that does not exist.
"""
from __future__ import annotations

import json
import pathlib
import re
import sys
import urllib.error
import urllib.request

import pytest

from fws import app as app_mod
from fws import capabilities as caps_mod
from fws.client import NeedsLease, _refusal

ROOT = pathlib.Path(__file__).resolve().parents[1]


class _Unknown:
    state = caps_mod.UNKNOWN


class _Available:
    state = caps_mod.AVAILABLE


def _probe_answering(monkeypatch, found):
    class Caps:
        def probe(self, done=None):
            return found
    monkeypatch.setattr(app_mod, "capabilities", Caps())
    monkeypatch.setattr(app_mod, "_learn_arm", lambda done=None: None)


def test_a_controller_that_answers_nothing_is_said_plainly(monkeypatch, capsys):
    _probe_answering(monkeypatch, {f"f{i}": _Unknown() for i in range(32)})
    app_mod._safe_probe()
    out = capsys.readouterr().out
    r = app_mod.settings.robot
    assert f"[robot] the controller at {r.ip}:{r.rpc_port} answered none" in out
    assert "--robot-ip" in out and "192.168.58.2" in out


def test_a_controller_that_answers_something_gets_no_such_line(
        monkeypatch, capsys):
    found = {f"f{i}": _Unknown() for i in range(31)} | {"x": _Available()}
    _probe_answering(monkeypatch, found)
    app_mod._safe_probe()
    assert "[robot]" not in capsys.readouterr().out


def test_the_clients_lease_refusal_names_the_line_that_fixes_it():
    detail = ("hold the 'program' control lock (POST /api/v1/control with "
              '{"domains": ["program"]}) and send its token as '
              "X-FWS-Control-Token.")
    e = _refusal(428, detail, "/api/v1/execution/run")
    assert isinstance(e, NeedsLease)
    assert 'wrap the call in `with client.control("program"):`' in str(e)
    # The reader's variable has its own name; the message must not assume one.
    assert "with fws.control" not in str(e)
    assert e.detail == detail and e.status == 428


def test_fws_console_help_names_itself_and_the_page(capsys):
    from fws_console import cli
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = capsys.readouterr().out
    assert out.startswith("usage: fws-console ")
    assert "/console/" in out


def test_fws_help_is_unchanged(capsys):
    from fws import cli
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = capsys.readouterr().out
    assert out.startswith("usage: fws ")
    assert "REST + WebSocket gateway for Fairino" in out


@pytest.fixture(scope="module")
def simulator(tmp_path_factory, start_gateway):
    with start_gateway([sys.executable, "-m", "fws.cli", "--simulator"],
                       tmp_path_factory.mktemp("gateway")) as url:
        yield url


def _get(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.load(r)


def test_the_readmes_first_answer_is_the_simulators(simulator):
    readme = (ROOT / "README.md").read_text()
    i = readme.index("curl -s localhost:8000/api/v1/state")
    sample = json.loads(re.search(r"```json\n(.*?)\n```", readme[i:],
                                  re.S).group(1))
    got = _get(f"{simulator}/api/v1/state")
    assert list(sample) == list(got)
    for key in ("joints", "tcp", "force", "not_finite",
                "error_main", "error_sub", "stream_connected"):
        assert sample[key] == got[key], key


def test_a_route_that_does_not_exist_says_where_the_routes_are(simulator):
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"{simulator}/api/v1/nope", timeout=10)
    assert e.value.code == 404
    detail = json.load(e.value)["detail"]
    assert detail.startswith("Not Found") and "/openapi.json" in detail


def test_a_routes_own_404_keeps_its_reason(simulator):
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"{simulator}/api/v1/poses/no_such_pose",
                               timeout=10)
    assert e.value.code == 404
    assert "/openapi.json" not in json.dumps(json.load(e.value))
