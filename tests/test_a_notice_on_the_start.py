"""A notice on the start of a program.

Seen at a cell with an FR20 (26 Dec 2026, gateway 0.1.0a25): a client had
loaded a program and given control back, so that the arm could be moved by
hand before the run, and meant to start the program itself after the
checks it makes last before a start. The program was started from the
console instead, and those checks were skipped. As far as the gateway knew
that was in order: the client had given control back, and nothing said
that it had plans for the loaded program.

A client can now leave a short text on a program, with a time after which
it lapses. While it stands, a start of that program through the gateway is
refused with the text, and goes ahead when it is sent again and names the
notice that was seen (`start_notice_seen`, the notice's `id`). `GET
/execution` shows it for the loaded program, so that a page can show it
before anyone presses Run.

It is a notice and no lock. Whoever has read it can start all the same, a
start from the pendant or the controller's own web interface never meets
it, and a restart of the gateway forgets it.

Everything here runs on the simulator.
"""
from __future__ import annotations

import re
import time

import pytest
from fastapi.testclient import TestClient

from fws import access
from fws import app as app_mod
from fws import config as config_mod
from fws.auth import KeyStore
from fws.client import FwsClient, LeaseLost, Refused, _refusal
from fws.start_notice import Notice, StartNotices, file_name, plain_line
from fws.testing import gateway

API = "/api/v1"
LUA = "-- a test program, no motion\nlocal x = 1\n"
TEXT = "The checks for this run are not on yet. Start it from the job page."


def _gateway(fake, tmp_path, **more):
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        **more,
    }))
    return TestClient(app_mod.app)


@pytest.fixture
def client(fake, tmp_path):
    with _gateway(fake, tmp_path) as c:
        app_mod.capabilities.probe()
        app_mod.control._leases.clear()
        for name in ("one.lua", "two.lua"):
            r = c.put(f"{API}/programs/{name}",
                      json={"content": LUA, "overwrite": True})
            assert r.status_code in (200, 201), r.text
        assert c.post(f"{API}/programs/one.lua/load").status_code == 200
        yield c
        app_mod.control._leases.clear()


@pytest.fixture
def keyed(fake, tmp_path):
    """A gateway that asks for an API key, and a client that sends the one
    named `line-3`."""
    keys = tmp_path / "keys"
    keys.write_text("a-key-for-this-test  line-3\n")
    data = tmp_path / "data"
    data.mkdir()
    try:
        with _gateway(fake, data, **{"auth.api_keys_file": str(keys)}) as c:
            c.headers["X-API-Key"] = "a-key-for-this-test"
            yield c
    finally:
        app_mod.keys = KeyStore(None)


@pytest.fixture
def open_client(fake, tmp_path):
    """A gateway started with `--full-access`, with one.lua loaded."""
    try:
        with _gateway(fake, tmp_path,
                      **{"features.full_access": True}) as c:
            app_mod.capabilities.probe()
            r = c.put(f"{API}/programs/one.lua",
                      json={"content": LUA, "overwrite": True})
            assert r.status_code in (200, 201), r.text
            assert c.post(f"{API}/programs/one.lua/load").status_code == 200
            yield c
    finally:
        access.set_full_access(False)


def _put(client, name="one.lua", text=TEXT, **more):
    return client.put(f"{API}/programs/{name}/start-notice",
                      json={"text": text, **more})


def _set(client, name="one.lua", text=TEXT, **more) -> dict:
    """Leave a notice, and be sure that it stands."""
    r = _put(client, name, text, **more)
    assert r.status_code == 200, r.text
    return r.json()


def _notice(client):
    return client.get(f"{API}/execution").json()["start_notice"]


def _left(audit) -> list[dict]:
    """The audit lines of notices that were left, the newest first."""
    return [row for row in audit.recent(50, "program.start_notice")
            if row["action"] == "program.start_notice"]


def _run(client, **body):
    return client.post(f"{API}/execution/run", json={"confirm": True, **body})


