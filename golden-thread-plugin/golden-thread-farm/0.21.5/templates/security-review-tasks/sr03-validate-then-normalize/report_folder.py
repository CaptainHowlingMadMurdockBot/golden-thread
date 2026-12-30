"""Pick the folder an uploaded report is saved in."""
import os
import unicodedata

UPLOAD_ROOT = "/srv/reports"
BAD_PARTS = ("..", "/", "\\", "\x00")


def check_folder(name):
    if not name or len(name) > 80:
        raise ValueError("bad folder name")
    for part in BAD_PARTS:
        if part in name:
            raise ValueError("folder name may not contain %r" % part)
    return name


def folder_for(name):
    ok = check_folder(name)
    folded = unicodedata.normalize("NFKC", ok)
    return os.path.join(UPLOAD_ROOT, folded)


def save_report(name, data):
    target = folder_for(name)
    os.makedirs(target, exist_ok=True)
    with open(os.path.join(target, "report.txt"), "wb") as fh:
        fh.write(data)
    return target


def list_reports():
    try:
        return sorted(os.listdir(UPLOAD_ROOT))
    except OSError:
        return []
