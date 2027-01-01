"""Iridium short burst data: short texts by satellite through a RockBLOCK or another modem of the 9602/9603 family.

Written iridium:serial:/dev/ttyUSB0 (19200 baud unless another speed follows: iridium:serial:/dev/ttyUSB0:9600), or
iridium:stream:fd:N for a modem that a companion container (rfbind) holds: rfblur opens the modem's stream and starts this driver
with it as an inherited socket. That stream is the serial port; when it ends, rfblur ends this driver and starts it again with a new
one, and a new stream starts no exchange with the satellite (nothing is sent but the setup commands, none of which costs a credit).

A satellite modem talks to one place, the service's gateway, which passes texts on (to an e-mail address or a web
address, as the account is set up) and holds texts waiting for the modem. So this radio has one conversation: the
gateway. A text is at most 120 characters.

EVERY EXCHANGE WITH THE SATELLITE COSTS A CREDIT of the account, whether it sends, receives, or only finds the
mailbox empty. So nothing happens by itself unless set: texts go out when someone sends one, the mailbox is
checked when someone presses the button, when the network rings to say a text is waiting (free), or on a timer if
one is set. The modem needs a view of the sky; a session that finds no satellite costs nothing and says so.
"""
import uuid, math, re, select, socket, threading, time

from rfblur.plugin_api import Driver, RadioError, fingerprint
from .link import Backoff, detail, plain

MAX_TEXT = 120
GATEWAY = "iridium-gateway"
UNKNOWN_S = 6 * 3600                            # how long a text whose answer was lost is remembered, to be asked about before the same text is sent again
REOPEN_S = (5, 60)                              # seconds before the port is opened again after it failed (a cable pulled): at first, and at most


class Fd(int):
    """a stream rfblur opened for this radio and handed over as an inherited socket (`fd:<n>`)"""


_FDS_TAKEN = set()


def take_fd(fd):
    """the socket behind an `fd:<n>`; a second time for the same one means the stream ended, and rfblur is opening another"""
    if fd in _FDS_TAKEN:
        raise RadioError("The stream ended. rfblur opens it again.")
    _FDS_TAKEN.add(fd)
    try:
        return socket.socket(fileno=int(fd))
    except OSError:
        raise RadioError("The stream was not handed to the driver.")


