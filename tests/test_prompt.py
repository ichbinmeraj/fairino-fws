"""Programs from a prompt.

The property under test is the division of labour: the model is a text
source, and everything that decides whether a program exists happens after
it. So the model here is a canned HTTP server that can be made to answer
well, badly, or not at all, and the template engine is a stand-in with one
honest rule, and the tests check what reaches the draft and the controller in
each case.
"""
from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.llm import LLMError, parse_object
from fws.prompt_api import Built, cell_context, messages_for, shape_problem
from fws.prompt_store import DraftError, DraftStore


class FakeModel:
    """An OpenAI-compatible chat endpoint that plays back queued answers."""

    def __init__(self):
        self.answers: list = []
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(
                    int(self.headers["Content-Length"])))
                outer.requests.append(
                    {"path": self.path, "body": body,
                     "auth": self.headers.get("Authorization")})
                answer = outer.answers.pop(0) if outer.answers else {
                    "kind": "cannot", "summary": "", "reason": "no answer queued"}
                if isinstance(answer, int):
                    self.send_response(answer)
                    self.end_headers()
                    self.wfile.write(b"no")
                    return
                content = answer if isinstance(answer, str) else json.dumps(answer)
                out = json.dumps({"model": body["model"], "choices": [
                    {"message": {"role": "assistant", "content": content}}]})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(out.encode())

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class FakeBuilder:
    """Stands in for fws/templates with one rule: a speed above 30 fails."""

    def __init__(self):
        self.built: list[dict] = []
        self.salt = ""

    def reference(self):
        return {"templates": [{"id": "go_to", "summary": "Move to a saved pose",
                               "fields": {"pose": "string", "speed_pct": "number"}}],
                "steps": {"move_j": "joint move to pose"}}

    def build(self, answer):
        self.built.append(answer)
        speed = (answer.get("params") or {}).get("speed_pct", 10)
        if speed > 30:
            return Built(ok=False, checks=[{
                "name": "speed", "ok": False, "severity": "error", "step": 0,
                "text": f"speed {speed} is above the limit of 30 percent"}])
        lua = f"-- {answer.get('summary', '')}{self.salt}\nWaitMs(1)\n"
        return Built(ok=True, plan=[{"op": "wait_ms", "ms": 1}], lua=lua,
                     sha256=hashlib.sha256(lua.encode()).hexdigest(),
                     checks=[{"name": "speed", "ok": True, "severity": "error",
                              "step": 0, "text": "within the limit"}],
                     notes=["written dry: no process output is switched"])


GOOD = {"kind": "template", "summary": "Move to home slowly.",
        "template": "go_to", "params": {"pose": "home", "speed_pct": 10}}
FAST = {**GOOD, "params": {"pose": "home", "speed_pct": 80}}


@pytest.fixture
def model():
    m = FakeModel()
    yield m
    m.close()


@pytest.fixture
def rig(fake, tmp_path, model):
    def make(**over):
        app_mod.create_app(config_mod.load(**{
            "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
            "robot.telemetry_port": fake.stream_port,
            "robot.upload_port": fake.upload_port,
            "robot.download_port": fake.download_port,
            "server.data_dir": str(tmp_path),
            "prompt.enabled": True, "prompt.llm_url": model.url,
            "prompt.llm_model": "test-model", **over}))
        builder = FakeBuilder()
        app_mod.prompt_builder = builder
        return TestClient(app_mod.app), builder
    yield make
    app_mod.prompt_builder = None
    app_mod.prompt_on_deploy = None


def _commands(fake):
    return [c[0] if isinstance(c, tuple | list) else c for c in fake.calls]


class TestAGoodAnswer:
    def test_it_becomes_a_ready_draft_and_nothing_reaches_the_controller(
            self, rig, model, fake):
        client, builder = rig()
        model.answers = [GOOD]
        r = client.post("/api/v1/prompt", json={"prompt": "go home slowly"})
        assert r.status_code == 201, r.text
        d = r.json()
        assert d["state"] == "ready" and d["lua"].startswith("-- Move to home")
        assert d["sha256"] == hashlib.sha256(d["lua"].encode()).hexdigest()
        assert d["origin"] == {"kind": "model", "model": "test-model",
                               "by": "local"}
        assert d["notes"] == ["written dry: no process output is switched"]
        assert d["deployed"] is None
        assert builder.built == [GOOD]
        assert client.get(f"/api/v1/prompt/drafts/{d['id']}").json() == d
        listed = client.get("/api/v1/prompt/drafts").json()["drafts"]
        assert [x["id"] for x in listed] == [d["id"]]

    def test_the_model_is_asked_for_json_and_given_only_real_cell_data(
            self, rig, model):
        client, _ = rig()
        client.put("/api/v1/poses/home", json={
            "joints": [0, -90, 90, -90, -90, 0],
            "tcp": [-300, -100, 400, 180, 0, 0]})
        model.answers = [GOOD]
        client.post("/api/v1/prompt", json={"prompt": "go home slowly"})
        req = model.requests[0]
        assert req["path"] == "/v1/chat/completions"
        assert req["body"]["response_format"]["type"] == "json_schema"
        assert req["body"]["temperature"] == 0
        system, user = (m["content"] for m in req["body"]["messages"])
        assert user == "go home slowly"
        assert '"go_to"' in system and '"name": "home"' in system
        # No cell.json, zones.json or io.json exist here, so their sections
        # must be absent, not empty defaults a model could read as measured.
        for absent in ('"tools"', '"zones"', '"signals"'):
            assert absent not in system


