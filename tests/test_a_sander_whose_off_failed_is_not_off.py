"""A sander whose "off" was not carried out is not said to be off.

When the controller does not take the write that switches a sander's
output off, or the sander's box does not answer its stop, the gateway
knows it: what it last commanded is on record as "off (failed)". Every
reader of that record took each word but "on" for an "off":

* `state.value` of GET /sanding/sander, the one-word answer to "is the
  sander running?", read "off" for a sander on an output of the
  controller, with "commanded by the gateway, not read back" as its
  source.
* A gateway stop that could not reach the sander's box said that the
  gateway had not started the sander, and did not count as a failed stop.
* The console's sander card read "commanded off — not read back", and
  for a sander on the network whose feed did not answer it said what was
  last commanded only after an "on".
* The gateway's own page (/ui/sanding) showed the record in the grey of a
  sander that stands.

Everything here runs against the simulator, and the sander on the network
is the stand-in for its box (fws.testing.FakeSanderBox). No sander was
switched, and none of this was seen on a cell.
"""
from __future__ import annotations

import html
import json
import pathlib
import re
import shutil
import subprocess
import urllib.request

import pytest
from test_the_sanders_record_after_a_stop import (
    OUTPUT,
    P,
    _a_sander_on_an_output,
    _a_sander_on_the_network,
    _gateway,
    _sander,
    _switch_on,
    _the_output,
    _until,
)

from fws import app as app_mod
from fws import sanding_api, stopping
from fws.testing import FakeSanderBox
from fws_console import WEB


@pytest.fixture
def refuses(fake, monkeypatch):
    """The controller refuses the write that switches the sander's output
    off, while `refuses["it"]` is true. Every other call is answered."""
    switch = {"it": True}
    inner = fake._rpc._dispatch

    def dispatch(method, params):
        if (switch["it"] and method == "SetDO"
                and [int(v) for v in params[:2]] == [OUTPUT, 0]):
            return 14
        return inner(method, params)

    monkeypatch.setattr(fake._rpc, "_dispatch", dispatch)
    return switch


def _off(c):
    r = c.post(f"{P}/sander/off")
    assert r.status_code == 200, r.text
    return r.json()