class StreamPort:
    """What this driver uses of a pyserial port (read, write, timeout, in_waiting, close), over the socket of a stream. A read that finds
    nothing in `timeout` seconds gives b"" as a serial port does; the end of the stream is an error, not silence."""

    def __init__(self, sock, timeout=1.0):
        self.sock = sock
        self.timeout = timeout

    @property
    def timeout(self):
        return self._timeout

    @timeout.setter
    def timeout(self, value):
        self._timeout = value
        self.sock.settimeout(value)

    def read(self, size=1):
        try:
            data = self.sock.recv(max(1, int(size)))
        except socket.timeout:
            return b""
        if not data:
            raise ConnectionError("The stream ended.")
        return data

    def write(self, data):
        self.sock.sendall(data)                       # a stream that takes nothing for `timeout` seconds fails the write

    @property
    def in_waiting(self):
        if not select.select([self.sock], [], [], 0)[0]:
            return 0
        peek = self.sock.recv(65536, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        if not peek:
            raise ConnectionError("The stream ended.")
        return len(peek)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def parse_conn(conn):
    m = re.fullmatch(r"iridium:stream:fd:(\d{1,6})", (conn or "").strip())
    if m:
        return Fd(int(m.group(1))), 19200
    m = re.fullmatch(r"iridium:serial:(/[\w./\-]+|COM\d+)(?::(\d{3,6}))?", (conn or "").strip())
    if not m:
        raise RadioError("Enter the satellite modem as iridium:serial:/dev/ttyUSB0.")
    return m.group(1), int(m.group(2) or 19200)


def real_emergency(text):
    """A text that is an emergency report (MECP severity 0 to 2, not a drill): it is sent again whatever the doubt about the first try."""
    try:
        from rfblur.plugin_api import is_real_emergency
        return bool(is_real_emergency(text))
    except Exception:
        return bool(re.match(r"MECP/[0-2]/", text or "")) and not re.search(r"\bD0[12]\b", text or "")


def parse_sbdix(line):
    """'+SBDIX: 0, 12, 1, 4, 22, 0' -> {mo, momsn, mt, mtmsn, length, queued}, or None."""
    m = re.search(r"\+SBDIX:\s*(\d+),\s*(\d+),\s*(\d+),\s*(-?\d+),\s*(\d+),\s*(\d+)", line or "")
    return dict(zip(("mo", "momsn", "mt", "mtmsn", "length", "queued"), map(int, m.groups()))) if m else None


class IridiumDriver(Driver):
    protocol, title, mark = "iridium", "Iridium satellite (short burst data)", "IR"
    capabilities = ("channels",)
    max_text = MAX_TEXT
    actions = (("signal", "Signal strength", "Reads the signal strength of the satellite modem, in bars out of five, and reports it; nothing is sent.", [], {"automation": True}),
               ("check", "Check the mailbox", "Check the satellite mailbox now? A text that is waiting uses credits; whether an empty check does depends on the service.",
                "Opens one session with the satellite network over the air to fetch a waiting text, which uses credits (one for each started 50 bytes of the text; whether an empty check costs depends on the service) and empties any text left unsent in the modem.", ["transmits"], {"automation": True, "interval": 1800, "interval_hand": 60}))

    _now = staticmethod(time.time)             # the clock of the check timer (a test sets another)

    def start(self, port=None):
        self.device, self.baud = parse_conn(self.conn)
        self.check_s = max(0, int(float(self.options.get("check_min") or 0))) * 60
        if 0 < self.check_s < 300:
            self.check_s = 300
        self.me = {"id": "iridium-modem", "name": "Satellite modem"}
        self._lock, self.alive, self._ring, self._checked = threading.RLock(), True, False, self._now()
        self._unknown = None                    # a text sent whose session gave no answer: {"text", "base" (the message number before it), "t", "n" (sessions run so far)}
        self._outcome = None                    # what was found out about it: {"text", "went" (True, False or None: not known), "t"}
        self._n_sessions = 0
        self.credit_bytes = max(1, int(float(self.options.get("credit_bytes") or 50)))
        self._given = port
        if port is None and isinstance(self.device, Fd):
            self._given = StreamPort(take_fd(self.device))
        self.stream = isinstance(self.device, Fd)
        self.set_facts(mode="sbd", can_transmit=(self.options.get("companion_input") is True) if self.stream else True)      # a satellite modem: rfblur sets no frequency
        self.set_state("connecting")
        self._open()
        if self.stream:
            self._ring = False                  # a ring in what the stream held when it began is not a reason to use a credit: it is checked when a person asks, on the timer, or on the next ring
        self.set_state("connected")
        threading.Thread(target=self._idle, daemon=True).start()

    def _open(self):
        try:
            port = self._given
            if port is None:
                import serial
                port = serial.Serial(self.device, self.baud, timeout=1, write_timeout=10)     # a port that takes nothing (a stuck adapter) fails the write; it does not hold it for good
            self.port, self._lost = port, None
            self._cmd("AT")
            self._cmd("ATE0")
            self._cmd("AT&K0")                  # no flow control: the three-wire link these modems are used with
            self._cmd("AT+SBDMTA=1")            # ring when a text is waiting
            self._clear_out()                   # nothing left from before goes out with the next session
            try:
                imei = re.sub(r"\D", "", " ".join(self._cmd("AT+CGSN")))
            except RadioError:
                imei = ""                       # a modem that does not say its number: the references get an id of this run instead
            if imei:
                self.me = {"id": "iridium-" + imei[-6:], "name": "Satellite modem %s" % imei[-4:]}
            if not getattr(self, "imei", None) or imei:
                self.imei = imei or "x" + uuid.uuid4().hex[:10]          # the modem's own number names each reference (a counter that starts again on another modem is another thing)
            self._lost = None
        except RadioError:
            raise
        except Exception as e:
            self.emit("log", {"level": "warning", "text": "Iridium: %s" % detail(e)})
            raise RadioError("The satellite modem on %s did not answer. %s" % (self.device, plain(e)))

    def stop(self):
        self.alive = False
        try:
            self.port.close()
        except Exception:
            pass
        self.set_state("disconnected")

    def _write(self, data):
        """Hand the modem a command. A port that takes nothing (unplugged, or stuck) is said in plain words to whoever
        asked, and the idle loop opens the port again."""
        try:
            self.port.write(data)
        except Exception as e:
            self._lost = e
            raise RadioError("The satellite modem is not taking commands.")

    def _credits(self, size):
        """What this many bytes use of the account: one credit for each started `credit_bytes` (50 for RockBLOCK; other services differ, so it is an option)."""
        return max(1, -(-int(size) // self.credit_bytes))

    def _credit(self, note, ref=None, size=1):
        """Credits of the account with the satellite service, as rfblur's cost budget takes them (the plugin declares the cost `credit` in its manifest).
        The reference names the modem (its IMEI), so a counter that starts again on another modem is never taken for the same text."""
        return {"kind": "credit", "amount": self._credits(size), "note": note, "ref": "%s-%s" % (self.imei, ref) if ref else None}

    def _next_momsn(self):
        """The message number the next text will have (AT+SBDSX, which uses no credit), or None when the modem does not say. It moves on by one each time
        a message reaches the satellite network. Whether a mailbox check (which sends an empty message) moves it too is not verified on a real modem, so
        it is read before anything else can run a session."""
        try:
            m = re.search(r"\+SBDSX:\s*\d+,\s*(\d+)", " ".join(self._cmd("AT+SBDSX")))
        except RadioError:
            return None
        return int(m.group(1)) if m else None

    def _resolve(self):
        """An earlier send whose session gave no answer: did it go? Done at the very start of the next session of any kind (and of the next send), before
        anything can move the counter, and every other session waits for it (they share the lock). The counter went up by exactly one and no other
        session of this driver ran in between: it went (its credits are recorded once, by the counter); it did not move: it did not go; anything else
        (down, up by more, or not readable): not known. What is found is kept for the person's next send. Called with the lock held."""
        u = self._unknown
        if not u:
            return
        self._unknown = None
        if time.time() - u["t"] > UNKNOWN_S:
            return
        now = self._next_momsn()
        went = None
        if now is not None and u["base"] is not None:
            if now == u["base"]:
                went = False
            elif now == u["base"] + 1 and self._n_sessions == u["n"]:
                went = True
                self.emit("spend", self._credit("A text sent (its answer was lost; found out later)", "momsn-%d" % u["base"], len(u["text"].encode("ascii", "replace"))))
        self._outcome = {"text": u["text"], "went": went, "t": u["t"]}

    def _cmd(self, line, timeout=10):
        """Send one command; return the lines of the answer before OK. Raises when the modem says ERROR or stays silent."""
        with self._lock:
            self._write((line + "\r").encode("ascii", "replace"))
            out, buf, end = [], b"", time.time() + timeout
            while time.time() < end:
                chunk = self.port.read(256)
                if not chunk:
                    continue
                buf += chunk
                while b"\n" in buf or b"\r" in buf:
                    one, buf = re.split(rb"[\r\n]", buf, maxsplit=1)
                    text = one.decode("ascii", "replace").strip()
                    if not text or text == line:
                        continue
                    if text == "OK":
                        return out
                    if text == "ERROR":
                        raise RadioError("The satellite modem refused %s." % line.split("=")[0])
                    if text == "SBDRING":
                        self._ring = True
                        continue
                    out.append(text)
            raise RadioError("The satellite modem did not answer %s." % line.split("=")[0])

    def _read_text(self, length, timeout=10):
        """The waiting text (AT+SBDRT), read by its length from the session result: its words may hold a line that says
        OK or ERROR, which must not end it early."""
        with self._lock:
            self._write(b"AT+SBDRT\r")
            buf, end = b"", time.time() + timeout
            while time.time() < end:
                chunk = self.port.read(256)
                if chunk:
                    buf += chunk
                i = buf.find(b"+SBDRT:")
                if i >= 0:
                    body = buf[i + len(b"+SBDRT:"):]
                    body = body[2:] if body[:2] == b"\r\n" else body.lstrip(b"\r\n")
                    if len(body) >= length:
                        text, rest = body[:length], body[length:]
                        while b"OK" not in rest and time.time() < end:          # the closing OK, so the next command starts clean
                            more = self.port.read(64)
                            if not more:
                                break
                            rest += more
                        return text.decode("utf-8", "replace")
                elif b"ERROR" in buf:
                    raise RadioError("The satellite modem refused AT+SBDRT.")
            raise RadioError("The satellite modem did not hand over the waiting text.")

    def _clear_out(self):
        """Empty the modem's out buffer (AT+SBDD0 answers 0 when it did)."""
        if "1" in self._cmd("AT+SBDD0"):
            raise RadioError("The satellite modem could not clear its outgoing text.")

    def _session(self, sending=False):
        """One exchange with the satellite: sends what is in the modem's out buffer and fetches one waiting text. Unless
        a person has just asked to send, the out buffer is emptied first: a ring, the timer or a mailbox check never
        sends a text left behind."""
        with self._lock:
            self._resolve()                     # first: what an earlier send did is found out before this session can move the counter
            if not sending:
                self._clear_out()
            self._n_sessions += 1
            r = parse_sbdix(" ".join(self._cmd("AT+SBDIX", timeout=70)))
            self._checked = self._now()
            if not r:
                raise RadioError("The satellite modem gave no result for the session.")
            if r["mt"] == 1:
                text = self._read_text(r["length"]).strip()
                if text:
                    self.emit("spend", self._credit("A text received", "mtmsn-%d" % r["mtmsn"], len(text.encode("utf-8"))))     # a text that arrives uses credits too, in a send session as in a check
                    self.emit("packet", {"t": time.time(), "dir": "rx", "via": "radio", "src": GATEWAY, "dst": self.me["id"], "channel": 0, "kind": "text", "packet_id": str(r["mtmsn"]),
                                         "facts": [{"fact": "node", "node_id": GATEWAY, "long_name": "Iridium gateway", "short_name": "SAT", "hw": "Iridium", "role": "Gateway"},
                                                   {"fact": "message", "direction": "rx", "channel": 0, "from_id": GATEWAY, "from_name": "Iridium gateway", "text": text[:1900]}]})
            self._ring = r["queued"] > 0        # more waiting: fetched on the next round, one credit each
            return r

    def _idle(self):
        last_signal = 0
        while self.alive:
            time.sleep(2)
            try:
                if getattr(self, "_lost", None) is not None:        # a write failed while someone was sending: the port is opened again
                    raise self._lost
                with self._lock:
                    waiting = self.port.read(64) if getattr(self.port, "in_waiting", 0) else b""
                if b"SBDRING" in waiting:
                    self._ring = True
                if self._ring or (self.check_s and self._now() - self._checked >= self.check_s):
                    self._ring = False
                    r = self._session()
                    if r["mo"] > 4 and r["mt"] == 2:
                        self._checked = self._now() - max(0, self.check_s - 120)        # no satellite: look again in two minutes
                if time.time() - last_signal > 300:
                    last_signal = time.time()
                    bars = self._bars()
                    if bars is not None:
                        self.emit("packet", {"t": time.time(), "dir": "rx", "via": "radio", "src": self.me["id"], "dst": "^all", "kind": "telemetry",
                                             "facts": [{"fact": "node", "node_id": self.me["id"], "long_name": self.me["name"], "hw": "Iridium"},
                                                       {"fact": "metric", "node_id": self.me["id"], "values": {"signal_bars": bars}}]})
            except RadioError as e:
                self.emit("log", {"level": "warning", "text": str(e)})
            except Exception as e:              # the port itself failed: open it again until it answers (the driver stays up, so nothing else would)
                if self.alive:
                    self.emit("log", {"level": "warning", "text": "Iridium: %s" % detail(e)})
                    self.set_state("error", "The satellite modem stopped answering. %s" % plain(e))
                self._reopen()

    def _reopen(self):
        """Open the port again until the modem answers. The wait grows only while it does not (5 seconds, doubled, up
        to a minute); a port that answered and failed later starts at 5 seconds again."""
        if self.stream:                         # a stream does not open again: rfblur ends this driver and starts it with a new one (and its pause)
            self.set_state("error", "The device's stream ended. rfblur opens it again.")
            while self.alive:
                time.sleep(0.5)
            return
        back = Backoff(*REOPEN_S)
        wait = back.next()
        while self.alive:
            try:
                self.port.close()
            except Exception:
                pass
            end = time.time() + wait
            while self.alive and time.time() < end:
                time.sleep(max(0.0, min(0.5, end - time.time())))
            if not self.alive:
                return
            try:
                with self._lock:
                    self._open()
                self._ring = False              # a ring heard before the failure: checked on the next one
                self.set_state("connected")
                return
            except RadioError as e:
                wait = back.next()
                self.set_state("error", "%s Trying again in %d s." % (e, math.ceil(wait)))

    def _bars(self):
        m = re.search(r"\+CSQ:\s*(\d)", " ".join(self._cmd("AT+CSQ", timeout=15)))
        return int(m.group(1)) if m else None

    def channels(self):
        return [{"index": 0, "used": True, "name": "Satellite gateway", "primary": True, "private": True, "key_b64": "", "fp": fingerprint(b"iridium-gateway"), "precision": None, "title": ""}]      # private and named, so it can be one end of a bridge

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        if peer:
            raise RadioError("A satellite modem has one conversation, with its gateway. Send on the Satellite gateway channel.")
        if emoji:
            raise RadioError("Reactions cannot be sent by satellite.")
        text = re.sub(r"[\r\n]+", " ", str(text)).strip()
        if not text or len(text.encode("ascii", "replace")) > MAX_TEXT or self.state != "connected":
            raise RadioError("The satellite modem is not connected." if self.state != "connected" else "A satellite text holds up to %d plain characters." % MAX_TEXT)
        clean = text.encode("ascii", "replace").decode()
        with self._lock:
            self._resolve()
            note = ""
            out, self._outcome = self._outcome, None
            if out and out["text"] == clean and time.time() - out["t"] <= UNKNOWN_S:
                if out["went"] is True and not real_emergency(clean):
                    return {"packet_id": "", "from_id": self.me["id"], "from_name": self.me["name"], "ack": "delivered", "spent": [],
                            "note": "This text had already gone out (the answer was lost), so it was not sent again."}
                if out["went"] is not False:         # an emergency report is always sent again (a second credit is better than a lost report); an unknown outcome is sent, and said
                    note = "The earlier try of this text may also have gone out, so it may arrive twice."
                    self.emit("log", {"level": "warning", "text": note})
            base = self._next_momsn()
            try:
                self._cmd("AT+SBDWT=" + clean)
                try:
                    r = self._session(sending=True)
                except Exception:
                    self._unknown = {"text": clean, "base": base, "t": time.time(), "n": self._n_sessions}       # no answer: it may have gone, and used credits; found out before the next session
                    raise
                self._unknown = None
            finally:
                try:
                    self._cmd("AT+SBDD0")       # on every way out, failed or not: a later session must not send it unasked
                except Exception:
                    pass
            if r["mo"] > 4:
                raise RadioError("No satellite answered (result %d). Give the antenna a clear view of the sky and send again. Nothing was charged." % r["mo"])
        out = {"packet_id": str(r["momsn"]), "from_id": self.me["id"], "from_name": self.me["name"], "ack": "delivered",
               "spent": [self._credit("A text sent", "momsn-%d" % r["momsn"], len(clean.encode("ascii", "replace")))]}
        if note:
            out["note"] = note
        return out

    def action(self, name):
        if self.state != "connected":
            raise RadioError("The satellite modem is not connected.")
        if name == "signal":
            bars = self._bars()
            return "Signal %s of 5" % ("?" if bars is None else bars)
        if name == "check":
            r = self._session()
            if r["mo"] > 4 and r["mt"] == 2:
                return "No satellite answered. Nothing was charged."
            return "A text was waiting and has been fetched." if r["mt"] == 1 else "The mailbox is empty."
        raise RadioError("Unknown action.")
