"""APRS fed by a stream rfblur opened (aprs:kiss:fd:N): KISS frames both ways over the one descriptor it is given, never a connection of its own.
A socketpair stands in for the stream."""
import socket, time

import pytest
from rfdrv_aprs import aprs_driver as A
from rfdrv_aprs.aprs_driver import AprsDriver
from rfblur.drivers.base import RadioError
from conftest import wait_until

POS = "!4903.50N/07201.75W-Test"


def frame(src="W1XYZ-7", info=POS, path=("WIDE1-1",)):
    return A.kiss_wrap(A.ax25_encode(src, "APRS", list(path), info))


@pytest.fixture(autouse=True)
def fresh_descriptors():
    A._FDS_TAKEN.clear()
    yield
    A._FDS_TAKEN.clear()                                    # the next test may be given the same descriptor number by the system


def start(opts=None):
    """(driver, events, the far end of the stream)"""
    a, b = socket.socketpair()
    A._FDS_TAKEN.clear()                                      # a test makes many streams in one process, and descriptor numbers are used again
    ev = []
    d = AprsDriver("aprs:kiss:fd:%d" % b.detach(), lambda kind, data=None: ev.append((kind, data)), dict({"companion_input": True}, **(opts or {})))
    d.start()
    return d, ev, a


def positions(ev):
    return [f for k, x in ev if k == "packet" for f in x["facts"] if f["fact"] == "position"]


def states(ev):
    return [(x["state"], x.get("error")) for k, x in ev if k == "status"]


def test_a_frame_split_across_reads_is_one_position():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        f = frame()
        for piece in (f[:3], f[3:11], f[11:-1], f[-1:]):
            far.sendall(piece)
        assert wait_until(lambda: positions(ev), 5)
        p = positions(ev)
        assert len(p) == 1 and p[0]["node_id"] == "W1XYZ-7" and p[0]["lat"] == 49.058333
    finally:
        d.stop()
        far.close()


def test_two_frames_in_one_read_are_two_stations():
    d, ev, far = start()
    try:
        far.sendall(frame("W1AAA-1") + frame("W1BBB-2"))
        assert wait_until(lambda: len(positions(ev)) == 2, 5)
        assert {p["node_id"] for p in positions(ev)} == {"W1AAA-1", "W1BBB-2"}
    finally:
        d.stop()
        far.close()


def test_bad_frames_noise_and_a_very_long_one_never_end_the_reading():
    d, ev, far = start()
    try:
        junk = [A.kiss_wrap(bytes([0x82] * 14 + [0x03, 0xF0]) + b"x"), A.kiss_wrap(bytes(range(256))), A.kiss_wrap(b"\xff" * 2000),
                bytes([A.FEND, 0, A.FESC]), b"\x01\x02\x03", bytes([A.FEND, 0x01]) + b"\x00" * 30 + bytes([A.FEND]), b"\xff" * 70000]
        for j in junk:
            far.sendall(j)
        far.sendall(bytes([A.FEND]) + frame())
        assert wait_until(lambda: positions(ev), 8)
        assert d.state == "connected" and not [e for s, e in states(ev) if s == "error"]
    finally:
        d.stop()
        far.close()


def test_a_message_for_this_station_is_acknowledged_in_a_kiss_frame_on_the_same_stream():
    d, ev, far = start({"call": "W1AW", "sending": True})
    try:
        far.sendall(frame("W1XYZ", ":W1AW     :hello{12"))
        far.settimeout(5)
        got = bytearray()
        while A.FEND not in got[1:]:
            got += far.recv(4096)
        frames = A.kiss_frames(bytearray(got))
        assert len(frames) == 1 and "W1AW>APZMFU" in A.ax25_to_line(frames[0]) and ":W1XYZ    :ack12" in A.ax25_to_line(frames[0])
        assert [x for k, x in ev if k == "packet" and x["kind"] == "text"]
    finally:
        d.stop()
        far.close()


def test_a_text_is_sent_as_a_kiss_frame_with_a_number_to_answer():
    d, ev, far = start({"call": "W1AW", "sending": True})
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        r = d.send_text("hi there", peer="W1XYZ")
        far.settimeout(5)
        got = bytearray()
        while A.FEND not in got[1:]:
            got += far.recv(4096)
        line = A.ax25_to_line(A.kiss_frames(bytearray(got))[0])
        assert line.endswith(":W1XYZ    :hi there{%s" % r["packet_id"].split(":")[1])
    finally:
        d.stop()
        far.close()


