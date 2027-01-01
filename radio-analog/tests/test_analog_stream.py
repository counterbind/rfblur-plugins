"""Analog radio fed by a stream rfblur opened (analog:stream:fd:N): 16-bit 8 kHz mono sound both ways over the one descriptor it is given, in place
of the sound card. Sending sound is pressing the key and stopping is letting go: the device's own program does the keying. A socketpair stands in."""
import array, base64, math, socket, threading, time

import pytest
from rfdrv_analog import analog as A
from rfblur.drivers.base import RadioError
from conftest import wait_until

TONE = array.array("h", (int(9000 * math.sin(2 * math.pi * 440 * i / 8000)) for i in range(2560))).tobytes()
B64 = lambda b: base64.b64encode(b).decode()


@pytest.fixture(autouse=True)
def fresh_descriptors():
    A._FDS_TAKEN.clear()
    yield
    A._FDS_TAKEN.clear()                                    # the next test may be given the same descriptor number by the system


def start(**opts):
    a, b = socket.socketpair()
    A._FDS_TAKEN.clear()
    ev = []
    d = A.AnalogDriver("analog:stream:fd:%d" % b.detach(), lambda kind, data=None: ev.append((kind, data)), dict({"companion_input": True}, **opts))
    d.start()
    return d, ev, a


def drain(far, seconds):
    """everything that arrives in the time given"""
    far.settimeout(0.05)
    got, end = bytearray(), time.time() + seconds
    while time.time() < end:
        try:
            data = far.recv(65536)
        except socket.timeout:
            continue
        if not data:
            break
        got += data
    return bytes(got)


def test_the_connection_is_read_as_a_descriptor_and_other_stream_words_are_refused():
    got = A.parse_conn("analog:stream:fd:9")
    assert got == 9 and isinstance(got, A.Fd)
    assert A.parse_conn("analog:plughw:1,0") == "plughw:1,0" and A.parse_conn("analog:standin") == "standin"
    for bad in ("analog:stream", "analog:stream:", "analog:stream:fd:", "analog:stream:fd:x", "analog:stream:host:1", "analog:stream:fd:3:4", "analog:stream:fd:1,2"):
        with pytest.raises(RadioError):
            A.parse_conn(bad)


def test_sound_that_arrives_is_heard_and_a_piece_cut_in_the_middle_of_a_sample_is_joined():
    d, ev, far = start(squelch=5)
    try:
        far.sendall(TONE[:1001])
        time.sleep(0.1)
        far.sendall(TONE[1001:])
        assert wait_until(lambda: sum(len(base64.b64decode(x["pcm"])) for k, x in ev if k == "ptt") >= len(TONE), 5)
        heard = b"".join(base64.b64decode(x["pcm"]) for k, x in ev if k == "ptt")
        assert heard == TONE
        assert [1 for k, x in ev if k == "packet" and x["dir"] == "rx" and x["kind"] == "voice"]
    finally:
        d.stop()
        far.close()


def test_quiet_sound_is_not_heard():
    d, ev, far = start()
    try:
        far.sendall(b"\x00\x00" * 5120)
        time.sleep(0.8)
        assert not [1 for k, x in ev if k == "ptt"]
    finally:
        d.stop()
        far.close()


def test_nothing_is_sent_until_the_license_is_ticked():
    d, ev, far = start()
    try:
        for job in (lambda: d.ptt_begin(), lambda: d.send_text("de W1AW")):
            with pytest.raises(RadioError, match="confirmed as yours"):
                job()
        assert drain(far, 0.5) == b""
    finally:
        d.stop()
        far.close()


def test_talking_sends_the_sound_and_letting_go_stops_sending_at_once():
    d, ev, far = start(licensed=True, tx_delay_ms=100, tail_ms=500)
    try:
        s = d.ptt_begin()["session"]
        d.ptt_audio(B64(TONE), s)
        first = drain(far, 0.8)
        assert TONE in first                                              # the sound as it was given
        assert first.index(TONE) >= 1600 and set(first[:first.index(TONE)]) == {0}      # the lead-in is quiet (no tail is added)
        d.ptt_end(s)
        after = drain(far, 1.0)
        assert after == b"", len(after)                                   # not a byte, and no tail, after the end
        assert not d.tx and d.keyer.on is False
        with pytest.raises(RadioError, match="ended"):
            d.ptt_audio(B64(TONE), s)
    finally:
        d.stop()
        far.close()


