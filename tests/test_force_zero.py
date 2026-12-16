"""Force sensor drift since the zero (16 Dec: 0.8 N while idle in the air)."""
from __future__ import annotations

import time

from fws import force_zero

J = [0.0, -90.0, 90.0, -90.0, -90.0, 0.0]
R = [0.1, -0.2, -14.0, 0.01, 0.02, 0.0]


def test_no_zero_on_record(tmp_path):
    assert force_zero.drift(force_zero.load(tmp_path), J, R, True,
                            "confirmed")["state"] == "no_zero"


def test_same_pose_small_drift_is_ok_and_large_asks_for_a_new_zero(tmp_path):
    force_zero.record(tmp_path, J, R, "confirmed")
    z = force_zero.load(tmp_path)
    ok = force_zero.drift(z, J, [0.1, -0.2, -14.3, 0, 0, 0], True, "confirmed")
    assert ok["state"] == "ok" and ok["drift_n"] == 0.3
    warn = force_zero.drift(z, J, [0.1, -0.2, -15.2, 0, 0, 0], True, "c")
    assert warn["state"] == "warn" and warn["drift"]["fz"] == -1.2
    re = force_zero.drift(z, J, [0.1, -0.2, -16.5, 0, 0, 0], True, "c")
    assert re["state"] == "rezero" and "zero again" in re["detail"]


def test_another_pose_is_not_comparable(tmp_path):
    force_zero.record(tmp_path, J, R, "confirmed")
    moved = [*J[:4], -60.0, 0.0]
    d = force_zero.drift(force_zero.load(tmp_path), moved, R, True, "c")
    assert d["state"] == "not_comparable" and "30.0 deg" in d["detail"]


def test_a_moving_arm_is_not_comparable(tmp_path):
    force_zero.record(tmp_path, J, R, "confirmed")
    d = force_zero.drift(force_zero.load(tmp_path), J, R, False, "c")
    assert d["state"] == "not_comparable"


def test_the_age_is_reported(tmp_path):
    force_zero.record(tmp_path, J, R, "confirmed")
    time.sleep(0.05)
    d = force_zero.drift(force_zero.load(tmp_path), J, R, True, "c")
    assert d["zero_age_s"] >= 0.0 and d["state"] == "ok"


def test_the_route_answers(fake, tmp_path):
    from fastapi.testclient import TestClient

    from fws import app as app_mod
    from fws import config as config_mod
    settings = config_mod.load(**{
        "robot.ip": fake.host, "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path)})
    app_mod.create_app(settings)
    with TestClient(app_mod.app) as c:
        assert c.get("/api/v1/force/drift").json()["state"] == "no_zero"
        assert c.post("/api/v1/force/zero",
                      json={"confirm": True}).status_code == 200
        time.sleep(0.3)
        d = c.get("/api/v1/force/drift").json()
        assert d["state"] in ("ok", "not_comparable", "unknown"), d
        assert d["zero_age_s"] is not None
