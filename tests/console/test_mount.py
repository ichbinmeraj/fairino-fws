"""The console is a mount, and only a mount.

These tests pin the whole contract this package has with the gateway: given
an application and settings, configure_app adds a static mount at /console
and changes nothing else.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fws_console import MOUNT, WEB, configure_app


def make_app() -> TestClient:
    app = FastAPI()

    @app.get("/")
    def index():
        return {"service": "fws"}

    settings = SimpleNamespace(server=SimpleNamespace(port=8000))
    configure_app(app, settings)
    return TestClient(app)


class TestMount:
    def test_serves_the_console_at_slash_console(self):
        r = make_app().get(f"{MOUNT}/")
        assert r.status_code == 200
        assert "FWS Console" in r.text

    def test_serves_every_asset_the_page_references(self):
        """Every src/href in index.html resolves. A page that references a
        missing module dies at import time with a blank screen."""
        client = make_app()
        html = (WEB / "index.html").read_text()
        import re
        refs = re.findall(r'(?:src|href)="([^"]+)"', html)
        assert refs, "index.html references no assets at all?"
        for ref in refs:
            assert client.get(f"{MOUNT}/{ref}").status_code == 200, ref

    def test_es_module_imports_resolve(self):
        """Same, one level down: every import in every JS module exists."""
        import re
        js_dir = WEB / "js"
        for mod in js_dir.glob("*.js"):
            for target in re.findall(r"from\s+'\./([\w.]+)'", mod.read_text()):
                missing = f"{mod.name} imports missing {target}"
                assert (js_dir / target).is_file(), missing

    def test_does_not_shadow_the_root(self):
        r = make_app().get("/")
        assert r.json() == {"service": "fws"}

    def test_mounts_nothing_outside_console(self):
        client = make_app()
        assert client.get("/index.html").status_code == 404
        assert client.get("/js/main.js").status_code == 404


class TestAssets:
    def test_no_external_urls_anywhere(self):
        """No CDN, no fonts, no analytics. A robot cell may be air-gapped,
        and every byte the console needs must ship in the wheel."""
        import re
        offenders = []
        for f in WEB.rglob("*"):
            if f.suffix not in (".html", ".css", ".js"):
                continue
            for hit in re.findall(r'https?://[^\s"\')<>]+', f.read_text()):
                offenders.append(f"{f.name}: {hit}")
        assert not offenders, offenders


class TestCaching:
    def test_console_assets_demand_revalidation(self):
        """no-cache on everything under the mount: a stale ES module against
        fresh HTML is a broken console, and browsers cache heuristically
        without it. Unchanged files still answer 304, so this stays cheap."""
        client = make_app()
        for path in (f"{MOUNT}/", f"{MOUNT}/js/main.js", f"{MOUNT}/css/app.css"):
            r = client.get(path)
            assert r.headers.get("cache-control") == "no-cache", path

    def test_the_api_is_not_touched(self):
        r = make_app().get("/")
        assert "cache-control" not in r.headers or \
            r.headers["cache-control"] != "no-cache"


class TestDeveloperPanels:
    """The console claims to expose the whole gateway surface. These pin the
    two halves of that claim: the generic explorer, and the hand-built
    panels for the surfaces where raw JSON is not the useful view."""

    def test_devpanels_ship_and_are_imported(self):
        js = WEB / "js"
        assert (js / "devpanels.js").is_file()
        main = (js / "main.js").read_text()
        assert "devpanels.js" in main, "main.js does not import the dev panels"
        for tab in ("develop", "teach", "config", "commands", "lua", "api",
                    "files", "system"):
            assert f"'{tab}'" in main, f"tab {tab} is not registered"

    def test_the_teach_panel_never_promises_per_point_writes(self):
        """The controller cannot accept a single named point (no RPC; the Lua
        path is a confirmed silent no-op) — the panel must say so, and its
        generated programs must use literal poses so the gateway's path
        pre-flight keeps working."""
        src = (WEB / "js" / "teach.js").read_text()
        assert "no per-point write" in src
        assert "MoveJ(" in src, "generated programs use literal-pose moves"
        assert "GetRobotTeachingPoint" in src
        assert "confirmGateway" in src, "frame/table writes keep the confirm flow"

    def test_the_console_reacts_to_pushed_events(self):
        """The gateway pushes edges on /ws/events. Before this the console
        learned about a fault by watching a 10 Hz sample change, and could
        not learn about a watchdog stop at all -- the gateway halting the arm
        because a client vanished had no way to reach a person."""
        stream = (WEB / "js" / "stream.js").read_text()
        main = (WEB / "js" / "main.js").read_text()
        assert "/ws/events" in stream, "the event socket exists"
        assert "export class Events" in stream
        assert "events.connect()" in main, "and the console opens it"
        assert "audit.watchdog.stop" in main, "the watchdog stop is surfaced"
        assert "fault.latched" in main

    def test_the_event_socket_reads_the_key_at_connect_time(self):
        """The key is typed into the sidebar AFTER boot, and a WebSocket
        carries it from the moment it opens -- so baking it in at
        construction would leave the socket permanently unauthenticated on a
        keyed gateway."""
        stream = (WEB / "js" / "stream.js").read_text()
        i = stream.index("export class Events")
        body = stream[i:]
        assert "this.getKey()" in body, "read at connect, not construction"
        main = (WEB / "js" / "main.js").read_text()
        assert "events.close(); events.connect();" in main, (
            "changing the key must reconnect the event socket")

    def test_the_api_key_never_goes_into_a_url(self):
        """A URL is written to access logs. The key travels as WebSocket
        subprotocols (a header) and as the X-API-Key header on HTTP."""
        for path in (WEB / "js").glob("*.js"):
            src = path.read_text()
            assert "?key=" not in src and "&key=" not in src, path.name
        stream = (WEB / "js" / "stream.js").read_text()
        assert stream.count("wsProtocols(this.getKey())") == 2
        assert "'fws.v1'" in stream and "fws.key." in stream

    def test_a_lease_lost_while_the_page_slept_is_explained(self):
        """On the FR20 a page behind a locked screen sent no heartbeats for
        40 s, the 30 s lease ran out and the arm was stopped. The operator
        came back to 'Control LOST' with no reason."""
        api = (WEB / "js" / "api.js").read_text()
        assert "visibilitychange" in api, "checks the lease on waking"
        assert "e.pageSlept = overdue > 2000 && sent >= this.until" in api
        main = (WEB / "js" / "main.js").read_text()
        assert "info.pageSlept" in main
        assert "take control again" in main.lower()
        # It never takes control back by itself: that is the operator's act.
        i = main.index("state === 'lost'")
        assert "acquire" not in main[i:main.index("syncControls", i)]

    def test_a_keepalive_is_not_treated_as_an_event(self):
        """The gateway sends one when idle so a quiet stream is
        distinguishable from a dead one. Showing it would be noise."""
        stream = (WEB / "js" / "stream.js").read_text()
        assert "'keepalive'" in stream

    def test_the_mode_toggle_never_defaults(self):
        """The controller silently ignores program starts in manual mode --
        nothing fails, nothing runs -- so the mode must be visible, and
        honest. It is not in the telemetry frame: the console reads
        GET /api/v1/robot/mode, renders null (or a gateway without the
        endpoint) as an explicit Unknown third state, gates the switch on
        the same control lease as jog/enable, and locks it while a program
        is running."""
        html = (WEB / "index.html").read_text()
        assert 'id="seg-mode"' in html
        assert 'data-mode="auto"' in html and 'data-mode="manual"' in html
        api_js = (WEB / "js" / "api.js").read_text()
        assert "/api/v1/robot/mode" in api_js
        main = (WEB / "js" / "main.js").read_text()
        assert "loadMode" in main, "the mode is fetched, never assumed"
        assert "'Unknown'" in main, "null renders as Unknown, not a default"
        assert "programRunning" in main, "the toggle locks while a program runs"

    def test_taught_points_live_on_the_gateway_not_in_the_browser(self):
        """A taught point is production data. In localStorage it died with a
        browser profile and no API client or CI job could see it, so the
        panel now reads and writes the gateway's pose store — and migrates
        anything a previous version left behind rather than stranding it."""
        src = (WEB / "js" / "teach.js").read_text()
        assert "/api/v1/poses" in src, "the panel uses the gateway store"
        assert "migrateLegacyPoints" in src, "old browser points are moved"
        # The only localStorage read left for points must be the migration.
        assert "savePoints" not in src, "no writing points to the browser"
        assert src.count("LS_POINTS") <= 3, (
            "LS_POINTS should survive only for the one-time migration")
        assert "stored by the gateway" in src, "the UI says where they live"

    def test_program_generation_is_the_gateways_job(self):
        """The MoveJ prototype and its probed 29-argument arity live in one
        place. Two copies is how they drift."""
        src = (WEB / "js" / "teach.js").read_text()
        assert "/api/v1/poses/program" in src
        assert "function generateProgram" not in src, (
            "the console must not carry a second whole-program generator")

    def test_work_object_reset_sends_exactly_the_identity_frame(self):
        """"Reset to base" is an ordinary frame define whose payload is pinned
        here: all-zero offset in ref 0. If a future edit changes what reset
        sends, this must fail — an operator pressing Reset is owed exactly
        the base frame, not "roughly zero"."""
        src = (WEB / "js" / "teach.js").read_text()
        assert "wf-reset" in src, "the work object card offers a reset"
        i = src.index("#wf-reset")
        body = src[i:i + 700]
        assert "offset: [0, 0, 0, 0, 0, 0]" in body
        assert "ref_frame: 0" in body
        assert "Reset this work object?" in body, \
            "the confirm dialog says reset, not define"

    def test_sim_run_can_never_command_the_robot(self):
        """Sim run animates a ghost through waypoints in the 3D view. Its
        entire path — panel dispatch, shell animation, renderer — must be
        API-free: the one thing a simulation must never do is move the arm."""
        main = (WEB / "js" / "main.js").read_text()
        start = main.index("function simRun")
        end = main.index("document.addEventListener('fws-sim-run'")
        body = main[start:end]
        assert "api." not in body, "simRun must never touch the gateway API"
        assert "setGhost" in body, "simRun drives only the ghost channel"
        # and the renderer labels it so a screenshot cannot lie
        assert "'SIM'" in (WEB / "js" / "stage-worker.js").read_text()

    def test_escape_in_fullscreen_never_reaches_stop(self):
        """The browser overlay says 'press Esc to exit full screen'; obeying
        it must never fire the Esc=STOP robot command."""
        main = (WEB / "js" / "main.js").read_text()
        i_esc = main.index("if (e.key === 'Escape')")
        assert "document.fullscreenElement" in main[i_esc:i_esc + 900], (
            "the Escape handler must yield while fullscreen is active")

    def test_the_workbench_ships_and_its_editor_escapes(self):
        """The Develop workbench is the edit→compile→run→watch loop in one
        view. Its highlighter feeds innerHTML from program source that came
        off the controller, so every token path must escape."""
        js = WEB / "js"
        wb = (js / "workbench.js").read_text()
        assert "workbench.js" in (js / "main.js").read_text()
        assert (WEB / "index.html").read_text().count('data-tab="develop"')
        # every branch of the tokenizer wraps its slice in esc()
        import re
        for m in re.finditer(r"out \+= [^;]+;", wb):
            assert "esc(" in m.group(0), f"unescaped highlighter output: {m.group(0)}"
        # saving goes through the real upload path, run keeps the confirm flow
        assert "/api/v1/programs/" in wb
        assert "confirmGateway" in wb

    def test_the_api_explorer_is_generated_from_the_spec(self):
        """Not a hand-listed set of endpoints: it reads /openapi.json, so a
        route added to the gateway later shows up without a console change."""
        src = (WEB / "js" / "devpanels.js").read_text()
        assert "/openapi.json" in src
        assert "spec.paths" in src

    def test_every_gateway_domain_has_a_panel_reference(self):
        """Every top-level /api/v1 domain the gateway serves is named
        somewhere in the console, so no whole area is invisible."""
        src = "".join((WEB / "js" / f).read_text() for f in
                      ("panels.js", "devpanels.js", "main.js", "api.js"))
        domains = [
            "backup", "capabilities", "commands", "control", "controller",
            "errors", "events", "execution", "files", "force", "frames",
            "gripper", "invoke", "io", "lua", "motion", "points", "programs",
            "robot", "sensors", "state", "system",
        ]
        missing = [d for d in domains if f"/api/v1/{d}" not in src]
        assert not missing, f"no panel touches these domains: {missing}"


class TestSetupPanel:
    """Tool, frame and payload setup. The properties below are the ones that
    would be dangerous or dishonest to lose in a refactor."""

    SRC = (WEB / "js" / "setup.js")

    def test_it_ships_and_is_registered(self):
        main = (WEB / "js" / "main.js").read_text()
        assert "SETUP_PANELS" in main and "['setup', 'Setup'" in main
        assert 'data-tab="setup"' in (WEB / "index.html").read_text()

    def test_it_never_sends_a_motion_command(self):
        """Teaching is jogging plus Capture. This panel only reads where the
        flange is; it must not grow a way to move the arm."""
        src = self.SRC.read_text()
        for path in ("/motion/", "/execution", "/robot/enable", "/invoke",
                     "/move"):
            assert path not in src, f"setup.js reaches {path}"

    def test_the_gateway_does_the_arithmetic(self):
        """The fit shown is the gateway's answer, so what is displayed and
        what would be saved cannot differ."""
        src = self.SRC.read_text()
        assert "/api/v1/setup/tool/solve" in src
        assert "/api/v1/setup/frame/solve" in src
        assert "/api/v1/setup/payload/combine" in src
        assert "Math.sin" not in src and "Math.cos" not in src

    def test_writing_to_the_robot_is_always_confirmed_with_a_reason(self):
        """confirm:true is only ever sent from the one function that has
        just shown the dialog, and that dialog collects the reason."""
        src = self.SRC.read_text()
        assert src.count("confirm: true") == 1
        fn = src[src.index("const writeToRobot"):src.index("const table")]
        assert "confirm: true" in fn and "await dialog(" in fn
        assert "danger: true" in fn and "input:" in fn
        assert fn.index("await dialog(") < fn.index("/apply")

    def test_saved_data_is_not_kept_in_the_browser(self):
        """Only points in progress may live in the tab; saved setup data
        lives on the gateway."""
        src = self.SRC.read_text()
        assert "localStorage" not in src
        assert "sessionStorage" in src


class TestInterfaceQuality:
    """UX properties that are cheap to regress and expensive to notice."""

    def test_no_native_blocking_dialogs(self):
        """window.confirm/prompt/alert block the event loop, cannot be
        styled or given a destructive treatment, and browsers offer to
        suppress them after repeated use — which would silently disable a
        robot confirmation. ui.js provides styled <dialog> replacements."""
        import re
        offenders = []
        for f in (WEB / "js").glob("*.js"):
            if f.name == "ui.js":
                continue          # defines the replacements, names them in docs
            pattern = r"(?<![\w.])(confirm|prompt|alert)\s*\("
            for m in re.finditer(pattern, f.read_text()):
                offenders.append(f"{f.name}: {m.group(1)}()")
        assert not offenders, offenders

    def test_the_type_scale_is_tokenised(self):
        """Twelve ad-hoc sizes, several half a pixel apart, blurred the
        vertical rhythm wherever two components met."""
        import re
        css = (WEB / "css" / "app.css").read_text()
        literals = set(re.findall(r"font-size:\s*([0-9.]+)px", css))
        assert not literals, f"un-tokenised font sizes: {sorted(literals)}"
        for step in ("--fs-2xs", "--fs-xs", "--fs-sm", "--fs-md", "--fs-lg"):
            assert step in css, f"missing type step {step}"

    def test_escape_cannot_reach_stop_from_a_modal(self):
        """Escape inside a confirmation means 'no' — it must cancel the
        dialog, never fall through to the STOP shortcut."""
        main = (WEB / "js" / "main.js").read_text()
        assert "dialog[open]" in main, \
            "the Escape handler does not yield to an open modal"

    def test_the_palette_is_registered_from_several_sources(self):
        main = (WEB / "js" / "main.js").read_text()
        assert main.count("registerPalette") >= 4, \
            "palette should offer panels, actions, endpoints and commands"

    # NOTE: there is deliberately no static test for "`${...}` used inside a
    # quoted string" — the bug that shipped "${skeleton(3)}" as visible text
    # in the System panel. Detecting it in source requires distinguishing JS
    # string delimiters from regex literals AND from HTML attribute quotes
    # inside template literals; three attempts produced only false alarms.
    # The reliable check is rendering: a browser pass over all 13 panels
    # asserting no panel's textContent contains "${". That is run against the
    # live gateway, not here, because it needs a real DOM.

    def test_text_tokens_meet_wcag_aa_on_both_grounds(self):
        """Contrast is measured, not eyeballed: dark --faint once sat at
        2.95:1, under even the 3.0 UI floor, while carrying real words."""
        import re

        def lum(hex_):
            v = [int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            f = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
                 for c in v]
            return 0.2126 * f[0] + 0.7152 * f[1] + 0.0722 * f[2]

        def ratio(a, b):
            hi, lo = sorted((lum(a), lum(b)), reverse=True)
            return (hi + 0.05) / (lo + 0.05)

        css = (WEB / "css" / "app.css").read_text()
        blocks = {
            "dark": css.split(":root {")[1].split("}")[0],
            "light": css.split(':root[data-theme="light"] {')[1].split("}")[0],
        }
        bad = []
        for theme, block in blocks.items():
            tok = dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6});", block))
            for name in ("text", "dim", "faint", "accent", "ok", "warn", "danger"):
                worst = min(ratio(tok[name], tok["surface"]),
                            ratio(tok[name], tok["bg"]))
                if worst < 4.5:
                    bad.append(f"{theme}/--{name} {worst:.2f}:1")
        assert not bad, f"below WCAG AA 4.5:1 — {bad}"

    def test_stage_controls_are_clickable_by_role_and_contained(self):
        """The stage overlay covers the whole canvas with pointer-events:none
        and re-enables its controls. Two bugs shipped here: the view-preset
        segment was omitted from a class allowlist (unclickable), and the
        tool row overflowed the stage sideways and landed under the Master
        panel. Guard both: re-enable by ROLE, and let the top bar WRAP so it
        can never spill past the stage edge."""
        css = (WEB / "css" / "app.css").read_text()
        # role-based re-enable, not a brittle class list
        assert ":is(button, a, input" in css, \
            "stage controls should be re-enabled by role, not by class name"
        # the segment is not singled out, which is what regressed
        assert ".stage-overlay .seg button { pointer-events: auto; }" not in css
        # the top bar wraps so wide toolbars stay inside the stage
        assert "flex-wrap: wrap" in css.split(".stage-top")[1].split("}")[0]

    def test_dialog_module_guards_reuse_and_escape(self):
        """The shared <dialog> is reused for every confirmation. Two bugs
        that could shut the controller down came from that: a stale
        returnValue making Escape read as 'ok', and re-opening an open dialog
        (InvalidStateError → unhandled rejection). Both are guarded in ui.js."""
        ui = (WEB / "js" / "ui.js").read_text()
        assert "d.returnValue = ''" in ui, "returnValue is not reset per dialog"
        assert "if (d.open) d.close('cancel')" in ui, "no re-entrancy guard"
        # OK before Cancel in DOM so implicit submit (Enter) confirms
        ok = ui.index('id="dlg-ok"')
        cancel = ui.index('id="dlg-cancel"')
        assert ok < cancel, "OK must precede Cancel so Enter confirms, not cancels"

    def test_palette_escapes_server_strings(self):
        """The palette lists command names and OpenAPI paths — server data —
        in innerHTML. Every other renderer escapes; this one must too."""
        ui = (WEB / "js" / "ui.js").read_text()
        assert "export const esc" in ui, "ui.js has no escape helper"
        assert "esc(r.it.label)" in ui and "esc(r.it.group)" in ui


class TestTeachAndRelease:
    """The teach-and-release cards are a face on gateway routes. These pin
    the properties that would be dangerous to lose in a refactor."""

    SRC = (WEB / "js" / "release.js").read_text()
    TEACH = (WEB / "js" / "teach.js").read_text()
    GUIDE = (WEB / "js" / "handguide.js").read_text()

    def test_the_console_never_assembles_a_program_itself(self):
        """Sequences are turned into Lua by the gateway, which owns the
        argument counts. A second generator here is how they drift."""
        assert "/program`" in self.SRC and "/api/v1/sequences/" in self.SRC
        assert "MoveJ(" not in self.SRC and "MoveL(" not in self.SRC

    def test_every_release_step_sends_the_hash_it_was_shown(self):
        for step in ("'preview'", "'approve'", "'revoke'"):
            i = self.SRC.index(f"post({step}")
            assert "sha256: v.sha256" in self.SRC[i:i + 200], step

    def test_the_preview_only_drives_the_ghost(self):
        i = self.SRC.index("#rl-sim')")
        body = self.SRC[i:i + 500]
        assert "fws-sim-run" in body and "api." not in body

    def test_nothing_here_starts_a_program(self):
        """Run stays on the Programs panel behind its confirm; go-to has its
        own route with its own refusals."""
        assert "execution/run" not in self.SRC
        assert "ProgramRun" not in self.SRC

    def test_hand_guide_and_goto_use_the_guarded_routes(self):
        assert "/api/v1/handguide/enter" in self.GUIDE
        assert "/api/v1/handguide/points" in self.GUIDE
        assert "/api/v1/teach/goto" in self.SRC
        assert "/api/v1/teach/freedrive" not in self.SRC + self.TEACH
        assert "DragTeachSwitch" not in self.TEACH + self.GUIDE, (
            "hand-guide must not go through the raw invoker")

    def test_leaving_hand_guide_is_never_disabled_by_the_lease(self):
        i = self.GUIDE.index('id="hg-exit"')
        tag = self.GUIDE[self.GUIDE.rindex("<button", 0, i):i + 40]
        assert "data-cmd" not in tag
        for gated in ('id="hg-enter"', 'id="hg-point"'):
            i = self.GUIDE.index(gated)
            assert "data-cmd" in self.GUIDE[i:i + 60]

    def test_hand_guide_never_shows_unknown_as_off(self):
        assert "tag.textContent = 'state unknown'" in self.GUIDE
        assert "s.active === false" in self.GUIDE
        # Entering is confirmed with the gateway's own text and warnings.
        assert "confirmGateway(say(e) + extra" in self.GUIDE

    def test_the_hand_guide_card_heads_its_own_column_on_teach(self):
        """Hand-guiding used to be the first card of a long page. Teach is
        three columns now, so it leads the right one: on screen without
        scrolling, above path recording."""
        assert "handGuideCard($id('#tp-handguide')" in self.TEACH
        side = self.TEACH.index('class="teach-side"')
        guide = self.TEACH.index('id="tp-handguide"')
        assert side < guide < self.TEACH.index('id="tp-pathrecord"')
        assert self.TEACH[side:guide].count('class="card"') == 1

    def test_teach_draws_the_points_and_the_sequence_on_screen(self):
        """The path drawing reads the sequence the editor shows, through the
        editor's own callback, and writes names only through esc()."""
        assert "(steps) => { seqSteps = steps; drawMap(); }" in self.TEACH
        assert "if (onSteps) onSteps(steps);" in self.SRC
        i = self.TEACH.index("function drawMap()")
        body = self.TEACH[i:self.TEACH.index("const renderPoints", i)
                          if "const renderPoints" in self.TEACH[i:] else i + 5000]
        assert "<title>${esc(p.name)}</title>" in body
        assert "createElementNS" not in self.TEACH

    def test_a_repeated_offer_leaves_no_stale_entry_behind(self):
        """Offering a name again removed its card but kept its map entry,
        so the two-card limit could evict another program's offer."""
        main = (WEB / "js" / "main.js").read_text()
        i = main.index("function offerProgram(")
        body = main[i:i + 500]
        assert "offers.get(name)?.remove();\n  offers.delete(name);" in body

    def test_a_long_point_name_is_never_cut_to_match_another(self):
        css = (WEB / "css" / "app.css").read_text()
        assert (".prog-list .prog-name, .teach-points .prog-name {\n"
                "  white-space: normal; overflow: visible;") in css
        assert 'title="${esc(p.name)}: show its numbers and actions"' in self.TEACH

    def test_a_policy_change_carries_a_name_and_a_reason(self):
        i = self.SRC.index("export async function changePolicy")
        body = self.SRC[i:i + 700]
        assert "by: r.by" in body and "reason: r.reason" in body

    def test_an_unknown_output_value_is_not_shown_as_off(self):
        assert "if (!v || v.value == null || !v.trusted)" in self.SRC
        assert "return '<span class=\"tag\">unknown</span>'" in self.SRC

    def test_io_names_use_the_one_signal_map(self):
        assert "/api/v1/io/map" not in self.SRC
        assert "/api/v1/io/named" not in self.SRC
        assert "'/api/v1/io/signals'" in self.SRC
        assert "`/api/v1/signals/${enc(c.name)}`" in self.SRC
        # The map is replaced from the revision the page read, with a reason.
        assert "revision: map.revision, reason, confirm: true" in self.SRC

    def test_the_cards_are_mounted(self):
        panels = (WEB / "js" / "panels.js").read_text()
        assert "releaseCard(" in panels and "ioNamesCard(" in panels
        assert "sequenceCard(" in self.TEACH

    def test_the_templates_panel_sends_form_values_never_program_text(self):
        """The gateway builds from the form values again on deploy, so what
        lands on the controller is what the checks saw. A panel that posted
        its own copy of the Lua would undo that. It also never loads or runs
        a program: that stays on the Programs tab with its confirmation."""
        src = (WEB / "js" / "templates.js").read_text()
        assert "/api/v1/templates" in src and "/deploy" in src
        assert "content:" not in src and "/api/v1/programs" not in src
        assert "/execution" not in src and "/load" not in src
        main = (WEB / "js" / "main.js").read_text()
        assert "TEMPLATE_PANELS" in main


