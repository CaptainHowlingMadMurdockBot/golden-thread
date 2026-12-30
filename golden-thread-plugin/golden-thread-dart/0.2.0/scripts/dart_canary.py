"""DART canary gate: recorded passing builds replayed against a candidate tools tree. Design: build-self-repair.md (canary gate)."""

import fcntl
import json
import os
import posixpath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime


def _parse_records(data):
    """Parse bytes of JSON lines into a list of dicts; skip invalid lines and non-objects."""
    records = []
    for raw in data.split(b"\n"):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw.decode("utf-8"))
        except ValueError:  # includes UnicodeDecodeError and JSONDecodeError
            continue
        if isinstance(obj, dict):
            records.append(obj)
    return records


def record_fixture(path, meta):
    """Append one canary fixture line to `path` and return the dict written.

    Raises ValueError naming the first missing/empty required key (nothing is written).
    If a line with the same name and base exists, it is returned and nothing is added.
    `meta` is never modified.
    """
    for key in ("name", "base", "patch", "tests"):
        if not meta.get(key):
            raise ValueError("missing required key: %s" % key)

    edit = meta.get("edit")
    record = {
        "name": meta["name"],
        "chain": meta.get("chain") or "tools",
        "base": meta["base"],
        "patch": meta["patch"],
        "edit": edit if edit is not None else [],
        "tests": meta["tests"],
        "when": meta.get("when") or datetime.now().strftime("%Y-%m-%d %H:%M"),
        "kind": "pass",
    }
    line = (json.dumps(record) + "\n").encode("utf-8")

    dir_name = os.path.dirname(path)
    if dir_name:
        os.makedirs(dir_name, exist_ok=True)

    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        # Hold the lock across the duplicate check and the append.
        fcntl.flock(fd, fcntl.LOCK_EX)
        chunks = []
        os.lseek(fd, 0, os.SEEK_SET)
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
        for existing in _parse_records(b"".join(chunks)):
            if existing.get("name") == record["name"] and existing.get("base") == record["base"]:
                return existing
        os.write(fd, line)  # single write of one line
    finally:
        os.close(fd)

    return record


def copy_listed(candidate, files, dest):
    """Copy the listed regular files from `candidate` to the same relative paths under `dest`.

    Skips non-strings, empty, absolute or ".." paths, missing files, and anything that is not
    a regular file (symlinks are never followed). Unreadable/unwritable files are skipped.
    Returns the sorted list of relative paths copied.
    """
    try:
        os.makedirs(dest, exist_ok=True)
    except (OSError, ValueError):
        return []
    
    try:
        dest_real = os.path.realpath(dest)
    except (OSError, ValueError):
        return []

    copied = set()
    for rel in files or []:
        if not isinstance(rel, str) or not rel:
            continue
        if rel.startswith("/") or os.path.isabs(rel):
            continue
        if ".." in rel.split("/"):
            continue
        
        norm = posixpath.normpath(rel)
        if norm in (".", "") or norm in copied:
            continue
        
        parts = norm.split("/")
        try:
            # No symlink anywhere along the source path.
            cur = candidate
            ok = True
            for part in parts:
                cur = os.path.join(cur, part)
                if os.path.islink(cur):
                    ok = False
                    break
            if not ok:
                continue
            
            # Check if source exists and is a regular file
            if not os.path.exists(cur) or os.path.islink(cur):
                continue
            if not stat.S_ISREG(os.lstat(cur).st_mode):
                continue
            
            src = cur
            dst = os.path.join(dest, *parts)
            dst_dir = os.path.dirname(dst)
            
            # Check containment BEFORE creating directories
            if dst_dir:
                try:
                    real_dir = os.path.realpath(dst_dir)
                except (OSError, ValueError):
                    continue
                if real_dir != dest_real and not real_dir.startswith(dest_real + os.sep):
                    continue
            
            os.makedirs(dst_dir, exist_ok=True)
            
            if os.path.islink(dst):
                continue
            
            shutil.copyfile(src, dst, follow_symlinks=False)
            shutil.copymode(src, dst, follow_symlinks=False)
        except (OSError, shutil.Error, ValueError):
            continue
        copied.add(norm)
    return sorted(copied)


