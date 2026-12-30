#!/usr/bin/env python3
"""gt_farm_table_write.py -- the one way a gt-farm tool changes the farm service table (gt-farm 0.21.5). Standard library
only, plus gt core's gt_grant and gt_integrity, loaded from gt core's scripts folder.

    gt_farm_table_write.py apply --vault DIR --services FILE --proposal FILE [--base-sha256 HEX]
    gt_farm_table_write.py set-approval --vault DIR --services FILE --engine NAME [--mode each|window|off]
                                        [--minutes N] [--bytes N]
    gt_farm_table_write.py set-trust --vault DIR --services FILE --engine NAME --trusted yes|no
    gt_farm_table_write.py set-cells --vault DIR --services FILE --engine NAME [--maker WORD]
                                     [--strength small|mid|top] [--trusted yes|no] [--cleared L0|L1|L2|L3]
    gt_farm_table_write.py set-cells --vault DIR --services FILE --rows FILE

OWNER STAMP (design 21, 2026-11-23). Every write records the sha256 of the bytes written in
~/.claude/golden-thread/farm/table-stamps.json (mode 600). A hosted row's approval cells (approval, window_minutes,
window_bytes; gt_farm_hostgate) are honoured only while the table holds those bytes, so they are set only through this
path; `set-approval` edits those cells for one engine and asks the same way. `set-trust` sets one row's
`secrets_trust` cell (local or hosted; gt_farm_hostgate.engine_trusted), honoured the same way: the engines the owner
trusts with a packet the secrets scan flagged only with a vague match (owner decision 2026-11-29).

WHICH FILES. The stamp also records ("sets") the override confirmed with each table. Nothing in a table is honoured
while that override is missing or this machine's override has another name (its name holds the host name), so losing it
cannot bring back what the shared table says. After a real host rename: rename farm-services.<old>.md to
farm-services.<new>.md and `apply` the new file (set-cells and set-trust print that command); or, to do without the
override, remove it and `apply` the shared table, which says what is being forgotten. ONLY `apply` forgets or replaces
the override on record: every other write keeps it. A stamp written before the record
existed is not enough either: `apply` the table once.

MARKS (dart-definition.md B1, B3, B4, B5). `set-cells` sets the cells `maker`, `strength`, `trusted` and `cleared` (the
highest data level, never above L3) on one row, or on every row a rows file names, adding a missing column (empty in
every other row, which reads as untrusted). EVERY write, by any command, names each row that becomes `trusted: yes` or
gets a higher `cleared` than the last owner-written version, or every such mark when the table was changed outside this
tool (policy_lines). A rows file holds one engine a line, `NAME column=value ...`, quoted as in a shell, `#` starting a
comment. As set-trust: only the configured table, never one changed outside this tool, a row of
this machine's override written there (rows in both files: one confirmation for each file). One bad value or name and
nothing is written. `trusted` is not `secrets_trust`, which set-cells never touches.

WHERE THIS MACHINE CAN SIGN (owner 2026-11-30; gt_farm_hostgate.signing_machine) trust and clearance are read from the
signed farm manifest only, so set-trust, and set-cells of `trusted` or `cleared`, are refused: a cell written here
would look like a mark, or a withdrawal, and change nothing. maker and strength are written as ever.

WHY. A row of the service table names the key file a request is signed with and the host it goes to, so whoever can
rewrite a row can send a key anywhere (hosted vault answers, finding F14). The vault write queue therefore refuses the
table (gt_vault_manifest.farm_services_refusal): a steered session cannot reach it through the queue. The farm tools
that add or change a row (gt_farm_models.py, gt_farm_hosted_setup.py, the Farming page's wizard) use this module
instead, and it writes ONLY while a person is there:

  1. stdin and stderr are a terminal, the code shown on /dev/tty is typed back, and gt unlock's fresh factor confirms
     (gt_grant.person_check, imported, not copied);
  2. before that, the owner is shown every changed line of the table: each row as its key reference (key_file), base_url,
     model and every other non-empty cell, before and after, every character outside printable ASCII escaped
     (gt_integrity.farm_escape), so a hidden character cannot pass for a host;
  3. the previous file is kept first as a dated backup (mode 600, under ~/.claude/golden-thread/farm/table-backups);
  4. the new file is written atomically, directly into the vault (not through the queue): a temp file created with
     O_EXCL and O_NOFOLLOW, mode 600, fsync, then rename. A table that is a symbolic link, sits under one inside the
     vault, has a second hard link, or is outside the vault is refused.

With no person present (no terminal, a wrong code, gt unlock refusing) NOTHING is written and the exact command to run
in the owner's own terminal is printed. A tool that cannot be run again as it was (the Farming page) stages the whole
new file as a proposal (mode 600, under ~/.claude/golden-thread/farm/table-proposals) and hands over the `apply`
command above; `apply` shows the owner the same before/after and asks the same way. A proposal changes nothing by
itself: it is only what `apply` shows and the owner confirms. LIMIT (as gt_grant's): the typed code is a speed bump
that a program driving a pseudo-terminal can pass; only gt unlock's enrolled factor proves a person.
Exit: 0 written (or already as asked) | 1 refused | 2 usage.
"""
import argparse
import difflib
import hashlib
import os
import re
import secrets
import shlex
import stat
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module

gt_farm_env.enter(__name__)
import gt_farm_levels as LV  # noqa: E402 -- standard library only; the one list of data levels

MAX_BYTES = 1024 * 1024                  # a service table is a few KB; anything bigger is not one
MAX_CHANGED_LINES = 200                  # more than this is not one tool's row edit: nothing is shown half, nothing written
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
O_BINARY = getattr(os, "O_BINARY", 0)

# the codes a caller can branch on
NO_PERSON, NOT_CONFIRMED, LINK_REFUSED, OUTSIDE_VAULT, TABLE_CHANGED, UNREADABLE, TOO_LARGE, WRITE_FAILED = (
    "no-person", "not-confirmed", "link-refused", "outside-vault", "table-changed", "unreadable", "too-large",
    "write-failed")
NOT_CONFIGURED = "not-the-configured-table"
SIGNED_MARKS = "signed-marks"               # this machine signs: no trust cell is written (owner 2026-11-30)
CLEARANCES = LV.CLEARANCES                              # what `cleared` may hold: no clearance opens L4 to L6


class Unavailable(RuntimeError):
    """gt core's person check or renderer could not be loaded: fail closed."""


# ------------------------------------------------------------------------------------------------ gt core
def core_dir():
    """-> gt core's scripts folder (the farm's own locator), appended to sys.path (never put first)."""
    import gt_farm_send as FS
    d = FS.core_scripts_dir()
    if not d:
        raise Unavailable("gt core's scripts were not found")
    if d not in sys.path:
        sys.path.append(d)
    return d


def _load(name):
    import importlib
    core_dir()
    try:
        return importlib.import_module(name)
    except Exception as e:                                  # noqa: BLE001 -- fail closed, say which
        raise Unavailable("%s could not be loaded (%s)" % (name, type(e).__name__))


