"""radio-sms fed by a companion stream (sms:tcp:fd:N): one JSON object a line, inbound messages and outbound sends,
receive/transmit gated by companion_input. A socketpair stands in for the stream rfblur hands over."""
import json, socket
import pytest

import rfdrv_sms.sms_driver as S
from conftest import wait_until


@pytest.fixture(autouse=True)
def fresh_descriptors():
    S._FDS_TAKEN.clear()
    yield
    S._FDS_TAKEN.clear()


def start(opts=None):
    """(driver, events, the far end of the stream)"""
    a, b = socket.socketpair()
    S._FDS_TAKEN.clear()
    ev = []
    d = S.SmsDriver("sms:tcp:fd:%d" % b.detach(), lambda kind, data=None: ev.append((kind, data)),
                    dict({"companion_input": True}, **(opts or {})))
    d.start()
    return d, ev, a


def send(far, obj):
    far.sendall((json.dumps(obj) + "\n").encode())


def messages(ev):
    return [f for k, x in ev if k == "packet" for f in x["facts"] if f["fact"] == "message"]


def nodes(ev):
    return [f for k, x in ev if k == "packet" for f in x["facts"] if f["fact"] == "node"]


def states(ev):
    return [(x["state"], x.get("error")) for k, x in ev if k == "status"]


def test_the_replayed_inbox_is_marked_stored_and_live_messages_are_not():
    """rfbind puts "stored": true on each of the up-to-200 inbox messages it replays on connect; a live message has no
    stored key. A stored message should not alert as new."""
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        send(far, {"event": "sms", "id": "r1", "number": "+15551234567", "text": "old one", "state": "received", "stored": True})
        send(far, {"event": "sms", "id": "l1", "number": "+15551234567", "text": "new one", "state": "received"})
        assert wait_until(lambda: len(messages(ev)) == 2, 5)
        byid = {x["packet_id"]: x for k, x in ev if k == "packet"}
        assert byid["r1"]["info"]["stored"] is True and byid["l1"]["info"]["stored"] is False
    finally:
        d.stop()
        far.close()


def test_stream_fd_parsing():
    assert S.stream_fd("sms:tcp:fd:7") == 7
    assert S.stream_fd("sms:mm") is None
    assert S.stream_fd("sms:mm:1") is None
    with pytest.raises(S.RadioError):
        S.stream_fd("sms:tcp:")
    with pytest.raises(S.RadioError):
        S.stream_fd("sms:tcp:fd:")


def test_an_inbound_message_becomes_a_node_and_a_message():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        send(far, {"event": "sms", "id": "42", "number": "+15551234567", "text": "hello there", "timestamp": "2026-03-01T10:02:00-05:00", "state": "received"})
        assert wait_until(lambda: messages(ev), 5)
        m = messages(ev)[0]
        assert m["text"] == "hello there" and m["from_id"] == "+15551234567" and m["peer"] == "+15551234567"
        assert nodes(ev)[0]["node_id"] == "+15551234567"
    finally:
        d.stop()
        far.close()


def test_the_same_id_is_not_delivered_twice():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        for _ in range(2):
            send(far, {"event": "sms", "id": "99", "number": "+15550000000", "text": "once", "state": "received"})
        assert wait_until(lambda: messages(ev), 5)
        import time
        time.sleep(0.3)
        assert len(messages(ev)) == 1                       # replayed/duplicated id is deduped
    finally:
        d.stop()
        far.close()


def test_unknown_events_and_a_number_not_on_the_list_make_no_message():
    d, ev, far = start({"allow": ["+15551112222"]})
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        send(far, {"event": "state", "modem": "something"})         # unknown-to-us event: ignored
        send(far, {"event": "done"})                                # ignored
        send(far, {"event": "sms", "id": "1", "number": "+19998887777", "text": "stranger", "state": "received"})
        assert wait_until(lambda: any(k == "packet" for k, _ in ev), 5)
        import time
        time.sleep(0.2)
        assert messages(ev) == [] and nodes(ev) == []               # logged only, not shown
    finally:
        d.stop()
        far.close()


def test_a_send_writes_an_op_send_line_when_transmit_is_allowed():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        ack = d.send_text("on my way", peer="+15551234567")
        assert ack["ack"] == "sent"
        far.settimeout(5)
        line = far.recv(4096).decode().strip()
        assert json.loads(line) == {"op": "send", "number": "+15551234567", "text": "on my way"}
    finally:
        d.stop()
        far.close()


def test_nothing_is_sent_when_the_core_does_not_allow_transmit():
    d, ev, far = start({"companion_input": False})
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        with pytest.raises(S.RadioError):
            d.send_text("blocked", peer="+15551234567")
    finally:
        d.stop()
        far.close()


def test_the_stream_ending_is_an_error_so_rfblur_opens_it_again():
    d, ev, far = start()
    try:
        assert wait_until(lambda: d.state == "connected", 5)
        far.close()
        assert wait_until(lambda: any(s == "error" for s, _ in states(ev)), 5)
    finally:
        d.stop()
