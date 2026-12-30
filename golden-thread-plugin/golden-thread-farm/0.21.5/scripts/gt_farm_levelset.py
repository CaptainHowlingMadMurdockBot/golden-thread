#!/usr/bin/env python3
"""gt_farm_levelset.py -- set the data level (L0 to L6) of a farm path or term, without hand-editing JSON.

    gt_farm_levelset.py set PATH_OR_GLOB LEVEL [--why TEXT] --vault V
    gt_farm_levelset.py set --term TEXT LEVEL [--why TEXT] --vault V
    gt_farm_levelset.py list    --vault V
    gt_farm_levelset.py remove PATH_OR_GLOB --vault V
    gt_farm_levelset.py remove --term TEXT --vault V
    gt_farm_levelset.py explain PATH --vault V

The owner's map is <vault>/farm-levels.json. It can only RAISE: the level a path gets is max(shipped map, your
rule), worked out by gt_farm_levels.level_of_path (the one place a path becomes a level), so a rule below what the
shipped map already gives changes nothing. This tool says so plainly ("already L2; your rule changes nothing") and
still writes it (it is harmless); it never presents a rule as lowering anything. A rule at L0 or L1 never lowers a
path either. L3 is your own code (no packet takes it hosted; an agent run you approve may), L5 passwords and key files, L6 your
own block. ONLY YOU SET L6: `set ... L6` needs you at a terminal (typed code, then gt unlock) and then writes the map
itself, since the vault write queue refuses any write that adds an L6.

LOWERING IS THE OWNER'S (P2 #3). `remove` of a live rule, or `set` of a level below the rule already there, lowers a
data level, so this tool refuses it (and the vault write queue refuses such a write too): the owner edits
farm-levels.json by hand, or accepts the escalated write at a terminal with `gt_broker.py accept`. `remove` still
drops a rule the farm ignores (one with no valid level). Adding a rule and raising one stay free.

--vault IS ALWAYS REQUIRED. The tool never guesses a vault (no $GT_VAULT, no config fallback): a rule written to
the wrong vault would be a silent no-op.

A PATH is vault-relative ("Projects/trading/notes.md"); an absolute path must lie inside the vault. A folder that
exists in the vault becomes "folder/*" (everything under it). A glob with no / matches the file name wherever it is
(`*.pem`), a glob with a / matches the whole vault-relative path; * crosses folders. A path with `..`, an empty
one, or one outside the vault is refused. A term is plain text of at least 3 characters, matched case-blind.

HOW THE FILE IS WRITTEN. Never by this tool opening the vault file. The new content is checked first (loaded again
with the real gt_farm_levels.load_map and the rule must come back), kept in a temp file OUTSIDE the vault, and
handed to the vault write queue (gt core's gt_write_queue.py --op replace-file) which gt_broker.py drain then
applies. A queue that refuses is reported as a refusal and nothing is written. Unknown keys of the file are
kept; rules are kept sorted, one per glob or term (setting again replaces).

Exit: 0 done | 1 refused or not applied | 2 usage. Standard library only.
"""
import argparse
import collections
import json
import os
import subprocess
import sys
import tempfile
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:   # a library load by path finds gt_farm_env
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op

sys.dont_write_bytecode = True

import gt_farm_levels as LV  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = "farm-levels.json"
MAX_GLOB = 300
MAX_WHY = 200
MAX_FILES = 5000                      # most vault files looked at when a rule is shown against what it covers
WILD = "*?["
UNKNOWN_LEVEL = "unknown level %r: use L0, L1, L2, L3, L4, L5 or L6"


class Refused(Exception):
    """A request this tool will not make; the message is what the owner reads."""


# ---- the maps ---------------------------------------------------------------------------

