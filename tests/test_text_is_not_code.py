"""Text from outside does not become code in a program the gateway writes.

A program the gateway writes is lines of calls it builds itself, and
comments that carry the names and the notes people gave. A comment ends
where its line ends, so text with a line break in it puts what follows on a
line of its own, and that line is code. A pose with the note

    left)
    SetDO(3, 1, 0, 0)
    -- (

wrote `SetDO(3, 1, 0, 0)` into the program of every sequence that moved to
the pose, and the program check had nothing against it. A name did the same
for the note behind it: every name check was written with `$`, which in
Python also matches before a line break at the end, so `pick` followed by a
line break was a name (the simulator, 23 Dec 2026).

Three things hold now, and each has its tests here:

  * a name has no line break at its end;
  * a comment is written by one function, which leaves one line of plain
    ASCII (fws/lua_text.py);
  * the lines of a program are joined by one function, which refuses a line
    that holds a line break.

Everything runs against the simulated controller. Nothing here moves a robot.
"""
from __future__ import annotations

import ast
import hashlib
import importlib
import json
import pathlib
import re
import sys
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import cell, poses, sanding, sequences, zones
from fws import config as config_mod

API = "/api/v1"
FWS = pathlib.Path(sequences.__file__).parent

#: Every character Python counts as the end of a line. Lua counts two of
#: them, \n and \r. The gateway's own tools read a program with
#: str.splitlines (the heartbeat that is added to a program, the lint), so
#: any of the ten in a comment would end it for one reader or the other.
LINE_ENDS = ["\n", "\x0b", "\x0c", "\r", "\x1c", "\x1d", "\x1e", "\x85",
             "\u2028", "\u2029"]
IDS = [f"U+{ord(c):04X}" for c in LINE_ENDS]

JOINTS = [10, -80, 90, -100, -90, 0]
TCP = [300.0, 100.0, 400.0, 180.0, 0.0, 0.0]


def lua_text():
    """The module under test. Imported late, so that the tests of what the
    routes do run also where it does not exist."""
    return importlib.import_module("fws.lua_text")


def hostile(end: str) -> str:
    """A note that is a comment, a call and a comment again when `end` ends
    a line."""
    return f"left){end}SetDO(3, 1, 0, 0){end}-- ("


def _settings(fake, tmp_path, **extra):
    return config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        **extra,
    })


def _with_a_lease(c) -> None:
    """Every request of `c` carries a lease from here on: some of the
    stores take a write only with one."""
    app_mod.control._leases.clear()
    r = c.post(f"{API}/control", json={
        "client_id": "a test", "domains": ["config", "motion", "program"]})
    assert r.status_code == 201, r.text
    c.headers["X-FWS-Control-Token"] = r.json()["token"]


@pytest.fixture
def client(fake, tmp_path):
    app_mod.create_app(_settings(fake, tmp_path))
    with TestClient(app_mod.app) as c:
        _with_a_lease(c)
        yield c
        app_mod.control._leases.clear()


def _put_pose(c, name: str, note: str = "") -> None:
    r = c.put(f"{API}/poses/{name}", json={
        "joints": JOINTS, "tcp": TCP, "note": note, "overwrite": True})
    assert r.status_code == 200, r.text


def _program_of_poses(c, *names: str) -> str:
    r = c.post(f"{API}/poses/program", json={"poses": list(names)})
    assert r.status_code == 200, r.text
    return r.json()["source"]


