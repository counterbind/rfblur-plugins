"""Digital voice presence (DMR, P25, NXDN, dPMR, YSF, D-STAR, M17, EDACS): who is heard talking, and where a radio is
when it sends its GPS position. The audio itself is not here (that is a receiver's own job); this reads the calls and
positions a decoder (dsd-fme, run by a companion) reports, one JSON object a line, and shows each radio as a node with
the calls it made and the position it last gave. Receive-only: a scanner does not answer.

Two kinds of line (the companion turns dsd-fme's journal and LRRP files into these):
  call      {"type":"call", "t":<unix>, "system":"DMR"|"P25"|..., "tgt":"<talkgroup/target>", "src":"<radio id/callsign>",
             and whichever the system gives: "cc"/"nac"/"ran"/"lcn"/"site"/"sys"}
  position  {"type":"position", "t":<unix>, "src":"<radio id>", "lat":<deg>, "lon":<deg>, "speed_kmh":<float>, "heading":<deg>}
Ids are text (callsigns for D-STAR, YSF and M17). LRRP carries no altitude."""
import json, math, socket, threading, time

from rfblur.plugin_api import Driver, RadioError
from .link import Backoff, detail, plain, num

LINE_MOST = 1 << 20
RETRY_S = (2.0, 60.0)
SEEN_MOST = 4096
SEEN_FOR_S = 3                   # the same call (same radio, target and system) within this many seconds is one, not a burst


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
        if conn.startswith("dvoice:json:fd:") and conn[15:].isdigit():
            return "stream", Fd(int(conn[15:]))                       # a stream rfblur opened (a companion's device), in place of HOST:PORT
        if conn.startswith("dvoice:json:"):
            host, _, port = conn[12:].rpartition(":")
            if host and 1 <= int(port) <= 65535:
                return "tcp", (host.strip("[]"), int(port))
    except ValueError:
        pass
    raise RadioError("Enter the source as dvoice:json:HOST:PORT (a decoder's JSON output) or dvoice:json:fd:N (a stream rfblur opened).")


def _id(v):
    v = str(v).strip() if v is not None else ""
    return v or None


def call_line(m):
    """A readable line for one call: the system, then who to whom, then the identifying number the system gives."""
    system = _id(m.get("system")) or "Digital voice"
    src, tgt = _id(m.get("src")), _id(m.get("tgt"))
    who = "%s → %s" % (src, tgt) if src and tgt else (src or tgt or "a call")
    mark = next(("%s %s" % (k.upper(), m[k]) for k in ("cc", "nac", "ran", "lcn", "site", "sys") if m.get(k) not in (None, "")), None)
    return "%s  %s%s" % (system, who, "  (%s)" % mark if mark else "")


class DvoiceDriver(Driver):
    protocol, title, mark, role, hw = "dvoice", "Digital voice (DMR, P25)", "DV", "radio", "radio"
    capabilities = ("receive_only",)
    max_text = 0

    def start(self):
        self.kind, self.addr = parse_conn(self.conn)
        o = self.options
        self.me = {"id": "dvoice", "name": o.get("name") or self.title}
        self.seen, self.named, self.last, self.alive, self.tidy_at = {}, {}, {}, True, 0
        self.set_state("connecting")
        threading.Thread(target=self._run, daemon=True, name="dvoice").start()

    def stop(self):
        self.alive = False
        self.set_state("disconnected")

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        raise RadioError("Digital voice is receive-only.")

    def channels(self):
        return [{"index": 0, "used": True, "name": "Digital voice", "primary": True, "private": False, "key_b64": "", "fp": "", "precision": None}]

    # ---- what comes in
    def take(self, line, now=None):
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
        kind = m.get("type")
        if kind == "call":
            return self._call(m, now)
        if kind == "position":
            return self._position(m, now)
        return None

    def _node_fact(self, src, now):
        """A node for a radio, the first time it is heard and no more often than needed."""
        if src in self.named:
            return None
        self.named[src] = True
        return {"fact": "node", "node_id": src, "long_name": src, "short_name": src[:4], "hw": self.hw, "role": self.role}

    def _call(self, m, now):
        src = _id(m.get("src")) or _id(m.get("tgt"))              # a call with neither a source nor a target tells us nothing
        if not src:
            return None
        key = "call|%s|%s|%s" % (src, _id(m.get("tgt")) or "", _id(m.get("system")) or "")
        if now >= self.tidy_at or len(self.seen) > SEEN_MOST:
            self.tidy_at = now + 60
            for k in [k for k, until in self.seen.items() if until < now]:
                del self.seen[k]
            if len(self.seen) > SEEN_MOST:
                for k in list(self.seen)[:len(self.seen) - SEEN_MOST // 2]:
                    del self.seen[k]
        if key in self.seen:
            return None                                           # the same call again within a few seconds: one, not a burst
        self.seen[key] = now + SEEN_FOR_S
        t = m.get("t") if isinstance(m.get("t"), (int, float)) else now
        facts = [f for f in (self._node_fact(src, now),) if f]
        facts.append({"fact": "message", "direction": "rx", "channel": 0, "from_id": src, "from_name": src, "text": call_line(m), "t_sent": t})
        info = {"system": _id(m.get("system")), "src": src, "tgt": _id(m.get("tgt")),
                **{k: m[k] for k in ("cc", "nac", "ran", "lcn", "site", "sys") if m.get(k) not in (None, "")}}
        self.emit("packet", {"t": now, "dir": "rx", "src": src, "channel": 0, "kind": "dvoice", "info": info, "facts": facts})
        return m

    def _position(self, m, now):
        src = _id(m.get("src"))
        lat, lon = num(m.get("lat"), -90, 90), num(m.get("lon"), -180, 180)
        if not src or lat is None or lon is None:
            return None
        heading = num(m.get("heading"), 0, 360)
        speed_kmh = num(m.get("speed_kmh"), 0, 2000)
        facts = [f for f in (self._node_fact(src, now),) if f]
        facts.append({"fact": "position", "node_id": src, "lat": lat, "lon": lon, "alt": None, "precision": 32,
                      "course": heading, "speed": None if speed_kmh is None else round(speed_kmh / 3.6, 1), "motion": None})      # LRRP has no altitude; km/h -> m/s
        self.last[src] = now
        self.emit("packet", {"nolog": True, "t": now, "facts": facts})
        return m

    def _run(self):
        back = Backoff(*RETRY_S)
        while self.alive:
            self.got = False
            try:
                for line in self.lines():
                    if not self.alive:
                        return
                    self.got = True
                    if self.state != "connected" and line.strip():
                        self.set_state("connected")
                    try:
                        self.take(line)
                    except Exception as e:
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
        text = detail(e)
        if text != getattr(self, "_logged", None):
            self._logged = text
            self.emit("log", {"level": "warning", "text": "%s: %s" % (self.title, text)})

    def lines(self):
        with (take_fd(self.addr) if isinstance(self.addr, Fd) else socket.create_connection(self.addr, timeout=15)) as s:
            s.settimeout(5)      # also puts an inherited stream into blocking-with-timeout mode, whatever mode it came in
            keepalive(s)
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
                if len(buf) > LINE_MOST:
                    buf = b""
