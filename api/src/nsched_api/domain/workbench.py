"""Workbench support: instant validation, manual versions, export (S08 AC-01 .. AC-05)."""

from __future__ import annotations

import calendar
import io
import math
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, cast

from nsched_engine.check import evaluate
from nsched_engine.check.checker import evaluate_schedule
from nsched_engine.index import ProblemIndex
from nsched_engine.problem.models import OncallAssignment, OncallSlot, Segment
from nsched_engine.problem.validate import MAX_HISTORY_DAYS, ValidatedProblem, parse_problem
from nsched_engine.selectors import horizon_dates
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from nsched_api.db import Conn
from nsched_api.domain.config import NON_COVERAGE_LABELS, NON_INDEPENDENT_LABELS, load_staff
from nsched_api.domain.diagnosis import STRUCTURAL_REASONS
from nsched_api.domain.excel_safe import append_safe_row, set_safe_cell
from nsched_api.domain.quality import (
    map_roster_to_seasonal,
    map_shift_for_day,
    seasonal_maps,
    staff_stats,
    system_seasonal_rule_indices,
    violation_out,
)
from nsched_api.domain.rule_governance import resolve_effective_governance

MAX_VIOLATIONS = 500
WEEKDAYS = "一二三四五六日"
ONCALL_ONLY_CODE = "__ONCALL_ONLY__"
HISTORICAL_NIGHT_UNVERIFIED_RULE_ID = "HISTORICAL_NIGHT_STATUS_UNVERIFIED"
HISTORICAL_NIGHT_UNVERIFIED_LABEL = "历史夜班性质待核实"
_NIGHT_GOV_RULE_IDS = frozenset(
    {
        "gov-night-interval",
        "gov-monthly-night-max",
        "gov-consecutive-night-max",
    }
)
_SENSITIVE_REASON_TERMS = ("孕", "哺", "怀孕", "哺乳", "妊娠", "产假", "pregnancy", "lactation")


@dataclass(frozen=True)
class RosterEvaluation:
    problem: ValidatedProblem
    roster: dict[tuple[str, date], str]
    oncall: tuple[OncallAssignment, ...]
    ward_assignments: dict[tuple[str, date], str] | None
    evaluation: Any
    alias_display: dict[str, str]
    seasonal_alias_to_orig: dict[str, str]
    extra_labels: dict[str, str]
    unverified_historical_nights: tuple[dict[str, Any], ...] = ()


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


def _parse_engine_segments(raw_segments: Any) -> tuple[Segment, ...]:
    out: list[Segment] = []
    for seg in raw_segments or ():
        if not isinstance(seg, Mapping) or not seg.get("start") or not seg.get("end"):
            continue
        out.append(
            Segment(
                start=str(seg["start"]),  # type: ignore[arg-type]
                end=str(seg["end"]),  # type: ignore[arg-type]
                day_offset=int(seg.get("day_offset") or 0),
            )
        )
    return tuple(out)


_seasonal_maps = seasonal_maps


