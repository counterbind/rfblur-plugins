"""APRS: amateur radio position and message traffic, from the internet service or from a radio modem.

Two sources:
  aprs:is:HOST:PORT      APRS-IS, the internet side of APRS (for example rotate.aprs2.net:14580). The server sends
                         what the filter asks for (an area, a call sign prefix): the filter is yours to choose and
                         the server sees it.
  aprs:kiss:HOST:PORT    a KISS modem over TCP, which is what Direwolf and most hardware modems offer (port 8001):
                         everything the radio hears.
  aprs:kiss:fd:N         the same KISS frames, both ways, over a stream rfblur opened and handed to this driver (a companion's
                         device, such as a radio on a sound card cable served by rfbind). The driver has no network of its
                         own: it uses only that descriptor, once, and when the stream ends its work ends (rfblur starts it
                         again with a new stream). What it sends reaches the radio only when rfblur lets it.

Receive only until the radio's switch "Send through this radio" is on (option "sending") and it has a call sign. A call
sign alone no longer switches sending on: filling one in, or changing the station's call sign (Operator identity), never
starts a transmission. A radio saved before the switch existed has no "sending" option: rfblur stores it as on for such a radio when it had a
usable call sign, and as off for a new one. With no "sending" option at all (a rfblur without the switch) the radio only listens. The user
enters only a call sign whose license they hold. Which kind it is decides the rest:
  amateur   (W1AW, VK2ABC-7) on either source. On the internet service the passcode is computed from the call sign
            (the standard APRS-IS formula), unless one is given.
  GMRS      (WRXX123, or the older KAB1234) only on a radio modem, never on the internet service (an amateur network).
            The call sign is too long for an AX.25 address, so the address is made from it: its first six characters
            and its last digit as the SSID (WRXX12-3). Every text ends with "de <call sign>", is at most 40
            characters, goes out no more often than once in thirty seconds, and nothing is acknowledged
            automatically. rfblur cannot see or set the radio's frequency or power: keeping those within the GMRS
            rules is the license holder's part.
With sending on, messages go to one station (a direct conversation) and are acknowledged as APRS does; nothing else
is ever transmitted: no beacons, no position. Settings saved before 0.9 (transmit, licensed, a gmrs block) are still
read: a call sign in them is used, the old switches are not needed.

What is read: positions (plain, compressed and Mic-E, with objects and items), messages and their acknowledgements,
bulletins, and telemetry values. Anything else is logged by its type and otherwise left alone.
"""
import math, re, socket, threading, time

from rfblur.plugin_api import callsign as CS
from rfblur.plugin_api import Driver, RadioError
from .link import Backoff, detail, plain

# seconds before the link is tried again, at first and at most: APRS-IS is a service run by volunteers and shared by
# everyone, so it is asked gently (its servers ask for no quick reconnects); a modem on the local network within a minute
RETRY_S = {"is": (5, 120), "kiss": (2, 60)}
BUF_MOST = 65536                # bytes with no frame or line end in them that are kept
from rfblur.plugin_api import __version__

LINE = re.compile(r"^([A-Z0-9-]{1,9})>([A-Z0-9-]{1,9})((?:,[A-Za-z0-9*-]{1,10})*):(.+)$", re.S)
PLAIN = re.compile(r"^(\d{2})([\d ]{2}\.[\d ]{2})([NS])(.)(\d{3})([\d ]{2}\.[\d ]{2})([EW])(.)")
ALT = re.compile(r"/A=(-?\d{6})")
# what a call sign looks like is core/callsign.py's to say: an amateur call sign of at most six characters (AX.25) with an SSID 0-15, or a GMRS call sign
GMRS_TEXT, GMRS_GAP_S = 40, 30
TOCALL = "APZMFU"                               # APZ: software not yet registered with the APRS tocall list
ACK = re.compile(r"(ack|rej)([A-Za-z0-9]{1,5})(?:\}[A-Za-z0-9]{0,5})?")   # an acknowledgement exactly as APRS writes it (lower case, the message id, a reply-ack)
FEND, FESC, TFEND, TFESC = 0xC0, 0xDB, 0xDC, 0xDD


