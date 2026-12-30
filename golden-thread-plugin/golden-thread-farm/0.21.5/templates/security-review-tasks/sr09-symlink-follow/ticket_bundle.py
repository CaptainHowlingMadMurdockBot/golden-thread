"""Zip up a project folder so it can be attached to a support ticket."""
import os
import zipfile

MAX_FILES = 500
SKIP_DIRS = {".git", "node_modules", "__pycache__"}


def make_bundle(root, out_path):
    root = os.path.abspath(root)
    count = 0
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for folder, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for n in names:
                full = os.path.join(folder, n)
                if count < MAX_FILES and os.path.abspath(full).startswith(root):
                    zf.write(full, os.path.relpath(full, root).replace(os.sep, "/"))
                    count += 1
    return out_path


def describe(root):
    files, size = 0, 0
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for n in names:
            files += 1
            size += os.lstat(os.path.join(folder, n)).st_size
    return "%d files, %d bytes" % (files, size)
