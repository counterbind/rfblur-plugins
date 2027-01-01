"""Data frames: application frames on Meshtastic's private ports (256 to 511) go to plugins as `data` facts, and `send_data` puts one on the air through the library
(background priority, never asking for an acknowledgement unless told). The driver declares send_data as transmitting."""
import base64, threading
import pytest
from rfblur.drivers.base import RadioError
from rfblur.drivers.contract import check
from rfdrv_meshtastic.meshtastic_driver import MeshtasticDriver, read_packet

ME = 0x11111111
B = lambda b: base64.b64encode(b).decode()


class Iface:
    def __init__(self):
        self.sent = []

    def sendData(self, data, **kw):
        self.sent.append((bytes(data), kw))
        return type("P", (), {"id": 900 + len(self.sent)})()


def driver():
    events = []
    d = MeshtasticDriver("tcp:127.0.0.1:4403", lambda ev, data=None: events.append((ev, data)))
    iface = Iface()
    d.iface, d.state, d.my_num, d.me = iface, "connected", ME, {"id": "!11111111"}
    d.PACE = dict(d.PACE, data=0)
    d.lock = threading.RLock()
    return d, iface, events


def pkt(port, payload=b"hi", **more):
    return dict({"from": 0xAABBCCDD, "to": 0xFFFFFFFF, "id": 5, "channel": 2, "rxTime": 1000, "decoded": {"portnum": port, "payload": payload}}, **more)


def facts(ev, kind):
    return [f for f in ev["facts"] if f["fact"] == kind]


def test_the_driver_classifies_every_extra_and_declares_send_data_as_transmitting():
    check(MeshtasticDriver)
    assert "send_data" in MeshtasticDriver.extras and "send_data" in MeshtasticDriver.transmits


def test_a_private_port_frame_becomes_a_data_fact():
    ev = read_packet(pkt("PRIVATE_APP", b"\x01\x02abc"), ME)
    f = facts(ev, "data")[0]
    assert (f["app"], f["src"], f["channel"], f["direct"], base64.b64decode(f["data_b64"])) == ("256", "!aabbccdd", 2, False, b"\x01\x02abc")
    assert facts(ev, "message") == []


def test_a_number_in_the_private_range_is_an_app_and_others_are_not():
    f = facts(read_packet(pkt(300, b"x"), ME), "data")
    assert f and f[0]["app"] == "300"
    assert facts(read_packet(pkt(255, b"x"), ME), "data") == [] and facts(read_packet(pkt(512, b"x"), ME), "data") == []
    assert facts(read_packet(pkt("TEXT_MESSAGE_APP", b"x"), ME), "data") == []
    assert facts(read_packet(pkt("PRIVATE_APP", b""), ME), "data") == []                  # nothing in it


def test_a_direct_frame_for_someone_else_is_not_passed_on_and_ours_says_direct():
    assert facts(read_packet(pkt("PRIVATE_APP", to=0x22222222), ME), "data") == []
    assert facts(read_packet(pkt("PRIVATE_APP", to=ME), ME), "data")[0]["direct"] is True


def test_our_own_frames_are_not_heard_back():
    assert facts(read_packet(pkt("PRIVATE_APP", **{"from": ME}), ME), "data") == []


def test_send_data_puts_one_frame_on_the_air_in_the_background():
    d, iface, events = driver()
    out = d.send_data("256", B(b"abc"), channel=2)
    data, kw = iface.sent[0]
    assert data == b"abc" and kw["portNum"] == 256 and kw["channelIndex"] == 2 and kw["destinationId"] == 0xFFFFFFFF and kw["wantAck"] is False
    assert kw["priority"] == 10                                                          # MeshPacket.Priority.BACKGROUND: after people's messages
    assert out == {"packet_id": 901, "bytes": 3}
    d.send_data(300, B(b"x"), peer="!aabbccdd")
    assert iface.sent[1][1]["destinationId"] == 0xAABBCCDD and iface.sent[1][1]["wantAck"] is True and iface.sent[1][1]["portNum"] == 300
    tx = [e for k, e in events if k == "packet"][0]
    assert tx["dir"] == "tx" and tx["kind"] == "data" and "data_b64" not in str(tx)


