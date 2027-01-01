"""Tests run with rfblur's own Python (its development folder's .venv). Every plugin's driver and site folders are
importable, and a rfblur made in a test finds the plugins in this repository (trusted as official: development only)."""
import glob, os, sys

ROOT = os.path.dirname(os.path.abspath(__file__))
for sub in ("driver", "site"):
    for p in sorted(glob.glob(os.path.join(ROOT, "*", sub))):
        if p not in sys.path:
            sys.path.insert(0, p)
os.environ.setdefault("RFBLUR_PLUGINS", ROOT)
os.environ.setdefault("RFBLUR_DEV_TRUST", "1")


def _spec(protocol):
    """Drivers started without a rfblur server (a DriverHost made in a test) find radio kinds in this repository."""
    import json
    from rfblur.plugin_host import manifest as M
    for p in sorted(glob.glob(os.path.join(ROOT, "*", "rfblur-plugin.json"))):
        m = M.load(open(p).read())
        d = m["protocols"].get(protocol)
        if d:
            folder = os.path.dirname(p)
            paths = [os.path.join(ROOT, dep, "driver") for dep in m["depends"]] + [os.path.join(folder, "driver")]
            return {"module": d["module"], "class": d["class"], "paths": paths, "plugin": m["id"], "network": d.get("network") or {}}
    return None


from rfblur.drivers.host import DriverHost   # noqa: E402
DriverHost.resolve = staticmethod(_spec)


def driver_class(protocol):
    """A radio kind's driver class from this repository (what rfblur's driver runner would load)."""
    import importlib
    spec = _spec(protocol)
    if spec is None:
        from rfblur.drivers.base import load
        return load(protocol)
    for p in spec["paths"]:
        if p not in sys.path:
            sys.path.insert(0, p)
    return getattr(importlib.import_module(spec["module"]), spec["class"])


def plugin_module(pid, name):
    """A plugin's own server module (server/<name>.py) loaded under a name of its own, so plugins' modules never clash."""
    import importlib.util
    full = "cbp_%s_%s" % (pid.replace("-", "_"), name)
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, os.path.join(ROOT, pid, "server", name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


class DroppingSource:
    """A stand-in for a decoder or server on the network that drops its link now and then: it takes one connection at
    a time on 127.0.0.1, sends `first` (bytes, or what first(n) gives for connection number n), keeps the link for
    hold_s seconds and then closes it. `times` holds when each connection was made, `heard` what each one sent here."""

    def __init__(self, first=b"", hold_s=0.3, drops=True):
        import socket, threading
        self.first, self.hold_s, self.drops, self.times, self.heard, self.open = first, hold_s, drops, [], [], True
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        import socket, time
        while self.open:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.times.append(time.time())
            try:
                data = self.first(len(self.times)) if callable(self.first) else self.first
                if data:
                    c.sendall(data)
                c.settimeout(self.hold_s)
                end, got = time.time() + self.hold_s, b""
                while self.open and (time.time() < end or not self.drops):
                    try:
                        more = c.recv(4096)
                    except socket.timeout:
                        continue
                    if not more:
                        break
                    got += more
                self.heard.append(got)
            except OSError:
                pass
            finally:
                c.close()

    def close(self):
        self.open = False
        self.srv.close()


def wait_until(test, seconds=10.0, step=0.02):
    """True as soon as test() is, False when it still is not after that many seconds."""
    import time
    end = time.time() + seconds
    while time.time() < end:
        if test():
            return True
        time.sleep(step)
    return bool(test())


def garbage(seed=1, frame=b"", big=200000):
    """What a broken source sends, for tests: random bytes, text that is no frame, a frame cut short, a frame with
    noise in its middle, and a very long run with no end mark. The same for the same seed."""
    import random
    r = random.Random(seed)
    noise = lambda n: bytes(r.getrandbits(8) for _ in range(n))
    out = [noise(1), noise(64), noise(4096), b"\x00" * 300, b"\xff" * 300, b"\n\n\r\n", b"{\"a\":", b"[" * 5000, b"nan,inf,-inf,1e999\n", "é中😀".encode("utf-8", "surrogatepass"),
           noise(big).replace(b"\n", b" ")]
    if frame:
        out += [frame[:len(frame) // 2], frame[:1], frame[:-1], frame[:len(frame) // 2] + noise(40) + frame[len(frame) // 2:], frame * 3 + frame[:3]]
    r.shuffle(out)
    return out


def audit_lines(store, limit=1000):
    """Every line of the audit log, newest first, as {id, t, who, what, detail}: rfblur's own lines, and the lines
    plugins wrote with ctx.audit. Where they are kept is rfblur's own matter and has changed: up to rfblur 0.99.3.6
    both were in one list (a plugin's line as what "plugin", by "<person> (<plugin id>)" or by the plugin's id);
    from 0.99.3.7 on a plugin's lines are in the record's "plugin" book (what "<plugin id>.audit", the person in the
    line's facts) and the audit list holds rfblur's own lines only. A test that asks what a plugin wrote asks here,
    and gets the lines in the one shape whichever rfblur it runs with."""
    rows = [dict(r) for r in store.audit_list(limit)]
    record = getattr(store, "record", None)
    if record is not None:
        for r in record.list(book="plugin", limit=limit):
            facts = r.get("detail") if isinstance(r.get("detail"), dict) else {}
            pid = str(r.get("actor") or "").partition("plugin:")[2] or str(r.get("actor") or "")
            what = str(r.get("what") or "")
            rows.append({"id": r.get("seq"), "t": r.get("t"), "who": "%s (%s)" % (facts["who"], pid) if facts.get("who") else pid,
                         "what": "plugin" if what.endswith(".audit") else what, "detail": facts.get("text") or ""})
    return sorted(rows, key=lambda r: -(r.get("id") or 0))[:limit]


import pytest   # noqa: E402


@pytest.fixture(autouse=True)
def _program_token_is_a_person_in_plugin_tests(monkeypatch):
    """These tests drive dark with the program token. In the product that token is an app without powers (rfblur core/darkpower.py actor_of), so a test that
    needs a person to go dark gives the token that standing, as rfblur's own older tests do."""
    from rfblur.core import darkpower as DPW
    real = DPW.Powers.actor_of

    def lenient(who):
        if who.get("kind") == "token":
            return DPW.person(who["name"])
        return real(who)
    monkeypatch.setattr(DPW.Powers, "actor_of", staticmethod(lenient))


import pytest   # noqa: E402


@pytest.fixture(autouse=True)
def _a_part_built_alone_is_live_in_tests(monkeypatch):
    """A part that asks "is rfblur dark?" and was never wired is told "dark" (core/darklevel.py UNWIRED: fails closed). A driver host or other part made on its own in a test is live, as
    these tests have always had it; a test of a whole rfblur answers from the real flag."""
    from rfblur.core import darklevel as DL
    monkeypatch.setattr(DL, "UNWIRED_ANSWER", [False])
