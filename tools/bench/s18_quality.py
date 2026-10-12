"""Independent roster-quality details for S18 benchmark runs.

The report is reconstructed from the validated problem and one complete roster.
It deliberately does not import the CP-SAT compiler or solve path.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from s18_supply_audit import SupplyAuditReport
from s18_witness import objective_vector

from nsched_engine.check import evaluate
from nsched_engine.index import ProblemIndex
from nsched_engine.problem import fingerprint
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import resolve_dates, resolve_shifts, resolve_staff
from nsched_engine.templates.params import FairnessParams, WorkloadParams

Roster = Mapping[tuple[str, date], str]


def quality_report(
    problem: ValidatedProblem,
    roster: Roster,
    solver_measures: Mapping[str, int],
    supply_audit: SupplyAuditReport,
) -> dict[str, Any]:
    """Expand independently checked soft quality into auditable details."""
    evaluation = evaluate(problem, roster)
    if evaluation.violations:
        raise ValueError(
            f"quality roster has {len(evaluation.violations)} hard violations; "
            f"first is {evaluation.violations[0].rule_id}"
        )
    checker_measures = {
        rule.id: evaluation.measures[rule.id]
        for rule in sorted(problem.rules, key=lambda item: item.id)
        if rule.priority != "hard"
    }
    supplied_measures = dict(sorted(solver_measures.items()))
    if supplied_measures != checker_measures:
        raise ValueError(
            "solver/checker soft measures differ: "
            f"solver={supplied_measures!r}, checker={checker_measures!r}"
        )
    if supply_audit.problem_fingerprint != fingerprint(problem):
        raise ValueError("supply audit fingerprint does not match the quality problem")
    workload_audits = {item.rule_id: item for item in supply_audit.workload_rules}

    index = ProblemIndex.build(problem)
    workload: dict[str, dict[str, Any]] = {}
    fairness: dict[str, dict[str, Any]] = {}
    for rule in problem.rules:
        params = problem.params[rule.id]
        if isinstance(params, FairnessParams):
            shifts = resolve_shifts(params.shifts, problem)
            days = resolve_dates(params.dates, problem)
            ledger = problem.model.history.ledgers.get(params.ledger_key or "", {})
            staff_counts: dict[str, dict[str, int]] = {}
            for staff_id in sorted(resolve_staff(params.staff, problem)):
                if not index.can_work_all_horizon(staff_id):
                    continue
                roster_count = sum(1 for day in days if roster[(staff_id, day)] in shifts)
                ledger_offset = ledger.get(staff_id, 0)
                staff_counts[staff_id] = {
                    "roster_count": roster_count,
                    "ledger_offset": ledger_offset,
                    "combined_count": roster_count + ledger_offset,
                }
            combined = [item["combined_count"] for item in staff_counts.values()]
            minimum = min(combined) if combined else None
            maximum = max(combined) if combined else None
            spread = max(combined) - min(combined) if len(combined) >= 2 else 0
            penalty = max(0, spread - params.max_spread)
            if penalty != evaluation.measures[rule.id]:
                raise ValueError(f"independent T10 detail mismatch for {rule.id}")
            fairness[rule.id] = {
                "staff": staff_counts,
                "minimum": minimum,
                "maximum": maximum,
                "actual_spread": spread,
                "max_spread": params.max_spread,
                "penalty": penalty,
            }
            continue
        if not isinstance(params, WorkloadParams):
            continue
        staff: dict[str, dict[str, int]] = {}
        for staff_id in sorted(resolve_staff(params.staff, problem)):
            actual = sum(index.shifts[roster[(staff_id, day)]].paid_minutes for day in index.dates)
            target = index.prorated_target(staff_id, params.target_minutes)
            delta = actual - target
            staff[staff_id] = {
                "actual_minutes": actual,
                "target_minutes": target,
                "tolerance_minutes": params.tolerance_minutes,
                "signed_delta_minutes": delta,
                "penalty_minutes": max(0, abs(delta) - params.tolerance_minutes),
            }
        measure = sum(item["penalty_minutes"] for item in staff.values())
        if measure != evaluation.measures[rule.id]:
            raise ValueError(f"independent T09 detail mismatch for {rule.id}")
        audit = workload_audits.get(rule.id)
        if audit is None:
            raise ValueError(f"supply audit has no T09 result for {rule.id}")
        lower_bound = audit.lower_bound_minutes
        gap = None if lower_bound is None else measure - lower_bound
        if gap is not None and gap < 0:
            raise ValueError(f"T09 measure for {rule.id} is below its certified lower bound")
        workload[rule.id] = {
            "measure_minutes": measure,
            "lower_bound_minutes": lower_bound,
            "gap_to_lower_bound_minutes": gap,
            "lower_bound_unsupported_reasons": list(audit.unsupported_reasons),
            "staff": staff,
        }

    return {
        "workload": workload,
        "fairness": fairness,
        "soft_consistency": {
            "matches": True,
            "solver_measures": supplied_measures,
            "checker_measures": checker_measures,
            "objective_vector": objective_vector(problem, checker_measures),
        },
    }
