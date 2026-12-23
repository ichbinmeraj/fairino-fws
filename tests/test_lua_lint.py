"""The Lua linter: does it pass real programs and catch real mistakes?

The regression that matters most is the first class below. A linter that cries
wolf on working code gets switched off within a week, so the four programs that
have actually painted parts on a real FR5 must come back clean. If a rule is
added that flags them, either the rule is wrong or the claim "these programs
run" is wrong -- and both are worth stopping for.
"""
from __future__ import annotations

import pathlib

import pytest

from fws import firmware as fw
from fws.lua_lint import ERROR, WARNING, fatal, lint_file, lint_text

PROVEN_DIR = pathlib.Path("/home/user/paint")
PROVEN = ["RAW_row8_production.lua", "RAW_row4_production.lua",
          "RAW_paint.lua", "RAW_paint_H.lua"]


def _rules(findings):
    return {f.rule for f in findings}


def _call(name: str, count: int) -> str:
    """One line that calls `name` with `count` arguments."""
    return f"{name}(" + ", ".join(["0"] * count) + ")\n"


def _counted(findings, name="MoveL"):
    """What the check said about the argument count of `name`."""
    return [f for f in findings if f.rule == f"{name} arity"]


class TestProgramsThatHaveRunMustLintClean:
    @pytest.mark.parametrize("name", PROVEN)
    def test_no_fatal_findings(self, name):
        path = PROVEN_DIR / name
        if not path.exists():
            pytest.skip(f"{name} is not on this machine")
        problems = fatal(lint_file(path))
        assert not problems, (
            f"{name} has painted parts on a real arm, so a fatal finding here "
            f"means the rule is wrong: " + "; ".join(str(p) for p in problems))

    def test_the_guarded_print_idiom_passes(self):
        """PrintMsg is absent on this firmware, so the proven programs call it
        only behind a type check. That idiom must not be flagged."""
        source = ('local function log(a)\n'
                  '  if type(PrintMsg) == "function" then PrintMsg(a) end\n'
                  'end\n')
        assert not fatal(lint_text(source))

    def test_math_is_allowed_because_it_has_run(self):
        """math.sqrt executed for 260 s in the production program."""
        assert not fatal(lint_text("local d = math.sqrt(4.0)\n"))


class TestItCatchesWhatTheControllerRejects:
    @pytest.mark.parametrize("source,rule", [
        ("local n = 5 % 2\n", "modulo/format '%'"),
        ("local c = #t\n", "length operator '#'"),
        ('require("x")\n', "require()"),
        ('local f = io.open("x")\n', "standard library use"),
        ('PrintMsg("hello")\n', "unguarded PrintMsg"),
        ("SetSysVarvalue(1, 2)\n", "banned call SetSysVarvalue"),
    ])
    def test_fatal_rule_fires(self, source, rule):
        problems = fatal(lint_text(source))
        assert rule in _rules(problems), (
            f"expected {rule!r}, got {_rules(problems)}")

    def test_wrong_movel_arity_is_fatal(self):
        problems = fatal(lint_text("MoveL(1, 2, 3)\n"))
        assert "MoveL arity" in _rules(problems)
        assert "33" in " ".join(p.detail for p in problems)

    def test_wrong_movej_arity_is_fatal(self):
        assert "MoveJ arity" in _rules(fatal(lint_text("MoveJ(1, 2)\n")))

    def test_non_ascii_is_fatal(self):
        assert "non-ASCII" in _rules(fatal(lint_text('local s = "café"\n')))


