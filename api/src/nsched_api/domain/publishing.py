"""Publishing rosters (PRD F5; S10 AC-01 .. AC-04).

A publication makes one roster version the one nurses follow. It is only allowed
with zero hard violations under the current rules (S10-Q1), is append-only, and
records which cells changed since the previous publication and whom to notify
(S10-Q7). Published cells are hard-fixed afterwards (constitution 2.4).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from fastapi import Request
from nsched_engine.solve import diff
from psycopg.types.json import Jsonb

from nsched_api import audit
from nsched_api.auth import WardScope, require_pc_channel
from nsched_api.db import Conn
from nsched_api.domain.approvals import (
    has_input_drifted,
    invalidate_active_approvals,
    invalidate_dependent_week_approvals,
    load_active_approval,
    load_latest_approval_for_version,
)
from nsched_api.domain.config import load_shift_types, load_staff
from nsched_api.domain.notifications import dispatch_roster_published_bcc
from nsched_api.domain.org import ward_topology, writable_ward_departments
from nsched_api.domain.rosters import (
    SLOT_ORDER,
    _assignment_staff_key,
    cells_to_roster,
    check_float_out_edit_consistency,
    has_non_primary_or_multi,
    insert_version,
    load_version,
    load_version_solve_input_shifts,
    move_head,
    normalize_frozen_assignments,
    period_dates,
    project_primary_cells,
    resolve_assignments,
    version_assignments,
)
from nsched_api.domain.snapshot import build
from nsched_api.domain.week_dependency import (
    raise_if_week1_dependency_stale,
    resolve_prev_week_dependency,
)
from nsched_api.domain.workbench import validation
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

KIND_BY_SOURCE = {"repair": "repair", "swap": "swap"}


def changes_between(
    start: date, before: dict[str, list[str]], after: dict[str, list[str]]
) -> list[dict[str, Any]]:
    result = diff(cells_to_roster(before, start), cells_to_roster(after, start))
    return [
        {
            "staff": c.staff_id,
            "date": c.date.isoformat(),
            "slot": "primary",
            "before": c.before,
            "after": c.after,
        }
        for c in result.changes
    ]


def _assignment_signature(item: Mapping[str, Any]) -> tuple[Any, ...]:
    scope = item.get("service_scope") or {}
    return (
        str(item["shift_code"]),
        item.get("shift_version"),
        str(scope.get("level", "")),
        str(scope.get("id", "")),
        tuple(
            (str(s["start"]), str(s["end"]), int(s.get("day_offset", 0)))
            for s in (item.get("segments") or [])
        ),
        int(item.get("paid_minutes", 0)),
    )


def changes_between_assignments(
    before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Compare two assignment lists by staff identity, date, slot and frozen attributes."""
    before_map: dict[tuple[tuple[str, ...], str, str], Mapping[str, Any]] = {
        (_assignment_staff_key(a), str(a["date"]), str(a.get("slot", "primary"))): a for a in before
    }
    after_map: dict[tuple[tuple[str, ...], str, str], Mapping[str, Any]] = {
        (_assignment_staff_key(a), str(a["date"]), str(a.get("slot", "primary"))): a for a in after
    }
    keys = sorted(
        set(before_map) | set(after_map),
        key=lambda k: (k[0], k[1], SLOT_ORDER.get(k[2], 99)),
    )
    out: list[dict[str, Any]] = []
    for key in keys:
        b = before_map.get(key)
        a = after_map.get(key)
        if b is not None and a is not None and _assignment_signature(b) == _assignment_signature(a):
            continue
        ref = b if b is not None else a
        assert ref is not None
        out.append(
            {
                "staff": str(ref["staff"]),
                "date": key[1],
                "slot": key[2],
                "before": str(b["shift_code"]) if b is not None else None,
                "after": str(a["shift_code"]) if a is not None else None,
                "assignment_id": (
                    str(b["assignment_id"])
                    if b is not None and b.get("assignment_id")
                    else (
                        str(a["assignment_id"])
                        if a is not None and a.get("assignment_id")
                        else None
                    )
                ),
            }
        )
    return out


