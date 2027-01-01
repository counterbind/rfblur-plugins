"""The approval demo through rfblur's "ask a person" hook, in both ways a plugin can run (inside rfblur, and in its own process): the question waits for
the asked person, only that person's click on rfblur's own page answers it, and the plugin acts only on "answered"."""
import signal, threading, time

import pytest
from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config

H = {"Authorization": "Bearer tok"}
PW = "a long password 1234"


@pytest.fixture(autouse=True)
def never_hangs():
    def late(sig, frame):
        raise AssertionError("the test waited more than 90 s")
    old = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, 90)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, old)


@pytest.fixture(params=["inside", "own process"])
def world(request, tmp_path):
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        w = type("W", (), {})()
        w.c, w.app, w.cookie = c, app, {}
        for name, role in (("alice", "operator"), ("bob", "operator"), ("carol", "admin")):
            assert c.post("/api/accounts", json={"name": name, "role": role, "password": PW}, headers=H).status_code == 200
            w.cookie[name] = {"Cookie": "cb_session=" + app.state.auth.login(name, PW), "Origin": "http://testserver"}
        app.state.phost.entries["approve-demo"].trust = "official" if request.param == "inside" else "unchecked"
        r = c.put("/api/plugins/v2/approve-demo", json={"enabled": True, "optional": []}, headers=H)
        assert r.status_code == 200 and r.json()["enabled"], r.text
        if request.param == "own process":
            end = time.time() + 30
            while time.time() < end:
                p = app.state.plugin_procs.procs.get("approve-demo")
                if p and p.ready.is_set():
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("the plugin did not start")
        yield w


def post(w, who, path, body, status=200):
    r = w.c.post("/api/approve-demo/" + path, json=body, headers=w.cookie[who])
    assert r.status_code == status, r.text
    return r.json()


def open_of(w, who):
    rows = w.c.get("/api/asks", headers=w.cookie[who]).json()["asks"]
    return [r for r in rows if r["state"] == "open"]


def settle(fn, secs=10):
    end = time.time() + secs
    while time.time() < end:
        got = fn()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError("it did not happen in time")


def click(w, who, q, choice, **extra):
    return w.c.post("/api/asks/%s/answer" % q["id"], json=dict({"nonce": q["nonce"], "choice": choice}, **extra), headers=w.cookie[who])


def result(w, qid):
    return post_get(w, "result/" + qid)


def post_get(w, path):
    r = w.c.get("/api/approve-demo/" + path, headers=w.cookie["alice"])
    assert r.status_code == 200, r.text
    return r.json()


def test_the_plugin_acts_only_after_the_person_clicks_the_answer(world):
    qid = post(world, "alice", "ask", {"what": "Tidy up the old notes"})["id"]
    q = settle(lambda: open_of(world, "alice"))[0]
    assert q["id"] == qid and q["plugin"] == "approve-demo" and q["plugin_name"] == "Approval demo" and q["core"] is False
    assert q["choices"] == ["Do it"] and "Tidy up the old notes" in q["question"] and q["nonce"]
    assert open_of(world, "bob") == [] and open_of(world, "carol") == []              # nobody else is shown it
    assert result(world, qid)["acted"] is None
    r = click(world, "alice", q, "c0")
    assert r.status_code == 200 and r.json()["state"] == "answered" and r.json()["by"] == "alice"
    got = settle(lambda: result(world, qid)["acted"] is not None and result(world, qid))
    assert got["acted"] is True and got["result"]["by"]["name"] == "alice" and got["result"]["label"] == "Do it"


def test_a_refusal_means_the_plugin_does_nothing(world):
    qid = post(world, "alice", "ask", {"what": "x"})["id"]
    q = settle(lambda: open_of(world, "alice"))[0]
    assert click(world, "alice", q, None).status_code == 200
    got = settle(lambda: result(world, qid)["acted"] is False and result(world, qid))
    assert got["result"]["state"] == "refused" and got["result"]["choice"] is None


def test_another_person_cannot_answer_even_with_the_nonce(world):
    qid = post(world, "alice", "ask", {"what": "x"})["id"]
    q = settle(lambda: open_of(world, "alice"))[0]
    assert click(world, "bob", q, "c0").status_code == 403
    assert click(world, "carol", q, "c0").status_code == 403                             # not even an administrator, for a question put to alice
    assert click(world, "alice", dict(q, nonce="0" * 32), "c0").status_code in (400, 403)
    assert result(world, qid)["acted"] is None
    assert click(world, "alice", q, "c0").status_code == 200


def test_a_question_to_administrators_is_shown_to_them_and_answered_once(world):
    qid = post(world, "alice", "ask-admin", {"what": "tidy up"})["id"]
    q = settle(lambda: open_of(world, "carol"))[0]
    assert open_of(world, "alice") == []
    assert click(world, "carol", q, "c0").status_code == 200
    assert click(world, "carol", q, "c0").status_code == 409                             # a replay
    got = settle(lambda: result(world, qid)["acted"] is not None and result(world, qid))
    assert got["acted"] is True and got["result"]["by"]["name"] == "carol"


