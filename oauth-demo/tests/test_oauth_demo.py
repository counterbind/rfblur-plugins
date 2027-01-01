"""The OAuth demo through rfblur's own routes, in both ways a plugin can run (inside rfblur, and in its own process), against a stand-in outside service on
127.0.0.1: connect (same account, same browser, once), call (the token is put on by rfblur, never seen by the plugin), another person, a host the token was not
issued for, the wrong browser, a replay, disconnecting, and the plugin going away."""
import base64, hashlib, json, signal, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config

H = {"Authorization": "Bearer tok"}
PW = "a long password 1234"


class Service:
    def __init__(self):
        me = self
        self.codes, self.api = {}, []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, obj, extra=()):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                u = urlsplit(self.path)
                q = dict(parse_qsl(u.query))
                if u.path == "/authorize":
                    code = "code-%d" % len(me.codes)
                    me.codes[code] = q["code_challenge"]
                    self.send_response(302)
                    self.send_header("Location", q["redirect_uri"] + "?" + urlencode({"code": code, "state": q["state"]}))
                    self.end_headers()
                    return
                me.api.append((u.path, self.headers.get("Authorization")))
                self._json(200, {"inbox": ["hello"], "path": u.path})

            def do_POST(self):
                form = dict(parse_qsl(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()))
                want = me.codes.pop(form.get("code"), None)
                if not want or base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode() != want:
                    return self._json(400, {"error": "invalid_grant"})
                self._json(200, {"access_token": "TOKEN-%d" % len(me.api), "refresh_token": "R", "expires_in": 3600, "token_type": "Bearer"})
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
def world(request, tmp_path, monkeypatch):
    from rfblur.core import oauth as O
    svc = Service()
    monkeypatch.setenv("RFBLUR_DEV_TRUST", "1")                  # the test-only route (core/oauth.py TEST_ROUTES): the declared hosts lead to the stand-in on this machine
    for host in ("auth.mail.example.test", "api.mail.example.test"):
        monkeypatch.setitem(O.TEST_ROUTES, host, {"connect": ("127.0.0.1", svc.srv.server_address[1]), "authorize": svc.url + "/authorize"})
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app, follow_redirects=False) as c:
        w = type("W", (), {})()
        w.c, w.app, w.svc = c, app, svc
        for name, role in (("alice", "operator"), ("bob", "operator"), ("chief", "admin")):
            assert c.post("/api/accounts", json={"name": name, "role": role, "password": PW}, headers=H).status_code == 200
        app.state.phost.entries["oauth-demo"].trust = "official" if request.param == "inside" else "unchecked"
        assert c.put("/api/plugins/v2/oauth-demo/options", json={"client_id": "client-1", "client_secret": "s3"}, headers=H).status_code == 200
        r = c.put("/api/plugins/v2/oauth-demo", json={"enabled": True, "optional": []}, headers=H)
        assert r.status_code == 200 and r.json()["enabled"], r.text
        if request.param == "own process":
            end = time.time() + 30
            while time.time() < end:
                p = app.state.plugin_procs.procs.get("oauth-demo")
                if p and p.ready.is_set():
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("the plugin did not start")
            time.sleep(0.5)
        yield w
    svc.close()


def person(w, name, extra=None):
    acc = w.app.state.store._one("SELECT * FROM accounts WHERE name=?", (name,))
    cookie = "cb_session=" + w.app.state.auth.session_for(acc)
    if extra:
        cookie += "; " + extra
    return {"Cookie": cookie, "Origin": "http://testserver"}