def shipped_map():
    """-> the map as the module ships it (templates/farm-levels.json), with no vault rules at all, in load_map's
    shape. Missing or broken: fail closed like load_map, every path L5."""
    out = {"default": LV.UNCLASSED, "paths": [], "terms": [], "vault_paths": [], "vault_default": None}
    doc = LV._read_json(os.path.join(os.path.dirname(HERE), "templates", FILE))
    if not LV.shipped_ok(doc):
        out["broken"] = LV.BROKEN_SHIPPED
        return out
    if LV.norm(doc.get("default")):
        out["default"] = LV.norm(doc["default"])
    for r in doc.get("paths") or []:
        if isinstance(r, dict) and isinstance(r.get("glob"), str) and LV.norm(r.get("level")):
            out["paths"].append({"glob": r["glob"].casefold(), "level": LV.norm(r["level"]), "why": str(r.get("why") or "")})
    for r in doc.get("terms") or []:
        if isinstance(r, dict) and isinstance(r.get("term"), str) and len(r["term"]) >= 3 and LV.norm(r.get("level")):
            out["terms"].append({"term": r["term"].casefold(), "level": LV.norm(r["level"]), "why": str(r.get("why") or "")})
    if LV.rank(out["default"]) < LV.rank(LV.UNCLASSED):
        out["default"] = LV.UNCLASSED
    return out


def owner_file(vault):
    return os.path.join(vault, FILE)


def read_owner(vault):
    """-> (doc, existed). A missing file is the empty map. A file that is not a JSON object is a refusal: it is never
    overwritten blind."""
    p = owner_file(vault)
    if not os.path.exists(p):
        return {"paths": [], "terms": []}, False
    try:
        with open(p, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        raise Refused("%s cannot be read as JSON (%s); fix or move it first, nothing was changed" % (p, type(e).__name__))
    if not isinstance(doc, dict):
        raise Refused("%s is not a JSON object; fix or move it first, nothing was changed" % p)
    return doc, True


# ---- checking the request ---------------------------------------------------------------

def need_vault(v):
    if not v or not str(v).strip():
        raise Refused("--vault is required (this tool never guesses the vault)")
    real = os.path.realpath(os.path.expanduser(str(v).strip()))
    if not os.path.isdir(real):
        raise Refused("--vault %s is not a folder" % v)
    return real


def need_level(level):
    lv = LV.norm(level)
    if not lv:
        raise Refused(UNKNOWN_LEVEL % level)
    return lv


def _bad_chars(s):
    return any(ord(c) < 32 or ord(c) == 127 for c in s)


def clean_why(why):
    w = " ".join(str(why or "").split())
    if len(w) > MAX_WHY:
        raise Refused("--why is longer than %d characters" % MAX_WHY)
    return w


def clean_term(term):
    t = " ".join(str(term or "").split())
    if len(t) < 3:
        raise Refused("a term needs at least 3 characters (a shorter one is ignored by the farm)")
    if len(t) > MAX_GLOB:
        raise Refused("a term is at most %d characters" % MAX_GLOB)
    return t


def clean_glob(raw, vault, for_remove=False):
    """-> the vault-relative glob a request means. Refuses empty, '..', a path outside the vault and a link out of it.
    A folder that exists in the vault becomes 'folder/*' (not for remove, which tries both spellings)."""
    s = str(raw if raw is not None else "")
    if not s.strip():
        raise Refused("an empty path or glob")
    if _bad_chars(s):
        raise Refused("the path holds a control character")
    s = s.strip().replace("\\", "/")
    if len(s) > MAX_GLOB:
        raise Refused("a path or glob is at most %d characters" % MAX_GLOB)
    if s.startswith("~"):
        s = os.path.expanduser(s).replace("\\", "/")
    parts = s.split("/")
    if ".." in parts:
        raise Refused("a path with '..' is refused (a rule is vault-relative and never climbs out)")
    if os.path.isabs(s) or (len(s) > 1 and s[1] == ":"):
        full = os.path.normpath(s)
        real = os.path.realpath(full)
        if not (LV._under(real, vault) or LV._under(full, vault)):
            raise Refused("%s lies outside the vault %s; a rule names a path inside the vault" % (raw, vault))
        base = real if LV._under(real, vault) else full
        if LV._same(base, vault):
            raise Refused("that is the vault itself; to class everything use the glob '*'")
        rel = os.path.relpath(base, vault).replace(os.sep, "/")
    else:
        rel = "/".join(p for p in parts if p not in ("", "."))
    if not rel:
        raise Refused("an empty path or glob")
    cand = os.path.join(vault, rel)
    plain = not any(c in rel for c in WILD)
    if plain and os.path.lexists(cand) and not LV._under(os.path.realpath(cand), vault):
        raise Refused("%s leads out of the vault" % raw)
    if plain and not for_remove and (s.endswith("/") or os.path.isdir(cand)):
        rel += "/*"                                      # a folder means everything under it
    return rel


# ---- what a rule does -------------------------------------------------------------------

def matching_files(vault, glob):
    """-> (relative paths of existing vault files the glob names, cut short?). Dot folders and links are not entered."""
    rule = {"glob": glob.casefold()}
    found, n = [], 0
    for root, dirs, files in os.walk(vault):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not LV.is_link(os.path.join(root, d)))
        for name in sorted(files):
            n += 1
            if n > MAX_FILES:
                return found, True
            full = os.path.join(root, name)
            if LV.is_link(full):
                continue
            rel = os.path.relpath(full, vault).replace(os.sep, "/")
            if LV._match(rule, [rel.casefold()]):
                found.append(rel)
    return found, False


