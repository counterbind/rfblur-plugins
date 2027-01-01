"""Weather radio alerts. multimon-output.txt is what multimon-ng 1.3.1 (Debian 13's package), run as rfblur runs it
(multimon-ng -q -c -a EAS -t raw -), printed for test audio of six SAME headers, each sent three times, and the end of
message three times."""
import calendar, os, socket, stat, sys, threading, time

import pytest
from rfdrv_same import same as W
from rfblur.drivers.base import RadioError
from conftest import DroppingSource, driver_class as load, garbage, wait_until

HERE = os.path.dirname(os.path.abspath(__file__))
OUTPUT = open(os.path.join(HERE, "multimon-output.txt")).read().splitlines()
NOW = calendar.timegm((2026, 12, 11, 19, 20, 0))                 # day 345 of 2026, 19:20 UTC


def test_reading_headers():
    h = W.parse_header(OUTPUT[0], NOW)
    assert h["originator"] == "WXR" and h["event"] == "TOR" and h["locations"] == ["029095", "029037"] and h["sender"] == "KEAX/NWS"
    assert h["issued"] == calendar.timegm((2026, 12, 10, 16, 0, 0)) and h["expires"] - h["issued"] == 1800
    assert W.parse_header(OUTPUT[2], NOW)["sender"] == "KXYZ/FM"                      # the sender is 8 characters, padded
    assert W.parse_header(OUTPUT[3], NOW)["expires"] - W.parse_header(OUTPUT[3], NOW)["issued"] == 6 * 3600
    assert [W.parse_header(l, NOW) for l in OUTPUT[6:]] == [None, None, None]          # the end of message
    assert W.parse_header("EAS (part): ZCZC-WXR-TOR-029095+0030-3441600-KEAX/NWS-", NOW) is None
    assert W.parse_header("ZCZC-WXR-TOR-029095+0030-3441600-KEAX/NWS-", NOW)["event"] == "TOR"
    # the year is the one that puts the day nearest now: day 365 seen on January 2nd is last year's
    assert W.issued("3652300", calendar.timegm((2027, 1, 2, 0, 0, 0))) == calendar.timegm((2026, 12, 31, 23, 0, 0))


def test_levels_and_what_rings():
    assert [W.level(e) for e in ("TOR", "CAE", "EVI", "FFA", "BLU", "SVS", "RWT", "DMO", "ADR", "QQW")] == \
        ["urgent", "urgent", "urgent", "attention", "attention", "info", "info", "info", "info", "urgent"]
    assert W.rings("TOR", "warnings") and not W.rings("FFA", "warnings") and W.rings("FFA", "watches")
    assert not W.rings("RWT", "watches") and W.rings("RWT", "all") and not W.rings("TOR", "none") and not W.rings("SVS", "watches")


def test_areas_in_words_and_kept():
    assert W.area_name("029095") == "Jackson County, MO" and W.area_name("129095") == "northwest Jackson County, MO"
    assert W.area_name("039000") == "all of Ohio" and W.area_name("000000") == "the whole country" and W.area_name("099999") == "area 099999"
    assert W.in_areas(["029095"], []) and W.in_areas(["029095", "029037"], ["029037"])
    assert W.in_areas(["129095"], ["029095"]) and W.in_areas(["029095"], ["129095"])       # a whole county and a part of it
    assert not W.in_areas(["129095"], ["929095"]) and W.in_areas(["029000"], ["029095"]) and W.in_areas(["000000"], ["039049"])
    assert not W.in_areas(["039049"], ["029095"])
    assert W.in_areas(["029095"], ["029000"]) and W.in_areas(["129095"], ["029000"]) and not W.in_areas(["039049"], ["029000"])     # a whole state kept
    assert W.in_areas(["039049"], ["000000"])                                                                                      # the whole country kept


