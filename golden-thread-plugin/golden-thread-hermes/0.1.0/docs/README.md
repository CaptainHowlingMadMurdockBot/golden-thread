# gt-hermes: Golden Thread for a Hermes agent host

**Status: UNTESTED against a real Hermes host.** The tests drive the provider and the guard through
a small stand-in host that supplies the memory-provider base class and the plugin `register(ctx)`
call. The method and hook names follow the host interface the original contribution targeted; they
have not been checked against a running Hermes.

The module has two parts. Nothing in it runs at install time or at import time. Both parts are
loaded by the host.

| Part | Entry point | What it does |
|---|---|---|
| Memory provider `golden-thread` | `golden_thread_hermes.provider:GoldenThreadMemoryProvider` | Offers 14 tools on the gt vault, puts the vault's Core rules in the system prompt, and adds the open project's README to each turn as enveloped data |
| Tool guard `golden-thread-guardrails` | `golden_thread_hermes.guardrails` (`register(ctx)`) | Refuses the common spellings of a few destructive shell commands, and tool arguments that hold a credential |

**The guard is a text-match speed bump, not a boundary, and it is finished: it will not be
extended further.** It matches text. It does not parse or run a shell. It stops the plain, common
spellings and some less common ones, and nothing cleverer. Real protection is elsewhere: starting
the agent read-only or in plan mode, the host's own sandbox and permission rules, exact grants
(`gt_grant`, one command allowed once or for a while), and gt's write broker for the vault. Do not
rely on this guard for any of them.

### Limits, and what happens on an error

**A write over 100000 characters is blocked.** The guard cannot check a call that large in a bounded
time, and a call it cannot check is never let through, so a legitimate large write (a long file
through a file tool) is refused with the reason "split the write into smaller calls". Do that, or
raise `MAX_CHARS` in `guardrails.py` knowing the cost below.

The guard fails closed. It blocks, with the reason "could not check this call", a call whose
arguments nest deeper than 50 levels (or loop back on themselves), hold more than 5000 values, or
hold more than 100000 characters of string. It also blocks when anything goes wrong while checking
(a `RecursionError`, a `MemoryError`, any other exception): `pre_tool_call` returns the block
and never raises. That means a legitimate call over those limits (a very large file written
through a tool) is refused and has to be split. The guard looks for credential shapes in
overlapping 256-character windows, so the time it takes grows in step with the length (about
15 microseconds a character in the worst case, 100000 characters in about 1.5 seconds); a
credential split across arguments is checked at every seam between arguments, over the whole
call. Nothing is capped by skipping: a limit blocks. This module does not know how the host treats an exception raised from a hook (the host is untested),
which is why none is allowed to escape.

### What the guard misses

These are known gaps, not bugs to be patched one at a time:

- a variable that holds the target (`H=~; rm -rf $H`), command substitution (`rm -rf $(echo ~)`,
  backticks), and ANSI-C quoting (`$'r\x6dm'`);
- a recursive delete of something inside the home folder (`rm -rf ~/Documents`), or a glob the
  guard does not list (`rm -rf ~/*/.[!.]*`); only the home folder itself, its contents (`~/*`,
  `~/*/`, `~/.*`) and its parent (`~/..`) are refused;
- Python that deletes a variable (`shutil.rmtree(d)`) is refused only when that variable is assigned
  from HOME, `expanduser`, `Path.home()`, `pw_dir` or `"/"` or `"~"` in the same code; a variable set
  through another variable (`a = home; rmtree(a)`), a loop, a function parameter, a path from a call
  or a join (`rmtree(os.path.join(h, ".."))`, `rmtree(get_home())`) passes. An `rm -rf` string or
  list is refused when the code also names HOME, `expanduser`, `Path.home()` or `"/"`/`"~"`
  assigned to something, whichever variable it uses;
- a device named through a variable or substitution, a device that is not the last argument of
  cp, mv, install or rsync (and not given as `-t` / `--target-directory`), `ln`, `pv` and any other
  tool that opens a device itself;
- the text inside `$(..)`, backticks and `<(..)` is checked as a command of its own, one level at
  a time (nested substitutions are each found); a command built up by `eval`, a variable or a
  function is not;