def is_service_table(vault, rel):
    """True when the vault write queue would refuse `rel` (vault-relative) as the farm service table or one of its
    overrides (gt_vault_manifest.farm_services_refusal, the queue's own test). Fails closed: when that cannot be
    decided the answer is True, so a table is never sent through the queue by mistake."""
    try:
        VM = _load("gt_vault_manifest")
        parts = VM.split_rel(str(rel).replace(os.sep, "/"))
        return VM.farm_services_refusal(os.path.abspath(os.path.expanduser(str(vault))), parts,
                                        VM.resolved_parts(vault, parts)) is not None
    except Exception:                                       # noqa: BLE001 -- undecidable means "a table"
        return True


def person_present():
    """True when stdin and stderr are a person's terminal (the first thing gt_grant.person_check asks)."""
    try:
        tty = _load("gt_tty")
        return bool(tty.has_terminal(sys.stdin) and tty.has_terminal(sys.stderr))
    except Unavailable:
        return False


def person_check(reason):
    """-> None when the person is there and confirmed, else the refusal text. gt_grant.person_check as it is: the typed
    code, then gt unlock. If it cannot be loaded, that is a refusal."""
    try:
        return _load("gt_grant").person_check(reason)
    except Unavailable as e:
        return "refused: gt's person check is not available (%s); nothing changed." % e


def escape(s):
    """gt_integrity.farm_escape (printable ASCII only). Fails closed: if it cannot be loaded nothing is shown."""
    return _load("gt_integrity").farm_escape(s)


def printable(text):
    """True when `text` is all printable ASCII (a command the owner is asked to run must not hide anything)."""
    return all(0x20 <= ord(c) <= 0x7E for c in text)


# ------------------------------------------------------------------------------------------------ the file
def _inside(vault, services):
    """-> the services path as spelled when it lies inside the vault (as spelled or by the vault's real path), plus the
    base it was found under; else None."""
    s = os.path.abspath(os.path.expanduser(services))
    for b in dict.fromkeys((os.path.abspath(os.path.expanduser(vault)), os.path.realpath(os.path.expanduser(vault)))):
        if s.startswith(b.rstrip(os.sep) + os.sep):
            return s, b
    return None


def table_problem(vault, services):
    """-> (code, plain words) when `services` may not be written, else None: inside the vault, no component below the
    vault root a symbolic link, the file regular with one link."""
    found = _inside(vault, services)
    if found is None:
        return OUTSIDE_VAULT, "the service table is outside the vault; this writes only inside it"
    s, base = found
    cur = base
    parts = os.path.relpath(s, base).split(os.sep)
    for i, part in enumerate(parts):
        cur = os.path.join(cur, part)
        try:
            st = os.lstat(cur)
        except OSError:
            return UNREADABLE, "the service table cannot be read (%s)" % ("it is not there" if i == len(parts) - 1
                                                                          else "a folder on its path is missing")
        if stat.S_ISLNK(st.st_mode):
            return LINK_REFUSED, "the service table path goes through a symbolic link, so it is not written"
        if i < len(parts) - 1:
            if not stat.S_ISDIR(st.st_mode):
                return UNREADABLE, "a folder on the service table's path is not a folder"
        else:
            if not stat.S_ISREG(st.st_mode):
                return UNREADABLE, "the service table is not a regular file"
            if st.st_nlink != 1:
                return LINK_REFUSED, "the service table has another hard link, so it is not written"
    return None


def read_table(path):
    """-> (text, raw bytes, (dev, ino)) of the regular, unlinked, single-link file; raises OSError / ValueError."""
    fd = os.open(path, os.O_RDONLY | O_NOFOLLOW | O_BINARY)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ValueError("not a regular single-link file")
        if st.st_size > MAX_BYTES:
            raise ValueError("too large")
        raw = b""
        while len(raw) <= MAX_BYTES:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            raw += chunk
    finally:
        os.close(fd)
    if len(raw) > MAX_BYTES:
        raise ValueError("too large")
    text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    return text, raw, (st.st_dev, st.st_ino)


def _private_dir(*parts):
    """A folder under ~/.claude/golden-thread/farm, mode 700, never a symbolic link."""
    d = os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm", *parts)
    os.makedirs(d, mode=0o700, exist_ok=True)
    st = os.lstat(d)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise OSError("%s is not a real folder" % d)
    if os.name != "nt" and st.st_uid != os.getuid():
        raise OSError("%s is not yours" % d)
    if os.name != "nt" and stat.S_IMODE(st.st_mode) & 0o077:
        os.chmod(d, 0o700)
    return d


def _create_exclusive(directory, names, data):
    """Write `data` to the first name in `names` that does not exist: O_EXCL, O_NOFOLLOW, mode 600, fsync. -> the path."""
    for n in names:
        p = os.path.join(directory, n)
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW | O_BINARY, 0o600)
        except FileExistsError:
            continue
        try:
            if os.name != "nt":
                os.fchmod(fd, 0o600)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            try:
                os.unlink(p)
            except OSError:
                pass
            raise
        os.close(fd)
        return p
    raise OSError("no free file name in %s" % directory)


def backup_previous(path, raw):
    """Keep the file being replaced: mode 600, dated, outside the vault. -> the backup's path."""
    d = _private_dir("table-backups")
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    base = os.path.basename(path)
    return _create_exclusive(d, ["%s.%s.bak" % (base, stamp)] + ["%s.%s-%d.bak" % (base, stamp, i) for i in range(1, 100)],
                             raw)


