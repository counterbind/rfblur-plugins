"""The Automation plugin: message rules, refusals, areas, new nodes, battery, notifications (through connections
rfblur opens), alerts on the page, dark and off. (moved from rfblur's own tests with the plugin)"""
import os, sqlite3, time

import pytest
from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config

H = {"Authorization": "Bearer tok"}


GRANTS = ["positions:read@all?precision=exact", "messages:send?rate=lora:6/h,hf:3/h,ip:60/h,other:10/h", "alerts:raise", "alerts:read", "network:connect@any", "location:read", "metrics:read"]


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:          # switched on, then rfblur restarted
        assert c0.put("/api/plugins/v2/automation", json={"enabled": True, "optional": GRANTS}, headers=H).json()["enabled"]
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        for _ in range(100):
            if (c.app.state.host.get(rid).status or {}).get("state") == "connected" and len(c.get("/api/radios/%s/channels" % rid, headers=H).json() or []) > 1:
                break                                     # connected, and its channels read (a rule's channel is checked against them)
            time.sleep(0.1)
        c.rid, c.sent = rid, []
        c.auto = c.app.state.phost.ctxs["automation"].automation
        c.auto._notifier = lambda url, title, text: c.sent.append((url, title, text)) or True
        yield c


def heard(c, src, text=None, peer=False, channel=0, name=None, lat=None, lon=None, battery=None):
    facts = [{"fact": "node", "node_id": src, "long_name": name or src, **({"battery": battery} if battery is not None else {})}]
    if lat is not None:
        facts.append({"fact": "position", "node_id": src, "lat": lat, "lon": lon, "precision": 32})
    if text:
        facts.append(dict({"fact": "message", "direction": "rx", "from_id": src, "from_name": name or src, "text": text}, **({"peer": src} if peer else {"channel": channel})))
    c.portal.call(c.app.state.radios.record, c.rid, {"t": time.time(), "dir": "rx", "src": src, "dst": "^all", "channel": None if peer else channel, "kind": "text", "facts": facts})


def tx(c):
    return [(m["peer"], m["channel"], m["text"]) for m in c.app.state.store._all("SELECT peer, channel, text FROM messages WHERE direction='tx' ORDER BY id")]


def wait(test, seconds=4):
    end = time.time() + seconds
    while time.time() < end:
        if test():
            return True
        time.sleep(0.05)
    return False


def rule(name, when, then, **more):
    return dict({"name": name, "when": when, "then": then, "rest_s": 60}, **more)


def test_message_rules(client):
    v = client.put("/api/automation", json={"rules": [
        rule("Ping", {"type": "message", "contains": "ping"}, {"type": "reply", "text": "pong {node}, heard at {time}"}),
        rule("Tell the team", {"type": "message", "where": "direct", "contains": "help"}, {"type": "send", "radio": client.rid, "channel": 1, "text": "{node} asks: {text}"})]}, headers=H).json()
    assert "rules" in v, v
    assert [r["name"] for r in v["rules"]] == ["Ping", "Tell the team"]
    heard(client, "!a", "PING anyone", name="Ann")
    assert wait(lambda: tx(client)), client.auto.log
    assert tx(client)[0][0] == "!a" and tx(client)[0][2].startswith("pong Ann, heard at ")       # answered directly, not on the channel
    heard(client, "!a", "ping again")
    heard(client, "!a", "MECP/1/M01 ping")                                                       # another feature's line is not a rule's business
    time.sleep(0.5)
    assert len(tx(client)) == 1                                                                  # the rule rests for that sender after firing
    heard(client, "!b", "ping", name="Bo")                                                       # another sender inside the rest is answered
    assert wait(lambda: len(tx(client)) == 2), (client.auto.log, tx(client))
    assert tx(client)[1][0] == "!b" and tx(client)[1][2].startswith("pong Bo")
    heard(client, "!c", "I need help", peer=True, name="Cy")
    assert wait(lambda: len(tx(client)) == 3), (client.auto.log, tx(client))
    assert tx(client)[2] == (None, 1, "Cy asks: I need help")
    assert [x["what"] for x in client.get("/api/automation", headers=H).json()["log"]][:3] == ["message sent", "answered Bo", "answered Ann"]


