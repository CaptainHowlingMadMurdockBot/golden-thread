#!/usr/bin/env python3
"""gt_farm_setup.py -- what keeps a calibrated local engine from ever being used? (gt-farm, gt 0.22.0)

    gt_farm_send.py setup [--services FILE]  report, then ask about trust
    gt_farm_send.py setup --check            report only: nothing is asked or written
    gt_farm_send.py setup --json             report only, as JSON
    gt_farm_send.py setup --skip-setup       print nothing
    gt_farm_send.py setup --apply            make the safe fixes (below), then ask about trust
    gt_farm_send.py setup --apply-template   only copy the ladder table (install.sh uses this)

Five independent gaps, found in practice on 2026-10-21 (calibration passed, and every packet still went to
Claude, silently): (1) no service table with a `local: yes` chat-completions row; (2) `farm_ladder` off;
(3) `pipeline_engine` off; (4) no `<vault>/farm-ladder.tsv` (without it the built-in table starts most task
classes above the local engines); (5) no calibration record (an uncalibrated engine gets no automatic work).
Each is reported alone with its fix. A machine with none of them sees nothing.

--apply sets the two settings (through gt_settings.py) and copies templates/farm-ladder.tsv to the vault,
never overwriting a file that exists (a direct, exclusive create: the write queue takes Markdown only). It never calibrates and never adds a
row to a service table: those need you (the calibration command is named); the one thing written there is the trust
mark below. --skip-setup prints nothing, so a person who knows what they are doing is never nagged.

TRUST (owner 2026-11-30). Every engine starts untrusted. `setup` and `setup --apply` ask the owner, one engine at a
time, about each row whose `trusted` cell is neither yes nor no: yes is trusted, cleared L0 to L3 (a `cleared` value
the row already has is kept, and the question says what it opens). Only a person at a terminal is asked (--check,
--json, --apply-template and --skip-setup never ask), only the word yes marks trust, a typed no is saved as
`trusted: no` so that engine is asked about once (the output says how to change it), any other answer saves nothing,
and both are written by gt_farm_table_write.set_cells alone, under its own checks and its person check. A question is built only from table
text the owner confirmed; with one engine the question says what a yes opens in words, with no level number
(one_engine, design rule C6); a row that changes before the write is not written; a `trusted: yes` that does not count is
said, with the command that puts it right.

WHERE THE ANSWER GOES (owner 2026-11-30). On a machine that can sign the farm manifest (gt unlock on with Touch ID or
Windows Hello, gt_farm_hostgate.signing_machine) the table is not written: for the engines with no signed mark, setup
runs the sealed review (`gt_farm_corpus.py trust`) on this terminal, which asks the same question and has the answers
signed into the manifest, the only place trust is read there. The table cells above are for a machine where nothing can
sign.
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import gt_farm_env  # noqa: E402 -- standard library only; first, before any other farm, core or gateway module
gt_farm_env.enter(__name__)  # a farm program closes its environment here (design 28 move 8); imported: no-op
import gt_farm_calibration as cal  # noqa: E402
import gt_farm_send as fs  # noqa: E402

TEMPLATE = os.path.join(os.path.dirname(HERE), "templates", "farm-ladder.tsv")
SETTINGS_FIX = "python3 ~/.claude/golden-thread/hooks/gt_settings.py set %s on"


def _gap(gap, what, fix):
    return {"gap": gap, "what": what, "fix": fix}


def gaps(vault=None, services=None):
    vault = vault or fs.vault_path()
    out = []
    path = fs.services_path(services, vault)
    local = cal.table_engines(services, vault)
    if not path or not os.path.isfile(path):
        out.append(_gap("services", "farm_services is not set, or the service table it names is missing",
                        "write a service table (FARM-LOCAL-ENGINES.md section 6) and set farm_services to it"))
    elif not local:
        out.append(_gap("services", "the service table has no `local: yes` chat-completions row",
                        "add a row for your engine (python3 gt_farm_engine.py install NAME --model FILE --port N prints it)"))
    if not fs.ladder_on():
        out.append(_gap("farm_ladder", "farm_ladder is off, so packets are not tried on local engines first",
                        SETTINGS_FIX % "farm_ladder"))
    if not fs.pipeline_on():
        out.append(_gap("pipeline_engine", "pipeline_engine is off, so ingest stages do not use a local engine",
                        SETTINGS_FIX % "pipeline_engine"))
    if vault and not os.path.isfile(os.path.join(vault, "farm-ladder.tsv")):
        out.append(_gap("ladder_table", "<vault>/farm-ladder.tsv is missing, so the built-in table starts most task "
                        "classes above your local engines",
                        "python3 gt_farm_send.py setup --apply-template   (the class bars and checks, for you to edit)"))
    if not (cal.vault_records(vault) or cal.cache_load().get("models")):
        out.append(_gap("calibration", "no engine has a calibration record, and an uncalibrated engine gets no automatic work",
                        "python3 gt_farm_calibrate.py NAME --dry-run   (then without --dry-run)"))
    return out


def copy_template(vault):
    """-> (done, message). Creates <vault>/farm-ladder.tsv from the template; an existing file is never touched
    (exclusive create). This is a direct write on purpose: the write queue takes Markdown only, and this is a
    plain config file the installer places, like the tools it puts in the vault."""
    if not vault or not os.path.isdir(vault):
        return False, "no vault to copy the ladder table into"
    dest = os.path.join(vault, "farm-ladder.tsv")
    try:
        with open(TEMPLATE, encoding="utf-8") as fh:
            text = fh.read()
        with open(dest, "x", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    except FileExistsError:
        return False, "farm-ladder.tsv already exists; left alone"
    except OSError as exc:
        return False, "could not copy the ladder table (%s); copy templates/farm-ladder.tsv by hand" % type(exc).__name__
    return True, "copied templates/farm-ladder.tsv to the vault"


def set_on(name):
    core = cal.core_scripts()
    tool = os.path.join(core, "gt_settings.py") if core else None
    if not tool or not os.path.isfile(tool):
        return False, "gt_settings.py was not found"
    p = subprocess.run([sys.executable, tool, "set", name, "on"], capture_output=True, text=True, timeout=60)
    if p.returncode == 0:
        return True, "%s on" % name
    last = (p.stdout + p.stderr).strip().splitlines()
    return False, last[-1] if last else "gt_settings.py failed"


LEVEL_WORDS = ("public", "internal", "private", "your own code")      # L0 to L3, in order
# C6: what a user with one engine is told a clearance opens, L0 to L3 in order, with no level number
PLAIN_LEVELS = ("public data only", "public and internal data", "public, internal and private data",
                "public, internal and private data, and your own code")
DEFAULT_CLEARED = "L3"                  # dart-definition.md B1: yes is trusted and cleared L0 to L3


def _cell(row, column):
    return str(row.get(column) or "").strip()


def _quoted(value, escape):
    """A table value as shown: escaped and in quotes it cannot close, so cell text never reads as gt's own words."""
    return '"%s"' % escape(value).replace('"', '\\"')


