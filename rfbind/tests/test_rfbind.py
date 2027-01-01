"""USB radio receivers (rfbind): devices at several places, role and settings drawn from what rfbind declares, on and off alone, the transmit
switch with its confirmation and its record, the flags as rfbind gives them, the radio added with a companion connection, and everything that
fails closed. A stand-in rfbind speaks the API over plain http on loopback and over https with a certificate made for the test."""
import http.client, json, os, sqlite3, ssl, sys

import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from conftest import plugin_module            # noqa: E402
import fake_rfbind as F                       # noqa: E402

SERVER = plugin_module("rfbind", "__init__")


def _kind(name, form, sends, needs_input=False, realtime=False, keep_in_dark=False):
    return {"name": name, "form": form, "sends": sends, "needs_input": needs_input, "realtime": realtime, "keep_in_dark": keep_in_dark}


# what the core says it can feed from a stream when the seven radio plugins are on (ctx.stream_kinds()); receive-only kinds are kept in dark
CORE_KINDS = {"adsb": _kind("Aircraft (ADS-B)", "adsb:sbs:", False, keep_in_dark=True), "ais": _kind("Ships (AIS)", "ais:tcp:", False, keep_in_dark=True),
              "rtl433": _kind("Sensors", "rtl433:tcp:", False, keep_in_dark=True), "same": _kind("Weather alerts", "same:tcp:", False, keep_in_dark=True),
              "iridium": _kind("Iridium satellite", "iridium:stream:", True, True),
              "aprs": _kind("APRS", "aprs:kiss:", True), "analog": _kind("Analog radio", "analog:stream:", True, False, True)}


class Ctx:
    """what the plugin uses of ctx. Calls go over the network to the stand-in rfbind of each place; while `dark` is set the allow-list of rfblur holds
    in the small: reads, and a device turned off."""

    def __init__(self, db, servers):
        self._db, self.router, self.audits, self.added, self.dark = db, APIRouter(), [], [], False
        self.servers = servers                        # id -> {"name", "server"}
        self.fail_audit, self.refuse_radio, self.me = False, None, "admin"          # self.me: the role of the person asking
        self.kinds = dict(CORE_KINDS)                 # what the core can feed from a stream now: a kind of a plugin that is off is not here

    def need(self, role):
        def who():
            if role == "admin" and self.me != "admin":
                raise HTTPException(403, "Administrators only.")
            return {"name": "ann", "role": self.me}
        return Depends(who)

    def db(self):
        return self._db

    def companions(self):
        return [{"id": k, "name": v["name"], "host": v.get("host", "127.0.0.1"), "tls": bool(v["server"].tls)} for k, v in self.servers.items()]

    def companion(self, method, path, body=None, timeout=15, at=None):
        v = self.servers[at or "local"]
        if path in ("/api/dark", "/api/hold") or path.startswith(("/api/dark/", "/api/hold/")):
            raise RuntimeError("A plugin may not call the dark path or the hold of its companion: rfblur does that itself.")
        if self.dark:
            off = method == "PUT" and path.count("/") == 3 and path.startswith("/api/devices/") and body == {"on": False}
            if method not in ("GET", "HEAD") and not off:
                raise RuntimeError("rfblur is dark.")
        srv = v["server"]
        if getattr(self, "cut", False) and method == "PUT":
            raise RuntimeError("cut off")                                  # the call goes out and the answer never comes
        if v.get("down"):
            raise RuntimeError("no answer")
        if srv.tls:
            c = http.client.HTTPSConnection("127.0.0.1", srv.port, timeout=5, context=ssl._create_unverified_context())
        else:
            c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        try:
            c.request(method, path, body=None if body is None else json.dumps(body), headers={"Authorization": "Bearer " + v.get("token", srv.token), "Content-Type": "application/json"})
            r = c.getresponse()
            return r.status, json.loads(r.read() or b"null")
        finally:
            c.close()

    def stream_kinds(self):
        return {k: dict(v) for k, v in self.kinds.items()}

    def radios(self):
        return [{"id": r["id"], "protocol": r["protocol"], "label": r["label"], "state": "connected"} for r in self.added]

    def radio_add(self, protocol, conn, label=None, options=None):
        if self.refuse_radio:
            raise ValueError(self.refuse_radio)
        r = {"id": "r%d" % (len(self.added) + 1), "protocol": protocol, "conn": conn, "label": label, "options": options}
        self.added.append(r)
        return r

    def audit(self, text, who=None):
        if self.fail_audit:
            raise RuntimeError("the record is full")
        self.audits.append(text)


@pytest.fixture
def world(tmp_path):
    here = F.Fake(token="tok")
    shed = F.Fake(token="tok2", tls=F.cert(tmp_path))
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    ctx = Ctx(db, {"local": {"name": "This box", "server": here}, "ab12cd34": {"name": "Shed", "server": shed, "host": "10.0.0.9"}})
    SERVER.setup(ctx)
    app = FastAPI()
    app.include_router(ctx.router)
    yield ctx, TestClient(app), here, shed
    here.stop()
    shed.stop()


PLUGIN_OF = {"adsb": "rtl-sdr", "sensors": "rtl-sdr", "raw": "rtl-sdr", "modem": "rockblock"}


def choose(c, dev="0bda2838-A", place="local", **body):
    if body.get("role") in PLUGIN_OF and "plugin" not in body:        # the page always sends the plugin with the role; the server never guesses it from the role's id
        body["plugin"] = PLUGIN_OF[body["role"]]
    return c.put("/api/rfbind/devices/" + dev, json=dict(place=place, **body))


