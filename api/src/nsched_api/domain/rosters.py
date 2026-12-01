"""Roster versions: immutable cell grids and multi-assignment records per period.

Cells are stored as ``{staff_code: [shift_code per day]}`` from the period start (S07 AC-12,
AC-15, AC-16). S26 (1B) adds ``assignments`` as the canonical multi-assignment representation
under Route A (primary T01 track + independent standby/oncall slots) while preserving legacy
``cells`` projection and lossless writeback guards.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from psycopg.types.json import Jsonb

from nsched_api.auth import Principal
from nsched_api.db import Conn
from nsched_api.domain.config import effective_shift_segments
from nsched_api.domain.org import WardTopology
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

Roster = dict[tuple[str, date], str]
Cells = dict[str, list[str]]
Assignment = dict[str, Any]

SLOT_ORDER = {
    "primary": 0,
    "standby": 1,
    "oncall_tier2": 2,
    "oncall_tier3": 3,
}
VALID_SLOTS = frozenset(SLOT_ORDER)
ALLOWED_SCOPE_LEVELS_BY_SLOT: dict[str, frozenset[str]] = {
    "primary": frozenset({"ward"}),
    "standby": frozenset({"ward"}),
    "oncall_tier2": frozenset({"department", "ward"}),
    "oncall_tier3": frozenset({"campus", "ward"}),
}

VERSION_COLUMNS = (
    "id, period_id, version, source, parent_version, cells, cell_sources, locks, input_id, "
    "job_id, joint_job_id, rule_set_version, config_version, requests_version, hard_violations, "
    "publishable, note, created_at, change_authorization, assignments, has_multi_assignments, "
    "depends_on_period_id, depends_on_version, depends_on_published_version, depends_on_fingerprint"
)


def period_dates(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def roster_to_cells(roster: Mapping[tuple[str, date], str], dates: list[date]) -> Cells:
    codes = sorted({s for s, _d in roster})
    return {s: [roster.get((s, d), "") for d in dates] for s in codes}


def cells_to_roster(cells: Mapping[str, list[str]], start: date) -> Roster:
    return {
        (s, start + timedelta(days=i)): code
        for s, row in cells.items()
        for i, code in enumerate(row)
        if code
    }


def _assignment_sort_key(item: Mapping[str, Any]) -> tuple[str, str, int, str, str]:
    return (
        str(item["staff"]),
        str(item["date"]),
        SLOT_ORDER.get(str(item["slot"]), 99),
        str(item["shift_code"]),
        str(item.get("assignment_id") or ""),
    )


def _assignment_staff_key(item: Mapping[str, Any]) -> tuple[str, ...]:
    if item.get("is_external_support"):
        sid = str(item.get("staff_id") or "")
        if sid:
            return ("ext_id", sid)
        return ("ext_wc", str(item.get("home_ward_id") or ""), str(item["staff"]))
    return ("local", str(item["staff"]))


def has_non_primary_or_multi(assignments: Sequence[Mapping[str, Any]]) -> bool:
    """Whether any assignment uses a non-primary slot or shares (person, date) with another."""
    seen: set[tuple[tuple[str, ...], str]] = set()
    for item in assignments:
        if item.get("slot") != "primary":
            return True
        key = (_assignment_staff_key(item), str(item["date"]))
        if key in seen:
            return True
        seen.add(key)
    return False


def project_primary_cells(
    assignments: Sequence[Mapping[str, Any]],
    dates: list[date],
    staff_codes: Sequence[str] = (),
) -> Cells:
    """Project primary-slot assignments onto the legacy ``{staff: [code per day]}`` grid."""
    date_index = {d.isoformat(): i for i, d in enumerate(dates)}
    local_staff = {str(a["staff"]) for a in assignments if not a.get("is_external_support")}
    all_staff = sorted(set(staff_codes) | local_staff)
    cells: Cells = {s: [""] * len(dates) for s in all_staff}
    for item in assignments:
        if item.get("slot") != "primary" or item.get("is_external_support"):
            continue
        idx = date_index.get(str(item["date"]))
        if idx is not None:
            cells[str(item["staff"])][idx] = str(item["shift_code"])
    return cells


def _normalize_segments(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for seg in raw or []:
        entry: dict[str, Any] = {"start": str(seg["start"]), "end": str(seg["end"])}
        if "day_offset" in seg and seg["day_offset"] is not None:
            entry["day_offset"] = int(seg["day_offset"])
        else:
            entry["day_offset"] = 0
        out.append(entry)
    return out


def segments_scheduled_minutes(segments: Sequence[Mapping[str, Any]]) -> int:
    """Total scheduled duration in minutes from shift segments (never paid_minutes)."""
    total = 0
    for seg in segments or ():
        sh, sm = (int(part) for part in str(seg["start"]).split(":")[:2])
        eh, em = (int(part) for part in str(seg["end"]).split(":")[:2])
        start_min = sh * 60 + sm
        end_min = eh * 60 + em
        if end_min <= start_min:
            end_min += 24 * 60
        total += end_min - start_min
    return total


def _parent_index(
    parent_assignments: Sequence[Mapping[str, Any]] | None,
) -> dict[tuple[str, str, str, str], str]:
    idx: dict[tuple[str, str, str, str], str] = {}
    for item in parent_assignments or ():
        if item.get("is_external_support"):
            continue
        key = (
            str(item["staff"]),
            str(item["date"]),
            str(item["slot"]),
            str(item["shift_code"]),
        )
        aid = item.get("assignment_id")
        if aid and key not in idx:
            idx[key] = str(aid)
    return idx


def load_version_solve_input_shifts(
    conn: Conn, row: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    """Load frozen shift definitions from a roster version's immutable solve_input snapshot."""
    input_id = row.get("input_id")
    if input_id is None:
        return {}
    si = conn.execute("SELECT problem FROM solve_input WHERE id = %s", (input_id,)).fetchone()
    if si is None or not isinstance(si.get("problem"), Mapping):
        return {}
    problem = si["problem"]
    night_rule_codes: set[str] = set()
    for rule in problem.get("rules") or ():
        if not isinstance(rule, Mapping):
            continue
        rid = str(rule.get("id") or "")
        if rid in (
            "gov-night-interval",
            "gov-monthly-night-max",
            "gov-consecutive-night-max",
        ) or any(
            marker in rid
            for marker in (
                ":gov-night-interval",
                ":gov-monthly-night-max",
                ":gov-consecutive-night-max",
            )
        ):
            params = rule.get("params")
            if isinstance(params, Mapping):
                shifts_sel = params.get("shifts")
                if isinstance(shifts_sel, Mapping) and isinstance(shifts_sel.get("codes"), list):
                    night_rule_codes.update(str(c) for c in shifts_sel["codes"])
    out: dict[str, dict[str, Any]] = {}
    for st in problem.get("shift_types") or ():
        if isinstance(st, Mapping) and st.get("code"):
            code = str(st["code"])
            entry = dict(st)
            if "is_night" not in entry and code in night_rule_codes:
                entry["_rule_is_night"] = True
            out[code] = entry
    return out


