"""The controller fault table: the main/sub PAIR, never the numbers alone."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from fws import faults
from fws.protocol.error_codes import ERROR_CODES


class TestTheTable:
    def test_every_entry_has_a_group_and_a_description(self):
        for (main, sub), (text, _) in faults.FAULTS.items():
            assert main in faults.GROUPS, f"{main}/{sub} has no group"
            assert text and text.strip(), f"{main}/{sub} has no text"

    def test_the_sanding_fault_reads_as_what_happened(self):
        d = faults.describe_fault(1, 117)
        assert d["known"] and d["resettable"] is True
        assert d["group"] == "Command point error"
        assert "RY" in d["description"] and "angle" in d["description"]
        assert "max_ang" in d["what_to_do"]
        assert d["observed"], "1/117 was seen on the FR20"

    def test_distance_and_angle_limits_name_the_right_parameter(self):
        assert "max_dis" in faults.describe_fault(1, 115)["what_to_do"]
        assert "max_ang" in faults.describe_fault(1, 116)["what_to_do"]

    def test_a_fault_a_reset_cannot_clear_says_so(self):
        for pair in ((2, 3), (1, 30), (9, 10), (1, 20)):
            d = faults.describe_fault(*pair)
            assert d["resettable"] is False
            assert "reset does not clear" in d["what_to_do"], pair

    def test_an_unknown_pair_says_so_and_keeps_the_group(self):
        d = faults.describe_fault(1, 999)
        assert d["known"] is False and d["description"] is None
        assert d["group"] == "Command point error"
        assert "not in the 3.9.2 fault table" in d["note"]

    def test_an_unknown_main_code_guesses_nothing(self):
        d = faults.describe_fault(99, 1)
        assert d["known"] is False and d["group"] is None

    def test_no_fault(self):
        d = faults.describe_fault(0, 0)
        assert d["faulted"] is False
        assert faults.summary(0, 0) == "no fault"

    def test_summary_is_one_line(self):
        assert faults.summary(3, 2) == (
            "3/2 Soft limit exceeded: Axis 2 exceeded its soft limit")

    def test_the_return_code_table_is_a_different_numbering(self):
        """The reason this module exists: 7 in the SDK return-code table is
        a TPD file error, while main code 7 is an I/O fault."""
        assert "tpd" in ERROR_CODES[7].description.lower()
        assert faults.GROUPS[7] == "I/O error"


@pytest.fixture
def client(fake):
    from fws import app as app_mod
    from fws import config as config_mod
    app_mod.create_app(config_mod.load(**{
        "robot.ip": fake.host,
        "robot.rpc_port": fake.rpc_port,
        "robot.telemetry_port": fake.stream_port,
        "robot.upload_port": fake.upload_port,
        "robot.download_port": fake.download_port,
    }))
    with TestClient(app_mod.app) as c:
        yield c


class TestTheApi:
    def test_the_table_is_served_and_searchable(self, client):
        d = client.get("/api/v1/errors/faults").json()
        assert d["total"] == len(faults.FAULTS) == d["matched"]
        assert d["caveat"] and d["source"]
        d = client.get("/api/v1/errors/faults?q=constant force").json()
        assert {f["code"] for f in d["faults"]} == {
            "1/113", "1/114", "1/115", "1/116", "1/117", "1/118"}
        d = client.get("/api/v1/errors/faults?q=1/117").json()
        assert [f["code"] for f in d["faults"]] == ["1/117"]

    def test_one_fault_by_its_pair(self, client):
        d = client.get("/api/v1/errors/faults/4/7").json()
        assert d["description"] == "End effector collision"

    def test_a_latched_fault_event_carries_its_meaning(self):
        from fws.eventbus import EdgeDetector, EventBus
        bus = EventBus()
        got = []
        bus.publish = lambda kind, **kw: got.append((kind, kw))
        edges = EdgeDetector(bus)
        edges.fault(0, 0)
        edges.fault(1, 117)
        kind, kw = got[-1]
        assert kind == "fault.latched"
        assert kw["text"].startswith("1/117 Command point error")
        assert kw["resettable"] is True and "max_ang" in kw["what_to_do"]


class TestPerFirmware:
    """The fault table is Fairino's 3.9.2 one. On older robot software a
    meaning is uncertain, and a code the older manual does not list gets no
    3.9.2 label (1/149 on the FR20's 3.8.1.1, 16 Dec 2026)."""

    def test_1_149_on_3_8_1_gets_no_3_9_label(self):
        from fws.faults import describe_fault, summary
        d = describe_fault(1, 149, "v3.8.1.1")
        assert d["description"] is None and d["certainty"] == "unknown"
        assert d["resettable"] is None
        assert "status word" in d["table_3_9_2_says"]
        assert "not in the manual" in d["note"]
        assert "commanded move" in d["seen_on_this_firmware"]
        assert "status word" not in summary(1, 149, "v3.8.1.1")

    def test_3_9_and_later_keep_the_table(self):
        from fws.faults import describe_fault
        for sw in ("v3.9.2", "V4.0.2-QX"):
            d = describe_fault(1, 149, sw)
            assert d["certainty"] == "documented"
            assert "status word" in d["description"]

    def test_older_firmware_marks_meanings_uncertain(self):
        from fws.faults import describe_fault, summary
        d = describe_fault(4, 2, "v3.8.5.1")
        assert d["certainty"] == "uncertain" and d["description"]
        assert "uncertain" in summary(4, 2, "v3.8.5.1")

    def test_observed_on_our_firmware_stays_observed(self):
        from fws.faults import describe_fault
        assert describe_fault(1, 117, "v3.8.1.1")["certainty"] == "observed"

    def test_the_controllers_software_is_the_default(self, monkeypatch):
        from fws import faults
        monkeypatch.setattr(faults, "CURRENT_SOFTWARE", "v3.8.1.1")
        assert faults.describe_fault(1, 149)["description"] is None
