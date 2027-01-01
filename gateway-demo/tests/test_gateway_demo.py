"""The gateway demo against a stand-in outside service on 127.0.0.1, inside rfblur and in a process of its own."""
import os, socket, sys, threading, time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from proof_world import H, World, wait  # noqa: E402
from rfblur.plugin_host import sockets as SK  # noqa: E402

PROTO = "link:gateway-demo.mail"
OPEN = "gateway-demo"


class Outside:
    """The stand-in mail and text service: SEND lines are kept in .got, FETCH answers what was put in .queue."""

    def __init__(self):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(16)
        self.port = self.srv.getsockname()[1]
        self.got, self.queue, self.conns = [], [], 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conns += 1
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        try:
            buf = b""
            while b"\n" not in buf:
                d = c.recv(65536)
                if not d:
                    return
                buf += d
            line = buf.split(b"\n")[0].decode("utf-8", "replace")
            if line.startswith("SEND\t"):
                self.got.append(line.split("\t")[1:])
                c.sendall(b"OK\n")
            elif line == "FETCH":
                out, self.queue = self.queue, []
                c.sendall(("".join("MSG\t%s\t%s\t%s\n" % m for m in out) + "END\n").encode())
        except OSError:
            pass
        finally:
            c.close()

    def stop(self):
        self.srv.close()


@pytest.fixture(params=["inside", "own process"])
def box(request, tmp_path):
    w = World(tmp_path, request.param, "gateway-demo", grants=[])
    w.out, w.mine = Outside(), Outside()
    assert w.c.put("/api/plugins/v2/gateway-demo/endpoints/outside", json={"host": "127.0.0.1", "port": w.out.port}, headers=H).status_code == 200
    w.c.post("/api/kinds/" + PROTO, json={}, headers=H)
    w.rid = w.c.post("/api/radios", json={"protocol": PROTO, "conn": "mail-1", "label": "Mail"}, headers=H).json()["id"]
    wait(lambda: next(r for r in w.c.get("/api/radios", headers=H).json() if r["id"] == w.rid)["status"]["state"] == "connected")
    w.store = w.app.state.store
    w.ann = w.store.add_person("Ann Contact", (), addresses=[{"net": PROTO, "id": "ann@example.test", "label": ""}])
    w.store.add_person("Ann Contact", ())                       # another contact with the same name and no address: never the sender
    yield w
    w.out.stop()
    w.mine.stop()
    w.close()


def poll(w):
    return w.c.post(w.url("poll"), headers=w.h("op"))


def inbox(w):
    return [m for m in w.c.get("/api/radios/%s/messages?peer=ann@example.test" % w.rid, headers=H).json() if m["direction"] == "rx"]


def state(w):
    return w.c.get(w.url("state"), headers=w.h("vw")).json()


def say(w, who, text="hello", to="ann@example.test"):
    hdr = H if who is None else w.h(who)
    return w.c.post("/api/radios/%s/messages" % w.rid, json={"text": text, "peer": to}, headers=hdr)


# ---- inbound is untrusted
def test_what_arrives_is_plain_text_cut_to_size_and_matched_to_a_contact_by_its_address(box):
    box.out.queue = [("text/plain", "Ann@Example.test", "the road is open\x07\x1b[31m"), ("text/html", "ann@example.test", "<script>x</script>"),
                     ("text/plain", "not an address", "hi"), ("text/plain", "ann@example.test", "x" * 5000), ("text/plain", "ann@example.test", " ")]
    assert poll(box).json() == {"kept": 2}
    got = inbox(box)
    assert [len(m["text"]) for m in got] == [len("the road is open[31m"), 1000] and got[0]["text"] == "the road is open[31m"
    assert state(box)["dropped"] == {"not plain text": 1, "sender is not an address": 1, "empty": 1}
    assert got[0]["from_name"] == "ann@example.test" and got[0]["from_id"] == "ann@example.test"               # a claim, not a name
    assert state(box)["matches"] == {"ann@example.test": "Ann Contact"}                                      # the contact is a hint only
    assert box.store.person_of(box.rid, "ann@example.test") == box.ann                       # the contact is the one with the address, not the one with the name