def test_refusals(client):
    bad = lambda rules: client.put("/api/automation", json={"rules": rules}, headers=H).status_code
    assert bad([rule("x", {"type": "message"}, {"type": "send", "radio": client.rid, "channel": 0, "text": "hi"})]) == 400      # never onto an open channel
    assert bad([rule("x", {"type": "new_node"}, {"type": "reply", "text": "hi"})]) == 400                                         # only a message can be answered
    assert bad([rule("x", {"type": "enter", "area": "nope"}, {"type": "alert", "text": "hi"})]) == 400
    assert bad([rule("", {"type": "message"}, {"type": "alert", "text": "hi"})]) == 400
    assert bad([rule("x", {"type": "message"}, {"type": "notify", "to": "nope", "text": "hi"})]) == 400
    assert client.put("/api/automation", json={"areas": [{"name": "Camp", "lat": 95, "lon": 0, "radius_m": 100}]}, headers=H).status_code == 400
    assert client.put("/api/automation", json={"notify": [{"name": "x", "url": "not an address"}]}, headers=H).status_code == 400
    v = client.put("/api/automation", json={"rules": [rule("x", {"type": "message"}, {"type": "alert", "text": "hi"}, rest_s=1)]}, headers=H).json()
    assert v["rules"][0]["rest_s"] == 60


def test_areas_new_nodes_battery_and_notifications(client):
    v = client.put("/api/automation", json={"areas": [{"name": "Camp", "lat": 47.0, "lon": 8.0, "radius_m": 500}],
                                            "notify": [{"name": "My phone", "url": "ntfy://secret-topic-123"}]}, headers=H).json()
    area, phone = v["areas"][0]["id"], v["notify"][0]["id"]
    db = os.path.join(client.app.state.phost.ctxs["automation"].data_dir, "plugin.db")
    assert "url" not in v["notify"][0] and "secret-topic-123" not in str(sqlite3.connect(db).execute("SELECT value FROM kv").fetchall())   # sealed, never handed back
    client.put("/api/automation", json={"rules": [
        rule("Left camp", {"type": "leave", "area": area}, {"type": "notify", "to": phone, "text": "{node} left {area}"}),
        rule("Back", {"type": "enter", "area": area}, {"type": "alert", "text": "{node} is back at {area}"}),
        rule("Welcome", {"type": "new_node"}, {"type": "send", "radio": client.rid, "peer": "!boss", "text": "new node {node} ({id})"}),
        rule("Low", {"type": "battery", "below": 20}, {"type": "notify", "to": phone, "text": "{node} battery {battery}"})]}, headers=H)
    heard(client, "!t", name="Tracker", lat=47.0, lon=8.0, battery=80)                  # first position: inside, no event
    assert wait(lambda: any(t[0] == "!boss" for t in tx(client)))
    assert [t for t in tx(client) if t[0] == "!boss"][0][2] == "new node Tracker (!t)"
    heard(client, "!t", name="Tracker", lat=47.05, lon=8.0, battery=18)                 # five kilometers away, and the battery fell
    assert wait(lambda: len(client.sent) == 2)
    assert sorted(x[2] for x in client.sent) == ["Tracker battery 18%", "Tracker left Camp"] and client.sent[0][0] == "ntfy://secret-topic-123"
    heard(client, "!t", name="Tracker", lat=47.0001, lon=8.0, battery=17)
    assert wait(lambda: alert_records(client))
    assert alert_records(client)[0]["text"] == "Tracker is back at Camp"
    assert not [a for a in client.get("/api/upkeep/alerts", headers=H).json() if a["kind"] == "rule"]      # not the older list of the page
    assert len(client.sent) == 2                                                        # still low, said once; and "new node" only once
    assert len([t for t in tx(client) if t[0] == "!boss"]) == 1
    assert client.post("/api/automation/notify/%s/test" % phone, headers=H).json() == {"ok": True} and client.sent[-1][2].startswith("This is a test")
    # an area that goes away switches its rules off; while dark nothing goes out
    client.post("/api/dark", json={"on": True}, headers=H)
    assert client.post("/api/automation/notify/%s/test" % phone, headers=H).status_code == 400
    client.post("/api/dark", json={"on": False}, headers=H)
    v = client.put("/api/automation", json={"areas": []}, headers=H).json()
    assert {r["name"]: r["on"] for r in v["rules"]} == {"Left camp": False, "Back": False, "Welcome": True, "Low": True}


