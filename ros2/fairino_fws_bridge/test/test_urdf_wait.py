import io
import urllib.error

import pytest
from fairino_fws_bridge import stream


def _http(code):
    return urllib.error.HTTPError("http://x", code, "x", {}, io.BytesIO(b""))


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def _wait(answers, **kw):
    clock, calls = Clock(), []

    def fetch(*a):
        calls.append(a)
        r = answers[min(len(calls) - 1, len(answers) - 1)]
        if isinstance(r, Exception):
            raise r
        return r
    out = stream.fetch_urdf_when_ready(
        "http://x", None, "none", fetch=fetch, sleep=clock.sleep,
        clock=clock.now, **kw)
    return out, calls, clock


def test_409_is_waited_out():
    """FWS answers 409 for a few seconds while it fits an arm it has no
    chain for."""
    out, calls, clock = _wait([_http(409), _http(409), "<robot/>"])
    assert out == "<robot/>" and len(calls) == 3 and clock.t == 2.0


def test_409_for_too_long_says_fws_has_no_model_yet():
    with pytest.raises(stream.ModelNotReady) as e:
        _wait([_http(409)])
    assert "no model for this arm yet" in str(e.value)


def test_the_wait_is_about_20_seconds():
    clock, n = Clock(), []

    def fetch(*a):
        n.append(1)
        raise _http(409)
    with pytest.raises(stream.ModelNotReady):
        stream.fetch_urdf_when_ready("http://x", fetch=fetch,
                                     sleep=clock.sleep, clock=clock.now)
    assert 20.0 <= clock.t <= 21.0


@pytest.mark.parametrize("err", [_http(404), _http(500),
                                 urllib.error.URLError("refused")])
def test_other_failures_are_not_waited_on(err):
    with pytest.raises(type(err)):
        _wait([err])