def _levels_text(counter):
    return ", ".join("%s x%d" % (lv, counter[lv]) for lv in sorted(counter, key=LV.rank))


def path_effect(vault, glob, level):
    """-> (sentence, changes) about a path rule at `level`: what the SHIPPED map gives what it covers now, and
    whether the rule raises any of it. `changes` is True when the rule raises something."""
    sm = shipped_map()
    files, cut = matching_files(vault, glob)
    if not files:
        got, _why = LV.level_of_path(os.path.join(vault, glob), vault, sm)
        if LV.rank(level) > LV.rank(got):
            return ("no file matches it yet; the shipped map gives such a path %s, so your rule raises it to %s"
                    % (got, level)), True
        return ("already %s (shipped map, for such a path); your rule changes nothing" % got), False
    shipped = collections.Counter(LV.level_of_path(os.path.join(vault, f), vault, sm)[0] for f in files)
    raised = sum(c for lv, c in shipped.items() if LV.rank(level) > LV.rank(lv))
    more = " (looked at the first %d vault files only)" % MAX_FILES if cut else ""
    if raised == 0:
        high = LV.top(*shipped)
        if len(shipped) == 1:
            return "already %s; your rule changes nothing%s" % (high, more), False
        return ("already at or above %s for all %d matching files (shipped: %s); your rule changes nothing%s"
                % (level, len(files), _levels_text(shipped), more)), False
    return ("raises %d of %d matching file%s to %s (shipped: %s)%s"
            % (raised, len(files), "" if len(files) == 1 else "s", level, _levels_text(shipped), more)), True


def term_effect(term, level):
    sm = shipped_map()
    low = term.casefold()
    got = LV.top(*[r["level"] for r in sm["terms"] if r["term"] in low])
    if got and LV.rank(level) <= LV.rank(got):
        return "already %s (the shipped map names it); your rule changes nothing" % got, False
    if level == "L0":
        return "L0 never raises anything; your rule changes nothing", False
    return ("text that names it is classed at least %s (shipped map: %s)" % (level, got or "no term rule covers it")), True


def effect_line(kind, vault, key, level):
    if kind == "term":
        return term_effect(key, level)
    return path_effect(vault, key, level)


# ---- building and writing the file ------------------------------------------------------

def _rules(doc, key, name):
    """-> (valid rules as dicts, others kept as they are)."""
    good, other = [], []
    for r in doc.get(key) or []:
        if isinstance(r, dict) and isinstance(r.get(name), str) and r.get(name):
            good.append(dict(r))
        else:
            other.append(r)
    return good, other


