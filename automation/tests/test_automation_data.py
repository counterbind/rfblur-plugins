"""Automation's variables, lists and bot commands (interface 3: the registry of commands and the list of variables are rfblur's own)."""
import json, os, time

import pytest
from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config

from test_automation import H, GRANTS, wait, rule, heard, tx, alert_records

EXTRA = GRANTS + ["extend:fill@core.command", "extend:fill@core.variable"]


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/automation", json={"enabled": True, "optional": EXTRA}, headers=H).json()["enabled"]
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        for _ in range(100):
            if (c.app.state.host.get(rid).status or {}).get("state") == "connected" and len(c.get("/api/radios/%s/channels" % rid, headers=H).json() or []) > 1:
                break
            time.sleep(0.1)
        c.rid = rid
        c.auto = c.app.state.phost.ctxs["automation"].automation
        yield c


def put(c, **body):
    return c.put("/api/automation", json=body, headers=H)


def put_vars(c, vars_):
    return c.put("/api/automation/variables", json={"vars": vars_}, headers=H)


def put_lists(c, lists):
    return c.put("/api/automation/lists", json={"lists": lists}, headers=H)


def cmd_rule(word, then, name=None, **when):
    return rule(name or "cmd " + word, dict({"type": "command", "command": word}, **when), then, rest_s=10)


def book(c):
    """What the plugins wrote in the record (ctx.audit), as one text."""
    return json.dumps(c.app.state.store.record.list(limit=500), default=str)


# ---- variables
def test_variables_are_typed_bounded_and_recorded(client):
    c = client
    assert put_vars(c, [{"name": "n", "scope": "", "type": "number", "value": "x"}]).status_code == 400
    for huge in ("1e999", "nan", "inf", "1e12"):
        assert put_vars(c, [{"name": "n", "scope": "", "type": "number", "value": huge}]).status_code == 400, huge
    assert put_vars(c, [{"name": "Bad Name", "scope": "", "type": "text", "value": ""}]).status_code == 400
    assert put_vars(c, [{"name": "t", "scope": "", "type": "time", "value": "25:00"}]).status_code == 400
    assert put_vars(c, [{"name": "b", "scope": "", "type": "bool", "value": "maybe"}]).status_code == 400
    assert put_vars(c, [{"name": "a", "scope": "", "type": "text", "value": ""}, {"name": "a", "scope": "", "type": "text", "value": ""}]).status_code == 400
    assert put_vars(c, [{"name": "x", "scope": "nope", "type": "text", "value": ""}]).status_code == 400            # a rule that is not there
    r = put_vars(c, [{"name": "n", "scope": "", "type": "number", "value": " 4.50 "}, {"name": "b", "scope": "", "type": "bool", "value": "TRUE"},
                     {"name": "t", "scope": "", "type": "time", "value": "7:05"}, {"name": "s", "scope": "", "type": "text", "value": "x" * 500 + "\n\x07y"}])
    assert r.status_code == 200, r.text
    got = {v["name"]: v for v in r.json()["vars"]}
    assert (got["n"]["value"], got["b"]["value"], got["t"]["value"]) == ("4.5", "yes", "07:05")
    assert len(got["s"]["value"]) == 200 and "\n" not in got["s"]["value"]                                          # cut, and no control characters
    assert got["n"]["by"] and got["n"]["at"]                                                                        # who and when
    assert put_vars(c, [{"name": "v%d" % i, "scope": "", "type": "text", "value": ""} for i in range(21)]).status_code == 400   # 20 shared at most
    assert put_vars(c, [{"name": "n", "scope": "", "type": "number", "value": "9"}]).json()["vars"][0]["value"] == "9"
    log = book(c)
    assert "automation variable n changed: 4.5 -> 9" in log and "automation variable b deleted" in log


