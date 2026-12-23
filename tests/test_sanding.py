"""Sanding: the process model, its checks, and the one output it switches.

The properties pinned here are the ones a wrong answer would hide: removal
follows pressure x speed x time and not force alone, a recipe with no
hardware behind it is blocked instead of assumed fine, a flat force signal is
called dead instead of "0 N", and the sander only starts when a stop would
switch it off again.
"""
from __future__ import annotations

import itertools
import math
import time
import types

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from fws import app as app_mod
from fws import config as config_mod
from fws import sanding as m
from fws.sanding import Panel, SandingHardware, SandingRecipe, SandingStore


def _hw(**over):
    base = dict(compliance="active_flange", device="test flange",
                force_min_n=5, force_max_n=100, stroke_mm=35,
                tool_mass_kg=5.2, robot_payload_kg=20,
                pad_diameter_mm=127, orbit_mm=5,
                speed_min_rpm=1000, speed_max_rpm=10000,
                sander_output={"kind": "digital", "index": 3},
                extraction_input=2)
    return SandingHardware(**{**base, **over})


def _recipe(**over):
    base = dict(grit=180, force_n=20, force_abort_n=40,
                sander_speed_rpm=8000, feed_mm_s=50, disc_life_m=120)
    return SandingRecipe(**{**base, **over})


def _ids(findings, level=None):
    return {f["id"] for f in findings if level in (None, f["level"])}


class TestTheModel:
    def test_removal_follows_pressure_speed_and_time(self):
        hw, base = _hw(), m.derive(_recipe(), _hw())["removal_index"]
        twice = lambda **kw: m.derive(_recipe(**kw), hw)["removal_index"]  # noqa: E731
        assert twice(force_n=40, force_abort_n=80) == pytest.approx(2 * base, rel=1e-3)
        assert twice(feed_mm_s=25) == pytest.approx(2 * base, rel=1e-3)
        assert twice(passes=2) == pytest.approx(2 * base, rel=1e-3)
        assert twice(sander_speed_rpm=4000) == pytest.approx(base / 2, rel=1e-3)

    def test_the_numbers_are_the_physics(self):
        d = m.derive(_recipe(), _hw())
        area_mm2 = math.pi * 63.5 ** 2
        assert d["pressure_kpa"] == pytest.approx(20 / area_mm2 * 1000, abs=1e-3)
        # random orbital: every grain runs the 5 mm orbit circle
        assert d["abrasive_speed_m_s"] == pytest.approx(
            math.pi * 5 * 8000 / 60 / 1000, abs=1e-3)
        assert d["stepover_mm"] == 63.5 and d["coverage_per_pass"] == 2

    def test_depth_is_not_predicted_until_calibrated(self):
        hw, r = _hw(), _recipe()
        assert m.derive(r, hw)["estimated_removal_um"] is None
        k = m.calibrate(r, hw, 12.0)
        cal = r.model_copy(update={"preston_k": k})
        assert m.derive(cal, hw)["estimated_removal_um"] == pytest.approx(12.0)
        double = cal.model_copy(update={"passes": 2})
        assert m.derive(double, hw)["estimated_removal_um"] == pytest.approx(24.0)

    def test_the_abort_must_sit_above_the_working_band(self):
        with pytest.raises(ValidationError, match="force_abort_n"):
            _recipe(force_n=20, force_tolerance_n=3, force_abort_n=23)

    def test_the_hash_names_the_parameters(self):
        assert m.recipe_hash(_recipe()) == m.recipe_hash(_recipe())
        assert m.recipe_hash(_recipe()) != m.recipe_hash(_recipe(feed_mm_s=51))


