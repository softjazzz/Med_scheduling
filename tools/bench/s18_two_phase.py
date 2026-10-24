"""S18 spike: plan per-member counts first, then let the full model place the dates.

Phase one solves the independent count relaxation on the ``high`` objective with a
per-member cap on work days (target shifts, plus one shift of tolerance, plus one
spare). The cap is a heuristic choice, not implied by hard rules, so the capped optimum
is a planning target and never a lower bound; the uncapped lower bounds are recorded
next to it. Phase two adds hard T06 counters that pin each member's horizon work days
(level ``L-b``) and also the count of the all-date high fairness rule's shifts (level
``L-a``) to the plan, keeping every original rule. Returned rosters are rescored on the
original input by the independent checker; only that rescoring is comparable with
ordinary solves.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from copy import deepcopy
from fractions import Fraction
from typing import Any, Literal

from s18_count_relaxation import (
    CountSolveOptions,
    _encode_result,
    build_count_relaxation,
    solve_count_relaxation,
)
from s18_count_validation import _allowed_domains, _date_classes, _decode_counts, _validate_result
from s18_observe import _decode_roster
from s18_witness import objective_vector

from nsched_engine.check import evaluate
from nsched_engine.index import ProblemIndex
from nsched_engine.problem import fingerprint, parse_problem
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import resolve_dates, resolve_shifts, resolve_staff
from nsched_engine.templates.params import FairnessParams, WorkloadParams

PLAN_SCHEMA_VERSION = "nsched-s18-two-phase-plan/v1"
RESCORE_SCHEMA_VERSION = "nsched-s18-two-phase-rescore/v1"
VARIANT_KIND = "two_phase_schedule"
PLAN_LEVELS: tuple[Literal["L-a", "L-b"], ...] = ("L-a", "L-b")
Level = Literal["L-a", "L-b"]
Roster = Mapping[tuple[Any, Any], str]


def _problem(bundle: Mapping[str, Any]) -> ValidatedProblem:
    parsed = parse_problem(bundle["payload"])
    if parsed.problem is None:
        raise ValueError(f"spike input payload is invalid: {parsed.issues!r}")
    if bundle.get("fingerprint") != fingerprint(parsed.problem):
        raise ValueError("spike input fingerprint does not match its payload")
    return parsed.problem


def _workload(problem: ValidatedProblem) -> tuple[str, WorkloadParams]:
    rules = [
        (rule.id, params)
        for rule in problem.rules
        if rule.priority == "high" and isinstance(params := problem.params[rule.id], WorkloadParams)
    ]
    if len(rules) != 1:
        raise ValueError("two-phase planning needs exactly one high T09 rule")
    return rules[0]


def _fairness_rule_id(problem: ValidatedProblem) -> str:
    """The one high T10 rule counted over every horizon day (nights in the pressure case)."""
    all_days = frozenset(ProblemIndex.build(problem).dates)
    ids = [
        rule.id
        for rule in problem.rules
        if rule.priority == "high"
        and isinstance(params := problem.params[rule.id], FairnessParams)
        and frozenset(resolve_dates(params.dates, problem)) == all_days
    ]
    if len(ids) != 1:
        raise ValueError("two-phase planning needs exactly one all-date high T10 rule")
    return ids[0]


def _fairness_codes(problem: ValidatedProblem) -> frozenset[str]:
    params = problem.params[_fairness_rule_id(problem)]
    assert isinstance(params, FairnessParams)
    return resolve_shifts(params.shifts, problem)


def work_day_caps(problem: ValidatedProblem) -> dict[str, int]:
    """Cap = ceil(pro-rated target shifts) + ceil(tolerance shifts) + 1 for T09 members."""
    _, params = _workload(problem)
    index = ProblemIndex.build(problem)
    tolerance = math.ceil(Fraction(params.tolerance_minutes, 480))
    return {
        staff_id: math.ceil(Fraction(index.prorated_target(staff_id, params.target_minutes), 480))
        + tolerance
        + 1
        for staff_id in sorted(resolve_staff(params.staff, problem))
    }


def _targets_from_counts(
    problem: ValidatedProblem, counts: Mapping[tuple[str, str, int], int]
) -> dict[str, dict[str, int]]:
    work = {shift.code for shift in problem.shift_types if shift.state == "work"}
    fair = _fairness_codes(problem)
    return {
        staff_id: {
            "work_days": sum(
                v for (s, code, _), v in counts.items() if s == staff_id and code in work
            ),
            "fairness_count": sum(
                v for (s, code, _), v in counts.items() if s == staff_id and code in fair
            ),
        }
        for staff_id in work_day_caps(problem)
    }


def targets_from_roster(problem: ValidatedProblem, roster: Roster) -> dict[str, dict[str, int]]:
    """The same per-member targets read from a complete roster (for round-trip checks)."""
    work = {shift.code for shift in problem.shift_types if shift.state == "work"}
    fair = _fairness_codes(problem)
    return {
        staff_id: {
            "work_days": sum(
                1 for (s, _), code in roster.items() if s == staff_id and code in work
            ),
            "fairness_count": sum(
                1 for (s, _), code in roster.items() if s == staff_id and code in fair
            ),
        }
        for staff_id in work_day_caps(problem)
    }


def _options_record(options: CountSolveOptions) -> dict[str, Any]:
    return {
        "per_call_time_limit_s": options.per_call_time_limit_s,
        "total_time_limit_s": options.per_call_time_limit_s,
        "workers": options.workers,
        "search_seed": options.search_seed,
    }


def run_phase_one(bundle: Mapping[str, Any], *, options: CountSolveOptions) -> dict[str, Any]:
    """Uncapped count bounds for reference, then the capped high-objective plan."""
    problem = _problem(bundle)
    relaxation = build_count_relaxation(problem)
    caps = work_day_caps(problem)
    lower = {
        objective: _encode_result(
            relaxation,
            solve_count_relaxation(relaxation, objective=objective, options=options),
        )
        for objective in ("hours", "high")
    }
    capped = solve_count_relaxation(
        relaxation, objective="high", options=options, work_day_caps=caps
    )
    targets = (
        None if capped.solution is None else _targets_from_counts(problem, capped.solution.counts)
    )
    return {
        "schema_version": PLAN_SCHEMA_VERSION,
        "input": {"case_id": bundle["case_id"], "fingerprint": bundle["fingerprint"]},
        "parameters": _options_record(options),
        "workload_rule_id": _workload(problem)[0],
        "fairness_rule_id": _fairness_rule_id(problem),
        "caps": caps,
        "lower_bounds": lower,
        "capped_high": _encode_result(relaxation, capped),
        "targets": targets,
    }


def validate_phase_one(plan: Mapping[str, Any], bundle: Mapping[str, Any]) -> None:
    """Recompute every count score, the caps, and the targets from the problem alone."""
    problem = _problem(bundle)
    if plan.get("schema_version") != PLAN_SCHEMA_VERSION:
        raise ValueError("unsupported two-phase plan schema")
    if plan.get("input") != {"case_id": bundle["case_id"], "fingerprint": bundle["fingerprint"]}:
        raise ValueError("two-phase plan is bound to another input")
    if plan.get("fairness_rule_id") != _fairness_rule_id(problem):
        raise ValueError("two-phase plan names the wrong fairness rule")
    if plan.get("workload_rule_id") != _workload(problem)[0]:
        raise ValueError("two-phase plan names the wrong workload rule")
    caps = work_day_caps(problem)
    if plan.get("caps") != caps:
        raise ValueError("two-phase plan caps differ from the declared formula")
    parameters = plan.get("parameters")
    if not isinstance(parameters, Mapping):
        raise ValueError("two-phase plan has no parameters")
    domains = _allowed_domains(problem)
    classes = _date_classes(problem)
    lower = plan.get("lower_bounds")
    if not isinstance(lower, Mapping) or set(lower) != {"hours", "high"}:
        raise ValueError("two-phase plan lacks its uncapped lower bounds")
    for objective in ("hours", "high"):
        _validate_result(
            lower[objective],
            problem,
            domains,
            classes,
            objective=objective,
            run_parameters=parameters,
        )
    capped = plan.get("capped_high")
    score = _validate_result(
        capped, problem, domains, classes, objective="high", run_parameters=parameters
    )
    if score is None:
        if plan.get("targets") is not None:
            raise ValueError("a plan without a capped solution cannot carry targets")
        return
    assert isinstance(capped, Mapping)
    counts = _decode_counts(capped["count_solution"], problem, classes)
    work = {shift.code for shift in problem.shift_types if shift.state == "work"}
    for staff_id, cap in caps.items():
        worked = sum(v for (s, code, _), v in counts.items() if s == staff_id and code in work)
        if worked > cap:
            raise ValueError(f"capped plan exceeds the work-day cap for {staff_id}")
    if plan.get("targets") != _targets_from_counts(problem, counts):
        raise ValueError("two-phase targets differ from the capped count solution")


def plan_sha256(value: object) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _count_rules(
    bundle: Mapping[str, Any],
    problem: ValidatedProblem,
    targets: Mapping[str, Mapping[str, int]],
    level: Level,
) -> list[dict[str, Any]]:
    if level not in PLAN_LEVELS:
        raise ValueError(f"unknown two-phase level {level!r}")
    if set(targets) != set(work_day_caps(problem)):
        raise ValueError("two-phase targets must cover exactly the T09 members")
    fair_id = _fairness_rule_id(problem)
    fair_raw = next(rule for rule in bundle["payload"]["rules"] if rule["id"] == fair_id)
    rules: list[dict[str, Any]] = []
    for staff_id in sorted(targets):
        target = targets[staff_id]
        rules.append(
            {
                "id": f"spike-work-{staff_id}",
                "template": "T06",
                "priority": "hard",
                "business_label": "判定实验：整月上班天数",
                "params": {
                    "staff": {"ids": [staff_id]},
                    "basis": "work_days",
                    "window": "horizon",
                    "min": target["work_days"],
                    "max": target["work_days"],
                },
            }
        )
        if level == "L-a":
            rules.append(
                {
                    "id": f"spike-fair-{staff_id}",
                    "template": "T06",
                    "priority": "hard",
                    "business_label": "判定实验：整月公平班种次数",
                    "params": {
                        "staff": {"ids": [staff_id]},
                        "basis": "shifts",
                        "shifts": deepcopy(fair_raw["params"]["shifts"]),
                        "window": "horizon",
                        "min": target["fairness_count"],
                        "max": target["fairness_count"],
                    },
                }
            )
    return rules


def schedule_variant_bundle(
    bundle: Mapping[str, Any],
    targets: Mapping[str, Mapping[str, int]],
    *,
    level: Level,
    plan_digest: str,
) -> dict[str, Any]:
    """The original input plus namespaced hard counters pinning the plan's counts."""
    problem = _problem(bundle)
    payload = deepcopy(dict(bundle["payload"]))
    payload["rules"] = [*payload["rules"], *_count_rules(bundle, problem, targets, level)]
    parsed = parse_problem(payload)
    if parsed.problem is None:
        raise ValueError(f"two-phase variant is invalid: {parsed.issues!r}")
    return {
        "schema_version": bundle["schema_version"],
        "case_id": f"{bundle['case_id']}-twophase-{level}",
        "data_seed": bundle["data_seed"],
        "fingerprint": fingerprint(parsed.problem),
        "generator": deepcopy(bundle.get("generator")),
        "variant": {
            "kind": VARIANT_KIND,
            "level": level,
            "base_case_id": bundle["case_id"],
            "base_fingerprint": bundle["fingerprint"],
            "fairness_rule_id": _fairness_rule_id(problem),
            "plan_digest": plan_digest,
        },
        "payload": payload,
    }


