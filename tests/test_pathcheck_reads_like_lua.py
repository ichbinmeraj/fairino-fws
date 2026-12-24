"""The path check lists every move Lua would make (fws/pathcheck.py).

Each program below goes to real Lua and to the path check. Lua is the
referee: a move it makes is either in the path check's list with the same
pose, or the report says that something could not be checked. A move that
Lua makes and the report knows nothing of is the one outcome that must not
happen, and before fws/lua_read.py it happened in seventeen of the first
twenty-six of these programs (23 Dec 2026).

What is proven here is proven of Lua as its authors ship it, versions 5.1 to
5.4 and LuaJIT. No controller was asked.
"""
from __future__ import annotations

import importlib
import os
import random

import pytest
from conftest import LUA_VERSIONS

from fws import pathcheck, release

MOVES = tuple(pathcheck.COORDINATE_FORMS) + tuple(pathcheck.UNRESOLVABLE)
QUIET = ("SetDO", "WaitMs", "PrintMsg")


def move(n: int, call: str = "MoveL") -> str:
    """A move anyone can tell from another: joint 1 and X are `n`."""
    return f"{call}({n},2,3,4,5,6, {n},{n + 1},{n + 2},0,0,0)"


def pose(n: int) -> tuple[float, ...]:
    return (float(n), float(n + 1), float(n + 2), 0.0, 0.0, 0.0)


def listed(source: str) -> tuple[list, list]:
    """What the path check makes of a program: the poses it will check, and
    the reasons for what it cannot."""
    targets, unresolved = pathcheck.parse(source)
    return ([(t.call, tuple(t.pose)) for t in targets],
            [u.why for u in unresolved])


# (the program, the moves Lua makes, the moves the path check lists)
CODE_THAT_USED_TO_HIDE = {
    "two dashes in a string": (
        f'x = "--" {move(10)}\n', [10]),
    "two dashes in a string, then a semicolon": (
        f'PrintMsg("a--b"); {move(10)}\n', [10]),
    "two dashes in single quotes": (
        f"x = '--' {move(10)}\n", [10]),
    "two dashes in a long string": (
        f"x = [[ -- ]] {move(10)}\n", [10]),
    "an escaped quote, then two dashes": (
        f'x = "\\"--" {move(10)}\n', [10]),
    "a string carried over a line end": (
        f'x = "a\\\n--b" {move(10)}\n', [10]),
    "a block comment, then a move": (
        f"--[[ note ]] {move(10)}\n", [10]),
    "a block comment of a higher level": (
        f"--[==[ note ]] ]==] {move(10)}\n", [10]),
    "a block comment over two lines": (
        f"--[[ a\nb ]] {move(10)}\n", [10]),
    "a comment ended by a carriage return": (
        f"-- note\r{move(10)}\n", [10]),
    "a file with carriage returns only": (
        f"-- head\r{move(10)}\r{move(20, 'MoveJ')}\r", [10, 20]),
    "a file with line feed, carriage return": (
        f"-- head\n\r{move(10)}\n\r-- more\n\r{move(20)}\n\r", [10, 20]),
    "a comment between the name and the bracket": (
        "MoveL --[[c]] (10,2,3,4,5,6, 10,11,12,0,0,0)\n", [10]),
    "a comment between the arguments": (
        "MoveL(10,2,3,4,5,6, --[[ old, ) ]] 10,11,12,0,0,0)\n", [10]),
    "a bracket in a string before the move": (
        f'SetDO(1, ")") {move(10)}\n', [10]),
    "a move in the arguments of a move": (
        f"MoveL(10,2,3,4,5,6, 10,11,12,0,0,0, {move(20, 'MoveJ')})\n",
        [20, 10]),
}

