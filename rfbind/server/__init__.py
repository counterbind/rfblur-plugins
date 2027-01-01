"""USB radio receivers (rfbind): the devices the rfbind companion container serves at each place, what each is used as, its on and off, its
transmit switch, and each added to rfblur as a radio that rfblur feeds from the device's stream. Uses only ctx (interface version 2), and ctx.stream_kinds() to learn which kinds of device data rfblur can take from a stream (interface 3).

The plugin never sees the token and never opens a stream: the core opens it for the radio (the connection `companion:rfbind:<place>:<device>`).
Wi-Fi of the box is not offered, deliberately. Where rfbind's API document is silent this fails closed."""
import ipaddress
import re
import threading
import time

from rfblur.plugin_api import Body, HTTPException

PID = "rfbind"
# rfbind's device id: <vendor><product>-<serial>, or -at-<socket> when the serial cannot tell it from others. Nothing else is put in a path.
DEVICE = re.compile(r"[0-9a-f]{8}-[A-Za-z0-9._\-]{1,48}")
# What the core can feed from a stream is not listed here: the core says which kinds there are (ctx.stream_kinds(): {kind: {name, form, sends, needs_input, realtime}},
# from the manifests of the radio plugins that are on). A role's `rfblur` (its first words) is matched against each kind's form.
# roles whose rfbind text gives no connection but that a driver of rfblur can be fed from: (rfbind plugin, role) -> the driver's connection. A radio's sound is
# carried as 16-bit mono at 8000 a second both ways, which is what the Analog radio takes.
BY_ROLE = {("sound-radio", "voice"): "analog:stream:{stream}"}
# Roles whose data is not a radio's: a plugin's own program (a stream worker) takes the device. (rfbind plugin, role) -> "<rfblur plugin>.<kind>"; this plugin
# has the place, so it binds the device (streams:feed@<kind>), and the other plugin hears its program.
WORKER_BY_ROLE = {("flipper-zero", "cli"): "flipper.cli"}
WORKER_NAME = {"flipper.cli": "Flipper Zero"}
NEEDS_TRANSMIT = ("This modem needs transmitting allowed before it can start. Allowing it lets an incoming ring start a paid exchange.")
MAY_NOT_HAVE = "It may not have taken effect: check the listing."


def is_remote(host):
    """a place's host is another machine (not loopback, not a container's own name)"""
    h = (host or "").lower()
    if h == "localhost" or ("." not in h and ":" not in h and h):
        return False
    try:
        return not ipaddress.ip_address(h.strip("[]")).is_loopback
    except ValueError:
        return True


# the radio types rfblur's official plugins feed from a stream: only for these does "enable the radio type first" make sense (one that is off is not in what the core lists)
KNOWN_KINDS = frozenset(('acars', 'adsb', 'ais', 'analog', 'aprs', 'dvoice', 'iridium', 'lora-sdr', 'meshcore', 'meshtastic', 'nmea', 'reticulum', 'rid', 'rtl433', 'same', 'sms', 'uat'))


def stream_template(rfblur, plugin=None, role=None, kinds=None):
    """The driver's connection with `{stream}` in it from a role's `rfblur` text, as (radio kind, template); None when rfblur has no driver
    that can be fed from a stream this way (a raw rtl_tcp role, anything else, or a kind whose plugin is off). A role with no text of its own is looked for
    by plugin and role (BY_ROLE). `kinds`: what the core said it can feed (ctx.stream_kinds()); without it nothing can."""
    t = str(rfblur or "").strip().replace("{host}:{port}", "{stream}") or BY_ROLE.get((plugin, role), "")
    for kind, k in (kinds or {}).items():
        if t == str(k.get("form")) + "{stream}":
            return kind, t
    return None


def plugin_options(d, plugins, kinds=None):
    """The plugins a device may be used with, from its `fits` (and the plugin it has now), each with its roles: those that fit for sure first, then the ones
    that may fit, then the current one that no longer is said to fit, each group by name. Only plugins the place has."""
    fits, have = d.get("fits") if isinstance(d.get("fits"), dict) else {}, {p.get("id"): p for p in plugins if isinstance(p, dict)}
    rank = {"sure": 0, "maybe": 1}
    out = []
    for pid, p in have.items():
        fit = fits.get(pid) if pid in fits else ("current" if pid == d.get("plugin") else None)
        if fit is None:
            continue
        roles = []
        for r in p.get("roles") or []:
            tpl = stream_template(r.get("rfblur"), pid, r.get("id"), kinds)
            roles.append({"id": r.get("id"), "name": r.get("name") or r.get("id"), "transmits": r.get("transmits"), "radio_kind": tpl[0] if tpl else ""})
        out.append({"plugin": pid, "plugin_name": p.get("name") or pid, "fit": fit if fit in rank else "maybe" if fit != "current" else "current", "roles": roles})
    out.sort(key=lambda o: (rank.get(o["fit"], 2), str(o["plugin_name"]).lower()))
    return out


