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

from nsched_api.db import Conn
from nsched_api.domain.config import NON_COVERAGE_LABELS, load_staff
from nsched_api.domain.diagnosis import STRUCTURAL_REASONS
from nsched_api.domain.excel_safe import append_safe_row, set_safe_cell
from nsched_api.domain.quality import staff_stats, violation_out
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


def _override_primary_shift_if_needed(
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
) -> str | None:
    """Inject or isolate a primary shift definition when frozen attributes differ from template.

    Returns the effective shift code for ``eval_roster`` if overridden/injected, else ``None``.
    """
    shift_code = str(item["shift_code"])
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
        eff_state = "work" if (segs or eff_is_night or int(raw_pm or 0) > 0) else "rest"
        eff_segs = segs or (
            [{"start": "08:00", "end": "16:00", "day_offset": 0}] if eff_state == "work" else []
        )
        new_st: dict[str, Any] = {
            "code": shift_code,
            "display_name": shift_code,
            "state": eff_state,
            "segments": eff_segs,
            "paid_minutes": int(raw_pm or 0),
            "tags": ["night"] if eff_is_night else [],
        }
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
    ex_is_night = "night" in ex_tags
    eff_is_night = bool(item_is_night) if isinstance(item_is_night, bool) else ex_is_night
    segs_diff = bool(it_segs) and it_segs != ex_segs
    night_diff = isinstance(item_is_night, bool) and eff_is_night != ex_is_night
    ex_paid = int(existing.get("paid_minutes") or 0)
    paid_min = int(raw_pm) if raw_pm is not None else ex_paid
    paid_diff = raw_pm is not None and paid_min != ex_paid

    if not (segs_diff or night_diff or paid_diff):
        return None

    vkey = (prefix, shift_code, tuple(it_segs), eff_is_night, paid_min)
    temp_code = variant_cache.get(vkey)
    if temp_code is None:
        seq = 1
        while True:
            cand = f"{prefix}{seq}.{shift_code}"[:16]
            if cand not in existing_shift_codes:
                temp_code = cand
                break
            seq += 1
        new_tags = [t for t in ex_tags if t != "night"]
        if eff_is_night:
            new_tags.append("night")
        eff_segs = segs or list(existing.get("segments") or [])
        eff_state = "work" if (eff_segs or eff_is_night) else str(existing.get("state") or "work")
        new_st = {
            "code": temp_code,
            "display_name": f"{shift_code}({label_suffix})",
            "state": eff_state,
            "segments": eff_segs,
            "paid_minutes": paid_min,
            "tags": sorted(set(new_tags)),
        }
        if preserve_local_fields:
            for field in ("site", "counts_as_work_day", "counts_as_rest_day"):
                if existing.get(field) is not None:
                    new_st[field] = existing[field]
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
) -> tuple[Any, dict[str, str]] | None:
    """Revalidate local primary shifts using their frozen segments/is_night/paid_minutes when any
    item differs from the current shift template (P1-10)."""
    payload = problem.model.model_dump(mode="json")
    existing_shifts_by_code: dict[str, dict[str, Any]] = {
        str(s["code"]): s for s in payload["shift_types"]
    }
    existing_shift_codes = set(existing_shifts_by_code)
    variant_cache: dict[tuple[Any, ...], str] = {}
    alias_meta: dict[str, tuple[str, bool, bool]] = {}
    overrides: dict[tuple[str, date], str] = {}

    for item in assignments:
        if item.get("slot") != "primary" or item.get("is_external_support"):
            continue
        raw_day = item["date"]
        day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
        staff_code = str(item["staff"])
        temp_code = _override_primary_shift_if_needed(
            item,
            existing_shift_codes=existing_shift_codes,
            existing_shifts_by_code=existing_shifts_by_code,
            payload=payload,
            variant_cache=variant_cache,
            alias_meta=alias_meta,
            prefix="FZ",
            label_suffix="冻结",
            preserve_local_fields=True,
        )
        if temp_code is not None:
            overrides[(staff_code, day)] = temp_code

    if not overrides:
        return None

    _remap_rules_for_shift_aliases(payload, alias_meta, existing_shifts_by_code)
    eval_roster = dict(roster)
    for (s, d), tcode in overrides.items():
        eval_roster[(s, d)] = tcode
    if payload.get("fixed"):
        for fx in payload["fixed"]:
            fx_day = date.fromisoformat(str(fx["date"]))
            ov = overrides.get((str(fx["staff_id"]), fx_day))
            if ov is not None:
                fx["shift_code"] = ov

    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    if oncall:
        ev = evaluate_schedule(parsed.problem, eval_roster, oncall_assignments=tuple(oncall))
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
) -> tuple[Any, dict[str, str]]:
    """S32-Q4 & P0-06/P1-07/P1-09/P1-10 single-ward revalidation: exclude float-out coverage,
    include external support using trusted DB staff attributes and active support grants, and
    enforce frozen segments & is_night across both float-out and local primary shifts."""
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
    variant_cache: dict[tuple[Any, ...], str] = {}
    alias_meta: dict[str, tuple[str, bool, bool]] = {}
    ext_primary: dict[tuple[str, ...], dict[date, str]] = {}
    ext_meta: dict[tuple[str, ...], dict[str, Any]] = {}

    for item in assignments:
        if item.get("slot") != "primary":
            continue
        raw_day = item["date"]
        day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
        staff_code = str(item["staff"])
        shift_code = str(item["shift_code"])
        if item.get("is_external_support"):
            if item.get("staff_id"):
                ext_key: tuple[str, ...] = ("id", str(item["staff_id"]))
            elif item.get("home_ward_id"):
                ext_key = ("ward_code", str(item["home_ward_id"]), staff_code)
            else:
                ext_key = ("code", staff_code)
            ext_override = _override_primary_shift_if_needed(
                item,
                existing_shift_codes=existing_shift_codes,
                existing_shifts_by_code=existing_shifts_by_code,
                payload=payload,
                variant_cache=variant_cache,
                alias_meta=alias_meta,
                prefix="FZ",
                label_suffix="冻结",
                preserve_local_fields=True,
            )
            ext_primary.setdefault(ext_key, {})[day] = ext_override or shift_code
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
                temp_code = _override_primary_shift_if_needed(
                    item,
                    existing_shift_codes=existing_shift_codes,
                    existing_shifts_by_code=existing_shifts_by_code,
                    payload=payload,
                    variant_cache=variant_cache,
                    alias_meta=alias_meta,
                    prefix="FO",
                    label_suffix="外派",
                    preserve_local_fields=False,
                )
            else:
                temp_code = _override_primary_shift_if_needed(
                    item,
                    existing_shift_codes=existing_shift_codes,
                    existing_shifts_by_code=existing_shifts_by_code,
                    payload=payload,
                    variant_cache=variant_cache,
                    alias_meta=alias_meta,
                    prefix="FZ",
                    label_suffix="冻结",
                    preserve_local_fields=True,
                )
            if temp_code is not None:
                primary_shift_override[(staff_code, day)] = temp_code

    # Load trusted external staff attributes & active support grants from DB when conn is available
    ext_profile_by_id: dict[str, dict[str, Any]] = {}
    ext_profile_by_ward_code: dict[tuple[str, str], dict[str, Any]] = {}
    active_float_out_grants: dict[str, set[str]] = {}
    local_mentor_codes: list[str] = []
    mentor_cap = 1
    if conn is not None and ward_id is not None:
        for r in conn.execute(
            "SELECT staff_id, home_ward_id, staff_code, labels, pools, "
            "mentor_qualified, archived_at, has_active_grant "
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
        wrow = conn.execute("SELECT tenant_id FROM ward WHERE id = %s", (ward_id,)).fetchone()
        if wrow is not None:
            gov = resolve_effective_governance(conn, wrow["tenant_id"], ward_id)
            mentor_cap = int(gov["effective"]["mentor_capacity"]["value"])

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

    for ext_idx, (ext_key, day_map) in enumerate(sorted(ext_primary.items())):
        meta = ext_meta[ext_key]
        raw_code = str(meta["staff_code"])
        ext_id = f"EXT_{ext_idx}_{raw_code}"[:64]
        while ext_id in local_set:
            ext_id = f"X{ext_id}"[:64]
        local_set.add(ext_id)

        labels: list[str] = []
        pools: list[str] = []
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
    for rule in payload.get("rules", []):
        tmpl = rule.get("template")
        params = rule.get("params") or {}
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

    if ext_intern_ids and not has_mentor_rule and work_codes:
        payload.setdefault("rules", []).append(
            {
                "id": "gov-mentor-capacity-ext",
                "template": "T08",
                "priority": "hard",
                "business_label": f"带教容量（1师最多带{mentor_cap}名实习生）",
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

    _remap_rules_for_shift_aliases(payload, alias_meta, existing_shifts_by_code)

    parsed = parse_problem(payload)
    assert parsed.problem is not None, parsed.issues
    ev = evaluate_schedule(
        parsed.problem,
        eval_roster,
        oncall_assignments=tuple(oncall),
        ward_assignments=ward_assignments,
    )
    return ev, {tcode: orig for tcode, (orig, _n, is_new) in alias_meta.items() if not is_new}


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
    alias_display: dict[str, str] = {}
    if non_primary or cross_ward:
        eval_problem = _with_oncall_only_shift(problem) if non_primary else problem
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
        if cross_ward and assignments is not None:
            evaluation, alias_display = _evaluate_with_cross_ward_support(
                eval_problem, eval_roster, assignments, ward_id, oncall, conn=conn
            )
        else:
            frozen_res = (
                _evaluate_with_frozen_local_shifts(eval_problem, eval_roster, assignments, oncall)
                if assignments is not None
                else None
            )
            if frozen_res is not None:
                evaluation, alias_display = frozen_res
            else:
                evaluation = evaluate_schedule(
                    eval_problem, eval_roster, oncall_assignments=tuple(oncall)
                )
    else:
        frozen_res = (
            _evaluate_with_frozen_local_shifts(problem, roster, assignments, [])
            if assignments is not None
            else None
        )
        if frozen_res is not None:
            evaluation, alias_display = frozen_res
        else:
            evaluation = evaluate(problem, roster)
    labels = rule_labels(problem)
    horizon = (problem.horizon.start, problem.horizon.end)
    cell_marks: dict[str, dict[str, list[str]]] = {}
    day_marks: dict[str, list[str]] = {}
    out = []
    for v in evaluation.violations:
        label = labels.get(v.rule_id, v.rule_id)
        v_dict = violation_out(v) | {"label": label}
        if alias_display and v_dict.get("shifts"):
            v_dict["shifts"] = [alias_display.get(s, s) for s in v_dict["shifts"]]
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