class TestZones:
    """The zone editor edits gateway data and never claims more than that."""

    js = WEB / "js"

    def test_the_editor_and_the_painter_ship_and_are_wired(self):
        assert (self.js / "zones.js").is_file()
        assert (self.js / "zonedraw.js").is_file()
        assert "zones.js" in (self.js / "main.js").read_text()
        # Both renderers paint zones from the same module, so the worker and
        # the fallback cannot draw different cells.
        for name in ("stage-worker.js", "view3d.js"):
            assert "zonedraw.js" in (self.js / name).read_text(), name

    def test_zones_live_on_the_gateway_not_in_the_browser(self):
        src = (self.js / "zones.js").read_text()
        assert "/api/v1/zones" in src
        assert "localStorage" not in src and "sessionStorage" not in src

    def test_the_drawer_says_what_the_check_is_not(self):
        src = (self.js / "zones.js").read_text()
        assert "not a safety function" in src
        assert "Controller-side layer" in src
        # An estimated body, full access and a switched-off check are each
        # surfaced; a zone that is drawn but not enforced must say so.
        assert "estimated" in src and "full_access" in src
        assert "not enforced" in src

    def test_removing_protection_asks_for_a_reason(self):
        src = (self.js / "zones.js").read_text()
        # the definition, then change, delete and switch off
        assert src.count("askReason(") >= 4
        assert "overwrite = true" in src and "confirm=true" in src

    def test_the_console_never_decides_a_move_itself(self):
        """Refusals come from the gateway's answer to the jog, not from a
        check re-implemented in the page."""
        src = (self.js / "zones.js").read_text()
        assert "/motion/" not in src

    def test_the_drawer_and_its_button_are_on_the_stage(self):
        html = (WEB / "index.html").read_text()
        assert 'id="zones-drawer"' in html and 'id="btn-zones"' in html
        assert 'id="zones-chip"' in html


