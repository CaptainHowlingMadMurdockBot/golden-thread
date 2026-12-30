#!/usr/bin/env python3
"""gt_validate_step.py -- reusable validation steps, each a pass or a fail with evidence.

    gt_validate_step.py test --sandbox DIR --cmd "..." [--require-tests N] [--timeout S]
    gt_validate_step.py diff-scope --patch FILE --patch-sha SHA --allow GLOB ... --max-files N --max-lines N
                                   [--allow-delete] [--allow-binary]
    gt_validate_step.py schema --json FILE --schema FILE
    gt_validate_step.py pattern --file FILE [--forbid REGEX ...] [--require REGEX ...]
    gt_validate_step.py cost --spent X --budget Y
    gt_validate_step.py secrets --path P
    gt_validate_step.py approval --file FILE --bind SHA

Prints ONE JSON object {"kind", "verdict": "pass"|"fail", "reasons", "evidence", "seconds"}; exit 0 pass, 1 fail,
2 usage. An unavailable, timed-out, oversized, malformed or inconclusive check is a FAIL with its reason, never a
pass. Input is untrusted: size caps everywhere, no link is followed, no code runs except test's --cmd, regular
expressions (caller patterns and a schema's `pattern`) run in a child process with a time limit (a catastrophic
pattern fails the check instead of hanging it), and secrets reports a file and line only, never the text.

A glob in diff-scope is fnmatch's: `*` also matches `/`. Paths are taken -p1 (a/ and b/ stripped). diff-scope checks
the patch file against --patch-sha (the sha256 its writer printed: gt_sandbox_copy.py compare's patch_sha) before it
reads a line, and a non-blank line it cannot place (outside every file header and hunk) fails the check. Standard library
only; Python 3.9 or later; macOS, Linux and Windows (test's process-group kill: see gt_sandbox_copy.py).
"""
import argparse
import errno
import fnmatch
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time

LIMIT = 2 * 1024 * 1024                 # one JSON, schema, pattern or approval file
PATCH_LIMIT = 8 * 1024 * 1024
FILE_LIMIT = 20 * 1024 * 1024           # secrets: one file
TOTAL_LIMIT = 256 * 1024 * 1024         # secrets: every file
MAX_FILES = 50000
MAX_HITS = 200
OUTPUT_LIMIT = 200 * 1024
TIMEOUT = 600
MAX_TIMEOUT = 24 * 3600
REGEX_TIMEOUT = 5.0
MAX_PATTERN = 512
MAX_PATTERNS = 64
SUMMARY_LINE_MAX = 400
IS_WINDOWS = os.name == "nt"
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
O_BINARY = getattr(os, "O_BINARY", 0)
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class Invalid(ValueError):
    """Input that cannot be checked; the message is safe to print (no input text)."""


# ---------------------------------------------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------------------------------------------

def read_bytes(path, cap=None):
    """-> bytes of a regular file, never through a final link (O_NOFOLLOW; lstat + inode check where there is none)."""
    cap = LIMIT if cap is None else cap
    if not isinstance(path, str) or not path:
        raise Invalid("input unavailable")
    try:
        st0 = os.lstat(path)
    except OSError:
        raise Invalid("input unavailable")
    if not stat.S_ISREG(st0.st_mode):
        raise Invalid("input is not a regular file")
    try:
        fd = os.open(path, os.O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_BINARY)
    except OSError:
        raise Invalid("input unavailable")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) != (st0.st_dev, st0.st_ino):
            raise Invalid("input changed while it was opened")
        if st.st_size > cap:
            raise Invalid("input exceeds size limit")
        chunks, n = [], 0
        while True:
            b = os.read(fd, 1 << 20)
            if not b:
                break
            n += len(b)
            if n > cap:
                raise Invalid("input exceeds size limit")
            chunks.append(b)
        return b"".join(chunks)
    finally:
        os.close(fd)


def read_text(path, cap=None):
    try:
        return read_bytes(path, cap).decode("utf-8")
    except UnicodeDecodeError:
        raise Invalid("input is not UTF-8 text")


