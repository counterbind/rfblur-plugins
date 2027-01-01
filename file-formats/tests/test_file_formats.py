"""More file formats: the two formats as plain functions, with hostile files, and through rfblur's own Import and Export."""
import time

import pytest
from conftest import plugin_module

F = plugin_module("file-formats", "__init__")

GOOD = ("Name,Given Name,Family Name,Notes,E-mail 1 - Value,Phone 1 - Value,Phone 2 - Value\n"
        "Ann Example,Ann,Example,Met at the fair,ann@example.org,+1 802 555 0100 ::: 802-555-0101,not a number\n"
        "Bo Example,Bo,Example,,,(802) 555 0102,\n"
        ",,,,,,\n").encode()


def test_google_contacts_are_read():
    p = F.people_from_csv(GOOD)
    assert [x["name"] for x in p] == ["Ann Example", "Bo Example"]
    assert p[0]["phones"] == ["+1 802 555 0100", "802-555-0101"] and p[0]["emails"] == ["ann@example.org"] and p[0]["notes"] == "Met at the fair" and p[0]["dropped"] == 1
    assert p[1]["phones"] == ["(802) 555 0102"]


def test_the_newer_google_columns_are_read():
    p = F.people_from_csv(b"First Name,Middle Name,Last Name,Organization Name,E-mail 1 - Value\nCy,Q,Example,,cy@example.org\n,,,The Co-op,\n")
    assert [x["name"] for x in p] == ["Cy Q Example", "The Co-op"]


@pytest.mark.parametrize("data,why", [
    (b"", "does not look like"),                                           # empty
    (b"\x00\x01\x02\x03" * 100, "binary"),                                  # not text
    (b"\xff\xfe\xfa not utf-8 \xff", "UTF-8"),
    (b"just,some,columns\n1,2,3\n", "does not look like a Google"),         # wrong kind of CSV
    (b"Name,Phone 1 - Value\n,\n", "no contacts"),
    (b"PK\x03\x04" + b"0" * 50, "does not look like"),                      # an archive that got this far (rfblur refuses those before the plugin sees them)
])
def test_files_that_are_not_google_contacts_are_refused_in_plain_words(data, why):
    with pytest.raises(F.FormatError, match=why):
        F.people_from_csv(data)


def test_a_huge_cell_a_huge_file_and_odd_content_are_bounded(monkeypatch):
    p = F.people_from_csv(b"Name,Notes\n" + b"Zed," + b'"' + b"x" * 30000 + b'"\n')
    assert len(p[0]["notes"]) == F.CELL_MOST                                  # kept to a size, not refused
    with pytest.raises(F.FormatError, match="field larger"):                  # a cell the csv reader will not take: refused in words
        F.people_from_csv(b"Name,Notes\n" + b"Zed," + b'"' + b"x" * 500000 + b'"\n')
    monkeypatch.setattr(F, "MAX_ROWS", 3)
    with pytest.raises(F.FormatError, match="more than 3 contacts"):
        F.people_from_csv(b"Name,Notes\n" + b"A,\nB,\nC,\nD,\n")
    q = F.people_from_csv(b'Name,E-mail 1 - Value\n"=HYPERLINK(""http://x"")",not-an-email\n')   # a formula is only a name here: no spreadsheet reads it
    assert q[0]["emails"] == [] and q[0]["dropped"] == 1
    with pytest.raises(F.FormatError):
        F.people_from_csv(b'Name,Notes\n"unterminated,' + b"x" * 100)


def test_the_log_is_written_as_adif():
    import calendar
    t = calendar.timegm(time.strptime("2026-12-19 14:05:09", "%Y-%m-%d %H:%M:%S"))
    out = F.adif_from([{"call": "w1aw", "t": t, "kind": "message", "text": "Hello\nthere é"}, {"call": "bad call!", "t": t, "text": "dropped"}, {"call": "W1AW", "t": None, "text": "no time"}])
    assert out.startswith("rfblur transmission log\r\n<ADIF_VER:5>3.1.4\r\n<PROGRAMID:11>rfblur\r\n<EOH>\r\n")
    assert "<STATION_CALLSIGN:4>W1AW <QSO_DATE:8>20261219 <TIME_ON:6>140509 <MODE:4>DATA <COMMENT:13>Hello there ? <EOR>" in out
    assert out.count("<EOR>") == 1                                             # the two that cannot be records are left out


