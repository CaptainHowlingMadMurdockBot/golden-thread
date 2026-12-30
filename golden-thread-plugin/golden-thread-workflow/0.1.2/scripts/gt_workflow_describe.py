"""The workflow wizard's engine: reads a description and drafts a workflow from it.

Pure functions only, standard library only: no file, network, process or environment access. A description is
data; nothing in it is ever run or followed as an instruction.

This part: shape() says what kind of text it is, parse() reads it into lines, build() drafts steps for person,
Claude, engine and wait lines. Nothing in a text confirms a step: only an `answers` entry does.
"""
import hashlib
import re
import unicodedata

MAX_BYTES = 16384


class DescribeError(ValueError):
    """The text cannot be read (not text, or over MAX_BYTES). The whole text is refused, never cut."""


_CMD_WORDS = frozenset("sudo cd ls cat echo rm cp mv mkdir curl wget git npm pip pip3 python python3 brew docker "
                       "kubectl ssh scp chmod chown export source bash sh make".split())
_SHEET = re.compile(r"^\s*\d+[.)]\s*\[([^\]]+)\]\s*(\S.*)$")
_NUMBERED = re.compile(r"^\s*\d+[.)]\s*(\S.*)$")
_LIST = re.compile(r"^\s*(?:\d+[.)]|[-*•‣◦]|\[[ xX]\])\s*(.*)$")
_WHEN = re.compile(r"every (monday|tuesday|wednesday|thursday|friday|saturday|sunday|day|week|hour|\d+ minutes)"
                   r"|daily( at \d{1,2}(:\d\d)?)?|hourly|weekly|nightly", re.I)
_HEADERS = (("name", "NAME"), ("title", "TITLE"), ("what", "WHAT IT DOES"), ("on_fail", "IF A STEP FAILS"),
            ("check", "HOW I KNOW IT WORKED"), ("must_wait", "ANYTHING THAT MUST ALWAYS WAIT FOR ME"))
_SPLIT = re.compile(r"(?<=[.!?])\s+|\b(?:then|after|next|finally)\b", re.I)


# ---- what holds a line back from running on its own. When in doubt the step waits. -----------------------------
_MARKER_LEAD = re.compile(r"^\s*(?:\d+[.)]|[-*•‣◦])\s*")
_CONDITION = re.compile(r"\b(?:after|once|when|whenever|if|unless|until|till|before|upon|pending|only|first|not|never|"
                        r"without|wait|waits|waiting|ask|asks|approv\w*|confirm\w*|permission|sign(?:ed|s)?[ -]?off|"
                        r"go[ -]ahead|say[ -]so|ok|okay|needs?\s+(?:me|my)|check(?:s|ed|ing)?\s+with)\b|n['’]t\b", re.I)
_ON_PERSON = re.compile(r"\b(?:after|once|when|if|unless|until|before|without)\s+(?:i|my|we|our)\b|"
                        r"\bwait\s+for\s+(?:me|my)\b", re.I)
_CONTINUES = re.compile(r"^\s*(?:\(|(?:(?:and|but)\s+)?(?:only\b|but\b|never\b|unless\b|until\b|pending\b|ask me\b|"
                        r"not\s+(?:before|until|yet|unless|without)\b|(?:after|once|when|if|before)\s+(?:i|my|we|our)\b|"
                        r"(?:it\s+)?waits?\s+for\s+(?:me|my)\b|(?:it\s+)?needs?\s+(?:me|my)\b|"
                        r"check(?:s|ed|ing)?\s+with\s+(?:me|us)\b|"
                        r"(?:with\s+)?my\s+(?:ok|okay|approval|permission|say[ -]so|go[ -]ahead|yes)\b|"
                        r"i\s+(?:(?:will|must|need to|have to)\s+)?(?:approve|confirm|say)\b))", re.I)
_WAIT_HEAD = re.compile(r"^[ \t]*(?:(?:\d+[.)]|[-*•#]+)[ \t]*)?[^:\n]{0,60}?\bwaits? for me\b[^:\n]*:(.*)$", re.I)
_FOR_ME = re.compile(r"\bwaits? for me\b", re.I)


def _own(line):
    """The words of a line that can hold it: without its list marker and without a [who] gt knows. That [who] is
    never a reason to hold, and never hides the words after it."""
    m = _SHEET.match(line)
    return m.group(2) if m and _who(m.group(1))[0] and not _CONDITION.search(m.group(1)) else _MARKER_LEAD.sub("", line)


_STAMP = " (needs my OK)"


def _worded(line, hold):
    """`line` with its hold in its own words: the stamp is added when it is held and does not say so itself."""
    return line.rstrip() + _STAMP if hold and not _held(line) else line


def _held(line):
    """True when this line carries a bracket of any kind (gt's own [who] aside), or a condition."""
    bare = _own(line)
    return bool(_CONDITION.search(bare)) or any(c in "<>" or unicodedata.category(c) in ("Ps", "Pe") for c in bare)


def _always_wait(lines):
    """-> (the text of every "... WAIT FOR ME:" section, the indexes of its lines)."""
    said, used = [], set()
    for i, l in enumerate(lines):
        m = _WAIT_HEAD.match(l)
        if not m:
            continue
        used.add(i)
        value, j = m.group(1).strip(), i + 1
        said.append(value)
        while not value and j < len(lines) and not lines[j].strip():
            j += 1
        while (j < len(lines) and lines[j].strip() and not _header_line(lines[j])
               and not re.match(r"^[A-Z][A-Z ]{8,}[^a-z]*(?:\([^)]*\))?:", lines[j])
               and (not value or re.match(r"^(?:\s+\S|[-*•‣◦])", lines[j])
                    or not re.match(r"^\s*(?:\d+[.)]|\[)", lines[j]))):   # an unindented second line belongs too
            said.append(_MARKER_LEAD.sub("", lines[j]).strip())
            used.add(j)
            j += 1
    return "; ".join(x for x in said if x), used


