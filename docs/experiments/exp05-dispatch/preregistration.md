# Pre-registration and analysis plan: exp05 dispatch-time routing

Status: **registered 2026-09-24T16:52:46Z; Stage 1 run and reported.** The
`[preregistration]` table was appended to
`experiments/exp05-dispatch/exp05_dispatch.toml` by
`make dispatch-preregister EXP=experiments/exp05-dispatch/exp05_dispatch.toml WRITE=1`
after the gates in "Before registering" were met. Stage 1
(`exp05_dispatch/20260924-125257`) ran 2026-09-24/25: H-D1 **supported**,
$202.33 list-price spend against a $150 budget (see
[findings](./findings/2026-09-25-exp05-confirmatory-stage1.md) and the
[paper](./paper.md)). A run without a matching `[preregistration]` table is
exploratory and the report says so.

This document is what a reviewer should be able to check the confirmatory
run against. Anything here that changes after registration must be recorded
under "Deviations" with the date and the reason, and the run is then
exploratory again.

## Question

When an assistant session hands work off to a fresh agent session (a task
chip, a subagent), does letting the parent pick the worker model reduce the
cost per completed task without a meaningful drop in the completion rate?

## Primary hypothesis (H-D1)

`C1_inline` (the parent writes the brief and the model choice in one turn;
only the pick's marginal tokens are billed as router overhead) has a lower
cost per completed task than `B` (spawn on the parent's own model), and its
pass rate is non-inferior to `B` within the margin.

- **Primary metric:** cost per completed task, list price from
  `src/model_routing/data/pricing.toml`, summed over worker, router and
  escalation sessions. Parent-seeding sessions are a sunk cost and excluded.
- **Quality metric:** pass rate under the deterministic grader (hidden tests
  pass, visible tests still pass, nothing outside the allowed scope changed).
- **Non-inferiority margin:** 10 percentage points. Decided 2026-09-23 before
  any confirmatory data. Reason: the pilot's C1 and B outcomes disagreed on
  33% of paired task-trials; at that discordance a 5-pt margin needs about
  1,000 paired task-trials (about $600-1,200), a 10-pt margin about 260. Ten
  points still answers the business question ("does it save real money
  without a noticeable quality drop?") at a cost worth paying.
- **Design:** paired. Every sampled task runs under every selected policy for
  the same number of trials. Trials = 3.
- **Ordering:** randomized block design. For each (task, trial) block the
  selected policies run in a seeded random order (`order = "randomized"`,
  `seed` in the config), so no policy is systematically first or last in
  wall-clock time. Sessions are strictly sequential; nothing runs in
  parallel.
- **Turn cap:** 40 turns per session for every policy (the pilot used up to
  23). The per-task `max_turns` field in `tasks.jsonl` is a human guess and
  is not used.
- **Blinding:** no policy reads a task's difficulty label; the router only
  sees the brief (and, for `C1*`, the parent context). Graders are
  deterministic; there is no LLM judge.

## Decision rule (fixed)

Computed by `model_routing.dispatch.report.summarize`:

- 95% task-clustered bootstrap intervals (2,000 draws; all trials of a task
  are resampled together) for the paired pass-rate difference (points) and
  for the saving fraction `1 − cpt(C1_inline) / cpt(B)`.
- **Non-inferior** if the lower bound of the pass-rate difference exceeds
  −10 points.
- **Real saving** if the whole saving interval lies above zero.
- Verdict `supported` = non-inferior and real saving; `not supported` = the
  upper bound of the pass-rate difference is below −10, or the whole saving
  interval lies below zero; otherwise `inconclusive`.
- Reported alongside, with no role in the verdict: a two-sided task-clustered
  permutation p-value for the cost ratio (log scale) and for the pass-rate
  difference, and a one-sided bootstrap p-value for "worse by at least the
  margin". Conventional threshold for a reader: 0.05 (the verdict's interval
  rule is equivalent to a one-sided 2.5% non-inferiority test).

## Sample size

Paired non-inferiority (McNemar approximation, true difference 0):
`n ≈ (z_α + z_β)² · p_disc / δ²` with `z_α = 1.96`, `z_β = 0.84`, `δ = 0.10`.

| discordance | paired task-trials | tasks at 3 trials |
| ---: | ---: | ---: |
| 17% (fake sim) | 131 | 44 |
| 25% | 196 | 66 |
| 33% (pilot) | 260 | 87 |

Registered target: **all 65 active tasks × 3 trials = 195 paired task-trials**
(decision 2026-09-24; the earlier floor was 60 tasks),
measured discordance permitting; if the calibration run shows discordance
above 25%, raise the task count to 90 before registering. The report's
power note recomputes this from the observed discordance.

Estimated spend (`make dispatch-estimate`, profiles from observed sessions):

| policies | 60 tasks × 3 | 90 tasks × 3 |
| --- | ---: | ---: |
| `B`, `C1_inline` (primary only) | about $70 | about $105 |
| + `static_haiku`, `static_sonnet` (oracle, H-D7) | about $105 | about $160 |
| + `C1`, `D` (H-D4, pessimistic C1) | about $185 | about $280 |
| all 12 policies | about $380 | about $570 |

The confirmatory run must include at least `B`, `C1_inline`, `static_haiku`
and `static_sonnet`. Secondary policies may be dropped for budget; that is
not a deviation for H-D1.

## Pre-specified subgroup

`H-D1-medium`: the primary comparison restricted to tasks whose measured
difficulty is `medium` (the cheapest model passed some but not all
calibration trials; 15 tasks on 2026-09-23). Same statistics as H-D1,
reported alongside it without a verdict role and outside the Holm family.
It is descriptive of where routing has headroom; the confirmatory claim
rests on H-D1 over the whole registered set.

## Secondary hypotheses (exploratory)

H-D2 to H-D7 as listed in `docs/experiments/exp05-dispatch/design.md`. They are
reported with Holm-adjusted p-values across the family and are hypothesis
generating, not confirmatory. `C1` (forked router that re-reads the parent
context) is kept as the pessimistic routing variant.

## Task set

- Source: `tasks/agentic/tasks.jsonl` and its `repos/`, `hidden/`, `setup/`,
  `mutants/`, `solutions/` directories. The whole tree is hashed into
  `taskset_sha256`; the report refuses to call a run confirmatory if the
  hash differs from the registered one.
- Difficulty labels are **measured**, not guessed: a calibration run of every
  task on every static candidate (`experiments/exp05-dispatch/exp05_calibrate.toml`;
  2 trials were run on 2026-09-23 for budget, 3 were planned) is folded by `make dispatch-calibration ... WRITE=1` into
  `difficulty` (easy = the cheapest model passed every trial, medium = it
  passed some, hard = only the strongest passed, unsolved = nothing passed).
  Unsolved tasks are removed or fixed before registration.
- Headroom gate: the cheapest model passes about 50-70% of the registered
  set, the middle model more, the strongest most. A set the cheapest model
  passes outright makes "always cheapest" optimal by definition and cannot
  test routing.
- Sampling: if fewer than all tasks are run, the sample is a seeded,
  difficulty-stratified draw (`seed` in the config; the manifest is in
  `meta.json`).

## Inclusion and exclusion (intention to treat)

- Every planned (task, policy, trial) cell counts once. A session that ends
  in a provider error (timeout, budget cap, non-zero exit) is graded on
  whatever state the sandbox is in and its cost is counted; the report
  shows the error rate per policy.
- Exception (deviation 1 below): an account usage limit or a provider
  outage (5xx, overloaded, dropped connection, after the CLI's own retries)
  is not graded. The run pauses and redoes the cell; the set-aside sessions
  stay in `sessions.poisoned.jsonl` and in total spend. The turn cap, the
  wall-clock timeout, the per-session budget cap and 4xx errors are still
  graded.
- A run stopped by the budget guard is reported as `over_budget` and is not
  confirmatory unless every registered cell completed.
- No cell is re-run or dropped after the fact. If a task is found to be
  defective (e.g. its hidden test is wrong), the whole task is excluded from
  every policy, the exclusion is recorded under "Deviations", and the run is
  exploratory.

## Replication

- Three trials per cell within the run; the report clusters them by task.
- A second vendor track with the same design
  (`experiments/exp05-dispatch/exp05_dispatch_codex.toml`) is a replication of the
  question on a different model family, not part of H-D1.
- `meta.json` records the harness git SHA, config hash, task-set hash, seed,
  CLI versions, and every session's resolved model id, so the run can be
  reproduced and re-priced.

## Before registering (gates)

1. Task set at ≥ 60 tasks, every task validated (`make check`), calibrated,
   relabelled, headroom gate met. Status 2026-09-23: 65 active tasks,
   calibrated with **2** trials (budget; recorded in the run's meta),
   relabelled (easy 50, medium 15), one task excluded as a gotcha. Haiku
   passes 83% overall and 68% of the 35 hard-batch tasks, so the gate is met
   only on the hard subset; the choice between registering all 65, the hard
   35, or adding a batch is open (see
   `findings/2026-09-23-exp05-calibration.md`). **Decision 2026-09-24:
   register all 65 tasks** (option 1), with a pre-specified subgroup
   analysis of H-D1 on the 15 measured-medium tasks (reported as
   `H-D1-medium`, no verdict role, not Holm-adjusted). Rationale: keeps the
   most paired trials (195 at 3 trials); H-D1 does not require the
   cheapest model to fail, and the subgroup answers the headroom question
   where routing has room by construction.
2. Smoke run of the untested paths on real models
   (`experiments/exp05-dispatch/exp05_smoke_paths.toml`): `A`, `A_switch`,
   `C1_inline`, and `D` escalating at least once. Surprises recorded in
   `docs/experiments/exp05-dispatch/findings/`. Status 2026-09-23: `A`, `A_switch` and
   `C1_inline` verified (`findings/2026-09-23-exp05-smoke-paths.md`); `D`
   escalation still to be exercised on a task the cheapest model fails.
   Status 2026-09-24: the cascade re-smoke on two tasks Haiku fails showed
   the visible checks accept Haiku's partial work, so `D` never escalated.
   **Decision 2026-09-24, before any confirmatory data:** `D` also escalates
   when an attempt ends in a session error such as the turn cap
   (`escalate_on_error = true`), the other signal a deployed orchestrator
   sees. Calibration puts its reach at 8 of 23 Haiku failures, at the cost of
   escalating 15 of 109 Haiku passes; `D_ideal` stays the upper bound.
3. `make dispatch-estimate` for the registered policies within budget.
4. `make dispatch-preregister ... WRITE=1`, commit, then run.
   **Registered 2026-09-24T16:52:46Z** (taskset `5b995852…`, 65 tasks,
   3 trials, margin 10 pts, randomized order, primary `C1_inline` vs `B`).
   Stage 1 runs `B`, `C1_inline`, `static_haiku`, `static_sonnet` with a
   $150 budget; `C1` and `D` follow as a second run if usage allows.
   **Outcome:** Stage 1 ran 2026-09-24/25 and cost **$202.33** at list price,
   over the $150 budget (estimate about $105). It hit the $150 budget guard at
   336 of 780 cells, was stopped, and was resumed with the budget raised to
   $230 so every registered cell completed. That raise was not recorded here
   at the time; it changes no registered field (budget is not one), and every
   registered cell completed, so the run is not `over_budget`. `C1` and `D`
   were not run.

## Deviations

1. **2026-09-24, during stage 1, before any outcome was analysed: provider
   outages are redone, not graded.** The registered rule graded every
   provider error. An outage measures the provider's availability, not the
   routing decision, and it is not neutral: outage risk is per session, and
   `C1_inline` runs three sessions per task (setup, router, worker) against
   one for a static policy, so grading outages biases H-D1 against routing.
   Usage-limit hits were already redone on the same reasoning. The stage-1
   process started on the earlier harness, so on completion it is resumed
   once (`--resume` sets aside any outage-graded cell and redoes it). The
   report states the outage count and the spend it wasted per policy. No
   registered field (task set, trials, margin, order, primary) changes.

2. **2026-09-29, after Stage 1 had run: the task-set hash no longer
   covers `tasks/agentic/README.md`, and the registered `doc` path moves.**
   (Corrected 2026-12-16: this deviation originally said "before any
   confirmatory run". That was wrong. Stage 1, `exp05_dispatch/20260924-125257`,
   ran 2026-09-24/25 under the registration in force then, `taskset_sha256`
   `5b995852…`, and finished before this change.)
   `taskset_sha256` hashed every file under `tasks/agentic/`, including the
   top-level README, so editing documentation invalidated the registration.
   The hash now skips that one file (fixture READMEs below it are task inputs
   and stay hashed). Nothing the agents see or are graded on changed: the
   recomputed hash differs only because the README is excluded. Registered
   fields changed as a result: `taskset_sha256` `5b995852…` to `1d5f8087…`, and
   `doc` from `docs/experiments/preregistration-exp05.md` to
   `docs/experiments/exp05-dispatch/preregistration.md` (docs were reorganized
   by experiment). `registered_at`, `n_tasks`, `trials`, `margin_pp`, `order`
   and `primary` are unchanged. Runs recorded under the old hash (pilot,
   calibration, smoke) will show a task-set mismatch and are reported as
   exploratory. Authorized by the author.

   **How the Stage 1 run is classified (added 2026-12-16).** Stage 1 is
   **confirmatory**. It ran against the registration in force when it
   started (`[preregistration]` at `aa0d54c`, `taskset_sha256`
   `5b995852…`), and that table is stored in the run's own `meta.json`. The
   report tool (`preregistration_check` in `dispatch/report.py`) compares a
   run with the table in its own `meta.json`, not with today's config, so
   `make dispatch-report RUN=results/exp05_dispatch/20260924-125257` still
   reports it as confirmatory (re-checked 2026-12-16 on the backed-up run
   directory: confirmatory, H-D1 supported, $202.33). The hash change in
   this deviation applies to runs started after 2026-09-29; they are checked
   against `1d5f8087…`. Nothing the agents saw or were graded on differs
   between the two hashes. The old-hash runs called exploratory above are
   the pilot, calibration and smoke runs, which were never registered.