def test_a_rule_sets_a_variable_and_texts_read_it(client):
    c = client
    put_vars(c, [{"name": "count", "scope": "", "type": "number", "value": "0"}])
    assert put(c, rules=[rule("Set", {"type": "message", "contains": "setit"}, {"type": "set", "var": "count", "scope": "shared", "text": "41"}),
                         rule("Say", {"type": "message", "contains": "sayit"}, {"type": "reply", "text": "count is {automation.count}"})]).status_code == 200
    heard(c, "!a", "setit", name="Ann")
    assert wait(lambda: c.auto.data.get("", "count")["value"] == "41"), c.auto.log
    heard(c, "!b", "sayit", name="Bo")
    assert wait(lambda: tx(c)), c.auto.log
    assert tx(c)[0][2] == "count is 41"
    # a value that does not fit the type is not kept, and the log says why
    assert put(c, rules=[rule("Bad", {"type": "message", "contains": "badone"}, {"type": "set", "var": "count", "scope": "shared", "text": "{node}"})]).status_code == 200
    heard(c, "!c", "badone", name="Cy")
    assert wait(lambda: any("is not a number" in l["what"] for l in c.auto.log)), c.auto.log
    assert c.auto.data.get("", "count")["value"] == "41"
    # a rule may not make up variables, or use ones that are not there
    assert put(c, rules=[rule("x", {"type": "message"}, {"type": "set", "var": "ghost", "scope": "shared", "text": "1"})]).status_code == 400
    # the shared variable is on rfblur's own list as well
    assert any(v["name"] == "automation.count" for v in c.get("/api/variables", headers=H).json() if isinstance(v, dict) and "name" in v)


def test_what_comes_from_the_air_is_never_read_as_a_variable(client):
    c = client
    put_vars(c, [{"name": "last", "scope": "", "type": "text", "value": ""}])
    assert put(c, rules=[rule("Keep", {"type": "message", "contains": "keep"}, {"type": "set", "var": "last", "scope": "shared", "text": "{text}"}),
                         rule("Say", {"type": "message", "contains": "say"}, {"type": "reply", "text": "last: {automation.last}"})]).status_code == 200
    heard(c, "!a", "keep {coords} {my.secret} <id> {automation.last}", name="Ann")
    assert wait(lambda: c.auto.data.get("", "last")["value"]), c.auto.log
    heard(c, "!b", "say", name="Bo")
    assert wait(lambda: tx(c)), c.auto.log
    out = tx(c)[0][2]
    assert "{" not in out and "<" not in out and "39.7" not in out and "?" not in out.replace("last: ", "")[:0]       # no braces left to read, nothing filled in
    assert "(coords)" in out


def test_a_variable_for_one_rule_stays_with_it(client):
    c = client
    v = put(c, rules=[rule("A", {"type": "message", "contains": "aaa"}, {"type": "reply", "text": "mine {my.k} theirs {automation.k}"})]).json()
    rid = v["rules"][0]["id"]
    assert put_vars(c, [{"name": "k", "scope": rid, "type": "text", "value": "one"}, {"name": "k", "scope": "", "type": "text", "value": "all"}]).status_code == 200
    heard(c, "!a", "aaa", name="Ann")
    assert wait(lambda: tx(c)), c.auto.log
    assert tx(c)[0][2] == "mine one theirs all"
    put(c, rules=[])                                                                                 # the rule goes: so does its variable
    assert [(x["scope"], x["name"]) for x in c.auto.data.variables()] == [("", "k")]


def test_a_rule_waits_for_a_variable(client):
    c = client
    put_vars(c, [{"name": "mode", "scope": "", "type": "text", "value": "off"}])
    assert put(c, rules=[rule("Only", {"type": "message", "contains": "hi", "only_if": {"var": "mode", "scope": "shared", "op": "is", "value": "on"}}, {"type": "reply", "text": "ok"})]).status_code == 200
    heard(c, "!a", "hi", name="Ann")
    time.sleep(0.5)
    assert tx(c) == []
    c.auto.data.set("", "mode", "on", "test")
    heard(c, "!b", "hi", name="Bo")
    assert wait(lambda: len(tx(c)) == 1), c.auto.log
    assert put(c, rules=[rule("x", {"type": "message", "only_if": {"var": "mode", "scope": "shared", "op": "above", "value": "1"}}, {"type": "alert", "text": "x"})]).status_code == 400   # text is not above anything


# ---- lists
def test_lists_are_bounded_checked_and_recorded(client):
    c = client
    assert put_lists(c, [{"name": "L", "kind": "node", "items": ["!ok", "bad id with spaces"]}]).status_code == 400
    assert put_lists(c, [{"name": "a", "kind": "node", "items": ["!x"]}, {"name": "a", "kind": "text", "items": []}]).status_code == 400
    assert put_lists(c, [{"name": "a", "kind": "node", "items": ["!%d" % i for i in range(201)]}]).status_code == 400
    assert put_lists(c, [{"name": "a", "kind": "node", "items": ["!x"] * 1000}]).status_code == 400            # a long list of one thing is a big request, refused before it is read
    assert put_lists(c, [{"name": "l%d" % i, "kind": "text", "items": []} for i in range(21)]).status_code == 400
    r = put_lists(c, [{"name": "crew", "kind": "node", "items": "!A1\n!a1\n  !b2  \n"}, {"name": "bad", "kind": "text", "items": ["Spam", "free money"]}])
    assert r.status_code == 200, r.text
    assert {x["name"]: x["items"] for x in r.json()["lists"]} == {"crew": ["!A1", "!b2"], "bad": ["Spam", "free money"]}      # one of each, in the order given
    assert "automation list crew added: 2 items" in book(c)


