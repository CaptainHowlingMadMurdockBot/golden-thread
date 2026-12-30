#!/usr/bin/env python3
"""gt_farm_corpus.py -- the sealed review terminal for the hosted farm manifest (0.23.0, hosted vault answers design
rev 4 K1, K2, K4; unit U3).

    python3 -I <installed gt_farm_corpus.py> review|settings|trust <hex id>

Exactly that command line: no path argument and no option (the authority's sign_farm_corpus checks the same shape,
the real path of this file and that a person's terminal started it). The id (8 to 64 lowercase hex) names the run; the
window shows it so the owner can match it to whoever opened the window. Nothing is read by it. The environment is
closed first (gt_farm_env: every GT_* and other unkept variable is gone), so settings come only from
~/.claude/vault-config.json (vault_path, farm_services). It runs only with a terminal on stdin and stdout.

What one run does, asking the person at each step (any answer `q` quits with nothing signed):
  1. hosted rows: keep the signed rows, or choose from the services table (a row is offered only when
     gt_farm_corpus_lib.manifest_row accepts it: hosted, key FILE in the farm keys folder; a refused row is named
     with its reason). Each row is shown with its api, origin, Hugging Face repo and provider, which are signed with it: the
     broker's send checks read them from the signed row only. An installed manifest of the older format (rows
     without them) is not used: the rows are chosen again;
  2. unattended: keep, renew for 30 days, off, or `U ENGINE [DAYS]`; then the job classes (U11, variant V): keep,
     `-` none, or `CLASS=ROW, ...` -- each shipped farm_job class (or `default`, the farm packets' class) bound to ONE
     signed row; a class whose row is no longer signed is dropped; then the standing engines (farm packets go to
     them with no hold): keep, `-` none, or `ROW, ...`;
  3. the published source root (design 46 part 2): keep the signed one, `-` none, or an absolute folder that is its
     own real path (no link on the way); gt files under it that gt_published.is_published accepts count as L0 public
     (the never-send list must be set too, or none does);
  4. folders to review (remembered in the corpus folder for next time);
  5. the files: every file of the signed manifest and every text file under those folders is read ONCE; those bytes
     are shown, hashed and snapshotted (a later change on disk does not reach the manifest). Unchanged files that no
     session wrote since the last signing are kept without asking; a changed file is shown as a diff against its
     snapshot; a new file, or one a session wrote since the last signing, is shown whole. Accept one by one, or all
     at once after all are shown -- a file holding control bytes (gt_farm_render.control_kinds) is always shown and
     asked on its own. A file left out, deleted or no longer readable drops out of the manifest;
  6. the summary, then one Touch ID / Windows Hello through gt unlock (gt_integrity.sign_farm_corpus; the authority
     words the prompt itself), then gt_farm_corpus_lib.install.
Provenance: `session` when the session-write note shows a session wrote the file since the last signing (since the
note began, for a new file; a note that cannot prove otherwise counts as written), or the entry was `session` before;
else `owner`. The note never forgets a write when it rotates (gt_write_queue: carried.json), so the label does not flip
to `owner` because time passed or because something outside gt touched the file. A `session` label clears only when
the owner, answering one by one, accepts the file with `o` (yes, and label it written by the owner).

TRUST MARKS (owner 2026-11-30): where a machine can sign, every engine's trust and clearance is read from this
manifest alone. `trust` is the setup question: each row of the owner-confirmed service table (local or hosted) with no
signed mark for the engine it describes now is asked about, one at a time, with gt_farm_setup.trust_question; only the
word `yes` marks it trusted (cleared: its row's `cleared` cell, else L3; its set-trust mark with it, said in the
question). A typed `no` is signed as not trusted (L0, no flagged packet), so it is asked about once; after the signature
the run says how `settings` changes it. Any other answer signs nothing for that engine.
After those questions `trust` lists by number the signed LOCAL marks the owner may still trust, and asks once which
(owner 2026-12-13): a mark not trusted, or one trusted at L3 without the flagged mark; never one trusted below L3 (the
offer promises the owner's own code and vaguely flagged packets, and below L3 neither is ever sent), nor one answered in
this run, nor a hosted mark, nor one that does not describe a row of the table now (the row changed or left it). Enter
picks none; a pick becomes trusted, cleared L3, with the flagged mark; any answer but listed numbers signs nothing at
all. The picks are signed with the answers, by the one signature.
The marks are listed, then signed; the hosted rows, permissions, classes, files and source root stay as signed (a file
changed since its review drops out, as in `review`) and no hosted engine is added. `review` and `settings` keep the
signed marks; `settings` changes one: NAME=no, L0 to L3, flagged or unflagged. A row whose name no mark can carry
(gt_integrity.farm_mark_name_problem) is not asked about: it is named with what to rename, again before the
signature, and `trust` ends 1 while the other engines are signed.

Exit: 0 signed and installed, or nothing to sign | 1 refused or quit | 2 usage.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)                 # -I leaves the script's folder off sys.path
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm or core module
gt_farm_env.enter(__name__)  # noqa: E402 -- run as the sealed program: every GT_* and unkept variable is gone

import json  # noqa: E402
import re  # noqa: E402
import time  # noqa: E402

import gt_farm_corpus_lib as L  # noqa: E402
import gt_farm_render as R  # noqa: E402

# review: asks only which engines to approve (owner 2026-11-26). settings: every other choice, any time later.
# trust: asks only the trust question about unmarked engines, then which signed local engines to trust by number
# (owner 2026-12-13), and signs the marks (owner 2026-11-30).
SUBCOMMANDS = ("review", "settings", "trust")
ID_RE = re.compile(r"\A[0-9a-f]{8,64}\Z")             # the authority's FARM_ARGV_ID
USAGE = "usage: python3 -I gt_farm_corpus.py review|settings|trust <hex id>   (8 to 64 lowercase hex; nothing else)"
TEXT_EXT = (".md", ".txt", ".log")
FOLDERS = "folders.json"
DAY = 86400
MAX_DAYS = 30
# the file review screen in colour (gt_farm_render.paint): set True only by main(), for `settings` (the command that
# shows files to review), when stdin and stdout are terminals, NO_COLOR is not set and TERM is not "dumb"
_COLOUR = False


class Quit(Exception):
    pass


def vault_config(home=None):
    try:
        with open(os.path.join(L.home_dir(home), ".claude", "vault-config.json"), encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def row_line(r):
    """One signed row as the owner reads it before signing: every field the send checks use, origin, Hugging Face
    repo, api and provider included (a blank one is said, never left out)."""
    line = "%s: %s model %s key %s api %s" % (R.name(r["name"]), R.name(r["base_url"]), R.name(r["model"]),
                                              R.name(r["key_ref"]), R.name(r["api"]))
    line += " origin %s hf_repo %s provider %s" % (R.name(r["origin"]) if r["origin"] else "(none)",
                                                   R.name(r["hf_repo"]) if r["hf_repo"] else "(none)",
                                                   R.name(r["provider"]) if r["provider"] else "(none)")
    if r["extras"]:
        line += " extras " + R.name(json.dumps(r["extras"], sort_keys=True, separators=(",", ":")))
    return line


def services_path(vault, home):
    """-> the configured service table's path."""
    p = vault_config(home).get("farm_services")
    if not p:
        raise L.CorpusError("vault-config.json names no farm_services table")
    p = os.path.expanduser(str(p))
    return p if os.path.isabs(p) else os.path.join(vault, p)


