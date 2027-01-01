"""Byte stream demo (interface 3): relays one TCP connection, to the address an administrator gave this plugin under the name `target`,
to the plugin's page and back, byte for byte. It keeps nothing and sends nothing anywhere else. It bundles no third-party code: a
screen-sharing or terminal plugin would put its own viewer in its page and use the same calls (ctx.socket, ctx.open_endpoint).

TLS is the plugin's own business: rfblur relays bytes and does no handshake. When the administrator gave a certificate fingerprint
(`pin`), this plugin speaks TLS over the relayed connection, checks that the certificate names the host it was given, and that its
SHA-256 fingerprint is the pin; a connection that fails either check is closed before a byte reaches the page.
"""
import hashlib, ipaddress, ssl, threading

CHUNK = 16384


def names_of(der):
    """The host names and addresses a certificate (DER) is valid for: its alternative names, else its common name."""
    from cryptography import x509
    cert = x509.load_der_x509_certificate(der)
    out = []
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        out += [str(n) for n in san.get_values_for_type(x509.DNSName)] + [str(n) for n in san.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:
        out += [a.value for a in cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)]
    return out


def secure(sock, host, pin):
    """TLS over `sock` (rfblur's relayed connection), trusting only the certificate with the pinned fingerprint and only for `host`.
    Returns the TLS socket, or raises ssl.SSLError / ValueError."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False                 # the fingerprint is the trust; the name is checked below against the certificate itself
    ctx.verify_mode = ssl.CERT_NONE
    try:
        ipaddress.ip_address(host)
        server_hostname = None
    except ValueError:
        server_hostname = host
    tls = ctx.wrap_socket(sock, server_hostname=server_hostname)
    der = tls.getpeercert(binary_form=True)
    if not der or hashlib.sha256(der).hexdigest() != pin:
        tls.close()
        raise ValueError("The certificate is not the one the administrator pinned.")
    if host not in names_of(der):
        tls.close()
        raise ValueError("The certificate does not name %s." % host)
    return tls


def stream(conn):
    """One page connection, on a thread of its own (a plain function gets blocking calls)."""
    ctx = stream.ctx
    try:
        sock = ctx.open_endpoint("target")           # the given address, by name: this plugin never says where
        info = ctx.endpoint_info("target")
        if info["pin"]:
            sock = secure(sock, info["host"], info["pin"])
    except Exception:
        conn.close(4001, "The address that was given could not be reached, or did not prove who it is.")
        return
    done = threading.Event()

    def toward_page():
        try:
            while not done.is_set():
                data = sock.recv(CHUNK)
                if not data:
                    break
                conn.send(data)
        except Exception:
            pass
        finally:
            done.set()
            try:
                conn.close(1000, "The address closed the connection.")
            except Exception:
                pass

    threading.Thread(target=toward_page, daemon=True, name="socket-demo").start()
    try:
        while True:
            msg = conn.receive()
            if msg is None:
                break
            sock.sendall(msg.encode("utf-8") if isinstance(msg, str) else msg)
    except OSError:
        pass
    finally:
        done.set()
        try:
            sock.close()
        except OSError:
            pass


def setup(ctx):
    stream.ctx = ctx
    ctx.socket("stream", stream)
