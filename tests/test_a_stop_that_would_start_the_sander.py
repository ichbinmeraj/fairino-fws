"""A sander is not started where a stop would start it too.

The gateway switches a sander on an output of the controller on with 1 and
off with 0. It starts one only where a stop switches it off again: the
output has to be among [safety] safe_outputs, which every stop drives to
their safe values. That an output is listed there does not say that a stop
switches it off:

* A safe value can be 1 (a valve that is shut while it is on). With 1 as
  the safe value of the sander's output a start was let through, and the
  cell's check read "driven safe first on every stop". Every stop, and the
  lease watchdog, would have set the output to 1.
* The same output can be listed twice, and a stop then writes it twice.
* A stop also drives the named signals that have a safe value, after
  [safety] safe_outputs. One on the sander's output puts a 1 there
  whatever the settings file says of that output.

Everything here runs against the simulator. No sander was switched, and
none of this was seen on a cell.
"""
from __future__ import annotations

import html
import json
import re
import shutil
import subprocess

import pytest
from test_a_sander_whose_off_failed_is_not_off import PAGE, _function, _node
from test_the_sanders_record_after_a_stop import (
    API,
    ON,
    OUTPUT,
    P,
    _a_sander_on_an_output,
    _a_sander_on_the_network,
    _gateway,
    _lease,
    _sander,
)

from fws import app as app_mod
from fws import config as config_mod
from fws import sanding_api, stopping
from fws.sanding import OutputRef, SandingHardware
from fws.signals import AO_COUNTS_PER_PERCENT, Signal, SignalIO, SignalStore
from fws.testing import FakeSanderBox
from fws_console import WEB

BY_A_STOP = "a gateway stop"


def _signal(value, *, name="valve", index=OUTPUT, **more) -> dict:
    """A named signal on a digital output of the controller, with a safe
    value: every stop drives it there."""
    return {"name": name, "kind": "do", "index": index, "writable": True,
            "safe_value": value, **more}


def _cell(fake, tmp_path, *values, named=(), **over):
    """A gateway whose settings list the sander's output among the safe
    outputs once for each of `values`, with that safe value and in that
    order, whose signal map holds `named`, and a sander on that output.
    Returns the client and the header of the lease that its "on" needs."""
    c = _gateway(fake, tmp_path, safe_outputs=(), **over)
    app_mod.settings.safety.safe_outputs = tuple(
        config_mod.SafeOutput(kind="digital", index=OUTPUT, name="sander",
                              safe_value=v) for v in values)
    h = _a_sander_on_an_output(c)
    if named:
        r = c.put(f"{API}/io/signals", headers=h, json={
            "signals": list(named), "reason": "test wiring",
            "confirm": True})
        assert r.status_code == 200, r.text
    return c, h


def _a_sander_on_an_analog_output(c, index):
    """The hardware profile of a sander whose run output is an analog one.
    The gateway starts no such sander; the profile can name one."""
    hw = SandingHardware(
        compliance="active_flange", device="test flange",
        force_min_n=5, force_max_n=100, stroke_mm=35, tool_mass_kg=5.2,
        robot_payload_kg=20, pad_diameter_mm=127, orbit_mm=5,
        speed_min_rpm=1000, speed_max_rpm=10000,
        sander_output={"kind": "analog", "index": index})
    r = c.put(f"{P}/hardware", headers=_lease(c, "config"), json={
        "hardware": hw.model_dump(), "confirm": True, "reason": "test setup"})
    assert r.status_code == 200, r.text


def _on(c, h):
    return c.post(f"{P}/sander/on", headers=h, json=ON)


def _set(fake, index=OUTPUT) -> list[int]:
    """Every value the simulator was told to set a digital output to (the
    sander's, unless another is named), in the order they came."""
    return [int(x[1][1]) for x in fake.calls
            if x[0] == "SetDO" and int(x[1][0]) == index]


def _stop(c) -> dict:
    r = c.post(f"{API}/motion/stop")
    assert r.status_code == 200, r.text
    return r.json()


def _last(c) -> tuple[str | None, str | None]:
    last = _sander(c)["last_command"]
    return last["commanded"], last["by"]


# --------------------------------------------------------------------------
# The start.
# --------------------------------------------------------------------------

