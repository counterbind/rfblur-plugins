"""A stand-in for rfbind that speaks its API (docs/API.md of the rfbind project): devices, plugins and their roles, the on and off of a device, the
transmit switch, dark, hold, the log and the stream. http on loopback, or https with a certificate made for the test. Nothing here touches a USB
device or a radio."""
import hashlib, json, os, socket, ssl, subprocess, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CATALOG = {"plugins": [
    {"id": "rtl-sdr", "name": "RTL-SDR receiver", "version": "0.1.0", "about": "Receive only.", "roles": [
        {"id": "adsb", "name": "Aircraft (ADS-B)", "about": "", "transmits": False, "protocol": "SBS (BaseStation) lines", "rfblur": "adsb:sbs:{host}:{port}",
         "settings": [{"key": "gain", "label": "Gain (dB, 0 for automatic)", "kind": "number", "min": 0, "max": 50, "default": 0},
                      {"key": "rate", "label": "Sample rate", "kind": "choice", "default": 1200, "choices": [[1200, "1200"], [9600, "9600"]]},
                      {"key": "ppm", "label": "Frequency correction (ppm)", "kind": "number", "min": -200, "max": 200, "default": 0}]},
        {"id": "sensors", "name": "Wireless sensors", "transmits": False, "protocol": "one JSON reading a line", "rfblur": "rtl433:tcp:{host}:{port}",
         "settings": [{"key": "frequency", "label": "Frequency", "kind": "choice", "default": "433.92M", "choices": [["433.92M", "433.92 MHz"], ["915M", "915 MHz"]]},
                      {"key": "bias", "label": "Bias tee", "kind": "bool", "default": False},
                      {"key": "tag", "label": "Tag", "kind": "text", "default": "a", "pattern": "[a-z]{1,8}", "hint": "up to eight small letters"}]},
        {"id": "raw", "name": "Raw signal (rtl_tcp)", "transmits": False, "input": True, "clients": 1, "protocol": "rtl_tcp"}]},
    {"id": "rockblock", "name": "RockBLOCK modem", "version": "0.1.0", "about": "Satellite modem.", "roles": [
        {"id": "modem", "name": "Satellite modem", "transmits": True, "without_transmit": "listen", "clients": 1, "protocol": "serial, AT commands",
         "rfblur": "iridium:stream:{stream}", "settings": []}]}],
    "broken": {}}


def full(role):
    """a role as rfbind declares it: every field always there"""
    return dict({"about": "", "without_transmit": "off", "input": False, "clients": 1, "protocol": "", "rfblur": "", "settings": []}, **role)


for _p in CATALOG["plugins"]:
    _p["roles"] = [full(r) for r in _p["roles"]]
# the modem takes input (the AT commands), but only while it is allowed to transmit
for _r in CATALOG["plugins"][1]["roles"]:
    _r["input"] = True


def _role(id, name, tx=False, rfblur="", input=False, protocol="", **more):
    return full(dict({"id": id, "name": name, "transmits": tx, "rfblur": rfblur, "input": input or tx, "protocol": protocol, "without_transmit": "listen" if tx else "off"}, **more))


