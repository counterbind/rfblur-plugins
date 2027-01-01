import json, math, socket, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
import pytest
from rfdrv_traffic import traffic as T
from rfblur.drivers.base import RadioError
from conftest import DroppingSource, driver_class as load, garbage, wait_until

AIRCRAFT = {"now": 1.0, "aircraft": [
    {"hex": "abc123", "flight": "TEST12  ", "lat": 39.5, "lon": -98.5, "alt_baro": 35000, "gs": 440.5, "track": 271.3, "squawk": "1200", "seen_pos": 1.2, "rssi": -12.5, "t": "B738"},
    {"hex": "~def456", "lat": 39.6, "lon": -98.6, "alt_baro": "ground", "seen_pos": 3},
    {"hex": "old001", "lat": 39.7, "lon": -98.7, "seen_pos": 300},                       # its position is stale
    {"hex": "nopos1", "flight": "NOPOS"}]}
SHIPS = {"ships": [{"mmsi": 366999001, "shipname": "TEST VESSEL", "lat": 41.5, "lon": -71.3, "speed": 8.4, "cog": 182.0, "heading": 511, "shiptype": 70}, {"mmsi": 1, "lat": 91, "lon": 181}]}


def test_reading_the_decoders_documents():
    rows = T.aircraft_rows(AIRCRAFT)
    assert [r[0] for r in rows] == ["abc123", "def456"] and rows[0][1] == "TEST12" and rows[0][4] == 10668 and rows[1][4] == 0
    assert rows[0][6] == {"speed_kn": 440.5, "track": 271.3, "squawk": 1200.0}
    ships = T.ship_rows(SHIPS)
    assert len(ships) == 1 and ships[0][0] == "366999001" and ships[0][1] == "TEST VESSEL" and ships[0][6] == {"speed_kn": 8.4, "track": 182.0}
    assert T.AdsbDriver.parse("adsb:http://127.0.0.1:8080/data/aircraft.json") == ("json", "http://127.0.0.1:8080/data/aircraft.json")
    assert T.AdsbDriver.parse("adsb:sbs:10.0.0.9:30003") == ("sbs", ("10.0.0.9", 30003)) and T.AisDriver.parse("ais:udp:10110") == ("udp", ("", 10110))
    for bad in ("adsb:nope:x:1", "ais:tcp:host", "tcp:host:1"):
        with pytest.raises(RadioError):
            T.AisDriver.parse(bad) if bad.startswith("ais") else T.AdsbDriver.parse(bad)
    assert load("adsb") is T.AdsbDriver and load("ais") is T.AisDriver


def collect(driver_class, conn, until, seconds=10):
    events = []
    d = driver_class(conn, lambda ev, data=None: events.append((ev, data)))
    d.start()
    end = time.time() + seconds
    while time.time() < end and not until(events):
        time.sleep(0.05)
    d.stop()
    return events


def facts(events, kind):
    return [f for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == kind]


def test_aircraft_from_a_decoder_page(monkeypatch):
    monkeypatch.setattr(T, "POLL_S", 0.1)

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(AIRCRAFT).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        ev = collect(T.AdsbDriver, "adsb:http://127.0.0.1:%d/data/aircraft.json" % srv.server_port, lambda e: len(facts(e, "position")) >= 2)
    finally:
        srv.shutdown()
    pos = facts(ev, "position")
    assert {p["node_id"] for p in pos} == {"abc123", "def456"} and len(pos) == 2                       # read many times, told once: nothing moved
    node = next(f for f in facts(ev, "node") if f.get("long_name") == "TEST12")
    assert node["role"] == "aircraft" and node["hw"] == "B738"
    assert all(data.get("nolog") for e, data in ev if e == "packet") and any(e == "status" and d["state"] == "connected" for e, d in ev)


def test_ships_from_sentences_over_tcp():
    lines = [b"!AIVDM,1,1,,A,15M67FC000G?ufbE`FepT@3n00Sa,0*5F\r\n",                                    # a position report
             b"!AIVDM,2,1,3,B,55P5TL01VIaAL@7WKO@mBplU@<PDhh000000001S;AJ::4A80?4i@E53,0*3E\r\n", b"!AIVDM,2,2,3,B,1@0000000000000,2*55\r\n"]   # a name, in two parts
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)

    def serve():
        c, _ = srv.accept()
        for l in lines:
            c.sendall(l)
        time.sleep(3); c.close()
    threading.Thread(target=serve, daemon=True).start()
    ev = collect(T.AisDriver, "ais:tcp:127.0.0.1:%d" % srv.getsockname()[1], lambda e: facts(e, "position") and any(f.get("long_name") for f in facts(e, "node") if f.get("long_name") and not f["long_name"].isdigit()))
    srv.close()
    pos = facts(ev, "position")
    assert len(pos) == 1 and pos[0]["node_id"] == "366053209" and abs(pos[0]["lat"] - 37.8) < 0.1 and abs(pos[0]["lon"] + 122.34) < 0.1
    assert any(f.get("role") == "ship" for f in facts(ev, "node")) and any("MT.MITCHELL" in (f.get("long_name") or "") for f in facts(ev, "node"))