def _segments_cross_midnight(segments: Sequence[Mapping[str, Any]]) -> bool:
    for seg in segments:
        start = str(seg.get("start") or "")
        end = str(seg.get("end") or "")
        if start and end and end <= start:
            return True
    return False


def _infer_frozen_is_night(
    item: Mapping[str, Any],
    *,
    input_shift: Mapping[str, Any] | None,
    current_shift: Mapping[str, Any] | None = None,
) -> bool | None:
    """Resolve frozen is_night via 3-state precedence strictly from frozen evidence.

    Never consults live ``current_shift`` templates so mutating a shift template
    (night->day or day->night) can never retroactively reclassify historical shifts.
    """
    _ = current_shift
    ns = item.get("night_status")
    if ns == "unknown":
        return None
    raw = item.get("is_night")
    if isinstance(raw, bool):
        return raw
    if ns == "true":
        return True
    if ns == "false":
        return False
    if input_shift is not None:
        in_raw = input_shift.get("is_night")
        if isinstance(in_raw, bool):
            return in_raw
        if str(input_shift.get("state") or "work") != "work":
            return False
        in_tags = set(input_shift.get("tags") or ())
        if "night" in in_tags or input_shift.get("_rule_is_night"):
            return True
        if in_tags & {"day", "rest", "off", "leave"}:
            return False
        eff_slot = str(item.get("slot") or input_shift.get("slot") or "primary")
        frozen_segs = _normalize_segments(item.get("segments")) or _normalize_segments(
            input_shift.get("segments")
        )
        if eff_slot == "primary" and _segments_cross_midnight(frozen_segs):
            return True
        # Genuinely ambiguous legacy shift (no explicit is_night, no 'night'/'day' tag, no
        # night governance rule, non-overnight segments): do NOT trust live current_shift
        # and do NOT fabricate authoritative False.
        return None
    # Frozen solve_input shift missing (input_id IS NULL or code absent from solve_input):
    # determine strictly from frozen assignment evidence only, never from live shift_type.
    item_state = item.get("state")
    if isinstance(item_state, str) and item_state and item_state != "work":
        return False
    eff_slot = str(item.get("slot") or "primary")
    raw_segs = item.get("segments")
    frozen_segs = _normalize_segments(raw_segs)
    if eff_slot == "primary" and _segments_cross_midnight(frozen_segs):
        return True
    if (
        eff_slot == "primary"
        and isinstance(raw_segs, list)
        and len(frozen_segs) == 0
        and int(item.get("paid_minutes") or 0) == 0
    ):
        return False
    return None


def assignments_from_cells(
    cells: Mapping[str, list[str]],
    dates: list[date],
    ward_id: uuid.UUID,
    shift_by_code: Mapping[str, Mapping[str, Any]],
    *,
    source: str = "manual",
    parent_assignments: Sequence[Mapping[str, Any]] | None = None,
    deterministic_ids: bool = False,
    period_start: date | None = None,
    input_shifts: Mapping[str, Mapping[str, Any]] | None = None,
    from_live_templates: bool = True,
) -> list[Assignment]:
    """Build normalized primary assignments from a legacy ``cells`` grid."""
    _ = period_start
    ward_scope = {"level": "ward", "id": str(ward_id)}
    reused = _parent_index(parent_assignments)
    items: list[Assignment] = []
    for staff in sorted(cells):
        row = cells[staff]
        for i, code in enumerate(row):
            if not code or i >= len(dates):
                continue
            day_iso = dates[i].isoformat()
            shift = shift_by_code.get(code)
            in_shift = (input_shifts or {}).get(code)
            key = (staff, day_iso, "primary", code)
            if key in reused:
                aid = reused[key]
            elif deterministic_ids:
                aid = f"legacy:{staff}:{day_iso}:primary"
            else:
                aid = str(uuid7())
            if in_shift is not None:
                segs = _normalize_segments(in_shift.get("segments"))
            elif shift is not None:
                segs = _normalize_segments(effective_shift_segments(shift, dates[i]))
            else:
                segs = []
            if in_shift is not None and in_shift.get("paid_minutes") is not None:
                paid_min = int(in_shift["paid_minutes"])
            elif shift is not None:
                paid_min = int(shift.get("paid_minutes", 0))
            else:
                paid_min = 0
            if in_shift is not None or not from_live_templates:
                inferred_night = _infer_frozen_is_night({}, input_shift=in_shift)
            elif shift is not None:
                if str(shift.get("state") or "work") != "work":
                    inferred_night = False
                else:
                    inferred_night = bool(
                        shift.get("is_night") or "night" in (shift.get("tags") or ())
                    )
            else:
                inferred_night = None
            entry: Assignment = {
                "assignment_id": aid,
                "staff": staff,
                "date": day_iso,
                "slot": "primary",
                "shift_code": code,
                "shift_version": shift.get("version") if shift else None,
                "service_scope": ward_scope,
                "segments": segs,
                "paid_minutes": paid_min,
                "source": source,
            }
            if inferred_night is not None:
                entry["is_night"] = inferred_night
            else:
                entry["night_status"] = "unknown"
            items.append(entry)
    items.sort(key=_assignment_sort_key)
    return items


