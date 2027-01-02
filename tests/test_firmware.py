"""Firmware detection and the per-release call table.

The two firmwares on site are the fixed points: v3.8.5.1 (FR5) and v3.8.1.1
(FR20). Everything else is checked against what Fairino's SDK for each
release sends (fws/protocol/firmware_wire.py).
"""
from __future__ import annotations

import ast
import contextlib
import itertools
import pathlib

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import firmware as fw
from fws.driver import CONFIG_CALLS, MOTION_CALLS, RobotDriver, RobotError
from fws.firmware_api import GATEWAY_SENDS, call_sheet, tie_frame_to_firmware
from fws.protocol.firmware_wire import HISTORY, RELEASES
from fws.testing.fake_controller import FakeController

V = fw.FirmwareVersion.parse
FR5, FR20 = V("v3.8.5.1"), V("v3.8.1.1")


class TestReadingTheVersion:
    @pytest.mark.parametrize("text,parts", [
        ("v3.8.5.1", (3, 8, 5, 1)),        # as the FR5 reports it
        ("v3.8.1.1", (3, 8, 1, 1)),        # as the FR20 reports it
        ("V3.9.0", (3, 9, 0)),
        ("3.8.7.1", (3, 8, 7, 1)),
        ("robot software V4.0.2 (build 77)", (4, 0, 2)),
    ])
    def test_version_strings(self, text, parts):
        assert V(text).parts == parts

    @pytest.mark.parametrize("text", ["", "unknown", "V", None, 385, ["v3"]])
    def test_what_cannot_be_read_is_none_not_a_guess(self, text):
        assert V(text) is None

    def test_ordering_is_numeric_not_text(self):
        assert V("3.10.0") > V("3.9.9") > V("3.8.7.1") > V("3.8.7")


class TestHowWellAFirmwareIsKnown:
    def test_the_two_on_site_are_verified(self):
        assert FR5.level == fw.VERIFIED and FR5.release == "3.8.5"
        assert FR20.level == fw.VERIFIED and FR20.release == "3.8.1"

    def test_a_published_release_is_documented(self):
        assert V("3.9.4").level == fw.DOCUMENTED
        # A build of a published release counts as that release.
        assert V("3.9.4.2").level == fw.DOCUMENTED
        assert V("3.9.4.2").release == "3.9.4"

    def test_403_is_a_published_release(self):
        # Fairino's SDK for robot software 4.0.3 is of 24 Dec 2026.
        assert V("V4.0.3").level == fw.DOCUMENTED
        assert V("V4.0.3").release == "4.0.3"
        assert V("4.0.3.1").release == "4.0.3"

    def test_outside_and_between(self):
        assert V("4.1.0").level == fw.NEWER
        assert V("3.6.0").level == fw.OLDER
        assert V("3.8.8").level == fw.BETWEEN
        assert fw.level_of(None) == fw.UNKNOWN

    def test_every_level_has_a_meaning(self):
        for v in (FR5, V("3.9.4"), V("4.1.0"), V("3.6.0"), V("3.8.8"), None):
            assert fw.report("x", v)["meaning"]


class TestWhatAFirmwareExpects:
    def test_movel_changed_shape_three_times(self):
        assert fw.expect("MoveL", FR20).shapes == ("12",)
        assert fw.expect("MoveL", V("3.8.4")).shapes == ("13",)
        assert "[33]" in fw.expect("MoveL", FR5).shapes
        assert "[33]" in fw.expect("MoveL", V("4.0.2")).shapes

    @pytest.mark.parametrize("method", [
        "MoveL", "MoveJ", "MoveC", "ServoJ", "ServoCart", "SetLoadCoord",
        "FT_Control", "WeaveSetPara"])
    def test_a_403_controller_is_sent_what_a_402_one_takes(self, method):
        """The SDK for 4.0.3 changes no call that existed before it. The
        shapes are read from that release: not guessed, as they would be
        for a firmware the table does not have."""
        e = fw.expect(method, V("V4.0.3"))
        assert e.basis == fw.BY_RELEASE and e.release == "4.0.3"
        assert e.shapes == fw.expect(method, V("4.0.2")).shapes

    def test_tool_lookup_by_number_arrived_in_3_8_6(self):
        # Seen on site: neither robot answers GetToolCoordWithID.
        for v in (FR5, FR20):
            e = fw.expect("GetToolCoordWithID", v)
            assert e.basis == fw.NOT_YET and e.since == "3.8.6"
        assert fw.expect("GetToolCoordWithID", V("3.8.6")).known

    def test_a_call_no_sdk_sends_says_nothing(self):
        # GetJointTorques exists on the controller but no SDK release sends
        # it. The table must not turn that into "absent".
        assert fw.expect("GetJointTorques", FR5).basis == fw.UNDOCUMENTED

    def test_newer_firmware_keeps_only_what_never_changed(self):
        new = V("4.3.0")
        assert fw.expect("StartJOG", new).basis == fw.STABLE
        assert fw.expect("StartJOG", new).shapes == ("6",)
        assert fw.expect("MoveL", new).basis == fw.UNCERTAIN
        assert not fw.expect("MoveL", new).known

    def test_older_firmware_does_not_inherit_later_calls(self):
        old = V("3.6.0")
        assert fw.expect("StartJOG", old).basis == fw.STABLE
        # Introduced later, so nothing is known about it on older firmware.
        assert not fw.expect("GetToolCoordWithID", old).known

    def test_between_releases_needs_both_neighbours_to_agree(self):
        assert fw.expect("StartJOG", V("3.8.8")).basis == fw.BRACKETED
        # 3.8.4 takes 13 arguments, 3.8.5 also takes the list: not agreed.
        assert fw.expect("MoveL", V("3.8.4.5")).basis == fw.BY_RELEASE
        assert fw.expect("ServoJT", V("3.8.7.0.5")).basis in (
            fw.BY_RELEASE, fw.UNCERTAIN)

    def test_unread_version_is_treated_as_the_strictest_case(self):
        assert not fw.expect("MoveL", None).known
        assert fw.expect("StartJOG", None).known


