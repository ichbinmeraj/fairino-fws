"""Kept backups, and the approved restore."""
from __future__ import annotations

import io
import json
import tarfile

import pytest
from fastapi.testclient import TestClient

from fws import app as app_mod
from fws import config as config_mod
from fws import snapshots as snapshots_mod
from fws.snapshots import SnapshotError, SnapshotStore, read_tree


@pytest.fixture(autouse=True)
def _no_retry_pause(monkeypatch):
    monkeypatch.setattr(snapshots_mod, "RETRY_PAUSE_S", 0.0)


def _tar(members: dict[str, bytes], mtime: int = 0) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path, body in members.items():
            info = tarfile.TarInfo(path)
            info.size, info.mtime = len(body), mtime
            tar.addfile(info, io.BytesIO(body))
    return buf.getvalue()


USER = "root/web/file/user/"
POINTS = "root/web/file/points/point_table/"


def _fetch(programs: dict[str, bytes], mtime: int = 0, fail: str | None = None):
    def fetch(kind: str) -> bytes:
        if kind == fail:
            raise RuntimeError("not offered on this firmware")
        if kind == "userdata":
            return _tar({USER + n: b for n, b in programs.items()}, mtime)
        return _tar({"cfg/robot.cfg": b"a=1", "cfg/run.log": str(mtime).encode()},
                    mtime)
    return fetch


class TestStore:
    def test_a_backup_lists_every_program_with_its_own_hash(self, tmp_path):
        store = SnapshotStore(tmp_path)
        out = store.take(_fetch({"paint.lua": b"MoveJ()"}), reason="test")
        m = out["manifest"]
        assert out["stored"] and m["complete"]
        assert [p["name"] for p in m["programs"]] == ["paint.lua"]
        assert len(m["programs"][0]["sha256"]) == 64
        assert {f["path"] for f in m["files"]} == {
            "controller/fr_user_data.tar.gz",
            "controller/alldatasource.tar.gz"}
        assert store.verify(out["id"])["intact"]

    def test_an_unchanged_controller_stores_nothing_new(self, tmp_path):
        """The archive bytes differ on every download (tar stamps the time),
        and so does a log file inside it. Neither is a change."""
        store = SnapshotStore(tmp_path)
        first = store.take(_fetch({"paint.lua": b"v1"}, mtime=1), reason="t")
        again = store.take(_fetch({"paint.lua": b"v1"}, mtime=2), reason="t")
        assert again["unchanged"] and not again["stored"]
        assert again["id"] == first["id"]
        assert store.ids() == [first["id"]]
        assert store.manifest(first["id"])["verified_count"] == 2

    def test_an_edited_program_is_a_new_backup_with_a_diff(self, tmp_path):
        store = SnapshotStore(tmp_path)
        store.take(_fetch({"paint.lua": b"v1"}), reason="t")
        out = store.take(_fetch({"paint.lua": b"v2", "new.lua": b"x"}),
                         reason="t")
        assert out["stored"]
        d = out["manifest"]["changes_since_previous"]
        assert d["changed"] == ["userdata:" + USER + "paint.lua"]
        assert d["added"] == ["userdata:" + USER + "new.lua"]

    def test_one_missing_bundle_does_not_lose_the_other(self, tmp_path):
        """A firmware without one of the two bundles still gets the other
        backed up, and the backup says what is missing."""
        store = SnapshotStore(tmp_path)
        out = store.take(_fetch({"a.lua": b"1"}, fail="datasource"),
                         reason="t")
        m = out["manifest"]
        assert out["stored"] and m["complete"] is False
        assert m["missing"][0]["what"] == "datasource"
        assert [p["name"] for p in m["programs"]] == ["a.lua"]
        assert "incomplete" in store.status()["last_error"]

    def test_a_bundle_that_fails_once_is_tried_again(self, tmp_path):
        """One bad transfer is not a firmware that lacks the bundle."""
        store = SnapshotStore(tmp_path)
        good = _fetch({"a.lua": b"1"})
        failed = []

        def fetch(kind):
            if kind == "userdata" and not failed:
                failed.append(kind)
                raise RuntimeError("port 20011 never opened")
            return good(kind)
        out = store.take(fetch, reason="t")
        assert failed and out["manifest"]["complete"]

    def test_incomplete_backups_are_never_the_baseline(self, tmp_path):
        store = SnapshotStore(tmp_path)
        store.take(_fetch({"a.lua": b"1"}, fail="datasource"), reason="t")
        out = store.take(_fetch({"a.lua": b"1"}), reason="t")
        assert out["stored"], "a complete backup must not dedupe against a partial one"

    def test_nothing_at_all_is_an_error(self, tmp_path):
        store = SnapshotStore(tmp_path)

        def fetch(kind):
            raise RuntimeError("controller away")
        with pytest.raises(SnapshotError, match="no backup at all"):
            store.take(fetch, reason="t")
        assert store.ids() == []
        assert "controller away" in store.status()["last_error"]

    def test_retention_drops_the_oldest_and_keeps_pinned(self, tmp_path):
        store = SnapshotStore(tmp_path, keep=2)
        ids = [store.take(_fetch({"a.lua": str(i).encode()}), reason="t",
                          pinned=i == 0)["id"] for i in range(4)]
        assert store.ids() == [ids[0], ids[2], ids[3]]

    def test_verify_finds_a_rotted_file(self, tmp_path):
        store = SnapshotStore(tmp_path)
        snap = store.take(_fetch({"a.lua": b"1"}), reason="t")["id"]
        (tmp_path / "backups" / snap / "controller"
         / "fr_user_data.tar.gz").write_bytes(b"rot")
        v = store.verify(snap)
        assert not v["intact"] and v["problems"][0]["problem"] == "hash differs"

    def test_ids_from_urls_cannot_leave_the_directory(self, tmp_path):
        store = SnapshotStore(tmp_path)
        snap = store.take(_fetch({"a.lua": b"1"}), reason="t")["id"]
        from fws.snapshots import NotFound
        for bad in ("..", "../x", "a/b", ""):
            with pytest.raises(NotFound):
                store.manifest(bad)
        with pytest.raises(NotFound):
            store.file(snap, "../status.json")

    def test_read_tree_hashes_members(self):
        tree = read_tree(_tar({"a": b"1", "b": b"22"}))
        assert [(e["path"], e["bytes"]) for e in tree] == [("a", 1), ("b", 2)]