def _holds(lines, rows, wait_lines):
    """-> one flag per row: True when the row must not run on its own. `rows` carry the index of their source line."""
    steps = {r[4] for r in rows}
    every = False                                  # a condition on a line that is no step holds every step
    for i, l in enumerate(lines):
        if not l.strip():
            continue
        if i in wait_lines:                        # a condition in the always-wait section holds every step too,
            m = _WAIT_HEAD.match(l)                # whether or not the line was also read as a step
            every = every or bool(_CONDITION.search(m.group(1) if m else l))
            if m:                                   # so does one said before the heading's colon
                every = every or bool(_CONDITION.search(_FOR_ME.sub("", l[:m.start(1)])))
            continue
        if i in steps:
            continue
        if _header_line(l):
            every = every or bool(_ON_PERSON.search(l.split(":", 1)[1]))
        else:
            every = every or bool(_CONDITION.search(l))
    out = []
    for r in rows:
        i = r[4]
        after = next((x for x in lines[i + 1:] if x.strip()), "")
        out.append(every or _held(lines[i]) or bool(_CONTINUES.match(_own(after))))
    return out


def _check(text):
    if not isinstance(text, str):
        raise DescribeError("the description must be text")
    if len(text.encode("utf-8", "surrogatepass")) > MAX_BYTES:
        raise DescribeError("the description is over %d bytes" % MAX_BYTES)
    return text


def _is_command(line):
    s = line.strip()
    words = s.split(None, 1)
    return bool(words and (words[0] in _CMD_WORDS or s.startswith("./") or s.startswith("$ ")
                           or " && " in s or " | " in s or "$(" in s or s.endswith(";")))


def shape(text):
    """-> "sheet" | "list" | "script" | "prose"."""
    lines = [l for l in _check(text).splitlines() if l.strip()]
    if not lines:
        return "prose"
    cmds = sum(1 for l in lines if not _SHEET.match(l) and _is_command(l))     # a sheet line is never a command
    if lines[0].startswith("#!") or cmds * 2 >= len(lines):
        return "script"
    if any(_SHEET.match(l) for l in lines):
        return "sheet"
    if sum(1 for l in lines if _LIST.match(l)) * 2 >= len(lines):
        return "list"
    return "prose"


def _who(bracket):
    b = bracket.strip().lower()
    if b.startswith("me"):
        return "me", ""
    if b in ("claude", "ai"):
        return "claude", ""
    if b.startswith("a local engine"):
        return "engine", ""
    if b.startswith("a connected service"):
        return "service", bracket.split(":", 1)[1].strip() if ":" in bracket else ""
    if b.startswith("a gt tool"):
        return "tool", ""
    return None, ""


def _header_line(line):
    return any(re.match(r"^[ \t]*%s[ \t]*(?:\([^)\n]*\))?[ \t]*:" % re.escape(label), line, re.I)
               for _, label in _HEADERS)


def _header(text, label):
    m = re.search(r"^[ \t]*%s[ \t]*(?:\([^)\n]*\))?[ \t]*:[ \t]*(.*)$" % re.escape(label), text, re.I | re.M)
    return m.group(1).strip() if m else ""


_HERE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def _blocks(text):
    """A script as steps: a comment and the commands under it make one block; a heredoc stays whole. cmd is the
    original text of the commands, byte for byte (no stripping), so it can be shown exactly as written."""
    blocks, tag = [], None
    for l in text.splitlines():
        if tag is not None:
            blocks[-1]["cmd"].append(l)
            if l.strip() == tag:
                tag = None
            continue
        s = l.strip()
        if not s or (s.startswith("#!") and not blocks):
            continue
        if s.startswith("#"):
            if blocks and not blocks[-1]["cmd"]:
                blocks[-1]["title"] += " " + s.lstrip("#").strip()
            else:
                blocks.append({"title": s.lstrip("#").strip(), "cmd": [], "raw": []})
            blocks[-1]["raw"].append(l)
            continue
        if not blocks or (blocks[-1]["cmd"] and not blocks[-1]["raw"][0].lstrip().startswith("#")):
            blocks.append({"title": "", "cmd": [], "raw": []})
        blocks[-1]["cmd"].append(l)
        blocks[-1]["raw"].append(l)
        m = _HERE.search(l)
        if m:
            tag = m.group(2)
    out = []
    for i, b in enumerate(blocks, 1):
        cmd = "\n".join(b["cmd"])
        out.append({"n": i, "title": b["title"] or " ".join(cmd.split())[:70], "cmd": cmd, "raw": "\n".join(b["raw"])})
    return out


