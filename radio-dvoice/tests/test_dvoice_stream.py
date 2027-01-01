"""radio-dvoice reads a decoder's JSON (dsd-fme's calls and LRRP positions, turned into one object a line by the
companion) over a stream and shows each radio as a node: the calls it made, and where it is. A socketpair stands in
for the handed-over socket."""
import json, socket
import pytest

import rfdrv_dvoice.dvoice as D
from rfdrv_dvoice.dvoice import DvoiceDriver, call_line
from conftest import wait_until


@pytest.fixture(autouse=True)
def fresh_descriptors():
    D._FDS_TAKEN.clear()
    yield
    D._FDS_TAKEN.clear()


def start():
    far, inherited = socket.socketpair()
    fd = inherited.detach()
    ev = []
    d = DvoiceDriver("dvoice:json:fd:%d" % fd, lambda kind, data=None: ev.append((kind, data)), {})
    d.start()
    return d, ev, far


def facts(ev, fact):
    return [f for k, x in ev if k == "packet" for f in x.get("facts", []) if f.get("fact") == fact]


CALL = {"type": "call", "t": 1735600000.0, "system": "DMR", "tgt": "1234", "src": "5678", "cc": 1}
POS = {"type": "position", "t": 1735600001.0, "src": "5678", "lat": 44.26, "lon": -72.58, "speed_kmh": 72.0, "heading": 90}


def test_parse_conn_and_call_line():
    assert D.parse_conn("dvoice:json:fd:4") == ("stream", 4)
    assert D.parse_conn("dvoice:json:127.0.0.1:7355") == ("tcp", ("127.0.0.1", 7355))
    for bad in ("dvoice:json:", "dvoice:tcp:1.2.3.4:5", "dvoice:json:fd:"):
        with pytest.raises(D.RadioError):
            D.parse_conn(bad)
    assert call_line(CALL) == "DMR  5678 → 1234  (CC 1)"


def test_a_call_becomes_a_radio_node_and_a_who_is_talking_line():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        far.sendall((json.dumps(CALL) + "\n").encode())
        assert wait_until(lambda: facts(ev, "message"), 5)
        node = facts(ev, "node")[0]
        assert node["node_id"] == "5678" and node["role"] == "radio"
        msg = facts(ev, "message")[0]
        assert msg["from_id"] == "5678" and "DMR" in msg["text"] and "1234" in msg["text"]
    finally:
        d.stop()
        far.close()


def test_a_position_becomes_a_position_fact_with_speed_in_metres_per_second():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        far.sendall((json.dumps(POS) + "\n").encode())
        assert wait_until(lambda: facts(ev, "position"), 5)
        pos = facts(ev, "position")[0]
        assert pos["node_id"] == "5678" and pos["lat"] == 44.26 and pos["lon"] == -72.58
        assert pos["course"] == 90 and pos["speed"] == 20.0 and pos["alt"] is None     # 72 km/h -> 20 m/s; LRRP has no altitude
    finally:
        d.stop()
        far.close()


def test_the_same_call_within_a_few_seconds_is_shown_once_and_garbage_skipped():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        far.sendall(b"not json\n")
        line = (json.dumps(CALL) + "\n").encode()
        far.sendall(line)
        far.sendall(line)                                                              # the same call again at once
        assert wait_until(lambda: facts(ev, "message"), 5)
        import time as _t
        _t.sleep(0.3)
        assert len(facts(ev, "message")) == 1
    finally:
        d.stop()
        far.close()