class TestAStartIsHeldBack:
    def test_where_every_stop_would_set_the_output_to_1(self, fake,
                                                        tmp_path):
        c, h = _cell(fake, tmp_path, 1)
        r = _on(c, h)
        assert r.status_code == 409, r.text
        said = r.json()["detail"]
        assert f"digital output {OUTPUT}" in said
        assert "safe value of 1" in said and "start the sander" in said
        assert _set(fake) == []                      # nothing was sent
        assert _last(c) == (None, None)

    @pytest.mark.parametrize("values", [(0, 1), (1, 0)])
    def test_where_one_of_two_entries_for_it_would(self, fake, tmp_path,
                                                   values):
        """Listed twice, a stop writes it twice. Whichever comes last, the
        output is set to 1 on the way, and a sander takes that as its
        start."""
        c, h = _cell(fake, tmp_path, *values)
        r = _on(c, h)
        assert r.status_code == 409, r.text
        assert "safe value of 1" in r.json()["detail"]
        assert _set(fake) == []

    @pytest.mark.parametrize("signal", [
        _signal(1), _signal(0, invert=True)], ids=["1", "inverted 0"])
    def test_where_a_named_signal_would(self, fake, tmp_path, signal):
        """The settings file gives the output a safe value of 0, and a
        stop writes that first. Then it drives the named signals, and this
        one puts a 1 on the same output."""
        c, h = _cell(fake, tmp_path, 0, named=[signal])
        r = _on(c, h)
        assert r.status_code == 409, r.text
        said = r.json()["detail"]
        assert f"digital output {OUTPUT}" in said
        assert '"valve"' in said and "start the sander" in said
        assert _set(fake) == []

    def test_where_a_named_signal_would_on_an_output_that_is_not_listed(
            self, fake, tmp_path):
        """Two reasons to refuse. The one that is said is the one that
        matters more: what a stop would do."""
        c, h = _cell(fake, tmp_path, named=[_signal(1)])
        r = _on(c, h)
        assert r.status_code == 409, r.text
        said = r.json()["detail"]
        assert '"valve"' in said and "start the sander" in said
        assert _set(fake) == []

    def test_an_output_that_no_stop_sets_is_refused_in_the_words_it_had(
            self, fake, tmp_path):
        c, h = _cell(fake, tmp_path)
        r = _on(c, h)
        assert r.status_code == 409, r.text
        assert (f"digital output {OUTPUT} is not in [safety] safe_outputs"
                in r.json()["detail"])
        assert _set(fake) == []

    def test_so_is_one_that_only_a_named_signal_sets_to_0(self, fake,
                                                          tmp_path):
        """The rule that the output is in [safety] safe_outputs stands as
        it was. A named signal does not stand in for it."""
        c, h = _cell(fake, tmp_path, named=[_signal(0)])
        r = _on(c, h)
        assert r.status_code == 409, r.text
        assert (f"digital output {OUTPUT} is not in [safety] safe_outputs"
                in r.json()["detail"])
        assert _set(fake) == []

    def test_an_output_that_every_stop_sets_to_0_is_started(self, fake,
                                                           tmp_path):
        c, h = _cell(fake, tmp_path, 0)
        assert _on(c, h).status_code == 200
        assert _set(fake) == [1]

    @pytest.mark.parametrize("signal", [
        _signal(0), _signal(1, invert=True),
        _signal(1, index=OUTPUT + 1)],
        ids=["0", "inverted 1", "1 on another output"])
    def test_so_is_one_that_no_named_signal_sets_to_1(self, fake, tmp_path,
                                                      signal):
        c, h = _cell(fake, tmp_path, 0, named=[signal])
        assert _on(c, h).status_code == 200
        assert _set(fake) == [1]

    def test_so_is_one_whose_safe_value_is_written_as_0(self, fake,
                                                       tmp_path):
        """A digital output takes whole numbers, and a stop writes 0.4 as
        0. What counts is what a stop writes."""
        c, h = _cell(fake, tmp_path, 0.4)
        assert _on(c, h).status_code == 200
        assert _stop(c)["ok"] is True
        assert _set(fake) == [1, 0, 0]
        assert _last(c) == ("off", BY_A_STOP)

    def test_with_every_guard_standing_aside_it_is_started_all_the_same(
            self, fake, tmp_path):
        """Full access lets a sander start on an output that no stop makes
        safe. It is the same switch here."""
        c, h = _cell(fake, tmp_path, 1, **{"features.full_access": True})
        assert _on(c, h).status_code == 200
        assert _set(fake) == [1]