- **Accepted false positives.** A power command is decided by token presence: after quotes and
  backslashes are removed, `$ ( ) { } [ ] ; & | < > # = ,` and backticks turned into spaces and
  simple `\NNN`, `\xNN` and `$'...'` escapes decoded, a line is refused if any token is `reboot`,
  `poweroff`, `halt`, `shutdown`, `kexec`, `soft-reboot`, one of those with `.target`, or `init` /
  `telinit` followed by `0` or `6`, wherever it sits (nested, after a wrapper, after any option,
  inside text fed to a shell). So these are refused although harmless: `systemctl status
  reboot.target`, `ssh host ls reboot`, `git commit -m 'reboot the box'`, `echo reboot | cat`,
  `cat <(echo reboot)`, `pkill -f shutdown`, `docker compose halt`. The only exemptions are `man`
  alone on a plain line and ONE plain `echo`, `printf`, `cat`, `grep` or `pytest` segment with no
  substitution, pipe, list or unusual redirect (`echo reboot`, `grep reboot notes.txt`). A command
  word that is a variable (`"$x" -rf /`, `${CC} -o a a.c`) cannot be read and is refused with
  "could not check this call" (a path that starts with a variable, `$HOME/bin/tool`, is not); in a
  code-running tool this also refuses a line of PHP or Perl that starts with `$name`;
- other ways to stop the machine: `systemctl suspend`, `echo b > /proc/sysrq-trigger`,
  `kill -9 1`, `dbus-send`, an AppleScript run from a file, and osascript aimed at any app other
  than System Events, Finder or loginwindow;
- text a single plain `echo`, `printf`, `grep` or `pytest` line shows or files is not run, so
  `echo 'rm -rf ~' > clean.sh` passes (the later `sh clean.sh` is a script run from a file). The
  command word must be one of those, the line must have no pipe, `;`, `&&`, substitution or
  `>(`, and every redirect must go to `/dev/null` or a plain relative name. Anything else is
  checked as a command, so `echo 'rm -rf ~' | tee notes.md` and `... > ~/notes.md` are refused
  although harmless. This is a pattern match on text, never a parse of the shell: a plain
  relative name that happens to be a start-up file for some tool (a Makefile, a `.envrc`-style
  file without a leading dot) is not recognised;
- only an exact placeholder phrase passes the credential check (`sk-REPLACE-ME`, `REPLACE_ME`,
  `CHANGE_ME`, `your-api-key-here`, `<your token>`, `REDACTED`). Any other placeholder is judged by
  gt's own credential check, which may refuse a harmless value, or pass a real letter-only secret it
  does not recognise (`example-secret-for-prod`);
- look-alike Unicode (a fullwidth `／`), and a home folder named some other way than `~`, `~user`,
  `$HOME`, `/Users/<name>` or `/home/<name>`;
- a script written to a file and run later, an alias or function defined earlier, and any
  language other than shell and Python's `shutil.rmtree`;
- text encoded any way other than base64 piped into a shell;
- destructive commands in a tool whose name does not look like a shell or code runner (the name
  must contain a word such as shell, bash, sh, terminal, exec, python, command, cmd, run, code or
  script);
- a credential that has been reversed, encoded or otherwise transformed, or one in a shape gt's
  `gt_secret_shapes` does not know.

## What it uses

It uses the gt you have installed. It does not carry a copy of anything.

- **The vault** is the one in `~/.claude/vault-config.json` (or `$GT_VAULT`), found through gt's
  `gt_paths`. There is no other default.
- **The Core rules** come from the vault's `core-rules/` folder, read each time the system prompt
  is built. The selection is the same as gt's own per-turn hook. No tool can write into a
  `core-rules/` folder at any depth, or write any file named `core_*`.
- **Every vault write** goes through `gt_write_queue` and `gt_broker`. If another live session
  has claimed a file, the write to it is held until a later drain. Files gt generates or protects
  are refused: `decisions.md`, `log.md`, `TASKS.md`, `index.md`, `Sources/` and `core-rules/`.
  The drain runs without the `CLAUDE_CODE_SESSION_ID`, `CLAUDE_SESSION_ID` and `GT_SESSION_ID`
  values a host started from a Claude Code shell would inherit. Without that, the broker would
  treat that session's claims as this writer's own.
