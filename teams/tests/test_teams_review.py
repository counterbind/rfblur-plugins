"""Teams and the incident record: its incidents are incidents of rfblur's shared record (kind teams), opened and closed through ctx, with their
events in the timeline; the incidents it had before are moved once; and the review page's data."""
import json, pathlib, sqlite3, time

from test_teams import H, ALL, start, wait

VERSION = json.loads((pathlib.Path(__file__).resolve().parents[1] / "rfblur-plugin.json").read_text())["version"]
WRITE = ALL + ("incidents:write",)


def core(c, iid):
    return c.get("/api/incident-records/%d" % iid, headers=H).json()


def kinds(c, iid):
    return [e["what"] for e in core(c, iid)["entries"]]


def test_an_incident_of_teams_is_an_incident_of_the_record_and_its_events_are_its_timeline(tmp_path):
    c, tm = start(tmp_path, optional=WRITE)
    try:
        c.put("/api/teams/settings", json={"listen": {"dm1": {"channels": [0, 2]}}}, headers=H)
        i = c.post("/api/teams/incidents", json={"name": "River flood", "started_t": "2026-12-19T09:30:00Z", "conversations": [{"radio": "dm1", "channel": 0}, {"radio": "dm1", "channel": 2}, {"radio": "dm1", "channel": 5}]}, headers=H).json()
        assert i["core_incident"]
        cid = i["core_incident"]
        rec = core(c, cid)
        assert (rec["kind"], rec["owner"], rec["owner_ref"], rec["opened_by"], rec["state"], rec["pinned"], rec["title"]) == ("teams", "teams", str(i["id"]), "plugin:teams", "open", True, "River flood")
        assert rec["started_t"] == 1797672600 and rec["started_stated"] and [x["channel"] for x in rec["conversations"]] == [0, 2]
        assert c.post("/api/teams/incidents", json={"name": "Bad", "started_t": "yesterday"}, headers=H).status_code == 400
        assert len(c.get("/api/teams", headers=H).json()["incidents"]) == 1            # the one that failed left nothing behind
        a = c.post("/api/teams/units", json={"name": "Medic 1", "kind": "team"}, headers=H).json()
        c.put("/api/teams/units/%d" % a["id"], json={"status": "deployed", "assignment": "Division A"}, headers=H)
        c.post("/api/teams/units/%d/checkin" % a["id"], json={"note": "on scene"}, headers=H)
        c.post("/api/teams/log", json={"text": "Briefing done at the church"}, headers=H)
        c.post("/api/teams/patients", json={"tag": "a1", "color": "red", "where": "Bridge", "note": "adult, leg"}, headers=H)
        es = core(c, cid)["entries"]
        mine = [e for e in es if e["what"].startswith("incident.plugin.teams.")]
        assert {e["actor"] for e in mine} == {"plugin:teams@" + VERSION} and {e["book"] for e in es} == {"incident"}
        got = {e["what"].split(".")[-1]: e for e in mine}
        assert {"started", "board_added", "status", "checkin", "log", "patient_listed"} <= set(got)
        assert got["status"]["detail"]["team"] == "Medic 1" and got["status"]["detail"]["status"] == "deployed" and got["status"]["sealed"]["text"] == "Medic 1: Deployed, Division A"
        assert got["log"]["detail"]["auto"] == 0 and got["log"]["sealed"]["text"] == "Briefing done at the church"
        assert "A1" not in str([e["sealed"] for e in mine]) and "Bridge" not in str([e["sealed"] for e in mine])      # no tag, color or place goes into the record
        c.post("/api/teams/incidents/%d/close" % i["id"], headers=H)
        rec = core(c, cid)
        assert rec["state"] == "closed" and rec["closed_by"] == "plugin:teams" and rec["pinned"] and rec["entries"][-1]["what"] == "incident.closed"
        assert c.get("/api/incident-records/%d/export.jsonl" % cid, headers=H).status_code == 200
    finally:
        c.__exit__(None, None, None)


def test_without_the_permission_it_works_as_before_and_says_so(tmp_path):
    c, tm = start(tmp_path, optional=ALL)
    try:
        i = c.post("/api/teams/incidents", json={"name": "Local only"}, headers=H).json()
        assert i["core_incident"] is None
        c.post("/api/teams/log", json={"text": "still logged"}, headers=H)
        assert [x["text"] for x in c.get("/api/teams", headers=H).json()["log"]][-1] == "still logged"
        r = c.get("/api/teams/review", headers=H).json()
        assert r["allowed"] and not r["writing"] and r["not_in_record"][0]["title"] == "Local only"
        assert c.get("/api/incident-records", headers=H).json()["total"] == 0
    finally:
        c.__exit__(None, None, None)


