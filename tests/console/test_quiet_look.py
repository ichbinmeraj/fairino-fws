"""The quiet look: colour means trouble, six sections, numbers on the arm.

The other files pin what each panel says to the gateway. This one pins the
rules of the look itself, so that a later restyle cannot quietly bring the
green lamps or the flat list of eighteen pages back.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fws_console import MOUNT, WEB, configure_app

JS = WEB / "js"
CSS = (WEB / "css" / "app.css").read_text()
MAIN = (JS / "main.js").read_text()
HTML = (WEB / "index.html").read_text()


def make_app() -> TestClient:
    app = FastAPI()
    configure_app(app, SimpleNamespace(server=SimpleNamespace(port=8000)))
    return TestClient(app)


def _node(tmp_path, module: str, script: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    shutil.copy(JS / module, tmp_path / module)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.js").write_text(script)
    return json.loads(subprocess.run(
        [node, "run.js"], cwd=tmp_path, check=True,
        capture_output=True, text=True).stdout)


class TestColourMeansTrouble:
    def test_a_healthy_status_cell_has_no_colour_and_no_lamp(self):
        """LINK live and FAULT 1/115 must never look like siblings: only a
        warning or a fault may colour a header cell."""
        assert ".ann.is-ok" not in CSS
        lamp = re.search(r"\.ann \.dot \{[^}]*\}", CSS).group(0)
        assert "display: none" in lamp

    def test_an_ordinary_tag_and_a_switched_on_switch_are_not_green(self):
        tag = re.search(r"\.tag\.ok \{[^}]*\}", CSS).group(0)
        assert "--ok" not in tag
        switch = re.search(
            r'\.switch\[aria-checked="true"\] \{[^}]*\}', CSS).group(0)
        assert "--ok" not in switch

    def test_the_primary_action_is_a_neutral_not_a_hue(self):
        """--accent is the text colour at full strength in both themes, so
        no button competes with amber and red."""
        dark = CSS.split(":root {")[1].split("}")[0]
        light = CSS.split(':root[data-theme="light"] {')[1].split("}")[0]
        for block in (dark, light):
            tok = dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6});", block))
            assert tok["accent"] == tok["text"]

    def test_stop_is_the_only_filled_red_button_in_the_header(self):
        header = HTML.split("<header>")[1].split("</header>")[0]
        assert header.count("btn-danger") == 1
        assert 'id="btn-stop"' in header
        assert "NOT an emergency stop" in header


class TestSections:
    def _sections(self):
        block = MAIN.split("const SECTIONS = [")[1].split("];")[0]
        return re.findall(r"\['(\w+)', '[^']+'\]", block)

    def test_every_page_sits_in_exactly_one_section(self):
        pages = self._sections()
        in_html = re.findall(r'<section data-tab="(\w+)"', HTML)
        assert sorted(pages) == sorted(in_html)
        assert len(pages) == len(set(pages))

    def test_the_rail_holds_six_sections(self):
        block = MAIN.split("const SECTIONS = [")[1].split("];")[0]
        ids = re.findall(r"^  \['(\w+)', '[^']+', 'i-", block, re.M)
        assert ids == ["operate", "programs", "teach", "setup", "diagnose",
                       "developer"]

    def test_every_section_icon_is_drawn(self):
        block = MAIN.split("const SECTIONS = [")[1].split("];")[0]
        for icon in re.findall(r"'(i-[\w-]+)'", block):
            assert f'id="{icon}"' in HTML, icon

    def test_a_page_keeps_its_own_address(self):
        """A link to #audit must still open Audit: the hash is the page, and
        the section follows from it."""
        assert "selectTab(location.hash.slice(1), false)" in MAIN


class TestFonts:
    FONTS = ("Geist-Variable.woff2", "GeistMono-Variable.woff2")

    def test_the_fonts_ship_in_the_wheel_with_their_licence(self):
        for name in self.FONTS:
            assert (WEB / "fonts" / name).stat().st_size > 20_000, name
        assert "SIL OPEN FONT LICENSE" in (WEB / "fonts" / "OFL.txt").read_text()

    def test_the_sheet_names_only_fonts_it_ships(self):
        urls = re.findall(r'url\("([^"]+)"\)', CSS)
        assert sorted(urls) == sorted(f"../fonts/{n}" for n in self.FONTS)

    def test_the_gateway_mount_serves_them(self):
        client = make_app()
        for name in self.FONTS:
            assert client.get(f"{MOUNT}/fonts/{name}").status_code == 200, name


class TestCallouts:
    SRC = (JS / "callouts.js").read_text()

    def test_it_only_reads(self):
        """Numbers on the arm come from the newest frame and the view's own
        projection. The module never talks to the gateway."""
        assert "api." not in self.SRC and "fetch(" not in self.SRC

    def test_the_deck_and_the_callouts_share_one_threshold(self, tmp_path):
        levels = _node(tmp_path, "callouts.js", (
            "const { headroomLevel } = await import('./callouts.js');\n"
            "console.log(JSON.stringify([4.9, 5, 19.9, 20, 120]"
            ".map(headroomLevel)));\n"))
        assert levels == ["bad", "warn", "warn", "", ""]
        assert "head < 5 ? 'bad' : head < 20 ? 'warn' : ''" in MAIN

    def test_a_joint_with_no_limit_read_is_not_shown_as_having_room(self):
        assert "'limit unknown'" in self.SRC

    def test_withheld_joints_take_the_callouts_away(self):
        i = MAIN.index("function renderJoints(")
        body = MAIN[i:MAIN.index("const j = f.joints || [];", i)]
        assert "callouts.clear();" in body


class TestOnePadAtATime:
    def test_joint_and_cartesian_share_the_step_and_the_speed(self):
        jog = HTML.split('<div class="panel jog-panel">')[1].split(
            '<div class="zone deck-zone">')[0]
        assert jog.count('id="seg-step"') == 1 and jog.count('id="in-vel"') == 1
        assert 'id="jogpad-lin" hidden' in jog
        assert "$('jogpad-lin').hidden = !lin;" in MAIN

    def test_a_jog_button_is_a_whole_touch_target(self):
        rule = re.search(r"\.jog-pair \.btn \{[^}]*\}", CSS).group(0)
        assert "width: 44px; height: 44px" in rule


class TestAttention:
    def _run(self, tmp_path, rows):
        return _node(tmp_path, "controller.js", (
            "const { attentionRows, controllerRows } ="
            " await import('./controller.js');\n"
            f"const rows = {json.dumps(rows)} ?? controllerRows({{}});\n"
            "console.log(JSON.stringify(attentionRows(rows)"
            ".map((r) => [r.label, r.tone])));\n"))

    def test_bad_comes_before_warnings_and_fine_rows_are_left_out(self, tmp_path):
        got = self._run(tmp_path, [
            {"label": "a", "tone": "ok"}, {"label": "b", "tone": "warn"},
            {"label": "c", "tone": ""}, {"label": "d", "tone": "bad"}])
        assert got == [["d", "bad"], ["b", "warn"]]

    def test_a_reading_that_did_not_arrive_is_listed(self, tmp_path):
        got = dict(self._run(tmp_path, None))
        assert got["Robot software"] == "warn"
        assert got["Program heartbeat"] == "warn"

    READS = ("/api/v1/system/firmware", "/api/v1/system/health",
             "/api/v1/safety/heartbeat", "/api/v1/force/control",
             "/api/v1/safety/controller-watchdog", "/api/v1/robot/power-up",
             "/api/v1/system/updates'", "/api/v1/system/updates/packages",
             "/api/v1/system/updates/install", "/api/v1/model")

    @staticmethod
    def _function(source: str, head: str) -> str:
        i = source.index(head)
        return source[i:source.index("\n}\n", i)]

    def test_the_overview_reads_through_the_controller_pages_own_reader(self):
        """The overview speaks of "every reading of the Controller page".
        The power-up and upgrade rows are on that page (a program that loads
        at power-up is its one red row), so both pages read through one
        function and neither builds the rows from a list of its own."""
        panels = (JS / "panels.js").read_text()
        reader = self._function(panels, "async function controllerPageRows(")
        for path in self.READS:
            assert path in reader, path
        assert "powerUpRows(powerUp)" in reader
        assert "updateRows(updates, packages, install)" in reader
        for page in ("async function controller(", "async function overview("):
            body = self._function(panels, page)
            assert "controllerPageRows(api" in body, page
            assert "controllerRows(" not in body, page
            assert "/api/v1/robot/power-up" not in body, page

    def test_a_row_that_says_tap_for_the_list_has_the_list(self):
        """A reading's detail can end "(tap for the list)". The Controller
        page and the overview both put the list one tap away (a touch pendant
        has no hover, so a title was out of reach there)."""
        panels = (JS / "panels.js").read_text()
        body = self._function(panels, "async function overview(")
        assert "moreHtml(r," in body
        helper = self._function(panels, "function moreHtml(")
        assert "<details" in helper and "esc(r.more)" in helper
        for name in ("controller.js", "updates.js"):
            assert "hover for the list" not in (JS / name).read_text(), name

    def test_the_overview_says_what_it_does_not_cover(self):
        panels = (JS / "panels.js").read_text()
        i = panels.index("async function overview(")
        body = panels[i:panels.index("// --- Audit", i)]
        assert "not the cell" in body
        assert "esc(r.value)" in body and "esc(r.label)" in body
        # No answer about the fault is unknown, never "no fault".
        assert "fault === null" in body and "it is unknown" in body


class TestReleaseChecks:
    SRC = (JS / "release.js").read_text()

    def test_calls_written_but_not_run_are_shown_beside_the_path_result(self):
        """Gateway: path.written_not_run = {count, calls: [{line, call,
        inside}], note}. A call inside a string or a block comment looks like
        a move in the source and is not one."""
        assert "path.written_not_run" in self.SRC
        i = self.SRC.index("const writtenNotRun = ")
        body = self.SRC[i:self.SRC.index("const render = ", i)]
        for field in ("esc(c.line)", "esc(c.call)", "esc(c.inside)",
                      "esc(w.note)", "esc(w.count)"):
            assert field in body, field
        assert "if (!w || !w.count) return '';" in body
        shown = self.SRC[self.SRC.index("'Path check',"):]
        assert shown.index("writtenNotRun(path)") < shown.index("'Preview'")

    def test_calls_written_but_not_run_are_a_note_not_an_open_check(self):
        """An open line is one somebody has to close before a run. Nothing
        waits on these calls: the gateway's `complete` and `safe_to_run` do
        not read `written_not_run`. So the line is a note, in words too."""
        i = self.SRC.index("const writtenNotRun = ")
        body = self.SRC[i:self.SRC.index("const render = ", i)]
        assert '<div class="check-row note">' in body
        assert '<span class="sr-only">note:</span>' in body
        assert "open:" not in body
        assert "check-row warn" not in body

    def test_a_note_line_has_its_own_mark_and_no_warning_colour(self):
        mark = re.search(
            r"\.check-row\.note \.check-mark(?:::after)? \{([^}]*)\}", CSS)
        assert mark, "a note line needs a mark of its own"
        assert "--warn" not in mark.group(1)
        assert "--danger" not in mark.group(1)
        name = re.search(r"\.check-row\.note b \{([^}]*)\}", CSS)
        assert name is None or "--warn" not in name.group(1)

    def _render(self) -> str:
        i = self.SRC.index("const render = ")
        return self.SRC[i:self.SRC.index("document.dispatchEvent", i)]

    def test_what_a_check_found_stands_under_that_check(self):
        """A target that cannot be reached, listed after the Approval line,
        reads as a word about the approval. Each check's findings follow its
        own line."""
        body = self._render()
        order = [body.index(mark) for mark in (
            "'Lint'", "lint.findings", "'Path check'", "path.failures",
            "path.unchecked_detail", "writtenNotRun(path)", "'Preview'",
            "'Approval'")]
        assert order == sorted(order)

    def test_a_line_number_from_the_gateway_is_escaped_like_the_rest(self):
        body = self._render()
        assert "${f.line}" not in body and "${u.line}" not in body
        assert body.count("esc(f.line)") == 2
        assert "esc(u.line)" in body

    def test_a_check_line_says_its_state_in_words_too(self):
        """The mark is a shape and a colour; a screen reader gets the word."""
        assert '<span class="sr-only">${word}:</span>' in self.SRC
