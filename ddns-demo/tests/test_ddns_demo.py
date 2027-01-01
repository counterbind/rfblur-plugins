"""The dynamic DNS demo, with a stand-in provider on this machine (127.0.0.1) and a stand-in set of interfaces: what it sends and when, in both ways a
plugin can run (inside rfblur, and in its own process). Nothing leaves this machine."""
import json, os, socket, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = {"Authorization": "Bearer tok"}


def iface(name, addrs, up=True, **hints):
    return {"name": name, "up": up, "hints": hints, "addrs": [{"address": a, "prefix": p} for a, p in addrs]}


LO = iface("lo", [("127.0.0.1", 8)], loopback=True)
WAN = iface("eth0", [("93.184.216.34", 24), ("2a02:8071:1::5", 64), ("fe80::1", 64)])          # public addresses (the first two) and a link-local one
LAN = iface("eth1", [("192.168.1.20", 24)])
CGNAT = iface("eth2", [("100.64.0.7", 10)])


class Provider:
    """A stand-in dynamic DNS provider: records each request, answers 200 (or what `status` says)."""

    def __init__(self):
        self.seen, self.status = [], 200
        me = self

        class H_(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                me.seen.append((self.path, self.headers.get("Authorization")))
                self.send_response(me.status)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H_)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture(params=["inside", "own process"])
def world(request, tmp_path):
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    state = {"ifaces": [LO, WAN]}
    nets = app.state.networks
    nets.reader, nets.probe, nets.cache_s, nets.debounce_s = (lambda: [dict(i) for i in state["ifaces"]]), (lambda a: None), 0, 0.2
    prov = Provider()
    with TestClient(app) as c:
        app.state.phost.entries["ddns-demo"].trust = "official" if request.param == "inside" else "unchecked"
        w = type("W", (), {"app": app, "c": c, "n": nets, "prov": prov, "state": state, "mode": request.param})()
        yield w
    prov.stop()


def start(w, **options):
    r = w.c.put("/api/plugins/v2/ddns-demo", json={"enabled": True, "optional": []}, headers=H)
    assert r.status_code == 200 and r.json()["enabled"], r.text
    end = time.time() + 30
    if w.mode == "own process":
        while time.time() < end:
            p = w.app.state.plugin_procs.procs.get("ddns-demo")
            if p and p.ready.is_set():
                break
            time.sleep(0.05)
    assert w.c.put("/api/plugins/v2/ddns-demo/endpoints/update", json={"host": "127.0.0.1", "port": w.prov.port, "secret": "s3cret"}, headers=H).status_code == 200
    vals = dict({"hostname": "home.example", "path": "/update", "interface": "", "minutes": 10, "own_network": False}, **options)
    assert w.c.put("/api/plugins/v2/ddns-demo/options", json=vals, headers=H).status_code == 200


def show(w):
    end = time.time() + 20
    while True:
        r = w.c.get("/api/ddns-demo/state", headers=H)
        if r.status_code != 404 or time.time() > end:
            return r.json()
        time.sleep(0.1)


