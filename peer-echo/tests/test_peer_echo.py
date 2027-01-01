import json, os

from rfblur.plugin_host import manifest as M

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_manifest_declares_its_channels_and_asks_only_for_them():
    m = M.load(open(os.path.join(HERE, "rfblur-plugin.json")).read())
    assert [(c["name"], c["kind"], c["role"]) for c in m["peer_channels"]] == [("note", "messages", "viewer"), ("file", "stream", "viewer")]
    assert m["requires"] == ["peers:link@note", "peers:link@file"]
