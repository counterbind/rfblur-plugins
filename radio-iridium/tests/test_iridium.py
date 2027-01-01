"""Iridium: what is left in the modem's out buffer after a failed session, and a port that fails. A stand-in modem
only: nothing is sent to a real one."""
import sys, os, time
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tests"))
from test_gateways import FakeModem                                                     # noqa: E402  (the stand-in modem the other tests use)
from rfblur.drivers.base import RadioError                                              # noqa: E402
import rfdrv_iridium.iridium_driver as I                                                # noqa: E402


class SilentSession(FakeModem):
    """A modem that does not answer AT+SBDIX (the session times out) once."""
    def __init__(self):
        super().__init__()
        self.silent = True

    def write(self, data):
        if data.decode().strip() == "AT+SBDIX" and self.silent:
            self.silent = False
            self.sent.append("AT+SBDIX")
            return
        super().write(data)


def test_a_session_that_fails_leaves_nothing_to_go_out_later(monkeypatch):
    port = SilentSession()
    d = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda *a: None, {})
    d.start(port)
    try:
        real = d._cmd
        monkeypatch.setattr(d, "_cmd", lambda line, timeout=10: real(line, timeout=min(timeout, 0.3)))
        with pytest.raises(RadioError):
            d.send_text("first try")
        assert port.mo == "" and port.sent[-1] == "AT+SBDD0"                             # cleared although the session raised
        port.mo = "left over"                                                            # whatever might still be there
        port.sessions = 0
        d.action("check")                                                                # a mailbox check sends nothing it was not asked to
        assert port.sessions == 1 and port.sent[port.sent.index("AT+SBDIX", len(port.sent) - 4) - 1] == "AT+SBDD0"
    finally:
        d.stop()


class Unplugged(FakeModem):
    def __init__(self):
        super().__init__()
        self.broken = False

    @property
    def in_waiting(self):
        if self.broken:
            self.broken = False
            raise OSError("device disconnected")
        return len(self.out)


def test_a_port_that_fails_is_opened_again(monkeypatch):
    monkeypatch.setattr(I, "REOPEN_S", (0.1,))
    states = []
    port = Unplugged()
    d = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda ev, data=None: states.append(data["state"]) if ev == "status" else None, {})
    d.start(port)
    try:
        port.broken = True
        end = time.time() + 10
        while time.time() < end and not ("error" in states and states[-1] == "connected"):
            time.sleep(0.05)
        assert "error" in states and states[-1] == "connected" and port.sessions == 0       # back, and nothing that costs a credit happened
    finally:
        d.stop()


def test_a_text_with_a_line_that_says_ok_is_read_whole():
    """The waiting text is read by its length: a line of its own that says OK or ERROR does not end it."""
    events, port = [], FakeModem()
    port.waiting = ["first line\r\nOK\r\nafter it\r\nERROR\r\nand the end"]
    d = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda ev, data=None: events.append((ev, data)), {})
    d.start(port)
    try:
        d.action("check")
        texts = [f["text"] for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == "message"]
        assert texts == ["first line\r\nOK\r\nafter it\r\nERROR\r\nand the end"]
        assert d._cmd("AT+CSQ") == ["+CSQ:4"]                                         # the next command starts clean
    finally:
        d.stop()