class TestABadAnswer:
    def test_failed_checks_go_back_to_the_model_which_gets_to_correct_it(
            self, rig, model):
        client, _ = rig()
        model.answers = [FAST, GOOD]
        d = client.post("/api/v1/prompt", json={"prompt": "go home"}).json()
        assert d["state"] == "ready"
        assert [a["ok"] for a in d["attempts"]] == [False, True]
        assert "above the limit" in d["attempts"][0]["failed_checks"][0]["text"]
        second = model.requests[1]["body"]["messages"]
        assert second[-2]["role"] == "assistant"
        assert "speed 80 is above the limit" in second[-1]["content"]

    def test_repair_rounds_are_bounded_and_a_failed_draft_has_no_program(
            self, rig, model):
        client, _ = rig(**{"prompt.max_repairs": 1})
        model.answers = [FAST, FAST, GOOD]
        d = client.post("/api/v1/prompt", json={"prompt": "go home"}).json()
        assert d["state"] == "failed" and d["lua"] is None and d["sha256"] is None
        assert len(d["attempts"]) == 2 and len(model.requests) == 2
        assert d["checks"][0]["ok"] is False
        r = client.post(f"/api/v1/prompt/drafts/{d['id']}/deploy",
                        json={"name": "x.lua"})
        assert r.status_code == 409 and "failed" in r.text

    def test_text_that_is_not_json_costs_a_round_and_never_reaches_the_build(
            self, rig, model):
        client, builder = rig()
        model.answers = ["Sure! Here is a Lua program:\nMoveJ(1,2,3)", GOOD]
        d = client.post("/api/v1/prompt", json={"prompt": "go home"}).json()
        assert d["state"] == "ready"
        assert "not JSON" in d["attempts"][0]["error"]
        assert builder.built == [GOOD]

    def test_an_answer_of_the_wrong_shape_is_refused_before_the_build(
            self, rig, model):
        client, builder = rig(**{"prompt.max_repairs": 0})
        model.answers = [{"kind": "lua", "summary": "x",
                          "source": "MoveJ(1,2,3)"}]
        d = client.post("/api/v1/prompt", json={"prompt": "go home"}).json()
        assert d["state"] == "failed" and builder.built == []
        assert d["checks"][0]["name"] == "answer shape"

    def test_cannot_is_a_valid_answer_and_is_kept_with_its_reason(
            self, rig, model):
        client, builder = rig()
        model.answers = [{"kind": "cannot", "summary": "No table pose.",
                          "reason": "no pose called table is saved"}]
        d = client.post("/api/v1/prompt", json={"prompt": "go to table"}).json()
        assert d["state"] == "cannot" and d["lua"] is None
        assert d["answer"]["reason"] == "no pose called table is saved"
        assert builder.built == [] and len(model.requests) == 1


class TestTheModelServer:
    def test_a_server_without_json_schema_is_asked_again_in_plain_json_mode(
            self, rig, model):
        client, _ = rig()
        model.answers = [400, GOOD]
        d = client.post("/api/v1/prompt", json={"prompt": "go home"}).json()
        assert d["state"] == "ready"
        assert model.requests[1]["body"]["response_format"] == {
            "type": "json_object"}

    def test_an_outage_is_a_502_and_leaves_no_draft(self, rig, model):
        client, _ = rig()
        model.answers = [500]
        r = client.post("/api/v1/prompt", json={"prompt": "go home"})
        assert r.status_code == 502 and "answered 500" in r.text
        assert client.get("/api/v1/prompt/drafts").json()["drafts"] == []

    def test_the_token_comes_from_a_file_and_goes_in_the_header(
            self, rig, model, tmp_path):
        key = tmp_path / "llm.key"
        key.write_text("s3cret\n")
        client, _ = rig(**{"prompt.llm_api_key_file": str(key)})
        model.answers = [GOOD]
        client.post("/api/v1/prompt", json={"prompt": "go home"})
        assert model.requests[0]["auth"] == "Bearer s3cret"
        assert "s3cret" not in json.dumps(model.requests[0]["body"])