MODELS = [[0, "Choose the radio"]] + [[1000 + n, "Maker %02d Model %d" % (n % 37, n)] for n in range(262)]        # about as many as rfbind's rig-control offers
BAUD = {"key": "baud", "label": "Speed", "kind": "choice", "default": 9600, "choices": [[1200, "1200"], [9600, "9600"], [115200, "115200"]]}
# What rfbind 0.3.0 declares besides the two above (docs/API.md, its plugins folder): roles that repeat across plugins (sensors, packet, ships), roles that transmit,
# roles with no connection text of their own (voice), and roles rfblur has no radio type for.
EXTRA = [
    {"id": "hackrf", "name": "HackRF", "version": "0.1.0", "about": "", "roles": [_role("sensors", "Wireless sensors", rfblur="rtl433:tcp:{host}:{port}", protocol="one JSON reading a line",
                                                                                                                    settings=[{"key": "frequency", "label": "Frequency", "kind": "choice", "default": "433.92M", "choices": [["433.92M", "433.92 MHz"], ["915M", "915 MHz"]]}])]},
    {"id": "sound-radio", "name": "Radio on a sound card cable", "version": "0.1.0", "about": "", "roles": [
        _role("packet", "Packet and APRS", tx=True, rfblur="aprs:kiss:{host}:{port}", protocol="KISS",
              settings=[{"key": "speed", "label": "Speed", "kind": "choice", "default": 1200, "choices": [[300, "300"], [1200, "1200"], [9600, "9600"]]}]),
        _role("voice", "Voice", tx=True, protocol="sound, 16-bit little-endian, one channel, 8000 samples a second",
              settings=[{"key": "longest", "label": "Longest transmission (seconds)", "kind": "number", "min": 5, "max": 180, "default": 60}])]},
    {"id": "serial-radio", "name": "Radio or modem on a serial port", "version": "0.1.0", "about": "", "roles": [
        _role("kiss", "KISS modem", tx=True, rfblur="aprs:kiss:{host}:{port}", protocol="KISS", settings=[BAUD]),
        _role("ships", "Ships (AIS)", rfblur="ais:tcp:{host}:{port}", protocol="AIS sentences (NMEA 0183)", settings=[BAUD]),
        _role("gps", "GPS", protocol="NMEA 0183", settings=[BAUD]),
        _role("digital_voice", "Digital voice modem", tx=True, protocol="MMDVM", settings=[BAUD]),
        _role("programming", "Programming cable", tx=True, protocol="serial, as the radio speaks it", settings=[BAUD]),
        _role("serial", "Serial port", tx=True, protocol="serial", settings=[BAUD])]},
    {"id": "rig-control", "name": "Radio with a control port", "version": "0.1.0", "about": "", "roles": [
        _role("control", "Rig control", tx=True, protocol="Hamlib rigctld", settings=[{"key": "model", "label": "Radio", "kind": "choice", "default": 0, "choices": MODELS}, BAUD])]}]
EXTRA_RTL = [_role("packet", "Packet and APRS", rfblur="aprs:kiss:{host}:{port}", protocol="KISS"),
             _role("ships", "Ships (AIS)", rfblur="ais:tcp:{host}:{port}", protocol="AIS sentences (NMEA 0183)"),
             _role("weather_alerts", "Weather alerts", rfblur="same:tcp:{host}:{port}", protocol="multimon-ng's lines")]


def catalog(extra=False):
    """the catalog rfbind answers; with extra, the roles of the other plugins of rfbind 0.3.0 as well"""
    import copy
    c = copy.deepcopy(CATALOG)
    if extra:
        c["plugins"][0]["roles"] += copy.deepcopy(EXTRA_RTL)
        c["plugins"] += copy.deepcopy(EXTRA)
    return c


def spec_of(plugin, role, cat=None):
    return next((r for p in (cat or CATALOG)["plugins"] if p["id"] == plugin for r in p["roles"] if r["id"] == role), None)


def device(i, product, plugin=None, role="none", fits=None, **more):
    d = {"id": i, "plugged_in": True, "product": product, "maker": "Test", "name": "", "by_socket": False, "fits": fits or {}, "on": True, "plugin": plugin,
         "role": role, "settings": {}, "port": None, "stream": None, "protocol": "", "rfblur": "", "transmits": False, "input": False, "transmit": False, "keyed": False,
         "receive_in_dark": False, "state": "stopped", "note": "", "clients": 0, "restarts": 0}
    d.update(more)
    return d