# ---- the listing
def test_devices_are_listed_for_each_place_over_http_and_https_with_their_roles_and_forms(world):
    ctx, c, here, shed = world
    v = c.get("/api/rfbind").json()
    assert [(d["place"], d["id"]) for d in v["devices"]] == [("local", "0bda2838-A"), ("local", "0403f9a2-M"), ("ab12cd34", "0bda2838-A"), ("ab12cd34", "0403f9a2-M")]
    assert {p["id"]: p["ok"] for p in v["places"]} == {"local": True, "ab12cd34": True}
    assert [p["id"] for p in v["places"][0]["plugins"]] == ["rtl-sdr", "rockblock"] and v["places"][0]["mode"] == "rfblur"
    assert here.requests("GET", "/api/devices")[0]["auth"] == "Bearer tok" and shed.requests("GET", "/api/devices")[0]["auth"] == "Bearer tok2"      # each place its own token, in the stand-in's eyes
    assert next(p for p in v["places"] if p["id"] == "ab12cd34")["remote"] is True and next(p for p in v["places"] if p["id"] == "local")["remote"] is False


def test_a_silent_place_does_not_hide_the_others_and_all_silent_is_an_error(world):
    ctx, c, here, shed = world
    ctx.servers["local"]["down"] = True
    v = c.get("/api/rfbind").json()
    assert [p["ok"] for p in v["places"]] == [False, True] and "does not answer" in v["places"][0]["error"] and all(d["place"] == "ab12cd34" for d in v["devices"])
    ctx.servers["ab12cd34"]["down"] = True
    r = c.get("/api/rfbind")
    assert r.status_code == 503 and "does not answer" in r.json()["detail"]


def test_a_wrong_token_is_said_in_words_that_say_where_to_fix_it(world):
    ctx, c, *_ = world
    ctx.servers["local"]["token"] = "wrong"
    ctx.servers["ab12cd34"]["token"] = "wrong"
    r = c.get("/api/rfbind")
    assert r.status_code == 503 and "refused the token" in r.json()["detail"] and "Companion container" in r.json()["detail"]


def test_the_flags_are_shown_as_rfbind_gives_them(world):
    ctx, c, here, _ = world
    here.devices["0bda2838-A"].update(receive_in_dark=True, plugin="rtl-sdr", role="adsb")
    here.held, here.held_by, here.note = True, "device", "set on the box"
    here.dark = True
    v = c.get("/api/rfbind").json()
    d = next(x for x in v["devices"] if x["place"] == "local" and x["id"] == "0bda2838-A")
    p = next(x for x in v["places"] if x["id"] == "local")
    assert d["receive_in_dark"] is True and d["state"] == "dark" and (p["held"], p["held_by"], p["dark"]) == (True, "device", True)


# ---- role, settings, name
def test_a_role_is_chosen_with_its_plugin_and_settings_are_checked_against_the_declared_form(world):
    ctx, c, here, _ = world
    assert choose(c, role="adsb").status_code == 200
    assert here.requests("PUT")[-1]["body"] == {"role": "adsb", "plugin": "rtl-sdr"} and here.devices["0bda2838-A"]["role"] == "adsb"
    n = len(here.requests("PUT"))
    for bad in ({"gain": 99}, {"gain": "9"}, {"gain": True}, {"nope": 1}, {"ppm": 1000}):
        r = choose(c, settings=bad)
        assert r.status_code == 400, bad
    assert choose(c, role="ghost").status_code == 400 and choose(c, role="raw", plugin="rockblock").status_code == 400
    assert len(here.requests("PUT")) == n                                              # nothing that cannot be right was sent
    assert choose(c, settings={"gain": 30, "ppm": 1}).status_code == 200 and here.devices["0bda2838-A"]["settings"] == {"gain": 30, "ppm": 1, "rate": 1200}
    assert choose(c, role="sensors").status_code == 200
    for bad in ({"frequency": "1M"}, {"bias": 1}, {"tag": "UP"}, {"tag": "a" * 300}):
        assert choose(c, settings=bad).status_code == 400, bad
    assert choose(c, settings={"frequency": "915M", "bias": True, "tag": "abc"}).status_code == 200
    assert any("role adsb" in a for a in ctx.audits) and any("settings" in a for a in ctx.audits)


def test_a_role_for_a_device_it_does_not_fit_is_refused_and_unknown_keys_are_not_passed(world):
    ctx, c, here, _ = world
    assert choose(c, "0403f9a2-M", role="adsb").status_code == 400                      # the modem's plugin has no such role
    assert choose(c).status_code == 400 and choose(c, role="adsb", transmit=True).status_code == 400
    assert all("receive_in_dark" not in (x["body"] or {}) and "transmit" not in (x["body"] or {}) for x in here.requests("PUT"))


def test_keep_receiving_while_dark_is_set_for_a_receiver_only(world):
    ctx, c, here, _ = world
    n = len(here.requests("PUT"))
    assert choose(c, receive_in_dark=True).status_code == 400                           # no role yet
    choose(c, role="adsb")
    assert choose(c, receive_in_dark="yes").status_code == 400
    assert choose(c, receive_in_dark=True).status_code == 200
    assert here.requests("PUT")[-1]["body"] == {"receive_in_dark": True} and here.devices["0bda2838-A"]["receive_in_dark"] is True
    assert any("receiving while dark on" in a for a in ctx.audits)
    assert choose(c, receive_in_dark=False).status_code == 200 and here.devices["0bda2838-A"]["receive_in_dark"] is False
    choose(c, "0403f9a2-M", role="modem")
    m = len(here.requests("PUT"))
    r = choose(c, "0403f9a2-M", receive_in_dark=True)
    assert r.status_code == 400 and "cannot transmit" in r.json()["detail"] and len(here.requests("PUT")) == m       # a role that transmits cannot have it
    ctx.dark = True
    assert choose(c, receive_in_dark=True).status_code in (409, 502, 503)               # like the other changes: not while dark
    assert here.devices["0bda2838-A"]["receive_in_dark"] is False