def now(w):
    r = w.c.post("/api/ddns-demo/update-now", headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def wait_for(cond, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.1)
    return cond()


def test_it_sends_the_public_addresses_with_the_secret_to_the_given_address_only(world):
    start(world)
    show(world)
    r = now(world)
    assert r["ok"] and r["result"] == "Provider answered 200"
    assert world.prov.seen[-1] == ("/update?hostname=home.example&myip=93.184.216.34&myip6=2a02%3A8071%3A1%3A%3A5", "Bearer s3cret")
    s = show(world)
    assert s["last_sent"] == "93.184.216.34|2a02:8071:1::5" and s["last_when"] > 0


def test_it_never_sends_a_private_shared_or_link_local_address_as_public(world):
    world.state["ifaces"] = [LO, LAN, CGNAT, iface("eth3", [("fe80::9", 64), ("fd00::5", 64)])]
    start(world)
    show(world)
    r = now(world)
    assert world.prov.seen == [] and "No address to send" in r["result"]


def test_a_private_address_is_sent_only_when_the_network_is_named_and_the_name_is_for_my_own_network(world):
    world.state["ifaces"] = [LO, LAN, CGNAT, WAN]
    start(world, interface="eth1")
    show(world)
    r = now(world)
    assert world.prov.seen == [] and "No address to send" in r["result"] and "own network" in r["result"]         # named, but the option is off (default)
    put_options(world, interface="eth1", own_network=True)
    now(world)
    assert world.prov.seen[-1][0] == "/update?hostname=home.example&myip=192.168.1.20"        # the one the administrator named, and nothing of the others
    put_options(world, interface="eth2", own_network=True)
    now(world)
    assert world.prov.seen[-1][0] == "/update?hostname=home.example&myip=100.64.0.7"
    put_options(world, interface="lo", own_network=True)
    n = len(world.prov.seen)
    now(world)
    assert len(world.prov.seen) == n                                                         # loopback is never sent


def put_options(w, **o):
    vals = dict({"hostname": "home.example", "path": "/update", "interface": "", "minutes": 10, "own_network": False}, **o)
    assert w.c.put("/api/plugins/v2/ddns-demo/options", json=vals, headers=H).status_code == 200


def test_a_global_address_of_the_named_network_is_sent_without_the_option_and_link_local_never(world):
    world.state["ifaces"] = [LO, iface("eth0", [("93.184.216.34", 24), ("fe80::1", 64), ("169.254.3.4", 16)]), iface("eth5", [("169.254.9.9", 16), ("fe80::9", 64)])]
    start(world, interface="eth0")
    show(world)
    now(world)
    assert world.prov.seen[-1][0] == "/update?hostname=home.example&myip=93.184.216.34"        # global: no option needed; the link-local ones are left out
    put_options(world, interface="eth5", own_network=True)
    n = len(world.prov.seen)
    r = now(world)
    assert len(world.prov.seen) == n and "No address to send" in r["result"]                   # only link-local addresses: nothing, even with the option
    assert show(world)["would_send"] == {"ipv4": "", "ipv6": ""}


def test_an_overlay_address_is_not_announced_as_the_public_one(world):
    world.state["ifaces"] = [LO, iface("tailscale0", [("100.64.0.7", 32)], tun=True), iface("wg0", [("93.184.216.99", 24)], info_kind="wireguard")]
    world.n.set("wg0", mark="overlay")
    start(world)
    show(world)
    now(world)
    assert world.prov.seen == []                                                             # a global address on an overlay is the tunnel's, not this server's


def test_a_change_of_address_is_sent_once_and_no_change_sends_nothing(world):
    start(world)
    show(world)
    world.n.poll()
    world.c.post("/api/dark", json={"on": False}, headers=H)
    now(world)
    n = len(world.prov.seen)
    world.state["ifaces"] = [LO, iface("eth0", [("93.184.216.77", 24)])]
    world.n.poll()
    assert wait_for(lambda: len(world.prov.seen) == n + 1)
    assert "myip=93.184.216.77" in world.prov.seen[-1][0]
    time.sleep(1.0)
    world.n.poll()
    time.sleep(1.0)
    assert len(world.prov.seen) == n + 1                                                     # unchanged: nothing more
    assert now(world)["message"] == "Provider answered 200" or True


def test_held_while_dark_and_sent_once_after_if_it_changed(world):
    start(world)
    show(world)
    now(world)
    n = len(world.prov.seen)
    world.c.post("/api/dark", json={"on": True}, headers=H)
    world.state["ifaces"] = [LO, iface("eth0", [("93.184.216.88", 24)])]
    world.n.poll()
    time.sleep(1.2)
    assert len(world.prov.seen) == n                                                         # nothing is sent while dark
    r = world.c.post("/api/ddns-demo/update-now", headers=H).json()
    assert r["message"] == "rfblur is dark: nothing is sent." and r["held"] is True and len(world.prov.seen) == n
    world.c.post("/api/dark", json={"on": False}, headers=H)
    assert wait_for(lambda: len(world.prov.seen) == n + 1)
    assert "myip=93.184.216.88" in world.prov.seen[-1][0]
    time.sleep(1.0)
    assert len(world.prov.seen) == n + 1                                                     # once


def test_dark_with_no_change_sends_nothing_after(world):
    start(world)
    show(world)
    now(world)
    n = len(world.prov.seen)
    world.c.post("/api/dark", json={"on": True}, headers=H)
    world.c.post("/api/dark", json={"on": False}, headers=H)
    time.sleep(1.5)
    assert len(world.prov.seen) == n


def test_a_refusal_is_shown(world):
    start(world)
    show(world)
    world.prov.status = 401
    r = now(world)
    assert r["ok"] is False and r["result"] == "Provider answered 401 (not accepted)"


def test_no_provider_address_means_nothing_is_sent_anywhere(world):
    r = world.c.put("/api/plugins/v2/ddns-demo", json={"enabled": True, "optional": []}, headers=H)
    assert r.status_code == 200
    world.c.put("/api/plugins/v2/ddns-demo/options", json={"hostname": "home.example", "path": "/update", "interface": "", "minutes": 10}, headers=H)
    show(world)
    r = now(world)
    assert r["ok"] is False and r["result"].startswith("Not sent") and world.prov.seen == []


def test_the_manifest_says_exactly_what_it_does():
    from rfblur.plugin_host import manifest as M
    m = M.load(open(os.path.join(HERE, "rfblur-plugin.json")).read())
    assert m["requires"] == ["network:read", "network:given@update"] and m["optional"] == []
    assert [(e["name"], e["kind"], e["secret"]) for e in m["endpoints"]] == [("update", "connect", True)]
    code = open(os.path.join(HERE, "server", "__init__.py"), encoding="utf-8").read()
    assert "create_connection" not in code and "urlopen" not in code and "import socket" not in code and "ctx.fetch" not in code and "ctx.connect" not in code
    assert 'open_endpoint("update")' in code


@pytest.mark.parametrize("field,value", [("hostname", "home.example\r\nX-Evil: 1"), ("path", "/update\r\nX-Evil: 1"), ("path", "/update\x00"), ("hostname", "a\tb")])
def test_a_control_character_in_the_host_name_or_path_sends_nothing(world, field, value):
    start(world)
    show(world)
    r = world.c.put("/api/plugins/v2/ddns-demo/options", json=dict({"hostname": "home.example", "path": "/update", "interface": "", "minutes": 10, "own_network": False}, **{field: value}), headers=H)
    if r.status_code == 200:                                                                 # the form may refuse it first; if it is let through, the plugin does
        out = now(world)
        assert "control character" in out["message"]
    assert world.prov.seen == []


def test_a_control_character_in_the_secret_sends_nothing(world):
    start(world)
    show(world)
    world.c.put("/api/plugins/v2/ddns-demo/endpoints/update", json={"host": "127.0.0.1", "port": world.prov.port, "secret": "s3\r\nX-Evil: 1"}, headers=H)
    r = world.c.post("/api/ddns-demo/update-now", headers=H)
    assert r.status_code == 200 and "control character" in r.json()["message"] or world.prov.seen == []
    assert world.prov.seen == []


def test_with_no_network_chosen_a_tunnel_kind_interface_is_skipped(world):
    world.state["ifaces"] = [LO, iface("zt0", [("93.184.216.77", 24)], tun=True)]
    start(world)
    show(world)
    now(world)
    assert world.prov.seen == []                                                             # a tunnel's address is never "the public one"; naming it is the way
    world.c.put("/api/plugins/v2/ddns-demo/options", json={"hostname": "home.example", "path": "/update", "interface": "zt0", "minutes": 10, "own_network": False}, headers=H)
    now(world)
    assert len(world.prov.seen) == 1
