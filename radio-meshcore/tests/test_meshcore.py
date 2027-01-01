import pytest
from rfblur.core.store import Store
from rfblur.drivers.base import RadioError
from rfdrv_meshcore.meshcore_driver import PUBLIC_KEY, channel_packet, contact_facts, direct_packet, hashtag_key, is_private, parse_conn, rf_packet

KEY = "ab" * 32
CONTACTS = {KEY: {"adv_name": "Alice", "type": 1, "out_path_len": 2, "last_advert": 900, "adv_lat": 47.2, "adv_lon": 8.5}}


def test_conn_forms():
    from rfdrv_meshcore.meshcore_driver import Fd
    assert parse_conn("tcp:10.0.0.1:5000") == ("tcp", "10.0.0.1", 5000)
    assert parse_conn("ble:AA:BB/123456") == ("ble", "AA:BB", "123456")
    # a companion's stream (rfbind): an inherited socket, meshcore:stream:fd:N
    got = parse_conn("meshcore:stream:fd:5")
    assert got == ("stream", 5) and isinstance(got[1], Fd)
    for bad in ("tcp:host", "ble:AA/12x", "x", "meshcore:stream", "meshcore:stream:", "meshcore:stream:fd:", "meshcore:stream:fd:x"):
        with pytest.raises(RadioError):
            parse_conn(bad)


def test_which_channels_are_private():
    assert not is_private("Public", PUBLIC_KEY) and not is_private("#hike", hashtag_key("#hike")) and not is_private("x", bytes(16))
    assert is_private("Hikers", bytes(range(16))) and is_private("#hike", bytes(range(16)))


def test_messages_contacts_and_the_receive_log():
    s = Store(":memory:")
    s.record_packet("mc1", {"nolog": True, "facts": contact_facts(KEY, CONTACTS[KEY]) + contact_facts("cd" * 32, {"adv_name": "Silent", "type": 2, "out_path_len": -1})})
    n = s.node("mc1", KEY)
    assert (n["long_name"], n["role"], n["hops"], n["last_heard"], n["lat"]) == ("Alice", "companion", 2, 900, 47.2)
    assert s.node("mc1", "cd" * 32)["last_heard"] is None and s.node("mc1", "cd" * 32)["hops"] is None

    d = direct_packet({"pubkey_prefix": "abababababab", "text": "hi", "SNR": 7.5, "path_len": 255}, CONTACTS, "me")
    s.record_packet("mc1", d)
    m = s.messages("mc1", peer=KEY)[0]
    assert (m["text"], m["from_name"], m["snr"], m["hops"]) == ("hi", "Alice", 7.5, None)
    assert direct_packet({"pubkey_prefix": "ffffffffffff", "text": "?"}, CONTACTS, "me")["src"] == "ffffffffffff"

    c = channel_packet({"channel_idx": 3, "text": "Alice: on my way: now", "path_len": 1}, CONTACTS)
    s.record_packet("mc1", c)
    m = s.messages("mc1", channel=3)[0]
    # the name at the start is what the sender wrote: shown as that name, never credited to Alice's key
    assert (m["text"], m["from_name"], m["from_id"], m["hops"]) == ("on my way: now", "Alice", None, 1) and c["src"] is None
    assert channel_packet({"text": "no name here"}, CONTACTS)["facts"][0]["from_name"] is None

    r = rf_packet({"payload": "0a0b0c", "snr": -3.5, "rssi": -101, "recv_time": 5, "route_type": 1, "path": "x" * 500})
    s.record_packet("mc1", r)
    p = s.packets("mc1")[0]
    assert (p["kind"], p["size"], p["snr"], p["info"]) == ("rf", 3, -3.5, {"route_type": 1})


# ---- the radio's own settings, against a stand-in for the meshcore library
class _Ev:
    def __init__(self, payload, error=False):
        from meshcore import EventType
        self.type, self.payload = (EventType.ERROR if error else EventType.OK), payload


