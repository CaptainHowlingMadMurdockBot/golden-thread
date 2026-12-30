#!/usr/bin/env python3
"""dart_queue_builder.py: turn the project info and the requirements into queued work items.

  dart_queue_builder.py --tree DIR --project FILE.md --requirements FILE.md [--dry-run] [--planner CMD] [--launch]

1. Writes one packet: the project info, the requirements and the tree's file list, asking for a JSON list of items
   {name, text, edit:[paths], test, needs:[names], read:[paths]}.
2. Sends it to the planner: `dart.py review PACKET` (sibling script) unless --planner CMD replaces it (the packet
   path is appended).
3. Validates every item with no model. One bad item = nothing is queued, exit 2, reasons printed.
4. Writes one JSON file per item atomically into the backlog, then submits through sibling dartq.py every item whose
   needs are empty. An item with needs is not submitted: it stays in the backlog and a `backlog` line is printed.
   The exit code is 1 only if a submit failed. --dry-run prints the items and writes nothing.
5. With --launch, step 4 is instead: write the JSON file and a brief backlog/NAME.md per item, then queue EVERY item
   through sibling dart_launch.py (title = the name without dashes, all stages, --after the titles of its needs),
   an item after the items it needs. Each item must name exactly one edit file and the titles must be unique
   (else nothing is queued, exit 2). It stops at the first item dart_launch.py refuses and exits 1.
It never merges, applies, installs or pushes.
"""
import argparse, importlib.util, json, os, re, shlex, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(os.path.realpath(__file__)).parent
DART = str(HERE / "dart.py")
DARTQ = str(HERE / "dartq.py")
LAUNCH = str(HERE / "dart_launch.py")
ROOT = Path(os.environ.get("DARTQ_ROOT") or Path.home() / ".gt-scratch" / "dartq")
BACKLOG = ROOT / "backlog"
OUT = ROOT / "out"
BUILD = ["build"]              # the queued job is: dart.py build BACKLOG_ITEM.json
SKIP = {".git", "__pycache__", "node_modules"}
MAXFILES = 5000
NAME = re.compile(r"[a-z0-9-]{1,30}")
TEST = re.compile(r"[a-z0-9_]+")
PLANNER_TIMEOUT = 3600

ASK = """# Task
Split the work described below into small work items. Answer ONLY with a JSON list; each element is an object:
  {"name": "...", "text": "...", "edit": ["path", ...], "test": "...", "needs": ["name", ...], "read": ["path", ...]}
- name: unique, 1 to 30 characters, only a-z 0-9 and '-'.
- text: what to do, complete enough to be done with no other context.
- edit: the files the item changes or creates; read: the files it only needs to read. Paths are relative to the
  tree root, inside the tree, with no '..'.
- test: the test name for the item, only a-z 0-9 and '_'.
- needs: the names of the items that must be done first (no cycles); [] when there are none.
"""


def tree_files(tree):
    found = []
    for base, dirs, files in os.walk(tree):
        dirs[:] = sorted(d for d in dirs if d not in SKIP)
        for name in sorted(files):
            found.append(os.path.relpath(os.path.join(base, name), tree))
    return found


def build_packet(project, requirements, files):
    listed = files[:MAXFILES]
    parts = [ASK, "# Project info\n" + project.strip() + "\n", "# Requirements\n" + requirements.strip() + "\n",
             "# Files in the tree (%d)\n" % len(files) + "\n".join(listed) + "\n"]
    if len(files) > len(listed):
        parts.append("(%d more files not listed)\n" % (len(files) - len(listed)))
    return "\n".join(parts)


