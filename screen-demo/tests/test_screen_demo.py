"""The program screen demo, with a stand-in program on 127.0.0.1 (nothing leaves this machine): the screen is carried from the given address to the page and
the clicks back, in both ways a plugin can run (inside rfblur, and in its own process); the plugin has no way to name an address; its page is served in a
sandbox and has no inner frame, link, form or request of its own."""
import json, os, re, signal, struct, time

import pytest
from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import sys
sys.path.insert(0, HERE)
from standin import Program                                        # noqa: E402

SW, SH = 160, 100                                                  # a small screen keeps the test quick on a busy machine (the browser run uses 320 x 200)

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
    prog = Program(w=SW, h=SH)
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        assert c.post("/api/accounts", json={"name": "op", "role": "operator", "password": PW}, headers=H).status_code == 200
        tok = app.state.auth.login("op", PW)
        app.state.phost.entries["screen-demo"].trust = "official" if request.param == "inside" else "unchecked"
        r = c.put("/api/plugins/v2/screen-demo", json={"enabled": True, "optional": []}, headers=H)
        assert r.status_code == 200 and r.json()["enabled"], r.text
        if request.param == "own process":
            end = time.time() + 30
            while time.time() < end:
                p = app.state.plugin_procs.procs.get("screen-demo")
                if p and p.ready.is_set():
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("the plugin did not start")
        w = type("W", (), {})()
        w.c, w.app, w.prog, w.cookie = c, app, prog, {"Cookie": "cb_session=" + tok, "Origin": "http://testserver"}
        yield w
    prog.stop()


def give(w, port=None):
    r = w.c.put("/api/plugins/v2/screen-demo/endpoints/program", json={"host": "127.0.0.1", "port": port or w.prog.port}, headers=H)
    assert r.status_code == 200, r.text


def read_frame(s):
    got = b""
    want = None
    for _ in range(400):
        m = s.receive()
        got += m["bytes"] if m.get("bytes") is not None else m["text"].encode()
        if want is None and len(got) >= 8:
            w, h = struct.unpack(">II", got[:8])
            want = 8 + w * h * 4
        if want is not None and len(got) >= want:
            return got[:want], got[want:]
    raise AssertionError("no whole screen came")


def test_the_screen_comes_from_the_given_address_and_a_click_goes_back(world):
    give(world)
    with world.c.websocket_connect("/api/p/screen-demo/ws/screen", headers=world.cookie) as s:
        f1, rest = read_frame(s)
        assert struct.unpack(">II", f1[:8]) == (SW, SH) and f1[8:12] == bytes((0, 60, 160, 255))            # blue, as the program drew it
        assert f1[8 + (30 * SW + 30) * 4:8 + (30 * SW + 30) * 4 + 4] == b"\xff\xff\xff\xff"                       # with its white button
        s.send_text("click 5 5\n")                                                                                  # beside the button: nothing changes
        s.send_text("click 30 30\n")
        f2, _ = read_frame(s)
        assert f2[8:12] == bytes((0, 160, 60, 255))                                                              # the button turned it green
    assert b"click 30 30" in b"".join(world.prog.got)


def test_with_no_address_given_the_page_is_told_plainly_and_nothing_connects(world):
    with world.c.websocket_connect("/api/p/screen-demo/ws/screen", headers=world.cookie) as s:
        m = s.receive()
        assert m["type"] == "websocket.close" and m["code"] == 4001 and "could not be reached" in m.get("reason", "")
    assert world.prog.conns == []


def test_a_person_who_may_not_operate_gets_no_screen(world):
    give(world)
    world.c.post("/api/accounts", json={"name": "vw", "role": "viewer", "password": PW}, headers=H)
    tok = world.app.state.auth.login("vw", PW)
    with pytest.raises(Exception):
        with world.c.websocket_connect("/api/p/screen-demo/ws/screen", headers={"Cookie": "cb_session=" + tok, "Origin": "http://testserver"}) as s:
            s.receive()
    assert world.prog.conns == []


def test_the_plugin_has_no_way_to_name_an_address_of_its_own(world):
    row = next(p for p in world.c.get("/api/plugins/v2", headers=H).json()["plugins"] if p["id"] == "screen-demo")
    assert [s["name"] for s in row["sockets"]] == ["screen"] and [e["name"] for e in row["endpoints"]] == ["program"]
    code = open(os.path.join(HERE, "server", "__init__.py"), encoding="utf-8").read()
    assert 'open_endpoint("program")' in code and "import socket" not in code and "create_connection" not in code


def test_the_manifest_says_exactly_what_it_does():
    m = json.load(open(os.path.join(HERE, "rfblur-plugin.json")))
    assert m["requires"] == ["network:given@program"] and m["optional"] == [] and m["interface"] == 3
    from rfblur.plugin_host import manifest as M
    M.load(json.dumps(m))


def test_the_page_is_served_in_a_sandbox_of_its_own(world):
    p = next(p for p in world.c.get("/api/plugins/v2", headers=H).json()["plugins"] if p["id"] == "screen-demo")
    r = world.c.get("/plugins/screen-demo/%s/index.html" % p["version"], headers=H)
    assert r.status_code == 200 and "sandbox" in r.headers["content-security-policy"] and "allow-same-origin" not in r.headers["content-security-policy"]


def test_the_page_has_no_inner_frame_link_form_or_request_of_its_own():
    page = open(os.path.join(HERE, "page", "index.html"), encoding="utf-8").read()
    for never in ("<iframe", "<a ", "<form", "<script src", "fetch(", "XMLHttpRequest", "WebSocket(", "window.open", "location", "top.", "parent.", "innerHTML", "eval("):
        assert never not in page, never
    assert "rfblur.socket('screen')" in page and "w > 1024" in page


def test_only_a_click_line_inside_the_screen_goes_to_the_program(world):
    """Whatever else the page (or anything on its connection) sends is dropped: other commands, a click outside the screen, no line end, long or binary data."""
    give(world)
    with world.c.websocket_connect("/api/p/screen-demo/ws/screen", headers=world.cookie) as s:
        read_frame(s)
        for junk in ("quit\n", "click 30 30", "click 30 30\nclick 1 1\n", "click -1 5\n", "click 99999 5\n", "click %d 5\n" % SW, "click 5 %d\n" % SH,
                     "click 5 5 5\n", "CLICK 5 5\n", "click  5 5\n", "click 5 5\r\n", "x" * 5000, "click 5 5\n" + "y" * 100, "\x00click 5 5\n"):
            s.send_text(junk)
        s.send_bytes(b"click 5 5\n")
        s.send_text("click 31 31\n")                                    # the one that counts, last
        read_frame(s)
    got = b"".join(world.prog.got)
    assert got == b"click 31 31\n"                                      # nothing before it reached the program