class _Commands:
    def __init__(self, mc, old=False):
        self.mc, self.old, self.calls, self.keeps = mc, old, [], False      # keeps: answers "saved" to radio values and keeps its own (a node of rfbind)

    def __getattr__(self, name):
        async def call(*a, **k):
            self.calls.append((name, a))
            if name == "set_radio" and not self.keeps:                       # a real radio keeps what was written and says so in its own details
                self.mc.self_info.update(radio_freq=a[0], radio_bw=a[1], radio_sf=a[2], radio_cr=a[3])
            if name == "set_tx_power" and not self.keeps:
                self.mc.self_info["tx_power"] = a[0]
            if name == "send_device_query":
                return _Ev({}, True) if self.old else _Ev({"fw ver": 9, "max_contacts": 350, "ble_pin": 123456, "model": "Stick", "ver": "1.12", "fw_build": "x", "repeat": False, "path_hash_mode": 0})
            if name == "get_tuning":
                return _Ev({}, True) if self.old else _Ev({"rx_delay": 0, "airtime_factor": 1000})
            if name == "get_custom_vars":
                return _Ev({}, True) if self.old else _Ev({"gps": "0"})
            return _Ev({})
        return call


def _driver(old=False):
    import asyncio, threading
    from rfdrv_meshcore.meshcore_driver import MeshCoreDriver
    d = MeshCoreDriver.__new__(MeshCoreDriver)
    d.loop = asyncio.new_event_loop()
    threading.Thread(target=d.loop.run_forever, daemon=True).start()
    d.state, d.error, d.me, d.emit = "connected", None, {}, lambda *a: None
    d.mc = type("MC", (), {})()
    d.mc.self_info = {"name": "Base", "tx_power": 20, "max_tx_power": 22, "radio_freq": 910.525, "radio_bw": 62.5, "radio_sf": 7, "radio_cr": 5,
                      "adv_lat": 0.0, "adv_lon": 0.0, "adv_loc_policy": 0, "multi_acks": 0, "manual_add_contacts": False,
                      "telemetry_mode_base": 0, "telemetry_mode_loc": 0, "telemetry_mode_env": 0}
    d.mc.commands = _Commands(d.mc, old)
    return d


def test_settings_cover_every_section_and_location_is_off():
    d = _driver()
    f = {x["key"]: x for x in d.settings()}
    assert {x["section"] for x in f.values()} >= {"Identity", "Radio", "Timing", "Position", "Telemetry", "Contacts", "Messages", "Paths", "Device"}
    assert f["adv_loc_policy"]["value"] == 0 and f["telemetry_mode_loc"]["value"] == 0
    assert f["ble_pin"]["value"] == "" and f["ble_pin"]["secret"]               # the PIN is never sent to the page
    assert f["var.gps"]["value"] == "0" and not f["repeat"].get("off")


def test_older_firmware_greys_out_what_it_lacks():
    f = {x["key"]: x for x in _driver(old=True).settings()}
    assert f["rx_delay"]["off"] and f["path_hash_mode"]["off"] and f["repeat"]["off"] and "firmware" not in f


def test_writing_settings():
    d = _driver()
    done = d.set_settings({"adv_loc_policy": 0, "manual_add_contacts": True, "telemetry_mode_base": 1, "airtime_factor": 2, "radio_sf": 8, "ble_pin": "", "var.gps": "1"})
    names = [c[0] for c in d.mc.commands.calls]
    assert "set_other_params_from_infos" in names and "set_tuning" in names and "set_radio" in names and "set_custom_var" in names
    assert "set_devicepin" not in names and "set_coords" not in names         # an empty PIN keeps it; the location was not touched
    other = next(a for n, a in d.mc.commands.calls if n == "set_other_params_from_infos")[0]
    assert other["manual_add_contacts"] is True and other["telemetry_mode_base"] == 1 and other["adv_loc_policy"] == 0
    assert next(a for n, a in d.mc.commands.calls if n == "set_tuning") == (0, 2000)
    assert next(a for n, a in d.mc.commands.calls if n == "set_radio")[2:] == (8, 5, 0)
    assert "timing" in done
    for bad in ({"ble_pin": "12"}, {"adv_loc_policy": 7}, {"radio_sf": 13}, {"firmware": "x"}, {"nope": 1}):
        with pytest.raises(RadioError):
            d.set_settings(bad)


