"""A gateway to an outside mail or text service (interface 3: links, given addresses, people's own addresses, contacts).

Nothing here opens a connection of its own: the service is the address an administrator gave under the name `outside`, a person's own relay is the address
that person gave under `mine`, and rfblur keeps both inside its dark rules. The wire (a stand-in speaks it in the tests) is lines of text:

    SEND <TAB> from <TAB> to <TAB> text          ->  OK
    FETCH                                        ->  MSG <TAB> content-type <TAB> from <TAB> body   (any number)  then  END

Rules this plugin keeps itself:
  - what arrives is untrusted: only `text/plain`, an address of a sensible shape, control characters removed, at most MOST_TEXT characters, at most MOST_FETCH
    messages for one fetch; the rest is counted and dropped, never shown;
  - a mail From and a caller id can be forged: the message is handed in as NOT verified (`verified_from` left out), so rfblur shows and bridges the plain
    address. That a contact has this address (`ctx.person_of`) is only a hint, kept in the state ("matches") for the person to read, never a name on the message;
  - a message goes out in a person's name (their own relay, their name in `from`) only when `args["sender"]` names them: rfblur gives that only for a person
    who sent it on purpose. Any other send goes through the service address, for nobody;
  - nothing is fetched while rfblur is dark (and the address itself is refused by rfblur while dark unless it is on this machine or by cable).
"""
import asyncio, re, threading

from rfblur.plugin_api import HTTPException

MOST_TEXT = 1000
MOST_FETCH = 20
MOST_LINE = 4000
ADDRESS = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,120}$")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
PROTOCOL = "link:gateway-demo.mail"


def clean(text):
    return CONTROL.sub("", text).strip()[:MOST_TEXT]


def talk(sock, line, until):
    """Write one line, read up to the line that ends the answer."""
    sock.settimeout(5)
    sock.sendall(line.encode("utf-8", "replace")[:MOST_LINE] + b"\n")
    got = b""
    while not until(got) and len(got) < 64 * 1024:
        chunk = sock.recv(8192)
        if not chunk:
            break
        got += chunk
    return got


def setup(ctx):
    state = {"kept": 0, "dropped": {}, "sent": 0, "via_person": 0, "matches": {}}
    lock = threading.Lock()

    def drop(why):
        with lock:
            state["dropped"][why] = state["dropped"].get(why, 0) + 1

    async def send(method, args):
        """rfblur hands a message to send: {peer: address, text, sender: {id, name} | None}."""
        to = str(args.get("peer") or "")
        if not ADDRESS.match(to):
            raise ValueError("That is not an address this gateway sends to.")
        who = args.get("sender")
        text = clean(str(args.get("text") or ""))
        if not text:
            raise ValueError("There is nothing to send.")
        line = "SEND\t%s\t%s\t%s" % (re.sub(r"[\t\r\n]", " ", who["name"]) if who else "-", to, re.sub(r"[\t\r\n]", " ", text))

        def go():
            sock = ctx.open_endpoint_for(who["id"], "mine") if who and personal_wanted(who["id"]) else ctx.open_endpoint("outside")
            try:
                return talk(sock, line, lambda b: b.endswith(b"\n"))
            finally:
                sock.close()
        answer = await asyncio.to_thread(go)
        if not answer.startswith(b"OK"):
            raise RuntimeError("The service did not accept it.")
        with lock:
            state["sent"] += 1
            state["via_person"] += 1 if who else 0
        return {"packet_id": "gw%d" % state["sent"], "ack": "sent"}

    def personal_wanted(account):
        """The person gave a relay of their own: use it (they sent this on purpose, and open_endpoint_for checks that again)."""
        try:
            return bool((ctx.personal(account) or {}).get("mine"))
        except Exception:
            return False

    ctx.link("mail", "Mail and text", send=send, channels=[{"index": 0, "name": "Gateway"}], direct=True, transmits=False)

    def mine():
        return [r["id"] for r in ctx.radios() if r.get("protocol") == PROTOCOL and r.get("enabled")]

    def poll():
        """Fetch what is waiting and hand it in. Runs for nobody."""
        if ctx.dark():
            return {"skipped": "rfblur is dark."}
        rids = mine()
        if not rids:
            return {"skipped": "No gateway is added on the Radios page."}
        sock = ctx.open_endpoint("outside")
        try:
            got = talk(sock, "FETCH", lambda b: b.endswith(b"END\n"))
        finally:
            sock.close()
        names = {p["id"]: p["name"] for p in ctx.contacts()}
        kept = 0
        for n, raw in enumerate(got.decode("utf-8", "replace").split("\n")):
            if not raw.startswith("MSG\t"):
                continue
            if kept >= MOST_FETCH:
                drop("more than %d in one fetch" % MOST_FETCH)
                continue
            parts = raw.split("\t", 3)
            if len(parts) != 4:
                drop("not in the shape of a message")
                continue
            _, ctype, frm, body = parts
            if ctype.strip().lower() != "text/plain":
                drop("not plain text")
                continue
            frm = frm.strip().lower()
            if not ADDRESS.match(frm):
                drop("sender is not an address")
                continue
            body = clean(body)
            if not body:
                drop("empty")
                continue
            person = ctx.person_of(rids[0], frm)
            if person is not None:
                with lock:
                    state["matches"][frm] = names.get(person) or ""
            ctx.link_receive(rids[0], {"peer": frm, "from_id": frm, "from_name": frm, "text": body})
            kept += 1
            with lock:
                state["kept"] += 1
        return {"kept": kept}

    ctx.every(60, lambda: poll(), deferrable=True)

    @ctx.router.post("/api/p/gateway-demo/poll")
    def poll_route(who=ctx.need("operator")):
        """Fetch now."""
        try:
            return poll()
        except Exception as e:
            raise HTTPException(409, "%s: %s" % (type(e).__name__, e))

    @ctx.router.get("/api/p/gateway-demo/state")
    def state_route(who=ctx.need("viewer")):
        with lock:
            return dict(state)
