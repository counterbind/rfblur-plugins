"""MeshCom: an amateur radio LoRa mesh, through a MeshCom node on the network.

Receive only until the radio's switch "Send through this radio" is on (option "sending") and it has an amateur call
sign (the user enters only a call sign whose license they hold). A call sign alone no longer switches sending on:
filling one in, or changing the station's call sign (Operator identity), never starts a transmission. A radio saved
before the switch existed has no "sending" option: rfblur stores it as on for such a radio when it had a usable call
sign, and as off for a new one. With no "sending" option at all (a rfblur without the switch) the radio only listens. GMRS call signs are refused: MeshCom is an amateur network. rfblur then hands
texts to the node, which transmits them: {"type": "msg", "dst": "*" | "<group>" | "<call sign>", "msg": "<text>"},
at most 150 characters, sent by UDP to the node given as the "node" option (port 1799 unless "node_port" says
otherwise). Sending needs that option: the address is never taken from whoever sent the last packet, since anyone
who can reach the port could send one. The node sends with its own call sign. Nothing else
is ever transmitted: no beacons, no position. Not yet tried against a real node.

A MeshCom node passes what it hears to other programs as small JSON messages over UDP ("EXTUDP", port 1799). The
node is set up to send them to this server's address (on the node: `--extudp on` and `--extudpip <this server>`).
Written meshcom:udp:PORT (the port to listen on; 1799 unless changed).

What arrives:
  {"type": "msg", "src": "CALL-1,RELAY-2", "dst": "*" | "<group number>" | "CALL-3", "msg": "text", "rssi", "snr", ...}
  {"type": "pos", "src": "CALL-1", "lat": 48.2, "lat_dir": "N", "long": 16.3, "long_dir": "E", "alt": 600, "batt": 87, ...}
  {"type": "tele", "src": "CALL-1", "temp", "hum", "press", ...}
In "src" the first call sign is the sender and the ones after it are the stations that relayed the packet.
"""
import json, math, re, socket, threading, time

from rfblur.plugin_api import callsign as CS
from rfblur.plugin_api import Driver, RadioError
from rfdrv_aprs.aprs_driver import call_kind
from .link import Backoff, detail, num as within, plain

RETRY_S = (2, 60)                # seconds before the UDP port is opened again after it failed: at first, and at most

TAIL = re.compile(r"\{\d{1,4}$")            # a message number some stations add to the end of the text


def station(text):
    """A MeshCom station's name as core/callsign.py reads it: a call sign (with an SSID, normalised) or a plain name of up to eight characters; "" when it is neither."""
    r = CS.parse(text, "ssid")
    if r["ok"]:
        return r["call"]
    t = str(text or "").strip().upper()
    return t if r["kind"] == "tactical" and len(t) <= 8 else ""


def parse_conn(conn):
    conn = (conn or "").strip()
    if conn.startswith("meshcom:udp:") and conn[12:].isdigit() and 1 <= int(conn[12:]) <= 65535:
        return int(conn[12:])
    raise RadioError("Enter the MeshCom source as meshcom:udp:PORT (usually meshcom:udp:1799).")


def read_json(d, now=None):
    """One EXTUDP message -> a packet for the core, or None."""
    if not isinstance(d, dict) or d.get("type") not in ("msg", "pos", "tele") or not isinstance(d.get("src"), str):
        return None
    path = [p.strip().upper() for p in d["src"].split(",") if p.strip()]
    if not path or not station(path[0]):
        return None
    src, hops = station(path[0]), len(path) - 1
    num = lambda k, low=-1e9, high=1e9: within(d.get(k), low, high)      # a real number that can be; any other (not-a-number, 1e300) is not given
    out = {"t": now or time.time(), "dir": "rx", "via": "radio", "src": src, "dst": "^all", "kind": {"msg": "text", "pos": "position", "tele": "telemetry"}[d["type"]],
           "packet_id": str(d.get("msg_id") or "") or None, "hops": hops, "snr": num("snr", -100, 100), "rssi": num("rssi", -200, 50), "info": {"relays": path[1:]} if hops else {},
           "facts": [{"fact": "node", "node_id": src, "long_name": src, "short_name": src.split("-")[0][-4:], "hw": ("MeshCom hw %s" % d["hw_id"]) if num("hw_id") is not None else "MeshCom",
                      "role": "MeshCom station", "snr": num("snr", -100, 100), "rssi": num("rssi", -200, 50), "hops": hops}]}
    if d["type"] == "msg":
        text = TAIL.sub("", str(d.get("msg") or "")).strip()
        dst = str(d.get("dst") or "*").strip().upper()
        if not text:
            return None
        if dst == "*" or (dst.isascii() and dst.isdigit()):
            out["channel"] = 0 if dst == "*" else min(int(dst), 99999)
            out["facts"].append({"fact": "message", "direction": "rx", "channel": out["channel"], "from_id": src, "from_name": src, "text": text})
        else:                                   # one station to another: logged, not shown as a conversation of ours
            out["dst"] = dst
            out["info"]["text"] = text[:200]
    elif d["type"] == "pos":
        lat, lon = num("lat"), num("long")
        if lat is not None and lon is not None:
            lat = -abs(lat) if str(d.get("lat_dir") or "").upper() == "S" else lat
            lon = -abs(lon) if str(d.get("long_dir") or "").upper() == "W" else lon
            if abs(lat) <= 90 and abs(lon) <= 180 and (lat, lon) != (0, 0):
                out["facts"].append({"fact": "position", "node_id": src, "lat": lat, "lon": lon, "alt": num("alt", -1500, 100000), "precision": 32})
        if num("batt") is not None:
            out["facts"].append({"fact": "node", "node_id": src, "battery": max(0, min(100, num("batt")))})
    else:
        values = {k: num(k) for k in ("temp", "hum", "press", "temp2", "qnh", "gasres", "co2") if num(k) is not None}
        if not values:
            return None
        out["facts"].append({"fact": "metric", "node_id": src, "values": values})
    return out


