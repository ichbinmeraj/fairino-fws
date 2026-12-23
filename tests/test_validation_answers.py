"""A body the gateway refuses is answered 422, whatever number it holds.

FastAPI's answer to a body that fails validation quotes the offending input,
and NaN and the infinities cannot be written as JSON. So that answer failed
while it was being written, and the caller got a 500 with no reason. Nothing
was sent to the controller either way; what was missing was the answer.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.driver import Unsendable

JSON = {"content-type": "application/json"}


@pytest.fixture
def client(fake):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
    }))
    with TestClient(app_mod.app) as c:
        yield c


def _jog(client, step: str):
    app_mod.control._leases.clear()
    token = client.post("/api/v1/control",
                        json={"client_id": "jogger"}).json()["token"]
    return client.post(
        "/api/v1/motion/jog",
        content=('{"joint": 1, "direction": 1, "step": ' + step
                 + ', "vel": 10}'),
        headers={**JSON, "X-FWS-Control-Token": token})


class TestTheAnswerCanBeWritten:
    @pytest.mark.parametrize("step,shown", [
        ("NaN", "nan"), ("Infinity", "inf"), ("-Infinity", "-inf"),
        ("1e999", "inf"),
    ])
    def test_a_step_that_is_not_finite_is_a_422(self, client, step, shown):
        r = _jog(client, step)
        assert r.status_code == 422, r.text
        (error,) = r.json()["detail"]
        assert error["loc"] == ["body", "step"]
        assert error["input"] == shown, (
            "the number is quoted as text, since JSON has no way to write it")

    def test_the_answer_is_plain_json(self, client):
        """No NaN token in it: a strict parser reads it."""
        r = _jog(client, "NaN")
        json.loads(r.text, parse_constant=lambda token: pytest.fail(token))

    def test_an_ordinary_refusal_reads_as_it_always_did(self, client):
        r = _jog(client, "-1")
        assert r.status_code == 422
        (error,) = r.json()["detail"]
        assert error["loc"] == ["body", "step"]
        assert error["type"] == "greater_than"
        assert error["input"] == -1

    def test_deep_inside_the_quoted_input(self, client):
        """A whole body that is the wrong shape is quoted whole."""
        r = client.post("/api/v1/motion/preview",
                        content='{"joints": [0, NaN]}', headers=JSON)
        assert r.status_code == 422, r.text
        assert "NaN" not in r.text


class TestWhatTheDriverRefused:
    def test_a_preview_of_joints_that_are_not_numbers(self, client, asked):
        """The joints of a preview are read where they come in, like the
        numbers of every other body: the answer is the usual list, with the
        number quoted as text, and the controller is asked nothing."""
        asked.clear()
        r = client.post("/api/v1/motion/preview",
                        content="[0.5, -90.5, NaN, -90.5, -90.5, 0.5]",
                        headers=JSON)
        assert r.status_code == 422, r.text
        (error,) = r.json()["detail"]
        assert error["loc"] == ["body", 2]
        assert error["type"] == "finite_number" and error["input"] == "nan"
        assert "GetForwardKin" not in asked

    def test_a_preview_of_joints_that_are_numbers_is_asked(self, client,
                                                           asked):
        asked.clear()
        r = client.post("/api/v1/motion/preview",
                        json=[0.5, -90.5, 90.5, -90.5, -90.5, 0.5])
        assert r.status_code == 200, r.text
        assert "GetForwardKin" in asked

    def test_one_that_escapes_a_route_is_a_422_too(self):
        handler = app_mod.app.exception_handlers[Unsendable]
        response = asyncio.run(handler(None, Unsendable(
            "X: not sent -- argument 0: nan is not a finite number.")))
        assert response.status_code == 422
        assert json.loads(response.body) == {
            "detail": "X: not sent -- argument 0: nan is not a finite number."}
