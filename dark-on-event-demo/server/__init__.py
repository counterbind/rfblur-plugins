"""Dark on an event: when the input turns on, this plugin goes dark; when it turns off, it goes live. Uses only ctx.

The two powers (dark:start, dark:end) are ticked by an administrator after install; without them every call here is refused and the input is
only remembered. It ends only a period it started itself: a person's period needs the tick "may end a person's", another plugin's or app's the tick "may end others'", and a locked one is never ended by a plugin."""
import asyncio


def setup(ctx):
    operator = ctx.need("operator")
    state = {"input": False, "last": None}

    async def apply(on):
        try:
            if on:
                state["last"] = await ctx.dark_start(note="The generator is off", lead_s=0)
            else:
                state["last"] = await ctx.dark_end(note="The generator is on again")
            return {"done": True}
        except Exception as e:                       # PermissionDenied (with .code) or a time that cannot be used: said, never raised at the caller of the route
            return {"done": False, "code": getattr(e, "code", None), "why": str(e)}

    @ctx.router.post("/api/dark-on-event-demo/input")
    async def set_input(body: dict, who=operator):
        """{on: true|false}: the stand-in for the event. Going on starts dark; going off ends it. Answers what happened."""
        on = bool(body.get("on"))
        changed = on != state["input"]
        state["input"] = on
        return dict(await apply(on) if changed else {"done": False, "why": "no change"}, input=on)

    @ctx.router.get("/api/dark-on-event-demo")
    def look(who=operator):
        return {"input": state["input"], "dark": ctx.dark(True)}
