"""A radio that stops taking what it is handed, against a stand-in Meshtastic radio on the network: a small server on
127.0.0.1 that speaks the radio's protocol (its start-up answers, a queue report for every packet) and can be told to
stop reading, to stop answering, or to send noise. The real Meshtastic library talks to it."""
import socket, struct, threading, time

import pytest

pytest.importorskip("meshtastic")
from meshtastic.protobuf import channel_pb2, mesh_pb2, portnums_pb2          # noqa: E402
from rfdrv_meshtastic import meshtastic_driver as MD                             # noqa: E402
from rfblur.drivers.base import RadioError                                       # noqa: E402
from conftest import garbage, wait_until                                         # noqa: E402

NUM = 0x0A0B0C0D


def framed(msg):
    b = msg.SerializeToString()
    return bytes([0x94, 0xC3, len(b) >> 8, len(b) & 0xFF]) + b


class Radio:
    """The stand-in. reading: whether it takes what is written to it; free: the places it reports free in its queue
    (None: it reports nothing); heard: the packets it was handed."""

    def __init__(self, free=16, rcvbuf=None):
        self.free, self.reading, self.heard, self.open, self.conn, self.beats = free, True, [], True, None, 0
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if rcvbuf:
            self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def stop_reading(self):
        self.reading = False
        time.sleep(0.2)                          # (a read already begun is over)

    def say(self, msg):
        self.conn.sendall(msg if isinstance(msg, bytes) else framed(msg))

    def text(self, words, pid, frm=0x11223344):
        p = mesh_pb2.MeshPacket(to=0xFFFFFFFF, id=pid, channel=0, rx_time=int(time.time()), hop_limit=3)
        setattr(p, "from", frm)
        p.decoded.portnum = portnums_pb2.PortNum.TEXT_MESSAGE_APP
        p.decoded.payload = words.encode()
        return mesh_pb2.FromRadio(packet=p)

    def _serve(self):
        while self.open:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conn = c
            c.settimeout(0.05)
            buf = b""
            while self.open:
                if not self.reading:
                    time.sleep(0.05)
                    continue
                try:
                    data = c.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                buf += data
                while True:
                    at = buf.find(b"\x94\xc3")                                   # (the library wakes the radio with other bytes first)
                    buf = buf[at:] if at >= 0 else buf[-1:]
                    if at < 0 or len(buf) < 4 or len(buf) < 4 + (buf[2] << 8 | buf[3]):
                        break
                    n = buf[2] << 8 | buf[3]
                    msg, buf = mesh_pb2.ToRadio.FromString(buf[4:4 + n]), buf[4 + n:]
                    try:
                        self._answer(msg)
                    except OSError:
                        pass

    def _answer(self, msg):
        if msg.want_config_id:
            me = mesh_pb2.NodeInfo(num=NUM, user=mesh_pb2.User(id="!%08x" % NUM, long_name="Stand-in radio", short_name="STND"))
            for one in (mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=NUM)), mesh_pb2.FromRadio(node_info=me),
                        mesh_pb2.FromRadio(channel=channel_pb2.Channel(index=0, role=channel_pb2.Channel.Role.PRIMARY)),
                        mesh_pb2.FromRadio(config_complete_id=msg.want_config_id)):
                self.say(one)
        elif msg.HasField("packet"):
            self.heard.append(msg.packet)
            if self.free is not None:
                self.say(mesh_pb2.FromRadio(queueStatus=mesh_pb2.QueueStatus(res=0, free=self.free, maxlen=16, mesh_packet_id=msg.packet.id)))
        elif msg.HasField("heartbeat"):
            self.beats += 1
            if self.free is not None:
                self.say(mesh_pb2.FromRadio(queueStatus=mesh_pb2.QueueStatus(res=0, free=self.free, maxlen=16)))

    def close(self):
        self.open = False
        for s in (self.conn, self.srv):
            try:
                s.close()
            except Exception:
                pass


@pytest.fixture
def linked(monkeypatch):
    """(driver, stand-in radio, events, process ends asked for): connected, with no pause between texts."""
    made = []

    def link(**radio):
        r = Radio(**radio)
        ev, ended = [], []
        monkeypatch.setattr(MD.os, "_exit", lambda code: ended.append(code))
        monkeypatch.setattr(MD.MeshtasticDriver, "PACE", dict(MD.MeshtasticDriver.PACE, text=0))
        d = MD.MeshtasticDriver("tcp:127.0.0.1:%d" % r.port, lambda kind, data=None: ev.append((kind, data)), {})
        d.start()
        made.append((d, r))
        assert wait_until(lambda: d.state == "connected", 20), [x for k, x in ev if k == "status"]
        return d, r, ev, ended
    yield link
    for d, r in made:
        d.stop()
        r.close()


