"""A sanding program from four taught corners.

What is pinned: the lanes land on the taught surface and stay inside it, a
dry run is lifted off it on the side the tool came from, the contact program
and straight moves are refused until they are proven, and four points that
are not one flat rectangle are refused with a reason.
"""
from __future__ import annotations

import hashlib

import pytest

from fws import sanding as m
from fws import sanding_program as sp
from fws.poses import Pose
from fws.sanding import Panel, SandingError, SandingHardware, SandingRecipe

DOWN = [180.0, 0.0, 0.0]                     # tool axis pointing at the floor


def _corner(name, x, y, z=100.0, rot=DOWN, tool=1, wobj=0):
    return Pose(name, [10, -80, 90, -100, -90, 0], [x, y, z, *rot],
                tool=tool, wobj=wobj)


def _lid(z3=100.0):
    return [_corner("c1", 400, -150), _corner("c2", 740, -150),
            _corner("c3", 740, 90, z3), _corner("c4", 400, 90)]


def _hw():
    return SandingHardware(
        compliance="robot_ft", device="test", force_min_n=5, force_max_n=100,
        stroke_mm=0, tool_mass_kg=1.5, robot_payload_kg=20,
        pad_diameter_mm=127, orbit_mm=5, speed_min_rpm=1000,
        speed_max_rpm=10000, sander_output={"kind": "digital", "index": 3})


def _plan(surf):
    recipe = SandingRecipe(grit=180, force_n=15, force_abort_n=40,
                           sander_speed_rpm=3000, feed_mm_s=20)
    return m.plan(recipe, _hw(), Panel(length_mm=surf["length_mm"],
                                       width_mm=surf["width_mm"]))


def _solve(pose, ref):
    return [round(v / 10.0, 3) for v in pose]


def _gen(corners=None, **kw):
    corners = corners or _lid()
    kw.setdefault("allow_linear", True)
    return sp.generate(corners, _plan(sp.surface(corners)), _solve, **kw)


class TestSurface:
    def test_a_taught_lid_is_measured(self):
        s = sp.surface(_lid())
        assert (s["length_mm"], s["width_mm"]) == (340.0, 240.0)
        assert s["normal"] == [0.0, 0.0, 1.0] and not s["blocked"]

    def test_the_lift_side_follows_the_tool_not_the_corner_order(self):
        c = _lid()
        s = sp.surface([c[0], c[3], c[2], c[1]])     # taught the other way
        assert s["normal"] == [0.0, 0.0, 1.0]

    def test_a_twisted_surface_is_refused(self):
        s = sp.surface(_lid(z3=130.0))
        assert "corners.not_flat" in {f["id"] for f in s["findings"]}
        with pytest.raises(SandingError, match="flat surfaces only"):
            _gen(_lid(z3=130.0))

    def test_corners_out_of_order_are_refused(self):
        c = _lid()
        s = sp.surface([c[0], c[2], c[1], c[3]])
        assert s["blocked"]

    def test_a_pad_that_was_not_flat_is_refused(self):
        c = _lid()
        c[2] = _corner("c3", 740, 90, rot=[160.0, 0.0, 0.0])
        assert "corners.pad_not_flat" in {
            f["id"] for f in sp.surface(c)["findings"]}

    def test_mixed_tools_and_work_frames_are_refused(self):
        c = _lid()
        c[1] = _corner("c2", 740, -150, tool=0)
        with pytest.raises(SandingError, match="different tool"):
            sp.surface(c)
        with pytest.raises(SandingError, match="base frame only"):
            sp.surface([_corner(f"c{i}", x, y, wobj=2) for i, (x, y) in
                        enumerate([(0, 0), (300, 0), (300, 200), (0, 200)])])


class TestDryRun:
    def test_every_target_is_lifted_and_inside_the_lid(self):
        out = _gen(lift_mm=50)
        assert out["targets"]
        for t in out["targets"]:
            x, y, z = t["tcp"][:3]
            assert z == 150.0 and t["tcp"][3:] == DOWN
            assert 400 + 63.5 - 1e-6 <= x <= 740 - 63.5 + 1e-6
            assert -150 + 63.5 - 1e-6 <= y <= 90 - 63.5 + 1e-6

    def test_one_joint_move_then_straight_lines_and_nothing_else(self):
        out = _gen()
        calls = [ln.split("(")[0] for ln in out["source"].splitlines()
                 if ln and not ln.startswith("--")]
        assert calls[0] == "MoveJ" and set(calls[1:]) == {"MoveL"}
        assert len(calls) == out["moves"]
        assert "FT_" not in out["source"] and "SetDO" not in out["source"]

    def test_each_solution_seeds_the_next(self):
        refs = []

        def solve(pose, ref):
            refs.append(list(ref))
            return [float(len(refs))] * 6

        c = _lid()
        sp.generate(c, _plan(sp.surface(c)), solve, allow_linear=True)
        assert refs[0] == c[0].joints and refs[1] == [1.0] * 6

    def test_a_point_out_of_reach_names_the_stroke(self):
        def solve(pose, ref):
            raise SandingError("no solution")

        c = _lid()
        with pytest.raises(SandingError, match="stroke 1 start: no solution"):
            sp.generate(c, _plan(sp.surface(c)), solve, allow_linear=True)

    def test_contact_and_unproven_straight_moves_are_refused(self):
        with pytest.raises(SandingError, match="not generated yet"):
            _gen(mode="contact")
        with pytest.raises(SandingError, match="enable_movel"):
            _gen(allow_linear=False)

    def test_a_dry_run_cannot_be_lowered_onto_the_part(self):
        with pytest.raises(SandingError, match="lift_mm"):
            _gen(lift_mm=5)


