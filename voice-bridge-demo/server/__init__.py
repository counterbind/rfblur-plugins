"""A voice bridge as a plugin (interface 3: voice hooks).

It listens to two voice radios (`devices:audio`) and, when sound comes from one, talks on the other (`devices:key`). Everything that makes talking safe is
rfblur's and is the same for every plugin: dark, the private channel, the license on an analog radio, the band warning, one talker at a time, the longest
transmission, the key-down allowance, and the rule that a plugin transmits only for a person who asks on purpose or by a standing rule an administrator set.
This plugin only reports what it was refused. `pair` is kept in memory: a restart pairs nothing.
"""
import asyncio, base64, threading

from rfblur.plugin_api import HTTPException

CHUNK = b"\x00\x00" * 400            # a twentieth of a second of silence: the stand-in "audio" of a person's Talk button
MOST_HOLD_S = 3.0


def setup(ctx):
    pair = {"a": None, "b": None, "channel": 0}
    count = {"passed": 0, "refused": 0, "last_refusal": ""}
    lock = threading.Lock()

    def other(radio_id):
        if radio_id == pair["a"]:
            return pair["b"]
        if radio_id == pair["b"]:
            return pair["a"]
        return None

    async def heard(radio_id, data):
        """Sound came in on one radio of the pair: say it on the other. For nobody, so rfblur asks for a standing rule."""
        dst = other(radio_id)
        if dst is None or not isinstance(data, dict) or not data.get("pcm"):
            return
        try:
            sid = await ctx.talk_begin(dst, pair["channel"], 5)
            try:
                await ctx.talk_audio(sid, base64.b64decode(data["pcm"]))
            finally:
                await ctx.talk_end(sid)
            with lock:
                count["passed"] += 1
        except Exception as e:
            with lock:
                count["refused"] += 1
                count["last_refusal"] = str(e)[:200]

    tasks = set()

    def on_audio(radio_id, data):
        """Listeners are plain functions that rfblur's loop calls: start the talk as a task there."""
        t = asyncio.get_running_loop().create_task(heard(radio_id, data))
        tasks.add(t)
        t.add_done_callback(tasks.discard)

    ctx.on("audio", on_audio)

    @ctx.router.post("/api/p/voice-bridge-demo/pair")
    def set_pair(body: dict, who=ctx.need("admin")):
        """Pair two voice radios: {a, b, channel}. Nothing is passed until rfblur lets this plugin transmit."""
        a, b = str(body.get("a") or ""), str(body.get("b") or "")
        if not a or not b or a == b:
            raise HTTPException(400, "Choose two different radios.")
        pair.update({"a": a, "b": b, "channel": int(body.get("channel") or 0)})
        return dict(pair)

    @ctx.router.post("/api/p/voice-bridge-demo/talk")
    async def talk(body: dict, who=ctx.need("operator")):
        """The Talk button: one short transmission on one radio, for the person who pressed it. {radio, hold_s?, band_ok?}"""
        radio = str(body.get("radio") or "")
        hold = max(0.0, min(MOST_HOLD_S, float(body.get("hold_s") or 0)))
        try:
            sid = await ctx.talk_begin(radio, pair["channel"], 5, band_ok=bool(body.get("band_ok")))
        except Exception as e:
            raise HTTPException(409, str(e))
        try:
            await ctx.talk_audio(sid, CHUNK)
            await asyncio.sleep(hold)
        finally:
            await ctx.talk_end(sid)
        return {"ok": True}

    @ctx.router.get("/api/p/voice-bridge-demo/state")
    def state(who=ctx.need("viewer")):
        with lock:
            return dict(count, pair=dict(pair))
