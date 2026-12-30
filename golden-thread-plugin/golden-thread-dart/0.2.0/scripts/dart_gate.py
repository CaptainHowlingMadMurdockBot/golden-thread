#!/usr/bin/env python3
"""Gate build steps behind verifiable proof of the previous step."""

import argparse
from datetime import datetime, timezone
import glob
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys

STEPS = ("refine", "design-review", "plan", "rows", "next")
# security is left out on purpose until its owner-only apply exists.
KINDS = ("feature", "fix", "refactor", "text")

HERE = os.path.dirname(os.path.abspath(__file__))
BUILDS = os.path.join(os.path.expanduser("~"), ".gt-scratch", "keep", "dart", "builds")
PATCHES = os.path.join(os.path.expanduser("~"), ".gt-scratch", "keep", "dart", "patches")
KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}\Z")
NEEDED = ("name", "title", "brief_file", "edit", "tests")
OPTIONAL = ("read", "hidden", "excerpt", "stub", "test_net", "write_tests", "reuses", "changes_behavior")
SUBPROCESS_TIMEOUT = 600


class Refusal(Exception):
    """Raised internally to refuse a step with a single-line reason."""


def build_path(value):
    if "/" in value:
        return os.path.abspath(os.path.expanduser(value))
    if KEY_RE.match(value):
        return os.path.join(BUILDS, value)
    raise Refusal(
        "a build is a key (letters, digits, dots, hyphens) or a folder path"
    )


def _read_text(path, label):
    if not os.path.isfile(path):
        raise Refusal(f"missing {label}: {path}")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise Refusal(f"unreadable {label}: {exc}") from exc


def _read_bytes(path, label):
    if not os.path.isfile(path):
        raise Refusal(f"missing {label}: {path}")
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError as exc:
        raise Refusal(f"unreadable {label}: {exc}") from exc


def _read_json(path, label):
    raw = _read_text(path, label)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise Refusal(f"malformed JSON in {label}: {exc}") from exc


def _sha256_file(path, label):
    data = _read_bytes(path, label)
    return hashlib.sha256(data).hexdigest()


def _maker(engine):
    if not isinstance(engine, str) or not engine:
        raise Refusal("engine name must be a non-empty string")
    trimmed = engine[3:] if engine.startswith("or-") else engine
    maker = trimmed.split("-", 1)[0]
    if not maker:
        raise Refusal(f"engine name has empty maker: {engine}")
    return maker


def _verify_review(review_path, target_path, label):
    if not os.path.isfile(target_path):
        raise Refusal(f"missing reviewed file: {target_path}")
    expected_sha = _sha256_file(target_path, label)
    review = _read_json(review_path, f"review {review_path}")
    if not isinstance(review, dict):
        raise Refusal(f"review {review_path} must be a JSON object")
    if review.get("verdict") != "approve":
        raise Refusal(f"review {review_path} verdict is not approve")
    sha = review.get("sha256")
    if not isinstance(sha, str) or sha != expected_sha:
        raise Refusal(f"review {review_path} sha256 mismatch")
    author = review.get("author")
    reviewer = review.get("reviewer")
    if not isinstance(author, str) or not author:
        raise Refusal(f"review {review_path} missing valid author")
    if not isinstance(reviewer, str) or not reviewer:
        raise Refusal(f"review {review_path} missing valid reviewer")
    author_maker = _maker(author)
    reviewer_maker = _maker(reviewer)
    if author_maker == reviewer_maker:
        raise Refusal(
            f"review {review_path} author and reviewer share maker {author_maker}"
        )


