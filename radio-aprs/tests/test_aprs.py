"""APRS: what is an acknowledgement, and which digipeater paths are used. No radio and no network."""
import socket, time

from rfdrv_aprs import aprs_driver as A
from rfdrv_aprs.aprs_driver import AprsDriver, read_line
from conftest import DroppingSource, garbage, wait_until


def facts(pkt, kind):
    return [f for f in pkt["facts"] if f["fact"] == kind]


def test_only_the_exact_form_of_an_acknowledgement_is_one():
    m = read_line("W1XYZ>APRS::W1AW     :Ack, I will be late{12", mine="W1AW")
    assert m["kind"] == "text" and facts(m, "message")[0]["text"] == "Ack, I will be late" and m["info"]["number"] == "12"
    m = read_line("W1XYZ>APRS::W1AW     :Rejoice{13", mine="W1AW")
    assert facts(m, "message")[0]["text"] == "Rejoice" and not facts(m, "ack")
    m = read_line("W1XYZ>APRS::W1AW     :ACK7", mine="W1AW")                       # APRS writes them in lower case
    assert facts(m, "message") and not facts(m, "ack")
    a = read_line("W1XYZ>APRS::W1AW     :ack7", mine="W1AW", sent=["W1XYZ:7"])
    assert facts(a, "ack") == [{"fact": "ack", "packet_id": "W1XYZ:7", "ack": "delivered"}]
    r = read_line("W1XYZ>APRS::W1AW     :rej7}AB", mine="W1AW", sent=["W1XYZ:7"])
    assert facts(r, "ack")[0]["ack"].startswith("failed")
    stale = read_line("W1XYZ>APRS::W1AW     :ack8", mine="W1AW", sent=["W1XYZ:7"])   # not a message this station sent: updates nothing
    assert stale["kind"] == "ack" and not facts(stale, "ack") and not facts(stale, "message")


def test_a_path_entry_with_a_letter_ssid_is_left_out_and_said():
    events = []
    d = AprsDriver("aprs:kiss:127.0.0.1:1", lambda ev, data=None: events.append((ev, data)), {"path": "WIDE1-1, TEMP1-A,WIDE2-16"})
    d._run = lambda: None                                                             # no connection is made
    d.start()
    d.alive = False
    assert d.path == ["WIDE1-1"]
    assert any(ev == "log" and "TEMP1-A" in data["text"] and "WIDE2-16" in data["text"] for ev, data in events)


LINE = b"W1XYZ-%d>APRS,TCPIP*:!4903.50N/07201.75W-Test\r\n"


def _start(conn, options=None):
    ev = []
    d = AprsDriver(conn, lambda kind, data=None: ev.append((kind, data)), options or {})
    d.start()
    return d, ev


def _states(ev):
    return [(x["state"], x["error"]) for k, x in ev if k == "status"]


def _positions(ev):
    return [f for k, x in ev if k == "packet" for f in x["facts"] if f["fact"] == "position"]


def test_a_link_that_drops_now_and_then_is_back_within_seconds_every_time(monkeypatch):
    """The wait before the next try was short again as soon as a link was made, whatever came of it, and only a
    network error was tried again at all: any other failure while reading ended the reading for good, with the radio
    still shown as connected."""
    monkeypatch.setattr(A, "RETRY_S", {"is": (0.2, 5), "kiss": (0.2, 5)}, raising=False)
    for kind, first in (("is", lambda n: b"# aprsc 2.1\r\n" + LINE % (n % 10)),
                        ("kiss", lambda n: A.kiss_wrap(A.ax25_encode("W1XYZ-%d" % (n % 10), "APRS", [], "!4903.50N/07201.75W-Test")))):
        src = DroppingSource(first, hold_s=0.2)
        d, ev = _start("aprs:%s:127.0.0.1:%d" % (kind, src.port))
        try:
            assert wait_until(lambda: len(src.times) >= 9, 12), (kind, len(src.times))
        finally:
            d.stop()
            src.close()
        assert max(b - a for a, b in zip(src.times, src.times[1:])) < 1.5, kind
        assert len({p["node_id"] for p in _positions(ev)}) >= 8, kind
        errors = [e for st, e in _states(ev) if st == "error"]
        assert errors and all(e.startswith("The other side closed the connection. Trying again in ") for e in errors), errors


def test_a_server_that_cannot_be_reached_or_gives_nothing_is_tried_less_and_less_often_and_the_reason_is_in_plain_words(monkeypatch):
    waits = []

    class Slow(A.Backoff):
        def next(self):
            waits.append(super().next())
            d.alive = len(waits) < 8
            return 0
    monkeypatch.setattr(A, "Backoff", Slow)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()      # nothing listens there
    ev = []
    d = AprsDriver("aprs:is:127.0.0.1:%d" % port, lambda kind, data=None: ev.append((kind, data)), {})
    d._run, run = (lambda: None), d._run
    d.start()
    run()
    for wait, most in zip(waits, (5, 10, 20, 40, 80, 120, 120, 120)):                # the shared internet service: asked gently, up to two minutes
        assert most * 0.75 <= wait <= most, waits
    errors = [e for st, e in _states(ev) if st == "error"]
    assert errors and all(e.startswith("The connection was refused. Trying again in ") for e in errors), errors
    assert [x["text"] for k, x in ev if k == "log" and "ConnectionRefusedError" in x["text"]]
    # a modem that takes the link and closes it at once, having given nothing: not a link that worked; within a minute
    src, ev = DroppingSource(b"", hold_s=0.01), []
    d = AprsDriver("aprs:kiss:127.0.0.1:%d" % src.port, lambda kind, data=None: ev.append((kind, data)), {})
    d._run, run = (lambda: None), d._run
    d.start()
    waits[:] = []
    run()
    src.close()
    for wait, most in zip(waits, (2, 4, 8, 16, 32, 60, 60, 60)):
        assert most * 0.75 <= wait <= most, waits


