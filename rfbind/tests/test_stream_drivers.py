"""The drivers that can be fed from a companion's stream (rfblur hands them an inherited socket, `fd:<n>`, in place of HOST:PORT): aircraft (ADS-B, SBS
lines), wireless sensors, weather alerts and the Iridium modem. A stand-in for the other end of the stream only: nothing is sent to a real modem."""
import json, os, socket, sys, threading, time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
for folder in ("tests", "radio-sensors/tests", "radio-traffic/driver", "radio-sensors/driver", "radio-same/driver", "radio-iridium/driver"):     # so that this file collects on its own
    sys.path.insert(0, os.path.join(HERE, "..", "..", folder))
from rfblur.drivers.base import RadioError                                           # noqa: E402
import rfdrv_traffic.traffic as T                                                    # noqa: E402
import rfdrv_sensors.sensors as S                                                    # noqa: E402
import rfdrv_same.same as M                                                          # noqa: E402
import rfdrv_iridium.iridium_driver as I                                             # noqa: E402

SBS = "MSG,3,1,1,ABC123,1,2026/12/19,12:00:00.000,2026/12/19,12:00:00.000,,35000,,,44.2,-72.5,,,0,0,0,0\r\n"
JSON = json.dumps({"time": "2026-12-19 12:00:00", "model": "Acurite-Tower", "id": 7, "channel": "A", "battery_ok": 1, "temperature_C": 21.5, "humidity": 40})


@pytest.fixture(autouse=True)
def fresh():
    for mod in (T, S, M, I):
        mod._FDS_TAKEN.clear()
    yield
    for mod in (T, S, M, I):
        mod._FDS_TAKEN.clear()


def pair():
    """(the end the driver is given, as a number it owns; the stand-in's end)"""
    a, b = socket.socketpair()
    return os.dup(a.fileno()), a, b


def events_of(d):
    got = []
    d.emit = lambda ev, data=None: got.append((ev, data))
    return got


def wait(cond, secs=8):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def test_the_connections_that_name_a_stream_are_read_and_the_old_ones_are_unchanged():
    assert T.AdsbDriver.parse("adsb:sbs:fd:7") == ("sbs", 7) and isinstance(T.AdsbDriver.parse("adsb:sbs:fd:7")[1], T.Fd)
    assert T.AdsbDriver.parse("adsb:sbs:10.0.0.9:30003") == ("sbs", ("10.0.0.9", 30003))
    assert S.parse_conn("rtl433:tcp:fd:9")[1] == 9 and isinstance(S.parse_conn("rtl433:tcp:fd:9")[1], S.Fd) and S.parse_conn("rtl433:tcp:h:1433") == ("tcp", ("h", 1433))
    assert M.parse_conn("same:tcp:fd:11")[1] == 11 and M.parse_conn("same:tcp:h:1")[1] == ("h", 1)
    assert I.parse_conn("iridium:stream:fd:5") == (5, 19200) and I.parse_conn("iridium:serial:/dev/ttyUSB0") == ("/dev/ttyUSB0", 19200)
    for bad in ("adsb:sbs:fd:", "adsb:sbs:fd:x", "adsb:udp:fd:3"):
        with pytest.raises(RadioError):
            T.AdsbDriver.parse(bad)
    for bad in ("rtl433:tcp:fd:", "rtl433:udp:fd:4"):
        with pytest.raises(RadioError):
            S.parse_conn(bad)
    with pytest.raises(RadioError):
        I.parse_conn("iridium:stream:7")


def test_aircraft_are_read_from_a_stream_and_the_end_of_it_is_said_not_retried_on_the_same_socket():
    fd, a, b = pair()
    d = T.AdsbDriver("adsb:sbs:fd:%d" % fd, lambda *x: None, {})
    got = events_of(d)
    d.start()
    try:
        b.sendall(SBS.encode())
        assert wait(lambda: any(ev == "packet" and any(f.get("fact") == "position" for f in data["facts"]) for ev, data in got))
        assert any(ev == "status" and data["state"] == "connected" for ev, data in got)
        b.close()                                                                   # the stream ends
        assert wait(lambda: any(ev == "status" and data["state"] == "error" for ev, data in got))
        with pytest.raises(RadioError):
            T.take_fd(fd)                                                           # the same descriptor is never taken twice
    finally:
        d.stop()
        a.close()


