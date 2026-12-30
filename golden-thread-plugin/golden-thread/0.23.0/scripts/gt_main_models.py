#!/usr/bin/env python3
"""gt_main_models.py -- what a console session's main model may be beyond Claude and the launcher (gt 0.23.0).

A library for gt_provider.py and the console (gt_ui.py, gt_ui_session.py). Standard library only. It reads two files
and nothing else: ~/.claude/vault-config.json and the farm's service table that file names (`farm_services`, with this
machine's override beside it, as gt-farm's gt_farm_send.parse_services reads them). It runs nothing, opens no socket,
writes nothing, prints nothing, and never opens a key file: a row's `key_file` cell is kept only as "this row has one".

THE TABLE IS UNTRUSTED DATA. It is a file of the vault, which a session can write. So: a regular file of at most
MAX_TABLE bytes, UTF-8, at most MAX_ROWS rows; a header that names a column twice, a name that occurs twice (after the
fold gt-farm uses: case, full-width forms, zero-width characters) or an override that exists and holds no rows leaves
the WHOLE table unread, with the reason in words (gt-farm refuses the same tables); every cell this module hands on is
checked against a strict shape first, and a row that fails a check is left out or listed as unusable with the reason.

    farm_rows(home)          -> ([row], why)     the table's rows, checked; [] and the reason when it cannot be read
    openrouter_models(home)  -> {models, labels, why}    the model ids of the table's OpenRouter rows
    local_engines(home)      -> {engines, off, why}      the table's local engines on THIS machine, and the ones that
                                                         say they are local and cannot be a main model, each with why
    local_engine(home, name) -> (engine, "") or (None, why)    one of them, for a start
    model_problem(model)     -> "" or why a model id may not be a main model through a proxy (Claude, a router, a preset)

AN OPENROUTER ROW is a `chat-completions` row whose base_url is https://openrouter.ai on port 443: the host decides,
never the free-text `provider` label (gt_farm_egress.engine_family holds the same rule). Claude models are never
offered: they run direct, on the owner's own account, never through OpenRouter or a proxy.

A LOCAL ENGINE that can be a main model is a `chat-completions` row that says `local: yes`, whose base_url is on THIS
machine (http or https to 127.0.0.1, localhost or [::1], with a port: the address rule gt_provider.py holds for a
plain-http address), that names no key file (the translator starts it with no key) and whose model is a plain model
name. A row that says it is local and is somewhere else on the network is NOT offered: it is listed as unusable with
that reason, because serving it would mean loosening the translator's address rule, which is the owner's call.
"""
import json
import os
import re
import socket
import stat
import unicodedata

MAX_CONFIG = 1 << 20
MAX_TABLE = 1 << 20
MAX_ROWS = 500
MAX_CELL = 400

NAME = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._@:-]{0,79}\Z")            # an engine row's name
MODEL = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]{0,79}\Z")          # gt_provider.py's and proxy.js's model shape
OPENROUTER_URL = re.compile(r"\Ahttps://openrouter\.ai(?::443)?(?:/[A-Za-z0-9._~-]+)*/?\Z")
# this machine, with a port, and a plain lower-case path: what gt_provider.url_ok takes
LOOPBACK_URL = re.compile(r"\Ahttps?://(?:127\.0\.0\.1|localhost|\[::1\]):([0-9]{1,5})(?:/[a-z0-9._~-]+)*/?\Z")
YES = ("yes", "y", "true", "on", "1")
# The main model on Claude never goes through a proxy or a reseller: the name, the maker, and the bare tier words (a
# letter run that IS haiku, sonnet, opus or fable; a non-Claude id holding such a word is refused too: fail closed)
CLAUDE_NAME = re.compile(r"claude|anthropic", re.I)
CLAUDE_TIERS = ("haiku", "sonnet", "opus", "fable")
# not a model: a router or a saved preset resolves server-side to any model, Claude included
ROUTER_NAME = re.compile(r"(?:\A|/)auto(?:[:@].*)?\Z|\Aopenrouter/|@preset/", re.I)


def model_problem(model):
    """-> "" when `model` may be a hosted main model, else why not (plain words, never the value)."""
    if not isinstance(model, str) or not MODEL.match(model):
        return "it is not a model name (letters, digits and . _ : / @ -, at most 80 characters)"
    if CLAUDE_NAME.search(model) or any(run in CLAUDE_TIERS for run in re.findall(r"[a-z]+", model.lower())):
        return "it names a Claude model: Claude runs direct on your own account, never through OpenRouter or a proxy"
    if ROUTER_NAME.search(model):
        return "it is a router or a preset, which can resolve to any model: name the model itself"
    return ""