class TestArgumentCountsFollowTheRobotSoftware:
    """How many arguments a call takes is not the same on every robot
    software. Measured: MoveL takes 30 on 3.8.1.1 and on 3.9.8 (an FR20) and
    33 on 3.8.5.1 (an FR5). A check that holds one count for all of them
    refuses every program that runs on the others, and then it is switched
    off: that happened on the FR20."""

    @pytest.mark.parametrize("software", ["v3.8.1.1", "v3.9.8"])
    def test_the_30_argument_movel_passes_where_it_runs(self, software):
        assert _counted(lint_text(_call("MoveL", 30), firmware=software)) == []

    def test_the_33_argument_movel_passes_on_3_8_5_1(self):
        found = lint_text(_call("MoveL", 33), firmware="v3.8.5.1")
        assert _counted(found) == []

    def test_what_3_8_1_1_refused_is_fatal_there(self):
        found = _counted(lint_text(_call("MoveL", 33), firmware="v3.8.1.1"))
        assert [f.severity for f in found] == [ERROR]
        assert "refuses" in found[0].detail and "30" in found[0].detail

    def test_the_other_softwares_form_is_fatal_on_3_8_5_1(self):
        found = _counted(lint_text(_call("MoveL", 30), firmware="v3.8.5.1"))
        assert [f.severity for f in found] == [ERROR]
        assert "takes 33" in found[0].detail
        # Nobody gave 30 to that build, so the check may not say it was
        # refused.
        assert "refuses" not in found[0].detail

    def test_the_manuals_count_is_a_warning_where_nobody_tried_it(self):
        """FAIRINO's manual gives 33. On 3.9.8 only 30 has been through the
        controller, so 33 is unproven there: said, not forbidden."""
        found = _counted(lint_text(_call("MoveL", 33), firmware="v3.9.8"))
        assert [f.severity for f in found] == [WARNING]
        assert "only 30 has been measured" in found[0].detail
        assert "accepts 33 is not known" in found[0].detail

    @pytest.mark.parametrize("software", ["v3.8.1.1", "v3.8.5.1", "v3.9.8"])
    @pytest.mark.parametrize("count", [3, 29, 31, 32])
    def test_a_miscount_is_fatal_on_every_measured_software(
            self, software, count):
        """One argument dropped or doubled shifts every value after it into
        the wrong slot. 32 passes the upload check on 3.8.5.1, which is why
        this check has to catch it."""
        found = _counted(lint_text(_call("MoveL", count), firmware=software))
        assert [f.severity for f in found] == [ERROR]

    @pytest.mark.parametrize("software", ["v3.8.1.1", "v3.8.5.1", "v3.9.8"])
    def test_movej_takes_29_on_all_three(self, software):
        assert _counted(lint_text(_call("MoveJ", 29), firmware=software),
                        "MoveJ") == []
        found = _counted(lint_text(_call("MoveJ", 28), firmware=software),
                         "MoveJ")
        assert [f.severity for f in found] == [ERROR]

    @pytest.mark.parametrize("spelling", ["V3.9.8", "v3.9.8", "3.9.8",
                                          fw.FirmwareVersion.parse("3.9.8")])
    def test_any_spelling_of_the_software_is_read(self, spelling):
        assert _counted(lint_text(_call("MoveL", 30), firmware=spelling)) == []
        assert _counted(lint_text(_call("MoveL", 29), firmware=spelling))

    def test_an_error_names_every_line(self):
        found = _counted(lint_text(_call("MoveL", 33) * 3, firmware="v3.8.1.1"))
        assert [(f.line, f.severity) for f in found] == [
            (1, ERROR), (2, ERROR), (3, ERROR)]

    def test_a_warning_is_said_once_with_the_number_of_calls(self):
        """A program has hundreds of moves. One line about an unproven count
        is information; hundreds bury the errors."""
        found = _counted(lint_text(_call("MoveL", 33) * 3, firmware="v3.9.8"))
        assert [(f.line, f.severity) for f in found] == [(1, WARNING)]
        assert "3 calls" in found[0].detail

    def test_a_program_that_ran_on_3_9_8_is_clean(self):
        """The shape of the FR20's programs: every call at the count its
        3.9.8 took at upload on 17 Dec 2026."""
        source = (_call("FT_Guard", 26) + _call("FT_Control", 24)
                  + _call("MoveJ", 29) + _call("MoveL", 30)
                  + "local q = GetInverseKinRef(0, {0}, {0})\n"
                  + "if GetInverseKinHasSolution(0, {0}, {0}) then end\n"
                  + "local x = GetActualTCPPose(1)\n"
                  + "local p = GetForwardKin(0, 0, 0, 0, 0, 0)\n"
                  + _call("FT_FindSurface", 7)
                  + "WaitMs(500)\nPause(1)\nFT_ComplianceStop()\n")
        assert lint_text(source, firmware="v3.9.8") == []


