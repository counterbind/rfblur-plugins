"""What the drivers that keep a link up by themselves have in common: how long to wait before trying again, why a link
failed in plain words, and a number from the wire kept within what it can be.

A plugin ships alone, so each radio plugin's driver folder holds this same file; tests/test_link_copies.py checks that
the copies do not drift apart."""
import errno, random, socket, ssl

from rfblur.plugin_api import RadioError


class Backoff:
    """Seconds to wait before connecting again. The wait grows only over failures in a row (low, twice that, and so on
    up to cap); after a session that connected and received something (good()), it starts at low again. Up to a
    quarter is taken off at random, so sources that dropped together do not all come back in the same instant."""

    def __init__(self, low=2.0, cap=60.0, spread=0.25, rand=random.random):
        self.low, self.cap, self.spread, self.rand, self.fails = float(low), float(cap), spread, rand, 0

    def good(self):
        self.fails = 0

    def next(self):
        base = min(self.cap, self.low * 2 ** min(self.fails, 20))
        self.fails += 1
        return base * (1 - self.spread * self.rand())


UNREACHABLE = (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EHOSTDOWN, errno.EADDRNOTAVAIL)


def plain(e):
    """Why a link failed, as one short sentence for the radio's status. The technical text goes to the log (detail)."""
    code = getattr(e, "code", None)
    if isinstance(e, RadioError):
        return str(e)
    if isinstance(code, int) and hasattr(e, "headers"):                        # an HTTP answer that is an error
        if code in (401, 403):
            return "The sign-in was refused."
        return "The server answered with an error (HTTP %d)." % code
    if isinstance(getattr(e, "reason", None), BaseException):                  # urllib wraps the real cause
        return plain(e.reason)
    if isinstance(e, ssl.SSLError):
        return "The secure connection (TLS) failed."
    if isinstance(e, socket.gaierror):
        return "The name was not found."
    if isinstance(e, ConnectionRefusedError):
        return "The connection was refused."
    if isinstance(e, TimeoutError):
        return "The connection timed out."
    if isinstance(e, (ConnectionError, EOFError)):
        return "The other side closed the connection."
    if isinstance(e, OSError):
        if e.errno in UNREACHABLE:
            return "The address cannot be reached."
        if e.errno == errno.EADDRINUSE:
            return "The port is in use by another program."
        if e.errno in (errno.ENOENT, errno.ENODEV, errno.ENXIO):
            return "The device was not found."
        if e.errno in (errno.EACCES, errno.EPERM):
            return "rfblur may not open the device."
        if e.errno == errno.EBUSY:
            return "The device is in use by another program."
        return "The link failed."
    if isinstance(e, (ValueError, LookupError, TypeError, ArithmeticError, AttributeError, RecursionError)):
        return "The data could not be read."
    return "The link failed."


def detail(e):
    """The technical text of a failure, for the log."""
    return ("%s: %s" % (type(e).__name__, e))[:300]


def num(v, low, high):
    """A number from the wire, or None when it is not one (text, true or false, not-a-number, infinite) or is outside
    what it can be: a reading that cannot be right is left out, and what came with it is kept."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v if low <= v <= high else None          # (not-a-number is within nothing)