def services_rows(vault, home):
    """-> ({name: manifest row} offered, [(name, reason)] refused) from the services table."""
    p = services_path(vault, home)
    import gt_farm_send as FS                           # noqa: PLC0415 -- its table parser and row reading
    try:
        raw = FS.parse_services(p)
    except SystemExit as e:
        raise L.CorpusError("the services table cannot be used: %s" % e)
    ok, refused = {}, []
    for row in raw:
        try:
            eng = FS.engine_from_row(row)
        except SystemExit as e:
            refused.append((row.get("name", "?"), str(e)))
            continue
        if eng.get("local") or eng.get("transport") == "lotr":
            continue
        try:
            ok[eng["name"]] = L.manifest_row(eng, home)
        except L.CorpusError as e:
            refused.append((eng["name"], str(e)))
    return ok, refused


def pick(ans, names):
    """-> the names chosen by `ans`: numbers and ranges from the shown list, `all`, or names. Else CorpusError."""
    if ans == "all":
        return list(names)
    out = []
    for part in (p.strip() for p in ans.split(",") if p.strip()):
        m = re.fullmatch(r"([0-9]{1,3})(?:-([0-9]{1,3}))?", part)
        if m and 1 <= int(m.group(1)) <= int(m.group(2) or m.group(1)) <= len(names):
            out += names[int(m.group(1)) - 1:int(m.group(2) or m.group(1))]
        elif part in names:
            out.append(part)
        else:
            raise L.CorpusError("not an offered row: %s" % part)
    if not out:
        raise L.CorpusError("not an offered row: (none given)")
    return list(dict.fromkeys(out))


