"""An analog radio (FM or other voice) on the server's sound card, keyed by a radio interface, as Dire Wolf and
similar programs do it: the sound card's output goes to the radio's microphone input, its input comes from the
radio's speaker, and the transmitter is keyed by a serial port's RTS or DTR line, a CM108/CM119 sound chip's GPIO pin
(most USB radio interfaces), or the radio's own VOX.

It transmits only under a license: its administrator ticks, in its settings, that the radio and its frequency are
theirs to use; rfblur also asks for station identification with the operator's call sign (core). With that:
  ptt_begin / ptt_audio / ptt_end   voice (16-bit, 8 kHz) sent as it comes, as Meshtastic's push-to-talk
  send_text                          a text message spoken (text to speech, espeak-ng); "de CALL" alone, the
                                     identification, is sent as Morse code, which needs no speech program
What the radio receives, while its sound is louder than the squelch level, comes out as "ptt" events (as a
Meshtastic radio's push-to-talk does), for the page to play and for voice bridges to carry.

Written as the radio's connection: analog:DEVICE, DEVICE being an ALSA sound device (plughw:1,0, default...; playing
and recording need the aplay and arecord programs, Debian's alsa-utils), or analog:standin, a sound card and keyer
that only exist in memory (for trying it out and for tests: nothing is ever keyed), or analog:stream:fd:N.

analog:stream:fd:N is a stream rfblur opened and handed to this driver (a companion's device, such as a radio on a sound card
cable served by rfbind): 16-bit 8 kHz mono sound both ways over that one descriptor, in place of the sound card. The device's own
program keys the radio while sound comes and lets go after a short pause (0.4 s for rfbind), so here sending sound is keying and
stopping is letting go: push-to-talk keeps sending (quiet, when nothing is said) until it ends, and its end stops all sending
at once, with no tail. The driver has no network of its own: it uses only that descriptor, once, and when the stream ends its
work ends (rfblur starts it again with a new stream). What it sends reaches the radio only when rfblur lets it.

Safety: the transmitter is let go after the longest transmission (60 s unless set lower), when the driver stops,
and whenever anything goes wrong while keyed.
"""
import array, base64, io, math, re, select, shutil, socket, struct, subprocess, threading, time, wave
try:
    import fcntl, termios
except ImportError:
    fcntl = termios = None
from collections import deque

from rfblur.plugin_api import callsign as CS, radiofacts
from rfblur.plugin_api import Driver, RadioError
from .link import detail, plain

RATE = 8000
PIECE = 2560                       # samples in one piece heard (320 ms)
KEYERS = ("cm108", "rts", "dtr", "vox")
MAX_TX = 60
STREAM_LONGEST = 60                # a device's own longest transmission unless it says otherwise (`device_longest_s`)
STREAM_MARGIN = 5                  # seconds under it that this driver lets go
CHUNK = 640                        # bytes in one piece sent on a stream (40 ms)
MORSE = {"A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.", "G": "--.", "H": "....", "I": "..", "J": ".---",
         "K": "-.-", "L": ".-..", "M": "--", "N": "-.", "O": "---", "P": ".--.", "Q": "--.-", "R": ".-.", "S": "...", "T": "-",
         "U": "..-", "V": "...-", "W": ".--", "X": "-..-", "Y": "-.--", "Z": "--..", "0": "-----", "1": ".----", "2": "..---",
         "3": "...--", "4": "....-", "5": ".....", "6": "-....", "7": "--...", "8": "---..", "9": "----.", "/": "-..-.", "-": "-....-"}
IDENT = re.compile(r"^\s*de\s+(\S{3,14})\s*$", re.I)          # "de CALL"; what CALL may be is core/callsign.py's to say
NOT_ALLOWED = "Transmitting is not allowed for this device."
NOT_LICENSED = ("This radio has not been confirmed as yours to transmit with. In its settings, check "
                "\"I am licensed to transmit with this radio on its frequency\".")


# ---- sound
def level(pcm):
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    return math.sqrt(sum(v * v for v in a) / len(a)) if a else 0.0


