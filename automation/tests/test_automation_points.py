"""Automation owns two extension points, `trigger` and `step` (plugin_host/points.py in rfblur; docs/PLUGIN-HOST.md, Extension points):
other plugins add kinds of event that set off a rule and kinds of step a rule ends with, and Automation's page lists what they add. The
"Run an action" step is unchanged (test_automation.py)."""
import json, os, time

import pytest

from rfblur.plugin_host import host as PH

from test_automation import H, GRANTS, client, wait, rule, rule_alerts  # noqa: F401  (the fixture)

TRIGGER = "extend:fill@automation.trigger"
STEP = "extend:fill@automation.step"


def filler(c, pid="tides", points=("trigger", "step")):
    """A plugin of the data folder that fills Automation's points, scanned and switched on; returns its ctx."""
    phost = c.app.state.phost
    base = next(b for b, bundled in phost.dirs if not bundled)
    root = os.path.join(base, pid, "1.0.0")
    os.makedirs(os.path.join(root, "server"), exist_ok=True)
    open(os.path.join(root, "server", "__init__.py"), "w").write("def setup(ctx):\n    return 'ready'\n")
    m = {"manifest": 2, "id": pid, "name": pid.title(), "version": "1.0.0", "api": 2, "author": "Test", "license": "MIT", "kind": ["server"], "interface": 3,
         "requires": ["extend:fill@automation." + p for p in points], "fills": [{"plugin": "automation", "point": p, "why": "adds a " + p} for p in points]}
    open(os.path.join(root, "rfblur-plugin.json"), "w").write(json.dumps(m))
    phost.scan()
    phost.enable(pid)
    return PH.Ctx(phost, pid)


def extras(c):
    return c.get("/api/automation", headers=H).json()["extras"]


def test_automation_declares_its_two_points(client):
    pts = {p["id"]: p for p in client.app.state.phost.entries["automation"].manifest["points"]}
    assert set(pts) == {"trigger", "step"}
    assert pts["step"]["call"] and pts["trigger"]["signal"] and pts["trigger"]["limit"] >= 10
    names = {r["point"] for r in client.get("/api/extension-points", headers=H).json()["points"] if r["owner"] == "automation"}
    assert names == {"trigger", "step"}


def test_a_trigger_another_plugin_adds_sets_off_a_rule(client):
    c = client
    tides = filler(c)
    assert extras(c) == {"triggers": [], "steps": []}
    assert tides.extend("automation.trigger", "turn", None, label="The tide turns", about="The tide has just turned from rising to falling or the other way round.") is True
    assert extras(c)["triggers"] == [{"plugin": "tides", "plugin_name": "Tides", "id": "turn", "label": "The tide turns", "about": "The tide has just turned from rising to falling or the other way round."}]
    r = c.put("/api/automation", json={"rules": [rule("Tide", {"type": "ext", "plugin": "tides", "trigger": "turn"}, {"type": "alert", "text": "Tide: {text} ({value}) at {area}"}, rest_s=60)]}, headers=H)
    assert r.status_code == 200, r.text
    assert tides.signal_owner("automation.trigger", "turn", {"text": "turning to ebb", "value": "3.1 m", "area": "Harbor"}) is True
    assert wait(lambda: rule_alerts(c) == ["Tide: turning to ebb (3.1 m) at Harbor"]), (rule_alerts(c), c.auto.log)
    tides.signal_owner("automation.trigger", "turn", {"text": "again"})
    time.sleep(0.4)
    assert len(rule_alerts(c)) == 1                                                       # the rule rests, as every rule does
    for bad in ({"text": "x" * 500}, {"text": 5}):
        with pytest.raises(ValueError):
            tides.signal_owner("automation.trigger", "turn", bad)                     # a signal is checked in rfblur before Automation hears it