def test_while_the_key_is_held_quiet_goes_on_so_that_the_key_is_not_let_go_in_a_pause():
    d, ev, far = start(licensed=True, tx_delay_ms=0)
    try:
        s = d.ptt_begin()["session"]
        got = drain(far, 1.2)                                             # the person says nothing for a second
        assert 0.9 * 16000 <= len(got) <= 1.5 * 16000, len(got)           # about the speed of sound, never faster
        assert set(got) == {0}
        d.ptt_end(s)
    finally:
        d.stop()
        far.close()


def test_a_spoken_clip_goes_out_at_the_speed_of_sound_and_to_its_end():
    d, ev, far = start(licensed=True, tx_delay_ms=0)
    box = bytearray()
    def take():
        far.settimeout(0.05)
        end = time.time() + 6
        while time.time() < end:
            try:
                box.extend(far.recv(65536))
            except socket.timeout:
                pass
            except OSError:
                return
    threading.Thread(target=take, daemon=True).start()                   # the device takes what comes
    try:
        t = time.time()
        d._send_clip(TONE * 9)                                            # 2.88 s
        took = time.time() - t
        time.sleep(0.3)
        got = bytes(box)
        assert got.startswith(TONE) and len(got) == len(TONE) * 9 and 2.3 <= took <= 4.0, (len(got), took)
        assert not d.tx
    finally:
        d.stop()
        far.close()


def test_the_longest_transmission_is_kept_below_the_devices_own_limit():
    d, ev, far = start(licensed=True)
    try:
        assert d.max_tx <= 55
    finally:
        d.stop()
        far.close()


def test_the_end_of_the_stream_lets_go_and_ends_the_work_and_nothing_is_connected(monkeypatch):
    def no(*a, **k):
        raise AssertionError("a connection was tried")
    monkeypatch.setattr(socket, "create_connection", no)
    d, ev, far = start(licensed=True)
    try:
        d.ptt_begin()
        assert d.tx
        far.close()
        assert wait_until(lambda: d.state == "error" and not d.tx, 5)
        err = [x["error"] for k, x in ev if k == "status" and x.get("state") == "error"][-1]
        assert "stream" in err.lower()
        with pytest.raises(RadioError):
            d.ptt_begin()
    finally:
        d.stop()


def test_stopping_the_driver_stops_sending():
    d, ev, far = start(licensed=True, tx_delay_ms=0)
    try:
        d.ptt_begin()
        drain(far, 0.2)
        d.stop()
        assert drain(far, 0.5) == b""
    finally:
        far.close()


# ---- the key must come up and go down when asked, however the far side behaves
def taker(far, seconds=40, pace=True):
    """the device side: takes sound at the speed of sound (as rfbind's player does); `stall` makes it stop reading for a while"""
    box = {"bytes": bytearray(), "stall": False, "after": 0, "ended": False}

    def run():
        far.settimeout(0.05)
        end = time.time() + seconds
        while time.time() < end:
            if box["stall"]:
                time.sleep(0.02)
                continue
            try:
                x = far.recv(640)
            except socket.timeout:
                continue
            except OSError:
                return
            if not x:
                return
            box["bytes"] += x
            if box["ended"]:
                box["after"] += len(x)
            if pace:
                time.sleep(len(x) / 16000.0)
    threading.Thread(target=run, daemon=True).start()
    return box


def test_a_clip_longer_than_a_couple_of_seconds_goes_out_with_the_default_transmit_delay():
    d, ev, far = start(licensed=True)                                     # the default delay is 250 ms
    box = taker(far)
    try:
        t = time.time()
        d._send_clip(b"\x10\x00" * 40000)                                 # 5 s
        assert 4.5 <= time.time() - t <= 8.0
        time.sleep(0.3)
        assert len(box["bytes"]) >= 80000 and not d.tx
    finally:
        d.stop()
        far.close()