class TestSmallThings:
    def test_an_input_without_a_type_is_styled_like_a_text_field(self):
        css = (WEB / "css" / "app.css").read_text()
        assert "input:not([type])," in css

    def test_messages_do_not_cover_take_control_on_operate(self):
        css = (WEB / "css" / "app.css").read_text()
        assert ('body:has(section[data-tab="operate"]:not([hidden])) #toasts'
                in css)
class TestStopsAreNeverGated:
    """The gateway's stop routes need no control lease and no key. A console
    that greys Stop out until someone takes control hides the one button
    that must always work."""

    js = WEB / "js"

    def test_the_header_stop_and_esc_do_not_wait_for_control(self):
        main = (self.js / "main.js").read_text()
        assert "$('btn-stop').disabled = readOnly;" in main
        assert "take control to stop" not in main
        i = main.index("if (e.key === 'Escape')")
        esc = main[i:main.index("if (typing || e.metaKey", i)]
        assert "doStop(" in esc and "lease.held" not in esc

    def test_the_stop_answer_is_read_not_assumed(self):
        """What the page says of the answer is made in stopsaid.js, which
        test_what_the_console_says_after_a_stop.py runs. doStop hands it
        the answer and shows what comes back."""
        main = (self.js / "main.js").read_text()
        i = main.index("async function doStop(")
        body = main[i:main.index("\n}\n", i)]
        assert "afterOwnStop(label, r," in body and "E-stop" in body
        said = (self.js / "stopsaid.js").read_text()
        assert "r.failed" in said and "r.confirmed !== true" in said
        assert "r.outputs_confirmed === false" in said
        assert "E-stop" in said

    @pytest.mark.parametrize("file, button", [
        ("panels.js", "ex-stop"), ("workbench.js", "wb-stop")])
    def test_the_program_stop_is_not_gated_by_control(self, file, button):
        """Both ask POST /execution/stop, which needs no control. A button
        marked data-cmd is off for a page that is not in control, and
        while another command of the page is on its way."""
        import re
        text = (self.js / file).read_text()
        tag = re.search(rf'<button[^>]*id="{button}"[^>]*>', text).group(0)
        assert "data-cmd" not in tag

    @pytest.mark.parametrize("file", ["panels.js", "workbench.js"])
    def test_the_answer_to_a_program_stop_is_read_too(self, file):
        """The route answers 200 whatever became of its calls. What the
        page says of the answer is made in stopsaid.js."""
        text = (self.js / file).read_text()
        assert text.count("'/api/v1/execution/stop'") == 1
        i = text.index("'/api/v1/execution/stop'")
        handler = text[text.rindex(".onclick", 0, i):text.index("\n  };", i)]
        assert "afterProgramStop(" in handler
        assert "programStopNotThrough(" in handler