def _program_of_sequence(c, name: str) -> dict:
    r = c.post(f"{API}/sequences/{name}/program", json={})
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------- one function
class TestAComment:
    def test_the_list_of_line_ends_is_whole(self):
        """LINE_ENDS is every character str.splitlines splits at. If a
        Python learns another one, this fails and the list grows."""
        found = [chr(c) for c in range(sys.maxunicode + 1)
                 if len(f"a{chr(c)}b".splitlines()) > 1]
        assert found == LINE_ENDS

    @pytest.mark.parametrize("end", LINE_ENDS, ids=IDS)
    def test_is_one_line(self, end):
        out = lua_text().comment(hostile(end))
        assert out.splitlines() == [out]
        assert out == "-- left)?SetDO(3, 1, 0, 0)?-- ("

    def test_is_plain_ascii(self):
        """The controller's compiler refuses a file with anything else in
        it, so a note in another script would fail the whole program."""
        out = lua_text().comment("Düse 80µm, links \u0646")
        assert out == "-- D?se 80?m, links ?"
        assert all(32 <= ord(c) < 127 for c in out)

    def test_every_character_outside_printable_ascii_is_written_as_a_mark(
            self):
        text = "".join(chr(c) for c in (*range(0, 32), *range(127, 0x3000)))
        out = lua_text().comment("a" + text + "b")
        assert out == "-- a" + "?" * len(text) + "b"

    def test_cannot_open_a_long_comment(self):
        """`--[[` opens a comment that runs over lines until `]]`. The two
        dashes are always followed by a space, so text cannot open one."""
        for text in ("[[ all that follows", "[==[", "]] MoveJ(", ""):
            assert lua_text().comment(text).startswith("-- ")

    def test_text_alone_for_a_field_that_is_stored(self):
        """A label of a plan is cut to a length before it is stored, so the
        text is needed without the dashes."""
        assert lua_text().one_line(" gun on\r\n ") == "gun on??"

    def test_what_was_one_line_of_ascii_is_written_as_it_was(self):
        """Blanks at the ends too, and an empty text. A program is released
        by its exact bytes, so a program that was right before is the same
        file now."""
        every = "".join(chr(c) for c in range(32, 127))
        assert lua_text().comment(every) == "-- " + every
        assert lua_text().comment("  indented, and a blank after ") \
            == "--   indented, and a blank after "
        assert lua_text().comment("") == "-- "


class TestTheLinesOfAProgram:
    def test_are_joined_as_they_are(self):
        lines = ["-- a program", "", "MoveJ(1)", "    WaitMs(5)"]
        assert lua_text().join(lines) == "-- a program\n\nMoveJ(1)\n    WaitMs(5)"

    @pytest.mark.parametrize("end", LINE_ENDS, ids=IDS)
    def test_a_line_that_holds_a_line_break_is_refused(self, end):
        """Whatever put it there, the program is not written: a line the
        generator took for one would reach the controller as two."""
        with pytest.raises(RuntimeError, match="line break"):
            lua_text().join(["MoveJ(1)", f"n{end} = 0"])

    def test_the_refusal_names_the_line(self):
        with pytest.raises(RuntimeError, match=r"line 2: 'n\\n = 0'"):
            lua_text().join(["MoveJ(1)", "n\n = 0"])


# -------------------------------------------------------- a note in a program
class TestANoteInAProgram:
    """The finding. `code_lines` is the program without its comments, read
    with every line end there is, so a line the note brought shows."""

    @pytest.mark.parametrize("end", LINE_ENDS, ids=IDS)
    def test_of_poses(self, client, code_lines, end):
        _put_pose(client, "pick", "left of the fixture")
        plain = _program_of_poses(client, "pick")
        _put_pose(client, "pick", hostile(end))
        assert code_lines(_program_of_poses(client, "pick")) \
            == code_lines(plain)
        assert len(code_lines(plain)) == 1               # the one MoveJ

    @pytest.mark.parametrize("end", LINE_ENDS, ids=IDS)
    def test_of_a_sequence(self, client, code_lines, end):
        _put_pose(client, "pick", "left of the fixture")
        r = client.put(f"{API}/sequences/cycle", json={
            "steps": [{"kind": "move", "pose": "pick"}]})
        assert r.status_code == 200, r.text
        plain = _program_of_sequence(client, "cycle")
        _put_pose(client, "pick", hostile(end))
        out = _program_of_sequence(client, "cycle")
        assert code_lines(out["source"]) == code_lines(plain["source"])
        assert len(code_lines(plain["source"])) == 1
        assert out["lint_errors"] == []

    def test_the_note_is_still_in_the_program_as_a_comment(self, client):
        _put_pose(client, "pick", hostile("\n"))
        src = _program_of_poses(client, "pick")
        assert "-- pick  (left)?SetDO(3, 1, 0, 0)?-- ()" in src.split("\n")

    def test_the_note_is_stored_as_it_was_given(self, client):
        """It is text for people. Only the program gets it as one line."""
        _put_pose(client, "pick", "Übergabe links\nlangsam")
        assert client.get(f"{API}/poses/pick").json()["note"] \
            == "Übergabe links\nlangsam"

    def test_a_note_in_another_script_does_not_fail_the_program(self, client):
        """The program check refuses a file that is not plain ASCII, so such
        a note made the program of every sequence that used the pose fail a
        check its author could do nothing about."""
        _put_pose(client, "pick", "Übergabe links")
        r = client.put(f"{API}/sequences/cycle", json={
            "steps": [{"kind": "move", "pose": "pick"}]})
        assert r.status_code == 200, r.text
        out = _program_of_sequence(client, "cycle")
        assert out["lint_errors"] == []
        assert "-- 1: pick  (?bergabe links)" in out["source"].split("\n")


