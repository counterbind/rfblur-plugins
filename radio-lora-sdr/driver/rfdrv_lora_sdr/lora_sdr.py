"""Meshtastic heard with a software-defined radio, receive only.

An SDR receiver (an RTL-SDR and the like) with a LoRa decoder hears every Meshtastic packet in range on the
frequency and preset it is tuned to, including ones a single radio would not hand over. rfblur does not run the
decoder: it takes the frames the decoder puts out and reads them, decrypting with the channel keys it is given.
Nothing is ever transmitted.

Where the frames come from, written as the radio's connection:
  sdr:udp:PORT             the decoder sends each frame to this server as one UDP datagram
  sdr:tcp:HOST:PORT        rfblur connects and reads one frame a line
  sdr:zmq:tcp://HOST:PORT  a ZeroMQ publisher, as the gr-lora_sdr flowgraphs of the Meshtastic_SDR project use
A frame is the LoRa payload as it was on the air (the 16-byte Meshtastic header and what follows): raw bytes, the
same as hexadecimal text, or JSON {"payload": "<hex>", "rssi": -97, "snr": 6.5}.
"""
import base64, binascii, json, math, re, socket, threading, time

from rfblur.plugin_api import Driver, RadioError, fingerprint
from .link import Backoff, detail, num, plain
from rfdrv_meshtastic.meshtastic_driver import Seen, is_private, read_packet
from rfdrv_meshtastic_mqtt.meshtastic_mqtt import channel_hash, envelope_to_packet


class Fd(int):
    """A stream rfblur opened for this radio and handed to the driver as an inherited socket (`lora-sdr:listen:fd:<n>` in the
    connection). It is one session: when it ends, rfblur ends this driver and starts it again with a new one."""


_FDS_TAKEN = set()


def take_fd(fd):
    """the socket behind a `fd:<n>`; a second time for the same one means the stream ended and rfblur is opening another"""
    if fd in _FDS_TAKEN:
        raise RadioError("The stream ended. rfblur opens it again.")
    _FDS_TAKEN.add(fd)
    try:
        return socket.socket(fileno=int(fd))
    except OSError:
        raise RadioError("The stream was not handed to the driver.")


HEADER = 16
RETRY_S = (2, 60)                # seconds before the decoder's output is tried again: at first, and at most
LINE_MOST = 65536               # bytes of a decoder's text with no line end in it that are kept


def parse_conn(conn):
    conn = (conn or "").strip()
    m = re.fullmatch(r"lora-sdr:listen:fd:(\d{1,6})", conn)
    if m:
        return "stream", Fd(int(m.group(1))), 0
    if conn.startswith("lora-sdr:listen:"):
        raise RadioError("A stream is written lora-sdr:listen:fd:N, N being the number rfblur gives.")
    try:
        if conn.startswith("sdr:udp:") and 1 <= int(conn[8:]) <= 65535:
            return "udp", "", int(conn[8:])
        if conn.startswith("sdr:tcp:"):
            host, _, port = conn[8:].rpartition(":")
            if host and 1 <= int(port) <= 65535:
                return "tcp", host, int(port)
        if conn.startswith("sdr:zmq:tcp://"):
            host, _, port = conn[14:].rpartition(":")
            if host and 1 <= int(port) <= 65535:
                return "zmq", host, int(port)
    except ValueError:
        pass
    raise RadioError("Enter the decoder's output as sdr:udp:PORT, sdr:tcp:HOST:PORT or sdr:zmq:tcp://HOST:PORT.")