def test_alerts_in_plain_words():
    title, text = W.describe(W.parse_header(OUTPUT[0], NOW), NOW)
    assert title == "Tornado Warning" and text.startswith("Tornado Warning for Jackson County, MO and Cass County, MO until ")
    assert text.endswith(". From the weather service (KEAX/NWS).")
    title, text = W.describe(W.parse_header(OUTPUT[1], NOW), NOW)
    assert text == "Required Weekly Test for Jackson County, MO, Cass County, MO and 3 more areas. From the weather service (KEAX/NWS)."
    assert W.describe(W.parse_header(OUTPUT[2], NOW), NOW)[1].startswith("Child Abduction Emergency for all of Ohio until ")
    assert "From civil authorities (KXYZ/FM)." in W.describe(W.parse_header(OUTPUT[2], NOW), NOW)[1]
    assert W.describe(W.parse_header("ZCZC-WXR-QQQ-029095+0030-3441600-KEAX/NWS-", NOW), NOW)[0] == "Alert code QQQ"


def test_sources():
    assert W.parse_conn("same:sdr") == ("sdr", None) and W.parse_conn("same:udp:7373") == ("udp", ("", 7373))
    assert W.parse_conn("same:tcp:10.1.2.3:7373") == ("tcp", ("10.1.2.3", 7373))
    for bad in ("same:udp:x", "same:tcp:7373", "rtl433:sdr"):
        with pytest.raises(RadioError):
            W.parse_conn(bad)
    assert load("same") is W.SameDriver


def stand_in(tmp_path, name, body):
    p = tmp_path / name
    p.write_text("#!%s\nimport sys, time\n%s\n" % (sys.executable, body))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def collect(conn, until, options=None, seconds=10):
    events = []
    d = W.SameDriver(conn, lambda ev, data=None: events.append((ev, data)), options or {})
    d.start()
    end = time.time() + seconds
    while time.time() < end and not until(events):
        time.sleep(0.05)
    d.stop()
    return d, events


def messages(events):
    return [f for ev, data in events if ev == "packet" for f in data["facts"] if f["fact"] == "message"]


def alerts(events):
    return [data for ev, data in events if ev == "alert"]


def test_the_commands_rfblur_runs(monkeypatch):
    monkeypatch.setenv("RFBLUR_RTL_FM", "/opt/x/rtl_fm")
    monkeypatch.setenv("RFBLUR_MULTIMON", "/opt/x/multimon-ng")
    radio, decoder = W.SameDriver("same:sdr", None, {"frequency": "162.400M", "device": ":00000002", "gain": "42.1", "ppm": 5}).commands()
    assert radio == ["/opt/x/rtl_fm", "-f", "162.400M", "-M", "fm", "-s", "22050", "-E", "dc", "-d", "00000002", "-g", "42.1", "-p", "5", "-"]
    assert decoder == ["/opt/x/multimon-ng", "-q", "-c", "-a", "EAS", "-t", "raw", "-"]
    for bad in ({"frequency": "146.52M"}, {"device": "x;y"}, {"gain": "max"}):
        with pytest.raises(RadioError):
            W.SameDriver("same:sdr", None, bad).commands()
    monkeypatch.delenv("RFBLUR_MULTIMON")
    monkeypatch.setattr(W.shutil, "which", lambda name: None)
    with pytest.raises(RadioError, match="multimon-ng is not installed"):
        W.SameDriver("same:sdr", None, {}).commands()
    with pytest.raises(RadioError, match="six-digit"):
        W.SameDriver("same:udp:7373", lambda *a: None, {"areas": ["29095"]}).start()


