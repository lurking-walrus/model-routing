# model-routing

Experiment harness for model routing

Read [`docs/experiments/exp01-04-llm-routing/design.md`](docs/experiments/exp01-04-llm-routing/design.md) for
the hypotheses and how to read a result, and
[`docs/paradigms.md`](docs/paradigms.md) for the roadmap beyond LLMs.

## Quick start

```bash
make setup                                   # uv venv + dev deps + pre-commit
make check                                   # ruff + pyright + pytest (what CI runs)
make smoke                                   # one trivial Claude call; prints tokens + cost
make estimate EXP=experiments/exp01-04-llm-routing/exp01_baselines.toml   # no spend
make run EXP=experiments/exp01-04-llm-routing/exp01_baselines.toml LIMIT=5 BUDGET=0.50
make dashboard                               # index results/ -> SQLite, open the HTML dashboard
```

Requires the `claude` CLI logged in (Pro/Max) and, for cross-vendor
experiments, the `codex` CLI logged in (ChatGPT).

## Dispatch routing

`docs/experiments/exp05-dispatch/design.md` covers a second, agentic question: does
it pay to choose the model _when work is handed off_ (a spawned task chip, a
subagent), rather than always spawning on the parent's own model? Sessions run
with tools inside a throwaway sandbox copy of a fixture repo and are graded
deterministically (visible + hidden tests). Nothing spends without an estimate
and `--budget-usd`:

```bash
make dispatch-estimate EXP=experiments/exp05-dispatch/exp05_dispatch.toml   # no spend
make dispatch-sim EXP=experiments/exp05-dispatch/exp05_pilot.toml           # full run, fake provider, no spend
make status WATCH=1                                                         # live progress/ETA/spend of the newest active run (any worktree)
make dispatch-run EXP=experiments/exp05-dispatch/exp05_dispatch.toml BUDGET=5.00
make dispatch-report RUN=results/exp05_dispatch/<stamp>
make dispatch-calibration RUNS="results/exp05_calibrate/<stamp>" WRITE=1   # measured difficulty labels
make dispatch-preregister EXP=experiments/exp05-dispatch/exp05_dispatch.toml WRITE=1  # freeze the design
make harvest-chips                                                   # scan local transcripts for task chips
```

The confirmatory run is pre-registered: see
[`docs/experiments/exp05-dispatch/preregistration.md`](docs/experiments/exp05-dispatch/preregistration.md)
for the hypothesis, margin, decision rule, sample size and the gates that
must be met before it runs.

`make dispatch-paper RUNS="results/exp05_dispatch/<stamp>" [OUT=...]` turns
one or more run directories (pooled when several) into a Markdown white-paper
draft under `docs/experiments/exp05-dispatch/findings/`: methods, provenance hashes, the
policy and comparison tables with CIs and p-values, per-difficulty pass
rates, a pessimistic re-billing of `C1_inline`, a threats-to-validity
checklist and a per-task pass/fail appendix. Numbers are computed
deterministically; interpretation is left as `[TODO: author]`, and no model
output is copied into the draft. The lab's run view (`make app`) shows the
same confirmatory/exploratory status, p-values and intervals.

## Layout

```text
src/model_routing/
  types.py        Task, Candidate, Usage, CallRecord, Outcome  (paradigm-agnostic)
  providers/      claude_cli, codex_cli, fake   (how a candidate is invoked + measured)
  pricing.py      list prices from data/pricing.toml -> cost from token usage
  single_turn/    single-shot harness, exp01-04 (see docs/experiments/exp01-04-llm-routing/design.md):
                    runner.py (ordered execution, per-call records, budget guard)
                    routers/ (static, oracle, heuristic, classifier, cascade)
                    graders.py (deterministic checks: exact, number, regex, json_fields, ...)
                    report.py (cost per completed task, cache hit, router overhead, Pareto)
                    config.py tasks.py
  store.py        SQLite index over results/ (runs, outcomes, calls)
  findings.py     per-run verdicts on the hypotheses, with the numbers behind them
  dashboard.py    single-file HTML dashboard (run history, evidence, charts, drill-down)
  cli.py          model-routing smoke | estimate | run | report | dashboard
  dispatch/       agentic, dispatch-time routing (see docs/experiments/exp05-dispatch/design.md):
                    types.py runner.py policies.py report.py agents.py tasks.py
                    sandbox.py grading.py harvest.py api.py calibration.py
tasks/llm/        task sets (JSONL) + shared context documents
tasks/agentic/    fixture repos + briefs for dispatch experiments
experiments/<expNN-slug>/  run configs (TOML), one folder per experiment; docs/experiments/ mirrors the names
results/          run output (git-ignored); promote findings to docs/experiments/<experiment>/findings/
```

## Experiments

| Config | Question |
| --- | --- |
| `exp01_baselines` | Cost per completed task for each single model, including the frontier model at low effort |
| `exp02_routing` | Oracle, heuristic, classifier, and cascade routers vs. those baselines, with cache fragmentation visible |
| `exp03_cache_order` | Does interleaving requests across models change the cache picture? |
| `exp04_cross_vendor` | The Codex harness floor and a cross-vendor cascade |
| `exp05_dispatch` (agentic) | Does dispatch-time routing (letting the parent pick the model when it spawns a task) lower cost per completed task? See `docs/experiments/exp05-dispatch/design.md`. |
| `exp05_dispatch_codex` (agentic) | Same design, ChatGPT/Codex candidates |
| `exp05_pilot` (agentic) | Small, cheap pilot to size variance/cost before the confirmatory run |
| `exp05_calibrate` (agentic) | Every task on every static candidate: measured difficulty labels and the routing-headroom gate |
| `exp05_smoke_paths` (agentic) | Exercise A, A_switch, C1_inline and cascade escalation on real models before registering |

## Data safety

`results/` (JSONL logs, `meta.json`, `summary.*`, `index.sqlite`) is
git-ignored and is the source of truth for every run; if this checkout lives
in a git worktree, deleting the worktree deletes it with nothing left behind.
Real (non-`--fake`) runs are auto-backed-up on finish — by default to a
detected Google Drive for desktop folder — with per-run manifests, a
standalone `report.html`, and a `.zip` export; see "Data safety" in
[`docs/platform.md`](docs/platform.md) for where
backups land and how to restore them:

```bash
make backup-config DIR="$HOME/Google Drive/model-routing-backups"  # or auto-detected
make backup                                  # back up every run now
make backup-status                           # per-run freshness
make export RUN=results/<experiment>/<stamp> # zip one run + report + README
make restore DIR=<backup dir>                # copy missing runs back in, reindex
```

## Conventions

`make check` is the CI gate. Dependencies are stdlib-only at runtime; dev
tools are pinned in `uv.lock`. See [`CLAUDE.md`](CLAUDE.md) and
[`docs/agent.md`](docs/agent.md) for agent and infrastructure rules.

## License

MIT — see [LICENSE](LICENSE).