def timed(fn, most):
    """(what fn gave or raised, seconds taken); (None, None) when it had not come back after `most` seconds."""
    out = []

    def run():
        began = time.time()
        try:
            got = fn()
        except Exception as e:
            got = e
        out.append((got, time.time() - began))
    threading.Thread(target=run, daemon=True).start()
    wait_until(lambda: out, most)
    return out[0] if out else (None, None)


def states(ev):
    return [(x["state"], x["error"]) for k, x in ev if k == "status"]


def test_a_radio_that_stops_reading_refuses_the_send_in_seconds_and_is_shown_as_it_is_until_it_answers(linked, monkeypatch):
    """The radio library waits without limit for a free place in the radio's queue. A radio that stopped reading never
    reported one, so some sends later one send waited for good and, as calls go one at a time, so did every call after
    it. Now the send is refused after a few seconds, later calls are answered at once, the radio is not shown as
    connected, and it is again once it answers."""
    monkeypatch.setattr(MD.MeshtasticDriver, "QUEUE_WAIT_S", 1.0, raising=False)
    monkeypatch.setattr(MD.MeshtasticDriver, "PROBE_S", 0.3, raising=False)
    d, radio, ev, ended = linked(free=3)
    assert d.send_text("one")["packet_id"] and wait_until(lambda: len(radio.heard) == 1)
    assert wait_until(lambda: d.iface.queueStatus is not None and d.iface.queueStatus.free == 3, 5)
    radio.stop_reading()                                                              # it reads nothing more, and reports nothing
    for words in ("two", "three", "four"):                                            # the places it last reported free are used up
        got, took = timed(lambda: d.send_text(words), 5)
        assert isinstance(got, dict) and took < 2, (words, got, took)
    got, took = timed(lambda: d.send_text("five"), 8)
    assert isinstance(got, RadioError) and str(got) == "The radio is not taking messages." and 0.9 <= took < 4, (got, took)
    assert d.state == "error" and d.error == "The radio is not taking messages."      # not shown as connected
    for call in (lambda: d.send_text("six"), d.channels, d.settings, lambda: d.set_channel(1, "Hikers", "AQ=="), lambda: d.action("reboot")):
        got, took = timed(call, 5)                                                    # every later call is answered at once
        assert isinstance(got, RadioError) and str(got) == "The radio is not taking messages." and took < 0.5, (got, took)
    assert not [k for k, v in d.iface.queue.items() if v]                             # the refused text does not go out later, unasked
    radio.reading = True                                                              # it reads again, and answers
    assert wait_until(lambda: d.state == "connected", 10), states(ev)
    assert not ended
    got, took = timed(lambda: d.send_text("seven"), 5)
    assert isinstance(got, dict) and wait_until(lambda: radio.heard and radio.heard[-1].decoded.payload == b"seven", 5)
    assert b"five" not in [p.decoded.payload for p in radio.heard] and b"six" not in [p.decoded.payload for p in radio.heard]


def test_a_radio_that_never_answers_again_is_connected_afresh(linked, monkeypatch):
    monkeypatch.setattr(MD.MeshtasticDriver, "QUEUE_WAIT_S", 0.5, raising=False)
    monkeypatch.setattr(MD.MeshtasticDriver, "PROBE_S", 0.2, raising=False)
    monkeypatch.setattr(MD.MeshtasticDriver, "GIVE_UP_S", 1.5, raising=False)
    d, radio, ev, ended = linked(free=1)
    d.send_text("one")
    assert wait_until(lambda: len(radio.heard) == 1 and d.iface.queueStatus is not None and d.iface.queueStatus.free == 1, 5)
    radio.stop_reading()
    assert isinstance(timed(lambda: d.send_text("two"), 5)[0], dict)
    got, took = timed(lambda: d.send_text("three"), 8)
    assert isinstance(got, RadioError) and str(got) == "The radio is not taking messages."
    assert wait_until(lambda: ended, 10) and ended == [3]                             # the process ends with the reason said: rfblur starts a new one
    assert states(ev)[-1] == ("error", "The radio is not taking messages.")


def test_a_write_the_radio_does_not_take_fails_in_seconds_instead_of_holding_the_radio_for_good(linked, monkeypatch):
    """A radio on the network that reads nothing: once its buffers are full, a write waited for good. Now it fails
    after a few seconds, the send is refused in plain words, and the link is given up and made again."""
    monkeypatch.setattr(MD.MeshtasticDriver, "WRITE_WAIT_S", 1.0, raising=False)
    d, radio, ev, ended = linked(free=None, rcvbuf=2048)
    d.iface.socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 2048)
    radio.stop_reading()
    began, refused = time.time(), None
    while time.time() - began < 40 and refused is None:
        got, took = timed(lambda: d.send_text("x" * 200), 10)
        if not isinstance(got, dict):
            refused = (got, took)
    assert refused and isinstance(refused[0], RadioError), refused
    assert str(refused[0]) == "The radio is not taking messages." and refused[1] < 5, refused
    assert ("error", "The radio is not taking messages.") in states(ev)
    assert [x["text"] for k, x in ev if k == "log" and "writing to the radio failed" in x["text"]]
    assert wait_until(lambda: ended, 5)                                               # the link cannot be trusted after half a write: started afresh