MAX_TEXT = 150


class MeshComDriver(Driver):
    protocol, title, mark = "meshcom", "MeshCom", "MC"
    capabilities = ("receive_only", "channels")
    max_text = 0

    def start(self):
        self.port = parse_conn(self.conn)
        o = self.options or {}
        self.call = str(o.get("call") or "").strip().upper()
        kind = call_kind(self.call)
        if self.call and kind == "gmrs":
            raise RadioError("MeshCom is an amateur radio network: a GMRS call sign cannot send on it.")
        if self.call and not kind:
            raise RadioError("That is not an amateur call sign (such as W1AW or W1AW-7).")
        self.sending = kind == "ham" and o.get("sending") is True
        self.node = str(o.get("node") or "").strip() or None
        try:
            self.node_port = int(o.get("node_port") or 1799)
        except (TypeError, ValueError):
            raise RadioError("The node's port must be a number.")
        if self.sending:
            self.capabilities, self.max_text = ("channels", "direct"), MAX_TEXT
        self.me = {"id": self.call, "name": self.call} if self.sending else {"id": "meshcom-listener", "name": "MeshCom listener"}
        self.groups = {0}
        self.set_facts(mode="lora", can_transmit=bool(self.sending), needs={"service": "amateur"})      # its frequency is the node's, not seen here
        self.set_state("connecting")
        try:
            self._bind()
        except OSError as e:
            raise RadioError("UDP port %d could not be opened. %s" % (self.port, plain(e)))
        self.alive = True
        threading.Thread(target=self._listen, daemon=True).start()
        self.set_state("connected")

    def stop(self):
        self.alive = False
        try:
            self.sock.close()
        except Exception:
            pass
        self.set_state("disconnected")

    def _bind(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("0.0.0.0", self.port))
        self.sock.settimeout(2)

    def _listen(self):
        back = Backoff(*RETRY_S)
        while self.alive:
            try:
                data, sender = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError as e:                # the port itself failed: said, and opened again (the listening used to end here, with the radio still shown as connected)
                if not self.alive:
                    return
                self.emit("log", {"level": "warning", "text": "MeshCom UDP port %d: %s" % (self.port, detail(e))})
                while self.alive:
                    wait = back.next()
                    self.set_state("error", "%s Trying again in %d s." % (plain(e), math.ceil(wait)))
                    end = time.time() + wait
                    while self.alive and time.time() < end:
                        time.sleep(max(0.0, min(0.5, end - time.time())))
                    try:
                        self.sock.close()
                        self._bind()
                        self.set_state("connected")
                        break
                    except OSError as again:
                        e = again
                continue
            back.good()
            try:
                self._take(data)
            except Exception as e:              # whatever one datagram holds (JSON nested too deep, a field of the wrong kind), the listening goes on
                self.emit("log", {"level": "warning", "text": "MeshCom message not read: %s" % detail(e)})

    def _take(self, data):
        try:
            pkt = read_json(json.loads(data.decode("utf-8", "replace")))
        except ValueError:
            return
        if pkt:
            if self.sending and pkt["dst"] != "^all" and pkt["dst"].split("-")[0] == self.call.split("-")[0] and pkt["info"].get("text"):
                pkt["facts"].append({"fact": "message", "direction": "rx", "peer": pkt["src"], "from_id": pkt["src"], "from_name": pkt["src"], "text": pkt["info"]["text"]})
            if pkt.get("channel") is not None and pkt["channel"] not in self.groups:
                self.groups.add(pkt["channel"])
                self.emit("channels", None)
            self.emit("packet", pkt)

    def channels(self):
        return [{"index": g, "used": True, "name": "All stations (*)" if g == 0 else "Group %d" % g, "primary": g == 0, "private": False, "key_b64": "", "fp": "", "precision": None, "title": ""}
                for g in sorted(self.groups)]

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        if not self.sending:
            raise RadioError("This MeshCom radio is receive-only. Give it your amateur call sign to send.")
        if emoji:
            raise RadioError("MeshCom does not support reactions.")
        if peer:
            dst = str(peer).strip().upper()
            dst = station(dst)
            if not dst:
                raise RadioError("That is not a MeshCom call sign.")
        else:
            dst = "*" if not channel else str(int(channel))
        text = str(text).replace("\r", " ").replace("\n", " ").strip()
        if not text or len(text) > MAX_TEXT:
            raise RadioError("A MeshCom message holds 1 to %d characters." % MAX_TEXT)
        if not self.node:
            raise RadioError("Enter the MeshCom node's address in the radio's settings (Node to send through) to send.")
        try:
            self.sock.sendto(json.dumps({"type": "msg", "dst": dst, "msg": text}, ensure_ascii=False).encode(), (self.node, self.node_port))
        except OSError as e:
            raise RadioError("The message could not be handed to the node. %s" % plain(e))
        return {"packet_id": None, "from_id": self.call, "from_name": self.call, "ack": "sent"}
