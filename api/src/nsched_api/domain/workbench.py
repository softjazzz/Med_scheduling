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
from nsched_engine.problem.models import OncallAssignment, OncallSlot, Segment
from nsched_engine.problem.validate import ValidatedProblem, parse_problem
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
    violation_out,
)
from nsched_api.domain.rule_governance import resolve_effective_governance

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
) -> dict[str, Any]:
    """Evaluate all candidate primary & oncall shifts for one (staff, date) cell (S31 AC-06)."""
    t0 = time.perf_counter()
    labels = rule_labels(problem)
    seasonal_orig_day_map, seasonal_alias_to_orig = _seasonal_maps(problem)
    base_oncall = _to_oncall_assignments(assignments, seasonal_orig_day_map)
    has_oncall_shifts = any(
        s.slot in ("standby", "oncall_tier2", "oncall_tier3")
        for s in problem.shift_types
        if s.code != ONCALL_ONLY_CODE and s.code not in seasonal_alias_to_orig
    )
    eval_problem = (
        _with_oncall_only_shift(problem) if (base_oncall or has_oncall_shifts) else problem
    )

    base_eval_roster = map_roster_to_seasonal(roster, seasonal_orig_day_map)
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
        if shift.code == ONCALL_ONLY_CODE or shift.code in seasonal_alias_to_orig:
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
    eff_is_night = bool(item_is_night) if isinstance(item_is_night, bool) else ex_is_night
    segs_diff = bool(it_segs) and it_segs != ex_segs
    night_diff = isinstance(item_is_night, bool) and eff_is_night != ex_is_night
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

    for rule in payload.get("rules", []):
        rid = str(rule.get("id") or "")
        if rid.startswith("season-"):
            continue
        tmpl = str(rule.get("template") or "")
        params = rule.get("params") or {}
        if rid.startswith("gov-restrict-"):
            gov_kind: str | None = "restrict"
        elif rid == "gov-independent-duty":
            gov_kind = "indep"
        elif rid in (
            "gov-night-interval",
            "gov-monthly-night-max",
            "gov-consecutive-night-max",
        ):
            gov_kind = "night"
        else:
            gov_kind = None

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


def _evaluate_with_frozen_local_shifts(
    problem: ValidatedProblem,
    roster: Mapping[tuple[str, date], str],
    assignments: Sequence[Mapping[str, Any]],
    oncall: list[OncallAssignment],
    *,
    seasonal_orig_day_map: Mapping[tuple[str, date], str] | None = None,
) -> tuple[Any, dict[str, str]] | None:
    """Revalidate local primary AND on-call shifts using their frozen segments/is_night/paid_minutes
    when any item differs from the current shift template (P1-10, R3-A Item 3)."""
    payload = problem.model.model_dump(mode="json")
    existing_shifts_by_code: dict[str, dict[str, Any]] = {
        str(s["code"]): s for s in payload["shift_types"]
    }
    existing_shift_codes = set(existing_shifts_by_code)
    variant_cache: dict[tuple[Any, ...], str] = {}
    alias_meta: dict[str, tuple[str, bool, bool]] = {}
    overrides: dict[tuple[str, date], str] = {}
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
                overrides[(staff_code, day)] = temp_code
            else:
                oncall_overrides[(staff_code, day, slot, base_code)] = temp_code

    if not overrides and not oncall_overrides:
        return None

    _remap_rules_for_shift_aliases(payload, alias_meta, existing_shifts_by_code)
    eval_roster = dict(roster)
    for (s, d), tcode in overrides.items():
        eval_roster[(s, d)] = tcode
    if overrides and payload.get("fixed"):
        for fx in payload["fixed"]:
            fx_day = date.fromisoformat(str(fx["date"]))
            ov = overrides.get((str(fx["staff_id"]), fx_day))
            if ov is not None:
                fx["shift_code"] = ov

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
    return ev, {tcode: orig for tcode, (orig, _n, is_new) in alias_meta.items() if not is_new}