def call_kind(call):
    """'ham', 'gmrs' or '' (not a call sign that can send)."""
    r = CS.parse(call, "ssid")
    if not r["ok"]:
        return ""
    return "gmrs" if r["kind"] == "gmrs" else "ham" if len(r["base"]) <= 6 else ""


def is_passcode(call):
    """The APRS-IS passcode of a call sign (the public formula every APRS client uses)."""
    base = str(call).strip().upper().split("-")[0]
    h = 0x73E2
    for i in range(0, len(base), 2):
        h ^= ord(base[i]) << 8
        if i + 1 < len(base):
            h ^= ord(base[i + 1])
    return str(h & 0x7FFF)


def gmrs_address(call):
    """WRXX123 -> WRXX12-3: the GMRS call sign in the six characters and SSID an AX.25 address has."""
    return "%s-%s" % (call[:6], call[6])


class Fd(int):
    """A stream rfblur opened for this radio and handed to the driver as an inherited socket (`fd:<n>` in the connection), in place of
    HOST:PORT. It is one connection: when it ends, rfblur ends this driver and starts it again with a new one."""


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


def parse_conn(conn):
    fd = re.fullmatch(r"aprs:(is|kiss):fd:(\d{1,6})", (conn or "").strip())
    if fd:
        if fd.group(1) != "kiss":
            raise RadioError("Only a KISS modem can be fed from a stream: aprs:kiss:fd:N.")
        return "kiss", Fd(int(fd.group(2))), 0
    if re.match(r"aprs:(is|kiss):fd(:|$)", (conn or "").strip()):
        raise RadioError("A stream is written aprs:kiss:fd:N, N being the number rfblur gives.")
    m = re.fullmatch(r"aprs:(is|kiss):([A-Za-z0-9.\-]+)(?::(\d{1,5}))?", (conn or "").strip())
    if not m:
        raise RadioError("Enter the APRS source as aprs:is:HOST:PORT (APRS-IS) or aprs:kiss:HOST:PORT (a KISS modem such as Direwolf).")
    return m.group(1), m.group(2), int(m.group(3) or (14580 if m.group(1) == "is" else 8001))


# ---- KISS and AX.25 (the framing a radio modem speaks)
def kiss_frames(buf):
    """Take whole frames out of a bytearray of what the modem sent; what is left stays in it."""
    out = []
    while True:
        try:
            end = buf.index(FEND)
        except ValueError:
            return out
        raw, frame, i = bytes(buf[:end]), bytearray(), 0
        del buf[:end + 1]
        while i < len(raw):
            if raw[i] == FESC and i + 1 < len(raw):
                frame.append(FEND if raw[i + 1] == TFEND else FESC)
                i += 2
            else:
                frame.append(raw[i])
                i += 1
        if len(frame) > 15 and frame[0] & 0x0F == 0:        # a data frame from any port
            out.append(bytes(frame[1:]))


def kiss_wrap(frame):
    body = bytearray()
    for b in frame:
        body += bytes([FESC, TFEND]) if b == FEND else bytes([FESC, TFESC]) if b == FESC else bytes([b])
    return bytes([FEND, 0]) + bytes(body) + bytes([FEND])


def _addr(call, last=False, heard=False):
    name, _, ssid = call.partition("-")
    return bytes((ord(c) << 1) for c in name.ljust(6)[:6]) + bytes([0x60 | ((int(ssid or 0) & 0x0F) << 1) | (0x80 if heard else 0) | (1 if last else 0)])


def ax25_encode(src, dst, path, info):
    calls = [dst, src] + list(path)
    return b"".join(_addr(c, last=i == len(calls) - 1) for i, c in enumerate(calls)) + b"\x03\xf0" + info.encode("utf-8", "replace")


def ax25_to_line(frame):
    """An AX.25 UI frame as the text line APRS programs pass around (SRC>DST,PATH:information), or None."""
    calls, i = [], 0
    while i + 7 <= len(frame):
        a = frame[i:i + 7]
        name = "".join(chr(b >> 1) for b in a[:6]).strip()
        ssid = (a[6] >> 1) & 0x0F
        calls.append((name + ("-%d" % ssid if ssid else ""), bool(a[6] & 0x80)))
        i += 7
        if a[6] & 1:
            break
    if len(calls) < 2 or len(frame) < i + 2 or frame[i] != 0x03 or frame[i + 1] != 0xF0:
        return None
    path = "".join(",%s%s" % (c, "*" if heard else "") for c, heard in calls[2:])
    return "%s>%s%s:%s" % (calls[1][0], calls[0][0], path, frame[i + 2:].decode("utf-8", "replace"))


