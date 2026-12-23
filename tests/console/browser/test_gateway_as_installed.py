"""The gateway a browser test drives is the gateway that ships.

The test run has settings of its own for FWS (tests/conftest.py): a write
needs no lease, and site state goes to the run's scratch folder. A gateway
started from a test inherits them unless it is told otherwise. Then the
console is never tested against the rule its users meet: a page that writes
without holding control is refused on a cell and goes through here. And the
points one test file teaches are on disk for the next file's gateway, and
for the in-process tests of the same worker.

So every browser test starts its gateway through `start_gateway`
(tests/conftest.py), which leaves the run's settings out. No browser is
needed for these three.
"""
from __future__ import annotations

import contextlib
import json
import pathlib
import sys
import types
import urllib.error
import urllib.request

import pytest

HERE = pathlib.Path(__file__).parent
SIMULATOR = [sys.executable, "-m", "fws_console.cli", "--simulator"]
POINT = {"joints": [0.0, -90.0, 90.0, -90.0, -90.0, 0.0],
         "tcp": [500.0, 100.0, 300.0, 180.0, 0.0, 90.0],
         "tool": 1, "wobj": 0, "overwrite": True}


def _call(base, method, path, body=None, token=None):
    req = urllib.request.Request(
        base + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"content-type": "application/json",
                 **({"X-FWS-Control-Token": token} if token else {})})
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


@pytest.fixture(scope="module")
def started(tmp_path_factory, start_gateway):
    """A gateway started while the run's settings say: no lease is needed,
    and keep your files over there."""
    own = tmp_path_factory.mktemp("gateway")
    runs = tmp_path_factory.mktemp("the-runs-folder")
    with contextlib.ExitStack() as stack:
        with pytest.MonkeyPatch.context() as run:
            run.setenv("FWS_SAFETY__REQUIRE_LEASE_FOR_WRITES", "false")
            run.setenv("FWS_SERVER__DATA_DIR", str(runs))
            url = stack.enter_context(start_gateway(SIMULATOR, own))
        yield types.SimpleNamespace(url=url, own=own, runs=runs)


def test_a_write_without_control_is_refused_as_it_is_on_a_cell(started):
    with pytest.raises(urllib.error.HTTPError) as refused:
        _call(started.url, "PUT", "/api/v1/poses/written_without_control",
              POINT)
    assert refused.value.code == 428


def test_what_it_keeps_is_in_its_own_folder(started):
    token = _call(started.url, "POST", "/api/v1/control",
                  {"domains": ["config"], "client_id": "test-folder"})["token"]
    try:
        _call(started.url, "PUT", "/api/v1/poses/kept_here", POINT, token)
    finally:
        _call(started.url, "DELETE", "/api/v1/control", token=token)
    assert "kept_here" in (started.own / "poses.json").read_text("utf-8")
    assert list(started.runs.iterdir()) == []


def test_no_browser_test_starts_a_gateway_any_other_way():
    """One place decides how these gateways start. A test file that runs
    its own process is a gateway with the run's settings again."""
    starts = "subprocess." + "Popen"       # written so, or this file has it
    assert sorted(f.name for f in HERE.glob("test_*.py")
                  if starts in f.read_text("utf-8")) == []