ORDINARY = {
    "a comment behind the move": (f"{move(10)} -- note\n", [10]),
    "two moves on one line": (f"{move(10)} {move(20, 'MoveJ')}\n", [10, 20]),
    "a move behind a condition": (f"if true then {move(10)} end\n", [10]),
    "moves on lines of their own": (
        f"-- head\n{move(10)}\n\n{move(20)}\n-- {move(30)}\n", [10, 20]),
    "a pose-only move": ("MoveCart(10,11,12,0,0,0, 0,0,50,50,100,-1,0)\n",
                         [10]),
    "a message that names a move": (
        f'PrintMsg("MoveL done") -- MoveL next\n--[[ MoveL is linear ]]\n'
        f"{move(10)}\n", [10]),
}

# Lua makes the move, and no reader of the text can say which: the report
# has to say that something could not be checked.
#   (the program, a word of the reason)
BY_ANOTHER_NAME = {
    "a second name for the function": (
        f"local m = MoveL\nm{move(10)[5:]}\n", "taken as a value"),
    "a table that holds the function": (
        f"local t = {{MoveL}}\nt[1]{move(10)[5:]}\n", "taken as a value"),
    "the function handed to pcall": (
        "pcall(MoveL, 10,2,3,4,5,6, 10,11,12,0,0,0)\n", "taken as a value"),
    "the function in brackets": (
        f"(MoveL){move(10)[5:]}\n", "taken as a value"),
    "the function chosen by a condition": (
        f"local m = false or MoveL\nm{move(10)[5:]}\n", "taken as a value"),
    "the function as the loop's iterator": (
        "for k in MoveL, 10, 2 do break end\n", "taken as a value"),
    "the table of global names": (
        f'_G["Move" .. "L"]{move(10)[5:]}\n', "table of global names"),
    "the table of global names, through rawget": (
        f'rawget(_G, "Move" .. "L"){move(10)[5:]}\n',
        "table of global names"),
    "the table of global names, behind a not": (
        f'x = not _G["Move" .. "L"]{move(10)[5:]}\n',
        "table of global names"),
    "a field of the table of global names, behind a not": (
        f"local m = not _G.x and _G.MoveL\nm{move(10)[5:]}\n",
        "table of global names"),
    "a call with a string, without brackets": (
        'MoveL"10"\n', "without brackets"),
    "a call with a table, without brackets": (
        "MoveL{10, 2}\n", "without brackets"),
    "type is not Lua's any more": (
        "local keep\nlocal function type(f) keep = f end\ntype(MoveL)\n"
        f"keep{move(10)[5:]}\n", "taken as a value"),
}

# The same, where the way in is not in every Lua.
BY_ANOTHER_NAME_IN_SOME = {
    "text run as code (5.1)": (
        ("lua51", "luajit21"),
        f'loadstring("Mov" .. "eL{move(10)[5:]}")()\n', "runs text as code"),
    "text run as code (5.2 on)": (
        ("lua52", "lua53", "lua54"),
        f'load("Mov" .. "eL{move(10)[5:]}")()\n', "runs text as code"),
    "the function's own table of names (5.1)": (
        ("lua51", "luajit21"),
        f'getfenv()["Move" .. "L"]{move(10)[5:]}\n', "table of global names"),
    "the table of names as a variable (5.2 on)": (
        ("lua52", "lua53", "lua54"),
        f'_ENV["Move" .. "L"]{move(10)[5:]}\n', "table of global names"),
}

# Lua makes no move here, so the path check has no target: what is written
# inside a string or a block comment is not part of the path. The report
# names it all the same, as written and not run.
#   (the program, the line of the call, where it stands)
WRITTEN_BUT_NOT_RUN = {
    "a move in a block comment": (
        f"--[[\n{move(20)}\n]]\n", 2, "block comment"),
    "a move in a block comment of one line": (
        f"--[[ {move(20)} ]]\n", 1, "block comment"),
    "a move in a block comment of a higher level": (
        f"--[==[\n{move(20)}\n--]==]\n", 2, "block comment"),
    "a move in a long string": (f"x = [[\n{move(20)}\n]]\n", 2, "string"),
    "a move in a string": (f'x = "{move(20)}"\n', 1, "string"),
}