def test_noise_and_cut_frames_from_the_radio_are_passed_over_and_the_next_message_is_read(linked):
    d, radio, ev, ended = linked()
    good = framed(radio.text("after the noise", 77))
    odd = [bytes([0x94, 0xC3, 0xFF, 0xFF]), bytes([0x94, 0xC3, 0x00, 0x05]) + b"\xff" * 5, bytes([0x94, 0xC3, 0x00, 0x00]), bytes([0x94, 0xC3, 0x02, 0x00]) + bytes(512),
           framed(mesh_pb2.FromRadio(node_info=mesh_pb2.NodeInfo(snr=1e30))), framed(mesh_pb2.FromRadio(packet=mesh_pb2.MeshPacket(id=5, rx_snr=float("nan"), rx_rssi=-2 ** 31))),
           framed(mesh_pb2.FromRadio(queueStatus=mesh_pb2.QueueStatus(free=0xFFFFFFFF, maxlen=0, mesh_packet_id=0xFFFFFFFF)))]
    for piece in garbage(1, good.replace(b"after the noise", b"within the noise"), big=20000) + odd:
        radio.say(piece)
    radio.say(bytes([0x94, 0xC3, 0x00, 0x00]) + good)
    texts = lambda: [f["text"] for k, x in ev if k == "packet" for f in x.get("facts") or [] if f["fact"] == "message"]
    assert wait_until(lambda: "after the noise" in texts(), 15), texts()
    assert d.state == "connected" and not ended and not [e for st, e in states(ev) if st == "error"]
    assert d.send_text("still sending")["packet_id"] and wait_until(lambda: radio.heard and radio.heard[-1].decoded.payload == b"still sending", 5)


def test_why_a_radio_cannot_be_reached_is_a_short_sentence(monkeypatch):
    ev, ended = [], []
    monkeypatch.setattr(MD.os, "_exit", lambda code: ended.append(code))
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()      # nothing listens there
    d = MD.MeshtasticDriver("tcp:127.0.0.1:%d" % port, lambda kind, data=None: ev.append((kind, data)), {})
    d.start()
    assert wait_until(lambda: ended, 10)
    assert states(ev)[-1] == ("error", "The connection was refused.")
    assert [x["text"] for k, x in ev if k == "log" and "Errno 111" in x["text"]]      # the technical text: in the log
    d._on_lost()
    assert states(ev)[-1] == ("error", "The connection to the radio was lost.")


def test_readings_that_cannot_be_are_left_out_and_the_packet_is_kept():
    from rfdrv_meshtastic.meshtastic_driver import nodedb_facts, read_packet
    base = {"from": 0xAABBCCDD, "to": 0xFFFFFFFF, "id": 7, "channel": 0}
    ev = read_packet(dict(base, rxSnr="NaN", rxRssi=-2 ** 31, decoded={"portnum": "TEXT_MESSAGE_APP", "text": "kept"}), 1)
    assert ev["snr"] is None and ev["rssi"] is None and [f for f in ev["facts"] if f["fact"] == "message"][0]["text"] == "kept"
    ev = read_packet(dict(base, rxSnr=6.5, rxRssi=-90, decoded={"portnum": "TELEMETRY_APP", "telemetry": {"deviceMetrics": {"batteryLevel": 4000000000, "voltage": "Infinity", "airUtilTx": 1.5, "uptimeSeconds": "NaN"}}}), 1)
    assert (ev["snr"], ev["rssi"]) == (6.5, -90) and [f for f in ev["facts"] if f["fact"] == "metric"][0]["values"] == {"air_util_tx": 1.5, "battery": 4000000000}
    assert not [f for f in ev["facts"] if "battery" in f]
    ev = read_packet(dict(base, decoded={"portnum": "POSITION_APP", "position": {"latitude": 47.0, "longitude": 8.0, "altitude": 2 ** 31 - 1}}), 1)
    assert [f for f in ev["facts"] if f["fact"] == "position"][0]["alt"] is None
    known = nodedb_facts({"num": 0xAABBCCDD, "snr": "NaN", "lastHeard": 500, "deviceMetrics": {"batteryLevel": 2 ** 31, "voltage": 3.9},
                          "position": {"latitude": 214.7, "longitude": 8.0, "time": 400}})
    assert known[0]["snr"] is None and known[0]["battery"] is None and known[0]["voltage"] == 3.9 and len(known) == 1      # no place off the Earth
