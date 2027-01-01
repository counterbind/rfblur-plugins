"""The forms demo through rfblur: its kinds are declared and listed for the chat, its vote action runs with a message's number, and its window is served.
Nothing transmits and no outside host is contacted."""
import os, json

import pytest
from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config
from rfblur.plugin_host import manifest as M

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = {"Authorization": "Bearer tok"}


def test_the_manifest_is_valid_and_declares_both_kinds():
    m = M.load(open(os.path.join(HERE, "rfblur-plugin.json")).read())
    kinds = m["places"][0]["kinds"]
    assert [k["kind"] for k in kinds] == ["forms-demo.checkin", "forms-demo.poll", "forms-demo.card"]
    assert all(k["render"] == "fields" and k["compose"] for k in kinds[:2]) and kinds[2]["render"] == "frame" and not kinds[2]["compose"] and kinds[2]["frame"]["pane"] == "card"
    assert [b["label"] for b in kinds[1]["view"]["buttons"]] == ["Vote yes", "Vote no"]


@pytest.fixture
def world(tmp_path):
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        app.state.phost.entries["forms-demo"].trust = "official"
        r = c.put("/api/plugins/v2/forms-demo", json={"enabled": True, "optional": []}, headers=H)
        assert r.status_code == 200 and r.json()["enabled"], r.text
        yield c, app


def poll_message(c):
    import time
    rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x1", "options": {"period": 3600}}, headers=H).json()["id"]
    end = time.time() + 10
    while time.time() < end and not any(r["id"] == rid and r["status"]["state"] == "connected" for r in c.get("/api/radios", headers=H).json()):
        time.sleep(0.05)
    r = c.post("/api/radios/%s/messages" % rid, json={"text": "Poll: lunch? (yes or no)", "channel": 0, "kind": "forms-demo.poll",
                                                     "payload": {"question": "lunch?", "answers": "yes / no", "choices": ["yes", "no"]}}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_the_chat_lists_its_kinds_and_the_vote_counts(world):
    c, app = world
    kinds = c.get("/api/chat-kinds", headers=H).json()
    assert [k["kind"] for k in kinds] == ["forms-demo.checkin", "forms-demo.poll", "forms-demo.card"] and all(k["plugin"] == "forms-demo" and k["label"] for k in kinds)
    mid = poll_message(c)
    r = c.post("/api/actions/forms-demo/vote/run", json={"message": mid, "choice": "yes", "confirmed": True}, headers=H)
    assert r.status_code == 200 and r.json()["ok"], r.text
    r = c.post("/api/actions/forms-demo/vote/run", json={"message": mid, "choice": "yes", "confirmed": True}, headers=H)
    assert r.json()["result"]["counts"] == {"yes": 2}
    assert c.post("/api/actions/forms-demo/vote/run", json={"choice": "yes", "confirmed": True}, headers=H).status_code >= 400       # needs a message
    assert c.post("/api/actions/forms-demo/vote/run", json={"message": 7777, "choice": "yes", "confirmed": True}, headers=H).status_code == 404      # and one that is there


def test_a_poll_travels_as_a_message_of_its_kind_and_the_window_is_served(world):
    c, app = world
    page = c.get("/plugins/forms-demo/0.1.0/index.html?pane=poll", headers=H)
    assert page.status_code == 200 and "compose" in page.text
    rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x0", "options": {"period": 3600}}, headers=H).json()["id"]
    import time
    end = time.time() + 10
    while time.time() < end and not any(r["id"] == rid and r["status"]["state"] == "connected" for r in c.get("/api/radios", headers=H).json()):
        time.sleep(0.05)
    r = c.post("/api/radios/%s/messages" % rid, json={"text": "Poll: lunch? (yes or no)", "channel": 0, "kind": "forms-demo.poll",
                                                     "payload": {"question": "lunch?", "answers": "yes / no", "choices": ["yes", "no"]}}, headers=H)
    assert r.status_code == 200, r.text
    pay = r.json()["payload"]
    pay = json.loads(pay) if isinstance(pay, str) else pay
    assert r.json()["kind"] == "forms-demo.poll" and pay["question"] == "lunch?"
    bad = c.post("/api/radios/%s/messages" % rid, json={"text": "x", "channel": 0, "kind": "forms-demo.nope", "payload": {}}, headers=H)
    assert bad.status_code >= 400
