"""Data frames over MeshCore: a group-channel binary datagram (the radio's data_type 1 to 65535 is the app) goes to plugins as a `data` fact, and `send_data` sends one
to a channel through the library. The driver declares send_data as transmitting."""
import asyncio, base64, threading
import pytest
from rfblur.drivers.base import RadioError
from rfblur.drivers.contract import check
from rfdrv_meshcore import meshcore_driver as M

B = lambda b: base64.b64encode(b).decode()


class Cmds:
    def __init__(self):
        self.sent = []

    async def send_channel_data(self, chan, data_type, payload, path=None, path_hash_mode=0):
        from meshcore import EventType
        self.sent.append((chan, data_type, bytes(payload)))
        return type("E", (), {"type": EventType.OK, "payload": {}})()


@pytest.fixture
def driver():
    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    events = []
    d = M.MeshCoreDriver("tcp:127.0.0.1:1", lambda kind, data=None: events.append((kind, data)), {})
    d.loop, d.state, d.me = loop, "connected", {"id": "me", "name": "Me"}
    d.mc = type("MC", (), {"commands": Cmds(), "contacts": {}, "self_info": {}})()
    d.PACE_DATA_S = 0
    yield d, events
    loop.call_soon_threadsafe(loop.stop)
    t.join(2)


def test_the_driver_classifies_every_extra_and_declares_send_data_as_transmitting():
    check(M.MeshCoreDriver)
    assert "send_data" in M.MeshCoreDriver.extras and "send_data" in M.MeshCoreDriver.transmits


def test_a_channel_datagram_becomes_a_data_fact():
    p = M.data_packet({"channel_idx": 2, "data_type": 300, "payload": b"\x01abc".hex(), "SNR": 5.0, "path_len": 1})
    f = p["facts"][0]
    assert p["kind"] == "data" and (f["fact"], f["app"], f["channel"], f["direct"], f["src"], base64.b64decode(f["data_b64"])) == ("data", "300", 2, False, None, b"\x01abc")
    assert M.data_packet({"channel_idx": 2, "data_type": 0, "payload": "00"}) is None            # no such app
    assert M.data_packet({"channel_idx": 2, "data_type": 5, "payload": ""}) is None              # nothing in it
    assert M.data_packet({"channel_idx": 2, "data_type": 5, "payload": "zz"}) is None            # not hex


def test_send_data_sends_one_datagram_to_a_channel(driver):
    d, events = driver
    out = d.send_data("300", B(b"abc"), channel=2)
    assert d.mc.commands.sent == [(2, 300, b"abc")] and out == {"packet_id": None, "bytes": 3}
    tx = [e for k, e in events if k == "packet"][0]
    assert tx["dir"] == "tx" and tx["kind"] == "data" and tx["channel"] == 2 and "data_b64" not in str(tx)


def test_send_data_refuses_what_the_radio_cannot_carry(driver):
    d, events = driver
    for args, why in (({"app": "x", "data_b64": B(b"a")}, "1 to 65535"), ({"app": "0", "data_b64": B(b"a")}, "1 to 65535"), ({"app": "70000", "data_b64": B(b"a")}, "1 to 65535"),
                      ({"app": "5", "data_b64": B(b"")}, "nothing"), ({"app": "5", "data_b64": B(b"x" * 164)}, "too long"), ({"app": "5", "data_b64": "!!"}, "base64"),
                      ({"app": "5", "data_b64": B(b"a"), "peer": "ab" * 32}, "channel"), ({"app": "5", "data_b64": B(b"a"), "channel": 300}, "channel")):
        with pytest.raises(RadioError, match=why):
            d.send_data(**args)
    assert d.mc.commands.sent == []


def test_the_driver_declares_airtime_and_works_it_out_from_the_radios_settings(driver):
    d, _ = driver
    assert M.MeshCoreDriver.airtime is True and "airtime_estimate" in M.MeshCoreDriver.extras
    d.mc.self_info = {"radio_bw": 250.0, "radio_sf": 11, "radio_cr": 5}
    a = d.airtime_estimate(40)
    assert 0.3 < a < 1.2
    d.mc.self_info = {"radio_bw": 62.5, "radio_sf": 7, "radio_cr": 5}
    assert d.airtime_estimate(40) < a
    d.mc.self_info = {}
    with pytest.raises(RadioError, match="time on air"):
        d.airtime_estimate(40)


def test_the_driver_declares_the_data_types_it_carries():
    from rfblur.drivers.base import app_allowed
    about = {"data_apps": [list(r) for r in M.MeshCoreDriver.data_apps]}
    assert app_allowed(about, "1") and app_allowed(about, "4660") and not app_allowed(about, "0") and not app_allowed(about, "65536")
    assert "other MeshCore apps use some" in M.MeshCoreDriver.data_apps[0][2]            # the owner is told the numbers are shared