def test_a_rule_needs_a_trigger_that_is_there_and_goes_quiet_when_it_goes(client):
    c = client
    tides = filler(c)
    ext = {"type": "ext", "plugin": "tides", "trigger": "turn"}
    r = c.put("/api/automation", json={"rules": [rule("Tide", ext, {"type": "alert", "text": "x"})]}, headers=H)
    assert r.status_code == 400 and "trigger" in r.json()["detail"].lower()                # nothing adds it yet
    tides.extend("automation.trigger", "turn", None, label="The tide turns")
    assert c.put("/api/automation", json={"rules": [rule("Tide", ext, {"type": "alert", "text": "x"}), rule("Echo", ext, {"type": "reply", "text": "x"})]}, headers=H).status_code == 400   # an answer needs a message
    assert c.put("/api/automation", json={"rules": [rule("Tide", ext, {"type": "alert", "text": "went off"})]}, headers=H).status_code == 200
    c.app.state.phost.points.switch("automation", "trigger", "tides", False, "test")      # an administrator switches it off for this point
    assert extras(c)["triggers"] == []
    assert tides.signal_owner("automation.trigger", "turn", {"text": "x"}) is False
    time.sleep(0.3)
    assert rule_alerts(c) == []
    saved = c.get("/api/automation", headers=H).json()["rules"]
    assert [r["name"] for r in saved] == ["Tide"]                                          # the rule stays, waiting for the trigger to come back
    c.app.state.phost.points.switch("automation", "trigger", "tides", True, "test")
    assert extras(c)["triggers"][0]["id"] == "turn"


def test_a_step_another_plugin_adds_is_run_through_the_host(client):
    c = client
    tides = filler(c)
    seen = []
    fields = [{"key": "where", "label": "Where", "kind": "choice", "choices": [["a", "Dock A"], ["b", "Dock B"]]}, {"key": "level", "label": "Level", "kind": "number"}]
    tides.extend("automation.step", "log", lambda a: seen.append((a["text"], a["rule"], a["fields"])) or {"note": "logged " + a["text"]}, label="Log a tide mark", about="Writes one line to the tide log.", fields=fields)
    assert extras(c)["steps"][0]["fields"] == fields and extras(c)["steps"][0]["id"] == "log"
    step = {"type": "ext", "plugin": "tides", "step": "log", "text": "Mark from {node}", "fields": {"where": "a", "level": 2}}
    assert c.put("/api/automation", json={"rules": [rule("Mark", {"type": "message", "contains": "mark"}, step)]}, headers=H).status_code == 200
    bad = dict(step, fields={"where": "zzz", "level": 2})
    assert c.put("/api/automation", json={"rules": [rule("Mark", {"type": "message", "contains": "mark"}, bad)]}, headers=H).status_code == 400
    assert c.put("/api/automation", json={"rules": [rule("Mark", {"type": "message", "contains": "mark"}, dict(step, plugin="nobody"))]}, headers=H).status_code == 400
    from test_automation import heard
    heard(c, "!a", "mark this", name="Ann")
    assert wait(lambda: seen), c.auto.log
    assert seen == [("Mark from Ann", "Mark", {"where": "a", "level": 2})]
    assert wait(lambda: c.auto.log and c.auto.log[-1]["what"] == "step tides.log: logged Mark from Ann"), c.auto.log


def test_a_step_that_fails_or_is_gone_does_nothing_and_says_why(client):
    c = client
    tides = filler(c)

    def boom(args):
        raise RuntimeError("down")
    tides.extend("automation.step", "log", boom, label="Log", about="Writes a line.")
    step = {"type": "ext", "plugin": "tides", "step": "log", "text": "x", "fields": {}}
    assert c.put("/api/automation", json={"rules": [rule("Mark", {"type": "message", "contains": "mark"}, step)]}, headers=H).status_code == 200
    from test_automation import heard
    heard(c, "!a", "mark", name="Ann")
    assert wait(lambda: c.auto.log and c.auto.log[-1]["what"].startswith("not done: step tides.log")), c.auto.log
    assert c.app.state.phost.errors.list(plugin="tides") and c.app.state.phost.errors.list(plugin="automation") == []     # the failure is the filler's
    c.app.state.phost.disable("tides")
    heard(c, "!b", "mark", name="Bo")
    assert wait(lambda: len(c.auto.log) >= 2 and "not available" in c.auto.log[-1]["what"]), c.auto.log


def test_a_step_is_not_run_while_dark(client):
    c = client
    tides = filler(c)
    seen = []
    tides.extend("automation.step", "log", lambda a: seen.append(a["text"]) or {"note": "ok"}, label="Log", about="Writes a line.")
    step = {"type": "ext", "plugin": "tides", "step": "log", "text": "x", "fields": {}}
    assert c.put("/api/automation", json={"rules": [rule("Mark", {"type": "message", "contains": "mark"}, step)]}, headers=H).status_code == 200
    c.post("/api/dark", json={"on": True}, headers=H)
    from test_automation import heard
    heard(c, "!a", "mark", name="Ann")
    assert wait(lambda: c.auto.log and "dark" in c.auto.log[-1]["what"]), c.auto.log
    assert seen == []
    c.post("/api/dark", json={"on": False}, headers=H)


