"""Quality report of a roster (PRD F3; S07 AC-17, AC-18).

Everything is computed from the roster cells with the engine's independent
checker and selectors; nothing is taken from the solver's own account. The same
report serves generated and manual versions. Only staff codes appear.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from nsched_engine.check import evaluate
from nsched_engine.check.checker import Violation
from nsched_engine.index import ProblemIndex
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import horizon_dates, resolve_dates, resolve_shifts, resolve_staff
from nsched_engine.templates.params import (
    CoverageParams,
    EligibilityParams,
    PreferenceParams,
    WorkloadParams,
)

Roster = Mapping[tuple[str, date], str]
MAX_LOCATIONS = 200


def seasonal_maps(
    problem: ValidatedProblem,
) -> tuple[dict[tuple[str, date], str], dict[str, str]]:
    """Extract (orig_code, day) -> seasonal_ecode and alias -> orig maps from season-* T03 rules."""
    orig_day_to_ecode: dict[tuple[str, date], str] = {}
    alias_to_orig: dict[str, str] = {}
    all_days = horizon_dates(problem.horizon)
    prefix = "季节时段切换（"
    for rule in problem.rules:
        if not rule.id.startswith("season-") or rule.template != "T03":
            continue
        params = problem.params.get(rule.id)
        if not isinstance(params, EligibilityParams) or params.mode != "deny":
            continue
        if not params.ranges or not params.shifts.codes:
            continue
        label = rule.business_label
        if not (label.startswith(prefix) and label.endswith("）")):
            continue
        orig = label[len(prefix) : -1]
        for ecode in params.shifts.codes:
            if ecode != orig:
                alias_to_orig[ecode] = orig
            for day in all_days:
                if not any(rng.contains(day) for rng in params.ranges):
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
        real = alias_to_orig.get(code, code)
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
) -> dict[str, Any]:
    rows = []
    met = total = 0
    for rule in problem.rules:
        p = problem.params[rule.id]
        if not isinstance(p, CoverageParams):
            continue
        staff = resolve_staff(p.staff, problem)
        shifts = resolve_shifts(p.shifts, problem)
        display_codes = (
            sorted({alias_to_orig.get(c, c) for c in shifts}) if alias_to_orig else sorted(shifts)
        )
        for day in resolve_dates(p.dates, problem):
            count = sum(1 for s in staff if roster.get((s, day)) in shifts)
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
) -> dict[str, dict[str, Any]]:
    days = horizon_dates(problem.horizon)
    shifts = {s.code: s for s in problem.shift_types}
    holidays = problem.horizon.holidays
    targets = _targets(problem, index)
    unwrap = alias_to_orig if alias_to_orig is not None else seasonal_maps(problem)[1]
    out: dict[str, dict[str, Any]] = {}
    for member in problem.staff:
        sid = member.id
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
                sorted(Counter(unwrap.get(c, c) for c in codes if c is not None).items())
            ),
            "nights": sum(1 for _d, c in work if "night" in shifts[c].tags),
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
    problem: ValidatedProblem, roster: Roster, stages: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    index = ProblemIndex.build(problem)
    orig_day_to_ecode, alias_to_orig = seasonal_maps(problem)
    eval_roster = map_roster_to_seasonal(roster, orig_day_to_ecode)
    evaluation = evaluate(problem, eval_roster)
    stats = staff_stats(problem, eval_roster, index, alias_to_orig=alias_to_orig)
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
                violation_out(v, alias_to_orig=alias_to_orig)
                for v in by_rule.get(rule.id, [])[:MAX_LOCATIONS]
            ],
        }
        for rule in problem.rules
    ]
    structural = [
        violation_out(v, alias_to_orig=alias_to_orig)
        for v in evaluation.violations
        if v.template in {"T01", "structural"}
    ]
    return {
        "hard_violations": len(evaluation.violations),
        "structural": structural[:MAX_LOCATIONS],
        "coverage": _coverage(problem, eval_roster, alias_to_orig=alias_to_orig),
        "staff": stats,
        "distribution": {"group": group, **_distribution(stats, group)},
        "wishes": _wishes(problem, index, evaluation.measures),
        "rules": rules,
        "stages": stages or [],
    }