def machine_name():
    """This machine's short, lower-case name: the key of its table override (gt_farm_send.machine_name)."""
    return socket.gethostname().split(".")[0].strip().lower()


def _read(path, cap):
    """-> the text of a regular file of at most `cap` bytes, UTF-8, else None."""
    try:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > cap:
            return None
        with open(path, "rb") as fh:
            raw = fh.read(cap + 1)
    except OSError:
        return None
    if len(raw) > cap:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _home(home):
    return os.path.abspath(str(home)) if home else os.path.expanduser("~")


def table_path(home=None):
    """-> the service table's path as gt-farm resolves it (farm_services, relative to vault_path), or None."""
    text = _read(os.path.join(_home(home), ".claude", "vault-config.json"), MAX_CONFIG)
    try:
        cfg = json.loads(text) if text is not None else None
    except (ValueError, RecursionError):
        cfg = None
    p = cfg.get("farm_services") if isinstance(cfg, dict) else None
    if not isinstance(p, str) or not p or len(p) > 1024 or "\0" in p:
        return None
    p = os.path.expanduser(p)
    vault = cfg.get("vault_path")
    if not os.path.isabs(p):
        if not isinstance(vault, str) or not vault or "\0" in vault:
            return None
        p = os.path.join(os.path.expanduser(vault), p)
    return p


class _Refused(Exception):
    """The table cannot be used as a whole. args: (why,)."""


def _parse(text):
    """-> [row dict] of the first Markdown table whose header has a `name` column (gt_farm_send.parse_table_text)."""
    rows, header = [], None
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            if header and rows:
                break
            header = None
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if header is None:
            keys = [re.sub(r"[\s-]+", "_", c.strip("*` ").lower()) for c in cells]
            if "name" in keys:
                named = [k for k in keys if k]
                if len(set(named)) != len(named):
                    raise _Refused("the farm services table names a column twice")
                header = keys
            continue
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        r = {k: v.strip("` ") for k, v in zip(header, cells)}
        if r.get("name"):
            rows.append(r)
            if len(rows) > MAX_ROWS:
                raise _Refused("the farm services table holds more than %d rows" % MAX_ROWS)
    return rows


def _fold(name):
    """The fold gt-farm compares names with: NFKC, format characters removed, lower case."""
    t = "".join(c for c in unicodedata.normalize("NFKC", str(name or "")) if unicodedata.category(c) != "Cf")
    return t.strip().lower()


def _unique(rows, where):
    seen = set()
    for r in rows:
        k = _fold(r["name"])
        if k in seen:
            raise _Refused("%s names an engine twice" % where)
        seen.add(k)
    return rows


def _cell(r, key):
    v = r.get(key)
    return v if isinstance(v, str) and len(v) <= MAX_CELL else ""


def _checked(r):
    """One raw row -> what this module reads of it, or None when its name is not a name. Nothing else is kept: the
    key file's path is not, only whether the row names one."""
    name = _cell(r, "name")
    if not NAME.match(name):
        return None
    return {"name": name, "transport": _cell(r, "transport").strip().lower(), "base_url": _cell(r, "base_url").rstrip("/"),
            "model": _cell(r, "model"), "local": _cell(r, "local").strip().lower() in YES,
            "has_key": bool(str(r.get("key_file") or "").strip()),
            "data_policy": [t for t in re.split(r"[\s,;|]+", _cell(r, "data_policy").lower()) if t]}


def farm_rows(home=None):
    """-> ([checked row], "") or ([], why): the service table merged with this machine's override, as gt-farm merges
    them (a row of the same name replaces the shared row, a new name is added at the end)."""
    path = table_path(home)
    if path is None:
        return [], "no farm services table is set (farm_services in vault-config.json)"
    text = _read(path, MAX_TABLE)
    if text is None:
        return [], "the farm services table could not be read (a plain file of at most %d bytes)" % MAX_TABLE
    try:
        rows = _unique(_parse(text), "the farm services table")
        base, ext = os.path.splitext(path)
        over = "%s.%s%s" % (base, machine_name(), ext)
        if os.path.lexists(over):
            more = _read(over, MAX_TABLE)
            extra = _unique(_parse(more), "this machine's override of the farm services table") if more is not None else []
            if not extra:
                raise _Refused("this machine's override of the farm services table holds no rows or could not be read")
            at = {r["name"]: i for i, r in enumerate(rows)}
            for r in extra:
                if r["name"] in at:
                    rows[at[r["name"]]] = r
                else:
                    at[r["name"]] = len(rows)
                    rows.append(r)
            if len(rows) > MAX_ROWS:
                raise _Refused("the farm services table holds more than %d rows" % MAX_ROWS)
            _unique(rows, "the farm services table, with this machine's override,")
    except _Refused as x:
        return [], x.args[0]
    return [c for c in (_checked(r) for r in rows) if c is not None], ""


