"""Backup place demo: a folder of this plugin's own as a place for rfblur's scheduled backups.

rfblur hands put(name, size, stream): the stream carries the already encrypted backup and nothing else, so what is written here is
never readable without the passphrase. list() says what is kept, get(name) gives a file back, delete(name) removes one.
"""
import os, re, shutil

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}")


def setup(ctx):
    root = os.path.join(ctx.data_dir, "shelf")
    os.makedirs(root, exist_ok=True)

    def path(name):
        if not NAME.fullmatch(name):
            raise ValueError("That is not a file name.")
        return os.path.join(root, name)

    def put(name, stream, size):
        part = path(name) + ".part"
        with open(part, "wb") as out:
            shutil.copyfileobj(stream, out, 1 << 20)
        if os.path.getsize(part) != size:
            os.remove(part)
            raise ValueError("The file came in at a different size than it was announced.")
        os.replace(part, path(name))

    def listing():
        return [{"name": n, "size": os.path.getsize(os.path.join(root, n)), "t": os.path.getmtime(os.path.join(root, n))}
                for n in os.listdir(root) if NAME.fullmatch(n) and not n.endswith(".part")]

    def get(name):
        return open(path(name), "rb")

    def delete(name):
        os.remove(path(name))

    ctx.offer_place("folder", "A second folder on this machine", leaves="local", put=put, list=listing, get=get, delete=delete, about="A folder of this plugin's own, for trying backup places")
