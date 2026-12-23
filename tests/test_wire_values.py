"""What is never put on the wire.

XML-RPC has no "not a number" and no infinity, and its integer is 32 bits.
Python's client library writes nan and inf all the same, as
<double>nan</double>, and nobody knows what a controller makes of that.
"""
from __future__ import annotations

import math
import xmlrpc.client

import pytest

from fws.protocol.wire_values import INT_MAX, INT_MIN, unsendable

NAN, INF = float("nan"), float("inf")


class TestWhatCanGo:
    @pytest.mark.parametrize("value", [
        0.0, -90.5, 1e308, -1e308, 5e-324,
        0, 1, -1, INT_MAX, INT_MIN,
        True, False, "", "nan", "text", None,
        [], [0.0, 1, "two", True, None],
        [[1.5, 2.5], [3, 4]],
        (1.5, [2.5, (3.5,)]),
        {"a": 1.5, "b": [2, 3.5]},
    ])
    def test_ordinary_values(self, value):
        assert unsendable(value) is None

    def test_the_limits_are_the_client_librarys(self):
        """Not chosen here: one past either end is what the library itself
        refuses, with an OverflowError."""
        xmlrpc.client.dumps((INT_MAX, INT_MIN), "X")
        for beyond in (INT_MAX + 1, INT_MIN - 1):
            with pytest.raises(OverflowError):
                xmlrpc.client.dumps((beyond,), "X")


class TestWhatCannot:
    @pytest.mark.parametrize("value", [NAN, INF, -INF])
    def test_a_number_that_is_not_finite(self, value):
        where, why = unsendable(value)
        assert where == ()
        assert "not a finite number" in why

    def test_the_library_would_have_written_it(self):
        """Why the check exists at all."""
        text = xmlrpc.client.dumps(([NAN, INF],), "X")
        assert "<double>nan</double>" in text and "<double>inf</double>" in text

    @pytest.mark.parametrize("value", [INT_MAX + 1, INT_MIN - 1, 10 ** 20])
    def test_an_integer_beyond_32_bits(self, value):
        where, why = unsendable(value)
        assert where == ()
        assert "32-bit" in why and str(value) in why

    def test_it_says_where(self):
        assert unsendable([0.0, 1.5, NAN])[0] == (2,)
        assert unsendable((0, [1.5, 2.5], [3.5, [4.5, INF]]))[0] == (2, 1, 1)
        assert unsendable([{"a": 1.5, "b": [2, -INF]}])[0] == (0, "b", 1)

    def test_it_names_the_first_one(self):
        where, why = unsendable([1.5, INT_MAX + 1, NAN])
        assert where == (1,) and "32-bit" in why

    def test_a_boolean_is_not_an_integer_out_of_range(self):
        assert unsendable([True, False]) is None

    def test_the_reason_shows_the_value(self):
        assert "nan" in unsendable(NAN)[1]
        assert "-inf" in unsendable(-INF)[1]
        assert not math.isfinite(INF)