def choose_rows(cur, vault, home, ask, say):
    if cur:
        say("Hosted rows now signed:")
        for r in cur["manifest"]["rows"]:
            say("  " + row_line(r))
        if ask("Hosted rows [Enter = keep, e = choose again]: ") != "e":
            return cur["manifest"]["rows"]
    ok, refused = services_rows(vault, home)
    say("Hosted rows in the services table that can be signed:")
    for r in ok.values():
        say("  " + row_line(r))
    for n, why in refused:
        say("  not offered: %s -- %s" % (R.name(n), R.name(why)))
    if not ok:
        if cur and L.marks_of(cur["manifest"]):
            return []                                       # local engines only: their marks, and no hosted row
        raise L.CorpusError("no hosted row can be signed (each needs a key file in %s)" % L.keys_dir(home))
    offered = list(ok)
    for i, n in enumerate(offered, 1):
        say("  %2d. %s" % (i, R.name(n)))
    ans = ask("Rows to sign [Enter = all %d, or numbers like 1,3-5]: " % len(offered))
    return [ok[n] for n in (pick(ans, offered) if ans else offered)]


def choose_unattended(cur, rows, now, ask, say):
    old = L.unattended_block(cur["manifest"], now) if cur else None
    names = [r["name"] for r in rows]
    if old and old["engine"] in names:
        say("Unattended now: %d a day on %s until %s UTC." % (old["U"], R.name(old["engine"]), _utc(old["expires_at"])))
        ans = ask("Unattended [Enter = keep, r = renew 30 days, n = off, or: U ENGINE [DAYS]]: ")
        if ans == "":
            return old
        if ans == "r":
            return dict(old, expires_at=int(now) + MAX_DAYS * DAY)
    else:
        ans = ask("Unattended [Enter = off, or: U ENGINE [DAYS]]: ")
        if ans == "":
            return None
    if ans == "n":
        return None
    parts = ans.split()
    try:
        if not 2 <= len(parts) <= 3 or parts[1] not in names:
            raise ValueError
        u, days = int(parts[0]), int(parts[2]) if len(parts) == 3 else MAX_DAYS
        if not 1 <= days <= MAX_DAYS:
            raise ValueError
    except ValueError:
        raise L.CorpusError("unattended is: U (a whole number) ENGINE (a signed row) [DAYS, 1 to %d]" % MAX_DAYS)
    return {"U": u, "expires_at": int(now) + days * DAY, "engine": parts[1]}


def choose_classes(cur, rows, ask, say):
    """U11 (K6): -> {class: row} -- each farm_job class (L.job_contracts) or `default` (the farm packets' class) bound
    to ONE signed row. Enter keeps the signed classes whose row is still signed, `-` removes them all, else
    CLASS=ROW pairs; anything else (an unknown class or row, a class twice) is refused."""
    names = {r["name"] for r in rows}
    old = (cur or {}).get("manifest", {}).get("classes") or {}
    kept = {k: v for k, v in old.items() if v in names}
    for k in sorted(set(old) - set(kept)):
        say("  class %s dropped: its row is no longer signed" % R.name(k))
    if kept:
        say("Job classes now signed: " + ", ".join("%s=%s" % (R.name(k), R.name(v)) for k, v in sorted(kept.items())))
    ans = ask("Job classes [Enter = keep, - = none, or CLASS=ROW, ...]: ")
    if ans == "":
        return kept
    if ans == "-":
        return {}
    known, out = set(L.job_contracts()) | {"default"}, {}
    for pair in (p.strip() for p in ans.split(",")):
        k, _, v = pair.partition("=")
        k, v = k.strip(), v.strip()
        if k not in known or v not in names or k in out:
            raise L.CorpusError("job classes are CLASS=ROW pairs, each class once: CLASS one of %s, ROW a signed row"
                                % ", ".join(sorted(known)))
        out[k] = v
    return out


def choose_standing(cur, rows, ask, say):
    """Owner 2026-11-26: -> the signed rows farm packets reach with no hold, no count and no expiry. Enter keeps the
    signed choice (the first signing: all), `-` removes them all, else numbers or names."""
    names = [r["name"] for r in rows]
    old = [n for n in L.standing_engines((cur or {}).get("manifest")) if n in names] if cur else list(names)
    say("Standing engines get farm packets without asking you (the secret scan, scrub and spend cap stay; L3, L5 and "
        "L6 never go):")
    for i, n in enumerate(names, 1):
        say("  %2d. %s" % (i, R.name(n)))
    ans = ask("Standing engines [Enter = %s, - = none, or numbers]: "
              % ("keep the signed ones" if cur else "all %d" % len(names)))
    if ans == "":
        return old
    if ans == "-":
        return []
    return sorted(pick(ans, names))


def choose_default(classes, rows, ask, say):
    """With more than one row, farm packets need a default engine. -> classes with `default` set."""
    names = [r["name"] for r in rows]
    if len(names) < 2 or "default" in classes:
        return classes
    for i, n in enumerate(names, 1):
        say("  %2d. %s" % (i, R.name(n)))
    # Enter takes the owner's own sign-in (the ChatGPT plan) when there is one: no number to remember
    first = next((i for i, r in enumerate(rows, 1) if r["key_ref"] in L.TOKEN_STORE_REFS), 1)
    ans = ask("Engine for farm packets [Enter = %d. %s, or a number]: " % (first, R.name(names[first - 1])))
    return dict(classes, default=pick(ans or str(first), names)[0])


