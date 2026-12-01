"""``model-routing status``: progress, ETA, spend and health of a run.

Read-only.  It attaches to a run that is in progress (or finished) and never
writes into it, so it cannot affect determinism, ordering or the registered
design.  It works for both harnesses (``single_turn`` and ``dispatch``) and for
runs started from any worktree.

Two sources, by design (lurking-walrus/model-routing#17):

* **Every metric is derived from the run's own files** (``meta.json``,
  ``outcomes.jsonl``, ``sessions.jsonl`` / ``calls.jsonl``, ``pauses.jsonl``,
  ``*.poisoned.jsonl``, ``budget.json``), so it works on finished runs and on
  runs that predate the heartbeat.
* **``progress.json`` is a heartbeat** the runner rewrites atomically (temp file
  + rename) after every progress event.  It is used only for liveness (pid,
  timestamp, state), the planned total and the current cell.  Without it the
  planned total falls back to ``meta.json`` (tasks x policies x trials) and the
  state is inferred.

ETA uses a trailing window per policy: cells differ widely in length by policy
and task difficulty, so the remaining cells of each policy are costed at the
mean of that policy's last ``window`` cells (falling back to the overall
trailing mean for a policy that has not finished a cell yet).
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

HEARTBEAT = "progress.json"
TERMINAL_STATES = ("done", "failed", "over_budget", "cancelled")
LIVE_STATES = ("running", "paused")
DEFAULT_WINDOW = 10
CONTIGUOUS_GAP_S = 120.0
"""Two cells whose end and start are further apart than this were split by a
pause, a kill or a ``--resume``; the gap is not counted as cell time."""


# -- heartbeat (written by the runners) ----------------------------------------


def write_heartbeat(run_dir: str | Path, **fields: Any) -> None:
    """Atomically replace ``run_dir/progress.json``.  Never raises: a heartbeat
    that cannot be written must not stop a paid run."""
    run_dir = Path(run_dir)
    payload = {"pid": os.getpid(), "ts": time.time(), **fields}
    try:
        fd, tmp = tempfile.mkstemp(prefix=".progress.", suffix=".tmp", dir=run_dir)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(payload, f, default=str)
            os.replace(tmp, run_dir / HEARTBEAT)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
    except (OSError, TypeError, ValueError):
        pass


def pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    except OSError:
        return False
    return True


# -- reading -----------------------------------------------------------------------


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Every parseable line; a partial trailing line (a write in flight) is skipped."""
    rows: list[dict[str, Any]] = []
    try:
        with path.open() as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        pass
    return rows


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _parse_ts(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None


@dataclass
class Cell:
    policy: str
    task_id: str
    trial: int
    passed: bool
    cost_usd: float  # headline cost (what the report divides by passes)
    spend_usd: float  # list price of every session/call in the cell
    router_cost_usd: float
    escalations: int
    errors: int
    start: float | None
    end: float | None
    seconds: float | None = None  # wall time attributed to the cell (set later)


def _cell_from_outcome(o: dict[str, Any]) -> Cell:
    records = o.get("sessions") if "sessions" in o else o.get("calls")
    records = records if isinstance(records, list) else []
    starts: list[float] = []
    ends: list[float] = []
    errors = 0
    spend = 0.0
    for r in records:
        if not isinstance(r, dict):
            continue
        s = _parse_ts(r.get("started_at"))
        if s is not None:
            starts.append(s)
            ends.append(s + _num(r.get("duration_ms")) / 1000.0)
        spend += _num(r.get("cost_usd_list"))
        if r.get("error"):
            errors += 1
    if "errors" in o:
        errors = int(_num(o.get("errors")))
    return Cell(
        policy=str(o.get("policy") or o.get("router") or "?"),
        task_id=str(o.get("task_id", "?")),
        trial=int(_num(o.get("trial"))),
        passed=bool(o.get("passed")),
        cost_usd=_num(o.get("cost_usd")),
        spend_usd=spend,
        router_cost_usd=_num(o.get("router_cost_usd")),
        escalations=int(_num(o.get("escalations"))),
        errors=errors,
        start=min(starts) if starts else None,
        end=max(ends) if ends else None,
    )


def attribute_cell_seconds(cells: list[Cell], run_start: float | None = None) -> None:
    """Set ``cell.seconds``: the time from the previous cell's end (sandbox
    setup and grading included) when the two are contiguous, else from the
    cell's own first session, so pauses and resume gaps are not counted."""
    timed = sorted((c for c in cells if c.end is not None), key=lambda c: c.end or 0.0)
    prev_end = run_start
    for c in timed:
        assert c.end is not None
        first = c.start if c.start is not None else c.end
        if prev_end is not None and prev_end <= first and first - prev_end <= CONTIGUOUS_GAP_S:
            c.seconds = c.end - prev_end
        else:
            c.seconds = c.end - first
        c.seconds = max(c.seconds, 0.0)
        prev_end = c.end


# -- calculations (unit-tested) -------------------------------------------------


def trailing_mean(values: list[float], window: int = DEFAULT_WINDOW) -> float | None:
    tail = values[-window:] if window > 0 else values
    return sum(tail) / len(tail) if tail else None


def eta_seconds(
    cells: list[Cell],
    remaining_by_policy: dict[str, int],
    window: int = DEFAULT_WINDOW,
) -> float | None:
    """Remaining wall time: each policy's remaining cells at the mean of that
    policy's last ``window`` timed cells, or the overall trailing mean for a
    policy with none yet.  ``None`` when nothing has been timed (empty/early
    run) and cells remain; ``0.0`` when nothing remains."""
    if sum(max(n, 0) for n in remaining_by_policy.values()) == 0:
        return 0.0
    timed = sorted(
        (c for c in cells if c.seconds is not None and c.end is not None),
        key=lambda c: c.end or 0.0,
    )
    overall = trailing_mean([c.seconds or 0.0 for c in timed], window)
    if overall is None:
        return None
    total = 0.0
    for policy, n in remaining_by_policy.items():
        if n <= 0:
            continue
        mean = trailing_mean([c.seconds or 0.0 for c in timed if c.policy == policy], window)
        total += n * (mean if mean is not None else overall)
    return total


def burn_rate_per_hour(cells: list[Cell], window: int = DEFAULT_WINDOW) -> float | None:
    """$/hour over the last ``window`` timed cells (active time only)."""
    timed = sorted(
        (c for c in cells if c.seconds is not None and c.end is not None),
        key=lambda c: c.end or 0.0,
    )[-window:]
    secs = sum(c.seconds or 0.0 for c in timed)
    if not timed or secs <= 0:
        return None
    return sum(c.spend_usd for c in timed) / secs * 3600.0


def projected_spend(
    spent_usd: float,
    cells: list[Cell],
    remaining_by_policy: dict[str, int],
    window: int = DEFAULT_WINDOW,
) -> float | None:
    """Spend so far plus each policy's remaining cells at its trailing mean cell
    spend (overall trailing mean for a policy with none yet)."""
    if sum(max(n, 0) for n in remaining_by_policy.values()) == 0:
        return spent_usd
    overall = trailing_mean([c.spend_usd for c in cells], window)
    if overall is None:
        return None
    extra = 0.0
    for policy, n in remaining_by_policy.items():
        if n <= 0:
            continue
        mean = trailing_mean([c.spend_usd for c in cells if c.policy == policy], window)
        extra += n * (mean if mean is not None else overall)
    return spent_usd + extra


def remaining_by_policy(
    total: int | None, policies: list[str], cells: list[Cell]
) -> dict[str, int]:
    """Cells left per policy.  Every policy runs the same task x trial grid, so
    each plans ``total / len(policies)`` cells; without a policy list the
    remainder is pooled under ``"*"``."""
    done = len(cells)
    if total is None:
        return {}
    if policies and total % len(policies) == 0:
        per = total // len(policies)
        counts: dict[str, int] = {p: 0 for p in policies}
        for c in cells:
            counts[c.policy] = counts.get(c.policy, 0) + 1
        return {p: max(per - counts.get(p, 0), 0) for p in policies}
    return {"*": max(total - done, 0)}


# -- the status object -------------------------------------------------------------


@dataclass
class PolicyStats:
    done: int = 0
    passed: int = 0
    cost_usd: float = 0.0
    router_cost_usd: float = 0.0
    escalations: int = 0
    errors: int = 0

    @property
    def pass_rate(self) -> float | None:
        return self.passed / self.done if self.done else None

    @property
    def cost_per_completed(self) -> float | None:
        return self.cost_usd / self.passed if self.passed else None


@dataclass
class RunStatus:
    run_dir: str
    harness: str
    experiment: str | None
    config_path: str | None
    git_sha: str | None
    provenance: str
    state: str
    alive: bool | None
    pid: int | None
    heartbeat_age_s: float | None
    current: str
    message: str
    total: int | None
    done: int
    started_at: float | None
    elapsed_s: float | None
    active_s: float
    eta_s: float | None
    seconds_per_cell: float | None
    spent_usd: float
    budget_usd: float | None
    burn_usd_per_hour: float | None
    projected_usd: float | None
    trips_budget: bool | None
    policies: dict[str, PolicyStats] = field(default_factory=dict)
    escalations: int = 0
    router_share: float | None = None
    provider_errors: int = 0
    pauses: dict[str, int] = field(default_factory=dict)
    set_aside: int = 0
    resumes: int = 0

    @property
    def percent(self) -> float | None:
        return 100.0 * self.done / self.total if self.total else None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["percent"] = self.percent
        for name, ps in self.policies.items():
            d["policies"][name]["pass_rate"] = ps.pass_rate
            d["policies"][name]["cost_per_completed"] = ps.cost_per_completed
        return d


def _harness(run_dir: Path, meta: dict[str, Any]) -> str:
    if (run_dir / "sessions.jsonl").exists() or "policies" in meta:
        return "dispatch"
    if (run_dir / "calls.jsonl").exists() or "routers" in meta:
        return "single_turn"
    return "unknown"


def _policy_names(meta: dict[str, Any], hb: dict[str, Any]) -> list[str]:
    names = hb.get("policies")
    if isinstance(names, list) and names:
        return [str(n) for n in names]
    specs = meta.get("policies") or meta.get("routers") or []
    return [str(p["name"]) for p in specs if isinstance(p, dict) and p.get("name")]


def _planned_total(meta: dict[str, Any], hb: dict[str, Any], policies: list[str]) -> int | None:
    if isinstance(hb.get("total"), int):
        return int(hb["total"])
    try:
        return int(meta["n_tasks"]) * int(meta["trials"]) * len(policies) or None
    except (KeyError, TypeError, ValueError):
        return None


def _provenance(meta: dict[str, Any], harness: str) -> str:
    if harness != "dispatch":
        return "exploratory (single-turn harness; no pre-registration)"
    from model_routing.dispatch.report import preregistration_check

    check = preregistration_check(meta)
    if check["confirmatory"]:
        return "confirmatory (matches the pre-registration)"
    return "exploratory: " + "; ".join(check["deviations"][:3])


def _spent(run_dir: Path, harness: str) -> float:
    names = (
        ("sessions.jsonl", "sessions.poisoned.jsonl") if harness == "dispatch" else ("calls.jsonl",)
    )
    return sum(_num(r.get("cost_usd_list")) for n in names for r in _read_jsonl(run_dir / n))


def _budget(run_dir: Path, meta: dict[str, Any], hb: dict[str, Any]) -> float | None:
    override = _read_json(run_dir / "budget.json").get("budget_usd")
    for value in (override, hb.get("budget_usd"), meta.get("budget_usd")):
        if value is not None:
            return _num(value)
    return None


def load_status(
    run_dir: str | Path,
    *,
    now: float | None = None,
    window: int = DEFAULT_WINDOW,
    alive_check: Callable[[int | None], bool] = pid_alive,
) -> RunStatus:
    run_dir = Path(run_dir)
    if not (run_dir / "meta.json").exists():
        raise FileNotFoundError(f"{run_dir} is not a run directory (no meta.json)")
    now = time.time() if now is None else now
    meta = _read_json(run_dir / "meta.json")
    hb = _read_json(run_dir / HEARTBEAT)
    harness = _harness(run_dir, meta)
    policies = _policy_names(meta, hb)
    total = _planned_total(meta, hb, policies)
    cells = [_cell_from_outcome(o) for o in _read_jsonl(run_dir / "outcomes.jsonl")]
    started = _parse_ts(meta.get("started_at"))
    attribute_cell_seconds(cells, started)
    remaining = remaining_by_policy(total, policies, cells)
    spent = _spent(run_dir, harness)
    budget = _budget(run_dir, meta, hb)

    pid = hb.get("pid") if isinstance(hb.get("pid"), int) else None
    hb_ts = _parse_ts(hb.get("ts"))
    hb_state = str(hb.get("state") or "")
    alive = alive_check(pid) if pid else None
    done = len(cells)
    if hb_state in LIVE_STATES and alive is False:
        state = "stopped"  # the process is gone without a final heartbeat
    elif hb_state:
        state = hb_state
    elif total and done >= total:
        state = "done"
    elif (run_dir / "summary.json").exists() or (run_dir / "summary.md").exists():
        state = "stopped"
    else:
        state = "unknown"

    last_activity = max(
        [t for t in (hb_ts, *(c.end for c in cells)) if t is not None], default=None
    )
    live = state in LIVE_STATES and alive is not False
    end_ref = now if live else last_activity
    elapsed = (end_ref - started) if (started is not None and end_ref is not None) else None
    active = sum(c.seconds or 0.0 for c in cells)
    timed = [c.seconds for c in cells if c.seconds is not None]

    stats: dict[str, PolicyStats] = {p: PolicyStats() for p in policies}
    for c in cells:
        ps = stats.setdefault(c.policy, PolicyStats())
        ps.done += 1
        ps.passed += int(c.passed)
        ps.cost_usd += c.cost_usd
        ps.router_cost_usd += c.router_cost_usd
        ps.escalations += c.escalations
        ps.errors += c.errors
    headline = sum(ps.cost_usd for ps in stats.values())
    router = sum(ps.router_cost_usd for ps in stats.values())

    pauses: dict[str, int] = {}
    for p in _read_jsonl(run_dir / "pauses.jsonl"):
        reason = str(p.get("reason") or "other")
        pauses[reason] = pauses.get(reason, 0) + 1

    eta = eta_seconds(cells, remaining, window) if state not in TERMINAL_STATES else None
    projected = projected_spend(spent, cells, remaining, window)
    return RunStatus(
        run_dir=str(run_dir),
        harness=harness,
        experiment=meta.get("experiment"),
        config_path=str(run_dir / "config.toml") if (run_dir / "config.toml").exists() else None,
        git_sha=meta.get("git_sha"),
        provenance=_provenance(meta, harness),
        state=state,
        alive=alive,
        pid=pid,
        heartbeat_age_s=(now - hb_ts) if hb_ts is not None else None,
        current=str(hb.get("current") or ""),
        message=str(hb.get("message") or ""),
        total=total,
        done=done,
        started_at=started,
        elapsed_s=elapsed,
        active_s=active,
        eta_s=eta,
        seconds_per_cell=(sum(timed) / len(timed)) if timed else None,
        spent_usd=spent,
        budget_usd=budget,
        burn_usd_per_hour=burn_rate_per_hour(cells, window),
        projected_usd=projected,
        trips_budget=(projected > budget) if (projected is not None and budget) else None,
        policies=stats,
        escalations=sum(c.escalations for c in cells),
        router_share=(router / headline) if headline > 0 else None,
        provider_errors=sum(c.errors for c in cells),
        pauses=pauses,
        set_aside=len(_read_jsonl(run_dir / "outcomes.poisoned.jsonl")),
        resumes=len(meta.get("resumes") or []),
    )


# -- discovery ---------------------------------------------------------------------


def _git_toplevel(cwd: Path) -> Path | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    common = Path(out.stdout.strip())
    return common.parent if common.name == ".git" else None


def _git_worktrees(cwd: Path) -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "worktree", "list", "--porcelain"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    return [Path(line[9:]) for line in out.stdout.splitlines() if line.startswith("worktree ")]


def search_roots(cwd: str | Path | None = None) -> list[Path]:
    """The main checkout, every git worktree of it, ``.claude/worktrees/*``
    and ``cwd`` itself: each may hold its own git-ignored ``results/``."""
    cwd = Path(cwd or Path.cwd()).resolve()
    roots: list[Path] = [cwd]
    main = _git_toplevel(cwd)
    if main is not None:
        roots.append(main)
        roots.extend(sorted((main / ".claude" / "worktrees").glob("*")))
    roots.extend(_git_worktrees(cwd))
    seen: set[Path] = set()
    unique: list[Path] = []
    for r in roots:
        r = r.resolve()
        if r not in seen and r.is_dir():
            seen.add(r)
            unique.append(r)
    return unique


def find_runs(roots: Iterable[Path]) -> list[Path]:
    runs: set[Path] = set()
    for root in roots:
        for meta in Path(root).glob("results/*/*/meta.json"):
            runs.add(meta.parent.resolve())
    return sorted(runs)


def _last_touched(run_dir: Path) -> float:
    times = []
    for name in (HEARTBEAT, "outcomes.jsonl", "sessions.jsonl", "calls.jsonl", "meta.json"):
        with contextlib.suppress(OSError):
            times.append((run_dir / name).stat().st_mtime)
    return max(times, default=0.0)


def pick_run(
    runs: Iterable[Path], alive_check: Callable[[int | None], bool] = pid_alive
) -> tuple[Path | None, list[Path]]:
    """The most recent active run (live heartbeat, process alive), else the most
    recently touched run; plus every active run found."""
    runs = list(runs)
    active: list[tuple[float, Path]] = []
    for r in runs:
        hb = _read_json(r / HEARTBEAT)
        pid = hb.get("pid") if isinstance(hb.get("pid"), int) else None
        if hb.get("state") in LIVE_STATES and alive_check(pid):
            active.append((_num(hb.get("ts")), r))
    active.sort(reverse=True)
    if active:
        return active[0][1], [r for _, r in active]
    if not runs:
        return None, []
    return max(runs, key=_last_touched), []


# -- rendering ---------------------------------------------------------------------


def _dur(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m" if h else (f"{m}m{s:02d}s" if m else f"{s}s")


def _usd(v: float | None) -> str:
    return "-" if v is None else f"${v:,.2f}"


def _pct(v: float | None) -> str:
    return "-" if v is None else f"{v * 100:.0f}%"


def progress_bar(done: int, total: int | None, width: int = 30) -> str:
    if not total:
        return "[" + "?" * width + "]"
    filled = min(width, int(width * done / total))
    return "[" + "#" * filled + "." * (width - filled) + "]"


def render(st: RunStatus, others: list[Path] | None = None) -> str:
    lines: list[str] = []
    live = (
        "alive"
        if st.alive
        else ("process gone" if st.alive is False else "no heartbeat (older run or not started)")
    )
    lines.append(f"{st.experiment or '?'}  [{st.harness}]  {st.run_dir}")
    lines.append(
        f"state: {st.state}  ({live}"
        + (f", pid {st.pid}" if st.pid else "")
        + (f", heartbeat {_dur(st.heartbeat_age_s)} ago" if st.heartbeat_age_s is not None else "")
        + ")"
    )
    if st.message:
        lines.append(f"  {st.message}")
    pct = st.percent
    lines.append(
        f"{progress_bar(st.done, st.total)} {st.done}/{st.total if st.total else '?'} cells"
        + (f"  {pct:.1f}%" if pct is not None else "")
    )
    if st.current:
        lines.append(f"current: {st.current}")
    lines.append(
        f"time: elapsed {_dur(st.elapsed_s)}  active {_dur(st.active_s)}  "
        f"ETA {_dur(st.eta_s)}  per cell {_dur(st.seconds_per_cell)}"
    )
    budget_line = f"spend: {_usd(st.spent_usd)}"
    if st.budget_usd is not None:
        share = st.spent_usd / st.budget_usd if st.budget_usd else None
        budget_line += f" of {_usd(st.budget_usd)} ({_pct(share)})"
    budget_line += f"  burn {_usd(st.burn_usd_per_hour)}/h  projected {_usd(st.projected_usd)}"
    if st.trips_budget:
        budget_line += "  WILL HIT THE BUDGET at this rate"
    lines.append(budget_line)
    lines.append("quality so far:")
    width = max([16, *(len(n) for n in st.policies)])
    lines.append(f"  {'policy':<{width}} {'done':>5} {'pass':>6} {'$/completed':>12} {'esc':>4}")
    for name, ps in st.policies.items():
        lines.append(
            f"  {name:<{width}} {ps.done:>5} {_pct(ps.pass_rate):>6} "
            f"{_usd(ps.cost_per_completed):>12} {ps.escalations:>4}"
        )
    lines.append(f"  escalations {st.escalations}  router overhead share {_pct(st.router_share)}")
    pause_txt = ", ".join(f"{k} {v}" for k, v in sorted(st.pauses.items())) or "none"
    lines.append(
        f"health: provider errors {st.provider_errors}  pauses/retries: {pause_txt}  "
        f"set aside on resume {st.set_aside}  resumes {st.resumes}"
    )
    lines.append(
        f"provenance: git {(st.git_sha or '?')[:12]}  config {st.config_path or '-'}  "
        f"{st.provenance}"
    )
    extra = [str(o) for o in (others or []) if str(o) != st.run_dir]
    if extra:
        lines.append("other active runs: " + ", ".join(extra))
    return "\n".join(lines)


def main(
    run_dir: str | None,
    *,
    watch: bool = False,
    interval: float = 5.0,
    as_json: bool = False,
    window: int = DEFAULT_WINDOW,
    out: Any = None,
) -> int:
    out = out or sys.stdout
    others: list[Path] = []
    if run_dir:
        target = Path(run_dir)
    else:
        picked, others = pick_run(find_runs(search_roots()))
        if picked is None:
            print("no runs found under results/ in this checkout or its worktrees", file=out)
            return 1
        target = picked
    try:
        while True:
            st = load_status(target, window=window)
            if as_json:
                # --watch --json is NDJSON: one compact object per refresh, so the stream
                # stays machine-readable. A single --json read keeps the indented document.
                text = json.dumps(st.to_dict(), indent=None if watch else 2, default=str)
            else:
                text = render(st, others)
            if watch and not as_json:
                out.write("\x1b[H\x1b[2J" + text + "\n")
                out.flush()
            else:
                print(text, file=out)
            if not watch or st.state not in LIVE_STATES:
                return 0
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0
    except FileNotFoundError as e:
        print(str(e), file=out)
        return 1
