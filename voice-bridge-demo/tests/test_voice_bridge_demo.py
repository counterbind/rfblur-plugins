"""The voice bridge demo with stand-in radios (no sound card, no keying line, no radio), inside rfblur and in a process of its own."""
import base64, os, sys, threading, time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from proof_world import H, World, wait  # noqa: E402
from rfblur.core.radios import BandWarning  # noqa: E402

BOSS_PW = "a long boss password"
PCM = base64.b64encode(b"\x00\x01" * 400).decode()
EXTRAS = ["ptt_check", "ptt_begin", "ptt_audio", "ptt_end"]


class FakeVoice:
    """A push-to-talk radio that keys nothing: it keeps what it was told."""

    def __init__(self):
        self.about = {"protocol": "meshtastic", "capabilities": ["channels"], "extras": EXTRAS}
        self.status, self.facts, self.calls = {"state": "connected"}, {}, []

    async def call(self, method, timeout=None, **kw):
        self.calls.append(method)
        if method == "channels":
            return [{"index": 0, "used": True, "name": "Team", "title": "Team", "private": True, "fp": "k0"}, {"index": 1, "used": True, "name": "Open", "title": "Open", "private": False, "fp": "k1"}]
        if method == "ptt_begin":
            return {"session": "s%d" % len(self.calls)}
        return {}

    def keyed(self):
        return self.calls.count("ptt_begin")


@pytest.fixture(params=["inside", "own process"])
def box(request, tmp_path):
    w = World(tmp_path, request.param, "voice-bridge-demo", grants=[])
    w.ids = [r["id"] for r in (w.c.post("/api/radios", json={"protocol": "demo", "conn": "v%d" % i, "options": {"period": 3600}}, headers=H).json() for i in range(2))]
    w.fake = {rid: FakeVoice() for rid in w.ids}
    host = w.app.state.host
    real = host.get
    host.get = lambda rid: w.fake.get(rid) or real(rid)
    w.radios, w.hub = w.app.state.radios, w.app.state.hub
    w.radios.licensed = lambda rid: True
    assert w.c.post(w.url("pair"), json={"a": w.ids[0], "b": w.ids[1]}, headers=w.h("sam")).status_code == 200
    assert w.c.post("/api/accounts", json={"name": "boss", "role": "admin", "password": BOSS_PW}, headers=H).status_code == 200
    w.boss = TestClient(w.app, base_url="https://box.local")                     # an administrator signed in on the page: a standing rule asks for their password again
    assert w.boss.post("/api/login", json={"name": "boss", "password": BOSS_PW}).status_code == 200
    w.rule = lambda on=True, accept=True, password=BOSS_PW, **more: w.boss.put("/api/talk-rules", json=dict({"plugin": "voice-bridge-demo", "radio": w.ids[1], "on": on, "accept_warning": accept, "password": password}, **more))
    yield w
    w.close()


def hear(w, i=0):
    w.c.portal.call(lambda: w.hub.publish(w.ids[i], "ptt", {"pcm": PCM, "channel": 0, "from": "!a"}))


def state(w):
    return w.c.get(w.url("state"), headers=w.h("vw")).json()


def talk(w, who="op", i=1, **kw):
    return w.c.post(w.url("talk"), json=dict({"radio": w.ids[i]}, **kw), headers=w.h(who))


def test_sound_is_not_passed_on_by_itself_until_an_administrator_sets_a_standing_rule_after_the_warning(box):
    hear(box)
    wait(lambda: state(box)["refused"] == 1)
    assert "standing rule" in state(box)["last_refusal"] and box.fake[box.ids[1]].keyed() == 0
    assert box.rule(accept=False).status_code == 409 and box.fake[box.ids[1]].keyed() == 0         # the warning has to be accepted
    assert box.c.put("/api/talk-rules", json={"plugin": "voice-bridge-demo", "radio": box.ids[1], "on": True, "accept_warning": True}, headers=box.h("op")).status_code == 403
    assert box.c.put("/api/talk-rules", json={"plugin": "voice-bridge-demo", "radio": box.ids[1], "on": True, "accept_warning": True, "password": BOSS_PW}, headers=H).status_code == 403     # a program token cannot give the password
    assert box.rule(password="not the password").status_code == 403 and box.rule(password="").status_code == 403           # no password, or a wrong one: no rule
    assert box.c.get("/api/talk-rules", headers=H).json()["rules"] == [] and box.fake[box.ids[1]].keyed() == 0
    assert box.rule().status_code == 200
    assert box.c.get("/api/talk-rules", headers=H).json()["rules"][0]["radio"] == box.ids[1]
    assert box.app.state.store.record.list(what="talk_rule.set", book="plugin")
    hear(box)
    wait(lambda: state(box)["passed"] == 1)
    assert box.fake[box.ids[1]].keyed() == 1 and box.fake[box.ids[0]].keyed() == 0                  # one way: what came on one radio was said on the other
    assert box.rule(on=False).status_code == 200
    hear(box)
    wait(lambda: state(box)["refused"] == 2)
    assert box.fake[box.ids[1]].keyed() == 1


def test_a_person_who_presses_talk_transmits_once_and_someone_who_cannot_send_does_not(box):
    assert talk(box).status_code == 200 and box.fake[box.ids[1]].keyed() == 1
    r = talk(box, "vw")
    assert r.status_code in (401, 403) and box.fake[box.ids[1]].keyed() == 1


