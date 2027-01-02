"""The MCP server reads the robot and drafts programs; it never commands it."""
import asyncio
import json
import time

import pytest

from fws import mcp_server as m
from fws.client import FwsClient
from fws.testing import gateway

SAMPLE_ARGS = {
    "fws_explain_fault": (1, 1),
    "fws_explain_error_code": (14,),
    "fws_alarm_history": (5,),
    "fws_read_program": ("nope.lua",),
    "fws_validate_program": ("nope.lua",),
    "fws_lint_lua": ("MoveJ(1)\n",),
    "fws_lua_function": ("MoveJ",),
    "fws_forward_kinematics": ([0, -90, 90, 0, 90, 0],),
    "fws_draft_program": ("go to the pose called home",),
    "fws_get": ("/api/v1/sanding/readiness",),
}

# Every non-GET call the MCP server may make. Each one is offline or writes
# only a draft a person must approve; none reaches the arm.
ALLOWED_WRITES = {
    "/api/v1/lua/lint",                  # static check, nothing uploaded
    "/api/v1/programs/nope.lua/validate",  # kinematic check, nothing run
    "/api/v1/motion/preview",            # forward kinematics, pure maths
    "/api/v1/prompt",                    # a draft, deployed only by a person
}


@pytest.fixture(scope="module")
def gw():
    with gateway() as g:
        yield g


@pytest.fixture(autouse=True)
def _url(gw, monkeypatch):
    monkeypatch.setenv("FWS_URL", gw.url)
    monkeypatch.delenv("FWS_API_KEY", raising=False)


def _run_all():
    return {fn.__name__: fn(*SAMPLE_ARGS.get(fn.__name__, ())) for fn in m.TOOLS}


def test_every_tool_answers_json_against_the_simulator():
    for name, out in _run_all().items():
        assert isinstance(json.loads(out), (dict, list)), name


def test_no_tool_sends_a_command(monkeypatch):
    calls = []
    real = FwsClient.request

    def spy(self, method, path, body=None, **kw):
        calls.append((method, path))
        return real(self, method, path, body, **kw)

    monkeypatch.setattr(FwsClient, "request", spy)
    _run_all()
    writes = {p for meth, p in calls if meth != "GET"}
    assert writes <= ALLOWED_WRITES, writes - ALLOWED_WRITES
    assert ("GET", "/api/v1/robot/state") in calls


def test_tool_names_do_not_offer_motion():
    banned = {"jog", "move", "run", "enable", "load", "deploy", "write",
              "set", "reset", "upload", "invoke", "stop", "start", "release"}
    for fn in m.TOOLS:
        words = set(fn.__name__.split("_"))
        assert not words & banned, fn.__name__


@pytest.mark.parametrize("path", [
    "/api/v1/../../etc/passwd", "http://evil/api/v1/state", "/docs",
    "api/v1/state", "/api/v1/state?x=<script>",
])
def test_generic_get_refuses_odd_paths(path):
    assert "must start with /api/v1/" in m.fws_get(path)


def test_refusals_come_back_as_text_not_exceptions():
    out = json.loads(m.fws_read_program("nope.lua"))
    assert out["ok"] is False and out["status"] == 404


def test_unreachable_gateway_is_reported(monkeypatch):
    monkeypatch.setenv("FWS_URL", "http://127.0.0.1:9")
    out = json.loads(m.fws_robot_state())
    assert out["ok"] is False and "fws --simulator" in out["hint"]


def test_server_registers_tools_with_honest_annotations():
    pytest.importorskip("mcp")
    server = m.build_server()
    tools = asyncio.run(server.list_tools())
    assert {t.name for t in tools} == {fn.__name__ for fn in m.TOOLS}
    for t in tools:
        a = t.annotations.model_dump(by_alias=True)
        assert a["readOnlyHint"] is (t.name not in m.WRITES), t.name
        assert a["destructiveHint"] is False
    uris = {str(r.uri) for r in asyncio.run(server.list_resources())}
    assert {"fws://rules", "fws://openapi"} <= uris


def test_the_server_says_who_it_is(gw):
    """The gateway lists who asked it what (GET /api/v1/system/clients).
    What an assistant reads through this server is listed there under the
    server's own name, and not as a client without one."""
    json.loads(m.fws_robot_state())
    told = gw.get("/api/v1/system/clients").json()
    [mcp] = [c for c in told["clients"] if c["name"] == "fws-mcp"]
    assert "/api/v1/robot/state" in {a["path"] for a in mcp["asked"]}
    assert m.CLIENT_NAME == "fws-mcp"


def test_robot_state_says_what_the_arm_is_doing():
    # "What is the arm doing?" needs the program and motion state with how
    # far each is trusted, not only joint angles.
    out = json.loads(m.fws_robot_state())
    assert out["state"]["telemetry"]["age_s"] is not None
    assert out["state"]["program"]["name"]
    status = out["status"]
    for key in ("mode", "moving", "program_state", "fault"):
        assert "trust" in status[key], key
    assert "state" in out["execution"]


def _lint_when_the_software_is_known(source, **kw):
    """The gateway learns the controller's software a moment after it
    starts; until then the lint says the software is not known."""
    deadline = time.monotonic() + 5.0
    while True:
        out = json.loads(m.fws_lint_lua(source, **kw))
        if out.get("firmware") or time.monotonic() > deadline:
            return out
        time.sleep(0.05)


def test_lint_is_for_this_controller_or_for_the_one_named():
    # The simulator reports the FR5's software, where MoveL takes 33
    # arguments. The same line is right for an FR20 on 3.9.8, which takes 30.
    thirty = "MoveL(" + ",".join(["0"] * 30) + ")\n"
    here = _lint_when_the_software_is_known(thirty)
    assert here["firmware"] == "v3.8.5.1"
    assert here["firmware_from"] == "controller"
    assert here["function_table"] == "measured"
    assert here["ok"] is False
    there = json.loads(m.fws_lint_lua(thirty, firmware="v3.9.8"))
    assert there["firmware"] == "v3.9.8"
    assert there["firmware_from"] == "request"
    assert there["ok"] is True


def test_arm_model_says_where_its_numbers_come_from():
    out = json.loads(m.fws_arm_model())
    assert out["model"] and out["reach_mm"] > 0
    assert out["provenance"]
    # The verdict on THIS controller, not only how the chain was measured:
    # the simulator moves the gateway's own chain, so its agreement is said
    # to prove nothing.
    assert out["fit"]["built_in"] == "simulator"
    assert "proves nothing about a real arm" in out["fit"]["verdict"]