def _levels(level):
    """-> the words for what a cleared value opens: "data levels L0 to L1 (public and internal)"."""
    n = int(level[1])
    words = LEVEL_WORDS[:n + 1]
    if not n:
        return "data level L0 (%s)" % words[0]
    return "data levels L0 to %s (%s and %s)" % (level, ", ".join(words[:-1]), words[-1])


def _judged(row):
    """-> (the engine as the farm reads `row`, the hosts its requests reach). Raises as engine_from_row does."""
    import gt_farm_egress as egress
    engine = fs.engine_from_row(row)
    return engine, tuple(egress.wire_hosts(engine))


def _row_state(row, engine, hosts):
    """What a question was about: if any of this differs at the write, the answer was not about this row."""
    import gt_farm_hostgate as hostgate
    return (hostgate._identity(row), _cell(row, "local"), _cell(row, "trusted"), _cell(row, "cleared"),
            bool(engine["local"]), hosts)


def one_engine(rows):
    """C6: the table holds one engine (gt_farm_next.one_engine: one row that is not next.json's main model). Anything
    that cannot be told: False, the question with level numbers."""
    try:
        import gt_farm_next as nx
        return nx.one_engine(rows, nx.read_json(nx.farm_dir() / "next.json", {}))
    except Exception:                                       # noqa: BLE001 -- wording only: never stops the question
        return False