class TestASanderOnAnOutput:
    """It cannot be read back: what the gateway last commanded is all
    there is."""

    def test_an_off_the_controller_did_not_take_is_not_off(
            self, fake, tmp_path, refuses):
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        assert _sander(c)["state"] == {
            "value": "on", "at_rest": None,
            "source": "commanded by the gateway, not read back"}
        assert _off(c)["result"].startswith("error")
        assert fake.state.do[OUTPUT] == 1            # it runs
        s = _sander(c)
        assert s["last_command"]["commanded"] == "off (failed)"
        assert s["state"]["value"] == "unknown"
        assert "was not carried out" in s["state"]["source"]
        assert "by eye" in s["state"]["source"]
        assert s["state"]["last_command"] == "off (failed)"

    def test_it_is_off_once_an_off_has_gone_through(
            self, fake, tmp_path, refuses):
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        _off(c)
        refuses["it"] = False
        assert _off(c)["result"] == "ok"
        assert _the_output(fake) == 0
        s = _sander(c)
        assert s["last_command"]["commanded"] == "off"
        assert s["state"] == {
            "value": "off", "at_rest": None,
            "source": "commanded by the gateway, not read back"}

    def test_nor_is_an_off_that_fails_after_one_that_went_through(
            self, fake, tmp_path, refuses):
        """The first "off" was carried out. Then a program on the
        controller sets the output, which the gateway cannot see, and the
        "off" that is sent for that is not carried out. What the gateway
        last got through was an "off", and the sander runs.

        The gateway cannot tell that sander from one that stands, so an
        "off" that fails does not leave an earlier "off" standing."""
        refuses["it"] = False
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        assert _off(c)["result"] == "ok"
        assert fake.state.do[OUTPUT] == 0
        fake.state.do[OUTPUT] = 1          # a program on the controller
        refuses["it"] = True
        assert _off(c)["result"].startswith("error")
        assert fake.state.do[OUTPUT] == 1            # it runs
        s = _sander(c)
        assert s["last_command"]["commanded"] == "off (failed)"
        assert s["state"]["value"] == "unknown"
        assert "was not carried out" in s["state"]["source"]

    def test_a_second_off_that_is_carried_out_is_the_one_on_record(
            self, fake, tmp_path):
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        assert _off(c)["result"] == "ok"
        first = _sander(c)["last_command"]
        assert _off(c)["result"] == "ok"
        second = _sander(c)["last_command"]
        assert second["commanded"] == "off"
        assert second["at"] > first["at"]

    def test_a_restart_does_not_make_it_off(self, fake, tmp_path, refuses):
        first, second = tmp_path / "a", tmp_path / "b"
        first.mkdir()
        c = _gateway(fake, first)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        _off(c)
        shutil.copytree(first, second)
        s = _sander(_gateway(fake, second))
        assert s["last_command"]["commanded"] == "off (failed)"
        assert s["state"]["value"] == "unknown"
        assert "was not carried out" in s["state"]["source"]
        assert "before the gateway's last restart" in s["state"]["source"]

    def test_a_word_the_gateway_does_not_know_is_not_off(
            self, fake, tmp_path):
        """The record is a file, and another version of the gateway may
        have written it."""
        first, second = tmp_path / "a", tmp_path / "b"
        first.mkdir()
        c = _gateway(fake, first)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        shutil.copytree(first, second)
        (kept,) = second.rglob(sanding_api.SANDER_STATE_FILENAME)
        record = json.loads(kept.read_text())
        assert record["commanded"] == "on"
        record["commanded"] = "off (not confirmed)"
        kept.write_text(json.dumps(record))
        s = _sander(_gateway(fake, second))
        assert s["last_command"]["commanded"] == "off (not confirmed)"
        assert s["state"]["value"] == "unknown"
        assert "'off (not confirmed)'" in s["state"]["source"]
        assert "by eye" in s["state"]["source"]