def record_commit(line, tree, fixtures_path, patch_dir, run=subprocess.run):
    """Turn a committed DART job into a canary fixture; return the recorded dict or None."""
    try:
        result = line["result"]
        if not isinstance(result, str) or not result.startswith("committed "):
            return None
        words = result[len("committed "):].split()
        if not words:
            return None
        sha = words[0]
        name = line["name"]

        proc = run(["git", "rev-parse", sha + "^"], cwd=tree, capture_output=True, text=True)
        if proc.returncode != 0 or not proc.stdout or not proc.stdout.strip():
            return None
        base = proc.stdout.strip()

        proc = run(["git", "diff", "--name-only", base, sha], cwd=tree, capture_output=True, text=True)
        if proc.returncode != 0:
            return None
        paths = [p for p in (proc.stdout or "").splitlines() if p.strip()]

        tests = []
        edit = []
        for p in paths:
            m = re.match(r"^tests/([^/]+)\.py$", p)
            if m:
                tests.append(m.group(1))
            else:
                edit.append(p)
        if not tests:
            return None

        proc = run(["git", "diff", base, sha], cwd=tree, capture_output=True, text=True)
        if proc.returncode != 0:
            return None

        os.makedirs(patch_dir, exist_ok=True)
        patch_path = os.path.join(patch_dir, "%s-%s.patch" % (name, sha))
        with open(patch_path, "w", encoding="utf-8", newline="") as f:
            f.write(proc.stdout or "")

        meta = {
            "name": name,
            "base": base,
            "patch": patch_path,
            "edit": edit,
            "tests": tests,
            "chain": line.get("chain") or "tools",
        }
        return record_fixture(fixtures_path, meta)
    except Exception:
        return None


def fixtures(path, chain=None, limit=20):
    """Return the most recent `limit` fixtures, newest last, one per distinct item.

    An item is `name` with a final "-<digits>" dropped; the latest wins.
    Only fixtures of `chain` are returned when given. Invalid lines are skipped.
    A missing file gives [].
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        return []

    records = _parse_records(data)
    if chain is not None:
        records = [r for r in records if r.get("chain") == chain]

    seen = set()
    latest = []
    for obj in reversed(records):
        key = re.sub(r"-\d+$", "", str(obj.get("name", "")))
        if key in seen:
            continue
        seen.add(key)
        latest.append(obj)
    latest.reverse()

    if limit is not None:
        if limit <= 0:
            return []
        latest = latest[-limit:]
    return latest


def gate(fixtures_path, candidate, chain=None, limit=20, expected_fail=(), replay=None):
    """Run the canary over a chain's fixtures against a candidate tree and return one verdict."""
    import dart_canary

    try:
        if replay is None:
            replay = dart_canary.replay

        expected_set = set(expected_fail or ())

        try:
            fixture_list = dart_canary.fixtures(fixtures_path, chain=chain, limit=limit)
        except Exception as exc:
            return {
                "verdict": "no-canary",
                "chain": chain,
                "checked": 0,
                "passed": 0,
                "failed": 0,
                "expected": 0,
                "unreplayable": 0,
                "results": [],
                "failures": [],
                "error": type(exc).__name__,
            }

        results = []
        passed = 0
        failed = 0
        expected = 0
        unreplayable = 0
        failures = []

        for fixture in fixture_list:
            name = fixture.get("name", "") if isinstance(fixture, dict) else ""

            try:
                result = replay(fixture, candidate)
            except Exception as exc:
                result = {
                    "name": name,
                    "verdict": "unreplayable",
                    "reason": "replay raised %s" % type(exc).__name__,
                }

            if not isinstance(result, dict) or result.get("verdict") not in ("pass", "fail", "unreplayable"):
                result = {
                    "name": name,
                    "verdict": "unreplayable",
                    "reason": "bad replay result",
                }

            verdict = result.get("verdict")
            if verdict == "pass":
                passed += 1
            elif verdict == "fail":
                if name in expected_set:
                    expected += 1
                else:
                    failed += 1
                    failures.append(name)
            else:
                unreplayable += 1

            results.append(result)

        checked = len(fixture_list)

        if checked == 0 or (checked == unreplayable):
            V = "no-canary"
        elif failures:
            V = "fail"
        else:
            V = "pass"

        return {
            "verdict": V,
            "chain": chain,
            "checked": checked,
            "passed": passed,
            "failed": failed,
            "expected": expected,
            "unreplayable": unreplayable,
            "results": results,
            "failures": failures,
        }

    except Exception as exc:
        return {
            "verdict": "no-canary",
            "chain": chain,
            "checked": 0,
            "passed": 0,
            "failed": 0,
            "expected": 0,
            "unreplayable": 0,
            "results": [],
            "failures": [],
            "error": type(exc).__name__,
        }