def test_a_rule_asks_whether_the_sender_is_in_a_list_or_the_words_are(client):
    c = client
    put_lists(c, [{"name": "crew", "kind": "node", "items": ["!a"]}, {"name": "bad", "kind": "text", "items": ["free money"]}])
    assert put(c, rules=[rule("Crew", {"type": "message", "contains": "status", "in_list": {"name": "crew", "mode": "in"}}, {"type": "reply", "text": "crew ok {node}"}),
                         rule("Others", {"type": "message", "contains": "status", "in_list": {"name": "crew", "mode": "not_in"}}, {"type": "reply", "text": "who are you"}),
                         rule("Spam", {"type": "message", "words_list": "bad"}, {"type": "alert", "text": "spam from {node}"})]).status_code == 200
    heard(c, "!a", "status", name="Ann")
    heard(c, "!z", "status", name="Zed")
    assert wait(lambda: len(tx(c)) == 2), c.auto.log
    assert sorted(tx(c)) == [("!a", 0, "crew ok Ann") if False else x for x in sorted(tx(c))] and {t[0]: t[2] for t in tx(c)} == {"!a": "crew ok Ann", "!z": "who are you"}
    heard(c, "!y", "Get FREE money now", name="Yo")
    assert wait(lambda: alert_records(c)), c.auto.log
    # a list that goes away matches no one, in either direction (a "not in" rule must not turn into "everyone")
    put_lists(c, [])
    time.sleep(0.2)
    c.auto._fired.clear(); c.auto._burst.clear()
    n = len(tx(c))
    heard(c, "!q", "status", name="Qu")
    time.sleep(0.6)
    assert len(tx(c)) == n
    assert put(c, rules=[rule("x", {"type": "message", "in_list": {"name": "gone", "mode": "in"}}, {"type": "alert", "text": "x"})]).status_code == 400


def test_rules_add_to_and_remove_from_lists_within_the_limits(client):
    c = client
    put_lists(c, [{"name": "seen", "kind": "node", "items": []}])
    assert put(c, rules=[rule("Add", {"type": "message", "contains": "join"}, {"type": "list_add", "list": "seen", "text": "{id}"}),
                         rule("Del", {"type": "message", "contains": "leave"}, {"type": "list_remove", "list": "seen", "text": "{id}"}),
                         rule("Odd", {"type": "message", "contains": "odd"}, {"type": "list_add", "list": "seen", "text": "{text}"})]).status_code == 200
    heard(c, "!a", "join", name="Ann")
    assert wait(lambda: c.auto.data.has("seen", "!a")), c.auto.log
    heard(c, "!a", "odd {coords} \n x", name="Ann")                     # what is not a node id is refused
    assert wait(lambda: any("not a node id" in l["what"] for l in c.auto.log)), c.auto.log
    assert c.auto.data.one("seen")["items"] == ["!a"]
    c.auto._fired.clear(); c.auto._burst.clear()
    heard(c, "!a", "leave", name="Ann")
    assert wait(lambda: not c.auto.data.has("seen", "!a")), c.auto.log
    from automation.server.data import MAX_ITEMS
    assert c.auto.data.add("seen", "!x0") and True
    for i in range(1, MAX_ITEMS):
        c.auto.data.add("seen", "!x%d" % i)
    with pytest.raises(Exception, match="full"):
        c.auto.data.add("seen", "!over")


# ---- bot commands
def commands(c):
    return {x["name"]: x for x in c.get("/api/commands", headers=H).json()["commands"]}


def test_a_command_rule_adds_one_command_to_the_one_list(client):
    c = client
    r = put(c, rules=[cmd_rule("tide", {"type": "reply", "text": "High at {time}"}, help="Say when the tide is high.", usage="[place]")])
    assert r.status_code == 200, r.text
    assert r.json()["commands"] == {"tide": "in force"}
    row = commands(c)["tide"]
    assert row["plugin"] == "automation" and row["help"] == "Say when the tide is high." and row["usage"] == "[place]"
    put(c, rules=[])
    assert "tide" not in commands(c)                                                              # the word is free as soon as the rule is gone
    for bad in ("help", "Two Words", "9up", "x" * 30, ""):
        assert put(c, rules=[cmd_rule(bad, {"type": "reply", "text": "x"})]).status_code == 400, bad
    assert put(c, rules=[cmd_rule("a", {"type": "reply", "text": "x"}), cmd_rule("a", {"type": "reply", "text": "y"}, name="again")]).status_code == 400   # one rule for a word
    r = put(c, rules=[cmd_rule("a", {"type": "action", "plugin": "x", "action": "y"})])
    assert r.status_code == 400 and "may not run an action" in r.json()["detail"]                                      # its words come from the air: no actions