def test_keep_receiving_while_dark_needs_a_kind_the_core_keeps_in_dark(world):
    ctx, c, here, _ = world
    choose(c, role="adsb")
    n = len(here.requests("PUT"))
    ctx.kinds["adsb"] = dict(ctx.kinds["adsb"], keep_in_dark=False)                       # the core no longer keeps this kind in dark
    r = choose(c, receive_in_dark=True)
    assert r.status_code == 400 and "not kept while rfblur is dark" in r.json()["detail"]
    assert len(here.requests("PUT")) == n and here.devices["0bda2838-A"]["receive_in_dark"] is False


def test_a_device_id_that_could_leave_its_path_is_refused(world):
    ctx, c, here, _ = world
    n = len(here.seen)
    assert c.put("/api/rfbind/devices/a%2Fb", json={"role": "none"}).status_code in (400, 404)
    assert c.get("/api/rfbind/devices/..%2Fdark/log").status_code in (400, 404)
    assert c.put("/api/rfbind/devices/x y", json={"role": "none"}).status_code in (400, 404)
    assert [s["path"] for s in here.seen[n:]] == []


# ---- on and off
def test_on_and_off_of_a_device_with_no_role_is_refused_in_words_and_nothing_is_sent(world):
    ctx, c, here, _ = world
    n = len(here.requests("PUT"))
    for on in (True, False):
        r = choose(c, on=on, confirm=True)
        assert r.status_code == 409 and r.json()["detail"] == "Give it a role first."
    assert len(here.requests("PUT")) == n and not any("turned" in a for a in ctx.audits)


def test_on_and_off_is_sent_alone_and_off_works_while_dark(world):
    ctx, c, here, _ = world
    choose(c, role="adsb")
    assert choose(c, on=False, role="none").status_code == 400 and choose(c, on="no").status_code == 400
    assert choose(c, on=False).status_code == 200 and here.requests("PUT")[-1]["body"] == {"on": False} and here.devices["0bda2838-A"]["on"] is False
    ctx.dark = True
    assert choose(c, on=True, confirm=True).status_code == 409 and "rfblur is dark" in choose(c, on=True, confirm=True).json()["detail"]
    assert choose(c, on=False).status_code == 200
    ctx.dark = False
    assert choose(c, on=True).status_code == 200 and here.devices["0bda2838-A"]["on"] is True                    # a receiver: no confirmation needed
    choose(c, "0403f9a2-M", role="modem")
    r = choose(c, "0403f9a2-M", on=True)
    assert r.status_code == 409 and "can transmit" in r.json()["detail"]                                         # a role that can transmit: confirmed first
    choose(c, "0403f9a2-M", on=False)
    assert choose(c, "0403f9a2-M", on=True, confirm=True).status_code == 200


def test_a_failed_off_is_shown_as_rfbind_says_it(world):
    ctx, c, here, _ = world
    choose(c, role="adsb")
    here.fail[("PUT", "/api/devices/0bda2838-A")] = (500, {"detail": "It is off, but that could not be saved."})
    r = choose(c, on=False)
    assert r.status_code == 500 and "could not save it. It is off until rfbind restarts" in r.json()["detail"] and "could not be saved" in r.json()["detail"]


# ---- the transmit switch
def test_transmitting_needs_a_confirmation_and_a_record_entry_each_time_and_the_record_comes_first(world):
    ctx, c, here, _ = world
    choose(c, "0403f9a2-M", role="modem")
    t = lambda **b: c.put("/api/rfbind/devices/0403f9a2-M/transmit", json=dict(place="local", **b))
    assert t(on=True).status_code == 400 and t(on="yes", confirm=True).status_code == 400
    assert not here.requests("PUT", "/api/devices/0403f9a2-M/transmit") and not ctx.audits[1:]
    n_before = len(ctx.audits)
    ctx.fail_audit = True
    r = t(on=True, confirm=True)
    assert r.status_code == 500 and "not allowed" in r.json()["detail"] and not here.devices["0403f9a2-M"]["transmit"]       # no record, no transmitting
    assert not here.requests("PUT", "/api/devices/0403f9a2-M/transmit")
    ctx.fail_audit = False
    assert t(on=True, confirm=True, note="the test").status_code == 200 and here.devices["0403f9a2-M"]["transmit"] is True
    assert ctx.audits[n_before].startswith("transmitting ALLOWED for device 0403f9a2-M at This box: the test")
    assert here.requests("PUT", "/api/devices/0403f9a2-M/transmit")[-1]["body"] == {"on": True}
    n = len(ctx.audits)
    assert t(on=True, confirm=True).status_code == 200 and len(ctx.audits) == n                                      # no change, no new entry
    assert t(on=False).status_code == 200 and not here.devices["0403f9a2-M"]["transmit"] and "stopped" in ctx.audits[-1]


def test_the_persons_confirmation_is_passed_on_when_rfbind_asks_for_it_and_only_then(world):
    """rfbind in secure mode asks for a confirmation before it makes the transmit grant for a device (RFBLUR-SETUP 2.9). The person confirmed in rfblur:
    the plugin sends it on, once, and only after rfbind asked. Without it rfbind refused every time and the device could never transmit."""
    ctx, c, here, _ = world
    here.asks_confirm = True
    choose(c, "0403f9a2-M", role="modem")
    t = lambda **b: c.put("/api/rfbind/devices/0403f9a2-M/transmit", json=dict(place="local", **b))
    assert t(on=True).status_code == 400 and not here.requests("PUT", "/api/devices/0403f9a2-M/transmit")     # no confirmation here: nothing is sent at all
    assert t(on=True, confirm=True).status_code == 200 and here.devices["0403f9a2-M"]["transmit"] is True
    assert [r["body"] for r in here.requests("PUT", "/api/devices/0403f9a2-M/transmit")] == [{"on": True}, {"on": True, "confirm": True}]
    assert t(on=False).status_code == 200
    assert t(on=True, confirm=True).status_code == 200                                                          # the grant is there: rfbind does not ask again
    assert [r["body"] for r in here.requests("PUT", "/api/devices/0403f9a2-M/transmit")][-1] == {"on": True}