def test_alerts_from_the_programs_run_here(tmp_path, monkeypatch):
    # rtl_fm stands in by sending silence; multimon-ng by reading it and printing what the real one printed
    monkeypatch.setenv("RFBLUR_RTL_FM", stand_in(tmp_path, "rtl_fm", "while True:\n    sys.stdout.buffer.write(bytes(4410)); sys.stdout.flush(); time.sleep(0.1)"))
    monkeypatch.setenv("RFBLUR_MULTIMON", stand_in(tmp_path, "multimon-ng", "sys.stdin.buffer.read(100)\nfor l in %r: print(l, flush=True)\nfor l in %r: print(l, flush=True)\nwhile sys.stdin.buffer.read(4410): pass" % (OUTPUT, OUTPUT[:3])))
    d, ev = collect("same:sdr", lambda e: len(messages(e)) >= 6 and any(x == "status" and y["state"] == "connected" for x, y in e))
    said = messages(ev)
    assert len(said) == 6 and said[0]["from_id"] == "KEAX/NWS" and said[0]["channel"] == 0       # repeats are said once
    rang = alerts(ev)
    assert [a["title"] for a in rang] == ["Tornado Warning", "Child Abduction Emergency", "Flash Flood Watch", "Blue Alert"]
    assert [a["level"] for a in rang] == ["urgent", "urgent", "attention", "attention"] and rang[0]["kind"] == "same"
    pkt = next(data for e, data in ev if e == "packet")
    assert pkt["kind"] == "same" and pkt["info"]["header"].startswith("ZCZC-WXR-TOR-") and not pkt.get("nolog")
    assert any(f.get("long_name") == "KXYZ/FM" for e, data in ev if e == "packet" for f in data["facts"] if f["fact"] == "node")
    assert d.channels()[0]["name"] == "Alerts"
    with pytest.raises(RadioError):
        d.send_text("x")


def test_only_some_areas_and_rings(tmp_path):
    d = W.SameDriver("same:udp:1", lambda *a: None, {"areas": ["029095"], "ring": "warnings"})
    got = []
    d.emit = lambda ev, data=None: got.append((ev, data))
    d.kind, d.addr, d.areas, d.ring, d.seen, d.named = "udp", ("", 1), ["029095"], "warnings", {}, set()
    for line in OUTPUT:
        d.take(line, NOW)
    said = [f["text"].split(" for ")[0] for e, data in got if e == "packet" for f in data["facts"] if f["fact"] == "message"]
    assert said == ["Tornado Warning", "Required Weekly Test", "Flash Flood Watch", "Severe Weather Statement"]   # not Ohio's
    assert [data["title"] for e, data in got if e == "alert"] == ["Tornado Warning"]


def test_when_the_receiver_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("RFBLUR_RTL_FM", stand_in(tmp_path, "rtl_fm", "print('No supported devices found.', file=sys.stderr, flush=True)\nsys.exit(1)"))
    monkeypatch.setenv("RFBLUR_MULTIMON", stand_in(tmp_path, "multimon-ng", "sys.stdin.buffer.read()"))
    d, ev = collect("same:sdr", lambda e: any(x == "status" and y["state"] == "error" for x, y in e))
    err = next(y["error"] for x, y in ev if x == "status" and y["state"] == "error")
    assert err.startswith("No SDR receiver was found on this server.")


def test_from_lines_over_udp_and_tcp():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    events = []
    d = W.SameDriver("same:udp:%d" % port, lambda ev, data=None: events.append((ev, data)))
    d.start()
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    end = time.time() + 5
    while time.time() < end and not messages(events):
        out.sendto((OUTPUT[0] + "\n").encode(), ("127.0.0.1", port))
        time.sleep(0.2)
    d.stop()
    assert len(messages(events)) == 1 and alerts(events)[0]["title"] == "Tornado Warning"

    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)

    def serve():
        c, _ = srv.accept()
        c.sendall(("\n".join(OUTPUT) + "\n").encode()); time.sleep(2); c.close()
    threading.Thread(target=serve, daemon=True).start()
    d, ev = collect("same:tcp:127.0.0.1:%d" % srv.getsockname()[1], lambda e: len(messages(e)) >= 6, {"ring": "none"})
    srv.close()
    assert len(messages(ev)) == 6 and not alerts(ev)


