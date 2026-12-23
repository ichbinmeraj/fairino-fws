"""Reading FAIRINO's SDK for the type of a list argument.

tools/gen_wire_elements.py writes fws/protocol/wire_elements.py: for the
arguments the command registry types 'any' or 'list', what the SDK sends
(a list of doubles, a list of integers, or one element of such a list).
The SDK is read with `ast` and never imported; these tests give the reader
small sources written here, shaped like the SDK's methods.
"""
from __future__ import annotations

import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _generator():
    spec = importlib.util.spec_from_file_location(
        "gen_wire_elements", ROOT / "tools" / "gen_wire_elements.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Shaped like the SDK's methods; written for this test.
_SOURCE = '''
class RPC:
    def Solve(self, type, desc_pos, joint_pos_ref):
        type = int(type)
        desc_pos = list(map(float, desc_pos))
        joint_pos_ref = list(map(float, joint_pos_ref))
        return self.robot.Solve(type, desc_pos, joint_pos_ref)

    def Focus(self, pos, select):
        pos = list(map(float, pos))
        select = list(map(int, select))
        return self.robot.Focus(pos[0], pos[1], select, select[0])

    def Twice(self, a):
        a = list(map(int, a))
        a = list(map(float, a))
        return self.robot.Twice(a)

    def Plain(self, a, b):
        b = float(b)
        return self.robot.Plain(a, b, [a, b])

    def Other(self, desc_pos):
        return self.other.Solve(0, desc_pos, desc_pos)

    def Rebound(self, a):
        a = list(map(float, a))
        a = [a[0], 1]
        return self.robot.Rebound(a)

    def Late(self, a):
        error = self.robot.Late(a)
        a = list(map(float, a))
        return error

    def Maybe(self, a, flag):
        if flag:
            a = list(map(float, a))
        return self.robot.Maybe(a)

    def Branch(self, a, how=0):
        if how == 0:
            a = list(map(float, a))
            flag = True
            while flag:
                try:
                    error = self.robot.Branch(a, a[1])
                    flag = False
                except OSError:
                    flag = True
            return error
        return self.send_another_way(a)

    def Either(self, a, how=0):
        if how == 0:
            a = list(map(float, a))
            return self.robot.Either(a)
        return self.robot.Either(a)

    def Again(self, a):
        a = list(map(float, a))
        return self.robot.Again(a)

    def Again(self, a):
        return self.robot.Again(a)
'''


class TestReadingTheSdk:
    def test_a_list_coerced_whole_is_a_list_of_that_type(self):
        stated = _generator().stated(_SOURCE)
        assert stated[("Solve", "Solve", 1, "desc_pos")] == "[float]"
        assert stated[("Solve", "Solve", 2, "joint_pos_ref")] == "[float]"
        assert stated[("Focus", "Focus", 2, "select")] == "[int]"

    def test_one_element_of_such_a_list_is_one_value_of_that_type(self):
        stated = _generator().stated(_SOURCE)
        assert stated[("Focus", "Focus", 0, "pos[0]")] == "float"
        assert stated[("Focus", "Focus", 3, "select[0]")] == "int"

    def test_nothing_is_stated_where_the_sdk_does_not_coerce_a_list(self):
        stated = _generator().stated(_SOURCE)
        assert not [k for k in stated if k[0] in ("Twice", "Plain", "Other")]
        assert ("Solve", "Solve", 0, "type") not in stated

    def test_nothing_is_stated_unless_the_list_is_always_coerced(self):
        """Bound again to something else, coerced only after the call, or
        coerced only on one branch: the SDK does not say what goes out."""
        stated = _generator().stated(_SOURCE)
        assert not [k for k in stated if k[0] in ("Rebound", "Late", "Maybe")]

    def test_a_list_coerced_on_the_branch_that_sends_it_counts(self):
        """ServoJV's shape: the coercion and the wire call sit together on
        one branch, and the other branch does not use the command channel."""
        stated = _generator().stated(_SOURCE)
        assert stated[("Branch", "Branch", 0, "a")] == "[float]"
        assert stated[("Branch", "Branch", 1, "a[1]")] == "float"

    def test_the_same_call_sent_uncoerced_elsewhere_states_nothing(self):
        """On another branch, or in a second definition of the method (the
        later one is the one Python keeps)."""
        stated = _generator().stated(_SOURCE)
        assert not [k for k in stated if k[0] in ("Either", "Again")]

    def test_releases_that_disagree_leave_the_argument_out(self):
        gen = _generator()
        newer = _SOURCE.replace("select = list(map(int, select))",
                                "select = list(map(float, select))")
        kept, dropped = gen.agreed(
            base="2", stated={"1": gen.stated(_SOURCE),
                              "2": gen.stated(newer)})
        assert ("Focus", "Focus", 2, "select") not in kept
        assert kept[("Focus", "Focus", 0, "pos[0]")] == "float"
        assert dropped == {("Focus", "Focus", 2, "select"):
                           {"[int]": ["1"], "[float]": ["2"]},
                           ("Focus", "Focus", 3, "select[0]"):
                           {"int": ["1"], "float": ["2"]}}
