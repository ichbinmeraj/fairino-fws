"""Installing a robot software package: off by default, guarded, backed up,
watched, never retried. Against a 3.9.8 simulator with CNDE."""
from __future__ import annotations

import hashlib
import time

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws.testing.fake_controller import FakeController
from fws.update_install import InstallJob, describe_state, run_install

API = "/api/v1"
PKG = b"fake robot software package " * 1000
SHA = hashlib.sha256(PKG).hexdigest()


@pytest.fixture
def fake():
    f = FakeController.for_release("v3.9.8", jog_start_latency_s=0.05,
                                   transfer_port_delay_s=0.05)
    f.start()
    time.sleep(0.15)
    f.upgrade_to = "v3.9.9"
    yield f
    f.stop()


def _cnde_live():
    """The install's own precondition: a fresh CNDE frame with progress."""
    snap = app_mod.telemetry.snapshot()
    return (snap.get("source") == "cnde" and snap.get("fresh")
            and "software_upgrade_state" in (snap.get("status") or {}))


def _status():
    return app_mod.telemetry.snapshot().get("status") or {}


def _client(fake, tmp_path, enabled=True):
    settings = config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.cnde_port": fake.cnde_port,
        "robot.telemetry_source": "cnde",
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        "features.enable_controller_updates": enabled,
    })
    app_mod.create_app(settings)
    return TestClient(app_mod.app)


def _lease(c):
    r = c.post(f"{API}/control", json={"client_id": "engineer",
                                       "domains": ["config"]})
    assert r.status_code in (200, 201), r.text
    return {"X-FWS-Control-Token": r.json()["token"]}


def _wait(fn, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.1)
    raise AssertionError("timed out")


def _body(**kw):
    return {"package": "fr-3.9.9.tar.gz", "sha256": SHA,
            "confirm_text": "install fr-3.9.9.tar.gz", "arm_disabled": True,
            "reason": "planned upgrade", **kw}


def test_off_by_default(fake, tmp_path):
    with _client(fake, tmp_path, enabled=False) as c:
        r = c.put(f"{API}/system/updates/packages/x.tar.gz", content=PKG)
        assert r.status_code == 403
        assert c.post(f"{API}/system/updates/install",
                      json=_body()).status_code == 403


def test_a_full_install(fake, tmp_path):
    fake.state.enabled = False
    with _client(fake, tmp_path) as c:
        h = _lease(c)
        r = c.put(f"{API}/system/updates/packages/fr-3.9.9.tar.gz",
                  content=PKG, headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["sha256"] == SHA
        _wait(_cnde_live)
        r = c.post(f"{API}/system/updates/install", json=_body(), headers=h)
        assert r.status_code == 200, r.text
        job = _wait(lambda: (j := c.get(f"{API}/system/updates/install")
                             .json()["install"])["done"] and j, 30)
        assert job["ok"] is True, job
        steps = [s["step"] for s in job["steps"]]
        assert steps[0] == "backup" and steps[-1] == "finished"
        assert fake.upgrade_packages["fr-3.9.9.tar.gz"] == PKG
        assert [m for m, *_ in fake.calls].count("SoftwareUpgrade") == 1
        backups = list((tmp_path / "updates" / "backups").iterdir())
        assert {p.name for p in backups[0].iterdir()} == {
            "alldatasource.tar.gz", "fr_user_data.tar.gz"}


@pytest.mark.parametrize("change, status, words", [
    ({"confirm_text": "yes"}, 422, "install fr-3.9.9.tar.gz"),
    ({"arm_disabled": False}, 422, "disable the arm"),
    ({"sha256": "0" * 64}, 409, "sha256"),
    ({"package": "nope.tar.gz", "confirm_text": "install nope.tar.gz"},
     404, "no staged package"),
])
def test_each_guard_refuses(fake, tmp_path, change, status, words):
    fake.state.enabled = False
    with _client(fake, tmp_path) as c:
        h = _lease(c)
        c.put(f"{API}/system/updates/packages/fr-3.9.9.tar.gz", content=PKG,
              headers=h)
        r = c.post(f"{API}/system/updates/install", json=_body(**change),
                   headers=h)
        assert r.status_code == status and words in r.text, r.text
        assert "SoftwareUpgrade" not in [m for m, *_ in fake.calls]


def test_a_running_program_or_an_enabled_arm_refuses(fake, tmp_path):
    with _client(fake, tmp_path) as c:
        h = _lease(c)
        c.put(f"{API}/system/updates/packages/fr-3.9.9.tar.gz", content=PKG,
              headers=h)
        _wait(_cnde_live)
        fake.state.enabled = True
        # Wait for the stream to show the enabled arm before asking, so no
        # request can slip through while the old frame is still current.
        _wait(lambda: _status().get("enabled") == 1)
        r = c.post(f"{API}/system/updates/install", json=_body(), headers=h)
        assert r.status_code == 409
        fake.state.enabled = False
        fake.state.program_state = 2
        _wait(lambda: _status().get("enabled") == 0)
        r = c.post(f"{API}/system/updates/install", json=_body(), headers=h)
        assert r.status_code == 409 and "running" in r.text
        assert "SoftwareUpgrade" not in [m for m, *_ in fake.calls]


def test_without_the_lease_nothing_is_staged(fake, tmp_path):
    with _client(fake, tmp_path) as c:
        r = c.put(f"{API}/system/updates/packages/fr.tar.gz", content=PKG)
        assert r.status_code == 428


def test_bad_names_are_refused(fake, tmp_path):
    with _client(fake, tmp_path) as c:
        h = _lease(c)
        r = c.put(f"{API}/system/updates/packages/..secret", content=PKG,
                  headers=h)
        assert r.status_code == 422


def test_a_failed_install_is_reported_not_retried():
    job = InstallJob("p")
    states = iter([5, 30, -4])
    calls = []
    run_install(job, backup=lambda: {}, upload=lambda: None,
                start=lambda: calls.append(1) or 0,
                progress=lambda: next(states), poll_s=0.01)
    assert job.done and job.ok is False
    assert "did not unpack" in job.steps[-1]["why"]
    assert calls == [1]


def test_a_failed_backup_stops_before_anything_is_sent():
    job = InstallJob("p")
    sent = []

    def bad_backup():
        raise RuntimeError("no archive")
    run_install(job, backup=bad_backup, upload=lambda: sent.append("u"),
                start=lambda: sent.append("s"), progress=lambda: 0)
    assert job.ok is False and sent == []


def test_states_are_explained():
    assert describe_state(42) == "installing, 42%"
    assert "restart" in describe_state(100)
    assert "checksum" in describe_state(-2)
