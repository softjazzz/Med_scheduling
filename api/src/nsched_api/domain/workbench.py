"""Workbench support: instant validation, manual versions, export (S08 AC-01 .. AC-05)."""

from __future__ import annotations

import io
import time
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any, cast

from nsched_engine.check import evaluate
from nsched_engine.check.checker import evaluate_schedule
from nsched_engine.index import ProblemIndex
from nsched_engine.problem.models import OncallAssignment, OncallSlot
from nsched_engine.problem.validate import ValidatedProblem, parse_problem
from nsched_engine.selectors import horizon_dates
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from nsched_api.domain.diagnosis import STRUCTURAL_REASONS
from nsched_api.domain.quality import staff_stats, violation_out

MAX_VIOLATIONS = 500
WEEKDAYS = "一二三四五六日"
ONCALL_ONLY_CODE = "__ONCALL_ONLY__"
_SENSITIVE_REASON_TERMS = ("孕", "哺", "怀孕", "哺乳", "妊娠", "产假", "pregnancy", "lactation")


def _sanitize_reason(text: str) -> str:
    lowered = text.lower()
    if any(term in lowered for term in _SENSITIVE_REASON_TERMS):
        return "受限区间不可安排该班次"
    return text


def _with_oncall_only_shift(problem: ValidatedProblem) -> ValidatedProblem:
    payload = problem.model.model_dump(mode="json")
    if not any(s.get("code") == ONCALL_ONLY_CODE for s in payload["shift_types"]):
        payload["shift_types"].append(
            {
                "code": ONCALL_ONLY_CODE,
                "display_name": "仅听班无主班",
                "state": "oncall_only",
                "counts_as_work_day": False,
                "counts_as_rest_day": False,
                "paid_minutes": 0,
            }
        )
    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    return parsed.problem


def _to_oncall_assignments(
    assignments: Sequence[Mapping[str, Any]] | None,
) -> list[OncallAssignment]:
    out: list[OncallAssignment] = []
    for item in assignments or ():
        if item.get("slot") == "primary":
            continue
        staff_id = str(item["staff"])
        raw_day = item["date"]
        day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
        slot = cast(OncallSlot, str(item["slot"]))
        shift_code = str(item["shift_code"])
        scope_raw = item.get("service_scope")
        service_scope = (
            str(scope_raw["id"]) if isinstance(scope_raw, Mapping) and scope_raw.get("id") else None
        )
        out.append(
            OncallAssignment(
                staff_id=staff_id,
                date=day,
                shift_code=shift_code,
                slot=slot,
                service_scope=service_scope,
            )
        )
    return out


