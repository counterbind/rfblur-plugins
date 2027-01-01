"""Text service stand-in: provides text.ask (streamed, word by word) and text.summarise (the first words). No model runs here."""
import time


def setup(ctx):
    def ask(a):
        for word in ("You asked: " + a["prompt"]).split():
            yield word + " "
            time.sleep(0.01)

    def summarise(a):
        n = int(a.get("max_words") or 20)
        return {"text": " ".join(a["text"].split()[:n])}

    ctx.provide("text.ask", "echo", label="Echo (stand-in)", leaves="local", fn=ask, about="Echoes the question back, word by word. No model.")
    ctx.provide("text.summarise", "first_words", label="First words (stand-in)", leaves="local", fn=summarise, about="Keeps the first words of the text. No model.")