- **Text a Hermes model writes** is labelled `recorded via Hermes, unverified` in its heading and
  quoted with `> ` line by line, so it cannot start a heading of its own. In task text, brackets
  are escaped and `::` is broken, so the text cannot forge a field or a checkbox.
- **The vault is refused** if it is your home folder, `/`, a folder that holds your home folder,
  or holds no gt Core rules at the place gt records (the path in `vault-config.json`, the vault
  root's `core-rules/`, or the pre-0.17 `Projects/golden-thread/core-rules/`). The vault is never
  searched for them: a parent of the real vault is not a vault.
- **Module state** is one file, `~/.claude/golden-thread/hermes/state.json` (mode 0600). It holds
  only the project each Hermes session has open, keyed by session id. The host's own
  configuration is never written.
- gt's scripts are found through `$GT_CORE_SCRIPTS` first. After that it tries the newest gt next
  to this plugin, then `~/.claude/golden-thread/hooks`, then the plugin cache. gt's modules are
  loaded by file under private names. gt's folder is never put first on the host's `sys.path`.
  gt's own `gt_*` imports are answered from the gt folder `load()` used (fixed at that moment)
  before `sys.path` is read, and a `gt_*` module already imported from anywhere else makes the
  module refuse to run. The provider's `shutdown()` removes that import hook. While it is in place, a
  host module imported later whose name is also a file in gt's folder (for example a host's own
  `gt_ui`) is answered with gt's file: avoid `gt_`-prefixed module names in the host.

## The 14 tools

| Tool | Touches |
|---|---|
| `gt_help`, `gt_doctor` | nothing (report only) |
| `gt_list` (projects, tasks, handoffs), `gt_query`, `gt_digest`, `gt_review` | nothing; vault text, file names included, comes back inside a `GOLDEN THREAD VAULT DATA` envelope |
| `gt_forget` | nothing. It lists the matching lines; a person picks which to retract and runs `/gt:gt-forget` |
| `gt_open`, `gt_close` | the module state file only |
| `gt_create` (task in `README.md ## Tasks`, or a file in `handoff/`) | the vault, through the broker |
| `gt_work` (dated entry in `research.md`), `gt_validation` (appended to `research.md`, with the file's hash) | the vault, through the broker |
| `gt_complete` (task by number, signed `[by:: hermes]`; handoff `status: handled` and `handled_by: hermes`) | the vault, through the broker |
| `gt_promote` (a NEW page under `Knowledge/`, labelled; never overwrites, never removes the source) | the vault, through the broker |

Every path a tool argument names must stay inside the vault. The following are refused:

- absolute paths, `..`, dot-folders, `:` and hidden characters;
- symbolic links;
- folders marked `.gt-locked`;
- hard-linked files and anything that is not a regular file.

Files are opened one folder at a time without following a link, so a folder swapped for a link
after the check is refused too. Project slugs and item ids must match fixed patterns.
`global-memory/` is not a promotion target: gt's broker always escalates writes there to the
owner.

These stay with gt in Claude Code, where a person approves them: committing and pushing
(`/gt:gt-allin-commit`, `/gt:gt-sync`), retracting a fact (`/gt:gt-forget`), creating a project
(`/gt:gt-create`), ADRs (`decisions.md` is generated), and LOTR calls. Nothing here takes a
consent flag from the model.

## Connecting it to a host

From the installed module folder, run:

```bash
pip install <plugin cache>/gt-hermes/0.1.0/scripts
```

This registers the two entry points named in `scripts/pyproject.toml`. The package has no
dependencies. Then pick the provider in the host's own configuration (`memory.provider:
golden-thread`). gt-hermes reads nothing else from that file and never writes to it.

`python3 scripts/gt_hermes.py status` shows which vault, Core rules and gt install the provider
would use. `python3 scripts/gt_hermes.py tools` lists the tools. Neither command writes anything.
