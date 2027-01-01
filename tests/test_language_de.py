"""The language-de plugin: a language pack with no code. Switched on it adds German to the language list, with its name, and the page's
words in German; the warnings stay with their English beside them; switched off the language is gone."""
import json, os

from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config
from rfblur.plugin_host import manifest as M

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILE = os.path.join(HERE, "language-de", "rfblur-plugin.json")
H = {"Authorization": "Bearer tok"}


def test_manifest_is_valid():
    m = M.load(open(FILE).read())
    assert m["interface"] == 3 and m["kind"] == [] and "languages:provide" in m["requires"]
    assert m["packs"] == [{"for": "core", "languages": ["de"]}]


def test_german_end_to_end(tmp_path):
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        assert c.get("/api/lang/de").status_code == 404                                    # not on yet
        assert c.put("/api/plugins/v2/language-de", json={"enabled": True, "optional": []}, headers=H).status_code == 200
        assert {"code": "de", "name": "Deutsch", "dir": "ltr"} in c.get("/api/lang").json()
        w = c.get("/api/lang/de").json()
        assert w["Settings"] == "Einstellungen" and w["Messages"] == "Nachrichten" and w["_locale"] == "de-DE"
        assert "Go dark?" not in w                                                         # not translated: it stays English
        assert c.put("/api/plugins/v2/language-de", json={"enabled": False}, headers=H).status_code == 200
        assert c.get("/api/lang/de").status_code == 404


def test_the_fixed_rule_for_a_pack_signed_by_the_project(tmp_path):
    """The German pack is signed by the project (here: the bundled folder counts as signed): core ships no German, so a fixed label of three
    words or fewer is shown from the pack; a longer fixed sentence is shown with its English beside it."""
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        assert c.put("/api/plugins/v2/language-de", json={"enabled": True, "optional": []}, headers=H).status_code == 200
        pack = json.load(open(os.path.join(HERE, "language-de", "lang", "packs", "core", "de.json"), encoding="utf-8"))
        w = c.get("/api/lang/de?v=2").json()["core"]
        short = [k for k, v in pack.items() if not k.startswith("_") and k in __import__("rfblur.plugin_host.langs", fromlist=["x"]).fixed_words() and len(k.split()) <= 3]
        assert short and all(w[k] == pack[k] for k in short)
        assert not any("[English:" in w[k] for k in short)


LONG = ["Every radio is disconnected, and told to stop transmitting where its firmware allows. Weather, online maps, web hooks and the TAK gateway stop. Scheduled and automatic messages are skipped, not saved up. rfblur stays dark, even after a restart, until someone chooses Go live.",
        "rfblur is not running as root in its container, so it cannot give each plugin a user of its own: an enabled third-party plugin can read rfblur's database and keys. Run rfblur as the standard compose.yaml does (user \"0:0\"), or use only official plugins.",
        "The rfblur project has checked this version, but it is written and maintained by a third party, not by rfblur.",
        "This is a third-party plugin that rfblur does not check for updates. Keeping it up to date is your responsibility: check its project page regularly."]


def test_the_long_fixed_sentences_are_translated_and_shown_with_the_english_beside_them(tmp_path):
    """The go-dark question and the three plugin warnings: the pack has real German for them, and the page shows it with the English beside it."""
    from rfblur.plugin_host import langs as L
    pack = json.load(open(os.path.join(HERE, "language-de", "lang", "packs", "core", "de.json"), encoding="utf-8"))
    fixed = L.fixed_words()
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        assert c.put("/api/plugins/v2/language-de", json={"enabled": True, "optional": []}, headers=H).status_code == 200
        shown = c.get("/api/lang/de?v=2").json()["core"]
    for en in LONG:
        assert en in fixed and len(en.split()) > 3, en
        de = pack[en]
        assert de and de != en and "[English:" not in de
        assert shown[en] == "%s [English: %s]" % (de, en)
    assert "Wieder senden" in pack[LONG[0]] and "Erweiterung" in pack[LONG[3]]