class TestStaleFrames:
    def test_an_old_robot_frame_is_not_shown_as_live(self):
        """The gateway repeats its last frame at 10 Hz and says how old it
        is (age_s). Arrival alone must not count as live."""
        stream = (WEB / "js" / "stream.js").read_text()
        assert "f.age_s > MAX_FRAME_AGE_S" in stream
        assert "return 'robot-stale'" in stream
        assert "'robot-stale'" in (WEB / "js" / "main.js").read_text()
class TestOperateColumn:
    """The column beside the 3D view: Master, the sander card, the jog pad."""

    def test_a_card_that_appears_later_cannot_squeeze_the_jog_pad_shut(self):
        """The jog panel used to be the one shrinkable card in the column
        (flex:1; min-height:0), so the sander card collapsed it to a sliver
        on a laptop screen. The column scrolls; no card in it shrinks."""
        import re
        html = (WEB / "index.html").read_text()
        css = (WEB / "css" / "app.css").read_text()
        jog = re.search(r'<div class="panel jog-panel"[^>]*>', html)
        assert jog, "the jog panel lost its class"
        assert "min-height:0" not in jog.group(0).replace(" ", "")
        side = re.search(r"\.side-zone \{[^}]*\}", css).group(0)
        assert "overflow-y: auto" in side
        assert ".side-zone > .panel { flex: none; }" in css


class TestButtonsFollowLiveState:
    js = WEB / "js"

    def test_control_alone_does_not_switch_a_blocked_button_on(self):
        main = (self.js / "main.js").read_text()
        assert "b.disabled = !ready || b.dataset.blocked === '1';" in main

    def test_run_pause_resume_follow_the_execution_state(self):
        panels = (self.js / "panels.js").read_text()
        for needle in ("block(q('#ex-run')", "block(q('#ex-pause')",
                       "block(q('#ex-resume')", "Load a program first."):
            assert needle in panels, needle
        assert "block(q('#ex-stop')" not in panels   # stop is never blocked

    def test_sander_start_follows_what_the_gateway_will_refuse(self):
        sander = (self.js / "sander.js").read_text()
        assert "block($('#sd-on')" in sander
        assert "block($('#sd-off')" not in sander

    def test_a_lost_sander_link_is_never_shown_as_off(self):
        sander = (self.js / "sander.js").read_text()
        assert "state UNKNOWN" in sander
        assert "It was last commanded ON" in sander
        assert "no record — unknown" in sander

    def test_a_fault_that_follows_another_is_shown(self):
        main = (self.js / "main.js").read_text()
        assert "kind === 'fault.followed'" in main
        assert "the first is the likely cause" in main

    def test_deleting_a_program_asks_first(self):
        panels = (self.js / "panels.js").read_text()
        i = panels.index("querySelectorAll('[data-del]')")
        assert "confirmGateway(" in panels[i:i + 500]


class TestNoLeftoverConflict:
    def test_no_merge_conflict_markers_in_anything_shipped(self):
        """A conflict marker in one module is a SyntaxError that stops the
        whole page at "connecting…". It happened once; it is checked now."""
        import re
        bad = []
        for f in WEB.rglob("*"):
            if f.suffix not in (".html", ".css", ".js", ".json"):
                continue
            for n, line in enumerate(f.read_text().splitlines(), 1):
                if re.match(r"^(<{7}|>{7}|={7})( |$)", line):
                    bad.append(f"{f.name}:{n}")
        assert not bad, bad


class TestToolInThe3dView:
    """The arm's meshes stop at the flange. Without a body for the tool the
    3D view shows a sander-carrying arm as a bare flange."""

    js = WEB / "js"

    def test_the_tool_body_runs_from_the_flange_to_the_tcp(self, tmp_path):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        shutil.copy(self.js / "kin.js", tmp_path / "kin.mjs")
        (tmp_path / "run.mjs").write_text(
            "import { toolMesh } from './kin.mjs';\n"
            "const m = toolMesh([0, 0, 120], [0, 0, 128, 0, 0, 0]);\n"
            "const z = m.v.map((p) => p[2]);\n"
            "console.log(JSON.stringify({\n"
            "  lo: Math.min(...z), hi: Math.max(...z),\n"
            "  bad: m.f.flat().filter((i) => !(i >= 0 && i < m.v.length)).length,\n"
            "  none: toolMesh([0, 0, 120], [0, 0, 0, 0, 0, 0]),\n"
            "  unknown: toolMesh([0, 0, 120], null),\n"
            "}));\n")
        out = json.loads(subprocess.run(
            [node, "run.mjs"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)
        assert out["lo"] == pytest.approx(120)
        assert out["hi"] == pytest.approx(248)
        assert out["bad"] == 0
        assert out["none"] is None and out["unknown"] is None

    def test_the_tool_is_redrawn_when_its_frame_changes(self):
        main = (self.js / "main.js").read_text()
        assert "kind === 'audit.frames.tool'" in main
        assert "rereadToolFrame()" in main
        i = main.index("async function loadToolFrame()")
        assert "applyMeshes();" in main[i:main.index("\n}\n", i)]

    def test_every_renderer_draws_a_mesh_past_the_last_link(self):
        view = (self.js / "view3d.js").read_text()
        worker = (self.js / "stage-worker.js").read_text()
        assert "this.frames[Math.min(li, this.frames.length - 1)]" in view
        assert worker.count("frames[Math.min(li, frames.length - 1)]") == 2


class TestRecordAndReplay:
    """One button records a hand-guided path on the controller; Play runs
    it back. The card sends nothing the gateway has not been asked for."""

    js = WEB / "js"

    def test_the_card_is_on_the_teach_tab(self):
        teach = (self.js / "teach.js").read_text()
        assert 'id="tp-pathrecord"' in teach
        assert "pathRecordCard(" in teach

    def test_stop_recording_is_never_gated(self):
        card = (self.js / "pathrecord.js").read_text()
        i = card.index('id="pr-finish"')
        tag = card[card.rindex("<button", 0, i):card.index(">", i)]
        assert "data-cmd" not in tag
        assert "'/api/v1/handguide/recordings/finish'" in card
        j = card.index("$('#pr-finish').onclick")
        finish = card[j:card.index("$('#pr-pick').onchange", j)]
        assert "'/api/v1/handguide/exit'" in finish

    def test_record_and_play_wait_for_control(self):
        card = (self.js / "pathrecord.js").read_text()
        for ident in ("pr-rec", "pr-play", "pr-start", "pr-del"):
            i = card.index(f'id="{ident}"')
            assert "data-cmd" in card[i:card.index(">", i)], ident

    def test_play_is_confirmed_with_the_gateways_own_text(self):
        card = (self.js / "pathrecord.js").read_text()
        i = card.index("$('#pr-play').onclick")
        play = card[i:card.index("$('#pr-del').onclick", i)]
        assert "e.status === 400" in play and "confirmGateway(say(e)" in play
        assert "confirm: true" in play
        assert play.index("confirmGateway") < play.index("confirm: true")

    def test_the_preview_keeps_the_first_and_last_sample(self, tmp_path):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        for name in ("pathrecord", "handguide", "ui", "api", "words",
                     "readings", "withheld"):
            shutil.copy(self.js / f"{name}.js", tmp_path / f"{name}.js")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "run.js").write_text(
            "globalThis.document = { addEventListener() {} };\n"
            "const { previewPoints } = await import('./pathrecord.js');\n"
            "const rows = Array.from({ length: 500 },\n"
            "  (_, i) => [i / 10, i, 1, 2, 3, 4, 5]);\n"
            "const p = previewPoints(rows, 60);\n"
            "console.log(JSON.stringify({ n: p.length, first: p[0],\n"
            "  last: p[p.length - 1], none: previewPoints([]) }));\n")
        out = json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)
        assert out["n"] <= 61
        assert out["first"] == [0, 1, 2, 3, 4, 5]
        assert out["last"] == [499, 1, 2, 3, 4, 5]
        assert out["none"] == []


