"""The given devices demo, with stand-in hardware (a pseudo-terminal for the sensor, a fake output line for the relay): through rfblur's own
device code, in both ways a plugin can run (inside rfblur, and in its own process). Nothing here touches real hardware."""
import asyncio, json, os, pty, signal, time

import pytest
from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config
from rfblur.core import hw

H = {"Authorization": "Bearer tok"}
PW = "a long password 1234"
ID = "device-demo"


class Line:
    def __init__(self, initial):
        self.value, self.history, self.closed = initial, [], False

    def get(self):
        return self.value

    def set(self, v):
        self.value = v
        self.history.append(v)

    def watch(self, cb):
        pass

    def close(self):
        self.closed = True


class Kernel(hw.Kernel):
    def __init__(self):
        self.lines = []

    def gpio_line(self, chip, line, direction, active_low, initial, safe=None):
        l = Line(initial)
        self.lines.append(l)
        return l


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
    dev = tmp_path / "dev"
    (dev / "serial/by-id").mkdir(parents=True)
    (dev / "gpiochip0").write_text("")
    master, slave = pty.openpty()
    (dev / "serial/by-id/usb-Test_Sensor-if00").symlink_to(os.ttyname(slave))
    app = create_app(Config(data_dir=str(tmp_path / "data"), demo=True, token="tok"))
    with TestClient(app) as c:
        assert c.post("/api/accounts", json={"name": "op", "role": "operator", "password": PW}, headers=H).status_code == 200
        tok = app.state.auth.login("op", PW)
        devices = app.state.phost.sockets.devices
        devices.machine, devices.kernel = hw.Machine(str(dev), str(tmp_path / "sys")), Kernel()
        app.state.phost.entries[ID].trust = "official" if request.param == "inside" else "unchecked"
        r = c.put("/api/plugins/v2/" + ID, json={"enabled": True, "optional": []}, headers=H)
        assert r.status_code == 200 and r.json()["enabled"], r.text
        if request.param == "own process":
            assert wait(lambda: (app.state.plugin_procs.procs.get(ID) or type("P", (), {"ready": type("E", (), {"is_set": lambda s: False})()})()).ready.is_set()), "the plugin did not start"
        w = type("W", (), {})()
        w.c, w.app, w.dev, w.kernel, w.master = c, app, devices, devices.kernel, master
        w.cookie = {"Cookie": "cb_session=" + tok, "Origin": "http://testserver"}
        w.dark = {"on": False}
        app.state.phost.providers["dark"] = lambda: w.dark["on"]
        yield w
    os.close(master)


def give(w, name, body):
    if name == "sensor" and "transmits" not in body:
        body = dict(body, transmits=False)          # a serial sensor: the administrator answers "Can this make a radio transmit?" with No
    r = w.c.put("/api/plugins/v2/%s/devices/%s" % (ID, name), json=body, headers=H)
    assert r.status_code == 200, r.text


def go_dark(w, on=True):
    w.dark["on"] = on
    asyncio.run(w.dev.dark(on))


def state(w):
    """The page's live socket, once the plugin is ready: its first message."""
    last = None
    for _ in range(100):
        try:
            with w.c.websocket_connect("/api/p/%s/ws/live" % ID, headers=w.cookie) as s:
                return json.loads(s.receive()["text"])
        except Exception as e:
            last = e
            time.sleep(0.1)
    raise AssertionError("the socket never opened: %r" % last)


def test_the_sensor_lines_reach_the_page_once_the_device_is_given(world):
    assert "Not open" in state(world)["notes"]["sensor"] or "No device" in state(world)["notes"]["sensor"]
    give(world, "sensor", {"id": "/dev/serial/by-id/usb-Test_Sensor-if00"})
    wait(lambda: state(world)["notes"]["sensor"] == "Open.")
    os.write(world.master, b"21.5 C\n22.0 C\n")
    got = wait(lambda: [l["text"] for l in state(world)["lines"]] == ["21.5 C", "22.0 C"])
    assert got, state(world)


def test_the_relay_switches_the_given_line_and_dark_puts_it_off_and_closes_it(world):
    give(world, "relay", {"chip": "/dev/gpiochip0", "line": 17, "purpose": "switches"})
    with world.c.websocket_connect("/api/p/%s/ws/live" % ID, headers=world.cookie) as s:
        s.send_text(json.dumps({"on": True}))
        assert wait(lambda: world.kernel.lines and world.kernel.lines[0].value == 1)
    line = world.kernel.lines[0]
    go_dark(world)
    assert line.value == 0 and line.closed                                      # the safe level, then closed
    with world.c.websocket_connect("/api/p/%s/ws/live" % ID, headers=world.cookie) as s:
        s.send_text(json.dumps({"on": True}))
        time.sleep(0.5)
    assert line.history[-1] == 0 and len(world.kernel.lines) == 1                # nothing opened it again while dark
    go_dark(world, False)


def test_taking_the_relay_back_closes_it_at_once_and_it_is_not_opened_again(world):
    give(world, "relay", {"chip": "/dev/gpiochip0", "line": 17, "purpose": "switches"})
    with world.c.websocket_connect("/api/p/%s/ws/live" % ID, headers=world.cookie) as s:
        s.send_text(json.dumps({"on": True}))
        assert wait(lambda: world.kernel.lines)
    assert world.c.delete("/api/plugins/v2/%s/devices/relay" % ID, headers=H).status_code == 200
    assert world.kernel.lines[0].closed and world.kernel.lines[0].value == 0
    assert "No device" in state(world)["notes"]["relay"] or state(world)["relay"] is None


def test_the_action_declares_that_it_switches_something_physical(world):
    row = next(p for p in world.c.get("/api/plugins/v2", headers=H).json()["plugins"] if p["id"] == ID)
    assert [d["name"] for d in row["devices"]] == ["sensor", "relay"] and row["devices"][1]["sends"] is True
    acts = world.c.get("/api/actions", headers=H)
    if acts.status_code == 200:
        listed = [a for a in (acts.json().get("actions") if isinstance(acts.json(), dict) else acts.json()) if a.get("plugin") == ID]
        assert listed and "actuates" in listed[0]["effects"]