def trust_question(row, engine, hosts, escape, flagged=False, plain=False):
    """-> what is shown about one engine: each table value on its own labelled line and quoted, then the one-line
    question. Local or hosted is the farm's judgement (engine_from_row), never the row's own `local` cell.
    `flagged`: a yes also signs the row's set-trust mark (the sealed review). `plain`: the owner has one engine, so
    what a yes opens is said in words, with no level number (C6)."""
    import gt_farm_hfscan as hfscan
    q = lambda value: _quoted(value, escape)                             # noqa: E731
    local, cleared = bool(engine["local"]), _cell(row, "cleared")
    level = cleared.upper() or DEFAULT_CLEARED
    shown = ["", "Engine %s" % q(row["name"]),
             "  model: %s" % (q(row["model"]) if row.get("model") else "not named in its row"),
             "  requests go to: %s" % (", ".join(q(h) for h in hosts) or "an address gt cannot read")]
    if hfscan.is_lotr(engine):
        shown.append("  LOTR connection: %s" % q(row.get("connection") or ""))
    shown.append("  gt treats it as: %s" % ("local (its requests stay on this network)" if local else "hosted"))
    if not local and fs._truthy(row.get("local")):
        shown.append("  its local cell says %s, but gt does not treat it as local: its requests are not all shown to "
                     "stay on this network" % q(row.get("local")))
    kept = "already set in your table" if plain else q(cleared)
    empty = "the widest: up to your own code" if plain else DEFAULT_CLEARED
    shown.append("  cleared: %s" % ("%s (yes keeps it)" % kept if cleared else "empty (yes writes %s)" % empty))
    never = "Files that hold a password, secret files and files you blocked" if plain else "L4 to L6"
    if not local:
        closed = "%s never %s to it, and the approvals a hosted engine needs stay as they are." % (
            never, "go" if plain else "goes")
    elif level != DEFAULT_CLEARED:
        closed = "%s %s not go to it." % (never, "do" if plain else "does")
    elif plain:
        closed = ("It is local, so gt may also give it files that never go to a hosted engine, such as ones holding a "
                  "password or ones you blocked.")
    else:
        closed = "It is local, so gt may also give it files marked L4 to L6."
    answers = ", and vault answers" if local and level == DEFAULT_CLEARED else ""
    if flagged and level == DEFAULT_CLEARED:
        shown.append("  your set-trust mark: it may also take a packet the secret scan flagged with a vague match "
                     "(yes keeps that)")
    elif flagged:                           # a flagged packet is L4, above this clearance
        shown.append("  your set-trust mark is signed with it, but %s it is never sent a flagged packet"
                     % ("it is not cleared for your own code, so" if plain else "cleared below %s" % DEFAULT_CLEARED))
    shown.append("Do you trust %s? yes means it is trusted and cleared for %s, for every kind of task, including code "
                 "and review%s. %s Anything but yes leaves it untrusted. [yes/no]: "
                 % (q(row["name"]), PLAIN_LEVELS[int(level[1])] if plain else _levels(level), answers, closed))
    return "\n".join(shown)


