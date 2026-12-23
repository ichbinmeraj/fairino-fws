"""Numbers inside list arguments go out in the type the controller takes.

The controller's command channel is typed. An FR20 on 3.9.8 refused
GetInverseKinRef and GetForwardKin whenever one whole number in a joint list
or a pose arrived as an integer: "fault -501: Value of type INT supplied
where type DOUBLE was expected" (23 Dec 2026), and the gateway answered 502.
JSON has one number type, and a browser writes 68.0 as 68, so a caller
cannot always choose.

FAIRINO's SDK says what it sends: `x = list(map(float, x))` before the call.
The command registry records such an argument as 'any'; the generated table
fws/protocol/wire_elements.py keeps the element type, and the invoker sends
the list in it.
"""
from __future__ import annotations

import pathlib
import xmlrpc.client

import pytest

from fws import invoke as policy
from fws.protocol.commands import COMMANDS
from fws.protocol.wire_elements import DISAGREE, ELEMENTS, SOURCE

ROOT = pathlib.Path(__file__).resolve().parent.parent
POSE = [748.16, 784.54, 119.69, -88.49, 44.53, -89.34]
WHOLE = [68, -134, -118, -105, -22, 42]


def _sent(name: str, args: list) -> list:
    return policy.coerce_args(policy.lookup(name), args)


def _all_doubles(values) -> bool:
    return all(type(v) is float for v in values)


class TestListsOfDoubles:
    def test_whole_numbers_in_a_joint_list_go_out_as_doubles(self):
        """The call the FR20 refused: the pose in decimals, the seed in whole
        numbers."""
        kind, pose, seed = _sent("GetInverseKinRef", [0, POSE, WHOLE])
        assert kind == 0 and type(kind) is int
        assert _all_doubles(pose) and pose == POSE
        assert _all_doubles(seed) and seed == [float(v) for v in WHOLE]

    @pytest.mark.parametrize("name,args,index", [
        ("GetForwardKin", [WHOLE], 0),
        ("GetInverseKin", [0, [700, 0, 300, 180, 0, 0], -1], 1),
        ("GetInverseKinHasSolution", [0, [700, 0, 300, 180, 0, 0], WHOLE], 2),
        ("SetToolCoord", [1, [0, 0, 128, 0, 0, 0], 0, 0, 0, 0], 1),
        ("MoveCart", [[700, 0, 300, 180, 0, 0], 1, 0, 10.0, 10.0, 100.0,
                      -1.0, -1], 0),
    ])
    def test_every_list_the_sdk_sends_as_doubles(self, name, args, index):
        assert _all_doubles(_sent(name, args)[index])

    def test_a_mixed_list_comes_out_all_doubles(self):
        (joints,) = _sent("GetForwardKin", [[0, -90.5, 90, -90, -90.0, 0]])
        assert _all_doubles(joints)
        assert joints == [0.0, -90.5, 90.0, -90.0, -90.0, 0.0]

    def test_numbers_written_as_text_are_read_like_a_single_double(self):
        """One rule for a number, alone or in a list: the invoker has always
        read "68" for a double argument."""
        (joints,) = _sent("GetForwardKin", [["0", " -90 ", 90, -90, -90, 0]])
        assert joints == [0.0, -90.0, 90.0, -90.0, -90.0, 0.0]
        assert _all_doubles(joints)

    @pytest.mark.parametrize("bad,word", [
        (True, "bool"), ("ninety", "str"),
    ])
    def test_what_is_not_a_number_is_refused_by_element(self, bad, word):
        with pytest.raises(policy.Refusal) as e:
            _sent("GetForwardKin", [[0, -90, bad, -90, -90, 0]])
        assert e.value.status == 422
        detail = str(e.value.detail)
        assert "GetForwardKin argument 0 (joint_pos)" in detail
        assert "element 2" in detail and word in detail

    @pytest.mark.parametrize("bad", [None, [1, 2], {"x": 1}])
    def test_a_list_stays_flat(self, bad):
        with pytest.raises(policy.Refusal) as e:
            _sent("GetForwardKin", [[0, -90, bad, -90, -90, 0]])
        assert e.value.status == 422

    @pytest.mark.parametrize("bad", [5, 5.0, "0,-90,90,-90,-90,0"])
    def test_one_value_where_a_list_belongs_is_refused(self, bad):
        with pytest.raises(policy.Refusal) as e:
            _sent("GetForwardKin", [bad])
        assert e.value.status == 422
        assert "a list of numbers" in str(e.value.detail)