def test_meshcom_messages_and_listening():
    from rfdrv_meshcom import meshcom_driver as M
    m = M.read_json({"type": "msg", "src": "ab1cde-7,xy2z-11", "dst": "20", "msg": "net check-in{042", "snr": 6.5, "rssi": -101, "msg_id": "5F1A"}, now=1.0)
    msg = next(f for f in m["facts"] if f["fact"] == "message")
    assert m["src"] == "AB1CDE-7" and m["hops"] == 1 and m["channel"] == 20 and msg["text"] == "net check-in" and m["info"] == {"relays": ["XY2Z-11"]}
    assert M.read_json({"type": "msg", "src": "AB1CDE-7", "dst": "*", "msg": "hi"})["channel"] == 0
    direct = M.read_json({"type": "msg", "src": "AB1CDE-7", "dst": "XY2Z-1", "msg": "private"})
    assert direct["dst"] == "XY2Z-1" and not [f for f in direct["facts"] if f["fact"] == "message"]              # between two other stations: logged only
    p = M.read_json({"type": "pos", "src": "AB1CDE-7", "lat": 33.5, "lat_dir": "S", "long": 70.6, "long_dir": "W", "alt": 520, "batt": 87})
    pos = next(f for f in p["facts"] if f["fact"] == "position")
    assert (pos["lat"], pos["lon"], pos["alt"]) == (-33.5, -70.6, 520) and any(f.get("battery") == 87 for f in p["facts"])
    assert M.read_json({"type": "tele", "src": "AB1CDE-7", "temp": 21.5, "hum": 40})["facts"][-1]["values"] == {"temp": 21.5, "hum": 40}
    for bad in ({"type": "msg", "src": "not a call sign!", "msg": "x"}, {"type": "other", "src": "AB1CDE"}, {"type": "pos", "src": "AB1CDE", "lat": 0, "long": 0}, "text"):
        r = M.read_json(bad)
        assert r is None or not [f for f in r["facts"] if f["fact"] == "position"]
    assert M.parse_conn("meshcom:udp:1799") == 1799
    with pytest.raises(RadioError):
        M.parse_conn("meshcom:tcp:1")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    events = []
    d = M.MeshComDriver("meshcom:udp:%d" % port, lambda ev, data=None: events.append((ev, data)))
    d.start()
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    out.sendto(json.dumps({"type": "msg", "src": "AB1CDE-7", "dst": "20", "msg": "hello group"}).encode(), ("127.0.0.1", port)); out.sendto(b"not json", ("127.0.0.1", port))
    end = time.time() + 5
    while time.time() < end and not facts(events, "message"):
        time.sleep(0.05)
    assert facts(events, "message")[0]["text"] == "hello group" and [c["name"] for c in d.channels()] == ["All stations (*)", "Group 20"]
    with pytest.raises(RadioError):
        d.send_text("x")
    d.stop()


def test_meshcom_a_call_sign_switches_sending_on():
    from rfdrv_meshcom import meshcom_driver as M
    with pytest.raises(RadioError):
        M.MeshComDriver("meshcom:udp:1", lambda *a: None, {"call": "WRXX123"}).start()          # GMRS: not on an amateur network
    with pytest.raises(RadioError):
        M.MeshComDriver("meshcom:udp:1", lambda *a: None, {"call": "nonsense!"}).start()
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    node = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); node.bind(("127.0.0.1", 0)); node.settimeout(5)
    events = []
    d = M.MeshComDriver("meshcom:udp:%d" % port, lambda ev, data=None: events.append((ev, data)), {"call": "w1aw-7", "sending": True, "node": "127.0.0.1", "node_port": node.getsockname()[1]})
    d.start()
    try:
        assert "direct" in d.capabilities and d.me["id"] == "W1AW-7"
        node.sendto(json.dumps({"type": "msg", "src": "AB1CDE-7", "dst": "W1AW-7", "msg": "for you"}).encode(), ("127.0.0.1", port))
        end = time.time() + 5
        while time.time() < end and not facts(events, "message"):
            time.sleep(0.05)
        assert facts(events, "message")[0]["peer"] == "AB1CDE-7"             # addressed to us: a direct conversation
        d.send_text("hello all")
        d.send_text("for the group", channel=20)
        d.send_text("back to you", peer="ab1cde-7")
        got = [json.loads(node.recv(2048)) for _ in range(3)]
        assert got == [{"type": "msg", "dst": "*", "msg": "hello all"}, {"type": "msg", "dst": "20", "msg": "for the group"},
                       {"type": "msg", "dst": "AB1CDE-7", "msg": "back to you"}]
        with pytest.raises(RadioError):
            d.send_text("x" * 151)
    finally:
        d.stop(); node.close()


# ---- online services

def _online(cls, conn, **opts):
    d = cls(conn, lambda kind, data: None, opts)
    d.kind, d.addr = d.parse(conn)
    table, d.version = T.services()
    d.svc = table[d.protocol][d.addr]
    d.center = None
    return d


def test_the_services_and_their_limits():
    table, _ = T.services()
    assert set(table["adsb"]) == {"adsb.lol", "adsb.fi"} and set(table["ais"]) == {"openwaters"}
    d = _online(T.AdsbDriver, "adsb:online:adsb.lol", every_s=15, tier="feeder")
    assert d.limits()[0] == 180                                   # no key: the keyless limit, whatever tier is chosen
    d = _online(T.AdsbDriver, "adsb:online:adsb.lol", every_s=15, tier="feeder", key="k")
    assert d.limits()[0] == 15
    d = _online(T.AdsbDriver, "adsb:online:adsb.lol", every_s=15, tier="free", key="k")
    assert d.limits()[0] == 90
    d = _online(T.AdsbDriver, "adsb:online:adsb.fi", every_s=1, radius_km=5000)
    assert d.limits() == (10, 463)                                # never faster than allowed, never wider than it serves
    d = _online(T.AisDriver, "ais:online:openwaters", every_s=1, radius_km=500)
    d.set_position(44.26, -72.57)
    every, radius = d.limits()
    side = 2 * radius / 111.0
    assert every == 30 and side * side / math.cos(math.radians(44.25)) <= 100.5   # the box keeps inside 100 square degrees
    d.options.update(key="t", tier="personal")
    assert d.limits()[0] == 15 and d.limits()[1] > radius