def _ordered(doc, key, name, good, other):
    seen, out = set(), []
    for r in sorted(good, key=lambda r: (r[name].casefold(), r[name])):
        k = r[name].casefold()
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    doc[key] = out + other
    return doc


def build(doc, kind, key, level, why):
    """-> a copy of the owner's document with the rule set (replacing the same glob or term); unknown keys kept. A rule
    it replaces never comes out lower (P2 #3): the higher of the old and the new level is kept (cmd_set refuses the
    lowering outright, so this only guards a library caller)."""
    new = dict(doc)
    name, listkey = ("term", "terms") if kind == "term" else ("glob", "paths")
    good, other = _rules(new, listkey, name)
    level = LV.top(level, *existing_levels(doc, kind, [key]))
    good = [r for r in good if r[name].casefold() != key.casefold()]
    rule = {name: key, "level": level}
    if why:
        rule["why"] = why
    good.append(rule)
    for k in ("paths", "terms"):
        new.setdefault(k, [])
    return _ordered(new, listkey, name, good, other)


def build_remove(doc, kind, keys):
    """-> (document without the rule, how many rules were removed). Only a rule the farm ignores (no valid level) may
    be removed: removing a live owner rule lowers a level, which is the owner's hand edit (P2 #3, raises Refused)."""
    held = existing_levels(doc, kind, keys)
    if held:
        raise Refused(lowering(kind, keys[0], "remove it (it is %s now)" % LV.top(*held), "the vault"))
    new = dict(doc)
    name, listkey = ("term", "terms") if kind == "term" else ("glob", "paths")
    good, other = _rules(new, listkey, name)
    drop = {k.casefold() for k in keys}
    keep = [r for r in good if r[name].casefold() not in drop]
    for k in ("paths", "terms"):
        new.setdefault(k, [])
    return _ordered(new, listkey, name, keep, other), len(good) - len(keep)


def existing_levels(doc, kind, keys):
    """-> the levels (as the farm reads them) of the owner's rules for any of `keys`, case-blind."""
    name, listkey = ("term", "terms") if kind == "term" else ("glob", "paths")
    want = {k.casefold() for k in keys}
    good, _other = _rules(doc, listkey, name)
    return [LV.norm(r.get("level")) for r in good if r[name].casefold() in want and LV.norm(r.get("level"))]


def lowering(kind, key, what, vault):
    """P2 #3: the refusal for a change that would LOWER an owner rule (remove it, or set it lower). A lower data level
    lets more reach a hosted engine, so it is never a session's command: the vault write queue refuses it too."""
    return ("%s %s is an owner rule; this would %s, which lowers a data level. That is the owner's change, not this "
            "tool's: edit %s by hand (or accept the escalated write at a terminal with `gt_broker.py accept`). "
            "Raising a level is free. Nothing was changed." % ("term" if kind == "term" else "path", key, what,
                                                              owner_file(vault)))