class TestForceCallCounts:
    def test_3_9_8_refused_the_8_argument_ft_findsurface(self):
        """Measured on the FR20, 17 Dec 2026: 8 arguments were refused at
        upload (wrong_argument_count), 7 compiled and ran."""
        assert _counted(lint_text(_call("FT_FindSurface", 7),
                                  firmware="v3.9.8"), "FT_FindSurface") == []
        found = _counted(lint_text(_call("FT_FindSurface", 8),
                                   firmware="v3.9.8"), "FT_FindSurface")
        assert [f.severity for f in found] == [ERROR]
        assert "refuses" in found[0].detail and "7" in found[0].detail

    def test_3_8_1_1_refused_the_manuals_36_argument_ft_control(self):
        found = _counted(lint_text(_call("FT_Control", 36),
                                   firmware="v3.8.1.1"), "FT_Control")
        assert [f.severity for f in found] == [ERROR]
        assert "refuses" in found[0].detail and "24" in found[0].detail

    def test_a_count_from_the_manual_is_a_warning_where_nobody_tried_it(self):
        """36 is in the manual's examples. 3.9.8 was never given it."""
        found = _counted(lint_text(_call("FT_Control", 36),
                                   firmware="v3.9.8"), "FT_Control")
        assert [f.severity for f in found] == [WARNING]

    def test_software_is_held_only_to_what_was_measured_on_it(self):
        """Nothing about the force calls was measured for this check on
        3.8.5.1, so it says nothing about their counts there."""
        for name, count in (("FT_FindSurface", 8), ("FT_Control", 36),
                            ("FT_Guard", 27)):
            found = lint_text(_call(name, count), firmware="v3.8.5.1")
            assert _counted(found, name) == []


class TestSoftwareNobodyMeasured:
    """4.0.2 has never run on one of the arms this was measured on, and a
    caller may not say which software a program is for. The check then uses
    what every measured software and the manual say, and says so."""

    @pytest.mark.parametrize("software", ["v4.0.2", None, "no version here"])
    @pytest.mark.parametrize("count", [30, 33])
    def test_a_count_some_software_takes_passes_with_one_warning(
            self, software, count):
        found = _counted(lint_text(_call("MoveL", count) * 2,
                                   firmware=software))
        assert [(f.line, f.severity) for f in found] == [(1, WARNING)]
        detail = found[0].detail
        assert "depends on the robot software" in detail
        assert "3.8.5.1" in detail and "3.9.8" in detail and "3.8.1.1" in detail

    def test_it_says_which_software_was_not_measured(self):
        found = _counted(lint_text(_call("MoveL", 30), firmware="v4.0.2"))
        assert "4.0.2" in found[0].detail
        found = _counted(lint_text(_call("MoveL", 30)))
        assert "not given" in found[0].detail

    @pytest.mark.parametrize("software", ["v4.0.2", None])
    def test_a_count_they_all_agree_on_is_not_mentioned(self, software):
        assert _counted(lint_text(_call("MoveJ", 29), firmware=software),
                        "MoveJ") == []
        assert _counted(lint_text(_call("FT_Control", 24), firmware=software),
                        "FT_Control") == []

    @pytest.mark.parametrize("software", ["v4.0.2", None])
    @pytest.mark.parametrize("name, count", [("MoveL", 29), ("MoveL", 3),
                                             ("MoveJ", 28)])
    def test_a_count_no_software_takes_is_fatal_for_a_move(
            self, software, name, count):
        found = _counted(lint_text(_call(name, count), firmware=software), name)
        assert [f.severity for f in found] == [ERROR]

    @pytest.mark.parametrize("software", ["v4.0.2", None])
    def test_a_force_call_measured_on_one_software_is_only_a_warning(
            self, software):
        """FT_FindSurface was measured on 3.9.8 alone. That is not enough to
        forbid another count on software nobody has looked at."""
        found = _counted(lint_text(_call("FT_FindSurface", 8),
                                   firmware=software), "FT_FindSurface")
        assert [f.severity for f in found] == [WARNING]
        assert "3.9.8" in found[0].detail


class TestSeveritiesAreEvidenceBased:
    def test_string_library_is_a_warning_not_an_error(self):
        """string.* appears in the proven programs only inside error paths
        that never fired: unproven, not known-broken."""
        findings = lint_text('local s = string.format("%d", 1)\n')
        assert not fatal(findings)
        assert any(f.rule == "string library" and f.severity == WARNING
                   for f in findings)

    def test_error_is_a_warning_because_it_is_legal_before_motion(self):
        findings = lint_text('error("bad config")\n')
        assert not fatal(findings)
        assert any(f.rule == "error()" and f.severity == WARNING
                   for f in findings)

    def test_severity_is_only_ever_error_or_warning(self):
        for f in lint_text("local n = 5 % 2\nerror('x')\n"):
            assert f.severity in (ERROR, WARNING)


