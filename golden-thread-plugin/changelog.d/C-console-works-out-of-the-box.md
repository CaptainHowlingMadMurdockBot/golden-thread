### gt console: works on a fresh install

- **Changed: three defaults.** A fresh install now starts at lockdown `trust-local` (it was `strict`), so gt's read
  tools, read-only shell, git status/log/diff, edits in the project, tests and `git add`/`commit` run without a prompt;
  pushes, installs, deletes and remote hosts still ask. An upgrade keeps the level it has.
  Also `ui_claude_requests` is now `on` and `ui_session_mode` is now `ask`, so the console can
  send requests to Claude and start a session with no setting changed. Every tool call a session wants still waits for
  your Allow; `window` (Accept edits and Auto) stays a choice you make.
- **Fixed: console sessions failed to start on Claude Code builds with no `--permission-mode manual`.** Builds differ
  (2.1.292 and 2.1.353 list `manual`; a work Mac's 2.1.350 lists `default` and refuses `manual`). gt now reads the
  installed Claude's own `--help` once and passes whichever it lists, `manual` when both or neither.
- **Fixed: a proxy-authenticated install could not reach its proxy.** `HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY` now
  reach the session. (The proxy address itself is still read from Claude Code's `settings.json` by the installer.)
- **Fixed: the Dock icon opened a stale server.** The launcher now sources `~/.zshrc` and stops the running server
  before it opens a fresh one, so a patched or re-installed gt takes effect on the next click. A running console
  session ends when the icon is clicked.