class TestChecks:
    def test_no_hardware_blocks_everything(self):
        f = m.check(_recipe(), SandingHardware())
        assert _ids(f, "block") == {"hardware.undecided"}

    def test_a_good_recipe_on_a_flange_is_clear(self):
        assert not m.blocked(m.check(_recipe(), _hw()))

    def test_force_and_speed_outside_the_device_block(self):
        f = m.check(_recipe(force_n=150, force_abort_n=200,
                            sander_speed_rpm=12000), _hw())
        assert {"force.out_of_range", "speed.out_of_range"} <= _ids(f, "block")

    def test_arm_force_control_needs_a_proven_program(self):
        hw = _hw(compliance="robot_ft", stroke_mm=0)
        f = m.check(_recipe(force_n=8, force_abort_n=30, feed_mm_s=120), hw)
        assert "force.program_unproven" in _ids(f, "block")
        assert {"force.inside_arm_error_band",
                "feed.fast_for_arm_force_control"} <= _ids(f, "warn")
        proven = hw.model_copy(update={"force_program": m.ProvenForceProgram(
            by="me", firmware="v3.8.1.1", program="sand_test.lua",
            max_force_n=15)})
        assert "force.program_unproven" not in _ids(m.check(_recipe(
            force_n=12, force_abort_n=30), proven))
        assert "force.above_proven" in _ids(m.check(_recipe(), proven), "block")

    def test_a_passive_device_says_what_gravity_does(self):
        f = m.check(_recipe(), _hw(compliance="passive"))
        msg = next(x["message"] for x in f
                   if x["id"] == "force.gravity_not_compensated")
        assert "102 N" in msg          # 2 x 5.2 kg x g

    def test_payload_counts_the_abort_force(self):
        f = m.check(_recipe(), _hw(tool_mass_kg=18))
        assert "payload.exceeded" in _ids(f, "block")

    def test_an_unnamed_sander_output_blocks(self):
        f = m.check(_recipe(), _hw(sander_output=None))
        assert "sander.output_unnamed" in _ids(f, "block")

    def test_a_speed_that_is_not_a_preset_blocks(self):
        hw = _hw(speed_control="presets", speed_select_outputs=[4, 5],
                 speed_presets_rpm=[4000, 6000, 8000])
        assert not m.blocked(m.check(_recipe(), hw))
        f = m.check(_recipe(sander_speed_rpm=7000), hw)
        assert "speed.not_selectable" in _ids(f, "block")


class TestSpeedCommand:
    def test_presets_are_binary_on_the_select_outputs(self):
        hw = _hw(speed_control="presets", speed_select_outputs=[4, 5],
                 speed_presets_rpm=[4000, 6000, 8000])
        assert hw.speed_command(4000)["digital"] == {4: 0, 5: 0}
        assert hw.speed_command(6000)["digital"] == {4: 1, 5: 0}
        assert hw.speed_command(8000)["digital"] == {4: 0, 5: 1}

    def test_analog_scales_across_the_range(self):
        hw = _hw(speed_control="analog", speed_output=1)
        assert hw.speed_command(1000)["analog"] == {1: 0.0}
        assert hw.speed_command(5500)["analog"] == {1: 50.0}
        with pytest.raises(m.SandingError):
            hw.speed_command(500)

    def test_too_many_presets_for_the_outputs_is_refused(self):
        with pytest.raises(ValidationError, match="do not fit"):
            _hw(speed_control="presets", speed_select_outputs=[4],
                speed_presets_rpm=[1, 2, 3])

    def test_one_output_cannot_do_two_jobs(self):
        with pytest.raises(ValidationError, match="named twice"):
            _hw(speed_control="presets", speed_select_outputs=[3],
                speed_presets_rpm=[4000, 8000])