# A question about a function is not a use of it: the report stays whole.
ASKED_ABOUT = {
    "type() asked": (
        'if type(MoveCart) == "function" then\n'
        "    MoveCart(10,11,12,0,0,0, 0,0,50,50,100,-1,0)\n"
        f"else\n    {move(20)}\nend\n", [10], [10, 20]),
    "the name as a condition": (
        f"if MoveCart then {move(10)} end\n", [10], [10]),
    "the name against nil": (
        f"if MoveCart ~= nil then {move(10)} end\n"
        f"if MoveCart == nil then {move(20)} end\n", [10], [10, 20]),
    "the name behind not": (
        f"if not MoveCart then {move(10)} else {move(20)} end\n",
        [20], [10, 20]),
}


def numbers(calls: list) -> list[int]:
    """The poses of a list of (call, pose) as the `n` they were made from."""
    return [int(p[0]) for _call, p in calls]


class TestTheMovesLuaMakesAreInTheList:
    @pytest.mark.parametrize("name", [*CODE_THAT_USED_TO_HIDE, *ORDINARY])
    def test_the_path_check_lists_them(self, name):
        source, made = {**CODE_THAT_USED_TO_HIDE, **ORDINARY}[name]
        targets, unresolved = listed(source)
        assert sorted(numbers(targets)) == sorted(made)
        assert not unresolved

    @pytest.mark.parametrize("name", [*CODE_THAT_USED_TO_HIDE, *ORDINARY])
    def test_and_lua_makes_exactly_those(self, name, lua):
        source, made = {**CODE_THAT_USED_TO_HIDE, **ORDINARY}[name]
        ran = lua(source, record=MOVES, quiet=QUIET)
        assert ran.error is None
        at = {"MoveCart": 0}
        poses = [(call, tuple(float(v) for v in args[at.get(call, 6):][:6]))
                 for call, args in ran.calls]
        assert numbers(poses) == made
        assert set(poses) == set(listed(source)[0])

    def test_the_line_is_the_line_lua_counts(self):
        targets, _ = pathcheck.parse(
            f"-- head\r{move(10)}\r\n\n\r{move(20)}\r")
        assert [t.line for t in targets] == [2, 4]

    def test_two_numbers_side_by_side_are_not_one_number(self):
        targets, unresolved = listed(
            "MoveL(10,2,3,4,5,6, 10 0,11,12,0,0,0)\n")
        assert not targets and "not literal numbers" in unresolved[0]

    def test_a_move_in_the_arguments_does_not_hide_behind_the_outer_one(
            self):
        """The outer call used to be taken whole, 'so a motion name nested
        inside another call's arguments is not counted twice'. It was not
        counted once."""
        report = pathcheck.validate(
            CODE_THAT_USED_TO_HIDE["a move in the arguments of a move"][0],
            inverse_kin=lambda p: [0.0] * 6,
            # The inner move is a MoveJ: its joints are at its pose.
            forward_kin=lambda joints: list(pose(20)),
            joint_limits=lambda: [(-175.0, 175.0)] * 6)
        assert report["motion_calls_found"] == 2 and report["checked"] == 2


