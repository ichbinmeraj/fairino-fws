"""Every FR arm's published geometry, and a URDF for it with no robot.

The numbers under test come from FAIRINO's user manual 4.0.2 (tables 2.4-1 to
2.4-11). The expected positions below are worked out BY HAND from those
tables, not by the code under test:

    all joints at zero      flange = (-(a2 + a3), -(d4 + d6), d1 - d5)
    joint 2 at -90 degrees  flange = (-d5, -(d4 + d6), d1 + a2 + a3)

and once more with a textbook Denavit-Hartenberg product written out in this
file, so the gateway's chain convention is checked against the manual's and
not against itself.
"""
from __future__ import annotations

import json
import math
import pathlib
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import arm_reference as ref
from fws import arms, zones
from fws import config as config_mod
from fws import model as model_mod


def _client(fake):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
    }))
    return TestClient(app_mod.app)


def _flange(aid: str, joints: list[float]) -> tuple[float, float, float]:
    arm = ref.reference_arm(aid)
    return model_mod.flange_point(arm, model_mod.frames(arm, joints))


# -- a textbook standard-DH product, independent of fws.model -----------------

def _mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)]
            for i in range(4)]


def _dh(theta, d, a, alpha):
    """Rz(theta) Tz(d) Tx(a) Rx(alpha): the standard (distal) convention."""
    ct, st, ca, sa = (math.cos(theta), math.sin(theta),
                      math.cos(alpha), math.sin(alpha))
    return [[ct, -st * ca, st * sa, a * ct],
            [st, ct * ca, -ct * sa, a * st],
            [0.0, sa, ca, d],
            [0.0, 0.0, 0.0, 1.0]]


def _textbook_flange(rows, joints_deg):
    t = [[1.0 if i == j else 0.0 for j in range(4)] for i in range(4)]
    for row, q in zip(rows, joints_deg, strict=True):
        t = _mul(t, _dh(math.radians(q), row["d_mm"], row["a_mm"],
                        row["alpha_rad"]))
    return (t[0][3], t[1][3], t[2][3])


class TestTheNumbers:
    @pytest.mark.parametrize("aid,want", [
        ("fr3", (-520.0, -202.0, 38.0)),
        ("fr3-wms", (-520.0, -202.0, 38.0)),
        ("fr3-wml", (-820.0, -202.0, 38.0)),
        ("fr3-c", (-520.0, -202.0, 38.0)),
        ("fr5", (-820.0, -202.0, 50.0)),
        ("fr5-c", (-820.0, -202.0, 38.0)),
        ("fr5-wml", (-1786.0, -265.0, 66.0)),
        ("fr10", (-1286.0, -265.0, 66.0)),
        ("fr16", (-920.0, -265.0, 66.0)),
        ("fr20", (-1716.0, -286.0, 77.0)),
        ("fr30", (-1236.0, -286.0, 77.0)),
    ])
    def test_all_joints_at_zero(self, aid, want):
        assert _flange(aid, [0, 0, 0, 0, 0, 0]) == pytest.approx(want,
                                                                 abs=1e-6)

    @pytest.mark.parametrize("aid,want", [
        ("fr3", (-102.0, -202.0, 660.0)),
        ("fr10", (-114.0, -265.0, 1466.0)),
        ("fr16", (-114.0, -265.0, 1100.0)),
        ("fr30", (-138.0, -286.0, 1451.0)),
        ("fr5-wml", (-114.0, -265.0, 1966.0)),
    ])
    def test_the_arm_pointing_straight_up(self, aid, want):
        assert _flange(aid, [0, -90, 0, 0, 0, 0]) == pytest.approx(want,
                                                                   abs=1e-6)

    @pytest.mark.parametrize("aid", ["fr5", "fr20"])
    def test_the_arms_we_run_carry_the_lengths_we_measured(self, aid):
        """The manual and the two controllers agree exactly. An edit to
        either side that breaks that must be looked at, not merged."""
        measured = model_mod.ARMS[aid]
        published = ref.reference_arm(aid)
        for a, b in zip(published.chain, measured.chain, strict=True):
            assert a.xyz_mm == b.xyz_mm and a.twist_rad == b.twist_rad
        assert published.flange_mm == measured.flange_mm

    @pytest.mark.parametrize("aid", sorted(
        a for a in ("fr3", "fr3-wms", "fr3-wml", "fr5", "fr5-wml", "fr10",
                    "fr16", "fr20")))
    def test_the_lengths_add_up_to_the_catalogue_reach(self, aid):
        """Two tables from two sources: the distributor's reach and the
        manual's lengths. reach = a2 + a3 + d5 on every model but one, so
        a mistyped length shows up here."""
        d = ref.describe(aid)["kinematics"]["lengths_mm"]
        assert d["a2"] + d["a3"] + d["d5"] == arms.SPECS[aid].reach_mm

    def test_the_fr30_is_the_one_that_does_not_and_says_so(self):
        """FAIRINO's lengths for the FR30 give 1374 mm; its catalogue reach
        is 1403 mm. Neither is ours to correct, so the entry must carry the
        open question instead of hiding it."""
        k = ref.describe("fr30")["kinematics"]
        got = k["lengths_mm"]["a2"] + k["lengths_mm"]["a3"] + k["lengths_mm"]["d5"]
        assert got == 1374.0 and arms.SPECS["fr30"].reach_mm == 1403.0
        assert k["reach_check"] == {"a2_a3_d5_mm": 1374.0,
                                    "catalogue_reach_mm": 1403.0,
                                    "agrees": False}
        assert any("1403" in n for n in k["notes"])


