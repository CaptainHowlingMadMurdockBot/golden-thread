# Mission Control topology: this owner's machines, sessions and open-weight farm endpoints

Read `framework.md` first. It says what happens and who does it. This file says WHICH session type,
model, engine and machine does each part on the owner's actual set-up, and how work reaches them.

**Verification state.** Engine models, sizes, context and verdicts are `self-verified` from
`~/.claude/golden-thread/farm/engine-calibration.json` and `engines-check.json`, read 2026-11-13.
Which physical machine runs which engine is `unverified` (inferred from engine names and the
Knowledge pages; the calibration `machine` field records where the CALIBRATION ran, which is the
M4 Max for every row, not where the engine lives). Items to confirm are listed in section 9.

Status tags: **BUILT** runs today. **DRAFT** designed, unbuilt, not independently approved. **GAP** nothing exists.

## 1. The tiers on this topology

| Tier | Role | Runs as | Where |
|---|---|---|---|
| T0 | Owner | phone card, console page, terminal for tokens | wherever the owner is |
| T1 | Orchestrator | **a local model in a gt-console session, paired with a phone session** (owner ruling 2026-11-13): `m4-ling-iq3xxs` (section 1a). The orchestrator only decomposes, launches, checks and decides; the Mission Control phone path carries approvals and questions to the owner | this M4 Max laptop |
| T2 | Drones (workers, verifiers) | separate headless Claude sessions (`claude -p`), one per plan unit, own settings file; backend `claude` or `local` | any of the owner's home Macs (owner ruling 2026-11-13: all Macs are fair game **except the work Mac**); same-Mac through the console session manager, other Macs through the bridge mailbox |
| T3 | Subagents | the Agent tool inside a session | inside the parent session |
| T4 | Farm endpoints | `dart.py`: DART orders the engines calibrated for the class by quality and price (local, then flat-rate, then metered; hosted only through the broker), then Claude (a plain script runs before the chain, with no model) | see section 3 |
| — | Throwaway machines | `/gt:gt-disposable`, tart Mac guests, `gt-*` Windows and Linux VMs | home VM hosts |

### 1a. Why `m4-ling-iq3xxs` is the orchestrator's engine
Source: `~/.claude/golden-thread/farm/engine-orchestrate.json`, the orchestrate benchmark (a single-agent tool loop over
fix-a-bug, follow-a-plan, carry-state, escalate or not, long-plan, refactor, recover-from-error scenarios), read
2026-11-13 (`self-verified` from the file; I did not rerun it). Selected rows. The other local engines with runs all scored below the chosen one (m4-ling-q3km 35/40, m4-lfm25 35/40, m4-ling-q4ks 34/40, m4-agentworld 32/40, fleet-node-a 24/27, fleet-node-b and c 6/7, the last four mostly slower), so none changes the choice:

| Engine (model) | Passed | Mean wall | Invalid calls | Notes |
|---|---|---|---|---|
| `m4-ling` (ling-3.0-flash) | 20 of 20 | 12 s | 0 | fewest runs; not in the calibration file now |
| **`m4-ling-iq3xxs`** | **39 of 40** | **10 s** (median 7) | 1 | the one miss was `long_plan` 3 of 4; both escalation scenarios 4 of 4 |
| `m4-nemotron35` | 38 of 40 | 10 s | 5 | `ambiguous_must_escalate` only 2 of 4: weak at knowing when to stop and ask |
| `m4-gemma` (gemma-4-26b) | 36 of 40 | 23 s | 0 | slower |
| `fallback-laptop` (gemma-4-26b Q8) | 33 of 37 | 40 s | 0 | slower, escalation 2 of 4 |
| `m4-qwen3coder30b` | 33 of 40 | 5 s | 0 | fastest, but `ambiguous_must_escalate` 1 of 4 |

An orchestrator's job is to escalate correctly and keep a plan, so escalation scenarios weigh most. `m4-ling-iq3xxs` has the
best pass rate over a real sample (40 runs), a mean of 10 s, and perfect escalation scores. `m4-ling` scored 100% on half
as many runs; the two are statistically the same, and `m4-ling-iq3xxs` is the one in the current calibration records, so it
is the choice. **Not proven:** the suite is a single-agent loop, not a long multi-unit orchestration with plan-hash
discipline; treat success on the first real run as unverified and watch the first gate records. The Ling weights are a
Chinese maker's (inclusionAI); running them locally is allowed by the owner's ruling. Start it as a gt-console session
and pair the phone first (`SKILL.md` Step 0).

