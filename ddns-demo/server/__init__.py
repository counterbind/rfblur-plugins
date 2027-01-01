"""Dynamic DNS demo (interface 3). Reads this machine's addresses (ctx.network_info, scope network:read) and sends the current one to the one provider
address an administrator gave under the name `update` (ctx.open_endpoint: the plugin never says where). Nothing is sent while rfblur is dark; after
dark, once if the address changed. A private, shared (CGNAT), link-local or unique-local address is never sent as a public one unless the
administrator named the network to take the address from.

The request is a plain HTTP/1.1 GET over the connection rfblur relays:
    GET <path>?hostname=<name>&myip=<IPv4>&myip6=<IPv6>   with  Authorization: Bearer <secret>  when a secret was given
and a 2xx answer is a success. (Real providers differ; a real plugin would speak a provider's own protocol the same way.)
"""
import ipaddress, threading, time
from urllib.parse import quote

from rfblur.plugin_api import HTTPException

# which address of a network to prefer when the administrator named the network (best first)
RANK = {"global": 0, "cgnat": 1, "ula": 2, "private": 3, "link": 4}
REPLY_MAX = 8192


def choose(info, interface="", own_network=False):
    """{"ipv4": address or "", "ipv6": address or ""} to announce. Without `interface`: only global addresses of networks that are up, not loopback,
    not a bridge, and not an overlay (an overlay's address is not this server's public one). With it: that network only, the best address of each
    family. A link-local address (fe80::/10, 169.254/16) is never sent, and neither is loopback. A private, shared (CGNAT) or unique-local address of
    the chosen network is sent only when the administrator set "This name is for my own network"; a global one needs no such word."""
    pick = {"ipv4": ("", 99), "ipv6": ("", 99)}
    for n in info:
        if not n["up"] or n["kind"] == "loopback":
            continue
        if interface:
            if n["interface"] != interface:
                continue
        elif n["kind"] in ("bridge", "tunnel") or n["mark"] == "overlay" or n["source"] != "machine":
            continue
        for a in n["addresses"]:
            if a["scope"] in ("loopback", "link") or _link_local(a["address"]):
                continue
            if a["scope"] != "global" and not (interface and own_network):
                continue
            fam = "ipv4" if a["family"] == "ipv4" else "ipv6"
            r = RANK.get(a["scope"], 9)
            if r < pick[fam][1]:
                pick[fam] = (a["address"], r)
    return {k: v[0] for k, v in pick.items()}


def _link_local(text):
    """fe80::/10 and 169.254.0.0/16, whatever scope the machine's list gave the address (a second check: the rule does not rest on one field)."""
    try:
        ip = ipaddress.ip_address(str(text).split("%")[0])
    except ValueError:
        return True
    return ip.is_link_local


def clean(text):
    """False when the text holds a control character (a line break would add a header or a second request)."""
    return not any(ord(c) < 32 or ord(c) == 127 for c in str(text))


def request(host, path, hostname, addrs, secret):
    q = "hostname=%s" % quote(hostname, safe="")
    if addrs["ipv4"]:
        q += "&myip=%s" % quote(addrs["ipv4"], safe="")
    if addrs["ipv6"]:
        q += "&myip6=%s" % quote(addrs["ipv6"], safe="")
    head = "GET %s?%s HTTP/1.1\r\nHost: %s\r\nUser-Agent: rfblur-ddns-demo\r\nConnection: close\r\n" % (path, q, host)
    if secret:
        head += "Authorization: Bearer %s\r\n" % secret
    return (head + "\r\n").encode()


def status_of(sock):
    """The status code of the provider's answer, or raise."""
    sock.settimeout(15)
    data = b""
    while b"\r\n" not in data and len(data) < REPLY_MAX:
        part = sock.recv(1024)
        if not part:
            break
        data += part
    line = data.split(b"\r\n", 1)[0].decode("latin-1")
    parts = line.split()
    if len(parts) < 2 or not parts[0].startswith("HTTP/") or not parts[1].isdigit():
        raise OSError("The provider's answer was not understood.")
    return int(parts[1])