def test_noise_cut_frames_and_very_long_frames_never_end_the_reading_and_the_next_good_one_is_read(monkeypatch):
    monkeypatch.setattr(A, "RETRY_S", {"is": (0.2, 5), "kiss": (0.2, 5)}, raising=False)
    frame = A.kiss_wrap(A.ax25_encode("W1XYZ-7", "APRS", ["WIDE1-1"], "!4903.50N/07201.75W-Test"))
    odd_frames = [A.kiss_wrap(bytes([0x82] * 14 + [0x03, 0xF0]) + b"x"), A.kiss_wrap(bytes(range(256))), A.kiss_wrap(b"\xff" * 2000), bytes([A.FEND, 0, A.FESC])]
    odd_lines = [b"W1XYZ>APRS:\r\n", b"W1XYZ>APRS:!9999.99N/99999.99W-\r\n", b"W1XYZ>APRS:/A=999999\r\n", b"W1XYZ>APRS:T#1e999,nan,inf,-inf,1e308,x\r\n", b">:\r\n",
                 b"W1XYZ>APRS:;OBJ      *111111z9999.99N/99999.99W-\r\n", b"W1XYZ>ABCDEF:`\x00\x00\x00\x00\x00\x00\x00\x00\x00\r\n", b"W1XYZ>APRS:!" + b"\x7f" * 20 + b"\r\n"]
    for kind, noise, good in (("kiss", garbage(1, frame) + odd_frames, frame), ("is", garbage(2, LINE % 7) + odd_lines, b"\n" + LINE % 7)):
        src = DroppingSource(b"".join(noise) + good, hold_s=5)
        d, ev = _start("aprs:%s:127.0.0.1:%d" % (kind, src.port))
        try:
            assert wait_until(lambda: [p for p in _positions(ev) if p["node_id"] == "W1XYZ-7" and p["lat"] == 49.058333], 10), kind
            assert d.state == "connected" and len(src.times) == 1 and not [e for st, e in _states(ev) if st == "error"], kind
            for p in _positions(ev):
                assert abs(p["lat"]) <= 90 and abs(p["lon"]) <= 180
        finally:
            d.stop()
            src.close()


# ---- sending is its own switch (a valid call sign no longer switches it on)

def _driver(**options):
    d = AprsDriver("aprs:kiss:127.0.0.1:1", lambda ev, data=None: None, options)
    d._run = lambda: None                                          # no link is opened
    d.start()
    return d


def test_a_call_sign_alone_does_not_send_once_the_sending_switch_is_there():
    import pytest
    from rfblur.drivers.base import RadioError
    d = _driver(call="W1AW", sending=False)
    assert d.sending is False and "receive_only" in d.capabilities
    with pytest.raises(RadioError, match="receive-only"):
        d.send_text("hello", peer="W1XYZ")
    assert d.login_line("1.0").startswith("user W1AW pass -1 ")   # a read-only sign-in, never the passcode


def test_sending_needs_the_switch_and_a_call_sign():
    d = _driver(call="W1AW", sending=True)
    assert d.sending is True and "receive_only" not in d.capabilities
    assert d.login_line("1.0").startswith("user W1AW pass %s " % A.is_passcode("W1AW"))
    d = _driver(sending=True)
    assert d.sending is False and d.login_line("1.0").startswith("user N0CALL pass -1 ")     # as with no call sign today: a read-only listener


def test_a_radio_without_the_switch_option_only_listens():
    """rfblur stores the switch itself (on for a radio that had a usable call sign, off for a new one). No option at all means a
    rfblur that does not: then the radio listens, which is what its settings page shows (the switch off)."""
    assert _driver(call="W1AW").sending is False
    assert _driver(gmrs={"call": "WRAA123"}).sending is False
    assert _driver(call="W1AW", sending=True).sending is True
    assert _driver(gmrs={"call": "WRAA123"}, sending=True).sending is True              # settings from before 0.9, switched on by rfblur's migration


def test_an_amateur_choice_never_sends_as_an_old_gmrs_call_sign():
    d = _driver(gmrs={"call": "WRAA123"}, call="", call_station=True, sending=True)       # the station has no call sign: nothing to send under
    assert d.sending is False and d.gmrs is False and d.call == ""
    d = _driver(gmrs={"call": "WRAA123"}, call="W1AW", call_station=True, sending=True)
    assert d.gmrs is False and d.call == "W1AW"


def test_the_manifest_declares_the_switch_off_for_new_radios_and_on_for_old_ones():
    import json, os
    m = json.load(open(os.path.join(os.path.dirname(__file__), "..", "rfblur-plugin.json")))
    s = {f["key"]: f for f in m["protocols"]["aprs"]["settings"]}
    assert s["sending"]["kind"] == "bool" and s["sending"]["on_add"] is False and "call" in s["sending"]["legacy_on_if_set"] and "gmrs.call" in s["sending"]["legacy_on_if_set"]
    assert s["call_station"]["identity"] == "amateur" and s["call_suffix"]["kind"] == "text" and s["call_suffix"]["suffix"] == "ssid" and "/P" not in s["call_suffix"]["hint"]
    assert m["rfblur"] == ">=0.99.3.8"
