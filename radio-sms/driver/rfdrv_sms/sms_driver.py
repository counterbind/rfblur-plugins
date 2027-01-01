"""Text messages (SMS) through a cellular modem, as a radio: each phone number is a node, each exchange a direct
conversation.

The modem is driven by ModemManager's own tool, mmcli, which most Linux systems with a cellular modem already have.
Written sms:mm (the first modem found) or sms:mm:N (modem number N as `mmcli -L` lists it).

Messages are read every few seconds; one that has been read is left on the modem unless the radio is set to delete
them. Which ones were read is remembered in a small file in rfblur's data folder (RFBLUR_DATA; without it, only while
the driver runs), so texts left on the modem do not come in again as new each time the radio starts. The file holds
only a hash of each text's number, time and words. Carrier texting and data rates apply: nothing is sent here except what a person or an automatic
feature of rfblur sends to a number. With a list of allowed numbers set, texts from anyone else are logged and
not shown, and nothing can be sent to anyone else.

The allowed numbers (ten at most) can also be made one group channel: what any of them texts appears on it, and what
is sent on it goes to each of them as its own text. That channel can be one end of a bridge, which is how a mesh
channel reaches phones and back.
"""
import calendar, hashlib, json, os, re, shutil, socket, subprocess, threading, time

from rfblur.plugin_api import Driver, RadioError, fingerprint, env
from .link import detail

NUMBER = re.compile(r"^\+?[0-9]{3,15}$")
POLL_S = 8
GROUP_MAX = 10
LINE_MOST = 1 << 20                  # a stream line longer than this is noise, dropped up to the next line end


def parse_conn(conn):
    m = re.fullmatch(r"sms:mm(?::(\d{1,3}))?", (conn or "").strip())
    if not m:
        raise RadioError("Enter the SMS modem as sms:mm (the first modem) or sms:mm:N (modem number N).")
    return m.group(1)


class Fd(int):
    """A stream rfblur opened for this radio and handed over as an inherited socket (`sms:tcp:fd:<n>`). One session:
    when it ends, rfblur ends this driver and starts it again with a new one."""


_FDS_TAKEN = set()


def take_fd(fd):
    if fd in _FDS_TAKEN:
        raise RadioError("The stream ended. rfblur opens it again.")
    _FDS_TAKEN.add(fd)
    try:
        return socket.socket(fileno=int(fd))
    except OSError:
        raise RadioError("The stream was not handed to the driver.")


def stream_fd(conn):
    """The descriptor of an sms:tcp: companion stream, or None for the modem form. rfblur serves SMS over a companion
    (a cellular modem on another box) as one JSON object a line."""
    conn = (conn or "").strip()
    m = re.fullmatch(r"sms:tcp:fd:(\d{1,6})", conn)
    if m:
        return Fd(int(m.group(1)))
    if conn.startswith("sms:tcp:"):
        raise RadioError("A stream is written sms:tcp:fd:N, N being the number rfblur gives.")
    return None


def clean_number(n):
    n = re.sub(r"[\s().-]", "", str(n or ""))
    return n if NUMBER.match(n) else None


STAMP = re.compile(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.\d+)?(Z|[+-]\d\d(?::?\d\d)?)")
STAMP_OLD = re.compile(r"(\d\d)(\d\d)(\d\d)(\d\d)(\d\d)(\d\d)([+-]\d\d)")


def stamp_time(stamp):
    """The time a text carries (the service centre's, set when the network took it from its sender) as seconds since
    1970, for rfblur's "Sent" time. The modem gives 2026-03-01T10:02:00-05:00 (the zone also as -05 or -0500); older
    ones 260301100200-20 (the zone in quarters of an hour). None when there is no time, or no zone to place it by."""
    s = str(stamp or "").strip()
    m = STAMP.fullmatch(s)
    try:
        if m:
            zone = m.group(7)
            off = 0 if zone == "Z" else (1 if zone[0] == "+" else -1) * (int(zone[1:3]) * 3600 + int(zone[-2:] if len(zone) > 3 else 0) * 60)
            return calendar.timegm(tuple(int(x) for x in m.groups()[:6]) + (0, 0, 0)) - off
        m = STAMP_OLD.fullmatch(s)
        if m:
            return calendar.timegm((2000 + int(m.group(1)),) + tuple(int(x) for x in m.groups()[1:6]) + (0, 0, 0)) - int(m.group(7)) * 900
    except (ValueError, OverflowError):
        pass
    return None