def test_a_radio_that_keeps_its_radio_values_is_not_reported_as_saved():
    """openHop's companion (a MeshCore node of rfbind) acknowledges a change of frequency or power and changes nothing: the save says so, and where to go."""
    d = _driver()
    d.mc.commands.keeps = True
    with pytest.raises(RadioError, match="rfbind section"):
        d.set_settings({"radio_freq": 869.525})
    with pytest.raises(RadioError, match="kept its radio settings"):
        d.set_settings({"tx_power": 10})
    assert d.set_settings({"radio_sf": 7}) == []                                 # asked for what it already has: nothing to complain about
    d.mc.commands.keeps = False
    assert d.set_settings({"radio_freq": 869.525, "tx_power": 10}) == ["radio settings", "transmit power"]


def test_refusals_in_plain_words():
    # a slot the radio does not have, a contact it no longer keeps, and its other refusals (seen: "not found" on a send)
    from rfblur.drivers.base import RadioError
    from rfdrv_meshcore.meshcore_driver import NO_CHANNEL, NO_CONTACT
    d = _driver()
    refuse = {}

    async def answer(name, *a):
        d.mc.commands.calls.append((name, a))
        return _Ev({"error_code": refuse[name], "code_string": "x"}, True) if name in refuse else _Ev({"expected_ack": b"\x01\x02"})
    d.mc.commands.__class__ = type("Refusing", (_Commands,), {"__getattr__": lambda self, n: (lambda *a: answer(n, *a))})
    d._channels = None

    refuse["send_chan_msg"] = 2
    with pytest.raises(RadioError) as e:
        d.send_text("hello", channel=3)
    assert str(e.value) == NO_CHANNEL.replace("{0}", "3") and d._channels is None

    refuse["send_msg"] = 2
    with pytest.raises(RadioError) as e:
        d.send_text("hello", peer="ab" * 32)
    assert str(e.value) == NO_CONTACT

    refuse["send_chan_msg"] = 3
    with pytest.raises(RadioError) as e:
        d.send_text("hello", channel=0)
    assert str(e.value) == "The radio's list is full."

    # a channel the radio reported empty is not tried at all
    d._channels = [{"index": 0, "used": True}, {"index": 1, "used": False}]
    refuse.clear()
    before = len(d.mc.commands.calls)
    with pytest.raises(RadioError) as e:
        d.send_text("hello", channel=1)
    assert str(e.value) == NO_CHANNEL.replace("{0}", "1") and len(d.mc.commands.calls) == before
    assert d.send_text("hello", channel=0)["ack"] == "sent"


def test_a_radio_with_no_channels_gets_the_public_channel():
    # as MeshCore's own firmware starts; a radio with any channel is left alone
    import asyncio
    from rfdrv_meshcore.meshcore_driver import PUBLIC_KEY

    def run(slots):
        d = _driver()
        logs, calls = [], []
        d.emit = lambda kind, data=None: logs.append((kind, data))

        class Cmds:
            async def get_channel(self, i):
                if i >= len(slots):
                    return _Ev({"error_code": 2}, True)
                name, key = slots[i]
                return _Ev({"channel_idx": i, "channel_name": name, "channel_secret": key})

            async def set_channel(self, i, name, key):
                calls.append((i, name, key))
                slots[i] = (name, key)
                return _Ev({})
        asyncio.run_coroutine_threadsafe(d._default_channel(Cmds() and type("MC", (), {"commands": Cmds()})()), d.loop).result(10)
        return d, calls, logs

    d, calls, logs = run([("", bytes(16))] * 8)
    assert calls == [(0, "Public", PUBLIC_KEY)]
    assert d._channels[0]["used"] and d._channels[0]["name"] == "Public" and not d._channels[0]["private"]
    assert any("Public channel was added" in (x or {}).get("text", "") for k, x in logs if k == "log")

    d, calls, _ = run([("", bytes(16)), ("Team", b"\x01" * 16)] + [("", bytes(16))] * 6)
    assert calls == [] and [c["used"] for c in d._channels][:2] == [False, True]

    # the page offers it by name, with its key
    from rfdrv_meshcore.meshcore_driver import MeshCoreDriver
    assert MeshCoreDriver.known_channels[0][:2] == ("Public", "izOH6cXN6mrJ5e26oRXNcg==")


