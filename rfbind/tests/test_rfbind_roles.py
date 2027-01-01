"""rfbind 0.3.0 roles: a device may fit several plugins and role ids repeat across plugins, so the plugin is chosen and always sent with the role;
each plugin and role maps to one radio type and stream form (rfbind's own text where it gives one); the roles rfblur has no radio type for say so
plainly; the rig's model list is a long one. The stand-in rfbind has the roles of the other plugins as well (extra=True)."""
import os, sqlite3, sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fake_rfbind as F                       # noqa: E402
from test_rfbind import Ctx, SERVER, CORE_KINDS           # noqa: E402

AIOC, RTL, SER = "12097388-V", "0bda2838-A", "04036001-R"


@pytest.fixture
def box():
    here = F.Fake(token="tok", extra=True)
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    ctx = Ctx(db, {"local": {"name": "This box", "server": here}})
    SERVER.setup(ctx)
    app = FastAPI()
    app.include_router(ctx.router)
    yield ctx, TestClient(app), here
    here.stop()


def put(c, dev, **body):
    return c.put("/api/rfbind/devices/" + dev, json=dict(place="local", **body))


def dev_of(c, dev):
    return next(d for d in c.get("/api/rfbind").json()["devices"] if d["id"] == dev)


def sent(here, dev):
    return [s["body"] for s in here.requests("PUT", "/api/devices/" + dev)]


# ---- which plugins a device may be
def test_a_devices_plugins_come_from_fits_with_sure_first_and_each_with_its_roles(box):
    ctx, c, here = box
    d = dev_of(c, RTL)
    assert [(o["plugin"], o["fit"]) for o in d["options"]] == [("rtl-sdr", "sure"), ("hackrf", "maybe"), ("serial-radio", "maybe")]      # sure first, then by name
    assert [r["id"] for r in d["options"][0]["roles"]] == ["adsb", "sensors", "raw", "packet", "ships", "weather_alerts"]
    assert d["options"][1]["plugin_name"] == "HackRF"
    d = dev_of(c, AIOC)
    assert [(o["plugin"], o["fit"]) for o in d["options"]] == [("sound-radio", "sure"), ("serial-radio", "maybe")]
    assert [(o["plugin"], o["fit"]) for o in dev_of(c, "0403f9a2-M")["options"]] == [("rockblock", "sure")]
    here.devices[RTL]["fits"] = {"zzz": "sure", "hackrf": "sure", "rtl-sdr": "maybe"}                       # a plugin the place does not have is not offered
    assert [o["plugin"] for o in dev_of(c, RTL)["options"]] == ["hackrf", "rtl-sdr"]


def test_the_plugin_a_device_has_now_is_offered_even_when_fits_no_longer_says_so(box):
    ctx, c, here = box
    assert put(c, RTL, plugin="rtl-sdr", role="adsb").status_code == 200
    here.devices[RTL]["fits"] = {"hackrf": "sure"}
    assert [(o["plugin"], o["fit"]) for o in dev_of(c, RTL)["options"]] == [("hackrf", "sure"), ("rtl-sdr", "current")]


# ---- the plugin always goes with the role
def test_a_role_is_sent_with_its_plugin_and_never_alone(box):
    ctx, c, here = box
    r = put(c, RTL, role="sensors")                                       # several plugins offer sensors for this device: no guessing
    assert r.status_code == 400 and "plugin" in r.json()["detail"] and sent(here, RTL) == []
    r = put(c, "0403f9a2-M", role="modem")                                # one plugin offers it, but the page says which all the same
    assert r.status_code == 400 and sent(here, "0403f9a2-M") == []
    assert put(c, "0403f9a2-M", plugin="rockblock", role="modem").status_code == 200
    assert sent(here, "0403f9a2-M") == [{"plugin": "rockblock", "role": "modem"}]
    assert put(c, RTL, plugin="hackrf", role="sensors").status_code == 200
    assert sent(here, RTL) == [{"plugin": "hackrf", "role": "sensors"}] and dev_of(c, RTL)["plugin"] == "hackrf"
    assert put(c, RTL, plugin="rtl-sdr", role="sensors").status_code == 200                  # the same role id of another plugin
    assert sent(here, RTL)[-1] == {"plugin": "rtl-sdr", "role": "sensors"} and dev_of(c, RTL)["role_name"] == "Wireless sensors"
    assert put(c, RTL, role="none").status_code == 200 and sent(here, RTL)[-1] == {"role": "none"}              # forgetting a role needs no plugin