class TestRefusal:
    def test_wrong_shape_for_a_known_firmware(self):
        why = fw.refusal("MoveL", ([0.0] * 33,), FR20)
        assert "v3.8.1.1" in why and "12 arguments" in why
        assert "one list of 33 values" in why

    def test_right_shape_is_sent(self):
        assert fw.refusal("MoveL", ([0.0] * 33,), FR5) is None
        assert fw.refusal("MoveL", (0,) * 12, FR20) is None
        assert fw.refusal("StartJOG", (0,) * 6, V("9.9.9")) is None

    def test_unlisted_firmware_and_a_call_that_changed_before(self):
        why = fw.refusal("MoveL", ([0.0] * 33,), V("4.3.0"))
        assert "not in FWS's firmware table" in why
        assert fw.refusal("MoveL", ([0.0] * 33,), V("4.3.0"),
                          trust_unlisted=True) is None

    def test_the_operator_cannot_wave_through_a_known_mismatch(self):
        assert fw.refusal("MoveL", ([0.0] * 33,), FR20, trust_unlisted=True)

    def test_a_config_write_is_refused_only_on_a_known_mismatch(self):
        # 3.7.6 takes SetLoadWeight(weight); later releases add a number.
        assert fw.refusal("SetLoadWeight", (0, 1.0), V("3.7.6"), moves=False)
        assert fw.refusal("SetLoadWeight", (0, 1.0), FR20, moves=False) is None
        assert fw.refusal("SetAxleLuaEnableDeviceType", (0,) * 4, V("4.3.0"),
                          moves=False) is None

    def test_calls_the_table_does_not_know_are_left_to_the_other_gates(self):
        assert fw.refusal("SomethingNew", (1, 2), FR5) is None


class TestTheStatusFrame:
    def test_the_lengths_seen_on_site(self):
        assert fw.frame_check(FR5, 433)["verdict"] == "match"
        assert fw.frame_check(FR20, 429)["verdict"] == "match"

    def test_a_length_that_does_not_fit_the_version_is_said_out_loud(self):
        r = fw.frame_check(FR20, 433)
        assert r["verdict"] == "mismatch" and "429" in r["detail"]

    def test_no_expectation_is_not_a_match(self):
        assert fw.frame_check(V("3.8.6"), 433)["verdict"].startswith(
            "no expectation")
        assert fw.frame_check(None, 433)["verdict"].startswith(
            "no expectation")
        assert fw.frame_check(FR5, None)["verdict"] == "no frame seen"

    def test_frame_evidence_is_tied_to_the_firmware(self):
        class Trust:
            seen: tuple | None = None

            def set_software(self, n, software):
                self.seen = (n, software)

        class Stream:
            trust = Trust()

            def snapshot(self):
                return {"frame_len": 429}

        class Driver:
            software = "v3.8.1.1"

        stream = Stream()
        tie_frame_to_firmware(Driver(), stream)
        assert stream.trust.seen == (429, "v3.8.1.1")
        Driver.software = None
        stream.trust.seen = None
        tie_frame_to_firmware(Driver(), stream)
        assert stream.trust.seen is None