def parse(text):
    """-> {name, title, what, inputs, lines, on_fail, check, must_wait, when, shape}. lines: [{n, who, service,
    what, raw, hold}]. `hold`: the line must not run on its own. Nothing a text says makes a step confirmed."""
    kind = shape(text)
    out = {key: _header(text, label) for key, label in _HEADERS}
    out.update(inputs=[], lines=[], shape=kind)
    m = _WHEN.search(text)
    out["when"] = m.group(0).lower() if m else ""
    rows, source = [], text.splitlines()
    out["must_wait"], wait_lines = _always_wait(source)
    if kind == "sheet":
        for i, l in enumerate(source):
            m = _SHEET.match(l)
            if m:
                who, service = _who(m.group(1))
                rows.append((who, service, m.group(2).strip(), l.strip(), i))
            elif _NUMBERED.match(l):                       # a numbered line with no [who] is still a step
                rows.append((None, "", _NUMBERED.match(l).group(1).strip(), l.strip(), i))
            elif l.strip() and _LIST.match(l) and not _header_line(l):     # so is a dash or tick-box line
                rows.append((None, "", _LIST.match(l).group(1).strip(), l.strip(), i))
    elif kind == "list":
        for i, l in enumerate(source):
            m = _LIST.match(l)
            if l.strip() and m:
                rows.append((None, "", m.group(1).strip(), l.strip(), i))
    elif kind == "script":
        for i, l in enumerate(source):
            s = l.strip()
            if not s or s.startswith("#!"):
                continue
            if s.startswith("#"):
                rows.append((None, "", s.lstrip("#").strip(), s, i))
            else:
                rows.append(("me", "", s, s, i))
    else:
        for i, l in enumerate(source):                     # one step per line, as the page promises; sentences split too
            # a held line is never split: cutting at "after" would put the step ahead of what it waits for
            for piece in ([] if _header_line(l) else [l] if _held(l) else _SPLIT.split(l)):
                if piece and piece.strip():
                    rows.append((None, "", piece.strip(), piece.strip(), i))
    out["blocks"] = _blocks(text) if kind == "script" else []
    out["lines"] = [{"n": n, "who": w, "service": sv, "what": wh, "raw": raw, "hold": hold}
                    for n, ((w, sv, wh, raw, _), hold) in enumerate(zip(rows, _holds(source, rows, wait_lines)), 1)]
    return out


# ---- build (J2): person, Claude, engine and wait lines ------------------------------------------------------

_WAIT = re.compile(r"\bwait(?:\s+for)?\s+(\d{1,6})\s*(second|sec|minute|min|hour|hr)s?\b", re.I)
_UNIT = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600}
_FARM_SCHEMA = {"type": "object", "properties": {"result": {"type": "string"}}, "required": ["result"]}
_KEEP = {"schema", "name", "title", "description", "inputs", "steps", "source"}


_BARE_REF = re.compile(r"(?<![A-Za-z0-9_.])steps\.(?=[a-z])")


def _clean(s, cap=120):
    """Plain text: controls out, spaces folded, cut to cap, and no `{{` or `}}` left, whatever the input holds."""
    s = "".join(" " if c in "\t\n\r\x0b\x0c" else c for c in str(s) if c >= " " and not 0x7F <= ord(c) < 0xA0
                and c not in "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\ufeff")
    s = " ".join(s.split())
    while "{{" in s or "}}" in s:
        s = s.replace("{{", "").replace("}}", "")
    s = _BARE_REF.sub("steps ", s)                      # a bare `steps.ID.` is read as a reference by the validator
    return s[:cap].strip()


_CMD_PREFIX = "Run this yourself, in your own terminal (gt does not run it):\n"