def validate_schedule_variant(
    bundle: Mapping[str, Any],
    targets: Mapping[str, Mapping[str, int]],
    variant: Mapping[str, Any],
    *,
    plan_digest: str,
) -> None:
    level = variant.get("variant", {}).get("level")
    if level not in PLAN_LEVELS:
        raise ValueError("two-phase variant has no declared level")
    expected = schedule_variant_bundle(bundle, targets, level=level, plan_digest=plan_digest)
    if dict(variant) != expected:
        raise ValueError("two-phase variant differs from its declared count rules")


def rescore_roster(bundle: Mapping[str, Any], roster: Roster) -> dict[str, Any]:
    """Independent checker on the original input: hard violations and soft quality."""
    problem = _problem(bundle)
    evaluation = evaluate(problem, dict(roster))
    soft = {
        rule.id: evaluation.measures[rule.id]
        for rule in sorted(problem.rules, key=lambda item: item.id)
        if rule.priority != "hard"
    }
    return {
        "schema_version": RESCORE_SCHEMA_VERSION,
        "input": {"case_id": bundle["case_id"], "fingerprint": bundle["fingerprint"]},
        "hard_violations": len(evaluation.violations),
        "soft_measures": soft,
        "objective_vector": objective_vector(problem, soft),
    }


def rescore_trial(bundle: Mapping[str, Any], artifact: Mapping[str, Any]) -> dict[str, Any] | None:
    """Rescore a trial's final roster on ``bundle``; ``None`` when nothing was returned."""
    if not artifact.get("publishable"):
        return None
    run_bundle = artifact["run_bundle"]
    final = next(item for item in reversed(run_bundle["snapshots"]) if item["kind"] == "final")
    roster = _decode_roster(
        _problem(bundle),
        final["roster"],
        label="final",
        encoding=run_bundle.get("roster_encoding", "cells"),
    )
    return rescore_roster(bundle, roster)
