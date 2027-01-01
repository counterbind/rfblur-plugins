"""Server link echo (interface 3): the smallest plugin that uses the link between rfblur servers.

It declares two channels: `note` (messages) and `file` (a stream). `say` sends a short text to one linked server, or to every one that takes it, and with relay on, onward through the
servers linked to those. Notes that arrive are kept (the last 50, in memory) and listed with the server that sent them and the path they took.
`send-file` opens a stream to a linked server and writes a small text file into it; the other server keeps what it reads. Nothing else crosses, and nothing is put on a radio: what the link carries is for the administrator to allow, for each server and each way.
"""
import collections, time

from rfblur.plugin_api import HTTPException

NOTES = 50
FILE_MOST = 1 << 20
TEXT_MOST = 500


def setup(ctx):
    notes = collections.deque(maxlen=NOTES)

    def on_note(peer, msg, meta):
        text = msg.get("text") if isinstance(msg, dict) else None
        if isinstance(text, str):
            notes.appendleft({"t": time.time(), "from": peer["name"], "id": peer["id"], "origin": meta["origin"], "path": meta["path"], "relay": meta["relay"], "text": text[:TEXT_MOST]})

    ctx.on_peer("note", on_note)
    files = collections.deque(maxlen=10)

    def on_file(peer, stream, meta):
        data = bytearray()
        while len(data) < FILE_MOST:
            chunk = stream.read(65536)
            if not chunk:
                break
            data += chunk
        files.appendleft({"t": time.time(), "from": peer["name"], "size": len(data), "text": bytes(data[:200]).decode("utf-8", "replace")})
        stream.write(b"kept %d bytes" % len(data))
        stream.close()

    ctx.on_peer("file", on_file)

    @ctx.router.get("/api/p/peer-echo/notes")
    def listing(who=ctx.need("viewer")):
        """The notes that arrived, newest first, and the linked servers this plugin may use."""
        return {"notes": list(notes), "files": list(files), "peers": ctx.peers()}

    @ctx.router.post("/api/p/peer-echo/send-file")
    def send_file(body: dict, who=ctx.need("operator")):
        """Send a small text file as a stream: {peer, text}. Answers what the other server kept."""
        text = str(body.get("text") or "")[:FILE_MOST]
        try:
            st = ctx.peer_stream(body.get("peer"), "file")
            st.write(text.encode("utf-8"))
            st.close()
            return {"answer": st.read(100).decode("utf-8", "replace")}
        except (ValueError, RuntimeError, OSError) as e:
            raise HTTPException(409, str(e))

    @ctx.router.post("/api/p/peer-echo/say")
    def say(body: dict, who=ctx.need("operator")):
        """Send a note: {text, peer?, relay?}. peer is a linked server's id; without it, every connected server that takes notes."""
        text = str(body.get("text") or "").strip()[:TEXT_MOST]
        if not text:
            raise HTTPException(400, "A note is some text.")
        try:
            return {"id": ctx.peer_send(body.get("peer") or None, "note", {"text": text}, relay=bool(body.get("relay")))}
        except (ValueError, RuntimeError) as e:
            raise HTTPException(409, str(e))