def _command_message(cmd):
    """What a step shows for a command the person is to run: the command whole and byte-exact, or a note that says
    why it is not here. gt never runs it. Not carried: over 2000 bytes, a `{{` or `}}` anywhere, a control
    character other than newline and tab, or an invisible or direction-changing character."""
    n = len(cmd.encode("utf-8", "surrogatepass"))
    if n > 2000:
        return "A command goes here. It is %d bytes, too long to show; look at your original." % n
    if "{{" in cmd or "}}" in cmd:
        return "A command goes here. It holds double braces, which gt does not carry; look at your original."
    if any((unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn") and c not in "\n\t") for c in cmd):
        return "A command goes here. It holds hidden characters, which gt does not carry; look at your original."
    return _CMD_PREFIX + cmd


def line_key(line):
    """The key an `answers` entry for this line is stored under: its number and a SHA-256 of its exact bytes."""
    raw = str(line.get("raw", "")).encode("utf-8", "surrogatepass")
    return "%d:%s" % (line.get("n", 0), hashlib.sha256(raw).hexdigest())


def _given(line, a):
    """True when `a` is a stored answer that still counts for `line`: a yes given while the line was not held is not
    one for the line once it is held, so it is asked again."""
    return isinstance(a, dict) and not (a.get("held") is False and line.get("hold"))


def _pick(line, qid, value):
    """The answer to store for a yes: it says whether the line was held as the yes was given."""
    return {"qid": qid, "value": value, "held": bool(line.get("hold"))}


def _confirmed(line, answers, qid, value):
    a = answers.get(line_key(line)) if isinstance(answers, dict) else None
    return _given(line, a) and a.get("qid") == qid and a.get("value") == value


def _farm_class(what):
    w = what.lower()
    return "summarise" if re.search(r"summar", w) else "draft" if re.search(r"draft|write|compose", w) else "extract"


def _words(text):
    return set(re.findall(r"[a-z0-9]+", str(text).lower()))


def candidates(line, cat):
    """The catalog entries a service or tool line may become: for a service, the offered `lotr` entries of the
    connections named by the line; for a tool, the `run` entries. Narrowed to those sharing a word with the line
    when any do. Each carries `pick`, the value an `answers` entry must hold to choose it."""
    if not isinstance(cat, dict):
        return []
    import gt_workflow_compose as K
    if line.get("who") == "service":
        want = str(line.get("service", "")).lower().strip()
        pool = [dict(e, pick="%s:%s" % (e["connection"], e["op"]))
                for conn, group in K.offered_lotr(cat).items() for e in group
                if want and want in str(conn[1]).split("@")[0].lower()]
        key = lambda e: _words(e["op"].replace("_", " "))
    elif line.get("who") == "tool":
        pool = [dict(e, pick=e.get("key")) for e in K.entries_of(cat, kind="run") if e.get("key")]
        key = lambda e: _words(e.get("script", "").replace("_", " ").replace(".py", "") + " " + e.get("what", ""))
    else:
        return []
    mine = _words(line.get("what", ""))
    near = [e for e in pool if key(e) & mine]
    return near or pool


_STOP = frozenset("a an the of to for and or in on at by with from into as my me i we our your you it its is are be "
                  "this that these those each every all any per please then".split())


def _run_entries(cat):
    """Every allow-listed script in the catalog (its `run` entries), read-only or not, vault or not."""
    entries = cat.get("entries") if isinstance(cat, dict) else None
    return [e for e in entries if isinstance(e, dict) and e.get("kind") == "run"
            and isinstance(e.get("script"), str) and e["script"]] if isinstance(entries, list) else []


# Drafts that cannot run as they stand: the script (None: with any first argument, or these first arguments) wants a
# path, a name or an id. The catalog declares no parameters for a `run` entry, so nothing can be taken from the line:
# such a step waits. The dart_* ones could not be tried, so they wait too.
_NEEDS_ARGS = {"gt_scan.py": None, "gt_test_run.py": None, "gt_review_loop.py": None, "gt_sandbox_copy.py": None,
               "gt_validate_step.py": None, "gt_file_read.py": None, "gt_git_read.py": None, "gt_roles.py": None,
               "dart_gate.py": None, "dart_launch.py": None, "dart_worker_update.py": None, "dart_workflow.py": None,
               "gt_check.py": ("run",), "gt_host_read.py": ("cat", "fetch", "put", "run"),
               "gt_job.py": ("result", "status"), "gt_workflow_catalog.py": ("search",)}


def _runs(e):
    """True when the entry's own catalog arguments are enough to run it."""
    script, args = e.get("script"), e.get("args")
    if script not in _NEEDS_ARGS:
        return True
    subs = _NEEDS_ARGS[script]
    return subs is not None and isinstance(args, list) and bool(args) and args[0] not in subs


def read_match(what, cat):
    """The one allow-listed read-only script this line names, else None. Every content word of the line (stop words
    out) must be a word of the script's name, its catalog arguments or its catalog description, and there must be at
    least two such words. Qualifiers are counted over ALL allow-listed scripts, before any filter: when a second one
    qualifies (read-only or not, vault or not) the line is not clear and nothing is picked. The single qualifier is
    then returned only when the catalog marks it read-only (`effect` "read" on an entry of its read-only allow-list,
    `p5`), it needs no vault, and its catalog arguments alone are enough to run it (_runs). This looks at
    words only: whether the line itself holds the step back is _auto()'s job. No scoring."""
    mine = _words(what) - _STOP
    if len(mine) < 2:
        return None
    hit = []
    for e in _run_entries(cat):
        name = re.sub(r"\.py$", "", e["script"].replace("\\", "/").rsplit("/", 1)[-1], flags=re.I)
        desc = e.get("what") if isinstance(e.get("what"), str) else ""
        args = " ".join(str(x) for x in e["args"]) if isinstance(e.get("args"), list) else ""
        if mine <= _words(" ".join((name.replace("_", " "), args, desc))):
            hit.append(e)
            if len(hit) > 1:
                return None
    if len(hit) != 1:
        return None
    e = hit[0]
    if not (e.get("effect") == "read" and e.get("p5") is True) or e.get("needs_vault") or not _runs(e):
        return None
    return e


def _stem(w):
    for end in ("ing", "es", "ed", "s"):
        if w.endswith(end) and len(w) - len(end) >= 3:
            w = w[:-len(end)]
            break
    return w[:-1] if len(w) > 3 and w[-1] == w[-2] else w


def _named(what, script, must_wait):
    """True when the always-wait text names this line or its script, or speaks of everything."""
    if re.search(r"\b(?:everything|anything|all|every|each)\b", must_wait, re.I):
        return True
    mine = {_stem(w) for w in (_words(what) | _words(script.replace(".py", ""))) - _STOP - {"gt"}}
    said = {_stem(w) for w in _words(must_wait) - _STOP}
    return any(a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))) for a in mine for b in said)


def _auto(parsed, line, cat):
    """The script a line runs on its own, else None. Only a line with no [who], no bracket, no condition and no
    timed wait, that the always-wait text does not name."""
    if line.get("who") is not None or line.get("hold", True) or _WAIT.search(line["what"]):
        return None
    e = read_match(line["what"], cat)
    if e is None or _named(line["what"], e["script"], parsed.get("must_wait") or ""):
        return None
    return e


def _catalog_step(line, who, cat, answers, sid, inputs):
    """A `lotr` or `run` step for an answered line, else None (the line stays a todo). Only an `answers` entry for
    this exact line, whose value is one of the offered picks, makes one. The tier is the catalog's."""
    qid = "q-action" if who == "service" else "q-tool"
    a = answers.get(line_key(line)) if isinstance(answers, dict) else None
    if not (_given(line, a) and a.get("qid") == qid):
        return None
    hit = [e for e in candidates(dict(line, who=who), cat) if e["pick"] == a.get("value")]
    if len(hit) != 1:
        return None
    import gt_workflow_compose as K
    e = hit[0]
    if who == "tool":
        if e.get("needs_vault") or not _runs(e):          # a draft that would fail stays a line that waits
            return None
        return {"id": sid, "kind": "run", "title": K.short_title("Run " + e["script"]), "script": e["script"],
                "args": list(e.get("args") or [])}
    trial = dict(inputs)
    args = K.bind_required(e, trial)
    if args is None:
        return None
    inputs.clear()
    inputs.update(trial)
    return K.lotr_step(cat, sid, e, args)


def _message(line, what, default):
    """The message of a step that waits for the person. For a held line it carries the hold in its own words, within
    the 200 characters unparse() keeps, so a saved draft comes back held."""
    if not line.get("hold"):
        return what or default
    return _worded(_clean(line["what"], 200 - len(_STAMP)) or default, True)