def test_why_the_port_failed_is_a_short_sentence_and_the_wait_grows_only_while_it_cannot_be_opened(monkeypatch):
    """The status showed the error as it came ("The satellite modem stopped answering (device disconnected)", or an
    errno); now a short sentence, with the technical text in the log. The wait before the next try: 5 seconds, doubled
    up to a minute while the port cannot be opened, and 5 again after it has answered."""
    events = []
    port = Unplugged()
    d = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda ev, data=None: events.append((ev, data)), {})
    d.start(port)
    d.alive = False                                                                    # its idle loop ends; _reopen is driven here
    time.sleep(0.1)
    waits, opens = [], []

    class Slow(I.Backoff):
        def next(self):
            waits.append(super().next())
            return 0
    monkeypatch.setattr(I, "Backoff", Slow)

    def open_():
        opens.append(1)
        if len(opens) < 8:
            raise RadioError("The satellite modem on /dev/ttyUSB7 did not answer. The device was not found.")
    monkeypatch.setattr(d, "_open", open_)
    d.alive = True
    d._reopen()
    d.alive = False
    for wait, most in zip(waits, (5, 10, 20, 40, 60, 60, 60, 60)):
        assert most * 0.75 <= wait <= most, waits
    errors = [x["error"] for ev, x in events if ev == "status" and x["state"] == "error"]
    assert errors and all(e.startswith("The satellite modem on /dev/ttyUSB7 did not answer. The device was not found. Trying again in ") for e in errors)
    waits[:] = []
    d.alive = True
    d._reopen()                                                                        # it answered since: the next failure starts short again
    d.alive = False
    assert 3.75 <= waits[0] <= 5
    # the real opening, of a port that is not there
    import errno
    d2 = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda ev, data=None: events.append((ev, data)), {})
    d2.device, d2._lock = "/dev/ttyUSB7", __import__("threading").RLock()

    class Gone:
        def write(self, data):
            raise OSError(errno.ENODEV, "No such device")
    d2._given = Gone()
    with pytest.raises(RadioError) as said:
        d2._open()
    assert str(said.value) == "The satellite modem is not taking commands."


def test_a_port_that_takes_nothing_is_said_to_the_sender_and_opened_again(monkeypatch):
    monkeypatch.setattr(I, "REOPEN_S", (0.1,))

    class Stuck(FakeModem):
        stuck = False

        def write(self, data):
            if self.stuck:
                raise OSError("Write timeout")
            super().write(data)
    events, port = [], Stuck()
    d = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda ev, data=None: events.append((ev, data)), {})
    d.start(port)
    try:
        port.stuck = True
        with pytest.raises(RadioError) as said:
            d.send_text("into a stuck port")
        assert str(said.value) == "The satellite modem is not taking commands."
        end = time.time() + 10
        while time.time() < end and d.state != "error":
            time.sleep(0.05)
        assert d.state == "error" and "Write timeout" not in d.error                    # shown as it is, not as connected
        assert [x["text"] for ev, x in events if ev == "log" and "Write timeout" in x["text"]]
        port.stuck = False
        end = time.time() + 10
        while time.time() < end and d.state != "connected":
            time.sleep(0.05)
        assert d.state == "connected"
        assert d.action("signal").startswith("Signal ")
    finally:
        d.stop()


def test_noise_from_the_modem_never_ends_the_driver_and_the_next_answer_is_read():
    from conftest import garbage

    class Noisy(FakeModem):
        noise = []

        def read(self, n=1):
            if self.noise:
                return self.noise.pop()[:n]
            return super().read(n)
    events, port = [], Noisy()
    d = I.IridiumDriver("iridium:serial:/dev/ttyUSB7", lambda ev, data=None: events.append((ev, data)), {})
    d.start(port)
    real, real_text = d._cmd, d._read_text
    d._cmd = lambda line, timeout=10: real(line, timeout=min(timeout, 0.2))
    d._read_text = lambda length, timeout=10: real_text(length, timeout=0.2)
    try:
        for piece in garbage(1, b"+SBDIX: 0, 12, 1, 4, 22, 0\r\nOK\r\n", big=3000) + [b"+SBDIX: 9, 9, 1, -1, 99999999999999999999, 9\r\n", b"+CSQ:x\r\nSBDRING\r\n", b"+SBDRT:\r\n"]:
            port.noise = [piece[i:i + 256] for i in range(0, len(piece), 256)][::-1]
            for ask in (lambda: d._cmd("AT+CSQ"), lambda: d._bars(), lambda: d._session()):
                try:
                    ask()
                except RadioError:
                    pass                                                                 # refused in plain words; never another kind of error
            port.noise = []
        assert I.parse_sbdix("+SBDIX: 0, 12, 1, 4, 99999999999999999999999, 0")["length"] > 1e20 and I.parse_sbdix("+SBDIX: x") is None
        port.out = b""
        assert d._cmd("AT+CSQ") == ["+CSQ:4"] and d.state == "connected"                 # the next answer is read
    finally:
        d.stop()
