"""Parts of the Reticulum driver checked without a Loom: its answers to Loom's events and calls, with Loom's API faked."""
import base64, os, threading
import pytest

from rfblur.core.store import Store
from rfblur.drivers.base import RadioError
from rfdrv_reticulum import rooms_and_notes as RN
from rfdrv_reticulum.reticulum_driver import ReticulumDriver

PEER, ME = "ab" * 16, "cd" * 16


def driver(tmp_path, groups=(), api=None):
    """A driver as start() leaves it, with no Loom: Loom's API answers from `api` (method, path, body) -> value."""
    out = []
    d = ReticulumDriver("loom:", lambda kind, data: out.append((kind, data)), {"dir": str(tmp_path)})
    d.names, d.asked, d.alias, d.me = {}, set(), {}, {"id": ME, "name": "Base"}
    d.groups, d.group_map, d.copies, d.copy_lock = [], RN.GroupMap(str(tmp_path)), {}, threading.Lock()
    d.state_groups = list(groups)
    calls = []

    def fake(method, path, body=None, timeout=30, raw=False):
        calls.append((method, path, body))
        if path == "/api/groups" and method == "GET":
            return {"groups": list(d.state_groups)}
        if path.startswith("/api/groups/") and method == "DELETE":
            d.state_groups = [g for g in d.state_groups if g["id"] != path.rsplit("/", 1)[1]]
            return {}
        return api(method, path, body) if api else {}
    d._api = fake
    return d, out, calls


def packets(out):
    return [data for kind, data in out if kind == "packet"]


def test_a_sideband_position_with_battery_keeps_the_node_and_the_position(tmp_path):
    d, out, _ = driver(tmp_path)
    d._event("position", {"address": PEER, "name": "Phone", "lat": 44.26, "lon": -72.58, "alt": 250, "battery": 87})
    s = Store(":memory:")
    for p in packets(out):
        s.record_packet("rn1", p)                        # an unknown fact kind would raise here and keep nothing
    n = s.node("rn1", PEER)
    assert n and n["long_name"] == "Phone" and n["battery"] == 87 and abs(n["lat"] - 44.26) < 1e-9


def test_a_deleted_group_does_not_renumber_the_later_ones(tmp_path):
    a, b, c = ({"id": x * 16, "name": n, "members": [PEER], "created_t": t} for x, n, t in (("11", "A", 1), ("22", "B", 2), ("33", "C", 3)))
    d, out, calls = driver(tmp_path, [a, b])
    assert [(ch["index"], ch["name"]) for ch in d.channels()] == [(0, "A"), (1, "B")]
    d.clear_channel(0)
    assert [(ch["index"], ch["name"]) for ch in d.channels()] == [(1, "B")]       # B keeps channel 1, and its history with it
    d.state_groups.append(c)
    assert [(ch["index"], ch["name"]) for ch in d.channels()] == [(1, "B"), (2, "C")]   # a new group never takes A's old number
    with pytest.raises(RadioError):
        d.clear_channel(0)
    again, _, _ = driver(tmp_path, [b, c])               # kept across restarts
    assert [(ch["index"], ch["name"]) for ch in again.channels()] == [(1, "B"), (2, "C")]
    assert oct(os.stat(tmp_path / "groups.json").st_mode)[-3:] == "600"


def test_a_message_for_an_unknown_group_is_not_a_direct_message(tmp_path):
    d, out, _ = driver(tmp_path)
    d._incoming({"peer": PEER, "grp": "99" * 16, "hash": "ee" * 16, "content": "for the old group"})
    assert not [f for p in packets(out) for f in p["facts"] if f["fact"] == "message"]
    g = {"id": "11" * 16, "name": "A", "members": [PEER], "created_t": 1}
    d.state_groups = [g]
    d._incoming({"peer": PEER, "grp": g["id"], "hash": "ff" * 16, "content": "for A"})
    m = [f for p in packets(out) for f in p["facts"] if f["fact"] == "message"]
    assert [(f["text"], f["channel"], f["peer"]) for f in m] == [("for A", 0, None)]


def test_a_group_message_is_delivered_when_any_member_has_it(tmp_path):
    g = {"id": "11" * 16, "name": "A", "members": [PEER, "ef" * 16, "aa" * 16], "created_t": 1}
    d, out, _ = driver(tmp_path, [g], api=lambda m, p, b: {"messages": [{"hash": h} for h in ("01" * 16, "02" * 16, "03" * 16)]} if p.endswith("/messages") else {})
    sent = d.send_text("hello all", channel=0)
    acks = lambda: [f["ack"] for p in packets(out) for f in p["facts"] if f["fact"] == "ack" and f["packet_id"] == sent["packet_id"]]
    d._ack("01" * 16, "failed")                          # the first member is away
    assert acks() == []
    d._ack("02" * 16, "delivered")
    assert acks() == ["delivered"]
    d._ack("03" * 16, "failed")
    assert acks() == ["delivered"]                       # still delivered, said once
    d2, out2, _ = driver(tmp_path, [g], api=lambda m, p, b: {"messages": [{"hash": h} for h in ("04" * 16, "05" * 16)]} if p.endswith("/messages") else {})
    s2 = d2.send_text("nobody home", channel=0)
    d2._ack("04" * 16, "failed")
    d2._ack("05" * 16, "rejected")
    assert [f["ack"] for p in packets(out2) for f in p["facts"] if f["fact"] == "ack" and f["packet_id"] == s2["packet_id"]] == ["failed: not delivered"]