class TestNamesInTheProgram:
    def test_one_that_ends_in_a_line_break_writes_no_code(self, code_lines):
        """A name is refused with one now. A corner or a recipe stored under
        one before that is still read, and what stood behind the name in a
        comment came out as a line of its own."""
        plain = _gen()["source"]
        corners = _lid()
        corners[0].name = "c1\n"
        out = _gen(corners=corners, name="primer\n")["source"]
        assert code_lines(out) == code_lines(plain)
        assert out.count("\n") == plain.count("\n")

    def test_the_comments_of_plain_names_are_written_as_they_were(self):
        """A program is released by its exact bytes, so text that was one
        line of plain ASCII is not touched: no blank is cut, nothing is
        added. These are the comments the gateway wrote before one function
        wrote them all."""
        src = _gen(name="primer")["source"]
        comments = [line[line.index("--"):] for line in src.split("\n")
                    if "--" in line]
        assert comments == [
            "-- generated by FWS: sanding lanes primer, DRY RUN",
            "-- 3 strokes on a 340 x 240 mm surface, taught as "
            "c1, c2, c3, c4",
            "-- Every target is 50 mm off the surface. No force call, "
            "and nothing here",
            "-- switches the sander. Literal targets, so the path check can "
            "solve each one.",
            "-- above the first lane",
            "-- pass 1 stroke 1",
            "-- to pass 1 stroke 2",
            "-- pass 1 stroke 2",
            "-- to pass 1 stroke 3",
            "-- pass 1 stroke 3",
        ]
        assert src.endswith("\n") and not src.endswith("\n\n")
        # The whole file, as its hash: the one this plan had before.
        assert hashlib.sha256(src.encode()).hexdigest().startswith(
            "eb21e341aa585a27")


# ------------------------------------------------------------------ the API
def _client(fake, tmp_path, **over):
    from fastapi.testclient import TestClient

    from fws import app as app_mod
    from fws import config as config_mod
    settings = config_mod.load(**{
        "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path), **over})
    app_mod.create_app(settings)
    for c in _lid():
        app_mod.poses.save(c, overwrite=True)
    return TestClient(app_mod.app)


RECIPE = {"grit": 180, "force_n": 15, "force_abort_n": 40,
          "sander_speed_rpm": 3000, "feed_mm_s": 20}
BODY = {"corners": ["c1", "c2", "c3", "c4"], "recipe": RECIPE}
P = "/api/v1/sanding"


class TestApi:
    def test_a_dry_run_is_solved_by_the_controller_and_lints_clean(
            self, fake, tmp_path):
        c = _client(fake, tmp_path, **{"features.enable_movel": True})
        r = c.post(f"{P}/program", json=BODY)
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["mode"] == "dry_run" and out["lint_errors"] == []
        assert out["moves"] == out["plan"]["stroke_count"] * 2
        assert out["source"].startswith("-- generated by FWS")
        assert len(out["sha256"]) == 64
        assert not [n for n, *_ in fake.calls if n.startswith("Move")]

    def test_straight_moves_stay_refused_until_the_switch_is_on(
            self, fake, tmp_path):
        c = _client(fake, tmp_path)
        r = c.post(f"{P}/program", json=BODY)
        assert r.status_code == 422 and "enable_movel" in r.text

    def test_the_contact_program_is_refused(self, fake, tmp_path):
        c = _client(fake, tmp_path, **{"features.enable_movel": True})
        r = c.post(f"{P}/program", json={**BODY, "mode": "contact"})
        assert r.status_code == 422 and "FT_Control" in r.text

    def test_the_surface_is_a_read_and_an_unknown_corner_is_a_404(
            self, fake, tmp_path):
        c = _client(fake, tmp_path)
        s = c.post(f"{P}/surface", json=BODY["corners"])
        assert s.status_code == 200 and s.json()["length_mm"] == 340.0
        assert "_points" not in s.json()
        assert c.post(f"{P}/program", json={
            **BODY, "corners": ["c1", "c2", "c3", "nope"]}).status_code == 404
