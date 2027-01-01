"""More file formats (interface 3): contacts from a Google Contacts CSV file, and the transmission log as ADIF.

Both are plain functions on bytes and records, so they can be tested without a server; setup() registers them with rfblur's Import and
Export. The importer is handed the file's bytes (never a path) and adds contacts only through ctx.contact_add, with this plugin's own grants.
"""
import csv, io, re, time

from rfblur.plugin_api import callsign as CS

MAX_ROWS = 5000                      # contacts in one file
CELL_MOST = 2000                     # characters kept of one cell
EMAIL = re.compile(r"^[^@\s,;:<>()\[\]\\\"]{1,64}@[A-Za-z0-9][A-Za-z0-9.-]{0,120}\.[A-Za-z]{2,24}$")
PHONE = re.compile(r"^\+?[\d\s().\-/]{5,24}$")


class FormatError(ValueError):
    """Said to the person as it is."""


def _text(data):
    if b"\x00" in data[:4096]:
        raise FormatError("That is not a text file (it holds binary data).")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FormatError("That file is not UTF-8 text. In Google Contacts, export as Google CSV.")


def _split(cell):
    """Google joins several values in one cell with " ::: "."""
    return [x.strip() for x in str(cell or "").split(":::") if x.strip()]


def people_from_csv(data):
    """[{name, phones, emails, notes, dropped}] from a Google Contacts CSV; FormatError in plain words for a file that is not one."""
    text = _text(data)
    try:
        rows = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        head = [h.strip() for h in (rows.fieldnames or [])]
    except csv.Error as e:
        raise FormatError("That is not a CSV file: %s." % str(e)[:80])
    if len(head) < 2 or not any(h in head for h in ("Name", "First Name", "Given Name", "Organization Name", "Organization 1 - Name")):
        raise FormatError("That does not look like a Google Contacts CSV file (no Name or First Name column). In Google Contacts, choose Export, then Google CSV.")
    phone_cols = [h for h in head if re.match(r"^Phone \d+ - Value$", h)]
    mail_cols = [h for h in head if re.match(r"^E-mail \d+ - Value$", h)]
    out = []
    try:
        for n, r in enumerate(rows):
            if n >= MAX_ROWS:
                raise FormatError("That file has more than %d contacts. Split it and import the parts." % MAX_ROWS)
            g = lambda k: " ".join(str(r.get(k) or "").split())[:CELL_MOST]
            name = g("Name") or " ".join(x for x in (g("First Name") or g("Given Name"), g("Middle Name") or g("Additional Name"), g("Last Name") or g("Family Name")) if x) or g("Organization Name") or g("Organization 1 - Name")
            if not name:
                continue
            phones, emails, dropped = [], [], 0
            for c in phone_cols:
                for v in _split(r.get(c)):
                    if PHONE.match(v) and sum(ch.isdigit() for ch in v) >= 5:
                        phones.append(v) if v not in phones else None
                    else:
                        dropped += 1
            for c in mail_cols:
                for v in _split(r.get(c)):
                    if EMAIL.match(v):
                        emails.append(v) if v not in emails else None
                    else:
                        dropped += 1
            out.append({"name": name[:60], "phones": phones[:12], "emails": emails[:12], "notes": str(r.get("Notes") or "").strip()[:CELL_MOST], "dropped": dropped})
    except csv.Error as e:
        raise FormatError("That is not a CSV file: %s." % str(e)[:80])
    if not out:
        raise FormatError("That file has no contacts with a name.")
    return out


def adif_from(records):
    """An ADIF file (as text) of transmission-log records: one record for each transmission, with the station's call sign, UTC date and time, mode DATA and the words as the comment."""
    def field(name, value):
        value = str(value)
        return "<%s:%d>%s" % (name, len(value), value)
    clean = lambda s, n: re.sub(r"[^\x20-\x7e]", "?", " ".join(str(s or "").split()))[:n]
    lines = ["rfblur transmission log", field("ADIF_VER", "3.1.4"), field("PROGRAMID", "rfblur"), "<EOH>", ""]
    for r in records:
        call = str(r.get("call") or "").strip().upper()
        t = r.get("t")
        if r.get("kind") == "note" or not CS.usable(call) or not isinstance(t, (int, float)) or isinstance(t, bool):
            continue                                   # a note in the log (a waived warning), no call sign or no time: not a record
        g = time.gmtime(t)
        words = clean(r.get("text") or r.get("kind"), 200)
        parts = [field("STATION_CALLSIGN", call), field("QSO_DATE", time.strftime("%Y%m%d", g)), field("TIME_ON", time.strftime("%H%M%S", g)), field("MODE", "DATA")]
        if words:
            parts.append(field("COMMENT", words))
        lines.append(" ".join(parts) + " <EOR>")
    return "\r\n".join(lines) + "\r\n"


def setup(ctx):
    def read(data):
        return people_from_csv(data)

    def have():
        return {c["name"].strip().lower() for c in ctx.contacts()}

    def preview(data, name):
        people, known = read(data), have()
        fresh = [p for p in people if p["name"].lower() not in known]
        notes = []
        if len(fresh) < len(people):
            notes.append("%d already a contact: left alone." % (len(people) - len(fresh)))
        if any(p["dropped"] for p in people):
            notes.append("Some phone numbers or email addresses did not look valid and will be left out.")
        return {"count": len(fresh), "sample": [p["name"] for p in fresh[:5]], "notes": notes}

    def run(data, name, job):
        people, known, added = read(data), have(), 0
        for i, p in enumerate(people):
            if job.cancelled:
                return {"summary": "Added %d contacts before it stopped." % added, "stopped": True}
            if p["name"].lower() not in known:
                details = {k: p[k] for k in ("phones", "emails") if p[k]}
                if p["notes"]:
                    details["notes"] = p["notes"]
                ctx.contact_add(p["name"], **details)
                known.add(p["name"].lower())
                added += 1
            job.progress(done=i + 1, total=len(people), status=p["name"][:60])
        return {"summary": "Added %d contacts; %d were already there." % (added, len(people) - added)}

    def export(records, options, job):
        if not records:
            raise FormatError("There is nothing in the transmission log to write.")
        return {"name": "transmissions.adi", "mime": "text/plain", "data": adif_from(records)}

    ctx.importer("google_contacts", run, preview=preview)
    ctx.exporter("adif", export)
