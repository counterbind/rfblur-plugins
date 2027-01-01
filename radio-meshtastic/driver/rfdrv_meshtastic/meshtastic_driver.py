"""Meshtastic: a node on a serial port (serial:/dev/ttyUSB0), on the network (tcp:HOST or tcp:HOST:PORT, which is
also how a Linux-native meshtasticd is reached), over Bluetooth (ble:ADDRESS), or over a stream rfblur opened
and handed to this driver as an inherited socket (meshtastic:stream:fd:N) for a companion's device (rfbind) — the
same framed Meshtastic API bytes either way. Uses the official meshtastic library.

One radio, one process: when the link is lost or cannot be opened, the driver reports why and ends. The host
starts a fresh process after a pause, so nothing the library leaves behind can pile up."""
import base64, hashlib, os, re, secrets, socket, struct, threading, time

from rfblur.plugin_api import Driver, RadioError, fingerprint
from . import meshtastic_settings as S
from . import voice as V
from .link import detail, num as within, plain

BROADCAST = 0xFFFFFFFF
MAX_CHANNELS = 8
DEFAULT_KEY = bytes.fromhex("d4f1bb3a20290759f0bcffabcf4e6901")   # the well-known key behind the one-byte "default" settings
# The rfblur channel: open to every rfblur user, its key published. The same key as MeshCore's "#rfblur" hashtag channel
# (the first 16 bytes of SHA-256 of "#rfblur"), so one rule gives both. Never the primary channel: on Meshtastic the
# primary channel's name sets the radio's frequency slot, so slot 0 would move the radio off its mesh.
RFBLUR_NAME, RFBLUR_KEY = "rfblur", hashlib.sha256(b"#rfblur").digest()[:16]
NOT_SLOT0 = ("The rfblur channel cannot go in slot 0: on Meshtastic the primary channel's name sets the radio's frequency, "
             "so this would move the radio off its mesh. Put it in slot 1 to 7.")
PORT_KIND = {"AUDIO_APP": "voice", "TEXT_MESSAGE_APP": "text", "POSITION_APP": "position", "NODEINFO_APP": "nodeinfo", "TELEMETRY_APP": "telemetry",
             "ROUTING_APP": "routing", "TRACEROUTE_APP": "traceroute", "NEIGHBORINFO_APP": "neighbors", "WAYPOINT_APP": "waypoint",
             "STORE_FORWARD_APP": "store_forward", "RANGE_TEST_APP": "range_test", "ADMIN_APP": "admin", "MAP_REPORT_APP": "map_report",
             "ATAK_PLUGIN": "atak", "ATAK_FORWARDER": "atak", "DETECTION_SENSOR_APP": "detection", "PAXCOUNTER_APP": "paxcounter"}
METRIC_SETS = ("deviceMetrics", "environmentMetrics", "powerMetrics", "airQualityMetrics", "localStats", "healthMetrics")
METRIC_NAMES = {"batteryLevel": "battery"}
# why a request to a node got no answer (the firmware's Routing.Error names), in words; any other name is shown as it is
ROUTING_WORDS = {"NO_ROUTE": "No route to the node.", "GOT_NAK": "The node refused the request.", "TIMEOUT": "The request timed out.",
                 "MAX_RETRANSMIT": "No response after several tries.", "NO_RESPONSE": "The node did not respond.",
                 "NO_CHANNEL": "The node does not have this channel.", "TOO_LARGE": "The request was too large.",
                 "DUTY_CYCLE_LIMIT": "The radio reached its duty cycle limit. Try again later.", "NOT_AUTHORIZED": "The node did not allow the request.",
                 "PKI_FAILED": "The node's key could not be used.", "PKI_UNKNOWN_PUBKEY": "The node does not know this radio's key.",
                 "PKI_SEND_FAIL_PUBLIC_KEY": "The radio does not have the node's key yet.", "RATE_LIMIT_EXCEEDED": "Too many requests. Try again later."}


def node_id(num):
    return "!%08x" % num


def is_private(psk):
    """A channel is private only with a real key of its own: not empty, not a one-byte stand-in for the well-known
    default key, not that default key (or one of its numbered variants) written out in full, and not the rfblur
    channel's key, which is published."""
    return len(psk) > 1 and not (len(psk) == 16 and psk[:15] == DEFAULT_KEY[:15]) and bytes(psk) != RFBLUR_KEY


class Fd(int):
    """a stream rfblur opened for this radio and handed over as an inherited socket (`meshtastic:stream:fd:<n>`)"""


_FDS_TAKEN = set()


def take_fd(fd):
    """the socket behind an `fd:<n>`; a second time for the same one means the stream ended and rfblur is opening another"""
    if fd in _FDS_TAKEN:
        raise RadioError("The stream ended. rfblur opens it again.")
    _FDS_TAKEN.add(fd)
    try:
        return socket.socket(fileno=int(fd))
    except OSError:
        raise RadioError("The stream was not handed to the driver.")


def _stream_interface(sock):
    """A Meshtastic link over the inherited socket of a companion's stream (rfbind), built on the library's TCPInterface: the Meshtastic API bytes
    (framed 0x94 0xC3 + length) are identical over this socket as over a TCP or serial link, so only the connecting is different. The class is made
    the first time it is needed, so importing this module does not pull in the meshtastic library. One connection: when the stream ends the reader
    reads end-of-file and this driver ends; rfblur opens a fresh one."""
    cls = getattr(_stream_interface, "_cls", None)
    if cls is None:
        import meshtastic.tcp_interface as _tcp

        class _StreamTCPInterface(_tcp.TCPInterface):
            def __init__(self, s):
                self._stream_sock = s
                super().__init__(hostname="companion")

            def myConnect(self):
                self.socket = self._stream_sock         # adopt the socket rfblur handed over; do not dial

            def _reconnect(self):
                self._wantExit = True                   # the companion stream is one connection; its end ends this driver, the host starts a fresh one

        cls = _stream_interface._cls = _StreamTCPInterface
    return cls(sock)


def parse_conn(conn):
    """-> ("serial", device), ("tcp", host, port), ("ble", address), or ("stream", Fd) for a companion's stream (meshtastic:stream:fd:N)."""
    conn = (conn or "").strip()
    m = re.fullmatch(r"meshtastic:stream:fd:(\d{1,6})", conn)
    if m:
        return ("stream", Fd(int(m.group(1))))
    if conn.startswith("meshtastic:stream"):
        raise RadioError("A stream is written meshtastic:stream:fd:N, N being the number rfblur gives.")
    if conn.startswith("tcp:"):
        host, _, port = conn[4:].rpartition(":")
        if not host:
            host, port = port, ""
        if not host or (port and not port.isdigit()):
            raise RadioError("Enter a network radio as tcp:HOST or tcp:HOST:PORT.")
        return ("tcp", host, int(port or 4403))
    if conn.startswith("serial:") and conn[7:]:
        return ("serial", conn[7:])
    if conn.startswith("ble:") and conn[4:].strip():
        return ("ble", conn[4:].strip())
    raise RadioError("Enter a Meshtastic radio as serial:/dev/ttyUSB0, tcp:HOST or ble:ADDRESS.")


def snake(name):
    return METRIC_NAMES.get(name) or re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def _plain(v, depth=0):
    """A decoded part of a packet as something JSON can carry, without the library's raw objects or long byte strings."""
    if isinstance(v, dict) and depth < 4:
        return {k: _plain(x, depth + 1) for k, x in v.items() if k != "raw"}
    if isinstance(v, (list, tuple)) and depth < 4:
        return [_plain(x, depth + 1) for x in v][:64]
    if isinstance(v, (bytes, bytearray)):
        return base64.b64encode(bytes(v)[:64]).decode()
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)[:120]


def hops_taken(packet):
    """How many times a packet was passed on before this radio heard it; None when that cannot be known.

    A packet says how many hops it started with and how many it has left; the difference is the answer. The library
    leaves every zero out of what it hands over, so a start of 0 looks the same as no start at all (firmware from
    before 2.3 sends none). A sender whose "number of hops" is 0 starts with 0: its packets were given no count here,
    though they can only have been heard from the sender itself. They are told apart by the relay byte (the last byte
    of the node this packet was heard from, firmware 2.6 on): no start, none left, and heard from its own sender is 0."""
    hop_start, hop_limit = packet.get("hopStart"), packet.get("hopLimit") or 0
    if hop_start is not None:
        return hop_start - hop_limit
    relay, frm = packet.get("relayNode"), packet.get("from")
    if not hop_limit and relay and frm is not None and relay == (frm & 0xFF):
        return 0
    return None


# ---- Meshtastic's TAK packets (port 72, ATAK_PLUGIN): what the official ATAK plugin sends and reads. A phone running
# ATAK with that plugin and its own radio needs no network: its position and chat travel as these packets.
# Names of teams and roles as TAK writes them, by the numbers the packet carries. The two the plugin cannot show
# (Dark_Blue, Dark_Green) and "unspecified" are never sent: the nearest plain color goes instead.
TAK_TEAMS = {1: "White", 2: "Yellow", 3: "Orange", 4: "Magenta", 5: "Red", 6: "Maroon", 7: "Purple", 8: "Dark Blue", 9: "Blue", 10: "Cyan", 11: "Teal", 12: "Green",
             13: "Dark Green", 14: "Brown"}
TAK_ROLES = {1: "Team Member", 2: "Team Lead", 3: "HQ", 4: "Sniper", 5: "Medic", 6: "Forward Observer", 7: "RTO", 8: "K9"}
TAK_TEAM_OUT = dict({v: k for k, v in TAK_TEAMS.items()}, **{"Dark Blue": 9, "Dark Green": 12})
TAK_ROLE_OUT = {v: k for k, v in TAK_ROLES.items()}
TAK_ROOM = "All Chat Rooms"


def read_tak(payload):
    """A TAK packet's payload in plain values, or {"compressed": True} for one whose words are still packed the way
    older radios pack them for the air (reading those needs a library this driver does not carry), or None."""
    try:
        from meshtastic.protobuf import atak_pb2
        t = atak_pb2.TAKPacket()
        t.ParseFromString(payload)
    except Exception:
        return {"compressed": True} if payload[:2] == b"\x08\x01" else None      # field 1 (is_compressed) true, then words that are not text
    if t.is_compressed:
        return {"compressed": True}
    uid, _, mid = t.contact.device_callsign.partition("|")
    out = {"callsign": t.contact.callsign[:60], "uid": uid[:120], "team": TAK_TEAMS.get(t.group.team, "Cyan"), "role": TAK_ROLES.get(t.group.role, "Team Member"),
           "battery": min(100, t.status.battery) if t.HasField("status") else None}
    which = t.WhichOneof("payload_variant")
    if which == "pli":
        lat, lon = t.pli.latitude_i / 1e7, t.pli.longitude_i / 1e7
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
            return None
        out["position"] = {"lat": lat, "lon": lon, "alt": t.pli.altitude or None, "speed": t.pli.speed, "course": t.pli.course}
    elif which == "chat":
        text = t.chat.message[:400]
        if text.startswith(("ACK:D:", "ACK:R:")) or not text:
            return None                               # a receipt for a direct line, not words for anyone
        out["chat"] = {"text": text, "to": (t.chat.to if t.chat.HasField("to") else TAK_ROOM)[:120], "id": mid[:80]}
    else:
        return None
    return out if out["uid"] or out["callsign"] else None


