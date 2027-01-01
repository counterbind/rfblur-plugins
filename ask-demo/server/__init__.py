"""Ask a service demo: ctx.ask(kind, args) for a whole answer, or stream=True for the parts as they come."""
from rfblur.plugin_api import HTTPException


def setup(ctx):
    @ctx.router.get("/api/p/ask-demo/ask")
    def ask(prompt: str, who=ctx.need("operator")):
        try:
            parts = []
            with ctx.ask("text.ask", {"prompt": prompt[:500]}, stream=True, timeout=60) as s:
                for part in s:
                    parts.append(part.get("text", ""))
            return {"parts": parts, "text": "".join(parts)}
        except Exception as e:                              # a typed error: nobody chosen, dark, a limit, a budget
            raise HTTPException(409, str(e))

    @ctx.router.get("/api/p/ask-demo/summary")
    def summary(text: str, who=ctx.need("operator")):
        try:
            return ctx.ask("text.summarise", {"text": text[:5000], "max_words": 8})
        except Exception as e:
            raise HTTPException(409, str(e))
