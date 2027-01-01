"""The GPS receiver feed. The program is tested on its own (sentences in, fixes out) and through rfblur with a stand-in companion on this machine
(loopback only: no receiver, no radio and no outside host is touched): a device bound to the program, a sentence pushed into its stream, the fix
that arrives as the server's position, and the rules rfblur keeps around the program."""
import importlib.util, os, socket, sys, threading, time

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from workers import nmea                                                              # noqa: E402


def sentence(body):
    s = 0
    for ch in body:
        s ^= ord(ch)
    return "$%s*%02X\r\n" % (body, s)


RMC = sentence("GPRMC,123519,A,4416.5000,N,07236.1200,W,022.4,084.4,230394,003.1,W")
RMC_VOID = sentence("GPRMC,123519,V,,,,,,,230394,,")
GGA = sentence("GPGGA,123519,4416.5000,N,07236.1200,W,1,08,0.9,545.4,M,46.9,M,,")
GGA_NO_FIX = sentence("GPGGA,123519,,,,,0,00,,,M,,M,,")


def test_a_valid_rmc_and_a_gga_with_a_fix_give_a_position():
    a = nmea.fix_of(nmea.checked(RMC))
    assert a["lat"] == pytest.approx(44.275) and a["lon"] == pytest.approx(-72.602) and a["speed_kn"] == 22.4
    b = nmea.fix_of(nmea.checked(GGA))
    assert b["alt"] == 545.4 and b["lat"] == pytest.approx(44.275)


def test_a_void_sentence_a_missing_fix_and_a_wrong_checksum_give_none():
    assert nmea.fix_of(nmea.checked(RMC_VOID)) is None
    assert nmea.fix_of(nmea.checked(GGA_NO_FIX)) is None
    assert nmea.checked(RMC.replace("4416", "4417")) is None             # the checksum no longer fits
    assert nmea.checked("garbage") is None and nmea.checked("$GPRMC,1*zz") is None


def test_an_impossible_position_is_not_a_fix():
    assert nmea.fix_of(nmea.checked(sentence("GPGGA,1,9900.0000,N,00000.0000,E,1,08,0.9,5,M,0,M,,"))) is None


def test_a_number_that_is_not_finite_is_no_fix_and_does_not_crash_the_program():
    for lat in ("inf", "1e400", "nan", "-inf"):
        assert nmea.fix_of(nmea.checked(sentence("GPGGA,1,%s,N,07236.1200,W,1,08,0.9,5,M,0,M,," % lat))) is None
        assert nmea.fix_of(nmea.checked(sentence("GPRMC,1,A,4416.5,N,07236.12,W,%s,0,230394,,," % lat))) is None
        assert nmea.fix_of(nmea.checked(sentence("GPGGA,1,4416.5,N,07236.12,W,1,08,0.9,%s,M,0,M,," % lat))) is None


class FakeHost:
    def __init__(self):
        self.said = []

    def say(self, msg):
        self.said.append(msg)


def test_the_program_reads_a_stream_and_says_only_fixes():
    a, b = socket.socketpair()
    host = FakeHost()
    t = threading.Thread(target=nmea.run, args=(b, host))
    t.start()
    a.sendall((RMC_VOID + "noise\r\n" + GGA[:20]).encode())                  # a sentence split across two reads
    a.sendall((GGA[20:] + RMC).encode())
    a.close()
    t.join(5)
    assert not t.is_alive()
    assert [round(m["lat"], 3) for m in host.said] == [44.275, 44.275] and "alt" in host.said[0]


# ---- through rfblur, with a stand-in companion
CORE = os.environ.get("RFBLUR_CORE_TESTS") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__import__("rfblur").__file__))), "tests")
needs_core = pytest.mark.skipif(not os.path.exists(os.path.join(CORE, "workershelp.py")), reason="rfblur's own tests are not here")


def helper():
    sys.path.insert(0, CORE)
    import workershelp
    return workershelp


def folder_files():
    out = {}
    for root, dirs, files in os.walk(HERE):
        dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__")]
        for f in files:
            if f != "rfblur-plugin.json":
                full = os.path.join(root, f)
                out[os.path.relpath(full, HERE)] = open(full).read()
    return out


