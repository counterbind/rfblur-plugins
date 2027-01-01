import base64, json, socket, time
import pytest
from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config

pytest.importorskip("meshtastic")
from rfdrv_lora_sdr.lora_sdr import frame_to_packet, parse_conn, read_frame
from rfdrv_meshtastic_mqtt.meshtastic_mqtt import channel_hash, crypt
from rfblur.drivers.base import RadioError
from conftest import DroppingSource, garbage, wait_until

H = {"Authorization": "Bearer tok"}
OPEN = {"name": "LongFast", "key": base64.b64decode("AQ==")}
PRIVATE = {"name": "Hikers", "key": bytes(range(32))}


def frame(text, sender=0x0A0B0C0D, pid=0x11223344, chan=OPEN, to=0xFFFFFFFF, hop_limit=2, hop_start=3):
    """A text message as a LoRa frame on the air: the 16-byte header, then the encrypted protobuf."""
    from meshtastic.protobuf import mesh_pb2, portnums_pb2
    data = mesh_pb2.Data(portnum=portnums_pb2.PortNum.TEXT_MESSAGE_APP, payload=text.encode()).SerializeToString()
    head = to.to_bytes(4, "little") + sender.to_bytes(4, "little") + pid.to_bytes(4, "little") + bytes([hop_limit | (hop_start << 5), channel_hash(chan["name"], chan["key"]), 0, 0])
    return head + crypt(chan["key"], pid, sender, data)


def test_frames_are_read_and_decrypted():
    assert parse_conn("sdr:udp:20000") == ("udp", "", 20000) and parse_conn("sdr:tcp:10.0.0.5:7000") == ("tcp", "10.0.0.5", 7000) and parse_conn("sdr:zmq:tcp://127.0.0.1:20000") == ("zmq", "127.0.0.1", 20000)
    with pytest.raises(RadioError):
        parse_conn("sdr:udp:0")
    f = frame("hello from the air")
    assert read_frame(f)[0] == f and read_frame(f.hex().encode())[0] == f                                  # raw bytes, or the same as hexadecimal text
    assert read_frame(json.dumps({"payload": f.hex(), "rssi": -97, "snr": 6.5}).encode()) == (f, -97, 6.5)
    assert read_frame(b"short") is None and read_frame(b"{not json") is None
    p = frame_to_packet(f, [OPEN], rssi=-97, snr=6.5)
    assert p["decoded"]["text"] == "hello from the air" and p["from"] == 0x0A0B0C0D and p["hopLimit"] == 2 and p["hopStart"] == 3 and p["rxSnr"] == 6.5 and p["viaMqtt"] is False
    secret = frame("for hikers only", chan=PRIVATE, pid=7)
    assert "decoded" not in frame_to_packet(secret, [OPEN])                                                # no key for it: kept as encrypted
    assert frame_to_packet(secret, [OPEN, PRIVATE])["decoded"]["text"] == "for hikers only"
    assert frame_to_packet(secret, [OPEN, PRIVATE])["channel"] == 1


def test_an_sdr_radio_hears_but_never_sends(tmp_path):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        c.post("/api/kinds/lora-sdr", json={}, headers=H)
        r = c.post("/api/radios", json={"protocol": "lora-sdr", "conn": "sdr:udp:%d" % port, "label": "Roof SDR", "options": {"channels": [{"name": "LongFast", "key_b64": "AQ=="}]}}, headers=H).json()
        rid = r["id"]
        assert rid.startswith("sd")
        end = time.time() + 15
        while time.time() < end and next(x for x in c.get("/api/radios", headers=H).json() if x["id"] == rid)["status"]["state"] != "connected":
            time.sleep(0.1)
        out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for i in range(8):
            out.sendto(json.dumps({"payload": frame("heard by the SDR", pid=100 + i).hex(), "rssi": -101, "snr": -3.5}).encode(), ("127.0.0.1", port))
            out.sendto(frame("secret", chan=PRIVATE, pid=200 + i), ("127.0.0.1", port))
            time.sleep(0.2)
            msgs = [m for m in c.get("/api/radios/%s/messages" % rid, headers=H).json() if m.get("text") == "heard by the SDR"]
            if msgs:
                break
        assert msgs and msgs[0]["direction"] == "rx" and msgs[0]["from_id"] == "!0a0b0c0d" and msgs[0]["snr"] == -3.5
        assert not [m for m in c.get("/api/radios/%s/messages" % rid, headers=H).json() if m.get("text") == "secret"]
        assert c.post("/api/radios/%s/messages" % rid, json={"text": "no"}, headers=H).status_code in (400, 409)            # it only listens
        assert [ch["name"] for ch in c.get("/api/radios/%s/channels" % rid, headers=H).json()] == ["LongFast"]