def test_the_rfblur_channel_is_the_hashtag_channel_rfblur():
    # docs/RFBLUR-CHANNEL.md: any MeshCore app joining "#rfblur" has this key
    import base64, hashlib
    from rfdrv_meshcore.meshcore_driver import MeshCoreDriver, hashtag_key, is_private
    key = hashlib.sha256(b"#rfblur").digest()[:16]
    assert hashtag_key("#rfblur") == key
    assert ("#rfblur", base64.b64encode(key).decode()) in [k[:2] for k in MeshCoreDriver.known_channels]
    assert not is_private("#rfblur", key)          # shown as open: anyone can read it


def test_a_missing_contact_on_a_radio_that_adds_contacts_by_hand():
    from rfblur.drivers.base import RadioError
    from rfdrv_meshcore.meshcore_driver import NO_CONTACT_MANUAL
    d = _driver()
    d.mc.self_info["manual_add_contacts"] = True

    async def refuse(name, *a):
        return _Ev({"error_code": 2, "code_string": "ERR_CODE_NOT_FOUND"}, True)
    d.mc.commands.__class__ = type("Refusing", (_Commands,), {"__getattr__": lambda self, n: (lambda *a: refuse(n, *a))})
    with pytest.raises(RadioError) as e:
        d.send_text("hello", peer="ab" * 32)
    assert str(e.value) == NO_CONTACT_MANUAL and "manually" in str(e.value)


def test_a_repeaters_reply_to_a_command_reaches_the_command_tool():
    import time
    from rfdrv_meshcore import meshcore_driver as M
    d = _driver()
    d.me = {"id": "me"}
    d.mc.contacts = CONTACTS
    out = []
    d.emit = lambda kind, data: out.append((kind, data))
    assert d.remote_command(KEY, "ver") == "Command sent. Waiting for the reply."
    d._on_direct({"pubkey_prefix": KEY[:12], "txt_type": 1, "text": "v1.12.0"})
    tools = [x for k, x in out if k == "tool"]
    assert [(t["tool"], t["node_id"], t["ok"], t["text"]) for t in tools] == [("command", KEY, True, "v1.12.0")]
    pk = [x for k, x in out if k == "packet"]
    assert pk and not [f for f in pk[0]["facts"] if f["fact"] == "message"]          # not shown as chat
    d._on_direct({"pubkey_prefix": KEY[:12], "txt_type": 0, "text": "hello"})          # an ordinary message still is
    assert [f["text"] for k, x in out if k == "packet" for f in x["facts"] if f["fact"] == "message"] == ["hello"]
    # no reply at all: the tool is told, not left waiting
    out.clear()
    was, M.COMMAND_WAIT_S = M.COMMAND_WAIT_S, 0.05
    try:
        d.remote_command(KEY, "ver")
        time.sleep(0.3)
    finally:
        M.COMMAND_WAIT_S = was
    tools = [x for k, x in out if k == "tool"]
    assert len(tools) == 1 and tools[0]["ok"] is False and tools[0]["node_id"] == KEY


def _contact_frame(key, name, lat=47.0, lon=8.0, lastmod=1000):
    import struct
    return (bytes([3]) + key + bytes([1, 0, 0xFF]) + bytes(64) + name.encode().ljust(32, b"\0") +
            struct.pack("<Iiii", 900, int(lat * 1e6), int(lon * 1e6), lastmod))


