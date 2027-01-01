"""Small files over radio (an example of data frames, interface 3).

A file is cut into pieces (xfer.py), and each piece goes out as one data frame with the radio driver's standard `send_data`. The pieces another radio sends arrive as the event
`radio_data` and are put back together; what completes is kept here. The plugin holds only what it was granted:

  radios:data@...     the app numbers it may hear and send on (the driver's port: Meshtastic 256, MeshCore data type 4660), and the rate it may send at. It asks for nothing else: sending a
                      data frame needs no radios:control (and so no power over the radio's settings or other nodes)

and it meets every limit as a plugin must: a frame the one transmit gate refuses (rfblur is dark, no licence, a program's rate), a rate or quota used up, or a missing grant
stops the transfer where it is, says why in plain words, and a person's `resume` goes on from the next frame (what is heard on the air never restarts a held transfer; only the peer
a file went to can answer it; ids are random; what a stranger's frames can make it send is bounded: server/xfer.py). Nothing is sent without a person pressing Send, and nothing but
the frames of the transfer is sent. Not here: groups, pictures, speed tests, choosing the piece size from the radio's settings.
"""
import asyncio, base64, hashlib, time

from rfblur.plugin_api import Body, HTTPException
from rfblur.plugin_api import Response

from .xfer import Receiver, Sender, new_id, read as read_frame

APPS = ("256", "4660")           # Meshtastic's private port, MeshCore's data type: what the manifest asks for
KEEP = 50                        # files kept


def plain(e):
    """Why a send was held back, in words a person reads."""
    name = type(e).__name__
    if name == "RateLimited":
        return "Held back by the rate limit; try again in %d seconds." % int(getattr(e, "retry_after", 0) + 1)
    if name in ("QuotaUsedUp", "BudgetUsedUp"):
        return "Held back: this plugin's quota is used up (%s)." % str(e)[:120]
    if name == "PermissionDenied":
        return "Not allowed: %s" % str(e)[:160]
    return "Held back: %s" % (str(e)[:160] or name)


