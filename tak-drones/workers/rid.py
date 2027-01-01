"""The program of a Remote ID receiver's feed. rfblur hands it the receiver's stream and nothing else: no network, no
files. The receiver sends what it heard as JSON, one report a line (the fields the plugin's ingest documents, decoded,
or as raw ODID hex in a "raw" field). This program checks each line is a JSON object and tells the plugin, which turns
reports into drone markers; a line that is a short list of reports is passed on one at a time. It never sends to the
receiver."""
import json

MOST_IN_A_LIST = 50


def run(stream, host):
    buf = b""
    while True:
        data = stream.recv(4096)
        if not data:
            return
        buf = (buf + data)[-65536:]
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue                                 # a garbled line is skipped, not the stream dropped
            if isinstance(msg, dict):
                reports = msg["reports"] if isinstance(msg.get("reports"), list) else [msg]
            elif isinstance(msg, list):
                reports = msg
            else:
                continue
            for r in reports[:MOST_IN_A_LIST]:
                if isinstance(r, dict):
                    host.say(r)