def test_sensors_are_read_from_a_stream():
    fd, a, b = pair()
    d = S.SensorsDriver("rtl433:tcp:fd:%d" % fd, lambda *x: None, {})
    got = events_of(d)
    d.start()
    try:
        b.sendall((JSON + "\n").encode())
        assert wait(lambda: any(ev == "packet" and any(f.get("fact") == "metric" for f in data["facts"]) for ev, data in got))
    finally:
        d.stop()
        a.close(), b.close()


def test_weather_alerts_are_read_from_a_stream():
    fd, a, b = pair()
    d = M.SameDriver("same:tcp:fd:%d" % fd, lambda *x: None, {})
    d.kind, d.addr = M.parse_conn(d.conn)
    d.alive = True
    lines = d.lines()
    out = []
    t = threading.Thread(target=lambda: out.append(next(lines)), daemon=True)
    t.start()
    b.sendall(b"EAS: ZCZC-WXR-TOR-050023+0030-3532014-KBTV/NWS-\n")
    t.join(8)
    d.alive = False
    assert out == ["EAS: ZCZC-WXR-TOR-050023+0030-3532014-KBTV/NWS-"]
    a.close(), b.close()


# ---- Iridium
class Modem(threading.Thread):
    """the far end of a stream carrying a satellite modem's serial line: answers AT commands, and records every one. `ring`: sends SBDRING as soon as the
    stream is opened, as a modem with a text waiting would."""

    def __init__(self, sock, ring=False, ring_with=None):
        super().__init__(daemon=True)
        self.sock, self.commands, self.ring, self.ring_with = sock, [], ring, ring_with      # ring_with: the command whose answer carries a ring in the same segment
        self.start()

    def run(self):
        if self.ring:
            self.sock.sendall(b"\r\nSBDRING\r\n")
        buf = b""
        while True:
            try:
                data = self.sock.recv(1024)
            except OSError:
                return
            if not data:
                return
            buf += data
            while b"\r" in buf:
                line, buf = buf.split(b"\r", 1)
                cmd = line.decode().strip()
                self.commands.append(cmd)
                answer = {"AT+SBDD0": "0\r\nOK", "AT+CGSN": "300234010753370\r\nOK", "AT+CSQ": "+CSQ:4\r\nOK",
                          "AT+SBDIX": "+SBDIX: 0, 6, 0, 3, 0, 0\r\nOK"}.get(cmd, "OK")
                try:
                    self.sock.sendall(("\r\n" + answer + "\r\n" + ("\r\nSBDRING\r\n" if cmd == self.ring_with else "")).encode())
                except OSError:
                    return


def modem(ring=False, check_min=0, ring_with=None):
    fd, a, b = pair()
    m = Modem(b, ring, ring_with)
    d = I.IridiumDriver("iridium:stream:fd:%d" % fd, lambda *x: None, {"check_min": check_min})
    got = events_of(d)
    d.start()
    return d, m, got, a, b


def test_the_modem_is_set_up_over_the_stream_with_no_session_with_the_satellite():
    d, m, got, a, b = modem()
    try:
        assert d.state == "connected" and d.me["name"].startswith("Satellite modem")
        assert m.commands[:4] == ["AT", "ATE0", "AT&K0", "AT+SBDMTA=1"] and "AT+SBDD0" in m.commands
        assert d.action("signal") == "Signal 4 of 5"
        assert "AT+SBDIX" not in m.commands and "AT+SBDWT" not in " ".join(m.commands)
    finally:
        d.stop()
        a.close(), b.close()


def test_a_reconnected_stream_starts_no_exchange_with_the_satellite_even_when_the_modem_rings_at_once():
    """The stream ended and rfblur started the driver again with a new one, several times, with a modem that rings at once: no AT+SBDIX (a session that
    costs a credit) is ever sent unless someone asks."""
    for i in range(3):
        d, m, got, a, b = modem(ring=True)
        try:
            time.sleep(2.6)                                                         # longer than the idle loop's turn: it would have started a session by now
            assert d.state == "connected"
            assert "AT+SBDIX" not in m.commands, (i, m.commands)
            assert d._ring is False
        finally:
            d.stop()
            a.close(), b.close()
        I._FDS_TAKEN.clear()


def test_a_ring_that_comes_with_the_answer_to_the_last_set_up_command_is_not_a_reason_for_a_session():
    last = None
    d, m, got, a, b = modem()                                                       # which command ends the set-up
    last = m.commands[-1]
    d.stop(), a.close(), b.close()
    I._FDS_TAKEN.clear()
    d, m, got, a, b = modem(ring_with=last)
    try:
        time.sleep(2.6)
        assert d.state == "connected" and last in m.commands
        assert "AT+SBDIX" not in m.commands, m.commands
    finally:
        d.stop()
        a.close(), b.close()