class TestAMoveByAnotherNameIsReported:
    @pytest.mark.parametrize("name", list(BY_ANOTHER_NAME))
    def test_the_report_says_what_it_could_not_check(self, name):
        source, reason = BY_ANOTHER_NAME[name]
        _targets, unresolved = listed(source)
        assert any(reason in why for why in unresolved), unresolved

    @pytest.mark.parametrize("name", list(BY_ANOTHER_NAME))
    def test_and_lua_does_call_the_function(self, name, lua):
        source, _reason = BY_ANOTHER_NAME[name]
        ran = lua(source, record=MOVES, quiet=QUIET)
        assert [call for call, _args in ran.calls] == ["MoveL"], ran.error

    @pytest.mark.parametrize("name", list(BY_ANOTHER_NAME_IN_SOME))
    def test_the_ways_in_that_only_some_luas_have(self, name, lua):
        versions, source, reason = BY_ANOTHER_NAME_IN_SOME[name]
        _targets, unresolved = listed(source)
        assert any(reason in why for why in unresolved), unresolved
        if lua.version in versions:
            ran = lua(source, record=MOVES, quiet=QUIET)
            assert [call for call, _args in ran.calls] == ["MoveL"], ran.error

    @pytest.mark.parametrize("source, reason", [
        ('require("moves")\n', "runs text as code"),
        ('dofile("moves.lua")\n', "runs text as code"),
        ('local f = loadfile("moves.lua")\n', "runs text as code"),
        ("local f = load\n", "runs text as code"),
        ("setfenv(1, {})\n", "table of global names"),
        ("local up = debug.getinfo(1)\n", "reaches into Lua itself"),
        ("local g = package.loaded._G\n", "reaches into Lua itself"),
        ("function MoveL(a, b) end\n", "meaning of its own"),
        ("local function MoveJ(a, b) end\n", "meaning of its own"),
        ("MoveL = nil\n", "meaning of its own"),
        ("local MoveJ = print\n", "meaning of its own"),
        ("local load = load\n", "runs text as code"),
        ("local d = debug\n", "give it another name"),
        ("local box = package\n", "give it another name"),
        ("local t = {go = MoveJ}\n", "taken as a value"),
        ("return MoveL\n", "taken as a value"),
    ])
    def test_the_ways_in_that_need_no_run_to_see(self, source, reason):
        _targets, unresolved = listed(source)
        assert any(reason in why for why in unresolved), unresolved

    def test_the_report_is_not_complete(self):
        report = pathcheck.validate(
            BY_ANOTHER_NAME["a second name for the function"][0],
            inverse_kin=lambda p: [0.0] * 6,
            joint_limits=lambda: [(-175.0, 175.0)] * 6)
        assert report["complete"] is False
        assert report["safe_to_run"] is False
        assert "no motion calls" not in report["verdict"]
        (detail,) = report["unchecked_detail"]
        assert (detail["line"], detail["call"]) == (1, "MoveL")

    @pytest.mark.parametrize("source", [
        "local t = {}\nt.MoveL = 1\nx = t.MoveL\n",
        "local t = {load = 1, debug = 2}\nx = t.load + t.debug\n",
        "local load = 3.5\nlocal package\nfunction require() end\n",
        'x = "load(MoveL)"  -- _G, getfenv and load\n',
        # A flag named like one of Lua's own tables, asked about only.
        "local debug = false\nif debug then x = 1 end\n"
        "if not debug then x = 2 end\nif debug == true then x = 3 end\n",
        'if type(loadstring) == "function" then x = 1 end\n',
        "if not package then x = 1 end\nif _G ~= nil then x = 2 end\n",
        "--[[ local m = MoveL  and  _G.x ]]\n",
    ])
    def test_a_field_or_a_word_of_that_name_is_not_the_function(self,
                                                               source):
        assert listed(source) == ([], [])


class TestASubroutineInAnotherFile:
    """NewDofile runs another program file as a subroutine (the manual's
    section 3.1.4, as fws/protocol/lua_functions.py holds it). The moves of
    that file are made by this program and are not in its text."""

    SOURCE = 'NewDofile("/fruser/sub.lua", 1, 1)\nDofileEnd()\n'

    def test_it_is_reported_as_not_checked(self):
        targets, unresolved = pathcheck.parse(self.SOURCE)
        assert not targets
        (entry,) = unresolved
        assert (entry.line, entry.call) == (1, "NewDofile")
        assert "another program file" in entry.why

    def test_the_report_is_not_complete(self):
        report = pathcheck.validate(
            self.SOURCE + move(10) + "\n",
            inverse_kin=lambda p: [0.0] * 6,
            joint_limits=lambda: [(-175.0, 175.0)] * 6)
        assert (report["checked"], report["unchecked"]) == (1, 1)
        assert report["complete"] is False
        assert report["safe_to_run"] is False

    def test_a_program_of_nothing_else_is_not_called_free_of_motion(self):
        report = pathcheck.validate(
            self.SOURCE, inverse_kin=lambda p: [0.0] * 6,
            joint_limits=lambda: [(-175.0, 175.0)] * 6)
        assert "no motion calls" not in report["verdict"]

    def test_the_name_is_the_one_the_manual_gives(self):
        from fws.protocol.lua_functions import LUA_FUNCTIONS

        assert LUA_FUNCTIONS["NewDofile"].section == "3.1.4 Subroutines"

    def test_in_a_line_comment_it_is_nothing(self):
        assert listed('-- NewDofile("/fruser/sub.lua", 1, 1)\n') == ([], [])


