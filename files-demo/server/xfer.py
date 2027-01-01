"""The transfer engine of the small-files example: a file cut into pieces and put back together, over frames that may be lost.

It knows nothing of rfblur. `Sender` and `Receiver` talk through frames (bytes); what carries a frame (a radio's `send_data`) is the caller's.

Frame:  b"F" | kind | transfer id (4 bytes, random: nobody guesses it from the clock) | body
  O  offer    pieces (2) | size (4) | sha256 of the file, first 8 bytes | name (utf-8, at most 40 bytes)
  C  piece    index (2) | bytes
  E  end      (nothing): "that was every piece I have": the receiver answers
  A  all      (nothing): the receiver has the whole file and it checks out
  N  need     the indexes (2 bytes each, at most 50) of the pieces it still lacks

One file at a time per sender and per transfer id. A receiver keeps at most `max_file` bytes of a file and `PARTS` transfers at once.

What a stranger on the air can make this do is bounded on purpose (an example others copy, docs/COMPANIONS.md "Rules for a plugin that sends"): a sender answers a "need" with at most the
file's own piece count again in all (`Sender.resent`), however many such frames come; a receiver answers any one source at most REPLIES_PER_SOURCE times an hour and REPLIES_MOST
in all. Who may answer a transfer, and that a transfer held back stays held until a person resumes it, is the caller's rule (server/__init__.py).
"""
import collections, hashlib, secrets, struct, time

MAGIC = b"F"
PARTS = 4                    # transfers a receiver follows at once (the oldest is dropped for a new one)
NEED_MOST = 50               # indexes in one NEED frame
NAME_MOST = 40
ROUNDS = 5                   # times a sender repeats the missing pieces before it gives up
REPLIES_PER_SOURCE, REPLIES_MOST = 12, 60       # answers a receiver sends in an hour: to one source, and in all


def new_id():
    """A transfer id nobody can guess: 32 random bits."""
    return secrets.randbits(32)


def frame(kind, xid, body=b""):
    return MAGIC + kind + struct.pack(">I", xid) + body


def read(data):
    """(kind, xid, body) of a frame, or None when it is not one of ours."""
    if len(data) < 6 or data[:1] != MAGIC or data[1:2] not in (b"O", b"C", b"E", b"A", b"N"):
        return None
    return data[1:2], struct.unpack(">I", data[2:6])[0], data[6:]