def test_without_a_call_sign_nothing_is_ever_written_to_the_stream():
    d, ev, far = start()
    try:
        far.sendall(frame("W1XYZ", ":N0CALL   :x{1"))
        assert wait_until(lambda: [1 for k, x in ev if k == "packet"], 5)
        far.settimeout(0.5)
        with pytest.raises(socket.timeout):
            far.recv(10)
        with pytest.raises(RadioError, match="receive-only"):
            d.send_text("x", peer="W1XYZ")
    finally:
        d.stop()
        far.close()


def test_the_end_of_the_stream_ends_the_work_and_no_connection_is_tried(monkeypatch):
    def no(*a, **k):
        raise AssertionError("a connection was tried")
    monkeypatch.setattr(socket, "create_connection", no)
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        far.close()
        assert wait_until(lambda: d.state == "error", 5)
        err = [e for s, e in states(ev) if s == "error"][-1]
        assert "stream" in err.lower() and "Trying again" not in err
        assert wait_until(lambda: not getattr(d, "_thread", None) or not d._thread.is_alive(), 3)
    finally:
        d.stop()


def test_only_a_kiss_connection_can_be_a_descriptor():
    for conn in ("aprs:is:fd:3", "aprs:kiss:fd:", "aprs:kiss:fd:x", "aprs:kiss:fd:3:4"):
        with pytest.raises(RadioError):
            A.parse_conn(conn)
    assert A.parse_conn("aprs:kiss:fd:7") == ("kiss", 7, 0) and isinstance(A.parse_conn("aprs:kiss:fd:7")[1], A.Fd)
    assert A.parse_conn("aprs:kiss:127.0.0.1:8001") == ("kiss", "127.0.0.1", 8001)


def test_a_gmrs_call_sign_works_over_the_stream():
    d, ev, far = start({"call": "WRXX123", "sending": True})
    try:
        assert d.gmrs and d.sending and d.state in ("connecting", "connected")
    finally:
        d.stop()
        far.close()


def test_with_no_call_sign_nothing_can_be_sent_by_any_road_and_a_placeholder_is_not_a_call_sign():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        with pytest.raises(RadioError):
            d._put("%-9s:ack1" % "W1XYZ")                                          # even a direct write
        far.settimeout(0.5)
        with pytest.raises(socket.timeout):
            far.recv(10)
    finally:
        d.stop()
        far.close()
        d._thread.join(5)
        assert not d._thread.is_alive(), "the driver's thread did not end when it was stopped"
    for call in ("N0CALL", "N0CALL-7", "NOCALL", "MYCALL"):
        a, b = socket.socketpair()
        A._FDS_TAKEN.clear()
        d = AprsDriver("aprs:kiss:fd:%d" % b.detach(), lambda *x: None, {"companion_input": True, "call": call, "sending": True})
        with pytest.raises(RadioError):
            d.start()
        a.close()


def test_when_core_says_nothing_reaches_the_device_nothing_is_sent_and_no_send_is_called_sent():
    d, ev, far = start({"call": "W1AW", "sending": True, "companion_input": False})
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        with pytest.raises(RadioError, match="Transmitting is not allowed for this device."):
            d.send_text("hello", peer="W1XYZ")
        far.sendall(frame("W1XYZ", ":W1AW     :ping{5"))
        assert wait_until(lambda: [1 for k, x in ev if k == "packet" and x["kind"] == "text"], 5)
        far.settimeout(0.5)
        with pytest.raises(socket.timeout):
            far.recv(10)                                                           # no acknowledgement written either
        assert "receive_only" in d.capabilities
    finally:
        d.stop()
        far.close()


def test_a_stream_with_no_word_from_core_is_not_allowed_to_send():
    a, b = socket.socketpair()
    A._FDS_TAKEN.clear()
    d = AprsDriver("aprs:kiss:fd:%d" % b.detach(), lambda *x: None, {"call": "W1AW", "sending": True})
    d.start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        with pytest.raises(RadioError, match="not allowed"):
            d.send_text("x", peer="W1XYZ")
    finally:
        d.stop()
        a.close()


def test_frames_that_cannot_be_read_do_not_fill_the_log(monkeypatch):
    def bad(frame):
        raise ValueError("junk")
    monkeypatch.setattr(A, "ax25_to_line", bad)
    d, ev, far = start()
    try:
        for _ in range(400):
            far.sendall(frame())
        assert wait_until(lambda: d.got, 5)
        time.sleep(1.0)
        logs = [x for k, x in ev if k == "log"]
        assert 1 <= len(logs) <= 3, len(logs)
        assert d.state == "connected"
    finally:
        d.stop()
        far.close()
