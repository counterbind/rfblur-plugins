"""Every service and action a plugin declares says precisely what it does (rfblur's own checks of the manifest), every
ctx.offer in a plugin's code is declared, and the radio drivers describe the actions they offer to automation."""
import ast, glob, json, os, re

import pytest

from rfblur.plugin_host import declare as D, manifest as M

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFESTS = sorted(glob.glob(os.path.join(ROOT, "*", "rfblur-plugin.json")))


def offered_in_code(folder):
    names = set()
    for path in glob.glob(os.path.join(folder, "server", "**", "*.py"), recursive=True):
        names |= set(re.findall(r"""\bctx\.offer\(\s*["']([a-z_0-9]+)["']""", open(path, encoding="utf-8").read()))
    return names


def acted_in_code(folder):
    names = set()
    for path in glob.glob(os.path.join(folder, "server", "**", "*.py"), recursive=True):
        names |= set(re.findall(r"""\bctx\.action\(\s*["']([a-z_0-9]+)["']""", open(path, encoding="utf-8").read()))
    return names


@pytest.mark.parametrize("path", MANIFESTS, ids=lambda p: os.path.basename(os.path.dirname(p)))
def test_manifest_reads_and_declares_what_its_code_offers(path):
    m = M.load(open(path, encoding="utf-8").read())              # refused here when a does text is vague
    folder = os.path.dirname(path)
    code = offered_in_code(folder)
    declared = {o["name"] for o in m["offers"]}
    assert code <= declared, "%s offers %s in code without declaring it" % (m["id"], sorted(code - declared))
    assert declared <= code, "%s declares %s but never offers it" % (m["id"], sorted(declared - code))
    assert acted_in_code(folder) <= {a["id"] for a in m["actions"]}
    if declared or m["actions"]:
        assert m["interface"] == 3, "%s declares offers or actions: it declares interface 3" % m["id"]


def driver_actions():
    for path in sorted(glob.glob(os.path.join(ROOT, "radio-*", "driver", "*", "*_driver.py"))):
        tree = ast.parse(open(path, encoding="utf-8").read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "actions" for t in node.targets) and isinstance(node.value, ast.Tuple):
                rows = [ast.literal_eval(e) for e in node.value.elts]
                yield os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(path)))), [(r[:-1], r[-1]) if isinstance(r[-1], dict) else (r, {}) for r in rows]


def test_driver_actions_that_describe_themselves_are_precise_and_the_rest_are_buttons_only():
    seen = 0
    for plugin, acts in driver_actions():
        for a, extra in acts:
            if len(a) in (4, 5):
                seen += 1
                effects = D.check_effects(a[-1], a[0])
                D.check_does(a[-2], a[0], a[1], effects, "The driver action %s.%s" % (plugin, a[0]))
                assert set(extra) <= {"automation", "interval", "interval_hand"}
            else:
                assert len(a) in (2, 3)
    assert seen >= 10
    ids = {(p, a[0]): extra for p, acts in driver_actions() for a, extra in acts if len(a) in (4, 5)}
    assert ("radio-meshcore", "advert") in ids and ("radio-meshtastic", "reboot") in ids
    # only these are offered to automation; everything that restarts, powers off or erases a radio is a button for a person
    offered = {k for k, extra in ids.items() if extra.get("automation") is True}
    assert offered == {("radio-meshcore", "advert"), ("radio-meshcore", "advert_flood"), ("radio-meshcore", "sync_clock"), ("radio-reticulum", "announce"),
                       ("radio-iridium", "signal"), ("radio-iridium", "check"), ("radio-sms", "signal")}
    # the factory reset erases a radio's keys for good, and shutdown is not "quieter": it changes the radio's state
    assert not any(a[0] == "factory_reset" and len(a) in (4, 5) for _p, acts in driver_actions() for a, _x in acts)
    assert not any(a[0] == "shutdown" and "quieter" in a[-1] for _p, acts in driver_actions() for a, _x in acts)
    # the transmitting ones are limited in time as well, by rfblur
    for k in (("radio-meshcore", "advert"), ("radio-meshcore", "advert_flood"), ("radio-reticulum", "announce"), ("radio-iridium", "check")):
        assert ids[k].get("interval", 0) >= 600
    assert ids[("radio-iridium", "check")]["interval"] == 1800 and ids[("radio-iridium", "check")]["interval_hand"] == 60 and ids[("radio-meshcore", "advert_flood")]["interval"] == 3600