def test_the_check_timer_counts_from_the_start_of_the_stream_so_a_new_stream_does_not_make_one_due():
    """check_min is 5 (the least): the timer is due 300 s after the driver started, not before. The driver's clock is set ahead to see both sides of it."""
    d, m, got, a, b = modem(check_min=5)
    try:
        t0 = time.time()
        d._now = lambda: t0 + 290                                                   # 290 s after the start: not due
        time.sleep(2.6)
        assert "AT+SBDIX" not in m.commands, m.commands
        d._now = lambda: time.time() + 310                                          # 310 s after the start: due, and the timer does work
        assert wait(lambda: "AT+SBDIX" in m.commands, 10)
    finally:
        d.stop()
        a.close(), b.close()


def test_a_ring_after_the_stream_is_up_is_still_answered_as_before_and_a_person_can_ask():
    d, m, got, a, b = modem()
    try:
        m.sock.sendall(b"\r\nSBDRING\r\n")
        assert wait(lambda: "AT+SBDIX" in m.commands, 10)                          # the network says a text is waiting (free): the driver fetches it, as for a serial modem
        n = m.commands.count("AT+SBDIX")
        assert d.action("check") and m.commands.count("AT+SBDIX") == n + 1       # and a person's request is a session
    finally:
        d.stop()
        a.close(), b.close()


def test_the_end_of_the_stream_is_an_error_not_a_reopen_and_the_driver_waits_to_be_ended():
    d, m, got, a, b = modem()
    try:
        b.close()
        assert wait(lambda: d.state == "error", 10) and "stream ended" in d.error
        assert "AT+SBDIX" not in m.commands
    finally:
        d.stop()
        a.close()


def test_the_stream_port_has_what_the_driver_uses_of_a_serial_port():
    x, y = socket.socketpair()
    p = I.StreamPort(x, 0.2)
    assert p.timeout == 0.2 and p.in_waiting == 0 and p.read(10) == b""           # silence is b"", as a serial port gives it
    y.sendall(b"abc")
    assert p.in_waiting == 3 and p.read(2) == b"ab" and p.read(10) == b"c"
    p.write(b"AT\r")
    assert y.recv(10) == b"AT\r"
    p.timeout = 0.05
    assert p.timeout == 0.05
    y.close()
    with pytest.raises(ConnectionError):
        p.in_waiting
    with pytest.raises(ConnectionError):
        p.read(1)
    p.close()
    p.close()


# ---- descriptors 3 to 20
def low_fds():
    return {int(x) for x in os.listdir("/proc/self/fd") if 3 <= int(x) <= 20}


def test_a_driver_given_a_stream_leaves_no_descriptor_open_when_it_ends():
    before = low_fds()
    for name, make in (("adsb", lambda fd: T.AdsbDriver("adsb:sbs:fd:%d" % fd, lambda *x: None, {})),
                       ("rtl433", lambda fd: S.SensorsDriver("rtl433:tcp:fd:%d" % fd, lambda *x: None, {})),
                       ("iridium", lambda fd: I.IridiumDriver("iridium:stream:fd:%d" % fd, lambda *x: None, {}))):
        fd, a, b = pair()
        m = Modem(b) if name == "iridium" else None
        d = make(fd)
        events_of(d)
        d.start()
        time.sleep(0.4)
        d.stop()
        a.close(), b.close()
        for mod in (T, S, M, I):
            mod._FDS_TAKEN.clear()
        assert wait(lambda: low_fds() <= before, 5), (name, sorted(low_fds() - before))
    fd, a, b = pair()                                                              # weather alerts: read through lines(), ended by `alive`
    d = M.SameDriver("same:tcp:fd:%d" % fd, lambda *x: None, {})
    d.kind, d.addr = M.parse_conn(d.conn)
    d.alive = True
    lines = d.lines()
    t = threading.Thread(target=lambda: next(lines, None), daemon=True)
    t.start()
    b.sendall(b"EAS: ZCZC-WXR-TOR-050023+0030-3532014-KBTV/NWS-\n")
    t.join(8)
    d.alive = False
    lines.close()
    a.close(), b.close()
    assert wait(lambda: low_fds() <= before, 5), sorted(low_fds() - before)
