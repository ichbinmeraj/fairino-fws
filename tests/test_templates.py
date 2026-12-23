"""Program templates: a form in, a checked Lua program out.

What these tests pin is the promise in the name. A template that produced a
program without solving its targets, or handed out Lua after a failed check,
or wrote a spray output that no stop would switch off, would still "work" in
a demo -- so each of those is a test here. Everything runs against the
simulated controller; nothing is loaded or run on it.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import lua_text
from fws.lua_lint import fatal, lint_text
from fws.pathcheck import parse
from fws.poses import Pose
from fws.templates import Context, build, build_plan, list_templates
from fws.templates import lua as lua_writer
from fws.testing import kinematics
from fws.testing.fake_controller import DEFAULT_TOOL

ORI = [180.0, 0.0, 0.0]
GUN = [{"kind": "digital", "index": 3, "safe_value": 0, "name": "spray gun"},
       {"kind": "digital", "index": 4, "safe_value": 0, "name": "air"}]



def _joints(tcp):
    """Joints that put the simulator's 50 mm tool (tool 1) at `tcp`, solved
    from the ready pose the simulator starts in."""
    return kinematics.arm("fr5").inverse(
        tcp, [0.0, -90.0, 90.0, -90.0, -90.0, 0.0], DEFAULT_TOOL)

def _pose(name, xyz, tool=1):
    tcp = [*xyz, *ORI]
    return Pose(name, _joints(tcp), tcp, tool=tool)


@pytest.fixture
def client(fake, tmp_path):
    def make(**over):
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host,
            "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port,
            "server.data_dir": str(tmp_path),
            "features.enable_movel": True,
            "safety.safe_outputs": GUN,
            "limits.z_floor_mm": 50.0,
            **over,
        }))
        app_mod.control._leases.clear()
        for p in (_pose("safe", [-350, 0, 400]),
                  _pose("a", [-450, -150, 300]), _pose("b", [-450, 150, 300]),
                  _pose("c", [-450, -150, 500]),
                  _pose("pick", [-400, -200, 150]),
                  _pose("place", [-400, 200, 150])):
            app_mod.poses.save(p, overwrite=True)
        return TestClient(app_mod.app)
    return make


def _ctx():
    return Context(driver=app_mod.driver, settings=app_mod.settings,
                   poses=app_mod.poses)


PAINT = {"tool": 1, "safe_pose": "safe", "corner_a": "a", "corner_b": "b",
         "corner_c": "c", "fan_width_mm": 200, "overlap_pct": 50,
         "spray_do": 3, "air_do": 4}
PICK = {"tool": 1, "safe_pose": "safe", "pick": "pick", "place": "place",
        "gripper_do": 5, "grip_ok_di": 2}


def _failed(result, name=None):
    return [c for c in result["checks"] if not c["ok"]
            and (name is None or c["name"] == name)]


class TestTheList:
    def test_every_field_can_be_drawn_as_a_form(self):
        """The console and a model both fill the form from this alone."""
        for t in list_templates():
            assert t["fields"] and t["before_first_run"]
            for f in t["fields"]:
                assert f["kind"] in ("number", "integer", "bool", "choice",
                                     "text", "pose")
                assert f["label"] and f["group"]
                if f["kind"] == "choice":
                    assert f["choices"]

    def test_painting_and_pick_and_place_are_there(self, client):
        r = client().get("/api/v1/templates").json()
        assert {t["id"] for t in r["templates"]} >= {"paint_rows",
                                                     "pick_place"}
        assert r["straight_moves_enabled"] is True
        assert r["safe_outputs"][0]["index"] == 3

    def test_an_unknown_template_is_a_404(self, client):
        assert client().get("/api/v1/templates/weld").status_code == 404


class TestPainting:
    def test_a_filled_form_gives_a_program_that_passes_every_check(
            self, client):
        r = client().post("/api/v1/templates/paint_rows/build",
                          json={"params": PAINT}).json()
        assert r["ok"], _failed(r)
        assert r["errors"] == 0 and r["lua"] and len(r["sha256"]) == 64
        assert not fatal(lint_text(r["lua"]))
        # 200 mm face, 200 mm fan, 50 percent overlap: strokes 100 mm apart.
        assert r["facts"]["strokes"] == 3
        assert r["facts"]["stroke_pitch_mm"] == 100.0

    def test_the_gun_only_opens_off_the_part(self, client):
        """Every stroke starts and ends past the taught edge, and the gun
        is switched there, standing still."""
        client()
        r = build("paint_rows", PAINT, _ctx())
        moves_while_on, on = [], False
        prev = None
        for s in r["plan"]:
            if s["op"] == "set_do" and s["role"] == "spray":
                on = bool(s["value"])
                if on:
                    assert prev["pose"][1] in (-200.0, 200.0)
            elif s["op"] in ("move_j", "move_l"):
                if on:
                    moves_while_on.append(s)
                prev = s
        assert len(moves_while_on) == 3
        assert all(m["op"] == "move_l" and m["pose"][1] in (-200.0, 200.0)
                   for m in moves_while_on)

    def test_the_program_starts_and_ends_with_the_gun_closed(self, client):
        client()
        r = build("paint_rows", PAINT, _ctx())
        writes = [ln for ln in r["lua"].splitlines()
                  if ln.startswith("SetDO(3,")]
        assert writes[0].startswith("SetDO(3, 0") \
            and writes[-1].startswith("SetDO(3, 0")
        assert r["lua"].count("SetDO(3, 1") == 3

    def test_a_gun_that_no_stop_would_close_is_refused(self, client):
        """The site's own finding: a stop that leaves the gun on. A template
        must not write a spray output the stop routine does not know."""
        r = client(**{"safety.safe_outputs": []}).post(
            "/api/v1/templates/paint_rows/build", json={"params": PAINT}
        ).json()
        assert not r["ok"] and r["lua"] is None and r["sha256"] is None
        assert _failed(r, "outputs.stop_switches_it_off")

    def test_a_dry_run_switches_nothing_and_goes_slowly(self, client):
        r = client(**{"safety.safe_outputs": []}).post(
            "/api/v1/templates/paint_rows/build",
            json={"params": PAINT, "dry_run": True}).json()
        assert r["ok"], _failed(r)
        live = [ln for ln in r["lua"].splitlines()
                if ln.lstrip().startswith("SetDO(")]
        assert not live
        assert "-- dry run, not switched: SetDO(3, 1, 0, 0)" in r["lua"]
        targets, _ = parse(r["lua"])
        assert targets and all(
            s["speed_pct"] <= 10 for s in r["plan"]
            if s["op"] in ("move_j", "move_l"))

    def test_straight_moves_stay_off_until_the_gateway_says_so(self, client):
        r = client(**{"features.enable_movel": False}).post(
            "/api/v1/templates/paint_rows/build", json={"params": PAINT}
        ).json()
        assert not r["ok"] and r["lua"] is None
        assert _failed(r, "straight_moves")

    def test_a_face_out_of_reach_is_refused_with_the_step(self, client):
        c = client()
        app_mod.poses.save(Pose("far", [0] * 6, [-850, 300, 300, *ORI],
                                tool=1), overwrite=True)
        r = c.post("/api/v1/templates/paint_rows/build",
                   json={"params": {**PAINT, "corner_b": "far"}}).json()
        assert not r["ok"] and r["lua"] is None
        assert any(c["step"] for c in _failed(r)
                   if c["name"].startswith("reach"))

    def test_a_stroke_below_the_floor_is_refused(self, client):
        r = client(**{"limits.z_floor_mm": 350.0}).post(
            "/api/v1/templates/paint_rows/build", json={"params": PAINT}
        ).json()
        assert not r["ok"] and _failed(r, "reach.floor")

    def test_a_pose_taught_with_another_tool_is_refused(self, client):
        c = client()
        app_mod.poses.save(_pose("a", [-450, -150, 300], tool=2),
                           overwrite=True)
        r = c.post("/api/v1/templates/paint_rows/build",
                   json={"params": PAINT}).json()
        assert not r["ok"]
        assert "taught with tool 2" in _failed(r)[0]["text"]

    def test_a_tool_that_is_not_active_is_refused(self, client):
        """The controller solves reach for its active tool (1 on the
        simulator). A plan for tool 2 would be checked for the wrong arm."""
        c = client()
        for n, xyz in (("safe", [-350, 0, 400]), ("a", [-450, -150, 300]),
                       ("b", [-450, 150, 300]), ("c", [-450, -150, 500])):
            app_mod.poses.save(_pose(n, xyz, tool=2), overwrite=True)
        r = c.post("/api/v1/templates/paint_rows/build",
                   json={"params": {**PAINT, "tool": 2}}).json()
        assert not r["ok"] and _failed(r, "frames.active_tool")

    def test_every_form_error_is_reported_at_once(self, client):
        r = client().post("/api/v1/templates/paint_rows/build", json={
            "params": {**PAINT, "overlap_pct": 95, "overtravel_mm": 5,
                       "spray_do": None, "colour": "red"}}).json()
        names = {c["name"] for c in _failed(r)}
        assert names == {"field.overlap_pct", "field.overtravel_mm",
                         "field.spray_do", "field.colour"}
        assert r["plan"] is None and r["lua"] is None

    def test_thin_overlap_is_a_warning_a_person_reads(self, client):
        r = client().post("/api/v1/templates/paint_rows/build", json={
            "params": {**PAINT, "fan_width_mm": 110, "overlap_pct": 5}}
        ).json()
        assert r["ok"] and r["warnings"] >= 1
        assert _failed(r, "paint.overlap")[0]["severity"] == "warning"

    def test_coats_are_a_loop_and_the_last_flash_off_is_skipped(
            self, client):
        client()
        r = build("paint_rows", {**PAINT, "passes": 3, "flash_off_s": 90},
                  _ctx())
        assert r["ok"], _failed(r)
        assert "for fws_i1 = 1, 3 do" in r["lua"]
        assert "if fws_i1 < 3 then" in r["lua"]
        # 90 s is written as waits no longer than 60 s each.
        assert "WaitMs(60000)" in r["lua"] and "WaitMs(30000)" in r["lua"]
        assert not fatal(lint_text(r["lua"]))

    def test_the_recipe_and_the_program_hash_go_into_the_record(
            self, client):
        client()
        r = build("paint_rows", {**PAINT, "paint": "RAL 7016 2K",
                                 "batch": "B-118", "target_dft_um": 60},
                  _ctx())
        rec = r["record"]
        assert rec["recipe"] == {"paint": "RAL 7016 2K", "batch": "B-118",
                                 "target_dft_um": 60}
        assert rec["program_sha256"] == r["sha256"]
        assert rec["template"] == "paint_rows" and rec["params"]["tool"] == 1

    def test_the_same_form_gives_the_same_program(self, client):
        client()
        assert build("paint_rows", PAINT, _ctx())["sha256"] == \
            build("paint_rows", PAINT, _ctx())["sha256"]


class TestPickAndPlace:
    def test_a_filled_form_gives_a_checked_program(self, client):
        r = client().post("/api/v1/templates/pick_place/build",
                          json={"params": PICK}).json()
        assert r["ok"], _failed(r)
        lua = r["lua"]
        assert lua.index("SetDO(5, 1, 0, 0)") < lua.index("WaitDI(2, 1,")
        assert "WaitDI(2, 1, 2000, 0)" in lua
        assert not fatal(lint_text(lua))

    def test_the_arm_goes_straight_down_and_straight_up(self, client):
        client()
        r = build("pick_place", PICK, _ctx())
        moves = [s for s in r["plan"] if s["op"] in ("move_j", "move_l")]
        kinds = [(s["op"], s["pose"][2]) for s in moves[1:-1]]
        assert kinds == [("move_j", 250.0), ("move_l", 150.0),
                         ("move_l", 250.0), ("move_j", 250.0),
                         ("move_l", 150.0), ("move_l", 250.0)]

    def test_no_grip_sensor_is_said_out_loud(self, client):
        client()
        r = build("pick_place", {**PICK, "grip_ok_di": None}, _ctx())
        assert r["ok"]
        assert _failed(r, "pick_place.no_grip_confirm")
        assert "WaitDI" not in r["lua"]

    def test_many_cycles_wait_for_a_part_each_time(self, client):
        client()
        r = build("pick_place", {**PICK, "cycles": 25, "part_ready_di": 1},
                  _ctx())
        assert r["ok"], _failed(r)
        assert "for fws_i1 = 1, 25 do" in r["lua"]
        assert "  WaitDI(1, 1, 30000, 0)" in r["lua"]

    def test_a_tool_flange_gripper_uses_the_tool_output(self, client):
        client()
        r = build("pick_place", {**PICK, "gripper_where": "tool",
                                 "gripper_do": 1}, _ctx())
        assert r["ok"], _failed(r)
        assert "SetToolDO(1, 1, 0, 0)" in r["lua"]

    def test_a_gripper_in_the_safe_outputs_is_a_warning(self, client):
        client(**{"safety.safe_outputs": [
            {"kind": "digital", "index": 5, "safe_value": 0}]})
        r = build("pick_place", PICK, _ctx())
        assert r["ok"] and _failed(r, "outputs.stop_releases_part")


class TestAPlanWithoutATemplate:
    PLAN = (
        {"op": "move_j", "pose": [-350, 0, 400, *ORI], "speed_pct": 20},
        {"op": "move_l", "pose": [-450, 0, 400, *ORI], "speed_pct": 10},
        {"op": "set_do", "id": 6, "value": 1, "role": "signal"},
        {"op": "wait_ms", "ms": 200},
        {"op": "set_do", "id": 6, "value": 0, "role": "signal"},
    )

    def test_it_gets_the_same_checks_and_the_same_writer(self, client):
        r = client().post("/api/v1/templates/plan/build",
                          json={"steps": list(self.PLAN), "tool": 1}).json()
        assert r["ok"], _failed(r)
        assert {"reach", "lint", "run_gate", "frames.active_tool"} <= \
            {c["name"] for c in r["checks"]}
        targets, unresolved = parse(r["lua"])
        assert len(targets) == 2 and not unresolved

    def test_a_label_with_a_line_break_writes_no_code(self, client,
                                                       code_lines):
        """A plan comes from outside: a client, a script, a language model.
        A label and a comment's text in it are words for a person, and the
        plan that is answered shows them as the program holds them."""
        def build(words):
            steps = [dict(s) for s in self.PLAN]
            steps[2]["label"] = words
            steps.insert(0, {"op": "comment", "text": words})
            r = client().post("/api/v1/templates/plan/build",
                              json={"steps": steps, "tool": 1}).json()
            assert r["ok"], _failed(r)
            return r

        plain = build("signal on")
        assert "-- signal on\n" in plain["lua"]
        assert "SetDO(6, 1, 0, 0)  -- signal on\n" in plain["lua"]
        for end in "\n\x0b\x0c\r\x1c\x1d\x1e\x85\u2028\u2029":
            out = build(f"signal on{end}SetDO(3, 1, 0, 0){end}--")
            assert code_lines(out["lua"]) == code_lines(plain["lua"]), \
                repr(end)
            shown = "signal on?SetDO(3, 1, 0, 0)?--"
            assert out["plan"][0]["text"] == shown, repr(end)
            assert out["plan"][3]["label"] == shown, repr(end)
            assert f"-- {shown}\n" in out["lua"], repr(end)

    def test_a_first_move_in_a_straight_line_is_refused(self, client):
        client()
        r = build_plan(list(self.PLAN[1:]), _ctx(), tool=1)
        assert not r["ok"] and _failed(r, "reach.first_move")

    def test_the_text_check_is_for_the_controllers_robot_software(
            self, client):
        """The simulator reports the FR5's software, where MoveL takes the
        33 arguments the writer writes: the text passes, with no warning."""
        client()
        r = build_plan(list(self.PLAN), _ctx(), tool=1)
        lint = [c for c in r["checks"] if c["name"] == "lint"]
        assert [(c["ok"], c["severity"]) for c in lint] == [(True, "info")]
        assert "measured on this robot software" in lint[0]["text"]

    def test_a_count_not_measured_on_that_software_is_for_a_person(
            self, client):
        """On 3.9.8 MoveL was measured with 30 arguments and never given
        33. The writer writes 33, so the build says so: a warning, which a
        person accepts or not, and not a pass."""
        client()
        ctx = Context(driver=app_mod.driver, settings=app_mod.settings,
                      poses=app_mod.poses, software="v3.9.8")
        r = build_plan(list(self.PLAN), ctx, tool=1)
        lint = [c for c in r["checks"] if c["name"] == "lint"]
        assert [(c["ok"], c["severity"]) for c in lint] == [
            (False, "warning")]
        assert "only 30 has been measured" in lint[0]["text"]

    def test_the_software_is_asked_for_once_a_build(self, client, fake):
        client()
        before = len([n for n, _ in fake.calls if n == "GetSoftwareVersion"])
        ctx = _ctx()
        build_plan(list(self.PLAN), ctx, tool=1)
        after = len([n for n, _ in fake.calls if n == "GetSoftwareVersion"])
        assert ctx.software == "v3.8.5.1"
        assert after - before <= 1

    def test_a_malformed_step_names_itself(self, client):
        client()
        r = build_plan([*self.PLAN, {"op": "move_c"}], _ctx(), tool=1)
        assert not r["ok"] and "step 6" in r["checks"][0]["text"]

    def test_a_program_that_would_carry_on_without_its_signal_is_refused(
            self, client):
        client()
        r = build_plan([*self.PLAN, {"op": "wait_di", "id": 1, "value": 1,
                                     "timeout_ms": 500,
                                     "on_timeout": "continue"}],
                       _ctx(), tool=1)
        assert not r["ok"] and "on_timeout" in r["checks"][0]["text"]

    def test_a_line_that_leaves_reach_in_the_middle_is_caught(self, client):
        """Both ends are reachable and the straight line between them
        passes too close to the base: from 150 mm either side of it the
        FR5 cannot point the tool down. Checking only the ends would miss
        it."""
        client()
        r = build_plan([
            {"op": "move_j", "pose": [0, -300, 300, *ORI], "speed_pct": 20},
            {"op": "move_l", "pose": [0, 300, 300, *ORI], "speed_pct": 10},
        ], _ctx(), tool=1)
        assert not r["ok"]
        assert _failed(r, "reach.along_line")

    def test_a_work_frame_is_refused_until_it_can_be_checked(self, client):
        client()
        r = build_plan(list(self.PLAN), _ctx(), tool=1, wobj=2)
        assert not r["ok"] and _failed(r, "frames.base_only")

    def test_a_firmware_nobody_measured_is_a_warning_not_a_pass(
            self, client):
        client()
        ctx = _ctx()
        ctx.software = "V9.9.9"
        r = build_plan(list(self.PLAN), ctx, tool=1)
        assert r["ok"] and _failed(r, "firmware")[0]["severity"] == "warning"

    def test_one_output_cannot_have_two_jobs(self, client):
        client()
        r = build_plan([*self.PLAN, {"op": "set_do", "id": 6, "value": 0,
                                     "role": "gripper"}], _ctx(), tool=1)
        assert not r["ok"] and _failed(r, "outputs.one_role")


class TestTheWriter:
    def test_argument_counts_are_what_this_firmware_takes(self):
        j, p = [1.0] * 6, [2.0] * 6
        assert lua_writer.movej(j, p, 1, 0, 20).count(",") + 1 == 29
        assert lua_writer.movel(j, p, 1, 0, 20, 5).count(",") + 1 == 33

    def test_speed_is_percent_and_never_the_mm_s_mode(self):
        """The last MoveL argument is velAccParamMode. Nobody has measured
        what this firmware does with 1, so it is always 0."""
        call = lua_writer.movel([0.0] * 6, [0.0] * 6, 1, 0, 35)
        args = [a.strip() for a in call[6:-1].split(",")]
        assert args[14] == "35" and args[32] == "0"

    def test_comments_are_forced_to_ascii(self):
        assert lua_text.one_line("Düse 80µm") == "D?se 80?m"

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_a_label_or_a_text_with_a_line_break_writes_no_code(
            self, code_lines, dry_run):
        """The plan reader makes a label and a text one line (engine.py).
        The writer does too, for a plan that did not come through the
        reader: a stored draft that was changed by hand."""
        def program(label, text):
            plan = [
                {"op": "comment", "text": text},
                {"op": "set_do", "where": "box", "id": 1, "value": 1,
                 "role": "spray", "label": label},
                {"op": "wait_ms", "ms": 5, "not_after_last": False,
                 "label": label},
                {"op": "repeat", "count": 2, "label": label, "steps": [
                    {"op": "wait_di", "where": "tool", "id": 0, "value": 1,
                     "timeout_ms": 5, "label": label},
                    {"op": "wait_ms", "ms": 5, "not_after_last": True,
                     "label": label}]},
            ]
            return lua_writer.write(
                plan, tool=1, wobj=0, dry_run=dry_run, title=text,
                header=[text, label], process_roles=frozenset({"spray"}))

        plain = program("gun on", "paint rows")
        # A program is released by its exact bytes: this is the file the
        # writer gave for these words before one function wrote comments.
        switch = ("-- dry run, not switched: SetDO(1, 1, 0, 0)  -- gun on"
                  if dry_run else "SetDO(1, 1, 0, 0)  -- gun on")
        assert plain.split("\n") == [
            "-- generated by FWS: paint rows",
            "-- paint rows",
            "-- gun on",
            *(["-- DRY RUN: process outputs are not switched, moves are "
               "slow."] if dry_run else []),
            "",
            "-- paint rows",
            switch,
            "WaitMs(5)  -- gun on",
            "for fws_i1 = 1, 2 do  -- gun on",
            "  WaitToolDI(0, 1, 5, 0)  -- gun on",
            "  if fws_i1 < 2 then  -- gun on",
            "    WaitMs(5)",
            "  end",
            "end",
            "",
        ]
        for end in "\n\x0b\x0c\r\x1c\x1d\x1e\x85\u2028\u2029":
            hostile = f"gun on{end}SetDO(3, 1, 0, 0){end}--"
            assert code_lines(program(hostile, hostile)) \
                == code_lines(plain), repr(end)


class TestDeploy:
    def _lease(self, c, domain="program"):
        r = c.post("/api/v1/control",
                   json={"client_id": "test", "domains": [domain]})
        assert r.status_code == 201, r.text
        return {"X-FWS-Control-Token": r.json()["token"]}

    def test_it_uploads_what_it_built_and_runs_nothing(self, client, fake,
                                                       tmp_path):
        c = client()
        r = c.post("/api/v1/templates/paint_rows/deploy",
                   json={"params": PAINT, "name": "door_front.lua"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert fake.files["door_front.lua"].decode().startswith(
            "-- generated by FWS: paint_rows v1")
        names = [n for n, _ in fake.calls]
        assert "ProgramRun" not in names and "ProgramLoad" not in names
        assert "MoveL" not in names and "SetDO" not in names
        log = [json.loads(ln) for ln in
               (tmp_path / "template_builds.jsonl").read_text().splitlines()]
        assert log[0]["name"] == "door_front.lua"
        assert log[0]["program_sha256"] == body["sha256"]
        listed = c.get("/api/v1/templates/builds").json()["builds"]
        assert listed[0]["template"] == "paint_rows"
        index = c.get("/api/v1/programs").json()["programs"]
        assert index[0]["template"] == "paint_rows"

    def test_a_failed_check_uploads_nothing(self, client, fake):
        c = client(**{"safety.safe_outputs": []})
        r = c.post("/api/v1/templates/paint_rows/deploy",
                   json={"params": PAINT, "name": "door_front.lua"})
        assert r.status_code == 422
        assert "door_front.lua" not in fake.files
        assert r.json()["detail"]["checks"]

    def test_warnings_need_a_person_to_accept_them(self, client, fake):
        c = client()
        body = {"params": {**PICK, "grip_ok_di": None}, "name": "pp.lua"}
        r = c.post("/api/v1/templates/pick_place/deploy", json=body)
        assert r.status_code == 409 and "pp.lua" not in fake.files
        r = c.post("/api/v1/templates/pick_place/deploy",
                   json={**body, "accept_warnings": True})
        assert r.status_code == 200, r.text
        assert "pp.lua" in fake.files

    def test_it_needs_the_program_lease(self, client, fake):
        c = client(**{"safety.require_lease_for_writes": True})
        try:
            body = {"params": PAINT, "name": "door_front.lua"}
            r = c.post("/api/v1/templates/paint_rows/deploy", json=body)
            assert r.status_code == 428
            assert "door_front.lua" not in fake.files
            r = c.post("/api/v1/templates/paint_rows/deploy", json=body,
                       headers=self._lease(c))
            assert r.status_code == 200, r.text
        finally:
            app_mod.control.require_lease = False

    def test_an_existing_name_is_not_overwritten_by_accident(self, client):
        c = client()
        body = {"params": PAINT, "name": "door_front.lua"}
        assert c.post("/api/v1/templates/paint_rows/deploy",
                      json=body).status_code == 200
        assert c.post("/api/v1/templates/paint_rows/deploy",
                      json=body).status_code == 409
        assert c.post("/api/v1/templates/paint_rows/deploy",
                      json={**body, "overwrite": True}).status_code == 200

    def test_a_path_in_the_name_is_refused(self, client):
        r = client().post("/api/v1/templates/paint_rows/deploy",
                          json={"params": PAINT, "name": "../x.lua"})
        assert r.status_code == 422


#: A whole number of 401 digits: too large for a double, and a client can
#: write it. float() and math.isfinite() raise OverflowError on it.
BIG = "1" + "0" * 400
NOT_FINITE = ("NaN", "Infinity", "-Infinity", "1e999", '"nan"', '"inf"', BIG)
_PLAN = (
    {"op": "move_j", "pose": [-350, 0, 400, *ORI], "speed_pct": 20},
    {"op": "move_l", "pose": [-450, 0, 400, *ORI], "speed_pct": 10},
    {"op": "set_do", "id": 6, "value": 1, "role": "signal"},
    {"op": "wait_ms", "ms": 200},
)
#: Which step of _PLAN is changed, how ("__n__" is where the number goes; a
#: change that names an op is the whole step), and what the engine says.
STEPS = {
    "speed_pct": (0, {"speed_pct": "__n__"}, "speed_pct must be"),
    "pose": (0, {"pose": ["__n__", 0, 400, *ORI]}, "needs six numbers"),
    "joints": (0, {"joints": ["__n__", 0, 0, 0, 0, 0]}, "needs six numbers"),
    "blend_mm": (1, {"blend_mm": "__n__"}, "blend_mm is for"),
    "id": (2, {"id": "__n__"}, "id must be a whole number"),
    "value": (2, {"value": "__n__"}, "value must be a whole number"),
    "ms": (3, {"ms": "__n__"}, "ms must be a whole number"),
    "timeout_ms": (3, {"op": "wait_di", "id": 1, "value": 1,
                       "timeout_ms": "__n__"}, "timeout_ms must be"),
    "count": (1, {"op": "repeat", "count": "__n__",
                  "steps": [dict(_PLAN[1])]}, "count must be"),
}


def _raw(c, url, doc, token):
    """The document posted with `token` written where "__n__" stands. A
    client's json= cannot write NaN or 1e999, and a text is one more way a
    number is written."""
    return c.post(url, content=json.dumps(doc).replace('"__n__"', token),
                  headers={"content-type": "application/json"})


#: The largest number a stored pose takes for its tool and for its frame
#: (PUT /api/v1/poses/{name}).
POSE_TOP = {"tool": 15, "wobj": 14}


class TestANumberThatIsNotFinite:
    """`params` and `steps` take any JSON value, so no model refuses NaN or
    an infinity in them. The engine does, and writes nothing. These tests
    are named in tests/test_numbers_from_outside.py."""

    @pytest.mark.parametrize("token", NOT_FINITE)
    @pytest.mark.parametrize("field", ["fan_width_mm", "overlap_pct", "tool",
                                       "spray_do"])
    def test_in_a_field_of_a_template(self, client, field, token):
        r = _raw(client(), "/api/v1/templates/paint_rows/build",
                 {"params": {**PAINT, field: "__n__"}}, token).json()
        assert not r["ok"] and r["lua"] is None
        assert _failed(r)[0]["text"].endswith(": needs a number")

    @pytest.mark.parametrize("token", NOT_FINITE)
    def test_in_a_pose_given_as_numbers(self, client, token):
        corner = {"tcp": ["__n__", -150, 300, *ORI]}
        r = _raw(client(), "/api/v1/templates/paint_rows/build",
                 {"params": {**PAINT, "corner_a": corner}}, token).json()
        assert not r["ok"] and r["lua"] is None
        assert _failed(r)[0]["text"].endswith(": needs six numbers")

    @pytest.mark.parametrize("token", (*NOT_FINITE, '"abc"', "1.5", "[1]",
                                       "16", "-1"))
    @pytest.mark.parametrize("key", ("tool", "wobj"))
    def test_in_the_tool_or_the_frame_of_a_pose(self, client, key, token):
        """A pose given as numbers may name its tool and its frame."""
        corner = {"tcp": [-450, -150, 300, *ORI], key: "__n__"}
        r = _raw(client(), "/api/v1/templates/paint_rows/build",
                 {"params": {**PAINT, "corner_a": corner}}, token).json()
        assert not r["ok"] and r["lua"] is None
        whole = token in (BIG, "16", "-1")      # a whole number, out of range
        assert _failed(r)[0]["text"].endswith(
            f": its {key} must be 0 to {POSE_TOP[key]}" if whole
            else f": its {key} needs a whole number"), _failed(r)

    @pytest.mark.parametrize("key, number, taken", [
        ("tool", 0, True), ("tool", 15, True), ("tool", 16, False),
        ("wobj", 0, True), ("wobj", 14, True), ("wobj", 15, False),
    ])
    def test_a_pose_given_as_numbers_takes_what_a_stored_pose_takes(
            self, client, key, number, taken):
        """One pose, two ways to write it. A number that is good in a
        stored pose is good in the same pose given as numbers, and one that
        is refused there is refused here."""
        from pydantic import ValidationError

        from fws.poses_api import PoseBody
        try:
            PoseBody(joints=[0.0] * 6, tcp=[0.0] * 6, **{key: number})
            stored = True
        except ValidationError:
            stored = False
        assert stored is taken
        corner = {"tcp": [-450, -150, 300, *ORI], key: number}
        r = client().post("/api/v1/templates/paint_rows/build", json={
            "params": {**PAINT, "corner_a": corner}}).json()
        refused = [c for c in _failed(r) if f"its {key} must be" in c["text"]]
        assert bool(refused) is not taken, _failed(r)

    @pytest.mark.parametrize("written", ("1", "1.0", "null"))
    def test_the_tool_of_a_pose_is_read_as_it_is_written(self, client,
                                                         written):
        corner = {"tcp": [-450, -150, 300, *ORI], "tool": "__n__",
                  "wobj": "__n__" if written == "null" else 0}
        r = _raw(client(), "/api/v1/templates/paint_rows/build",
                 {"params": {**PAINT, "corner_a": corner}}, written).json()
        assert not [c for c in _failed(r) if c["name"].startswith("field.")]

    @pytest.mark.parametrize("token", NOT_FINITE)
    @pytest.mark.parametrize("key", STEPS)
    def test_in_a_step_of_a_plan(self, client, key, token):
        at, change, says = STEPS[key]
        steps = [dict(s) for s in _PLAN]
        steps[at] = change if "op" in change else {**steps[at], **change}
        r = _raw(client(), "/api/v1/templates/plan/build",
                 {"steps": steps, "tool": 1}, token).json()
        assert not r["ok"] and r["lua"] is None
        assert says in _failed(r)[0]["text"]

    def test_the_plan_is_good_without_it(self, client):
        r = client().post("/api/v1/templates/plan/build",
                          json={"steps": list(_PLAN), "tool": 1}).json()
        assert r["ok"], _failed(r)

    @pytest.mark.parametrize("token", NOT_FINITE)
    def test_nothing_is_uploaded_for_it(self, client, fake, token):
        r = _raw(client(), "/api/v1/templates/paint_rows/deploy",
                 {"params": {**PAINT, "fan_width_mm": "__n__"},
                  "name": "door_front.lua"}, token)
        assert r.status_code == 422
        assert "door_front.lua" not in fake.files