class TestItIsTheManualsConvention:
    """FWS draws and checks zones from its own chain recipe. The manual
    gives standard DH rows. They must be the same robot."""

    def test_the_dh_rows_are_the_manuals(self):
        rows = ref.describe("fr10")["kinematics"]["dh"]
        assert [(r["a_mm"], r["d_mm"]) for r in rows] == [
            (0.0, 180.0), (-700.0, 0.0), (-586.0, 0.0),
            (0.0, 159.0), (0.0, 114.0), (0.0, 106.0)]
        assert [r["alpha_rad"] for r in rows] == pytest.approx(
            [math.pi / 2, 0, 0, math.pi / 2, -math.pi / 2, 0])

    @pytest.mark.parametrize("aid", ["fr3", "fr5", "fr10", "fr20", "fr30"])
    @pytest.mark.parametrize("q", [
        [0, 0, 0, 0, 0, 0],
        [20, -70, 60, -80, -70, 15],
        [-60, -120, 70, -45, -120, 60],
        [90, -100, 110, -70, -60, 90],
        [-15, -55, 80, -150, -135, 120],
    ])
    def test_a_textbook_dh_product_lands_on_the_same_flange(self, aid, q):
        rows = ref.describe(aid)["kinematics"]["dh"]
        assert _flange(aid, q) == pytest.approx(_textbook_flange(rows, q),
                                                abs=1e-6)


class TestTrustIsStated:
    def test_only_arms_with_a_built_in_measured_chain_say_measured(self):
        built_in = {"fr5", "fr20"}
        said = {aid for aid, r in ref.REFERENCE.items()
                if r.trust == ref.MEASURED}
        assert said == built_in

    def test_every_model_in_the_manual_is_here(self):
        """The eleven models with a table in manual 4.0.2, and the FR3-MT,
        which only FAIRINO's URDF describes."""
        assert set(ref.REFERENCE) == {
            "fr3", "fr3-wms", "fr3-wml", "fr3-c", "fr3-mt", "fr5", "fr5-c",
            "fr5-wml", "fr10", "fr16", "fr20", "fr30"}

    def test_every_trust_level_is_explained(self):
        assert ref.REFERENCE["fr3-mt"].trust == ref.SINGLE_SOURCE
        for r in ref.REFERENCE.values():
            assert r.trust in ref.TRUST_LEVELS
            assert r.sources, f"{r.id} names no source"

    def test_a_conflict_shows_both_values_and_which_was_taken(self):
        """FAIRINO's manual prints the FR3's link lengths in the FR5-C
        table. A reader must see that, not a silently chosen number."""
        k = ref.describe("fr5-c")["kinematics"]
        assert k["trust"] == ref.CONFLICT
        c = next(c for c in k["conflicts"] if c["what"] == "a2, a3")
        assert c["taken"] == [425.0, 395.0]
        assert c["other"] == [280.0, 240.0]
        assert "2.4-6" in c["other_source"] and c["why"]

    def test_the_long_fr5_flags_its_flange_distance(self):
        k = ref.describe("fr5-wml")["kinematics"]
        c = next(c for c in k["conflicts"] if c["what"] == "d6")
        assert (c["taken"], c["other"]) == ([106.0], [160.0])


class TestAPublishedChainIsNeverTheSafetyGeometry:
    """The zone check refuses rather than borrow geometry. A published
    chain is for drawing and planning without a robot; it must not turn
    into what the gateway checks a real arm against."""

    def test_the_zone_check_still_has_nothing_for_an_unmeasured_arm(self):
        assert ref.reference_arm("fr10") is not None
        assert model_mod.arm_for("FR10-V1-001") is None
        assert zones.body_for("FR10-V1-001") is None

    def test_asking_for_a_published_arm_registers_nothing(self):
        before = set(model_mod.ARMS)
        for aid in ref.REFERENCE:
            ref.reference_arm(aid)
            ref.urdf(aid)
        assert set(model_mod.ARMS) == before

    def test_an_unknown_model_has_no_chain(self):
        assert ref.reference_arm("fr99") is None


