"""The signing demo through rfblur's key store, in both ways a plugin can run (inside rfblur, and in its own process): it signs as the person using
it, is refused for another person and for a job that runs while nobody is there, and the tick on the person's Keys page changes only the latter."""
import hashlib, json, signal, time

import pytest
from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config
from rfblur.plugin_host import keycrypto as KC

H = {"Authorization": "Bearer tok"}
PW = "a long password 1234"


@pytest.fixture(autouse=True)
def never_hangs():
    def late(sig, frame):
        raise AssertionError("the test waited more than 60 s")
    old = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, 60)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, old)


@pytest.fixture(params=["inside", "own process"])
def world(request, tmp_path):
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        w = type("W", (), {})()
        w.c, w.app, w.cookie = c, app, {}
        for name in ("alice", "bob"):
            assert c.post("/api/accounts", json={"name": name, "role": "operator", "password": PW}, headers=H).status_code == 200
            w.cookie[name] = {"Cookie": "cb_session=" + app.state.auth.login(name, PW), "Origin": "http://testserver"}
        app.state.phost.entries["sign-demo"].trust = "official" if request.param == "inside" else "unchecked"
        r = c.put("/api/plugins/v2/sign-demo", json={"enabled": True, "optional": []}, headers=H)
        assert r.status_code == 200 and r.json()["enabled"], r.text
        if request.param == "own process":
            end = time.time() + 30
            while time.time() < end:
                p = app.state.plugin_procs.procs.get("sign-demo")
                if p and p.ready.is_set():
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("the plugin did not start")
        yield w


def post(w, who, path, body):
    r = w.c.post("/api/sign-demo/" + path, json=body, headers=w.cookie[who])
    assert r.status_code == 200, r.text
    return r.json()


def kid(w, who, key):
    page = w.c.get("/api/keys", headers=w.cookie[who]).json()["keys"]
    return [k for g in page if g["plugin"] == "sign-demo" and g["name"] == key for k in g["keys"] if k["default"]][0]["kid"]


def pid(w, name):
    return w.app.state.store._one("SELECT id FROM accounts WHERE name=?", (name,))["id"]


def tick(w, who, key, on=True, password=PW):
    return w.c.put("/api/keys/sign-demo/%s/%s/unattended" % (key, kid(w, who, key)), json={"on": on, "password": password}, headers=w.cookie[who])


def test_it_signs_as_the_person_and_each_person_has_their_own_keys(world):
    a, b = post(world, "alice", "note", {"text": "hello"}), post(world, "bob", "note", {"text": "hello"})
    for r in (a, b):
        assert r["ok"] and r["ed25519"]["valid"] and r["schnorr"]["valid"]
    assert a["ed25519"]["public"] != b["ed25519"]["public"] and a["schnorr"]["public"] != b["schnorr"]["public"]
    assert KC.verify("ed25519", bytes.fromhex(a["ed25519"]["public"]), b"sign-demo/note/v1\nhello", bytes.fromhex(a["ed25519"]["signature"]))
    assert KC.verify("secp256k1-schnorr", bytes.fromhex(a["schnorr"]["public"]), hashlib.sha256(b"sign-demo/post/v1\nhello").digest(), bytes.fromhex(a["schnorr"]["signature"]))
    assert not KC.verify("ed25519", bytes.fromhex(a["ed25519"]["public"]), b"sign-demo/note/v1\nhello!", bytes.fromhex(a["ed25519"]["signature"]))
    assert post(world, "alice", "note", {"text": "hello"})["ed25519"]["signature"] == a["ed25519"]["signature"]       # the same key again


def test_another_person_is_refused(world):
    post(world, "alice", "note", {"text": "x"})
    r = post(world, "bob", "note-for", {"text": "forged", "person_id": pid(world, "alice")})
    assert r["ok"] is False and r["refused"] == "NotActing" and "ed25519" not in r