def test_the_home_base_is_rounded_before_it_is_sent():
    d = _online(T.AisDriver, "ais:online:openwaters")
    d.set_position(44.2601, -72.5754)
    assert d.center == (44.25, -72.6)
    with pytest.raises(RadioError):
        T.AdsbDriver("adsb:sbs:host:30003", lambda *a: None).set_position(1, 2)
    with pytest.raises(RadioError):
        T.AdsbDriver.parse("adsb:online:")


def test_the_online_answers_are_read():
    rows = T.aircraft_rows({"ac": AIRCRAFT["aircraft"]})
    assert [r[0] for r in rows] == ["abc123", "def456"]
    doc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-71.03, 42.36]}, "properties": {"mmsi": 367513020, "name": "HAROLD A. REINAUER", "sog": 8.2, "cog": 39.3, "kind": "vessel", "type": 52}},
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-71.0, 42.3]}, "properties": {"mmsi": 993669000, "kind": "aton", "name": "BUOY"}},
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [200, 42.3]}, "properties": {"mmsi": 1}}]}
    rows = T.openwaters_rows(doc)
    assert len(rows) == 1 and rows[0][:4] == ("367513020", "HAROLD A. REINAUER", 42.36, -71.03) and rows[0][6] == {"speed_kn": 8.2, "track": 39.3}


def test_a_service_that_says_slow_down_is_waited_for(monkeypatch):
    import urllib.error, io
    d = _online(T.AdsbDriver, "adsb:online:adsb.fi", every_s=10)
    d.set_position(42.36, -71.06)
    d.alive, seen, slept = True, [], []
    def refuse(req, timeout=0):
        seen.append(req)
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "120"}, io.BytesIO(b""))
    monkeypatch.setattr(T.urllib.request, "urlopen", refuse)
    def nap(s):
        slept.append(s)
        d.alive = False
    monkeypatch.setattr(d, "_sleep", nap)
    states = []
    monkeypatch.setattr(d, "set_state", lambda st, err="": states.append((st, err)))
    d.online(T.aircraft_rows)
    assert slept == [120] and states[-1][0] == "error" and "slow down" in states[-1][1]
    assert "/lat/42.35/lon/-71.05/" in seen[0].full_url and seen[0].get_header("User-agent").startswith("rfblur/")


def test_an_online_source_waits_for_its_position_as_a_starting_radio_and_says_where_to_give_it():
    """Seen on a real install: the source said to set it to follow the server in "its menu, Position", which there is
    not, and rfblur passed nothing to a radio that was not connected, so the position could never reach it. While it
    waits it is "connecting" (rfblur passes the server's position to a starting radio) and names the place in the page;
    with the position it goes on."""
    import threading
    said = []
    d = T.AdsbDriver("adsb:online:adsb.lol", lambda kind, data: said.append((kind, data)), {})
    d.kind, d.addr = d.parse("adsb:online:adsb.lol")
    table, d.version = T.services()
    d.svc, d.center, d.alive = table[d.protocol][d.addr], None, True
    asked = []
    d.limits = lambda: (3600, 100)
    t = threading.Thread(target=lambda: d.online(lambda body: asked.append(body) or []), daemon=True)
    orig_sleep = T.time.sleep
    T.time.sleep = lambda s: orig_sleep(0.02)
    try:
        t.start()
        orig_sleep(0.15)
        status = [x for k, x in said if k == "status"][-1]
        assert status["state"] == "connecting" and "Server location" in status["error"] and "Keep updated" in status["error"] and "menu" not in status["error"]
        from rfblur.drivers.host import RadioProc
        assert "set_position" in RadioProc.WHILE_STARTING                         # rfblur hands it over in that state
        d.set_position(44.26, -72.57)
        assert d.center == (44.25, -72.55)                                        # rounded, as before
    finally:
        d.alive = False
        T.time.sleep = orig_sleep