def _to_oncall_assignments(
    assignments: Sequence[Mapping[str, Any]] | None,
    seasonal_orig_day_map: Mapping[tuple[str, date], str] | None = None,
) -> list[OncallAssignment]:
    out: list[OncallAssignment] = []
    for item in assignments or ():
        if item.get("slot") == "primary":
            continue
        staff_id = str(item["staff"])
        raw_day = item["date"]
        day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
        slot = cast(OncallSlot, str(item["slot"]))
        raw_code = str(item["shift_code"])
        shift_code = (
            map_shift_for_day(raw_code, day, seasonal_orig_day_map)
            if seasonal_orig_day_map
            else raw_code
        )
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
                segments=_parse_engine_segments(item.get("segments")),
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
    ward_id: Any = None,
    conn: Conn | None = None,
    unverified_historical_nights: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate all candidate primary & oncall shifts for one (staff, date) cell (S31 AC-06)."""
    t0 = time.perf_counter()
    labels = rule_labels(problem)
    seasonal_orig_day_map, seasonal_alias_to_orig = _seasonal_maps(problem)
    hist_denied_codes: set[str] = set()
    for rule in problem.rules:
        if (
            rule.id.startswith("gov-hist-night-deny")
            or rule.id.startswith("gov-hist-day-deny")
            or rule.id.startswith("gov-hist-shift-deny")
        ) and rule.template == "T03":
            shifts_sel = (rule.params or {}).get("shifts")
            if isinstance(shifts_sel, Mapping) and isinstance(shifts_sel.get("codes"), list):
                hist_denied_codes.update(str(c) for c in shifts_sel["codes"])
    base_oncall = _to_oncall_assignments(assignments, seasonal_orig_day_map)
    has_oncall_shifts = any(
        s.slot in ("standby", "oncall_tier2", "oncall_tier3")
        for s in problem.shift_types
        if s.code != ONCALL_ONLY_CODE
        and s.code not in seasonal_alias_to_orig
        and s.code not in hist_denied_codes
    )
    shift_by_code = {s.code: s for s in problem.shift_types}
    has_unknown_assigns = any(a.get("night_status") == "unknown" for a in (assignments or ()))
    has_frozen_diff = False
    for a in assignments or ():
        if a.get("is_external_support"):
            continue
        a_raw_day = a.get("date")
        if a_raw_day is None:
            continue
        a_day = a_raw_day if isinstance(a_raw_day, date) else date.fromisoformat(str(a_raw_day))
        a_code = str(a.get("shift_code") or "")
        a_eff_code = map_shift_for_day(a_code, a_day, seasonal_orig_day_map)
        a_shift = shift_by_code.get(a_eff_code)
        if a_shift is None:
            continue
        live_n = bool(a_shift.is_night) or ("night" in (a_shift.tags or ()))
        a_n = a.get("is_night")
        if isinstance(a_n, bool) and a_n != live_n:
            has_frozen_diff = True
            break
        a_segs = [
            (str(sg["start"])[:5], str(sg["end"])[:5], int(sg.get("day_offset") or 0))
            for sg in (a.get("segments") or ())
            if isinstance(sg, Mapping) and sg.get("start") and sg.get("end")
        ]
        live_segs = [
            (sg.start.strftime("%H:%M"), sg.end.strftime("%H:%M"), sg.day_offset)
            for sg in (a_shift.segments or ())
        ]
        if a_segs and a_segs != live_segs:
            has_frozen_diff = True
            break
        if a.get("paid_minutes") is not None and int(a["paid_minutes"]) != int(
            a_shift.paid_minutes or 0
        ):
            has_frozen_diff = True
            break
    needs_full_eval = (
        has_unknown_assigns
        or has_frozen_diff
        or bool(unverified_historical_nights)
        or _has_cross_ward_support(assignments, ward_id)
    )

    def _cell_hits(
        evaluation: Any,
        *,
        label_map: Mapping[str, str] | None = None,
    ) -> tuple[int, list[str]]:
        eff_labels = label_map if label_map is not None else labels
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
                raw_label = eff_labels.get(v.rule_id) or v.rule_id
                reason = _sanitize_reason(str(raw_label))
                if reason not in reasons:
                    reasons.append(reason)
        return count, reasons

    if needs_full_eval:
        target_iso = target_date.isoformat()
        options: list[dict[str, Any]] = []
        for shift in problem.shift_types:
            if (
                shift.code == ONCALL_ONLY_CODE
                or shift.code in seasonal_alias_to_orig
                or shift.code in hist_denied_codes
            ):
                continue
            if shift.slot not in ("primary", "standby", "oncall_tier2", "oncall_tier3"):
                continue
            eff_code = map_shift_for_day(shift.code, target_date, seasonal_orig_day_map)
            eff_shift = shift_by_code.get(eff_code, shift)
            cand_roster = dict(roster)
            if shift.slot == "primary":
                cand_roster[(staff, target_date)] = shift.code
            elif not cand_roster.get((staff, target_date)):
                cand_roster[(staff, target_date)] = ONCALL_ONLY_CODE
            orig_item: Mapping[str, Any] | None = None
            cand_assignments: list[dict[str, Any]] = []
            for a in assignments or ():
                a_day_iso = a["date"].isoformat() if isinstance(a["date"], date) else str(a["date"])
                if (
                    not a.get("is_external_support")
                    and str(a.get("staff") or "") == staff
                    and a_day_iso == target_iso
                    and str(a.get("slot") or "primary") == shift.slot
                ):
                    if orig_item is None and str(a.get("shift_code") or "") == shift.code:
                        orig_item = a
                    continue
                cand_assignments.append(dict(a))

            live_is_night = bool(eff_shift.is_night) or ("night" in (eff_shift.tags or ()))
            live_segs_sig = [
                (seg.start.strftime("%H:%M"), seg.end.strftime("%H:%M"), seg.day_offset)
                for seg in (eff_shift.segments or ())
            ]
            live_paid = int(eff_shift.paid_minutes or 0)
            keep_orig = False
            if orig_item is not None:
                if orig_item.get("night_status") == "unknown":
                    keep_orig = True
                else:
                    o_night = orig_item.get("is_night")
                    o_segs_sig = [
                        (
                            str(sg["start"])[:5],
                            str(sg["end"])[:5],
                            int(sg.get("day_offset") or 0),
                        )
                        for sg in (orig_item.get("segments") or ())
                        if isinstance(sg, Mapping) and sg.get("start") and sg.get("end")
                    ]
                    o_paid = orig_item.get("paid_minutes")
                    if (
                        (isinstance(o_night, bool) and o_night != live_is_night)
                        or (bool(o_segs_sig) and o_segs_sig != live_segs_sig)
                        or (o_paid is not None and int(o_paid) != live_paid)
                    ):
                        keep_orig = True

            if keep_orig and orig_item is not None:
                cand_assignments.append(dict(orig_item))
            else:
                cand_item: dict[str, Any] = {
                    "staff": staff,
                    "date": target_iso,
                    "slot": shift.slot,
                    "shift_code": shift.code,
                    "is_night": live_is_night,
                    "segments": [
                        {
                            "start": seg.start.strftime("%H:%M"),
                            "end": seg.end.strftime("%H:%M"),
                            "day_offset": seg.day_offset,
                        }
                        for seg in (eff_shift.segments or ())
                    ],
                    "paid_minutes": live_paid,
                    "source": "manual",
                }
                if service_scope:
                    cand_item["service_scope"] = {"level": "ward", "id": service_scope}
                cand_assignments.append(cand_item)

            snap_eval = evaluate_roster_snapshot(
                problem,
                cand_roster,
                cand_assignments,
                ward_id=ward_id,
                conn=conn,
                _check_unknown_counterfactual=True,
            )
            eff_labels = labels | snap_eval.extra_labels
            hard_count, reasons = _cell_hits(snap_eval.evaluation, label_map=eff_labels)
            unv_viols = collect_unverified_historical_night_violations(
                problem,
                snap_eval.problem,
                extra_unverified=snap_eval.unverified_historical_nights,
                ward_id=ward_id,
                conn=conn,
                unverified_historical_nights=unverified_historical_nights,
            )
            for uv in unv_viols:
                if str(uv.get("staff") or "") == staff:
                    hard_count += 1
                    if len(reasons) < 3 and HISTORICAL_NIGHT_UNVERIFIED_LABEL not in reasons:
                        reasons.append(HISTORICAL_NIGHT_UNVERIFIED_LABEL)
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

    eval_problem = (
        _with_oncall_only_shift(problem) if (base_oncall or has_oncall_shifts) else problem
    )

    base_eval_roster = map_roster_to_seasonal(roster, seasonal_orig_day_map)
    if assignments:
        other_assignments = [
            a
            for a in assignments
            if not (
                str(a.get("staff") or "") == staff
                and (
                    a["date"] if isinstance(a["date"], date) else date.fromisoformat(str(a["date"]))
                )
                == target_date
                and str(a.get("slot") or "primary") == "primary"
            )
        ]
        frozen_res = _evaluate_with_frozen_local_shifts(
            eval_problem,
            base_eval_roster,
            other_assignments,
            base_oncall,
            ward_id=ward_id,
            conn=conn,
            seasonal_orig_day_map=seasonal_orig_day_map,
        )
        if frozen_res is not None:
            (
                eval_problem,
                base_eval_roster,
                frozen_oncall,
                _frozen_ev,
                _override_map,
                _alias_to_orig,
            ) = frozen_res
            base_oncall = list(frozen_oncall)
            labels = rule_labels(eval_problem)
    for item in base_oncall:
        if not base_eval_roster.get((item.staff_id, item.date)):
            base_eval_roster[(item.staff_id, item.date)] = ONCALL_ONLY_CODE

    options = []
    for shift in problem.shift_types:
        if (
            shift.code == ONCALL_ONLY_CODE
            or shift.code in seasonal_alias_to_orig
            or shift.code in hist_denied_codes
        ):
            continue
        eff_code = map_shift_for_day(shift.code, target_date, seasonal_orig_day_map)
        if shift.slot == "primary":
            cand_roster = dict(base_eval_roster)
            cand_roster[(staff, target_date)] = eff_code
            if base_oncall:
                ev = evaluate_schedule(
                    eval_problem, cand_roster, oncall_assignments=tuple(base_oncall)
                )
            else:
                ev = evaluate(eval_problem, cand_roster)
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
                    shift_code=eff_code,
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


def _has_cross_ward_support(assignments: Sequence[Mapping[str, Any]] | None, ward_id: Any) -> bool:
    ward_str = str(ward_id) if ward_id is not None else None
    for item in assignments or ():
        if item.get("is_external_support"):
            return True
        if ward_str is not None and item.get("slot") == "primary":
            scope = item.get("service_scope")
            if (
                isinstance(scope, Mapping)
                and scope.get("level") == "ward"
                and str(scope.get("id") or "") != ward_str
            ):
                return True
    return False


def _override_shift_if_needed(
    item: Mapping[str, Any],
    *,
    existing_shift_codes: set[str],
    existing_shifts_by_code: dict[str, dict[str, Any]],
    payload: dict[str, Any],
    variant_cache: dict[tuple[Any, ...], str],
    alias_meta: dict[str, tuple[str, bool, bool]],
    prefix: str,
    label_suffix: str,
    preserve_local_fields: bool,
    base_code: str | None = None,
) -> str | None:
    """Inject or isolate a primary or on-call shift definition when frozen attributes differ
    from the current shift template (P1-10, R3-A Item 3).

    Returns the effective shift code if overridden/injected, else ``None``.
    """
    slot = str(item.get("slot") or "primary")
    is_oncall = slot != "primary"
    shift_code = base_code or str(item["shift_code"])
    segs = [
        {
            "start": str(seg["start"]),
            "end": str(seg["end"]),
            "day_offset": int(seg.get("day_offset") or 0),
        }
        for seg in (item.get("segments") or ())
        if isinstance(seg, Mapping) and seg.get("start") and seg.get("end")
    ]
    item_is_night = item.get("is_night")
    raw_pm = item.get("paid_minutes")

    if shift_code not in existing_shift_codes:
        if preserve_local_fields and not (
            segs or isinstance(item_is_night, bool) or int(raw_pm or 0) > 0
        ):
            return None
        eff_is_night = bool(item_is_night) if isinstance(item_is_night, bool) else False
        eff_state = (
            "work" if (is_oncall or segs or eff_is_night or int(raw_pm or 0) > 0) else "rest"
        )
        eff_segs = segs or (
            [{"start": "08:00", "end": "16:00", "day_offset": 0}] if eff_state == "work" else []
        )
        new_tags: list[str] = []
        if eff_is_night:
            new_tags.append("night")
        if is_oncall:
            new_tags.append(slot)
        new_st: dict[str, Any] = {
            "code": shift_code,
            "display_name": shift_code,
            "state": eff_state,
            "segments": eff_segs,
            "paid_minutes": int(raw_pm or 0),
            "tags": sorted(set(new_tags)),
            "is_night": eff_is_night,
        }
        if is_oncall:
            new_st["slot"] = slot
            new_st["counts_as_work_day"] = False
            new_st["counts_as_rest_day"] = False
        payload["shift_types"].append(new_st)
        existing_shift_codes.add(shift_code)
        existing_shifts_by_code[shift_code] = new_st
        alias_meta[shift_code] = (shift_code, eff_is_night, True)
        return shift_code

    existing = existing_shifts_by_code[shift_code]
    ex_segs = [
        (
            str(sg["start"])[:5],
            str(sg["end"])[:5],
            int(sg.get("day_offset") or 0),
        )
        for sg in (existing.get("segments") or ())
        if isinstance(sg, Mapping) and sg.get("start") and sg.get("end")
    ]
    it_segs = [(sg["start"][:5], sg["end"][:5], sg["day_offset"]) for sg in segs]
    ex_tags = [str(t) for t in (existing.get("tags") or ())]
    ex_is_night = bool(existing.get("is_night")) or ("night" in ex_tags)
    ex_slot = str(existing.get("slot") or "primary")
    is_unknown_night = item.get("night_status") == "unknown"
    if is_unknown_night:
        eff_is_night = False
    elif isinstance(item_is_night, bool):
        eff_is_night = item_is_night
    else:
        eff_is_night = ex_is_night
    segs_diff = bool(it_segs) and it_segs != ex_segs
    night_diff = (isinstance(item_is_night, bool) or is_unknown_night) and (
        eff_is_night != ex_is_night
    )
    ex_paid = int(existing.get("paid_minutes") or 0)
    paid_min = int(raw_pm) if raw_pm is not None else ex_paid
    paid_diff = raw_pm is not None and paid_min != ex_paid
    slot_diff = ex_slot != slot

    if not (segs_diff or night_diff or paid_diff or slot_diff):
        return None

    vkey = (prefix, shift_code, slot, tuple(it_segs), eff_is_night, paid_min)
    temp_code = variant_cache.get(vkey)
    if temp_code is None:
        seq = 1
        while True:
            cand = f"{prefix}{seq}.{shift_code}"[:16]
            if cand not in existing_shift_codes:
                temp_code = cand
                break
            seq += 1
        slot_tags = {"standby", "oncall_tier2", "tier2", "oncall_tier3", "tier3"}
        new_tags = [t for t in ex_tags if t != "night" and (not slot_diff or t not in slot_tags)]
        if eff_is_night:
            new_tags.append("night")
        if is_oncall and slot_diff:
            new_tags.append(slot)
        eff_segs = segs or list(existing.get("segments") or [])
        eff_state = (
            "work"
            if (is_oncall or eff_segs or eff_is_night)
            else str(existing.get("state") or "work")
        )
        if eff_state == "work" and not eff_segs:
            eff_segs = [{"start": "22:00", "end": "06:00", "day_offset": 0}]
        new_st = {
            "code": temp_code,
            "display_name": f"{shift_code}({label_suffix})",
            "state": eff_state,
            "segments": eff_segs,
            "paid_minutes": paid_min,
            "tags": sorted(set(new_tags)),
            "is_night": eff_is_night,
        }
        if is_oncall:
            new_st["slot"] = slot
        if preserve_local_fields:
            for field in ("site", "counts_as_work_day", "counts_as_rest_day"):
                if existing.get(field) is not None:
                    new_st[field] = existing[field]
        elif is_oncall:
            new_st["counts_as_work_day"] = False
            new_st["counts_as_rest_day"] = False
        payload["shift_types"].append(new_st)
        existing_shift_codes.add(temp_code)
        existing_shifts_by_code[temp_code] = new_st
        variant_cache[vkey] = temp_code
        alias_meta[temp_code] = (shift_code, eff_is_night, False)
    return temp_code


def _classify_system_gov_rule(rule: Mapping[str, Any]) -> str | None:
    """Classify genuine system-generated governance rules by BOTH reserved ID and exact
    structural parameter signature so legacy custom user rules starting with ``gov-`` are
    never misclassified (R6-A P1-6)."""
    rid = str(rule.get("id") or "")
    tmpl = str(rule.get("template") or "")
    params = rule.get("params")
    if not isinstance(params, Mapping):
        return None
    label = str(rule.get("business_label") or "")
    if rid.startswith("gov-restrict-") and tmpl == "T03":
        if params.get("mode") == "deny" and bool(params.get("ranges")) and label == "受限班次禁排":
            return "restrict"
        return None
    if (rid == "gov-independent-duty" or rid.startswith("gov-independent-duty-")) and tmpl == "T03":
        if params.get("mode") == "deny" and label == "无独立值班资质禁排夜班及听班":
            return "indep"
        return None
    if (
        (rid == "gov-night-interval" or rid.startswith("gov-night-interval-"))
        and tmpl == "T05"
        and str(params.get("kind") or "") == "min_shift_interval"
        and isinstance(params.get("min_interval_hours"), int | float)
    ):
        return "night"
    if (
        (rid == "gov-monthly-night-max" or rid.startswith("gov-monthly-night-max-"))
        and tmpl == "T06"
        and str(params.get("basis") or "") == "shifts"
        and str(params.get("window") or "") == "month"
        and bool(params.get("include_external_published_nights"))
    ):
        return "night"
    if (
        (rid == "gov-consecutive-night-max" or rid.startswith("gov-consecutive-night-max-"))
        and tmpl == "T07"
        and isinstance(params.get("max_run"), int | float)
    ):
        return "night"
    return None


def _remap_rules_for_shift_aliases(
    payload: dict[str, Any],
    alias_meta: Mapping[str, tuple[str, bool, bool]],
    existing_shifts_by_code: Mapping[str, Mapping[str, Any]],
) -> None:
    """Propagate frozen/float-out temp shift aliases into rule ShiftSelectors consistently."""
    if not alias_meta:
        return
    from nsched_engine.problem.models import ShiftSelector
    from nsched_engine.templates.params import RAW_SELECTOR_FIELDS

    def _expand_selector(
        sel: Any,
        *,
        is_main_shifts: bool,
        gov_kind: str | None,
    ) -> None:
        if not isinstance(sel, dict) or not isinstance(sel.get("codes"), list):
            return
        codes_list: list[str] = sel["codes"]
        if is_main_shifts and gov_kind is not None:
            for tcode, (_orig_code, eff_is_night, _is_new) in alias_meta.items():
                st_obj = existing_shifts_by_code.get(tcode) or {}
                st_tags = set(st_obj.get("tags") or ())
                st_slot = str(st_obj.get("slot") or "primary")
                if gov_kind == "restrict":
                    include = eff_is_night or "high_risk" in st_tags or st_slot == "oncall_tier2"
                elif gov_kind == "indep":
                    include = eff_is_night or st_slot in ("oncall_tier2", "oncall_tier3")
                else:
                    include = eff_is_night
                if include and tcode not in codes_list:
                    codes_list.append(tcode)
        else:
            for tcode, (orig_code, _eff_is_night, is_new) in alias_meta.items():
                if not is_new and orig_code in codes_list and tcode not in codes_list:
                    codes_list.append(tcode)

    rules_list = payload.get("rules", [])
    skip_seasonal_indices = system_seasonal_rule_indices(rules_list)
    for idx, rule in enumerate(rules_list):
        if idx in skip_seasonal_indices:
            continue
        tmpl = str(rule.get("template") or "")
        params = rule.get("params") or {}
        gov_kind = _classify_system_gov_rule(rule)

        for field_name, kind in RAW_SELECTOR_FIELDS.get(tmpl, {}).items():
            if kind is ShiftSelector:
                _expand_selector(
                    params.get(field_name),
                    is_main_shifts=(field_name == "shifts"),
                    gov_kind=gov_kind,
                )
        if tmpl == "T05" and isinstance(params.get("steps"), list):
            for step in params["steps"]:
                _expand_selector(step, is_main_shifts=False, gov_kind=None)
        if tmpl == "T13" and isinstance(params.get("steps"), list):
            for step in params["steps"]:
                _expand_selector(step, is_main_shifts=False, gov_kind=None)


def _extract_restrict_rule_coverage(
    rule: Mapping[str, Any],
) -> tuple[set[str], set[str], list[tuple[str, str]]] | None:
    """Return (staff_ids, denied_codes, date_ranges) if ``rule`` is a T03 hard deny rule."""
    if str(rule.get("priority") or "") != "hard" or str(rule.get("template") or "") != "T03":
        return None
    params = rule.get("params")
    if not isinstance(params, Mapping) or params.get("mode") != "deny":
        return None
    st_sel = params.get("staff")
    sh_sel = params.get("shifts")
    raw_ranges = params.get("ranges")
    if (
        not isinstance(st_sel, Mapping)
        or not isinstance(sh_sel, Mapping)
        or not isinstance(raw_ranges, list)
    ):
        return None
    sids = {str(x) for x in (st_sel.get("ids") or ())}
    codes = {str(x) for x in (sh_sel.get("codes") or ())}
    ranges = [
        (str(r["start"]), str(r["end"]))
        for r in raw_ranges
        if isinstance(r, Mapping) and r.get("start") and r.get("end")
    ]
    if not sids or not codes or not ranges:
        return None
    return sids, codes, ranges


def _is_restriction_window_covered(
    restrict_covs: Sequence[tuple[set[str], set[str], list[tuple[str, str]]]],
    scode: str,
    start_iso: str,
    end_iso: str,
    required_codes: set[str],
) -> bool:
    for r_staff, r_codes, r_ranges in restrict_covs:
        if scode not in r_staff or not required_codes.issubset(r_codes):
            continue
        if any(rs <= start_iso and re >= end_iso for rs, re in r_ranges):
            return True
    return False


def _evaluate_with_frozen_local_shifts(
    problem: ValidatedProblem,
    roster: Mapping[tuple[str, date], str],
    assignments: Sequence[Mapping[str, Any]],
    oncall: list[OncallAssignment],
    *,
    ward_id: Any = None,
    conn: Conn | None = None,
    seasonal_orig_day_map: Mapping[tuple[str, date], str] | None = None,
) -> (
    tuple[
        ValidatedProblem,
        dict[tuple[str, date], str],
        tuple[OncallAssignment, ...],
        Any,
        dict[str, str],
        dict[str, str],
    ]
    | None
):
    """Revalidate local primary AND on-call shifts using frozen segments/is_night/paid_minutes
    when any item differs from the current template (P1-10, R3-A, R4-A P1-5, R6-A P0-3).

    Also synthesizes missing night governance rules when live ``night_codes == []`` (all live
    night templates turned off) yet frozen/counterfactual assignments carry ``is_night=True``."""
    payload = problem.model.model_dump(mode="json")
    existing_shifts_by_code: dict[str, dict[str, Any]] = {
        str(s["code"]): s for s in payload["shift_types"]
    }
    existing_shift_codes = set(existing_shifts_by_code)
    variant_cache: dict[tuple[Any, ...], str] = {}
    alias_meta: dict[str, tuple[str, bool, bool]] = {}
    overrides: dict[tuple[str, date], tuple[str, str]] = {}
    oncall_overrides: dict[tuple[str, date, str, str], str] = {}

    for item in assignments:
        if item.get("is_external_support"):
            continue
        slot = str(item.get("slot") or "primary")
        raw_day = item["date"]
        day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
        staff_code = str(item["staff"])
        orig_code = str(item["shift_code"])
        base_code = (
            seasonal_orig_day_map.get((orig_code, day), orig_code)
            if seasonal_orig_day_map
            else orig_code
        )
        temp_code = _override_shift_if_needed(
            item,
            existing_shift_codes=existing_shift_codes,
            existing_shifts_by_code=existing_shifts_by_code,
            payload=payload,
            variant_cache=variant_cache,
            alias_meta=alias_meta,
            prefix="FZ",
            label_suffix="冻结",
            preserve_local_fields=True,
            base_code=base_code,
        )
        if temp_code is not None:
            if slot == "primary":
                overrides[(staff_code, day)] = (base_code, temp_code)
            else:
                oncall_overrides[(staff_code, day, slot, base_code)] = temp_code

    if not overrides and not oncall_overrides:
        return None

    _remap_rules_for_shift_aliases(payload, alias_meta, existing_shifts_by_code)

    # R6-A P0-3: When the last live night shift template was turned off (`night_codes == []`),
    # snapshot.build() skipped emitting gov-night-* / gov-restrict-* / gov-independent-duty.
    # If frozen or counterfactual assignments carry `is_night=True`, synthesize those rules now!
    extra_labels: dict[str, str] = {}
    all_night_codes = sorted(
        {
            str(st["code"])
            for st in payload["shift_types"]
            if bool(st.get("is_night")) or "night" in (st.get("tags") or ())
        }
    )
    if all_night_codes and conn is not None and ward_id is not None:
        existing_rule_ids: set[str] = set()
        has_night_interval = False
        has_monthly_night_max = False
        has_consec_night_max = False
        has_indep_rule = False
        existing_restrict_covs: list[tuple[set[str], set[str], list[tuple[str, str]]]] = []
        for rule in payload.get("rules", []):
            rid = str(rule.get("id") or "")
            existing_rule_ids.add(rid)
            gkind = _classify_system_gov_rule(rule)
            if gkind == "night":
                if rid.startswith("gov-night-interval"):
                    has_night_interval = True
                elif rid.startswith("gov-monthly-night-max"):
                    has_monthly_night_max = True
                elif rid.startswith("gov-consecutive-night-max"):
                    has_consec_night_max = True
            elif gkind == "indep":
                has_indep_rule = True
            elif gkind == "restrict":
                rcov = _extract_restrict_rule_coverage(rule)
                if rcov is not None:
                    existing_restrict_covs.append(rcov)

        wrow = conn.execute("SELECT tenant_id FROM ward WHERE id = %s", (ward_id,)).fetchone()
        if wrow is not None:
            gov = resolve_effective_governance(conn, wrow["tenant_id"], ward_id)
            local_ids = sorted(str(s["id"]) for s in payload["staff"])
            if bool(gov["has_configured_row"]):
                home_iv = int(gov["effective"]["night_interval_hours"]["value"])
                home_mm = int(gov["effective"]["monthly_night_max"]["value"])
                home_cm = int(gov["effective"]["consecutive_night_max"]["value"])
                if not has_night_interval:
                    rid = "gov-night-interval"
                    while rid in existing_rule_ids:
                        rid = f"{rid}x"
                    existing_rule_ids.add(rid)
                    lbl = f"夜班间隔不少于{home_iv}小时"
                    extra_labels[rid] = lbl
                    payload.setdefault("rules", []).append(
                        {
                            "id": rid,
                            "template": "T05",
                            "priority": "hard",
                            "business_label": lbl,
                            "params": {
                                "staff": {"ids": list(local_ids)},
                                "kind": "min_shift_interval",
                                "shifts": {"codes": all_night_codes},
                                "min_interval_hours": home_iv,
                            },
                        }
                    )
                    has_night_interval = True
                if not has_monthly_night_max:
                    rid = "gov-monthly-night-max"
                    while rid in existing_rule_ids:
                        rid = f"{rid}x"
                    existing_rule_ids.add(rid)
                    lbl = f"自然月有效夜班上限（{home_mm}个）"
                    extra_labels[rid] = lbl
                    payload.setdefault("rules", []).append(
                        {
                            "id": rid,
                            "template": "T06",
                            "priority": "hard",
                            "business_label": lbl,
                            "params": {
                                "staff": {"ids": list(local_ids)},
                                "basis": "shifts",
                                "shifts": {"codes": all_night_codes},
                                "window": "month",
                                "max": home_mm,
                                "include_external_published_nights": True,
                            },
                        }
                    )
                    has_monthly_night_max = True
                if not has_consec_night_max:
                    rid = "gov-consecutive-night-max"
                    while rid in existing_rule_ids:
                        rid = f"{rid}x"
                    existing_rule_ids.add(rid)
                    lbl = f"连续夜班上限（{home_cm}天）"
                    extra_labels[rid] = lbl
                    payload.setdefault("rules", []).append(
                        {
                            "id": rid,
                            "template": "T07",
                            "priority": "hard",
                            "business_label": lbl,
                            "params": {
                                "staff": {"ids": list(local_ids)},
                                "shifts": {"codes": all_night_codes},
                                "max_run": home_cm,
                            },
                        }
                    )
                    has_consec_night_max = True

            if bool(gov["effective"]["pregnancy_prohibition_enabled"]["value"]):
                all_preg_banned = sorted(
                    {
                        str(st["code"])
                        for st in payload["shift_types"]
                        if bool(st.get("is_night"))
                        or "night" in (st.get("tags") or ())
                        or "high_risk" in (st.get("tags") or ())
                        or str(st.get("slot") or "primary") == "oncall_tier2"
                    }
                )
                if all_preg_banned:
                    rrows = conn.execute(
                        "SELECT staff_code, start_date, end_date "
                        "FROM effective_ward_restriction_windows(%s, %s, %s)",
                        (ward_id, problem.horizon.start, problem.horizon.end),
                    ).fetchall()
                    per_s: dict[str, int] = {}
                    all_preg_set = set(all_preg_banned)
                    for rrow in rrows:
                        scode = str(rrow["staff_code"])
                        s_iso = rrow["start_date"].isoformat()
                        e_iso = rrow["end_date"].isoformat()
                        if scode not in local_ids or _is_restriction_window_covered(
                            existing_restrict_covs, scode, s_iso, e_iso, all_preg_set
                        ):
                            continue
                        ridx = per_s.get(scode, 0) + 1
                        per_s[scode] = ridx
                        rid = f"gov-restrict-{scode[:42]}-fz{ridx}"
                        while rid in existing_rule_ids:
                            rid = f"{rid}x"[:64]
                        existing_rule_ids.add(rid)
                        extra_labels[rid] = "受限班次禁排"
                        payload.setdefault("rules", []).append(
                            {
                                "id": rid,
                                "template": "T03",
                                "priority": "hard",
                                "business_label": "受限班次禁排",
                                "params": {
                                    "staff": {"ids": [scode]},
                                    "shifts": {"codes": all_preg_banned},
                                    "mode": "deny",
                                    "ranges": [
                                        {
                                            "start": rrow["start_date"].isoformat(),
                                            "end": rrow["end_date"].isoformat(),
                                        }
                                    ],
                                },
                            }
                        )

            if (
                bool(gov["effective"]["independent_duty_check_enabled"]["value"])
                and not has_indep_rule
            ):
                local_staff_rows = load_staff(conn, ward_id)
                non_indep = sorted(
                    str(s["code"])
                    for s in local_staff_rows
                    if str(s["code"]) in local_ids
                    and (set(s.get("labels") or ()) & NON_INDEPENDENT_LABELS)
                )
                all_indep_banned = sorted(
                    {
                        str(st["code"])
                        for st in payload["shift_types"]
                        if bool(st.get("is_night"))
                        or "night" in (st.get("tags") or ())
                        or str(st.get("slot") or "primary") in ("oncall_tier2", "oncall_tier3")
                    }
                )
                if non_indep and all_indep_banned:
                    rid = "gov-independent-duty"
                    while rid in existing_rule_ids:
                        rid = f"{rid}x"
                    existing_rule_ids.add(rid)
                    extra_labels[rid] = "无独立值班资质禁排夜班及听班"
                    payload.setdefault("rules", []).append(
                        {
                            "id": rid,
                            "template": "T03",
                            "priority": "hard",
                            "business_label": "无独立值班资质禁排夜班及听班",
                            "params": {
                                "staff": {"ids": non_indep},
                                "shifts": {"codes": all_indep_banned},
                                "mode": "deny",
                            },
                        }
                    )

        # Also ensure pre-horizon historical primary nights in external_published_nights are
        # reflected in history.tail when live night_codes was empty at snapshot time!
        hist_obj = payload.get("history")
        if isinstance(hist_obj, dict) and hist_obj.get("external_published_nights"):
            night_code_set = set(all_night_codes)
            replaced_set = {str(x) for x in (hist_obj.get("replaced_assignment_ids") or ())}
            local_id_set = {str(s["id"]) for s in payload["staff"]}
            hist_first = problem.horizon.start - timedelta(days=MAX_HISTORY_DAYS)
            tail_list: list[dict[str, Any]] = list(hist_obj.get("tail") or [])
            tail_idx: dict[tuple[str, str], int] = {
                (str(t["staff_id"]), str(t["date"])): i for i, t in enumerate(tail_list)
            }
            for ext_item in hist_obj["external_published_nights"]:
                if str(ext_item.get("slot") or "primary") != "primary":
                    continue
                if str(ext_item.get("assignment_id") or "") in replaced_set:
                    continue
                ext_day = date.fromisoformat(str(ext_item["date"]))
                if not (hist_first <= ext_day < problem.horizon.start):
                    continue
                s_code = str(ext_item.get("staff_id") or "")
                if s_code not in local_id_set:
                    continue
                tkey = (s_code, ext_day.isoformat())
                existing_i = tail_idx.get(tkey)
                if (
                    existing_i is not None
                    and str(tail_list[existing_i]["shift_code"]) in night_code_set
                ):
                    continue
                ext_sc = str(ext_item.get("shift_code") or "")
                mapped_night = ext_sc if ext_sc in night_code_set else all_night_codes[0]
                if existing_i is not None:
                    tail_list[existing_i] = {
                        "staff_id": s_code,
                        "date": ext_day.isoformat(),
                        "shift_code": mapped_night,
                    }
                else:
                    tail_idx[tkey] = len(tail_list)
                    tail_list.append(
                        {
                            "staff_id": s_code,
                            "date": ext_day.isoformat(),
                            "shift_code": mapped_night,
                        }
                    )
            hist_obj["tail"] = tail_list

    eval_roster = dict(roster)
    for (s, d), (_base, tcode) in overrides.items():
        eval_roster[(s, d)] = tcode
    if overrides and payload.get("fixed"):
        for fx in payload["fixed"]:
            fx_day = date.fromisoformat(str(fx["date"]))
            ov = overrides.get((str(fx["staff_id"]), fx_day))
            if ov is not None and str(fx["shift_code"]) == ov[0]:
                fx["shift_code"] = ov[1]

    eval_oncall: list[OncallAssignment] = []
    for oc in oncall:
        oc_ov = oncall_overrides.get((oc.staff_id, oc.date, oc.slot, oc.shift_code))
        if oc_ov is not None:
            eval_oncall.append(oc.model_copy(update={"shift_code": oc_ov}))
        else:
            eval_oncall.append(oc)
    if oncall_overrides and payload.get("oncall_fixed"):
        for ocfx in payload["oncall_fixed"]:
            oc_day = date.fromisoformat(str(ocfx["date"]))
            oc_ov = oncall_overrides.get(
                (str(ocfx["staff_id"]), oc_day, str(ocfx["slot"]), str(ocfx["shift_code"]))
            )
            if oc_ov is not None:
                ocfx["shift_code"] = oc_ov

    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    if eval_oncall:
        ev = evaluate_schedule(parsed.problem, eval_roster, oncall_assignments=tuple(eval_oncall))
    else:
        ev = evaluate(parsed.problem, eval_roster)
    return (
        parsed.problem,
        eval_roster,
        tuple(eval_oncall),
        ev,
        {tcode: orig for tcode, (orig, _n, is_new) in alias_meta.items() if not is_new},
        extra_labels,
    )


def _normalize_audit_segments(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for seg in raw:
        if not isinstance(seg, Mapping) or "start" not in seg or "end" not in seg:
            continue
        item: dict[str, Any] = {"start": str(seg["start"]), "end": str(seg["end"])}
        if seg.get("day_offset") is not None:
            item["day_offset"] = int(seg["day_offset"])
        out.append(item)
    return out


def _night_audit_window(start_d: date, end_d: date, interval_hours: int) -> tuple[date, date]:
    margin_days = math.ceil(max(interval_hours, 48) / 24) + 2
    first_month_start = start_d.replace(day=1)
    last_month_end = date(end_d.year, end_d.month, calendar.monthrange(end_d.year, end_d.month)[1])
    return (
        min(first_month_start, start_d - timedelta(days=margin_days)),
        max(last_month_end, end_d + timedelta(days=margin_days)),
    )


def _evaluate_with_cross_ward_support(
    problem: ValidatedProblem,
    roster: Mapping[tuple[str, date], str],
    assignments: Sequence[Mapping[str, Any]],
    ward_id: Any,
    oncall: list[OncallAssignment],
    *,
    conn: Conn | None = None,
    seasonal_orig_day_map: Mapping[tuple[str, date], str] | None = None,
) -> tuple[
    ValidatedProblem,
    dict[tuple[str, date], str],
    tuple[OncallAssignment, ...],
    dict[tuple[str, date], str],
    Any,
    dict[str, str],
    dict[str, str],
    list[dict[str, Any]],
]:
    """S32-Q4 & P0-06/P1-07/P1-09/P1-10/R3-A/R4-A single-ward revalidation: exclude float-out
    coverage, include external support using trusted DB staff attributes, active support grants,
    pregnancy/lactation restriction windows, night governance rules + cross-ward historical nights,
    and enforce frozen segments & is_night across both primary and on-call shifts."""
    from nsched_engine.problem.models import StaffSelector
    from nsched_engine.templates.params import RAW_SELECTOR_FIELDS

    ward_str = str(ward_id) if ward_id is not None else ""
    payload = problem.model.model_dump(mode="json")
    payload["wards"] = [
        {"id": "CURRENT", "display_name": "本病区"},
        {"id": "EXT_OUT", "display_name": "外区支援"},
    ]
    local_ids = sorted(str(s["id"]) for s in payload["staff"])
    existing_shifts_by_code: dict[str, dict[str, Any]] = {
        str(s["code"]): s for s in payload["shift_types"]
    }
    existing_shift_codes = set(existing_shifts_by_code)

    # Collect float-outs & external support keyed by stable identity (never merge same-code!)
    float_out_keys: dict[tuple[str, date], str] = {}
    float_out_mirror_meta: dict[
        tuple[str, date], tuple[str, str, tuple[tuple[str, str, int], ...]]
    ] = {}
    primary_shift_override: dict[tuple[str, date], tuple[str, str]] = {}
    oncall_shift_override: dict[tuple[str, date, str, str], str] = {}
    variant_cache: dict[tuple[Any, ...], str] = {}
    alias_meta: dict[str, tuple[str, bool, bool]] = {}
    ext_primary: dict[tuple[str, ...], dict[date, str]] = {}
    ext_meta: dict[tuple[str, ...], dict[str, Any]] = {}
    ext_in_mirror_meta_by_key: dict[
        tuple[tuple[str, ...], date], tuple[str, tuple[tuple[str, str, int], ...]]
    ] = {}

    for item in assignments:
        slot = str(item.get("slot") or "primary")
        raw_day = item["date"]
        day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
        staff_code = str(item["staff"])
        orig_code = str(item["shift_code"])
        base_code = (
            seasonal_orig_day_map.get((orig_code, day), orig_code)
            if seasonal_orig_day_map
            else orig_code
        )
        if slot != "primary":
            if not item.get("is_external_support"):
                oc_temp = _override_shift_if_needed(
                    item,
                    existing_shift_codes=existing_shift_codes,
                    existing_shifts_by_code=existing_shifts_by_code,
                    payload=payload,
                    variant_cache=variant_cache,
                    alias_meta=alias_meta,
                    prefix="FZ",
                    label_suffix="冻结",
                    preserve_local_fields=True,
                    base_code=base_code,
                )
                if oc_temp is not None:
                    oncall_shift_override[(staff_code, day, slot, base_code)] = oc_temp
            continue
        if item.get("is_external_support"):
            if item.get("staff_id"):
                ext_key: tuple[str, ...] = ("id", str(item["staff_id"]))
            elif item.get("home_ward_id"):
                ext_key = ("ward_code", str(item["home_ward_id"]), staff_code)
            else:
                ext_key = ("code", staff_code)
            ext_override = _override_shift_if_needed(
                item,
                existing_shift_codes=existing_shift_codes,
                existing_shifts_by_code=existing_shifts_by_code,
                payload=payload,
                variant_cache=variant_cache,
                alias_meta=alias_meta,
                prefix="FZ",
                label_suffix="冻结",
                preserve_local_fields=True,
                base_code=base_code,
            )
            ext_primary.setdefault(ext_key, {})[day] = ext_override or base_code
            ext_in_segs = tuple(
                (s["start"][:5], s["end"][:5], int(s.get("day_offset") or 0))
                for s in _normalize_audit_segments(item.get("segments"))
            )
            ext_in_mirror_meta_by_key[(ext_key, day)] = (orig_code, ext_in_segs)
            ext_meta.setdefault(
                ext_key,
                {
                    "staff_code": staff_code,
                    "staff_id": str(item["staff_id"]) if item.get("staff_id") else None,
                    "home_ward_id": str(item["home_ward_id"]) if item.get("home_ward_id") else None,
                },
            )
        else:
            scope = item.get("service_scope")
            is_float_out = bool(
                ward_str
                and isinstance(scope, Mapping)
                and scope.get("level") == "ward"
                and str(scope.get("id") or "") != ward_str
            )
            if is_float_out:
                assert isinstance(scope, Mapping)
                target_wid_str = str(scope.get("id"))
                float_out_keys[(staff_code, day)] = target_wid_str
                fo_segs = tuple(
                    (s["start"][:5], s["end"][:5], int(s.get("day_offset") or 0))
                    for s in _normalize_audit_segments(item.get("segments"))
                )
                float_out_mirror_meta[(staff_code, day)] = (target_wid_str, orig_code, fo_segs)
                temp_code = _override_shift_if_needed(
                    item,
                    existing_shift_codes=existing_shift_codes,
                    existing_shifts_by_code=existing_shifts_by_code,
                    payload=payload,
                    variant_cache=variant_cache,
                    alias_meta=alias_meta,
                    prefix="FO",
                    label_suffix="外派",
                    preserve_local_fields=False,
                    base_code=orig_code,
                )
                expected_base = orig_code
            else:
                temp_code = _override_shift_if_needed(
                    item,
                    existing_shift_codes=existing_shift_codes,
                    existing_shifts_by_code=existing_shifts_by_code,
                    payload=payload,
                    variant_cache=variant_cache,
                    alias_meta=alias_meta,
                    prefix="FZ",
                    label_suffix="冻结",
                    preserve_local_fields=True,
                    base_code=base_code,
                )
                expected_base = base_code
            if temp_code is not None:
                primary_shift_override[(staff_code, day)] = (expected_base, temp_code)

    # Load trusted external staff attributes & active support grants from DB when conn is available
    ext_profile_by_id: dict[str, dict[str, Any]] = {}
    ext_profile_by_ward_code: dict[tuple[str, str], dict[str, Any]] = {}
    active_float_out_grants: dict[str, set[str]] = {}
    local_mentor_codes: list[str] = []
    local_non_indep_codes: list[str] = []
    local_restriction_rows: Sequence[Mapping[str, Any]] = ()
    mentor_cap = 1
    preg_prohibition_enabled = True
    indep_check_enabled = True
    has_gov_config = False
    home_has_gov_config = False
    home_night_interval = 48
    home_monthly_night_max = 8
    home_consec_night_max = 3
    night_interval_hours = 48
    target_gov_by_ward: dict[str, tuple[int, int, int]] = {}
    ext_home_gov_by_ward: dict[str, tuple[int, int, int]] = {}
    if conn is not None and ward_id is not None:
        for r in conn.execute(
            "SELECT staff_id, home_ward_id, staff_code, labels, pools, "
            "mentor_qualified, archived_at, has_active_grant, restriction_windows "
            "FROM external_support_staff_profiles(%s)",
            (ward_id,),
        ).fetchall():
            d = dict(r)
            ext_profile_by_id[str(d["staff_id"])] = d
            ext_profile_by_ward_code[(str(d["home_ward_id"]), str(d["staff_code"]))] = d

        if float_out_keys:
            for r in conn.execute(
                """
                SELECT s.code AS staff_code, sw.support_ward_id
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
            ).fetchall():
                active_float_out_grants.setdefault(str(r["staff_code"]), set()).add(
                    str(r["support_ward_id"])
                )

        local_staff_rows = load_staff(conn, ward_id)
        local_mentor_codes = sorted(
            str(s["code"])
            for s in local_staff_rows
            if s.get("mentor_qualified") and not (set(s.get("labels") or ()) & NON_COVERAGE_LABELS)
        )
        local_non_indep_codes = sorted(
            str(s["code"])
            for s in local_staff_rows
            if set(s.get("labels") or ()) & NON_INDEPENDENT_LABELS
        )
        wrow = conn.execute("SELECT tenant_id FROM ward WHERE id = %s", (ward_id,)).fetchone()
        if wrow is not None:
            gov = resolve_effective_governance(conn, wrow["tenant_id"], ward_id)
            home_has_gov_config = bool(gov["has_configured_row"])
            has_gov_config = home_has_gov_config
            mentor_cap = int(gov["effective"]["mentor_capacity"]["value"])
            preg_prohibition_enabled = bool(
                gov["effective"]["pregnancy_prohibition_enabled"]["value"]
            )
            indep_check_enabled = bool(gov["effective"]["independent_duty_check_enabled"]["value"])
            home_night_interval = int(gov["effective"]["night_interval_hours"]["value"])
            home_monthly_night_max = int(gov["effective"]["monthly_night_max"]["value"])
            home_consec_night_max = int(gov["effective"]["consecutive_night_max"]["value"])
            night_interval_hours = home_night_interval
            # Load per-target-ward night governance for float-out staff (via RLS or privacy-safe
            # float_out_target_ward_night_governance helper) without over-tightening non-floating
            # Home Ward nurses.
            for target_wid_str in sorted(set(float_out_keys.values())):
                try:
                    t_uuid = uuid.UUID(target_wid_str)
                except ValueError:
                    continue
                t_has_gov = False
                t_interval = 48
                t_monthly = 8
                t_consec = 3
                t_row = conn.execute(
                    "SELECT id FROM ward WHERE id = %s AND tenant_id = %s",
                    (t_uuid, wrow["tenant_id"]),
                ).fetchone()
                if t_row is not None:
                    t_gov = resolve_effective_governance(conn, wrow["tenant_id"], t_uuid)
                    if t_gov["has_configured_row"]:
                        t_has_gov = True
                        t_interval = int(t_gov["effective"]["night_interval_hours"]["value"])
                        t_monthly = int(t_gov["effective"]["monthly_night_max"]["value"])
                        t_consec = int(t_gov["effective"]["consecutive_night_max"]["value"])
                else:
                    fg_row = conn.execute(
                        "SELECT has_gov_config, night_interval_hours, "
                        "monthly_night_max, consecutive_night_max "
                        "FROM float_out_target_ward_night_governance(%s, %s)",
                        (ward_id, t_uuid),
                    ).fetchone()
                    if fg_row is not None and bool(fg_row["has_gov_config"]):
                        t_has_gov = True
                        t_interval = int(fg_row["night_interval_hours"])
                        t_monthly = int(fg_row["monthly_night_max"])
                        t_consec = int(fg_row["consecutive_night_max"])
                if t_has_gov:
                    target_gov_by_ward[target_wid_str] = (t_interval, t_monthly, t_consec)
                    if not has_gov_config:
                        has_gov_config = True
                        night_interval_hours = t_interval
                    else:
                        night_interval_hours = max(night_interval_hours, t_interval)

            # R6-A P0-1: Load per-home-ward night governance for incoming external supporters
            # (via RLS or privacy-safe incoming_support_home_ward_night_governance helper) without
            # over-tightening Host Ward's own local nurses!
            incoming_home_wids: set[str] = set()
            for meta in ext_meta.values():
                prof = (
                    ext_profile_by_id.get(meta["staff_id"]) if meta.get("staff_id") else None
                ) or (
                    ext_profile_by_ward_code.get((meta["home_ward_id"], meta["staff_code"]))
                    if meta.get("home_ward_id")
                    else None
                )
                h_wid = (
                    str(prof["home_ward_id"])
                    if prof is not None and prof.get("home_ward_id")
                    else (str(meta["home_ward_id"]) if meta.get("home_ward_id") else None)
                )
                if h_wid and h_wid != ward_str:
                    incoming_home_wids.add(h_wid)
            for home_wid_str in sorted(incoming_home_wids):
                try:
                    h_uuid = uuid.UUID(home_wid_str)
                except ValueError:
                    continue
                h_has_gov = False
                h_interval = 48
                h_monthly = 8
                h_consec = 3
                h_row = conn.execute(
                    "SELECT id FROM ward WHERE id = %s AND tenant_id = %s",
                    (h_uuid, wrow["tenant_id"]),
                ).fetchone()
                if h_row is not None:
                    h_gov = resolve_effective_governance(conn, wrow["tenant_id"], h_uuid)
                    if h_gov["has_configured_row"]:
                        h_has_gov = True
                        h_interval = int(h_gov["effective"]["night_interval_hours"]["value"])
                        h_monthly = int(h_gov["effective"]["monthly_night_max"]["value"])
                        h_consec = int(h_gov["effective"]["consecutive_night_max"]["value"])
                else:
                    ig_row = conn.execute(
                        "SELECT has_gov_config, night_interval_hours, "
                        "monthly_night_max, consecutive_night_max "
                        "FROM incoming_support_home_ward_night_governance(%s, %s)",
                        (ward_id, h_uuid),
                    ).fetchone()
                    if ig_row is not None and bool(ig_row["has_gov_config"]):
                        h_has_gov = True
                        h_interval = int(ig_row["night_interval_hours"])
                        h_monthly = int(ig_row["monthly_night_max"])
                        h_consec = int(ig_row["consecutive_night_max"])
                if h_has_gov:
                    ext_home_gov_by_ward[home_wid_str] = (h_interval, h_monthly, h_consec)
                    if not has_gov_config:
                        has_gov_config = True
                        night_interval_hours = h_interval
                    else:
                        night_interval_hours = max(night_interval_hours, h_interval)
        if preg_prohibition_enabled:
            local_restriction_rows = conn.execute(
                """
                SELECT staff_code, start_date, end_date
                  FROM effective_ward_restriction_windows(%s, %s, %s)
                """,
                (ward_id, problem.horizon.start, problem.horizon.end),
            ).fetchall()

    # Local staff support_ward_ids: grant EXT_OUT only if all float-out targets are authorized
    float_targets_by_staff: dict[str, set[str]] = {}
    for (scode, _day), target_wid in float_out_keys.items():
        float_targets_by_staff.setdefault(scode, set()).add(target_wid)

    for s in payload["staff"]:
        scode = str(s["id"])
        s["home_ward_id"] = "CURRENT"
        targets = float_targets_by_staff.get(scode)
        if not targets or conn is None:
            s["support_ward_ids"] = ["EXT_OUT"]
        else:
            granted = active_float_out_grants.get(scode, set())
            s["support_ward_ids"] = ["EXT_OUT"] if targets.issubset(granted) else []

    work_codes = {s["code"] for s in payload["shift_types"] if s.get("state") == "work"}
    rest_code = next(
        (str(s["code"]) for s in payload["shift_types"] if s.get("state") == "rest"),
        None,
    )
    if rest_code is None:
        rest_code = "__EXT_OFF__"
        payload["shift_types"].append(
            {
                "code": rest_code,
                "display_name": "外区非支援日",
                "state": "rest",
                "counts_as_work_day": False,
                "counts_as_rest_day": True,
                "paid_minutes": 0,
            }
        )

    eval_roster = dict(roster)
    for (s, d), (_base, override_code) in primary_shift_override.items():
        eval_roster[(s, d)] = override_code
    if primary_shift_override and payload.get("fixed"):
        for fx in payload["fixed"]:
            fx_day = date.fromisoformat(str(fx["date"]))
            ov = primary_shift_override.get((str(fx["staff_id"]), fx_day))
            if ov is not None and str(fx["shift_code"]) == ov[0]:
                fx["shift_code"] = ov[1]
    ward_assignments: dict[tuple[str, date], str] = {}
    for (s, d), code in eval_roster.items():
        if code in work_codes:
            ward_assignments[(s, d)] = "EXT_OUT" if (s, d) in float_out_keys else "CURRENT"

    all_days = horizon_dates(problem.horizon)
    local_set = set(local_ids)
    all_ext_ids: list[str] = []
    ext_id_by_staff_id: dict[str, str] = {}
    ext_id_by_ward_code: dict[tuple[str, str], str] = {}
    ext_raw_code_by_id: dict[str, str] = {}
    ext_home_ward_by_eid: dict[str, str] = {}
    ext_in_mirror_meta: dict[tuple[str, date], tuple[str, tuple[tuple[str, str, int], ...]]] = {}
    ext_intern_ids: list[str] = []
    ext_mentor_ids: list[str] = []
    ext_non_indep_ids: list[str] = []
    ext_restriction_windows: list[tuple[str, list[dict[str, str]]]] = []

    for ext_idx, (ext_key, day_map) in enumerate(sorted(ext_primary.items())):
        meta = ext_meta[ext_key]
        raw_code = str(meta["staff_code"])
        ext_id = f"EXT_{ext_idx}_{raw_code}"[:64]
        while ext_id in local_set:
            ext_id = f"X{ext_id}"[:64]
        local_set.add(ext_id)
        all_ext_ids.append(ext_id)
        ext_raw_code_by_id[ext_id] = raw_code
        for day in day_map:
            in_meta = ext_in_mirror_meta_by_key.get((ext_key, day))
            if in_meta is not None:
                ext_in_mirror_meta[(ext_id, day)] = in_meta
        if meta.get("staff_id"):
            ext_id_by_staff_id[str(meta["staff_id"])] = ext_id
        if meta.get("home_ward_id"):
            ext_id_by_ward_code[(str(meta["home_ward_id"]), raw_code)] = ext_id
            ext_home_ward_by_eid[ext_id] = str(meta["home_ward_id"])

        labels: list[str] = []
        pools: list[str] = []
        ext_ranges: list[dict[str, str]] = []
        if conn is not None and ward_id is not None:
            profile = (ext_profile_by_id.get(meta["staff_id"]) if meta["staff_id"] else None) or (
                ext_profile_by_ward_code.get((meta["home_ward_id"], raw_code))
                if meta["home_ward_id"]
                else None
            )
            if profile is not None:
                if profile.get("staff_id"):
                    ext_id_by_staff_id[str(profile["staff_id"])] = ext_id
                if profile.get("home_ward_id"):
                    ext_id_by_ward_code[(str(profile["home_ward_id"]), raw_code)] = ext_id
                    ext_home_ward_by_eid[ext_id] = str(profile["home_ward_id"])
                labels = sorted(str(x) for x in (profile.get("labels") or ()))
                pools = sorted(str(x) for x in (profile.get("pools") or ()))
                is_intern = bool(set(labels) & NON_COVERAGE_LABELS)
                counts_cov = not is_intern
                is_mentor = bool(profile.get("mentor_qualified")) and not is_intern
                has_grant = bool(profile.get("has_active_grant"))
                for rw in profile.get("restriction_windows") or ():
                    if not isinstance(rw, Mapping) or not rw.get("start") or not rw.get("end"):
                        continue
                    r_start = date.fromisoformat(str(rw["start"]))
                    r_end = date.fromisoformat(str(rw["end"]))
                    if r_start <= problem.horizon.end and r_end >= problem.horizon.start:
                        ext_ranges.append({"start": r_start.isoformat(), "end": r_end.isoformat()})
            else:
                # Fail closed when DB is available and external supporter cannot be verified
                is_intern = False
                counts_cov = False
                is_mentor = False
                has_grant = False
        else:
            is_intern = False
            counts_cov = True
            is_mentor = False
            has_grant = True

        if is_intern:
            ext_intern_ids.append(ext_id)
        if is_mentor:
            ext_mentor_ids.append(ext_id)
        if set(labels) & NON_INDEPENDENT_LABELS:
            ext_non_indep_ids.append(ext_id)
        if ext_ranges:
            ext_restriction_windows.append((ext_id, ext_ranges))

        staff_entry: dict[str, Any] = {
            "id": ext_id,
            "home_ward_id": "EXT_OUT",
            "support_ward_ids": ["CURRENT"] if has_grant else [],
            "labels": labels,
            "pools": pools,
            "counts_for_coverage": counts_cov,
        }
        payload["staff"].append(staff_entry)
        for day in all_days:
            code = day_map.get(day)
            if code is not None:
                eval_roster[(ext_id, day)] = code
                if code in work_codes:
                    ward_assignments[(ext_id, day)] = "CURRENT"
            else:
                eval_roster[(ext_id, day)] = rest_code

    all_staff_ids = sorted(set(local_ids) | set(all_ext_ids))
    has_mentor_rule = False
    existing_rule_ids: set[str] = set()
    existing_restrict_covs: list[tuple[set[str], set[str], list[tuple[str, str]]]] = []
    has_indep_rule = False
    has_night_interval = False
    has_monthly_night_max = False
    has_consec_night_max = False
    existing_night_interval: int | None = None
    existing_monthly_night_max: int | None = None
    existing_consec_night_max: int | None = None
    for rule in payload.get("rules", []):
        rid = str(rule.get("id") or "")
        existing_rule_ids.add(rid)
        tmpl = rule.get("template")
        params = rule.get("params") or {}
        gkind = _classify_system_gov_rule(rule)
        if gkind == "restrict":
            rcov = _extract_restrict_rule_coverage(rule)
            if rcov is not None:
                existing_restrict_covs.append(rcov)
        if gkind == "indep":
            has_indep_rule = True
        if gkind == "night" and rid == "gov-night-interval":
            has_night_interval = True
            raw_iv = params.get("min_interval_hours")
            if isinstance(raw_iv, int | float):
                existing_night_interval = int(raw_iv)
        elif gkind == "night" and rid == "gov-monthly-night-max":
            has_monthly_night_max = True
            raw_mm = params.get("max")
            if isinstance(raw_mm, int | float):
                existing_monthly_night_max = int(raw_mm)
        elif gkind == "night" and rid == "gov-consecutive-night-max":
            has_consec_night_max = True
            raw_cm = params.get("max_run")
            if isinstance(raw_cm, int | float):
                existing_consec_night_max = int(raw_cm)
        if tmpl == "T02":
            params["ward_id"] = "CURRENT"
        elif gkind == "night" and rid in _NIGHT_GOV_RULE_IDS:
            # R4-A P0-1: Night governance rules MUST also apply to external support staff!
            params["staff"] = {"ids": list(all_staff_ids)}
        else:
            for field_name, kind in RAW_SELECTOR_FIELDS.get(str(tmpl or ""), {}).items():
                if kind is not StaffSelector:
                    continue
                sel = params.get(field_name)
                if not isinstance(sel, dict):
                    params[field_name] = {"ids": local_ids}
                elif not sel.get("ids"):
                    sel["ids"] = local_ids
            if tmpl == "T08" and params.get("mode") == "mentor":
                has_mentor_rule = True
                params["ward_id"] = "CURRENT"
                if ext_intern_ids and isinstance(params.get("staff_a"), dict):
                    a_ids = list(params["staff_a"].get("ids") or [])
                    for eid in ext_intern_ids:
                        if eid not in a_ids:
                            a_ids.append(eid)
                    params["staff_a"]["ids"] = a_ids
                if ext_mentor_ids and isinstance(params.get("staff_b"), dict):
                    b_ids = list(params["staff_b"].get("ids") or [])
                    for eid in ext_mentor_ids:
                        if eid not in b_ids:
                            b_ids.append(eid)
                    params["staff_b"]["ids"] = b_ids

    extra_labels: dict[str, str] = {}
    if ext_intern_ids and not has_mentor_rule and work_codes:
        mentor_label = f"带教容量（1师最多带{mentor_cap}名实习生）"
        extra_labels["gov-mentor-capacity-ext"] = mentor_label
        payload.setdefault("rules", []).append(
            {
                "id": "gov-mentor-capacity-ext",
                "template": "T08",
                "priority": "hard",
                "business_label": mentor_label,
                "allow_empty": True,
                "params": {
                    "ward_id": "CURRENT",
                    "staff_a": {"ids": sorted(ext_intern_ids)},
                    "staff_b": {"ids": sorted(set(local_mentor_codes) | set(ext_mentor_ids))},
                    "shifts": {"codes": sorted(work_codes)},
                    "mode": "mentor",
                    "max_mentees_per_mentor": mentor_cap,
                },
            }
        )

    # R3-A Item 2 & R4-A P0-1: Enforce pregnancy/lactation, independent-duty bans, and night
    # governance rules for external supporters AND for local staff from day-only wards floating
    # out to night/high-risk shifts.
    all_night_codes = sorted(
        {
            str(st["code"])
            for st in payload["shift_types"]
            if bool(st.get("is_night")) or "night" in (st.get("tags") or ())
        }
    )
    all_preg_banned = sorted(
        {
            str(st["code"])
            for st in payload["shift_types"]
            if bool(st.get("is_night"))
            or "night" in (st.get("tags") or ())
            or "high_risk" in (st.get("tags") or ())
            or str(st.get("slot") or "primary") == "oncall_tier2"
        }
    )
    all_indep_banned = sorted(
        {
            str(st["code"])
            for st in payload["shift_types"]
            if bool(st.get("is_night"))
            or "night" in (st.get("tags") or ())
            or str(st.get("slot") or "primary") in ("oncall_tier2", "oncall_tier3")
        }
    )
    if all_night_codes and (
        has_gov_config or has_night_interval or has_monthly_night_max or has_consec_night_max
    ):
        # First ensure Home Ward's own base night governance rules exist if Home Ward has gov
        # config (e.g., day-only Home Ward with gov config floating to a night-bearing ward).
        if home_has_gov_config:
            if not has_night_interval:
                rid = "gov-night-interval"
                while rid in existing_rule_ids:
                    rid = f"{rid}x"
                existing_rule_ids.add(rid)
                lbl = f"夜班间隔不少于{home_night_interval}小时"
                extra_labels[rid] = lbl
                payload.setdefault("rules", []).append(
                    {
                        "id": rid,
                        "template": "T05",
                        "priority": "hard",
                        "business_label": lbl,
                        "params": {
                            "staff": {"ids": list(all_staff_ids)},
                            "kind": "min_shift_interval",
                            "shifts": {"codes": all_night_codes},
                            "min_interval_hours": home_night_interval,
                        },
                    }
                )
                has_night_interval = True
                existing_night_interval = home_night_interval
            if not has_monthly_night_max:
                rid = "gov-monthly-night-max"
                while rid in existing_rule_ids:
                    rid = f"{rid}x"
                existing_rule_ids.add(rid)
                lbl = f"自然月有效夜班上限（{home_monthly_night_max}个）"
                extra_labels[rid] = lbl
                payload.setdefault("rules", []).append(
                    {
                        "id": rid,
                        "template": "T06",
                        "priority": "hard",
                        "business_label": lbl,
                        "params": {
                            "staff": {"ids": list(all_staff_ids)},
                            "basis": "shifts",
                            "shifts": {"codes": all_night_codes},
                            "window": "month",
                            "max": home_monthly_night_max,
                            "include_external_published_nights": True,
                        },
                    }
                )
                has_monthly_night_max = True
                existing_monthly_night_max = home_monthly_night_max
            if not has_consec_night_max:
                rid = "gov-consecutive-night-max"
                while rid in existing_rule_ids:
                    rid = f"{rid}x"
                existing_rule_ids.add(rid)
                lbl = f"连续夜班上限（{home_consec_night_max}天）"
                extra_labels[rid] = lbl
                payload.setdefault("rules", []).append(
                    {
                        "id": rid,
                        "template": "T07",
                        "priority": "hard",
                        "business_label": lbl,
                        "params": {
                            "staff": {"ids": list(all_staff_ids)},
                            "shifts": {"codes": all_night_codes},
                            "max_run": home_consec_night_max,
                        },
                    }
                )
                has_consec_night_max = True
                existing_consec_night_max = home_consec_night_max

        # R5-A P0-1 & R6-A P0-1: Enforce stricter Target Ward night governance per floating
        # nurse group AND stricter Home Ward night governance per incoming external supporter
        # group WITHOUT tightening non-floating local nurses!
        float_interval_groups: dict[int, list[str]] = {}
        float_monthly_groups: dict[int, list[str]] = {}
        float_consec_groups: dict[int, list[str]] = {}
        for scode in sorted(float_targets_by_staff):
            t_govs = [
                target_gov_by_ward[tw]
                for tw in float_targets_by_staff[scode]
                if tw in target_gov_by_ward
            ]
            if not t_govs:
                continue
            iv_vals = [g[0] for g in t_govs]
            mm_vals = [g[1] for g in t_govs]
            cm_vals = [g[2] for g in t_govs]
            if home_has_gov_config:
                iv_vals.append(home_night_interval)
                mm_vals.append(home_monthly_night_max)
                cm_vals.append(home_consec_night_max)
            eff_iv = max(iv_vals)
            eff_mm = min(mm_vals)
            eff_cm = min(cm_vals)
            if existing_night_interval is None or eff_iv > existing_night_interval:
                float_interval_groups.setdefault(eff_iv, []).append(scode)
            if existing_monthly_night_max is None or eff_mm < existing_monthly_night_max:
                float_monthly_groups.setdefault(eff_mm, []).append(scode)
            if existing_consec_night_max is None or eff_cm < existing_consec_night_max:
                float_consec_groups.setdefault(eff_cm, []).append(scode)

        for eid in sorted(ext_home_ward_by_eid):
            h_gov = ext_home_gov_by_ward.get(ext_home_ward_by_eid[eid])
            if h_gov is None:
                continue
            iv_vals = [h_gov[0]]
            mm_vals = [h_gov[1]]
            cm_vals = [h_gov[2]]
            if home_has_gov_config:
                iv_vals.append(home_night_interval)
                mm_vals.append(home_monthly_night_max)
                cm_vals.append(home_consec_night_max)
            eff_iv = max(iv_vals)
            eff_mm = min(mm_vals)
            eff_cm = min(cm_vals)
            if existing_night_interval is None or eff_iv > existing_night_interval:
                float_interval_groups.setdefault(eff_iv, []).append(eid)
            if existing_monthly_night_max is None or eff_mm < existing_monthly_night_max:
                float_monthly_groups.setdefault(eff_mm, []).append(eid)
            if existing_consec_night_max is None or eff_cm < existing_consec_night_max:
                float_consec_groups.setdefault(eff_cm, []).append(eid)

        for eff_iv, group_staff in sorted(float_interval_groups.items()):
            rid = "gov-night-interval" if not has_night_interval else "gov-night-interval-float"
            while rid in existing_rule_ids:
                rid = f"{rid}x"
            existing_rule_ids.add(rid)
            lbl = f"夜班间隔不少于{eff_iv}小时"
            extra_labels[rid] = lbl
            payload.setdefault("rules", []).append(
                {
                    "id": rid,
                    "template": "T05",
                    "priority": "hard",
                    "business_label": lbl,
                    "params": {
                        "staff": {"ids": sorted(group_staff)},
                        "kind": "min_shift_interval",
                        "shifts": {"codes": all_night_codes},
                        "min_interval_hours": eff_iv,
                    },
                }
            )
            has_night_interval = True

        for eff_mm, group_staff in sorted(float_monthly_groups.items()):
            rid = (
                "gov-monthly-night-max"
                if not has_monthly_night_max
                else "gov-monthly-night-max-float"
            )
            while rid in existing_rule_ids:
                rid = f"{rid}x"
            existing_rule_ids.add(rid)
            lbl = f"自然月有效夜班上限（{eff_mm}个）"
            extra_labels[rid] = lbl
            payload.setdefault("rules", []).append(
                {
                    "id": rid,
                    "template": "T06",
                    "priority": "hard",
                    "business_label": lbl,
                    "params": {
                        "staff": {"ids": sorted(group_staff)},
                        "basis": "shifts",
                        "shifts": {"codes": all_night_codes},
                        "window": "month",
                        "max": eff_mm,
                        "include_external_published_nights": True,
                    },
                }
            )
            has_monthly_night_max = True

        for eff_cm, group_staff in sorted(float_consec_groups.items()):
            rid = (
                "gov-consecutive-night-max"
                if not has_consec_night_max
                else "gov-consecutive-night-max-float"
            )
            while rid in existing_rule_ids:
                rid = f"{rid}x"
            existing_rule_ids.add(rid)
            lbl = f"连续夜班上限（{eff_cm}天）"
            extra_labels[rid] = lbl
            payload.setdefault("rules", []).append(
                {
                    "id": rid,
                    "template": "T07",
                    "priority": "hard",
                    "business_label": lbl,
                    "params": {
                        "staff": {"ids": sorted(group_staff)},
                        "shifts": {"codes": all_night_codes},
                        "max_run": eff_cm,
                    },
                }
            )
            has_consec_night_max = True

    if preg_prohibition_enabled and all_preg_banned:
        for e_idx, (eid, e_ranges) in enumerate(ext_restriction_windows):
            rid = f"gov-restrict-ext-{e_idx}"
            while rid in existing_rule_ids:
                rid = f"{rid}x"
            existing_rule_ids.add(rid)
            extra_labels[rid] = "受限班次禁排"
            payload.setdefault("rules", []).append(
                {
                    "id": rid,
                    "template": "T03",
                    "priority": "hard",
                    "business_label": "受限班次禁排",
                    "params": {
                        "staff": {"ids": [eid]},
                        "shifts": {"codes": all_preg_banned},
                        "mode": "deny",
                        "ranges": e_ranges,
                    },
                }
            )
        local_idx_by_staff: dict[str, int] = {}
        all_preg_set = set(all_preg_banned)
        for rrow in local_restriction_rows:
            scode = str(rrow["staff_code"])
            s_iso = rrow["start_date"].isoformat()
            e_iso = rrow["end_date"].isoformat()
            if scode not in local_ids or _is_restriction_window_covered(
                existing_restrict_covs, scode, s_iso, e_iso, all_preg_set
            ):
                continue
            ridx = local_idx_by_staff.get(scode, 0) + 1
            local_idx_by_staff[scode] = ridx
            rid = f"gov-restrict-{scode[:42]}-cw{ridx}"
            while rid in existing_rule_ids:
                rid = f"{rid}x"[:64]
            existing_rule_ids.add(rid)
            extra_labels[rid] = "受限班次禁排"
            payload.setdefault("rules", []).append(
                {
                    "id": rid,
                    "template": "T03",
                    "priority": "hard",
                    "business_label": "受限班次禁排",
                    "params": {
                        "staff": {"ids": [scode]},
                        "shifts": {"codes": all_preg_banned},
                        "mode": "deny",
                        "ranges": [
                            {
                                "start": rrow["start_date"].isoformat(),
                                "end": rrow["end_date"].isoformat(),
                            }
                        ],
                    },
                }
            )

    if indep_check_enabled and all_indep_banned:
        extra_indep_ids = list(ext_non_indep_ids)
        if not has_indep_rule:
            extra_indep_ids.extend(c for c in local_non_indep_codes if c in local_ids)
        if extra_indep_ids:
            rid = "gov-independent-duty-cw"
            while rid in existing_rule_ids:
                rid = f"{rid}x"
            existing_rule_ids.add(rid)
            extra_labels[rid] = "无独立值班资质禁排夜班及听班"
            payload.setdefault("rules", []).append(
                {
                    "id": rid,
                    "template": "T03",
                    "priority": "hard",
                    "business_label": "无独立值班资质禁排夜班及听班",
                    "params": {
                        "staff": {"ids": sorted(set(extra_indep_ids))},
                        "shifts": {"codes": all_indep_banned},
                        "mode": "deny",
                    },
                }
            )

    # Deduplicate published Host-Ward mirrors of our OWN current-period float-out night shifts
    # so publishing Host Ward B before Home Ward A never self-collides on T05 min_shift_interval
    # (0h / negative gap against itself) or double-counts in T06 monthly_night_max.
    night_code_set_all = set(all_night_codes)

    def _is_float_out_published_mirror(
        staff_code_s: str,
        wday_d: date,
        slot_s: str,
        src_wid_s: str,
        ext_shift_code: str,
        ext_segs_raw: Any,
    ) -> bool:
        if slot_s != "primary" or not float_out_mirror_meta:
            return False
        meta_fo = float_out_mirror_meta.get((staff_code_s, wday_d))
        if meta_fo is None:
            return False
        target_wid_s, fo_orig_code, fo_segs = meta_fo
        if not src_wid_s or src_wid_s != target_wid_s:
            return False
        if ext_shift_code != fo_orig_code:
            return False
        cur_eval_code = eval_roster.get((staff_code_s, wday_d))
        if cur_eval_code not in night_code_set_all:
            return False
        if not fo_segs:
            return False
        ext_segs = tuple(
            (s["start"][:5], s["end"][:5], int(s.get("day_offset") or 0))
            for s in _normalize_audit_segments(ext_segs_raw)
        )
        return bool(ext_segs) and ext_segs == fo_segs

    def _is_incoming_ext_published_mirror(
        eid_s: str,
        wday_d: date,
        slot_s: str,
        scope_id_s: str,
        ext_shift_code: str,
        ext_segs_raw: Any,
    ) -> bool:
        if slot_s != "primary" or not ext_in_mirror_meta:
            return False
        if not ward_str or scope_id_s != ward_str:
            return False
        meta_in = ext_in_mirror_meta.get((eid_s, wday_d))
        if meta_in is None:
            return False
        in_orig_code, in_segs = meta_in
        if ext_shift_code != in_orig_code:
            return False
        cur_eval_code = eval_roster.get((eid_s, wday_d))
        if cur_eval_code not in night_code_set_all:
            return False
        if not in_segs:
            return False
        audit_segs = tuple(
            (s["start"][:5], s["end"][:5], int(s.get("day_offset") or 0))
            for s in _normalize_audit_segments(ext_segs_raw)
        )
        return bool(audit_segs) and audit_segs == in_segs

    if float_out_mirror_meta and isinstance(payload.get("history"), dict):
        hist_pre = payload["history"]
        pre_ext = list(hist_pre.get("external_published_nights") or [])
        if pre_ext:
            pre_replaced = {str(x) for x in (hist_pre.get("replaced_assignment_ids") or ())}
            kept_ext: list[dict[str, Any]] = []
            for e_item in pre_ext:
                e_aid = str(e_item.get("assignment_id") or "")
                e_staff = str(e_item.get("staff_id") or "")
                e_day = date.fromisoformat(str(e_item["date"]))
                e_slot = str(e_item.get("slot") or "primary")
                e_src = str(e_item.get("source_ward_id") or "")
                e_code = str(e_item.get("shift_code") or "")
                if _is_float_out_published_mirror(
                    e_staff, e_day, e_slot, e_src, e_code, e_item.get("segments")
                ):
                    if e_aid:
                        pre_replaced.add(e_aid)
                    continue
                kept_ext.append(e_item)
            hist_pre["external_published_nights"] = kept_ext
            hist_pre["replaced_assignment_ids"] = sorted(pre_replaced)

    # R4-A P0-1 & P0-3: Inject historical published nights (and collect unverified ones)
    # for external supporters (via published_support_staff_night_audit) and day-only local
    # float-out staff so 48h interval, monthly night cap, and consecutive night max hold!
    extra_unverified: list[dict[str, Any]] = []
    if (
        conn is not None
        and ward_id is not None
        and all_night_codes
        and (has_night_interval or has_monthly_night_max or has_consec_night_max)
    ):
        hist_obj = payload.setdefault("history", {})
        ext_hist_list: list[dict[str, Any]] = list(hist_obj.get("external_published_nights") or [])
        tail_list: list[dict[str, Any]] = list(hist_obj.get("tail") or [])
        replaced_set = {str(x) for x in (hist_obj.get("replaced_assignment_ids") or ())}
        seen_ext_aids = {(str(e["staff_id"]), str(e["assignment_id"])) for e in ext_hist_list}
        tail_index: dict[tuple[str, str], int] = {
            (str(t["staff_id"]), str(t["date"])): i for i, t in enumerate(tail_list)
        }
        night_code_set = night_code_set_all

        def _upsert_night_tail(staff_key: str, day_iso: str, shift_code_str: str) -> None:
            tail_code = shift_code_str if shift_code_str in night_code_set else all_night_codes[0]
            tkey = (staff_key, day_iso)
            existing_i = tail_index.get(tkey)
            if existing_i is not None:
                if str(tail_list[existing_i]["shift_code"]) in night_code_set:
                    return
                tail_list[existing_i] = {
                    "staff_id": staff_key,
                    "date": day_iso,
                    "shift_code": tail_code,
                }
                return
            tail_index[tkey] = len(tail_list)
            tail_list.append({"staff_id": staff_key, "date": day_iso, "shift_code": tail_code})

        range_start, range_end = _night_audit_window(
            problem.horizon.start, problem.horizon.end, night_interval_hours
        )
        hist_first = problem.horizon.start - timedelta(days=MAX_HISTORY_DAYS)

        if all_ext_ids:
            current_period_ids = {
                str(r["id"])
                for r in conn.execute(
                    "SELECT id FROM schedule_period "
                    "WHERE ward_id = %s AND start_date = %s AND end_date = %s",
                    (ward_id, problem.horizon.start, problem.horizon.end),
                ).fetchall()
            }
            sup_rows = conn.execute(
                """
                SELECT staff_id, home_ward_id, staff_code, assignment_id, work_date, shift_code,
                       slot, segments, service_scope_id, source_ward_id, source_period_id,
                       source_version, night_status
                  FROM published_support_staff_night_audit(%s, %s, %s)
                """,
                (ward_id, range_start, range_end),
            ).fetchall()
            for srow in sup_rows:
                eid = ext_id_by_staff_id.get(str(srow["staff_id"])) or ext_id_by_ward_code.get(
                    (str(srow["home_ward_id"]), str(srow["staff_code"]))
                )
                if eid is None:
                    continue
                wday: date = srow["work_date"]
                scope_id_str = (
                    str(srow["service_scope_id"]) if srow["service_scope_id"] is not None else ""
                )
                src_wid_str = (
                    str(srow["source_ward_id"]) if srow["source_ward_id"] is not None else ""
                )
                src_pid_str = (
                    str(srow["source_period_id"]) if srow["source_period_id"] is not None else ""
                )
                aid = str(srow["assignment_id"])
                if aid in replaced_set:
                    continue
                # R7-A Item 1: For rows published by THIS ward, skip ONLY when the row belongs
                # to the exact period being replaced (never blindly by horizon dates).
                if src_wid_str == ward_str and src_pid_str and src_pid_str in current_period_ids:
                    replaced_set.add(aid)
                    continue
                status = str(srow.get("night_status") or "true")
                if status == "unknown":
                    extra_unverified.append(
                        {
                            "assignment_id": aid,
                            "staff_id": ext_raw_code_by_id.get(eid, str(srow["staff_code"])),
                            "date": wday.isoformat(),
                            "shift_code": str(srow["shift_code"]),
                            "slot": str(srow["slot"] or "primary"),
                            "source_ward_id": src_wid_str or None,
                            "source_period_id": src_pid_str or None,
                            "source_version": int(srow["source_version"] or 1),
                        }
                    )
                    continue
                slot_str = str(srow["slot"] or "primary")
                # R7-A Item 1: For rows published by ANOTHER ward (e.g. Home Ward A published
                # first), skip ONLY when proven to be the exact mirror (staff, slot='primary',
                # scope==ward_str, date, shift_code, non-empty identical segments incl day_offset,
                # candidate eval_roster shift in night_code_set_all).
                if src_wid_str != ward_str and _is_incoming_ext_published_mirror(
                    eid,
                    wday,
                    slot_str,
                    scope_id_str,
                    str(srow["shift_code"]),
                    srow["segments"],
                ):
                    replaced_set.add(aid)
                    continue
                if (eid, aid) in seen_ext_aids:
                    continue
                seen_ext_aids.add((eid, aid))
                entry: dict[str, Any] = {
                    "assignment_id": aid,
                    "staff_id": eid,
                    "date": wday.isoformat(),
                    "shift_code": str(srow["shift_code"]),
                    "slot": slot_str,
                    "segments": _normalize_audit_segments(srow["segments"]),
                    "source_version": int(srow["source_version"] or 1),
                }
                if srow["source_ward_id"] is not None:
                    entry["source_ward_id"] = src_wid_str
                if srow["source_period_id"] is not None:
                    entry["source_period_id"] = src_pid_str
                ext_hist_list.append(entry)
                if slot_str == "primary" and hist_first <= wday < problem.horizon.start:
                    _upsert_night_tail(eid, wday.isoformat(), str(srow["shift_code"]))

        if float_out_keys:
            loc_rows = conn.execute(
                """
                SELECT staff_code, assignment_id, work_date, shift_code, slot, segments,
                       source_ward_id, source_period_id, source_version, night_status
                  FROM published_external_night_audit(%s, %s, %s)
                """,
                (ward_id, range_start, range_end),
            ).fetchall()
            local_id_set = set(local_ids)
            for lrow in loc_rows:
                scode = str(lrow["staff_code"])
                if scode not in local_id_set:
                    continue
                aid = str(lrow["assignment_id"])
                if aid in replaced_set:
                    continue
                wday = lrow["work_date"]
                status = str(lrow.get("night_status") or "true")
                if status == "unknown":
                    extra_unverified.append(
                        {
                            "assignment_id": aid,
                            "staff_id": scode,
                            "date": wday.isoformat(),
                            "shift_code": str(lrow["shift_code"]),
                            "slot": str(lrow["slot"] or "primary"),
                            "source_ward_id": (
                                str(lrow["source_ward_id"])
                                if lrow["source_ward_id"] is not None
                                else None
                            ),
                            "source_period_id": (
                                str(lrow["source_period_id"])
                                if lrow["source_period_id"] is not None
                                else None
                            ),
                            "source_version": int(lrow["source_version"] or 1),
                        }
                    )
                    continue
                slot_str = str(lrow["slot"] or "primary")
                l_src_wid = (
                    str(lrow["source_ward_id"]) if lrow["source_ward_id"] is not None else ""
                )
                if _is_float_out_published_mirror(
                    scode, wday, slot_str, l_src_wid, str(lrow["shift_code"]), lrow["segments"]
                ):
                    replaced_set.add(aid)
                    continue
                if (scode, aid) not in seen_ext_aids:
                    seen_ext_aids.add((scode, aid))
                    l_entry: dict[str, Any] = {
                        "assignment_id": aid,
                        "staff_id": scode,
                        "date": wday.isoformat(),
                        "shift_code": str(lrow["shift_code"]),
                        "slot": slot_str,
                        "segments": _normalize_audit_segments(lrow["segments"]),
                        "source_version": int(lrow["source_version"] or 1),
                    }
                    if lrow["source_ward_id"] is not None:
                        l_entry["source_ward_id"] = l_src_wid
                    if lrow["source_period_id"] is not None:
                        l_entry["source_period_id"] = str(lrow["source_period_id"])
                    ext_hist_list.append(l_entry)
                if slot_str == "primary" and hist_first <= wday < problem.horizon.start:
                    _upsert_night_tail(scode, wday.isoformat(), str(lrow["shift_code"]))

        hist_obj["external_published_nights"] = ext_hist_list
        if replaced_set:
            hist_obj["replaced_assignment_ids"] = sorted(replaced_set)
        if tail_list:
            hist_obj["tail"] = tail_list

    _remap_rules_for_shift_aliases(payload, alias_meta, existing_shifts_by_code)

    eval_oncall: list[OncallAssignment] = []
    for oc in oncall:
        oc_ov = oncall_shift_override.get((oc.staff_id, oc.date, oc.slot, oc.shift_code))
        if oc_ov is not None:
            eval_oncall.append(oc.model_copy(update={"shift_code": oc_ov}))
        else:
            eval_oncall.append(oc)
    if oncall_shift_override and payload.get("oncall_fixed"):
        for ocfx in payload["oncall_fixed"]:
            oc_day = date.fromisoformat(str(ocfx["date"]))
            oc_ov = oncall_shift_override.get(
                (str(ocfx["staff_id"]), oc_day, str(ocfx["slot"]), str(ocfx["shift_code"]))
            )
            if oc_ov is not None:
                ocfx["shift_code"] = oc_ov

    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    ev = evaluate_schedule(
        parsed.problem,
        eval_roster,
        oncall_assignments=tuple(eval_oncall),
        ward_assignments=ward_assignments,
    )
    return (
        parsed.problem,
        eval_roster,
        tuple(eval_oncall),
        ward_assignments,
        ev,
        {tcode: orig for tcode, (orig, _n, is_new) in alias_meta.items() if not is_new},
        extra_labels,
        extra_unverified,
    )


