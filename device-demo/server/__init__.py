"""Given devices demo (interface 3): reads lines from the serial device an administrator gave this plugin as `sensor`, and switches
the output line given as `relay`. The plugin names its devices and never says where they are: rfblur opens what was given, relays it,
puts the relay in its safe state and closes it while dark, and closes everything at once when the administrator takes a device back.
Nothing is decoded beyond one line of text and nothing is kept."""
import json
import threading
import time

from rfblur.plugin_api import DeviceError


class Demo:
    def __init__(self, ctx):
        self.ctx, self.lock = ctx, threading.Lock()
        self.sensor, self.relay, self.lines, self.stop = None, None, [], threading.Event()
        self.note = {"sensor": "Not open.", "relay": "Not open."}

    def attempt(self, name):
        """Open a device if it is given, present and free; say in plain words why not when it is not."""
        try:
            h = self.ctx.device_open(name)
            self.note[name] = "Open."
            return h
        except DeviceError as e:
            self.note[name] = str(e)
        return None

    def read_loop(self):
        buf = b""
        while not self.stop.is_set():
            if self.sensor is None:
                self.sensor = self.attempt("sensor")
                if self.sensor is None:
                    self.stop.wait(2)
                    continue
            try:
                data = self.sensor.read(256, 1.0)
            except DeviceError as e:                  # unplugged, taken back, or dark: said once, tried again later
                self.note["sensor"], self.sensor = str(e), None
                self.stop.wait(2)
                continue
            buf += data or b""
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                with self.lock:
                    self.lines = (self.lines + [{"t": time.time(), "text": line.decode("utf-8", "replace").strip()[:200]}])[-50:]

    def set_relay(self, on):
        if self.relay is None:
            self.relay = self.attempt("relay")
        if self.relay is None:
            raise DeviceError("not_present", self.note["relay"])
        try:
            return self.relay.set(1 if on else 0)
        except DeviceError as e:
            self.note["relay"], self.relay = str(e), None
            raise

    def state(self):
        value = None
        if self.relay is not None:
            try:
                value = self.relay.get()
            except DeviceError as e:
                self.note["relay"], self.relay = str(e), None
        with self.lock:
            return {"lines": list(self.lines), "relay": value, "notes": dict(self.note)}


def setup(ctx):
    d = Demo(ctx)
    ctx.on_device_change(lambda ev: setattr(d, "relay", None) if ev.get("name") == "relay" else None)
    ctx.action("relay_set", lambda on: {"relay": d.set_relay(bool(on))})

    def live(conn):
        """One page: its state every second, and a request to switch the relay when it asks."""
        done = threading.Event()

        def push():
            while not done.is_set():
                try:
                    conn.send(json.dumps(d.state()))
                except Exception:
                    return
                done.wait(1.0)

        threading.Thread(target=push, daemon=True, name="device-demo-live").start()
        try:
            while True:
                msg = conn.receive()
                if msg is None:
                    break
                try:
                    d.set_relay(bool(json.loads(msg).get("on")))
                except (DeviceError, ValueError):
                    pass                                   # the page shows the reason from the next state
        finally:
            done.set()

    ctx.socket("live", live)
    ctx.on_start(lambda: (d.stop.clear(), threading.Thread(target=d.read_loop, daemon=True, name="device-demo").start()))
    ctx.on_stop(d.stop.set)
