import base64
import pytest
from rfblur.core.store import Store
from rfblur.drivers.base import RadioError
from rfdrv_meshtastic.meshtastic_driver import read_packet
from rfdrv_meshtastic_mqtt.meshtastic_mqtt import channel_hash, crypt, envelope_to_packet, full_key, parse_conn, text_envelope

ME = 0x70000001
OPEN = {"name": "LongFast", "key": base64.b64decode("AQ==")}
PRIV = {"name": "Hikers", "key": bytes(range(16))}


def test_conn_keys_and_hash():
    assert parse_conn("mqtt:broker.example") == ("broker.example", 1883, False) and parse_conn("mqtts:b:8884") == ("b", 8884, True)
    with pytest.raises(RadioError):
        parse_conn("tcp:host")
    assert len(full_key(b"\x01")) == 16 and full_key(b"") is None and full_key(b"\x02")[-1] == (full_key(b"\x01")[-1] + 1) & 0xFF
    assert channel_hash("LongFast", b"\x01") == 8                    # the well-known hash of the default channel
    assert crypt(PRIV["key"], 5, 6, crypt(PRIV["key"], 5, 6, b"hello")) == b"hello"


def test_a_message_goes_through_the_broker_and_back():
    raw, pid = text_envelope("over the wire", 0xAABBCCDD, PRIV, reply_to=77)
    assert b"over the wire" not in raw                               # it is encrypted on the way
    pkt = envelope_to_packet(raw, [OPEN, PRIV])
    ev = read_packet(pkt, ME)
    msg = [f for f in ev["facts"] if f["fact"] == "message"][0]
    assert (ev["via"], ev["src"], ev["channel"], msg["text"], msg["reply_to"], ev["packet_id"]) == ("mqtt", "!aabbccdd", 1, "over the wire", 77, pid)
    s = Store(":memory:")
    s.record_packet("mq1", ev)
    assert s.messages("mq1", channel=1)[0]["via"] == "mqtt" and s.node("mq1", "!aabbccdd")["via"] == "mqtt"
    locked = envelope_to_packet(raw, [OPEN, {"name": "Hikers", "key": bytes(16)}])     # our channel, a key that does not open it: logged, not read
    assert "decoded" not in locked and read_packet(locked, ME)["kind"] == "encrypted" and locked["channel"] == 1
    assert envelope_to_packet(raw, [OPEN]) is None                  # not one of our channels at all: left out
    assert envelope_to_packet(b"\xff\xff not an envelope", [OPEN]) is None


def _plain_envelope(text, channel_id, sender=0xAABBCCDD):
    """What a gateway with MQTT encryption off uplinks: the packet decoded, under its channel's name."""
    from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2
    mp = mesh_pb2.MeshPacket(to=0xFFFFFFFF, id=1234, decoded=mesh_pb2.Data(portnum=portnums_pb2.PortNum.TEXT_MESSAGE_APP, payload=text.encode()))
    setattr(mp, "from", sender)
    return mqtt_pb2.ServiceEnvelope(packet=mp, channel_id=channel_id, gateway_id="!aabbccdd").SerializeToString()


def test_a_packet_on_none_of_our_channels_is_left_out():
    assert envelope_to_packet(_plain_envelope("secret plan", "SecretCh"), [OPEN, PRIV]) is None       # not filed under channel 0
    assert envelope_to_packet(_plain_envelope("hi", "Hikers"), [OPEN, PRIV])["channel"] == 1
    raw, _ = text_envelope("x", 0xAABBCCDD, {"name": "Other", "key": bytes(range(1, 17))})
    assert envelope_to_packet(raw, [OPEN, PRIV]) is None                                               # encrypted, and not ours
    # opened by a key whose slot the gateway calls by another name: filed under that slot
    from meshtastic.protobuf import mqtt_pb2
    raw, _ = text_envelope("renamed", 0xAABBCCDD, PRIV)
    env = mqtt_pb2.ServiceEnvelope(); env.ParseFromString(raw); env.channel_id = "Hikers2"
    pkt = envelope_to_packet(env.SerializeToString(), [OPEN, {"name": "Hikers", "key": PRIV["key"]}])
    assert pkt["channel"] == 1 and pkt["decoded"]["text"] == "renamed"


