"""Review fixes: command steps that act spend rfblur's limits, text from the air is marked and cleaned, the record names the sender, format characters,
slow patterns, groups reserved, clash retry."""
import asyncio, json, os, time

import pytest

from test_automation import H, wait, rule, heard, tx, alert_records
from test_automation_data import client, put, put_vars, put_lists, cmd_rule, book  # noqa: F401
from automation.server.textmatch import Matcher, MatchError
from automation.server import data as DT


def test_a_command_that_only_alerts_still_spends_the_command_budget(client):
    c = client
    put(c, rules=[cmd_rule("sos", {"type": "alert", "text": "sos from {node}"})])
    assert c.auto._command("sos", {"radio": c.rid, "from_id": "!zz", "args": "", "via": "direct"}) == {"acted": True}     # rfblur is told it acted
    for i in range(40):                                                         # forged ids
        heard(c, "!z%d" % i, "!sos", peer=True, name="Z%d" % i)
    time.sleep(2.5)
    alerts = alert_records(c)
    assert 1 <= len(alerts) <= 6                                                # six a minute on a radio, as for a reply
    assert len(c.app.state.phost.points.answered) <= 6


def test_a_command_with_a_side_effect_step_rests_at_least_a_minute(client):
    r = put(c := client, rules=[cmd_rule("sos", {"type": "alert", "text": "x"})])
    assert r.json()["rules"][0]["rest_s"] >= 60
    assert put(c, rules=[cmd_rule("hi", {"type": "reply", "text": "x"})]).json()["rules"][0]["rest_s"] == 10          # a reply may rest less


def test_text_from_the_air_is_cleaned_marked_and_handed_on_harmless(client):
    c = client
    put_vars(c, [{"name": "last", "scope": "", "type": "text", "value": ""}])
    put(c, rules=[cmd_rule("note", {"type": "set", "var": "last", "scope": "shared", "text": "{text}"})])
    out = c.auto._command("note", {"radio": c.rid, "from_id": "!a", "args": "{automation.last} <coords>", "via": "direct"})
    v = c.auto.data.get("", "last")
    assert v["air"] is True and v["value"] == "{automation.last} <coords>"
    assert c.auto._var_value("last") == {"value": "(automation.last) ‹coords›", "air": True}
    put_vars(c, [{"name": "last", "scope": "", "type": "text", "value": "by hand"}])                              # written on the page: not from the air
    assert c.auto._var_value("last") == {"value": "by hand"}


def test_action_parameters_never_read_filled_text_for_captures(client):
    c = client
    seen = []

    async def fake_do(r, radio, text, message, params=None):
        seen.append(params)
    c.auto._do = fake_do
    r = {"id": "x", "name": "n", "on": True, "rest_s": 60, "when": {"type": "message"}, "then": {"type": "action", "text": "", "plugin": "p", "action": "a", "params": {"p": "{text}"}}}
    c.auto._go(r, c.rid, {"id": "!a", "node": "A", "text": "<n>", "_caps": {"n": "SECRET"}}, None, 0)
    assert wait(lambda: seen), c.auto.log
    assert "SECRET" not in json.dumps(seen)


def test_the_record_names_the_sender_and_radio_of_a_change_from_the_air(client):
    c = client
    put_vars(c, [{"name": "hits", "scope": "", "type": "number", "value": "0"}])
    put_lists(c, [{"name": "seen", "kind": "node", "items": []}])
    put(c, rules=[cmd_rule("hit", {"type": "set", "var": "hits", "scope": "shared", "text": "{text}"}, name="hit"), cmd_rule("join", {"type": "list_add", "list": "seen", "text": "{id}"}, name="join")])
    c.auto._command("hit", {"radio": c.rid, "from_id": "!abc12345", "args": "5", "via": "direct"})
    c.auto._command("join", {"radio": c.rid, "from_id": "!abc12345", "args": "", "via": "direct"})
    log = book(c)
    assert log.count("from !abc12345 on %s" % c.rid) >= 2                         # the rule, the sender and the radio, for both changes
    put(c, rules=[rule("msg", {"type": "message", "contains": "setme"}, {"type": "set", "var": "hits", "scope": "shared", "text": "7"})])
    heard(c, "!m1", "setme", name="Em")
    assert wait(lambda: "from !m1 on %s" % c.rid in book(c)), c.auto.log                       # and for a rule that fires on a message