class TestSwitches:
    def test_off_by_default_and_says_what_still_works(self, rig):
        client, _ = rig(**{"prompt.enabled": False})
        r = client.post("/api/v1/prompt", json={"prompt": "go home"})
        assert r.status_code == 403 and "/prompt/drafts" in r.text
        assert client.get("/api/v1/prompt").json()["enabled"] is False

    def test_without_the_template_engine_nothing_is_judged(self, rig, model):
        client, _ = rig()
        app_mod.prompt_builder = None
        model.answers = [GOOD]
        r = client.post("/api/v1/prompt", json={"prompt": "go home"})
        assert r.status_code == 503 and model.requests == []

    def test_a_model_on_a_public_address_is_refused_at_startup(self):
        s = config_mod.load(**{"prompt.enabled": True,
                               "prompt.llm_url": "https://8.8.8.8/v1",
                               "prompt.llm_model": "m"})
        assert any("not this machine or a private address" in p
                   for p in s.check_safe_to_start())
        for local in ("http://127.0.0.1:11434/v1", "http://localhost:1234/v1",
                      "http://10.10.10.10:8000/v1"):
            ok = config_mod.load(**{"prompt.enabled": True,
                                    "prompt.llm_url": local,
                                    "prompt.llm_model": "m"})
            assert not ok.check_safe_to_start()

    def test_a_name_other_than_localhost_counts_as_remote(self):
        s = config_mod.load(**{"prompt.enabled": True,
                               "prompt.llm_url": "http://models.example/v1",
                               "prompt.llm_model": "m"})
        assert s.check_safe_to_start()
        s = config_mod.load(**{"prompt.enabled": True,
                               "prompt.llm_url": "http://models.example/v1",
                               "prompt.llm_model": "m",
                               "prompt.allow_remote_llm": True})
        assert not s.check_safe_to_start()

    def test_no_password_in_the_model_address(self):
        with pytest.raises(ValueError, match="llm_api_key_file"):
            config_mod.load(**{"prompt.llm_url": "http://u:p@127.0.0.1/v1"})


class TestByHand:
    def test_a_hand_written_answer_gets_the_same_build_without_a_model(
            self, rig, model):
        client, builder = rig(**{"prompt.enabled": False})
        r = client.post("/api/v1/prompt/drafts", json={"answer": GOOD})
        assert r.status_code == 201
        assert r.json()["state"] == "ready"
        assert r.json()["origin"]["kind"] == "hand"
        assert model.requests == [] and builder.built == [GOOD]

    def test_another_systems_model_is_recorded_as_such(self, rig):
        client, _ = rig()
        d = client.post("/api/v1/prompt/drafts", json={
            "answer": FAST, "prompt": "go home", "model": "portal-model"}).json()
        assert d["state"] == "failed"
        assert d["origin"]["kind"] == "external_model"