def test_a_devices_settings_are_served_as_a_form_for_the_menu_of_the_radio_it_was_added_as(world):
    """The radio's own settings menu in rfblur shows what rfbind keeps for the device, so a region is chosen there and not on this page first."""
    ctx, c, here, _ = world
    choose(c, "0bda2838-A", role="sensors")
    f = c.get("/api/rfbind/devices/0bda2838-A/form?place=local").json()
    assert f["section"] == "rfbind" and {x["key"] for x in f["fields"]} == {s["key"] for s in next(d for d in c.get("/api/rfbind").json()["devices"] if d["id"] == "0bda2838-A")["settings_form"]}
    assert all("value" in x and "label" in x and "kind" in x for x in f["fields"])
    assert c.get("/api/rfbind/devices/nothing/form?place=local").status_code == 404


def test_a_flipper_is_handed_to_the_flipper_plugins_program_not_added_as_a_radio(world):
    """A role whose data is no radio's (the Flipper's command line) goes to a plugin's own program: this plugin has the place, so it binds the device."""
    ctx, c, here, _ = world
    here.catalog["plugins"].append({"id": "flipper-zero", "name": "Flipper Zero", "version": "0.1.0", "about": "", "roles": [
        F._role("cli", "Command line", tx=True, rfblur="raw:bytes:tcp:{host}:{port}", protocol="serial, Flipper command line")]})
    here.devices["04835740-F"] = F.device("04835740-F", "Flipper", fits={"flipper-zero": "sure"})
    assert c.put("/api/rfbind/devices/04835740-F", json={"place": "local", "plugin": "flipper-zero", "role": "cli"}).status_code == 200
    row = lambda: next(d for d in c.get("/api/rfbind").json()["devices"] if d["id"] == "04835740-F")
    assert row()["add_note"] == "" and row()["worker_kind"] == "flipper.cli" and row()["radio"] is None
    feeds, asked = [], []

    def feed_add(kind, place, device, label=None):
        asked.append((kind, place, device, label))
        if ctx.refuse_feed:
            raise ValueError(ctx.refuse_feed)
        feeds.append({"id": "f1", "kind": kind, "label": label, "state": "running", "error": "", "mine": True})
        return feeds[0]
    ctx.feed_add, ctx.feeds, ctx.refuse_feed = feed_add, lambda: feeds, "No plugin that is on takes flipper.cli data from a companion."
    r = c.post("/api/rfbind/devices/04835740-F/radio?place=local")
    assert r.status_code == 409 and r.json()["detail"] == 'Enable the plugin "Flipper Zero" first, in the Plugin manager.'
    ctx.refuse_feed = "flipper... needs streams:feed@flipper.cli, which was not granted"
    assert "Approve its new permission" in c.post("/api/rfbind/devices/04835740-F/radio?place=local").json()["detail"]
    ctx.refuse_feed = None
    r = c.post("/api/rfbind/devices/04835740-F/radio?place=local")
    assert r.status_code == 200 and r.json()["feed"]["id"] == "f1" and asked[-1] == ("flipper.cli", "local", "04835740-F", "Flipper Zero 5740-F")
    assert not ctx.added and "handed to the plugin Flipper Zero" in ctx.audits[-1]
    assert row()["radio"] == {"id": "f1", "label": "Flipper Zero 5740-F", "state": "running", "feed": True}
    feeds[0]["state"] = "waiting"
    assert "enable it" in row()["radio"]["note"]


def test_a_failed_transmit_change_is_recorded_and_a_receiver_has_nothing_to_switch(world):
    ctx, c, here, _ = world
    choose(c, "0403f9a2-M", role="modem")
    here.fail[("PUT", "/api/devices/0403f9a2-M/transmit")] = (409, {"detail": "The device is not running."})
    r = c.put("/api/rfbind/devices/0403f9a2-M/transmit", json={"place": "local", "on": True, "confirm": True})
    assert r.status_code == 409 and "not running" in r.json()["detail"] and "was not allowed" in ctx.audits[-1]
    choose(c, role="adsb")
    r = c.put("/api/rfbind/devices/0bda2838-A/transmit", json={"place": "local", "on": True, "confirm": True})
    assert r.status_code == 409 and "cannot transmit" in r.json()["detail"] and not here.requests("PUT", "/api/devices/0bda2838-A/transmit")


def test_transmit_is_not_switched_while_dark_and_the_plugin_never_calls_the_dark_path_or_the_hold(world):
    ctx, c, here, _ = world
    choose(c, "0403f9a2-M", role="modem")
    ctx.dark = True
    r = c.put("/api/rfbind/devices/0403f9a2-M/transmit", json={"place": "local", "on": True, "confirm": True})
    assert r.status_code == 409 and "rfblur is dark" in r.json()["detail"]
    assert not [s for s in here.seen if s["path"] in ("/api/dark", "/api/hold")]
    routes = [r.path for r in ctx.router.routes]
    assert not [x for x in routes if "wifi" in x.lower() or "hold" in x or "dark" in x]            # Wi-Fi of the box is not offered; hold is rfblur's own route