def tone(ms, hz=700, amp=0.5):
    """A sine tone with 5 ms ramps at each end (no clicks), 16-bit at 8 kHz."""
    n, ramp = int(RATE * ms / 1000), int(RATE * 0.005)
    out = array.array("h")
    for i in range(n):
        env = min(1.0, i / ramp, (n - 1 - i) / ramp) if ramp else 1.0
        out.append(int(32767 * amp * max(0.0, env) * math.sin(2 * math.pi * hz * i / RATE)))
    return out.tobytes()


def silence(ms):
    return b"\x00\x00" * int(RATE * ms / 1000)


def morse(text, wpm=20, hz=700):
    """Morse code as sound, at the PARIS timing: a dot is 1.2/wpm seconds; dash 3 dots; 1 dot between the parts of a
    letter, 3 between letters, 7 between words."""
    dot = 1200.0 / wpm
    out = []
    for w, word in enumerate(str(text).upper().split()):
        if w:
            out.append(silence(dot * 4))                       # 3 after the letter already, 7 in all
        for c in word:
            code = MORSE.get(c)
            if not code:
                continue
            for i, s in enumerate(code):
                if i:
                    out.append(silence(dot))
                out.append(tone(dot * (3 if s == "-" else 1), hz))
            out.append(silence(dot * 3))
    return b"".join(out)


def resample(pcm, src, dst=RATE):
    """16-bit mono from one rate to another, by straight lines between the samples."""
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if src == dst or not a:
        return a.tobytes()
    n = int(len(a) * dst / src)
    out = array.array("h")
    for i in range(n):
        x = i * src / dst
        j = int(x)
        k = min(j + 1, len(a) - 1)
        out.append(int(a[j] + (a[k] - a[j]) * (x - j)))
    return out.tobytes()


def wav_pcm(data):
    """A WAV file's sound as 16-bit mono at 8 kHz."""
    with wave.open(io.BytesIO(data)) as w:
        if w.getsampwidth() != 2:
            raise RadioError("The speech program gave sound rfblur cannot use.")
        frames, ch, rate = w.readframes(w.getnframes()), w.getnchannels(), w.getframerate()
    if ch > 1:
        a = array.array("h")
        a.frombytes(frames)
        frames = array.array("h", a[::ch]).tobytes()
    return resample(frames, rate)


# ---- keying the transmitter
class StandinKeyer:
    """Keys nothing: remembers when it would have keyed (tests, trying it out)."""

    def __init__(self):
        self.on, self.log = False, []

    def key(self, on):
        self.on = bool(on)
        self.log.append((time.time(), self.on))

    def close(self):
        self.key(False)


class VoxKeyer(StandinKeyer):
    """The radio keys itself on the sound (its VOX): nothing to do here."""


class SerialKeyer:
    """A serial port's RTS or DTR line. Both lines are set low before the port opens, so opening it never keys."""

    def __init__(self, port, line, invert=False):
        try:
            import serial
        except ImportError:
            raise RadioError("Keying by a serial port needs pyserial beside rfblur.")
        self.line, self.invert, self.on = line, bool(invert), False
        s = serial.Serial()
        s.port = port
        s.rts = s.dtr = bool(invert)                         # released
        try:
            s.open()
        except Exception as e:
            raise RadioError("Cannot open %s to key the radio. %s" % (port, plain(e)))
        self.s = s

    def key(self, on):
        setattr(self.s, self.line, bool(on) != self.invert)
        self.on = bool(on)

    def close(self):
        try:
            self.key(False)
        finally:
            self.s.close()


class Cm108Keyer:
    """A CM108/CM119 USB sound chip's GPIO pin, through its HID device (/dev/hidrawN), as Dire Wolf's cm108.c does:
    an output report of five bytes, 0, 0, the pin's mask, the pin's state, 0. Most USB radio interfaces key on GPIO 3."""

    def __init__(self, path, pin=3, invert=False):
        import os
        if not re.fullmatch(r"/dev/hidraw\d{1,2}", str(path)):
            raise RadioError("A CM108 radio interface is keyed through /dev/hidraw0, /dev/hidraw1...")
        if not 1 <= int(pin) <= 8:
            raise RadioError("The GPIO pin is 1 to 8 (most interfaces use 3).")
        self.mask, self.invert, self.on = 1 << (int(pin) - 1), bool(invert), False
        try:
            self.fd = os.open(path, os.O_WRONLY)
        except OSError as e:
            raise RadioError("Cannot open %s to key the radio: %s" % (path, e.strerror or e))
        self.key(False)

    def report(self, on):
        return bytes([0, 0, self.mask, self.mask if bool(on) != self.invert else 0, 0])

    def key(self, on):
        import os
        os.write(self.fd, self.report(on))
        self.on = bool(on)

    def close(self):
        import os
        try:
            self.key(False)
        finally:
            os.close(self.fd)