@pytest.fixture
def world(tmp_path, monkeypatch):
    import json
    from fastapi.testclient import TestClient
    from rfblur.api.app import create_app
    from rfblur.config import Config
    from rfblur.plugin_host import companions as C
    from rfblur.plugin_host import project_ids
    monkeypatch.setattr(project_ids, "PROJECT_IDS", frozenset(project_ids.PROJECT_IDS - {"gps-feed"}))      # an upload cannot take a project id; this test stands in for a third party
    W = helper()
    real = C.Places.targets
    monkeypatch.setattr(C.Places, "targets", lambda self: [j for j in real(self) if j[0] == "gps-feed"])
    rf = W.Rf(W.free_port(), "tok")
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        m = json.load(open(os.path.join(HERE, "rfblur-plugin.json")))
        m["companion"]["url"] = "http://127.0.0.1:%d" % rf.server_address[1]         # the stand-in place, on this machine
        m["author"], m["version"] = "A third party", "9.9.9"                          # installed as an upload: its own process, no trust
        r = c.post("/api/plugins/v2/file", json={"name": "g.cbp", "data": W.package(m, folder_files())}, headers=W.H)
        assert r.status_code == 200, r.text
        r = c.put("/api/plugins/v2/gps-feed", json={"enabled": True, "optional": []}, headers=W.H)
        assert r.status_code == 200 and r.json()["enabled"], r.text
        for _ in range(150):
            if c.get("/api/p/gps-feed/status", headers=W.H).status_code != 404:
                break
            time.sleep(0.1)
        W.confirm_local(c, "gps-feed")
        c.put("/api/plugins/v2/gps-feed/companion", json={"token": "tok"}, headers=W.H)
        w = type("W", (), {})()
        w.c, w.rf, w.H, w.app, w.W = c, rf, W.H, app, W
        yield w
    rf.stop()


def until(fn, secs=20):
    end = time.time() + secs
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.1)
    return None


@needs_core
def test_a_fix_in_the_receivers_stream_becomes_the_servers_position(world):
    r = world.c.post("/api/p/gps-feed/add", json={"device": "R1", "label": "Roof"}, headers=world.H)
    assert r.status_code == 200 and r.json()["kind"] == "gps-feed.nmea", r.text
    fid = r.json()["id"]
    assert until(lambda: world.rf.conns.get("R1")), "the stream was never opened"
    assert until(lambda: next((f for f in world.c.get("/api/p/gps-feed/status", headers=world.H).json()["feeds"] if f["state"] == "running"), None))
    world.rf.push("R1", (RMC_VOID + RMC).encode())
    assert until(lambda: world.app.state.location.fixes.get("plugin")), "no position arrived"
    f = world.app.state.location.fixes["plugin"]
    assert f["lat"] == pytest.approx(44.275) and f["lon"] == pytest.approx(-72.602) and f["who"] == "gps-feed"
    assert world.c.get("/api/p/gps-feed/status", headers=world.H).json()["fixes"] >= 1
    assert not world.rf.got.get("R1"), "something was sent to the receiver"
    row = next(x for x in world.c.get("/api/plugins/v2/feeds", headers=world.H).json()["feeds"] if x["id"] == fid)
    assert row["plugin"] == "gps-feed" and row["owner"] == "gps-feed" and not row["can_send"] and row["kept_in_dark"] is True


@needs_core
def test_the_plugin_lists_the_receivers_so_nobody_types_a_device_id(world):
    r = world.c.get("/api/p/gps-feed/devices", headers=world.H).json()
    ids = {d["device"] for d in r["devices"]}
    assert "R1" in ids and all(d["bound"] is None for d in r["devices"])
    fid = world.c.post("/api/p/gps-feed/add", json={"device": "R1"}, headers=world.H).json()["id"]
    r = world.c.get("/api/p/gps-feed/devices", headers=world.H).json()
    assert next(d for d in r["devices"] if d["device"] == "R1")["bound"] == fid


@needs_core
def test_the_receiver_keeps_being_heard_while_dark_and_the_program_has_no_network(world):
    r = world.c.post("/api/p/gps-feed/add", json={"device": "R1"}, headers=world.H)
    assert r.status_code == 200, r.text
    assert until(lambda: world.rf.conns.get("R1"))
    assert world.c.post("/api/dark", json={"on": True}, headers=world.H).status_code == 200
    try:
        row = until(lambda: next((x for x in world.c.get("/api/plugins/v2/feeds", headers=world.H).json()["feeds"] if x["state"] == "running"), None))
        assert row and "no network" in row["isolation"]
        world.app.state.location.fixes.pop("plugin", None)
        world.rf.push("R1", GGA.encode())
        assert until(lambda: world.app.state.location.fixes.get("plugin")), "a dark server stopped hearing the receiver"
    finally:
        world.c.post("/api/dark", json={"on": False}, headers=world.H)


@needs_core
def test_a_device_that_may_transmit_is_not_kept_in_dark(world):
    r = world.c.post("/api/p/gps-feed/add", json={"device": "T1"}, headers=world.H)           # a device whose role transmits
    assert until(lambda: world.rf.conns.get("T1")) or r.status_code == 200
    world.c.post("/api/dark", json={"on": True}, headers=world.H)
    try:
        time.sleep(1.5)
        rows = world.c.get("/api/plugins/v2/feeds", headers=world.H).json()["feeds"]
        assert not [x for x in rows if x["device"].endswith("T1") and x["state"] == "running"]
    finally:
        world.c.post("/api/dark", json={"on": False}, headers=world.H)


def test_a_place_that_is_not_the_plugins_is_refused_plainly_not_as_a_server_error(world):
    r = world.c.get("/api/p/gps-feed/devices?place=nowhere", headers=world.H)
    assert r.status_code == 400 and "no place" in r.json()["detail"]