def load_json(path):
    def reject(_value):
        raise Invalid("non-finite JSON number")
    try:
        return json.loads(read_text(path), parse_constant=reject)
    except RecursionError:
        raise Invalid("JSON nested too deeply")
    except json.JSONDecodeError:
        raise Invalid("input is not valid JSON")


# ---------------------------------------------------------------------------------------------------------------
# regular expressions in a child with a time limit
# ---------------------------------------------------------------------------------------------------------------

_REGEX_CHILD = r'''
import json, re, sys
job = json.loads(sys.stdin.read())
res = []
for p, t in job["pairs"]:
    try:
        rx = re.compile(job["patterns"][p])
    except (re.error, RecursionError, OverflowError):
        print(json.dumps({"error": p})); sys.exit(0)
    res.append(rx.search(job["texts"][t]) is not None)
print(json.dumps({"matches": res}))
'''


def regex_search_many(patterns, texts, pairs, timeout=REGEX_TIMEOUT):
    """-> [bool] for each (pattern index, text index) pair. Raises Invalid for a bad, overlong or slow pattern."""
    if len(patterns) > MAX_PATTERNS:
        raise Invalid("too many patterns")
    for p in patterns:
        if not isinstance(p, str) or len(p) > MAX_PATTERN:
            raise Invalid("a pattern is not text or is over %d characters" % MAX_PATTERN)
    if not pairs:
        return []
    job = json.dumps({"patterns": patterns, "texts": texts, "pairs": pairs})
    try:
        p = subprocess.run([sys.executable, "-I", "-S", "-c", _REGEX_CHILD], input=job, capture_output=True,
                           text=True, encoding="utf-8", timeout=timeout, env=_child_env())
    except subprocess.TimeoutExpired:
        raise Invalid("a pattern took longer than %g seconds (catastrophic backtracking?)" % timeout)
    except OSError:
        raise Invalid("the pattern check could not start")
    try:
        out = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise Invalid("the pattern check failed")
    if "error" in out:
        raise Invalid("pattern %d is not a valid regular expression" % (out["error"] + 1))
    m = out.get("matches")
    if not (isinstance(m, list) and len(m) == len(pairs) and all(isinstance(x, bool) for x in m)):
        raise Invalid("the pattern check failed")
    return m


def _child_env():
    env = {"PATH": os.environ.get("PATH") or os.defpath}
    if IS_WINDOWS:
        for k in ("SYSTEMROOT", "WINDIR"):
            if os.environ.get(k):
                env[k] = os.environ[k]
    return env


# ---------------------------------------------------------------------------------------------------------------
# test
# ---------------------------------------------------------------------------------------------------------------

class _Tail(object):
    def __init__(self, stream):
        self.buf, self.total = bytearray(), 0
        self.t = threading.Thread(target=self._pump, args=(stream,), daemon=True)
        self.t.start()

    def _pump(self, stream):
        try:
            while True:
                b = stream.read(65536)
                if not b:
                    break
                self.total += len(b)
                self.buf += b
                if len(self.buf) > OUTPUT_LIMIT:
                    del self.buf[:len(self.buf) - OUTPUT_LIMIT]
        except (OSError, ValueError):
            pass


def _kill_tree(proc):
    if IS_WINDOWS:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
        if proc.poll() is None:
            proc.kill()
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def count_tests(text):
    """-> tests that RAN (skipped not counted) from the FIRST unittest or pytest summary, or None. Only short lines are
    read (no regex sees a long line). Every summary is read: when two disagree (a fake one printed before or after
    the real one) the count is not established (None), so neither a leading nor a trailing fake can raise it."""
    lines = [ln.rstrip("\r") for ln in text.splitlines() if len(ln) <= SUMMARY_LINE_MAX]
    counts = []
    for i, ln in enumerate(lines):
        m = re.match(r"Ran (\d+) tests? in [0-9.]+s$", ln)
        if m:
            count = int(m.group(1))
            for nxt in lines[i + 1:i + 4]:            # unittest: a blank line, then OK / FAILED (...)
                m2 = re.match(r"(?:OK|FAILED) \((.*)\)$", nxt)
                if m2:
                    sk = re.search(r"skipped=(\d+)", m2.group(1))
                    if sk:
                        count = max(0, count - int(sk.group(1)))
                    break
            counts.append(count)
            continue
        m = re.match(r"=+ (.+) in [0-9.]+s(?: \([0-9:.]+\))? =+$", ln)
        if m:
            nums = dict((k, int(v)) for v, k in re.findall(
                r"(\d+) (passed|failed|errors?|xfailed|xpassed|skipped|deselected|warnings?)", m.group(1)))
            counts.append(sum(nums.get(k, 0) for k in ("passed", "failed", "error", "errors", "xfailed", "xpassed")))
    if not counts or any(c != counts[0] for c in counts[1:]):
        return None
    return counts[0]