def test_a_job_with_nobody_acting_is_refused_until_the_person_ticks_and_again_after(world):
    post(world, "alice", "note", {"text": "x"})
    r = post(world, "bob", "job", {"text": "later", "person_id": pid(world, "alice")})
    assert r["ok"] is False and r["refused"] == "NotAllowedUnattended"
    assert tick(world, "alice", "note", password="wrong").status_code == 403          # the person's own password is asked: a page of a plugin cannot do it
    assert tick(world, "alice", "note").status_code == 200
    r = post(world, "bob", "job", {"text": "later", "person_id": pid(world, "alice")})
    assert r["ok"] is False and r["refused"] == "NotAllowedUnattended"                # per key: the second key is not ticked yet
    assert tick(world, "alice", "post").status_code == 200
    r = post(world, "bob", "job", {"text": "later", "person_id": pid(world, "alice")})
    assert r["ok"] and r["ed25519"]["valid"] and r["schnorr"]["valid"]
    assert post(world, "alice", "note", {"text": "later"})["ed25519"]["signature"] == r["ed25519"]["signature"]       # the same key signed
    assert post(world, "bob", "job", {"text": "later", "person_id": pid(world, "bob")})["refused"] == "NotAllowedUnattended"          # bob did not tick anything
    assert world.c.put("/api/keys/sign-demo/note/%s/unattended" % kid(world, "alice", "note"), json={"on": False}, headers=world.cookie["alice"]).status_code == 200      # switching off needs no password
    assert post(world, "bob", "job", {"text": "later", "person_id": pid(world, "alice")})["refused"] == "NotAllowedUnattended"


def test_the_page_never_shows_a_secret_and_a_plugin_cannot_reach_the_routes(world):
    a = post(world, "alice", "note", {"text": "x"})
    page = world.c.get("/api/keys", headers=world.cookie["alice"]).json()
    mine = {k["name"]: k["keys"][0] for k in page["keys"] if k["plugin"] == "sign-demo"}
    assert mine["note"]["public"] == a["ed25519"]["public"] and mine["post"]["public_text"].startswith("npub1")
    text = json.dumps(page)
    assert not any(k in text for k in ("secret", "private", "seed"))
    row = world.app.state.store._one("SELECT * FROM plugin_keys WHERE plugin='sign-demo' AND name='note'")
    assert row["secret"].startswith("enc:") and json.loads(world.app.state.vault.open(row["secret"]))["k"] not in json.dumps(page) + a["ed25519"]["signature"]
    # the program token (what a plugin or a script holds) is not a person: no keys, no import
    assert world.c.get("/api/keys", headers=H).status_code == 403
    assert world.c.post("/api/keys/sign-demo/note/import", json={"secret": "11" * 32, "password": PW}, headers=H).status_code == 403


# ---- a call from the plugin's own page (the bridge marks it; the person signs only when the page saw a gesture)
FRAME = {"X-Rfblur-Frame": "sign-demo"}


def framed(w, who, gesture, text="x", other=None):
    h = dict(w.cookie[who], **FRAME, **{"X-Rfblur-Gesture": "1" if gesture else "0"})
    if other is not None:
        h["X-Rfblur-Frame"] = other
    r = w.c.post("/api/sign-demo/note", json={"text": text}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_call_from_the_plugins_own_page_signs_only_with_a_gesture(world):
    ok = framed(world, "alice", True)
    assert ok["ok"] and ok["ed25519"]["valid"]
    no = framed(world, "alice", False)
    assert no["ok"] is False and no["refused"] == "NotActing" and "did not come with that" in no["why"]
    assert framed(world, "alice", True, other="some-other-plugin")["refused"] == "NotActing"      # a frame that names another plugin gets nothing
    assert post(world, "alice", "note", {"text": "x"})["ok"]                                       # the page's own call, with neither header: as before
    bare = dict(world.cookie["alice"], **{"X-Rfblur-Gesture": "1"})                                # a gesture header alone is not a frame's: the page's own
    assert world.c.post("/api/sign-demo/note", json={"text": "x"}, headers=bare).json()["ok"]


def test_a_read_from_the_page_without_a_gesture_still_lists_the_persons_keys(world):
    post(world, "alice", "note", {"text": "x"})
    r = world.c.get("/api/sign-demo/keys", headers=dict(world.cookie["alice"], **FRAME, **{"X-Rfblur-Gesture": "0"}))
    assert r.status_code == 200 and {k["name"]: k for k in r.json()}["note"]["keys"][0]["public"]
