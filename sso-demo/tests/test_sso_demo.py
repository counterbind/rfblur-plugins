"""The single sign-on demo through rfblur's own sign-in screen and routes, in both ways a plugin can run (inside rfblur, and in its own process), against a
stand-in sign-in service that is started on 127.0.0.1 in the test (nothing leaves this machine): the choice on the screen, linking, signing in with the
hand-off, the second step, unlinking, codes off, renaming, removing an account, dark, and the plugin going away."""
import base64, hashlib, hmac, json, signal, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config
from rfblur.core import otp

H = {"Authorization": "Bearer tok"}
PW = "a long password 1234"
SECRET = "shared-secret-for-the-stand-in"
RETURN = "http://testserver/api/login/via/sso-demo/sso/return"


class StandIn:
    """A sign-in service of its own: /authorize signs an assertion for whoever the test says (`as`) and sends the browser back."""

    def __init__(self):
        me = self
        self.hits = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                u = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                me.hits.append(q)
                mode = q.get("mode", "good")
                a = {"sub": q.get("as", "ann@example.org"), "iss": me.url, "aud": q.get("client"), "nonce": q.get("state") if mode != "other_state" else "x" * 20,
                     "exp": time.time() + (600 if mode != "expired" else -5)}
                if mode == "other_aud":
                    a["aud"] = "another-plugin"
                blob = base64.urlsafe_b64encode(json.dumps(a).encode()).decode().rstrip("=")
                sig = hmac.new(SECRET.encode(), blob.encode(), hashlib.sha256).hexdigest() if mode != "bad_sig" else "0" * 64
                self.send_response(302)
                self.send_header("Location", q["return_to"] + "?" + urlencode({"state": q["state"], "assertion": blob, "sig": sig}))
                self.end_headers()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.t.start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.t.join(5)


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
    idp = StandIn()
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app, follow_redirects=False) as c:
        w = type("W", (), {})()
        w.c, w.app, w.idp, w.si = c, app, idp, app.state.auth.signin
        for name in ("alice", "bob"):
            assert c.post("/api/accounts", json={"name": name, "role": "operator", "password": PW}, headers=H).status_code == 200
        app.state.phost.entries["sso-demo"].trust = "official" if request.param == "inside" else "unchecked"
        w.options = lambda **kw: c.put("/api/plugins/v2/sso-demo/options", json=dict({"idp_name": "Example single sign-on", "idp_url": idp.url, "return_url": RETURN,
                                                                                    "idp_secret": SECRET, "idp_local": False}, **kw), headers=H)
        assert w.options().status_code == 200
        r = c.put("/api/plugins/v2/sso-demo", json={"enabled": True, "optional": []}, headers=H)
        assert r.status_code == 200 and r.json()["enabled"], r.text
        if request.param == "own process":
            end = time.time() + 30
            while time.time() < end:
                p = app.state.plugin_procs.procs.get("sso-demo")
                if p and p.ready.is_set():
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("the plugin did not start")
            end = time.time() + 10
            while time.time() < end and not c.get("/api/login/providers").json()["providers"]:
                time.sleep(0.05)
        yield w
    idp.close()


def restart(w, enabled=True):
    """Turn the plugin off and on again (an own-process plugin starts a new process and registers again); waits until it is ready."""
    old = w.app.state.plugin_procs.procs.get("sso-demo")
    w.c.put("/api/plugins/v2/sso-demo", json={"enabled": False, "optional": []}, headers=H)
    if enabled:
        w.c.put("/api/plugins/v2/sso-demo", json={"enabled": True, "optional": []}, headers=H)
        if old is not None:
            end = time.time() + 30
            while time.time() < end:
                p = w.app.state.plugin_procs.procs.get("sso-demo")
                if p is not None and p is not old and p.ready.is_set():
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("the plugin did not start again")
            time.sleep(0.3)


def acc_id(w, name):
    return w.app.state.store._one("SELECT id FROM accounts WHERE name=?", (name,))["id"]


def session(w, name):
    acc = w.app.state.store._one("SELECT * FROM accounts WHERE name=?", (name,))
    return {"Cookie": "cb_session=" + w.app.state.auth.session_for(acc), "Origin": "http://testserver"}


