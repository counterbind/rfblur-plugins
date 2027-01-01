"""The Layout demo plugin: the server side of its two pieces (their live text) and nothing else. Uses only ctx."""
import time


def setup(ctx):
    viewer = ctx.need("viewer")

    @ctx.router.get("/api/p/layoutdemo/count")
    def count(who=viewer):
        """The top bar piece: the minute of the hour, so it is plain that it changes."""
        return {"text": time.strftime("%H:%M"), "tone": "info"}

    @ctx.router.get("/api/p/layoutdemo/card")
    def card(who=viewer):
        """The card on the map: a sentence and two rows."""
        return {"text": "This card comes from the Layout demo plugin.", "rows": [["Minute", time.strftime("%M")], ["Panes", "2"]], "tone": "ok"}