def unlocked_assignments(
    published: Sequence[Mapping[str, Any]], candidate: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Published assignments modified or removed by a candidate version."""
    return [c for c in changes_between_assignments(published, candidate) if c["before"] is not None]


def check_support_authorizations(
    conn: Conn,
    ward_id: uuid.UUID,
    row: Mapping[str, Any],
) -> None:
    """P1-09: Verify every cross-ward external support or float-out assignment still holds an
    active, unrevoked staff_support_ward grant at publish time."""
    assignments = row.get("assignments") or ()
    if not assignments:
        return
    ward_str = str(ward_id)
    ext_items: list[Mapping[str, Any]] = []
    float_out_items: list[tuple[str, str, str, str | None]] = []
    for item in assignments:
        if not isinstance(item, Mapping):
            continue
        if item.get("is_external_support"):
            ext_items.append(item)
        elif item.get("slot") == "primary":
            scope = item.get("service_scope")
            if (
                isinstance(scope, Mapping)
                and scope.get("level") == "ward"
                and str(scope.get("id") or "")
                and str(scope.get("id")) != ward_str
            ):
                float_out_items.append(
                    (
                        str(item["staff"]),
                        str(item["date"]),
                        str(scope["id"]),
                        str(item["staff_id"]) if item.get("staff_id") else None,
                    )
                )

    if ext_items:
        rows = conn.execute(
            "SELECT staff_id, home_ward_id, staff_code, has_active_grant "
            "FROM external_support_staff_profiles(%s)",
            (ward_id,),
        ).fetchall()
        by_id = {str(r["staff_id"]): bool(r["has_active_grant"]) for r in rows}
        by_wc = {
            (str(r["home_ward_id"]), str(r["staff_code"])): bool(r["has_active_grant"])
            for r in rows
        }
        revoked_errors: list[dict[str, Any]] = []
        for item in ext_items:
            sid = str(item.get("staff_id") or "")
            hwid = str(item.get("home_ward_id") or "")
            scode = str(item.get("staff") or "")
            active = by_id.get(sid) if sid else by_wc.get((hwid, scode))
            if not active:
                revoked_errors.append(
                    {
                        "staff": scode,
                        "date": str(item.get("date") or ""),
                        "home_ward_id": hwid or None,
                        "message": (
                            f"外援人员 {scode} 在 {item.get('date')} 的跨区支援授权已撤销或失效"
                        ),
                    }
                )
        if revoked_errors:
            raise ApiError(
                409,
                "SUPPORT_AUTHORIZATION_REVOKED",
                "跨区支援授权已撤销，不能发布包含失效外援安排的班表",
                "请重新生成或调整班表后再发布",
                revoked_errors[:100],
            )

    if float_out_items:
        rows = conn.execute(
            """
            SELECT s.id AS staff_id, s.code AS staff_code, sw.support_ward_id
              FROM staff_support_ward sw
              JOIN staff s
                ON s.id = sw.staff_id
               AND s.tenant_id = sw.tenant_id
               AND s.ward_id = sw.home_ward_id
             WHERE sw.home_ward_id = %s
               AND sw.revoked_at IS NULL
               AND s.archived_at IS NULL
            """,
            (ward_id,),
        ).fetchall()
        active_by_id = {(str(r["staff_id"]), str(r["support_ward_id"])) for r in rows}
        active_by_code = {(str(r["staff_code"]), str(r["support_ward_id"])) for r in rows}
        revoked_float: list[dict[str, Any]] = []
        for scode, day_iso, target_wid, sid in float_out_items:
            ok = (
                (sid, target_wid) in active_by_id
                if sid is not None
                else (scode, target_wid) in active_by_code
            )
            if not ok:
                revoked_float.append(
                    {
                        "staff": scode,
                        "date": day_iso,
                        "support_ward_id": target_wid,
                        "message": f"人员 {scode} 在 {day_iso} 支援目标病区的授权已撤销或失效",
                    }
                )
        if revoked_float:
            raise ApiError(
                409,
                "SUPPORT_AUTHORIZATION_REVOKED",
                "跨区支援授权已撤销，不能发布包含失效外派安排的班表",
                "请重新生成或调整班表后再发布",
                revoked_float[:100],
            )


def check_publishable(
    conn: Conn,
    ward_id: uuid.UUID,
    period: dict[str, Any],
    row_or_cells: Mapping[str, Any],
    assignments: Sequence[Mapping[str, Any]] | None = None,
) -> None:
    """Zero hard violations under the current rules, configuration and requests."""
    from nsched_api.jobs import validated  # local import: jobs imports this module's peers

    if "cells" in row_or_cells and isinstance(row_or_cells["cells"], Mapping):
        cells = row_or_cells["cells"]
        if assignments is None:
            assignments = row_or_cells.get("assignments")
            if assignments is None:
                dates = period_dates(period["start_date"], period["end_date"])
                input_shifts = load_version_solve_input_shifts(conn, row_or_cells)
                shift_by_code = {s["code"]: s for s in load_shift_types(conn, ward_id)}
                assignments = version_assignments(
                    row_or_cells,
                    dates,
                    ward_id,
                    shift_by_code,
                    conn=conn,
                    input_shifts=input_shifts,
                )
    else:
        cells = row_or_cells

    if (
        assignments is not None
        and isinstance(row_or_cells, Mapping)
        and "input_id" in row_or_cells
        and any("is_night" not in a and "night_status" not in a for a in assignments)
    ):
        assignments = normalize_frozen_assignments(conn, row_or_cells, assignments)

    snap = build(conn, ward_id, period)
    problem = validated(snap, "请先修正配置")
    checked = validation(
        problem,
        cells_to_roster(cells, period["start_date"]),
        assignments=assignments,
        ward_id=ward_id,
        conn=conn,
        unverified_historical_nights=snap.unverified_historical_nights,
    )
    if checked["hard_violations"]:
        raise ApiError(
            422,
            "PUBLISH_BLOCKED",
            "班表还有违反必须遵守的规则的地方，不能发布",
            f"共 {checked['hard_violations']} 处违规，请修正后再发布",
            [
                {
                    "path": "cells",
                    "rule_id": v["rule_id"],
                    "label": v["label"],
                    "staff": v["staff"],
                    "dates": v["dates"],
                    "message": f"{v['label']}：{v['staff'] or '全科'} {'、'.join(v['dates'])}",
                }
                for v in checked["violations"][:100]
            ],
        )


def check_change_authorization(
    conn: Conn, period: dict[str, Any], row: dict[str, Any], changes: list[dict[str, Any]]
) -> None:
    """Recheck immutable, server-created permission against the publication being replaced."""
    # New staff/cells have no published assignment to unlock; the ordinary current-rule
    # validation still applies to them. Deleting an existing assignment is protected.
    changes = [c for c in changes if c["before"] is not None]
    if not changes:
        return
    authorization = row["change_authorization"]
    if row["source"] == "repair" and row["job_id"]:
        job = conn.execute(
            "SELECT repair FROM solve_job WHERE id = %s AND period_id = %s AND kind = 'repair'",
            (row["job_id"], period["id"]),
        ).fetchone()
        repair = job["repair"] if job else None
        if repair is not None:
            authorization = {
                "base_version": repair["base_version"],
                "cells": [
                    {"staff": c["staff"], "date": c["date"]}
                    for c in changes
                    if c["date"] >= repair["start_date"]
                ],
            }
    if authorization is not None:
        if authorization["base_version"] != period["published_version"]:
            raise ApiError(
                409,
                "PUBLICATION_BASE_CHANGED",
                "候选对应的已发布班表已经变化",
                "请基于当前已发布班表重新修复，或填写解锁理由另存新版本",
                current_version=period["published_version"],
            )
        if "assignments" in authorization and authorization["assignments"] is not None:
            allowed_slots = {
                (a["staff"], a["date"], a.get("slot", "primary"))
                for a in authorization["assignments"]
            }
            if all(
                (c["staff"], c["date"], c.get("slot", "primary")) in allowed_slots for c in changes
            ):
                return
        else:
            allowed = {(c["staff"], c["date"]) for c in authorization.get("cells", [])}
            if all(
                c.get("slot", "primary") == "primary" and (c["staff"], c["date"]) in allowed
                for c in changes
            ):
                return
    raise ApiError(
        422,
        "PUBLISHED_CHANGE_NOT_AUTHORIZED",
        "候选没有获得修改这些已发布班次的授权",
        "请填写解锁理由另存新版本，或基于当前发布版本发起修复、换班",
    )


def publish(
    conn: Conn,
    request: Request,
    scope: WardScope,
    period: dict[str, Any],
    version: int,
    expected_head: int,
    note: str | None,
) -> dict[str, Any]:
    """Publish ``version`` (moving the current version to it if needed). Period row locked."""
    require_pc_channel(request)
    if not scope.principal.can_publish_ward(scope.ward_id):
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色没有排班发布权限")
    if period["roster_version"] != expected_head:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "当前班表已被修改，请刷新后重试",
            current_version=period["roster_version"],
        )
    if period["published_version"] == version:
        raise ApiError(409, "ALREADY_PUBLISHED", "这个版本已经发布")
    row = load_version(conn, period["id"], version)
    previous = period["published_version"]
    prev_row = load_version(conn, period["id"], previous) if previous is not None else None

    active_approval = load_active_approval(conn, period["id"])
    latest_for_version = load_latest_approval_for_version(conn, period["id"], version)
    approved_record = (
        active_approval
        if (
            active_approval is not None
            and active_approval["status"] == "approved"
            and active_approval["roster_version"] == version
        )
        else None
    )

    changes: list[dict[str, Any]] = []
    if prev_row is not None:
        if prev_row.get("assignments") is not None and row.get("assignments") is not None:
            changes = changes_between_assignments(prev_row["assignments"], row["assignments"])
        else:
            changes = changes_between(period["start_date"], prev_row["cells"], row["cells"])
        check_change_authorization(conn, period, row, changes)

    # Strict unified order (S33-Q2 + P1-09):
    # 0. active support authorization check (409 SUPPORT_AUTHORIZATION_REVOKED)
    # 1. hard-rule check (422 PUBLISH_BLOCKED)
    # 2. week1 dependency stale (409 WEEK1_DEPENDENCY_STALE, above approval/drift gates)
    # 3. multi-assignment / approval / input-drift gates
    check_support_authorizations(conn, scope.ward_id, row)
    check_publishable(conn, scope.ward_id, period, row)
    raise_if_week1_dependency_stale(conn, scope.ward_id, row, approved_record or latest_for_version)

    if _row_is_multi(row) or (prev_row is not None and _row_is_multi(prev_row)):
        if approved_record is None:
            raise ApiError(
                422,
                "PUBLISH_MULTI_ASSIGNMENT_NOT_READY",
                "包含同日多班或听班安排的版本尚不能发布",
                "多班版本需经审批通过且满足全部硬约束后方可发布；填写解锁理由不能代替审批",
            )
    elif prev_row is not None and row["source"] in ("swap", "repair"):
        # Post-publish single-shift swap/repair stays directly publishable after baseline auth
        pass
    elif approved_record is None and (
        bool(period.get("approval_required"))
        or (active_approval is not None and active_approval["status"] == "pending_approval")
        or (latest_for_version is not None and latest_for_version["status"] == "rejected")
    ):
        raise ApiError(
            409,
            "APPROVAL_REQUIRED",
            "该排班周期需审批通过后方可发布",
            "请先送审并等待科护士长或护理部审批通过",
        )

    if approved_record is not None and has_input_drifted(
        conn, scope.ward_id, period, approved_record
    ):
        raise ApiError(
            409,
            "APPROVAL_STALE_REVALIDATE_REQUIRED",
            "审批后规则、人员配置或请假意愿已变化，请重新校验并送审",
        )

    if version != period["roster_version"]:
        assert move_head(conn, period["id"], period["roster_version"], version)
    if active_approval is not None and active_approval["roster_version"] != version:
        invalidate_active_approvals(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            period_id=period["id"],
            reason="roster_published_other_version",
            request=request,
            scope=scope,
        )
    if previous is None:
        notify = sorted(row["cells"])
        kind = "publish"
    else:
        notify = sorted({c["staff"] for c in changes})
        kind = KIND_BY_SOURCE.get(row["source"], "change")
    approval_id = approved_record["id"] if approved_record is not None else None
    conn.execute(
        """
        INSERT INTO roster_publication (id, tenant_id, ward_id, period_id, version, kind,
            previous_version, changes, notify, note, published_by, approval_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            uuid7(),
            scope.tenant_id,
            scope.ward_id,
            period["id"],
            version,
            kind,
            previous,
            Jsonb(changes),
            notify,
            note,
            scope.principal.user_id,
            approval_id,
        ),
    )
    conn.execute(
        "UPDATE schedule_period SET published_version = %s WHERE id = %s", (version, period["id"])
    )
    invalidate_dependent_week_approvals(
        conn,
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        week1_period_id=period["id"],
        new_published_version=version,
        request=request,
        scope=scope,
    )
    audit.record(
        conn,
        request,
        scope,
        "roster.publish",
        "roster_version",
        f"{period['id']}:{version}",
        {
            "kind": kind,
            "changed_cells": len(changes),
            "notify": len(notify),
            "approval_id": str(approval_id) if approval_id is not None else None,
        },
    )
    dispatch_roster_published_bcc(
        conn,
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        period=period,
        version=version,
        notify_codes=notify,
        changes=changes,
        created_by=scope.principal.user_id,
    )
    from nsched_api.domain.work_hours import sync_published_period_hours

    sync_published_period_hours(
        conn,
        scope.tenant_id,
        scope.ward_id,
        period["id"],
        scope.principal.user_id,
        respect_auto_switch=True,
    )
    return {
        "published_version": version,
        "kind": kind,
        "notify": notify,
        "changed_cells": len(changes),
        "changes": changes[:500],
        "approval_id": str(approval_id) if approval_id is not None else None,
    }