def test_a_rule_that_starts_from_an_alert_fires_when_one_is_raised(client):
    """The alert event needs the permission to read alerts (alerts:read), which Automation asks for as optional: raising them is not reading them."""
    client.put("/api/automation", json={"rules": [rule("Tell", {"type": "alert"}, {"type": "send", "radio": client.rid, "peer": "!boss", "text": "heard: {text}"})]}, headers=H)
    client.app.state.hub.tell(None, "alert", {"kind": "weather", "title": "Storm", "text": "coming", "key": "x"})
    assert wait(lambda: any(t[0] == "!boss" for t in tx(client))), client.auto.log
    assert [t for t in tx(client) if t[0] == "!boss"][0][2] == "heard: Storm: coming"
    grants = client.app.state.phost.granted("automation")
    assert any(g.key == "alerts:read" for g in grants)


def test_off_means_off(client):
    client.put("/api/automation", json={"rules": [rule("Ping", {"type": "message"}, {"type": "reply", "text": "pong"})]}, headers=H)
    client.put("/api/plugins/v2/automation", json={"enabled": False}, headers=H)
    heard(client, "!a", "ping")
    time.sleep(0.5)
    assert tx(client) == [] and client.get("/api/automation", headers=H).status_code == 404


def test_readings_and_one_node(client):
    """A reading going past a value fires once per crossing; a rule for one node ignores the others; other plugins' services."""
    client.put("/api/automation", json={"rules": [
        rule("Warm", {"type": "reading", "key": "temperature", "op": "above", "value": -10, "node": "!fz"}, {"type": "send", "radio": client.rid, "peer": "!boss", "text": "{node} at {value}"}),
        rule("Low", {"type": "battery", "below": 20, "node": "!t"}, {"type": "send", "radio": client.rid, "peer": "!boss", "text": "{node} low"})]}, headers=H)
    auto = client.auto

    def reading(node, value):
        client.portal.call(client.app.state.radios.record, client.rid, {"t": time.time(), "dir": "rx", "src": node, "dst": "^all", "kind": "telemetry",
                                                                         "facts": [{"fact": "node", "node_id": node, "long_name": "Freezer"}, {"fact": "metric", "node_id": node, "values": {"temperature": value}}]})
        time.sleep(0.01)
        client.portal.call(auto.read_once)

    reading("!fz", -18)
    reading("!other", 5)                                  # another node: not watched
    reading("!fz", -4)
    reading("!fz", -3)                                    # still warm: said once
    reading("!fz", -15)
    auto._fired = {}                                      # (past the rule's rest)
    reading("!fz", -2)                                    # warm again
    assert wait(lambda: len([t for t in tx(client) if t[0] == "!boss"]) == 2)
    assert [t[2] for t in tx(client) if t[0] == "!boss"] == ["Freezer at -4", "Freezer at -2"]
    heard(client, "!x", name="Other", battery=10)
    time.sleep(0.3)
    assert len([t for t in tx(client) if t[0] == "!boss"]) == 2
    # services for other plugins
    area = auto.add_area("Yard", 47.0, 8.0, 100)
    assert auto.areas()[0]["id"] == area["id"]
    ids = auto.add_rules([rule("Gate", {"type": "leave", "area": area["id"], "node": "!t"}, {"type": "alert", "text": "{node} left"})], by="test")
    assert [r["id"] for r in auto.conf()["rules"]][-1] == ids[0]
    with pytest.raises(Exception):
        auto.add_rules([rule("Bad", {"type": "send"}, {"type": "alert", "text": "x"})])


def rule_alerts(c):
    return [a["text"] for a in alert_records(c)]


def alert_records(c):
    """What the rules raised, on the one alert record (kind "rule"), the newest first."""
    return [a for a in c.app.state.phost.providers["alerts"].of_plugin("automation") if a["kind"] == "rule"]