# ---------------------------------------------------------------- routes
def _settings(fake, tmp_path, **extra):
    return config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        **extra,
    })


@pytest.fixture
def client(fake, tmp_path):
    app_mod.create_app(_settings(fake, tmp_path))
    with TestClient(app_mod.app) as c:
        app_mod.control._leases.clear()
        yield c
        app_mod.control._leases.clear()


def _code(tmp_path) -> str:
    return json.loads((tmp_path / "backups" / "restore-approval.json")
                      .read_text())["approval_code"]


def _restore_body(plan, tmp_path, **over):
    return {"plan_id": plan["plan_id"], "approval_code": _code(tmp_path),
            "approved_by": "Meri", "reason": "bad edit on the pendant",
            "confirm": True, **over}


class TestBackupRoutes:
    def test_take_list_and_download(self, client, fake):
        fake.files["paint.lua"] = b"-- v1"
        fake.point_tables["cell.db"] = b"points"
        r = client.post("/api/v1/backups", json={"reason": "first"})
        assert r.status_code == 201, r.text
        snap = r.json()
        assert snap["stored"] and snap["manifest"]["complete"]
        assert "tree" not in snap["manifest"]

        listing = client.get("/api/v1/backups").json()
        assert listing["backups"][0]["id"] == snap["id"]
        assert listing["backups"][0]["programs"] == 1
        assert listing["backups"][0]["point_tables"] == 1
        assert listing["schedule"]["enabled"] is False

        r = client.get(f"/api/v1/backups/{snap['id']}/files/"
                       "controller/fr_user_data.tar.gz")
        assert r.status_code == 200
        names = [e["path"] for e in read_tree(r.content)]
        assert "root/web/file/user/paint.lua" in names
        assert len(r.headers["x-content-sha256"]) == 64

        p = client.get(f"/api/v1/backups/{snap['id']}/programs/paint.lua")
        assert p.json()["content"] == "-- v1"
        full = client.get(f"/api/v1/backups/{snap['id']}",
                          params={"tree": True}).json()
        assert "userdata" in full["tree"]

    def test_the_tool_table_and_force_settings_are_kept(self, client, fake):
        """Not in the vendor archive, and reset by the FR20's upgrade to
        3.9.8: the gateway keeps its own copy with every backup."""
        snap = client.post("/api/v1/backups", json={"reason": "x"}).json()
        r = client.get(f"/api/v1/backups/{snap['id']}/files/"
                       "gateway/controller_setup.json")
        assert r.status_code == 200, r.text
        setup = r.json()
        assert setup["active_tool"] == 1
        assert setup["active_tool_offset"] is not None
        assert "ft_config" in setup and "tool_slots" in setup

    def test_a_second_backup_of_the_same_state_is_not_stored(self, client, fake):
        fake.files["paint.lua"] = b"-- v1"
        a = client.post("/api/v1/backups").json()
        b = client.post("/api/v1/backups").json()
        assert b["unchanged"] and b["id"] == a["id"]

    def test_a_backup_writes_nothing_to_the_controller(self, client, fake):
        fake.files["paint.lua"] = b"-- v1"
        client.post("/api/v1/backups")
        called = {name for name, _ in fake.calls}
        assert not called & {"FileUpload", "LuaUpLoadUpdate", "FileDelete",
                             "PointTableUpload", "PointTableSwitch"}

    def test_refused_while_a_program_runs_unless_asked(self, client, fake):
        fake.state.program_state = 2
        assert client.post("/api/v1/backups").status_code == 409
        r = client.post("/api/v1/backups", json={"while_running": True})
        assert r.status_code == 201

    def test_taking_a_backup_is_audited(self, client, fake):
        client.post("/api/v1/backups")
        actions = [e["action"] for e in
                   client.get("/api/v1/events").json()["events"]]
        assert "backup.snapshot" in actions

    def test_unknown_backup_and_file_are_404(self, client, fake):
        assert client.get("/api/v1/backups/20200101-000000").status_code == 404
        snap = client.post("/api/v1/backups").json()["id"]
        assert client.get(
            f"/api/v1/backups/{snap}/files/manifest.json").status_code == 404
        assert client.get(
            f"/api/v1/backups/{snap}/files/..%2Fstatus.json").status_code == 404

    def test_diff_between_two_backups(self, client, fake):
        fake.files["paint.lua"] = b"-- v1"
        client.post("/api/v1/backups")
        fake.files["paint.lua"] = b"-- v2"
        b = client.post("/api/v1/backups", json={"force": True}).json()
        d = client.get(f"/api/v1/backups/{b['id']}/diff").json()
        assert d["changed"] == ["userdata:root/web/file/user/paint.lua"]

    def test_pin(self, client, fake):
        snap = client.post("/api/v1/backups").json()["id"]
        r = client.put(f"/api/v1/backups/{snap}/pin", json={"pinned": True})
        assert r.json()["pinned"] is True
        assert client.get(f"/api/v1/backups/{snap}").json()["pinned"] is True


