"""Every arm kin.js says has a body ships one the viewer can draw."""
import json
import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "fws_console" / "web"
LINKS = ["base_link"] + [f"j{i}_Link" for i in range(1, 7)]


def meshed_ids():
    src = (WEB / "js" / "kin.js").read_text()
    block = re.search(r"export const MESHED = new Set\(\[(.*?)\]\)", src, re.S)
    assert block, "kin.js must declare MESHED"
    return re.findall(r"'([a-z0-9-]+)'", block.group(1))


def test_every_meshed_arm_has_a_file_with_seven_links():
    ids = meshed_ids()
    assert {"fr5", "fr20", "fr10", "fr30"} <= set(ids)
    for aid in ids:
        data = json.loads((WEB / "models" / f"{aid}.json").read_text())
        assert set(LINKS) <= set(data), aid
        for name in LINKS:
            v, f = data[name]["v"], data[name]["f"]
            assert v and f, (aid, name)
            assert all(len(p) == 3 for p in v), (aid, name)
            ok = all(len(t) == 3 and min(t) >= 0 and max(t) < len(v) for t in f)
            assert ok, (aid, name)


def test_no_model_file_without_an_entry():
    files = {p.stem for p in (WEB / "models").glob("*.json")}
    assert files == set(meshed_ids())


def test_notice_names_the_mesh_source():
    notice = (WEB.parent.parent / "NOTICE").read_text()
    assert "fairino_gazebo" in notice and "4dd54d3" in notice
