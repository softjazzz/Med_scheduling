"""Batch cell editing and cross-week roster copy with 3 conflict strategies (S34 T1 / AC-01)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from nsched_api.auth import Principal
from nsched_api.domain.config import effective_shift_segments
from nsched_api.domain.org import WardTopology
from nsched_api.domain.rosters import (
    Assignment,
    Cells,
    has_non_primary_or_multi,
    project_primary_cells,
    version_assignments,
)
from nsched_api.ids import uuid7

ConflictStrategy = Literal["override", "skip_filled", "empty_only"]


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


def _make_primary_assignment(
    *,
    staff: str,
    day_iso: str,
    shift_code: str,
    ward_id: uuid.UUID,
    shift: Mapping[str, Any] | None,
    effective_date: date,
    source: str = "manual",
) -> Assignment:
    return {
        "assignment_id": str(uuid7()),
        "staff": staff,
        "date": day_iso,
        "slot": "primary",
        "shift_code": shift_code,
        "shift_version": shift.get("version") if shift else None,
        "service_scope": {"level": "ward", "id": str(ward_id)},
        "segments": (
            _normalize_segments(effective_shift_segments(shift, effective_date)) if shift else []
        ),
        "paid_minutes": int(shift.get("paid_minutes", 0)) if shift else 0,
        "source": source,
    }


def _locked_keys(locks: Sequence[Mapping[str, Any]] | None) -> set[tuple[str, str]]:
    return {(str(item["staff"]), str(item["date"])) for item in (locks or ())}


def _can_apply_primary(
    *,
    strategy: ConflictStrategy,
    action: Literal["fill", "clear"],
    current_code: str,
    has_non_primary: bool,
    shift_by_code: Mapping[str, Mapping[str, Any]],
) -> bool:
    if strategy == "override":
        return True
    if strategy == "skip_filled":
        if has_non_primary:
            return False
        return not (
            current_code and str(shift_by_code.get(current_code, {}).get("state") or "") == "work"
        )
    # strategy == "empty_only"
    if action == "clear":
        return False
    return current_code == "" and not has_non_primary


def _is_external_or_float_out(item: Mapping[str, Any], ward_id: uuid.UUID) -> bool:
    if item.get("is_external_support"):
        return True
    if item.get("slot") == "primary":
        scope = item.get("service_scope")
        if (
            isinstance(scope, Mapping)
            and scope.get("level") == "ward"
            and str(scope.get("id") or "") != str(ward_id)
        ):
            return True
    return False


@dataclass(frozen=True)
class BatchEditResult:
    cells: Cells
    assignments: list[Assignment]
    has_multi_assignments: bool
    applied_count: int
    skipped_locked: list[dict[str, str]]
    skipped_filled_count: int
    unchanged_count: int


def compute_batch_edit(
    *,
    parent: Mapping[str, Any] | None,
    ward_id: uuid.UUID,
    dates: list[date],
    staff_codes: set[str],
    shift_by_code: Mapping[str, Mapping[str, Any]],
    action: Literal["fill", "clear"],
    shift_code: str | None,
    strategy: ConflictStrategy,
    targets: Sequence[tuple[str, date]],
) -> BatchEditResult:
    """Compute lossless primary-slot batch edit while preserving locks and non-primary slots."""
    date_index = {d.isoformat(): i for i, d in enumerate(dates)}
    parent_assignments: list[Assignment] = (
        version_assignments(parent, dates, ward_id, shift_by_code) if parent is not None else []
    )
    all_staff = sorted(
        staff_codes
        | (set(parent["cells"].keys()) if parent is not None else set())
        | {str(a["staff"]) for a in parent_assignments if not a.get("is_external_support")}
    )

    if parent is not None:
        cells: Cells = {s: list(parent["cells"].get(s, [""] * len(dates))) for s in all_staff}
    else:
        cells = {s: [""] * len(dates) for s in all_staff}

    locked_set = _locked_keys(parent["locks"] if parent is not None else None)
    non_primary_keys = {
        (str(a["staff"]), str(a["date"])) for a in parent_assignments if a.get("slot") != "primary"
    }

    # Index existing local primary assignments so untouched cells preserve assignment_id & metadata
    existing_local_primary: dict[tuple[str, str], Assignment] = {}
    preserved_other: list[Assignment] = []
    for item in parent_assignments:
        if item.get("slot") != "primary" or item.get("is_external_support"):
            preserved_other.append(dict(item))
        else:
            existing_local_primary[(str(item["staff"]), str(item["date"]))] = dict(item)

    seen_targets: set[tuple[str, str]] = set()
    skipped_locked: list[dict[str, str]] = []
    skipped_filled_count = 0
    unchanged_count = 0
    applied_count = 0
    changed_keys: set[tuple[str, str]] = set()

    desired_code = shift_code if action == "fill" and shift_code is not None else ""

    for staff, day in targets:
        day_iso = day.isoformat()
        key = (staff, day_iso)
        if key in seen_targets:
            continue
        seen_targets.add(key)

        if key in locked_set:
            skipped_locked.append({"staff": staff, "date": day_iso})
            continue

        idx = date_index[day_iso]
        cur = cells[staff][idx]
        has_np = key in non_primary_keys

        if not _can_apply_primary(
            strategy=strategy,
            action=action,
            current_code=cur,
            has_non_primary=has_np,
            shift_by_code=shift_by_code,
        ):
            skipped_filled_count += 1
            continue

        if cur == desired_code:
            unchanged_count += 1
            continue

        cells[staff][idx] = desired_code
        changed_keys.add(key)
        applied_count += 1

    # Reconstruct canonical assignments:
    # - Keep all preserved_other (non-primary oncall + external support) losslessly
    # - Keep unchanged local primary assignments as-is (preserving float-out & assignment_id)
    # - Replace changed local primary cells with fresh primary assignment (or omit if cleared)
    effective_date = dates[0]
    new_assignments: list[Assignment] = list(preserved_other)
    for staff in all_staff:
        row = cells[staff]
        for idx, code in enumerate(row):
            day_iso = dates[idx].isoformat()
            key = (staff, day_iso)
            if key not in changed_keys:
                prev_item = existing_local_primary.get(key)
                if prev_item is not None:
                    new_assignments.append(prev_item)
                elif code:
                    new_assignments.append(
                        _make_primary_assignment(
                            staff=staff,
                            day_iso=day_iso,
                            shift_code=code,
                            ward_id=ward_id,
                            shift=shift_by_code.get(code),
                            effective_date=effective_date,
                        )
                    )
            else:
                if code:
                    new_assignments.append(
                        _make_primary_assignment(
                            staff=staff,
                            day_iso=day_iso,
                            shift_code=code,
                            ward_id=ward_id,
                            shift=shift_by_code.get(code),
                            effective_date=effective_date,
                        )
                    )

    new_assignments.sort(
        key=lambda a: (
            str(a["staff"]),
            str(a["date"]),
            0
            if a["slot"] == "primary"
            else (1 if a["slot"] == "standby" else (2 if a["slot"] == "oncall_tier2" else 3)),
            str(a["shift_code"]),
            str(a.get("assignment_id") or ""),
        )
    )
    projected = project_primary_cells(new_assignments, dates, all_staff)
    return BatchEditResult(
        cells=projected,
        assignments=new_assignments,
        has_multi_assignments=has_non_primary_or_multi(new_assignments),
        applied_count=applied_count,
        skipped_locked=skipped_locked,
        skipped_filled_count=skipped_filled_count,
        unchanged_count=unchanged_count,
    )


@dataclass(frozen=True)
class CopyWeekResult:
    cells: Cells
    assignments: list[Assignment]
    has_multi_assignments: bool
    applied_count: int
    skipped_locked: list[dict[str, str]]
    skipped_filled_count: int
    skipped_unmatched_staff_count: int
    skipped_unknown_shift_count: int
    skipped_forbidden_scope_count: int
    unchanged_count: int


def compute_copy_from_week(
    *,
    source_row: Mapping[str, Any],
    source_ward_id: uuid.UUID,
    source_dates: list[date],
    target_parent: Mapping[str, Any] | None,
    target_ward_id: uuid.UUID,
    target_dates: list[date],
    target_staff_codes: set[str],
    target_shift_by_code: Mapping[str, Mapping[str, Any]],
    strategy: ConflictStrategy,
    include_oncall: bool,
    principal: Principal,
    target_topology: WardTopology,
    writable_ward_depts: Mapping[uuid.UUID, uuid.UUID | None],
) -> CopyWeekResult:
    """Copy a same-length week roster with conflict strategy, support exclusion, and rebind."""
    src_date_to_idx = {d.isoformat(): i for i, d in enumerate(source_dates)}
    dst_date_to_idx = {d.isoformat(): i for i, d in enumerate(target_dates)}

    src_assignments = version_assignments(source_row, source_dates, source_ward_id)
    dst_parent_assignments: list[Assignment] = (
        version_assignments(target_parent, target_dates, target_ward_id, target_shift_by_code)
        if target_parent is not None
        else []
    )

    all_staff = sorted(
        target_staff_codes
        | (set(target_parent["cells"].keys()) if target_parent is not None else set())
        | {str(a["staff"]) for a in dst_parent_assignments if not a.get("is_external_support")}
    )

    if target_parent is not None:
        cells: Cells = {
            s: list(target_parent["cells"].get(s, [""] * len(target_dates))) for s in all_staff
        }
    else:
        cells = {s: [""] * len(target_dates) for s in all_staff}

    locked_set = _locked_keys(target_parent["locks"] if target_parent is not None else None)
    dst_non_primary_keys = {
        (str(a["staff"]), str(a["date"]))
        for a in dst_parent_assignments
        if a.get("slot") != "primary"
    }

    existing_local_primary: dict[tuple[str, str], Assignment] = {}
    preserved_non_primary: list[Assignment] = []
    preserved_external: list[Assignment] = []
    for item in dst_parent_assignments:
        if item.get("is_external_support"):
            preserved_external.append(dict(item))
        elif item.get("slot") != "primary":
            preserved_non_primary.append(dict(item))
        else:
            existing_local_primary[(str(item["staff"]), str(item["date"]))] = dict(item)

    # Split source assignments into filtered primary & oncall (excluding external/float-out)
    src_primary: list[tuple[str, int, str]] = []
    src_oncall: list[tuple[str, int, Mapping[str, Any]]] = []
    for item in src_assignments:
        if _is_external_or_float_out(item, source_ward_id):
            continue
        day_idx = src_date_to_idx.get(str(item["date"]))
        if day_idx is None or day_idx >= len(target_dates):
            continue
        slot = str(item.get("slot") or "primary")
        if slot == "primary":
            src_primary.append((str(item["staff"]), day_idx, str(item["shift_code"])))
        elif include_oncall:
            src_oncall.append((str(item["staff"]), day_idx, item))

    skipped_locked: list[dict[str, str]] = []
    skipped_locked_seen: set[tuple[str, str]] = set()
    skipped_filled_count = 0
    skipped_unmatched_staff_count = 0
    skipped_unknown_shift_count = 0
    skipped_forbidden_scope_count = 0
    unchanged_count = 0
    applied_count = 0

    changed_primary_keys: set[tuple[str, str]] = set()
    effective_date = target_dates[0]

    # 1) Apply primary assignments
    for staff, day_idx, code in src_primary:
        dst_day_iso = target_dates[day_idx].isoformat()
        key = (staff, dst_day_iso)
        if staff not in target_staff_codes:
            skipped_unmatched_staff_count += 1
            continue
        if code not in target_shift_by_code:
            skipped_unknown_shift_count += 1
            continue
        if key in locked_set:
            if key not in skipped_locked_seen:
                skipped_locked_seen.add(key)
                skipped_locked.append({"staff": staff, "date": dst_day_iso})
            continue
        cur = cells[staff][day_idx]
        has_np = key in dst_non_primary_keys
        if not _can_apply_primary(
            strategy=strategy,
            action="fill",
            current_code=cur,
            has_non_primary=has_np,
            shift_by_code=target_shift_by_code,
        ):
            skipped_filled_count += 1
            continue
        if cur == code:
            unchanged_count += 1
            continue
        cells[staff][day_idx] = code
        changed_primary_keys.add(key)
        applied_count += 1

    # 2) Apply non-primary oncall assignments when include_oncall=True
    existing_oncall_index: set[tuple[str, str, str, str]] = {
        (str(a["staff"]), str(a["date"]), str(a["slot"]), str(a["shift_code"]))
        for a in preserved_non_primary
    }
    added_oncall: list[Assignment] = []

    for staff, day_idx, item in src_oncall:
        dst_day_iso = target_dates[day_idx].isoformat()
        key = (staff, dst_day_iso)
        slot = str(item["slot"])
        code = str(item["shift_code"])

        if staff not in target_staff_codes:
            skipped_unmatched_staff_count += 1
            continue
        if code not in target_shift_by_code:
            skipped_unknown_shift_count += 1
            continue
        if key in locked_set:
            if key not in skipped_locked_seen:
                skipped_locked_seen.add(key)
                skipped_locked.append({"staff": staff, "date": dst_day_iso})
            continue

        # Rebind / verify service_scope
        if slot == "standby":
            rebound_scope = {"level": "ward", "id": str(target_ward_id)}
        else:
            raw_scope = item.get("service_scope")
            if isinstance(raw_scope, Mapping) and raw_scope.get("level") and raw_scope.get("id"):
                level = str(raw_scope["level"])
                raw_id = str(raw_scope["id"])
                if level == "ward" and raw_id == str(source_ward_id):
                    scope_uuid = target_ward_id
                else:
                    try:
                        scope_uuid = uuid.UUID(raw_id)
                    except ValueError:
                        skipped_forbidden_scope_count += 1
                        continue
            else:
                level = "ward"
                scope_uuid = target_ward_id

            allowed = principal.can_use_service_scope(
                target_ward_id,
                level,
                scope_uuid,
                ward_department_id=target_topology.department_id,
                ward_campus_ids=target_topology.campus_ids,
                scope_ward_department_id=(
                    writable_ward_depts.get(scope_uuid) if level == "ward" else None
                ),
            )
            if not allowed:
                skipped_forbidden_scope_count += 1
                continue
            rebound_scope = {"level": level, "id": str(scope_uuid)}

        # Strategy check for oncall
        cur_primary = cells[staff][dst_date_to_idx[dst_day_iso]]
        has_np = key in dst_non_primary_keys
        if strategy == "empty_only" and (cur_primary != "" or has_np):
            if key not in changed_primary_keys:
                skipped_filled_count += 1
                continue
        elif strategy == "skip_filled" and has_np:
            skipped_filled_count += 1
            continue

        oc_key = (staff, dst_day_iso, slot, code)
        if oc_key in existing_oncall_index:
            unchanged_count += 1
            continue

        shift = target_shift_by_code.get(code)
        added_oncall.append(
            {
                "assignment_id": str(uuid7()),
                "staff": staff,
                "date": dst_day_iso,
                "slot": slot,
                "shift_code": code,
                "shift_version": shift.get("version") if shift else None,
                "service_scope": rebound_scope,
                "segments": (
                    _normalize_segments(effective_shift_segments(shift, effective_date))
                    if shift
                    else []
                ),
                "paid_minutes": int(shift.get("paid_minutes", 0)) if shift else 0,
                "source": "manual",
            }
        )
        existing_oncall_index.add(oc_key)
        applied_count += 1

    # Reconstruct canonical assignments
    new_assignments: list[Assignment] = [
        *preserved_external,
        *preserved_non_primary,
        *added_oncall,
    ]
    for staff in all_staff:
        row = cells[staff]
        for idx, code in enumerate(row):
            day_iso = target_dates[idx].isoformat()
            key = (staff, day_iso)
            if key not in changed_primary_keys:
                prev_item = existing_local_primary.get(key)
                if prev_item is not None:
                    new_assignments.append(prev_item)
                elif code:
                    new_assignments.append(
                        _make_primary_assignment(
                            staff=staff,
                            day_iso=day_iso,
                            shift_code=code,
                            ward_id=target_ward_id,
                            shift=target_shift_by_code.get(code),
                            effective_date=effective_date,
                        )
                    )
            else:
                if code:
                    new_assignments.append(
                        _make_primary_assignment(
                            staff=staff,
                            day_iso=day_iso,
                            shift_code=code,
                            ward_id=target_ward_id,
                            shift=target_shift_by_code.get(code),
                            effective_date=effective_date,
                        )
                    )

    new_assignments.sort(
        key=lambda a: (
            str(a["staff"]),
            str(a["date"]),
            0
            if a["slot"] == "primary"
            else (1 if a["slot"] == "standby" else (2 if a["slot"] == "oncall_tier2" else 3)),
            str(a["shift_code"]),
            str(a.get("assignment_id") or ""),
        )
    )
    projected = project_primary_cells(new_assignments, target_dates, all_staff)
    return CopyWeekResult(
        cells=projected,
        assignments=new_assignments,
        has_multi_assignments=has_non_primary_or_multi(new_assignments),
        applied_count=applied_count,
        skipped_locked=skipped_locked,
        skipped_filled_count=skipped_filled_count,
        skipped_unmatched_staff_count=skipped_unmatched_staff_count,
        skipped_unknown_shift_count=skipped_unknown_shift_count,
        skipped_forbidden_scope_count=skipped_forbidden_scope_count,
        unchanged_count=unchanged_count,
    )