# --------------------------------------------------------------------------
# Where the gateway says so before anybody asks for a start.
# --------------------------------------------------------------------------

def _the_page_says(tmp_path, answer) -> dict:
    """What the page's own renderSander() makes of the gateway's answer:
    the line that says why the sander cannot be started, and whether the
    start button is held. Run by node, with stand-ins for the page's
    elements that keep what is written to them."""
    node = _node()
    page = PAGE.read_text()
    script = tmp_path / "page.js"
    script.write_text(
        "const made = {};\n"
        "const element = () => new Proxy(\n"
        "  { className: '', textContent: '', value: '', disabled: false },\n"
        "  { get: (t, k) => (k in t ? t[k] : () => {}),\n"
        "    set: (t, k, v) => { t[k] = v; return true; } });\n"
        "const $ = (id) => (made[id] ??= element());\n"
        "const document = { createElement: element };\n"
        "let lease = null;\n"
        + "".join(_function(page, name)
                  for name in ("pill", "el", "ago", "renderSander"))
        + f"\nrenderSander({json.dumps(answer)});\n"
        "console.log(JSON.stringify({ why: made.swhy.textContent,\n"
        "  held: made.sstart.disabled }));\n")
    return json.loads(subprocess.run(
        [node, str(script)], check=True, capture_output=True,
        text=True).stdout)


def _the_card_says(tmp_path, answer) -> dict:
    """What the console's sander card makes of the gateway's answer: the
    lines under its tag, and why its Start is held ("" where it is not).
    The card's own module is run by node, with stand-ins for the page's
    elements that keep what is written to them."""
    node = _node()
    work = tmp_path / "card"
    work.mkdir()
    for module in ("sander.js", "ui.js", "words.js"):
        shutil.copy(WEB / "js" / module, work / module)
    (work / "package.json").write_text('{"type": "module"}')
    (work / "run.js").write_text(
        "const made = {};\n"
        "const element = () => ({ className: '', textContent: '',\n"
        "  innerHTML: '', value: '', disabled: false, hidden: false,\n"
        "  dataset: {}, title: '' });\n"
        "const host = { hidden: false, innerHTML: '', closest: () => null,\n"
        "  querySelector: (sel) => (made[sel] ??= element()) };\n"
        "globalThis.document = { hidden: false, dispatchEvent() {} };\n"
        "const { sanderCard } = await import('./sander.js');\n"
        f"const api = {{ get: async () => ({json.dumps(answer)}) }};\n"
        "const card = sanderCard(host, api, () => {}, () => {});\n"
        "await card.refresh();\n"
        "console.log(JSON.stringify({ hidden: host.hidden,\n"
        "  why: made['#sd-why'].innerHTML,\n"
        "  start: made['#sd-on'].dataset.blocked === '1'\n"
        "    ? made['#sd-on'].title : '' }));\n"
        "process.exit(0);\n")
    shown = json.loads(subprocess.run(
        [node, "run.js"], cwd=work, check=True, capture_output=True,
        text=True).stdout)
    assert shown.pop("hidden") is False
    shown["why"] = [html.unescape(line) for line in
                    re.findall(r"<div[^>]*>(.*?)</div>", shown["why"])]
    return shown


def _warnings(c) -> list[str]:
    return [w for w in c.get(f"{API}/system/health").json()["warnings"]
            if "sander" in w]


def _check(c) -> dict:
    items = c.get(f"{P}/readiness").json()["items"]
    return next(i for i in items if i["id"] == "sander_output")