class TestASanderOnTheNetwork:
    """Its feed answers "is it running?". What the record is read for
    there is the report of a stop that could not reach its box."""

    @pytest.fixture
    def box(self):
        with FakeSanderBox(feed_interval_s=0.03) as b:
            yield b

    def test_the_feed_still_says_that_it_runs(self, fake, tmp_path, box):
        c = _gateway(fake, tmp_path, safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=3000)
        box.answer_commands = False
        assert _off(c)["result"].startswith("error")
        s = _sander(c)
        assert s["last_command"]["commanded"] == "off (failed)"
        assert s["state"]["value"] == "on"
        assert "status feed" in s["state"]["source"]

    def test_a_stop_that_cannot_reach_it_is_a_failed_stop(
            self, fake, tmp_path, box, monkeypatch):
        """The sander runs, its box drops off the network, and the "off"
        fails. A stop that follows cannot reach the box either. The gateway
        did start that sander, and nothing has stopped it."""
        monkeypatch.setattr(sanding_api, "SANDER_OFF_CONFIRM_S", 0.2)
        c = _gateway(fake, tmp_path, safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=3000)
        box.close()
        assert _off(c)["result"].startswith("error")
        assert _sander(c)["last_command"]["commanded"] == "off (failed)"
        # Until the last the feed said is history, it is what says "runs".
        assert _until(lambda: not _sander(c)["live"]["fresh"], 6.0)
        out = stopping.safe_stop(app_mod.driver, ())
        assert str(out["results"]["SanderStop"]).startswith("error"), out
        assert "SanderStop" in out["failed"] and out["ok"] is False

    def test_a_stop_of_a_sander_that_was_switched_off_is_not(
            self, fake, tmp_path, box, monkeypatch):
        """The control: the "off" went through, and then the box drops
        off. A stop that cannot reach it has nothing to stop."""
        monkeypatch.setattr(sanding_api, "SANDER_OFF_CONFIRM_S", 0.2)
        c = _gateway(fake, tmp_path, safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=3000)
        assert _off(c)["result"] == "ok"
        box.close()
        assert _until(lambda: not _sander(c)["live"]["fresh"], 6.0)
        out = stopping.safe_stop(app_mod.driver, ())
        assert "not reached" in out["results"]["SanderStop"]
        assert "SanderStop" not in out["failed"]

    def test_nor_does_a_failed_off_leave_an_earlier_off_standing(
            self, fake, tmp_path, box, monkeypatch):
        """Switched off through the gateway, and started again at the
        box's own address, which the gateway has no part in. Then the box
        drops off the network: an "off" cannot reach it, and neither can a
        stop. The gateway had not started that sander. But it knew that it
        ran, and its "off" for it was not carried out."""
        monkeypatch.setattr(sanding_api, "SANDER_OFF_CONFIRM_S", 0.2)
        c = _gateway(fake, tmp_path, safe_outputs=())
        h = _a_sander_on_the_network(c, box.port)
        _switch_on(c, h, speed_rpm=3000)
        assert _off(c)["result"] == "ok"
        urllib.request.urlopen(
            f"http://{box.host}:{box.port}/api/dc/sdr/start/0/3000",
            timeout=2.0).close()
        assert box.running
        assert _until(lambda: _sander(c)["state"]["value"] == "on", 3.0)
        box.close()
        assert _off(c)["result"].startswith("error")
        assert _sander(c)["last_command"]["commanded"] == "off (failed)"
        assert _until(lambda: not _sander(c)["live"]["fresh"], 6.0)
        out = stopping.safe_stop(app_mod.driver, ())
        assert str(out["results"]["SanderStop"]).startswith("error"), out
        assert "SanderStop" in out["failed"] and out["ok"] is False


# --------------------------------------------------------------------------
# What a person sees: the console's card and the gateway's own page, each
# given the gateway's answer as it came.
# --------------------------------------------------------------------------

def _node() -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    return node


def _the_card_shows(tmp_path, answer) -> dict:
    """What the console's sander card makes of the gateway's answer: the
    class and the words of its tag, and the lines under it. The card's own
    module is run by node, with stand-ins for the page's elements that
    keep what is written to them."""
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
        "  cls: made['#sd-tag'].className,\n"
        "  text: made['#sd-tag'].textContent,\n"
        "  why: made['#sd-why'].innerHTML }));\n"
        "process.exit(0);\n")
    shown = json.loads(subprocess.run(
        [node, "run.js"], cwd=work, check=True, capture_output=True,
        text=True).stdout)
    assert shown.pop("hidden") is False
    shown["why"] = [html.unescape(line) for line in
                    re.findall(r"<div[^>]*>(.*?)</div>", shown["why"])]
    return shown