def test_the_plugins_own_page_cannot_answer(world):
    post(world, "alice", "ask", {"what": "x"})
    q = settle(lambda: open_of(world, "alice"))[0]
    for hdr in ({"X-Rfblur-Frame": "approve-demo", "X-Rfblur-Gesture": "1"}, {"X-Rfblur-Frame": "approve-demo"}, {"X-Rfblur-Card": "1"}):
        r = world.c.post("/api/asks/%s/answer" % q["id"], json={"nonce": q["nonce"], "choice": "c0"}, headers=dict(world.cookie["alice"], **hdr))
        assert r.status_code == 403
    r = world.c.post("/api/asks/%s/answer" % q["id"], json={"nonce": q["nonce"], "choice": "c0"}, headers=H)       # the program token is nobody
    assert r.status_code == 403
    assert open_of(world, "alice")


def test_a_question_that_runs_out_of_time_is_a_refusal(world):
    qid = post(world, "alice", "ask", {"what": "x", "timeout": 15})["id"]
    q = settle(lambda: open_of(world, "alice"))[0]
    world.app.state.asks.clock = lambda: time.time() + 3600                          # the clock passes the end of the question
    got = settle(lambda: result(world, qid)["acted"] is False and result(world, qid), 25)
    assert got["result"]["state"] == "expired"
    assert click(world, "alice", q, "c0").status_code == 409


def test_turning_the_plugins_questions_off_refuses_them_at_once(world):
    assert world.c.post("/api/asks/off", json={"plugin": "approve-demo", "off": True}, headers=world.cookie["alice"]).status_code == 200
    qid = post(world, "alice", "ask", {"what": "x"})["id"]
    got = settle(lambda: result(world, qid)["acted"] is False and result(world, qid))
    assert got["result"]["state"] == "refused" and open_of(world, "alice") == []
    assert world.c.post("/api/asks/off", json={"plugin": "approve-demo", "off": False}, headers=world.cookie["alice"]).status_code == 200
    post(world, "alice", "ask", {"what": "y"})
    assert settle(lambda: open_of(world, "alice"))


def test_too_many_open_questions_are_refused_plainly(world):
    for i in range(3):
        post(world, "alice", "ask", {"what": "n%d" % i})
    r = post(world, "alice", "ask", {"what": "one more"}, status=400)
    assert "already has 3 questions open" in r["detail"]


def test_one_use_of_a_key_while_the_person_is_away_needs_their_confirmation(world):
    alice = world.app.state.store._one("SELECT id FROM accounts WHERE name='alice'")["id"]
    out = {}
    t = threading.Thread(target=lambda: out.update(post(world, "bob", "away", {"person_id": alice, "text": "hi", "wait": 40})))
    # nothing was confirmed: signing without asking is refused, and the person has no key yet: nothing to confirm
    t.start(); t.join(30)
    assert out["refused"] == "NotAllowedUnattended"
    # make the key (alice uses the plugin once: its first signing)
    world.app.state.asks.sweep()
    out.clear()
    # a key now exists for alice
    k = world.app.state.phost.keystore
    k.ensure("approve-demo", k.decl("approve-demo", "note"), str(alice), "alice")
    t = threading.Thread(target=lambda: out.update(post(world, "bob", "away", {"person_id": alice, "text": "hi", "wait": 40})))
    t.start()
    q = settle(lambda: open_of(world, "alice"))[0]
    assert q["core"] is True and q["proof"] is True and q["owner"] == "approve-demo" and q["words"]["args"]["plugin"] == "Approval demo"
    assert click(world, "alice", q, "c0", password="wrong").status_code == 403                # the password is asked again
    assert open_of(world, "alice")
    assert click(world, "alice", q, "c0", password=PW).status_code == 200
    t.join(30)
    assert out.get("answer") == "answered" and len(out["signature"]) == 128, out
    # the one use was spent: signing again without asking is refused
    blind = post(world, "bob", "away", {"person_id": alice, "text": "again", "confirm": False})
    assert blind["refused"] == "NotAllowedUnattended" and "signature" not in blind
    # a second signing asks again, and a refusal means nothing is signed
    out2 = {}
    t2 = threading.Thread(target=lambda: out2.update(post(world, "bob", "away", {"person_id": alice, "text": "again", "wait": 40})))
    t2.start()
    q2 = settle(lambda: open_of(world, "alice"))[0]
    assert q2["id"] != q["id"]
    assert click(world, "alice", q2, None).status_code == 200
    t2.join(30)
    assert out2["answer"] == "refused" and "signature" not in out2