class TestThePlan:
    def test_the_whole_panel_is_covered(self):
        p = m.plan(_recipe(), _hw(), Panel(length_mm=1000, width_mm=500))
        ys = sorted({s["from_mm"][1] for s in p["strokes"]})
        assert ys[0] == 63.5 and ys[-1] == 436.5
        assert max(b - a for a, b in itertools.pairwise(ys)) <= 63.5 + 1e-6
        assert all(63.5 <= s["from_mm"][0] <= 936.5 for s in p["strokes"])
        assert p["is_a_program"] is False

    def test_strokes_alternate_direction(self):
        s = m.plan(_recipe(), _hw(), Panel(length_mm=1000, width_mm=500))["strokes"]
        assert s[0]["to_mm"][0] == s[1]["from_mm"][0]

    def test_edge_strokes_run_at_reduced_force(self):
        s = m.plan(_recipe(), _hw(), Panel(length_mm=1000, width_mm=500))["strokes"]
        assert s[0]["edge"] and s[-1]["edge"] and not s[1]["edge"]
        assert s[0]["force_n"] == 12 and s[1]["force_n"] == 20

    def test_time_and_discs_follow_the_path(self):
        p = m.plan(_recipe(disc_life_m=3), _hw(),
                   Panel(length_mm=1000, width_mm=500))
        assert p["sanding_time_s"] == pytest.approx(
            p["sanding_path_m"] * 1000 / 50, abs=0.1)
        assert p["discs_needed"] == math.ceil(p["sanding_path_m"] / 3)

    def test_cross_turns_the_second_pass(self):
        s = m.plan(_recipe(passes=2, pattern="cross"), _hw(),
                   Panel(length_mm=1000, width_mm=500))["strokes"]
        second = next(x for x in s if x["pass"] == 2)
        assert second["from_mm"][0] == second["to_mm"][0]      # runs along y

    def test_a_panel_smaller_than_the_pad_is_refused(self):
        with pytest.raises(m.SandingError, match="smaller than the pad"):
            m.plan(_recipe(), _hw(), Panel(length_mm=100, width_mm=500))


class TestForceTraces:
    def test_a_trace_that_settles_is_held(self):
        trace = [0, 8, 16, 23, 21, 20.5] + [20.0] * 40
        r = m.evaluate_trace(trace, 0.1, 20, 2, abort_n=40)
        assert r["held"] and r["settle_time_s"] == pytest.approx(0.4)
        assert r["overshoot_n"] == 3 and r["steady_error_n"] == pytest.approx(
            0.035, abs=0.01)

    def test_a_trace_that_leaves_the_band_at_the_end_is_not(self):
        r = m.evaluate_trace([20.0] * 20 + [30.0], 0.1, 20, 2)
        assert not r["held"] and r["settle_time_s"] is None

    def test_passing_the_abort_is_never_held(self):
        r = m.evaluate_trace([20, 45] + [20.0] * 10, 0.1, 20, 2, abort_n=40)
        assert r["abort_exceeded"] and not r["held"]

    def test_identical_samples_are_a_dead_sensor_not_zero_newtons(self):
        flat = [[0.0, 0.0, 0.0012, 0, 0, 0]] * 40
        assert m.signal_state(flat, 4.0)["state"] == "flat"
        noisy = [[0.0, 0.0, 0.001 * i, 0, 0, 0] for i in range(40)]
        assert m.signal_state(noisy, 4.0)["state"] == "alive"
        assert m.signal_state(flat[:3], 0.3)["state"] == "unknown"

    def test_exact_zeros_are_a_sensor_switched_off(self):
        """The FR20 after its upgrade to 3.9.8: F/T settings back to
        defaults, sensor inactive, every value exactly 0."""
        off = [[0.0] * 6] * 40
        r = m.signal_state(off, 4.0)
        assert r["state"] == "off" and "NOT the same as no contact" in r["detail"]


class TestTheStore:
    def test_everything_survives_a_restart(self, tmp_path):
        a = SandingStore(tmp_path / "sanding.json")
        a.set_hardware(_hw())
        a.save_recipe("primer", _recipe(), reason="first", actor="t")
        a.change_disc(180)
        a.add_disc_usage(12.5, 250)
        b = SandingStore(tmp_path / "sanding.json")
        assert b.hardware().compliance == "active_flange"
        assert b.recipe("primer")["hash"] == m.recipe_hash(_recipe())
        assert b.disc()["used_m"] == 12.5 and b.disc()["runs"] == 1
        assert not list(tmp_path.glob(".sanding-*.tmp"))

    def test_a_recipe_is_not_replaced_by_accident(self, tmp_path):
        s = SandingStore(tmp_path / "sanding.json")
        s.save_recipe("primer", _recipe(), reason="first", actor="t")
        with pytest.raises(m.SandingError, match="already exists"):
            s.save_recipe("primer", _recipe(feed_mm_s=60), reason="x", actor="t")
        e = s.save_recipe("primer", _recipe(feed_mm_s=60), reason="faster",
                          actor="t", overwrite=True)
        assert e["revision"] == 2

    def test_usage_needs_a_disc(self, tmp_path):
        s = SandingStore(tmp_path / "sanding.json")
        with pytest.raises(m.SandingError, match="no disc"):
            s.add_disc_usage(1, 1)

    def test_a_corrupt_file_starts_empty_and_says_so(self, tmp_path):
        (tmp_path / "sanding.json").write_text("{nope")
        s = SandingStore(tmp_path / "sanding.json")
        assert s.health()["load_error"] and s.recipes() == []


