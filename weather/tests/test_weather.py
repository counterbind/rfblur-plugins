"""The Weather plugin: settings without asking the internet, the hourly forecast (the place rounded to about 1 km),
its map layers listed under its name and drawn through rfblur's layer routes, and its old settings taken over.
(moved from rfblur's own tests with the plugin)"""
import json as J, os, sys, time

import pytest
from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config

H = {"Authorization": "Bearer tok"}
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 40


def start(path):
    with TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok"))) as c0:
        assert c0.put("/api/plugins/v2/weather", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    return c, sys.modules["rfblur_plugin_weather.weather"]


@pytest.fixture
def client(tmp_path):
    c, W = start(tmp_path)
    c.W, c.asked = W, []
    yield c
    c.__exit__(None, None, None)


def test_settings_without_asking_the_internet(client):
    assert client.put("/api/weather", json={"areas": ["Montana"]}, headers=H).status_code == 400
    assert client.put("/api/weather", json={"radar": "nosuch"}, headers=H).status_code == 400
    assert client.put("/api/weather", json={"radar": "rainviewer", "areas": []}, headers=H).json() == {"radar": "rainviewer", "forecast": "open-meteo", "areas": []}
    w = client.get("/api/weather", headers=H).json()                    # no area chosen: nothing is asked
    assert w["alerts"] == [] and w["problems"] == [] and w["conf"]["radar"] == "rainviewer" and set(w["radars"]) == {"iem", "rainviewer"}
    assert client.get("/api/layers/weather.radar/30/0/0", headers=H).status_code == 404


def test_hourly_forecast_for_a_point(client, monkeypatch):
    def get(url, timeout=20):
        client.asked.append(url)
        n = 30
        return J.dumps({"timezone": "Europe/Zurich", "hourly": {"time": ["2026-01-01T%02d:00" % (h % 24) for h in range(n)], "temperature_2m": [h * 1.0 for h in range(n)], "apparent_temperature": [None] * n,
                        "relative_humidity_2m": [50] * n, "precipitation": [0.2] * n, "precipitation_probability": [40] * n, "wind_speed_10m": [3.0] * n, "wind_gusts_10m": [6.0] * n,
                        "wind_direction_10m": [270] * n, "weather_code": [61] * n}}).encode()
    monkeypatch.setattr(client.W, "_get", get)
    out = client.get("/api/weather/hourly?lat=47.12345&lon=8.98765", headers=H).json()
    assert len(out["hours"]) == 24 and out["hours"][3] == {"time": "2026-01-01T03:00", "temp_c": 3.0, "feels_c": None, "chance": 40, "precip_mm": 0.2, "wind_ms": 3.0, "gust_ms": 6.0, "from": 270, "sky": "Light rain", "humidity": 50}
    assert "latitude=47.12&longitude=8.99" in client.asked[0] and "forecast_hours=24" in client.asked[0] and out["source"] == "Open-Meteo"
    client.get("/api/weather/hourly?lat=47.121&lon=8.991", headers=H)
    assert len(client.asked) == 1                                       # the same square within 15 minutes is not asked again
    assert client.get("/api/weather/hourly?lat=97&lon=8", headers=H).status_code == 502


def test_layers_come_with_the_plugin(client, monkeypatch):
    rows = [l for l in client.get("/api/layers", headers=H).json()["layers"] if l.get("group") == "Weather"]
    assert [l["id"] for l in rows] == ["weather.clouds", "weather.fire", "weather.fronts", "weather.precip", "weather.radar", "weather.temp", "weather.warnings", "weather.wind"]
    assert {l["id"]: l["type"] for l in rows}["weather.wind"] == "live" and {l["id"]: l["type"] for l in rows}["weather.fire"] == "geojson"
    monkeypatch.setattr(client.W, "_get", lambda url, timeout=20: client.asked.append(url) or PNG)
    assert client.get("/api/layers/weather.temp/3/1/2", headers=H).content == PNG and "NDFD_temp" in client.asked[-1] and "bbox=-15028131" in client.asked[-1]
    n = len(client.asked)
    assert client.get("/api/layers/weather.temp/3/1/2", headers=H).content == PNG and len(client.asked) == n        # kept for the layer's refresh time
    wind = {"type": "FeatureCollection", "features": []}
    monkeypatch.setattr(client.W.Weather, "wind", lambda self, b: _done(wind))
    assert client.get("/api/layers/weather.wind/shapes?w=7&s=46&e=9&n=48", headers=H).json() == wind
    client.put("/api/plugins/v2/weather", json={"enabled": False}, headers=H)
    assert not [l for l in client.get("/api/layers", headers=H).json()["layers"] if l.get("group") == "Weather"]
    assert client.get("/api/layers/weather.temp/3/1/2", headers=H).status_code == 404


async def _done(v):
    return v


def test_takes_over_the_old_settings(tmp_path):
    from rfblur.core.store import Store
    st = Store(os.path.join(str(tmp_path), "rfblur.db"))
    st.set_pref("weather", {"radar": "rainviewer", "forecast": "nws", "areas": ["KS"]})
    c, W = start(tmp_path)
    try:
        assert c.app.state.phost.ctxs["weather"].weather.conf() == {"radar": "rainviewer", "forecast": "nws", "areas": ["KS"]}
    finally:
        c.__exit__(None, None, None)


def test_rain_soon_at_a_point(client, monkeypatch):
    now = int(time.time()) // 900 * 900
    stamps = [time.strftime("%Y-%m-%dT%H:%M", time.gmtime(now + i * 900)) for i in range(12)]

    def get(url, timeout=20):
        client.asked.append(url)
        return J.dumps({"minutely_15": {"time": stamps, "precipitation": [0, 0, 0.05, 0.4, 1.2] + [0.3] * 7}}).encode()
    monkeypatch.setattr(client.W, "_get", get)
    out = client.get("/api/weather/soon?lat=44.2614&lon=-72.5763", headers=H).json()
    assert "latitude=44.25&longitude=-72.6" in client.asked[0] and "minutely_15=precipitation" in client.asked[0]
    assert not out["wet_now"] and out["starts"] == now + 3 * 900 and out["most_mm"] == 1.2
    client.get("/api/weather/soon?lat=44.26&lon=-72.58", headers=H)
    assert len(client.asked) == 1                                       # the same 5 km square within 10 minutes is not asked again
    client.post("/api/dark", json={"on": True}, headers=H)
    assert client.get("/api/weather/soon?lat=10&lon=10", headers=H).status_code == 409


def test_sunshine_for_other_plugins(client, monkeypatch):
    def get(url, timeout=20):
        client.asked.append(url)
        return J.dumps({"timezone": "America/New_York", "daily": {"time": ["2026-12-%02d" % d for d in range(8, 13)], "shortwave_radiation_sum": [5.1, 2.0, 6.3, 1.1, 4.4],
                                                                 "sunrise": ["x"] * 5, "sunset": ["y"] * 5}}).encode()
    monkeypatch.setattr(client.W, "_get", get)
    out = client.W.CTX.weather.solar(44.26, -72.58)
    assert [d["mj_m2"] for d in out["days"]] == [5.1, 2.0, 6.3, 1.1, 4.4] and "past_days=3&forecast_days=2" in client.asked[0] and "latitude=44.3" in client.asked[0]
    client.post("/api/dark", json={"on": True}, headers=H)
    with pytest.raises(client.W.WeatherError):
        client.W.CTX.weather.solar(10, 10)


def test_wind_for_a_view_wider_than_the_world(client, monkeypatch):
    def get(url, timeout=20):
        client.asked.append(url)
        n = len(url.split("latitude=")[1].split("&")[0].split(","))
        return J.dumps([{"current": {"wind_speed_10m": 5.0, "wind_direction_10m": 270}}] * n).encode()
    monkeypatch.setattr(client.W, "_get", get)
    import asyncio
    out = asyncio.run(client.W.CTX.weather.wind([-200, -80, 200, 80]))     # zoomed out to the whole world
    assert out["type"] == "FeatureCollection" and 0 < len(out["features"]) <= 150
    lons = [float(x) for x in client.asked[0].split("longitude=")[1].split("&")[0].split(",")]
    assert min(lons) >= -180 and max(lons) <= 180


def test_ended_warnings_are_not_kept_when_a_refresh_fails(client, monkeypatch):
    w = client.W.CTX.weather
    w.set_conf({"areas": ["VT"]})
    soon, past = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600)), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 60))
    feats = [{"properties": {"id": "a", "event": "Tornado Warning", "severity": "Extreme", "ends": past}}, {"properties": {"id": "b", "event": "Winter Storm Watch", "severity": "Moderate", "ends": soon}}]
    monkeypatch.setattr(client.W, "_get", lambda url, timeout=20: J.dumps({"features": feats}).encode())
    import asyncio
    first = asyncio.run(w.alerts())
    assert [a["id"] for a in first["alerts"]] == ["a", "b"] and first["failed"] == []

    def down(url, timeout=20):
        raise client.W.WeatherError("api.weather.gov answered 503")
    monkeypatch.setattr(client.W, "_get", down)
    t0 = w._alerts["VT"][0]
    w._alerts["VT"] = (t0 - 3600, w._alerts["VT"][1])                    # the list is old, and the link is down
    monkeypatch.setattr(client.W.time, "time", lambda: t0 + 120)          # the first warning has ended by now
    out = asyncio.run(w.alerts())
    assert [a["id"] for a in out["alerts"]] == ["b"] and out["failed"] == [{"area": "VT", "reason": "api.weather.gov answered 503", "since": t0 - 3600}]