class Sender:
    """One file cut into pieces. `frames()` gives the offer and every piece still to send, in order; `end()` the frame that asks the receiver to answer; `heard(frame)` takes the
    receiver's answer and says whether the file is delivered. The caller sends each frame and calls `sent(index)` for one that went, so a transfer that was held back (a rate,
    a quota, dark) goes on from where it stopped."""

    def __init__(self, xid, name, data, piece=120):
        self.xid, self.name, self.data, self.piece = xid & 0xFFFFFFFF, str(name)[:NAME_MOST * 2].encode("utf-8")[:NAME_MOST].decode("utf-8", "ignore"), bytes(data), max(8, int(piece))
        self.n = max(1, -(-len(self.data) // self.piece))
        self.sha = hashlib.sha256(self.data).digest()[:8]
        self.todo = list(range(self.n))              # pieces not sent yet (or asked for again)
        self.offered = False
        self.asked = False                           # the end frame was sent after the last piece
        self.done = False
        self.rounds = 0
        self.resent = 0                              # pieces sent again because the other side asked: at most the file's own piece count in all

    def offer(self):
        return frame(b"O", self.xid, struct.pack(">HI", self.n, len(self.data)) + self.sha + self.name.encode("utf-8"))

    def piece_frame(self, i):
        return frame(b"C", self.xid, struct.pack(">H", i) + self.data[i * self.piece:(i + 1) * self.piece])

    def next(self):
        """The next frame to send as (what, frame): ("offer"|"piece"|"end", bytes, index or None), or None when there is nothing to send now."""
        if self.done:
            return None
        if not self.offered:
            return ("offer", self.offer(), None)
        if self.todo:
            i = self.todo[0]
            return ("piece", self.piece_frame(i), i)
        if not self.asked:
            return ("end", frame(b"E", self.xid), None)
        return None

    def sent(self, what, index=None):
        """The frame returned by next() went out."""
        if what == "offer":
            self.offered = True
        elif what == "piece" and self.todo and self.todo[0] == index:
            self.todo.pop(0)
        elif what == "end":
            self.asked = True

    def heard(self, data):
        """The receiver's answer. Returns "done" (delivered), "again" (pieces were asked for again: next() gives them), "gave up" (too many rounds), or None (not for this transfer)."""
        got = read(data)
        if got is None or got[1] != self.xid:
            return None
        kind, _, body = got
        if kind == b"A":
            self.done = True
            return "done"
        if kind == b"N":
            self.rounds += 1
            if self.rounds > ROUNDS:
                return "gave up"
            want = sorted({i for i in (struct.unpack(">H", body[k:k + 2])[0] for k in range(0, len(body) - 1, 2)) if i < self.n})
            if self.resent + len(want) > self.n:
                return "gave up"                     # a stranger's "need" frames cannot make the file go out over and over
            self.resent += len(want)
            self.todo = want
            self.asked = False
            return "again"
        return None

    @property
    def left(self):
        return len(self.todo)


class Receiver:
    """The pieces heard, by (sender, transfer id). `heard(src, frame)` returns what to say back (bytes or None) and, when a file is complete and checks out, the file."""

    def __init__(self, max_file=16384, clock=time.monotonic):
        self.max_file = int(max_file)
        self.clock = clock
        self.open = {}                               # (src, xid) -> {"n", "size", "sha", "name", "parts": {i: bytes}}
        self.replied = collections.defaultdict(collections.deque)      # source -> when it was answered (the last hour)

    def may_reply(self, src):
        """Whether one more answer may go to this source: REPLIES_PER_SOURCE an hour for each, REPLIES_MOST for all. Takes one place when it says yes."""
        now = self.clock()
        total = 0
        for k in list(self.replied):
            q = self.replied[k]
            while q and now - q[0] >= 3600:
                q.popleft()
            if not q:
                del self.replied[k]
            else:
                total += len(q)
        if len(self.replied.get(src, ())) >= REPLIES_PER_SOURCE or total >= REPLIES_MOST:
            return False
        self.replied[src].append(now)
        return True

    def heard(self, src, data):
        """-> (reply frame or None, file or None); a file is {"name", "size", "from", "data"}. A frame that is not ours, too big or out of order is ignored."""
        got = read(data)
        if got is None:
            return None, None
        kind, xid, body = got
        key = (src, xid)
        if kind == b"O":
            if len(body) < 14:
                return None, None
            n, size = struct.unpack(">HI", body[:6])
            if size > self.max_file or n < 1 or n > 4096 or size > n * 1024:
                return None, None                    # more than this server keeps
            while len(self.open) >= PARTS and key not in self.open:
                self.open.pop(next(iter(self.open)))
            self.open[key] = {"n": n, "size": size, "sha": body[6:14], "name": body[14:14 + NAME_MOST].decode("utf-8", "replace"), "parts": {}}
            return None, None
        t = self.open.get(key)
        if t is None:
            return None, None
        if kind == b"C" and len(body) >= 3:
            i = struct.unpack(">H", body[:2])[0]
            if i < t["n"] and sum(len(p) for p in t["parts"].values()) + len(body) - 2 <= t["size"] + 1024:
                t["parts"][i] = body[2:]
            return None, None
        if kind == b"E":
            missing = [i for i in range(t["n"]) if i not in t["parts"]]
            if missing:
                m = missing[:NEED_MOST]
                return (frame(b"N", xid, b"".join(struct.pack(">H", i) for i in m)) if self.may_reply(src) else None), None
            data = b"".join(t["parts"][i] for i in range(t["n"]))
            if len(data) != t["size"] or hashlib.sha256(data).digest()[:8] != t["sha"]:
                del self.open[key]                   # damaged: forgotten; the sender hears nothing and gives up
                return None, None
            del self.open[key]
            return (frame(b"A", xid) if self.may_reply(src) else None), {"name": t["name"], "size": len(data), "from": src, "data": data}
        return None, None