def test_a_command_answers_the_sender_alone_and_rests_per_sender(client):
    c = client
    put(c, rules=[cmd_rule("tide", {"type": "reply", "text": "{node}: high at noon. You said: {text}"})])
    heard(c, "!a", "!tide Alden", peer=True, name="Ann")
    assert wait(lambda: tx(c)), c.auto.log
    assert tx(c)[0][0] == "!a" and tx(c)[0][2] == "Ann: high at noon. You said: Alden"
    heard(c, "!a", "!tide again", peer=True, name="Ann")                               # the same person again, at once: not answered
    time.sleep(0.6)
    assert len(tx(c)) == 1
    heard(c, "!b", "!tide", peer=True, name="Bo")                                      # another is
    assert wait(lambda: len(tx(c)) == 2), c.auto.log


def test_the_plugin_itself_limits_how_often_one_person_uses_a_command(client):
    c = client
    put(c, rules=[cmd_rule("tide", {"type": "reply", "text": "ok"})])
    ask = {"radio": c.rid, "from_id": "!k", "via": "direct"}
    assert c.auto._command("tide", ask) == {"reply": "ok"}
    assert c.auto._command("tide", ask) == {}                                          # the same person again within the rest
    assert c.auto._command("tide", dict(ask, from_id="!l")) == {"reply": "ok"}         # another person is not held by it
    c.auto._fired.clear(); c.auto._burst.clear()
    for i in range(10):
        c.auto._command("tide", dict(ask, from_id="!n%d" % i))
    assert len(c.auto._burst["" + c.auto.conf()["rules"][0]["id"]]) <= 5                # and a crowd of people is held to a burst


def test_what_a_command_is_given_is_cut_and_never_read_as_a_template(client):
    c = client
    put(c, rules=[cmd_rule("echo", {"type": "reply", "text": "[{text}]"})])
    heard(c, "!a", "!echo " + "{coords}<id>{my.x}" + "z" * 400, peer=True, name="Ann")
    assert wait(lambda: tx(c)), c.auto.log
    out = tx(c)[0][2]
    assert out.startswith("[{coords}<id>{my.x}zzz") and len(out) <= 200 and "39." not in out                 # given as typed, never filled in
    a = c.auto._command("echo", {"radio": c.rid, "from_id": "!x", "args": "a\x00b\nc" + "q" * 900, "via": "direct"})
    assert a["reply"].startswith("[a b c") and len(a["reply"]) <= 200


def test_who_may_use_a_command(client):
    c = client
    put_lists(c, [{"name": "crew", "kind": "node", "items": ["!a"]}])
    put(c, rules=[cmd_rule("open", {"type": "reply", "text": "for crew"}, allow={"mode": "list", "list": "crew"})])
    heard(c, "!z", "!open", peer=True, name="Zed")
    time.sleep(0.6)
    assert tx(c) == []                                                                  # not on the list: no answer at all
    heard(c, "!a", "!open", peer=True, name="Ann")
    assert wait(lambda: tx(c)), c.auto.log
    assert tx(c)[0][:1] == ("!a",)
    assert put(c, rules=[cmd_rule("open", {"type": "reply", "text": "x"}, allow={"mode": "list", "list": "nolist"})]).status_code == 400
    put_lists(c, [])                                                                    # the list goes: nobody may use it
    assert c.auto._command("open", {"radio": c.rid, "from_id": "!a", "via": "direct"}) == {}


def test_where_a_command_is_answered(client):
    c = client
    put(c, rules=[cmd_rule("dm", {"type": "reply", "text": "dm only"}, where="direct"), cmd_rule("ch", {"type": "reply", "text": "channel 1"}, where="channel", channel=1)])
    a = lambda w, **k: c.auto._command(w, dict({"radio": c.rid, "from_id": "!q%d" % time.time_ns(), "via": "direct"}, **k))
    assert a("dm") and not a("dm", via="channel", channel=0)
    assert not a("ch") and not a("ch", via="channel", channel=0) and a("ch", via="channel", channel=1)