def test_large_answers_are_handed_over_as_a_file_not_in_one_line(tmp_path):
    big, small = os.urandom(ReticulumDriver.INLINE + 1), b"hello"
    files = {"f1": big, "f2": small}
    d, out, _ = driver(tmp_path, api=lambda m, p, b: {"files": [{"id": k, "name": k + ".bin"} for k in files]} if p == "/api/files" else
                       files[p.rsplit("/", 1)[1]] if p.startswith("/api/files/") else big if p.endswith("/audio") else {})
    assert base64.b64decode(d.file("f2")["data_b64"]) == small
    f = d.file("f1")
    assert "data_b64" not in f and f["name"] == "f1.bin" and f["size"] == len(big)
    assert os.path.dirname(f["path"]) == str(tmp_path / "handover") and open(f["path"], "rb").read() == big
    assert oct(os.stat(f["path"]).st_mode)[-3:] == "600"
    v = d.voicemail_audio("1700000000-0123abcd")
    assert isinstance(v, dict) and open(v["path"], "rb").read() == big
    os.utime(f["path"], (1, 1))                          # one the server never took: removed at the next hand-over
    d.file("f1")
    assert not os.path.exists(f["path"])


def test_an_lxmf_messages_own_time_is_its_sent_time(tmp_path):
    """Loom gives an LXMF message's time stamp (its sender's clock) as t: kept as the sent time, beside when it came in."""
    import time
    d, out, _ = driver(tmp_path)
    wrote = time.time() - 5000
    d._incoming({"peer": PEER, "hash": "a1" * 16, "content": "written a while ago", "t": wrote})
    d._incoming({"peer": PEER, "hash": "a2" * 16, "content": "no time given"})
    d._incoming({"peer": PEER, "hash": "a3" * 16, "content": "not a time", "t": "soon"})
    got = [(p["t"], f) for p in packets(out) for f in p["facts"] if f["fact"] == "message"]
    assert got[0][1]["t_sent"] == wrote and got[0][0] > wrote + 4000           # the packet's own time is still when it came in
    assert "t_sent" not in got[1][1] and "t_sent" not in got[2][1]
    s = Store(":memory:")
    for p in packets(out):
        s.record_packet("rt1", p)
    assert [m["t_sent"] for m in s.messages("rt1", peer=PEER)] == [wrote, None, None]


# ---- the link to Loom, and what Loom may hand over
def test_figures_from_a_peer_that_cannot_be_are_left_out(tmp_path):
    d, out, _ = driver(tmp_path)
    d._event("position", {"address": PEER, "lat": 44.26, "lon": -72.58, "alt": 1e300, "battery": float("nan")})
    d._event("position", {"address": PEER, "lat": 4426, "lon": -72.58})                    # no place on the Earth: nothing of it
    d._event("position", {"address": PEER, "lat": float("inf"), "lon": float("nan")})
    d._event("position", {"address": PEER, "lat": "44", "lon": [1]})
    d._event("peer", {"hash": PEER, "name": "Phone", "hops": -1e300})
    got = packets(out)
    assert len(got) == 2 and got[1]["hops"] is None
    assert [f["fact"] for f in got[0]["facts"]] == ["node", "position"] and got[0]["facts"][1]["alt"] is None and "battery" not in got[0]["facts"][0]
    import json
    json.dumps(got, allow_nan=False)


def test_a_loom_that_cannot_be_reached_is_said_in_plain_words(tmp_path):
    import socket
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()      # nothing listens there
    d = ReticulumDriver("loom:http://127.0.0.1:%d" % port, lambda kind, data: None, {"dir": str(tmp_path)})
    d.url, d.token = "http://127.0.0.1:%d" % port, "t"
    with pytest.raises(RadioError) as e:
        d._api("GET", "/api/status")
    assert str(e.value) == "Loom does not answer. The connection was refused."


class _Loom:
    """Loom's event link, stood in for: each connection hands over `lines`, then ends as `end` says."""
    def __init__(self, lines=(), end="closed"):
        self.lines, self.end, self.times, self.sent = list(lines), end, [], []

    def connect(self, url, **kw):
        import time
        self.times.append(time.time())
        if self.end == "refused":
            raise ConnectionRefusedError(111, "Connection refused")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def send(self, text):
        self.sent.append(text)

    def __iter__(self):
        yield from self.lines
        if self.end == "cut":
            raise RuntimeError("no close frame received or sent")


