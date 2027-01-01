"""The Plugin errors plugin's server part: the list for its page (reduced without logs:detail), the tick that tells
the page something arrived, clearing with and without the permission, the test error, a server that started again,
and who may do what. It runs on the rfblur the manifest asks for: nothing here changes the version."""
import json, os, time

import pytest
from fastapi.testclient import TestClient

import rfblur.api.app as A
from rfblur.config import Config
from rfblur.plugin_host import manifest as M

from conftest import audit_lines

H = {"Authorization": "Bearer tok"}
O = {"Origin": "http://testserver"}
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEEDS = json.load(open(os.path.join(HERE, "rfblur-plugin.json"), encoding="utf-8"))["rfblur"]
ALL = {"n", "t", "plugin", "level", "kind", "where", "what", "type", "at", "text", "trace", "count", "raw"}


def wait(cond, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


@pytest.fixture
def client(tmp_path):
    with TestClient(A.create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        yield c


def test_the_plugin_runs_on_this_rfblur_as_it_is():
    import rfblur
    assert M.in_range(rfblur.__version__, NEEDS) and A.__version__ == rfblur.__version__      # the rfblur the manifest asks for is this one


def boom(errs, text="no such station, token=abcd1234efgh"):
    try:
        raise ValueError(text)
    except ValueError as e:
        return errs.report("weather", "exception", "", "error", "GET /api/weather/now", exc=e)


def enable(c, optional=()):
    p = c.put("/api/plugins/v2/plugin-errors", json={"enabled": True, "optional": list(optional)}, headers=H).json()
    assert p["enabled"], p
    return p


def as_role(c, role):
    name, pw = role + "one", role + " pass phrase"
    c.post("/api/accounts", json={"name": name, "role": role, "password": pw}, headers=H)
    c2 = TestClient(c.app)
    assert c2.post("/api/login", json={"name": name, "password": pw}, headers=O).status_code == 200
    return c2


def test_the_manifest_asks_only_for_the_list():
    m = M.load(open(os.path.join(HERE, "rfblur-plugin.json"), encoding="utf-8").read())
    assert m["id"] == "plugin-errors" and m["name"] == "Plugin errors" and m["version"] == "1.0.0" and m["kind"] == ["server", "page"]
    assert m["requires"] == ["logs:read"] and [o["scope"] for o in m["optional"]] == ["logs:detail", "logs:clear"] and m["routes"] == ["/api/plugin-errors"]
    assert all(o["why"] for o in m["optional"])
    assert not m.get("on") and not m["lite"]                  # a tool for testing: off until an administrator enables it


def test_it_is_off_until_enabled_and_then_gives_the_list_without_the_words(client):
    c, errs = client, client.app.state.phost.errors
    assert c.get("/api/plugin-errors", headers=H).status_code == 404
    assert enable(c)["granted"] == ["logs:read"]
    out = c.get("/api/plugin-errors", headers=H).json()
    assert out == {"run": errs.run, "last": 0, "detail": False, "events": [], "can_clear": False}
    heard = []
    c.app.state.hub.listeners.append(lambda radio, kind, data: heard.append((kind, data)) if str(kind).startswith("plugin-errors.") else None)
    boom(errs, "could not send 'meet me at the bridge', token=abcd1234efgh")
    errs.report("board", "stage_skipped", "message stage skipped: it took longer than 2.0 s", "warning", "stage inbound main")
    out = c.get("/api/plugin-errors", headers=H).json()
    assert [(e["plugin"], e["level"], e["kind"], e["where"]) for e in out["events"]] == [("weather", "error", "exception", "GET /api/weather/now"), ("board", "warning", "stage_skipped", "stage inbound main")]
    first = out["events"][0]                                  # logs:read alone: where, what kind and which type, not what it said
    assert set(first) == ALL and (first["type"], first["text"], first["trace"], first["raw"]) == ("ValueError", "", [], True) and out["detail"] is False
    assert "bridge" not in json.dumps(out) and out["events"][1]["what"] == "message stage skipped: it took longer than 2.0 s" and out["events"][1]["raw"] is False
    assert out["last"] == out["events"][-1]["n"] and out["run"] == errs.run
    # the page is told only that something arrived, never the event itself (every signed-in page hears a plugin's events)
    ticks = wait(lambda: [d for k, d in heard if k == "plugin-errors.changed"] if len(heard) >= 2 else None)
    assert ticks == [{"n": out["events"][0]["n"]}, {"n": out["last"]}] and "abcd" not in json.dumps(heard) and "bridge" not in json.dumps(heard)
    # the page asks only for what it has not got
    assert [e["plugin"] for e in c.get("/api/plugin-errors?after=%d" % out["events"][0]["n"], headers=H).json()["events"]] == ["board"]
    assert c.get("/api/plugin-errors?after=%d" % out["last"], headers=H).json() == {"run": errs.run, "last": out["last"], "detail": False, "events": [], "can_clear": False}
    assert c.get("/api/plugin-errors?after=-5", headers=H).json()["last"] == out["last"]


def test_the_words_of_an_error_come_only_with_the_permission_for_them(client):
    c, errs = client, client.app.state.phost.errors
    enable(c)
    boom(errs, "could not send 'meet me at the bridge', token=abcd1234efgh")
    assert c.get("/api/plugin-errors", headers=H).json()["events"][0]["text"] == ""
    got = c.put("/api/plugins/v2/plugin-errors/permissions", json={"optional": ["logs:detail"]}, headers=H).json()["granted"]
    assert got == ["logs:read", "logs:detail"]
    out = c.get("/api/plugin-errors", headers=H).json()
    ev = out["events"][0]
    assert out["detail"] is True and ev["text"] == "could not send 'meet me at the bridge', token=[removed]" and ev["raw"] is True and ev["type"] == "ValueError"
    assert ev["trace"] == [] and ev["at"] == ""               # raised in this test, not in a plugin's folder
    # rfblur's own log never has them, with or without the permission
    log = c.get("/api/upkeep/log?source=rfblur.plugin.weather", headers=H).json()
    assert [x["text"] for x in log] == ["GET /api/weather/now: it failed ValueError"]
    c.put("/api/plugins/v2/plugin-errors/permissions", json={"optional": []}, headers=H)
    assert c.get("/api/plugin-errors", headers=H).json()["events"][0]["text"] == ""


def test_after_the_server_started_again_the_page_is_told_to_start_over(tmp_path):
    def start():
        return TestClient(A.create_app(Config(data_dir=str(tmp_path), demo=True, token="tok")))
    with start() as c:
        enable(c)
        errs = c.app.state.phost.errors
        for i in range(5):
            errs.report("weather", "exception", "broke %d" % i)
        first = c.get("/api/plugin-errors", headers=H).json()
        assert first["last"] == 5 and len(first["events"]) == 5
    with start() as c:                                        # the same data folder, a new start: the plugin is still on
        errs = c.app.state.phost.errors
        errs.report("weather", "exception", "after the restart")
        again = c.get("/api/plugin-errors?after=%d" % first["last"], headers=H).json()
        # what the page held (after=5) finds nothing, but the answer says why: another run, and a last below its own
        assert again["events"] == [] and again["run"] != first["run"] and again["last"] == 1 < first["last"]
        assert [e["what"] for e in c.get("/api/plugin-errors?after=0", headers=H).json()["events"]] == ["after the restart"]
    rows = open(os.path.join(HERE, "page-src", "rows.ts"), encoding="utf-8").read()
    pane = open(os.path.join(HERE, "page-src", "Pane.svelte"), encoding="utf-8").read()
    assert "export function startOver(" in rows and "if (startOver({ run, last }, out)) {" in pane and "out = await api('/api/plugin-errors?after=0')" in pane


def test_the_test_error_is_an_error_of_this_plugin_and_nothing_else(client):
    c, errs = client, client.app.state.phost.errors
    enable(c, ["logs:detail"])
    rows = lambda: {t: c.app.state.store._one("SELECT COUNT(*) AS n FROM %s" % t)["n"] for t in ("messages", "nodes", "packets")}
    before = rows()
    assert c.post("/api/plugin-errors/test", json={}, headers=H).json() == {"ok": True}
    ev = wait(lambda: [e for e in errs.list() if e["plugin"] == "plugin-errors"])[0]
    assert ev["kind"] == "exception" and ev["level"] == "error" and ev["where"] == "timer test"
    assert (ev["what"], ev["type"], ev["text"]) == ("a timer failed", "RuntimeError", "A test error from Plugin errors. Nothing is wrong.")
    assert ev["trace"] and ev["trace"][-1].startswith("server/__init__.py:") and ev["trace"][-1].endswith(" in fail") and ev["at"] == ev["trace"][-1]
    got = c.get("/api/plugin-errors", headers=H).json()["events"]
    assert [e["n"] for e in got] == [ev["n"]] and got[0]["text"] == ev["text"] and rows() == before
    line = c.get("/api/upkeep/log?source=rfblur.plugin.plugin-errors&level=error", headers=H).json()[-1]
    assert line["text"] == "timer test: a timer failed RuntimeError at " + ev["at"]
    time.sleep(0.3)
    assert len([e for e in errs.list() if e["plugin"] == "plugin-errors"]) == 1          # once: the timer does not repeat


def test_clearing_the_list_needs_the_permission_an_administrator_and_the_confirmation(client):
    c, errs = client, client.app.state.phost.errors
    enable(c)
    errs.report("weather", "exception", "broke")
    r = c.post("/api/plugin-errors/clear", json={"confirm": True}, headers=H)
    assert r.status_code == 403 and r.json()["code"] == "permission_denied" and r.json()["scope"] == "logs:clear"
    assert [e["plugin"] for e in errs.list()] == ["weather", "plugin-errors"]            # the refusal is itself in the list
    assert c.put("/api/plugins/v2/plugin-errors/permissions", json={"optional": ["logs:clear"]}, headers=H).json()["granted"] == ["logs:read", "logs:clear"]
    assert c.get("/api/plugin-errors", headers=H).json()["can_clear"] is True
    for body in ({}, {"confirm": "yes"}, {"confirm": False}):
        r = c.post("/api/plugin-errors/clear", json=body, headers=H)
        assert r.status_code == 400 and r.json()["detail"] == "Confirm to clear the errors kept on the server."
    assert len(errs.list()) == 2
    heard = []
    c.app.state.hub.listeners.append(lambda radio, kind, data: heard.append((kind, data)))
    assert c.post("/api/plugin-errors/clear", json={"confirm": True}, headers=H).json() == {"cleared": 2}
    assert errs.list() == [] and c.get("/api/plugin-errors", headers=H).json()["events"] == []
    assert ("plugin-errors.cleared", {"n": 2}) in heard
    audit = [(a["who"], a["what"], a["detail"]) for a in audit_lines(c.app.state.store) if "plugin errors" in a["what"] + a["detail"]]
    # rfblur's own line (plugin.used, in the record's plugin book) names the plugin (the plugin has no say in it); the plugin's line names the person whose call it is, set by rfblur (here the server's own token: nobody)
    assert sorted(audit) == [("plugin-errors", "plugin", "cleared the plugin errors (2)"), ("plugin-errors", "plugin.used", "plugin errors cleared: 2 events")]
    assert any("server started" in x["text"] for x in c.get("/api/upkeep/log", headers=H).json())      # the server log keeps its lines


def test_clearing_the_server_log_empties_the_list_too(client):
    c, errs = client, client.app.state.phost.errors
    enable(c)
    errs.report("weather", "exception", "broke")
    assert len(c.get("/api/plugin-errors", headers=H).json()["events"]) == 1
    assert c.post("/api/upkeep/log/clear", json={"confirm": True}, headers=H).status_code == 200
    assert c.get("/api/plugin-errors", headers=H).json()["events"] == []


def test_only_an_administrator_reads_clears_and_makes_a_test_error(client):
    c = client
    enable(c, ["logs:clear", "logs:detail"])
    c.app.state.phost.errors.report("weather", "exception", "broke")
    assert c.get("/api/plugin-errors").status_code == 401
    viewer, operator, admin = as_role(c, "viewer"), as_role(c, "operator"), as_role(c, "admin")
    assert viewer.get("/api/plugin-errors").status_code == 403
    assert operator.get("/api/plugin-errors").status_code == 403                          # as rfblur's own log: not for operators
    assert [e["plugin"] for e in admin.get("/api/plugin-errors").json()["events"]] == ["weather"]
    for path in ("/api/plugin-errors/clear", "/api/plugin-errors/test"):
        assert operator.post(path, json={"confirm": True}, headers=O).status_code == 403
        assert viewer.post(path, json={"confirm": True}, headers=O).status_code == 403
    assert len(c.app.state.phost.errors.list()) == 1
    c.put("/api/plugins/v2/plugin-errors", json={"enabled": False}, headers=H)
    assert c.get("/api/plugin-errors", headers=H).status_code == 404
