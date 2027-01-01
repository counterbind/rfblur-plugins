"""Wireless sensors. rtl433-output.jsonl is what rtl_433 25.02 (Debian 13's package) printed for recordings from the
rtl_433_tests project (an Acurite tower sensor with a low battery and one without, an Acurite 5-in-1 weather station,
three Ambient Weather F007TH thermometers, a Fine Offset WH24 weather station and a Toyota tire pressure sensor), run as
rfblur runs it: rtl_433 -F json -M level -C si."""
import json, os, socket, stat, sys, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from rfdrv_sensors import sensors as S
from rfblur.drivers.base import RadioError
from conftest import DroppingSource, driver_class as load, garbage, wait_until

HERE = os.path.dirname(os.path.abspath(__file__))
LINES = open(os.path.join(HERE, "rtl433-output.jsonl")).read().splitlines()
EVENTS = [S.event_from_line(l) for l in LINES]


def by_model(model):
    return [e for e in EVENTS if e["model"] == model]


def test_readings_in_rfblur_units():
    tower = by_model("Acurite-Tower")
    assert S.readings(tower[0]) == {"battery_ok": 0.0, "temperature": 22.8, "relative_humidity": 66.0}
    five = S.readings(by_model("Acurite-5n1")[0])                  # wind in km/h becomes m/s; rain stays mm
    assert five == {"battery_ok": 1.0, "wind_speed": 1.2, "wind_direction": 337.5, "rain_total": 16.76}
    wh24 = S.readings(by_model("Fineoffset-WH24")[0])
    assert wh24["wind_gust"] == 2.24 and wh24["uv_index"] == 0.0 and wh24["lux"] == 0.0 and "uv" not in wh24      # "uv" is a raw value there
    assert S.readings({"model": "X", "temperature_F": 212.0, "rain_in": 1, "battery_mV": 3000, "temperature_2_C": 5.5, "humidity_1": 40,
                       "wind_avg_mi_h": 10, "flag": True, "bad": float("nan")}) == \
        {"temperature": 100.0, "rain_total": 25.4, "voltage": 3.0, "temperature_2": 5.5, "relative_humidity_1": 40.0, "wind_speed": 4.47}
    tire = S.readings(by_model("Toyota")[0])
    assert tire == {"tire_pressure": 253.38, "temperature": 29.0} and S.readings({"model": "T", "type": "TPMS", "pressure_PSI": 32})["tire_pressure"] == 220.63


def test_sensor_ids_and_names():
    assert S.sensor_id(by_model("Acurite-Tower")[0]) == "Acurite-Tower-B-9884"
    assert S.sensor_id(by_model("Ambientweather-F007TH")[0]) == "Ambientweather-F007TH-5-37"
    assert S.sensor_id(by_model("Toyota")[0]) == "Toyota-fb0a43e7" and S.sensor_id({"model": "A b/c", "id": "x y"}) == "A_b_c-x_y"
    assert S.sensor_names(by_model("Acurite-Tower")[0]) == ("Acurite-Tower B 9884", "ACUR")


def test_what_is_kept():
    tower, tire = by_model("Acurite-Tower")[0], by_model("Toyota")[0]
    assert S.keeps(tower) and not S.keeps(tire) and S.keeps(tire, tpms=True)           # tire pressure only when asked for
    assert S.keeps(tower, only=["acurite-tower"]) and S.keeps(tower, only=["Acurite-Tower-B-9884"]) and S.keeps(tower, only=["9884"])
    assert not S.keeps(tower, only=["Fineoffset-WH24"]) and not S.keeps({"id": 1, "temperature_C": 1})
    assert S.event_from_line('<14>1 2026-12-11T10:00:00Z host rtl_433 - - - {"model": "M", "id": 1}') == {"model": "M", "id": 1}
    assert S.event_from_line("\r\n") is None and S.event_from_line('{"time": "x"}') is None and S.event_from_line("SDR: No supported devices found.") is None


def test_sources():
    assert S.parse_conn("rtl433:sdr") == ("sdr", None)
    assert S.parse_conn("rtl433:http://10.0.0.5:8433") == ("http", "http://10.0.0.5:8433/stream")
    assert S.parse_conn("rtl433:http://10.0.0.5:8433/events") == ("http", "http://10.0.0.5:8433/events")
    assert S.parse_conn("rtl433:udp:1433") == ("udp", ("", 1433)) and S.parse_conn("rtl433:tcp:host:1433") == ("tcp", ("host", 1433))
    for bad in ("rtl433:udp:0", "rtl433:tcp:1433", "sdr:udp:1", "rtl433:ftp://x"):
        with pytest.raises(RadioError):
            S.parse_conn(bad)
    assert load("rtl433") is S.SensorsDriver


