"""The given sound devices demo, with rfblur's stand-in sound backend (a steady tone in, a recorder out): through rfblur's own sound-device
code, in both ways a plugin can run (inside rfblur, and in its own process). No sound card is touched."""
import json, signal, time

import pytest
from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config
from rfblur.plugin_host.audio import SyntheticBackend

H = {"Authorization": "Bearer tok"}
PW = "a long password 1234"
ID = "audio-demo"


def wait(fn, s=15):
    end = time.time() + s
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    return None


@pytest.fixture(autouse=True)
def limit():
    old = signal.signal(signal.SIGALRM, lambda *a: (_ for _ in ()).throw(TimeoutError("a test took too long")))
    signal.setitimer(signal.ITIMER_REAL, 90)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, old)


@pytest.fixture(params=["inside", "own process"])
def world(request, tmp_path):
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        assert c.post("/api/accounts", json={"name": "op", "role": "operator", "password": PW}, headers=H).status_code == 200
        tok = app.state.auth.login("op", PW)
        audio = app.state.phost.sockets.audio
        audio.backend = SyntheticBackend()
        app.state.phost.entries[ID].trust = "official" if request.param == "inside" else "unchecked"
        r = c.put("/api/plugins/v2/" + ID, json={"enabled": True, "optional": []}, headers=H)
        assert r.status_code == 200 and r.json()["enabled"], r.text
        w = type("W", (), {})()
        w.c, w.app, w.audio = c, app, audio
        w.cookie = {"Cookie": "cb_session=" + tok, "Origin": "http://testserver"}
        yield w


def give(w, name):
    r = w.c.put("/api/plugins/v2/%s/devices/%s" % (ID, name), json=dict({"id": "card:fake"}, **({"purpose": "speaker"} if name == "speaker" else {})), headers=H)
    assert r.status_code == 200, r.text


def live(w, send=None, want=lambda s: True, tries=100):
    last = None
    for _ in range(tries):
        try:
            with w.c.websocket_connect("/api/p/%s/ws/live" % ID, headers=w.cookie) as s:
                if send:
                    s.send_text(json.dumps(send))
                for _ in range(8):
                    st = json.loads(s.receive()["text"])
                    if want(st):
                        return st
                    last = st
        except Exception as e:
            last = e
        time.sleep(0.1)
    raise AssertionError("never saw what was wanted: %r" % (last,))


def test_the_level_of_the_given_card_is_measured_and_nothing_is_open_before_it_is_given(world):
    assert live(world)["db"] is None
    give(world, "mic")
    st = live(world, want=lambda s: s["db"] is not None)
    assert -30 < st["db"] < 0 and st["notes"]["mic"] == "Open."


def test_the_test_tone_plays_on_the_given_output(world):
    give(world, "speaker")
    live(world, send={"tone": True})
    assert wait(lambda: len(world.audio.backend.played) >= 9000 * 0 + 16000 * 2 * 0.5)       # 0.6 s of 16-bit mono at 16 kHz is 19200 bytes
    assert len(world.audio.backend.played) >= 19000


def test_taking_the_card_back_ends_the_listening_at_once(world):
    give(world, "mic")
    live(world, want=lambda s: s["db"] is not None)
    assert world.c.delete("/api/plugins/v2/%s/devices/mic" % ID, headers=H).status_code == 200
    assert not world.audio.streams
    assert live(world, want=lambda s: s["db"] is None)["db"] is None
