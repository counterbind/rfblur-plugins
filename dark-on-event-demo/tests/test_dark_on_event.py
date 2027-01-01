"""The demo plugin through the real rfblur host and routes: no power, the powers ticked, a person's period, the master switch."""
import time
import pytest
from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config

H = {"Authorization": "Bearer tok"}
PID = "dark-on-event-demo"


@pytest.fixture
def client(tmp_path):
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        c.app = app
        yield c


def tick(c, on):
    return c.post("/api/dark-on-event-demo/input", json={"on": on}, headers=H)


def enable(c):
    r = c.put("/api/plugins/v2/" + PID, json={"enabled": True, "optional": []}, headers=H)
    assert r.status_code == 200, r.text
    return r


def grant(c, **kw):
    body = {"confirm_name": "Dark on an event (demo)", "password": "pw", **kw}
    return c.put("/api/dark/powers/plugin/%s" % PID, json=body, headers=H)


def test_the_plugin_is_listed_as_asking_and_nothing_happens_without_the_powers(client):
    enable(client)
    rows = client.get("/api/dark/powers", headers=H).json()["holders"]
    row = next(r for r in rows if r["id"] == PID)
    assert row["asks"] and "generator" in row["when"]["dark:start"]
    r = tick(client, True).json()
    assert r["done"] is False and r["code"] == "no_power"
    assert client.get("/api/dark", headers=H).json()["on"] is False


def test_dark_on_the_event_and_live_when_it_turns_off(client):
    enable(client)
    store = client.app.state.store
    client.app.state.dark_powers.grant("root", "plugin", PID, "Dark on an event (demo)", start=True, end=True, confirm_name="Dark on an event (demo)", password_ok=True,
                                       official=True, identity=_identity(client))
    assert tick(client, True).json()["done"] is True
    v = client.get("/api/dark", headers=H).json()
    assert v["on"] and v["set_by"] == {"kind": "plugin", "name": "Dark on an event (demo)"} and v["note"] == "The generator is off"
    assert tick(client, False).json()["done"] is True
    assert client.get("/api/dark", headers=H).json()["on"] is False
    audit = [e["what"] for e in store.audit_list(50)]
    assert any("Dark started" in w for w in audit) and any("Dark ended early" in w for w in audit)


def _identity(c):
    info = c.app.state.phost.dark_grant_info(PID)
    return info["identity"]


def test_a_period_a_person_set_is_not_ended_by_it_and_the_master_switch_stops_it(client):
    enable(client)
    client.app.state.dark_powers.grant("root", "plugin", PID, "Dark on an event (demo)", start=True, end=True, confirm_name="Dark on an event (demo)", password_ok=True,
                                       official=True, identity=_identity(client))
    client.post("/api/accounts", json={"name": "root", "role": "admin", "password": "correct horse battery"}, headers=H)
    client.post("/api/login", json={"name": "root", "password": "correct horse battery"})
    P = {"Authorization": "Bearer " + client.cookies.get("cb_session")}       # a person: the program token is an app without powers
    assert client.post("/api/dark", json={"on": True, "note": "storm"}, headers=P).status_code == 200
    tick(client, True)
    r = tick(client, False).json()
    assert r["code"] == "person_set" and client.get("/api/dark", headers=H).json()["on"]
    client.post("/api/dark", json={"on": False}, headers=P)
    client.put("/api/dark/settings", json={"master": False}, headers=P)
    r = tick(client, True).json()
    assert r["code"] == "master_off" or r["done"] is False


def test_start_alone_cannot_end_and_ctx_dark_gives_the_state(client):
    enable(client)
    client.app.state.dark_powers.grant("root", "plugin", PID, "Dark on an event (demo)", start=True, confirm_name="Dark on an event (demo)", password_ok=True,
                                       official=True, identity=_identity(client))
    assert tick(client, True).json()["done"] is True
    seen = client.get("/api/dark-on-event-demo", headers=H).json()["dark"]
    assert seen["on"] and seen["level"] == "dark" and seen["transmit"] is False and seen["outside"] == "none" and seen["set_by"]["kind"] == "plugin"
    r = tick(client, False).json()
    assert r["done"] is False and r["code"] == "no_power" and client.get("/api/dark", headers=H).json()["on"]
