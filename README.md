# rfblur plugins

The official plugins for [rfblur](https://github.com/counterbind/rfblur), written for plugin interface version 2. The
interface, the manifest and the permissions are described in rfblur's
[docs/PLUGIN-HOST.md](https://github.com/counterbind/rfblur/blob/main/docs/PLUGIN-HOST.md); a plugin whose screen is one
HTML file in [docs/PLUGINS.md](https://github.com/counterbind/rfblur/blob/main/docs/PLUGINS.md).

One folder per plugin, each versioned on its own:

    <id>/rfblur-plugin.json   the manifest
    <id>/driver/              a radio driver (radio plugins, radio-*)
    <id>/server/              the server part: a Python package with setup(ctx)
    <id>/page-src/            the page part's source (Svelte), built into <id>/page/index.js
    <id>/page/index.html      a one-file screen (kind frame)
    <id>/requirements.txt     its Python dependencies, packed into its plugin file
    <id>/tests/               its tests

`lib/` holds Svelte components shared by the page parts; each plugin's build includes its own copy.

## rfblur Lite and Super

rfblur Lite ships with the plugins marked `"lite": true` (the Meshtastic and MeshCore radios); rfblur Super ships
with all of them. Every rfblur lists every official plugin, and a Lite install downloads one from this repository's
release for its version when an administrator installs it.

**USB LoRa sticks (Splice)** (`splice`) is a companion plugin: it works with the
[Splice](https://github.com/counterbind/cb-splice) container, which runs beside rfblur.

**USB radio receivers (rfbind)** (`rfbind`) is a companion plugin for the rfbind container: RTL-SDR receivers and
satellite modems. Its devices are added to rfblur as radios that rfblur feeds from a stream it opens itself
(`companion:rfbind:<place>:<device>`; see rfblur's docs/COMPANIONS.md).

## Building

    npm ci
    npm run pages                      # every page part, or: node tools/build-pages.mjs <id> ...
    python3 tools/release.py --key KEYFILE --machine x86_64 [ids...]

`tools/release.py` builds each plugin's page part, stages only what ships (no tests, page sources or caches), puts its
Python dependencies for that machine type into its `site/` folder (leaving out what rfblur itself brings), signs the
folder with the project key and packs it as `dist/<machine>/<id>-<version>-<machine>.cbp` (`any` when nothing in it is
built for one machine). It also makes `dist/<machine>/rfblur-super-pack-<date>-<machine>.tar`: every plugin that is
not part of Lite, with a list of them. Nothing is uploaded.

Loom (the Reticulum plugin's `cb-loom`, `cb-loom-voice`, `cb-loom-library`) is pinned to its GitHub release URLs in
`radio-reticulum/requirements.txt`. Before a public release exists, build from a local folder of the wheels:

    python3 tools/release.py --key KEYFILE --wheel-dir /path/to/wheels radio-reticulum
    RFBLUR_WHEEL_DIR=/path/to/wheels python3 tools/release.py --key KEYFILE   # the same

Each direct-wheel requirement is read from that folder by the file name in its URL. The wheel's own name and version
are checked, a `#sha256=` in the URL must match, and a missing or mismatching wheel stops the release; there is never a
download instead. The sha256 of every direct wheel (`source` local or url) is listed per plugin under `wheels` in
`super-pack.json`. Without the option nothing changes. The Docker image needs no option: it installs the finished pack
(`docker build --build-context plugins=.../dist`), which already holds the wheels.

## Tests

Run with a rfblur development copy's Python, from this folder:

    ../rfblur/.venv/bin/python -m pytest

`test_contract.py` checks every manifest, and that every radio driver offers what rfblur calls.

## License

GPL-3.0-only, as rfblur, unless a plugin's manifest says otherwise.