def atomic_replace(path, data):
    """A temp file beside `path` (O_EXCL, O_NOFOLLOW, mode 600, fsync), then rename over it."""
    d, n = os.path.split(path)
    tmp = _create_exclusive(d, [".%s.%s.tmp" % (n, secrets.token_hex(6)) for _ in range(20)], data)
    try:
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if os.name != "nt":
        try:
            dfd = os.open(d, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass


# ------------------------------------------------------------------------------------------------ what the owner sees
def _cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _header(text):
    lines = text.split("\n")
    for i, l in enumerate(lines):
        if re.match(r"\|\s*name\s*\|", l):
            return i, _cells(l)
    return None, []


def _row_words(line, cols):
    """One table row as the owner reads it: name, key reference, base_url, model, then every other non-empty cell. Every
    value is escaped; nothing is cut short."""
    cells = _cells(line)
    by = {}
    extras = []
    for i, c in enumerate(cells):
        col = cols[i] if i < len(cols) else "column %d" % (i + 1)
        if col in ("name", "key_file", "base_url", "model") and col not in by:
            by[col] = c
        elif c != "":
            extras.append("%s=%s" % (escape(col), escape(c)))
    show = lambda k: escape(by[k]) if by.get(k) else ("(empty)" if k in by else "(no %s column)" % k)   # noqa: E731
    return ["name: %s" % show("name"), "  key reference (key_file): %s" % show("key_file"),
            "  base_url: %s" % show("base_url"), "  model: %s" % show("model"),
            "  other cells: %s" % ("; ".join(extras) if extras else "(none)")]


def describe_changes(old, new):
    """-> (lines to show, number of changed lines). Rows of the table are shown as words, every other changed line as
    the escaped line itself; the header and separator lines count as lines."""
    a, b = old.split("\n"), new.split("\n")
    hi_a, cols_a = _header(old)
    hi_b, cols_b = _header(new)
    out, changed = [], 0

    def one(side, line, idx, hi, cols):
        if hi is not None and idx > hi + 1 and line.lstrip().startswith("|"):
            return ["  %s row  %s" % (side, _row_words(line, cols)[0])] + ["      " + x for x in _row_words(line, cols)[1:]]
        return ["  %s line %s" % (side, escape(line))]

    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        changed += max(i2 - i1, j2 - j1)
        for k in range(i1, i2):
            out += one("BEFORE", a[k], k, hi_a, cols_a)
        for k in range(j1, j2):
            out += one("AFTER ", b[k], k, hi_b, cols_b)
        out.append("")
    return out, changed


# ------------------------------------------------------------------------------------------------ the write
def merged_rows(path, new_text=None, held=None):
    """-> {name: row} as the farm will read them once `new_text` is in `path` (None: as the files are now): the
    configured table merged with this machine's override, the override's row winning. Raises SystemExit or ValueError
    when a table cannot be parsed (a column named twice), OSError when one cannot be read. `held` {file key: text}:
    texts already read, used in place of the files (one that is not held is not there)."""
    import gt_farm_send as FS
    key = lambda p: os.path.normcase(os.path.realpath(p))     # noqa: E731

    def rows(p, text=None):
        if text is None and held is not None:
            text = held.get(key(p))
            if text is None:
                return []
        if text is None:
            if not os.path.isfile(p):
                return []
            text = read_table(p)[0]
        return FS.parse_table_text(text, p)
    conf = FS.services_path(None, FS.vault_path())
    if conf and key(path) == key(conf):
        base, over = rows(path, new_text), rows(FS.override_path(conf))
    elif conf and key(path) == key(FS.override_path(conf)):
        base, over = rows(conf), rows(path, new_text)
    else:
        base, over = rows(path, new_text), []
    merged = {r["name"]: r for r in base}
    merged.update({r["name"]: r for r in over})
    return merged


def trust_lines(path, new_text):
    """-> the lines every write shows about trust (gt_farm_hostgate.row_trusted): every engine trusted after the write.
    When the table (and this machine's override) still hold the bytes this tool last wrote, so what is trusted now is
    known, also, apart, the engines this write newly trusts and the ones that stay trusted while their address, model,
    connection, op or transport changes. Otherwise nothing is honoured now, so no delta is worked out (the current
    file is not even parsed, so a table with a doubled column can be repaired): every engine listed becomes trusted
    by this write. The `trusted` / `cleared` marks (policy_lines) and the looser approval settings (approval_lines)
    follow the same way."""
    import gt_farm_hostgate as HG
    import gt_farm_send as FS
    after = merged_rows(path, new_text)
    unread = (["", "This machine can sign: trust is read from the signed farm manifest only, never from the cells named "
                   "below."] if HG.signing_machine() else [])
    now = {n for n, r in after.items() if HG.row_trusted(r)}
    say = lambda names: ", ".join(escape(n) for n in sorted(names)) or "none"     # noqa: E731
    out = unread + ["", "Engines marked trusted with a packet only a vague secrets-scan match flagged (only a local one is "
                        "ever sent it), after this write: %s" % say(now)]
    before = own = None
    try:                                    # "before" counts by the readers' own rule, over the bytes that rule read
        _rows, stale, texts = HG.read_table_set(_base_of(path))
        if not stale:
            held = {HG.stamp_key(p): t for p, t in texts.items()}
            before, own = merged_rows(path, held=held), _by_name(held.get(HG.stamp_key(path), ""), path)
    except (SystemExit, ValueError, OSError):
        before = own = None
    rows = (path, before, after, own, _by_name(new_text, path))
    marks = policy_lines(*rows) + approval_lines(*rows)
    if before is None:
        return out + ["  this table was not last written here, so nothing in it is trusted now: every engine listed "
                      "above becomes trusted by this write"] + marks
    was = {n for n, r in before.items() if HG.row_trusted(r)}
    moved = sorted(n for n in now & was if HG._identity(after[n]) != HG._identity(before[n]))
    return out + ["  newly trusted by this write: %s" % say(now - was),
                  "  still trusted, but with a changed address, model, connection, op or transport: %s" % say(moved)
                  ] + marks


def _by_name(text, path):
    """-> {name: row} of one table file's own text, as the farm parses it."""
    import gt_farm_send as FS
    return {r["name"]: r for r in FS.parse_table_text(text, path)}


def _policy(row):
    """-> (marked `trusted: yes`, the level its `cleared` asks: "" for none) of a row, read as generously as any
    reader would: either cell in any case, and an empty `cleared` on a trusted row is the highest, L3."""
    trusted = str(row.get("trusted") or "").strip().lower() == "yes"
    return trusted, str(row.get("cleared") or "").strip().upper() or (CLEARANCES[-1] if trusted else "")


def _views(path, before, after, own_before, own_after):
    """-> [(rows before, rows after, where)] a confirmation names marks and settings from: the rows as this machine
    reads them, then the written file's own rows that its override hides (read again once the override goes, and on
    another machine)."""
    return [(before or {}, after, ""),
            (own_before or {}, {n: r for n, r in own_after.items() if r != after.get(n)},
             ", in a row of %s this machine's override replaces" % os.path.basename(path))]


def _looser(row):
    """-> {column: value} of the approval cells of `row` that count only from an owner-written table
    (gt_farm_hostgate.settle_approval drops them otherwise): `off`, and a window length or budget over the default."""
    import gt_farm_hostgate as HG
    asked = HG.row_approval(row)
    strict = HG.settle_approval(asked, False)
    out = {"approval": asked["mode"]} if asked["mode"] != strict["mode"] else {}
    for key, col in (("minutes", "window_minutes"), ("bytes", "window_bytes")):
        if asked[key] is not None and strict[key] is None:
            out[col] = asked[key]
    return out


def approval_lines(path, before, after, own_before, own_after):
    """-> the lines every write shows about approval settings looser than the stricter reading: each row that has one
    after the write, and each that newly has it (or a larger one) against the last owner-written version. `before` None:
    there is none, so every one is new (so a setting that comes back after a lost override is named). Rows and views as
    policy_lines."""
    now, new = [], []
    for old_rows, rows, where in _views(path, before, after, own_before, own_after):
        for name in sorted(rows):
            have, had = _looser(rows[name]), _looser(old_rows.get(name, {}))
            gained = {c: v for c, v in have.items() if c not in had or (c != "approval" and v > had[c])}
            for settings, said in ((have, now), (gained, new)):
                if settings:
                    said.append("%s (%s%s)" % (escape(name), "; ".join("%s %s" % kv for kv in settings.items()),
                                               escape(where)))
    say = lambda words: ", ".join(words) or "none"                           # noqa: E731
    return ["", "Engines with a looser approval setting after this write: %s" % say(now),
            "  newly loosened by this write: %s" % say(new)]


def policy_lines(path, before, after, own_before, own_after):
    """-> the lines every write shows about `trusted` and `cleared` (dart-definition.md B1, B4): by name, each row
    marked `trusted: yes` after the write, each that newly is, and each given a higher `cleared`, against the last
    owner-written version. `before` / `own_before` None: there is none to compare with, so every mark is new. `before`
    and `after` are the rows as this machine reads them; `own_*` the written file's own rows, so a row the override
    hides is named as well (it is read again once the override goes, and on another machine). The cells are not tied to
    the row's address or model, so a trusted row that changes those is named too."""
    import gt_farm_hostgate as HG
    allowed = lambda level: level in ("",) + CLEARANCES                      # noqa: E731
    rank = lambda level, bad: (-1 if level == "" else CLEARANCES.index(level)) if allowed(level) else bad  # noqa: E731
    now, new, higher, moved = [], [], [], []
    for old_rows, rows, where in _views(path, before, after, own_before, own_after):
        for name in sorted(rows):
            old = old_rows.get(name, {})
            (was, had), (is_, level) = _policy(old), _policy(rows[name])
            text = level + ("" if allowed(level) else ", not an allowed level")
            who = escape(name)
            if is_:
                now.append("%s (%s%s)" % (who, escape(text), escape(where)))
            if is_ and (not was or (allowed(level) and not allowed(had))):
                new.append(now[-1])
            elif level != had and rank(level, 9) > rank(had, -1):
                higher.append("%s (%s -> %s%s)" % (who, escape(had or "none"), escape(text), escape(where)))
            if is_ and was and HG._identity(rows[name]) != HG._identity(old):
                moved.append(who + escape(where))
    say = lambda words: ", ".join(words) or "none"                           # noqa: E731
    out = ["", "Engines marked `trusted: yes` after this write: %s" % say(now)]
    if before is None:
        out.append("  this table was not last written here, so no mark in it counts now: every one is new by this write")
    out += ["  newly marked `trusted: yes` by this write: %s" % say(new),
            "  given a higher `cleared` by this write: %s" % say(higher)]
    if moved:
        out.append("  still `trusted: yes`, but with a changed address, model, connection, op or transport: %s"
                   % say(moved))
    return out


def whole_text(text):
    """-> every line of `text`, escaped and numbered, with no table parsing: what a file the owner has not seen holds."""
    lines = text.split("\n")
    w = len(str(len(lines)))
    return ["  %s| %s" % (str(i).rjust(w), escape(line)) for i, line in enumerate(lines, 1)]


def _base_of(path):
    """-> the table `path` belongs to: the table it is this machine's override of, else itself."""
    import gt_farm_hostgate as HG
    import gt_farm_send as FS
    stem, ext = os.path.splitext(path)
    suffix = "." + FS.machine_name()
    if stem.endswith(suffix):
        base = stem[:-len(suffix)] + ext
        if os.path.isfile(base) and HG.stamp_key(FS.override_path(base)) == HG.stamp_key(path):
            return base
    return path


def forgotten_override_lines(path, forget):
    """-> the lines a write of `path` shows when the override confirmed with its table is not read now. `forget`
    (`apply`): confirming may record the table without it; any other write keeps the record."""
    import gt_farm_hostgate as HG
    import gt_farm_send as FS
    base = _base_of(path)
    was = HG.read_stamp_file()[1].get(HG.stamp_key(base))
    ov = FS.override_path(base)
    if not was or (os.path.isfile(ov) and HG.stamp_key(ov) == was):
        return []
    note = ["", "NOTE: you confirmed %s as this machine's override of this table, and it is not read now (it is "
                "missing, or this machine's name changed)." % escape(was)]
    if forget:
        return note + ["Confirming may record the table without it, so what its rows said (for example `trusted: no`) "
                       "stops applying.", "To keep it, do not confirm: put it at %s and `apply` that file." % escape(ov)]
    return note + ["This write keeps that record, so nothing marked or set in the table counts yet: put the override "
                   "at %s and `apply` that file, or `apply` the shared table to do without it." % escape(ov)]


def record_owner_write(path, data, forget=False):
    """After a person-confirmed write: record the sha256 of the bytes now in `path` as the owner stamp
    (gt_farm_hostgate.stamp_path, mode 600, atomic), and which table files were confirmed together ("sets": a table's
    key to its override's, "" for none). The owner's marks and settings are honoured only from those files holding
    those bytes (gt_farm_hostgate._set_problem). An override on record is replaced or forgotten only with `forget`
    (the `apply` command), and not even then while a file this machine would read in its place has not been confirmed.
    -> None, or why the stamp could not be saved."""
    import json
    import gt_farm_hostgate as HG
    import gt_farm_send as FS
    try:
        d = _private_dir()
        tables, sets = HG.read_stamp_file()
        tables[HG.stamp_key(path)] = hashlib.sha256(data).hexdigest()

        def record(table, override):
            if forget or sets.get(table) in (None, "", override):
                sets[table] = override
        ov = FS.override_path(path)
        if not os.path.isfile(ov):
            record(HG.stamp_key(path), "")
        elif HG.file_written(ov, tables):
            record(HG.stamp_key(path), HG.stamp_key(ov))
        else:
            sets.setdefault(HG.stamp_key(path), "")
        base = _base_of(path)
        if base != path:                                    # this machine's override: confirmed with its table
            record(HG.stamp_key(base), HG.stamp_key(path))
        atomic_replace(os.path.join(d, os.path.basename(HG.stamp_path())),
                       (json.dumps({"v": 1, "tables": tables, "sets": sets}, indent=1, sort_keys=True)
                        + "\n").encode("utf-8"))
    except Exception as e:                                  # noqa: BLE001 -- no stamp: settings read the stricter way
        return type(e).__name__
    return None


def write_table(vault, services, new_text, base_text=None, base_sha256=None, person=None, out=None, adopt=False,
                note=None, summary=(), forget=False):
    """Replace the service table with `new_text` if, and only if, a person at a terminal confirms the shown change.
    -> (ok, code, words). `base_text` / `base_sha256` (what the caller edited): if the file differs, TABLE_CHANGED and
    nothing is written. `person` (tests only) replaces person_present + person_check; it is called with the reason and
    returns None to confirm or the refusal text. Every write records the owner stamp (record_owner_write). `adopt`
    (set-approval): a table already as asked but not owner-stamped is confirmed and stamped the same way. `note`: one
    more line shown to the person before they confirm. `summary`: lines (escaped here) shown after the changed rows.
    `forget` (the `apply` command only): this write may forget the override on record (record_owner_write)."""
    out = out or sys.stderr
    bad = table_problem(vault, services)
    if bad:
        return False, bad[0], bad[1]
    path = _inside(vault, services)[0]
    try:
        text, raw, ident = read_table(path)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        return False, UNREADABLE, "the service table cannot be read (%s)" % type(e).__name__
    if base_text is not None and text != base_text:
        return False, TABLE_CHANGED, "the service table changed while this ran, so nothing was written"
    if base_sha256 is not None and hashlib.sha256(text.encode("utf-8")).hexdigest() != base_sha256:
        return False, TABLE_CHANGED, "the service table changed since this change was prepared, so nothing was written"
    if not isinstance(new_text, str) or len(new_text.encode("utf-8")) > MAX_BYTES:
        return False, TOO_LARGE, "the new table is not a table this tool writes"
    new_text = new_text.replace("\r\n", "\n").replace("\r", "\n")
    if new_text == text:
        import gt_farm_hostgate as HG
        if not adopt or HG.owner_written(HG.table_files(_base_of(path))):
            return True, "unchanged", "the service table is already as asked"
    if person is None and not person_present():
        return False, NO_PERSON, "no person is at a terminal here, so nothing was written"
    try:
        import gt_farm_hostgate as HG
        try:
            trust = trust_lines(path, new_text)
        except (SystemExit, ValueError, OSError) as e:
            return False, "bad-value", "the new table cannot be read the way the farm reads it (%s); nothing was written" % e
        lines, changed = describe_changes(text, new_text)
        if changed > MAX_CHANGED_LINES:
            return False, TOO_LARGE, "%d lines would change, which is more than a row edit; nothing was written" % changed
        if not lines:
            lines = ["  (no line changes: confirming records this table as written by you, so its per-engine approval "
                     "settings are used)"]
        if not HG.file_written(path):              # changed outside this tool, or never written by it: show it all
            lines += ["", "This file was changed outside gt_farm_table_write.py since it was last written here (or never "
                          "written here), and confirming records it as yours. Every line it will hold:", ""] + \
                whole_text(new_text)
        lines += trust + forgotten_override_lines(path, forget) + ([""] + [escape(s) for s in summary] if summary else [])
        shown = ["", "gt-farm: this changes your farm service table (%s):" % escape(path), ""] + lines + [
            "A row decides which key file goes to which host. Check every line above."] + (
            [escape(note)] if note else []) + [""]
        out.write("\n".join(shown) + "\n")
        out.flush()
        reason = "gt-farm: write the farm service table %s (%d changed line(s), shown above; the old file is kept)" % (
            escape(os.path.basename(path)), changed)
    except Unavailable as e:
        return False, NOT_CONFIRMED, "the change could not be shown safely (%s), so nothing was written" % e
    refused = person(reason) if person is not None else person_check(reason)
    if refused is not None:
        return False, NOT_CONFIRMED, str(refused)
    # the person took time: write only the file they were shown
    try:
        again = read_table(path)
    except (OSError, ValueError, UnicodeDecodeError):
        return False, UNREADABLE, "the service table could not be read again, so nothing was written"
    if again[0] != text or again[2] != ident or table_problem(vault, services):
        return False, TABLE_CHANGED, "the service table changed while you were confirming, so nothing was written"
    try:
        backup = backup_previous(path, again[1])
        atomic_replace(path, new_text.encode("utf-8"))
    except OSError as e:
        return False, WRITE_FAILED, "the service table was not written (%s)" % type(e).__name__
    words = "the service table was written; the previous file is kept as %s" % backup
    why = record_owner_write(path, new_text.encode("utf-8"), forget)
    if why:
        words += ("; its owner stamp could not be saved (%s), so its per-engine approval settings are read the "
                  "stricter way until it is written again" % why)
    return True, "written", words


# ------------------------------------------------------------------------------------------------ handing over
def script_command(script, argv):
    """-> the exact command to run in the owner's own terminal, or "" when an argument holds a character outside
    printable ASCII (it would not show what it does; the caller says so and prints no command)."""
    cmd = "python3 " + " ".join(shlex.quote(x) for x in [os.path.abspath(script)] + [str(a) for a in argv])
    return cmd if printable(cmd) else ""


def no_person_words(command):
    """The words a tool prints when nothing was written because no person was there."""
    head = ("nothing was written: changing the farm service table needs you at a terminal (typed code, then gt unlock), "
            "because a row decides which key goes to which host.")
    if command:
        return head + " Run this in your own terminal:\n    " + command
    return head + " The command to run holds a character that is not printable ASCII, so it is not shown; run the tool yourself."


def stage_proposal(vault, services, new_text):
    """Keep `new_text` as a proposal for `apply` (mode 600, outside the vault). -> (command, proposal path). The command
    carries the sha-256 of the table as it is now, so `apply` refuses if the table changes before the owner runs it."""
    bad = table_problem(vault, services)
    if bad:
        raise ValueError(bad[1])
    path = _inside(vault, services)[0]
    text = read_table(path)[0]
    d = _private_dir("table-proposals")
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    p = _same_proposal(d, new_text) or _create_exclusive(
        d, ["%s-%s.md" % (stamp, secrets.token_hex(4)) for _ in range(20)], new_text.encode("utf-8"))
    argv = ["apply", "--vault", os.path.abspath(os.path.expanduser(vault)), "--services", path, "--proposal", p,
            "--base-sha256", hashlib.sha256(text.encode("utf-8")).hexdigest()]
    return script_command(os.path.abspath(__file__), argv), p


def _same_proposal(directory, text):
    """-> a proposal already staged that holds exactly `text`, else None: asking again leaves no second file."""
    for n in sorted(os.listdir(directory)):
        p = os.path.join(directory, n)
        try:
            if _read_proposal(p) == text:
                return p
        except (OSError, ValueError, UnicodeDecodeError):
            continue
    return None


def _read_proposal(path):
    fd = os.open(path, os.O_RDONLY | O_NOFOLLOW | O_BINARY)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES or (os.name != "nt" and st.st_uid != os.getuid()):
            raise ValueError("the proposal is not a plain file of yours")
        raw = b""
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            raw += chunk
    finally:
        os.close(fd)
    return raw.decode("utf-8")


# ------------------------------------------------------------------------------------------------ per-engine approval
APPROVAL_COLUMNS = ("approval", "window_minutes", "window_bytes")


def _norm_col(c):
    return re.sub(r"[\s-]+", "_", c.strip("*` ").lower())


def _join(cells):
    return "| " + " | ".join(cells) + " |"


def set_approval_text(text, engine, mode=None, minutes=None, nbytes=None):
    """-> `text` with engine's approval cells set (gt_farm_hostgate's per-engine approval settings): `mode` one of
    each | window | off, `minutes` / `nbytes` a whole number in range or 0 to clear the cell, None to leave it. A missing
    column is added (an empty cell in every other row). Raises ValueError: no such hosted row, a local row, a value out
    of range."""
    import gt_farm_hostgate as HG
    want = {}
    if mode is not None:
        if mode not in HG.APPROVAL_MODES:
            raise ValueError("approval must be one of %s" % ", ".join(HG.APPROVAL_MODES))
        want["approval"] = mode
    for col, v, hi in (("window_minutes", minutes, HG.WINDOW_MAX_MIN), ("window_bytes", nbytes, HG.WINDOW_MAX_BYTES)):
        if v is not None:
            if not isinstance(v, int) or not 0 <= v <= hi:
                raise ValueError("%s must be a whole number from 1 to %d (0 clears it)" % (col, hi))
            want[col] = str(v) if v else ""
    new, cells, cols = _set_cells(text, engine, want, local_ok=False)
    check = HG.row_approval(dict(zip(cols, [c.strip("` ") for c in cells])))
    if check["problems"]:
        raise ValueError("; ".join(check["problems"]))
    return new


def _set_cells(text, engine, want, local_ok):
    """-> (new text, the row's cells, the columns): `want` {column: value} set on the one row named `engine`, a missing
    column added (an empty cell in every other row). ValueError: no table, not exactly one such row, or a local row
    when `local_ok` is False."""
    lines = text.split("\n")
    hi = next((i for i, l in enumerate(lines) if l.strip().startswith("|")
               and "name" in [_norm_col(c) for c in _cells(l)]), None)
    if hi is None or hi + 1 >= len(lines) or not lines[hi + 1].strip().startswith("|"):
        raise ValueError("the service table has no table with a name column")
    cols = [_norm_col(c) for c in _cells(lines[hi])]
    named = [c for c in cols if c]
    if len(set(named)) != len(named):
        raise ValueError("the service table names a column twice (%s); fix the header first"
                         % ", ".join(sorted({c for c in named if named.count(c) > 1})))
    end = hi + 2
    while end < len(lines) and lines[end].strip().startswith("|"):
        end += 1
    rows = list(range(hi + 2, end))
    hits = [i for i in rows if dict(zip(cols, [c.strip("` ") for c in _cells(lines[i])])).get("name") == engine]
    if len(hits) != 1:
        raise ValueError("the service table has %s row named %s" % ("no" if not hits else "more than one", engine))
    row = dict(zip(cols, [c.strip("` ") for c in _cells(lines[hits[0]])]))
    if not local_ok and str(row.get("local") or "").strip().lower() in ("yes", "y", "true", "on", "1"):
        raise ValueError("%s is a local row: approval settings are for remote (hosted) engines" % engine)
    add = [c for c in want if c not in cols]
    if add:
        head = _cells(lines[hi]) + list(add)
        lines[hi] = _join(head)
        lines[hi + 1] = _join(["---"] * len(head))
        for i in rows:
            cells = _cells(lines[i])
            lines[i] = _join(cells + [""] * (len(head) - len(cells)))
        cols += add
    cells = _cells(lines[hits[0]])
    cells += [""] * (len(cols) - len(cells))
    for col, v in want.items():
        cells[cols.index(col)] = v
    lines[hits[0]] = _join(cells)
    return "\n".join(lines), cells, cols


def set_approval(vault, services, engine, mode=None, minutes=None, nbytes=None, person=None, out=None):
    """The owner's way to set one engine's approval settings: the change is shown and written only with a person at a
    terminal (write_table), and the table is stamped as theirs. -> (ok, code, words)."""
    bad = table_problem(vault, services)
    if bad:
        return False, bad[0], bad[1]
    path = _inside(vault, services)[0]
    try:
        text = read_table(path)[0]
        new = set_approval_text(text, engine, mode, minutes, nbytes)
    except (OSError, UnicodeDecodeError) as e:
        return False, UNREADABLE, "the service table cannot be read (%s)" % type(e).__name__
    except ValueError as e:
        return False, "bad-value", str(e)
    note = None
    if mode == "off":
        note = ("approval off for %s: level L1 or lower goes to it without asking you each time, except a farm packet "
                "file, which must be L0 public (L2 to L6 keep their rules; "
                "the scrub, credential scan, byte budget and spend cap still run)." % engine)
    return write_table(vault, services, new, base_text=text, person=person, out=out, adopt=True, note=note)


# ------------------------------------------------------------------------------------------------ the owner's marks
def _markable_table(vault, services, what):
    """-> (the table's path, None) when an owner mark may be set on it, else (None, (code, words)): the configured table
    only, and only while it and this machine's override hold the bytes this tool last wrote; otherwise the whole table
    is staged for the owner to review with `apply` first, so nothing is ever stamped unseen."""
    import gt_farm_hostgate as HG
    import gt_farm_send as FS
    bad = table_problem(vault, services)
    if bad:
        return None, bad
    path = _inside(vault, services)[0]
    conf = FS.services_path(None, FS.vault_path())
    if not conf or os.path.normcase(os.path.realpath(conf)) != os.path.normcase(os.path.realpath(path)):
        return None, (NOT_CONFIGURED, "%s read only from the configured farm service table (%s), and --services names "
                                      "another file; nothing was written" % (what, conf or "none configured"))
    try:
        stale = HG.read_table_set(path)[1]
    except (Exception, SystemExit) as e:                    # noqa: BLE001 -- unreadable: nothing is marked
        stale = "it cannot be read (%s)" % type(e).__name__
    if stale:
        ov = FS.override_path(path)                         # the file whose `apply` puts it right
        target = ov if os.path.isfile(ov) and not HG.file_written(ov) else path
        try:
            command, _p = stage_proposal(vault, target, read_table(target)[0])
        except (OSError, ValueError, UnicodeDecodeError):
            command = ""
        return None, (TABLE_CHANGED, "the farm service table (or this machine's override) is not as you last "
                                     "confirmed it (%s), so no mark is set before you have seen the whole table: "
                                     "review it with `apply`%s" % (stale, ":\n    " + command if command else ""))
    return path, None


def _signed_refusal():
    """-> why no trust cell is written on this machine ("" when it cannot sign, so the table's cells are read)."""
    import gt_farm_hostgate as HG
    if not HG.signing_machine():
        return ""
    return ("this machine can sign the farm manifest, so `trusted`, `cleared` and `secrets_trust` are read only from "
            "it and the table cells are not written. New engines: `gt_farm_send.py setup`. To change or take back a "
            "mark, at your own terminal: %s" % HG.sealed_command("settings"))


# ------------------------------------------------------------------------------------------------ trusted engines
def set_trust_text(text, engine, trusted):
    """-> `text` with engine's `secrets_trust` cell set (gt_farm_hostgate.TRUST_COLUMN): the owner's mark for the engine
    the row describes now (gt_farm_hostgate.trust_mark), or cleared for no. Any row, though only a local engine is ever
    sent such a packet. Raises
    ValueError: no such row, or a header that names a column twice."""
    import gt_farm_hostgate as HG
    _new, cells, cols = _set_cells(text, engine, {HG.TRUST_COLUMN: ""}, local_ok=True)
    row = dict(zip(cols, [c.strip("` ") for c in cells]))
    return _set_cells(text, engine, {HG.TRUST_COLUMN: HG.trust_mark(row) if trusted else ""}, local_ok=True)[0]


def set_trust(vault, services, engine, trusted, person=None, out=None):
    """The owner's way to mark one engine trusted (or not) with a packet the secrets scan flagged only with a vague
    match: shown and written only with a person at a terminal, and stamped as theirs. -> (ok, code, words).
    Refused unless `services` is the configured table (the only one trust is read from), and unless that table and this
    machine's override still hold the bytes this tool last wrote: a table changed any other way is reviewed whole with
    `apply` first, so no mark is ever stamped unseen. A row this machine's override holds is written there (the row
    that is read). The words end with the merged result: whether the engine is trusted now."""
    import gt_farm_hostgate as HG
    import gt_farm_send as FS
    signed = _signed_refusal()
    if signed:
        return False, SIGNED_MARKS, signed
    path, refusal = _markable_table(vault, services, "trust is")
    if refusal:
        return (False,) + refusal
    target = path
    ov = FS.override_path(path)
    try:
        if os.path.isfile(ov) and any(r.get("name") == engine for r in FS.parse_table_text(read_table(ov)[0], ov)):
            target = ov                                     # the override's row replaces the shared one: write it
        text = read_table(target)[0]
        new = set_trust_text(text, engine, trusted)
    except (OSError, UnicodeDecodeError) as e:
        return False, UNREADABLE, "the service table cannot be read (%s)" % type(e).__name__
    except (ValueError, SystemExit) as e:
        return False, "bad-value", str(e)
    note = (("trusted: %s, WHEN IT IS A LOCAL ENGINE, may be sent a packet the farm's secrets scan flagged ONLY with a "
             "vague match (the generic detector, which also matches real passwords), by send and ladder. A hosted engine "
             "is never sent one, whatever this mark says; a real key format is still refused for every engine, and the "
             "engine's other gates all still apply. The mark holds for this address, model and transport only." % engine)
            if trusted else
            ("not trusted: %s is sent no packet the secrets scan flagged." % engine))
    ok, code, words = write_table(vault, target, new, base_text=text, person=person, out=out, adopt=True, note=note)
    if ok:
        marked, why = HG.trusted_rows()
        words += "; merged result: %s is %s" % (engine, "trusted" if engine in marked else
                                                 "not trusted" + (" (%s)" % why if why and trusted else ""))
    return ok, code, words


# ------------------------------------------------------------------------------------------------ what DART reads
# dart-definition.md B1, B3, B4, B5. These four cells and no other are set by `set-cells`. `cleared` is the highest data
# level an engine may be given and never goes above L3: no clearance opens L4 to L6. `trusted` is not `secrets_trust`.
MARK_COLUMNS = ("maker", "strength", "trusted", "cleared")
MARK_VALUES = {"strength": ("small", "mid", "top"), "trusted": ("yes", "no"), "cleared": CLEARANCES}
_MAKER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 ._-]{0,38}[A-Za-z0-9._-])?")


