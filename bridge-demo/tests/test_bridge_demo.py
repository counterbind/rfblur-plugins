"""The demo network on a real rfblur, inside it and in a process of its own: three of its rooms joined in a triangle by rfblur's bridges."""
import os, sys, time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from proof_world import H, World, wait  # noqa: E402


@pytest.fixture(scope="module", params=["inside", "own process"])
def w(request, tmp_path_factory):
    w = World(tmp_path_factory.mktemp("bd"), request.param, "bridge-demo", grants=[])
    w.rid = {}
    w.c.post("/api/kinds/link:bridge-demo.room", json={}, headers=H)
    for n in ("a", "b", "c"):
        w.rid[n] = w.c.post("/api/radios", json={"protocol": "link:bridge-demo.room", "conn": n, "label": n}, headers=H).json()["id"]
    for rid in w.rid.values():
        wait(lambda: next(r for r in w.c.get("/api/radios", headers=H).json() if r["id"] == rid)["status"]["state"] == "connected")
    yield w
    w.close()


def say(w, room, text, who="@m"):
    assert w.c.post(w.url("inbound"), json={"radio_id": w.rid[room], "text": text, "from_id": who}, headers=w.h("op")).status_code == 200


def into(w, room):
    return [x["text"] for x in w.c.get(w.url("sent"), headers=w.h("vw")).json() if x["radio"] == w.rid[room]]


def test_the_room_is_private_and_three_rooms_in_a_triangle_carry_once_and_never_echo(w):
    for x, y in (("a", "b"), ("b", "c"), ("c", "a")):
        r = w.c.post("/api/bridges", json={"a": {"radio": w.rid[x], "index": 0, "tag": x.upper(), "accept_plugin_word": True}, "b": {"radio": w.rid[y], "index": 0, "tag": y.upper(), "accept_plugin_word": True},
                                           "forward": "received"}, headers=H)
        assert r.status_code == 200, r.text
    say(w, "a", "tree down on the road")
    wait(lambda: into(w, "b") and into(w, "c"))
    for _ in range(2):                                   # each room's network gives back what was put into it, as it is and with the mark lost
        for n in ("a", "b", "c"):
            for t in into(w, n):
                say(w, n, t, "@echo")
                say(w, n, t.lstrip("»"), "@echo2")
        time.sleep(0.7)
    assert (len(into(w, "a")), len(into(w, "b")), len(into(w, "c"))) == (0, 1, 1)
    assert into(w, "b")[0].endswith("tree down on the road") and "@m" in into(w, "b")[0]            # an unverified member: the plain id and into(w, "b")[0].startswith("»")