def split_command(cmd):
    """-> the argument list of --cmd. POSIX: shell-style words. Windows: shlex's non-POSIX mode keeps the quotes
    around a word ('"C:\\Program Files\\python.exe"'), and a quoted program name handed to CreateProcess as a list item
    cannot start, so one matching pair of surrounding double quotes is removed from each word."""
    try:
        args = shlex.split(cmd, posix=not IS_WINDOWS)
    except ValueError:
        raise Invalid("the command could not be split into words")
    if IS_WINDOWS:
        args = [a[1:-1] if len(a) >= 2 and a[0] == a[-1] == '"' else a for a in args]
    if not args or any("\x00" in a for a in args):
        raise Invalid("empty command")
    return args


WINDOWS_ENV_KEYS = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "PATHEXT", "COMSPEC")    # needed to start; none is a secret


def minimal_env(home):
    """The whole environment of test's command: PATH, HOME, TMPDIR, LANG; on Windows also WINDOWS_ENV_KEYS (Python
    and cmd.exe cannot start without SYSTEMROOT, a bare program name is not found without PATHEXT) and TEMP, TMP,
    USERPROFILE pointed at the throwaway home. Nothing else is inherited, so no credential travels."""
    env = {"PATH": os.environ.get("PATH") or os.defpath, "HOME": home, "TMPDIR": home, "LANG": "C.UTF-8"}
    if IS_WINDOWS:
        for k in WINDOWS_ENV_KEYS:
            if os.environ.get(k):
                env[k] = os.environ[k]
        env.update({"TEMP": home, "TMP": home, "USERPROFILE": home})
    return env


def check_test(sandbox, cmd, require_tests=None, timeout=TIMEOUT):
    if not isinstance(sandbox, str) or os.path.islink(sandbox) or not os.path.isdir(sandbox):
        raise Invalid("sandbox unavailable")
    if require_tests is not None and require_tests < 0:
        raise Invalid("test count must be non-negative")
    if not (isinstance(timeout, (int, float)) and math.isfinite(timeout) and 0 < timeout <= MAX_TIMEOUT):
        raise Invalid("timeout out of range")
    args = split_command(cmd)
    home = tempfile.mkdtemp(prefix="gt-validate-home-")
    try:
        env = minimal_env(home)
        kw = {"cwd": sandbox, "env": env, "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
              "stderr": subprocess.STDOUT}
        if IS_WINDOWS:
            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
        try:
            proc = subprocess.Popen(args, **kw)
        except OSError:
            return ["test command could not start"], {"exit": 127}
        tail = _Tail(proc.stdout)
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        _kill_tree(proc)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
        tail.t.join(10)
        try:
            proc.stdout.close()
        except OSError:
            pass
    finally:
        shutil.rmtree(home, ignore_errors=True)
    if timed_out:
        return ["test command timed out"], {"timed_out": True, "exit": 124}
    text = bytes(tail.buf).decode("utf-8", errors="replace")
    count = count_tests(text)
    reasons = []
    if proc.returncode != 0:
        reasons.append("test command failed")
    if require_tests is not None and (count is None or count < require_tests):
        reasons.append("required test count not established")
    return reasons, {"exit": proc.returncode, "tests": count, "output_bytes": tail.total,
                     "truncated": tail.total > OUTPUT_LIMIT}


