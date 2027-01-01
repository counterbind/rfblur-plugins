import json, os, time

import pytest
from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config
from rfblur.plugin_host import manifest as M

H = {"Authorization": "Bearer tok"}
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_manifest_asks_for_the_alert_scopes_and_declares_the_kind_it_pushes_with():
    m = M.load(open(os.path.join(HERE, "rfblur-plugin.json")).read())
    assert m["requires"] == ["alerts:raise@demo", "alerts:read@alert-demo.demo", "notify:send@demo"] and [n["kind"] for n in m["notifications"]] == ["demo"]


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        assert c.put("/api/plugins/v2/alert-demo", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
        yield c


def test_it_raises_updates_and_cancels_its_own_alert_and_reads_it_back(client):
    c = client
    r = c.post("/api/p/alert-demo/raise", json={"key": "k", "title": "Road closed", "severity": "warning", "expires_in": 600}, headers=H)
    assert r.status_code == 200 and r.json()["changed"] and r.json()["rev"] == 1, r.text
    assert c.post("/api/p/alert-demo/raise", json={"key": "k", "title": "Road closed at the bridge"}, headers=H).json()["rev"] == 2
    both = c.get("/api/p/alert-demo/list", headers=H).json()
    assert [a["title"] for a in both["mine"]] == ["Road closed at the bridge"] and [a["title"] for a in both["readable"]] == ["Road closed at the bridge"]
    assert [a["plugin"] for a in c.app.state.alert_book.listing(all_=True)["alerts"]] == ["alert-demo"]
    assert c.post("/api/p/alert-demo/raise", json={"key": "k", "title": "X", "severity": "loud"}, headers=H).status_code == 400
    assert c.post("/api/p/alert-demo/raise", json={"key": "g", "title": "X", "to": "group:nope"}, headers=H).status_code == 403          # groups:read was not granted: naming a group is refused the same for every group
    assert c.post("/api/p/alert-demo/cancel", json={"key": "other"}, headers=H).json() == {"cancelled": False}
    assert c.post("/api/p/alert-demo/cancel", json={"key": "k"}, headers=H).json() == {"cancelled": True}
    assert c.app.state.alert_book.listing(all_=True)["alerts"] == []