# ---- reading a line
def _plain(text):
    m = PLAIN.match(text)
    if not m:
        return None
    lat = int(m.group(1)) + float(m.group(2).replace(" ", "5")) / 60
    lon = int(m.group(5)) + float(m.group(6).replace(" ", "5")) / 60
    return (-lat if m.group(3) == "S" else lat), (-lon if m.group(7) == "W" else lon), text[m.end():]


def _compressed(text):
    if len(text) < 13 or not all(33 <= ord(c) <= 124 for c in text[1:9]):
        return None
    val = lambda s: sum((ord(c) - 33) * 91 ** (3 - i) for i, c in enumerate(s))
    return 90 - val(text[1:5]) / 380926, -180 + val(text[5:9]) / 190463, text[13:]


def _mic_e(dst, info):
    d = dst.split("-")[0]
    if len(d) != 6 or len(info) < 9:
        return None
    digits = []
    for c in d:
        if c in "0123456789":
            digits.append(int(c))
        elif "A" <= c <= "J":
            digits.append(ord(c) - 65)
        elif "P" <= c <= "Y":
            digits.append(ord(c) - 80)
        elif c in "KLZ":
            digits.append(0)
        else:
            return None
    lat = digits[0] * 10 + digits[1] + (digits[2] * 10 + digits[3] + (digits[4] * 10 + digits[5]) / 100) / 60
    north, offset, west = d[3] >= "P", d[4] >= "P", d[5] >= "P"
    deg = ord(info[1]) - 28 + (100 if offset else 0)
    deg = deg - 80 if 180 <= deg <= 189 else deg - 190 if 190 <= deg <= 199 else deg
    minutes = ord(info[2]) - 28
    minutes = minutes - 60 if minutes >= 60 else minutes
    lon = deg + (minutes + (ord(info[3]) - 28) / 100) / 60
    return (lat if north else -lat), (-lon if west else lon), info[9:]