def _linked(tmp_path, monkeypatch, loom, low=0.05):
    import websockets.sync.client as W
    from rfdrv_reticulum import reticulum_driver as R
    from rfdrv_reticulum.link import Backoff
    waits = []

    class Slow(Backoff):
        def next(self):
            waits.append(super().next())
            return low
    monkeypatch.setattr(R, "Backoff", Slow)
    monkeypatch.setattr(W, "connect", loom.connect)
    d, out, _ = driver(tmp_path)
    d.url, d.token, d.stopping = "http://127.0.0.1:1", "t", False
    d._learn_me = lambda: None
    d._rooms_catch_up = lambda: None
    t = threading.Thread(target=d._events, daemon=True)
    t.start()
    return d, out, waits, t


def test_a_loom_whose_link_drops_is_connected_to_again_at_once_and_one_that_is_away_less_and_less_often(tmp_path, monkeypatch):
    from conftest import wait_until
    loom = _Loom(end="cut")
    d, out, waits, t = _linked(tmp_path, monkeypatch, loom)
    try:
        assert wait_until(lambda: len(waits) >= 8, 10)
        assert all(1.5 <= w <= 2 for w in waits[:8]), waits                                # it had worked each time: the shortest wait, every time
        said = [x["error"] for k, x in out if k == "status" and x["state"] == "connecting"]
        assert said and all(e == "The connection to Loom was lost. Trying again in 1 s." for e in said), said      # (the wait is cut short here)
        assert [x for k, x in out if k == "status" and x["state"] == "connected"]
        assert len([x for k, x in out if k == "log" and "no close frame" in x["text"]]) == 1      # the technical text: in the log, once
    finally:
        d.stopping = True
        t.join(5)
    d, out, waits, t = _linked(tmp_path, monkeypatch, _Loom(end="refused"))                # one that is away
    try:
        assert wait_until(lambda: len(waits) >= 8, 10)
        for wait, most in zip(waits, (2, 4, 8, 16, 32, 60, 60, 60)):
            assert most * 0.75 <= wait <= most, waits
        assert not [x for k, x in out if k == "status" and x["state"] == "connected"]
    finally:
        d.stopping = True
        t.join(5)


def test_noise_on_the_link_to_loom_is_passed_over_and_the_next_event_is_read(tmp_path, monkeypatch):
    import json
    from conftest import garbage, wait_until
    good = json.dumps({"ev": "peer", "data": {"hash": PEER, "name": "After the noise"}})
    noise = [p.decode("latin-1") for p in garbage(2, good.encode(), big=50000)] + ["", "null", "[]", "7", '"x"', '{"ev": "position", "data": 5}', '{"ev": "message", "data": {"x": 1}}',
                                                                                   '{"ev": "peer", "data": {}}', "[" * 5000, '{"ev": "position", "data": {"lat": 1, "lon": 2}}', b"\xff\xfe\x00"]
    loom = _Loom(lines=noise + [good], end="cut")
    d, out, waits, t = _linked(tmp_path, monkeypatch, loom)
    try:
        assert wait_until(lambda: [p for p in packets(out) if p["facts"][0].get("long_name") == "After the noise"], 10)
        assert t.is_alive() and wait_until(lambda: len(loom.times) >= 3, 10)               # still running, link after link
        assert not [x for k, x in out if k == "status" and x["state"] == "error"]
    finally:
        d.stopping = True
        t.join(5)


def test_a_direct_message_is_keyed_and_a_group_message_says_nothing(tmp_path):
    d, out, _ = driver(tmp_path)
    d._incoming({"peer": PEER, "hash": "b1" * 16, "content": "direct", "extra": {"fields": []}})
    g = {"id": "11" * 16, "name": "A", "members": [PEER], "created_t": 1}
    d.state_groups = [g]
    d._incoming({"peer": PEER, "grp": g["id"], "hash": "b2" * 16, "content": "to the group"})
    m = [f for p in packets(out) for f in p["facts"] if f["fact"] == "message"]
    assert [(f["text"], f.get("auth")) for f in m] == [("direct", "keyed"), ("to the group", None)]


def test_an_unverified_or_unreported_signature_is_never_keyed(tmp_path):
    d, out, _ = driver(tmp_path)
    d._incoming({"peer": PEER, "hash": "c1" * 16, "content": "checked", "extra": {"fields": []}})
    d._incoming({"peer": PEER, "hash": "c2" * 16, "content": "unchecked", "extra": {"fields": [], "unverified": True}})
    d._incoming({"peer": PEER, "hash": "c3" * 16, "content": "no report"})
    m = [f for p in packets(out) for f in p["facts"] if f["fact"] == "message"]
    assert [(f["text"], f.get("auth")) for f in m] == [("checked", "keyed"), ("unchecked", None), ("no report", None)]


def test_calls_that_send_packets_are_declared_as_transmitting():
    """(review L6) ending a call, leaving a room and changing the propagation node each put packets on the network: they go through the one transmit gate."""
    for name in ("voice_hangup", "rooms_leave", "set_propagation"):
        assert name in ReticulumDriver.transmits and name not in ReticulumDriver.quiet, name
