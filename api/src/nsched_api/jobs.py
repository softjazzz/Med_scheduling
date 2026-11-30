"""Solve jobs: creation, serialisation, results (S07 AC-07 .. AC-16)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from nsched_engine.problem.fingerprint import fingerprint
from nsched_engine.problem.validate import ValidatedProblem, parse_problem
from nsched_engine.solve import SolveResult
from psycopg.types.json import Jsonb

from nsched_api.db import Conn
from nsched_api.domain.approvals import invalidate_active_approvals
from nsched_api.domain.config import effective_shift_segments, load_shift_types, load_staff
from nsched_api.domain.diagnosis import diagnosis_out
from nsched_api.domain.issue_text import translate
from nsched_api.domain.quality import seasonal_maps
from nsched_api.domain.rosters import (
    _normalize_segments,
    cells_to_roster,
    has_non_primary_or_multi,
    insert_version,
    move_head,
    period_dates,
    roster_to_cells,
)
from nsched_api.domain.snapshot import Snapshot, build
from nsched_api.domain.week_dependency import WeekDependencySnapshot, resolve_prev_week_dependency
from nsched_api.domain.workbench import ONCALL_ONLY_CODE, validation
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7
from nsched_api.routes.periods import ensure_planned

JOB_COLUMNS = (
    "id, period_id, input_id, status, options, base_roster_version, attempts, max_attempts, "
    "lease_until, worker_id, cancel_requested, error, created_at, started_at, finished_at, "
    "kind, repair"
)
RESULT_COLUMNS = (
    "status, publishable, message, stages, measures, diagnosis, stats, roster_version, adopted"
)


def time_budget(n_staff: int, requested: int | None = None) -> dict[str, int]:
    """Seconds for solving and for diagnosis (S07-Q7). Teams above 100 run as a 300 s
    background job (S07 AC-22); above 200 there is time but no quality commitment."""
    total = 25 if n_staff <= 50 else 50 if n_staff <= 100 else 300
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
        "kind": row["kind"],
        "repair": row["repair"],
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


def validated(snap: Snapshot, detail: str) -> ValidatedProblem:
    parsed = parse_problem(snap.problem)
    if parsed.problem is None:
        raise ApiError(
            422,
            "PROBLEM_INVALID",
            "当前配置无法生成或校验班表",
            detail,
            [{"path": i.path, "code": str(i.code), "message": translate(i)} for i in parsed.issues],
        )
    return parsed.problem


def store_input(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    period_id: uuid.UUID,
    snap: Snapshot,
    detail: str,
) -> dict[str, Any]:
    """Validate and store an immutable input snapshot; returns its row."""
    problem = validated(snap, detail)
    row = conn.execute(
        """
        INSERT INTO solve_input (id, tenant_id, ward_id, period_id, fingerprint, problem,
                                 rule_set_version, config_version, requests_version)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, rule_set_version, config_version, requests_version
        """,
        (
            uuid7(),
            tenant_id,
            ward_id,
            period_id,
            fingerprint(problem),
            Jsonb(snap.problem),
            snap.rule_set_version,
            snap.config_version,
            snap.requests_version,
        ),
    ).fetchone()
    assert row is not None
    return row


def locked_cells(conn: Conn, period: dict[str, Any]) -> list[dict[str, Any]]:
    """Primary-slot locks of the current roster version become fixed cells (S08-Q4)."""
    if period["roster_version"] == 0:
        return []
    head = conn.execute(
        """
        SELECT cells, locks, assignments
          FROM roster_version
         WHERE period_id = %s AND version = %s
        """,
        (period["id"], period["roster_version"]),
    ).fetchone()
    if head is None:
        return []
    start = period["start_date"]
    assignments = head.get("assignments") or []
    by_aid = {
        str(a["assignment_id"]): a
        for a in assignments
        if isinstance(a, dict) and a.get("assignment_id")
    }
    seen: set[tuple[str, str]] = set()
    fixed: list[dict[str, Any]] = []
    for lock in head["locks"]:
        lock_slot = lock.get("slot")
        lock_aid = lock.get("assignment_id")
        if lock_aid:
            matched = by_aid.get(str(lock_aid))
            if (
                matched is not None
                and matched.get("slot") == "primary"
                and not matched.get("is_external_support")
            ):
                key = (str(matched["staff"]), str(matched["date"]))
                if key not in seen and matched.get("shift_code"):
                    seen.add(key)
                    fixed.append(
                        {
                            "staff_id": key[0],
                            "date": key[1],
                            "shift_code": str(matched["shift_code"]),
                            "reason": "locked",
                        }
                    )
            continue
        if lock_slot is not None and lock_slot != "primary":
            continue
        row = head["cells"].get(lock["staff"])
        index = (date.fromisoformat(lock["date"]) - start).days
        if row is not None and 0 <= index < len(row) and row[index]:
            key = (str(lock["staff"]), str(lock["date"]))
            if key not in seen:
                seen.add(key)
                fixed.append(
                    {
                        "staff_id": key[0],
                        "date": key[1],
                        "shift_code": row[index],
                        "reason": "locked",
                    }
                )
    return fixed


def locked_oncall_cells(conn: Conn, period: dict[str, Any]) -> list[dict[str, Any]]:
    """On-call locks (explicit slot/assignment_id or cell-level locks) become oncall_fixed."""
    if period["roster_version"] == 0:
        return []
    head = conn.execute(
        "SELECT locks, assignments FROM roster_version WHERE period_id = %s AND version = %s",
        (period["id"], period["roster_version"]),
    ).fetchone()
    if head is None or not head.get("assignments"):
        return []
    assignments = [a for a in head["assignments"] if isinstance(a, dict)]
    by_aid = {str(a["assignment_id"]): a for a in assignments if a.get("assignment_id")}
    by_cell_slot: dict[tuple[str, str, str], dict[str, Any]] = {}
    by_cell_oncall: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for a in assignments:
        slot = str(a.get("slot") or "primary")
        if slot not in ("standby", "oncall_tier2", "oncall_tier3"):
            continue
        if a.get("is_external_support"):
            continue
        st = str(a["staff"])
        d = str(a["date"])
        by_cell_slot[(st, d, slot)] = a
        by_cell_oncall.setdefault((st, d), []).append(a)

    seen: set[tuple[str, str, str]] = set()
    out: list[dict[str, Any]] = []

    def _add(item: dict[str, Any]) -> None:
        key = (str(item["staff"]), str(item["date"]), str(item["slot"]))
        if key in seen or not item.get("shift_code"):
            return
        seen.add(key)
        out.append(
            {
                "staff_id": key[0],
                "date": key[1],
                "shift_code": str(item["shift_code"]),
                "slot": key[2],
                "reason": "locked",
            }
        )

    for lock in head["locks"]:
        lock_aid = lock.get("assignment_id")
        lock_slot = lock.get("slot")
        if lock_aid:
            matched = by_aid.get(str(lock_aid))
            if (
                matched is not None
                and str(matched.get("slot") or "primary")
                in ("standby", "oncall_tier2", "oncall_tier3")
                and not matched.get("is_external_support")
            ):
                _add(matched)
        elif lock_slot in ("standby", "oncall_tier2", "oncall_tier3"):
            matched = by_cell_slot.get((str(lock["staff"]), str(lock["date"]), str(lock_slot)))
            if matched is not None:
                _add(matched)
        elif lock_slot is None:
            for item in by_cell_oncall.get((str(lock["staff"]), str(lock["date"])), ()):
                _add(item)
    return out


def locked_oncall_scopes(conn: Conn, period: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Preserve original service_scope (campus tier-3 / dept tier-2) for locked on-call slots."""
    if period["roster_version"] == 0:
        return {}
    head = conn.execute(
        "SELECT locks, assignments FROM roster_version WHERE period_id = %s AND version = %s",
        (period["id"], period["roster_version"]),
    ).fetchone()
    if head is None or not head.get("assignments"):
        return {}
    assignments = [a for a in head["assignments"] if isinstance(a, dict)]
    by_aid = {str(a["assignment_id"]): a for a in assignments if a.get("assignment_id")}
    by_cell_slot: dict[tuple[str, str, str], dict[str, Any]] = {}
    by_cell_oncall: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for a in assignments:
        slot = str(a.get("slot") or "primary")
        if slot not in ("standby", "oncall_tier2", "oncall_tier3"):
            continue
        if a.get("is_external_support"):
            continue
        st = str(a["staff"])
        d = str(a["date"])
        by_cell_slot[(st, d, slot)] = a
        by_cell_oncall.setdefault((st, d), []).append(a)

    scopes: dict[str, dict[str, str]] = {}

    def _record(item: dict[str, Any]) -> None:
        raw_scope = item.get("service_scope")
        if not isinstance(raw_scope, dict):
            return
        level = str(raw_scope.get("level") or "")
        sid = str(raw_scope.get("id") or "")
        if not level or not sid:
            return
        key = f"{item['staff']}|{item['date']}|{item['slot']}"
        scopes.setdefault(key, {"level": level, "id": sid})

    for lock in head["locks"]:
        lock_aid = lock.get("assignment_id")
        lock_slot = lock.get("slot")
        if lock_aid:
            matched = by_aid.get(str(lock_aid))
            if (
                matched is not None
                and str(matched.get("slot") or "primary")
                in ("standby", "oncall_tier2", "oncall_tier3")
                and not matched.get("is_external_support")
            ):
                _record(matched)
        elif lock_slot in ("standby", "oncall_tier2", "oncall_tier3"):
            matched = by_cell_slot.get((str(lock["staff"]), str(lock["date"]), str(lock_slot)))
            if matched is not None:
                _record(matched)
        elif lock_slot is None:
            for item in by_cell_oncall.get((str(lock["staff"]), str(lock["date"])), ()):
                _record(item)
    return scopes