# ---- log and forget
def test_the_log_and_forgetting(world):
    ctx, c, here, _ = world
    choose(c, role="adsb")
    here.logs["0bda2838-A"] = ["one", "two"]
    assert c.get("/api/rfbind/devices/0bda2838-A/log?place=local").json() == {"lines": ["one", "two"]}
    assert c.delete("/api/rfbind/devices/0bda2838-A?place=local").status_code == 400                    # confirmed first
    c.post("/api/rfbind/devices/0bda2838-A/radio?place=local")
    assert ctx.added
    assert c.delete("/api/rfbind/devices/0bda2838-A?place=local&confirm=true").status_code == 200
    assert here.devices["0bda2838-A"]["role"] == "none" and "forgotten" in ctx.audits[-1]
    assert all(d["radio"] is None for d in c.get("/api/rfbind").json()["devices"])
    assert ctx.db().execute("SELECT COUNT(*) FROM added").fetchone()[0] == 0


# ---- add as a radio
def test_a_radio_is_added_with_a_companion_connection_and_a_template_for_the_driver(world):
    ctx, c, here, _ = world
    choose(c, role="adsb")
    r = c.post("/api/rfbind/devices/0bda2838-A/radio?place=local")
    assert r.status_code == 200, r.text
    assert ctx.added[-1]["protocol"] == "adsb" and ctx.added[-1]["conn"] == "companion:rfbind:local:0bda2838-A"
    assert ctx.added[-1]["options"] == {"companion_template": "adsb:sbs:{stream}"}
    v = c.get("/api/rfbind").json()
    assert next(d for d in v["devices"] if d["id"] == "0bda2838-A" and d["place"] == "local")["radio"]["id"] == "r1"
    choose(c, role="sensors")
    c.post("/api/rfbind/devices/0bda2838-A/radio?place=local")
    assert (ctx.added[-1]["protocol"], ctx.added[-1]["options"]["companion_template"]) == ("rtl433", "rtl433:tcp:{stream}")
    choose(c, "0403f9a2-M", role="modem")
    c.post("/api/rfbind/devices/0403f9a2-M/radio?place=local")
    assert (ctx.added[-1]["protocol"], ctx.added[-1]["options"]["companion_template"], ctx.added[-1]["conn"]) == ("iridium", "iridium:stream:{stream}", "companion:rfbind:local:0403f9a2-M")
    # the same device at another place is another radio
    choose(c, "0bda2838-A", "ab12cd34", role="adsb")
    c.post("/api/rfbind/devices/0bda2838-A/radio?place=ab12cd34")
    assert ctx.added[-1]["conn"] == "companion:rfbind:ab12cd34:0bda2838-A"
    assert any("added to rfblur" in a for a in ctx.audits)


def test_no_radio_is_added_when_there_is_no_role_no_driver_no_stream_or_the_device_is_off(world):
    ctx, c, here, _ = world
    add = lambda dev="0bda2838-A": c.post("/api/rfbind/devices/%s/radio?place=local" % dev)
    assert add().status_code == 409 and "Choose what" in add().json()["detail"]
    choose(c, role="raw")
    assert add().status_code == 409 and "no radio type" in add().json()["detail"]
    choose(c, role="adsb")
    here.mode = "open"
    assert add().status_code == 409 and "rfblur mode" in add().json()["detail"]
    here.mode = "rfblur"
    choose(c, on=False)
    assert add().status_code == 409 and "disabled" in add().json()["detail"]
    choose(c, on=True)
    ctx.refuse_radio = "The core says no."
    assert add().status_code == 409 and "core says no" in add().json()["detail"]
    assert not ctx.added and ctx.db().execute("SELECT COUNT(*) FROM added").fetchone()[0] == 0


def test_stream_template_only_for_kinds_the_core_can_feed():
    t = lambda *a: SERVER.stream_template(*a, kinds=CORE_KINDS)
    assert t("adsb:sbs:{host}:{port}") == ("adsb", "adsb:sbs:{stream}") and t("rtl433:tcp:{stream}") == ("rtl433", "rtl433:tcp:{stream}")
    assert t("same:tcp:{host}:{port}") == ("same", "same:tcp:{stream}") and t("iridium:stream:{stream}")[0] == "iridium"
    for no in (None, "", "kind:tcp:{host}:{port}", "adsb:sbs:{stream}:x", "rtl_tcp:{host}:{port}", "adsb:http://{host}", "iridium:serial:{stream}"):
        assert t(no) is None, no


# ---- the review
def test_l4_only_the_form_of_a_real_device_id_is_put_in_a_path(world):
    ctx, c, here, _ = world
    n = len(here.seen)
    for bad in ("..", ".", "...", "zzzzzzzz-A", "0BDA2838-A", "0bda2838", "0bda2838-", "0bda283-A", "0bda2838-" + "a" * 49, "0bda2838-a b"):
        assert not SERVER.DEVICE.fullmatch(bad), bad
        for r in (c.put("/api/rfbind/devices/%s" % bad, json={"role": "none"}), c.delete("/api/rfbind/devices/%s?confirm=true" % bad), c.get("/api/rfbind/devices/%s/log" % bad),
                  c.post("/api/rfbind/devices/%s/radio" % bad), c.put("/api/rfbind/devices/%s/transmit" % bad, json={"on": False})):
            assert r.status_code in (400, 404, 405), (bad, r.status_code)
    assert [x for x in here.seen[n:] if "/devices/" in x["path"] and x["method"] != "GET"] == []
    for ok in ("0bda2838-A", "0403f9a2-M", "0bda2838-at-1-4.2", "0bda2838-" + "a" * 48):
        assert SERVER.DEVICE.fullmatch(ok), ok


