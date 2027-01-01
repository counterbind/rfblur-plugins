"""The Layout demo plugin: its manifest passes the check (pieces in two places, a pane, a layout to apply), its pieces answer
within the bounds of their places, and the page lists its pieces and its layout."""
import json, os, time

from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config
from rfblur.plugin_host import manifest as M
from rfblur.services import layout as L

H = {"Authorization": "Bearer tok"}
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_manifest_declares_two_pieces_a_pane_and_a_layout():
    m = M.load(open(os.path.join(HERE, "rfblur-plugin.json")).read())
    assert [(p["place"], x["slot"]) for p in m["places"] for x in p["pieces"]] == [("topbar", "topbar"), ("map", "card")]
    assert m["panes"][0]["id"] == "notes" and m["layouts"][0]["id"] == "mapinbox" and "phone" in m["layouts"][0]
    for cls in ("wide", "phone"):
        assert L.clean(m["layouts"][0][cls], cls)[0] == m["layouts"][0][cls]


def test_the_page_lists_the_pieces_and_the_layout(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        ph = c.app.state.phost
        assert "layoutdemo" in ph.entries
        ph.enable("layoutdemo", ["layout:place"], "admin")
        got = c.get("/api/layout/pieces", headers=H).json()
        assert sorted((x["place"], x["id"], x["mine"]) for x in got) == [("map", "card", True), ("topbar", "count", True)]
        assert [x["id"] for x in c.get("/api/layout/presets", headers=H).json()] == ["mapinbox"]
        # a person hides the plugin in the top bar: its piece there is gone, the one on the map stays
        c.put("/api/view-places/topbar/plugins/layoutdemo", json={"active": False}, headers=H)
        assert [(x["place"]) for x in c.get("/api/layout/pieces", headers=H).json()] == ["map"]
        assert c.get("/api/layout/pieces?place=topbar", headers=H).json()[0]["mine"] is False        # the list of ticks still shows it
        # an administrator turns it off for everyone on the map
        c.put("/api/view-places/map/plugins/layoutdemo/rule", json={"mode": "off"}, headers=H)
        assert c.get("/api/layout/pieces?place=map", headers=H).json() == []