def _evaluate_with_cross_ward_support(
    problem: ValidatedProblem,
    roster: Mapping[tuple[str, date], str],
    assignments: Sequence[Mapping[str, Any]],
    ward_id: Any,
    oncall: list[OncallAssignment],
    *,
    conn: Conn | None = None,
    seasonal_orig_day_map: Mapping[tuple[str, date], str] | None = None,
) -> tuple[Any, dict[str, str], dict[str, str]]:
    """S32-Q4 & P0-06/P1-07/P1-09/P1-10/R3-A single-ward revalidation: exclude float-out coverage,
    include external support using trusted DB staff attributes, active support grants, and
    pregnancy/lactation restriction windows, and enforce frozen segments & is_night across both
    primary and on-call shifts."""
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
    primary_shift_override: dict[tuple[str, date], str] = {}
    oncall_shift_override: dict[tuple[str, date, str, str], str] = {}
    variant_cache: dict[tuple[Any, ...], str] = {}
    alias_meta: dict[str, tuple[str, bool, bool]] = {}
    ext_primary: dict[tuple[str, ...], dict[date, str]] = {}
    ext_meta: dict[tuple[str, ...], dict[str, Any]] = {}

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
                float_out_keys[(staff_code, day)] = str(scope.get("id"))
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
            if temp_code is not None:
                primary_shift_override[(staff_code, day)] = temp_code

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
            mentor_cap = int(gov["effective"]["mentor_capacity"]["value"])
            preg_prohibition_enabled = bool(
                gov["effective"]["pregnancy_prohibition_enabled"]["value"]
            )
            indep_check_enabled = bool(gov["effective"]["independent_duty_check_enabled"]["value"])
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
    for (s, d), override_code in primary_shift_override.items():
        eval_roster[(s, d)] = override_code
    if primary_shift_override and payload.get("fixed"):
        for fx in payload["fixed"]:
            fx_day = date.fromisoformat(str(fx["date"]))
            ov = primary_shift_override.get((str(fx["staff_id"]), fx_day))
            if ov is not None:
                fx["shift_code"] = ov
    ward_assignments: dict[tuple[str, date], str] = {}
    for (s, d), code in eval_roster.items():
        if code in work_codes:
            ward_assignments[(s, d)] = "EXT_OUT" if (s, d) in float_out_keys else "CURRENT"

    all_days = horizon_dates(problem.horizon)
    local_set = set(local_ids)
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

    has_mentor_rule = False
    existing_rule_ids: set[str] = set()
    existing_restrict_staff: set[str] = set()
    has_indep_rule = False
    for rule in payload.get("rules", []):
        rid = str(rule.get("id") or "")
        existing_rule_ids.add(rid)
        tmpl = rule.get("template")
        params = rule.get("params") or {}
        if rid.startswith("gov-restrict-") and isinstance(params.get("staff"), dict):
            existing_restrict_staff.update(str(x) for x in (params["staff"].get("ids") or ()))
        if rid == "gov-independent-duty":
            has_indep_rule = True
        if tmpl == "T02":
            params["ward_id"] = "CURRENT"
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

    # R3-A Item 2: Enforce pregnancy/lactation & independent-duty bans for external supporters
    # AND for local staff from day-only wards floating out to night/high-risk shifts.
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
        for rrow in local_restriction_rows:
            scode = str(rrow["staff_code"])
            if scode not in local_ids or scode in existing_restrict_staff:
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
        ev,
        {tcode: orig for tcode, (orig, _n, is_new) in alias_meta.items() if not is_new},
        extra_labels,
    )


def validation(
    problem: ValidatedProblem,
    roster: Mapping[tuple[str, date], str],
    assignments: Sequence[Mapping[str, Any]] | None = None,
    *,
    ward_id: Any = None,
    conn: Conn | None = None,
) -> dict:
    """Hard violations with per-cell and per-day marks; soft measures (S08 AC-01, S28-Q4).

    Also each work shift's head count per day and each person's nights and paid
    minutes, taken from the quality report's own figures (S24 AC-01, AC-02).
    """
    non_primary = [a for a in (assignments or ()) if a.get("slot") != "primary"]
    cross_ward = _has_cross_ward_support(assignments, ward_id)
    seasonal_orig_day_map, seasonal_alias_to_orig = _seasonal_maps(problem)
    alias_display: dict[str, str] = dict(seasonal_alias_to_orig)
    extra_labels: dict[str, str] = {}

    eval_roster_base: dict[tuple[str, date], str] = (
        {(s, d): seasonal_orig_day_map.get((code, d), code) for (s, d), code in roster.items()}
        if seasonal_orig_day_map
        else dict(roster)
    )

    if non_primary or cross_ward:
        eval_problem = _with_oncall_only_shift(problem) if non_primary else problem
        eval_roster = dict(eval_roster_base)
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
            if not eval_roster.get((staff_id, day)):
                eval_roster[(staff_id, day)] = ONCALL_ONLY_CODE
        if cross_ward and assignments is not None:
            evaluation, cw_aliases, extra_labels = _evaluate_with_cross_ward_support(
                eval_problem,
                eval_roster,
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
                    eval_problem,
                    eval_roster,
                    assignments,
                    oncall,
                    seasonal_orig_day_map=seasonal_orig_day_map,
                )
                if assignments is not None
                else None
            )
            if frozen_res is not None:
                evaluation, fz_aliases = frozen_res
                alias_display.update(fz_aliases)
            else:
                evaluation = evaluate_schedule(
                    eval_problem, eval_roster, oncall_assignments=tuple(oncall)
                )
    else:
        frozen_res = (
            _evaluate_with_frozen_local_shifts(
                problem,
                eval_roster_base,
                assignments,
                [],
                seasonal_orig_day_map=seasonal_orig_day_map,
            )
            if assignments is not None
            else None
        )
        if frozen_res is not None:
            evaluation, fz_aliases = frozen_res
            alias_display.update(fz_aliases)
        else:
            evaluation = evaluate(problem, eval_roster_base)
    labels = rule_labels(problem) | extra_labels
    horizon = (problem.horizon.start, problem.horizon.end)
    cell_marks: dict[str, dict[str, list[str]]] = {}
    day_marks: dict[str, list[str]] = {}
    out = []
    for v in evaluation.violations:
        label = labels.get(v.rule_id, v.rule_id)
        v_dict = violation_out(v, alias_to_orig=seasonal_alias_to_orig) | {"label": label}
        if alias_display:
            for field in ("shift_codes", "shifts"):
                if v_dict.get(field):
                    resolved_shifts: list[str] = []
                    for s in v_dict[field]:
                        mapped = alias_display.get(s, s)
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