class TestAUrdfWithNoRobot:
    def _joint(self, root, name):
        return next(j for j in root.findall("joint") if j.get("name") == name)

    def test_the_fr10_has_the_published_lengths_in_metres(self):
        root = ET.fromstring(ref.urdf("fr10"))
        got = {n: [float(v) for v in
                   self._joint(root, n).find("origin").get("xyz").split()]
               for n in ("j2", "j3", "j4", "j5", "j6", "flange")}
        assert got == {"j2": [0.0, 0.0, 0.18], "j3": [-0.7, 0.0, 0.0],
                       "j4": [-0.586, 0.0, 0.0], "j5": [0.0, 0.0, 0.159],
                       "j6": [0.0, 0.0, 0.114], "flange": [0.0, 0.0, 0.106]}

    def test_it_is_one_chain_of_six_revolute_joints(self):
        root = ET.fromstring(ref.urdf("fr30"))
        rev = [j.get("name") for j in root.findall("joint")
               if j.get("type") == "revolute"]
        assert rev == ["j1", "j2", "j3", "j4", "j5", "j6"]
        assert root.get("name") == "fr30"

    def test_it_says_published_and_never_measured(self):
        body = ref.urdf("fr10")
        assert "PUBLISHED" in body and "NOT measured" in body
        assert "MEASURED" not in body

    def test_an_arm_we_measured_keeps_saying_so(self):
        """The FR20's own controller says 166.0 for d4; the vendor's URDF
        rounds it to 166.01. The measured number is the one served."""
        body = ref.urdf("fr20")
        assert "MEASURED" in body and "NOT measured" not in body
        root = ET.fromstring(body)
        assert [float(v) for v in self._joint(root, "j5").find("origin")
                .get("xyz").split()] == [0.0, 0.0, 0.166]
        assert [float(v) for v in self._joint(root, "flange").find("origin")
                .get("xyz").split()] == [0.0, 0.0, 0.12]

    def test_limits_and_speeds_are_the_catalogues(self):
        root = ET.fromstring(ref.urdf("fr10"))
        j3 = self._joint(root, "j3").find("limit")
        assert float(j3.get("lower")) == pytest.approx(math.radians(-160))
        assert float(j3.get("upper")) == pytest.approx(math.radians(160))
        j1 = self._joint(root, "j1").find("limit")
        assert float(j1.get("velocity")) == pytest.approx(math.radians(120))
        j6 = self._joint(root, "j6").find("limit")
        assert float(j6.get("velocity")) == pytest.approx(math.radians(180))

    def test_a_model_with_no_catalogue_entry_gets_a_full_turn(self):
        """No tight limit is invented for a model whose ranges we do not
        have: a planner that trusts a made-up bound refuses real poses."""
        root = ET.fromstring(ref.urdf("fr5-c"))
        lim = self._joint(root, "j3").find("limit")
        assert float(lim.get("upper")) == pytest.approx(2 * math.pi)

    def test_visuals_can_be_left_out(self):
        assert "<visual>" in ref.urdf("fr16")
        assert "<visual>" not in ref.urdf("fr16", visuals="none")

    def test_an_unknown_model_is_refused_by_name(self):
        with pytest.raises(KeyError, match="fr99"):
            ref.urdf("fr99")