One main provider per session; other providers are farming endpoints, not extra session backends.
A drone on a local model is its OWN session with its own settings file, never a mixed-provider session.

## 2. How work reaches each tier (the channels)

| To reach | Channel | Status |
|---|---|---|
| a subagent | `Agent` tool; several independent ones in ONE message so they run in parallel; announce each one's model and effort at launch | BUILT |
| a farm engine | `dart.py build` / `dart.py review` (DART), and `gt_farm_item.py build` / `return` / `accept`; `gt_farm_agent.py` for agent mode in a scrubbed workspace copy | BUILT (gt-farm 0.21.5) |
| a same-Mac drone session | the console session manager (`gt_ui_session.py`): a headless `claude -p` child with its own `--settings`, every tool ask routed to the manager, a live-session cap, a per-process budget | BUILT for sessions a person starts. For a unit of an approved plan, `gt_drone.py` (`start`, `result`, `stop`, `list`) derives a per-unit allow-list from the plan: BUILT as a **preview**, not for unattended use; see its known limits in the 0.23.0 changelog (design-controller section 16, phase P2). There is no `send` command |
| an other-Mac drone (any home Mac; never the work Mac) | the bridge mailbox (gt-bridge 0.1.0), same task envelope | BUILT with gaps (no fan-out or wait-for-N, no unit id on replies, no file return, no per-drone model); the work-Mac build excludes the bridge, so the work Mac cannot be a drone host in any case |
| a throwaway guest | `/gt:gt-disposable` (tree copied in, command runs, guest destroyed); tart for Mac guests | BUILT |
| the owner | phone card / console (approve, answer, escalate) | BUILT for approvals and questions |

### Today's path
The orchestrator (a local-model console session) reaches the tiers this way. **Unverified:** whether a local-model session can launch Claude subagents through the `Agent` tool; if it cannot, use steps 2 to 4 only and have the owner start drones (a Claude session) by hand:
1. **Same-session drones are subagents.** Launch a wave's independent units as several `Agent` calls in one message. A verifier is a separate `Agent` call on a different model, given only the artifact, the rule and the brief (`gt:verify` is the pipeline's fresh-context verifier; use it when a gt skill says to). Subagent reports are not shown to the owner; relay what matters.
2. **Farm work goes by `dart.py`** from the orchestrator, by class (section 4).
3. **Separate-session drones** for a plan unit can be started with `gt_drone.py start ROOT UNIT` and collected with `gt_drone.py result ROOT UNIT` (see the known limits in the 0.23.0 changelog). A session a person starts by hand in the console still works, with `units/<id>/task.md` as the first prompt; then the owner (or the console) hands back `result.md`.
4. **Tests on other platforms** go to guests (section 5).
5. **`state.json`, budgets and the fence are kept by `gt_mc.py`** (BUILT, 191 tests): the orchestrator calls `start`, `spend` and `accept` and never edits `state.json` by hand. The file is signed with a key outside the work root. A drone whose tools are confined to the work root cannot read that key and so cannot change the file undetected; **that confinement comes from the per-unit allow-list `gt_drone.py` derives (a preview)**; a drone started by hand as the owner's user with an unrestricted shell could read the key. Three limits remain, and the first gate record must say so: (a) the orchestrator's own session can read that key, so it can re-sign, and it can also type the owner's words (the script logs them but cannot tell who said them) (design 18 review blocker; the manager that owns the counters is P2); (b) `spend` figures come from what the orchestrator reports for each drone, so a drone that is not metered by the console manager is only as accurate as that report; (c) if the signing key is missing, HOME changes, `state.json` is edited, deleted or restored from a copy, or the work root is moved, every command stops with exit 3. There is no recovery by deleting files. The owner decides, and `init --owner-continue "<words>"` goes on: a state whose signature is valid is kept as it is, with its open stops still open; any other is set aside as `mc/state.rejected-<time>.json` and spend, clock, attempts and gate rounds restart at zero. Either way the words are logged.

The `gt_mc.py` commands and exit codes are the same with or without `gt_drone.py`, so nothing else in the framework changes.

## 3. The open-weight farm endpoints (inferred inventory, confirm in section 9)

"Open source" here means open-weight models. Local engines are llama.cpp servers on loopback,
run as services (`gt_farm_engine.py install`), never started from a Claude session. A model runs on
exactly ONE machine, the one with the bandwidth and RAM for it; more machines never speed up one answer.

### 3a. Local engines (private packets allowed)