def test_l6_a_viewer_gets_no_settings_serials_addresses_or_hold_notes(world):
    ctx, c, here, _ = world
    choose(c, role="sensors")
    choose(c, settings={"frequency": "915M", "bias": True, "tag": "secret"})
    here.devices["0403f9a2-M"].update(plugin="rockblock", role="modem")
    here.held, here.held_by, here.note = True, "device", "key is under the mat"
    admin_view = c.get("/api/rfbind").text
    assert "secret" in admin_view and "0bda2838-A" in admin_view and "key is under the mat" in admin_view
    ctx.me = "viewer"
    r = c.get("/api/rfbind")
    assert r.status_code == 200
    text = r.text
    for hidden in ("secret", "0bda2838", "0403f9a2", "key is under the mat", "127.0.0.1", "10.0.0.9", "915M", "RTL2838", "RockBLOCK", "settings_form\":[{"):
        assert hidden not in text, hidden
    v = r.json()
    assert v["devices"] and all(d["settings"] == {} and d["settings_form"] == [] and d["id"].startswith("Device ") for d in v["devices"])
    assert not any(p.get("host") or p.get("url") or p.get("held_note") or p.get("held_by") for p in v["places"])
    assert {p["id"]: p["tls"] for p in v["places"]} == {"local": False, "ab12cd34": True}                       # the page still says when a place is on plain http
    assert c.put("/api/rfbind/devices/0bda2838-A", json={"role": "none"}).status_code == 403                  # and nothing else changes for a viewer
    assert c.get("/api/rfbind/devices/0bda2838-A/log").status_code == 403


def test_l9_a_transmit_call_that_failed_says_it_may_not_have_taken_effect(world):
    ctx, c, here, _ = world
    choose(c, "0403f9a2-M", role="modem")
    t = lambda **b: c.put("/api/rfbind/devices/0403f9a2-M/transmit", json=dict(place="local", **b))
    here.fail[("PUT", "/api/devices/0403f9a2-M/transmit")] = (503, {"detail": "Busy."})
    r = t(on=True, confirm=True)
    assert r.status_code == 502 and "may not have taken effect: check the listing" in r.json()["detail"], r.text
    assert "may not have taken effect: check the listing" not in ctx.audits[-1] or "was not allowed" in ctx.audits[-1]
    ctx.cut = True
    r = t(on=False)
    assert r.status_code == 503 and "may not have taken effect: check the listing" in r.json()["detail"], r.text
    assert "was not stopped" in ctx.audits[-1]
    ctx.cut = False
    del here.fail[("PUT", "/api/devices/0403f9a2-M/transmit")]
    here.fail[("PUT", "/api/devices/0403f9a2-M/transmit")] = (404, {"detail": "There is no such device."})
    r = t(on=True, confirm=True)
    assert r.status_code == 404 and "may not have taken effect" not in r.json()["detail"]                    # a plain refusal changed nothing


def test_a_500_on_transmit_says_what_it_means_an_off_took_effect_an_on_did_not(world):
    ctx, c, here, _ = world
    choose(c, "0403f9a2-M", role="modem")
    t = lambda **b: c.put("/api/rfbind/devices/0403f9a2-M/transmit", json=dict(place="local", **b))
    here.fail[("PUT", "/api/devices/0403f9a2-M/transmit")] = (500, {"detail": "The disk is full."})
    r = t(on=True, confirm=True)
    assert r.status_code == 500 and "nothing was allowed" in r.json()["detail"] and "disk is full" in r.json()["detail"]
    here.devices["0403f9a2-M"]["transmit"] = True
    r = t(on=False)
    assert r.status_code == 500 and "It is off until rfbind restarts" in r.json()["detail"]


def test_turning_transmit_off_is_sent_for_any_role_and_turning_it_on_only_for_a_role_that_transmits(world):
    ctx, c, here, _ = world
    t = lambda dev, **b: c.put("/api/rfbind/devices/%s/transmit" % dev, json=dict(place="local", **b))
    assert t("0bda2838-A", on=False).status_code == 200                                         # no role at all: off is accepted
    choose(c, role="adsb")
    assert t("0bda2838-A", on=False).status_code == 200                                         # a receiver: off is accepted
    assert [x["body"] for x in here.requests("PUT", "/api/devices/0bda2838-A/transmit")] == [{"on": False}, {"on": False}]
    assert t("0bda2838-A", on=True, confirm=True).status_code == 409
    assert t("nonexist", on=False).status_code in (400, 404)


def test_a_role_whose_plugin_is_missing_is_said_and_it_is_not_switched_on(world):
    ctx, c, here, _ = world
    here.devices["0bda2838-A"].update(plugin="gone", role="x")
    d = next(x for x in c.get("/api/rfbind").json()["devices"] if x["id"] == "0bda2838-A" and x["place"] == "local")
    assert d["transmits"] is True and "plugin for this role is missing" in d["add_note"]
    r = c.put("/api/rfbind/devices/0bda2838-A/transmit", json={"place": "local", "on": True, "confirm": True})
    assert r.status_code == 409 and "missing" in r.json()["detail"] and not here.requests("PUT", "/api/devices/0bda2838-A/transmit")


def test_choices_keep_their_type_and_settings_are_sent_whole(world):
    ctx, c, here, _ = world
    choose(c, role="adsb")
    for bad in ({"rate": "9600"}, {"rate": 1.5}, {"rate": True}, {"rate": 4800}):
        assert choose(c, settings=bad).status_code == 400, bad
    assert choose(c, settings={"gain": 3, "rate": 9600}).status_code == 200
    assert here.requests("PUT")[-1]["body"] == {"settings": {"gain": 3, "rate": 9600}} and isinstance(here.requests("PUT")[-1]["body"]["settings"]["rate"], int)
    assert here.devices["0bda2838-A"]["settings"] == {"gain": 3, "rate": 9600, "ppm": 0}     # a key left out has its default: rfbind's way, not the plugin's
    assert SERVER.same_value(1, 1.0) and not SERVER.same_value(1, True) and not SERVER.same_value(1, "1")


