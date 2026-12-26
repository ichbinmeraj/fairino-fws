"""The console and a notice on the start of the loaded program.

A client that has plans for a program leaves a short text on its start
(tests/test_a_notice_on_the_start.py). The gateway gives it with
`GET /execution` while that program is the loaded one, and refuses a start
with it unless the start names it as seen.

Seen at a cell with an FR20 (26 Dec 2026, gateway 0.1.0a25): a client had
loaded a program and given control back, and the program was started from
the console, which skipped the checks that client makes last before a
start. The page had nothing to show: nobody could tell it that somebody
had plans for the loaded program.

The console has two Run buttons, on Programs and on Develop. Both go
through one flow, in startnotice.js, run here by node with a gateway and a
person made of lists: what the gateway answers to each start, and what the
person says to each question. What is held:

- a notice the page knows of is asked about before anything is sent;
- "Not now" sends nothing;
- the question whether the cell is clear is the last one before a start
  that the gateway carries out, also when a notice turns up late;
- the start names a notice as seen only after a person said so, and names
  the one that person was shown: another notice in its place is shown too;
- no question is asked twice for the same answer of the gateway.

What the pages show and send is in
tests/console/browser/test_start_notice_page.py.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from fws_console import WEB

JS = WEB / "js"

TEXT = "The checks for this run are not on yet. Start it from the job page."
CLEAR = ("running a program commands motion the gateway does not bound -- "
         "FWS's jog limits and kinematics pre-flight do not apply. Clear "
         "the cell, then resend with confirm=true")
NOTICE = {"id": "a1b2c3d4e5f6", "program": "job.lua", "text": TEXT,
          "by": "job-runner", "set_at": 1000.0, "expires_at": 1900.0,
          "expires_in_s": 900.0}
LATER = {**NOTICE, "id": "0f0e0d0c0b0a",
         "text": "The checks are on. Start it from the job page."}

ASK_CONFIRM = {"status": 400, "detail": CLEAR}


def held(notice):
    """What the gateway answers to a start that does not name `notice`."""
    return {"status": 409, "detail": {
        "code": "start_notice",
        "message": f'/fruser/job.lua was NOT started: a notice from '
                   f'{notice["by"]} stands on it: "{notice["text"]}" Show '
                   f'it to whoever asked for this start. If they want the '
                   f'start all the same, send it again with '
                   f'start_notice_seen="{notice["id"]}".',
        "notice": notice}}


HELD = held(NOTICE)
FAULTED = {"status": 409, "detail": "controller is faulted (main 1, sub "
                                    "2); reset errors before running"}

HARNESS = r"""
const m = await import('./startnotice.js');
const job = JSON.parse(process.argv[2]);
if (job.call) {
  console.log(JSON.stringify(job.args.map((a) => m[job.call](...a))));
} else {
  const posted = [];
  const asked = [];
  const answers = [...job.answers];
  const post = async (body) => {
    posted.push(body);
    const a = answers.shift();
    if (!a || a === 'ok') return { running: true };
    const d = a.detail;
    const e = new Error(typeof d === 'string' ? d : d.message);
    e.status = a.status;
    e.body = { detail: d };
    throw e;
  };
  const person = (name, says) => async (shown) => {
    asked.push([name, typeof shown === 'string' ? shown : shown.text]);
    return says.length ? says.shift() : false;
  };
  let out;
  try {
    out = { result: await m.startLoaded({
      post, known: job.known ?? null,
      ask: person('notice', [...(job.notice || [])]),
      clear: person('clear', [...(job.clear || [])]),
    }) };
  } catch (e) {
    out = { thrown: { status: e.status ?? null, message: e.message } };
  }
  console.log(JSON.stringify({ ...out, posted, asked }));
}
"""


def node(tmp_path, job):
    exe = shutil.which("node")
    if not exe:
        pytest.skip("node is not installed")
    for name in ("startnotice.js", "ui.js", "words.js"):
        shutil.copy(JS / name, tmp_path / name)
    (tmp_path / "package.json").write_text('{"type": "module"}')
    (tmp_path / "run.mjs").write_text(HARNESS)
    done = subprocess.run([exe, "run.mjs", json.dumps(job)], cwd=tmp_path,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def call(tmp_path, name, *argument_lists):
    """`name(*arguments)` of startnotice.js, for each list of arguments."""
    return node(tmp_path, {"call": name, "args": list(argument_lists)})


def start(tmp_path, answers, known=None, notice=(), clear=()):
    """Press Run: `answers` is what the gateway says to each start in turn
    ("ok" or a refusal), `notice` and `clear` what the person says to each
    question about a notice and about the cell."""
    return node(tmp_path, {"answers": list(answers), "known": known,
                           "notice": list(notice), "clear": list(clear)})


SEEN = {"start_notice_seen": NOTICE["id"]}
CONFIRMED = {"confirm": True}
BOTH = {"confirm": True, "start_notice_seen": NOTICE["id"]}


# ------------------------------------------------------- without a notice
class TestRunWithoutANotice:
    def test_the_gateway_asks_whether_the_cell_is_clear_and_then_starts(
            self, tmp_path):
        got = start(tmp_path, [ASK_CONFIRM, "ok"], clear=[True])
        assert got["posted"] == [{}, CONFIRMED]
        assert got["asked"] == [["clear", CLEAR]]
        assert got["result"] == {"started": True, "confirmed": True,
                                 "noticeSeen": False}

    def test_no_to_that_question_sends_no_start(self, tmp_path):
        got = start(tmp_path, [ASK_CONFIRM, "ok"], clear=[False])
        assert got["posted"] == [{}]
        assert got["result"] == {"started": False,
                                 "declined": "confirmation",
                                 "message": CLEAR}

    def test_a_gateway_that_asks_for_no_confirmation_starts_at_once(
            self, tmp_path):
        """Under full access the gateway does not ask."""
        got = start(tmp_path, ["ok"])
        assert got["posted"] == [{}]
        assert got["asked"] == []
        assert got["result"] == {"started": True, "confirmed": False,
                                 "noticeSeen": False}

    def test_another_refusal_is_passed_on_and_nothing_is_asked(
            self, tmp_path):
        got = start(tmp_path, [FAULTED])
        assert got["thrown"] == {"status": 409,
                                 "message": FAULTED["detail"]}
        assert got["asked"] == []

    def test_a_refusal_after_the_confirmation_is_passed_on(self, tmp_path):
        got = start(tmp_path, [ASK_CONFIRM, FAULTED], clear=[True])
        assert got["thrown"]["status"] == 409
        assert got["posted"] == [{}, CONFIRMED]

    def test_a_gateway_that_asks_again_is_not_asked_a_third_time(
            self, tmp_path):
        got = start(tmp_path, [ASK_CONFIRM, ASK_CONFIRM, "ok"],
                    clear=[True, True])
        assert got["thrown"] == {"status": 400, "message": CLEAR}
        assert got["posted"] == [{}, CONFIRMED]
        assert got["asked"] == [["clear", CLEAR]]


# ------------------------------------------------ a notice the page knows
class TestRunWithANoticeThePageKnows:
    def test_the_notice_is_asked_about_before_anything_is_sent(
            self, tmp_path):
        got = start(tmp_path, ["ok"], known=NOTICE, notice=[False])
        assert got["asked"] == [["notice", TEXT]]
        assert got["posted"] == []
        assert got["result"] == {"started": False, "declined": "notice"}

    def test_start_anyway_then_the_cell_and_then_the_start(self, tmp_path):
        got = start(tmp_path, [ASK_CONFIRM, "ok"], known=NOTICE,
                    notice=[True], clear=[True])
        assert got["asked"] == [["notice", TEXT], ["clear", CLEAR]]
        assert got["posted"] == [SEEN, BOTH]
        assert got["result"] == {"started": True, "confirmed": True,
                                 "noticeSeen": True}

    def test_no_to_the_cell_sends_no_start(self, tmp_path):
        got = start(tmp_path, [ASK_CONFIRM, "ok"], known=NOTICE,
                    notice=[True], clear=[False])
        assert got["posted"] == [SEEN]
        assert got["result"]["started"] is False
        assert got["result"]["declined"] == "confirmation"

    def test_it_is_not_asked_about_twice(self, tmp_path):
        """A gateway that still holds the start for the notice that the
        start named as seen is not this gateway. Its refusal is shown and
        nobody is asked again."""
        got = start(tmp_path, [ASK_CONFIRM, HELD, "ok"], known=NOTICE,
                    notice=[True, True], clear=[True, True])
        assert got["thrown"]["status"] == 409
        assert got["asked"] == [["notice", TEXT], ["clear", CLEAR]]
        assert got["posted"] == [SEEN, BOTH]

    def test_another_notice_in_its_place_is_asked_about_too(self, tmp_path):
        """The person said "start anyway" to the notice they were shown.
        Another one took its place before the start arrived. That one is
        shown, and the cell is asked about again after it."""
        got = start(tmp_path, [ASK_CONFIRM, held(LATER), ASK_CONFIRM, "ok"],
                    known=NOTICE, notice=[True, True], clear=[True, True])
        assert got["asked"] == [["notice", TEXT], ["clear", CLEAR],
                                ["notice", LATER["text"]], ["clear", CLEAR]]
        seen_later = {"start_notice_seen": LATER["id"]}
        assert got["posted"] == [SEEN, BOTH, seen_later,
                                 {"confirm": True, **seen_later}]
        assert got["result"] == {"started": True, "confirmed": True,
                                 "noticeSeen": True}

    def test_not_now_to_the_other_notice_ends_it(self, tmp_path):
        got = start(tmp_path, [ASK_CONFIRM, held(LATER), "ok"],
                    known=NOTICE, notice=[True, False], clear=[True])
        assert got["posted"] == [SEEN, BOTH]
        assert got["result"] == {"started": False, "declined": "notice"}

    @pytest.mark.parametrize("known", [
        None, {}, {"text": ""}, {"text": "   "}, {"text": 5}, "a string",
        {"by": "job-runner"}, {"text": TEXT}, {"id": "", "text": TEXT},
        {"id": 7, "text": TEXT}, {"id": "a1b2", "text": ""},
        {"id": "a1b2", "text": "   "}, {"id": "a1b2", "text": 5},
    ])
    def test_what_is_no_notice_is_not_asked_about(self, tmp_path, known):
        got = start(tmp_path, [ASK_CONFIRM, "ok"], known=known,
                    clear=[True])
        assert got["asked"] == [["clear", CLEAR]]
        assert got["posted"] == [{}, CONFIRMED]


# -------------------------------------------- a notice that turns up late
class TestANoticeThePageDidNotKnowOf:
    """Left after the page last looked, at most two seconds before."""

    def test_it_is_shown_and_the_cell_is_asked_about_again_after_it(
            self, tmp_path):
        got = start(tmp_path, [ASK_CONFIRM, HELD, ASK_CONFIRM, "ok"],
                    notice=[True], clear=[True, True])
        assert got["asked"] == [["clear", CLEAR], ["notice", TEXT],
                                ["clear", CLEAR]]
        assert got["posted"] == [{}, CONFIRMED, SEEN, BOTH]
        assert got["result"] == {"started": True, "confirmed": True,
                                 "noticeSeen": True}

    def test_not_now_ends_it(self, tmp_path):
        got = start(tmp_path, [ASK_CONFIRM, HELD, "ok"], notice=[False],
                    clear=[True])
        assert got["posted"] == [{}, CONFIRMED]
        assert got["result"] == {"started": False, "declined": "notice"}

    def test_under_full_access_the_notice_is_the_one_question(
            self, tmp_path):
        got = start(tmp_path, [HELD, "ok"], notice=[True])
        assert got["asked"] == [["notice", TEXT]]
        assert got["posted"] == [{}, SEEN]
        assert got["result"] == {"started": True, "confirmed": False,
                                 "noticeSeen": True}

    @pytest.mark.parametrize("notice", [None, {"text": TEXT}, {"id": "x"}])
    def test_a_refusal_that_gives_no_notice_to_name_is_passed_on(
            self, tmp_path, notice):
        """A start can only name a notice that it was given, with its id
        and its text. Without one there is nothing to ask a person about."""
        refusal = {"status": 409, "detail": {
            "code": "start_notice", "message": "x.lua was NOT started",
            **({} if notice is None else {"notice": notice})}}
        got = start(tmp_path, [refusal, "ok"], notice=[True])
        assert got["thrown"] == {"status": 409,
                                 "message": "x.lua was NOT started"}
        assert got["asked"] == []
        assert got["posted"] == [{}]

    @pytest.mark.parametrize("status, code", [
        (409, "something_else"), (409, None), (423, "start_notice"),
    ])
    def test_only_that_refusal_is_a_notice(self, tmp_path, status, code):
        """409 with the code start_notice. Any other refusal is passed on
        as it came, whatever it carries."""
        refusal = {"status": status, "detail": {
            **({} if code is None else {"code": code}),
            "message": "x.lua was NOT started", "notice": NOTICE}}
        got = start(tmp_path, [refusal, "ok"], notice=[True])
        assert got["thrown"] == {"status": status,
                                 "message": "x.lua was NOT started"}
        assert got["asked"] == []
        assert got["posted"] == [{}]


# ---------------------------------------------------------------- its words
class TestTheWordsForANotice:
    def test_who_left_it_and_for_how_long_it_stands(self, tmp_path):
        got, = call(tmp_path, "noticeWords", [NOTICE])
        assert got == {"text": TEXT, "from": "Left by job-runner.",
                       "lapses": "It lapses in 15 min."}

    @pytest.mark.parametrize("by", ["anonymous", "", "  ", None, 7])
    def test_a_client_that_gave_no_name(self, tmp_path, by):
        got, = call(tmp_path, "noticeWords", [{**NOTICE, "by": by}])
        assert got["from"] == "Left by a client that gave no name."

    @pytest.mark.parametrize("left", [None, "soon", -1, float("nan")])
    def test_no_time_where_the_answer_gives_none(self, tmp_path, left):
        notice = {**NOTICE, "expires_in_s": left}
        if isinstance(left, float):          # JSON has no NaN
            del notice["expires_in_s"]
        got, = call(tmp_path, "noticeWords", [notice])
        assert got["lapses"] == ""

    def test_the_text_without_the_blanks_around_it(self, tmp_path):
        got, = call(tmp_path, "noticeWords",
                    [{**NOTICE, "text": f"  {TEXT} "}])
        assert got["text"] == TEXT

    @pytest.mark.parametrize("what", [None, {}, {"text": ""}, "text", 5,
                                      {"text": TEXT},
                                      {"id": "a1b2", "text": "  "}])
    def test_none_for_what_is_no_notice(self, tmp_path, what):
        assert call(tmp_path, "noticeWords", [what]) == [None]
        assert call(tmp_path, "noticeHtml", [what]) == [""]

    def test_how_long_in_words(self, tmp_path):
        seconds = [0, 59.9, 60, 89, 900, 7199, 7200, 86400]
        got = call(tmp_path, "howLong", *[[s] for s in seconds])
        assert got == ["less than a minute", "less than a minute", "1 min",
                       "1 min", "15 min", "120 min", "2 h", "24 h"]

    def test_on_the_page_nothing_of_it_is_markup(self, tmp_path):
        """The text and the name come from a client."""
        bad = '<img src=x onerror="alert(1)">'
        html, = call(tmp_path, "noticeHtml",
                     [{"id": "a1", "text": bad, "by": bad,
                       "expires_in_s": 60}])
        assert "<img" not in html
        assert html.count("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;") == 2

    def test_the_line_for_the_activity_list(self, tmp_path):
        done = [{"confirmed": False, "noticeSeen": False},
                {"confirmed": True, "noticeSeen": False},
                {"confirmed": True, "noticeSeen": True},
                {"confirmed": False, "noticeSeen": True}]
        assert call(tmp_path, "startedLine", *[[d] for d in done]) == [
            "run", "run (confirmed)", "run (confirmed, notice seen)",
            "run (notice seen)"]

    def test_on_the_page_it_says_that_run_asks_first(self, tmp_path):
        html, = call(tmp_path, "noticeHtml", [NOTICE])
        assert TEXT in html
        assert ("Left by job-runner. It lapses in 15 min. Run asks about "
                "it first.") in html


# ------------------------------------------------- what the gateway says of it
LEFT = {"kind": "audit.program.start_notice", "action": "program.start_notice",
        "actor": "job-runner", "name": "job.lua", "text": TEXT, "ttl_s": 60,
        "renewed": False}
OFF = {"kind": "audit.program.start_notice_cleared", "actor": "job-runner",
       "name": "job.lua", "text": TEXT}


class TestTheActivityListAndTheGatewaysEvents:
    """The gateway says on its event stream that a notice was left or
    taken off, and by whom. The activity list says it once."""

    def test_who_left_which_notice_on_which_program(self, tmp_path):
        assert call(tmp_path, "noticeEventLine", [LEFT]) == [
            f"job-runner left a notice on the start of job.lua: {TEXT}"]

    def test_a_renewal_is_not_said_again(self, tmp_path):
        """A client that keeps the time of its notice short leaves it
        again every so often. The gateway marks those."""
        assert call(tmp_path, "noticeEventLine",
                    [{**LEFT, "renewed": True}]) == [""]

    def test_who_took_it_off(self, tmp_path):
        assert call(tmp_path, "noticeEventLine", [OFF]) == [
            "job-runner took the notice off the start of job.lua"]

    def test_a_clear_that_found_no_notice_took_nothing_off(self, tmp_path):
        assert call(tmp_path, "noticeEventLine",
                    [{**OFF, "text": None}]) == [""]

    @pytest.mark.parametrize("actor", ["anonymous", "", "  ", None, 7])
    def test_a_client_that_gave_no_name(self, tmp_path, actor):
        got = call(tmp_path, "noticeEventLine",
                   [{**LEFT, "actor": actor}], [{**OFF, "actor": actor}])
        assert got == [
            f"a client left a notice on the start of job.lua: {TEXT}",
            "a client took the notice off the start of job.lua"]

    @pytest.mark.parametrize("event", [
        {"kind": "audit.execution.run", "program": "/fruser/job.lua"},
        {"kind": "audit.program.upload", "name": "job.lua"},
        {}, None, "text",
    ])
    def test_nothing_for_any_other_event(self, tmp_path, event):
        assert call(tmp_path, "noticeEventLine", [event]) == [""]
