"""The console says who it is.

The gateway lists who asked it what (`GET /api/v1/system/clients`), each
client under the name it gave itself. A program of a cell that has to know
whether a page is open finds the console there by its name, on the page's
requests and on its two streams, for as long as the page is open.

These read the files. tests/console/browser/
test_the_console_names_itself_page.py opens the page and asks the gateway.
"""
from __future__ import annotations

import re

from fws import clients_seen
from fws_console import WEB

API = (WEB / "js" / "api.js").read_text(encoding="utf-8")
STREAM = (WEB / "js" / "stream.js").read_text(encoding="utf-8")


def test_the_name_is_one_the_gateway_takes():
    [name] = re.findall(r"^export const CLIENT_NAME = '([^']*)';", API, re.M)
    assert name == "fws-console"
    assert clients_seen._NAME.match(name)


def test_the_streams_and_the_requests_carry_one_name():
    """The module of the streams imports nothing, and other modules are
    run without a browser on that footing. So it has the name once more,
    and this holds the two together."""
    [on_requests] = re.findall(
        r"^export const CLIENT_NAME = '([^']*)';", API, re.M)
    [on_streams] = re.findall(
        r"^const CLIENT_NAME = '([^']*)';", STREAM, re.M)
    assert on_streams == on_requests
    assert not re.search(r"^import\b", STREAM, re.M)


def test_the_header_is_the_one_the_gateway_reads():
    assert "'X-FWS-Client': CLIENT_NAME" in API
    assert clients_seen.NAME_HEADER == b"x-fws-client"


def test_every_request_the_page_sends_takes_its_headers_from_one_place():
    """Two places send a request to the API: the one every call goes
    through, and the download of a file. A third that built its own
    headers would be a request without the name."""
    assert API.count("fetch(") == 2
    assert API.count("this.headers()") == 2


def test_both_streams_offer_the_name_as_a_subprotocol():
    """A browser cannot set a header on a WebSocket."""
    assert "`fws.client.${CLIENT_NAME}`" in STREAM
    assert clients_seen.WS_NAME_PREFIX == "fws.client."
    assert STREAM.count("wsProtocols(this.getKey())") == 2