def is_openrouter(row):
    """True for a direct chat-completions row on https://openrouter.ai, port 443. The host decides."""
    return row.get("transport") == "chat-completions" and bool(OPENROUTER_URL.match(row.get("base_url") or ""))


def openrouter_models(home=None):
    """-> {"models": [model id], "labels": {model id: text}, "why": ""} from the table's OpenRouter rows, in table
    order, each id once; a row whose model is not a plain model id, or names Claude, a router or a preset, is left out.
    "why" says why nothing is offered (no table, or no such row)."""
    rows, why = farm_rows(home)
    models, names = [], {}
    for r in rows:
        if is_openrouter(r) and not model_problem(r["model"]):
            if r["model"] not in names:
                models.append(r["model"])
            names.setdefault(r["model"], []).append(r["name"])
    labels = {m: "%s (farm row%s %s)" % (m, "s" if len(names[m]) > 1 else "", ", ".join(names[m][:4])) for m in models}
    if not models and not why:
        why = "no OpenRouter row in your farm services table"
    return {"models": models, "labels": labels, "why": "" if models else why}


# why a row that says it is local cannot be a main model, and what would change that
OFF_NOT_HERE = ("its address is not on this machine: the translator sends plain http, and a request with no key, only to "
                "this machine (127.0.0.1, localhost or [::1], with a port)")
HOW_NOT_HERE = ("Serving an engine elsewhere on your network means loosening that address rule: your decision. Until "
                "then, run the engine on this machine or forward a port of this machine to it.")
OFF_KEYED = "its row names a key file: a local main model is started with no key, and the translator reads no farm key file"
HOW_KEYED = "Run the engine without a key on this machine, or ask for keyed local engines to be supported."
HOW_MODEL = "Name the model in the row's `model` cell as the engine itself names it."


def _local_problem(r):
    """-> ("", "") when the row can be a local main model, else (why not, what would fix it)."""
    m = LOOPBACK_URL.match(r["base_url"])
    if not m or not 0 < int(m.group(1)) < 65536:
        return OFF_NOT_HERE, HOW_NOT_HERE
    if r["has_key"]:
        return OFF_KEYED, HOW_KEYED
    if not r["model"]:
        return "its row names no model", HOW_MODEL
    why = model_problem(r["model"])
    if why:
        return "its model cannot be used: " + why, HOW_MODEL
    return "", ""


def local_engines(home=None):
    """-> {"engines": [{name, model, base_url}], "off": [{name, reason, how}], "why": ""}: the table's rows that say
    `local: yes` and are chat-completions engines, split into the ones that can be a local main model and the ones that
    cannot (each with the reason and what would fix it; never an address). "why": why the list is empty."""
    rows, why = farm_rows(home)
    engines, off = [], []
    for r in rows:
        if not r["local"] or r["transport"] != "chat-completions":
            continue
        problem, how = _local_problem(r)
        if problem:
            off.append({"name": r["name"], "reason": problem, "how": how})
        else:
            engines.append({"name": r["name"], "model": r["model"], "base_url": r["base_url"]})
    if not engines and not off and not why:
        why = "no local engine in your farm services table (a chat-completions row with local: yes)"
    return {"engines": engines, "off": off, "why": "" if engines or off else why}


def local_engine(home, name):
    """-> ({name, model, base_url}, "") for the local engine `name` when it can be a main model now, else (None, why).
    Read again at each call: the table is the source, never a value the caller carried."""
    if not isinstance(name, str) or not NAME.match(name):
        return None, "the engine was not named, or its name is not an engine name"
    got = local_engines(home)
    for e in got["engines"]:
        if e["name"] == name:
            return e, ""
    for x in got["off"]:
        if x["name"] == name:
            return None, "the engine %s cannot be a main model: %s" % (name, x["reason"])
    return None, "no local engine named %s in your farm services table%s" % (name, " (%s)" % got["why"] if got["why"] else "")