class TestTheGeneratedTable:
    def test_releases_are_in_order_and_cover_the_site(self):
        keys = [tuple(int(p) for p in r[0].split(".")) for r in RELEASES]
        assert keys == sorted(keys) and len(set(keys)) == len(keys)
        assert {"3.8.1", "3.8.5"} <= {r[0] for r in RELEASES}

    def test_history_is_well_formed(self):
        names = {r[0] for r in RELEASES}
        for method, steps in HISTORY.items():
            assert steps and steps[0][1], method
            assert all(r in names for r, _ in steps), method
            for (_, a), (_, b) in itertools.pairwise(steps):
                assert a != b, f"{method}: a step that changes nothing"

    def test_403_adds_calls_and_changes_none(self):
        """What fws/support_matrix.py says of robot software 4.0.3, held
        against the table: its SDK differs from the one for 4.0.2 only in
        calls that are new, and the gateway sends none of them."""
        touched = {method: steps for method, steps in HISTORY.items()
                   if any(release == "4.0.3" for release, _ in steps)}
        assert len(touched) == 14
        changed = sorted(m for m, steps in touched.items() if len(steps) > 1)
        assert changed == [], "shape changed in 4.0.3"
        assert all("Polish" in method for method in touched)
        assert not set(touched) & set(GATEWAY_SENDS)

    def test_only_names_and_shapes_are_recorded(self):
        text = pathlib.Path(
            fw.__file__).with_name("protocol").joinpath(
                "firmware_wire.py").read_text()
        assert "def " not in text and "self.robot" not in text


def _calls_in_source() -> dict[str, set[str]]:
    """Every literal wire call in fws/, with how many arguments it passes."""
    found: dict[str, set[str]] = {}
    root = pathlib.Path(fw.__file__).parent
    for path in root.rglob("*.py"):
        if {"testing", "protocol"} & set(path.parts):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            name = getattr(node, "func", None)
            name = getattr(name, "attr", getattr(name, "id", None))
            if not (isinstance(node, ast.Call)
                    and name in ("_call", "stop_call")
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                continue
            rest = node.args[1:]
            shape = ("*" if any(isinstance(a, ast.Starred) for a in rest)
                     else str(len(rest)))
            found.setdefault(node.args[0].value, set()).add(shape)
    return found


# Calls whose method name is chosen at run time, which the scan above cannot
# see. fws/signals.py SignalIO._send picks SetAO or SetToolAO by signal kind.
INDIRECT_CALLS = {"SetToolAO": {"3"}}


class TestTheGatewaysOwnCalls:
    def test_the_indirect_calls_are_still_in_the_source(self):
        text = (pathlib.Path(fw.__file__).parent / "signals.py").read_text()
        for method in INDIRECT_CALLS:
            assert f'"{method}"' in text, method

    def test_the_list_matches_the_source(self):
        source = _calls_in_source()
        for method, shapes in INDIRECT_CALLS.items():
            source.setdefault(method, set()).update(shapes)
        assert set(source) == set(GATEWAY_SENDS)
        for method, shapes in source.items():
            assert shapes - {"*"} <= set(GATEWAY_SENDS[method]), method

    def test_they_fit_every_release_fairino_published(self):
        """One known exception: 3.7.6 takes SetLoadWeight with one argument.
        The driver refuses it there rather than send two."""
        misfits = {
            (row["method"], release)
            for release, _, _ in RELEASES
            for row in call_sheet(V(release))
            if row["verdict"] == "does not fit"}
        assert misfits == {("SetLoadWeight", "3.7.6")}

    def test_on_site_firmwares_refuse_nothing_the_gateway_sends(self):
        for v in (FR5, FR20):
            assert not [r for r in call_sheet(v)
                        if r["verdict"] in ("does not fit",
                                            "not known for this firmware")]

    def test_stops_are_never_gated(self):
        for stop in ("StopMotion", "ImmStopJOG", "ProgramStop", "StopJOG",
                     "PauseMotion", "ResetAllError"):
            assert stop not in MOTION_CALLS | CONFIG_CALLS


def _driver(fake, **kw) -> RobotDriver:
    return RobotDriver(fake.host, timeout=3.0, port=fake.rpc_port, **kw)


def _last_movel(fake) -> tuple:
    return next(a for n, a in reversed(fake.calls) if n == "MoveL")


class TestTheDriverOnEachFirmware:
    POSE, JOINTS = [1.0] * 6, [2.0] * 6

    def test_it_learns_the_version_from_any_reply(self, fake):
        d = _driver(fake)
        assert d.firmware is None
        d.version()
        assert d.software == "v3.8.5.1" and d.firmware == FR5

    def test_fr5_gets_the_33_value_list(self, fake):
        d = _driver(fake)
        d.move_l(pose=self.POSE, joints=self.JOINTS)
        args = _last_movel(fake)
        assert len(args) == 1 and len(args[0]) == 33

    def test_fr20_gets_twelve_arguments(self):
        with FakeController(software_version="v3.8.1.1") as fake:
            d = _driver(fake)
            d.move_l(pose=self.POSE, joints=self.JOINTS, tool=1, user=2,
                     vel=20.0)
            args = _last_movel(fake)
        assert len(args) == 12
        assert list(args[0]) == self.JOINTS and list(args[1]) == self.POSE
        # tool, user, vel, acc, ovl, blendR, exaxis, search, flag, offset
        assert args[2:8] == (1, 2, 20.0, 0.0, 100.0, 0.0)
        assert list(args[8]) == [0.0] * 4 and args[9:11] == (0, 0)
        assert list(args[11]) == [0.0] * 6

    def test_3_8_4_gets_thirteen_with_blend_mode(self):
        with FakeController(software_version="V3.8.4") as fake:
            d = _driver(fake)
            d.move_l(pose=self.POSE, joints=self.JOINTS)
            args = _last_movel(fake)
        assert len(args) == 13 and args[8] == 0 and list(args[9]) == [0.0] * 4

    def test_unlisted_firmware_refuses_movel_and_sends_nothing(self):
        with FakeController(software_version="V4.3.0") as fake:
            d = _driver(fake)
            with pytest.raises(RobotError, match="not in FWS's firmware"):
                d.move_l(pose=self.POSE, joints=self.JOINTS)
            assert not any(n == "MoveL" for n, _ in fake.calls)
            # A call that has never changed shape still goes.
            with contextlib.suppress(RobotError):   # not enabled: error 14
                d.jog(1, True, 1.0, 5.0)
            assert any(n == "StartJOG" for n, _ in fake.calls)

    def test_the_operator_can_accept_the_newest_known_shape(self):
        with FakeController(software_version="V4.3.0") as fake:
            d = _driver(fake, trust_unlisted_firmware=True)
            d.move_l(pose=self.POSE, joints=self.JOINTS)
            assert len(_last_movel(fake)[0]) == 33

    def test_an_unreadable_version_is_not_assumed(self):
        with FakeController(software_version="custom build") as fake:
            d = _driver(fake)
            with pytest.raises(RobotError, match="an unread version"):
                d.move_l(pose=self.POSE, joints=self.JOINTS)
            assert not any(n == "MoveL" for n, _ in fake.calls)

    def test_a_stop_goes_out_whatever_the_firmware(self):
        for version in ("V4.3.0", "custom build", "v3.8.1.1"):
            with FakeController(software_version=version) as fake:
                d = _driver(fake)
                d.stop_motion()
                d.stop()
                sent = [n for n, _ in fake.calls]
                assert "StopMotion" in sent, version
                # A stop does not wait for the version to be read first.
                assert "GetSoftwareVersion" not in sent, version

    def test_an_unreachable_controller_says_so(self):
        from fws.driver import TransportError
        d = RobotDriver("127.0.0.1", timeout=0.3, port=1)
        with pytest.raises(TransportError):
            d.move_l(pose=self.POSE, joints=self.JOINTS)

    def test_the_version_is_read_again_on_request(self, fake):
        d = _driver(fake)
        assert d.detect_firmware() == FR5
        fake.software_version = "v3.8.1.1"       # as after a reflash
        assert d.detect_firmware() == FR5        # remembered
        assert d.detect_firmware(force=True) == FR20


def _client(fake):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
    }))
    return TestClient(app_mod.app)


