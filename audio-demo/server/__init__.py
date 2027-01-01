"""Given sound devices demo (interface 3): measures the level of the sound card an administrator gave this plugin as `mic`, and plays a
short test tone on the one given as `speaker`. The plugin names its cards and never says which: rfblur opens what was given, converts to
PCM s16le at the rate the manifest asks, and ends the stream at once when the card is unplugged or taken back. Nothing is recorded."""
import json
import math
import struct
import threading

from rfblur.plugin_api import DeviceError

RATE = 16000


def tone(seconds=0.6, hz=440):
    n = int(RATE * seconds)
    return b"".join(struct.pack("<h", int(9000 * math.sin(2 * math.pi * hz * i / RATE))) for i in range(n))


class Demo:
    def __init__(self, ctx):
        self.ctx, self.mic, self.speaker = ctx, None, None
        self.note = {"mic": "Not open.", "speaker": "Not open."}
        self.stop = threading.Event()

    def open(self, name):
        try:
            h = self.ctx.sound_open(name)
            self.note[name] = "Open."
            return h
        except DeviceError as e:
            self.note[name] = str(e)
            return None

    def listen(self):
        """Read and drop what comes in, so the level meter has something to measure."""
        while not self.stop.is_set():
            if self.mic is None:
                self.mic = self.open("mic")
                if self.mic is None:
                    self.stop.wait(2)
                    continue
            try:
                self.mic.read(RATE // 10, 1.0)
            except DeviceError as e:
                self.note["mic"], self.mic = str(e), None
                self.stop.wait(2)

    def play(self):
        if self.speaker is None:
            self.speaker = self.open("speaker")
        if self.speaker is None:
            return False
        try:
            self.speaker.write(tone())
            return True
        except DeviceError as e:
            self.note["speaker"], self.speaker = str(e), None
            return False

    def state(self):
        db = None
        if self.mic is not None:
            try:
                db = self.mic.level()["in"]
            except DeviceError as e:
                self.note["mic"], self.mic = str(e), None
        return {"db": db, "notes": dict(self.note)}


def setup(ctx):
    d = Demo(ctx)
    ctx.on_device_change(lambda ev: setattr(d, "mic" if ev.get("name") == "mic" else "speaker", None))

    def live(conn):
        done = threading.Event()

        def push():
            while not done.is_set():
                try:
                    conn.send(json.dumps(d.state()))
                except Exception:
                    return
                done.wait(0.5)

        threading.Thread(target=push, daemon=True, name="audio-demo-live").start()
        try:
            while True:
                msg = conn.receive()
                if msg is None:
                    break
                if '"tone"' in str(msg):
                    d.play()
        finally:
            done.set()

    ctx.socket("live", live)
    ctx.on_start(lambda: (d.stop.clear(), threading.Thread(target=d.listen, daemon=True, name="audio-demo").start()))
    ctx.on_stop(d.stop.set)