def _problem_night_interval_hours(problem: ValidatedProblem) -> int | None:
    """Return max min_interval_hours if the problem has night governance / external-night rules."""
    needed = False
    max_hours = 48
    for rule in problem.rules:
        if rule.id in _NIGHT_GOV_RULE_IDS:
            needed = True
        params = rule.params or {}
        if rule.template == "T06" and bool(params.get("include_external_published_nights")):
            needed = True
        elif rule.template == "T05" and str(params.get("kind") or "") == "min_shift_interval":
            needed = True
            raw_h = params.get("min_interval_hours")
            if isinstance(raw_h, int | float) and raw_h > max_hours:
                max_hours = int(raw_h)
    return max_hours if needed else None


def _night_governance_rule_ids(problem: ValidatedProblem) -> set[str]:
    """Return IDs of hard night-governance rules (interval / monthly cap / consecutive max)."""
    out: set[str] = set()
    night_codes = {
        s.code for s in problem.shift_types if bool(s.is_night) or "night" in (s.tags or ())
    }
    for rule in problem.rules:
        if rule.priority != "hard":
            continue
        rid = str(rule.id)
        params = rule.params or {}
        if (
            _classify_system_gov_rule({"id": rid, "template": rule.template, "params": params})
            == "night"
        ):
            out.add(rid)
            continue
        if (rule.template == "T05" and str(params.get("kind") or "") == "min_shift_interval") or (
            rule.template == "T06" and bool(params.get("include_external_published_nights"))
        ):
            out.add(rid)
        elif rule.template == "T07" and night_codes:
            shifts_sel = params.get("shifts")
            if isinstance(shifts_sel, Mapping):
                codes = shifts_sel.get("codes")
                if isinstance(codes, list) and any(str(c) in night_codes for c in codes):
                    out.add(rid)
    return out