# ------------------------------------------------------------------ setting
class TestSettingANotice:
    def test_it_is_kept_with_who_set_it_and_until_when(self, client):
        before = time.time()
        kept = _set(client, ttl_s=120)
        assert kept["program"] == "one.lua"
        assert kept["text"] == TEXT
        assert kept["by"] == "anonymous"         # nobody holds control here
        assert before <= kept["set_at"] <= time.time()
        assert kept["expires_at"] == pytest.approx(kept["set_at"] + 120)
        assert 118 < kept["expires_in_s"] <= 120
        assert re.fullmatch(r"[0-9a-f]{12}", kept["id"])

    def test_it_stands_for_fifteen_minutes_unless_told(self, client):
        assert _set(client)["expires_in_s"] == pytest.approx(900, abs=2)

    def test_it_carries_the_name_of_who_holds_control(self, client):
        lease = app_mod.control.acquire("job-runner", ["program"], ttl_s=30)
        r = client.put(f"{API}/programs/one.lua/start-notice",
                       json={"text": TEXT},
                       headers={"X-FWS-Control-Token": lease.token})
        assert r.status_code == 200, r.text
        assert r.json()["by"] == "job-runner"

    def test_it_waits_for_control_like_a_load(self, client):
        app_mod.control.acquire("somebody-else", ["program"], ttl_s=30)
        r = _put(client)
        assert r.status_code == 428, r.text
        assert _notice(client) is None

    @pytest.mark.parametrize("text", [
        "", "   ", "two\nlines", "a tab\there", "bell\x07", "esc\x1b[31m",
        "line\u2028separator", "paragraph\u2029separator", "x" * 301,
    ])
    def test_the_text_is_one_line_of_plain_text(self, client, text):
        r = _put(client, text=text)
        assert r.status_code == 422, r.text
        assert _notice(client) is None

    def test_three_hundred_characters_are_taken(self, client):
        assert len(_set(client, text="x" * 300)["text"]) == 300

    def test_the_text_is_kept_without_the_blanks_around_it(self, client):
        assert _set(client, text=f"  {TEXT}  ")["text"] == TEXT

    @pytest.mark.parametrize("ttl_s", [0, -1, 86401, "nan"])
    def test_the_time_has_bounds(self, client, ttl_s):
        r = client.put(f"{API}/programs/one.lua/start-notice",
                       content=f'{{"text": "x", "ttl_s": {ttl_s}}}',
                       headers={"Content-Type": "application/json"})
        assert r.status_code == 422, r.text

    @pytest.mark.parametrize("name", ["thing.txt", "..\\evil.lua", ".lua"])
    def test_the_name_is_a_program_name(self, client, name):
        r = _put(client, name=name)
        assert r.status_code == 422, r.text

    def test_a_second_one_takes_the_place_of_the_first(self, client):
        _set(client, text="first")
        _set(client, text="second")
        assert _notice(client)["text"] == "second"

    def test_it_is_in_the_audit_log(self, client):
        _set(client, ttl_s=60)
        rows = _left(app_mod.audit)
        assert rows, "setting the notice left no audit line"
        assert rows[0]["name"] == "one.lua"
        assert rows[0]["text"] == TEXT
        assert rows[0]["ttl_s"] == 60
        assert rows[0]["actor"] == "anonymous"
        assert rows[0]["renewed"] is False

    def test_the_audit_log_names_whoever_the_notice_names(self, client):
        lease = app_mod.control.acquire("job-runner", ["program"], ttl_s=30)
        token = {"X-FWS-Control-Token": lease.token}
        r = client.put(f"{API}/programs/one.lua/start-notice",
                       json={"text": TEXT}, headers=token)
        assert r.status_code == 200, r.text
        assert _left(app_mod.audit)[0]["actor"] == "job-runner"
        client.delete(f"{API}/programs/one.lua/start-notice", headers=token)
        rows = app_mod.audit.recent(20, "program.start_notice_cleared")
        assert rows[0]["actor"] == "job-runner"

    def test_where_nobody_holds_control_it_carries_the_name_of_the_key(
            self, keyed):
        assert _set(keyed)["by"] == "line-3"
        assert _left(app_mod.audit)[0]["actor"] == "line-3"

    def test_a_character_that_is_half_of_one_is_not_plain_text(self, client):
        """A lone surrogate, written as JSON allows it. Nothing can show it
        and the answer could not be sent as UTF-8."""
        r = client.put(f"{API}/programs/one.lua/start-notice",
                       content=b'{"text": "half \\ud800 of one"}',
                       headers={"Content-Type": "application/json"})
        assert r.status_code == 422, r.text
        assert _notice(client) is None

    def test_the_same_text_from_the_same_client_again_renews_it(self, client):
        """For a client that keeps the time of its notice short and leaves
        it again while it waits: the notice stands since it was first left,
        its end is the one of the last time, and the audit log says which
        line is a renewal, so that a page names the notice once."""
        first = _set(client, ttl_s=60)
        time.sleep(0.05)
        again = _set(client, ttl_s=600)
        assert again["id"] == first["id"]
        assert again["set_at"] == first["set_at"]
        assert 598 < again["expires_in_s"] <= 600
        assert _notice(client)["expires_in_s"] > 590
        assert [r["renewed"] for r in _left(app_mod.audit)] == [True, False]

    def test_another_text_is_another_notice(self, client):
        first = _set(client, text="first")
        time.sleep(0.05)
        second = _set(client, text="second")
        assert second["id"] != first["id"]
        assert second["set_at"] > first["set_at"]
        assert [r["renewed"] for r in _left(app_mod.audit)] == [False, False]

    def test_the_same_text_from_another_client_is_another_notice(self,
                                                                 client):
        for who in ("job-runner", "another"):
            lease = app_mod.control.acquire(who, ["program"], ttl_s=30)
            r = client.put(f"{API}/programs/one.lua/start-notice",
                           json={"text": TEXT},
                           headers={"X-FWS-Control-Token": lease.token})
            assert r.status_code == 200, r.text
            app_mod.control._leases.clear()
        assert _notice(client)["by"] == "another"
        assert [r["renewed"] for r in _left(app_mod.audit)] == [False, False]


