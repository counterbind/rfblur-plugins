"""The timer plugin ships its own French and Spanish: core no longer holds the sentences only the timer shows."""
import json, os

from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = {"Authorization": "Bearer tok"}
OWN = ["The timer runs while this plugin is open and plays a sound when it finishes.", "Timer finished"]


def test_the_timer_brings_its_own_sentences(tmp_path):
    core = os.path.join(os.path.dirname(__import__("rfblur").__file__), "lang")
    for code in ("fr", "es"):
        assert not any(k in json.load(open(os.path.join(core, code + ".json"), encoding="utf-8")) for k in OWN)      # moved out of core
        mine = json.load(open(os.path.join(HERE, "timer", "lang", code + ".json"), encoding="utf-8"))
        assert all(mine.get(k) for k in OWN)
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        for code in ("fr", "es"):
            mine = json.load(open(os.path.join(HERE, "timer", "lang", code + ".json"), encoding="utf-8"))
            w = c.get("/api/lang/" + code).json()
            assert all(w[k] == mine[k] for k in OWN)                                       # served from the plugin's files


def test_the_timer_s_own_start_and_stop_are_in_the_timer_s_map_and_core_s_stay_core_s(tmp_path):
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        for code in ("fr", "es"):
            mine = json.load(open(os.path.join(HERE, "timer", "lang", code + ".json"), encoding="utf-8"))
            v2 = c.get("/api/lang/%s?v=2" % code).json()
            assert v2["_v"] == 2
            own = v2["plugins"]["timer"]["words"]
            assert own["Start"] == mine["Start"] and own["Stop"] == mine["Stop"]            # inside the timer's page: the timer's own words
            assert "Start" in v2["core"] and "Timer finished" not in v2["core"]               # elsewhere: core's; the timer's sentences are not core's
            flat = c.get("/api/lang/" + code).json()
            assert flat["Timer finished"] == mine["Timer finished"]                           # an older page still reads the plugin's sentences