class TestListsOfIntegers:
    def test_an_integer_list_goes_out_as_integers(self):
        """FT_Guard's axis selection is integers in the SDK, its forces and
        thresholds doubles."""
        sent = _sent("FT_Guard", [0, 1, [0, 0, 1.0, 0, 0, 0],
                                  [0, 0, 10, 0, 0, 0],
                                  [0, 0, 5, 0, 0, 0], [0, 0, 5, 0, 0, 0]])
        assert sent[2] == [0, 0, 1, 0, 0, 0]
        assert all(type(v) is int for v in sent[2])
        assert all(_all_doubles(sent[i]) for i in (3, 4, 5))

    def test_a_fraction_in_an_integer_list_is_refused(self):
        with pytest.raises(policy.Refusal) as e:
            _sent("FT_Guard", [0, 1, [0, 0, 0.5, 0, 0, 0], [0.0] * 6,
                               [0.0] * 6, [0.0] * 6])
        assert e.value.status == 422
        detail = str(e.value.detail)
        assert "FT_Guard argument 2 (select)" in detail
        assert "element 2" in detail and "0.5" in detail


class TestSingleElementsOfAList:
    def test_a_value_the_sdk_takes_out_of_a_double_list_is_a_double(self):
        """The SDK sends pos[0], pos[1], pos[2] after pos = list(map(float,
        pos)): three doubles, one argument each."""
        sent = _sent("SetFocusPosition", [10, 20, 30])
        assert sent == [10.0, 20.0, 30.0] and _all_doubles(sent)

    def test_a_list_there_is_refused(self):
        with pytest.raises(policy.Refusal) as e:
            _sent("SetFocusPosition", [[10, 20, 30], 0, 0])
        assert e.value.status == 422


class TestWhatTheSdkDoesNotState:
    def test_a_list_the_sdk_builds_element_by_element_goes_out_as_written(
            self):
        """MoveL's one list mixes integers and doubles by position, and its
        length differs by robot software. It is not typed here: the caller's
        numbers go out as they were written."""
        values = [1, 2.5, 3, 4.0]
        (sent,) = _sent("MoveL", [values])
        assert sent == values
        assert [type(v) for v in sent] == [int, float, int, float]

    def test_an_argument_sdk_releases_disagree_on_goes_out_as_written(self):
        """FieldBusSlaveWriteAO's values are integers in the SDKs up to
        robot software 3.9.6 and doubles from 3.9.7."""
        assert ("FieldBusSlaveWriteAO", "status") in {d[:2] for d in DISAGREE}
        sent = _sent("FieldBusSlaveWriteAO", [0, 2, [1, 2.5]])
        assert [type(v) for v in sent[2]] == [int, float]

    def test_a_declared_type_is_never_overridden(self):
        """The table only speaks where the registry says 'any' or 'list'."""
        for name, specs in ELEMENTS.items():
            for spec, declared in zip(specs, COMMANDS[name].wire_types,
                                      strict=True):
                assert not spec or declared in ("any", "list"), name


class TestTheGeneratedTable:
    def test_it_lines_up_with_the_registry(self):
        allowed = {"", "float", "int", "[float]", "[int]"}
        for name, specs in ELEMENTS.items():
            cmd = COMMANDS[name]
            assert cmd.kind == "simple", name
            assert len(specs) == cmd.arity, name
            assert set(specs) <= allowed and any(specs), name

    def test_the_calls_that_matter_here(self):
        assert ELEMENTS["GetInverseKinRef"] == ("", "[float]", "[float]")
        assert ELEMENTS["GetForwardKin"] == ("[float]",)
        assert ELEMENTS["FT_Guard"] == (
            "", "", "[int]", "[float]", "[float]", "[float]")
        assert ELEMENTS["SetFocusPosition"] == ("float", "float", "float")

    def test_it_was_read_from_the_registrys_own_sdk_release(self):
        """The same file, by its hash, as the registry's header names."""
        robot, sdk, digest = SOURCE
        header = (ROOT / "fws" / "protocol" / "commands.py").read_text(
            encoding="utf-8")[:1200]
        assert digest in header
        assert (robot, sdk) == ("3.9.8", "2.2.8")

    def test_only_names_and_types_are_recorded(self):
        text = (ROOT / "fws" / "protocol" / "wire_elements.py").read_text(
            encoding="utf-8")
        assert "def " not in text and "self.robot" not in text

    def test_the_catalogue_says_what_each_argument_is_sent_as(self):
        entry = policy.describe("GetInverseKinRef")
        assert entry["wire_elements"] == ["", "[float]", "[float]"]
        assert policy.describe("MoveL")["wire_elements"] == [""]