def _mark_problem(col, value):
    """-> why `value` may not be written in column `col`, else None. Exact words only; nothing is corrected."""
    if col not in MARK_COLUMNS:
        return "set-cells sets only %s" % ", ".join(MARK_COLUMNS)
    if col in MARK_VALUES:
        if value in MARK_VALUES[col]:
            return None
        return "%s must be one of %s" % (col, ", ".join(MARK_VALUES[col]))
    import gt_farm_next as NX
    if not isinstance(value, str) or not _MAKER.fullmatch(value) or not NX.maker_of({"maker": value}):
        return ("maker must be the name of who made the model (letters, digits, space . _ -, at most 40; never who "
                "packaged it)")
    return None


def set_cells_text(text, changes, where=None):
    """-> `text` with `changes` {engine: {column: value}} set (MARK_COLUMNS only; a missing column added, empty in every
    other row). ValueError, and no text, when any value, column or name is not allowed, or when the farm would read
    anything else as changed (a row with a stray extra cell would otherwise become a new column's mark).
    `where` {engine: "line N of the rows file"}: the changes came from a file, so an error names the line, never the
    engine. No error ever holds a requested value."""
    import gt_farm_send as FS
    label = lambda name: where[name] if where else name                      # noqa: E731
    if not changes:
        raise ValueError("no engine was named")
    for name, want in changes.items():
        if not want:
            raise ValueError("%s: no value is named" % label(name))
        for col, value in want.items():
            why = _mark_problem(col, value)
            if why:
                raise ValueError("%s: %s" % (label(name), why))
    new = text
    for name, want in changes.items():
        try:
            new = _set_cells(new, name, {c: want[c] for c in MARK_COLUMNS if c in want}, local_ok=True)[0]
        except ValueError:                                  # its words name the engine asked for
            raise ValueError("%s: the cells cannot be set: the service table has no one row of that name, or no table "
                             "that can be edited" % label(name))
    try:
        a, b = FS.parse_table_text(text), FS.parse_table_text(new)
    except SystemExit as e:
        raise ValueError(str(e))
    names = [r["name"] for r in b]
    if [r["name"] for r in a] != names or not set(changes) <= set(names):
        raise ValueError("the farm would not read the changed table with the same rows; fix the table first")
    for before, after in zip(a, b):
        want = changes.get(before["name"], {})
        for col in sorted(set(before) | set(after) | set(want)):
            if after.get(col, "") != want.get(col, before.get(col, "")):
                who = label(before["name"]) if before["name"] in changes else before["name"]
                raise ValueError("the farm would read column %s of %s as changed in a way not asked for (does the row "
                                 "hold more cells than the header?); fix the table first" % (col, who))
    return new