class Fake(ThreadingHTTPServer):
    """rfbind. `seen` has every request (method, path, body, auth)."""
    daemon_threads = True

    def __init__(self, port=0, token="tok", mode="rfblur", tls=None, extra=False):
        self.catalog = catalog(extra)
        self.token, self.mode, self.dark, self.held, self.held_by, self.note = token, mode, False, False, "", ""
        self.seen, self.fail, self.lock = [], {}, threading.Lock()
        self.logs = {"A-1": ["started"]}
        self.devices = {"0bda2838-A": device("0bda2838-A", "RTL2838", fits={"rtl-sdr": "sure"}),
                        "0403f9a2-M": device("0403f9a2-M", "RockBLOCK", fits={"rockblock": "sure"})}
        if extra:                                                      # devices that fit several plugins, as a real box has them
            self.devices["0bda2838-A"]["fits"] = {"hackrf": "maybe", "rtl-sdr": "sure", "serial-radio": "maybe"}
            self.devices["12097388-V"] = device("12097388-V", "AIOC", fits={"serial-radio": "maybe", "sound-radio": "sure"})
            self.devices["04036001-R"] = device("04036001-R", "USB serial", fits={"serial-radio": "maybe", "rig-control": "maybe"})
        self.tls, self.fp = tls, None
        super().__init__(("127.0.0.1", port), Handler)
        if tls:
            self.socket = tls[0].wrap_socket(self.socket, server_side=True)
            self.fp = tls[1]
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def port(self):
        return self.server_address[1]

    def url(self):
        return "%s://127.0.0.1:%d" % ("https" if self.tls else "http", self.port)

    def stop(self):
        self.shutdown()
        self.server_close()

    def listing(self):
        out = []
        s_cat = self.catalog
        for d in self.devices.values():
            d = dict(d)
            spec = spec_of(d["plugin"], d["role"], s_cat)
            if d["role"] not in (None, "none") and not spec:
                d["transmits"] = True                                   # a role whose plugin is missing: nobody can tell
            if spec:
                d.update(transmits=bool(spec["transmits"]), protocol=spec.get("protocol", ""), rfblur=spec.get("rfblur", ""),
                         input=bool(spec["input"]))
                d["stream"] = "/api/devices/%s/stream" % d["id"] if self.mode == "rfblur" else None
                d["port"] = 21000 if self.mode == "open" else None
                if d["on"] and not self.dark:
                    d["state"] = "running"
                elif d["on"]:
                    d["state"] = "dark"
            out.append(d)
        return {"devices": out, "other": [], "dark": self.dark, "held": self.held, "held_by": self.held_by if self.held else "",
                "held_note": self.note if self.held else "", "roles": ["adsb", "none"], "quiet": self.dark, "trouble": "", "mode": self.mode, "version": "0.1.0"}

    def requests(self, method=None, path=None):
        return [s for s in self.seen if (method is None or s["method"] == method) and (path is None or s["path"] == path)]


