"""Independent workload supply/demand lower bound for S18.

This module deliberately depends on the validated problem, selectors, and
``ProblemIndex`` only.  It does not import the CP-SAT compiler, solve path, or
solver objective expressions.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from nsched_engine.index import ProblemIndex
from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.problem.models import RuleInstance
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import resolve_dates, resolve_shifts, resolve_staff
from nsched_engine.templates.params import (
    AvailabilityParams,
    CoverageParams,
    EligibilityParams,
    WorkloadParams,
)


@dataclass(frozen=True)
class StaffCapacity:
    staff_id: str
    target_minutes: int
    tolerance_minutes: int
    can_contribute: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "staff_id": self.staff_id,
            "target_minutes": self.target_minutes,
            "tolerance_minutes": self.tolerance_minutes,
            "can_contribute": self.can_contribute,
        }


@dataclass(frozen=True)
class CoverageRequirement:
    day: date
    shift_code: str
    rule_ids: tuple[str, ...]
    required_staff: int
    paid_minutes: int
    required_minutes: int

    def to_dict(self) -> dict[str, object]:
        return {
            "day": self.day.isoformat(),
            "shift_code": self.shift_code,
            "rule_ids": list(self.rule_ids),
            "required_staff": self.required_staff,
            "paid_minutes": self.paid_minutes,
            "required_minutes": self.required_minutes,
        }


@dataclass(frozen=True)
class WorkloadRuleAudit:
    rule_id: str
    supported: bool
    unsupported_reasons: tuple[str, ...]
    required_minutes: int | None
    target_minutes: int
    effective_tolerance_minutes: int
    lower_bound_minutes: int | None
    coverage_requirements: tuple[CoverageRequirement, ...]
    staff_capacity: tuple[StaffCapacity, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "supported": self.supported,
            "unsupported_reasons": list(self.unsupported_reasons),
            "required_minutes": self.required_minutes,
            "target_minutes": self.target_minutes,
            "effective_tolerance_minutes": self.effective_tolerance_minutes,
            "lower_bound_minutes": self.lower_bound_minutes,
            "coverage_requirements": [item.to_dict() for item in self.coverage_requirements],
            "staff_capacity": [item.to_dict() for item in self.staff_capacity],
        }


@dataclass(frozen=True)
class SupplyAuditReport:
    schema_version: str
    problem_fingerprint: str
    workload_rules: tuple[WorkloadRuleAudit, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "problem_fingerprint": self.problem_fingerprint,
            "workload_rules": [item.to_dict() for item in self.workload_rules],
        }


def audit_input_bundle(bundle: Mapping[str, Any]) -> SupplyAuditReport:
    """Validate a frozen benchmark bundle and audit exactly its identified payload."""
    payload = bundle.get("payload")
    if not isinstance(payload, Mapping):
        raise ValueError("benchmark input bundle has no object payload")
    parsed = parse_problem(payload)
    if parsed.problem is None:
        raise ValueError(f"benchmark input payload is invalid: {parsed.issues!r}")
    actual = fingerprint(parsed.problem)
    expected = bundle.get("fingerprint")
    if expected != actual:
        raise ValueError(
            f"benchmark input fingerprint mismatch: expected {expected!r}, got {actual}"
        )
    return audit_workload_supply(parsed.problem)


def audit_workload_supply(problem: ValidatedProblem) -> SupplyAuditReport:
    """Return safe aggregate overwork lower bounds for every T09 rule."""
    index = ProblemIndex.build(problem)
    hard_coverage = _hard_rules(problem, CoverageParams)
    hard_eligibility = _hard_rules(problem, EligibilityParams)
    hard_availability = _hard_rules(problem, AvailabilityParams)
    fixed = {(cell.staff_id, cell.date): cell.shift_code for cell in problem.fixed}
    audits: list[WorkloadRuleAudit] = []

    for rule in problem.rules:
        params = problem.params[rule.id]
        if not isinstance(params, WorkloadParams):
            continue
        scope = resolve_staff(params.staff, problem)
        staff_capacity = tuple(
            StaffCapacity(
                staff_id=staff_id,
                target_minutes=index.prorated_target(staff_id, params.target_minutes),
                tolerance_minutes=params.tolerance_minutes,
                can_contribute=_can_contribute(
                    problem,
                    index,
                    staff_id,
                    hard_eligibility,
                    hard_availability,
                    fixed,
                ),
            )
            for staff_id in sorted(scope)
        )
        target = sum(item.target_minutes for item in staff_capacity)
        tolerance = sum(item.tolerance_minutes for item in staff_capacity if item.can_contribute)
        requirements, reasons = _coverage_lower_bound(
            problem,
            index,
            scope,
            hard_coverage,
            hard_eligibility,
            hard_availability,
            fixed,
        )
        required = None if reasons else sum(item.required_minutes for item in requirements)
        audits.append(
            WorkloadRuleAudit(
                rule_id=rule.id,
                supported=not reasons,
                unsupported_reasons=tuple(reasons),
                required_minutes=required,
                target_minutes=target,
                effective_tolerance_minutes=tolerance,
                lower_bound_minutes=(
                    None if required is None else max(0, required - target - tolerance)
                ),
                coverage_requirements=requirements,
                staff_capacity=staff_capacity,
            )
        )

    return SupplyAuditReport(
        schema_version="nsched-supply-audit/v1",
        problem_fingerprint=fingerprint(problem),
        workload_rules=tuple(audits),
    )


def _hard_rules[ParamsT: (CoverageParams, EligibilityParams, AvailabilityParams)](
    problem: ValidatedProblem,
    params_type: type[ParamsT],
) -> tuple[tuple[RuleInstance, ParamsT], ...]:
    items: list[tuple[RuleInstance, ParamsT]] = []
    for rule in problem.rules:
        params = problem.params[rule.id]
        if rule.priority == "hard" and isinstance(params, params_type):
            items.append((rule, params))
    return tuple(items)


def _can_assign(
    problem: ValidatedProblem,
    index: ProblemIndex,
    staff_id: str,
    day: date,
    shift_code: str,
    hard_eligibility: tuple[tuple[RuleInstance, EligibilityParams], ...],
    hard_availability: tuple[tuple[RuleInstance, AvailabilityParams], ...],
    fixed: dict[tuple[str, date], str],
) -> bool:
    shift = index.shifts[shift_code]
    if shift.state != "work" or index.must_rest(staff_id, day):
        return False
    fixed_code = fixed.get((staff_id, day))
    if fixed_code is not None and fixed_code != shift_code:
        return False
    for _, params in hard_eligibility:
        if staff_id not in resolve_staff(params.staff, problem):
            continue
        selected = resolve_shifts(params.shifts, problem)
        if (params.mode == "deny" and shift_code in selected) or (
            params.mode == "only" and shift_code not in selected
        ):
            return False
    for _, params in hard_availability:
        if staff_id in resolve_staff(params.staff, problem) and any(
            rng.contains(day) for rng in params.ranges
        ):
            return False
    return True


def _can_contribute(
    problem: ValidatedProblem,
    index: ProblemIndex,
    staff_id: str,
    hard_eligibility: tuple[tuple[RuleInstance, EligibilityParams], ...],
    hard_availability: tuple[tuple[RuleInstance, AvailabilityParams], ...],
    fixed: dict[tuple[str, date], str],
) -> bool:
    return any(
        shift.paid_minutes > 0
        and _can_assign(
            problem,
            index,
            staff_id,
            day,
            shift.code,
            hard_eligibility,
            hard_availability,
            fixed,
        )
        for day in index.dates
        for shift in problem.shift_types
    )


def _coverage_lower_bound(
    problem: ValidatedProblem,
    index: ProblemIndex,
    scope: frozenset[str],
    hard_coverage: tuple[tuple[RuleInstance, CoverageParams], ...],
    hard_eligibility: tuple[tuple[RuleInstance, EligibilityParams], ...],
    hard_availability: tuple[tuple[RuleInstance, AvailabilityParams], ...],
    fixed: dict[tuple[str, date], str],
) -> tuple[tuple[CoverageRequirement, ...], list[str]]:
    # A maximum across requirements for the same day and shift is a safe
    # de-duplication: it cannot double count nested qualification coverage.
    required: dict[tuple[date, str], tuple[int, set[str]]] = {}
    reasons: list[str] = []
    for (staff_id, day), shift_code in fixed.items():
        if index.shifts[shift_code].state == "work" and not _can_assign(
            problem,
            index,
            staff_id,
            day,
            shift_code,
            hard_eligibility,
            hard_availability,
            fixed,
        ):
            reasons.append(
                f"fixed: {staff_id} on {day.isoformat()} cannot work {shift_code} "
                "under structural hard rules"
            )
    for rule, params in hard_coverage:
        if params.min is None or params.min == 0:
            continue
        shifts = resolve_shifts(params.shifts, problem)
        if len(shifts) != 1:
            reasons.append(
                f"{rule.id}: coverage minimum spans {len(shifts)} shifts; "
                "safe attribution unsupported"
            )
            continue
        shift_code = next(iter(shifts))
        coverage_staff = resolve_staff(params.staff, problem)
        for day in resolve_dates(params.dates, problem):
            capable_staff = {
                staff_id
                for staff_id in coverage_staff
                if _can_assign(
                    problem,
                    index,
                    staff_id,
                    day,
                    shift_code,
                    hard_eligibility,
                    hard_availability,
                    fixed,
                )
            }
            if len(capable_staff) < params.min:
                reasons.append(
                    f"{rule.id}: hard coverage infeasible on {day.isoformat()} "
                    f"for {shift_code}: {len(capable_staff)} capable, {params.min} required"
                )
                continue
            outside_capacity = len(capable_staff - scope)
            needed = max(0, params.min - outside_capacity)
            key = (day, shift_code)
            previous, rule_ids = required.get(key, (0, set()))
            if needed > 0:
                rule_ids.add(rule.id)
                required[key] = (max(previous, needed), rule_ids)

    # Fixed work inside the T09 scope is mandatory even when no coverage rule
    # requires it.  ``max`` avoids counting a fixed assignment twice when it
    # also satisfies a coverage minimum.
    fixed_counts: dict[tuple[date, str], int] = {}
    for (staff_id, day), shift_code in fixed.items():
        if staff_id in scope and index.shifts[shift_code].paid_minutes > 0:
            key = (day, shift_code)
            fixed_counts[key] = fixed_counts.get(key, 0) + 1
    for key, count in fixed_counts.items():
        previous, rule_ids = required.get(key, (0, set()))
        if count > 0:
            rule_ids.add("fixed")
            required[key] = (max(previous, count), rule_ids)

    items = tuple(
        CoverageRequirement(
            day=day,
            shift_code=shift_code,
            rule_ids=tuple(sorted(rule_ids)),
            required_staff=count,
            paid_minutes=index.shifts[shift_code].paid_minutes,
            required_minutes=count * index.shifts[shift_code].paid_minutes,
        )
        for (day, shift_code), (count, rule_ids) in sorted(required.items())
        if count > 0
    )
    return items, reasons


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    bundle = json.loads(args.input.read_text(encoding="utf-8"))
    if not isinstance(bundle, dict):
        raise ValueError("benchmark input bundle must be a JSON object")
    report = audit_input_bundle(bundle)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