def _trust_answers(vault, services):
    """Say what does not count, then ask about each unmarked engine. Writes no table. -> ({name: cells to write},
    the exit code)."""
    import gt_farm_hostgate as hostgate
    import gt_farm_levels as levels
    import gt_farm_table_write as tw
    path = fs.services_path(services, vault)
    if not (vault and path and os.path.isfile(path)):
        return {}, 0                                    # the `services` gap says so
    if hostgate.signing_machine():
        return {}, _signed_trust(vault, path)           # the table holds no trust on this machine
    q = lambda value: _quoted(value, tw.escape)                          # noqa: E731
    names = lambda rows: ", ".join(q(r["name"]) for r in rows)           # noqa: E731
    unmarked = lambda rows: [r for r in rows if _cell(r, "trusted").lower() not in ("yes", "no")]   # noqa: E731
    rows, stale, _texts = hostgate.read_table_set(path)
    marked = [r for r in rows if _cell(r, "trusted").lower() == "yes"]
    configured = fs.services_path(None, fs.vault_path())
    if marked and configured and os.path.realpath(configured) == os.path.realpath(path):
        if stale:
            refusal = tw._markable_table(vault, path, "these marks are")[1]
            print("trust: %s: `trusted: yes` in the table, but the marks do not count, so they are untrusted. %s"
                  % (names(marked), refusal[1] if refusal else stale))
            return {}, 0
        for row in marked:
            try:
                counts, _level, why = hostgate.engine_policy(fs.engine_from_row(row))
            except (Exception, SystemExit) as e:            # noqa: BLE001 -- the farm refuses the row
                counts, why = False, str(e)
            if not counts:
                print("trust: %s says `trusted: yes` but it does not count: %s" % (q(row["name"]), tw.escape(why)))
    if not unmarked(rows):
        return {}, 0
    if not tw.person_present():
        command = tw.script_command(os.path.join(HERE, "gt_farm_send.py"), ["setup"]) or "gt_farm_send.py setup"
        print("trust: not marked, so untrusted: %s. Only you can say whether you trust an engine: run this in your "
              "own terminal:\n    %s" % (names(unmarked(rows)), command))
        return {}, 0
    refusal = tw._markable_table(vault, path, "these marks are")[1]      # before a question, not after the answers
    if refusal:
        print("trust: nothing was asked: %s" % refusal[1])
        return {}, 0
    rows, stale, _texts = hostgate.read_table_set(path)     # the questions come from the very bytes checked here
    if stale:
        print("trust: nothing was asked: %s" % stale)
        return {}, 0
    said, plain = {}, one_engine(rows)
    for row in unmarked(rows):
        cleared = _cell(row, "cleared")
        if cleared and cleared.upper() not in levels.CLEARANCES:
            command = tw.script_command(os.path.abspath(tw.__file__), [
                "set-cells", "--vault", os.path.abspath(vault), "--services", os.path.abspath(path), "--engine",
                row["name"], "--cleared", "LEVEL"])
            print("trust: %s not asked: its cleared cell is %s, not one of %s. Set it first with set-cells:\n    %s"
                  % (q(row["name"]), q(cleared), ", ".join(levels.CLEARANCES), command))
            continue
        try:
            engine, hosts = _judged(row)
        except (Exception, SystemExit) as e:                # noqa: BLE001 -- the farm refuses the row
            print("trust: %s not asked: the farm cannot read its row: %s" % (q(row["name"]), tw.escape(str(e))))
            continue
        sys.stdout.flush()
        sys.stderr.write(trust_question(row, engine, hosts, tw.escape, plain=plain))
        sys.stderr.flush()
        answer = sys.stdin.readline().strip().lower()
        if answer == "yes":
            # a `cleared` value the row already has is the owner's: only an empty one is written
            said[row["name"]] = (_row_state(row, engine, hosts), {"trusted": "yes"} if cleared else
                                 {"trusted": "yes", "cleared": DEFAULT_CLEARED})
        elif answer == "no":
            said[row["name"]] = (_row_state(row, engine, hosts), {"trusted": "no"})
    if not said:
        print("trust: no engine was marked; they stay untrusted.")
        return {}, 0
    try:
        rows, stale, _texts = hostgate.read_table_set(path)
    except (Exception, SystemExit) as e:                    # noqa: BLE001 -- gone or broken since the question
        print("trust: nothing was written: the service table could not be read again after your answers (%s). "
              "Put it right and run setup again." % type(e).__name__)
        return {}, 1
    now = {r["name"]: r for r in rows}
    changes, moved = {}, []
    for name, (state, want) in said.items():
        try:
            same = not stale and name in now and _row_state(now[name], *_judged(now[name])) == state
        except (Exception, SystemExit):                     # noqa: BLE001 -- no longer readable: changed
            same = False
        if same:
            changes[name] = want
        else:
            moved.append(q(name))
    if moved:
        print("trust: %s changed while you were answering, so nothing was written for it. Run setup again."
              % ", ".join(moved))
    return changes, 1 if moved else 0


