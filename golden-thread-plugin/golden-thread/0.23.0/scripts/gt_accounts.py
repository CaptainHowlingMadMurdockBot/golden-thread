#!/usr/bin/env python3
"""gt_accounts.py -- what each account has used, and what is left where that is known (gt 0.23.0). Standard library only.

    gt_accounts.py show [--json]                      per account: used today / this week / this month, the last limit hit,
                                                      caps you entered (WARN at 80 %), remaining where known
    gt_accounts.py show --by workflow [NAME] [--run ID] [--json]
                                                      the same counts grouped by workflow, run and step, by account in each
    gt_accounts.py set-cap ACCOUNT KIND VALUE         store a vendor cap you read off the vendor's page (VALUE `none` removes it);
                                                      KIND is METRIC-WINDOW: calls|tokens|usd - 5h|day|week|month
    gt_accounts.py map [--row NAME | --key SOURCE] [ACCOUNT|none]
                                                      which account a farm row uses: by row name, or by its key source NAME
                                                      (`keychain:SERVICE/ACCOUNT` or a key-file path, never a key value)
    gt_accounts.py probe ACCOUNT                      a cheap check where one exists (chatgpt-plan: one tiny request)

THE ACCOUNTS are kept apart and never merged: claude (the Claude plan: its percentages come from gt-usage's status-line
readings), chatgpt-plan (gt's own ChatGPT sign-in, used by the translator and the farm), google-ai-pro (a flat-fee plan:
calls, tokens and 429s, no dollars), google-payg (metered: dollars), openrouter (metered: dollars, with gt-farm's
monthly budget), local (no limit). google-unassigned holds Google farm rows no map entry names; unassigned any other row.

THE LEDGER ~/.claude/golden-thread/usage/accounts.jsonl (mode 600, appended through O_NOFOLLOW|O_NONBLOCK; at 256 KiB
renamed to a new generation accounts.jsonl.<UTC ns>-<pid>-<random>, a name nothing else has, so a rotation never lands
on another file; the oldest generations are removed once all of them pass KEEP x 256 KiB) holds counts only, one line per call: time, account,
engine, model, input_tokens, output_tokens, estimated, status, limit_hit, usd (metered accounts only, else null), source (SOURCES) and, inside a
workflow step, workflow, run and step (from GT_WORKFLOW, GT_RUN, GT_STEP; a value that is not [A-Za-z0-9._-]{1,64} is
dropped, not stored, and so is a key-shaped name or label). Never content, a token, a header or a key. Writers: the translator (proxy.js) for ChatGPT-plan
calls, gt_farm_send.py for every farm request line, and `probe` here. A line that cannot be written is skipped: the
ledger never stops a call. Windows are UTC: today from 00:00, this month from the 1st, the week and 5 h rolling.

CAPS (account-caps.json) and the MAP (account-map.json) are mode-600 files beside the ledger, written only by this
command; a cap only ever WARNS, it never stops or refuses a job. The farm's service table is never written.
Exit: 0 | 1 failed | 2 usage.
"""
import calendar
import datetime
import json
import math
import os
import re
import secrets
import stat
import sys
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ACCOUNTS = ("claude", "chatgpt-plan", "google-ai-pro", "google-payg", "google-unassigned", "openrouter", "local", "unassigned")
SHOWN = ("claude", "chatgpt-plan", "google-ai-pro", "google-payg", "openrouter", "local")   # always shown; the rest when used
METERED = ("google-payg", "openrouter")              # the accounts whose lines carry dollars
SOURCES = ("translator", "farm", "provider", "probe", "manual")
FIELDS = ("time", "account", "engine", "model", "input_tokens", "output_tokens", "estimated", "status", "limit_hit", "usd",
          "source")
WF_FIELDS = (("workflow", "GT_WORKFLOW"), ("run", "GT_RUN"), ("step", "GT_STEP"))
LEDGER_NAME, LOG_CAP, KEEP = "accounts.jsonl", 256 * 1024, 8
GENERATION = re.compile(r"\Aaccounts\.jsonl\.[0-9]{20}-[0-9]{1,10}-[0-9a-f]{8}\Z")   # a rotated generation: UTC ns, pid, random
STUCK = LOG_CAP + 64 * 1024     # a ledger this big has not rotated: writers rotate at LOG_CAP, a few lines over at most
MAP_NAME, CAPS_NAME, FILE_CAP = "account-map.json", "account-caps.json", 64 * 1024
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
NONBLOCK = getattr(os, "O_NONBLOCK", 0)
NAME = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,63}\Z")       # an engine or model name as stored
KEYLIKE = re.compile(r"[A-Za-z0-9]{20}")         # a run no model name has and most keys do: such a name is stored as "other"
LABEL = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")                       # a workflow, run or step id
KEY_SOURCE = re.compile(r"\A(keychain:[A-Za-z0-9._-]{1,64}/[A-Za-z0-9._-]{1,64}|~?/[A-Za-z0-9._/-]{1,240})\Z")
METRICS, WINDOWS = ("calls", "tokens", "usd"), ("5h", "day", "week", "month")
CAP_KINDS = tuple("%s-%s" % (m, w) for m in METRICS for w in WINDOWS)
WARN_AT, MAX_COUNT, MAX_USD = 0.8, 10 ** 9, 10.0 ** 6
LIMIT_CODES = ("subscription_sharing_usage_limit_exceeded",)
PROBE_IN = 15                    # the probe's request (its prompt and instructions) at 4 characters a token, when no usage came back
CHATGPT_REMAINING = "remaining: unknown (see chatgpt.com/settings/usage, or Codex /status)"
UNKNOWN_REMAINING = "remaining: unknown (enter the vendor cap with set-cap)"