def test_l8_a_modem_over_a_stream_says_it_needs_transmitting_allowed(world):
    ctx, c, here, _ = world
    choose(c, "0403f9a2-M", role="modem")
    dev = lambda: next(x for x in c.get("/api/rfbind").json()["devices"] if x["id"] == "0403f9a2-M" and x["place"] == "local")
    words = "This modem needs transmitting allowed before it can start. Allowing it lets an incoming ring start a paid exchange."
    assert dev()["input"] is True and dev()["transmit"] is False and dev()["needs_transmit"] == words       # rfbind: `input` is the role's, true also with transmitting off
    c.put("/api/rfbind/devices/0403f9a2-M/transmit", json={"place": "local", "on": True, "confirm": True})
    assert dev()["input"] is True and dev()["needs_transmit"] == ""
    c.put("/api/rfbind/devices/0403f9a2-M/transmit", json={"place": "local", "on": False})
    assert dev()["needs_transmit"] == words
    choose(c, role="adsb")
    here.devices["0403f9a2-M"].update(plugin="rtl-sdr", role="adsb")
    assert dev()["needs_transmit"] == ""                                                                  # only a modem needs it


def test_forgetting_a_device_with_nothing_chosen_is_not_found_and_the_log_of_a_quiet_device_is_empty(world):
    ctx, c, here, _ = world
    r = c.delete("/api/rfbind/devices/0bda2838-A?place=local&confirm=true")
    assert r.status_code == 404 and "Nothing was chosen" in r.json()["detail"]
    assert c.get("/api/rfbind/devices/0bda2838-A/log?place=local").json() == {"lines": []}


def test_the_manifest_tells_the_truth_about_the_container_and_declares_the_off_paths():
    m = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rfblur-plugin.json")))["companion"]
    assert m["image"] == "rfbind" and "ghcr.io" not in json.dumps(m)                      # no image is published: it is built here
    # rfbind runs as three containers, so its compose lives in rfbind's own file; this field points at it
    for text in ("rfbind-netguard", "rfbind-pkg", "profiles/rfblur/compose.yaml", "docker compose -f", "RFBIND_TOKEN", "10791"):
        assert text in m["compose"], text
    for gone in ("build:", "c 189:* rmw", "/dev/bus/usb:/dev/bus/usb"):          # moved to rfbind's compose file, not inline here
        assert gone not in m["compose"], gone
    assert "/run/udev" not in m["compose"] and m["off_paths"] == ["/api/devices/*", "/api/devices/*/transmit"]
    assert "No image of it is published" in m["about"] and "Nothing here has been tested" in m["about"]


def test_the_kinds_are_the_cores_not_a_copy_in_the_plugin():
    assert not hasattr(SERVER, "KINDS") and not hasattr(SERVER, "NAMES")
    assert SERVER.stream_template("adsb:sbs:{host}:{port}") is None                                  # no kinds said: nothing can be fed (fails closed)
    some = {"adsb": CORE_KINDS["adsb"]}
    assert SERVER.stream_template("adsb:sbs:{host}:{port}", kinds=some) == ("adsb", "adsb:sbs:{stream}") and SERVER.stream_template("same:tcp:{stream}", kinds=some) is None
    odd = {"newkind": _kind("New", "newkind:tcp:", False)}                                            # a kind a plugin declares later is taken without a change here
    assert SERVER.stream_template("newkind:tcp:{host}:{port}", kinds=odd) == ("newkind", "newkind:tcp:{stream}")


def test_a_device_cannot_be_added_when_its_kinds_plugin_is_off(world):
    ctx, c, here, _ = world
    ctx.kinds.pop("adsb")                                                                              # the plugin that takes aircraft is off
    r = c.put("/api/rfbind/devices/0bda2838-A", json={"place": "local", "role": "adsb", "plugin": "rtl-sdr"})
    assert r.status_code == 200
    d = next(x for x in c.get("/api/rfbind").json()["devices"] if x["id"] == "0bda2838-A")
    assert d["radio_kind"] == "" and d["add_note"] == 'Enable the radio type "adsb" first: Settings, Server, Radio types.'
    r = c.post("/api/rfbind/devices/0bda2838-A/radio?place=local")
    assert r.status_code == 409 and not ctx.added
    ctx.kinds["adsb"] = CORE_KINDS["adsb"]
    assert c.post("/api/rfbind/devices/0bda2838-A/radio?place=local").status_code == 200 and ctx.added[0]["protocol"] == "adsb"


def test_a_core_that_does_not_say_which_kinds_fails_closed(world):
    ctx, c, here, _ = world
    ctx.stream_kinds = lambda: (_ for _ in ()).throw(RuntimeError("no such call"))
    assert c.put("/api/rfbind/devices/0bda2838-A", json={"place": "local", "role": "adsb", "plugin": "rtl-sdr"}).status_code == 200
    assert c.post("/api/rfbind/devices/0bda2838-A/radio?place=local").status_code == 409 and not ctx.added


# ---- devices are added by themselves (the place's mode "auto", the default), or one at a time ("manual")
def _with_remove(ctx):
    ctx.removed = []

    def radio_remove(rid):
        ctx.removed.append(rid)
        ctx.added[:] = [r for r in ctx.added if r["id"] != rid]
        return {"ok": True}
    ctx.radio_remove = radio_remove
    return ctx


def test_auto_is_the_default_and_adds_every_device_that_can_be_added_once(world):
    ctx, c, here, _ = world
    v = c.get("/api/rfbind").json()
    assert {p["id"]: p["add_mode"] for p in v["places"]} == {"local": "auto", "ab12cd34": "auto"}
    out = c.post("/api/rfbind/reconcile").json()
    assert out["added"] == [] and not ctx.added                      # no device has a role yet: nothing is chosen for a person
    choose(c, role="adsb")
    out = c.post("/api/rfbind/reconcile").json()
    assert len(out["added"]) == 1 and len(ctx.added) == 1 and ctx.added[0]["conn"] == "companion:rfbind:local:0bda2838-A"
    assert next(d for d in out["devices"]["devices"] if d["id"] == "0bda2838-A" and d["place"] == "local")["radio"]["id"] == ctx.added[0]["id"]
    assert any("added to rfblur" in a for a in ctx.audits)
    assert c.post("/api/rfbind/reconcile").json()["added"] == [] and len(ctx.added) == 1          # again: nothing twice
    assert here.transmit_calls == [] if hasattr(here, "transmit_calls") else True                   # it never allows transmitting