class TestPlaySaysWhatIsInTheWay:
    """A refused Play must not look like a dead button: the card lists the
    blockers from the gateway's own answers before it is pressed."""

    js = WEB / "js"

    def _run(self, tmp_path, args):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        for name in ("pathrecord", "handguide", "ui", "api", "words",
                     "readings", "withheld"):
            shutil.copy(self.js / f"{name}.js", tmp_path / f"{name}.js")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "run.js").write_text(
            "globalThis.document = { addEventListener() {} };\n"
            "const { playBlockers } = await import('./pathrecord.js');\n"
            f"console.log(JSON.stringify(playBlockers(...{json.dumps(args)})"
            ".map((b) => b.code)));\n")
        return json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)

    def test_every_blocker_is_named_in_the_order_to_fix_it(self, tmp_path):
        codes = self._run(tmp_path, [
            {"goto_enabled": False}, {"session": None, "mode": "manual"},
            {"known": True, "at_start": False, "error_deg": 32.42}])
        assert codes == ["goto", "mode", "start"]

    def test_nothing_is_listed_when_play_can_go(self, tmp_path):
        codes = self._run(tmp_path, [
            {"goto_enabled": True}, {"session": None, "mode": "auto"},
            {"known": True, "at_start": True, "error_deg": 0.1}])
        assert codes == []

    def test_a_missing_answer_is_not_called_a_blocker(self, tmp_path):
        assert self._run(tmp_path, [None, None, None]) == []
        assert self._run(tmp_path, [
            None, {"session": None}, {"known": False, "at_start": False}]) == []

    def test_play_stays_live_so_the_gateway_still_answers(self):
        card = (self.js / "pathrecord.js").read_text()
        i = card.index("const why = state && state.recording")
        shown = card[i:card.index("const loadGates", i)]
        assert "block($('#pr-play')" not in shown
        assert 'id="pr-goto-on" data-cmd="1"' in shown


class TestAReplayThePanelCannotStop:
    """Measured on the FR20 (2026-12-14): the controller answered no
    command, stops included, for the 22 minutes a replay ran. The card must
    never say that Stop works during a replay."""

    js = WEB / "js"

    def _banner(self, tmp_path, arg):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        for name in ("pathrecord", "handguide", "ui", "api", "words",
                     "readings", "withheld"):
            shutil.copy(self.js / f"{name}.js", tmp_path / f"{name}.js")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "run.js").write_text(
            "globalThis.document = { addEventListener() {} };\n"
            "const { replayBanner } = await import('./pathrecord.js');\n"
            f"console.log(JSON.stringify(replayBanner({json.dumps(arg)})));\n")
        return json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)

    def test_no_replay_no_banner(self, tmp_path):
        assert self._banner(tmp_path, None) == ""

    def test_a_running_replay_points_at_the_estop(self, tmp_path):
        out = self._banner(tmp_path, {
            "name": "testtt", "for_s": 65, "controller_answers": None,
            "stop_asked": False})
        assert "REPLAYING testtt" in out
        assert "E-stop or the pendant" in out
        assert "banner warn" in out

    def test_a_silent_controller_is_said_plainly(self, tmp_path):
        out = self._banner(tmp_path, {
            "name": "testtt", "for_s": 300, "controller_answers": False,
            "stop_asked": True})
        assert "NOT answering" in out and "banner danger" in out
        assert "has not been seen to end" in out

    def test_the_card_does_not_promise_a_stop(self):
        src = (self.js / "pathrecord.js").read_text()
        assert "Stop always works" not in src
        assert "Stop is in the header" not in src

    def _speed_line(self, tmp_path, args):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        for name in ("pathrecord", "handguide", "ui", "api", "words",
                     "readings", "withheld"):
            shutil.copy(self.js / f"{name}.js", tmp_path / f"{name}.js")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "run.js").write_text(
            "globalThis.document = { addEventListener() {} };\n"
            "const { speedLine } = await import('./pathrecord.js');\n"
            f"console.log(JSON.stringify(speedLine(...{json.dumps(args)})));\n")
        return json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)

    def test_an_unknown_global_speed_is_said(self, tmp_path):
        out = self._speed_line(tmp_path, [{"known": False}, 25, 20.8])
        assert "unknown" in out and "Set it before Play" in out

    def test_a_speed_the_gateway_no_longer_vouches_for_is_said(
            self, tmp_path):
        """Set from here once, and the gateway has lost sight of the
        controller since: the card says why and what was last set, and does
        no sums with that value."""
        why = ("The status connection the gateway had to the controller "
               "when the speed was set has ended since, as it does when "
               "the controller restarts.")
        out = self._speed_line(tmp_path, [
            {"known": False, "percent": None, "why": why,
             "last_set": {"percent": 100, "set_at": 1.0, "age_s": 7200}},
            25, 20.8])
        assert out.startswith("unknown. ")
        assert why in out
        assert "last set from here to 100% (2 h ago)" in out
        assert "Set it again before Play" in out
        assert "of the recorded speed" not in out

    def test_the_card_does_the_multiplication(self, tmp_path):
        """25% of a 5% global speed took 22 minutes on the FR20."""
        out = self._speed_line(tmp_path, [
            {"known": True, "percent": 5, "age_s": 3600}, 25, 20.8])
        assert "1.25% of the recorded speed" in out
        assert "27:44" in out

    @staticmethod
    def _reported(**over):
        return {"speed_scale_auto": 0.5, "speed_scale_manual": 0.2,
                "fresh": True, "age_s": 0.01, "confirmed": False, **over}

    def test_what_the_controller_reports_is_said_beside_a_known_speed(
            self, tmp_path):
        """An answer without the comparison, as a gateway before it gave:
        the two values, and that they are not confirmed."""
        out = self._speed_line(tmp_path, [
            {"known": True, "percent": 50, "age_s": 10,
             "reported": self._reported()}, 25, 20.8])
        assert "last set from here: 50%" in out
        assert ("The controller's status reads 0.5 for automatic mode and "
                "0.2 for manual mode") in out
        assert "is not confirmed" in out

    def test_a_status_that_agrees_is_said_and_the_pendant_is_not_blamed(
            self, tmp_path):
        """The controller says the speed that was set: the card says so,
        and drops the caution that the pendant can have changed it."""
        out = self._speed_line(tmp_path, [
            {"known": True, "percent": 50, "age_s": 10,
             "reported": self._reported(agrees=True, not_compared=None)},
            25, 20.8])
        assert out.startswith("last set from here: 50% (10 s ago). ")
        assert "the pendant can have changed it" not in out
        assert out.endswith(
            " The controller's status reads 0.5 for automatic mode and 0.2 "
            "for manual mode; the automatic-mode value agrees with the "
            "speed set.")
        assert "12.5% of the recorded speed" in out

    def test_a_status_that_was_not_compared_is_said_with_the_reason(
            self, tmp_path):
        why_not = ("measured in automatic mode only, and the status does "
                   "not say that the controller is in automatic mode")
        out = self._speed_line(tmp_path, [
            {"known": True, "percent": 50, "age_s": 10,
             "reported": self._reported(agrees=None,
                                        not_compared=why_not)},
            25, 20.8])
        assert "the pendant can have changed it" in out
        assert out.endswith(
            "for manual mode; not compared with the speed set: "
            f"{why_not}.")

    def test_a_status_that_says_another_speed_is_said_once(self, tmp_path):
        """The gateway's reason names both values. The card adds what the
        status reads and no second verdict."""
        why = ("The controller's status carries 30% as the global speed "
               "in automatic mode, and 100% was last set through this "
               "gateway. The gateway does not vouch for a speed that the "
               "controller's own status contradicts.")
        out = self._speed_line(tmp_path, [
            {"known": False, "percent": None, "why": why,
             "last_set": {"percent": 100, "set_at": 1.0, "age_s": 300},
             "reported": self._reported(speed_scale_auto=0.3, agrees=False,
                                        not_compared=None)}, 25, 20.8])
        assert out.startswith(f"unknown. {why} It was last set from here "
                              "to 100% (5 min ago). Set it again before "
                              "Play")
        assert out.endswith(" The controller's status reads 0.3 for "
                            "automatic mode and 0.2 for manual mode.")
        assert "agrees" not in out and "not confirmed" not in out
        assert "of the recorded speed" not in out

    def test_beside_an_unknown_speed_it_is_not_taken_as_the_speed(
            self, tmp_path):
        nothing = ("the gateway vouches for no speed now, so there is "
                   "nothing to compare with")
        for gs in ({"known": False, "reported": self._reported(
                        agrees=None, not_compared=nothing)},
                   {"known": False, "why": "It has ended.",
                    "last_set": {"percent": 100, "age_s": 60},
                    "reported": self._reported(
                        agrees=None, not_compared=nothing)}):
            out = self._speed_line(tmp_path, [gs, 25, 20.8])
            assert out.endswith("for manual mode; the gateway does not "
                                "take that as the speed.")
            assert "nothing to compare" not in out

    def test_and_beside_an_unknown_one(self, tmp_path):
        for gs in ({"known": False, "reported": self._reported()},
                   {"known": False, "why": "It has ended.",
                    "last_set": {"percent": 100, "age_s": 60},
                    "reported": self._reported()}):
            out = self._speed_line(tmp_path, [gs, 25, 20.8])
            assert out.startswith(("unknown", "not set from here yet"))
            assert "The controller's status reads 0.5 for automatic" in out

    def test_no_sums_are_done_with_what_the_controller_reports(
            self, tmp_path):
        out = self._speed_line(tmp_path, [
            {"known": False, "reported": self._reported()}, 25, 20.8])
        assert "of the recorded speed" not in out

    def test_a_value_the_controller_does_not_send_is_said_so(self, tmp_path):
        out = self._speed_line(tmp_path, [
            {"known": False, "reported": self._reported(
                speed_scale_manual=None)}, 25, 20.8])
        assert "0.5 for automatic mode and nothing for manual mode" in out

    def test_status_that_is_not_fresh_is_said_so(self, tmp_path):
        out = self._speed_line(tmp_path, [
            {"known": False, "reported": self._reported(
                fresh=False, age_s=42.0)}, 25, 20.8])
        assert "in status that is 42 s old" in out

    def test_nothing_is_added_without_it(self, tmp_path):
        for gs in ({"known": True, "percent": 5, "age_s": 3600},
                   {"known": True, "percent": 5, "age_s": 3600,
                    "reported": None}):
            out = self._speed_line(tmp_path, [gs, 25, 20.8])
            assert "status reads" not in out


class TestToolInputsThatExist:
    def test_the_io_panel_reads_two_tool_inputs_not_four(self):
        src = (WEB / "js" / "panels.js").read_text()
        assert "'tool_digital_in', 'TDI', 2," in src
        assert "'tool_digital_in', 'TDI', 4," not in src