def path_of(url):
    u = urlsplit(url)
    return u.path + ("?" + u.query if u.query else "")


def via(w, **extra):
    """What a browser does when the person chooses the outside service: start, the service answers, the return. -> the answer of the return."""
    w.c.cookies.clear()
    s = w.c.get("/api/login/via/sso-demo/sso/start")
    assert s.status_code == 303, s.text
    loc = s.headers["location"]
    assert loc.startswith(w.idp.url + "/authorize?"), loc
    back = w.idp_get(loc + "&" + urlencode(extra))
    return w.c.get(path_of(back))


def link(w, name, sub, answer=None, **extra):
    """The signed-in person links an outside account: password again (and a code when they have codes), then the same trip."""
    r = w.c.post("/api/account/outside/sso-demo/sso/link", json=dict({"password": PW}, **({"answer": answer} if answer else {})), headers=session(w, name))
    assert r.status_code == 200, r.text
    jar = dict(w.c.cookies)
    assert "cb_via" in jar
    back = w.idp_get(r.json()["url"] + "&" + urlencode(dict(extra, **{"as": sub})))
    return w.c.get(path_of(back))


def _idp_get(w, url):
    import urllib.request

    class No(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    op = urllib.request.build_opener(No)
    try:
        op.open(url, timeout=5)
    except urllib.error.HTTPError as e:
        assert e.code == 302
        return e.headers["Location"]
    raise AssertionError("the stand-in did not redirect")


@pytest.fixture(autouse=True)
def idp_get(world):
    world.idp_get = lambda url: _idp_get(world, url)


def sign_in(w, r):
    """The page's part: a return that went well sends /?signin=1 with the hand-off in this browser's own cookie; the page asks /api/login to use it."""
    assert r.status_code == 303, r.text
    loc = r.headers["location"]
    assert loc == "/?signin=1", loc                                          # nothing secret in the address
    code = w.c.cookies.get("cb_hand")
    assert code
    return code, w.c.post("/api/login", json={"handoff": 1})


def refusal(r):
    assert r.status_code == 303 and r.headers["location"].startswith("/?signin_error="), (r.status_code, r.headers.get("location"))
    return parse_qs(urlsplit(r.headers["location"]).query)["signin_error"][0]


def linked(r):
    return r.status_code == 303 and r.headers["location"] == "/?signin_note=linked"


def test_the_screen_offers_it_and_a_person_with_no_link_gets_a_plain_refusal(world):
    world.c.cookies.clear()
    got = world.c.get("/api/login/providers").json()["providers"]
    assert got == [{"plugin": "sso-demo", "id": "sso", "label": "Example single sign-on", "about": "Sign in with an account at the outside service you linked to your account here.",
                    "available": True, "reason": None}]
    assert refusal(via(world, **{"as": "ann@example.org"})) == "unlinked"
    assert world.c.get("/api/me").status_code == 401                         # nothing signed in
    # the name this plugin shows is the subject here: a subject that is the NAME of a real account is still nobody until that account links it
    assert refusal(via(world, **{"as": "alice"})) == "unlinked" and refusal(via(world, **{"as": "bob"})) == "unlinked"
    assert world.c.get("/api/me").status_code == 401


def test_link_sign_in_and_unlink(world):
    r = link(world, "alice", "ann@example.org")
    assert linked(r)
    mine = world.c.get("/api/account/outside", headers=session(world, "alice")).json()
    assert [(l["name"], l["provider"]) for l in mine["links"]] == [("ann@example.org", "sso-demo/sso")]
    assert world.c.get("/api/account/codes", headers=session(world, "alice")).json()["methods"] == []      # a link is not a sign-in code
    assert world.si.has(acc_id(world, "alice")) is False                                                      # and asks for no second step
    code, r = sign_in(world, via(world, **{"as": "ann@example.org"}))
    assert r.status_code == 200 and r.json()["name"] == "alice" and r.json()["kind"] == "password"
    assert world.c.get("/api/me").json()["name"] == "alice"
    world.c.cookies.clear()
    world.c.cookies.set("cb_hand", code, path="/api/login")
    assert world.c.post("/api/login", json={"handoff": 1}).status_code == 401                              # a code is used once
    # bob cannot take alice's outside account, and another outside person is not alice
    assert refusal(link(world, "bob", "ann@example.org")) == "linked_elsewhere"
    assert refusal(via(world, **{"as": "someone@example.org"})) == "unlinked"
    # unlinking takes the password; then the outside account no longer signs in
    link_id = mine["links"][0]["id"]
    assert world.c.post("/api/account/codes/remove", json={"password": "wrong", "id": link_id}, headers=session(world, "alice")).status_code == 403
    assert world.c.post("/api/account/codes/remove", json={"password": PW, "id": link_id}, headers=session(world, "alice")).status_code == 200
    assert world.c.get("/api/account/outside", headers=session(world, "alice")).json()["links"] == []
    assert refusal(via(world, **{"as": "ann@example.org"})) == "unlinked"
    assert world.c.post("/api/account/codes/remove", json={"password": PW, "id": link_id}, headers=session(world, "alice")).status_code == 400      # gone already


def test_the_return_must_be_the_one_this_browser_started(world):
    link(world, "alice", "ann@example.org")
    world.c.cookies.clear()
    loc = world.c.get("/api/login/via/sso-demo/sso/start").headers["location"]
    back = path_of(world.idp_get(loc + "&as=ann%40example.org"))
    # another browser (no cookie), a changed state, and a second use all fail
    world.c.cookies.clear()
    assert "expired" == refusal(world.c.get(back))
    world.c.get("/api/login/via/sso-demo/sso/start")
    assert "expired" == refusal(world.c.get(back))              # this browser started another one
    world.c.cookies.clear()
    loc = world.c.get("/api/login/via/sso-demo/sso/start").headers["location"]
    back = path_of(world.idp_get(loc + "&as=ann%40example.org"))
    assert world.c.get(back).status_code == 303
    assert "expired" == refusal(world.c.get(back))              # used once
    # a return with no state at all
    assert "expired" == refusal(world.c.get("/api/login/via/sso-demo/sso/return"))


@pytest.mark.parametrize("mode", ["bad_sig", "other_state", "expired", "other_aud"])
def test_a_forged_or_stale_answer_signs_nobody_in(world, mode):
    link(world, "alice", "ann@example.org")
    r = via(world, **{"as": "ann@example.org", "mode": mode})
    assert r.headers["location"].startswith("/?signin_error=") and "signin=" not in r.headers["location"]
    world.c.cookies.clear()
    assert world.c.get("/api/me").status_code == 401


def test_the_handoff_is_in_the_cookie_of_the_browser_that_came_back_and_good_for_a_minute(world):
    link(world, "alice", "ann@example.org")
    r = via(world, **{"as": "ann@example.org"})
    code = world.c.cookies.get("cb_hand")
    assert r.headers["location"] == "/?signin=1" and code not in r.headers["location"]       # never in an address, a history or a log
    # login CSRF: the attacker's code put in someone else's browser (no cookie of theirs) signs nobody in, whatever the body says
    world.c.cookies.clear()
    assert world.c.post("/api/login", json={"handoff": code}).status_code == 401
    assert world.c.post("/api/login", json={"handoff": 1}).status_code == 401
    other = world.c.post("/api/login", json={"name": "bob", "password": PW})
    assert other.status_code == 200 and other.json()["name"] == "bob"                         # and the code, used by no one, is still bound to its own browser
    world.c.cookies.clear()
    world.c.cookies.set("cb_hand", code, path="/api/login")
    assert world.c.post("/api/login", json={"handoff": 1}).json()["name"] == "alice"           # the right browser can use it, once
    r = via(world, **{"as": "ann@example.org"})
    t = time.time()
    world.si.outside.clock = lambda: t + 61
    assert world.c.post("/api/login", json={"handoff": 1}).status_code == 401                 # a minute is over
    world.si.outside.clock = time.time


def test_a_disabled_account_and_a_wrong_handoff_are_refused(world):
    link(world, "alice", "ann@example.org")
    world.app.state.store._run("UPDATE accounts SET disabled=1 WHERE name='alice'")
    r = via(world, **{"as": "ann@example.org"})
    assert refusal(r) == "unlinked"                                         # the hand-off is not made for a disabled account
    world.c.cookies.clear()
    world.c.cookies.set("cb_hand", "nonsense", path="/api/login")
    assert world.c.post("/api/login", json={"handoff": 1}).status_code == 401
    assert world.c.post("/api/login", json={"handoff": 12}).status_code == 401


def test_the_second_step_is_still_asked_for(world):
    a = world.app.state.store._one("SELECT * FROM accounts WHERE name='alice'")
    started = world.si.app_start(a, "rfblur")
    secret = otp.from_text(started["secret"].replace(" ", ""), "base32")
    base = time.time()
    world.si.clock = lambda: base
    assert world.si.confirm_code(a, started["id"], otp.totp(secret, base))
    world.si.clock = lambda: base + 30
    assert linked(link(world, "alice", "ann@example.org", answer={"code": otp.totp(secret, base + 30)}))      # a change asks for a code too
    world.si.clock = lambda: base + 60
    code, r = sign_in(world, via(world, **{"as": "ann@example.org"}))
    assert r.status_code == 200 and r.json()["step"] == "second" and "pending" in r.json()      # the outside service is the first factor only
    assert world.c.get("/api/me").status_code == 401
    assert world.c.post("/api/login/step", json={"pending": r.json()["pending"], "code": "000000"}).status_code == 401
    ok = world.c.post("/api/login/step", json={"pending": r.json()["pending"], "code": otp.totp(secret, base + 60)})
    assert ok.status_code == 200 and ok.json()["name"] == "alice"
    world.si.clock = time.time


def test_turning_codes_off_keeps_the_link_and_removing_the_account_deletes_it(world):
    link(world, "alice", "ann@example.org")
    link(world, "bob", "bob@example.org")
    bob = acc_id(world, "bob")
    world.si.turn_off(world.app.state.store._one("SELECT * FROM accounts WHERE name='alice'"), "alice", force=True)
    assert len(world.si.describe(acc_id(world, "alice"))) == 1             # codes off is about codes: the link stays
    world.si.forget_account(bob)                                            # what removing an account runs
    assert world.si.describe(bob) == [] and count(world) == 1
    assert refusal(via(world, **{"as": "bob@example.org"})) == "unlinked"
    assert linked(link(world, "alice", "ann2@example.org"))


def test_a_rename_keeps_the_link_because_it_is_kept_by_number(world):
    link(world, "alice", "ann@example.org")
    n = acc_id(world, "alice")
    world.app.state.auth.rename_account(n, "alicia", "admin")
    assert world.app.state.store._one("SELECT name FROM accounts WHERE id=?", (n,))["name"] == "alicia"
    code, r = sign_in(world, via(world, **{"as": "ann@example.org"}))
    assert r.status_code == 200 and r.json()["id"] == n and r.json()["name"] == "alicia"


def test_dark_the_screen_says_so_and_the_password_still_works(world):
    link(world, "alice", "ann@example.org")
    r = via(world, **{"as": "ann@example.org"})
    early = world.c.cookies.get("cb_hand")                                   # a hand-off made before dark
    assert world.c.post("/api/dark", json={"on": True}, headers=H).json()["on"] is True
    p = world.c.get("/api/login/providers").json()["providers"][0]
    assert p["available"] is False and "dark" in p["reason"] and "name and password" in p["reason"]
    world.c.cookies.clear()
    s = world.c.get("/api/login/via/sso-demo/sso/start")
    assert s.status_code == 303 and refusal(s) == "dark"
    world.c.cookies.set("cb_hand", early, path="/api/login")
    assert world.c.post("/api/login", json={"handoff": 1}).status_code == 401               # not honoured while dark
    assert world.c.post("/api/login", json={"name": "alice", "password": PW}).status_code == 200      # a name and password still sign in
    assert world.c.post("/api/dark", json={"on": False}, headers=H).json()["on"] is False
    assert world.c.get("/api/login/providers").json()["providers"][0]["available"] is True


def test_a_service_on_my_own_cabled_network_stays_offered_in_dark(world):
    assert world.options(idp_local=True).status_code == 200
    restart(world)                                                  # a plugin in its own process registers again with the new setting
    world.c.post("/api/dark", json={"on": True}, headers=H)
    assert world.c.get("/api/login/providers").json()["providers"][0]["available"] is True
    world.c.post("/api/dark", json={"on": False}, headers=H)


def count(w):
    return w.app.state.store._one("SELECT COUNT(*) AS n FROM outside_links")["n"]


def test_turning_the_plugin_off_takes_the_button_away_and_removing_it_deletes_the_links(world):
    link(world, "alice", "ann@example.org")
    world.c.put("/api/plugins/v2/sso-demo", json={"enabled": False, "optional": []}, headers=H)
    assert world.c.get("/api/login/providers").json()["providers"] == []
    assert refusal(world.c.get("/api/login/via/sso-demo/sso/start")) == "unavailable"
    assert refusal(world.c.get("/api/login/via/sso-demo/sso/return?state=x")) == "unavailable"
    assert count(world) == 1                                                                  # off is not gone: rfblur keeps the link
    world.c.put("/api/plugins/v2/sso-demo", json={"enabled": True, "optional": []}, headers=H)
    end = time.time() + 30
    while time.time() < end and not world.c.get("/api/login/providers").json()["providers"]:
        time.sleep(0.1)
    assert world.c.get("/api/login/providers").json()["providers"] and count(world) == 1
    world.app.state.phost.plugin_removed("sso-demo", "admin")
    assert count(world) == 0 and world.c.get("/api/login/providers").json()["providers"] == []
    assert world.c.post("/api/login", json={"name": "alice", "password": PW}).status_code == 200      # the password was never touched


def test_an_unset_up_service_says_so(world):
    world.options(idp_url="")
    restart(world)
    world.c.cookies.clear()
    r = world.c.get("/api/login/via/sso-demo/sso/start")
    assert r.status_code == 303 and refusal(r) == "unavailable"


@pytest.mark.parametrize("kind", ["unlinked", "refused by the plugin"])
def test_refused_outside_returns_count_toward_the_address_ban(world, kind):
    """Guessing outside persons (or sending bad answers) is not free: each refused return counts against the address like a wrong password, and a banned
    address is refused at the start."""
    start = "/api/login/via/sso-demo/sso/start"
    seen = []
    for i in range(30):
        world.c.cookies.clear()
        s = world.c.get(start)
        if s.headers["location"] == "/?signin_error=banned":
            seen.append("banned")
            break
        extra = {"as": "guess%d@example.org" % i}
        if kind != "unlinked":
            extra["mode"] = "bad_sig"
        back = world.idp_get(s.headers["location"] + "&" + urlencode(extra))
        seen.append(refusal(world.c.get(path_of(back))))
    assert seen[0] == ("unlinked" if kind == "unlinked" else "plugin") and seen[-1] == "banned" and 18 <= len(seen) <= 24, seen          # about twenty tries, then the start is refused


def test_an_administrator_account_needs_sign_in_codes_before_it_can_link_an_outside_provider(world):
    """The plugin alone says who comes back, so it is a first factor only for any account that linked it: an administrator keeps a second step."""
    assert world.c.post("/api/accounts", json={"name": "chief", "role": "admin", "password": PW}, headers=H).status_code == 200
    r = world.c.post("/api/account/outside/sso-demo/sso/link", json={"password": PW}, headers=session(world, "chief"))
    assert r.status_code == 409 and "sign-in codes on" in r.json()["detail"]
    assert world.app.state.store._all("SELECT * FROM outside_links") == []
    a = world.app.state.store._one("SELECT * FROM accounts WHERE name='chief'")
    started = world.si.app_start(a, "rfblur")
    secret = otp.from_text(started["secret"].replace(" ", ""), "base32")
    base = time.time()
    world.si.clock = lambda: base
    assert world.si.confirm_code(a, started["id"], otp.totp(secret, base))
    world.si.clock = lambda: base + 30
    assert linked(link(world, "chief", "boss@example.org", answer={"code": otp.totp(secret, base + 30)}))