def read_frame(data):
    """What a decoder sent -> (frame bytes, rssi, snr), or None. A frame comes as hex, as JSON with the hex in payload
    (or data), or as the raw bytes. Text that is none of these (a decoder's status line, a JSON payload that is not
    hex) is not a frame: read as bytes it would make up nodes that are not there."""
    rssi = snr = None
    text = None
    try:
        text = data.decode("ascii").strip()
    except UnicodeDecodeError:
        pass
    if text is not None:
        if text[:1] == "{":
            try:
                d = json.loads(text)
            except (ValueError, RecursionError):            # broken, or nested deeper than Python reads: not a frame
                return None
            if not isinstance(d, dict):
                return None
            rssi, snr, text = d.get("rssi"), d.get("snr"), d.get("payload") or d.get("data") or ""
            if not isinstance(text, str):
                return None
            text = text.strip()
        if not (len(text) >= HEADER * 2 and len(text) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in text)):
            return None
        data = binascii.unhexlify(text)
    return (data, rssi, snr) if HEADER < len(data) <= 256 else None


def frame_to_packet(frame, channels, rssi=None, snr=None):
    """A LoRa frame as it was on the air -> the packet as the Meshtastic library would hand it over, or None."""
    from meshtastic.protobuf import mesh_pb2, mqtt_pb2
    if len(frame) <= HEADER:
        return None
    to, frm, pid = (int.from_bytes(frame[i:i + 4], "little") for i in (0, 4, 8))
    flags, chan = frame[12], frame[13]
    if not frm or not pid:
        return None
    mp = mesh_pb2.MeshPacket(to=to, id=pid, hop_limit=flags & 0x07, want_ack=bool(flags & 0x08), hop_start=(flags >> 5) & 0x07, channel=chan, encrypted=bytes(frame[HEADER:]), rx_time=int(time.time()))
    setattr(mp, "from", frm)
    snr, rssi = num(snr, -100, 100), num(rssi, -200, 50)     # decibels that can be; a decoder's figure that cannot (1e300, not-a-number) is
    if snr is not None:                                      # left out and the frame is kept: it used to be lost with its figure
        mp.rx_snr = float(snr)
    if rssi is not None:
        mp.rx_rssi = int(rssi)
    # everything heard on the air is logged: a frame on none of our channels stays in the packet log as encrypted traffic
    pkt = envelope_to_packet(mqtt_pb2.ServiceEnvelope(packet=mp, channel_id="").SerializeToString(), channels, keep_unknown=True)
    if pkt:
        pkt["viaMqtt"] = bool(flags & 0x10)             # heard on the air; the flag says whether it had come through a broker on its way
        if "decoded" in pkt:                            # which of our channels it was on: the one whose mark the frame carries
            pkt["channel"] = next((i for i, c in enumerate(channels) if channel_hash(c["name"], c["key"]) == chan), 0)
    return pkt


