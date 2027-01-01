"""A plugin that fetches from named outside hosts says in its manifest whose data or service that is (credits), so the About
section and the licenses page can name them."""
import glob, json, os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEYS = {"name", "what", "terms", "credit", "home"}


def manifests():
    for path in sorted(glob.glob(os.path.join(ROOT, "*", "rfblur-plugin.json"))):
        with open(path, encoding="utf-8") as fh:
            yield json.load(fh)


def scopes(m):
    for item in list(m.get("requires") or []) + list(m.get("optional") or []):
        yield item if isinstance(item, str) else str(item.get("scope", ""))


def test_every_plugin_that_fetches_from_named_hosts_has_credits():
    missing = [m["id"] for m in manifests() if any(s.startswith("internet:fetch@") for s in scopes(m)) and not m.get("credits")]
    assert not missing, "These plugins fetch from outside hosts but list no credits in their manifest: %s" % ", ".join(missing)


def test_credits_are_complete():
    for m in manifests():
        for c in m.get("credits") or []:
            assert set(c) <= KEYS and c.get("name") and c.get("terms") and c.get("home", "").startswith("https://"), (m["id"], c.get("name"))


def test_the_coverage_plugin_credits_its_elevation_data():
    m = next(m for m in manifests() if m["id"] == "coverage")
    c = m["credits"][0]
    assert c["name"] == "AWS Terrain Tiles" and "U.S. Geological Survey" in c["credit"]