def test_through_rfblur_import_and_export(tmp_path):
    from fastapi.testclient import TestClient
    from rfblur.api.app import create_app
    from rfblur.config import Config
    H = {"Authorization": "Bearer tok"}
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        assert c.put("/api/plugins/v2/file-formats", json={"enabled": True, "optional": []}, headers=H).status_code == 200
        deadline = time.time() + 20
        while time.time() < deadline and not any(f["plugin"] == "file-formats" for f in c.get("/api/formats", headers=H).json()["formats"]):
            time.sleep(0.1)
        fmts = {f["fid"]: f for f in c.get("/api/formats", headers=H).json()["formats"] if f["plugin"] == "file-formats"}
        assert set(fmts) == {"file-formats:google_contacts:import", "file-formats:adif:export"} and fmts["file-formats:adif:export"]["plugin_name"] == "More file formats"
        fid = "file-formats:google_contacts:import"
        up = lambda data, path="", name="c.csv", mime="text/csv", **q: c.post("/api/formats/import/%s%s?name=%s%s" % (fid, path, name, "".join("&%s=%s" % kv for kv in q.items())), content=data, headers=dict(H, **{"Content-Type": mime}))
        # the importers offered for a CSV: rfblur's own, and this one
        assert {"core:contacts-csv:import", fid} <= {x["fid"] for x in c.get("/api/formats/importers?name=c.csv", headers=H).json()["importers"]}
        # hostile files
        assert up(b"x" * (5 * 1024 * 1024)).status_code == 413                  # over this importer's 4 MB
        assert up(b"PK\x03\x04" + b"0" * 64).status_code == 415                  # an archive
        assert up(GOOD, name="c.zip", mime="application/zip").status_code == 415
        assert up(b"\xff\xfe\xfa", path="/preview").status_code == 400
        assert up(b"a,b\n1,2\n", path="/preview").status_code == 400 and "does not look like" in up(b"a,b\n1,2\n", path="/preview").json()["detail"]
        assert up(GOOD).status_code == 409                                       # not without the preview
        before = len(c.get("/api/people", headers=H).json())
        pv = up(GOOD, path="/preview").json()
        assert pv["count"] == 2 and pv["sample"] == ["Ann Example", "Bo Example"] and any("did not look valid" in n for n in pv["notes"])
        j = up(GOOD, digest=pv["digest"]).json()
        for _ in range(100):
            now = next(x for x in c.get("/api/jobs", headers=H).json()["jobs"] if x["id"] == j["id"])
            if now["state"] not in ("running", "waiting"):
                break
            time.sleep(0.1)
        assert now["state"] == "done" and now["result"]["text"] == "Added 2 contacts; 0 were already there."
        people = {p["name"]: p for p in c.get("/api/people", headers=H).json()}
        assert len(people) == before + 2 and people["Ann Example"]["emails"] == ["ann@example.org"]
        assert len(people["Ann Example"]["phones"]) == 2
        again = up(GOOD, path="/preview").json()                                 # the second time they are known
        assert again["count"] == 0 and any("already a contact" in n for n in again["notes"])
        # the export: the transmission log of a radio with station identification on
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "ff1", "options": {"period": 3600}}, headers=H).json()["id"]
        for _ in range(100):
            if any(r["id"] == rid and r["status"]["state"] == "connected" and r["channels"] for r in c.get("/api/radios", headers=H).json()):
                break
            time.sleep(0.1)
        ex = lambda: c.post("/api/formats/export/file-formats:adif:export", json={"params": {"radio": rid}}, headers=H)
        assert ex().json()["state"] == "failed" and "nothing in the transmission log" in ex().json()["result"]["text"]     # nothing sent yet: said so
        assert c.put("/api/radios/%s/station-id" % rid, json={"call": "W1AW", "on": True, "how": "each"}, headers=H).status_code == 200
        assert c.post("/api/radios/%s/messages" % rid, json={"text": "net starts at 7", "channel": 0}, headers=H).status_code == 200
        r = ex().json()
        assert r["state"] == "done" and r["result"]["link"] == "/api/formats/files/" + r["id"]
        f = c.get(r["result"]["link"], headers=H)
        assert f.status_code == 200 and "attachment" in f.headers["content-disposition"] and f.headers["content-disposition"].endswith('transmissions.adi"')
        assert "<STATION_CALLSIGN:4>W1AW" in f.text and "net starts at 7" in f.text and f.text.count("<EOR>") == 1 and "<EOH>" in f.text
        assert c.post("/api/formats/export/file-formats:adif:export", json={"params": {}}, headers=H).status_code == 400          # no radio chosen
