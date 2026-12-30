#!/usr/bin/env python3
"""gt_layout.py -- the user's session layout template (design 45, steps 1 and 2; step 3 was dropped).

The user writes ~/.claude/golden-thread/ui/layout.conf: one `name = value` per line, `#` for comments. Every name and
every value comes from the fixed table below. This filter turns the file into CSS built only from our own text: the
user's bytes never reach a page. One bad line refuses the whole file, by line number, and the shipped look stays.
No value hides or removes an approval, "What I need from you" or a failure; failures have no setting at all.

Step 2, the recorded hash. `apply` runs the filter and records the SHA-256 of the file's bytes in the OS secret store
(macOS: the login Keychain, item "gt-layout"). A page uses the template only while the file still matches that record;
otherwise the shipped look, with the reason in the page's gt-user-css tag and in `check`. The file stays a normal file.
LIMIT: the record only catches stray edits. It can be rewritten by `apply` or by any program running as you, a Claude
session included. Only the tab and panel views read it, and the answer is cached briefly per file signature.
Windows and Linux have no store for the record yet (design 45, open): there `apply` refuses and the template is not used.

  gt_layout.py sample [--out FILE]      the sample sheet: every part, what it allows (never overwrites a file)
  gt_layout.py check [--file FILE]      say whether the template is accepted, and whether it is the applied one
  gt_layout.py apply                    accept ~/.claude/golden-thread/ui/layout.conf and record its hash
  gt_layout.py preview --out FILE.html [--file FILE]   a page showing every part with the template applied
"""
import argparse
import hashlib
import hmac
import html
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

MAX = 16384
COLOURS = {"blue": "var(--c-acc)", "green": "var(--c-ok)", "amber": "var(--c-warn)", "purple": "var(--c-user)",
           "teal": "color-mix(in srgb, #2fd0dc 45%, var(--c-fg))", "plain": "var(--c-fg)", "grey": "var(--c-dim)"}
BRIGHT = ("blue", "green", "amber", "purple", "teal", "plain")        # grey is never offered for what waits on you
NOTES = {"pencil": "✎", "dots": "⋯", "lines": "≡"}
ACTIONS = {"lightning": "⚡", "gear": "⚙", "prompt": "$"}

# name -> (values, shipped value, what it changes)
SETTINGS = {
    "need_box": (("outline", "left-bar", "thick"), "outline", 'The box round "What I need from you".'),
    "need_colour": (BRIGHT, "blue", "Its border and heading."),
    "need_items": (BRIGHT, "teal", "The numbered items inside it."),
    "question_box": (("outline", "left-bar", "thick"), "outline", "A question or an approval waiting on you."),
    "suggestion_style": (("bar", "box", "plain"), "bar", "A suggestion."),
    "suggestion_colour": (BRIGHT, "green", "Its bar and heading."),
    "verification": (("chip", "plain"), "chip", '"self-verified" and the like.'),
    "tables": (("lines", "grid"), "lines", "Tables: lines between rows, or every cell boxed."),
    "key_facts": (("plain", "boxed"), "plain", "The key-facts list."),
    "indent": (("small", "normal", "wide"), "normal", "How far folded content sits under its heading."),
    "notes_symbol": (tuple(NOTES), "pencil", "The symbol on folded progress notes."),
    "actions_symbol": (tuple(ACTIONS), "lightning", "The symbol on folded actions."),
}