class TestTheSimulatorRefusesWhatTheArmRefused:
    """The fake controller answers these two calls as the FR20 did, so that
    a gateway which sends integers again fails here and not first on an arm.

    Measured on an FR20 on 3.9.8, 23 Dec 2026, four calls: GetInverseKinRef
    with six whole reference joints, with one whole number in the reference,
    and with one in the pose; GetForwardKin with six whole joints. Each was
    answered with fault -501. The leading 0 of GetInverseKinRef is an
    integer argument and was accepted as one in every call."""

    READY = (0.0, -90.0, 90.0, -90.0, -90.0, 0.0)
    FAULT = "Value of type INT supplied where type DOUBLE was expected."

    @staticmethod
    def _rpc(fake):
        return xmlrpc.client.ServerProxy(
            f"http://{fake.host}:{fake.rpc_port}/RPC2")

    def _pose(self, rpc) -> list:
        return rpc.GetForwardKin(list(self.READY))[1:7]

    def test_whole_reference_joints_are_a_type_fault(self, fake):
        with self._rpc(fake) as rpc:
            pose = self._pose(rpc)
            with pytest.raises(xmlrpc.client.Fault) as e:
                rpc.GetInverseKinRef(0, pose, [0, -90, 90, -90, -90, 0])
        assert (e.value.faultCode, e.value.faultString) == (-501, self.FAULT)

    def test_one_whole_number_in_the_reference_is_enough(self, fake):
        with self._rpc(fake) as rpc:
            pose = self._pose(rpc)
            with pytest.raises(xmlrpc.client.Fault) as e:
                rpc.GetInverseKinRef(0, pose,
                                     [0.0, -90.0, 90, -90.0, -90.0, 0.0])
        assert (e.value.faultCode, e.value.faultString) == (-501, self.FAULT)

    def test_one_whole_number_in_the_pose_is_enough(self, fake):
        with self._rpc(fake) as rpc:
            pose = self._pose(rpc)
            with pytest.raises(xmlrpc.client.Fault) as e:
                rpc.GetInverseKinRef(0, [*pose[:5], 90], list(self.READY))
        assert (e.value.faultCode, e.value.faultString) == (-501, self.FAULT)

    def test_whole_joints_for_the_forward_calculation_are_the_same_fault(
            self, fake):
        with self._rpc(fake) as rpc, \
                pytest.raises(xmlrpc.client.Fault) as e:
            rpc.GetForwardKin([0, -90, 90, -90, -90, 0])
        assert (e.value.faultCode, e.value.faultString) == (-501, self.FAULT)

    def test_doubles_are_solved_as_before(self, fake):
        with self._rpc(fake) as rpc:
            pose = self._pose(rpc)
            code, *joints = rpc.GetInverseKinRef(0, pose, list(self.READY))
        assert code == 0
        assert joints == pytest.approx(list(self.READY), abs=0.01)


