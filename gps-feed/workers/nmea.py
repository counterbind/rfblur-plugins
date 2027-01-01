"""The program of a GPS receiver's feed. rfblur hands it the receiver's stream and nothing else: no network, no files. It reads NMEA sentences,
checks each one's checksum, and tells the plugin a fix whenever an RMC sentence says it is valid or a GGA sentence has a fix quality above 0.
It never sends to the receiver."""
import math


def checked(line):
    """The fields of one NMEA sentence ("$GPRMC,...*5A") when its checksum is right, else None."""
    line = line.strip()
    if not line.startswith("$") or "*" not in line:
        return None
    body, _, given = line[1:].partition("*")
    sum_ = 0
    for ch in body:
        sum_ ^= ord(ch)
    try:
        if int(given[:2], 16) != sum_:
            return None
    except ValueError:
        return None
    return body.split(",")


def degrees(value, hemisphere):
    """"4416.5000" "N" -> 44.275 (degrees and minutes, south and west negative); None when it is not a number."""
    try:
        v = float(value)
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    d = int(v // 100)
    out = d + (v - d * 100) / 60.0
    return -out if hemisphere in ("S", "W") else out if hemisphere in ("N", "E") else None


def fix_of(f):
    """{lat, lon, alt?, speed?} for a valid RMC or a GGA with a fix, else None."""
    kind = f[0][-3:]
    try:
        if kind == "RMC" and len(f) > 9 and f[2] == "A":
            lat, lon = degrees(f[3], f[4]), degrees(f[5], f[6])
            out = {"lat": lat, "lon": lon}
            if f[7]:
                out["speed_kn"] = float(f[7])
        elif kind == "GGA" and len(f) > 9 and f[6] not in ("", "0"):
            lat, lon = degrees(f[2], f[3]), degrees(f[4], f[5])
            out = {"lat": lat, "lon": lon}
            if f[9]:
                out["alt"] = float(f[9])
        else:
            return None
    except (ValueError, IndexError, OverflowError):
        return None
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    if any(not math.isfinite(x) for x in out.values()):
        return None
    return out


def run(stream, host):
    buf = b""
    while True:
        data = stream.recv(4096)
        if not data:
            return
        buf = (buf + data)[-8192:]
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            f = checked(line.decode("ascii", "replace"))
            fix = fix_of(f) if f else None
            if fix:
                host.say(fix)