def test_the_incidents_it_had_before_are_moved_into_the_record_once(tmp_path):
    c, tm = start(tmp_path, optional=ALL)
    try:
        old = c.post("/api/teams/incidents", json={"name": "Old flood"}, headers=H).json()
        c.post("/api/teams/log", json={"text": "old line"}, headers=H)
        c.post("/api/teams/incidents/%d/close" % old["id"], headers=H)
        cur = c.post("/api/teams/incidents", json={"name": "Open now"}, headers=H).json()
    finally:
        c.__exit__(None, None, None)
    c, tm = start(tmp_path, optional=WRITE)
    try:
        rows = {r["name"]: r for r in tm._all("SELECT * FROM incidents")}
        assert all(r["core_incident"] and r["core_migrated"] for r in rows.values())
        a, b = core(c, rows["Old flood"]["core_incident"]), core(c, rows["Open now"]["core_incident"])
        assert (a["kind"], a["state"], a["owner_ref"]) == ("teams", "closed", str(old["id"])) and a["started_t"] == round(rows["Old flood"]["started"], 3)
        assert a["ended_t"] == round(rows["Old flood"]["closed"], 3) and a["started_stated"] and a["ended_stated"]
        assert (b["state"], b["kind"]) == ("open", "teams") and b["ended_t"] is None
        mig = [e for e in a["entries"] if e["what"] == "incident.plugin.teams.migrated"][0]
        assert mig["detail"]["log_lines"] == 3 and mig["detail"]["teams_id"] == old["id"]
        assert c.get("/api/teams", headers=H).json()["incident"]["core_incident"] == b["id"]
        n = c.get("/api/incident-records", headers=H).json()["total"]
        assert n == 2 and tm.migrate_core() == 0
        c.post("/api/teams/log", json={"text": "after the move"}, headers=H)
        assert any(e["sealed"] and e["sealed"].get("text") == "after the move" for e in core(c, b["id"])["entries"])
        rv = c.get("/api/teams/review/%d" % a["id"], headers=H).json()                       # the lines it had before are on the page too
        assert [x["text"] for x in rv["before_the_record"]][-1] == "Incident closed"
    finally:
        c.__exit__(None, None, None)
    c, tm = start(tmp_path, optional=WRITE)                                              # a third start: nothing again
    try:
        assert c.get("/api/incident-records", headers=H).json()["total"] == 2
        assert [r["core_incident"] for r in tm._all("SELECT core_incident FROM incidents ORDER BY id")] == [a["id"], b["id"]]
    finally:
        c.__exit__(None, None, None)


def test_the_review_data_header_counts_filters_photos_and_links(tmp_path):
    c, tm = start(tmp_path, optional=WRITE)
    try:
        c.put("/api/teams/settings", json={"listen": {"dm1": {"channels": [0]}}}, headers=H)
        i = c.post("/api/teams/incidents", json={"name": "Review me", "started_t": 1797674400}, headers=H).json()
        cid = i["core_incident"]
        u = c.post("/api/teams/units", json={"name": "Alpha", "kind": "team"}, headers=H).json()
        v = c.post("/api/teams/units", json={"name": "Dana", "kind": "person"}, headers=H).json()
        c.put("/api/teams/units/%d" % u["id"], json={"status": "deployed", "assignment": "North"}, headers=H)
        c.post("/api/teams/units/%d/checkin" % v["id"], json={"note": "ready"}, headers=H)
        c.post("/api/teams/log", json={"text": "Water is at the second step"}, headers=H)
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        up = c.post("/api/attachments", content=png, headers=dict(H, **{"Content-Type": "image/png", "X-Filename": "p.png"})).json()
        assert c.post("/api/incident-records/%d/attachments" % cid, json={"hash": up["hash"], "note": "the step"}, headers=H).status_code == 200
        c.put("/api/incident-records/%d/dates" % cid, json={"started_t": 1797678000}, headers=H)
        c.post("/api/incident-records/%d/close" % cid, json={"ended_t": 1797685200}, headers=H)
        lst = c.get("/api/teams/review", headers=H).json()
        assert lst["incidents"][0]["id"] == cid and lst["incidents"][0]["teams_id"] == i["id"] and lst["incidents"][0]["state"] == "closed"
        r = c.get("/api/teams/review/%d" % cid, headers=H).json()
        h = r["incident"]
        assert (h["started_t"], h["ended_t"], h["state"], h["kind"]) == (1797678000, 1797685200, "closed", "teams")
        assert [(x["field"], x["old"], x["new"]) for x in r["corrections"]] == [("started_t", 1797674400, 1797678000)] and r["corrections"][0]["who"] == "api"
        assert r["counts"]["duration_s"] == 7200 and r["counts"]["people"] == 1 and r["counts"]["files"] == 1 and r["counts"]["first_acknowledgement_s"] is not None
        assert r["files"][0]["hash"] == up["hash"] and c.get("/api/attachments/" + up["hash"], headers=H).status_code == 200      # a viewer reads the photo
        assert r["links"] == {"jsonl": "/api/incident-records/%d/export.jsonl" % cid, "printable": "/api/incident-records/%d/review.html" % cid}
        assert r["map"]["shown"] is False and "no map" in r["map"]["why"]
        assert set(r["filters"]["teams"]) == {"Alpha"} and "Dana" in r["filters"]["people"] and "incident.plugin.teams.checkin" in r["filters"]["types"]
        asc = [e["seq"] for e in r["entries"]]
        assert asc == sorted(asc) and r["entries"][0]["what"] == "incident.opened"
        q = lambda **k: c.get("/api/teams/review/%d" % cid, params=k, headers=H).json()
        assert [e["seq"] for e in q(order="desc")["entries"]] == sorted(asc, reverse=True)
        assert {e["what"] for e in q(types="checkin")["entries"]} == {"incident.plugin.teams.checkin"}
        assert q(types="incident.plugin.teams.checkin")["shown"] == 1 and q(person="Dana")["shown"] >= 1 and q(team="Alpha")["shown"] >= 1
        assert all((e["detail"] or {}).get("team") == "Alpha" for e in q(team="Alpha")["entries"])
        assert q(q="second step")["shown"] == 1 and q(q="no such words")["shown"] == 0
        assert q(radio="dm1")["shown"] == 0 and len(q(limit=2)["entries"]) == 2
        assert c.get("/api/teams/review/99999", headers=H).status_code == 404
    finally:
        c.__exit__(None, None, None)