def publish_roster_mutation(
    conn: Conn,
    request: Request,
    scope: WardScope,
    *,
    period: dict[str, Any],
    base_row: Mapping[str, Any],
    base_assignments: Sequence[Mapping[str, Any]],
    raw_next_assignments: Sequence[Mapping[str, Any]],
    affected_slots: Sequence[Mapping[str, str]],
    dates: list[date],
    staff_codes: set[str],
    shift_by_code: Mapping[str, Mapping[str, Any]],
    version_source: str,
    was_published: bool,
    auth_version: int,
    note: str | None,
    rule_violation_code: str,
    rule_violation_message: str,
    invalidation_reason: str,
    skip_external_sync: bool = False,
) -> tuple[int, list[dict[str, Any]], list[dict[str, Any]]]:
    """Unified transactional path for deriving a new roster version (and publishing when live).

    Used by change requests and open-shift approvals (P1-10):
    (a) Preserves frozen attributes on unchanged parent assignments while resolving mutated slots
        against current shift templates.
    (b) Runs active support authorization, independent hard-rule validation, and week1 dependency
        freshness checks.
    (c) Invalidates any active pending/approved approvals on this period so old approvals never
        block subsequent submissions.
    (d) When mutating a published version, writes roster_publication, advances published_version,
        invalidates dependent week2 approvals, and syncs plan work hours in the same transaction.
    """
    from nsched_api.domain.work_hours import sync_published_period_hours
    from nsched_api.jobs import store_input, validated

    period_id = period["id"]
    mutated_slots = {
        (str(a["staff"]), str(a["date"]), str(a.get("slot", "primary"))) for a in affected_slots
    }
    topology = ward_topology(conn, scope.ward_id)
    ward_depts = writable_ward_departments(conn, scope.principal)
    parent_input_shifts = load_version_solve_input_shifts(conn, base_row)
    staff_id_by_code = {
        str(s["code"]): s["id"] for s in load_staff(conn, scope.ward_id, include_archived=True)
    }
    resolved_assignments = resolve_assignments(
        raw_next_assignments,
        ward_id=scope.ward_id,
        dates=dates,
        staff_codes=staff_codes,
        shift_by_code=shift_by_code,
        principal=scope.principal,
        topology=topology,
        ward_departments=ward_depts,
        parent_assignments=base_assignments,
        source=version_source,
        period_start=period["start_date"],
        preserve_unchanged_parent=True,
        mutated_slots=mutated_slots,
        parent_input_shifts=parent_input_shifts,
        staff_id_by_code=staff_id_by_code,
    )
    check_float_out_edit_consistency(
        conn,
        ward_id=scope.ward_id,
        principal=scope.principal,
        parent_assignments=base_assignments,
        incoming_assignments=resolved_assignments,
        staff_id_by_code=staff_id_by_code,
    )
    candidate_cells = project_primary_cells(
        resolved_assignments, dates, staff_codes=sorted(set(base_row["cells"]) | staff_codes)
    )

    if was_published:
        check_support_authorizations(conn, scope.ward_id, {"assignments": resolved_assignments})

    try:
        check_publishable(
            conn, scope.ward_id, period, candidate_cells, assignments=resolved_assignments
        )
    except ApiError as exc:
        if exc.code == "PUBLISH_BLOCKED":
            raise ApiError(
                422,
                rule_violation_code,
                rule_violation_message,
                exc.detail,
                errors=exc.errors,
            ) from exc
        raise

    raise_if_week1_dependency_stale(conn, scope.ward_id, base_row, None)

    snap = build(conn, scope.ward_id, period)
    problem = validated(snap, "请先修正配置")
    input_row = store_input(
        conn,
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        period_id=period_id,
        snap=snap,
        detail="请先修正配置",
    )
    checked = validation(
        problem,
        cells_to_roster(candidate_cells, period["start_date"]),
        assignments=resolved_assignments,
        ward_id=scope.ward_id,
        conn=conn,
        unverified_historical_nights=snap.unverified_historical_nights,
    )
    dep = resolve_prev_week_dependency(conn, scope.ward_id, period)
    sources = {s: dict(d) for s, d in (base_row.get("cell_sources") or {}).items()}
    for aff in affected_slots:
        if aff.get("slot", "primary") == "primary":
            sources.setdefault(str(aff["staff"]), {})[str(aff["date"])] = version_source

    new_version = insert_version(
        conn,
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        period_id=period_id,
        source=version_source,
        cells=candidate_cells,
        input_row=input_row,
        hard_violations=checked["hard_violations"],
        parent_version=auth_version,
        cell_sources=sources,
        locks=base_row["locks"],
        created_by=scope.principal.user_id,
        note=note,
        change_authorization={
            "base_version": auth_version,
            "assignments": [dict(a) for a in affected_slots],
        },
        assignments=resolved_assignments,
        has_multi_assignments=has_non_primary_or_multi(resolved_assignments),
        depends_on_period_id=dep.period_id if dep is not None else None,
        depends_on_version=dep.version if dep is not None else None,
        depends_on_published_version=dep.published_version if dep is not None else None,
        depends_on_fingerprint=dep.fingerprint if dep is not None else None,
    )
    assert move_head(conn, period_id, int(period["roster_version"]), new_version)

    # Invalidate any active pending/approved approvals on this period (P1-10c)
    invalidate_active_approvals(
        conn,
        tenant_id=scope.tenant_id,
        ward_id=scope.ward_id,
        period_id=period_id,
        reason=invalidation_reason,
        request=request,
        scope=scope,
    )

    changes: list[dict[str, Any]] = []
    if was_published:
        if base_row.get("assignments") is not None:
            changes = changes_between_assignments(base_assignments, resolved_assignments)
        else:
            changes = changes_between(period["start_date"], base_row["cells"], candidate_cells)
        notify = sorted({c["staff"] for c in changes})
        pub_kind = KIND_BY_SOURCE.get(version_source, "change")
        conn.execute(
            """
            INSERT INTO roster_publication
                (id, tenant_id, ward_id, period_id, version, kind, previous_version,
                 changes, notify, note, published_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                uuid7(),
                scope.tenant_id,
                scope.ward_id,
                period_id,
                new_version,
                pub_kind,
                auth_version,
                Jsonb(changes),
                notify,
                note,
                scope.principal.user_id,
            ),
        )
        conn.execute(
            "UPDATE schedule_period SET published_version = %s WHERE id = %s",
            (new_version, period_id),
        )
        invalidate_dependent_week_approvals(
            conn,
            tenant_id=scope.tenant_id,
            ward_id=scope.ward_id,
            week1_period_id=period_id,
            new_published_version=new_version,
            request=request,
            scope=scope,
        )
        sync_published_period_hours(
            conn,
            scope.tenant_id,
            scope.ward_id,
            period_id,
            scope.principal.user_id,
            respect_auto_switch=True,
            skip_external_sync=skip_external_sync,
        )

    return new_version, resolved_assignments, changes


def _row_is_multi(row: Mapping[str, Any]) -> bool:
    if row.get("has_multi_assignments"):
        return True
    stored = row.get("assignments")
    return stored is not None and has_non_primary_or_multi(stored)


def unlocked_cells(
    period: dict[str, Any], published: dict[str, list[str]], cells: dict[str, list[str]]
) -> list[tuple[str, int, str]]:
    """Published cells a manual version changes: (staff, day index, published code)."""
    out = []
    for staff, row in sorted(published.items()):
        new = cells.get(staff)
        for i, code in enumerate(row):
            if new is None or i >= len(new) or new[i] != code:
                out.append((staff, i, code))
    return out


def unlock_errors(period: dict[str, Any], unlocked: list[tuple[str, int, str]]) -> list[dict]:
    dates = period_dates(period["start_date"], period["end_date"])
    return [
        {
            "path": f"cells.{staff}[{i}]",
            "message": f"{staff} {dates[i].isoformat()} 已发布为 {code}",
        }
        for staff, i, code in unlocked[:200]
    ]