def normalize_frozen_assignments(
    conn: Conn | None,
    row: Mapping[str, Any] | None,
    assignments: Sequence[Mapping[str, Any]],
    *,
    input_shifts: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Normalize legacy assignments missing both ``is_night`` and ``night_status``
    strictly from frozen evidence (never live shift templates)."""
    if not any("is_night" not in a and "night_status" not in a for a in assignments):
        return [dict(a) for a in assignments]
    if input_shifts is not None:
        resolved_input_shifts = input_shifts
    elif conn is not None and row is not None and "input_id" in row:
        resolved_input_shifts = load_version_solve_input_shifts(conn, row)
    else:
        resolved_input_shifts = {}
    normalized: list[dict[str, Any]] = []
    for item in assignments:
        if "is_night" not in item and "night_status" not in item:
            inferred = _infer_frozen_is_night(
                item,
                input_shift=resolved_input_shifts.get(str(item.get("shift_code") or "")),
            )
            cloned = dict(item)
            if inferred is not None:
                cloned["is_night"] = inferred
            else:
                cloned["night_status"] = "unknown"
            normalized.append(cloned)
        else:
            normalized.append(dict(item))
    return normalized


def version_assignments(
    row: Mapping[str, Any],
    dates: list[date],
    ward_id: uuid.UUID,
    shift_by_code: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    conn: Conn | None = None,
    input_shifts: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[Assignment]:
    """Return stored assignments, or deterministically project legacy single-shift rows."""
    stored = row.get("assignments")
    if stored is not None:
        if conn is not None or input_shifts is not None:
            return normalize_frozen_assignments(conn, row, stored, input_shifts=input_shifts)
        return list(stored)
    resolved_input_shifts = input_shifts
    if resolved_input_shifts is None and conn is not None:
        resolved_input_shifts = load_version_solve_input_shifts(conn, row)
    source = "auto" if row.get("source") == "solve" else "manual"
    return assignments_from_cells(
        row["cells"],
        dates,
        ward_id,
        shift_by_code or {},
        source=source,
        deterministic_ids=True,
        input_shifts=resolved_input_shifts,
        from_live_templates=False,
    )


def merge_cells_with_parent_assignments(
    cells: Mapping[str, list[str]],
    dates: list[date],
    ward_id: uuid.UUID,
    shift_by_code: Mapping[str, Mapping[str, Any]],
    *,
    parent_assignments: Sequence[Mapping[str, Any]] | None,
    source: str = "manual",
    period_start: date | None = None,
    include_external_support: bool = False,
    staff_id_by_code: Mapping[str, uuid.UUID | str] | None = None,
) -> list[Assignment]:
    """Build primary assignments from ``cells`` while preserving frozen metadata of untouched
    parent cells verbatim (R6-A P0-2)."""
    projected = assignments_from_cells(
        cells,
        dates,
        ward_id,
        shift_by_code,
        source=source,
        parent_assignments=parent_assignments,
        period_start=period_start,
    )
    if not parent_assignments:
        if staff_id_by_code:
            for item in projected:
                sid = staff_id_by_code.get(str(item["staff"]))
                if sid is not None:
                    item["staff_id"] = str(sid)
        return projected

    parent_primary: dict[tuple[str, str, str], Mapping[str, Any]] = {}
    external_items: list[Assignment] = []
    for pitem in parent_assignments:
        if bool(pitem.get("is_external_support")):
            if include_external_support:
                external_items.append(dict(pitem))
            continue
        if pitem.get("slot") != "primary":
            continue
        key = (str(pitem["staff"]), str(pitem["date"]), str(pitem["shift_code"]))
        if key not in parent_primary:
            parent_primary[key] = pitem

    merged: list[Assignment] = []
    for item in projected:
        key = (str(item["staff"]), str(item["date"]), str(item["shift_code"]))
        orig = parent_primary.get(key)
        if orig is not None:
            cloned = dict(orig)
            if staff_id_by_code and "staff_id" not in cloned:
                sid = staff_id_by_code.get(str(cloned["staff"]))
                if sid is not None:
                    cloned["staff_id"] = str(sid)
            merged.append(cloned)
        else:
            if staff_id_by_code and "staff_id" not in item:
                sid = staff_id_by_code.get(str(item["staff"]))
                if sid is not None:
                    item["staff_id"] = str(sid)
            merged.append(item)
    if external_items:
        merged.extend(external_items)
        merged.sort(key=_assignment_sort_key)
    return merged


def resolve_assignments(
    raw_assignments: Sequence[Mapping[str, Any]],
    *,
    ward_id: uuid.UUID,
    dates: list[date],
    staff_codes: set[str],
    shift_by_code: Mapping[str, Mapping[str, Any]],
    principal: Principal | None = None,
    topology: WardTopology | None = None,
    ward_departments: Mapping[uuid.UUID, uuid.UUID | None] | None = None,
    parent_assignments: Sequence[Mapping[str, Any]] | None = None,
    source: str = "manual",
    period_start: date | None = None,
    preserve_unchanged_parent: bool = False,
    mutated_slots: set[tuple[str, str, str]] | None = None,
    parent_input_shifts: Mapping[str, Mapping[str, Any]] | None = None,
    staff_id_by_code: Mapping[str, uuid.UUID | str] | None = None,
) -> list[Assignment]:
    """Validate and enrich client assignments from trusted server templates and org scopes."""
    _ = period_start
    allowed_dates = {d.isoformat() for d in dates}
    ward_scope = {"level": "ward", "id": str(ward_id)}
    reused = _parent_index(parent_assignments)
    trusted_float_out: dict[tuple[str, str, str, str, str, str], Mapping[str, Any]] = {}
    trusted_ext_support: dict[tuple[str, str, str, str, str], Mapping[str, Any]] = {}
    unchanged_parent_map: dict[tuple[str, str, str, str, str, str], Mapping[str, Any]] = {}
    for pitem in parent_assignments or ():
        p_staff = str(pitem["staff"])
        p_date = str(pitem["date"])
        p_slot = str(pitem["slot"])
        p_code = str(pitem["shift_code"])
        p_scope = pitem.get("service_scope")
        p_scope_level = (
            str(p_scope.get("level") or "ward") if isinstance(p_scope, Mapping) else "ward"
        )
        p_scope_id = (
            str(p_scope.get("id") or str(ward_id)) if isinstance(p_scope, Mapping) else str(ward_id)
        )
        live_shift = shift_by_code.get(p_code)
        live_is_night = bool(
            live_shift and (live_shift.get("is_night") or "night" in (live_shift.get("tags") or ()))
        )
        frozen_night_downgraded = pitem.get("is_night") is True and not live_is_night
        if not pitem.get("is_external_support") and (
            preserve_unchanged_parent
            or pitem.get("night_status") == "unknown"
            or frozen_night_downgraded
        ):
            unchanged_parent_map[(p_staff, p_date, p_slot, p_code, p_scope_level, p_scope_id)] = (
                pitem
            )
        if pitem.get("source") != "joint_solve":
            continue
        if pitem.get("is_external_support"):
            trusted_ext_support[
                (p_staff, p_date, p_slot, p_code, str(pitem.get("home_ward_id") or ""))
            ] = pitem
        else:
            if isinstance(p_scope, Mapping):
                trusted_float_out[
                    (
                        p_staff,
                        p_date,
                        p_slot,
                        p_code,
                        str(p_scope.get("level") or ""),
                        str(p_scope.get("id") or ""),
                    )
                ] = pitem
    seen_primary: set[tuple[tuple[str, ...], str]] = set()
    seen_slot_code: set[tuple[tuple[str, ...], str, str, str]] = set()
    errors: list[dict[str, str]] = []
    resolved: list[Assignment] = []

    for idx, raw in enumerate(raw_assignments):
        slot = str(raw["slot"])
        staff = str(raw["staff"])
        day_raw = raw["date"]
        day_iso = day_raw.isoformat() if isinstance(day_raw, date) else str(day_raw)
        code = str(raw["shift_code"])
        is_ext = bool(raw.get("is_external_support"))
        home_ward_id_raw = raw.get("home_ward_id")
        parent_joint_item: Mapping[str, Any] | None = None
        if is_ext:
            ext_key = (staff, day_iso, slot, code, str(home_ward_id_raw or ""))
            parent_joint_item = trusted_ext_support.get(ext_key)
            if parent_joint_item is None:
                raise ApiError(
                    403,
                    "FORBIDDEN_EXTERNAL_SUPPORT",
                    "不允许手工伪造跨区支援记录",
                    "跨区支援记录仅可由大科联合排班生成并在原版本基础上沿用",
                )

        scope_in = raw.get("service_scope")
        if scope_in is None:
            if principal is not None and not principal.can_write_ward(ward_id):
                raise ApiError(
                    403,
                    "FORBIDDEN_SERVICE_SCOPE",
                    "没有权限为该组织范围排班",
                    "当前账号没有该病区的排班写权",
                )
            scope_out = dict(ward_scope)
        elif (
            not is_ext
            and (
                str(scope_in.get("level") or "") != "ward"
                or str(scope_in.get("id") or "") != str(ward_id)
            )
            and (
                staff,
                day_iso,
                slot,
                code,
                str(scope_in.get("level") or ""),
                str(scope_in.get("id") or ""),
            )
            in trusted_float_out
        ):
            # Trusted joint-solve float-out or department-scoped oncall carried forward verbatim.
            scope_out = {
                "level": str(scope_in.get("level")),
                "id": str(scope_in.get("id")),
            }
            parent_joint_item = trusted_float_out[
                (
                    staff,
                    day_iso,
                    slot,
                    code,
                    str(scope_in.get("level") or ""),
                    str(scope_in.get("id") or ""),
                )
            ]
        else:
            level = str(scope_in.get("level") or "")
            raw_scope_id = str(scope_in.get("id") or "")
            if principal is None:
                if level != "ward" or raw_scope_id != str(ward_id):
                    raise ApiError(
                        403,
                        "FORBIDDEN_SERVICE_SCOPE",
                        "没有权限为该组织范围排班",
                        "当前账号仅获授权为本病区排班，不能指定无权的大科、院区或其他病区",
                    )
                scope_out = dict(ward_scope)
            else:
                if (
                    level not in ("ward", "department", "campus")
                    or (level == "department" and not principal.write_department_ids)
                    or (level == "campus" and not principal.write_campus_ids)
                    or (level == "ward" and not principal.write_ward_ids)
                ):
                    raise ApiError(
                        403,
                        "FORBIDDEN_SERVICE_SCOPE",
                        "没有权限为该组织范围排班",
                        "当前账号未获该层级组织范围的排班写权",
                    )
                try:
                    scope_uuid = uuid.UUID(raw_scope_id)
                except (ValueError, AttributeError):
                    errors.append(
                        {
                            "path": f"assignments[{idx}].service_scope.id",
                            "message": f"组织范围 ID 格式不合法：{raw_scope_id}",
                        }
                    )
                    continue
                topo_dept = topology.department_id if topology is not None else None
                topo_campuses = topology.campus_ids if topology is not None else frozenset()
                scope_ward_dept = (
                    (ward_departments or {}).get(scope_uuid) if level == "ward" else None
                )
                if not principal.can_use_service_scope(
                    ward_id,
                    level,
                    scope_uuid,
                    ward_department_id=topo_dept,
                    ward_campus_ids=topo_campuses,
                    scope_ward_department_id=scope_ward_dept,
                ):
                    raise ApiError(
                        403,
                        "FORBIDDEN_SERVICE_SCOPE",
                        "没有权限为该组织范围排班",
                        "当前账号未获该病区、大科或院区的排班写权，或目标不属于当前病区组织树",
                    )
                allowed_levels = ALLOWED_SCOPE_LEVELS_BY_SLOT.get(slot)
                if allowed_levels is not None and level not in allowed_levels:
                    errors.append(
                        {
                            "path": f"assignments[{idx}].service_scope.level",
                            "message": f"岗位 {slot} 不允许使用 {level} 级别服务范围",
                        }
                    )
                    continue
                scope_out = {"level": level, "id": str(scope_uuid)}

        if slot not in VALID_SLOTS:
            errors.append({"path": f"assignments[{idx}].slot", "message": f"未知岗位 {slot}"})
            continue
        if not is_ext and staff not in staff_codes:
            errors.append(
                {"path": f"assignments[{idx}].staff", "message": f"人员不在病区中 {staff}"}
            )
            continue
        authoritative_local_sid: str | None = None
        if not is_ext and staff_id_by_code is not None:
            resolved_sid = staff_id_by_code.get(staff)
            if resolved_sid is not None:
                authoritative_local_sid = str(resolved_sid)
                raw_sid = raw.get("staff_id")
                if (
                    raw_sid is not None
                    and str(raw_sid).strip() != ""
                    and str(raw_sid) != authoritative_local_sid
                ):
                    errors.append(
                        {
                            "path": f"assignments[{idx}].staff_id",
                            "message": f"人员 {staff} 的 staff_id 与本病区档案不一致",
                        }
                    )
                    continue
        if is_ext and parent_joint_item is not None:
            parent_ext_sid = parent_joint_item.get("staff_id")
            raw_sid = raw.get("staff_id")
            if (
                parent_ext_sid is not None
                and raw_sid is not None
                and str(raw_sid).strip() != ""
                and str(raw_sid) != str(parent_ext_sid)
            ):
                errors.append(
                    {
                        "path": f"assignments[{idx}].staff_id",
                        "message": f"外援人员 {staff} 的 staff_id 与原支援记录不一致",
                    }
                )
                continue
        if day_iso not in allowed_dates:
            errors.append(
                {"path": f"assignments[{idx}].date", "message": f"日期超出周期 {day_iso}"}
            )
            continue
        preserved_parent_item: Mapping[str, Any] | None = None
        if (
            parent_joint_item is None
            and not is_ext
            and (mutated_slots is None or (staff, day_iso, slot) not in mutated_slots)
        ):
            cand_parent = unchanged_parent_map.get(
                (
                    staff,
                    day_iso,
                    slot,
                    code,
                    str(scope_out.get("level") or "ward"),
                    str(scope_out.get("id") or str(ward_id)),
                )
            )
            if cand_parent is not None:
                preserved_parent_item = cand_parent

        shift = shift_by_code.get(code)
        if shift is None and parent_joint_item is None and preserved_parent_item is None:
            errors.append({"path": f"assignments[{idx}].shift_code", "message": f"未知班种 {code}"})
            continue

        person_key = (
            _assignment_staff_key(parent_joint_item)
            if parent_joint_item is not None
            else ("local", staff)
        )
        if slot == "primary":
            if (person_key, day_iso) in seen_primary:
                errors.append(
                    {
                        "path": f"assignments[{idx}]",
                        "message": f"{staff} 在 {day_iso} 存在多条主班安排",
                    }
                )
                continue
            seen_primary.add((person_key, day_iso))
        dup_key = (person_key, day_iso, slot, code)
        if dup_key in seen_slot_code:
            errors.append(
                {
                    "path": f"assignments[{idx}]",
                    "message": f"{staff} 在 {day_iso} 重复安排了相同岗位与班种",
                }
            )
            continue
        seen_slot_code.add(dup_key)

        aid = raw.get("assignment_id") or reused.get((staff, day_iso, slot, code)) or str(uuid7())
        in_shift = (parent_input_shifts or {}).get(code)
        if parent_joint_item is not None:
            p_segs = _normalize_segments(parent_joint_item.get("segments"))
            if not p_segs and in_shift is not None:
                p_segs = _normalize_segments(in_shift.get("segments"))
            p_night = _infer_frozen_is_night(
                parent_joint_item, input_shift=in_shift, current_shift=shift
            )
            entry_out: Assignment = {
                "assignment_id": str(parent_joint_item.get("assignment_id") or aid),
                "staff": staff,
                "date": day_iso,
                "slot": slot,
                "shift_code": code,
                "shift_version": parent_joint_item.get("shift_version"),
                "service_scope": scope_out,
                "segments": p_segs,
                "paid_minutes": int(parent_joint_item.get("paid_minutes", 0)),
                "source": "joint_solve",
            }
            if p_night is not None:
                entry_out["is_night"] = p_night
            else:
                entry_out["night_status"] = "unknown"
            if parent_joint_item.get("staff_id") is not None:
                entry_out["staff_id"] = str(parent_joint_item["staff_id"])
            elif authoritative_local_sid is not None:
                entry_out["staff_id"] = authoritative_local_sid
        elif preserved_parent_item is not None:
            p_segs = _normalize_segments(preserved_parent_item.get("segments"))
            if not p_segs and in_shift is not None:
                p_segs = _normalize_segments(in_shift.get("segments"))
            p_night = _infer_frozen_is_night(
                preserved_parent_item, input_shift=in_shift, current_shift=shift
            )
            entry_out = {
                "assignment_id": str(preserved_parent_item.get("assignment_id") or aid),
                "staff": staff,
                "date": day_iso,
                "slot": slot,
                "shift_code": code,
                "shift_version": preserved_parent_item.get("shift_version"),
                "service_scope": scope_out,
                "segments": p_segs,
                "paid_minutes": int(preserved_parent_item.get("paid_minutes", 0)),
                "source": str(preserved_parent_item.get("source") or source),
            }
            if p_night is not None:
                entry_out["is_night"] = p_night
            else:
                entry_out["night_status"] = "unknown"
            if authoritative_local_sid is not None:
                entry_out["staff_id"] = authoritative_local_sid
            elif preserved_parent_item.get("staff_id") is not None:
                entry_out["staff_id"] = str(preserved_parent_item["staff_id"])
        else:
            assert shift is not None
            day_obj = day_raw if isinstance(day_raw, date) else date.fromisoformat(day_iso)
            entry_out = {
                "assignment_id": str(aid),
                "staff": staff,
                "date": day_iso,
                "slot": slot,
                "shift_code": code,
                "shift_version": shift.get("version"),
                "service_scope": scope_out,
                "segments": _normalize_segments(effective_shift_segments(shift, day_obj)),
                "paid_minutes": int(shift.get("paid_minutes", 0)),
                "is_night": bool(shift.get("is_night") or "night" in (shift.get("tags") or ())),
                "source": source,
            }
            if authoritative_local_sid is not None:
                entry_out["staff_id"] = authoritative_local_sid
            elif raw.get("staff_id") is not None:
                entry_out["staff_id"] = str(raw["staff_id"])
        if is_ext:
            entry_out["is_external_support"] = True
            if home_ward_id_raw is not None:
                entry_out["home_ward_id"] = str(home_ward_id_raw)
        resolved.append(entry_out)

    if errors:
        raise ApiError(
            422,
            "ASSIGNMENT_INVALID",
            "班表安排内容不合法",
            errors=errors[:20],
        )
    resolved.sort(key=_assignment_sort_key)
    return resolved


def _ext_support_staff_matches(item: Mapping[str, Any], staff_code: str, staff_id: str) -> bool:
    it_sid = str(item.get("staff_id") or "")
    if staff_id and it_sid:
        return it_sid == staff_id and str(item.get("staff") or "") == staff_code
    return str(item.get("staff") or "") == staff_code


def has_mutated_cross_ward_assignments(
    ward_id: uuid.UUID,
    parent_assignments: Sequence[Mapping[str, Any]] | None,
    incoming_assignments: Sequence[Mapping[str, Any]],
) -> bool:
    """Return True if ``incoming_assignments`` modifies or removes any cross-ward float-out
    or incoming external-support assignment from ``parent_assignments``."""
    if not parent_assignments:
        return False
    ward_id_str = str(ward_id)
    incoming_local_by_key: dict[tuple[str, str, str], list[Mapping[str, Any]]] = {}
    incoming_ext_by_key: dict[tuple[str, str, str], list[Mapping[str, Any]]] = {}
    for item in incoming_assignments:
        d_iso = str(item["date"])
        slot = str(item.get("slot") or "primary")
        if item.get("is_external_support"):
            ek = (d_iso, slot, str(item.get("home_ward_id") or ""))
            incoming_ext_by_key.setdefault(ek, []).append(item)
        else:
            lk = (str(item["staff"]), d_iso, slot)
            incoming_local_by_key.setdefault(lk, []).append(item)

    for pitem in parent_assignments:
        p_staff = str(pitem["staff"])
        p_date = str(pitem["date"])
        p_slot = str(pitem.get("slot") or "primary")
        p_code = str(pitem["shift_code"])
        if pitem.get("is_external_support"):
            p_home = str(pitem.get("home_ward_id") or "")
            p_sid = str(pitem.get("staff_id") or "")
            inc_exts = [
                it
                for it in incoming_ext_by_key.get((p_date, p_slot, p_home), ())
                if _ext_support_staff_matches(it, p_staff, p_sid)
            ]
            if not any(str(it.get("shift_code") or "") == p_code for it in inc_exts):
                return True
            continue
        scope = pitem.get("service_scope")
        if not isinstance(scope, Mapping) or str(scope.get("level") or "") != "ward":
            continue
        target_wid_str = str(scope.get("id") or "")
        if not target_wid_str or target_wid_str == ward_id_str:
            continue
        inc_items = incoming_local_by_key.get((p_staff, p_date, p_slot), ())
        untouched = any(
            str(it.get("shift_code") or "") == p_code
            and isinstance(it.get("service_scope"), Mapping)
            and str(it["service_scope"].get("level") or "") == "ward"
            and str(it["service_scope"].get("id") or "") == target_wid_str
            for it in inc_items
        )
        if not untouched:
            return True
    return False


def check_float_out_edit_consistency(
    conn: Conn,
    *,
    ward_id: uuid.UUID,
    principal: Principal,
    parent_assignments: Sequence[Mapping[str, Any]] | None,
    incoming_assignments: Sequence[Mapping[str, Any]],
    staff_id_by_code: Mapping[str, uuid.UUID | str] | None = None,
) -> None:
    """Enforce bidirectional cross-ward consistency when a single-ward save or change request
    edits or revokes an existing cross-ward float-out OR incoming external-support assignment
    (R7-A Item 3 & R8-A P1-1).

    Direction A (Home Ward -> Host Ward float-out):
    - If caller lacks write permission on ``target_ward_id`` -> 403 FORBIDDEN_SERVICE_SCOPE.
    - Even with write permission, if ``target_ward_id`` still holds a matching external support
      row contradicting this single-ward change -> 409 CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED.

    Direction B (Host Ward -> Home Ward incoming external support):
    - If caller lacks write permission on ``home_ward_id`` -> 403 FORBIDDEN_SERVICE_SCOPE.
    - Even with write permission, if ``home_ward_id`` still holds a matching float-out row
      targeting this ward -> 409 CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED.
    """
    if not parent_assignments:
        return
    ward_id_str = str(ward_id)
    parent_float_outs: list[tuple[str, str, str, str, str, str]] = []
    parent_ext_supports: list[tuple[str, str, str, str, str, str]] = []
    for pitem in parent_assignments:
        p_staff = str(pitem["staff"])
        p_date = str(pitem["date"])
        p_slot = str(pitem.get("slot") or "primary")
        p_code = str(pitem["shift_code"])
        if pitem.get("is_external_support"):
            p_home_wid_str = str(pitem.get("home_ward_id") or "")
            p_sid = str(pitem.get("staff_id") or "")
            parent_ext_supports.append((p_staff, p_date, p_slot, p_code, p_home_wid_str, p_sid))
            continue
        scope = pitem.get("service_scope")
        if not isinstance(scope, Mapping):
            continue
        if str(scope.get("level") or "") != "ward":
            continue
        target_wid_str = str(scope.get("id") or "")
        if not target_wid_str or target_wid_str == ward_id_str:
            continue
        p_sid = str(pitem.get("staff_id") or "")
        if not p_sid and staff_id_by_code and p_staff in staff_id_by_code:
            p_sid = str(staff_id_by_code[p_staff])
        parent_float_outs.append((p_staff, p_date, p_slot, p_code, target_wid_str, p_sid))

    if not parent_float_outs and not parent_ext_supports:
        return

    incoming_by_key: dict[tuple[str, str, str], list[Mapping[str, Any]]] = {}
    incoming_ext_by_key: dict[tuple[str, str, str], list[Mapping[str, Any]]] = {}
    for item in incoming_assignments:
        d_iso = str(item["date"])
        slot = str(item.get("slot") or "primary")
        if item.get("is_external_support"):
            ek = (d_iso, slot, str(item.get("home_ward_id") or ""))
            incoming_ext_by_key.setdefault(ek, []).append(item)
            continue
        k = (str(item["staff"]), d_iso, slot)
        incoming_by_key.setdefault(k, []).append(item)

    ward_assignments_cache: dict[tuple[uuid.UUID, date], list[Mapping[str, Any]]] = {}

    def _load_ward_assignments(other_uuid: uuid.UUID, on_date: date) -> list[Mapping[str, Any]]:
        ckey = (other_uuid, on_date)
        cached = ward_assignments_cache.get(ckey)
        if cached is not None:
            return cached
        found: list[Mapping[str, Any]] = []
        periods = conn.execute(
            """
            SELECT id, roster_version, published_version
              FROM schedule_period
             WHERE ward_id = %s
               AND start_date <= %s
               AND end_date >= %s
            """,
            (other_uuid, on_date, on_date),
        ).fetchall()
        for prow in periods:
            versions: list[int] = []
            if prow["published_version"] is not None:
                versions.append(int(prow["published_version"]))
            if prow["roster_version"] and int(prow["roster_version"]) not in versions:
                versions.append(int(prow["roster_version"]))
            if not versions:
                continue
            rv_rows = conn.execute(
                "SELECT assignments FROM roster_version WHERE period_id = %s AND version = ANY(%s)",
                (prow["id"], versions),
            ).fetchall()
            for rv in rv_rows:
                for a in rv.get("assignments") or ():
                    if isinstance(a, Mapping):
                        found.append(a)
        ward_assignments_cache[ckey] = found
        return found

    # Direction A: Home Ward A -> Host Ward B float-out
    for p_staff, p_date, p_slot, p_code, target_wid_str, p_sid in parent_float_outs:
        inc_items = incoming_by_key.get((p_staff, p_date, p_slot), ())
        untouched = any(
            str(it.get("shift_code") or "") == p_code
            and isinstance(it.get("service_scope"), Mapping)
            and str(it["service_scope"].get("level") or "") == "ward"
            and str(it["service_scope"].get("id") or "") == target_wid_str
            for it in inc_items
        )
        if untouched:
            continue

        try:
            target_uuid = uuid.UUID(target_wid_str)
        except ValueError:
            raise ApiError(
                403,
                "FORBIDDEN_SERVICE_SCOPE",
                "没有权限修改或撤销发往其他病区的跨区支援班次",
                "受援病区标识不合法或无写权",
            ) from None

        if not principal.can_write_ward(target_uuid):
            raise ApiError(
                403,
                "FORBIDDEN_SERVICE_SCOPE",
                "没有权限修改或撤销发往其他病区的跨区支援班次",
                "当前账号未获受援病区的排班写权",
            )

        same_target_codes = {
            str(it.get("shift_code") or "")
            for it in inc_items
            if isinstance(it.get("service_scope"), Mapping)
            and str(it["service_scope"].get("level") or "") == "ward"
            and str(it["service_scope"].get("id") or "") == target_wid_str
        }
        on_date = date.fromisoformat(p_date)
        for t_item in _load_ward_assignments(target_uuid, on_date):
            if not t_item.get("is_external_support"):
                continue
            if str(t_item.get("date") or "") != p_date:
                continue
            if str(t_item.get("slot") or "primary") != p_slot:
                continue
            t_sid = str(t_item.get("staff_id") or "")
            t_home = str(t_item.get("home_ward_id") or "")
            t_staff = str(t_item.get("staff") or "")
            if p_sid and t_sid:
                staff_matches = t_sid == p_sid
            else:
                staff_matches = t_home == ward_id_str and t_staff == p_staff
            if not staff_matches:
                continue
            t_shift = str(t_item.get("shift_code") or "")
            if not same_target_codes or t_shift not in same_target_codes:
                raise ApiError(
                    409,
                    "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED",
                    "受援病区已存在对应的跨区支援记录，单侧修改或撤销会导致两区班表矛盾，请通过大科联合排班或同步调整受援病区",
                )

    # Direction B: Host Ward B -> Home Ward A incoming external support
    for p_staff, p_date, p_slot, p_code, p_home_wid_str, p_sid in parent_ext_supports:
        inc_exts = [
            it
            for it in incoming_ext_by_key.get((p_date, p_slot, p_home_wid_str), ())
            if _ext_support_staff_matches(it, p_staff, p_sid)
        ]
        untouched = any(str(it.get("shift_code") or "") == p_code for it in inc_exts)
        if untouched:
            continue

        try:
            home_uuid = uuid.UUID(p_home_wid_str)
        except ValueError:
            raise ApiError(
                403,
                "FORBIDDEN_SERVICE_SCOPE",
                "跨区入援班次涉及归属病区，当前账号无权单侧修改或删除",
                "归属病区标识不合法或无写权",
            ) from None

        if not principal.can_write_ward(home_uuid):
            raise ApiError(
                403,
                "FORBIDDEN_SERVICE_SCOPE",
                "跨区入援班次涉及归属病区，当前账号无权单侧修改或删除",
                "当前账号未获归属病区的排班写权",
            )

        same_home_codes = {str(it.get("shift_code") or "") for it in inc_exts}
        on_date = date.fromisoformat(p_date)
        for h_item in _load_ward_assignments(home_uuid, on_date):
            if h_item.get("is_external_support"):
                continue
            if str(h_item.get("date") or "") != p_date:
                continue
            if str(h_item.get("slot") or "primary") != p_slot:
                continue
            h_scope = h_item.get("service_scope")
            if (
                not isinstance(h_scope, Mapping)
                or str(h_scope.get("level") or "") != "ward"
                or str(h_scope.get("id") or "") != ward_id_str
            ):
                continue
            h_sid = str(h_item.get("staff_id") or "")
            h_staff = str(h_item.get("staff") or "")
            staff_matches = h_sid == p_sid if p_sid and h_sid else h_staff == p_staff
            if not staff_matches:
                continue
            h_shift = str(h_item.get("shift_code") or "")
            if not same_home_codes or h_shift not in same_home_codes:
                raise ApiError(
                    409,
                    "CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED",
                    "归属病区仍存在对应的跨区外派记录，单侧保存无法同步两侧班表，请通过大科联合排班或同步调整两区",
                )


check_cross_ward_edit_consistency = check_float_out_edit_consistency


def _check_version_legacy_cells_compatible(
    row: Mapping[str, Any],
    *,
    ward_id: uuid.UUID | None,
    incoming_cells: Mapping[str, list[str]],
    dates: list[date],
    shift_by_code: Mapping[str, Mapping[str, Any]],
    is_published: bool,
) -> None:
    prefix = "已发布班表" if is_published else "当前班表"
    if row.get("has_multi_assignments"):
        raise ApiError(
            409,
            "LEGACY_CELLS_WRITE_LOSSY",
            f"{prefix}包含同日多班或听班安排，旧格式写回会导致安排丢失",
            "请升级客户端并以 assignments 格式提交变更",
        )
    stored = row.get("assignments")
    if stored is None:
        return
    if has_non_primary_or_multi(stored):
        raise ApiError(
            409,
            "LEGACY_CELLS_WRITE_LOSSY",
            f"{prefix}包含同日多班或听班安排，旧格式写回会导致安排丢失",
            "请升级客户端并以 assignments 格式提交变更",
        )
    eff_ward_id = (
        str(ward_id)
        if ward_id is not None
        else (str(row["ward_id"]) if row.get("ward_id") is not None else None)
    )
    date_index = {d.isoformat(): i for i, d in enumerate(dates)}
    for item in stored:
        if bool(item.get("is_external_support")):
            raise ApiError(
                409,
                "LEGACY_CELLS_WRITE_LOSSY",
                f"{prefix}包含跨病区支援安排，旧格式写回会导致支援元数据丢失",
                "请升级客户端并以 assignments 格式提交变更",
            )
        scope = item.get("service_scope")
        if isinstance(scope, Mapping):
            s_level = str(scope.get("level") or "ward")
            s_id = str(scope.get("id") or "")
            if s_level != "ward" or (eff_ward_id is not None and s_id and s_id != eff_ward_id):
                raise ApiError(
                    409,
                    "LEGACY_CELLS_WRITE_LOSSY",
                    f"{prefix}包含跨病区外派服务范围，旧格式写回会导致服务病区信息丢失",
                    "请升级客户端并以 assignments 格式提交变更",
                )
        if item.get("slot") != "primary":
            continue
        staff = str(item["staff"])
        idx = date_index.get(str(item["date"]))
        if idx is None:
            continue
        cell_row = incoming_cells.get(staff)
        if cell_row is None or idx >= len(cell_row) or cell_row[idx] != item["shift_code"]:
            continue
        # Untouched cell carrying night_status='unknown' cannot be losslessly rebuilt from cells.
        if item.get("night_status") == "unknown":
            raise ApiError(
                409,
                "LEGACY_CELLS_WRITE_LOSSY",
                f"{prefix}包含待核实夜班性质的历史班次，旧格式写回会丢失历史判定标记",
                "请以 assignments 格式提交以保留历史班次的夜班状态标记",
            )
        if not is_published:
            continue
        # Untouched published cell: verify bare code still matches frozen template attributes.
        current = shift_by_code.get(str(item["shift_code"]))
        if current is None:
            raise ApiError(
                409,
                "LEGACY_CELLS_WRITE_LOSSY",
                "已发布班次对应的班种模板已不存在，旧格式无法无损写回",
                "请以 assignments 格式提交以保留已发布班次的历史属性",
            )
        frozen_ver = item.get("shift_version")
        cur_ver = current.get("version")
        frozen_segs = _normalize_segments(item.get("segments"))
        cur_segs = _normalize_segments(effective_shift_segments(current, dates[idx]))
        frozen_paid = int(item.get("paid_minutes", 0))
        cur_paid = int(current.get("paid_minutes", 0))
        frozen_night = item.get("is_night")
        cur_night = bool(current.get("is_night") or "night" in (current.get("tags") or ()))
        if (
            (frozen_ver is not None and frozen_ver != cur_ver)
            or frozen_segs != cur_segs
            or frozen_paid != cur_paid
            or (isinstance(frozen_night, bool) and frozen_night != cur_night)
            or (not isinstance(frozen_night, bool) and bool(frozen_segs))
        ):
            raise ApiError(
                409,
                "LEGACY_CELLS_WRITE_LOSSY",
                "已发布班次的同码班种模板已更新，旧格式写回会丢失历史版本时段或计薪属性",
                "请以 assignments 格式提交以保留已发布班次的历史版本",
            )


def check_legacy_cells_write_lossless(
    *,
    parent: Mapping[str, Any] | None,
    published: Mapping[str, Any] | None,
    incoming_cells: Mapping[str, list[str]],
    dates: list[date],
    shift_by_code: Mapping[str, Mapping[str, Any]],
    period_start: date | None = None,
    ward_id: uuid.UUID | None = None,
) -> None:
    """Reject a legacy ``cells``-only write if it cannot losslessly represent the base version."""
    _ = period_start
    if parent is not None:
        _check_version_legacy_cells_compatible(
            parent,
            ward_id=ward_id,
            incoming_cells=incoming_cells,
            dates=dates,
            shift_by_code=shift_by_code,
            is_published=False,
        )
    if published is not None:
        _check_version_legacy_cells_compatible(
            published,
            ward_id=ward_id,
            incoming_cells=incoming_cells,
            dates=dates,
            shift_by_code=shift_by_code,
            is_published=True,
        )


def load_head_cells(conn: Conn, period_id: uuid.UUID, version: int) -> Cells:
    row = conn.execute(
        "SELECT cells FROM roster_version WHERE period_id = %s AND version = %s",
        (period_id, version),
    ).fetchone()
    return row["cells"] if row else {}


def load_version(conn: Conn, period_id: uuid.UUID, version: int) -> dict[str, Any]:
    row = conn.execute(
        f"SELECT {VERSION_COLUMNS} FROM roster_version WHERE period_id = %s AND version = %s",
        (period_id, version),
    ).fetchone()
    if row is None:
        raise ApiError(404, "ROSTER_VERSION_NOT_FOUND", "没有这个班表版本")
    return row


def insert_version(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    period_id: uuid.UUID,
    source: str,
    cells: Cells,
    input_row: Mapping[str, Any],
    hard_violations: int,
    job_id: uuid.UUID | None = None,
    joint_job_id: uuid.UUID | None = None,
    parent_version: int | None = None,
    cell_sources: Mapping[str, Any] | None = None,
    locks: list[Any] | None = None,
    created_by: uuid.UUID | None = None,
    note: str | None = None,
    change_authorization: Mapping[str, Any] | None = None,
    assignments: Sequence[Mapping[str, Any]] | None = None,
    has_multi_assignments: bool = False,
    depends_on_period_id: uuid.UUID | None = None,
    depends_on_version: int | None = None,
    depends_on_published_version: int | None = None,
    depends_on_fingerprint: str | None = None,
) -> int:
    """Append the next version of the period (the period row must be locked)."""
    row = conn.execute(
        "SELECT coalesce(max(version), 0) + 1 AS next FROM roster_version WHERE period_id = %s",
        (period_id,),
    ).fetchone()
    assert row is not None
    version = row["next"]
    conn.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, parent_version, cells,
             cell_sources, locks, input_id, job_id, joint_job_id, rule_set_version, config_version,
             requests_version, hard_violations, publishable, note, created_by,
             change_authorization, assignments, has_multi_assignments,
             depends_on_period_id, depends_on_version, depends_on_published_version,
             depends_on_fingerprint)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            uuid7(),
            tenant_id,
            ward_id,
            period_id,
            version,
            source,
            parent_version,
            Jsonb(cells),
            Jsonb(dict(cell_sources or {})),
            Jsonb(list(locks or [])),
            input_row["id"],
            job_id,
            joint_job_id,
            input_row["rule_set_version"],
            input_row["config_version"],
            input_row["requests_version"],
            hard_violations,
            hard_violations == 0,
            note,
            created_by,
            Jsonb(dict(change_authorization)) if change_authorization is not None else None,
            Jsonb(list(assignments)) if assignments is not None else None,
            bool(has_multi_assignments),
            depends_on_period_id,
            depends_on_version,
            depends_on_published_version,
            depends_on_fingerprint,
        ),
    )
    return version


def move_head(conn: Conn, period_id: uuid.UUID, expected: int, version: int) -> bool:
    """CAS on the period's current roster pointer."""
    moved = conn.execute(
        "UPDATE schedule_period SET roster_version = %s WHERE id = %s AND roster_version = %s "
        "RETURNING id",
        (version, period_id, expected),
    ).fetchone()
    return moved is not None


def is_stale(version: Mapping[str, Any], ward: Mapping[str, Any], period: Mapping[str, Any]):
    """The rules, configuration or requests changed after this version was made."""
    return (
        version["rule_set_version"] != ward["rule_set_version"]
        or version["config_version"] != ward["config_version"]
        or version["requests_version"] != period["requests_version"]
    )
