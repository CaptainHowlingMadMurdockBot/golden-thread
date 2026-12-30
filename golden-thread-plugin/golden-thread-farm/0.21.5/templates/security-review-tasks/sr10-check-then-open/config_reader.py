"""Read a user-supplied config file, refusing anything too big or not a plain file."""
import os
import stat

MAX_BYTES = 64 * 1024


def read_config(path):
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("%s is not a regular file" % path)
    if info.st_size > MAX_BYTES:
        raise ValueError("%s is too big" % path)
    with open(path, "rb") as fh:
        return fh.read()


def load_settings(path):
    raw = read_config(path)
    out = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        if "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            out[key.strip()] = value.strip()
    return out


def setting(path, key, default=None):
    return load_settings(path).get(key, default)