# ---------------------------------------------------------------------------------------------------------------
# diff-scope
# ---------------------------------------------------------------------------------------------------------------

HUNK_RE = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def safe_path(name):
    if not isinstance(name, str) or not name or "\\" in name or '"' in name or name.startswith("/") \
            or CONTROL_RE.search(name) \
            or re.match(r"[A-Za-z]:", name):
        return False
    parts = name.split("/")
    return all(p not in ("", ".", "..") for p in parts) and not any(p.lower() == ".git" for p in parts)


def _strip(name, prefixed):
    name = name.split("\t", 1)[0]
    if name == "/dev/null":
        return None
    if name.startswith('"'):
        raise Invalid("quoted patch path names are not supported")
    if prefixed and name[:2] in ("a/", "b/"):
        name = name[2:]
    if not safe_path(name):
        raise Invalid("unsafe patch path")
    return name


def _binary_names(both):
    """'a/X and b/Y' (either side may be /dev/null; X may hold spaces) -> (old, new). Every split at ' and ' is tried;
    exactly one must give two safe paths that name the same file (or a /dev/null side), else the line is refused."""
    found = []
    pos = both.find(" and ")
    while pos != -1:
        left, right = both[:pos], both[pos + 5:]
        if (left == "/dev/null" or left.startswith("a/")) and (right == "/dev/null" or right.startswith("b/")):
            try:
                o, n = _strip(left, True), _strip(right, True)
            except Invalid:
                o = n = None
                left = None
            if left is not None and (o or n) and (o is None or n is None or o == n):
                found.append((o, n))
        pos = both.find(" and ", pos + 1)
    if len(found) != 1:
        raise Invalid("a Binary files line names no file unambiguously")
    return found[0]


def parse_patch(text):
    """-> [{"old", "new", "added", "deleted", "binary", "rename", "mode", "lines"}] for each file. Hunk bodies are
    consumed by the counts in their @@ header, so a removed line that reads "-- x" or an added "++ b/y" is content,
    never a header. Lines outside any file or hunk are ignored (as patch(1) does) and counted."""
    files, cur, ignored = [], None, 0
    old_left = new_left = 0
    pending_old = None
    in_binary = False
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for raw in lines:
        line = raw[:-1] if raw.endswith("\r") else raw
        if old_left > 0 or new_left > 0:
            tag = line[:1]
            if tag == " " or line == "":
                old_left, new_left = old_left - 1, new_left - 1
            elif tag == "-":
                old_left -= 1
                cur["lines"] += 1
            elif tag == "+":
                new_left -= 1
                cur["lines"] += 1
            elif tag == "\\":
                continue
            else:
                raise Invalid("malformed patch: a hunk ends early")
            if old_left < 0 or new_left < 0:
                raise Invalid("malformed patch: a hunk is longer than its header says")
            continue
        if line.startswith("\\"):
            continue
        if line.startswith("diff --git "):
            in_binary = False
            m = re.fullmatch(r"diff --git (\S+) (\S+)", line)
            if not m:
                raise Invalid("unsupported diff --git line (spaces or quotes in a path)")
            cur = {"old": _strip(m.group(1), True), "new": _strip(m.group(2), True), "added": False,
                   "deleted": False, "binary": False, "rename": False, "mode": False, "lines": 0, "git": True}
            files.append(cur)
            continue
        if in_binary:
            continue
        if cur is not None and cur.get("git") and pending_old is None:
            if line.startswith(("old mode ", "new mode ")):
                cur["mode"] = True
                continue
            if line.startswith(("index ", "similarity index ", "dissimilarity index ")):
                continue
            if line.startswith("deleted file mode"):
                cur["deleted"] = True
                continue
            if line.startswith("new file mode"):
                cur["added"] = True
                continue
            for key, field in (("rename from ", "old"), ("rename to ", "new"), ("copy from ", "old"),
                               ("copy to ", "new")):
                if line.startswith(key):
                    cur[field] = _strip(line[len(key):], False)
                    cur["rename"] = True
                    break
            else:
                key = None
            if key:
                continue
            if line == "GIT binary patch":
                cur["binary"] = True
                in_binary = True
                continue
        m = re.fullmatch(r"Binary files (.+) differ", line)
        if m:
            o, n = _binary_names(m.group(1))
            if cur is None or not cur.get("git"):
                cur = {"old": o, "new": n, "added": o is None, "deleted": n is None, "binary": True, "rename": False,
                       "mode": False, "lines": 0, "git": False}
                files.append(cur)
            else:
                cur["binary"] = True
            continue
        if line.startswith("--- "):
            pending_old = line[4:]
            continue
        if line.startswith("+++ "):
            if pending_old is None:
                raise Invalid("malformed patch: +++ without ---")
            o, n = _strip(pending_old, True), _strip(line[4:], True)
            pending_old = None
            if o is None and n is None:
                raise Invalid("malformed patch: both sides are /dev/null")
            if cur is not None and cur.get("git") and not cur.get("headers"):
                cur["old"], cur["new"], cur["headers"] = o, n, True
            else:
                cur = {"old": o, "new": n, "added": False, "deleted": False, "binary": False, "rename": False,
                       "mode": False, "lines": 0, "git": False, "headers": True}
                files.append(cur)
            cur["added"] = cur["added"] or o is None
            cur["deleted"] = cur["deleted"] or n is None
            continue
        if pending_old is not None:
            raise Invalid("malformed patch: --- without +++")
        if cur is not None and cur.get("headers") and line[:1] in ("+", "-", " ") and line.strip():
            raise Invalid("malformed patch: a change line outside any hunk (the hunk header undercounts)")
        m = HUNK_RE.match(line)
        if m:
            if cur is None or not cur.get("headers"):
                raise Invalid("malformed patch: a hunk before any file header")
            old_left = int(m.group(2)) if m.group(2) is not None else 1
            new_left = int(m.group(4)) if m.group(4) is not None else 1
            continue
        if line.strip():
            ignored += 1
    if old_left > 0 or new_left > 0 or pending_old is not None:
        raise Invalid("malformed patch: it ends inside a hunk or a header")
    return files, ignored