def choose_source_root(cur, ask, say):
    """Design 46 part 2: -> the folder whose published gt files are L0, or None. Enter keeps the signed one (when there
    is one), `-` removes it, else an absolute path that is a real folder and its own real path (no link anywhere on
    the way: the level code checks the same at every use). Anything else is refused."""
    old = (cur or {}).get("manifest", {}).get("source_root")
    if old:
        say("Published source root now signed: %s" % R.name(old))
    ans = ask("Published source root (gt files under it count as public L0) [Enter = keep, - = none, or a folder]: ")
    if ans == "":
        return old
    if ans == "-":
        return None
    p = os.path.normpath(ans)
    if not os.path.isabs(ans) or p != ans.rstrip("/") or not os.path.isdir(p) or os.path.realpath(p) != p:
        raise L.CorpusError("the source root must be an absolute folder that is its own real path (no link, no . or ..)")
    try:
        L._gi()._fc_root(p)
    except ValueError as e:
        raise L.CorpusError(str(e))
    return p


def _utc(t):
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(t))


def choose_folders(vault, home, ask, say):
    p = os.path.join(L.corpus_dir(home), FOLDERS)
    try:
        with open(p, encoding="utf-8") as fh:
            last = [f for f in json.load(fh) if isinstance(f, str)]
    except (OSError, ValueError, TypeError):
        last = []
    ans = ask("Folders to review (vault-relative, comma-separated; - for none) [%s]: " % R.name(", ".join(last)))
    folders = last if ans == "" else [] if ans == "-" else [f.strip().strip("/") for f in ans.split(",") if f.strip()]
    root, good = os.path.realpath(vault), []
    for f in folders:
        lex = os.path.join(root, *f.split("/"))
        if any(s in ("", ".", "..") for s in f.split("/")) or os.path.isabs(f) or os.path.realpath(lex) != lex \
                or not os.path.isdir(lex):
            say("  skipped folder %s: not a folder really inside the vault" % R.name(f))
            continue
        good.append(f)
    return good, p


def walk(vault, folders):
    root, out = os.path.realpath(vault), set()
    for f in folders:
        for d, dirs, files in os.walk(os.path.join(root, *f.split("/"))):     # links to folders are not followed
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            for n in files:
                if not n.startswith(".") and n.lower().endswith(TEXT_EXT):
                    out.add(os.path.relpath(os.path.join(d, n), root).replace(os.sep, "/"))
    return out


def candidates(vault, cur, folders, home, say):
    """-> (kept {path: (entry, bytes)}, to review [dict], dropped [(path, reason)])."""
    sw = L._wq().SessionWrites(home)
    root = os.path.realpath(vault)
    old = {e["path"]: e for e in cur["manifest"]["files"]} if cur else {}
    since = cur["installed_at"] if cur else None
    kept, review, dropped = {}, [], []
    for path in sorted(set(old) | walk(vault, folders)):
        try:
            ent, data = L.file_entry(vault, path)
        except L.CorpusError as e:
            if path in old:
                dropped.append((path, str(e)))
            else:
                say("  skipped %s" % R.name(str(e)))
            continue
        absp = os.path.join(root, *path.split("/"))
        prev = old.get(path)
        written = sw.written_since(absp, since if prev else sw.horizon)    # a new file: ever, by the note
        if prev and prev["sha256"] == ent["sha256"] and not written:
            kept[path] = (prev, data)
            continue
        ent["provenance"] = "session" if written or (prev or {}).get("provenance") == "session" else "owner"
        before = None
        if prev and prev["sha256"] != ent["sha256"]:
            try:
                before = L.read_snapshot(cur["manifest"], path, home, current=cur)
            except L.CorpusError:
                pass
        status = "new" if not prev else "changed" if prev["sha256"] != ent["sha256"] else \
            "written by a session since it was signed"
        review.append({"path": path, "entry": ent, "data": data, "status": status, "before": before,
                       "kinds": R.control_kinds(data)})
    return kept, review, dropped


_DIFF_TAGS = (("@@", "head"), ("-", "del"), ("+", "add"))


def _diff_row(ln):
    """A diff row, already escaped and wrapped, painted by its tag through gt_farm_render.paint alone; any other row
    unchanged. The tag itself (`@@`, `-`, `+`) stays the first characters of the row, as generated by render_diff,
    and everything after it is painted: the row still starts with its tag, and removing the colour codes gives back
    exactly `ln`."""
    for tag, kind in _DIFF_TAGS:
        if ln.startswith(tag):
            return tag + R.paint(ln[len(tag):], kind)
    return ln


def _file_row(ln):
    """A whole-file row, already escaped and wrapped: the gutter as is, the text after ` | ` as context."""
    gutter, sep, text = ln.partition(" | ")
    return gutter + sep + R.paint(text, "context") if sep else ln