# --------------------------------------------------------------- a name
#: Every name check in the gateway: the module, the pattern in it, and a
#: name it takes.
NAME_CHECKS = [
    ("fws.poses", "NAME_RE", "pick"),
    ("fws.cell", "NAME_RE", "table"),
    ("fws.sanding", "NAME_RE", "primer"),
    ("fws.zones", "NAME_RE", "fence"),
    ("fws.pathrecord", "NAME_RE", "demo"),
    ("fws.sequences", "COUNTER_RE", "parts"),
    ("fws.files_api", "SAFE_NAME", "cycle.lua"),
    ("fws.snapshots_api", "_SAFE_NAME", "cycle.lua"),
    ("fws.update_install", "NAME", "fr-3.9.9.tar.gz"),
    ("fws.prompt_store", "_ID", "20261223-101500-abcdef"),
    ("fws.mcp_server", "_PATH", "/api/v1/robot/state"),
]


def _a_plain_cell(c) -> None:
    """Three poses, two named signals and a sequence with every kind of
    step. All of the text in them is one line of plain ASCII."""
    notes = [("approach", ""),
             ("pick", " left side, 2 mm above the tray "),
             ("place", "over the box (no. 3)")]
    for k, (name, note) in enumerate(notes):
        r = c.put(f"{API}/poses/{name}", json={
            "joints": [j + 5 * k for j in JOINTS],
            "tcp": [TCP[0] + 20 * k, *TCP[1:]],
            "note": note, "overwrite": True})
        assert r.status_code == 200, r.text
    r = c.put(f"{API}/io/signals", json={
        "reason": "a test", "confirm": True, "signals": [
            {"name": "gripper_close", "kind": "do", "index": 3},
            {"name": "part_seen", "kind": "di", "index": 2}]})
    assert r.status_code == 200, r.text
    r = c.put(f"{API}/sequences/cycle", json={"steps": [
        {"kind": "comment", "text": "  start of the cycle  "},
        {"kind": "comment", "text": ""},
        {"kind": "counter", "name": "parts", "op": "set", "value": 0},
        {"kind": "move", "pose": "approach"},
        {"kind": "repeat", "count": 2},
        {"kind": "move", "pose": "pick", "speed": 10},
        {"kind": "output", "index": 3, "value": 1},
        {"kind": "wait_input", "index": 2, "value": 1, "timeout_ms": 500},
        {"kind": "wait", "ms": 200},
        {"kind": "move", "pose": "place", "motion": "linear"},
        {"kind": "arc", "via": "pick", "to": "approach"},
        {"kind": "counter", "name": "parts", "op": "add", "value": 1},
        {"kind": "end"},
        {"kind": "pause"},
    ]})
    assert r.status_code == 200, r.text


def _sha(text: str | bytes) -> str:
    if isinstance(text, str):
        text = text.encode()
    return hashlib.sha256(text).hexdigest()


