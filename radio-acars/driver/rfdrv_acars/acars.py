"""Aircraft messages (ACARS and VDL Mode 2), decoded by acarsdec or dumpvdl2 from an SDR receiver and read here as
messages from the aircraft that sent them. One decoded message a line of JSON, over TCP (a decoder's JSON port) or a
companion's stream. Receive-only: an aircraft is not something rfblur answers.

acarsdec writes a flat object for each message; dumpvdl2 nests the ACARS part under a "vdl2" object, and sends many
frames that carry no ACARS message at all (link control only). The one driver tells the two apart by a top-level
"vdl2" key, keeps only the frames that carry an ACARS message, and shows each as a message from the aircraft that
sent it, by its registration (so ACARS from a 1090 and a VDL2 aircraft of the same tail are one node)."""
import json, math, re, socket, threading, time

from rfblur.plugin_api import Driver, RadioError
from .link import Backoff, detail, plain

LINE_MOST = 1 << 20              # bytes of a source's text with no line end in it that are kept
RETRY_S = (2.0, 60.0)
SEEN_MOST = 4096                 # messages remembered, to drop the repeats a multi-block message and a station's echoes make
SEEN_FOR_S = 300                 # how long a message is remembered as already said


class Fd(int):
    """A stream rfblur opened for this radio and handed to the driver as an inherited socket (`fd:<n>` in the connection), in place
    of HOST:PORT. It is one connection: when it ends, rfblur ends this driver and starts it again with a new one."""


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


def keepalive(s):
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass                                                     # a stream from rfblur is a local socket: nothing to keep alive


def parse_conn(conn):
    conn = (conn or "").strip()
    try:
        if conn.startswith("acars:json:fd:") and conn[14:].isdigit():
            return "stream", Fd(int(conn[14:]))                       # a stream rfblur opened (a companion's device), in place of HOST:PORT
        if conn.startswith("acars:json:"):
            host, _, port = conn[11:].rpartition(":")
            if host and 1 <= int(port) <= 65535:
                return "tcp", (host.strip("[]"), int(port))
    except ValueError:
        pass
    raise RadioError("Enter the source as acars:json:HOST:PORT (a decoder's JSON output) or acars:json:fd:N (a stream rfblur opened).")


def clean_reg(v):
    """A registration (tail) or flight number, trimmed to letters, numbers and dashes; the leading dot acarsdec adds is
    dropped. Empty becomes None."""
    if not isinstance(v, str):
        return None
    v = re.sub(r"[^A-Z0-9-]", "", v.strip().upper())
    return v or None


def clean_text(v):
    if not isinstance(v, str):
        return None
    v = v.rstrip()
    return v or None


def from_acarsdec(m):
    """acarsdec's flat object -> (ident, reg, flight, label, msgno, text, freq_mhz, t), or None for a between-messages
    summary object (one with no label)."""
    label = m.get("label")
    if not isinstance(label, str) or not label.strip():
        return None                                               # a flight summary, not a message
    reg, flight = clean_reg(m.get("tail")), clean_reg(m.get("flight"))
    ident = reg or flight
    if not ident:
        return None
    freq, t = m.get("freq"), m.get("timestamp")                   # acarsdec gives freq in MHz already
    return (ident, reg, flight, label.strip(), m.get("msgno"), clean_text(m.get("text")),
            freq if isinstance(freq, (int, float)) else None, t if isinstance(t, (int, float)) else None)


def from_vdl2(m):
    """dumpvdl2's object (the ACARS part nested under vdl2.avlc.acars) -> the same tuple, or None when the frame carries
    no ACARS message (most VDL2 frames are link control only)."""
    v = m.get("vdl2")
    avlc = v.get("avlc") if isinstance(v, dict) and isinstance(v.get("avlc"), dict) else None
    ac = avlc.get("acars") if avlc and isinstance(avlc.get("acars"), dict) else None
    if not ac:
        return None                                               # a link-control frame: no ACARS
    reg, flight = clean_reg(ac.get("reg")), clean_reg(ac.get("flight"))
    src = avlc.get("src") if isinstance(avlc.get("src"), dict) else {}
    addr = src.get("addr")
    addr = str(addr).strip().lower() or None if addr not in (None, "") else None
    ident = reg or addr
    if not ident:
        return None
    label = ac.get("label")
    label = label.strip() if isinstance(label, str) and label.strip() else "?"
    freq = v.get("freq")                                          # dumpvdl2 gives freq in Hz
    freq = freq / 1e6 if isinstance(freq, (int, float)) else None
    t = v.get("t") if isinstance(v.get("t"), dict) else {}
    ts = None
    if isinstance(t.get("sec"), (int, float)):
        ts = t["sec"] + (t["usec"] / 1e6 if isinstance(t.get("usec"), (int, float)) else 0)
    return ident, reg, flight, label, ac.get("msg_num"), clean_text(ac.get("msg_text")), freq, ts


