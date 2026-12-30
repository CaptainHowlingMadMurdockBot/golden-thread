import base64
import collections
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys

_MAX_BYTES = 1024 * 1024
_MAX_ROWS = 200
_THUMB_MAX_BYTES = 32000            # one thumbnail file
_OLD_THUMB_MAX_BYTES = 80000        # the 420px RGB thumbnails gt made before were 66-72 KB
_OLD_THUMB_WIDTH = 420
_THUMB_BUDGET = 600 * 1024          # all thumbnails together, as data URIs, so the page answer stays under gt_ui's 1 MiB
_PNG = b"\x89PNG\r\n\x1a\n"
_SLUG = re.compile(r"vis-[a-z0-9][a-z0-9-]{0,60}")
_THUMB_SPAWNS = 3                   # thumbnail renders started per build() call
_PAGE_MAX_BYTES = 2 * 1024 * 1024   # a page larger than this is not compared with the shipped pages
_SAME_WORDS = 0.98                  # share of words in common that makes two pages the same visualization
_SAME_WORDS_TITLED = 0.5            # the same, when both pages also carry the same <title>
_SAME_WORDS_NAMED = 0.75            # the same, when the recorded render also has the shipped entry's exact title
_HTML_TITLE = re.compile(rb"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_WORD = re.compile(rb"[A-Za-z0-9_]+")


def _page_features(path):
    """What a page is compared by: {"digest", "title", "words", "count"} for a regular, non-link file of at most
    _PAGE_MAX_BYTES, else None. Never raises."""
    fd = None
    try:
        if not isinstance(path, str) or not path:
            return None
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        if not nofollow and stat.S_ISLNK(os.lstat(path).st_mode):
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0) | nofollow)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _PAGE_MAX_BYTES:
            return None
        chunks = []
        size = 0
        while size <= _PAGE_MAX_BYTES:
            chunk = os.read(fd, _PAGE_MAX_BYTES + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size > _PAGE_MAX_BYTES:
            return None
        data = b"".join(chunks)
        found = _HTML_TITLE.search(data)
        title = b" ".join(found.group(1).split()) if found else b""
        words = collections.Counter(_WORD.findall(data))
        return {"digest": hashlib.sha256(data).digest(), "title": title, "words": words,
                "count": sum(words.values())}
    except Exception:
        return None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _same_visualization(shipped, recorded, named=False):
    """True when two pages (their _page_features) are the same visualization: the same bytes, or nearly all words
    in common (a re-render, a slightly older version), or the same <title> and at least half the words in common.
    named: the recorded render is listed under the shipped entry's exact title, so most words in common
    (_SAME_WORDS_NAMED) is enough; a page of the same name with less in common is a different visualization.
    Never raises."""
    try:
        if not shipped or not recorded:
            return False
        if shipped["digest"] == recorded["digest"]:
            return True
        largest = max(shipped["count"], recorded["count"])
        if not largest or not min(shipped["count"], recorded["count"]):
            return False
        shared = sum((shipped["words"] & recorded["words"]).values()) / float(largest)
        if shared >= _SAME_WORDS:
            return True
        if named and shared >= _SAME_WORDS_NAMED:
            return True
        return bool(shipped["title"]) and shipped["title"] == recorded["title"] and shared >= _SAME_WORDS_TITLED
    except Exception:
        return False


def _spawn_thumb(html_path):
    """Start gt_vis_thumb.py detached; never waits for it. Never raises."""
    try:
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_vis_thumb.py")
        subprocess.Popen([sys.executable, script, html_path],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        pass


def _old_gt_thumb(path):
    """True only for a thumbnail gt made before the size cap went down: a regular, non-link file over
    _THUMB_MAX_BYTES and at most _OLD_THUMB_MAX_BYTES that starts as a 420px-wide 8-bit RGB PNG. Any other PNG may
    be the user's own picture. Never raises."""
    fd = None
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or not (_THUMB_MAX_BYTES < info.st_size <= _OLD_THUMB_MAX_BYTES):
            return False
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
                     | getattr(os, "O_NOFOLLOW", 0))
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not (_THUMB_MAX_BYTES < info.st_size <= _OLD_THUMB_MAX_BYTES):
            return False
        head = os.read(fd, 26)
        return (len(head) == 26 and head[:8] == _PNG and head[8:16] == b"\x00\x00\x00\rIHDR"
                and int.from_bytes(head[16:20], "big") == _OLD_THUMB_WIDTH and head[24] == 8 and head[25] == 2)
    except Exception:
        return False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _read_png(path):
    """-> "data:image/png;base64,..." for a regular, non-link PNG file of at most _THUMB_MAX_BYTES, else "". Never raises."""
    fd = None
    try:
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        if not nofollow and stat.S_ISLNK(os.lstat(path).st_mode):
            return ""
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0) | nofollow)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _THUMB_MAX_BYTES:
            return ""
        data = b""
        while len(data) <= _THUMB_MAX_BYTES:
            chunk = os.read(fd, _THUMB_MAX_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
        if len(data) > _THUMB_MAX_BYTES or data[:8] != _PNG:
            return ""
        return "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    except Exception:
        return ""
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _hidden(home):
    """Names of bundled visualizations the user removed (visualizations-hidden.json). Broken or missing -> none."""
    try:
        with open(os.path.join(home, ".claude", "golden-thread", "visualizations-hidden.json"), "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        return {name for name in loaded if isinstance(name, str)} if isinstance(loaded, list) else set()
    except Exception:
        return set()


def _shipped_rows(help_dir, hidden=()):
    """The visualizations gt ships (help_dir/vis-catalog.json): each with its page under /help/ and its thumbnail
    beside it. A name that is not vis-<slug> is skipped."""
    rows = []
    try:
        with open(os.path.join(help_dir, "vis-catalog.json"), "r", encoding="utf-8") as fh:
            items = json.load(fh).get("rows")
        for item in items if isinstance(items, list) else []:
            slug, title, created = item.get("slug"), item.get("title"), item.get("created")
            if not (isinstance(slug, str) and _SLUG.fullmatch(slug) and isinstance(title, str)
                    and isinstance(created, (int, float)) and not isinstance(created, bool)):
                continue
            if slug in hidden:
                continue
            if not os.path.isfile(os.path.join(help_dir, slug + ".html")):
                continue
            kind = item.get("kind")
            rows.append({"created": created, "kind": _clean(kind, 200) if isinstance(kind, str) else "walkthrough",
                         "title": _clean(title, 200), "project": None, "path": "Included with gt", "exists": True,
                         "open": "/help/" + slug + ".html", "_thumb_file": os.path.join(help_dir, slug + ".png"),
                         "_make_thumb": os.path.join(help_dir, slug + ".html")})
    except Exception:
        return []
    return rows


def _clean(value, limit):
    return "".join(char for char in value if char.isprintable())[:limit]


def _real_page(path):
    """The one real path of a page, so the same file reached two ways compares equal; "" when unknown. Never raises."""
    try:
        return os.path.normcase(os.path.realpath(path)) if isinstance(path, str) and path else ""
    except Exception:
        return ""


def _artifact_url(value):
    prefix = "https://claude.ai/artifact/"
    if not isinstance(value, str) or not value.startswith(prefix) or len(value) > 200:
        return None
    tail = value[len(prefix):]
    if not tail or not all(char.isascii() and char.isalnum() for char in tail):
        return None
    return value


def build(home, help_dir=None):
    rows_by_path = {}
    path = os.path.join(home, ".claude", "golden-thread", "visualizations.jsonl")
    fd = None
    try:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        if not nofollow and stat.S_ISLNK(os.lstat(path).st_mode):
            return {"schema": 1, "page": "visualizations", "rows": [], "total": 0}

        fd = os.open(path, flags | nofollow)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return {"schema": 1, "page": "visualizations", "rows": [], "total": 0}

        size = min(info.st_size, _MAX_BYTES)
        os.lseek(fd, max(0, info.st_size - size), os.SEEK_SET)
        chunks = []
        remaining = size
        while remaining:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if info.st_size > _MAX_BYTES:
            data = data.partition(b"\n")[2]

        for line in data.splitlines():
            try:
                item = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(item, dict):
                continue
            created = item.get("created")
            if isinstance(created, bool) or not isinstance(created, (int, float)):
                continue
            try:
                if not math.isfinite(created):
                    continue
            except (OverflowError, TypeError):
                continue
            kind = item.get("kind")
            title = item.get("title")
            item_path = item.get("path")
            if not all(isinstance(value, str) for value in (kind, title, item_path)):
                continue

            row = {
                "created": created,
                "kind": _clean(kind, 200),
                "title": _clean(title, 200),
                "project": _clean(item["project"], 200)
                if isinstance(item.get("project"), str)
                else None,
                "path": _clean(item_path, 1000),
                "exists": os.path.isfile(item_path),
            }
            url = _artifact_url(item.get("url"))
            if url:
                row["url"] = url
            previous = rows_by_path.get(item_path)
            if previous is None or created > previous["created"]:
                rows_by_path[item_path] = row
    except Exception:
        rows_by_path = {}
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    for item_path, row in rows_by_path.items():
        # a user's own render may have a PNG of the same name beside it (page.html -> page.png)
        row["_thumb_file"] = os.path.splitext(item_path)[0] + ".png"
        row["_page"] = item_path
        if row["exists"] and item_path.lower().endswith(".html"):
            row["_make_thumb"] = item_path
    rows = list(rows_by_path.values())
    shipped = _shipped_rows(help_dir, _hidden(home)) if help_dir else []
    real_pages = {id(row): _real_page(row.get("_page")) for row in rows} if shipped else {}
    features = {}

    def _features_of(row):
        key = id(row)
        if key not in features:
            features[key] = _page_features(row.get("_page")) if row.get("exists") else None
        return features[key]

    for shipped_row in shipped:
        # a log row is the shipped row's twin when it points at the shipped page itself, or its file is the same
        # visualization as the shipped page (identical, or a re-render or older version; under the shipped title a
        # looser likeness is enough), or it has the shipped title and its file cannot be compared (gone, unreadable,
        # too large). A row with the shipped title whose file is clearly another page stays: a different
        # visualization of the same name.
        target = _real_page(shipped_row.get("_make_thumb"))
        shipped_features = None
        shipped_read = False
        matching = []
        for row in rows:
            if target and real_pages.get(id(row)) == target:
                matching.append(row)
                continue
            same_title = row["title"] == shipped_row["title"]
            if not row.get("exists"):
                if same_title:
                    matching.append(row)
                continue
            if not shipped_read:
                shipped_features = _page_features(shipped_row.get("_make_thumb"))
                shipped_read = True
            row_features = _features_of(row)
            if not shipped_features or not row_features:
                if same_title:                                      # nothing to compare: the name decides
                    matching.append(row)
                continue
            if _same_visualization(shipped_features, row_features, named=same_title):
                matching.append(row)
        twins = {id(row) for row in matching}
        rows = [row for row in rows if id(row) not in twins]
        if "url" not in shipped_row:
            matching_with_url = [row for row in matching if "url" in row]
            if matching_with_url:
                newest = max(matching_with_url, key=lambda row: row["created"])
                shipped_row["url"] = newest["url"]
    rows += shipped
    rows.sort(key=lambda row: row["created"], reverse=True)
    total = len(rows)
    rows = rows[:_MAX_ROWS]
    used = 0
    spawned = 0
    for row in rows:                                                # newest first take the thumbnail budget
        file = row.pop("_thumb_file", None)
        make = row.pop("_make_thumb", None)
        row.pop("_page", None)
        if make and file and spawned < _THUMB_SPAWNS and (not os.path.exists(file) or _old_gt_thumb(file)):
            spawned += 1
            _spawn_thumb(make)
        thumb = _read_png(file) if file and used < _THUMB_BUDGET else ""
        if thumb and used + len(thumb) <= _THUMB_BUDGET:
            row["thumb"] = thumb
            used += len(thumb)
    return {
        "schema": 1,
        "page": "visualizations",
        "rows": rows,
        "total": total,
    }


def main():
    print(json.dumps(build(os.path.expanduser("~"), os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "help"))))


if __name__ == "__main__":
    main()
