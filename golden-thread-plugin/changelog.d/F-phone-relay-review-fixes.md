- **Phone relay: an approval card on the phone shows the whole tool input, or the phone cannot allow it.** An independent
  review (S1) found that the phone cut a tool input at 500 characters without saying so. It also cut the card's summary
  at 300 characters and dropped the console's `[cut]` mark, and it sent nothing at all for an input over 4096 bytes. A
  Bash command padded with spaces or newlines past the cut showed only its head ("git status --short") on the phone,
  and "Allow once" ran the rest. Now the relay
  (`gt_phone_relay.approval_input`) sends a tool card's fields only when they are the whole input: at most 500
  characters and 12 line breaks in all, at most 12 fields, text and plain values only, no character a phone does not
  draw as itself (control, format and bidi characters), no line the Mac hid as a credential, and nothing the Mac cut.
  The card says so with a `whole` flag. A card that does not fit says plainly "Too long to approve on the phone:
  approve on the Mac". The page then shows no Allow button, and the relay refuses an approve for that request even
  when `phone_protected` is on. The page shows a whole input in full, every field, in a box that does not scroll. The
  history copy of a cut input now carries the `[cut]` mark, and the card's summary keeps the console's mark.
- **Known limit (LOW-6): for Write, Edit and NotebookEdit the phone shows the file path, never the content.** Allowing
  one of these from the phone means allowing a write you have not seen. To read the content first, approve at the Mac.
- **Phone relay: a session closed to the phone stays closed (MEDIUM-4).** With `ui_session_remote` set to per-session, the
  phone's session list still showed every session, with the first 80 characters of its first prompt, and `view` still
  read a closed session's record. Both now honour the setting: a session you did not switch on at the Mac (`/remote`)
  is neither listed nor readable (`view` answers "not open to the phone"). The list is filtered on every feed, not from
  a cache.
- **Phone relay: a locked bridge runs nothing from the phone (LOW-5).** When this Mac's bridge was LOCKED, the phone feed
  said the Mac "runs nothing", yet approve, prompt and start still went through. While LOCKED the relay now carries out
  only hello, view, focus, deny, stop, interrupt and window_close (the reads, and what takes away). Every other request
  is refused with code `locked`.
- **Phone approvals: more requests are answered at the Mac (MEDIUM-3).** This is a pattern speed bump, not a boundary.
  What protects you is Ask mode, the whole command shown on the card (above), and your own tap. `phone_blocked` now
  also refuses:
  - a command word that is computed (`$x`, `$(...)`, backticks);
  - a shell or interpreter that runs what a pipe feeds it (`... | base64 -d | sh`, `| python3`, `| bash -s`, `source`);
  - a wildcard (`* ? [...]`, `{a,b}`) that expands to, or could name, a secret place, such as
    `~/.ss*/id*`, `~/.claude/golden-thread/*/keys/*`, `g*way`, `phone?relay`, `phone-rela[y]`;
  - `~/.config/gh`, `~/.claude.json`, `/proc/*/environ`;
  - Grep, Glob, grep, rg, find, tar, cp and other tree readers over a folder that holds a secret place below it
    (your home, `~/.claude/golden-thread`);
  - environment dumps beyond env and printenv (`set` alone, `export -p`, `declare -x`/`-p`, `typeset`, `ps` with
    the e option);
  - `gh auth`;
  - destructive git (`git rm`, a forced `git switch`, `git worktree remove`, also after `git -C DIR`);
  - `crontab -r`;
  - `mv` or `cp` into /dev/null;
  - a bare redirection that empties a file (`> f`, `: > f`);
  - inline node code that deletes or runs programs (`rmSync`, `child_process`, `execSync`).

  Ordinary work stays approvable: `ls *`, `cat src/*.py`, `grep -r x src`, `ps aux`, `export FOO=1`, `set -e`,
  `git switch main`. These are still not refused (they were not in the review's scope): `chmod -R`, `launchctl`,
  `osascript` actions, and Write or Edit to files outside the project such as `~/.zshrc`, a LaunchAgent or
  `.git/hooks`.
- **Phone page origin (MEDIUM-2), not solved in code: use a dedicated GitHub account or organization for the phone page
  and publish nothing else there.** The phone page is published at `https://<account>.github.io/<repo>/`. Every GitHub
  Pages site of that account shares that one origin, so a script on any other Pages page of the same account could use
  the phone's keys and its stored token. The keys cannot be extracted, but they can be used. `gt_phone_repos.py`
  prints this on every run (plan, apply, status, and the first of the next steps), and its JSON carries it as
  `origin_warning`.
- **Known limit: no biometric step on the phone.** The owner ruled that the phone needs no Face ID or Touch ID step in
  0.23.0. That ruling is written only in the relay's code and docs; ADR-44(6) has not been amended to match.
- Docs: the bridge skill no longer says the phone page and second-device approval are planned for 0.24. `phone.html` and
  `gt_phone_relay.py` ship in 0.23.0, and the skill now says what the phone may and may not do. The relay's docstring now
  lists the answer, focus, start, engine and engine_run requests, the lock rule and the per-session rule.
- Tests (LOW-9): the first prompt of a phone `start` must pass the same prompt rules as `prompt`; a test now fails when
  `_clean_prompt` is taken out of `_do_start`. A pairing request whose signature is not made by the key it carries is
  ignored; a test now fails when that self-signature check is taken out. New tests also cover the padded, newline,
  over-4096-byte and at-the-limit cards, the lock, closed sessions, every command of the review's list, and the
  setup warning. Each was checked to fail with its fix taken out.