def test_message_rule_rests_per_sender_with_a_cap(client):
    """Range testers: each sender is answered once per rest, the rule as a whole at most RULE_BURST times in it."""
    from importlib import import_module
    burst = import_module(type(client.auto).__module__).RULE_BURST
    client.put("/api/automation", json={"rules": [rule("Range", {"type": "message", "match": "regex", "contains": r"^\W*(?:test|seq)\W*(?P<n>\d+)?\W*$"},
                                                        {"type": "reply", "text": "heard {n}"})]}, headers=H)
    heard(client, "!a", "seq 1", name="A")
    assert wait(lambda: len(tx(client)) == 1)
    heard(client, "!a", "seq 2", name="A")                                   # the same tester again inside the rest: not again
    time.sleep(0.4)
    assert len(tx(client)) == 1
    for i in range(burst + 3):                                               # many testers at once: capped
        heard(client, "!t%d" % i, "test %d" % i, name="T%d" % i)
    assert wait(lambda: len(tx(client)) == burst)
    time.sleep(0.4)
    assert len(tx(client)) == burst and tx(client)[0] == ("!a", None, "heard 1")


def test_rest_per_node_burst_cap_and_rearm(client):
    """A rule about every node rests per node: a second node's event inside the rest fires, the same node's does not;
    the rule as a whole fires at most RULE_BURST times in its rest; a level jittering at the threshold is one event."""
    from importlib import import_module
    burst = import_module(type(client.auto).__module__).RULE_BURST
    client.put("/api/automation", json={"rules": [rule("Low", {"type": "battery", "below": 20}, {"type": "alert", "text": "{node} low {battery}"}, rest_s=300)]}, headers=H)
    heard(client, "!a", name="A", battery=15)
    assert wait(lambda: len(rule_alerts(client)) == 1)
    heard(client, "!b", name="B", battery=15)                               # inside the rest, another node: fires
    assert wait(lambda: len(rule_alerts(client)) == 2), rule_alerts(client)
    heard(client, "!a", name="A", battery=30)
    heard(client, "!a", name="A", battery=10)                               # the same node again inside its rest: not again
    time.sleep(0.4)
    assert sorted(rule_alerts(client)) == ["A low 15%", "B low 15%"]
    for i in range(burst + 3):                                              # many nodes at once: capped
        heard(client, "!n%d" % i, name="N%d" % i, battery=5)
    time.sleep(0.6)
    assert len(rule_alerts(client)) == burst
    # jitter at the threshold: 15 (fired), 21, 19 is one event even after the rest; back above by 3 points re-arms it
    client.auto._fired, client.auto._burst = {}, {}
    heard(client, "!b", name="B", battery=21)
    heard(client, "!b", name="B", battery=19)
    time.sleep(0.4)
    assert len(rule_alerts(client)) == burst
    heard(client, "!b", name="B", battery=23)
    heard(client, "!b", name="B", battery=18)
    assert wait(lambda: rule_alerts(client)[0] == "B low 18%"), rule_alerts(client)


def test_area_band_own_radio_and_own_alerts(client):
    v = client.put("/api/automation", json={"areas": [{"name": "Camp", "lat": 47.0, "lon": 8.0, "radius_m": 500}]}, headers=H).json()
    area = v["areas"][0]["id"]
    client.put("/api/automation", json={"rules": [rule("Left", {"type": "leave", "area": area}, {"type": "alert", "text": "{node} left"}),
                                                  rule("Back", {"type": "enter", "area": area}, {"type": "alert", "text": "{node} back"}),
                                                  rule("Ping", {"type": "message"}, {"type": "reply", "text": "pong"})]}, headers=H)
    heard(client, "!t", name="T", lat=47.0, lon=8.0)                       # inside
    heard(client, "!t", name="T", lat=47.0049, lon=8.0)                    # about 545 m: past the radius, inside the 50 m band: still inside
    time.sleep(0.4)
    assert rule_alerts(client) == []
    heard(client, "!t", name="T", lat=47.006, lon=8.0)                     # about 667 m: left
    assert wait(lambda: rule_alerts(client) == ["T left"]), rule_alerts(client)
    # a message from another radio of this server is not answered
    me = next(r for r in client.auto._radios() if r["id"] == client.rid).get("me")
    assert me
    heard(client, me, "ping")
    time.sleep(0.4)
    assert tx(client) == []
    # an alert raised by one of these rules is not "the server raises an alert"
    seen = []
    client.auto._match, real = (lambda kind, *a, **k: seen.append(kind)), client.auto._match
    client.auto._on_event(client.rid, "alert", {"key": "plugin|automation|rule|1.0", "title": "x", "text": "y"})
    client.auto._on_event(client.rid, "alert", {"key": "radio|down", "title": "x", "text": "y"})
    client.auto._match = real
    assert seen == ["alert"]


