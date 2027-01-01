#!/usr/bin/env python3
"""Build the plugins for release: signed plugin files (.cbp), for one machine type, and the Super pack.

    python3 tools/release.py --key KEYFILE [--machine x86_64|arm64] [--out dist] [--rfblur ../rfblur] [--wheel-dir DIR] [ids...]

For each plugin (all of them when no ids are given):
  1. its page part is built (node tools/build-pages.mjs <id>), when it has one;
  2. a copy is staged with only what ships: no tests, page sources, caches or old vendored folders;
  3. its Python dependencies (requirements.txt) are put in its site/ folder for that machine type: binary wheels for
     that platform, pure-Python wheels built here for what exists only as source; packages rfblur itself brings (with
     the extras its image is built with: bluetooth, pictures, timezone, maps) are left out, so the one interpreter
     that runs official plugins holds one copy of each;
  4. the folder is signed with the project key (rfblur.plugin_host.package.sign_folder) and packed as
     <id>-<version>-<machine>.cbp (machine "any" when it vendors nothing built for one machine).
Then dist/<machine>/rfblur-super-pack-<date>-<machine>.tar holds every plugin that is not part of Lite, with a
list (super-pack.json: id, version, sha256 of each file). The Lite plugins (manifest "lite": true) ship in rfblur's
own image.

--wheel-dir DIR (or RFBLUR_WHEEL_DIR) takes the direct-wheel requirements (Loom: cb-loom, cb-loom-voice, cb-loom-library)
from a local folder, by the file name in their URL, until the public releases exist. The wheel's own name and version are
checked, a sha256 given in the URL must match, and a wheel that is missing is an error (never a download instead). The
sha256 of every direct wheel, local or from its URL, is listed per plugin ("wheels") in super-pack.json. Without the
option nothing changes.

The key never leaves its file and is never printed. Nothing is uploaded: publishing a release is a separate step,
done by hand when a release is decided.
"""
import argparse, glob, hashlib, json, os, re, shutil, subprocess, sys, tarfile, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEAVE_OUT = ("tests", "page-src", "__pycache__", "site", "wheels", "node_modules", "build", "dist")
# wheel tags accepted for each machine type: glibc 2.17 up to 2.36 (rfblur's image is Debian 13, glibc 2.41)
PLATFORMS = {m: ["manylinux2014_%s" % a] + ["manylinux_2_%d_%s" % (v, a) for v in (24, 26, 27, 28, 31, 34, 35, 36)] + ["linux_%s" % a]
             for m, a in (("x86_64", "x86_64"), ("arm64", "aarch64"))}
PY = "3.13"


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def core_packages(rfblur, extras=("bluetooth", "pictures", "timezone", "maps")):
    """Distribution names rfblur's image itself brings: its dependencies with the extras the image is built with, and
    theirs (extras followed, markers honoured). Plugins leave these out, so the interpreter holds one copy of each."""
    run = subprocess.run([python_of(rfblur), "-c", """
import importlib.metadata as md, json, re, sys
from pip._vendor.packaging.requirements import Requirement
seen, todo = set(), [("rfblur", tuple(sys.argv[1].split(",")))]
while todo:
    name, extras = todo.pop()
    try:
        d = md.distribution(name)
    except md.PackageNotFoundError:
        continue
    key = re.sub(r"[-_.]+", "-", d.metadata["Name"]).lower()
    if (key, extras) in seen:
        continue
    seen.add((key, extras))
    for r in d.requires or []:
        req = Requirement(r)
        if req.marker and not any(req.marker.evaluate({"extra": e}) for e in (extras or ("",))):
            continue
        todo.append((req.name, tuple(sorted(req.extras))))
print(json.dumps(sorted({k for k, _e in seen} - {"rfblur"})))
""", ",".join(extras)], capture_output=True, text=True)
    if run.returncode != 0:
        sys.exit("release: could not ask %s about rfblur's own packages:\n%s" % (python_of(rfblur), run.stderr.strip()[-800:]))
    found = set(json.loads(run.stdout))
    if not found:
        sys.exit("release: %s has no installed distribution of the product, or it brings no packages. "
                 "Install it there (pip install -e '%s[bluetooth,pictures,timezone,maps]'), or give --rfblur a folder with a .venv that has it. "
                 "Without that every plugin would vendor what rfblur already brings." % (python_of(rfblur), rfblur))
    return found


