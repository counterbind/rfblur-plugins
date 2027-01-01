"""The small-files example against a real rfblur: two demo radios, and an air in the test that carries each frame the first radio's driver is asked to send to the
second radio as a heard data frame. Everything between (the grants, the one transmit gate, dark, the rate and the quota) is rfblur's own."""
import base64, os, time
import pytest

from proof_world import World, wait, H

GRANTS = ["radios:data@all?app=256,4660&rate=360/h"]
GRANT_ROWS = lambda rate: [("radios:read", 1, 1), ("radios:data@all?app=256,4660&rate=%s" % rate, 1, 1)]


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path, "inside", "files-demo", grants=GRANTS)
    ids = []
    for label in ("one", "two"):
        r = w.c.post("/api/radios", json={"protocol": "demo", "conn": label, "label": label, "options": {"period": 3600}}, headers=H)
        assert r.status_code == 200, r.text
        ids.append(r.json()["id"])
    wait(lambda: all(r["status"]["state"] == "connected" for r in w.c.get("/api/radios", headers=H).json()), 20)
    w.radios = ids
    w.air = []                                              # every frame the first radio was asked to send: (radio, args)
    radios = w.app.state.radios

    async def carry(radio, other):
        p = radios.proc(radio)
        real = p.call

        async def call(method, timeout=30, **args):
            if method != "send_data":
                return await real(method, timeout=timeout, **args)
            w.air.append((radio, args))
            radios.record(other, {"t": time.time(), "dir": "rx", "src": "!%s" % radio, "dst": "^all", "channel": args.get("channel") or 0, "kind": "data",
                                  "facts": [{"fact": "data", "app": args["app"], "src": "!%s" % radio, "channel": args.get("channel") or 0, "direct": False, "data_b64": args["data_b64"]}]})
            return {"packet_id": len(w.air), "bytes": 1}
        p.call = call
    w.carry = carry
    yield w
    w.close()


async def wire(w):
    await w.carry(w.radios[0], w.radios[1])
    await w.carry(w.radios[1], w.radios[0])


def start(w):
    w.cm.portal.call(lambda: wire(w))


def send(w, text, **more):
    body = dict({"radio": w.radios[0], "app": "256", "name": "note.txt", "text": text}, **more)
    return w.c.post(w.url("send"), json=body, headers=w.h("sam"))


def state(w):
    return w.c.get(w.url("state"), headers=w.h("sam")).json()


TEXT = "Meet at the old mill at six. " * 12


def test_a_file_crosses_in_pieces_and_is_kept_and_acknowledged(world):
    start(world)
    r = send(world, TEXT)
    assert r.status_code == 200, r.text
    x = r.json()
    assert x["pieces"] == 3 and x["status"] in ("waiting for the answer", "done")
    wait(lambda: state(world)["files"] and state(world)["sending"][0]["status"] == "done", 15)
    f = state(world)["files"][0]
    assert (f["name"], f["size"], f["radio"]) == ("note.txt", len(TEXT), world.radios[1])
    got = world.c.get(world.url("files/%d" % f["id"]), headers=world.h("sam"))
    assert got.content == TEXT.encode()
    assert len([a for r_, a in world.air if r_ == world.radios[0]]) == 1 + 3 + 1          # offer, three pieces, end; nothing twice
    assert all(a["app"] == "256" for _, a in world.air)


def test_a_rate_that_is_used_up_stops_the_transfer_and_resume_goes_on_from_the_next_frame(world):
    start(world)
    world.app.state.store.set_grants("files-demo", GRANT_ROWS("3/h"))
    r = send(world, TEXT).json()
    assert r["status"] == "held" and "rate limit" in r["why"] and r["left"] == 3 - 2         # offer + two pieces went; the fourth frame was held
    assert len(world.air) == 3
    world.app.state.phost.buckets.state.clear()                                              # the hour passes
    world.app.state.store.set_grants("files-demo", GRANT_ROWS("360/h"))
    r = world.c.post(world.url("xfers/%d/resume" % r["id"]), headers=world.h("sam")).json()
    assert r["status"] in ("waiting for the answer", "done")
    wait(lambda: state(world)["files"], 15)
    assert len([a for r_, a in world.air if r_ == world.radios[0]]) == 1 + 3 + 1                  # offer, three pieces, end: no frame sent twice
    assert world.c.get(world.url("files/%d" % state(world)["files"][0]["id"]), headers=world.h("sam")).content == TEXT.encode()


def test_nothing_is_sent_while_dark_and_the_transfer_goes_on_when_live(world):
    start(world)
    world.app.state.radios.is_dark = lambda: True
    r = send(world, TEXT).json()
    assert r["status"] == "held" and world.air == [] and r["why"]
    world.app.state.radios.is_dark = lambda: False
    r = world.c.post(world.url("xfers/%d/resume" % r["id"]), headers=world.h("sam")).json()
    wait(lambda: state(world)["files"], 15)
    assert state(world)["files"][0]["size"] == len(TEXT)


def test_without_the_data_grant_nothing_is_sent(world):
    start(world)
    world.app.state.store.set_grants("files-demo", [("radios:read", 1, 1)])
    r = send(world, TEXT).json()
    assert r["status"] == "held" and r["why"].startswith("Not allowed") and world.air == []