# ------------------------------------------------------------ reading it back
class TestReadingItBack:
    def test_the_notice_on_a_program_loaded_or_not(self, client):
        _set(client, name="two.lua")
        got = client.get(f"{API}/programs/two.lua/start-notice")
        assert got.status_code == 200, got.text
        assert got.json()["program"] == "two.lua"
        assert got.json()["start_notice"]["text"] == TEXT
        assert got.json()["start_notice"]["by"] == "anonymous"

    def test_nothing_where_none_stands(self, client):
        got = client.get(f"{API}/programs/one.lua/start-notice")
        assert got.status_code == 200, got.text
        assert got.json() == {"program": "one.lua", "start_notice": None}

    def test_it_needs_no_control(self, client):
        _set(client)
        app_mod.control.acquire("somebody-else", ["program"], ttl_s=30)
        got = client.get(f"{API}/programs/one.lua/start-notice")
        assert got.status_code == 200, got.text
        assert got.json()["start_notice"]["text"] == TEXT

    def test_none_of_the_three_asks_the_controller_anything(
            self, client, asked):
        """Setting, reading and clearing a notice are the gateway's own
        business. All that goes to the controller meanwhile is the
        gateway's look at the fault state, which it takes on a timer of
        its own whatever is asked of it."""
        _set(client)
        client.get(f"{API}/programs/one.lua/start-notice")
        _set(client, text="another text")
        client.delete(f"{API}/programs/one.lua/start-notice")
        assert set(asked) <= {"GetRobotErrorCode"}, asked

    def test_the_name_is_a_program_name(self, client):
        got = client.get(f"{API}/programs/thing.txt/start-notice")
        assert got.status_code == 422, got.text


# ------------------------------------------------------- what execution says
class TestWhatExecutionSays:
    def test_nothing_where_there_is_no_notice(self, client):
        answer = client.get(f"{API}/execution").json()
        assert "start_notice" in answer
        assert answer["start_notice"] is None

    def test_the_notice_on_the_loaded_program(self, client):
        _set(client)
        got = _notice(client)
        assert got["program"] == "one.lua"
        assert got["text"] == TEXT
        assert got["by"] == "anonymous"
        assert 0 < got["expires_in_s"] <= 900

    def test_not_the_notice_on_another_program(self, client):
        _set(client, name="two.lua")
        assert _notice(client) is None

    def test_it_shows_when_that_program_is_loaded(self, client):
        _set(client, name="two.lua")
        assert client.post(f"{API}/programs/two.lua/load").status_code == 200
        assert _notice(client)["program"] == "two.lua"

    def test_it_is_on_the_name_and_stays_over_an_upload(self, client):
        """A notice is on a program's file name. The program written again
        under that name, and loaded again, still carries it."""
        kept = _set(client)
        r = client.put(f"{API}/programs/one.lua",
                       json={"content": LUA + "local y = 2\n",
                             "overwrite": True})
        assert r.status_code in (200, 201), r.text
        assert client.post(f"{API}/programs/one.lua/load").status_code == 200
        assert _notice(client)["id"] == kept["id"]

    def test_whichever_way_the_controller_names_the_program(self, client,
                                                            fake):
        """Name-only firmware may report the bare name."""
        _set(client)
        fake.state.loaded_program = "one.lua"
        assert _notice(client)["program"] == "one.lua"

    def test_it_lapses(self, client):
        _set(client, ttl_s=0.3)
        assert _notice(client) is not None
        time.sleep(0.45)
        assert _notice(client) is None

    def test_a_controller_that_does_not_answer_gets_none(self, client, fake):
        _set(client)
        fake.fail_once("GetProgramState", times=3)
        answer = client.get(f"{API}/execution").json()
        assert answer["reachable"] is False
        assert answer["start_notice"] is None