def test_an_unexpected_error_is_said_and_the_listener_tries_again(monkeypatch):
    import rfdrv_lora_sdr.lora_sdr as L
    states, calls = [], []
    d = L.LoraSdrDriver.__new__(L.LoraSdrDriver)
    d.kind, d.port, d.alive = "udp", 0, True
    d.set_state = lambda st, err="": states.append((st, err))
    said = []
    d.emit = lambda kind, data=None: said.append((kind, data))
    def boom(*a, **k):
        calls.append(1)
        if len(calls) >= 2:
            d.alive = False
        raise ValueError("a stand-in for a ZeroMQ error")
    monkeypatch.setattr(L.socket, "socket", boom)
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    d._listen()
    assert len(calls) == 2 and states[0][0] == "error" and states[0][1].startswith("The data could not be read. Trying again in ")
    assert [x["text"] for k, x in said if k == "log" and "stand-in" in x["text"]]              # the technical text: in the log


def test_text_that_is_not_a_frame_makes_no_node():
    """a decoder's status line and a JSON payload that is not hex were read as raw frames (made-up
    nodes such as !203a6773), and JSON nested 20,000 deep took the radio down."""
    from rfdrv_lora_sdr.lora_sdr import read_frame
    for line in (b"rx msg: CRC error, dropping frame of 42 bytes", b"z" * 40, b'{"payload": {"nested": [1, 2, 3]}, "rssi": -90}',
                 b"[" * 20000 + b"]" * 20000, b"{" + b'"a":[' * 20000):
        assert read_frame(line) is None
    frame = bytes.fromhex("ffffffff" "dd33b060" "01020304" "6300" "0000") + b"\x99" * 20
    assert read_frame(frame.hex().encode())[0] == frame and read_frame(json.dumps({"payload": frame.hex(), "rssi": -80}).encode())[1] == -80
    assert read_frame(frame)[0] == frame


def _start(conn):
    import rfdrv_lora_sdr.lora_sdr as L
    ev = []
    d = L.LoraSdrDriver(conn, lambda kind, data=None: ev.append((kind, data)), {"channels": [{"name": "LongFast", "key_b64": "AQ=="}]})
    d.start()
    return d, ev


def _texts(ev):
    return [f["text"] for k, x in ev if k == "packet" for f in x.get("facts") or [] if f["fact"] == "message"]


def _states(ev):
    return [(x["state"], x["error"]) for k, x in ev if k == "status"]


def test_a_signal_figure_that_cannot_be_is_left_out_and_the_frame_is_kept():
    """A decoder's line with an RSSI of 1e300 (or infinite, or not a number) raised while the figure was put into the
    packet, and the frame was lost with it. Now the frame is kept without the figure."""
    f = frame("still heard")
    for rssi, snr in ((1e300, 6.5), (float("inf"), float("nan")), (-1e12, 1e12), (2 ** 40, -2 ** 40), (float("nan"), 3.0), (True, False), ("-90", [1])):
        p = frame_to_packet(f, [OPEN], rssi=rssi, snr=snr)
        assert p["decoded"]["text"] == "still heard" and "rxRssi" not in p, (rssi, snr)
        assert p.get("rxSnr") in (None, 6.5, 3.0)
    p = frame_to_packet(f, [OPEN], rssi=-97.6, snr=-12.25)
    assert p["rxRssi"] == -97 and p["rxSnr"] == -12.25
    # through the driver: the message arrives, with no figure
    import rfdrv_lora_sdr.lora_sdr as L
    ev = []
    d = L.LoraSdrDriver("sdr:udp:1", lambda kind, data=None: ev.append((kind, data)), {})
    d.chans, d.heard, d.unread = [OPEN], 0, 0
    d._take(('{"payload": "%s", "rssi": 1e300, "snr": 1e999}' % frame("with a wild figure", pid=77).hex()).encode())
    assert _texts(ev) == ["with a wild figure"] and not [x for k, x in ev if k == "log"]
    pkt = next(x for k, x in ev if k == "packet")
    assert pkt.get("rssi") is None and pkt.get("snr") is None