def _dir():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "usage")


def _uid_ok(st):
    return not hasattr(os, "geteuid") or st.st_uid == os.geteuid()


def _usage_dir():
    """-> the usage folder when it is a real folder of this user (made if missing); raises OSError otherwise. The folder is
    shared with gt-usage, so its mode is left alone; the files this script writes are mode 600."""
    d = _dir()
    os.makedirs(d, 0o700, exist_ok=True)
    fd = os.open(d, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode) or not _uid_ok(st):
            raise PermissionError("the usage folder is not a folder of this user")
    finally:
        os.close(fd)
    return d


def _read_private(path, cap, private=False):
    """The first `cap` bytes of a regular file of this user (never through a link, never waiting on a FIFO). private: also
    refuse a file another user may read or write. Raises OSError (FileNotFoundError when absent)."""
    fd = os.open(path, os.O_RDONLY | NOFOLLOW | NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not _uid_ok(st):
            raise PermissionError("not a regular file of this user")
        if private and os.name != "nt" and stat.S_IMODE(st.st_mode) & 0o077:
            raise PermissionError("not mode 600")
        out, n = [], 0
        while n < cap:
            b = os.read(fd, min(65536, cap - n))
            if not b:
                break
            out.append(b)
            n += len(b)
        return b"".join(out)
    finally:
        os.close(fd)


def _write_private(path, doc):
    """Replace `path` with `doc` as JSON: a new mode-600 temp file beside it (O_EXCL, never through a link), then os.replace."""
    tmp = os.path.join(os.path.dirname(path), ".%s.%d.%s.tmp" % (os.path.basename(path), os.getpid(), secrets.token_hex(6)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW | getattr(os, "O_BINARY", 0), 0o600)
    try:
        try:
            os.write(fd, (json.dumps(doc, sort_keys=True, indent=1) + "\n").encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# -- the writer ---------------------------------------------------------------------------------------------------------

def _count(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 <= v <= MAX_COUNT else 0


def _name(v):
    return v if isinstance(v, str) and NAME.match(v) and not KEYLIKE.search(v) else "other"


def _labels(env=None):
    env = os.environ if env is None else env
    out = {}
    for field, var in WF_FIELDS:
        v = env.get(var)
        if isinstance(v, str) and LABEL.match(v) and not KEYLIKE.search(v):
            out[field] = v
    return out


def line_for(account, engine, model, input_tokens, output_tokens, status, limit_hit, source, usd=None, estimated=False,
             now=None, env=None):
    """-> the ledger line (a dict of the fixed field set, plus the workflow labels that pass LABEL). Anything outside a
    field's shape is replaced (a name by "other", a count by 0, an account by "unassigned"), never stored as given."""
    acct = account if account in ACCOUNTS else "unassigned"
    try:
        st = int(status) if not isinstance(status, bool) else 0
    except (TypeError, ValueError, OverflowError):
        st = 0
    money = None
    if acct in METERED and isinstance(usd, (int, float)) and not isinstance(usd, bool) and math.isfinite(usd) \
            and 0 <= usd < MAX_USD:
        money = round(float(usd), 6)
    line = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now)),
            "account": acct,
            "engine": _name(engine), "model": _name(model),
            "input_tokens": _count(input_tokens), "output_tokens": _count(output_tokens), "estimated": estimated is True,
            "status": st if 0 <= st <= 999 else 0, "limit_hit": limit_hit is True or st == 429, "usd": money,
            "source": source if source in SOURCES else "manual"}
    line.update(_labels(env))
    return line


def _open_log(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | NOFOLLOW | NONBLOCK | getattr(os, "O_BINARY", 0), 0o600)
    st = os.fstat(fd)
    if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and _uid_ok(st):    # a hard link is another file's second name
        return fd, st
    os.close(fd)
    return None, None


def generations(d):
    """-> the names of the rotated generations in folder d, oldest first (the UTC ns at the front of each name sorts them);
    [] when the folder cannot be listed."""
    try:
        return sorted(n for n in os.listdir(d) if GENERATION.match(n))
    except OSError:
        return []


def _rotate(path):
    """path -> a new generation name no file has (UTC ns, pid, random), then the oldest generations past KEEP x LOG_CAP
    bytes are removed. No numbered shift: a rename onto a new name never overwrites anything, so two writers rotating at
    once leave at most one small extra generation and lose nothing. A rename that fails leaves the ledger where it is."""
    try:
        os.rename(path, "%s.%020d-%d-%s" % (path, time.time_ns(), os.getpid(), secrets.token_hex(4)))
    except OSError:
        return
    _prune(os.path.dirname(path))


def _prune(d):
    """Remove the oldest generations while all of them together pass KEEP x LOG_CAP bytes; the newest is always kept.
    Only regular files of this user count or are removed; a step that fails is skipped."""
    sized = []
    for n in generations(d):
        try:
            st = os.lstat(os.path.join(d, n))
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and _uid_ok(st):
            sized.append((n, st.st_size))
    total = sum(z for _, z in sized)
    while len(sized) > 1 and total > KEEP * LOG_CAP:
        n, z = sized.pop(0)
        try:
            os.unlink(os.path.join(d, n))
        except OSError:
            pass
        total -= z


def _names(path, st):
    """-> True when path still names the open file st (another writer may have rotated it since it was opened)."""
    try:
        now = os.lstat(path)
    except OSError:
        return False
    return (now.st_ino, now.st_dev) == (st.st_ino, st.st_dev)


def append(line):
    """Append one line (a dict from line_for). Never raises, never waits, never stops a call: a ledger that cannot be
    written (a link, a hard link, not this user's, a FIFO, a full disk) is skipped."""
    try:
        path = os.path.join(_usage_dir(), LEDGER_NAME)
        data = (json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
        fd, st = _open_log(path)
        if fd is None:
            return
        try:
            if st.st_size >= LOG_CAP:                 # rotated only while the name is still this file; then the name is
                if _names(path, st):                  # opened again and the line appended, renamed or not: never emptied
                    _rotate(path)
                os.close(fd)
                fd = None
                fd, st = _open_log(path)
                if fd is None:
                    return
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            os.write(fd, data)
        finally:
            if fd is not None:
                os.close(fd)
    except (OSError, ValueError, TypeError, OverflowError):
        pass


def record(account, engine, model, input_tokens, output_tokens, status, limit_hit, source, usd=None, estimated=False,
           env=None):
    """line_for + append, for a writer that is not this script (gt_farm_send.py, gt_farm_broker.py). env: where the
    workflow labels come from ({GT_WORKFLOW: ..} as the farm's closed environment kept them; {} for none; None: this
    process's environment). Never raises."""
    try:
        append(line_for(account, engine, model, input_tokens, output_tokens, status, limit_hit, source, usd, estimated,
                        env=env))
    except Exception:                                           # noqa: BLE001 -- the ledger never costs a call
        pass


# -- the account of a farm row ------------------------------------------------------------------------------------------

def read_map():
    """-> ({"rows": {name: account}, "keys": {source: account}}, problem or None). A file that is not a mode-600 regular
    file of this user is ignored (and said), never half-read."""
    empty = {"rows": {}, "keys": {}}
    try:
        doc = json.loads(_read_private(os.path.join(_dir(), MAP_NAME), FILE_CAP, private=True).decode("utf-8"))
    except FileNotFoundError:
        return empty, None
    except (OSError, ValueError, UnicodeDecodeError):
        return empty, "account-map.json is ignored: not a readable mode-600 file of this user (rewrite it with map)"
    out = {"rows": {}, "keys": {}}
    for part, rx in (("rows", NAME), ("keys", KEY_SOURCE)):
        d = doc.get(part) if isinstance(doc, dict) else None
        for k, v in (d.items() if isinstance(d, dict) else ()):
            if isinstance(k, str) and rx.match(k) and v in ACCOUNTS:
                out[part][k] = v
    return out, None


HOST_PROVIDER = {"openrouter.ai": "openrouter", "generativelanguage.googleapis.com": "google"}


def account_for(engine, amap=None):
    """-> the account label of a farm engine (a gt_farm_send engine dict): the map's row entry, local, the ChatGPT-plan
    sign-in, the map's entry for the row's key source NAME, OpenRouter, then google-unassigned / unassigned (the provider
    column, else the base_url's host for a row without one). The key value is never read: only the key_file column,
    which names where the key is."""
    try:
        m = read_map()[0] if amap is None else amap
        name, kf = str(engine.get("name") or ""), str(engine.get("key_file") or "")
        prov = str(engine.get("provider") or "").lower()
        if name in m["rows"]:
            return m["rows"][name]
        if engine.get("local"):
            return "local"
        if kf == "chatgpt-plan":
            return "chatgpt-plan"
        if kf in m["keys"]:
            return m["keys"][kf]
        if not prov:                                            # a signed manifest row (the broker's) has no provider
            host = (urllib.parse.urlsplit(str(engine.get("base_url") or "")).hostname or "").lower()
            prov = HOST_PROVIDER.get(host, "")
        if prov == "openrouter":
            return "openrouter"
        return "google-unassigned" if prov == "google" else "unassigned"
    except Exception:                                           # noqa: BLE001
        return "unassigned"


PROVIDER_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,31}\Z")


def provider_for(engine):
    """-> the PROVIDER id a provider concurrency limit is keyed on, or "" when it cannot be resolved.
    Order: local -> the provider column (strict) -> the base_url host -> chatgpt-plan -> "".
    A provider column of another shape (spaces, slashes, too long, not a str) is unresolved and does NOT fall
    through to the host. Never raises, never guesses, never reads a key value."""
    try:
        if not isinstance(engine, dict):
            return ""
        if engine.get("local"):
            return "local"
        prov = engine.get("provider")
        if prov is not None:
            if not isinstance(prov, str):
                return ""
            prov = prov.lower()
            return prov if PROVIDER_RE.match(prov) else ""
        host = (urllib.parse.urlsplit(str(engine.get("base_url") or "")).hostname or "").lower()
        if host in HOST_PROVIDER:
            return HOST_PROVIDER[host]
        if engine.get("key_file") == "chatgpt-plan":
            return "openai"
        return ""
    except Exception:                                           # noqa: BLE001
        return ""


# -- the reader ---------------------------------------------------------------------------------------------------------

def _epoch(stamp):
    try:
        return calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError, OverflowError):
        return None