def check_diff(patch, allow, max_files, max_lines, allow_delete=False, allow_binary=False, patch_sha=None):
    """patch_sha: the sha256 the patch's writer printed; given, the file must hash to it (it is checked on the bytes
    read, so a rewrite between the writer and this read fails)."""
    if max_files < 0 or max_lines < 0 or not allow or any(not isinstance(g, str) or not g for g in allow):
        raise Invalid("invalid scope limits")
    raw = read_bytes(patch, PATCH_LIMIT)
    if patch_sha is not None:
        if not (isinstance(patch_sha, str) and re.fullmatch(r"[0-9a-f]{64}", patch_sha)):
            raise Invalid("--patch-sha must be 64 lower-case hex digits")
        if hashlib.sha256(raw).hexdigest() != patch_sha:
            return ["the patch file is not the one its writer made (patch_sha differs)"], {"patch_sha_ok": False}
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Invalid("input is not UTF-8 text")
    files, ignored = parse_patch(text)
    if text.strip() and not files:
        raise Invalid("malformed or unsupported patch: no file in it")
    paths, deletions, binary, renames, modes, lines = set(), set(), set(), [], set(), 0
    for f in files:
        for name in (f["old"], f["new"]):
            if name:
                paths.add(name)
        if f["deleted"] and f["old"]:
            deletions.add(f["old"])
        if f["binary"]:
            binary.update(n for n in (f["old"], f["new"]) if n)
        if f["rename"] and f["old"] and f["new"]:
            renames.append([f["old"], f["new"]])
        if f["mode"]:
            modes.update(n for n in (f["new"], f["old"]) if n)
        lines += f["lines"]
    reasons = []
    if ignored:
        reasons.append("the patch holds lines outside every file and hunk (they cannot be judged)")
    outside = sorted(p for p in paths if not any(fnmatch.fnmatchcase(p, g) for g in allow))
    if outside:
        reasons.append("patch touches disallowed paths")
    if len(paths) > max_files or lines > max_lines:
        reasons.append("patch exceeds scope limits")
    if deletions and not allow_delete:
        reasons.append("whole-file deletion forbidden")
    if binary and not allow_binary:
        reasons.append("binary change forbidden (it cannot be reviewed or line-counted)")
    return reasons, {"files": sorted(paths), "outside": outside, "lines": lines, "deletions": sorted(deletions),
                     "binary": sorted(binary), "renames": renames, "mode_changes": sorted(modes),
                     "ignored_lines": ignored}


