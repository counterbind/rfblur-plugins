"""OAuth demo (interface 3): a plugin that calls an outside service for a person, using only `ctx.oauth_app` and `ctx.oauth_call`.

The provider (sign-in address, token address, the hosts the access may go to, the scope) is declared in this plugin's manifest and nowhere else: the
administrator sees it when `oauth:use` is granted, and this code cannot change it. This plugin only says which declared provider it uses and the client id
the outside service gave this server.
What rfblur does: sends the person to the outside service when THEY ask (Account, Connected services), takes the code back in its own return route (same
account fixed at the start, same browser, once, with PKCE), keeps the token sealed, renews it, and puts it on each request, only to the declared hosts.
This plugin never holds a token: it does not see it, and a host that echoes it back gets it removed from the answer.
"""
from rfblur.plugin_api import HTTPException

NAME = "inbox"
PROVIDER = "mail"
API = "https://api.mail.example.test"


def no_program(who):
    """A program token is nobody's account: a connection to an outside service is a person's own, so it is said plainly (not a server error)."""
    if (who or {}).get("kind") != "password":
        raise HTTPException(409, "A connection to an outside service is a person's own: sign in as a person.")


def setup(ctx):
    def declare():
        if not ctx.options().get("client_id"):
            return False
        ctx.oauth_app(NAME, PROVIDER, ctx.options().get("client_id"), ctx.options().get("client_secret") or "")
        return True

    declare()

    @ctx.router.get("/api/oauth-demo/status")
    def status(who=ctx.need("viewer")):
        no_program(who)
        return ctx.oauth_status(NAME)                    # {connected, hosts}: for the person asking, never a token

    @ctx.router.post("/api/oauth-demo/fetch")
    def fetch(body: dict, who=ctx.need("viewer")):
        """A request to the service for the person asking, by their own click: {path} or {url}. A POST because it acts for them."""
        path = str(body.get("path") or "/api/mail")
        url = str(body["url"]) if body.get("url") else API + (path if path.startswith("/") else "/" + path)
        try:
            st, headers, data = ctx.oauth_call(NAME, "GET", url=url, headers={"Accept": "application/json", "Authorization": "Bearer made-up-by-the-plugin"})
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        return {"status": st, "body": data.decode("utf-8", "replace")[:4000]}

    @ctx.router.post("/api/oauth-demo/forget")
    def forget(who=ctx.need("viewer")):
        no_program(who)
        return {"done": ctx.oauth_disconnect(NAME)}