def evaluate_cell_candidates(
    problem: ValidatedProblem,
    roster: Mapping[tuple[str, date], str],
    staff: str,
    target_date: date,
    assignments: Sequence[Mapping[str, Any]] | None = None,
    *,
    service_scope: str | None = None,
) -> dict[str, Any]:
    """Evaluate all candidate primary & oncall shifts for one (staff, date) cell (S31 AC-06)."""
    t0 = time.perf_counter()
    labels = rule_labels(problem)
    base_oncall = _to_oncall_assignments(assignments)
    has_oncall_shifts = any(
        s.slot in ("standby", "oncall_tier2", "oncall_tier3")
        for s in problem.shift_types
        if s.code != ONCALL_ONLY_CODE
    )
    eval_problem = (
        _with_oncall_only_shift(problem) if (base_oncall or has_oncall_shifts) else problem
    )

    base_eval_roster = dict(roster)
    for item in base_oncall:
        if not base_eval_roster.get((item.staff_id, item.date)):
            base_eval_roster[(item.staff_id, item.date)] = ONCALL_ONLY_CODE

    def _cell_hits(evaluation: Any) -> tuple[int, list[str]]:
        count = 0
        reasons: list[str] = []
        for v in evaluation.violations:
            if v.staff_id is not None and v.staff_id != staff:
                continue
            if v.dates:
                if target_date not in _span(v.dates) and target_date not in v.dates:
                    continue
            elif v.staff_id != staff:
                continue
            count += 1
            if len(reasons) < 3:
                raw_label = labels.get(v.rule_id) or v.rule_id
                reason = _sanitize_reason(str(raw_label))
                if reason not in reasons:
                    reasons.append(reason)
        return count, reasons

    options: list[dict[str, Any]] = []
    for shift in problem.shift_types:
        if shift.code == ONCALL_ONLY_CODE:
            continue
        if shift.slot == "primary":
            cand_roster = dict(base_eval_roster)
            cand_roster[(staff, target_date)] = shift.code
            if base_oncall:
                ev = evaluate_schedule(
                    eval_problem, cand_roster, oncall_assignments=tuple(base_oncall)
                )
            else:
                ev = evaluate(problem, cand_roster)
            hard_count, reasons = _cell_hits(ev)
            options.append(
                {
                    "shift_code": shift.code,
                    "display_name": shift.display_name,
                    "slot": "primary",
                    "compliant": hard_count == 0,
                    "hard_violations": hard_count,
                    "reasons": reasons,
                }
            )
        elif shift.slot in ("standby", "oncall_tier2", "oncall_tier3"):
            cand_roster = dict(base_eval_roster)
            if not cand_roster.get((staff, target_date)):
                cand_roster[(staff, target_date)] = ONCALL_ONLY_CODE
            cand_oncall = [
                o
                for o in base_oncall
                if not (o.staff_id == staff and o.date == target_date and o.slot == shift.slot)
            ]
            cand_oncall.append(
                OncallAssignment(
                    staff_id=staff,
                    date=target_date,
                    shift_code=shift.code,
                    slot=cast(OncallSlot, shift.slot),
                    service_scope=service_scope,
                )
            )
            ev = evaluate_schedule(eval_problem, cand_roster, oncall_assignments=tuple(cand_oncall))
            hard_count, reasons = _cell_hits(ev)
            options.append(
                {
                    "shift_code": shift.code,
                    "display_name": shift.display_name,
                    "slot": shift.slot,
                    "compliant": hard_count == 0,
                    "hard_violations": hard_count,
                    "reasons": reasons,
                }
            )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "staff": staff,
        "date": target_date.isoformat(),
        "elapsed_ms": elapsed_ms,
        "options": options,
    }


def rule_labels(problem: ValidatedProblem) -> dict[str, str]:
    labels = {r.id: r.business_label for r in problem.rules}
    return labels | STRUCTURAL_REASONS | {"T01": "每人每天要有一个班次"}


def _span(dates: tuple[date, ...]) -> list[date]:
    if not dates:
        return []
    first, last = dates[0], dates[-1]
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def validation(
    problem: ValidatedProblem,
    roster: Mapping[tuple[str, date], str],
    assignments: Sequence[Mapping[str, Any]] | None = None,
) -> dict:
    """Hard violations with per-cell and per-day marks; soft measures (S08 AC-01, S28-Q4).

    Also each work shift's head count per day and each person's nights and paid
    minutes, taken from the quality report's own figures (S24 AC-01, AC-02).
    """
    non_primary = [a for a in (assignments or ()) if a.get("slot") != "primary"]
    if non_primary:
        payload = problem.model.model_dump(mode="json")
        if not any(s.get("code") == ONCALL_ONLY_CODE for s in payload["shift_types"]):
            payload["shift_types"].append(
                {
                    "code": ONCALL_ONLY_CODE,
                    "display_name": "仅听班无主班",
                    "state": "oncall_only",
                    "counts_as_work_day": False,
                    "counts_as_rest_day": False,
                    "paid_minutes": 0,
                }
            )
        parsed = parse_problem(payload)
        assert parsed.problem is not None, parsed.issues
        eval_roster = dict(roster)
        oncall: list[OncallAssignment] = []
        for item in non_primary:
            staff_id = str(item["staff"])
            raw_day = item["date"]
            day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
            slot = cast(OncallSlot, str(item["slot"]))
            shift_code = str(item["shift_code"])
            scope_raw = item.get("service_scope")
            service_scope = (
                str(scope_raw["id"])
                if isinstance(scope_raw, Mapping) and scope_raw.get("id")
                else None
            )
            oncall.append(
                OncallAssignment(
                    staff_id=staff_id,
                    date=day,
                    shift_code=shift_code,
                    slot=slot,
                    service_scope=service_scope,
                )
            )
            if not eval_roster.get((staff_id, day)):
                eval_roster[(staff_id, day)] = ONCALL_ONLY_CODE
        evaluation = evaluate_schedule(
            parsed.problem, eval_roster, oncall_assignments=tuple(oncall)
        )
    else:
        evaluation = evaluate(problem, roster)
    labels = rule_labels(problem)
    horizon = (problem.horizon.start, problem.horizon.end)
    cell_marks: dict[str, dict[str, list[str]]] = {}
    day_marks: dict[str, list[str]] = {}
    out = []
    for v in evaluation.violations:
        label = labels.get(v.rule_id, v.rule_id)
        out.append(violation_out(v) | {"label": label})
        for day in _span(v.dates):
            if not horizon[0] <= day <= horizon[1]:
                continue
            key = day.isoformat()
            target = (
                cell_marks.setdefault(v.staff_id, {}).setdefault(key, [])
                if v.staff_id
                else day_marks.setdefault(key, [])
            )
            if label not in target:
                target.append(label)
    soft = {r.id: evaluation.measures.get(r.id, 0) for r in problem.rules if r.priority != "hard"}
    index = ProblemIndex.build(problem)
    staff = [m.id for m in problem.staff]
    work = sorted(index.work_codes)
    day_counts = {
        day.isoformat(): {
            code: sum(1 for s in staff if roster.get((s, day)) == code) for code in work
        }
        for day in horizon_dates(problem.horizon)
    }
    # A draft may hold codes that are not shift types (flagged above); they add nothing.
    known = {key: code for key, code in roster.items() if code in index.shifts}
    totals = {
        sid: {"nights": s["nights"], "paid_minutes": s["paid_minutes"]}
        for sid, s in staff_stats(problem, known, index).items()
    }
    return {
        "hard_violations": len(evaluation.violations),
        "violations": out[:MAX_VIOLATIONS],
        "cell_marks": cell_marks,
        "day_marks": day_marks,
        "soft_measures": soft,
        "day_counts": day_counts,
        "staff_totals": totals,
    }