# ------------------------------------------------------------------- HTTP
P = "/api/v1/sanding"


def _client(fake, tmp_path, safe_outputs=(), **over):
    settings = config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
        "server.data_dir": str(tmp_path),
        # the shipping default; the suite's conftest relaxes it for old tests
        "safety.require_lease_for_writes": True,
        **over,
    })
    settings.safety.safe_outputs = tuple(
        config_mod.SafeOutput(kind="digital", index=i, name="sander")
        for i in safe_outputs)
    app_mod.create_app(settings)
    return TestClient(app_mod.app)


def _lease(c, *domains):
    r = c.post("/api/v1/control", json={"client_id": "test",
                                        "domains": list(domains)})
    assert r.status_code == 201, r.text
    return {"X-FWS-Control-Token": r.json()["token"]}


def _setup(c, **hw_over):
    h = _lease(c, "config", "motion")
    r = c.put(f"{P}/hardware", headers=h, json={
        "hardware": _hw(**hw_over).model_dump(), "confirm": True,
        "reason": "test setup"})
    assert r.status_code == 200, r.text
    return h


def _first_command(fake):
    """The first thing sent that was not a read. The simulator records
    three reads beside the commands, and a read made on another thread is
    not part of the stop."""
    return next(c for c in fake.calls if not c[0].startswith("Get"))


class TestRoutes:
    def test_the_page_loads_without_a_key_and_the_data_does_not(
            self, fake, tmp_path):
        keyfile = tmp_path / "keys"
        keyfile.write_text("secret-key panel\n")
        c = _client(fake, tmp_path, **{"auth.api_keys_file": str(keyfile)})
        page = c.get("/ui/sanding")
        assert page.status_code == 200 and "<html" in page.text.lower()
        assert "secret-key" not in page.text
        assert c.get(P).status_code == 401
        assert c.get(P, headers={"X-API-Key": "secret-key"}).status_code == 200

    def test_a_fresh_cell_is_not_ready_and_says_why(self, fake, tmp_path):
        c = _client(fake, tmp_path)
        r = c.get(f"{P}/readiness").json()
        assert r["ready"] is False
        states = {i["id"]: i["state"] for i in r["items"]}
        assert states["hardware"] == "blocked"
        assert states["sander_output"] == "blocked"

    def test_changes_need_a_lease_and_a_reason(self, fake, tmp_path):
        c = _client(fake, tmp_path)
        body = {"recipe": _recipe().model_dump(), "reason": "first recipe"}
        assert c.put(f"{P}/recipes/primer", json=body).status_code == 428
        h = _lease(c, "config")
        assert c.put(f"{P}/recipes/primer", headers=h, json={
            "recipe": _recipe().model_dump(), "reason": "x"}).status_code == 422
        r = c.put(f"{P}/recipes/primer", headers=h, json=body)
        assert r.status_code == 200 and r.json()["revision"] == 1
        assert r.json()["blocked"] is True       # no hardware yet
        log = c.get("/api/v1/events?action=sanding").json()
        assert "first recipe" in str(log)

    def test_recipe_check_plan_and_calibration(self, fake, tmp_path):
        c = _client(fake, tmp_path)
        h = _setup(c)
        draft = c.post(f"{P}/recipes/check",
                       json={"recipe": _recipe().model_dump()}).json()
        assert draft["blocked"] is False and draft["derived"]["stepover_mm"] == 63.5
        c.put(f"{P}/recipes/primer", headers=h, json={
            "recipe": _recipe().model_dump(), "reason": "first recipe"})
        plan = c.get(f"{P}/recipes/primer/plan?length_mm=1000&width_mm=500")
        assert plan.status_code == 200 and plan.json()["stroke_count"] == 7
        cal = c.post(f"{P}/recipes/primer/calibrate", headers=h, json={
            "measured_um": 15, "reason": "gauge reading on test panel"})
        assert cal.json()["derived"]["estimated_removal_um"] == pytest.approx(15)
        assert cal.json()["revision"] == 2

    def test_disc_life_counts_down_and_flags_the_change(self, fake, tmp_path):
        c = _client(fake, tmp_path)
        h = _setup(c)
        c.put(f"{P}/recipes/primer", headers=h, json={
            "recipe": _recipe(disc_life_m=10).model_dump(),
            "reason": "first recipe"})
        assert c.post(f"{P}/disc/usage", headers=h,
                      json={"metres": 1, "seconds": 20}).status_code == 409
        c.post(f"{P}/disc/change", headers=h, json={"grit": 180})
        d = c.post(f"{P}/disc/usage", headers=h,
                   json={"metres": 6, "seconds": 120}).json()
        assert d["remaining_m"] == 4 and not d["change_due"]
        d = c.post(f"{P}/disc/usage", headers=h,
                   json={"metres": 5, "seconds": 100}).json()
        assert d["change_due"]

    def test_force_reading_carries_its_age_and_signal(self, fake, tmp_path):
        with _client(fake, tmp_path) as c:
            deadline = time.time() + 15
            while time.time() < deadline:
                r = c.get(f"{P}/force").json()
                if r["signal"]["state"] in ("flat", "off"):
                    break
                time.sleep(0.2)
            # the simulator's force is exactly zero: a sensor switched off,
            # not "0 N"
            assert r["signal"]["state"] == "off" and r["usable"] is False
            assert r["age_s"] is not None and r["gravity_compensated"] is False

    def test_trace_evaluation(self, fake, tmp_path):
        c = _client(fake, tmp_path)
        r = c.post(f"{P}/force/evaluate", json={
            "forces_n": [0, 10, 19] + [20] * 20, "dt_s": 0.1,
            "setpoint_n": 20, "tolerance_n": 2})
        assert r.json()["held"] is True