def python_of(rfblur):
    """The Python rfblur is installed in: its development copy's .venv, else this one (a release build)."""
    venv = os.path.join(rfblur, ".venv", "bin", "python")
    return venv if os.path.isfile(venv) else sys.executable


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def requirements(folder):
    path = os.path.join(folder, "requirements.txt")
    if not os.path.isfile(path):
        return []
    return [line.strip() for line in open(path) if line.strip() and not line.strip().startswith("#")]


DIRECT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*@\s*(\S+?)\s*$")


def wheel_dir_from(option):
    """The local wheel folder: the --wheel-dir option, else RFBLUR_WHEEL_DIR, else None (nothing changes)."""
    return option or os.environ.get("RFBLUR_WHEEL_DIR") or None


def local_wheels(reqs, wheel_dir):
    """With a wheel folder, each direct-wheel requirement ("name @ https://.../file.whl") is taken from that folder by the
    file name in its URL, as a file:// reference. Returns (the requirements, {name: {file, sha256, source}}).
    Never a fallback: a missing wheel, a wheel whose own metadata names another project or version, or a sha256 given
    in the URL (#sha256=...) that the file does not have stops the release. Without a folder, nothing changes."""
    import zipfile
    if not wheel_dir:
        return list(reqs), {}
    if not os.path.isdir(wheel_dir):
        raise SystemExit("release: the wheel folder %s is not a folder" % wheel_dir)
    out, used = [], {}
    for req in reqs:
        m = DIRECT.match(req)
        if not m or not m.group(2).split("#")[0].endswith(".whl"):
            out.append(req)
            continue
        name, url = m.group(1), m.group(2)
        base, _hash, frag = url.partition("#")
        fname = os.path.basename(base)
        path = os.path.join(wheel_dir, fname)
        if not os.path.isfile(path):
            raise SystemExit("release: %s needs %s, which is not in the wheel folder %s (no download is tried instead)" % (name, fname, wheel_dir))
        with zipfile.ZipFile(path) as z:
            meta = next((n for n in z.namelist() if n.endswith(".dist-info/METADATA")), None)
            head = z.read(meta).decode("utf-8", "replace").split("\n\n", 1)[0] if meta else ""
        got = {k: v.strip() for k, _s, v in (l.partition(":") for l in head.splitlines())}
        want_version = fname.split("-")[1] if fname.count("-") >= 2 else ""
        if norm(got.get("Name", "")) != norm(name):
            raise SystemExit("release: %s says it is %s, not %s" % (fname, got.get("Name", "nothing"), name))
        if got.get("Version") != want_version:
            raise SystemExit("release: %s says its version is %s, not %s" % (fname, got.get("Version"), want_version))
        digest = sha256(path)
        pinned = re.search(r"sha256=([0-9a-fA-F]{64})", frag)
        if pinned and pinned.group(1).lower() != digest:
            raise SystemExit("release: %s has sha256 %s, but the requirement pins %s" % (fname, digest, pinned.group(1).lower()))
        out.append("%s @ %s" % (name, "file://" + os.path.abspath(path)))
        used[norm(name)] = {"file": fname, "sha256": digest, "source": "local"}
    return out, used


def url_wheels(reqs, wheels):
    """The same record for direct-wheel requirements fetched from their URL: the sha256 of the wheel that was downloaded."""
    used = {}
    for req in reqs:
        m = DIRECT.match(req)
        if m and m.group(2).split("#")[0].endswith(".whl"):
            f = os.path.join(wheels, os.path.basename(m.group(2).split("#")[0]))
            if os.path.isfile(f):
                used[norm(m.group(1))] = {"file": os.path.basename(f), "sha256": sha256(f), "source": "url"}
    return used