def cert(folder, name="rfbind"):
    """(server context, fingerprint) of a new self-signed certificate"""
    k, c = os.path.join(str(folder), name + ".key"), os.path.join(str(folder), name + ".crt")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", "/CN=" + name, "-days", "30",
                    "-keyout", k, "-out", c], check=True, capture_output=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(c, k)
    return ctx, hashlib.sha256(ssl.PEM_cert_to_DER_cert(open(c).read())).hexdigest()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *a):
        pass

    def say(self, code, body):
        b = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do(self):
        s = self.server
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n)) if n else None
        except ValueError:
            return self.say(400, {"detail": "The body is not JSON."})
        s.seen.append({"method": self.command, "path": self.path, "body": body, "auth": self.headers.get("Authorization")})
        f = s.fail.get((self.command, self.path))
        if f:
            return self.say(*f)
        if self.path == "/api/health":
            return self.say(200, {"ok": True, "version": "0.1.0"})
        if self.path == "/api/about":
            return self.say(200, {"name": "rfbind", "version": "0.1.0", "api": 1, "fingerprint": s.fp})
        if self.headers.get("Authorization") != "Bearer " + s.token:
            return self.say(401, {"detail": "A token is needed."})
        p, m = self.path, self.command
        if m == "GET" and p == "/api/devices":
            return self.say(200, s.listing())
        if m == "GET" and p == "/api/plugins":
            return self.say(200, s.catalog)
        if m == "POST" and p == "/api/dark":
            if not isinstance(body, dict) or not isinstance(body.get("on"), bool):
                return self.say(400, {"detail": "Say on."})
            if not body["on"] and s.held:
                return self.say(409, {"detail": "Held dark."})
            s.dark = body["on"]
            return self.say(200, s.listing())
        if m == "PUT" and p == "/api/hold":
            s.held, s.held_by, s.note = body["on"], "api", body.get("note", "")
            ans = s.listing()
            ans["detail"] = "Held dark." if body["on"] else "The hold is released."
            return self.say(200, ans)
        parts = p.split("/")
        if len(parts) >= 4 and parts[:3] == ["", "api", "devices"]:
            dev = s.devices.get(parts[3])
            if not dev:
                return self.say(404, {"detail": "There is no such device."})
            sub = "/".join(parts[4:])
            if m == "GET" and sub == "log":
                return self.say(200, {"lines": s.logs.get(parts[3], [])})
            if m == "PUT" and sub == "transmit":
                if not isinstance(body, dict) or not isinstance(body.get("on"), bool):
                    return self.say(400, {"detail": "Say on."})
                spec = spec_of(dev["plugin"], dev["role"], s.catalog)
                if body["on"] and (not spec or not spec["transmits"]):
                    return self.say(400, {"detail": "This role cannot transmit."})
                if body["on"] and getattr(self.server, "asks_confirm", False) and not dev.get("granted"):      # rfbind in secure mode under the rfblur profile (RFBLUR-SETUP 2.9)
                    if body.get("confirm") is not True:
                        return self.say(409, {"detail": "This device will transmit. Confirm to allow it.", "needs_confirm": True})
                    dev["granted"] = True
                dev["transmit"] = body["on"]
                return self.say(200, s.listing())
            if m == "PUT" and sub == "":
                extra = set(body or {}) - {"plugin", "role", "settings", "name", "receive_in_dark", "on"}
                if extra:
                    return self.say(400, {"detail": "Not known here: %s." % ", ".join(sorted(extra))})
                if body.get("role") not in (None, "none") or "plugin" in body:         # as rfbind does: the plugin must fit the device and have the role, and may be left out only when one plugin offers the role
                    fits = [q for q in dev["fits"] if spec_of(q, body.get("role", dev["role"]), s.catalog)]
                    q = body.get("plugin") or (fits[0] if len(fits) == 1 else None)
                    if not q or q not in dev["fits"] or not spec_of(q, body.get("role", dev["role"]), s.catalog):
                        return self.say(400, {"detail": "That does not fit this device." if q else "Say which plugin: several offer that role."})
                    body = dict(body, plugin=q)
                if "role" in body:                           # another role or plugin, "none", and off take the permission to transmit back
                    dev["transmit"] = False
                    dev["role"] = body["role"]
                    if body["role"] == "none":
                        dev["plugin"] = None
                if "plugin" in body:
                    dev["transmit"] = False
                    dev["plugin"] = body["plugin"]
                if "settings" in body:                       # replaces the earlier ones: a key left out gets its default
                    sp = spec_of(dev["plugin"], dev["role"], s.catalog)
                    dev["settings"] = dict({x["key"]: x["default"] for x in (sp or {}).get("settings", [])}, **body["settings"])
                for k in ("name", "receive_in_dark"):
                    if k in body:
                        dev[k] = body[k]
                if "on" in body:
                    dev["on"] = body["on"]
                    if not body["on"]:
                        dev["transmit"] = False
                return self.say(200, s.listing())
            if m == "DELETE" and sub == "":
                if dev["role"] in (None, "none"):
                    return self.say(404, {"detail": "Nothing was chosen for this device."})
                dev.update(plugin=None, role="none", settings={}, name="", transmit=False)
                return self.say(200, s.listing())
        return self.say(404, {"detail": "Not found."})

    do_GET = do_PUT = do_POST = do_DELETE = do
