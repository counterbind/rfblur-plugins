"""Official plugins leave out of backups and data files only the folders that are clearly caches: what the plugin fetches or rebuilds by itself,
cheaply, and no person would have to bring in again by hand on a machine that may have no internet. Everything else is the owner's to decide."""
import json, os, subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

EXCLUDED = {"weather": ["tiles/", "sources/"], "tak-terrain": ["work/", "borrowed/"], "translate": ["downloads/"]}
BEFORE = {"weather": "1.3.0", "tak-terrain": "1.0.0", "translate": "1.1.3"}        # the version each had before, and each moved by one patch
# folders that stay in a backup: downloaded or hand-made data that may have to be brought in again by hand (or with internet) on a box that has none
KEPT = {"plan": ["exports/", "site/", "engine/", "profiles2/"], "contours": ["states/"], "coverage": ["*.hgt"], "tak-terrain": ["squares/", "packages/"],
        "structures": ["lands/"]}


def manifest(pid):
    with open(os.path.join(ROOT, pid, "rfblur-plugin.json"), encoding="utf-8") as fh:
        return json.load(fh)


def test_only_the_clear_caches_are_left_out():
    for pid, paths in EXCLUDED.items():
        assert manifest(pid)["data"]["exclude"] == paths, pid
    for pid, folders in KEPT.items():
        have = (manifest(pid).get("data") or {}).get("exclude") or []
        assert not [f for f in folders if f in have or any(h.rstrip("/") == f.rstrip("/") for h in have)], (pid, have)


def test_each_changed_plugin_has_the_next_patch_version():
    for pid, before in BEFORE.items():
        a, b, c = (int(x) for x in before.split("."))
        now = tuple(int(x) for x in manifest(pid)["version"].split("."))
        assert now >= (a, b, c + 1), pid                         # at least the next patch (weather went on to 1.4.0 with the alert record)


def test_each_excluded_folder_is_one_the_plugin_makes_itself():
    code = {pid: "".join(open(os.path.join(dp, f), encoding="utf-8").read() for dp, _d, fs in os.walk(os.path.join(ROOT, pid, "server")) for f in fs if f.endswith(".py")) for pid in EXCLUDED}
    assert '"tiles"' in code["weather"] and '"sources"' in code["weather"]
    assert '"work"' in code["tak-terrain"] and '"borrowed"' in code["tak-terrain"]
    assert '"downloads"' in code["translate"]