def test_the_gates_still_apply_to_a_person_and_to_a_rule(box, monkeypatch):
    box.rule()
    box.app.state.radios.is_dark = lambda: True                                                      # dark: nothing, by rule or by person
    hear(box)
    wait(lambda: state(box)["refused"] == 1)
    assert "dark" in state(box)["last_refusal"].lower() and talk(box).status_code == 409 and box.fake[box.ids[1]].keyed() == 0
    box.app.state.radios.is_dark = lambda: False
    box.c.post(box.url("pair"), json={"a": box.ids[0], "b": box.ids[1], "channel": 1}, headers=box.h("sam"))      # an open channel is never keyed
    hear(box)
    wait(lambda: state(box)["refused"] == 2)
    assert "open channel" in state(box)["last_refusal"] and talk(box).status_code == 409 and box.fake[box.ids[1]].keyed() == 0
    box.c.post(box.url("pair"), json={"a": box.ids[0], "b": box.ids[1], "channel": 0}, headers=box.h("sam"))
    # the band warning: a person is asked first and goes ahead with band_ok; a rule's transmission is judged afterwards and is not held up
    seen = []

    def gate(radio_id, facts, person, automatic, emergency, waived, logged, plugin):
        seen.append((person, automatic, waived))
        if person and not waived:
            raise BandWarning({"problems": [{"text": "Outside your license class."}]})
    box.app.state.radios.band_gate = gate
    for f in box.fake.values():
        f.facts = {"tx_hz": 146520000}
    r = talk(box)
    assert r.status_code == 409 and "outside your license" in r.json()["detail"] and box.fake[box.ids[1]].keyed() == 0
    assert talk(box, band_ok=True).status_code == 409 and box.fake[box.ids[1]].keyed() == 0         # the plugin saying so is not enough
    assert box.c.post("/api/talk-ack", json={"plugin": "voice-bridge-demo", "radio": box.ids[1]}, headers=box.h("op")).status_code == 200      # the person answers, through rfblur
    assert talk(box, band_ok=True).status_code == 200 and box.fake[box.ids[1]].keyed() == 1
    assert talk(box, band_ok=True).status_code == 409                                                 # the answer was for one go
    hear(box)
    wait(lambda: state(box)["passed"] == 1)
    time.sleep(0.2)
    assert ("op", False, False) in seen and ("op", False, True) in seen and (None, True, False) in seen


def test_one_talker_at_a_time_and_the_open_transmission_is_on_the_banner(box):
    done = []
    t = threading.Thread(target=lambda: done.append(talk(box, hold_s=1.5)))
    t.start()
    try:
        wait(lambda: box.c.get("/api/talking", headers=box.h("vw")).json()["talking"])
        row = box.c.get("/api/talking", headers=box.h("vw")).json()["talking"][0]               # every signed-in person sees it, a viewer too
        assert row["plugin"] == "voice-bridge-demo" and row["radio"] == box.ids[1] and row["by_kind"] == "person" and isinstance(row["by_id"], int) and "by" not in row
        assert box.app.state.phost.providers["talks"].floor.take(box.ids[1], "bridge:7") is False       # a voice bridge of rfblur waits its turn too
    finally:
        t.join(10)
    assert done[0].status_code == 200 and box.c.get("/api/talking", headers=box.h("vw")).json()["talking"] == []


def test_a_removed_plugin_takes_its_standing_rules_with_it(box):
    box.rule()
    assert box.app.state.phost.removal_hooks
    for cb in list(box.app.state.phost.removal_hooks):
        cb("voice-bridge-demo")
    assert box.c.get("/api/talk-rules", headers=H).json()["rules"] == []


def test_rules_have_an_end_a_length_and_a_channel_and_only_a_real_true_sets_one(box):
    assert box.rule(on="false").status_code == 409                                                           # a string is not false
    assert box.c.get("/api/talk-rules", headers=H).json()["rules"] == []
    assert box.rule(until=time.time() + 600, max_s=2, channel=0).status_code == 200
    r = box.c.get("/api/talk-rules", headers=H).json()["rules"][0]
    assert r["max_s"] == 2 and r["channel"] == 0 and r["by_name"] == "boss" and isinstance(r["by"], int)


@pytest.mark.parametrize("how", ["dark", "silence", "removed"])
def test_dark_silence_and_the_removal_of_the_plugin_end_a_transmission_in_progress(box, how):
    box.rule()
    done = []
    t = threading.Thread(target=lambda: done.append(talk(box, hold_s=3)))
    t.start()
    try:
        wait(lambda: box.c.get("/api/talking", headers=box.h("vw")).json()["talking"])
        if how == "removed":
            box.c.portal.call(lambda: box.app.state.phost.plugin_removed("voice-bridge-demo"))
        else:
            assert box.c.post("/api/dark", json={"on": True, "level": how}, headers=H).status_code == 200
        wait(lambda: box.c.get("/api/talking", headers=box.h("vw")).json()["talking"] == [], 5)
    finally:
        t.join(15)
    assert box.c.get("/api/talk-rules", headers=H).json()["rules"] == [] or how != "removed"
