"""A rule that starts from an alert also hears the one alert record (alert_changed): new alerts of other plugins, as far as Automation may read them."""
import time

import pytest
from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config

H = {"Authorization": "Bearer tok"}
GRANTS = ["positions:read@all?precision=exact", "messages:send?rate=lora:6/h,hf:3/h,ip:60/h,other:10/h", "alerts:raise", "alerts:read", "network:connect@any", "location:read", "metrics:read"]


def wait(test, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        if test():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/automation", json={"enabled": True, "optional": GRANTS}, headers=H).json()["enabled"]
        assert c0.put("/api/plugins/v2/alert-demo", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        for _ in range(100):
            if (c.app.state.host.get(rid).status or {}).get("state") == "connected" and len(c.get("/api/radios/%s/channels" % rid, headers=H).json() or []) > 1:
                break
            time.sleep(0.1)
        c.rid = rid
        c.auto = c.app.state.phost.ctxs["automation"].automation
        yield c


def tx(c):
    return [(m["peer"], m["text"]) for m in c.app.state.store._all("SELECT peer, text FROM messages WHERE direction='tx' ORDER BY id")]


def test_a_new_alert_record_starts_the_rule_but_an_update_or_cancel_does_not(client):
    c = client
    r = c.put("/api/automation", json={"rules": [{"name": "Tell", "when": {"type": "alert"}, "then": {"type": "send", "radio": c.rid, "peer": "!boss", "text": "heard: {text}"}, "rest_s": 10}]}, headers=H)
    assert r.status_code == 200, r.text
    assert c.post("/api/p/alert-demo/raise", json={"key": "k", "title": "Storm", "severity": "warning", "text": "coming"}, headers=H).status_code == 200
    assert wait(lambda: any(t[0] == "!boss" for t in tx(c))), c.auto.log
    assert [t for t in tx(c) if t[0] == "!boss"][0][1] == "heard: Storm: coming"
    c.post("/api/p/alert-demo/raise", json={"key": "k", "title": "Storm two"}, headers=H)       # an update
    c.post("/api/p/alert-demo/cancel", json={"key": "k"}, headers=H)
    time.sleep(0.8)
    assert len([t for t in tx(c) if t[0] == "!boss"]) == 1