def test_direction_and_speed_as_reported_or_worked_out():
    """Each sighting says which way the aircraft or ship is going and how fast: as the source reports it, and what the
    source leaves out worked out from where it was last seen (said so). Nothing is made up from too little: a first
    sighting, a move of a few metres, or a gap of a quarter of an hour tell nothing."""
    now = 1_000_000.0
    here = (44.3000, -72.5000)
    assert T.motion({"track": 245.0, "speed_kn": 120.0}, None, now, here) == (245.0, round(120 * T.KNOT, 2), "reported")
    assert T.motion({"heading": 90, "speed_kn": 0}, None, now, here) == (90, 0.0, "reported")              # a ship at anchor
    assert T.motion({"track": 360, "heading": 511, "speed_kn": 5}, None, now, here)[0] is None              # "not available" is not a direction
    assert T.motion({}, None, now, here) == (None, None, None)                                              # a first sighting with nothing reported
    north = (44.3000 + 0.01, -72.5000)                                                                       # about 1.1 km north, a minute later
    course, speed, how = T.motion({}, (now - 60, here), now, north)
    assert how == "worked out" and abs(course - 0) < 1 and 17 < speed < 20                                   # about 18.5 m/s
    course, speed, how = T.motion({"speed_kn": 30.0}, (now - 60, here), now, (44.3000, -72.5000 + 0.01))     # speed reported, direction worked out
    assert how == "worked out" and abs(course - 90) < 1 and speed == round(30 * T.KNOT, 2)
    assert T.motion({}, (now - 60, here), now, (44.30001, -72.5)) == (None, None, None)                      # a metre: nothing to tell
    assert T.motion({}, (now - 3600, here), now, north) == (None, None, None)                                # too long ago
    # as the driver passes it on: with the position, every time (so an old direction does not stay)
    said = []
    d = T.AdsbDriver("adsb:sbs:host:30003", lambda kind, data: said.append(data))
    d.named, d.last, d.hw, d.role = {}, {}, "ADS-B", "aircraft"
    d.tell("abc123", "TEST1", 44.3, -72.5, 3000, None, {"track": 245.0, "speed_kn": 120.0})
    pos = next(f for f in said[-1]["facts"] if f["fact"] == "position")
    assert (pos["course"], pos["motion"]) == (245.0, "reported") and abs(pos["speed"] - 61.73) < 0.01


def test_where_a_flight_comes_from_and_goes_to_from_the_public_route_files():
    """An aircraft sends its call sign, not its route. With the option on (off unless set), the route is read from the
    Virtual Radar Server project's public-domain files, one airline's file fetched once and kept; a call sign the files
    do not know, a private flight, and a file that cannot be fetched give nothing, and nothing is fetched with the option off."""
    files = {
        T.STANDING + "routes/schema-01/B/BAW-all.csv": "\ufeffCallsign,Code,Number,AirlineCode,AirportCodes\nBAW1,BAW,1,BAW,EGLL-KJFK\nBAW117,BAW,117,BAW,EGLL-KJFK\nBAW15,BAW,15,BAW,EGLL-WSSS-YSSY\n",
        T.STANDING + "airports/schema-01/E/EG.csv": "Code,Name,ICAO,IATA,Location,CountryISO2,Latitude,Longitude,AltitudeFeet\nEGLL,London Heathrow Airport,EGLL,LHR,London,GB,51.470600,-0.461941,83\n",
        T.STANDING + "airports/schema-01/K/KJ.csv": "Code,Name,ICAO,IATA\nKJFK,John F Kennedy International Airport,KJFK,JFK\n",       # an older file: the name alone
        T.STANDING + "airports/schema-01/W/WS.csv": "Code,Name,ICAO,IATA,Location,CountryISO2,Latitude,Longitude,AltitudeFeet\nWSSS,Singapore Changi Airport,WSSS,SIN,Singapore,SG,1.35019,103.994003,22\n",
    }
    asked = []

    def fetch(url):
        asked.append(url)
        if url not in files:
            raise OSError("404")
        return files[url]
    assert T.flight_key("baw0117 ") == ("BAW", "BAW117") and T.flight_key("N123AB") is None and T.flight_key("") is None
    r = T.Routes(fetch)
    got = r.lookup("BAW117")
    # each end with what the files say of its airport: the name, the city, the country and where it is
    assert got == {"from": "EGLL", "from_name": "London Heathrow Airport", "from_place": "London", "from_country": "GB", "from_at": [51.4706, -0.4619],
                   "to": "KJFK", "to_name": "John F Kennedy International Airport", "source": "looked up"}
    n = len(asked)
    assert r.lookup("BAW1")["to"] == "KJFK" and len(asked) == n                       # the airline's file and the airports are kept
    far = r.lookup("BAW15")
    assert (far["from"], far["to"], far["via"], far["via_names"]) == ("EGLL", "YSSY", ["WSSS"], ["Singapore"]) and "to_name" not in far    # an airport file that is not there: the code alone
    assert r.lookup("BAW9999") is None and r.lookup("N123AB") is None
    assert r.lookup("DLH400") is None and r.lookup("DLH401") is None and asked.count(T.STANDING + "routes/schema-01/D/DLH-all.csv") == 1   # not asked for again at once
    # the driver: nothing is looked up unless the option is on
    said = []
    d = T.AdsbDriver("adsb:sbs:host:30003", lambda kind, data: said.append(data), {})
    d.named, d.last, d.hw, d.role, d.alive = {}, {}, "ADS-B", "aircraft", True
    d._http_text = lambda url: (_ for _ in ()).throw(AssertionError("nothing may be fetched with the option off"))
    d.tell("abc123", "BAW117", 44.3, -72.5, 3000, None, {})
    assert not hasattr(d, "_wanted")
    d.options["routes"] = True
    d._http_text = fetch
    d.tell("abc123", "BAW117", 44.31, -72.5, 3000, None, {})
    import time as _t
    end = _t.time() + 5
    while _t.time() < end and not any(f.get("voyage") for p in said for f in p["facts"]):
        _t.sleep(0.05)
    d.alive = False
    voyage = next(f["voyage"] for p in said for f in p["facts"] if f.get("voyage"))
    assert (voyage["from"], voyage["to"], voyage["source"]) == ("EGLL", "KJFK", "looked up")


