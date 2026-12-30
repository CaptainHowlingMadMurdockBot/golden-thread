#!/usr/bin/env python3
"""gt_risk_ack -- the plain-words risk and the typed acknowledgment for settings that leave a paired phone able to
reach this Mac without a person at the Mac (owner, 2026-11-19).

Kept in its OWN file on purpose: a build that must not offer these capabilities leaves this file out, and gt_settings
then refuses to turn those settings on (it fails closed). Nothing else imports this module.

It does not claim to be a legal waiver. It makes the choice informed and deliberate: the person at a terminal reads the
risk and types the phrase; the acceptance is recorded (date, setting, hash of the text shown; no user name, no secret).
"""
import datetime
import hashlib
import json
import os
import sys

PHRASE = "I ACCEPT THE RISK"
TEXT = {
    "ui_phone_forever": (
        "A paired phone will keep access to the gt console on this Mac until you turn this off, with no time limit.\n"
        "Anyone who holds that phone unlocked, or who gets control of it, can send prompts and answer requests to\n"
        "this Mac while you are not here. Protected places (credentials, settings, ~/.claude, the vault) still\n"
        "ask at the Mac unless phone_protected is on. You can remove a paired phone at the Mac at any time."),
    "ui_session_mode_start": (
        "New console sessions will start in the mode your own Claude Code is set to (for example Auto) without asking you\n"
        "first, for that mode's time limit. Inside it, reads, searches and file edits in the project run without a\n"
        "prompt. The always-ask list (credential files, ~/.claude, the vault, .git, anything outside the project, web,\n"
        "subagents, questions and plans) still asks. Mistakes in what Claude edits can no longer be stopped by a prompt."),
    "ui_phone_start": (
        "A paired phone will be able to START new console sessions on this Mac while you are away. Each one runs in its\n"
        "own empty folder (or a project folder you listed), starts in Ask, on a model from your list, and may spend up to\n"
        "the per-session cap. Anyone who holds your unlocked paired phone, or gets control of it, can start sessions and\n"
        "send them prompts. At most 4 phone-started sessions live and 6 start an hour. You can turn this off at any time."),
    "phone_protected": (
        "A paired phone will be allowed to approve requests for protected places: credentials, settings and\n"
        "~/.claude. Anyone who holds your unlocked paired phone could then run commands that touch them."),
}
ACK_FILE = ("golden-thread", "risk-acks.jsonl")


def gate(name, value, script_path, has_terminal):
    """-> None when the setting may be turned on (the phrase was typed here and recorded), else the refusal text.
    `has_terminal(stream)` is gt_tty's answer, passed in so this file imports nothing of gt's."""
    if name not in TEXT:
        return None
    if not (has_terminal(sys.stdin) and has_terminal(sys.stdout)):
        return ("refused: %s needs a person at a terminal to read the risk and type the acknowledgment. Nothing was "
                "changed. Run it yourself:\n  python3 %s set %s on" % (name, script_path, name))
    text = TEXT[name]
    print("\nRISK: %s\n\n%s\n\nThis is yours to decide. Software under the MIT licence comes as is, with no warranty,"
          "\nand turning this on is your choice. To go ahead, type exactly: %s" % (name, text, PHRASE))
    try:
        typed = input("> ").strip()
    except (EOFError, KeyboardInterrupt):
        typed = ""
    if typed != PHRASE:
        return "not accepted: the phrase did not match. Nothing was changed."
    try:
        d = os.path.join(os.path.expanduser("~"), ".claude", ACK_FILE[0])
        os.makedirs(d, exist_ok=True)
        rec = {"at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "setting": name,
               "value": value, "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
        fd = os.open(os.path.join(d, ACK_FILE[1]), os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    except OSError:
        return "refused: the acknowledgment could not be recorded, so nothing was changed."
    return None