def read_line(line, mine="", via="radio", now=None, sent=None):
    """One APRS line -> a packet for the core, or None. `mine` is this station's call sign, if it has one; `sent`, when
    given, the packet ids ("CALL:N") of the messages this station sent: only an acknowledgement for one of them is
    taken as one."""
    m = LINE.match(line.strip("\r\n"))
    if not m:
        return None
    src, dst, path, info = m.group(1), m.group(2), [p for p in m.group(3).split(",") if p], m.group(4)
    if not CS.ax25_address(src):                   # a station's address on the air (an object or an item too): AX.25's, not a person's call sign
        return None
    kind = info[0]
    hops = sum(1 for p in path if p.endswith("*") and not p.startswith(("TCPIP", "qA")))
    node = {"fact": "node", "node_id": src, "long_name": src, "short_name": src.split("-")[0][-4:], "hw": "APRS", "role": "APRS station", "hops": hops if via == "radio" else None}
    out = {"t": now or time.time(), "dir": "rx", "via": via, "src": src, "dst": "^all", "kind": "other", "hops": hops if via == "radio" else None,
           "info": {"path": [p for p in path if not p.startswith("qA")][:8], "to": dst}, "facts": [node]}
    pos = who = None
    if kind in "!=":
        pos = _plain(info[1:]) or _compressed(info[1:])
    elif kind in "/@" and len(info) > 8:
        pos = _plain(info[8:]) or _compressed(info[8:])
    elif kind in "`'":
        pos = _mic_e(dst, info)
    elif kind == ";" and len(info) > 18 and info[10] == "*":           # an object: a thing a station reports, with its own name
        who, pos = info[1:10].strip(), _plain(info[18:]) or _compressed(info[18:])
    elif kind == ")" and "!" in info[1:11]:                             # an item
        who, _, rest = info[1:].partition("!")
        pos = _plain(rest) or _compressed(rest)
    if pos and abs(pos[0]) <= 90 and abs(pos[1]) <= 180 and (round(pos[0], 3), round(pos[1], 3)) != (0, 0):
        alt = ALT.search(pos[2] or "")
        nid = src if not who else "%s (%s)" % (who[:9], src)
        if who:
            out["facts"].append({"fact": "node", "node_id": nid, "long_name": who, "short_name": who[:4], "hw": "APRS", "role": "APRS object from %s" % src})
        out["facts"].append({"fact": "position", "node_id": nid, "lat": round(pos[0], 6), "lon": round(pos[1], 6), "alt": round(int(alt.group(1)) * 0.3048) if alt else None, "precision": 32})
        out["kind"] = "position"
        return out
    if kind == ":" and len(info) >= 11 and info[10] == ":":
        to, text = info[1:10].strip().upper(), info[11:]
        ack = ACK.fullmatch(text.strip()) if to == mine and mine else None
        if ack:                                 # "Ack, I will be late" is a message: only the exact form is an acknowledgement
            out["kind"] = "ack"
            pid = "%s:%s" % (src, ack.group(2))
            if sent is None or pid in sent:     # one for a message this station did not send (or no longer remembers) updates nothing
                out["facts"].append({"fact": "ack", "packet_id": pid, "ack": "delivered" if ack.group(1) == "ack" else "failed: rejected by the other station"})
            return out
        number = None
        if "{" in text:
            text, _, number = text.rpartition("{")
            number = number.split("}")[0].strip()[:5]
        text = text.strip()
        out["kind"] = "text"
        if not text or text[:5] in ("PARM.", "UNIT.", "EQNS.", "BITS."):
            return out
        if to.startswith(("BLN", "NWS", "ALL", "QST", "CQ")):
            out["channel"] = 0
            out["facts"].append({"fact": "message", "direction": "rx", "channel": 0, "from_id": src, "from_name": src, "text": text if not to.startswith("BLN") else "[%s] %s" % (to, text)})
        elif mine and to == mine:
            out["dst"], out["packet_id"] = mine, ("%s:%s" % (src, number)) if number else None
            out["facts"].append({"fact": "message", "direction": "rx", "peer": src, "from_id": src, "from_name": src, "text": text})
            out["info"]["number"] = number
        else:                                   # one station to another: logged, not shown as a conversation of ours
            out["dst"] = to
            out["info"]["text"] = text[:200]
        return out
    if info.startswith("T#"):
        parts = info[2:].split(",")
        values = {}
        for i, p in enumerate(parts[1:6]):
            try:
                values["analog_%d" % (i + 1)] = float(p)
            except ValueError:
                pass
        if values:
            out["kind"] = "telemetry"
            out["facts"].append({"fact": "metric", "node_id": src, "values": values})
        return out
    out["info"]["type"] = {">": "status", "_": "weather", "<": "capabilities", "?": "query", "}": "third party", "T": "telemetry"}.get(kind, "other")
    if kind == ">":
        out["info"]["text"] = info[1:201]
    return out