def test_a_ship_says_where_it_is_going():
    assert T.ship_voyage("ROTTERDAM@@@@@@@@@@@", "12-24 18:00") == {"to": "ROTTERDAM", "eta": "12-24 18:00", "source": "reported"}
    assert T.ship_voyage("@@@@@@@@") is None and T.ship_voyage(None) is None
    rows = T.ship_rows({"ships": [{"mmsi": 244000000, "lat": 51.9, "lon": 4.1, "shipname": "TEST", "speed": 9.5, "cog": 120, "destination": "ROTTERDAM"}]})
    assert rows[0][6]["_voyage"] == {"to": "ROTTERDAM", "source": "reported"}
    said = []
    d = T.AisDriver("ais:tcp:host:10110", lambda kind, data: said.append(data), {})
    d.named, d.last, d.hw, d.role, d.alive = {}, {}, "AIS", "ship", True
    d.tell(*rows[0])
    facts = [f for p in said for f in p["facts"]]
    assert next(f["voyage"] for f in facts if f.get("voyage"))["to"] == "ROTTERDAM"
    assert all("_voyage" not in (f.get("values") or {}) for f in facts)                # it does not go out as a reading
    n = len(said)
    d.tell(*T.ship_rows({"ships": [{"mmsi": 244000000, "lat": 51.9, "lon": 4.1, "shipname": "TEST", "destination": "ROTTERDAM"}]})[0])
    assert not any(f.get("voyage") for p in said[n:] for f in p["facts"])              # said once, not at every sighting


def test_failures_wait_at_least_the_services_interval_and_a_refused_key_stops_the_asking(monkeypatch):
    import urllib.error, io
    d = _online(T.AdsbDriver, "adsb:online:adsb.lol")                              # no key: at most once in 180 s
    d.set_position(42.36, -71.06)
    d.alive, asked, slept, states = True, [], [], []
    answers = [urllib.error.HTTPError("u", 503, "Unavailable", {}, io.BytesIO(b"")), urllib.error.URLError("timed out"), ValueError("not JSON")]
    def fail(req, timeout=0):
        asked.append(req)
        raise answers[len(asked) - 1]
    monkeypatch.setattr(T.urllib.request, "urlopen", fail)
    def nap(s):
        slept.append(s)
        d.alive = len(slept) < 3
    monkeypatch.setattr(d, "_sleep", nap)
    monkeypatch.setattr(d, "set_state", lambda st, err="": states.append((st, err)))
    d.online(T.aircraft_rows)
    assert slept == [180, 360, 720] and len(asked) == 3 and all(st == "error" for st, _ in states)    # never sooner than allowed, then longer
    d = _online(T.AdsbDriver, "adsb:online:adsb.lol", key="k", tier="free")
    d.set_position(42.36, -71.06)
    d.alive, asked, slept, states = True, [], [], []
    def refuse(req, timeout=0):
        asked.append(req)
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b""))
    monkeypatch.setattr(T.urllib.request, "urlopen", refuse)
    def nap2(s):
        slept.append(s)
        d.alive = len(slept) < 5
    monkeypatch.setattr(d, "_sleep", nap2)
    monkeypatch.setattr(d, "set_state", lambda st, err="": states.append((st, err)))
    d.online(T.aircraft_rows)
    assert len(asked) == 1 and len(slept) == 5 and states[-1][0] == "error" and "refused the key" in states[-1][1] and "stops asking" in states[-1][1]


class _QuietSocket:
    """A TCP connection whose read timeout is a tenth of a second instead of two minutes."""
    def __init__(self, s):
        self.s = s
    def settimeout(self, t):
        self.s.settimeout(0.1)
    def __getattr__(self, name):
        return getattr(self.s, name)
    def __enter__(self):
        return self
    def __exit__(self, *a):
        self.s.close()


def test_a_quiet_source_is_not_an_error_and_a_garbled_line_is_skipped(monkeypatch):
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
    def serve():
        c, _ = srv.accept()
        time.sleep(0.6)                                                             # quiet for several read timeouts
        c.sendall(b"MSG,3,1,1,ABC123,1,,,,,,35000,,,37.5x,-122.1,,,,,,0\n")         # a garbled latitude
        c.sendall(b"MSG,3,1,1,ABC123,1,,,,,,35000,,,37.5,-122.1,,,,,,0\n")
        time.sleep(2); c.close()
    threading.Thread(target=serve, daemon=True).start()
    real = socket.create_connection
    monkeypatch.setattr(T.socket, "create_connection", lambda addr, timeout=None: _QuietSocket(real(addr, timeout)))
    ev = []
    d = T.AdsbDriver("adsb:sbs:127.0.0.1:%d" % srv.getsockname()[1], lambda kind, data=None: ev.append((kind, data)), {})
    d.kind, d.addr = d.parse(d.conn)
    d.alive, d.last, d.named = True, {}, {}
    t = threading.Thread(target=lambda: d.read(), daemon=True)
    t.start()
    end = time.time() + 5
    while time.time() < end and not facts(ev, "position"):
        time.sleep(0.05)
    d.alive = False
    srv.close()
    assert [(p["lat"], p["lon"]) for p in facts(ev, "position")] == [(37.5, -122.1)]
    assert not [x for k, x in ev if k == "status" and x["state"] == "error"]