class TestTheGatewaySaysSo:
    @pytest.mark.parametrize("values, named, listed, safe_value", [
        ((), (), False, None),
        ((0,), (), True, 0),
        ((0.4,), (), True, 0),
        ((1,), (), True, 1),
        ((0, 1), (), True, 1),
        ((1, 0), (), True, 1),
        ((0,), (_signal(1),), True, 1),
        ((0,), (_signal(0, invert=True),), True, 1),
        ((0,), (_signal(0),), True, 0),
        ((0,), (_signal(1, index=OUTPUT + 1),), True, 0),
        ((), (_signal(0),), False, 0),
        ((), (_signal(1),), False, 1),
    ])
    def test_in_its_answer_about_the_sander(self, fake, tmp_path, values,
                                            named, listed, safe_value):
        """`safe_value` is what a stop sets the output to: 0, or the first
        value a stop writes to it that is something else. `null` where no
        stop writes it. `in_safe_outputs` is what it was: whether the
        settings file lists the output."""
        c, _ = _cell(fake, tmp_path, *values, named=named)
        s = _sander(c)
        assert s["in_safe_outputs"] is listed
        assert s["safe_value"] == safe_value

    def test_which_has_no_such_value_where_no_sander_is_set_up(
            self, fake, tmp_path):
        c = _gateway(fake, tmp_path, safe_outputs=())
        s = _sander(c)
        assert s["output"] is None and s["safe_value"] is None

    def test_nor_for_a_sander_on_the_network(self, fake, tmp_path):
        with FakeSanderBox(feed_interval_s=0.03) as box:
            c = _gateway(fake, tmp_path)         # output 3 is listed
            _a_sander_on_the_network(c, box.port)
            s = _sander(c)
        assert s["output"] is None and s["safe_value"] is None

    def test_in_what_stands_between_the_cell_and_a_run(self, fake,
                                                       tmp_path):
        c, _ = _cell(fake, tmp_path, 1)
        item = _check(c)
        assert item["state"] == "blocked"
        assert f"digital output {OUTPUT}" in item["detail"]
        assert "safe value of 1" in item["detail"]
        assert "start the sander" in item["detail"]

    def test_and_names_the_signal_where_it_is_one(self, fake, tmp_path):
        c, _ = _cell(fake, tmp_path, 0, named=[_signal(1)])
        item = _check(c)
        assert item["state"] == "blocked"
        assert f"digital output {OUTPUT}" in item["detail"]
        assert '"valve"' in item["detail"]
        assert "start the sander" in item["detail"]

    def test_and_says_that_first_where_the_output_is_not_listed_either(
            self, fake, tmp_path):
        """As the start's refusal does: what a stop would do comes before
        what it would not."""
        c, _ = _cell(fake, tmp_path, named=[_signal(1)])
        item = _check(c)
        assert item["state"] == "blocked"
        assert '"valve"' in item["detail"]
        assert "start the sander" in item["detail"]

    def test_an_output_that_a_stop_sets_to_0_passes_that_check(
            self, fake, tmp_path):
        c, _ = _cell(fake, tmp_path, 0, named=[_signal(0)])
        item = _check(c)
        assert item["state"] == "ok"
        assert "set to 0" in item["detail"]

    def test_an_output_that_is_not_listed_fails_it_in_the_words_it_had(
            self, fake, tmp_path):
        c, _ = _cell(fake, tmp_path, named=[_signal(0)])
        item = _check(c)
        assert item["state"] == "blocked"
        assert item["detail"] == (
            f"digital output {OUTPUT} is not in [safety] safe_outputs")

    @pytest.mark.parametrize("values, named, source", [
        ((1,), (), "[safety] safe_outputs"),
        ((0,), (_signal(1),), '"valve"'),
        ((), (_signal(1),), '"valve"'),
    ])
    def test_in_the_health_of_the_gateway(self, fake, tmp_path, values,
                                          named, source):
        c, _ = _cell(fake, tmp_path, *values, named=named)
        said = _warnings(c)
        assert len(said) == 1, said
        assert f"digital output {OUTPUT}" in said[0]
        assert source in said[0] and "would start the sander" in said[0]
        assert "refuses to start the sander" in said[0]

    def test_which_does_not_say_refused_of_a_start_that_is_let_through(
            self, fake, tmp_path):
        """With every guard standing aside the sander is started on such
        an output too. The warning stays, and says that."""
        c, _ = _cell(fake, tmp_path, 1, **{"features.full_access": True})
        said = _warnings(c)
        assert len(said) == 1, said
        assert "would start the sander" in said[0]
        assert "refuses" not in said[0]
        assert "starts the sander all the same" in said[0]

    @pytest.mark.parametrize("values, named", [
        ((0,), ()), ((), ()), ((0,), (_signal(0),)),
        ((0,), (_signal(1, index=OUTPUT + 1),)),
    ])
    def test_which_has_nothing_to_say_of_a_sander_that_a_stop_does_not_start(
            self, fake, tmp_path, values, named):
        c, _ = _cell(fake, tmp_path, *values, named=named)
        assert _warnings(c) == []

    def test_nor_of_an_output_that_runs_no_sander(self, fake, tmp_path):
        """1 is the safe value of a valve that is shut while it is on. The
        output is the sander's only where the hardware profile says so."""
        c = _gateway(fake, tmp_path, safe_outputs=())
        app_mod.settings.safety.safe_outputs = (config_mod.SafeOutput(
            kind="digital", index=OUTPUT, name="valve", safe_value=1),)
        assert _warnings(c) == []

    @pytest.mark.parametrize("percent, state, says", [
        (40, "blocked", "analog output 1 to 40 %"),
        (0, "ok", "set to 0")])
    def test_of_a_sander_on_an_analog_output_as_well(self, fake, tmp_path,
                                                    percent, state, says):
        """The gateway starts no sander on an analog output. What a stop
        sets that output to is said all the same, and is not called a
        start: what a sander makes of 40 % the gateway does not know."""
        c = _gateway(fake, tmp_path, safe_outputs=())
        app_mod.settings.safety.safe_outputs = (config_mod.SafeOutput(
            kind="analog", index=1, name="sander", safe_value=percent),)
        _a_sander_on_an_analog_output(c, 1)
        s = _sander(c)
        assert s["in_safe_outputs"] is True and s["safe_value"] == percent
        item = _check(c)
        assert item["state"] == state and says in item["detail"]
        assert ("may start it" in item["detail"]) is (state == "blocked")
        assert "would start" not in item["detail"]
        assert len(_warnings(c)) == (1 if state == "blocked" else 0)

    def test_on_its_own_page(self, fake, tmp_path):
        c, _ = _cell(fake, tmp_path, 1)
        shown = _the_page_says(tmp_path, _sander(c))
        assert shown["held"] is True
        assert f"output {OUTPUT} to 1" in shown["why"]
        assert "start the sander" in shown["why"]

    def test_also_for_an_output_that_is_not_listed(self, fake, tmp_path):
        c, _ = _cell(fake, tmp_path, named=[_signal(1)])
        shown = _the_page_says(tmp_path, _sander(c))
        assert shown["held"] is True
        assert f"output {OUTPUT} to 1" in shown["why"]

    @pytest.mark.parametrize("values", [(0,), (0.4,)])
    def test_whose_start_is_free_for_an_output_that_a_stop_sets_to_0(
            self, fake, tmp_path, values):
        c, _ = _cell(fake, tmp_path, *values)
        shown = _the_page_says(tmp_path, _sander(c))
        assert shown == {"why": "", "held": False}

    def test_and_which_says_of_one_that_is_not_listed_what_it_said(
            self, fake, tmp_path):
        c, _ = _cell(fake, tmp_path)
        shown = _the_page_says(tmp_path, _sander(c))
        assert shown["held"] is True
        assert "is not in the gateway's safe outputs" in shown["why"]

    def test_on_the_card_in_the_console(self, fake, tmp_path):
        c, _ = _cell(fake, tmp_path, 1)
        shown = _the_card_says(tmp_path, _sander(c))
        assert len(shown["why"]) == 1, shown
        assert f"output {OUTPUT} to 1" in shown["why"][0]
        assert "start this sander" in shown["why"][0]
        assert "start this sander" in shown["start"]      # Start is held

    def test_whose_start_is_free_too_for_an_output_that_a_stop_sets_to_0(
            self, fake, tmp_path):
        c, _ = _cell(fake, tmp_path, 0)
        assert _the_card_says(tmp_path, _sander(c)) == {
            "why": [], "start": ""}

    @pytest.mark.parametrize("kind, value, shown", [
        ("digital", 2, f"output {OUTPUT} to 2,"),
        ("analog", 40, f"output {OUTPUT} to 40 %,"),
        ("analog", 1, f"output {OUTPUT} to 1 %,")])
    def test_neither_calls_a_start_what_it_cannot_know_to_be_one(
            self, fake, tmp_path, kind, value, shown):
        """Only a 1 on a digital output is the gateway's own "on". What
        the controller makes of another number, or a sander of a
        percentage, is not known here. Start is held all the same."""
        c, _ = _cell(fake, tmp_path, 1)
        answer = _sander(c)
        answer["output"]["kind"], answer["safe_value"] = kind, value
        page = _the_page_says(tmp_path, answer)
        assert page["held"] is True and shown in page["why"]
        assert "would start" not in page["why"]
        assert "may start it" in page["why"]
        card = _the_card_says(tmp_path, answer)
        assert len(card["why"]) == 1 and shown in card["why"][0]
        assert "would start" not in card["why"][0]
        assert "may start it" in card["why"][0]
        assert card["start"] == card["why"][0]

    def test_nor_holds_the_start_of_a_sander_on_the_network(self, fake,
                                                            tmp_path):
        """A sander with a box on the network is started and stopped
        through the box, whatever the profile says of an output."""
        c, _ = _cell(fake, tmp_path, 1)
        answer = _sander(c)
        answer["link"] = {"host": "192.0.2.1", "port": 80}
        answer["live"] = {"fresh": True, "stopped": True, "error_flags": 0}
        assert _the_card_says(tmp_path, answer) == {"why": [], "start": ""}
        assert _the_page_says(tmp_path, answer) == {"why": "",
                                                    "held": False}

    def test_and_which_holds_nothing_for_a_gateway_that_does_not_say(
            self, fake, tmp_path):
        """A gateway from before this answer had `safe_value` refuses the
        start itself and says why. The card does not guess."""
        c, _ = _cell(fake, tmp_path, 1)
        answer = _sander(c)
        del answer["safe_value"]
        assert _the_card_says(tmp_path, answer) == {"why": [], "start": ""}