class TestDeploy:
    def _ready(self, client, model):
        model.answers = [GOOD]
        return client.post("/api/v1/prompt", json={"prompt": "go home"}).json()

    def test_deploy_uploads_and_never_runs(self, rig, model, fake):
        client, _ = rig()
        seen = []
        app_mod.prompt_on_deploy = lambda *a: seen.append(a)
        d = self._ready(client, model)
        before = len(fake.calls)
        r = client.post(f"/api/v1/prompt/drafts/{d['id']}/deploy",
                        json={"name": "gen_home.lua"})
        assert r.status_code == 200, r.text
        assert r.json()["ran"] is False
        sent = _commands(fake)[before:]
        assert "LuaUpLoadUpdate" in sent
        for motion in ("ProgramRun", "ProgramLoad", "MoveJ", "MoveL",
                       "StartJOG", "RobotEnable", "Mode"):
            assert motion not in sent
        assert fake.files["gen_home.lua"] == d["lua"].encode()
        after = client.get(f"/api/v1/prompt/drafts/{d['id']}").json()
        assert after["state"] == "deployed"
        assert after["deployed"]["name"] == "gen_home.lua"
        assert seen == [("gen_home.lua", d["sha256"], d["id"])]
        listed = client.get("/api/v1/programs").json()["programs"]
        assert listed[0]["origin"] == "prompt" and listed[0]["draft"] == d["id"]

    def test_a_cell_that_changed_since_the_draft_blocks_the_deploy(
            self, rig, model, fake):
        client, builder = rig()
        d = self._ready(client, model)
        builder.salt = " (a pose was re-taught)"
        before = len(fake.calls)
        r = client.post(f"/api/v1/prompt/drafts/{d['id']}/deploy",
                        json={"name": "gen_home.lua"})
        assert r.status_code == 409 and "NOT deployed" in r.text
        assert "LuaUpLoadUpdate" not in _commands(fake)[before:]

    def test_a_draft_edited_on_disk_is_refused(self, rig, model, tmp_path):
        client, _ = rig()
        d = self._ready(client, model)
        path = tmp_path / "prompt_drafts" / f"{d['id']}.json"
        doc = json.loads(path.read_text())
        doc["lua"] += "MoveJ(9,9,9)\n"
        path.write_text(json.dumps(doc))
        r = client.post(f"/api/v1/prompt/drafts/{d['id']}/deploy",
                        json={"name": "gen_home.lua"})
        assert r.status_code == 409 and "recorded hash" in r.text

    def test_no_deploy_into_a_running_program(self, rig, model, fake):
        client, _ = rig()
        d = self._ready(client, model)
        fake.state.program_state = 2
        r = client.post(f"/api/v1/prompt/drafts/{d['id']}/deploy",
                        json={"name": "gen_home.lua"})
        assert r.status_code == 409 and "running or paused" in r.text

    def test_deploy_needs_the_program_lease_when_writes_need_one(
            self, rig, model):
        client, _ = rig(**{"safety.require_lease_for_writes": True})
        d = self._ready(client, model)
        r = client.post(f"/api/v1/prompt/drafts/{d['id']}/deploy",
                        json={"name": "gen_home.lua"})
        assert r.status_code == 428

    @pytest.mark.parametrize("name", ["../x.lua", "x.txt", ".lua", "a/b.lua"])
    def test_only_a_plain_lua_file_name(self, rig, model, name):
        client, _ = rig()
        d = self._ready(client, model)
        r = client.post(f"/api/v1/prompt/drafts/{d['id']}/deploy",
                        json={"name": name})
        assert r.status_code == 422


class TestThePieces:
    def test_a_code_fence_is_unwrapped_and_prose_is_refused(self):
        assert parse_object('```json\n{"kind": "cannot"}\n```') == {
            "kind": "cannot"}
        for bad in ('Here you go: {"kind": "plan"}', "[1, 2]", ""):
            with pytest.raises(LLMError):
                parse_object(bad)

    def test_shape_problems_are_said_in_plain_words(self):
        assert shape_problem(GOOD) is None
        assert "summary" in shape_problem({"kind": "plan", "steps": [{}]})
        assert "steps" in shape_problem({"kind": "plan", "summary": "x",
                                         "steps": []})
        assert "unknown key" in shape_problem({**GOOD, "lua": "MoveJ()"})

    def test_cell_files_are_passed_on_when_they_exist(self, tmp_path):
        (tmp_path / "cell.json").write_text(json.dumps({
            "tools": {"gun": {"slot": 1}}, "frames": {},
            "limits": {"max_speed_pct": 15, "note": "text is not a limit"}}))
        (tmp_path / "zones.json").write_text(json.dumps({
            "version": 1, "zones": [{"name": "column", "shape": "cylinder"}]}))
        (tmp_path / "io.json").write_text("{broken")
        s = config_mod.load(**{"server.data_dir": str(tmp_path)})

        class NoPoses:
            def list(self):
                return []
        ctx = cell_context(s, NoPoses())
        assert ctx["tools"] == {"gun": {"slot": 1}}
        assert "frames" not in ctx and "signals" not in ctx
        assert ctx["zones"][0]["name"] == "column"
        assert ctx["limits"]["max_speed_pct"] == 15
        assert "note" not in ctx["limits"]
        system = messages_for("x", ctx, {})[0]["content"]
        assert "column" in system and "never invent" in system.lower()

    def test_drafts_are_pruned_but_a_deployed_one_stays(self, tmp_path):
        store = DraftStore(tmp_path, keep=2)
        first = store.create(state="ready")
        store.update(first["id"], state="deployed")
        ids = [store.create(state="failed")["id"] for _ in range(4)]
        left = {d["id"] for d in store.list()}
        assert first["id"] in left and len(left) <= 4
        assert ids[-1] in left
        with pytest.raises(DraftError):
            store.get("../../etc/passwd")
        with pytest.raises(DraftError):
            store.create(state="approved")