class LoraSdrDriver(Driver):
    protocol, title, mark = "lora-sdr", "LoRa by SDR (receive only)", "SD"
    capabilities = ("receive_only", "channels", "position", "telemetry")
    max_text = 0

    def start(self):
        self.kind, self.host, self.port = parse_conn(self.conn)
        o = self.options
        self.chans = [{"name": str(c.get("name") or "LongFast"), "key": base64.b64decode(c.get("key_b64") or "AQ==")} for c in (o.get("channels") or [{"name": "LongFast", "key_b64": "AQ=="}])]
        self.me = {"id": "sdr-listener", "name": o.get("name") or "SDR listener"}
        self.alive, self.heard, self.unread = True, 0, 0
        self.set_facts(mode="lora", can_transmit=False)        # the decoder is tuned elsewhere: its frequency is not known here, and nothing is ever sent
        self.set_state("connecting")
        threading.Thread(target=self._listen, daemon=True).start()

    def stop(self):
        self.alive = False
        self.set_state("disconnected")

    def _take(self, data):
        try:
            got = read_frame(data)
        except Exception:                                    # whatever one line holds, the link stays up
            got = None
        if not got:
            return
        self.heard += 1
        try:
            pkt = frame_to_packet(got[0], self.chans, got[1], got[2])
            if not hasattr(self, "_seen"):
                self._seen = Seen()
            if pkt and self._seen.again(pkt["from"], pkt.get("id")):
                return                                       # the same packet relayed by another node
            ev = read_packet(pkt, 0) if pkt else None
            if ev:
                self.emit("packet", ev)
            else:
                self.unread += 1
        except Exception as e:
            self.emit("log", {"level": "warning", "text": "SDR frame not read: %s" % e})

    def _listen(self):
        """Read the decoder's output for as long as the radio is wanted. An output that gave something and then ended
        is tried again after 2 seconds; the wait grows (to a minute) only while it gives nothing at all. A stream rfblur handed over is one session, read until it ends."""
        if self.kind == "stream":
            self._listen_stream()
            return
        back = Backoff(*RETRY_S)
        while self.alive:
            s = sock = None
            self.got = False                                      # set once this session has received something
            try:
                if self.kind == "udp":
                    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    s.bind(("0.0.0.0", self.port))
                    s.settimeout(2)
                    self.set_state("connected")
                    while self.alive:
                        try:
                            data = s.recvfrom(4096)[0]
                        except socket.timeout:
                            continue
                        self.got = True
                        self._take(data)
                elif self.kind == "tcp":
                    s = socket.create_connection((self.host, self.port), timeout=10)
                    s.settimeout(5)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)     # a quiet decoder is not an error; a dead link is found by keepalive
                    self.set_state("connected")
                    buf = b""
                    while self.alive:
                        try:
                            data = s.recv(4096)
                        except socket.timeout:
                            continue
                        if not data:
                            raise RadioError("The decoder closed the connection.")
                        self.got = True
                        buf += data
                        while b"\n" in buf:
                            line, buf = buf.split(b"\n", 1)
                            self._take(line.strip())
                        if len(buf) > LINE_MOST:                  # no frame is this long: noise, dropped up to the next line end
                            buf = b""
                else:
                    try:
                        import zmq
                    except ImportError:
                        self.set_state("error", "Reading a ZeroMQ publisher needs the pyzmq package on this server (pip install pyzmq).")
                        return
                    sock = zmq.Context.instance().socket(zmq.SUB)
                    sock.setsockopt(zmq.SUBSCRIBE, b"")
                    sock.setsockopt(zmq.RCVTIMEO, 2000)
                    sock.connect("tcp://%s:%d" % (self.host, self.port))
                    self.set_state("connected")
                    while self.alive:
                        try:
                            data = sock.recv()
                        except zmq.Again:
                            continue
                        self.got = True
                        self._take(data)
                why = "The decoder closed the connection."
            except Exception as e:              # a network error, or anything else (a ZeroMQ error after a network change): said, and tried again, not a silent end
                why = plain(e)
                if self.alive:
                    text = detail(e)
                    if text != getattr(self, "_logged", None):
                        self._logged = text
                        self.emit("log", {"level": "warning", "text": "SDR decoder: %s" % text})
            finally:
                for x in (s, sock):
                    try:
                        if x is not None:
                            x.close()
                    except Exception:
                        pass
            if not self.alive:
                return
            if self.got:
                back.good()
            wait = back.next()
            self.set_state("error", "%s Trying again in %d s." % (why, math.ceil(wait)))
            end = time.time() + wait
            while self.alive and time.time() < end:
                time.sleep(max(0.0, min(0.5, end - time.time())))

    def _listen_stream(self):
        """A stream rfblur opened and handed over (lora-sdr:listen:fd:N): read a frame a line until it ends, then say so and
        stop. rfblur opens it again with a new descriptor; receive-only, so nothing is ever sent back."""
        s = None
        why = "The stream ended. rfblur opens it again."
        try:
            s = take_fd(self.host)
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
                    self._take(line.strip())
                if len(buf) > LINE_MOST:                      # no frame is this long: noise, dropped up to the next line end
                    buf = b""
        except Exception as e:
            why = "%s rfblur opens the stream again." % plain(e)
        finally:
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
        if self.alive:
            self.set_state("error", why)

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        raise RadioError("An SDR only listens. Nothing can be sent with it.")

    def channels(self):
        return [{"index": i, "used": True, "name": c["name"], "primary": i == 0, "private": is_private(c["key"]), "precision": None, "title": "",
                 "key_b64": base64.b64encode(c["key"]).decode(), "fp": fingerprint(c["key"])} for i, c in enumerate(self.chans)]