class TestOneArchiveAtATime:
    def test_two_transfers_started_together_both_get_their_own_archive(
            self, fake):
        """The controller prepares one archive at a time. Callers use their
        own drivers, so nothing but this lock orders them."""
        import threading

        from fws.backup import download_backup
        from fws.driver import RobotDriver

        fake.files["paint.lua"] = b"-- v1"
        results: dict[str, object] = {}

        def run(kind):
            d = RobotDriver(fake.host, timeout=10.0, port=fake.rpc_port,
                            upload_port=fake.upload_port,
                            download_port=fake.download_port)
            try:
                results[kind] = read_tree(download_backup(d, kind)["content"])
            except Exception as e:
                results[kind] = e

        for _ in range(5):
            threads = [threading.Thread(target=run, args=(k,))
                       for k in ("userdata", "datasource")]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert [e["path"] for e in results["userdata"]] == [
                "root/web/file/robotcfg/ex_device.config",
                "root/web/file/user/paint.lua"], results["userdata"]
            assert [e["path"] for e in results["datasource"]] == [
                "datasource/simulated.json"], results["datasource"]


class TestSchedule:
    def test_off_by_default(self, client):
        assert app_mod.scheduled_backup() == "not due"

    def test_runs_when_due_then_waits(self, fake, tmp_path):
        app_mod.create_app(_settings(fake, tmp_path,
                                     **{"backup.enabled": True}))
        fake.files["paint.lua"] = b"-- v1"
        assert app_mod.scheduled_backup() == "stored"
        assert app_mod.scheduled_backup() == "not due"
        st = app_mod.snapshots.status()
        assert app_mod.backup_due(st["last_attempt_at"] + 25 * 3600)
        assert not app_mod.backup_due(st["last_attempt_at"] + 3 * 3600)

    def test_skips_while_a_program_runs(self, fake, tmp_path):
        app_mod.create_app(_settings(fake, tmp_path,
                                     **{"backup.enabled": True}))
        fake.state.program_state = 2
        assert app_mod.scheduled_backup().startswith("skipped")
        assert app_mod.snapshots.ids() == []
        fake.state.program_state = 1
        assert app_mod.scheduled_backup() == "stored"

    def test_a_failure_is_retried_within_the_hour(self, fake, tmp_path):
        app_mod.create_app(_settings(fake, tmp_path,
                                     **{"backup.enabled": True}))
        fake.fail_once("DataPackageDownloadPrepare", times=5)
        fake.fail_once("AllDataSourceDownloadPrepare", times=5)
        assert app_mod.scheduled_backup().startswith("failed")
        last = app_mod.snapshots.status()["last_attempt_at"]
        assert not app_mod.backup_due(last + 600)
        assert app_mod.backup_due(last + 3700)


