"""Solve jobs: creation, serialisation, results (S07 AC-07 .. AC-16)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from nsched_engine.problem.fingerprint import fingerprint
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveResult
from psycopg.types.json import Jsonb

from nsched_api.db import Conn
from nsched_api.domain.diagnosis import diagnosis_out
from nsched_api.domain.rosters import insert_version, move_head, period_dates, roster_to_cells
from nsched_api.domain.snapshot import build
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

JOB_COLUMNS = (
    "id, period_id, input_id, status, options, base_roster_version, attempts, max_attempts, "
    "lease_until, worker_id, cancel_requested, error, created_at, started_at, finished_at"
)
RESULT_COLUMNS = (
    "status, publishable, message, stages, measures, diagnosis, stats, roster_version, adopted"
)


def time_budget(n_staff: int, requested: int | None = None) -> dict[str, int]:
    """Seconds for solving and for diagnosis (S07-Q7)."""
    total = 25 if n_staff <= 50 else 50 if n_staff <= 100 else 110
    if requested is not None:
        total = min(total, requested)
    return {
        "time_limit_s": total,
        "solve_s": max(1, total - 3),
        "diagnose_s": max(1, round(total * 0.6)),
    }


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None:
        return None
    return round(((end or datetime.now(UTC)) - start).total_seconds(), 1)


def job_out(row: dict[str, Any], result: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "period_id": str(row["period_id"]),
        "status": row["status"],
        "attempts": row["attempts"],
        "cancel_requested": row["cancel_requested"],
        "time_limit_s": row["options"].get("time_limit_s"),
        "elapsed_s": _seconds(row["started_at"], row["finished_at"]),
        "error": row["error"],
        "created_at": row["created_at"].isoformat(),
        "started_at": row["started_at"].isoformat() if row["started_at"] else None,
        "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
        "result": result,
    }


def load_job(conn: Conn, ward_id: uuid.UUID, job_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute(
        f"SELECT {JOB_COLUMNS} FROM solve_job WHERE id = %s AND ward_id = %s", (job_id, ward_id)
    ).fetchone()
    if row is None:
        raise ApiError(404, "JOB_NOT_FOUND", "没有找到这个生成任务")
    return row


def load_result(conn: Conn, job_id: uuid.UUID) -> dict[str, Any] | None:
    return conn.execute(
        f"SELECT {RESULT_COLUMNS} FROM solve_result WHERE job_id = %s", (job_id,)
    ).fetchone()


def create_job(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    period: dict[str, Any],
    user_id: uuid.UUID,
    requested_time_limit: int | None,
) -> dict[str, Any]:
    """Snapshot, validate, store input and job (AC-03 .. AC-07). Period row is locked."""
    active = conn.execute(
        "SELECT 1 FROM solve_job WHERE period_id = %s AND status IN ('queued', 'running')",
        (period["id"],),
    ).fetchone()
    if active:
        raise ApiError(409, "JOB_ALREADY_ACTIVE", "这个周期已有正在进行的生成任务")
    snap = build(conn, ward_id, period)
    parsed = parse_problem(snap.problem)
    if parsed.problem is None:
        raise ApiError(
            422,
            "PROBLEM_INVALID",
            "当前配置无法生成班表",
            "请按提示修改规则、人员或请假后再生成",
            [{"path": i.path, "code": str(i.code), "message": i.message} for i in parsed.issues],
        )
    input_id = uuid7()
    conn.execute(
        """
        INSERT INTO solve_input (id, tenant_id, ward_id, period_id, fingerprint, problem,
                                 rule_set_version, config_version, requests_version)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            input_id,
            tenant_id,
            ward_id,
            period["id"],
            fingerprint(parsed.problem),
            Jsonb(snap.problem),
            snap.rule_set_version,
            snap.config_version,
            snap.requests_version,
        ),
    )
    options = time_budget(len(snap.problem["staff"]), requested_time_limit)
    row = conn.execute(
        f"""
        INSERT INTO solve_job (id, tenant_id, ward_id, period_id, input_id, options,
                               base_roster_version, requested_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING {JOB_COLUMNS}
        """,
        (
            uuid7(),
            tenant_id,
            ward_id,
            period["id"],
            input_id,
            Jsonb(options),
            period["roster_version"],
            user_id,
        ),
    ).fetchone()
    assert row is not None
    return row


def write_result(
    conn: Conn,
    *,
    job: dict[str, Any],
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    input_row: dict[str, Any],
    problem: Any,
    result: SolveResult,
) -> None:
    """Persist one engine result; a feasible roster becomes a new version (AC-12 .. AC-15)."""
    version = None
    adopted = False
    if result.roster is not None and result.status in {"optimal", "feasible", "time_limit"}:
        period = conn.execute(
            "SELECT start_date, end_date FROM schedule_period WHERE id = %s FOR UPDATE",
            (job["period_id"],),
        ).fetchone()
        assert period is not None
        cells = roster_to_cells(
            result.roster, period_dates(period["start_date"], period["end_date"])
        )
        version = insert_version(
            conn,
            tenant_id=tenant_id,
            ward_id=ward_id,
            period_id=job["period_id"],
            source="solve",
            cells=cells,
            input_row=input_row,
            hard_violations=len(result.violations),
            job_id=job["id"],
        )
        adopted = move_head(conn, job["period_id"], job["base_roster_version"], version)
    diagnosis = diagnosis_out(problem, result.diagnosis) if result.diagnosis is not None else None
    stages = [
        {
            "tier": s.tier,
            "objective": s.objective,
            "bound": s.bound,
            "optimal": s.optimal,
            "seconds": round(s.seconds, 2),
        }
        for s in result.stages
    ]
    stats = {k: v for k, v in result.stats.items() if isinstance(v, int | float | str | bool)}
    conn.execute(
        """
        INSERT INTO solve_result (id, tenant_id, ward_id, job_id, status, publishable, message,
                                  stages, measures, diagnosis, stats, roster_version, adopted)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            uuid7(),
            tenant_id,
            ward_id,
            job["id"],
            result.status,
            version is not None and result.publishable,
            result.message,
            Jsonb(stages),
            Jsonb(result.measures),
            Jsonb(diagnosis) if diagnosis is not None else None,
            Jsonb(stats),
            version,
            adopted,
        ),
    )
    conn.execute(
        "UPDATE solve_job SET status = 'succeeded', finished_at = now(), lease_until = NULL "
        "WHERE id = %s",
        (job["id"],),
    )