def parse_items(text):
    """The first JSON list in the planner's output, or None."""
    try:
        value = json.loads(text)
        if isinstance(value, list):
            return value
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\[", text):
        try:
            value, _ = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        if isinstance(value, list) and all(isinstance(entry, dict) for entry in value):
            return value
    return None


def path_problem(tree, path):
    if not isinstance(path, str) or not path.strip():
        return "is not a path"
    if os.path.isabs(path) or path.startswith(("/", "\\", "~")) or re.match(r"[A-Za-z]:", path):
        return "is absolute"
    if ".." in re.split(r"[\\/]", path):
        return "contains '..'"
    real = os.path.realpath(os.path.join(tree, path))
    if real != tree and not real.startswith(tree + os.sep):
        return "is outside the tree"
    return ""


def validate(items, tree):
    """The list of reasons the items cannot be queued; empty when all are good."""
    problems, names = [], []
    for index, entry in enumerate(items):
        label = "item %d" % (index + 1)
        if not isinstance(entry, dict):
            problems.append(label + ": is not an object")
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            problems.append("%s: name %r must match [a-z0-9-]{1,30}" % (label, name))
        else:
            label = "item %d (%s)" % (index + 1, name)
            if name in names:
                problems.append(label + ": name is not unique")
            names.append(name)
        if not isinstance(entry.get("text"), str) or not entry["text"].strip():
            problems.append(label + ": text is missing")
        test = entry.get("test")
        if not isinstance(test, str) or not TEST.fullmatch(test):
            problems.append("%s: test %r must match [a-z0-9_]+" % (label, test))
        for key in ("edit", "read"):
            paths = entry.get(key, [])
            if not isinstance(paths, list):
                problems.append("%s: %s is not a list" % (label, key))
                continue
            for path in paths:
                why = path_problem(tree, path)
                if why:
                    problems.append("%s: %s path %r %s" % (label, key, path, why))
        if not isinstance(entry.get("needs", []), list):
            problems.append(label + ": needs is not a list")
    known = set(names)
    graph = {}
    for index, entry in enumerate(items):
        if not isinstance(entry, dict) or not isinstance(entry.get("needs", []), list):
            continue
        name = entry.get("name")
        for need in entry.get("needs", []):
            if not isinstance(need, str) or need not in known:
                problems.append("item %d (%s): needs unknown item %r" % (index + 1, name, need))
            elif isinstance(name, str):
                graph.setdefault(name, set()).add(need)
    left = {name: set(graph.get(name, ())) for name in known}
    while True:
        free = [name for name, needs in left.items() if not needs]
        if not free:
            break
        for name in free:
            left.pop(name)
        for needs in left.values():
            needs.difference_update(free)
    if left:
        problems.append("needs form a cycle: " + ", ".join(sorted(left)))
    return problems


def ask_planner(planner, packet_text):
    fd, packet = tempfile.mkstemp(prefix="dart-queue-packet-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(packet_text)
        cmd = (shlex.split(planner) if planner else [sys.executable, "-B", DART, "review"]) + [packet]
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=PLANNER_TIMEOUT)
    finally:
        try:
            os.unlink(packet)
        except OSError:
            pass


def write_backlog(records):
    """All files or none: every item is written to a temporary file first, then each is renamed into place."""
    BACKLOG.mkdir(parents=True, exist_ok=True)
    staged = []
    try:
        for record in records:
            final = BACKLOG / (record["name"] + ".json")
            tmp = BACKLOG / (".%s.%d.tmp" % (record["name"], os.getpid()))
            staged.append((tmp, final))
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(record, indent=2))
                fh.flush()
                os.fsync(fh.fileno())
        for tmp, final in staged:
            os.replace(tmp, final)
    finally:
        for tmp, _ in staged:
            try:
                tmp.unlink()
            except OSError:
                pass
    return [final for _, final in staged]


def submit(record, path, tree):
    OUT.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-B", DARTQ, "submit", record["name"], str(OUT / (record["name"] + ".log")), "--cwd", tree]
    if record["edit"]:
        cmd += ["--lock", record["edit"][0]]
    cmd += ["--", sys.executable, "-B", DART] + BUILD + [str(path)]
    return subprocess.run(cmd, cwd=tree, env=dict(os.environ, DARTQ_ROOT=str(ROOT)), stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)


BRIEF = """# %(name)s

%(text)s

The file to change is %(edit)s.

## Tests that must pass
- module test_row_%(title)s (test name: %(test)s)

Rare inputs: handle empty, missing and malformed input without an unhandled error.
"""


def title_of(name):
    return name.replace("-", "")


def launch_problems(items):
    """The reasons validated items cannot go through dart_launch.py; empty when all can."""
    problems, titles = [], {}
    for index, entry in enumerate(items):
        name = entry["name"]
        label = "item %d (%s)" % (index + 1, name)
        edit = entry.get("edit", [])
        if len(edit) != 1:
            problems.append("%s: --launch needs exactly one edit file, the item names %d" % (label, len(edit)))
        title = title_of(name)
        if not title:
            problems.append(label + ": the name has only dashes, so it gives no title")
        elif title in titles:
            problems.append("%s: its title %s is the same as the title of item (%s)" % (label, title, titles[title]))
        else:
            titles[title] = name
    return problems


def all_stages():
    spec = importlib.util.spec_from_file_location("_dart_queue_builder_stages", str(HERE / "dart_stages.py"))
    if spec is None or spec.loader is None:
        raise ImportError("cannot load dart_stages.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return tuple(module.STAGES)


def write_briefs(records):
    """One brief per item beside its JSON file. -> {name: path}"""
    BACKLOG.mkdir(parents=True, exist_ok=True)
    briefs = {}
    for record in records:
        final = BACKLOG / (record["name"] + ".md")
        tmp = BACKLOG / (".%s.%d.md.tmp" % (record["name"], os.getpid()))
        text = BRIEF % dict(name=record["name"], text=record["text"].strip(), edit=record["edit"][0],
                            title=title_of(record["name"]), test=record["test"])
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, final)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        briefs[record["name"]] = final
    return briefs