# ---------------------------------------------------------------------------------------------------------------
# schema
# ---------------------------------------------------------------------------------------------------------------

SCHEMA_KEYS = {"type", "required", "properties", "items", "enum", "minimum", "maximum", "minLength", "maxLength",
               "pattern"}
TYPES = {"object": dict, "array": list, "string": str, "number": (int, float), "integer": int, "boolean": bool,
         "null": type(None)}


def schema_problems(schema, depth=0, patterns=None):
    """Check the WHOLE schema before any value is read (a malformed branch fails even when no value reaches it);
    -> the list of patterns, in order."""
    patterns = [] if patterns is None else patterns
    if depth > 64 or not isinstance(schema, dict):
        raise Invalid("invalid or excessively nested schema")
    if set(schema) - SCHEMA_KEYS:
        raise Invalid("unsupported schema keyword")
    t = schema.get("type")
    if t is not None and (not isinstance(t, str) or t not in TYPES):
        raise Invalid("unsupported schema type")
    if "enum" in schema and not isinstance(schema["enum"], list):
        raise Invalid("invalid enum")
    if "required" in schema and not (isinstance(schema["required"], list)
                                     and all(isinstance(x, str) for x in schema["required"])):
        raise Invalid("invalid required list")
    if "properties" in schema:
        if not isinstance(schema["properties"], dict):
            raise Invalid("invalid properties")
        for sub in schema["properties"].values():
            schema_problems(sub, depth + 1, patterns)
    if "items" in schema:
        schema_problems(schema["items"], depth + 1, patterns)
    for k in ("minimum", "maximum"):
        if k in schema and (isinstance(schema[k], bool) or not isinstance(schema[k], (int, float))
                            or not math.isfinite(schema[k])):
            raise Invalid("invalid numeric bound")
    for k in ("minLength", "maxLength"):
        if k in schema and (isinstance(schema[k], bool) or not isinstance(schema[k], int) or schema[k] < 0):
            raise Invalid("invalid length bound")
    if "pattern" in schema:
        if not isinstance(schema["pattern"], str):
            raise Invalid("invalid pattern")
        patterns.append(schema["pattern"])
    return patterns


def validate_schema(value, schema, where="$", depth=0, matches=None):
    """-> [error]. `matches` is a callable (pattern, text) -> bool (the timed child); pattern checks are queued
    through it so all of them run in one child."""
    if depth > 64:
        raise Invalid("value nested too deeply")
    typ = schema.get("type")
    if typ is not None and (not isinstance(value, TYPES[typ]) or (typ in ("number", "integer") and isinstance(value, bool))):
        return [where + ": type mismatch"]
    errors = []
    if "enum" in schema and not any(type(value) is type(x) and value == x for x in schema["enum"]):
        errors.append(where + ": not in enum")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append("%s: missing required property %s" % (where, json.dumps(key)[:80]))
        for key, sub in schema.get("properties", {}).items():
            if key in value:
                errors.extend(validate_schema(value[key], sub, where + "." + key[:80], depth + 1, matches))
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            errors.extend(validate_schema(item, schema["items"], "%s[%d]" % (where, i), depth + 1, matches))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(where + ": minimum")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(where + ": maximum")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(where + ": minLength")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(where + ": maxLength")
        if "pattern" in schema:
            matches.append((schema["pattern"], value, where))
    return errors


def check_schema(json_path, schema_path):
    value, schema = load_json(json_path), load_json(schema_path)
    schema_problems(schema)
    queued = []
    errors = validate_schema(value, schema, matches=queued)
    if queued:
        pats = sorted(set(q[0] for q in queued))
        texts = [q[1] for q in queued]
        got = regex_search_many(pats, texts, [[pats.index(q[0]), i] for i, q in enumerate(queued)])
        errors += [q[2] + ": pattern" for q, ok in zip(queued, got) if not ok]
    return errors, {"errors": len(errors)}


