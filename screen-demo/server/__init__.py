"""Program screen demo (interface 3): the screen of another program, hosted in this plugin's page. rfblur relays the bytes of one connection to the
address an administrator gave this plugin under the name `program` and back; this plugin passes them on unchanged. The page draws the pixels on a
canvas and sends clicks back as text ("click x y" and a line end; only that, inside the screen, goes on), so the program is never loaded into the page as a page of its own: it cannot read the
person's session, move the page away or open anything. It keeps nothing and connects nowhere else."""
import re, struct, threading

CHUNK = 65536
CLICK = re.compile(r"click (\d{1,4}) (\d{1,4})\n")


class Size:
    """The size of the program's screen as its frames say it (8 bytes: width, height, 32-bit numbers, big end first; then width x height x 4 bytes), followed
    through the stream as it passes. A click is relayed only inside it, so a page (or anything that reaches the page's connection) cannot send the program
    anything but a click on its screen."""
    def __init__(self):
        self.w = self.h = 0
        self._head, self._skip = b"", 0

    def feed(self, data):
        i = 0
        while i < len(data):
            if self._skip:
                n = min(self._skip, len(data) - i)
                self._skip -= n
                i += n
                continue
            take = data[i:i + 8 - len(self._head)]
            self._head += take
            i += len(take)
            if len(self._head) == 8:
                w, h = struct.unpack(">II", self._head)
                self._head = b""
                if 0 < w <= 9999 and 0 < h <= 9999:
                    self.w, self.h = w, h
                    self._skip = w * h * 4

    def inside(self, x, y):
        return x < self.w and y < self.h


def click_line(msg, size):
    """What goes to the program for a message from the page: exactly `click X Y` and a line end, X and Y inside the screen, else nothing (the message is dropped)."""
    if not isinstance(msg, str) or len(msg) > 24:
        return None
    m = CLICK.fullmatch(msg)
    if not m or not size.inside(int(m.group(1)), int(m.group(2))):
        return None
    return ("click %d %d\n" % (int(m.group(1)), int(m.group(2)))).encode("ascii")


def screen(conn):
    ctx = screen.ctx
    try:
        sock = ctx.open_endpoint("program")          # the given address, by name: this plugin never says where
    except Exception:
        conn.close(4001, "The program's address could not be reached.")
        return
    done = threading.Event()
    size = Size()

    def toward_page():
        try:
            while not done.is_set():
                data = sock.recv(CHUNK)
                if not data:
                    break
                size.feed(data)
                conn.send(data)
        except Exception:
            pass
        finally:
            done.set()
            try:
                conn.close(1000, "The program closed the connection.")
            except Exception:
                pass

    threading.Thread(target=toward_page, daemon=True, name="screen-demo").start()
    try:
        while True:
            msg = conn.receive()
            if msg is None:
                break
            line = click_line(msg, size)
            if line:
                sock.sendall(line)               # anything else the page sends is dropped
    except OSError:
        pass
    finally:
        done.set()
        try:
            sock.close()
        except OSError:
            pass


def setup(ctx):
    screen.ctx = ctx
    ctx.socket("screen", screen)