class TestAProgramOfPlainText:
    """A release belongs to exact bytes, and a program that changed is a
    draft again. So a program of names and notes that were one line of plain
    ASCII is the file it was: no blank is cut, nothing is added. The hashes
    are those of the commit before this one (951a7b4), where these tests
    pass as well."""

    @pytest.fixture
    def client(self, fake, tmp_path):
        app_mod.create_app(_settings(
            fake, tmp_path, **{"features.enable_movel": True}))
        with TestClient(app_mod.app) as c:
            _with_a_lease(c)
            _a_plain_cell(c)
            yield c
            app_mod.control._leases.clear()

    def test_of_poses(self, client):
        r = client.post(f"{API}/poses/program", json={
            "poses": ["approach", "pick", "place"], "speed": 15,
            "dwell_ms": 250})
        assert r.status_code == 200, r.text
        source = r.json()["source"]
        assert "-- approach\n" in source
        assert "-- pick  ( left side, 2 mm above the tray )\n" in source
        assert "-- place  (over the box (no. 3))\n" in source
        assert _sha(source) == ("4623a82ef42c49bcfdf0ded1fd21c5cd"
                                "485843343c3d5e9ce6de21fbb0a3b249")

    @pytest.mark.parametrize("step_mode, sha", [
        (False, "12d8720060376b70a885b86fd231a726"
                "018317cb1f472c6283915d0722497702"),
        (True, "c2e6304310e084ed3d82f7c22fb4901a"
               "206fda90991cfeccb25b277904d5d304")],
        ids=["as it is", "the step copy"])
    def test_of_a_sequence(self, client, step_mode, sha):
        r = client.post(f"{API}/sequences/cycle/program",
                        json={"step_mode": step_mode})
        assert r.status_code == 200, r.text
        out = r.json()
        lines = out["source"].split("\n")
        assert lines[0] == "-- generated by FWS from sequence cycle " \
                           "(revision 1)"
        assert "--   start of the cycle  " in lines
        assert "-- " in lines                       # the comment of no words
        assert "    -- 6: pick  ( left side, 2 mm above the tray )" in lines
        assert "    -- 10: place  (over the box (no. 3))" in lines
        assert "    -- 11: arc through pick to approach" in lines
        assert "    SetDO(3, 1, 0, 0)  -- gripper_close" in lines
        assert "    WaitDI(2, 1, 500, 0)  -- part_seen" in lines
        assert out["lint_errors"] == []
        assert out["sha256"] == _sha(out["source"]) == sha

    def test_of_a_go_to(self, client, fake):
        """The one program the gateway also sends: read from the simulated
        controller, as it arrived there. The pose is captured, so that it
        is one the simulator can reach."""
        deadline = time.time() + 3
        while time.time() < deadline and not client.get(
                f"{API}/state").json().get("joints"):
            time.sleep(0.05)
        r = client.post(f"{API}/poses/home/capture", json={})
        assert r.status_code == 201, r.text
        r = client.put(f"{API}/workflow/policy", json={
            "goto_enabled": True, "goto_max_speed_pct": 10,
            "by": "a test", "reason": "test setup", "confirm": True})
        assert r.status_code == 200, r.text
        r = client.put(f"{API}/robot/mode", json={"mode": "auto",
                                                  "confirm": True})
        assert r.status_code == 200, r.text
        fake.state.joints = [j + (20.0 if i == 0 else 0.0)
                             for i, j in enumerate(fake.state.joints)]
        time.sleep(0.3)
        r = client.post(f"{API}/teach/goto", json={
            "pose": "home", "speed": 5, "confirm": True})
        assert r.status_code == 200, r.text
        # No hash here: the numbers of a captured pose come out of the
        # simulator's own arithmetic. The file is two lines, each ended.
        comment, move, end = fake.files["fws_goto.lua"].decode().split("\n")
        assert comment == "-- generated by FWS: goto home"
        assert move.startswith("MoveJ(") and move.endswith(")")
        assert end == ""