class TestForceControlCard:
    """Force control the controller may still have on (fairino-fws #37)."""

    js = WEB / "js"

    def _card(self, tmp_path, arg):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        shutil.copy(self.js / "forcectl.js", tmp_path / "forcectl.js")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "run.js").write_text(
            "const { forceBanner } = await import('./forcectl.js');\n"
            f"console.log(JSON.stringify(forceBanner({json.dumps(arg)})));\n")
        return json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)

    def test_hidden_unless_it_may_be_on(self, tmp_path):
        assert self._card(tmp_path, None) == {"show": False}
        for state in ("unknown", "off_sent"):
            assert self._card(tmp_path, {"state": state})["show"] is False

    def test_names_the_fault_and_offers_the_off(self, tmp_path):
        out = self._card(tmp_path, {"state": "may_be_on", "fault": "1/115",
                                    "off_available": True})
        assert out["show"] is True and "1/115" in out["text"]
        assert out["offEnabled"] is True and "No motion" in out["offTitle"]

    def test_no_measured_off_disables_the_button_and_says_why(self, tmp_path):
        out = self._card(tmp_path, {"state": "may_be_on", "fault": "1/149",
                                    "off_available": False,
                                    "off_measured_on": ["3.8.1.1"]})
        assert out["offEnabled"] is False
        assert "3.8.1.1" in out["offTitle"]

    def test_it_never_claims_the_cause_of_1_149(self):
        src = (self.js / "forcectl.js").read_text()
        out_text = src.split("export function forceBanner")[1]
        assert "causes" not in out_text and "caused" not in out_text

    def test_a_force_motion_block_shows_with_the_restart_button(self, tmp_path):
        out = self._card(tmp_path, {
            "state": "off_sent",
            "force_motion": {"blocked": True, "fault": "1/115"}})
        assert out["show"] is True and out["blocked"] is True
        assert "1/115" in out["text"] and "Restart the controller" in out["text"]
        assert "power-cycled" in out["restartTitle"]

    def _drift(self, tmp_path, arg):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        shutil.copy(self.js / "forcectl.js", tmp_path / "forcectl.js")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "run.js").write_text(
            "const { driftLine } = await import('./forcectl.js');\n"
            f"console.log(JSON.stringify(driftLine({json.dumps(arg)})));\n")
        return json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)

    def test_drift_line_colours_by_state(self, tmp_path):
        assert self._drift(tmp_path, None) == {"show": False}
        ok = self._drift(tmp_path, {"state": "ok", "detail": "0.3 N since the zero"})
        assert ok["cls"] == "ok" and "0.3 N" in ok["text"]
        bad = self._drift(tmp_path, {"state": "rezero", "detail": "2.4 N"})
        assert bad["cls"] == "err" and bad["text"].startswith("Zero again")
        away = self._drift(tmp_path, {"state": "not_comparable",
                                      "detail": "the arm is 12.0 deg from"})
        assert away["cls"] == "dim" and "12.0 deg" in away["text"]

    def test_a_block_offers_the_in_air_verify(self, tmp_path):
        out = self._card(tmp_path, {
            "state": "off_sent",
            "force_motion": {"blocked": True, "fault": "1/115"}})
        assert "verify" in out["text"] and "in the air" in out["text"]
        hand = self._card(tmp_path, {
            "state": "unknown",
            "force_motion": {"blocked": True, "fault": "set by hand"}})
        assert "(set by hand)" in hand["text"] and "fault set" not in hand["text"]

    def test_verify_buttons_are_wired(self):
        html = (WEB / "index.html").read_text()
        main = (self.js / "main.js").read_text()
        for el in ("force-banner-allow", "force-banner-verified", "ft-drift"):
            assert f'id="{el}"' in html and el in main
        api = (self.js / "api.js").read_text()
        for route in ("/force/control/allow-once", "/force/control/verified",
                      "/force/drift"):
            assert route in api

    def test_no_block_means_no_restart_button(self, tmp_path):
        out = self._card(tmp_path, {"state": "may_be_on", "fault": "1/115",
                                    "off_available": True,
                                    "force_motion": {"blocked": False}})
        assert out["blocked"] is False and "blocked" not in out["text"]

    def test_the_restart_button_is_wired(self):
        html = (WEB / "index.html").read_text()
        assert 'id="force-banner-restarted"' in html
        main = (self.js / "main.js").read_text()
        assert "forceControlRestarted(note)" in main
        api = (self.js / "api.js").read_text()
        assert "/api/v1/force/control/restarted" in api

    def test_the_page_has_the_card_and_main_wires_it(self):
        html = (WEB / "index.html").read_text()
        assert 'id="force-banner"' in html and 'id="force-banner-off"' in html
        main = (self.js / "main.js").read_text()
        assert "force.control_may_be_on" in main
        assert "refreshForceControl()" in main


class TestFaultCertainty:
    """Fault meanings per firmware (fairino-fws #39)."""

    js = WEB / "js"

    def _render(self, tmp_path, fault):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        for name in ("faultinfo", "ui", "words"):
            shutil.copy(self.js / f"{name}.js", tmp_path / f"{name}.js")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "run.js").write_text(
            "globalThis.document = { addEventListener() {} };\n"
            "const { faultHtml, faultLine } = await import('./faultinfo.js');\n"
            f"const f = {json.dumps(fault)};\n"
            "console.log(JSON.stringify([faultHtml(f), faultLine(f)]));\n")
        return json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)

    def test_a_code_the_firmware_manual_lacks_gets_no_3_9_label(self, tmp_path):
        html, line = self._render(tmp_path, {
            "faulted": True, "code": "1/149", "group": "Command point error",
            "description": None, "resettable": None, "certainty": "unknown",
            "software": "v3.8.1.1",
            "table_3_9_2_says": "Joint status word feedback abnormal",
            "seen_on_this_firmware": "J5 moving smoothly to 90.000 deg",
            "note": "1/149 is not in the manual for robot software 3.8.1"})
        assert "meaning unknown on v3.8.1.1" in html
        assert "not used as the meaning here" in html
        assert "J5 moving smoothly" in html
        assert "status word" not in line and "meaning unknown" in line

    def test_an_older_firmware_meaning_is_marked_uncertain(self, tmp_path):
        html, _ = self._render(tmp_path, {
            "faulted": True, "code": "4/2", "group": "Collision",
            "description": "Collision detected on axis 2", "resettable": True,
            "certainty": "uncertain", "software": "v3.8.5.1"})
        assert "3.9.2 meaning, uncertain on v3.8.5.1" in html

    def test_an_older_gateway_still_renders(self, tmp_path):
        html, _ = self._render(tmp_path, {
            "faulted": True, "code": "1/117", "group": "Command point error",
            "description": "RY over max angle", "resettable": True,
            "observed": "FR20, 16 Dec"})
        assert "seen on our robots" in html