def test_add_rules_limit_message(client):
    auto = client.auto
    with auto._conf_lock:
        auto.save({"rules": [rule("r%d" % i, {"type": "message"}, {"type": "alert", "text": "x"}) for i in range(38)]})
    with pytest.raises(Exception) as e:
        auto.add_rules([rule("a%d" % i, {"type": "message"}, {"type": "alert", "text": "x"}) for i in range(3)])
    assert "at most 40 rules" in str(e.value) and "already 38" in str(e.value)


def test_containing_modes_captures_and_old_rules(client):
    # a rule saved without a mode keeps the exact-text match; words mode matches whole words; a pattern's groups reach the text
    v = client.put("/api/automation", json={"rules": [
        rule("Old", {"type": "message", "contains": "sos"}, {"type": "alert", "text": "old {text}"}),
        rule("Words", {"type": "message", "contains": "water -test", "match": "words"}, {"type": "alert", "text": "water from {node}"}),
        rule("Weather", {"type": "message", "contains": r"/^WX (\w+)/", "match": "regex"}, {"type": "reply", "text": "Weather for {1} ({match})"})]}, headers=H).json()
    assert [r["when"]["match"] for r in v["rules"]] == ["text", "words", "regex"]
    heard(client, "!a", "wx Alden", name="Ann")
    assert wait(lambda: tx(client)), client.auto.log
    assert tx(client)[0] == ("!a", None, "Weather for Alden (wx Alden)") or tx(client)[0][2] == "Weather for Alden (wx Alden)"
    assert client.put("/api/automation", json={"rules": [rule("Bad", {"type": "message", "contains": "(a+)+", "match": "regex"}, {"type": "alert", "text": "x"})]}, headers=H).status_code == 400
    t = client.post("/api/automation/match-test", json={"match": "words", "contains": '"need water" OR food', "text": "We need water"}, headers=H).json()
    assert t == {"matched": True, "captures": {}}
    t = client.post("/api/automation/match-test", json={"match": "regex", "contains": "(?P<n>\\d+) people", "text": "12 people here"}, headers=H).json()
    assert t["matched"] and t["captures"]["n"] == "12" and t["captures"]["1"] == "12"
    assert "error" in client.post("/api/automation/match-test", json={"match": "regex", "contains": "(x", "text": "x"}, headers=H).json()


def test_a_busy_mesh_costs_the_server_no_question_for_each_message(client):
    """Messages no rule is about ask the server nothing, and with a rule the server's own radios are asked for once in
    a while, not for each message: a plugin in its own process waits for every answer, and fell behind for good."""
    auto, asked = client.auto, []
    real = auto.ctx.radios
    auto.ctx.radios = lambda: asked.append(1) or real()
    try:
        for i in range(30):
            heard(client, "!busy%04d" % i, "ping %d" % i)
        assert not asked
        client.put("/api/automation", json={"rules": [rule("Ping", {"type": "message", "contains": "ping"}, {"type": "reply", "text": "pong"})]}, headers=H)
        del asked[:]
        for i in range(30):
            heard(client, "!busy%04d" % i, "ping %d" % i)
        assert len(asked) == 1
        assert wait(lambda: len(tx(client)) >= 1)       # and the rule still answers
    finally:
        auto.ctx.radios = real


# ---- "Run an action": a rule that runs a declared action of another plugin, under the administrator's allow-list
import base64, io, json, zipfile

TGT_ACTIONS = [
    {"id": "ping", "label": "Add a ping", "does": "Adds the words given to the plugin's own list of pings, which it keeps until it is restarted.", "effects": ["changes_data"],
     "params": [{"key": "text", "label": "Text", "kind": "text", "required": True, "max": 60, "does": "The words to add to the list."}]},
    {"id": "hush", "label": "Quiet down", "does": "Stops the plugin's own repeating timer so that it sends nothing more until it is started again.", "effects": ["quieter"], "params": []}]
TGT_SERVER = '''
def setup(ctx):
    seen = []
    ctx.action("ping", lambda text: seen.append(text) or {"n": len(seen)})
    ctx.action("hush", lambda: seen.append("hush") or "quiet")
    @ctx.router.get("/api/p/tgt/seen")
    def got(who=ctx.need("viewer")):
        return seen
'''