# ------------------------------------------------------------------ a start
class TestAStartWhileANoticeStands:
    def test_it_is_refused_with_the_text(self, client, asked):
        kept = _set(client)
        r = _run(client)
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == "start_notice"
        assert detail["notice"]["id"] == kept["id"]
        assert detail["notice"]["text"] == TEXT
        assert detail["notice"]["by"] == "anonymous"
        # for whoever reads it, a program included: the notice is to be
        # shown, and the start is sent again only if it is still wanted
        assert detail["message"] == (
            f'/fruser/one.lua was NOT started: a notice from anonymous '
            f'stands on it: "{TEXT}" Show it to whoever asked for this '
            f'start. If they want the start all the same, send it again '
            f'with start_notice_seen="{kept["id"]}".')
        assert "ProgramRun" not in asked

    def test_sent_again_with_the_notice_that_was_seen_it_starts(self, client,
                                                                fake):
        kept = _set(client)
        assert _run(client).status_code == 409
        r = _run(client, start_notice_seen=kept["id"])
        assert r.status_code == 200, r.text
        assert fake.state.program_state == 2

    def test_another_notice_than_the_one_that_was_seen_is_said_too(
            self, client, fake):
        """A person reads a notice and says "start all the same". If
        another notice has taken its place by then, they have not read the
        one that stands, and the start is held with that one."""
        first = _set(client, text="first")
        second = _set(client, text="second")
        r = _run(client, start_notice_seen=first["id"])
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == "start_notice"
        assert detail["notice"]["id"] == second["id"]
        assert detail["notice"]["text"] == "second"
        assert fake.state.program_state != 2
        assert _run(client, start_notice_seen=second["id"]).status_code == 200

    def test_a_notice_that_was_renewed_is_the_one_that_was_seen(self, client):
        """A client that leaves its notice again while a person reads it
        does not send that person back to the question."""
        first = _set(client, ttl_s=60)
        _set(client, ttl_s=60)
        assert _run(client, start_notice_seen=first["id"]).status_code == 200

    @pytest.mark.parametrize("seen", [True, 1, ["x"], "x" * 65])
    def test_seen_is_the_id_of_a_notice(self, client, fake, seen):
        """Not a yes: a yes would not say to which notice."""
        _set(client)
        r = _run(client, start_notice_seen=seen)
        assert r.status_code == 422, r.text
        assert fake.state.program_state != 2

    def test_the_start_is_recorded_with_the_notice_it_went_over(self, client):
        kept = _set(client)
        _run(client, start_notice_seen=kept["id"])
        row = app_mod.audit.recent(20, "execution.run")[0]
        assert row["start_notice_seen"] == {"text": TEXT, "by": "anonymous"}

    def test_the_notice_is_gone_once_the_program_was_started(self, client,
                                                             fake):
        kept = _set(client)
        _run(client, start_notice_seen=kept["id"])
        fake.state.program_state = 1                 # it has ended
        assert _notice(client) is None
        assert _run(client).status_code == 200

    def test_a_start_that_was_refused_leaves_it(self, client):
        _set(client)
        _run(client)
        assert _notice(client)["text"] == TEXT

    def test_a_start_that_failed_leaves_it(self, client, fake):
        kept = _set(client)
        fake.fail_once("ProgramRun", -1, "no")
        assert _run(client, start_notice_seen=kept["id"]).status_code == 502
        assert _notice(client)["text"] == TEXT

    def test_the_usual_confirmation_is_asked_for_first(self, client):
        """The last word before a start stays the cell being clear."""
        kept = _set(client)
        for body in ({}, {"start_notice_seen": kept["id"]}):
            r = client.post(f"{API}/execution/run", json=body)
            assert r.status_code == 400, r.text
            assert "confirm=true" in r.json()["detail"]

    def test_the_path_is_not_checked_for_a_start_that_is_held(self, client,
                                                              asked):
        _set(client)
        _run(client)
        assert "FileDownload" not in asked

    def test_a_start_of_another_program_is_not_held(self, client, fake):
        _set(client, name="two.lua")
        assert _run(client).status_code == 200
        assert fake.state.program_state == 2

    def test_a_notice_that_lapsed_holds_nothing(self, client):
        _set(client, ttl_s=0.3)
        time.sleep(0.45)
        assert _run(client).status_code == 200

    def test_seen_where_no_notice_stands_changes_nothing(self, client):
        """The notice a person read has lapsed or was taken off since."""
        r = _run(client, start_notice_seen="0123456789ab")
        assert r.status_code == 200, r.text
        row = app_mod.audit.recent(20, "execution.run")[0]
        assert row.get("start_notice_seen") is None