def test_a_decoder_that_drops_the_link_now_and_then_is_back_within_seconds_and_one_that_cannot_be_reached_is_tried_less_often(monkeypatch):
    import rfdrv_lora_sdr.lora_sdr as L
    monkeypatch.setattr(L, "RETRY_S", (0.2, 5), raising=False)
    src = DroppingSource(lambda n: frame("drop %d" % n, pid=500 + n).hex().encode() + b"\n", hold_s=0.2)
    d, ev = _start("sdr:tcp:127.0.0.1:%d" % src.port)
    try:
        assert wait_until(lambda: len(src.times) >= 9, 12), len(src.times)
    finally:
        d.stop()
        src.close()
    assert max(b - a for a, b in zip(src.times, src.times[1:])) < 1.5 and len(_texts(ev)) >= 8
    errors = [e for st, e in _states(ev) if st == "error"]
    assert errors and all(e.startswith("The decoder closed the connection. Trying again in ") for e in errors), errors
    monkeypatch.setattr(L, "RETRY_S", (2, 60), raising=False)
    waits = []

    class Slow(L.Backoff):
        def next(self):
            waits.append(super().next())
            d.alive = len(waits) < 8
            return 0
    monkeypatch.setattr(L, "Backoff", Slow)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()      # nothing listens there
    ev = []
    d = L.LoraSdrDriver("sdr:tcp:127.0.0.1:%d" % port, lambda kind, data=None: ev.append((kind, data)), {})
    d.kind, d.host, d.port = parse_conn(d.conn)
    d.alive = True
    d._listen()
    for wait, most in zip(waits, (2, 4, 8, 16, 32, 60, 60, 60)):
        assert most * 0.75 <= wait <= most, waits
    errors = [e for st, e in _states(ev) if st == "error"]
    assert errors and all(e.startswith("The connection was refused. Trying again in ") for e in errors), errors
    assert [x["text"] for k, x in ev if k == "log" and "ConnectionRefusedError" in x["text"]]


def test_noise_cut_frames_and_very_long_lines_never_end_the_listening_and_the_next_frame_is_read():
    good = frame("after the noise", pid=900).hex().encode() + b"\n"
    odd = [b'{"payload": "%s", "rssi": NaN, "snr": Infinity}\n' % frame("x", pid=901).hex().encode(), b'{"payload": "zz"}\n', b'{"payload": 5, "rssi": {}}\n',
           frame("cut", pid=902).hex().encode()[:21] + b"\n", b"ff" * 300 + b"\n", b"00" * 16 + b"\n", b"ff" * 17 + b"\n"]
    for seed in (1, 2):
        src = DroppingSource(b"".join(garbage(seed, good)) + b"\n" + b"".join(odd) + good, hold_s=5)
        d, ev = _start("sdr:tcp:127.0.0.1:%d" % src.port)
        try:
            assert wait_until(lambda: "after the noise" in _texts(ev), 10), seed
            assert d.state == "connected" and len(src.times) == 1 and not [e for st, e in _states(ev) if st == "error"]
        finally:
            d.stop()
            src.close()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    d, ev = _start("sdr:udp:%d" % port)
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        for piece in garbage(3, good, big=4000) + odd:
            out.sendto(piece[:60000], ("127.0.0.1", port))
        end = time.time() + 5
        while time.time() < end and "after the noise" not in _texts(ev):
            out.sendto(good, ("127.0.0.1", port))
            time.sleep(0.1)
        assert "after the noise" in _texts(ev) and d.state == "connected" and not [e for st, e in _states(ev) if st == "error"]
    finally:
        d.stop()