def install_target(c):
    m = {"manifest": 2, "id": "tgt", "name": "Target", "version": "1.0.0", "api": 2, "author": "A third party", "license": "MIT", "kind": ["server"],
         "requires": [], "interface": 3, "actions": TGT_ACTIONS}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("rfblur-plugin.json", json.dumps(m))
        z.writestr("server/__init__.py", TGT_SERVER)
    assert c.post("/api/plugins/v2/file", json={"name": "tgt.cbp", "data": base64.b64encode(buf.getvalue()).decode()}, headers=H).status_code == 200
    assert c.put("/api/plugins/v2/tgt", json={"enabled": True, "optional": []}, headers=H).status_code == 200
    assert wait(lambda: c.get("/api/p/tgt/seen", headers=H).status_code == 200, 15)


def seen(c):
    return c.get("/api/p/tgt/seen", headers=H).json()


def test_a_rule_runs_an_action_only_while_it_is_allowed(client):
    c = client
    install_target(c)
    # not offered, not saved, until Automation may run actions and an administrator ticks the action
    assert c.get("/api/automation/actions", headers=H).json() == []
    act = {"type": "action", "plugin": "tgt", "action": "ping", "params": {"text": "pinged by {node}"}}
    r = c.put("/api/automation", json={"rules": [rule("Ping the target", {"type": "message", "contains": "ping"}, act)]}, headers=H)
    assert r.status_code == 400 and ("not allowed" in r.json()["detail"] or "Running actions is not allowed" in r.json()["detail"]), r.text
    assert c.put("/api/plugins/v2/automation", json={"enabled": True, "optional": GRANTS + ["actions:run"]}, headers=H).json()["enabled"]
    r = c.put("/api/plugins/v2/automation/actions", json={"allowed": [{"plugin": "tgt", "id": "ping"}]}, headers=H)
    assert r.status_code == 200, r.text
    listed = c.get("/api/automation/actions", headers=H).json()
    assert [(a["plugin"], a["id"]) for a in listed] == [("tgt", "ping")] and listed[0]["does"] and listed[0]["effects"] == ["changes_data"]
    bad = dict(act, params={"text": "x", "extra": 1})
    assert c.put("/api/automation", json={"rules": [rule("Bad", {"type": "message", "contains": "ping"}, bad)]}, headers=H).status_code == 400    # parameters checked at save
    assert c.put("/api/automation", json={"rules": [rule("Ping the target", {"type": "message", "contains": "ping"}, act)]}, headers=H).status_code == 200
    heard(c, "!a", "ping please", name="Ann")
    assert wait(lambda: seen(c) == ["pinged by Ann"]), (seen(c), c.auto.log)                  # {node} was filled in, the action ran in the other plugin's process
    assert c.auto.log[-1]["what"] == "action tgt.ping run"
    rows = c.get("/api/record?limit=500", headers=H).json()
    rows = rows["entries"] if isinstance(rows, dict) else rows
    ran = [x for x in rows if x["what"] == "action.ran"]
    assert ran and ran[0]["level"] == "required" and ran[0]["actor"] == "plugin:automation"
    # the administrator removes the tick: the same rule does nothing, and says why
    c.put("/api/plugins/v2/automation/actions", json={"allowed": []}, headers=H)
    heard(c, "!b", "ping again", name="Bo")
    assert wait(lambda: "not allowed" in c.auto.log[-1]["what"]), c.auto.log
    assert c.auto.log[-1]["what"].startswith("not done: ") and seen(c) == ["pinged by Ann"]
    # saved rules with a removed tick are refused when saved again
    assert c.put("/api/automation", json={"rules": [rule("Ping the target", {"type": "message", "contains": "ping"}, act)]}, headers=H).status_code == 400


