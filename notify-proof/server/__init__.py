"""Two channels for the notification front door, to show a second channel works and that dark holds one that would leave this machine.
Each writes one line to `sent.log` in this plugin's own folder. Nothing is sent anywhere."""
import json, os, time


def setup(ctx):
    path = os.path.join(ctx.data_dir, "sent.log")

    def write(channel):
        def go(args):                  # what rfblur hands a channel: {address, title, text, level}
            os.makedirs(ctx.data_dir, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": time.time(), "channel": channel, "address": args.get("address") or "", "title": args.get("title"), "text": args.get("text"), "level": args.get("level")}) + "\n")
            return {"done": "written"}
        return go

    ctx.extend("core.notify_channel", "siren", write("siren"), label="Siren (this machine)", leaves="local", address_field="")
    ctx.extend("core.notify_channel", "relay", write("relay"), label="Relay (network)", leaves="network", address_field="Relay address")