def report(source: str, **more) -> dict:
    """The path check's report, with a robot that reaches every pose: the
    joints it answers are the pose it was asked for."""
    return pathcheck.validate(
        source, inverse_kin=lambda p: list(p),
        joint_limits=lambda: [(-10000.0, 10000.0)] * 6, **more)


class TestAMoveThatIsWrittenButNotRun:
    """A waypoint that is commented out with a block comment is not a move.

    It was one to the path check, when the comment ran over several lines,
    and so was a call written in a string: a target like any other, in the
    list between the moves around it. So the way from the move before it to
    the move after it, which is the way Lua goes, was not checked; the way
    through the waypoint was. The 3D preview drew it, and the first move of
    the program was taken to be the commented one (23 Dec 2026)."""

    @pytest.mark.parametrize("name", list(WRITTEN_BUT_NOT_RUN))
    def test_it_is_not_a_target(self, name):
        source, _line, _where = WRITTEN_BUT_NOT_RUN[name]
        assert listed(source) == ([], [])

    @pytest.mark.parametrize("name", list(WRITTEN_BUT_NOT_RUN))
    def test_and_lua_makes_no_move(self, name, lua):
        source, _line, _where = WRITTEN_BUT_NOT_RUN[name]
        ran = lua(source, record=MOVES, quiet=QUIET)
        assert ran.calls == [] and ran.error is None

    @pytest.mark.parametrize("name", list(WRITTEN_BUT_NOT_RUN))
    def test_the_report_names_it(self, name):
        source, line, where = WRITTEN_BUT_NOT_RUN[name]
        told = report(source)
        assert told["written_not_run"]["count"] == 1
        assert told["written_not_run"]["calls"] == [
            {"line": line, "call": "MoveL", "inside": where}]
        assert (told["checked"], told["unchecked"]) == (0, 0)
        assert told["complete"] is True
        assert "written inside" in told["verdict"]

    @pytest.mark.parametrize("name", list(WRITTEN_BUT_NOT_RUN))
    def test_it_does_not_stand_in_the_path(self, name, lua):
        """The way that is checked is the way Lua goes: from the move
        before it straight to the move after it."""
        source = f"{move(10)}\n{WRITTEN_BUT_NOT_RUN[name][0]}{move(30)}\n"
        assert lua(source, record=MOVES).poses() == [
            ("MoveL", pose(10)), ("MoveL", pose(30))]
        ways = []

        def zone_check(previous, joints, _call):
            ways.append((previous and previous[0], joints[0]))

        zone_check.start = None
        told = report(source, zone_check=zone_check)
        assert ways == [(None, 10.0), (10.0, 30.0)]
        assert told["checked"] == 2 and told["zones"]["paths_checked"] == 1

    @pytest.mark.parametrize("name", list(WRITTEN_BUT_NOT_RUN))
    def test_the_program_does_not_start_with_it(self, name):
        source = f"{WRITTEN_BUT_NOT_RUN[name][0]}{move(30)}\n"
        told = report(source, current_pose=[0.0] * 6)
        assert told["opening_transit"]["to"] == [30.0, 31.0, 32.0]

    def test_out_of_reach_it_does_not_stop_the_program(self):
        """Commenting a move out because it cannot be reached is what a
        person does next, and the run was refused all the same."""
        def reach(wanted):
            if wanted[0] == 20:
                raise ValueError("out of reach")
            return list(wanted)

        told = pathcheck.validate(
            f"{move(10)}\n--[[\n{move(20)}\n]]\n", inverse_kin=reach,
            joint_limits=lambda: [(-10000.0, 10000.0)] * 6)
        assert (told["checked"], told["failed"]) == (1, 0)
        assert told["safe_to_run"] is True

    def test_a_call_that_cannot_be_solved_is_not_unchecked_there(self):
        source = "--[[ MoveC(1, 2, 3) ]]\nx = 'Lin(p1)'\nCircle(1, 2)\n"
        _targets, unresolved = listed(source)
        assert len(unresolved) == 1 and "full circle" in unresolved[0]
        assert [(c["line"], c["call"], c["inside"])
                for c in report(source)["written_not_run"]["calls"]] == [
            (1, "MoveC", "block comment"), (2, "Lin", "string")]

    def test_a_word_of_lua_itself_is_not_named_there(self):
        told = report('x = "load(code)"\n--[[ _G.x = require("y") ]]\n')
        assert told["written_not_run"] == {
            "count": 0, "calls": [], "note": pathcheck.WRITTEN_NOT_RUN}

    def test_text_that_is_run_as_code_is_reported_where_it_is_run(self, lua):
        """A move in a string does run when the string is handed to load.
        The report says so at the call that runs text as code, and the
        string's own call is named as written."""
        source = f'local run = loadstring or load\nrun("{move(20)}")()\n'
        ran = lua(source, record=MOVES)
        assert ran.poses() == [("MoveL", pose(20))], ran.error
        targets, unresolved = listed(source)
        assert not targets
        assert unresolved and all("runs text as code" in why
                                  for why in unresolved)
        told = report(source)
        assert told["complete"] is False and told["safe_to_run"] is False
        assert told["written_not_run"]["calls"] == [
            {"line": 2, "call": "MoveL", "inside": "string"}]

    def test_the_report_shows_the_first_of_many(self):
        source = "".join(f"--[[ {move(n)} ]]\n" for n in range(60))
        told = report(source)["written_not_run"]
        assert told["count"] == 60
        assert len(told["calls"]) == pathcheck.WRITTEN_SHOWN == 50
        assert told["calls"][-1]["line"] == 50

    def test_what_stands_in_a_comment_cannot_take_the_code_behind_it(
            self, lua):
        """With the comment's text read as if it were code, its open bracket
        took the real move for an argument, and the bracket of the next
        comment closed it: one target, the comment's, and the move Lua makes
        not in the list."""
        source = ("--[[ MoveL(90,2,3,4,5,6, 90,91,92,0,0,0, ]]\n"
                  f"{move(10)}\n"
                  "--[[ ) ]]\n")
        assert lua(source, record=MOVES).poses() == [("MoveL", pose(10))]
        targets, unresolved = listed(source)
        assert targets == [("MoveL", pose(10))] and not unresolved

    def test_a_line_comment_holds_nothing(self, lua):
        source = f"-- {move(10)}\n--{move(20)}\n"
        assert lua(source, record=MOVES).calls == []
        assert listed(source) == ([], [])
        assert report(source)["written_not_run"]["count"] == 0
        assert report(source)["verdict"] \
            == "no motion calls were found in this program"