def _signed_trust(vault, path):
    """A signing machine: say which engines have no signed mark and, with a person here, run the sealed review that
    asks about them and signs. Writes nothing itself. -> the exit code."""
    import gt_farm_hostgate as hostgate
    import gt_farm_table_write as tw
    signed, _why = hostgate.signed_marks()

    def marked(row):
        try:
            return row["name"] in signed and hostgate.mark_matches(signed[row["name"]], fs.engine_from_row(row))
        except (Exception, SystemExit):                     # noqa: BLE001 -- the review says why it cannot ask
            return False
    unmarked = [r["name"] for r in hostgate.read_table_set(path)[0] if not marked(r)]
    if not unmarked:
        return 0
    command = hostgate.sealed_command("trust")
    if not tw.person_present():
        print("trust: no signed mark, so untrusted: %s. This machine can sign, so your answers are signed into the "
              "farm manifest. Only you can give them: run this in your own terminal:\n    %s"
              % (", ".join(_quoted(n, tw.escape) for n in unmarked), command))
        return 0
    refusal = tw._markable_table(vault, path, "these marks are")[1]      # the review asks only from confirmed bytes
    if refusal:
        print("trust: nothing was asked: %s" % refusal[1])
        return 0
    print("trust: this machine can sign, so your answers are signed into the farm manifest (Touch ID or Windows "
          "Hello), not written to the table.")
    sys.stdout.flush()
    argv = [sys.executable, "-I", os.path.join(HERE, "gt_farm_corpus.py"), "trust", command.split()[-1]]
    try:
        return 0 if subprocess.call(argv) == 0 else 1       # this terminal: the owner answers it
    except OSError as e:
        print("trust: the signing step could not be started (%s); run it yourself:\n    %s" % (type(e).__name__, command))
        return 1


def ask_trust(vault, services=None):
    """Ask whether the owner trusts each engine not marked yet (see TRUST above). -> the exit code: 1 when the owner
    said yes or no and it was not written, or stopped the questions."""
    try:
        changes, rc = _trust_answers(vault, services)
        if not changes:
            return rc
        import gt_farm_table_write as tw
    except KeyboardInterrupt:
        print("\ntrust: stopped; no engine was marked.")
        return 1
    except (Exception, SystemExit) as e:                    # noqa: BLE001 -- unreadable table or broken install
        print("trust: nothing was asked or marked: the service table or gt's scripts could not be read (%s)"
              % type(e).__name__)
        return 0
    path = fs.services_path(services, vault)
    ok, code, words = tw.set_cells(vault, path, changes)
    print("trust: %s" % words if ok else "trust: refused (%s): %s" % (code, words))
    for name in [n for n, w in changes.items() if ok and w["trusted"] == "no"]:
        command = tw.script_command(os.path.abspath(tw.__file__), [
            "set-cells", "--vault", os.path.abspath(vault), "--services", os.path.abspath(path), "--engine", name,
            "--trusted", "yes"])
        print("trust: %s is saved as not trusted, so setup does not ask about it again. To trust it later, run this "
              "in your own terminal:\n    %s"
              % (_quoted(name, tw.escape), command or "gt_farm_table_write.py set-cells ... --trusted yes"))
    return rc if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gt_farm_send.py setup", description=__doc__.split("\n")[1])
    ap.add_argument("--check", action="store_true", help="report the gaps only: nothing is asked")
    ap.add_argument("--apply", action="store_true", help="set farm_ladder and pipeline_engine on and copy the ladder table")
    ap.add_argument("--apply-template", action="store_true", help="only copy the ladder table (install.sh)")
    ap.add_argument("--skip-setup", action="store_true", help="print nothing")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--services")
    a = ap.parse_args(argv)
    vault = fs.vault_path()
    if a.apply_template:
        ok, msg = copy_template(vault)
        print("farm setup: " + msg)
        return 0
    if a.skip_setup:
        return 0
    found = gaps(vault, a.services)
    if a.apply:
        done = []
        names = {g["gap"] for g in found}
        for name in ("farm_ladder", "pipeline_engine"):
            if name in names:
                ok, msg = set_on(name)
                done.append(("ok: " if ok else "could not: ") + str(msg))
        if "ladder_table" in names:
            ok, msg = copy_template(vault)
            done.append(("ok: " if ok else "could not: ") + msg)
        for d in done:
            print("farm setup: " + d)
        found = gaps(vault, a.services)
    if a.json:
        print(json.dumps({"gaps": found}))
        return 0
    if not found:
        print("farm routing is set up: a local engine, the ladder and pipeline on, a ladder table, a calibration.")
    for g in found:
        print("gap: %s -- %s\n     fix: %s" % (g["gap"], g["what"], g["fix"]))
    if found and not a.apply:
        print("`gt_farm_send.py setup --apply` makes the safe fixes (settings and the ladder table); "
              "the service table and the calibration need you. `--skip-setup` hides this.")
    if a.check:
        return 0
    sys.stdout.flush()
    return ask_trust(vault, a.services)


if __name__ == "__main__":
    sys.exit(main())