# ---- the sound card
class StandinAudio:
    """A sound card in memory: what is played is kept (the last minutes), what is heard is put in by standin_hear."""

    def __init__(self):
        self.played, self.inbox, self.cond = deque(maxlen=2000), deque(), threading.Condition()

    def begin(self):
        self.played.append(b"")

    def write(self, pcm):
        self.played[-1] += pcm

    def finish(self):
        pass

    def read(self, n):
        with self.cond:
            while not self.inbox:
                if not self.cond.wait(0.5):
                    return None
            return self.inbox.popleft()

    def hear(self, pcm):
        with self.cond:
            for i in range(0, len(pcm), PIECE * 2):
                self.inbox.append(pcm[i:i + PIECE * 2])
            self.cond.notify_all()

    def close(self):
        pass


class Fd(int):
    """A stream rfblur opened for this radio and handed to the driver as an inherited socket (`fd:<n>` in the connection), in place of a
    sound device. It is one connection: when it ends, rfblur ends this driver and starts it again with a new one."""


_FDS_TAKEN = set()


def take_fd(fd):
    """the socket behind an `fd:<n>`; a second time for the same one means the stream ended, and rfblur is opening another"""
    if fd in _FDS_TAKEN:
        raise RadioError("The stream ended. rfblur opens it again.")
    _FDS_TAKEN.add(fd)
    try:
        return socket.socket(fileno=int(fd))
    except OSError:
        raise RadioError("The stream was not handed to the driver.")


class StreamEnded(RadioError):
    pass


class StreamKeyer:
    """Presses nothing: the device's own program keys the radio while sound comes."""

    def __init__(self):
        self.on = False

    def key(self, on):
        self.on = bool(on)

    def close(self):
        self.on = False


