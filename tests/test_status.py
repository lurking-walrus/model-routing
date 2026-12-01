"""``model-routing status``: ETA / burn-rate maths, heartbeat, discovery, and
end-to-end reads of fake dispatch and single-turn runs (finished, resumed,
paused on a usage limit)."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any

import pytest
from test_dispatch_runner import (
    RecordingProvider,
    _budget_cfg,
    _one_cell_cost,
    _run_budget,
    always_pass_grader,
    fake_sandbox_factory,
    make_task,
)

from model_routing import status as st
from model_routing.dispatch.runner import load_dispatch_config, run_dispatch
from model_routing.dispatch.types import AgentResult
from model_routing.status import Cell
from model_routing.types import Usage


def cell(policy: str, end: float, seconds: float | None, spend: float = 1.0, **kw: Any) -> Cell:
    c = Cell(
        policy=policy,
        task_id=kw.get("task_id", "t"),
        trial=0,
        passed=kw.get("passed", True),
        cost_usd=spend,
        spend_usd=spend,
        router_cost_usd=0.0,
        escalations=0,
        errors=0,
        start=end - (seconds or 0.0),
        end=end,
    )
    c.seconds = seconds
    return c


# -- ETA / burn rate ---------------------------------------------------------------


def test_trailing_mean_uses_only_the_window():
    assert st.trailing_mean([], 3) is None
    assert st.trailing_mean([100.0, 1.0, 2.0, 3.0], 3) == 2.0


def test_eta_empty_run_is_unknown_and_finished_run_is_zero():
    assert st.eta_seconds([], {"A": 4}) is None
    assert st.eta_seconds([], {"A": 0}) == 0.0
    assert st.eta_seconds([], {}) == 0.0


def test_eta_costs_each_policy_at_its_own_pace():
    cells = [cell("fast", 10, 10), cell("fast", 20, 10), cell("slow", 120, 100)]
    # fast: 3 left x 10s, slow: 2 left x 100s
    assert st.eta_seconds(cells, {"fast": 3, "slow": 2}) == pytest.approx(230.0)


def test_eta_early_run_falls_back_to_overall_trailing_mean():
    cells = [cell("A", 10, 10), cell("A", 40, 30)]
    # A: its own mean (20s); B has no cells yet: costed at the overall mean (20s)
    assert st.eta_seconds(cells, {"A": 1, "B": 2}) == pytest.approx(20 + 2 * 20)


def test_eta_trailing_window_forgets_old_cells():
    cells = [cell("A", i * 100, 1000 if i == 0 else 10) for i in range(5)]
    assert st.eta_seconds(cells, {"A": 1}, window=3) == pytest.approx(10.0)


def test_cell_seconds_exclude_a_resume_gap():
    run_start = 0.0
    a = cell("A", 50, None)
    a.start = 40.0  # 10s of setup before the first session counts (contiguous)
    b = cell("A", 100, None)
    b.start = 60.0
    # killed after b, resumed an hour later
    c = cell("A", 3700 + 30, None)
    c.start = 3700.0
    st.attribute_cell_seconds([c, a, b], run_start)
    assert a.seconds == 50.0
    assert b.seconds == 50.0
    assert c.seconds == 30.0  # the hour-long gap is not cell time


def test_burn_rate_and_projection():
    cells = [cell("A", 3600, 1800, spend=1.0), cell("A", 7200, 1800, spend=3.0)]
    assert st.burn_rate_per_hour(cells) == pytest.approx(4.0)
    assert st.burn_rate_per_hour([]) is None
    assert st.burn_rate_per_hour([cell("A", 1, 0.0)]) is None
    # 2 cells left at the trailing mean spend of $2
    assert st.projected_spend(4.0, cells, {"A": 2}) == pytest.approx(8.0)
    assert st.projected_spend(4.0, [], {"A": 2}) is None
    assert st.projected_spend(4.0, [], {"A": 0}) == 4.0


def test_remaining_by_policy():
    cells = [cell("A", 1, 1), cell("A", 2, 1), cell("B", 3, 1)]
    assert st.remaining_by_policy(6, ["A", "B"], cells) == {"A": 1, "B": 2}
    assert st.remaining_by_policy(7, ["A", "B"], cells) == {"*": 4}
    assert st.remaining_by_policy(None, ["A"], cells) == {}


# -- heartbeat ---------------------------------------------------------------------


def test_heartbeat_is_atomic_and_never_raises(tmp_path: Path):
    st.write_heartbeat(tmp_path, state="running", total=3)
    hb = json.loads((tmp_path / st.HEARTBEAT).read_text())
    assert hb["pid"] == os.getpid() and hb["state"] == "running" and hb["total"] == 3
    assert not list(tmp_path.glob(".progress.*"))
    st.write_heartbeat(tmp_path / "missing", state="running")  # no error


def test_pid_alive():
    assert st.pid_alive(os.getpid())
    assert not st.pid_alive(None)
    assert not st.pid_alive(0)


# -- end to end: dispatch ----------------------------------------------------------


def test_status_of_a_finished_fake_dispatch_run(tmp_path: Path):
    tasks = [make_task(f"t{i}") for i in range(3)]
    out = _run_budget(tmp_path, tasks, 100.0)
    s = st.load_status(out)
    assert s.harness == "dispatch"
    assert s.state == "done" and s.alive is True
    assert (s.done, s.total) == (3, 3)
    assert s.eta_s is None
    assert s.spent_usd > 0
    assert s.policies["B"].done == 3 and s.policies["B"].pass_rate == 1.0
    assert s.policies["B"].cost_per_completed is not None
    assert s.provenance.startswith("exploratory")
    text = st.render(s)
    assert "3/3 cells" in text and "state: done" in text


def test_status_without_heartbeat_derives_from_files(tmp_path: Path):
    tasks = [make_task(f"t{i}") for i in range(2)]
    out = _run_budget(tmp_path, tasks, 100.0)
    (out / st.HEARTBEAT).unlink()
    s = st.load_status(out)
    assert (s.done, s.total) == (2, 2)  # total from meta: n_tasks x trials x policies
    assert s.state == "done" and s.alive is None


def test_status_of_a_budget_paused_then_resumed_run(tmp_path: Path):
    cost = _one_cell_cost(tmp_path)
    tasks = [make_task(f"t{i}") for i in range(4)]
    out = _run_budget(tmp_path, tasks, cost * 1.5)
    paused = st.load_status(out)
    assert paused.state == "paused" and (paused.done, paused.total) == (2, 4)
    assert paused.pauses == {"budget": 1}
    assert paused.eta_s is not None and paused.eta_s >= 0
    assert paused.trips_budget is True
    # the process that wrote the heartbeat is gone
    gone = st.load_status(out, alive_check=lambda pid: False)
    assert gone.state == "stopped"

    cfg = load_dispatch_config(_budget_cfg(tmp_path))
    run_dispatch(
        cfg,
        out_dir=out,
        budget_usd=100.0,
        resume=True,
        task_loader=lambda path, sample=None, seed=0: tasks,
        sandbox_factory=fake_sandbox_factory,
        grader=always_pass_grader,
        agent_provider_factory=lambda name, env=None: RecordingProvider(),
        verbose=False,
    )
    s = st.load_status(out)
    assert s.state == "done" and (s.done, s.total) == (4, 4)
    assert s.resumes == 1
    assert s.budget_usd == 100.0


class LimitAfterFirstCell(RecordingProvider):
    def run(self, model: str, prompt: str, **kw: Any) -> AgentResult:
        if len(self.calls) >= 1:
            self.calls.append({"model": model})
            return AgentResult(
                output="",
                usage=Usage(),
                duration_ms=1,
                error="usage_limit",
                raw={"usage_limit_reset_at": 4102444800.0},
            )
        return super().run(model, prompt, **kw)


def test_status_of_a_usage_limit_pause(tmp_path: Path):
    tasks = [make_task(f"t{i}") for i in range(3)]
    cfg = load_dispatch_config(_budget_cfg(tmp_path))
    out = tmp_path / "run"
    provider = LimitAfterFirstCell()
    run_dispatch(
        cfg,
        out_dir=out,
        budget_usd=100.0,
        task_loader=lambda path, sample=None, seed=0: tasks,
        sandbox_factory=fake_sandbox_factory,
        grader=always_pass_grader,
        agent_provider_factory=lambda name, env=None: provider,
        verbose=False,
        sleep=lambda s: None,
    )
    s = st.load_status(out)
    assert s.state == "paused"
    assert (s.done, s.total) == (1, 3)
    assert s.pauses.get("usage_limit", 0) >= 1
    assert "usage limit" in s.message
    assert "usage_limit" in st.render(s)


# -- end to end: single turn -------------------------------------------------------


def test_status_of_a_single_turn_run(tmp_path: Path):
    from test_runner_and_routers import _write_config

    from model_routing.pricing import PriceTable
    from model_routing.providers import FakeProvider
    from model_routing.single_turn.config import load_config
    from model_routing.single_turn.runner import Runner

    cfg = load_config(_write_config(tmp_path))
    out = tmp_path / "run"
    runner = Runner(
        cfg,
        {"fake": FakeProvider()},
        PriceTable.load(),
        out,
        limit=2,
        routers_filter=("all_cheap",),
        verbose=False,
    )
    runner.run()
    s = st.load_status(out)
    assert s.harness == "single_turn"
    assert s.state == "done"
    assert (s.done, s.total) == (2, 2)
    assert list(s.policies) == ["all_cheap"]


# -- discovery / CLI ---------------------------------------------------------------


def _fake_run(root: Path, name: str, hb: dict[str, Any] | None) -> Path:
    run = root / "results" / "exp" / name
    run.mkdir(parents=True)
    (run / "meta.json").write_text(json.dumps({"experiment": "exp", "n_tasks": 1, "trials": 1}))
    if hb is not None:
        (run / st.HEARTBEAT).write_text(json.dumps(hb))
    return run


def test_discovery_prefers_the_newest_live_run_across_worktrees(tmp_path: Path):
    main = tmp_path / "main"
    wt = main / ".claude" / "worktrees" / "w1"
    old = _fake_run(main, "old", {"state": "done", "pid": 1, "ts": 1})
    live_a = _fake_run(wt, "a", {"state": "running", "pid": 11, "ts": 100})
    live_b = _fake_run(main, "b", {"state": "paused", "pid": 12, "ts": 200})
    dead = _fake_run(wt, "dead", {"state": "running", "pid": 13, "ts": 300})
    runs = st.find_runs([main, wt])
    assert set(runs) == {p.resolve() for p in (old, live_a, live_b, dead)}
    picked, active = st.pick_run(runs, alive_check=lambda pid: pid in (11, 12))
    assert picked == live_b.resolve()
    assert active == [live_b.resolve(), live_a.resolve()]
    picked, active = st.pick_run([old.resolve()], alive_check=lambda pid: False)
    assert picked == old.resolve() and active == []
    assert st.pick_run([]) == (None, [])


def test_search_roots_include_claude_worktrees(tmp_path: Path, monkeypatch):
    wt = tmp_path / ".claude" / "worktrees" / "w1"
    wt.mkdir(parents=True)
    monkeypatch.setattr(st, "_git_toplevel", lambda cwd: tmp_path)
    monkeypatch.setattr(st, "_git_worktrees", lambda cwd: [])
    roots = st.search_roots(tmp_path)
    assert tmp_path.resolve() in roots and wt.resolve() in roots


def test_main_json_and_missing_run(tmp_path: Path):
    out = _run_budget(tmp_path, [make_task("t0")], 100.0)
    buf = io.StringIO()
    assert st.main(str(out), as_json=True, out=buf) == 0
    data = json.loads(buf.getvalue())
    assert data["done"] == 1 and data["percent"] == 100.0
    assert data["policies"]["B"]["pass_rate"] == 1.0
    buf = io.StringIO()
    assert st.main(str(tmp_path / "nope"), out=buf) == 1


def test_watch_stops_when_the_run_is_over(tmp_path: Path):
    out = _run_budget(tmp_path, [make_task("t0")], 100.0)
    buf = io.StringIO()
    assert st.main(str(out), watch=True, interval=0, out=buf) == 0
    assert buf.getvalue().startswith("\x1b[H\x1b[2J")


def test_watch_json_is_ndjson(tmp_path: Path, monkeypatch):
    out = _run_budget(tmp_path, [make_task("t0")], 100.0)
    real = st.load_status
    states = iter(["running", "running", "done"])

    def fake_load(target: Path, *, window: int):
        status = real(target, window=window)
        status.state = next(states)
        return status

    monkeypatch.setattr(st, "load_status", fake_load)
    buf = io.StringIO()
    assert st.main(str(out), watch=True, as_json=True, interval=0, out=buf) == 0
    lines = buf.getvalue().splitlines()
    assert len(lines) == 3
    assert [json.loads(line)["state"] for line in lines] == ["running", "running", "done"]
    assert "\x1b[" not in buf.getvalue()


def test_cli_status_subcommand(tmp_path: Path, capsys):
    from model_routing.cli import main as cli_main

    out = _run_budget(tmp_path, [make_task("t0")], 100.0)
    assert cli_main(["status", str(out)]) == 0
    assert "1/1 cells" in capsys.readouterr().out
