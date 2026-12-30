#!/usr/bin/env python3
"""gt_farm_lotr_proof: one-off proof that the farm broker can send through the local LOTR gateway. macOS.

Run it from your own terminal, never from a Claude session. gt unlock binds a grant to the requester's PARENT process,
so this script is the direct parent of both the unlock command and the broker. The broker is a PRIVATE child on pipes
(`serve --stdio`): no socket, so nothing else can submit through the grant, and a running farm broker is left alone.
It sends one tiny made-up packet, puts farm_lotr_route back as it was (other sends to that engine are refused while it
is set), and ends its broker. It never runs `gt_unlock.py lock` (that revokes other grants):
its own grant ends with this process."""
import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time

BROKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_farm_broker.py")
NAMES = (("engine", r"[A-Za-z0-9._:-]{1,80}"),
         ("connection", r"[a-z0-9][a-z0-9._-]*@[a-z0-9][a-z0-9._-]*"),
         ("cls", r"[a-z][a-z0-9-]{0,31}"))
PACKET = """### TASK
One of the three made-up log lines below reports an error. Say which one.

### INPUTS
1. 10:00:01 INFO service started
2. 10:00:02 ERROR could not open the example file
3. 10:00:03 INFO request handled

### RETURN CONTRACT
Reply with the line number only.
"""


def _records(folder):
    try:
        return set(os.listdir(folder))
    except OSError:
        return set()