class TestAskingAboutAFunction:
    @pytest.mark.parametrize("name", list(ASKED_ABOUT))
    def test_the_report_stays_whole(self, name):
        source, _made, in_the_list = ASKED_ABOUT[name]
        targets, unresolved = listed(source)
        assert sorted(numbers(targets)) == in_the_list and not unresolved

    @pytest.mark.parametrize("name", list(ASKED_ABOUT))
    def test_and_every_move_lua_makes_is_in_the_list(self, name, lua):
        source, made, _in_the_list = ASKED_ABOUT[name]
        ran = lua(source, record=MOVES, quiet=QUIET)
        assert ran.error is None
        at = {"MoveCart": 0}
        poses = [(call, tuple(float(v) for v in args[at.get(call, 6):][:6]))
                 for call, args in ran.calls]
        assert numbers(poses) == made
        assert set(poses) <= set(listed(source)[0])


class TestThe3dPreview:
    """The preview draws the joint targets that are written as numbers. It
    reads the program with the same reader, so what the path check lists is
    what a person is shown."""

    @pytest.mark.parametrize("name", list(CODE_THAT_USED_TO_HIDE))
    def test_it_shows_the_moves_the_path_check_lists(self, name):
        source = CODE_THAT_USED_TO_HIDE[name][0]
        in_the_list = sorted(numbers(listed(source)[0]))
        shown = sorted(int(joints[0])
                       for joints in release.preview_waypoints(source))
        assert shown == in_the_list

    @pytest.mark.parametrize("name", list(WRITTEN_BUT_NOT_RUN))
    def test_it_does_not_draw_what_lua_does_not_run(self, name):
        """A waypoint that is commented out was drawn as part of the path,
        which is not the path a person is about to approve."""
        source = f"{move(10)}\n{WRITTEN_BUT_NOT_RUN[name][0]}{move(30)}\n"
        assert [int(j[0]) for j in release.preview_waypoints(source)] \
            == [10, 30]

    def test_it_is_in_the_order_of_the_file(self):
        source = f"{move(30)}\n--[[ note ]] {move(20, 'MoveJ')} {move(10)}\n"
        assert [int(j[0]) for j in release.preview_waypoints(source)] \
            == [30, 20, 10]

    def test_it_stops_at_its_limit(self):
        source = "\n".join(move(n) for n in range(10, 30))
        assert len(release.preview_waypoints(source, limit=5)) == 5

    def test_numbers_as_lua_writes_them(self):
        source = "MoveJ(-1.5, .5, 3., 1e1, -2E-1, +6, 0)\n"
        assert release.preview_waypoints(source) \
            == [[-1.5, 0.5, 3.0, 10.0, -0.2, 6.0]]

    def test_a_call_that_is_cut_off_is_still_drawn(self):
        """As before: the preview shows what is written, of a file that ends
        in the middle of a call too."""
        assert release.preview_waypoints("MoveJ(1,2,3,4,5,6, 0") \
            == [[1.0, 2.0, 3.0, 4.0, 5.0, 6.0]]

    def test_a_target_that_is_not_numbers_is_not_drawn(self):
        assert release.preview_waypoints("MoveJ(j1,2,3,4,5,6, 0)\n") == []
        assert release.preview_waypoints("MoveJ(1,2,3,4,5,6)\n") == []


