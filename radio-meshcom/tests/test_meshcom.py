"""MeshCom against a stand-in node: a UDP socket that sends what a node's EXTUDP sends and receives what rfblur hands
it to transmit. Never tried against a real node."""
import json, socket, time

import pytest
from rfblur.drivers.base import RadioError
from conftest import driver_class as load


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def node():
    """The stand-in node: its socket, and say(dict) to send rfblur a message as EXTUDP does."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.settimeout(5)
    yield s
    s.close()


def radio(stand_in, **options):
    events = []
    port = free_port()
    d = load("meshcom")("meshcom:udp:%d" % port, lambda ev, data=None: events.append((ev, data)), dict(options, node_port=stand_in.getsockname()[1]))
    d.start()
    return d, events, port


def wait(cond, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def test_hears_messages_positions_and_relays(node):
    d, events, port = radio(node)
    try:
        assert d.state == "connected" and "receive_only" in d.capabilities
        node.sendto(json.dumps({"type": "msg", "src": "OE1ABC-1,OE3XYZ-12", "dst": "*", "msg": "hello all{042", "rssi": -101, "snr": 6}).encode(), ("127.0.0.1", port))
        pkt = wait(lambda: [data for ev, data in events if ev == "packet"])[0]
        said = [f for f in pkt["facts"] if f["fact"] == "message"][0]
        assert pkt["src"] == "OE1ABC-1" and pkt["hops"] == 1 and pkt["info"]["relays"] == ["OE3XYZ-12"] and pkt["rssi"] == -101
        assert said["text"] == "hello all" and said["channel"] == 0                  # the message number at the end is not part of the words
        node.sendto(json.dumps({"type": "pos", "src": "OE1ABC-1", "lat": 48.2, "lat_dir": "N", "long": 16.3, "long_dir": "E", "alt": 600}).encode(), ("127.0.0.1", port))
        wait(lambda: len([1 for ev, data in events if ev == "packet"]) == 2)
        where = [f for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == "position"][0]
        assert (where["lat"], where["lon"], where["alt"]) == (48.2, 16.3, 600)
        node.sendto(b"not json", ("127.0.0.1", port))                                 # ignored
        with pytest.raises(RadioError, match="receive-only"):                         # no call sign: nothing is ever sent
            d.send_text("hi")
    finally:
        d.stop()


def test_sends_only_with_an_amateur_call_sign(node):
    with pytest.raises(RadioError, match="GMRS"):
        radio(node, call="WRXX123")
    with pytest.raises(RadioError, match="amateur call sign"):
        radio(node, call="not a call")
    d, events, port = radio(node, call="w1aw-7", sending=True)
    try:
        assert d.me["id"] == "W1AW-7" and "direct" in d.capabilities and d.max_text == 150
        with pytest.raises(RadioError, match="node's address"):                       # no address given: nothing is sent
            d.send_text("hi")
        node.sendto(json.dumps({"type": "msg", "src": "OE1ABC-1", "dst": "W1AW-7", "msg": "for you"}).encode(), ("127.0.0.1", port))
        pkt = wait(lambda: [data for ev, data in events if ev == "packet"])[0]
        got = [f for f in pkt["facts"] if f["fact"] == "message"]
        assert got and got[0]["peer"] == "OE1ABC-1" and got[0]["text"] == "for you"   # a direct message to our call sign
        with pytest.raises(RadioError, match="node's address"):                       # nor to whoever sent the last packet
            d.send_text("hi")
    finally:
        d.stop()
    d, events, port = radio(node, call="w1aw-7", node="127.0.0.1", sending=True)
    try:
        # to everyone, to a group, and to one station: handed to the node set in the settings
        assert d.send_text("  hello\nall  ")["ack"] == "sent"
        assert json.loads(node.recvfrom(4096)[0]) == {"type": "msg", "dst": "*", "msg": "hello all"}
        d.send_text("to the group", channel=20)
        assert json.loads(node.recvfrom(4096)[0]) == {"type": "msg", "dst": "20", "msg": "to the group"}
        out = d.send_text("just you", peer="oe1abc-1")
        assert json.loads(node.recvfrom(4096)[0]) == {"type": "msg", "dst": "OE1ABC-1", "msg": "just you"} and out["from_id"] == "W1AW-7"
        for bad, why in ((dict(text="x" * 151), "1 to 150"), (dict(text="   "), "1 to 150"), (dict(text="hi", peer="not a call!"), "call sign"), (dict(text="👍", emoji=True), "reactions")):
            with pytest.raises(RadioError, match=why):
                d.send_text(**bad)
    finally:
        d.stop()


def test_noise_and_messages_that_cannot_be_never_end_the_listening(node):
    """One datagram of JSON nested a few thousand deep ended the listening for good, with the radio still shown as
    connected and nothing heard after it. Whatever a datagram holds, the next good message is heard."""
    from conftest import garbage
    d, events, port = radio(node)
    try:
        good = {"type": "msg", "src": "OE1ABC-1", "dst": "*", "msg": "after the noise"}
        odd = [b"[" * 4000, b'{"a":' * 800, b"\xff\xfe" * 2000, b"", b"null", b"[1]", json.dumps(dict(good, src=5)).encode(), json.dumps(dict(good, dst="²", msg="odd group")).encode(),
               json.dumps(dict(good, msg={"x": 1}, msg_id=[1])).encode(), json.dumps({"type": "pos", "src": "OE1ABC-1", "lat": "x", "long": [], "batt": "full"}).encode(),
               json.dumps({"type": "tele", "src": "OE1ABC-1", "temp": True, "hum": None}).encode(), json.dumps(good).encode()[:30],
               b'{"type": "msg", "src": "OE9ZZZ-9", "dst": "*", "msg": "wild figures", "rssi": 1e999, "snr": NaN, "hw_id": -Infinity}',
               b'{"type": "pos", "src": "OE9ZZZ-9", "lat": 48.2, "long": 16.3, "alt": 1e300, "batt": 1e300, "rssi": -1e40}',
               b'{"type": "tele", "src": "OE9ZZZ-9", "temp": 21.5, "hum": Infinity, "press": NaN, "qnh": 1e300}']
        for piece in garbage(1, json.dumps(good).encode(), big=4000) + odd:
            node.sendto(piece[:4000], ("127.0.0.1", port))
        node.sendto(json.dumps(good).encode(), ("127.0.0.1", port))
        wait(lambda: [f for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == "message" and f["text"] == "after the noise"])
        assert d.state == "connected" and not [x for ev, x in events if ev == "status" and x["state"] == "error"]
        mine = [data for ev, data in events if ev == "packet" and data["src"] == "OE9ZZZ-9"]
        assert len(mine) == 3 and mine[0]["rssi"] is None and mine[0]["snr"] is None           # kept, without the figures that cannot be
        where = [f for f in mine[1]["facts"] if f["fact"] == "position"][0]
        assert (where["lat"], where["lon"], where["alt"]) == (48.2, 16.3, None) and mine[1]["rssi"] is None
        assert [f for f in mine[1]["facts"] if f.get("battery") is not None] == []
        assert [f["values"] for f in mine[2]["facts"] if f["fact"] == "metric"] == [{"temp": 21.5}]
        json.dumps(mine, allow_nan=False)                                                    # nothing in them that a page cannot be sent
    finally:
        d.stop()


def test_a_port_that_fails_is_opened_again_and_the_reason_is_in_plain_words(node, monkeypatch):
    from rfdrv_meshcom import meshcom_driver as M
    monkeypatch.setattr(M, "RETRY_S", (0.1, 1), raising=False)
    d, events, port = radio(node)
    try:
        assert d.state == "connected"

        class Broken:
            def recvfrom(self, n):
                raise OSError(5, "Input/output error")

            def close(self):
                pass
        d.sock = Broken()                                                             # the port fails under the listener
        wait(lambda: [x for ev, x in events if ev == "status" and x["state"] == "error"])
        err = [x["error"] for ev, x in events if ev == "status" and x["state"] == "error"][0]
        assert err.startswith("The link failed. Trying again in ") and "Errno" not in err
        assert [x["text"] for ev, x in events if ev == "log" and "Input/output error" in x["text"]]
        wait(lambda: d.state == "connected")                                          # opened again by itself
        node.sendto(json.dumps({"type": "msg", "src": "OE1ABC-1", "dst": "*", "msg": "heard again"}).encode(), ("127.0.0.1", port))
        wait(lambda: [f for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == "message" and f["text"] == "heard again"])
    finally:
        d.stop()


# ---- sending is its own switch (a valid call sign no longer switches it on)

def test_a_call_sign_alone_does_not_send_once_the_sending_switch_is_there(node):
    d, events, port = radio(node, call="W1AW", node="127.0.0.1", sending=False)
    try:
        assert d.sending is False and "receive_only" in d.capabilities
        with pytest.raises(RadioError, match="receive-only"):
            d.send_text("hello")
        assert node.getsockname() and not _heard(node)                                           # nothing reached the stand-in node
    finally:
        d.stop()


def test_sending_needs_the_switch_and_a_call_sign(node):
    d, events, port = radio(node, call="W1AW", node="127.0.0.1", sending=True)
    try:
        assert d.sending is True and "receive_only" not in d.capabilities
    finally:
        d.stop()
    d, events, port = radio(node, sending=True)                                                  # on, but no call sign
    try:
        assert d.sending is False and "receive_only" in d.capabilities
    finally:
        d.stop()


def test_a_radio_without_the_switch_option_only_listens(node):
    """rfblur stores the switch itself (on for a radio that had a usable call sign, off for a new one). No option at all means a
    rfblur that does not: then the radio listens, which is what its settings page shows (the switch off)."""
    d, events, port = radio(node, call="W1AW", node="127.0.0.1")
    try:
        assert d.sending is False and "receive_only" in d.capabilities
    finally:
        d.stop()


def test_the_station_call_sign_and_a_suffix_are_what_the_core_hands_the_driver(node):
    """rfblur fills `call` from Operator identity for a radio set to use it; the driver reads `call` as ever. A radio set to
    use the station's call sign while none is set gets an empty one: it listens."""
    d, events, port = radio(node, call="", call_station=True, sending=True)
    try:
        assert d.sending is False and d.me["id"] == "meshcom-listener"
    finally:
        d.stop()


def test_the_manifest_declares_the_switch_off_for_new_radios_and_on_for_old_ones():
    import json, os
    m = json.load(open(os.path.join(os.path.dirname(__file__), "..", "rfblur-plugin.json")))
    s = {f["key"]: f for f in m["protocols"]["meshcom"]["settings"]}
    assert s["sending"]["kind"] == "bool" and s["sending"]["on_add"] is False and "call" in s["sending"]["legacy_on_if_set"]
    assert s["call_station"]["kind"] == "bool" and s["call_station"]["identity"] == "amateur"
    assert s["call_suffix"]["kind"] == "text" and s["call_suffix"]["suffix"] == "ssid" and "/P" not in s["call_suffix"]["hint"]
    assert m["rfblur"] == ">=0.99.3.8"


def _heard(sock):
    sock.settimeout(0.3)
    try:
        return sock.recvfrom(4096)
    except (socket.timeout, OSError):
        return None
