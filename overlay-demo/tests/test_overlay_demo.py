"""The overlay network demo: its stand-in companion (loopback only, no tunnel) through rfblur's own network code: on and off, a sign-in code,
and the dark rule (stop, keep, put back). The stand-in's interface name is mapped by hand: this machine has no such interface."""
import os, sys, time

import pytest
from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "tools"))
from stand_in import StandIn            # noqa: E402

H = {"Authorization": "Bearer tok"}
ETH = {"name": "eth0", "up": True, "hints": {}, "addrs": [{"address": "172.18.0.5", "prefix": 16}]}
LO = {"name": "lo", "up": True, "hints": {"loopback": True}, "addrs": [{"address": "127.0.0.1", "prefix": 8}]}


@pytest.fixture
def world(tmp_path):
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    nets = app.state.networks
    nets.reader, nets.probe, nets.cache_s, nets.debounce_s = (lambda: [dict(LO), dict(ETH)]), (lambda a: None), 0, 0     # this machine's interfaces are not used
    app.state.netcomp.ask_s = app.state.netcomp.stop_s = 2
    made = []

    def stand(**k):
        s = StandIn(**k).start()
        made.append(s)
        return s
    with TestClient(app) as c:
        w = type("W", (), {"app": app, "c": c, "stand": staticmethod(stand), "n": nets})()
        yield w
    for s in made:
        s.stop()


def attach(w, s):
    r = w.c.put("/api/plugins/v2/overlay-demo", json={"enabled": True, "optional": []}, headers=H)
    assert r.status_code == 200 and r.json()["enabled"], r.text
    row = next(p for p in w.c.get("/api/plugins/v2", headers=H).json()["plugins"] if p["id"] == "overlay-demo")
    loc = next(p for p in row["companion"]["places"] if p["id"] == "local")
    r = w.c.post("/api/plugins/v2/overlay-demo/companions/local/confirm-address", json={"url": loc["pending_url"] or loc["url"], "token_env": loc["token_env"]}, headers=H)
    assert r.status_code == 200, r.text                                         # what an administrator does for a new plugin
    assert w.c.put("/api/plugins/v2/overlay-demo/companion", json={"url": "http://127.0.0.1:%d" % s.port}, headers=H).status_code == 200      # the stand-in's own port
    return w.c.post("/api/networks/refresh", headers=H).json()


def dark(w, on):
    """Press the button, then wait for the networks' background change (going live does not wait on a container) and read the dark view."""
    w.c.post("/api/dark", json={"on": on}, headers=H)
    assert w.app.state.netcomp.wait_idle(40)
    return w.c.get("/api/dark", headers=H).json()


def row(w, iface="demo0"):
    return next(r for r in w.c.get("/api/networks", headers=H).json()["networks"] if r["interface"] == iface)


def power(w, on):
    return w.c.post("/api/networks/companions/power", json={"plugin": "overlay-demo", "place": "local", "id": "demo", "on": on}, headers=H)


def test_the_manifest_says_what_it_does():
    import json
    from rfblur.plugin_host import manifest as M
    m = M.load(open(os.path.join(HERE, "rfblur-plugin.json")).read())
    assert m["requires"] == ["network:read"] and m["optional"] == [] and m["companion"]["kind"] == "network" and "dark" not in m["companion"]
    assert "creates no tunnel" in m["about"].lower() or "no tunnel" in m["about"].lower()
    code = open(os.path.join(HERE, "tools", "stand_in.py")).read() + open(os.path.join(HERE, "server", "__init__.py")).read()
    assert "create_connection" not in code and "urlopen" not in code and "ip link" not in code and "subprocess" not in code      # no tunnel, no outside call