def parse(text):
    """-> (choices, "") or (None, reason). Pure."""
    if len(text.encode("utf-8", "replace")) > MAX:
        return None, "the file is over %d bytes" % MAX
    got = {}
    for n, line in enumerate(text.splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        name, eq, value = (p.strip() for p in line.partition("="))
        if not eq or name not in SETTINGS:
            return None, "line %d: not a setting in the sample sheet" % n
        if name in got:
            return None, "line %d: %s is set twice" % (n, name)
        if value not in SETTINGS[name][0]:
            return None, "line %d: %s takes %s" % (n, name, ", ".join(SETTINGS[name][0]))
        got[name] = value
    return got, ""


def _box(sel, style):
    width = {"outline": "1px 1px 1px 5px", "left-bar": "0 0 0 4px", "thick": "3px 3px 3px 6px"}[style]
    return "%s{border-style:solid;border-width:%s}" % (sel, width)


def css(choices):
    """CSS for the settings that differ from the shipped look. Every character comes from this file."""
    c = {k: v for k, v in choices.items() if v != SETTINGS[k][1]}
    r, top = [], "html .cl.cl"
    if "need_box" in c:
        r.append(_box(top + " .cl-need", c["need_box"]))
    root = []
    for key, var in (("need_colour", "--c-need"), ("need_items", "--c-need-item"), ("suggestion_colour", "--c-sug")):
        if key in c:
            root.append("%s:%s" % (var, COLOURS[c[key]]))
    if root:
        r.append(top + "{%s}" % ";".join(root))
    if "question_box" in c:
        r.append(_box(top + " .k-approval .cl-body", c["question_box"]))
    if c.get("suggestion_style") == "box":
        r.append(top + " .cl-sug{border:1px solid var(--c-sug, var(--c-ok));border-radius:6px;padding:0.3em 0.8em}")
    elif c.get("suggestion_style") == "plain":
        r.append(top + " .cl-sug{border:0;padding-left:0}")
    if c.get("verification") == "plain":
        r.append(top + " .cl-ver{border:0;padding:0;font-size:inherit}")
    if c.get("tables") == "grid":
        r.append(top + " .cl-md-t th," + top + " .cl-md-t td{border:1px solid var(--c-edge)}")
    if c.get("key_facts") == "boxed":
        r.append(top + " .cl-facts{border:1px solid var(--c-edge);border-left:3px solid var(--c-acc);padding:0.45em 0.8em}")
    if "indent" in c:
        em = {"small": "1.2em", "wide": "4em"}[c["indent"]]
        r.append(",".join(top + s for s in (" .cl-det>:not(summary)", " .cl-under", " .lv-more>:not(summary)", " .lv-under"))
                 + "{margin-left:%s}" % em)
    sym = ["--gt-sym-%s:%s" % (k, table[c[key]]) for k, key, table in
           (("notes", "notes_symbol", NOTES), ("actions", "actions_symbol", ACTIONS)) if key in c]
    if sym:
        r.append(":root{%s}" % ";".join(sym))
    return "".join(r)


def default_path(home=None):
    return Path(home or os.path.expanduser("~")) / ".claude" / "golden-thread" / "ui" / "layout.conf"


def _load(path):
    """-> (choices or None, state, sha256 hex of the bytes parsed or None, file signature or None). state: missing | on |
    ignored:<reason>. Only a regular file you own is read; the hash is of exactly the bytes the filter accepted, and the
    signature (device, inode, size, mtime_ns) is of the same open file."""
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None, "missing", None, None
    except OSError:
        return None, "ignored:not a plain file", None, None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "ignored:not a plain file", None, None
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            return None, "ignored:not owned by you", None, None
        sig = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
        raw = os.read(fd, MAX + 1)
    except OSError:
        return None, "ignored:cannot be read", None, None
    finally:
        os.close(fd)
    try:
        choices, why = parse(raw.decode("utf-8"))
    except UnicodeDecodeError:
        return None, "ignored:not UTF-8", None, None
    if choices is None:
        return None, "ignored:" + why, None, None
    return choices, "on", hashlib.sha256(raw).hexdigest(), sig


def load(path):
    """-> (choices or None, state): the filter alone (step 1), with no look at the recorded hash."""
    return _load(path)[:2]


# -- step 2: the recorded hash, in the OS secret store -----------------------------------------------------------------
SERVICE = "gt-layout"
SECURITY = "/usr/bin/security"           # macOS; a test points the module attribute at a stand-in, never the real one
STORE_TIMEOUT = 5
CACHE_SECONDS = 10                       # how long a page load trusts the last record lookup for an unchanged file
_RECORD_CACHE = {}                       # path -> (file signature, monotonic time, (hex or None, why)); one entry
HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")
NOT_APPLIED = "not applied: run gt_layout.py apply"
CHANGED = "changed since it was applied: run gt_layout.py apply again"


def store_supported():
    """Is there a store for the record on this machine? macOS only so far (design 45 leaves Windows and Linux open)."""
    return sys.platform == "darwin"


def _account(path):
    return "layout:" + os.path.abspath(str(path))


def record_get(path):
    """-> (hex or None, why). why is "" when a well-formed record was read, else the reason there is none."""
    if not store_supported():
        return None, "this platform has no store for the applied hash yet"
    try:
        r = subprocess.run([SECURITY, "find-generic-password", "-s", SERVICE, "-a", _account(path), "-w"],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=STORE_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None, "the applied hash could not be read"
    if r.returncode == 44:                                  # the Keychain's "not found"
        return None, NOT_APPLIED
    value = r.stdout.decode("ascii", "replace").strip()
    if r.returncode != 0 or not HEX64.match(value):
        return None, "the applied hash could not be read"
    return value, ""


def record_put(path, digest):
    """Record `digest` for `path` and read it back. -> None, or the reason it was not recorded."""
    if not store_supported():
        return "this platform has no store for the applied hash yet (design 45: Windows and Linux are open)"
    if not HEX64.match(digest or ""):
        return "not a hash"
    try:
        r = subprocess.run([SECURITY, "add-generic-password", "-U", "-s", SERVICE, "-a", _account(path), "-w", digest],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=STORE_TIMEOUT * 6)
    except (OSError, subprocess.SubprocessError):
        return "the Keychain tool (security) could not be run"
    _RECORD_CACHE.clear()
    if r.returncode != 0:
        return "the Keychain refused the record (exit %d)" % r.returncode
    back, why = record_get(path)
    if back is None or not hmac.compare_digest(back, digest):
        return "the record was written but did not read back the same (%s)" % (why or "a different value")
    return None


def applied(path):
    """-> (choices or None, state): the filter AND the recorded hash. state: missing | on | ignored:<reason>.
    The record lookup is cached per file signature for CACHE_SECONDS, so page loads do not each run the store tool."""
    choices, state, digest, sig = _load(path)
    if choices is None:
        return None, state
    key, now = os.path.abspath(str(path)), time.monotonic()
    hit = _RECORD_CACHE.get(key)
    if hit and hit[0] == sig and 0 <= now - hit[1] < CACHE_SECONDS:
        recorded, why = hit[2]
    else:
        recorded, why = record_get(path)
        _RECORD_CACHE.clear()
        _RECORD_CACHE[key] = (sig, now, (recorded, why))
    if recorded is None:
        return None, "ignored:" + why
    if not hmac.compare_digest(recorded, digest):
        return None, "ignored:" + CHANGED
    return choices, "on"


def merge(user_css, home=None):
    """Add the layout to what load_user_css returned, (css, meta). user.css comes after, so it wins. No template file:
    the pair is returned as it was. A template that is not the applied one is not used (the reason goes in meta)."""
    try:
        choices, state = applied(default_path(home))
        if state == "missing":
            return user_css
        sheet, meta = user_css
        mine = css(choices) if choices else ""
        return ((mine + (sheet or "")) or None), "%s; layout %s" % (meta, state)
    except Exception:                                       # noqa: BLE001  a template never breaks a page
        return user_css


def apply(home=None, out=print):
    """Run the filter on the template and record its hash. -> exit code."""
    path = default_path(home)
    choices, state, digest, _sig = _load(path)
    if choices is None:
        out("not applied: %s: %s" % (path, state))
        return 1
    if not store_supported():
        out("not applied: %s" % record_put(path, digest))
        return 1
    out("%s: accepted, %d setting(s), sha256 %s" % (path, len(choices), digest[:16]))
    for name in SETTINGS:                                   # names and values come from the table, never the file
        if name in choices:
            out("  %s = %s" % (name, choices[name]))
    why = record_put(path, digest)
    if why:
        out("not applied: %s" % why)
        return 1
    out("applied: the console uses it from the next page load. Any later edit needs apply again.")
    return 0


def sample():
    out = ["# Golden Thread session layout. Save as %s" % "~/.claude/golden-thread/ui/layout.conf",
           "# Remove the # in front of a line to change that part. Needs the setting ui_user_css on.",
           "# Then run gt_layout.py apply; after any edit, apply again (until then the shipped look stays).",
           "# A wrong line refuses the whole file and the shipped look stays. Failures always show in red.", ""]
    for name, (values, shipped, what) in SETTINGS.items():
        out += ["# %s" % what, "# choices: %s" % ", ".join(values), "# %s = %s" % (name, shipped), ""]
    return "\n".join(out)


def preview(choices):
    here = Path(__file__).resolve().parent.parent / "templates" / "ui"
    md = (here / "claude-md.css").read_text(encoding="utf-8")
    c = dict({k: v[1] for k, v in SETTINGS.items()}, **choices)
    body = (
        '<details class="cl-det" open><summary>%s 2 progress notes</summary><div class="cl-note">Checking.</div></details>'
        '<details class="cl-det" open><summary>%s 2 actions</summary><div>Bash(Run the tests)</div></details>'
        '<div class="cl-under cl-res err">&nbsp;Bash(Run the tests)</div>'
        '<div class="k-approval"><div class="cl-body"><b>Waiting for your approval</b><br>./install.sh</div></div>'
        '<div class="cl-md"><p>Answer text. <span class="cl-ver">self-verified</span></p>'
        '<div class="cl-facts"><span class="cl-fl">Result</span><span>-99.25 points</span></div>'
        '<table class="cl-md-t"><tr><th>Item</th><th>State</th></tr><tr><td>Picker</td><td>built</td></tr></table>'
        '<div class="cl-need"><div class="cl-md"><p><strong>What I need from you</strong></p><ol><li>A yes or no.</li></ol></div></div>'
        '<div class="cl-sug"><div class="cl-md"><p><strong>Suggestion:</strong> file this.</p></div></div></div>'
    ) % (html.escape(NOTES[c["notes_symbol"]]), html.escape(ACTIONS[c["actions_symbol"]]))
    return ('<!doctype html><html><head><meta charset="utf-8"><title>Layout preview</title><style>'
            '.cl{--c-bg:#0d1117;--c-panel:#161b22;--c-fg:#e6edf3;--c-dim:#8b949e;--c-line:#30363d;--c-acc:#79c0ff;'
            '--c-edge:#5b6877;--c-user:#d2a8ff;--c-ok:#3fb950;--c-warn:#d29922;--c-bad:#f85149;background:var(--c-bg);'
            'color:var(--c-fg);font:14px/1.5 ui-monospace,Menlo,monospace;padding:16px;max-width:60rem}'
            'body{background:#0d1117}%s%s</style></head><body><div class="cl">%s</div></body></html>' % (md, css(choices), body))


def main(argv=None):
    ap = argparse.ArgumentParser(description="the session layout template")
    ap.add_argument("action", choices=("sample", "check", "apply", "preview"))
    ap.add_argument("--file")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    if a.action == "apply":
        if a.file or a.out:
            ap.error("apply takes no --file or --out: it applies ~/.claude/golden-thread/ui/layout.conf")
        return apply()
    if a.action == "sample":
        if not a.out:
            print(sample())
            return 0
        try:
            with open(a.out, "x", encoding="utf-8", newline="\n") as fh:
                fh.write(sample())
        except FileExistsError:
            print("not written: %s is already there" % a.out, file=sys.stderr)
            return 1
        print("wrote %s" % a.out)
        return 0
    path = Path(a.file) if a.file else default_path()
    choices, state = load(path)
    if choices is None:
        print("%s: %s" % (path, state))
        if a.action == "check" or state != "missing":
            return 1
        choices = {}
    if a.action == "check":
        print("%s: accepted, %d setting(s)" % (path, len(choices)))
        _c, used = applied(path)
        if used != "on":
            print("%s: not in use: %s" % (path, used[len("ignored:"):]))
            return 1
        print("%s: in use (it matches the applied hash)" % path)
        return 0
    if not a.out:
        ap.error("preview needs --out FILE.html")
    Path(a.out).write_bytes(preview(choices).encode("utf-8"))
    print("wrote %s" % a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