def go(w, name="alice"):
    """The person's click, the outside service, the return in the same browser. -> (the return's answer, the browser cookie)."""
    s = w.c.post("/api/oauth/start", json={"plugin": "oauth-demo", "name": "inbox"}, headers=person(w, name))
    assert s.status_code == 200, s.text
    cookie = s.headers["set-cookie"].split(";")[0]
    assert "HttpOnly" in s.headers["set-cookie"] and "samesite=lax" in s.headers["set-cookie"].lower()
    import urllib.request
    class No(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    try:
        urllib.request.build_opener(No).open(s.json()["url"])
    except urllib.error.HTTPError as e:
        back = e.headers["Location"]
    u = urlsplit(back)
    return (u.path + "?" + u.query), cookie


def test_connect_then_call_for_the_person_and_the_plugin_never_sees_the_token(world):
    w = world
    assert w.c.get("/api/oauth-demo/status", headers=person(w, "alice")).json()["connected"] is False
    path, cookie = go(w)
    r = w.c.get(path, headers=person(w, "alice", cookie))
    assert r.status_code == 303 and r.headers["location"] == "/?oauth=oauth-demo/inbox"
    st = w.c.get("/api/oauth-demo/status", headers=person(w, "alice")).json()
    assert st["connected"] is True and st["hosts"] == ["api.mail.example.test"]
    a = w.c.post("/api/oauth-demo/fetch", json={"path": "/api/mail"}, headers=person(w, "alice"))
    assert a.status_code == 200 and a.json()["status"] == 200 and "hello" in a.json()["body"]
    assert w.svc.api[-1] == ("/api/mail", "Bearer TOKEN-0")                                          # rfblur put it on; the plugin's own Authorization was dropped
    everything = json.dumps([st, a.json(), w.c.get("/api/account/oauth", headers=person(w, "alice")).json()])
    assert "TOKEN-" not in everything and "made-up-by-the-plugin" not in str(w.svc.api)
    row = w.app.state.store._one("SELECT * FROM oauth_tokens")
    assert "TOKEN-" not in str(dict(row))


def test_another_person_has_no_connection_and_cannot_use_alices(world):
    w = world
    path, cookie = go(w)
    w.c.get(path, headers=person(w, "alice", cookie))
    assert w.c.get("/api/oauth-demo/status", headers=person(w, "bob")).json()["connected"] is False
    n = len(w.svc.api)
    b = w.c.post("/api/oauth-demo/fetch", json={"path": "/api/mail"}, headers=person(w, "bob"))
    assert b.status_code == 409 and "Not connected" in b.text and len(w.svc.api) == n


def test_a_host_the_token_was_not_issued_for_is_refused_and_nothing_is_sent(world):
    w = world
    path, cookie = go(w)
    w.c.get(path, headers=person(w, "alice", cookie))
    n = len(w.svc.api)
    for url in ("https://evil.example/x", "http://localhost:%s/api/mail" % w.svc.url.rsplit(":", 1)[1], w.svc.url + "/api/mail", "https://auth.mail.example.test/x",
                "https://api.mail.example.test:8443/x"):
        r = w.c.post("/api/oauth-demo/fetch", json={"url": url}, headers=person(w, "alice"))
        assert r.status_code == 409 and "only sent to api.mail.example.test" in r.text, (url, r.text)
    assert len(w.svc.api) == n


def test_the_return_needs_the_browser_that_started_it_not_a_session_and_works_once(world):
    w = world
    path, cookie = go(w)
    assert w.c.get(path, headers=person(w, "alice")).headers["location"] == "/?oauth_error=browser"       # no cookie of the browser that started it
    path, cookie = go(w)
    assert w.c.get(path, headers=person(w, "bob", cookie)).headers["location"] == "/?oauth=oauth-demo/inbox"    # the account is the one in the state: alice's, whatever session comes
    assert w.c.get("/api/oauth-demo/status", headers=person(w, "alice")).json()["connected"] is True
    assert w.c.get("/api/oauth-demo/status", headers=person(w, "bob")).json()["connected"] is False
    path, cookie = go(w)
    w.c.cookies.clear()
    assert w.c.get(path, headers={"Origin": "http://testserver", "Cookie": cookie}).headers["location"] == "/?oauth=oauth-demo/inbox"       # no session at all (from another site)
    assert w.c.get(path, headers={"Cookie": cookie}).headers["location"] == "/?oauth_error=state"             # the state worked once
    path, cookie = go(w, "bob")
    other = w.c.get(path.replace("code=", "error=x&ignored="), headers=person(w, "alice", "cb_oauth=another-browser"))     # a state seen in an address: another browser cannot cancel it
    assert other.headers["location"].startswith("/?oauth_error=denied")
    assert w.c.get(path, headers=person(w, "bob", cookie)).headers["location"] == "/?oauth=oauth-demo/inbox"
    assert w.app.state.store._one("SELECT COUNT(*) AS n FROM oauth_tokens")["n"] == 2


def test_the_start_needs_the_persons_own_session_and_a_request_from_this_site(world):
    w = world
    assert w.c.post("/api/oauth/start", json={"plugin": "oauth-demo", "name": "inbox"}).status_code == 401
    h = person(w, "alice")
    h["Origin"] = "http://evil.example"
    assert w.c.post("/api/oauth/start", json={"plugin": "oauth-demo", "name": "inbox"}, headers=h).status_code == 403
    assert w.c.post("/api/oauth/start", json={"plugin": "oauth-demo", "name": "nothing"}, headers=person(w, "alice")).status_code == 409
    assert w.c.post("/api/oauth/start", json={"plugin": "nobody", "name": "inbox"}, headers=person(w, "alice")).status_code == 409


def test_the_call_needs_a_request_that_may_act_for_the_person(world):
    w = world
    path, cookie = go(w)
    w.c.get(path, headers=person(w, "alice", cookie))
    n = len(w.svc.api)
    framed = dict(person(w, "alice"), **{"X-Rfblur-Frame": "oauth-demo"})                              # from the plugin's own frame with no real gesture
    r = w.c.post("/api/oauth-demo/fetch", json={"path": "/api/mail"}, headers=framed)
    assert r.status_code in (409, 500) and len(w.svc.api) == n
    ok = dict(framed, **{"X-Rfblur-Gesture": "1"})
    assert w.c.post("/api/oauth-demo/fetch", json={"path": "/api/mail"}, headers=ok).status_code == 200


def test_disconnect_forgets_and_a_removed_plugin_or_account_leaves_no_token(world):
    w = world
    path, cookie = go(w)
    w.c.get(path, headers=person(w, "alice", cookie))
    assert w.c.delete("/api/account/oauth/oauth-demo/inbox", headers=person(w, "alice")).json()["connections"] == []
    assert w.c.get("/api/oauth-demo/status", headers=person(w, "alice")).json()["connected"] is False
    path, cookie = go(w, "alice")
    w.c.get(path, headers=person(w, "alice", cookie))
    path, cookie = go(w, "bob")
    w.c.get(path, headers=person(w, "bob", cookie))
    store = w.app.state.store
    assert store._one("SELECT COUNT(*) AS n FROM oauth_tokens")["n"] == 2
    bob = store._one("SELECT id FROM accounts WHERE name='bob'")["id"]
    w.app.state.auth.remove_account(bob, "admin", "bob")
    assert store._one("SELECT COUNT(*) AS n FROM oauth_tokens")["n"] == 1
    w.app.state.phost.plugin_removed("oauth-demo")
    assert store._one("SELECT COUNT(*) AS n FROM oauth_tokens")["n"] == 0


def test_a_plugin_that_is_off_offers_nothing(world):
    w = world
    assert [o["plugin"] for o in w.c.get("/api/account/oauth", headers=person(w, "alice")).json()["offered"]] == ["oauth-demo"]
    w.c.put("/api/plugins/v2/oauth-demo", json={"enabled": False, "optional": []}, headers=H)
    assert w.c.get("/api/account/oauth", headers=person(w, "alice")).json()["offered"] == []
    assert w.c.post("/api/oauth/start", json={"plugin": "oauth-demo", "name": "inbox"}, headers=person(w, "alice")).status_code == 409


def test_a_program_token_is_told_plainly_it_is_nobody_s_account(world):
    for method, path in (("get", "/api/oauth-demo/status"), ("post", "/api/oauth-demo/forget")):
        r = getattr(world.c, method)(path, headers=H)
        assert r.status_code == 409 and "person" in r.json()["detail"], (path, r.status_code, r.text)
