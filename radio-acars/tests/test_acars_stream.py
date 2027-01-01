"""radio-acars reads a decoder's JSON (acarsdec flat objects, or dumpvdl2 objects with the ACARS part nested under
"vdl2") a line at a time over a companion stream, and makes each a message from the aircraft that sent it. A
socketpair stands in for the handed-over socket."""
import json, socket
import pytest

import rfdrv_acars.acars as A
from rfdrv_acars.acars import AcarsDriver, from_acarsdec, from_vdl2
from conftest import wait_until


@pytest.fixture(autouse=True)
def fresh_descriptors():
    A._FDS_TAKEN.clear()
    yield
    A._FDS_TAKEN.clear()


def start():
    far, inherited = socket.socketpair()
    fd = inherited.detach()
    ev = []
    d = AcarsDriver("acars:json:fd:%d" % fd, lambda kind, data=None: ev.append((kind, data)), {})
    d.start()
    return d, ev, far


def facts(ev, fact):
    return [f for k, x in ev if k == "packet" for f in x.get("facts", []) if f.get("fact") == fact]


ACARSDEC = {"timestamp": 1735600000.5, "freq": 131.550, "label": "H1", "tail": ".N809AW", "flight": "AWE123",
            "msgno": "M01A", "text": "POS N44.5 W073.1"}
VDL2 = {"vdl2": {"freq": 136975000, "t": {"sec": 1735600001, "usec": 500000},
                 "avlc": {"src": {"addr": "ac82ec"},
                          "acars": {"reg": "N809AW", "flight": "AWE123", "label": "H1", "blk_id": "A", "ack": "!",
                                    "msg_num": "M02A", "msg_text": "REQ WX KBOS"}}}}
VDL2_LINK_ONLY = {"vdl2": {"freq": 136975000, "avlc": {"src": {"addr": "ac82ec"}}}}      # no acars part
ACARSDEC_SUMMARY = {"timestamp": 1735600002.0, "freq": 131.550}                          # no label


def test_parse_conn_stream_and_tcp_forms():
    assert A.parse_conn("acars:json:fd:7") == ("stream", 7)
    assert A.parse_conn("acars:json:10.0.0.5:5555") == ("tcp", ("10.0.0.5", 5555))
    for bad in ("acars:json:", "acars:tcp:1.2.3.4:5", "acars:json:fd:", "vdl2:json:fd:1"):
        with pytest.raises(A.RadioError):
            A.parse_conn(bad)


def test_acarsdec_and_vdl2_are_told_apart_by_the_vdl2_key():
    a = from_acarsdec(ACARSDEC)
    assert a[0] == "N809AW" and a[3] == "H1" and a[5] == "POS N44.5 W073.1"     # ident, label, text; leading dot of tail dropped
    v = from_vdl2(VDL2)
    assert v[0] == "N809AW" and v[5] == "REQ WX KBOS"
    assert round(v[6], 3) == 136.975                                            # dumpvdl2 Hz -> MHz
    assert from_vdl2(VDL2_LINK_ONLY) is None                                    # a frame with no ACARS part
    assert from_acarsdec(ACARSDEC_SUMMARY) is None                              # a between-messages summary


def test_a_decoded_message_becomes_an_aircraft_node_and_a_message():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        far.sendall((json.dumps(ACARSDEC) + "\n").encode())
        assert wait_until(lambda: facts(ev, "message"), 5)
        node = facts(ev, "node")[0]
        assert node["node_id"] == "N809AW" and node["role"] == "aircraft"
        msg = facts(ev, "message")[0]
        assert msg["direction"] == "rx" and msg["from_id"] == "N809AW"
        assert "POS N44.5 W073.1" in msg["text"] and "AWE123" in msg["text"]    # flight prepended when it is not the name
    finally:
        d.stop()
        far.close()


def test_link_control_and_summary_lines_are_skipped_but_the_stream_goes_on():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        far.sendall(b"not json\n")
        far.sendall((json.dumps(VDL2_LINK_ONLY) + "\n").encode())
        far.sendall((json.dumps(ACARSDEC_SUMMARY) + "\n").encode())
        far.sendall((json.dumps(VDL2) + "\n").encode())                          # a real one after the noise
        assert wait_until(lambda: facts(ev, "message"), 5)
        assert all(f["from_id"] == "N809AW" for f in facts(ev, "message"))       # only the VDL2 message made one
    finally:
        d.stop()
        far.close()


def test_a_repeat_of_the_same_message_is_said_once():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        line = (json.dumps(ACARSDEC) + "\n").encode()
        far.sendall(line)
        far.sendall(line)                                                        # the same block again (a station echo / multi-block repeat)
        assert wait_until(lambda: facts(ev, "message"), 5)
        import time as _t
        _t.sleep(0.3)
        assert len(facts(ev, "message")) == 1
    finally:
        d.stop()
        far.close()
