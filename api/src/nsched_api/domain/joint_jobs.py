"""Department joint solve jobs: transactional locks, result splitting, drift checks (S32 T3)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from nsched_engine.problem.fingerprint import fingerprint
from nsched_engine.problem.validate import ValidatedProblem, parse_problem
from nsched_engine.solve import SolveResult
from psycopg.types.json import Jsonb

from nsched_api.db import Conn
from nsched_api.domain.approvals import invalidate_active_approvals
from nsched_api.domain.config import effective_shift_segments, load_shift_types
from nsched_api.domain.diagnosis import diagnosis_out
from nsched_api.domain.issue_text import translate
from nsched_api.domain.joint_snapshot import build_joint_snapshot
from nsched_api.domain.rosters import insert_version, move_head, period_dates
from nsched_api.domain.snapshot import build as build_single_snapshot
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7
from nsched_api.jobs import store_input, time_budget

JOINT_JOB_COLUMNS = (
    "id, tenant_id, department_id, start_date, end_date, status, fingerprint, options, "
    "attempts, max_attempts, lease_until, worker_id, cancel_requested, error, "
    "result_status, publishable, result_message, stages, measures, diagnosis, stats, summary, "
    "requested_by, created_at, started_at, finished_at"
)

JOINT_WARD_COLUMNS = (
    "id, ward_id, period_id, base_roster_version, rule_set_version, config_version, "
    "requests_version, result_roster_version, adopted, stale_rejected"
)


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None:
        return None
    return round(((end or datetime.now(UTC)) - start).total_seconds(), 1)


def joint_job_out(row: dict[str, Any], wards: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "department_id": str(row["department_id"]),
        "start_date": row["start_date"].isoformat(),
        "end_date": row["end_date"].isoformat(),
        "status": row["status"],
        "attempts": row["attempts"],
        "cancel_requested": row["cancel_requested"],
        "time_limit_s": (row["options"] or {}).get("time_limit_s"),
        "elapsed_s": _seconds(row["started_at"], row["finished_at"]),
        "error": row["error"],
        "result_status": row["result_status"],
        "publishable": row["publishable"],
        "result_message": row["result_message"],
        "stages": row["stages"],
        "measures": row["measures"],
        "diagnosis": row["diagnosis"],
        "stats": row["stats"],
        "summary": row["summary"],
        "created_at": row["created_at"].isoformat(),
        "started_at": row["started_at"].isoformat() if row["started_at"] else None,
        "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
        "wards": [
            {
                "ward_id": str(w["ward_id"]),
                "period_id": str(w["period_id"]),
                "base_roster_version": w["base_roster_version"],
                "result_roster_version": w["result_roster_version"],
                "adopted": w["adopted"],
                "stale_rejected": w["stale_rejected"],
            }
            for w in wards
        ],
    }


def load_joint_job(
    conn: Conn, department_id: uuid.UUID, job_id: uuid.UUID
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    row = conn.execute(
        f"SELECT {JOINT_JOB_COLUMNS} FROM joint_solve_job WHERE id = %s AND department_id = %s",
        (job_id, department_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "JOB_NOT_FOUND", "没有找到这个联合生成任务")
    wards = conn.execute(
        f"SELECT {JOINT_WARD_COLUMNS} FROM joint_solve_job_ward "
        "WHERE joint_job_id = %s ORDER BY ward_id",
        (job_id,),
    ).fetchall()
    return row, wards


def list_joint_jobs(conn: Conn, department_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"SELECT {JOINT_JOB_COLUMNS} FROM joint_solve_job "
        "WHERE department_id = %s ORDER BY created_at DESC LIMIT 20",
        (department_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        wards = conn.execute(
            f"SELECT {JOINT_WARD_COLUMNS} FROM joint_solve_job_ward "
            "WHERE joint_job_id = %s ORDER BY ward_id",
            (row["id"],),
        ).fetchall()
        out.append(joint_job_out(row, wards))
    return out


def create_joint_job(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    department_id: uuid.UUID,
    ward_period_pairs: list[tuple[uuid.UUID, uuid.UUID]],
    user_id: uuid.UUID,
    requested_time_limit: int | None = None,
    department_load_balance_enabled: bool = True,
    max_spread: int = 0,
) -> tuple[dict[str, Any], list[dict[str, Any]], uuid.UUID]:
    """Create a joint solve job with ascending lock order (ward -> period -> solve_period_lock)."""
    ordered = sorted(ward_period_pairs, key=lambda x: (x[0], x[1]))
    ward_ids = [w for w, _p in ordered]
    period_ids = [p for _w, p in ordered]

    # Global ascending lock order: 1. ward asc, 2. schedule_period asc, 3. solve_period_lock asc
    for wid in sorted(set(ward_ids)):
        conn.execute("SELECT id FROM ward WHERE id = %s FOR UPDATE", (wid,))
    for pid in sorted(set(period_ids)):
        conn.execute("SELECT id FROM schedule_period WHERE id = %s FOR UPDATE", (pid,))

    snap = build_joint_snapshot(
        conn,
        tenant_id=tenant_id,
        department_id=department_id,
        ward_period_pairs=ordered,
        department_load_balance_enabled=department_load_balance_enabled,
        max_spread=max_spread,
    )

    parsed = parse_problem(snap.problem)
    if parsed.problem is None:
        raise ApiError(
            422,
            "PROBLEM_INVALID",
            "当前多病区联合配置无法生成班表",
            "请按提示检查各病区规则、人员或班种配置",
            [{"path": i.path, "code": str(i.code), "message": translate(i)} for i in parsed.issues],
        )

    job_id = uuid7()
    # Acquire transactional period locks in ascending period_id order
    for wid, pid in sorted(ordered, key=lambda x: x[1]):
        locked = conn.execute(
            """
            INSERT INTO solve_period_lock (period_id, tenant_id, ward_id, owner_kind, owner_job_id)
            VALUES (%s, %s, %s, 'joint', %s)
            ON CONFLICT (period_id) DO NOTHING
            RETURNING period_id
            """,
            (pid, tenant_id, wid, job_id),
        ).fetchone()
        if locked is None:
            raise ApiError(409, "JOB_ALREADY_ACTIVE", "所选病区周期已有正在进行的生成任务")

    options: dict[str, Any] = dict(time_budget(len(snap.problem["staff"]), requested_time_limit))
    options["department_load_balance_enabled"] = department_load_balance_enabled
    options["max_spread"] = max_spread
    options["staff_origin"] = {
        jid: [str(wid), wcode, orig] for jid, (wid, wcode, orig) in snap.staff_origin.items()
    }
    options["ward_code_by_id"] = {str(w.ward_id): w.ward_code for w in snap.wards}

    job_row = conn.execute(
        f"""
        INSERT INTO joint_solve_job (
            id, tenant_id, department_id, start_date, end_date, fingerprint, problem,
            options, requested_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING {JOINT_JOB_COLUMNS}
        """,
        (
            job_id,
            tenant_id,
            department_id,
            snap.start_date,
            snap.end_date,
            fingerprint(parsed.problem),
            Jsonb(snap.problem),
            Jsonb(options),
            user_id,
        ),
    ).fetchone()
    assert job_row is not None

    ward_rows: list[dict[str, Any]] = []
    for meta in snap.wards:
        wrow = conn.execute(
            f"""
            INSERT INTO joint_solve_job_ward (
                id, tenant_id, department_id, joint_job_id, ward_id, period_id,
                base_roster_version, rule_set_version, config_version, requests_version
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING {JOINT_WARD_COLUMNS}
            """,
            (
                uuid7(),
                tenant_id,
                department_id,
                job_id,
                meta.ward_id,
                meta.period_id,
                meta.base_roster_version,
                meta.rule_set_version,
                meta.config_version,
                meta.requests_version,
            ),
        ).fetchone()
        assert wrow is not None
        ward_rows.append(wrow)

    anchor_ward_id = snap.wards[0].ward_id
    return job_row, ward_rows, anchor_ward_id


def cancel_joint_job(
    conn: Conn, department_id: uuid.UUID, job_id: uuid.UUID
) -> tuple[dict[str, Any], list[dict[str, Any]], uuid.UUID]:
    row = conn.execute(
        f"SELECT {JOINT_JOB_COLUMNS} FROM joint_solve_job "
        "WHERE id = %s AND department_id = %s FOR UPDATE",
        (job_id, department_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "JOB_NOT_FOUND", "没有找到这个联合生成任务")

    wards = conn.execute(
        f"SELECT {JOINT_WARD_COLUMNS} FROM joint_solve_job_ward "
        "WHERE joint_job_id = %s ORDER BY ward_id",
        (job_id,),
    ).fetchall()
    assert wards
    anchor_ward_id: uuid.UUID = wards[0]["ward_id"]

    if row["status"] == "queued":
        conn.execute(
            "UPDATE joint_solve_job SET status = 'cancelled', finished_at = now() WHERE id = %s",
            (job_id,),
        )
        conn.execute(
            "DELETE FROM solve_period_lock WHERE owner_kind = 'joint' AND owner_job_id = %s",
            (job_id,),
        )
    elif row["status"] == "running":
        conn.execute(
            "UPDATE joint_solve_job SET cancel_requested = true WHERE id = %s",
            (job_id,),
        )
    else:
        raise ApiError(409, "JOB_FINISHED", "这个联合生成任务已经结束，不能取消")

    updated, updated_wards = load_joint_job(conn, department_id, job_id)
    return updated, updated_wards, anchor_ward_id


def _normalize_segments(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for seg in raw or []:
        out.append(
            {
                "start": str(seg["start"]),
                "end": str(seg["end"]),
                "day_offset": int(seg.get("day_offset") or 0),
            }
        )
    return out


def write_joint_result(
    conn: Conn,
    *,
    job: dict[str, Any],
    job_wards: list[dict[str, Any]],
    tenant_id: uuid.UUID,
    problem: ValidatedProblem,
    result: SolveResult,
) -> None:
    """Split a joint solve result per ward (S32-Q4), check 5-item drift, adopt, and release lock."""
    job_id: uuid.UUID = job["id"]
    options = job.get("options") or {}
    staff_origin_raw: dict[str, list[str]] = options.get("staff_origin") or {}
    ward_code_by_id: dict[str, str] = options.get("ward_code_by_id") or {}
    ward_id_by_code: dict[str, uuid.UUID] = {
        code: uuid.UUID(wid) for wid, code in ward_code_by_id.items()
    }

    ordered_wards = sorted(job_wards, key=lambda w: (w["ward_id"], w["period_id"]))
    # Global ascending lock order: 1. ward asc, 2. schedule_period asc
    ward_state: dict[uuid.UUID, dict[str, Any]] = {}
    for jw in ordered_wards:
        wrow = conn.execute(
            "SELECT id, code, rule_set_version, config_version FROM ward WHERE id = %s FOR UPDATE",
            (jw["ward_id"],),
        ).fetchone()
        assert wrow is not None
        ward_state[jw["ward_id"]] = wrow

    period_state: dict[uuid.UUID, dict[str, Any]] = {}
    for jw in sorted(ordered_wards, key=lambda w: w["period_id"]):
        prow = conn.execute(
            "SELECT id, ward_id, start_date, end_date, origin, holidays, "
            "roster_version, published_version, requests_version "
            "FROM schedule_period WHERE id = %s FOR UPDATE",
            (jw["period_id"],),
        ).fetchone()
        assert prow is not None
        period_state[jw["period_id"]] = prow

    feasible = result.roster is not None and result.status in {
        "optimal",
        "feasible",
        "time_limit",
    }

    if feasible and result.roster is not None:
        dates = period_dates(job["start_date"], job["end_date"])
        # Pre-load each ward's shift types for assignment metadata
        shifts_by_ward: dict[uuid.UUID, dict[str, dict[str, Any]]] = {
            jw["ward_id"]: {s["code"]: s for s in load_shift_types(conn, jw["ward_id"])}
            for jw in ordered_wards
        }

        # Group staff by home_ward_id
        home_staff_by_ward: dict[uuid.UUID, list[tuple[str, str]]] = {
            jw["ward_id"]: [] for jw in ordered_wards
        }
        for jid, info in sorted(staff_origin_raw.items()):
            hwid = uuid.UUID(info[0])
            orig_code = info[2]
            if hwid in home_staff_by_ward:
                home_staff_by_ward[hwid].append((jid, orig_code))

        # Build per-ward cells, cell_sources, and assignments (S32-Q4)
        per_ward_cells: dict[uuid.UUID, dict[str, list[str]]] = {}
        per_ward_sources: dict[uuid.UUID, dict[str, dict[str, str]]] = {}
        per_ward_assignments: dict[uuid.UUID, list[dict[str, Any]]] = {
            jw["ward_id"]: [] for jw in ordered_wards
        }

        for jw in ordered_wards:
            wid = jw["ward_id"]
            wcode = ward_state[wid]["code"]
            cells: dict[str, list[str]] = {}
            csources: dict[str, dict[str, str]] = {}
            shift_map = shifts_by_ward[wid]

            for jid, orig_code in home_staff_by_ward[wid]:
                row_codes: list[str] = []
                for day in dates:
                    shift_code = result.roster.get((jid, day), "")
                    row_codes.append(shift_code)
                    if not shift_code:
                        continue
                    day_iso = day.isoformat()
                    service_wcode = result.ward_assignments.get((jid, day)) or wcode
                    service_wid: uuid.UUID = ward_id_by_code.get(service_wcode) or wid
                    shift_meta = shift_map.get(shift_code)
                    segs = (
                        _normalize_segments(effective_shift_segments(shift_meta, job["start_date"]))
                        if shift_meta
                        else []
                    )
                    paid_min = int(shift_meta.get("paid_minutes", 0)) if shift_meta else 0
                    sver = shift_meta.get("version") if shift_meta else None

                    if service_wid != wid:
                        # Floated out to support another ward
                        csources.setdefault(orig_code, {})[day_iso] = "joint_float_out"
                        per_ward_assignments[wid].append(
                            {
                                "assignment_id": str(uuid7()),
                                "staff": orig_code,
                                "date": day_iso,
                                "slot": "primary",
                                "shift_code": shift_code,
                                "shift_version": sver,
                                "service_scope": {"level": "ward", "id": str(service_wid)},
                                "segments": segs,
                                "paid_minutes": paid_min,
                                "source": "joint_solve",
                            }
                        )
                        # Append external support record to target ward's assignments (NOT cells!)
                        if service_wid in per_ward_assignments:
                            target_shift = shifts_by_ward[service_wid].get(shift_code) or shift_meta
                            target_segs = (
                                _normalize_segments(
                                    effective_shift_segments(target_shift, job["start_date"])
                                )
                                if target_shift
                                else segs
                            )
                            per_ward_assignments[service_wid].append(
                                {
                                    "assignment_id": str(uuid7()),
                                    "staff": orig_code,
                                    "date": day_iso,
                                    "slot": "primary",
                                    "shift_code": shift_code,
                                    "shift_version": (
                                        target_shift.get("version") if target_shift else sver
                                    ),
                                    "service_scope": {"level": "ward", "id": str(service_wid)},
                                    "segments": target_segs,
                                    "paid_minutes": (
                                        int(target_shift.get("paid_minutes", 0))
                                        if target_shift
                                        else paid_min
                                    ),
                                    "source": "joint_solve",
                                    "is_external_support": True,
                                    "home_ward_id": str(wid),
                                }
                            )
                    else:
                        per_ward_assignments[wid].append(
                            {
                                "assignment_id": str(uuid7()),
                                "staff": orig_code,
                                "date": day_iso,
                                "slot": "primary",
                                "shift_code": shift_code,
                                "shift_version": sver,
                                "service_scope": {"level": "ward", "id": str(wid)},
                                "segments": segs,
                                "paid_minutes": paid_min,
                                "source": "joint_solve",
                            }
                        )
                cells[orig_code] = row_codes
            per_ward_cells[wid] = cells
            per_ward_sources[wid] = csources

        # Persist per-ward roster_version + 5-item atomic drift recheck + invalidate approvals
        for jw in ordered_wards:
            wid = jw["ward_id"]
            pid = jw["period_id"]
            w_cur = ward_state[wid]
            p_cur = period_state[pid]

            single_snap = build_single_snapshot(conn, wid, p_cur)
            input_row = store_input(
                conn,
                tenant_id=tenant_id,
                ward_id=wid,
                period_id=pid,
                snap=single_snap,
                detail="联合求解结果落库快照",
            )
            version = insert_version(
                conn,
                tenant_id=tenant_id,
                ward_id=wid,
                period_id=pid,
                source="joint_solve",
                cells=per_ward_cells[wid],
                input_row=input_row,
                hard_violations=len(result.violations),
                joint_job_id=job_id,
                cell_sources=per_ward_sources[wid],
                assignments=per_ward_assignments[wid],
                has_multi_assignments=False,
            )

            # 5-item atomic drift check (S32-Q4)
            no_drift = (
                p_cur["published_version"] is None
                and p_cur["roster_version"] == jw["base_roster_version"]
                and w_cur["rule_set_version"] == jw["rule_set_version"]
                and w_cur["config_version"] == jw["config_version"]
                and p_cur["requests_version"] == jw["requests_version"]
            )
            adopted = False
            stale_rejected = not no_drift
            if no_drift:
                adopted = move_head(conn, pid, jw["base_roster_version"], version)
                stale_rejected = not adopted
                if adopted:
                    invalidate_active_approvals(
                        conn,
                        tenant_id=tenant_id,
                        ward_id=wid,
                        period_id=pid,
                        reason="joint_solve_adopted",
                        actor_user_id=None,
                        trace_id=f"joint_job:{job_id}",
                    )

            conn.execute(
                """
                UPDATE joint_solve_job_ward
                   SET result_roster_version = %s, adopted = %s, stale_rejected = %s
                 WHERE id = %s
                """,
                (version, adopted, stale_rejected, jw["id"]),
            )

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
    summary = {"ward_summaries": result.ward_summaries} if result.ward_summaries else {}

    conn.execute(
        """
        UPDATE joint_solve_job
           SET status = 'succeeded',
               finished_at = now(),
               lease_until = NULL,
               result_status = %s,
               publishable = %s,
               result_message = %s,
               stages = %s,
               measures = %s,
               diagnosis = %s,
               stats = %s,
               summary = %s
         WHERE id = %s
        """,
        (
            result.status,
            feasible and result.publishable,
            result.message,
            Jsonb(stages),
            Jsonb(result.measures),
            Jsonb(diagnosis) if diagnosis is not None else None,
            Jsonb(stats),
            Jsonb(summary),
            job_id,
        ),
    )

    # Release transactional period locks in the same transaction
    conn.execute(
        "DELETE FROM solve_period_lock WHERE owner_kind = 'joint' AND owner_job_id = %s",
        (job_id,),
    )