def dump(doc):
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def check_loads(content, expect):
    """Load `content` with the real load_map from a throwaway folder (never the vault) and check that every rule in
    `expect` ([("paths"|"terms", casefolded key, level)], present or absent as the caller says) reads back."""
    with tempfile.TemporaryDirectory(prefix="gt-levelset-check-") as d:
        with open(os.path.join(d, FILE), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        m = LV.load_map(d)
    for lst, key, level, present in expect:
        level = "L5" if level == "L6" else level      # this throwaway folder is not the configured vault: L6 reads L5
        name = "term" if lst == "terms" else "glob"
        pool = m["terms"] if lst == "terms" else m["vault_paths"]
        have = any(r[name] == key.casefold() and r["level"] == level for r in pool)
        if present and not have:
            raise Refused("the new map did not load back with the rule %r at %s; nothing was written" % (key, level))
    return m


def core_scripts_dir():
    """gt core's scripts folder, found the way the farm finds gt_secrets (gt_farm_send.core_scripts_dir)."""
    try:
        import gt_farm_send as FS
        return FS.core_scripts_dir()
    except Exception:                                    # noqa: BLE001 -- reported by the caller
        return None


def _run(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=300)


def apply_through_queue(vault, content_file):
    """Queue a whole-file replace of <vault>/farm-levels.json and drain the queue. -> (ok, message). The vault file is
    never opened for writing here."""
    d = core_scripts_dir()
    queue = os.path.join(d, "gt_write_queue.py") if d else None
    broker = os.path.join(d, "gt_broker.py") if d else None
    if not queue or not os.path.isfile(queue) or not os.path.isfile(broker):
        return False, "gt core's gt_write_queue.py / gt_broker.py were not found; nothing was written"
    q = _run([sys.executable, queue, "--vault", vault, "--path", FILE, "--op", "replace-file",
              "--content-file", content_file, "--session", "farm-levelset",
              "--hint", "farm-levels.json written by gt_farm_levelset.py"])
    if q.returncode != 0:
        why = (q.stderr or q.stdout or "").strip().splitlines()
        return False, "the vault write queue refused the write: %s" % (why[-1] if why else "exit %d" % q.returncode)
    b = _run([sys.executable, broker, "drain", "--vault", vault])
    if b.returncode != 0:
        why = (b.stderr or b.stdout or "").strip().splitlines()
        return False, "queued, but the drain did not apply it (%s); run `gt_broker.py drain --vault %s` or see the conflict" % (
            why[-1] if why else "exit %d" % b.returncode, vault)
    return True, "applied through the vault write queue"


def write_as_owner(vault, content, expect, what):
    """The one write that does not go through the queue: setting L6, which the queue refuses from anyone. A person at
    a terminal confirms it as every owner-only farm change is confirmed (gt_farm_table_write: typed code, then gt
    unlock). -> (ok, message)."""
    import gt_farm_table_write as TW                                  # noqa: PLC0415
    if not TW.person_present():
        return False, "L6 is the owner's block: run this yourself, in your own terminal (typed code, then gt unlock)"
    check_loads(content, expect)
    path = owner_file(vault)
    before = _bytes(path)
    refused = TW.person_check(what)
    if refused:
        return False, refused
    if _bytes(path) != before:
        return False, "%s changed while you were confirming; nothing was written, run it again" % FILE
    fd, tmp = tempfile.mkstemp(prefix=".farm-levels-", suffix=".json", dir=vault)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return True, "written with your confirmation"


def _bytes(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def write_map(vault, content, expect):
    """Validate, queue, drain, verify. -> (ok, message)."""
    check_loads(content, expect)
    tmpdir = tempfile.gettempdir()
    if LV._under(os.path.realpath(tmpdir), vault):
        raise Refused("the temp folder is inside the vault; refusing to stage the file there")
    fd, tmp = tempfile.mkstemp(prefix="farm-levels-", suffix=".json", dir=tmpdir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        ok, msg = apply_through_queue(vault, tmp)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    if not ok:
        return False, msg
    try:
        with open(owner_file(vault), encoding="utf-8") as fh:
            same = fh.read() == content
    except OSError:
        same = False
    if not same:
        return False, "the queue ran, but %s does not hold the new map yet (a claim or conflict held it; see gt_broker.py)" % FILE
    return True, msg


# ---- output -----------------------------------------------------------------------------

def effective(vault, path):
    m = LV.load_map(vault)
    return LV.level_of_path(path, vault, m)


def show_effective(vault, kind, key):
    if kind == "term":
        m = LV.load_map(vault)
        hit = [r for r in m["terms"] if r["term"] == key.casefold()]
        print("effective now: a packet naming %r is at least %s" % (key, hit[0]["level"] if hit else "(no rule)"))
        return
    probe = key
    if any(c in key for c in WILD):
        files, _cut = matching_files(vault, key)
        if not files:
            print("effective now: no file matches %s yet" % key)
            return
        probe = files[0]
    lv, why = effective(vault, os.path.join(vault, probe))
    print("effective now: %s -> %s (%s)" % (probe, LV.label(lv), why))


def cmd_set(a):
    vault = need_vault(a.vault)
    if a.term is not None:
        if len(a.args) != 1:
            raise Refused("usage: set --term TEXT LEVEL --vault V")
        kind, key, level = "term", clean_term(a.term), need_level(a.args[0])
    else:
        if len(a.args) != 2:
            raise Refused("usage: set PATH_OR_GLOB LEVEL --vault V")
        kind, key, level = "path", clean_glob(a.args[0], vault), need_level(a.args[1])
    why = clean_why(a.why)
    sentence, changes = effect_line(kind, vault, key, level)
    doc, existed = read_owner(vault)
    held = [lv for lv in existing_levels(doc, kind, [key]) if LV.rank(lv) > LV.rank(level)]
    if held:
        raise Refused(lowering(kind, key, "set it to %s (it is %s now)" % (level, LV.top(*held)), vault))
    new = build(doc, kind, key, level, why)
    expect = [("terms" if kind == "term" else "paths", key, level, True)]
    if level == "L6":
        ok, msg = write_as_owner(vault, dump(new), expect, "set an L6 rule (your block) in %s" % FILE)
    else:
        ok, msg = write_map(vault, dump(new), expect)
    if not ok:
        print("not set: %s" % msg, file=sys.stderr)
        return 1
    print("set %s %s at %s%s (%s)" % ("term" if kind == "term" else "path", key, level,
                                      "" if existed else " (created %s)" % FILE, msg))
    print(("note: " if not changes else "effect: ") + sentence)
    if not changes:
        print("note: a rule can only raise a level; this one is kept and harmless, and it lowers nothing")
    show_effective(vault, kind, key)
    return 0


def cmd_remove(a):
    vault = need_vault(a.vault)
    if a.term is not None:
        if a.args:
            raise Refused("usage: remove --term TEXT --vault V")
        kind, keys = "term", [clean_term(a.term)]
    else:
        if len(a.args) != 1:
            raise Refused("usage: remove PATH_OR_GLOB --vault V")
        g = clean_glob(a.args[0], vault, for_remove=True)
        kind, keys = "path", [g, g.rstrip("/") + "/*"]
    doc, existed = read_owner(vault)
    held = existing_levels(doc, kind, keys)
    if held:
        raise Refused(lowering(kind, keys[0], "remove it (it is %s now)" % LV.top(*held), vault))
    new, n = build_remove(doc, kind, keys)
    if not n:
        print("no such rule in %s: %s" % (owner_file(vault), keys[0]), file=sys.stderr)
        return 1
    ok, msg = write_map(vault, dump(new), [])
    if not ok:
        print("not removed: %s" % msg, file=sys.stderr)
        return 1
    print("removed %d rule%s for %s (%s)" % (n, "" if n == 1 else "s", keys[0], msg))
    show_effective(vault, kind, keys[0].rstrip("/*") if kind == "path" and keys[0].endswith("/*") else keys[0])
    return 0


def cmd_list(a):
    vault = need_vault(a.vault)
    doc, existed = read_owner(vault)
    cv = LV.configured_vault()
    if not existed:
        print("%s does not exist: no owner rules (the shipped map alone applies)" % owner_file(vault))
        return 0
    if not (cv and LV._same(cv, vault)):
        print("note: %s is not the configured vault, so the shipped vault-note rules (L1) do not apply to it" % vault)
    good, other = _rules(doc, "paths", "glob")
    tgood, tother = _rules(doc, "terms", "term")
    print("%s: %d path rule%s, %d term rule%s" % (owner_file(vault), len(good), "" if len(good) == 1 else "s",
                                                  len(tgood), "" if len(tgood) == 1 else "s"))
    m = LV.load_map(vault)
    for r in sorted(good, key=lambda r: r["glob"].casefold()):
        lv = LV.norm(r.get("level"))
        if not lv:
            print("  path %-40s %-8s ignored: not a level (%r)" % (r["glob"], "?", r.get("level")))
            continue
        files, _cut = matching_files(vault, r["glob"])
        sm = shipped_map()
        if files:
            shipped = collections.Counter(LV.level_of_path(os.path.join(vault, f), vault, sm)[0] for f in files)
            eff = collections.Counter(LV.level_of_path(os.path.join(vault, f), vault, m)[0] for f in files)
            s_txt, e_txt, n_txt = _levels_text(shipped), _levels_text(eff), "%d files" % len(files)
            changes = any(LV.rank(lv) > LV.rank(l) for l in shipped)
        else:
            got = LV.level_of_path(os.path.join(vault, r["glob"]), vault, sm)[0]
            s_txt = got
            e_txt = LV.level_of_path(os.path.join(vault, r["glob"]), vault, m)[0]
            n_txt, changes = "no file yet", LV.rank(lv) > LV.rank(got)
        print("  path %-40s %s  shipped: %s  effective: %s  (%s)%s%s" % (
            r["glob"], lv, s_txt, e_txt, n_txt, "" if changes else "  changes nothing",
            "  -- " + r["why"] if r.get("why") else ""))
    for r in sorted(tgood, key=lambda r: r["term"].casefold()):
        lv = LV.norm(r.get("level"))
        if not lv:
            print("  term %-40s ?   ignored: not a level (%r)" % (r["term"], r.get("level")))
            continue
        sentence, changes = term_effect(r["term"], lv)
        print("  term %-40s %s  %s%s" % (r["term"], lv, sentence, "  -- " + r["why"] if r.get("why") else ""))
    for r in other + tother:
        print("  ignored by the farm (not a valid rule): %s" % json.dumps(r, ensure_ascii=False)[:120])
    return 0


def cmd_explain(a):
    vault = need_vault(a.vault)
    if len(a.args) != 1 or not str(a.args[0]).strip():
        raise Refused("usage: explain PATH --vault V")
    path = a.args[0]
    probe = path if os.path.isabs(os.path.expanduser(path)) else os.path.join(vault, path)
    m = LV.load_map(vault)
    lv, why = LV.level_of_path(probe, vault, m)
    print("%s -> %s" % (path, LV.label(lv)))
    print("because: %s" % why)
    if why.endswith((LV.OWNER_MARK, LV.OTHER_MARK)):
        forms = LV._forms(probe, vault)
        if forms:
            for r in m["vault_paths"]:
                if r["level"] == lv and LV._match(r, forms[1]):
                    print("rule: %s %s  (your %s)" % (r["glob"], r["level"], FILE))
                    break
    slv, swhy = LV.level_of_path(probe, vault, shipped_map())
    if slv == lv and not why.endswith((LV.OWNER_MARK, LV.OTHER_MARK)):
        print("the shipped map gives the same level; no rule of yours matters here")
    else:
        print("shipped map alone: %s (%s)" % (slv, swhy))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_farm_levelset.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("set", "list", "remove", "explain"):
        p = sub.add_parser(name)
        p.add_argument("--vault", required=True, help="the vault holding farm-levels.json (always explicit)")
        if name in ("set", "remove"):
            p.add_argument("--term", help="a term instead of a path")
        if name == "set":
            p.add_argument("--why", default="", help="one line saying why")
        if name != "list":
            p.add_argument("args", nargs="*", help={"set": "PATH_OR_GLOB LEVEL (or LEVEL with --term)",
                                                    "remove": "PATH_OR_GLOB", "explain": "PATH"}[name])
    a = ap.parse_args(argv)
    try:
        return {"set": cmd_set, "remove": cmd_remove, "list": cmd_list, "explain": cmd_explain}[a.cmd](a)
    except Refused as e:
        print("refused: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