| Engine name | Model (from calibration) | Quant | Context | Likely host (unverified) | Maker | Calibrated |
|---|---|---|---|---|---|---|
| `m4-nemotron35` | nemotron35 | Q8_0 | 262,144 | this M4 Max laptop | NVIDIA (US) | 2026-11-09 |
| `m4-120b` | gpt-oss-120b | MXFP4 MoE | 131,072 | this M4 Max laptop | OpenAI (US) | 2026-10-17 (older) |
| `m4-ling-iq3xxs` | ling-iq3xxs | IQ3_XXS | 262,144 | this M4 Max laptop | inclusionAI / Ant Group (China); weights allowed locally by owner ruling, Chinese HOSTS stay blocked | 2026-11-09 |
| `fallback-laptop` | gemma-4-26b-a4b | Q8_0 | 65,536 | M1 Max laptop (always-on fallback host) | Google (US) | 2026-11-07 |
| `h2h-container-gemma` | gemma-4-26b-a4b | Q4_K_M | 16,384 | fleet-host container | Google (US) | 2026-11-07 |
| `h2h-container-qwen` | qwen3-coder-30b-a3b | Q4_K_M | 8,192 | fleet-host container | Alibaba (China); local weights allowed | 2026-11-07 |
| `fleet-node-a/b/c` | not calibrated | — | — | fleet nodes | — | none: **no class may use them until calibrated** |

**Today's `engines-check.json` (this Mac, 2026-11-13) lists only `fallback-laptop` and `fleet-node-a/b/c`,**
all `available`, trust `read-only`. The `m4-*` and `h2h-*` engines have calibration records but are
not in that check, so treat them as **not currently routable** until `gt_farm_send.py setup --check`
and an engines refresh show them (their host may be off, or not in the service table).
Every home engine's trust is `read-only`: a result is HELD for Claude to judge, not applied.

Capacity: a model needs its file size plus 6 GiB free; macOS caps GPU-addressable memory near 75% of
RAM; check host RAM before starting an engine or a guest on an engine host (never start a guest
larger than free memory minus 2 GB); run one throttled copy, not parallel bulk copies, against a
host that has live VMs.

### 3b. Hosted open-weight engines (PUBLIC packets only)

These are `or-*` rows reached through OpenRouter. They see only packets that may leave the house.
**Today** a hosted send needs `--public` or the class's `public` column, then the scrub; that alone is
NOT proof of public, and the session writes the packet, so treat every private-derived packet as
local-only. **DRAFT (design 20.3):** a hosted send will need an owner-minted single-use token bound to
the packet hash, or a mechanical public-source proof; until built, the orchestrator must not mark
private-derived work `public`.

Every hosted request carries `provider.ignore` for the owner's blocked providers (`data_policy`
column, `block:` token in gt-farm); never route around it.

| Hosted model (open weights) | Maker | Verdict notes (calibrated 2026-10-30) |
|---|---|---|
| `or-nemotron-ultra-550b` | NVIDIA (US) | can-take classify, extract, log-triage, quote-extract, summarise |
| `or-gpt-oss-20b` | OpenAI (US) | can-take classify, draft, extract, log-triage, quote-extract, summarise |
| `or-llama-3-3-70b` | Meta (US) | can-take classify, quote-extract |
| `or-mistral-small-24b` | Mistral (France) | can-take classify, log-triage, quote-extract |
| `or-nemotron-nano-30b` | NVIDIA (US) | can-take classify, extract, log-triage |
| `or-qwen3-235b`, `or-qwen3-5-397b` | Alibaba (China) | can-take classify, log-triage, quote-extract (+ summarise on 235b, extract on 397b) |
| `or-deepseek-v4-pro` | DeepSeek (China) | can-take classify, draft, extract, log-triage, quote-extract, summarise |
| `or-glm-5-3` | Z.ai (China) | can-take classify, draft, extract, log-triage, quote-extract, summarise |
| `or-kimi-k2-6` | Moonshot (China) | can-take classify, extract, log-triage, quote-extract, summarise |
| `or-minimax-m3`, `or-minimax-m3-1-flash` | MiniMax (China) | m3: can-take classify, extract, log-triage, quote-extract, summarise; flash: classify, log-triage, quote-extract, summarise, draft, generalize (extract is review-only) |
| `or-gpt-5-4-mini` | OpenAI | **closed model: not open-weight, excluded from this plan** |