def setup(ctx):
    viewer, admin = ctx.need("viewer"), ctx.need("admin")
    db = ctx.db()
    db.execute("CREATE TABLE IF NOT EXISTS ddns (k TEXT PRIMARY KEY, v TEXT)")
    lock = threading.Lock()

    def get(k, default=""):
        r = db.execute("SELECT v FROM ddns WHERE k=?", (k,)).fetchone()
        return r["v"] if r else default

    def put(k, v):
        db.execute("INSERT INTO ddns (k, v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))

    def state():
        return {"hostname": ctx.options().get("hostname", ""), "last_sent": get("sent"), "last_when": float(get("when", "0") or 0), "result": get("result"),
                "ok": get("ok") == "1", "held": get("held") == "1", "dark": ctx.dark()}

    def report():
        s = state()
        if s["held"]:
            ctx.health("warning", "Held while rfblur is dark. It sends once after dark if the address changed.")
        elif not s["last_when"]:
            ctx.health("ok", "Nothing sent yet.")
        else:
            ctx.health("ok" if s["ok"] else "warning", "%s: %s (%s)" % (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(s["last_when"])), s["result"], s["last_sent"]))

    def update(force=False):
        """Send the current address when it changed (or when forced). Returns a sentence; sends nothing while dark."""
        with lock:
            o = ctx.options()
            host, path = str(o.get("hostname") or "").strip(), str(o.get("path") or "/update")
            if not host or not path.startswith("/"):
                return "Set the host name and the update path in the plugin's settings."
            if not all(clean(x) for x in (host, path, ctx.endpoint_secret("update") or "")):
                return "The host name, the path and the secret may not hold a control character or a line break."
            if ctx.dark():
                put("held", "1")
                report()
                return "rfblur is dark: nothing is sent."
            try:
                addrs = choose(ctx.network_info(), str(o.get("interface") or "").strip(), bool(o.get("own_network")))
            except Exception as e:
                return "The addresses could not be read: %s" % str(e)[:100]
            now = "%s|%s" % (addrs["ipv4"], addrs["ipv6"])
            if now == "|":
                put("held", "0")
                named = str(o.get("interface") or "").strip()
                put("result", "No address to send." + (" Only public addresses are sent unless a network is named in the settings." if not named else ("" if o.get("own_network") else " A private address of that network is sent only when \"This name is for my own network\" is set; a link-local address is never sent.")))
                put("ok", "0")
                report()
                return get("result")
            if now == get("sent") and get("ok") == "1" and not force:
                put("held", "0")
                return "The address has not changed."
            job = None
            try:
                job = ctx.job_start("Update the dynamic DNS address", needs_network=True)
            except Exception:
                job = None
            try:
                ep = ctx.endpoint_info("update")
                sock = ctx.open_endpoint("update")
                try:
                    sock.sendall(request(ep["host"], path, host, addrs, ctx.endpoint_secret("update")))
                    code = status_of(sock)
                finally:
                    sock.close()
                ok = 200 <= code < 300
                put("sent", now)
                put("when", time.time())
                put("ok", "1" if ok else "0")
                put("result", "Provider answered %d" % code + ("" if ok else " (not accepted)"))
                put("held", "0")
                if job:
                    job.finish(get("result")) if ok else job.fail(get("result"))
            except Exception as e:
                put("when", time.time())
                put("ok", "0")
                put("result", "Not sent: %s" % (str(e)[:120] or type(e).__name__))
                if job:
                    job.fail(get("result"))
            report()
            return get("result")

    def later():
        try:
            update()
        except Exception:
            pass

    ctx.on_network_change(lambda info: later())              # an address came or went (told a moment after the last change)
    ctx.on_start(lambda: threading.Thread(target=later, daemon=True).start())                                      # rfblur started (not while dark): once, and only if the address changed
    ctx.on_live(lambda: threading.Thread(target=later, daemon=True).start())       # dark ended: once, and only if the address changed meanwhile
    ctx.every(max(60, int(float(ctx.options().get("minutes") or 10) * 60)), lambda: update(force=True), sends=True)       # skipped while dark

    @ctx.router.get("/api/ddns-demo/state")
    def show(who=viewer):
        """The last update and its result, and what would be sent now."""
        s = state()
        try:
            s["would_send"] = choose(ctx.network_info(), str(ctx.options().get("interface") or "").strip(), bool(ctx.options().get("own_network")))
        except Exception:
            s["would_send"] = {"ipv4": "", "ipv6": ""}
        return s

    @ctx.router.post("/api/ddns-demo/update-now")
    def now(who=admin):
        """Send the current address now (not while dark)."""
        r = update(force=True)
        return dict(state(), message=r)
