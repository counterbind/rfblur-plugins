"""Personal settings demo: the plugin reads what the signed-in person saved on their own page (ctx.personal). It never draws the form."""


def setup(ctx):
    @ctx.router.get("/api/p/personal-demo/mine")
    def mine(who=ctx.need("operator")):
        got = ctx.personal(who["name"])
        got["password"] = "set" if got.get("password") else None          # never echo a secret back
        return got
