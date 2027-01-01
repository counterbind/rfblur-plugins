"""The program of a Flipper Zero's feed. rfblur hands it the Flipper's command line (a stream of bytes both ways) and nothing else: no network, no files.
What the Flipper prints goes to the plugin as text, in pieces small enough for one message and no faster than rfblur allows; what the plugin says
({"in": text}) is written to the Flipper as it is. It knows nothing of the commands."""
import threading, time

PIECE = 1200                      # characters in one message: well under 4096 bytes even when every one of them needs an escape
GAP = 0.07                        # seconds between two messages: under the 20 a second this kind declares


def pieces(text, size=PIECE):
    return [text[i:i + size] for i in range(0, len(text), size)]


def run(stream, host):
    lock = threading.Lock()

    def heard(env):
        data = env.get("data") if isinstance(env, dict) else None
        text = data.get("in") if isinstance(data, dict) else None
        if not isinstance(text, str) or not text:
            return
        if not host.can_send:
            host.say({"note": "Nothing can be sent to the Flipper now: sending to it is not allowed for this feed."})
            return
        with lock:
            stream.sendall(text.encode("utf-8", "replace"))

    host.on(heard)
    host.say({"note": "connected"})
    held, last = b"", 0.0
    while True:
        data = stream.recv(4096)
        if not data:
            return
        data = held + data
        # a character of several bytes cut in two by the read is kept for the next one
        cut = len(data)
        for back in range(1, min(4, len(data)) + 1):
            b = data[-back]
            if b >= 0xC0:
                cut = len(data) - back
                break
            if b < 0x80:
                break
        held, data = data[cut:], data[:cut]
        for part in pieces(data.decode("utf-8", "replace")):
            wait = GAP - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
            host.say({"o": part})
            last = time.monotonic()