def _hard_violation_multiset(evaluation: Any) -> dict[tuple[str, str, tuple[str, ...]], int]:
    """Count hard violations at (staff_id, rule_id, sorted_dates) granularity, excluding
    HISTORICAL_NIGHT_STATUS_UNVERIFIED itself."""
    counts: dict[tuple[str, str, tuple[str, ...]], int] = {}
    for v in evaluation.violations:
        rid = str(v.rule_id)
        if rid == HISTORICAL_NIGHT_UNVERIFIED_RULE_ID:
            continue
        sid = str(v.staff_id) if v.staff_id is not None else ""
        v_dates = tuple(sorted(d.isoformat() for d in (v.dates or ())))
        key = (sid, rid, v_dates)
        counts[key] = counts.get(key, 0) + 1
    return counts


def evaluate_roster_snapshot(
    problem: ValidatedProblem,
    roster: Mapping[tuple[str, date], str],
    assignments: Sequence[Mapping[str, Any]] | None = None,
    *,
    ward_id: Any = None,
    conn: Conn | None = None,
    _check_unknown_counterfactual: bool = True,
) -> RosterEvaluation:
    """Shared engine evaluation pipeline used by BOTH ``validation`` and ``quality_report``."""
    non_primary = [a for a in (assignments or ()) if a.get("slot") != "primary"]
    cross_ward = _has_cross_ward_support(assignments, ward_id)
    seasonal_orig_day_map, seasonal_alias_to_orig = _seasonal_maps(problem)
    alias_display: dict[str, str] = dict(seasonal_alias_to_orig)
    extra_labels: dict[str, str] = {}
    extra_unverified: list[dict[str, Any]] = []

    eval_roster_base: dict[tuple[str, date], str] = (
        {(s, d): seasonal_orig_day_map.get((code, d), code) for (s, d), code in roster.items()}
        if seasonal_orig_day_map
        else dict(roster)
    )

    eval_problem = problem
    eval_roster = eval_roster_base
    eval_oncall: tuple[OncallAssignment, ...] = ()
    eval_wards: dict[tuple[str, date], str] | None = None

    if non_primary or cross_ward:
        base_problem = _with_oncall_only_shift(problem) if non_primary else problem
        working_roster = dict(eval_roster_base)
        oncall: list[OncallAssignment] = []
        for item in non_primary:
            staff_id = str(item["staff"])
            raw_day = item["date"]
            day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
            slot = cast(OncallSlot, str(item["slot"]))
            raw_code = str(item["shift_code"])
            shift_code = seasonal_orig_day_map.get((raw_code, day), raw_code)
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
                    segments=_parse_engine_segments(item.get("segments")),
                )
            )
            if not working_roster.get((staff_id, day)):
                working_roster[(staff_id, day)] = ONCALL_ONLY_CODE
        if cross_ward and assignments is not None:
            (
                eval_problem,
                eval_roster,
                eval_oncall,
                eval_wards,
                evaluation,
                cw_aliases,
                extra_labels,
                extra_unverified,
            ) = _evaluate_with_cross_ward_support(
                base_problem,
                working_roster,
                assignments,
                ward_id,
                oncall,
                conn=conn,
                seasonal_orig_day_map=seasonal_orig_day_map,
            )
            alias_display.update(cw_aliases)
        else:
            frozen_res = (
                _evaluate_with_frozen_local_shifts(
                    base_problem,
                    working_roster,
                    assignments,
                    oncall,
                    ward_id=ward_id,
                    conn=conn,
                    seasonal_orig_day_map=seasonal_orig_day_map,
                )
                if assignments is not None
                else None
            )
            if frozen_res is not None:
                (
                    eval_problem,
                    eval_roster,
                    eval_oncall,
                    evaluation,
                    fz_aliases,
                    fz_labels,
                ) = frozen_res
                alias_display.update(fz_aliases)
                extra_labels.update(fz_labels)
            else:
                eval_problem = base_problem
                eval_roster = working_roster
                eval_oncall = tuple(oncall)
                evaluation = evaluate_schedule(
                    eval_problem, eval_roster, oncall_assignments=eval_oncall
                )
    else:
        frozen_res = (
            _evaluate_with_frozen_local_shifts(
                problem,
                eval_roster_base,
                assignments,
                [],
                ward_id=ward_id,
                conn=conn,
                seasonal_orig_day_map=seasonal_orig_day_map,
            )
            if assignments is not None
            else None
        )
        if frozen_res is not None:
            (
                eval_problem,
                eval_roster,
                eval_oncall,
                evaluation,
                fz_aliases,
                fz_labels,
            ) = frozen_res
            alias_display.update(fz_aliases)
            extra_labels.update(fz_labels)
        else:
            evaluation = evaluate(problem, eval_roster_base)

    # R5-A P0-4 & R7-A Item 2: Same-week counterfactual check for in-period night_status='unknown'
    # assignments across ALL hard rules (T03 pregnancy/lactation, T03 independent-duty, user custom
    # night-selector rules, AND 48h interval / consecutive max / monthly cap). Unrelated swaps for
    # OTHER nurses succeed; any unknown shift whose is_night=True counterfactual introduces a new
    # hard violation at (staff, rule_id, dates) granularity fails closed.
    if _check_unknown_counterfactual and assignments:
        shift_state_by_code = {st.code: st.state for st in problem.shift_types}
        in_period_unknown = [
            item
            for item in assignments
            if item.get("night_status") == "unknown"
            and (
                bool(item.get("segments"))
                or shift_state_by_code.get(str(item.get("shift_code") or ""), "work") == "work"
            )
        ]
        if in_period_unknown:

            def _eval_cf(flipped_ids: set[int]) -> dict[tuple[str, str, tuple[str, ...]], int]:
                cf_assigns: list[dict[str, Any]] = []
                for item in assignments:
                    if id(item) in flipped_ids:
                        cloned = {k: v for k, v in item.items() if k != "night_status"}
                        cloned["is_night"] = True
                        cf_assigns.append(cloned)
                    else:
                        cf_assigns.append(dict(item))
                cf_ev = evaluate_roster_snapshot(
                    problem,
                    roster,
                    cf_assigns,
                    ward_id=ward_id,
                    conn=conn,
                    _check_unknown_counterfactual=False,
                )
                return _hard_violation_multiset(cf_ev.evaluation)

            all_unknown_ids = {id(item) for item in in_period_unknown}
            base_hard = _hard_violation_multiset(evaluation)
            cf_hard = _eval_cf(all_unknown_ids)
            new_hard_keys = {k for k, cnt in cf_hard.items() if cnt > base_hard.get(k, 0)}
            if new_hard_keys:
                breached_staff = {sid for sid, _rid, _ds in new_hard_keys if sid}
                has_global_breach = any(not sid for sid, _rid, _ds in new_hard_keys)
                breached_global_dates = {
                    d for sid, _rid, ds in new_hard_keys if not sid for d in ds
                }
                breached_global_any = any(not sid and not ds for sid, _rid, ds in new_hard_keys)

                def _uitem_date(uitem: Mapping[str, Any]) -> str:
                    raw_d = uitem.get("date")
                    return raw_d.isoformat() if isinstance(raw_d, date) else str(raw_d or "")

                def _emit_unverified(uitem: Mapping[str, Any]) -> dict[str, Any]:
                    u_staff = str(uitem.get("staff") or "")
                    u_date = _uitem_date(uitem)
                    return {
                        "assignment_id": str(
                            uitem.get("assignment_id")
                            or f"inperiod:{u_staff}:{u_date}:{uitem.get('slot', 'primary')}"
                        ),
                        "staff_id": u_staff,
                        "date": u_date,
                        "shift_code": str(uitem.get("shift_code") or ""),
                        "slot": str(uitem.get("slot") or "primary"),
                    }

                staff_groups: dict[tuple[bool, str], list[Mapping[str, Any]]] = {}
                global_candidates: list[Mapping[str, Any]] = []
                for uitem in in_period_unknown:
                    u_is_ext = bool(uitem.get("is_external_support"))
                    u_staff = str(uitem.get("staff") or "")
                    u_date = _uitem_date(uitem)
                    staff_hit = (
                        any(sid.endswith(f"_{u_staff}") for sid in breached_staff)
                        if u_is_ext
                        else (u_staff in breached_staff)
                    )
                    global_hit = has_global_breach and (
                        breached_global_any or u_date in breached_global_dates
                    )
                    if staff_hit:
                        staff_groups.setdefault((u_is_ext, u_staff), []).append(uitem)
                    if global_hit:
                        global_candidates.append(uitem)

                emitted_ids: set[int] = set()

                def _item_attributed(uitem: Mapping[str, Any]) -> bool:
                    solo_hard = _eval_cf({id(uitem)})
                    if any(cnt > base_hard.get(k, 0) for k, cnt in solo_hard.items()):
                        return True
                    without_hard = _eval_cf(all_unknown_ids - {id(uitem)})
                    return any(without_hard.get(k, 0) < cf_hard[k] for k in new_hard_keys)

                # R8-A P0-1: Group by (u_is_ext, u_staff); if per-item attribution returns 0 items
                # for a breached staff group (e.g. 3 unknowns under cap=1 where removing any 1
                # leaves 2 > 1 with the exact same 1 violation), FAIL CLOSED by emitting ALL
                # in-period unknowns for that breached staff group.
                for _gkey, group_items in staff_groups.items():
                    if len(group_items) == 1:
                        matched_group = list(group_items)
                    else:
                        matched_group = [uitem for uitem in group_items if _item_attributed(uitem)]
                        if not matched_group:
                            matched_group = list(group_items)
                    for uitem in matched_group:
                        if id(uitem) not in emitted_ids:
                            emitted_ids.add(id(uitem))
                            extra_unverified.append(_emit_unverified(uitem))

                if has_global_breach:
                    g_pool = global_candidates if global_candidates else list(in_period_unknown)
                    if not any(id(u) in emitted_ids for u in g_pool):
                        if len(g_pool) == 1:
                            matched_global = list(g_pool)
                        else:
                            matched_global = [u for u in g_pool if _item_attributed(u)]
                            if not matched_global:
                                matched_global = list(g_pool)
                        for uitem in matched_global:
                            if id(uitem) not in emitted_ids:
                                emitted_ids.add(id(uitem))
                                extra_unverified.append(_emit_unverified(uitem))

                if not emitted_ids:
                    for uitem in in_period_unknown:
                        emitted_ids.add(id(uitem))
                        extra_unverified.append(_emit_unverified(uitem))

    return RosterEvaluation(
        problem=eval_problem,
        roster=eval_roster,
        oncall=eval_oncall,
        ward_assignments=eval_wards,
        evaluation=evaluation,
        alias_display=alias_display,
        seasonal_alias_to_orig=seasonal_alias_to_orig,
        extra_labels=extra_labels,
        unverified_historical_nights=tuple(extra_unverified),
    )


