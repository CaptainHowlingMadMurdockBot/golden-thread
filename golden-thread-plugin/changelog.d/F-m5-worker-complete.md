- **Fixed: the M5 worker and chain now do what their docs say.** Five gaps found by an independent review are closed:
  - **A climb runs the next engine.** A unit's `ladder` lists engine ids (or engine models) from the active roles
    environment. The coder now runs on the rung the chain gives it, so `climb` moves to the next engine of the ladder.
    Before, `Worker.run` ignored the rung and a climb reran the same engine. A rung the coder role may not use for this
    job (not in the role, Claude not allowed, a hosted engine for a private unit) is refused, never swapped for another
    engine.
  - **Spend is real.** `farm_send_runner` used to report 0.0 every time. It now prices the engine's own usage (the
    prompt and completion token counts the farm prints) with the farm's own `usd_spent` function and the price table
    behind it, so there is no second price table. A local engine costs 0. A hosted engine with no price row, or with no
    token counts, reports its spend as unknown, never as 0. A reply that met the farm's findings contract (filed, so no
    raw copy is kept) is now read from the filed result's `## Returned` section instead of counting as a failed send.
    Money spent on an empty reply before a fall-through is added to the call's spend.
  - **Spend caps work.** `gt_job.py` read `max_spend`, but the plan field is `budget_usd` (gt_plan.py), so no cap ever
    applied. `run_unit` now passes `budget_usd` to the chain. A unit.json that names `max_spend`, or has no
    `budget_usd`, goes to the owner and runs nothing. Under a cap, the chain asks the worker before every engine call
    for the most that call can cost: the farm's price for every engine the call may fall through to, with the
    completion at the `--max-tokens` cap and the prompt counted at one token per UTF-8 byte of the unit's own text plus
    the chain's limits, which over-counts. A call that could pass the cap is not made (reserve before). After the call
    its real spend is added and the cap is checked again (settle after). An unknown cost or an unknown spend stops the
    unit, because a capped unit never runs on a guess.
  - **`accept_cmd` runs in the sandbox.** The scratch check used to run unit.json's `accept_cmd` as you, with your full
    environment and network. Its only protection was file modes. It now runs through `gt_sandbox_launch` write mode:
    a scratch folder holding a copy of the draft, an empty environment (a fixed PATH, LANG, HOME and TMPDIR set to the
    scratch folder), no network, writes only inside the scratch folder, and the process group killed when the 120 s
    limit runs out. On macOS that is seatbelt and on Linux bwrap. Where neither can run (Windows today, or a Linux
    without usable bwrap), the command is not run and the check fails with `accept_cmd not run: no usable scratch
    sandbox`.
  - **Review holes closed.** The viability reviewer, like the acceptance reviewer, can no longer be an engine that
    made a draft of the unit. A chain with no `accept` step is refused by `gt_plan.py validate` (`P_CHAIN_ACCEPT`) and by
    the chain itself, and a chain that ends on a pass no accept step checked ends with the owner. Engine output reaches
    a reviewer only as quoted data: a fixed line saying it is untrusted, then the text as one JSON string between two
    fixed `--- GT UNTRUSTED DATA ---` lines, so the text cannot close its own frame.
  - **Jobs can run again.** An answered unit job used to fail with an illegal `planning -> planning` transition. It now
    runs with the owner's answer added to the brief. The card it answered and the answer move to `history/<n>/`, so a
    run that needs the owner again waits for a new answer. `gt_job.py rerun ID` runs a done or failed job again after
    moving its result, card and answer to `history/<n>/`. A second answer, or a new result, also moves the old one
    there. Nothing is overwritten.
  - **Known limits.** The `accept_cmd` sandbox reads the system's libraries and tools, as the launcher's write mode
    allows, but not your home folder. The scratch folder holds only the draft, not a copy of a project tree. The
    prompt-token bound used for the reserve is an over-count, not a measurement. Token counts are read from the farm's
    printed lines, so a farm whose output changes shape reports an unknown spend, which stops a unit. The worker still
    runs every unit's maker under the `coder` role, whatever role the plan gives the unit. Nothing here was run against a
    hosted engine. The farm still refuses every hosted row, so no money can move yet.
