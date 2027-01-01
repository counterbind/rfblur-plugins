"""Ships fed by a stream rfblur opened (ais:tcp:fd:N): !AIVDM lines over the descriptor it is given, with no connection, name lookup or fetch
of the driver's own. A socketpair stands in for the stream."""
import socket

import pytest
from rfdrv_traffic import traffic as T
from rfblur.drivers.base import RadioError
from conftest import wait_until

ONE = b"!AIVDM,1,1,,A,15M67FC000G?ufbE`FepT@3n00Sa,0*5F\r\n"
PART1 = b"!AIVDM,2,1,3,B,55P5TL01VIaAL@7WKO@mBplU@<PDhh000000001S;AJ::4A80?4i@E53,0*3E\r\n"
PART2 = b"!AIVDM,2,2,3,B,1@0000000000000,2*55\r\n"


@pytest.fixture(autouse=True)
def fresh_descriptors():
    T._FDS_TAKEN.clear()
    yield
    T._FDS_TAKEN.clear()                                    # the next test may be given the same descriptor number by the system


def start(conn_tail="tcp:fd:%d"):
    a, b = socket.socketpair()
    T._FDS_TAKEN.clear()
    ev = []
    d = T.AisDriver("ais:" + conn_tail % b.detach(), lambda kind, data=None: ev.append((kind, data)), {})
    d.start()
    return d, ev, a


def facts(ev, kind):
    return [f for k, x in ev if k == "packet" for f in x["facts"] if f["fact"] == kind]


def test_the_connection_is_read_as_a_descriptor_and_not_as_a_host():
    kind, where = T.AisDriver.parse("ais:tcp:fd:12")
    assert kind == "tcp" and where == 12 and isinstance(where, T.Fd)
    assert T.AisDriver.parse("ais:tcp:10.0.0.9:10110") == ("tcp", ("10.0.0.9", 10110))
    for bad in ("ais:udp:fd:3", "ais:tcp:fd:", "ais:tcp:fd:x"):
        with pytest.raises(RadioError):
            T.AisDriver.parse(bad)


def test_a_position_report_split_across_reads_puts_a_ship_on_the_map():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        for piece in (ONE[:7], ONE[7:20], ONE[20:]):
            far.sendall(piece)
        assert wait_until(lambda: facts(ev, "position"), 5)
        p = facts(ev, "position")[0]
        assert p["node_id"] == "366053209" and -90 <= p["lat"] <= 90
    finally:
        d.stop()
        far.close()


def test_a_message_of_two_sentences_gives_the_ships_name_and_a_stray_part_is_dropped():
    d, ev, far = start()
    try:
        far.sendall(PART2)                                  # a second part with no first one: nothing
        far.sendall(PART1 + PART2)
        far.sendall(ONE)
        assert wait_until(lambda: facts(ev, "position"), 5)
        names = [f for f in facts(ev, "node") if f.get("long_name") and f["node_id"] == "369190000"]
        assert names, facts(ev, "node")
    finally:
        d.stop()
        far.close()


def test_garbled_lines_a_bad_checksum_and_noise_never_end_the_reading():
    d, ev, far = start()
    try:
        bad = ONE.replace(b"*5F", b"*00")
        far.sendall(b"\x00\xff garbage\r\n" + bad + b"!AIVDM,x,y\r\n" + b"!AIVDM,1,1,,A,\r\n" + b"z" * 20000 + b"\r\n" + ONE)
        assert wait_until(lambda: facts(ev, "position"), 5)
        assert len(facts(ev, "position")) == 1 and d.state == "connected"
    finally:
        d.stop()
        far.close()


def test_nothing_is_written_to_the_stream_and_no_connection_or_lookup_is_made(monkeypatch):
    def no(*a, **k):
        raise AssertionError("the driver reached for the network")
    monkeypatch.setattr(socket, "create_connection", no)
    monkeypatch.setattr(T.urllib.request, "urlopen", no)
    d, ev, far = start()
    try:
        far.sendall(PART1 + PART2 + ONE)
        assert wait_until(lambda: facts(ev, "position"), 5)
        far.settimeout(0.5)
        with pytest.raises(socket.timeout):
            far.recv(10)
        with pytest.raises(RadioError):
            d.send_text("x")
    finally:
        d.stop()
        far.close()


def test_the_end_of_the_stream_is_an_error_and_it_is_not_taken_again():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        far.close()
        assert wait_until(lambda: d.state == "error", 5)
        assert "closed" in [x for k, x in ev if k == "status" and x.get("state") == "error"][-1]["error"]
    finally:
        d.stop()


def test_lines_that_say_they_have_more_parts_than_a_message_can_are_dropped_and_memory_stays_small():
    import tracemalloc
    d = T.AisDriver("ais:tcp:fd:9", lambda k, x=None: None, {})
    d.kind, d.addr, d.alive, d.last, d.named = "tcp", T.Fd(9), True, {}, {}
    lines = ["!AIVDM,999999,1,5,A,%s,0*00" % ("x" * 60) for _ in range(200000)] + ["!AIVDM,9,0,5,A,xx,0*00", "!AIVDM,2,3,5,A,xx,0*00", "!AIVDM,0,1,5,A,xx,0*00"]
    d.lines = lambda: iter(lines)
    tracemalloc.start()
    d.read()
    cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 1_000_000, peak


def test_the_table_of_names_does_not_grow_without_end(monkeypatch):
    import types as _t
    n = [0]

    def fake_decode(*lines, **k):
        n[0] += 1
        return _t.SimpleNamespace(asdict=lambda i=n[0]: {"mmsi": 100000000 + i, "shipname": "SHIP %d" % i})
    import pyais
    monkeypatch.setattr(pyais, "decode", fake_decode)
    d = T.AisDriver("ais:tcp:fd:9", lambda k, x=None: None, {})
    d.kind, d.addr, d.alive, d.last, d.named = "tcp", T.Fd(9), True, {}, {}
    d.lines = lambda: iter(["!AIVDM,1,1,,A,15M67FC000G?ufbE`FepT@3n00Sa,0*5F"] * 7000)
    d.read()
    assert len(d._names) <= 5000 and n[0] == 7000
