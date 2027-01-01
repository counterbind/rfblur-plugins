"""A plugin declares settings per person; rfblur keeps them for each person and the plugin reads them with ctx.personal."""
import os

from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config
from rfblur.plugin_host import manifest as M

H = {"Authorization": "Bearer tok"}
HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_the_manifest_passes_the_check():
    m = M.load(open(os.path.join(HERE, "personal-demo", "rfblur-plugin.json")).read())
    assert [o["key"] for o in m["personal"]] == ["nickname", "units", "digest", "limit", "password"]


def test_each_person_has_their_own_values_and_the_secret_is_never_shown(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        assert c.put("/api/plugins/v2/personal-demo", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
        row = next(x for x in c.get("/api/plugins/v2", headers=H).json()["plugins"] if x["id"] == "personal-demo")
        assert [o["key"] for o in row["personal"]] == ["nickname", "units", "digest", "limit", "password"]       # the page draws the form from this
        got = c.get("/api/plugins/v2/personal-demo/mine", headers=H).json()
        assert {s["key"]: s["value"] for s in got["settings"]} == {"nickname": None, "units": "metric", "digest": None, "limit": 20, "password": False}
        r = c.put("/api/plugins/v2/personal-demo/mine/settings", json={"nickname": "Ann", "units": "imperial", "digest": True, "limit": 5, "password": "hunter2"}, headers=H)
        assert r.status_code == 200, r.text
        assert {s["key"]: s["value"] for s in r.json()["settings"]} == {"nickname": "Ann", "units": "imperial", "digest": True, "limit": 5, "password": True}
        assert "hunter2" not in r.text
        # the plugin reads the settings of the person whose call it is: a person's own session (the server's own token is nobody, and nobody may read another account's
        # settings without the scope personal:read)
        assert c.post("/api/accounts", json={"name": "ann", "role": "operator", "password": "long enough pw"}, headers=H).status_code == 200
        ann = TestClient(c.app)
        assert ann.post("/api/login", json={"name": "ann", "password": "long enough pw"}).status_code == 200
        assert ann.put("/api/plugins/v2/personal-demo/mine/settings", json={"nickname": "Ann", "units": "imperial", "digest": True, "limit": 5, "password": "hunter2"}).status_code == 200
        seen = ann.get("/api/p/personal-demo/mine").json()
        assert seen == {"nickname": "Ann", "units": "imperial", "digest": True, "limit": 5, "password": "set"}      # the plugin reads them
        assert c.get("/api/p/personal-demo/mine", headers=H).json().get("scope") == "personal:read"         # not for the server's own token: it is nobody
        assert c.put("/api/plugins/v2/personal-demo/mine/settings", json={"colour": "red"}, headers=H).status_code == 400   # only what it declares
        assert c.put("/api/plugins/v2/personal-demo/mine/settings", json={"units": "cubits"}, headers=H).status_code == 400
        c.put("/api/plugins/v2/personal-demo/mine/settings", json={"password": None, "nickname": ""}, headers=H)
        got = {s["key"]: s["value"] for s in c.get("/api/plugins/v2/personal-demo/mine", headers=H).json()["settings"]}
        assert got["password"] is False and got["nickname"] is None