def _literal_patterns():
    """Every pattern written out in the package and handed to a function of
    `re`: (file, line, pattern)."""
    funcs = {"compile", "match", "search", "fullmatch", "sub", "subn",
             "split", "findall", "finditer"}
    for path in sorted(FWS.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "re"
                    and node.func.attr in funcs and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                yield (str(path.relative_to(FWS)), node.lineno,
                       node.args[0].value)


def _ends_in_a_dollar(pattern: str) -> bool:
    if not pattern.endswith("$"):
        return False
    before = pattern[:-1]
    escapes = len(before) - len(before.rstrip("\\"))
    return escapes % 2 == 0


class TestAName:
    @pytest.mark.parametrize("module, pattern, name", NAME_CHECKS,
                             ids=[f"{m}.{p}" for m, p, _ in NAME_CHECKS])
    def test_has_no_line_break_at_its_end(self, module, pattern, name):
        check = getattr(importlib.import_module(module), pattern)
        assert check.match(name)
        for end in LINE_ENDS:
            assert not check.match(name + end), repr(name + end)

    def test_no_pattern_in_the_package_ends_in_a_dollar(self):
        """`$` matches at the end and also before a line break at the end.
        `\\Z` matches at the end only. Every pattern in the package is
        written with `\\Z`, the ones that read a line of a program too, so
        that a name check added tomorrow is written like its neighbours.
        A pattern handed to pydantic is not Python's and is not read here:
        its `$` is the end, and it has no `\\Z`
        (test_a_pattern_of_a_model_has_none_either)."""
        found = list(_literal_patterns())
        assert len(found) > 40, "the walk found too few patterns to be right"
        wrong = [f"{file}:{line} {pattern!r}"
                 for file, line, pattern in found
                 if _ends_in_a_dollar(pattern)]
        assert wrong == []

    def test_the_walk_knows_a_dollar_from_an_escaped_one(self):
        assert _ends_in_a_dollar(r"^[a-z]+$")
        assert _ends_in_a_dollar(r"^a\\$")
        assert not _ends_in_a_dollar(r"^costs \$")
        assert not _ends_in_a_dollar(r"^[a-z]+\Z")

    def test_a_pattern_of_a_model_has_none_either(self, client):
        """A signal's name is checked by pydantic, whose `$` is the end."""
        def put(name):
            return client.put(f"{API}/io/signals", json={
                "reason": "a test", "confirm": True, "signals": [
                    {"name": name, "kind": "di", "index": 3}]})

        for end in LINE_ENDS:
            r = put("vac_ok" + end)
            assert r.status_code == 422, (end, r.text)
        assert put("vac_ok").status_code == 200

    @pytest.mark.parametrize("path, body, second", [
        ("poses/pick", {"joints": JOINTS, "tcp": TCP}, {}),
        ("sequences/cycle", {"steps": [{"kind": "wait", "ms": 5}]}, {}),
        ("zones/fence", {"shape": "box", "center": [600, 0, -200],
                         "size": [800, 1200, 100]}, {}),
        ("cell/tools/pointer", {"slot": 2, "offset": [0, 0, 100, 0, 0, 0],
                                "reason": "a test"}, {"slot": 3}),
        ("cell/payloads/disc", {"slot": 1, "reason": "a test", "parts": [
            {"name": "disc", "mass_kg": 2.4, "cog_mm": [0, 0, 90]}]},
         {"slot": 2}),
        ("sanding/recipes/primer", {"reason": "a test recipe", "recipe": {
            "grit": 180, "force_n": 20, "force_abort_n": 40,
            "sander_speed_rpm": 8000, "feed_mm_s": 50}}, {}),
    ], ids=["pose", "sequence", "zone", "cell tool", "cell payload",
            "recipe"])
    def test_nothing_is_stored_under_one_that_ends_in_a_line_break(
            self, client, tmp_path, path, body, second):
        """Each of the six took it, and answered 200 (the simulator,
        23 Dec 2026). The same request under the name itself is taken, so
        it is the name that is refused. `second` is what a second entry of
        that kind needs to be taken at all: a slot of its own."""
        r = client.put(f"{API}/{path}", json=body)
        assert r.status_code == 200, r.text
        for end in ("%0A", "%0D", "%0D%0A"):
            r = client.put(f"{API}/{path}{end}", json={**body, **second})
            assert r.status_code == 422, (end, r.status_code, r.text)
        # In a stored file a line break in a name is written \n or \r.
        name = path.rsplit("/", 1)[1].encode()
        for file in tmp_path.rglob("*"):
            if file.is_file():
                stored = file.read_bytes()
                assert name + b"\\n" not in stored, file.name
                assert name + b"\\r" not in stored, file.name

    def test_a_pose_is_not_renamed_to_one(self, client):
        _put_pose(client, "pick")
        r = client.post(f"{API}/poses/pick/rename", json={"to": "place\n"})
        assert r.status_code == 409, r.text         # as for any bad name
        assert "invalid pose name" in r.json()["detail"]
        names = [p["name"] for p in client.get(f"{API}/poses").json()["poses"]]
        assert names == ["pick"]

    def test_a_counter_is_not_named_one(self, client):
        """A counter's name is written into the program as code."""
        r = client.put(f"{API}/sequences/cycle", json={"steps": [
            {"kind": "counter", "name": "parts\n", "op": "set", "value": 0}]})
        assert r.status_code == 422, r.text
        assert "step 1" in r.json()["detail"]

    def test_a_step_does_not_move_to_one(self, client):
        _put_pose(client, "pick")
        r = client.put(f"{API}/sequences/cycle", json={"steps": [
            {"kind": "move", "pose": "pick\n"}]})
        assert r.status_code == 422, r.text


# ------------------------------------------- what was stored before this
def _store_as_an_older_gateway_did(tmp_path) -> None:
    """A pose, a sequence and a counter under names that end in a line
    break, as the routes stored them before they refused such a name."""
    (tmp_path / "poses.json").write_text(json.dumps({"version": 1, "poses": [
        {"name": "pick\n", "joints": JOINTS, "tcp": TCP, "tool": 0,
         "wobj": 0, "note": "SetDO)(3, 1, 0, 0", "captured_at": 0.0},
        {"name": "pick", "joints": JOINTS, "tcp": TCP, "tool": 0,
         "wobj": 0, "note": "left of the fixture", "captured_at": 0.0},
    ]}))
    (tmp_path / "sequences.json").write_text(json.dumps({
        "version": 1, "sequences": {
            "cycle\n": {"name": "cycle\n", "speed": 20.0, "note": "",
                        "revision": 1, "updated_at": 0.0, "steps": [
                            {"kind": "move", "pose": "pick\n"}]},
            "cycle": {"name": "cycle", "speed": 20.0, "note": "",
                      "revision": 1, "updated_at": 0.0, "steps": [
                          {"kind": "move", "pose": "pick"}]},
            "count": {"name": "count", "speed": 20.0, "note": "",
                      "revision": 1, "updated_at": 0.0, "steps": [
                          {"kind": "counter", "name": "parts\n",
                           "op": "set", "value": 1}]},
            "around\n": {"name": "around\n", "speed": 20.0, "note": "",
                         "revision": 1, "updated_at": 0.0, "steps": [
                             {"kind": "move", "pose": "pick"},
                             {"kind": "arc", "via": "pick\n",
                              "to": "pick\n"}]},
            "around": {"name": "around", "speed": 20.0, "note": "",
                       "revision": 1, "updated_at": 0.0, "steps": [
                           {"kind": "move", "pose": "pick"},
                           {"kind": "arc", "via": "pick", "to": "pick"}]},
            "words": {"name": "words", "speed": 20.0, "note": "",
                      "revision": 1, "updated_at": 0.0, "steps": [
                          {"kind": "move", "pose": "pick"},
                          {"kind": "comment",
                           "text": "wait\nSetDO(3, 1, 0, 0)"}]},
        }}))


class TestANameStoredBeforeThis:
    @pytest.fixture
    def client(self, fake, tmp_path):
        _store_as_an_older_gateway_did(tmp_path)
        app_mod.create_app(_settings(
            fake, tmp_path, **{"features.enable_movel": True}))
        with TestClient(app_mod.app) as c:
            _with_a_lease(c)
            yield c
            app_mod.control._leases.clear()

    def test_writes_no_code_into_the_program_of_poses(self, client,
                                                      code_lines):
        """With such a name the note behind it needed no line break of its
        own: `(SetDO)(3, 1, 0, 0)` was the line after the name."""
        plain = _program_of_poses(client, "pick")
        assert code_lines(_program_of_poses(client, "pick\n")) \
            == code_lines(plain)

    def test_writes_no_code_into_the_program_of_a_sequence(self, client,
                                                           code_lines):
        plain = _program_of_sequence(client, "cycle")
        out = _program_of_sequence(client, "cycle%0A")
        assert code_lines(out["source"]) == code_lines(plain["source"])

    def test_writes_no_code_into_an_arc(self, client, code_lines):
        """An arc names two poses on one line."""
        plain = _program_of_sequence(client, "around")
        out = _program_of_sequence(client, "around%0A")
        assert code_lines(out["source"]) == code_lines(plain["source"])
        assert out["moves"] == plain["moves"] == 2

    def test_nor_does_a_comment_that_was_changed_in_the_file(
            self, client, code_lines):
        """The route stores the text of a comment step as one line. The
        program is written from the file, and a file can be changed by
        hand."""
        out = _program_of_sequence(client, "words")
        assert len(code_lines(out["source"])) == 1          # the move
        assert "-- wait?SetDO(3, 1, 0, 0)\n" in out["source"]

    def test_a_counter_stored_under_one_writes_no_program(self, client):
        """A counter's name is code, so there is no one line to make of it.
        The program is not written, and the answer names the step."""
        r = client.post(f"{API}/sequences/count/program", json={})
        assert r.status_code == 422, r.text
        assert "step 1: a counter name" in r.json()["detail"]

    def test_can_still_be_read_renamed_and_deleted(self, client):
        assert client.get(f"{API}/poses/pick%0A").status_code == 200
        r = client.post(f"{API}/poses/pick%0A/rename", json={"to": "place"})
        assert r.status_code == 200, r.text
        assert client.delete(f"{API}/sequences/cycle%0A").status_code == 200
        assert client.delete(f"{API}/poses/place").status_code == 200


# ------------------------------------- after an upgrade, on the same folder
#: Where a name is checked with a pattern of its own. The rule as it was is
#: the same pattern with `$` at its end.
NAME_RULES = [(poses, "NAME_RE"), (sequences, "NAME_RE"), (zones, "NAME_RE"),
              (cell, "NAME_RE"), (sanding, "NAME_RE")]


class TestWhatAnOlderGatewayStored:
    """A name was taken with a line feed at its end, and a script that reads
    its names from a file line by line sends exactly that. What was stored
    under such a name is the cell's data. After an upgrade it is still
    loaded, it can be read, and it can be deleted.

    Each thing is stored by its own route under the rule as it was, and the
    gateway is then started again on the same folder."""

    @pytest.fixture
    def client(self, fake, tmp_path, monkeypatch):
        recipe = {"grit": 180, "force_n": 20, "force_abort_n": 40,
                  "sander_speed_rpm": 8000, "feed_mm_s": 50,
                  "disc_life_m": 120}
        app_mod.create_app(_settings(fake, tmp_path))
        with monkeypatch.context() as as_it_was, \
                TestClient(app_mod.app) as c:
            for module, name in NAME_RULES:
                pattern = getattr(module, name).pattern
                assert pattern.endswith(r"\Z")
                as_it_was.setattr(module, name,
                                  re.compile(pattern[:-2] + "$"))
            _with_a_lease(c)
            for path, body in [
                    ("poses/pick%0A", {"joints": JOINTS, "tcp": TCP,
                                       "note": "left of the fixture"}),
                    ("sequences/cycle%0A", {"steps": [
                        {"kind": "move", "pose": "pick\n"}]}),
                    ("zones/table%0A", {
                        "shape": "box", "center": [600, 0, -200],
                        "size": [800, 1200, 100]}),
                    ("cell/payloads/disc%0A", {
                        "slot": 1, "reason": "as it was", "parts": [
                            {"name": "disc", "mass_kg": 2.4,
                             "cog_mm": [0, 0, 40]}]}),
                    ("cell/tools/pointer%0A", {
                        "slot": 2, "offset": [0, 0, 100, 0, 0, 0],
                        "reason": "as it was"}),
                    ("sanding/recipes/primer%0A", {
                        "recipe": recipe, "reason": "as it was"})]:
                r = c.put(f"{API}/{path}", json=body)
                assert r.status_code == 200, (path, r.text)
            app_mod.control._leases.clear()
        app_mod.create_app(_settings(fake, tmp_path))      # the upgrade
        with TestClient(app_mod.app) as c:
            _with_a_lease(c)
            yield c
            app_mod.control._leases.clear()

    def test_a_zone_goes_on_protecting_the_cell(self, client):
        """A zone file that cannot be read stops all motion, and it should:
        the cell's zones are unknown then. A name that was taken yesterday
        is no reason for that."""
        doc = client.get(f"{API}/zones").json()
        assert doc["blocked"] is None
        assert [z["name"] for z in doc["zones"]] == ["table\n"]
        r = client.get(f"{API}/zones/table%0A")
        assert r.status_code == 200, r.text
        assert r.json()["enabled"] is True

    def test_a_zone_can_be_deleted_and_none_is_stored_under_such_a_name(
            self, client):
        body = client.get(f"{API}/zones/table%0A").json()
        r = client.put(f"{API}/zones/table%0A", json=body)
        assert r.status_code == 422, r.text
        r = client.delete(f"{API}/zones/table%0A", params={
            "confirm": True, "reason": "stored again under a clean name"})
        assert r.status_code == 200, r.text
        assert client.get(f"{API}/zones").json()["zones"] == []

    def test_a_tool_and_a_payload_of_the_cell(self, client):
        doc = client.get(f"{API}/cell").json()
        assert list(doc["tools"]) == ["pointer\n"]
        assert list(doc["payloads"]) == ["disc\n"]
        for path in ("cell/tools/pointer%0A", "cell/payloads/disc%0A"):
            r = client.delete(f"{API}/{path}")
            assert r.status_code == 200, (path, r.text)
        doc = client.get(f"{API}/cell").json()
        assert doc["tools"] == {} and doc["payloads"] == {}

    def test_a_recipe(self, client):
        names = [r["name"] for r in client.get(
            f"{API}/sanding/recipes").json()["recipes"]]
        assert names == ["primer\n"]
        assert client.get(
            f"{API}/sanding/recipes/primer%0A").status_code == 200
        r = client.delete(f"{API}/sanding/recipes/primer%0A",
                          params={"reason": "under a clean name now"})
        assert r.status_code == 200, r.text

    def test_a_pose_and_a_sequence(self, client, code_lines):
        assert client.get(f"{API}/poses/pick%0A").status_code == 200
        out = _program_of_sequence(client, "cycle%0A")
        assert len(code_lines(out["source"])) == 1          # the move
        r = client.post(f"{API}/poses/pick%0A/rename", json={"to": "pick"})
        assert r.status_code == 200, r.text
        assert client.delete(f"{API}/sequences/cycle%0A").status_code == 200


# ------------------------------------------------- a comment, by one function
def _pieces(node: ast.AST) -> list[str | None]:
    """An expression that builds text, as its pieces from left to right: the
    constants as they are, and None for everything put between them."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [p for value in node.values for p in _pieces(value)]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _pieces(node.left) + _pieces(node.right)
    return [None]


def _puts_something_into_a_comment(node: ast.AST) -> bool:
    """True when the expression opens a comment and then, on the same line,
    puts in something that is not a constant. A comment is opened by `-- `
    where a line begins, or right behind what was put in before it, and by
    `  -- ` behind code, which is how this package writes one at the end of
    a line. A dash in a sentence (`{code} -- inconclusive`) opens none."""
    in_comment = False
    at_start = True                 # nothing but blanks on this line so far
    for piece in _pieces(node):
        if piece is None:
            if in_comment:
                return True
            at_start = False
            continue
        if "\n" in piece:
            in_comment, at_start = False, True
            piece = piece.rsplit("\n", 1)[1]
        if (piece.startswith("-- ") or "  -- " in piece
                or (at_start and piece.lstrip(" ").startswith("-- "))):
            in_comment = True
        if piece.strip(" "):
            at_start = False
    return False


def _comments_written_by_hand() -> set[str]:
    found = set()
    for path in sorted(FWS.rglob("*.py")):
        if path.name == "lua_text.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.JoinedStr | ast.BinOp) \
                    and _puts_something_into_a_comment(node):
                found.add(f"{path.relative_to(FWS)}:{node.lineno}")
    return found


class TestWhereCommentsAreWritten:
    def test_nowhere_but_in_the_one_function(self):
        """A tripwire, not a proof. It reads the package for the shapes this
        fault had: an f-string or a `+` that writes `-- ` and then puts
        something in on the same line. A comment that is all constant is
        not found, and needs no function."""
        assert sorted(_comments_written_by_hand()) == []

    @pytest.mark.parametrize("source", [
        'f"-- {name}"',
        'f"  -- {label}"',
        '"-- " + name',
        'f"{call}  -- {label}"',
        'call + "  -- " + label',
        'f"-- {a}" + (f"  ({b})" if b else "")',
        'f"-- made by FWS: {action} {name}\\n" + movej(pose)',
        'f"{indent}-- {text}"',
    ])
    def test_the_tripwire_trips(self, source):
        assert _puts_something_into_a_comment(ast.parse(source).body[0].value)

    @pytest.mark.parametrize("source", [
        'f"{call}  -- above the first lane"',
        'call + "  -- the program stops if this times out"',
        'f"returned {code} -- inconclusive, {why}"',
        'f"--port {port}"',
        'f"-- a constant line\\nSetSysVarValue({slot}, 0)\\n"',
        'f"{mark}: stop after {ms} ms.\\n-- made by FWS.\\nWaitMs({ms})"',
        '"-- " + "all constant"',
    ])
    def test_and_does_not_trip_on_what_is_no_fault(self, source):
        assert not _puts_something_into_a_comment(
            ast.parse(source).body[0].value)