def cell_sources(
    cells: Mapping[str, list[str]],
    parent_cells: Mapping[str, list[str]] | None,
    parent_sources: Mapping[str, Mapping[str, str]],
    dates: list[date],
) -> dict[str, dict[str, str]]:
    """Changed cells are manual; unchanged ones keep the parent's mark (absent = auto)."""
    out: dict[str, dict[str, str]] = {}
    for staff, row in cells.items():
        before = (parent_cells or {}).get(staff)
        for i, code in enumerate(row):
            key = dates[i].isoformat()
            if before is None or i >= len(before) or before[i] != code:
                mark = "manual"
            else:
                mark = parent_sources.get(staff, {}).get(key)
            if mark:
                out.setdefault(staff, {})[key] = mark
    return out


def export_workbook(
    *,
    ward_name: str,
    dates: list[date],
    cells: Mapping[str, list[str]],
    names: Mapping[str, str],
    shift_colors: Mapping[str, str],
    holidays: set[date],
    draft: bool,
    hard_violations: int,
) -> bytes:
    """Staff x dates sheet; drafts carry a watermark in the title and sheet name (AC-05)."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = (f"{ward_name}（草案）" if draft else ward_name)[:31]
    status = "草案，未发布" if draft else "已发布"  # S10 AC-05
    if hard_violations:
        status += f"，有 {hard_violations} 处违规，不可发布"
    ws["A1"] = f"{ward_name} {dates[0].isoformat()} 至 {dates[-1].isoformat()} 排班表（{status}）"
    ws["A1"].font = Font(bold=True, size=14, color="C00000" if draft else "000000")
    header = ["姓名", "代号"] + [f"{d.month}/{d.day} {WEEKDAYS[d.weekday()]}" for d in dates]
    ws.append(header)
    weekend_fill = PatternFill("solid", fgColor="FFF7E6")
    for col, d in enumerate(dates, start=3):
        cell = ws.cell(row=2, column=col)
        cell.font = Font(bold=True, color="C00000" if d in holidays else "000000")
        if d.weekday() >= 5 or d in holidays:
            cell.fill = weekend_fill
        ws.column_dimensions[get_column_letter(col)].width = 7
    for staff in sorted(cells):
        ws.append([names.get(staff, staff), staff, *cells[staff]])
        row = ws.max_row
        for col, code in enumerate(cells[staff], start=3):
            color = shift_colors.get(code)
            cell = ws.cell(row=row, column=col)
            cell.alignment = Alignment(horizontal="center")
            if color:
                cell.fill = PatternFill("solid", fgColor=color.lstrip("#").upper())
    ws.column_dimensions["A"].width = 14
    ws.freeze_panes = "C3"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
