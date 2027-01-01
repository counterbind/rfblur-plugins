"""Approval demo (interface 3): asks the person using it to confirm an action with ctx.ask_person, and acts only on their answer.

rfblur draws the question (which plugin asks, in the plugin's own words) and the person answers it by a click on rfblur's own page. The plugin sees the
result: "answered" with the number and words of the choice, or "refused" (they refused, turned this plugin's questions off, or the time ran out).
It never has a way to answer, and what it does after "answered" is its own business: here, it only writes the action it would have done.

The second route asks the person to allow ONE use of their key while they are away from the plugin (a job that runs by itself), then signs once.
"""
import contextvars, hashlib, threading, time

from rfblur.plugin_api import Body, HTTPException


def setup(ctx):
    done = {}                                    # question id -> what happened (kept in memory, at most 50)

    def note(qid, **what):
        done[qid] = dict(done.get(qid, {}), **what)
        for k in list(done)[:-50]:
            done.pop(k, None)

    def follow(q, action):
        """Wait for the answer on a thread of its own and act on it."""
        r = q.wait()
        if r["state"] == "answered" and r["label"] == action["yes"]:
            note(q.id, acted=True, did=action["what"], result=r)
        else:
            note(q.id, acted=False, did="nothing", result=r)

    @ctx.router.post("/api/approve-demo/ask")
    def ask(body: dict = Body(...), who=ctx.need("operator")):
        """Ask the person who sent this to confirm an action: {what, timeout?}. Returns the question's id; /result/{id} says what came of it."""
        me = ctx.acting()
        if me is None:
            raise HTTPException(403, "Nobody is acting.")
        what = str(body.get("what") or "Tidy up the old notes")[:100]
        try:
            q = ctx.ask_person(me["id"], "Do this now: %s?" % what, choices=["Do it"], timeout=body.get("timeout", 120), detail="This demo only writes down what it would have done.")
        except ValueError as e:                  # AskError, AskLimit: said plainly
            raise HTTPException(400, str(e))
        note(q.id, acted=None, did="waiting")
        threading.Thread(target=follow, args=(q, {"yes": "Do it", "what": what}), daemon=True).start()
        return {"id": q.id}

    @ctx.router.get("/api/approve-demo/result/{qid}")
    def result(qid: str, who=ctx.need("operator")):
        return done.get(qid) or {"acted": None, "did": "unknown"}

    @ctx.router.post("/api/approve-demo/ask-admin")
    def ask_admin(body: dict = Body(...), who=ctx.need("operator")):
        """Ask any administrator: {what}."""
        try:
            q = ctx.ask_person("role:admin", "May I %s?" % str(body.get("what") or "tidy up")[:100], choices=["Yes", "Not now"], timeout=body.get("timeout", 120))
        except ValueError as e:
            raise HTTPException(400, str(e))
        note(q.id, acted=None, did="waiting")
        threading.Thread(target=follow, args=(q, {"yes": "Yes", "what": "tidy up"}), daemon=True).start()
        return {"id": q.id}

    @ctx.router.post("/api/approve-demo/away")
    def away(body: dict = Body(...), who=ctx.need("operator")):
        """Sign a short note with a person's key from a job that runs when nobody is there, after that person allows this one use: {person_id, text, confirm?}. With confirm false it
        does not ask, which only shows that the signing is then refused."""
        out = {}
        person, text = body.get("person_id"), str(body.get("text") or "a note")[:200].encode()
        data = b"approve-demo/note/v1\n" + text

        def job():
            keys = ctx.key_as(person)
            try:
                r = {"state": "answered"}
                if body.get("confirm", True):
                    q = keys.key_confirm("note", "sign", hashlib.sha256(data).hexdigest(), "sign a note")
                    out["id"] = q.id
                    r = q.wait()
                out["answer"] = r["state"]
                if r["state"] == "answered":
                    out["signature"] = keys.key_sign("note", data).hex()
            except Exception as e:
                out["refused"] = type(e).__name__
                out["why"] = str(e)
        t = threading.Thread(target=lambda: contextvars.Context().run(job))      # an empty context: nobody is acting
        t.start()
        t.join(float(body.get("wait") or 60))
        return out or {"refused": "Timeout"}
