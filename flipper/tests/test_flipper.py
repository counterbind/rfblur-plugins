"""The Flipper Zero plugin: its program on its own (bytes in, text out, lines back) and its server part against a stand-in for rfblur's side
(no Flipper, no rfbind, no network)."""
import os, sys, threading

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from workers import cli                                                                # noqa: E402
import server as SERVER                                                                # noqa: E402


class Stream:
    def __init__(self, chunks):
        self.chunks, self.sent = list(chunks), []

    def recv(self, n):
        return self.chunks.pop(0) if self.chunks else b""

    def sendall(self, data):
        self.sent.append(data)


class Host:
    def __init__(self, can_send=True):
        self.said, self.fn, self.can_send = [], None, can_send

    def on(self, fn):
        self.fn = fn

    def say(self, msg):
        self.said.append(msg)


def test_the_program_passes_text_on_in_pieces_and_keeps_a_split_character_whole():
    euro = "€".encode()
    h, s = Host(), Stream([b"hello " + euro[:1], euro[1:] + b" there\r\n", b"x" * 3000])
    cli.run(s, h)
    text = "".join(m["o"] for m in h.said if "o" in m)
    assert text == "hello € there\r\n" + "x" * 3000 and h.said[0] == {"note": "connected"}
    assert all(len(m["o"]) <= cli.PIECE for m in h.said if "o" in m)


def test_the_program_writes_what_it_is_told_and_says_so_when_it_may_not_send():
    h, s = Host(), Stream([])
    cli.run(s, h)
    h.fn({"v": 1, "data": {"in": "device_info\r"}})
    h.fn({"v": 1, "data": {"in": 5}})
    h.fn({"v": 1, "data": "x"})
    assert s.sent == [b"device_info\r"]
    h2, s2 = Host(can_send=False), Stream([])
    cli.run(s2, h2)
    h2.fn({"v": 1, "data": {"in": "x\r"}})
    assert s2.sent == [] and "Nothing can be sent" in h2.said[-1]["note"]


def test_colour_codes_line_ends_and_backspaces_become_plain_text():
    assert SERVER.tidy("\x1b[32mok\x1b[0m\r\nab\x08c\rd\x07") == "ok\nac\nd"


def test_which_lines_put_the_flipper_on_the_air():
    for line in ("subghz tx_from_file /ext/subghz/a.sub", "SubGhz tx 1 433920000", "ir universal tv Power", "ir tx NEC 1 2", "rfid emulate EM4100 1", "rfid raw_emulate /ext/x.raw", "nfc emulate", "subghz chat 433920000"):
        assert SERVER.on_air(line), line
    for line in ("subghz rx 433920000", "ir rx", "ir universal list tv", "device_info", "storage list /ext/subghz", "rfid read", "?"):
        assert not SERVER.on_air(line), line


class Ctx:
    def __init__(self):
        self.router, self.audits, self.said, self.listeners, self.accept = APIRouter(), [], [], {}, True
        self.fs = [{"id": "f1", "kind": "flipper.cli", "label": "Flipper Pixel", "state": "running", "error": "", "mine": False}]
        self.role = "admin"

    def need(self, role):
        from fastapi import HTTPException
        order = ["viewer", "operator", "admin"]

        def dep():
            if order.index(self.role) < order.index(role):
                raise HTTPException(403, "Not allowed.")
            return {"name": "pat", "role": self.role}
        from fastapi import Depends
        return Depends(dep)

    def on_feed(self, kind, fn):
        self.listeners[kind] = fn

    def feeds(self):
        return self.fs

    def feed_say(self, fid, msg):
        self.said.append((fid, msg))
        return self.accept

    def audit(self, text, who=None):
        self.audits.append(text)


@pytest.fixture
def world():
    ctx = Ctx()
    SERVER.setup(ctx)
    app = FastAPI()
    app.include_router(ctx.router)
    return ctx, TestClient(app)


def hear(ctx, text, fid="f1"):
    ctx.listeners["cli"]({"v": 1, "from": "worker", "kind": "flipper.cli", "feed": fid, "t": 1.0, "data": {"o": text}})


def test_output_is_kept_and_read_from_where_the_page_left_off(world):
    ctx, c = world
    hear(ctx, "Welcome\r\n>: ")
    a = c.get("/api/p/flipper/output").json()
    assert a["text"] == "Welcome\n>: " and a["end"] == 11 and not a["lost"]
    hear(ctx, "device_info\r\nname: Pixel\r\n")
    b = c.get("/api/p/flipper/output?since=%d" % a["end"]).json()
    assert b["text"] == "device_info\nname: Pixel\n" and b["end"] == 11 + len(b["text"])
    hear(ctx, "y" * (SERVER.KEEP + 10))
    assert c.get("/api/p/flipper/output?since=3").json()["lost"] is True
    ctx.listeners["cli"]({"v": 1, "from": "worker", "feed": "f1", "data": {"event": "restarted"}})     # a worker cannot speak as rfblur
    assert c.get("/api/p/flipper/state").json()["feeds"][0]["note"] == ""


def test_a_line_is_recorded_then_sent_and_one_that_transmits_needs_a_confirmation(world):
    ctx, c = world
    assert c.post("/api/p/flipper/send", json={"line": "device_info"}).status_code == 200
    assert ctx.said == [("f1", {"in": "device_info\r"})] and ctx.audits == ["Flipper Flipper Pixel: device_info"]
    r = c.post("/api/p/flipper/send", json={"line": "subghz tx_from_file /ext/subghz/gate.sub"})
    assert r.status_code == 409 and "transmit" in r.json()["detail"] and len(ctx.said) == 1 and len(ctx.audits) == 1
    assert c.post("/api/p/flipper/send", json={"line": "subghz tx_from_file /ext/subghz/gate.sub", "confirm": True}).status_code == 200
    assert ctx.audits[-1].startswith("Flipper Flipper Pixel: TRANSMITS: subghz tx_from_file")
    for bad in ({"line": ""}, {"line": "a\rb"}, {"line": "x" * 401}, {"line": 5}, {}):
        assert c.post("/api/p/flipper/send", json=bad).status_code == 400
    assert c.post("/api/p/flipper/key", json={"key": "ctrl-c"}).status_code == 200 and ctx.said[-1] == ("f1", {"in": "\x03"})
    assert c.post("/api/p/flipper/key", json={"key": "f5"}).status_code == 400


def test_nothing_is_sent_when_the_program_is_not_running_when_it_is_dropped_or_by_someone_who_is_not_an_administrator(world):
    ctx, c = world
    ctx.accept = False
    assert c.post("/api/p/flipper/send", json={"line": "uptime"}).status_code == 429
    ctx.accept, ctx.fs[0]["state"] = True, "error"
    n = len(ctx.said)
    assert c.post("/api/p/flipper/send", json={"line": "uptime"}).status_code == 409 and len(ctx.said) == n
    ctx.fs[0]["state"], ctx.role = "running", "operator"
    assert c.post("/api/p/flipper/send", json={"line": "uptime"}).status_code == 403
    assert c.get("/api/p/flipper/output").status_code == 403
    s = c.get("/api/p/flipper/state").json()
    assert s["may_send"] is False and s["feeds"][0]["label"] == "Flipper Pixel"
    ctx.role, ctx.fs = "admin", []
    assert c.post("/api/p/flipper/send", json={"line": "uptime"}).status_code == 404