def test_stopping_cuts_into_a_clip_that_is_being_sent_and_nothing_much_follows():
    d, ev, far = start(licensed=True, tx_delay_ms=0)
    box = taker(far)
    out = {}
    t = threading.Thread(target=lambda: out.update(r=_try(lambda: d._send_clip(b"\x10\x00" * 80000))))      # 10 s
    t.start()
    try:
        time.sleep(1.0)
        t0 = time.time()
        d.stop()
        assert time.time() - t0 < 1.0
        box["ended"] = True
        t.join(3)
        assert not t.is_alive(), "the clip went on after stop"
        time.sleep(0.6)
        assert box["after"] <= 6000, box["after"]
    finally:
        far.close()


def _try(f):
    try:
        return f()
    except Exception as e:
        return e


def test_letting_go_does_not_wait_for_a_far_side_that_has_stopped_reading_and_only_a_moment_of_sound_follows():
    d, ev, far = start(licensed=True, tx_delay_ms=0)
    box = taker(far)
    try:
        s = d.ptt_begin()["session"]
        time.sleep(1.0)
        box["stall"] = True
        time.sleep(3.0)                                                   # the quiet goes on being made; the far side does not take it
        t = time.time()
        d.ptt_end(s)
        took = time.time() - t
        assert took < 0.3, took
        box["ended"] = True
        box["stall"] = False
        time.sleep(2.0)
        assert box["after"] <= 5000, "%.2f s of sound came after the end" % (box["after"] / 16000.0)
    finally:
        d.stop()
        far.close()


def test_the_driver_ending_while_keyed_with_a_stalled_far_side_leaves_no_tail():
    d, ev, far = start(licensed=True, tx_delay_ms=0)
    box = taker(far)
    try:
        d.ptt_begin()
        time.sleep(0.5)
        box["stall"] = True
        time.sleep(3.0)
        t = time.time()
        d.stop()
        assert time.time() - t < 1.0
        box["ended"] = True
        box["stall"] = False
        time.sleep(1.5)
        assert box["after"] <= 5000, box["after"]
    finally:
        far.close()


def test_the_time_limit_fires_by_itself_even_when_the_far_side_has_stalled(monkeypatch):
    d, ev, far = start(licensed=True, tx_delay_ms=0, max_tx_s=60)
    box = taker(far)
    try:
        d.max_tx = 0.3                                                    # the guard's own cap (the setting only clamps to 5 s or more)
        s = d.ptt_begin()["session"]
        box["stall"] = True
        t = time.time()
        assert wait_until(lambda: d.tx is None, 6), "the guard did not let go"
        assert time.time() - t < 4.0
        assert d.keyer.on is False and any("time limit" in str(x) for k, x in ev if k == "log")
    finally:
        d.stop()
        far.close()


class Choppy:
    """a socket that takes a few bytes at a time and says 'not now' now and then"""
    def __init__(self, real):
        self.real, self.n = real, 0

    def send(self, data, *a):
        self.n += 1
        if self.n % 5 == 0:
            raise BlockingIOError()
        return self.real.send(bytes(data)[:61], *a)

    def sendall(self, data):
        raise AssertionError("sendall can wait for ever")

    def __getattr__(self, name):
        return getattr(self.real, name)


def test_only_whole_samples_go_out_whatever_a_partial_send_does():
    d, ev, far = start(licensed=True, tx_delay_ms=0)
    box = taker(far, pace=False)
    try:
        d.audio.sock = Choppy(d.audio.sock)
        s = d.ptt_begin()["session"]
        for i in range(3):
            d.ptt_audio(B64(TONE), s)
            time.sleep(0.32)
        d.ptt_end(s)
        time.sleep(0.5)
        got = bytes(box["bytes"])
        assert len(got) % 2 == 0
        assert TONE in got and got.index(TONE) % 2 == 0, "the sound is shifted by a byte"
    finally:
        d.stop()
        far.close()


def test_when_core_says_nothing_reaches_the_device_nothing_is_sent_and_nothing_is_called_sent():
    d, ev, far = start(licensed=True, companion_input=False)
    try:
        assert d.ptt_check()["ok"] is False and "Transmitting is not allowed for this device." in d.ptt_check()["why"]
        for job in (lambda: d.ptt_begin(), lambda: d.send_text("de W1AW"), lambda: d.ptt_audio(B64(TONE))):
            with pytest.raises(RadioError, match="Transmitting is not allowed for this device."):
                job()
        assert drain(far, 0.5) == b"" and d.tx is None
    finally:
        d.stop()
        far.close()


