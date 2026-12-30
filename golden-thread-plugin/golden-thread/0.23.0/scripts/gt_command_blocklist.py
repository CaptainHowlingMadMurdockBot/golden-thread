#!/usr/bin/env python3
"""gt_command_blocklist -- a short list of shell commands Claude may never run (0.23.0, setting `command_blocklist`).

    gt_command_blocklist.py check --hook      PreToolUse(Bash): refuse a listed command, with the reason
    gt_command_blocklist.py rules [--json]    the six rules and their reasons
    gt_command_blocklist.py test "COMMAND"    what the list says about one command (exit 1 when refused)

THE LIST (six rules, and the list does not grow):
  rm-root-home   rm with a recursive flag aimed at /, /*, ~, ~/, ~/*, $HOME, ${HOME} (and each with a trailing / or /*)
  mkfs           mkfs and mkfs.<type>
  dd-device      dd with of=/dev/<device> (not /dev/null, /dev/zero, /dev/stdout and the like)
  fork-bomb      a function that pipes itself into itself in the background
  power          reboot, shutdown, poweroff, halt
  pipe-to-shell  curl or wget piped to sh, bash, zsh, dash or ksh

WHAT HAPPENS. The hook refuses the command: a PreToolUse `deny` carrying the reason. It never edits or strips a
command (that would change what runs) and never allows one: a command that is not listed prints nothing, and Claude
Code's normal permission flow decides. gt never allows, and the hook has no override, so a lockdown level or a
/gt:gt-grant (both write allow rules) gives a listed command nothing.
PRECEDENCE, as the Claude Code docs state it (read 2026-11-23: code.claude.com/docs/en/permissions, permission-modes,
hooks). For permission RULES: "Rules are evaluated in order: deny, then ask, then allow", "An allow rule can't carve
an exception out of a deny rule", "Deny rules block in every mode, including bypassPermissions". For a HOOK's deny the
docs say "prevents the tool call", and that when several PreToolUse hooks answer, "deny > defer > ask > allow". They do
not say in so many words that a hook's deny holds against an allow rule or in bypassPermissions, so this module does
not claim it: that part is NOT verified (a live run in each mode would settle it).

WHY A HOOK, NOT permissions.deny. gt ships its permission defaults as rules (gt_lockdown) and a rule would have been
the first choice. It cannot carry this list: a Bash rule's `*` matches any text, so `Bash(rm -rf /*)` would also
refuse `rm -rf /tmp/x` and a rule for the home glob cannot be told from one for any path; a rule cannot hold a
fork bomb (gt's own rule check refuses parentheses, and Claude Code splits the text at its `;`, `|` and `&`); a pipe
from curl to a shell is split into two subcommands by Claude Code, so a rule would have to deny `sh` and `bash` alone; the flag orders of rm would be a
hundred rules; and a deny rule cannot say why it refused. The hooks gt already wires match shell commands the same
way (gt_install_guard reads a download piped to a shell; gt_integrity's bash guard reads rm, dd and tee targets).

WHAT IT DOES NOT CATCH. This is a speed bump against a careless command, not a boundary. It does not see a variable
(`d=/; rm -rf $d`), a substitution (`rm -rf $(echo /)`), a script or file run later (`bash cleanup.sh`, `make`), a
command Claude writes from another language (`python3 -c 'import shutil; ...'`), a program reached through another
runner (`xargs rm -rf`, `find / -delete`, `sh -c '...'`), a pipe from something other than curl or wget (`cat x.sh |
bash`, `bash <(curl ...)`), or a quoted string that holds a separator it mistook (`echo "a; reboot"` is read right,
but an unbalanced apostrophe is not). Wrappers it looks through: sudo, doas, env, nohup, time, nice, command, exec,
leading NAME=value words and a path before the program (/sbin/reboot). The real boundary is the sandbox
(sandbox_mode): it confines what a command can reach whatever the command says.

TURNING IT OFF. `command_blocklist off` is a security setting like protected_paths: from a session it asks the person
(with gt unlock on, a fresh confirmation). To run one listed command, run it yourself in a terminal.

The module is a pure function (`check_command`) plus a hook around it. Stdlib only.
Exit: 0 always as a hook (any error is silence); `test` exits 1 when the command is refused.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
sys.dont_write_bytecode = True

SETTING = "command_blocklist"

import re
import shlex
import os
from typing import Optional, Tuple

RULE_IDS = ("rm-root-home", "mkfs", "dd-device", "fork-bomb", "power", "pipe-to-shell")
REASONS = {
    "rm-root-home": "a recursive rm aimed at / or your home folder would erase the machine's files",
    "mkfs": "mkfs would format a disk and destroy what is on it",
    "dd-device": "dd writing to a device (of=/dev/...) would overwrite a disk",
    "fork-bomb": "a fork bomb would exhaust the machine's processes and freeze it",
    "power": "reboot, shutdown, poweroff and halt stop this machine and the work running on it",
    "pipe-to-shell": "a download piped straight to a shell runs code nobody has read",
}

def check_command(command: str) -> Optional[Tuple[str, str]]:
    if not isinstance(command, str) or not command:
        return None

    # 1. Remove redirections that contain an ampersand
    cmd_clean = re.sub(r"\d*[<>]&-?\d*|&>>?", " ", command)

    # 2. Fork bomb check (whole string)
    if re.search(r"([A-Za-z_:][\w:.-]*)\s*\(\s*\)\s*\{\s*\1\s*\|\s*\1\s*&", cmd_clean):
        return ("fork-bomb", REASONS["fork-bomb"])

    # 3. Split into segments
    # Operators: &&, ||, ;, newline, & (single)
    # Note: The prompt says "a newline and a single &". 
    # We must split on these while ignoring quotes (though the prompt admits a quoted ; splits too).
    # A simple way to handle the split is using regex with lookahead/lookbehind or a manual parser.
    # However, the prompt says "Split the string into segments on the operators &&, ||, ;, a newline and a single &, ignoring quotes".
    # Let's use a regex that finds these delimiters.
    
    segments = []
    current = ""
    in_quote = None
    i = 0
    while i < len(cmd_clean):
        char = cmd_clean[i]
        if char in ("'", '"'):
            if in_quote == char:
                in_quote = None
            elif in_quote is None:
                in_quote = char
        
        # Check for delimiters if not in quote
        if in_quote is None:
            # Check for &&, ||, ;, \n, &
            if cmd_clean[i:i+2] in ("&&", "||"):
                segments.append(current)
                current = ""
                i += 2
                continue
            elif char in (";", "\n"):
                segments.append(current)
                current = ""
                i += 1
                continue
            elif char == "&":
                # Check if it's a single & (not part of && or |&)
                # The prompt says "a single &". 
                # We already handled &&. We need to check if it's |& or &&.
                # But the prompt says "Split the string into segments on ... a single &".
                # This implies & is a segment delimiter.
                segments.append(current)
                current = ""
                i += 1
                continue
        
        current += char
        i += 1
    segments.append(current)

    # Parse segments into stages
    parsed_segments = []
    for seg in segments:
        # Split segment on | and |&
        # We need to be careful about quotes here too.
        stages = []
        curr_stage = ""
        in_quote = None
        j = 0
        while j < len(seg):
            char = seg[j]
            if char in ("'", '"'):
                if in_quote == char:
                    in_quote = None
                elif in_quote is None:
                    in_quote = char
            
            if in_quote is None:
                if seg[j:j+2] == "|&":
                    stages.append(curr_stage)
                    curr_stage = ""
                    j += 2
                    continue
                elif char == "|":
                    stages.append(curr_stage)
                    curr_stage = ""
                    j += 1
                    continue
            curr_stage += char
            j += 1
        stages.append(curr_stage)
        parsed_segments.append(stages)

    # 4. Process stages
    all_stages = []
    for seg_stages in parsed_segments:
        for stage in seg_stages:
            if not stage.strip():
                continue
            try:
                words = shlex.split(stage)
            except ValueError:
                words = stage.split()
            
            if not words:
                continue
            
            # Drop leading NAME=value
            idx = 0
            while idx < len(words) and "=" in words[idx] and not words[idx].startswith("-"):
                # The prompt says "Drop leading NAME=value assignment words".
                # Usually, this means if the first word is an assignment.
                # But it says "Drop leading ... words", implying multiple.
                # However, standard shell behavior is that assignments are part of the command.
                # Let's check if it's a simple assignment.
                idx += 1
            
            words = words[idx:]
            if not words:
                continue

            # Drop leading wrapper words
            wrappers = {"sudo", "doas", "env", "nohup", "time", "nice", "command", "exec"}
            while words and words[0] in wrappers:
                words.pop(0)
                # "together with any word that starts with - that follows a wrapper"
                while words and words[0].startswith("-"):
                    words.pop(0)
            
            if not words:
                continue
            
            program = os.path.basename(words[0])
            args = words[1:]
            all_stages.append({"program": program, "args": args, "raw_program": words[0]})

    # Rule checking
    # Rule 1: rm-root-home
    for stage in all_stages:
        if stage["program"] == "rm":
            # Check for recursive flag
            has_recursive = False
            for arg in stage["args"]:
                if arg == "--recursive" or re.match(r"^-[A-Za-z]*[rR]", arg):
                    has_recursive = True
            
            if has_recursive:
                # Check for non-flag ARG that is root/home
                for arg in stage["args"]:
                    if arg.startswith("-"):
                        continue
                    # Strip one pair of surrounding quotes
                    clean_arg = arg
                    if len(arg) >= 2 and ((arg[0] == '"' and arg[-1] == '"') or (arg[0] == "'" and arg[-1] == "'")):
                        clean_arg = arg[1:-1]
                    
                    targets = {"/", "/*", "~", "~/", "~/*", "$HOME", "$HOME/", "$HOME/*", "${HOME}", "${HOME}/", "${HOME}/*"}
                    if clean_arg in targets:
                        return ("rm-root-home", REASONS["rm-root-home"])

    # Rule 2: mkfs
    for stage in all_stages:
        if re.match(r"^mkfs(\.[A-Za-z0-9_+-]+)?$", stage["program"]):
            return ("mkfs", REASONS["mkfs"])

    # Rule 3: dd-device
    for stage in all_stages:
        if stage["program"] == "dd":
            for arg in stage["args"]:
                if arg.startswith("of=/dev/"):
                    dev_part = arg[len("of=/dev/"):]
                    if dev_part not in {"null", "zero", "stdout", "stderr", "tty", "full", "random", "urandom"}:
                        return ("dd-device", REASONS["dd-device"])

    # Rule 4: fork-bomb (already checked)

    # Rule 5: power
    power_progs = {"reboot", "shutdown", "poweroff", "halt"}
    for stage in all_stages:
        if stage["program"] in power_progs:
            return ("power", REASONS["power"])

    # Rule 6: pipe-to-shell
    # "inside one segment, a stage whose PROGRAM is curl or wget is followed (any later stage of the same segment) by a stage whose PROGRAM is one of sh, bash, zsh, dash, ksh."
    for seg_stages in parsed_segments:
        # We need to re-parse the stages for this segment because all_stages flattened them.
        # Let's re-extract the stage info for this segment.
        seg_info = []
        for stage_str in seg_stages:
            if not stage_str.strip(): continue
            try:
                words = shlex.split(stage_str)
            except ValueError:
                words = stage_str.split()
            if not words: continue
            idx = 0
            while idx < len(words) and "=" in words[idx] and not words[idx].startswith("-"):
                idx += 1
            words = words[idx:]
            if not words: continue
            wrappers = {"sudo", "doas", "env", "nohup", "time", "nice", "command", "exec"}
            while words and words[0] in wrappers:
                words.pop(0)
                while words and words[0].startswith("-"):
                    words.pop(0)
            if not words: continue
            seg_info.append(os.path.basename(words[0]))
        
        # Check the sequence in seg_info
        found_download = False
        shells = {"sh", "bash", "zsh", "dash", "ksh"}
        for prog in seg_info:
            if prog in ("curl", "wget"):
                found_download = True
            elif found_download and prog in shells:
                return ("pipe-to-shell", REASONS["pipe-to-shell"])

    return None


# ------------------------------------------------------------------ the hook
def _setting_on():
    """True unless the setting is `off`. An unreadable setting is its default (on): a guard that refuses must not
    switch itself off because its switch could not be read."""
    try:
        import gt_settings
        return gt_settings.get(SETTING) != "off"
    except Exception:                                    # noqa: BLE001
        return True


def _deny_text(rule, reason):
    return ("Refused by gt's command blocklist (%s): %s. gt does not edit a command, so nothing ran. This is a short "
            "list of commands that are never run for you, whatever the permission mode or grant. If you really mean "
            "it, run the command yourself in a terminal; turning the list off (a security setting, at a terminal): "
            "python3 gt_settings.py set command_blocklist off. It is a speed bump, not a boundary: sandbox_mode is "
            "the boundary." % (rule, reason))


def hook(payload):
    """-> the PreToolUse deny object for a listed Bash command, else None (no output: the normal flow decides)."""
    if not isinstance(payload, dict) or payload.get("tool_name") != "Bash":
        return None
    ti = payload.get("tool_input")
    cmd = ti.get("command") if isinstance(ti, dict) else None
    hit = check_command(cmd)
    if not hit or not _setting_on():
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": _deny_text(*hit)}}


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if a else 2
    if a[0] == "check":
        try:
            out = hook(json.loads(sys.stdin.read()))
            if out:
                sys.stdout.write(json.dumps(out) + "\n")
        except Exception:                                # noqa: BLE001 - fail open: no output is no objection
            pass
        return 0
    if a[0] == "rules":
        if "--json" in a:
            print(json.dumps([{"id": i, "reason": REASONS[i]} for i in RULE_IDS], indent=2))
        else:
            for i in RULE_IDS:
                print("%-14s %s" % (i, REASONS[i]))
        return 0
    if a[0] == "test" and len(a) == 2:
        hit = check_command(a[1])
        print("refused (%s): %s" % hit if hit else "not listed")
        return 1 if hit else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    try:
        import gt_integrity_gate as _gig
    except ImportError:
        _gig = None
    if _gig is not None:
        _gig.check(__file__, "guard", when="--hook" in sys.argv or sys.argv[1:2] == ["check"])
    sys.exit(main())