def stand_in(tmp_path, body):
    """A program standing in for rtl_433: prints what it is given, as the real one would."""
    p = tmp_path / "rtl_433"
    p.write_text("#!%s\nimport sys, time\n%s\n" % (sys.executable, body))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def collect(conn, until, options=None, seconds=10):
    events = []
    d = S.SensorsDriver(conn, lambda ev, data=None: events.append((ev, data)), options or {})
    d.start()
    end = time.time() + seconds
    while time.time() < end and not until(events):
        time.sleep(0.05)
    d.stop()
    return d, events


def facts(events, kind):
    return [f for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == kind]


def test_the_command_rfblur_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("RFBLUR_RTL433", "/opt/x/rtl_433")
    d = S.SensorsDriver("rtl433:sdr", lambda *a: None, {"frequency": "915M", "device": "00000002", "gain": "40", "ppm": -3})
    assert d.command() == ["/opt/x/rtl_433", "-F", "json", "-F", "log", "-M", "level", "-C", "si", "-f", "915M", "-d", ":00000002", "-g", "40", "-p", "-3"]
    assert S.SensorsDriver("rtl433:sdr", None, {"device": "1", "gain": "auto"}).command()[-2:] == ["-d", "1"]
    for bad in ({"frequency": "100M"}, {"device": "a b"}, {"gain": "loud"}, {"gain": "99"}, {"ppm": "x"}):
        with pytest.raises(RadioError):
            S.SensorsDriver("rtl433:sdr", None, bad).command()
    monkeypatch.delenv("RFBLUR_RTL433")
    monkeypatch.setattr(S.shutil, "which", lambda name: None)
    with pytest.raises(RadioError, match="not installed"):
        S.SensorsDriver("rtl433:sdr", None, {}).command()


def test_readings_from_rtl_433_run_here(tmp_path, monkeypatch):
    out = json.dumps(LINES)
    monkeypatch.setenv("RFBLUR_RTL433", stand_in(tmp_path, "print('Tuned to 433.920MHz.', flush=True)\nfor l in %s: print(l, flush=True)\ntime.sleep(30)" % out))
    want = {S.sensor_id(e) for e in EVENTS if e.get("type") != "TPMS"}
    d, ev = collect("rtl433:sdr", lambda e: len(facts(e, "metric")) >= len(want) and any(x == "status" and y["state"] == "connected" for x, y in e))
    metrics = facts(ev, "metric")
    ids = [m["node_id"] for m in metrics]
    assert len(ids) == len(set(ids)) == len(want) == 9          # each sensor once: its repeats within 5 minutes are not kept; no tire
    assert "Toyota-fb0a43e7" not in ids and "Fineoffset-WH24-191" in ids
    first = next(f for f in facts(ev, "node") if f["node_id"] == "Acurite-Tower-B-9884")
    assert first["long_name"] == "Acurite-Tower B 9884" and first["role"] == "sensor" and first["hw"] == "Acurite-Tower" and first["snr"] == 14.542
    assert all(data.get("nolog") for e, data in ev if e == "packet")
    assert "Tuned to 433.920MHz." in d.err                        # its own messages are kept for when something goes wrong


def test_every_and_only_and_tires(tmp_path, monkeypatch):
    d = S.SensorsDriver("rtl433:tcp:x:1", lambda *a: None, {"every_s": 60, "only": ["Toyota"], "tpms": True})
    got = []
    d.emit = lambda ev, data=None: got.append(data)
    d.kind, d.addr = S.parse_conn(d.conn)
    d.tpms, d.only, d.every, d.kept, d.named = True, ["Toyota"], 60, {}, {}
    for e in EVENTS:
        d.take(e, now=1000.0)
    d.take(by_model("Toyota")[0], now=1030.0)
    d.take(by_model("Toyota")[0], now=1061.0)
    assert [p["facts"][1]["values"]["tire_pressure"] for p in got] == [253.38, 253.38] and "long_name" not in got[1]["facts"][0]