def test_one_contact_the_radio_reports_badly_is_skipped_and_the_rest_are_read():
    """While the contact list was read, one frame the library could not read (a contact cut short, or a message frame
    that came in meanwhile) ended the whole list with "The radio returned an error while reading the contacts
    ({'reason': 'parse_error', 'packet_type': 16})" and the radio was connected again a minute later. Now that frame is
    skipped, said in one line of the log, and every other contact is read. The real meshcore library reads the frames."""
    import asyncio, struct, threading
    from meshcore import MeshCore
    from rfdrv_meshcore.meshcore_driver import MeshCoreDriver
    a, b = bytes([0xA1]) * 32, bytes([0xB2]) * 32
    frames = [bytes([2]) + struct.pack("<I", 3), _contact_frame(a, "Alice"),
              bytes([16, 0, 0]),                                          # a message frame cut short: parse_error, packet_type 16
              bytes([3]) + bytes([0xC3]) * 10,                            # a contact cut short: parse_error, packet_type 3
              _contact_frame(b, "Bob", 46.5, 7.5), bytes([4]) + struct.pack("<I", 1000)]

    class Link:
        reader = None
        async def connect(self):
            return True
        async def disconnect(self):
            pass
        def set_reader(self, reader):
            self.reader = reader
        def set_disconnect_callback(self, cb):
            pass
        async def send(self, data):
            if data[:1] == b"\x04":
                async def answer():
                    for f in frames:
                        await self.reader.handle_rx(bytearray(f))
                asyncio.ensure_future(answer())

    d = MeshCoreDriver.__new__(MeshCoreDriver)
    d.loop = asyncio.new_event_loop()
    threading.Thread(target=d.loop.run_forever, daemon=True).start()
    said = []
    d.emit = lambda kind, data: said.append((kind, data))

    async def go():
        mc = MeshCore(Link())
        await mc.dispatcher.start()
        await mc.connection_manager.connect()
        d.mc = mc
        try:
            await d._contacts()
        finally:
            await mc.dispatcher.stop()
    asyncio.run_coroutine_threadsafe(go(), d.loop).result(20)
    d.loop.call_soon_threadsafe(d.loop.stop)
    facts = [f for k, x in said if k == "packet" for f in x["facts"]]
    names = {f["node_id"]: f.get("long_name") for f in facts if f["fact"] == "node" and f.get("long_name")}
    assert names == {a.hex(): "Alice", b.hex(): "Bob"}
    logs = [x["text"] for k, x in said if k == "log"]
    assert len(logs) == 2 and any("one contact" in t for t in logs) and all("skipped" in t for t in logs)


def test_a_read_holding_thousands_of_frames_is_taken_whole():
    """The library's link reader calls itself once per frame in what arrived; one read with about a thousand frames
    (or noise full of frame marks) ended the link. The driver hands it what arrives in small pieces."""
    import asyncio
    pytest.importorskip("meshcore")
    from meshcore.tcp_cx import TCPConnection
    from rfdrv_meshcore.meshcore_driver import in_pieces
    in_pieces()
    in_pieces()                                            # asked twice: wrapped once

    async def go():
        cx, got = TCPConnection("127.0.0.1", 1), []

        class Reader:
            async def handle_rx(self, frame):
                got.append(bytes(frame))
        cx.set_reader(Reader())
        frame = b"\x3e" + (10).to_bytes(2, "little") + bytes(range(10))
        cx.handle_rx(bytearray(b"\x3e\xff\xff" * 3000 + frame * 5000))      # noise with impossible sizes, then frames
        await asyncio.sleep(0.2)
        return got
    got = asyncio.run(go())
    assert len(got) == 5000 and set(got) == {bytes(range(10))}


def test_the_senders_own_time_goes_with_a_message():
    """MeshCore sends the sender's clock with every text: kept as the message's sent time, beside when it was heard here."""
    import time
    s, wrote = Store(":memory:"), int(time.time()) - 4000
    d = direct_packet({"pubkey_prefix": "abababababab", "text": "sent a while ago", "sender_timestamp": wrote}, CONTACTS, "me")
    c = channel_packet({"channel_idx": 1, "text": "Alice: on the channel", "sender_timestamp": wrote + 5}, CONTACTS)
    assert d["facts"][1]["t_sent"] == wrote and c["facts"][0]["t_sent"] == wrote + 5
    assert d["t"] > wrote + 3000 and d["info"]["sent_at"] == wrote              # heard now; the packet's detail as before
    s.record_packet("mc1", d)
    s.record_packet("mc1", c)
    m = s.messages("mc1", peer=KEY)[0]
    assert m["t_sent"] == wrote and m["t"] == d["t"] and s.messages("mc1", channel=1)[0]["t_sent"] == wrote + 5
    # no time, or what is not one: none given (and a clock never set, 1970 or so, is refused by rfblur itself)
    for odd in ({}, {"sender_timestamp": None}, {"sender_timestamp": 0}, {"sender_timestamp": "soon"}, {"sender_timestamp": True}):
        assert direct_packet(dict({"pubkey_prefix": "abababababab", "text": "x"}, **odd), CONTACTS, "me")["facts"][1]["t_sent"] is None
    s.record_packet("mc1", direct_packet({"pubkey_prefix": "abababababab", "text": "clock not set", "sender_timestamp": 1200}, CONTACTS, "me"))
    assert s.messages("mc1", peer=KEY)[-1]["t_sent"] is None


