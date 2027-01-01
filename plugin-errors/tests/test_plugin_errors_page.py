"""The Plugin errors page: its own logic (page-src/rows.ts) is run with Node by tests/rows.test.mjs, and the pane
offers what it should. Skipped where there is no Node that reads TypeScript (22.18 or later)."""
import os, re, shutil, subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PANE = open(os.path.join(HERE, "..", "page-src", "Pane.svelte"), encoding="utf-8").read()


def test_rows_filters_downloads_and_copy():
    node = shutil.which("node")
    if not node:
        pytest.skip("no Node here")
    v = [int(x) for x in re.findall(r"\d+", subprocess.run([node, "--version"], capture_output=True, text=True).stdout)[:2]]
    if v < [22, 18]:
        pytest.skip("this Node does not read TypeScript")
    r = subprocess.run([node, "--no-warnings", os.path.join(HERE, "rows.test.mjs")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr[-3000:]


def test_the_pane_says_exactly_what_each_button_does():
    for label in ("Pause", "Resume", "Download as text", "Download as CSV", "Download as JSON", "Copy", "Clear this view", "Clear the errors kept on the server",
                  "Make a test error", "All plugins", "Cancel", "This removes every plugin error kept on the server. It cannot be undone."):
        assert ">%s<" % label in PANE or ">%s " % label in PANE or "<p>%s" % label in PANE, label
    assert "{#if admin && canClear}<button class=\"danger\" onclick={() => (confirming = true)}>Clear the errors kept on the server</button>{/if}" in PANE     # only with the permission, and it asks first
    assert "{#if admin}<button onclick={testError}" in PANE                                # the test error is an administrator's
    assert "may = admin" in PANE and ">Only administrators can see plugin errors.<" in PANE  # as rfblur's own log
    # without the permission for the words: said plainly, with the way to it
    assert "{#if !detail}<p class=\"small soft\">The error text and traces are hidden: this plugin may not read them." in PANE and "rfblur.open({ permissions: true })" in PANE
    assert "RANK[r.level] ?? 99" in PANE                                                    # a level not known here sorts above the rest, and is shown (rows.ts)
    assert "@media (max-width: 720px)" in PANE and "thead { display: none; }" in PANE      # a narrow screen: rows stack
    for key in ("t", "plugin", "level", "kind", "where", "text", "count"):                 # every column sorts
        assert '<SortTh {s} key="%s" />' % key in PANE
    assert "sorter<Row>('plugin-errors'" in PANE and "'t', 'desc')" in PANE                # newest first to begin with, the choice kept


def test_every_word_of_the_page_has_french_and_spanish():
    import json
    import pathlib
    import rfblur
    here = pathlib.Path(__file__).resolve().parents[1]
    lang = pathlib.Path(rfblur.__file__).parent / "lang"
    page = (here / "page-src" / "Pane.svelte").read_text(encoding="utf-8")
    manifest = json.loads((here / "rfblur-plugin.json").read_text(encoding="utf-8"))
    words = {manifest["name"], manifest["about"]} | {o["why"] for o in manifest["optional"]}
    words |= {w.strip() for w in re.findall(r">([A-Z][^<>{}]*[a-z.])\s*<", page)}                    # what stands between tags
    words |= set(re.findall(r"(?:title|placeholder|aria-label)=\"([^\"]+)\"", page))
    words |= set(re.findall(r"say\('([^']+)'\)", page)) | set(re.findall(r"\? '([A-Z][^']+\.)' : '([A-Z][^']+\.)'", page)[0])
    words |= {"arrived since", "shown", "in this view", "times, first at", "Plugin, A to Z", "Times, highest first", "Events, highest first", "Time, newest first"}
    assert len(words) > 45
    for name in ("fr", "es"):
        have = json.loads((lang / (name + ".json")).read_text(encoding="utf-8"))
        missing = sorted(w for w in words if not have.get(w))
        assert not missing, (name, missing)