# --------------------------------------------------------------- at random
def _a_program(rng: random.Random, inside: list[str] | None = None) -> str:
    """A small program put together from the pieces that used to hide a
    move, and from the ways to call a function by another name. `inside`
    collects the moves that were written into a string or a comment."""
    n = [10 * k for k in range(1, 40)]
    rng.shuffle(n)

    def a_move() -> str:
        return move(n.pop(), rng.choice(["MoveL", "MoveJ"]))

    def text() -> str:
        written = a_move()
        chosen = rng.choice([
            "note", "a--b", "--", "it's", 'say "x"', "(", ")", "]]", "[[",
            "]=]", "--[[", written, "MoveL(", "MoveL", "x = MoveL",
            "\\", "\\\\", "end", ""])
        if chosen is written and inside is not None:
            inside.append(written)
        return chosen

    def a_piece() -> str:
        kind = rng.randrange(22)
        if kind < 5:
            return a_move()
        if kind == 5:
            return f'x = "{text().replace(chr(34), "")}"'
        if kind == 6:
            return f"x = '{text().replace(chr(39), '')}'"
        if kind == 7:
            return f"x = [[{text().replace(']]', '')}]]"
        if kind == 8:
            return f"x = [==[{text()}]==]"
        if kind == 9:
            return f"--[[{text().replace(']]', '')}]]"
        if kind == 10:
            return f"--[=[{text().replace(']=]', '')}]=]"
        if kind == 11:
            return f"-- {text()}" + rng.choice(["\n", "\r", "\r\n", "\n\r"])
        if kind == 12:
            return f"if true then {a_move()} end"
        if kind == 13:
            return f"do local m = MoveL m{a_move()[5:]} end"
        if kind == 14:
            return f"pcall(MoveJ, {a_move()[6:]}"
        if kind == 15:
            return f"MoveL({n.pop()},2,3,4,5,6, 1,2,3,4,5,6, {a_move()})"
        if kind == 16:
            return (f'if type(MoveCart) == "function" then {a_move()} '
                    f"else {a_move()} end")
        if kind == 17:
            return f'_G["Move" .. "L"]{a_move()[5:]}'
        if kind == 18:
            return f"local function go() {a_move()} end go()"
        if kind == 19:
            return f"x = \"a\\\n--b\" {a_move()}"
        if kind == 20:
            return f"if MoveCart then {a_move()} end"
        return f"(MoveL){a_move()[5:]}"

    joints = [" ", "\n", "\r", "\r\n", "\n\r", " ; ", "\n\n", "\t"]
    return "".join(a_piece() + rng.choice(joints)
                   for _ in range(rng.randrange(1, 7)))