def test_deleting_a_rules_variables_is_recorded(client):
    c = client
    v = put(c, rules=[rule("A", {"type": "message", "contains": "aaa"}, {"type": "alert", "text": "x"})]).json()
    put_vars(c, [{"name": "mine", "scope": v["rules"][0]["id"], "type": "text", "value": "1"}])
    put(c, rules=[])
    assert "automation variable mine deleted" in book(c)


def test_writes_to_the_record_from_the_air_are_capped(client):
    c = client
    put_lists(c, [{"name": "seen", "kind": "node", "items": []}])
    for i in range(DT.AIR_AUDIT_PER_HOUR + 20):
        c.auto.data.add("seen", "!n%d" % i, "from !n%d" % i, air=True)
    text = book(c)
    assert text.count("automation list seen: added") <= DT.AIR_AUDIT_PER_HOUR + 1 and "not recorded" in text


def test_format_characters_are_stripped(client):
    c = client
    assert DT.clean("a‮b​c⁦d﻿") == "abcd"
    r = put_lists(c, [{"name": "crew", "kind": "node", "items": ["!ab​c", "!abc"]}])
    assert r.json()["lists"][0]["items"] == ["!abc"]                                  # the look-alike is the same item
    assert c.auto._command("hit", {"radio": c.rid, "from_id": "!a", "via": "direct"}) == {}


@pytest.mark.parametrize("pat", ["(a|aa)+$", r"(\w|\d)*x", "(a|b)*c", "(x+x+)+y"])
def test_slow_patterns_are_refused(pat):
    with pytest.raises(MatchError):
        Matcher("regex", pat)


def test_ordinary_patterns_still_work():
    assert Matcher("regex", r"^check ?in\b").match("Check in now") is not None
    assert Matcher("regex", r"(\d+)\s*(km|mi)").match("go 5 km")["2"] == "km"          # alternation outside a repeated group is fine


def test_a_group_cannot_say_who_may_use_a_command_and_is_refused_in_plain_words(client):
    c = client
    r = put(c, rules=[cmd_rule("g", {"type": "reply", "text": "x"}, allow={"mode": "group", "group": "group:crew"})])
    assert r.status_code == 400 and "radio node" in r.text and "account" in r.text
    assert c.auto._may({"when": {"allow": {"mode": "group", "group": "group:crew"}}}, c.rid, "!a") is False      # an old kept rule answers nobody


def test_a_word_taken_by_a_claim_is_told_and_tried_again(client):
    c = client
    host = c.app.state.phost
    put(c, rules=[cmd_rule("tide", {"type": "reply", "text": "mine"})])
    base = next(b for b, bundled in host.dirs if not bundled)
    root = os.path.join(base, "tidebot", "1.0.0")
    os.makedirs(os.path.join(root, "server"), exist_ok=True)
    open(os.path.join(root, "server", "__init__.py"), "w").write("def setup(ctx):\n    return 'ready'\n")
    m = {"manifest": 2, "id": "tidebot", "name": "Tidebot", "version": "1.0.0", "api": 2, "author": "T", "license": "MIT", "kind": ["server"], "interface": 3,
         "requires": ["extend:fill@core.command", "messages:send"], "fills": [{"plugin": "core", "point": "command", "why": "!tide", "claims": ["tide"]}]}
    open(os.path.join(root, "rfblur-plugin.json"), "w").write(json.dumps(m))
    host.scan()
    host.enable("tidebot")                                                       # allowed: its claim beats the chosen word
    c.auto._tick()
    assert "taken" in c.auto.view()["commands"]["tide"]
    assert any("tide" in json.dumps(e) for e in host.errors.list(plugin="automation"))
    host.disable("tidebot")
    c.auto._tick()                                                               # the retry (once a minute in the plugin's loop)
    assert c.auto.view()["commands"]["tide"] == "in force"


def test_the_plugin_uses_the_fixed_prefix_constant(client):
    assert client.auto.ctx.command_prefix == "!"