def test_a_channel_with_no_key_can_be_read():
    keyless = {"name": "Open", "key": b""}
    raw, _ = text_envelope("in the clear", 0xAABBCCDD, keyless)
    pkt = envelope_to_packet(raw, [OPEN, keyless])
    assert pkt["channel"] == 1 and pkt["decoded"]["text"] == "in the clear"


class _Client:
    def __init__(self):
        self.sent = []

    def publish(self, topic, raw):
        self.sent.append((topic, raw))
        return type("Info", (), {"rc": 0})()


def _driver(chans):
    from rfdrv_meshtastic_mqtt.meshtastic_mqtt import MeshtasticMqttDriver
    d = MeshtasticMqttDriver("mqtt:broker.example", lambda *a: None, {})
    d.state, d.chans, d.num, d.root, d.client = "connected", chans, ME, "msh/US", _Client()
    d.me = {"id": "!70000001", "name": "Listener"}
    return d


def test_a_direct_message_is_not_sent_on_a_public_channel_and_is_marked_on_a_private_one():
    d = _driver([OPEN, PRIV])
    with pytest.raises(RadioError, match="public"):
        d.send_text("just for you", channel=0, peer="!aabbccdd")
    assert d.client.sent == []                                       # nothing published
    out = d.send_text("just for you", channel=1, peer="!aabbccdd")
    assert out["ack"].startswith("sent: readable by anyone with the channel") and len(d.client.sent) == 1
    assert d.send_text("to all", channel=0)["ack"] == "sent"


def test_the_listener_keeps_its_node_number():
    from rfdrv_meshtastic_mqtt.meshtastic_mqtt import own_number
    a = own_number("mqtt.example", 1883, "msh/US", None, None)
    assert a == own_number("mqtt.example", 1883, "msh/US", None, None) and a >> 24 == 0x70
    assert a != own_number("mqtt.example", 1883, "msh/EU_868", None, None)


# ---- the link, against a stand-in broker on 127.0.0.1 (MQTT 3.1.1: it answers the connection and the subscription,
# then publishes what it is given, and can cut the link)
class Broker:
    def __init__(self, publish=(), hold_s=None, answer=b"\x20\x02\x00\x00"):
        import socket, threading
        self.publish, self.hold_s, self.answer, self.times, self.open = list(publish), hold_s, answer, [], True
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    @staticmethod
    def message(topic, payload):
        body = len(topic).to_bytes(2, "big") + topic.encode() + payload
        n, size = len(body), b""
        while True:
            n, low = divmod(n, 128)
            size += bytes([low | (0x80 if n else 0)])
            if not n:
                return b"\x30" + size + body

    def _serve(self):
        import socket, time
        while self.open:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.times.append(time.time())
            c.settimeout(0.05)
            began = time.time()
            try:
                while self.open and (self.hold_s is None or time.time() - began < self.hold_s):
                    try:
                        data = c.recv(4096)
                    except socket.timeout:
                        continue
                    if not data:
                        break
                    if data[0] == 0x10:                                               # CONNECT
                        c.sendall(self.answer)
                    elif data[0] == 0x82:                                             # SUBSCRIBE: granted, then what there is to hear
                        c.sendall(b"\x90\x03" + data[2:4] + b"\x00")
                        for raw in self.publish:
                            c.sendall(raw if raw[:1] == b"\x30" else self.message("msh/2/e/Hikers/!aabbccdd", raw))
                    elif data[0] == 0xC0:
                        c.sendall(b"\xd0\x00")
            except OSError:
                pass
            finally:
                c.close()

    def close(self):
        self.open = False
        self.srv.close()