def show(c, say):
    colour = _COLOUR
    say("=" * 60)
    head = "%s  [%s]  %d bytes  sha256 %s  written by: %s" % (R.name(c["path"]), c["status"], len(c["data"]),
                                                               c["entry"]["sha256"][:16], c["entry"]["provenance"])
    say(R.paint(head, "head") if colour else head)
    if c["kinds"]:
        flag = "  holds %s: accepted only on its own" % ", ".join(c["kinds"])
        say(R.paint(flag, "flag") if colour else flag)
    if c["before"] is not None:
        say("  changes against the signed copy:")
        lines = R.render_diff(c["before"], c["data"])
        paint = _diff_row
    else:
        lines = R.render(c["data"])
        paint = _file_row
    for ln in lines:
        say(paint(ln) if colour else ln)


def default_source_root(home):
    """-> the folder gt itself is installed from (Claude Code's directory marketplace), as a real path, or None. Only a
    proposal: it is shown on the one screen and in the Touch ID sheet before anything is signed."""
    try:
        base = home or os.path.expanduser("~")
        with open(os.path.join(base, ".claude", "plugins", "known_marketplaces.json"), encoding="utf-8") as fh:
            src = json.load(fh)["golden-thread-plugin"]["source"]
        if src.get("source") != "directory":
            return None
        root = os.path.realpath(src["path"])
        sub = os.path.join(root, "golden-thread-plugin")
        root = os.path.realpath(sub) if os.path.isdir(sub) else root
        if not os.path.isdir(root):
            return None
        L._gi()._fc_root(root)
        return root
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def engines_only(cur, vault, home, ask, say, now):
    """The whole screen (owner 2026-11-26): a numbered list of engines, then "ready to sign". Everything else is
    behind the scenes: what was signed is kept, the chosen engines need no approval per packet, the published source
    root is the signed one or the folder gt is installed from, and no vault file is added or newly accepted."""
    signed = {r["name"]: r for r in cur["manifest"]["rows"]} if cur else {}
    try:
        ok, _ = services_rows(vault, home)
    except L.CorpusError:
        if not signed:
            raise
        ok = {}
    offered = dict(ok, **signed)                          # a signed row stays exactly as signed
    if not offered:
        raise L.CorpusError("no hosted row can be signed (each needs a key file in %s)" % L.keys_dir(home))
    names = sorted(offered)
    for i, n in enumerate(names, 1):
        say("%2d. %s" % (i, R.name(n)))
    ans = ask("Engines [Enter = all, or numbers like 1,3-5]: ")
    chosen = set(pick(ans, names) if ans else names)
    rows = [offered[n] for n in names if n in chosen]
    m = (cur or {}).get("manifest") or {}
    classes = {k: v for k, v in (m.get("classes") or {}).items() if v in chosen}
    if len(rows) > 1 and "default" not in classes:
        classes["default"] = next((r["name"] for r in rows if r["key_ref"] in L.TOKEN_STORE_REFS), rows[0]["name"])
    # a permission narrowed earlier (in `settings`) stays narrowed; only an engine never signed before is added
    narrowed = set(L.standing_engines(m)) if cur else set()
    standing = sorted(n for n in chosen if n in narrowed or n not in signed)
    folders, folders_file = choose_folders(vault, home, lambda prompt: "", lambda *_: None)
    kept, _, _ = candidates(vault, cur, folders, home, lambda *_: None)
    unattended = L.unattended_block(m, now) if cur else None
    if unattended and unattended.get("engine") not in chosen:
        unattended = None
    man = L.build_manifest(rows, [e for e, _ in kept.values()], unattended, classes or None, now,
                           m.get("source_root") or default_source_root(home), standing, m.get("marks"))
    if cur and L.digest(man) == cur["digest"]:
        say("Already signed: nothing to change.")
        return 0
    if ask("Ready to sign? [y/N]: ").lower() != "y":
        raise Quit()
    return _sign(man, {p: d for p, (_, d) in kept.items()}, home, now, folders, folders_file, say)


