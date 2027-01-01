"""The push of a sanding job, where another program keeps the value.

The gateway passes an offer to the console and a change back to the owner.
What is held: it keeps no value of its own, an offer and a change lapse by
themselves, a change is in force only when the owner says so, and the
controller is not asked anything.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from fws import app as app_mod
from fws import config as config_mod
from fws.push_setting import CHANGE_LIFE_S, PushOffer, PushRefused, PushSetting

URL = "/api/v1/sanding/push-setting"
TOP = {"id": "top", "label": "Top", "min": 8, "max": 18, "step": 1,
       "default": 15, "value": 15}
SIDES = {**TOP, "id": "sides", "label": "Sides", "min": 3, "max": 6,
         "default": 5, "value": 5}


def _offer(**more):
    return {"owner": "job page", "parts": [TOP, SIDES], **more}


class Clock:
    t = 100.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def setting(clock):
    return PushSetting(clock)


@pytest.fixture
def client(fake, tmp_path):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "server.data_dir": str(tmp_path)}))
    with TestClient(app_mod.app) as c:
        app_mod.control._leases.clear()
        yield c
        app_mod.control._leases.clear()


class TestTheOffer:
    def test_there_is_none_at_first(self, setting):
        assert setting.view() == {
            "offer": None, "change": None, "answer": None}

    def test_it_lapses_unless_it_is_renewed(self, setting, clock):
        setting.offer(PushOffer(**_offer(ttl_s=10)))
        clock.t += 9
        assert setting.view()["offer"]["parts"][0]["value"] == 15
        setting.offer(PushOffer(**_offer(ttl_s=10)))
        clock.t += 9
        assert setting.view()["offer"] is not None
        clock.t += 1
        assert setting.view()["offer"] is None

    @pytest.mark.parametrize("bad", [
        {"value": 19}, {"value": 15.5}, {"default": 7}, {"min": 0},
        {"step": 0}, {"id": "Top!"}, {"label": ""}, {"label": "a\nb"},
        {"value": float("nan")},
    ], ids=str)
    def test_values_that_do_not_fit_together_are_refused(self, bad):
        with pytest.raises(ValidationError):
            PushOffer(**_offer(parts=[{**TOP, **bad}]))

    def test_a_part_is_offered_once(self):
        with pytest.raises(ValidationError, match="twice"):
            PushOffer(**_offer(parts=[TOP, TOP]))


class TestAChange:
    def test_it_waits_for_the_owner_and_changes_nothing_itself(self, setting):
        setting.offer(PushOffer(**_offer()))
        change = setting.ask({"top": 12}, "line-3")
        assert setting.view()["offer"]["parts"][0]["value"] == 15
        # Until it is answered it comes again.
        assert setting.offer(PushOffer(**_offer())) == change
        assert setting.offer(PushOffer(**_offer())) == change
        answer = {"id": change["id"], "taken": True, "message": None}
        parts = [{**TOP, "value": 12}, SIDES]
        assert setting.offer(
            PushOffer(**_offer(parts=parts, answer=answer))) is None
        view = setting.view()
        assert view["offer"]["parts"][0]["value"] == 12
        assert (view["change"], view["answer"]) == (None, answer)

    def test_an_answer_to_another_change_does_not_count(self, setting):
        setting.offer(PushOffer(**_offer()))
        change = setting.ask({"top": 12}, "x")
        other = {"id": "000000000000", "taken": True}
        assert setting.offer(PushOffer(**_offer(answer=other))) == change

    def test_nobody_fetched_it_so_it_never_comes_into_force(
            self, setting, clock):
        setting.offer(PushOffer(**_offer(ttl_s=60)))
        change = setting.ask({"top": 12}, "x")
        clock.t += CHANGE_LIFE_S
        assert setting.offer(PushOffer(**_offer())) is None
        answer = setting.view()["answer"]
        assert answer["id"] == change["id"] and answer["taken"] is False

    @pytest.mark.parametrize("values, status", [
        ({"top": 19}, 422), ({"top": 12.5}, 422), ({"edge": 8}, 422)])
    def test_values_the_owner_does_not_offer(self, setting, values, status):
        setting.offer(PushOffer(**_offer()))
        with pytest.raises(PushRefused) as e:
            setting.ask(values, "x")
        assert e.value.status == status

    def test_none_without_an_offer_while_locked_or_beside_another(
            self, setting):
        with pytest.raises(PushRefused, match="No program"):
            setting.ask({"top": 12}, "x")
        setting.offer(PushOffer(**_offer(locked="A run is going on.")))
        with pytest.raises(PushRefused, match="A run is going on"):
            setting.ask({"top": 12}, "x")
        setting.offer(PushOffer(**_offer()))
        setting.ask({"top": 12}, "x")
        with pytest.raises(PushRefused, match="still on its way"):
            setting.ask({"top": 13}, "x")


class TestTheRoutes:
    def test_there_and_back(self, client):
        assert client.get(URL).json()["offer"] is None
        r = client.post(f"{URL}/change", json={"values": {"top": 12}})
        assert r.status_code == 409, r.text
        assert client.put(URL, json=_offer()).json() == {"change": None}
        r = client.post(f"{URL}/change", json={"values": {"top": 40}})
        assert r.status_code == 422, r.text
        r = client.post(f"{URL}/change", json={"values": {"top": 12}})
        assert r.status_code == 200, r.text
        assert client.put(URL, json=_offer()).json()["change"] == r.json()

    def test_a_change_needs_control_and_an_offer_does_not(self, client):
        lease = client.post("/api/v1/control", json={
            "client_id": "someone", "domains": ["config"]})
        assert lease.status_code == 201, lease.text
        assert client.put(URL, json=_offer()).status_code == 200
        body = {"values": {"top": 12}}
        assert client.post(f"{URL}/change", json=body).status_code == 428
        r = client.post(f"{URL}/change", json=body, headers={
            "X-FWS-Control-Token": lease.json()["token"]})
        assert r.status_code == 200, r.text

    def test_the_controller_is_not_asked(self, client, monkeypatch):
        def no(*a, **k):
            raise AssertionError("the controller was asked")
        monkeypatch.setattr(app_mod.driver, "_call", no)
        client.put(URL, json=_offer())
        client.post(f"{URL}/change", json={"values": {"top": 12}})
        assert client.get(URL).json()["change"]["values"] == {"top": 12}