def test_a_stranger_stays_an_address_and_one_fetch_keeps_few(box):
    box.out.queue = [("text/plain", "bob@example.test", "hello from a stranger")] + [("text/plain", "bob@example.test", "n%d" % i) for i in range(30)]
    assert poll(box).json() == {"kept": 20}
    msgs = box.c.get("/api/radios/%s/messages?peer=bob@example.test" % box.rid, headers=H).json()
    assert msgs and all(m["from_name"] == "bob@example.test" for m in msgs)
    assert state(box)["dropped"] == {"more than 20 in one fetch": 11}


# ---- outbound only for a person who sent it
def test_a_person_who_sends_goes_out_in_their_name_and_anything_else_goes_out_for_nobody(box):
    assert say(box, "op", "from a person").status_code == 200
    assert say(box, None, "from the program token").status_code == 200
    box.c.portal.call(lambda: box.app.state.radios.send_text(box.rid, "from a rule", peer="ann@example.test", automatic=True)) if False else None
    assert box.out.got == [["op", "ann@example.test", "from a person"], ["-", "ann@example.test", "from the program token"]]


def test_an_automatic_send_acts_for_nobody_even_with_a_name_given_without_a_gesture(box):
    radios = box.app.state.radios
    box.c.portal.call(lambda: radios.send_text(box.rid, "by a rule", peer="ann@example.test", automatic=True, sender="op", own_call=False))
    assert box.out.got == [["-", "ann@example.test", "by a rule"]]


def test_a_persons_own_relay_is_used_only_for_that_person_on_purpose(box):
    assert box.c.put("/api/plugins/v2/gateway-demo/person-addresses", json={"allowed": True}, headers=H).status_code == 200
    box.c.put("/api/plugins/v2/gateway-demo/person-addresses", json={"local_allowed": True}, headers=H)
    r = box.c.put("/api/plugins/v2/gateway-demo/mine/settings", json={"mine": {"host": "127.0.0.1", "port": box.mine.port}}, headers=w_h(box, "op"))
    assert r.status_code == 200, r.text
    assert say(box, "op", "mine").status_code == 200
    assert box.mine.got == [["op", "ann@example.test", "mine"]] and box.out.got == []
    assert say(box, None, "token").status_code == 200                                  # nobody acting: the service, never the person's relay
    radios = box.app.state.radios
    box.c.portal.call(lambda: radios.send_text(box.rid, "rule", peer="ann@example.test", automatic=True, sender="op", own_call=False))
    assert [g[2] for g in box.out.got] == ["token", "rule"] and len(box.mine.got) == 1


def w_h(box, who):
    return box.h(who)


def test_a_send_to_something_that_is_not_an_address_is_refused(box):
    r = say(box, "op", "x", to="not an address")
    assert r.status_code >= 400 and box.out.got == []


# ---- dark and radio silence
def off_the_machine(monkeypatch):
    monkeypatch.setattr(SK, "on_this_machine", lambda ips, flag: False)


@pytest.mark.parametrize("level", ["dark", "silence"])
def test_while_dark_or_silent_nothing_is_fetched_or_sent_and_the_service_off_this_machine_is_not_reached(box, monkeypatch, level):
    off_the_machine(monkeypatch)                                                       # as if the service were another machine
    box.out.queue = [("text/plain", "ann@example.test", "before")]
    assert poll(box).json() == {"kept": 1} and say(box, "op", "live").status_code == 200   # live: both work
    n = box.out.conns
    assert box.c.post("/api/dark", json={"on": True, "level": level}, headers=H).status_code == 200
    box.out.queue = [("text/plain", "ann@example.test", "during")]
    r = poll(box)
    assert (r.status_code == 200 and "dark" in r.json().get("skipped", "").lower()) or r.status_code >= 400
    r = say(box, "op", "dark send")
    assert r.status_code >= 400 and "dark" in r.text.lower()
    assert box.out.conns == n and len(box.out.got) == 1
    assert box.c.post("/api/dark", json={"on": False}, headers=H).status_code == 200
    assert poll(box).json() == {"kept": 1}                                             # back live: what waited is fetched


def test_in_dark_the_plugin_does_not_even_ask_a_service_that_is_on_this_machine(box):
    n = box.out.conns
    assert box.c.post("/api/dark", json={"on": True}, headers=H).status_code == 200
    assert poll(box).json() == {"skipped": "rfblur is dark."} and box.out.conns == n
    assert box.c.post("/api/dark", json={"on": False}, headers=H).status_code == 200