class AcarsDriver(Driver):
    protocol, title, mark = "acars", "Aircraft messages (ACARS)", "AR"
    capabilities = ("receive_only",)
    max_text = 0

    def start(self):
        self.kind, self.addr = parse_conn(self.conn)
        o = self.options
        self.me = {"id": "acars", "name": o.get("name") or self.title}
        self.seen, self.named, self.alive, self.tidy_at = {}, set(), True, 0
        self.set_state("connecting")
        threading.Thread(target=self._run, daemon=True, name="acars").start()

    def stop(self):
        self.alive = False
        self.set_state("disconnected")

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        raise RadioError("Aircraft messages are receive-only.")

    def channels(self):
        return [{"index": 0, "used": True, "name": "ACARS", "primary": True, "private": False, "key_b64": "", "fp": "", "precision": None}]

    # ---- what comes in
    def take(self, line, now=None):
        """One line of a decoder's JSON output."""
        now = now or time.time()
        line = line.strip()
        if not line:
            return None
        try:
            m = json.loads(line)
        except ValueError:
            return None                                           # a garbled line is skipped, not the connection dropped
        if not isinstance(m, dict):
            return None
        got = from_vdl2(m) if isinstance(m.get("vdl2"), dict) else from_acarsdec(m)
        if not got:
            return None
        ident, reg, flight, label, msgno, text, freq, t_sent = got
        key = "|".join((ident, label, str(msgno or ""), text or ""))
        if now >= self.tidy_at or len(self.seen) > SEEN_MOST:     # not on every line: a busy source would pay for the whole list each time
            self.tidy_at = now + 60
            for k in [k for k, until in self.seen.items() if until < now]:
                del self.seen[k]
            if len(self.seen) > SEEN_MOST:                        # more than any aircraft sends in the window: the oldest go
                for k in list(self.seen)[:len(self.seen) - SEEN_MOST // 2]:
                    del self.seen[k]
        if key in self.seen:
            return None                                           # a block of a multi-block message, or a repeat: said already
        self.seen[key] = now + SEEN_FOR_S
        who = reg or flight or ident
        facts = []
        if ident not in self.named:
            self.named.add(ident)
            facts.append({"fact": "node", "node_id": ident, "long_name": who, "short_name": who[:4], "role": "aircraft"})
        body = text if text else "[%s]" % label                   # a message with no text (an acknowledgement, a request) is shown by its label
        if flight and flight != who:
            body = "%s  %s" % (flight, body)                       # the flight number, when it is not already the name
        facts.append({"fact": "message", "direction": "rx", "channel": 0, "from_id": ident, "from_name": who, "text": body, "t_sent": t_sent or now})
        info = {"label": label, "flight": flight, "reg": reg, "msgno": msgno, "freq_mhz": round(freq, 4) if freq else None}
        self.emit("packet", {"t": now, "dir": "rx", "src": ident, "channel": 0, "kind": "acars", "info": info, "facts": facts})
        return got

    def _run(self):
        """Read the source for as long as the radio is wanted. A source that gave something and then ended is tried
        again after 2 seconds; the wait grows (to a minute) only while it gives nothing at all."""
        back = Backoff(*RETRY_S)
        while self.alive:
            self.got = False
            try:
                for line in self.lines():
                    if not self.alive:
                        return
                    self.got = True
                    if self.state != "connected" and line.strip():
                        self.set_state("connected")               # it is hearing: a decoder is sending
                    try:
                        self.take(line)
                    except Exception as e:                        # whatever one line holds, the reading goes on
                        self._log(e)
                why = "The source closed the connection."
            except Exception as e:
                why = plain(e)
                self._log(e)
            if not self.alive:
                return
            if self.got:
                back.good()
            wait = back.next()
            self.set_state("error", "%s Trying again in %d s." % (why if why.endswith(".") else why + ".", math.ceil(wait)))
            end = time.time() + wait
            while self.alive and time.time() < end:
                time.sleep(max(0.0, min(0.5, end - time.time())))

    def _log(self, e):
        """The technical text of a failure, in the log (once while it stays the same); the status says it in plain words."""
        text = detail(e)
        if text != getattr(self, "_logged", None):
            self._logged = text
            self.emit("log", {"level": "warning", "text": "%s: %s" % (self.title, text)})

    def lines(self):
        with (take_fd(self.addr) if isinstance(self.addr, Fd) else socket.create_connection(self.addr, timeout=15)) as s:
            s.settimeout(5)      # also puts an inherited stream into blocking-with-timeout mode, whatever mode it came in
            keepalive(s)         # a quiet source is not an error (a band can be silent for minutes); a dead link is found by keepalive
            self.set_state("connected")
            buf = b""
            while self.alive:
                try:
                    data = s.recv(65536)
                except socket.timeout:
                    continue
                if not data:
                    return
                self.got = True
                buf += data
                *whole, buf = buf.split(b"\n")
                for line in whole:
                    yield line.decode("utf-8", "replace")
                if len(buf) > LINE_MOST:                           # no line is this long: noise, dropped up to the next line end
                    buf = b""