# --------------------------------------------------------------------------
# In which words.
# --------------------------------------------------------------------------

SANDER = OutputRef(kind="digital", index=OUTPUT)


class TestWhatAStopSetsTheSandersOutputTo:
    """sanding_api.stop_sets: the write that matters, of all that a stop
    makes to the sander's output."""

    def test_nothing_where_no_stop_writes_it(self):
        assert sanding_api.stop_sets(SANDER, ()) is None
        assert sanding_api.stop_sets(SANDER, (
            _out("digital", OUTPUT + 1, 1), _out("analog", OUTPUT, 40),
            _out("tool_digital", OUTPUT, 1))) is None

    def test_nothing_where_no_output_runs_the_sander(self):
        assert sanding_api.stop_sets(
            None, (_out("digital", OUTPUT, 1),)) is None

    def test_a_0_where_every_write_is_0(self):
        w = sanding_api.stop_sets(
            SANDER, (_out("digital", OUTPUT, 0), _out("digital", OUTPUT, 0)),
            _named(_signal(0)))
        assert tuple(w) == ("digital", OUTPUT, 0, None)

    def test_the_first_that_is_not_0_where_one_is_not(self):
        w = sanding_api.stop_sets(
            SANDER, (_out("digital", OUTPUT, 0), _out("digital", OUTPUT, 2),
                     _out("digital", OUTPUT, 1)), _named(_signal(1)))
        assert tuple(w) == ("digital", OUTPUT, 2, None)

    def test_which_can_be_a_named_signals(self):
        w = sanding_api.stop_sets(
            SANDER, (_out("digital", OUTPUT, 0),),
            _named(_signal(0, name="lamp", index=OUTPUT + 1, invert=True),
                   _signal(1)))
        assert tuple(w) == ("digital", OUTPUT, 1, "valve")