def _slug(text, fallback="my-workflow"):
    s = re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")[:50].strip("-")
    return s if len(s) >= 2 and s[0].isalpha() else fallback


def build(parsed, cat=None, answers=None):
    """-> (doc, todo, by, wants). doc: a draft that passes validate_workflow and has no locked tile. todo: lines
    still to finish, each a `you` step with id todo_N. by: step id -> who made it (you, claude, engine, wait, todo).
    wants: what the text asked for that no draft key may hold (when). Service and tool lines wait for J3 and J4:
    until then they are todo steps."""
    answers = answers if isinstance(answers, dict) else {}
    steps, todo, by, inputs = [], [], {}, {}
    if parsed.get("shape") == "script":
        lines = [{"n": b["n"], "who": "me", "service": "", "what": b["title"], "raw": b["raw"], "cmd": b["cmd"]}
                 for b in parsed.get("blocks", [])]
    else:
        lines = parsed["lines"]
    for line in lines:
        n, who, what = line["n"], line.get("who"), _clean(line["what"], 200)
        sid = "s%d" % n
        cstep = _catalog_step(line, who, cat, answers, sid, inputs) if who in ("service", "tool") else None
        wait = _WAIT.search(line["what"])
        secs = int(wait.group(1)) * _UNIT[wait.group(2).lower()] if wait else 0
        match = _auto(parsed, line, cat)
        if wait and 1 <= secs <= 3600 and who in (None, "me"):
            step, kind = {"id": sid, "kind": "wait", "title": _clean(what, 80) or "Wait", "seconds": secs}, "wait"
        elif match is not None:                                     # exactly one read-only script: it runs on its own
            margs = match.get("args")
            step, kind = {"id": sid, "kind": "run", "title": _clean("Run " + match["script"], 80),
                          "script": match["script"], "args": list(margs) if isinstance(margs, list) else []}, "run"
        elif who == "claude":
            step, kind = {"id": sid, "kind": "claude", "title": _clean(what, 80), "prompt": _message(line, what, "Continue.")}, "claude"
        elif who == "engine" and _confirmed(line, answers, "q-who", "engine"):
            step, kind = {"id": sid, "kind": "farm", "title": _clean(what, 80), "class": _farm_class(what),
                          "task": what or "Do this step.", "schema": dict(_FARM_SCHEMA, properties=dict(_FARM_SCHEMA["properties"]))}, "engine"
            if steps:
                step["input"] = "{{steps.%s.output}}" % steps[-1]["id"]
        elif cstep is not None:
            step, kind = cstep, "lotr" if who == "service" else "run"
        elif who in (None, "me"):
            cmd = line.get("cmd") or (line["what"].strip() if _is_command(line["what"]) else "")
            step, kind = {"id": sid, "kind": "you", "title": _clean(what, 80),
                          "message": _command_message(cmd) if cmd else _message(line, what, "Do this step."),
                          "question": "Done? (type yes)"}, "you"
        else:                                                       # engine not yet confirmed, service, tool
            sid = "todo_%d" % n
            tag = "service %s" % _clean(line.get("service", ""), 30) if who == "service" else (who or "you")
            step, kind = {"id": sid, "kind": "you", "title": "To finish (%s): %s" % (tag, _clean(what, 40)),
                          "message": _message(line, what, "Finish this step."),
                          "question": "Done? (type yes)"}, "todo"
            todo.append({"id": sid, "n": n, "what": what})
        if not step["title"]:
            step["title"] = "Step %d" % n
        steps.append(step)
        by[sid] = kind
    if parsed.get("check"):
        kept = _named(parsed["check"], "", parsed.get("must_wait") or "") if parsed.get("must_wait") else False
        steps.append({"id": "check", "kind": "you", "title": "Check it worked",
                      "message": _worded(_clean(parsed["check"], 300 - len(_STAMP)), True) if kept else _clean(parsed["check"], 300),
                      "question": "Did it work? (type yes)"})
        by["check"] = "you"
    if not steps:
        steps.append({"id": "s1", "kind": "you", "title": "Describe the first step", "message": "Add the first step.",
                      "question": "Done? (type yes)"})
        by["s1"] = "you"
    first = parsed["lines"][0]["what"].replace(_STAMP, "") if parsed.get("lines") else ""
    title = _clean(parsed.get("title") or parsed.get("what") or first or "My workflow", 80) or "My workflow"
    doc = {"schema": 1, "name": _slug(parsed.get("name") or title), "title": title,
           "description": _clean(parsed.get("what") or title, 200), "steps": steps, "source": "description"}
    if inputs:
        doc["inputs"] = list(inputs.values())
    wants = {"when": parsed["when"]} if parsed.get("when") else {}
    return doc, todo, by, wants


# ---- questions and answers (J6) -----------------------------------------------------------------------------

MAX_QUESTIONS = 12
_WHO_CHOICES = (("tool", "A gt tool"), ("service", "A connected service"), ("engine", "A local engine"),
                ("claude", "Claude"), ("me", "Me"))
_MARKER = {"me": "[me]", "claude": "[Claude]", "tool": "[a gt tool]", "engine": "[a local engine]"}


def _picked(line, qid, cat, answers):
    """True when `answers` holds a valid pick of this kind for this exact line."""
    a = answers.get(line_key(line)) if isinstance(answers, dict) else None
    return (_given(line, a) and a.get("qid") == qid
            and any(e["pick"] == a.get("value") for e in candidates(line, cat)))


def _label(e):
    if e.get("kind") == "run":
        return (e.get("what") or e.get("script") or "a gt tool")[:80]
    return "%s on %s (%s)" % (e["op"].replace("_", " "), str(e["connection"]).split("@")[0], e["tier"])


