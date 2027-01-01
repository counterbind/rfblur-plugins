"""A network of the plugin's own that joins rfblur's bridges (interface 3, links).

It does no routing. It says its one room is private (`private: True`), hands what rfblur sends into it to `send`, and gives what its members write to
`ctx.link_receive`. Everything a bridge is (the mark, the rate, the switch, what is forwarded, dark) is rfblur's, the same for every network.
"""
import collections, time

from rfblur.plugin_api import HTTPException

KEPT = 100


def setup(ctx):
    sent = collections.deque(maxlen=KEPT)

    def send(method, args):
        sent.appendleft({"t": time.time(), "radio": args["radio_id"], "text": args["text"], "sender": args.get("sender")})
        return {"packet_id": "bd%d" % len(sent), "ack": "sent"}

    ctx.link("room", "Bridge demo room", send=send, channels=[{"index": 0, "name": "Demo room", "private": True, "fp": "bridge-demo-room-1"}],      # private and fp are this plugin's word; an administrator accepts that when bridging
             direct=False, transmits=False)

    @ctx.router.post("/api/p/bridge-demo/inbound")
    def inbound(body: dict, who=ctx.need("operator")):
        """A member writes in the room: {radio_id, text, from_id?, from_name?}."""
        text = str(body.get("text") or "")[:500]
        if not text.strip():
            raise HTTPException(400, "Write some words.")
        ctx.link_receive(str(body.get("radio_id") or ""), {"channel": 0, "from_id": str(body.get("from_id") or "@member")[:64],
                                                          "from_name": str(body.get("from_name") or "Member")[:40], "text": text,
                                                          "verified_from": False})      # nothing here checks who wrote it: rfblur shows the plain id
        return {"ok": True}

    @ctx.router.get("/api/p/bridge-demo/sent")
    def listing(who=ctx.need("viewer")):
        """What rfblur sent into the room, newest first."""
        return list(sent)
