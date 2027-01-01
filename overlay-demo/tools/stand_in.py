#!/usr/bin/env python3
"""A stand-in for a network companion container. It speaks the network companion messages (rfblur docs/COMPANIONS.md, Network companions) on this
machine's loopback address and creates NO tunnel, no interface and no connection to anything. It reports one network under a made-up interface name
(`--interface`, default demo0) and its addresses (`--address`), which an administrator maps by hand on Settings, Networks.

    python3 tools/stand_in.py --port 8793 --interface demo0 --code DEMO-1234

  GET  /api/health              {"ok": true}
  GET  /api/networks            {"protocol": 1, "networks": [...]}
  PUT  /api/networks/demo       {"on": true|false}: off at once; on goes to "needs-sign-in" with a code (when --code is given) until signed in
  POST /api/stand-in/sign-in    (only with --allow-control) what a person doing the sign-in would do: the network comes up
  --ignore-off                  never obeys "off" (to see rfblur report a network that did not stop)
  --token T                     asks for Authorization: Bearer T on everything but /api/health
"""
import argparse, hmac, json, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROTOCOL = 1


class StandIn:
    def __init__(self, port=0, interface="demo0", address="10.77.0.2", code="", token="", ignore_off=False, allow_control=False, on=True):
        self.interface, self.address, self.code, self.token = interface, address, code, token
        self.ignore_off, self.allow_control = ignore_off, allow_control
        self.state, self.signed_in = ("up" if on and not code else ("needs-sign-in" if on and code else "off")), not code
        self.calls = []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, status, body):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def allowed(self):
                if not me.token or self.path == "/api/health":
                    return True
                got = self.headers.get("Authorization", "")
                return hmac.compare_digest(got.encode(), ("Bearer " + me.token).encode())

            def body(self):
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    return json.loads(self.rfile.read(min(n, 4096)) or b"{}")
                except ValueError:
                    return None

            def do_GET(self):
                me.calls.append(("GET", self.path, None))
                if not self.allowed():
                    return self.send(401, {"detail": "A token is needed."})
                if self.path == "/api/health":
                    return self.send(200, {"ok": True, "version": "0.1"})
                if self.path == "/api/networks":
                    return self.send(200, {"protocol": PROTOCOL, "networks": [me.network()]})
                self.send(404, {"detail": "Not found."})

            def do_PUT(self):
                b = self.body()
                me.calls.append(("PUT", self.path, b))
                if not self.allowed():
                    return self.send(401, {"detail": "A token is needed."})
                if self.path != "/api/networks/demo":
                    return self.send(404, {"detail": "There is no such network."})
                if not isinstance(b, dict) or list(b) != ["on"] or not isinstance(b["on"], bool):
                    return self.send(400, {"detail": "Send {\"on\": true} or {\"on\": false}."})
                me.switch(b["on"])
                self.send(200, me.network())

            def do_POST(self):
                me.calls.append(("POST", self.path, None))
                if not self.allowed():
                    return self.send(401, {"detail": "A token is needed."})
                if self.path == "/api/stand-in/sign-in" and me.allow_control:
                    me.sign_in()
                    return self.send(200, me.network())
                self.send(404, {"detail": "Not found."})

        self.srv = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.port = self.srv.server_address[1]
        self.thread = None

    # what the network is
    def network(self):
        up = self.state in ("up", "starting", "needs-sign-in")
        out = {"id": "demo", "name": "Demo network", "kind": "stand-in", "on": up, "state": self.state, "interface": self.interface,
               "addresses": [self.address] if self.state == "up" else [], "peers": 2 if self.state == "up" else 0,
               "detail": "A stand-in: no tunnel exists."}
        if self.state == "needs-sign-in":
            out["sign_in"] = {"url": "https://sign-in.example.invalid/demo", "code": self.code, "note": "Enter the code on the sign-in page (this address is not opened by rfblur)."}
        return out

    def switch(self, on):
        if not on:
            if not self.ignore_off:
                self.state = "off"
            return
        self.state = "up" if self.signed_in else "needs-sign-in"

    def sign_in(self):
        self.signed_in = True
        if self.state == "needs-sign-in":
            self.state = "up"

    def start(self):
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=8793)
    ap.add_argument("--interface", default="demo0")
    ap.add_argument("--address", default="10.77.0.2")
    ap.add_argument("--code", default="")
    ap.add_argument("--token", default="")
    ap.add_argument("--ignore-off", action="store_true")
    ap.add_argument("--allow-control", action="store_true")
    a = ap.parse_args()
    s = StandIn(a.port, a.interface, a.address, a.code, a.token, a.ignore_off, a.allow_control)
    print("Stand-in network companion on 127.0.0.1:%d (interface name %s; no tunnel is made)" % (s.port, a.interface))
    try:
        s.srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
