import io
import urllib.error

import pytest
from fairino_fws_bridge import stream


def _http(code, body=b""):
    return urllib.error.HTTPError("http://x", code, "x", {}, io.BytesIO(body))


NO_MODEL = (b'{"detail": {"message": "no kinematic model for FR10 yet. The '
            b'gateway fits one from the controller\'s own GetForwardKin at '
            b'startup.", "fit": null}}')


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


def test_404_is_waited_out():
    """FWS answers 404 while it holds no checked chain for the arm; it
    fits one a few seconds after its own start."""
    out, calls, clock = _wait([_http(404), _http(404), "<robot/>"])
    assert out == "<robot/>" and len(calls) == 3 and clock.t == 2.0


def test_404_for_too_long_fails_with_fws_own_reason():
    with pytest.raises(stream.ModelNotReady) as e:
        _wait([_http(404, NO_MODEL)])
    assert "no model for this arm yet" in str(e.value)
    assert "FWS says: no kinematic model for FR10 yet" in str(e.value)


def test_404_without_a_readable_body_still_fails_clearly():
    with pytest.raises(stream.ModelNotReady) as e:
        _wait([_http(404, b"<html>")])
    assert "no model for this arm yet" in str(e.value)


def test_the_wait_is_about_20_seconds():
    clock, n = Clock(), []

    def fetch(*a):
        n.append(1)
        raise _http(404)
    with pytest.raises(stream.ModelNotReady):
        stream.fetch_urdf_when_ready("http://x", fetch=fetch,
                                     sleep=clock.sleep, clock=clock.now)
    assert 20.0 <= clock.t <= 21.0


@pytest.mark.parametrize("err", [_http(409), _http(500),
                                 urllib.error.URLError("refused")])
def test_other_failures_are_not_waited_on(err):
    with pytest.raises(type(err)):
        _wait([err])