def questions(parsed, cat, doc, answers=None):
    """-> [question], at most MAX_QUESTIONS, in line order. A question: {id, qid, n, line, ask, choices[{value,
    label}], default, why}. Every default is the safe one (me, myself, wait): none picks a change, a send or a
    delete. A script asks nothing: each command is a step that waits for the person."""
    answers = answers if isinstance(answers, dict) else {}
    out = []
    if parsed.get("shape") == "script":
        return out
    for line in parsed.get("lines", []):
        if len(out) >= MAX_QUESTIONS:
            break
        n, who, what = line["n"], line.get("who"), _clean(line["what"], 120)

        def ask(qid, text, choices, default, why):
            out.append({"id": "%s:%d" % (qid, n), "qid": qid, "n": n, "line": what, "ask": text,
                        "choices": [{"value": v, "label": l} for v, l in choices], "default": default, "why": why})
        if who is None:
            if not _WAIT.search(line["what"]) and _auto(parsed, line, cat) is None:
                ask("q-who", "Line %d: who does this?" % n, _WHO_CHOICES, "me",
                    "the line does not say who does it")
        elif who == "engine":
            if not _confirmed(line, answers, "q-who", "engine"):
                ask("q-who", "Line %d: let a local engine do this, or do it yourself?" % n,
                    (("engine", "Let a local engine do it"), ("me", "I will do this step myself")), "me",
                    "gt never makes a step run by itself without your yes")
        elif who in ("tool", "service"):
            cands = candidates(line, cat)
            if who == "service" and not cands:
                ask("q-service", "Line %d: %s is not connected here. What should this step do for now?"
                    % (n, line.get("service") or "that service"), (("wait", "Wait for me"), ("leave", "Leave it out")),
                    "wait", "no connected service by that name offers an action")
            elif not _picked(dict(line, who=who), "q-tool" if who == "tool" else "q-action", cat, answers):
                qid = "q-tool" if who == "tool" else "q-action"
                ask(qid, "Line %d: which %s does this?" % (n, "gt tool" if who == "tool" else "action"),
                    [(e["pick"], _label(e)) for e in cands[:5]] + [("myself", "None of these. I will do this step myself")],
                    "myself", "gt never picks a step that runs by itself for you")
    return out


def _sheet_indexes(text):
    """Indexes of the text lines parse() reads as step lines (a sheet), in order."""
    return [i for i, l in enumerate(text.splitlines())
            if _SHEET.match(l) or _NUMBERED.match(l) or (l.strip() and _LIST.match(l) and not _header_line(l))]


def _normalised(text, parsed):
    """A list or prose text as a sheet, so one line can take a [who]. Headers are kept, as are a list's lines that
    are no step (they may hold a condition), and the always-wait text goes last, on one line. _rewrite() then writes
    each hold into the words of its own line, so no hold depends on where a line stood."""
    if parsed["shape"] == "sheet":
        return text
    src = text.splitlines()
    waits = _always_wait(src)[1]                       # the whole always-wait section goes into the tail line
    head = [l for i, l in enumerate(src) if i not in waits and not _WAIT_HEAD.match(l) and (
        _header_line(l) or (parsed["shape"] == "list" and l.strip() and not _LIST.match(l)))]
    tail = ["ANYTHING THAT MUST ALWAYS WAIT FOR ME: " + parsed["must_wait"]] if parsed["must_wait"] else []
    return "\n".join(head + ["%d. %s" % (l["n"], l["what"]) for l in parsed["lines"]] + tail)


def _rewrite(text, parsed, line, marker):
    """The text with this line carrying `marker` as its [who], or the line removed when marker is None. Every line
    held in the text as it was is written with the hold in its own words (_worded), so the new text holds it
    whatever else moves, changes or goes. A step line inside the always-wait section is left as it is: that section
    holds it. When every step that is left is held, or the new text does not read back as the same steps, every line
    that is not a header is written so."""
    text = _normalised(text, parsed)
    lines = text.splitlines()
    idx = _sheet_indexes(text)
    at = idx[line["n"] - 1]
    if marker is not None:
        lines[at] = "%d. %s %s" % (line["n"], marker, line["what"])
    held = {i for i, l in zip(idx, parsed["lines"]) if l.get("hold", True)}
    kept = [i for i in range(len(lines)) if not (i == at and marker is None)]
    own = held - {kept[j] for j in _always_wait([lines[i] for i in kept])[1]}     # a step line inside the always-wait section is held by that section, and
    rows = [(l, i in own) for i, l in enumerate(lines) if not (i == at and marker is None)]   # the phrase there holds all
    left =[i for i in idx if not (i == at and marker is None)]     # the steps of the text being written

    def write(every):
        # a held line says so itself; with `every`, so does every other line that is not a header
        return "\n".join(_worded(l, h or (every and bool(l.strip()) and not _header_line(l))) for l, h in rows)
    new = write(all(i in held for i in left))          # every step that is left is held: every line says so
    now = parse(new)
    if now["shape"] not in ("sheet", "list") or len(now["lines"]) != len(left):
        new = write(True)                              # it does not read back as the same steps: every line is held
    return new


# ---- the hold lives in the line's own words. Nothing about a hold is kept beside the text. ----------------------
def _decide(parsed, cat):
    """`parsed` with what the always-wait text names folded into each line's `hold`. After this `hold` alone says
    whether a line may run on its own. A pure function of the text and the catalog."""
    must = parsed.get("must_wait") or ""
    for l in parsed["lines"]:
        if not l.get("hold", True):
            e = read_match(l["what"], cat)
            l["hold"] = _named(l["what"], e["script"] if e else "", must)
    return parsed