def read_cells_file(path, where=None):
    """-> {engine: {column: value}} from a rows file: one engine a line, `NAME column=value ...`, quoted as in a shell,
    `#` starting a comment. ValueError / OSError: the whole file is refused, never a part of it used. The path may be
    any file (a key file named by mistake or on purpose), so an error gives the line number and the kind of problem
    only, NEVER a word of the file. `where` (a dict) takes {engine: "line N of the rows file"} for later errors. The
    values themselves are judged by set_cells_text."""
    with open(path, "rb") as fh:
        raw = fh.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("the rows file is too large")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:                              # its words hold a byte of the file
        raise ValueError("the rows file is not UTF-8 text") from None
    out = {}
    for n, line in enumerate(text.splitlines(), 1):
        def bad(why, n=n):
            return ValueError("line %d of the rows file: %s" % (n, why))
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            raise bad("its quoting is not complete") from None
        if not words:
            continue
        name, want = words[0], {}
        if name in out:
            raise bad("it names an engine an earlier line named")
        for pair in words[1:]:
            col, eq, value = pair.partition("=")
            if not eq or col not in MARK_COLUMNS or col in want:
                raise bad("a word after the engine's name is not column=value of %s, each at most once"
                          % ", ".join(MARK_COLUMNS))
            want[col] = value
        if not want:
            raise bad("no value is named after the engine")
        out[name] = want
        if where is not None:
            where[name] = "line %d of the rows file" % n
    if not out:
        raise ValueError("the rows file names no engine")
    return out