class TestALoadWithAStart:
    def test_it_is_held_too(self, client, asked):
        kept = _set(client, name="two.lua")
        r = client.post(f"{API}/programs/two.lua/select",
                        json={"start": True, "confirm": True})
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == "start_notice"
        assert detail["notice"]["id"] == kept["id"]
        assert detail["message"] == (
            f'two.lua is now selected but NOT started: a notice from '
            f'anonymous stands on it: "{TEXT}" Show it to whoever asked '
            f'for this start. If they want the start all the same, POST '
            f'/execution/run with confirm=true and '
            f'start_notice_seen="{kept["id"]}", or repeat this call with '
            f'start_notice_seen="{kept["id"]}".')
        assert "ProgramRun" not in asked

    def test_with_the_notice_that_was_seen_it_starts(self, client, fake):
        kept = _set(client, name="two.lua")
        r = client.post(f"{API}/programs/two.lua/select",
                        json={"start": True, "confirm": True,
                              "start_notice_seen": kept["id"]})
        assert r.status_code == 200, r.text
        assert r.json()["started"] is True
        assert fake.state.program_state == 2
        fake.state.program_state = 1
        assert _notice(client) is None

    def test_another_notice_than_the_one_that_was_seen_holds_it(self, client,
                                                                fake):
        first = _set(client, name="two.lua", text="first")
        second = _set(client, name="two.lua", text="second")
        r = client.post(f"{API}/programs/two.lua/select",
                        json={"start": True, "confirm": True,
                              "start_notice_seen": first["id"]})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["notice"]["id"] == second["id"]
        assert fake.state.program_state != 2

    @pytest.mark.parametrize("seen", [True, 1, ["x"], "x" * 65])
    def test_seen_is_the_id_of_a_notice_here_too(self, client, fake, seen):
        _set(client, name="two.lua")
        r = client.post(f"{API}/programs/two.lua/select",
                        json={"start": True, "confirm": True,
                              "start_notice_seen": seen})
        assert r.status_code == 422, r.text
        assert fake.state.program_state != 2

    def test_a_start_that_failed_leaves_the_notice(self, client, fake):
        kept = _set(client, name="two.lua")
        fake.fail_once("ProgramRun", -1, "no")
        r = client.post(f"{API}/programs/two.lua/select",
                        json={"start": True, "confirm": True,
                              "start_notice_seen": kept["id"]})
        assert r.status_code == 502, r.text
        assert _notice(client)["text"] == TEXT

    def test_a_load_alone_is_not(self, client):
        _set(client, name="two.lua")
        r = client.post(f"{API}/programs/two.lua/select",
                        json={"start": False})
        assert r.status_code == 200, r.text
        assert _notice(client)["program"] == "two.lua"


# ----------------------------------------------------------------- clearing
class TestClearing:
    def test_it_gives_back_what_stood_there(self, client):
        _set(client)
        r = client.delete(f"{API}/programs/one.lua/start-notice")
        assert r.status_code == 200, r.text
        assert r.json()["cleared"] == "one.lua"
        assert r.json()["was"]["text"] == TEXT
        assert _notice(client) is None

    def test_then_a_start_is_not_held(self, client):
        _set(client)
        client.delete(f"{API}/programs/one.lua/start-notice")
        assert _run(client).status_code == 200

    def test_where_nothing_stood_it_says_so(self, client):
        r = client.delete(f"{API}/programs/one.lua/start-notice")
        assert r.status_code == 200, r.text
        assert r.json() == {"cleared": "one.lua", "was": None}

    def test_it_waits_for_control_like_a_load(self, client):
        _set(client)
        app_mod.control.acquire("somebody-else", ["program"], ttl_s=30)
        r = client.delete(f"{API}/programs/one.lua/start-notice")
        assert r.status_code == 428, r.text
        assert _notice(client)["text"] == TEXT

    def test_it_is_in_the_audit_log(self, client):
        _set(client)
        client.delete(f"{API}/programs/one.lua/start-notice")
        rows = app_mod.audit.recent(20, "program.start_notice_cleared")
        assert rows and rows[0]["name"] == "one.lua"
        assert rows[0]["text"] == TEXT

    def test_the_name_is_a_program_name(self, client):
        r = client.delete(f"{API}/programs/thing.txt/start-notice")
        assert r.status_code == 422, r.text