# ---- the link, against a stand-in companion that speaks MeshCore's frames over TCP (or a serial line)
def _to_app(payload):
    return b"\x3e" + len(payload).to_bytes(2, "little") + payload


def _self_info(name=b"Stand-in", lat=47000000, lon=8000000):
    import struct
    return bytes([5, 1, 20, 22]) + bytes([0xAB]) * 32 + struct.pack("<ii", lat, lon) + bytes([0, 0, 0, 0]) + struct.pack("<II", 869525, 250000) + bytes([11, 5]) + name


def _answers(buf, send, state):
    """Answer every whole frame of the app in buf (a bytearray): its start, its contacts, its messages, its channels."""
    import struct
    while len(buf) >= 3 and len(buf) >= 3 + int.from_bytes(buf[1:3], "little"):
        n = int.from_bytes(buf[1:3], "little")
        p = bytes(buf[3:3 + n])
        del buf[:3 + n]
        if not p:
            continue
        if p[0] == 1:
            send(state.get("before", b"") + _to_app(state.get("self_info") or _self_info()))
        elif p[0] == 4:
            send(_to_app(bytes([2]) + struct.pack("<I", 1)) + state.get("between", b"") + _to_app(_contact_frame(bytes([0xA1]) * 32, "Alice")) + _to_app(bytes([4]) + struct.pack("<I", 1000)))
        elif p[0] == 10:
            send(_to_app(bytes([10])))
        elif p[0] == 31:
            send(_to_app(bytes([1, 2])))
        else:
            send(_to_app(bytes([0])))


class Companion:
    """A companion radio on 127.0.0.1 that cuts its link hold_s seconds after each connection (never, with hold_s None)."""
    def __init__(self, hold_s=0.3, **state):
        import socket, threading
        self.hold_s, self.state, self.times, self.open = hold_s, state, [], True
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        import socket, time
        while self.open:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.times.append(time.time())
            c.settimeout(0.05)
            buf, began = bytearray(), time.time()
            try:
                while self.open and (self.hold_s is None or time.time() - began < self.hold_s):
                    try:
                        data = c.recv(4096)
                    except socket.timeout:
                        continue
                    if not data:
                        break
                    buf += data
                    _answers(buf, c.sendall, self.state)
            except OSError:
                pass
            finally:
                c.close()

    def close(self):
        self.open = False
        self.srv.close()


def _radio(conn, monkeypatch):
    """The driver as rfblur's runner starts it, in this process; a process end it asks for is written down, not done."""
    from rfdrv_meshcore import meshcore_driver as M
    ev, ended = [], []
    monkeypatch.setattr(M.os, "_exit", lambda code: ended.append(code))
    d = M.MeshCoreDriver(conn, lambda kind, data=None: ev.append((kind, data)), {})
    d.start()
    return d, ev, ended


def _states(ev):
    return [(x["state"], x["error"]) for k, x in ev if k == "status"]


def test_a_radio_whose_link_is_cut_is_connected_again_from_the_driver_and_the_status_says_what_happened(monkeypatch):
    """When the link was cut the driver said "connection lost" and ended its process; rfblur started a new one, and what
    a person saw in between was that the driver had stopped. Now the driver stays: the status says the connection
    was lost and when the next try is, and the radio is connected again within seconds, every time."""
    from conftest import wait_until
    from rfdrv_meshcore import meshcore_driver as M
    monkeypatch.setattr(M, "RETRY_S", (0.2, 5), raising=False)
    radio = Companion(hold_s=0.4)
    d, ev, ended = _radio("tcp:127.0.0.1:%d" % radio.port, monkeypatch)
    try:
        assert wait_until(lambda: len(radio.times) >= 8 and d.state == "connected", 25), (len(radio.times), _states(ev)[-3:])
        assert not ended                                                               # the process was never ended
        gaps = [b - a for a, b in zip(radio.times, radio.times[1:])]
        assert max(gaps) < 2.0, gaps                                                   # the link's 0.4 s, the wait, some slack: never growing
        states = _states(ev)
        assert len([1 for st, _ in states if st == "connected"]) >= 8
        errors = [e for st, e in states if st == "error"]
        assert len(errors) >= 7 and all(e.startswith("The connection to the radio was lost. Trying again in ") and e.endswith(" s.") for e in errors), errors
        assert d.me["name"] == "Stand-in" and [f for k, x in ev if k == "packet" for f in x["facts"] if f.get("long_name") == "Alice"]
        radio.hold_s = None                                                            # it holds now: the radio is used as before
        assert wait_until(lambda: d.state == "connected" and len(d.channels()) >= 0, 10)
    finally:
        d.stop()
        radio.close()