class TestTheFirmwareReport:
    URL = "/api/v1/system/firmware"

    def test_fr5(self, fake):
        with _client(fake) as c:
            app_mod.capabilities.probe()
            d = c.get(self.URL).json()
        assert d["software"] == "v3.8.5.1" and d["level"] == "verified"
        assert d["verified_on"] == "FR5" and d["release"] == "3.8.5"
        assert d["refused_here"] == []
        movel = next(r for r in d["calls"] if r["method"] == "MoveL")
        assert movel["verdict"] == "fits" and "[33]" in movel["expected"]

    def test_a_403_controller_refuses_nothing_the_gateway_sends(self):
        with FakeController.for_release("V4.0.3") as fake, \
                _client(fake) as c:
            d = c.get(self.URL, params={"refresh": "true"}).json()
        assert d["level"] == "documented" and d["release"] == "4.0.3"
        assert d["refused_here"] == []
        assert d["table"]["newest"] == RELEASES[-1][0]

    def test_unlisted_firmware_names_what_it_will_not_send(self):
        with FakeController(software_version="V4.3.0") as fake, \
                _client(fake) as c:
            d = c.get(self.URL, params={"refresh": "true"}).json()
        assert d["level"] == "newer" and d["release"] is None
        assert "MoveL" in d["refused_here"]
        assert "StartJOG" not in d["refused_here"]
        assert "StopMotion" not in d["refused_here"]

    def test_capabilities_say_which_release_brought_a_call_in(self, fake):
        with _client(fake) as c:
            app_mod.capabilities.probe()
            d = c.get("/api/v1/capabilities").json()
        assert d["groups"]["frames"]["tool_by_id"]["since"] == "3.8.6"
        assert d["groups"]["io"]["digital_in"]["since"] is None
