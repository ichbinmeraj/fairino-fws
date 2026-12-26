"""A body that is refused is answered with 422, whatever text is in it.

FastAPI's answer to a body that fails validation quotes the offending
input. A JSON body can spell half of a surrogate pair (`"\\ud800"`), and
Python reads that as a string UTF-8 cannot carry. So the answer failed
while it was being written, and the caller got a 500 with no reason: for
any route with a body, from one string in it.

The same was so for NaN and the infinities, which
tests/test_numbers_from_outside.py holds. This is the other kind of value
that can be read from JSON and not written back.

Found with the notice on the start of a program, whose text is refused
when it holds such a character (tests/test_a_notice_on_the_start.py).

Everything here runs on the simulator.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod

API = "/api/v1"
JSON = {"Content-Type": "application/json"}
#: Half of a surrogate pair, as a JSON body spells it.
HALF = "\\ud800"


@pytest.fixture
def client(fake, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
    }))
    with TestClient(app_mod.app) as c:
        yield c


def _quoted(answer) -> str:
    """Everything the answer quotes of what was sent, as one text."""
    return " ".join(str(e.get("input")) for e in answer.json()["detail"])


class TestTextThatCannotBeWrittenBack:
    def test_as_the_value_of_a_field_of_another_type(self, client):
        r = client.post(f"{API}/execution/run",
                        content=f'{{"confirm": "{HALF}"}}', headers=JSON)
        assert r.status_code == 422, r.text
        assert r.json()["detail"][0]["loc"] == ["body", "confirm"]

    def test_inside_a_text_that_is_refused(self, client):
        r = client.put(f"{API}/programs/one.lua/start-notice",
                       content=f'{{"text": "half {HALF} of one"}}',
                       headers=JSON)
        assert r.status_code == 422, r.text
        assert r.json()["detail"][0]["loc"] == ["body", "text"]

    def test_as_a_key_of_a_body_that_lacks_a_field(self, client):
        """The answer to a missing field quotes the whole body."""
        r = client.put(f"{API}/programs/one.lua/start-notice",
                       content=f'{{"{HALF}": 1}}', headers=JSON)
        assert r.status_code == 422, r.text

    def test_the_answer_says_which_character_it_was(self, client):
        """Escaped, as the body spelled it: whoever reads the answer can
        find it in what they sent."""
        r = client.post(f"{API}/execution/run",
                        content=f'{{"confirm": "x{HALF}y"}}', headers=JSON)
        assert "x\\ud800y" in _quoted(r)

    def test_text_that_can_be_written_is_quoted_as_it_came(self, client):
        r = client.post(f"{API}/execution/run",
                        content='{"confirm": "\\u00fcber \\u6ce8\\u610f"}',
                        headers=JSON)
        assert r.status_code == 422, r.text
        assert "\u00fcber \u6ce8\u610f" in _quoted(r)