class TestRestore:
    def _backup_then_edit(self, client, fake):
        fake.files["paint.lua"] = b"-- good"
        fake.files["other.lua"] = b"-- untouched"
        fake.point_tables["cell.db"] = b"good points"
        r = client.post("/api/v1/backups")
        assert r.status_code == 201, r.text
        snap = r.json()["id"]
        fake.files["paint.lua"] = b"-- broken edit"
        return snap

    def test_a_plan_shows_what_would_change_and_changes_nothing(
            self, client, fake, tmp_path):
        snap = self._backup_then_edit(client, fake)
        r = client.post(f"/api/v1/backups/{snap}/restore/plan",
                        json={"everything": True})
        assert r.status_code == 200, r.text
        plan = r.json()
        by = {s["name"]: s for s in plan["steps"]}
        assert by["paint.lua"]["writes"] is True
        assert "OVERWRITE" in by["paint.lua"]["action"]
        assert by["other.lua"]["writes"] is False
        assert by["cell.db"]["writes"] is False
        assert plan["writes"] == 1
        assert fake.files["paint.lua"] == b"-- broken edit"
        code = _code(tmp_path)
        assert len(code) == 6
        assert code not in json.dumps(plan), (
            "the code must only exist on the host")

    def test_an_approved_restore_puts_the_program_back(
            self, client, fake, tmp_path):
        snap = self._backup_then_edit(client, fake)
        plan = client.post(f"/api/v1/backups/{snap}/restore/plan",
                           json={"programs": ["paint.lua"]}).json()
        r = client.post(f"/api/v1/backups/{snap}/restore",
                        json=_restore_body(plan, tmp_path))
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["ok"] and out["read_back"] == "confirmed"
        assert fake.files["paint.lua"] == b"-- good"
        assert fake.files["other.lua"] == b"-- untouched"
        # The state that was overwritten is itself kept, and pinned.
        before = client.get(
            f"/api/v1/backups/{out['state_before_restore']}").json()
        assert before["pinned"] is True
        kept = client.get(f"/api/v1/backups/{out['state_before_restore']}"
                          "/programs/paint.lua").json()
        assert kept["content"] == "-- broken edit"
        actions = [e["action"] for e in
                   client.get("/api/v1/events").json()["events"]]
        assert "backup.restore" in actions
        assert not (tmp_path / "backups" / "restore-approval.json").exists()

    def test_a_point_table_is_restored_through_its_own_framing(
            self, client, fake, tmp_path):
        snap = self._backup_then_edit(client, fake)
        fake.point_tables["cell.db"] = b"moved points"
        plan = client.post(f"/api/v1/backups/{snap}/restore/plan",
                           json={"point_tables": ["cell.db"]}).json()
        assert any("restored positions" in w for w in plan["warnings"])
        r = client.post(f"/api/v1/backups/{snap}/restore",
                        json=_restore_body(plan, tmp_path))
        assert r.status_code == 200, r.text
        assert fake.point_tables["cell.db"] == b"good points"

    def test_a_wrong_code_is_refused_and_three_cancel_the_plan(
            self, client, fake, tmp_path):
        snap = self._backup_then_edit(client, fake)
        plan = client.post(f"/api/v1/backups/{snap}/restore/plan",
                           json={"programs": ["paint.lua"]}).json()
        good = _code(tmp_path)
        wrong = "000000" if good != "000000" else "111111"
        for _ in range(3):
            r = client.post(f"/api/v1/backups/{snap}/restore",
                            json=_restore_body(plan, tmp_path,
                                               approval_code=wrong))
            assert r.status_code == 403
        r = client.post(f"/api/v1/backups/{snap}/restore",
                        json=_restore_body(plan, tmp_path,
                                           approval_code=good))
        assert r.status_code == 404, "the plan is gone after three wrong codes"
        assert fake.files["paint.lua"] == b"-- broken edit"

    def test_each_restore_needs_its_own_approval(self, client, fake, tmp_path):
        snap = self._backup_then_edit(client, fake)
        plan = client.post(f"/api/v1/backups/{snap}/restore/plan",
                           json={"programs": ["paint.lua"]}).json()
        body = _restore_body(plan, tmp_path)
        assert client.post(f"/api/v1/backups/{snap}/restore",
                           json=body).status_code == 200
        fake.files["paint.lua"] = b"-- broken again"
        assert client.post(f"/api/v1/backups/{snap}/restore",
                           json=body).status_code == 404
        assert fake.files["paint.lua"] == b"-- broken again"

    def test_needs_confirm_who_and_why(self, client, fake, tmp_path):
        snap = self._backup_then_edit(client, fake)
        plan = client.post(f"/api/v1/backups/{snap}/restore/plan",
                           json={"programs": ["paint.lua"]}).json()
        url = f"/api/v1/backups/{snap}/restore"
        assert client.post(url, json=_restore_body(
            plan, tmp_path, confirm=False)).status_code == 400
        assert client.post(url, json=_restore_body(
            plan, tmp_path, approved_by="")).status_code == 422
        assert client.post(url, json=_restore_body(
            plan, tmp_path, reason="x")).status_code == 422
        assert fake.files["paint.lua"] == b"-- broken edit"

    def test_refused_while_a_program_runs(self, client, fake, tmp_path):
        snap = self._backup_then_edit(client, fake)
        plan = client.post(f"/api/v1/backups/{snap}/restore/plan",
                           json={"programs": ["paint.lua"]}).json()
        fake.state.program_state = 2
        r = client.post(f"/api/v1/backups/{snap}/restore",
                        json=_restore_body(plan, tmp_path))
        assert r.status_code == 409
        assert fake.files["paint.lua"] == b"-- broken edit"

    def test_refused_when_the_controller_changed_after_the_plan(
            self, client, fake, tmp_path):
        snap = self._backup_then_edit(client, fake)
        plan = client.post(f"/api/v1/backups/{snap}/restore/plan",
                           json={"programs": ["paint.lua"]}).json()
        fake.files["paint.lua"] = b"-- someone fixed it by hand"
        r = client.post(f"/api/v1/backups/{snap}/restore",
                        json=_restore_body(plan, tmp_path))
        assert r.status_code == 409
        assert r.json()["detail"]["changed"] == ["program paint.lua"]
        assert fake.files["paint.lua"] == b"-- someone fixed it by hand"

    def test_refused_from_a_damaged_backup(self, client, fake, tmp_path):
        snap = self._backup_then_edit(client, fake)
        (tmp_path / "backups" / snap / "controller"
         / "fr_user_data.tar.gz").write_bytes(b"rot")
        r = client.post(f"/api/v1/backups/{snap}/restore/plan",
                        json={"programs": ["paint.lua"]})
        assert r.status_code == 409 and "damaged" in r.json()["detail"]

    def test_unknown_names_and_empty_plans_are_refused(self, client, fake):
        snap = self._backup_then_edit(client, fake)
        url = f"/api/v1/backups/{snap}/restore/plan"
        assert client.post(url, json={"programs": ["nope.lua"]}
                           ).status_code == 422
        assert client.post(url, json={}).status_code == 422

    def test_can_be_switched_off(self, fake, tmp_path):
        app_mod.create_app(_settings(
            fake, tmp_path, **{"backup.restore_enabled": False}))
        with TestClient(app_mod.app) as c:
            snap = c.post("/api/v1/backups").json()["id"]
            r = c.post(f"/api/v1/backups/{snap}/restore/plan",
                       json={"everything": True})
            assert r.status_code == 403

    def test_needs_both_locks_when_leases_are_required(self, fake, tmp_path):
        app_mod.create_app(_settings(
            fake, tmp_path, **{"safety.require_lease_for_writes": True}))
        with TestClient(app_mod.app) as c:
            app_mod.control._leases.clear()
            fake.files["paint.lua"] = b"-- good"
            snap = c.post("/api/v1/backups").json()["id"]
            fake.files["paint.lua"] = b"-- bad"
            plan = c.post(f"/api/v1/backups/{snap}/restore/plan",
                          json={"programs": ["paint.lua"]}).json()
            body = _restore_body(plan, tmp_path)
            url = f"/api/v1/backups/{snap}/restore"
            assert c.post(url, json=body).status_code == 428
            token = c.post("/api/v1/control", json={
                "client_id": "meri", "domains": ["config", "program"]}
            ).json()["token"]
            r = c.post(url, json=body,
                       headers={"X-FWS-Control-Token": token})
            assert r.status_code == 200, r.text
            assert fake.files["paint.lua"] == b"-- good"
            app_mod.control._leases.clear()
        app_mod.control.require_lease = False