def replay(fixture, candidate, run=subprocess.run, timeout=300, box=None):
    """Replay one fixture against a candidate tree.

    Returns {"name": ..., "verdict": "pass"|"fail"|"unreplayable", "reason": ...}.
    Never raises; never writes inside candidate; cleans up its temp folder.

    Candidate tests run only through `box` (default dart_step.write_run): box(root) returns
    run, and run(command) takes one shell command string and returns (rc, output, timed_out).
    dart_step.NotRun gives "unreplayable". "pass" needs return code 0 and "Ran N" with N >= 1.
    """
    result = {"name": fixture.get("name", ""), "verdict": "unreplayable", "reason": ""}

    def _ok(verdict, reason):
        result["verdict"] = verdict
        result["reason"] = reason
        return result

    def _err(reason):
        result["verdict"] = "unreplayable"
        result["reason"] = reason
        return result

    tmp = None
    try:
        # Step 1: validate candidate is a git tree with files
        if not os.path.isdir(candidate):
            return _err("candidate is not a git tree")

        git_ls = run(
            ["git", "ls-files"],
            cwd=candidate,
            capture_output=True,
            text=True,
        )
        if git_ls.returncode != 0:
            return _err("candidate is not a git tree")

        files = [line for line in git_ls.stdout.splitlines() if line]
        if not files:
            return _err("candidate is not a git tree")

        # Step 2: copy listed files to a temp folder
        tmp = tempfile.mkdtemp()
        copy_listed(candidate, files, tmp)

        # Step 3: read patch
        patch_path = fixture.get("patch")
        try:
            with open(patch_path, "rb") as f:
                patch_data = f.read()
        except Exception:
            return _err("patch missing")

        # Step 4: check/apply patch
        patch_file = os.path.join(tmp, ".replay.patch")
        with open(patch_file, "wb") as f:
            f.write(patch_data)

        # Try reverse check first
        rev_check = run(
            ["git", "apply", "--check", "--reverse", patch_file],
            cwd=tmp,
            capture_output=True,
        )
        if rev_check.returncode == 0:
            # Already present, nothing to do
            pass
        else:
            fwd_check = run(
                ["git", "apply", "--check", patch_file],
                cwd=tmp,
                capture_output=True,
            )
            if fwd_check.returncode != 0:
                return _err("patch neither applies nor is present")
            apply = run(
                ["git", "apply", patch_file],
                cwd=tmp,
                capture_output=True,
            )
            if apply.returncode != 0:
                return _err("patch neither applies nor is present")

        # Step 5: run tests, only ever inside the box
        tests = fixture.get("tests")
        if not isinstance(tests, (list, tuple)) or not tests:
            return _err("no tests")

        import dart_step

        if box is None:
            box = dart_step.write_run

        try:
            box_run = box(tmp)
        except dart_step.NotRun as exc:
            return _err("not run: %s" % exc)

        for name in tests:
            test_path = os.path.join(tmp, "tests", name + ".py")
            if not os.path.exists(test_path):
                return _err("test module %s missing" % name)

            command = "%s -B -m unittest -q %s" % (shlex.quote(dart_step.PY), shlex.quote("tests." + name))
            try:
                rc, output, timed_out = box_run(command)
            except dart_step.NotRun as exc:
                return _err("not run: %s" % exc)

            if isinstance(output, bytes):
                output = output.decode("utf-8", "replace")
            output = output or ""

            if timed_out:
                return _ok("fail", "%s timed out" % name)

            counts = re.findall(r"^Ran (\d+) tests?\b", output, re.MULTILINE)
            ran = int(counts[-1]) if counts else None

            if ran == 0:
                return _err("%s ran no tests" % name)

            if rc != 0:
                # Collect last non-empty output line
                lines = [line for line in output.splitlines() if line.strip()]
                last = lines[-1] if lines else "unknown error"
                return _ok("fail", "%s: %s" % (name, last))

            if ran is None:
                return _err("%s did not report a test count" % name)

        # Step 6: all passed
        return _ok("pass", "all %d test modules pass" % len(tests))

    except Exception as exc:
        return _err(type(exc).__name__)
    finally:
        if tmp is not None:
            try:
                shutil.rmtree(tmp)
            except Exception:
                pass