def rotation_matrix_rules(
    conn: Conn,
    ward_id: uuid.UUID,
    rotation_matrix: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Build temporary soft rules for a rotation matrix without mutating ward rule sets."""
    if not rotation_matrix:
        return []
    pattern = [str(c) for c in (rotation_matrix.get("pattern") or [])]
    if len(pattern) < 2:
        return []
    shifts = {s["code"] for s in load_shift_types(conn, ward_id)}
    missing = [c for c in pattern if c not in shifts]
    if missing:
        raise ApiError(
            422,
            "PROBLEM_INVALID",
            "轮班矩阵包含本科室未定义的班种",
            f"未知班种：{'、'.join(missing)}",
        )
    rules: list[dict[str, Any]] = [
        {
            "id": "temp-rotation-matrix",
            "template": "T05",
            "priority": "low",
            "business_label": "轮班矩阵铺底（临时软目标）",
            "params": {
                "kind": "sequence",
                "steps": [{"codes": [c]} for c in pattern],
            },
        }
    ]
    group_mode = str(rotation_matrix.get("group_mode") or "none")
    if group_mode in ("together", "stagger"):
        staff = [s["code"] for s in load_staff(conn, ward_id)]
        if len(staff) >= 2:
            mid = len(staff) // 2
            group_a = staff[:mid]
            group_b = staff[mid:]
            rules.append(
                {
                    "id": "temp-rotation-group",
                    "template": "T08",
                    "priority": "low",
                    "business_label": (
                        "轮班同组尽量同班" if group_mode == "together" else "轮班同组尽量错开"
                    ),
                    "params": {
                        "staff_a": {"ids": group_a},
                        "staff_b": {"ids": group_b},
                        "shifts": {"states": ["work"]},
                        "mode": "together" if group_mode == "together" else "apart",
                    },
                }
            )
    return rules


def create_job(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    period: dict[str, Any],
    user_id: uuid.UUID,
    requested_time_limit: int | None,
    kind: str = "generate",
    fixed: list[dict[str, Any]] | None = None,
    oncall_fixed: list[dict[str, Any]] | None = None,
    baseline: list[dict[str, Any]] | None = None,
    extra_rules: list[dict[str, Any]] | None = None,
    repair: dict[str, Any] | None = None,
    rotation_matrix: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Snapshot, validate, store input and job (S07 AC-03 .. AC-07). Period row is locked.

    Generation is refused once the period is published (S10-Q2); repairs pass their
    own fixed cells, baseline and stability rule (S10-Q4)."""
    ensure_planned(period)
    if kind == "generate" and period.get("published_version") is not None:
        raise ApiError(
            409,
            "PERIOD_PUBLISHED",
            "这个周期已经发布，不能重新生成",
            "已发布的班次只能通过缺岗修复、换班或手动解锁调整",
        )
    active = conn.execute(
        "SELECT 1 FROM solve_job WHERE period_id = %s AND status IN ('queued', 'running')",
        (period["id"],),
    ).fetchone()
    if active:
        raise ApiError(409, "JOB_ALREADY_ACTIVE", "这个周期已有正在进行的生成任务")
    if fixed is None:
        fixed = locked_cells(conn, period)
    if oncall_fixed is None:
        oncall_fixed = locked_oncall_cells(conn, period)
    combined_extra = list(extra_rules or []) + rotation_matrix_rules(conn, ward_id, rotation_matrix)
    snap = build(
        conn,
        ward_id,
        period,
        fixed,
        baseline=baseline,
        extra_rules=combined_extra or None,
        oncall_fixed=oncall_fixed or None,
    )
    input_row = store_input(
        conn,
        tenant_id=tenant_id,
        ward_id=ward_id,
        period_id=period["id"],
        snap=snap,
        detail="请按提示修改规则、人员或请假后再生成",
    )
    input_id = input_row["id"]
    job_id = uuid7()
    locked = conn.execute(
        """
        INSERT INTO solve_period_lock (period_id, tenant_id, ward_id, owner_kind, owner_job_id)
        VALUES (%s, %s, %s, 'single', %s)
        ON CONFLICT (period_id) DO NOTHING
        RETURNING period_id
        """,
        (period["id"], tenant_id, ward_id, job_id),
    ).fetchone()
    if locked is None:
        raise ApiError(409, "JOB_ALREADY_ACTIVE", "这个周期已有正在进行的生成任务")
    options: dict[str, Any] = dict(time_budget(len(snap.problem["staff"]), requested_time_limit))
    oc_scopes = locked_oncall_scopes(conn, period)
    if oc_scopes:
        options["locked_oncall_scopes"] = oc_scopes
    dep = resolve_prev_week_dependency(conn, ward_id, period)
    if dep is not None:
        options["week1_dependency"] = dep.to_dict()
    row = conn.execute(
        f"""
        INSERT INTO solve_job (id, tenant_id, ward_id, period_id, input_id, options,
                               base_roster_version, requested_by, kind, repair)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {JOB_COLUMNS}
        """,
        (
            job_id,
            tenant_id,
            ward_id,
            period["id"],
            input_id,
            Jsonb(options),
            period["roster_version"],
            user_id,
            kind,
            Jsonb(repair) if repair is not None else None,
        ),
    ).fetchone()
    assert row is not None
    return row


def repair_sources(
    conn: Conn, job: dict[str, Any], cells: dict[str, list[str]], period: dict[str, Any]
) -> dict[str, dict[str, str]]:
    """Cells a repair changed relative to its published baseline are marked ``repair``."""
    if job.get("kind") != "repair" or not job.get("repair"):
        return {}
    base = conn.execute(
        "SELECT cells, cell_sources FROM roster_version WHERE period_id = %s AND version = %s",
        (job["period_id"], job["repair"]["base_version"]),
    ).fetchone()
    if base is None:
        return {}
    dates = period_dates(period["start_date"], period["end_date"])
    out: dict[str, dict[str, str]] = {
        staff: dict(days) for staff, days in base["cell_sources"].items()
    }
    for staff, row in cells.items():
        before = base["cells"].get(staff, [])
        for i, code in enumerate(row):
            if i >= len(before) or before[i] != code:
                out.setdefault(staff, {})[dates[i].isoformat()] = "repair"
    return out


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
    hard_viol: int | None = None
    is_repair = job.get("kind") == "repair"
    if result.roster is not None and result.status in {"optimal", "feasible", "time_limit"}:
        # Global ascending lock order: ward -> schedule_period -> solve_period_lock
        conn.execute("SELECT id FROM ward WHERE id = %s FOR UPDATE", (ward_id,)).fetchone()
        period = conn.execute(
            "SELECT start_date, end_date FROM schedule_period WHERE id = %s FOR UPDATE",
            (job["period_id"],),
        ).fetchone()
        assert period is not None
        dates = period_dates(period["start_date"], period["end_date"])
        ward_shifts = load_shift_types(conn, ward_id)
        shift_by_code = {s["code"]: s for s in ward_shifts}
        seasonal_alias_to_orig = {
            k: v
            for k, v in seasonal_maps(problem, allow_legacy=False)[1].items()
            if k not in shift_by_code
        }
        cleaned_roster = {
            k: ("" if v == ONCALL_ONLY_CODE else seasonal_alias_to_orig.get(v, v))
            for k, v in result.roster.items()
        }
        cells = roster_to_cells(cleaned_roster, dates)
        staff_id_by_code = {str(s["code"]): str(s["id"]) for s in load_staff(conn, ward_id)}
        ward_scope = {"level": "ward", "id": str(ward_id)}
        assign_source = "repair" if is_repair else "auto"
        raw_oc_scopes = (job.get("options") or {}).get("locked_oncall_scopes")
        preserved_oc_scopes: dict[str, dict[str, str]] = (
            dict(raw_oc_scopes) if isinstance(raw_oc_scopes, dict) else {}
        )
        if not preserved_oc_scopes and int(job.get("base_roster_version") or 0) > 0:
            preserved_oc_scopes = locked_oncall_scopes(
                conn,
                {"id": job["period_id"], "roster_version": int(job["base_roster_version"])},
            )

        full_assignments: list[dict[str, Any]] = []
        for (staff_code, day), code in sorted(cleaned_roster.items()):
            if not code:
                continue
            shift_meta = shift_by_code.get(code)
            entry: dict[str, Any] = {
                "assignment_id": str(uuid7()),
                "staff": staff_code,
                "date": day.isoformat(),
                "slot": "primary",
                "shift_code": code,
                "shift_version": shift_meta.get("version") if shift_meta else None,
                "service_scope": ward_scope,
                "segments": (
                    _normalize_segments(effective_shift_segments(shift_meta, day))
                    if shift_meta
                    else []
                ),
                "paid_minutes": int(shift_meta.get("paid_minutes", 0)) if shift_meta else 0,
                "is_night": (
                    bool(shift_meta.get("is_night") or "night" in (shift_meta.get("tags") or ()))
                    if shift_meta
                    else False
                ),
                "source": assign_source,
            }
            if staff_code in staff_id_by_code:
                entry["staff_id"] = staff_id_by_code[staff_code]
            full_assignments.append(entry)

        for oc in result.oncall_assignments:
            real_oc_code = seasonal_alias_to_orig.get(oc.shift_code, oc.shift_code)
            shift_meta = shift_by_code.get(real_oc_code)
            oc_key = f"{oc.staff_id}|{oc.date.isoformat()}|{oc.slot}"
            preserved_scope = preserved_oc_scopes.get(oc_key)
            if (
                isinstance(preserved_scope, dict)
                and preserved_scope.get("level")
                and preserved_scope.get("id")
            ):
                oc_scope = {
                    "level": str(preserved_scope["level"]),
                    "id": str(preserved_scope["id"]),
                }
            else:
                oc_scope = ward_scope
            oc_entry: dict[str, Any] = {
                "assignment_id": str(uuid7()),
                "staff": oc.staff_id,
                "date": oc.date.isoformat(),
                "slot": oc.slot,
                "shift_code": real_oc_code,
                "shift_version": shift_meta.get("version") if shift_meta else None,
                "service_scope": oc_scope,
                "segments": (
                    _normalize_segments(effective_shift_segments(shift_meta, oc.date))
                    if shift_meta
                    else []
                ),
                "paid_minutes": int(shift_meta.get("paid_minutes", 0)) if shift_meta else 0,
                "is_night": (
                    bool(shift_meta.get("is_night") or "night" in (shift_meta.get("tags") or ()))
                    if shift_meta
                    else False
                ),
                "source": assign_source,
            }
            if oc.staff_id in staff_id_by_code:
                oc_entry["staff_id"] = staff_id_by_code[oc.staff_id]
            full_assignments.append(oc_entry)

        has_multi = has_non_primary_or_multi(full_assignments)
        val_res = validation(
            problem,
            cells_to_roster(cells, period["start_date"]),
            assignments=full_assignments,
            ward_id=ward_id,
            conn=conn,
        )
        hard_viol = int(val_res["hard_violations"])

        preserved_locks: list[dict[str, Any]] = [
            {"staff": f.staff_id, "date": f.date.isoformat()}
            for f in problem.fixed
            if f.reason == "locked"
        ]
        for oc_f in problem.model.oncall_fixed:
            if oc_f.reason == "locked":
                preserved_locks.append(
                    {
                        "staff": oc_f.staff_id,
                        "date": oc_f.date.isoformat(),
                        "slot": oc_f.slot,
                    }
                )

        dep = WeekDependencySnapshot.from_dict((job.get("options") or {}).get("week1_dependency"))
        version = insert_version(
            conn,
            tenant_id=tenant_id,
            ward_id=ward_id,
            period_id=job["period_id"],
            source="repair" if is_repair else "solve",
            cells=cells,
            input_row=input_row,
            hard_violations=hard_viol,
            job_id=job["id"],
            cell_sources=repair_sources(conn, job, cells, period),
            locks=preserved_locks,
            assignments=full_assignments,
            has_multi_assignments=has_multi,
            depends_on_period_id=dep.period_id if dep is not None else None,
            depends_on_version=dep.version if dep is not None else None,
            depends_on_published_version=dep.published_version if dep is not None else None,
            depends_on_fingerprint=dep.fingerprint if dep is not None else None,
        )
        # repair results are candidates the head nurse confirms (S10 AC-08);
        # hard-rule revalidation gates adoption (P0-02): never adopt a version with hard_viol > 0.
        if not is_repair and hard_viol == 0:
            adopted = move_head(conn, job["period_id"], job["base_roster_version"], version)
            if adopted:
                invalidate_active_approvals(
                    conn,
                    tenant_id=tenant_id,
                    ward_id=ward_id,
                    period_id=job["period_id"],
                    reason="roster_version_changed",
                    actor_user_id=None,
                    trace_id=f"job:{job['id']}",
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
            version is not None and result.publishable and hard_viol == 0,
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
    conn.execute(
        "DELETE FROM solve_period_lock WHERE owner_kind = 'single' AND owner_job_id = %s",
        (job["id"],),
    )