def test_another_app_number_is_refused_before_anything_is_sent(world):
    start(world)
    assert send(world, TEXT, app="257").status_code == 400
    world.app.state.store.set_grants("files-demo", [("radios:read", 1, 1), ("radios:data@all?app=4660", 1, 1)])
    r = send(world, TEXT).json()                                                              # 256 is not in this grant
    assert r["status"] == "held" and world.air == []


def test_the_quota_counts_every_frame(world):
    start(world)
    world.app.state.phost.budgets.set_quota("files-demo", "messages_per_hour", 2)
    r = send(world, TEXT).json()
    assert r["status"] == "held" and "quota" in r["why"] and len(world.air) == 2


def test_a_file_that_is_too_large_or_empty_is_refused(world):
    start(world)
    assert send(world, "").status_code == 400
    assert send(world, "x" * 20000).status_code == 400


# ---- the review (M4): strangers cannot restart, steer or confirm a transfer

def hear(w, radio, frame, src="!stranger", direct=False, app="256"):
    """A data frame the radio hears from `src`, as the driver would hand it over."""
    w.cm.portal.call(lambda: w.app.state.radios.record(radio, {"t": time.time(), "dir": "rx", "src": src, "dst": "^all", "channel": 0, "kind": "data",
                                                               "facts": [{"fact": "data", "app": app, "src": src, "channel": 0, "direct": direct, "data_b64": base64.b64encode(frame).decode()}]}))


def _x():
    from conftest import plugin_module
    return plugin_module("files-demo", "xfer")


def need(xid, *idx):
    frame = _x().frame
    return frame(b"N", xid, b"".join(i.to_bytes(2, "big") for i in idx))


@pytest.fixture
def X():
    from conftest import plugin_module
    return plugin_module("files-demo", "xfer")


def test_a_held_transfer_is_not_restarted_by_anything_heard(world, X):
    start(world)
    world.app.state.radios.is_dark = lambda: True
    r = send(world, TEXT).json()
    world.app.state.radios.is_dark = lambda: False
    assert r["status"] == "held"
    left = state(world)["sending"][0]["left"]
    for _ in range(3):
        hear(world, world.radios[0], X.frame(b"N", r["id"], b"\x00\x00"))
    time.sleep(0.5)
    assert world.air == [] and state(world)["sending"][0]["status"] == "held"          # only a person's Resume goes on
    assert state(world)["sending"][0]["left"] == left                                  # and what is heard does not steer which pieces it sends then


def test_a_stranger_cannot_confirm_a_file_sent_to_a_peer(world, X):
    start(world)
    r = send(world, TEXT, peer="!friend").json()
    assert r["status"] == "waiting for the answer" or r["status"] == "sending"
    hear(world, world.radios[0], X.frame(b"A", r["id"]), src="!stranger", direct=True)           # a spoofed "all received"
    time.sleep(0.4)
    assert state(world)["sending"][0]["status"] != "done"
    hear(world, world.radios[0], X.frame(b"A", r["id"]), src="!friend", direct=False)            # not direct: not a peer's own answer
    time.sleep(0.2)
    assert state(world)["sending"][0]["status"] != "done"
    hear(world, world.radios[0], X.frame(b"A", r["id"]), src="!friend", direct=True)
    wait(lambda: state(world)["sending"][0]["status"] == "done", 10)


def test_a_stranger_cannot_make_the_file_go_out_again_and_again(world, X):
    start(world)
    r = send(world, TEXT, peer="!friend").json()
    sent = len(world.air)
    for _ in range(5):
        hear(world, world.radios[0], need(r["id"], 0, 1, 2), src="!stranger", direct=True)
    time.sleep(0.6)
    assert len(world.air) == sent                                                               # nothing went out for a stranger's need frames


def test_transfer_ids_come_from_the_random_source(world, X, monkeypatch):
    import itertools
    n = itertools.count(0xDEAD0000)
    monkeypatch.setattr(X.secrets, "randbits", lambda bits: next(n))                 # 32 random bits are what a transfer id is made of
    start(world)
    ids = [send(world, "x" * 50 + str(i)).json()["id"] for i in range(3)]
    assert ids == [0xDEAD0000, 0xDEAD0001, 0xDEAD0002]


def test_a_file_sent_to_a_channel_takes_answers_from_the_first_to_answer_only(world, X):
    async def one_way():
        await world.carry(world.radios[0], world.radios[1])             # radio two hears; nobody answers by itself
    world.cm.portal.call(one_way)
    r = send(world, TEXT).json()
    assert r["status"] == "waiting for the answer"
    hear(world, world.radios[0], need(r["id"], 0), src="!s1")             # the first to answer: heard
    wait(lambda: state(world)["sending"][0]["status"] != "sending", 10)
    hear(world, world.radios[0], X.frame(b"A", r["id"]), src="!s2")       # another source says "all received": not heard
    time.sleep(0.4)
    assert state(world)["sending"][0]["status"] != "done"
    hear(world, world.radios[0], X.frame(b"A", r["id"]), src="!s1")
    wait(lambda: state(world)["sending"][0]["status"] == "done", 10)


def test_the_manifest_asks_for_no_control_of_the_radio():
    """(review M1) sending data frames needs radios:data only; the example must not teach plugins to ask for control of the radio."""
    import json
    m = json.load(open(os.path.join(os.path.dirname(__file__), "..", "rfblur-plugin.json")))
    scopes = [x for x in m["requires"]] + [o["scope"] for o in m["optional"]]
    assert not any(s.startswith("radios:control") for s in scopes) and any(s.startswith("radios:data") for s in scopes)
