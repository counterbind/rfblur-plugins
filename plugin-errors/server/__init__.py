"""The Plugin errors plugin: what goes wrong in plugins, as it happens, for whoever is testing one.

rfblur keeps the last 2,000 problems of its plugins in memory: an exception in a route, a listener, a timer or a
message stage, a stage skipped for being slow, a call refused for want of a permission, a health check that changed,
a plugin's own process that stopped, and what such a process wrote to its error output. This plugin reads that list
(logs:read) for its page and tells the page when something new arrived; the page asks for it then, so only an
administrator ever gets the events themselves (as with rfblur's own log). With logs:read alone an event says where,
what kind, the exception's type and the place in the plugin's code. What the exception said, the error output and
the trace can hold a message or a request the failing plugin was handling: rfblur gives them only with logs:detail,
which an administrator may grant this plugin. With logs:clear an administrator can empty the list from the page. It
keeps nothing itself and changes nothing else.

    GET  /api/plugin-errors?after=N     {run, last, detail, can_clear, events: [{n, t, plugin, level, kind, where, what,
                                        type, at, text, trace, count, raw}]} (administrator). run: this start of the
                                        server; another one, or a last below the page's own: the page starts over
    POST /api/plugin-errors/clear       {confirm: true}: empty the list kept on the server (administrator, logs:clear)
    POST /api/plugin-errors/test        make one harmless error in this plugin, to see the page working (administrator)
"""
import time

from rfblur.plugin_api import Body, HTTPException

TEST_TEXT = "A test error from Plugin errors. Nothing is wrong."


def can_clear(ctx):
    return any(str(g).split("?")[0] == "logs:clear" for g in ctx.granted())


def fail():
    """The harmless error of "Make a test error": raised in a timer of this plugin, so rfblur catches it as any other."""
    raise RuntimeError(TEST_TEXT)


def setup(ctx):
    admin = ctx.need("admin")
    # only that there is something new goes to the pages (every signed-in page hears a plugin's events); the events
    # themselves are fetched, by who may read them
    ctx.on("plugin_error", lambda radio, ev: ctx.emit("changed", {"n": (ev or {}).get("n", 0)}))

    @ctx.router.get("/api/plugin-errors")
    def events(after: int = 0, who=admin):
        out = ctx.plugin_errors(after=max(0, after))
        return {"run": out["run"], "last": out["last"], "detail": out["detail"], "events": out["events"], "can_clear": can_clear(ctx)}

    @ctx.router.post("/api/plugin-errors/clear")
    def clear(body: dict = Body(...), who=admin):
        if body.get("confirm") is not True:
            raise HTTPException(400, "Confirm to clear the errors kept on the server.")
        n = ctx.plugin_errors_clear()                    # rfblur's audit log says this plugin did it;
        ctx.audit("cleared the plugin errors (%d)" % n)                  # rfblur adds who asked it (the person whose call this is); the plugin cannot name anyone
        ctx.emit("cleared", {"n": n})
        return {"cleared": n}

    @ctx.router.post("/api/plugin-errors/test")
    def test(who=admin):
        ctx.at(time.time(), fail, tid="test")
        return {"ok": True}

    return True