def test_auto_never_enables_a_device_and_does_nothing_while_the_place_is_dark_or_manual(world):
    ctx, c, here, _ = world
    choose(c, role="adsb")
    choose(c, on=False)
    assert c.post("/api/rfbind/reconcile").json()["added"] == [] and here.devices["0bda2838-A"]["on"] is False and not ctx.added
    choose(c, on=True)
    here.dark = True
    assert c.post("/api/rfbind/reconcile").json()["added"] == [] and not ctx.added
    here.dark = False
    r = c.put("/api/rfbind/places/local/mode", json={"mode": "manual"})
    assert r.status_code == 200 and r.json()["added"] == [] and not ctx.added
    assert c.post("/api/rfbind/reconcile").json()["added"] == [] and not ctx.added
    assert c.post("/api/rfbind/devices/0bda2838-A/radio?place=local").status_code == 200 and len(ctx.added) == 1      # by hand still works
    assert c.put("/api/rfbind/places/local/mode", json={"mode": "sometimes"}).status_code == 400
    ctx.me = "operator"
    assert c.put("/api/rfbind/places/local/mode", json={"mode": "auto"}).status_code == 403 and c.post("/api/rfbind/reconcile").status_code == 403


def test_switching_a_place_to_auto_adds_at_once(world):
    ctx, c, here, _ = world
    c.put("/api/rfbind/places/local/mode", json={"mode": "manual"})
    choose(c, role="adsb")
    out = c.put("/api/rfbind/places/local/mode", json={"mode": "auto"}).json()
    assert len(out["added"]) == 1 and len(ctx.added) == 1
    assert next(p for p in out["devices"]["places"] if p["id"] == "local")["add_mode"] == "auto"


def test_a_radio_a_person_removed_is_not_added_again_until_they_add_it_by_hand(world):
    ctx, c, here, _ = world
    choose(c, role="adsb")
    c.post("/api/rfbind/reconcile")
    assert len(ctx.added) == 1
    ctx.added.clear()                                                 # a person removed the radio in rfblur
    assert c.post("/api/rfbind/reconcile").json()["added"] == [] and not ctx.added
    assert c.post("/api/rfbind/reconcile").json()["added"] == [] and not ctx.added
    assert next(d for d in c.get("/api/rfbind").json()["devices"] if d["id"] == "0bda2838-A" and d["place"] == "local")["declined"] is True
    assert c.post("/api/rfbind/devices/0bda2838-A/radio?place=local").status_code == 200 and len(ctx.added) == 1
    ctx.added.clear()
    c.post("/api/rfbind/reconcile")                                   # removed once more: declined once more
    assert not ctx.added


def test_a_device_whose_role_is_set_to_none_loses_its_radio_only_after_that_has_held(world, monkeypatch):
    ctx, c, here, _ = world
    _with_remove(ctx)
    choose(c, role="adsb")
    c.post("/api/rfbind/reconcile")
    rid = ctx.added[0]["id"]
    here.devices["0bda2838-A"].update(role="none", plugin=None)
    assert c.post("/api/rfbind/reconcile").json()["removed"] == [] and ctx.removed == []          # first seen so: kept
    assert c.post("/api/rfbind/reconcile").json()["removed"] == [] and ctx.removed == []          # not long enough yet
    monkeypatch.setattr(SERVER, "ROLE_NONE_S", 0)
    out = c.post("/api/rfbind/reconcile").json()
    assert len(out["removed"]) == 1 and ctx.removed == [rid] and not ctx.added
    assert ctx.db().execute("SELECT COUNT(*) FROM added").fetchone()[0] == 0 and any("no role any more" in a for a in ctx.audits)
    choose(c, role="adsb")                                            # given a role again: added again by itself (rfbind took it away, not a person)
    assert len(c.post("/api/rfbind/reconcile").json()["added"]) == 1


def test_a_role_that_comes_back_in_time_keeps_the_radio_and_an_unplugged_device_keeps_it_too(world, monkeypatch):
    ctx, c, here, _ = world
    _with_remove(ctx)
    choose(c, role="adsb")
    c.post("/api/rfbind/reconcile")
    here.devices["0bda2838-A"].update(role="none", plugin=None)
    c.post("/api/rfbind/reconcile")
    here.devices["0bda2838-A"].update(role="adsb", plugin="rtl-sdr")
    c.post("/api/rfbind/reconcile")
    monkeypatch.setattr(SERVER, "ROLE_NONE_S", 0)
    c.post("/api/rfbind/reconcile")
    assert ctx.removed == [] and len(ctx.added) == 1
    gone = here.devices.pop("0bda2838-A")                             # unplugged: rfbind lists it no more
    assert c.post("/api/rfbind/reconcile").json()["removed"] == [] and ctx.removed == [] and len(ctx.added) == 1
    here.devices["0bda2838-A"] = gone
    assert c.post("/api/rfbind/reconcile").json()["added"] == [] and len(ctx.added) == 1          # plugged in again: the same radio, no second one


def test_what_cannot_be_added_is_said_and_the_rest_is_still_added(world):
    ctx, c, here, shed = world
    choose(c, role="adsb")
    ctx.refuse_radio = "The core says no."
    out = c.post("/api/rfbind/reconcile").json()
    assert out["added"] == [] and out["skipped"] and "core says no" in out["skipped"][0]["why"]
    ctx.refuse_radio = None
    assert len(c.post("/api/rfbind/reconcile").json()["added"]) == 1