def test_when_the_receiver_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("RFBLUR_RTL433", stand_in(tmp_path, "print('SDR: No supported devices found.', flush=True)\nsys.exit(2)"))
    d, ev = collect("rtl433:sdr", lambda e: any(x == "status" and y["state"] == "error" for x, y in e))
    err = next(y["error"] for x, y in ev if x == "status" and y["state"] == "error")
    assert err.startswith("No SDR receiver was found on this server.")
    assert S.trouble(["usb_claim_interface error -6"]).startswith("The SDR receiver is in use by another program")
    assert S.trouble(["something odd", ""]) == "something odd"


def test_from_rtl_433s_syslog_output():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    events = []
    d = S.SensorsDriver("rtl433:udp:%d" % port, lambda ev, data=None: events.append((ev, data)))
    d.start()
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    end = time.time() + 5
    while time.time() < end and not facts(events, "metric"):
        out.sendto(("<14>1 2026-12-11T10:00:00Z host rtl_433 - - - " + LINES[0]).encode(), ("127.0.0.1", port))
        time.sleep(0.2)
    d.stop()
    assert facts(events, "metric")[0]["values"]["temperature"] == 22.8


def test_from_rtl_433s_http_stream():
    class Page(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_GET(self):
            assert self.path == "/stream"
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
            self.wfile.write(b"\r\n" + LINES[7].encode() + b"\r\n"); self.wfile.flush()
            time.sleep(2)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        d, ev = collect("rtl433:http://127.0.0.1:%d" % srv.server_port, lambda e: facts(e, "metric"))
    finally:
        srv.shutdown()
    assert facts(ev, "metric")[0]["node_id"] == "Ambientweather-F007TH-5-37"


def test_from_json_lines_over_tcp():
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)

    def serve():
        c, _ = srv.accept()
        c.sendall(("\n".join(LINES[-2:]) + "\n").encode()); time.sleep(2); c.close()
    threading.Thread(target=serve, daemon=True).start()
    d, ev = collect("rtl433:tcp:127.0.0.1:%d" % srv.getsockname()[1], lambda e: facts(e, "metric"), {"tpms": True})
    srv.close()
    assert {m["node_id"] for m in facts(ev, "metric")} == {"Fineoffset-WH24-191", "Toyota-fb0a43e7"}
    with pytest.raises(RadioError):
        d.send_text("hello")


def test_a_reading_that_converts_to_infinity_is_dropped():
    """1e307 inHg became an infinite pressure, which broke the readings page."""
    out = S.readings({"model": "X", "id": 1, "pressure_inHg": 1e307, "temperature_C": 21.5})
    assert "barometric_pressure" not in out and out["temperature"] == 21.5
    assert "tire_pressure" not in S.readings({"model": "T", "type": "TPMS", "id": 2, "pressure_PSI": 1e308})


def test_a_source_that_drops_the_link_after_working_is_asked_again_at_once():
    """A network source that gives readings and then drops the link, again and again, is connected again after the
    short wait each time: the wait grew with every drop (to two minutes), though each connection had worked."""
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(5)
    accepted = []

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            accepted.append(time.time())
            try:
                c.sendall((LINES[-1] + "\n").encode()); time.sleep(0.1); c.close()
            except OSError:
                pass
    threading.Thread(target=serve, daemon=True).start()
    d, ev = collect("rtl433:tcp:127.0.0.1:%d" % srv.getsockname()[1], lambda e: len(accepted) >= 4, {"tpms": True}, seconds=12)
    srv.close()
    assert len(accepted) >= 4                              # 2 s apart; with the growing wait the fourth came after 14 s
    said = [x[1]["error"] for x in ev if x[0] == "status" and x[1]["state"] == "error"]
    assert len(said) >= 3 and all("in 2 s" in e for e in said)


def _states(ev):
    return [(x["state"], x["error"]) for k, x in ev if k == "status"]


def test_a_source_that_drops_the_link_is_back_within_seconds_over_many_drops(monkeypatch):
    monkeypatch.setattr(S, "RETRY_S", (0.2, 5), raising=False)
    src = DroppingSource((LINES[-1] + "\n").encode(), hold_s=0.2)
    ev = []
    d = S.SensorsDriver("rtl433:tcp:127.0.0.1:%d" % src.port, lambda kind, data=None: ev.append((kind, data)), {"tpms": True})
    d.start()
    try:
        assert wait_until(lambda: len(src.times) >= 9, 12), "only %d connections" % len(src.times)
    finally:
        d.stop()
        src.close()
    assert max(b - a for a, b in zip(src.times, src.times[1:])) < 1.5
    errors = [e for st, e in _states(ev) if st == "error"]
    assert errors and all(e.startswith("The source closed the connection. Trying again in ") for e in errors), errors


