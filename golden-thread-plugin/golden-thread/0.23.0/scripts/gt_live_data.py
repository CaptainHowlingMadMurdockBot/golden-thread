#!/usr/bin/env python3
"""gt_live_data.py -- the project view of GT Live (gt-console, 0.23.0, design 44): what is running, by project.

Read only. It writes nothing and opens no network. It runs two programs, each by absolute path with fixed arguments
and no shell: `ps` (the process table) and `lsof` (which processes listen). Files are opened with O_NOFOLLOW, must be
regular files of this user, and are read only up to a cap. Every string served is one line through the recorder's
display normaliser; a line holding a credential shape is replaced, a value after a --key/--token/--password flag is
hidden and e-mail addresses are masked. With ui_vault_view off, nothing is read from the vault. A project folder that
holds .gt-locked is not listed and its sessions show no console.

Which project a session belongs to, first that applies (the page says which):
  recorded  its registration (gt_session.py register --project, or a claim under Projects/<slug>/)
  guess     the project its own tool calls touched most (never text it was merely shown)
  none
A process takes its session's project; one with no session is a guess from its command line, or none.
"""
import collections
import datetime
import glob
import json
import os
import re
import stat
import subprocess

import gt_active_recorder as R
import gt_secret_shapes

TAIL = 1536 * 1024
MAX_SESSIONS, MAX_PROCS, MAX_CONSOLE, MAX_IDLE, MAX_LOOSE = 24, 20, 36, 60, 40
HIDDEN = "[hidden: this line looked like a credential]"
_PEM_KEY = re.compile(r"-----(BEGIN|END) [A-Z0-9 ]{0,64}?PRIVATE KEY(?: BLOCK)?-----", re.I)
# A flag (from the first `-` of a run of name characters) holding a keyword, then its value. Linear: a run is tried only
# from its start and taken whole (lookahead plus back-reference). Group 1 is kept, so it may start before the `-`.
_FLAG = re.compile(r"(?i)((?<![a-z0-9_-])[a-z0-9_]*-(?=[a-z0-9_-]*(?:key|token|secret|passw(?:or)?d|credential))"
                   r"(?=([a-z0-9_-]*))\2(?:=|\s+))(\S+)")


def _hide_private_keys(text):
    if not text or "-----" not in text:
        return text
    matches = list(_PEM_KEY.finditer(text))
    if not matches:
        return text
    raw_spans, in_key, key_start = [], False, 0
    for m in matches:
        kind = m.group(1).upper()
        if kind == "END":
            if not in_key:
                raw_spans.append((0, m.end()))
            else:
                raw_spans.append((key_start, m.end()))
                in_key = False
        elif kind == "BEGIN":
            if not in_key:
                in_key = True
                key_start = m.start()
    if in_key:
        raw_spans.append((key_start, len(text)))
    if not raw_spans:
        return text
    spans = []
    for s, e in raw_spans:
        if not spans:
            spans.append((s, e))
        else:
            ps, pe = spans[-1]
            if s <= pe:
                spans[-1] = (ps, max(pe, e))
            else:
                spans.append((s, e))
    out, last = [], 0
    for s, e in spans:
        if s > last:
            out.append(text[last:s])
        out.append(HIDDEN)
        last = e
    if last < len(text):
        out.append(text[last:])
    return "".join(out)
