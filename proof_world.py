"""What the proof plugins' tests share: a rfblur in a test with one plugin folder of this repository installed as a file (so it is third party and runs in a
process of its own) or, for "inside", marked official so it runs inside rfblur. Stand-ins only; every address is 127.0.0.1."""
import base64, io, json, os, time, zipfile

from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config

ROOT = os.path.dirname(os.path.abspath(__file__))
H = {"Authorization": "Bearer tok"}
PW = "a long password"


def wait(cond, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def package(folder):
    """The plugin folder as the file an administrator would install."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for base, dirs, files in os.walk(os.path.join(ROOT, folder)):
            dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__", "node_modules")]
            for f in files:
                full = os.path.join(base, f)
                z.write(full, os.path.relpath(full, os.path.join(ROOT, folder)))
    return base64.b64encode(buf.getvalue()).decode()


class World:
    def __init__(self, tmp, kind, folder, pid=None, grants=None, accounts=("sam:admin", "op:operator", "vw:viewer")):
        self.kind, self.pid = kind, pid or folder
        empty = os.path.join(str(tmp), "no-plugins")
        os.makedirs(empty, exist_ok=True)
        # inside rfblur: found in this repository (official, development trust); own process: installed as a file, third party
        # (a file the project did not sign cannot take a project id, so for this test world the id is taken off the project's list; the list is put back at close)
        self._ids = None
        if kind != "inside":
            from rfblur.plugin_host import project_ids
            self._ids = project_ids.PROJECT_IDS
            project_ids.PROJECT_IDS = frozenset(self._ids - {self.pid})
        self.app = create_app(Config(data_dir=str(tmp), demo=True, token="tok", plugins=ROOT if kind == "inside" else empty))
        self.cm = TestClient(self.app)
        self.c = self.cm.__enter__()
        self.tok = {}
        for a in accounts:
            name, role = a.split(":")
            assert self.c.post("/api/accounts", json={"name": name, "role": role, "password": PW}, headers=H).status_code == 200
            self.tok[name] = self.app.state.auth.login(name, PW)
        if kind != "inside":
            r = self.c.post("/api/plugins/v2/file", json={"name": self.pid + ".cbp", "data": package(folder)}, headers=H)
            assert r.status_code == 200, r.text
        r = self.c.put("/api/plugins/v2/" + self.pid, json={"enabled": True, "optional": grants or []}, headers=H)
        assert r.status_code == 200 and r.json().get("enabled"), r.text
        if kind == "inside":
            assert self.pid in self.app.state.phost.loaded
        else:
            wait(lambda: self.pid in self.app.state.plugin_procs.procs and self.app.state.plugin_procs.procs[self.pid].ready.is_set(), 30)

    def h(self, who):
        return {"Authorization": "Bearer " + self.tok[who]}

    def url(self, path):
        return "/api/p/%s/%s" % (self.pid, path)

    def close(self):
        self.cm.__exit__(None, None, None)
        if self._ids is not None:
            from rfblur.plugin_host import project_ids
            project_ids.PROJECT_IDS = self._ids
            self._ids = None