class TestNumbersThatCannotBeSent:
    """XML-RPC has no "not a number" and no infinity, and its integer is 32
    bits. JSON as most libraries write it has NaN and Infinity, text can
    spell them, and 1e999 reads as infinity. None of it is sent: nobody
    knows what a controller makes of <double>nan</double> in a move."""

    NAN, INF = float("nan"), float("inf")
    READY = (0.0, -90.0, 90.0, -90.0, -90.0, 0.0)

    def _joints(self, bad) -> list:
        return [bad, *self.READY[1:]]

    @pytest.mark.parametrize("bad", [
        float("nan"), float("inf"), float("-inf"),
        "nan", "NaN", "inf", "-inf", "Infinity", "1e999", " nan ",
    ])
    def test_in_a_list_of_doubles(self, bad):
        with pytest.raises(policy.Refusal) as e:
            _sent("GetForwardKin", [self._joints(bad)])
        assert e.value.status == 422
        assert "GetForwardKin argument 0 (joint_pos), element 0" in e.value.detail
        assert "not a finite number" in e.value.detail

    def test_it_names_the_element(self):
        joints = [*self.READY[:4], self.INF, 0.0]
        with pytest.raises(policy.Refusal) as e:
            _sent("GetInverseKinRef", [0, POSE, joints])
        assert "argument 2 (joint_pos_ref), element 4" in e.value.detail

    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), "nan", "1e999"])
    def test_as_a_single_double(self, bad):
        assert policy.lookup("SetForceSensorPayload").wire_types == ("float",)
        with pytest.raises(policy.Refusal) as e:
            _sent("SetForceSensorPayload", [bad])
        assert e.value.status == 422
        assert "SetForceSensorPayload argument 0 (weight)" in e.value.detail
        assert "not a finite number" in e.value.detail

    @pytest.mark.parametrize("bad", [float("nan"), float("-inf")])
    def test_as_one_value_out_of_a_double_list(self, bad):
        assert ELEMENTS["ExtAxisActiveECoordSys"][3] == "float"
        with pytest.raises(policy.Refusal) as e:
            _sent("ExtAxisActiveECoordSys",
                  [1, 1, 0.0, bad, 0.0, 0.0, 0.0, 0.0, 0])
        assert "ExtAxisActiveECoordSys argument 3 (coord[1])" in e.value.detail
        assert "not a finite number" in e.value.detail

    @pytest.mark.parametrize("bad", [float("nan"), float("inf")])
    def test_in_a_list_that_goes_out_as_written(self, bad):
        """No type is known for this list, so nothing is converted, but what
        cannot be sent is still not sent."""
        assert policy.lookup("SetAdmittanceParams").wire_types == ("list",)
        assert "SetAdmittanceParams" not in ELEMENTS
        with pytest.raises(policy.Refusal) as e:
            _sent("SetAdmittanceParams", [[1.5, bad, 2.5]])
        assert e.value.status == 422
        assert "SetAdmittanceParams argument 0" in e.value.detail
        assert "element 1" in e.value.detail
        assert "not a finite number" in e.value.detail

    @pytest.mark.parametrize("big", [2 ** 31, -2 ** 31 - 1, 10 ** 20, 1e20,
                                     "4294967296"])
    def test_an_integer_beyond_32_bits(self, big):
        """The client library refuses it with an OverflowError, and the
        gateway used to answer 500."""
        with pytest.raises(policy.Refusal) as e:
            _sent("GetInverseKinRef", [big, POSE, list(self.READY)])
        assert e.value.status == 422
        assert "GetInverseKinRef argument 0 (type)" in e.value.detail
        assert "32-bit" in e.value.detail

    def test_an_integer_beyond_32_bits_in_an_integer_list(self):
        assert ELEMENTS["FT_Control"][2] == "[int]"
        with pytest.raises(policy.Refusal) as e:
            _sent("FT_Control",
                  [1, 1, [0, 0, 1, 0, 0, 2 ** 31], [0.0] * 6, [0.0] * 6,
                   0, 0, 100.0, 5.0, 0.0, 0, 0, [0.0] * 8, 0])
        assert "FT_Control argument 2 (select), element 5" in e.value.detail
        assert "32-bit" in e.value.detail

    def test_an_integer_beyond_32_bits_in_a_list_as_written(self):
        with pytest.raises(policy.Refusal) as e:
            _sent("SetAdmittanceParams", [[1, 2 ** 31]])
        assert "SetAdmittanceParams argument 0" in e.value.detail
        assert "element 1" in e.value.detail and "32-bit" in e.value.detail

    @pytest.mark.parametrize("bad,word", [
        (float("nan"), "not a finite number"), (2 ** 31, "32-bit"),
    ])
    def test_in_a_call_whose_arguments_were_measured(self, bad, word):
        """A recovered RPC has no argument names in the registry, and takes
        its arguments as written. The same refusal, without a name."""
        assert policy.lookup("GetJointTorques").wire_args == ()
        assert _sent("GetJointTorques", [1]) == [1]
        with pytest.raises(policy.Refusal) as e:
            _sent("GetJointTorques", [bad])
        assert e.value.status == 422
        assert "GetJointTorques argument 0:" in e.value.detail
        assert word in e.value.detail

    def test_the_largest_numbers_that_can_be_sent_still_are(self):
        kind, pose, seed = _sent("GetInverseKinRef",
                                 [2 ** 31 - 1, [1e308] * 6, [-1e308] * 6])
        assert kind == 2 ** 31 - 1
        assert pose == [1e308] * 6 and seed == [-1e308] * 6
