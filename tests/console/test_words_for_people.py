"""The console names the control for a route the gateway names
(fws_console/web/js/words.js), and every route it names is one the
gateway has."""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
JS = ROOT / "fws_console" / "web" / "js"


def _for_people(tmp_path, texts):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    shutil.copy(JS / "words.js", tmp_path / "words.js")
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.js").write_text(
        "import { forPeople } from './words.js';\n"
        f"console.log(JSON.stringify({json.dumps(texts)}.map(forPeople)));\n")
    return json.loads(subprocess.run(
        [node, "run.js"], cwd=tmp_path, check=True,
        capture_output=True, text=True).stdout)


def test_a_route_with_a_control_is_named_by_the_control(tmp_path):
    got = _for_people(tmp_path, [
        "hand-guiding is entered from MANUAL mode. Set manual with PUT "
        "/api/v1/robot/mode, with the person who will guide the arm",
        "Set it first with PUT /api/v1/robot/speed.",
        "upload it with PUT /programs/{name}, then take it through",
        "upload with PUT /programs/my_part.lua, then load it",
        "write PUT /frames/tool/3 here",
    ])
    assert got == [
        "hand-guiding is entered from MANUAL mode. Set manual with the Mode "
        "switch on Operate, with the person who will guide the arm",
        "Set it first with the Global speed buttons on Operate.",
        "upload it with the Upload .lua button on Programs, then take it through",
        "upload with the Upload .lua button on Programs, then load it",
        "write Setup \u203a Tool point here",
    ]


def test_a_read_the_console_has_a_card_for_is_named_by_the_card(tmp_path):
    got = _for_people(tmp_path, [
        "GET /api/v1/files/-/verdicts for the log-fetch budget"])
    assert got == ["the Lua compile verdicts on Developer \u203a Files for "
                   "the log-fetch budget"]


def test_anything_else_is_left_as_the_gateway_wrote_it(tmp_path):
    texts = ["set again with PUT /api/v1/gripper/config", "no route here",
             "GET /api/v1/robot/mode reads it", "PUT /robot/modes is not it"]
    assert _for_people(tmp_path, texts) == texts


def test_every_route_named_is_one_the_gateway_has():
    spec = json.loads((ROOT / "openapi.json").read_text())
    have = {(m.upper(), re.sub(r"\{[^}]+\}", "{}", p.replace("/api/v1", "", 1)))
            for p, ops in spec["paths"].items() for m in ops}
    named = re.findall(r"\['(GET|PUT|POST|DELETE)', '([^']+)'",
                       (JS / "words.js").read_text())
    assert named
    missing = [(m, r) for m, r in named if (m, r) not in have]
    assert missing == []


def test_the_page_uses_it_where_gateway_words_reach_a_person():
    assert "forPeople(ApiError.describe(" in (JS / "api.js").read_text()
    main = (JS / "main.js").read_text()
    assert "el.textContent = forPeople(msg);" in main
    assert "body.textContent = forPeople(msg);" in main
    assert "esc(forPeople(text))" in (JS / "handguide.js").read_text()
    assert "esc(forPeople(message))" in (JS / "ui.js").read_text()