def _listener(port, monkeypatch, **options):
    from rfdrv_meshtastic_mqtt import meshtastic_mqtt as MQ
    ev, ended = [], []
    monkeypatch.setattr(MQ.os, "_exit", lambda code: ended.append(code))
    d = MQ.MeshtasticMqttDriver("mqtt:127.0.0.1:%d" % port, lambda kind, data=None: ev.append((kind, data)),
                                dict({"node": ME, "channels": [{"name": "Hikers", "key_b64": base64.b64encode(PRIV["key"]).decode()}]}, **options))
    d.start()
    return d, ev, ended


def _states(ev):
    return [(x["state"], x["error"]) for k, x in ev if k == "status"]


def test_noise_from_the_broker_is_passed_over_and_the_next_message_is_read(monkeypatch):
    from conftest import garbage, wait_until
    good = lambda words: text_envelope(words, 0xAABBCCDD, dict(PRIV, index=0))[0]
    noise = [b"", b"\xff" * 3, good("cut short")[:9], b"\x0a" + b"\xff" * 40, bytes(70000), good("within the noise") + b"\xff\xff\xff"] + [p[:60000] for p in garbage(3, b"", big=60000)]
    broker = Broker(publish=noise + [good("after the noise")])
    d, ev, ended = _listener(broker.port, monkeypatch)
    try:
        texts = lambda: [f["text"] for k, x in ev if k == "packet" for f in x["facts"] if f["fact"] == "message"]
        assert wait_until(lambda: "after the noise" in texts(), 15), (_states(ev), texts())
        assert d.state == "connected" and not ended and not [e for st, e in _states(ev) if st == "error"]
        with pytest.raises(RadioError, match="not a Meshtastic node"):
            d.send_text("hello", peer="!not-a-node")
        with pytest.raises(RadioError, match="not a Meshtastic node"):
            d.send_text("hello", peer="!1ffffffff")
    finally:
        d.stop()
        broker.close()


def test_a_broker_that_drops_the_link_is_connected_to_again_within_seconds_every_time(monkeypatch):
    from conftest import wait_until
    from rfdrv_meshtastic_mqtt import meshtastic_mqtt as MQ
    monkeypatch.setattr(MQ, "RETRY_S", (1, 5), raising=False)
    broker = Broker(hold_s=0.4)
    d, ev, ended = _listener(broker.port, monkeypatch)
    try:
        assert wait_until(lambda: len(broker.times) >= 6, 30), len(broker.times)
        gaps = [b - a for a, b in zip(broker.times, broker.times[1:])]
        assert max(gaps) < 3.0 and not ended, gaps                                    # the link's 0.4 s and a wait of about a second: never growing
        assert len([1 for st, _ in _states(ev) if st == "connected"]) >= 5
        assert ("connecting", "Connection to the broker lost. Reconnecting.") in _states(ev)
    finally:
        d.stop()
        broker.close()


def test_why_a_broker_cannot_be_used_is_said_in_plain_words(monkeypatch):
    import socket
    from conftest import wait_until
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()      # nothing listens there
    d, ev, ended = _listener(port, monkeypatch)
    assert wait_until(lambda: ended, 10)
    assert _states(ev)[-1] == ("error", "The broker could not be reached. The connection was refused.")
    assert [x["text"] for k, x in ev if k == "log" and "Errno 111" in x["text"]]      # the technical text: in the log
    broker = Broker(answer=b"\x20\x02\x00\x05")                                       # it answers: not authorized
    d, ev, ended = _listener(broker.port, monkeypatch, user="someone", password="wrong")
    try:
        assert wait_until(lambda: len(broker.times) >= 2, 15), _states(ev)                # refused, and tried again
        assert _states(ev)[1:] == [("error", "The broker refused the user name or password.")]      # it stays said: not replaced by "lost"
    finally:
        d.stop()
        broker.close()
