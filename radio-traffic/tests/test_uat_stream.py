"""radio-traffic UAT (978 MHz) from dump978's decoded JSON over a companion stream: one downlink message a line, mapped
to the same aircraft node+position a 1090 ADS-B receiver would give. A socketpair stands in for the handed-over socket."""
import json, socket
import pytest

import rfdrv_traffic.traffic as T
from rfdrv_traffic.traffic import UatDriver
from conftest import wait_until


@pytest.fixture(autouse=True)
def fresh_descriptors():
    T._FDS_TAKEN.clear()
    yield
    T._FDS_TAKEN.clear()


def start():
    far, inherited = socket.socketpair()
    fd = inherited.detach()
    ev = []
    d = UatDriver("uat:json:fd:%d" % fd, lambda kind, data=None: ev.append((kind, data)), {})
    d.start()
    return d, ev, far


def facts(ev, fact):
    return [f for k, x in ev if k == "packet" for f in x.get("facts", []) if f.get("fact") == fact]


SAMPLE = {"address": "a1b2c3", "address_qualifier": "adsb_icao", "position": {"lat": 44.47, "lon": -73.15},
          "pressure_altitude": 5525, "airground_state": "airborne", "ground_speed": 142, "true_track": 271.4,
          "callsign": "N123AB  ", "metadata": {"rssi": -21.3, "errors": 0}}


def test_parse_conn_stream_and_tcp_forms():
    assert UatDriver.parse("uat:json:fd:9") == ("stream", 9)
    k, addr = UatDriver.parse("uat:json:127.0.0.1:30979")
    assert k == "stream" and addr == ("127.0.0.1", 30979)
    for bad in ("uat:json:", "adsb:uat:fd:1", "uat:json:fd:"):
        with pytest.raises(T.RadioError):
            UatDriver.parse(bad)


def test_a_downlink_message_becomes_an_aircraft_node_and_position():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        far.sendall((json.dumps(SAMPLE) + "\n").encode())
        assert wait_until(lambda: facts(ev, "position"), 5)
        node = [f for f in facts(ev, "node") if f.get("long_name")][0]
        assert node["node_id"] == "a1b2c3" and node["long_name"] == "N123AB"   # ICAO address merges with 1090; callsign trimmed
        pos = facts(ev, "position")[0]
        assert pos["lat"] == 44.47 and pos["lon"] == -73.15
        assert pos["alt"] == round(5525 * 0.3048)                               # feet -> metres
    finally:
        d.stop()
        far.close()


def test_a_message_without_a_position_and_garbage_are_skipped():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        far.sendall(b"not json\n")
        far.sendall((json.dumps({"address": "ddeeff", "callsign": "NOFIX"}) + "\n").encode())  # no position
        far.sendall((json.dumps(SAMPLE) + "\n").encode())                       # a good one after, to prove the stream kept going
        assert wait_until(lambda: facts(ev, "position"), 5)
        assert all(f["node_id"] == "a1b2c3" for f in facts(ev, "position"))     # only the one with a position
    finally:
        d.stop()
        far.close()