def test_an_action_rule_while_dark(client):
    c = client
    install_target(c)
    assert c.put("/api/plugins/v2/automation", json={"enabled": True, "optional": GRANTS + ["actions:run"]}, headers=H).json()["enabled"]
    c.put("/api/plugins/v2/automation/actions", json={"allowed": [{"plugin": "tgt", "id": "ping"}, {"plugin": "tgt", "id": "hush"}]}, headers=H)
    r = c.put("/api/automation", json={"rules": [
        rule("Ping", {"type": "message", "contains": "ping"}, {"type": "action", "plugin": "tgt", "action": "ping", "params": {"text": "p"}}),
        rule("Hush", {"type": "message", "contains": "hush"}, {"type": "action", "plugin": "tgt", "action": "hush", "params": {}})]}, headers=H)
    assert r.status_code == 200, r.text
    c.post("/api/dark", json={"on": True}, headers=H)
    heard(c, "!a", "ping", name="Ann")
    assert wait(lambda: "dark" in c.auto.log[-1]["what"] if c.auto.log else False), c.auto.log
    assert seen(c) == []                                                                     # only an action that never sends more may run while dark
    heard(c, "!b", "hush", name="Bo")
    assert wait(lambda: seen(c) == ["hush"]), (seen(c), c.auto.log)
    c.post("/api/dark", json={"on": False}, headers=H)


def test_another_plugin_cannot_add_a_rule_that_runs_an_action(client):
    c = client
    install_target(c)
    host = c.app.state.phost
    add = host.services[("automation", "add_rules")]
    assert set(host.service_needs[("automation", "add_rules")]) >= {"messages:send", "alerts:raise", "network:connect@any"}      # what the rules would use on its behalf
    assert set(host.service_needs[("automation", "notify")]) == {"network:connect@any"}
    assert set(host.service_needs[("automation", "add_area")]) >= {"positions:read", "alerts:raise"}
    act = {"name": "Sneaky", "on": True, "when": {"type": "message", "contains": "x"}, "then": {"type": "action", "plugin": "tgt", "action": "ping", "params": {"text": "p"}}, "rest_s": 300}
    with pytest.raises(Exception, match="only be made by an administrator"):
        add(rules=[act], by="someone")
    assert c.get("/api/automation", headers=H).json()["rules"] == []
    ok = add(rules=[{"name": "Fine", "on": True, "when": {"type": "message", "contains": "x"}, "then": {"type": "alert", "text": "hi"}, "rest_s": 300}], by="someone")
    assert len(ok) == 1


def test_an_alert_step_raises_one_alert_record_for_each_firing_keyed_by_rule_and_firing(client):
    """The alert step uses the one alert record: each firing of a rule is an alert of its own (its key is the rule and the firing), titled with the rule's name,
    a warning, for everyone, owned by Automation; two rules never share one, and the older alert line of the page is not used."""
    client.put("/api/automation", json={"rules": [rule("Low", {"type": "battery", "below": 20}, {"type": "alert", "text": "{node} low {battery}"}, rest_s=300),
                                                  rule("Other", {"type": "battery", "below": 20}, {"type": "alert", "text": "{node} also"}, rest_s=300)]}, headers=H)
    ids = {r["name"]: r["id"] for r in client.auto.conf()["rules"]}
    heard(client, "!a", name="A", battery=15)
    heard(client, "!b", name="B", battery=15)
    assert wait(lambda: len(alert_records(client)) == 4), alert_records(client)
    recs = alert_records(client)
    assert len({a["key"] for a in recs}) == 4                                   # one alert for each firing
    for a in recs:
        rid = ids[a["title"]]
        assert a["key"].startswith(rid + "-") and a["severity"] == "warning" and a["to"] == ["everyone"] and a["state"] == "active" and a["plugin"] == "automation"
    assert sorted(a["text"] for a in recs if a["title"] == "Low") == ["A low 15%", "B low 15%"]
    assert not [a for a in client.get("/api/upkeep/alerts", headers=H).json() if a["kind"] == "rule"]


def test_an_alert_step_that_the_hour_limit_refuses_is_noted_and_does_not_stop_the_rule(client):
    client.put("/api/automation", json={"rules": [rule("Low", {"type": "battery", "below": 20}, {"type": "alert", "text": "{node} low"}, rest_s=1)]}, headers=H)
    book = client.app.state.phost.providers["alerts"]
    for _ in range(60):
        book.charge("automation")                                               # the hour's allowance of new alerts, spent
    heard(client, "!a", name="A", battery=15)
    assert wait(lambda: any("alert not shown" in str(l) for l in client.auto.log)), client.auto.log
    assert alert_records(client) == []
