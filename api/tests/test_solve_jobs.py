"""S07 AC-03 .. AC-16: snapshots, jobs, worker, results."""

from __future__ import annotations

import json
import threading
import time
import uuid
from typing import Any

import psycopg
import pytest
from conftest import Api, World, assert_problem
from fastapi import FastAPI
from nsched_engine.problem.fingerprint import fingerprint
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveResult
from wardkit import BASE_RULES, B, entry, make_period, small_ward

from nsched_api.db import connect_dicts
from nsched_api.worker import Worker


def solve_job(ward, period, **body: Any):
    return ward.api.post(f"{ward.base}/periods/{period['id']}/solve-jobs", body or {})


def worker(app: FastAPI, **kw: Any) -> Worker:
    return Worker(app.state.db, **kw)


def job(ward, job_id: str) -> dict[str, Any]:
    resp = ward.api.get(f"{ward.base}/solve-jobs/{job_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


# -- snapshots ------------------------------------------------------------------------------


def test_snapshot_contents(head: Api, world: World) -> None:
    """AC-03, AC-04, AC-06."""
    rules = [*BASE_RULES]
    rules[2] = entry(
        "cov-N-senior",
        "T02",
        {"staff": {"labels_any": ["N3", "N4"]}, "shifts": {"codes": ["N"]}, "min": 1},
    )
    ward = small_ward(head, world, rules=rules, extra_shifts=(B,))
    limited = ward.staff[1]
    head.patch(f"{ward.base}/staff/{limited['id']}", {"expected_version": 1, "sites": ["main"]})
    period = make_period(ward, holidays=["2026-12-12"])
    base = f"{ward.base}/periods/{period['id']}/requests"
    head.post(
        base,
        {
            "staff_id": limited["id"],
            "kind": "leave",
            "start_date": "2026-12-08",
            "end_date": "2026-12-09",
        },
    )
    head.post(
        base,
        {
            "staff_id": ward.staff[2]["id"],
            "kind": "wish",
            "start_date": "2026-12-15",
            "end_date": "2026-12-16",
            "wish_mode": "prefer",
            "wish_target": "rest",
        },
    )

    created = solve_job(ward, period)
    assert created.status_code == 202, created.text
    body = created.json()
    snap = head.get(f"{ward.base}/solve-jobs/{body['id']}/input").json()
    problem = snap["problem"]
    text = json.dumps(problem, ensure_ascii=False)
    assert "合成" not in text and "E00" not in text  # AC-04: no names, no employee numbers
    assert {s["id"] for s in problem["staff"]} == {s["code"] for s in ward.staff}
    by_id = {r["id"]: r for r in problem["rules"]}
    assert by_id["cov-N-senior"]["params"]["staff"]["labels_any"] == ["N3"]  # AC-06
    leave = [r for r in problem["rules"] if r["template"] == "T04"]
    assert leave and leave[0]["params"]["staff"] == {"ids": [limited["code"]]}
    assert leave[0]["params"]["ranges"] == [{"start": "2026-12-08", "end": "2026-12-09"}]
    wish = [r for r in problem["rules"] if r["template"] == "T11"][0]
    assert wish["priority"] == "normal" and wish["params"]["shifts"] == {"states": ["rest"]}
    assert by_id[f"site-{limited['code']}"]["params"]["shifts"] == {"sites": ["branch"]}
    assert problem["horizon"]["holidays"] == ["2026-12-12"]
    parsed = parse_problem(problem)
    assert parsed.problem is not None
    assert snap["fingerprint"] == fingerprint(parsed.problem)
    assert snap["rule_set_version"] == 1 and snap["requests_version"] == 2


def test_invalid_snapshot_creates_no_job(head: Api, world: World, owner: psycopg.Connection):
    """AC-05, AC-06: a selector left empty after pruning is reported."""
    rules = [
        *BASE_RULES,
        entry(
            "n4-only",
            "T02",
            {"staff": {"labels_any": ["N4"]}, "shifts": {"codes": ["A"]}, "min": 1},
        ),
    ]
    ward = small_ward(head, world, rules=rules)
    period = make_period(ward)
    body = assert_problem(solve_job(ward, period), 422, "PROBLEM_INVALID")
    assert any(e["code"] == "EMPTY_SELECTION" for e in body["errors"])
    assert owner.execute("SELECT count(*) FROM solve_job").fetchone() == (0,)


def test_history_tail_comes_from_the_previous_period(app: FastAPI, head: Api, world: World):
    """S07-Q5: the adjacent previous period's current roster feeds the history tail."""
    ward = small_ward(head, world)
    first = make_period(ward, "2026-11-23", "2026-12-06")
    created = solve_job(ward, first).json()
    worker(app).run_once()
    assert job(ward, created["id"])["result"]["adopted"] is True
    second = make_period(ward)
    snap = head.get(f"{ward.base}/solve-jobs/{solve_job(ward, second).json()['id']}/input").json()
    tail = snap["problem"]["history"]["tail"]
    assert {c["date"] for c in tail} == {f"2026-11-{d}" for d in range(23, 31)} | {
        f"2026-12-0{d}" for d in range(1, 7)
    }
    assert len(tail) == 14 * len(ward.staff)


# -- jobs and claiming ---------------------------------------------------------------------


def test_one_active_job_per_period(head: Api, world: World) -> None:
    """AC-07."""
    ward = small_ward(head, world)
    period = make_period(ward)
    first = solve_job(ward, period)
    assert first.status_code == 202 and first.json()["status"] == "queued"
    assert_problem(solve_job(ward, period), 409, "JOB_ALREADY_ACTIVE")


def _claim(dsn: str, worker_id: str) -> tuple[Any, Any] | None:
    with connect_dicts(dsn) as conn:
        row = conn.execute("SELECT * FROM claim_solve_job(%s, 60)", (worker_id,)).fetchone()
    return (row["job_id"], row["tenant_id"]) if row and row["job_id"] else None


def test_claims_are_exclusive(head: Api, world: World, app_dsn: str) -> None:
    """AC-08: concurrent claimers never get the same job; no RLS bypass role needed."""
    ward = small_ward(head, world)
    ids = set()
    for start, end in (
        ("2026-12-07", "2026-12-13"),
        ("2026-12-14", "2026-12-20"),
        ("2026-12-21", "2026-12-27"),
    ):
        ids.add(uuid.UUID(solve_job(ward, make_period(ward, start, end)).json()["id"]))
    results: list[Any] = [None] * 8
    barrier = threading.Barrier(8)

    def claim(i: int) -> None:
        barrier.wait()
        results[i] = _claim(app_dsn, f"w{i}")

    threads = [threading.Thread(target=claim, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    claimed = [r[0] for r in results if r]
    assert sorted(claimed) == sorted(ids)
    assert all(r[1] == world.tenant for r in results if r)


def test_expired_leases_are_retried_then_failed(
    head: Api, world: World, app_dsn: str, owner: psycopg.Connection
) -> None:
    """AC-10."""
    ward = small_ward(head, world)
    created = solve_job(ward, make_period(ward)).json()
    assert _claim(app_dsn, "crashed-1") is not None
    assert _claim(app_dsn, "other") is None  # lease still valid
    owner.execute("UPDATE solve_job SET lease_until = now() - interval '1 second'")
    assert _claim(app_dsn, "crashed-2") is not None
    assert job(ward, created["id"])["attempts"] == 2
    owner.execute("UPDATE solve_job SET lease_until = now() - interval '1 second'")
    assert _claim(app_dsn, "late") is None
    failed = job(ward, created["id"])
    assert failed["status"] == "failed" and "重新生成" in failed["error"]


# -- worker and results --------------------------------------------------------------------


def test_worker_writes_an_adopted_roster(app: FastAPI, head: Api, world: World) -> None:
    """AC-09, AC-12, AC-15, AC-16."""
    ward = small_ward(head, world)
    period = make_period(ward)
    created = solve_job(ward, period).json()
    assert worker(app).run_once() == uuid.UUID(created["id"])
    done = job(ward, created["id"])
    assert done["status"] == "succeeded"
    result = done["result"]
    assert result["status"] in {"optimal", "time_limit"}
    assert result["publishable"] is True and result["roster_version"] == 1
    assert result["adopted"] is True
    assert done["time_limit_s"] == 25 and done["elapsed_s"] is not None

    roster = head.get(f"{ward.base}/periods/{period['id']}/rosters/1").json()
    assert roster["source"] == "solve" and roster["hard_violations"] == 0
    assert roster["is_head"] is True and roster["stale"] is False
    assert len(roster["dates"]) == 14 and set(roster["cells"]) == {s["code"] for s in ward.staff}
    assert head.get(f"{ward.base}/periods/{period['id']}").json()["roster_version"] == 1

    # AC-16: rule changes make the version stale
    head.put(f"{ward.base}/rule-set", {"expected_version": 1, "rules": BASE_RULES[:2]})
    assert head.get(f"{ward.base}/periods/{period['id']}/rosters/1").json()["stale"] is True


def test_worker_keeps_benchmark_trace_disabled_and_persists_only_scalar_stats(
    app: FastAPI, head: Api, world: World
) -> None:
    """S18: production jobs keep full traces out of the worker and database."""
    ward = small_ward(head, world)
    period = make_period(ward)
    created = solve_job(ward, period).json()
    seen: dict[str, Any] = {}

    def fake_solve(problem, options):
        seen["capture_trace"] = options.capture_trace
        seen["budget_strategy"] = options.budget_strategy
        seen["hint_mode"] = options.hint_mode
        seen["initial_hint"] = options.initial_hint
        seen["optimized_rule_ids"] = options.optimized_rule_ids
        return SolveResult(
            "error",
            None,
            False,
            "synthetic solver error",
            stats={
                "stats_schema_version": "nsched-solve-stats/v3",
                "search_seed": 0,
                "nested_trace_data": {"snapshots": 1},
                "feasibility_budget_mode": "remaining",
                "feasibility_remaining_before_s": 7.125,
            },
        )

    assert worker(app, solve_fn=fake_solve).run_once() == uuid.UUID(created["id"])
    result = job(ward, created["id"])["result"]

    assert seen == {
        "capture_trace": False,
        "budget_strategy": "current",
        "hint_mode": "current_assignment",
        "initial_hint": None,
        "optimized_rule_ids": None,
    }
    assert result["stats"] == {
        "stats_schema_version": "nsched-solve-stats/v3",
        "search_seed": 0,
        "feasibility_budget_mode": "remaining",
        "feasibility_remaining_before_s": 7.125,
    }
    assert "trace" not in result
    assert head.get(f"{ward.base}/periods/{period['id']}/rosters").json() == []


def test_result_is_a_candidate_when_the_roster_moved(
    app: FastAPI, head: Api, world: World, owner: psycopg.Connection
) -> None:
    """AC-15."""
    ward = small_ward(head, world)
    period = make_period(ward)
    solve_job(ward, period)
    worker(app).run_once()
    second = solve_job(ward, period).json()
    owner.execute(  # someone else moves the current roster meanwhile (S08 manual save)
        "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, source, cells, "
        "rule_set_version, config_version, requests_version, hard_violations, publishable) "
        "SELECT gen_random_uuid(), tenant_id, ward_id, period_id, 2, 'manual', cells, "
        "rule_set_version, config_version, requests_version, 0, true FROM roster_version"
    )
    owner.execute("UPDATE schedule_period SET roster_version = 2")
    worker(app).run_once()
    result = job(ward, second["id"])["result"]
    assert result["roster_version"] == 3 and result["adopted"] is False
    path = f"{ward.base}/periods/{period['id']}/rosters/3/adopt"
    assert_problem(head.post(path, {"expected_version": 1}), 409, "VERSION_CONFLICT")
    adopted = head.post(path, {"expected_version": 2})
    assert adopted.status_code == 200 and adopted.json()["roster_version"] == 3
    versions = head.get(f"{ward.base}/periods/{period['id']}/rosters").json()
    assert [(v["version"], v["is_head"]) for v in versions] == [(3, True), (2, False), (1, False)]


def test_infeasible_gives_diagnosis_and_no_roster(app: FastAPI, head: Api, world: World):
    """AC-13."""
    rules = [*BASE_RULES]
    rules[0] = entry("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 7}, label="白班至少 7 人")
    ward = small_ward(head, world, rules=rules)
    period = make_period(ward)
    created = solve_job(ward, period).json()
    worker(app).run_once()
    result = job(ward, created["id"])["result"]
    assert result["status"] == "infeasible" and result["publishable"] is False
    assert result["roster_version"] is None
    diagnosis = result["diagnosis"]
    assert diagnosis["publishable"] is False
    assert diagnosis["conflicts"] and "cov-A" in diagnosis["conflicts"][0]["rule_ids"]
    assert 1 <= len(diagnosis["suggestions"]) <= 3
    assert all(s["publishable"] is False for s in diagnosis["suggestions"])
    assert head.get(f"{ward.base}/periods/{period['id']}/rosters").json() == []


def test_infeasible_gaps_name_the_unavailable_people(app: FastAPI, head: Api, world: World):
    """AC-13: a coverage gap says which day, which shift, how many, and who is excluded."""
    ward = small_ward(
        head,
        world,
        n_staff=3,
        rules=[
            entry("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 2}, label="白班至少 2 人")
        ],
    )
    period = make_period(ward)
    for person in ward.staff[:2]:
        head.post(
            f"{ward.base}/periods/{period['id']}/requests",
            {
                "staff_id": person["id"],
                "kind": "leave",
                "start_date": "2026-12-10",
                "end_date": "2026-12-10",
            },
        )
    # A failed creation must show its status and body, not a KeyError on the missing id.
    response = solve_job(ward, period)
    assert response.status_code == 202, (
        f"job creation returned {response.status_code}: {response.text}"
    )
    created = response.json()
    worker(app).run_once()
    gaps = job(ward, created["id"])["result"]["diagnosis"]["gaps"]
    assert len(gaps) == 1
    gap = gaps[0]
    assert (gap["date"], gap["required"], gap["available"], gap["shortfall"]) == (
        "2026-12-10",
        2,
        1,
        1,
    )
    assert sorted(e["staff"] for e in gap["excluded"]) == sorted(s["code"] for s in ward.staff[:2])
    assert all(e["reason"] == "请假" for e in gap["excluded"])


@pytest.mark.parametrize("outcome", ["unknown", "error", "raise"])
def test_unknown_error_and_crash_write_no_roster(
    app: FastAPI, head: Api, world: World, outcome: str
) -> None:
    """AC-14."""
    ward = small_ward(head, world)
    period = make_period(ward)
    created = solve_job(ward, period).json()

    def fake_solve(problem, options):
        if outcome == "raise":
            raise RuntimeError("boom")
        return SolveResult(outcome, None, False, f"solver said {outcome}")  # type: ignore[arg-type]

    worker(app, solve_fn=fake_solve).run_once()
    done = job(ward, created["id"])
    if outcome == "raise":
        assert done["status"] == "failed" and done["result"] is None
        assert "boom" not in (done["error"] or "") and done["error"]
    else:
        assert done["status"] == "succeeded"
        assert done["result"]["status"] == outcome and done["result"]["roster_version"] is None
        assert done["result"]["message"]
    assert head.get(f"{ward.base}/periods/{period['id']}/rosters").json() == []


def test_cancel_queued_and_running(app: FastAPI, head: Api, world: World, app_dsn: str) -> None:
    """AC-11."""
    ward = small_ward(head, world)
    period = make_period(ward)
    queued = solve_job(ward, period).json()
    resp = head.post(f"{ward.base}/solve-jobs/{queued['id']}/cancel", {})
    assert resp.status_code == 200 and resp.json()["status"] == "cancelled"
    assert worker(app).run_once() is None

    running = solve_job(ward, period).json()
    gate = threading.Event()

    def slow_solve(problem, options):
        gate.wait(10)
        from nsched_engine.solve import solve

        return solve(problem, options)

    w = worker(app, solve_fn=slow_solve, heartbeat_s=0.1)
    thread = threading.Thread(target=w.run_once)
    thread.start()
    while job(ward, running["id"])["status"] != "running":
        time.sleep(0.05)
    cancel = head.post(f"{ward.base}/solve-jobs/{running['id']}/cancel", {})
    assert cancel.status_code == 200 and cancel.json()["cancel_requested"] is True
    gate.set()
    thread.join(30)
    done = job(ward, running["id"])
    assert done["status"] == "cancelled" and done["result"] is None
    assert head.get(f"{ward.base}/periods/{period['id']}/rosters").json() == []


def test_heartbeat_keeps_the_lease(app: FastAPI, head: Api, world: World, app_dsn: str) -> None:
    """AC-09, AC-10: a long solve keeps renewing its lease, so nobody else takes it."""
    ward = small_ward(head, world)
    created = solve_job(ward, make_period(ward)).json()

    def slow_solve(problem, options):
        time.sleep(2.5)
        from nsched_engine.solve import solve

        return solve(problem, options)

    w = worker(app, solve_fn=slow_solve, lease_s=1, heartbeat_s=0.2)
    thread = threading.Thread(target=w.run_once)
    thread.start()
    time.sleep(1.5)
    running = job(ward, created["id"])
    assert running["status"] == "running" and running["elapsed_s"] >= 1
    assert _claim(app_dsn, "intruder") is None
    thread.join(60)
    assert job(ward, created["id"])["status"] == "succeeded"
    assert job(ward, created["id"])["attempts"] == 1