class Seen:
    """Packets already handed on, by (sender, packet id), for some minutes: a broker carries the same packet from every
    gateway that heard it, and a receiver on the air hears it again from every node that relays it."""

    def __init__(self, keep_s=600, most=20000):
        self.keep_s, self.most, self.t = keep_s, most, {}

    def again(self, frm, pid, now=None):
        if not pid:                                  # no packet id: nothing to tell copies apart by
            return False
        now = now or time.time()
        k = (frm, pid)
        if k in self.t and now - self.t[k] < self.keep_s:
            return True
        self.t[k] = now
        if len(self.t) > self.most:
            cut = now - self.keep_s
            self.t = {x: s for x, s in self.t.items() if s >= cut} if len(self.t) <= self.most * 2 else {}
        return False


def _when(rx_time):
    """When a packet arrived: the receiving radio's or gateway's stamp while it is plausible, else now. A clock that was
    never set (1970) or runs ahead would put a message at the wrong end of the conversation for good."""
    now = time.time()
    return rx_time if isinstance(rx_time, (int, float)) and now - 7 * 86400 < rx_time <= now + 300 else now


def _place(lat, lon):
    return isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and -90 <= lat <= 90 and -180 <= lon <= 180


def _auth(packet, direct, to_me, private_channel, via):
    """How far a text message proves who sent it, only on positive proof. `keyed`: a public-key (PKC) direct message to this radio, never one that came through MQTT. `channel`:
    on a channel with a real key of its own, never through MQTT (the broker is not the channel). Anything else says nothing (it counts as claimed)."""
    if via == "mqtt":
        return {}
    if packet.get("pkiEncrypted") and direct and to_me:
        return {"auth": "keyed"}
    if private_channel and not direct:
        return {"auth": "channel"}
    return {}


DATA_PORTS = (256, 511)       # Meshtastic's private port numbers (PRIVATE_APP is 256): an app of data frames is one of them, written as its number


def data_app(port):
    """The app a packet's port is for data frames ("256" to "511"), or None: the library names a known port (PRIVATE_APP) and gives an unknown one as its number."""
    if port == "PRIVATE_APP":
        return "256"
    if isinstance(port, int) and not isinstance(port, bool) and DATA_PORTS[0] <= port <= DATA_PORTS[1]:
        return str(port)
    return None


def read_packet(packet, my_num, private=()):
    """A packet as the library hands it over -> the packet event for the core (see base.py), or None to ignore it. `private` is the set of this radio's
    channel numbers that have a real key of their own: a message there is `auth: channel`; a public-key direct message is `auth: keyed`; anything else says nothing."""
    frm, to = packet.get("from"), packet.get("to")
    if frm is None or frm in (0, BROADCAST):          # the broadcast address sends nothing: a forged or garbled sender
        return None
    d = packet.get("decoded") or {}
    port = d.get("portnum")
    nid = node_id(frm)
    ch = packet.get("channel", 0) or 0
    hop_limit = packet.get("hopLimit")
    hops = hops_taken(packet)
    direct = to not in (None, BROADCAST)
    raw = packet.get("raw")
    try:
        raw = raw.SerializeToString() if raw is not None else b""
    except Exception:
        raw = b""
    snr, rssi = within(packet.get("rxSnr"), -100, 100), within(packet.get("rxRssi"), -200, 50)      # a reading that cannot be is left out; the packet is kept
    out = {"t": _when(packet.get("rxTime")), "dir": "rx", "via": "mqtt" if packet.get("viaMqtt") else "radio", "src": nid,
           "dst": node_id(to) if direct else "^all", "channel": ch, "kind": PORT_KIND.get(port) or (str(port).lower() if port else "encrypted"),
           "packet_id": packet.get("id"), "hops": hops, "hop_limit": hop_limit, "snr": snr, "rssi": rssi,
           "raw_b64": base64.b64encode(raw).decode() if raw else None, "size": len(raw) or None,
           "info": {k: v for k, v in (("want_ack", packet.get("wantAck")), ("relay_node", packet.get("relayNode")), ("next_hop", packet.get("nextHop")),
                                      ("request_id", d.get("requestId")), ("pki", packet.get("pkiEncrypted"))) if v}}
    facts = out["facts"] = []
    if frm != my_num:
        facts.append({"fact": "node", "node_id": nid, "snr": snr, "rssi": rssi, "hops": hops, "via": out["via"]})
    if port in ("TEXT_MESSAGE_APP", "RANGE_TEST_APP"):
        # RANGE_TEST_APP: the Range Test module's "seq N" packets, shown as text on their channel as Meshtastic's own
        # app does, so a person sees them and Automation can answer the tester
        if direct and to != my_num:
            return out                          # a direct message between two other nodes: logged, not shown as chat
        text = d.get("text")
        if text is None:
            text = (d.get("payload") or b"").decode("utf-8", "replace")
        if port == "RANGE_TEST_APP" and not text.strip():
            return out
        facts.append({"fact": "message", "direction": "rx", "channel": None if direct else ch, "peer": nid if direct else None, "from_id": nid,
                      "text": text, "reply_to": d.get("replyId") or None, "emoji": bool(d.get("emoji")),
                      **_auth(packet, direct, to == my_num, ch in private, out["via"])})
    elif port == "POSITION_APP":
        p = d.get("position") or {}
        if _place(p.get("latitude"), p.get("longitude")):
            facts.append({"fact": "position", "node_id": nid, "lat": p["latitude"], "lon": p["longitude"], "alt": within(p.get("altitude"), -1500, 100000),
                          "channel": ch, "precision": p.get("precisionBits")})
    elif port == "NODEINFO_APP":
        u = d.get("user") or {}
        facts.append({"fact": "node", "node_id": nid, "long_name": u.get("longName"), "short_name": u.get("shortName"), "hw": u.get("hwModel"),
                      "role": u.get("role"), "public_key": u.get("publicKey")})
    elif port == "TELEMETRY_APP":
        tm = d.get("telemetry") or {}
        values = {}
        for name in METRIC_SETS:
            for k, v in (tm.get(name) or {}).items():
                if within(v, -1e12, 1e12) is not None:
                    values[snake(k)] = v
        if values:
            facts.append({"fact": "metric", "node_id": nid, "values": values})
        dm = tm.get("deviceMetrics") or {}
        battery, volts = within(dm.get("batteryLevel"), 0, 101), within(dm.get("voltage"), 0, 1000)      # (101: on external power)
        if battery is not None or volts is not None:
            facts.append({"fact": "node", "node_id": nid, "battery": battery, "voltage": volts, "heard": frm != my_num})
    elif port == "WAYPOINT_APP":
        w = d.get("waypoint") or {}
        if w.get("id"):
            lat, lon = (w.get("latitudeI") or 0) * 1e-7, (w.get("longitudeI") or 0) * 1e-7
            if not _place(lat, lon):
                return out
            icon = w.get("icon")
            facts.append({"fact": "waypoint", "wp_id": w["id"], "name": w.get("name"), "description": w.get("description"), "lat": lat, "lon": lon,
                          "icon": chr(icon) if isinstance(icon, int) and icon > 0 else None, "expire": w.get("expire"), "from_id": nid,
                          "locked_to": node_id(w["lockedTo"]) if w.get("lockedTo") else None, "deleted": not w.get("expire") or (lat == 0 and lon == 0)})
    elif port == "ROUTING_APP":
        rid = d.get("requestId")
        if rid:
            err = (d.get("routing") or {}).get("errorReason", "NONE")
            # an answer from this radio itself only means "sent"; from another node it means "received"
            facts.append({"fact": "ack", "packet_id": rid, "ack": ("delivered" if frm != my_num else "sent") if err == "NONE" else "failed: " + str(err)})
    app = data_app(port)
    if app and frm != my_num and (not direct or to == my_num) and isinstance(d.get("payload"), (bytes, bytearray)) and 0 < len(d["payload"]) <= 1024:
        # a frame of an application of its own on a private port: handed to the plugins that were granted this app on this radio (radios:data), nobody else
        facts.append({"fact": "data", "app": app, "src": nid, "channel": ch, "direct": direct, "data_b64": base64.b64encode(bytes(d["payload"])).decode()})
    if port == "ATAK_PLUGIN" and isinstance(d.get("payload"), (bytes, bytearray)):
        tak = read_tak(bytes(d["payload"]))
        if tak:
            out["info"]["tak"] = tak                  # who and where, or what was said: for the plugin that brings such phones into TAK
    if port and port not in ("TEXT_MESSAGE_APP", "ROUTING_APP"):
        body = next((v for k, v in d.items() if isinstance(v, dict) and k != "raw"), None)
        if body:
            out["info"]["decoded"] = _plain(body)
    return out


# ---- contact links: what the phone apps show as a QR code for "Share contact". The part after # is a SharedContact
# (the node's number, its names and its public key), base64 for links with the padding left off.
CONTACT_LINK = "https://meshtastic.org/v/#"
_CONTACT = re.compile(r"meshtastic\.org/v/?(?:\?[^#\s]*)?#([A-Za-z0-9_\-+/=]+)", re.I)


def _unb64(text):
    text = text.replace("+", "-").replace("/", "_").rstrip("=")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def read_contact_link(text):
    """A contact link -> {node_id, long_name, short_name, hw, role, public_key (base64)}. The link may stand anywhere
    in the text (a message, a QR code's text)."""
    from meshtastic.protobuf import admin_pb2, config_pb2, mesh_pb2
    m = _CONTACT.search(str(text or ""))
    if not m:
        raise RadioError("That is not a Meshtastic contact link. One begins with https://meshtastic.org/v/#")
    try:
        c = admin_pb2.SharedContact()
        c.ParseFromString(_unb64(m.group(1)))
    except Exception:
        raise RadioError("That contact link could not be read: part of it is missing or changed.")
    num = c.node_num
    if not num and re.fullmatch(r"![0-9a-fA-F]{8}", c.user.id or ""):
        num = int(c.user.id[1:], 16)
    if not num or num == BROADCAST:
        raise RadioError("That contact link names no node.")
    key = bytes(c.user.public_key)
    if len(key) != 32:
        raise RadioError("That contact link carries no key, so there is nothing to add. A node in licensed (amateur) mode has none.")
    out = {"node_id": node_id(num), "long_name": c.user.long_name[:39], "short_name": c.user.short_name[:4], "hw": None, "role": None,
           "public_key": base64.b64encode(key).decode()}
    for field, enum, value in (("hw", mesh_pb2.HardwareModel, c.user.hw_model), ("role", config_pb2.Config.DeviceConfig.Role, c.user.role)):
        try:
            out[field] = enum.Name(value) if value or field == "role" else None
        except ValueError:
            pass
    return out


def contact_link(num, user):
    """The contact link for a node. user: as the Meshtastic library keeps it ({longName, shortName, hwModel, role,
    publicKey (base64), macaddr, isLicensed, isUnmessagable})."""
    from meshtastic.protobuf import admin_pb2, config_pb2, mesh_pb2
    c = admin_pb2.SharedContact()
    c.node_num = num
    c.user.id = node_id(num)
    c.user.long_name = str(user.get("longName") or "")[:39]
    c.user.short_name = str(user.get("shortName") or "")[:4]
    for field, enum, value in (("hw_model", mesh_pb2.HardwareModel, user.get("hwModel")), ("role", config_pb2.Config.DeviceConfig.Role, user.get("role"))):
        if value and value != "UNSET":
            try:
                setattr(c.user, field, enum.Value(str(value)))
            except ValueError:
                pass
    for field, value in (("public_key", user.get("publicKey")), ("macaddr", user.get("macaddr"))):
        if value:
            try:
                setattr(c.user, field, base64.b64decode(value))
            except ValueError:
                pass
    if user.get("isLicensed"):
        c.user.is_licensed = True
    if user.get("isUnmessagable"):
        c.user.is_unmessagable = True
    return CONTACT_LINK + base64.urlsafe_b64encode(c.SerializeToString()).decode().rstrip("=")