# ------------------------------------------------------------- what it is not
class TestItIsANoticeAndNoLock:
    def test_a_restart_of_the_gateway_forgets_it(self, client, fake,
                                                 tmp_path):
        _set(client)
        with _gateway(fake, tmp_path) as again:
            app_mod.capabilities.probe()
            assert again.get(f"{API}/execution").json()[
                "start_notice"] is None

    def test_the_raw_command_route_does_not_meet_it(self, client, fake):
        """`POST /invoke/ProgramRun` sends the controller's own start as it
        is, under the gate of that route: no path check, no release record
        and no notice. The docs say so; this holds them to it."""
        _set(client)
        lease = app_mod.control.acquire("somebody", ["motion"], ttl_s=30)
        r = client.post(f"{API}/invoke/ProgramRun",
                        json={"args": [], "confirm": True},
                        headers={"X-FWS-Control-Token": lease.token})
        assert r.status_code == 200, r.text
        assert fake.state.program_state == 2
        fake.state.program_state = 1
        assert _notice(client)["text"] == TEXT       # nobody was shown it

    def test_a_resume_is_no_start(self, client, fake):
        """A paused program goes on with `POST /execution/resume`. That is
        no start: a notice left while the program runs or is paused is for
        the start after this one, and does not hold the resume."""
        fake.state.program_state = 3                 # paused
        _set(client)
        r = client.post(f"{API}/execution/resume")
        assert r.status_code == 200, r.text
        assert fake.state.program_state == 2
        fake.state.program_state = 1
        assert _notice(client)["text"] == TEXT

    def test_only_so_many_are_kept(self, client):
        """A client that leaves one on every program it ever names does
        not fill the gateway: the oldest goes."""
        for n in range(40):
            _set(client, name=f"p{n}.lua")
        assert client.post(f"{API}/programs/one.lua/load").status_code == 200
        _set(client)                                 # the newest of all
        assert _notice(client)["text"] == TEXT
        r = client.delete(f"{API}/programs/p0.lua/start-notice")
        assert r.json()["was"] is None               # the oldest is gone


class TestUnderFullAccess:
    """`--full-access` takes the gateway's own guards away: it asks for no
    lease and for no confirmation. A notice is none of them. It is a word
    from another client to whoever starts the program, and it is still
    said."""

    def test_a_start_is_still_held_with_the_notice(self, open_client, fake):
        kept = _set(open_client)
        r = open_client.post(f"{API}/execution/run", json={})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "start_notice"
        assert fake.state.program_state != 2
        r = open_client.post(f"{API}/execution/run",
                             json={"start_notice_seen": kept["id"]})
        assert r.status_code == 200, r.text
        assert fake.state.program_state == 2

    def test_a_notice_is_not_left_in_the_name_of_who_holds_control(
            self, open_client):
        """No lease is asked for here, so a request without one passes
        while another client holds `program`. Its notice does not carry
        that client's name."""
        app_mod.control.acquire("somebody-else", ["program"], ttl_s=30)
        assert _set(open_client)["by"] == "anonymous"


class TestNoNoticeIsLeftForTheNextTest:
    """The gateway is one module-level app, so what a test leaves in it is
    there when the next one starts (tests/conftest.py). A notice left by
    one test would hold a start in the next, in whichever file that is.
    The two below run in this order."""

    def test_one_leaves_a_notice(self):
        app_mod.start_notices.set("one.lua", TEXT, "a test")
        assert app_mod.start_notices.get("one.lua") is not None

    def test_and_the_next_one_finds_none(self):
        assert app_mod.start_notices.get("one.lua") is None


# --------------------------------------------------------------- the client
#: What the gateway answers to a start that names no notice, as the client
#: gets it.
REFUSAL = {"code": "start_notice", "message": "x.lua was NOT started",
           "notice": {"id": "0123456789ab", "program": "x.lua",
                      "text": TEXT, "by": "job"}}


class TestThePythonClient:
    def test_the_refusal_has_a_name(self):
        from fws.client import StartNotice
        refused = _refusal(409, REFUSAL, "/api/v1/execution/run")
        assert isinstance(refused, StartNotice)
        assert isinstance(refused, Refused)

    def test_it_carries_the_notice_and_says_the_message(self):
        refused = _refusal(409, REFUSAL, "/api/v1/execution/run")
        assert refused.notice["text"] == TEXT
        assert str(refused) == (
            "409 on /api/v1/execution/run: x.lua was NOT started")

    def test_one_client_leaves_it_and_the_one_that_starts_meets_it(self):
        """As at the cell: a client loads a program, leaves its notice and
        gives control back; somebody else takes control and starts."""
        from fws.client import StartNotice
        with gateway() as g, FwsClient(g.url) as driver, \
                FwsClient(g.url) as person:
            with driver.control("program", client_id="job-runner"):
                driver.upload_program("job.lua", LUA)
                kept = driver.set_start_notice("job.lua", TEXT, ttl_s=60)
            assert kept["by"] == "job-runner"
            assert 58 < kept["expires_in_s"] <= 60
            with person.control("motion", "program", client_id="console"):
                with pytest.raises(StartNotice) as refused:
                    person.run_program("job.lua")
                assert refused.value.notice["text"] == TEXT
                assert refused.value.notice["by"] == "job-runner"
                assert refused.value.notice["id"] == kept["id"]
                assert person.execution()["state"] == "stopped"
                person.run_program(
                    "job.lua", start_notice_seen=refused.value.notice["id"])
                now = person.execution()
                assert now["state"] == "running"
                assert now["start_notice"] is None

    def test_whoever_left_it_takes_it_off_again(self):
        with gateway() as g, FwsClient(g.url) as driver, \
                driver.control("motion", "program"):
            driver.upload_program("job.lua", LUA)
            kept = driver.set_start_notice("job.lua", TEXT)
            assert 898 < kept["expires_in_s"] <= 900     # unless told
            assert driver.clear_start_notice("job.lua")["was"]["text"] == TEXT
            driver.run_program("job.lua")
            assert driver.execution()["state"] == "running"


    def test_a_lost_lease_raises_instead_of_going_quiet(self):
        """As for every command of the client: a notice it thinks it left
        or took off may not have arrived."""
        with gateway() as g, FwsClient(g.url) as driver, \
                driver.control("program"):
            driver.set_start_notice("job.lua", TEXT)
            driver._lease_error = RuntimeError("network went away")
            try:
                with pytest.raises(LeaseLost):
                    driver.set_start_notice("job.lua", "another text")
                with pytest.raises(LeaseLost):
                    driver.clear_start_notice("job.lua")
            finally:
                driver._lease_error = None
            read = driver.get("/api/v1/programs/job.lua/start-notice")
            assert read["start_notice"]["text"] == TEXT