def test_answers_kept_do_not_pile_up(client):
    w = client.W.CTX.weather
    old = time.time() - 7200
    w._alerts = {("point", i, i): (old, {}) for i in range(400)}
    w._keep(("point", 1000, 1000), {})
    assert len(w._alerts) == 1
    w._alerts = {("point", i, i): (time.time(), {}) for i in range(400)}
    w._keep(("point", 1000, 1000), {})
    assert len(w._alerts) <= 301 and ("point", 1000, 1000) in w._alerts


def warn(i, event="Severe Thunderstorm Warning", severity="Severe"):
    return {"properties": {"id": i, "event": event, "severity": severity, "headline": "%s issued for Orange County" % event, "areaDesc": "Orange", "ends": None}}


def test_a_new_warning_sets_off_an_automation_trigger(client, monkeypatch):
    """Weather adds the trigger "a new weather warning" to Automation's extension point: a warning that was not in the last list
    is signalled once (the first list a server gets is not new), and a rule that waits for it fires."""
    import asyncio
    c, w = client, client.W.CTX.weather
    assert c.put("/api/plugins/v2/automation", json={"enabled": True, "optional": ["alerts:raise"]}, headers=H).json()["enabled"]
    assert c.put("/api/plugins/v2/weather", json={"enabled": True, "optional": ["extend:fill@automation.trigger"]}, headers=H).json()["enabled"]
    rows = c.get("/api/automation", headers=H).json()
    assert [(t["plugin"], t["id"]) for t in rows["extras"]["triggers"]] == [("weather", "new_warning")] and rows["extras"]["triggers"][0]["label"] == "A new weather warning"
    rule = {"name": "Warn", "rest_s": 60, "when": {"type": "ext", "plugin": "weather", "trigger": "new_warning"}, "then": {"type": "alert", "text": "{text} ({value}) in {area}"}}
    assert c.put("/api/automation", json={"rules": [rule]}, headers=H).status_code == 200
    w.set_conf({"areas": ["VT"]})
    feats = [warn("a")]
    monkeypatch.setattr(c.W, "_get", lambda url, timeout=20: J.dumps({"features": feats}).encode())

    def seen():
        return [a["text"] for a in c.app.state.phost.providers["alerts"].of_plugin("automation") if a["kind"] == "rule"]      # automation raises the one alert record
    asyncio.run(w.alerts())
    time.sleep(0.5)
    assert seen() == []                                                  # the first list is the baseline: what is in force already is not new
    feats.append(warn("b", "Flood Watch", "Moderate"))
    w._alerts["VT"] = (w._alerts["VT"][0] - 3600, w._alerts["VT"][1])    # the list is old: fetched again
    asyncio.run(w.alerts())
    end = time.time() + 5
    while time.time() < end and not seen():
        time.sleep(0.05)
    assert seen() == ["Flood Watch issued for Orange County (Moderate) in VT"]
    w._alerts["VT"] = (w._alerts["VT"][0] - 3600, w._alerts["VT"][1])
    asyncio.run(w.alerts())
    time.sleep(0.4)
    assert len(seen()) == 1                                              # the same warning is not new twice