def test_send_data_refuses_what_the_radio_cannot_carry():
    d, iface, _ = driver()
    for args, why in (({"app": "text", "data_b64": B(b"x")}, "256 to 511"), ({"app": "255", "data_b64": B(b"x")}, "256 to 511"), ({"app": "256", "data_b64": B(b"")}, "nothing"),
                      ({"app": "256", "data_b64": B(b"x" * 300)}, "too long"), ({"app": "256", "data_b64": "!!"}, "base64"),
                      ({"app": "256", "data_b64": B(b"x"), "peer": "nobody"}, "node"), ({"app": "256", "data_b64": B(b"x"), "channel": 9}, "channel")):
        with pytest.raises(RadioError, match=why):
            d.send_data(**args)
    assert iface.sent == []


# ---- airtime
def test_the_driver_declares_airtime_and_works_it_out_from_the_preset():
    from rfdrv_meshtastic.meshtastic_driver import estimate_airtime, lora_facts
    assert MeshtasticDriver.airtime is True and "airtime_estimate" in MeshtasticDriver.extras
    fast = estimate_airtime({"use_preset": True, "modem_preset": "SHORT_FAST"}, 50)
    long_ = estimate_airtime({"use_preset": True, "modem_preset": "LONG_FAST"}, 50)
    slow = estimate_airtime({"use_preset": True, "modem_preset": "LONG_SLOW"}, 50)
    assert 0.02 < fast < 0.15 and 0.3 < long_ < 1.0 and slow > 2 * long_ and fast < long_
    assert estimate_airtime({"use_preset": True, "modem_preset": "LONG_FAST"}, 100) > long_                       # longer payload, longer on air
    assert abs(estimate_airtime({"use_preset": False, "bandwidth": 250, "spread_factor": 11, "coding_rate": 5}, 50) - long_) < 1e-6      # the same settings by hand
    assert estimate_airtime({"use_preset": False}, 50) is None
    assert lora_facts({"region": "EU_868", "use_preset": True, "modem_preset": "LONG_FAST"})["duty_cycle_pct"] == 10          # the region's share is suggested
    assert "duty_cycle_pct" not in lora_facts({"region": "US", "use_preset": True, "modem_preset": "LONG_FAST"})


def test_the_estimate_follows_the_radios_settings_now():
    from meshtastic.protobuf import config_pb2, localonly_pb2
    d, iface, _ = driver()
    L = config_pb2.Config.LoRaConfig
    iface.localNode = type("N", (), {})()
    iface.localNode.localConfig = localonly_pb2.LocalConfig()
    iface.localNode.localConfig.lora.use_preset = True
    iface.localNode.localConfig.lora.modem_preset = L.ModemPreset.Value("SHORT_FAST")
    a = d.airtime_estimate(40)
    iface.localNode.localConfig.lora.modem_preset = L.ModemPreset.Value("LONG_SLOW")
    assert d.airtime_estimate(40) > 10 * a


def test_the_driver_declares_the_apps_it_carries_and_core_can_check_them():
    """(review L5) the declaration core enforces: the private ports only, so no frame of text, position, telemetry or admin traffic is ever taken for an app."""
    from rfblur.drivers.base import app_allowed
    about = MeshtasticDriver.describe(MeshtasticDriver("tcp:127.0.0.1:4403", lambda *a, **k: None))
    assert about["data_apps"] and app_allowed(about, "256") and app_allowed(about, "511")
    assert not app_allowed(about, "255") and not app_allowed(about, "1") and not app_allowed(about, "512") and not app_allowed(about, "files")