def _new_records(folder, before):
    found = []
    for name in sorted(_records(folder) - before):
        try:
            with open(os.path.join(folder, name, "record.json"), encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and isinstance(rec.get("requester"), dict):
            found.append(rec)
    return found


def _reply_text(answer):
    """-> the reply's text, "" when the answer holds none."""
    here = os.path.dirname(BROKER)
    if here not in sys.path:
        sys.path.append(here)
    import gt_farm_adapters as ADP                    # the one place a reply's shape is read
    try:
        content = ADP.get("openai-chat").parse(answer["response"])[0]
    except (ADP.ReplyShape, KeyError, IndexError, TypeError):
        return ""
    return content.strip() if isinstance(content, str) else ""


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _new_lines(path, offset):
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            raw = f.read()
    except OSError:
        return []
    found = []
    for line in raw.splitlines():
        try:
            row = json.loads(line.decode("utf-8"))
        except ValueError:
            continue
        if isinstance(row, dict):
            found.append(row)
    return found


def _end(child):
    child.terminate()
    try:
        child.wait(10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(10)


class _NotRestored(Exception):
    pass


def _private_client():
    import gt_farm_broker as B
    return B.BrokerClient(stdio_cmd=[sys.executable, "-I", "-B", BROKER, "serve", "--stdio"])


def _interrupt(_signum, _frame):
    raise KeyboardInterrupt


def main(argv=None, run=subprocess.run, client=_private_client, home=None):
    ap = argparse.ArgumentParser(prog="gt_farm_lotr_proof.py", description="prove one farm send through LOTR")
    ap.add_argument("--engine", default="gem-3-7-flash")
    ap.add_argument("--connection", default="gemini@personal")
    ap.add_argument("--class", dest="cls", default="agent-code")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    for key, pattern in NAMES:
        if not re.fullmatch(pattern, getattr(a, key)):
            print("refused: not a valid %s name" % key)
            return 2
    scope = "lotr:%s:write" % a.connection
    route = "%s=%s" % (a.engine, a.connection)
    if a.dry_run:
        print("would: unlock %s; set farm_lotr_route %s; start a private broker child; submit one made-up "
              "packet (class %s); check the job record and the LOTR audit; restore the setting" % (scope, route, a.cls))
        return 0
    old = {}
    if threading.current_thread() is threading.main_thread():
        old[signal.SIGINT] = signal.getsignal(signal.SIGINT)
        for sig in (signal.SIGTERM, signal.SIGHUP):
            old[sig] = signal.signal(sig, _interrupt)
    try:
        return _prove(a, scope, route, run, client, home or os.path.expanduser("~"))
    except KeyboardInterrupt:
        print("interrupted")
        return 130
    except _NotRestored as e:
        print("COULD NOT restore the setting; run: %s" % e)
        return 6
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)


def _prove(a, scope, route, run, client, home):
    hooks = os.path.join(home, ".claude", "golden-thread", "hooks")
    settings = [sys.executable, "-B", os.path.join(hooks, "gt_settings.py")]
    unlock = [sys.executable, "-B", os.path.join(hooks, "gt_unlock.py")]
    quiet = {"capture_output": True, "text": True}

    if run(unlock + ["unlock", "--scope", scope, "--reason", "farm LOTR proof"]).returncode:   # keeps the terminal
        print("unlock refused; nothing changed")
        return 3
    got = run(settings + ["get", "farm_lotr_route"], **quiet)
    if got.returncode:
        print("could not read farm_lotr_route; nothing changed")
        return 4
    previous = got.stdout.strip() or "none"
    child = packet = None
    try:
        if run(settings + ["set", "farm_lotr_route", route]).returncode:
            print("could not set farm_lotr_route; nothing sent")
            return 4
        broker = client()
        broker.ensure_running()
        child = broker._proc                      # the private child: its pid names our record and audit line

        drop = os.path.join(home, ".gt-scratch", "farm")
        os.makedirs(drop, mode=0o700, exist_ok=True)
        ref = "lotr-proof-%d-%d.md" % (os.getpid(), int(time.time()))
        fd = os.open(os.path.join(drop, ref), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        packet = os.path.join(drop, ref)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(PACKET)

        jobs = os.path.join(home, ".claude", "golden-thread", "farm", "jobs")
        audit = os.path.join(home, ".config", "gt-lotr", "personal", "state", "audit.jsonl")
        before, offset = _records(jobs), _size(audit)
        try:
            answer = broker.packet(ref, cls=a.cls, prefer=a.engine)
        except Exception as e:                    # noqa: BLE001 -- a refusal is the result, shown by its code
            print("FAIL: the send was refused or failed (%s: %s)" % (getattr(e, "code", type(e).__name__), e))
            return 1

        records = _new_records(jobs, before)
        lines = [x for x in _new_lines(audit, offset) if x.get("pid") == child.pid]
        want_record = {"engine": a.engine, "route": "lotr", "state": "finished", "outcome": "done"}
        want_line = {"tool": "call_write", "op": "POST /chat/completions", "connection": a.connection,
                     "status": 200, "verdict": "ok"}
        record_ok = any(r["requester"].get("broker_pid") == child.pid
                        and all(r.get(k) == v for k, v in want_record.items()) for r in records)
        line_ok = any(all(x.get(k) == v for k, v in want_line.items()) for x in lines)
        if not _reply_text(answer):
            print("FAIL: %s answered with no reply text through LOTR (%s)" % (a.engine, a.connection))
            return 1
        if record_ok and line_ok:
            verdict = "PASS - %s answered through LOTR (%s), job record and gateway audit agree" % (a.engine, a.connection)
        else:
            verdict = None
    finally:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(sig, signal.SIG_IGN)          # cleanup is not interruptible; main() restores these
        try:
            if child is not None:
                _end(child)
        finally:
            if run(settings + ["set", "farm_lotr_route", previous]).returncode:
                if packet is not None and os.path.exists(packet):
                    os.unlink(packet)
                raise _NotRestored(shlex.join(settings + ["set", "farm_lotr_route", previous]))
            if packet is not None and os.path.exists(packet):
                os.unlink(packet)
    if verdict:
        print(verdict)
        return 0
    print("FAIL: new job records %s; new audit lines from this broker %s" % (
        [(r.get("engine"), r.get("route"), r.get("outcome")) for r in records],
        [(x.get("verdict"), x.get("status")) for x in lines]))
    return 1


if __name__ == "__main__":
    sys.exit(main())