def test_the_review_needs_the_permission_to_read_incidents(tmp_path):
    c, tm = start(tmp_path, optional=("incidents:write",))
    try:
        assert c.get("/api/teams/review", headers=H).json() == {"allowed": False, "incidents": []}
        assert c.get("/api/teams/review/1", headers=H).status_code == 403
    finally:
        c.__exit__(None, None, None)


def test_an_incident_names_only_the_conversations_chosen_for_it_else_the_teams_channel(tmp_path):
    c, tm = start(tmp_path, optional=WRITE)
    try:
        c.put("/api/teams/settings", json={"listen": {"dm1": {"channels": [1, 2, 3]}}}, headers=H)
        first = c.post("/api/teams/incidents", json={"name": "Default"}, headers=H).json()
        assert [x["channel"] for x in core(c, first["core_incident"])["conversations"]] == [1]            # the team's channel, not all three it listens to
        c.post("/api/teams/incidents/%d/close" % first["id"], headers=H)
        second = c.post("/api/teams/incidents", json={"name": "Chosen", "conversations": [{"radio": "dm1", "channel": 3}, {"radio": "dm1", "channel": 9}]}, headers=H).json()
        assert [x["channel"] for x in core(c, second["core_incident"])["conversations"]] == [3]           # a channel it does not listen to is not named
    finally:
        c.__exit__(None, None, None)


def test_a_plugin_that_may_not_read_messages_still_opens_its_incident_without_conversations(tmp_path):
    no_messages = tuple(x for x in WRITE if not x.startswith("messages:read"))
    c, tm = start(tmp_path, optional=no_messages)
    try:
        c.put("/api/teams/settings", json={"listen": {"dm1": {"channels": [1, 2]}}}, headers=H)
        a = c.post("/api/teams/incidents", json={"name": "No reading", "conversations": [{"radio": "dm1", "channel": 1}]}, headers=H).json()
        assert a["core_incident"] and core(c, a["core_incident"])["conversations"] == []                  # the record refused the conversation: opened without it
    finally:
        c.__exit__(None, None, None)


def test_a_viewer_s_page_view_moves_nothing_and_a_closing_the_record_missed_is_tried_again(tmp_path):
    c, tm = start(tmp_path, optional=ALL)
    try:
        old = c.post("/api/teams/incidents", json={"name": "Before"}, headers=H).json()
        c.post("/api/teams/incidents/%d/close" % old["id"], headers=H)
    finally:
        c.__exit__(None, None, None)
    c, tm = start(tmp_path, optional=WRITE)
    try:
        assert tm._one("SELECT core_incident FROM incidents")["core_incident"]                     # moved once, at the start
        tm._run("UPDATE incidents SET core_incident=NULL, core_migrated=0")                        # as if it had not been
        c.get("/api/teams/review", headers=H)
        assert tm._one("SELECT core_incident FROM incidents")["core_incident"] is None             # looking at the page moved nothing
        assert tm.migrate_core() == 1
        row = tm._one("SELECT id, core_incident FROM incidents")
        cur = c.post("/api/teams/incidents", json={"name": "Now"}, headers=H).json()
        real = tm.ctx.incident_close
        tm.ctx.incident_close = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
        c.post("/api/teams/incidents/%d/close" % cur["id"], headers=H)
        tm.ctx.incident_close = real
        assert core(c, cur["core_incident"])["state"] == "open" and tm._one("SELECT core_closed FROM incidents WHERE id=?", (cur["id"],))["core_closed"] is None
        assert tm.retry_close() == 1 and core(c, cur["core_incident"])["state"] == "closed" and tm.retry_close() == 0
    finally:
        c.__exit__(None, None, None)
