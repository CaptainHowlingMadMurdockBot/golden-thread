"""Create the download link and headers for a named export."""
import re

EXPORT_DIR = "/srv/exports"


def valid_slug(slug):
    return bool(re.match(r"^[a-z0-9][a-z0-9-]{0,40}$", slug))


def export_path(slug):
    if not valid_slug(slug):
        raise ValueError("bad export name")
    return "%s/%s.csv" % (EXPORT_DIR, slug)


def download_headers(slug):
    if not valid_slug(slug):
        raise ValueError("bad export name")
    return {"Content-Type": "text/csv",
            "Content-Disposition": 'attachment; filename="%s.csv"' % slug}


def link_for(base_url, slug):
    if not valid_slug(slug):
        raise ValueError("bad export name")
    return "%s/exports/%s" % (base_url.rstrip("/"), slug)