def nodedb_facts(n):
    """What the radio already knows about a node when we connect, as facts (not a packet: nothing was heard just now)."""
    num = n.get("num")
    if num is None:
        return []
    u, pos, dm = n.get("user") or {}, n.get("position") or {}, n.get("deviceMetrics") or {}
    nid = node_id(num)
    facts = [{"fact": "node", "node_id": nid, "long_name": u.get("longName"), "short_name": u.get("shortName"), "hw": u.get("hwModel"), "role": u.get("role"),
              "public_key": u.get("publicKey"), "snr": within(n.get("snr"), -100, 100), "hops": n.get("hopsAway"), "battery": within(dm.get("batteryLevel"), 0, 101), "voltage": within(dm.get("voltage"), 0, 1000),
              "last_heard": n.get("lastHeard"), "heard": bool(n.get("lastHeard"))}]
    if _place(pos.get("latitude"), pos.get("longitude")) and (pos.get("time") or n.get("lastHeard")):
        facts.append({"fact": "position", "node_id": nid, "lat": pos["latitude"], "lon": pos["longitude"], "alt": within(pos.get("altitude"), -1500, 100000),
                      "precision": pos.get("precisionBits"), "source": "nodedb", "t": pos.get("time") or n.get("lastHeard"), "once": True})
    return facts



def guard_reader(skipped, heard=None):
    """The radio library's handling of one frame from the radio, kept from failing its reader: a frame it cannot take
    (node details without a number or an id, a packet from the broadcast address) raised inside the library, which
    printed the error and, on a Bluetooth link, ended its reading for good. Such a frame is skipped and counted.
    heard(), when given, is told of every frame: the radio is there and talking."""
    from meshtastic.mesh_interface import MeshInterface
    whole = getattr(MeshInterface._handleFromRadio, "whole", MeshInterface._handleFromRadio)

    def _handleFromRadio(self, data):
        try:
            if heard:
                heard()
            return whole(self, data)
        except Exception as e:
            try:
                skipped(e)
            except Exception:
                pass
    _handleFromRadio.whole = whole
    MeshInterface._handleFromRadio = _handleFromRadio

NOT_TAKING = "The radio is not taking messages."
LOST = "The connection to the radio was lost."


class NotTaking(RadioError):
    """The radio has no room for what was handed to it, or does not read what is written to it."""

    def __init__(self):
        super().__init__(NOT_TAKING)


PRESET_BANDWIDTH_HZ = {"LONG_FAST": 250000, "LONG_SLOW": 125000, "VERY_LONG_SLOW": 62500, "LONG_MODERATE": 125000, "MEDIUM_SLOW": 250000, "MEDIUM_FAST": 250000,
                       "SHORT_SLOW": 250000, "SHORT_FAST": 250000, "SHORT_TURBO": 500000}


# the presets' spreading factor and coding rate (the denominator of 4/x); bandwidth is in PRESET_BANDWIDTH_HZ
PRESET_SF_CR = {"LONG_FAST": (11, 5), "LONG_SLOW": (12, 8), "VERY_LONG_SLOW": (12, 8), "LONG_MODERATE": (11, 8), "MEDIUM_SLOW": (10, 5), "MEDIUM_FAST": (9, 5),
                "SHORT_SLOW": (8, 5), "SHORT_FAST": (7, 5), "SHORT_TURBO": (7, 5)}
HEADER_BYTES = 16 + 4          # the radio header, and the protobuf around the payload
PREAMBLE = 16
# the share of the hour each region lets a node transmit, where the law sets one (percent): EU 868 MHz sub-band for the default channel
REGION_DUTY = {"EU_868": 10, "EU_433": 10, "UA_868": 1, "UA_433": 10}


def estimate_airtime(lora, size):
    """Seconds on air of one packet with `size` bytes of payload, from the radio's LoRa settings ({use_preset, modem_preset, bandwidth (kHz), spread_factor, coding_rate}),
    or None when they do not say enough."""
    from rfblur.plugin_api import lora_airtime_s
    if lora.get("use_preset", True):
        preset = str(lora.get("modem_preset") or "LONG_FAST")
        bw, (sf, cr) = PRESET_BANDWIDTH_HZ.get(preset), PRESET_SF_CR.get(preset, (None, None))
    else:
        bw = {31: 31250, 62: 62500, 7: 7800, 10: 10400, 15: 15600, 20: 20800, 41: 41700}.get(int(lora.get("bandwidth") or 0), int(round(float(lora.get("bandwidth") or 0) * 1000)))
        sf, cr = int(lora.get("spread_factor") or 0), int(lora.get("coding_rate") or 5)
    if not bw or not sf:
        return None
    return lora_airtime_s(int(size) + HEADER_BYTES, sf, bw, cr, preamble=PREAMBLE)


def lora_facts(lc):
    """The standard radio facts a Meshtastic radio's LoRa settings give: mode, the bandwidth of its preset (or the one set by hand), its region as a band
    plan key (us, eu_868...), the transmit power when one is set (0 means the region's highest) and the frequency only when it is set by hand
    (otherwise the firmware chooses it from the region and the channel name, and rfblur does not work it out)."""
    out = {"mode": "lora"}
    if REGION_DUTY.get(str(lc.get("region") or "")):
        out["duty_cycle_pct"] = REGION_DUTY[str(lc["region"])]       # suggested as the radio's airtime limit; the owner decides
    bw = PRESET_BANDWIDTH_HZ.get(lc.get("modem_preset")) if lc.get("use_preset") else int(round(float(lc.get("bandwidth") or 0) * 1000))
    if bw:
        out["bandwidth_hz"] = bw
    region = str(lc.get("region") or "")
    if region and region != "UNSET":
        out["region"] = region.lower()
        out["region_label"] = region                 # the radio's own word for it ("EU_868"), as it says it
    if lc.get("tx_power"):
        out["tx_power_dbm"] = lc["tx_power"]
    if lc.get("override_frequency"):
        out["tx_hz"] = out["rx_hz"] = int(round(float(lc["override_frequency"]) * 1e6))
    return out