def test_a_radio_that_cannot_be_reached_is_tried_less_and_less_often_and_the_reason_is_in_plain_words(monkeypatch):
    import socket
    from conftest import wait_until
    from rfdrv_meshcore import meshcore_driver as M
    waits = []

    class Slow(M.Backoff):
        def next(self):
            waits.append(super().next())
            return 0.01
    monkeypatch.setattr(M, "Backoff", Slow)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()      # nothing listens there
    d, ev, ended = _radio("tcp:127.0.0.1:%d" % port, monkeypatch)
    try:
        assert wait_until(lambda: len(waits) >= 8, 20)
    finally:
        d.stop()
    for wait, most in zip(waits, (2, 4, 8, 16, 32, 60, 60, 60)):
        assert most * 0.75 <= wait <= most, waits
    errors = [e for st, e in _states(ev) if st == "error"]
    assert errors and all(e.startswith("The connection was refused. Trying again in ") for e in errors) and not ended, errors[:2]
    assert [x["text"] for k, x in ev if k == "log" and "Errno 111" in x["text"]]      # the technical text: in the log
    # a radio that takes the link and never answers: said as that, and tried less and less often too
    quiet = socket.socket(); quiet.bind(("127.0.0.1", 0)); quiet.listen(8)
    waits[:] = []
    d, ev, ended = _radio("tcp:127.0.0.1:%d" % quiet.getsockname()[1], monkeypatch)
    try:
        assert wait_until(lambda: len(waits) >= 2, 20)
    finally:
        d.stop()
        quiet.close()
    assert 3 <= waits[1] <= 4 and not ended
    assert [e for st, e in _states(ev) if st == "error"][0].startswith("No response from the radio. Is another program using it? Trying again in ")


def test_noise_and_cut_frames_from_the_radio_never_end_the_driver_and_the_radio_is_used_after_them(monkeypatch):
    from conftest import garbage, wait_until
    from rfdrv_meshcore import meshcore_driver as M
    monkeypatch.setattr(M, "RETRY_S", (0.2, 5), raising=False)
    good = _to_app(_contact_frame(bytes([0xB2]) * 32, "Bob"))
    odd = [_to_app(bytes([3]) + bytes(10)), _to_app(bytes([16, 0, 0])), _to_app(bytes([7])), _to_app(bytes([8, 0xFF])), _to_app(bytes([0x80])), _to_app(bytes([0x88]) + bytes([0xFF] * 40)),
           _to_app(bytes([5, 1])), _to_app(bytes([0x8B]) + bytes([0xFF] * 60)), _to_app(bytes([0x84, 0x7F, 0x80, 0xFF])), b"\x3e\xff\xff", b"\x3e\x2c\x01" + bytes(299), b"\x3e\x00\x00"]
    for seed in (1, 2):
        noise = b"".join(garbage(seed, good, big=20000) + odd)
        radio = Companion(hold_s=None, before=noise, between=noise + good)
        d, ev, ended = _radio("tcp:127.0.0.1:%d" % radio.port, monkeypatch)
        try:
            assert wait_until(lambda: d.state == "connected", 30), _states(ev)
            assert wait_until(lambda: [f for k, x in ev if k == "packet" for f in x["facts"] if f.get("long_name") == "Alice"], 10)
            assert not ended and d.state == "connected"
            for k, x in ev:                                                            # nothing a page cannot be sent, no place off the Earth
                import json
                json.dumps(x, allow_nan=False)
            for f in (f for k, x in ev if k == "packet" for f in x["facts"] if f["fact"] == "position"):
                assert abs(f["lat"]) <= 90 and abs(f["lon"]) <= 180
        finally:
            d.stop()
            radio.close()