def test_a_source_that_takes_the_link_and_gives_nothing_is_tried_less_often_and_failures_are_in_plain_words(monkeypatch):
    """A link that was made but gave nothing is not a link that worked: the wait grows, as for one that cannot be reached."""
    ev, waits = [], []

    class Slow(S.Backoff):
        def next(self):
            waits.append(super().next())
            d.alive = len(waits) < 7
            return 0
    monkeypatch.setattr(S, "Backoff", Slow)
    src = DroppingSource(b"", hold_s=0.01)
    d = S.SensorsDriver("rtl433:tcp:127.0.0.1:%d" % src.port, lambda kind, data=None: ev.append((kind, data)), {})
    d.kind, d.addr = S.parse_conn(d.conn)
    d.alive, d.only, d.tpms, d.every, d.kept, d.named = True, [], False, 60, {}, {}
    d._run()
    src.close()
    for wait, most in zip(waits, (2, 4, 8, 16, 32, 60, 60)):
        assert most * 0.75 <= wait <= most, waits
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()      # nothing listens there
    d = S.SensorsDriver("rtl433:tcp:127.0.0.1:%d" % port, lambda kind, data=None: ev.append((kind, data)), {})
    d.kind, d.addr = S.parse_conn(d.conn)
    d.alive, waits[:] = True, []
    d._run()
    errors = [e for st, e in _states(ev) if st == "error"]
    assert [e for e in errors if e.startswith("The connection was refused. Trying again in ")] and not [e for e in errors if "Errno" in e or "Error" in e]
    assert [x["text"] for k, x in ev if k == "log" and "ConnectionRefusedError" in x["text"]]


def test_noise_cut_lines_and_very_long_lines_never_end_the_reading_and_the_next_reading_is_kept():
    line = (LINES[0] + "\n").encode()
    odd = [b'{"model": 5}\n', b'{"model": "X", "id": [1], "temperature_C": 1e999, "snr": 1e999}\n', b'{"model": "X", "id": {"a": 1}, "channel": null, "temperature_C": "warm"}\n',
           b'{"model": "' + b"M" * 70000 + b'", "temperature_C": 1}\n', b'[' * 100000 + b'\n', b'{"model": "Y", "id": 1, "temperature_C": 21.5, "snr": -1e300}\n']
    for seed in (1, 2):
        src = DroppingSource(b"".join(garbage(seed, line)) + b"\n" + b"".join(odd) + line, hold_s=5)
        d, ev = collect("rtl433:tcp:127.0.0.1:%d" % src.port, lambda e: [f for f in facts(e, "node") if f["node_id"] == S.sensor_id(EVENTS[0])])
        src.close()
        assert [f for f in facts(ev, "node") if f["node_id"] == S.sensor_id(EVENTS[0])], seed
        assert len(src.times) == 1 and not [e for st, e in _states(ev) if st == "error"]
        y = [f for f in facts(ev, "node") if f["node_id"] == "Y-1"]
        assert y and y[0]["snr"] is None                                            # a reading kept without a signal figure that cannot be


def test_a_page_that_sends_noise_is_read_again_and_the_next_reading_is_kept(monkeypatch):
    monkeypatch.setattr(S, "RETRY_S", (0.1, 1), raising=False)
    line = (LINES[0] + "\n").encode()
    bodies = [b"".join(garbage(5, line, big=30000)).replace(line.strip(), b"x"), b"", b"\xff\xfe" * 500]
    served = []

    class Stream(BaseHTTPRequestHandler):
        def do_GET(self):
            body = bodies[len(served)] if len(served) < len(bodies) else line
            served.append(1)
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), Stream)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    d, ev = collect("rtl433:http://127.0.0.1:%d/stream" % srv.server_port, lambda e: len(served) > len(bodies) and facts(e, "metric"), seconds=20)
    srv.shutdown()
    assert facts(ev, "metric") and len(served) > len(bodies)
    assert all(e.startswith("The source closed the connection. Trying again in ") for st, e in _states(ev) if st == "error")