class MeshtasticDriver(Driver):
    protocol, title, mark = "meshtastic", "Meshtastic", "MT"
    # ("acks_always": every text goes out asking for an acknowledgement, and the firmware answers each within a minute or
    # two, with success or with why not; one it never reports on is then shown as not confirmed, see rfblur's core/radios.py)
    capabilities = ("channels", "direct", "position", "acks", "acks_always", "replies", "reactions", "telemetry", "mqtt_marks", "waypoints", "store_forward",
                    "node_tool_channel",         # node_tool(channel=): the server says which channel to ask a node's position on
                    "pki_only")                 # send_text(pki=True): the text goes locked with the node's public key or is refused, never in the clear and never with a channel key
    # every extra says whether it transmits (the one transmit gate follows this; see drivers/base.py)
    transmits = ("send_text", "send_waypoint", "delete_waypoint", "remote_set", "remote_action", "remote_settings", "ptt_begin", "ptt_audio", "ptt_end", "send_tak", "send_data", "store_forward_history")   # (ptt_end sends the last piece of a voice: the gate lets the end of a transmission through)
    quiet = ("airtime_estimate", "remote_sections", "silence", "ptt_check", "has_key", "add_contact", "read_contact", "contact_code", "favorite")
    data_apps = ((256, 511, "Meshtastic private application ports (256 to 511): the ports of text, position, telemetry, routing and admin traffic are all below 256, so these frames are never taken for them"),)
    ptt_drop = True                 # ptt_end(drop=True) ends a voice press and sends nothing more (rfblur is dark)
    airtime = True                  # the time on air of a send is worked out from the radio's LoRa settings (airtime_estimate)
    extras = ("airtime_estimate", "send_data", "send_waypoint", "delete_waypoint", "store_forward_history", "remote_sections", "remote_settings", "remote_set", "remote_action", "silence",
              "ptt_check", "ptt_begin", "ptt_audio", "ptt_end", "has_key", "add_contact", "read_contact", "contact_code", "favorite", "send_tak")
    max_text = 200
    key_lengths, max_name, slots_shift = (0, 1, 16, 32), 11, True
    DEFAULT_PRECISION = 0                   # a new channel shares no position until told otherwise (options that turn something on start off)
    known_channels = ((RFBLUR_NAME, base64.b64encode(RFBLUR_KEY).decode(),
                       "The rfblur channel: open to everyone who uses rfblur, and to anyone with its published key. Your position is not shared on it unless you choose to."),)
    node_tools = (("position", "Request position"), ("trace", "Trace route"), ("nodeinfo", "Request its key"), ("device", "Request device readings"),
                  ("sensors", "Request sensor readings"), ("power", "Request power readings"), ("air", "Request air quality"))
    # (id, label, question to confirm, does, effects): the last two are what automation reads (docs/PLUGIN-HOST.md, Actions). The
    # factory reset says nothing about itself on purpose: it erases the radio's channels and keys for good, so it is a button for a person only.
    actions = (("reboot", "Restart radio", "Restart this radio now?",
                "Restarts this Meshtastic radio about two seconds after the request; it is off the air and disconnected from rfblur for a short time while it starts again.", ["changes_data"], {"automation": False}),
               ("shutdown", "Shut down radio", "Shut down this radio? It must then be turned on again manually.",
                "Shuts this Meshtastic radio down about two seconds after the request, so that it stops sending and receiving until someone starts it again by hand, which changes the radio's state until then.", ["changes_data"], {"automation": False}),
               ("nodedb_reset", "Clear radio node list", "Clear the node list stored on the radio itself? It fills again as nodes are heard.",
                "Clears the list of nodes stored on the radio itself; the radio fills the list again as it hears nodes, and rfblur's own list of nodes is not changed.", ["changes_data"], {"automation": False}),
               ("factory_reset", "Factory reset", "Reset this radio to factory settings? Its channels, keys and settings will be lost. Create a backup first."))
    backup_parts = (("owner", "Names"), ("channels", "Channels and keys"), ("config", "Device settings"), ("module_config", "Module settings"))

    def start(self):
        self.kind = parse_conn(self.conn)
        self.iface, self.my_num = None, None
        self.lock = threading.RLock()            # one conversation with the radio at a time
        self.set_state("connecting")
        threading.Thread(target=self._open, daemon=True, name="meshtastic-open").start()

    def stop(self):
        self._stopping = True
        iface, self.iface = self.iface, None
        if iface is not None:
            try:
                iface.close()
            except Exception:
                pass
        self.set_state("disconnected")

    def _end(self, why):
        """Say why and end the process; the host starts a fresh one after a pause."""
        self.set_state("error", why)
        time.sleep(0.2)                           # let the line out
        os._exit(3)

    # ---- a radio that stops taking what it is handed. The radio library waits without limit for a free place in the
    # radio's own queue (a radio that stopped reading never reports one), and writes to a network radio without limit
    # (a full buffer holds the write for good). Every call here runs one at a time, so one send that waited held every
    # later call on the radio. Both waits end after a few seconds: the send is refused in plain words, the radio is
    # shown as it is (not as connected), and it is connected again once it answers.
    QUEUE_WAIT_S = 10                # for a free place in the radio's queue
    WRITE_WAIT_S = 10                # for the radio to take what is written to it (network and serial links)
    PROBE_S, GIVE_UP_S = 5, 60       # while it takes nothing: ask it every so often; with no word from it at all, start again

    def _bound(self, iface):
        """Put the limits on one link of the radio library (on this object only: the library on disk is as it came)."""
        waiting = threading.local()
        has_space = self._has_space = iface._queueHasFreeSpace
        try:                                     # the library's own waits for an answer (300 s as it comes) are no longer than ours
            iface._timeout.expireTimeout = min(iface._timeout.expireTimeout, self.REMOTE_WAIT_S)
        except Exception:
            pass

        def _queueHasFreeSpace():
            if has_space():
                waiting.since = None
                return True
            now = time.monotonic()
            if getattr(waiting, "since", None) is None:
                waiting.since = now
            if now - waiting.since >= self.QUEUE_WAIT_S:
                waiting.since = None
                self._stall(iface)
                raise NotTaking()
            return False
        iface._queueHasFreeSpace = _queueHasFreeSpace
        if getattr(iface, "socket", None) is not None:       # a network radio: a write that is not taken fails; it is not waited for without end
            def limits():
                iface.socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", int(self.WRITE_WAIT_S), int(self.WRITE_WAIT_S % 1 * 1e6)))
                iface.socket.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            limits()
            connect = iface.myConnect

            def myConnect():                     # the library connects again in place when the radio closes the link: the new link has the limits too
                connect()
                limits()
            iface.myConnect = myConnect

            def _writeBytes(b):                  # (the library's own would connect again from inside the write, for half a minute)
                at = iface.socket
                if at is None:
                    return
                try:
                    at.sendall(b)
                except OSError as e:
                    self._stall(iface, broken=e)
                    raise NotTaking()
            iface._writeBytes = _writeBytes
        elif getattr(iface, "stream", None) is not None:
            try:
                iface.stream.write_timeout = self.WRITE_WAIT_S
            except Exception:
                pass
            write = iface._writeBytes

            def _writeBytes(b):
                try:
                    write(b)
                except OSError as e:             # pyserial's errors are of this kind, a write that timed out among them
                    self._stall(iface, broken=e)
                    raise NotTaking()
            iface._writeBytes = _writeBytes
        beat = iface.sendHeartbeat

        def sendHeartbeat():                     # the library's own timer: a refusal there is ours to handle, not a traceback
            try:
                beat()
            except RadioError:
                pass
        iface.sendHeartbeat = sendHeartbeat

    def _stall(self, iface, broken=None):
        """The radio took nothing for too long. What was waiting to go is dropped (it must not go out later, unasked),
        the state says so, and the radio is asked now and then until it answers. A write that failed part way leaves
        the link unusable: the process ends and rfblur connects again."""
        if getattr(self, "_stopping", False) or iface is not self.iface and self.iface is not None:
            return
        for k in [k for k, v in list(iface.queue.items()) if v]:
            iface.queue.pop(k, None)
        if broken is not None:
            self.emit("log", {"level": "warning", "text": "Meshtastic: writing to the radio failed: %s" % detail(broken)})
        first = not getattr(self, "_stalled", None)
        self._stalled = time.monotonic()
        self.set_state("error", NOT_TAKING)
        if broken is not None:
            t = threading.Timer(0.5, self._end, args=(NOT_TAKING,))      # after the refusal has been answered
            t.daemon = True
            t.start()
        elif first:
            threading.Thread(target=self._probe, args=(iface,), daemon=True, name="meshtastic-probe").start()

    def _probe(self, iface):
        from meshtastic.protobuf import mesh_pb2
        began = self._stalled
        while not getattr(self, "_stopping", False) and self.iface is iface:
            if getattr(self, "_heard_at", 0) > self._stalled and self._has_space():      # it answers, and has room again
                self._stalled = None
                self.set_state("connected")
                return
            if time.monotonic() - began >= self.GIVE_UP_S:
                return self._end(NOT_TAKING)
            try:                                 # a heartbeat, written directly: current firmware answers it with the state of its queue
                beat = mesh_pb2.ToRadio()
                beat.heartbeat.CopyFrom(mesh_pb2.Heartbeat())
                iface._sendToRadioImpl(beat)
            except Exception:
                return                           # (a failed write has said so and ends the process)
            end = time.monotonic() + self.PROBE_S
            while time.monotonic() < end and not getattr(self, "_stopping", False) and getattr(self, "_heard_at", 0) <= self._stalled:
                time.sleep(0.1)

    def _open(self):
        try:
            from pubsub import pub
            import meshtastic.serial_interface, meshtastic.tcp_interface
            guard_reader(self._skipped, lambda: setattr(self, "_heard_at", time.monotonic()))
            pub.subscribe(self._on_receive, "meshtastic.receive")
            pub.subscribe(self._on_lost, "meshtastic.connection.lost")
            if self.kind[0] == "tcp":
                iface = meshtastic.tcp_interface.TCPInterface(hostname=self.kind[1], portNumber=self.kind[2])
            elif self.kind[0] == "stream":
                iface = _stream_interface(take_fd(self.kind[1]))         # a companion's device (rfbind), over the socket rfblur handed over
            elif self.kind[0] == "ble":
                import meshtastic.ble_interface
                iface = meshtastic.ble_interface.BLEInterface(self.kind[1])
            else:
                iface = meshtastic.serial_interface.SerialInterface(devPath=self.kind[1])
            for _ in range(120):
                if iface.myInfo is not None and iface.localNode and iface.localNode.localConfig is not None:
                    break
                time.sleep(0.25)
            else:
                raise RadioError("The radio did not send its settings.")
            self.my_num = iface.myInfo.my_node_num
            u = (iface.getMyNodeInfo() or {}).get("user") or {}
            try:                                 # whether direct messages need the other node's key (shown on nodes without one)
                pki = len(bytes(iface.localNode.localConfig.security.private_key)) == 32 and not u.get("isLicensed")
            except AttributeError:
                pki = False
            self.me = {"id": node_id(self.my_num), "name": u.get("longName") or node_id(self.my_num), "short_name": u.get("shortName"), "hw": u.get("hwModel"), "pki": pki}
            facts = [f for n in list((iface.nodes or {}).values()) for f in nodedb_facts(n)]
            self.emit("packet", {"nolog": True, "t": time.time(), "facts": facts})
            self._bound(iface)
            self.iface = iface
            self._say_facts(iface)
            self.set_state("connected")
        except Exception as e:
            if getattr(self, "_stopping", False):
                return
            self.emit("log", {"level": "warning", "text": "Meshtastic: %s" % detail(e)})      # the technical text: in the log
            self._end("The radio did not send its settings." if "Timed out waiting for connection completion" in str(e) else plain(e))

    def _skipped(self, exc):
        """A frame the radio library could not take: said once a minute at most, with how many."""
        now = time.time()
        self._skips = getattr(self, "_skips", 0) + 1
        if now - getattr(self, "_skip_said", 0) >= 60:
            n, self._skips, self._skip_said = self._skips, 0, now
            self.emit("log", {"level": "warning", "text": "%s from the radio could not be read (%s) and %s skipped." % (
                "A frame" if n == 1 else "%d frames" % n, (str(exc)[:120] or exc.__class__.__name__), "was" if n == 1 else "were")})

    def _on_lost(self, interface=None):
        if not getattr(self, "_stopping", False):
            self._end(LOST)

    def _private_channels(self):
        """Channel numbers with a real key of their own (is_private), from the radio's own settings; none when they cannot be read."""
        try:
            return {i for i, c in enumerate(self._iface().localNode.channels or []) if c.role != 0 and is_private(bytes(c.settings.psk))}
        except Exception:
            return set()

    def _on_receive(self, packet, interface=None):
        try:
            ev = read_packet(packet, self.my_num, self._private_channels())
            if ev:
                self.emit("packet", ev)
        except Exception as e:
            self.emit("log", {"level": "warning", "text": "packet not read: %s" % e})
        d = packet.get("decoded") or {}
        if d.get("portnum") == "POSITION_APP" and packet.get("from") not in (None, self.my_num):
            # the channel a node shares its position on: a node answers a position request only on a channel where it
            # shares its position (firmware: no reply where the channel's position precision is 0), so it is asked there
            # (a node may share it on several channels, each as precisely as that channel allows: the most precise is asked)
            nid = packet.get("fromId") or "!%08x" % int(packet["from"])
            bits = int((d.get("position") or {}).get("precisionBits") or 0)
            self.__dict__.setdefault("_pos_ch", {}).setdefault(nid, {})[int(packet.get("channel") or 0)] = (bits, time.time())
        if d.get("portnum") == "ROUTING_APP" and (d.get("routing") or {}).get("errorReason") == "PKI_SEND_FAIL_PUBLIC_KEY":
            # the radio itself refused a direct message: it has no key for that node, whatever the copy of its list here says
            self._drop_key(self.__dict__.get("_dm_peers", {}).get(d.get("requestId")))
        if d.get("portnum") == "AUDIO_APP" and packet.get("from") not in (None, self.my_num):
            try:
                self._heard_voice(packet, d)
            except Exception as e:               # a damaged voice packet is logged, never lost in the radio library
                self.emit("log", {"level": "warning", "text": "voice packet not played: %s" % (str(e)[:120] or e.__class__.__name__)})

    # ---- push-to-talk voice, as stock Meshtastic's Audio module does it (voice.py)
    def _heard_voice(self, packet, d):
        """A voice packet heard: its sound (16-bit PCM, 8 kHz) for the page to play, or why it cannot be played."""
        ev = {"from": node_id(packet["from"]), "channel": packet.get("channel", 0) or 0, "t": time.time(), "packet_id": packet.get("id")}
        try:
            bitrate, pcm = V.read_payload(d.get("payload") or b"")
            ev.update(bitrate=bitrate, pcm=base64.b64encode(pcm).decode(), ms=len(pcm) * 1000 // (2 * V.RATE))
        except V.VoiceError as e:
            ev["error"] = str(e)
        self.emit("ptt", ev)

    def _lora(self):
        """The radio's LoRa settings by name: region, preset or bandwidth, spreading factor and coding rate."""
        from meshtastic.protobuf import config_pb2
        lc = self._iface().localNode.localConfig.lora
        L = config_pb2.Config.LoRaConfig
        return {"region": L.RegionCode.Name(lc.region), "use_preset": bool(lc.use_preset), "modem_preset": L.ModemPreset.Name(lc.modem_preset),
                "bandwidth": lc.bandwidth, "spread_factor": lc.spread_factor, "coding_rate": lc.coding_rate,
                "tx_power": lc.tx_power, "override_frequency": lc.override_frequency}

    def _say_facts(self, iface):
        """The standard radio facts (core/radiofacts.py) from what the radio's own LoRa settings say; what it does not say is left out."""
        try:
            from meshtastic.protobuf import config_pb2
            lc = iface.localNode.localConfig.lora
            L = config_pb2.Config.LoRaConfig
            self.set_facts(**lora_facts({"region": L.RegionCode.Name(lc.region), "use_preset": bool(lc.use_preset), "modem_preset": L.ModemPreset.Name(lc.modem_preset),
                                         "bandwidth": lc.bandwidth, "tx_power": lc.tx_power, "override_frequency": lc.override_frequency}))
        except Exception:
            pass

    def ptt_check(self):
        """Whether this radio may send voice now: {ok, why, kbps, max_s}."""
        lora = self._lora()
        why = V.may_send(lora)
        return {"ok": why is None, "why": why or "", "kbps": V.channel_kbps(lora), "max_s": V.MAX_SECONDS}

    def ptt_begin(self, channel=0):
        """The button pressed: voice to everyone on a channel follows with ptt_audio, until ptt_end. One person talks
        at a time on a radio: the session returned names this press, and a press already sounding is not cut into."""
        why = V.may_send(self._lora())
        if why:
            raise RadioError(why)
        ch = int(channel or 0)
        if not 0 <= ch <= 7:
            raise RadioError("Channel not found.")
        busy = getattr(self, "_ptt", None)
        if busy and time.time() - busy["last"] < 5:           # a press whose page went quiet for 5 s is over
            raise RadioError("Someone else is talking on this radio. Try again when they let go.")
        try:
            self._ptt = {"channel": ch, "sender": V.Sender(), "sent": 0, "session": secrets.token_hex(8), "last": time.time()}
        except V.VoiceError as e:
            raise RadioError(str(e))
        return {"ok": True, "max_s": V.MAX_SECONDS, "session": self._ptt["session"]}

    def _ptt_of(self, session):
        p = getattr(self, "_ptt", None)
        if not p:
            raise RadioError("Press the button first.")
        if session and session != p["session"]:
            raise RadioError("Your turn to talk has ended.")
        return p

    def ptt_audio(self, pcm, session=""):
        """More sound while the button is held (base64 of 16-bit PCM at 8 kHz): each full packet goes out at once."""
        p = self._ptt_of(session)
        p["last"] = time.time()
        try:
            data = base64.b64decode(pcm or "")
            out = p["sender"].add(data[: len(data) // 2 * 2])
        except V.VoiceError as e:
            self.ptt_end(session)
            raise RadioError(str(e))
        except ValueError:
            raise RadioError("That is not valid audio data.")
        for payload in out:
            self._send_voice(p, payload)
        return {"sent": p["sent"], "seconds": round(p["sender"].seconds, 1)}

    def ptt_end(self, session="", drop=False):
        """The button let go: what is left goes out as a last, shorter packet. drop (rfblur is dark): the press ends and what is left is let go, nothing is sent."""
        p = getattr(self, "_ptt", None)
        if not p or (session and session != p["session"]):
            return {"sent": 0}                        # nothing of this press is left to send
        self._ptt = None
        if drop:
            return {"sent": p["sent"], "seconds": round(p["sender"].seconds, 1), "dropped": True}
        for payload in p["sender"].end():
            self._send_voice(p, payload)
        return {"sent": p["sent"], "seconds": round(p["sender"].seconds, 1)}

    def _send_voice(self, p, payload):
        from meshtastic.protobuf import mesh_pb2
        pkt = self._iface().sendData(payload, destinationId=BROADCAST, portNum=V.PORT, wantAck=False, channelIndex=p["channel"],
                                     priority=mesh_pb2.MeshPacket.Priority.MAX)
        p["sent"] += 1
        self.emit("packet", {"t": time.time(), "dir": "tx", "src": self.me["id"], "dst": "^all", "channel": p["channel"], "kind": "voice",
                             "packet_id": getattr(pkt, "id", None), "bytes": len(payload)})

    def _iface(self):
        if self.state != "connected" or self.iface is None:
            if getattr(self, "_stalled", None) and self.iface is not None:
                raise NotTaking()                # said at once while it lasts: no call waits on such a radio again
            raise RadioError("The radio is not connected.")
        return self.iface

    # ---- the radio's own limits on what a program may hand it (the firmware's PhoneAPI): a text at most every 2 seconds,
    # a position, waypoint or request for readings every 10, a route trace every 30. Anything sooner the radio drops,
    # and the program is not always told (seen on a real radio: the second of two texts stayed "pending" for good).
    # Texts wait their turn here, so a quick second message, a reaction, or several messages sent by a program all go;
    # the others, which a person asks for, are refused at once with the time left.
    PACE = {"data": 1.5, "text": 2.2, "position": 10.5, "waypoint": 10.5, "readings": 10.5, "trace": 30.5, "tak": 3.0}
    PACE_WORDS = {"position": "one position request every 10 seconds", "waypoint": "one waypoint every 10 seconds",
                  "readings": "one request for readings every 10 seconds", "trace": "one route trace every 30 seconds", "tak": "one TAK packet every 3 seconds"}

    def _pace(self, kind):
        last = self.__dict__.setdefault("_paced", {})
        left = last.get(kind, 0) + self.PACE[kind] - time.monotonic()
        if left > 0 and kind in ("text", "data"):
            time.sleep(left)
        elif left > 0:
            raise RadioError("The radio accepts %s. Try again in %d seconds." % (self.PACE_WORDS[kind], int(left) + 1))
        last[kind] = time.monotonic()

    def _pki_key(self, iface, peer):
        """The public key (32 bytes) a direct message to `peer` is locked with, or RadioError saying why it cannot be: this radio has no key of its own, it is in
        licensed mode (messages go unlocked), or it does not hold the node's key. Nothing falls back to a channel's key."""
        try:
            own = len(bytes(iface.localNode.localConfig.security.private_key)) == 32
        except AttributeError:
            own = False
        if not own:
            raise RadioError("This radio has no key of its own, so it cannot lock a direct message with a node's key.")
        if bool(((iface.getMyNodeInfo() or {}).get("user") or {}).get("isLicensed")):
            raise RadioError("This radio is in licensed mode, where messages are not locked with a key.")
        try:
            key = base64.b64decode(str((((iface.nodes or {}).get(peer) or {}).get("user") or {}).get("publicKey") or ""), validate=True)
        except ValueError:
            key = b""
        if len(key) != 32:
            raise RadioError("This radio does not have that node's public key.")
        return key

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False, pki=False):
        """pki=True: the text goes to `peer` locked with that node's public key (a PKC direct message), or it is refused here; it never goes in the clear or with a
        channel's key, whatever the firmware would do by itself."""
        if pki and (not peer or emoji):
            raise RadioError("A message locked with a node's key goes to one node, as a text.")
        if not text:
            raise RadioError("The message is empty.")
        if len(text.encode()) > self.max_text:
            raise RadioError("That message is too long for one packet (%d bytes maximum)." % self.max_text)
        if emoji and not reply_to:
            raise RadioError("A reaction must be a reply to a message.")
        self._iface()                            # not connected: said at once, not after the wait
        self._pace("text")
        with self.lock:
            iface = self._iface()
            if pki:                              # locked with the node's key, on the lock's own channel: the packet says so, and the radio refuses it when it cannot
                from meshtastic.protobuf import portnums_pb2
                key = self._pki_key(iface, peer)
                pkt = iface.sendData(text.encode("utf-8"), destinationId=peer, portNum=portnums_pb2.PortNum.TEXT_MESSAGE_APP, wantAck=True, channelIndex=0,
                                     pkiEncrypted=True, publicKey=key, **({"replyId": int(reply_to)} if reply_to else {}))
            elif emoji:                            # a reaction: the library's own sendText cannot mark one, so the packet is built here
                from meshtastic.protobuf import mesh_pb2, portnums_pb2
                if not reply_to:
                    raise RadioError("A reaction must be a reply to a message.")
                pkt = mesh_pb2.MeshPacket()
                pkt.channel = int(channel or 0)
                pkt.decoded.portnum = portnums_pb2.PortNum.TEXT_MESSAGE_APP
                pkt.decoded.payload = text.encode("utf-8")
                pkt.decoded.reply_id = int(reply_to)
                pkt.decoded.emoji = 1
                pkt = iface._sendPacket(pkt, peer or "^all", wantAck=True)
            else:
                more = {"replyId": int(reply_to)} if reply_to else {}
                pkt = iface.sendText(text, destinationId=peer or "^all", wantAck=True, channelIndex=int(channel or 0), **more)
        pid = getattr(pkt, "id", None) or None
        if peer and pid:                         # so a refusal for want of this node's key is known to be about this node
            sent = self.__dict__.setdefault("_dm_peers", {})
            sent[pid] = peer
            while len(sent) > 200:
                sent.pop(next(iter(sent)))
        return {"packet_id": pid, "from_id": self.me["id"], "from_name": self.me["name"]}

    def _drop_key(self, node_id, whole=False):
        """This program's own copy of the radio's node list said the radio holds a node's key (or the node), and the
        radio says otherwise: the copy is corrected, so has_key answers as the radio would."""
        iface = self.iface
        if iface is None or not node_id:
            return
        try:
            num = int(str(node_id).lstrip("!"), 16)
        except ValueError:
            return
        for table, k in ((iface.nodes, node_id), (getattr(iface, "nodesByNum", None), num)):
            if not table or k not in table:
                continue
            if whole:
                table.pop(k, None)
            else:
                (table[k].get("user") or {}).pop("publicKey", None)

    def _preset(self, iface):
        """The radio's modem preset as its apps write it: LongFast, MediumSlow, ... or Custom."""
        try:
            lora = iface.localNode.localConfig.lora
            if not lora.use_preset and (lora.bandwidth or lora.spread_factor):
                return "Custom"
            name = lora.DESCRIPTOR.fields_by_name["modem_preset"].enum_type.values_by_number[lora.modem_preset].name
            return "".join(w.capitalize() for w in name.split("_"))
        except Exception:
            return "LongFast"

    def channels(self):
        """Every slot, WITH keys: the core strips them for anyone below administrator."""
        with self.lock:
            iface = self._iface()
            preset, out = self._preset(iface), []
            chans = iface.localNode.channels or []
            for i in range(MAX_CHANNELS):
                c = chans[i] if i < len(chans) else None
                used = c is not None and c.role != 0
                psk = bytes(c.settings.psk) if used else b""
                private = used and is_private(psk)
                out.append({"index": i, "used": used, "name": c.settings.name if used else "", "primary": bool(used and c.role == 1), "private": private,
                            "key_b64": base64.b64encode(psk).decode() if used else "", "fp": fingerprint(psk) if used else "",
                            "precision": int(c.settings.module_settings.position_precision) if used else None,
                            # a channel with no name of its own goes by the radio's preset, as in Meshtastic's own apps
                            "title": "" if not used or c.settings.name else preset + ("" if private else " (public)")})
            return out

    def set_channel(self, index, name, key_b64, precision=None):
        from meshtastic.protobuf import channel_pb2
        key, index = base64.b64decode(key_b64 or ""), int(index)
        self.check_channel(name, key)
        if not 0 <= index < MAX_CHANNELS:
            raise RadioError("Meshtastic channel slots are 0 to %d." % (MAX_CHANNELS - 1))
        if precision is not None and not 0 <= int(precision) <= 32:
            raise RadioError("Position precision must be 0 (not shared) to 32 (exact).")
        with self.lock:
            node = self._iface().localNode
            if index > 0 and any(node.channels[i].role == 0 for i in range(1, index)):
                raise RadioError("Meshtastic channels must be contiguous. Fill the lower empty slot first.")
            ch = node.channels[index]
            rfblur = key == RFBLUR_KEY and name == RFBLUR_NAME
            if rfblur and index == 0:
                raise RadioError(NOT_SLOT0)
            if precision is None and ch.role == 0:
                precision = self.DEFAULT_PRECISION           # a new channel (the rfblur one too) shares no position unless asked; an existing one keeps its setting
            ch.index = index
            ch.role = channel_pb2.Channel.Role.PRIMARY if index == 0 else channel_pb2.Channel.Role.SECONDARY
            ch.settings.name, ch.settings.psk = name, key
            if precision is not None:
                ch.settings.module_settings.position_precision = int(precision)
            node.writeChannel(index)
            time.sleep(1.0)
        return self.channels()

    def clear_channel(self, index):
        index = int(index)
        if index == 0:
            raise RadioError("Slot 0 is the primary channel. Edit it instead of removing it.")
        with self.lock:
            node = self._iface().localNode
            if not 0 < index < len(node.channels) or node.channels[index].role == 0:
                raise RadioError("Slot %d is already empty." % index)
            node.deleteChannel(index)            # the library moves the channels above it down by one
            time.sleep(1.0)
        return self.channels()

    def silence(self, on):
        """Stop (or allow again) every transmission by the radio itself, beacons included. The radio restarts to apply it."""
        with self.lock:
            node = self._iface().localNode
            if bool(node.localConfig.lora.tx_enabled) == (not on):
                return "already " + ("silent" if on else "transmitting")
            node.localConfig.lora.tx_enabled = not on
            node.writeConfig("lora")
            time.sleep(1.0)
        return "transmitter " + ("off" if on else "on")

    # ---- asking a node
    def node_tool(self, name, node_id, channel=None):
        nid = node_id
        from meshtastic.protobuf import mesh_pb2, portnums_pb2, telemetry_pb2
        if name not in ("position", "trace", "nodeinfo") and name not in S.READINGS:
            raise RadioError("Unknown request.")
        if nid == self.me.get("id"):
            raise RadioError("That node is this radio itself.")
        with self.lock:
            iface = self._iface()
            ch = int(((iface.nodes or {}).get(nid) or {}).get("channel") or 0)
            if name == "position":                                  # where it shares its position, when known: as rfblur
                heard = self.__dict__.get("_pos_ch", {}).get(nid) or {}  # most precisely (channel=), or as heard since the start
                if heard:
                    ch = max(heard, key=lambda c: heard[c])
                if channel is not None and 0 <= int(channel) < 8:
                    ch = int(channel)
            answer = lambda p: self._tool_answer(name, nid, p)

            def asked(pkt, kind):               # the question itself goes in the packet log, beside its answer
                self.emit("packet", {"t": time.time(), "dir": "tx", "src": self.me["id"], "dst": nid, "channel": ch, "kind": kind,
                                     "packet_id": getattr(pkt, "id", None) or None, "info": {"want_response": True}, "facts": []})
            if name != "nodeinfo":
                self._pace("position" if name == "position" else "trace" if name == "trace" else "readings")
            if name == "position":
                asked(iface.sendData(mesh_pb2.Position(), destinationId=nid, portNum=portnums_pb2.PortNum.POSITION_APP, wantResponse=True, onResponse=answer, channelIndex=ch), "position")
                return "Position requested. The response will appear on the map."
            if name == "nodeinfo":
                # newer firmware sends a direct message only with the other node's public key (PKI_SEND_FAIL_PUBLIC_KEY
                # otherwise), which comes in its node details: send this radio's own details and ask for its in return
                from google.protobuf import json_format
                user = mesh_pb2.User()
                json_format.ParseDict((iface.getMyNodeInfo() or {}).get("user") or {}, user, ignore_unknown_fields=True)
                asked(iface.sendData(user, destinationId=nid, portNum=portnums_pb2.PortNum.NODEINFO_APP, wantResponse=True, onResponse=answer, channelIndex=ch), "nodeinfo")
                return "Sent this radio's details and asked for the node's, which include its key. The answer can take a minute, and nodes do not always answer."
            if name in S.READINGS:
                ask = telemetry_pb2.Telemetry()
                getattr(ask, S.READINGS[name][0]).SetInParent()          # an empty set of that kind says which kind is wanted
                asked(iface.sendData(ask, destinationId=nid, portNum=portnums_pb2.PortNum.TELEMETRY_APP, wantResponse=True, onResponse=answer, channelIndex=ch), "telemetry")
                return "Requested its %s. The response can take a minute." % S.READINGS[name][1]
            hops = int(iface.localNode.localConfig.lora.hop_limit or 3)
            asked(iface.sendData(mesh_pb2.RouteDiscovery(), destinationId=nid, portNum=portnums_pb2.PortNum.TRACEROUTE_APP, wantResponse=True, onResponse=answer,
                                 channelIndex=ch, hopLimit=hops), "traceroute")
            return "Route trace sent. The response can take a minute."

    def _tool_answer(self, tool, nid, p):
        try:
            d = p.get("decoded") or {}
            say = lambda **more: self.emit("tool", dict({"tool": tool, "node_id": nid, "t": time.time()}, **more))
            if d.get("portnum") == "ROUTING_APP":
                err = (d.get("routing") or {}).get("errorReason", "NONE")
                if err != "NONE":
                    say(ok=False, text=ROUTING_WORDS.get(str(err), "No response: " + str(err)))
                elif p.get("from") not in (None, self.my_num):
                    # the node itself acknowledged, and an answer would have come instead: it chose to send nothing back
                    why = {"position": "It shares its position on no channel it was asked on (its position precision there is off), or it has no position.",
                           "nodeinfo": "It may have answered a request from this radio a short while ago."}.get(tool, "It may not have that reading, or not share it.")
                    say(ok=False, text="The node received the request but sent nothing back. " + why)
            elif tool == "position":
                say(ok=True, text="position received")
            elif tool == "nodeinfo":
                got = (d.get("user") or {}).get("publicKey") or ((((self.iface.nodes or {}).get(nid) or {}).get("user") or {}).get("publicKey") if self.iface else None)
                say(ok=True, text="Its key has arrived: private messages to it can be sent now." if got else "Its details arrived, but without a key.")
            elif tool in S.READINGS:
                tm = d.get("telemetry") or {}
                rows = S.reading_rows(next((v for v in tm.values() if isinstance(v, dict)), {}))
                say(ok=True, rows=rows, text=", ".join("%s %s" % (r["label"], r["value"]) for r in rows) or "It has no %s to report." % S.READINGS[tool][1])
            else:
                say(ok=True, hops=S.route_hops(p, self.my_num), text="route found")
        except Exception as e:
            self.emit("log", {"level": "warning", "text": "answer to %s not read: %s" % (tool, e)})

    # ---- keys for direct messages: newer firmware sends a direct message only with the other node's public key in
    # the radio's own node list, and otherwise refuses it (PKI_SEND_FAIL_PUBLIC_KEY) and sends nothing
    def has_key(self, node_id):
        """Whether this radio can send node_id a private message now: it holds that node's public key, or it does not
        use keys for direct messages at all (no key of its own, or licensed amateur mode, where messages go unencrypted)."""
        with self.lock:
            iface = self._iface()
            try:
                own = len(bytes(iface.localNode.localConfig.security.private_key)) == 32
            except AttributeError:                       # firmware from before keys: direct messages use the channel's key
                own = False
            licensed = bool(((iface.getMyNodeInfo() or {}).get("user") or {}).get("isLicensed"))
            if not own or licensed:
                return True
            return bool((((iface.nodes or {}).get(node_id) or {}).get("user") or {}).get("publicKey"))

    def add_contact(self, node_id, user):
        """Put a node, with its public key, into the radio's own node list (the AdminMessage add_contact the phone apps
        use for shared contacts), so a private message can go to it at once. user: {long_name, short_name, hw, role,
        public_key (base64)}, as rfblur keeps them."""
        from meshtastic.protobuf import admin_pb2, config_pb2, mesh_pb2
        try:
            key = base64.b64decode(str(user.get("public_key") or ""), validate=True)
        except ValueError:
            key = b""
        if len(key) != 32:
            raise RadioError("That node's key is not a Meshtastic key.")
        try:
            num = int(str(node_id).lstrip("!"), 16)
        except ValueError:
            raise RadioError("That is not a Meshtastic node.")
        c = admin_pb2.SharedContact()
        c.node_num = num
        c.user.id = "!%08x" % num
        c.user.long_name = str(user.get("long_name") or "")[:39]
        c.user.short_name = str(user.get("short_name") or "")[:4]
        for field, enum, value in (("hw_model", mesh_pb2.HardwareModel, user.get("hw")), ("role", config_pb2.Config.DeviceConfig.Role, user.get("role"))):
            if value:
                try:
                    setattr(c.user, field, enum.Value(str(value)))
                except ValueError:
                    pass
        c.user.public_key = key
        msg = admin_pb2.AdminMessage()
        msg.add_contact.CopyFrom(c)
        with self.lock:
            iface = self._iface()
            iface.localNode._sendAdmin(msg)
            # the radio holds the key now; its own word reaches this program only with its next node update
            b64 = base64.b64encode(key).decode()
            for table, k in ((iface.nodes, c.user.id), (getattr(iface, "nodesByNum", None), num)):
                if table is not None:
                    entry = table.setdefault(k, {"num": num, "user": {"id": c.user.id}})
                    entry.setdefault("user", {"id": c.user.id})["publicKey"] = b64
        # the radio takes this in a moment later than a message handed to it right after (seen on a real radio: the
        # message was refused for want of the key, then the key went in), so it is given that moment here
        time.sleep(0.5)
        return True

    def favorite(self, node_id, on=True):
        """Mark a node as a favorite in the radio's own node list, or take the mark away. When its list is full the radio
        drops the node it has not heard for longest (and that node's key with it), never a favorite. Returns "set",
        "already" (nothing was sent) or "absent" (the radio does not have that node). One message to the radio itself,
        none on the air. Not on a Client Base radio: there a favorite is a node whose messages it always passes on (the
        firmware itself sets none there when a contact is added)."""
        from meshtastic.protobuf import config_pb2
        with self.lock:
            iface = self._iface()
            try:
                role = config_pb2.Config.DeviceConfig.Role.Name(iface.localNode.localConfig.device.role)
            except (AttributeError, ValueError):
                role = ""
            if role == "CLIENT_BASE":
                raise RadioError("This radio is a Client Base: there a favorite is a node whose messages it always passes on, so rfblur sets none.")
            node = (iface.nodes or {}).get(node_id)
            if node is None or node_id == self.me.get("id"):
                return "absent"
            if bool(node.get("isFavorite")) == bool(on):
                return "already"
            (iface.localNode.setFavorite if on else iface.localNode.removeFavorite)(node_id)
            node["isFavorite"] = bool(on)        # the radio's own word comes with its next node update
        return "set"

    def read_contact(self, text):
        """What a contact link says (see read_contact_link). Nothing is sent or changed."""
        return read_contact_link(text)

    def contact_code(self, node_id=None):
        """The contact link of this radio itself, or of a node in its list: {link, node_id, name}. Someone who reads it
        (as a QR code, with a phone app or rfblur) has that node's key without any radio traffic."""
        with self.lock:
            iface = self._iface()
            if node_id:
                node = (iface.nodes or {}).get(node_id) or {}
            else:
                node = iface.getMyNodeInfo() or {}
            user = dict(node.get("user") or {})
            num = node.get("num")
            if not node_id and not user.get("publicKey"):        # the radio's own key, from its settings, when its list does not say
                try:
                    own = bytes(iface.localNode.localConfig.security.public_key)
                except AttributeError:
                    own = b""
                if len(own) == 32:
                    user["publicKey"] = base64.b64encode(own).decode()
        if num is None:
            raise RadioError("That node is not in the radio's list.")
        if not user.get("publicKey"):
            raise RadioError("This radio has no key to share (it is in licensed mode, or its firmware is from before keys)." if not node_id
                             else "The radio has no key for that node yet.")
        return {"link": contact_link(num, user), "node_id": "!%08x" % num, "name": user.get("longName") or user.get("shortName") or ""}

    def forget_node(self, node_id):
        with self.lock:
            self._iface().localNode.removeNode(node_id)
            self._drop_key(node_id, whole=True)  # gone from the radio's list: gone from the copy here too
        return True

    def set_position(self, lat, lon, alt=None):
        with self.lock:
            self._iface().localNode.setFixedPosition(float(lat), float(lon), int(round(alt or 0)))
        self.emit("packet", {"nolog": True, "t": time.time(), "facts": [
            {"fact": "position", "node_id": node_id(self.my_num), "lat": float(lat), "lon": float(lon), "alt": alt, "precision": 32, "source": "station"}]})
        return True

    # ---- the radio's own settings
    def settings(self):
        """Every setting the radio holds, in the sections its own app shows them in. The list is read from the
        radio's settings as the library describes them, so newer firmware settings show up without work here."""
        with self.lock:
            iface = self._iface()
            u = (iface.getMyNodeInfo() or {}).get("user") or {}
            node = iface.localNode
            out = [{"key": "long_name", "section": "Names", "label": "Name", "kind": "text", "value": u.get("longName") or "", "max": 39},
                   {"key": "short_name", "section": "Names", "label": "Short name", "kind": "text", "value": u.get("shortName") or "", "max": 4,
                    "hint": "Up to 4 characters, shown on small screens."}]
            for where, name, title in S.SECTIONS:
                root = getattr(node, "localConfig" if where == "local" else "moduleConfig", None)
                if root is not None and name in root.DESCRIPTOR.fields_by_name:
                    S._describe(getattr(root, name), name, title, "", out)
                if name == "position":           # how closely the position is given is set for each channel
                    for i, c in enumerate(node.channels or []):
                        if c.role != 0:
                            now = int(c.settings.module_settings.position_precision)
                            extra = [] if any(p[0] == now for p in S.PRECISIONS) else [[now, "%d bits" % now]]
                            out.append({"key": "channel.%d.precision" % i, "section": title, "kind": "choice", "value": now, "choices": extra + [list(p) for p in S.PRECISIONS],
                                        "label": "Position shared on channel %d%s" % (i, ": " + c.settings.name if c.settings.name else " (default channel)" if i == 0 else ""),
                                        "hint": "How precisely this radio's position is shared with people on this channel."})
            meta = getattr(iface, "metadata", None)          # settings for hardware the radio says it lacks are shown but locked
            if meta is not None:
                for f in out:
                    for prefix, has, why in (("bluetooth.", "hasBluetooth", "This radio reports that it has no Bluetooth."),
                                             ("network.wifi_", "hasWifi", "This radio reports that it has no Wi-Fi."),
                                             ("network.eth_", "hasEthernet", "This radio reports that it has no Ethernet.")):
                        if f["key"].startswith(prefix) and not getattr(meta, has, True):
                            f["off"] = why
            for f in out:
                if f.get("secret") and f.get("value"):
                    f["value"], f["kept"] = "", True     # passwords are never sent to the page; empty means "leave as it is"
            return out

    def regions(self):
        """Meshtastic's own regions, each with its default preset (LongFast) and the region's highest legal power (0):
        the firmware works out the frequencies from the region."""
        from meshtastic.protobuf import config_pb2
        rc, mp = config_pb2.Config.LoRaConfig.RegionCode, config_pb2.Config.LoRaConfig.ModemPreset
        return [{"id": name, "name": S._choice("lora.region", name),
                 "values": {"lora.region": rc.Value(name), "lora.use_preset": True, "lora.modem_preset": mp.Value("LONG_FAST"), "lora.tx_power": 0},
                 "source": "Meshtastic's regions, with its default preset LongFast."}
                for name in rc.keys() if name != "UNSET"]

    def set_settings(self, values):
        now = {f["key"]: f for f in self.settings()}
        want = {}
        for k, v in values.items():
            f = now.get(k)
            if f is None:
                raise RadioError("Unknown setting: %s" % k)
            if f.get("off"):
                raise RadioError("%s: %s" % (f["label"], f["off"]))
            if f.get("kept") and v == "":
                continue
            v = S._checked(f, v)
            if v != f["value"]:
                want[k] = v
        done = []
        with self.lock:
            node = self._iface().localNode
            if "long_name" in want or "short_name" in want:
                node.setOwner(long_name=want.get("long_name", now["long_name"]["value"]), short_name=want.get("short_name", now["short_name"]["value"]))
                self.me = dict(self.me, name=want.get("long_name", self.me.get("name")), short_name=want.get("short_name", self.me.get("short_name")))
                done.append("names")
                time.sleep(0.6)
            parts = [(where, name, title, [k for k in want if k.startswith(name + ".")]) for where, name, title in S.SECTIONS]
            parts = [p for p in parts if p[3]]
            for k in [k for k in want if k.startswith("channel.")]:
                i = int(k.split(".")[1])
                node.channels[i].settings.module_settings.position_precision = want[k]
                node.writeChannel(i)
                done.append("position shared on channel %d" % i)
                time.sleep(1.0)
            if len(parts) > 1:
                node.beginSettingsTransaction()          # several sections: the radio applies them together, with one restart
            for where, name, title, keys in parts:
                root = node.localConfig if where == "local" else node.moduleConfig
                for k in keys:
                    obj, path = root, k.split(".")
                    for step in path[:-1]:
                        obj = getattr(obj, step)
                    setattr(obj, path[-1], S._ip_number(want[k]) if now[k].get("ip") else want[k])
                if "lora.modem_preset" in keys:
                    root.lora.use_preset = True
                node.writeConfig(name)
                done.append(title)
                time.sleep(0.6)
            if len(parts) > 1:
                node.commitSettingsTransaction()
            if parts:
                done.append("the radio may restart to apply them")
        if done:
            self.emit("status", {"state": self.state, "error": self.error, "me": self.me})
        return done

    def notify_rules(self):
        try:
            en = self._iface().localNode.moduleConfig.external_notification
        except Exception:
            return None
        on = bool(en.enabled)
        return {"message": on and bool(en.alert_message or en.alert_message_vibra or en.alert_message_buzzer),
                "bell": on and bool(en.alert_bell or en.alert_bell_vibra or en.alert_bell_buzzer)}

    def action(self, name):
        with self.lock:
            node = self._iface().localNode
            if name == "reboot":
                node.reboot(2)
                return "The radio will restart shortly."
            if name == "shutdown":
                node.shutdown(2)
                return "The radio will shut down shortly."
            if name == "nodedb_reset":
                node.resetNodeDb()
                return "The radio's node list was cleared."
            if name == "factory_reset":
                node.factoryReset()
                return "The radio was reset to factory settings and is restarting."
        raise RadioError("Unknown action.")

    # ---- backup and restore
    def snapshot(self, with_private_key=False):
        from google.protobuf import json_format
        dump = lambda m: json_format.MessageToDict(m, preserving_proto_field_name=True, always_print_fields_with_no_presence=True)
        with self.lock:
            iface = self._iface()
            node = iface.localNode
            u = (iface.getMyNodeInfo() or {}).get("user") or {}
            cfg = dump(node.localConfig)
            if not with_private_key:
                (cfg.get("security") or {}).pop("private_key", None)
            return {"node_id": node_id(self.my_num), "name": u.get("longName"),
                    "owner": {"long_name": u.get("longName"), "short_name": u.get("shortName"), "is_licensed": bool(u.get("isLicensed"))},
                    "config": cfg, "module_config": dump(node.moduleConfig), "channels": [dump(c) for c in (node.channels or [])],
                    "has_private_key": bool(with_private_key and (cfg.get("security") or {}).get("private_key"))}

    def restore(self, snap, parts):
        from google.protobuf import json_format
        done = []
        with self.lock:
            node = self._iface().localNode
            if "owner" in parts and snap.get("owner"):
                o = snap["owner"]
                node.setOwner(long_name=o.get("long_name") or None, short_name=o.get("short_name") or None, is_licensed=bool(o.get("is_licensed")))
                done.append("names")
            if "channels" in parts and snap.get("channels"):
                for c in snap["channels"]:
                    idx = int(c.get("index", 0) or 0)
                    if 0 <= idx < len(node.channels):
                        ch = node.channels[idx]
                        ch.Clear()
                        json_format.ParseDict(c, ch, ignore_unknown_fields=True)
                        ch.index = idx
                        node.writeChannel(idx)
                        time.sleep(0.6)
                done.append("channels")
            for kind, root in (("module_config", node.moduleConfig), ("config", node.localConfig)):
                if kind not in parts or not snap.get(kind):
                    continue
                node.beginSettingsTransaction()
                for section, values in snap[kind].items():
                    if section == "version" or not isinstance(values, dict) or section not in root.DESCRIPTOR.fields_by_name:
                        continue
                    sub = getattr(root, section)
                    keep = (bytes(sub.private_key), bytes(sub.public_key)) if section == "security" and "private_key" not in values else None
                    sub.Clear()
                    json_format.ParseDict(values, sub, ignore_unknown_fields=True)
                    if keep is not None:             # a backup taken without the identity key leaves the radio's own key pair in place
                        sub.private_key, sub.public_key = keep
                    node.writeConfig(section)
                    time.sleep(0.4)
                node.commitSettingsTransaction()
                done.append("device settings (the radio restarts)" if kind == "config" else "module settings")
        return done

    # ---- waypoints, and catching up from a store-and-forward node
    def airtime_estimate(self, size):
        """Seconds on air of a send with `size` bytes of payload, with the radio's LoRa settings as they are now."""
        est = estimate_airtime(self._lora(), size)
        if est is None:
            raise RadioError("The radio's LoRa settings do not say enough to work out the time on air.")
        return est

    def send_data(self, app, data_b64, peer=None, channel=0, priority="background"):
        """One data frame on a private port (app "256" to "511", the port number): to everyone on the channel, or to one node (peer, "!aabbccdd", asking for an acknowledgement).
        Background priority unless told, so people's messages go first; at most one frame every 1.5 seconds (a call waits its turn). Returns {packet_id, bytes}."""
        a = str(app if app is not None else "")
        if not a.isdigit() or not DATA_PORTS[0] <= int(a) <= DATA_PORTS[1]:
            raise RadioError("Data frames go on a port number from %d to %d." % DATA_PORTS)
        try:
            payload = base64.b64decode(str(data_b64 or ""), validate=True)
        except ValueError:
            raise RadioError("The data is not base64.")
        if not payload:
            raise RadioError("There is nothing to send.")
        if len(payload) > self.MAX_DATA:
            raise RadioError("That frame is too long for one packet (%d bytes at most)." % self.MAX_DATA)
        channel = int(channel or 0)
        if not 0 <= channel <= 7:
            raise RadioError("A channel is 0 to 7.")
        if peer in (None, "", "^all"):
            dest = BROADCAST
        elif re.fullmatch(r"![0-9a-fA-F]{8}", str(peer)) and int(str(peer)[1:], 16) not in (0, BROADCAST):
            dest = int(str(peer)[1:], 16)
        else:
            raise RadioError("That is not a node.")
        from meshtastic.protobuf import mesh_pb2
        prio = {"background": mesh_pb2.MeshPacket.Priority.BACKGROUND, "default": mesh_pb2.MeshPacket.Priority.DEFAULT}.get(str(priority or "background"))
        if prio is None:
            raise RadioError("Priority is background or default.")
        self._iface()
        self._pace("data")
        with self.lock:
            pkt = self._iface().sendData(payload, destinationId=dest, portNum=int(a), wantAck=dest != BROADCAST, channelIndex=channel, priority=prio)
        self.emit("packet", {"t": time.time(), "dir": "tx", "src": self.me["id"], "dst": node_id(dest) if dest != BROADCAST else "^all", "channel": channel, "kind": "data",
                             "packet_id": getattr(pkt, "id", None), "bytes": len(payload), "info": {"app": a}})
        return {"packet_id": getattr(pkt, "id", None), "bytes": len(payload)}

    MAX_DATA = 233                  # bytes one packet's payload may hold on the air

    def send_tak(self, channel, callsign, uid, lat=None, lon=None, alt=None, speed=None, course=None, team="Cyan", role="Team Member", battery=None,
                 text=None, to=None, message_id=None):
        """One TAK packet as the official ATAK plugin sends them: a position (lat and lon given), or a chat line (text
        given; to: a TAK device's uid, or nothing for everyone). Always to everyone on the channel, never asking for an
        acknowledgement, three hops, and with its words in the clear inside the channel's encryption (a radio of the
        older kind packs them itself). ONLY on a private channel: a TAK position is exact, the channel's own position
        precision does not apply to it, and the default channel of a stock radio is public."""
        channel = int(channel or 0)
        row = next((c for c in self.channels() if c["index"] == channel), None)
        if not row or not row.get("used") or not row.get("private"):
            raise RadioError("TAK packets go out on a private channel only.")
        callsign, uid = str(callsign or "").strip()[:60], str(uid or "").strip()[:100]
        if not callsign or not uid:
            raise RadioError("A TAK packet needs the device's name and its uid.")
        from meshtastic.protobuf import atak_pb2, portnums_pb2
        t = atak_pb2.TAKPacket()
        t.is_compressed = False
        t.contact.callsign = callsign
        t.group.team = TAK_TEAM_OUT.get(str(team or ""), 10)
        t.group.role = TAK_ROLE_OUT.get(str(role or ""), 1)
        t.status.battery = max(0, min(100, int(battery))) if battery is not None else 0
        if text is not None:
            words = str(text)
            while len(words.encode("utf-8")) > 199:       # the radio's own room for a line
                words = words[:-1]
            if not words.strip():
                raise RadioError("There is nothing to say.")
            t.contact.device_callsign = (uid + "|" + str(message_id)[:36]) if message_id else uid
            t.chat.message = words
            t.chat.to = str(to)[:119] if to else TAK_ROOM
            while len(t.SerializeToString()) > 228 and len(t.chat.message) > 1:      # one packet holds the names too: the line is cut to what is left
                t.chat.message = t.chat.message[:-1]
            kind = "chat"
        else:
            if lat is None or lon is None or not (-90 <= float(lat) <= 90 and -180 <= float(lon) <= 180):
                raise RadioError("Those coordinates are out of range.")
            t.contact.device_callsign = uid
            t.pli.latitude_i, t.pli.longitude_i = int(round(float(lat) * 1e7)), int(round(float(lon) * 1e7))
            t.pli.altitude = int(float(alt)) if alt is not None else 0
            t.pli.speed = max(0, int(float(speed))) if speed is not None else 0
            t.pli.course = max(0, min(359, int(float(course)))) if course is not None else 0
            kind = "position"
        payload = t.SerializeToString()
        if len(payload) > 228:
            raise RadioError("That is more than one TAK packet carries.")
        self._iface()
        self._pace("tak")
        with self.lock:
            pkt = self._iface().sendData(payload, destinationId=BROADCAST, portNum=portnums_pb2.PortNum.ATAK_PLUGIN, wantAck=False, channelIndex=channel, hopLimit=3)
        self.emit("packet", {"t": time.time(), "dir": "tx", "src": self.me["id"], "dst": "^all", "channel": channel, "kind": "atak", "packet_id": getattr(pkt, "id", None),
                             "bytes": len(payload), "info": {"tak": read_tak(payload)}})
        return {"bytes": len(payload), "kind": kind}

    def send_waypoint(self, name, lat, lon, description="", icon="", expire_hours=24, channel=0, wp_id=None):
        name = str(name or "").strip()
        if not name or len(name.encode()) > 29:
            raise RadioError("A waypoint name must be 1 to 29 characters.")
        if not (-90 <= float(lat) <= 90 and -180 <= float(lon) <= 180):
            raise RadioError("Those coordinates are out of range.")
        expire = int(time.time() + max(1, min(float(expire_hours or 24), 24 * 365)) * 3600)
        self._iface()
        self._pace("waypoint")
        with self.lock:
            pkt = self._iface().sendWaypoint(name, str(description or "")[:99], ord(icon[0]) if icon else 0, expire, waypoint_id=int(wp_id) if wp_id else None,
                                             latitude=float(lat), longitude=float(lon), channelIndex=int(channel or 0), wantAck=False)
        from meshtastic.protobuf import mesh_pb2
        w = mesh_pb2.Waypoint()
        w.ParseFromString(pkt.decoded.payload)
        self.emit("packet", {"t": time.time(), "dir": "tx", "src": self.me["id"], "dst": "^all", "channel": int(channel or 0), "kind": "waypoint", "packet_id": pkt.id,
                             "facts": [{"fact": "waypoint", "wp_id": w.id, "name": name, "description": description, "lat": float(lat), "lon": float(lon), "icon": icon[:1] or None,
                                        "expire": expire, "from_id": self.me["id"]}]})
        return {"wp_id": w.id}

    def delete_waypoint(self, wp_id, channel=0):
        self._iface()
        self._pace("waypoint")
        with self.lock:
            self._iface().deleteWaypoint(int(wp_id), channelIndex=int(channel or 0), wantAck=False)
        self.emit("packet", {"nolog": True, "t": time.time(), "facts": [{"fact": "waypoint", "wp_id": int(wp_id), "lat": 0, "lon": 0, "deleted": True}]})
        return True

    def store_forward_history(self, server_id, minutes=240):
        """Ask a store-and-forward node to send again what was said while this radio was away."""
        from meshtastic.protobuf import portnums_pb2, storeforward_pb2
        ask = storeforward_pb2.StoreAndForward(rr=storeforward_pb2.StoreAndForward.RequestResponse.CLIENT_HISTORY)
        ask.history.window = max(1, min(int(minutes), 7 * 24 * 60))
        with self.lock:
            self._iface().sendData(ask, destinationId=server_id, portNum=portnums_pb2.PortNum.STORE_FORWARD_APP, wantAck=True)
        return "Requested the last %d minutes. Stored messages will arrive as regular messages." % ask.history.window

    # ---- settings of ANOTHER node, through this radio (it must list this radio's key among its administrators)
    def remote_sections(self):
        return [[name, title] for _, name, title in S.SECTIONS]

    # How long to wait for a far node's answer. The library's own wait is 300 s, while the page gives up on a request
    # after 90 s; and the radio is held (self.lock) while waiting, so one lost answer made every later request fail
    # (seen in testing: a restart never sent, "did not respond within 90 s"). Now each wait is at most this.
    REMOTE_WAIT_S = 45
    # A node takes changes only with its current session key, which it sends with every answer and which lasts 300 s
    # (firmware AdminModule). One older than this is renewed before a change or a restart.
    KEY_FRESH_S = 240

    def _admin_wait(self, iface, what, answer=True):
        """Wait for the far node's answer (answer=True: its response or its acknowledgment) at most REMOTE_WAIT_S.
        Raises RadioError when it refuses or stays silent. Returns "ack", or "implicit" when only a relay was heard."""
        ack = iface._acknowledgment
        end = time.monotonic() + self.REMOTE_WAIT_S
        implicit = False
        while time.monotonic() < end:
            if ack.receivedNak:
                ack.reset()
                raise RadioError("The node refused %s. It takes settings only from a radio whose key it lists as an administrator, with a current session key: try again." % what)
            if ack.receivedAck:
                ack.reset()
                return "ack"
            if ack.receivedImplAck:
                implicit = True                    # a relay was heard passing it on: keep waiting for the node itself
                ack.receivedImplAck = False
            time.sleep(0.1)
        ack.reset()
        if implicit and not answer:
            return "implicit"
        raise RadioError("The node did not answer %s within %d s.%s It answers only a radio whose key it lists as an administrator." % (
            what, self.REMOTE_WAIT_S, " It was passed on by a relay, so it may arrive late." if implicit else ""))

    def _admin_ask(self, node, iface, field=None, config_type=None, what="the request"):
        """Ask the far node for one section of its settings (or, config_type: a session key) and wait for its answer."""
        from meshtastic.protobuf import admin_pb2
        p = admin_pb2.AdminMessage()
        if config_type is not None:
            p.get_config_request = config_type
        elif field.containing_type.name == "LocalConfig":
            p.get_config_request = admin_pb2.AdminMessage.ConfigType.Value(field.name.upper() + "_CONFIG")
        else:
            p.get_module_config_request = field.index
        iface._acknowledgment.reset()
        node._sendAdmin(p, wantResponse=True, onResponse=node.onResponseRequestSettings)
        self._admin_wait(iface, what)
        self.__dict__.setdefault("_key_t", {})[node.nodeNum] = time.monotonic()      # every answer carries a new session key

    def _fresh_key(self, node, iface, node_id):
        from meshtastic.protobuf import admin_pb2
        t = self.__dict__.setdefault("_key_t", {}).get(node.nodeNum)
        if t is None or time.monotonic() - t > self.KEY_FRESH_S:
            self._admin_ask(node, iface, config_type=admin_pb2.AdminMessage.SESSIONKEY_CONFIG, what="the request for its session key")

    def _remote(self, node_id, section):
        """The far node and one section of its settings, freshly asked for. One section at a time: each is a packet both ways."""
        if node_id == self.me["id"]:
            raise RadioError("That node is this radio itself. Use its own settings page.")
        where = next((w for w, name, _ in S.SECTIONS if name == section), None)
        if where is None:
            raise RadioError("Unknown section.")
        iface = self._iface()
        node = iface.getNode(node_id, False)
        root = node.localConfig if where == "local" else node.moduleConfig
        self._admin_ask(node, iface, field=root.DESCRIPTOR.fields_by_name[section], what="the request for its settings")
        return node, root

    def remote_settings(self, node_id, section):
        with self.lock:
            node, root = self._remote(node_id, section)
            out = []
            S._describe(getattr(root, section), section, dict((n, t) for _, n, t in S.SECTIONS)[section], "", out)
            for f in out:
                if f.get("secret") and f.get("value"):
                    f["value"], f["kept"] = "", True
            return out

    def remote_set(self, node_id, section, values):
        with self.lock:
            node, root = self._remote(node_id, section)       # read just now: the session key is current
            iface = self._iface()
            now = []
            S._describe(getattr(root, section), section, section, "", now)
            now = {f["key"]: f for f in now}
            changed = []
            for k, v in (values or {}).items():
                f = now.get(k)
                if f is None:
                    raise RadioError("Unknown setting: %s" % k)
                if f.get("secret") and v == "":
                    continue
                v = S._checked(f, v)
                if v != f["value"]:
                    obj, path = root, k.split(".")
                    for step in path[:-1]:
                        obj = getattr(obj, step)
                    setattr(obj, path[-1], S._ip_number(v) if f.get("ip") else v)
                    changed.append(f["label"])
            if changed:
                iface._acknowledgment.reset()
                node.writeConfig(section)
                if self._admin_wait(iface, "the change", answer=False) == "implicit":
                    changed = [c + " (sent; the node has not confirmed it yet)" for c in changed]
            return changed

    def remote_action(self, node_id, name):
        if name not in ("reboot", "shutdown"):
            raise RadioError("Unknown action.")
        if node_id == self.me["id"]:
            raise RadioError("That node is this radio itself. Use its own settings page.")
        with self.lock:
            iface = self._iface()
            node = iface.getNode(node_id, False)
            self._fresh_key(node, iface, node_id)              # a restart with an expired key is ignored by the node
            iface._acknowledgment.reset()
            (node.reboot if name == "reboot" else node.shutdown)(5)
            got = self._admin_wait(iface, "the %s" % ("restart" if name == "reboot" else "shutdown"), answer=False)
        word = "restart" if name == "reboot" else "shut down"
        if got == "implicit":
            return "Sent: it should %s in 5 seconds. A relay passed it on; the node itself has not confirmed it." % word
        return "The node confirmed it: it will %s in 5 seconds." % word
