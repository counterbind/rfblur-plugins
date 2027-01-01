"""Flipper Zero (interface 3): the command line of a Flipper that rfbind serves, in a page. The rfbind plugin has the place and hands the device to this
plugin's program (`workers/cli.py`); this plugin hears what the Flipper prints, keeps the last of it for the page, and passes on what an administrator
types or a button sends. Every line sent is written to the record: the Flipper can transmit (rfbind keeps the transmit switch of the device)."""
import re, threading, time

from rfblur.plugin_api import Body, HTTPException

KEEP = 200_000                                           # characters of output kept for each Flipper
LINE = 400                                               # the longest line that may be sent
# colours and cursor moves of the Flipper's shell: taken out, the page shows plain text
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Za-z0-9]|\x1b[=>]|\x07")
KEYS = {"ctrl-c": "\x03", "enter": "\r"}
# what puts the Flipper on the air or makes it act as a card or a remote: said to the page so it asks first, and marked in the record
ON_AIR = re.compile(r"^\s*(subghz\s+(tx|tx_from_file|chat)\b|ir\s+(tx|universal)\b(?!\s+list)|rfid\s+(emulate|write|raw_emulate)\b|nfc\s+(emulate|field)\b|ikey\s+(emulate|write)\b)", re.I)


def tidy(text):
    """what the Flipper printed, as plain text: no colour codes, one kind of line end, a backspace takes the character before it"""
    text = ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    while "\x08" in text:
        i = text.index("\x08")
        text = text[:max(0, i - 1)] + text[i + 1:]
    return "".join(ch for ch in text if ch == "\n" or ch == "\t" or ch >= " ")


def on_air(line):
    return bool(ON_AIR.match(str(line or "")))


def setup(ctx):
    lock = threading.Lock()
    out = {}                                             # feed id -> {"text": the last KEEP characters, "end": characters ever heard, "note": str, "t": when last heard}
    admin, viewer = ctx.need("admin"), ctx.need("viewer")

    def box(fid):
        return out.setdefault(fid, {"text": "", "end": 0, "note": "", "t": 0.0})

    def heard(env):
        data, fid = env.get("data"), str(env.get("feed") or "")
        if not fid or not isinstance(data, dict):
            return
        with lock:
            b = box(fid)
            if env.get("from") == "rfblur":
                if data.get("event") == "restarted":
                    b["note"] = "The program was started again."
                return
            if isinstance(data.get("note"), str):
                b["note"] = "" if data["note"] == "connected" else data["note"][:200]
            text = data.get("o")
            if isinstance(text, str) and text:
                text = tidy(text)
                b["text"] = (b["text"] + text)[-KEEP:]
                b["end"] += len(text)
                b["t"] = time.time()

    ctx.on_feed("cli", heard)

    def mine():
        return [{k: f.get(k) for k in ("id", "label", "state", "error")} for f in ctx.feeds() if str(f.get("kind") or "").endswith(".cli")]

    def feed_of(fid):
        fs = mine()
        f = next((x for x in fs if x["id"] == fid), None) if fid else (fs[0] if fs else None)
        if f is None:
            raise HTTPException(404, "No Flipper was handed to this plugin. Open Radios, rfbind, and press \"Add to rfblur\" on the Flipper.")
        return f

    @ctx.router.get("/api/p/flipper/state")
    def state(who=viewer):
        with lock:
            return {"feeds": [dict(f, note=box(f["id"])["note"], heard=box(f["id"])["t"]) for f in mine()], "may_send": who.get("role") == "admin"}

    @ctx.router.get("/api/p/flipper/output")
    def output(feed: str = "", since: int = -1, who=admin):
        """What the Flipper printed after character number `since` (its end the last time): {end, text, lost}. `lost`: older text than is kept was asked for.
        Administrators only: the output of a command holds whatever the command read (a card, a remote's code)."""
        f = feed_of(feed)
        with lock:
            b = box(f["id"])
            start = b["end"] - len(b["text"])
            if since < 0 or since > b["end"]:
                since = max(start, b["end"] - 20_000)             # a page that just opened: the last screens, not everything
            lost = since < start
            return {"feed": f["id"], "end": b["end"], "text": b["text"][max(0, since - start):], "lost": lost}

    def say(f, text, what, who):
        if f["state"] != "running":
            raise HTTPException(409, "The Flipper's program is not running (%s)." % (f.get("error") or f["state"]))
        ctx.audit(what, who["name"])                              # the record first: nothing is sent that could not be written down
        if not ctx.feed_say(f["id"], {"in": text}):
            raise HTTPException(429, "Not sent: the program is not running, or more than five lines a second were sent. Try again.")
        return {"ok": True}

    @ctx.router.post("/api/p/flipper/send")
    def send(body: dict = Body(...), who=admin):
        """A line to the Flipper's command line: {"line": "...", "feed": "...", "confirm": true for one that transmits}."""
        line = body.get("line")
        if not isinstance(line, str) or not line.strip() or len(line) > LINE or any(ch < " " for ch in line):
            raise HTTPException(400, "A line is plain text, at most %d characters." % LINE)
        f = feed_of(str(body.get("feed") or ""))
        air = on_air(line)
        if air and body.get("confirm") is not True:
            raise HTTPException(409, "This command makes the Flipper transmit. Confirm to send it.")
        return say(f, line.strip() + "\r", "Flipper %s: %s%s" % (f.get("label") or f["id"], "TRANSMITS: " if air else "", line.strip()), who)

    @ctx.router.post("/api/p/flipper/key")
    def key(body: dict = Body(...), who=admin):
        """A key: {"key": "ctrl-c"} stops what the Flipper is doing."""
        k = KEYS.get(str(body.get("key") or ""))
        if not k:
            raise HTTPException(400, "The keys are: %s." % ", ".join(sorted(KEYS)))
        f = feed_of(str(body.get("feed") or ""))
        return say(f, k, "Flipper %s: key %s" % (f.get("label") or f["id"], body["key"]), who)