class TestProgramsAtRandom:
    """Two thousand small programs, each put to Lua and to the path check.

    When the report says that nothing was left unchecked, every move Lua
    made has to be in its list, with the pose Lua was given. And a move
    that was written into a string or a comment is in the list only if Lua
    made it: a quote that ends early can turn such text into code, and
    nothing else can.
    """

    SEEDS = range(2000)

    def test_a_whole_report_holds_every_move_lua_makes(self, lua):
        whole = made_a_move = 0
        for seed in self.SEEDS:
            source = _a_program(random.Random(seed))
            ran = lua(source, record=MOVES, quiet=QUIET)
            targets, unresolved = listed(source)
            if unresolved:
                continue
            whole += 1
            made_a_move += bool(ran.calls)
            missing = set(ran.poses()) - set(targets)
            assert not missing, (seed, source, missing)
            assert len(ran.poses()) == len(ran.calls), (seed, source)
        # The rule above is empty if every report is cut short, or if Lua
        # refuses every program.
        assert whole > 300 and made_a_move > 200, (whole, made_a_move)

    def test_what_is_written_and_not_run_is_no_target(self, lua):
        # One program in twenty has such a move and is taken by Lua, so
        # this asks more of them.
        asked = 0
        for seed in range(8000):
            inside: list[str] = []
            source = _a_program(random.Random(seed), inside)
            if not inside:
                continue
            ran = lua(source, record=MOVES, quiet=QUIET)
            if ran.error is not None:
                continue        # Lua refused it: there is nobody to ask
            asked += 1
            targets, _unresolved = listed(source)
            for written in inside:
                (it,), _ = listed(written)
                assert it not in targets or it in ran.poses(), (
                    seed, source, it)
        assert asked > 300, asked

    def test_no_program_stops_the_reader(self):
        for seed in self.SEEDS:
            source = _a_program(random.Random(seed))
            pathcheck.parse(source)
            release.preview_waypoints(source)
            for cut in range(0, len(source), 7):
                pathcheck.parse(source[:cut])


def test_the_referee_is_there_where_ci_runs():
    """Without lupa the tests above that ask Lua are skipped. That is fine
    on a laptop and would be a silent gap in CI."""
    if os.environ.get("CI"):
        for version in LUA_VERSIONS:
            importlib.import_module(f"lupa.{version}")