def same_value(a, b):
    """a choice keeps its type: 1 is not "1", and True is not 1 (some choices are numbers: they are sent as numbers)"""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(a) is type(b) and a == b


def check_settings(spec, given):
    """The settings a person chose, checked against what the role declares (kind choice, number, bool, text): the words of the first that is wrong, or ''.
    rfbind checks them again; this is so that a form that cannot be right is not sent."""
    if not isinstance(given, dict):
        return "The settings are a list of names and values."
    want = {s.get("key"): s for s in spec or [] if isinstance(s, dict)}
    for k, v in given.items():
        s = want.get(k)
        if s is None:
            return "There is no setting named %s for this role." % str(k)[:40]
        label, kind = s.get("label", k), s.get("kind")
        if kind == "bool":
            if not isinstance(v, bool):
                return "%s is on or off." % label
        elif kind == "choice":
            if not any(isinstance(c, list) and c and same_value(v, c[0]) for c in s.get("choices") or []):
                return "%s is one of the choices given." % label
        elif kind == "number":
            lo, hi = s.get("min"), s.get("max")
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)) or not lo <= v <= hi:
                return "%s is a number from %s to %s." % (label, lo, hi)
        elif kind == "text":
            try:
                ok = isinstance(v, str) and len(v) <= 200 and re.fullmatch(str(s.get("pattern") or ""), v)
            except re.error:
                ok = False
            if not ok:
                return "%s: %s" % (label, s.get("hint") or "this is not written as it should be.")
        else:
            return "%s has a kind of setting this page does not know." % label        # fail closed: an undeclared kind is never sent
    return ""


MODES = ("auto", "manual")
AUTO_NAME = "rfbind (automatic)"
ROLE_NONE_S = 60            # a device reported with no role loses its radio only when that has held this long
SWEEP_S = 60                # how often the places in "auto" mode are looked at between page visits


