"""Below every route: the driver does not write what XML-RPC cannot carry.

XML-RPC's <double> has no "not a number" and no infinity, and its <int> is
32 bits. Python's client library writes nan and inf all the same, as
<double>nan</double>. What a controller makes of that in a move is not
known, and a move is no way to find out, so the driver refuses before
anything is sent. This is a rule of the protocol and not one of the guards:
full access does not lift it. The stop path is not checked.
"""
from __future__ import annotations

import pytest

from fws import access
from fws.driver import ControllerFault, RobotError, TransportError, Unsendable

NAN, INF = float("nan"), float("inf")
READY = [0.0, -90.0, 90.0, -90.0, -90.0, 0.0]


@pytest.fixture
def asked(fake, monkeypatch):
    """Every command the simulator is asked for, known to it or not."""
    names: list[str] = []
    inner = fake._rpc._dispatch

    def dispatch(method, params):
        names.append(method)
        return inner(method, params)

    monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)
    return names


class TestTheDriverDoesNotSendIt:
    @pytest.mark.parametrize("bad", [NAN, INF, -INF])
    def test_a_number_that_is_not_finite(self, driver, asked, bad):
        with pytest.raises(Unsendable) as e:
            driver._call("GetForwardKin", [bad, *READY[1:]])
        assert asked == []
        text = str(e.value)
        assert text.startswith("GetForwardKin: not sent")
        assert "argument 0, element 0" in text
        assert "not a finite number" in text

    def test_in_a_command_that_moves_nothing_at_all_is_asked(self, driver,
                                                             asked):
        """Not the move, and not the software version the driver reads
        before a move either."""
        with pytest.raises(Unsendable) as e:
            driver._call("MoveCart", [700.0, 0.0, NAN, 180.0, 0.0, 0.0],
                         1, 0, 10.0, 10.0, 100.0, -1.0, -1)
        assert asked == []
        assert "argument 0, element 2" in str(e.value)

    def test_a_single_number(self, driver, asked):
        with pytest.raises(Unsendable) as e:
            driver._call("SetForceSensorPayload", INF)
        assert asked == []
        assert "argument 0:" in str(e.value)
        assert "element" not in str(e.value)

    @pytest.mark.parametrize("big", [2 ** 31, -2 ** 31 - 1])
    def test_an_integer_beyond_32_bits(self, driver, asked, big):
        """The client library raises OverflowError for it, which no route
        expects."""
        with pytest.raises(Unsendable) as e:
            driver._call("GetInverseKinRef", big, READY, READY)
        assert asked == []
        assert "argument 0:" in str(e.value) and "32-bit" in str(e.value)

    def test_every_route_already_handles_it(self):
        """A RobotError, and neither of the two kinds that say something
        about the controller or the link."""
        assert issubclass(Unsendable, RobotError)
        assert not issubclass(Unsendable, (ControllerFault, TransportError))

    def test_it_says_nothing_about_the_link(self, driver, asked):
        """Refusing here is not a failed call: the controller is not treated
        as unreachable afterwards."""
        for _ in range(12):
            with pytest.raises(Unsendable):
                driver._call("GetForwardKin", [NAN] * 6)
        assert driver._call("GetForwardKin", READY)[0] == 0
        assert asked == ["GetForwardKin"]

    def test_full_access_does_not_lift_it(self, driver, asked):
        """Full access lifts the guards on what may be done. It does not
        make XML-RPC able to say this."""
        access.set_full_access(True)
        try:
            with pytest.raises(Unsendable):
                driver._call("GetForwardKin", [NAN, *READY[1:]])
            with pytest.raises(Unsendable):
                driver._call("GetInverseKinRef", 2 ** 31, READY, READY)
        finally:
            access.set_full_access(False)
        assert asked == []

    def test_the_largest_numbers_go_out(self, driver, asked):
        assert driver._call("GetForwardKin", [1e308] * 6)[0] == 0
        assert driver._call("GetInverseKinRef", 2 ** 31 - 1, READY, READY)
        assert asked == ["GetForwardKin", "GetInverseKinRef"]


class TestAStopIsNeverHeldBack:
    def test_the_stop_path_is_not_checked(self, driver, asked):
        """A stop's arguments are the gateway's own. Whatever they are, the
        stop goes out: a stop that is refused is the worse mistake."""
        with pytest.raises(ControllerFault):
            driver._call("StopMotion", NAN, priority=True)
        assert asked == ["StopMotion"]