def launch_order(records):
    """The records with every item after the items it needs, otherwise in the given order."""
    ordered, placed, left = [], set(), list(records)
    while left:
        later = []
        for record in left:
            if all(need in placed for need in record["needs"]):
                ordered.append(record)
                placed.add(record["name"])
            else:
                later.append(record)
        if len(later) == len(left):      # cannot happen after validate(); never loop for ever
            ordered.extend(later)
            break
        left = later
    return ordered


def launch(record, brief, tree, stages):
    cmd = [sys.executable, "-B", LAUNCH, title_of(record["name"]), str(brief), record["edit"][0], "--tree", tree]
    for path in record["read"]:
        cmd += ["--read", os.path.join(tree, path)]
    cmd += ["--stages", ",".join(stages)]
    after = []
    for need in record["needs"]:
        if title_of(need) not in after:
            after.append(title_of(need))
    if after:
        cmd += ["--after", ",".join(after)]
    return subprocess.run(cmd, cwd=tree, env=dict(os.environ, DARTQ_ROOT=str(ROOT)), stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)


def launch_all(records, tree):
    try:
        stages = all_stages()
    except Exception as exc:
        print("cannot read the stage list from dart_stages.py: %s" % exc, file=sys.stderr)
        return 1
    write_backlog(records)
    briefs = write_briefs(records)
    ordered = launch_order(records)

    def shown(record):
        return "%s (%s)" % (title_of(record["name"]), record["name"])

    queued = []
    for at, record in enumerate(ordered):
        try:
            result = launch(record, briefs[record["name"]], tree, stages)
            code, text = result.returncode, result.stdout or ""
        except OSError as exc:
            code, text = 1, "dart_launch.py did not run: %s" % exc
        if text:
            sys.stdout.write(text if text.endswith("\n") else text + "\n")
        if code != 0:
            sys.stdout.flush()
            print("dart_launch.py refused %s (exit %d); stopped" % (shown(record), code), file=sys.stderr)
            print("queued: " + (", ".join(shown(r) for r in queued) or "none"), file=sys.stderr)
            print("not queued: " + ", ".join(shown(r) for r in ordered[at:]), file=sys.stderr)
            return 1
        queued.append(record)
    print("queued %d item(s) through dart_launch.py: %s" % (len(queued), ", ".join(shown(r) for r in queued)))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Plan work items from the project info and requirements and queue them.")
    ap.add_argument("--tree", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--requirements", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--planner")
    ap.add_argument("--launch", action="store_true",
                    help="queue every item through dart_launch.py (brief, all stages, --after its needs)")
    args = ap.parse_args(argv)

    tree = os.path.realpath(args.tree)
    if not os.path.isdir(tree):
        print("not a directory: %s" % args.tree, file=sys.stderr)
        return 1
    try:
        project = Path(args.project).read_text(encoding="utf-8", errors="replace")
        requirements = Path(args.requirements).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print("cannot read: %s" % exc, file=sys.stderr)
        return 1

    try:
        done = ask_planner(args.planner, build_packet(project, requirements, tree_files(tree)))
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print("planner did not run: %s" % exc, file=sys.stderr)
        return 1
    if done.returncode != 0:
        print("planner failed (exit %d): %s" % (done.returncode, (done.stderr or done.stdout).strip()[-2000:]),
              file=sys.stderr)
        return 1
    items = parse_items(done.stdout)
    if not items:
        print("planner returned no JSON list of items", file=sys.stderr)
        return 1

    problems = validate(items, tree)
    if not problems and args.launch:
        problems = launch_problems(items)
    if not problems:
        for entry in items:
            if (BACKLOG / (entry["name"] + ".json")).exists():
                problems.append("item (%s): already in the backlog" % entry["name"])
    if problems:
        print("nothing queued: %d problem(s)" % len(problems), file=sys.stderr)
        for line in problems:
            print("  " + line, file=sys.stderr)
        return 2

    created = time.strftime("%Y-%m-%d %H:%M:%S")
    records = [dict(name=entry["name"], text=entry["text"], edit=list(entry.get("edit", [])), test=entry["test"],
                    needs=list(entry.get("needs", [])), read=list(entry.get("read", [])), tree=tree, created=created)
               for entry in items]
    if args.dry_run:
        print(json.dumps(records, indent=2))
        print("dry run: %d item(s), nothing written" % len(records))
        return 0

    if args.launch:
        return launch_all(records, tree)

    paths = write_backlog(records)
    path_of = {record["name"]: path for record, path in zip(records, paths)}
    failed = 0
    for record in launch_order(records):
        name = record["name"]
        if record["needs"]:
            print("backlog %s (needs %s)" % (name, ", ".join(record["needs"])))
            continue
        try:
            result = submit(record, path_of[name], tree)
            code, text = result.returncode, result.stdout or ""
        except OSError as exc:
            code, text = 1, "dartq.py did not run: %s\n" % exc
        sys.stdout.write(text)
        if code != 0:
            failed += 1
            print("submit failed for %s (exit %d)" % (name, code), file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