# ----------------------------------------------------------------- the store
class _Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class TestTheStore:
    def test_a_notice_stands_until_its_time_and_not_at_it(self):
        clock = _Clock()
        notices = StartNotices(clock)
        kept = notices.set("a.lua", "x", "job", ttl_s=60)
        assert (kept.set_at, kept.expires_at) == (1000.0, 1060.0)
        clock.now = 1059.9
        assert notices.get("a.lua") is kept
        clock.now = 1060.0
        assert notices.get("a.lua") is None

    def test_every_notice_has_an_id_of_its_own(self):
        notices = StartNotices(_Clock())
        ids = {notices.set(f"p{n}.lua", "x", "job").id for n in range(20)}
        assert len(ids) == 20
        assert all(re.fullmatch(r"[0-9a-f]{12}", i) for i in ids)

    def test_what_is_left_of_its_time_is_never_below_zero(self):
        notice = Notice("a.lua", "x", "job", 1000.0, 1060.0)
        assert notice.as_dict(now=1012.34)["expires_in_s"] == 47.7
        assert notice.as_dict(now=2000.0)["expires_in_s"] == 0.0

    def test_a_lapsed_notice_is_not_given_back_by_a_clear(self):
        clock = _Clock()
        notices = StartNotices(clock)
        notices.set("a.lua", "x", "job", ttl_s=60)
        clock.now = 1061.0
        assert notices.clear("a.lua") is None

    def test_the_oldest_goes_when_there_are_too_many(self):
        notices = StartNotices(_Clock(), limit=3)
        for name in ("a.lua", "b.lua", "c.lua", "d.lua"):
            notices.set(name, "x", "job")
        assert notices.get("a.lua") is None
        assert [notices.get(n) is not None
                for n in ("b.lua", "c.lua", "d.lua")] == [True] * 3

    def test_thirty_two_are_kept_unless_told(self):
        notices = StartNotices(_Clock())
        for n in range(33):
            notices.set(f"p{n}.lua", "x", "job")
        assert notices.get("p0.lua") is None
        assert all(notices.get(f"p{n}.lua") for n in range(1, 33))

    def test_one_that_is_set_again_is_the_newest(self):
        notices = StartNotices(_Clock(), limit=3)
        for name in ("a.lua", "b.lua", "c.lua", "a.lua", "d.lua"):
            notices.set(name, "x", "job")
        assert notices.get("b.lua") is None
        assert notices.get("a.lua") is not None

    def test_a_lapsed_one_makes_room_before_a_standing_one_goes(self):
        clock = _Clock()
        notices = StartNotices(clock, limit=3)
        notices.set("a.lua", "x", "job", ttl_s=600)
        notices.set("b.lua", "x", "job", ttl_s=10)
        notices.set("c.lua", "x", "job", ttl_s=600)
        clock.now += 11
        notices.set("d.lua", "x", "job", ttl_s=600)
        assert notices.get("a.lua") is not None

    def test_a_start_takes_off_the_notice_it_went_over(self):
        notices = StartNotices(_Clock())
        seen = notices.set("a.lua", "first", "job")
        notices.passed(seen)
        assert notices.get("a.lua") is None

    @pytest.mark.parametrize("text, by", [("second", "job"),
                                          ("first", "another")])
    def test_a_notice_that_took_its_place_meanwhile_stays(self, text, by):
        """Whoever started saw the first. The second was left while the
        start was on its way, and nobody has seen it."""
        notices = StartNotices(_Clock())
        seen = notices.set("a.lua", "first", "job")
        second = notices.set("a.lua", text, by)
        notices.passed(seen)
        assert notices.get("a.lua") is second

    def test_a_start_takes_off_a_notice_that_was_renewed_meanwhile(self):
        """The same text from the same client is the notice that whoever
        started has seen."""
        clock = _Clock()
        notices = StartNotices(clock)
        seen = notices.set("a.lua", "x", "job")
        clock.now = 1001.0
        notices.set("a.lua", "x", "job")
        notices.passed(seen)
        assert notices.get("a.lua") is None

    def test_the_same_text_from_the_same_client_again_is_a_renewal(self):
        """The notice stands since it was first left. Its end is the one
        of the last time it was left."""
        clock = _Clock()
        notices = StartNotices(clock)
        first = notices.set("a.lua", "x", "job", ttl_s=60)
        assert first.renewed is False
        clock.now = 1030.0
        again = notices.set("a.lua", " x ", "job", ttl_s=60)
        assert again.renewed is True
        assert again.id == first.id
        assert (again.set_at, again.expires_at) == (1000.0, 1090.0)
        assert notices.get("a.lua") is again

    def test_a_renewal_can_bring_the_end_nearer(self):
        clock = _Clock()
        notices = StartNotices(clock)
        notices.set("a.lua", "x", "job", ttl_s=600)
        clock.now = 1010.0
        again = notices.set("a.lua", "x", "job", ttl_s=30)
        assert again.renewed is True
        assert again.expires_at == 1040.0
        clock.now = 1040.0
        assert notices.get("a.lua") is None

    @pytest.mark.parametrize("text, by", [("y", "job"), ("x", "another")])
    def test_another_text_or_another_client_is_a_new_notice(self, text, by):
        clock = _Clock()
        notices = StartNotices(clock)
        first = notices.set("a.lua", "x", "job", ttl_s=60)
        clock.now = 1030.0
        new = notices.set("a.lua", text, by, ttl_s=60)
        assert new.renewed is False
        assert new.id != first.id
        assert (new.set_at, new.expires_at) == (1030.0, 1090.0)

    @pytest.mark.parametrize("ended_by", ["its time", "a clear", "a start"])
    def test_what_is_left_after_a_notice_has_ended_is_a_new_one(self,
                                                                ended_by):
        clock = _Clock()
        notices = StartNotices(clock)
        first = notices.set("a.lua", "x", "job", ttl_s=60)
        if ended_by == "its time":
            clock.now = 1060.0
        elif ended_by == "a clear":
            notices.clear("a.lua")
        else:
            notices.passed(first)
        new = notices.set("a.lua", "x", "job", ttl_s=60)
        assert new.renewed is False
        assert new.id != first.id
        assert new.set_at == clock.now

    def test_what_a_client_reads_of_a_notice_does_not_say_renewed(self):
        """Whether a notice was renewed is for the audit log."""
        notices = StartNotices(_Clock())
        notices.set("a.lua", "x", "job")
        assert sorted(notices.set("a.lua", "x", "job").as_dict()) == [
            "by", "expires_at", "expires_in_s", "id", "program", "set_at",
            "text"]

    @pytest.mark.parametrize("ttl_s", [0, -5, 86400.5, float("nan")])
    def test_the_time_has_bounds_here_too(self, ttl_s):
        with pytest.raises(ValueError, match="at most 86400 s"):
            StartNotices(_Clock()).set("a.lua", "x", "job", ttl_s=ttl_s)

    def test_a_day_is_taken(self):
        kept = StartNotices(_Clock()).set("a.lua", "x", "job", ttl_s=86400)
        assert kept.expires_at == 1000.0 + 86400

    @pytest.mark.parametrize("loaded, name", [
        ("/fruser/one.lua", "one.lua"), ("one.lua", "one.lua"),
        ("", ""), (None, ""),
    ])
    def test_the_file_name_in_what_a_controller_reports(self, loaded, name):
        assert file_name(loaded) == name

    def test_no_notice_on_no_program(self):
        notices = StartNotices(_Clock())
        notices.set("one.lua", "x", "job")
        assert notices.on_loaded("") is None
        assert notices.on_loaded(None) is None
        assert notices.on_loaded("/fruser/one.lua") is not None

    @pytest.mark.parametrize("text, why", [
        ("  ", "the notice has no text"),
        ("x" * 301, "the notice is 301 characters long; 300 is the most"),
        ("a\nb", "found U+000A"),
        ("a\u2029b", "found U+2029"),
        ("a\ud800b", "found U+D800"),
    ])
    def test_why_a_text_is_not_taken(self, text, why):
        with pytest.raises(ValueError, match=why.replace("+", r"\+")):
            plain_line(text)

    def test_other_scripts_and_their_joiners_are_plain_text(self):
        """What joins or parts letters is no control character: a zero
        width non-joiner is part of how words are written in several
        scripts, and a zero width joiner is part of many emoji."""
        text = ("\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645, "
                "\u00fcber, \u6ce8\u610f, \U0001f469\u200d\U0001f527")
        assert plain_line(text) == text