def ask_marks(signed, vault, home, ask, say, current=None):
    """-> ({name: mark} for each engine the owner just typed yes or no for, [words for each row whose name cannot be
    signed], {name: the `settings` answers that would trust each no}):
    asked about every row of the owner-confirmed table with no signed mark for the engine it describes now. Questions
    come only from bytes the owner confirmed. `current` (a set, when given) gains the name of each row whose signed
    mark does describe it now."""
    import gt_farm_hostgate as HG                           # noqa: PLC0415
    import gt_farm_levels as LV                             # noqa: PLC0415
    import gt_farm_setup as SU                              # noqa: PLC0415 -- the question setup asks
    path = services_path(vault, home)
    try:
        rows, stale, _texts = HG.read_table_set(path)
    except (Exception, SystemExit) as e:                    # noqa: BLE001
        raise L.CorpusError("the services table cannot be used (%s)" % type(e).__name__)
    if stale:
        raise L.CorpusError("%s; review the table with gt_farm_table_write.py apply first" % stale)
    escape = L._gi().farm_escape
    said, refused, changes = {}, [], {}
    plain = SU.one_engine(rows)
    for row in rows:
        name, cleared = row["name"], str(row.get("cleared") or "").strip().upper()
        bad = L._gi().farm_mark_name_problem(name)
        if bad:
            refused.append(bad)
            say("not asked, it stays untrusted: " + bad)
            continue
        try:
            engine, hosts = SU._judged(row)
        except (Exception, SystemExit) as e:                # noqa: BLE001 -- the farm refuses the row
            say("%s not asked: the farm cannot read its row: %s" % (R.name(name), R.name(str(e))))
            continue
        if name in signed and HG.mark_matches(signed[name], engine):
            if current is not None:
                current.add(name)
            continue
        if cleared and cleared not in LV.CLEARANCES:
            say("%s not asked: its cleared cell is %s, not one of %s; correct it in the table"
                % (R.name(name), R.name(cleared), ", ".join(LV.CLEARANCES)))
            continue
        flagged = bool(engine["local"]) and HG.row_trusted(row)
        mark = HG.mark_of(row, engine, cleared or SU.DEFAULT_CLEARED, True, flagged)
        try:
            L.check({"v": 1, "rows": [], "files": [], "marks": [mark]})
        except L.CorpusError as e:
            say("%s not asked: %s" % (R.name(name), R.name(str(e))))
            continue
        answer = ask(SU.trust_question(row, engine, hosts, escape, flagged, plain)).lower()
        if answer == "yes":
            said[name] = mark
        elif answer == "no":
            said[name] = HG.mark_of(row, engine, "L0", False, False)
            # what a yes would have signed: how `settings` changes this no to that
            changes[name] = ["%s=%s" % (name, mark["cleared"])] + (["%s=flagged" % name] if flagged else [])
    return said, refused, changes


def say_marks(marks, say):
    if marks:
        say("Trust marks to sign:")
    for x in marks:
        say("  " + L._gi().farm_mark_line(x))


def pick_local(signed, current, said, ask, say):
    """-> {name: mark} for the signed LOCAL marks the owner picks by number, each now trusted, cleared L3 (the
    highest clearance) and with the flagged mark. Offered, in name order: a local mark that describes a row of the
    table now (`current`, from ask_marks: a mark whose row changed or left the table is never listed), was not
    answered in this run (`said`), and is either not trusted, or trusted at L3 without the flagged mark. A mark
    trusted below L3 is never offered (the offer promises the owner's own code and vaguely flagged packets, and below
    L3 neither is ever sent); a hosted mark never. With none to offer nothing is asked. Enter picks none; any answer
    but a comma-separated list of the listed numbers is a CorpusError, so nothing at all is signed."""
    import gt_farm_levels as LV                             # noqa: PLC0415
    top = LV.CLEARANCES[-1]

    def offered(x):
        return x["trusted"] != "yes" or (x["flagged"] != "yes" and x["cleared"] == top)
    names = sorted(n for n, x in signed.items()
                   if n in current and n not in said and x["local"] == "yes" and offered(x))
    if not names:
        return {}
    say("Local engines you can trust:")
    for i, n in enumerate(names, 1):
        say("  %d. %s" % (i, R.name(n)))
    say("A pick may be sent your own code, and packets the secrets scan flagged only vaguely; nothing leaves this "
        "network.")
    ans = ask("Trust which? [numbers like 1,2; Enter = none]: ").strip()
    out = {}
    for part in (p.strip() for p in ans.split(",")) if ans else ():
        if not re.fullmatch(r"[0-9]{1,3}", part) or not 1 <= int(part) <= len(names):
            raise L.CorpusError("not a number from the list: %s" % (R.name(part) or "(nothing)"))
        x = signed[names[int(part) - 1]]
        out[x["name"]] = dict(x, trusted="yes", cleared=top, flagged="yes")
    return out