_URL_AUTH = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@\"'<>]+@")
# One match per run of address characters, group 1 set only for an address (see gt_ui_session._EMAIL): linear,
# and it hides what `[L]+@domain` hid.
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+(@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)?")
# the "://" part is optional so a run of scheme characters is taken once (linear), as in gt_ui's _QUERY
_QUERY = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*)(://[^\s?#\"'<>]*(\?[^\s#\"'<>]*)?)?")
LITERALS = ()          # exact strings never shown (the console token), replaced on the whole field before any cut
_HELPER = re.compile(r"mcp|lsp|caffeinate|serena|gt_vault|language.server", re.I)
_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def _hide_query(m):
    return m.group(0) if m.group(3) is None else m.group(0)[:-len(m.group(3))] + "?[query hidden]"


def _whole(value):
    """The whole field with what must be hidden before any cut: the literals, then private-key spans."""
    raw = "" if value is None else str(value)
    for lit in LITERALS:
        if lit:
            raw = raw.replace(lit, "[session token]")
    return _hide_private_keys(raw)


def _head(text, n):
    """The first `n` characters, ending at white space: a cut never leaves part of a word for a pattern to miss."""
    if len(text) <= n:
        return text
    if n > 0 and not text[n].isspace():
        while n > 0 and not text[n - 1].isspace():
            n -= 1
    return text[:max(n, 0)]


def clean(value, cap=200):
    """One safe line. Each source line is judged on its own (a break never hides a shape), then the whole."""
    lines = [HIDDEN if gt_secret_shapes.secret_findings(x) else x for x in _head(_whole(value), cap * 6).split("\n")]
    s = " ".join(" ".join(lines).split())
    s = _URL_AUTH.sub(r"\1[hidden]@", _FLAG.sub(r"\1[hidden]", s))
    if "://" in s:
        s = _QUERY.sub(_hide_query, s)
    s = R.show(_EMAIL.sub(lambda m: "[e-mail]" if m.group(1) else m.group(0), s), cap)
    return HIDDEN if gt_secret_shapes.secret_findings(json.dumps(s, ensure_ascii=False)) else s


def block(value, cap=1500, lines=40):
    """Safe text that keeps its line breaks (the console reads as written): every line goes through clean()."""
    # checked past the cut, then cut: a token the cut would split is still seen whole
    kept, start = [], 0
    for line in _head(_whole(value), cap + 256).split("\n"):
        if start > cap:
            break
        kept.append(HIDDEN if gt_secret_shapes.secret_findings(line) else _head(line, cap - start))
        start += len(line) + 1
    out, blank = [], False
    for line in kept:
        indent = len(line) - len(line.lstrip(" "))
        got = clean(line, 400) if line.strip() else ""
        if got or not blank:
            out.append(" " * min(indent, 8) + got if got else "")
        blank = not got
        if len(out) >= lines:
            out.append("…")
            break
    return "\n".join(out).strip("\n")


def read_tail(path, cap=TAIL):
    """The last `cap` bytes of a regular file of this user. Never follows a link. Raises OSError when it cannot."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
            raise OSError("not a regular file of this user")
        if st.st_size > cap:
            os.lseek(fd, st.st_size - cap, os.SEEK_SET)
        return os.read(fd, cap).decode("utf-8", "replace")
    finally:
        os.close(fd)


def _read(path, cap=TAIL):
    """read_tail, or "" when it cannot."""
    try:
        return read_tail(path, cap)
    except OSError:
        return ""


def tilde(path, home):
    """`home` shown as ~ only when it is the path's own prefix."""
    return "~" + path[len(home):] if home and (path == home or path.startswith(home + os.sep)) else path


def _run(argv):
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=6,
                           env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.decode("utf-8", "replace")


def _tool(*places):
    return next((p for p in places if os.path.isfile(p)), None)


def process_table():
    """-> {pid: {pid, ppid, up, cpu, cmd}} for this user's processes, or None when it cannot be read."""
    ps = _tool("/bin/ps", "/usr/bin/ps")
    if not ps or not hasattr(os, "getuid"):
        return None
    out = _run([ps, "-ww", "-U", str(os.getuid()), "-o", "pid=,ppid=,etime=,%cpu=,command="])
    if out is None:
        return None
    table = {}
    for line in out.splitlines():
        f = line.split(None, 4)
        if len(f) == 5 and f[0].isdigit() and f[1].isdigit():
            table[int(f[0])] = {"pid": int(f[0]), "ppid": int(f[1]), "up": f[2], "cpu": f[3], "cmd": f[4]}
    return table


def listening():
    lsof = _tool("/usr/sbin/lsof", "/usr/bin/lsof")
    out = _run([lsof, "-nP", "-iTCP", "-sTCP:LISTEN"]) if lsof else None
    return {int(x.split()[1]) for x in (out or "").splitlines()[1:] if len(x.split()) > 1 and x.split()[1].isdigit()}


def _short(cmd):
    """The program's name only: arguments can hold a password in any shape (-pX, -a X)."""
    if "shell-snapshots" in cmd:
        return "shell"
    return os.path.basename(cmd.partition(" ")[0])[:80]


def _entry(p):
    return {"pid": p["pid"], "up": clean(p["up"], 20), "cpu": clean(p["cpu"], 8), "what": clean(_short(p["cmd"])),
            "helper": bool(_HELPER.search(p["cmd"]))}


def projects_of(vault):
    """-> (names, locked) of the vault's project folders."""
    names, locked = [], set()
    root = os.path.join(vault, "Projects") if vault else ""
    try:
        entries = sorted(os.listdir(root)) if root else []
    except OSError:
        entries = []
    for n in entries:
        d = os.path.join(root, n)
        if not _SLUG.match(n) or os.path.islink(d) or not os.path.isdir(d):
            continue
        if os.path.lexists(os.path.join(d, ".gt-locked")):
            locked.add(n)
        else:
            names.append(n)
    return names, locked


def registrations(vault):
    """-> {session id: project} from gt's session registry: its `project:` line, else the project its claims are in."""
    out = {}
    folder = os.path.join(vault, "Projects", "golden-thread", "sessions") if vault else ""
    for f in sorted(glob.glob(os.path.join(glob.escape(folder), "*.md")))[-200:] if folder else []:
        got = registration_of(_read(f, 64 * 1024))
        if got and got[1]:
            out[got[0]] = got[1]
    return out


def registration_of(text):
    """One registry file -> (session id, project or None), or None when it names no session."""
    sid = re.search(r"(?m)^session_id: *(\S+)", text)
    if not sid:
        return None
    named = re.search(r"(?m)^project: *([a-z0-9][a-z0-9._-]*)", text)
    if named:
        return sid.group(1), named.group(1)
    hits = collections.Counter(re.findall(r"Projects/([a-z0-9][a-z0-9._-]*)/", text.split("---", 2)[-1]))
    return sid.group(1), (hits.most_common(1)[0][0] if hits else None)


def _matcher(names):
    if not names:
        return None
    return re.compile(r"Projects/(%s)(?=[/\"' \\]|$)" % "|".join(map(re.escape, sorted(names, key=len, reverse=True))))


def lock_matcher(locked):
    """The matcher of the lock rule, and of nothing else. It matches too much on purpose (a lock fails closed): any
    case, as the disk does, and a locked folder's name wherever it stands as a part of a path."""
    if not locked:
        return None
    return re.compile(r"(?:(?<![\w.-])|(?<=\\[nrtbf])|(?<=\\u00[0-9a-fA-F]{2}))(%s)(?![\w.-])"
                      % "|".join(map(re.escape, sorted(locked, key=len, reverse=True))), re.I)


def locked_name(project, locked):
    return str(project or "").casefold() in {n.casefold() for n in locked}


def _hint(text, names, rx):
    if "golden-thread" in names and ("gt-worktrees" in text or "/.claude/golden-thread/" in text):
        return "golden-thread"
    for n in names:
        if len(n) > 5 and n in text:
            return n
    m = rx.search(text) if rx else None
    return m.group(1) if m else None


def _transcript_path(home, sid):
    if not re.match(r"^[0-9a-fA-F-]{8,64}$", sid or ""):
        return None
    for f in glob.glob(os.path.join(glob.escape(home), ".claude", "projects", "*", sid + ".jsonl")):
        try:
            st = os.lstat(f)
            if stat.S_ISREG(st.st_mode) and (not hasattr(os, "getuid") or st.st_uid == os.getuid()):
                return f
        except OSError:
            pass
    return None


def _read_transcript(home, sid):
    path = _transcript_path(home, sid)
    if not path:
        return [], 0
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
                return [], 0
            raw = b""
            while True:
                part = os.read(fd, 1024 * 1024)
                if not part:
                    break
                raw += part
        finally:
            os.close(fd)
    except OSError:
        return [], 0
    records = []
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            records.append(obj)
    try:
        changed = os.lstat(path).st_mtime
    except OSError:
        changed = 0
    return records, changed


def transcript(home, sid):
    """-> (records, last change) of a session's transcript tail."""
    records, changed = _read_transcript(home, sid)
    return records[-MAX_CONSOLE * 4:], changed


def _full_line(value):
    return clean(value, 1024 * 1024)


def _full_events(records):
    """The complete transcript as safe, displayable events."""
    out = []
    for record in records:
        at = _clock(record)
        blocks = _blocks(record)
        if record.get("type") == "user":
            if isinstance(blocks, str) and not blocks.startswith("<"):
                out.append({"kind": "user", "at": at, "text": _full_line(blocks)})
            elif isinstance(blocks, list):
                for item in blocks:
                    if not isinstance(item, dict) or item.get("type") != "tool_result":
                        continue
                    value = item.get("content")
                    if isinstance(value, list):
                        value = "\n".join(str(x.get("text", "")) for x in value if isinstance(x, dict))
                    out.append({"kind": "output", "at": at, "text": _full_line(value)})
        elif record.get("type") == "assistant" and isinstance(blocks, list):
            for item in blocks:
                if not isinstance(item, dict):
                    continue
                kind = item.get("type")
                if kind == "text":
                    out.append({"kind": "reply", "at": at, "text": _full_line(item.get("text"))})
                elif kind == "tool_use":
                    inp = item.get("input") if isinstance(item.get("input"), dict) else {}
                    desc = inp.get("description") or inp.get("command") or inp.get("query") or ""
                    out.append({"kind": "tool", "at": at, "text": _full_line("%s: %s" % (item.get("name"), desc))})
    return out


def full_log(home, sid, before=None):
    """-> a newest-first page of the complete safe transcript, with an older-page cursor."""
    records, _changed = _read_transcript(home, sid)
    events = _full_events(records)
    if before is None:
        end = len(events)
    else:
        try:
            end = int(before)
        except (TypeError, ValueError):
            raise ValueError("invalid transcript cursor")
        if end < 0 or end > len(events):
            raise ValueError("invalid transcript cursor")
    start = max(0, end - 24)
    return {"session": sid, "events": events[start:end], "earlier": start if start else None}


def search_logs(home, query):
    """Search every session transcript and return safe matching lines."""
    needle = str(query or "").strip()
    if not needle:
        return {"hits": []}
    hits = []
    root = os.path.join(glob.escape(home), ".claude", "projects")
    for path in glob.glob(os.path.join(root, "*", "*.jsonl")):
        sid = os.path.basename(path)[:-6]
        if not re.match(r"^[0-9a-fA-F-]{8,64}$", sid):
            continue
        records, _changed = _read_transcript(home, sid)
        for event in _full_events(records):
            for line in str(event.get("text") or "").splitlines() or [""]:
                if needle.casefold() in line.casefold():
                    hits.append({"session": sid, "time": event.get("at", ""), "line": _full_line(line)})
    return {"hits": hits}


def _blocks(o):
    msg = o.get("message")
    c = msg.get("content") if isinstance(msg, dict) else None
    return c if isinstance(c, (list, str)) else []


def _acted(records):
    """The inputs of the session's own tool calls, as one text."""
    acted = []
    for o in records:
        b = _blocks(o)
        if o.get("type") == "assistant" and isinstance(b, list):
            acted += [json.dumps(x.get("input"), ensure_ascii=False) for x in b if isinstance(x, dict) and x.get("type") == "tool_use"]
    return "\n".join(acted)


def guess_touched(records, rx):
    return rx.findall(_acted(records)) if rx else []


def guess_project(records, names, rx):
    """The project the session's OWN tool calls touched most, with its count; (None, 0) under 5 touches."""
    text = _acted(records)
    c = collections.Counter(rx.findall(text)) if rx else collections.Counter()
    if "golden-thread" in names:
        c["golden-thread"] += text.count("gt-worktrees")
    top = c.most_common(1)
    return (top[0][0], top[0][1]) if top and top[0][1] >= 5 else (None, 0)


def _clock(o):
    """"HH:MM" local for a transcript record, or ""."""
    try:
        return datetime.datetime.fromisoformat(str(o.get("timestamp")).replace("Z", "+00:00")).astimezone().strftime("%H:%M")
    except (ValueError, OverflowError):
        return ""


def _typed(o):
    b = _blocks(o)
    return b if o.get("type") == "user" and isinstance(b, str) and not b.startswith("<") and not o.get("isMeta") else None


def stats(records):
    """-> what a tile says about a session: the start of its latest prompt, its model, how big its context is and how
    many tool calls the shown tail holds."""
    prompt, model, context, actions = "", "", None, 0
    for o in records:                  # keep the raw latest values: clean() runs once, after the loop
        if _typed(o) is not None:
            prompt = _typed(o)
        msg = o.get("message") if isinstance(o.get("message"), dict) else {}
        if o.get("type") == "assistant":
            model = msg.get("model") or model
            u = msg.get("usage")
            if isinstance(u, dict):
                got = [u.get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")]
                context = sum(x for x in got if isinstance(x, int)) or context
            actions += sum(1 for x in _blocks(o) if isinstance(x, dict) and x.get("type") == "tool_use")
    return {"prompt": clean(prompt, 140), "model": clean(model, 40), "context": context, "actions": actions}


def _failed(records):
    """-> the ids of tool calls whose result was an error. Only the flag is read: no output."""
    out = set()
    for o in records:
        b = _blocks(o)
        if o.get("type") == "user" and isinstance(b, list):
            out.update(str(x.get("tool_use_id")) for x in b if isinstance(x, dict) and x.get("type") == "tool_result" and x.get("is_error"))
    return out


def _from(o, text):
    """-> ["from", "message from <who>\\n<text>", HH:MM] for another session or a plugin, else None."""
    a = o.get("attachment") if isinstance(o.get("attachment"), dict) else {}
    g = o.get("origin") if isinstance(o.get("origin"), dict) else a.get("origin")
    if not isinstance(g, dict) or g.get("kind") not in ("peer", "plugin") or not isinstance(text, str):
        return None
    m = re.search(r"<cross-session-message[^>]*>(.*?)(?:</cross-session-message>|\Z)", text, re.S)
    body = g.get("body") if isinstance(g.get("body"), str) else (m.group(1) if m else text)
    return ["from", "message from %s\n%s" % (clean(g.get("name") or g.get("kind"), 40), block(body.strip(), 1500, 30)), _clock(o)]


def _ends(records):
    """-> {index of a finished turn's last record: "took N min · N tokens written"}."""
    def at(o):
        try:
            return datetime.datetime.fromisoformat(str(o.get("timestamp")).replace("Z", "+00:00")).timestamp()
        except (ValueError, OverflowError):
            return None
    out, start, last, used = {}, None, None, {}

    def close():
        msg = records[last].get("message") if last is not None else None
        if start is None or not isinstance(msg, dict) or msg.get("stop_reason") != "end_turn" or at(records[last]) is None:
            return
        secs, n = max(0, int(at(records[last]) - start)), sum(used.values())
        took = "%d min" % round(secs / 60.0) if secs >= 60 else "%d s" % secs
        out[last] = "took %s · %s tokens written" % (took, "%dk" % round(n / 1000.0) if n >= 1000 else n)
    for i, o in enumerate(records):
        g = o.get("origin") or {}                      # a damaged record may carry a list here
        if _typed(o) is not None and isinstance(g, dict) and g.get("kind", "human") == "human":
            close()
            start, last, used = at(o), None, {}
        elif o.get("type") == "assistant" and isinstance(o.get("message"), dict):
            last, u = i, o["message"].get("usage")
            if isinstance(u, dict) and isinstance(u.get("output_tokens"), int):
                used[o["message"].get("id") or i] = u["output_tokens"]
    close()
    return out


def _answers(records):
    """-> {question: what the owner chose}, from the records the harness writes for an answered question."""
    out = {}
    for o in records:
        r = o.get("toolUseResult")
        if isinstance(r, dict) and isinstance(r.get("answers"), dict):
            out.update({str(k): str(v) for k, v in r["answers"].items()})
    return out


def console(records, limit=MAX_CONSOLE, ends=True):
    """-> [[who, text, HH:MM, extra?]] oldest first: what the owner typed, what was said (line breaks kept), which tools ran (one
    line each). Tool OUTPUT is left out. ends=False leaves out the end-of-turn rows."""
    out = []
    chosen = _answers(records)
    failed, done = _failed(records), _ends(records) if ends else {}
    for at in range(len(records) - 1, -1, -1):
        o = records[at]
        if at in done:
            out.append(["end", done[at], _clock(o)])
        b = _blocks(o)
        a = o.get("attachment") if isinstance(o.get("attachment"), dict) else {}
        if o.get("type") == "attachment" and a.get("type") == "queued_command":     # sent while Claude was working
            p = a.get("prompt")
            if _from(o, p):
                out.append(_from(o, p))
            elif isinstance(p, str) and p.strip() and not p.startswith("<"):
                out.append(["you", block(p, 1500, 30), _clock(o), "while"])
        elif o.get("type") == "assistant" and isinstance(b, list):
            for x in reversed(b):
                if not isinstance(x, dict):
                    continue
                if x.get("type") == "text":
                    out.append(["said", block(x.get("text"), 2500, 60), _clock(o)])
                elif x.get("type") == "tool_use" and x.get("name") == "AskUserQuestion":
                    i = x.get("input") if isinstance(x.get("input"), dict) else {}
                    for q in [q for q in i.get("questions") or [] if isinstance(q, dict)][:4]:
                        text = block(q.get("question"), 800, 12)
                        got = chosen.get(str(q.get("question")))
                        opts = [clean(p.get("label"), 80) for p in q.get("options") or [] if isinstance(p, dict)][:4]
                        out.append(["asked", text + ("\n→ " + clean(got, 200) if got else ""), _clock(o),
                                    {"options": opts, "got": clean(got, 200) if got else ""}])
                elif x.get("type") == "tool_use":
                    i = x.get("input") if isinstance(x.get("input"), dict) else {}
                    out.append(["ran", clean("%s: %s" % (x.get("name"), i.get("description")
                                                         or os.path.basename(str(i.get("file_path") or ""))
                                                         or i.get("query") or ""), 160), _clock(o)]
                               + (["failed"] if str(x.get("id")) in failed else []))
        elif o.get("type") == "user" and _from(o, b):
            out.append(_from(o, b))
        elif _typed(o) is not None:
            out.append(["you", block(b, 3000, 50), _clock(o)])
        if len(out) >= limit:
            break
    return list(reversed(out[:limit]))


def session_files(home, table):
    out = []
    for f in glob.glob(os.path.join(glob.escape(home), ".claude", "sessions", "*.json")):
        try:
            d = json.loads(_read(f, 64 * 1024))
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("pid"), int) and d["pid"] in table:
            out.append(d)
    return sorted(out, key=lambda d: str(d.get("name")))[:MAX_SESSIONS]


def _descendants(kids, pid, seen):
    for k in kids.get(pid, []):
        if k not in seen:
            seen.add(k)
            yield k
            yield from _descendants(kids, k, seen)


def collect(home, now, vault=None, runs=(), agents=(), table=None, listeners=None, lock_vault=None):
    """-> the `live` object. `vault` is None when ui_vault_view is off or there is no vault. `lock_vault` is the vault
    whose lock marks are honoured either way: only folder names and marks are read from it."""
    table = process_table() if table is None else table
    if table is None:
        return {"state": "unknown", "why": "the process table cannot be read on this machine"}
    names, locked = projects_of(vault)
    if not vault and lock_vault:
        locked = projects_of(lock_vault)[1]
    rx, shut_rx = _matcher(names), lock_matcher(locked)
    recorded = registrations(vault)
    kids = collections.defaultdict(list)
    for p in table.values():
        kids[p["ppid"]].append(p["pid"])
    claimed = {os.getpid()} | set(_descendants(kids, os.getpid(), set()))
    sessions = []
    for d in session_files(home, table):
        sid, pid = str(d.get("sessionId") or ""), d["pid"]
        records, last = transcript(home, sid)
        project, how = recorded.get(sid), "recorded"
        if not project:
            project, n = guess_project(records, names, rx)
            how = "guess: the files it touched (%d)" % n if project else "no project found"
        under = list(_descendants(kids, pid, set()))
        claimed.add(pid)
        claimed.update(under)
        # any tool call of its own that named a locked project hides the conversation, however the session was placed
        shut = locked_name(project, locked) or bool(guess_touched(records, shut_rx))
        started = d.get("startedAt")
        mine = [a for a in agents if a.get("session") and sid.startswith(str(a["session"]).rstrip("…"))]
        sessions.append({"id": clean(sid[:8], 8), "name": clean(d.get("name") or "(no name)", 60), "pid": pid,
                         "status": clean(d.get("status") or "unknown", 20),
                         "project": None if shut else (project if project in names else None),
                         "how": "its project is locked" if shut else how,
                         "last_s": int(now - last) if last else None,
                         "folder": clean(tilde(str(d.get("cwd") or ""), home), 120),
                         "procs": [_entry(table[k]) for k in under[:MAX_PROCS]],
                         "procs_more": max(0, len(under) - MAX_PROCS),
                         "agents": mine[:12], "console": [] if shut else console(records),
                         "up_s": int(now - started / 1000) if isinstance(started, (int, float)) and abs(started) < 1e15 else None,
                         "stats": dict(stats(records), prompt="") if shut else stats(records)})
    listeners = listening() if listeners is None else listeners
    loose = []
    for p in sorted(table.values(), key=lambda p: p["pid"]):
        cmd = p["cmd"]
        shell = "shell-snapshots" in cmd
        server = p["pid"] in listeners and re.match(r"(?i)\S*(python|node|llama)", cmd)
        if p["pid"] in claimed or not (shell or server or "llama-server" in cmd):
            continue
        if shell and "shell-snapshots" in table.get(p["ppid"], {}).get("cmd", ""):
            continue
        project = _hint(cmd, names, rx)
        if "llama-server" in cmd and "local-ai-models" in names:
            project = "local-ai-models"
        loose.append(dict(_entry(p), project=project,
                          kind="model server" if "llama-server" in cmd else "leftover shell" if shell else "server"))
    loose = loose[:MAX_LOOSE]
    placed = []
    for r in runs:
        text = _read(os.path.join(home, ".claude", "golden-thread", "workflow", "runs", str(r.get("run")),
                                  "state.json"), 256 * 1024) if re.match(r"^[0-9A-Za-z_-]+$", str(r.get("run"))) else ""
        age = r.get("changed_s")
        placed.append({"run": r.get("run"), "project": _hint(text, names, rx) if text else None,
                       "old": bool(r.get("status") == "waiting" and isinstance(age, (int, float)) and age > 86400)})
    active = collections.defaultdict(lambda: {"sessions": [], "procs": [], "runs": []})
    for s in sessions:
        if s["project"]:
            active[s["project"]]["sessions"].append(s["id"])
    for p in loose:
        if p["project"]:
            active[p["project"]]["procs"].append(p["pid"])
    for r in placed:                                    # a waiting run alone does not make a project active
        if r["project"] in active:
            active[r["project"]]["runs"].append(r["run"])
    owner_runs = {r.get("run") for r in runs if r.get("waits_for") == "owner"}
    old = {r["run"] for r in placed if r["old"]}
    out = []
    for name, v in active.items():
        seen = [s["last_s"] for s in sessions if s["project"] == name and s["last_s"] is not None]
        out.append(dict(v, name=name, waiting=len([r for r in v["runs"] if r in owner_runs and r not in old]),
                        last_s=min(seen) if seen else None))
    out.sort(key=lambda a: (-a["waiting"], a["last_s"] if a["last_s"] is not None else float("inf"), a["name"]))
    idle = []
    for name in names:
        if name in active:
            continue
        root = os.path.join(vault, "Projects", name)
        times = []
        for f in glob.glob(os.path.join(glob.escape(root), "*.md")):
            try:
                times.append(os.lstat(f).st_mtime)
            except OSError:
                pass
        idle.append({"name": name, "last_s": int(now - max(times)) if times else None,
                     "runs": [r["run"] for r in placed if r["project"] == name]})
    idle.sort(key=lambda a: a["last_s"] if a["last_s"] is not None else float("inf"))
    return {"state": "ok", "vault": "ok" if vault else "off", "projects": out, "sessions": sessions, "loose": loose,
            "runs": placed, "idle": idle[:MAX_IDLE], "idle_more": max(0, len(idle) - MAX_IDLE)}