def setup(ctx):
    viewer, admin = ctx.need("viewer"), ctx.need("admin")
    db = ctx.db()
    # which radio was added for which device at which place (a radio's connection is not shown to plugins)
    db.execute("CREATE TABLE IF NOT EXISTS added (device TEXT, place TEXT, protocol TEXT, radio_id TEXT, PRIMARY KEY (device, place, protocol))")
    # how a place's devices come into rfblur: "auto" (every device rfbind reports is added by itself; the default) or "manual" (one at a time, by a person)
    db.execute("CREATE TABLE IF NOT EXISTS place_mode (place TEXT PRIMARY KEY, mode TEXT)")
    # a device whose radio a person removed in rfblur: not added again by itself (adding it by hand clears this)
    db.execute("CREATE TABLE IF NOT EXISTS declined (device TEXT, place TEXT, PRIMARY KEY (device, place))")
    # when a device that has a radio was first seen with no role: its radio is removed once that has held for ROLE_NONE_S (not on one odd answer)
    db.execute("CREATE TABLE IF NOT EXISTS role_none (device TEXT, place TEXT, since REAL, PRIMARY KEY (device, place))")

    def mode_of(pl):
        r = db.execute("SELECT mode FROM place_mode WHERE place=?", (pl,)).fetchone()
        return r["mode"] if r and r["mode"] in MODES else "auto"

    def places():
        return ctx.companions()

    def stream_kinds():
        """the kinds the core can feed from a stream now; none when the core does not say (an older one), which fails closed"""
        ask = getattr(ctx, "stream_kinds", None)
        try:
            return dict(ask()) if ask else {}
        except Exception:
            return {}

    def place_of(at):
        """the id of the place a call is for: the one named, else local, else the first"""
        ps = places()
        if at:
            if not any(p["id"] == at for p in ps):
                raise HTTPException(404, "There is no such place. Add it under Plugins, rfbind, Companion container.")
            return at
        if not ps:
            raise HTTPException(503, "No address is set for rfbind. Set it under Plugins, rfbind, Companion container.")
        return next((p["id"] for p in ps if p["id"] == "local"), ps[0]["id"])

    def pname(pl):
        return next((p["name"] for p in places() if p["id"] == pl), pl)

    def says(e):
        return str(e)[:160] or "no answer"

    def ask(method, path, body=None, at=None):
        """one call to a place; every failure becomes words that say where to fix it"""
        try:
            status, ans = ctx.companion(method, path, body=body, at=at)
        except Exception as e:
            if str(e).startswith("rfblur is dark"):
                raise HTTPException(409, "rfblur is dark: this is not changed until rfblur goes live (turning a device off still works at a place on this box).")
            raise HTTPException(503, "rfbind does not answer (%s). Check it under Plugins, rfbind, Companion container." % says(e))
        if status == 401:
            raise HTTPException(503, "rfbind refused the token. Set the token from its rfbind.env under Plugins, rfbind, Companion container.")
        if status >= 300:
            detail = (ans or {}).get("detail") if isinstance(ans, dict) else None
            raise HTTPException(status if 400 <= status < 500 else 502, str(detail)[:300] if detail else "rfbind answered %d." % status)
        if not isinstance(ans, dict):
            raise HTTPException(502, "rfbind answered something this page cannot read.")
        return ans

    def put(path, body, at, what, unsure=False):
        """a call whose answer's status is looked at: (status, answer). A failure to reach the place becomes words; unsure: the change may have been made
        before the failure, and the words say to check the listing"""
        try:
            return ctx.companion("PUT", path, body=body, at=at)
        except Exception as e:
            if str(e).startswith("rfblur is dark"):
                raise HTTPException(409, "rfblur is dark: %s is not changed until rfblur goes live (turning a device off still works at a place on this box)." % what)
            raise HTTPException(503, "rfbind does not answer (%s). Check it under Plugins, rfbind, Companion container.%s" % (says(e), (" " + MAY_NOT_HAVE) if unsure else ""))

    def refused(status, ans, off, unsure=False):
        """the words for a status of 300 or more from a change of on or transmit: 500 is not saved (a turning off took effect all the same, until rfbind
        restarts); 401 and the rest are plain; other 5xx are not known to have changed anything"""
        detail = str((ans or {}).get("detail", ""))[:300] if isinstance(ans, dict) else ""
        if status == 401:
            return HTTPException(503, "rfbind refused the token. Set the token from its rfbind.env under Plugins, rfbind, Companion container.")
        if status == 500:
            return HTTPException(500, ("rfbind could not save it. It is off until rfbind restarts, but it is not kept off." if off else "rfbind could not save it, so nothing was allowed.")
                                 + ((" " + detail) if detail else ""))
        tail = (" " + MAY_NOT_HAVE) if unsure and status >= 500 else ""
        return HTTPException(status if 400 <= status < 500 else 502, (detail or "rfbind answered %d." % status) + tail)

    def role_spec(catalog, plugin, role):
        for p in catalog.get("plugins") or []:
            if p.get("id") == plugin:
                return next((r for r in p.get("roles") or [] if r.get("id") == role), None)
        return None

    def read_place(pl):
        """the place's devices and plugins: (listing, catalog)"""
        return ask("GET", "/api/devices", at=pl), ask("GET", "/api/plugins", at=pl)

    def reaches(d):
        """whether what is sent to the device reaches it now: rfbind's `input` belongs to the role (true for a role that transmits also while transmitting
        is off), so for a role that may transmit (or is not said to be unable to) the transmit switch has to be on as well"""
        return d.get("input") is True and (d.get("transmits") is False or d.get("transmit") is True)

    def listing(only=None):
        """Every place's devices, each with the place it is at and the radio added for it. A place that does not answer is listed with what it said and
        the others still show."""
        radios = {r["id"]: r for r in ctx.radios()}
        kinds = stream_kinds()
        try:
            feeds = {f["id"]: f for f in ctx.feeds()}
        except Exception:
            feeds = {}
        out = {"places": [], "devices": [], "dark": False, "held": False, "version": ""}
        for pl in places():
            if only and pl["id"] != only:
                continue
            row = dict(pl, add_mode=mode_of(pl["id"]), remote=is_remote(pl["host"]), ok=False, error="", dark=False, quiet=False, held=False, held_by="", held_note="", mode="",
                       trouble="", version="", plugins=[], broken={}, other=[])
            try:
                lst, cat = read_place(pl["id"])
            except HTTPException as e:
                row["error"] = e.detail
                out["places"].append(row)
                continue
            row.update(ok=True, dark=bool(lst.get("dark")), quiet=bool(lst.get("quiet")), held=bool(lst.get("held")), held_by=str(lst.get("held_by") or ""),
                       held_note=str(lst.get("held_note") or ""), mode=str(lst.get("mode") or ""), trouble=str(lst.get("trouble") or ""), version=str(lst.get("version") or ""),
                       plugins=cat.get("plugins") or [], broken=cat.get("broken") or {}, other=lst.get("other") or [])
            for d in lst.get("devices") or []:
                if not isinstance(d, dict) or not DEVICE.fullmatch(str(d.get("id", ""))):
                    continue                                              # an id that could not be put in a path is not shown
                d["place"], d["place_name"], d["radio"] = pl["id"], pl["name"], None
                d["on"] = d.get("on") is not False
                spec = role_spec(cat, d.get("plugin"), d.get("role"))
                d["role_name"] = (spec or {}).get("name", "")
                d["settings_form"] = (spec or {}).get("settings") or []
                tpl = stream_template((spec or {}).get("rfblur"), d.get("plugin"), d.get("role"), kinds) if spec else None
                d["options"] = plugin_options(d, cat.get("plugins") or [], kinds)
                d["radio_kind"] = tpl[0] if tpl else ""
                d["add_note"] = ""
                d["needs_transmit"] = ""
                if d.get("role") not in (None, "none") and not spec:
                    d["add_note"] = "The rfbind plugin for this role is missing."
                elif not spec or d.get("role") in (None, "none"):
                    d["add_note"] = "Choose what this device is used as first."
                elif not tpl and (d.get("plugin"), d.get("role")) in WORKER_BY_ROLE:
                    d["worker_kind"] = WORKER_BY_ROLE[(d.get("plugin"), d.get("role"))]       # no radio: a plugin's own program takes it
                    if row["mode"] != "rfblur" or not d.get("stream"):
                        d["add_note"] = "rfbind is not in rfblur mode, so the device has no stream for rfblur to read."
                elif not tpl:
                    kind = str((spec or {}).get("rfblur") or "").split(":", 1)[0].strip()
                    d["add_note"] = ("Enable the radio type \"%s\" first: Settings, Server, Radio types." % kind) if kind in KNOWN_KINDS \
                        else "rfblur has no radio type that takes this device's data yet."
                elif row["mode"] != "rfblur":
                    d["add_note"] = "rfbind is not in rfblur mode, so the device has no stream for rfblur to read."
                elif not d.get("stream"):
                    d["add_note"] = "The device has no stream."
                if (kinds.get(d["radio_kind"]) or {}).get("needs_input") and d["on"] and not reaches(d):
                    d["needs_transmit"] = NEEDS_TRANSMIT                   # rfbind drops what is sent to the modem until transmitting is on: it cannot start before
                d["declined"] = bool(db.execute("SELECT 1 FROM declined WHERE device=? AND place=?", (d["id"], pl["id"])).fetchone())
                rows = db.execute("SELECT radio_id, protocol FROM added WHERE device=? AND place=?", (d["id"], pl["id"])).fetchall()
                for r0 in rows:
                    f = feeds.get(r0["radio_id"]) if str(r0["protocol"]).startswith("feed:") else None
                    if f:
                        d["radio"] = {"id": f["id"], "label": f.get("label") or WORKER_NAME.get(f.get("kind"), f.get("kind")), "state": f.get("state"), "feed": True}
                        if f.get("state") in ("error", "held", "waiting", "off"):
                            d["radio"]["note"] = {"off": "Disabled in the Plugin manager.", "waiting": "Its plugin is off: enable it in the Plugin manager."}.get(
                                f["state"], f.get("error") or "Its program is not running.")
                        break
                    r = radios.get(r0["radio_id"])
                    if r and (r.get("protocol") in (None, r0["protocol"])):
                        d["radio"] = {"id": r["id"], "label": r.get("label"), "state": r.get("state")}
                        if not d["on"]:
                            d["radio"]["note"] = "Disabled at %s." % pl["name"]
                        break
                out["devices"].append(d)
            out["places"].append(row)
            out["dark"] = out["dark"] or row["dark"]
            out["held"] = out["held"] or row["held"]
            out["version"] = out["version"] or row["version"]
        if out["places"] and not any(p["ok"] for p in out["places"]):
            first = out["places"][0]
            raise HTTPException(503, ("%s: %s" % (first["name"], first["error"])) if len(out["places"]) > 1 else first["error"])
        return out

    def device_of(device, pl):
        if not DEVICE.fullmatch(device or ""):
            raise HTTPException(400, "That is not a device name.")
        v = listing(pl)
        d = next((x for x in v["devices"] if x["id"] == device), None)
        if not d:
            raise HTTPException(404, "That device is not at this place.")
        return d, v

    def audit(text, who):
        ctx.audit(text, who["name"])

    def viewer_view(v):
        """what a person who may only look is shown: no settings, no ids (they hold serial numbers), no addresses, no hold notes, no devices that have no role"""
        out = {k: v[k] for k in ("dark", "held", "version")}
        out["places"] = [{"id": p["id"], "name": p["name"], "remote": p["remote"], "tls": p["tls"], "ok": p["ok"], "error": "" if p["ok"] else "rfbind does not answer.", "dark": p["dark"],
                          "quiet": p["quiet"], "held": p["held"], "mode": p["mode"], "version": p["version"], "plugins": [], "broken": {}, "other": []} for p in v["places"]]
        out["devices"] = []
        for n, d in enumerate(v["devices"], 1):
            if d.get("role") in (None, "none"):
                continue
            keep = {k: d.get(k) for k in ("place", "place_name", "on", "state", "role_name", "transmits", "transmit", "keyed", "protocol", "plugged_in", "restarts",
                                           "receive_in_dark", "needs_transmit")}
            keep.update(id="Device %d" % n, name="", note="", settings={}, settings_form=[], fits={}, options=[], add_note="", radio=({"label": d["radio"].get("label"), "state": d["radio"].get("state")} if d.get("radio") else None))
            out["devices"].append(keep)
        return out

    @ctx.router.get("/api/rfbind")
    def view(who=viewer):
        v = listing()
        return v if who.get("role") == "admin" else viewer_view(v)

    @ctx.router.get("/api/rfbind/devices/{device}/form")
    def device_form(device: str, place: str = "", who=admin):
        """A device's settings as rfbind keeps them, for the settings of the radio it was added as (the radio's own menu shows them, so nothing has to be set
        on this plugin's page first): {section, state, note, fields: [{key, label, kind, value, choices, hint, min, max}]}. Saved with the PUT below, whole."""
        pl = place_of(place)
        d = next((x for x in listing()["devices"] if x.get("id") == device and x.get("place") == pl), None)
        if d is None:
            raise HTTPException(404, "rfbind has no such device there.")
        have = d.get("settings") if isinstance(d.get("settings"), dict) else {}
        fields = [dict({k: s[k] for k in ("key", "label", "kind", "choices", "hint", "min", "max") if k in s}, value=have.get(s["key"], s.get("default")))
                  for s in d.get("settings_form") or [] if isinstance(s, dict) and s.get("key")]
        return {"section": "rfbind", "state": d.get("state") or "", "note": d.get("note") or "", "fields": fields}

    @ctx.router.put("/api/rfbind/devices/{device}")
    def change(device: str, body: dict = Body(...), who=admin):
        """A device's role, settings, name, or its on and off. On and off is sent alone, as {"on": bool}."""
        pl = place_of(str(body.get("place") or ""))
        place = {k: v for k, v in body.items() if k not in ("place", "confirm")}
        if not DEVICE.fullmatch(device):
            raise HTTPException(400, "That is not a device name.")
        if "on" in place:
            if not isinstance(place["on"], bool):
                raise HTTPException(400, "Say on or off.")
            if len(place) > 1:
                raise HTTPException(400, "Turn a device on or off by itself, apart from other changes.")
            d, _ = device_of(device, pl)
            if d.get("role") in (None, "", "none"):
                raise HTTPException(409, "Give it a role first.")                  # rfbind accepts it and changes nothing: not reported as done
            if place["on"] and d.get("transmits") is not False and not body.get("confirm"):
                raise HTTPException(409, "Confirm turning this device on: its role can transmit. It listens only until transmitting is allowed.")
            status, ans = put("/api/devices/" + device, {"on": place["on"]}, pl, "a device", unsure=not place["on"])
            if status >= 300:
                raise refused(status, ans, off=not place["on"], unsure=not place["on"])
            audit("device %s at %s turned %s" % (device, pname(pl), "on" if place["on"] else "off"), who)
            return listing()
        allowed = {"plugin", "role", "settings", "name", "receive_in_dark"}
        extra = set(place) - allowed
        if extra:
            raise HTTPException(400, "Not changed here: %s." % ", ".join(sorted(map(str, extra)))[:100])
        send = {k: place[k] for k in allowed if k in place}
        if not send:
            raise HTTPException(400, "Choose a role, settings, a name or whether it keeps receiving while dark.")
        d, v = device_of(device, pl)
        row = next(p for p in v["places"] if p["id"] == pl)
        cat = {"plugins": row["plugins"]}
        for k in ("plugin", "role", "name"):
            if k in send and not isinstance(send[k], str):
                raise HTTPException(400, "A %s is words." % k)
        if "receive_in_dark" in send and not isinstance(send["receive_in_dark"], bool):
            raise HTTPException(400, "Say yes or no.")
        if "name" in send:
            send["name"] = " ".join(send["name"].split())[:40]
        if send.get("role") == "none":
            send.pop("plugin", None)                                  # no role: no plugin is sent with it, whatever the page said
        role = send.get("role", d.get("role"))
        plugin = send.get("plugin", d.get("plugin"))
        if "plugin" in send and "role" not in send:
            raise HTTPException(400, "Choose the role together with the plugin.")
        if "role" in send and send["role"] != "none":
            # a role id is not enough: sensors, packet and ships are offered by several plugins. The plugin is always chosen and always sent with the role.
            plug = send.get("plugin")
            if not plug:
                raise HTTPException(400, "Choose the plugin as well as the role: several plugins offer the same role.")
            fits = d.get("fits") if isinstance(d.get("fits"), dict) else None
            if (fits is not None and plug not in fits and plug != d.get("plugin")) or not role_spec(cat, plug, send["role"]):
                raise HTTPException(400, "rfbind has no such role for this device.")
            plugin = plug
        if "settings" in send:
            spec = role_spec(cat, plugin, role)
            if not spec:
                raise HTTPException(400, "Choose a role before its settings.")
            bad = check_settings(spec.get("settings"), send["settings"])
            if bad:
                raise HTTPException(400, bad)
        if send.get("receive_in_dark") is True:
            spec = role_spec(cat, plugin, role)
            if not spec or spec.get("transmits") is not False:
                raise HTTPException(400, "Only a device used as a receiver that cannot transmit can keep receiving while dark.")
            kinds = stream_kinds()
            got = stream_template(spec.get("rfblur"), plugin, role, kinds)                   # the kind the stream feeds, resolved as it is when the radio is added
            if not got or not kinds.get(got[0], {}).get("keep_in_dark"):
                raise HTTPException(400, "This kind of radio data is not kept while rfblur is dark. Disable receiving while dark.")
        ask("PUT", "/api/devices/" + device, send, at=pl)
        what = ("role " + str(send["role"])) if "role" in send else ("receiving while dark " + ("on" if send["receive_in_dark"] else "off")) if "receive_in_dark" in send else ("settings " + ", ".join(sorted(map(str, send["settings"])))[:80]) if "settings" in send else "name"
        audit("device %s at %s set to %s" % (device, pname(pl), what), who)
        return listing()

    @ctx.router.put("/api/rfbind/devices/{device}/transmit")
    def transmit(device: str, body: dict = Body(...), who=admin):
        """Allow a device to transmit, or stop it. A separate switch, confirmed, and every change is a line in the record, written first:
        when the record cannot be written, the device is not allowed to transmit."""
        pl = place_of(str(body.get("place") or ""))
        on = body.get("on")
        if not isinstance(on, bool):
            raise HTTPException(400, "Say on or off.")
        if on and body.get("confirm") is not True:
            raise HTTPException(400, "Confirm that this device may transmit. It puts it on the air.")
        d, v = device_of(device, pl)
        if on:
            if d.get("transmits") is not True:
                raise HTTPException(409, "This device's role cannot transmit, so there is nothing to switch." if d.get("transmits") is False else "rfbind does not say whether this role transmits, so it is not switched.")
            if d.get("role") in (None, "none") or not role_spec({"plugins": next(p for p in v["places"] if p["id"] == pl)["plugins"]}, d.get("plugin"), d.get("role")):
                raise HTTPException(409, "The rfbind plugin for this role is missing, so nothing says what the device would transmit.")
            if d.get("transmit"):
                return listing()
        where = "device %s at %s" % (device, pname(pl))                     # turning off is always sent: it is never refused for a role, and it is never wrong
        note = " ".join(str(body.get("note") or "").split())[:100]
        try:
            audit("transmitting %s for %s%s" % ("ALLOWED" if on else "stopped", where, (": " + note) if note else ""), who)
        except Exception as e:
            if on:
                raise HTTPException(500, "The record could not be written (%s), so transmitting was not allowed." % says(e))

        def failed(why):
            try:
                audit("transmitting for %s was not %s: %s" % (where, "allowed" if on else "stopped", why[:160]), who)
            except Exception:
                pass
        try:
            status, ans = put("/api/devices/%s/transmit" % device, {"on": on}, pl, "transmitting", unsure=True)
            if on and status == 409 and isinstance(ans, dict) and ans.get("needs_confirm") is True:
                # rfbind asks for the confirmation the person already gave here (checked above): sent once, and only when rfbind asks for it. rfbind then
                # makes the transmit grant for this one device itself and records it.
                status, ans = put("/api/devices/%s/transmit" % device, {"on": True, "confirm": True}, pl, "transmitting", unsure=True)
        except HTTPException as e:
            failed(str(e.detail))
            raise
        if status >= 300:
            e = refused(status, ans, off=not on, unsure=True)
            failed(str(e.detail))
            raise e
        now = next((x for x in (ans or {}).get("devices") or [] if isinstance(x, dict) and x.get("id") == device), None) if isinstance(ans, dict) else None
        if now is not None and bool(now.get("transmit")) != on:
            failed("rfbind did not take the change")
            raise HTTPException(502, "rfbind answered, but the transmit switch did not change. " + MAY_NOT_HAVE)
        return listing()

    @ctx.router.delete("/api/rfbind/devices/{device}")
    def forget(device: str, place: str = "", confirm: bool = False, who=admin):
        """Forget what was chosen for a device (its role, settings and name). The radios added for it stay and lose their data until removed."""
        pl = place_of(place)
        if not confirm:
            raise HTTPException(400, "Confirm forgetting this device's choices.")
        device_of(device, pl)
        ask("DELETE", "/api/devices/" + device, at=pl)
        db.execute("DELETE FROM added WHERE device=? AND place=?", (device, pl))
        audit("device %s at %s forgotten" % (device, pname(pl)), who)
        return listing()

    @ctx.router.get("/api/rfbind/devices/{device}/log")
    def log(device: str, place: str = "", who=admin):
        if not DEVICE.fullmatch(device):
            raise HTTPException(400, "That is not a device name.")
        return ask("GET", "/api/devices/%s/log" % device, at=place_of(place))

    def add_device(d, v, pl, by):
        """Add one listed device to rfblur (a radio, or a hand-over to a plugin's own program). by: the name for the record. Returns {"radio"|"feed": ...,
        "warning"}; HTTPException(409) with the reason when it cannot be added."""
        device = d["id"]
        if d.get("add_note"):
            raise HTTPException(409, d["add_note"])
        if not d["on"]:
            raise HTTPException(409, "The device is disabled.")
        row = next(p for p in v["places"] if p["id"] == pl)
        spec = role_spec({"plugins": row["plugins"]}, d.get("plugin"), d.get("role"))
        kinds = stream_kinds()
        got = stream_template(spec.get("rfblur"), d.get("plugin"), d.get("role"), kinds)
        wk = None if got else WORKER_BY_ROLE.get((d.get("plugin"), d.get("role")))
        if wk:
            name = WORKER_NAME.get(wk, wk)
            try:
                f = ctx.feed_add(wk, pl, device, d.get("name") or "%s %s" % (name, device[-6:]))
            except Exception as e:
                why = str(e)
                if "takes" in why and "data from a companion" in why:
                    why = "Enable the plugin \"%s\" first, in the Plugin manager." % name
                elif "streams:feed@" in why or "not granted" in why or "permission" in why.lower():
                    why = "This plugin was not yet allowed to hand devices to \"%s\". Approve its new permission in the Plugin manager, then try again." % name
                raise HTTPException(409, why[:300])
            db.execute("INSERT OR REPLACE INTO added (device, place, protocol, radio_id) VALUES (?,?,?,?)", (device, pl, "feed:" + wk, f["id"]))
            db.execute("DELETE FROM declined WHERE device=? AND place=?", (device, pl))
            ctx.audit("device %s at %s handed to the plugin %s" % (device, pname(pl), name), by)
            return {"feed": f, "warning": ""}
        if not got:
            raise HTTPException(409, "rfblur has no radio type that takes this device's data now: its plugin may be off.")
        kind, template = got
        label = d.get("name") or "%s %s" % (spec.get("name") or kinds[kind].get("name") or kind, device[-6:])
        options = {"companion_template": template}
        if any(x.get("key") == "longest" for x in spec.get("settings") or []):
            # the device lets go of its transmitter after this many seconds (rfbind's own setting, 60 unless a person set it): the driver stays under it
            given = (d.get("settings") or {}).get("longest")
            if given is None:
                given = next((x.get("default") for x in spec["settings"] if x.get("key") == "longest"), 60)
            if isinstance(given, (int, float)) and not isinstance(given, bool) and 1 <= given <= 600:
                options["device_longest_s"] = int(given)
        try:
            r = ctx.radio_add(kind, "companion:%s:%s:%s" % (PID, pl, device), label, options)
        except Exception as e:
            raise HTTPException(409, str(e)[:300])
        db.execute("INSERT OR REPLACE INTO added (device, place, protocol, radio_id) VALUES (?,?,?,?)", (device, pl, kind, r["id"]))
        db.execute("DELETE FROM declined WHERE device=? AND place=?", (device, pl))
        ctx.audit("device %s at %s added to rfblur as the radio %s" % (device, pname(pl), r.get("label") or r["id"]), by)
        warn = ""
        if row["remote"] and not row["tls"]:
            warn = "This place is reached over plain http: the data of the device crosses the network without protection."
        return {"radio": r, "warning": warn}

    @ctx.router.post("/api/rfbind/devices/{device}/radio")
    def add_radio(device: str, place: str = "", who=admin):
        """Add the device to rfblur as a radio. rfblur opens the device's stream itself; the radio's connection names the place and the device."""
        pl = place_of(place)
        d, v = device_of(device, pl)
        out = add_device(d, v, pl, who["name"])
        out["devices"] = listing()
        return out

    sweep_mu = threading.Lock()

    def reconcile(by=AUTO_NAME, now=None):
        """Bring rfblur's radios in line with what each place in "auto" mode reports (the owner's rule: everything on its own). Adds a radio (or hands the
        device to a plugin's program) for every device that has a role, is enabled and has a stream rfblur can take; never enables a device, never allows
        transmitting (rfbind's own switch, confirmed there). A device whose role was set to none loses its radio once that has held for ROLE_NONE_S. A device
        that is merely unplugged keeps its radio. A radio a person removed in rfblur is not added again by itself. Nothing is done while a place is dark.
        Returns {"added": [names], "removed": [names], "skipped": [{"device", "why"}], "warning": str}."""
        out = {"added": [], "removed": [], "skipped": [], "warning": ""}
        if not sweep_mu.acquire(blocking=False):
            return out
        try:
            now = time.time() if now is None else now
            try:
                v = listing()
            except HTTPException:
                return out
            try:                                                 # what rfblur holds now; when it cannot be read nothing is concluded from its absence
                radios = {r["id"] for r in ctx.radios()}
                ask = getattr(ctx, "feeds", None)
                feeds = {f["id"] for f in ask()} if ask else set()
            except Exception:
                return out
            plain = []
            for row in v["places"]:
                pl = row["id"]
                if not row["ok"] or row["dark"] or v["dark"] or row["add_mode"] != "auto":
                    continue
                for d in [x for x in v["devices"] if x["place"] == pl]:
                    dev, name = d["id"], d.get("name") or d.get("label") or d["id"]
                    had = db.execute("SELECT radio_id, protocol FROM added WHERE device=? AND place=?", (dev, pl)).fetchall()
                    live = [r0 for r0 in had if r0["radio_id"] in (feeds if str(r0["protocol"]).startswith("feed:") else radios)]
                    if had and not live:                         # a person removed its radio in rfblur: theirs to add again
                        db.execute("DELETE FROM added WHERE device=? AND place=?", (dev, pl))
                        db.execute("INSERT OR IGNORE INTO declined (device, place) VALUES (?,?)", (dev, pl))
                        continue
                    if d.get("role") in (None, "", "none"):
                        if not live:
                            continue
                        first = db.execute("SELECT since FROM role_none WHERE device=? AND place=?", (dev, pl)).fetchone()
                        if not first:
                            db.execute("INSERT OR REPLACE INTO role_none (device, place, since) VALUES (?,?,?)", (dev, pl, now))
                            continue
                        if now - first["since"] < ROLE_NONE_S:
                            continue
                        for r0 in live:
                            try:
                                if str(r0["protocol"]).startswith("feed:"):
                                    ctx.feed_remove(r0["radio_id"])
                                else:
                                    ctx.radio_remove(r0["radio_id"])
                            except Exception as e:
                                out["skipped"].append({"device": name, "why": str(e)[:200]})
                                continue
                            db.execute("DELETE FROM added WHERE device=? AND place=? AND protocol=?", (dev, pl, r0["protocol"]))
                            out["removed"].append(name)
                            ctx.audit("device %s at %s has no role any more: its radio %s was removed from rfblur" % (dev, pname(pl), r0["radio_id"]), by)
                        db.execute("DELETE FROM role_none WHERE device=? AND place=?", (dev, pl))
                        continue
                    db.execute("DELETE FROM role_none WHERE device=? AND place=?", (dev, pl))
                    if live or d.get("declined") or not d["on"] or d.get("add_note"):
                        continue                                 # (why a device is not added is on its row: add_note, or that it is disabled)
                    try:
                        got = add_device(d, v, pl, by)
                    except HTTPException as e:
                        out["skipped"].append({"device": name, "why": str(e.detail)[:200]})
                        continue
                    out["added"].append((got.get("radio") or got.get("feed") or {}).get("label") or name)
                    if got.get("warning"):
                        plain.append(row["name"])
            if plain:                                            # said once for a place, not for every radio
                out["warning"] = "Reached over plain http, so the data of its devices crosses the network without protection: %s." % ", ".join(sorted(set(plain)))
            return out
        finally:
            sweep_mu.release()

    @ctx.router.post("/api/rfbind/reconcile")
    def reconcile_now(who=admin):
        """What the page asks when it is opened: add what the places in "auto" mode report. Returns what was done and the listing."""
        out = reconcile(who["name"] + " (automatic)")
        out["devices"] = listing()
        return out

    @ctx.router.put("/api/rfbind/places/{place}/mode")
    def set_mode(place: str, body: dict = Body(...), who=admin):
        """{"mode": "auto" | "manual"}: how the devices of this place come into rfblur."""
        pl = place_of(place)
        mode = body.get("mode")
        if mode not in MODES:
            raise HTTPException(400, "Choose auto or manual.")
        db.execute("INSERT OR REPLACE INTO place_mode (place, mode) VALUES (?,?)", (pl, mode))
        audit("devices at %s are now added %s" % (pname(pl), "automatically" if mode == "auto" else "by hand"), who)
        out = reconcile(who["name"] + " (automatic)") if mode == "auto" else {"added": [], "removed": [], "skipped": [], "warning": ""}
        out["devices"] = listing()
        return out

    every = getattr(ctx, "every", None)
    if every:                                                    # the sweep between page visits: a device plugged in later is added without anyone looking
        try:
            every(SWEEP_S, reconcile, deferrable=True)
        except Exception:
            pass
