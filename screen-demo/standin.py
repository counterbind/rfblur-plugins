"""A stand-in program for the demo (and its tests): serves one 320 x 200 screen over TCP on 127.0.0.1 -- 8 bytes (width, height), then the pixels -- with a
white button; a "click x y" line on the button turns the screen green and sends "note: pressed at x y"."""
import socket, struct, threading

W, H, BUTTON = 320, 200, (20, 20, 120, 60)


def frame(green, W=W, H=H):
    px = bytearray(bytes((0, 160, 60, 255) if green else (0, 60, 160, 255)) * (W * H))
    for y in range(BUTTON[1], BUTTON[3]):
        for x in range(BUTTON[0], BUTTON[2]):
            px[(y * W + x) * 4:(y * W + x) * 4 + 4] = b"\xff\xff\xff\xff"
    return struct.pack(">II", W, H) + bytes(px)


class Program:
    def __init__(self, port=0, w=W, h=H):
        self.w, self.h = w, h
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", port))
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
            c.sendall(frame(False, self.w, self.h))
            pending = b""
            while True:
                d = c.recv(4096)
                if not d:
                    return
                self.got.append(d)
                pending += d
                *lines, pending = pending.split(b"\n")                  # a stream has no message edges: one line per click
                for line in lines:
                    p = line.decode("utf-8", "replace").split()
                    if len(p) == 3 and p[0] == "click" and BUTTON[0] <= int(p[1]) < BUTTON[2] and BUTTON[1] <= int(p[2]) < BUTTON[3]:
                        c.sendall(frame(True, self.w, self.h))
        except (OSError, ValueError):
            pass

    def stop(self):
        self.srv.close()
        for c in self.conns:
            c.close()


if __name__ == "__main__":
    import sys
    p = Program(int(sys.argv[1]))
    threading.Event().wait()