class TestInWhichWords:
    """sanding_api.a_stop_would_start: one sentence, used where the start
    is refused, in the check of the cell and in the gateway's health."""

    def test_none_where_a_stop_sets_the_output_to_0(self):
        assert sanding_api.a_stop_would_start(
            SANDER, (_out("digital", OUTPUT, 0),), _named(_signal(0))) is None

    def test_none_where_no_stop_sets_it(self):
        assert sanding_api.a_stop_would_start(SANDER, ()) is None

    def test_none_where_no_output_runs_the_sander(self):
        assert sanding_api.a_stop_would_start(
            None, (_out("digital", OUTPUT, 1),)) is None

    def test_a_1_on_a_digital_output_is_a_start(self):
        assert sanding_api.a_stop_would_start(
            SANDER, (_out("digital", OUTPUT, 1),)) == (
            f"every gateway stop sets digital output {OUTPUT} to 1, which "
            f"would start the sander: [safety] safe_outputs gives that "
            f"output a safe value of 1")

    def test_and_so_is_one_from_a_named_signal(self):
        assert sanding_api.a_stop_would_start(
            SANDER, (_out("digital", OUTPUT, 0),),
            _named(_signal(0, invert=True))) == (
            f"every gateway stop sets digital output {OUTPUT} to 1, which "
            f"would start the sander: the safe value of the named signal "
            f'"valve" puts 1 on that output')

    def test_what_the_controller_makes_of_another_number_is_not_known(self):
        said = sanding_api.a_stop_would_start(
            SANDER, (_out("digital", OUTPUT, 2),))
        assert said == (
            f"every gateway stop sets digital output {OUTPUT} to 2, which "
            f"is not the 0 that switches the sander off, and may start it: "
            f"[safety] safe_outputs gives that output a safe value of 2")

    def test_nor_what_a_sander_makes_of_a_percentage(self):
        out = OutputRef(kind="analog", index=1)
        assert sanding_api.a_stop_would_start(
            out, (_out("analog", 1, 0),)) is None
        assert sanding_api.a_stop_would_start(
            out, (_out("analog", 1, 40),)) == (
            "every gateway stop sets analog output 1 to 40 %, which is not "
            "the 0 that switches the sander off, and may start it: [safety] "
            "safe_outputs gives that output a safe value of 40 %")
        assert sanding_api.a_stop_would_start(
            out, (_out("analog", 1, 1),)) == (
            "every gateway stop sets analog output 1 to 1 %, which is not "
            "the 0 that switches the sander off, and may start it: [safety] "
            "safe_outputs gives that output a safe value of 1 %")
        assert sanding_api.a_stop_would_start(
            out, (), _named({"name": "spindle", "kind": "ao", "index": 1,
                             "writable": True, "scale": 30, "unit": "rpm",
                             "safe_value": 75})) == (
            "every gateway stop sets analog output 1 to 2.5 %, which is not "
            "the 0 that switches the sander off, and may start it: the safe "
            'value of the named signal "spindle" puts 2.5 % on that output')