def test_distinct_alerts_with_the_same_event_and_sender_are_each_raised():
    """One alert is one whole header: its three bursts, multimon-ng's confirmations and a station's later repeats of the
    same header are one alert. Alerts that differ in any field of the header - issue time, areas, how long valid - are
    separate alerts, even with the same event from the same sender; before, two headers that differed only in how long
    they were valid were taken for one."""
    d = W.SameDriver("same:udp:1", lambda *a: None, {})
    got = []
    d.emit = lambda ev, data=None: got.append((ev, data))
    d.kind, d.addr, d.areas, d.ring, d.seen, d.named = "udp", ("", 1), [], "watches", {}, set()
    base = "ZCZC-WXR-SVR-050023-050007+%s-%s-KBTV/NWS-"
    headers = [base % ("0030", "3451900"),
               base % ("0100", "3451900"),                                         # how long valid differs
               base % ("0030", "3451901"),                                         # issued a minute later
               "ZCZC-WXR-SVR-050023+0030-3451900-KBTV/NWS-",                       # other areas
               "ZCZC-CIV-SVR-050023-050007+0030-3451900-KBTV/NWS-",                # another originator
               base.replace("KBTV/NWS", "KGYX/NWS") % ("0030", "3451900")]         # another sender: another node
    for h in headers:
        for line in ("EAS (part): " + h, "EAS: " + h, "EAS: " + h, "EAS: NNNN", "EAS: NNNN", "EAS: NNNN"):
            d.take(line, NOW)
    for line in ("EAS: " + headers[0], "EAS: " + headers[2]):                      # a station repeats two of them later
        d.take(line, NOW + 600)
    rang = [data for e, data in got if e == "alert"]
    assert len(rang) == len(headers) and len({a["key"] for a in rang}) == len(headers)
    # each alert's message says when its station issued it (the header's own time), beside when it was heard
    said = [(data["t"], f["t_sent"]) for e, data in got if e == "packet" for f in data["facts"] if f["fact"] == "message"]
    issued_at = calendar.timegm((2026, 12, 11, 19, 0, 0))
    assert len(said) == len(headers) and all(t == NOW for t, _ in said) and sorted({s for _, s in said}) == [issued_at, issued_at + 60]
    assert all(a["title"] == "Severe Thunderstorm Warning" for a in rang)
    assert sum(1 for a in rang if a["node_id"] == "KBTV/NWS") == 5


