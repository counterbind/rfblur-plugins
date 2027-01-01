"""SMS: texts left on the modem are not taken in again after a restart; a group send that fails part way. A stand-in
for mmcli only (the one the other tests use): no modem, nothing sent."""
import calendar, json, os, sys, time
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tests"))
from test_gateways import modem, wait, facts                                            # noqa: E402,F401  (the stand-in modem fixture)
from rfdrv_sms.sms_driver import SmsDriver, stamp_time                                             # noqa: E402


def run(opts):
    events = []
    d = SmsDriver("sms:mm", lambda ev, data=None: events.append((ev, data)), opts)
    d.start()
    return d, events


def test_texts_left_on_the_modem_do_not_come_in_again_after_a_restart(modem, monkeypatch):
    monkeypatch.setenv("RFBLUR_DATA", str(modem / "data"))
    d, events = run({})
    try:
        assert wait(lambda: len([1 for ev, _ in events if ev == "packet"]) == 2, 10)
        assert wait(lambda: (modem / "data" / "drivers").is_dir() and any((modem / "data" / "drivers").iterdir()))      # written at the end of the round
    finally:
        d.stop()
    pkts = [data for ev, data in events if ev == "packet"]
    assert all(p["packet_id"] for p in pkts)
    kept = json.loads(next((modem / "data" / "drivers").iterdir()).read_text())
    assert len(kept["read"]) == 2 and "are you ok" not in json.dumps(kept)                  # only hashes: no numbers or words in the file
    box = json.loads((modem / "box.json").read_text())                                      # one new text arrives while it is down
    box["/org/freedesktop/ModemManager1/SMS/9"] = {"content": {"number": "+15550123", "text": "new one"}, "properties": {"state": "received", "timestamp": "2026-12-12T10:00:00+00"}}
    (modem / "box.json").write_text(json.dumps(box))
    d, events = run({})
    try:
        assert wait(lambda: any(ev == "packet" for ev, _ in events), 10)
        time.sleep(1)
        texts = [f["text"] for ev, data in events if ev == "packet" for f in facts(data, "message")]
        assert texts == ["new one"]                                                         # the two read before are not taken in again
        sent = [f["t_sent"] for ev, data in events if ev == "packet" for f in facts(data, "message")]
        assert sent == [calendar.timegm((2026, 12, 12, 10, 0, 0))]                          # the text's own time goes with it
    finally:
        d.stop()


def test_a_group_send_that_fails_part_way_says_who_was_missed(modem):
    d, events = run({"allow": ["+15550123", "+15550456", "+15550789"], "group": True})
    try:
        assert wait(lambda: d.state == "connected", 10)
        real = d._one
        def one(text, n):
            if n == "+15550456":
                from rfblur.drivers.base import RadioError
                raise RadioError("The modem tool did not answer in time.")
            return real(text, n)
        d._one = one
        out = d.send_text("moving to camp 2", channel=0)
        assert out["ack"].startswith("failed: not sent to +15550456") and "other 2 numbers" in out["ack"]
        made = [json.loads(x)[2] for x in (modem / "calls.log").read_text().splitlines() if "--messaging-create-sms=" in x]
        assert [x.split("number=")[1] for x in made] == ["'+15550123'", "'+15550789'"]      # the rest still got it, once each
    finally:
        d.stop()


def test_an_odd_answer_from_the_modem_tool_does_not_stop_reading(modem, monkeypatch):
    """One text whose answer has the wrong shape (content a list, properties a word) is skipped; the texts after it
    still come in, and the reading never stops by itself."""
    monkeypatch.setenv("RFBLUR_DATA", str(modem / "data"))
    box = json.loads((modem / "box.json").read_text())
    box["/org/freedesktop/ModemManager1/SMS/7"] = {"content": [1, 2], "properties": "x"}
    (modem / "box.json").write_text(json.dumps(box))
    d, events = run({})
    try:
        assert wait(lambda: len([1 for ev, _ in events if ev == "packet"]) >= 2, 10)
        box = json.loads((modem / "box.json").read_text())
        box["/org/freedesktop/ModemManager1/SMS/8"] = {"content": {"number": "+15550199", "text": "after the odd one"}, "properties": {"state": "received", "timestamp": "2026-12-15T10:00:00+00"}}
        (modem / "box.json").write_text(json.dumps(box))
        assert wait(lambda: any(f["text"] == "after the odd one" for ev, data in events if ev == "packet" for f in facts(data, "message")), 20)
    finally:
        d.stop()


