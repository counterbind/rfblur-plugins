"""radio-lora-sdr fed by a stream rfblur opened (lora-sdr:listen:fd:N): one session, a frame a line, receive only.
A socketpair stands in for the stream rfblur hands over."""
import base64, socket
import pytest

pytest.importorskip("meshtastic")
import rfdrv_lora_sdr.lora_sdr as L
from rfdrv_meshtastic_mqtt.meshtastic_mqtt import channel_hash, crypt
from conftest import wait_until

OPEN = {"name": "LongFast", "key": base64.b64decode("AQ==")}


def frame(text, sender=0x0A0B0C0D, pid=0x11223344, chan=OPEN, to=0xFFFFFFFF, hop_limit=2, hop_start=3):
    """A text message as a LoRa frame on the air: the 16-byte header, then the encrypted protobuf."""
    from meshtastic.protobuf import mesh_pb2, portnums_pb2
    data = mesh_pb2.Data(portnum=portnums_pb2.PortNum.TEXT_MESSAGE_APP, payload=text.encode()).SerializeToString()
    head = to.to_bytes(4, "little") + sender.to_bytes(4, "little") + pid.to_bytes(4, "little") + bytes([hop_limit | (hop_start << 5), channel_hash(chan["name"], chan["key"]), 0, 0])
    return head + crypt(chan["key"], pid, sender, data)


@pytest.fixture(autouse=True)
def fresh_descriptors():
    L._FDS_TAKEN.clear()
    yield
    L._FDS_TAKEN.clear()                                   # the next test may be given the same descriptor number by the system


def start(opts=None):
    """(driver, events, the far end of the stream)"""
    a, b = socket.socketpair()
    L._FDS_TAKEN.clear()
    ev = []
    d = L.LoraSdrDriver("lora-sdr:listen:fd:%d" % b.detach(), lambda kind, data=None: ev.append((kind, data)),
                        dict({"channels": [{"name": "LongFast", "key_b64": "AQ=="}]}, **(opts or {})))
    d.start()
    return d, ev, a


def texts(ev):
    return [f["text"] for k, x in ev if k == "packet" for f in x.get("facts") or [] if f["fact"] == "message"]


def states(ev):
    return [(x["state"], x.get("error")) for k, x in ev if k == "status"]


def test_parse_conn_accepts_the_stream_form():
    assert L.parse_conn("lora-sdr:listen:fd:7") == ("stream", 7, 0)
    with pytest.raises(L.RadioError):
        L.parse_conn("lora-sdr:listen:")                   # a stream needs its descriptor number
    with pytest.raises(L.RadioError):
        L.parse_conn("lora-sdr:listen:fd:")


def test_a_json_frame_over_the_stream_is_read_and_decrypted():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        far.sendall(('{"payload": "%s", "rssi": -97, "snr": 6.5}\n' % frame("hello hikers").hex()).encode())
        assert wait_until(lambda: texts(ev) == ["hello hikers"], 5)
    finally:
        d.stop()
        far.close()


def test_a_frame_split_across_reads_and_two_in_one_read_are_both_read():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        f = (frame("first").hex() + "\n").encode()
        for piece in (f[:5], f[5:20], f[20:]):
            far.sendall(piece)
        far.sendall((frame("second", sender=0x22222222, pid=0x55).hex() + "\n").encode())
        assert wait_until(lambda: texts(ev) == ["first", "second"], 5)
    finally:
        d.stop()
        far.close()


def test_nothing_can_be_sent_over_a_listen_stream():
    d, ev, far = start()
    try:
        with pytest.raises(L.RadioError):
            d.send_text("nope")
    finally:
        d.stop()
        far.close()


def test_the_stream_ending_is_an_error_so_rfblur_opens_it_again():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        far.close()                                        # the far end closes: recv returns b"" -> the session ends as an error
        assert wait_until(lambda: any(s == "error" for s, _ in states(ev)), 5)
    finally:
        d.stop()