class SmsDriver(Driver):
    protocol, title, mark = "sms", "SMS (cellular modem)", "SM"
    capabilities = ("direct",)
    max_text = 300                              # two joined texts; the modem splits and joins them itself
    actions = (("signal", "Signal strength", "Reads the signal quality of the cellular modem as a percentage, with the state it reports, and shows it; nothing is sent.", [], {"automation": True}),)

    def start(self):
        self.allow = {clean_number(n) for n in self.options.get("allow") or [] if clean_number(n)}
        self.delete = bool(self.options.get("delete_read"))
        self.group = bool(self.options.get("group")) and 0 < len(self.allow) <= GROUP_MAX
        self.capabilities = ("direct", "channels") if self.group else ("direct",)
        self.me = {"id": "sms-modem", "name": "SMS modem"}
        self.alive = True
        self.fd = stream_fd(self.conn)
        if self.fd is not None:                                  # a cellular modem on a companion box, served as one JSON line a message
            self.stream, self.sock, self.seen_ids = True, None, {}
            self.reaches = self.options.get("companion_input") is True
            self.set_state("connecting")
            threading.Thread(target=self._run_stream, daemon=True).start()
            return
        self.stream = False
        self.index = parse_conn(self.conn)
        self.mmcli = env("MMCLI") or shutil.which("mmcli")       # the variable is for tests: a stand-in for the tool
        if not self.mmcli:
            raise RadioError("ModemManager (the mmcli tool) is not installed on this server.")
        self.modem, self.seen, self.first = None, {}, True       # seen: modem path -> the text's key
        self.read_file = self._read_file()
        self.read = self._load_read()
        self.set_state("connecting")
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.alive = False
        s = getattr(self, "sock", None)
        if s is not None:
            try:
                s.close()
            except Exception:
                pass
        self.set_state("disconnected")

    def _mm(self, *args, timeout=25):
        try:
            p = subprocess.run([self.mmcli, *args], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RadioError("The modem tool did not answer in time.")
        except OSError as e:
            self.emit("log", {"level": "warning", "text": "SMS: the modem tool could not be run: %s" % detail(e)})
            raise RadioError("The modem tool could not be run.")
        if p.returncode != 0:
            raise RadioError((p.stderr or p.stdout or "The modem refused.").strip().splitlines()[-1][:160])
        return p.stdout

    def _json(self, *args):
        try:
            d = json.loads(self._mm(*args, "-J"))
        except (ValueError, RecursionError):
            raise RadioError("The modem tool answered with something unreadable.")
        if not isinstance(d, dict):
            raise RadioError("The modem tool answered in a form this driver does not know.")
        return d

    def _find(self):
        listed = self._json("-L").get("modem-list")
        modems = [m for m in listed if isinstance(m, str)] if isinstance(listed, list) else []
        if self.index is not None:
            modems = [m for m in modems if m.rsplit("/", 1)[-1] == self.index]
        if not modems:
            raise RadioError("No cellular modem was found." if self.index is None else "Modem %s was not found." % self.index)
        return modems[0]

    # ---- what was read, kept across restarts
    def _read_file(self):
        data = env("DATA")
        if not data:
            return None
        return os.path.join(data, "drivers", "sms-read-%s.json" % hashlib.sha256(self.conn.strip().encode()).hexdigest()[:12])

    def _load_read(self):
        try:
            with open(self.read_file) as f:
                return {str(k) for k in json.load(f).get("read") or []}
        except (TypeError, OSError, ValueError, AttributeError):
            return set()

    def _save_read(self):
        if not self.read_file:
            return
        try:
            os.makedirs(os.path.dirname(self.read_file), mode=0o700, exist_ok=True)
            tmp = self.read_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"read": sorted(self.read)}, f)
            os.replace(tmp, self.read_file)
        except OSError as e:
            self.emit("log", {"level": "warning", "text": "Could not keep the list of texts read (%s)." % (str(e)[:80] or "error")})

    @staticmethod
    def _key(path, number, text, stamp):
        """The same text keeps the same key across restarts: its number, time stamp and words (the modem's path when it gives no time)."""
        return hashlib.sha256(("%s|%s|%s" % (number, stamp or path, text)).encode()).hexdigest()[:24]

    def _run(self):
        while self.alive:
            try:
                if self.modem is None:
                    self.modem = self._find()
                    own = ((self._json("-m", self.modem).get("modem") or {}).get("generic") or {}).get("own-numbers") or []
                    if own and clean_number(own[0]):
                        self.me = {"id": clean_number(own[0]), "name": "SMS %s" % clean_number(own[0])}
                    self.set_state("connected")
                self._poll()
            except RadioError as e:
                self.modem = None
                if self.alive:
                    self.set_state("error", str(e))
            except Exception as e:              # never stop reading for good: anything unexpected is shown and tried again
                self.modem = None
                if self.alive:
                    self.emit("log", {"level": "warning", "text": "SMS: reading the modem failed: %s" % detail(e)})
                    self.set_state("error", "Reading the modem failed. Trying again.")
            for _ in range(POLL_S * 2):
                if not self.alive:
                    return
                time.sleep(0.5)

    def _poll(self):
        paths = self._json("-m", self.modem, "--messaging-list-sms").get("modem.messaging.sms") or []
        paths = [p for p in paths if isinstance(p, str)] if isinstance(paths, list) else []
        before = set(self.read)
        for path in paths:
            if path in self.seen:
                continue
            sms = self._json("-s", path).get("sms")
            sms = sms if isinstance(sms, dict) else {}
            content, props = sms.get("content"), sms.get("properties")
            content, props = (content if isinstance(content, dict) else {}), (props if isinstance(props, dict) else {})
            state = props.get("state") or ""
            if state == "receiving":
                continue                        # a long text still arriving in parts: read it next time
            number, text = clean_number(content.get("number")), content.get("text")
            text = text.strip() if isinstance(text, str) else ""        # words only: anything else the tool gives there is not a text
            key = self._key(path, number, text, props.get("timestamp"))
            self.seen[path] = key
            if state != "received" or not number or not text or text == "--" or key in self.read:
                continue                        # (in self.read: read before the radio last started)
            self.read.add(key)
            pkt = {"t": time.time(), "dir": "rx", "via": "radio", "src": number, "dst": self.me["id"], "kind": "text", "packet_id": key, "info": {"stored": self.first}, "facts": []}
            if not self.allow or number in self.allow:
                where = {"channel": 0} if self.group else {"peer": number}
                pkt.update({"channel": 0, "dst": "^all"} if self.group else {})
                pkt["facts"] = [{"fact": "node", "node_id": number, "long_name": number, "short_name": number[-4:], "hw": "Phone", "role": "SMS"},
                                dict({"fact": "message", "direction": "rx", "from_id": number, "from_name": number, "text": text[:1600], "t_sent": stamp_time(props.get("timestamp"))}, **where)]
            else:
                pkt["info"]["not_allowed"] = True     # logged only: no node and no message for a number not on the list
            self.emit("packet", pkt)
            if self.delete:
                try:
                    self._mm("-m", self.modem, "--messaging-delete-sms=" + path)
                except RadioError:
                    pass
        self.seen = {p: k for p, k in self.seen.items() if p in paths}
        self.read &= set(self.seen.values())    # only what is still on the modem needs remembering
        if self.read != before:
            self._save_read()
        self.first = False

    def _run_stream(self):
        """Read the companion's SMS stream (sms:tcp:fd:N): one JSON object a line, for one session. When it ends, say so
        and stop; rfblur opens it again with a new descriptor."""
        s = None
        why = "The stream ended. rfblur opens it again."
        try:
            s = take_fd(self.fd)
            self.sock = s
            s.settimeout(5)
            self.set_state("connected")
            buf = b""
            while self.alive:
                try:
                    data = s.recv(4096)
                except socket.timeout:
                    continue
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    self._take_line(line)
                if len(buf) > LINE_MOST:
                    buf = b""
        except Exception as e:
            why = "%s rfblur opens the stream again." % detail(e)
        finally:
            self.sock = None
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
        if self.alive:
            self.set_state("error", why)

    def _take_line(self, line):
        try:
            ev = json.loads(line.decode("utf-8", "replace").strip() or "null")
        except (ValueError, RecursionError):
            return
        if not isinstance(ev, dict):
            return
        event = ev.get("event")
        if event == "sms":
            self._stream_message(ev)
        elif event == "error":
            d = ev.get("detail")
            if isinstance(d, str) and d:
                self.emit("log", {"level": "warning", "text": "SMS: %s" % d[:200]})
        # "sent", "state", "status", "done", "not_quiet" and anything unknown: ignored

    def _stream_message(self, ev):
        """One inbound SMS from the companion stream, turned into the same packet the modem path builds."""
        if ev.get("state") and ev.get("state") != "received":
            return
        number, text = clean_number(ev.get("number")), ev.get("text")
        text = text.strip() if isinstance(text, str) else ""
        if not number or not text:
            return
        mid = ev.get("id")
        key = str(mid) if mid is not None else self._key("", number, text, ev.get("timestamp"))
        if key in self.seen_ids:                             # rfblur replays the latest messages on connect; dedupe by id
            return
        self.seen_ids[key] = True
        if len(self.seen_ids) > 4096:                        # bound the memory of a long session
            for old in list(self.seen_ids)[:1024]:
                del self.seen_ids[old]
        pkt = {"t": time.time(), "dir": "rx", "via": "radio", "src": number, "dst": self.me["id"], "kind": "text", "packet_id": key, "info": {"stored": bool(ev.get("stored"))}, "facts": []}
        if not self.allow or number in self.allow:
            where = {"channel": 0} if self.group else {"peer": number}
            pkt.update({"channel": 0, "dst": "^all"} if self.group else {})
            pkt["facts"] = [{"fact": "node", "node_id": number, "long_name": number, "short_name": number[-4:], "hw": "Phone", "role": "SMS"},
                            dict({"fact": "message", "direction": "rx", "from_id": number, "from_name": number, "text": text[:1600], "t_sent": stamp_time(ev.get("timestamp"))}, **where)]
        else:
            pkt["info"]["not_allowed"] = True
        self.emit("packet", pkt)

    def channels(self):
        if not self.group:
            return []
        return [{"index": 0, "used": True, "name": "Text group (%d numbers)" % len(self.allow), "primary": True, "private": True, "key_b64": "",
                 "fp": fingerprint(",".join(sorted(self.allow)).encode()), "precision": None, "title": ""}]

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        if not peer and self.group:
            sent, missed = [], []
            for n in sorted(self.allow):        # each number on its own: one that fails does not stop the rest, nor make them go twice on a resend
                try:
                    sent.append(self._one(text, n))
                except RadioError as e:
                    missed.append((n, str(e)))
            if not sent:
                raise RadioError(missed[0][1])
            if missed:
                return dict(sent[0], ack="failed: not sent to %s (%s); the other %d numbers have it" % (", ".join(n for n, _ in missed), missed[0][1][:80], len(sent)))
            return dict(sent[0], ack="sent")
        return self._one(text, peer)

    def _one(self, text, peer):
        number = clean_number(peer)
        if not number:
            raise RadioError("A text goes to a phone number: open a direct conversation with the number (digits, with the country code after a +).")
        if self.allow and number not in self.allow:
            raise RadioError("That number is not on this modem's list of allowed numbers.")
        text = re.sub(r"[\x00-\x1f]", " ", str(text)).strip()
        if not text or len(text) > self.max_text:
            raise RadioError("A text holds up to %d characters." % self.max_text)
        if self.stream:
            if not self.reaches:
                raise RadioError("Transmitting is not allowed for this device.")
            sock = self.sock
            if sock is None or self.state != "connected":
                raise RadioError("The SMS stream is not connected.")
            try:
                sock.sendall((json.dumps({"op": "send", "number": number, "text": text}) + "\n").encode())
            except OSError:
                raise RadioError("The text could not be sent over the stream.")
            return {"packet_id": "", "from_id": self.me["id"], "from_name": self.me["name"], "ack": "sent"}
        if self.modem is None or self.state != "connected":
            raise RadioError("The modem is not connected.")
        # mmcli takes the value in either kind of quote and has no escape: use the one the text does not contain, so
        # the person's characters go as written (a curly quote would make the whole text UCS-2: 70 characters a part, not 160)
        if "'" in text:
            q, text = '"', text.replace('"', "\u201d")
        else:
            q = "'"
        made = self._mm("-m", self.modem, "--messaging-create-sms=text=%s%s%s,number='%s'" % (q, text, q, number))
        m = re.search(r"(/\S*/SMS/\d+)", made)
        if not m:
            raise RadioError("The modem did not take the text.")
        self.seen[m.group(1)] = ""
        self._mm("-s", m.group(1), "--send", timeout=60)
        return {"packet_id": m.group(1).rsplit("/", 1)[-1], "from_id": self.me["id"], "from_name": self.me["name"], "ack": "sent"}

    def action(self, name):
        if name != "signal" or self.modem is None:
            raise RadioError("Unknown action." if name != "signal" else "The modem is not connected.")
        g = (self._json("-m", self.modem).get("modem") or {}).get("generic") or {}
        quality = (g.get("signal-quality") or {}).get("value")
        return "Signal %s%%, %s" % (quality if quality not in (None, "--") else "?", g.get("state") or "state unknown")
