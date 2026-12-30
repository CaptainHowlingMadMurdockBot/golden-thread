### Mission Control drones, the review loop's guest path and the worker: fixes from the S2 review

- **A drone can write its own result file again.** On `claude` 2.1.330 the Write tool is checked against `Edit(...)`
  rules, and `Write(...)` allow rules are ignored. Before this fix, a drone's own `mc/units/<unit>/result.md` and any
  write scope of a unit that lists Write but not Edit had only a `Write(...)` rule, so the drone could not write
  there. Now every place a drone may write also gets an `Edit(...)` rule. The Edit tool is still offered only when the
  unit lists it. Every deny rule is unchanged: reads outside the root, `~/.claude`, other units' folders, the control
  path `mc/state.json`, and `CLAUDE.md`, `.git`, `.claude` and `.mcp.json` inside write scopes. A new test runs the real
  CLI, when it is installed on macOS, against a loopback fake API under `sandbox-exec`, so this cannot regress unseen.
- **A drone now runs in `dontAsk` mode, as the drone settings say.** `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` is no longer
  passed to the drone. On 2.1.330 that variable forced the default permission mode over `--permission-mode dontAsk`.
  What it scrubs, the environment of processes claude starts, does not exist for a drone: it has no Bash tool, no
  hooks, no MCP servers, and it gets a fixed environment already. A call outside the allow rules is still denied at
  once. If the CLI ever prints "Permission mode forced" again, the drone's `meter.jsonl` records a `cli_mode_forced`
  line. No stderr text is kept.
- **The review loop no longer runs a drone-built item's failing-first tests on your Mac.** Before, `failing_first` in
  `builder.json` ran pytest directly on the host, with your real HOME and network, so a test file or `conftest.py`
  written by a drone ran as you. The guest cannot run a named test against the previous snapshot. So for a drone-built
  item, failing-first now runs nowhere: the gate parks the item `attended_only`, and `gt_review_loop.py failing-first`
  refuses. In both cases the message is fixed and nothing runs on the host. Items built by an attended builder are
  unchanged.
- **Smaller fixes:**
  - `gt_anchor.py approve|deny` checks for a terminal before the Touch ID prompt, so a process with no terminal never
    raises a prompt it cannot finish.
  - A worker unit is remote only when `allow_remote` is JSON `true`. Before, the string `"false"` made it remote.
  - A chain's spend cap that is NaN, infinite, negative or not a number stops the unit before anything runs. Before, a
    NaN cap turned the cap off.
  - `tests/test_gt_worker_build.py` now runs under plain `unittest`. Before, it needed pytest, and a plain run executed
    no tests and still exited 0.
  - Two drone run-window tests that opened a second test unlock authority now reopen the window on the same authority,
    so they pass.