# --------------------------------------------------------------------------
# What a stop writes.
# --------------------------------------------------------------------------

def _out(kind, index, value):
    return config_mod.SafeOutput.model_construct(
        kind=kind, index=index, safe_value=value, name="")


def _named(*signals) -> SignalIO:
    """The named-signal layer over a map that holds `signals`, with no
    controller and no device behind it."""
    store = SignalStore()
    store.replace([Signal(**s) for s in signals])
    return SignalIO(store, lambda: None, lambda: None)


class TestWhatAStopWrites:
    @pytest.mark.parametrize("kind, value, written", [
        ("digital", 0, 0), ("digital", 1, 1), ("digital", 0.4, 0),
        ("digital", 1.7, 1), ("tool_digital", 0.4, 0),
        ("tool_digital", 1.7, 1),
        ("analog", 0.4, 0.4), ("analog", 55, 55),
        ("digital", float("nan"), None), ("analog", float("inf"), None),
    ])
    def test_to_one_safe_output(self, kind, value, written):
        assert stopping.written(_out(kind, 2, value)) == written

    def test_and_that_is_what_the_routine_sends(self, fake, tmp_path):
        """The same rule in the routine itself: two digital outputs set to
        0.4 and to 1.7, one on the tool flange set to 1.7 and an analog
        one set to 0.4 %, as the controller got them."""
        _gateway(fake, tmp_path, safe_outputs=())
        outs = (_out("digital", 4, 0.4), _out("digital", 5, 1.7),
                _out("tool_digital", 1, 1.7), _out("analog", 0, 0.4))
        assert stopping.safe_stop(app_mod.driver, outs)["ok"] is True
        assert {4: _set(fake, 4), 5: _set(fake, 5)} == {
            4: [stopping.written(outs[0])] * 2,
            5: [stopping.written(outs[1])] * 2}
        on_the_tool = [x[1][1] for x in fake.calls
                       if x[0] == "SetToolDO" and int(x[1][0]) == 1]
        assert on_the_tool == [stopping.written(outs[2])] * 2 == [1, 1]
        analog = [x[1][1] / AO_COUNTS_PER_PERCENT for x in fake.calls
                  if x[0] == "SetAO" and int(x[1][0]) == 0]
        assert analog == pytest.approx([stopping.written(outs[3])] * 2)
        assert len(analog) == 2

    def test_to_the_safe_outputs_in_the_order_they_are_listed(self):
        outs = (_out("digital", 3, 0), _out("analog", 3, 40),
                _out("digital", 2, 1), _out("digital", 3, float("nan")),
                _out("digital", 3, 1))
        assert [tuple(w) for w in stopping.stop_writes(outs)] == [
            ("digital", 3, 0, None), ("analog", 3, 40, None),
            ("digital", 2, 1, None), ("digital", 3, 1, None)]
        assert stopping.written_to(outs, "digital", 3) == [0, 1]
        assert stopping.written_to(outs, "analog", 3) == [40]
        assert stopping.written_to(outs, "digital", 9) == []

    def test_then_to_the_named_signals_that_have_a_safe_value(self):
        """Each as it goes onto the wire: an inverted signal the other way
        round, an analog one in percent of the output's range. A signal
        with no safe value is not driven, and one on a Modbus device is no
        output of the controller."""
        io = _named(
            _signal(1),
            _signal(0, name="inverted", index=2, invert=True),
            {"name": "lamp", "kind": "do", "index": 6, "writable": True},
            {"name": "tool_valve", "kind": "tool_do", "index": 0,
             "writable": True, "safe_value": 1},
            {"name": "spindle", "kind": "ao", "index": 1, "writable": True,
             "scale": 30, "unit": "rpm", "safe_value": 600},
            {"name": "tool_light", "kind": "tool_ao", "index": 0,
             "writable": True, "safe_value": 25},
            {"name": "machine_start", "source": "machine", "kind": "coil",
             "index": OUTPUT, "writable": True, "safe_value": 1})
        outs = (_out("digital", OUTPUT, 0),)
        assert [tuple(w) for w in stopping.stop_writes(outs, io)] == [
            ("digital", OUTPUT, 0, None),
            ("digital", OUTPUT, 1, "valve"),
            ("digital", 2, 1, "inverted"),
            ("tool_digital", 0, 1, "tool_valve"),
            ("analog", 1, 20.0, "spindle"),
            ("tool_analog", 0, 25.0, "tool_light")]
        assert stopping.written_to(outs, "digital", OUTPUT, io) == [0, 1]
        assert stopping.written_to(outs, "digital", OUTPUT) == [0]

    def test_and_that_is_what_the_routine_sends_for_them(self, fake,
                                                        tmp_path):
        """Twice, as a stop writes everything twice: the safe outputs and
        then the named signals before the program is stopped, and both
        again after."""
        c, _ = _cell(fake, tmp_path, 0, named=[
            _signal(1),
            _signal(1, name="inverted", index=5, invert=True),
            {"name": "spindle", "kind": "ao", "index": 1, "writable": True,
             "scale": 30, "unit": "rpm", "safe_value": 600}])
        outs, io = app_mod.settings.safety.safe_outputs, app_mod.signal_io
        assert _stop(c)["ok"] is True
        assert _set(fake) == stopping.written_to(
            outs, "digital", OUTPUT, io) * 2 == [0, 1, 0, 1]
        assert _set(fake, 5) == stopping.written_to(
            outs, "digital", 5, io) * 2 == [0, 0]
        sent = [x[1][1] / AO_COUNTS_PER_PERCENT for x in fake.calls
                if x[0] == "SetAO" and int(x[1][0]) == 1]
        assert sent == pytest.approx(
            stopping.written_to(outs, "analog", 1, io) * 2)
        assert len(sent) == 2

    @pytest.mark.parametrize("more", [
        {"safe_value": 150}, {"safe_value": -5},
        {"safe_value": 50, "max": 40}],
        ids=["over 100 %", "under 0 %", "over its own maximum"])
    def test_a_named_signal_that_cannot_be_sent_is_not_written(
            self, fake, tmp_path, more):
        """A safe value that would put more than 100 % or less than 0 % on
        an analog output, or that is outside the signal's own bounds, is
        refused when the stop comes, and nothing goes out."""
        c, _ = _cell(fake, tmp_path, 0, named=[
            {"name": "spindle", "kind": "ao", "index": 1, "writable": True,
             **more}])
        outs, io = app_mod.settings.safety.safe_outputs, app_mod.signal_io
        assert stopping.written_to(outs, "analog", 1, io) == []
        assert _stop(c)["ok"] is False
        assert [x for x in fake.calls if x[0] == "SetAO"] == []

    @pytest.mark.parametrize("signals", [None, object()])
    def test_with_no_named_signals_only_the_safe_outputs(self, signals):
        """The routine runs without the named-signal layer too, and with
        a stand-in for it that drives nothing."""
        outs = (_out("digital", 3, 0),)
        assert [tuple(w) for w in stopping.stop_writes(outs, signals)] == [
            ("digital", 3, 0, None)]
