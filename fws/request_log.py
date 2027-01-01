"""Which requests get a line in the gateway's log.

The web server writes a line for every request it answers. A cell's own
programs read the gateway many times a second, so nearly all of those lines
are reads that went well, and on a computer with a small journal they push
out everything else. On an FR20 cell the journal reached back less than ten
hours when it was read on 1 Jan 2027, by the site's notes because of the
request lines. Whether the gateway had written anything the evening before,
when a device's feed was lost, could not be read there any more.

`server.access_log` says which requests get a line:

- `all`, unless the site sets another: every request, as before there was
  this setting.
- `changes`: a request that can change something (every method but GET,
  HEAD and OPTIONS), and a request that was refused or failed (answered 400
  or above). Left out of the first is the lease's keep-alive while it goes
  well: a client that holds control sends one every few seconds, and the
  end of a lease is in the log by itself, as the release or as the
  watchdog's line.
- `off`: none.

`all` stays what a gateway does unless told, because the lines are read by
programs too. At that cell a client looks through the last half minute of
them before it starts a program, to see whether a console page is open or
another client is reading. With no line for a read it would find nothing
and take that for quiet. A default that changed under it would have
switched that check off without a word. So a site sets `changes` in its own
file, once it knows that nothing of its own reads these lines.

What the gateway writes itself (why a request was refused or failed, a
status connection that ended, the watchdog's stop) is not one of these lines
and is written in every mode. So are the web server's other lines, such as a
WebSocket that opens or closes.

The line is the web server's own, and it is judged by the record that server
builds for it on `uvicorn.access`: the client's address, the method, the
path with its query string, the HTTP version and the status. A record of any
other shape on that logger is let through: what this module cannot read, it
does not drop. tests/test_what_the_request_log_keeps.py holds it to the
lines of a gateway that runs as its own process.
"""
from __future__ import annotations

import logging
import threading

#: The words `server.access_log` takes; the first is the default.
MODES = ("all", "changes", "off")

#: What each word keeps, as every place that shows the settings says it:
#: the lines at a start, `fws --check` and `GET /api/v1/system/health`. A
#: log with no line for a read can be taken for a gateway nobody asked.
SAYS = {
    "all": 'all -- every request writes a line (access_log = "changes" '
           'leaves out the reads that went well)',
    "changes": "changes -- a read or a lease keep-alive that went well "
               "writes no line; every other request writes one",
    "off": "OFF -- no request writes a line",
}

#: The logger the web server writes its request lines to.
LOGGER = "uvicorn.access"

#: Methods that ask and change nothing.
READS = frozenset({"GET", "HEAD", "OPTIONS"})

#: Requests that are no reads and are routine all the same: the lease's
#: keep-alive, sent every few seconds for as long as a client holds control.
KEEP_ALIVES = frozenset({"/api/v1/control/heartbeat"})


def keeps(mode: str, method: str, path: str, status: int) -> bool:
    """Whether a request answered with `status` gets a line under `mode`.
    `path` may carry a query string."""
    if mode == "all":
        return True
    if mode == "off":
        return False
    if status >= 400:
        return True
    if method.upper() in READS:
        return False
    return path.partition("?")[0] not in KEEP_ALIVES


class KeepWhatMatters(logging.Filter):
    """Lets a request line through when `keeps` says so for its mode."""

    def __init__(self, mode: str) -> None:
        super().__init__()
        self.mode = mode

    def filter(self, record: logging.LogRecord) -> bool:
        # The server writes this line while it answers the request, so an
        # error from here would go up into that answer, a stop's too.
        # Whatever cannot be judged is written.
        try:
            args = record.args
            if not isinstance(args, tuple) or len(args) != 5:
                return True
            _client, method, path, _version, status = args
            if not (isinstance(method, str) and isinstance(path, str)
                    and isinstance(status, int)):
                return True
            return keeps(self.mode, method, path, status)
        except Exception:
            return True


class _Run:
    """One gateway's run in this process, and the word it was started
    with."""

    __slots__ = ("mode",)

    def __init__(self, mode: str) -> None:
        self.mode = mode


#: The runs that are up, oldest first. The logger is the process's: one
#: process runs one gateway, and a test suite runs several, one inside or
#: after another.
_runs: list[_Run] = []
_lock = threading.Lock()


def _hold_to_the_newest() -> None:
    """One filter with the word of the run that started last, and no filter
    when no run is up. Called with the lock held."""
    logger = logging.getLogger(LOGGER)
    ours = [f for f in logger.filters if isinstance(f, KeepWhatMatters)]
    if not _runs:
        for f in ours:
            logger.removeFilter(f)
    elif ours:
        ours[0].mode = _runs[-1].mode
    else:
        logger.addFilter(KeepWhatMatters(_runs[-1].mode))


def install(mode: str) -> _Run:
    """Hold the web server's request lines to `mode` for a gateway's run.
    What comes back is that run: give it to `leave` when the run ends.

    The word holds for the run and no longer. A filter left on the logger
    would drop the lines of whatever uses the logger next in the process.
    Of several runs, the one that started last says what is kept, and when
    it ends the one before it does again.

    The filter sits on the logger, not on its handlers: the server sets up
    its handlers anew when it starts, and a filter on the logger stays.
    """
    if mode not in MODES:
        raise ValueError(
            f"server.access_log is {mode!r}; it is one of "
            + ", ".join(MODES))
    run = _Run(mode)
    with _lock:
        _runs.append(run)
        _hold_to_the_newest()
    return run


def leave(run: _Run) -> None:
    """The end of a run that `install` began. A run that has been left
    already is left alone."""
    with _lock:
        if run in _runs:
            _runs.remove(run)
        _hold_to_the_newest()