class StreamAudio:
    """The sound both ways over a stream. What is played goes out in a thread, at the speed of the sound (more would only wait in the
    connection), and while the key is held and nothing is said, quiet goes out so that the device does not let go in a pause. Nothing
    here ever waits for the far side while it holds the lock: a send that cannot go now is tried again a moment later, so letting go (and
    the time limit) always get in at once. The send buffer is small, so that little is on its way when the key is let go. Only whole
    samples go out: a send that took half of one is completed with its other byte before anything else."""
    BEHIND = 2 * RATE * 2             # bytes (2 s) that may wait to go out when sound is given as it is said
    KEEP = 1600                       # bytes (0.1 s) the connection may hold before more is put in
    OUTQ = getattr(termios, "TIOCOUTQ", 0x5411) if termios else 0x5411

    def __init__(self, fd):
        self.sock = take_fd(fd)
        self.sock.setblocking(False)
        try:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        except OSError:
            pass
        self.cond, self.pending, self.active, self.closed, self.failed = threading.Condition(), bytearray(), False, False, ""
        self.rest = b""                   # the half of a sample heard, until its other byte comes
        self.owe = b""                    # the second byte of a sample that went out half: it is the first thing sent next
        self.t = threading.Thread(target=self._send, daemon=True, name="analog-tx")
        self.t.start()

    # what is played
    def begin(self):
        with self.cond:
            self.pending.clear()
            self.owe = b""                    # a half sample of the last transmission is not carried into this one
            self.active = True
            self.cond.notify_all()

    def write(self, pcm, whole=False):
        """sound to go out. `whole`: a clip, which may be longer than what is allowed to be waiting"""
        pcm = bytes(pcm)[: len(pcm) // 2 * 2]
        with self.cond:
            if self.failed:
                raise RadioError(self.failed)
            if not whole and len(self.pending) + len(pcm) > max(self.BEHIND, len(pcm)):
                raise RadioError("The sound came faster than it can be sent.")
            self.pending += pcm
            self.cond.notify_all()

    def waiting(self):
        with self.cond:
            return len(self.pending)

    def finish(self, flush=False):
        """no more sound goes out when this returns (it never waits for the far side); `flush` is for a clip, which waits for its sound to
        have gone out: give it no lock that letting go needs"""
        with self.cond:
            self.active = False
            self.pending.clear()
            if self.owe:
                try:
                    self.sock.send(self.owe, socket.MSG_DONTWAIT)      # one try to finish the half sample, then it is let go whatever happens
                except OSError:
                    pass
                self.owe = b""
            self.cond.notify_all()

    def _room(self):
        """whether the connection holds little enough that more may go in (the output queue, where the system says it)"""
        try:
            n = struct.unpack("i", fcntl.ioctl(self.sock.fileno(), self.OUTQ, b"\0\0\0\0"))[0]
        except Exception:
            return True
        return n <= self.KEEP

    def _send(self):
        due = None
        while True:
            with self.cond:
                while not self.active and not self.closed:
                    due = None
                    self.cond.wait(0.5)
                if self.closed:
                    return
                now = time.monotonic()
                if due is None or due < now - 0.5:
                    due = now
                if due - now > 0.1:                                    # a little ahead of the sound, never more
                    self.cond.wait(due - now - 0.1)
                    continue
                if not self.owe and not self._room():
                    self.cond.wait(0.02)
                    continue
                if self.owe:
                    piece, sent = self.owe, 0
                else:
                    piece = bytes(self.pending[:CHUNK]) or b"\x00" * CHUNK
                try:
                    n = self.sock.send(piece, socket.MSG_DONTWAIT)
                except (BlockingIOError, InterruptedError):
                    n = 0
                except OSError:
                    self.failed = "The stream of the device ended."
                    self.active = False
                    self.pending.clear()
                    self.cond.notify_all()
                    return
                if self.owe:
                    self.owe = self.owe[n:]
                    self.cond.wait(0.01 if not n else 0)
                    continue
                if n and self.pending:
                    del self.pending[:n]                               # what went out leaves the queue; the rest is tried again
                if n % 2:
                    self.owe = piece[n:n + 1]                          # half a sample is out: its other byte goes first next time
                    if self.pending:
                        del self.pending[:1]
                due += n / (2.0 * RATE)
                if not n:
                    self.cond.wait(0.005)                              # the far side takes nothing now: the key stays as it is, nothing waits on this lock
                    continue
                self.cond.notify_all()

    # what is heard
    def read(self, n):
        try:
            if not select.select([self.sock], [], [], 0.2)[0]:
                return None
            data = self.sock.recv(n)
        except (BlockingIOError, InterruptedError):
            return None
        except OSError:
            raise StreamEnded("The stream of the device ended. rfblur opens it again.")
        if not data:
            raise StreamEnded("The stream of the device ended. rfblur opens it again.")
        data = self.rest + data
        self.rest = data[len(data) // 2 * 2:]
        return data[:len(data) // 2 * 2] or None

    def close(self):
        with self.cond:
            self.closed, self.active = True, False
            self.pending.clear()
            self.cond.notify_all()
        self.t.join(2)
        try:
            self.sock.close()
        except OSError:
            pass


class AlsaAudio:
    """An ALSA sound device, through aplay and arecord (alsa-utils): raw 16-bit mono at 8 kHz both ways."""

    def __init__(self, out_dev, in_dev):
        self.aplay, self.arecord = shutil.which("aplay"), shutil.which("arecord")
        if not self.aplay or not self.arecord:
            raise RadioError("Playing and recording on a sound card need aplay and arecord (the alsa-utils package), which are not on "
                             "this server. rfblur's container does not have them yet.")
        self.out_dev, self.in_dev, self.player, self.rec, self.fails = out_dev, in_dev, None, None, 0

    def begin(self):
        self.player = subprocess.Popen([self.aplay, "-q", "-t", "raw", "-f", "S16_LE", "-r", str(RATE), "-c", "1", "-D", self.out_dev, "-"],
                                       stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def write(self, pcm):
        if self.player and self.player.poll() is None:
            self.player.stdin.write(pcm)
            self.player.stdin.flush()

    def finish(self):
        p, self.player = self.player, None
        if p:
            try:
                p.stdin.close()
                p.wait(MAX_TX + 5)
            except Exception:
                p.kill()

    def read(self, n):
        if self.rec is None or self.rec.poll() is not None:
            self.rec = subprocess.Popen([self.arecord, "-q", "-t", "raw", "-f", "S16_LE", "-r", str(RATE), "-c", "1", "-D", self.in_dev, "-"],
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        data = self.rec.stdout.read(n)
        if data:
            self.fails = 0
            return data
        # arecord ended at once (a wrong or busy device): wait longer each time, and say why after a few tries
        try:
            why = (self.rec.communicate(timeout=2)[1] or b"").decode("utf-8", "replace").strip().splitlines()
        except Exception:
            why = []
        self.fails += 1
        time.sleep(min(60, 2 ** self.fails))
        if self.fails == 3 or self.fails % 30 == 0:
            raise RadioError("The listening sound device %s could not be opened%s. Nothing is heard until it can." % (self.in_dev, (": " + why[-1][:120]) if why else ""))
        return None

    def close(self):
        self.finish()
        if self.rec and self.rec.poll() is None:
            self.rec.terminate()


def num(o, key, default, low, high, label=None):
    """A whole-number setting within its bounds; missing or unreadable: the default (0 is a value)."""
    v = o.get(key)
    try:
        v = default if v is None or v == "" else int(float(v))
    except (TypeError, ValueError, OverflowError):
        raise RadioError("%s must be a number." % (label or key))
    return max(low, min(high, v))


def parse_conn(conn):
    fd = re.fullmatch(r"analog:stream:fd:(\d{1,6})", str(conn or ""))
    if fd:
        return Fd(int(fd.group(1)))
    if str(conn or "").startswith("analog:stream"):
        raise RadioError("A stream is written analog:stream:fd:N, N being the number rfblur gives.")
    m = re.fullmatch(r"analog:(standin|[A-Za-z0-9_:,.=-]{1,60})", str(conn or ""))
    if not m:
        raise RadioError("Write the radio's sound card as analog:DEVICE (an ALSA device, such as plughw:1,0), or analog:standin to try it out.")
    return m.group(1)


class AnalogDriver(Driver):
    protocol, title, mark = "analog", "Analog radio", "FM"
    capabilities = ("channels", "voice", "licensed")
    max_text = 400
    extras = ("ptt_check", "ptt_begin", "ptt_audio", "ptt_end", "standin_hear", "standin_played", "standin_keyed")
    # every extra says whether it transmits (the one transmit gate follows this; see drivers/base.py). ptt_end only lets the key go: it ends a transmission and
    # never starts one; the standin_ calls drive the stand-in radio of the tests and put nothing on a real air
    ptt_drop = True                   # ptt_end takes drop (the key goes up, nothing is buffered)
    transmits = ("send_text", "ptt_begin", "ptt_audio")
    quiet = ("ptt_check", "ptt_end", "standin_hear", "standin_played", "standin_keyed")

    def start(self):
        o = self.options
        self.device = parse_conn(self.conn)
        self.standin = self.device == "standin"
        self.licensed = bool(o.get("licensed"))
        self.frequency = str(o.get("frequency") or "").strip()[:30]
        self.squelch = num(o, "squelch", 8, 1, 100, "Squelch level")                                   # percent of full scale, as RMS
        self.tx_delay = num(o, "tx_delay_ms", 250, 0, 1000, "Transmit delay") / 1000.0
        self.tail = num(o, "tail_ms", 150, 0, 1000, "Transmit tail") / 1000.0
        self.stream = isinstance(self.device, Fd)
        cap = MAX_TX
        if self.stream:
            longest = num(o, "device_longest_s", STREAM_LONGEST, 1, 600, "The device's longest transmission")
            cap = max(1, min(MAX_TX, longest - 1, max(5, longest - STREAM_MARGIN)))             # a few seconds under what the device itself allows
        self.max_tx = num(o, "max_tx_s", cap, min(5, cap), cap, "Longest transmission")
        self.may_send = o.get("companion_input") is True if self.stream else True      # rfblur's word, taken when the stream was opened: nothing sent reaches the device unless it says so
        self.voice = str(o.get("voice") or "en-us")[:20]
        self.keyer = self._keyer(o)
        self.audio = StreamAudio(self.device) if self.stream else StandinAudio() if self.standin else AlsaAudio(self.device, str(o.get("input_device") or self.device))
        self.lock, self.tx, self.alive, self.quiet_until = threading.RLock(), None, True, 0.0
        self.me = {"id": "analog", "name": o.get("name") or (self.frequency and "Analog %s" % self.frequency) or self.title}
        hz = radiofacts.hz_from_text(self.frequency)         # the frequency typed in its settings: what it sends on, and what it listens on unless a listening one is typed too
        rx = radiofacts.hz_from_text(str(o.get("rx_frequency") or "").strip()[:30]) or hz
        self.rx_frequency = str(o.get("rx_frequency") or "").strip()[:30]
        self.set_facts(**dict({"mode": "fm", "can_transmit": bool(self.licensed and self.may_send)}, **({"tx_hz": hz} if hz else {}), **({"rx_hz": rx} if rx else {})))
        threading.Thread(target=self._listen, daemon=True, name="analog-rx").start()
        threading.Thread(target=self._guard, daemon=True, name="analog-guard").start()
        self.set_state("connected")

    def _keyer(self, o):
        if self.stream:
            return StreamKeyer()
        if self.standin:
            return StandinKeyer()
        how = o.get("ptt") if o.get("ptt") in KEYERS else "cm108"
        if how == "vox":
            return VoxKeyer()
        port = str(o.get("ptt_port") or "").strip()
        if not port:
            raise RadioError("Name the device that keys the radio: a serial port (/dev/ttyUSB0) or a CM108 interface (/dev/hidraw0).")
        if how == "cm108":
            return Cm108Keyer(port, int(o.get("cm108_pin") or 3), bool(o.get("invert")))
        return SerialKeyer(port, how, bool(o.get("invert")))

    def stop(self):
        self.alive = False
        if self.stream:
            self.audio.finish()                                           # the sound stops now, whoever holds the lock
        with self.lock:
            self._unkey()
        try:
            self.keyer.close()
        finally:
            self.audio.close()
        self.set_state("disconnected")

    def channels(self):
        name = self.frequency or "Analog"
        return [{"index": 0, "used": True, "name": name, "title": name, "primary": True, "private": False, "key_b64": "", "fp": "analog", "precision": None}]

    # ---- transmitting
    def ptt_check(self):
        if not self.may_send:
            return {"ok": False, "why": NOT_ALLOWED, "max_s": self.max_tx}
        if not self.licensed:
            return {"ok": False, "why": NOT_LICENSED, "max_s": self.max_tx}
        return {"ok": True, "why": "", "max_s": self.max_tx, "frequency": self.frequency}

    def _key(self, log=True):
        """The transmitter keyed, the sound card ready: a transmission begins (logged as voice sent, unless it carries a
        message, which rfblur logs itself)."""
        if not self.may_send:
            raise RadioError(NOT_ALLOWED)
        if not self.licensed:
            raise RadioError(NOT_LICENSED)
        if self.stream and (self.audio.failed or self.state == "error"):
            raise RadioError("The stream of the device ended. rfblur opens it again.")
        self.tx = {"start": time.time(), "last": time.time(), "session": "%08x" % int(time.time() * 1000 % 0xffffffff), "seconds": 0.0}
        try:
            self.keyer.key(True)
            self.audio.begin()
            if self.tx_delay:
                self.audio.write(silence(self.tx_delay * 1000))           # the transmitter's own time to come up
        except Exception:
            self._unkey()
            raise
        if log:
            self.emit("packet", {"t": time.time(), "dir": "tx", "src": "analog", "dst": "^all", "channel": 0, "kind": "voice", "packet_id": self.tx["session"]})

    def _unkey(self):
        t, self.tx = self.tx, None
        if t is None:
            return
        try:
            if self.stream:
                self.audio.finish()                                       # letting go is not sending: no tail, and nothing goes out after this
            else:
                if self.tail:
                    self.audio.write(silence(self.tail * 1000))
                self.audio.finish()
        except Exception:
            pass
        finally:
            try:
                self.keyer.key(False)
            except Exception as e:
                self.emit("log", {"level": "error", "text": "the radio could not be let go: %s" % (str(e)[:120] or e)})
            self.quiet_until = time.time() + 1.0                          # its own transmission is not heard as voice

    def _guard(self):
        """Never keyed for longer than the longest transmission, nor left keyed when the sound stops coming."""
        while self.alive:
            time.sleep(0.25)
            t = self.tx
            if t and (time.time() - t["start"] > self.max_tx + 2 or time.time() - t["last"] > 5):
                self._cut_if(t)

    def _cut_if(self, t):
        """let go of transmission `t` (the one looked at), and only that one: a later one is left alone"""
        if self.stream and self.tx is t:
            self.audio.finish()                                       # the sound stops first, whatever holds the lock
        if self.lock.acquire(timeout=1.0):
            try:
                if self.tx is not t:
                    return
                self._unkey()
            finally:
                self.lock.release()
        elif self.tx is t:
            self.tx = None
            self.keyer.key(False)
        self.emit("log", {"level": "warning", "text": "transmission ended by the time limit"})

    def ptt_begin(self, channel=0):
        with self.lock:
            if self.tx:
                raise RadioError("Someone else is talking on this radio. Try again when they let go.")
            self._key()
            return {"ok": True, "session": self.tx["session"], "max_s": self.max_tx}

    def ptt_audio(self, pcm, session=""):
        if not self.may_send:
            raise RadioError(NOT_ALLOWED)
        with self.lock:
            t = self.tx
            if not t or (session and session != t["session"]):
                raise RadioError("Your turn to talk has ended.")
            try:
                data = base64.b64decode(pcm or "")
            except ValueError:
                raise RadioError("That is not sound.")
            data = data[: len(data) // 2 * 2]
            secs = len(data) / (2.0 * RATE)
            if t["seconds"] + secs > self.max_tx:
                self._unkey()
                raise RadioError("Over the longest transmission (%d s): the radio was let go." % self.max_tx)
            try:
                self.audio.write(data)
            except Exception as e:
                self._unkey()
                self.emit("log", {"level": "warning", "text": "the sound card failed: %s" % detail(e)})      # the technical text: in the log
                raise RadioError("The sound card failed. The radio was let go.")
            t["seconds"] += secs
            t["last"] = time.time()
            return {"seconds": round(t["seconds"], 1)}

    def ptt_end(self, session="", drop=False):
        with self.lock:                                   # (drop: rfblur is dark; the key goes up and nothing is buffered here, so it is the same)
            t = self.tx
            if not t or (session and session != t["session"]):
                return {"seconds": 0}
            secs = t["seconds"]
            self._unkey()
            return {"seconds": round(secs, 1)}

    def _send_clip(self, pcm):
        """A whole clip (spoken words, Morse code) sent in one transmission, waiting up to 30 s for the radio. Only keying and putting the
        sound in is done under the lock: while it goes out, letting go and the time limit can get in."""
        if not self.may_send:
            raise RadioError(NOT_ALLOWED)
        end = time.time() + 30
        while True:
            with self.lock:
                if not self.tx:
                    if len(pcm) / (2.0 * RATE) > self.max_tx:
                        raise RadioError("Too long to send in one transmission (%d s at most)." % self.max_tx)
                    self._key(log=False)
                    me = self.tx
                    try:
                        self.audio.write(pcm, whole=True) if self.stream else self.audio.write(pcm)
                        self.tx["seconds"] = len(pcm) / (2.0 * RATE)
                    except BaseException:
                        self._unkey()
                        raise
                    if not self.stream:
                        self._unkey()
                        return
                    break
            if time.time() > end:
                raise RadioError("The radio stayed busy with someone talking.")
            time.sleep(0.2)
        try:                                                              # on a stream: wait for the sound to have gone out, not holding the lock
            stop = time.time() + len(pcm) / (2.0 * RATE) + 3
            while self.tx is me and self.alive and time.time() < stop and self.audio.waiting() and not self.audio.failed:
                me["last"] = time.time()                                  # the clip is going out: the radio is not left alone
                time.sleep(0.05)
            left = bool(self.audio.failed or self.audio.waiting() or self.tx is not me or not self.alive)      # judged before letting go clears what waits
        finally:
            with self.lock:
                if self.tx is me:
                    self._unkey()
        if left:
            raise RadioError("The message did not all go out: the radio was let go before the end of it.")

    def speech(self, text):
        """Text to speech with espeak-ng, as 16-bit sound at 8 kHz."""
        tts = shutil.which("espeak-ng")
        if not tts:
            raise RadioError("Speaking messages needs espeak-ng (the espeak-ng package) on this server. rfblur's container does not "
                             "have it yet. Identification (de and the call sign) goes as Morse code without it.")
        r = subprocess.run([tts, "-v", self.voice, "-s", "150", "--stdout", str(text)[:self.max_text]], capture_output=True, timeout=30)
        if r.returncode or not r.stdout:
            raise RadioError("espeak-ng could not say that.")
        return wav_pcm(r.stdout)

    def send_text(self, text, channel=0, peer=None, reply_to=None, emoji=False):
        """Spoken on the air (identification alone as Morse code). Nothing else is sent: an analog radio has no text."""
        if peer:
            raise RadioError("An analog radio has no direct messages.")
        if not self.licensed:
            raise RadioError(NOT_LICENSED)
        m = IDENT.match(str(text or ""))
        ident = CS.parse(m.group(1)) if m else None
        pcm = morse("DE " + ident["call"]) if ident and ident["ok"] else self.speech(text)
        self._send_clip(pcm)
        return {"packet_id": "%x" % int(time.time() * 1000), "from_id": "analog", "from_name": self.me["name"], "ack": "sent"}

    # ---- receiving
    def _listen(self):
        """The radio's speaker: pieces louder than the squelch level (and a moment after) are voice heard."""
        gate, hang, open_until, started = 32767 * self.squelch / 100.0, 0.8, 0.0, None
        while self.alive:
            try:
                data = self.audio.read(PIECE * 2)
            except StreamEnded as e:                                      # one stream is one session: rfblur ends this driver and starts it with a new stream
                with self.lock:
                    self._unkey()
                self.set_state("error", str(e))
                return
            except Exception as e:
                self.emit("log", {"level": "warning", "text": str(e)[:200] if isinstance(e, RadioError) else "the sound card's input failed: %s" % (str(e)[:100] or e)})
                time.sleep(2)
                continue
            if not data:
                continue
            now = time.time()
            if self.tx or now < self.quiet_until:
                open_until, started = 0.0, None                         # half duplex: nothing is heard while sending
                continue
            if level(data) >= gate:
                open_until = now + hang
            if now < open_until:
                if started is None:
                    started = now
                    self.emit("packet", {"t": now, "dir": "rx", "src": "analog", "dst": "^all", "channel": 0, "kind": "voice"})
                self.emit("ptt", {"from": "analog", "channel": 0, "t": now, "pcm": base64.b64encode(data).decode(), "ms": len(data) * 1000 // (2 * RATE)})
            else:
                started = None

    # ---- the stand-in sound card (analog:standin only)
    def _need_standin(self):
        if not self.standin:
            raise RadioError("Only the stand-in sound card can be fed this way.")

    def standin_hear(self, pcm):
        """Put sound (base64 of 16-bit PCM at 8 kHz) in as though the radio had received it."""
        self._need_standin()
        self.audio.hear(base64.b64decode(pcm or ""))
        return {"ok": True}

    def standin_played(self, last=1):
        """The last transmissions as they went out (base64 of 16-bit PCM at 8 kHz)."""
        self._need_standin()
        return [base64.b64encode(p).decode() for p in list(self.audio.played)[-max(1, min(20, int(last))):]]

    def standin_keyed(self):
        """When the transmitter would have been keyed and let go."""
        self._need_standin()
        return [[t, on] for t, on in self.keyer.log[-200:]]
