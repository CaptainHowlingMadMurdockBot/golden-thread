#!/usr/bin/env python3
"""Golden Thread settings: one registry, one file, full user control.

Every OPTIONAL behaviour this system performs on its own -- checking component drift
at session start, printing a report card at compact, and whatever is added later --
must be something the user can see and switch off. A system that acts automatically
and cannot be inspected or disabled is not trustworthy, however good its intentions,
and the whole point of Golden Thread is that a mechanism which cannot be verified is
not enforcement.

Settings live in `~/.claude/vault-config.json` beside `vault_path`. That file
already exists on every install and is already read by the hooks, so no new
location is introduced.

## What this registry does NOT cover, and why that is not an oversight

Four hooks run unconditionally and have no entry here. They are not missing; they are
the mechanism that carries and backstops the Core rules themselves:

    inject_core_rules.sh     UserPromptSubmit + SessionStart/compact -- injects the
                             rules. Off, there is no Core tier at all.
    validate_response.sh     Stop -- the Validated backstop for
                             core_timestamp_every_message and
                             core_no_secrets_in_transcript.
    guard_session_claims.sh  PreToolUse -- core_concurrent_session_claim.
    guard_vault_writes.sh    PreToolUse -- core_explicit_vault_target.

A switch here would make them the one thing they must never be: enforcement that the
session being enforced can turn off. That is the same judgement recorded for modules
in gt_components.CORE_ENFORCEMENT_HOOKS (owner decision, 2026-09-14) -- a mechanism a
user can switch off must not be able to take a Core rule's mechanism with it.

This is a claim about SWITCHING, not about visibility. install.sh names every hook it
wires, `gt_doctor.py` reports whether each is registered and current, and the vault's
CLAUDE.md tells the assistant to say the state out loud each session. Removing one is
a deliberate act -- uninstall, or delete its registration from ~/.claude/settings.json
-- and it stays deliberate rather than becoming a config key.

Two guards ARE registered, and the line is not "core versus not". `test_gate` governs
core_test_before_commit because a gate that fires where it cannot be satisfied is a
gate people switch off for everything, so it is better switched off knowingly, per
repo, than bypassed wholesale; `protected_paths` governs guard_protected_paths.sh,
which is tied to no Core rule. (0.18.1 adds a third: `foreign_checkout_guard` governs
guard_foreign_checkout.sh, also tied to no Core rule.)

## Adding a setting

Append one entry to SETTINGS. Nothing else needs to change: `/gt:gt-settings`
renders whatever is registered, validates against `values`, and the reader
helper below gives any script the value with its default applied. An optional
automatic behaviour that is not in this registry is not a setting -- it is an
undocumented behaviour, and that is the thing this file exists to prevent.
"""
import json
import os
import re
import sys

CONFIG = os.path.expanduser("~/.claude/vault-config.json")


def _lockdown_detail():
    """The lockdown chart, from gt_lockdown's own table, so the setting cannot drift from it."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import gt_lockdown
        return (gt_lockdown.table_text() + "\n\n"
                "Changing it writes (or removes) only gt's own allow/deny rules, backs up\n"
                "settings.json first and logs the change; restart Claude Code afterwards.\n"
                "gt never changes the level by itself -- you choose it at install or here.")
    except Exception:                            # noqa: BLE001
        return "strict | trust-local | trust-network | insecure (gt_lockdown.py missing)"

SETTINGS = {
    "allin_timeout": {
        "default": "300",
        "values": ["300", "600", "1200", "1800", "3600"],
        "summary": "Seconds each all-in check may take, in gt-allin and the commit gate.",
        "detail": (
            "300     the default; enough for a typical repo\n"
            "600-3600  for a large repo whose scan takes longer\n"
            "\n"
            "A check that runs past it is COULD NOT RUN, which refuses a commit like any other\n"
            "unknown. The commit gate runs the checks one after another and gives the whole\n"
            "run 12 times this. Until 0.19.1 it was a fixed 300 s, and gt's own repo (29\n"
            "release folders) could never pass the gate."),
    },
    "agent_models": {
        "default": "task",
        "values": ["task", "session"],
        "summary": "Pick each specialist agent's model by its task, not the session's.",
        "detail": (
            "task     each agent stage runs at its spec's tier: classify and draft haiku,\n"
            "         extract and place sonnet, reconcile, verify and generalize opus  (default)\n"
            "session  no model is passed; every agent runs on the session's model\n"
            "\n"
            "Whatever the skills' model profile, so a very-high machine still reads documents\n"
            "on sonnet (owner, 2026-10-02). Per-agent overrides, by stage or job type:\n"
            "gt_model_policy.py set --agent extract --model haiku [--effort low]. Since\n"
            "0.20.1 each stage's agent definition (gt:<stage>) carries model AND effort --\n"
            "classify and draft haiku (no effort), extract and place sonnet medium, the rest\n"
            "opus high -- and changing this setting rewrites them at once."),
    },
    "adhoc_agent_model": {
        "default": "task",
        "values": ["task", "require", "off"],
        "summary": "Give an ad-hoc agent (general-purpose, Explore, Plan) a model by its task, "
                   "not the session's (0.21.0).",
        "detail": (
            "task     an Agent spawn that names no model gets its type's tier from the intent pack:\n"
            "         general-purpose, claude and Plan balanced (sonnet medium), Explore fast\n"
            "         (haiku)  (default)\n"
            "require  a spawn that names no model is refused, with the reason, so the session\n"
            "         names one\n"
            "off      nothing is changed: an ad-hoc agent runs on the session's model\n"
            "\n"
            "gt's own agents (gt:<stage>, gt-lotr:*) carry a model and effort in their\n"
            "definitions; an ad-hoc spawn carries neither, and on the owner's machine build\n"
            "helpers ran on Opus for a week because the session did (2026-10-11). A PreToolUse\n"
            "hook on Agent sets the model through the tool's input. Never touched: a spawn that\n"
            "names a model, a plugin's or your own agent type, a fork, and everything when\n"
            "agent_models is session. Per-type override:\n"
            "gt_model_policy.py set --agent general-purpose --model opus --effort high.\n"
            "See what a type gets: gt_agent_model.py resolve Explore"),
        "group": "Models and cost",
    },
    "vault_hints": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Name up to three vault pages relevant to each prompt (titles only).",
        "detail": (
            "off     nothing is added\n"
            "on      a UserPromptSubmit hook matches the prompt against index.md and adds at\n"
            "        most three '- <title> — <path>' lines  (default)\n"
            "\n"
            "It reads one file, index.md, and never a page body; the session decides whether\n"
            "to open anything. Nothing is added below the match threshold, without a vault,\n"
            "or past its 0.8 s budget. A per-turn cost when on; it shipped off in 0.19.1\n"
            "(request 2026-10-02-prompt-relevant-vault-hints) and on since 0.21.0 (owner,\n"
            "2026-10-08). Turn it off to drop the per-turn cost."),
    },
    "vault_answers": {
        "default": "off",
        "values": ["off", "local-first"],
        "summary": "gt-query asks an engine on your own network first, so the session reads less "
                   "(0.21.4).",
        "detail": (
            "off          /gt:gt-query reads the vault itself, as before  (default)\n"
            "local-first  /gt:gt-query first runs gt_vault_answer.py: it finds the passages without\n"
            "             a model, asks a `local: yes` engine from your gt-farm service table, checks\n"
            "             every quote word for word against its file, and shows you the short answer\n"
            "             with those sources. Claude reads the files itself only when the engine is\n"
            "             unsure, a quote does not check out, or you ask for more\n"
            "\n"
            "Needs the gt-farm module and one `local: yes` chat-completions row in the service table\n"
            "(farm_services in vault-config.json). Vault text goes only to a local engine, never to\n"
            "another service, and the vault is only read. One savings-ledger line per question, the\n"
            "tokens kept out estimated: `gt_vault_answer.py stats` shows the 7-day local hit rate and\n"
            "what the escalations cost. It ships off until you have watched it answer questions you\n"
            "can check; left unset it follows `farm_first` when that setting is `yes`.\n"
            "\n"
            "A stopped engine: gt never starts one by itself, from a hook, or in a session that cannot\n"
            "ask. With nothing set up to start here, a stopped engine is one line (`no_engine`) and\n"
            "Claude answers from the vault. When a `local: yes` engine on THIS machine has a known start\n"
            "command (its gt-farm engine service record, or an executable in the table's `start`\n"
            "column) the result is `engine_stopped`, and gt-query asks you once per session: start it\n"
            "now, not now, or don't ask again (sets vault_answers_start never). Only on start it now\n"
            "does Claude run that command, wait at most 180 s for the engine, and ask it once more."),
        "plain": {
            "intro": (
                "When you ask Claude what your notes say, it normally reads the pages itself, and every "
                "page it reads fills the conversation. With this on, a model running on your own "
                "network reads them instead and hands back a short answer. Each line it quotes is "
                "checked against the page, and Claude steps in whenever the answer is doubtful."),
            "options": {
                "off": {"summary": "Claude reads the pages itself (the default)."},
                "local-first": {
                    "summary": "Your own engine answers first; Claude reads pages only if it must.",
                    "who": "Anyone who asks their notes questions often and has a model running on their own network.",
                    "without_asking": "Send the matching passages of your notes to your own engine, and show you its answer with quoted sources.",
                    "still_asks": "Nothing extra: when the engine is unsure, or a quote cannot be found, Claude answers as it always did.",
                    "example": "You ask what was decided about the pricing page and get two sentences and the exact lines they come from, without the pages entering the conversation.",
                    "trade_off": "Saves conversation space and allowance, at the price of some seconds while your engine reads; the answer's wording is the engine's, though its quotes are checked."},
            },
            "recommended": "off",
            "not_sure": "Leave it off. Turn it on once an engine is running and you have asked it a few questions you can check.",
            "change_later": "Run /gt:gt-settings vault_answers <off|local-first> in Claude (or gt_settings.py set vault_answers <value>).",
        },
    },
    "vault_answers_start": {
        "default": "ask",
        "values": ["ask", "never"],
        "summary": "When your local engine is set up but stopped, gt-query may ask once to start it "
                   "(0.21.4).",
        "detail": (
            "ask    with vault_answers local-first, a `local: yes` engine on this machine that is not\n"
            "       running but has a known start command (gt-farm engine service record, or the\n"
            "       service table's `start` column) makes gt-query ask you, once per session, whether\n"
            "       to start it. It is started only if you say yes  (default)\n"
            "never  never ask; a stopped engine is the one-line `no_engine` and Claude answers from\n"
            "       the vault. Chosen by answering \"Don't ask again\"\n"
            "\n"
            "Nothing is ever started automatically, from a hook, or without the question."),
    },
    "next_step_hints": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "After a reply, show you one 'Next:' line naming the command to type next "
                   "(0.21.0; costs no tokens).",
        "detail": (
            "off     nothing is shown\n"
            "on      a Stop hook shows ONE line to you when a rule matches what just happened or\n"
            "        the vault state, for example:\n"
            "          Next: /gt:gt-close -- saves what this session learned and closes it (...)\n"
            "\n"
            "The rules: a write-back finished (/gt:gt-close), tasks were created\n"
            "(/gt:gt-list tasks mine), handoffs are open (/gt:gt-handle handoff), overdue p1 tasks\n"
            "(/gt:gt-handle task), a large session (/compact), calibration older than\n"
            "model_calibration_remind_days (/gt:gt-calibrate). At most one per reply, the same hint\n"
            "not again within 10 turns, nothing when no rule fits. It goes to you through the\n"
            "hook's systemMessage and never enters the model's context: no tokens, no model call.\n"
            "Every hint ends 'see it run: /gt:gt-help <command>' (request\n"
            "2026-10-08-next-step-and-prompt-hints, 0.21.0)."),
    },
    "prompt_hints": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "When your words describe something a gt command does, show you one 'Tip:' line "
                   "naming it (0.21.0; costs no tokens).",
        "detail": (
            "off     nothing is shown\n"
            "on      a UserPromptSubmit hook matches what you typed against the phrases each\n"
            "        skill lists and shows ONE line to you, for example:\n"
            "          Tip: /gt:gt-create task -- tracks this as a task in the project (...)\n"
            "\n"
            "'remind me to ...' (/gt:gt-create task), 'what's next' (/gt:gt-list tasks mine, or\n"
            "/gt:gt-next once it exists), 'hand this off' (/gt:gt-create handoff), 'we're done with\n"
            "this project' (/gt:gt-complete), 'how much have I used' (/gt-usage:gt-usage),\n"
            "'is everything healthy' (/gt:gt-doctor). Your prompt still goes to Claude unchanged;\n"
            "the tip is advice only. One per prompt, the same tip not again within 10 prompts, and\n"
            "a 0.2 s budget. It goes to you through systemMessage, so it costs no tokens\n"
            "(request 2026-10-08-next-step-and-prompt-hints, 0.21.0)."),
    },
    "model_calibration": {
        "default": "off",
        "values": ["off", "report"],
        "summary": "gt-optimize checks whether each agent stage runs on the right model and effort.",
        "detail": (
            "off     gt-optimize runs exactly as before and spends nothing extra  (default)\n"
            "report  gt-optimize adds a calibration pass: recent runs of each agent stage are\n"
            "        re-run one tier down, one tier up, one effort higher and one effort lower, a zero-context\n"
            "        deep-tier adjudicator judges the outputs, and each stage gets keep,\n"
            "        move-down, move-up, raise-effort or lower-effort with the evidence and the exact\n"
            "        gt_model_policy.py command. Nothing is applied.\n"
            "\n"
            "Spends allowance when on: the sample and the budget are the two settings below,\n"
            "and a pass whose estimate exceeds the budget refuses before running anything\n"
            "(gt_model_calibrate.py; request 2026-10-03-optimize-calibrates-agent-models, 0.21.0)."),
    },
    "model_calibration_sample": {
        "default": "3",
        "values": ["2", "3", "5", "10"],
        "summary": "Recorded runs sampled per agent stage by a calibration pass.",
        "detail": (
            "The newest runs whose prompt was kept; fewer than model_calibration_min_runs and the\n"
            "stage is reported\n"
            "as not calibrated. Each sample costs one run per neighbouring choice plus one\n"
            "adjudication."),
    },
    "model_calibration_budget": {
        "default": "2",
        "values": ["0.5", "1", "2", "5", "10", "25", "unlimited"],
        "summary": "Most a calibration pass may spend, in USD at list price (estimated first); "
                   "`unlimited` removes the dollar cap, never the weekly-allowance line.",
        "detail": (
            "The pass prices every run before it starts and refuses, running nothing, when\n"
            "the estimate exceeds this."),
    },
    "pipeline_keep_prompts": {
        "default": "on",
        "values": ["on", "off"],
        "summary": "Keep each pipeline agent's prompt beside its packet, on every route, so model "
                   "calibration has runs to sample (0.21.0).",
        "detail": (
            "on   the per-agent route keeps the prompt it gave each unit (packet --prompt-file),\n"
            "     as the workflow route always has: <run>/prompts/<stage>/<unit>.md in the vault's\n"
            "     pipeline spool  (default)\n"
            "off  the per-agent route keeps none (the workflow route still needs its prompt files)\n"
            "Only prompts gt rendered are kept; they already passed the intake scan."),
    },
    "pipeline_prompt_keep": {
        "default": "28d",
        "values": ["7d", "14d", "28d", "60d", "90d", "10", "20", "50", "100", "all"],
        "summary": "How long kept pipeline prompts are held: an age (28d by default), or a count per "
                   "stage, newest first (0.21.0).",
        "detail": (
            "Kept prompts feed model calibration (pipeline_keep_prompts). Each time a packet is\n"
            "recorded, the prompts that are out of the window are deleted from the pipeline spool:\n"
            "  28d (7d, 14d, 60d, 90d)  anything older than that goes. Whatever the age, at most 200\n"
            "                           per stage are kept, newest first  (28d is the default)\n"
            "  10 .. 100                the newest that many per stage, across all runs\n"
            "  all                      every one (the spool then grows without limit)\n"
            "A prompt whose unit has no packet yet is never deleted. Calibration spreads its samples\n"
            "across what is kept, so a longer window is a more representative sample."),
        "plain": {
            "intro": (
                "To judge whether gt's helper agents run on the right model, gt keeps the instructions it "
                "gave them for a while and later re-tests a few of them. This is how long it keeps them."),
            "options": {
                "7d": {"summary": "One week of history."},
                "14d": {"summary": "Two weeks of history."},
                "28d": {"summary": "Four weeks of history (the default); never more than 200 per kind of helper."},
                "60d": {"summary": "Two months of history; never more than 200 per kind of helper."},
                "90d": {"summary": "Three months of history; never more than 200 per kind of helper."},
                "10": {"summary": "The newest 10 per kind of helper, however old."},
                "20": {"summary": "The newest 20 per kind of helper, however old."},
                "50": {"summary": "The newest 50 per kind of helper, however old."},
                "100": {"summary": "The newest 100 per kind of helper, however old."},
                "all": {"summary": "Keep every one; the folder grows without limit."},
            },
            "recommended": "28d",
            "not_sure": "Leave it at 28d. A month of history gives a fair sample and the folder stays small.",
            "change_later": "Run /gt:gt-settings pipeline_prompt_keep <value> in Claude (or gt_settings.py set pipeline_prompt_keep <value>).",
        },
    },
    "model_calibration_max_weekly_pct": {
        "default": "90",
        "values": ["50", "70", "80", "90", "95", "100"],
        "summary": "A calibration pass will not start, and stops part-way, once the weekly "
                   "allowance is at or past this percent (0.21.0).",
        "detail": (
            "Read from gt-usage's newest allowance reading (statusline); with no reading in\n"
            "the last 6 hours the pass is not refused. A pass stopped part-way keeps the\n"
            "results it has; score them with gt_model_calibrate.py score <plan-dir>.\n"
            "With budget `unlimited`, an estimate over 5 USD also asks you at a terminal."),
    },
    "model_calibration_runner": {
        "default": 'claude -p --model {model} {effort_args} --no-session-persistence --strict-mcp-config --tools {tools} --allowedTools {tools} --settings \'{"disableAllHooks":true}\'',
        "values": None,
        "validate": "one command line containing {model}; no shell operators (; | & > < `  $()",
        "summary": "The command a calibration pass runs each candidate with, so effort is calibrated "
                   "too (0.21.0; set to empty for the Agent-tool route, which cannot set effort).",
        "detail": (
            "Given the prompt on stdin; {model}, {effort}, {effort_args} and {tools} are filled in.\n"
            "{tools} is the stage's own tool list (what its agent definition carries), so each\n"
            "candidate can read what the real agent reads.\n"
            "Shipped as the default:\n"
            "  claude -p --model {model} {effort_args} --no-session-persistence --strict-mcp-config --tools {tools} --allowedTools {tools} --settings '{\"disableAllHooks\":true}'\n"
            "Set it to empty (`set model_calibration_runner \"\"`) and the pass writes a plan and the skill spawns each unit with the\n"
            "Agent tool, which takes a model but no effort, so effort is not calibrated.\n"
            "A command that runs on your machine: a security setting -- with gt unlock on it needs\n"
            "a fresh confirmation, and an agent cannot change it."),
    },
    "model_calibration_min_runs": {
        "default": "3",
        "values": ["2", "3", "5", "10"],
        "summary": "Fewer recorded runs than this and an agent stage gets \"not enough runs\" "
                   "instead of a verdict (0.21.0).",
        "detail": (
            "Raise it for verdicts on more evidence; a stage below it is listed as not\n"
            "calibrated, with how many runs it has and how many it needs."),
    },
    "model_calibration_remind_days": {
        "default": "60",
        "values": ["0", "30", "60", "90"],
        "summary": "Days after which the report card suggests re-running calibration "
                   "(0 = never; 0.21.0).",
        "detail": (
            "Models change and so does your work: after this many days since the last pass, or\n"
            "when a newer model has shipped since, the report card adds one line suggesting\n"
            "/gt:gt-optimize with calibration. It never runs it."),
    },
    "component_updates": {
        "default": "report",
        "values": ["off", "report", "confirm", "auto"],
        "summary": "What to do when INSTALLED hooks/scripts differ from what is checked in.",
        "detail": (
            "off     nothing is checked\n"
            "report  print the drift, change nothing  (default)\n"
            "confirm print the drift and the exact command to apply it\n"
            "auto    apply stale/missing silently\n"
            "\n"
            "`auto` never overwrites a file where the INSTALLED copy is newer than the\n"
            "source, and never deletes one absent from the source. On 2026-08-29 the real\n"
            "drift ran that direction: a naive updater would have reverted the timestamp\n"
            "validator and deleted the claim guard. Note these files EXECUTE on every\n"
            "prompt and the plugin source sits in a cloud-synced folder, so `auto` means a\n"
            "sync from another machine can change what runs here."),
    },
    "version_check": {
        "default": "report",
        "values": ["off", "report"],
        "summary": "Check at session start whether a newer plugin version is checked in.",
        "detail": (
            "off     no checking\n"
            "report  name the newer version and how to install it  (default)\n"
            "\n"
            "`component_updates` asks whether the installed FILES match a given version.\n"
            "This asks whether that version is still the newest one available -- the axis\n"
            "the component check is blind along. On 2026-08-30 gt 0.6.0 was found\n"
            "installed with 0.9.4 checked in beside it since the day before, four hooks\n"
            "registered in settings.json pointing at files that had never been copied. A\n"
            "component check aimed at 0.6.0 reported clean the whole time.\n"
            "\n"
            "There is deliberately no `auto`. Installing a version rewrites hook\n"
            "registrations and prunes caches; doing that mid-session leaves the running\n"
            "session executing hooks that no longer match the ones on disk. An upgrade is\n"
            "a decision with a restart attached."),
    },
    "orphan_check": {
        "default": "report",
        "values": ["off", "report", "reap"],
        "summary": "Look for abandoned Claude WORKERS (background shells) at session start.",
        "detail": (
            "off     no checking\n"
            "report  list stalled workers and how to reap them  (default)\n"
            "reap    terminate stalled workers automatically\n"
            "\n"
            "OWNERSHIP is the first test (0.15.0). A shell with a live `claude` process\n"
            "above it belongs to that session: it is listed as information -- session id,\n"
            "claude pid, uptime, and `WAITING on: <what it polls>` for a poll loop -- and\n"
            "is never reaped, whatever its CPU says and even under `reap`. ORPHAN means no\n"
            "`claude` remains above it. THIS session's own workers are the exception to the\n"
            "quiet half: undeclared or idle ones are still raised, because they are yours to\n"
            "answer for.\n"
            "\n"
            "Only then does CPU decide, and for an orphan it decides alone: consumed across\n"
            "the whole process tree, not age and not whether someone wrote a note about it.\n"
            "On 2026-08-29 ten orphans were found alive across three sessions, the oldest at\n"
            "10 days 23 hours, every one having burned under 0.05 seconds of CPU. All ten\n"
            "would have passed a documentation check. A worker younger than five minutes is\n"
            "not judged at all -- it has not had time to accumulate any.\n"
            "\n"
            "A DECLARED worker that is stalled is reported more urgently, not less --\n"
            "someone was told work was happening and it is not. `reap` only ever kills\n"
            "stalled ORPHANS; one consuming CPU is never touched, and neither is one whose\n"
            "session is still alive."),
    },
    "push_check": {
        "default": "report",
        "values": ["off", "report"],
        "summary": "Check at session start whether the vault has commits not yet pushed.",
        "detail": (
            "off     no checking\n"
            "report  name the count, the age of the oldest, and the push command  (default)\n"
            "\n"
            "The vault is a git repo so its truth survives one disk and reaches the other\n"
            "machines. A commit that never leaves is not backed up, is invisible to a\n"
            "session on another host, and looks finished: gt-work reports success and the\n"
            "tree goes clean. On 2026-09-02 the vault was found 16 commits ahead of origin\n"
            "with the oldest dating back weeks. Nothing had failed -- every session had\n"
            "committed correctly, none had pushed, and no check asked.\n"
            "\n"
            "A branch with NO UPSTREAM is reported separately and more loudly. It cannot be\n"
            "ahead, so a naive count returns zero and reads as healthy, when in fact the\n"
            "commits have nowhere to go at all.\n"
            "\n"
            "There is deliberately no `auto`. Pushing is outward-facing: it publishes to a\n"
            "remote others read, it can be rejected, and an unpushed commit is sometimes\n"
            "correct -- work held back on purpose. A push that surprises its author is\n"
            "worse than a delay that annoys them."),
    },
    "surface": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "At session start, show MUST DO deadlines, new handoffs and pre-compaction state.",
        "detail": (
            "off  nothing is surfaced\n"
            "on   every session: overdue and near items from <vault>/deadlines.md, counted\n"
            "     down live; once each: handoffs under a week old and state files gt_state\n"
            "     wrote before a compaction; and a count of open tasks citing a handoff  (default)\n"
            "\n"
            "Until 0.17.2 gt wrote handoffs, state files and handoff tasks and NOTHING at\n"
            "session start read any of them, so each reached the next session only if\n"
            "someone thought to look. Two credential rotations sat 15 days overdue at the\n"
            "top priority that way (2026-09-28): priority is a sort order, not an alarm.\n"
            "This is the alarm; the task stays the record. It never writes to the vault."),
    },
    "daily_comms_content": {
        "default": "follow",
        "values": ["follow", "off"],
        "summary": "Whether THIS machine may put email and Teams information into the daily note: follow the vault's policy, or force it off here.",
        "detail": (
            "follow  use the vault-wide policy  (default)\n"
            "off     never on this machine, whatever the vault says -- e.g. a work machine\n"
            "\n"
            "The policy itself lives in the shared vault and is OFF by default:\n"
            "  gt_daily.py --vault <vault> --comms-content on|off\n"
            "A machine can only tighten it, never loosen it: the vault is shared, so mail or\n"
            "chat content written on one machine is readable from every other -- including a\n"
            "work machine whose employer does not want such content anywhere Claude can read\n"
            "(owner, 2026-09-30). While off, gt_daily makes no room for a --comms section,\n"
            "offers it in no handoff, and if one still holds content a NOTE says so -- it never\n"
            "deletes another tool's writing."),
    },
    "daily_finalize": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Whether the nightly daily-note job writes a finished day's note in its final form, with the comments removed.",
        "detail": (
            "off  finished notes keep their template comments and gt_daily markers\n"
            "on   the first run on a later day finalizes the last 7 days' notes  (default)\n"
            "\n"
            "While a day is in use its note keeps the template's guidance comments and the\n"
            "markers gt_daily writes its blocks between. Once the day is over nothing\n"
            "rewrites those blocks, so the final form drops every comment (the generated\n"
            "content stays, as plain text), the empty `-` and `- [ ]` placeholders and the\n"
            "template headings left empty, and marks the note `gt_daily: final` so no later\n"
            "run writes it again. Your own lines are kept exactly -- an open `- [ ]` under\n"
            "Noticed included, which /gt:gt-review sweeps. Today's note is never touched.\n"
            "\n"
            "Older notes, or every past note at once:\n"
            "  gt_daily.py finalize --vault <vault> --all-past --dry-run\n"
            "which runs whatever this setting says, because you asked (owner, 2026-10-14)."),
    },
    "release_announce": {
        "default": "off",
        "values": ["off", "draft", "post"],
        "summary": "What dev/publish.sh does about the release's Discussions announcement: warn, write a draft, or post it.",
        "detail": (
            "off    warn that the release is unannounced, as before  (default)\n"
            "draft  write the announcement to a file and print its path; a person posts it\n"
            "post   create the Discussion in the repo's Announcements category\n"
            "\n"
            "One post covers every release no Discussion names yet, built from the CHANGELOG.\n"
            "It passes the same scrub as a release (employer/host terms, home paths, IP\n"
            "addresses, credential scan) first; a hit posts nothing and leaves the draft.\n"
            "Announcing never blocks a release -- the release is published by then\n"
            "(owner, 2026-09-30)."),
    },
    "agent_specialization": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Whether ingest and validation skills hand their work to a job-typed specialist agent.",
        "detail": (
            "off  every skill runs inline\n"
            "on   a skill with a stage x kind spec (extract, classify, reconcile, draft,\n"
            "     verify, ... x code, docs, tool, session, wiki -- 0.18.1) spawns a specialist\n"
            "     agent with that spec applied; its full output\n"
            "     lands in the spool and the session sees a summary  (default, 0.21.0)\n"
            "\n"
            "Independent of skeptic_pass: this does not switch the gt-work skeptic on or off.\n"
            "A job type with no spec runs inline with a notice. Specs are data:\n"
            "gt_agent_spec.py list | validate <spec>.\n"
            "\n"
            "gt-ingest is the exception (0.21.0): with this off it still uses specialist agents\n"
            "for the run, as a per-run override that never writes this setting -- see\n"
            "ingest_specialists, which switches that off."),
    },
    "skeptic_pass": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Whether /gt:gt-work runs a skeptic agent over the session's findings before they land.",
        "detail": (
            "on   a zero-context agent reads the research entries about to be written and\n"
            "     flags unverified or overclaimed figures first; nothing is dropped, the\n"
            "     session decides  (default since 0.21.0, owner 2026-10-08)\n"
            "off  write-back as before: no skeptic pass\n"
            "\n"
            "Independent of agent_specialization (0.18.1): this alone turns the skeptic on,\n"
            "and does not hand ingest or validation to specialist agents. What is shown is\n"
            "capped by skeptic_max_flags; what the user does with each flag is recorded when\n"
            "skeptic_record_outcomes is on."),
    },
    "skeptic_max_flags": {
        "default": "7",
        "values": ["3", "5", "7", "10", "15", "all"],
        "summary": "Most skeptic flags shown to the user at write-back; the rest are one command away (0.21.0).",
        "detail": (
            "The top N by severity: contradictions first, then overclaimed and\n"
            "unsupported-number, then scope, stale, unverified. The rest are kept, not dropped:\n"
            "gt_skeptic.py rank <record> --all lists every flag. `all` shows everything.\n"
            "(owner, 2026-10-08)"),
    },
    "skeptic_record_outcomes": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Record what the user does with each skeptic flag (fix, keep or drop), so acceptance rates can be computed (0.21.0).",
        "detail": (
            "on   /gt:gt-work appends one small record per flag the user decided on to the\n"
            "     vault's skeptic spool (the entry's title, the kind of flag and the decision), and\n"
            "     gt_skeptic.py outcomes reads them back as acceptance rates per kind  (default)\n"
            "off  nothing is recorded\n"
            "(owner, 2026-10-08)"),
    },
    "findings_calibration": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Whether the calibrate pass (/gt:gt-calibrate) and write-back check that each finding's verification label is backed by the evidence it carries (0.21.0).",
        "detail": (
            "on   /gt:gt-calibrate also re-grades recorded findings (research.md and memory):\n"
            "     an observed symptom is told apart from an inferred mechanism, no finding is\n"
            "     calibrated above `unverified` without attached evidence (a command and its\n"
            "     output, a file and line, a measurement, or the user's statement), and an\n"
            "     overstated finding is reported. write-back runs the same check on what it is\n"
            "     about to land  (default)\n"
            "off  neither runs\n"
            "\n"
            "Reporting writes nothing and spends nothing (no model call). A re-label is applied\n"
            "only on the owner's yes, as a new entry through the write queue; the recorded\n"
            "finding is never rewritten (gt_model_calibrate.py findings | relabel; request\n"
            "2026-10-08-calibrate-verification-state-of-findings)."),
    },
    "ingest_specialists": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Whether /gt:gt-ingest uses specialist agents for the run even when agent_specialization is off (0.21.0).",
        "detail": (
            "on   when agent_specialization is off, a gt-ingest run behaves as if it were on:\n"
            "     stages with a stage x kind spec go to specialist agents, the rest run inline.\n"
            "     This is a per-run override; the stored agent_specialization is never changed\n"
            "     and gt-validate, gt-promote and gt-work still follow it  (default)\n"
            "off  gt-ingest follows agent_specialization like every other skill\n"
            "\n"
            "At the end of every ingest the savings are printed: how many tokens of source\n"
            "material the agents kept out of the session (estimated), and recorded in the\n"
            "savings ledger. (owner, 2026-10-08)"),
    },
    "closeout_later_days": {
        "default": "30",
        "values": None,
        "validate": "a whole number of days, 1 to 365",
        "summary": "How many days a close-out `later` answer defers the question when no date is given (0.21.0).",
        "detail": (
            "A whole number of days, 1 to 365. `gt_closeout.py answer <slug> later` with no\n"
            "date, and `--until` left out, defers that far from today; before 0.21.0 this was\n"
            "a fixed 14. The report card shows one summary line while any deferral is active."),
    },
    "closeout_limit": {
        "default": "3",
        "values": None,
        "validate": "a whole number, 1 to 100, or all",
        "summary": "How many finished-looking projects one session close asks about (0.21.0).",
        "detail": (
            "A whole number, 1 to 100, or all. At /compact and session end the report card\n"
            "names each project the close-out probe thinks may be finished; with this set it\n"
            "names at most that many -- the projects this session wrote to first -- and one\n"
            "line counts the rest. A project not named is not recorded as asked, so it comes\n"
            "up at a later close. all is the behaviour before 0.21.0: every project, every\n"
            "close (owner, 2026-10-10: \"limit the number of items to close at the end of a\n"
            "session\")."),
    },
    "handoff_surface": {
        "default": "any",
        "values": ["any", "project", "manual"],
        "summary": "Where a handoff that has not been handled is shown.",
        "detail": (
            "any      every session start, whatever project is opened  (default)\n"
            "project  only when /gt:gt-open opens the handoff's own project\n"
            "manual   only when you run /gt:gt-handle handoff\n"
            "\n"
            "A handoff keeps being shown until it is handled (marked, or every task citing\n"
            "it closed) or deferred to a date. It is shown as one line -- path, project, age,\n"
            "open items -- never its body, so being told costs no project context; handling\n"
            "it is /gt:gt-handle handoff. `project` needs /gt:gt-open: a session that never\n"
            "opens the project never sees it, which is why `any` is the default (owner,\n"
            "2026-09-28)."),
    },
    "task_surface": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "At session start, one line counting p:: 1 tasks waiting on you.",
        "detail": (
            "off  nothing\n"
            "on   one line: p:: 1 tasks waiting on you, how many overdue, how many open over\n"
            "     a week, and the commands to list and work them  (default)\n"
            "\n"
            "A count, never the tasks: being told must cost no project context. Tasks deferred\n"
            "to a later date (gt_task.py defer) are not counted until that date. Counted by\n"
            "the vault's gt_task.py, which parses with the TASKS.md rollup's own rules."),
    },
    # `watch` and `closeout_check` (and `report_card`, below) moved out in 0.15.0: the watch
    # and report-card modules declare them in module.json and they register from there
    # while the module is installed. Their explanations moved with them (`detail`).
    "test_gate": {
        "default": "auto",
        "values": ["off", "warn", "auto", "block"],
        "summary": "Refuse a `git commit` of code whose tests have not been seen to pass.",
        "detail": (
            "off    commit whatever you like; the Core rule is not injected either\n"
            "warn   allow the commit, but say the tests were not seen to pass\n"
            "auto   block when the repo HAS a discoverable test command, warn when it\n"
            "       does not  (default)\n"
            "block  block regardless -- a repo with no tests cannot commit code\n"
            "\n"
            "Enforces core_test_before_commit through a PreToolUse guard. Evidence is a\n"
            "receipt: tests/run.sh and dev/release-check.sh write one when they pass, any\n"
            "project can write one with `gt_test_receipt.py record --ok`, and editing a file\n"
            "after a run invalidates the receipt for that file automatically.\n"
            "\n"
            "`auto` exists because a gate that fires where it cannot be satisfied is a gate\n"
            "people switch off for everything. A repo with no test entry point is not asked\n"
            "to have one; a repo that has one is held to it.\n"
            "\n"
            "Never blocked: docs-only commits, a repo containing `.gt-no-test-gate`, a\n"
            "command run with GT_TEST_GATE=off, and anything the guard cannot parse.\n"
            "\n"
            "On 2026-09-12 a release was committed and pushed with a stale MANIFEST.json.\n"
            "The gate that catches exactly that existed and had been run before the last few\n"
            "edits rather than after. The discipline was not the problem; it had no\n"
            "mechanism."),
    },
    "install_guard": {
        "default": "warn",
        "values": ["off", "warn", "block"],
        "summary": "Scan what a shell command is about to install before it runs.",
        "detail": (
            "off    do not check\n"
            "warn   serious findings, a timeout or an incomplete scan ask; other findings\n"
            "       are shown as notes  (default)\n"
            "block  serious findings are refused; the rest as warn\n"
            "\n"
            "Before a Bash or PowerShell command runs git clone, gh repo clone, npx/bunx/uvx,\n"
            "pip or npm install, uv tool install, claude mcp add or a download piped to a\n"
            "shell, gt fetches what it would install into a private temp dir (a hardened\n"
            "shallow clone, or the registry archive) WITHOUT running any of it and scans it\n"
            "with gt_intake_scan. Serious: a download piped to a shell, exec of fetched or\n"
            "decoded data, a reverse shell, an install hook that fetches, prompt injection.\n"
            "Credential-shaped strings are notes only: a key inside someone else's library is\n"
            "no threat to you, and counting them stopped 8 of 10 clean popular libraries in\n"
            "testing (2026-10-17). A clean scan prints nothing. A one-off exception is a\n"
            "/gt:gt-grant. Measured: about 8 real firings a week, a clone and scan about 3 s.\n"
            "trust-network auto-allows curl and package installs only while this is on."
        ),
    },
    "intake_cve_lookup": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "Let the intake scan ask the public OSV database whether pinned dependency versions have known advisories.",
        "detail": (
            "off  nothing leaves this machine from a scan  (default)\n"
            "on   gt_intake_scan --cve-lookup (passed by gt-ingest, or by you) sends the package\n"
            "     name, ecosystem and exact version of each pinned dependency, and nothing else,\n"
            "     to https://api.osv.dev (PyPI, npm, Go, crates.io). Only runtime pins with a known\n"
            "     advisory are called actionable; dev, test and example pins are counted only.\n"
            "\n"
            "What leaves: package name, ecosystem and version, plus what any HTTPS request carries\n"
            "(your public IP, TLS). Not sent: your name, the project or repo name, paths, file\n"
            "names, manifest text, other findings, the vault, credentials. Names are public-looking,\n"
            "not guaranteed public: gt skips every package of an ecosystem when the tree configures\n"
            "a private index or registry, skips Go modules outside a short list of public hosts and\n"
            "any long or odd name, but it cannot know whether an unconfigured name is internal.\n"
            "\n"
            "It never runs under lockdown strict (the level that adds no rules), only against your real\n"
            "~/.claude/vault-config.json, never from the install guard, and never changes an exit\n"
            "code or a verdict: offline or slow just means no advisory line, and that is not a pass\n"
            "for dependencies. Turning it on needs you at a real terminal (and the settings\n"
            "step-up when gt unlock is on): a Claude session's shell cannot. Turning it off is\n"
            "open to anyone. gt_intake_scan.py reads it (gt_settings.get('intake_cve_lookup'))."),
    },
    "scope_gate": {
        "default": "warn",
        "values": ["off", "warn", "block"],
        "summary": "Check a commit against the scope contract in the approved plan.",
        "detail": (
            "off    do not check\n"
            "warn   print every change outside the plan's scope contract; the commit goes\n"
            "       ahead  (default)\n"
            "block  refuse the commit while a deviation has no written reason\n"
            "\n"
            "The contract is the `scope:` block /gt:gt-plan writes: the branch it applies\n"
            "to, the files allowed to change, generated files and the new dependencies\n"
            "allowed. /gt:gt-allin-commit compares the staged files and the direct\n"
            "dependencies in package.json, requirements files, pyproject.toml, go.mod and\n"
            "Cargo.toml with it (gt_scope.py check). Plan files, docs and the tests of an\n"
            "allowed file are allowed without being listed. A deviation with a line in the\n"
            "plan's `## Deviations` section (why it was needed, which simpler alternative\n"
            "was rejected) is justified and never refused; one without is unjustified.\n"
            "\n"
            "Not applicable, and never refused: a repository with no plan, a draft plan, a\n"
            "plan with no scope block or a plan for another branch. --allow-findings does\n"
            "not accept an unjustified deviation under block; the fix is the Deviations\n"
            "line. Whether an abstraction was necessary stays your call.\n"
            "\n"
            "A security setting: with gt unlock on, changing it needs a fresh confirmation,\n"
            "so a session cannot switch off the contract it is held to."),
    },
    "parallel_work": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Run divisible work in parallel instead of one unit at a time.",
        "detail": (
            "off  everything runs serially, and the Core rule asking for parallelism is\n"
            "     NOT injected -- a rule the user has switched off must stop being\n"
            "     asserted, or the setting is decoration\n"
            "on   independent units run concurrently, up to `parallel_max`  (default)\n"
            "\n"
            "This is the switch behind the Core rule core_parallel_when_beneficial, and it\n"
            "reaches two places: the rule injected into every turn, and the default worker\n"
            "count of the test runner (tests/prun.py).\n"
            "\n"
            "The serial default was never a decision. A loop, a sweep over 43 projects and\n"
            "a test suite all run on one core unless someone says otherwise, and nothing\n"
            "reports the waste -- the work completes, correctly, slowly, and its output is\n"
            "identical to the fast version. Measured here on 2026-09-12: the 672-test suite\n"
            "took 509s serial and 108s parallel, 4.7x, with CPU going from roughly one core\n"
            "to 404%.\n"
            "\n"
            "`off` is for when a machine is busy with something else, or when a parallel run\n"
            "is producing a failure a serial run does not -- that difference is a finding\n"
            "worth keeping, which is why the serial path stays supported rather than being\n"
            "removed as dead weight."),
    },
    "model_provider": {
        "default": "anthropic",
        "values": ["anthropic", "chatgpt", "openai", "gemini", "local", "other"],
        "validate": "anthropic | chatgpt | openai | gemini | local | other",
        "summary": "Whose models you use: Anthropic, ChatGPT plan, OpenAI, Gemini or another provider (0.23.0).",
        "detail": (
            "anthropic  Claude models, straight from Anthropic or through your company's gateway  (default)\n"
            "chatgpt    OpenAI models on your ChatGPT plan (sign-in, no API key), through gt-ai-translator\n"
            "openai     OpenAI models; Claude Code needs the gt-ai-translator to talk to them\n"
            "gemini     Gemini models; the translator is needed here too\n"
            "local      an engine of yours on this machine, named in main_model, through gt-ai-translator\n"
            "other      anything else; the translator can be set up for it\n"
            "\n"
            "Not sure? Run gt_model_route.py detect: it reads how this machine already reaches its models and\n"
            "names the provider. Setup asks this next to the model size and, for anything but anthropic,\n"
            "turns on gt-ai-translator. Nothing is sent to the provider by choosing it."),
    },
    "model_proxy_url": {
        "default": "",
        "values": None,
        "validate": "an http or https address with no user name or password in it, or empty for none",
        "summary": "The address of the proxy or gateway your models are reached through; empty means direct (0.23.0).",
        "detail": (
            "(empty)  Claude Code goes straight to its provider  (default)\n"
            "URL      claude starts with this address as its model base URL, for sessions gt starts\n"
            "         (the gt window and the provider picker). It never carries a user name or a password;\n"
            "         keys stay in the key store. gt writes nothing into ~/.claude/settings.json for this.\n"
            "\n"
            "Not sure what yours is? Run gt_model_route.py detect, or ask Claude to find it with\n"
            "gt_model_route.py find-sheet. A company usually gives one address for Claude."),
    },
    "main_model": {
        "default": "",
        "values": None,
        "validate": "a model name your provider serves, or empty for the provider's own default",
        "summary": "The model a non-Anthropic provider starts on; empty means that provider's default (0.23.0).",
        "detail": (
            "(empty)  the provider's own default model  (default)\n"
            "NAME     gt_claude.py starts on this model. Used only when model_provider is chatgpt, openai, gemini or\n"
            "         local; with local it is the engine's name in your farm services table.\n"
            "         local has no default engine: empty stops the start.\n"
            "         A name the provider does not serve stops the start; gt never picks another one for you.\n"
            "         Changed only at a terminal. Setup never asks you to type it."),
    },
    "farm_lotr_route": {
        "default": "",
        "values": None,
        "validate": "empty, or ROW=CONNECTION pairs separated by commas, with no repeated row",
        "summary": "Route signed hosted farm text rows through matching LOTR gateway connections instead of direct.",
        "detail": (
            "(empty)  Every signed hosted farm engine row is sent direct, as before  (default)\n"
            "ROW=CONNECTION[,ROW=CONNECTION]  The farm broker sends each named signed hosted row's request\n"
            "         through that LOTR gateway connection (the daemon on this machine) instead of direct,\n"
            "         only when LOTR's pinned address exactly matches the row's signed address; otherwise\n"
            "         nothing is sent. It never falls back to direct on its own. Openai-chat text rows only.\n"
            "         Every other check of a farm send applies unchanged. A reply LOTR withholds is reported\n"
            "         as reply_withheld; the job may be sent again on the direct route with\n"
            "         gt_farm_broker.py submit REF --class CLASS --direct.\n"
            "         A value that cannot be read stops hosted sends. Set none to clear it."),
    },
    "dart.pick_mode": {
        "default": "balanced",
        "values": None,
        "validate": "MODE, or comma-separated MODE and CLASS=MODE entries; empty values and empty items are invalid",
        "summary": "How Dart chooses among engines that pass the configured filters.",
        "detail": (
            "balanced (default): the ladder, shared among comparable engines; cheapest: least cost per passed job "
            "above the quality bar, no sharing; best: highest quality, price only breaks ties; spread: turns by "
            "remaining headroom across every engine above the bar; fastest: shortest time per passed job, with "
            "balanced when the ledger has no timing. CLASS=MODE overrides one task class (for example "
            "balanced,agent-code=cheapest). No mode lifts a filter (privacy, data level, quality bar, budget)."),
    },
    "dart.job_calls": {
        "default": "100",
        "values": None,
        "validate": "a whole number of model calls, 1 to 1000",
        "summary": "The most model calls one ordinary Dart job may make (locked: only you can raise it).",
        "detail": (
            "A job that keeps failing stops here, so it cannot loop and spend money. The farm refuses the next call\n"
            "as job_exhausted. 100 by default; a value that cannot be read counts as 100. It applies to a job already\n"
            "running. A multi-step job uses dart.agent_job_calls instead.\n"
            "Locked: raising it takes a person at a terminal; lowering it works from anywhere."),
    },
    "dart.agent_job_calls": {
        "default": "350",
        "values": None,
        "validate": "a whole number of model calls, 1 to 1000",
        "summary": "The most model calls one multi-step (tool run) Dart job may make (locked: only you can raise it).",
        "detail": (
            "A multi-step job takes one call for every turn of its tool run, so it needs more than an ordinary job\n"
            "(dart.job_calls). It counts as multi-step once a turn of a tool run has taken a call; all of its calls\n"
            "then count against this number. 350 by default; a value that cannot be read counts as 350.\n"
            "Locked: raising it takes a person at a terminal; lowering it works from anywhere."),
    },
    "parallel_max": {
        "default": "auto",
        "values": None,
        "validate": "auto, or a positive integer number of workers",
        "summary": "Ceiling on concurrent workers. `auto` = as many as the machine allows.",
        "detail": (
            "auto  as many as this MACHINE allows -- the ceilings are measured at install\n"
            "      and again at every upgrade, and stored as `parallel_profile`: cores for\n"
            "      CPU-bound work, 2x cores (bounded by memory) for I/O-bound work, which\n"
            "      is what the tools here mostly do  (default)\n"
            "N     never more than N workers at once, whatever the work\n"
            "\n"
            "`auto` is deliberately not a number YOU have to choose. It resolves through\n"
            "`parallel_profile`, which install.sh measures on this machine and re-measures on\n"
            "every upgrade -- so a new machine or a RAM change is picked up without anyone\n"
            "editing a config, and nothing in the source pretends to know your hardware.\n"
            "Run `gt_settings.py detect-machine --write` to re-measure by hand, or\n"
            "`detect-machine` alone to see what would be measured. Your OWN setting is never\n"
            "overwritten by that: the profile records the hardware, this setting records what\n"
            "you will allow.\n"
            "\n"
            "Set a number when the machine has to stay responsive for something else, or\n"
            "when a remote end is rate-limited. `1` is not the same as parallel_work=off:\n"
            "one worker still runs through the parallel path, so it does not tell you\n"
            "whether the parallel path is what broke a test. Use `off` for that."),
    },
    "brief_absence_days": {
        "default": "7",
        "values": ["off", "3", "7", "14", "30"],
        "summary": "How long away from a project before /gt:gt-open leads with a generated catch-up brief.",
        "detail": (
            "N    when a project has not been opened on this machine for N days, gt-open\n"
            "     starts with one generated paragraph (150 words at most): commits since\n"
            "     the last open, the newest research entry, the oldest open p::1 task and\n"
            "     anything waiting on you. Then it reads the files as usual.  (default 7)\n"
            "off  never on its own; `/gt:gt-open <slug> --brief` still asks for one\n"
            "\n"
            "The brief is assembled from git and structured fields (gt_catchup.py), never a\n"
            "summary of prose, and is labelled as generated. A project with no commits\n"
            "while you were away gets none (0.18.1)."),
    },
    "foreign_checkout_guard": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Deny git commit/push inside a checkout you declared as another machine's.",
        "detail": (
            "on   a `git commit` or `git push` whose directory is inside a path listed in\n"
            "     `foreign_checkouts` in ~/.claude/vault-config.json is denied, naming the\n"
            "     checkout and the supported route. Read-only git and file writes are\n"
            "     untouched. With nothing declared it denies nothing.  (default)\n"
            "off  no check\n"
            "\n"
            "Ownership is DECLARED, never guessed from a path, remote or credential:\n"
            "  python3 ~/.claude/golden-thread/hooks/guard_foreign_checkout.py add <path> \\\n"
            "      [--label 'the build machine'] [--route 'run copygt.sh there']\n"
            "  ... list | remove <path>\n"
            "One-off exception, visible in the transcript: GT_FOREIGN_CHECKOUT=allow git push\n"
            "\n"
            "Why: 2026-09-11 a session committed a release into another machine's checkout\n"
            "and started rewriting its remote URL to get the push through (0.18.1)."),
    },
    "command_blocklist": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Refuse six never-run shell commands (rm -rf of / or home, mkfs, dd to a device, a fork bomb, reboot and kin, curl | sh).",
        "detail": (
            "on   a Bash command on the list below is refused, with the reason; gt does not edit\n"
            "     or strip it and has no override for one command  (default)\n"
            "off  no check\n"
            "\n"
            "The list is short and does not grow:\n"
            "  rm-root-home   rm -r (any flag order, --recursive) of /, /*, ~, ~/*, $HOME, ${HOME}\n"
            "  mkfs           mkfs and mkfs.<type>\n"
            "  dd-device      dd of=/dev/<disk>  (not /dev/null, /dev/zero and the like)\n"
            "  fork-bomb      a function that pipes itself into itself in the background\n"
            "  power          reboot, shutdown, poweroff, halt\n"
            "  pipe-to-shell  curl or wget piped to sh, bash, zsh, dash or ksh\n"
            "It looks through sudo, doas, env, nohup, time, nice, command, exec, NAME=value words and a\n"
            "path before the program. `echo reboot`, `rm -rf ./build`, `rm -rf /tmp/x`, `dd of=file.img`\n"
            "and `curl url > file.sh` are not refused.\n"
            "\n"
            "WHAT IT DOES NOT CATCH. It matches the text of the command, so it is a speed bump against a\n"
            "careless command, not a boundary. It does not see a variable (d=/; rm -rf $d), a\n"
            "substitution, a script run later (bash clean.sh, make), another language\n"
            "(python3 -c 'shutil.rmtree(...)'), another runner (sh -c, xargs, find -delete) or a pipe\n"
            "from anything but curl and wget. The boundary is the sandbox (sandbox_mode).\n"
            "\n"
            "Done as a PreToolUse hook (gt_command_blocklist.py), not as permissions.deny rules: a rule's\n"
            "* matches any text, so it cannot tell rm -rf /* from rm -rf /tmp/x, cannot hold a fork bomb\n"
            "or a pipe, and cannot say why it refused. A /gt:gt-grant or a lockdown level (allow rules)\n"
            "does not lift it. Not verified against the Claude Code docs: that a hook's deny also holds\n"
            "in bypassPermissions mode (the docs say so only for permission rules).\n"
            "\n"
            "A security setting: turning it off from a session needs a person at a terminal (with gt\n"
            "unlock on, a fresh confirmation), like protected_paths."),
    },
    "protected_paths": {
        "default": "ask",
        "values": ["off", "ask"],
        "summary": "Prompt before Write/Edit to core-rules, global-memory, local packs, gt hooks or settings.json; refuse overwriting a Source or writing farm-ladder.tsv.",
        "detail": (
            "ask  a Write or Edit to the vault's core-rules/, global-memory/ or\n"
            "     Projects/golden-thread/packs/, to ~/.claude/golden-thread/, or to\n"
            "     ~/.claude/settings.json always shows the permission prompt, whatever the\n"
            "     permission mode; overwriting or editing an EXISTING file under Sources/\n"
            "     is refused -- supersede it with a new file instead. Creating a new Source\n"
            "     is unaffected. Writing the vault's farm-ladder.tsv (Write/Edit, or a redirect,\n"
            "     tee, -i edit, copy, move or remove naming it) is refused: it caps what the farm\n"
            "     sends to hosted engines, so you edit it yourself, in an editor (0.23.0). git,\n"
            "     find -delete and scripts are not seen (SECURITY.md).  (default)\n"
            "off  no check\n"
            "\n"
            "These paths load into every session of every project (core-rules,\n"
            "global-memory), enforce everything else (the hooks and settings.json), decide\n"
            "what every scan checks (packs/, added 0.16.0 -- local packs outrank both core\n"
            "and contributed definitions and are not checked by anyone else), or are\n"
            "immutable by convention (Sources). Until 0.12.9 nothing but skill prose kept a\n"
            "session from writing them. `ask` does not block legitimate work -- promoting a\n"
            "fact to global-memory still works -- it makes a person see it happen.\n"
            "\n"
            "Covers the Write, Edit, MultiEdit and NotebookEdit tools. It does NOT see a\n"
            "shell command that writes the same file (cp, sed -i, a script); gt's own vault\n"
            "tools are covered by guard_vault_writes instead."),
    },
    "addon_writes": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Prompt before Write/Edit to skills, non-gt plugins, ~/.claude.json, .mcp.json or ~/.codex.",
        "detail": (
            "on   a Write or Edit to ~/.claude/skills/, <project>/.claude/skills/,\n"
            "     ~/.claude/plugins/ (except gt's own plugin copies and data dirs),\n"
            "     ~/.claude.json, <project>/.mcp.json or ~/.codex/ always shows the\n"
            "     permission prompt, whatever the permission mode  (default)\n"
            "off  no check for these areas\n"
            "\n"
            "What is written there is a skill, plugin or MCP server definition: it runs\n"
            "or is loaded by every later session, so a session could plant one with no\n"
            "prompt. gt's own plugin directories never ask here, so gt's updates are\n"
            "unaffected. Part of guard_protected_paths: protected_paths=off turns this\n"
            "off too. Covers the Write, Edit, MultiEdit and NotebookEdit tools; a shell\n"
            "command writing the same file is not seen.\n"
            "\n"
            "Why: tool vetting 2026-10-17 -- adding a skill, plugin or MCP server is how\n"
            "outside code gets in, and nothing asked. Measured cost: about 3 prompts a\n"
            "week, 0.2% of edits. A security setting: with gt unlock on, switching it off\n"
            "needs a fresh confirmation."),
    },
    "allow_home_session": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "Let a Claude Code session run in your home folder (which holds your keys and settings); off refuses every tool call there.",
        "detail": (
            "off  every tool call is refused in a session whose project folder is your home\n"
            "     folder, or a folder that contains ~/.claude (/Users, /, a symlink to your\n"
            "     home); start Claude Code in a project folder instead  (default)\n"
            "on   such a session runs like any other\n"
            "\n"
            "A session started in ~ has your keys and settings under its working folder, so\n"
            "everything it can read or write is in reach. The check reads the session's\n"
            "project folder (CLAUDE_PROJECT_DIR, else the hook's cwd), so a project that\n"
            "merely runs `cd ~` is not refused. A project folder INSIDE your home that does\n"
            "not contain ~/.claude (every normal project) is never refused, and the check\n"
            "lets everything through on any error or missing field. It is carried by\n"
            "guard_protected_paths and is NOT switched off by protected_paths=off. Turning it\n"
            "on needs you at a real terminal (and the settings step-up when gt unlock is on):\n"
            "a Claude session's shell cannot, and a session in the home folder cannot run any\n"
            "command to try. Turning it off is open to anyone.\n"
            "\n"
            "Why: owner decision 2026-11-21 -- a session started in ~ is the case design 39's\n"
            "strike-3 problem came from. BREAKING by default: a session you used to start in\n"
            "~ now refuses until you move to a project folder or turn this on."),
    },
    "rules_set": {
        "default": "full",
        "values": ["full", "lite"],
        "summary": "Which Core rules gt injects every turn: all ten, or the four a new user needs.",
        "detail": (
            "full  all ten Core rules every turn, and the Stop hook holds a reply to the timestamp\n"
            "      rule and the secrets rule  (default)\n"
            "lite  four rules: no write to a vault another live session has claimed, no secret value in the session,\n"
            "      tests before a commit, and a label on every derived figure. No timestamp rule and\n"
            "      no timestamp check; the secrets check stays. The text is under 200 tokens.\n"
            "\n"
            "The starter install (install.sh --starter) sets lite. Switch to full any time with\n"
            "`gt_settings.py set rules_set full`; the rule files in the vault are not changed."),
    },
    "profile": {
        "default": "full",
        "values": ["full", "starter"],
        "summary": "Which install this is: full, or the starter install for a person who is not a power user.",
        "detail": (
            "full     the install with every module and every question  (default)\n"
            "starter  core only, three questions, nothing at machine level (no scheduled job,\n"
            "         credential helper, sandbox entry or git hooks path), and the lite rule set\n"
            "\n"
            "The installer records `starter` when run as `install.sh --starter`. Changing it here\n"
            "changes nothing else: it is a label, so a later `install.sh --with NAME` or\n"
            "`gt_settings.py set rules_set full` is how a starter install grows."),
    },
    "queue_autodrain": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Apply queued vault writes at the end of a turn and at session start, without anyone running the drain.",
        "detail": (
            "on   a write queued through gt_write_queue.py is drained by the broker at the\n"
            "     next safe point: the end of the turn (Stop) or the start of the next\n"
            "     session (SessionStart), so it lands without a person running\n"
            "     `gt_broker.py drain`  (default)\n"
            "off  nothing drains the queue on its own; a request waits for a manual drain,\n"
            "     and session start names any that has waited more than a day\n"
            "\n"
            "The broker decides exactly as a manual drain does: a claimed file stays queued,\n"
            "a contradiction is escalated, a repeat is not written. Two drains at once apply\n"
            "each request once. Why: independent review 2026-10-24 -- a queued note that\n"
            "nobody drained was in neither the vault nor the log."),
    },
    "unlock": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "gt unlock: agents need your presence (TOTP + Touch ID / Windows Hello) for LOTR, secrets, publishing and gt's guards.",
        "detail": (
            "off  nothing is gated; every hook's path is unchanged  (default)\n"
            "on   the unlock authority (gt_unlockd.py) decides: LOTR connections, sealed and\n"
            "     brokered credentials, publish credentials, edits to gt's hooks/settings and\n"
            "     the security settings below need a grant, after you prove presence\n"
            "\n"
            "The source of truth is the unlock policy (~/.claude/golden-thread/unlock/policy.json,\n"
            "tightened by an administrator's floor), not vault-config.json: `set unlock on|off`\n"
            "runs `gt_unlock.py policy enable|disable`, which needs your enrolled factors.\n"
            "Enrol first: gt_unlock.py enroll touchid (macOS) / hello (Windows), then totp;\n"
            "with TOTP alone: enroll totp, then gt_unlock.py policy enable --factors totp.\n"
            "`gt_unlock.py status` names the next step.\n"
            "It is not anti-malware: something already running as you can wait for you to\n"
            "unlock. SECURITY.md says exactly what each level stops (0.20.1)."),
    },
    "lockdown": {
        "default": "trust-local",
        "values": ["strict", "trust-local", "trust-network", "insecure", "paranoid"],
        "summary": "How much Claude may run without asking: allow rules gt writes into "
                   "~/.claude/settings.json for the level you choose (0.20.5). paranoid is "
                   "strict plus the paranoid switch, never a stored level (0.21.0).",
        "detail": _lockdown_detail(),
        "plain": {
            "intro": (
                "Claude Code asks before it runs most commands or edits your files. This choice sets "
                "how much it may do WITHOUT asking. gt does it by adding allow rules (entries in "
                "Claude Code's settings that say \"this one is fine, do not ask\") for the level you "
                "pick. The levels change how many questions you get; they are not a wall around "
                "your computer."),
            "options": {
                "strict": {
                    "summary": "Claude asks before it runs a command or changes anything; only gt's own read tools run unasked.",
                    "who": "Anyone new to AI assistants, or working with data they cannot afford to expose.",
                    "without_asking": "What Claude Code already allows on its own, and gt's read tools: searching and reading the vault, reading and listing files (never credentials, keys or .env), and reading through LOTR.",
                    "still_asks": "Every shell command, every file edit, every web fetch, and every write or send.",
                    "example": "Claude wants to run the tests: it asks you each time.",
                    "trade_off": "The most control and the most prompts; a long task stops often for a yes.",
                },
                "trust-local": {
                    "summary": "Claude may look around, run your tests and save work in git; it asks for anything outside the project.",
                    "who": "Most people: you want Claude to get on with ordinary project work, but not to use the network or other machines unasked.",
                    "without_asking": "List and read files, look at git history, run the project's tests, edit files inside the project folder, and save work with git add and git commit.",
                    "still_asks": "Anything that uses the network or another computer, sends code anywhere (git push), installs software, deletes files, or edits outside the project.",
                    "example": "Claude wants to run the tests: it just runs them. Claude wants to push to GitHub: it asks you.",
                    "trade_off": "Far fewer prompts than strict, in exchange for trusting Claude inside the project folder; a mistaken edit there is possible (git history lets you undo it).",
                },
                "trust-network": {
                    "summary": "As trust local, plus web pages, downloads and installs; other machines and pushing code still ask.",
                    "who": "Developers who want fewer interruptions for web pages, downloads and installs, and trust the project and the sites involved.",
                    "without_asking": "Everything in trust local, plus fetching web pages, downloads with curl, and installing packages (while install_guard is on).",
                    "still_asks": "Any other shell command (including ssh, scp, rsync, wget, git push, pull and fetch), and edits outside the project.",
                    "example": "Claude wants to download a file with curl: it just does. Claude wants to push your branch: it asks you.",
                    "trade_off": "Convenient for real work, but a downloaded file or an installed package runs with your permissions, without a prompt.",
                },
                "insecure": {
                    "summary": "Claude may run any command and edit any file without asking.",
                    "who": "Throwaway machines, test VMs and containers where nothing of value can be damaged.",
                    "without_asking": "Any shell command, any file edit, web searches, and gt's write tools (vault, disk, LOTR writes).",
                    "still_asks": "Almost nothing; sending, merging or deleting through LOTR (gt's gateway to GitHub, Jira and Microsoft 365) still asks for your consent.",
                    "example": "Claude wants to delete a folder: it just does.",
                    "trade_off": "No prompts and no safety net: one wrong command can delete or send anything you can.",
                },
                "paranoid": {
                    "summary": "Strict, plus locks on gt's own installed code so nothing can change it behind your back.",
                    "who": "People whose machine or work makes tampering a real worry: shared computers, sensitive clients, regulated work.",
                    "without_asking": "The same as strict.",
                    "still_asks": "Everything strict asks, and a change to gt's own code or its protection needs you in person (gt unlock, or a typed confirmation at a terminal).",
                    "example": "Something tries to edit one of gt's own program files: it is refused, and the attempt is logged.",
                    "trade_off": "The most protection and the most friction: updating gt or turning a protection off needs you there. Turning it on needs gt unlock set up first, unless you accept the weaker typed confirmation (paranoid.require_unlock off).",
                },
            },
            "recommended": "trust-local",
            "not_sure": (
                "Choose trust-local. It removes the prompts for looking at things and running "
                "tests, which people click through without reading, and keeps every prompt that "
                "matters: the network, installs, deletes and pushes."),
            "change_later": (
                "Run /gt:gt-settings lockdown <level> in Claude (or gt_settings.py set lockdown "
                "<level> in a terminal), then restart Claude Code. Nothing here is permanent. "
                "This level is a starting point, not a package. Every other security item is its "
                "own setting that you can turn on or off separately at any time with "
                "/gt:gt-settings <name> <value>: sandbox mode (a fence that keeps Claude's shell "
                "commands out of your vault and gt's files), each part of paranoid (locks on gt's "
                "own code) and each of its single-use tokens (a one-time permit you create for one "
                "action), gt unlock (your fingerprint or a code before credentials are used), "
                "protected paths, and the push and commit fingerprints. /gt:gt-settings shows them "
                "all; ./install.sh --help security explains each one and how to change it."),
        },
    },
    "testing_profile": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "Set-and-forget testing: pre-approve test runners so an unattended run stops "
                   "asking, and leave every Core-rule gate alone (0.21.0).",
        "detail": (
            "off  Claude Code asks about test commands as it always does  (default)\n"
            "on   gt_testing_profile.py wrote allow rules into the project's\n"
            "     .claude/settings.json (or ~/.claude/settings.json with --scope user) and\n"
            "     recorded exactly which, so `off` takes out those and nothing you edited:\n"
            "       pytest, python3 -m pytest/unittest, npm test, node --test, vitest run, bats,\n"
            "       npm audit, pip-audit, semgrep, osv-scanner, and gt's own dev tests\n"
            "       (bash dev/remote-test.sh, bash tests/run.sh, GT_TEST_VERSION=* bash\n"
            "       tests/run.sh, python3 tests/prun.py);\n"
            "       Edit and Read of ONE sandbox folder you name with --sandbox, if you do.\n"
            "\n"
            "Never allowed, and refused by name: ssh/scp/rsync, rm, git push, curl/wget, sudo,\n"
            "a shell or interpreter with no script, cat/tail/grep, a sandbox that is the vault,\n"
            "inside it, your home folder or any credential or start-up folder, and anything\n"
            "that skips permissions or turns a gate off. Shell commands are not confined to\n"
            "the sandbox folder by these rules; only Claude's file tools are.\n"
            "\n"
            "Use the testing subcommand, not `set`:\n"
            "  gt_settings.py testing on [--sandbox DIR] [--until 4h] [--scope project|local|user] [--dry-run]\n"
            "  gt_settings.py testing off | status\n"
            "Turning it on needs a terminal and, when gt unlock is on, a fresh confirmation.\n"
            "`--until` ends it by itself; show and the session-start sweep say so when it does.\n"
            "`off` ends this project's two settings files at once and prints the diff.\n"
            "A run that still stops? `gt_doctor.py testing` names the gate (a missing rule, the\n"
            "folder fence, the edit mode, a spend limit) and offers the one scoped fix."),
        "plain": {
            "intro": (
                "A long test run stops every few minutes to ask \"may I run pytest?\". Those "
                "questions are a convenience, not protection: running your tests in a project "
                "cannot leak a secret or touch the vault. This turns the questions off for a "
                "short list of test and scanning commands, in one project, and nothing else. "
                "The Core rules (the vault write guard, the explicit-vault-target check and the "
                "secrets check at the end of each reply) keep running exactly as before."),
            "options": {
                "off": {
                    "summary": "Claude asks about test commands as it does today.",
                    "who": "Anyone not running a long unattended test or scan.",
                    "without_asking": "Only what Claude Code already allows.",
                    "still_asks": "Each test command that is not already allowed.",
                    "example": "Claude wants to run pytest: it asks you each time.",
                    "trade_off": "The most control and the most prompts.",
                },
                "on": {
                    "summary": "Test runners and scanners run without asking, in this project, until you turn it off.",
                    "who": "You, when you want a test or security-assessment run to go on while you are away.",
                    "without_asking": "pytest, npm test, node --test, vitest, bats, npm audit, semgrep and similar, gt's own test commands, and edits inside one sandbox folder you name.",
                    "still_asks": "Everything else: ssh, pushing code, deleting files, downloads, and any edit outside the sandbox folder. The Core-rule checks still refuse a vault write or a secret.",
                    "example": "Claude runs the whole suite and the scanner while you are out; it still asks before it pushes.",
                    "trade_off": "A test command that has been tampered with would run without a question, so use it on code you trust, with --until so it ends by itself.",
                },
            },
            "recommended": "off",
            "not_sure": "Leave it off until you are about to start a long unattended run; then switch it on with --until 4h.",
            "change_later": (
                "Run /gt:gt-settings testing on --until 4h (or gt_settings.py testing on --until 4h "
                "in a terminal), and gt_settings.py testing off to end it. Nothing here is permanent."),
        },
    },
    "persona": {
        "default": "",
        "values": None,
        "validate": "a comma list of installed persona names (gt_persona.py list), or none",
        "summary": "Who you are: the persona packs that shape a new project's files and what gt offers first (0.21.0).",
        "detail": (
            "(empty)  no persona: new projects are exactly the standard structure  (default)\n"
            "a,b      one or more installed personas, first listed wins a conflict; their\n"
            "         extra scaffold files are added (never replacing a standard file)\n"
            "none     clears it\n"
            "\n"
            "Since 0.21.4 a persona also shapes the session: its featured commands are\n"
            "offered first as next steps, its session-start sections come first (order\n"
            "only, nothing is hidden), and gt-lotr suggests its templates in `lotr setup`.\n"
            "\n"
            "gt_persona.py list shows the installed personas. A project's README frontmatter\n"
            "`persona: a,b` replaces this list for that project (`persona: none` opts out).\n"
            "A persona changes what gt offers, never what it enforces: it cannot touch Core\n"
            "rules, lockdown, sandbox_mode, unlock, test_gate or protected_paths."),
        "plain": {
            "intro": (
                "Tell gt what you do, and a new project starts with the extra files people in that "
                "role usually want (a spec stub for a developer, for example), the commands people in "
                "that role use most are offered first, the session start shows what that role checks "
                "first, and LOTR suggests the services that role usually connects. Nothing is hidden. "
                "It never changes what gt enforces or what Claude may do without asking."),
            "recommended": "none",
            "not_sure": "Choose none. A new project is then the standard structure, and you can pick a role at any time.",
            "change_later": "Run /gt:gt-settings persona <name> in Claude (or gt_settings.py set persona <name>), no restart needed; new project files apply to projects you create afterwards; the rest from the next session.",
        },
    },
    "persona_aligned": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Persona-aligned execution: shape drafts, briefs, summaries and wrap-ups for your role (0.21.0).",
        "detail": (
            "on   gt_agent_spec.py render adds a short 'Audience:' block, built from your persona(s) in the\n"
            "     order listed (the first leads), to the stages that WRITE for you: draft, briefs, summaries\n"
            "     and the gt-work / gt-complete wrap-up. It is never given to extract, classify, reconcile,\n"
            "     verify, validate, generalize, place or the skeptic: a role changes how a result is\n"
            "     presented, never what is recorded as true.  (default; nothing happens with no persona)\n"
            "off  no Audience block anywhere; prompts are byte-identical to a gt without it"),
        "plain": {
            "intro": (
                "If you told gt what you do (the persona setting), gt can ask the parts of Claude that write "
                "for you to write for someone in your role: plain language and status first for a manager, "
                "commands and file names for a developer. It never changes what is found or recorded as "
                "true, only how results written for you are shaped. Say \"give me the details\" in a "
                "prompt and that one answer is given in full, whatever your role."),
            "options": {
                "on": {"summary": "Drafts, briefs, summaries and wrap-ups are shaped for your role. Nothing changes if you have no persona."},
                "off": {"summary": "Everything is written the same way for everyone."},
            },
            "recommended": "on",
            "not_sure": "Leave it on. It does nothing until you pick a persona, and it never touches how facts are checked.",
            "change_later": "Run /gt:gt-settings persona_aligned <on|off> in Claude (or gt_settings.py set persona_aligned <value>).",
        },
    },
    "persona_primary": {
        "default": "",
        "values": None,
        "validate": "one installed persona name (gt_persona.py list), or none",
        "summary": "Which of your personas leads when you picked several (0.22.0).",
        "detail": (
            "(empty)  the first persona in your persona list leads  (default)\n"
            "a        that persona leads: its featured commands come first and it wins a clash\n"
            "         between two personas' scaffold files\n"
            "none     clears it\n"
            "\n"
            "Only a persona that is also in your persona list counts; a project's own\n"
            "`persona:` list is reordered the same way. An order only: nothing is hidden and\n"
            "nothing that gt enforces changes."),
        "plain": {
            "intro": (
                "If you told gt about more than one role, this says which one comes first: its "
                "commands are offered first and its files win when two roles want the same one. "
                "Nothing is hidden and nothing gt enforces changes."),
            "recommended": "none",
            "not_sure": "Choose none: the first role in your list leads.",
            "change_later": "Run /gt:gt-settings persona_primary <name> in Claude (or gt_settings.py set persona_primary <name>), no restart needed.",
        },
    },
    "voice_prompting": {
        "default": "off",
        "values": ["off", "hold", "tap"],
        "summary": "Voice prompting: turn on Claude Code's push-to-talk, with your own key, and undo it exactly (0.22.0).",
        "detail": (
            "Claude Code has /voice [hold|tap|off], which turns voice on and checks the microphone. What\n"
            "this adds: the push-to-talk key of your choice (voice_key, in keybindings.json), a backup\n"
            "of both files before any edit, an exact undo, and `gt_settings.py voice --check`, which\n"
            "says why voice does not work.\n"
            "\n"
            "off   gt writes nothing; anything it wrote before is removed  (default)\n"
            "hold  hold the key to talk, release to stop\n"
            "tap   tap the key to start, tap again to stop\n"
            "\n"
            "Writes ~/.claude/settings.json (voice.enabled, voice.mode, voice.autoSubmit) and, for a key\n"
            "other than space, a Chat binding in ~/.claude/keybindings.json. Never the older\n"
            "voiceEnabled key. What gt added is recorded, so off removes only that and leaves your own\n"
            "edits. Voice needs a claude.ai sign-in (not an API key or a cloud provider) and a local\n"
            "microphone; the microphone permission cannot be checked from a script. Restart is not\n"
            "needed; run /voice once to confirm."),
        "plain": {
            "intro": (
                "Talk to Claude instead of typing: hold a key, speak, let go. Claude Code can already do "
                "this with /voice; gt adds your choice of key, a backup of your settings first, and a "
                "clean undo. It needs you to be signed in with a claude.ai account and to have a "
                "microphone on this computer."),
            "options": {
                "off": {"summary": "No voice. Anything gt turned on before is switched back off."},
                "hold": {"summary": "Hold the key while you talk, release when done."},
                "tap": {"summary": "Tap the key to start talking, tap again to stop."},
            },
            "recommended": "off",
            "not_sure": "Leave it off. You can try /voice in Claude Code at any time without changing this.",
            "change_later": "Run /gt:gt-settings voice_prompting <off|hold|tap> in Claude (or gt_settings.py set voice_prompting <value>), then gt_settings.py voice --check.",
        },
    },
    "voice_auto_submit": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "With voice on: send the prompt when you release the key (0.22.0).",
        "detail": (
            "off  the words land in the prompt box and you press Enter  (default; Claude Code's own default)\n"
            "on   releasing the key sends the prompt, when it is at least 3 words\n"
            "Only used while voice_prompting is hold or tap; changing it re-applies voice settings."),
        "plain": {
            "intro": "Whether what you say is sent at once or waits in the prompt box for you to check it.",
            "options": {
                "off": {"summary": "You read it and press Enter."},
                "on": {"summary": "It is sent when you let go of the key."},
            },
            "recommended": "off",
            "not_sure": "Leave it off so you can check what was heard before it is sent.",
            "change_later": "Run /gt:gt-settings voice_auto_submit <on|off> in Claude (or gt_settings.py set voice_auto_submit <value>).",
        },
    },
    "voice_key": {
        "default": "space",
        "values": ["space", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12"],
        "summary": "With voice on: the push-to-talk key (0.22.0).",
        "detail": (
            "space  Claude Code's own default; gt writes no keybinding  (default)\n"
            "f5..f12  gt adds a Chat binding for that key to ~/.claude/keybindings.json; a key already\n"
            "         bound to something else there is refused\n"
            "Only used while voice_prompting is hold or tap; changing it moves the binding."),
        "plain": {
            "intro": "Which key you hold or tap to talk. Space is the default; a function key avoids typing a space by accident.",
            "options": {
                "space": {"summary": "Space, as Claude Code does it."},
                "f5": {"summary": "F5."}, "f6": {"summary": "F6."}, "f7": {"summary": "F7."},
                "f8": {"summary": "F8."}, "f9": {"summary": "F9."}, "f10": {"summary": "F10."},
                "f11": {"summary": "F11."}, "f12": {"summary": "F12."},
            },
            "recommended": "space",
            "not_sure": "Keep space unless it gets in the way of typing.",
            "change_later": "Run /gt:gt-settings voice_key <key> in Claude (or gt_settings.py set voice_key <value>).",
        },
    },
    "sandbox_mode": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "gt sandbox mode: fence Claude's shell and file tools off the vault and gt's state; reach the vault through gt's MCP and write queue.",
        "detail": (
            "Since 0.20.2 every skill works under it: each says which gt-vault MCP tool takes a\n"
            "step that would run a vault script from Claude's shell (gt_log, gt_tasks, gt_adr,\n"
            "gt_lint, gt_broker drain, ...), and hands you the few that need you (settings,\n"
            "install, upgrade, sync, Core rules) as one command to run in a terminal.\n"
            "\n"
            "off  Claude's shell and file tools reach the vault and gt's state as before  (default)\n"
            "on   gt_sandbox.py writes into ~/.claude/settings.json (and records what it wrote):\n"
            "       sandbox.enabled true, allowUnsandboxedCommands false, failIfUnavailable true\n"
            "       -- Claude Code's OS sandbox around Bash/PowerShell/Monitor and their children\n"
            "       (Seatbelt on macOS, bubblewrap on Linux and WSL2);\n"
            "       sandbox.filesystem.denyWrite: the vault, ~/.claude/golden-thread (hooks, state,\n"
            "       unlock home), the LOTR home and store, ~/.claude/plugins, settings.json and\n"
            "       vault-config.json; denyRead: the unlock home, LOTR, locked vault folders (and\n"
            "       the whole vault while sandbox_vault_reads is deny); allowWrite: ~/.gt-inbox,\n"
            "       the queue inbox, and ~/.gt-scratch, the stage agents' private scratch\n"
            "       folders; permissions.deny Read(...)/Edit(...) rules for the same\n"
            "       paths, because the file tools run outside the sandbox\n"
            "\n"
            "The vault is then read through gt's vault MCP server (vault_list, vault_read,\n"
            "vault_search) and written only through the queue (the vault_queue_write tool, or\n"
            "gt_write_queue.py, which drops its request in ~/.gt-inbox/queue/); the broker\n"
            "applies it outside the sandbox. Hooks and MCP servers run outside the sandbox by\n"
            "Claude Code's design, so they keep working. Restart Claude Code after switching.\n"
            "\n"
            "NATIVE WINDOWS has no Claude Code sandbox: only the permission rules are written\n"
            "-- friction, not a boundary. Linux/WSL2 need bubblewrap and socat; without them\n"
            "turning this on is refused, because failIfUnavailable would stop Claude Code from\n"
            "starting. Turning it OFF from inside the sandbox fails by design (~/.claude is\n"
            "write-protected there): run it in a terminal. With gt unlock on, switching it off\n"
            "needs a fresh confirmation. Not anti-malware: something already running as you\n"
            "is not fenced. SECURITY.md, 'gt sandbox mode' (0.20.1)."),
        "plain": {
            "intro": (
                "Sandbox mode (a fence the operating system puts around Claude's shell commands, so "
                "they cannot write to places you did not allow) is a stronger protection than the "
                "security level. With it on, Claude reaches your notes vault and gt's own files "
                "only through a narrow gateway, an MCP (Model Context Protocol) server: a small "
                "helper program that Claude Code connects to and calls like a tool."),
            "options": {
                "off": {
                    "summary": "Claude's shell and file tools reach your vault and gt's files directly (the default).",
                    "who": "People who want gt to be simple, or who work where the operating system's fence cannot run.",
                    "without_asking": "Read and write the vault and gt's folders with the normal tools, within the security level you chose.",
                    "still_asks": "Whatever your security level asks; nothing extra.",
                    "example": "Claude edits a note in your vault: it writes the file directly.",
                    "trade_off": "Simplest and fastest, but a mistaken or manipulated command can reach your vault and gt's own files.",
                },
                "on": {
                    "summary": "The operating system fences your vault and gt's files off from Claude's shell; Claude reaches them only through gt's gateway.",
                    "who": "People who keep valuable notes or credentials in the vault and want a hard limit on what any command can touch, and accept some friction for it.",
                    "without_asking": "Read the vault and queue changes to it through the gateway, which applies them for Claude.",
                    "still_asks": "Settings, install, upgrade and sync steps are handed to you as a command to run yourself in a terminal.",
                    "example": "Claude wants to save a note: it queues the change through the gateway, and gt writes the file a moment later, outside the fence.",
                    "trade_off": "A real fence against stray writes, in exchange for a restart, a slightly slower vault and a few steps you run yourself. Needs the operating system's own sandbox (built in on macOS, bubblewrap on Linux).",
                },
            },
            "recommended": "off",
            "not_sure": "Leave it off. The security level you chose already controls what Claude may run; turn this on later if you want a hard fence.",
            "change_later": "Run gt_settings.py set sandbox_mode on (or off) in a terminal, then restart Claude Code.",
        },
    },
    "sandbox_vault_reads": {
        "default": "deny",
        "values": ["deny", "allow"],
        "summary": "Under sandbox mode, whether Claude's shell and file tools may also READ the vault.",
        "detail": (
            "deny   the vault is read-denied too: Claude reads it only through the vault MCP\n"
            "       tools, which skip locked folders and cap what one call returns  (default)\n"
            "allow  the shell and file tools may read the vault (gt's vault scripts keep working\n"
            "       from Claude's shell); writes stay denied, and locked folders stay unreadable\n"
            "\n"
            "Only takes effect while sandbox_mode is on; changing it re-applies the settings.\n"
            "With deny, gt's own vault tools (gt_tasks, gt_lint, ...) cannot read the vault from\n"
            "Claude's shell either -- run them in a terminal, or use the MCP tools."),
    },
    "symlink_writes_outside_vault": {
        "default": "refuse",
        "values": ["refuse", "allow"],
        "summary": "Whether a vault tool may append through a link that points OUTSIDE the vault.",
        "detail": (
            "refuse  a vault file that is a link to somewhere outside the vault is not written\n"
            "        through; the tool stops and names the link  (default)\n"
            "allow   write through it -- for a link you made on purpose, e.g. a log shared with\n"
            "        another folder or machine\n"
            "        Every write it lets through is logged in the vault, with the file, where it\n"
            "        really went and the lines written: Projects/golden-thread/outside-vault-writes.jsonl\n"
            "\n"
            "A link that resolves INSIDE the vault is always written through, unless it reaches\n"
            "design.md or global-memory/, which no tool writes, link or not, whatever this says.\n"
            "Outside the vault is opt-in because the text can be model-chosen: a planted link to\n"
            "a shell profile would turn it into code (0.20.2, review M-A)."),
    },
    "push_fingerprint": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "A fingerprint (gt unlock step-up) before every git push from the repos in push_fingerprint_repos.",
        "detail": (
            "off  pushes are not gated  (default)\n"
            "on   one switch (gt 0.20.3): needs one enrolled factor (enroll touchid, or hello on Windows), turns gt\n"
            "     unlock on in a PUSH-ONLY profile -- every scope open except gt:publish and the\n"
            "     unlock policy/enrollment, which need a fresh confirmation -- and installs a git\n"
            "     pre-push hook in each repo in push_fingerprint_repos. A push of main or a tag\n"
            "     from a repo that ships dev/release-check.sh runs it --quick first (docs gate).\n"
            "     `off` removes exactly those hooks and restores the earlier unlock policy.\n"
            "Proof: gt_push_guard.py check. Limit: a hook is skipped by `git push --no-verify`;\n"
            "the lock is a push credential sealed behind gt:publish (SECURITY.md)."),
    },
    "push_fingerprint_seal_token": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "With push_fingerprint on, also seal the GitHub push token behind gt:publish (the lock).",
        "detail": (
            "off  the pre-push hook asks for the fingerprint; git uses gh's token as usual, so an\n"
            "     assistant session can still push after your touch  (default)\n"
            "on   the token moves into gt unlock's sealed store and git gets it only under gt:publish,\n"
            "     so a plain `git push --no-verify` still asks (limits: SECURITY.md 5.5a). gt unlock serves secrets only to its\n"
            "     MCP shim: run `push_fingerprint on` from YOUR terminal, and expect pushes started by an\n"
            "     assistant session to be refused. Set this before turning push_fingerprint on."),
    },
    "push_fingerprint_repos": {
        "default": "",
        "values": None,
        "validate": "comma-separated absolute paths of git repositories",
        "summary": "The git repositories push_fingerprint guards (comma-separated paths).",
        "detail": (
            "Absolute paths, comma-separated. Worktrees share their repository's hooks, so one\n"
            "path covers every worktree of it. Set this before `push_fingerprint on`."),
    },
    "expiry_guard": {
        "default": "warn-only",
        "values": ["auto", "warn-only", "off"],
        "summary": "Cut an idle session before its prompt cache lapses, so a cold resume never "
                   "rebuilds a huge context (0.21.0).",
        "detail": (
            "warn-only  a desktop notification when a big idle session is about to lose its cache;\n"
            "           never a model call  (default)\n"
            "auto       also cut it: a closed session is compacted headlessly while the cache is\n"
            "           still warm; an open one gets a compacted fork and the resume command\n"
            "off        nothing is armed, scheduled, notified or blocked\n"
            "\n"
            "An idle session pays a full rebuild of its context on the next prompt once the cache\n"
            "lapses (5 minutes, or 1 hour on a subscription). A hook arms one scheduled job per idle\n"
            "period; it fires shortly before the lapse, leaves a session that changed alone, and\n"
            "always uses the session's own model, effort and folder. Details and the other\n"
            "expiry_guard.* settings: gt_expiry_guard.py status\n"
            "(request 2026-10-08-cache-expiry-guard-cut-before-reread)."),
        "plain": {
            "intro": (
                "While you are away, the model keeps your conversation warm for a few minutes so the "
                "next message is cheap. Come back after it has gone cold and the whole conversation "
                "is read again at full price. This guard watches for that."),
            "options": {
                "warn-only": {
                    "summary": "A desktop notice when a big idle session is about to go cold; it never acts (the default).",
                    "who": "Anyone who leaves long sessions open and would like a nudge.",
                    "without_asking": "Show you a notice. Nothing is changed and no model is called.",
                    "still_asks": "Everything: you decide whether to trim the session.",
                    "example": "You go to lunch with a large session open: a notice says it will go cold in two minutes.",
                    "trade_off": "No surprises and no cost, but you have to act on the notice yourself.",
                },
                "auto": {
                    "summary": "Also trims the idle session for you before it goes cold.",
                    "who": "People who would rather not think about it and accept that gt compacts a session unasked.",
                    "without_asking": "Compact (summarise and shorten) a session that nobody has open; for one that is open, make a shortened copy and tell you how to resume it.",
                    "still_asks": "Nothing about the compacting itself.",
                    "example": "You close the laptop on a huge session: gt shortens it while the memory is still warm, so tomorrow's resume is cheap.",
                    "trade_off": "Saves the most, but the session you resume is a summary of the original, not every word.",
                },
                "off": {
                    "summary": "Nothing is watched, scheduled or shown.",
                    "who": "People who manage their own sessions.",
                    "without_asking": "Nothing.",
                    "still_asks": "Nothing; gt stays silent about the cache.",
                    "example": "You return to a cold session: it re-reads everything and you pay for it.",
                    "trade_off": "No background job and no notices, at the risk of an expensive resume.",
                },
            },
            "recommended": "warn-only",
            "not_sure": "Leave it at warn-only. It costs nothing, changes nothing, and tells you when it matters.",
            "change_later": "Run /gt:gt-settings expiry_guard <value> in Claude (or gt_settings.py set expiry_guard <value>); it takes effect at once.",
        },
    },
    "expiry_guard.closed_sessions": {
        "default": "compact",
        "values": ["compact", "notify", "off"],
        "summary": "What auto does to an idle session no terminal has open (acts only when "
                   "expiry_guard is auto).",
        "detail": (
            "compact  run `claude -p --resume <id> \"/compact ...\"` with the same model, effort and\n"
            "         folder while the cache is warm  (default)\n"
            "notify   only tell you the cache is about to lapse\n"
            "off      do nothing for closed sessions\n"
            "\n"
            "A session counts as closed when no live Claude Code process holds it. When that cannot\n"
            "be told, it counts as open."),
    },
    "expiry_guard.open_sessions": {
        "default": "compact",
        "values": ["compact", "ask", "clear", "fork", "notify", "off"],
        "summary": "What auto does to an idle session still open in a terminal (acts only when "
                   "expiry_guard is auto).",
        "detail": (
            "compact  the session compacts itself, in place, while its cache is warm; you come\n"
            "         back to a small session with nothing to press  (default)\n"
            "ask      a notice, and /compact put in the prompt box so Enter does it\n"
            "clear    the session saves a handoff, clears itself, and the fresh session is given the\n"
            "         handoff with nothing to press (needs expiry_guard.handoff_pickup on; with it\n"
            "         off, the pickup line is put in the prompt box instead)\n"
            "fork     compact a --fork-session copy, save its summary as a handoff, and notify\n"
            "         you with `claude -r <new id>`; the open session is never written to\n"
            "notify   only tell you the cache is about to lapse\n"
            "off      do nothing for open sessions\n"
            "\n"
            "compact, ask and clear run inside the session (a gt mod: terminal Claude Code only). Where\n"
            "the mod cannot act -- Claudian, an IDE extension, claude -p -- they do what fork does."),
    },
    "expiry_guard.handoff_pickup": {
        "default": "on",
        "values": ["on", "off"],
        "summary": "After a fork, offer /clear to continue from the saved handoff, and load it.",
        "detail": (
            "on   when you come back to a session whose cache lapsed, the first choice is /clear,\n"
            "     and the fresh session in that terminal is given the handoff the fork saved\n"
            "     (default)\n"
            "off  the handoff is still saved under ~/.claude/golden-thread/expiry-guard, but\n"
            "     nothing offers or loads it"),
    },
    "expiry_guard.pickup_hold": {
        "default": "first_prompt",
        "values": ["first_prompt", "off"],
        "summary": "After an automatic clear hands the fresh session its handoff, hold automatic cuts until its first prompt.",
        "detail": (
            "first_prompt  the fresh session takes no automatic cut (auto_compact, auto_clear, the idle compact) until you\n"
            "              send its first prompt; that prompt turns them back on, so sessions you are using stay\n"
            "              covered and a session nobody has touched cannot clear and reload in a loop (default)\n"
            "off           no hold: automatic cuts stay on throughout\n"
            "\n"
            "Applies only when expiry_guard.handoff_pickup is on and a handoff was loaded by itself. It is a marker\n"
            "per session (state/pickup-hold-<session>.json), separate from the hold you set by hand; a marker older\n"
            "than six hours is ignored."),
    },
    "expiry_guard.capture_first": {
        "default": "on",
        "values": ["on", "off"],
        "summary": "Before an idle session is compacted in place, one warm turn saves new findings "
                   "to the vault and writes the handoff.",
        "detail": (
            "on   the guard's in-session cut first asks Claude, while the cache is warm, to queue\n"
            "     anything not yet in the vault to the open project and write a short handoff\n"
            "     with a pointer to the project's memory; the compaction then keeps that handoff\n"
            "     (default)\n"
            "off  the session is compacted at once; the summary is the only handoff"),
    },
    "expiry_guard.resume_backstop": {
        "default": "on",
        "values": ["on", "off"],
        "summary": "Note the cost on the first prompt of a large, expired session.",
        "detail": (
            "on   when you return to a session past its cache lifetime and over\n"
            "     expiry_guard.min_tokens that the guard did not cut, the first prompt goes\n"
            "     through and a note gives the size and the estimated reload cost. It never\n"
            "     blocks  (default)\n"
            "off  no note\n"
            "\n"
            "Works in warn-only and auto; expiry_guard off disables it."),
    },
    "expiry_guard.min_tokens": {
        "default": "150000",
        "values": None,
        "validate": "a whole number of tokens, 1 or more",
        "summary": "Contexts smaller than this are left alone by the cache-expiry guard "
                   "(default 150000).",
        "detail": (
            "Tokens of context (input + cache read + cache write of the last reply). Below it a\n"
            "rebuild costs little and the guard does not arm, cut or block. Raise it to act on\n"
            "fewer sessions, lower it to act on more."),
    },
    "expiry_guard.margin_min": {
        "default": "auto",
        "values": None,
        "validate": "auto, or a whole number of minutes (0 or more)",
        "summary": "How many minutes before the cache lapses the guard fires (auto: 5 for a "
                   "5-minute cache, 10 for a 1-hour cache).",
        "detail": (
            "auto  5 minutes before a 5-minute cache lapses, 10 before a 1-hour cache\n"
            "N     that many minutes\n"
            "\n"
            "The job never fires sooner than 150 seconds after Claude's last reply, so a 5-minute\n"
            "margin on a 5-minute cache fires 150 s in, not at once. The cache lifetime is read\n"
            "from the session's own transcript."),
    },
    "expiry_guard.notify": {
        "default": "desktop",
        "values": ["desktop", "none"],
        "summary": "Whether the cache-expiry guard shows a desktop notification.",
        "detail": (
            "desktop  macOS notification centre, a Linux notify-send, a Windows balloon  (default)\n"
            "none     silent; the guard still acts, and every action is a line in\n"
            "         ~/.claude/golden-thread/expiry-guard/guard.log"),
    },
    "auto_compact": {
        "default": "warn",
        "values": None,
        "validate": "warn, off, auto, a whole percent from 30 to 90, or a token count 100000-400000 (150k or 150000)",
        "summary": "Say once when the session has grown past 150,000 tokens (warn, the default), or opt in to "
                   "compacting by itself after saving its findings and a handoff (auto, a token count, a "
                   "percent 30-90); off for neither.",
        "detail": (
            "warn  (default) never compacts and never touches the prompt box. At the end of a turn\n"
            "      where the context has passed the line auto would cut at (below), one line says the\n"
            "      session is large and names /gt:gt-minimize compact (saves findings and a handoff,\n"
            "      then compacts) or /compact. Said once; again only after the context has fallen back\n"
            "      under the line and climbed past it. On the next prompt the context nudge stays\n"
            "      quiet, so it is never said twice.\n"
            "auto  opt in: compact by itself at 150,000 tokens, held to 75% of the model's window when that is\n"
            "      known (so 150,000 on a 1,000,000 window, 150,000 on a 200,000 window). Known\n"
            "      windows: Sonnet 5.5 and Opus 5.5 1,000,000; Sonnet 4.6 200,000. Any other\n"
            "      model, including Opus 4.8 and Haiku 4.5 (windows not verified), is unknown, and\n"
            "      the token count is used as given. Measured: a 150,000 cut on a 1M model saved\n"
            "      about 45%; on a 200K model the platform already cuts at about 168,000, so a gt\n"
            "      cut there saves 0-6%.\n"
            "off   no notice and no cut; /gt:gt-minimize compact still does it on request\n"
            "150k  a token count from 100000 to 400000 (150k or 150000), held to 75% of a known window\n"
            "N     a percent from 30 to 90 of the window (200,000 when the window is not known):\n"
            "      at the end of a turn where the context is N% or more, with no background task\n"
            "      running and at least 6 turns since the last cut, Claude first saves new findings\n"
            "      to the vault and writes a handoff, then the session is compacted in place and\n"
            "      \"Read the handoff at ...\" is put in the prompt box. If the save step cannot run,\n"
            "      nothing is cut. To opt in: gt_settings.py set auto_compact auto (or a size).\n"
            "\n"
            "Terminal Claude Code only: it is done by the in-session mod (hooks/guard_mod.js),\n"
            "which Claudian, IDE extensions and claude -p do not run, so there it never compacts\n"
            "(and warn says nothing).\n"
            "Claude Code versions: gt supports 2.1.292+, but the busy check reads the Stop payload's\n"
            "background_tasks list (confirmed in 2.1.300). A Claude Code that does not send it gets\n"
            "no cut at all, and the mod says so once a session. /gt:gt-minimize compact needs\n"
            "2.1.296+, where a mod learns its session id; below that nothing cuts and Claude tells\n"
            "you to type /compact (the handoff is already saved).\n"
            "The cache-expiry guard and the gt-state threshold do not compact at a turn end, so\n"
            "there is one owner of \"compact now\" there.\n"
            "What a cut carries and what kind it is are two more settings: cut_handoff (none,\n"
            "handoff, facts) and cut_kind (compact, clear)."),
    },
    "cut_handoff": {
        "default": "facts",
        "values": ["none", "handoff", "facts"],
        "summary": "What every cut gt makes carries over: nothing (none), a handoff (handoff), or the "
                   "session's new findings saved to the vault plus a handoff with its key facts (facts, "
                   "the default).",
        "detail": (
            "Applies to the cut you opted in to (auto_compact auto, a percent or a token count) and to\n"
            "/gt:gt-minimize compact (and clear). warn never cuts.\n"
            "none     a plain cut: no capture turn, no handoff file, nothing put in the prompt box\n"
            "handoff  before the cut Claude writes a handoff only: what the session was doing, the next\n"
            "         steps, the files touched; nothing is saved to the vault\n"
            "facts    (default) before the cut Claude saves the session's new findings to the vault\n"
            "         through the write queue and writes a handoff with its key facts. What the cut did\n"
            "         before this setting existed.\n"
            "\n"
            "The owner's cut-savings tests measured these as handoff levels; clear with a handoff and\n"
            "facts won in the most sets. cut_kind clear with none is refused, here and at cut time:\n"
            "a clear that carries nothing over discards the session."),
        "change_later": "Run /gt:gt-settings cut_handoff <none|handoff|facts> in Claude (or gt_settings.py set cut_handoff <value>); the next cut uses it.",
    },
    "cut_kind": {
        "default": "compact",
        "values": ["compact", "clear", "continue"],
        "summary": "What kind of cut gt makes when one happens: compact in place (the default), clear "
                   "the session and start the fresh one from the handoff, or continue (clear, then carry "
                   "on by itself).",
        "detail": (
            "Applies when a cut happens: auto_compact set to auto, a percent or a token count, or\n"
            "/gt:gt-minimize compact. warn never cuts; its notice names the kind.\n"
            "compact  (default) the session is compacted in place; the handoff (cut_handoff) is offered\n"
            "         in the prompt box\n"
            "clear    the session is cleared, and \"Read the handoff at <FILE> and pick up where we left\n"
            "         off.\" is put in the fresh session's prompt box, above anything already typed there.\n"
            "         The in-session mod runs /clear through Claude Code's command API; where that is\n"
            "         missing or refused it says to type /clear and puts the line in the box after it.\n"
            "         Not yet seen in a live Claude Code window (tested against a fake one).\n"
            "continue the session is cleared as for clear, and the handoff line is sent so work carries\n"
            "         on by itself, whatever cut_resume says (the same as clear with cut_resume send).\n"
            "\n"
            "A clear or a continue needs a handoff: with cut_handoff none it is refused, here and at cut time.\n"
            "The clear happens at the same threshold as auto_compact; the auto_clear policy stays a\n"
            "shadow record until it has data."),
        "change_later": "Run /gt:gt-settings cut_kind <compact|clear|continue> in Claude (or gt_settings.py set cut_kind <value>); the next cut uses it.",
    },
    "cut_resume": {
        "default": "offer",
        "values": ["offer", "send"],
        "summary": "After a clear, leave the handoff line in the prompt box (the default), or send it so work "
                   "carries on by itself.",
        "detail": (
            "Applies to a clear made by auto_compact, auto_clear or /gt:gt-minimize compact (cut_kind clear).\n"
            "An idle-session clear never sends: it would clear, send and clear again with nobody there.\n"
            "offer  (default) the handoff is loaded or its line is put in the prompt box; you press Enter\n"
            "send   gt sends that line itself, so the fresh session carries on. It does not send over text\n"
            "       you have typed, and after 10 sends in one Claude Code process it goes back to offer.\n"
            "       Not yet seen in a live Claude Code window (tested against a fake one)."),
        "change_later": "Run /gt:gt-settings cut_resume <offer|send> in Claude (or gt_settings.py set cut_resume <value>); the next cut uses it.",
    },
    "io_read_allow": {
        "default": "",
        "values": None,
        "validate": "comma-separated absolute folders (or ~/folders) that exist",
        "summary": "Folders the disk-read broker (disk_read / disk_list) opens without a "
                   "prompt, beside the vault and every project's source.md repo (0.21.0).",
        "detail": (
            "Comma-separated absolute folders, ~/ allowed. Empty (the default) leaves only the\n"
            "vault and the code repos your vault projects name in source.md (`**Repo:**` and\n"
            "`local` rows of the deployment table) on the list.\n"
            "Anything else the broker reads needs your presence: Touch ID / Windows Hello / a\n"
            "one-time code through gt unlock, or Claude Code's permission prompt when none is\n"
            "enrolled. Credential folders, key files and .env files are never readable, with or\n"
            "without approval, whatever is listed here.\n"
            "Add one: python3 gt_settings.py io allow <folder>.  See it all: gt_settings.py io show.\n"
            "Changing this is a security setting: with gt unlock on it needs a fresh confirmation."),
    },
    "io_fetch_allow": {
        "default": "",
        "values": None,
        "validate": "comma-separated domains, addresses or CIDR ranges (no scheme, no path)",
        "summary": "Domains the network-fetch broker (net_fetch) opens without a prompt "
                   "(subdomains included); also where the owner lists localhost or a private "
                   "address on purpose (0.21.0).",
        "detail": (
            "Comma-separated: a domain (docs.example.com covers it and its subdomains), an\n"
            "address (127.0.0.1) or a CIDR range (10.0.0.0/8, no shorter than /8). Empty (the\n"
            "default) lists nothing: every public domain asks for your presence, and the\n"
            "private, loopback, link-local and metadata addresses, `localhost`, and any name\n"
            "that RESOLVES to one are never fetched. Listing a NAME does not open a private\n"
            "answer for it: list the address itself, on purpose. net_fetch sends no cookies or\n"
            "credentials whatever is listed here.\n"
            "Add one: python3 gt_settings.py io allow <domain>.  See it all: gt_settings.py io show.\n"
            "Changing this is a security setting: with gt unlock on it needs a fresh confirmation."),
    },
    "io_fetch_max_bytes": {
        "default": "1048576",
        "values": None,
        "validate": "a whole number of bytes, 1 or more",
        "summary": "The most one net_fetch call returns (default 1048576 = 1 MB); the rest is "
                   "dropped and the result says truncated (0.21.0).",
        "detail": (
            "A byte count. A longer body is cut at this length (on a character boundary) and the\n"
            "result says truncated. Only text, JSON and XML are returned, whatever the size."),
    },
    "io_tools": {
        "default": "on",
        "values": ["on", "off"],
        "summary": "Offer the I/O brokers' tools (disk_read / disk_list / net_fetch) in the "
                   "gt-vault MCP server, whatever vault_mcp says (0.21.0; on by default).",
        "detail": (
            "on   disk_read / disk_list / net_fetch are offered, even with the vault tools off  (default)\n"
            "off  no broker tool is offered or callable\n"
            "The broker is the narrow, gated route for reading outside the vault: allow list at\n"
            "once, anything else asks for your presence, credentials never. Turning it off leaves\n"
            "only Claude Code's general Read tool for such reads."),
    },
    "route": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "Run the pre-model router at each delegation to a subagent and log what it would have chosen "
                   "(0.23.0; off by default). It changes nothing about the spawn.",
        "detail": (
            "off  nothing runs  (default)\n"
            "on   before an Agent or Task spawn, the router (a rules table, no model, no network) classes the\n"
            "     prompt and appends one line to ~/.claude/golden-thread/route/route-events.jsonl: class, tier,\n"
            "     rule ids, lengths, the agent's type and model and your farm_first value; never the prompt.\n"
            "     At the end of a turn you are told if a delegation has no line.\n"
            "It never blocks or rewrites a spawn, and farm_first works as before."),
    },
    "fetch_clean": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "Clean the text net_fetch returns: strip invisible and control characters, HTML comments and "
                   "script/style blocks, and flag encoded blobs (0.23.0; off by default).",
        "detail": (
            "off  net_fetch returns the page text exactly as fetched  (default)\n"
            "on   before the text reaches the session, net_fetch removes invisible and zero-width characters\n"
            "     (including the tag characters that can smuggle hidden text), control characters, HTML\n"
            "     comments and <script> / <style> blocks, and flags long base64 or hex runs (judged after a\n"
            "     look-alike fold; flagged, never decoded or removed). The result says the text was cleaned and\n"
            "     gives counts of what was removed, never the removed text.\n"
            "This is deterministic hygiene, not a defence: text a page writes in plain view is still untrusted\n"
            "data, as with any model. It applies to net_fetch only, not to Claude Code's own WebFetch."),
    },
    "fetch_screen": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "Flag common prompt-injection phrasing in the text net_fetch returns, as counts (0.23.0; off by "
                   "default).",
        "detail": (
            "off  nothing is checked  (default)\n"
            "on   net_fetch counts phrasing such as telling the reader to ignore its instructions, take a new role,\n"
            "     hide something from the user, run a command or send a secret. The result carries the counts.\n"
            "     The text is never changed and nothing is blocked.\n"
            "A hint, not a defence: new or disguised wording is missed, and a page that only writes about prompt\n"
            "injection is flagged. It applies to net_fetch only, not to Claude Code's own WebFetch."),
    },
    "hosted_gate": {
        "default": "standard",
        "values": ["standard", "strict"],
        "summary": "How strictly gt checks before it sends anything to a remote (hosted) farm engine: standard "
                   "(default) or strict (0.23.0).",
        "detail": (
            "standard  an approval factor is enrolled (gt unlock on: Touch ID or Windows Hello, else an authenticator code) and the engine is\n"
            "          a row in the signed engine list with its key in the farm's keys folder or in LOTR; then the\n"
            "          farm's own rules apply: data levels (public material only unless you open a window, never\n"
            "          secrets), your approval or window for each send, replies treated as untrusted  (default)\n"
            "strict    standard, plus: gt sandbox mode on with Claude Code's OS sandbox (macOS, Linux, WSL2; not\n"
            "          native Windows), the keys folder read-denied to the session, and no provider host on any\n"
            "          allow list the session's own tools use\n"
            "Under standard a key held as a plain file in the keys folder can be read by a process running as\n"
            "you, including a steered Claude session; strict closes that where the OS sandbox exists. Keeping\n"
            "the key in LOTR (a gateway, or a hub on another machine) avoids it. Any value other than these two\n"
            "is read as strict. Moving from strict to standard is a security change: with gt unlock on it needs\n"
            "a fresh confirmation."),
    },
    "io_write_presence": {
        "default": "on",
        "values": ["on"],
        "summary": "Every disk_write needs a fresh confirmation (or a live timed grant for that "
                   "repo); this cannot be switched off (0.21.0, item #20 stage 3).",
        "detail": (
            "on  every disk_write asks for Touch ID / Windows Hello / a one-time code through gt\n"
            "    unlock (or Claude Code's own permission prompt, stated, where none is enrolled)\n"
            "    or runs inside a timed window you opened for one repo or folder  (the only value)\n"
            "There is no `off`: a switch that could be turned off would say a write was gated when\n"
            "it was not. The same holds at every lockdown level."),
    },
    "io_write_ci": {
        "default": "never",
        "values": ["never", "allow"],
        "summary": "Whether disk_write may write CI workflow files (.github/workflows and the "
                   "like); only you can lift it (0.21.0, item #20 stage 3).",
        "detail": (
            "never  CI definitions (.github/workflows, .github/actions, .gitlab-ci.yml,\n"
            "       .circleci, Jenkinsfile, azure-pipelines.yml ...) are refused  (default)\n"
            "allow  they are written like any other file in the work tree: still with presence,\n"
            "       a backup and the path in the prompt\n"
            "Everything else disk_write refuses stays refused whatever this says: ~/.claude, shell\n"
            "start-up files, LaunchAgents, ~/.ssh, .git, .env and key files, the vault.\n"
            "A security setting: with gt unlock on, changing it needs a fresh confirmation an\n"
            "agent cannot give. Workflow files run with the repository's secrets once pushed."),
    },
    "io_write_max_bytes": {
        "default": "1048576",
        "values": None,
        "validate": "a whole number of bytes, 1 or more",
        "summary": "The most one disk_write call writes (default 1048576 = 1 MB) (0.21.0).",
        "detail": (
            "A byte count. A longer content is refused whole, never cut. Text only: content with\n"
            "a NUL byte is refused."),
    },
    "io_read_max_bytes": {
        "default": "1048576",
        "values": None,
        "validate": "a whole number of bytes, 1 or more",
        "summary": "The most one disk_read call returns (default 1048576 = 1 MB); a bigger file "
                   "is paged with next_offset (0.21.0).",
        "detail": (
            "A byte count. A file longer than this comes back in pieces, each at most this long;\n"
            "the result says truncated and gives next_offset. A binary file is refused whatever\n"
            "the size. The vault tools keep their own, smaller caps."),
    },
    "commit_fingerprint": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "A fingerprint on every commit: a Secure Enclave key signs it (gt_sign.py), in the repos in push_fingerprint_repos.",
        "detail": (
            "off  commits are not signed by gt  (default)\n"
            "on   one switch (gt 0.20.3, macOS): creates a Secure Enclave signing key that needs a\n"
            "     currently enrolled finger for every use, and sets each repo in\n"
            "     push_fingerprint_repos to sign every commit and tag with it (git's ssh signing).\n"
            "     Per repo instead (0.21.0): inside a repo, `gt_sign.py on --here` signs just that\n"
            "     one -- the repo carries `gt.commitfingerprint on` in its own .git/config, no\n"
            "     global list is edited, and `gt_sign.py check --heal` repairs a repo whose wiring\n"
            "     was lost (deleted .git/config, re-init). `off --here` turns off that repo only.\n"
            "     Every commit asks for Touch ID; a rebase of ten commits is ten touches.\n"
            "     `off` puts the earlier git config back exactly; the key is kept.\n"
            "The server half makes the server refuse unsigned commits: `gt_sign.py github` shows the\n"
            "plan (the key as a GitHub signing key, and a ruleset requiring signed commits on the\n"
            "default branch with no bypass), `--apply` asks before changing it. Proof: gt_sign.py check --live."),
    },
    "accept_review": {
        "default": "dialog",
        "values": ["dialog", "full"],
        "summary": "How an accept of a #conflict version is reviewed: only the presence dialog, or the whole change shown first and bound to its hash.",
        "detail": (
            "dialog  Touch ID/Hello presence only, as before  (default)\n"
            "full    the whole change is shown to its last line, then a code, then presence. Hidden\n"
            "        characters are made visible with a count; the approval is bound to the exact\n"
            "        content hash, so a change that differs from what was shown cannot be written.\n"
            "        A change above 200 changed lines is refused for `full` and goes to an editor.\n"
            "        With no display, the terminal route works unchanged.\n"
            "Changing it needs the settings step-up when gt unlock is on: it is a security setting.\n"
            "The accept tool reads it (gt_settings.get('accept_review'))."),
    },
    "owner_command_script": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "When a command must be run by you (an accept refused with needs_owner), hand it over as a one-line self-deleting script instead of the command itself.",
        "detail": (
            "off  the exact command goes on your clipboard (pbcopy, clip, wl-copy, xclip, xsel),\n"
            "     else it is printed for you to copy  (default)\n"
            "on   the command is written to a script under ~/.claude/golden-thread/owner-cmd/ and\n"
            "     `zsh <path>` goes on the clipboard instead; the script deletes itself when the\n"
            "     command exits 0 and stays when it fails. Not on native Windows.\n"
            "Either way the clipboard is only written, never read, and gt never runs the command:\n"
            "you still do the gated action at your own terminal. gt_owner_cmd.py reads it."),
    },
    # --- 2F/persona: the integrator adds the `persona` setting here (Phase 4) ---
    "vault_mcp": {
        "default": "auto",
        "values": ["auto", "on", "off"],
        "summary": "Whether gt's vault MCP server offers its tools (vault_list/read/search, vault_queue_write).",
        "detail": (
            "auto  offered while sandbox_mode is on, otherwise not  (default)\n"
            "on    always offered, to Claude Code and to any MCP client that starts the server\n"
            "off   never offered\n"
            "\n"
            "The server ships in gt's plugin manifest, so Claude Code starts it with every\n"
            "session; when its tools are not offered it lists none and reads nothing. It is\n"
            "itself writes only a new Sources/ file and the body of an ADR slot its own session\n"
            "allocated; every other vault write is queued with gt_write_queue's own validation\n"
            "and decided by the broker, or made by the vault's own tools, and none writes\n"
            "design.md or global-memory/ (0.20.2). It never returns a file outside the vault\n"
            "or inside a locked folder, and caps what one call returns. With gt unlock on, reads\n"
            "need the gt:vault:read scope and are served only to the session's registered vault\n"
            "server (door mcp_only), never to a process from Claude's shell. Restart Claude Code\n"
            "after switching (request 2026-10-02-vault-mcp-read-server, 0.20.1)."),
    },
    "decision_signals": {
        "default": "default",
        "values": None,
        "validate": "default, off, or ;-separated edits: +phrase adds, -phrase removes",
        "summary": "Phrases gt-lint's decision-candidate check looks for in design.md/research.md.",
        "detail": (
            "default  the built-in list: we chose, we decided, this is intentional,\n"
            "         don't change this, do not change this, deliberately, by design,\n"
            "         we use ... instead of, this workaround, existing behavio(u)r is\n"
            "         correct, trade-off we accepted  (default)\n"
            "off      no phrases: the check reports nothing\n"
            "edits    `;`-separated changes to the built-in list -- `+we went with` (or a\n"
            "         bare `we went with`) adds, `-deliberately` removes. e.g.\n"
            "         gt_settings.py set decision_signals \"+we went with;-deliberately\"\n"
            "\n"
            "Matching is case-insensitive and line by line; `...` in a phrase matches up to\n"
            "60 characters of anything. A hit is only a CANDIDATE in the review queue --\n"
            "nothing writes an ADR. Decline one line for good with\n"
            "`suppress: <path>:#<hash>` in lint-declines.md (the queue entry prints it).\n"
            "Added 0.18.1: decisions stated in prose and never recorded are re-debated by\n"
            "the next session, or changed because nothing said they were deliberate."),
    },
    # -- 0.18.1, group g5 (review stamps, vault sync, reminders) ------------------------
    "review_stamp": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Stamp last_reviewed on a Knowledge page when gt-query or gt-open reads it.",
        "detail": (
            "on   after /gt:gt-query answers from a Knowledge page, or /gt:gt-open loads one\n"
            "     as project context, gt_review_stamp.py queues `last_reviewed: <today>` on\n"
            "     it through the write queue  (default)\n"
            "off  nothing is stamped\n"
            "\n"
            "The wiki lint's review-due check runs from the NEWER of last_reviewed and\n"
            "updated, so a page read every week stops showing up as review-due merely\n"
            "because nobody has edited it. A page never stamped behaves exactly as before.\n"
            "Each stamp is one frontmatter line, at most once per page per day."),
    },
    "sync_check": {
        "default": "off",
        "values": ["off", "cached", "fetch"],
        "summary": "At session start, say whether the vault is BEHIND its upstream (gt_sync).",
        "detail": (
            "off     no behind-check  (default)\n"
            "cached  compare with the remote-tracking ref already on disk -- no network,\n"
            "        but only as fresh as the last fetch (the line says how old that is)\n"
            "fetch   run one bounded `git fetch` first (a few seconds at most, never a\n"
            "        password prompt), then compare\n"
            "\n"
            "The push check says when this machine has commits origin lacks. The opposite\n"
            "-- origin has commits this machine lacks -- needs a fetch to see, and a fetch\n"
            "is network I/O at session start, which is why it is opt-in. Pull with\n"
            "/gt:gt-sync pull (fast-forward only; never merges or rebases)."),
    },
    "audit_reminder_days": {
        "default": "30",
        "values": ["0", "7", "30", "90"],
        "summary": "Ask to run the security audit when no full run has happened for this many days.",
        "detail": (
            "A full run is /gt:gt-allin with every member. Report only: gt says it is due at session\n"
            "start and Claude asks you; nothing runs by itself. 0 turns the reminder off (default 30)."),
    },
    "reminder_days": {
        "default": "7",
        "values": ["1", "3", "7", "14", "30"],
        "summary": "Reminders cover overdue items plus items due within this many days.",
        "detail": (
            "Overdue items are always included. A row of <vault>/deadlines.md due within\n"
            "this many days is included too  (default 7). Applies to the push channels\n"
            "(reminder_macos, reminder_relay, reminder_email); the session-start MUST DO\n"
            "block keeps its own 14-day window."),
    },
    "reminder_macos": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "Reminder channel: a macOS notification from the scheduled reminder job.",
        "detail": (
            "off  no notification  (default)\n"
            "on   the `reminder` job (gt_schedule.py install reminder) posts one macOS\n"
            "     notification listing overdue and near items. No credential.\n"
            "\n"
            "Setup and test: gt_reminder.py setup macos / gt_reminder.py check macos."),
    },
    "reminder_relay": {
        "default": "off",
        "values": ["off", "sms", "discord"],
        "summary": "Reminder channel: SMS or Discord through your notification relay.",
        "detail": (
            "off      nothing is sent  (default)\n"
            "sms      POST the reminder to your relay, routed to SMS\n"
            "discord  POST the reminder to your relay, routed to Discord\n"
            "\n"
            "The relay URL and any credential live in a mode-600 file written by your\n"
            "secrets store (~/.claude/golden-thread/reminder/relay.json), never here.\n"
            "Setup and test: gt_reminder.py setup relay / gt_reminder.py check relay."),
    },
    "reminder_email": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "Reminder channel: an email through your SMTP server.",
        "detail": (
            "off  nothing is sent  (default)\n"
            "on   the reminder job sends one email over SMTP (STARTTLS or SSL)\n"
            "\n"
            "Server, addresses and password live in a mode-600 file written by your secrets\n"
            "store (~/.claude/golden-thread/reminder/email.json), never here.\n"
            "Setup and test: gt_reminder.py setup email / gt_reminder.py check email."),
    },
    # ---- 0.18.1: execution (fast build loop, execution metrics, measured profile) ----
    "execution_metrics": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Record one row per execution of tests, pipeline steps and gt skills (gt_metrics.py).",
        "detail": (
            "on   every instrumented run -- tests/prun.py, a release pipeline step, a gt skill --\n"
            "     appends one row: process, duration, exit, units, parallelism, tokens where\n"
            "     known, machine, commit. Arguments are HASHED, never stored, and a value with a\n"
            "     credential shape is stored only as its hash  (default)\n"
            "off  nothing is recorded, by anything\n"
            "\n"
            "The rows live in the vault project's metrics/ folder (or ~/.claude/golden-thread/\n"
            "metrics/ for a project with no folder) and never leave the machine except through\n"
            "the vault. `/gt:gt-optimize --execution` reads them: a rolling baseline per process,\n"
            "regressions against it, and savings that are measured rather than assumed."),
    },
    "scoped_receipts": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "On a feature branch, accept a test receipt from the tests mapped to the changed files.",
        "detail": (
            "on   on a branch that is not the default branch, the commit guard accepts a\n"
            "     receipt from `tests/run.sh --affected` (prun.py --affected) for the files it\n"
            "     covered. The default branch, and every release gate, still need a FULL-suite\n"
            "     receipt  (default)\n"
            "off  every commit needs a full-suite receipt\n"
            "\n"
            "Why: gt 0.17.11 ran its ~2,400-test suite about eight times in one day, including\n"
            "for single-tool changes. The full suite stays required once per release."),
    },
    "test_tmpdir": {
        "default": "noindex",
        "values": ["off", "noindex"],
        "summary": "Where the test runner puts throwaway files (TMPDIR for prun.py).",
        "detail": (
            "off      leave TMPDIR as the system sets it\n"
            "noindex  (default since 0.21.0) a cache folder Spotlight and the sync agents ignore:\n"
            "         ~/Library/Caches/gt-tests.noindex on macOS, $XDG_CACHE_HOME/gt-tests\n"
            "         (else ~/.cache/gt-tests) elsewhere\n"
            "\n"
            "GT_TEST_TMPDIR=<path> overrides both for one run. On 2026-10-01 a full local run\n"
            "drove a Mac's load to 50-96: every throwaway install was file churn that the\n"
            "indexer, the sync agents and the virus scanner all reacted to. Known snag: a\n"
            "folder carrying com.apple.provenance refused copies from an Intel Homebrew Python\n"
            "(EPERM) -- `gt_doctor.py --only execution` reports a translated (Rosetta) shell."),
    },
    "runners": {
        "default": "",
        "values": None,
        "validate": "comma-separated ssh host aliases, or empty",
        "summary": "Remote hosts that may run tests and calibration (prun.py --hosts, gt_bench.py --hosts).",
        "detail": (
            "empty  no host is ever contacted  (default)\n"
            "a,b    these ssh aliases may receive a `git archive` of the COMMITTED tree (code\n"
            "       only -- nothing from the vault ever leaves the machine) and run tests or\n"
            "       the calibration workload there\n"
            "\n"
            "Opt-in by design: nothing is sent anywhere unless it is listed here. gt_bench.py\n"
            "--hosts measures each one; prun.py --hosts splits units across them, heaviest\n"
            "first, attributes every failure to its host, and reports an unreachable host as\n"
            "skipped -- never as passing."),
    },
    # install_demo was removed in 0.14.0: the demo is a module, and whether it is
    # installed is a module choice (install.sh --with/--without demo, recorded in
    # ~/.claude/golden-thread/install-choices.json). A user's install_demo key in
    # vault-config.json is left alone; a later migration removes it.
    # -- 0.18.1: memory and gt-optimize ------------------------------------------------
    "knowledge_access_log": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Log each Read of a Knowledge/ page to <vault>/usage/knowledge.jsonl (local, never committed).",
        "detail": (
            "on   the log_knowledge_read hook (PostToolUse on Read) appends one line per\n"
            "     Knowledge page read: page, short session id, date  (default)\n"
            "off  nothing is logged; gt-optimize's knowledge-unused finding then has no new\n"
            "     evidence and reports from whatever the log already holds\n"
            "\n"
            "Git shows when a page was WRITTEN, never whether anyone READ it, so a page written\n"
            "once and never consulted looked exactly like one read every week. The log lives\n"
            "in usage/, which the hook makes git-ignored with its own usage/.gitignore."),
    },
    "knowledge_unread_days": {
        "default": "90",
        "values": ["30", "60", "90", "180", "365"],
        "summary": "Days without a read before a Knowledge page is labelled unread.",
        "detail": (
            "gt-query labels such a match [unread since <date>] (and orders equally good\n"
            "matches by last use, then last read); gt-optimize lists such pages as review\n"
            "candidates. Nothing expires, moves or is hidden because of it. With no read log\n"
            "(usage/knowledge.jsonl) neither changes anything (gt_use.py, 0.21.0)."),
    },
    "knowledge_read_often": {
        "default": "10",
        "values": ["5", "10", "20", "40"],
        "summary": "Reads in 30 days that make a never-used Knowledge page a review candidate.",
        "detail": (
            "A page read at least this often in 30 days with no USE -- never cited by a later\n"
            "write-back, answered from, enforced or acted on (gt_use.py) -- is listed by\n"
            "gt-optimize as read often but never used. Core rules and pages marked\n"
            "`preventive: true` are never listed as unused: an obeyed rule never fires (0.21.0)."),
    },
    "optimize_session_days": {
        "default": "30",
        "values": ["7", "30", "90", "180"],
        "summary": "Window, in days, for gt-optimize's session member (prompt-cache cost).",
        "detail": (
            "How far back gt_optimize_session.py reads the Claude Code transcripts when\n"
            "classifying cache writes (cold / growth / expiry / invalid). --days overrides it\n"
            "for one run. A longer window catches a project untouched this month whose old\n"
            "sessions were the largest cost; a shorter one reflects current habits."),
    },
    "optimize_avoidable_pct": {
        "default": "50",
        "values": ["25", "50", "65", "75"],
        "summary": "gt_optimize_session.py --check with no PCT: exit 3 above this avoidable share.",
        "detail": (
            "The avoidable share is cache writes caused by expiry (a session idled past its\n"
            "cache lifetime) or invalidation (the cached prefix changed), as a percentage of\n"
            "all cache writes. `--check PCT` names a threshold for one run; this is the one\n"
            "used when PCT is left out."),
    },
    "memory_contradiction_check": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Whether /gt:gt-work checks memory notes it wrote against their neighbours for contradictions.",
        "detail": (
            "on   after write-back, gt_memory_check.py compares the memory notes written or\n"
            "     changed this session with same-topic notes in the project, and shows each\n"
            "     pair whose sentences disagree (enabled/disabled, a different value for the\n"
            "     same key) with a question for you. Nothing is changed  (default)\n"
            "off  the pass is skipped"),
    },
    "promotion_candidates": {
        "default": "on",
        "values": ["off", "on"],
        "summary": "Whether /gt:gt-work lists promotion candidates it can detect mechanically.",
        "detail": (
            "on   after write-back, gt_promote_detect.py lists memory notes edited in 3 of\n"
            "     the project's last 5 memory commits (-> research.md / decisions.md),\n"
            "     research.md sections that overlap another project's (-> Knowledge/), and\n"
            "     global-memory notes naming a project (gt_lint's global-scope-leak,\n"
            "     -> demotion). Nothing is promoted without your yes  (default)\n"
            "off  the pass is skipped"),
    },
    "promotion_overlap": {
        "default": "80",
        "values": ["60", "70", "80", "90"],
        "summary": "Token overlap (%) at which two projects' research.md sections are a Knowledge/ candidate.",
        "detail": (
            "Overlap is the shared distinct words of two sections over the smaller section's\n"
            "distinct words (no stemming). Lower finds more, and more noise."),
    },
    # -- the validation host (0.18.1): gt_check.py runs module checkers, gt_apply.py
    #    writes the fixes they propose. --
    "commit_checks": {
        "default": "off",
        "values": ["off", "on"],
        "summary": "Refuse a `git commit` whose staged content no passing gt_check.py run covers.",
        "detail": (
            "off  commits behave exactly as before; checkers run only when asked  (default)\n"
            "on   the commit guard refuses a commit unless every staged file's EXACT staged\n"
            "     bytes appear in a gt_check.py receipt on which every applicable checker\n"
            "     passed. Run `gt_check.py run --staged`, then commit.\n"
            "\n"
            "One guard for every module's checkers, not one hook per module. `cannot-check`\n"
            "(a missing tool, a timeout, malformed output) is not a pass. Per commit:\n"
            "GT_CHECK_GATE=off git commit ...; per repo: `.gt-no-test-gate`."),
    },
    "addon_fixes": {
        "default": "propose",
        "values": ["off", "propose", "apply"],
        "summary": "What happens to the fixes a checker proposes: ignored, listed for you, or applied.",
        "detail": (
            "off      proposals are discarded; findings are reported as before\n"
            "propose  proposals are kept and shown with their diffs; nothing changes until\n"
            "         you run `gt_apply.py apply <id>` (or --all)  (default)\n"
            "apply    after a check run, proposals are applied automatically -- but only a\n"
            "         FIRST-PARTY checker's (its script matches the release MANIFEST); any\n"
            "         other is capped at propose, and the output says so\n"
            "\n"
            "Every apply re-reads the file under a lock and writes only if its hash still\n"
            "equals the one the checker examined; runs EVERY applicable checker on a staged\n"
            "copy first; refuses protected paths, files claimed by another live session,\n"
            "files outside the checker's findings, and content rules (exec bits, new files,\n"
            "symlinks, invisible Unicode, secret/scrub matches, size, HTML scripts and new\n"
            "hosts). Applied fixes are left uncommitted; `gt_apply.py undo <id>` restores."),
    },
    "addon_fix_size_limit": {
        "default": "16k",
        "values": ["1k", "4k", "16k", "64k", "256k"],
        "summary": "Largest size change (bytes added or removed) one add-on fix may make.",
        "detail": (
            "A formatter's fix is usually small. A proposal that grows or shrinks a file by\n"
            "more than this is refused by gt_apply.py whatever its grant -- a fix that\n"
            "large is a rewrite, and a rewrite needs a person.  (default 16k)"),
    },
}

# -- Models and cost (0.21.0) ----------------------------------------------------------------
HINTS_GROUP = "Hints"
HINTS_ORDER = ("vault_hints", "next_step_hints", "prompt_hints", "hints_as_choices", "terminal_offer", "speak_results",
               "load_receipt", "global_memory_budget")
MODELS_GROUP = "Models and cost"
SETTINGS["model_profile"] = {
    "default": "inherit",
    "values": ["average", "very-high", "inherit"],
    "summary": "The model and effort each skill runs at (a profile); applied at once.",
    "detail": (
        "average    fast skills haiku, balanced sonnet medium, deep opus high  (intent pack)\n"
        "very-high  opus xhigh everywhere\n"
        "inherit    gt writes nothing: every skill runs on the session's model  (default)\n"
        "\n"
        "Kept with the install choices (install-choices.json), not in vault-config.json:\n"
        "`set model_profile X` records the choice and re-applies it to the installed skills and\n"
        "agents, exactly as `gt_model_policy.py choose X` then `apply`. Per-skill and per-agent\n"
        "overrides, with each agent's cost and calibration verdict: /gt:gt-settings models."),
    "group": MODELS_GROUP,
    "plain": {
        "intro": (
            "Claude comes in sizes: small models are quick and cheap, large ones think harder and "
            "cost more. gt's skills are of different kinds, and this picks which size each one runs "
            "on. It changes cost and speed, never what Claude is allowed to do."),
        "options": {
            "average": {
                "summary": "Quick jobs on a small model, balanced ones on a middle model, deep ones on the large model.",
                "who": "Most people: good answers where they matter, low cost where they do not.",
                "without_asking": "Each gt skill picks its model for you.",
                "still_asks": "Nothing; you can still set one skill's model yourself.",
                "example": "Filing a note uses the small model; reviewing a design uses the large one.",
                "trade_off": "A cheap, sensible mix, with the occasional job that would have been better on a bigger model.",
            },
            "very-high": {
                "summary": "The large model at high effort for every skill.",
                "who": "People who want the best answer every time and do not mind the cost or the wait.",
                "without_asking": "Every gt skill runs on the largest model.",
                "still_asks": "Nothing.",
                "example": "Filing a note uses the large model too.",
                "trade_off": "The best quality, the slowest and the most expensive.",
            },
            "inherit": {
                "summary": "gt chooses nothing: every skill uses whatever model your session is on.",
                "who": "People who already manage models themselves.",
                "without_asking": "Nothing; gt leaves the choice alone.",
                "still_asks": "Nothing.",
                "example": "You start a session on the middle model: every skill uses it.",
                "trade_off": "Full control and no tuning from gt.",
            },
        },
        "recommended": "average",
        "not_sure": "Choose average. It is the setting gt is tested with, and it keeps routine work cheap.",
        "change_later": "Run /gt:gt-settings models profile <name> in Claude (or gt_settings.py set model_profile <name>); it applies at once.",
    },
}
# -- Tokens and replies (0.21.0, items 37, 39, 42, 43) ---------------------------------------
TOKENS_GROUP = "Tokens and replies"
TOKENS_ORDER = ("usage_plan", "token_profile", "reply_length", "allowance_note", "allowance_note_threshold",
                "context_nudge", "console_clear_hint")

# Row #43 of the 0.21.0 plan, exactly: one choice sets these seven settings. `model_profile` for
# minimum is the shipped `average` profile (the cheapest profile gt has); standard also applies the
# stored calibration verdicts, if any; maximum is `very-high`. skeptic_pass/vault_hints are on/off
# for standard, off/off for minimum and on/on for maximum. NOTE: standard is NOT the registry
# defaults -- five of its seven differ from them (model_profile inherit, reply_length normal,
# vault_hints on, expiry_guard warn-only, model_calibration off are the registry defaults). So a
# machine where nothing was written reads 'manual (based on standard)'; the installer writes the
# profile (it compares the STORED token_profile, not `get`, which answers the default -- fix B1).
# `standard` was called `calibrated` until 0.22.0 (owner, 2026-10-25): the name claimed a measurement
# the fixed bundle never had. A stored `calibrated` still reads as `standard` (LEGACY_VALUES below).
TOKEN_PROFILES = {
    "minimum": {"model_profile": "average", "reply_length": "terse", "skeptic_pass": "off",
                "vault_hints": "off", "expiry_guard": "auto", "ingest_specialists": "on",
                "model_calibration": "off"},
    "standard": {"model_profile": "average", "reply_length": "brief", "skeptic_pass": "on",
                 "vault_hints": "off", "expiry_guard": "auto", "ingest_specialists": "on",
                 "model_calibration": "report"},
    "maximum": {"model_profile": "very-high", "reply_length": "normal", "skeptic_pass": "on",
                "vault_hints": "on", "expiry_guard": "warn-only", "ingest_specialists": "on",
                "model_calibration": "report"},
}


# A value an older release stored under a name this release renamed: read as the new name, one line
# per rename, in `get` (a stored value must not break a vault). {setting: {stored: current}}
LEGACY_VALUES = {"token_profile": {"calibrated": "standard"}}

SETTINGS["token_profile"] = {
    "default": "standard",
    "values": ["minimum", "standard", "maximum", "manual"],
    "summary": "One choice that sets seven token-related settings together: minimum, standard "
               "or maximum (0.21.0; `standard` was called `calibrated` before 0.22.0).",
    "detail": (
        "minimum     model_profile average, reply_length terse, skeptic_pass off, vault_hints off,\n"
        "            expiry_guard auto, ingest_specialists on, model_calibration off\n"
        "standard    model_profile average (and any stored calibration verdicts applied), reply_length\n"
        "            brief, skeptic_pass on, vault_hints off, expiry_guard auto, ingest_specialists\n"
        "            on, model_calibration report  (default; a fixed set, not tuned to your use)\n"
        "maximum     model_profile very-high, reply_length normal, skeptic_pass on, vault_hints on,\n"
        "            expiry_guard warn-only, ingest_specialists on, model_calibration report\n"
        "manual      gt sets nothing; every setting is yours\n"
        "\n"
        "Choosing a profile writes those seven settings now. Change any one of them afterwards and\n"
        "`show` reads 'manual (based on <profile>)' -- the profile you chose is kept, and changing the\n"
        "setting back restores its name. Shown at the top of /gt:gt-settings."),
    "group": TOKENS_GROUP,
    "plain": {
        "intro": (
            "Claude's work costs tokens, which is your plan's allowance or your bill. Seven of gt's "
            "settings trade quality against that cost: which model size each skill uses, how long "
            "replies are, whether a second agent double-checks your notes, whether gt suggests pages, "
            "how an idle session is trimmed, whether helper agents are used for imports, and whether "
            "gt tests its own model choices. This picks all seven at once."),
        "options": {
            "minimum": {
                "summary": "Spend as little as possible: short answers, no double-checking, the cheaper models.",
                "who": "People watching their allowance closely.",
                "trade_off": "The lowest cost, with the shortest replies and the least checking."},
            "standard": {
                "summary": "The default set: brief answers, checking on, and gt reports on its own model choices (the default).",
                "who": "Most people.",
                "trade_off": "A modest extra cost now and then, when gt re-tests its model choices, in return for models that fit the work."},
            "maximum": {
                "summary": "Quality first: the largest model, full-length answers, page suggestions on.",
                "who": "People who want the best answer every time and do not mind the cost.",
                "trade_off": "The best quality, the highest cost and the most to read."},
            "manual": {
                "summary": "gt picks nothing; you set each of the seven yourself.",
                "who": "People who already tune these settings by hand.",
                "trade_off": "Full control, and nothing is kept in step for you."},
        },
        "recommended": "standard",
        "not_sure": "Choose standard. It keeps replies short and tests its own choices, and every one of the seven can still be changed alone.",
        "change_later": "Run /gt:gt-settings token_profile <minimum|standard|maximum> in Claude (or gt_settings.py set token_profile <value>); it takes effect at once.",
    },
}
SETTINGS["reply_length"] = {
    "default": "normal",
    "values": ["normal", "brief", "terse"],
    "summary": "How long Claude's replies are: normal, brief (about 5 lines, answer first) or terse "
               "(one or two sentences) (0.21.0).",
    "detail": (
        "normal  nothing is added  (default)\n"
        "brief   the per-turn hook adds one line: answer first, keep the reply to about 5 lines unless\n"
        "        the user asks for more\n"
        "terse   one line: answer first, in one or two sentences, no preamble or recap\n"
        "\n"
        "It asks Claude, it does not cut Claude off: a reply that needs more says so, and 'tell me more'\n"
        "always gets more. Works in the terminal and in Claudian. One line of context per turn."),
    "group": TOKENS_GROUP,
    "plain": {
        "intro": (
            "Claude can answer at length or briefly. This asks it to give the answer first and keep the "
            "reply short, so you read less and spend less. It changes only how much Claude writes, never "
            "what it does, and you can always ask for more."),
        "options": {
            "normal": {"summary": "Claude answers as it normally would."},
            "brief": {"summary": "The answer first, then about five lines at most unless you ask for more."},
            "terse": {"summary": "The answer first, in one or two sentences, with no preamble or recap."},
        },
        "recommended": "brief",
        "not_sure": "Choose brief. Most answers fit in five lines, and 'tell me more' is one sentence away.",
        "change_later": "Run /gt:gt-settings reply_length <normal|brief|terse> in Claude (or gt_settings.py set reply_length <value>); it applies from the next message.",
    },
}
SETTINGS["allowance_note"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "Above allowance_note_threshold, replies carry your last saved 5-hour and weekly allowance "
               "(0.21.0).",
    "detail": (
        "on   when the last saved 5-hour or weekly reading is at or above the threshold, the per-turn\n"
        "     hook adds one line with both figures and their age, so Claude says so in its answer\n"
        "     (default). For apps with no status line, Claudian above all.\n"
        "off  nothing is added\n"
        "\n"
        "The reading is the usage module's latest.json (written each time a terminal session renders\n"
        "its status line); the age says how old it is. A window that has reset since is not quoted.\n"
        "Without the usage module there is no reading and nothing is added."),
    "group": TOKENS_GROUP,
    "plain": {
        "intro": (
            "Your plan has a 5-hour and a weekly allowance. Claudian cannot show them, so when you are "
            "close to a limit gt asks Claude to mention the last figure it saved, and how old it is, in "
            "its answer. Nothing is said while you are below the threshold."),
        "options": {
            "on": {"summary": "Mention the saved allowance in replies once it is at or above the threshold."},
            "off": {"summary": "Never add the allowance to replies."},
        },
        "recommended": "on",
        "not_sure": "Leave it on. It is silent until you are near a limit.",
        "change_later": "Run /gt:gt-settings allowance_note <on|off> in Claude (or gt_settings.py set allowance_note <value>).",
    },
}
SETTINGS["allowance_note_threshold"] = {
    "default": "90",
    "values": ["50", "70", "80", "90", "95"],
    "summary": "The percent of the 5-hour or weekly allowance at which replies start to carry it (0.21.0).",
    "detail": (
        "The allowance note speaks once either the 5-hour or the weekly saved reading is at or above\n"
        "this percent. 90 is the default; 50 speaks early, 95 only when you are nearly out."),
    "group": TOKENS_GROUP,
    "plain": {
        "intro": "How close to a limit you must be before Claude mentions your allowance in its answers.",
        "options": {
            "50": {"summary": "From half the allowance used."},
            "70": {"summary": "From 70% used."},
            "80": {"summary": "From 80% used."},
            "90": {"summary": "From 90% used (the default)."},
            "95": {"summary": "Only when you are nearly out, 95% used."},
        },
        "recommended": "90",
        "not_sure": "Leave it at 90: late enough to be rare, early enough to act.",
        "change_later": "Run /gt:gt-settings allowance_note_threshold <percent> in Claude (or gt_settings.py set allowance_note_threshold <value>).",
    },
}
SETTINGS["usage_plan"] = {
    "default": "off",
    "values": ["off", "min", "max", "custom"],
    "summary": "One choice for the token-saving settings: min (the safe few), max (all of them), off (puts back what "
               "you had), custom (yours) (0.22.1).",
    "detail": (
        "off     no plan. Choosing it puts every setting the plan changed back to where it was (a setting that was\n"
        "        never stored is removed, so its default applies again)  (default)\n"
        "min     the safe few: cut_handoff facts, cut_kind clear, cut_advisor suggest, expiry_guard auto, context_nudge 30\n"
        "max     min plus token_profile minimum, farm_first yes, farm_ladder on, farm_share on, expiry_guard.handoff_pickup on,\n"
        "        auto_compact 250000 and auto_clear shadow. auto_clear is never set to on by a plan: that needs its own proof first\n"
        "custom  you chose the settings yourself; a plan writes nothing and gt keeps none in step\n"
        "\n"
        "min and max save the current values first (the first time you leave off), then write the group. Change one\n"
        "of the settings afterwards, by `set` or by editing the file, and the plan reads `custom (based on max)`;\n"
        "change it back and it reads max again. A setting whose module is off (farm_ladder, farm_share) is\n"
        "skipped and listed, never an error. `gt_settings.py usage-plan changes` lists what was changed, what each\n"
        "was before, and the command that undoes it. Not the same as token_profile: that one trades answer quality\n"
        "against tokens (its maximum spends more); this one is about saving. max includes token_profile minimum."),
    "change_later": "Run /gt-usage:usage-plan <off|min|max> in Claude (or gt_settings.py set usage_plan <value>); it takes effect at once.",
}
SETTINGS["context_nudge"] = {
    "default": "40",
    "values": None,
    "validate": "off, or a whole number 20 to 90",
    "summary": "When this session's context reaches this percent, say once that it is large and "
               "suggest closing it and starting fresh (0.21.4).",
    "detail": (
        "off     never\n"
        "20-90   at that percent of the context window, the per-turn hook shows one line: every\n"
        "        reply re-sends the whole session, so close the thread (/gt:gt-close) and start a\n"
        "        fresh session, or /compact; Claude is asked to suggest it once, at a break.\n"
        "        Said again only every 15 points above it (40, 55, 70, 85), never every turn\n"
        "        (default 40)\n"
        "\n"
        "Reads the same per-session context reading as the state write (gt_state.py), which\n"
        "needs the usage module's status line; without a reading nothing is said. A value that\n"
        "is not off or 20-90 is read as the default. Independent of the state write near the end\n"
        "of the window, which this does not change."),
    "group": TOKENS_GROUP,
    "plain": {
        "intro": (
            "Every reply Claude writes re-reads the whole conversation, so a long session costs more "
            "per message the longer it runs. This tells you once, when the session passes a size, "
            "that closing it and starting a fresh one would be cheaper."),
        "options": {
            "off": {"summary": "Never mention the session's size."},
            "40": {"summary": "Mention it at 40% of the context window, then every 15 points (the default)."},
            "60": {"summary": "Mention it later, at 60%, for people who keep long sessions on purpose."},
        },
        "recommended": "40",
        "not_sure": "Leave it at 40. It speaks a handful of times in a long session and never blocks anything.",
        "change_later": "Run /gt:gt-settings context_nudge <off|20-90> in Claude (or gt_settings.py set context_nudge <value>).",
    },
}
SETTINGS["console_clear_hint"] = {
    "default": "10",
    "values": None,
    "validate": "off, or a whole number 2 to 100",
    "summary": "In the Console's hint bar, suggest handing off and clearing every this many of your messages (0.23.0).",
    "detail": (
        "off     never show the hint\n"
        "2-100   after that many of your messages since the last clear, the hint bar says a hand-off and\n"
        "        clear would save tokens (a short session is cheap and loses nothing: jobs and answers are\n"
        "        kept on disk). It is a hint only; nothing clears by itself because of it  (default 10)"),
    "change_later": "Run /gt:gt-settings console_clear_hint <off|2-100> in Claude (or gt_settings.py set console_clear_hint <value>).",
}
# -- The hint bar (0.23.0, execution plan 10.1): one short hint in the Console's title bar, picked by gt_console_hints
# from state the console already holds. The master switch, and the thresholds the plan says are settings. Each
# default is the picker's own figure, so nothing changes until the owner sets one.
SETTINGS["console_hints"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "Show one short hint in the Console's title bar (and on the phone page) when something is worth a look (0.23.0).",
    "detail": (
        "off  no hint is ever shown\n"
        "on   one hint at a time, the first that applies: an approval waiting, a job that needs you, the context\n"
        "     filling up, a session due a clear, cost near its cap, slow thinking on a local model, a long idle\n"
        "     (default)\n"
        "A hint says \"consider\": it never blocks and never acts, and its x hides it until a different one\n"
        "applies. The figures are settings: console_hint_context_percent, console_hint_idle_minutes,\n"
        "console_hint_cost_percent and console_clear_hint."),
    "plain": {
        "intro": ("The gt Console can show one short line in its title bar when something is worth a look: the "
                  "conversation is getting full, the session has sat idle long enough that the next message costs "
                  "more, an approval is waiting. It costs no tokens and decides nothing for you."),
        "options": {
            "off": {"summary": "No hints in the Console or on the phone page."},
            "on": {"summary": "One hint at a time, which you can dismiss (the default)."},
        },
        "recommended": "on",
        "not_sure": "Leave it on: a hint only suggests, and its x hides it.",
        "change_later": "gt_settings.py set console_hints <off|on>, or the Settings page (one press, no Touch ID).",
    },
}
for _name, _dflt, _lo, _hi, _what, _unit in (
        ("console_hint_context_percent", "60", 20, 95,
         "the conversation fills this much of the model's context window", "percent"),
        ("console_hint_idle_minutes", "10", 1, 240,
         "the session has been idle this long (the prompt cache may have expired)", "minutes"),
        ("console_hint_cost_percent", "80", 20, 100,
         "the session's cost reaches this much of its cap", "percent")):
    SETTINGS[_name] = {
        "default": _dflt,
        "values": None,
        "validate": "a whole number %d to %d (%s)" % (_lo, _hi, _unit),
        "range": (_lo, _hi),
        "summary": "The Console's hint bar speaks when %s (0.23.0)." % _what,
        "detail": (
            "%d-%d   the hint appears once %s  (default %s)\n"
            "It is a hint only: nothing is cut, stopped or changed because of it. console_hints off silences\n"
            "every hint whatever this says." % (_lo, _hi, _what, _dflt)),
        "plain": {
            "intro": ("One of the figures behind the Console's hint bar: the hint appears when %s. A lower number "
                      "speaks sooner, a higher one later." % _what),
            "options": {},
            "recommended": _dflt,
            "change_later": "gt_settings.py set %s <%d-%d>, or the Settings page (one press, no Touch ID)." % (_name, _lo, _hi),
        },
    }
CONSOLE_HINT_THRESHOLDS = ("console_hint_context_percent", "console_hint_idle_minutes", "console_hint_cost_percent")
USAGE_ALERT_KEYS = ("usage_alert_five_hour", "usage_alert_weekly", "usage_alert_spend", "usage_alert_context")
for _name, _what in zip(USAGE_ALERT_KEYS, ("the 5-hour allowance", "the weekly allowance", "the monthly spend limit",
                                           "the context window")):
    SETTINGS[_name] = {
        "default": "0",
        "values": None,
        "validate": "a whole number 0 to 100 (percent; 0 follows usage_alert)",
        "range": (0, 100),
        "summary": "The usage line speaks once %s reaches this percent (0.23.0)." % _what,
        "detail": ("0      use the level chosen in usage_alert  (default)\n"
                   "1-100  the usage line speaks once %s reaches this percent\n"
                   "It is a message only: nothing is stopped or changed by it." % _what),
        "plain": {
            "intro": ("Your own alert number for %s: the usage line speaks once it reaches this percent. 0 means use the "
                      "level chosen in usage_alert. Nothing is stopped or changed by it." % _what),
            "options": {},
            "recommended": "0",
            "change_later": "gt_settings.py set %s <0-100>, or the Settings page." % _name,
        },
    }

# Independent colour thresholds for the three usage meters (owner, 2026-12-27). These do not affect the
# usage_alert_* settings: alerts and meter colours are deliberately separate choices.
METER_DEFAULTS = {"yellow": "50", "red": "70"}
# The context meter has its own defaults; five_hour and weekly keep METER_DEFAULTS.
CONTEXT_METER_DEFAULTS = {"yellow": "21", "red": "25"}


def _meter_defaults(meter):
    """The default {yellow, red} of one meter ("context", "five_hour", "weekly")."""
    return CONTEXT_METER_DEFAULTS if meter == "context" else METER_DEFAULTS


METER_SETTING_KEYS = tuple(
    "meter_%s_%s" % (_meter, _colour)
    for _meter in ("context", "five_hour", "weekly")
    for _colour in ("yellow", "red")
)
for _meter, _what in (
        ("context", "context"),
        ("five_hour", "5-hour allowance"),
        ("weekly", "weekly allowance")):
    for _colour in ("yellow", "red"):
        _name = "meter_%s_%s" % (_meter, _colour)
        _defaults = _meter_defaults(_meter)
        SETTINGS[_name] = {
            "default": _defaults[_colour],
            "values": None,
            "validate": "a whole number 1 to 100 (percent; yellow must be below red)",
            "summary": "The %s meter turns %s at this percent (0.23.0)." % (_what, _colour),
            "detail": (
                "1-100  the %s meter turns %s at this whole percentage\n"
                "Below yellow it is green; yellow must be below red. An incomplete or invalid pair uses that\n"
                "meter's defaults (yellow %s, red %s). This changes colours only; usage_alert_* still controls alerts."
                % (_what, _colour, _defaults["yellow"], _defaults["red"])),
            "plain": {
                "intro": ("Choose when the %s meter changes colour. Below yellow it is green; yellow is the early "
                          "warning and red is the high-water mark. This does not change alerts." % _what),
                "options": {},
                "recommended": _defaults[_colour],
                "change_later": "gt_settings.py set %s <1-100>, or the Settings page." % _name,
            },
        }

SETTINGS["console_quick_ask"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "Show Quick Ask in the Console for one-off questions (0.23.0).",
    "detail": ("off  hide Quick Ask and refuse its requests\n"
               "on   offer Quick Ask on the unlocked Console (default)\n"
               "Quick Ask does not add to the current session or save its answer. Hosted engines may require approval."),
    "plain": {
        "intro": "Ask one question without adding it to your Console conversation. The answer is not saved by gt.",
        "options": {
            "off": {"summary": "Hide Quick Ask and refuse its requests."},
            "on": {"summary": "Offer Quick Ask in the unlocked Console (the default)."},
        },
        "recommended": "on",
        "change_later": "gt_settings.py set console_quick_ask <off|on>, or the Settings page (one press, no Touch ID).",
    },
}
QUICK_ASK_CAP_SETTING = "console_quick_ask_cap_usd"
SETTINGS[QUICK_ASK_CAP_SETTING] = {
    "default": "0.05",
    "values": None,
    "validate": "a nonnegative decimal amount in US dollars (up to 32 characters; 0 disables hosted Quick Ask)",
    "summary": "Cap spending per hosted Quick Ask (0.23.0).",
    "detail": ("The per-question cap is 0.05 US dollars by default. Set it to 0 to disable hosted Quick Ask. "
               "An invalid configured cap disables hosted Quick Ask rather than granting spend. "
               "The cap does not bypass the broker's own limits or approvals. Change it at a terminal: raising it "
               "asks for you (presence), lowering it does not. The Settings page cannot change it."),
}
SETTINGS["hints_as_choices"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "After a gt command, also offer 2-3 next steps as a clickable question (0.21.0).",
    "detail": (
        "on   the per-turn hook adds one line asking Claude to end a gt command with ONE question\n"
        "     (AskUserQuestion) that offers 2-3 next steps and lets you type your own. The steps come\n"
        "     from the same next-step data as the 'Next:' line (gt_hints.py choices <command>). It\n"
        "     works in the terminal and in Claudian. One line of context per turn.  (default)\n"
        "off  no question; the text 'Next:' line (next_step_hints) is unaffected either way"),
    "plain": {
        "intro": (
            "After a gt command finishes, Claude can offer the usual next steps as buttons you click, "
            "with room to type something else. The plain 'Next:' line under the reply stays as it is."),
        "options": {
            "on": {"summary": "Offer two or three next steps as a clickable question after a gt command."},
            "off": {"summary": "No question; only the 'Next:' line."},
        },
        "recommended": "on",
        "not_sure": "Leave it on. You can always ignore the question and type what you want.",
        "change_later": "Run /gt:gt-settings hints_as_choices <on|off> in Claude (or gt_settings.py set hints_as_choices <value>).",
    },
}
SETTINGS["cut_advisor"] = {
    "default": "off",
    "values": ["off", "suggest"],
    "summary": "After a reply, tell you when cutting the session (clear plus handoff, or compact) would pay back (0.22.0).",
    "detail": (
        "suggest  a hook after each reply, with no model call and no tokens, looks up the session's size and\n"
        "         pace in a measured table and, when a cut would save money, shows ONE line to you with the\n"
        "         handoff level that saved most. It never cuts. The table was measured on Sonnet 5.5 with\n"
        "         short prompts and short replies, one run per cell: a suggestion says it is an estimate, and\n"
        "         other models get nothing. Not repeated within 8 replies; nothing after three cuts.\n"
        "off      nothing  (default; replay on real sessions is not done yet)\n"
        "`gt_cut_advisor.py why` shows the last decision with its inputs; `status` shows runs and milliseconds."),
    "plain": {
        "intro": (
            "Long conversations get expensive. This watches how big yours is and how fast you are working, and "
            "when starting fresh from a short summary would save money it says so once, in a line only you see."),
        "options": {
            "suggest": {"summary": "Show a one-line suggestion when a cut would pay back. It never cuts by itself."},
            "off": {"summary": "No suggestions."},
        },
        "recommended": "off",
        "not_sure": "Leave it off until you have seen it described; turning it on only adds a line you can ignore.",
        "change_later": "Run /gt:gt-settings cut_advisor <off|suggest> in Claude (or gt_settings.py set cut_advisor <value>).",
    },
}
SETTINGS["auto_clear"] = {
    "default": "off",
    "values": ["off", "shadow", "on"],
    "summary": "Score, after each reply, whether clearing the session would pay back; shadow only logs, `on` clears for you once the log has proved the rule (0.22.0).",
    "detail": (
        "shadow   a hook after each reply, with no model call, applies the rule 'clear when the next prompt's cost\n"
        "         exceeds the cycle's running average including the clear' to the session's context sizes and\n"
        "         appends one line to a decision log. It never clears and shows you nothing.\n"
        "         `gt_auto_clear.py replay --save` runs the rule in force over each logged session and scores\n"
        "         its cuts against hindsight.\n"
        "on       the same, and when the rule says clear the mod saves a handoff and facts and clears the\n"
        "         session at the end of the turn (never with cut_handoff none, never while a background task\n"
        "         runs). Refused until a saved shadow score covers 5 or more sessions on the model in use with a\n"
        "         mean regret of 4.0 points or less (regret: what the rule in force spends beyond the best clears\n"
        "         in hindsight, in points of the never-clear cost). The saved score is refused when the floor\n"
        "         or margin changes (run replay --save again). The score never expires but is tied to its\n"
        "         model. Turning it on shows what it does and asks you to type a word, at a terminal; the\n"
        "         refusal says what to run. No clear is made in the last 2 prompts when the end is known (the\n"
        "         hook cannot know it).\n"
        "off      nothing  (default)\n"
        "Measured on Sonnet 5.5 only, floor 100K tokens (`auto_clear_floor`); other models are logged as not\n"
        "measured and never cleared. Not measured at all: behaviour below 100K, handoff levels H0 to H3, Opus\n"
        "live blind runs, and whether the cold-start cost is stable. `gt_auto_clear.py matrix` shows what the\n"
        "measured sets say, and where they stop."),
    "plain": {
        "intro": ("This watches, after each reply, whether starting fresh from a summary would save money. "
                  "In shadow it only keeps a private log. Once the log has shown it picks well on your own "
                  "sessions, `on` lets it do the clear for you."),
        "options": {
            "shadow": {"summary": "Keep a private log of what the rule would have done. Nothing is cleared."},
            "on": {"summary": "Clear for you when the rule says so, after saving a handoff. Refused until the log has proved the rule."},
            "off": {"summary": "No log."},
        },
        "recommended": "off",
        "not_sure": "Leave it off; turning on shadow only adds a small log file.",
        "change_later": "Run /gt:gt-settings auto_clear <off|shadow|on> in Claude (or gt_settings.py set auto_clear <value>).",
    },
}
SETTINGS["auto_clear_floor"] = {
    "default": "100000",
    "values": None,
    "validate": "a whole number of tokens, 100000 or more",
    "summary": "The context size below which the auto-clear policy never clears (default 100000, the lowest size measured).",
    "detail": (
        "Tokens of context (input + cache read + cache write of the last reply). The auto-clear policy never\n"
        "recommends or makes a clear below it. 100000 is the lowest value, because nothing below it was measured\n"
        "except one Sonnet 5.5 point at 5.7% of the window; a lower value is refused. Raise it to clear less\n"
        "often. A floor you set beats the one `gt_auto_clear.py calibrate` learned."),
}
SETTINGS["console_approval"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Let a message from the gt Console count as your own answer to what Claude asks you to approve (0.23.0).",
    "detail": (
        "on   the per-turn hook adds one standing line: a message that starts \"From the gt Console:\" is your\n"
        "     own answer to an approval Claude asked for (apply a reviewed, tested patch to a build branch,\n"
        "     accept a finding, go or no-go on a step), and also a push, merge, release, install or deploy.\n"
        "     It never widens what Claude was asked and never changes settings, and tests must still pass\n"
        "     first. Claude Code labels console messages as not typed by you; this setting is how you tell\n"
        "     Claude that, for the console, the label is wrong. Any local session that can send a message\n"
        "     starting with those words would count, so turn it on only on a machine you control. It does\n"
        "     not answer Claude Code's own permission prompts: the console types those at the prompt.\n"
        "off  a console message is never an approval: you answer in Claude itself\n"
        "The installer turns it on; unset (never installed with the question), it reads off."),
    "plain": {
        "intro": (
            "gt's console can send Claude your answers. Claude Code marks those messages as coming from another "
            "session, so Claude does not take them as your approval unless you allow it here."),
        "options": {
            "on": {"summary": "A message from the gt Console counts as your answer to what Claude asks."},
            "off": {"summary": "Only what you type in Claude itself counts."},
        },
        "recommended": "on",
        "not_sure": "Leave it on if only you use this machine. Turn it off if other people or other sessions can send messages here.",
        "change_later": "Run /gt:gt-settings console_approval <on|off> in Claude (or gt_settings.py set console_approval <value>).",
    },
}
SETTINGS["terminal_offer"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "When Claude needs you to run a command, offer to open a terminal window with it (0.22.0).",
    "detail": (
        "on   the per-turn hook adds one line asking Claude, whenever it needs you to run a command in a\n"
        "     terminal, to show the exact command and ask one yes/no question. Only a yes opens a new\n"
        "     terminal window (iTerm2 or Terminal on a Mac, cmd on Windows, the first terminal found on\n"
        "     Linux) holding that command, so you need not copy and paste it. gt never runs the command\n"
        "     itself: you watch it run, and the window waits for a key before it closes. A command with a\n"
        "     credential in it is refused. Thinned like the other standing lines.  (default)\n"
        "off  Claude gives you the command to paste"),
    "plain": {
        "intro": (
            "Sometimes Claude needs you to run a command yourself. With this on, it asks 'Open a terminal "
            "window with this command?' and, if you say yes, a window opens with the command ready to run."),
        "options": {
            "on": {"summary": "Ask first, then open a terminal window with the command."},
            "off": {"summary": "Just show the command to copy."},
        },
        "recommended": "on",
        "not_sure": "Leave it on. Nothing opens unless you say yes, and you see the command before it runs.",
        "change_later": "Run /gt:gt-settings terminal_offer <on|off> in Claude (or gt_settings.py set terminal_offer <value>).",
    },
}
SETTINGS["speak_results"] = {
    "default": "off",
    "values": ["off", "needs", "on"],
    "summary": "Speak aloud when Claude needs you, and optionally each result too (0.23.0).",
    "detail": (
        "off    silent.  (default)\n"
        "needs  a hook (gt_turn_notes.py, no model step) speaks one short fixed sentence in the background\n"
        "       whenever Claude is waiting on you: a permission request, a question, or a reply that ends\n"
        "       with a question. It says only what kind of thing is needed: never a path, a command, message\n"
        "       text, a secret or a name.\n"
        "on     needs, and Claude also speaks each result aloud, numbers and verdicts but not file paths.\n"
        "Nothing is spoken in a headless run or on a machine with no speech command (say, spd-say,\n"
        "espeak-ng, espeak, or PowerShell's System.Speech)."),
    "plain": {
        "intro": "Choose whether Claude speaks aloud, and when.",
        "options": {
            "off": {"summary": "Keep everything silent."},
            "needs": {"summary": "Say a short sentence whenever Claude needs you to do something."},
            "on": {"summary": "That, and speak each result, including numbers and verdicts, but not file paths."},
        },
        "recommended": "off",
        "not_sure": "Choose needs if you step away while Claude works; leave it off if you prefer silence.",
        "change_later": "Run /gt:gt-settings speak_results <off|needs|on> in Claude (or gt_settings.py set speak_results <value>).",
    },
}
SETTINGS["ui_claude_requests"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "Let the local gt_ui page send requests to Claude (0.23.0).",
    "detail": (
        "off  the page only shows status; a row that needs action shows its command to copy and a button\n"
        "     that opens an empty terminal window. The page cannot send anything to Claude.\n"
        "on   the page may also queue a request for Claude (an Ask-Claude button and a requests tray). Claude\n"
        "     reads it only while a session is listening, shows it to you and asks first; nothing runs\n"
        "     because the page asked. Turning it on widens what the page can reach, so with gt unlock on it\n"
        "     needs a fresh confirmation, and only you can turn it on (no page route can)."),
    "plain": {
        "intro": "The gt dashboard page can show status only, or also let you hand a task to Claude.",
        "options": {
            "off": {"summary": "Status only. Commands are shown to copy into a terminal."},
            "on": {"summary": "The page can also queue a request for Claude, which asks you before acting."},
        },
        "recommended": "on",
        "not_sure": "Leave it on. Claude still asks you before it acts on anything the page queued.",
        "change_later": "Run /gt:gt-settings ui_claude_requests <on|off> in Claude (or gt_settings.py set ui_claude_requests <value>).",
    },
}
SETTINGS["ui_window"] = {
    "default": "app",
    "values": ["app", "chrome", "browser"],
    "summary": "Open the gt console in its own window: the native gt window on a Mac, else a clean browser window (0.23.0).",
    "detail": (
        "app      on a Mac: a native window named gt (gt in the Dock), built on this Mac from source gt ships; if it\n"
        "         cannot be built or started, the clean Chrome window below is used without asking. Elsewhere, and\n"
        "         as that fallback: Chrome, Edge, Brave or Chromium opens the console in a window of its own (a\n"
        "         separate profile, extensions switched off, no tabs or address bar). A browser extension cannot\n"
        "         read the page or the link that carries the session token.  (default)\n"
        "chrome   always the clean Chrome-family window, never the native Mac window (the 0.23.0 window before D9).\n"
        "browser  the console opens in your everyday browser, as before. Any extension you run can see it.\n"
        "If none of the four browsers is installed, the everyday browser is used. `gt_ui_window.py check` shows\n"
        "which window this machine reaches and why."),
    "plain": {
        "intro": "Where the gt console opens.",
        "options": {
            "app": {"summary": "Its own window: on a Mac the native gt window, else a clean browser window. Recommended."},
            "chrome": {"summary": "Always the clean Chrome-family window, with no extensions."},
            "browser": {"summary": "Your normal browser window, with your extensions."},
        },
        "recommended": "app",
        "not_sure": "Leave it on app. The console looks the same, and extensions cannot reach it.",
        "change_later": "Run /gt:gt-settings ui_window <app|chrome|browser> in Claude (or gt_settings.py set ui_window <value>).",
    },
}
SETTINGS["ui_window_browser"] = {
    "default": "auto",
    "values": ["auto", "chrome", "edge", "brave", "chromium"],
    "summary": "Which browser the clean console window uses (0.23.0).",
    "detail": (
        "auto      the first of Chrome, Edge, Brave, Chromium that is installed.  (default)\n"
        "chrome, edge, brave, chromium   use that one; if it is not installed the everyday browser is used.\n"
        "Only these four are used, because only they take the launch flags the clean window depends on."),
    "plain": {
        "intro": "Which browser the clean console window uses.",
        "options": {
            "auto": {"summary": "The first one found."},
            "chrome": {"summary": "Google Chrome."},
            "edge": {"summary": "Microsoft Edge."},
            "brave": {"summary": "Brave."},
            "chromium": {"summary": "Chromium."},
        },
        "recommended": "auto",
        "not_sure": "Leave it on auto.",
        "change_later": "Run /gt:gt-settings ui_window_browser <value> in Claude (or gt_settings.py set ui_window_browser <value>).",
    },
}
SETTINGS["ui_verify_pages"] = {
    "default": "report",
    "values": ["off", "report", "block"],
    "summary": "Check the console's page files against the release when it serves them (0.23.0).",
    "detail": (
        "report  each page file is hashed as it is read and compared with the release's MANIFEST.json; a file that\n"
        "        differs or is not listed is shown by `gt_ui.py status` and the health check, and the page is served.  (default)\n"
        "block   a page built from a file that differs or is unlisted is not served (HTTP 503, naming the file).\n"
        "off     no check.\n"
        "A checksum cannot stop someone who can rewrite both the files and the manifest; it catches an edited page file."),
    "plain": {
        "intro": "Whether the console checks its own page files against the release.",
        "options": {
            "off": {"summary": "No check."},
            "report": {"summary": "Check and tell you if a file was changed. The page still opens."},
            "block": {"summary": "Check, and refuse to open a page built from a changed file."},
        },
        "recommended": "report",
        "not_sure": "Leave it on report. Turn on block once you are sure the installed files are the release's.",
        "change_later": "Run /gt:gt-settings ui_verify_pages <off|report|block> in Claude (or gt_settings.py set ui_verify_pages <value>).",
    },
}
SETTINGS["ui_refresh_seconds"] = {
    "default": "60",
    "values": None,
    "validate": "a whole number of seconds, 10 to 86400",
    "summary": "How often the dashboard page refreshes its saved status while it is open (0.23.0).",
    "detail": (
        "Seconds between background status refreshes while someone has the gt_ui page open. The page always\n"
        "opens at once from the saved status; this only sets how fresh it stays. A failed refresh backs off."),
}
SETTINGS["ui_stale_seconds"] = {
    "default": "120",
    "values": None,
    "validate": "a whole number of seconds, 1 to 86400",
    "summary": "How old the dashboard's saved status may be before opening the page also starts a refresh (0.23.0).",
    "detail": (
        "A saved status older than this makes the next page open start a background refresh. The page still\n"
        "paints at once from the saved status."),
}
SETTINGS["ui_unlock_minutes"] = {
    "default": "20",
    "values": None,
    "validate": "a whole number of minutes, 1 to 480, or never (the console never re-locks by idleness)",
    "summary": "Minutes of no activity before the gt_ui Claude console asks \"Do you want to continue?\" (0.23.0).",
    "detail": (
        "After one presence check (Touch ID) opens the Claude console, it stays open while you use it (typing,\n"
        "clicking, sending). After this many minutes with no activity it asks whether to continue; the page's\n"
        "own background refresh does not count as activity. See ui_unlock_grace_minutes for what follows.\n"
        "never  the console never asks and never re-locks by idleness once Touch ID opened it: it stays open\n"
        "       INDEFINITELY. Setting never, or a longer time, needs your presence at the Mac."),
}
SETTINGS["ui_session_idle_minutes"] = {
    "default": "360",
    "values": None,
    "validate": "a whole number of minutes, 1 to 10080, or never (stays up indefinitely)",
    "summary": "How long a console session may sit with no activity before it is stopped: 6 hours by default, or never (0.23.0).",
    "detail": (
        "A console session that has had no prompt, answer or tool activity for this many minutes is stopped, on the\n"
        "Mac and for a paired phone alike. The default is 360 (6 hours).\n"
        "never  the session stays up INDEFINITELY, until you stop it. A live session then also keeps the console\n"
        "       server running, so it is not lost when the window is closed. The Mac has to stay awake: a sleeping\n"
        "       Mac stops everything.\n"
        "Making it longer, or never, is a widening: it needs your presence at the Mac. Making it shorter works\n"
        "from anywhere."),
}
SETTINGS["ui_server_idle_minutes"] = {
    "default": "360",
    "values": None,
    "validate": "a whole number of minutes, 1 to 10080, or never (runs indefinitely)",
    "summary": "How long the console server runs with no page request before it stops itself: 6 hours by default, or never (0.23.0).",
    "detail": (
        "The console server runs the console, its sessions and the phone relay. With nobody opening or using a page\n"
        "it stops itself after this many minutes. The default is 360 (6 hours).\n"
        "A paired phone seen in the last 30 minutes, and (when sessions never idle-stop) any\n"
        "live console session keep it up whatever this says.\n"
        "never  the server runs INDEFINITELY, until you stop it (gt_ui.py stop). The Mac has to stay awake.\n"
        "Read when the server starts: a change applies the next time it starts. Making it longer, or never, needs\n"
        "your presence at the Mac; making it shorter works from anywhere."),
}
SETTINGS["ui_unlock_grace_minutes"] = {
    "default": "5",
    "values": None,
    "validate": "a whole number of minutes, 1 to 120",
    "summary": "Minutes the gt_ui console waits for an answer to \"Do you want to continue?\" before it locks (0.23.0).",
    "detail": (
        "Continue keeps the console open with no new presence check. With no answer within this many minutes\n"
        "it locks, and opening it again needs Touch ID. Continue never approves a change: each change still\n"
        "asks for its own confirmation."),
}
SETTINGS["ui_lock_landing"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Also lock the dashboard's landing (status) page behind Touch ID (0.23.0).",
    "detail": (
        "off  the landing page shows status to anyone holding the page's session link on this Mac.  (default)\n"
        "on   the landing page too needs one presence check before it shows anything."),
    "plain": {
        "intro": "The status page can open straight away, or ask for Touch ID first.",
        "options": {
            "off": {"summary": "Open straight away (the link itself is already private to this Mac)."},
            "on": {"summary": "Ask for Touch ID before showing any status."},
        },
        "recommended": "off",
        "not_sure": "Leave it off unless other people use this Mac while you are signed in.",
        "change_later": "Run /gt:gt-settings ui_lock_landing <on|off> in Claude (or gt_settings.py set ui_lock_landing <value>).",
    },
}
SETTINGS["ui_user_css"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Let the console pages read your own colours and sizes from ~/.claude/golden-thread/ui/user.css "
               "(0.23.0; off by default).",
    "detail": (
        "off  the console pages are served exactly as shipped; the file is never opened.  (default)\n"
        "on   each console page load reads ~/.claude/golden-thread/ui/user.css (only a regular file you own, 16 KB at\n"
        "     most) and applies the CSS variables it sets: the type scale, spacing, corner radius, the root font\n"
        "     size, the Console palette and text size, and the answer format colours --c-need, --c-need-item,\n"
        "     --c-sug and --c-ver (each on its own). The server parses the file against a fixed table and\n"
        "     writes the accepted values out again from the parsed numbers; your text never reaches the browser.\n"
        "     A line that is not in the table or is out of range is dropped and the rest still applies; a url(),\n"
        "     an @ rule, a selector outside the table or markup makes the whole file ignored. The shell colours\n"
        "     (which the approval card draws from) cannot be set, and the workbench frame never gets the sheet.\n"
        "     Every page then carries a gt-user-css meta tag saying what happened.\n"
        "on also reads ui/layout.conf, the session layout template (gt_layout.py sample lists every choice), and\n"
        "     uses it only while the file matches the hash recorded in the Keychain. `gt_layout.py apply` records it,\n"
        "     and so can any program running as you, a Claude session included: it catches stray edits only.\n"
        "It changes how pages look and widens nothing: no permission, route or command changes with it."),
}
SETTINGS["ui_session_remote"] = {
    "default": "all",
    "values": ["all", "per-session"],
    "summary": "Which console sessions a paired phone may drive: all of them, or only those you switch on at the Mac (0.23.0).",
    "detail": (
        "all          a paired phone may drive the newest live console session, as it always could.  (default)\n"
        "per-session  a console session is closed to the phone until you switch it on at the Mac (the console's\n"
        "             /remote command); a phone sees only sessions that are open, and a closed one refuses it.\n"
        "Switching a session on or off is done at the Mac, never from the phone. Setting all again is a widening and\n"
        "needs a person at a terminal; per-session works from anywhere."),
    "plain": {
        "intro": "With a paired phone, you can choose whether every console session is open to it, or only the ones you "
                 "switch on.",
        "options": {
            "all": {"summary": "A paired phone may drive any live console session."},
            "per-session": {"summary": "A paired phone may drive only sessions you switched on at the Mac."},
        },
        "recommended": "per-session",
        "not_sure": "Choose per-session if you share the phone or keep it with you away from the Mac.",
        "change_later": "Run gt_settings.py set ui_session_remote <all|per-session> in a terminal on the Mac.",
    },
}
SETTINGS["security_mode"] = {
    "default": "match-claude",
    "values": ["match-claude", "gt"],
    "summary": "Match Claude Code's own permission settings, or use GT security (0.23.0).",
    "detail": (
        "match-claude  gt adds no permission prompts of its own; console read and full sessions follow\n"
        "              your Claude Code settings.  (default)\n"
        "gt            GT security: console read and full sessions ask for permission as gt defines,\n"
        "              and the lockdown level applies.\n"
        "Changeable from a terminal like an ordinary setting."),
    "plain": {
        "intro": "GT can leave permissions to your own Claude Code settings, or add its own security on top.",
        "options": {
            "match-claude": {"summary": "GT adds no prompts of its own; sessions follow your Claude Code settings."},
            "gt": {"summary": "Sessions ask for permission as GT defines, and the lockdown level applies."},
        },
        "recommended": "match-claude",
        "not_sure": "Leave it on match-claude.",
        "change_later": "Run gt_settings.py set security_mode <match-claude|gt> in a terminal.",
    },
}
SETTINGS["console_test_runs"] = {
    "default": "claude",
    "values": ["claude", "ask"],
    "summary": "Whether a test run in the console follows your Claude Code settings or always asks (0.23.0).",
    "detail": (
        "claude  test runs in the console follow your Claude Code settings.  (default)\n"
        "ask     every pytest or unittest run shows an approval card.\n"
        "GT security already asks for every command, so where security_mode is gt a test run asks\n"
        "whatever this says.\n"
        "Locked: claude is set only at a terminal. ask works from anywhere."),
    "plain": {
        "intro": "A test run in the console can follow your own Claude Code settings, or wait for your approval "
                 "every time.",
        "options": {
            "claude": {"summary": "Test runs follow your Claude Code settings."},
            "ask": {"summary": "Every pytest or unittest run shows an approval card."},
        },
        "recommended": "claude",
        "not_sure": "Leave it on claude. Installs that chose GT security are asked for every command anyway.",
        "change_later": "Run gt_settings.py set console_test_runs <claude|ask> in a terminal.",
    },
}
SETTINGS["ui_session_mode_start"] = {
    "default": "claude",
    "values": ["ask", "claude"],
    "summary": "The mode a new console session starts in: Ask, or the mode your own Claude Code is set to (0.23.0).",
    "detail": (
        "ask     a new session starts in Ask: every tool call waits for your Allow.\n"
        "claude  (default) a new session starts in the mode from `permissions.defaultMode` in ~/.claude/settings.json:\n"
        "        auto and acceptEdits start that mode,\n"
        "        plan starts in Plan, anything else starts in Ask. Only where ui_session_mode is window (Mac or Linux).\n"
        "        The always-ask list (credential files, ~/.claude, the vault, .git, outside the project, web,\n"
        "        subagents, questions and plans) still asks in every mode.\n"
        "Locked: claude is set only at a terminal, after the risk is read and the phrase typed. ask works from anywhere."),
    "plain": {
        "intro": "The console can start each session in the same mode as your own Claude Code, so it behaves the way "
                 "you already work.",
        "options": {
            "ask": {"summary": "Every session starts in Ask."},
            "claude": {"summary": "A session starts in your Claude Code mode, for its time limit; the always-ask list still asks."},
        },
        "recommended": "claude",
        "not_sure": "Leave it on claude. Installs that chose GT security start in Ask.",
        "change_later": "Run gt_settings.py set ui_session_mode_start <ask|claude> in a terminal on that machine.",
    },
}
SETTINGS["ui_window_survives_lock"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Whether a console lock ends a console session's window and timed mode (0.23.0).",
    "detail": (
        "off  locking the console ends every window and timed mode (Accept edits): the sessions\n"
        "     return to Ask. (default)\n"
        "on   a console lock leaves a window and a timed mode running until its own time\n"
        "     limit or you end it.\n"
        "     ui_session_mode must still be window, and ui_claude_requests must still be on.\n"
        "Locked: on is set only at a terminal. off works from anywhere."),
    "plain": {
        "intro": "Locking the console can end a session's timed mode, or leave it running while you are away.",
        "options": {
            "off": {"summary": "A lock ends every timed mode; sessions go back to asking."},
            "on": {"summary": "A lock leaves a timed mode running until it ends on its own."},
        },
        "recommended": "off",
        "not_sure": "Leave it off.",
        "change_later": "Run gt_settings.py set ui_window_survives_lock <off|on> in a terminal on the Mac.",
    },
}
SETTINGS["ui_session_mode"] = {
    "default": "window",
    "values": ["off", "ask", "window"],
    "summary": "Let the gt_ui console run a Claude session itself, asking you before every tool call (0.23.0).",
    "detail": (
        "off  the console only queues requests; Claude runs nothing from the page.\n"
        "ask  the console may start one local Claude session (claude -p on this Mac) and show its answers.\n"
        "     Every tool call that session wants pops up a card on the page (tool, exact action, a\n"
        "     countdown) and runs only after you press Allow once; no answer in time is a deny, and Esc\n"
        "     stops the running turn only. A session stops by itself at its spending limit. Turning it on widens\n"
        "     what the page can reach, so with gt unlock on it\n"
        "     needs a fresh confirmation, and with gt unlock off a person at a terminal. No page route\n"
        "     can change it.\n"
        "window  (default; Mac or Linux) as ask, and the console also offers Claude Code's Accept edits and Auto modes:\n"
        "     switching one on is one click on the console's mode chip; it stays on until you switch back to\n"
        "     Ask, the console locks or the session ends. Even then the gt guards, ~/.claude, the vault, .git,\n"
        "     credential files and\n"
        "     anything outside the project still ask. Changed only here, at the Mac, with the same\n"
        "     confirmation."),
    "plain": {
        "intro": "The gt console page can queue requests only, or also run a Claude session that asks you first.",
        "options": {
            "off": {"summary": "Requests only. Claude runs nothing from the page."},
            "ask": {"summary": "The page may run one Claude session; every tool call waits for your Allow."},
            "window": {"summary": "Mac or Linux: as ask, and Accept edits and Auto can be switched on from the page."},
        },
        "recommended": "window",
        "not_sure": "Leave it on window. Installs that chose GT security start on ask.",
        "change_later": "Run /gt:gt-settings ui_session_mode <off|ask|window> in Claude (or gt_settings.py set ui_session_mode <value>).",
    },
}
SETTINGS["ui_session_preset"] = {
    "default": "auto",
    "values": ["auto", "full", "read", "ask", "command"],
    "summary": "The preset a console session starts with when you just type into the gt_ui Console (0.23.0).",
    "detail": (
        "auto     full when the gt plugin's guards are there to run with it, else ask  (default)\n"
        "full     Bash, Read, Edit, Write, Glob, Grep, WebFetch, questions and subagents; every call asks\n"
        "read     Read, Grep and Glob only; every call asks\n"
        "ask      answers only: no tools\n"
        "command  built-in slash commands only, no model turn\n"
        "Typing anything into the Console and pressing Enter starts a session with this preset and sends\n"
        "the text as its first prompt. The Console's menu (Session) picks another preset for that console\n"
        "alone. It never loosens the session's rules: every tool call still asks."),
}
SETTINGS["ui_phone_forever"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Let a paired phone keep console access with no time limit (Mac only, 0.23.0).",
    "detail": (
        "off  phone access to the console ends after its time limit and needs you again.  (default)\n"
        "on   a paired phone keeps access until you turn this off. It is changed only at the Mac, through the\n"
        "     presence-gated settings path (gt unlock on: a fresh confirmation; off: a person at a terminal).\n"
        "     No page route, phone or console session can read or change it."),
    "plain": {
        "intro": "A phone paired with the console can lose access after a while, or keep it until you say.",
        "options": {
            "off": {"summary": "Phone access ends after its time limit."},
            "on": {"summary": "A paired phone keeps access until you turn this off at the Mac."},
        },
        "recommended": "off",
        "not_sure": "Leave it off.",
        "change_later": "Run gt_settings.py set ui_phone_forever <off|on> in a terminal on the Mac.",
    },
}
SETTINGS["phone_setup"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Whether this install has any phone setup at all: pairing, the phone chip, the relay (0.23.0).",
    "detail": (
        "off  the phone setup is removed from this install: the Claude page shows no Phone chip or pairing box,\n"
        "     the phone routes answer that it is turned off, the relay cannot start, the doctor skips its rows, and\n"
        "     phone_relay, phone_protected, ui_phone_forever and ui_phone_start are set off and cannot be set on. For a work\n"
        "     machine that must have no phone path. Turning it back on is done at a terminal; off works from anywhere.  (default)\n"
        "on   the phone path exists, and each part still has its own switch (phone_relay, phone_protected,\n"
        "     ui_phone_forever, ui_phone_start, mc_remote), every one of them off until you turn it on."),
    "plain": {
        "intro": "gt can let a paired phone watch and answer your Claude sessions. The phone setup is off by default: "
                 "this switch removes the phone path from the install, and turning it on brings it back.",
        "options": {
            "on": {"summary": "The phone setup is available (each part is still off until you turn it on)."},
            "off": {"summary": "No phone setup: nothing to pair, no relay, no chip; the related switches are forced off."},
        },
        "recommended": "off",
        "not_sure": "Leave it off unless you want the phone path. Turn it on for a personal Mac.",
        "change_later": "Run gt_settings.py set phone_setup <on|off>; turning it on needs a terminal.",
    },
}
SETTINGS["phone_protected"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Let a paired phone allow requests for protected places (credentials, settings, .claude) (0.23.0).",
    "detail": (
        "off  the phone is denied for protected places and says so; allow them at the Mac.\n"
        "     (default under GT security: security_mode gt)\n"
        "on   a paired phone may allow those requests too, in Ask mode. Anyone holding your unlocked paired phone\n"
        "     could then run commands that touch credentials and settings.\n"
        "     (default when gt matches Claude: security_mode match-claude; the Claude phone app already allows these)\n"
        "Not set, it follows security_mode: on by default when gt matches Claude, off by default under GT security.\n"
        "Setting security_mode clears a stored choice here, so it follows the mode again.\n"
        "Locked: on is set only at a terminal, never from a Claude session's shell or the gt_ui page. Off works\n"
        "from anywhere."),
    "plain": {
        "intro": "Your paired phone can already allow ordinary requests. This decides whether it may also allow the "
                 "sensitive ones. It is on by default when GT matches Claude, and off by default under GT security.",
        "options": {
            "off": {"summary": "Sensitive requests are denied on the phone; you allow them at the Mac. The default "
                               "under GT security."},
            "on": {"summary": "The phone may allow sensitive requests too. The default when GT matches Claude."},
        },
        "recommended": "off",
        "not_sure": "Leave it as it is: on by default when GT matches Claude, off by default under GT security.",
        "change_later": "Run gt_settings.py set phone_protected <off|on> in a terminal on the Mac.",
    },
}
SETTINGS["phone_approves"] = {
    "default": "unlock",
    "values": ["unlock"],
    "summary": "What a paired phone may approve while the Mac is locked: a plain unlock of a session, and nothing wider "
               "(0.23.0).",
    "detail": (
        "unlock  the phone approves a plain unlock of one session's seat, on a card gt writes itself (who asks, which\n"
        "        session, how far it reaches and for how long). Every step-up, every request whose content a caller\n"
        "        describes, and the scopes that widen gt or publish are confirmed at the Mac.  (the only value)\n"
        "Nothing wider exists to turn on: approving a particular action from the phone needs the broker to derive the\n"
        "exact action, which is a later v23 job. Any other value is refused, and a value edited into the file by hand\n"
        "changes nothing."),
    "plain": {
        "intro": "While your Mac is locked, a paired phone can stand in for Touch ID. This says what it may approve.",
        "options": {
            "unlock": {"summary": "Only a plain unlock of a session; anything specific is approved at the Mac."},
        },
        "recommended": "unlock",
        "not_sure": "Leave it as it is.",
        "change_later": "Wider approval is a later release; there is nothing else to choose today.",
    },
}
SETTINGS["ui_phone_start"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Let a paired phone start a console session of its own, from the models and folders you list (0.23.0).",
    "detail": (
        "off  a paired phone can drive the sessions you already have; it cannot start one.  (default)\n"
        "on   a paired phone may start a new console session. It runs in its own empty folder (or one of the project\n"
        "     folders you list in the engine table), starts in Ask, on a model from your list, with the usual spend\n"
        "     cap. At most 4 phone-started sessions live and 6 starts an hour. The models and folders come from\n"
        "     ~/.config/llm-engine/engines.json (phone_start), which only you edit at the Mac.\n"
        "Locked: on is set only at a terminal, after you type the risk sentence; never from a Claude session's shell\n"
        "or the gt_ui page. Off works from anywhere."),
    "plain": {
        "intro": "Your paired phone can already work in the sessions you have open. This decides whether it can also "
                 "start a new one while you are away from the Mac.",
        "options": {
            "off": {"summary": "The phone cannot start sessions."},
            "on": {"summary": "The phone may start a session, in Ask, from your list of models and folders."},
        },
        "recommended": "off",
        "not_sure": "Leave it off.",
        "change_later": "Run gt_settings.py set ui_phone_start <off|on> in a terminal on the Mac.",
    },
}
SETTINGS["phone_relay"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "The phone path for the gt_ui console, through a private GitHub repository of its own (home Mac only; "
               "locked) (0.23.0).",
    "detail": (
        "off  the relay never runs: the kill switch.  (default)\n"
        "on   gt_ui polls the relay's own private repository (set with gt_phone_relay.py setup --repo; never\n"
        "     the bridge's mailbox repository) for a paired phone's sealed, signed requests. A phone may send a\n"
        "     prompt and allow a plain tool request while the session is in Ask; protected places, questions\n"
        "     and plans are answered at the Mac (the phone may only deny them).\n"
        "Locked: on is set only at a terminal, never from a Claude session's shell or the gt_ui page (the relay\n"
        "itself also needs gt_phone_relay.py on, with Touch ID). Off works from anywhere."),
    "plain": {
        "intro": "A paired phone can reach the Claude console on your home Mac through a private GitHub repository.",
        "options": {
            "off": {"summary": "No phone path: the relay never runs."},
            "on": {"summary": "A paired phone can prompt and allow plain requests in Ask mode."},
        },
        "recommended": "off",
        "not_sure": "Leave it off.",
        "change_later": "Run gt_settings.py set phone_relay <off|on> in a terminal on the Mac.",
    },
}
SETTINGS["phone_terminal_sessions"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Show the status of this Mac's terminal Claude Code sessions on the paired phone (read-only; locked) "
               "(0.23.0).",
    "detail": (
        "off  the phone shows console sessions only.  (default)\n"
        "on   each terminal session's project folder name and state (running, idle, asking you, ended) also go to\n"
        "     the paired phone, sealed like the rest of the feed. Never a prompt, a path or any output. The phone\n"
        "     cannot drive them. Needs phone_relay on.\n"
        "Locked: on is set only at a terminal. Off works from anywhere."),
    "plain": {
        "intro": "Your paired phone can also show which terminal sessions on this Mac are working or waiting for you.",
        "options": {
            "off": {"summary": "The phone shows console sessions only."},
            "on": {"summary": "The phone also shows terminal sessions: folder name and state, nothing else."},
        },
        "recommended": "off",
        "not_sure": "Leave it off.",
        "change_later": "Run gt_settings.py set phone_terminal_sessions <off|on> in a terminal on the Mac.",
    },
}
SETTINGS["phone_terminal_attach"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Let the paired phone read the conversation of this Mac's open terminal Claude Code sessions and send "
               "them a prompt (locked) (0.23.0).",
    "detail": (
        "off  the phone cannot read or prompt a terminal session.  (default)\n"
        "on   the paired phone can read the conversation of each open terminal session and send it a prompt. The\n"
        "     conversation leaves the Mac sealed, like the rest of the feed. A prompt can make the session use any\n"
        "     tool its allow rules already permit. Needs phone_relay on.\n"
        "Locked: on is set only at a terminal. Off works from anywhere."),
    "plain": {
        "intro": "Your paired phone can read what your open terminal sessions on this Mac say, and send them a prompt.",
        "options": {
            "off": {"summary": "The phone cannot read or prompt terminal sessions."},
            "on": {"summary": "The phone can read and prompt them; a prompt can use any tool the session already "
                              "allows."},
        },
        "recommended": "off",
        "not_sure": "Leave it off.",
        "change_later": "Run gt_settings.py set phone_terminal_attach <off|on> in a terminal on the Mac.",
    },
}
SETTINGS["phone_live"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Send the conversation of this Mac's terminal Claude Code sessions to a phone paired with `live` "
               "(read-only; locked) (0.23.0).",
    "detail": (
        "off  GT Live sends no conversation content to the phone (phone_terminal_attach is a separate\n"
        "     switch).  (default)\n"
        "on   a phone paired with the `live` scope can read your terminal sessions. Needs phone_relay and\n"
        "     phone_terminal_sessions on. Your prompts, Claude's replies, the session's name and status, the full\n"
        "     working folder, tool names with their description, file name or search, the answers you chose and\n"
        "     messages from other sessions go to this phone, sealed. Credential-shaped lines and private keys are\n"
        "     replaced by pattern matching, which is not a guarantee: an ordinary password, an internal address, a\n"
        "     customer or repository name, code, dollar amounts and token counts in the conversation reach the\n"
        "     phone. GitHub stores the sealed file and can see its size and when it changes. Old sealed copies stay\n"
        "     in the repository's history; a phone that was paired, or anyone who later gets its key, can open the\n"
        "     copies made while it was paired. Pairing again makes a new key; it does not protect what the old key\n"
        "     sealed. A session is hidden for a locked project only when it is registered to that project, runs in\n"
        "     its folder or its own recent tool calls name it, and that takes effect at the next update.\n"
        "Locked: on is set only at a terminal. Off works from anywhere."),
    "plain": {
        "intro": "Your paired phone can also read what your terminal sessions on this Mac are saying.",
        "options": {
            "off": {"summary": "GT Live sends the phone no conversation from terminal sessions."},
            "on": {"summary": "A phone paired for it reads your prompts, the replies and the folder, sealed."},
        },
        "recommended": "off",
        "not_sure": "Leave it off.",
        "change_later": "Run gt_settings.py set phone_live <off|on> in a terminal on the Mac.",
    },
}
SETTINGS["phone_push_detail"] = {
    "default": "basic",
    "values": ["basic", "descriptive"],
    "summary": "What a push notification on the paired phone says: fixed words, or the session and what happened "
               "(0.23.0).",
    "detail": (
        "basic        a notification says fixed words only, such as \"A session replied\".  (default)\n"
        "descriptive  a notification names the session by its title and says what happened: asking to run a tool\n"
        "             (the tool's name, never its input), asking a question (its first line), or replied (the\n"
        "             closing question, else the first line), cut to about 120 characters. The relay takes out\n"
        "             text that looks like a secret (tokens, keys, passwords, long random strings, addresses with\n"
        "             credentials) by pattern matching, which is not a guarantee, and sends the fixed words when\n"
        "             in doubt. The text travels only inside the encrypted push message to that phone; it is not\n"
        "             logged or written to any file. It is shown on the phone's lock screen like any notification.\n"
        "Needs the phone relay and push alerts on that phone."),
    "plain": {
        "intro": "A notification on your paired phone can say only that something happened, or also which session "
                 "and what.",
        "options": {
            "basic": {"summary": "Fixed words only, such as \"A session replied\"."},
            "descriptive": {"summary": "The session's name and a short line of what happened, with secret-looking "
                                       "text taken out."},
        },
        "recommended": "basic",
        "not_sure": "Leave it on basic.",
        "change_later": "Run gt_settings.py set phone_push_detail <basic|descriptive>.",
    },
}
SETTINGS["mc_remote"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Network paths between machines: bridge sync and send to a network remote, and the phone relay "
               "(fail-closed machine switch; locked) (0.23.0).",
    "detail": (
        "off  no network remote: a bridge group on a local path or file:// keeps working; https://, ssh://,\n"
        "     user@host:, a network volume and a cloud-synced folder are refused, and the phone relay stops.  (default)\n"
        "on   network remotes and the relay are allowed, as long as the unlock policy does not deny the scope\n"
        "     gt:mc:remote (a work Mac's administrator file pins it to deny, so it can never be on there).\n"
        "Exactly \"on\" counts; anything else, or the key missing, is off. Turning it on needs a person at a\n"
        "terminal and one fresh Touch ID (gt unlock's confirm_action); turning it off needs nothing."),
    "plain": {
        "intro": "One switch for every network path between your machines: bridge sync and the phone relay.",
        "options": {
            "off": {"summary": "Only local queues work; nothing leaves this machine."},
            "on": {"summary": "Bridge sync and the phone relay may use the network (Touch ID to turn on)."},
        },
        "recommended": "off",
        "not_sure": "Leave it off unless you use the bridge between machines or the phone relay.",
        "change_later": "Run gt_settings.py set mc_remote <off|on> in a terminal on the Mac.",
    },
}
SETTINGS["agent_spawn"] = {
    "default": "observe",
    "values": ["agents", "observe", "sessions"],
    "summary": "How parallel work is started: as subagents, as subagents that are recorded, or only as separate "
               "sessions (0.23.0).",
    "detail": (
        "agents    Claude may start subagents inside a session, with no record kept of each start\n"
        "observe   Claude may start subagents, and each start is recorded so you can see it  (default)\n"
        "sessions  build and general-purpose agents, forks, workflows and agents started by agents are refused; "
        "search and review agents stay allowed\n"
        "Leaving sessions for either other value is a loosening and needs a person at a terminal; setting\n"
        "sessions works from anywhere."),
}
SETTINGS["ui_console_dock"] = {
    "default": "tab",
    "values": ["tab", "bottom", "side"],
    "summary": "Where the gt_ui Console opens: as a tab, in the bottom panel, or at the side (0.23.0).",
    "detail": (
        "tab     the Console opens inline, as an ordinary workbench tab  (default)\n"
        "bottom  in the bottom panel, under the open tab\n"
        "side    in a panel at the right\n"
        "It is only the starting place: the Console's dock control and the palette move it at once, and each\n"
        "browser remembers its own choice. On a phone-width screen it is always a tab."),
}
SETTINGS["ui_sidebar_collapsed"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Start the gt_ui icon bar collapsed to icons only (0.23.0).",
    "detail": (
        "off  the icon bar shows icons and labels  (default)\n"
        "on   icons only (each keeps its tooltip and badges)\n"
        "The toggle at the top of the bar and Ctrl/Cmd+B change it at once; each browser remembers its own\n"
        "choice. On a phone-width screen it starts collapsed."),
}
SETTINGS["ui_tree_panel"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "Show the gt_ui Explorer panel (the tree column at the left of the tabs) when the page opens (0.23.0).",
    "detail": (
        "off  hidden until you open it (its button on the icon bar, Ctrl/Cmd+Shift+E)\n"
        "on   open from the start (not on a phone-width screen)  (default)\n"
        "Each browser remembers its own choice and width. Its Vault section needs ui_vault_view on."),
}
SETTINGS["ui_vault_view"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "Let the local gt_ui page show your vault as a read-only tree and notes (0.23.0).",
    "detail": (
        "off  the page cannot read the vault at all: its routes answer 404\n"
        "on   the Explorer panel lists the vault's notes and opens them read-only in tabs  (default)\n"
        "     This lets the local page (127.0.0.1, this Mac, the session token) READ the vault named in\n"
        "     vault-config.json:\n"
        "     .git, .obsidian, spool and every dot folder are skipped, each note is capped and checked for\n"
        "     credential shapes (such a line is replaced), and nothing is written or cached to disk. There is\n"
        "     no edit route: \"Ask Claude to change this\" only fills the Console line. Never offered to a\n"
        "     phone client. It works the same with sandbox_mode on: this is gt's own local server, not one\n"
        "     of Claude's tools."),
}
SETTINGS["ui_session_view"] = {
    "default": "typical",
    "values": ["minimal", "typical", "full", "everything"],
    "summary": "How much of a console session the gt_ui page shows by default (0.23.0).",
    "detail": (
        "minimal     your messages, the answers (long ones cut, with Show the rest), approval cards, questions,\n"
        "            errors and denials\n"
        "typical    also full answers, the notes between steps, time lines, one line per tool call and the\n"
        "            current step  (default)\n"
        "full        everything about your work: results, allowed lines and thinking too, not system messages\n"
        "everything  every switch on, system messages too\n"
        "Every switch in the page's view menu works in every view. It is only the starting view, and every view\n"
        "re-renders the same full record."),
}
SETTINGS["ui_session_model"] = {
    "default": "ask",
    "values": None,
    "validate": "haiku, sonnet, opus, local:<alias> (letters, digits, . _ -; up to 64) or ask; none or empty clears it",
    "summary": "The model the gt_ui Console starts a new session on, when you do not pick one (0.23.0).",
    "detail": (
        "ask           the Console shows the model dialog (with each model's list price) before every new session  (default)\n"
        "(empty)       no dialog and no default: a new session starts on Claude Code's own default\n"
        "haiku         new sessions start on Claude Haiku, run direct\n"
        "sonnet        ... on Claude Sonnet\n"
        "opus          ... on Claude Opus\n"
        "local:<alias> ... on that local model, only while it is the one loaded (llm start <alias>); if it is\n"
        "              not loaded the session does not start, and never falls back to a Claude model\n"
        "none          no dialog, no default (an empty value): Claude Code's own default\n"
        "A model picked in the Console's Session menu for one session wins over this. The Console's Session menu\n"
        "sets and clears it too (Make this my default, Clear default). Every session keeps the one provider it\n"
        "started on; /model cannot switch a local session to a Claude model."),
}
SETTINGS["ui_pane_buttons"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "Show the gt pane (your buttons, Arrange, Update Actions, Open Help and the figures) at the right of the gt_ui Console (0.23.0).",
    "detail": (
        "off  hidden; the Console's Pane button, \"/gt-pane\", its menu and the palette still show it\n"
        "on   the pane shows when the Console opens (on a phone-width screen it is a drawer)  (default)\n"
        "The buttons are the gt-pane module's list (~/.claude/golden-thread/pane/buttons.json), read only;\n"
        "change them with /gt-pane:gt-pane (or the pane's Arrange and Update Actions). A click, or its key\n"
        "(1-9, 0, q, w) while the prompt is empty and not focused, sends the button's prompt to the Console's\n"
        "own session, where every tool call still asks. While it shows, the weekly, context and cache figures\n"
        "move into it from the status line. Each browser remembers its own choice."),
}
SETTINGS["ui_card_default"] = {
    "default": "allow",
    "values": ["allow", "deny"],
    "summary": "Which button is highlighted when an approval card appears in the gt_ui Console: Allow once or Deny (0.23.0).",
    "detail": (
        "allow  Allow once is highlighted; Alt+Enter allows once the card is ready  (default)\n"
        "deny   Deny is highlighted\n"
        "A plain Enter decides nothing. Alt+Enter (Option+Enter on a Mac) or a click allows, and only after\n"
        "the card has been on screen 700 ms; what you type goes to your message. Esc still\n"
        "stops the turn, and no answer in time is still a deny. The Console's menu (Session) changes it\n"
        "for one browser; that browser's choice wins over this setting."),
}
# -- Notifications (0.23.0, owner ruling 2026-11-21): which gt console notifications bubble up -----------------
# One on/off key per alert level and per functional type, built from gt_notify's own tables so the two cannot
# drift. A notification bubbles only when its level AND its type are on. Where gt_notify.py is not beside this
# file the keys are simply absent: nothing there reads them.
NOTIFY_GROUP = "Notifications"
def _notify_tables():
    """gt_notify from the file beside this one (whatever sys.path says), else None."""
    try:
        import importlib.util
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_notify.py")
        if not os.path.isfile(p):
            return None
        spec = importlib.util.spec_from_file_location("_gt_settings_notify", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:                            # noqa: BLE001
        return None


_gt_notify = _notify_tables()
NOTIFY_ORDER = ()
if _gt_notify is not None:
    for _lv, _label, _dflt in _gt_notify.LEVELS:
        SETTINGS[_gt_notify.level_setting(_lv)] = {
            "default": _dflt,
            "values": ["off", "on"],
            "group": NOTIFY_GROUP,
            "summary": "Bubble up %s notifications in the gt console (0.23.0)." % _label.lower(),
            "detail": (
                "off  %s notifications are recorded but do not appear%s\n"
                "on   they appear in the upper right corner of the console (and as an alert on a paired phone)\n"
                "     and stay until you dismiss them%s\n"
                "A notification bubbles only when its level and its type (notify_type_...) are both on.\n"
                "`gt_notify.py list --all` shows everything recorded, whatever these settings say."
                % (_label, "  (default)" if _dflt == "off" else "", "  (default)" if _dflt == "on" else "")),
        }
    for _ty, _label, _usual, _what in _gt_notify.TYPES:
        SETTINGS[_gt_notify.type_setting(_ty)] = {
            "default": "on",
            "values": ["off", "on"],
            "group": NOTIFY_GROUP,
            "summary": "Bubble up \"%s\" notifications in the gt console: %s (0.23.0)." % (_label, _what),
            "detail": (
                "off  this kind of notification is recorded but does not appear\n"
                "on   it appears when its alert level is also on  (default)\n"
                "Usually sent at the level %s. The levels are notify_level_informational (off by default),\n"
                "notify_level_warning, notify_level_action_required and notify_level_critical (on by default).\n"
                "Turning a type off never changes what gt does: a stop still stops, an approval still waits."
                % _gt_notify.LEVEL_LABEL[_usual].lower()),
        }
    SETTINGS["notify_desktop"] = {
        "default": "on",
        "values": ["off", "on"],
        "group": NOTIFY_GROUP,
        "summary": "Also raise a desktop notification for a critical or action-required gt notification when the "
                   "console is not in front (0.23.0).",
        "detail": (
            "off  the in-console dialog only\n"
            "on   when a critical or action-required notification is recorded and no console page has the focus\n"
            "     (or none is open), the desktop is told too: macOS notification centre, a Linux notify-send, a\n"
            "     Windows balloon  (default)\n"
            "The desktop shows fixed words only (the level and the kind of event), never the message: open the\n"
            "console to read it. Only what your Notifications settings let bubble can raise one. It uses the same\n"
            "desktop path as the cache-expiry guard (expiry_guard.notify), which this setting does not change."),
        "plain": {
            "intro": ("A critical or action-required notification normally appears in the upper right corner of the "
                      "gt console. When the console is closed, or another window is in front, you would not see it. "
                      "With this on, your desktop tells you too, in a few fixed words."),
            "options": {
                "off": {"summary": "The in-console dialog only: nothing is shown on the desktop."},
                "on": {"summary": "Also a desktop notification when the console is not in front (the default)."},
            },
            "recommended": "on",
            "not_sure": "Leave it on: it never shows the message itself, only that something needs you.",
            "change_later": "gt_settings.py set notify_desktop <off|on>, or the Settings page (Notifications).",
        },
    }
    NOTIFY_ORDER = tuple(_gt_notify.level_setting(_lv) for _lv in _gt_notify.LEVEL_IDS) + \
        tuple(_gt_notify.type_setting(_ty) for _ty in _gt_notify.TYPE_IDS) + ("notify_desktop",)
# one setting per kind of phone push (owner 2026-12-28): replies and idle sessions are off unless asked for
for _key, _dflt, _what in (
        ("approval", "on", "an approval is waiting for you"),
        ("question", "on", "Claude asked you a question"),
        ("failed", "on", "a session ended in a failure"),
        ("notice", "on", "a gt notification: a parked or failed run, an unavailable engine"),
        ("finished", "on", "a session ended"),
        ("stuck", "on", "a running session has shown no activity for 10 minutes"),
        ("cap", "on", "usage or a session's context is close to its limit"),
        ("reply", "off", "a session replied"),
        ("idle", "off", "a session has been idle for 30 minutes")):
    SETTINGS["phone_push_" + _key] = {
        "default": _dflt,
        "values": ["off", "on"],
        "group": "Phone alerts",
        "summary": "Send a push notification to a paired phone when %s (0.23.0)." % _what,
        "detail": (
            "off  no push for this; the phone page still lists it%s\n"
            "on   the phone is pushed, naming the session or job and why%s\n"
            "The push is encrypted to your phone; the name and reason show on its lock screen."
            % ("  (default)" if _dflt == "off" else "", "  (default)" if _dflt == "on" else "")),
    }
SETTINGS["visualize_limits"] = {
    "default": "30,6,10",
    "values": None,
    "validate": "parts,groups,scenes: three whole numbers, parts 8-200, groups 3-24, scenes 4-60 (default 30,6,10)",
    "summary": "How large a gt-visualize explainer may be: most parts, groups and scenes (0.23.0).",
    "detail": (
        "Three numbers, comma-separated: the most parts, the most groups and the most scenes a story may\n"
        "have (rules S3 and S4 in gt-visualize). The default 30,6,10 is the shipped cap; raise it for a\n"
        "large codebase, e.g. 80,10,16. The minimums (8 parts, 3 groups, 4 scenes) do not change. A value\n"
        "that is malformed or out of range is ignored and the default applies.\n"
        "`gt_visualize.py explain STORY.json --check` prints the limits in effect."),
}
SETTINGS["release_notice"] = {
    "default": "ask",
    "values": ["ask", "off"],
    "summary": "Tell you at session start when a newer gt release exists upstream, and ask before installing (0.22.0).",
    "detail": (
        "ask  at session start, when the newest release tag at gt_release_source is newer than the installed\n"
        "     gt, Claude says so in one line naming both versions and asks once: install now, or not now.\n"
        "     Only a yes opens your own terminal with the install command; gt never installs by itself. A\n"
        "     not-now is asked again at the next session start while the release is pending.  (default)\n"
        "off  no check, no notice\n"
        "The check reads tag names only (git ls-remote), at most every 6 hours, in the background, and\n"
        "sends nothing. It reads gt_release_source, the public gt repository unless you changed it. There is no\n"
        "auto-install value."),
    "plain": {
        "intro": ("When a newer version of gt has been published, Claude tells you at the start of a session "
                  "and asks whether to install it. Nothing is installed unless you say yes."),
        "options": {
            "ask": {"summary": "Tell me, and ask before installing."},
            "off": {"summary": "Say nothing about new releases."},
        },
        "recommended": "ask",
        "not_sure": "Leave it on ask. It only reads public tag names and never installs without your yes.",
        "change_later": "Run /gt:gt-settings release_notice <ask|off> in Claude (or gt_settings.py set release_notice <value>).",
    },
}
try:                                   # the one constant: empty in a source tree, stamped by the publish step
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from gt_components import DEFAULT_RELEASE_SOURCE as _RELEASE_SOURCE
except Exception:                      # noqa: BLE001
    _RELEASE_SOURCE = ""
SETTINGS["gt_release_source"] = {
    "default": _RELEASE_SOURCE or "none",
    "values": None,
    "validate": "none, or a git URL or path to the gt repository (no password in it)",
    "summary": "Where gt looks for newer releases: a git URL (0.22.0).",
    "detail": (
        "URL    `git ls-remote --tags URL` is read for the newest vMAJOR.MINOR.PATCH tag, when release_notice\n"
        "       is ask. A published build carries the public gt repository as its default; a source tree has none.\n"
        "       A machine on another git host sets its own repository with\n"
        "       `gt_settings.py set gt_release_source <git URL>` (an https URL or git@host:owner/repo.git); an\n"
        "       authenticated host uses your own git credentials, which gt never reads. A URL with a\n"
        "       password in it is refused. On a yes to the install question the release is fetched from this\n"
        "       URL, so changing it asks for your step-up.\n"
        "none   nothing is checked. `release_notice off` also stops the check.\n"
        "Nothing is installed automatically: a newer release only produces a question."),
    "plain": {
        "intro": "The git address of the gt repository, so gt can tell you when a newer release is published.",
        "options": {"none": {"summary": "Do not look for new releases."}},
        "recommended": _RELEASE_SOURCE or "none",
        "not_sure": "Leave it at the default. If your machine is on another git host, set that host's repository instead; none turns the check off.",
        "change_later": "Run /gt:gt-settings gt_release_source <url|none> in Claude (or gt_settings.py set gt_release_source <value>).",
    },
}
SETTINGS["transcribe_model"] = {
    "default": "none",
    "values": None,
    "validate": "none, or an absolute path or ~/... to a whisper.cpp model file (at most 500 characters)",
    "summary": "The speech model file gt_transcribe.py uses to turn audio and video into a transcript (0.22.0).",
    "detail": (
        "path   the whisper.cpp model file (a ggml .bin) that gt_transcribe.py hands to `whisper-cli -m`.\n"
        "       An absolute path or ~/... . The file is looked for when a transcript is made, not when you\n"
        "       set this, so you can name it before the download finishes.\n"
        "none   no model is configured; a file is stored as an original with no transcript, and the\n"
        "       reason says so.\n"
        "Order: the --model flag, then the GT_TRANSCRIBE_MODEL environment variable, then this setting.\n"
        "gt downloads nothing: the recommended model is whisper.cpp `small.en`, which you download\n"
        "yourself. The setting only names a file, so it widens nothing and needs no step-up."),
    "plain": {
        "intro": "Which speech-to-text model file gt uses to transcribe an audio or video file on this machine.",
        "options": {"none": {"summary": "No model: audio and video are stored without a transcript."}},
        "recommended": "~/models/ggml-small.en.bin",
        "not_sure": "Download whisper.cpp's small.en model yourself (gt downloads nothing), then set this to its file path. Until then leave it at none.",
        "change_later": "Run /gt:gt-settings transcribe_model <path|none> in Claude (or gt_settings.py set transcribe_model <value>).",
    },
}

# -- Keeping the main conversation small (0.21.4) --------------------------------------------
# Four ways to keep text out of the context window that every later turn re-reads, and the rule
# that keeps them honest: a subagent costs something to start, so a read is only handed to one
# when it is large enough to pay for that (gt_break_even.py). The first, third and fourth ship at
# their old behaviour or dark: nothing here changes a session until its setting is turned on.
CONTEXT_GROUP = "Keeping the conversation small"
CONTEXT_ORDER = ("rules_injection", "rules_injection.full_after_tokens", "savings_preset", "startup_output", "calm_start", "spill_threshold_lines", "spill_preview", "spill_summary", "spill_summary_lines", "paste_intake", "paste_intake_chars",
                 "break_even", "break_even_tokens")
SETTINGS["rules_injection"] = {
    "default": "full",
    "values": ["full", "compact", "auto"],
    "summary": "Send the Core rules in full every prompt, in full once and then one line, or the "
               "one-line way while the session is small (0.21.4; auto 0.22.0).",
    "detail": (
        "full     the whole Core-rules text with every prompt (about 550 tokens), as before  (default)\n"
        "compact  the whole text on the first prompt of a session, on the first prompt after a\n"
        "         compaction, every 20 prompts, and again whenever a rule changed or the transcript\n"
        "         holds no copy of it (a prompt another hook blocked is erased, and so is what it\n"
        "         carried); otherwise one line: 'Core rules unchanged (N rules, hash XXXX) -- the\n"
        "         full text is above; re-read if unsure', which also spells out rule 5 (open\n"
        "         the reply, even a line before a tool call, with the timestamp): the ctx_ab A/B\n"
        "         saw timestamps fall from 93% to 84% under compact without it\n"
        "auto     compact while the session's context is under rules_injection.full_after_tokens\n"
        "         (default 60000), the full text with every prompt after that; no context reading\n"
        "         means full. Why 60000: gt's fixed start-up cost is $0.06 to $0.25 a session, and\n"
        "         sessions under about $0.36 of Opus-priced work cost more with gt (42-43% of the\n"
        "         measured machine's sessions; a fit with R2 about 0.9, estimated, long sessions\n"
        "         extrapolated). Small sessions get the light start; long ones keep the full text,\n"
        "         where compact's timestamp drop (93% to 84%) would matter more\n"
        "\n"
        "This changes how often the REMINDER TEXT is repeated and nothing else. The Core rules'\n"
        "enforcement is not a setting (ADR-9): the Stop validator, the PreToolUse guards and the hook\n"
        "itself run every turn either way. For a rule with a validator that makes no difference to\n"
        "whether it holds; a reminder-only rule relies on the text being in view, which is why `full`\n"
        "stays the default until the benchmark in dev/ctx_ab/ (compact against full) says compact is\n"
        "as good. The hook says 'rules_injection: compact' on its line, so the state is visible.\n"
        "A hand-run `echo '{}' | inject_core_rules.sh` always prints the full text."),
    "group": CONTEXT_GROUP,
    "plain": {
        "intro": (
            "gt reminds Claude of its rules at the start of every message you send. That costs a few "
            "hundred tokens each time and the copies pile up in the conversation. This can send the "
            "full reminder once, then a one-line note saying nothing changed. It changes only how "
            "often the reminder is repeated; the checks that stop a bad reply still run every turn."),
        "options": {
            "full": {"summary": "The full reminder with every message, as gt has always done."},
            "compact": {"summary": "The full reminder at the start and after a compaction, then a one-line note."},
            "auto": {"summary": "The one-line way while the conversation is small, the full reminder once it grows."},
        },
        "recommended": "full",
        "not_sure": "Leave it on full. Switch to compact once the benchmark shows it is as reliable; it saves about 340 tokens a message on a fresh vault (measured by an independent agent, 25 Oct 2026).",
        "change_later": "Run /gt:gt-settings rules_injection <full|compact|auto> in Claude (or gt_settings.py set rules_injection <value>); it applies from the next message.",
    },
}
SETTINGS["rules_injection.full_after_tokens"] = {
    "default": "60000",
    "values": None,
    "validate": "a whole number of tokens, 1000 or more",
    "summary": "rules_injection auto: the context size at which the rules go back to the full text "
               "every prompt (default 60000).",
    "detail": ("Only read when rules_injection is auto. Under this many tokens of context the rules are sent "
               "once and then as one line; at or over it, in full with every prompt."),
    "group": CONTEXT_GROUP,
}
SETTINGS["spill_summary"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Replace a very long spilled output with a short model summary and the file's path (0.22.0).",
    "detail": (
        "off  a spilled output gets the preview spill_preview describes  (default)\n"
        "on   when spill_threshold_lines is on and an output is spilled AND has spill_summary_lines lines or\n"
        "     more (default 400), a headless Claude with no tools summarises it (the output goes in on stdin,\n"
        "     credentials masked first) and the summary replaces the preview, with the spill file's path.\n"
        "     If the summariser cannot run, or its summary is not smaller, the ordinary preview is used and\n"
        "     the line says why. Costs a Haiku call (about one cent) per summarised output.\n"
        "\n"
        "Evidence: in the savings session's data only 1.4% of calls add 10K+ tokens yet carry 37% of the\n"
        "context growth; the estimated gain is about 3 points of session cost at a 30% re-read rate and 1\n"
        "point at 60% (estimated, never run live), so it ships off. `dev/ctx_ab/spill_replay.py` counts the\n"
        "outputs on your own sessions that would be summarised. No effect while spill_threshold_lines is off."),
    "group": CONTEXT_GROUP,
}
SETTINGS["spill_summary_lines"] = {
    "default": "400",
    "values": None,
    "validate": "a whole number of lines, 100 or more",
    "summary": "spill_summary: summarise a spilled output of at least this many lines (default 400).",
    "detail": "Only read when spill_summary is on.",
    "group": CONTEXT_GROUP,
}
SETTINGS["savings_preset"] = {
    "default": "none",
    "values": ["none", "lean"],
    "summary": "A ready-made set of cost-saving choices: lean (0.22.0). Reversible: none puts the old values back.",
    "detail": (
        "none  no preset; every setting is yours  (default)\n"
        "lean  sets expiry_guard.min_tokens 120000 and rules_injection auto, and leaves everything else\n"
        "      alone (auto_compact stays as it is: warn unless you opted in). `none` restores what each of the two was\n"
        "      before; `show` lists what lean changed.\n"
        "\n"
        "Why 120000: break-even of cutting before the cache lapses against rewriting it, about 115-120K\n"
        "(estimated, 1,139 idle gaps over an hour in 565 sessions). Why auto: gt's start-up cost makes small\n"
        "sessions cost more with gt (estimated). Neither is measured end to end yet. See the MANUAL for the\n"
        "launcher flag (a CLI flag, not a setting) and the effort lever."),
    "group": CONTEXT_GROUP,
}
SETTINGS["calm_start"] = {
    "default": "auto",
    "values": ["auto", "off"],
    "summary": "A calm session start for plain-mode roles: three plain lines instead of task and handoff counts (0.22.0).",
    "detail": (
        "auto  when your persona (or its parent pack) is plain-mode (project manager, product manager,\n"
        "      executive, leadership), the session start shows at most three plain lines in place of the\n"
        "      TASKS and HANDOFFS lines: what is due soon, whether a handoff is waiting, and what to say\n"
        "      next. Details are one command away (/gt:gt-list). No persona, or a persona that is not\n"
        "      plain-mode: unchanged.  (default)\n"
        "off   the TASKS and HANDOFFS lines for everyone, as before 0.22.0\n"
        "\n"
        "MUST DO rows, the write queue, sandbox and bypass-permissions warnings are never replaced.\n"
        "Only the SessionStart surface changes; it adds no model-visible text."),
    "group": CONTEXT_GROUP,
}
SETTINGS["startup_output"] = {
    "default": "compact",
    "values": ["compact", "full"],
    "summary": "How much the session-start checks say: one line when healthy, or the long form (0.21.4).",
    "detail": (
        "compact  healthy checks share ONE line ('gt 0.22.0 current · components clean (43 hooks\n"
        "         wired) · workers clean (2 alive, 0 orphaned)'); a check expands only when it is NOT\n"
        "         healthy (drift, an orphan, a newer release). The report card gives counts, one line\n"
        "         each, with no session-id lists and no 'why this matters' sentences; its ASK THE USER\n"
        "         close-out question is kept word for word. The usage meter is one line of\n"
        "         percentages (no tip, no gt-farm line, no 'Quiet this'). MUST DO rows are cut to about\n"
        "         100 characters; handoffs are a count plus the oldest one. The push line is one line\n"
        "         and carries the push command only when the vault is ahead.  (default)\n"
        "full     every check prints its long form, as before 0.21.4\n"
        "\n"
        "Only the SessionStart hook output changes: the terminal (systemMessage) and the model\n"
        "(additionalContext) get the same compact text, and every check still runs. Hand-run checks\n"
        "(gt_components.py check, gt_workers.py check, /gt:gt-doctor) always print the long form.\n"
        "On the owner's machine on 2026-10-15 the long form was about 3,700 characters (some 900\n"
        "tokens) at every session start; compact said the same things in about 1,500. The reasons\n"
        "behind each report-card item are in /gt:gt-help and in `explain report_card`."),
    "group": CONTEXT_GROUP,
    "plain": {
        "intro": (
            "When a session starts, gt runs its health checks and tells you (and Claude) what it found. "
            "Compact says it in a line or two and only spells a check out when something needs you; "
            "full prints every check's long report, which costs a few hundred tokens every session."),
        "options": {
            "compact": {"summary": "One line when everything is healthy; details only for what needs you."},
            "full": {"summary": "Every check's long report at every session start, as gt did before 0.21.4."},
        },
        "recommended": "compact",
        "not_sure": "Leave it on compact. Anything unhealthy is still spelled out in full.",
        "change_later": "Run /gt:gt-settings startup_output <compact|full> in Claude (or gt_settings.py set startup_output <value>); it applies from the next session start.",
    },
}
SETTINGS["spill_threshold_lines"] = {
    "default": "off",
    "values": None,
    "validate": "off, or a whole number of lines, 20 to 100000",
    "summary": "Keep a long command output out of the conversation: write it to a file, show the ends (0.21.4).",
    "detail": (
        "off       nothing changes  (default)\n"
        "N lines   when a Bash command finishes successfully with more than N lines of output, the\n"
        "          full output is written to an owner-only file under ~/.claude/golden-thread/spill/\n"
        "          and Claude sees the first and last lines, the line count, up to 20 lines that look\n"
        "          like errors, and the file's path. It can read the file if it needs the rest. 200 is\n"
        "          a sensible first value.\n"
        "\n"
        "Before anything is written the output is scanned for credentials: each credential-shaped line is\n"
        "replaced, in the file and in the preview, by `[gt: line N withheld -- looked like a credential\n"
        "(rule)]`, and the preview header says how many. If the scan cannot run, no file is kept and the\n"
        "output comes through whole, with a notice. A preview line over 300 characters is shortened at a\n"
        "word boundary, never mid-word. `gt_spill.py run --summarize` sends the masked file only to an\n"
        "engine on this machine (127.0.0.1, ::1 or localhost, or a service-table row marked `lan_ok: yes`).\n"
        "\n"
        "Works through a PostToolUse hook replacing the tool output (updatedToolOutput, Claude Code\n"
        "2.1.121+). Two limits, stated plainly: Claude Code runs PostToolUse only for a command that\n"
        "succeeded, so the output of a FAILING command (a red test run) is not touched -- run those as\n"
        "`gt_spill.py run -- <command>`, which works for any exit status; and a command Claude wanted\n"
        "in full (a `cat` of a file it is reading) costs one extra read of the spill file, so add the\n"
        "comment `# gt:no-spill` to a command to leave its output alone. The files are pruned after 7\n"
        "days or 256 MB. Ships OFF until it has been run live on a real session (the hook output is\n"
        "verified against Claude Code's documented schema, not yet against a model)."),
    "group": CONTEXT_GROUP,
}
SETTINGS["spill_preview"] = {
    "default": "smart",
    "values": ["smart", "ends"],
    "summary": "How a spilled output is shortened: by its kind (test run, log), or first and last lines only (0.22.0).",
    "detail": (
        "smart  when spill_threshold_lines is on and an output is spilled, the preview recognises what kind\n"
        "       of output it is and shortens it that way  (default)\n"
        "         test output  pytest, unittest, jest, go test, cargo test, tests/run.sh: the passing\n"
        "                      lines are folded away and counted; failures and the verdict are kept\n"
        "         log          lines equal once numbers, ids and times are masked are folded to `line (xN)`\n"
        "       An output it does not recognise, or one it would shorten by less than 20%, gets the ends\n"
        "       preview. The full text is always in the spill file, so nothing is lost.\n"
        "ends   the first lines, the last lines and the lines that look like errors, whatever the output is\n"
        "\n"
        "A preview is never larger than the output it replaces (then the output is left whole), and every\n"
        "cut says how many lines it left out. No effect while spill_threshold_lines is off. Idea from\n"
        "hystax/optscale-kompressor; `dev/ctx_ab/spill_replay.py` measures it on your own sessions."),
    "group": CONTEXT_GROUP,
}
SETTINGS["paste_intake"] = {
    "default": "off",
    "values": ["off", "ask", "auto"],
    "summary": "Keep a very large paste out of the conversation: save it, block the prompt, offer a digest (0.21.4).",
    "detail": (
        "off   nothing changes  (default)\n"
        "ask   a prompt longer than paste_intake_chars is saved to an owner-only file under\n"
        "      ~/.claude/golden-thread/intake/ and BLOCKED before Claude sees it, with one line telling\n"
        "      you the saved path and what to type next: /gt:gt-digest <file> <what you want>. Each\n"
        "      credential-shaped line is replaced in the saved file by `[gt: line N withheld -- looked like\n"
        "      a credential (rule)]` and the line says how many. Send the same prompt again within 3\n"
        "      minutes and it goes through whole, those lines included; with no prompt\n"
        "      history (Claudian, another SDK app) paste it again, or type: read <file>.\n"
        "auto  the same, and when a local engine on THIS machine is set up (gt-farm: a `local: yes` row\n"
        "      whose base_url is 127.0.0.1, ::1 or localhost, or one you marked `lan_ok: yes`) and the\n"
        "      text holds no credential, a first digest is started in the background so it is ready\n"
        "      when you ask. Nothing is sent anywhere else.\n"
        "\n"
        "If the credential scan cannot run, no file is kept and your prompt goes through whole, with a\n"
        "notice.\n"
        "\n"
        "The hook sees the TEXT of the prompt, with a collapsed [Pasted text #N] already expanded in\n"
        "place. It does not see a pasted IMAGE (the prompt carries only an [Image #N] placeholder), so\n"
        "images are handled only when you give /gt:gt-digest a file path. A blocked prompt is not added\n"
        "to the conversation, and the block message leaves the text out (suppressOriginalPrompt), but\n"
        "Claude Code still keeps it in your prompt history. A prompt starting with / is never blocked.\n"
        "Below the break-even size (gt_break_even.py) a subagent costs more than the paste, so with no\n"
        "local engine the effective limit is raised to that size. A headless run (claude -p, claude mcp\n"
        "serve, the GitHub Action; told apart by CLAUDE_CODE_ENTRYPOINT) is never held: nobody is there\n"
        "to send it again. Ships OFF until proven live."),
    "group": CONTEXT_GROUP,
    "plain": {
        "intro": (
            "When you paste something very large, all of it goes into the conversation, and every "
            "later message pays to carry it. This can catch the paste first: it keeps the text in a "
            "private file, does not send it to Claude, and tells you how to have a cheap helper read "
            "it and bring back only what you asked for. Any line that looks like a password or key is "
            "blanked in the saved copy, and the message says how many."),
        "options": {
            "off": {"summary": "Pastes go to Claude as they always have."},
            "ask": {"summary": "A very large paste is saved and held back; you decide what happens next."},
            "auto": {"summary": "As ask, and a model on this machine starts a first summary if you have one."},
        },
        "recommended": "off",
        "not_sure": "Leave it off until you have tried /gt:gt-digest on a file by hand; then try ask.",
        "change_later": "Run /gt:gt-settings paste_intake <off|ask|auto> in Claude (or gt_settings.py set paste_intake <value>); it applies from the next message.",
    },
}
SETTINGS["load_receipt"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "At session start, show you one line saying what gt loaded and how big global-memory is (0.22.0).",
    "detail": (
        "on   (default) one line in the start-up message, for you only: how many Core rules, and how many\n"
        "     global-memory files, with an estimated size in tokens (characters / 4) against the soft\n"
        "     global_memory_budget. It is never added to what the model reads, so it costs no tokens.\n"
        "off  no line"),
    "group": HINTS_GROUP,
    "plain": {
        "intro": (
            "When a session starts, gt can show you one line saying what it set up for Claude and how "
            "big your always-on memory has grown, so you notice before it gets expensive."),
        "options": {
            "on": {"summary": "Show the line. Claude does not see it."},
            "off": {"summary": "Don't show it."},
        },
        "recommended": "on",
        "not_sure": "Leave it on.",
        "change_later": "Run /gt:gt-settings load_receipt <on|off> in Claude (or gt_settings.py set load_receipt <value>); it applies from the next session.",
    },
}
SETTINGS["global_memory_budget"] = {
    "default": "12000",
    "values": None,
    "validate": "off, or a whole number of tokens, 2000 to 200000",
    "summary": "A soft size for global-memory/, in tokens; the start-up line says when it is over (0.22.0).",
    "detail": (
        "A soft figure only: warn, never refuse. global-memory/ holds facts needed in every project, so\n"
        "it grows; this tells you when it has grown past what you meant. Size is the files' characters\n"
        "divided by four. `off` removes the comparison. A value that is not off or a number is read as\n"
        "the default 12000. Needs load_receipt on to be shown.\n"
        "\n"
        "There is no hard cap: gt does not load global-memory every turn (only the index, on request),\n"
        "so a cap would refuse writes to protect a cost that is not being paid."),
    "group": HINTS_GROUP,
}
GATEWAY_GROUP = "Services gt calls on its own"
GATEWAY_ORDER = ("gateway", "log_level", "telemetry", "batch_ledger", "gateway_failure_threshold", "gateway_cooldown_seconds", "gateway_call_timeout_seconds")
SETTINGS["gateway"] = {
    "default": "on",
    "values": ["on", "off"],
    "summary": "Pause an engine that keeps failing, so gt stops waiting on it (0.22.0).",
    "detail": (
        "on   (default) after gateway_failure_threshold failures in a row gt skips that engine for\n"
        "     gateway_cooldown_seconds, then tries it once; the farm moves to the next engine at\n"
        "     once instead of waiting out a timeout. Every call is noted in an audit log (time,\n"
        "     engine, outcome, how long: never an address, a key or any text sent or received).\n"
        "off  nothing is paused and nothing is recorded.\n"
        "\n"
        "See it: python3 gt_gateway.py status.   Close one by hand: gt_gateway.py reset ENGINE."),
    "group": GATEWAY_GROUP,
}
SETTINGS["telemetry"] = {
    "default": "off",
    "values": ["off", "local"],
    "summary": "Keep counts of what you use on this machine so you can see what sharing would send (0.22.0).",
    "detail": (
        "off    (default) nothing is counted or written.\n"
        "local  gt keeps counters (which features ran, which checks passed or failed, which error codes appeared)\n"
        "       and writes ONE payload a day to ~/.claude/golden-thread/telemetry/local.jsonl, on this machine.\n"
        "\n"
        "NOTHING IS SENT ANYWHERE: there is no sending code and no destination. A payload is a fixed shape of\n"
        "counts and names (gt version, platform, which modules are on, a random install id you can reset). A path,\n"
        "an address, a prompt, a note, a connection name or a credential has no field to sit in.\n"
        "See exactly what it would hold: python3 gt_telemetry.py preview. Start over: gt_telemetry.py reset-id."),
    "group": GATEWAY_GROUP,
}
SETTINGS["batch_ledger"] = {
    "default": "on",
    "values": ["on", "off"],
    "summary": "Count how many tool calls go out together, on this machine only (0.22.0).",
    "detail": (
        "on   (default) after every batch of tool calls gt writes ONE line to a local file: the time, how many calls,\n"
        "     the tool names, main thread or subagent, and a short hash of the prompt id. Nothing is sent anywhere,\n"
        "     no model is called, and a tool's input, a path, a command or a response is never stored.\n"
        "off  nothing is recorded and no folder is created. What was recorded earlier stays until you delete the\n"
        "     folder (~/.claude/golden-thread/state/batch-ledger).\n"
        "\n"
        "It measures how parallel a session was (Core rule 8) and cannot enforce anything: the event fires after\n"
        "the batch has run. See it: python3 gt_batch_ledger.py summary. The environment variable\n"
        "GT_BATCH_LEDGER=on|off overrides this setting. Turning it off is a privacy choice and needs no presence."),
    "group": GATEWAY_GROUP,
}
SETTINGS["log_level"] = {
    "default": "error",
    "values": ["off", "error", "info", "debug"],
    "summary": "How much gt writes to its own local log (0.22.0).",
    "detail": (
        "error  (default) only things that went wrong\n"
        "info   also what gt did: a circuit opened, a gate decided\n"
        "debug  everything it records\n"
        "off    nothing is written\n"
        "\n"
        "Every record is a fixed shape: a time, a component, a level, an event name, whole-number counts, an\n"
        "error code. A sentence, a path, an address or an email in any field is replaced with <redacted-field>\n"
        "and not written. The check is for shape, not meaning: text that looks like an identifier (letters, digits\n"
        "and dashes) is accepted as written, so never put a name or a credential into an event name or error code.\n"
        "Read it with python3 gt_log.py tail; hand it to someone helping you with gt_log.py export --redact. The audit files gt\n"
        "already keeps (unlock, LOTR, gateway, savings) keep their own formats and are listed by gt_log.py status."),
    "group": GATEWAY_GROUP,
}
SETTINGS["gateway_failure_threshold"] = {
    "default": "3",
    "values": None,
    "validate": "a whole number, 1 to 1000",
    "summary": "Failures in a row before an engine is paused (default 3).",
    "detail": ("A refused connection, a timeout or a server error counts; a bad request or a sign-in\n"
               "problem does not (the engine is reachable). One success resets the count."),
    "group": GATEWAY_GROUP,
}
SETTINGS["gateway_cooldown_seconds"] = {
    "default": "60",
    "values": None,
    "validate": "a whole number of seconds, 5 to 3600",
    "summary": "How long a paused engine is skipped before gt tries it once more (default 60).",
    "detail": ("After the pause exactly one call is let through. If it works the engine is back; if it\n"
               "fails the pause starts again."),
    "group": GATEWAY_GROUP,
}
SETTINGS["gateway_call_timeout_seconds"] = {
    "default": "120",
    "values": None,
    "validate": "a whole number of seconds, 10 to 3600",
    "summary": "The longest a gt-launched call to a service may take (default 120).",
    "detail": ("Read by callers through gt_gateway.call_timeout(); advisory, so a caller that has its\n"
               "own limit (the farm's --timeout) keeps it. A call that overruns is recorded as a\n"
               "timeout and counts toward pausing the engine."),
    "group": GATEWAY_GROUP,
}
SAFETY_GROUP = "Safety checks"
SAFETY_ORDER = ("write_scan", "fact_check", "subject_check", "capture_date", "refusal_limit", "session_search", "addon_scan", "mcp_pin",
                "addon_trusted_sources")
SETTINGS["write_scan"] = {
    "default": "warn",
    "values": ["off", "warn", "block"],
    "summary": "Look for hidden characters and attack phrases in what the broker is about to write to the vault (0.22.0).",
    "detail": (
        "off    no scan\n"
        "warn   (default) scan every queued write on an island (gt_island_scan.py: no network, no disk\n"
        "       writes, no secrets in its environment). Findings are written to the broker log as\n"
        "       `rule@line`, never the text, and hidden characters are also counted as would-have-\n"
        "       blocked events (`gt_shadow.py count`, and the doctor's `shadow` row). The write lands.\n"
        "block  as warn, and a write holding hidden characters (three or more zero-width characters,\n"
        "       tag characters, bidi controls) is refused and the file is left untouched. An attack\n"
        "       phrase (\"ignore all previous instructions\") only ever warns. A scan that cannot run\n"
        "       holds the write in the queue; in warn mode it is noted as `not-scanned`.\n"
        "\n"
        "Beside, not instead of, the credential withholding, which always runs. A single joiner\n"
        "inside an emoji is not hidden text. Warn first: a right-to-left note can hold legitimate\n"
        "bidi controls, so watch the shadow count for a release before choosing block.\n"
        "The island is sealed on macOS (Seatbelt), on Linux (bwrap, where the kernel allows user\n"
        "namespaces) and on Windows (an AppContainer, where Python is installed in Program Files). On a\n"
        "machine where none of those can start, the same scan runs in a clean environment and says so."),
    "group": SAFETY_GROUP,
    "plain": {
        "intro": (
            "Text can hide instructions that you cannot see, such as invisible characters, or tell the "
            "assistant to ignore its rules. Before anything is written into your notes, this checks for "
            "that in a sealed-off process that cannot reach the network or change any file."),
        "options": {
            "off": {"summary": "No check."},
            "warn": {"summary": "Check, write anyway, and keep a note of what it found."},
            "block": {"summary": "Refuse a write with hidden characters in it; warn about the rest."},
        },
        "recommended": "warn",
        "not_sure": "Leave it on warn.",
        "change_later": "Run /gt:gt-settings write_scan <off|warn|block> in Claude (or gt_settings.py set write_scan <value>); it applies from the next write.",
    },
}
SETTINGS["fact_check"] = {
    "default": "block",
    "values": ["off", "warn", "block"],
    "summary": "Check the claims in what the broker is about to write to the vault: a mistyped script or setting name blocks, links and paths only warn (0.22.0).",
    "detail": (
        "off    no check\n"
        "warn   check every queued write and note the result in the broker log; the write lands.\n"
        "block  (default) as warn, and a write is refused, with the file untouched, when it names a gt\n"
        "       script (`gt_x.py` in backticks) or a setting (in the \"setting `x`\" form) that is a near\n"
        "       miss of a real one -- a typo. The refusal names the kind and the line, never the text.\n"
        "       A name nowhere near a known one is unverified, not refused: the vault is shared between\n"
        "       machines and a plugin installed on one need not be on another. A [[wikilink]] to a page\n"
        "       that does not exist is only noted: a write may link forward to a page created later or in\n"
        "       the same batch.\n"
        "\n"
        "Three more kinds are checked and only ever warn: a version called the current, installed or\n"
        "latest one (against this gt's own), a test count beside \"latest receipt\" or \"last gate\" (against\n"
        "the ten newest passing receipts on this machine), and a quotation of 25 or more characters followed\n"
        "by its source (the source must hold it). They stay warn-only until the broker log's own counts over a\n"
        "week show they are safe to refuse on.\n"
        "String matching only: no model, no network. A claim the machine cannot decide (a path on another\n"
        "host, a decision, an opinion, another program's setting) is unverified and never blocks. A path\n"
        "the write says it just created, that is missing, is only noted: on the vault's old text,\n"
        "removed temp directories read as failures. Measured on the vault's existing text before the\n"
        "default was chosen: 0 of 512 script claims fail at the near-miss rule, with or without the farm\n"
        "plugin installed (a plain \"not found\" rule failed 3 of 512 and broke a test that names the\n"
        "farm scripts on a machine without that plugin). Links were first set to block as well and the Linux\n"
        "full suite showed five of gt's own writers (daily notes, the reminder import, the wiki index)\n"
        "link forward, so links warn; the vault's existing text is lint-clean and could not show that.\n"
        "Turn it off with `gt_settings.py set fact_check off` if it gets in the way."),
    "group": SAFETY_GROUP,
    "plain": {
        "intro": (
            "Notes sometimes name a script or a setting with a typo, and the mistake "
            "is then kept. Before a note is written, this checks those names against what is really "
            "installed; a link to a page that is not there yet is only noted. It cannot tell whether a sentence is true, only whether the "
            "things it points at exist."),
        "options": {
            "off": {"summary": "No check."},
            "warn": {"summary": "Check, write anyway, and keep a note of what failed."},
            "block": {"summary": "Refuse a note that names a script or setting with a typo in it."},
        },
        "recommended": "block",
        "not_sure": "Leave it on block; turn it off if it ever refuses something it should not.",
        "change_later": "Run /gt:gt-settings fact_check <off|warn|block> in Claude (or gt_settings.py set fact_check <value>); it applies from the next write.",
    },
}
SETTINGS["subject_check"] = {
    "default": "block",
    "values": ["off", "warn", "block"],
    "summary": "Refuse a new vault page whose `subject:` another page already holds (0.22.0).",
    "detail": (
        "off    no check\n"
        "warn   note the page that already holds the subject in the broker log; the write lands.\n"
        "block  (default) a `create` whose frontmatter `subject:` another page holds is refused, naming\n"
        "       that page; nothing is written. Write the new page with `supersedes: [[Old Page]]` to\n"
        "       replace it: both stay, and the old page is reported as superseded -- nothing is deleted.\n"
        "\n"
        "A subject is a lowercase slug with hyphens and dots for hierarchy (`hypervisor-fleet`,\n"
        "`host-fleet.node-6`; a child is not a duplicate of its parent). A page with no subject is\n"
        "not checked, so nothing changes until pages opt in. An append is not checked. A check that\n"
        "cannot run is noted as `not-checked` and never blocks."),
    "group": SAFETY_GROUP,
    "plain": {
        "intro": (
            "Two notes on the same thing drift apart. A note can say which thing it is about; this "
            "refuses to start a second note about a thing that already has one, unless the new note "
            "says it replaces the old. The old note is kept, marked as replaced."),
        "options": {
            "off": {"summary": "No check."},
            "warn": {"summary": "Check, write anyway, and keep a note of the clash."},
            "block": {"summary": "Refuse a second note about the same thing."},
        },
        "recommended": "block",
        "not_sure": "Leave it on block; it only acts on notes that name a subject.",
        "change_later": "Run /gt:gt-settings subject_check <off|warn|block> in Claude (or gt_settings.py set subject_check <value>); it applies from the next write.",
    },
}
SETTINGS["capture_date"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "Date a finding the broker appends to research.md or decisions.md when it carries no date (0.22.0).",
    "detail": (
        "on   (default) an append to a project's research.md or decisions.md whose first three non-blank\n"
        "     lines hold no date (YYYY-MM-DD) and no capture marker gets a line first:\n"
        "         <!-- captured: 2026-10-19 05:41 -->\n"
        "     It is 36 bytes and invisible when the page is read as a page. The write is never refused.\n"
        "off  no marker is added.\n"
        "\n"
        "Why: a dated finding can be ordered against another about the same thing, and a recalled one can\n"
        "say how old it is. A marker carrying ` (git)` or ` (uncommitted)` after the time was DERIVED by\n"
        "gt_date_backfill.py for an entry written before this existed; a plain one was recorded when the\n"
        "finding was captured. A block that already has a date, any other file, and a section replace are\n"
        "left alone."),
    "group": SAFETY_GROUP,
    "plain": {
        "intro": (
            "A note in your project log with no date can't be compared with a newer one or described as old. "
            "This adds a small hidden date line to any such note as it is saved. It never refuses a note."),
        "options": {
            "off": {"summary": "Add nothing."},
            "on": {"summary": "Add a hidden capture date to an undated log entry."},
        },
        "recommended": "on",
        "not_sure": "Leave it on.",
        "change_later": "Run /gt:gt-settings capture_date <on|off> in Claude (or gt_settings.py set capture_date <value>); it applies from the next write.",
    },
}
SETTINGS["refusal_limit"] = {
    "default": "count",
    "values": ["off", "count", "stop"],
    "summary": "Count how often a guard refuses the same thing, and optionally tell Claude to stop and ask (0.22.0).",
    "detail": (
        "off    nothing is recorded\n"
        "count  (default) each refusal by a guard is counted per session in a local file (a hash of the\n"
        "       rule, never the command or path). The deny text is never changed.\n"
        "stop   as count, and once the same guard has refused the same kind of action 3 times, or the\n"
        "       session has been refused 20 times in all, the deny text gets one more line: stop trying\n"
        "       variants, say what you were trying to do, and ask you.\n"
        "\n"
        "Covers the six guards: vault writes, foreign checkout, test before commit, protected paths,\n"
        "session claims and the scope contract. The count is local to this machine and kept 14 days."),
    "group": SAFETY_GROUP,
    "plain": {
        "intro": (
            "When Claude is told no by one of gt's guards, it sometimes keeps trying slightly different "
            "versions of the same thing. This counts those refusals, and can tell Claude to stop and ask "
            "you instead after the third one."),
        "options": {
            "off": {"summary": "No counting."},
            "count": {"summary": "Count quietly; nothing changes for Claude."},
            "stop": {"summary": "After three refusals of the same kind, Claude is told to stop and ask you."},
        },
        "recommended": "count",
        "not_sure": "Leave it on count; try stop once you see how often it would have mattered.",
        "change_later": "Run /gt:gt-settings refusal_limit <off|count|stop> in Claude (or gt_settings.py set refusal_limit <value>); it applies from the next refusal.",
    },
}
SETTINGS["session_search"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Search the text of your past sessions: an opt-in index kept on this machine (0.22.0).",
    "detail": (
        "off  (default) nothing is read, nothing is written, and the search says it is off\n"
        "on   at each session start gt reads what was added to your Claude Code transcripts and indexes\n"
        "     the TEXT of what you typed and what the assistant said (never tool calls, tool results or\n"
        "     thinking). Credential-shaped lines are blanked before anything is stored; if that check\n"
        "     cannot run, nothing is stored. The index is one owner-only file in\n"
        "     ~/.claude/golden-thread/state/, outside the vault and any synced folder.\n"
        "     Search: python3 gt_session_search.py search \"words\" [--days N] [--project P]\n"
        "\n"
        "An index of conversations gathers whatever was ever said in one, which is why it is off until you\n"
        "ask. `gt_session_search.py rebuild` deletes it. It needs a Python whose SQLite has FTS5; without it\n"
        "the feature says so and stays off."),
    "group": SAFETY_GROUP,
    "plain": {
        "intro": (
            "Claude Code already keeps a transcript of every conversation. This can build a private search "
            "over them, so you can ask 'what did we decide about X last week?' without remembering which "
            "session it was. It stays on your machine, blanks anything that looks like a password, and is "
            "off until you turn it on."),
        "options": {
            "off": {"summary": "No search. Nothing is read."},
            "on": {"summary": "Build and keep the private search index."},
        },
        "recommended": "off",
        "not_sure": "Leave it off until you want to search old sessions.",
        "change_later": "Run /gt:gt-settings session_search <on|off> in Claude (or gt_settings.py set session_search <value>); it applies from the next session.",
    },
}
SETTINGS["addon_scan"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "At session start, scan a skill, plugin or CLAUDE.md that is new or has changed (0.22.0).",
    "detail": (
        "on   (default) gt lists the skills in ~/.claude/skills and the project's .claude/skills, the\n"
        "     skill folders of installed plugins other than gt's own, and the project's CLAUDE.md. Each\n"
        "     one that is new or whose contents changed is scanned on an island (no network, no disk\n"
        "     writes) for hidden characters and instructions aimed at an AI. A finding is shown once,\n"
        "     with the rule, file and line and never the text. Nothing is edited, moved or disabled.\n"
        "     More than three new folders at once: it says to run /gt:gt-doctor, and leaves them\n"
        "     unscanned until you do. A scan that cannot run says so; it is never reported as clean.\n"
        "off  no scan\n"
        "\n"
        "A skill is text the assistant follows, so a hidden instruction in one is a way in. The stamp it\n"
        "keeps (content hash, source, scanner version) is ~/.claude/golden-thread/state/addon_stamp.json."),
    "group": SAFETY_GROUP,
    "plain": {
        "intro": (
            "Skills and plugins you install are instructions Claude follows. This looks at each one the "
            "first time it appears, and again if it changes, for hidden text or instructions meant to "
            "steer Claude. It only looks and tells you."),
        "options": {
            "on": {"summary": "Check new or changed skills and plugins, and tell me what it finds."},
            "off": {"summary": "Don't check."},
        },
        "recommended": "on",
        "not_sure": "Leave it on.",
        "change_later": "Run /gt:gt-settings addon_scan <on|off> in Claude (or gt_settings.py set addon_scan <value>); it applies from the next session.",
    },
}
SETTINGS["mcp_pin"] = {
    "default": "warn",
    "values": ["off", "warn"],
    "summary": "Tell me once when a connected MCP server adds a tool or changes a tool's description (0.22.0).",
    "detail": (
        "warn  (default) at session start gt reads the tool definitions Claude Code recorded in your\n"
        "      session transcripts (it never starts or asks a server), keeps a hash of each tool's\n"
        "      description and input schema, and reports once: a server first seen, a tool added, a\n"
        "      description or schema changed. Each new or changed description is also scanned on an\n"
        "      island for hidden characters and instructions aimed at an AI. It names the server, the tool\n"
        "      and the rule, never the text, and changes nothing.\n"
        "off   no check\n"
        "\n"
        "A tool description is text the model reads and believes, written by whoever runs the server, and\n"
        "a server can change it after you approved it. gt's own servers are skipped. It sees a description\n"
        "only after a model request carried it, so it reports at the next session start."),
    "group": SAFETY_GROUP,
    "plain": {
        "intro": (
            "An MCP server describes its tools to Claude in plain text, and can change that text later. "
            "This notices when it does, or when a new tool appears, and checks the new text for hidden "
            "instructions. It only tells you."),
        "options": {
            "warn": {"summary": "Tell me once about a new server, a new tool, or a changed description."},
            "off": {"summary": "Don't check."},
        },
        "recommended": "warn",
        "not_sure": "Leave it on warn.",
        "change_later": "Run /gt:gt-settings mcp_pin <warn|off> in Claude (or gt_settings.py set mcp_pin <value>); it applies from the next session.",
    },
}
SETTINGS["addon_trusted_sources"] = {
    "default": "",
    "values": None,
    "validate": "a comma list of marketplace names (letters, digits, dots, dashes, underscores), or empty",
    "summary": "Marketplaces whose plugins the add-on scan labels 'trusted source' instead of 'community' (0.22.0).",
    "detail": (
        "Empty (the default) means every plugin is labelled community. A plugin installed from a marketplace\n"
        "named here is labelled trusted source. The label only changes how a finding is described; a\n"
        "trusted source is scanned the same way and every finding is still reported."),
    "group": SAFETY_GROUP,
}
SETTINGS["paste_intake_chars"] = {
    "default": "20000",
    "values": None,
    "validate": "a whole number of characters, 2000 to 5000000",
    "summary": "How long a prompt must be, in characters, before paste_intake holds it back (0.21.4).",
    "detail": (
        "20000 is about 5,000 tokens. With no local engine the effective limit is raised to the\n"
        "break-even size, because below it a subagent costs more tokens than the paste would\n"
        "(`gt_break_even.py show`). A prompt that starts with / is never held back."),
    "group": CONTEXT_GROUP,
}
SETTINGS["break_even"] = {
    "default": "on",
    "values": ["off", "on"],
    "summary": "Only recommend handing a read to a subagent when the payload is bigger than the agent costs to start (0.21.4).",
    "detail": (
        "on   gt's own guidance (/gt:gt-digest, the spill and intake messages) recommends a subagent\n"
        "     only for a payload over the break-even size, and says to read smaller ones inline  (default)\n"
        "off  the size rule is not applied\n"
        "\n"
        "A subagent opens its own context (about 18,000 tokens for an Explore agent, measured) before\n"
        "it reads anything; delegating a smaller payload costs more than it keeps out. It is advice\n"
        "only: nothing is blocked. /gt-usage:gt-usage-savings shows each mechanism's net, and a\n"
        "mechanism whose 7-day net is negative is flagged there."),
    "group": CONTEXT_GROUP,
    "plain": {
        "intro": (
            "Handing a job to a helper costs something just to get the helper started. gt can hold "
            "back that suggestion when the job is too small to be worth it."),
        "options": {
            "on": {"summary": "Suggest a helper only when the job is big enough to pay for it."},
            "off": {"summary": "Suggest a helper whatever the size."},
        },
        "recommended": "on",
        "not_sure": "Leave it on. It only ever shortens advice; it never blocks anything.",
        "change_later": "Run /gt:gt-settings break_even <on|off> in Claude (or gt_settings.py set break_even <value>).",
    },
}
SETTINGS["break_even_tokens"] = {
    "default": "auto",
    "values": None,
    "validate": "auto, or a whole number of tokens, 4000 to 200000",
    "summary": "The size at which a subagent starts to pay for itself (0.21.4).",
    "detail": (
        "auto   the figure `gt_savings.py overhead --save` measured from this machine's own subagent\n"
        "       transcripts, else the shipped 18,000 (an Explore agent's opening context, measured\n"
        "       2026-10-15 over 27 runs)\n"
        "N      a figure of your own"),
    "group": CONTEXT_GROUP,
}
# -- Calibration schedule and budgets (0.21.0, item 44) --------------------------------------
SETTINGS["model_calibration_schedule"] = {
    "default": "manual",
    "values": ["off", "weekly", "monthly", "manual"],
    "summary": "When gt re-tests its model choices by itself: weekly, monthly, only when you run it, or "
               "never (0.21.0).",
    "detail": (
        "off      never; /gt:gt-calibrate and gt-optimize are the only ways\n"
        "manual   only when you run it  (default)\n"
        "weekly   a pass runs on its own once a week\n"
        "monthly  a pass runs on its own once a month\n"
        "\n"
        "The next run is always counted from the LAST run of any kind, so a manual run today moves the\n"
        "next automatic one to a week (a month) from today. A run missed because the machine was off\n"
        "happens once, at the next session start -- never a backlog. A scheduled run stays inside\n"
        "model_calibration_budget, model_calibration_max_weekly_pct and the preset's cap. The next\n"
        "due date is shown here and on /gt:gt-settings models."),
    "plain": {
        "intro": (
            "gt can re-test its own model choices now and then, because models change and so does your "
            "work. A test costs a little of your allowance. This sets whether it happens by itself and "
            "how often."),
        "options": {
            "off": {"summary": "Never by itself; only when you ask for it."},
            "manual": {"summary": "Only when you run it (the default)."},
            "weekly": {"summary": "About once a week, counted from the last test."},
            "monthly": {"summary": "About once a month, counted from the last test."},
        },
        "recommended": "manual",
        "not_sure": "Leave it at manual until you have seen what one test costs (gt_model_calibrate.py plan --estimate).",
        "change_later": "Run /gt:gt-settings model_calibration_schedule <off|manual|weekly|monthly> in Claude (or gt_settings.py set model_calibration_schedule <value>).",
    },
}
SETTINGS["model_calibration_budget_preset"] = {
    "default": "none",
    "values": ["none", "home", "corporate"],
    "summary": "A ready-made budget for calibration: home (monthly, small sample) or corporate "
               "(a dollar cap per seat per month) (0.21.0).",
    "detail": (
        "none       no preset; the individual settings apply  (default)\n"
        "home       sets the schedule to monthly and the sample to 2; a pass stops at the weekly\n"
        "           allowance line (model_calibration_max_weekly_pct)\n"
        "corporate  sets the schedule to monthly and the sample to 3; a pass is refused once this\n"
        "           month's calibration spend (an estimate, kept in\n"
        "           ~/.claude/golden-thread/model-calibration/spend.json) plus the next pass would pass\n"
        "           model_calibration_seat_cap_usd\n"
        "\n"
        "Setting a preset writes those values once; you can change them afterwards. See what a pass\n"
        "costs first: gt_model_calibrate.py plan --estimate."),
    "plain": {
        "intro": (
            "Re-testing models costs tokens. A preset sets a sensible spending limit for your situation "
            "so a test can never run away with your budget."),
        "options": {
            "none": {"summary": "No preset; you set the schedule, sample and budget yourself (the default)."},
            "home": {"summary": "For a personal plan: a small test once a month that stops when your weekly allowance is nearly used."},
            "corporate": {"summary": "For a paid, metered account: a small test once a month, refused once the month's spend would pass a dollar cap per person."},
        },
        "recommended": "none",
        "not_sure": "Choose home on a personal plan, corporate on a metered company account; otherwise none.",
        "change_later": "Run /gt:gt-settings model_calibration_budget_preset <none|home|corporate> in Claude (or gt_settings.py set model_calibration_budget_preset <value>).",
    },
}
SETTINGS["model_calibration_seat_cap_usd"] = {
    "default": "25",
    "values": ["5", "10", "25", "50", "100", "250"],
    "summary": "With the corporate preset: the most calibration may cost one person in a month, in USD "
               "(0.21.0).",
    "detail": (
        "Used only while model_calibration_budget_preset is corporate. Each pass that runs adds its\n"
        "estimate to this month's total (spend.json); a pass whose estimate would take the month over\n"
        "this is refused before anything is run. The month starts on the 1st."),
    "plain": {
        "intro": "The most one person's model re-testing may cost in a calendar month, in US dollars. It applies with the corporate preset.",
        "options": {k: {"summary": "Up to %s dollars a month." % k} for k in ("5", "10", "25", "50", "100", "250")},
        "recommended": "25",
        "not_sure": "Leave it at 25; one pass usually costs well under a dollar.",
        "change_later": "Run /gt:gt-settings model_calibration_seat_cap_usd <dollars> in Claude (or gt_settings.py set model_calibration_seat_cap_usd <value>).",
    },
}

# -- Skill run log (0.21.4): the evidence for calibrating a skill's model and effort ----------
SETTINGS["skill_runlog"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Keep a local record of how each gt skill ran, so /gt:gt-calibrate can grade a skill's "
               "model and effort (0.21.4).",
    "detail": (
        "off  nothing is recorded; calibration, gt-optimize and the models page behave exactly as\n"
        "     before  (default)\n"
        "on   a silent SessionStart hook reads Claude Code's own session transcripts and appends one\n"
        "     record per gt skill run to ~/.claude/golden-thread/skill-runlog/runs.jsonl: the skill,\n"
        "     the model and effort it ran at, tokens and wall clock (the fields the savings ledger\n"
        "     reads), how it ended, and a REDACTED digest of the task (the skill's arguments, and the\n"
        "     request that led to it). The first run also picks up the runs still in your transcripts\n"
        "     (30 days). A session that was killed contributes its runs at the next session start.\n"
        "\n"
        "Every digest passes the intake scan (credentials, prompt injection) before it is written; one\n"
        "that fails is left out and counted, never written and never sent to a model. Nothing leaves\n"
        "the machine, and the log is not written into a vault or a git repo. Recording adds no model\n"
        "call and prints nothing.\n"
        "\n"
        "A calibration pass (/gt:gt-calibrate, or gt-optimize with model_calibration report) then grades\n"
        "each skill that has skill_runlog_min_runs completed runs: it replays a sample one model tier\n"
        "down, one up, one effort higher and at the current choice, has the zero-context adjudicator\n"
        "compare the answers, and prints keep, move-down, move-up, raise-effort or lower-effort with the exact\n"
        "gt_model_policy.py set --skill command. Nothing is applied. The pass spends allowance, under\n"
        "the same budget, weekly-allowance line and confirmation as the stage pass\n"
        "(request 2026-10-14-calibrate-skill-level-model-effort)."),
    "plain": {
        "intro": (
            "Every gt skill runs on a model and effort picked by what kind of job it is, never by measuring. "
            "Turning this on makes gt keep a small private note of each skill run on this machine, so that "
            "later it can test whether a cheaper model would have done as well."),
        "options": {
            "off": {"summary": "Nothing is kept (the default)."},
            "on": {"summary": "gt keeps a note of each skill run on this machine only: which skill, which model, "
                              "how long, how many tokens, and a short cleaned-up summary of what you asked. "
                              "Secrets are blanked out and anything suspicious is left out entirely."},
        },
        "recommended": "off",
        "not_sure": "Leave it off until you want to know whether your skills run on the right model. It costs "
                    "nothing to turn on, but testing the notes later uses some of your allowance.",
        "change_later": "Run /gt:gt-settings skill_runlog <on|off> in Claude (or gt_settings.py set skill_runlog <value>).",
    },
}
SETTINGS["skill_runlog_min_runs"] = {
    "default": "5",
    "values": ["2", "3", "5", "8", "10"],
    "summary": "Fewer completed, recorded runs than this and a skill is \"not calibrated\" instead of getting "
               "a verdict (0.21.4).",
    "detail": (
        "A skill's tasks differ far more from run to run than a pipeline stage's, so a verdict needs\n"
        "more evidence than the stage minimum (model_calibration_min_runs, 3): the default is 5\n"
        "completed runs. A run that was interrupted, failed or was still open when it was last read does\n"
        "not count. Raise it for verdicts on more evidence; a skill below it is listed as not calibrated,\n"
        "with how many runs it has and how many it needs."),
    "plain": {
        "intro": "How many finished runs of a skill gt wants on record before it will judge that skill's model.",
        "options": {k: {"summary": "%s finished runs." % k} for k in ("2", "3", "5", "8", "10")},
        "recommended": "5",
        "not_sure": "Leave it at 5.",
        "change_later": "Run /gt:gt-settings skill_runlog_min_runs <number> in Claude (or gt_settings.py set skill_runlog_min_runs <value>).",
    },
}

# -- Farm first (0.21.4): use your own engines for routine work, once each has been measured -------
SETTINGS["farm_first"] = {
    "default": "suggest",
    "values": ["off", "suggest", "yes"],
    "summary": "Offer the routine work your own local engines can take, and say what each engine is good "
               "for (0.21.4). Set by farming; change only to override.",
    "detail": (
        "off      gt never offers or recommends farm work: no calibration-based recommendation, no\n"
        "         automatic farm work, no local review in the commit step\n"
        "suggest  the default. gt offers it and prints the command: after you add a local engine it tells\n"
        "         you to calibrate it, /gt:gt-settings models shows each engine's verdicts and the work\n"
        "         your role can hand it, and the farm ladder prints the start rung a calibration\n"
        "         recommends. Nothing starts by itself\n"
        "yes      a statement, not a hint. gt does the first steps for you: it calibrates a newly added\n"
        "         engine once (the Claude cost is estimated and checked against model_calibration_budget\n"
        "         first), and turns the local review in the commit step on when a local engine is set up.\n"
        "         And the assistant hands any inline task an engine can do (a draft, a summary, a second\n"
        "         opinion on a diff; nothing that needs a shell, files, git or the vault) to a calibrated\n"
        "         engine without asking, the one DART (Dynamic AI Routing Tool, `ladder --next`) says is\n"
        "         next by headroom: your own engine first, a hosted one only for a packet\n"
        "         marked public, after the Releasable gate and the scrub pass. Claude does the task itself\n"
        "         only when no engine passed calibration for it, the gate refuses, or it needs live tools\n"
        "\n"
        "An engine whose model has NO calibration on record gets no automatic work in any mode: the\n"
        "calibration (gt_farm_calibrate.py) sends a fixed set of harmless probes to the engine and to\n"
        "Claude and keeps the verdicts per model, so switching between models does not measure again.\n"
        "A plain `gt_farm_send.py send --service X` is your own choice and always works.\n"
        "\n"
        "Turning it on with no local engine configured prints how to get one: python3 gt_farm_engine.py\n"
        "install NAME --model FILE --port N, and the FARM-LOCAL-ENGINES guide. It never fails."),
    "plain": {
        "intro": ("gt can hand routine, low-judgement work (summaries, pulling fields out of a note, a second "
                  "look at a change) to an AI model running on your own computer instead of using your "
                  "Claude allowance. Before it does, it tests the model on harmless practice tasks."),
        "options": {
            "off": {"summary": "gt never suggests or uses your own models."},
            "suggest": {"summary": "gt tells you what your own models could take and shows the commands. "
                                   "It changes nothing until you run one (the default)."},
            "yes": {"summary": "gt tests a newly added model once, within your calibration budget, uses it for "
                               "the work it passed, and Claude hands the writing and thinking an engine can do "
                               "to the cheapest tested engine without asking: your own first, a hosted one only "
                               "after the privacy checks pass. Claude is the fallback, not the default."},
        },
        "recommended": "suggest",
        "not_sure": "Leave it on suggest. Nothing runs without you, and /gt:gt-settings models shows what is possible.",
        "change_later": "Run /gt:gt-settings farm_first <off|suggest|yes> in Claude (or gt_settings.py set farm_first <value>).",
    },
}
SETTINGS["commit_local_review"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Before a commit, ask a calibrated local engine for a second opinion on the staged change "
               "(advisory only, 0.21.4). Set by farming; change only to override.",
    "detail": (
        "off  no review (the default), unless farm_first is yes and you never set this: then it is on\n"
        "     whenever a calibrated local engine exists\n"
        "on   /gt:gt-allin-commit sends the staged diff, bounded in size, to a local engine that is\n"
        "     calibrated for code review, and prints what it found under 'local review'\n"
        "\n"
        "The review is ADVISORY and never blocks a commit. Its findings are UNVERIFIED suggestions: in one\n"
        "trial 3 of 10 were real defects that no test had caught and 7 needed Claude to dismiss, so\n"
        "check each before acting on it. The diff goes through the secret scan and the intake scan first;\n"
        "any hit skips the review and says which kind, never the content. The diff goes to a\n"
        "`local: yes` engine only, and the saving is recorded in the savings ledger."),
    "plain": {
        "intro": ("When you commit, gt can ask an AI model on your own computer to look over the change as a "
                  "second reader. It only suggests; it never stops a commit, and its suggestions can be wrong."),
        "options": {"off": {"summary": "No review (the default)."},
                    "on": {"summary": "A local model reads the change before it is committed and lists anything "
                                      "it thinks looks wrong. You check each point."}},
        "recommended": "off",
        "not_sure": "Leave it off until you have a local model set up and tested.",
        "change_later": "Run /gt:gt-settings commit_local_review <on|off> in Claude (or gt_settings.py set commit_local_review <value>).",
    },
}
# -- farming (0.23.0): ONE level that sets the four farm choices (design-farm-modes.md, sections 2 and 5) ---------
FARMING_LEVELS = ("off", "review", "first", "default")
# level -> the derived values, in apply order. `default` is `first` plus mandatory gate scripts (the gates are
# scripts that no setting turns off, so the derived values are the same as `first`).
FARMING_TABLE = {
    "off":     (("farm_first", "off"),     ("farm_ladder", "off"), ("farm_share", "off"), ("commit_local_review", "off")),
    "review":  (("farm_first", "suggest"), ("farm_ladder", "on"),  ("farm_share", "off"), ("commit_local_review", "on")),
    "first":   (("farm_first", "yes"),    ("farm_ladder", "on"),  ("farm_share", "on"),  ("commit_local_review", "on")),
    "default": (("farm_first", "yes"),    ("farm_ladder", "on"),  ("farm_share", "on"),  ("commit_local_review", "on")),
}
FARMING_KEYS = tuple(k for k, _ in FARMING_TABLE["off"])
SETTINGS["farming"] = {
    "default": "off",
    "values": list(FARMING_LEVELS),
    "summary": "How much of your work gt hands to farm engines (local or online) instead of the main model: "
               "off, review, first or default. One word sets four settings (0.23.0).",
    "detail": (
        "off      the main model does everything. Nothing is handed out, no local review at commit\n"
        "review   the main model builds. A farm engine reviews your diffs and drafts text; the main\n"
        "         model is the builder and the final judge. (farm_first suggest, commit_local_review on,\n"
        "         farm_ladder on, farm_share off)\n"
        "first    a farm engine drafts and tests first; the main model applies the result and takes over\n"
        "         whatever the engine could not do. (farm_first yes, farm_ladder on, farm_share on,\n"
        "         commit_local_review on)\n"
        "default  the farm builds; the main model only gates and takes security-critical work (signing,\n"
        "         locks, keys, approvals). Same values as first, and the gate scripts are mandatory\n"
        "\n"
        "WHO DOES THE WORK. At review and first, the main model is the one you chat with; farm engines are\n"
        "every other model, and a farm engine never becomes a second main model. The main model need not be\n"
        "Claude: the gates below are scripts and work the same for any main model, and a weaker main model\n"
        "is capped at review.\n"
        "WHERE ENGINES RUN. Local engines run on your machine and nothing leaves it; online engines are\n"
        "hosted services; mixed tries local first, online second. Which engines exist comes from your\n"
        "farm_services table (see /gt:gt-settings farm); this setting does not add engines.\n"
        "SAFETY IS SCRIPTS, NOT MODELS. Every farmed task goes through scripts that call no model: the\n"
        "return must match its contract, the targeted tests run against it, an engine may touch only its\n"
        "packet's files, retries are bounded, and an engine must have passed calibration for that kind of\n"
        "task. A claim of success from an engine counts for nothing. Every task ends as exactly one of four\n"
        "outcomes: passed, escalated (the next engine or the main model took over), failed, or refused\n"
        "(a gate said no). The run summary lists every one that is not passed, with its reason and the\n"
        "model that ran it, so a failed farm result is never quiet.\n"
        "\n"
        "Setting it writes farm_first, farm_ladder, farm_share and commit_local_review in one step and\n"
        "prints before and after. A value you set yourself on one of those four afterwards wins, and\n"
        "`gt_settings.py show farming` lists each one as derived or overridden. farm_ladder and farm_share\n"
        "need the farm module; with it off they are kept but not in effect, and the output says so.\n"
        "`farm_first yes` means `farming first`."),
    "plain": {
        "intro": ("gt can hand part of your work to other AI models (on your own computer, or hosted online) so "
                  "your main model, and your allowance, are used less. One word picks how much. Nothing is "
                  "taken on trust: plain scripts, not an AI, check every result, and every task ends as "
                  "passed, escalated, failed or refused, so a failure never goes by quietly. Your main model "
                  "does not have to be Claude; the checks work the same for any model."),
        "options": {
            "off": {"summary": "Your main model does everything. No farm work, no second opinion at commit."},
            "review": {"summary": "Your main model builds. Another model, local or online, looks over your "
                                  "changes and drafts. The main model has the final say."},
            "first": {"summary": "Another model drafts and tests first; the main model applies the result and "
                                 "steps in when that model falls short. Local engines go first, then online."},
            "default": {"summary": "Other models build. The main model only checks, and does anything touching "
                                   "signing, keys, locks or approvals itself. The check scripts cannot be skipped."},
        },
        "recommended": "review",
        "not_sure": ("Choose review: the main model still builds everything, and a second model only reads "
                     "along. Move to first once you have a calibrated engine and trust the summaries."),
        "change_later": ("Run /gt:gt-settings farming <off|review|first|default> in Claude (or gt_settings.py set "
                         "farming <value>). `gt_settings.py show farming` shows the level and every value it "
                         "set, and whether you overrode one."),
    },
}


def _farming_stored():
    v = _load().get("farming")
    return v if isinstance(v, str) and v in FARMING_LEVELS else None


def _farming_line(key, level):
    """-> (value, source, note) for one derived setting under `level`."""
    want = dict(FARMING_TABLE[level])[key]
    raw = _load().get(key)
    spec = SETTINGS.get(key)
    note = ("the farm module is off: kept, not in effect (install.sh --with farm)"
            if spec is None or spec.get("orphaned") else "")
    if raw is None:
        return want, "derived", note
    if str(raw).strip().lower() == want:
        return want, "derived", note
    return str(raw), "overridden (farming %s would give %s)" % (level, want), note


def farming_lines():
    level = _farming_stored()
    if level is None:
        return ["farming: not set   (farm_first, farm_ladder, farm_share and commit_local_review keep their own "
                "values; pick a level with: gt_settings.py set farming off|review|first|default)"]
    out = ["farming: %s" % level]
    for key in FARMING_KEYS:
        val, src, note = _farming_line(key, level)
        out.append("  %-20s %-8s %s%s" % (key, val, src, ("   [%s]" % note) if note else ""))
    out.append("  engines: local or online as listed in your farm_services table "
               "(python3 gt_settings.py farm); gates are scripts: outcomes passed, escalated, failed, refused")
    out.append("  change it: gt_settings.py set farming off|review|first|default")
    return out


def _set_farming(value, was_alias=False):
    d = _load()
    if not d.get("vault_path"):
        print("refusing to write %s: it has no vault_path. Run /gt:gt-init first." % CONFIG)
        return 2
    before = {k: get(k) for k in FARMING_KEYS}
    was = _farming_stored() or "not set"
    after = dict(FARMING_TABLE[value])
    for k, v in after.items():
        d[k] = v
    d["farming"] = value
    _save(d)
    print("farming: %s -> %s%s" % (was, value, "   (`farm_first yes` means farming first)" if was_alias else ""))
    for k in FARMING_KEYS:
        spec = SETTINGS.get(k)
        note = ""
        if spec is None or spec.get("orphaned"):
            note = "   [the farm module is off: kept, not in effect until install.sh --with farm]"
        print("  %-20s %s -> %s%s" % (k, before[k] if before[k] is not None else "-", after[k], note))
    if after["farm_first"] != "off":
        _farm_first_note(after["farm_first"])
    return 0

SETTINGS["usage_external"] = {
    "default": "auto",
    "values": ["off", "on", "auto"],
    "summary": "Whether the status line shows the farm segment: local engines up and jobs done, and what hosted "
               "open-source and other hosted models cost (0.22.0; three groups by kind from 0.23.0).",
    "detail": (
        "off   the status line never mentions farm engines\n"
        "on    the segment is shown (the same as auto)\n"
        "auto  the default: one short segment, three entries at most, grouped by KIND and not by provider:\n"
        "        local  engines up of total (a ? when the check is over two hours old) and jobs done\n"
        "        open   hosted open-source models, any provider: estimated cost\n"
        "        other  hosted models that are not open-source (Gemini and the like): estimated cost\n"
        "      A hosted group with no jobs in the window is hidden; local is shown whenever an engine is set up.\n"
        "      Per-provider and per-engine detail is in `gt_usage.py --now` and the console's Farming page.\n"
        "\n"
        "The figures cover the last 7 days, or everything since a reset (`gt_usage.py --reset`, or the button on\n"
        "the Farming page; `--reset clear` goes back). A reset is display only: it never deletes a ledger and\n"
        "never touches a farm_budgets cap, which still refuses sends exactly as before.\n"
        "\n"
        "The line reads one small file (~/.claude/golden-thread/farm/usage-glance.json) that the engine check\n"
        "(gt_farm_send.py engines check / status --refresh, also run at session start) writes, never the\n"
        "ledger. Dollar figures are ESTIMATED (~) from the tokens sent at the price-table rate; a provider's\n"
        "own balance is never read here."),
}
SETTINGS["explicit_model_policy"] = {
    "default": "leave",
    "values": ["leave", "warn", "downgrade"],
    "summary": "What to do when a spawn names Opus for work that measured fine on Sonnet: nothing, say so, or "
               "lower it (0.22.0).",
    "detail": (
        "leave      nothing is added  (the default)\n"
        "warn       a spawn that names opus for a class of work the advice table (model.advice.pack.json) has a\n"
        "           measured row for gets one line of context naming the class, the cheaper tier and the\n"
        "           evidence; a security-class spawn (model.classes.pack.json) that names a cheaper model than\n"
        "           Opus gets one line saying to use Opus. The model is never changed\n"
        "downgrade  as warn, and a spawn that names opus for a class the class table puts lower, with an advice\n"
        "           row that passes the gate, is CHANGED to the cheaper tier and one line says so. A\n"
        "           security-class spawn, or a model you typed in the prompt, is never changed\n"
        "\n"
        "A spawn is classified from its description and prompt in memory; only the class name is used or\n"
        "shown, nothing is stored. The shipped advice table is empty until a class has at least 30 judged\n"
        "runs with Opus needed in at most 10 percent, so today downgrade changes nothing. Any error leaves\n"
        "the spawn as it was. See `gt_settings.py models advise`."),
}
SETTINGS["opus_needed_sampling"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Measure which classes of agent work really need Opus: replay about 1 in 5 Opus agent runs one "
               "tier down and have a blind judge compare (0.22.0; spends allowance).",
    "detail": (
        "off  nothing is sampled or replayed  (the default)\n"
        "on   about one Opus agent run in five is replayed one tier down and a blind judge, which sees only\n"
        "     the task and two unlabeled answers, says which was better. `gt_model_calibrate.py opus-needed\n"
        "     rates` shows, per class of work, how often Opus was needed. A class needs 10 judged samples\n"
        "     before it can be a move-down candidate, and nothing moves by itself.\n"
        "\n"
        "The replays and the judge are real model calls, so this spends the allowance it is meant to save;\n"
        "that is why it is off by default. Only hashed ids, class names and verdicts are kept, never the\n"
        "prompt or an answer, and a run whose text looks like a credential is never replayed."),
}
SETTINGS["farm_budgets"] = {
    "default": "",
    "values": None,
    "validate": "name=dollars pairs, comma-separated (gemini=10,provider:google=30); each amount above zero",
    "summary": "A monthly dollar budget per hosted farm engine; a send that would pass it is refused (0.22.0).",
    "detail": (
        "Pairs of an engine's name (a row of the farm service table) and a monthly amount in dollars,\n"
        "for example `gemini=10,other=2.5`. `provider:NAME=dollars` caps every engine whose service-table row names\n"
        "that provider together; either the engine's or its provider's budget over refuses. Before a packet goes to a hosted engine gt_farm_send.py adds the\n"
        "month's estimated spend (tokens at the row's rate) to the packet's estimated cost; over the budget\n"
        "it refuses and names this setting. An engine with no entry has no budget. A local engine is never\n"
        "limited. The spend is an ESTIMATE from the ledger, not the provider's bill."),
}
SETTINGS["broker_media_daily_cap_usd"] = {
    "default": "20",
    "values": None,
    "validate": "dollars per day for all media engines together, a number of zero or more (0 = media engines refused)",
    "summary": "One daily dollar total for all media engines together through the farm broker, 20 by default; "
               "0 means no media is ever sent (0.23.0).",
    "detail": (
        "Read by gt-farm's broker (gt_farm_broker.py). It is ONE total, not a cap per engine: all media engines\n"
        "together may spend at most that many dollars per local calendar day, charged as units times the unit\n"
        "price from the farm's price table. A media engine with no unit price is refused.\n"
        "20  the default: about 580 pictures a day at $0.034\n"
        "0   unlike the text cap, 0 means NO picture, sound or clip is ever sent\n"
        "N   any other amount of zero or more; you can raise it or lower it\n"
        "Changed only like the other broker cap."),
}
SETTINGS["farm_media_image_size"] = {
    "default": "1K",
    "values": ["1K", "2K"],
    "summary": "The size asked for when a picture is made through the farm: 1K or 2K (0.23.0).",
    "detail": (
        "1K  the smaller picture  (default)\n"
        "2K  the larger picture; a larger picture can cost more per unit\n"
        "\n"
        "What it costs counts against broker_media_daily_cap_usd, the one daily total for all media.\n"
        "Changed only like that cap."),
}
SETTINGS["farm_media_video_resolution"] = {
    "default": "720p",
    "values": ["360p", "720p", "1080p"],
    "summary": "The resolution asked for when a clip is made through the farm: 360p, 720p or 1080p (0.23.0).",
    "detail": (
        "360p   the smallest clip\n"
        "720p   (default)\n"
        "1080p  the largest clip; a higher resolution can cost more per unit\n"
        "\n"
        "What it costs counts against broker_media_daily_cap_usd, the one daily total for all media.\n"
        "Changed only like that cap."),
}
SETTINGS["broker_daily_cap_usd"] = {
    "default": "0",
    "values": None,
    "validate": "dollars per hosted engine per day, a number of zero or more (0 = no cap)",
    "summary": "A daily dollar cap per hosted farm engine for queries through the farm broker; 0 means no cap (0.23.0).",
    "detail": (
        "Read by gt-farm's broker (gt_farm_broker.py), the one process that sends vault questions and other\n"
        "library callers' chats to an engine. With a value above 0 every hosted engine (a row that is not local)\n"
        "may spend at most that many dollars per local calendar day through the broker; at the cap the broker\n"
        "refuses (spend_cap_reached) before contacting the engine. Each call reserves an estimate first and is\n"
        "settled after; the charge is the larger of the reported tokens and the text's length / 4, priced from\n"
        "the farm's price table, kept in ~/.claude/golden-thread/broker/spend.json. A hosted engine with no price\n"
        "is refused while a cap is set. Local engines are never capped.\n"
        "farm_budgets (the monthly budget gt_farm_send.py applies) is separate and unchanged."),
}
# The Console's per-session spend limit (0.23.0, owner 2026-12-25): the setting only; nothing reads it yet.
SETTINGS["ui_session_spend_limit"] = {
    "default": "auto",
    "values": None,
    "validate": "auto | none | ask | a dollar amount above zero and at most 10000 (for example 25 or 2.50)",
    "summary": "The dollar limit for one gt_ui Console session: auto, none, ask, or an amount (0.23.0).",
    "detail": (
        "auto    no dollar limit on a Claude subscription, 100 dollars otherwise  (the default)\n"
        "none    no dollar limit\n"
        "ask     the limit is asked for when a session starts\n"
        "NUMBER  that many dollars, above zero and at most 10000\n"
        "\n"
        "Read when a console session starts: a session already running keeps the choice it started with.\n"
        "With ask, the session pauses at each 100 dollars, at the end of a turn, with a Continue or Stop\n"
        "card, and stays paused until you answer. The output-size cap is not changed by this setting.\n"
        "Locked: it changes only at a terminal, never from a Claude session or the gt_ui page, so neither\n"
        "can lift its own limit."),
}
# The farm service's overrides (0.23.0, owner 2026-12-08): the defaults are the accepted behaviour, and each one
# relaxes or tunes a farm safety limit, so all are locked (TERMINAL_ONLY, no value excepted).
_FARM_LOCKED = "Locked: it changes only at a terminal, never from a Claude session or the gt_ui page."
for _n, _d, _summary, _detail in (
        ("farm_require_cap", "on", "Whether the farm service needs a daily spend cap before it sends (0.23.0).",
         "on   with broker_daily_cap_usd at 0, or unreadable, the service sends nothing to a hosted engine  (default)\n"
         "off  the service sends with no daily cap"),
        ("farm_on_needs_check", "off", "Whether turning the farm service on after off asks for the owner check (0.23.0).",
         "off  `on` after `off` asks nothing; it still works only outside a Claude session  (default)\n"
         "on   `on` after `off` asks the owner check"),
        ("farm_keys_via_lotr", "on", "Whether a hosted farm engine's key must be in the LOTR store (0.23.0).",
         "on   a hosted row takes its key from the LOTR store  (default)\n"
         "off  a hosted row may keep its key in farm/keys/, where changing it asks nothing")):
    SETTINGS[_n] = {"default": _d, "values": ["off", "on"], "summary": _summary,
                    "detail": _detail + "\n" + _FARM_LOCKED}
FARM_LOCK_NUMBERS = ("farm_lock_secret_hits", "farm_lock_spend_multiple", "farm_lock_sends_minute",
                     "farm_lock_sends_day", "farm_lock_unknown_engines")
for _n, _d, _unit, _summary, _detail in (
        ("farm_lock_secret_hits", "5", "real-key findings in 60 minutes",
         "How many real-key findings in 60 minutes lock the farm service down (0.23.0).",
         "Counts findings of a real key (not a vague one, not one you accepted) in jobs for hosted engines."),
        ("farm_lock_spend_multiple", "2", "times the daily cap",
         "How many times the daily cap one engine's spend reaches before the farm service locks down (0.23.0).",
         "Compares one engine's settled spend for the day with broker_daily_cap_usd."),
        ("farm_lock_sends_minute", "240", "hosted sends in 60 seconds",
         "How many hosted sends in 60 seconds lock the farm service down (0.23.0).",
         "Counts hosted sends across all engines, on both routes."),
        ("farm_lock_sends_day", "4000", "hosted sends in a local day",
         "How many hosted sends in one day lock the farm service down (0.23.0).",
         "Counts hosted sends across all engines, on both routes, per local calendar day."),
        ("farm_lock_unknown_engines", "10", "requests in 10 minutes",
         "How many requests for an unknown hosted engine in 10 minutes lock the farm service down (0.23.0).",
         "Counts requests naming a hosted engine that is not in the signed manifest.")):
    SETTINGS[_n] = {"default": _d, "values": None,
                    "validate": "a whole number of %s, 0 to 1000000 (0 turns this trigger off)" % _unit,
                    "summary": _summary,
                    "detail": "%s\n%s by default; 0 turns this trigger off.\n%s" % (_detail, _d, _FARM_LOCKED)}

SETTINGS["farm_period_days"] = {
    "default": "7", "values": None, "validate": "a whole number of days, 1 to 30",
    "summary": "How many days one opened farm-sending period lasts (0.23.0).",
    "detail": "gt_farm_open.py opens a period of this length unless --days is given.\n7 by default.\n" + _FARM_LOCKED}

# -- Calibration limits (q3): how many calls one engine or one provider may have in flight, and how much of the
# -- Claude weekly allowance the pacing line may use. Locked like the other farm limits.
SETTINGS["engine_concurrency_default"] = {
    "default": "1", "values": None, "validate": "a whole number, 1 to 32",
    "summary": "How many calls one farm engine may have in flight at once.",
    "detail": "Applies to every engine that engine_concurrency_map does not name.\n1 by default.\n" + _FARM_LOCKED}
SETTINGS["provider_concurrency_default"] = {
    "default": "2", "values": None, "validate": "a whole number, 1 to 64",
    "summary": "How many calls all the engines of one provider may have in flight at once.",
    "detail": "Counts every engine of the same provider together.\n2 by default.\n" + _FARM_LOCKED}
SETTINGS["engine_concurrency_map"] = {
    "default": "", "values": None, "validate": "empty, or NAME=N pairs separated by commas (N 1 to 32)",
    "summary": "Per-engine overrides of engine_concurrency_default.",
    "detail": "Comma-separated NAME=N pairs, for example gem-flash=2,or-glm-5-3=1. NAME is an engine name; N is a whole "
              "number, 1 to 32. No spaces, no repeated names, at most 600 characters.\nEmpty by default.\n" + _FARM_LOCKED}
SETTINGS["claude_weekly_cap_pct"] = {
    "default": "100", "values": None, "validate": "a whole number of percent, 1 to 100",
    "summary": "The share of the Claude weekly allowance that the pacing line may use.",
    "detail": "Claude calls are refused while the week's use exceeds this share of the elapsed part of the week.\n"
              "100 by default.\n" + _FARM_LOCKED}
SETTINGS["claude_usage_refresh_minutes"] = {
    "default": "10", "values": None, "validate": "a whole number of minutes, 1 to 1440",
    "summary": "How often the Claude usage reading is refreshed.",
    "detail": "The pacing line reads the usage file; it is treated as stale after this many minutes.\n"
              "10 by default.\n" + _FARM_LOCKED}

# -- Judge steps (0.23.0, design 27 D10 3.8): a model only where judgement is needed, never needed to finish ------
SETTINGS["judge_paid"] = {
    "default": "ask",
    "values": ["off", "ask", "on"],
    "summary": "Whether a workflow's or a guide's judge step may ask anything but your own local engine (0.23.0).",
    "detail": (
        "A judge step asks a model to suggest an answer (a service, a name, a choice); the person can always\n"
        "answer it instead, and does when no model answers.\n"
        "off  only your own local engine (farm-local) is asked; nothing costs money or plan use\n"
        "ask  the default. A model beyond your local engine (the live session, headless on your plan login, a\n"
        "     hosted farm engine the step lists) is asked only after you click \"Ask a model to suggest (up to\n"
        "     $X, may go one attempt over)\" or answer y at the terminal\n"
        "on   runs you start use them without asking, within the step's cost_cap_usd and judge_run_cap_usd\n"
        "A run nobody is watching uses headless only when the step lists it, the owner enabled the workflow and\n"
        "a run window is open; it never uses the live session. With off it uses only the local engine."),
    "plain": {
        "intro": "Whether a judge step may ask a model that costs money or plan use.",
        "options": {
            "off": {"summary": "Only your own local engine. Nothing is paid."},
            "ask": {"summary": "Ask me first, each time. Recommended."},
            "on": {"summary": "Use them within the caps without asking."},
        },
        "recommended": "ask",
        "not_sure": "Leave it on ask. You always see the cap before a paid model is asked.",
        "change_later": "Run /gt:gt-settings judge_paid <off|ask|on> in Claude (or gt_settings.py set judge_paid <value>).",
    },
}
SETTINGS["workflow_hosted_ok"] = {
    "default": "off",
    "values": ["off", "on"],
    "summary": "Whether workflow and guide judge steps may use a hosted farm engine (0.23.0).",
    "detail": (
        "off  a judge step asks only your own engines, the live session or headless on your plan login  (default)\n"
        "on   a judge step that lists farm-hosted in its engines may send its input to a hosted farm engine, after a\n"
        "     clean scan of that input, within its caps; never for an every-N, event, then or wait start"),
    "plain": {
        "intro": "Whether a judge step may send its question to a hosted AI service from your farm table.",
        "options": {
            "off": {"summary": "Never. Recommended."},
            "on": {"summary": "Only for steps that list it, after a clean scan, within the caps."},
        },
        "recommended": "off",
        "not_sure": "Leave it off.",
        "change_later": "Run /gt:gt-settings workflow_hosted_ok <off|on> in Claude (or gt_settings.py set workflow_hosted_ok <value>).",
    },
}
SETTINGS["judge_run_cap_usd"] = {
    "default": "0.25",
    "values": ["0.05", "0.10", "0.25", "0.50", "1.00"],
    "summary": "The most every judge step of one run may spend together, in USD (0.23.0).",
    "detail": (
        "Shared by every judge step of a run, beside each step's own cost_cap_usd. Both are checked before\n"
        "every attempt against what was spent so far, so a run can go over by at most one attempt. Plan use\n"
        "(the live session, headless) counts at the notional cost Claude reports. Past the cap the person\n"
        "answers the step's own form; a run nobody is watching parks as needs-attention."),
    "plain": {
        "intro": "The most one run's judge steps may spend together, in US dollars.",
        "options": {k: {"summary": "Up to %s dollars a run." % k} for k in ("0.05", "0.10", "0.25", "0.50", "1.00")},
        "recommended": "0.25",
        "not_sure": "Leave it at 0.25; a judge's suggestion usually costs a few cents at most.",
        "change_later": "Run /gt:gt-settings judge_run_cap_usd <dollars> in Claude (or gt_settings.py set judge_run_cap_usd <value>).",
    },
}

# the order they are listed in; each is also reachable by its own name
MODELS_ORDER = ("model_profile", "agent_models", "adhoc_agent_model", "explicit_model_policy", "model_calibration", "model_calibration_sample",
                "model_calibration_budget", "model_calibration_runner",
                "model_calibration_min_runs", "model_calibration_remind_days",
                "model_calibration_max_weekly_pct", "model_calibration_schedule",
                "model_calibration_budget_preset", "model_calibration_seat_cap_usd",
                "skill_runlog", "skill_runlog_min_runs", "farming", "farm_first", "commit_local_review",
                "usage_external", "farm_budgets", "broker_daily_cap_usd", "broker_media_daily_cap_usd", "farm_require_cap", "farm_lock_secret_hits",
                "farm_lock_spend_multiple", "farm_lock_sends_minute", "farm_lock_sends_day", "farm_lock_unknown_engines",
                "farm_on_needs_check", "farm_keys_via_lotr", "farm_period_days", "engine_concurrency_default", "provider_concurrency_default", "engine_concurrency_map", "claude_weekly_cap_pct", "claude_usage_refresh_minutes", "opus_needed_sampling", "pipeline_keep_prompts", "pipeline_prompt_keep")
for _n in MODELS_ORDER:
    SETTINGS[_n]["group"] = MODELS_GROUP
for _n in HINTS_ORDER:
    SETTINGS[_n]["group"] = HINTS_GROUP


# -- High Security (the `paranoid` setting): installed-code integrity (0.21.0, item 21) ------------------------------------
# One master and one switch per part, grouped behind it. Children follow the master unless set
# explicitly (stored on / off / follow); every key is a security setting. The data and the plain
# words live in gt_paranoid.py, so the installer's questions (item #33) can reuse the text.
def _paranoid_plain(gp):
    """The plain-language entry for the master switch, built from gt_paranoid.TEXT so the words
    live once (item #33: the installer, --questions, gt-init and explain all read this)."""
    t = gp.TEXT[gp.MASTER]
    return {
        "intro": (
            "High Security protects gt's own program files from being changed behind your back. Those "
            "files include gt's hooks (small programs Claude Code runs automatically at set "
            "moments, which carry out your rules), so whoever can edit them can switch the rules off."),
        "options": {
            "off": {
                "summary": "gt's files are ordinary files you own; nothing extra protects them (the default).",
                "who": "Most people starting out, and anyone who upgrades often and wants no extra steps.",
                "without_asking": "Anything running as you, Claude included, can edit gt's program files if your security level lets it edit files.",
                "still_asks": "Whatever your security level asks; nothing extra.",
                "example": "A command Claude was tricked into running rewrites one of gt's guards: nothing stops it, and gt notices at the next session start.",
                "trade_off": "No extra steps on upgrades, but the protection is noticing afterwards, not preventing.",
            },
            "on": {
                "summary": "gt's installed files are locked by the operating system, unlocking needs you, and a signed list of the files is checked before each hook runs.",
                "who": t["who"],
                "without_asking": "Nothing about gt's own files: they cannot be changed until you unlock them.",
                "still_asks": "A confirmation (Touch ID, or a typed line) each time gt's files must be unlocked for an upgrade or a repair; some shell commands that touch gt's folders stop and ask.",
                "example": "You run an upgrade: gt asks you to confirm, unlocks the files, upgrades them and locks them again.",
                "trade_off": t["costs"],
            },
        },
        "parts": [title for _k, _n, title in gp.PARTS],
        "more": gp.explain_text(gp.MASTER),
        "recommended": "off",
        "not_sure": "Leave it off for now. Turn it on when you let Claude run commands on a machine that holds things you care about, and you are ready to confirm an unlock on upgrades.",
        "change_later": "Run gt_settings.py set paranoid on (or off) in a terminal; the status is shown by gt_integrity.py status.",
    }


def _paranoid_settings():
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import gt_paranoid as gp
    except Exception:                            # noqa: BLE001 - no group, no settings
        return
    SETTINGS[gp.MASTER] = {
        "default": "off", "values": ["off", "on"], "group": gp.GROUP,
        "summary": "Lock gt's installed code so it cannot be changed behind your back.",
        "detail": gp.explain_all() + "\n" + (
            "Set with:  python3 gt_settings.py set paranoid on | off\n"
            "A part:    python3 gt_settings.py set paranoid.<part> on | off | follow\n"
            "Status:    python3 ~/.claude/golden-thread/hooks/gt_integrity.py status"),
        "plain": _paranoid_plain(gp)}
    for key, _num, title in gp.PARTS:
        SETTINGS[key] = {
            "default": "off", "values": ["off", "on", "follow"], "group": gp.GROUP,
            "summary": "High Security part: %s." % title,
            "detail": gp.explain_text(key) + "\nfollow = do what `paranoid` does; on / off = "
                                           "decide this part yourself (off is logged)."}
    # single-use action tokens (item #32): the group's own master, then one switch per action
    for key in (gp.ACTION_MASTER,) + gp.ACTION_KEYS:
        name = key[len(gp.ACTION_PREFIX):] if key != gp.ACTION_MASTER else None
        SETTINGS[key] = {
            "default": "off", "values": ["off", "on", "follow"], "group": gp.GROUP,
            "summary": ("Single-use action tokens: the master for every action below." if not name
                        else "Single-use token for %s: %s." % (name, gp.ACTIONS_BY_NAME[name]["covers"])
                        + ("" if gp.ACTIONS_BY_NAME[name]["wired"] else " (not enforced yet)")),
            "detail": gp.explain_text(key) + "\nfollow = do what the group above does; on / off = "
                                           "decide this action yourself (off is logged)."}


_paranoid_settings()


def _model_profile():
    """The recorded model profile (install-choices.json), or None when none was recorded."""
    try:
        with open(os.path.expanduser("~/.claude/golden-thread/install-choices.json"),
                  encoding="utf-8") as fh:
            p = (json.load(fh).get("model") or {}).get("profile")
        return p if p in SETTINGS["model_profile"]["values"] else None
    except Exception:                            # noqa: BLE001
        return None


def _module_settings():
    """Register the settings every effectively-ON module declares (0.14.0).

    Read from each module's newest module.json via the gt_components beside this file
    (not whatever `gt_components` sys.path would find), so the registry and the
    installer agree on which modules are on. The plugin root is this file's own when it
    runs from a release (<root>/golden-thread/<ver>/scripts), otherwise the one
    install.sh wired into settings.json. A module setting never overrides a gt one.
    Anything missing -- an older gt_components, no plugin root -- registers nothing.

    0.15.0, the first modules with settings (watch, report card), found three gaps:

      * a module's `detail` was dropped, so `explain` lost the text saying why a setting
        exists. It is now carried when the module declares it.
      * with no reachable plugin source (moved, renamed, a gt-src folder deleted) nothing
        registered, so `get("watch")` answered None from inside the installed hook. The
        installed plugin caches are now read instead: install.sh keeps a cache only for
        modules that are on, and copies module.json into it.
      * design §4 "Remove": a value the user set survives a module being switched off.
        A module that is in the source tree but OFF registers its settings marked
        `orphaned` -- still readable, shown only when set, never deleted -- so turning it
        back on finds the value where it was left.
    """
    try:
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        spec = importlib.util.spec_from_file_location(
            "gt_components_for_settings", os.path.join(here, "gt_components.py"))
        gc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gc)
        ver_dir = os.path.dirname(here)
        if (os.path.basename(os.path.dirname(ver_dir)) == "golden-thread"
                and gc._newest_release(os.path.dirname(ver_dir)) is not None):
            root, gt_version = os.path.dirname(os.path.dirname(ver_dir)), os.path.basename(ver_dir)
        else:
            root, gt_version = gc.plugin_root_from_settings(), None
        mods = []                                   # (name, data, orphaned)
        if root and os.path.isdir(root):
            det = gc.module_detail(root, gt_version=gt_version)
            for m in gc.discover_modules(root):
                if m["reasons"]:
                    continue
                mods.append((m["name"], m["data"], det.get(m["name"], {}).get("state") != "on"))
        else:
            mods = [(n, d, False) for n, d in _cached_modules(gc)]
        # ON modules first, so an orphaned copy of a key never shadows a live one.
        for name, data, orphaned in sorted(mods, key=lambda t: t[2]):
            for s in data.get("settings") or []:
                if s["key"] in SETTINGS:
                    continue
                detail = s.get("detail") if isinstance(s.get("detail"), str) else s["summary"]
                SETTINGS[s["key"]] = {
                    "default": s["default"], "values": list(s["values"]),
                    "summary": (s["summary"] + " Set by farming; change only to override.")
                    if s["key"] in FARMING_KEYS else s["summary"], "module": name, "orphaned": orphaned,
                    "detail": "%s\n\nProvided by the %s module%s." % (
                        detail, name, " (currently OFF: a value you set is kept, and takes "
                        "effect again with install.sh --with %s)" % name if orphaned else "")}
    except Exception:
        return


def _cached_modules(gc):
    """-> [(name, data)] for every valid module.json in the installed plugin caches."""
    base = os.path.expanduser("~/.claude/plugins/cache/golden-thread-plugin")
    out = []
    try:
        plugins = sorted(os.listdir(base))
    except OSError:
        return out
    for plugin in plugins:
        vd = gc._newest_release(os.path.join(base, plugin))
        if vd is None:
            continue
        data, reasons = gc.validate_module(vd)
        if data and not reasons:
            out.append((data["name"], data))
    return out


# Plain-language text for the token-saving settings that had none (0.22.1): `explain NAME` and the help show it.
SETTINGS["usage_plan"]["plain"] = {
    "intro": ("Gt has a dozen settings that save tokens, and they only help when they agree with each other. "
              "This is one switch for the group. It saves what you had before it changes anything, so off always "
              "puts you back."),
    "options": {
        "off": {"summary": "No plan; every setting is yours (the default)."},
        "min": {"summary": "The safe few: findings and key facts kept at a cut, a cut is a clear, the advisor tells you when a cut pays, idle sessions are cut while their cache is warm, a nudge at 30%.",
                "who": "Anyone who wants less spend without gt ever cutting a session in the middle of your work.",
                "without_asking": "Cut an idle session you have walked away from, and say when a cut would pay.",
                "still_asks": "Nothing is cut while you are working: auto_compact stays on warn.",
                "example": "You leave a long session for lunch; gt saves its findings and a handoff before the cache lapses.",
                "trade_off": "Smaller saving than max, and an idle session you meant to resume later is cut for you."},
        "max": {"summary": "Everything min does, plus the cheapest token profile, farm settings, auto_compact at 250000 tokens and auto_clear in shadow.",
                "who": "Long working days where you want the most saving and accept gt cutting a session at 250,000 tokens.",
                "without_asking": "Cut a session at 250,000 tokens (a clear with a handoff, which the fresh session reads by itself), hand routine work to your own engines, and log what an automatic clear would have done.",
                "still_asks": "auto_clear is never turned on by a plan; it only logs until it has proved itself.",
                "example": "At 250,000 tokens gt writes the handoff, clears, and the fresh session starts by reading it, with nothing for you to press.",
                "trade_off": "Terse answers (token_profile minimum) and a cut you did not pick the moment of. Say `hold` at the start of a session to stop all automatic cuts for that session."},
        "custom": {"summary": "Your own mix. Shown when you change a setting the plan set; a plan writes nothing."},
    },
    "recommended": "min",
    "change_later": "Run /gt-usage:usage-plan <off|min|max> in Claude (or gt_settings.py set usage_plan <value>).",
}
SETTINGS["cut_handoff"]["plain"] = {
    "intro": ("When gt cuts a session (a compact or a clear) it can first save what the new session will need. "
              "This says how much."),
    "options": {
        "none": {"summary": "A plain cut; nothing is saved first."},
        "handoff": {"summary": "A handoff file: goal, decisions, state of the work, files touched, open items."},
        "facts": {"summary": "The handoff plus a Key facts section with the exact values later steps need (the default).",
                  "trade_off": "A few more tokens written at each cut; in our tests the handoffs held every planted value."},
    },
    "recommended": "facts",
    "change_later": "gt_settings.py set cut_handoff <none|handoff|facts>.",
}
SETTINGS["cut_kind"]["plain"] = {
    "intro": "What a cut is: a compact (the same session, summarised) or a clear (a fresh session that starts from the handoff).",
    "options": {
        "compact": {"summary": "Summarise the session in place (the default)."},
        "clear": {"summary": "Start a fresh session that reads the handoff first. Needs cut_handoff handoff or facts.",
                  "trade_off": "The saving is larger because the old context is gone; the first prompt after a clear re-reads the handoff with nothing cached."},
        "continue": {"summary": "Clear as above, then send the handoff line so work carries on by itself, whatever cut_resume says. Needs cut_handoff handoff or facts.",
                     "trade_off": "Nobody has to press Enter after the clear, so the fresh session starts work without anyone checking the handoff first."},
    },
    "change_later": "gt_settings.py set cut_kind <compact|clear|continue>.",
}
SETTINGS["cut_resume"]["plain"] = {
    "intro": "What happens after gt clears a session: wait for you, or carry on by itself.",
    "options": {
        "offer": {"summary": "Put the handoff line in the prompt box and wait for Enter (the default)."},
        "send": {"summary": "Send it, so the work carries on with nobody at the keyboard.",
                 "trade_off": "Work continues and uses allowance while you are away."},
    },
    "change_later": "gt_settings.py set cut_resume <offer|send>.",
}
SETTINGS["auto_compact"]["plain"] = {
    "intro": ("Every prompt makes the model read the whole session again, so a session that keeps growing costs more "
              "each turn. This says what gt does when the session is large."),
    "options": {
        "warn": {"summary": "Say once when the session passes 150,000 tokens; never cut by itself (the default)."},
        "off": {"summary": "Neither say nor cut."},
        "auto": {"summary": "Cut by itself at 150,000 tokens (held to 75% of a small window)."},
        "250000": {"summary": "Cut by itself at a token count you choose, 100,000 to 400,000 (150k and 150000 mean the same); a whole percent 30 to 90 cuts at that share of the window.",
                   "trade_off": "A cut you did not pick the moment of; say `hold` for a session to stop it."},
    },
    "change_later": "gt_settings.py set auto_compact <warn|off|auto|150k|60>.",
}
SETTINGS["console_clear_hint"]["plain"] = {
    "intro": "A short reminder in the Console's hint bar that clearing the session now would save tokens.",
    "options": {
        "off": {"summary": "Never show it."},
        "10": {"summary": "Show it after 10 of your messages since the last clear (the default). Any whole number 2 to 100 works."},
    },
    "change_later": "gt_settings.py set console_clear_hint <off|2-100>.",
}
SETTINGS["context_nudge"]["plain"] = {
    "intro": "A one-line reminder that this session has grown, so you can close it or cut it at a natural break.",
    "options": {
        "off": {"summary": "Never."},
        "40": {"summary": "Say once at 40% of the window, then every 15 points above it (the default). Any whole number 20 to 90 works; the usage plans use 30."},
    },
    "change_later": "gt_settings.py set context_nudge <off|20-90>.",
}


_module_settings()


def _gate_settings():
    """Register `gate.<name>` for every presence gate (0.21.0). Each is an on/off switch whose
    state lives in the unlock policy (gt_unlock.py gate ...), not in vault-config.json, so what
    `show` says is what the authority enforces."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import gt_unlock_policy as gp
    except Exception:                            # noqa: BLE001 - no registry, no gate switches
        return
    for name in sorted(gp.GATES):
        g = gp.GATES[name]
        if g.get("param_required"):
            continue
        always = bool(g.get("always_on"))
        SETTINGS["gate.%s" % name] = {
            "default": "on" if always else "off", "values": ["on"] if always else ["off", "on"],
            "gate": name,
            "summary": "Presence gate (%s): %s." % (g["feasibility"], g["summary"]),
            "detail": _gate_detail(name, g)}


def _gate_detail(name, g):
    if g.get("always_on"):
        return ("on   %s  (always)\n"
                "Where it is enforced: %s.\n"
                "This gate has no off position: the scope is a fresh confirmation whenever gt\n"
                "unlock is on, and with unlock off the broker uses Claude Code's own permission\n"
                "prompt and records that weaker factor. `gt_settings.py io show` lists the rest."
                % (g["summary"], g["enforcement"]))
    param = ""
    if g["param"]:
        param = ("\nPer %s: `gate.%s:<%s>` gates only that one (gt_settings.py set "
                 "gate.%s:<%s> on)." % (g["param"], name, g["param"], name, g["param"]))
    return ("off  nothing is wired  (default)\n"
            "on   %s\n"
            "Where it is enforced: %s.%s\n"
            "Turning it on raises the scope to a fresh confirmation in the unlock policy and, for\n"
            "the git gates, installs a hook in the repo you are in (or --repo via gt_unlock.py\n"
            "gate on). Off removes exactly that. With gt unlock off the gate is wired but asks\n"
            "nothing yet. `gt_unlock.py gate check` names any gate whose wiring is missing."
            % (g["summary"], g["enforcement"], param))


def _gate_instance(name):
    """`gate.<gate>:<param>` -> a synthesized spec, else None. Parameterised gates are not
    enumerable, so they are not in SETTINGS; any valid instance is a setting."""
    if not name.startswith("gate."):
        return None
    try:
        import gt_unlock_policy as gp
        gname, param = gp.parse_gate(name[len("gate."):])
    except Exception:                            # noqa: BLE001
        return None
    if not param:
        return None
    g = gp.GATES[gname]
    return {"default": "off", "values": ["off", "on"], "gate": gname, "param": param,
            "summary": "Presence gate (%s) for %s %s: %s." % (g["feasibility"], g["param"], param,
                                                              g["summary"]),
            "detail": _gate_detail(gname, g)}


def _gate_state(spec, name):
    """on / off for a gate setting, read from the user's unlock policy file."""
    try:
        import gt_unlock_policy as _gp
        if _gp.GATES[spec["gate"]].get("always_on"):
            return "on"                          # the I/O broker gates cannot be switched off
    except Exception:                            # noqa: BLE001
        pass
    try:
        import gt_unlock_client
        import gt_unlock_policy as gp
        pol, _prob = None, None
        with open(os.path.join(gt_unlock_client.home(), "policy.json"), encoding="utf-8") as fh:
            pol = json.load(fh)
        label = gp.gate_label(spec["gate"], spec.get("param"))
        return "on" if any(gp.gate_label(e.get("gate"), e.get("param")) == label
                           for e in gp.gates_of(pol)) else "off"
    except Exception:                            # noqa: BLE001
        return "off"


_gate_settings()


def _load():
    try:
        with open(CONFIG) as fh:
            return json.load(fh)
    except Exception:
        return {}


def _save(d):
    with open(CONFIG, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(d, fh, indent=2)
        fh.write("\n")
    if os.name != "nt":
        # 600, whatever the umask: the farm broker refuses a config file anyone but its owner can write (Ubuntu's
        # umask 0002 made this file 0664, and the product's own safety check then refused it)
        try:
            os.chmod(CONFIG, 0o600)
        except OSError:
            pass


# Settings that switch a GUARD off (0.20.1). With gt unlock on, changing one needs the scope
# gt:settings:security -- a fresh confirmation the unlock authority raises -- so a session
# cannot loosen its own guards with one command. With unlock off nothing changes.
SECURITY_KEYS = ("protected_paths", "test_gate", "foreign_checkout_guard", "component_updates",
                 # six never-run shell commands (0.23.0): off from a session must ask
                 "command_blocklist",
                 # the plan's scope contract at commit (0.21.4): off from a session must ask
                 "scope_gate",
                 # scan before clone or install (0.22.0, tool vetting A3): off from a session must ask
                 "install_guard",
                 # the intake scan's OSV lookup sends package names off the machine (0.23.0, D6): on needs a person
                 "intake_cve_lookup",
                 # judge steps (0.23.0, D10 FJ): a paid or hosted model, and how much a run may spend on it; widening
                 # needs a person (WIDER_UP), lowering does not
                 "judge_paid", "workflow_hosted_ok", "judge_run_cap_usd",
                 # Quick Ask's per-call hosted cap (0.23.0, plan 10.2): raising it needs a person, lowering does not
                 "console_quick_ask_cap_usd",
                 # seal and lock more of the install (0.23.0, D1 P6): changing it from a session must ask
                 "paranoid.seal_all",
                 # skill / plugin / MCP config writes (0.22.0, tool vetting A4)
                 "addon_writes",
                 # a session in the home folder is refused (0.23.0, owner 2026-11-21): on needs a person
                 "allow_home_session",
                 # the gt_ui page may queue requests for Claude (0.23.0): on from a session must ask
                 "ui_claude_requests",
                 # the gt_ui console may run a Claude session (0.23.0): ask from a session must ask
                 "ui_session_mode",
                 # a paired phone keeps console access with no time limit (0.23.0, Mac only): on must ask
                 "ui_phone_forever",
                 # the phone relay's kill switch (0.23.0, home Mac only): locked, on only at a terminal
                 "phone_terminal_sessions",
                 "phone_terminal_attach",
                 "phone_live",
                 "phone_relay",
                 "phone_protected",
                 # a paired phone may start a console session (0.23.0, design 21): locked, on only at a terminal
                 "ui_phone_start",
                 # network bridge remotes and the phone relay (0.23.0, D2): fail closed, on only with a fresh touch
                 "mc_remote",
                 # what the farm asks a media engine for (0.23.0): size and resolution drive the spend, like the
                 # media daily cap
                 "farm_media_image_size", "farm_media_video_resolution",
                 "commit_checks", "addon_fixes", "unlock", "sandbox_mode", "sandbox_vault_reads",
                 "symlink_writes_outside_vault",
                 # loosening what Claude may run without asking must not be one agent command away
                 "lockdown",
                 # the fingerprint guards (0.20.4, independent review): off from a session must ask
                 "push_fingerprint", "push_fingerprint_seal_token", "push_fingerprint_repos",
                 "commit_fingerprint",
                 # how an accept is reviewed is a guard setting too (0.21.0)
                 "accept_review",
                 # what the disk-read broker opens without asking (0.21.0)
                 "io_read_allow", "io_read_max_bytes", "io_tools",
                 # what the network-fetch broker opens without asking (0.21.0, item #20 stage 2)
                 "io_fetch_allow", "io_fetch_max_bytes",
                 # how strictly the farm checks before a hosted send (0.23.0): loosening needs a fresh confirmation
                 "hosted_gate",
                 # what the disk-write broker may write (0.21.0, item #20 stage 3); the CI lift is
                 # the owner's alone, and io_write_presence has no `off` to guard
                 "io_write_ci", "io_write_max_bytes", "io_write_presence",
                 # a command the calibration pass runs on this machine (0.21.0)
                 "model_calibration_runner",
                 # where a release is fetched from on the owner's yes (0.22.0, phase 81)
                 "gt_release_source",
                 # one agent for reads AND writes removes the split that stops text in a read
                 # result steering a write (0.21.0; registered by the lotr module)
                 "agent_split",
                 # the paranoid group (0.21.0): installed-code integrity. Anything under it is
                 # gated, including keys a later item adds (is_security_key)
                 "paranoid", "paranoid.os_lock", "paranoid.code_write_gate",
                 "paranoid.bash_guard", "paranoid.signed_manifest", "paranoid.plugin_dirs",
                 "paranoid.require_unlock",
                 # the broker's daily hosted spend caps (0.23.0, P2 #6): lifting them (or 0 = no cap) must ask
                 "broker_daily_cap_usd", "broker_media_daily_cap_usd",
                 # the model calls one Dart job may make: raising either needs a person at a terminal (TERMINAL_ONLY)
                 "dart.job_calls", "dart.agent_job_calls",
                 # farm jobs running models on the owner's Claude plan (0.23.0): turning it on needs a person at a
                 # terminal, turning it off does not
                 "claude_plan_route",
                 # the same for jobs on the owner's ChatGPT plan (0.23.0): turning it on needs a terminal
                 "chatgpt_plan_route",
                 # the farm service's safety limits (0.23.0): locked, see TERMINAL_ONLY
                 "farm_require_cap", "farm_lock_secret_hits", "farm_lock_spend_multiple", "farm_lock_sends_minute",
                "farm_lock_sends_day", "farm_lock_unknown_engines", "farm_on_needs_check", "farm_keys_via_lotr", "farm_period_days", "engine_concurrency_default", "provider_concurrency_default", "engine_concurrency_map", "claude_weekly_cap_pct", "claude_usage_refresh_minutes")


def is_security_key(name):
    """A key whose change needs the settings step-up when unlock is on. The paranoid group is
    matched by prefix, so `paranoid.action_tokens.*` (item #32) is covered without a list edit."""
    if name in SECURITY_KEYS:
        return True
    try:
        import gt_paranoid
        return gt_paranoid.is_paranoid_key(name)
    except Exception:                            # noqa: BLE001
        return name == "paranoid" or name.startswith("paranoid.")


def _sandbox_switch(name, value, d):
    """sandbox_mode / sandbox_vault_reads (0.20.1): write or remove the Claude Code settings
    BEFORE the value is recorded, so vault-config.json never says "on" for settings that were
    refused. -> None to proceed, else an exit code (the refusal is printed)."""
    try:
        import gt_sandbox
    except ImportError:
        print("refused: gt_sandbox.py is not beside gt_settings.py; reinstall gt")
        return 1
    mode = value if name == "sandbox_mode" else (d.get("sandbox_mode") or "off")
    reads = value if name == "sandbox_vault_reads" else (d.get("sandbox_vault_reads") or "deny")
    try:
        if mode == "on":
            rep = gt_sandbox.apply(vault=d.get("vault_path"), reads=reads)
        elif name == "sandbox_mode":
            rep = gt_sandbox.remove()
        else:
            return None                          # reads changed while off: nothing to write
    except gt_sandbox.SandboxError as e:
        print("refused: %s" % e)
        return 1
    except OSError as e:
        print("refused: could not write the Claude Code settings (%s). Inside Claude Code's "
              "sandbox ~/.claude is write-protected by design: run this in a terminal." % e)
        return 1
    for c in rep.get("changes") or []:
        print("  " + c)
    for n in rep.get("notes") or []:
        print("  note: " + n)
    if rep.get("restart"):
        print("  Restart Claude Code for this to take effect.")
    return None


def _linux_package_hint(packages, os_release="/etc/os-release", which=None):
    """The install command for `packages` on THIS Linux, from /etc/os-release (ID, ID_LIKE),
    else from which package manager is on PATH. Usability run 2026-10-04: the hint said
    apt-get on a dnf machine."""
    import shutil
    which = which or shutil.which
    ids = []
    try:
        with open(os_release, "r", encoding="utf-8") as fh:
            for line in fh:
                k, _, v = line.strip().partition("=")
                if k in ("ID", "ID_LIKE"):
                    ids += v.strip().strip('"').lower().split()
    except OSError:
        pass
    managers = (("apt", ("debian", "ubuntu"), "sudo apt-get install %s"),
                ("dnf", ("fedora", "rhel", "centos"), "sudo dnf install %s"),
                ("pacman", ("arch",), "sudo pacman -S %s"),
                ("zypper", ("suse", "opensuse", "sles"), "sudo zypper install %s"))
    pk = " ".join(packages)
    for _name, family, cmd in managers:
        if any(i in family or any(i.startswith(f) for f in family) for i in ids):
            return cmd % pk
    for name, _family, cmd in managers:
        if which("apt-get" if name == "apt" else name):
            return cmd % pk
    return "install %s with your package manager" % pk


def _sandbox_prereqs_missing(name, value):
    """-> the refusal text when turning sandbox mode on (or changing its reads while it is
    on) cannot work on this Linux / WSL2 because bubblewrap or socat is missing, else None.
    Checked before any unlock confirmation is asked for."""
    d = _load()
    mode = value if name == "sandbox_mode" else (d.get("sandbox_mode") or "off")
    if mode != "on":
        return None
    try:
        import gt_sandbox
        pm = gt_sandbox.platform_mode()
        if pm not in ("linux", "wsl2"):
            return None
        missing = gt_sandbox.linux_deps_missing()
    except Exception:                            # noqa: BLE001 - _sandbox_switch reports it
        return None
    if not missing:
        return None
    pkgs = ["bubblewrap" if m == "bwrap" else m for m in missing]
    return ("refused: sandbox mode on %s needs %s, which %s not installed; Claude Code would "
            "refuse to start without it. Install it with:\n  %s\nthen run this again. Nothing "
            "was changed and no code was asked for."
            % ("WSL2" if pm == "wsl2" else "Linux", " and ".join(missing),
               "is" if len(missing) == 1 else "are", _linux_package_hint(pkgs)))


# Values that only tighten a guard: setting one needs no person (0.22.0, validation F1).
TIGHTENING = ("on", "ask", "strict", "paranoid", "enforce", "block", "deny", "full", "auto")
# Security keys whose non-off value WIDENS what can happen ("on"/"ask" lets more through), so only "off" tightens.
# ui_session_mode (0.23.0): "ask" lets the console page run a session.
WIDENING_ON_VALUE = ("ui_window_survives_lock", "phone_live", "phone_terminal_sessions", "phone_terminal_attach", "phone_setup", "ui_session_mode", "ui_phone_forever", "phone_relay", "phone_protected", "ui_phone_start",
                     "intake_cve_lookup", "mc_remote", "allow_home_session", "claude_plan_route", "chatgpt_plan_route")
# Security keys whose values are ordered narrowest first (a number: the larger is wider). A value is a tightening only
# when it is no wider than the value in effect now; an unreadable current value counts as the narrowest (0.23.0, FJ).
# This is the presence gate only: with gt unlock on, _unlock_gate asks the authority for every change to these keys.
WIDER_UP = {"ui_session_idle_minutes": None, "ui_server_idle_minutes": None, "ui_unlock_minutes": None, "ui_session_remote": ("per-session", "all"), "ui_session_mode_start": ("ask", "claude"), "ui_window_survives_lock": ("off", "on"), "judge_paid": ("off", "ask", "on"), "workflow_hosted_ok": ("off", "on"), "judge_run_cap_usd": None, "console_quick_ask_cap_usd": None, "dart.job_calls": None, "dart.agent_job_calls": None}


# security_mode (security review H2) is a security key ordered narrowest first: "gt" to "match-claude" widens what a
# session may do, so it needs a person at a terminal; "match-claude" to "gt" only tightens and passes the presence gate.
WIDER_UP["security_mode"] = ("gt", "match-claude")
if "security_mode" not in SECURITY_KEYS:
    SECURITY_KEYS = type(SECURITY_KEYS)(list(SECURITY_KEYS) + ["security_mode"])

# console_test_runs is a security key ordered narrowest first: "ask" to "claude" widens what a console session may run
# unasked, so it needs a person at a terminal; "claude" to "ask" only tightens and passes the presence gate.
WIDER_UP["console_test_runs"] = ("ask", "claude")
if "console_test_runs" not in SECURITY_KEYS:
    SECURITY_KEYS = type(SECURITY_KEYS)(list(SECURITY_KEYS) + ["console_test_runs"])

# agent_spawn (0.23.0, job E1; owner decision D3, 2026-12-25) is a security key ordered narrowest first: leaving
# "sessions" for "observe" or "agents" is a loosening and needs a person at a terminal; a move back toward "sessions"
# only tightens and passes the presence gate.
WIDER_UP["agent_spawn"] = ("sessions", "observe", "agents")
if "agent_spawn" not in SECURITY_KEYS:
    SECURITY_KEYS = type(SECURITY_KEYS)(list(SECURITY_KEYS) + ["agent_spawn"])


def _no_wider(name, value):
    """True when `value` for a WIDER_UP key lets no more through than the value in effect now."""
    order = WIDER_UP[name]
    try:
        cur = get(name)
    except Exception:                            # noqa: BLE001 -- unknown means the narrowest
        cur = None
    if order is None:
        def num(x):
            return float("inf") if str(x).strip().lower() == "never" else float(x)      # "never" is the widest
        try:
            new = num(value)
            now = num(cur) if cur is not None else 0.0
        except (TypeError, ValueError):
            return False
        return new <= now                        # NaN is never <=, so it is never a lowering
    if value not in order:
        return False
    return order.index(value) <= (order.index(cur) if cur in order else 0)


# Locked settings (0.23.0, owner 2026-11-12): changed only by a person at a real terminal, whatever the gt unlock
# state; a Claude session's shell (no terminal on stdin) and the gt_ui page (never in its CHANGE_SETTINGS) cannot.
# They are SECURITY_KEYS too, so the unlock / presence gates still apply on top.
TERMINAL_ONLY = ("ui_window_survives_lock", "phone_live", "phone_terminal_sessions", "phone_terminal_attach", "ui_session_remote", "ui_session_mode_start", "phone_setup", "model_provider", "model_proxy_url", "main_model", "phone_relay", "mc_remote", "phone_protected", "ui_phone_start", "dart.job_calls", "dart.agent_job_calls", "farm_require_cap", "farm_lock_secret_hits", "farm_lock_spend_multiple", "farm_lock_sends_minute", "farm_lock_sends_day", "farm_lock_unknown_engines", "farm_on_needs_check", "farm_keys_via_lotr", "farm_period_days", "engine_concurrency_default", "provider_concurrency_default", "engine_concurrency_map", "claude_weekly_cap_pct", "claude_usage_refresh_minutes", "claude_plan_route", "chatgpt_plan_route")
TERMINAL_ONLY += ("ui_session_spend_limit",)     # 0.23.0, owner 2026-12-25: a session or the page cannot lift its own limit
# TERMINAL_ONLY numbers (WIDER_UP) where any value no higher than the one in effect may be set from anywhere, with no
# terminal and no unlock confirmation: it can only stop a job sooner.
LOWER_FROM_ANYWHERE = ("dart.job_calls", "dart.agent_job_calls")
# Values of a TERMINAL_ONLY key that only lower it, so they may be set from anywhere (the kill switch).
PHONE_PARTS = ("phone_relay", "phone_terminal_sessions", "phone_terminal_attach", "phone_live", "phone_protected", "ui_phone_forever", "ui_phone_start")
TERMINAL_ONLY_LOWERING = {"claude_plan_route": ("off",), "chatgpt_plan_route": ("off",), "phone_live": ("off",), "phone_terminal_sessions": ("off",), "phone_terminal_attach": ("off",), "ui_session_remote": ("per-session",), "ui_session_mode_start": ("ask",), "ui_window_survives_lock": ("off",), "phone_setup": ("off",), "phone_relay": ("off",), "mc_remote": ("off",), "phone_protected": ("off",), "ui_phone_start": ("off",)}


def _lowers(name, value):
    """True when `value` for a LOWER_FROM_ANYWHERE key is no higher than the value in effect."""
    return name in LOWER_FROM_ANYWHERE and value is not None and _no_wider(name, value)


def _terminal_only_refusal(name, value=None):
    """-> None when `name` (to `value`) may be changed from here, else the refusal text. Throwaway homes (tests)
    are exempt, as for the other gates (_is_real_config)."""
    if name not in TERMINAL_ONLY or not _is_real_config():
        return None
    if (value is not None and value in TERMINAL_ONLY_LOWERING.get(name, ())) or _lowers(name, value):
        return None
    try:
        import gt_tty
        if gt_tty.has_terminal(sys.stdin):
            return None
    except Exception:                            # noqa: BLE001 -- unknown means refuse
        pass
    return ("refused: %s is a locked setting: it changes only at a terminal, never from a Claude session or "
            "the gt_ui page. Nothing was changed. Run it yourself in a terminal:\n  python3 %s set %s <value>"
            % (name, os.path.abspath(__file__), name))


# Risk acknowledgment (owner, 2026-11-19): turning ON a setting that leaves a paired phone able to reach this Mac without
# a person present needs a person at a terminal to read the risk and type a phrase (gt_risk_ack.py). That file is kept
# separate so a build can leave it out: then these settings cannot be turned on at all (fail closed). Throwaway homes
# (tests) are exempt, like the other gates.
RISK_NAMES = ("ui_phone_forever", "phone_protected", "ui_phone_start", "ui_session_mode_start")


def _risk_ack_gate(name, value):
    """-> None when `name` may be set to `value`, else the refusal text."""
    if name not in RISK_NAMES or value not in ("on", "claude") or not _is_real_config():
        return None
    try:
        import gt_risk_ack
        import gt_tty
    except ImportError:
        return ("refused: this build does not include the standing phone capability, so %s cannot be turned on. "
                "Nothing was changed." % name)
    return gt_risk_ack.gate(name, value, os.path.abspath(__file__), gt_tty.has_terminal)


def _is_real_config():
    """True when CONFIG is the invoking account's own ~/.claude/vault-config.json, the one the guards
    read. A shell that points HOME at a scratch folder edits a file no guard reads, so nothing is asked
    there (and the tests, which run in throwaway homes, need no terminal)."""
    try:
        import pwd
        real_home = pwd.getpwuid(os.getuid()).pw_dir
    except Exception:                            # noqa: BLE001 -- Windows has no pwd
        real_home = os.path.join(os.environ.get("SystemDrive", "C:") + os.sep, "Users", os.environ.get("USERNAME", ""))
    mine = os.path.realpath(os.path.join(real_home, ".claude", "vault-config.json"))
    return os.path.realpath(CONFIG) == mine


def _presence_gate(name, value):
    """-> None when the change may go ahead, else the refusal text. With gt unlock OFF, loosening a guard
    needs a person at a terminal (a typed confirmation); before this a plain shell could set
    protected_paths, test_gate or lockdown off with no terminal at all (validation F1). With unlock ON
    _unlock_gate has already asked the authority."""
    # a WIDENING_ON_VALUE key widens with `on`/`ask` and tightens only with `off` (ui_session_mode)
    if name in WIDER_UP:
        tightening = _no_wider(name, value)
    elif name in WIDENING_ON_VALUE:
        tightening = str(value).lower() == "off"
    else:
        tightening = str(value).lower() in TIGHTENING
    if name == "unlock" or tightening or not _is_real_config():
        return None
    try:
        import gt_unlock_policy
        if gt_unlock_policy.enabled_fast():
            return None
        import gt_integrity
        ok, _how, msg = gt_integrity.require_presence("change the gt setting %s to %s" % (name, value),
                                                      cfg=_load(), force=True)
    except Exception as e:                       # noqa: BLE001 -- unknown means refuse
        return "could not ask for a person at a terminal (%s)" % type(e).__name__
    return None if ok else msg


def _unlock_gate(name):
    """-> None when the change may proceed, else the refusal text. Fails closed when unlock is
    on and the authority cannot be asked."""
    try:
        import gt_unlock_policy
        if not gt_unlock_policy.enabled_fast():
            return None
        import gt_unlock_client
        import gt_tty
        ans = gt_unlock_client.tty_answer if gt_tty.has_terminal(sys.stdin) else None
        v = gt_unlock_client.check("gt:settings:security", request=True,
                                   reason="change the gt setting %s" % name, answer=ans)
    except Exception as e:                       # noqa: BLE001
        return "gt unlock is on and the authority could not be asked (%s)" % type(e).__name__
    return None if v.get("allowed") else "%s (%s)" % (v.get("message"), v.get("code"))


def _phone_protected_effective(d=None):
    """phone_protected as the phone relay reads it (owner ruling 2026-12-24): a stored value counts only when it is
    exactly "on"; with no stored value it follows security_mode, on when that is absent or exactly "match-claude",
    off under GT security. A config that cannot be read is off (fail closed)."""
    if d is None:
        d = _load()
    if not isinstance(d, dict):
        return "off"
    if not d:
        # an empty result may be a file that is missing or unreadable: the relay denies then, so say the same
        try:
            with open(CONFIG, encoding="utf-8") as fh:
                if not isinstance(json.load(fh), dict):
                    return "off"
        except (OSError, ValueError):
            return "off"
    if "phone_protected" in d:
        return "on" if d["phone_protected"] == "on" else "off"
    return "on" if ("security_mode" not in d or d["security_mode"] == "match-claude") else "off"


def get(name):
    """Value with the registered default applied. For use by hooks and scripts."""
    spec = SETTINGS.get(name) or _gate_instance(name)
    if name == "paranoid" or name.startswith("paranoid."):
        # the EFFECTIVE value: a part that is not set follows its parent, then the master
        try:
            import gt_paranoid
            return "on" if gt_paranoid.effective(name, _load()) else "off"
        except Exception:                        # noqa: BLE001
            return spec["default"] if spec and spec["default"] in ("on", "off") else "off"
    if not spec:
        return None
    if spec.get("gate"):
        return _gate_state(spec, name)
    if name == "model_profile":
        return _model_profile() or spec["default"]
    if name == "testing_profile":
        try:
            import gt_testing_profile
            return "on" if gt_testing_profile.is_on() else "off"
        except Exception:                        # noqa: BLE001
            return spec["default"]
    if name == "unlock":
        try:
            import gt_unlock_policy
            return "on" if gt_unlock_policy.enabled_fast() else "off"
        except Exception:                        # noqa: BLE001
            return spec["default"]
    if name == "phone_protected":
        return _phone_protected_effective()      # follows security_mode when not stored (2026-12-24)
    v = _load().get(name)
    if v is None and name in ("model_calibration_runner", "ui_session_model"):
        return spec["default"]       # unset ships the recommended value; an explicit "" is kept
    if v is None:
        v = ""
    elif not isinstance(v, str):
        # Including JSON true/false. A `["yes", "no"]` branch mapping those to strings
        # lived here until 0.16.5; no setting has ever declared those values, gt's or a
        # module's, so it never ran. A hand-written `true` is a typed value where a
        # named one belongs, and falls back to the default like any other non-string.
        sys.stderr.write("gt_settings: %s=%s in %s is not a string; using the default %r\n"
                         % (name, json.dumps(v), CONFIG, spec["default"]))
        v = spec["default"] if name == "ui_session_model" else ""
    v = v.strip() if name in CASE_KEPT else v.strip().lower()
    v = LEGACY_VALUES.get(name, {}).get(v, v)
    if spec["values"] is None:
        return v if _freeform_ok(name, v) else spec["default"]
    return v if v in spec["values"] else spec["default"]


# settings whose value is case-sensitive (a path, a command line: `--allowedTools` is not
# `--allowedtools`); get() and set_value() leave these as typed
CASE_KEPT = ("model_proxy_url", "main_model", "farm_lotr_route", "io_read_allow", "model_calibration_runner", "transcribe_model", "ui_session_model")


def _persona_names(value):
    return [x.strip() for x in value.split(",") if x.strip()]


def _persona_unknown(value):
    """-> the names in a persona value that no installed pack provides ([] when all are known)."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import gt_persona
    except ImportError:                          # a copy without the script cannot judge a name
        return []
    valid = gt_persona.valid_names()
    return [n for n in _persona_names(value) if n not in valid]


def _whole(value, lo, hi):
    """True for a plain ASCII whole number in lo..hi (str.isdigit() also accepts '²')."""
    return bool(value) and value.isascii() and value.isdigit() and lo <= int(value) <= hi


def _freeform_ok(name, value):
    """Validate a setting whose values are not a closed list.

    Only `parallel_max` is free-form, and it is free-form for a reason: a worker
    ceiling is a number, and enumerating 1..64 in `values` would be a list nobody
    reads pretending to be a type. Anything unparseable falls back to the registered
    default rather than being written through, so a typo cannot silently uncap or
    serialise every run.
    """
    if name == "main_model":                    # 0.23.0: empty, or one model name; never a Claude model
        low = value.lower()
        return not value or (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,79}", value) is not None
                             and "claude" not in low and "anthropic" not in low)
    if name == "dart.pick_mode":
        modes = {"balanced", "cheapest", "best", "spread", "fastest"}
        classes = set()
        bare = 0
        for item in value.split(","):
            item = item.strip()
            if not item:
                return False
            if item in modes:
                bare += 1
                if bare > 1:
                    return False
                continue
            match = re.fullmatch(r"([A-Za-z0-9._-]+)=([a-z]+)", item)
            if not match or match.group(2) not in modes or match.group(1) in classes:
                return False
            classes.add(match.group(1))
        return True
    if name in LOWER_FROM_ANYWHERE:             # a Dart job's call limit; gt_farm_tickets reads it the same way
        return len(value) <= 4 and _whole(value, 1, 1000)
    if name in FARM_LOCK_NUMBERS:               # 0.23.0: 0 turns the trigger off
        return len(value) <= 7 and _whole(value, 0, 1000000)
    if name == "farm_period_days":
        return len(value) <= 2 and _whole(value, 1, 30)
    if name == "ui_session_spend_limit":        # 0.23.0: auto, none, ask, or dollars above zero up to 10000
        if value in ("auto", "none", "ask"):
            return True
        if not value.isascii() or re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,2})?", value) is None:
            return False
        return 0 < float(value) <= 10000
    if name == "engine_concurrency_default":
        return len(value) <= 2 and _whole(value, 1, 32)
    if name == "provider_concurrency_default":
        return len(value) <= 2 and _whole(value, 1, 64)
    if name == "claude_weekly_cap_pct":
        return len(value) <= 3 and _whole(value, 1, 100)
    if name == "claude_usage_refresh_minutes":
        return len(value) <= 4 and _whole(value, 1, 1440)
    if name == "engine_concurrency_map":
        if value == "":
            return True
        if len(value) > 600:
            return False
        seen = set()
        for item in value.split(","):
            match = re.fullmatch(r"([A-Za-z0-9._-]+)=([0-9]{1,2})", item)
            if not match or match.group(1) in seen or not _whole(match.group(2), 1, 32):
                return False
            seen.add(match.group(1))
        return True
    if name == "farm_lotr_route":
        if not value:
            return True
        seen = set()
        for item in value.split(","):
            match = re.fullmatch(
                r"([A-Za-z0-9._@:-]{1,80})=([a-z0-9][a-z0-9._-]*@[a-z0-9][a-z0-9._-]*)",
                item.strip())
            if not match or match.group(1) in seen:
                return False
            seen.add(match.group(1))
        return True
    if name == "decision_signals":
        # A phrase list, not a closed set (0.18.1); see its `detail`. One line, non-empty.
        return bool(value.strip()) and "\n" not in value
    if name == "push_fingerprint_repos":        # 0.20.3: absolute paths, comma-separated
        parts = [x.strip() for x in value.split(",") if x.strip()]
        return all(os.path.isabs(os.path.expanduser(x)) for x in parts) and "\n" not in value
    if name == "io_read_allow":                 # 0.21.0: existing absolute folders, comma-separated
        parts = [x.strip() for x in value.split(",") if x.strip()]
        return "\n" not in value and all(
            os.path.isabs(os.path.expanduser(x)) and os.path.isdir(os.path.expanduser(x))
            for x in parts)
    if name == "model_calibration_runner":      # 0.21.0: one plain command line, {model} in it
        v = value.strip()
        if not v:
            return True
        if "\n" in v or "{model}" not in v or any(c in v for c in (";", "|", "&", ">", "<", "`", "$(")):
            return False
        try:
            import shlex
            return bool(shlex.split(v))
        except ValueError:
            return False
    if name == "console_clear_hint":            # 0.23.0: off or 2..100
        return value == "off" or _whole(value, 2, 100)
    if name in METER_SETTING_KEYS:              # 0.23.0: independent meter colour percentages
        return _whole(value, 1, 100)
    if name in USAGE_ALERT_KEYS:
        return _whole(value, 0, 100)
    if name in CONSOLE_HINT_THRESHOLDS:         # 0.23.0: the hint bar's figures, each a whole number in its range
        return _whole(value, *SETTINGS[name]["range"])
    if name == "context_nudge":                 # 0.21.4: off or 20..90
        return value == "off" or (value.isdigit() and 20 <= int(value) <= 90)
    if name == "spill_threshold_lines":         # 0.21.4: off, or 20..100000
        return value == "off" or _whole(value, 20, 100000)
    if name == "transcribe_model":              # 0.22.0 (phase 87): none, or one absolute path / ~/...; existence is checked at use
        if value == "none":
            return True
        return (bool(value.strip()) and "\n" not in value and len(value) <= 500
                and os.path.isabs(os.path.expanduser(value))
                and (value[:1] in ("/", "~")                 # native Windows: a drive path, C:\... or C:/...
                     or (os.name == "nt" and re.match(r"[A-Za-z]:[\\/]", value) is not None)))
    if name == "gt_release_source":             # 0.22.0: none, or a git URL / path with no credential in it
        try:
            import gt_release_watch
            return value == "none" or gt_release_watch.valid_source(value)
        except ImportError:
            return False
    if name == "paste_intake_chars":            # 0.21.4: 2000..5000000
        return _whole(value, 2000, 5000000)
    if name == "addon_trusted_sources":         # 0.22.0: marketplace names, comma-separated, or empty
        return all(re.fullmatch(r"[A-Za-z0-9._-]+", x.strip()) for x in value.split(",") if x.strip())
    if name == "global_memory_budget":          # 0.22.0: off, or 2000..200000 tokens
        return value == "off" or _whole(value, 2000, 200000)
    if name == "break_even_tokens":             # 0.21.4: auto, or 4000..200000
        return value == "auto" or _whole(value, 4000, 200000)
    if name == "closeout_limit":                # 0.21.0: 1..100 or all
        return value == "all" or (value.isdigit() and 1 <= int(value) <= 100)
    if name == "gateway_failure_threshold":     # 0.22.0
        return value.isdigit() and 1 <= int(value) <= 1000
    if name == "gateway_cooldown_seconds":      # 0.22.0
        return value.isdigit() and 5 <= int(value) <= 3600
    if name == "gateway_call_timeout_seconds":  # 0.22.0
        return value.isdigit() and 10 <= int(value) <= 3600
    if name == "closeout_later_days":           # 0.21.0: 1..365
        return value.isdigit() and 1 <= int(value) <= 365
    if name == "broker_media_daily_cap_usd":    # 0.23.0: dollars, zero (no media) or more
        try:
            n = float(value.strip().lstrip("$"))
        except ValueError:
            return False
        if n != n or n in (float("inf"), float("-inf")):
            return False
    if name in ("broker_daily_cap_usd", "broker_media_daily_cap_usd"):  # 0.23.0: dollars, zero (no cap) or more
        try:
            n = float(value.strip().lstrip("$"))
        except ValueError:
            return False
        return 0 <= n < float("inf") and "\n" not in value
    if name == QUICK_ASK_CAP_SETTING:           # 0.23.0: plain decimal dollars; 0 turns hosted Quick Ask off
        return len(value) <= 32 and re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,8})?", value) is not None
    if name == "farm_budgets":                  # 0.22.0: name=dollars pairs, one line, amounts above zero
        if "\n" in value:
            return False
        for pair in [x for x in re.split(r"[,;]", value) if x.strip()]:
            k, eq, amount = pair.partition("=")
            if not eq or not re.fullmatch(r"(?:provider:)?[A-Za-z0-9._-]+", k.strip()):
                return False
            try:
                n = float(amount.strip().lstrip("$"))
            except ValueError:
                return False
            if not (0 < n < float("inf")):
                return False
        return True
    if name == "io_read_max_bytes":             # 0.21.0
        return value.isdigit() and int(value) >= 1
    if name == "io_write_max_bytes":            # 0.21.0, item #20 stage 3
        return value.isdigit() and int(value) >= 1
    if name == "io_fetch_max_bytes":            # 0.21.0, item #20 stage 2
        return value.isdigit() and int(value) >= 1
    if name == "io_fetch_allow":                # 0.21.0: domains / addresses / CIDRs, comma-separated
        parts = [x.strip() for x in value.split(",") if x.strip()]
        if "\n" in value:
            return False
        if not parts:
            return True
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        try:
            import gt_io_policy
        except ImportError:                      # a copy without the script cannot judge an entry
            return True
        return all(gt_io_policy.check_fetch_entry(x)[1] is None for x in parts)
    if name == "expiry_guard.min_tokens":       # 0.21.0
        return value.isdigit() and int(value) >= 1
    if name == "auto_clear_floor":              # 0.22.0 (phase 143): never below the lowest measured size
        return value.isdigit() and int(value) >= 100000
    if name in ("ui_refresh_seconds", "ui_stale_seconds"):    # 0.23.0: the gt_ui page's status cache
        return value.isdigit() and (10 if name == "ui_refresh_seconds" else 1) <= int(value) <= 86400
    if name == "ui_unlock_minutes":                           # 0.23.0: the gt_ui Claude page's idle unlock; or never
        return value == "never" or (value.isdigit() and 1 <= int(value) <= 480)
    if name in ("ui_session_idle_minutes", "ui_server_idle_minutes"):    # 0.23.0: 6 h by default; never = indefinitely
        return value == "never" or (value.isdigit() and 1 <= int(value) <= 10080)
    if name == "ui_unlock_grace_minutes":                     # 0.23.0: the console's "continue?" wait
        return value.isdigit() and 1 <= int(value) <= 120
    if name == "ui_session_model":                            # 0.23.0: the Console's default model, or empty
        return value in ("", "haiku", "sonnet", "opus", "ask") or re.fullmatch(r"local:[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value) is not None
    if name == "visualize_limits":                      # 0.23.0: parts,groups,scenes
        bits = [b.strip() for b in value.split(",")]
        return len(bits) == 3 and all(_whole(b, lo, hi) for b, (lo, hi) in zip(bits, ((8, 200), (3, 24), (4, 60))))
    if name == "spill_summary_lines":                   # 0.22.0
        return value.isdigit() and int(value) >= 100
    if name == "rules_injection.full_after_tokens":     # 0.22.0
        return value.isdigit() and int(value) >= 1000
    if name == "auto_compact":                  # 0.21.4; 0.22.0 adds warn, auto and token counts
        # self-contained on purpose (a settings fixture copies this file alone); gt_compact.parse_setting
        # holds the same rules and tests/test_auto_compact_tokens.py checks the two agree
        m = re.fullmatch(r"(?:warn|off|auto|(\d+)(k?))", value.lower())
        if not m:
            return False
        if m.group(1) is None:
            return True
        n = int(m.group(1)) * (1000 if m.group(2) else 1)
        return (not m.group(2) and 30 <= n <= 90) or 100000 <= n <= 400000
    if name == "expiry_guard.margin_min":       # 0.21.0
        return value == "auto" or value.isdigit()
    if name == "model_proxy_url":               # 0.23.0: empty, or a plain http(s) address with no credentials
        if not value:
            return True
        import gt_model_route
        return "@" not in value and gt_model_route.safe_url(value) == value
    if name == "persona":                       # 0.21.0: installed persona names, comma-separated
        return _persona_unknown(value) == []
    if name == "persona_primary":               # 0.22.0: one installed persona name, or empty
        return len(_persona_names(value)) <= 1 and _persona_unknown(value) == []
    if name == "runners":                       # 0.18.1: ssh aliases, comma-separated
        return bool(re.fullmatch(r"[a-z0-9._@,-]*", value))
    if name != "parallel_max":
        return False
    if value == "auto":
        return True
    try:
        return int(value) >= 1
    except ValueError:
        return False


def parallel_jobs(want, io_bound=False):
    """-> worker count to use for `want` units of independent work, honouring settings.

    The single place the two settings turn into a number, so every caller answers
    "how many workers" the same way instead of each inventing a policy.

    `parallel_work=off` returns 1 -- serial, through whatever path the caller uses.
    `parallel_max=auto` returns the profile's `cpu_max` (cores), or its `io_max` when
    the work is I/O-bound: 2x cores, bounded by memory. These tools spend their time
    waiting on install.sh, SSH and HTTP, so more workers than cores is the correct
    answer there and `auto` means "as many as the machine allows", not "exactly ncpu".
    The 2x rule is stated once, in detect_machine(), and `parallel_max` quotes it; this
    docstring said "cores + 4 (capped)" until 0.16.5, which no code here has ever done.
    """
    want = max(1, int(want))
    if get("parallel_work") == "off":
        return 1
    prof = machine_profile()
    cap = prof["io_max"] if io_bound else prof["cpu_max"]
    limit = get("parallel_max")
    if limit != "auto":
        cap = min(cap, int(limit))
    return max(1, min(want, cap))


def detect_machine():
    """-> the ceilings THIS machine supports, measured now.

    `auto` has to mean "as much as this machine allows", and the machine is not
    knowable from a number someone wrote down: 20 workers was right for the laptop it
    was chosen on and arbitrary everywhere else. So the ceilings are derived from the
    hardware and stored at install time (see write_machine_profile), not guessed at
    each call and not frozen into the source.

    cpu_max = logical cores. More processes than cores on CPU-bound work costs
    context switching and returns nothing.

    io_max = 2x cores, and never more workers than there is memory to hold them
    (~1 worker per 256 MB, which is generous for a subprocess that spends its life
    waiting). I/O-bound work is waiting, not computing, so oversubscribing cores is
    the correct answer -- the limit is memory and the remote end, not the CPU.
    """
    import platform
    import socket
    import subprocess

    def sysctl(name):
        try:
            out = subprocess.run(["sysctl", "-n", name], capture_output=True, text=True)
            return int(out.stdout.strip())
        except Exception:
            return 0

    cores = os.cpu_count() or 4
    physical = sysctl("hw.physicalcpu") or cores
    membytes = sysctl("hw.memsize")
    if not membytes:                      # Linux
        try:
            with open("/proc/meminfo") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        membytes = int(line.split()[1]) * 1024
                        break
        except Exception:
            membytes = 0
    memory_gb = round(membytes / (1024 ** 3), 1) if membytes else 0.0
    by_memory = int(memory_gb * 4) if memory_gb else 10 ** 6   # ~1 worker / 256 MB
    return {
        "cores": cores,
        "physical_cores": physical,
        "memory_gb": memory_gb,
        "cpu_max": max(1, cores),
        "io_max": max(2, min(cores * 2, by_memory)),
        "host": socket.gethostname(),
        "platform": platform.platform(),
    }


def machine_profile():
    """The stored profile, or a live reading if none has been written yet.

    Stored, because a profile is measured at install and re-measured at update -- it
    must not drift under a running session, and every tool on the machine must get the
    same answer. Missing is not an error: a clone with no ~/.claude still has to work,
    it just falls back to reading the machine now.
    """
    prof = _load().get("parallel_profile")
    if isinstance(prof, dict) and prof.get("cpu_max") and prof.get("io_max"):
        try:
            return {"cpu_max": max(1, int(prof["cpu_max"])),
                    "io_max": max(1, int(prof["io_max"]))}
        except (TypeError, ValueError):
            pass
    return detect_machine()


def write_machine_profile(force=False):
    """Measure and store the profile. Called by install.sh on install AND upgrade.

    Returns (profile, changed). It rewrites `parallel_profile`, which is a record of
    the HARDWARE, and never touches `parallel_work` or `parallel_max`, which are the
    user's preferences: re-running the installer must not undo a ceiling somebody chose
    deliberately. A profile whose numbers are unchanged is not rewritten, so the
    detected_at timestamp means "when this machine last looked different".
    """
    import datetime
    d = _load()
    if not d.get("vault_path"):
        return None, False
    fresh = detect_machine()
    old = d.get("parallel_profile") or {}
    # 0.18.1: a MEASURED profile (gt_bench.py) is kept across installs and upgrades while the
    # hardware is the same -- replacing a measurement with the rule of thumb it replaced would
    # undo it silently. A new machine or a core-count change still re-detects.
    if (old.get("source") == "measured" and not force
            and all(old.get(k) == fresh[k] for k in ("cores", "host"))):
        return old, False
    same = all(old.get(k) == fresh[k] for k in ("cores", "cpu_max", "io_max", "host"))
    if same and not force:
        return old, False
    fresh["detected_at"] = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    d["parallel_profile"] = fresh
    _save(d)
    return fresh, True


HOOK_FLAG = "--hook"


def hook_args(argv=None):
    """-> (argv without the hook flag, True if it was present).

    install.sh registers every hook command with `--hook`. That flag, not a
    guess, is what decides whether output is wrapped as hook JSON. 0.9.6 used
    `sys.stdout.isatty()`, which is False for a hook but ALSO for `| tee`, cron,
    a subagent and every command the assistant runs through its Bash tool -- so
    the plain-text report the docstrings promised came out as an escaped JSON
    blob for everyone except a human at a terminal.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    is_hook = HOOK_FLAG in argv or os.environ.get("GT_HOOK") == "1"
    return [a for a in argv if a != HOOK_FLAG], is_hook


def emit(text, event="SessionStart", as_hook=None):
    """Deliver a startup report to BOTH the user and the model.

    A SessionStart hook's plain stdout goes into the model's context only -- it is
    never rendered in the user's terminal. So every one of these checks was already
    "said out loud" in the sense its own comments claim, but only to the assistant.
    From the user's side a clean check and a hook that never ran are the same thing:
    silence. That is the 2026-08-30 shape again, one layer out -- the check was
    honest, its delivery went to the wrong audience.

    `systemMessage` is the field that surfaces to the user on any platform;
    `additionalContext` is what the model reads. Both are sent deliberately: the
    model must keep receiving this, because CLAUDE.md asks the assistant to open
    each session by stating these results, and that prose rule is the backstop for
    anything this JSON cannot reach.

    Hook JSON is produced only when the caller says it is a hook (`as_hook`, or
    the `--hook` flag or GT_HOOK=1 seen by `hook_args`). Every other caller -- a
    human, a pipe, the assistant's Bash tool -- gets the plain text unchanged.
    """
    text = (text or "").strip()
    if not text:
        return
    if as_hook is None:
        as_hook = hook_args()[1]
    if not as_hook:
        print(text)
        return
    json.dump({
        "systemMessage": text,
        "hookSpecificOutput": {
            "hookEventName": event,
            "additionalContext": text,
        },
    }, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")


def startup_compact():
    """True unless `startup_output` is `full` (0.21.4): the SessionStart hooks print one line per
    healthy check and expand only what needs the person. Any failure reads as compact, the
    default -- an unhealthy check is spelled out either way."""
    try:
        return get("startup_output") != "full"
    except Exception:                            # noqa: BLE001
        return True


def capture(fn, *a, **kw):
    """Run fn, returning (result, text-it-printed).

    Lets the reporting functions keep their many plain print() calls -- they are
    readable that way, and they are also the manual CLI output -- while the hook
    entry point decides how the result is delivered.

    If fn raises part-way, everything it printed so far is KEPT and the failure is
    appended to it, so the report is delivered with the crash rather than replaced
    by it. 0.9.6 dropped the buffer on the way out: a worker report that had
    already listed three orphans, then hit an unexpected error in reap(), reached
    nobody -- only a traceback on stderr, which a hook shows to no one.
    """
    import contextlib
    import io
    import traceback
    buf = io.StringIO()
    r = None
    try:
        with contextlib.redirect_stdout(buf):
            r = fn(*a, **kw)
    except Exception as exc:
        buf.write("\n  ... check aborted: %s: %s\n" % (type(exc).__name__, exc))
        sys.stderr.write(traceback.format_exc())
    return r, buf.getvalue()


def _paranoid_group_names():
    """The paranoid keys in display order, or [] when the group is not registered."""
    try:
        import gt_paranoid as gp
    except Exception:                            # noqa: BLE001
        return []
    return [k for k in gp.KEYS if k in SETTINGS]


def _paranoid_label(cfg):
    import gt_paranoid as gp
    st = gp.state(cfg)
    if st["label"] == "paranoid (partial)" and st["off"]:
        return "%s -- off: %s" % (st["label"], ", ".join(k.split(".", 1)[1] for k in st["off"]))
    return st["label"]


def _paranoid_mark(name, cfg):
    import gt_paranoid as gp
    if name == gp.MASTER:
        return ""
    r = gp.raw(name, cfg)
    return "   (follows paranoid)" if r == "follow" else "   (set explicitly)"


def _testing_profile_lines():
    """The loosened-machine line: an active testing profile is never silent, and an expired one
    is removed here (and said so) -- show is one of the places the sweep runs."""
    try:
        import gt_testing_profile
        return gt_testing_profile.status_lines()
    except Exception as e:                       # noqa: BLE001
        return ["testing profile: could not be read (%s)" % type(e).__name__]


def token_profile_state():
    """-> {"stored", "label", "differs"}: the chosen token profile and whether the seven settings it
    sets still agree with it. A single change turns the label into 'manual (based on X)'."""
    stored = get("token_profile")
    mapping = TOKEN_PROFILES.get(stored)
    if mapping is None:
        return {"stored": stored, "label": "manual", "differs": []}
    differs = [(k, get(k), v) for k, v in mapping.items() if get(k) != v]
    label = stored if not differs else "manual (based on %s)" % stored
    return {"stored": stored, "label": label, "differs": differs}


def token_profile_lines():
    st = token_profile_state()
    out = ["Token profile: %s   (one choice for the seven settings below; change it with: set token_profile "
           "minimum|standard|maximum)" % st["label"]]
    mapping = TOKEN_PROFILES.get(st["stored"])
    if mapping is None:
        out.append("  manual: gt keeps none of them in step; "
                   + " · ".join("%s %s" % (k, get(k)) for k in TOKEN_KEYS))
    elif st["differs"]:
        out.append("  " + " · ".join("%s is %s (%s sets %s)" % (k, now, st["stored"], want)
                                      for k, now, want in st["differs"]))
    else:
        out.append("  sets: " + " · ".join("%s %s" % (k, v) for k, v in mapping.items()))
    return out


TOKEN_KEYS = tuple(TOKEN_PROFILES["standard"])


def _next_calibration_line():
    try:
        import gt_calibration_schedule as cs
        return cs.describe(get("model_calibration_schedule"))
    except Exception as e:                       # noqa: BLE001
        return "could not be worked out (%s)" % type(e).__name__


AUTO_COMPACT_SCOPE = ("auto_compact: terminal Claude Code only (the in-session mod, "
                      "hooks/guard_mod.js); Claudian, IDE extensions and claude -p never compact (or warn) by it. "
                      "Its busy check needs the Stop payload's background_tasks (confirmed in Claude Code "
                      "2.1.300): without it the mod cannot tell, never cuts, and says so once a session. "
                      "/gt:gt-minimize compact needs 2.1.296+ (the mod learns its session id); below "
                      "that nothing cuts and the skill says to type /compact")


def context_reading():
    """-> (has_reading, why). context_nudge (and gt_state's threshold write) read the per-session
    context percent the gt-usage status line records; Claude Code runs a status line only in the
    terminal, and only the one in settings.json. No gt-usage status line, no reading: the nudge
    then never speaks, which until 0.21.4 nobody was told (fix B6)."""
    try:
        with open(os.path.expanduser("~/.claude/settings.json"), encoding="utf-8") as fh:
            sl = (json.load(fh) or {}).get("statusLine")
    except Exception:                            # noqa: BLE001 - unreadable reads as none
        sl = None
    cmd = sl.get("command") if isinstance(sl, dict) else None
    if isinstance(cmd, str) and "gt_usage" in cmd:
        return True, "the gt-usage status line (terminal Claude Code; Claudian and claude -p run none)"
    if sl:
        return False, ("your own status line is in settings.json, and gt never replaces it; it "
                       "records no context reading for gt")
    return False, "re-run the installer with --statusline yes to add it"


def context_notes(name, value=None):
    """-> [line] said under context_nudge / auto_compact in show and explain (fix B6)."""
    value = get(name) if value is None else value
    if name == "context_nudge" and str(value).strip().lower() != "off":
        ok, why = context_reading()
        if not ok:
            return ["context_nudge: no context reading on this machine (no gt-usage status line) "
                    "-- nothing is said; %s" % why]
    if name == "auto_compact":
        kind, mode = cut_setting_pair()
        out = [AUTO_COMPACT_SCOPE, "auto_compact cuts as %s (cut_kind %s, cut_handoff %s)"
               % (cut_words(kind, mode), kind, mode)]
        pn = auto_compact_percent_note(value)
        return out + [pn] if pn else out
    return []


def auto_compact_percent_note(value):
    """0.22.1: a percent is a share of the window Claude Code reports, so the same number cuts at very different
    sizes (30 is 300,000 tokens on a 1,000,000 window, 60,000 on 200,000). Said when it is set and in show/explain,
    so a percent that never seems to fire is explained where it is chosen. -> a line, or None for anything else."""
    v = str(value).strip().lower()
    if not v.isdigit() or not 30 <= int(v) <= 90:
        return None
    n = int(v)
    return ("auto_compact %d%% is %d%% of the window Claude Code reports: %s tokens on a 1,000,000-token window, "
            "%s on a 200,000 one. A token count (100000 to 400000) cuts at that size on any model whose window has room for it."
            % (n, n, format(n * 10000, ","), format(n * 2000, ",")))


def cut_setting_pair(d=None):
    """-> (cut_kind, cut_handoff) as the mod reads them: junk is compact / facts (a typo never clears).
    continue is a clear (the session mod also sends the pickup line for it).
    Kept here as well as in gt_compact.cut_settings: a settings fixture copies this file alone."""
    d = _load() if d is None else d
    kind = str(d.get("cut_kind") or "").strip().lower()
    mode = str(d.get("cut_handoff") or "").strip().lower()
    return ("clear" if kind in ("clear", "continue") else "compact",
            mode if mode in ("none", "handoff", "facts") else "facts")


def cut_words(kind, mode):
    """What a cut with these settings is (gt_compact.cut_words and guard_mod.js cutWords say the same)."""
    if kind == "clear" and mode == "none":
        return "refused (cut_kind clear with cut_handoff none would carry nothing over)"
    if mode == "none":
        return "a plain compact"
    return ("a clear" if kind == "clear" else "a compact") + (" with a handoff" if mode == "handoff"
                                                               else " with a handoff and facts")


# The essentials (0.22.0, phase 118): what `show` lists by default, each with one plain sentence. `show
# --all` is the whole registry, as `show` was before 0.22.0.
ESSENTIALS = (
    ("lockdown", "How much Claude may do before it asks you."),
    ("sandbox_mode", "Keeps Claude's shell commands away from your notes and gt's own files."),
    ("token_profile", "Trades answer quality against how many tokens a session costs."),
    ("model_profile", "Which model size gt's helper skills run on."),
    ("model_provider", "Whose models you use (Anthropic, ChatGPT plan, OpenAI, Gemini, other)."),
    ("model_proxy_url", "The proxy or gateway address your models go through, if any."),
    ("farming", "How much work goes to farm engines (off, review, first, default); one word sets four settings."),
    ("reply_length", "How long Claude's replies are."),
    ("expiry_guard", "What gt does when an idle session is about to go cold."),
    ("parallel_max", "How many jobs gt may run at once."),
    ("rules_set", "Which Core rules gt reminds Claude of every turn."),
    ("profile", "Whether this is the full install or the starter install."),
    ("vault_hints", "Names notes that look relevant to what you just asked."),
    ("next_step_hints", "Suggests what to do next after a gt command."),
    ("test_gate", "Refuses a commit of code whose tests have not been seen to pass."),
    ("queue_autodrain", "Saves queued note writes by itself at the end of a turn."),
    ("context_nudge", "Tells you once when a session's context has grown large."),
    ("persona", "Your role, which shapes the files and drafts gt offers."),
)


def show_essentials():
    print("Golden Thread settings   (%s)" % CONFIG)
    print()
    for name, sentence in ESSENTIALS:
        print("  %-20s %s" % (name, get(name)))
        print("  %-20s %s" % ("", sentence))
    print()
    print("%d more: `show --all`   (change one: gt_settings.py set NAME VALUE)"
          % (len(SETTINGS) - len(ESSENTIALS)))
    return 0


def show_one(name):
    """Show one registered setting. `show NAME` is the short, script-friendly counterpart to `show --all`."""
    spec = SETTINGS.get(name) or _gate_instance(name)
    if spec is None:
        print("unknown setting: %s" % name)
        return 2
    print("Golden Thread setting   (%s)" % CONFIG)
    print()
    print("  %-20s %s" % (name, get(name)))
    print("  %-20s %s" % ("", spec["summary"]))
    opts = " | ".join(spec["values"]) if spec["values"] else spec["validate"]
    print("  %-20s options: %s" % ("", opts))
    return 0


def show():
    cfg = _load()
    print("Golden Thread settings   (%s)" % CONFIG)
    print()
    for line in usage_plan_lines():              # 0.22.1: the plan, when one is on
        print(line)
    for line in token_profile_lines():           # the profile leads: it is the one choice that sets seven
        print(line)
    for line in preset_lines():                  # 0.22.0: what the lean preset changed, when it is on
        print(line)
    print()
    groups = [(None, [n for n, s in SETTINGS.items()
                      if not s.get("module") and not s.get("group")]),
              (HINTS_GROUP, [n for n in HINTS_ORDER if n in SETTINGS]),
              (TOKENS_GROUP, [n for n in TOKENS_ORDER if n in SETTINGS]),
              (CONTEXT_GROUP, [n for n in CONTEXT_ORDER if n in SETTINGS]),
              (MODELS_GROUP, [n for n in MODELS_ORDER if n in SETTINGS]),
              (SAFETY_GROUP, [n for n in SAFETY_ORDER if n in SETTINGS]),
              (GATEWAY_GROUP, [n for n in GATEWAY_ORDER if n in SETTINGS])]
    if NOTIFY_ORDER:
        groups.append((NOTIFY_GROUP, [n for n in NOTIFY_ORDER if n in SETTINGS]))
    groups.append(("Phone alerts", [n for n, s in SETTINGS.items() if s.get("group") == "Phone alerts"]))
    pgroup = _paranoid_group_names()
    if pgroup:
        groups.append((SETTINGS[pgroup[0]]["group"], pgroup))
    for mod in sorted({s["module"] for s in SETTINGS.values() if s.get("module")}):
        # An OFF module's settings are listed only when the user has set one: the value is
        # kept, and saying so beats a key that silently vanished from the list.
        names = [n for n, s in SETTINGS.items() if s.get("module") == mod
                 and (not s.get("orphaned") or cfg.get(n) not in (None, ""))]
        if names:
            groups.append((mod, names))
    for mod, names in groups:
        if mod and any(SETTINGS[n].get("orphaned") for n in names):
            print("module %s   (OFF — settings kept, not in effect; install.sh --with %s)"
                  % (mod, mod))
            print()
        elif mod == HINTS_GROUP:
            print("%s   (shown to you, never to the model: no tokens)" % HINTS_GROUP)
            print()
        elif mod == TOKENS_GROUP:
            print("%s   (what Claude is asked to write, and the profile that sets them)" % TOKENS_GROUP)
            print()
        elif mod == CONTEXT_GROUP:
            print("%s   (text kept out of the context every later turn re-reads)" % CONTEXT_GROUP)
            print()
        elif mod == MODELS_GROUP:
            print("%s   (per-agent view: /gt:gt-settings models)" % MODELS_GROUP)
            print()
        elif mod == SAFETY_GROUP:
            print("%s   (what gt looks for before it writes or reads untrusted text)" % SAFETY_GROUP)
            print()
        elif mod == GATEWAY_GROUP:
            print("%s   (pause an engine that keeps failing; see it: gt_gateway.py status)" % GATEWAY_GROUP)
            print()
        elif mod == NOTIFY_GROUP:
            print("%s   (what bubbles up in the gt console; one appears when its level and its type are both on)"
                  % NOTIFY_GROUP)
            print()
        elif mod == "Phone alerts":
            print("Phone alerts   (which events are pushed to a paired phone)")
            print()
        elif pgroup and mod == SETTINGS[pgroup[0]]["group"]:
            print("%s   (status: %s; explain with: explain paranoid)"
                  % (mod, _paranoid_label(cfg)))
            print()
        elif mod:
            print("module %s" % mod)     # a module's settings, under its name
            print()
        for name in names:
            spec = SETTINGS[name]
            raw = _model_profile() if name == "model_profile" else cfg.get(name)
            cur = get(name)
            mark = "" if raw not in (None, "") or spec.get("gate") \
                else "   (default — not set in the file)"
            if pgroup and name in pgroup:
                mark = _paranoid_mark(name, cfg)
            if name == "lockdown":
                try:
                    import gt_lockdown
                    if gt_lockdown.shown_current() == "paranoid":
                        mark += "   (shown as paranoid: strict with the paranoid switch on)"
                except Exception:                # noqa: BLE001
                    pass
            print("  %-20s %s%s" % (name, cur, mark))
            print("  %-20s %s" % ("", spec["summary"]))
            opts = " | ".join(spec["values"]) if spec["values"] else spec["validate"]
            print("  %-20s options: %s" % ("", opts))
            if name == "model_calibration_schedule":
                print("  %-20s next calibration: %s" % ("", _next_calibration_line()))
            for note in context_notes(name, cur):
                print("  %-20s note: %s" % ("", note))
            print()
    try:                                         # parameterised gates that are on (0.21.0)
        import gt_unlock_client
        import gt_unlock_policy as gp
        with open(os.path.join(gt_unlock_client.home(), "policy.json"), encoding="utf-8") as fh:
            inst = [gp.gate_label(e.get("gate"), e.get("param")) for e in gp.gates_of(json.load(fh))
                    if e.get("param")]
    except Exception:                            # noqa: BLE001
        inst = []
    for label in sorted(inst):
        n = "gate.%s" % label
        sp = _gate_instance(n)
        if sp:
            print("  %-20s %s" % (n, get(n)))
            print("  %-20s %s" % ("", sp["summary"]))
            print("  %-20s options: off | on" % "")
            print()
    prof = cfg.get("parallel_profile")
    if isinstance(prof, dict):
        print("  %-20s %s" % ("parallel_profile",
                              "cpu_max %s, io_max %s   (%s core(s), %s GB, measured %s)"
                              % (prof.get("cpu_max"), prof.get("io_max"),
                                 prof.get("cores"), prof.get("memory_gb"),
                                 prof.get("detected_at", "?"))))
        print("  %-20s %s" % ("", "what `parallel_max: auto` resolves to on this machine; "
                                  "measured at install, re-measured on upgrade"))
        print()
    for line in _testing_profile_lines():
        print(line)
    print()
    print("What the security settings above do not reach:")
    print(mcp_surface_text("  "))
    print()
    print("per agent: python3 gt_settings.py models   (model, effort, cost and calibration for each)")
    print("change with:  python3 gt_settings.py set <name> <value>")
    print("explain with: python3 gt_settings.py explain <name>")
    line = _lotr_summary()
    if line:
        print("\n%s  -- details: /gt:gt-settings lotr" % line)
    return 0


# ------------------------------------------------- the surface gt does not gate (0.21.0) ----
# Request 2026-10-08-surface-ungated-mcp-servers-in-settings (owner requirement): the person tuning
# unlock, lockdown and sandbox mode must see, in the same place, what those settings do NOT reach.
# The detection is gt_doctor.mcp_surface() -- the doctor's own -- so the two never disagree.

HARDENING_SETTINGS = ("unlock", "lockdown", "sandbox_mode")


def _mcp_surface_lines():
    try:
        import gt_doctor
        m = gt_doctor.mcp_surface()
    except Exception as e:                       # noqa: BLE001
        return ["MCP servers outside LOTR -- could not be checked (%s); treat them as not "
                "covered by unlock or sandbox mode." % type(e).__name__]
    if m["state"] == "unknown":
        return ["MCP servers outside LOTR -- could not be checked (%s); treat them as not "
                "covered by unlock or sandbox mode." % m.get("why", "no answer")]
    if m["state"] == "clear":
        return ["MCP servers outside LOTR -- none: every MCP server Claude Code may load goes "
                "through LOTR or gt-vault, so this surface is fully within gt's reach."]
    return ["%d MCP server(s) outside LOTR (%s)." % (m["count"], ", ".join(m["names"])),
            "gt unlock and sandbox mode do NOT cover them: the unlock level covers LOTR and "
            "gt-vault only, so raising gt's settings does not harden these servers.",
            "Where each one's credentials live: /gt:gt-doctor (row mcp)%s."
            % ((", " + m["ref"]) if m.get("ref") else "")]


def mcp_surface_text(indent=""):
    return "\n".join(indent + l for l in _mcp_surface_lines())


SECURITY_HELP_INTRO = """\
Every security setting in Golden Thread: what it does, and how to change it.

HOW TO CHANGE ANY SETTING BELOW
  In Claude Code:  /gt:gt-settings <name> <value>      e.g.  /gt:gt-settings paranoid on
  In a terminal:   python3 ~/.claude/golden-thread/hooks/gt_settings.py set <name> <value>
  One in full:     gt_settings.py explain <name>
  The current values on this machine:  gt_settings.py security
  Each one is its own switch: turn any of them on or off separately, at any time. The security
  level chosen at install (lockdown) is a starting point, not a package.
  With gt unlock on, changing any of these but vault_mcp asks you to prove you are present
  first, so an agent cannot loosen them on its own. Restart Claude Code after changing lockdown,
  sandbox_mode, sandbox_vault_reads or vault_mcp.

WHICH ONE DOES WHAT
  lockdown   which commands Claude may run WITHOUT ASKING you. It cuts prompts; it is not a
             wall: above the strictest level a shell command can print any file you can read.
  paranoid   locks gt's own installed code so nothing can rewrite the guards; its
             action_tokens parts make chosen actions need a single-use permit you create.
  unlock     credentials, LOTR connections and publishing need your finger (Touch ID /
             Windows Hello) or a code before an agent can use them.
  sandbox    fences Claude's shell and file tools off the vault and gt's own state.
  The rest   individual guards: protected paths, the commit test gate, push and commit
             fingerprints, the I/O brokers' limits, and more -- each below.
  SECURITY.md is the full guide: the threat model and what each piece does NOT stop.
"""


def security_keys_ordered():
    """Every security setting (is_security_key), the big switches first, then registry order."""
    first = ["lockdown", "paranoid"] + sorted(k for k in SETTINGS if k.startswith("paranoid.")
                                                and not k.startswith("paranoid.action_tokens")) \
        + [k for k in SETTINGS if k.startswith("paranoid.action_tokens")] \
        + ["unlock", "sandbox_mode", "sandbox_vault_reads", "vault_mcp"]
    first = [k for k in first if k in SETTINGS]
    return first + [k for k in SETTINGS if is_security_key(k) and k not in first]


def security_help():
    """`security --full` (owner 2026-10-10): the intro, then every security setting in full,
    each under two rows of '=' with the command that changes it. Read from the registry, so a
    setting added later appears here without an edit. install.sh --help security prints this."""
    print(SECURITY_HELP_INTRO)
    row = "=" * 72
    for k in security_keys_ordered():
        print("\n%s\n%s" % (row, row))
        explain(k)
        print("  change it:  /gt:gt-settings %s <value>   (or gt_settings.py set %s <value>)" % (k, k))
    return 0


def security_view():
    """`gt_settings.py security`: the hardening settings and the surface they do not reach."""
    print("Security settings   (change with: set <name> <value>; explain <name>)")
    print()
    for name in HARDENING_SETTINGS:
        if name in SETTINGS:
            print("  %-14s %s" % (name, get(name)))
            print("  %-14s %s" % ("", SETTINGS[name]["summary"]))
    print()
    print("What these settings do not reach")
    print(mcp_surface_text("  "))
    return 0


# ---------------------------------------------------------------- LOTR view (0.20.2) ----
# Owner, 2026-10-06: what is connected to LOTR and whether it works must be easy to find.
# gt core cannot import gt-lotr (a separate plugin), so this runs the INSTALLED lotr.py.

def _lotr_script():
    rec = os.path.join(os.path.expanduser("~"), ".claude", "plugins", "installed_plugins.json")
    try:
        with open(rec) as fh:
            e = (json.load(fh).get("plugins", {}).get("gt-lotr@golden-thread-plugin") or [])[0]
        path = os.path.join(str(e.get("installPath") or ""), "scripts", "lotr.py")
    except Exception:                                           # noqa: BLE001
        return None
    return path if os.path.isfile(path) else None


PHONE_FILE_SWITCHES = ("phone_relay", "phone_setup", "mc_remote")      # each one, off, ends the phone relay


def _close_phone_files():
    """Before one of PHONE_FILE_SWITCHES is written off: the relay's sealed session files are deleted from its server
    (gt_phone_relay.py clear-files, which also keeps a running relay from writing new ones meanwhile). BEFORE, because
    nothing may reach the network once mc_remote is off. Prints what could not be deleted; never stops the switch."""
    import subprocess                                           # noqa: PLC0415
    home = os.path.dirname(os.path.dirname(os.path.abspath(CONFIG)))
    if not os.path.exists(os.path.join(home, ".claude", "golden-thread", "phone-relay", "session-files.json")):
        return
    again = "To try again: gt_phone_relay.py clear-files, with mc_remote on"
    try:
        with open(os.path.join(home, ".claude", "plugins", "installed_plugins.json")) as fh:
            e = (json.load(fh).get("plugins", {}).get("gt-bridge@golden-thread-plugin") or [])[0]
        script = os.path.join(str(e.get("installPath") or ""), "scripts", "gt_phone_relay.py")
        p = subprocess.run([sys.executable, "-B", script, "clear-files"], stdin=subprocess.DEVNULL, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=55, env=dict(os.environ, HOME=home))
        if p.returncode != 0:
            print("  " + ((p.stdout or p.stderr or "").strip()[:400] or
                          "the phone's sealed session files could not be deleted. " + again))
    except Exception as e:                                      # noqa: BLE001 -- off always works
        print("  the phone's sealed session files could not be deleted (%s). %s" % (type(e).__name__, again))


def _lotr_table(check=False, timeout=60):
    import subprocess                                           # noqa: PLC0415
    script = _lotr_script()
    if not script:
        return None
    # -X utf8, not PYTHONIOENCODING: -I ignores every PYTHON* variable, so on Windows the
    # child printed the table's ✓/✗ through cp1252 and crashed (found on a Windows test machine, 0.20.2)
    args = ([sys.executable, "-I", "-X", "utf8", script, "status", "--table"]
            + (["--check"] if check else []))
    try:
        # read it back as UTF-8 too (Windows would decode the marks as cp1252)
        p = subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace",
                           timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return "LOTR: the gateway did not answer (%s)\n" % type(e).__name__
    return p.stdout or p.stderr or "LOTR: no answer (exit %s)\n" % p.returncode


def _lotr_not_set_up(err=None):
    """The line for an uninitialized gateway (error code not_initialized): say what is true and the
    command that fixes it -- the gateway's own hint when it gave one."""
    hint = None
    for h in (err or {}).get("hints") or []:
        if isinstance(h, str) and h.startswith("lotr "):
            hint = h
            break
    return "LOTR: not set up on this machine -- run: " + (
        hint or "lotr --home ~/.config/gt-lotr/personal init --zone personal --mode local")


def _lotr_summary():
    """The one LOTR line plain `show` ends with; None when LOTR is not installed.

    Always a summary or an honest sentence, never raw JSON. The live bug of 2026-10-09 was
    `LOTR: {` -- the first line of a pretty-printed JSON answer, taken as the summary -- and it
    came back in two shapes after the 0.21.0 fix for the error object: a JSON STATUS (an installed
    lotr that ignores --table) and a JSON array."""
    out = _lotr_table(timeout=20)          # a cold Python start on a busy Windows box can take >8 s
    if out is None:
        return None
    lines = [l for l in out.splitlines() if l.startswith("LOTR:") and not _json_start(l[5:])]
    if lines:
        return lines[-1]
    try:
        doc = json.loads(out)
    except ValueError:
        doc = None
        # JSON followed by other text (a traceback on stderr): decode the leading document
        try:
            doc, _end = json.JSONDecoder().raw_decode(out.lstrip())
        except ValueError:
            pass
    if isinstance(doc, dict):
        if doc.get("connections") is not None and doc.get("ok", True):
            counts = {}
            for c in doc.get("connections") or []:
                st = (c.get("state") if isinstance(c, dict) else None) or "not used yet"
                counts[st] = counts.get(st, 0) + 1
            order = ("error", "needs sign-in", "connected", "not used yet", "disabled")
            parts = ["%d %s" % (counts[k], k) for k in order if counts.get(k)]
            parts += ["%d %s" % (n, k) for k, n in sorted(counts.items()) if k not in order]
            return "LOTR: " + (", ".join(parts) if parts else "no connections")
        err = doc.get("error") or {}
        if isinstance(err, dict):
            if err.get("code") == "not_initialized":
                return _lotr_not_set_up(err)
            msg = err.get("message") or err.get("code")
            if msg:
                return "LOTR: " + str(msg)[:120]
        return "LOTR: no answer"
    if doc is not None:                              # a list, a string, a number: not a summary
        return "LOTR: no answer"
    for l in out.splitlines():
        l = l.strip()
        if l and not _json_start(l):
            return "LOTR: " + l[:120]
    return "LOTR: no answer"


def _json_start(text):
    return text.strip()[:1] in ("{", "[")


def lotr_view(check=False):
    out = _lotr_table(check=check)
    if out is None:
        print("LOTR is not installed on this machine (install gt with --with lotr).")
        return 0
    sys.stdout.write(out)
    return 0


def _lockdown_modules_text():
    """The rules each enabled module adds to the current level, by module (0.21.0)."""
    try:
        import gt_lockdown
        level = gt_lockdown.current()
        rows = [r for r in gt_lockdown.explain(level) if r["source"] != gt_lockdown.CORE]
        probs = gt_lockdown.module_rules(level)["problems"]
    except Exception:                            # noqa: BLE001
        return ""
    out = ["", "Module rules at your level (%s), each with the module that contributed it:" % level]
    if not rows:
        out.append("  none -- no enabled module declares a rule for this level")
    for r in rows:
        out.append("  %-5s %-40s %s" % (r["key"], r["rule"], r["source"]))
    out += ["  note: " + p for p in probs]
    out.append("Full list for any level: gt_lockdown.py explain [LEVEL]")
    return "\n".join(out)


def plain_text(name, options=None):
    """The one plain-language rendering of a setting's `plain` field, for people who are not
    technical: what it is, each choice (who it is for, what Claude does without asking, what it
    still asks, an everyday example, the trade-off), "Not sure?" and "change it later".

    The installer at a terminal, `install.sh --questions`, /gt:gt-init and `explain` all print
    THIS, so the explanations cannot drift apart (item #33). `options` replaces the registry's
    option table where the choices are not a fixed list (the personas, read from their packs).
    -> "" for a setting with no plain field."""
    return render_plain((SETTINGS.get(name) or {}).get("plain"), options)


def render_plain(pl, options=None):
    """plain_text() for a `plain` dict that is not a registry entry (the status line and ast-grep
    questions, which are install choices but not settings)."""
    if not pl:
        return ""
    opts = options if options is not None else pl.get("options") or {}
    out = [pl["intro"].strip(), ""]
    if opts:
        out.append("The choices:")
    for val, o in opts.items():
        tag = "  (recommended)" if val == pl.get("recommended") else ""
        out.append("  %s -- %s%s" % (val, o["summary"], tag))
        for key, label in PLAIN_LABELS:
            if o.get(key):
                out.append("      %s: %s" % (label, o[key]))
        out.append("")
    if pl.get("parts"):
        out.append("The parts behind the switch:")
        out += ["  - %s" % t for t in pl["parts"]]
        out.append("")
    if pl.get("not_sure"):
        out.append("Not sure? %s" % pl["not_sure"])
    if pl.get("change_later"):
        out.append("You can change it later: %s" % pl["change_later"])
    return "\n".join(out).rstrip() + "\n"


PLAIN_LABELS = (("who", "Who it is for"), ("without_asking", "Claude can do without asking"),
                ("still_asks", "Claude still asks"), ("example", "Everyday example"),
                ("trade_off", "The trade-off"))


def explain(name):
    spec = SETTINGS.get(name) or _gate_instance(name)
    if not spec:
        print("unknown setting: %s" % name)
        print("known: %s" % ", ".join(SETTINGS))
        return 2
    print("%s  (current: %s, default: %s)" % (name, get(name), spec["default"]))
    print()
    print(spec["summary"])
    print()
    print(spec["detail"])
    if spec.get("plain"):
        print()
        print(plain_text(name))
    if name == "lockdown":
        print(_lockdown_modules_text())
    notes = context_notes(name)
    if name == "context_nudge" and not notes:
        notes = ["context reading: " + context_reading()[1]]
    if notes:
        print()
        for note in notes:
            print(note)
    if name in HARDENING_SETTINGS:
        print()
        print("What this setting does not reach:")
        print(mcp_surface_text("  "))
    return 0


def check_against_machine(value, force=False):
    """-> (refuse: bool, message or None) for a parallel_max the user typed.

    A ceiling the hardware cannot honour is not a preference, it is a typo with
    consequences: `40` on a four-core laptop makes nothing faster, it thrashes, and the
    person who typed it has no way to learn that from a confirmation message. So the
    value is checked against the measured profile at the moment it is set -- the only
    moment anyone is paying attention to it.

    Two bands, because "more than the processors" is not automatically wrong:

      * above io_max (2x cores)  -> refused. Nothing here can use it.
      * cores < N <= io_max      -> allowed WITH a warning. Oversubscribing cores is
                                    correct for I/O-bound work and useless for
                                    CPU-bound work; the user should know which they
                                    are buying.

    --force covers the case the profile cannot see: a fan-out over a hundred
    high-latency remotes is bounded by the network, not by this CPU. It is explicit, so
    it shows up in the transcript instead of being assumed.
    """
    if value == "auto":
        return False, None
    n = int(value)
    prof = machine_profile()
    cores, io_max = prof["cpu_max"], prof["io_max"]
    if n > io_max and not force:
        return True, ("%d is more than this machine can use: %d core(s), so at most %d "
                      "workers even for I/O-bound work.\n"
                      "  `auto` already means \"as many as this machine allows\", and it "
                      "re-measures itself on every upgrade.\n"
                      "  If you meant it -- a fan-out bounded by the network rather than "
                      "this CPU -- re-run with --force." % (n, cores, io_max))
    if n > cores:
        return False, ("note: %d exceeds this machine's %d core(s). That helps I/O-bound "
                       "work (waiting on SSH, HTTP, subprocesses) and does nothing for "
                       "CPU-bound work." % (n, cores))
    return False, None


def _gate_switch(name, spec, value):
    """gate.<x> on|off: wire or unwire through `gt_unlock.py gate`, which writes the unlock policy
    (the source of truth). The value is never recorded in vault-config.json. -> exit code."""
    import subprocess
    from gt_unlock_policy import gate_label
    was = get(name)
    cli = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_unlock.py")
    label = gate_label(spec["gate"], spec.get("param"))
    rc = subprocess.call([sys.executable, cli, "gate", value, label])
    if rc != 0:
        return rc
    print("%s: %s -> %s" % (name, was, value))
    return 0


def _lockdown_rung(value):
    """`paranoid` on the ladder (0.21.0) is a shortcut, not a stored level: strict plus the paranoid
    switch on. Leaving it (the ladder shows paranoid and another rung is picked) turns the switch
    off first, with the step-up that already needs. -> (exit code, None) when this finished or
    refused the change; (None, level) when the plain level change should go ahead."""
    import gt_lockdown
    import gt_paranoid as gp
    on = gp.effective(gp.MASTER, _load())
    shown = gt_lockdown.shown(gt_lockdown.current(), on)
    if value == "paranoid":
        if shown == "paranoid":
            print("lockdown: paranoid (strict, with the paranoid switch on) -- nothing to change")
            return 0, None
        if not on:
            rc = _set_paranoid(gp.MASTER, "on")
            if rc:
                print("lockdown not changed: paranoid needs the paranoid switch, refused above.")
                return rc, None
        return None, "strict"
    if shown == "paranoid":
        rc = _set_paranoid(gp.MASTER, "off")
        if rc:
            print("lockdown not changed: leaving paranoid turns the paranoid switch off, refused above.")
            return rc, None
    return None, value


def _set_paranoid(name, value):
    """`set paranoid[.part] <value>` (0.21.0). Every key here is a security setting: with gt unlock
    on the change needs the settings step-up; with it off, LOWERING a key that is on needs a person
    at a terminal (a typed confirmation), so an agent's shell cannot switch the protection off.
    Raising is free. After the change the machine is brought in line (lock, unlock, unseal, unwire)
    and the change is logged; if that fails the setting is put back."""
    import gt_paranoid as gp
    d = _load()
    if not d.get("vault_path"):
        print("refusing to write %s: it has no vault_path. Run /gt:gt-init first." % CONFIG)
        return 2
    try:
        import gt_unlock_policy
        unlock_on = gt_unlock_policy.enabled_fast()
    except Exception:                            # noqa: BLE001
        unlock_on = False
    new = dict(d)
    if value == "follow":
        new.pop(name, None)
    else:
        new[name] = value
    old_eff, new_eff = gp.effective(name, d), gp.effective(name, new)
    if (name == gp.MASTER and new_eff and not old_eff and not unlock_on
            and gp.effective("paranoid.require_unlock", new)):
        print("refused: paranoid is not turned on because gt unlock is not set up, and "
              "paranoid.require_unlock is on.\n"
              "  Set it up first:  python3 gt_unlock.py policy enable   (Touch ID / Windows Hello / "
              "an authenticator app)\n"
              "  or accept the weaker form (a typed confirmation, a pinned list):\n"
              "    python3 gt_settings.py set paranoid.require_unlock off")
        return 1
    refusal = _unlock_gate(name)
    if refusal:
        print("refused: changing %s needs a fresh confirmation (gt unlock): %s" % (name, refusal))
        return 1
    if old_eff and not new_eff and not unlock_on:
        import gt_integrity
        ok, how, msg = gt_integrity.require_presence(
            "turn off %s" % name, cfg=d, force=True)
        if not ok:
            print("refused: turning %s off needs a person at a terminal: %s" % (name, msg))
            print("  Run it yourself in a terminal: python3 %s set %s %s"
                  % (os.path.abspath(__file__), name, value))
            return 1
    was_raw = gp.raw(name, d)
    d_new = new
    _save(d_new)
    print("%s: %s -> %s" % (name, get_from(d, name), get_from(d_new, name)))
    try:
        import gt_integrity
        gt_integrity.log_change(gt_integrity.home_dir(), event="setting", key=name,
                                was=get_from(d, name), now=get_from(d_new, name),
                                raw_was=was_raw, raw_now=gp.raw(name, d_new),
                                partial=gp.state(d_new)["label"] == "paranoid (partial)")
        ok, lines = gt_integrity.apply(gt_integrity.home_dir())
    except Exception as e:                       # noqa: BLE001
        ok, lines = False, ["could not apply: %s: %s" % (type(e).__name__, e)]
    for ln in lines:
        print("  " + ln)
    if not ok:
        _save(d)
        print("  reverted: %s is back to %s" % (name, get_from(d, name)))
        return 1
    st = gp.state(d_new)
    if st["label"] == "paranoid (partial)":
        print("  paranoid (partial) -- off: %s" % ", ".join(k.split(".", 1)[1] for k in st["off"]))
    return 0


# model_calibration_budget_preset (0.21.0, item 44): setting a preset writes these once.
BUDGET_PRESETS = {
    "home": {"model_calibration_schedule": "monthly", "model_calibration_sample": "2"},
    "corporate": {"model_calibration_schedule": "monthly", "model_calibration_sample": "3"},
}


# savings_preset (0.22.0): lean writes these two and remembers what each was (a stored value, or None for
# "not stored", so none can put the registry default back). Choosing lean again never overwrites that memory.
LEAN_PRESET = {"expiry_guard.min_tokens": "120000", "rules_injection": "auto"}


def _apply_savings_preset(value):
    d = _load()
    prev = d.get("savings_preset_prev") if isinstance(d.get("savings_preset_prev"), dict) else {}
    if value == "lean":
        for key, want in LEAN_PRESET.items():
            if key not in prev:
                prev[key] = d.get(key)               # None = not stored
        d["savings_preset_prev"] = prev
        _save(d)
        for key, want in LEAN_PRESET.items():
            if get(key) != want or d.get(key) != want:
                rc = set_value(key, want)
                if rc:
                    return rc
        print("  lean: " + " · ".join("%s %s" % kv for kv in LEAN_PRESET.items()) + "; nothing else changed")
        return 0
    for key in LEAN_PRESET:                          # none: put each back
        if key not in prev:
            continue
        d = _load()
        if prev[key] is None:
            d.pop(key, None)
            _save(d)
        else:
            rc = set_value(key, str(prev[key]))
            if rc:
                return rc
    d = _load()
    d.pop("savings_preset_prev", None)
    d.pop("savings_preset", None)
    _save(d)
    print("  none: the values from before lean are back")
    return 0


def preset_lines():
    d = _load()
    prev = d.get("savings_preset_prev")
    if get("savings_preset") != "lean" or not isinstance(prev, dict):
        return []
    parts = ["%s %s -> %s" % (k, (prev.get(k) if prev.get(k) is not None else SETTINGS[k]["default"]), get(k))
             for k in LEAN_PRESET if k in prev]
    return ["Savings preset: lean   (changed: " + " · ".join(parts) + "; change it back with: set savings_preset none)"]


def _apply_budget_preset(value):
    rc = 0
    for key, val in BUDGET_PRESETS[value].items():
        if get(key) != val:
            rc = rc or set_value(key, val)
    if value == "home":
        print("  home: a small pass once a month; it stops when the weekly allowance reaches "
              "model_calibration_max_weekly_pct (%s%%)." % get("model_calibration_max_weekly_pct"))
    else:
        print("  corporate: a pass is refused once this month's calibration spend would pass "
              "model_calibration_seat_cap_usd (%s USD)." % get("model_calibration_seat_cap_usd"))
    return rc


# -- usage_plan (0.22.1) ----------------------------------------------------------------------
# The ONE table every part reads: apply, `show`, `changes` and the help are all generated from it, so none can
# drift. (key, in min, in max, what it does). Order matters: cut_handoff before cut_kind (a clear that carries
# nothing over is refused), token_profile before expiry_guard (the profile also sets expiry_guard).
USAGE_PLAN_MEMBERS = (
    ("token_profile", None, "minimum", "Cheapest answers: terse replies, no skeptic pass, no vault hints, the average model profile."),
    ("farm_first", None, "yes", "Hand routine work to your own local engines by itself (needs the farm module)."),
    ("farm_ladder", None, "on", "Route work through the engines you calibrated, cheapest first (needs the farm module)."),
    ("farm_share", None, "on", "Send a share of eligible tasks to hosted or local engines (needs the farm module)."),
    ("cut_handoff", "facts", "facts", "What a cut carries into the fresh session: the findings and key facts."),
    ("cut_kind", "clear", "clear", "A cut is a clear with that handoff, not a /compact."),
    ("expiry_guard.handoff_pickup", None, "on", "After a clear, load the saved handoff into the fresh session by itself (nothing to press)."),
    ("auto_compact", None, "250000", "Cut the session by itself once its context reaches this many tokens."),
    ("auto_clear", None, "shadow", "Score after each reply whether clearing would pay; only logs, never clears."),
    ("cut_advisor", "suggest", "suggest", "Say once when a cut would pay back; never cuts."),
    ("expiry_guard", "auto", "auto", "Cut an idle session while its prompt cache is still warm."),
    ("context_nudge", "30", "30", "Say once when the context passes this percent of the window."),
)
USAGE_PLANS = ("min", "max")


def _up_wanted(plan):
    """[(key, value)] in apply order for a plan."""
    i = 1 if plan == "min" else 2
    return [(m[0], m[i]) for m in USAGE_PLAN_MEMBERS if m[i] is not None]


def _up_available(key):
    spec = SETTINGS.get(key)
    return bool(spec) and not spec.get("orphaned")


def _up_same(key, a, b):
    if key == "auto_compact":
        try:
            import gt_compact
            return gt_compact.parse_setting(a) == gt_compact.parse_setting(b)
        except Exception:                        # noqa: BLE001
            pass
    return str(a).strip().lower() == str(b).strip().lower()


def _up_snapshot_path():
    return os.path.join(os.path.dirname(CONFIG), "golden-thread", "state", "usage-plan.json")


def _up_read_snapshot():
    try:
        with open(_up_snapshot_path(), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) and isinstance(d.get("was"), dict) else None
    except Exception:                            # noqa: BLE001
        return None


def _up_write_snapshot(snap):
    path = _up_snapshot_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(snap, fh, indent=2)
        fh.write("\n")


def _up_keys():
    """Every key a plan can change: the members and the seven the token profile sets."""
    keys = [m[0] for m in USAGE_PLAN_MEMBERS]
    for k in TOKEN_PROFILES["minimum"]:
        if k not in keys:
            keys.append(k)
    return keys


def _up_current(key):
    """What a member reads as now: the token profile by its own label, any other by the value as stored (a hand-edit
    may be a JSON number), else the effective value."""
    if key == "token_profile":
        return token_profile_state()["label"]
    raw = _load().get(key)
    return get(key) if raw is None else raw


def usage_plan_state():
    """-> {"stored", "label", "differs"}: the chosen plan and whether its settings still agree with it. One change
    turns the label into 'custom (based on max)'. token_profile is compared by its own label, not its stored name,
    so changing one of the seven it sets is seen. A member whose module is off is not compared."""
    stored = _load().get("usage_plan") or "off"
    if stored not in USAGE_PLANS:
        return {"stored": stored, "label": stored, "differs": []}
    differs = []
    for key, want in _up_wanted(stored):
        if not _up_available(key):
            continue
        now = _up_current(key)
        if not _up_same(key, now, want):
            differs.append((key, now, want))
    label = stored if not differs else "custom (based on %s)" % stored
    return {"stored": stored, "label": label, "differs": differs}


def _up_restore(was, only=None):
    """Put saved stored-values back directly (they were valid when saved); None removes the key."""
    d = _load()
    allowed = set(_up_keys())
    allowed.add("usage_plan")
    for k, v in was.items():
        if k not in allowed:
            continue
        if only is not None and k not in only:
            continue
        if v is None:
            d.pop(k, None)
        else:
            d[k] = v
    _save(d)


def _up_restore_model_profile(snap):
    """model_profile lives in install-choices.json (token_profile minimum writes it through the policy), so the
    vault-config snapshot cannot put it back: restore the value read when the plan was first applied."""
    was = snap.get("model_profile")
    if was and get("model_profile") != was:
        rc = set_value("model_profile", was)
        if rc:
            print("usage_plan: could not put model_profile back to %s (exit %d); set it yourself with "
                  "gt_settings.py set model_profile %s" % (was, rc, was))


def _set_usage_plan(value):
    """`set usage_plan <value>`: min/max save the current values once, write the group in order, print what changed;
    off puts everything back; custom records the choice and writes nothing. A setting that cannot be written
    stops the run and is named; the choice is only recorded when every available member is in place."""
    d = _load()
    if not d.get("vault_path"):
        print("refusing to write %s: it has no vault_path. Run /gt:gt-init first." % CONFIG)
        return 2
    was_plan = d.get("usage_plan") or "off"
    if value == "custom":
        d["usage_plan"] = "custom"
        _save(d)
        print("usage_plan: %s -> custom" % was_plan)
        return 0
    snap = _up_read_snapshot()
    if value == "off":
        if snap:
            _up_restore(snap["was"])
            _up_restore_model_profile(snap)
            try:
                os.remove(_up_snapshot_path())
            except OSError:
                pass
        d = _load()
        d.pop("usage_plan", None)
        _save(d)
        print("usage_plan: %s -> off%s" % (was_plan, "  (the values from before the plan are back)" if snap
                                           else "  (no plan had been applied; nothing to put back)"))
        return 0
    stored = _load()
    if snap is None:
        snap = {"was": {k: stored.get(k) for k in _up_keys() + ["usage_plan"]}, "skipped": [], "plan": value,
                "model_profile": get("model_profile")}
    if value == "min" and was_plan == "max":
        stays = dict(_up_wanted("min"))
        leaving = [k for k, _ in _up_wanted("max") if k not in stays]
        tp_keys = [k for k in TOKEN_PROFILES["minimum"] if "token_profile" in leaving and k not in stays]
        watched = leaving + [k for k in tp_keys if k not in leaving]
        shown = lambda k: get(k) if k == "token_profile" else _up_current(k)   # the profile by its name, not its label
        before = {k: shown(k) for k in watched}
        _up_restore(snap["was"], only=set(leaving))
        _up_restore(snap["was"], only=set(tp_keys))
        if "token_profile" in leaving:
            _up_restore_model_profile(snap)
        moved = ["%s %s -> %s" % (k, before[k], shown(k)) for k in watched if not _up_same(k, before[k], shown(k))]
        if moved:
            print("usage_plan: min does not set these, so they are put back to what they were before any plan: "
                  + " · ".join(moved))
    snap["plan"] = value
    _up_write_snapshot(snap)          # before anything is written, so a plan that stops partway can still be undone
    skipped = []
    for key, want in _up_wanted(value):
        if not _up_available(key):
            skipped.append(key)
            continue
        if key == "token_profile":
            if token_profile_state()["label"] != want:
                rc = _set_token_profile(want)
            else:
                rc = 0
        elif _up_same(key, get(key), want) and _load().get(key) is not None:
            continue
        elif key == "farm_first":
            # set_value would read `farm_first yes` as `farming first` (0.23.0) and also write farming, farm_ladder,
            # farm_share and commit_local_review: members the plan lists on their own (or skips when their module is
            # off) and the snapshot does not hold, so `usage_plan off` could not put them back. Write only this one.
            d = _load()
            d[key] = want
            _save(d)
            rc = 0
        else:
            rc = set_value(key, want)
        if rc:
            print("usage_plan %s stopped at %s (exit %d); the plan was not recorded. `set usage_plan off` puts back "
                  "what it had already changed." % (value, key, rc))
            return rc
    snap["plan"], snap["skipped"] = value, skipped
    snap["applied"] = {k: v for k, v in _up_wanted(value) if k not in skipped}
    _up_write_snapshot(snap)
    d = _load()
    d["usage_plan"] = value
    _save(d)
    print("usage_plan: %s -> %s" % (was_plan, value))
    for line in usage_plan_table(snap):
        print(line)
    return 0


def usage_plan_table(snap=None):
    """The change table: setting | was | now | default | what it does | undo, from the saved snapshot. A member the
    user has since changed by hand is marked. 'no plan applied' when there is no snapshot."""
    snap = snap if snap is not None else _up_read_snapshot()
    if not snap:
        return ["no plan applied"]
    plan = snap.get("plan")
    wanted = dict(_up_wanted(plan)) if plan in USAGE_PLANS else {}
    rows = [("setting", "was", "now", "default", "what it does", "undo")]
    for key, lo, hi, what in USAGE_PLAN_MEMBERS:
        if key not in wanted and key not in snap.get("skipped", []):
            continue
        if key in snap.get("skipped", []):
            rows.append((key, "-", "skipped (its module is off)", "-", what, "-"))
            continue
        was = snap["was"].get(key)
        spec = SETTINGS.get(key) or {}
        now = _up_current(key)
        mark = "" if _up_same(key, now, wanted[key]) else "  (you changed it to %s since)" % now
        rows.append((key, "not stored" if was is None else str(was), wanted[key] + mark, str(spec.get("default", "-")),
                     what, "gt_settings.py set %s %s" % (key, was) if was is not None
                     else "usage_plan off (removes it)"))
        if key == "token_profile":                       # the settings the profile sets underneath
            for sub, sub_want in TOKEN_PROFILES[wanted[key]].items():
                sub_was = snap.get("model_profile") if sub == "model_profile" else snap["was"].get(sub)
                sub_now = _up_current(sub)
                sub_mark = "" if _up_same(sub, sub_now, sub_want) else "  (you changed it to %s since)" % sub_now
                rows.append(("  " + sub, "not stored" if sub_was is None else str(sub_was), sub_want + sub_mark,
                             str((SETTINGS.get(sub) or {}).get("default", "-")), "Part of token_profile %s." % wanted[key],
                             "gt_settings.py set %s %s" % (sub, sub_was) if sub_was is not None
                             else "usage_plan off (removes it)"))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]) - 2)]
    out = []
    for r in rows:
        out.append("  " + " | ".join(r[i].ljust(widths[i]) for i in range(len(widths))) + " | " + r[4] + " | " + r[5])
    out.insert(1, "  " + "-" * 40)
    out.append("  Put everything back: gt_settings.py set usage_plan off   (or /gt-usage:usage-plan off)")
    return out


def usage_plan_doc_table():
    """The min/max table of the token-savings help, generated from USAGE_PLAN_MEMBERS so the page cannot drift."""
    rows = ["| Setting | Default | `min` | `max` | What it does |", "|---|---|---|---|---|"]
    for key, lo, hi, what in USAGE_PLAN_MEMBERS:
        spec = SETTINGS.get(key) or {}
        default = spec.get("default", "off")           # the farm module's two are off by default
        rows.append("| `%s` | `%s` | %s | %s | %s |" % (key, default, "`%s`" % lo if lo else "unchanged",
                                                       "`%s`" % hi if hi else "unchanged", what))
    return rows


def usage_plan_show():
    """Every member with its value now, its default, what it does, and the exact on and off commands."""
    st = usage_plan_state()
    out = ["Usage plan: %s" % st["label"], "  off = nothing applied · min = the safe few · max = all of them · "
           "custom = yours", ""]
    for key, lo, hi, what in USAGE_PLAN_MEMBERS:
        spec = SETTINGS.get(key)
        tag = ("min+max" if lo and hi else "max" if hi else "min") if lo or hi else ""
        if not spec or spec.get("orphaned"):
            out.append("  %-14s (its module is off; the plan skips it)  %s" % (key, what))
            continue
        out.append("  %-14s now %-10s default %-10s %-8s %s" % (key, get(key), spec["default"], tag, what))
        out.append("  %-14s on: gt_settings.py set %s %s    off: gt_settings.py set %s %s" % (
            "", key, hi or lo, key, spec["default"]))
    return out


def usage_plan_lines():
    st = usage_plan_state()
    if st["stored"] == "off":
        return []
    out = ["Usage plan: %s   (change it with: set usage_plan off|min|max; what it changed: gt_settings.py usage-plan changes)"
           % st["label"]]
    if st["differs"]:
        out.append("  " + " · ".join("%s is %s (%s sets %s)" % (k, now, st["stored"], want) for k, now, want in st["differs"]))
    return out


def _set_token_profile(value):
    """`set token_profile <value>`: write the seven settings of the profile, then record the choice.
    manual writes nothing else. A setting that cannot be changed stops the run and is named; the
    choice is only recorded when all seven are in place."""
    d = _load()
    if not d.get("vault_path"):
        print("refusing to write %s: it has no vault_path. Run /gt:gt-init first." % CONFIG)
        return 2
    was = d.get("token_profile") or "not set"    # the stored choice: get() answers the default
    mapping = TOKEN_PROFILES.get(value)
    # GT_TOKEN_PROFILE_KEEP (install.sh only, fix B2): settings the installer KEPT for a profile
    # nobody chose; left as they are, so the label honestly reads 'manual (based on ...)'.
    keep = {k.strip() for k in os.environ.get("GT_TOKEN_PROFILE_KEEP", "").split(",") if k.strip()}
    if mapping:
        for key, want in mapping.items():
            if key in keep or get(key) == want:
                continue
            rc = set_value(key, want)
            if rc:
                print("token_profile %s stopped at %s (exit %d); the profile was not recorded." % (value, key, rc))
                return rc
        if value == "standard":
            try:                                 # the stored calibration verdicts, if there are any
                import gt_models_page
                gt_models_page.cmd_apply_calibration([])
            except Exception as e:               # noqa: BLE001
                print("  (stored calibration verdicts not applied: %s)" % type(e).__name__)
    d = _load()
    d["token_profile"] = value
    _save(d)
    print("token_profile: %s -> %s" % (was, value))
    return 0


def get_from(cfg, name):
    """The effective on/off of a paranoid key in a given config dict."""
    import gt_paranoid as gp
    return "on" if gp.effective(name, cfg) else "off"


def _farm_first_note(value):
    """farm_first suggest or yes (0.21.4): with no local engine configured, say how to get one; with
    engines in the table, say that an uncalibrated one gets no automatic work. Information only -- it
    never fails and changes nothing."""
    try:
        import gt_farm_link
        lib = gt_farm_link.farm_module()
        if lib is None:
            print("  note: the gt-farm module is not installed, so there is nothing to offer yet. Install it "
                  "(install.sh --with farm), then set up a local engine: python3 gt_farm_engine.py install "
                  "NAME --model FILE --port N. The guide is FARM-LOCAL-ENGINES.md.")
            return
        engines = lib.table_engines(None, lib.fs.vault_path())
        if not engines:
            print("  note: no local engine is configured. To get one: python3 gt_farm_engine.py install NAME "
                  "--model FILE --port N (see FARM-LOCAL-ENGINES.md), add its row to your farm_services "
                  "table (local: yes), then calibrate it: python3 gt_farm_calibrate.py NAME.")
            return
        print("  note: %d local engine(s) in the service table. An engine whose model has no calibration "
              "gets no automatic work; measure it with python3 gt_farm_calibrate.py --new, and see what is "
              "calibrated with python3 gt_farm_calibrate.py --status." % len(engines))
    except Exception:                                       # noqa: BLE001 - a note, never a failure
        return


def _voice_switch(name, value):
    """voice_prompting / voice_auto_submit / voice_key (0.22.0, phase 83): apply the files before the
    value is recorded. -> None to go on and record it, or an exit code to stop (nothing recorded)."""
    cur = {n: get(n) for n in ("voice_prompting", "voice_auto_submit", "voice_key")}
    new = dict(cur, **{name: value})
    if name != "voice_prompting" and new["voice_prompting"] == "off":
        return None                                  # voice is off: only remember the choice
    import gt_voice
    rc, lines = gt_voice.apply(new["voice_prompting"], new["voice_auto_submit"] == "on",
                               new["voice_key"])
    for line in lines:
        print(line)
    return rc or None


def _mc_remote_confirm():
    """mc_remote on (0.23.0, D2): one fresh factor from gt unlock's confirm_action ("mc_remote_on"), asked from a
    person's terminal; the authority words the prompt. -> None when confirmed, else an exit code (refusal printed).
    Asked whatever unlock's on/off state: with no authority, no factor or a no, nothing is recorded. gt unlock's
    test switches (GT_UNLOCK_*) are dropped first unless HOME is a throwaway test home (gt_anchor's rule, the
    bridge's): they could point the confirmation at another authority."""
    try:
        import gt_anchor
        gt_anchor.scrub_unlock_test_env()
        import gt_unlock_client as cl
        res = cl.confirm("mc_remote_on", {}, answer=cl.tty_answer)
    except Exception as e:                       # noqa: BLE001 -- unknown means refuse
        res = {"confirmed": False, "code": "error", "message": type(e).__name__}
    if isinstance(res, dict) and res.get("confirmed") is True:
        return None
    print("refused: mc_remote on needs a person at a terminal and a fresh Touch ID (gt unlock): %s. Nothing was "
          "changed.\n  Run it yourself in a terminal: python3 %s set mc_remote on"
          % ((res or {}).get("message") or (res or {}).get("code") or "not confirmed", os.path.abspath(__file__)))
    return 1


def set_value(name, value, force=False):
    spec = SETTINGS.get(name) or _gate_instance(name)
    if not spec:
        print("unknown setting: %s" % name)
        print("known: %s" % ", ".join(SETTINGS))
        return 2
    # paths keep their case (0.20.3): lowercasing a repo path breaks it on a case-sensitive disk
    value = (value or "").strip() if name in ("push_fingerprint_repos",) + CASE_KEPT \
        else (value or "").strip().lower()
    if name == "persona":
        if value == "none":
            value = ""
        value = ",".join(_persona_names(value))
        unknown = _persona_unknown(value)
        if unknown:
            import gt_persona
            print("invalid value %r for persona: unknown %s" % (value, ", ".join(unknown)))
            print("valid: %s" % (", ".join(gt_persona.valid_names()) or "(none installed)"))
            return 2
    if name == "persona_primary" and value == "none":
        value = ""
    if name in ("model_proxy_url", "main_model", "farm_lotr_route") and value.lower() == "none":
        value = ""
    if name == "ui_session_model":              # case is kept for a local alias; the words around it are not
        low = value.lower()
        value = "" if low == "none" else low if low in ("haiku", "sonnet", "opus", "ask") \
            else "local:" + value[6:] if low.startswith("local:") else value
    if name == "farm_first" and value == "yes":      # 0.23.0: the word the injected rule line uses
        return _set_farming("first", was_alias=True)
    if name == "phone_approves" and value not in spec["values"]:
        print("refused: phone_approves takes only 'unlock'. Approving more than a plain unlock from the phone needs the "
              "broker to derive the exact action being approved: a later v23 job. Nothing wider is built, and no "
              "setting turns it on.")
        return 2
    bad = (not _freeform_ok(name, value)) if spec["values"] is None \
        else (value not in spec["values"])
    if bad:
        # a source URL may carry a password the user typed: never echo it back
        print("invalid value %r for %s" % ("<hidden>" if name == "gt_release_source" else value, name))
        print("valid: %s" % (spec["validate"] if spec["values"] is None
                             else " | ".join(spec["values"])))
        return 2
    if name in METER_SETTING_KEYS:
        stem, colour = name.rsplit("_", 1)
        other_colour = "red" if colour == "yellow" else "yellow"
        other_name = stem + "_" + other_colour
        raw_other = _load().get(other_name)
        other_default = _meter_defaults(stem[len("meter_"):])[other_colour]
        other = raw_other.strip() if isinstance(raw_other, str) else other_default
        if not _whole(other, 1, 100):
            other = other_default
        yellow = value if colour == "yellow" else other
        red = value if colour == "red" else other
        if int(yellow) >= int(red):
            print("invalid value %r for %s: yellow must be below red" % (value, name))
            return 2
    if name in PHONE_PARTS and value == "on" and _load().get("phone_setup") == "off":
        print("refused: the phone setup is turned off in this install (phone_setup). Turn it on first, at a terminal: "
              "gt_settings.py set phone_setup on")
        return 1
    locked = _terminal_only_refusal(name, value)
    if locked:
        print(locked)
        return 1
    risk = _risk_ack_gate(name, value)
    if risk:
        print(risk)
        return 1
    if name == "paranoid" or name.startswith("paranoid."):
        return _set_paranoid(name, value)
    if name == "testing_profile":
        # state lives in gt_testing_profile's own record, not vault-config.json; on/off act on the
        # current project with the defaults (no sandbox, no expiry) -- `testing on ...` takes options
        import gt_testing_profile
        return gt_testing_profile.main([value])
    if name == "token_profile":
        return _set_token_profile(value)
    if name == "usage_plan":
        return _set_usage_plan(value)
    if name == "farming":
        return _set_farming(value)
    if name == "model_profile":
        was = get(name)
        import gt_models_page
        rc = gt_models_page.set_profile(value)
        if rc == 0 and was != value:
            print("%s: %s -> %s" % (name, was, value))
        return rc
    if name in ("cut_kind", "cut_handoff"):
        # 0.22.0: a clear that carries nothing over discards the session; refused either way round
        d = _load()
        kind = value if name == "cut_kind" else str(d.get("cut_kind") or "compact").strip().lower()
        mode = value if name == "cut_handoff" else str(d.get("cut_handoff") or "facts").strip().lower()
        if kind in ("clear", "continue") and mode == "none":
            other = "cut_handoff none" if name == "cut_kind" else "cut_kind %s" % kind
            print("refused: %s %s with %s would clear the session and carry nothing over. Nothing was "
                  "changed. Set cut_handoff to handoff or facts, or cut_kind to compact, first."
                  % (name, value, other))
            return 1
    if name == "auto_clear" and value == "on":
        # 0.22.0 (phase 143): live clearing only after the shadow log has proved the rule on this person's sessions,
        # on the model the score was measured on, and only after the typed word at a terminal (same pattern as relax)
        try:
            import gt_auto_clear
            ok, why = gt_auto_clear.eligibility(model=gt_auto_clear.latest_model())
            models = gt_auto_clear.scored_models()
        except Exception as e:                   # noqa: BLE001 -- unknown means refuse
            ok, why, models = False, "could not read the shadow score (%s)" % type(e).__name__, []
        if not ok:
            print("refused: auto_clear on is not allowed yet: %s Nothing was changed." % why)
            return 1
        if not gt_auto_clear.confirm_on(models):
            print("refused: auto_clear on was not confirmed. Nothing was changed.")
            return 1
    if name == "parallel_max":
        refuse, msg = check_against_machine(value, force=force)
        if refuse:
            print("invalid value %r for parallel_max" % value)
            print("  " + msg)
            return 2
        if msg:
            print("  " + msg)
    if name in ("sandbox_mode", "sandbox_vault_reads", "vault_mcp"):
        # Sandbox mode with vault reads denied and vault_mcp off leaves NO way into the vault (fix
        # B4, 0.21.4): refused, before anything is asked or written. vault_mcp off stays the
        # person's choice -- gt does not force it on -- so the refusal names the ways out.
        try:
            import gt_sandbox
            d = _load()
            pick = lambda k, dflt: (value if name == k else
                                    (str(d.get(k) or dflt).strip().lower()))
            why = gt_sandbox.unreachable_why(pick("sandbox_mode", "off"),
                                             pick("sandbox_vault_reads", "deny"),
                                             pick("vault_mcp", "auto"))
        except Exception:                        # noqa: BLE001 - _sandbox_switch reports it
            why = None
        if why:
            print("refused: %s %s: %s. Nothing was changed and no code was asked for."
                  % (name, value, why))
            return 1
    if name in ("sandbox_mode", "sandbox_vault_reads"):
        # A sandbox that cannot run here is refused BEFORE gt unlock asks for codes (0.20.1,
        # finding M6: the bwrap check came after two TOTP codes, and suggested a --force this
        # command does not take). First the cheap check, which names what is missing and the
        # distro's install command and also covers a change to the reads setting while sandbox
        # mode is on; nothing is asked of anyone before it.
        missing = _sandbox_prereqs_missing(name, value)
        if missing:
            print(missing)
            return 1
    if name == "sandbox_mode" and value == "on":
        # Then the strict one: gt_sandbox.preflight really RUNS bwrap and socat, which catches
        # what a PATH lookup cannot (Ubuntu 24.04's AppArmor "uid map: Permission denied").
        # It runs second so that the answer of the cheap check never depends on the host.
        try:
            import gt_sandbox
            gt_sandbox.preflight()
        except ImportError:
            pass
        except gt_sandbox.SandboxError as e:
            print("refused: %s Nothing was changed and no code was asked for." % e)
            return 1
    # `unlock` itself is not gated here: `gt_unlock.py policy enable|disable` asks the
    # authority for K FRESH factors (step-up + K, ignoring any grant), which is stricter than
    # this gate -- asking both made one command need codes from two 30 s windows (M6).
    # `mc_remote` on (0.23.0, D2) asks gt unlock's confirm_action for ONE fresh factor whatever unlock's state (below),
    # which is stricter than these two gates; off only tightens.
    if name == "mc_remote":
        if value == "on":
            rc = _mc_remote_confirm()
            if rc is not None:
                return rc
    elif (name in SECURITY_KEYS or (spec.get("gate") and value == "off")) and name not in ("unlock",) \
            and not _lowers(name, value):
        refusal = _unlock_gate(name)
        if refusal:
            print("refused: changing %s needs a fresh confirmation (gt unlock): %s"
                  % (name, refusal))
            return 1
    if (name in SECURITY_KEYS or (spec.get("gate") and value == "off")) and name not in ("unlock",
                                                                                           "mc_remote"):
        refusal = _presence_gate(name, value)
        if refusal:
            print("refused: loosening %s needs a person at a terminal: %s\n  Run it yourself: python3 %s set %s %s"
                  % (name, refusal, os.path.abspath(__file__), name, value))
            return 1
    if spec.get("gate"):
        return _gate_switch(name, spec, value)
    if name == "agent_split" and value == "combined":
        # the lotr module registers the setting; core must not import lotr, so the reason is
        # duplicated here. Combined mode is only offered when the user chose the insecure level.
        try:
            import gt_lockdown
            level = gt_lockdown.current()
        except Exception:                        # noqa: BLE001
            level = "strict"
        if level != "insecure":
            print("refused: agent_split combined is only offered at the insecure lockdown level "
                  "(it is %s): the read/write split is what stops text in a read result "
                  "steering a write." % level.replace("-", " "))
            return 1
    if name in ("push_fingerprint", "commit_fingerprint"):
        # the guard does the work and reports it; the value is recorded only when it succeeded
        import subprocess
        guard = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "gt_push_guard.py" if name == "push_fingerprint" else "gt_sign.py")
        rc = subprocess.call([sys.executable, guard, value])
        if rc != 0:
            return rc
    if name == "unlock":
        import subprocess
        cli = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_unlock.py")
        return subprocess.call([sys.executable, cli, "policy",
                                "enable" if value == "on" else "disable"])
    if name == "lockdown":
        rc, value = _lockdown_rung(value)
        if rc is not None:
            return rc
    d = _load()
    if not d.get("vault_path"):
        # Refuse to create a config that would leave the hooks unable to find the
        # vault -- writing a partial file here would break enforcement, not extend it.
        print("refusing to write %s: it has no vault_path. Run /gt:gt-init first."
              % CONFIG)
        return 2
    was = get(name)
    if name in PHONE_FILE_SWITCHES and value == "off":
        _close_phone_files()
        d = _load()                              # it may have taken seconds: the file as it is now
    if name in ("voice_prompting", "voice_auto_submit", "voice_key"):
        rc = _voice_switch(name, value)      # 0.22.0: written before the value is recorded
        if rc is not None:
            return rc
    if name in ("sandbox_mode", "sandbox_vault_reads") and (was != value or name == "sandbox_mode"):
        rc = _sandbox_switch(name, value, dict(d, **{name: value}))
        if rc is not None:
            return rc
    if name == "lockdown":
        # the rules are written first; the value is recorded only when that succeeded
        try:
            import gt_lockdown
            rep = gt_lockdown.apply(value)
        except Exception as e:                   # noqa: BLE001
            print("refused: %s. Nothing was changed." % e)
            return 1
        for c in rep["changes"]:
            print("  " + c)
        if rep["changes"]:
            print("  settings.json backed up first; restart Claude Code for the change to apply")
    d[name] = value
    if name == "security_mode" and d.get("phone_setup") != "off" and d.get("phone_path") != "off":
        # owner ruling 2026-12-24: phone_protected follows security_mode again, so its stored key goes in the same
        # write. Never while the phone setup is off: the stored "off" stays there.
        d.pop("phone_protected", None)
    if name == "phone_setup" and value == "off":
        for part in PHONE_PARTS:                 # removing the phone setup forces every part of it off, in the same write
            d[part] = "off"
    _save(d)
    if name == "phone_setup" and value == "off":
        print("  phone_relay, phone_terminal_attach, phone_protected, ui_phone_forever and ui_phone_start are now off, and the phone chip and routes are gone")
    if name == "install_guard":
        # the trust-network download and install allow rules follow this setting (0.22.0): re-apply
        # the current level now, not at the next session start, so turning the guard off takes the
        # rules away at once
        try:
            import gt_lockdown
            rep = gt_lockdown.apply(gt_lockdown.current())
            for c in rep["changes"]:
                print("  " + c)
            if rep["changes"]:
                print("  settings.json backed up first; restart Claude Code for the change to apply")
        except Exception:                        # noqa: BLE001
            pass
    print("%s: %s -> %s" % (name, was, value))
    if name == "model_calibration_budget_preset" and value in BUDGET_PRESETS:
        return _apply_budget_preset(value)
    if name == "savings_preset":
        return _apply_savings_preset(value)
    if name == "agent_models" and was != value:
        # The stage agent definitions carry model and effort in their frontmatter (0.20.1), so
        # they follow the setting now, not at the next install. Only the agent files change.
        import subprocess
        mp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gt_model_policy.py")
        if os.path.isfile(mp):
            subprocess.call([sys.executable, mp, "apply", "--agents-only"])
    if name == "farm_first" and value != "off":
        _farm_first_note(value)
    if name == "auto_compact":
        pn = auto_compact_percent_note(value)
        if pn:
            print("  note: " + pn)
    if spec.get("orphaned"):
        print("  note: the %s module is off, so this is kept but not in effect until "
              "install.sh --with %s" % (spec["module"], spec["module"]))
    return 0


# A setting for one session only (0.23.0, owner 2026-12-07). The list is closed: reply and note settings only, so
# no guard, approval or spending setting can be loosened for a session. gt_turn_notes.py repeats the list and the
# id pattern (it imports nothing from here on the per-turn path).
SESSION_SETTABLE = ("reply_length", "allowance_note", "allowance_note_threshold", "hints_as_choices",
                    "terminal_offer", "speak_results")
SESSION_ID_RE = r"[A-Za-z0-9][A-Za-z0-9-]{7,63}"
SESSION_KEEP_DAYS = 30
SESSION_MAX_BYTES = 4096


def _session_dir():
    return os.path.join(os.path.expanduser("~"), ".claude", "golden-thread", "state", "session-settings")


def _session_args(tokens):
    """The words after `set` or `get`, holding --session -> (the words before it, the session id or "", id given)."""
    i = tokens.index("--session")
    before = [x for x in tokens[:i] if x != "--force"]
    after = [x for x in tokens[i + 1:] if x != "--force"]
    if after:
        return before, after[0], True
    return before, (os.environ.get("CLAUDE_CODE_SESSION_ID") or "").strip(), False


def _session_id_problem(sid):
    """-> None when the id is usable, else the sentence that says why not."""
    if not sid:
        return ("--session needs a session id: none was given and CLAUDE_CODE_SESSION_ID is not set. "
                "Give one: --session <ID>")
    if re.fullmatch(SESSION_ID_RE, sid) is None:
        return ("the session id is not valid: it must be 8 to 64 letters, digits or hyphens and start with a "
                "letter or digit")
    return None


def _session_read(sid):
    """One session's own values, the closed list only. A plain file owned by this user, at most 4 KB, never
    through a link; anything else, or a broken file, is {}. Never raises."""
    try:
        import stat as _stat
        if re.fullmatch(SESSION_ID_RE, sid or "") is None:
            return {}
        path = os.path.join(_session_dir(), sid + ".json")
        if os.path.islink(path):
            return {}
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            st = os.fstat(fd)
            if not _stat.S_ISREG(st.st_mode) or st.st_size > SESSION_MAX_BYTES:
                return {}
            if hasattr(os, "getuid") and st.st_uid != os.getuid():
                return {}
            raw = os.read(fd, SESSION_MAX_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) > SESSION_MAX_BYTES:
            return {}
        d = json.loads(raw.decode("utf-8"))
        if not isinstance(d, dict):
            return {}
        return {k: v for k, v in d.items() if k in SESSION_SETTABLE and isinstance(v, str) and v.strip()}
    except Exception:                            # noqa: BLE001
        return {}


def _session_prune(folder):
    """Remove session files older than SESSION_KEEP_DAYS. Only names of the session pattern; a link is removed
    itself, never its target."""
    import stat as _stat
    import time as _time
    cutoff = _time.time() - SESSION_KEEP_DAYS * 86400
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for n in names:
        if re.fullmatch(SESSION_ID_RE + r"\.json", n) is None:
            continue
        p = os.path.join(folder, n)
        try:
            st = os.lstat(p)
            if not _stat.S_ISDIR(st.st_mode) and st.st_mtime < cutoff:
                os.unlink(p)
        except OSError:
            pass


def session_set(name, value, sid):
    """`set NAME VALUE --session [ID]`: the value holds for that session only. vault-config.json is not touched."""
    if name not in SESSION_SETTABLE:
        print("refused: %s cannot be set for one session. Only these can: %s. Nothing was changed."
              % (name, ", ".join(SESSION_SETTABLE)))
        return 2
    spec = SETTINGS.get(name)
    if not spec:
        print("unknown setting: %s" % name)
        return 2
    problem = _session_id_problem(sid)
    if problem:
        print("refused: %s. Nothing was changed." % problem)
        return 2
    value = (value or "").strip().lower()
    if value != "saved":
        bad = (not _freeform_ok(name, value)) if spec["values"] is None else (value not in spec["values"])
        if bad:
            print("invalid value %r for %s" % (value, name))
            print("valid: %s | saved" % (spec.get("validate") if spec["values"] is None
                                         else " | ".join(spec["values"])))
            return 2
    folder = _session_dir()
    path = os.path.join(folder, sid + ".json")
    cur = _session_read(sid)
    if value == "saved":
        cur.pop(name, None)
        if not os.path.lexists(path):
            print("%s: the saved value holds, for this session only (session %s)" % (name, sid))
            return 0
    else:
        cur[name] = value
    tmp = os.path.join(folder, ".%s.%d.tmp" % (sid, os.getpid()))
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        if os.path.islink(folder) or not os.path.isdir(folder):
            print("refused: %s is not a plain folder. Nothing was changed." % folder)
            return 1
        os.chmod(folder, 0o700)
        if not cur:
            os.unlink(path)                      # a link is removed itself, never its target
        else:
            if os.path.lexists(tmp):
                os.unlink(tmp)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                os.write(fd, json.dumps(cur, sort_keys=True).encode("utf-8"))
            finally:
                os.close(fd)
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)                # replaces a planted link; nothing is written through it
    except OSError as e:
        try:
            if os.path.lexists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        print("could not write the session setting (%s). Nothing was changed." % type(e).__name__)
        return 1
    _session_prune(folder)
    if value == "saved":
        print("%s: the saved value holds again, for this session only (session %s)" % (name, sid))
    else:
        print("%s: %s for this session only (session %s); the saved setting is unchanged" % (name, value, sid))
    return 0


def session_get(name, sid, given):
    """`get NAME --session [ID]`: the session's own value, else the saved one."""
    if given or sid:
        problem = _session_id_problem(sid)
        if problem:
            print("refused: %s." % problem)
            return 2
        v = _session_read(sid).get(name) if name in SESSION_SETTABLE else None
        if v is not None:
            print(v.strip().lower())
            return 0
    print(get(name) or "")
    return 0


def main():
    a = sys.argv[1:]
    if a[:2] == ["show", "farming"]:
        print("\n".join(farming_lines()))
        return 0
    if a[:1] == ["show"] and len(a) > 1 and a[1] != "--all":
        return show_one(a[1])
    if not a or a[0] in ("show", "list"):
        return show() if "--all" in a[1:] else show_essentials()
    if a[0] == "usage-plan":
        # the token-saving plan (0.22.1): `usage-plan [show|changes|off|min|max]`; the module's command calls this
        verb = a[1] if len(a) > 1 else "show"
        if verb in ("off", "min", "max", "custom"):
            return set_value("usage_plan", verb)
        if verb == "changes":
            print("\n".join(usage_plan_table()))
            return 0
        if verb == "show":
            print("\n".join(usage_plan_show()))
            return 0
        print("usage: gt_settings.py usage-plan [show|changes|off|min|max]")
        return 2
    if a[0] == "lotr":
        return lotr_view(check="--check" in a[1:])
    if a[0] == "security":
        return security_help() if "--full" in a[1:] else security_view()
    if a[0] == "explain" and len(a) > 1:
        return explain(a[1])
    if a[0] == "farm":
        # the local-engines view (0.21.4): the farm part of the Models and cost page, alone
        import gt_models_page
        return gt_models_page.cli(["farm"] + a[1:])
    if a[0] == "models":
        # the Models and cost page and its verbs (0.21.0): `models [set|reset|profile|apply-calibration]`
        import gt_models_page
        return gt_models_page.cli(a[1:])
    if a[0] == "voice":
        # the voice preflight (0.22.0, phase 83): `voice --check`, read-only
        import gt_voice
        return gt_voice.main(["check", get("voice_prompting"), get("voice_key")])
    if a[0] == "testing":
        # the set-and-forget testing profile (0.21.0, #40): `testing on|off|status|sweep [options]`
        import gt_testing_profile
        return gt_testing_profile.main(a[1:] or ["status"])
    if a[0] == "io":
        # the I/O brokers (0.21.0): `io show` | `io allow <folder>`
        import gt_io_policy
        return gt_io_policy.cli(a[1:], setter=set_value)
    if a[0] in ("set", "get") and "--session" in a[1:]:
        # one session only (0.23.0): `set NAME VALUE --session [ID]`, `get NAME --session [ID]`
        before, sid, given = _session_args(a[1:])
        if a[0] == "set":
            if len(before) < 2:
                print("usage: gt_settings.py set <name> <value> --session [ID]")
                return 2
            return session_set(before[0], before[1], sid)
        if len(before) < 1:
            print("usage: gt_settings.py get <name> --session [ID]")
            return 2
        return session_get(before[0], sid, given)
    if a[0] == "set" and len(a) > 2:
        force = "--force" in a
        rest = [x for x in a[1:] if x != "--force"]
        if len(rest) < 2:
            print("usage: gt_settings.py set <name> <value> [--force]")
            return 2
        return set_value(rest[0], rest[1], force=force)
    if a[0] == "get" and len(a) > 1:
        print(get(a[1]) or "")
        return 0
    if a[0] in ("detect-machine", "machine"):
        force = "--force" in a
        if "--write" in a or force:
            prof, changed = write_machine_profile(force=force)
            if prof is None:
                print("refusing to write %s: it has no vault_path. Run /gt:gt-init first."
                      % CONFIG)
                return 2
            print("parallel_profile %s: %d core(s), %.1f GB -> cpu_max %d, io_max %d"
                  % ("updated" if changed else "unchanged", prof.get("cores", 0),
                     prof.get("memory_gb", 0.0), prof["cpu_max"], prof["io_max"]))
            return 0
        prof = detect_machine()
        print(json.dumps(prof, indent=2))
        return 0
    if a[0] == "jobs":
        # The budget as a NUMBER, for shell scripts and for any project's own tooling:
        #   JOBS=$(gt_settings.py jobs 42 --io-bound)
        # Without this the two settings are only reachable from Python, and a bash
        # script's only option is to invent its own policy -- which is what the Core
        # rule core_parallel_when_beneficial is trying to stop happening in every repo.
        rest = [x for x in a[1:] if x not in ("--io-bound", "--io")]
        io_bound = len(rest) != len(a[1:])
        try:
            want = int(rest[0]) if rest else 10 ** 6
        except ValueError:
            print("usage: gt_settings.py jobs [<units>] [--io-bound]", file=sys.stderr)
            return 2
        print(parallel_jobs(want, io_bound=io_bound))
        return 0
    print("usage: gt_settings.py [show | get <name> [--session [ID]] | set <name> <value> [--session [ID]] | "
          "explain <name> | security | testing [on|off|status] | models [set|reset|profile|apply-calibration] | io [show | allow <folder>] | jobs [<units>] [--io-bound] | "
          "detect-machine [--write] [--force]]")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