def test_a_command_is_never_answered_while_dark_or_off(client):
    c = client
    put(c, rules=[cmd_rule("tide", {"type": "reply", "text": "yes"})])
    ask = {"radio": c.rid, "from_id": "!k", "via": "direct"}
    c.post("/api/dark", json={"on": True}, headers=H)
    assert c.auto._command("tide", ask) == {}                                          # the plugin says nothing
    heard(c, "!a", "!tide", peer=True, name="Ann")
    time.sleep(0.6)
    assert tx(c) == []                                                                  # and rfblur would not send it
    c.post("/api/dark", json={"on": False}, headers=H)
    assert c.auto._command("tide", dict(ask, from_id="!l")) == {"reply": "yes"}
    put(c, rules=[cmd_rule("tide", {"type": "reply", "text": "yes"}, name="off") | {"on": False}])
    assert c.auto._command("tide", dict(ask, from_id="!m")) == {}


@pytest.fixture
def small_quota(client):
    """The same, with the plugin allowed to send only 3 an hour."""
    quota = [g for g in EXTRA if not g.startswith("messages:send")] + ["messages:send?rate=lora:3/h,hf:3/h,ip:3/h,other:3/h"]
    client.app.state.phost.store.set_grants("automation", [(g, 1, 1) for g in quota + ["radios:read", "messages:read", "nodes:read"]])
    return client


def test_a_command_reply_is_an_automatic_send_within_the_plugins_quota(small_quota):
    c = small_quota
    put(c, rules=[cmd_rule("tide", {"type": "reply", "text": "ok"})])
    for i in range(6):                                                                  # six different people, all within rfblur's own limit of six a minute
        heard(c, "!s%d" % i, "!tide", peer=True, name="S%d" % i)
        time.sleep(0.15)
    time.sleep(1.5)
    assert len(tx(c)) == 3                                                              # the plugin's own allowance for sending (3 an hour here) is spent, and no more goes out


def test_a_command_another_plugin_holds_is_refused_in_plain_words(client):
    c = client
    host = c.app.state.phost
    from rfblur.plugin_host import host as PH
    base = next(b for b, bundled in host.dirs if not bundled)
    root = os.path.join(base, "tidebot", "1.0.0")
    os.makedirs(os.path.join(root, "server"), exist_ok=True)
    open(os.path.join(root, "server", "__init__.py"), "w").write("def setup(ctx):\n    return 'ready'\n")
    m = {"manifest": 2, "id": "tidebot", "name": "Tidebot", "version": "1.0.0", "api": 2, "author": "T", "license": "MIT", "kind": ["server"], "interface": 3,
         "requires": ["extend:fill@core.command", "messages:send"], "fills": [{"plugin": "core", "point": "command", "why": "!tide", "claims": ["tide"]}]}
    open(os.path.join(root, "rfblur-plugin.json"), "w").write(json.dumps(m))
    host.scan()
    host.enable("tidebot")
    r = put(c, rules=[cmd_rule("tide", {"type": "reply", "text": "mine"})])
    assert r.status_code == 400 and "already taken by Tidebot" in r.json()["detail"], r.text
    assert c.auto.conf()["rules"] == []                                                # nothing was saved
    assert put(c, rules=[cmd_rule("surf", {"type": "reply", "text": "mine"})]).status_code == 200     # another word is fine
    host.disable("tidebot")
    assert put(c, rules=[cmd_rule("surf", {"type": "reply", "text": "mine"}), cmd_rule("tide", {"type": "reply", "text": "mine"}, name="t2")]).status_code == 200
    host.enable("tidebot")                                                              # and a plugin that claims a word Automation chose may be switched on: its claim wins
    assert c.auto._sync_commands() and "taken" in c.auto.view()["commands"]["tide"]


def test_a_command_can_set_a_variable_and_answer(client):
    c = client
    put_vars(c, [{"name": "hits", "scope": "", "type": "number", "value": "0"}])
    put(c, rules=[cmd_rule("count", {"type": "set", "var": "hits", "scope": "shared", "text": "{text}", "reply": "hits is now {automation.hits}"})])
    out = c.auto._command("count", {"radio": c.rid, "from_id": "!a", "args": "7", "via": "direct"})
    assert out == {"reply": "hits is now 7"}
    assert c.auto._command("count", {"radio": c.rid, "from_id": "!b", "args": "lots", "via": "direct"}) == {}       # not a number: kept as it was, no answer
    assert c.auto.data.get("", "hits")["value"] == "7"