class TestItDoesNotMisreadItsOwnInput:
    def test_commas_in_trailing_comments_do_not_inflate_arity(self):
        """The proven programs annotate each MoveL argument. Counting comment
        commas turned a correct 33-argument call into 39."""
        # The comma comes BEFORE the comment, as it does in real code --
        # putting it after would make the comment swallow the separator.
        args = "\n".join(f"  {i},  -- arg {i}, with a comma" for i in range(32))
        # 32 comma-terminated arguments plus a final one makes 33.
        assert not fatal(lint_text(f"MoveL(\n{args}\n  0)\n"))

    def test_a_percent_inside_a_comment_is_not_a_modulo(self):
        assert not fatal(lint_text("local x = 1  -- 50% of the way\n"))

    def test_a_percent_inside_a_string_is_not_a_modulo(self):
        assert not fatal(lint_text('local s = "50% done"\n'))


class TestTheEndpoint:
    def _client(self, fake):
        from fastapi.testclient import TestClient

        from fws import app as app_mod
        from fws import config as config_mod
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port}))
        return TestClient(app_mod.app)

    def test_it_needs_no_robot(self, fake):
        """Nothing is uploaded, compiled or run: the check is static.

        The gateway polls the controller on its own, so the total call count
        moves for reasons that have nothing to do with linting. What must
        never appear is a transfer, a compile or a program command.
        """
        with self._client(fake) as c:
            before = len(fake.calls)
            body = c.post("/api/v1/lua/lint",
                          json={"source": "local n = 5 % 2\n"}).json()
            during = [name for name, _ in fake.calls[before:]]
        assert body["ok"] is False
        assert body["errors"] >= 1
        forbidden = {"FileUpload", "LuaUpLoadUpdate", "ProgramLoad",
                     "ProgramRun", "MoveL", "MoveJ", "StartJOG"}
        assert not forbidden & set(during), (
            f"linting reached the robot: {sorted(forbidden & set(during))}")

    def test_a_proven_program_answers_ok(self, fake):
        path = PROVEN_DIR / "RAW_row8_production.lua"
        if not path.exists():
            pytest.skip("the proven program is not on this machine")
        with self._client(fake) as c:
            body = c.post("/api/v1/lua/lint",
                          json={"source": path.read_text()}).json()
        assert body["ok"] is True, body["findings"]

    def test_findings_name_the_line_and_the_reason(self, fake):
        with self._client(fake) as c:
            body = c.post("/api/v1/lua/lint",
                          json={"source": "local a = 1\nPrintMsg('x')\n"}).json()
        bad = [f for f in body["findings"] if f["severity"] == "error"]
        assert bad and bad[0]["line"] == 2
        assert "absent" in bad[0]["detail"]

    def test_the_caller_can_name_the_robot_software(self, fake):
        with self._client(fake) as c:
            body = c.post("/api/v1/lua/lint", json={
                "source": _call("MoveL", 30), "firmware": "V3.9.8"}).json()
        assert body["firmware"] == "v3.9.8"
        assert body["firmware_from"] == "request"
        assert body["ok"] is True, body["findings"]

    def test_a_software_it_cannot_read_is_refused(self, fake):
        """Checking against nothing, silently, would look like a pass."""
        with self._client(fake) as c:
            r = c.post("/api/v1/lua/lint", json={
                "source": _call("MoveL", 30), "firmware": "the new one"})
        assert r.status_code == 422
        assert "version" in r.json()["detail"]

    def test_while_the_software_is_not_known_it_says_so(
            self, fake, monkeypatch):
        """For a moment after it starts the gateway has not read the
        controller's version. The answer says what the counts were held to,
        and a MoveL count that depends on the robot software is a warning,
        not a silent pass."""
        from fws import lua_api
        with self._client(fake) as c:
            monkeypatch.setattr(lua_api, "controller_software", lambda: None)
            body = c.post("/api/v1/lua/lint",
                          json={"source": _call("MoveL", 30)}).json()
        assert body["firmware"] is None and body["firmware_from"] is None
        assert body["argument_counts"].startswith("robot software not known")
        assert body["function_table"].startswith("measured on v3.8.5.1")
        assert body["ok"] is True and body["warnings"] == 1

    def test_unknown_function_check_can_be_turned_off(self, fake):
        source = "SomeVendorThingNobodyProbed(1)\n"
        with self._client(fake) as c:
            on = c.post("/api/v1/lua/lint",
                        json={"source": source}).json()
            off = c.post("/api/v1/lua/lint",
                         json={"source": source,
                               "check_known_functions": False}).json()
        assert on["warnings"] > off["warnings"]