def test_a_flood_of_distinct_alerts_is_taken_at_speed_and_the_memory_of_them_is_bounded():
    """What is remembered so that a repeat is said once is tidied once a minute and capped, not searched whole on every
    line: before, a source sending many distinct headers made every line cost a pass over all of them, the driver fell
    behind its source and alerts were lost on the way."""
    import time as _t
    d = W.SameDriver("same:udp:1", lambda *a: None, {})
    got = []
    d.emit = lambda ev, data=None: got.append(ev)
    d.kind, d.addr, d.areas, d.ring, d.seen, d.named = "udp", ("", 1), [], "all", {}, set()
    began = _t.time()
    n = 30000
    for i in range(n):
        d.take("EAS: ZCZC-WXR-RWT-050023+0030-%03d%02d%02d-KBTV/NWS-" % (1 + i // 1440 % 365, i // 60 % 24, i % 60), NOW)
    assert _t.time() - began < 20
    assert got.count("alert") == n and len(d.seen) <= W.SEEN_MOST
    last = "EAS: ZCZC-WXR-RWT-050023+0030-%03d%02d%02d-KBTV/NWS-" % (1 + (n - 1) // 1440 % 365, (n - 1) // 60 % 24, (n - 1) % 60)
    d.take(last, NOW + 30)                                 # a repeat of a recent one is still said once
    assert got.count("alert") == n


def _states(ev):
    return [(x["state"], x["error"]) for k, x in ev if k == "status"]


def test_a_source_that_drops_the_link_now_and_then_is_back_within_seconds_every_time(monkeypatch):
    """The wait before the next try doubled at every drop, to two minutes, and was short again only after a link that
    had held for two minutes: a source that dropped the link now and then was mostly not being read."""
    monkeypatch.setattr(W, "RETRY_S", (0.2, 5), raising=False)
    src = DroppingSource(lambda n: (OUTPUT[(n - 1) % 6] + "\n").encode(), hold_s=0.2)
    ev = []
    d = W.SameDriver("same:tcp:127.0.0.1:%d" % src.port, lambda kind, data=None: ev.append((kind, data)), {})
    d.start()
    try:
        assert wait_until(lambda: len(src.times) >= 9, 12), "only %d connections" % len(src.times)
    finally:
        d.stop()
        src.close()
    gaps = [b - a for a, b in zip(src.times, src.times[1:])][:8]
    assert max(gaps) < 1.5, gaps
    assert len(messages(ev)) == 6                                                 # every session was read; a repeat is said once
    errors = [e for st, e in _states(ev) if st == "error"]
    assert errors and all(e.startswith("The source closed the connection. Trying again in ") for e in errors), errors


def test_a_source_that_cannot_be_reached_is_tried_less_and_less_often_up_to_a_minute_and_the_reason_is_in_plain_words(monkeypatch):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()      # nothing listens there
    ev, waits = [], []
    d = W.SameDriver("same:tcp:127.0.0.1:%d" % port, lambda kind, data=None: ev.append((kind, data)), {})
    d.kind, d.addr = W.parse_conn(d.conn)
    d.alive = True

    class Slow(W.Backoff):
        def next(self):
            waits.append(super().next())
            d.alive = len(waits) < 9
            return 0
    monkeypatch.setattr(W, "Backoff", Slow)
    d._run()
    for wait, most in zip(waits, (2, 4, 8, 16, 32, 60, 60, 60, 60)):
        assert most * 0.75 <= wait <= most, waits
    errors = [e for st, e in _states(ev) if st == "error"]
    assert errors and all(e.startswith("The connection was refused. Trying again in ") for e in errors), errors
    logs = [x["text"] for k, x in ev if k == "log"]
    assert len(logs) == 1 and "ConnectionRefusedError" in logs[0]


def test_noise_cut_lines_and_very_long_lines_never_end_the_reading_and_the_next_alert_is_read():
    line = (OUTPUT[0] + "\n").encode()
    for seed in (1, 2, 3):
        src = DroppingSource(b"".join(garbage(seed, line)).replace(b"ZCZC", b"ZCZ") + b"\n" + line, hold_s=5)
        d, ev = collect("same:tcp:127.0.0.1:%d" % src.port, lambda e: messages(e))
        src.close()
        assert len(messages(ev)) == 1 and alerts(ev)[0]["title"] == "Tornado Warning", seed
        assert len(src.times) == 1 and not [e for st, e in _states(ev) if st == "error"]
    # the same by UDP, and a header whose numbers cannot be (day 999, 99 hours): read or skipped, never the end of the reading
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    ev = []
    d = W.SameDriver("same:udp:%d" % port, lambda kind, data=None: ev.append((kind, data)), {})
    d.start()
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        for piece in garbage(4, line, big=60000) + [b"ZCZC-WXR-TOR-029095+9999-9999999-KEAX/NWS-\n", b"ZCZC-WXR-TOR-029095+0030-0000000-KEAX/NWS-\n"]:
            for at in range(0, len(piece), 60000):
                out.sendto(piece[at:at + 60000], ("127.0.0.1", port))
        end = time.time() + 5
        while time.time() < end and not [m for m in messages(ev) if "Jackson" in m["text"] and m["t_sent"] == W.parse_header(OUTPUT[0])["issued"]]:
            out.sendto(line, ("127.0.0.1", port))
            time.sleep(0.1)
    finally:
        d.stop()
    assert [m for m in messages(ev) if m["t_sent"] == W.parse_header(OUTPUT[0])["issued"]] and d.error == "" and not [e for st, e in _states(ev) if st == "error"]