class TestControllerCard:
    """One place for what the controller is and how far to trust it."""

    js = WEB / "js"

    def _rows(self, tmp_path, arg):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        shutil.copy(self.js / "controller.js", tmp_path / "controller.js")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "run.js").write_text(
            "const { controllerRows } = await import('./controller.js');\n"
            f"console.log(JSON.stringify(controllerRows({json.dumps(arg)})));\n")
        rows = json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)
        return {r["label"]: r for r in rows}

    def test_nothing_reported_is_never_shown_as_fine(self, tmp_path):
        rows = self._rows(tmp_path, {})
        for label in ("Robot software", "Call shapes", "Layout",
                      "Controller comms-loss stop", "Program heartbeat",
                      "Mode in the controller"):
            assert rows[label]["value"] == "not reported"
            assert rows[label]["tone"] == "warn"

    def test_a_force_motion_block_is_bad(self, tmp_path):
        rows = self._rows(tmp_path, {"force": {
            "state": "off_sent",
            "force_motion": {"blocked": True, "fault": "1/115",
                             "what_to_do": "Restart the controller"}}})
        row = rows["Moves with force control on"]
        assert row["tone"] == "bad" and "1/115" in row["value"]
        assert "Restart" in row["detail"]
        ok = self._rows(tmp_path, {"force": {"state": "unknown",
                                             "force_motion": {"blocked": False}}})
        assert ok["Moves with force control on"]["tone"] == "ok"

    def test_a_stale_frame_and_a_misfit_call_are_bad(self, tmp_path):
        rows = self._rows(tmp_path, {
            "firmware": {"software": "v3.8.1.1", "level": "verified",
                         "calls": [{"method": "MoveL", "verdict": "does not fit"},
                                   {"method": "Mode", "verdict": "fits"}]},
            "health": {"frame_len": 429, "frame_layout": "v3.8.1.1",
                       "frame_hz": 9.8, "stream_fresh": False,
                       "stream_age_s": 2.1, "status_fields_unconfirmed": []}})
        assert rows["Call shapes"]["tone"] == "bad"
        assert "MoveL" in rows["Call shapes"]["detail"]
        assert rows["Rate"]["tone"] == "bad" and "Stale" in rows["Rate"]["detail"]

    def test_heartbeat_and_force_state(self, tmp_path):
        rows = self._rows(tmp_path, {
            "heartbeat": {"enabled": True, "proven": False,
                          "writer": {"ok": False}},
            "force": {"state": "may_be_on", "reason": "fault 1/115"},
            "watchdog": {"supported": False}})
        assert rows["Program heartbeat"]["value"] == "on, writes FAILING"
        assert rows["Program heartbeat"]["tone"] == "bad"
        assert rows["Mode in the controller"]["value"] == "may still be ON"
        assert "3.9.4" in rows["Controller comms-loss stop"]["detail"]

    def test_a_cnde_source_needs_no_layout(self, tmp_path):
        rows = self._rows(tmp_path, {"health": {
            "telemetry_source": "cnde", "frame_len": None,
            "frame_layout": "cnde", "frame_hz": 20.0, "stream_fresh": True,
            "cnde_refused_fields": ["line_number"], "cnde_bad_frames": 2}})
        assert rows["Source"]["value"] == "CNDE · fields by name"
        assert rows["Source"]["tone"] == "ok"
        assert "line_number" in rows["Source"]["detail"]
        assert "Layout" not in rows
        assert rows["Frames dropped"]["tone"] == "warn"

    # With robot.telemetry_source auto the 8083 frame stands in until the
    # controller accepts CNDE, and the gateway says so in a note. Until
    # 0.1.0a22 the row read "This controller does not offer CNDE" whenever
    # the gateway had settled on 8083, also on an FR20 that offers it and
    # was not reachable when the gateway started (24 Dec 2026).
    NOTE = ("The 8083 frame stands in: the controller has not accepted a "
            "CNDE configuration on port 20005 (last try: TimeoutError: "
            "timed out). It is asked again every 5 s, and CNDE becomes the "
            "source when it accepts.")

    def _standing_in(self, tmp_path, software):
        arg = {"health": {
            "telemetry_source": "8083", "telemetry_source_decision": "8083",
            "telemetry_source_note": self.NOTE,
            "frame_len": 433, "frame_layout": "v3.8.5.1", "frame_hz": 10,
            "stream_fresh": True, "status_fields_unconfirmed": []}}
        if software:
            arg["firmware"] = {"software": software, "level": "verified"}
        return self._rows(tmp_path, arg)

    def test_an_older_robot_says_why_it_is_on_8083(self, tmp_path):
        rows = self._standing_in(tmp_path, "v3.8.5.1")
        assert rows["Source"]["tone"] == ""
        assert "before 3.9.5" in rows["Source"]["detail"]
        assert "asked again every 5 s" in rows["Source"]["detail"]
        assert rows["Layout"]["tone"] == "ok"

    def test_slow_data_on_a_robot_that_offers_cnde_is_a_warning(self, tmp_path):
        rows = self._standing_in(tmp_path, "v3.9.8")
        assert rows["Source"]["value"] == "8083 · standing in for CNDE"
        assert rows["Source"]["tone"] == "warn"
        assert "asked again every 5 s" in rows["Source"]["detail"]
        assert "does not offer" not in rows["Source"]["detail"]
        assert "before 3.9.5" not in rows["Source"]["detail"]

    def test_standing_in_on_unknown_robot_software_claims_nothing(self, tmp_path):
        rows = self._standing_in(tmp_path, None)
        assert rows["Source"]["value"] == "8083 · standing in for CNDE"
        assert rows["Source"]["tone"] == ""
        assert rows["Source"]["detail"] == self.NOTE

    def test_which_robot_software_has_cnde(self, tmp_path):
        got = self._call(
            tmp_path,
            "['v3.9.5', 'V3.9.8', 'v3.10.0', 'v4.0.2', 'v3.9.4', "
            "'v3.8.5.1', 'v2.9.9', '', 'unknown'].map(m.offersCnde)")
        assert got == [True, True, True, True, False, False, False,
                       None, None]

    def test_8083_by_setting_is_not_called_a_stand_in(self, tmp_path):
        rows = self._rows(tmp_path, {
            "firmware": {"software": "v3.9.8", "level": "verified"},
            "health": {
                "telemetry_source": "8083", "telemetry_source_decision": None,
                "telemetry_source_note": None,
                "frame_len": 657, "frame_layout": "v3.9.8", "frame_hz": 10,
                "stream_fresh": True, "status_fields_unconfirmed": []}})
        assert rows["Source"]["value"] == "8083 · fixed frame"
        assert rows["Source"]["tone"] == ""
        assert "earn trust by evidence" in rows["Source"]["detail"]

    def test_the_tab_is_wired(self):
        assert 'data-tab="controller"' in (WEB / "index.html").read_text()
        assert "['controller', 'Controller'" in (self.js / "main.js").read_text()

    # --- Arm model: what the gateway found when it compared the chain it
    # serves with the connected controller (fairino-fws, GET /api/v1/model,
    # `fit`). The 3D view and the zone check rest on that chain.

    FR20_SAYS = ("the built-in chain agrees with this controller (12 "
                 "GetForwardKin answers, 0.00024 mm RMS; largest difference "
                 "in a length 0.0 mm; flange 120.0 mm, the active tool "
                 "taken off)")

    def _call(self, tmp_path, expression):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        shutil.copy(self.js / "controller.js", tmp_path / "controller.js")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "run.js").write_text(
            "const m = await import('./controller.js');\n"
            f"console.log(JSON.stringify({expression} ?? null));\n")
        return json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)

    def test_no_answer_about_the_model_is_not_shown_as_fine(self, tmp_path):
        rows = self._rows(tmp_path, {})
        assert rows["Link lengths"]["group"] == "Arm model"
        assert rows["Link lengths"]["value"] == "not reported"
        assert rows["Link lengths"]["tone"] == "warn"
        assert "Flange" not in rows

    def test_a_chain_that_agrees_is_fine_and_says_it_in_the_gateways_words(
            self, tmp_path):
        rows = self._rows(tmp_path, {"model": {"model": "fr20", "fit": {
            "accepted": True, "built_in": "agrees",
            "verdict": self.FR20_SAYS, "work_frame": "none",
            "flange": {"mm": 120.0, "from": "controller",
                       "tool_offset_mm": [0.0, 0.0, 128.0]}}}})
        row = rows["Link lengths"]
        assert row["value"] == "agree with this controller"
        assert row["tone"] == "ok"
        assert row["detail"] == "T" + self.FR20_SAYS[1:] + "."
        flange = rows["Flange"]
        assert flange["value"] == "120 mm" and flange["tone"] == "ok"
        assert flange["detail"] == (
            "The controller's end point less the active tool "
            "(0, 0, 128 mm).")

    def test_a_chain_not_compared_yet_is_a_warning(self, tmp_path):
        rows = self._rows(tmp_path, {"model": {"model": "fr5", "fit": None}})
        row = rows["Link lengths"]
        assert row["value"] == "not compared yet" and row["tone"] == "warn"
        assert "unchecked" in row["detail"]
        assert "Flange" not in rows

    def test_other_lengths_than_the_built_in_ones_are_a_warning(
            self, tmp_path):
        said = ("this controller's link lengths DIFFER from the built-in "
                "chain in d1, d4 by up to 28.0 mm -- its own lengths are "
                "used (12 GetForwardKin answers, 0.0 mm RMS; flange 100.0 "
                "mm, no tool active); the zone body is now an estimate")
        rows = self._rows(tmp_path, {"model": {"model": "fr5", "fit": {
            "accepted": True, "built_in": "replaced", "verdict": said,
            "work_frame": "none",
            "flange": {"mm": 100.0, "from": "controller",
                       "tool_offset_mm": [0.0, 0.0, 0.0]}}}})
        row = rows["Link lengths"]
        assert row["value"] == "this controller's own"
        assert row["tone"] == "warn"
        assert "DIFFER" in row["detail"]
        assert rows["Flange"]["detail"] == (
            "The controller's end point; no tool was active.")

    def test_the_simulator_is_named_and_is_neither_fine_nor_bad(
            self, tmp_path):
        rows = self._rows(tmp_path, {"model": {"model": "fr5", "fit": {
            "accepted": True, "built_in": "simulator", "samples": 12,
            "verdict": "this is the gateway's own simulator; the built-in "
                       "chain is served for drawing and was not compared"}}})
        row = rows["Link lengths"]
        assert row["value"] == "simulator, not compared"
        assert row["tone"] == ""
        assert "Flange" not in rows

    def test_a_fitted_arm_is_fine_when_it_matches_the_published_lengths(
            self, tmp_path):
        fit = {"accepted": True, "work_frame": "none",
               "verdict": "fitted from 12 GetForwardKin answers, 0.0 mm "
                          "RMS; flange 106.0 mm, the active tool taken off; "
                          "agrees with the published lengths",
               "published": {"agrees": True, "differs_in": []},
               "flange": {"mm": 106.0, "from": "controller",
                          "tool_offset_mm": [0.0, 0.0, 128.0]}}
        rows = self._rows(tmp_path, {"model": {"model": "fr10", "fit": fit}})
        assert rows["Link lengths"]["value"] == "fitted to this controller"
        assert rows["Link lengths"]["tone"] == "ok"
        differs = {**fit, "published": {"agrees": False,
                                        "differs_in": ["d1"]}}
        rows = self._rows(tmp_path, {"model": {"model": "fr10",
                                               "fit": differs}})
        assert rows["Link lengths"]["value"] == "fitted to this controller"
        assert rows["Link lengths"]["tone"] == "warn"

    @pytest.mark.parametrize("flange,value,detail", [
        ({"mm": 100.0, "from": "built_in",
          "why": "the active tool's offset could not be read from this "
                 "controller"},
         "100 mm",
         "Built in, not compared: the active tool's offset could not be "
         "read from this controller."),
        ({"mm": 106.0, "from": "published", "why": "it could not be read"},
         "106 mm",
         "The published distance for this model: it could not be read."),
        ({"mm": 234.5, "from": "end_point", "why": "nothing is published"},
         "234.5 mm",
         "The fitted end point, which includes any active tool: nothing is "
         "published."),
    ])
    def test_a_flange_that_is_not_the_controllers_own_is_a_warning(
            self, tmp_path, flange, value, detail):
        rows = self._rows(tmp_path, {"model": {"model": "fr5", "fit": {
            "accepted": True, "built_in": "agrees", "verdict": "x",
            "work_frame": "none", "flange": flange}}})
        assert rows["Flange"]["value"] == value
        assert rows["Flange"]["tone"] == "warn"
        assert rows["Flange"]["detail"] == detail

    def test_a_work_frame_that_could_not_be_read_is_said(self, tmp_path):
        rows = self._rows(tmp_path, {"model": {"model": "fr5", "fit": {
            "accepted": True, "built_in": "agrees", "verdict": "x",
            "work_frame": "not read",
            "flange": {"mm": 100.0, "from": "controller",
                       "tool_offset_mm": [0.0, 0.0, 0.0]}}}})
        assert rows["Flange"]["detail"].endswith(
            " The active work frame could not be read.")

    def test_a_refused_model_is_bad_and_says_why(self, tmp_path):
        rows = self._rows(tmp_path, {"model": {
            "no_model": True,
            "message": "no kinematic model for FR5: no FR chain of any "
                       "lengths reproduces this controller's kinematics.",
            "fit": {"accepted": False, "built_in": "refused",
                    "verdict": "NO MODEL -- no FR chain of any lengths "
                               "reproduces this controller's kinematics"}}})
        row = rows["Link lengths"]
        assert row["value"] == "NO MODEL" and row["tone"] == "bad"
        assert row["detail"].startswith("No kinematic model for FR5")
        assert "Flange" not in rows

    def test_a_model_not_fitted_yet_is_bad_and_says_so(self, tmp_path):
        rows = self._rows(tmp_path, {"model": {
            "no_model": True, "fit": None,
            "message": "no kinematic model for FR10 yet. The gateway fits "
                       "one from the controller's own GetForwardKin at "
                       "startup."}})
        row = rows["Link lengths"]
        assert row["value"] == "NO MODEL" and row["tone"] == "bad"
        assert "FR10 yet" in row["detail"]

    def test_an_older_gateway_without_the_sentence_still_shows_the_finding(
            self, tmp_path):
        rows = self._rows(tmp_path, {"model": {"model": "fr5", "fit": {
            "accepted": True, "built_in": "agrees"}}})
        assert rows["Link lengths"]["value"] == "agree with this controller"
        assert rows["Link lengths"]["detail"] == ""

    def test_the_gateways_404_becomes_what_the_card_shows(self, tmp_path):
        got = self._call(tmp_path, """m.modelAnswer({status: 404, body: {
            detail: {message: 'no kinematic model for FR10 yet.',
                     fit: null, arm: {}}}})""")
        assert got == {"no_model": True, "fit": None, "arm": {},
                       "message": "no kinematic model for FR10 yet."}

    def test_any_other_failure_is_no_answer(self, tmp_path):
        assert self._call(tmp_path, "m.modelAnswer({status: 500, "
                                    "body: {detail: 'boom'}})") is None
        assert self._call(tmp_path, "m.modelAnswer(new Error('offline'))"
                          ) is None
        assert self._call(tmp_path, "m.modelAnswer({status: 404, "
                                    "body: {detail: 'Not Found'}})") is None

    def test_a_sentence_gets_the_width_the_value_does_not_need(self):
        """The capabilities table gives its first column 38 %, for long
        method names. The Controller tab's rows are words and one value: at
        38 % a sentence from the gateway wrapped over a dozen lines."""
        panels = (self.js / "panels.js").read_text()
        assert 'card(g, `<table class="cap-table ctl-table">' in panels
        css = " ".join((WEB / "css" / "app.css").read_text().split())
        assert ".cap-table.ctl-table { table-layout: auto; width: 100%; }" in css
        assert ".cap-table.ctl-table td:nth-child(1) { width: auto; }" in css
        assert ".cap-table.ctl-table td:last-child { width: 1%; }" in css

    def test_the_card_asks_the_gateway_for_the_model(self):
        panels = (self.js / "panels.js").read_text()
        assert "api.get('/api/v1/model').catch(modelAnswer)" in panels
        assert ("controllerRows({ firmware, health, heartbeat, force, "
                "watchdog, model })") in panels
        assert "controller," in (self.js / "panels.js").read_text()