def test_garbled_numbers_are_not_numbers():
    """an altitude of 1e400 on one BaseStation line dropped the connection; one bad aircraft row
    failed the whole document."""
    assert T._num("1e400") is None and T._num("nan") is None and T._num(True) is None and T._num("12.5") == 12.5
    rows = T.aircraft_rows({"aircraft": [{"hex": "abc123", "lat": "abc", "lon": 8}, {"hex": "def456", "lat": 46.8, "lon": 8.2, "alt_baro": 1e400, "flight": 12345},
                                         "not a row", {"hex": "aaa111", "lat": 46.9, "lon": 8.1, "alt_baro": 3000, "flight": "SWR12 "}]})
    assert [r[0] for r in rows] == ["def456", "aaa111"] and rows[0][4] is None and rows[0][1] is None and rows[1][1] == "SWR12"


def test_one_bad_ship_row_is_skipped_not_the_whole_document():
    """A text latitude ("bad operand type for abs()") or a number as a ship's name ("'int' object has no attribute
    'strip'") in one row failed the whole poll; now that row is skipped and the others kept."""
    good = {"mmsi": 269000010, "lat": 46.9, "lon": 8.1, "shipname": "GOOD ONE ", "speed": 4.2, "cog": 90, "level": -12.5}
    doc = {"ships": [{"mmsi": 269000002, "lat": "north", "lon": 8.2}, None, 5, "x", {"mmsi": 0, "lat": 46.8, "lon": 8.2},
                     {"mmsi": 269000003, "lat": 46.8, "lon": 8.2, "shipname": 42, "destination": ["x"], "eta": 7},
                     {"mmsi": 269000004, "lat": 46.8, "lon": 8.2, "speed": 1e308, "cog": -1e308, "heading": float("inf")},
                     {"mmsi": True, "lat": 46.8, "lon": 8.2}, {"mmsi": {"x": 1}, "lat": 46.8, "lon": 8.2}, {"mmsi": 269000005, "lat": 1e400, "lon": 8.2},
                     {"mmsi": 269000006, "lat": 46.8, "lon": 8.2, "level": "loud", "shiptype": ["x"]}, good]}
    rows = T.ship_rows(doc)
    assert [r[0] for r in rows] == ["269000003", "269000004", "269000006", "269000010"]
    assert rows[0][1] is None and "_voyage" not in rows[0][6] and rows[1][6] == {} and rows[2][7] is None and rows[2][5] is None
    assert rows[3][1:4] == ("GOOD ONE", 46.9, 8.1) and rows[3][6] == {"speed_kn": 4.2, "track": 90.0} and rows[3][7] == -12.5
    for odd in ({"ships": {"a": 1}}, {"ships": "x"}, [good, 3], "text", 5, None):
        T.ship_rows(odd)                                                              # never raises
    assert [r[0] for r in T.ship_rows([good, 3])] == ["269000010"]
    feats = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": ["w", 42.3]}, "properties": {"mmsi": 367000001}},
             "not a feature", {"geometry": "x", "properties": 5},
             {"geometry": {"type": "Point", "coordinates": [-71.0, 42.3]}, "properties": {"mmsi": 367000002, "name": 7, "sog": "fast", "cog": 39.3}},
             {"geometry": {"type": "Point", "coordinates": 5}, "properties": {"mmsi": 367000003}},
             {"geometry": {"type": "Point", "coordinates": [-71.1, 42.4]}, "properties": {"mmsi": 367000004, "name": "KEPT"}}]
    rows = T.openwaters_rows({"features": feats})
    assert [(r[0], r[1]) for r in rows] == [("367000002", None), ("367000004", "KEPT")] and rows[0][6] == {"track": 39.3}
    for odd in ({"features": {"a": 1}}, [1], "x", None):
        assert T.openwaters_rows(odd) == []