def test_a_plugin_that_does_not_fit_or_has_no_such_role_is_refused_before_rfbind_is_asked(box):
    ctx, c, here = box
    for body in ({"plugin": "sound-radio", "role": "voice"}, {"plugin": "rtl-sdr", "role": "voice"}, {"plugin": "nosuch", "role": "adsb"}, {"plugin": "rtl-sdr"}):
        r = put(c, RTL, **body)
        assert r.status_code == 400, body
    assert sent(here, RTL) == []
    assert put(c, RTL, plugin="rtl-sdr", role=3).status_code == 400 and put(c, RTL, plugin=["rtl-sdr"], role="adsb").status_code == 400


def test_settings_follow_the_plugin_and_role_the_device_has_and_not_another_plugins_role_of_the_same_id(box):
    ctx, c, here = box
    put(c, RTL, plugin="hackrf", role="sensors")
    assert put(c, RTL, settings={"frequency": "915M"}).status_code == 200                                      # hackrf's sensors (both declare it)
    r = put(c, RTL, settings={"bias": True})                                                                    # a bias tee is rtl-sdr's, not hackrf's
    assert r.status_code == 400 and "no setting named bias" in r.json()["detail"]
    put(c, RTL, plugin="rtl-sdr", role="sensors")
    assert put(c, RTL, settings={"bias": True}).status_code == 200


# ---- the radio type and stream form of each role
@pytest.mark.parametrize("dev,plugin,role,kind,template", [
    (RTL, "rtl-sdr", "adsb", "adsb", "adsb:sbs:{stream}"), (RTL, "rtl-sdr", "sensors", "rtl433", "rtl433:tcp:{stream}"), (RTL, "rtl-sdr", "weather_alerts", "same", "same:tcp:{stream}"),
    (RTL, "rtl-sdr", "packet", "aprs", "aprs:kiss:{stream}"), (RTL, "rtl-sdr", "ships", "ais", "ais:tcp:{stream}"), (RTL, "hackrf", "sensors", "rtl433", "rtl433:tcp:{stream}"),
    (RTL, "serial-radio", "kiss", "aprs", "aprs:kiss:{stream}"), (RTL, "serial-radio", "ships", "ais", "ais:tcp:{stream}"),
    (AIOC, "sound-radio", "packet", "aprs", "aprs:kiss:{stream}"), (AIOC, "sound-radio", "voice", "analog", "analog:stream:{stream}"),
    ("0403f9a2-M", "rockblock", "modem", "iridium", "iridium:stream:{stream}")])
def test_each_role_is_added_as_the_radio_type_and_stream_form_the_core_takes(box, dev, plugin, role, kind, template):
    ctx, c, here = box
    assert put(c, dev, plugin=plugin, role=role).status_code == 200
    d = dev_of(c, dev)
    assert d["radio_kind"] == kind and d["add_note"] == ""
    r = c.post("/api/rfbind/devices/%s/radio?place=local" % dev)
    assert r.status_code == 200, r.text
    assert (ctx.added[-1]["protocol"], ctx.added[-1]["conn"], ctx.added[-1]["options"]) == (kind, "companion:rfbind:local:" + dev, dict({"companion_template": template}, **({"device_longest_s": 60} if role == "voice" else {})))


@pytest.mark.parametrize("dev,plugin,role", [(SER, "rig-control", "control"), (SER, "serial-radio", "gps"), (SER, "serial-radio", "programming"), (SER, "serial-radio", "serial"),
                                             (SER, "serial-radio", "digital_voice"), (RTL, "rtl-sdr", "raw")])
def test_a_role_with_no_radio_type_here_says_so_plainly_and_is_not_an_error(box, dev, plugin, role):
    ctx, c, here = box
    assert put(c, dev, plugin=plugin, role=role).status_code == 200
    d = dev_of(c, dev)
    assert d["radio_kind"] == "" and d["add_note"] == "rfblur has no radio type that takes this device's data yet." and d["role_name"]
    assert d["state"] != "error" and not d["note"]
    r = c.post("/api/rfbind/devices/%s/radio?place=local" % dev)
    assert r.status_code == 409 and r.json()["detail"] == d["add_note"] and ctx.added == []
    assert c.put("/api/rfbind/devices/" + dev, json={"place": "local", "on": False}).status_code == 200            # on and off still work, with a role