def _clean(d):
    """A parsed line cut back to the fixed field set and its shapes, or None. What another process wrote is never shown
    as written: names that fail NAME become "other", unknown keys are dropped."""
    if not isinstance(d, dict) or d.get("account") not in ACCOUNTS:
        return None
    t = _epoch(d.get("time"))
    if t is None:
        return None
    line = line_for(d["account"], d.get("engine"), d.get("model"), d.get("input_tokens"), d.get("output_tokens"),
                    d.get("status"), d.get("limit_hit"), d.get("source"), d.get("usd"), d.get("estimated"), now=t,
                    env={var: d.get(f) for f, var in WF_FIELDS})
    line["t"] = t
    return line


def _read_tail(path, cap):
    """The LAST `cap` bytes of a regular file of this user (never through a link, never waiting on a FIFO), from the first
    whole line in them. Raises OSError (FileNotFoundError when absent)."""
    fd = os.open(path, os.O_RDONLY | NOFOLLOW | NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not _uid_ok(st):
            raise PermissionError("not a regular file of this user")
        start = max(0, st.st_size - cap)
        os.lseek(fd, start, os.SEEK_SET)
        out, n = [], 0
        while n < cap:
            b = os.read(fd, min(65536, cap - n))
            if not b:
                break
            out.append(b)
            n += len(b)
        raw = b"".join(out)
        return raw[raw.find(b"\n") + 1:] if start else raw
    finally:
        os.close(fd)


def ledger_files():
    """-> the paths that hold the ledger, oldest first: the rotated generations (by the timestamp in each name), then the
    ledger itself. At most (KEEP + 2) x 2 x LOG_CAP bytes' worth of the newest generations are named."""
    d = _dir()
    names, budget = [], (KEEP + 2) * 2 * LOG_CAP
    for n in reversed(generations(d)):
        try:
            budget -= min(os.lstat(os.path.join(d, n)).st_size, 2 * LOG_CAP)
        except OSError:
            continue
        if budget < 0:
            break
        names.append(n)
    return [os.path.join(d, n) for n in reversed(names)] + [os.path.join(d, LEDGER_NAME)]


def ledger_problem():
    """-> a one-line note when the ledger has grown past rotation (its folder will not take a rename), else None."""
    try:
        size = os.lstat(os.path.join(_dir(), LEDGER_NAME)).st_size
    except OSError:
        return None
    if size < STUCK:
        return None
    return ("the ledger is %d KiB and cannot rotate (its folder refuses the rename): it keeps growing, and show reads "
            "only its newest %d KiB" % (size // 1024, 2 * LOG_CAP // 1024))


def read_lines():
    """Every line of the ledger and its kept generations, oldest first; junk skipped. Each file is read from its END
    (its newest 2 x LOG_CAP bytes), so a ledger that cannot rotate still shows its newest usage. Never waits."""
    out = []
    for p in ledger_files():
        try:
            raw = _read_tail(p, LOG_CAP * 2)
        except OSError:
            continue
        for s in raw.decode("utf-8", "replace").splitlines():
            try:
                ln = _clean(json.loads(s))
            except ValueError:
                continue
            if ln:
                out.append(ln)
    out.sort(key=lambda x: x["t"])
    return out


def _zero():
    return {"calls": 0, "input_tokens": 0, "output_tokens": 0, "tokens": 0, "usd": 0.0, "limit_hits": 0}


def _add(b, ln):
    b["calls"] += 1
    b["input_tokens"] += ln["input_tokens"]
    b["output_tokens"] += ln["output_tokens"]
    b["tokens"] += ln["input_tokens"] + ln["output_tokens"]
    b["usd"] = round(b["usd"] + (ln["usd"] or 0.0), 6)
    b["limit_hits"] += 1 if ln["limit_hit"] else 0


def _starts(now):
    g = time.gmtime(now)
    day = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, 0, 0, 0))
    return {"5h": now - 5 * 3600, "day": day, "week": now - 7 * 86400,
            "month": calendar.timegm((g.tm_year, g.tm_mon, 1, 0, 0, 0))}


def _tokens(lines, lo, hi):
    return sum(x["input_tokens"] + x["output_tokens"] for x in lines if lo <= x["t"] < hi)


def read_caps():
    """-> ({account: {kind: value}}, problem or None)."""
    try:
        doc = json.loads(_read_private(os.path.join(_dir(), CAPS_NAME), FILE_CAP, private=True).decode("utf-8"))
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError, UnicodeDecodeError):
        return {}, "account-caps.json is ignored: not a readable mode-600 file of this user (re-enter the caps with set-cap)"
    out = {}
    caps = doc.get("caps") if isinstance(doc, dict) else None
    for acct, kinds in (caps.items() if isinstance(caps, dict) else ()):
        if acct in ACCOUNTS and isinstance(kinds, dict):
            for k, v in kinds.items():
                if k in CAP_KINDS and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0:
                    out.setdefault(acct, {})[k] = float(v)
    return out, None