# ---------------------------------------------------------------------------------------------------------------
# pattern, cost, approval
# ---------------------------------------------------------------------------------------------------------------

def check_pattern(path, forbid, require):
    text = read_text(path)
    pats = list(forbid) + list(require)
    got = regex_search_many(pats, [text], [[i, 0] for i in range(len(pats))])
    reasons = []
    hit = [i + 1 for i in range(len(forbid)) if got[i]]
    missing = [i + 1 for i in range(len(require)) if not got[len(forbid) + i]]
    if hit:
        reasons.append("forbidden pattern matched")
    if missing:
        reasons.append("required pattern missing")
    return reasons, {"forbidden_checked": len(forbid), "required_checked": len(require),
                     "forbidden_hit": hit, "required_missing": missing}


def check_cost(spent, budget):
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x >= 0
               for x in (spent, budget)):
        return ["cost values must be finite and non-negative"], {}
    return ([] if spent <= budget else ["budget exceeded"]), {"spent": spent, "budget": budget}


def check_approval(path, bind):
    """The approval file must say approved, by whom, and FOR the one candidate (--bind, required): an unbound approval
    (one that fits any candidate) is never accepted. The file is self-asserted; it records a decision, it proves none."""
    if not (isinstance(bind, str) and bind.strip()):
        raise Invalid("--bind is required: the candidate the approval is for")
    value = load_json(path)
    ok = isinstance(value, dict) and value.get("approved") is True and isinstance(value.get("by"), str) \
        and bool(value["by"].strip()) and len(value["by"]) <= 200
    reasons = [] if ok else ["approval missing or invalid"]
    if ok and value.get("for") != bind:
        reasons.append("approval is for another candidate")
    return reasons, {"approved": ok and not reasons, "bound": True}


# ---------------------------------------------------------------------------------------------------------------
# secrets
# ---------------------------------------------------------------------------------------------------------------

SECRET_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:password|passwd|pwd)\s*[:=]\s*\S+"
    r"|\b(?:token|secret|api[_-]?key|access[_-]?key|credential|auth)\w{0,20}\s*[:=]\s*['\"]?[A-Za-z0-9_+/=.-]{24,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\bgh[pousr]_[A-Za-z0-9]{36,}"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}"
    r"|\bsk-[A-Za-z0-9_-]{20,}"
    r"|\bBearer\s+[A-Za-z0-9._~+/=-]{20,}"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    re.IGNORECASE)


def check_secrets(path):
    if not isinstance(path, str) or os.path.islink(path) or not os.path.exists(path):
        raise Invalid("input unavailable or a link")
    files, skipped_links, skipped_special = [], 0, 0
    if os.path.isfile(path):
        files.append((path, os.path.basename(path)))
    elif os.path.isdir(path):
        for current, dirs, names in os.walk(path, followlinks=False):
            for d in list(dirs):
                if d.lower() == ".git" or os.path.islink(os.path.join(current, d)):
                    skipped_links += os.path.islink(os.path.join(current, d))
                    dirs.remove(d)
            for name in names:
                p = os.path.join(current, name)
                if os.path.islink(p):
                    skipped_links += 1
                    continue
                files.append((p, os.path.relpath(p, path).replace(os.sep, "/")))
                if len(files) > MAX_FILES:
                    raise Invalid("too many files")
    else:
        raise Invalid("input unavailable")
    hits, total, binary, more = [], 0, 0, 0
    for full, name in files:
        try:
            data = read_bytes(full, FILE_LIMIT)
        except Invalid as e:
            if "regular" in str(e) or "changed" in str(e):
                skipped_special += 1
                continue
            raise
        total += len(data)
        if total > TOTAL_LIMIT:
            raise Invalid("input exceeds size limit")
        texts = [data.decode("utf-8", errors="replace")]     # a latin-1 file is still scanned
        if b"\x00" in data[:8192]:
            binary += 1                                     # scanned anyway: a NUL hides nothing; UTF-16 text too
            texts.append(data.replace(b"\x00", b"").decode("utf-8", errors="replace"))
        seen = set()
        for text in texts:
            for number, line in enumerate(text.splitlines(), 1):
                if number not in seen and SECRET_RE.search(line):
                    seen.add(number)
                    if len(hits) < MAX_HITS:
                        hits.append({"file": name, "line": number})
                    else:
                        more += 1
    ev = {"matches": hits, "files_scanned": len(files) - skipped_special, "binary_scanned": binary,
          "skipped_links": skipped_links, "skipped_special": skipped_special}
    if more:
        ev["more_matches"] = more
    return (["possible credentials found"] if hits else []), ev


