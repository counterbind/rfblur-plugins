"""The theme-ember plugin: its manifest is valid for this rfblur (every token known, every value good), and
switched on it adds its two themes to the list the page reads; switched off, it adds none."""
import os

from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config
from rfblur.plugin_host import manifest as M

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILE = os.path.join(HERE, "theme-ember", "rfblur-plugin.json")
H = {"Authorization": "Bearer tok"}


def test_manifest_is_valid_and_complete():
    m = M.load(open(FILE).read())
    assert m["interface"] == 3 and "themes:provide" in m["requires"] and m["kind"] == []
    assert [t["id"] for t in m["themes"]] == ["ember", "paper"]
    assert {t["kind"] for t in m["themes"]} == {"dark", "light"}
    for t in m["themes"]:                                   # a theme sets the ten colours, or leaves them to its base
        assert t["tokens"]["accent"].startswith("#")


def test_installed_and_on_it_supplies_its_themes_and_off_it_does_not(tmp_path):
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        assert c.get("/api/themes/plugins", headers=H).json() == {"themes": []}              # not on yet
        assert c.put("/api/plugins/v2/theme-ember", json={"enabled": True, "optional": []}, headers=H).status_code == 200
        got = c.get("/api/themes/plugins", headers=H).json()["themes"]
        assert [(t["key"], t["name"], t["kind"]) for t in got] == [("plug:theme-ember:ember", "Ember", "dark"), ("plug:theme-ember:paper", "Paper", "light")]
        assert got[0]["tokens"]["accent"] == "#ff8a3d" and got[0]["plugin_name"] == "Ember and Paper themes"
        assert c.put("/api/plugins/v2/theme-ember", json={"enabled": False}, headers=H).status_code == 200
        assert c.get("/api/themes/plugins", headers=H).json() == {"themes": []}              # off: users fall back
