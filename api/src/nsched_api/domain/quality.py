"""Quality report of a roster (PRD F3; S07 AC-17, AC-18).

Everything is computed from the roster cells with the engine's independent
checker and selectors; nothing is taken from the solver's own account. The same
report serves generated and manual versions. Only staff codes appear.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from nsched_engine.check import evaluate
from nsched_engine.check.checker import Violation
from nsched_engine.index import ProblemIndex
from nsched_engine.problem.models import OncallAssignment
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import (
    horizon_dates,
    resolve_coverage_shifts,
    resolve_dates,
    resolve_staff,
)
from nsched_engine.templates.params import (
    CoverageParams,
    EligibilityParams,
    PreferenceParams,
    WorkloadParams,
)

Roster = Mapping[tuple[str, date], str]
MAX_LOCATIONS = 200
SEASON_SYSTEM_RULE_PREFIX = "season-sys:"
GOV_SYSTEM_RULE_PREFIX = "gov-"
_SEASONAL_LABEL_PREFIX = "季节时段切换（"
_ONCALL_ONLY_CODE = "__ONCALL_ONLY__"


def _is_synthetic_seasonal_alias(orig: str, ecode: str) -> bool:
    """True iff ``ecode`` matches ``seasonal_shift_variants`` synthetic ``{orig}.{n}`` naming."""
    if ecode == orig:
        return False
    dot = ecode.rfind(".")
    if dot <= 0 or not ecode[dot + 1 :].isdigit():
        return False
    suffix = ecode[dot:]
    return ecode == f"{orig[: 16 - len(suffix)]}{suffix}"


def is_current_system_seasonal_rule(rule: Mapping[str, Any]) -> bool:
    """Return True ONLY for current system-generated seasonal rules (reserved ``season-sys:``).

    Used when building new snapshots so user custom rules matching legacy ``season-*`` IDs
    or labels are NEVER skipped during seasonal shift expansion.
    """
    return str(rule.get("id") or "").startswith(SEASON_SYSTEM_RULE_PREFIX)


def is_legacy_or_system_seasonal_rule(rule: Mapping[str, Any]) -> bool:
    """Return True for system-generated seasonal shift-gating T03 deny rules, including
    legacy pre-R4 frozen snapshots identified by their exact structural signature.

    Never matches user custom rules that happen to start with ``season-`` (e.g.
    ``season-night-ban``) when they lack the exact legacy signature.
    """
    if is_current_system_seasonal_rule(rule):
        return True
    rid = str(rule.get("id") or "")
    if not rid.startswith("season-"):
        return False
    if str(rule.get("template") or "") != "T03":
        return False
    label = str(rule.get("business_label") or "")
    if not (label.startswith(_SEASONAL_LABEL_PREFIX) and label.endswith("）")):
        return False
    params = rule.get("params") or {}
    if not isinstance(params, Mapping) or params.get("mode") != "deny":
        return False
    staff_sel = params.get("staff")
    if isinstance(staff_sel, Mapping) and any(
        staff_sel.get(k) for k in ("ids", "labels_any", "labels_all", "pools_any", "exclude_ids")
    ):
        return False
    shifts_sel = params.get("shifts")
    if not isinstance(shifts_sel, Mapping):
        return False
    codes = shifts_sel.get("codes")
    return (
        isinstance(codes, Sequence)
        and not isinstance(codes, str)
        and len(codes) == 1
        and bool(params.get("ranges"))
    )


def is_system_seasonal_rule(rule: Mapping[str, Any]) -> bool:
    """Backwards-compatible alias for ``is_legacy_or_system_seasonal_rule``."""
    return is_legacy_or_system_seasonal_rule(rule)


def system_seasonal_rule_indices(rules: Sequence[Mapping[str, Any]]) -> set[int]:
    """Return indices of genuine system seasonal gating rules in ``rules``.

    When modern ``season-sys:*`` rules exist, ONLY those are treated as system seasonal
    rules. Otherwise, legacy ``season-*`` rules are treated as system seasonal rules ONLY
    when an actual split alias (``ecode != orig``) exists for that ``orig`` shift code
    (matching ``seasonal_maps`` so non-seasonal wards never skip custom rules spoofing
    the legacy seasonal signature).
    """
    if any(is_current_system_seasonal_rule(r) for r in rules):
        return {idx for idx, r in enumerate(rules) if is_current_system_seasonal_rule(r)}
    legacy_candidates: list[tuple[int, str, str]] = []
    for idx, r in enumerate(rules):
        if not is_legacy_or_system_seasonal_rule(r):
            continue
        label = str(r.get("business_label") or "")
        if not (label.startswith(_SEASONAL_LABEL_PREFIX) and label.endswith("）")):
            continue
        orig = label[len(_SEASONAL_LABEL_PREFIX) : -1]
        codes = ((r.get("params") or {}).get("shifts") or {}).get("codes") or ()
        if isinstance(codes, Sequence) and not isinstance(codes, str) and len(codes) == 1:
            legacy_candidates.append((idx, orig, str(codes[0])))
    if not legacy_candidates:
        return set()
    by_orig: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for idx, orig, ecode in legacy_candidates:
        by_orig[orig].append((idx, ecode))
    valid_indices: set[int] = set()
    for orig, entries in by_orig.items():
        has_base = any(ecode == orig for _idx, ecode in entries)
        has_synth_alias = any(_is_synthetic_seasonal_alias(orig, ecode) for _idx, ecode in entries)
        if has_base and has_synth_alias:
            valid_indices.update(
                idx
                for idx, ecode in entries
                if ecode == orig or _is_synthetic_seasonal_alias(orig, ecode)
            )
    return valid_indices


def _unwrap_code(code: str, alias_to_orig: Mapping[str, str] | None) -> str:
    if not alias_to_orig:
        return code
    cur = code
    for _ in range(4):
        nxt = alias_to_orig.get(cur)
        if nxt is None or nxt == cur:
            break
        cur = nxt
    return cur


def seasonal_maps(
    problem: ValidatedProblem,
    *,
    allow_legacy: bool = True,
) -> tuple[dict[tuple[str, date], str], dict[str, str]]:
    """Extract (orig_code, day) -> seasonal_ecode and alias -> orig maps from seasonal rules.

    When ``allow_legacy=False`` (used for newly built snapshots such as ``jobs.write_result``),
    ONLY explicit ``season-sys:`` system rules are ever recognized. Even when ``allow_legacy=True``
    (reading pre-R4 frozen snapshots), legacy ``season-*`` rules are accepted ONLY when they form
    a genuine complementary ``orig`` + synthetic ``{orig}.{n}`` horizon partition with matching
    shift metadata (display_name, state, slot) so user custom rules carrying Chinese seasonal
    labels can never rewrite real shift codes.
    """
    orig_day_to_ecode: dict[tuple[str, date], str] = {}
    alias_to_orig: dict[str, str] = {}
    all_days = horizon_dates(problem.horizon)
    shift_by_code = {s.code: s for s in problem.shift_types}
    has_modern_sys = any(r.id.startswith(SEASON_SYSTEM_RULE_PREFIX) for r in problem.rules)
    legacy_candidates: list[tuple[str, str, Any]] = []
    for rule in problem.rules:
        if rule.template != "T03":
            continue
        is_new_sys = rule.id.startswith(SEASON_SYSTEM_RULE_PREFIX)
        if (has_modern_sys or not allow_legacy) and not is_new_sys:
            continue
        if not (is_new_sys or rule.id.startswith("season-")):
            continue
        params = problem.params.get(rule.id)
        if not isinstance(params, EligibilityParams) or params.mode != "deny":
            continue
        if not params.ranges or not params.shifts.codes:
            continue
        if not is_new_sys:
            st = params.staff
            if (
                st.ids is not None
                or st.labels_any is not None
                or st.labels_all is not None
                or st.pools_any is not None
                or st.exclude_ids
                or len(params.shifts.codes) != 1
            ):
                continue
        label = rule.business_label
        if not (label.startswith(_SEASONAL_LABEL_PREFIX) and label.endswith("）")):
            continue
        orig = label[len(_SEASONAL_LABEL_PREFIX) : -1]
        if is_new_sys:
            for ecode in params.shifts.codes:
                if ecode != orig:
                    alias_to_orig[ecode] = orig
                for day in all_days:
                    if not any(rng.contains(day) for rng in params.ranges):
                        orig_day_to_ecode[(orig, day)] = ecode
        else:
            ecode = next(iter(params.shifts.codes))
            orig_st = shift_by_code.get(orig)
            ecode_st = shift_by_code.get(ecode)
            if orig_st is None or ecode_st is None:
                continue
            if ecode != orig and not (
                _is_synthetic_seasonal_alias(orig, ecode)
                and ecode_st.display_name == orig_st.display_name
                and ecode_st.state == orig_st.state
                and ecode_st.slot == orig_st.slot
            ):
                continue
            legacy_candidates.append((orig, ecode, params.ranges))
    if legacy_candidates:
        by_orig: dict[str, list[tuple[str, Any]]] = defaultdict(list)
        for orig, ecode, ranges in legacy_candidates:
            by_orig[orig].append((ecode, ranges))
        all_days_set = set(all_days)
        for orig, entries in by_orig.items():
            has_base = any(ecode == orig for ecode, _ranges in entries)
            has_alias = any(ecode != orig for ecode, _ranges in entries)
            if not (has_base and has_alias):
                continue
            covered_days: set[date] = set()
            disjoint = True
            per_entry_allowed: list[tuple[str, set[date]]] = []
            for ecode, ranges in entries:
                allowed = {day for day in all_days if not any(rng.contains(day) for rng in ranges)}
                if not allowed or (covered_days & allowed):
                    disjoint = False
                    break
                covered_days |= allowed
                per_entry_allowed.append((ecode, allowed))
            if not disjoint or covered_days != all_days_set:
                continue
            for ecode, allowed in per_entry_allowed:
                if ecode != orig:
                    alias_to_orig[ecode] = orig
                for day in allowed:
                    orig_day_to_ecode[(orig, day)] = ecode
    return orig_day_to_ecode, alias_to_orig


def map_shift_for_day(
    code: str,
    day: date,
    orig_day_to_ecode: Mapping[tuple[str, date], str],
) -> str:
    return orig_day_to_ecode.get((code, day), code)


def map_roster_to_seasonal(
    roster: Mapping[tuple[str, date], str],
    orig_day_to_ecode: Mapping[tuple[str, date], str],
) -> dict[tuple[str, date], str]:
    if not orig_day_to_ecode:
        return dict(roster)
    return {(s, d): orig_day_to_ecode.get((code, d), code) for (s, d), code in roster.items()}


def unwrap_seasonal_codes(
    codes: Sequence[str],
    alias_to_orig: Mapping[str, str],
) -> list[str]:
    if not alias_to_orig:
        return list(codes)
    out: list[str] = []
    for code in codes:
        real = _unwrap_code(code, alias_to_orig)
        if real not in out:
            out.append(real)
    return out


def violation_out(
    v: Violation,
    alias_to_orig: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    shift_codes = (
        unwrap_seasonal_codes(v.shift_codes, alias_to_orig)
        if alias_to_orig
        else list(v.shift_codes)
    )
    return {
        "rule_id": v.rule_id,
        "staff": v.staff_id,
        "dates": [d.isoformat() for d in v.dates],
        "shift_codes": shift_codes,
        "message": v.message,
        "amount": v.amount,
    }


def _coverage(
    problem: ValidatedProblem,
    roster: Roster,
    alias_to_orig: Mapping[str, str] | None = None,
    *,
    oncall_assignments: Sequence[OncallAssignment] = (),
    ward_assignments: Mapping[tuple[str, date], str] | None = None,
) -> dict[str, Any]:
    index = ProblemIndex.build(problem)
    oncall_by_cell: dict[tuple[str, date], list[OncallAssignment]] = defaultdict(list)
    for oc in oncall_assignments:
        oncall_by_cell[(oc.staff_id, oc.date)].append(oc)
    ward_map = ward_assignments or {}
    work_codes = index.work_codes
    rows = []
    met = total = 0
    for rule in problem.rules:
        p = problem.params[rule.id]
        if not isinstance(p, CoverageParams):
            continue
        staff = [s for s in resolve_staff(p.staff, problem) if index.staff[s].counts_for_coverage]
        shifts = resolve_coverage_shifts(p.shifts, problem)
        multi_slot = len({index.shifts[c].slot for c in shifts}) > 1
        display_codes = sorted({_unwrap_code(c, alias_to_orig) for c in shifts})
        for day in resolve_dates(p.dates, problem):
            if p.ward_id is None:
                if not multi_slot:
                    count = sum(1 for s in staff if roster.get((s, day)) in shifts)
                    if oncall_by_cell:
                        count += sum(
                            1
                            for s in staff
                            for a in oncall_by_cell.get((s, day), ())
                            if a.shift_code in shifts
                        )
                else:
                    count = sum(
                        1
                        for s in staff
                        if (roster.get((s, day)) in shifts)
                        or any(a.shift_code in shifts for a in oncall_by_cell.get((s, day), ()))
                    )
            else:
                if not multi_slot:
                    count = sum(
                        1
                        for s in staff
                        if (code := roster.get((s, day))) in shifts
                        and code in work_codes
                        and ward_map.get((s, day)) == p.ward_id
                    )
                    if oncall_by_cell:
                        count += sum(
                            1
                            for s in staff
                            if index.staff[s].home_ward_id == p.ward_id
                            for a in oncall_by_cell.get((s, day), ())
                            if a.shift_code in shifts
                        )
                else:
                    count = sum(
                        1
                        for s in staff
                        if (
                            (code := roster.get((s, day))) in shifts
                            and code in work_codes
                            and ward_map.get((s, day)) == p.ward_id
                        )
                        or (
                            index.staff[s].home_ward_id == p.ward_id
                            and any(
                                a.shift_code in shifts for a in oncall_by_cell.get((s, day), ())
                            )
                        )
                    )
            ok = (p.min is None or count >= p.min) and (p.max is None or count <= p.max)
            total += 1
            met += ok
            rows.append(
                {
                    "rule_id": rule.id,
                    "label": rule.business_label,
                    "priority": rule.priority,
                    "date": day.isoformat(),
                    "shift_codes": display_codes,
                    "assigned": count,
                    "min": p.min,
                    "max": p.max,
                    "ok": ok,
                }
            )
    return {"rate": met / total if total else 1.0, "met": met, "total": total, "cells": rows}


def _targets(problem: ValidatedProblem, index: ProblemIndex) -> dict[str, int]:
    """Pro-rated workload target per person, from the first workload rule that covers them."""
    targets: dict[str, int] = {}
    for rule in problem.rules:
        p = problem.params[rule.id]
        if isinstance(p, WorkloadParams):
            for s in resolve_staff(p.staff, problem):
                targets.setdefault(s, index.prorated_target(s, p.target_minutes))
    return targets


def staff_stats(
    problem: ValidatedProblem,
    roster: Roster,
    index: ProblemIndex,
    alias_to_orig: Mapping[str, str] | None = None,
    *,
    staff_ids: Sequence[str] | None = None,
) -> dict[str, dict[str, Any]]:
    days = horizon_dates(problem.horizon)
    shifts = {s.code: s for s in problem.shift_types}
    holidays = problem.horizon.holidays
    targets = _targets(problem, index)
    unwrap = alias_to_orig if alias_to_orig is not None else seasonal_maps(problem)[1]
    allowed_staff = set(staff_ids) if staff_ids is not None else None
    out: dict[str, dict[str, Any]] = {}
    for member in problem.staff:
        sid = member.id
        if allowed_staff is not None and sid not in allowed_staff:
            continue
        codes = [roster.get((sid, d)) for d in days]
        work = [(d, c) for d, c in zip(days, codes, strict=True) if c in index.work_codes]
        minutes = sum(shifts[c].paid_minutes for _d, c in work)
        target = targets.get(sid)
        out[sid] = {
            "paid_minutes": minutes,
            "target_minutes": target,
            "deviation_minutes": None if target is None else minutes - target,
            "work_days": sum(1 for _d, c in work if index.counts_as_work_day(c)),
            "rest_days": sum(1 for c in codes if c is not None and index.counts_as_rest_day(c)),
            "shift_counts": dict(
                sorted(
                    Counter(
                        _unwrap_code(c, unwrap)
                        for c in codes
                        if c is not None and c != _ONCALL_ONLY_CODE
                    ).items()
                )
            ),
            "nights": sum(
                1 for _d, c in work if bool(shifts[c].is_night) or "night" in shifts[c].tags
            ),
            "weekends": sum(1 for d, _c in work if d.weekday() >= 5),
            "holidays": sum(1 for d, _c in work if d in holidays),
            "full_period": index.can_work_all_horizon(sid),
        }
    return out


def _distribution(stats: dict[str, dict[str, Any]], group: list[str]) -> dict[str, Any]:
    out = {}
    for metric in ("nights", "weekends", "holidays", "paid_minutes"):
        values = {s: stats[s][metric] for s in group}
        if not values:
            out[metric] = None
            continue
        low, high = min(values.values()), max(values.values())
        out[metric] = {
            "min": low,
            "max": high,
            "spread": high - low,
            "mean": round(sum(values.values()) / len(values), 2),
            "at_min": sorted(s for s, v in values.items() if v == low),
            "at_max": sorted(s for s, v in values.items() if v == high),
        }
    return out


def _wishes(
    problem: ValidatedProblem, index: ProblemIndex, measures: dict[str, int]
) -> dict[str, Any]:
    rows = []
    for rule in problem.rules:
        p = problem.params[rule.id]
        if not isinstance(p, PreferenceParams):
            continue
        cells = [
            (s, d)
            for s in resolve_staff(p.staff, problem)
            for d in resolve_dates(p.dates, problem)
            if p.kind == "avoid" or not index.must_rest(s, d)
        ]
        total = len(cells)
        unmet = measures.get(rule.id, 0)
        rows.append(
            {
                "rule_id": rule.id,
                "label": rule.business_label,
                "staff": sorted({s for s, _d in cells}),
                "kind": p.kind,
                "cells": total,
                "satisfied": total - unmet,
            }
        )
    total = sum(r["cells"] for r in rows)
    satisfied = sum(r["satisfied"] for r in rows)
    return {"rate": satisfied / total if total else None, "items": rows}


def quality_report(
    problem: ValidatedProblem,
    roster: Roster,
    stages: list[dict[str, Any]] | None = None,
    *,
    assignments: Sequence[Mapping[str, Any]] | None = None,
    ward_id: Any = None,
    conn: Any = None,
    unverified_historical_nights: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    from nsched_api.domain.workbench import (
        HISTORICAL_NIGHT_UNVERIFIED_LABEL,
        HISTORICAL_NIGHT_UNVERIFIED_RULE_ID,
        collect_unverified_historical_night_violations,
        evaluate_roster_snapshot,
    )

    if assignments is not None:
        snap_eval = evaluate_roster_snapshot(
            problem,
            roster,
            assignments,
            ward_id=ward_id,
            conn=conn,
        )
        eval_problem = snap_eval.problem
        eval_roster = snap_eval.roster
        eval_oncall = snap_eval.oncall
        eval_wards = snap_eval.ward_assignments
        evaluation = snap_eval.evaluation
        alias_display = snap_eval.alias_display
        extra_unverified = snap_eval.unverified_historical_nights
    else:
        orig_day_to_ecode, alias_display = seasonal_maps(problem)
        eval_problem = problem
        eval_roster = map_roster_to_seasonal(roster, orig_day_to_ecode)
        eval_oncall = ()
        eval_wards = None
        evaluation = evaluate(problem, eval_roster)
        extra_unverified = ()

    unverified_violations = collect_unverified_historical_night_violations(
        problem,
        eval_problem,
        extra_unverified=extra_unverified,
        ward_id=ward_id,
        conn=conn,
        unverified_historical_nights=unverified_historical_nights,
    )

    index = ProblemIndex.build(eval_problem)
    local_staff_ids = [m.id for m in problem.staff]
    stats = staff_stats(
        eval_problem,
        eval_roster,
        index,
        alias_to_orig=alias_display,
        staff_ids=local_staff_ids,
    )
    group = sorted(
        s.id for s in problem.staff if "rotating" in s.pools and index.can_work_all_horizon(s.id)
    )
    by_rule: dict[str, list[Violation]] = {}
    for v in evaluation.violations:
        by_rule.setdefault(v.rule_id, []).append(v)
    for rule_id, found in evaluation.breaches.items():
        by_rule.setdefault(rule_id, []).extend(found)
    rules = [
        {
            "rule_id": rule.id,
            "label": rule.business_label,
            "template": rule.template,
            "priority": rule.priority,
            "measure": evaluation.measures.get(rule.id, 0),
            "satisfied": evaluation.measures.get(rule.id, 0) == 0,
            "locations": [
                violation_out(v, alias_to_orig=alias_display)
                for v in by_rule.get(rule.id, [])[:MAX_LOCATIONS]
            ],
        }
        for rule in eval_problem.rules
    ]
    if unverified_violations:
        rules.append(
            {
                "rule_id": HISTORICAL_NIGHT_UNVERIFIED_RULE_ID,
                "label": HISTORICAL_NIGHT_UNVERIFIED_LABEL,
                "template": "governance",
                "priority": "hard",
                "measure": len(unverified_violations),
                "satisfied": False,
                "locations": unverified_violations[:MAX_LOCATIONS],
            }
        )
    structural = [
        violation_out(v, alias_to_orig=alias_display)
        for v in evaluation.violations
        if v.template in {"T01", "structural"}
    ]
    return {
        "hard_violations": len(evaluation.violations) + len(unverified_violations),
        "structural": structural[:MAX_LOCATIONS],
        "coverage": _coverage(
            eval_problem,
            eval_roster,
            alias_to_orig=alias_display,
            oncall_assignments=eval_oncall,
            ward_assignments=eval_wards,
        ),
        "staff": stats,
        "distribution": {"group": group, **_distribution(stats, group)},
        "wishes": _wishes(problem, index, evaluation.measures),
        "rules": rules,
        "stages": stages or [],
    }