# ---------------------------------------------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _Usage(message)


class _Usage(Exception):
    pass


def parser():
    p = _Parser(prog="gt_validate_step.py")
    sub = p.add_subparsers(dest="kind", required=True, parser_class=_Parser)
    t = sub.add_parser("test")
    t.add_argument("--sandbox", required=True)
    t.add_argument("--cmd", required=True)
    t.add_argument("--require-tests", type=int)
    t.add_argument("--timeout", type=float, default=TIMEOUT)
    d = sub.add_parser("diff-scope")
    d.add_argument("--patch", required=True)
    d.add_argument("--patch-sha", required=True)
    d.add_argument("--allow", nargs="+", required=True)
    d.add_argument("--max-files", type=int, required=True)
    d.add_argument("--max-lines", type=int, required=True)
    d.add_argument("--allow-delete", action="store_true")
    d.add_argument("--allow-binary", action="store_true")
    s = sub.add_parser("schema")
    s.add_argument("--json", required=True)
    s.add_argument("--schema", required=True)
    ptn = sub.add_parser("pattern")
    ptn.add_argument("--file", required=True)
    ptn.add_argument("--forbid", action="append", default=[])
    ptn.add_argument("--require", action="append", default=[])
    c = sub.add_parser("cost")
    c.add_argument("--spent", type=float, required=True)
    c.add_argument("--budget", type=float, required=True)
    sec = sub.add_parser("secrets")
    sec.add_argument("--path", required=True)
    a = sub.add_parser("approval")
    a.add_argument("--file", required=True)
    a.add_argument("--bind", required=True)
    return p


KINDS = ("test", "diff-scope", "schema", "pattern", "cost", "secrets", "approval")


def run_kind(args):
    k = args.kind
    if k == "test":
        return check_test(args.sandbox, args.cmd, args.require_tests, args.timeout)
    if k == "diff-scope":
        return check_diff(args.patch, args.allow, args.max_files, args.max_lines, args.allow_delete, args.allow_binary,
                          args.patch_sha)
    if k == "schema":
        return check_schema(args.json, args.schema)
    if k == "pattern":
        if not args.forbid and not args.require:
            raise Invalid("give at least one --forbid or --require")
        return check_pattern(args.file, args.forbid, args.require)
    if k == "cost":
        return check_cost(args.spent, args.budget)
    if k == "secrets":
        return check_secrets(args.path)
    return check_approval(args.file, args.bind)


def main(argv=None):
    start = time.monotonic()
    try:
        args = parser().parse_args(argv)
    except _Usage:
        print(json.dumps({"kind": None, "verdict": "fail", "reasons": ["usage error"], "evidence": {},
                          "seconds": round(time.monotonic() - start, 6)}))
        return 2
    try:
        reasons, evidence = run_kind(args)
    except Invalid as e:
        reasons, evidence = ["check unavailable or input invalid: %s" % e], {}
    except Exception as e:                    # noqa: BLE001 -- never a traceback, never input text
        reasons, evidence = ["check unavailable or input invalid (%s)" % type(e).__name__], {}
    result = {"kind": args.kind, "verdict": "fail" if reasons else "pass", "reasons": reasons, "evidence": evidence,
              "seconds": round(time.monotonic() - start, 6)}
    print(json.dumps(result))
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