def trust_marks(cur, vault, home, ask, say, now):
    """The `trust` subcommand: ask about unmarked engines, offer the signed local ones to pick by number
    (pick_local), and sign the marks, everything else kept as signed. -> 1 when a row's name could not be signed,
    whatever else was."""
    m = (cur or {}).get("manifest") or {}
    current = set()
    said, refused, changes = ask_marks(L.marks_of(m), vault, home, ask, say, current)
    said.update(pick_local(L.marks_of(m), current, said, ask, say))

    def not_signed():
        for words in refused:
            say("NOT signed, still untrusted: " + words)
    if not said:
        say("No engine was marked: nothing to sign. An unmarked engine stays untrusted.")
        not_signed()
        return 1 if refused else 0
    kept = candidates(vault, cur, [], home, lambda *_: None)[0] if cur else {}
    gone = len(m.get("files") or []) - len(kept)
    if gone:
        say("%d reviewed file(s) changed since they were signed leave the manifest (settings reviews them again)."
            % gone)
    man = L.build_manifest(m.get("rows") or [], [e for e, _ in kept.values()], L.unattended_block(m, now) if cur else None,
                           m.get("classes"), now, m.get("source_root"), L.standing_engines(m),
                           list(dict(L.marks_of(m), **said).values()))
    say_marks(man["marks"], say)
    not_signed()                                    # what the signature leaves out, said before it is asked for
    if ask("Ready to sign? [y/N]: ").lower() != "y":
        raise Quit()
    folders, folders_file = choose_folders(vault, home, lambda prompt: "", lambda *_: None)
    rc = _sign(man, {p: d for p, (_, d) in kept.items()}, home, now, folders, folders_file, say)
    if changes:
        import gt_farm_hostgate as HG                       # noqa: PLC0415
        command = HG.sealed_command("settings")
        for name, answers in changes.items():
            say('"%s" is signed as not trusted, so setup does not ask about it again. To trust it later, at your own '
                'terminal run `%s` and at "Trust marks" answer %s' % (name, command, ", ".join(answers)))
    return 1 if refused else rc


def choose_marks(cur, ask, say):
    """`settings`: -> the signed trust marks, each as kept or changed: NAME=no (not trusted), NAME=L0..L3 (trusted up
    to that level), NAME=flagged or NAME=unflagged (a local trusted engine and a packet the secret scan flagged)."""
    import gt_farm_levels as LV                             # noqa: PLC0415
    out = L.marks_of((cur or {}).get("manifest"))
    if not out:
        return []
    say("Trust marks now signed:")
    for x in out.values():
        say("  " + L._gi().farm_mark_line(x))
    ans = ask("Trust marks [Enter = keep, or NAME=no|L0|L1|L2|L3|flagged|unflagged, ...]: ")
    for pair in (p.strip() for p in ans.split(",") if p.strip()):
        name, _, v = (s.strip() for s in pair.rpartition("="))
        x = out.get(name)
        if x and v == "no":
            out[name] = dict(x, trusted="no", cleared="L0", flagged="no")
        elif x and v in LV.CLEARANCES:
            out[name] = dict(x, trusted="yes", cleared=v)
        elif x and v == "unflagged":
            out[name] = dict(x, flagged="no")
        elif x and v == "flagged" and x["trusted"] == "yes" and x["local"] == "yes":
            out[name] = dict(x, flagged="yes")
        else:
            raise L.CorpusError("a trust change is NAME=no, L0 to L3, flagged (a local, trusted engine) or unflagged, "
                                "for a signed mark")
    return list(out.values())


def decide(review, ask, say):
    """-> the accepted subset of `review`, in order."""
    if not review:
        return []
    say("To review (%d):" % len(review))
    for c in review:
        say("  %s  [%s]%s" % (R.name(c["path"]), c["status"],
                              "  holds " + ", ".join(c["kinds"]) if c["kinds"] else ""))
    mode = ask("Review [o = one by one, a = all at once, q = quit]: ")
    accepted, alone = [], review
    if mode == "a":
        plain = [c for c in review if not c["kinds"]]
        alone = [c for c in review if c["kinds"]]
        for c in plain:
            show(c, say)
        if plain and ask("Accept all %d files shown above? [y = all, n = decide one by one]: " % len(plain)) == "y":
            accepted += plain
        else:
            alone = review
    for c in alone:
        show(c, say)
        if c["entry"]["provenance"] == "session":
            # the one way a session label clears: the owner, shown the whole file here, says it is theirs
            a = ask("Accept %s? [y = yes, o = yes and label it written by you, not a session, n = leave out, "
                    "q = quit]: " % R.name(c["path"]))
            if a == "o":
                c["entry"]["provenance"] = "owner"
                say("  %s: labelled written by the owner" % R.name(c["path"]))
        else:
            a = ask("Accept %s? [y = yes, n = leave out, q = quit]: " % R.name(c["path"]))
        if a in ("y", "o"):
            accepted.append(c)
    order = {c["path"]: i for i, c in enumerate(review)}
    return sorted(accepted, key=lambda c: order[c["path"]])


def review(run_id, home=None, ask=input, out=print, detail=True, marks_only=False):
    def q(prompt):
        try:
            a = ask(prompt).strip()
        except EOFError:
            raise Quit()
        if a == "q":
            raise Quit()
        return a

    try:
        return _review(run_id, home, q, out, detail, marks_only)
    except Quit:
        out("Quit: nothing was signed.")
    except L.CorpusError as e:
        out("Refused: %s. Nothing was signed." % R.name(str(e)))
    return 1


