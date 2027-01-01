"""The text service stand-in gives text.ask and text.summarise; the caller demo asks for them without naming who gives them. Nothing in these
tests leaves this machine."""
import json, os

from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config
from rfblur.plugin_host import manifest as M

H = {"Authorization": "Bearer tok"}
HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_the_manifests_pass_the_check():
    for pid in ("echo-llm-demo", "ask-demo", "backup-folder-demo"):
        M.load(open(os.path.join(HERE, pid, "rfblur-plugin.json")).read())


def test_the_caller_gets_the_streamed_answer_from_the_chosen_stand_in(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        assert c.put("/api/plugins/v2/echo-llm-demo", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
        assert c.put("/api/plugins/v2/ask-demo", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
        r = c.get("/api/p/ask-demo/ask", params={"prompt": "hello there"}, headers=H)
        assert r.status_code == 409 and "No plugin is chosen" in r.text                          # nobody is chosen until an administrator chooses
        row = next(k for k in c.get("/api/services-broker", headers=H).json()["kinds"] if k["kind"] == "text.ask")
        assert [p["ref"] for p in row["providers"]] == ["echo-llm-demo/echo"] and [x["plugin"] for x in row["callers"]] == ["ask-demo"]
        c.put("/api/services-broker", json={"kind": "text.ask", "provider": "echo-llm-demo/echo"}, headers=H)
        c.put("/api/services-broker", json={"kind": "text.summarise", "provider": "echo-llm-demo/first_words"}, headers=H)
        got = c.get("/api/p/ask-demo/ask", params={"prompt": "hello there"}, headers=H).json()
        assert got["text"].strip() == "You asked: hello there" and len(got["parts"]) >= 3          # it arrived in parts
        assert c.get("/api/p/ask-demo/summary", params={"text": "one two three four five six seven eight nine ten"}, headers=H).json()["text"] == "one two three four five six seven eight"
        sentence = next(k for k in c.get("/api/services-broker", headers=H).json()["kinds"] if k["kind"] == "text.ask")["destination"]["sentence"]
        assert "keeps it on this machine" in sentence