def setup(ctx):
    viewer, operator = ctx.need("viewer"), ctx.need("operator")
    db = ctx.db()
    db.execute("CREATE TABLE IF NOT EXISTS files (id INTEGER PRIMARY KEY, t REAL, name TEXT, size INTEGER, sha TEXT, src TEXT, radio TEXT, data BLOB)")
    options = lambda: ctx.options() or {}
    receiver = Receiver(int(options().get("max_file") or 16384))
    sending = {}                                  # transfer id -> {sender, radio, app, peer, channel, status, why, t}

    def b64(b):
        return base64.b64encode(b).decode()

    def view(x):
        s = x["sender"]
        return {"id": s.xid, "name": s.name, "size": len(s.data), "pieces": s.n, "left": s.left, "radio": x["radio"], "app": x["app"], "peer": x["peer"], "channel": x["channel"],
                "status": x["status"], "why": x["why"], "t": x["t"]}

    async def pump(x):
        """Send the frames still to send. A refusal stops it, with the reason; `resume` calls it again."""
        s = x["sender"]
        x["status"], x["why"] = "sending", ""
        while True:
            step = s.next()
            if step is None:
                break
            what, fr, idx = step
            try:
                await ctx.call(x["radio"], "send_data", app=x["app"], data_b64=b64(fr), peer=x["peer"], channel=x["channel"])
            except Exception as e:                 # held back (the gate, a rate, a quota, a grant) or the radio failed: stop where it stands
                x["status"], x["why"] = "held", plain(e)
                ctx.emit("changed", {"id": s.xid})
                return
            s.sent(what, idx)
        x["status"] = "done" if s.done else "waiting for the answer"
        ctx.emit("changed", {"id": s.xid})

    async def say(radio, app, frame, peer, channel):
        try:
            await ctx.call(radio, "send_data", app=app, data_b64=b64(frame), peer=peer, channel=channel)
        except Exception as e:                      # the answer is lost: the sender asks again by itself
            pass

    def later(coro):
        try:
            asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            import threading
            threading.Thread(target=asyncio.run, args=(coro,), daemon=True).start()

    def answer_from(x, src, d):
        """Whether an answer (A or N) may come from `src`: only from the peer the file went to; a file sent to a channel takes answers from the first one that answers it, and only that one
        after (a channel is open to everyone in range, so that is as far as it can be checked: send to a peer when it matters)."""
        want = str(x["peer"] or "").lower()
        if want:
            return bool(d.get("direct")) and str(d.get("src") or "").lower() == want
        return x.get("answered_by") in (None, src)

    def on_data(radio, d):
        """A data frame heard (radio_data): the receiver's, or the answer to one of ours."""
        app = str(d.get("app"))
        if app not in APPS:
            return
        try:
            frame = base64.b64decode(d.get("data_b64") or "")
        except ValueError:
            return
        got = read_frame(frame)
        if got is None:
            return
        src = d.get("src") or "channel %s" % d.get("channel")
        kind, xid, _ = got
        x = sending.get(xid)
        if kind in (b"A", b"N") and x and x["radio"] == radio and x["app"] == app:
            if not answer_from(x, src, d):
                return                              # not from the one this file went to: a stranger's frame changes nothing
            if x["status"] == "held":
                return                              # a transfer that is held back (dark, a rate, a quota) is started again by a person only, never by what is heard
            r = x["sender"].heard(frame)
            if r is not None:
                x.setdefault("answered_by", src)
            if r == "again" and x["status"] == "waiting for the answer":
                x["status"] = "sending"             # (while it is still sending, the loop of pump takes the pieces asked for by itself)
                later(pump(x))
            elif r == "done":
                x["status"], x["why"] = "done", ""
                ctx.emit("changed", {"id": xid})
            elif r == "gave up":
                x["status"], x["why"] = "held", "The other side still lacks pieces after several tries."
                ctx.emit("changed", {"id": xid})
            return
        reply, file = receiver.heard(src, frame)
        if file is not None:
            sha = hashlib.sha256(file["data"]).hexdigest()
            db.execute("INSERT INTO files (t, name, size, sha, src, radio, data) VALUES (?,?,?,?,?,?,?)", (time.time(), file["name"], file["size"], sha, src, radio, file["data"]))
            db.execute("DELETE FROM files WHERE id NOT IN (SELECT id FROM files ORDER BY id DESC LIMIT ?)", (KEEP,))
            ctx.emit("changed", {"file": file["name"]})
        if reply is not None:
            later(say(radio, app, reply, src if d.get("direct") else None, d.get("channel") or 0))

    ctx.on("radio_data", on_data)

    @ctx.router.get("/api/p/files-demo/state")
    def state(who=viewer):
        """The files kept, the transfers started here, and the radios."""
        rows = db.execute("SELECT id, t, name, size, sha, src, radio FROM files ORDER BY id DESC").fetchall()
        return {"files": [dict(r) for r in rows], "sending": [view(x) for x in sending.values()], "apps": list(APPS), "radios": [{"id": r["id"], "label": r["label"]} for r in ctx.radios()]}

    @ctx.router.post("/api/p/files-demo/send")
    async def send(body: dict = Body(...), who=operator):
        """Send a file: {radio, app, name, text | data_b64, peer?, channel?}. Answers the transfer; a frame that is held back stops it, `status` says why."""
        radio, app = str(body.get("radio") or ""), str(body.get("app") or "")
        if radio not in {r["id"] for r in ctx.radios()}:
            raise HTTPException(404, "Radio not found.")
        if app not in APPS:
            raise HTTPException(400, "The app is one of %s." % ", ".join(APPS))
        try:
            data = base64.b64decode(body["data_b64"], validate=True) if body.get("data_b64") else str(body.get("text") or "").encode("utf-8")
        except ValueError:
            raise HTTPException(400, "The file is not base64.")
        most = int(options().get("max_file") or 16384)
        if not data or len(data) > most:
            raise HTTPException(400, "A file is 1 to %d bytes." % most)
        xid = new_id()
        while xid in sending:
            xid = new_id()
        x = {"sender": Sender(xid, str(body.get("name") or "file.txt"), data, int(options().get("chunk") or 120)), "radio": radio, "app": app,
             "peer": body.get("peer") or None, "channel": int(body.get("channel") or 0), "status": "sending", "why": "", "t": time.time()}
        sending[xid] = x
        await pump(x)
        return view(x)

    @ctx.router.post("/api/p/files-demo/xfers/{xid}/resume")
    async def resume(xid: int, who=operator):
        """Go on with a transfer that was held back, from the next frame."""
        x = sending.get(xid)
        if x is None:
            raise HTTPException(404, "No such transfer.")
        if x["status"] != "held":
            return view(x)
        await pump(x)                           # (a person pressed Resume: the only way a held transfer goes on)
        return view(x)

    @ctx.router.get("/api/p/files-demo/files/{fid}")
    def download(fid: int, who=viewer):
        row = db.execute("SELECT name, data FROM files WHERE id=?", (fid,)).fetchone()
        if row is None:
            raise HTTPException(404, "No such file.")
        return Response(bytes(row["data"]), media_type="application/octet-stream", headers={"Content-Disposition": 'attachment; filename="file"', "X-Content-Type-Options": "nosniff"})

    @ctx.router.delete("/api/p/files-demo/files/{fid}")
    def forget(fid: int, who=operator):
        db.execute("DELETE FROM files WHERE id=?", (fid,))
        return {"ok": True}