class TestOverHttp:
    def test_one_arm_with_its_lengths_and_sources(self, fake):
        with _client(fake) as c:
            r = c.get("/api/v1/arms/fr10")
            assert r.status_code == 200
            d = r.json()
            assert d["arm"] == "fr10" and d["label"] == "FR10"
            assert d["kinematics"]["lengths_mm"] == {
                "d1": 180.0, "a2": 700.0, "a3": 586.0,
                "d4": 159.0, "d5": 114.0, "d6": 106.0}
            assert d["kinematics"]["trust"] == "published"
            assert d["spec"]["rated_payload_kg"] == 10
            assert d["urdf"] == "/api/v1/arms/fr10/urdf"

    def test_a_model_outside_the_catalogue_still_has_geometry(self, fake):
        with _client(fake) as c:
            d = c.get("/api/v1/arms/fr5-c").json()
            assert d["spec"] is None
            assert d["kinematics"]["lengths_mm"]["d1"] == 140.0

    def test_an_unknown_arm_is_404_and_lists_the_known_ones(self, fake):
        with _client(fake) as c:
            r = c.get("/api/v1/arms/fr99")
            assert r.status_code == 404
            assert "fr10" in r.json()["detail"]["known"]
            assert c.get("/api/v1/arms/fr99/urdf").status_code == 404

    def test_the_urdf_is_xml_and_needs_no_robot(self, fake, monkeypatch):
        from fws.driver import TransportError
        with _client(fake) as c:
            def dead(*a, **k):
                raise TransportError("no route to host")
            for name in ("version", "joint_limits", "forward_kin"):
                monkeypatch.setattr(app_mod.driver, name, dead)
            r = c.get("/api/v1/arms/fr16/urdf?visuals=none")
            assert r.status_code == 200
            assert "xml" in r.headers["content-type"]
            root = ET.fromstring(r.text)
            assert len(root.findall("joint")) == 7      # six plus the flange
            assert "<visual>" not in r.text

    def test_the_connected_arms_urdf_is_never_another_models(
            self, fake, monkeypatch):
        """An FR10 whose fit did not happen (the controller was off when
        the gateway started) must not get the FR5's chain under the URL
        that means "this arm". It is told where the published one is."""
        from fws.driver import TransportError, Version

        def no_kinematics(*a, **k):
            raise TransportError("no route to host")
        client = _client(fake)          # built, not started yet
        monkeypatch.setattr(
            app_mod.driver, "version",
            lambda *a, **k: Version(hardware="FR10-V1-001(V6.0)",
                                    software="V3.8.5", qnx="7.0"))
        monkeypatch.setattr(app_mod.driver, "forward_kin", no_kinematics)
        try:
            with client as c:
                assert "fr10" not in model_mod.ARMS
                r = c.get("/api/v1/model/urdf")
                assert r.status_code == 404
                d = r.json()["detail"]
                assert "FR10" in d["message"]
                assert d["published"] == "/api/v1/arms/fr10/urdf"
                # The description already refused; it points the same way.
                r = c.get("/api/v1/model")
                assert r.status_code == 404
                assert (r.json()["detail"]["published"]
                        == "/api/v1/arms/fr10/urdf")
        finally:
            model_mod.ARMS.pop("fr10", None)
            model_mod.LEARNED.pop("fr10", None)

    def test_with_the_controller_silent_the_urdf_is_still_the_fr5s(
            self, fake, monkeypatch):
        """The fallback that stays: nobody can say which arm this is, so
        the document is the FR5's and carries the FR5's own speeds."""
        from fws.driver import TransportError
        with _client(fake) as c:
            def dead(*a, **k):
                raise TransportError("no route to host")
            for name in ("version", "joint_limits"):
                monkeypatch.setattr(app_mod.driver, name, dead)
            r = c.get("/api/v1/model/urdf")
            assert r.status_code == 200
            root = ET.fromstring(r.text)
            assert root.get("name") == "fr5"
            j1 = next(j for j in root.findall("joint")
                      if j.get("name") == "j1")
            # 180 deg/s, the FR5's catalogue speed, to six places.
            assert j1.find("limit").get("velocity") == "3.141593"
            # No controller, so no soft limits: a full turn, not a guess.
            assert float(j1.find("limit").get("upper")) == pytest.approx(
                2 * math.pi)

    def test_a_bad_visuals_mode_is_422(self, fake):
        with _client(fake) as c:
            assert c.get("/api/v1/arms/fr16/urdf?visuals=meshes"
                         ).status_code == 422

    def test_the_list_names_every_model_and_its_trust(self, fake):
        with _client(fake) as c:
            d = c.get("/api/v1/arms").json()
            got = {k["arm"]: k["trust"] for k in d["kinematics"]}
            assert got["fr5"] == "measured" and got["fr10"] == "published"
            assert got["fr5-c"] == "conflict"
            assert set(got) == set(ref.REFERENCE)
            assert len(d["arms"]) == len(arms.SPECS)   # the catalogue stays


ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestThePublishedDataFile:
    def test_the_file_and_the_page_are_current(self):
        r = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "gen_arm_data.py"),
             "--check"], capture_output=True, text=True, check=False)
        assert r.returncode == 0, r.stdout + r.stderr

    def test_a_reader_of_the_file_alone_can_rebuild_the_arm(self):
        """Someone in another language has only the JSON. Its DH rows,
        multiplied out the textbook way, must land where the manual's
        lengths say by hand."""
        data = json.loads(
            (ROOT / "docs" / "data" / "fairino-arms.json").read_text())
        assert data["schema"] == 1
        by_id = {a["arm"]: a for a in data["arms"]}
        assert _textbook_flange(by_id["fr10"]["kinematics"]["dh"],
                                [0, 0, 0, 0, 0, 0]) == pytest.approx(
            (-1286.0, -265.0, 66.0), abs=1e-6)
        assert _textbook_flange(by_id["fr30"]["kinematics"]["dh"],
                                [0, -90, 0, 0, 0, 0]) == pytest.approx(
            (-138.0, -286.0, 1451.0), abs=1e-6)
        assert by_id["fr5-c"]["kinematics"]["conflicts"]