def test_it_is_listed_with_its_interface_linked_and_suggested_not_marked(world):
    s = world.stand(code="DEMO-1234")
    r = attach(world, s)
    rw = next(x for x in r["networks"] if x["interface"] == "demo0")
    assert rw["present"] is False and rw["mark"] == "ordinary" and rw["suggested"] == "overlay" and rw["companions"][0]["state"] == "needs-sign-in"
    assert rw["companions"][0]["sign_in"]["code"] == "DEMO-1234"
    assert "<svg" in rw["companions"][0]["sign_in"]["qr"]
    assert not [c for c in s.calls if c[0] == "POST"]                           # the sign-in address was only shown


def test_on_off_and_the_sign_in_code(world):
    s = world.stand(code="DEMO-1234", allow_control=True, on=False)
    attach(world, s)
    assert row(world)["companions"][0]["state"] == "off"
    assert power(world, True).json()["network"]["state"] == "needs-sign-in"
    s.sign_in()
    world.c.post("/api/networks/refresh", headers=H)
    c = row(world)["companions"][0]
    assert c["state"] == "up" and c["sign_in"] is None and c["addresses"] == ["10.77.0.2"]
    assert power(world, False).json()["network"]["state"] == "off"
    assert [b for p, b in [(c[1], c[2]) for c in s.calls if c[0] == "PUT"]] == [{"on": True}, {"on": False}]


def test_the_range_is_mapped_by_hand_and_the_plugin_reads_it(world):
    s = world.stand()
    attach(world, s)
    world.c.post("/api/networks/ranges", json={"cidr": "10.77.0.0/24", "interface": "demo0"}, headers=H)
    world.c.put("/api/networks/demo0", json={"mark": "overlay", "label": "Demo overlay"}, headers=H)
    a = world.n.arrival("172.18.0.5", "10.77.0.9")
    assert (a["interface"], a["mark"], a["name"], a["how"]) == ("demo0", "overlay", "Demo overlay", "range")
    from fastapi.testclient import TestClient as TC
    via = TC(world.app, base_url="http://172.18.0.5", client=("10.77.0.9", 4000))
    r = via.post("/api/dark", json={"on": True}, headers=H)
    assert r.status_code == 409 and r.json()["detail"].startswith("You are connected through Demo overlay. It will be stopped and this connection will close.")
    mine = world.c.get("/api/overlay-demo/network", headers=H)
    assert mine.status_code == 200, mine.text
    assert mine.json()["networks"][0]["interface"] == "demo0" and mine.json()["networks"][0]["source"] == "companion"


def test_dark_stops_it_and_live_restores_it(world):
    s = world.stand()
    attach(world, s)
    d = dark(world, True)
    assert s.state == "off" and any("Demo network turned off." in x for x in d["report"])
    assert not [c for c in s.calls if c[0] == "POST"]
    dark(world, False)
    assert s.state == "up"


def test_dark_leaves_a_network_that_was_off_alone(world):
    s = world.stand(on=False)
    attach(world, s)
    dark(world, True)
    dark(world, False)
    assert s.state == "off" and not [c for c in s.calls if c[0] == "PUT"]


def test_keep_while_dark_keeps_it_up_with_the_warning(world):
    s = world.stand()
    attach(world, s)
    world.c.put("/api/networks/demo0", json={"mark": "overlay"}, headers=H)
    r = world.c.put("/api/networks/companions/keep", json={"plugin": "overlay-demo", "place": "local", "id": "demo", "keep_dark": True}, headers=H)
    assert r.status_code == 200, r.text                                         # kept by the network's own key
    assert world.c.get("/api/networks", headers=H).json()["warning"] == "This network keeps sending to the internet while dark."
    d = dark(world, True)
    assert s.state == "up" and any("stays on" in x for x in d["report"])


def test_one_that_ignores_off_is_reported(world):
    s = world.stand(ignore_off=True)
    attach(world, s)
    d = dark(world, True)
    assert any("Demo network did not stop. It may still be sending." in x for x in d["report"])
    assert row(world)["did_not_stop"] == "Demo network did not stop. It may still be sending."