def test_the_page_lists_what_other_plugins_add_and_the_run_an_action_step_stays(client):
    c = client
    tides = filler(c)
    tides.extend("automation.trigger", "turn", None, label="The tide turns")
    tides.extend("automation.step", "log", lambda a: {"note": "x"}, label="Log", about="Writes a line.")
    v = c.get("/api/automation", headers=H).json()
    assert [t["id"] for t in v["extras"]["triggers"]] == ["turn"] and [s["id"] for s in v["extras"]["steps"]] == ["log"]
    src = open(os.path.join(os.path.dirname(__file__), "..", "page-src", "Pane.svelte"), encoding="utf-8").read()
    assert "extras" in src and "Added by other plugins" in src and "['action', 'run an action of another plugin']" in src


def test_a_signal_nobody_waits_for_is_not_carried_and_the_filler_can_see_it(client):
    c = client
    tides = filler(c)
    tides.extend("automation.trigger", "turn", None, label="The tide turns")
    assert tides.signal_wanted("automation.trigger", "turn") is False                    # no rule waits for it: a filler can save its work
    assert tides.signal_owner("automation.trigger", "turn", {"text": "x"}) is False
    rule_on = rule("Tide", {"type": "ext", "plugin": "tides", "trigger": "turn"}, {"type": "alert", "text": "Tide: {text}"}, rest_s=60)
    assert c.put("/api/automation", json={"rules": [rule_on]}, headers=H).status_code == 200
    assert tides.signal_wanted("automation.trigger", "turn") is True
    assert tides.signal_owner("automation.trigger", "turn", {"text": "up"}) is True and wait(lambda: rule_alerts(c) == ["Tide: up"])


def test_the_action_depth_goes_from_a_signal_through_the_rule_to_its_step(client):
    from rfblur.plugin_host.actions import DEPTH
    c = client
    tides = filler(c)
    depths = []
    tides.extend("automation.trigger", "turn", None, label="The tide turns")
    tides.extend("automation.step", "log", lambda a: depths.append(DEPTH.get()) or {"note": "ok"}, label="Log", about="Writes a line.")
    rule_on = rule("Tide", {"type": "ext", "plugin": "tides", "trigger": "turn"}, {"type": "ext", "plugin": "tides", "step": "log", "text": "x", "fields": {}}, rest_s=60)
    assert c.put("/api/automation", json={"rules": [rule_on]}, headers=H).status_code == 200
    token = DEPTH.set(2)
    try:
        assert tides.signal_owner("automation.trigger", "turn", {"text": "up"}) is True
    finally:
        DEPTH.reset(token)
    assert wait(lambda: depths) and depths == [2]


def test_a_slow_plugin_variable_in_a_rule_does_not_hold_the_server_loop(client):
    import asyncio
    c = client
    tides = filler(c, "wx", points=())
    phost = c.app.state.phost
    ctx = tides
    phost.entries["wx"].manifest["fills"] = [{"plugin": "core", "point": "variable", "why": "x", "claims": [], "min_version": 1}]
    phost.store.set_grants("wx", [("extend:fill@core.variable", 1, 1)])
    ctx.extend("core.variable", "slow", lambda a: time.sleep(1.5) or {"value": "late"}, about="Slow.", example="1")
    r = rule("Slow", {"type": "message", "contains": "slowmark"}, {"type": "alert", "text": "[{wx.slow}]"}, rest_s=60)
    assert c.put("/api/automation", json={"rules": [r]}, headers=H).status_code == 200
    from test_automation import heard
    lag = []

    async def probe():
        t = time.monotonic()
        for _ in range(8):
            await asyncio.sleep(0.05)
            lag.append(time.monotonic() - t)
            t = time.monotonic()
    heard(c, "!a", "slowmark", name="Ann")
    c.portal.call(probe)
    assert max(lag) < 0.5
    assert wait(lambda: rule_alerts(c) == ["[late]"], 10), (rule_alerts(c), c.auto.log)
