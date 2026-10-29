"""Independent validator for ``nsched-s18-count-relaxation/v1`` bundles.

This module deliberately does not import the count-model implementation.  It
reconstructs domains, date classes, projection constraints, and T09/T10 scores
from the validated problem so a compiler mistake cannot certify itself.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from datetime import date
from typing import Any, TypeGuard

from nsched_engine.index import ProblemIndex
from nsched_engine.problem import DateSelector, fingerprint, parse_problem
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import resolve_dates, resolve_shifts, resolve_staff
from nsched_engine.templates.params import (
    AvailabilityParams,
    CoverageParams,
    EligibilityParams,
    FairnessParams,
    WorkloadParams,
)

SCHEMA = "nsched-s18-count-relaxation/v1"
_COMMIT = re.compile(r"[0-9a-f]{40}")


def validate_count_relaxation_bundle(
    bundle: Mapping[str, Any], input_bundle: Mapping[str, Any]
) -> None:
    if bundle.get("schema_version") != SCHEMA:
        raise ValueError("unsupported count-relaxation schema")
    if bundle.get("completion_status") not in {"incomplete", "complete"}:
        raise ValueError("invalid completion status")
    source = bundle.get("source_commit")
    if not isinstance(source, str) or _COMMIT.fullmatch(source) is None:
        raise ValueError("source_commit must be a 40-character lowercase hex commit")
    problem = _identified_problem(input_bundle)
    identity = bundle.get("input")
    if not isinstance(identity, Mapping) or identity != {
        "case_id": input_bundle.get("case_id"),
        "fingerprint": fingerprint(problem),
        "data_seed": input_bundle.get("data_seed"),
    }:
        raise ValueError("count-relaxation input identity mismatch")
    _validate_parameters(bundle.get("parameters"))
    run_parameters = bundle["parameters"]
    domains = _allowed_domains(problem)
    classes = _date_classes(problem)
    encoded_classes = [
        {"id": class_id, "dates": [day.isoformat() for day in days]} for class_id, days in classes
    ]
    if bundle.get("day_classes") != encoded_classes:
        raise ValueError("day classes do not match selector signatures")
    if bundle.get("optional_strengthenings") != []:
        raise ValueError("v1 has no optional strengthenings")
    expected_relaxed = _relaxed_rules(problem)
    if bundle.get("relaxed_rules") != expected_relaxed:
        raise ValueError("relaxed_rules does not describe the omitted rules")
    tradeoff_ids = _tradeoff_ids(problem)
    expected_ids = (
        None if tradeoff_ids is None else {"night": tradeoff_ids[0], "weekend": tradeoff_ids[1]}
    )
    if bundle.get("tradeoff_rule_ids") != expected_ids:
        raise ValueError("tradeoff rule identity is not semantically justified")

    cells = bundle.get("tradeoff")
    if not isinstance(cells, list):
        raise ValueError("tradeoff must be a list")
    hours = bundle.get("lb_hours")
    high = bundle.get("lb_high")
    if hours is None:
        if bundle.get("completion_status") != "incomplete" or high is not None or cells:
            raise ValueError("only an incomplete initial snapshot may omit lb_hours")
        return
    _validate_result(
        hours,
        problem,
        domains,
        classes,
        objective="hours",
        run_parameters=run_parameters,
    )
    if high is None:
        if bundle.get("completion_status") != "incomplete" or cells:
            raise ValueError("only an incomplete prefix may omit lb_high")
        return
    _validate_result(
        high,
        problem,
        domains,
        classes,
        objective="high",
        run_parameters=run_parameters,
    )
    applicability = bundle.get("tradeoff_applicability")
    if tradeoff_ids is None:
        if cells or applicability != {
            "applicable": False,
            "reason": "requires exactly one all-date and one weekend high T10 rule",
        }:
            raise ValueError("non-applicable tradeoff must be explicit and empty")
        if bundle.get("completion_status") == "complete":
            _validate_self_consistency(bundle, problem)
        return
    if applicability != {"applicable": True, "reason": None}:
        raise ValueError("applicable tradeoff is mislabeled")
    order = [(a, b) for a in range(9, -1, -1) for b in range(6, -1, -1)]
    if len(cells) > len(order):
        raise ValueError("tradeoff has more than the registered 70 cells")
    if bundle.get("completion_status") == "complete" and len(cells) != len(order):
        raise ValueError("complete tradeoff does not contain all 70 cells")
    proven_infeasible: set[tuple[int, int]] = set()
    for raw_cell, expected_pair in zip(cells, order, strict=False):
        if not isinstance(raw_cell, Mapping):
            raise ValueError("tradeoff cell must be an object")
        raw_night = raw_cell.get("night_limit")
        raw_weekend = raw_cell.get("weekend_limit")
        if not _strict_int(raw_night) or not _strict_int(raw_weekend):
            raise ValueError("tradeoff limits must be strict integers")
        pair = (raw_night, raw_weekend)
        if pair != expected_pair:
            raise ValueError("tradeoff traversal order or limits are invalid")
        status = raw_cell.get("status")
        if status == "implied_infeasible":
            _validate_empty_result(raw_cell, "hours", "implied_infeasible", run_parameters)
            implied = raw_cell.get("implied_by")
            if not isinstance(implied, Mapping):
                raise ValueError("implied infeasible cell lacks its proof source")
            source_night = implied.get("night_limit")
            source_weekend = implied.get("weekend_limit")
            if not _strict_int(source_night) or not _strict_int(source_weekend):
                raise ValueError("implied source limits must be strict integers")
            source_pair = (source_night, source_weekend)
            if (
                source_pair not in proven_infeasible
                or pair[0] > source_pair[0]
                or pair[1] > source_pair[1]
            ):
                raise ValueError("implied infeasible cell is not implied by a proven cell")
            scored = None
        else:
            scored = _validate_result(
                raw_cell,
                problem,
                domains,
                classes,
                objective="hours",
                spread_limits=pair,
                run_parameters=run_parameters,
            )
            if status == "INFEASIBLE":
                proven_infeasible.add(pair)
        expected_cost = _cost(hours, raw_cell)
        if raw_cell.get("cost") != expected_cost:
            raise ValueError("tradeoff cost classification is inconsistent")
        if scored is not None and status in {"OPTIMAL", "FEASIBLE"}:
            spreads = scored[1]
            if spreads[tradeoff_ids[0]] > pair[0] or spreads[tradeoff_ids[1]] > pair[1]:
                raise ValueError("count solution violates its tradeoff spread limits")
    if bundle.get("completion_status") == "complete":
        _validate_self_consistency(bundle, problem)


def _identified_problem(input_bundle: Mapping[str, Any]) -> ValidatedProblem:
    payload = input_bundle.get("payload")
    if not isinstance(payload, Mapping):
        raise ValueError("input payload must be an object")
    parsed = parse_problem(payload)
    if parsed.problem is None:
        raise ValueError(f"input payload is invalid: {parsed.issues!r}")
    if input_bundle.get("fingerprint") != fingerprint(parsed.problem):
        raise ValueError("input fingerprint mismatch")
    return parsed.problem


def _strict_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _finite_number(value: object) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _validate_parameters(raw: object) -> None:
    if not isinstance(raw, Mapping) or set(raw) != {
        "per_call_time_limit_s",
        "workers",
        "search_seed",
        "total_time_limit_s",
    }:
        raise ValueError("bundle parameters are incomplete")
    if not _finite_number(raw["per_call_time_limit_s"]) or raw["per_call_time_limit_s"] <= 0:
        raise ValueError("per-call time limit must be finite and positive")
    if not _finite_number(raw["total_time_limit_s"]) or raw["total_time_limit_s"] < 0:
        raise ValueError("total time limit must be finite and non-negative")
    if not _strict_int(raw["workers"]) or raw["workers"] <= 0:
        raise ValueError("workers must be a positive integer")
    if not _strict_int(raw["search_seed"]) or raw["search_seed"] < 0:
        raise ValueError("search_seed must be a non-negative integer")


def _allowed_domains(problem: ValidatedProblem) -> dict[tuple[str, date], frozenset[str]]:
    index = ProblemIndex.build(problem)
    fixed = {(cell.staff_id, cell.date): cell.shift_code for cell in problem.fixed}
    result = {}
    for member in problem.staff:
        for day in index.dates:
            allowed = {
                shift.code
                for shift in problem.shift_types
                if not (index.must_rest(member.id, day) and shift.state == "work")
                and fixed.get((member.id, day), shift.code) == shift.code
            }
            for rule in problem.rules:
                if rule.priority != "hard":
                    continue
                params = problem.params[rule.id]
                if isinstance(params, EligibilityParams) and member.id in resolve_staff(
                    params.staff, problem
                ):
                    chosen = resolve_shifts(params.shifts, problem)
                    if params.mode == "deny":
                        allowed -= chosen
                    else:
                        allowed = {
                            code
                            for code in allowed
                            if index.shifts[code].state != "work" or code in chosen
                        }
                if (
                    isinstance(params, AvailabilityParams)
                    and member.id in resolve_staff(params.staff, problem)
                    and any(span.start <= day <= span.end for span in params.ranges)
                ):
                    allowed -= index.work_codes
            result[(member.id, day)] = frozenset(allowed)
    return result


def _date_classes(problem: ValidatedProblem) -> tuple[tuple[int, tuple[date, ...]], ...]:
    dates = ProblemIndex.build(problem).dates
    selectors: list[frozenset[date]] = []
    for rule in problem.rules:
        params = problem.params[rule.id]
        for _, selector in params.selectors():
            if isinstance(selector, DateSelector) and (
                rule.template in {"T02", "T10"} or selector.weekdays is not None
            ):
                selectors.append(frozenset(resolve_dates(selector, problem)))
    buckets: dict[tuple[bool, ...], list[date]] = {}
    for day in dates:
        buckets.setdefault(tuple(day in selected for selected in selectors), []).append(day)
    return tuple(
        (index, tuple(days))
        for index, (_, days) in enumerate(sorted(buckets.items(), key=lambda item: item[1][0]))
    )


def _relaxed_rules(problem: ValidatedProblem) -> list[dict[str, str]]:
    kept = {
        rule.id
        for rule in problem.rules
        if (rule.priority == "hard" and rule.template in {"T02", "T03", "T04"})
        or (rule.priority == "high" and rule.template in {"T09", "T10"})
    }
    return [
        {
            "rule_id": rule.id,
            "template": rule.template,
            "priority": rule.priority,
            "reason": (
                "hard constraint omitted from the count relaxation"
                if rule.priority == "hard"
                else "soft rule omitted from the selected high objective"
            ),
        }
        for rule in problem.rules
        if rule.id not in kept
    ]


def _decode_counts(
    raw: object,
    problem: ValidatedProblem,
    classes: tuple[tuple[int, tuple[date, ...]], ...],
) -> dict[tuple[str, str, int], int]:
    if not isinstance(raw, Mapping) or set(raw) != {member.id for member in problem.staff}:
        raise ValueError("count solution staff set mismatch")
    shift_codes = {shift.code for shift in problem.shift_types}
    counts = {}
    for member in problem.staff:
        row = raw[member.id]
        if not isinstance(row, Mapping) or set(row) != shift_codes:
            raise ValueError("count solution shift set mismatch")
        for code in shift_codes:
            values = row[code]
            if (
                not isinstance(values, list)
                or len(values) != len(classes)
                or any(not _strict_int(value) or value < 0 for value in values)
            ):
                raise ValueError("count values must be non-negative strict integers")
            for (class_id, _), value in zip(classes, values, strict=True):
                counts[(member.id, code, class_id)] = value
    return counts


def _check_constraints(
    problem: ValidatedProblem,
    domains: Mapping[tuple[str, date], frozenset[str]],
    classes: tuple[tuple[int, tuple[date, ...]], ...],
    counts: Mapping[tuple[str, str, int], int],
) -> None:
    for member in problem.staff:
        for class_id, days in classes:
            if any(not domains[(member.id, day)] for day in days):
                raise ValueError("empty allowed domain proves count model infeasible")
            total = sum(counts[(member.id, shift.code, class_id)] for shift in problem.shift_types)
            if total != len(days):
                raise ValueError("daily-state count constraint is violated")
            for shift in problem.shift_types:
                value = counts[(member.id, shift.code, class_id)]
                lower = sum(domains[(member.id, day)] == {shift.code} for day in days)
                upper = sum(shift.code in domains[(member.id, day)] for day in days)
                if not lower <= value <= upper:
                    raise ValueError("single-shift count constraint is violated")
    for rule in problem.rules:
        params = problem.params[rule.id]
        if rule.priority != "hard" or not isinstance(params, CoverageParams):
            continue
        staff = resolve_staff(params.staff, problem)
        shifts = resolve_shifts(params.shifts, problem)
        selected = frozenset(resolve_dates(params.dates, problem))
        for class_id, days in classes:
            if days[0] not in selected:
                continue
            value = sum(counts[(staff_id, code, class_id)] for staff_id in staff for code in shifts)
            if params.min is not None and value < len(days) * params.min:
                raise ValueError("coverage count constraint is violated")
            if params.max is not None and value > len(days) * params.max:
                raise ValueError("coverage count constraint is violated")


def _score(
    problem: ValidatedProblem,
    classes: tuple[tuple[int, tuple[date, ...]], ...],
    counts: Mapping[tuple[str, str, int], int],
) -> tuple[dict[str, int], dict[str, int], int, int]:
    index = ProblemIndex.build(problem)
    measures: dict[str, int] = {}
    spreads: dict[str, int] = {}
    for rule in problem.rules:
        params = problem.params[rule.id]
        if isinstance(params, WorkloadParams):
            measure = 0
            for staff_id in resolve_staff(params.staff, problem):
                minutes = sum(
                    index.shifts[code].paid_minutes * counts[(staff_id, code, class_id)]
                    for code in index.shifts
                    for class_id, _ in classes
                )
                target = index.prorated_target(staff_id, params.target_minutes)
                measure += max(0, abs(minutes - target) - params.tolerance_minutes)
            measures[rule.id] = measure
        elif isinstance(params, FairnessParams):
            if params.dates.monthly_nth_weekdays:
                monthly = DateSelector(monthly_nth_weekdays=params.dates.monthly_nth_weekdays)
                if not resolve_dates(monthly, problem):
                    measures[rule.id] = spreads[rule.id] = 0
                    continue
            group = [
                staff_id
                for staff_id in sorted(resolve_staff(params.staff, problem))
                if index.can_work_all_horizon(staff_id)
            ]
            if len(group) < 2:
                measures[rule.id] = spreads[rule.id] = 0
                continue
            shifts = resolve_shifts(params.shifts, problem)
            selected = frozenset(resolve_dates(params.dates, problem))
            ledger = problem.model.history.ledgers.get(params.ledger_key or "", {})
            values = [
                ledger.get(staff_id, 0)
                + sum(
                    counts[(staff_id, code, class_id)]
                    for code in shifts
                    for class_id, days in classes
                    if days[0] in selected
                )
                for staff_id in group
            ]
            spread = max(values) - min(values)
            spreads[rule.id] = spread
            measures[rule.id] = max(0, spread - params.max_spread)
    hours = sum(
        measures[rule.id]
        for rule in problem.rules
        if rule.priority == "high" and isinstance(problem.params[rule.id], WorkloadParams)
    )
    high = sum(
        rule.weight * measures.get(rule.id, 0) for rule in problem.rules if rule.priority == "high"
    )
    return measures, spreads, hours, high


def _validate_result(
    raw: object,
    problem: ValidatedProblem,
    domains: Mapping[tuple[str, date], frozenset[str]],
    classes: tuple[tuple[int, tuple[date, ...]], ...],
    *,
    objective: str,
    spread_limits: tuple[int, int] | None = None,
    run_parameters: Mapping[str, Any] | None = None,
) -> tuple[dict[str, int], dict[str, int], int, int] | None:
    if not isinstance(raw, Mapping) or raw.get("objective") != objective:
        raise ValueError("subsolve objective mismatch")
    status = raw.get("status")
    if status in {"INFEASIBLE", "UNKNOWN", "not_run"}:
        _validate_empty_result(raw, objective, status, run_parameters)
        return None
    if status not in {"OPTIMAL", "FEASIBLE"}:
        raise ValueError("unsupported subsolve status")
    best, bound, raw_bound = raw.get("best_value"), raw.get("bound"), raw.get("raw_solver_bound")
    if not _strict_int(best) or not _finite_number(bound):
        raise ValueError("subsolve best value and bound are inconsistent")
    if bound > best:
        raise ValueError("subsolve best value and bound are inconsistent")
    if not _finite_number(raw_bound) or raw_bound != bound:
        raise ValueError("bound does not exactly match raw solver bound")
    if raw.get("proven") is not (status == "OPTIMAL"):
        raise ValueError("subsolve proven flag contradicts status")
    if status == "OPTIMAL" and raw_bound != best:
        raise ValueError("OPTIMAL subsolve does not have equal bound and best value")
    _validate_subsolve_parameters(raw.get("parameters"), run_parameters)
    if not _finite_number(raw.get("wall_time_s")) or raw["wall_time_s"] < 0:
        raise ValueError("subsolve wall time is invalid")
    counts = _decode_counts(raw.get("count_solution"), problem, classes)
    _check_constraints(problem, domains, classes, counts)
    score = _score(problem, classes, counts)
    expected = score[2] if objective == "hours" else score[3]
    if best != expected:
        raise ValueError("recorded best value does not match independently recomputed score")
    if raw.get("measures") != score[0] or raw.get("actual_spreads") != score[1]:
        raise ValueError("recorded count score details do not match independent recomputation")
    return score


def _validate_empty_result(
    raw: Mapping[str, Any],
    objective: str,
    status: str,
    run_parameters: Mapping[str, Any] | None = None,
) -> None:
    if raw.get("objective") != objective or raw.get("status") != status:
        raise ValueError("empty subsolve identity mismatch")
    value_fields = ("best_value", "bound", "raw_solver_bound", "count_solution")
    if any(raw.get(field) is not None for field in value_fields):
        raise ValueError("solution-free status carries values")
    if raw.get("measures") is not None or raw.get("actual_spreads") is not None:
        raise ValueError("solution-free status carries score details")
    if raw.get("proven") is not False:
        raise ValueError("solution-free status cannot be proven optimal")
    if status in {"not_run", "implied_infeasible"}:
        if raw.get("parameters") is not None or raw.get("wall_time_s") != 0.0:
            raise ValueError("unrun cell carries execution evidence")
    else:
        _validate_subsolve_parameters(raw.get("parameters"), run_parameters)
        if not _finite_number(raw.get("wall_time_s")) or raw["wall_time_s"] < 0:
            raise ValueError("solution-free subsolve wall time is invalid")


def _validate_subsolve_parameters(
    raw: object, run_parameters: Mapping[str, Any] | None = None
) -> None:
    if not isinstance(raw, Mapping) or set(raw) != {
        "time_limit_s",
        "solver_time_limit_s",
        "workers",
        "search_seed",
    }:
        raise ValueError("subsolve parameters are incomplete")
    if not _finite_number(raw["time_limit_s"]) or raw["time_limit_s"] <= 0:
        raise ValueError("subsolve allocation is invalid")
    if (
        not _finite_number(raw["solver_time_limit_s"])
        or not 0 <= raw["solver_time_limit_s"] <= raw["time_limit_s"]
    ):
        raise ValueError("solver time allocation is invalid")
    if not _strict_int(raw["workers"]) or raw["workers"] <= 0:
        raise ValueError("subsolve workers are invalid")
    if not _strict_int(raw["search_seed"]) or raw["search_seed"] < 0:
        raise ValueError("subsolve seed is invalid")
    if run_parameters is not None and (
        raw["workers"] != run_parameters["workers"]
        or raw["search_seed"] != run_parameters["search_seed"]
        or raw["time_limit_s"] > run_parameters["per_call_time_limit_s"]
        or raw["time_limit_s"] > run_parameters["total_time_limit_s"]
    ):
        raise ValueError("subsolve parameters do not match the bundle parameters")


def _tradeoff_ids(problem: ValidatedProblem) -> tuple[str, str] | None:
    index = ProblemIndex.build(problem)
    all_days = frozenset(index.dates)
    weekends = frozenset(day for day in index.dates if day.weekday() in {5, 6})
    night: list[str] = []
    weekend: list[str] = []
    for rule in problem.rules:
        params = problem.params[rule.id]
        if rule.priority != "high" or not isinstance(params, FairnessParams):
            continue
        days = frozenset(resolve_dates(params.dates, problem))
        shifts = resolve_shifts(params.shifts, problem)
        if (
            days == all_days
            and shifts
            and all("night" in index.shifts[code].tags for code in shifts)
        ):
            night.append(rule.id)
        if (
            days == weekends
            and shifts
            and all(index.shifts[code].state == "work" for code in shifts)
        ):
            weekend.append(rule.id)
    if len(night) != 1 or len(weekend) != 1:
        return None
    return night[0], weekend[0]


def _cost(reference: Mapping[str, Any], cell: Mapping[str, Any]) -> dict[str, Any]:
    reasons = {
        "INFEASIBLE": "cell_infeasible",
        "implied_infeasible": "cell_implied_infeasible",
        "UNKNOWN": "cell_unknown_no_solution",
        "not_run": "cell_not_run",
    }
    if cell["status"] in reasons:
        return {"kind": "not_computable", "reason": reasons[cell["status"]]}
    if reference.get("best_value") is None or reference.get("bound") is None:
        return {"kind": "not_computable", "reason": "reference_missing"}
    if cell.get("best_value") is None or cell.get("bound") is None:
        return {"kind": "not_computable", "reason": "cell_unknown_no_solution"}
    if reference.get("status") == "OPTIMAL" and cell.get("status") == "OPTIMAL":
        return {"kind": "exact", "value": cell["best_value"] - reference["best_value"]}
    return {
        "kind": "interval",
        "proven": False,
        "lower": max(0, cell["bound"] - reference["best_value"]),
        "upper": cell["best_value"] - reference["bound"],
    }


def _expected_self_consistency(
    bundle: Mapping[str, Any], problem: ValidatedProblem
) -> dict[str, Any]:
    optimal = {
        (cell["night_limit"], cell["weekend_limit"]): cell
        for cell in bundle["tradeoff"]
        if cell["status"] == "OPTIMAL"
    }
    monotone = all(
        wider["best_value"] <= tighter["best_value"]
        for (a, b), tighter in optimal.items()
        for (wide_a, wide_b), wider in optimal.items()
        if wide_a >= a and wide_b >= b
    )
    widest = optimal.get((9, 6))
    hours = bundle["lb_hours"]
    order = (
        None
        if widest is None or hours["status"] != "OPTIMAL"
        else hours["best_value"] <= widest["best_value"]
    )
    ids = bundle["tradeoff_rule_ids"]
    if not isinstance(ids, Mapping):
        raise ValueError("applicable self-consistency lacks tradeoff ids")
    night_rule_id = ids.get("night")
    weekend_rule_id = ids.get("weekend")
    if not isinstance(night_rule_id, str) or not isinstance(weekend_rule_id, str):
        raise ValueError("tradeoff ids must be strings")
    hour_spreads = hours.get("actual_spreads")
    hours_eq_applicable = bool(
        widest is not None
        and hours["status"] == "OPTIMAL"
        and isinstance(hour_spreads, Mapping)
        and hour_spreads.get(night_rule_id, 10) <= 9
        and hour_spreads.get(weekend_rule_id, 7) <= 6
    )
    hours_eq = None
    if hours_eq_applicable:
        assert widest is not None
        hours_eq = widest["best_value"] == hours["best_value"]
    high_rules = [rule for rule in problem.rules if rule.priority == "high"]
    applicable = (
        sum(rule.template == "T09" for rule in high_rules) == 1
        and sum(rule.template == "T10" for rule in high_rules) == 2
        and len(high_rules) == 3
        and bool(optimal)
    )
    high_order = None
    high_eq_applicable = False
    high_eq = None
    if applicable and bundle["lb_high"]["status"] == "OPTIMAL":
        weights = {rule.id: rule.weight for rule in high_rules}
        night_params = problem.params[night_rule_id]
        weekend_params = problem.params[weekend_rule_id]
        if not isinstance(night_params, FairnessParams) or not isinstance(
            weekend_params, FairnessParams
        ):
            raise ValueError("tradeoff ids must refer to T10 rules")
        workload = next(rule for rule in high_rules if rule.template == "T09")
        candidates = [
            workload.weight * cell["best_value"]
            + weights[night_rule_id] * max(0, cell["night_limit"] - night_params.max_spread)
            + weights[weekend_rule_id] * max(0, cell["weekend_limit"] - weekend_params.max_spread)
            for cell in optimal.values()
        ]
        high_order = bundle["lb_high"]["best_value"] <= min(candidates)
        spreads = bundle["lb_high"].get("actual_spreads")
        corresponding = (
            None
            if not isinstance(spreads, Mapping)
            else optimal.get((spreads.get(night_rule_id), spreads.get(weekend_rule_id)))
        )
        high_eq_applicable = bool(
            isinstance(spreads, Mapping)
            and spreads.get(night_rule_id, 10) <= 9
            and spreads.get(weekend_rule_id, 7) <= 6
            and corresponding is not None
        )
        high_eq = bundle["lb_high"]["best_value"] == min(candidates) if high_eq_applicable else None
    return {
        "optimal_grid_monotone": monotone,
        "lb_hours_le_hours_9_6": order,
        "lb_high_grid_check_applicable": applicable,
        "lb_high_le_grid_expression": high_order,
        "lb_hours_grid_equality": {"applicable": hours_eq_applicable, "passed": hours_eq},
        "lb_high_grid_equality": {"applicable": high_eq_applicable, "passed": high_eq},
    }


def _validate_self_consistency(bundle: Mapping[str, Any], problem: ValidatedProblem) -> None:
    expected = _expected_self_consistency(bundle, problem)
    if bundle.get("self_consistency") != expected:
        raise ValueError("self_consistency does not match independent recomputation")
    checks = [
        expected["optimal_grid_monotone"],
        expected["lb_hours_le_hours_9_6"],
        expected["lb_high_le_grid_expression"],
    ]
    for name in ("lb_hours_grid_equality", "lb_high_grid_equality"):
        conditional = expected[name]
        if conditional["applicable"]:
            checks.append(conditional["passed"])
    if any(check is False for check in checks):
        raise ValueError("self_consistency contains a proven contradiction")