def _git(tree, *args) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", tree, *args], capture_output=True, text=True
        )
    except (OSError, ValueError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def load_plan(build_dir) -> dict:
    plan = _read_json(os.path.join(build_dir, "plan.json"), "plan.json")
    if not isinstance(plan, dict) or plan.get("schema") != 1:
        raise Refusal("plan.json must be an object with schema 1")
    if plan.get("name") != os.path.basename(os.path.normpath(build_dir)):
        raise Refusal("plan.json name must be the build's key")

    tree = plan.get("tree")
    if not isinstance(tree, str) or not os.path.isabs(tree):
        raise Refusal("plan.json tree must be an absolute path")
    if _git(tree, "rev-parse", "--is-inside-work-tree") != "true":
        raise Refusal(f"plan.json tree is not a git worktree: {tree}")
    branch = plan.get("branch")
    if not isinstance(branch, str) or not branch.startswith("build/"):
        raise Refusal("plan.json branch must be a build/ branch")
    current = _git(tree, "branch", "--show-current")
    if current != branch:
        raise Refusal(f"the tree is on '{current}', not the plan's branch '{branch}'")

    rows = plan.get("rows")
    if not isinstance(rows, list) or not rows:
        raise Refusal("plan.json has no rows")
    seen = set()
    for idx, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise Refusal(f"row {idx} is not an object")
        for field in NEEDED:
            if field not in row:
                raise Refusal(f"row {idx} is missing {field}")
        for field in row:
            if field not in NEEDED and field not in OPTIONAL:
                raise Refusal(f"row {idx} has unknown field {field}")

        name = row["name"]
        if not isinstance(name, str) or not KEY_RE.fullmatch(name):
            raise Refusal(f"row {idx} has an invalid name")
        if name in seen:
            raise Refusal(f"row name {name} is used twice")
        seen.add(name)
        for field in ("edit", "tests"):
            items = row[field]
            if (
                not isinstance(items, list)
                or not items
                or not all(isinstance(item, str) for item in items)
            ):
                raise Refusal(f"row {name} needs edit and tests lists")
        for field in ("brief_file", "hidden"):
            if field not in row:
                continue
            path = row[field]
            if (
                not isinstance(path, str)
                or os.path.isabs(path)
                or ".." in path.split(os.sep)
                or (os.path.altsep is not None and ".." in path.split(os.path.altsep))
            ):
                raise Refusal(f"row {name} {field} must be inside the build folder")
        brief = row["brief_file"]
        if not os.path.isfile(os.path.join(build_dir, brief)):
            raise Refusal(f"row {name} brief file not found: {brief}")
    return plan


def _run_cmd(cmd, cwd):
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        return subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise Refusal(f"command timed out: {' '.join(cmd)}") from exc
    except OSError as exc:
        raise Refusal(f"command failed to start: {exc}") from exc


def kind(build_dir) -> str:
    text = _read_text(os.path.join(build_dir, "skeleton.md"), "skeleton.md")
    stripped = (line.strip() for line in text.splitlines())
    values = [
        line[len("Kind:"):].strip().lower()
        for line in stripped
        if line.startswith("Kind:")
    ]
    if len(values) == 1 and values[0] in KINDS:
        return values[0]
    raise Refusal(
        "skeleton.md needs one 'Kind:' line naming one of: "
        "feature, fix, refactor, text"
    )


def _check_refine(build_dir):
    skeleton_path = os.path.join(build_dir, "skeleton.md")
    text = _read_text(skeleton_path, "skeleton.md")
    if not text.strip():
        raise Refusal("skeleton.md is blank")
    kind(build_dir)


def design_author(build_dir) -> str:
    text = _read_text(os.path.join(build_dir, "design.md"), "design.md")
    stripped = (line.strip() for line in text.splitlines())
    values = [
        line[len("Author:"):].strip()
        for line in stripped
        if line.startswith("Author:")
    ]
    if len(values) == 1 and values[0]:
        return values[0]
    raise Refusal("design.md needs one 'Author: <model>' line")


def _check_design_review(build_dir) -> str:
    k = kind(build_dir)
    if k in ("fix", "text"):
        return "not needed"
    design_author(build_dir)
    design_path = os.path.join(build_dir, "design.md")
    review_path = os.path.join(build_dir, "design-review.json")
    _verify_review(review_path, design_path, "design.md")
    return ""


def _check_plan(build_dir):
    load_plan(build_dir)


def row_sha(build_dir, row) -> str:
    """Identify a row as it reads now: its plan entry and its brief."""
    brief = _read_bytes(os.path.join(build_dir, row["brief_file"]), "brief file")
    entry = json.dumps(row, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(entry + b"\0" + brief).hexdigest()


def runs(build_dir, name) -> list:
    """(held_dir, meta) of every readable held run of one row, oldest first."""
    key = os.path.basename(os.path.normpath(build_dir))
    found = []
    for held in sorted(glob.glob(os.path.join(glob.escape(PATCHES), "*.held"))):
        try:
            with open(os.path.join(held, "meta.json"), encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(meta, dict) and meta.get("job") == key and meta.get("name") == name:
            found.append((held, meta))
    return sorted(found, key=lambda run: str(run[1].get("run") or ""))


def _review_record(build_dir, job_id):
    """The review record of a run, or None. A job_id is only ever a plain file name."""
    if not isinstance(job_id, str) or not job_id or job_id != os.path.basename(job_id):
        return None
    path = os.path.join(build_dir, "reviews", job_id + ".json")
    try:
        record = _read_json(path, "review record")
    except (Refusal, ValueError, RecursionError):
        return None
    return record if isinstance(record, dict) else None


def _reviews_patch(record, meta) -> bool:
    """Whether the record is of the run's patch as it is now."""
    patch = meta.get("patch")
    if not isinstance(patch, str):
        return False
    try:
        return record.get("sha256") == _sha256_file(patch, "patch")
    except Refusal:
        return False


def _run_state(build_dir, tree, meta):
    """(state, why) of an unapplied row from its current run."""
    head = _git(tree, "rev-parse", "HEAD")
    if not head or meta.get("rev") != head:
        return "rebuild", "the branch moved since this run was built"
    record = _review_record(build_dir, meta.get("job_id"))
    if record is None or not _reviews_patch(record, meta):
        return "review", "no review of this run"
    verdict = record.get("verdict")
    if verdict == "approve with changes":
        accepted = os.path.join(build_dir, "accepted.md")
        expected = ""
        if os.path.exists(accepted):
            expected = _sha256_file(accepted, "accepted.md")
        if record.get("accepted_sha256") != expected:
            return "review", "accepted.md changed since the review"
    if verdict in ("reject", "approve with changes"):
        return "rebuild", f"the review said {verdict}"
    if verdict == "approve":
        try:
            if _maker(record.get("author")) != _maker(record.get("reviewer")):
                return "apply", "approved"
        except Refusal:
            pass    # an unnamed engine proves no second maker
    return "review", "the reviewer shares the builder's maker"


def _findings(build_dir, found) -> str:
    """What the latest reviewed run of a row was told to fix."""
    findings = ""
    for _, meta in found:
        record = _review_record(build_dir, meta.get("job_id"))
        if record is None:
            continue
        reply = record.get("reply")
        asked = record.get("verdict") in ("reject", "approve with changes")
        findings = reply if asked and isinstance(reply, str) else ""
    return findings


def state(build_dir) -> dict:
    """Derive the Build's steps and row states from what is on disk now."""
    checks = (
        ("refine", _check_refine),
        ("design-review", _check_design_review),
        ("plan", load_plan),
    )
    steps = []
    passed = {}
    for step, check in checks:
        try:
            passed[step] = check(build_dir)
        except Refusal as exc:
            steps.append({"step": step, "ok": False, "why": str(exc)})
            break
        steps.append({"step": step, "ok": True, "why": ""})

    build_kind = kind(build_dir) if "refine" in passed else None
    design = None
    if build_kind is not None:
        design = "not needed" if build_kind in ("fix", "text") else "needed"
    plan = passed.get("plan")

    rows = []
    first_open = None    # the earliest row not yet applied
    for row in plan["rows"] if plan else []:
        name = row["name"]
        found = runs(build_dir, name)
        applied = [r for r in found if os.path.isfile(os.path.join(r[0], "applied.json"))]
        sha = row_sha(build_dir, row)
        current = [r for r in found if r[1].get("row_sha") == sha]
        held, meta = (applied or current or [(None, {})])[-1]
        if applied:
            row_state, why = "applied", ""
        elif first_open is not None:
            row_state, why = "waiting", f"row {first_open} comes first"
        elif not current:
            row_state, why = "build", "no run yet"
        else:
            row_state, why = _run_state(build_dir, plan["tree"], meta)
        if row_state != "applied" and first_open is None:
            first_open = name
        rows.append({
            "name": name,
            "state": row_state,
            "why": why,
            "held": held,
            "job_id": meta.get("job_id"),
            "findings": _findings(build_dir, found),
        })

    return {
        "build": os.path.basename(os.path.normpath(build_dir)),
        "kind": build_kind,
        "tree": plan["tree"] if plan else None,
        "branch": plan["branch"] if plan else None,
        "design": design,
        "steps": steps,
        "rows": rows,
    }


def _design_action(build_dir) -> str:
    """'design' when the design must be written or changed, else 'design-review'."""
    try:
        design_author(build_dir)
    except Refusal:
        return "design"
    try:
        current = _sha256_file(os.path.join(build_dir, "design.md"), "design.md")
        record = _read_json(os.path.join(build_dir, "design-review.json"), "design review")
    except (Refusal, ValueError, RecursionError):
        return "design-review"
    if (
        isinstance(record, dict)
        and record.get("sha256") == current
        and record.get("verdict") != "approve"
    ):
        return "design"    # this very design was turned down
    return "design-review"


def _command(script, *args) -> str:
    return shlex.join(["python3", os.path.join(HERE, script), *args])


def next_action(build_dir, st) -> dict:
    """The one move that comes next, with its whole command when a tool makes it."""
    key = os.path.basename(os.path.normpath(build_dir))
    action, name, command = "done", None, None
    refused = next((s["step"] for s in st["steps"] if not s["ok"]), None)
    row = next((r for r in st["rows"] if r["state"] != "applied"), None)
    if refused == "design-review":
        action = _design_action(build_dir)
        if action == "design-review":
            command = _command("dart.py", "review", "--job", key, "--design")
    elif refused is not None:
        action = refused
    elif row is not None:
        name = row["name"]
        if row["state"] in ("build", "rebuild"):
            action = "build"
            command = _command("dart.py", "build", "--job", key, name)
        elif row["state"] == "review":
            action = "review"
            command = _command("dart.py", "review", "--job", key, "--patch", name)
        else:
            action = "apply"
            command = _command("dart_step.py", "--apply", row["held"])
    if command is not None and os.path.realpath(build_dir) != os.path.realpath(
        os.path.join(BUILDS, key)
    ):
        return {"action": "misplaced", "row": name, "command": None}
    return {"action": action, "row": name, "command": command}


def _print_next(build_dir, as_json):
    try:
        st = state(build_dir)
    except Refusal as exc:
        print("refused: " + " ".join(str(exc).splitlines()))
        return
    move = next_action(build_dir, st)
    if as_json:
        print(json.dumps(dict(st, next=move)))
        return
    # A reason can quote plan.json: kept to one line, it cannot pose as a next: line.
    for step in st["steps"]:
        why = "ok" if step["ok"] else "refused: " + " ".join(step["why"].splitlines())
        print(f"step {step['step']}: {why}")
    for row in st["rows"]:
        print(f"row {row['name']}: {row['state']} ({row['why']})")
    print(" ".join(part for part in ("next:", move["action"], move["row"]) if part))
    if move["command"]:
        print("  " + move["command"])


def _step_refusals(st) -> list:
    return [f"stage {s['step']}: {s['why']}" for s in st["steps"] if not s["ok"]]


def admit(build_dir, name) -> list:
    """Why a row may not be built now; empty when it may."""
    st = state(build_dir)
    refused = _step_refusals(st)
    if refused:
        return refused
    rows = st["rows"]
    row = next((r for r in rows if r["name"] == name), None)
    if row is None:
        return [f"row {name} is not in plan.json"]
    for earlier in rows[:rows.index(row)]:
        if earlier["state"] != "applied":
            return [f"row {earlier['name']} comes first: it is {earlier['state']}"]
    if row["state"] not in ("build", "rebuild"):
        return [f"row {name} is {row['state']}: {row['why']}"]
    return []


def admit_apply(held_dir) -> list:
    """Why a held run may not be applied now; empty when it may."""
    try:
        meta = _read_json(os.path.join(held_dir, "meta.json"), "meta.json")
    except (Refusal, ValueError, RecursionError) as exc:
        return [str(exc)]
    if not isinstance(meta, dict):
        return ["meta.json must be an object"]
    if "job" not in meta:
        return []
    if not isinstance(meta["job"], str):
        return ["meta.json job must be a build's key"]
    st = state(os.path.join(BUILDS, meta["job"]))
    refused = _step_refusals(st)
    if refused:
        return refused
    name = meta.get("name")
    row = next((r for r in st["rows"] if r["name"] == name), None)
    if row is None:
        return [f"row {name} is not in plan.json"]
    held = row["held"]
    if held is None or os.path.realpath(held) != os.path.realpath(held_dir):
        return ["superseded by a newer run of this row"]
    if row["state"] != "apply":
        return [f"row {name} is {row['state']}: {row['why']}"]
    return []


def _check_rows(build_dir):
    st = state(build_dir)
    refused = _step_refusals(st)
    if refused:
        raise Refusal(refused[0])
    for row in st["rows"]:
        if row["state"] != "applied":
            raise Refusal(f"row {row['name']} is {row['state']}")


_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def _unquote(token) -> str:
    """A path as git prints it: C-style quoted when it holds unusual characters."""
    if len(token) < 2 or not (token.startswith('"') and token.endswith('"')):
        return token
    body = token[1:-1]
    out = bytearray()
    i = 0
    while i < len(body):
        ch = body[i]
        if ch != "\\" or i + 1 >= len(body):
            out += ch.encode("utf-8", "surrogateescape")
            i += 1
            continue
        nxt = body[i + 1]
        octal = body[i + 1:i + 4]
        if nxt in _ESCAPES:
            out.append(_ESCAPES[nxt])
            i += 2
        elif len(octal) == 3 and all(c in "01234567" for c in octal):
            out.append(int(octal, 8) & 0xFF)
            i += 4
        else:
            out += nxt.encode("utf-8", "surrogateescape")
            i += 2
    return out.decode("utf-8", "surrogateescape")


def _strip_side(path, side) -> str:
    return path[2:] if path.startswith(side + "/") else path


def _git_header_paths(rest) -> list:
    """The paths a 'diff --git' line names, when they can be read without guessing."""
    n = len(rest) - 5
    if n > 0 and n % 2 == 0:
        path = rest[2:2 + n // 2]
        if rest == "a/%s b/%s" % (path, path):
            return [path]
    if rest.startswith('"'):
        i = 1
        while i < len(rest) and rest[i] != '"':
            i += 2 if rest[i] == "\\" else 1
        if i >= len(rest) or rest[i + 1:i + 2] != " ":
            return []
        first, second = rest[:i + 1], rest[i + 2:]
    elif rest.endswith('"'):
        idx = rest.find(' "b/')
        if idx < 0:
            return []
        first, second = rest[:idx], rest[idx + 1:]
    else:
        return []
    return [_strip_side(_unquote(first), "a"), _strip_side(_unquote(second), "b")]


_HEADER_LEADS = (
    ("--- ", "a"),
    ("+++ ", "b"),
    ("rename from ", None),
    ("rename to ", None),
    ("copy from ", None),
    ("copy to ", None),
)


def _patch_paths(text) -> list:
    """Every path a git patch touches, old and new, from its file headers only."""
    paths = []

    def add(path):
        if path and path not in paths:
            paths.append(path)

    in_header = False
    for line in text.split("\n"):
        if line.endswith("\r"):
            line = line[:-1]
        if line.startswith("diff --git "):
            in_header = True
            for path in _git_header_paths(line[len("diff --git "):]):
                add(path)
            continue
        if not in_header:
            continue
        if line.startswith("@@") or line == "GIT binary patch":
            in_header = False
            continue
        for lead, side in _HEADER_LEADS:
            if not line.startswith(lead):
                continue
            value = line[len(lead):]
            if side is not None:
                value = value.rstrip("\t")
            value = _unquote(value)
            if side is not None:
                if value == "/dev/null":
                    break
                value = _strip_side(value, side)
            add(value)
            break
    return paths


def _check_install(build_dir, tree, installed):
    """Every file the build's patches touch is installed as the tree has it; a file gone from the tree is gone there."""
    if not tree or not installed:
        raise Refusal("install needs --tree and --installed")
    tree = os.path.abspath(os.path.expanduser(tree))
    installed = os.path.abspath(os.path.expanduser(installed))
    if not os.path.isdir(tree):
        raise Refusal(f"missing tree: {tree}")
    if not os.path.isdir(installed):
        raise Refusal(f"missing install folder: {installed}")
    gt = os.path.join(tree, "golden-thread-plugin")
    tests = os.path.join(tree, "tests")
    flat = not os.path.lexists(gt) and os.path.isdir(tests) and not os.path.islink(tests)
    project = tree if flat else gt
    lead = "" if flat else "golden-thread-plugin/"
    if not os.path.isdir(project):
        raise Refusal(f"missing project folder: {project}")

    jobs = _read_json(os.path.join(build_dir, "jobs.json"), "jobs.json")
    if not isinstance(jobs, list) or not jobs:
        raise Refusal("jobs.json must be a non-empty list of jobs")

    problems = []
    seen = set()
    for idx, job in enumerate(jobs, 1):
        if not isinstance(job, dict):
            raise Refusal(f"job {idx} in jobs.json is not an object")
        name = job.get("name") if isinstance(job.get("name"), str) else str(idx)
        patch = job.get("patch")
        if not isinstance(patch, str) or not patch:
            raise Refusal(f"job {name} names no patch")
        patch_path = patch if os.path.isabs(patch) else os.path.join(build_dir, patch)
        text = _read_bytes(patch_path, f"patch of job {name}").decode("utf-8", "surrogateescape")
        for path in _patch_paths(text):
            if lead:
                if not path.startswith(lead):
                    continue    # outside the plugin folder: never installed
                rel = path[len(lead):]
            else:
                rel = path
            if not rel or os.path.isabs(rel) or ".." in rel.split("/"):
                raise Refusal(f"patch of job {name} names a path outside the tree: {path}")
            if rel in seen:
                continue
            seen.add(rel)
            src = os.path.join(project, rel)
            dst = os.path.join(installed, rel)
            if os.path.isfile(src):
                if not os.path.isfile(dst):
                    problems.append(f"{rel} is not installed")
                elif _read_bytes(src, rel) != _read_bytes(dst, "installed " + rel):
                    problems.append(f"{rel} is installed with other content than the tree's")
            elif os.path.lexists(src):
                problems.append(f"{rel} is not a plain file in the tree")
            elif os.path.lexists(dst):
                problems.append(f"{rel} is gone from the tree but still installed")
    if problems:
        raise Refusal("the install does not match the tree: " + "; ".join(problems))


def _append_log(build_dir, step, ok, why):
    abs_build = os.path.normpath(os.path.abspath(build_dir))
    parent_dir = os.path.dirname(abs_build)
    build_name = os.path.basename(abs_build)
    entry = {
        "time": datetime.now(timezone.utc).isoformat(),
        "build": build_name,
        "step": step,
        "ok": ok,
        "why": "" if ok else why,
    }
    try:
        os.makedirs(parent_dir, exist_ok=True)
        log_path = os.path.join(parent_dir, "build-log.jsonl")
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def _build_parser():
    parser = argparse.ArgumentParser(prog="dart_gate.py")
    parser.add_argument("step", choices=STEPS + ("install",))
    parser.add_argument("--build", required=True, dest="build_dir")
    parser.add_argument("--tree", help="install: the tree the build was applied to")
    parser.add_argument("--installed", help="install: the installed copy of the tree's project folder")
    parser.add_argument("--json", action="store_true", help="next: print the state as JSON")
    return parser


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.step != "install" and (args.tree is not None or args.installed is not None):
        parser.error("--tree and --installed belong to the install step only")
    try:
        build_dir = build_path(args.build_dir)
    except Refusal as exc:
        why = " ".join(str(exc).splitlines()).strip() or "proof check failed"
        print(f"refused: {why}")
        return 1

    if args.step == "next":    # only reads: no proof is claimed, so nothing is logged
        _print_next(build_dir, args.json)
        return 0

    ok = True
    why = ""
    note = ""
    try:
        if not os.path.isdir(build_dir):
            raise Refusal(f"missing build directory: {build_dir}")
        if args.step == "refine":
            _check_refine(build_dir)
        elif args.step == "design-review":
            if _check_design_review(build_dir) == "not needed":
                note = f"design-review: not needed for kind {kind(build_dir)}"
        elif args.step == "plan":
            _check_plan(build_dir)
        elif args.step == "rows":
            _check_rows(build_dir)
        elif args.step == "install":
            _check_install(build_dir, args.tree, args.installed)
    except Refusal as exc:
        ok = False
        why = " ".join(str(exc).splitlines()).strip() or "proof check failed"

    _append_log(build_dir, args.step, ok, why)
    if not ok:
        print(f"refused: {why}")
        return 1
    if note:
        print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