class TestTheConsolesCard:
    def test_a_failed_off_of_a_sander_on_an_output(
            self, fake, tmp_path, refuses):
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        _off(c)
        assert _the_card_shows(tmp_path, _sander(c)) == {
            "cls": "tag bad", "text": "state UNKNOWN",
            "why": ['The last "off" was not carried out. It may still be '
                    "spinning: check it by eye before anyone goes near it, "
                    "and press Stop again."]}

    def test_an_off_that_went_through(self, fake, tmp_path):
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        assert _off(c)["result"] == "ok"
        assert _the_card_shows(tmp_path, _sander(c)) == {
            "cls": "tag", "text": "commanded off — not read back", "why": []}

    def test_an_on(self, fake, tmp_path):
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        assert _the_card_shows(tmp_path, _sander(c)) == {
            "cls": "tag warn", "text": "commanded on — not read back",
            "why": []}

    @pytest.fixture
    def gone(self, fake, tmp_path, monkeypatch):
        """A gateway with a sander on the network that runs, and whose box
        has dropped off the network. Yields the client; the feed's last
        word is still fresh."""
        monkeypatch.setattr(sanding_api, "SANDER_OFF_CONFIRM_S", 0.2)
        with FakeSanderBox(feed_interval_s=0.03) as box:
            c = _gateway(fake, tmp_path, safe_outputs=())
            h = _a_sander_on_the_network(c, box.port)
            _switch_on(c, h, speed_rpm=3000)
            box.close()
            yield c

    def test_a_failed_off_of_a_sander_whose_box_is_gone(self, gone, tmp_path):
        assert _off(gone)["result"].startswith("error")
        assert _until(lambda: not _sander(gone)["live"]["fresh"], 6.0)
        shown = _the_card_shows(tmp_path, _sander(gone))
        assert (shown["cls"], shown["text"]) == ("tag bad", "state UNKNOWN")
        feed, record = shown["why"]
        assert feed.startswith("The sander's status feed is not answering")
        assert record.startswith('The last "off" was not carried out.')
        assert "It may still be spinning: check it by eye" in record

    def test_a_sander_whose_box_is_gone_while_it_runs(self, gone, tmp_path):
        """As before: the last command was an "on"."""
        assert _until(lambda: not _sander(gone)["live"]["fresh"], 6.0)
        shown = _the_card_shows(tmp_path, _sander(gone))
        assert (shown["cls"], shown["text"]) == ("tag bad", "state UNKNOWN")
        feed, record = shown["why"]
        assert feed.startswith("The sander's status feed is not answering")
        assert record == ("It was last commanded ON. It may still be "
                          "spinning: check it by eye before anyone goes "
                          "near it.")

# --------------------------------------------------------------------------
# The gateway's own page.
# --------------------------------------------------------------------------

PAGE = pathlib.Path(sanding_api.__file__).parent / "ui" / "sanding.html"


def _function(page: str, name: str) -> str:
    """The page's function `name`, as it stands in the page: from its
    first line to the line before the next function."""
    start = page.index(f"\nfunction {name}(")
    return page[start:page.index("\nfunction ", start + 1)]


def _the_page_shows(tmp_path, answer) -> dict:
    """What the page's own renderSander() makes of the gateway's answer:
    the class and the words of the sander's pill, and the line under it.
    The function is run by node, with stand-ins for the page's elements
    that keep what is written to them."""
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
        "console.log(JSON.stringify({ cls: made.sstate.className,\n"
        "  text: made.sstate.textContent,\n"
        "  detail: made.sdetail.textContent }));\n")
    return json.loads(subprocess.run(
        [node, str(script)], check=True, capture_output=True,
        text=True).stdout)


class TestTheGatewaysOwnPage:
    def test_a_failed_off_is_not_shown_as_a_sander_that_stands(
            self, fake, tmp_path, refuses):
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        _off(c)
        shown = _the_page_shows(tmp_path, _sander(c))
        assert shown["cls"] == "pill bad"
        assert shown["text"] == "commanded off (failed)"
        assert "was not carried out" in shown["detail"]
        assert "may be running" in shown["detail"]

    def test_an_off_that_went_through_is(self, fake, tmp_path):
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        assert _off(c)["result"] == "ok"
        shown = _the_page_shows(tmp_path, _sander(c))
        assert shown["cls"] == "pill idle"
        assert shown["text"] == "commanded off"
        assert "was not carried out" not in shown["detail"]
        assert shown["detail"].endswith("Output state cannot be read back.")

    def test_an_on_reads_as_it_did(self, fake, tmp_path):
        c = _gateway(fake, tmp_path)
        h = _a_sander_on_an_output(c)
        _switch_on(c, h)
        shown = _the_page_shows(tmp_path, _sander(c))
        assert (shown["cls"], shown["text"]) == ("pill warn", "commanded on")