class TestFaultLogs:
    """The controller's own log per fault (fairino-fws fault evidence)."""

    js = WEB / "js"

    def _call(self, tmp_path, fn, arg):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        shutil.copy(self.js / "faultlogs.js", tmp_path / "faultlogs.js")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "run.js").write_text(
            f"const m = await import('./faultlogs.js');\n"
            f"console.log(JSON.stringify(m.{fn}({json.dumps(arg)})));\n")
        return json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)

    def test_an_older_gateway_says_so(self, tmp_path):
        assert "Update fairino-fws" in self._call(tmp_path, "faultLogsHtml", None)

    def test_kept_logs_are_listed_and_clickable(self, tmp_path):
        html = self._call(tmp_path, "faultLogsHtml", {
            "logs": [{"id": "20261216T173931Z_1-115", "fault": "1/115",
                      "fault_at": 1797442771, "lines": 3}],
            "fetch": {"enabled": True, "pending": None}})
        assert 'data-log="20261216T173931Z_1-115"' in html
        assert "1/115" in html and "3 lines" in html

    def test_a_refused_fetch_is_explained(self, tmp_path):
        html = self._call(tmp_path, "faultLogsHtml", {
            "logs": [], "fetch": {"enabled": True, "pending": {
                "fault": "1/149", "waiting_for": "the fault to clear",
                "last_refusal": "error 14"}}})
        assert "1/149" in html and "the fault to clear" in html
        assert "error 14" in html

    def test_the_notes_stand_alone_for_a_page_with_a_table_of_its_own(self, tmp_path):
        """The Diagnose overview draws its own table of the kept logs. A log
        that is still waiting, or fetching switched off, is not in any table,
        so the two notes must be had without one."""
        waiting = self._call(tmp_path, "faultLogNotes", {
            "logs": [{"id": "a", "fault": "1/113", "fault_at": 1, "lines": 2}],
            "fetch": {"enabled": True, "pending": {
                "fault": "1/25", "waiting_for": "the fetch limit",
                "last_refusal": "fetched 11s ago"}}})
        assert "1/25" in waiting and "not fetched yet" in waiting
        assert "fetched 11s ago" in waiting and "<table" not in waiting
        off = self._call(tmp_path, "faultLogNotes", {
            "logs": [], "fetch": {"enabled": False, "pending": None}})
        assert "switched off" in off
        assert self._call(tmp_path, "faultLogNotes", {
            "logs": [], "fetch": {"enabled": True, "pending": None}}) == ""
        assert self._call(tmp_path, "faultLogNotes", None) == ""

    def test_lines_are_escaped(self, tmp_path):
        html = self._call(tmp_path, "faultLogDetailHtml", {
            "fault": "1/149", "fetched_at": 1797442800,
            "lines": {"rblog/a.log": ["<script>FATAL</script>"]},
            "recording": "fault-1.jsonl", "note": "n"})
        assert "<script>" not in html and "&lt;script&gt;FATAL" in html
        assert "fault-1.jsonl" in html

    def test_the_faults_tab_wires_it(self):
        panels = (self.js / "panels.js").read_text()
        assert "faultLogsHtml" in panels and "#fault-log-fetch" in panels
        api = (self.js / "api.js").read_text()
        assert "/api/v1/errors/logs" in api


def test_the_controller_card_offers_the_support_bundle():
    """One click saves the zip a bug report needs (fairino-fws #62)."""
    js = (WEB / "js" / "panels.js").read_text()
    assert 'id="ctl-bundle"' in js
    assert "/api/v1/system/support-bundle" in js
    assert "older than the bundle" in js  # an old gateway says so plainly


class TestControllerUpdates:
    """Power-up and Updates groups on the Controller tab (updates.js)."""

    js = WEB / "js"

    def _call(self, tmp_path, fn, *args):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node is not installed")
        shutil.copy(self.js / "updates.js", tmp_path / "updates.js")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        call = ", ".join(json.dumps(a) for a in args)
        (tmp_path / "run.js").write_text(
            f"const m = await import('./updates.js');\n"
            f"console.log(JSON.stringify(m.{fn}({call})));\n")
        return json.loads(subprocess.run(
            [node, "run.js"], cwd=tmp_path, check=True,
            capture_output=True, text=True).stdout)

    def test_an_older_gateway_is_not_reported_as_fine(self, tmp_path):
        for fn in ("powerUpRows", "updateRows"):
            rows = self._call(tmp_path, fn, None)
            assert rows and all(r["tone"] == "warn" for r in rows)

    def test_auto_load_on_is_bad_and_unknown_is_warn(self, tmp_path):
        base = {"loaded_program": "/fruser/a.lua", "program_state": "stopped",
                "configurable_inputs": [
                    {"input": "CI0", "code": 5, "function": "start",
                     "can_start": True},
                    {"input": "CI1", "code": 0, "function": "none",
                     "can_start": False}],
                "warnings": ["w"]}
        rows = self._call(tmp_path, "powerUpRows", {
            **base, "auto_load": {"known": True, "enabled": True,
                                  "program": "/fruser/a.lua"}})
        by = {r["label"]: r for r in rows}
        assert by["Loads a program at power-up"]["tone"] == "bad"
        assert by["Inputs that can start the arm"]["value"] == "CI0"
        rows = self._call(tmp_path, "powerUpRows", {
            **base, "auto_load": {"known": False, "why": "x"}})
        by = {r["label"]: r for r in rows}
        assert by["Loads a program at power-up"]["value"] == "unknown"
        assert by["Loads a program at power-up"]["tone"] == "warn"

    def test_versions_path_and_drive_firmware_stays_outside(self, tmp_path):
        rows = self._call(tmp_path, "updateRows", {
            "versions": {"model": "FR20", "robot_software": "3.9.8",
                         "qnx": "V3.9-QX",
                         "firmware": {"control_box": "C1", "joint_1": "J1"},
                         "hardware": {"control_box": "H1", "joint_1": None}},
            "support": "verified", "target": "3.9.8", "newest_known": "4.0.2",
            "path": {"steps": [], "why": "already at or past the target",
                     "changes_on_the_way": []},
            "before_upgrade": ["b"], "after_upgrade": [
                {"check": "c", "why": "w", "route": "GET /x"}]},
            {"packages": [], "enabled": False}, {"install": None})
        by = {r["label"]: r for r in rows}
        assert by["Joint 1 drive"]["value"] == "J1"
        assert by["Upgrade path"]["value"] == "nothing to do"
        assert by["Installing from FWS"]["value"] == "off"
        assert by["Joint drive firmware"]["value"] == "not from FWS"