def test_json_nested_too_deep_is_one_plain_error_for_the_round(monkeypatch):
    """A document nested thousands deep makes the JSON reader give up with RecursionError: that round ends as a plain
    error in the radio's state, and the source goes on; the online sources do the same."""
    import io
    deep = b"[" * 200000 + b"]" * 200000
    class Answer(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
    monkeypatch.setattr(T.urllib.request, "urlopen", lambda req, timeout=0: Answer(deep))
    d = T.AisDriver("ais:http://127.0.0.1:1/api/ships.json", lambda *a: None, {})
    d.kind, d.addr = d.parse("ais:http://127.0.0.1:1/api/ships.json")
    d.alive, states = True, []
    monkeypatch.setattr(d, "set_state", lambda st, err="": states.append((st, err)))
    def stop(s):
        d.alive = False
    monkeypatch.setattr(T.time, "sleep", stop)
    monkeypatch.setattr(d, "read", lambda: d.poll_json(T.ship_rows))
    d._run()
    assert states and states[-1][0] == "error" and states[-1][1].startswith("The data could not be read. Trying again in ")
    o = _online(T.AisDriver, "ais:online:openwaters")
    o.set_position(42.36, -71.06)
    o.alive, ostates = True, []
    monkeypatch.setattr(o, "set_state", lambda st, err="": ostates.append((st, err)))
    monkeypatch.setattr(o, "_sleep", lambda s: setattr(o, "alive", False))
    o.online(T.openwaters_rows)
    assert ostates[-1][0] == "error" and "did not answer" in ostates[-1][1]


def test_a_route_file_with_stray_carriage_returns_or_bytes_is_read_not_refused():
    """A lone carriage return inside a line (a damaged or hostile file) raised csv's own error out of the reader of
    route files; it now ends that row and the read goes on."""
    rows = T._csv('Callsign,Code\rAAL1,AAL\x00x\r\nAAL2,"AAL\rB"\n\x00\r,\r')
    assert rows[0]["Callsign"] == "AAL1" and rows[1]["Callsign"] == "AAL2"
    for junk in ('{"n\x00\x00\x00\r\x00\x00\x00\x00,o', "\r", "a\rb\rc", '"\r', "﻿\r\n\r"):
        assert isinstance(T._csv(junk), list)


def test_many_craft_at_once_are_not_all_gone_through_for_each_sighting():
    """With more craft in an hour than are remembered at leisure, the long-gone ones are looked for once a minute, not
    at every sighting (a busy feed slowed the driver to a crawl)."""
    d = T.AdsbDriver.__new__(T.AdsbDriver)
    d.options, d.named, d.emit = {}, {}, lambda *a, **k: None
    now = time.time()

    class Counted(dict):
        walks = 0

        def items(self):
            Counted.walks += 1
            return dict.items(self)
    d.last = Counted(("id%05d" % i, (now - (7200 if i < 100 else 10), (1.0, 1.0))) for i in range(6000))
    for i in range(300):
        d.tell("new%04d" % i, "N%d" % i, 40.0, -70.0, 1000, "A1", {})
    assert Counted.walks == 1 and "id00050" not in d.last and "id05000" in d.last and "new0299" in d.last


SBS = b"MSG,3,1,1,%s,1,,,,,,35000,,,37.5,-122.1,,,,,,0\n"


def _feed(cls, conn, options=None):
    ev = []
    d = cls(conn, lambda kind, data=None: ev.append((kind, data)), options or {})
    d.start()
    return d, ev


def _states(ev):
    return [(x["state"], x["error"]) for k, x in ev if k == "status"]


def test_a_decoder_that_drops_the_link_now_and_then_is_back_within_seconds_every_time(monkeypatch):
    """The wait before the next try doubled at every drop, to a minute, and was never short again: a decoder that
    dropped the link now and then was asked once a minute for good. Now a link that gave something is tried again
    after the shortest wait, each time."""
    monkeypatch.setattr(T, "RETRY_S", (0.2, 5), raising=False)
    src = DroppingSource(lambda n: SBS % (b"ABC%03d" % n), hold_s=0.2)
    d, ev = _feed(T.AdsbDriver, "adsb:sbs:127.0.0.1:%d" % src.port)
    try:
        assert wait_until(lambda: len(src.times) >= 9, 12), "only %d connections" % len(src.times)
    finally:
        d.stop()
        src.close()
    gaps = [b - a for a, b in zip(src.times, src.times[1:])][:8]
    assert max(gaps) < 1.5, gaps                                                   # the link's 0.2 s, the wait, some slack: never growing
    assert len({p["node_id"] for p in facts(ev, "position")}) >= 8               # and every session was read
    ships = DroppingSource(b"!AIVDM,1,1,,A,15MgK45P3@G?fl0E`JbR0OwT0@MS,0*4E\r\n", hold_s=0.2)
    d, ev = _feed(T.AisDriver, "ais:tcp:127.0.0.1:%d" % ships.port)
    try:
        assert wait_until(lambda: len(ships.times) >= 7, 12)
    finally:
        d.stop()
        ships.close()
    assert max(b - a for a, b in zip(ships.times, ships.times[1:])) < 1.5


def test_a_decoder_that_cannot_be_reached_is_tried_less_and_less_often_up_to_a_minute_and_the_reason_is_in_plain_words(monkeypatch):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()      # nothing listens there
    ev, slept = [], []
    d = T.AdsbDriver("adsb:sbs:127.0.0.1:%d" % port, lambda kind, data=None: ev.append((kind, data)), {})
    d.kind, d.addr = d.parse(d.conn)
    d.alive, d.last, d.named = True, {}, {}
    def nap(seconds):
        slept.append(seconds)
        d.alive = len(slept) < 9
    monkeypatch.setattr(d, "_sleep", nap)
    d._run()
    for wait, most in zip(slept, (2, 4, 8, 16, 32, 60, 60, 60, 60)):
        assert most * 0.75 <= wait <= most, slept                                  # doubled, never over a minute, up to a quarter off at random
    assert len(set(slept[-4:])) > 1                                                # not the same instant every time
    errors = [e for st, e in _states(ev) if st == "error"]
    assert len(errors) >= 5 and all(e.startswith("The connection was refused. Trying again in ") and e.endswith(" s.") for e in errors), errors
    assert not any("Errno" in e or "Error" in e or "(" in e for e in errors)
    logs = [x["text"] for k, x in ev if k == "log"]
    assert len(logs) == 1 and "ConnectionRefusedError" in logs[0]                 # the technical text: in the log, once


def test_every_failure_is_said_in_a_short_sentence_never_as_an_error_text():
    import ssl, urllib.error
    from rfdrv_traffic.link import detail, plain
    said = {plain(e) for e in (ConnectionRefusedError(111, "Connection refused"), TimeoutError("timed out"), socket.timeout("timed out"), socket.gaierror(-2, "Name or service not known"),
                               OSError(113, "No route to host"), OSError(101, "Network is unreachable"), ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER]"),
                               ssl.SSLCertVerificationError(1, "certificate verify failed"), urllib.error.HTTPError("u", 401, "Unauthorized", {}, None),
                               urllib.error.HTTPError("u", 503, "Unavailable", {}, None), urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")),
                               urllib.error.URLError("unknown url type"), ConnectionResetError(104, "reset"), BrokenPipeError(32, "Broken pipe"), EOFError(),
                               ValueError("Expecting value: line 1"), KeyError("lat"), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"), RecursionError("deep"),
                               OSError(98, "Address already in use"), OSError(5, "I/O error"), RuntimeError("<object at 0x7f>"), RadioError("The source closed the connection."))}
    assert said == {"The connection was refused.", "The connection timed out.", "The name was not found.", "The address cannot be reached.", "The secure connection (TLS) failed.",
                    "The sign-in was refused.", "The server answered with an error (HTTP 503).", "The other side closed the connection.", "The data could not be read.",
                    "The port is in use by another program.", "The link failed.", "The source closed the connection."}
    assert detail(ConnectionRefusedError(111, "Connection refused")) == "ConnectionRefusedError: [Errno 111] Connection refused"


