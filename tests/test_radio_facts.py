"""The official radio drivers report the standard radio facts (rfblur/core/radiofacts.py) where they know the values, and only then."""
import socket

import pytest
from conftest import driver_class as load
from rfblur.core import radiofacts as F


def facts_of(protocol, conn, options=None):
    got = []
    d = load(protocol)(conn, lambda ev, data=None: got.append((ev, data)), options or {})
    try:
        d.start()
    finally:
        d.alive = False
        try:
            d.stop()
        except Exception:
            pass
    said = [x for ev, x in got if ev == "facts"]
    assert said, "no facts event: %r" % [e for e, _ in got]
    assert d.describe()["facts"] == said[-1]
    clean, notes = F.clean(said[-1])
    assert clean == said[-1] and notes == [], notes                 # everything a driver says passes the core's own check
    return said[-1]


def udp_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def test_analog_gives_its_typed_frequency_in_hertz_and_fm(tmp_path):
    f = facts_of("analog", "analog:standin", {"frequency": "146.520 MHz", "licensed": True})
    assert f == {"mode": "fm", "can_transmit": True, "tx_hz": 146520000, "rx_hz": 146520000}
    f = facts_of("analog", "analog:standin", {"frequency": "146.520 MHz", "rx_frequency": "146.940", "licensed": True})
    assert f == {"mode": "fm", "can_transmit": True, "tx_hz": 146520000, "rx_hz": 146940000}          # a separate listening frequency
    f = facts_of("analog", "analog:standin", {"frequency": "whatever the dial says"})
    assert f == {"mode": "fm", "can_transmit": False}                 # a frequency that cannot be read is left out, not guessed


def test_aprs_says_whether_it_can_send_and_under_which_license():
    assert facts_of("aprs", "aprs:kiss:127.0.0.1:1", {"call": "W1AW-7", "sending": True}) == {"can_transmit": True, "needs": {"service": "amateur"}}
    assert facts_of("aprs", "aprs:kiss:127.0.0.1:1", {}) == {"can_transmit": False, "needs": {"service": "amateur"}}
    assert facts_of("aprs", "aprs:kiss:127.0.0.1:1", {"call": "WRXX123", "sending": True}) == {"can_transmit": True, "needs": {"service": "gmrs"}}


def test_meshcom_is_lora_on_an_amateur_network():
    assert facts_of("meshcom", "meshcom:udp:%d" % udp_port(), {}) == {"mode": "lora", "can_transmit": False, "needs": {"service": "amateur"}}


def test_a_lora_sdr_receiver_never_transmits_and_does_not_know_its_frequency():
    assert facts_of("lora-sdr", "sdr:udp:%d" % udp_port(), {}) == {"mode": "lora", "can_transmit": False}


def test_meshtastic_facts_come_from_its_lora_settings():
    from rfdrv_meshtastic.meshtastic_driver import lora_facts
    assert lora_facts({"region": "US", "use_preset": True, "modem_preset": "LONG_FAST", "tx_power": 0, "override_frequency": 0}) == {"mode": "lora", "bandwidth_hz": 250000, "region": "us", "region_label": "US"}
    assert lora_facts({"region": "EU_868", "use_preset": True, "modem_preset": "LONG_SLOW", "tx_power": 14, "override_frequency": 869.525}) == {
        "mode": "lora", "bandwidth_hz": 125000, "region": "eu_868", "region_label": "EU_868", "tx_power_dbm": 14, "tx_hz": 869525000, "rx_hz": 869525000, "duty_cycle_pct": 10}      # the EU_868 duty share is suggested (REGION_DUTY), as radio-meshtastic's own test says
    assert lora_facts({"region": "UNSET", "use_preset": False, "bandwidth": 62.5, "modem_preset": "LONG_FAST"}) == {"mode": "lora", "bandwidth_hz": 62500}
    assert F.clean(lora_facts({"region": "US", "use_preset": True, "modem_preset": "SHORT_TURBO"}))[1] == []


def test_meshcore_facts_come_from_the_settings_the_radio_reports():
    from rfdrv_meshcore.meshcore_driver import radio_facts
    assert radio_facts({"radio_freq": 910.525, "radio_bw": 62.5, "tx_power": 22}) == {"mode": "lora", "tx_hz": 910525000, "rx_hz": 910525000, "bandwidth_hz": 62500, "tx_power_dbm": 22}
    assert radio_facts({}) == {"mode": "lora"}
    assert radio_facts({"radio_freq": "x", "radio_bw": True, "tx_power": None}) == {"mode": "lora"}
    assert F.clean(radio_facts({"radio_freq": 869.525, "radio_bw": 250, "tx_power": 0}))[1] == []


def test_iridium_is_short_burst_data_and_sets_no_frequency(monkeypatch):
    import rfdrv_iridium.iridium_driver as I
    got = []
    d = I.IridiumDriver("iridium:serial:/dev/null", lambda ev, data=None: got.append((ev, data)), {})
    monkeypatch.setattr(d, "_open", lambda: None)
    monkeypatch.setattr(I.threading, "Thread", lambda *a, **k: type("T", (), {"start": lambda self: None})())
    d.start()
    assert [x for ev, x in got if ev == "facts"] == [{"mode": "sbd", "can_transmit": True}]
