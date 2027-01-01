"""tools/release.py: a plugin file made by another machine's run is reused only when it holds exactly what was staged now."""
import importlib.util, json, os, zipfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _release():
    spec = importlib.util.spec_from_file_location("cbp_tools_release", os.path.join(HERE, "tools", "release.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _cbp(path, files):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("SIGNATURES", json.dumps({"files": files, "signatures": []}))
    return str(path)


def test_an_older_file_from_another_machine_is_not_reused(tmp_path):
    R = _release()
    now = {"rfblur-plugin.json": "a" * 64, "server/__init__.py": "b" * 64}
    older = _cbp(tmp_path / "old.cbp", dict(now, **{"server/__init__.py": "c" * 64}))      # same name and version, older code
    same = _cbp(tmp_path / "same.cbp", now)
    (tmp_path / "broken.cbp").write_bytes(b"not a zip")
    assert R.reusable([older], now) is None and R.reusable([str(tmp_path / "broken.cbp")], now) is None
    assert R.reusable([older, same], now) == same


def _fake_python(tmp_path, body):
    path = tmp_path / "python"
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)
    return str(path)


def test_release_stops_when_it_cannot_tell_what_rfblur_brings(tmp_path, monkeypatch):
    import pytest
    R = _release()
    monkeypatch.setattr(R, "python_of", lambda rfblur: _fake_python(tmp_path, "echo '[]'"))           # no distribution found: nothing brought
    with pytest.raises(SystemExit, match="no installed distribution"):
        R.core_packages("/nowhere")
    monkeypatch.setattr(R, "python_of", lambda rfblur: _fake_python(tmp_path, "echo boom >&2; exit 1"))
    with pytest.raises(SystemExit, match="boom"):
        R.core_packages("/nowhere")
    monkeypatch.setattr(R, "python_of", lambda rfblur: _fake_python(tmp_path, "echo '[\"numpy\", \"fastapi\"]'"))
    assert R.core_packages("/nowhere") == {"numpy", "fastapi"}


# ---- Loom (and any plugin requirement that is a direct wheel URL) from a local wheel folder, before its release exists
import hashlib


def _wheel(folder, name, version, meta_name=None, meta_version=None):
    path = folder / ("%s-%s-py3-none-any.whl" % (name, version))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("%s-%s.dist-info/METADATA" % (name, version), "Metadata-Version: 2.1\nName: %s\nVersion: %s\n" % (meta_name or name.replace("_", "-"), meta_version or version))
    return path


URL = "cb-loom @ https://github.com/counterbind/cb-loom/releases/download/v0.99.4/cb_loom-0.99.4-py3-none-any.whl"


def test_without_a_wheel_folder_requirements_are_unchanged():
    R = _release()
    assert R.local_wheels([URL, "numpy>=1"], None) == ([URL, "numpy>=1"], {})


def test_a_direct_url_is_taken_from_the_wheel_folder_and_its_sha256_recorded(tmp_path):
    R = _release()
    w = _wheel(tmp_path, "cb_loom", "0.99.4")
    reqs, used = R.local_wheels([URL, "numpy>=1"], str(tmp_path))
    assert reqs == ["cb-loom @ " + w.as_uri(), "numpy>=1"]
    assert used == {"cb-loom": {"file": w.name, "sha256": hashlib.sha256(w.read_bytes()).hexdigest(), "source": "local"}}


def test_a_missing_wheel_is_a_hard_error_never_a_fallback_to_the_url(tmp_path):
    import pytest
    R = _release()
    with pytest.raises(SystemExit, match="cb_loom-0.99.4-py3-none-any.whl"):
        R.local_wheels([URL], str(tmp_path))
    with pytest.raises(SystemExit, match="not a folder"):
        R.local_wheels([URL], str(tmp_path / "nope"))


def test_a_wheel_that_is_not_what_its_name_says_is_a_hard_error(tmp_path):
    import pytest
    R = _release()
    _wheel(tmp_path, "cb_loom", "0.99.4", meta_version="0.99.3")
    with pytest.raises(SystemExit, match="0.99.3"):
        R.local_wheels([URL], str(tmp_path))
    _wheel(tmp_path, "cb_loom", "0.99.4", meta_name="other-thing")
    with pytest.raises(SystemExit, match="other-thing"):
        R.local_wheels([URL], str(tmp_path))


def test_a_pinned_sha256_in_the_url_must_match_the_local_wheel(tmp_path):
    import pytest
    R = _release()
    w = _wheel(tmp_path, "cb_loom", "0.99.4")
    good = hashlib.sha256(w.read_bytes()).hexdigest()
    reqs, used = R.local_wheels([URL + "#sha256=" + good], str(tmp_path))
    assert used["cb-loom"]["sha256"] == good
    with pytest.raises(SystemExit, match="sha256"):
        R.local_wheels([URL + "#sha256=" + "0" * 64], str(tmp_path))


def test_the_option_and_the_environment_name_the_folder(monkeypatch):
    R = _release()
    monkeypatch.delenv("RFBLUR_WHEEL_DIR", raising=False)
    assert R.wheel_dir_from(None) is None
    monkeypatch.setenv("RFBLUR_WHEEL_DIR", "/x")
    assert R.wheel_dir_from(None) == "/x" and R.wheel_dir_from("/y") == "/y"


def test_loom_pins_agree_in_url_and_file_name_and_voice_needs_the_core_version():
    lines = [l for l in open(os.path.join(HERE, "radio-reticulum", "requirements.txt")) if l.startswith("cb-loom")]
    assert len(lines) == 3
    for l in lines:
        url = l.split("@", 1)[1].strip()
        assert "/download/v0.99.4/" in url and url.endswith("-0.99.4-py3-none-any.whl")
