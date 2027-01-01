"""After-action review: what the Teams page shows of an incident from rfblur's incident record (ctx.incidents), with this plugin's own
extra data beside it. Nothing here writes to the record: it reads the incident's timeline (entries that are never changed), its own times and the
corrections made to them, its files, and counts them.

An incident is chosen by its number in the incident record (the same for an emergency report, an incident a person opened and one this plugin
opened). The page's two buttons are links to rfblur's own routes: the record of that incident as JSON Lines, and a printable page (administrators).
"""
import time

class NotFound(Exception):
    pass


PEOPLE_SKIP = ("system", "api", "")
ACKS = ("incident.report_acknowledged", "incident.plugin.teams.checkin")


def _person_of(e):
    d = e.get("detail") or {}
    for k in ("person", "from_name", "who"):
        if d.get(k):
            return str(d[k])
    a = e.get("actor") or ""
    return "" if a.startswith("plugin:") or a == "system" else a


def _text_of(e):
    d, s = e.get("detail") or {}, e.get("sealed")
    words = ""
    if isinstance(s, dict):
        words = " ".join(str(v) for v in s.values() if isinstance(v, (str, int, float)))
    elif isinstance(s, str):
        words = s
    return " ".join([e.get("label") or "", words] + [str(v) for v in d.values() if v not in (None, "")])


class Review:
    def __init__(self, tm):
        self.tm = tm

    def can(self):
        return self.tm.allowed("incidents:read")

    def listing(self):
        """The incidents of the record, newest first, with this plugin's own data for the ones it opened."""
        tm = self.tm
        if not self.can():
            return {"allowed": False, "incidents": []}
        mine = {r["core_incident"]: r for r in tm._all("SELECT id, core_incident, name, number, core_migrated FROM incidents WHERE core_incident IS NOT NULL")}
        out = []
        for r in tm.ctx.incidents(limit=300):
            m = mine.get(r["id"])
            out.append({"id": r["id"], "title": r.get("title") or "", "kind": r.get("kind") or "", "state": r.get("state"), "started": r.get("started"),
                        "ended": r.get("ended"), "started_stated": bool(r.get("started_stated")), "ended_stated": bool(r.get("ended_stated")), "pinned": bool(r.get("pinned")),
                        "messages": r.get("messages", 0), "opened_by": r.get("opened_by") or "", "teams_id": m["id"] if m else None, "number": (m or {}).get("number") or ""})
        left = [r for r in tm._all("SELECT id, name, started, closed FROM incidents WHERE core_incident IS NULL ORDER BY id DESC")]
        return {"allowed": True, "writing": tm.recording(), "incidents": out,
                "not_in_record": [{"teams_id": r["id"], "title": r["name"], "started": r["started"], "ended": r["closed"]} for r in left]}

    def data(self, cid, types="", person="", team="", radio="", q="", order="asc", limit=300, after_seq=None):
        """One incident for review: its header (own start and end, the corrections), counts, photos, and the timeline filtered and ordered."""
        tm = self.tm
        if not self.can():
            raise ValueError("Allow this plugin to read incidents first (its permissions).")
        base = tm.ctx.incidents(id=int(cid))
        if not base:
            raise NotFound("That incident is not in the record.")
        entries, after = [], None
        while len(entries) < 20000:                              # the whole timeline: it is counted and filtered here
            page = tm.ctx.incidents(id=int(cid), timeline=True, limit=1000, after_seq=after)
            entries += page["entries"]
            if not page.get("next_seq") or not page["entries"]:
                break
            after = page["entries"][-1]["seq"]
        people, teams, radios, kinds = set(), set(), set(), set()
        first_ack = None
        for e in entries:
            d = e.get("detail") or {}
            p = _person_of(e)
            if p and p not in PEOPLE_SKIP:
                people.add(p)
            if d.get("team"):
                teams.add(d["team"])
            if d.get("radio"):
                radios.add(d["radio"])
            kinds.add(e["what"])
            if first_ack is None and e["what"] in ACKS:
                first_ack = e
        started, ended = base.get("started"), base.get("ended")
        shown = []
        for e in entries:
            d = e.get("detail") or {}
            if types and not any(e["what"] in (t, "incident." + t, "incident.plugin.teams." + t) or (t.endswith("*") and e["what"].startswith(t[:-1])) for t in types.split(",")):
                continue
            if person and _person_of(e) != person:
                continue
            if team and d.get("team") != team:
                continue
            if radio and d.get("radio") != radio:
                continue
            if q and q.lower() not in _text_of(e).lower():
                continue
            shown.append(e)
        if order == "desc":
            shown.reverse()
        local = tm._one("SELECT id, name, number, period_from, period_to, core_migrated FROM incidents WHERE core_incident=?", (int(cid),))
        legacy = []
        if local and local["core_migrated"]:                     # the log lines this plugin kept before the record existed
            legacy = tm._all("SELECT t, text, who, auto FROM log WHERE incident_id=? ORDER BY t, id", (local["id"],))
        ack_after = (first_ack["t"] - base["opened_t"]) if first_ack and base.get("opened_t") else None
        now = time.time()
        counts = {"messages": base.get("messages", 0), "people": len(people), "entries": len(entries), "files": base.get("files", 0),
                  "first_acknowledgement_s": round(ack_after, 1) if ack_after is not None and ack_after >= 0 else None,
                  "duration_s": round((ended if ended is not None else now) - started, 1) if started is not None and (ended or base.get("state") == "open") else None}
        header = {k: base.get(k) for k in ("id", "title", "kind", "state", "summary", "opened_t", "closed_t", "opened_by", "closed_by", "started_t", "ended_t", "started", "ended",
                                           "started_stated", "ended_stated", "pinned", "owner")}
        return {"incident": header, "corrections": base.get("corrections") or [], "counts": counts, "files": base.get("file_list") or [],
                "entries": shown[:limit] if not after_seq else [e for e in shown if e["seq"] > int(after_seq)][:limit], "shown": len(shown),
                "filters": {"types": sorted(kinds), "people": sorted(people), "teams": sorted(teams), "radios": sorted(radios)},
                "record": base.get("record"), "teams": ({"id": local["id"], "name": local["name"], "number": local["number"], "period_from": local["period_from"],
                                                          "period_to": local["period_to"]} if local else None),
                "before_the_record": legacy,
                "map": {"shown": False, "why": "This page has no map of its own, so the positions are not drawn here: each one is a line in the timeline (type Position, or a check-in with a place)."},
                "words": tm.allowed("messages:read"),
                "links": {"jsonl": "/api/incident-records/%d/export.jsonl" % int(cid), "printable": "/api/incident-records/%d/review.html" % int(cid)}}