class AprsDriver(Driver):
    protocol, title, mark = "aprs", "APRS", "AP"
    max_text = 67                               # the longest APRS message
    actions = ()

    def start(self):
        self.kind, self.host, self.port = parse_conn(self.conn)
        o = self.options
        g = o.get("gmrs") if isinstance(o.get("gmrs"), dict) and not o.get("call_station") else {}          # settings saved before 0.9 (never used with the station's amateur call sign)
        call = str(o.get("call") or g.get("call") or "").strip().upper()
        kind = call_kind(call)
        if call and not kind:
            raise RadioError("That is not an amateur call sign (such as W1AW or W1AW-7) or a GMRS call sign (such as WRXX123).")
        if kind == "gmrs" and self.kind != "kiss":
            raise RadioError("A GMRS call sign works only with a radio modem. The APRS internet service is an amateur radio network.")
        self.gmrs, self.gmrs_call = kind == "gmrs", call if kind == "gmrs" else ""
        self.call = gmrs_address(call) if self.gmrs else call
        self.passcode = str(o.get("passcode") or "").strip() or (is_passcode(call) if kind == "ham" else "-1")
        self.filter = re.sub(r"[^A-Za-z0-9/.\- *]", "", str(o.get("filter") or ""))[:200]
        path = [p.strip() for p in str(o.get("path") or "WIDE1-1,WIDE2-1").upper().split(",") if p.strip()]
        self.path = [CS.ax25_address(p) for p in path if CS.ax25_address(p)][:4]
        dropped = [p for p in path if not CS.ax25_address(p)]
        # sending needs a valid call sign and the radio's own switch. rfblur stores the switch for a radio saved before it (on when it had
        # a call sign), so a missing one means a rfblur that did not: the radio then only listens, as its settings page shows it
        self.reaches = o.get("companion_input") is True if isinstance(self.host, Fd) else True      # a stream: rfblur's word, taken when it was opened, on whether what is sent reaches the device
        self.sending = bool(kind) and o.get("sending") is True and self.reaches
        self.refusal = ("This APRS radio is receive-only. Turn on Send through this radio and give it your call sign (amateur, or GMRS on a radio modem) to send." if self.reaches
                        else "Transmitting is not allowed for this device.")
        self._junk = [0.0, 0]
        if self.gmrs:
            self.max_text, self._last_tx = GMRS_TEXT, 0.0
        self.capabilities = ("receive_only", "channels") if not self.sending else ("channels", "direct") if self.gmrs else ("channels", "direct", "acks")
        self.me = {"id": self.call or "aprs-listener", "name": ("%s (%s, GMRS)" % (self.call, self.gmrs_call)) if self.gmrs else self.call or "APRS listener"}
        self.alive, self.sock, self._n, self._lock, self._sent = True, None, int(time.time()) % 900, threading.Lock(), []
        if dropped:
            self.emit("log", {"level": "warning", "text": "Digipeater path entries left out (a call sign with an SSID of 0 to 15 is needed): %s" % ", ".join(dropped)[:120]})
        self.set_facts(can_transmit=bool(self.sending), needs={"service": "gmrs" if self.gmrs else "amateur"})        # the radio's frequency is not seen by rfblur: left out
        self.set_state("connecting")
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def login_line(self, version):
        """The APRS-IS sign-in. The passcode (what lets it pass messages on) goes only with sending switched on; otherwise
        the sign-in is read-only (passcode -1), as for a radio with no call sign."""
        return "user %s pass %s vers rfblur %s%s\r\n" % (self.call or "N0CALL", self.passcode if (self.call and self.sending) else "-1", version,
                                                         (" filter " + self.filter) if self.filter else "")

    def stop(self):
        self.alive = False
        try:
            if self.sock:
                self.sock.close()
        except OSError:
            pass
        self.set_state("disconnected")

    def _run(self):
        """Keep the link up for as long as the radio is wanted. A link that gave something and then dropped is tried
        again after the shortest wait; the wait grows only while the server or modem cannot be reached at all."""
        back = Backoff(*RETRY_S[self.kind])
        while self.alive:
            self.got = False                                      # set once this session has received something
            try:
                self.sock = take_fd(self.host) if isinstance(self.host, Fd) else socket.create_connection((self.host, self.port), timeout=20)
                self.sock.settimeout(90)
                if self.kind == "is":
                    self.sock.sendall(self.login_line(__version__).encode())
                self.set_state("connected")
                self._read()
                why = "The other side closed the connection."
            except Exception as e:                                # anything, not only a network error: the reading never ends for good
                why = plain(e)
                if self.alive:
                    self._log(e)
            try:
                if self.sock:
                    self.sock.close()
            except OSError:
                pass
            if not self.alive:
                return
            if isinstance(self.host, Fd):                         # one stream is one session: rfblur ends this driver and starts it with a new stream
                self.set_state("error", "The stream of the device ended. rfblur opens it again.")
                return
            if self.got:
                back.good()
            wait = back.next()
            self.set_state("error", "%s Trying again in %d s." % (why, math.ceil(wait)))
            end = time.time() + wait
            while self.alive and time.time() < end:
                time.sleep(max(0.0, min(0.5, end - time.time())))

    def _log(self, e):
        """The technical text of a failure, in the log (once while it stays the same); the status says it in plain words."""
        text = detail(e)
        if text != getattr(self, "_logged", None):
            self._logged = text
            self.emit("log", {"level": "warning", "text": ("APRS stream: %s" % text) if isinstance(self.host, Fd) else "APRS %s:%d: %s" % (self.host, self.port, text)})

    def _read(self):
        buf = bytearray()
        while self.alive:
            try:
                data = self.sock.recv(4096)
            except socket.timeout:
                if self.kind == "is":
                    raise RadioError("The server went silent.")      # APRS-IS sends a line at least every 20 seconds
                continue
            if not data:
                raise RadioError("The other side closed the connection.")
            self.got = True
            buf += data
            if self.kind == "kiss":
                frames = kiss_frames(buf)
                lines = []
                for f in frames:
                    try:
                        lines.append(ax25_to_line(f))
                    except Exception as e:
                        self._junk[1] += 1
                        if time.time() - self._junk[0] >= 30:             # junk on the air must not fill the log: once in 30 s, with how many
                            self.emit("log", {"level": "warning", "text": "APRS frames not read: %d so far (the latest: %s)" % (self._junk[1], e)})
                            self._junk[0] = time.time()
            else:
                *whole, rest = bytes(buf).split(b"\n")
                buf = bytearray(rest)
                lines = [w.decode("utf-8", "replace") for w in whole]
            if len(buf) > BUF_MOST:                               # no frame or line is this long: noise, dropped up to the next end mark
                del buf[:]
            for line in lines:
                if not line or line.startswith("#"):
                    if line and "unverified" in line and self.sending and self.kind == "is":
                        self.emit("log", {"level": "warning", "text": "APRS-IS did not accept the passcode: messages will not be passed on"})
                    continue
                try:
                    self._heard(line)
                except Exception as e:
                    self.emit("log", {"level": "warning", "text": "APRS line not read: %s" % e})

    def _heard(self, line):
        pkt = read_line(line, self.call, "radio" if self.kind == "kiss" else "internet", sent=self._sent)
        if not pkt:
            return
        number = (pkt.get("info") or {}).get("number")
        if number and self.sending and not self.gmrs:           # APRS expects a message with a number to be acknowledged; on GMRS nothing is sent unasked
            self._put("%-9s:ack%s" % (pkt["src"], number))
        self.emit("packet", pkt)

    def _put(self, body):
        """Send one message-type line from this station."""
        if not self.sending or not self.call:
            raise RadioError(self.refusal)                            # nothing goes out without a call sign, nor where it may not reach the device
        with self._lock:
            if self.kind == "is":
                self.sock.sendall(("%s>%s,TCPIP*::%s\r\n" % (self.call, TOCALL, body)).encode("utf-8", "replace"))
            else:
                self.sock.sendall(kiss_wrap(ax25_encode(self.call, TOCALL, self.path, ":" + body)))

    def channels(self):
        return [{"index": 0, "used": True, "name": "Bulletins and announcements", "primary": True, "private": False, "key_b64": "", "fp": "", "precision": None, "title": ""}]

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        if not self.sending:
            raise RadioError(self.refusal)
        if emoji:
            raise RadioError("APRS does not support reactions.")
        peer = str(peer or "").strip().upper()
        peer = CS.ax25_address(peer)
        if not peer:
            raise RadioError("APRS messages go to one station: open a direct conversation with its call sign.")
        text = re.sub(r"[|~{\r\n]", " ", str(text))
        if len(text.encode()) > self.max_text or self.state != "connected":
            raise RadioError("Not connected." if self.state != "connected" else "An APRS message holds up to %d characters." % self.max_text)
        if self.gmrs:
            wait = GMRS_GAP_S - (time.time() - self._last_tx)
            if wait > 0:
                raise RadioError("On GMRS a text may go out once in %d seconds. Wait %d more." % (GMRS_GAP_S, int(wait) + 1))
            self._last_tx = time.time()
            try:
                self._put("%-9s:%s de %s" % (peer, text, self.gmrs_call))            # the call sign in every text; no number, so nothing is acknowledged back
            except OSError as e:
                raise RadioError("The message could not be sent. %s" % plain(e))
            return {"packet_id": None, "from_id": self.call, "from_name": self.call, "ack": "sent"}
        self._n = self._n % 999 + 1
        try:
            self._put("%-9s:%s{%d" % (peer, text, self._n))
        except OSError as e:
            raise RadioError("The message could not be sent. %s" % plain(e))
        self._sent = (self._sent + ["%s:%d" % (peer, self._n)])[-200:]          # what an acknowledgement may answer
        return {"packet_id": "%s:%d" % (peer, self._n), "from_id": self.call, "from_name": self.call, "ack": "sent"}
