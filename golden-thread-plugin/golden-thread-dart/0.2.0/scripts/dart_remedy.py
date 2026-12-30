"""DART self-repair, remedy step: match a registry row with an automatic remedy and apply it, deterministically.
Design: ~/.gt-scratch/keep/dart-loop/review-1219/design-remedy-1219.md. Built through DART, one behaviour at a time."""

import argparse
import json
import sys


KINDS = ("rerun", "brief-note")
ATTEMPT_CAP = 3


def parse_remedy(text):
    try:
        if not isinstance(text, str):
            return None
        text = text.strip()
        if not text.startswith("auto:"):
            return None

        remainder = text[len("auto:"):]
        if not remainder or remainder[0].isspace():
            return None

        parts = remainder.split(None, 1)
        kind = parts[0]
        if kind not in KINDS:
            return None

        arg = parts[1].strip() if len(parts) > 1 else ""
        if kind == "rerun":
            if arg:
                return None
            return ("rerun", "")

        if not arg or len(arg) > 500:
            return None
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in arg):
            return None
        return ("brief-note", arg)
    except Exception:
        return None


def lookup(registry_path, cause):
    import re

    try:
        if not isinstance(registry_path, str) or not isinstance(cause, str) or not cause:
            return None

        with open(registry_path, "rb") as registry:
            content = registry.read().decode("utf-8", errors="replace")

        lines = content.splitlines()
        for line in lines[1:]:
            if not line:
                continue
            columns = line.split("\t")
            if len(columns) < 8:
                continue
            if columns[1] != cause or columns[4] != "automatic":
                continue
            if len(columns) < 9 or re.fullmatch(r"owner:\d{4}-\d{2}-\d{2}", columns[8]) is None:
                continue

            remedy = parse_remedy(columns[3])
            if remedy is None:
                continue
            kind, arg = remedy
            return {
                "id": columns[0],
                "cause": columns[1],
                "kind": kind,
                "arg": arg,
            }
        return None
    except Exception:
        return None


