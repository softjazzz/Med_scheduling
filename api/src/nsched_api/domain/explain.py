"""Why a cell holds its shift: grounded reasons only (PRD F4; S07 AC-19; constitution 2.8).

A reason is a rule that the independent checker reports as broken once the cell
is changed: a work cell changed to rest, or a rest cell changed to any work
shift. A fairness line adds context. With no such rule, the answer says so.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from nsched_engine.check import evaluate
from nsched_engine.check.checker import Violation
from nsched_engine.index import ProblemIndex
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import resolve_dates, resolve_shifts, resolve_staff
from nsched_engine.templates.params import CoverageParams, PreferenceParams

from nsched_api.domain.diagnosis import STRUCTURAL_REASONS
from nsched_api.domain.quality import map_roster_to_seasonal, map_shift_for_day, seasonal_maps

MAX_RULE_REASONS = 2
Key = tuple[str, str | None, tuple[date, ...], tuple[str, ...]]


def _key(v: Violation) -> Key:
    return (v.rule_id, v.staff_id, v.dates, v.shift_codes)


def _broken(problem: ValidatedProblem, roster: Mapping[tuple[str, date], str]) -> list[Violation]:
    return list(evaluate(problem, roster).violations)


def _label(problem: ValidatedProblem, rule_id: str) -> str:
    if rule_id in STRUCTURAL_REASONS:
        return STRUCTURAL_REASONS[rule_id]
    for rule in problem.rules:
        if rule.id == rule_id:
            return rule.business_label
    return rule_id


def _coverage_detail(
    problem: ValidatedProblem, roster: Mapping[tuple[str, date], str], rule_id: str, day: date
) -> str:
    p = problem.params.get(rule_id)
    if not isinstance(p, CoverageParams) or p.min is None:
        return ""
    staff = resolve_staff(p.staff, problem)
    shifts = resolve_shifts(p.shifts, problem)
    count = sum(1 for s in staff if roster.get((s, day)) in shifts)
    return f"（当天 {count} 人，要求至少 {p.min} 人）"


def _unmet_preference_reasons(
    problem: ValidatedProblem,
    staff: str,
    day: date,
    code: str | None,
    *,
    index: ProblemIndex | None = None,
    alias_to_orig: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    if code is None:
        return []
    shifts = {s.code: s for s in problem.shift_types}
    idx = index if index is not None else ProblemIndex.build(problem)
    out: list[dict[str, Any]] = []
    for rule in problem.rules:
        p = problem.params.get(rule.id)
        if not isinstance(p, PreferenceParams):
            continue
        if staff not in resolve_staff(p.staff, problem) or day not in resolve_dates(
            p.dates, problem
        ):
            continue
        target = resolve_shifts(p.shifts, problem)
        unmet = (p.kind == "avoid" and code in target) or (
            p.kind == "prefer" and code not in target and not idx.must_rest(staff, day)
        )
        if not unmet:
            continue
        mode_text = "不希望" if p.kind == "avoid" else "希望"
        shift_states = set(p.shifts.states or ())
        if not p.shifts.codes and shift_states == {"work"}:
            target_text = "上班"
        elif not p.shifts.codes and shift_states == {"rest"}:
            target_text = "休息"
        else:
            real_target = (
                sorted({alias_to_orig.get(c, c) for c in target})
                if alias_to_orig
                else sorted(target)
            )
            target_text = "、".join(
                shifts[c].display_name if c in shifts else c for c in real_target
            )
        out.append(
            {
                "kind": "preference",
                "rule_id": rule.id,
                "text": f"未满足偏好（{_label(problem, rule.id)}：{mode_text}{target_text}）",
            }
        )
    return out


def explain(
    problem: ValidatedProblem,
    roster: Mapping[tuple[str, date], str],
    staff: str,
    day: date,
) -> dict[str, Any]:
    shifts = {s.code: s for s in problem.shift_types}
    orig_day_to_ecode, alias_to_orig = seasonal_maps(problem)
    eval_roster = map_roster_to_seasonal(roster, orig_day_to_ecode)
    code = roster.get((staff, day))
    eff_code = map_shift_for_day(code, day, orig_day_to_ecode) if code is not None else None
    current = shifts.get(eff_code or "") or shifts.get(code or "")
    before = {_key(v) for v in _broken(problem, eval_roster)}
    reasons: list[dict[str, Any]] = []

    def new_violations(alternative: str) -> list[Violation]:
        changed = dict(eval_roster)
        changed[(staff, day)] = map_shift_for_day(alternative, day, orig_day_to_ecode)
        return [v for v in _broken(problem, changed) if _key(v) not in before]

    def rule_ids(found: list[Violation]) -> list[str]:
        return sorted({v.rule_id for v in found if v.rule_id != "T01"})

    if current is not None and current.state == "work":
        rest = sorted(
            (s for s in problem.shift_types if s.state == "rest" and s.code not in alias_to_orig),
            key=lambda s: ("off" not in s.tags, s.code),
        )
        if rest:
            for rule_id in rule_ids(new_violations(rest[0].code))[:MAX_RULE_REASONS]:
                reasons.append(
                    {
                        "kind": "rule",
                        "rule_id": rule_id,
                        "text": f"满足“{_label(problem, rule_id)}”"
                        + _coverage_detail(problem, eval_roster, rule_id, day),
                    }
                )
    elif current is not None:
        work = [
            s.code for s in problem.shift_types if s.state == "work" and s.code not in alias_to_orig
        ]
        per_alternative = {alt: rule_ids(new_violations(alt)) for alt in work}
        if per_alternative and all(per_alternative.values()):
            common = set.intersection(*(set(v) for v in per_alternative.values()))
            if common:
                for rule_id in sorted(common)[:MAX_RULE_REASONS]:
                    reasons.append(
                        {
                            "kind": "rule",
                            "rule_id": rule_id,
                            "text": "这天不能上班：改成任何上班班种都会违反"
                            f"“{_label(problem, rule_id)}”",
                        }
                    )
            else:
                for alt, found in list(per_alternative.items())[:MAX_RULE_REASONS]:
                    reasons.append(
                        {
                            "kind": "rule",
                            "rule_id": found[0],
                            "text": f"改成{shifts[alt].display_name}会违反"
                            f"“{_label(problem, found[0])}”",
                        }
                    )
    unmet_prefs = _unmet_preference_reasons(
        problem, staff, day, eff_code, alias_to_orig=alias_to_orig
    )
    if unmet_prefs:
        if reasons:
            reasons = [unmet_prefs[0], reasons[0]]
        else:
            reasons = [
                unmet_prefs[0],
                {
                    "kind": "none",
                    "rule_id": None,
                    "text": (
                        "没有必须遵守的规则要求这一天必须这样排；这是满足全部规则前提下的一种安排"
                    ),
                },
            ]
    elif not reasons:
        reasons.append(
            {
                "kind": "none",
                "rule_id": None,
                "text": "没有必须遵守的规则要求这一天必须这样排；这是满足全部规则前提下的一种安排",
            }
        )
    fairness = _fairness_line(problem, eval_roster, staff, day)
    if fairness:
        reasons.append(fairness)
    display_code = alias_to_orig.get(code, code) if code is not None else None
    return {
        "staff": staff,
        "date": day.isoformat(),
        "shift_code": display_code,
        "reasons": reasons[:3],
    }


def _fairness_line(
    problem: ValidatedProblem, roster: Mapping[tuple[str, date], str], staff: str, day: date
) -> dict[str, Any] | None:
    index = ProblemIndex.build(problem)
    group = [
        s.id for s in problem.staff if "rotating" in s.pools and index.can_work_all_horizon(s.id)
    ]
    if staff not in group or len(group) < 2:
        return None
    night_codes = {s.code for s in problem.shift_types if "night" in s.tags}
    if not night_codes:
        return None
    dates = sorted({d for (_s, d) in roster})
    counts = {s: sum(1 for d in dates if roster.get((s, d)) in night_codes) for s in group}
    mean = sum(counts.values()) / len(counts)
    return {
        "kind": "fairness",
        "rule_id": None,
        "text": f"本周期夜班 {counts[staff]} 次，同组平均 {mean:.1f} 次",
    }