def plan_usage_percent():
    """EXTENSION POINT (not built): the ChatGPT plan's own used percent and reset time. The only known source is an
    unofficial ChatGPT backend endpoint that needs another app's sign-in token; reading that is not authorised, so this
    returns None until the owner decides. -> None, or later {"used_percent": float, "resets_at": epoch}."""
    return None


def _version_key(name):
    """A release folder name as numbers (0.10.0 after 0.9.0); anything else sorts below every release."""
    parts = name.split(".")
    return tuple(int(p) for p in parts) if all(re.fullmatch(r"[0-9]+", p) for p in parts) else ()   # ASCII digits only


def _usage_module():
    """gt-usage's gt_usage (the Claude plan's status-line readings), or None. Looked for in gt's hooks folder (where
    install puts it), then beside this release in a source tree."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
    cands = [os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks")]
    mod = os.path.join(root, "golden-thread-usage")
    try:
        cands += [os.path.join(mod, v, "scripts") for v in sorted(os.listdir(mod), key=_version_key, reverse=True)]
    except OSError:
        pass
    for d in cands:
        if os.path.isfile(os.path.join(d, "gt_usage.py")):
            try:
                import importlib.util
                spec = importlib.util.spec_from_file_location("gt_usage_for_accounts", os.path.join(d, "gt_usage.py"))
                m = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(m)
                return m
            except Exception:                               # noqa: BLE001 -- a broken module is "no reading"
                return None
    return None


def claude_row(now):
    """The Claude plan from gt-usage's newest reading: 5-hour and weekly percent, their resets, monthly spend."""
    m = _usage_module()
    if m is None:
        return {"reading": None, "remaining": "remaining: unknown (gt-usage is not installed)"}
    try:
        row = m.latest_row()
    except Exception:                                       # noqa: BLE001
        row = None
    if not isinstance(row, dict):
        return {"reading": None, "remaining": "remaining: unknown (no gt-usage reading yet: one is recorded a minute while "
                                             "a session runs)"}
    num = lambda v: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None  # noqa: E731
    r = {k: num(row.get(k)) for k in ("five_hour", "five_hour_resets", "seven_day", "seven_day_resets", "spend", "ts")}
    seven = r["seven_day"]
    return {"reading": r, "remaining": ("remaining: %.0f%% of the weekly allowance" % max(0.0, 100.0 - seven))
            if seven is not None else "remaining: unknown (the plan reported no weekly figure)"}