**Policy on makers (owner leaning, 2026-11-13; my recommendation is to adopt it; not final until the owner says so):
local Chinese-maker weights are allowed; hosted models from Chinese makers are NOT.** Under it hosted use keeps
only `or-nemotron-ultra-550b`, `or-nemotron-nano-30b`, `or-gpt-oss-20b`, `or-llama-3-3-70b` and `or-mistral-small-24b`,
and the rows marked (China) above are excluded from hosted use (they stay usable locally if the owner ever runs the
same weights). Why I recommend it: (1) what a hosted provider sees is decided by the host, not the maker, so this is a
trust policy, not a leakage control, and it is consistent with the owner's blocked-provider list, which already names
the Chinese cloud hosts; (2) the cost is small, because hosted engines only ever see public packets and are never a
gate; what is lost is hosted `draft` capacity (only `or-gpt-oss-20b` remains, and it scored 70% with many invalid tool
calls on the orchestrate suite, so treat it as a last resort), while classify, extract, log-triage, quote-extract and
summarise stay covered by the US and EU makers; (3) local weights run offline and cannot send anything out, so the
local allowance carries no exposure. Enforcement when adopted: a `maker_country` field on every hosted engine row,
checked in the engine-availability step (design 20's `gt_farm_avail.py`, DRAFT) and in the pre-flight until then.

## 4. Farm classes mapped to the stages

Verdict tables are from the newest calibration per engine. `review-only` means the result is held
for Claude; `not-suitable` is final. A class with no `can-take` engine runs on Claude.

| Class | Local engines that can take it | Hosted that can take it (public packets) | Used in stage |
|---|---|---|---|
| classify | m4-nemotron35, m4-120b, m4-ling, fallback-laptop, h2h-container-gemma | many (see 3b) | S7 sort failures by type; S5 tag files by kind |
| extract | m4-nemotron35, fallback-laptop, h2h-container-gemma | many | S1 pull facts from sources; S6 pull signals from output |
| log-triage | m4-nemotron35, m4-120b, m4-ling, fallback-laptop, h2h-container-gemma | many | S6, S7 |
| quote-extract | m4-120b, m4-ling, h2h-container-gemma | many | S1 cite sources for research |
| summarise | m4-nemotron35, m4-120b, m4-ling | several | S1 condense reading; S7 report summaries |
| draft | m4-nemotron35, m4-120b | or-gpt-oss-20b, or-deepseek-v4-pro, or-glm-5-3, or-minimax-m3-1-flash | S2 tables from an outline; S5 notes and docs; S3 maintain-plan skeleton |
| generalize | none local | or-minimax-m3-1-flash | not used by the loop |
| review (design or code) | none can-take; review-only: m4-120b, m4-nemotron35, fallback-laptop, h2h-container-gemma | review-only on most | **jump start only**, never a gate (see rule below) |
| agent-code (code-fix, code-feature) | only m4-120b has verdicts, both review-only | none can-take | not used: builders are Claude sessions |

**Rules for farm use in the loop**
1. **A farm result is never a gate and never counts as review.** The paired test recorded in the vault: gemma-4-26b approved a design draft that Sonnet 5.5 rejected with four verified blockers. A farm review may run first as a free jump start; the verifier unit still runs. Score the jump start by what it found that the verifier confirmed, not by its verdict.
2. **Local first.** Order is script → the engines DART picks for the class (free local first; hosted for public packets only) → Claude. A machine with no usable local engine does not send private packets out; Claude takes the work or the step stops.
3. **Every farm result gets the audit loop** (about 20% graded blind; a failed audit counts as a failed job in that engine's quality) and, for read-only engines, the review hold. Savings are logged to the farm ledger.
4. **Pre-flight:** `gt_farm_send.py setup --check` names each gap (no service table row, `farm_ladder` off, no calibration). Say each gap to the owner. A calibration older than 30 days or from before the engine's model changed is treated as stale and re-run (`gt_farm_calibrate.py`) before the class is used.
5. **Scope fence on farm and drone output alike:** an engine or drone may change only the files its packet or unit lists. After the return the orchestrator diffs the workspace; any other change, any edited or new test file, refuses the result. (`gt_farm_gate.py` that would do this inside the farm is DRAFT.)
6. **Concurrency:** one llama.cpp server runs several slots; `fallback-laptop` reports 4. The plan's `parallel_max` (at most 7, and the machine-wide parallel limit binds) must not exceed what the chosen engines and sessions can serve. Spread many small farm calls across engines; send long jobs with `run_in_background`, never `nohup`.

## 5. Where each stage's work and tests run

| Stage | Orchestrator | Drones | Subagents | Farm | Machine |
|---|---|---|---|---|---|
| S1 Define | asks owner, writes brief | 1 to 3 read-only research drones (Sonnet-class); a checker (Haiku) | `Explore` for wide reading | extract, quote-extract, summarise (local) | this Mac |
| S2 Design | frames the two tracks | product drone, instrumentation drone, independent reviewer | `Plan` for options | draft tables from outlines | this Mac |
| S3 Plan | writes `plan.json` | plan reviewer | — | none (it is the decomposition) | this Mac |
| S4 Prototype | records the decision | builder in a workspace copy, a checker | `Explore` to check assumptions | none | workspace copy or a throwaway guest |
| S5 Build | runs L1 checks per wave | builders per unit, a wave reviewer | general-purpose for bounded side tasks | draft/extract for mechanical notes and fixtures | workspace copy; targeted tests on this Mac |
| S6 Instrument | runs the signal check | instrumenter, a checker | — | extract and log-triage over output | this Mac, then guests |
| S7 Test | collects the report | tester drones, the verifier | parallel review lanes | classify and log-triage for failures; local review as jump start | this Mac; Linux guest; Windows guests; tart Mac guest |

**Tests across machines.** Targeted tests run on this Mac for changed modules only (one failing test at
a time; the full suite once, at S7, when every build item is built). The full Windows suite is spread
over several Windows guests (one guest takes hours); Linux has its own guest; a Mac guest comes from
tart, not Parallels and not the ESXi hosts. The `gt-*` guests are the owner's test machines and may be
used without asking; production hosts, the trading system and NinjaTrader accounts are not, and nothing
touches production while the market is open (read-only checks excepted). Report counts per platform
(passes, failures, gaps) as a result, "pass", not "failed then fixed".

## 6. Capture to the vault

At a gate that changed what is known, the orchestrator queues vault writes through
`gt_write_queue.py` (naming `--vault`), then applies them with `gt_broker.py drain`. Findings go to
the project's `research.md`, decisions to `decisions.md`, the iteration's handoff to `handoff/`.
Never write the vault from a drone. Never put a secret value in any file. Vault commits after a clean
staged secrets scan WITH the baseline need no owner yes; stage only this run's own files.

## 7. Cost and effort, on purpose

Local first-pass work is free in dollars and is a jump start for the paid run; count its lift (leads,
false alarms, anchoring). Opus is for builds and security-critical review; routine reading, drafting,
triage and counting go to local models; the model advisor decides per work class (framework.md, model
rule). Every drone has a dollar and turn budget from the plan; the plan has a dollar and wall-clock cap.

## 8. What changes when the drafts are built

| Draft | Today | After |
|---|---|---|
| P2 drone control in the console manager | `gt_drone.py` start/result/stop/list per unit with a per-unit allow-list; the counters stay in `gt_mc.py`, not in the console manager | a `send` command and the counters kept by the manager, once built |
| Design 18 headless cut | a long session is cut by hand with `/gt:gt-minimize` | `request_cut` with a validated facts handoff; per-unit budget survives a cut |
| Design 19 sandbox workspace | the orchestrator makes a workspace copy by hand | sessions start in a full-clone workspace by default; promotion applies a reviewed diff only |
| Design 20 farm availability and shadow | the orchestrator reads calibration and `setup --check` | `effective_level(vault, class, engine)` enforced in the send path; go-live record per class |
| `gt_farm_gate.py` | the orchestrator diffs the workspace | eight mechanical gates inside the farm path |
| `design-review` calibration kind | no engine is rated for design review; Claude verifies | probe-set rating per engine |

## 9. Decided, and still open

**Decided by the owner on 2026-11-13**
1. The orchestrator's engine is chosen for success: `m4-ling-iq3xxs` (section 1a), started in a **gt-console session paired with a phone session**.
2. The orchestrator is a local model.
3. Every Mac is available as a drone host **except the work Mac**.
4. There is no fixed iteration cap. The loop stops when the same finding comes back three iterations in a row (the recurrence rule), with the budgets as the hard backstop.

**Still open**
1. Hosted models from Chinese makers (section 3b): the owner is leaning to disallow them; recommendation is to adopt. Needs a final yes.
2. Which machine runs which engine, and which should be up. `m4-*` and `h2h-*` have calibration records but are not in today's `engines-check.json`; the orchestrator's engine must be reachable before the loop starts. Unverified.
3. The plan's approval is a plain field anyone who can write `plan.json` can type (review finding MC-8b). Binding it to an owner-minted single-use token (`gt_action_token.py` exists) would close it; recommend doing that, but it needs the owner's choice and a build.
4. The `design-review` farm class has no calibration kind, so no engine is rated for design review (design 20, DRAFT).