def apply(kind, arg, tree, brief):
    import os
    import stat
    import subprocess
    import tempfile

    try:
        if kind not in KINDS:
            return {"applied": False, "why": "unknown kind"}
        if kind == "rerun":
            if arg is not None and arg != "":
                return {"applied": False, "why": "bad argument"}
        elif not isinstance(arg, str) or parse_remedy("auto:brief-note " + arg) is None:
            return {"applied": False, "why": "bad argument"}

        tree = os.fsdecode(tree)
        if not os.path.isdir(tree):
            return {"applied": False, "why": "invalid tree"}
        tree = os.path.realpath(tree)
        installed = os.path.realpath(os.path.expanduser("~/.claude"))
        if tree == installed or tree.startswith(installed.rstrip(os.sep) + os.sep):
            return {"applied": False, "why": "installed tree"}

        try:
            result = subprocess.run(
                ["git", "-C", tree, "symbolic-ref", "--short", "HEAD"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return {"applied": False, "why": "cannot determine branch"}
        if result.returncode != 0 or not result.stdout.startswith(b"build/"):
            return {"applied": False, "why": "invalid branch"}

        if kind == "rerun":
            return {"applied": True, "why": "rerun: nothing to change"}

        try:
            brief = os.path.realpath(os.fsdecode(brief))
            if not brief.startswith(tree.rstrip(os.sep) + os.sep) or not os.path.isfile(brief):
                return {"applied": False, "why": "invalid brief"}
        except (TypeError, ValueError, OSError):
            return {"applied": False, "why": "invalid brief"}

        with open(brief, "rb") as source:
            old = source.read()
            mode = stat.S_IMODE(os.fstat(source.fileno()).st_mode)
        line = ("REMEDY NOTE: " + arg).encode("utf-8")
        if line in old.splitlines():
            return {"applied": True, "why": "already present"}

        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=os.path.dirname(brief), delete=False) as target:
                temporary = target.name
                target.write(old)
                if old and not old.endswith(b"\n"):
                    target.write(b"\n")
                target.write(line + b"\n")
                target.flush()
                os.fchmod(target.fileno(), mode)
            os.replace(temporary, brief)
            temporary = None
        finally:
            if temporary is not None:
                os.unlink(temporary)
        return {"applied": True, "why": "appended"}
    except Exception as error:
        return {"applied": False, "why": str(error) or "unexpected error"}


def gated_apply(registry_path, row_id, tree, brief, gates, now=None):
    import re

    status = ""
    try:
        import dart_registry

        def refuse(why):
            return {"applied": False, "why": why, "status": status}

        def mark(new_status):
            nonlocal status
            if dart_registry.set_status(registry_path, row_id, new_status, now=now):
                status = new_status
            else:
                after = dart_registry.get_row(registry_path, row_id)
                if after is not None:
                    status = after["status"]

        row = dart_registry.get_row(registry_path, row_id)
        if row is None:
            return refuse("no such registry row")
        status = row["status"]
        remedy = parse_remedy(row["remedy"])
        if remedy is None:
            return refuse("remedy is not automatic")

        if not isinstance(gates, dict):
            return refuse("no evaluation")
        evaluation = gates.get("evaluation")
        if not isinstance(evaluation, str) or not evaluation:
            return refuse("no evaluation")

        proportionality = gates.get("proportionality")
        if type(proportionality) is str and proportionality == "reject":
            mark("rejected")
            return refuse("proportionality rejected")
        if not (type(proportionality) is str and proportionality == "accept"):
            return refuse("proportionality not accepted")

        canary = gates.get("canary")
        if type(canary) is str and canary == "fail":
            mark("blocked")
            return refuse("canary failed")
        if not (type(canary) is str and canary == "pass"):
            return refuse("canary not passed")

        if gates.get("owner_required", True) is not False:
            approval = row["approval"]
            if not isinstance(approval, str) or re.fullmatch(r"owner:\d{4}-\d{2}-\d{2}", approval) is None:
                return refuse("owner approval missing")

        kind, arg = remedy
        result = apply(kind, arg, tree, brief)
        if not isinstance(result, dict) or result.get("applied") is not True:
            why = result.get("why") if isinstance(result, dict) else None
            return refuse(why if isinstance(why, str) else "apply failed")

        mark("automatic")
        return {"applied": True, "why": result.get("why", ""), "status": status}
    except Exception as error:
        return {"applied": False, "why": str(error) or "unexpected error", "status": status}


def apply_with_canary(
    registry_path,
    row_id,
    tree,
    brief,
    gates,
    fixtures_path,
    chain=None,
    min_checked=5,
    now=None,
    gate=None,
):
    try:
        import dart_registry
        import dart_canary

        if (
            not isinstance(gates, dict)
            or not isinstance(gates.get("evaluation"), str)
            or not gates.get("evaluation")
            or not (
                type(gates.get("proportionality")) is str
                and gates.get("proportionality") == "accept"
            )
        ):
            result = gated_apply(registry_path, row_id, tree, brief, gates, now=now)
            result["canary"] = "skipped"
            return result

        row = dart_registry.get_row(registry_path, row_id)
        if row is None or parse_remedy(row["remedy"]) is None:
            result = gated_apply(registry_path, row_id, tree, brief, gates, now=now)
            result["canary"] = "skipped"
            return result

        if type(min_checked) is not int or min_checked < 1:
            min_checked = 5

        try:
            verdict = (gate or dart_canary.gate)(fixtures_path, tree, chain=chain)
        except Exception:
            verdict = None

        canary = "no-canary"
        if isinstance(verdict, dict):
            verdict_value = verdict.get("verdict")
            if type(verdict_value) is str and verdict_value == "pass":
                checked = verdict.get("checked")
                if type(checked) is int and checked >= 0:
                    unreplayable = verdict.get("unreplayable", 0)
                    if type(unreplayable) is not int or unreplayable < 0:
                        unreplayable = 0
                    if checked - unreplayable >= min_checked:
                        canary = "pass"
                    else:
                        canary = "too-few"
            elif type(verdict_value) is str and verdict_value == "fail":
                canary = "fail"

        forwarded_canary = "no-canary" if canary == "too-few" else canary
        result = gated_apply(
            registry_path,
            row_id,
            tree,
            brief,
            dict(gates, canary=forwarded_canary),
            now=now,
        )
        result["canary"] = canary
        return result
    except Exception as error:
        return {
            "applied": False,
            "why": str(error) or "unexpected error",
            "status": "",
            "canary": "skipped",
        }


def _record_remedy(args, row, res):
    import os
    import time

    record = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "id": row["id"],
        "job": args.job,
        "cause": args.cause,
        "file": args.brief,
        "applied": res["applied"],
        "result": res["why"],
    }
    line = (json.dumps(record) + "\n").encode("utf-8")
    path = os.path.join(args.state_dir, "remedy-applied.jsonl")
    try:
        os.makedirs(args.state_dir, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError:
        pass


def _count_attempts(state_dir, job, cause):
    import os

    count = 0
    path = os.path.join(state_dir, "remedy-applied.jsonl")
    try:
        with open(path, encoding="utf-8") as records:
            for line in records:
                try:
                    record = json.loads(line)
                except Exception:
                    continue
                if (
                    isinstance(record, dict)
                    and record.get("job") == job
                    and record.get("cause") == cause
                    and record.get("applied") is True
                ):
                    count += 1
    except (OSError, UnicodeError):
        pass
    return count


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--registry", required=True)
    parser.add_argument("--cause", required=True)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--brief", required=True)
    parser.add_argument("--job", metavar="NAME", default="")
    parser.add_argument("--state-dir", metavar="DIR", default=None)
    args = parser.parse_args(argv)

    row = lookup(args.registry, args.cause)
    if row is None:
        print(json.dumps({
            "applied": False,
            "why": "no automatic remedy for this cause",
            "cause": args.cause,
        }))
        return 3

    if args.job and args.state_dir is not None:
        if _count_attempts(args.state_dir, args.job, args.cause) >= ATTEMPT_CAP:
            print(json.dumps({
                "id": row["id"],
                "kind": row["kind"],
                "applied": False,
                "why": "attempt cap reached",
            }))
            return 5

    res = apply(row["kind"], row["arg"], args.tree, args.brief)
    if args.state_dir is not None:
        _record_remedy(args, row, res)
    print(json.dumps({
        "id": row["id"],
        "kind": row["kind"],
        "applied": res["applied"],
        "why": res["why"],
    }))
    return 0 if res["applied"] else 4


if __name__ == "__main__":
    sys.exit(main())