def test_noise_cut_lines_and_very_long_lines_never_end_the_reading_and_the_next_good_line_is_read(monkeypatch):
    monkeypatch.setattr(T, "RETRY_S", (0.2, 5), raising=False)
    good = SBS % b"ABC123"
    for cls, conn, line in ((T.AdsbDriver, "adsb:sbs", good), (T.AisDriver, "ais:tcp", b"!AIVDM,1,1,,A,15MgK45P3@G?fl0E`JbR0OwT0@MS,0*4E\r\n")):
        for seed in (1, 2):
            src = DroppingSource(b"".join(garbage(seed, line)) + b"\n" + line, hold_s=5)
            d, ev = _feed(cls, "%s:127.0.0.1:%d" % (conn, src.port))
            try:
                assert wait_until(lambda: facts(ev, "position"), 10), (cls.__name__, seed)
                assert d.state == "connected" and not [e for st, e in _states(ev) if st == "error"] and len(src.times) == 1
            finally:
                d.stop()
                src.close()


def test_a_page_that_answers_with_noise_is_an_error_in_plain_words_and_is_read_again_once_it_is_right(monkeypatch):
    monkeypatch.setattr(T, "POLL_S", 0.05)
    monkeypatch.setattr(T, "RETRY_S", (0.1, 1), raising=False)
    bodies = garbage(3, json.dumps(AIRCRAFT).encode(), big=20000) + [b"", b"null", b"[1, 2]", b'{"aircraft": 5}', b'{"aircraft": [5, null, {"hex": 7, "lat": "x"}, {"hex": "a", "lat": 1e999, "lon": 2}]}']
    served = []

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            body = bodies[len(served)] if len(served) < len(bodies) else json.dumps(AIRCRAFT).encode()
            served.append(body)
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    d, ev = _feed(T.AdsbDriver, "adsb:http://127.0.0.1:%d/data/aircraft.json" % srv.server_port)
    try:
        assert wait_until(lambda: len(served) > len(bodies) and facts(ev, "position"), 30), len(served)
        assert wait_until(lambda: d.state == "connected", 5)
    finally:
        d.stop()
        srv.shutdown()
    errors = [e for st, e in _states(ev) if st == "error"]
    assert errors and all(e.startswith(("The data could not be read. Trying again in ", "The other side closed the connection. Trying again in ")) for e in errors), set(errors)


def test_a_height_or_a_signal_level_that_cannot_be_is_left_out_and_the_sighting_is_kept():
    ev = []
    d = T.AdsbDriver("adsb:sbs:127.0.0.1:1", lambda kind, data=None: ev.append((kind, data)), {})
    d.last, d.named = {}, {}
    d.tell("abc123", "TEST1", 47.0, 8.0, 1e300, None, {}, level=-1e12)
    d.tell("abc124", "TEST2", 47.0, 8.0, 9000, None, {}, level=-22.5)
    d.tell("abc125", "TEST3", 47.0, 8.0, float("nan"), None, {}, level=float("inf"))
    pos = {p["node_id"]: p["alt"] for p in facts(ev, "position")}
    assert pos == {"abc123": None, "abc124": 9000, "abc125": None}
    assert [n.get("rssi") for n in facts(ev, "node") if n.get("long_name")] == [None, -22.5, None]


def test_a_driver_fed_by_a_stream_never_looks_up_routes_because_it_has_no_network_of_its_own(monkeypatch):
    """a stream rfblur opened (adsb:sbs:fd:N) has the driver started without a network: the routes option does nothing for it, quietly"""
    import urllib.request
    asked = []

    def blocked(req, timeout=None):
        asked.append(req)
        raise OSError("blocked")
    monkeypatch.setattr(urllib.request, "urlopen", blocked)
    a, b = socket.socketpair()
    events = []
    d = T.AdsbDriver("adsb:sbs:fd:%d" % b.fileno(), lambda ev, data=None: events.append((ev, data)), {"routes": True})
    d.start()
    try:
        a.sendall(b"MSG,3,1,1,ABC123,1,2026/12/19,00:00:00,2026/12/19,00:00:00,BAW123,35000,,,51.5,-0.1,,,,,,0\n")
        end = time.time() + 8
        while time.time() < end and not asked and getattr(d, "_routes", None) is None:
            time.sleep(0.1)                                    # a driver that did look it up shows within a moment; one that does not, never
        time.sleep(0.5)
        assert asked == [] and getattr(d, "_routes", None) is None
        assert not [x for ev, x in events if ev == "log" and "rror" in str(x)]                  # and no error is written about it
    finally:
        d.alive = False
        for x in (a, b):
            try:
                x.close()
            except OSError:
                pass
