"""Department joint solve jobs: transactional locks, result splitting, drift checks (S32 T3)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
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
from nsched_api.domain.joint_snapshot import (
    build_fortnight_joint_snapshot,
    build_joint_snapshot,
    compute_support_auth_fingerprint,
)
from nsched_api.domain.rosters import (
    cells_to_roster,
    has_non_primary_or_multi,
    insert_version,
    move_head,
    period_dates,
)
from nsched_api.domain.snapshot import build as build_single_snapshot
from nsched_api.domain.week_dependency import roster_content_fingerprint
from nsched_api.domain.workbench import (
    HISTORICAL_NIGHT_UNVERIFIED_LABEL,
    HISTORICAL_NIGHT_UNVERIFIED_RULE_ID,
    ONCALL_ONLY_CODE,
    _night_audit_window,
    _problem_night_interval_hours,
    validation,
)
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7
from nsched_api.jobs import store_input, time_budget

JOINT_JOB_COLUMNS = (
    "id, tenant_id, department_id, start_date, end_date, split_mode, status, fingerprint, "
    "options, attempts, max_attempts, lease_until, worker_id, cancel_requested, error, "
    "result_status, publishable, result_message, stages, measures, diagnosis, stats, summary, "
    "requested_by, created_at, started_at, finished_at"
)

JOINT_WARD_COLUMNS = (
    "id, ward_id, period_id, week_index, base_roster_version, rule_set_version, config_version, "
    "requests_version, result_roster_version, adopted, stale_rejected"
)


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None:
        return None
    return round(((end or datetime.now(UTC)) - start).total_seconds(), 1)


def _week_bounds(row: dict[str, Any], week_index: int) -> tuple[date, date]:
    start: date = row["start_date"]
    end: date = row["end_date"]
    if row.get("split_mode") == "fortnight_split":
        if week_index == 1:
            return start, start + timedelta(days=6)
        return start + timedelta(days=7), end
    return start, end


def joint_job_out(row: dict[str, Any], wards: list[dict[str, Any]]) -> dict[str, Any]:
    split_mode = row.get("split_mode") or "single_period"
    ward_items: list[dict[str, Any]] = []
    for w in wards:
        w_idx = int(w.get("week_index") or 1)
        ws, we = _week_bounds(row, w_idx)
        ward_items.append(
            {
                "ward_id": str(w["ward_id"]),
                "period_id": str(w["period_id"]),
                "week_index": w_idx,
                "period_start_date": ws.isoformat(),
                "period_end_date": we.isoformat(),
                "base_roster_version": w["base_roster_version"],
                "result_roster_version": w["result_roster_version"],
                "adopted": w["adopted"],
                "stale_rejected": w["stale_rejected"],
            }
        )
    return {
        "id": str(row["id"]),
        "department_id": str(row["department_id"]),
        "start_date": row["start_date"].isoformat(),
        "end_date": row["end_date"].isoformat(),
        "split_mode": split_mode,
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
        "wards": ward_items,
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
        "WHERE joint_job_id = %s ORDER BY ward_id, week_index",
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
            "WHERE joint_job_id = %s ORDER BY ward_id, week_index",
            (row["id"],),
        ).fetchall()
        out.append(joint_job_out(row, wards))
    return out


def _raise_if_unverified_historical_nights(
    unverified: Sequence[Mapping[str, Any]],
) -> None:
    """Fail closed at joint-job creation if any involved ward/supporter has unverified nights."""
    if not unverified:
        return
    raise ApiError(
        422,
        HISTORICAL_NIGHT_UNVERIFIED_RULE_ID,
        "存在性质未核实的历史已发布班次，无法发起多病区联合排班",
        (f"共 {len(unverified)} 条历史已发布班次缺少可判定的夜班标记，请先核实后再发起联合排班"),
        [
            {
                "path": "history",
                "rule_id": HISTORICAL_NIGHT_UNVERIFIED_RULE_ID,
                "label": HISTORICAL_NIGHT_UNVERIFIED_LABEL,
                "staff": str(item.get("staff_id") or ""),
                "dates": [str(item.get("date") or "")] if item.get("date") else [],
                "shift_code": str(item.get("shift_code") or ""),
                "message": (
                    f"{HISTORICAL_NIGHT_UNVERIFIED_LABEL}：历史已发布班次 "
                    f"{item.get('shift_code') or ''}（{item.get('date') or ''}）"
                    "缺少可判定的夜班标记，无法校验夜班间隔与自然月夜班上限"
                ),
            }
            for item in unverified[:100]
        ],
    )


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
    _raise_if_unverified_historical_nights(snap.unverified_historical_nights)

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
        jid: [str(wid), wcode, orig, str(staff_uuid)]
        for jid, (wid, wcode, orig, staff_uuid) in snap.staff_origin.items()
    }
    options["ward_code_by_id"] = {str(w.ward_id): w.ward_code for w in snap.wards}
    options["shift_catalog"] = snap.shift_catalog
    options["support_auth_fingerprint"] = snap.support_auth_fingerprint
    options["ward_support_fingerprints"] = {
        str(k): v for k, v in snap.ward_support_fingerprints.items()
    }
    if snap.locked_oncall_scopes:
        options["locked_oncall_scopes"] = snap.locked_oncall_scopes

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


def create_fortnight_joint_job(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    department_id: uuid.UUID,
    fortnight_wards: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID]],
    user_id: uuid.UUID,
    requested_time_limit: int | None = None,
    department_load_balance_enabled: bool = True,
    max_spread: int = 0,
) -> tuple[dict[str, Any], list[dict[str, Any]], uuid.UUID]:
    """Create a 14-day fortnight_split joint job with ascending lock order across 2xN periods."""
    ordered = sorted(fortnight_wards, key=lambda x: x[0])
    ward_ids = [w for w, _p1, _p2 in ordered]
    ward_period_pairs = [(w, pid) for w, p1, p2 in ordered for pid in (p1, p2)]
    all_period_ids = [p for _w, p in ward_period_pairs]

    # Global ascending lock order: 1. ward asc, 2. schedule_period asc, 3. solve_period_lock asc
    for wid in sorted(set(ward_ids)):
        conn.execute("SELECT id FROM ward WHERE id = %s FOR UPDATE", (wid,))
    for pid in sorted(set(all_period_ids)):
        conn.execute("SELECT id FROM schedule_period WHERE id = %s FOR UPDATE", (pid,))

    snap = build_fortnight_joint_snapshot(
        conn,
        tenant_id=tenant_id,
        department_id=department_id,
        fortnight_wards=ordered,
        department_load_balance_enabled=department_load_balance_enabled,
        max_spread=max_spread,
    )
    _raise_if_unverified_historical_nights(snap.unverified_historical_nights)

    parsed = parse_problem(snap.problem)
    if parsed.problem is None:
        raise ApiError(
            422,
            "PROBLEM_INVALID",
            "当前多病区双周联合配置无法生成班表",
            "请按提示检查各病区规则、人员或班种配置",
            [{"path": i.path, "code": str(i.code), "message": translate(i)} for i in parsed.issues],
        )

    job_id = uuid7()
    for wid, pid in sorted(ward_period_pairs, key=lambda x: x[1]):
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
        jid: [str(wid), wcode, orig, str(staff_uuid)]
        for jid, (wid, wcode, orig, staff_uuid) in snap.staff_origin.items()
    }
    options["ward_code_by_id"] = {str(w.ward_id): w.ward_code for w in snap.wards}
    options["shift_catalog"] = snap.shift_catalog
    options["support_auth_fingerprint"] = snap.support_auth_fingerprint
    options["ward_support_fingerprints"] = {
        str(k): v for k, v in snap.ward_support_fingerprints.items()
    }
    if snap.locked_oncall_scopes:
        options["locked_oncall_scopes"] = snap.locked_oncall_scopes

    job_row = conn.execute(
        f"""
        INSERT INTO joint_solve_job (
            id, tenant_id, department_id, start_date, end_date, split_mode, fingerprint, problem,
            options, requested_by
        )
        VALUES (%s, %s, %s, %s, %s, 'fortnight_split', %s, %s, %s, %s)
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
                id, tenant_id, department_id, joint_job_id, ward_id, period_id, week_index,
                base_roster_version, rule_set_version, config_version, requests_version
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING {JOINT_WARD_COLUMNS}
            """,
            (
                uuid7(),
                tenant_id,
                department_id,
                job_id,
                meta.ward_id,
                meta.period_id,
                meta.week_index,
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
        "WHERE joint_job_id = %s ORDER BY ward_id, week_index",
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
    shift_catalog: dict[str, dict[str, Any]] = options.get("shift_catalog") or {}
    saved_ward_support_fps: dict[str, str] = options.get("ward_support_fingerprints") or {}
    locked_oc_scopes: dict[str, dict[str, str]] = (
        dict(options.get("locked_oncall_scopes") or {})
        if isinstance(options.get("locked_oncall_scopes"), dict)
        else {}
    )
    ward_id_by_code: dict[str, uuid.UUID] = {
        code: uuid.UUID(wid) for wid, code in ward_code_by_id.items()
    }

    ordered_wards = sorted(
        job_wards, key=lambda w: (w["ward_id"], int(w.get("week_index") or 1), w["period_id"])
    )
    distinct_ward_ids = sorted({w["ward_id"] for w in ordered_wards})
    # Global ascending lock order: 1. ward asc, 2. schedule_period asc
    ward_state: dict[uuid.UUID, dict[str, Any]] = {}
    for wid in distinct_ward_ids:
        wrow = conn.execute(
            "SELECT id, code, rule_set_version, config_version FROM ward WHERE id = %s FOR UPDATE",
            (wid,),
        ).fetchone()
        assert wrow is not None
        ward_state[wid] = wrow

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
    all_persisted_clean = feasible

    if feasible and result.roster is not None:
        all_dates = period_dates(job["start_date"], job["end_date"])
        shifts_by_ward: dict[uuid.UUID, dict[str, dict[str, Any]]] = {
            wid: {s["code"]: s for s in load_shift_types(conn, wid)} for wid in distinct_ward_ids
        }
        home_staff_by_ward: dict[uuid.UUID, list[tuple[str, str, str | None]]] = {
            wid: [] for wid in distinct_ward_ids
        }
        origin_parsed: dict[str, tuple[uuid.UUID, str, str, str | None]] = {}
        for jid, info in sorted(staff_origin_raw.items()):
            hwid = uuid.UUID(info[0])
            hwcode = info[1]
            orig_code = info[2]
            staff_uuid_str = info[3] if len(info) >= 4 else None
            origin_parsed[jid] = (hwid, hwcode, orig_code, staff_uuid_str)
            if hwid in home_staff_by_ward:
                home_staff_by_ward[hwid].append((jid, orig_code, staff_uuid_str))

        is_fortnight = job.get("split_mode") == "fortnight_split"
        slice_specs: list[tuple[int, list[date]]] = (
            [(1, all_dates[:7]), (2, all_dates[7:])] if is_fortnight else [(1, all_dates)]
        )
        slice_by_date: dict[date, int] = {d: w_idx for w_idx, sdates in slice_specs for d in sdates}

        def _resolve_shift_fields(
            engine_code: str,
            service_wid: uuid.UUID,
            home_wid: uuid.UUID,
            on_day: date,
        ) -> tuple[str, int | None, list[dict[str, Any]], int, bool]:
            cat = shift_catalog.get(engine_code)
            if cat is not None:
                orig_sc = str(cat.get("orig_code") or engine_code)
                segs = _normalize_segments(cat.get("segments"))
                paid_min = int(cat.get("paid_minutes") or 0)
                is_night = bool(cat.get("is_night", False))
                sver = cat.get("shift_version")
                # When shared across wards, prefer service ward's own shift_version if present
                if cat.get("ward_id") is None:
                    sw_meta = shifts_by_ward.get(service_wid, {}).get(orig_sc)
                    if sw_meta is not None:
                        sver = sw_meta.get("version")
                return orig_sc, sver, segs, paid_min, is_night
            meta = shifts_by_ward.get(service_wid, {}).get(engine_code) or shifts_by_ward.get(
                home_wid, {}
            ).get(engine_code)
            if meta is None:
                return engine_code, None, [], 0, False
            segs = _normalize_segments(effective_shift_segments(meta, on_day))
            paid_min = int(meta.get("paid_minutes", 0))
            sver = meta.get("version")
            is_night = bool(meta.get("is_night") or "night" in (meta.get("tags") or ()))
            return engine_code, sver, segs, paid_min, is_night

        # Build per-(week_index, ward_id) cells, cell_sources, and assignments
        per_slice_cells: dict[tuple[int, uuid.UUID], dict[str, list[str]]] = {}
        per_slice_sources: dict[tuple[int, uuid.UUID], dict[str, dict[str, str]]] = {}
        per_slice_assignments: dict[tuple[int, uuid.UUID], list[dict[str, Any]]] = {
            (w_idx, wid): [] for w_idx, _d in slice_specs for wid in distinct_ward_ids
        }
        per_slice_locks: dict[tuple[int, uuid.UUID], list[dict[str, Any]]] = {
            (w_idx, wid): [] for w_idx, _d in slice_specs for wid in distinct_ward_ids
        }
        for fx in problem.fixed:
            if fx.reason != "locked":
                continue
            ori = origin_parsed.get(fx.staff_id)
            w_idx_fx = slice_by_date.get(fx.date)
            if ori is not None and w_idx_fx is not None:
                per_slice_locks[(w_idx_fx, ori[0])].append(
                    {"staff": ori[2], "date": fx.date.isoformat()}
                )
        for ocfx in problem.model.oncall_fixed:
            if ocfx.reason != "locked":
                continue
            ori = origin_parsed.get(ocfx.staff_id)
            w_idx_fx = slice_by_date.get(ocfx.date)
            if ori is not None and w_idx_fx is not None:
                per_slice_locks[(w_idx_fx, ori[0])].append(
                    {"staff": ori[2], "date": ocfx.date.isoformat(), "slot": ocfx.slot}
                )

        for w_idx, slice_dates in slice_specs:
            for wid in distinct_ward_ids:
                wcode = ward_state[wid]["code"]
                cells: dict[str, list[str]] = {}
                csources: dict[str, dict[str, str]] = {}

                for jid, orig_code, staff_uuid_str in home_staff_by_ward[wid]:
                    row_codes: list[str] = []
                    for day in slice_dates:
                        raw_shift_code = result.roster.get((jid, day), "")
                        if not raw_shift_code or raw_shift_code == ONCALL_ONLY_CODE:
                            row_codes.append("")
                            continue
                        day_iso = day.isoformat()
                        service_wcode = result.ward_assignments.get((jid, day)) or wcode
                        service_wid: uuid.UUID = ward_id_by_code.get(service_wcode) or wid
                        orig_shift_code, sver, segs, paid_min, is_night = _resolve_shift_fields(
                            raw_shift_code, service_wid, wid, day
                        )
                        row_codes.append(orig_shift_code)

                        if service_wid != wid:
                            csources.setdefault(orig_code, {})[day_iso] = "joint_float_out"
                            home_entry: dict[str, Any] = {
                                "assignment_id": str(uuid7()),
                                "staff": orig_code,
                                "date": day_iso,
                                "slot": "primary",
                                "shift_code": orig_shift_code,
                                "shift_version": sver,
                                "service_scope": {"level": "ward", "id": str(service_wid)},
                                "segments": segs,
                                "paid_minutes": paid_min,
                                "is_night": is_night,
                                "source": "joint_solve",
                            }
                            if staff_uuid_str is not None:
                                home_entry["staff_id"] = staff_uuid_str
                            per_slice_assignments[(w_idx, wid)].append(home_entry)
                            if (w_idx, service_wid) in per_slice_assignments:
                                ext_entry: dict[str, Any] = {
                                    "assignment_id": str(uuid7()),
                                    "staff": orig_code,
                                    "date": day_iso,
                                    "slot": "primary",
                                    "shift_code": orig_shift_code,
                                    "shift_version": sver,
                                    "service_scope": {
                                        "level": "ward",
                                        "id": str(service_wid),
                                    },
                                    "segments": segs,
                                    "paid_minutes": paid_min,
                                    "is_night": is_night,
                                    "source": "joint_solve",
                                    "is_external_support": True,
                                    "home_ward_id": str(wid),
                                }
                                if staff_uuid_str is not None:
                                    ext_entry["staff_id"] = staff_uuid_str
                                per_slice_assignments[(w_idx, service_wid)].append(ext_entry)
                        else:
                            local_entry: dict[str, Any] = {
                                "assignment_id": str(uuid7()),
                                "staff": orig_code,
                                "date": day_iso,
                                "slot": "primary",
                                "shift_code": orig_shift_code,
                                "shift_version": sver,
                                "service_scope": {"level": "ward", "id": str(wid)},
                                "segments": segs,
                                "paid_minutes": paid_min,
                                "is_night": is_night,
                                "source": "joint_solve",
                            }
                            if staff_uuid_str is not None:
                                local_entry["staff_id"] = staff_uuid_str
                            per_slice_assignments[(w_idx, wid)].append(local_entry)
                    cells[orig_code] = row_codes
                per_slice_cells[(w_idx, wid)] = cells
                per_slice_sources[(w_idx, wid)] = csources

        # P0-02: Preserve ALL engine on-call assignments (standby / oncall_tier2 / oncall_tier3)
        for oc in result.oncall_assignments:
            ori = origin_parsed.get(oc.staff_id)
            w_idx_oc = slice_by_date.get(oc.date)
            if ori is None or w_idx_oc is None:
                continue
            home_wid, _home_wcode, orig_code, staff_uuid_str = ori
            if (w_idx_oc, home_wid) not in per_slice_assignments:
                continue
            orig_shift_code, sver, segs, paid_min, is_night = _resolve_shift_fields(
                oc.shift_code, home_wid, home_wid, oc.date
            )
            oc_scope_key = f"{home_wid}|{orig_code}|{oc.date.isoformat()}|{oc.slot}"
            preserved_oc_scope = locked_oc_scopes.get(oc_scope_key)
            if (
                isinstance(preserved_oc_scope, dict)
                and preserved_oc_scope.get("level")
                and preserved_oc_scope.get("id")
            ):
                oc_scope = {
                    "level": str(preserved_oc_scope["level"]),
                    "id": str(preserved_oc_scope["id"]),
                }
            elif oc.slot == "oncall_tier2":
                oc_scope = {"level": "department", "id": str(job["department_id"])}
            else:
                oc_scope = {"level": "ward", "id": str(home_wid)}
            oc_entry: dict[str, Any] = {
                "assignment_id": str(uuid7()),
                "staff": orig_code,
                "date": oc.date.isoformat(),
                "slot": oc.slot,
                "shift_code": orig_shift_code,
                "shift_version": sver,
                "service_scope": oc_scope,
                "segments": segs,
                "paid_minutes": paid_min,
                "is_night": is_night,
                "source": "joint_solve",
            }
            if staff_uuid_str is not None:
                oc_entry["staff_id"] = staff_uuid_str
            per_slice_assignments[(w_idx_oc, home_wid)].append(oc_entry)

        # P1-09: Read current active support authorizations to detect post-enqueue revocation drift
        cur_support_rows = conn.execute(
            """
            SELECT id, staff_id, home_ward_id, support_ward_id
              FROM staff_support_ward
             WHERE tenant_id = %s
               AND department_id = %s
               AND revoked_at IS NULL
               AND home_ward_id = ANY(%s)
               AND support_ward_id = ANY(%s)
             ORDER BY id
            """,
            (tenant_id, job["department_id"], distinct_ward_ids, distinct_ward_ids),
        ).fetchall()
        cur_ward_support_fps: dict[uuid.UUID, str] = {
            wid: compute_support_auth_fingerprint(
                [
                    r
                    for r in cur_support_rows
                    if r["home_ward_id"] == wid or r["support_ward_id"] == wid
                ]
            )
            for wid in distinct_ward_ids
        }

        # R4-A P0-3: Defense-in-depth fail-closed check across ALL involved wards and supporters
        # so even in-flight or directly-persisted jobs never adopt or report publishable=True
        # when any involved ward or supporter has unverified historical nights.
        saved_unverified = list(options.get("unverified_historical_nights") or ())
        extra_unverified_by_ward: dict[uuid.UUID, list[dict[str, Any]]] = {}
        joint_interval_h = _problem_night_interval_hours(problem)
        if joint_interval_h is not None:
            all_joint_period_ids = {str(jw["period_id"]) for jw in ordered_wards}
            audit_start, audit_end = _night_audit_window(
                job["start_date"], job["end_date"], joint_interval_h
            )
            for wid in distinct_ward_ids:
                for arow in conn.execute(
                    """
                    SELECT staff_code, assignment_id, work_date, shift_code, slot,
                           source_period_id
                      FROM published_external_night_audit(%s, %s, %s)
                     WHERE night_status = 'unknown'
                    """,
                    (wid, audit_start, audit_end),
                ).fetchall():
                    spid = (
                        str(arow["source_period_id"])
                        if arow["source_period_id"] is not None
                        else None
                    )
                    if spid is not None and spid in all_joint_period_ids:
                        continue
                    extra_unverified_by_ward.setdefault(wid, []).append(
                        {
                            "assignment_id": str(arow["assignment_id"]),
                            "staff_id": str(arow["staff_code"]),
                            "date": arow["work_date"].isoformat(),
                            "shift_code": str(arow["shift_code"]),
                            "slot": str(arow["slot"] or "primary"),
                        }
                    )
                for srow in conn.execute(
                    """
                    SELECT staff_code, assignment_id, work_date, shift_code, slot,
                           source_period_id
                      FROM published_support_staff_night_audit(%s, %s, %s)
                     WHERE night_status = 'unknown'
                    """,
                    (wid, audit_start, audit_end),
                ).fetchall():
                    spid = (
                        str(srow["source_period_id"])
                        if srow["source_period_id"] is not None
                        else None
                    )
                    if spid is not None and spid in all_joint_period_ids:
                        continue
                    extra_unverified_by_ward.setdefault(wid, []).append(
                        {
                            "assignment_id": str(srow["assignment_id"]),
                            "staff_id": str(srow["staff_code"]),
                            "date": srow["work_date"].isoformat(),
                            "shift_code": str(srow["shift_code"]),
                            "slot": str(srow["slot"] or "primary"),
                        }
                    )
        any_joint_unverified = bool(saved_unverified) or any(extra_unverified_by_ward.values())

        # Persist per-(ward, week_index) roster_version + drift check + invalidate approvals
        # Ordered by (ward_id, week_index), so week1 is persisted and adopted before week2!
        w1_result_meta: dict[uuid.UUID, tuple[uuid.UUID, int, str]] = {}
        for jw in ordered_wards:
            wid = jw["ward_id"]
            pid = jw["period_id"]
            w_idx = int(jw.get("week_index") or 1)
            w_cur = ward_state[wid]
            p_cur = period_state[pid]
            w_cells = per_slice_cells[(w_idx, wid)]
            w_sources = per_slice_sources[(w_idx, wid)]
            w_assignments = per_slice_assignments[(w_idx, wid)]
            w_locks = per_slice_locks[(w_idx, wid)]
            w_has_multi = has_non_primary_or_multi(w_assignments)

            single_snap = build_single_snapshot(conn, wid, p_cur)
            input_row = store_input(
                conn,
                tenant_id=tenant_id,
                ward_id=wid,
                period_id=pid,
                snap=single_snap,
                detail="联合求解结果落库快照",
            )

            # P0-02 / R4-A P0-3: Independently validate every split (ward, week) on its full
            # assignments + any unverified historical nights on involved wards/supporters.
            slice_unverified = [
                *single_snap.unverified_historical_nights,
                *extra_unverified_by_ward.get(wid, ()),
                *saved_unverified,
            ]
            parsed_w = parse_problem(single_snap.problem)
            if parsed_w.problem is not None:
                val_w = validation(
                    parsed_w.problem,
                    cells_to_roster(w_cells, p_cur["start_date"]),
                    assignments=w_assignments,
                    ward_id=wid,
                    conn=conn,
                    unverified_historical_nights=slice_unverified,
                )
                hard_viol = int(val_w["hard_violations"])
            else:
                hard_viol = max(1, len(result.violations))

            dep_pid: uuid.UUID | None = None
            dep_ver: int | None = None
            dep_fp: str | None = None
            if is_fortnight and w_idx == 2 and wid in w1_result_meta:
                dep_pid, dep_ver, dep_fp = w1_result_meta[wid]

            version = insert_version(
                conn,
                tenant_id=tenant_id,
                ward_id=wid,
                period_id=pid,
                source="joint_solve",
                cells=w_cells,
                input_row=input_row,
                hard_violations=hard_viol,
                joint_job_id=job_id,
                cell_sources=w_sources,
                locks=w_locks,
                assignments=w_assignments,
                has_multi_assignments=w_has_multi,
                depends_on_period_id=dep_pid,
                depends_on_version=dep_ver,
                depends_on_published_version=None,
                depends_on_fingerprint=dep_fp,
            )

            support_fp_ok = not saved_ward_support_fps or cur_ward_support_fps.get(
                wid
            ) == saved_ward_support_fps.get(str(wid))
            no_drift = (
                p_cur["published_version"] is None
                and p_cur["roster_version"] == jw["base_roster_version"]
                and w_cur["rule_set_version"] == jw["rule_set_version"]
                and w_cur["config_version"] == jw["config_version"]
                and p_cur["requests_version"] == jw["requests_version"]
                and support_fp_ok
            )
            if hard_viol > 0 or any_joint_unverified:
                all_persisted_clean = False
            adopted = False
            stale_rejected = (not no_drift) or (hard_viol > 0) or any_joint_unverified
            if no_drift and hard_viol == 0 and not any_joint_unverified:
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

            if is_fortnight and w_idx == 1:
                w1_result_meta[wid] = (
                    pid,
                    version,
                    roster_content_fingerprint(w_cells, w_assignments),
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
            feasible and result.publishable and all_persisted_clean,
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