class TestTheSander:
    def test_it_will_not_start_unless_a_stop_would_switch_it_off(
            self, fake, tmp_path):
        c = _client(fake, tmp_path)                 # no safe outputs
        h = _setup(c, extraction_input=None)
        r = c.post(f"{P}/sander/on", headers=h, json={"confirm": True})
        assert r.status_code == 409 and "safe_outputs" in r.text
        assert not [x for x in fake.calls if x[0] == "SetDO"]

    def test_it_needs_the_motion_lease_and_a_confirmation(self, fake, tmp_path):
        c = _client(fake, tmp_path, safe_outputs=(3,))
        _setup(c, extraction_input=None)
        assert c.post(f"{P}/sander/on",
                      json={"confirm": True}).status_code in (423, 428)
        c2 = _client(fake, tmp_path, safe_outputs=(3,))
        h = _lease(c2, "motion")
        assert c2.post(f"{P}/sander/on", headers=h,
                       json={}).status_code == 422
        assert not [x for x in fake.calls if x[0] == "SetDO"]

    def test_it_will_not_start_without_proven_extraction(self, fake, tmp_path):
        c = _client(fake, tmp_path, safe_outputs=(3,))
        h = _setup(c)                               # extraction on DI 2, off
        r = c.post(f"{P}/sander/on", headers=h, json={"confirm": True})
        assert r.status_code == 409 and "extraction" in r.text
        assert not [x for x in fake.calls if x[0] == "SetDO"]

    def test_speed_is_selected_before_the_sander_runs(self, fake, tmp_path):
        c = _client(fake, tmp_path, safe_outputs=(3,))
        h = _setup(c, extraction_input=None, speed_control="presets",
                   speed_select_outputs=[4, 5],
                   speed_presets_rpm=[4000, 6000, 8000])
        assert c.post(f"{P}/sander/on", headers=h, json={
            "confirm": True, "speed_rpm": 7000}).status_code == 422
        r = c.post(f"{P}/sander/on", headers=h,
                   json={"confirm": True, "speed_rpm": 8000})
        assert r.status_code == 200, r.text
        dos = [tuple(x[1][:2]) for x in fake.calls if x[0] == "SetDO"]
        assert dos == [(4, 0), (5, 1), (3, 1)]
        assert c.get(f"{P}/sander").json()["last_command"]["commanded"] == "on"

    def test_off_is_never_gated(self, fake, tmp_path):
        c = _client(fake, tmp_path, safe_outputs=(3,))
        h = _setup(c, extraction_input=None)
        c.post(f"{P}/sander/on", headers=h, json={"confirm": True})
        r = c.post(f"{P}/sander/off")              # no lease, no confirm
        assert r.status_code == 200 and r.json()["result"] == "ok"
        dos = [tuple(x[1][:2]) for x in fake.calls if x[0] == "SetDO"]
        assert dos[-1] == (3, 0)

    def test_the_gateway_stop_switches_it_off_first(self, fake, tmp_path):
        c = _client(fake, tmp_path, safe_outputs=(3,))
        h = _setup(c, extraction_input=None)
        c.post(f"{P}/sander/on", headers=h, json={"confirm": True})
        fake.calls.clear()
        assert c.post("/api/v1/motion/stop").status_code == 200
        first = _first_command(fake)
        assert first[0] == "SetDO" and tuple(first[1][:2]) == (3, 0)
        # and the page must not go on saying the sander was commanded on
        assert c.get(f"{P}/sander").json()["last_command"]["commanded"] == "off"