def test_an_unknown_connection_text_is_not_guessed_into_a_radio_type(box):
    ctx, c, here = box
    for text in ("kind:tcp:{host}:{port}", "aprs:is:{host}:{port}", "ais:udp:{host}:{port}", "aprs:kiss:{host}:{port}:9", "analog:plughw:{host}:{port}", "http://{host}:{port}"):
        assert SERVER.stream_template(text, "x", "y", CORE_KINDS) is None, text
    assert SERVER.stream_template("aprs:kiss:{host}:{port}", "x", "y", CORE_KINDS) == ("aprs", "aprs:kiss:{stream}")
    assert SERVER.stream_template("", "sound-radio", "voice", CORE_KINDS) == ("analog", "analog:stream:{stream}")
    assert SERVER.stream_template("", "sound-radio", "packet", CORE_KINDS) is None and SERVER.stream_template("", "other", "voice", CORE_KINDS) is None


# ---- the rig's model list
def test_the_rigs_long_model_list_is_kept_whole_and_checked(box):
    ctx, c, here = box
    put(c, SER, plugin="rig-control", role="control")
    d = dev_of(c, SER)
    model = next(s for s in d["settings_form"] if s["key"] == "model")
    assert model["kind"] == "choice" and len(model["choices"]) > 250
    assert put(c, SER, settings={"model": 1100, "baud": 9600}).status_code == 200 and sent(here, SER)[-1] == {"settings": {"model": 1100, "baud": 9600}}
    for bad in (1, "1100", 1100.5, True, None):
        assert put(c, SER, settings={"model": bad}).status_code == 400, bad


# ---- the existing rules hold with the new roles
def test_the_rules_that_were_already_there_hold(box):
    ctx, c, here = box
    r = c.put("/api/rfbind/devices/" + AIOC, json={"place": "local", "on": True})
    assert r.status_code == 409 and r.json()["detail"] == "Give it a role first." and sent(here, AIOC) == []
    put(c, AIOC, plugin="sound-radio", role="voice")
    assert put(c, AIOC, receive_in_dark=True).status_code == 400                                           # it can transmit
    put(c, RTL, plugin="rtl-sdr", role="sensors")
    assert put(c, RTL, receive_in_dark=True).status_code == 200                                            # a receiving role whose kind is kept in dark
    put(c, RTL, plugin="rtl-sdr", role="packet")
    assert put(c, RTL, receive_in_dark=True).status_code == 400                                            # packet feeds aprs, a floor kind not kept in dark
    r = c.put("/api/rfbind/devices/%s/transmit" % AIOC, json={"place": "local", "on": True})
    assert r.status_code == 400 and "Confirm" in r.json()["detail"]
    assert not any("wifi" in str(k).lower() for d in c.get("/api/rfbind").json()["devices"] for k in d)
    d = dev_of(c, AIOC)
    assert d["transmits"] is True and d["input"] is True and d["radio_kind"] == "analog"


def test_role_none_is_sent_without_a_plugin_even_when_the_page_sends_one(box):
    ctx, c, here = box
    put(c, RTL, plugin="rtl-sdr", role="adsb")
    assert put(c, RTL, plugin="rtl-sdr", role="none").status_code == 200
    assert sent(here, RTL)[-1] == {"role": "none"}


def test_the_longest_transmission_of_a_voice_device_goes_to_the_radio_when_it_is_added(box):
    ctx, c, here = box
    assert put(c, AIOC, plugin="sound-radio", role="voice").status_code == 200
    assert put(c, AIOC, settings={"longest": 25}).status_code == 200
    assert c.post("/api/rfbind/devices/%s/radio?place=local" % AIOC).status_code == 200
    assert ctx.added[-1]["options"] == {"companion_template": "analog:stream:{stream}", "device_longest_s": 25}


def test_a_voice_device_whose_longest_was_never_set_gives_the_roles_own_default_and_other_roles_give_none(box):
    ctx, c, here = box
    put(c, AIOC, plugin="sound-radio", role="voice")
    c.post("/api/rfbind/devices/%s/radio?place=local" % AIOC)
    assert ctx.added[-1]["options"]["device_longest_s"] == 60
    put(c, RTL, plugin="rtl-sdr", role="adsb")
    c.post("/api/rfbind/devices/%s/radio?place=local" % RTL)
    assert "device_longest_s" not in ctx.added[-1]["options"]