def test_figures_from_the_radio_that_cannot_be_are_left_out():
    far = contact_facts(KEY, {"adv_name": "Far", "type": 1, "last_advert": 900, "adv_lat": 2147.48, "adv_lon": -2147.48})
    assert [f["fact"] for f in far] == ["node"]                                        # no position off the Earth
    r = rf_packet({"payload": "zz", "snr": float("nan"), "rssi": 1e300, "recv_time": float("inf"), "path_len": -5})
    assert r["snr"] is None and r["rssi"] is None and r["hops"] is None and r["raw_b64"] is None and r["t"] > 1e9
    d = direct_packet({"pubkey_prefix": "abababababab", "text": "hi", "SNR": 1e300, "path_len": 1e300}, CONTACTS, "me")
    assert d["snr"] is None and d["hops"] is None
    c = channel_packet({"channel_idx": 1e300, "text": "x", "SNR": float("inf")}, CONTACTS)
    assert c["channel"] == 0 and c["snr"] is None


def test_a_radio_on_a_serial_line_that_is_pulled_is_connected_again_when_it_is_back(monkeypatch):
    """The same over a serial line (a pseudo-terminal stands in for the USB port): the line closes under the driver,
    the status says so, and the radio is connected again when the port is there again."""
    import os, select, threading, time
    from conftest import wait_until
    from rfdrv_meshcore import meshcore_driver as M
    pytest.importorskip("serial_asyncio_fast")
    monkeypatch.setattr(M, "RETRY_S", (0.2, 5), raising=False)
    link = str(__import__("tempfile").mkdtemp()) + "/ttyRADIO"
    state = {"master": None, "serve": True}

    def plug():
        master, slave = os.openpty()
        import tty
        tty.setraw(slave)
        if os.path.islink(link):
            os.unlink(link)
        os.symlink(os.ttyname(slave), link)
        state["master"], state["slave"] = master, slave

        def serve(fd):
            buf = bytearray()
            while state["master"] == fd:
                try:
                    if not select.select([fd], [], [], 0.05)[0]:
                        continue
                    data = os.read(fd, 4096)
                except (OSError, ValueError):
                    return
                buf += data
                _answers(buf, lambda b: os.write(fd, b), {})
        threading.Thread(target=serve, args=(master,), daemon=True).start()

    def pull():
        master, state["master"] = state["master"], None
        time.sleep(0.2)                                                                # its reader has let go of it
        os.unlink(link)
        os.close(state["slave"])
        os.close(master)
    plug()
    d, ev, ended = _radio("serial:" + link, monkeypatch)
    try:
        assert wait_until(lambda: d.state == "connected", 15), _states(ev)
        pull()
        assert wait_until(lambda: d.state == "error", 15), _states(ev)
        assert not ended and d.error.endswith(" s.") and "Errno" not in d.error and "(" not in d.error, d.error
        time.sleep(0.6)                                                                # gone for a few tries
        plug()
        assert wait_until(lambda: d.state == "connected", 15), _states(ev)
        assert not ended
    finally:
        d.stop()


def test_a_direct_message_is_keyed_and_a_channel_message_says_nothing():
    d = direct_packet({"pubkey_prefix": "abababababab", "text": "hi"}, CONTACTS, "me")
    assert [f.get("auth") for f in d["facts"] if f["fact"] == "message"] == ["keyed"]
    c = channel_packet({"text": "Bob: hi", "channel_idx": 0}, CONTACTS)
    assert [f.get("auth") for f in c["facts"] if f["fact"] == "message"] == [None]     # the name in the text is anyone's: never a sender


def test_a_direct_message_from_a_sender_not_in_the_contact_list_says_nothing():
    d = direct_packet({"pubkey_prefix": "ffffffffffff", "text": "hi"}, CONTACTS, "me")
    assert [f.get("auth") for f in d["facts"] if f["fact"] == "message"] == [None]