def vendor(reqs, site, machine, core, work, pip):
    """Install reqs into site/ for the machine type; returns whether anything machine-specific was installed."""
    wheels = os.path.join(work, "wheels")
    os.makedirs(wheels, exist_ok=True)
    plat = [x for p in PLATFORMS[machine] for x in ("--platform", p)]
    done = set()

    def fetch(req, depth=0):
        """A binary wheel for the platform; else (only a source form exists) a pure-Python wheel built here, and the
        same for each of its own requirements."""
        key = norm(re.split(r"[ @;<>=!~\[(]", req, maxsplit=1)[0])
        if key in done or depth > 8:
            return
        done.add(key)
        got = subprocess.run(pip + ["download", "-q", "-d", wheels, "--only-binary=:all:"] + plat + ["--python-version", PY,
                                    "--implementation", "cp", req], capture_output=True, text=True)
        if got.returncode == 0:
            return
        subprocess.run(pip + ["wheel", "-q", "--no-deps", "-w", wheels, req], check=True, capture_output=True, text=True)
        built = [w for w in os.listdir(wheels) if norm(w.split("-")[0]) == key]
        if not built:
            raise SystemExit("Could not build %s" % req)
        deps = subprocess.run([sys.executable, "-c", "import zipfile,sys;z=zipfile.ZipFile(sys.argv[1]);m=[n for n in z.namelist() if n.endswith('METADATA')][0];"
                               "print('\\n'.join(l[15:] for l in z.read(m).decode().splitlines() if l.startswith('Requires-Dist: ') and 'extra ==' not in l))",
                               os.path.join(wheels, built[0])], capture_output=True, text=True, check=True).stdout.split("\n")
        for d in [d.strip() for d in deps if d.strip()]:
            fetch(d, depth + 1)

    for req in reqs:
        fetch(req)
    os.makedirs(site, exist_ok=True)
    subprocess.run(pip + ["install", "-q", "--no-compile", "--no-index", "--find-links", wheels, "--target", site, "--only-binary=:all:"] + plat + [
                          "--python-version", PY, "--implementation", "cp"]
                   + [r.split("@", 1)[0].strip() if " @ " in r else r for r in reqs], check=True, capture_output=True, text=True)    # a direct reference: its wheel is here
    # what rfblur brings itself goes again
    for info in glob.glob(os.path.join(site, "*.dist-info")):
        name = norm(os.path.basename(info)[:-len(".dist-info")].rsplit("-", 1)[0])       # name-version.dist-info
        if name not in core:
            continue
        rec = os.path.join(info, "RECORD")
        tops = set()
        for line in open(rec) if os.path.isfile(rec) else []:
            first = line.split(",")[0].split("/")[0]
            if first and not first.endswith(".dist-info") and first != "..":
                tops.add(first)
        for t in tops | {os.path.basename(info)}:
            p = os.path.join(site, t)
            if os.path.isdir(p):
                shutil.rmtree(p)
            elif os.path.isfile(p):
                os.remove(p)
    shutil.rmtree(os.path.join(site, "bin"), ignore_errors=True)
    return any(f.endswith(".so") for _r, _d, fs in os.walk(site) for f in fs)


