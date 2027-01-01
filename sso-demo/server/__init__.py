"""Single sign-on demo (interface 3): an outside sign-in provider as a plugin, using only `ctx.sign_in_provider`.

What rfblur does: draws "Sign in with ..." on its own sign-in screen, owns the start and return addresses, ties the return to the browser that started it, makes
the one-time hand-off, applies the second step and the rate limits, and takes the choice away in dark when the service is somewhere outside.
What this plugin does: build the address of the outside service and check what came back. It says only WHICH OUTSIDE PERSON came back (the service's own stable
id, "sub"); rfblur owns the links to its accounts, makes a link only for the signed-in account that entered its password again, and refuses a subject nobody
linked. This plugin keeps nothing and never names an account.

The stand-in service in the tests signs an assertion with a secret it shares with this plugin (HMAC-SHA-256), so nothing here fetches from the network:
the assertion is `{sub, iss, aud, nonce, exp}` and `nonce` must be the `state` rfblur made for this very sign-in.
"""
import base64, hashlib, hmac, json, time
from urllib.parse import urlencode

from rfblur.plugin_api import HTTPException

PROVIDER = "sso"


def check_assertion(params, secret, issuer, audience, now=None):
    """The subject an assertion names, or a plain sentence saying why not."""
    blob, sig = params.get("assertion", ""), params.get("sig", "")
    if not secret:
        return None, "The sign-in service is not set up on this server."
    want = hmac.new(secret.encode(), blob.encode(), hashlib.sha256).hexdigest()
    if not blob or not hmac.compare_digest(want, sig):
        return None, "The sign-in service's answer could not be checked."
    try:
        a = json.loads(base64.urlsafe_b64decode(blob + "=" * (-len(blob) % 4)))
    except Exception:
        return None, "The sign-in service's answer could not be read."
    if not isinstance(a, dict) or a.get("iss") != issuer or a.get("aud") != audience:
        return None, "The sign-in service's answer was not meant for this server."
    if a.get("nonce") != params.get("state") or not params.get("state"):
        return None, "The sign-in service's answer belongs to another sign-in."
    if not isinstance(a.get("exp"), (int, float)) or a["exp"] < (now or time.time()):
        return None, "The sign-in service's answer has expired."
    sub = a.get("sub")
    if not isinstance(sub, str) or not 0 < len(sub) <= 200:
        return None, "The sign-in service did not say who you are."
    return sub, None


def setup(ctx):
    def opts():
        return ctx.options()

    def start(state, purpose, account):
        o = opts()
        idp = str(o.get("idp_url") or "").rstrip("/")
        if not idp.startswith(("http://", "https://")) or not o.get("return_url"):
            raise RuntimeError("not set up")
        return idp + "/authorize?" + urlencode({"state": state, "return_to": o["return_url"], "client": ctx.id, "purpose": purpose})

    def finish(params, purpose, account):
        o = opts()
        sub, why = check_assertion(params, o.get("idp_secret") or "", str(o.get("idp_url") or "").rstrip("/"), ctx.id)
        if why:
            return {"error": why}
        return {"subject": sub, "name": sub[:80]}            # the subject is the service's stable id; the name is only shown

    # the name and "is it somewhere outside" are functions: an administrator may change them while the plugin runs
    ctx.sign_in_provider(PROVIDER, lambda: str(opts().get("idp_name") or "Example single sign-on")[:60], start=start, finish=finish,
                         leaves=lambda: not opts().get("idp_local"), about="Sign in with an account at the outside service you linked to your account here.")

    @ctx.router.get("/api/sso-demo/status")
    def status(who=ctx.need("viewer")):
        """Whether the plugin is set up (never who is linked: rfblur holds the links)."""
        return {"set_up": bool(opts().get("idp_url") and opts().get("return_url") and opts().get("idp_secret"))}