def _review(run_id, home, ask, say, detail=True, marks_only=False):
    now = int(time.time())
    vault = vault_config(home).get("vault_path")
    if not vault or not os.path.isdir(os.path.expanduser(str(vault))):
        raise L.CorpusError("vault-config.json names no vault folder")
    vault = os.path.abspath(os.path.expanduser(str(vault)))
    if detail:
        say("gt farm corpus review, run %s. Vault: %s" % (run_id, R.name(vault)))
    try:
        cur = L.load_current(home) if os.path.lexists(os.path.join(L.corpus_dir(home), L.CURRENT)) else None
    except L.CorpusResign as e:
        if marks_only:                                      # signing marks would drop the rows nobody chose again
            raise L.CorpusError("%s first; then mark your engines" % e)
        # an older signed format (rows without origin, hf_repo and api): nothing of it is used; this run signs anew
        say("The installed manifest is an older format (%s). Choose the rows again; nothing of it is kept."
            % R.name(str(e)))
        cur = None
    except L.CorpusError as e:
        raise L.CorpusError("%s; delete %s to start again" % (e, os.path.join(L.corpus_dir(home), L.CURRENT)))
    if marks_only:
        return trust_marks(cur, vault, home, ask, say, now)
    if not detail:
        return engines_only(cur, vault, home, ask, say, now)
    rows = choose_rows(cur, vault, home, ask, say)
    unattended, classes, standing = None, {}, []
    if rows:
        unattended = choose_unattended(cur, rows, now, ask, say)
        classes = choose_default(choose_classes(cur, rows, ask, say), rows, ask, say)
        standing = choose_standing(cur, rows, ask, say)
    marks = choose_marks(cur, ask, say)
    source_root = choose_source_root(cur, ask, say)
    folders, folders_file = choose_folders(vault, home, ask, say)
    kept, todo, dropped = candidates(vault, cur, folders, home, say)
    for path, why in dropped:
        say("  dropped %s: %s" % (R.name(path), R.name(why)))
    accepted = decide(todo, ask, say)
    files = [e for e, _ in kept.values()] + [c["entry"] for c in accepted]
    blobs = dict({p: d for p, (_, d) in kept.items()}, **{c["path"]: c["data"] for c in accepted})
    m = L.build_manifest(rows, files, unattended, classes or None, now, source_root,
                         standing, marks)
    if cur and L.digest(m) == cur["digest"]:
        say("Nothing changed: nothing to sign.")
        _save_folders(folders_file, folders)
        return 0
    d = L.diff(cur["manifest"] if cur else None, m)
    say("=" * 60)
    say("To sign: %d rows, %d files (%d added, %d changed, %d removed)." % (
        len(m["rows"]), len(m["files"]), len(d["files"]["added"]), len(d["files"]["changed"]),
        len(d["files"]["removed"])))
    for r in m["rows"]:
        say("  " + row_line(r))
    u = m.get("unattended")
    say("  unattended: %s" % ("%d a day on %s until %s UTC" % (u["U"], R.name(u["engine"]), _utc(u["expires_at"]))
                              if u else "off"))
    if classes:
        say("  classes: " + ", ".join("%s=%s" % (R.name(k), R.name(v)) for k, v in sorted(classes.items())))
    say("  standing (no approval per packet, no limit, no expiry): %s"
        % (", ".join(R.name(n) for n in L.standing_engines(m)) or "none"))
    say_marks(m.get("marks") or [], say)
    say("  published source root (L0): %s" % (R.name(m["source_root"]) if "source_root" in m else "none"))
    if ask("Sign this manifest with Touch ID? [y/N]: ") != "y":
        raise Quit()
    return _sign(m, blobs, home, now, folders, folders_file, say)


def _sign(m, blobs, home, now, folders, folders_file, say):
    gi = L._gi()
    try:
        sig = gi.sign_farm_corpus(m, home)
    except gi.IntegrityError as e:
        raise L.CorpusError(str(e))
    digest = L.install(m, sig, blobs, home, now)
    _save_folders(folders_file, folders)
    say("Signed and installed: fingerprint %s." % digest[:16])
    return 0


def _save_folders(path, folders):
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        L._atomic_write(path, json.dumps(folders).encode("utf-8"))
    except OSError:
        pass


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] not in SUBCOMMANDS or not ID_RE.match(argv[1]):
        print(USAGE, file=sys.stderr)
        return 2
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("gt_farm_corpus.py runs only at a person's own terminal (stdin and stdout a terminal)", file=sys.stderr)
        return 1
    global _COLOUR
    _COLOUR = (argv[0] == "settings" and "NO_COLOR" not in os.environ
               and os.environ.get("TERM", "") != "dumb")
    return review(argv[1], detail=argv[0] == "settings", marks_only=argv[0] == "trust")


if __name__ == "__main__":
    sys.exit(main())