def packed_files(path):
    """The file list (name: SHA-256) a plugin file was signed over, or None when it cannot be read."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            return json.loads(z.read("SIGNATURES").decode())["files"]
    except Exception:
        return None


def reusable(files, staged):
    """Of plugin files another machine's run made, the one signed over exactly the files staged now (None if none is)."""
    return next((f for f in files if packed_files(f) == staged), None)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", required=True, help="the project's signing key (PEM); never printed")
    ap.add_argument("--machine", default="x86_64", choices=sorted(PLATFORMS))
    ap.add_argument("--out", default=os.path.join(ROOT, "dist"))
    ap.add_argument("--rfblur", default=os.path.join(os.path.dirname(ROOT), "rfblur"))
    ap.add_argument("--wheel-dir", default=None, help="take direct-wheel requirements (Loom) from this folder by file name, before their "
                    "release exists; env RFBLUR_WHEEL_DIR. A missing or mismatching wheel stops the release; without it, URLs are used")
    ap.add_argument("ids", nargs="*")
    a = ap.parse_args()
    sys.path.insert(0, a.rfblur)
    from rfblur.plugin_host import package as P, manifest as M
    key = open(a.key, "rb").read()
    core = core_packages(a.rfblur)
    pip = [python_of(a.rfblur), "-m", "pip", "--disable-pip-version-check"]
    out = os.path.join(a.out, a.machine)
    os.makedirs(out, exist_ok=True)
    plugins = sorted(os.path.dirname(p) for p in glob.glob(os.path.join(ROOT, "*", "rfblur-plugin.json")))
    if a.ids:
        plugins = [p for p in plugins if os.path.basename(p) in a.ids]
    made = []
    for folder in plugins:
        m = M.check(json.load(open(os.path.join(folder, "rfblur-plugin.json"))))
        if os.path.isdir(os.path.join(folder, "page-src")):
            subprocess.run(["node", os.path.join(ROOT, "tools", "build-pages.mjs"), m["id"]], cwd=ROOT, check=True, capture_output=True)
        with tempfile.TemporaryDirectory(prefix="cbp-") as work:
            stage = os.path.join(work, m["id"], m["version"])
            shutil.copytree(folder, stage, ignore=lambda d, names: [n for n in names if n in LEAVE_OUT or n.endswith(".pyc")])
            reqs, direct = local_wheels(requirements(folder), wheel_dir_from(a.wheel_dir))
            native = vendor(reqs, os.path.join(stage, "site"), a.machine, core, work, pip) if reqs else False
            barred = {norm(c["id"]) for c in m.get("components", [])}            # parts we may not ship never go into a plugin file
            for info in glob.glob(os.path.join(stage, "site", "*.dist-info")):
                if norm(os.path.basename(info)[:-len(".dist-info")].rsplit("-", 1)[0]) in barred:
                    raise SystemExit("%s: %s may not be shipped (it is a Get it component); something pulled it in." % (m["id"], os.path.basename(info)))
            direct = direct or url_wheels(reqs, os.path.join(work, "wheels"))
            machine = a.machine if native else "any"
            if native and m.get("machine", "any") == "any":
                man = dict(json.load(open(os.path.join(stage, "rfblur-plugin.json"))), machine=a.machine)
                with open(os.path.join(stage, "rfblur-plugin.json"), "w") as fh:
                    json.dump(man, fh, indent=2, ensure_ascii=False)
            name = "%s-%s-%s.cbp" % (m["id"], m["version"], machine)
            # a plugin for every machine type is the same file in each machine's list: when another machine's run made
            # it already, that very file is taken (a release holds one file of that name, checked by its SHA-256). Only
            # when it holds exactly what was staged now: a file made earlier from older sources is never shipped again
            other = [f for f in glob.glob(os.path.join(a.out, "*", name)) if os.path.dirname(f) != out] if machine == "any" else []
            same = reusable(other, P.file_hashes(stage))
            if other and not same:
                log("%s: the copy in %s was made from other sources; this one is new, so make that machine's again" % (name, os.path.dirname(other[0])))
            if same:
                shutil.copyfile(same, os.path.join(out, name))
            else:
                P.sign_folder(stage, key)
                P.pack(stage, os.path.join(out, name))
            made.append({"id": m["id"], "version": m["version"], "machine": machine, "lite": bool(m.get("lite")), "file": name, "sha256": sha256(os.path.join(out, name)),
                         "bytes": os.path.getsize(os.path.join(out, name)), "wheels": direct,
                         # what rfblur shows before installing it: what it is and what it may do
                         "name": m["name"], "about": m.get("about", ""), "kind": m["kind"], "requires": m["requires"],
                         "optional": [o["scope"] for o in m.get("optional", [])], "depends": m.get("depends", [])})
            log("%-24s %-8s %7.1f MB%s" % (m["id"], machine, made[-1]["bytes"] / 1e6, " (Lite)" if m.get("lite") else ""))
    # a run for some plugins only keeps the others already made, and drops the files these replace
    listed = os.path.join(out, "plugins-%s.json" % a.machine)
    old = json.load(open(listed)) if a.ids and os.path.isfile(listed) else []
    redone = {x["id"] for x in made}
    for x in old:
        if x["id"] in redone and x["file"] not in {y["file"] for y in made} and os.path.isfile(os.path.join(out, x["file"])):
            os.remove(os.path.join(out, x["file"]))
    made = sorted([x for x in old if x["id"] not in redone] + made, key=lambda x: x["id"])
    pack = "rfblur-super-pack-%s-%s.tar" % (time.strftime("%Y%m%d"), a.machine)
    for f in glob.glob(os.path.join(out, "rfblur-super-pack-*-%s.tar" % a.machine)):
        os.remove(f)
    listing = {"made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "machine": a.machine, "plugins": [x for x in made if not x["lite"]]}
    with open(os.path.join(out, "super-pack.json"), "w") as fh:
        json.dump(listing, fh, indent=1)
    with tarfile.open(os.path.join(out, pack), "w") as t:
        t.add(os.path.join(out, "super-pack.json"), "super-pack.json")
        for x in listing["plugins"]:
            t.add(os.path.join(out, x["file"]), x["file"])
    log("Super pack: %s (%d plugins, %.1f MB)" % (pack, len(listing["plugins"]), os.path.getsize(os.path.join(out, pack)) / 1e6))
    for listing in ("plugins.json", "plugins-%s.json" % a.machine):          # the second name is the one in a release
        with open(os.path.join(out, listing), "w") as fh:
            json.dump(made, fh, indent=1)

if __name__ == "__main__":
    main()
