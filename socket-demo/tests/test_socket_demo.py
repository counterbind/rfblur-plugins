"""The byte stream demo, with a stand-in TCP server on this machine (127.0.0.1): through rfblur's own socket and given-address
code, in both ways a plugin can run (inside rfblur, and in its own process)."""
import datetime, hashlib, json, os, signal, socket, ssl, threading, time

import pytest
from fastapi.testclient import TestClient

from rfblur.api.app import create_app
from rfblur.config import Config

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = {"Authorization": "Bearer tok"}
PW = "a long password 1234"


class Stand:
    """A TCP server on 127.0.0.1 that says hello, then repeats each read as "you said: " plus it; it can end the connection."""

    def __init__(self):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]
        self.got, self.conns = [], []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conns.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        try:
            c.sendall(b"hello \x00\x01\xff\n")
            while True:
                d = c.recv(65536)
                if not d:
                    return
                self.got.append(d)
                c.sendall(b"you said: " + d)
        except OSError:
            pass

    def stop(self):
        self.srv.close()
        for c in self.conns:
            c.close()


@pytest.fixture(autouse=True)
def never_hangs():
    """No test waits for ever: after 60 seconds it fails."""
    def late(sig, frame):
        raise AssertionError("the test waited more than 60 s")
    old = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, 60)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, old)


@pytest.fixture(params=["inside", "own process"])
def world(request, tmp_path):
    stand = Stand()
    app = create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))
    with TestClient(app) as c:
        assert c.post("/api/accounts", json={"name": "op", "role": "operator", "password": PW}, headers=H).status_code == 200
        tok = app.state.auth.login("op", PW)
        # the plugin is found in this repository (trusted as official in development: it runs inside rfblur); "own process" treats it as a third party's
        app.state.phost.entries["socket-demo"].trust = "official" if request.param == "inside" else "unchecked"
        r = c.put("/api/plugins/v2/socket-demo", json={"enabled": True, "optional": []}, headers=H)
        assert r.status_code == 200 and r.json()["enabled"], r.text
        end = time.time() + 30
        if request.param == "own process":
            while time.time() < end:
                p = app.state.plugin_procs.procs.get("socket-demo")
                if p and p.ready.is_set():
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("the plugin did not start")
        w = type("W", (), {})()
        w.c, w.app, w.stand, w.cookie = c, app, stand, {"Cookie": "cb_session=" + tok, "Origin": "http://testserver"}
        yield w
    stand.stop()


def self_signed(tmp, names):
    """A self-signed certificate for `names`, written to files; returns (certfile, keyfile, sha256 of the DER)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, names[0])])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), critical=False).sign(key, hashes.SHA256()))
    cf, kf = os.path.join(str(tmp), "cert.pem"), os.path.join(str(tmp), "key.pem")
    open(cf, "wb").write(cert.public_bytes(serialization.Encoding.PEM))
    open(kf, "wb").write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cf, kf, hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


class TlsStand(Stand):
    """The stand-in server, over TLS with a certificate of its own."""

    def __init__(self, certfile, keyfile):
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(certfile, keyfile)
        super().__init__()

    def _serve(self, c):
        try:
            c = self.ctx.wrap_socket(c, server_side=True)
        except (ssl.SSLError, OSError):
            return
        super()._serve(c)


def give(w, port=None):
    r = w.c.put("/api/plugins/v2/socket-demo/endpoints/target", json={"host": "127.0.0.1", "port": port or w.stand.port}, headers=H)
    assert r.status_code == 200, r.text


def read_until(s, want, tries=20):
    got = b""
    for _ in range(tries):
        m = s.receive()
        got += m["bytes"] if m.get("bytes") is not None else m["text"].encode()
        if want in got:
            return got
    raise AssertionError("never saw %r in %r" % (want, got))


def test_bytes_come_from_the_given_address_to_the_page_and_back_intact(world):
    give(world)
    with world.c.websocket_connect("/api/p/socket-demo/ws/stream", headers=world.cookie) as s:
        assert read_until(s, b"hello \x00\x01\xff\n").startswith(b"hello \x00\x01\xff\n")       # binary, with a zero and a 255, intact
        s.send_bytes(bytes(range(256)))
        assert b"you said: " + bytes(range(256)) in read_until(s, bytes(range(250, 256)))      # every byte value came back, in order
        s.send_text("typed text\n")
        got = read_until(s, b"typed text\n")
        assert b"you said: typed text\n" in got
    assert bytes(range(256)) in b"".join(world.stand.got)             # and the stand-in server received them as sent


def test_with_no_address_given_the_page_is_told_plainly_and_nothing_connects(world):
    with world.c.websocket_connect("/api/p/socket-demo/ws/stream", headers=world.cookie) as s:
        m = s.receive()
        assert m["type"] == "websocket.close" and m["code"] == 4001
        assert "could not be reached" in m.get("reason", "")
    assert world.stand.conns == []


def test_the_server_ending_the_connection_ends_the_socket(world):
    give(world)
    with world.c.websocket_connect("/api/p/socket-demo/ws/stream", headers=world.cookie) as s:
        read_until(s, b"hello")
        world.stand.conns[0].shutdown(socket.SHUT_RDWR)
        m = s.receive()
        while m["type"] != "websocket.close":
            m = s.receive()
        assert m["code"] == 1000


def test_the_plugin_has_no_way_to_name_an_address_of_its_own(world):
    # the page only names the socket; there is no parameter by which an address could be given
    r = world.c.get("/api/plugins/v2", headers=H).json()
    row = next(p for p in r["plugins"] if p["id"] == "socket-demo")
    assert [s["name"] for s in row["sockets"]] == ["stream"] and [e["name"] for e in row["endpoints"]] == ["target"]
    code = open(os.path.join(HERE, "server", "__init__.py"), encoding="utf-8").read()
    assert 'open_endpoint("target")' in code and "import socket" not in code and "create_connection" not in code


def test_the_manifest_says_exactly_what_it_does():
    m = json.load(open(os.path.join(HERE, "rfblur-plugin.json")))
    assert m["requires"] == ["network:given@target"] and m["optional"] == []
    assert m["interface"] == 3 and [e["name"] for e in m["endpoints"]] == ["target"] and [s["name"] for s in m["sockets"]] == ["stream"]
    from rfblur.plugin_host import manifest as M
    M.load(json.dumps(m))


# ---- TLS done by the plugin over the relayed connection: the name and the fingerprint are both checked

@pytest.mark.parametrize("names,pin_ok,opens", [(["localhost"], True, True), (["localhost"], False, False), (["elsewhere.example"], True, False)])
def test_tls_is_checked_by_the_plugin_for_the_name_and_the_pin(world, tmp_path, names, pin_ok, opens):
    cf, kf, pin = self_signed(tmp_path, names)
    stand = TlsStand(cf, kf)
    try:
        r = world.c.put("/api/plugins/v2/socket-demo/endpoints/target", json={"host": "localhost", "port": stand.port, "pin": pin if pin_ok else "00" * 32}, headers=H)
        assert r.status_code == 200, r.text
        with world.c.websocket_connect("/api/p/socket-demo/ws/stream", headers=world.cookie) as s:
            if opens:
                assert read_until(s, b"hello \x00\x01\xff\n")
                s.send_text("over tls\n")
                assert b"you said: over tls\n" in read_until(s, b"over tls\n")
            else:
                m = s.receive()
                assert m["type"] == "websocket.close" and m["code"] == 4001
                assert stand.got == []
    finally:
        stand.stop()