def _glance():
    try:
        d = json.loads(_read_private(os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "farm",
                                                  "usage-glance.json"), FILE_CAP * 16).decode("utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def openrouter_budget():
    """-> (budget_usd, month_usd) for provider openrouter from gt-farm's glance file, or (None, None)."""
    g = (_glance().get("providers") or {}).get("openrouter")
    if not isinstance(g, dict):
        return None, None
    num = lambda v: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None  # noqa: E731
    return num(g.get("budget_usd")), num(g.get("month_usd"))


def summarize(lines=None, now=None, caps=None):
    """-> {account: summary} for every account shown (SHOWN, plus any other account with lines or caps)."""
    now = time.time() if now is None else now
    lines = read_lines() if lines is None else lines
    caps = read_caps()[0] if caps is None else caps
    starts = _starts(now)
    out = {}
    for acct in ACCOUNTS:
        mine = [x for x in lines if x["account"] == acct]
        if acct not in SHOWN and not mine and acct not in caps:
            continue
        s = {"account": acct, "metered": acct in METERED}
        for w in WINDOWS:
            b = _zero()
            for x in mine:
                if x["t"] >= starts[w]:
                    _add(b, x)
            s[w] = b
        s["engines"] = sorted({x["engine"] for x in mine if x["t"] >= starts["month"]})
        s["estimated_calls"] = sum(1 for x in mine if x["estimated"] and x["t"] >= starts["month"])
        hits = [i for i, x in enumerate(mine) if x["limit_hit"]]       # by position: lines of one second keep their order
        s["last_limit_hit"] = None
        s["tokens_since_last_hit"] = None
        if hits:
            k, last = hits[-1], mine[hits[-1]]
            before = mine[:k + 1]                                           # the hit's own line counts (a 429 has 0 tokens)
            s["last_limit_hit"] = {"time": last["time"], "engine": last["engine"],
                                   "tokens_5h_before": _tokens(before, last["t"] - 5 * 3600, last["t"] + 1),
                                   "tokens_7d_before": _tokens(before, last["t"] - 7 * 86400, last["t"] + 1),
                                   "tokens_since_previous_hit": _tokens(mine[hits[-2] + 1:k + 1], 0, now + 1)
                                   if len(hits) > 1 else None}
            s["tokens_since_last_hit"] = _tokens(mine[k + 1:], 0, now + 1)
        s["caps"] = []
        for kind, cap in sorted((caps.get(acct) or {}).items()):
            metric, win = kind.split("-")
            used = s[win][metric]
            s["caps"].append({"kind": kind, "cap": cap, "used": used, "left": max(0.0, cap - used),
                              "percent": round(100.0 * used / cap, 1), "warn": used >= WARN_AT * cap})
        rem = []
        if acct == "claude":
            c = claude_row(now)
            s["plan"] = c["reading"]
            rem.append(c["remaining"])
        elif acct == "local":
            rem.append("remaining: no limit")
        elif acct == "chatgpt-plan":
            p = plan_usage_percent()
            s["plan"] = p
            rem.append(("remaining: %.0f%% of the plan" % max(0.0, 100.0 - p["used_percent"])) if p else CHATGPT_REMAINING)
        if acct == "openrouter":
            budget, spent = openrouter_budget()
            if budget:
                rem.append("remaining: $%.2f of the $%.2f monthly farm budget (farm_budgets; gt-farm's month spend $%.2f)"
                           % (max(0.0, budget - (spent or 0.0)), budget, spent or 0.0))
        for c in s["caps"]:
            rem.append("remaining: %s of the %s cap %s" % (_fmt(c["left"], c["kind"]), c["kind"], _fmt(c["cap"], c["kind"])))
        if not rem:
            rem.append(UNKNOWN_REMAINING)
        s["remaining"] = rem
        out[acct] = s
    return out


def _fmt(v, kind):
    return ("$%.2f" % v) if kind.startswith("usd") else "{:,}".format(int(round(v)))


def warnings(summary):
    """WARN lines: a cap at or above 80 % used. Only words: nothing is stopped or refused."""
    out = []
    for acct, s in summary.items():
        for c in s["caps"]:
            if c["warn"]:
                out.append("WARN %s: %s used %s of the %s cap you entered (%.0f%%); nothing is stopped"
                           % (acct, c["kind"], _fmt(c["used"], c["kind"]), _fmt(c["cap"], c["kind"]), c["percent"]))
    return out


def group_by_workflow(lines=None, workflow=None, run=None):
    """-> {workflow: {run: {"accounts": {account: totals}, "steps": {step: {account: totals}}}}} over the lines that carry
    a workflow label (filtered by name and run id when given). A line without a step id goes under step "-"."""
    lines = read_lines() if lines is None else lines
    out = {}
    for x in lines:
        wf = x.get("workflow")
        if not wf or (workflow and wf != workflow) or (run and x.get("run") != run):
            continue
        r = out.setdefault(wf, {}).setdefault(x.get("run") or "-", {"accounts": {}, "steps": {}})
        _add(r["accounts"].setdefault(x["account"], _zero()), x)
        _add(r["steps"].setdefault(x.get("step") or "-", {}).setdefault(x["account"], _zero()), x)
    return out


def run_usage(run_id, workflow=None, lines=None):
    """For the workflow view page: one run's usage by account and by step. -> {"run", "accounts": {account: totals},
    "steps": {step: {account: totals}}}; empty dicts when the ledger has no line for it. Never raises."""
    empty = {"run": run_id, "accounts": {}, "steps": {}}
    try:
        if not isinstance(run_id, str) or not LABEL.match(run_id):
            return empty
        g = group_by_workflow(lines, workflow, run_id)
        for wf in g.values():
            if run_id in wf:
                return dict(wf[run_id], run=run_id)
        return empty
    except Exception:                                       # noqa: BLE001
        return empty


# -- commands -----------------------------------------------------------------------------------------------------------

def say(msg, err=False):
    print(msg, file=sys.stderr if err else sys.stdout)


def _counts(b, metered):
    t = "%d call%s, %s tokens (%s in, %s out)" % (b["calls"], "" if b["calls"] == 1 else "s", "{:,}".format(b["tokens"]), "{:,}".format(b["input_tokens"]),
                                                 "{:,}".format(b["output_tokens"]))
    if metered:
        t += ", $%.4f" % b["usd"]
    if b["limit_hits"]:
        t += ", %d limit hit%s" % (b["limit_hits"], "" if b["limit_hits"] == 1 else "s")
    return t


def _ago(sec):
    sec = max(0, int(sec))
    return "%d min" % (sec // 60) if sec < 7200 else ("%.1f h" % (sec / 3600.0) if sec < 172800 else "%.1f days" % (sec / 86400.0))


def cmd_show(args):
    as_json = "--json" in args
    rest = [a for a in args if a != "--json"]
    if rest[:2] == ["--by", "workflow"]:
        rest = rest[2:]
        run = None
        if "--run" in rest:
            i = rest.index("--run")
            if i + 1 >= len(rest):
                return usage()
            run = rest[i + 1]
            del rest[i:i + 2]
        if len(rest) > 1 or (rest and not LABEL.match(rest[0])) or (run is not None and not LABEL.match(run)):
            return usage()
        g = group_by_workflow(workflow=rest[0] if rest else None, run=run)
        if as_json:
            say(json.dumps({"by": "workflow", "workflows": g}, sort_keys=True))
            return 0
        if not g:
            say("no ledger line carries a workflow label%s" % (" for that workflow or run" if rest or run else ""))
        for wf in sorted(g):
            say("== workflow %s" % wf)
            for rid in sorted(g[wf], reverse=True):
                r = g[wf][rid]
                say("   run %s" % rid)
                for acct in sorted(r["accounts"]):
                    say("      %-18s %s" % (acct, _counts(r["accounts"][acct], acct in METERED)))
                for sid in sorted(r["steps"]):
                    for acct in sorted(r["steps"][sid]):
                        say("         step %-24s %-18s %s" % (sid, acct, _counts(r["steps"][sid][acct], acct in METERED)))
        return 0
    if rest:
        return usage()
    now = time.time()
    lines = read_lines()
    caps, cap_problem = read_caps()
    amap, map_problem = read_map()
    summ = summarize(lines, now, caps)
    warn = warnings(summ)
    problems = [p for p in (cap_problem, map_problem, ledger_problem()) if p]
    if as_json:
        say(json.dumps({"accounts": summ, "warnings": warn, "problems": problems,
                        "ledger_since": lines[0]["time"] if lines else None}, sort_keys=True))
        return 0
    say("Usage by account (UTC; today from 00:00, month from the 1st, week and 5 h rolling)%s"
        % ("; the ledger starts %s" % lines[0]["time"] if lines else "; the ledger is empty"))
    for acct, s in summ.items():
        say("")
        say("== %s" % acct)
        if acct == "claude" and s.get("plan"):
            p = s["plan"]
            for label, k, rk in (("5-hour", "five_hour", "five_hour_resets"), ("weekly", "seven_day", "seven_day_resets")):
                if p.get(k) is not None:
                    say("   %-8s %.0f%% used%s" % (label, p[k], (", resets in %s" % _ago(p[rk] - now))
                                                  if p.get(rk) and p[rk] > now else ""))
            if p.get("spend") is not None:
                say("   monthly spend %.0f%% used" % p["spend"])
            if p.get("ts"):
                say("   measured %s ago (gt-usage)" % _ago(now - p["ts"]))
        for label, w in (("today", "day"), ("this week", "week"), ("this month", "month")):
            if s[w]["calls"] or acct not in ("claude", "local"):
                say("   %-10s %s" % (label, _counts(s[w], s["metered"])))
        if s["engines"]:
            say("   engines    %s" % ", ".join(s["engines"]))
        if s["estimated_calls"]:
            say("   estimated  %d call(s) this month had no usage figure: tokens estimated from lengths" % s["estimated_calls"])
        h = s["last_limit_hit"]
        if h:
            say("   last limit hit %s (%s ago, %s): %s tokens in the 5 h before, %s in the 7 days before%s"
                % (h["time"], _ago(now - _epoch(h["time"])), h["engine"], "{:,}".format(h["tokens_5h_before"]),
                   "{:,}".format(h["tokens_7d_before"]),
                   ", %s since the hit before" % "{:,}".format(h["tokens_since_previous_hit"])
                   if h["tokens_since_previous_hit"] is not None else ""))
            say("   since that hit %s tokens" % "{:,}".format(s["tokens_since_last_hit"]))
        elif acct not in ("claude", "local"):
            say("   no limit hit recorded")
        for r in s["remaining"]:
            say("   " + r)
    unassigned = summ.get("google-unassigned")
    if unassigned:
        say("")
        say("Google rows not yet assigned to google-ai-pro or google-payg: %s. Assign by key source name, e.g. "
            "gt_accounts.py map --key keychain:SERVICE/ACCOUNT google-ai-pro" % (", ".join(unassigned["engines"]) or "none this month"))
    for p in problems:
        say("note: " + p)
    if warn:
        say("")
    for w in warn:
        say(w)
    return 0


def cmd_set_cap(args):
    if len(args) != 3:
        return usage()
    acct, kind, val = args
    if acct not in ACCOUNTS or acct in ("claude", "local"):
        say("refused: ACCOUNT is one of %s" % ", ".join(a for a in ACCOUNTS if a not in ("claude", "local")), err=True)
        return 2
    if kind not in CAP_KINDS:
        say("refused: KIND is one of %s" % ", ".join(CAP_KINDS), err=True)
        return 2
    if val != "none":
        try:
            v = float(val)
        except ValueError:
            v = float("nan")
        if not math.isfinite(v) or v <= 0 or v >= 1e15:
            say("refused: VALUE is a positive number, or none to remove the cap", err=True)
            return 2
    try:
        d = _usage_dir()
        caps, problem = read_caps()
        if problem:
            say("note: " + problem)
        if val == "none":
            (caps.get(acct) or {}).pop(kind, None)
        else:
            caps.setdefault(acct, {})[kind] = v
        _write_private(os.path.join(d, CAPS_NAME), {"v": 1, "caps": {a: k for a, k in caps.items() if k}})
    except OSError as e:
        say("failed: the caps file could not be written (%s)" % type(e).__name__, err=True)
        return 1
    say("cap %s %s: %s (a cap only warns at 80 %%; it never stops a job)"
        % (acct, kind, "removed" if val == "none" else _fmt(v, kind)))
    return 0


def cmd_map(args):
    amap, problem = read_map()
    if not args:
        if problem:
            say("note: " + problem)
        for part, label in (("rows", "row"), ("keys", "key source")):
            for k in sorted(amap[part]):
                say("%-10s %-48s %s" % (label, k, amap[part][k]))
        if not amap["rows"] and not amap["keys"]:
            say("no map entries: Google farm rows count as google-unassigned until a row or key source is mapped")
        return 0
    if len(args) != 3 or args[0] not in ("--row", "--key"):
        return usage()
    part, rx = ("rows", NAME) if args[0] == "--row" else ("keys", KEY_SOURCE)
    key, acct = args[1], args[2]
    if not rx.match(key):
        say("refused: %s is not a %s name" % ("that" if len(key) > 80 else repr(key), "row" if part == "rows" else
                                             "key source (keychain:SERVICE/ACCOUNT or a key-file path)"), err=True)
        return 2
    if acct != "none" and acct not in ACCOUNTS:
        say("refused: ACCOUNT is one of %s, or none" % ", ".join(ACCOUNTS), err=True)
        return 2
    try:
        d = _usage_dir()
        if acct == "none":
            amap[part].pop(key, None)
        else:
            amap[part][key] = acct
        _write_private(os.path.join(d, MAP_NAME), {"v": 1, "rows": amap["rows"], "keys": amap["keys"]})
    except OSError as e:
        say("failed: the map file could not be written (%s)" % type(e).__name__, err=True)
        return 1
    say("map %s %s -> %s (new farm lines use it; lines already written keep their account)" % (
        "row" if part == "rows" else "key source", key, acct))
    return 0


def _chatgpt_module():
    import importlib.util
    for d in (HERE, os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "hooks")):
        p = os.path.join(d, "gt_chatgpt_login.py")
        if os.path.isfile(p):
            spec = importlib.util.spec_from_file_location("gt_chatgpt_login_for_accounts", p)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            return m
    return None


def cmd_probe(args):
    if len(args) != 1 or args[0] not in ACCOUNTS:
        return usage()
    acct = args[0]
    if acct != "chatgpt-plan":
        say({"claude": "probe claude: skipped: the claude row is read from gt-usage's status-line readings",
             "local": "probe local: nothing to probe: a local engine has no limit",
             "openrouter": "probe openrouter: skipped: no probe is built; the row reads gt-farm's month spend and budget"}
            .get(acct, "probe %s: skipped: the Gemini API has no remaining-quota call and every request spends quota; "
                       "usage and 429s are recorded from farm sends" % acct))
        return 0
    try:
        CG = _chatgpt_module()
        if CG is None:
            say("probe chatgpt-plan: failed: gt_chatgpt_login.py was not found", err=True)
            return 1
        p = CG.probe()
    except Exception as e:                                  # noqa: BLE001 -- fixed words only: never an exception's text
        say("probe chatgpt-plan: failed (%s)" % type(e).__name__, err=True)
        return 1
    if p.get("model") is not None:                          # a request was made: it is a call on the plan
        est = p.get("input_tokens") is None
        append(line_for("chatgpt-plan", "chatgpt-plan", p.get("model"), p.get("input_tokens") if not est else PROBE_IN,
                        p.get("output_tokens") if not est else (1 if p.get("ok") else 0), p.get("status"),
                        p.get("code") in LIMIT_CODES, "probe", estimated=est))
    if p.get("ok"):
        say("probe chatgpt-plan: ok (%s answered through the plan)" % (_name(p.get("model")) if _name(p.get("model")) != "other" else "a model"))
        return 0
    why = p.get("why")
    say("probe chatgpt-plan: failed: %s" % (why if isinstance(why, str) and re.match(r"\A[\x20-\x7e]{1,300}\Z", why) else "see gt_chatgpt_login.py status"),
        err=True)
    return 1


def usage():
    say("usage: gt_accounts.py show [--json] | show --by workflow [NAME] [--run ID] [--json] | set-cap ACCOUNT KIND VALUE "
        "| map [--row NAME | --key SOURCE] [ACCOUNT|none] | probe ACCOUNT", err=True)
    return 2


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    if not a or a[0] in ("-h", "--help", "help"):
        say(__doc__)
        return 0 if a else 2
    cmd = {"show": cmd_show, "set-cap": cmd_set_cap, "map": cmd_map, "probe": cmd_probe}.get(a[0])
    if cmd is None:
        return usage()
    try:
        return cmd(a[1:])
    except Exception as e:                                  # noqa: BLE001 -- fixed words: no exception text is printed
        say("failed: internal error (%s)" % type(e).__name__, err=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
