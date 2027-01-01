"""The second folder as a backup place: an encrypted backup goes in, is listed, comes back and opens; a plain file is refused."""
import os

from fastapi.testclient import TestClient
from rfblur.api.app import create_app
from rfblur.config import Config
from rfblur.core import archive_crypto as AC

H = {"Authorization": "Bearer tok"}
PHRASE = "a long passphrase here"


def test_scheduled_backup_to_the_place_lists_fetches_and_opens(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        assert c.put("/api/plugins/v2/backup-folder-demo", json={"enabled": True, "optional": []}, headers=H).json()["enabled"]
        assert [p["ref"] for p in c.get("/api/backup-places", headers=H).json()["places"]] == ["backup-folder-demo/folder"]
        assert c.put("/api/backup-schedule", json={"target": "place", "place": "backup-folder-demo/folder", "encrypt": False}, headers=H).status_code == 400
        c.put("/api/backup-schedule", json={"target": "place", "place": "backup-folder-demo/folder", "passphrase": PHRASE, "keep": 1}, headers=H)
        s = c.post("/api/backup-schedule/run", headers=H).json()
        assert s["ok"] and s["encrypted"], s
        shelf = tmp_path / "plugin-data" / "backup-folder-demo" / "shelf"
        kept = os.listdir(shelf)
        assert len(kept) == 1 and AC.file_is_encrypted(str(shelf / kept[0]))                      # what the plugin holds is the encrypted file
        files = c.get("/api/backup-places/files", params={"place": "backup-folder-demo/folder"}, headers=H).json()["files"]
        assert [f["name"] for f in files] == kept
        assert c.post("/api/backup-places/fetch", json={"place": "backup-folder-demo/folder", "name": kept[0]}, headers=H).status_code == 200
        o = c.post("/api/backup-fetched/open", json={"name": kept[0], "passphrase": PHRASE}, headers=H)
        assert o.status_code == 200, o.text
        assert os.path.getsize(o.json()["path"]) > 1000