def collect_unverified_historical_night_violations(
    problem: ValidatedProblem,
    eval_problem: ValidatedProblem,
    *,
    extra_unverified: Sequence[Mapping[str, Any]] = (),
    ward_id: Any = None,
    conn: Conn | None = None,
    unverified_historical_nights: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Collect deduplicated fail-closed violation dicts for unverified historical nights."""
    unverified_items: list[Mapping[str, Any]] = []
    if unverified_historical_nights is not None:
        unverified_items.extend(unverified_historical_nights)
    elif conn is not None and ward_id is not None:
        interval_hours = _problem_night_interval_hours(eval_problem)
        if interval_hours is not None:
            range_start, range_end = _night_audit_window(
                problem.horizon.start, problem.horizon.end, interval_hours
            )
            replaced_aids = {str(x) for x in problem.model.history.replaced_assignment_ids}
            local_codes = {m.id for m in problem.staff}
            audit_rows = conn.execute(
                """
                SELECT staff_code, assignment_id, work_date, shift_code, slot,
                       source_ward_id, source_period_id, source_version, night_status
                  FROM published_external_night_audit(%s, %s, %s)
                 WHERE night_status = 'unknown'
                """,
                (ward_id, range_start, range_end),
            ).fetchall()
            for arow in audit_rows:
                scode = str(arow["staff_code"])
                aid = str(arow["assignment_id"])
                if scode not in local_codes or aid in replaced_aids:
                    continue
                unverified_items.append(
                    {
                        "assignment_id": aid,
                        "staff_id": scode,
                        "date": arow["work_date"].isoformat(),
                        "shift_code": str(arow["shift_code"]),
                        "slot": str(arow["slot"] or "primary"),
                    }
                )
    unverified_items.extend(extra_unverified)

    seen_unv: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for u in unverified_items:
        u_staff = str(u.get("staff_id") or "")
        u_aid = str(u.get("assignment_id") or "")
        u_key = (u_staff, u_aid)
        if u_key in seen_unv:
            continue
        seen_unv.add(u_key)
        u_date = str(u.get("date") or "")
        u_code = str(u.get("shift_code") or "")
        out.append(
            {
                "rule_id": HISTORICAL_NIGHT_UNVERIFIED_RULE_ID,
                "label": HISTORICAL_NIGHT_UNVERIFIED_LABEL,
                "staff": u_staff or None,
                "dates": [u_date] if u_date else [],
                "shift_codes": [u_code] if u_code else [],
                "message": (
                    f"{HISTORICAL_NIGHT_UNVERIFIED_LABEL}：历史已发布班次 {u_code}（{u_date}）"
                    "缺少可判定的夜班标记，无法校验夜班间隔与自然月夜班上限"
                ),
                "amount": 1,
            }
        )
    return out


def validation(
    problem: ValidatedProblem,
    roster: Mapping[tuple[str, date], str],
    assignments: Sequence[Mapping[str, Any]] | None = None,
    *,
    ward_id: Any = None,
    conn: Conn | None = None,
    unverified_historical_nights: Sequence[Mapping[str, Any]] | None = None,
) -> dict:
    """Hard violations with per-cell and per-day marks; soft measures (S08 AC-01, S28-Q4).

    Also each work shift's head count per day and each person's nights and paid
    minutes, taken from the quality report's own figures (S24 AC-01, AC-02).
    """
    snap_eval = evaluate_roster_snapshot(
        problem,
        roster,
        assignments,
        ward_id=ward_id,
        conn=conn,
    )
    evaluation = snap_eval.evaluation
    alias_display = snap_eval.alias_display
    seasonal_alias_to_orig = snap_eval.seasonal_alias_to_orig
    extra_labels = snap_eval.extra_labels

    # R4-A P0-3: Fail closed when any historical published assignment in the 48h lookback or
    # natural-month window has unverified/unknown night status.
    unverified_violations = collect_unverified_historical_night_violations(
        problem,
        snap_eval.problem,
        extra_unverified=snap_eval.unverified_historical_nights,
        ward_id=ward_id,
        conn=conn,
        unverified_historical_nights=unverified_historical_nights,
    )

    labels = (
        rule_labels(problem)
        | extra_labels
        | {
            HISTORICAL_NIGHT_UNVERIFIED_RULE_ID: HISTORICAL_NIGHT_UNVERIFIED_LABEL,
        }
    )
    horizon = (problem.horizon.start, problem.horizon.end)
    cell_marks: dict[str, dict[str, list[str]]] = {}
    day_marks: dict[str, list[str]] = {}
    out = []
    for v in evaluation.violations:
        label = str(labels.get(v.rule_id, v.rule_id))
        v_dict = violation_out(v, alias_to_orig=seasonal_alias_to_orig) | {"label": label}
        if alias_display:
            for field in ("shift_codes", "shifts"):
                raw_vals = v_dict.get(field)
                if isinstance(raw_vals, list):
                    resolved_shifts: list[str] = []
                    for s in raw_vals:
                        s_str = str(s)
                        mapped = alias_display.get(s_str, s_str)
                        mapped = seasonal_alias_to_orig.get(mapped, mapped)
                        if mapped not in resolved_shifts:
                            resolved_shifts.append(mapped)
                    v_dict[field] = resolved_shifts
        out.append(v_dict)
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

    unverified_count = len(unverified_violations)
    for uv in unverified_violations:
        out.append(uv)
        u_staff = uv.get("staff")
        if u_staff:
            target = cell_marks.setdefault(str(u_staff), {}).setdefault(
                problem.horizon.start.isoformat(), []
            )
            if HISTORICAL_NIGHT_UNVERIFIED_LABEL not in target:
                target.append(HISTORICAL_NIGHT_UNVERIFIED_LABEL)

    soft = {r.id: evaluation.measures.get(r.id, 0) for r in problem.rules if r.priority != "hard"}
    index = ProblemIndex.build(problem)
    staff = [m.id for m in problem.staff]
    work = sorted(c for c in index.work_codes if c not in seasonal_alias_to_orig)
    day_counts = {
        day.isoformat(): {
            code: sum(1 for s in staff if roster.get((s, day)) == code) for code in work
        }
        for day in horizon_dates(problem.horizon)
    }
    # A draft may hold codes that are not shift types (flagged above); they add nothing.
    eval_index = ProblemIndex.build(snap_eval.problem)
    eval_known = {key: code for key, code in snap_eval.roster.items() if code in eval_index.shifts}
    totals = {
        sid: {"nights": s["nights"], "paid_minutes": s["paid_minutes"]}
        for sid, s in staff_stats(
            snap_eval.problem,
            eval_known,
            eval_index,
            alias_to_orig=alias_display,
            staff_ids=staff,
        ).items()
    }
    return {
        "hard_violations": len(evaluation.violations) + unverified_count,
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
    set_safe_cell(
        ws,
        "A1",
        f"{ward_name} {dates[0].isoformat()} 至 {dates[-1].isoformat()} 排班表（{status}）",
    )
    ws["A1"].font = Font(bold=True, size=14, color="C00000" if draft else "000000")
    header = ["姓名", "代号"] + [f"{d.month}/{d.day} {WEEKDAYS[d.weekday()]}" for d in dates]
    append_safe_row(ws, header)
    weekend_fill = PatternFill("solid", fgColor="FFF7E6")
    for col, d in enumerate(dates, start=3):
        cell = ws.cell(row=2, column=col)
        cell.font = Font(bold=True, color="C00000" if d in holidays else "000000")
        if d.weekday() >= 5 or d in holidays:
            cell.fill = weekend_fill
        ws.column_dimensions[get_column_letter(col)].width = 7
    for staff in sorted(cells):
        row = append_safe_row(ws, [names.get(staff, staff), staff, *cells[staff]])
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
