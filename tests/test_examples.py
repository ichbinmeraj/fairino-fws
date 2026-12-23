"""The examples must actually run.

Documentation that has drifted from the code is worse than none: it teaches
a wrong shape confidently. Every example runs end to end against the
simulator here, so a route rename or a changed field breaks CI rather than
someone's first afternoon with FWS.

Three of these already caught real mistakes while being written -- a wrong
upload field name, Lua table syntax where the firmware wants flat arguments,
and a `main()` wrapper the controller's Lua has no global for.
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

EXAMPLES = pathlib.Path(__file__).resolve().parent.parent / "examples"
SCRIPTS = sorted(p.name for p in EXAMPLES.glob("[0-9]*.py"))
#: Examples that need an optional extra, and the module that extra installs.
#: Without it the tests that run the example are skipped, as
#: tests/test_mcp_server.py is.
NEEDS = {"05_mcp_demo.py": "mcp"}


def test_there_are_examples():
    """A guard on the guard: an empty glob would make every test below
    vacuously pass."""
    assert SCRIPTS, f"no example scripts found in {EXAMPLES}"


@pytest.mark.parametrize("script", SCRIPTS)
def test_the_example_runs_against_the_simulator(script):
    if script in NEEDS:
        pytest.importorskip(NEEDS[script])
    repo = EXAMPLES.parent
    proc = subprocess.run(
        [sys.executable, str(EXAMPLES / script)],
        cwd=EXAMPLES, capture_output=True, text=True, timeout=180,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(repo),
             "HOME": str(repo)},
    )
    assert proc.returncode == 0, (
        f"{script} exited {proc.returncode}\n"
        f"--- stdout ---\n{proc.stdout[-3000:]}\n"
        f"--- stderr ---\n{proc.stderr[-3000:]}")
    # A script that printed a refusal it did not intend still exits 0, so
    # check for the shapes that mean "the API moved and this example did
    # not": a validation error, or an unhandled traceback.
    assert "Traceback" not in proc.stderr, proc.stderr[-3000:]
    assert "Field required" not in proc.stdout, (
        f"{script} sent a body the API rejected:\n{proc.stdout[-2000:]}")


def test_every_example_is_listed_in_the_readme():
    """A script nobody can find is not an example."""
    readme = (EXAMPLES / "README.md").read_text()
    for script in SCRIPTS:
        assert script in readme, f"{script} is missing from examples/README.md"


@pytest.mark.parametrize("with_key", [True, False])
def test_the_mcp_demo_sends_nothing_to_a_gateway_that_is_not_read_only(
        tmp_path, with_key):
    """Pointed at a commanding gateway behind a key, the demo must stop at
    its last question with a sentence, not a traceback, and never send the
    jog request -- whether or not it was given the key."""
    pytest.importorskip(NEEDS["05_mcp_demo.py"])
    from fws.testing import gateway

    keys = tmp_path / "keys"
    keys.write_text("demo-key  demo\n")
    repo = EXAMPLES.parent
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(repo),
           "HOME": str(repo)}
    if with_key:
        env["FWS_API_KEY"] = "demo-key"
    with gateway(**{"auth.api_keys_file": str(keys)}) as g:
        proc = subprocess.run(
            [sys.executable, str(EXAMPLES / "05_mcp_demo.py"),
             "--url", g.url],
            cwd=EXAMPLES, capture_output=True, text=True, timeout=180,
            env=env)
    assert proc.returncode == 2, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert "Traceback" not in proc.stderr, proc.stderr[-3000:]
    assert "sends nothing" in proc.stdout
    assert "POST /api/v1/motion/jog" not in proc.stdout
    if with_key:
        assert "is not read-only" in proc.stdout
        assert "telemetry age" in proc.stdout      # the reads were answered


@pytest.mark.parametrize("software, expected", [
    # Measured on an FR20: the count for THIS software, not the FR5's 33.
    ("v3.9.8", ["on this 3.9.8", "accepts [30]"]),
    # Nobody has measured this release: say so, and give no count as fact.
    ("v3.9.5", ["no count has been measured", "documented, not measured"]),
])
def test_the_mcp_demo_gives_the_lua_count_for_the_connected_software(
        software, expected):
    """Argument counts differ by robot software. The demo must print the one
    measured for the connected controller, or say that none was."""
    pytest.importorskip(NEEDS["05_mcp_demo.py"])
    from fws.testing import FakeController, gateway

    repo = EXAMPLES.parent
    fake = FakeController(software_version=software)
    fake.start()
    try:
        with gateway(controller=fake, **{"server.read_only": True}) as g:
            proc = subprocess.run(
                [sys.executable, str(EXAMPLES / "05_mcp_demo.py"),
                 "--url", g.url],
                cwd=EXAMPLES, capture_output=True, text=True, timeout=180,
                env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(repo),
                     "HOME": str(repo)})
    finally:
        fake.stop()
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    for text in expected:
        assert text in proc.stdout, proc.stdout[-2500:]
    assert "on this 3.8.5.1" not in proc.stdout
    if software == "v3.9.8":
        # Already on the upgrade target: what follows is newer releases, not
        # the way to a release this controller already runs.
        assert "on the way to" not in proc.stdout


@pytest.mark.parametrize("answer", [
    {"state": {"joints_deg": [0, 0, 0, 0, 0, 0]}},      # a key is missing
    {"state": None, "status": None, "execution": None},  # a part is null
    ["not", "an", "object"],
])
def test_the_mcp_demo_prints_an_older_answer_in_full(answer, capsys):
    """A gateway older than the script answers in an older shape. The demo
    must say so and show the whole answer, not end in a traceback."""
    import importlib.util
    import json

    spec = importlib.util.spec_from_file_location(
        "mcp_demo", EXAMPLES / "05_mcp_demo.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)

    text = json.dumps(answer, indent=1)
    demo._show("fws_robot_state", text)
    out = capsys.readouterr().out
    assert "no summary" in out and "the full answer follows" in out
    for line in text.splitlines():
        assert line in out