def test_the_time_a_text_carries():
    """The service centre's time stamp, in the forms modems give it; no time or no zone is no time."""
    at = calendar.timegm((2026, 3, 1, 15, 2, 0))
    for stamp in ("2026-03-01T10:02:00-05:00", "2026-03-01T10:02:00-05", "2026-03-01T10:02:00-0500", "2026-03-01T15:02:00Z", "2026-03-01T15:02:00+00",
                  "2026-03-01T20:32:00+05:30", "2026-03-01T15:02:00.250+00:00", " 260301100200-20 "):
        assert stamp_time(stamp) == at, stamp
    for odd in (None, "", "--", "2026-03-01T10:02:00", "2026-13-41T10:02:00+00", "yesterday", 5, {"t": 1}):
        assert stamp_time(odd) is None, odd


def test_a_modem_tool_that_prints_noise_or_cannot_be_run_is_said_in_plain_words_and_texts_are_read_again_after(modem, monkeypatch):
    """The status showed the error as it came ("Reading the modem failed ('NoneType' object ...); trying again.", or
    the whole command line of a tool that timed out). Now a short sentence, with the technical text in the log; and
    whatever the tool prints, the reading goes on."""
    import stat
    import rfdrv_sms.sms_driver as S
    from test_gateways import FAKE_MMCLI
    from rfblur.drivers.base import RadioError
    monkeypatch.setattr(S, "POLL_S", 1)
    tool = modem / "mmcli"
    box = json.loads((modem / "box.json").read_text())
    box.update({"/org/freedesktop/ModemManager1/SMS/20": 5, "/org/freedesktop/ModemManager1/SMS/21": {"content": [], "properties": "x"},
                "/org/freedesktop/ModemManager1/SMS/22": {"content": {"number": 15550123, "text": {"a": 1}}, "properties": {"state": "received", "timestamp": 1e999}},
                "/org/freedesktop/ModemManager1/SMS/23": {"content": {"number": "+15550123", "text": "x" * 100000}, "properties": {"state": "received", "timestamp": "9999-99-99T99:99:99+99"}},
                "/org/freedesktop/ModemManager1/SMS/24": {"content": {"number": "+15550123", "text": "odd time"}, "properties": {"state": "received", "timestamp": "991399256199+99"}}})
    (modem / "box.json").write_text(json.dumps(box))
    d, events = run({})
    try:
        texts = lambda: [f["text"] for ev, data in events if ev == "packet" for f in facts(data, "message")]
        assert wait(lambda: "odd time" in texts(), 15) and d.state == "connected"                # the odd ones read or skipped, the rest kept
        assert len(texts()) == 4 and max(len(t) for t in texts()) == 1600
        assert all(f["t_sent"] is None for ev, data in events if ev == "packet" for f in facts(data, "message"))
        for noise in ("import sys, os; sys.stdout.buffer.write(os.urandom(5000))", "print('[' * 100000)", "print('{\"modem-list\": 5}')", "print('null')",
                      "print('{\"modem.messaging.sms\": [5, null, \"/x/SMS/1\"], \"modem-list\": [\"/org/freedesktop/ModemManager1/Modem/0\"], \"sms\": [1]}')"):
            tool.write_text("#!%s\n%s\n" % (sys.executable, noise))
            assert wait(lambda: d.state == "error" or noise.startswith("print('{\"modem.m"), 15), noise
            assert "Error" not in d.error and "object" not in d.error and "[" not in d.error, d.error
        tool.write_text("#!/bin/sh\nsleep 30\n")
        real = d._mm
        monkeypatch.setattr(d, "_mm", lambda *a, timeout=25: real(*a, timeout=0.3))
        assert wait(lambda: d.error == "The modem tool did not answer in time.", 15), d.error
        tool.chmod(0o600)                                                                     # it cannot be run at all
        assert wait(lambda: d.error == "The modem tool could not be run.", 15), d.error
        assert [x["text"] for ev, x in events if ev == "log" and "PermissionError" in x["text"]]
        with pytest.raises(RadioError):
            d.send_text("hello", peer="+15550123")
        tool.write_text(FAKE_MMCLI)
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
        box["/org/freedesktop/ModemManager1/SMS/30"] = {"content": {"number": "+15550123", "text": "after the noise"}, "properties": {"state": "received"}}
        (modem / "box.json").write_text(json.dumps(box))
        assert wait(lambda: "after the noise" in texts(), 15) and wait(lambda: d.state == "connected", 5)
    finally:
        d.stop()