def held_steps(text, cat=None):
    """-> (the ids of the steps whose line must not run on its own, the always-wait text). For the wizard's own
    questions: a held line is never offered a script. Every block of a script is held, and so is the check step
    when every line is."""
    parsed = _decide(parse(text), cat)
    if parsed["shape"] == "script":
        ns, every = [b["n"] for b in parsed.get("blocks", [])], True
    else:
        ns = [l["n"] for l in parsed["lines"] if l.get("hold", True)]
        every = bool(ns) and len(ns) == len(parsed["lines"])
    ids = {"check"} if every else set()
    for n in ns:
        ids.add("s%d" % n)
        ids.add("todo_%d" % n)
    return ids, parsed.get("must_wait") or ""


def answer(text, answers, qid, value, cat=None):
    """-> (text, answers). `qid` is a question's id ("q-who:3"). A value that is not one of that question's choices,
    or a question that is not asked now, changes nothing. An answer that lets a step run (an engine, a tool or a
    service action) goes only into `answers`, keyed to the line's bytes; every other answer rewrites the text, and
    each hold of the text as it was is written into the words of its own line (_rewrite). Nothing about a hold is
    put in `answers`."""
    answers = dict(answers) if isinstance(answers, dict) else {}
    try:
        parsed = _decide(parse(text), cat)
        doc = build(parsed, cat, answers)[0]
        q = next((x for x in questions(parsed, cat, doc, answers) if x["id"] == qid), None)
    except (DescribeError, TypeError, ValueError):
        return text, answers
    if q is None or value not in [c["value"] for c in q["choices"]]:
        return text, answers
    line = parsed["lines"][q["n"] - 1]
    kind = q["qid"]
    if kind == "q-who" and line.get("who") == "engine":
        if value == "engine":
            answers[line_key(line)] = _pick(line, "q-who", "engine")
            return text, answers
        return _rewrite(text, parsed, line, "[me]"), answers
    if kind in ("q-tool", "q-action"):
        if value == "myself":
            return _rewrite(text, parsed, line, "[me]"), answers
        answers[line_key(line)] = _pick(line, kind, value)
        return text, answers
    if kind == "q-service":
        return _rewrite(text, parsed, line, "[me]" if value == "wait" else None), answers
    if kind == "q-who":
        marker = "[a connected service: ?]" if value == "service" else _MARKER[value]
        return _rewrite(text, parsed, line, marker), answers
    return text, answers


# ---- hints (J7) ---------------------------------------------------------------------------------------------

MAX_PER_RULE = 5
_SECRET = re.compile(r"(?i)(?:pass(?:word|wd)?|secret|token|api[_ -]?key)\s*[:=]\s*\S"
                     r"|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{20,}|\bsk-[A-Za-z0-9_-]{20,}"
                     r"|-----BEGIN [A-Z ]*PRIVATE KEY|\bBearer\s+[A-Za-z0-9._~+/=-]{16,}|\b[A-Fa-f0-9]{40,}\b")
_VALUE = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b|\b\d{4}-\d{2}-\d{2}\b|<[A-Za-z][A-Za-z ]{0,30}>")
_SENDS = re.compile(r"\b(?:send|email|e-mail|post|merge|delete|pay|publish)\b", re.I)
_REPEAT = re.compile(r"\brepeat\b|\buntil\b|\bfor each\b", re.I)


def _rule_params(rule, parsed, cat, doc):
    """-> a list of {name: text} fills, one per hint the rule raises (none: it does not fire)."""
    lines = parsed.get("lines", [])
    steps = doc.get("steps", []) if isinstance(doc, dict) else []
    kind = parsed.get("shape")
    if rule == "start":
        return [{}] if not lines else []
    if rule == "who":
        return [{"n": str(l["n"])} for l in lines if l.get("who") is None and kind != "script"
                and not _WAIT.search(l["what"]) and _auto(parsed, l, cat) is None]
    if rule == "script":
        return [{}] if kind == "script" else []
    if rule == "command":
        return [{"n": str(l["n"])} for l in lines if kind != "script" and l.get("who") in (None, "me")
                and _is_command(l["what"])]
    if rule == "waits_maybe":
        return [{"n": str(l["n"])} for l in lines if _SENDS.search(l["what"])]
    if rule == "waits":
        return [{"n": str(i)} for i, st in enumerate(steps, 1) if st.get("kind") == "lotr" and st.get("tier") == "consent"]
    if rule == "schedule":
        return [{"words": _clean(parsed["when"], 40)}] if parsed.get("when") else []
    if rule == "not_connected":
        return [{"service": _clean(l["service"], 40)} for l in lines if l.get("who") == "service" and l.get("service")
                and isinstance(cat, dict) and not candidates(l, cat)]
    if rule == "choose":
        return [{"service": _clean(l.get("service") or "That", 40)} for l in lines
                if l.get("who") == "service" and len(candidates(l, cat)) > 1]
    if rule == "secret":
        return [{"n": str(l["n"])} for l in lines if _SECRET.search(l["raw"])]
    if rule == "value":
        out = []
        for l in lines:
            m = _VALUE.search(l["what"])
            if m:
                out.append({"words": _clean(m.group(0), 40)})
        return out
    if rule == "prose":
        return [{"count": str(len(lines))}] if kind == "prose" and len(lines) > 1 else []
    if rule == "repeat":
        return [{}] if any(_REPEAT.search(l["what"]) for l in lines) else []
    if rule == "long":
        return [{}] if len(lines) > 20 else []
    if rule == "approve":
        return [{"n": str(i), "service": _clean(str(st.get("connection", "")).split("@")[0], 40)}
                for i, st in enumerate(steps, 1) if st.get("kind") == "lotr" and st.get("tier") == "write"]
    if rule == "todo":
        n = sum(1 for st in steps if str(st.get("id", "")).startswith("todo_"))
        return [{"count": str(n)}] if n else []
    return []