def test_a_stream_with_no_word_from_core_is_treated_as_not_allowed():
    a, b = socket.socketpair()
    d = A.AnalogDriver("analog:stream:fd:%d" % b.detach(), lambda *x: None, {"licensed": True})
    d.start()
    try:
        with pytest.raises(RadioError, match="not allowed"):
            d.ptt_begin()
    finally:
        d.stop()
        a.close()


def test_the_devices_own_longest_transmission_is_respected_with_a_margin():
    for longest, want in ((60, 55), (30, 25), (10, 5), (5, 4), (None, 55)):
        d, ev, far = start(licensed=True, **({} if longest is None else {"device_longest_s": longest}))
        try:
            assert d.max_tx == want, (longest, d.max_tx)
        finally:
            d.stop()
            far.close()
    d, ev, far = start(licensed=True, device_longest_s=30, max_tx_s=20)
    try:
        assert d.max_tx == 20                                             # the person's own lower limit still holds
    finally:
        d.stop()
        far.close()


# ---- last pass
def test_a_half_sample_owed_at_release_does_not_become_the_start_of_the_next_transmission():
    d, ev, far = start(licensed=True, tx_delay_ms=0)
    real = d.audio.sock
    mode = ["odd"]

    class Half:
        def fileno(self):
            return real.fileno()

        def send(self, piece, flags=0):
            if mode[0] == "odd":
                real.sendall(piece[:639])
                mode[0] = "block"
                return 639
            if mode[0] == "block":
                return 0
            real.sendall(piece)
            return len(piece)

        def __getattr__(self, n):
            return getattr(real, n)
    d.audio.sock = Half()
    try:
        s = d.ptt_begin()["session"]
        time.sleep(0.5)
        d.ptt_end(s)
        assert d.audio.owe == b""
        far.settimeout(0.3)
        time.sleep(0.2)
        far.recv(65536)
        mode[0] = "ok"
        time.sleep(1.0)
        pcm = b"\x34\x12" * 800
        s = d.ptt_begin()["session"]
        d.ptt_audio(B64(pcm), s)
        time.sleep(0.3)
        d.ptt_end(s)
        nxt = far.recv(65536)
        assert nxt[:2] == b"\x00\x00" or nxt.find(pcm[:40]) % 2 == 0, nxt[:6]
        assert len(nxt) % 2 == 0 and nxt.find(pcm[:40]) % 2 == 0
    finally:
        d.stop()
        far.close()


def test_a_clip_that_did_not_all_go_out_is_not_called_sent():
    d, ev, far = start(licensed=True, tx_delay_ms=0)                       # nobody reads the far side
    try:
        with pytest.raises(RadioError, match="did not all go out"):
            d._send_clip(b"\x10\x00" * 8000 * 12)
        assert d.tx is None
    finally:
        d.stop()
        far.close()


def test_the_guard_does_not_cut_a_transmission_that_began_after_it_looked():
    d, ev, far = start(licensed=True, tx_delay_ms=0)
    try:
        d.ptt_begin()
        old = d.tx
        d.tx = dict(old, start=time.time() - 100)                          # the one the guard looked at
        looked = d.tx
        d.tx = None
        d.ptt_begin()                                                      # a new one began in the window
        new = d.tx
        d._cut_if(looked)
        assert d.tx is new
    finally:
        d.stop()
        far.close()


def test_a_number_setting_of_inf_is_a_plain_error():
    for v in ("inf", "1e400"):
        a, b = socket.socketpair()
        A._FDS_TAKEN.clear()
        d = A.AnalogDriver("analog:stream:fd:%d" % b.detach(), lambda *x: None, {"max_tx_s": v})
        with pytest.raises(RadioError, match="must be a number"):
            d.start()
        a.close()


def test_the_cap_stays_under_the_devices_longest_for_small_values():
    for longest, cap in ((1, 1), (3, 2), (6, 5), (9, 5), (10, 5), (20, 15)):
        a, b = socket.socketpair()
        A._FDS_TAKEN.clear()
        d = A.AnalogDriver("analog:stream:fd:%d" % b.detach(), lambda *x: None, {"device_longest_s": longest, "companion_input": True})
        try:
            d.start()
            assert d.max_tx == cap, (longest, d.max_tx)
        finally:
            d.stop()
            a.close()
