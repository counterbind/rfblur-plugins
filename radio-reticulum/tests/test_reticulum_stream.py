"""The reticulum:stream: companion path: parsing the form, and the loopback bridge that gives Loom a TCPClientInterface
to dial while the bytes go to the socket rfbind handed over. No real Loom here (see tests/helpers and the integration
smoke); these cover the bridge mechanics, which is the only new code."""
import socket, time
import pytest

import rfdrv_reticulum.reticulum_driver as R
from rfdrv_reticulum.reticulum_driver import ReticulumDriver
from conftest import wait_until


@pytest.fixture(autouse=True)
def fresh_descriptors():
    R._FDS_TAKEN.clear()
    yield
    R._FDS_TAKEN.clear()


def test_parse_conn_knows_the_stream_form_and_the_old_forms():
    assert R.parse_conn("reticulum:stream:fd:7") == ("stream", 7)
    assert R.parse_conn("loom:") == ("managed", None)
    assert R.parse_conn("rns:192.0.2.5:4242") == ("managed", ("192.0.2.5", 4242))
    k, t = R.parse_conn("loom:http://127.0.0.1:8080")
    assert k == "remote" and t == "http://127.0.0.1:8080"
    for bad in ("reticulum:stream:", "reticulum:stream:fd:", "reticulum:stream:fd:x"):
        with pytest.raises(R.RadioError):
            R.parse_conn(bad)


def _driver_for_bridge(tmp_path):
    d = ReticulumDriver("reticulum:stream:fd:0", lambda *a: None, {"dir": str(tmp_path)})
    d.dir, d.stopping, d.bridge = str(tmp_path), False, None
    downs = []
    d._bridge_down = lambda why: downs.append(why)          # stand in for os._exit so the test process survives
    return d, downs


def test_the_bridge_accepts_one_connection_closes_the_listener_and_pumps_both_ways(tmp_path):
    far, inherited = socket.socketpair()                    # far = rfbind's Reticulum node side; inherited = the fd handed over
    fd = inherited.detach()
    d, downs = _driver_for_bridge(tmp_path)
    try:
        host, port = d._start_bridge(fd)
        assert host == "127.0.0.1"
        loom = socket.create_connection((host, port), timeout=5)    # Loom's TCPClientInterface dialing the bridge
        assert wait_until(lambda: d.bridge.get("peer") is not None, 5)
        with pytest.raises(OSError):                        # only one connection: the listener is closed after it
            socket.create_connection((host, port), timeout=1)
        loom.sendall(b"to-rfbind\n")                        # Loom -> inherited socket
        far.settimeout(5)
        assert far.recv(32) == b"to-rfbind\n"
        far.sendall(b"from-rfbind\n")                       # inherited socket -> Loom
        loom.settimeout(5)
        assert loom.recv(32) == b"from-rfbind\n"
        d.stopping = False
        loom.close()                                        # the stream ending brings the radio down so rfblur reopens it
        assert wait_until(lambda: downs, 5)
        assert downs[0] == "The companion stream ended."   # the real _bridge_down adds the "opens again" suffix + os._exit
    finally:
        d.stopping = True
        try:
            far.close()
        except OSError:
            pass


def test_the_bridge_port_is_kept_so_a_restart_dials_the_same_one(tmp_path):
    d, _ = _driver_for_bridge(tmp_path)
    first = d._bridge_port()
    assert 1024 <= first <= 65535
    assert d._bridge_port() == first                        # read back from the radio's bridge.port, not a fresh pick
    assert (tmp_path / "bridge.port").read_text().strip() == str(first)


def test_a_descriptor_is_taken_only_once(tmp_path):
    far, inherited = socket.socketpair()
    fd = inherited.detach()
    s = R.take_fd(fd)
    try:
        with pytest.raises(R.RadioError):
            R.take_fd(fd)                                   # a stale form on restart is refused, not re-adopted
    finally:
        s.close()
        far.close()