def hints(parsed, cat, doc, table):
    """-> [{id, level, text, screens}] for the table's rules that fire. `table` is the shipped
    templates/hints/describe-hints.json list (this module reads no file). A hint's wording is the table's, with
    {name} filled once from the text, cleaned; filled text is never filled again."""
    out = []
    for h in table if isinstance(table, list) else []:
        if not (isinstance(h, dict) and isinstance(h.get("text"), str) and isinstance(h.get("rule"), str)):
            continue
        for fill in _rule_params(h["rule"], parsed, cat, doc)[:MAX_PER_RULE]:
            text = re.sub(r"\{(\w+)\}", lambda m: fill.get(m.group(1), m.group(0)), h["text"])
            out.append({"id": h.get("id"), "level": h.get("level", "info"), "text": text,
                        "screens": h.get("screens", "")})
    return out


# ---- unparse and the one call (J8) --------------------------------------------------------------------------

MAX_ANSWERS = 64
_TODO_TITLE = re.compile(r"^To finish \((engine|tool|you|service(?: (.*?))?)\): ")


def _marker_for(tag, service=""):
    if tag == "engine":
        return "[a local engine]"
    if tag == "tool":
        return "[a gt tool]"
    if tag == "service":
        return "[a connected service: %s]" % (service or "?")
    return "[me]"


def unparse(doc):
    """-> (text, answers): a saved draft back as description lines, so a half-done one can be reopened. The text
    carries no confirmation; a step that runs on its own comes back as a line plus an `answers` entry for it.
    Never raises on a hostile document."""
    steps = doc.get("steps") if isinstance(doc, dict) else None
    steps = [x for x in steps if isinstance(x, dict)] if isinstance(steps, list) else []
    cmds = [x for x in steps if x.get("kind") == "you" and str(x.get("message", "")).startswith(_CMD_PREFIX)]
    body = [x for x in steps if not (x.get("id") == "check" and x.get("kind") == "you")]
    if body and len(cmds) == len(body):
        out = ["#!/bin/sh"]
        for x in body:
            out.append("# " + _clean(x.get("title", ""), 80))
            out.append(x["message"][len(_CMD_PREFIX):])
        return "\n".join(out), {}
    head, lines, picks = [], [], []
    d = doc if isinstance(doc, dict) else {}
    if isinstance(d.get("name"), str) and d["name"]:
        head.append("NAME: " + _clean(d["name"], 103))
    if isinstance(d.get("title"), str) and d["title"]:
        head.append("TITLE: " + _clean(d["title"], 80))
        if isinstance(d.get("description"), str) and _clean(d["description"], 200) != _clean(d["title"], 80):
            head.append("WHAT IT DOES: " + _clean(d["description"], 200))
    for x in steps:
        kind, title = x.get("kind"), _clean(x.get("title", ""), 200)
        pick = None
        if kind == "you" and x.get("id") == "check":
            head.append("HOW I KNOW IT WORKED: " + _clean(x.get("message", ""), 300))
            continue
        if kind == "you":
            m = _TODO_TITLE.match(str(x.get("title", "")))
            msg = str(x.get("message", ""))
            if msg.startswith(_CMD_PREFIX):
                line = "[me] " + _clean(msg[len(_CMD_PREFIX):], 200)
            elif m and str(x.get("id", "")).startswith("todo_"):
                line = "%s %s" % (_marker_for(m.group(1).split()[0], m.group(2) or ""), _clean(msg, 200))
            else:
                line = "[me] " + _clean(msg or title, 200)
        elif kind == "claude":
            line = "[Claude] " + _clean(x.get("prompt", "") or title, 200)
        elif kind == "wait":
            sec = x.get("seconds")
            w = _WAIT.search(title)
            line = title if w and sec == int(w.group(1)) * _UNIT[w.group(2).lower()] else "wait %s seconds" % _clean(sec, 8)
        elif kind == "farm":
            line, pick = "[a local engine] " + _clean(x.get("task", "") or title, 200), ("q-who", "engine")
        elif kind == "lotr":
            conn = str(x.get("connection", ""))
            line = "[a connected service: %s] %s" % (_clean(conn.split("@")[0], 40), title)
            pick = ("q-action", "%s:%s" % (conn, x.get("op", "")))
        elif kind == "run":
            args = x.get("args") if isinstance(x.get("args"), list) else []
            sub = ":" + str(args[0]) if args and isinstance(args[0], str) and not args[0].startswith("-") else ""
            line, pick = "[a gt tool] " + title, ("q-tool", "run:%s%s" % (x.get("script", ""), sub))
        else:
            continue
        lines.append((line, pick))
    text = "\n".join(head + ["%d. %s" % (i, l) for i, (l, _) in enumerate(lines, 1)])
    answers = {}
    try:
        parsed = parse(text)
        for (_, pick), pl in zip(lines, parsed["lines"]):
            if pick:
                answers[line_key(pl)] = _pick(pl, pick[0], pick[1])
    except DescribeError:
        pass
    return text, answers


def wizard(text, answers, cat, table):
    """The one call: -> {doc, todo, by, wants, questions, hints, shape, lines}. The whole text is refused when over the
    size cap or when `answers` is not a dict of at most MAX_ANSWERS entries."""
    if not isinstance(answers, dict) or len(answers) > MAX_ANSWERS:
        raise DescribeError("answers must be at most %d entries" % MAX_ANSWERS)
    parsed = _decide(parse(text), cat)
    doc, todo, by, wants = build(parsed, cat, answers)
    return {"doc": doc, "todo": todo, "by": by, "wants": wants, "questions": questions(parsed, cat, doc, answers),
            "hints": hints(parsed, cat, doc, table), "shape": parsed["shape"], "lines": len(parsed["lines"])}
