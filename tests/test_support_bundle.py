"""The support bundle: one read-only zip for a bug report."""
from __future__ import annotations

import io
import json
import zipfile

from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.support_bundle import ROUTES, audit_tail, redact

API = "/api/v1"


def test_redact_strikes_credentials_and_keeps_paths():
    got = redact({"services": {"ftp_password": "root", "shell_password": "",
                               "x": 1},
                  "llm": {"api_key_file": "/etc/k", "token": "abc"},
                  "list": [{"secret": "s"}]})
    assert got["services"]["ftp_password"] == "REDACTED"
    assert got["services"]["shell_password"] == ""  # nothing to hide
    assert got["services"]["x"] == 1
    assert got["llm"]["api_key_file"] == "/etc/k"
    assert got["llm"]["token"] == "REDACTED"
    assert got["list"][0]["secret"] == "REDACTED"


def test_audit_tail_keeps_the_last_lines_and_scrubs_them(tmp_path):
    p = tmp_path / "audit.jsonl"
    lines = [json.dumps({"n": i, "token": "t0p"}) for i in range(800)]
    lines.append("GET /x?api_key=hunter2 200")
    p.write_text("\n".join(lines) + "\n")
    tail = audit_tail(p, lines=10)
    rows = tail.splitlines()
    assert len(rows) == 10
    assert json.loads(rows[0])["n"] == 791
    assert "t0p" not in tail and "hunter2" not in tail
    assert audit_tail(tmp_path / "missing") is None


def test_the_gateway_serves_a_bundle(fake, tmp_path):
    settings = config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        "services.ftp_password": "s3cret-ftp",
    })
    app_mod.create_app(settings)
    with TestClient(app_mod.app) as c:
        r = c.get(f"{API}/system/support-bundle")
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "application/zip"
        assert "fws-support-" in r.headers["content-disposition"]
        z = zipfile.ZipFile(io.BytesIO(r.content))
        names = set(z.namelist())
        manifest = json.loads(z.read("MANIFEST.json"))
        assert {"MANIFEST.json", "config.json", "health.json",
                "firmware.json", "status.json"} <= names
        assert set(manifest["files"]) >= {n for n, _ in ROUTES}
        for name, entry in manifest["files"].items():
            assert (name in names) == (entry["status"] == 200), (name, entry)
        assert b"s3cret-ftp" not in r.content
        cfg = json.loads(z.read("config.json"))
        assert cfg["services"]["ftp_password"] == "REDACTED"
        health = json.loads(z.read("health.json"))
        assert "audit" in health
