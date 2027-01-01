"""The sanding pressure card shows what the program that owns it says.

The words and the waiting are in push.js, run here by node.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from fws_console import WEB

JS = WEB / "js"
TOP = {"id": "top", "label": "Top", "min": 8, "max": 18, "step": 1,
       "default": 15, "value": 15}


def run(tmp_path, code):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    for module in ("push.js", "ui.js", "words.js"):
        shutil.copy(JS / module, tmp_path / module)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.js").write_text(
        "const m = await import('./push.js');\n"
        f"console.log(JSON.stringify(await (async () => {{{code}}})()));\n")
    return json.loads(subprocess.run(
        [node, "run.js"], cwd=tmp_path, check=True,
        capture_output=True, text=True).stdout)


def test_the_list_ends_at_the_owners_limits(tmp_path):
    part = json.dumps({**TOP, "min": 3, "max": 4.2, "step": 0.4})
    assert run(tmp_path, f"return m.pushChoices({part})") == [3, 3.4, 3.8, 4.2]


def test_the_last_run_is_named_only_where_it_was_measured(tmp_path):
    line = run(tmp_path, f"return m.pushLine({json.dumps(TOP)})")
    assert line == "Standard 15 N, allowed 8 to 18 N."
    part = {**TOP, "last_set": 15, "last_median": 14.72, "last_max": 17.36}
    line = run(tmp_path, f"return m.pushLine({json.dumps(part)})")
    assert line.endswith("Last run: set 15 N, measured 14.7 N, highest 17.4 N.")


ASK = """
  let n = 0; const asked = [];
  const api = {
    post: async (p, b) => { asked.push([p, b]); return { id: 'mine' }; },
    get: async () => { n += 1; return { answer: %s }; },
  };
  const a = await m.askForPush(api, { top: 12 }, async () => {});
  return { a, n, asked };
"""


@pytest.mark.parametrize("taken", [True, False])
def test_a_change_waits_for_the_owners_answer_to_it(tmp_path, taken):
    said = json.dumps({"id": "mine", "taken": taken, "message": "why"})
    out = run(tmp_path, ASK % (
        "n < 3 ? { id: 'older', taken: true } : " + said))
    assert out["n"] == 3 and out["a"]["taken"] is taken
    assert out["asked"] == [
        ["/api/v1/sanding/push-setting/change", {"values": {"top": 12}}]]


def test_no_answer_is_not_a_yes(tmp_path):
    out = run(tmp_path, ASK % "null")
    assert out["a"]["taken"] is False and "No answer" in out["a"]["message"]


def test_what_the_owner_wrote_is_escaped():
    source = (JS / "push.js").read_text()
    assert "esc(p.label)" in source and "esc(pushLine(p))" in source
