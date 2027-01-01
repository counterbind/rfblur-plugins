"""Email takes its network from rfblur: the driver package opens no connection of its own. smtplib and imaplib are given a socket that was made for them
(the manifest's network smtp and imap); a lint-style check reads every file of the package."""
import ast, glob, json, os

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = sorted(glob.glob(os.path.join(HERE, "..", "driver", "rfdrv_email", "*.py")))
FORBIDDEN_CALLS = {"create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex", "socketpair", "create_server", "bind", "listen", "connect", "connect_ex", "urlopen"}
LIBRARY_CLASSES = {"SMTP", "SMTP_SSL", "LMTP", "IMAP4", "IMAP4_SSL", "IMAP4_stream", "POP3", "POP3_SSL"}


def calls(tree):
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            yield (f.attr, f.value.id if isinstance(f.value, ast.Name) else None, n) if isinstance(f, ast.Attribute) else (f.id, None, n) if isinstance(f, ast.Name) else (None, None, n)


@pytest.mark.parametrize("path", FILES, ids=os.path.basename)
def test_the_driver_package_has_no_direct_connect_path(path):
    tree = ast.parse(open(path).read())
    for name, owner, node in calls(tree):
        if name == "connect" and owner == "self" and len(node.args) == 1:        # Driver.connect(name): the socket rfblur gives
            continue
        assert name not in FORBIDDEN_CALLS, "%s:%d calls %s" % (os.path.basename(path), node.lineno, name)
        assert not (name == "socket" and owner == "socket"), "%s:%d makes a socket" % (os.path.basename(path), node.lineno)
        assert not (name in LIBRARY_CLASSES and owner in ("smtplib", "imaplib", "poplib")), "%s:%d opens %s.%s itself" % (os.path.basename(path), node.lineno, owner, name)
        assert not (name in LIBRARY_CLASSES and owner is None), "%s:%d opens %s itself" % (os.path.basename(path), node.lineno, name)


def test_the_library_classes_it_uses_get_their_socket_from_the_given_one():
    src = open(os.path.join(HERE, "..", "driver", "rfdrv_email", "email_driver.py")).read()
    tree = ast.parse(src)
    subs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and any((isinstance(b, ast.Attribute) and b.attr in LIBRARY_CLASSES) for b in n.bases)}
    assert set(subs) == {"_SMTP", "_SMTP_SSL", "_IMAP", "_IMAP_SSL"}
    for n, c in subs.items():
        methods = {m.name for m in c.body if isinstance(m, ast.FunctionDef)}
        assert methods & {"_get_socket", "_create_socket"}, "%s still lets the library open its own socket" % n


def test_the_manifest_declares_the_two_kinds_of_address_and_where_they_come_from():
    m = json.load(open(os.path.join(HERE, "..", "rfblur-plugin.json")))["protocols"]["email"]
    keys = {s["key"] for s in m["settings"]}
    assert set(m["network"]) == {"smtp", "imap"}
    for a in m["network"].values():
        assert a["host"] in keys and a["port"] in keys
    assert (m["network"]["smtp"]["default_port"], m["network"]["imap"]["default_port"]) == (587, 993)


def test_without_the_network_core_gives_the_driver_cannot_connect():
    from conftest import driver_class
    from rfblur.drivers.base import RadioError
    d = driver_class("email")("email:base@example.org", lambda *a: None, {"smtp_host": "127.0.0.1", "smtp_port": 25, "smtp_security": "none"})
    d.start()
    try:
        with pytest.raises(RadioError, match="no network"):
            d._smtp_open()
    finally:
        d.stop()
