"""Signing demo (interface 3): signs a note as the person using it, with two keys rfblur keeps (Ed25519, and Schnorr as Nostr uses it), and shows what
is refused: another person, and a job that runs while nobody is there (through ctx.key_as), unless the person allowed it on their Keys page, and a call from its own page that came with no click or key press. The plugin never has either
private key: it asks rfblur to sign (ctx.key_sign) and only ever sees the signature and the public key.

What is signed is exactly what the plugin hands over, so the plugin does its own domain separation: the text is prefixed with the name of this
demo and the use ("sign-demo/note/v1" for the Ed25519 key). A Schnorr key signs a 32-byte hash, so the plugin hashes its own prefixed text first.
"""
import contextvars, hashlib, threading

from rfblur.plugin_api import Body


def setup(ctx):
    def both(text, keys=None):
        """The two signatures of `text`, checked again by ctx.key_verify; or what stopped it. `keys` is ctx (the person using the plugin) or a ctx.key_as(...) handle."""
        keys = keys or ctx
        data = text.encode("utf-8")
        try:
            ed_pub = keys.key_public("note")
            ed_sig = keys.key_sign("note", b"sign-demo/note/v1\n" + data)
            sc_pub = keys.key_public("post")
            sc_sig = keys.key_sign("post", hashlib.sha256(b"sign-demo/post/v1\n" + data).digest())
        except Exception as e:                                     # NoKey, NotActing, NotAllowedUnattended, a limit: said plainly, not hidden
            return {"ok": False, "refused": type(e).__name__, "why": str(e)}
        return {"ok": True, "text": text,
                "ed25519": {"public": ed_pub.hex(), "signature": ed_sig.hex(), "valid": ctx.key_verify("ed25519", ed_pub, b"sign-demo/note/v1\n" + data, ed_sig)},
                "schnorr": {"public": sc_pub.hex(), "signature": sc_sig.hex(),
                            "valid": ctx.key_verify("secp256k1-schnorr", sc_pub, hashlib.sha256(b"sign-demo/post/v1\n" + data).digest(), sc_sig)}}

    @ctx.router.post("/api/sign-demo/note")
    def note(body: dict = Body(...), who=ctx.need("operator")):
        """Sign the note as the person who sent this request."""
        return both(str(body.get("text") or "")[:500])

    @ctx.router.post("/api/sign-demo/note-for")
    def note_for(body: dict = Body(...), who=ctx.need("operator")):
        """Try to sign as another person (by account number) while this person is the one using the plugin: refused."""
        return both(str(body.get("text") or "")[:500], ctx.key_as(body.get("person_id")))

    @ctx.router.post("/api/sign-demo/job")
    def job(body: dict = Body(...), who=ctx.need("operator")):
        """Sign as a person from a job that runs when nobody is there (as a timer would): refused unless that person ticked the plugin's key."""
        out = {}
        text, person = str(body.get("text") or "")[:500], body.get("person_id")
        t = threading.Thread(target=lambda: contextvars.Context().run(lambda: out.update(both(text, ctx.key_as(person)))))     # an empty context: nobody is acting
        t.start()
        t.join(10)
        return out or {"ok": False, "refused": "Timeout", "why": "The job did not finish."}

    @ctx.router.get("/api/sign-demo/algs")
    def algs(who=ctx.need("viewer")):
        """The algorithms this rfblur has."""
        return ctx.key_algs()

    @ctx.router.get("/api/sign-demo/keys")
    def keys(who=ctx.need("viewer")):
        """The keys this plugin declares, and which of them exist for the person asking."""
        return ctx.key_list()