def _mark_lines(text, part):
    """-> the lines naming every mark a write changes, engine by engine, before and after."""
    rows = _by_name(text, "the service table")
    out, same = [], []
    for name, want in part.items():
        moved = ["%s %s -> %s" % (c, rows[name].get(c) or "(empty)", want[c])
                 for c in MARK_COLUMNS if c in want and rows[name].get(c, "") != want[c]]
        if moved:
            out.append("  %s: %s" % (name, "; ".join(moved)))
        else:
            same.append(name)
    return out + (["  already as asked: %s" % ", ".join(same)] if same else [])


def set_cells(vault, services, changes=None, person=None, out=None, rows=None):
    """The owner's way to set `changes` {engine: {column: value}}: shown and written only with a person at a terminal,
    and stamped as theirs (write_table), under set-trust's conditions (_markable_table). Every row and value is judged
    before anything is asked. A row this machine's override holds is written there (the row that is read), so rows in
    both files take one confirmation for each. `rows`: a rows file in place of `changes`, not opened until the table
    may be marked and a person is at a terminal (neither asks anything; the one confirmation shows what it holds).
    -> (ok, code, words)."""
    import gt_farm_send as FS
    trust_cells = lambda marks: any({"trusted", "cleared"} & set(w) for w in (marks or {}).values())  # noqa: E731
    if rows is None and trust_cells(changes) and _signed_refusal():
        return False, SIGNED_MARKS, _signed_refusal()
    path, refusal = _markable_table(vault, services, "these marks are")
    if refusal:
        return (False,) + refusal
    where = None
    if rows is not None:
        if person is None and not person_present():
            return False, NO_PERSON, "no person is at a terminal here, so nothing was written"
        where = {}
        try:
            changes = read_cells_file(rows, where)
        except OSError as e:
            return False, "bad-value", "the rows file cannot be read (%s)" % type(e).__name__
        except ValueError as e:
            return False, "bad-value", str(e)
        if trust_cells(changes) and _signed_refusal():
            return False, SIGNED_MARKS, _signed_refusal()
    ov = FS.override_path(path)
    try:
        held = ({r["name"] for r in FS.parse_table_text(read_table(ov)[0], ov)} if os.path.isfile(ov) else set())
        parts = [(path, {n: w for n, w in changes.items() if n not in held}),
                 (ov, {n: w for n, w in changes.items() if n in held})]
        plan = []
        for target, part in parts:
            if part:
                bad = table_problem(vault, target)
                if bad:
                    return False, bad[0], bad[1]
                text = read_table(target)[0]
                plan.append((target, text, set_cells_text(text, part, where), part))
        if not plan:
            raise ValueError("no engine was named")
    except (OSError, UnicodeDecodeError) as e:
        return False, UNREADABLE, "the service table cannot be read (%s)" % type(e).__name__
    except (ValueError, SystemExit) as e:
        return False, "bad-value", str(e)
    note = ("maker, strength, trusted and cleared are your marks of what each engine is and which data may reach it; "
            "they are not tied to the row's address or model, and secrets_trust is not changed.")
    said, written, code = [], [], "unchanged"
    for i, (target, text, new, part) in enumerate(plan, 1):
        summary = ["The marks this write changes, engine by engine%s:"
                   % (" (file %d of %d, each confirmed on its own)" % (i, len(plan)) if len(plan) > 1 else "")]
        summary += _mark_lines(text, part)
        ok, got, words = write_table(vault, target, new, base_text=text, person=person, out=out, adopt=True,
                                     note=note, summary=summary)
        if not ok:
            if written:
                words += "; already written before this: %s" % ", ".join(written)
            return False, got, words
        if got == "written":
            written.append(target)
            code = got
        said.append(words)
    try:
        read = {r["name"]: r for r in FS.parse_services(path)}
    except (Exception, SystemExit) as e:                    # noqa: BLE001 -- written, but say it cannot be read back
        read = {}
        said.append("the table could not be read back (%s)" % type(e).__name__)
    off = sorted(n for n, w in changes.items() if any(read.get(n, {}).get(c, "") != v for c, v in w.items()))
    said.append("merged result: %s" % ("NOT as asked for %s" % ", ".join(off) if off
                                       else "%d engine(s) read as asked" % len(changes)))
    return True, code, "; ".join(said)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("apply", help="show a proposed service table and, with you at the terminal, write it")
    p.add_argument("--vault", required=True)
    p.add_argument("--services", required=True)
    p.add_argument("--proposal", required=True)
    p.add_argument("--base-sha256")
    s = sub.add_parser("set-approval", help="set one remote engine's approval (each, window, off) and its window "
                                            "defaults; with you at the terminal")
    s.add_argument("--vault", required=True)
    s.add_argument("--services", required=True)
    s.add_argument("--engine", required=True)
    s.add_argument("--mode", choices=("each", "window", "off"))
    s.add_argument("--minutes", type=int, help="the window length this engine's window prompt offers (0 clears)")
    s.add_argument("--bytes", type=int, dest="nbytes", help="the window byte budget offered; with off, the per-send "
                                                            "budget (0 clears)")
    t = sub.add_parser("set-trust", help="mark one engine trusted, or not, with a packet the secrets scan flagged only "
                                         "with a vague match (only a local engine is ever sent it); with you at the "
                                         "terminal")
    t.add_argument("--vault", required=True)
    t.add_argument("--services", required=True)
    t.add_argument("--engine", required=True)
    t.add_argument("--trusted", required=True, choices=("yes", "no"))
    c = sub.add_parser("set-cells", help="set maker, strength, trusted and cleared on one row, or on every row a rows "
                                         "file names; with you at the terminal")
    c.add_argument("--vault", required=True)
    c.add_argument("--services", required=True)
    which = c.add_mutually_exclusive_group(required=True)
    which.add_argument("--engine")
    which.add_argument("--rows", help="a file with one engine a line: NAME column=value ...")
    c.add_argument("--maker", help="who made the model, never who packaged it")
    c.add_argument("--strength", help="small, mid or top")
    c.add_argument("--trusted", help="yes or no")
    c.add_argument("--cleared", help="the highest data level: L0, L1, L2 or L3")
    a = ap.parse_args(argv)
    if a.cmd == "set-cells":
        want = {k: getattr(a, k) for k in MARK_COLUMNS if getattr(a, k) is not None}
        if a.rows is not None and want:
            c.error("--rows holds the values; --%s goes with --engine" % next(iter(want)))
        full = lambda p: os.path.abspath(os.path.expanduser(p))              # noqa: E731
        again = ["set-cells", "--vault", full(a.vault), "--services", full(a.services)]
        if a.rows is not None:
            again += ["--rows", full(a.rows)]
            ok, code, words = set_cells(a.vault, a.services, rows=full(a.rows))
        else:
            again += ["--engine", a.engine] + [x for k, v in want.items() for x in ("--" + k, v)]
            ok, code, words = set_cells(a.vault, a.services, {a.engine: want})
        if ok:
            print("[done] %s" % words)
            return 0
        if code == NO_PERSON:
            words = no_person_words(script_command(os.path.abspath(__file__), again))
        sys.stderr.write("refused (%s): %s\n" % (code, words))
        return 1
    if a.cmd in ("set-approval", "set-trust"):
        if a.cmd == "set-trust":
            ok, code, words = set_trust(a.vault, a.services, a.engine, a.trusted == "yes")
        else:
            ok, code, words = set_approval(a.vault, a.services, a.engine, a.mode, a.minutes, a.nbytes)
        if ok:
            print("[done] %s" % words)
            return 0
        if code == NO_PERSON:
            words = no_person_words(script_command(os.path.abspath(__file__), [x for x in (argv if argv is not None
                                                                                          else sys.argv[1:])]))
        sys.stderr.write("refused (%s): %s\n" % (code, words))
        return 1
    try:
        new_text = _read_proposal(a.proposal)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        sys.stderr.write("refused: the proposal cannot be used (%s); nothing was written.\n" % type(e).__name__)
        return 1
    ok, code, words = write_table(a.vault, a.services, new_text, base_sha256=a.base_sha256, adopt=True, forget=True)
    if ok:
        print("[done] %s" % words)
        if code == "written":
            try:
                os.unlink(a.proposal)
            except OSError:
                pass
        return 0
    sys.stderr.write("refused (%s): %s\n" % (code, words))
    return 1


if __name__ == "__main__":
    sys.exit(main())