class TestSanderRecordSurvivesARestart:
    def test_the_last_command_is_kept_across_a_gateway_restart(
            self, fake, tmp_path):
        import shutil
        first, second = tmp_path / "a", tmp_path / "b"
        first.mkdir()
        c = _client(fake, first, safe_outputs=(3,))
        h = _setup(c, extraction_input=None)
        assert c.post(f"{P}/sander/on", headers=h,
                      json={"confirm": True}).status_code == 200
        st = c.get(f"{P}/sander").json()["state"]
        assert st == {"value": "on",
                      "source": "commanded by the gateway, not read back"}
        # A restart is a new process reading the same files: give a fresh
        # data directory the same files, so nothing in memory carries over.
        shutil.copytree(first, second)
        c2 = _client(fake, second, safe_outputs=(3,))
        s = c2.get(f"{P}/sander").json()
        assert s["last_command"]["commanded"] == "on"
        assert s["state"]["value"] == "on"
        assert "before the gateway's last restart" in s["state"]["source"]
        c2.post(f"{P}/sander/off")
        assert c2.get(f"{P}/sander").json()["state"]["value"] == "off"

    def test_no_record_is_unknown(self, fake, tmp_path):
        c = _client(fake, tmp_path, safe_outputs=(3,))
        _setup(c, extraction_input=None)
        assert c.get(f"{P}/sander").json()["state"]["value"] == "unknown"
class TestTailRing:
    """The FR20 sander's tail: a full ring 70-192 mm out, 11 mm above the
    pad face (KB 13 sec. 4.10). A tilt lowers part of it."""

    RING = types.MappingProxyType(
        {"tail_ring_outer_mm": 192, "tail_ring_above_pad_mm": 11})

    def test_the_limit_for_the_fr20_sander(self):
        assert round(m.tail_tilt_limit_deg(_hw(**self.RING)), 1) == 4.9
        assert m.tail_tilt_limit_deg(_hw()) is None

    def test_a_tilt_past_the_limit_blocks(self):
        found = m.check(_recipe(tilt_deg=6), _hw(**self.RING))
        assert "tilt.tail_hits_surface" in _ids(found, "block")
        msg = next(f["message"] for f in found
                   if f["id"] == "tilt.tail_hits_surface")
        assert "4.9 deg" in msg

    def test_close_to_the_limit_warns(self):
        found = m.check(_recipe(tilt_deg=4.5), _hw(**self.RING))
        assert "tilt.tail_close" in _ids(found, "warn")

    def test_flat_and_no_ring_say_nothing(self):
        assert not {"tilt.tail_hits_surface", "tilt.tail_close"} & _ids(
            m.check(_recipe(tilt_deg=0), _hw(**self.RING)))
        assert not {"tilt.tail_hits_surface", "tilt.tail_close"} & _ids(
            m.check(_recipe(tilt_deg=8), _hw()))