def test_the_trigger_is_inert_without_automation_or_the_permission(client, monkeypatch):
    import asyncio
    c, w = client, client.W.CTX.weather
    w.set_conf({"areas": ["VT"]})
    feats = [warn("a")]
    monkeypatch.setattr(c.W, "_get", lambda url, timeout=20: J.dumps({"features": feats}).encode())
    asyncio.run(w.alerts())
    feats.append(warn("b"))
    w._alerts["VT"] = (w._alerts["VT"][0] - 3600, w._alerts["VT"][1])
    assert asyncio.run(w.alerts())["alerts"] and c.app.state.phost.errors.list(plugin="weather") == []     # nobody listens: no error, warnings as before
    assert "extend:fill@automation.trigger" in [o["scope"] for o in c.app.state.phost.entries["weather"].manifest["optional"]]


def test_the_ten_minute_poll_runs_only_while_a_rule_waits_and_the_permission_is_there(client, monkeypatch):
    c, w = client, client.W.CTX.weather
    w.set_conf({"areas": ["VT"]})
    asked = []
    monkeypatch.setattr(c.W, "_get", lambda url, timeout=20: asked.append(url) or J.dumps({"features": [warn("a")]}).encode())
    w.poll()
    assert asked == []                                                   # Automation is not on: nothing is fetched for nobody
    assert c.put("/api/plugins/v2/automation", json={"enabled": True, "optional": ["alerts:raise"]}, headers=H).json()["enabled"]
    assert c.put("/api/plugins/v2/weather", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
    row = [r for r in c.get("/api/extension-points", headers=H).json()["points"] if (r["owner"], r["point"]) == ("automation", "trigger")][0]["fillers"]
    assert [(f["plugin"], f["active"], f["state"]) for f in row] == [("weather", False, "permission")]      # kept, and said not to be in force
    rule = {"name": "Warn", "rest_s": 60, "when": {"type": "ext", "plugin": "weather", "trigger": "new_warning"}, "then": {"type": "alert", "text": "{text}"}}
    w.poll()
    assert asked == []                                                   # no rule, no permission
    assert c.put("/api/plugins/v2/weather", json={"enabled": True, "optional": ["extend:fill@automation.trigger"]}, headers=H).json()["enabled"]
    w.poll()
    assert asked == []                                                   # permission, but no rule waits for it
    assert c.put("/api/automation", json={"rules": [rule]}, headers=H).status_code == 200
    w.poll()
    assert len(asked) == 1                                               # now a rule waits and the permission is there


def test_two_fetches_at_once_tell_of_each_new_warning_once(client, monkeypatch):
    import asyncio, threading
    c, w = client, client.W.CTX.weather
    w.set_conf({"areas": ["VT"]})
    told = []
    w.on_new = told.append
    feats = [warn("a")]
    monkeypatch.setattr(c.W, "_get", lambda url, timeout=20: J.dumps({"features": feats}).encode())
    asyncio.run(w.alerts())
    feats.append(warn("b"))
    w._alerts["VT"] = (w._alerts["VT"][0] - 3600, w._alerts["VT"][1])
    ts = [threading.Thread(target=lambda: asyncio.run(w.alerts())) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(told) == 1


def test_the_warnings_in_force_are_mapped_onto_the_one_alert_record(client, monkeypatch):
    """Weather raises one alert for each warning in force under the warning's own id (area, end, CAP words, level), updates it when it changes, cancels it when the warning is lifted, and
    does nothing without the permission. A fetch that failed cancels nothing."""
    import asyncio
    c, w = client, client.W.CTX.weather
    book = c.app.state.alert_book
    w.set_conf({"areas": ["VT"]})
    square = {"type": "Polygon", "coordinates": [[[-73, 44], [-72, 44], [-72, 45], [-73, 45], [-73, 44]]]}
    far = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() + 7200))
    feats = [{"properties": {"id": "urn:nws:a", "event": "Tornado Warning", "severity": "Extreme", "urgency": "Immediate", "certainty": "Observed", "headline": "Tornado Warning for Orange", "areaDesc": "Orange",
                             "instruction": "Take shelter.", "ends": far}, "geometry": square},
             {"properties": {"id": "urn:nws:b", "event": "Frost Advisory", "severity": "Minor", "urgency": "Expected", "headline": "Frost Advisory", "areaDesc": "Windsor", "ends": None}, "geometry": None},
             {"properties": {"id": "urn:nws:old", "event": "Flood Watch", "severity": "Moderate", "headline": "Over", "areaDesc": "Rutland", "ends": "2020-01-01T00:00:00+00:00"}, "geometry": None}]
    monkeypatch.setattr(c.W, "_get", lambda url, timeout=20: J.dumps({"features": feats}).encode())

    def old():
        w._alerts["VT"] = (w._alerts["VT"][0] - 3600, w._alerts["VT"][1])

    def now():
        return {a["key"]: a for a in book.listing(all_=True)["alerts"]}
    asyncio.run(w.alerts())
    assert now() == {}                                                                     # no permission: nothing is raised
    assert c.put("/api/plugins/v2/weather", json={"enabled": True, "optional": ["alerts:raise@warning", "notify:send@warning"]}, headers=H).json()["enabled"]
    old()
    asyncio.run(w.alerts())
    got = now()
    assert sorted(got) == ["nws:urn:nws:a", "nws:urn:nws:b"]                               # the one already over is not raised
    a = got["nws:urn:nws:a"]
    assert (a["plugin"], a["kind"], a["severity"], a["title"], a["to"], a["state"]) == ("weather", "warning", "urgent", "Tornado Warning for Orange", ["everyone"], "active")
    assert a["area"]["type"] == "Polygon" and a["expires"] and a["cap"] == {"severity": "extreme", "urgency": "immediate", "certainty": "observed"} and "Take shelter." in a["text"]
    assert got["nws:urn:nws:b"]["severity"] == "info" and got["nws:urn:nws:b"]["area"] is None and 0 < got["nws:urn:nws:b"]["expires"] - time.time() <= 30 * 86400 + 5       # no end given: core ends it within 30 days
    rev = book.store._one("SELECT rev FROM alert_records WHERE akey='nws:urn:nws:a'")["rev"]
    old()
    asyncio.run(w.alerts())
    assert book.store._one("SELECT rev FROM alert_records WHERE akey='nws:urn:nws:a'")["rev"] == rev          # nothing changed: nothing is raised again
    feats[0]["properties"]["headline"] = "Tornado Warning extended"
    old()
    asyncio.run(w.alerts())
    assert now()["nws:urn:nws:a"]["title"] == "Tornado Warning extended"
    feats[:] = feats[:1]
    monkeypatch.setattr(c.W, "_get", lambda url, timeout=20: (_ for _ in ()).throw(c.W.WeatherError("down")))
    w._alerts = {}                                                                         # nothing kept from before: the list is empty because it could not be fetched
    asyncio.run(w.alerts())
    assert sorted(now()) == ["nws:urn:nws:a", "nws:urn:nws:b"]                             # the fetch failed: nothing is cancelled for it
    monkeypatch.setattr(c.W, "_get", lambda url, timeout=20: J.dumps({"features": feats}).encode())
    w._alerts = {}
    asyncio.run(w.alerts())
    assert sorted(now()) == ["nws:urn:nws:a"]                                              # the frost advisory was lifted: its alert is cancelled
    assert {x["key"]: x["state"] for x in book.listing(all_=True, ended=True)["alerts"]}["nws:urn:nws:b"] == "cancelled"
