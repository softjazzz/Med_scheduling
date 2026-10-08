"""Feasibility solving (S01 AC-15 .. AC-19; constraint model 4.2 stage 1).

S01 has hard constraints only, so a found solution is reported as ``feasible``:
no objective was optimized and nothing is claimed to be optimal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

import ortools
from ortools.sat.python import cp_model

from nsched_engine.check import Violation, check
from nsched_engine.compile import ModelBuilder
from nsched_engine.problem.validate import ValidatedProblem

Status = Literal["optimal", "feasible", "infeasible", "unknown", "error"]


@dataclass(frozen=True)
class SolveOptions:
    time_limit_s: float = 10.0
    workers: int = 8
    seed: int = 0
    diagnose: bool = True
    diagnose_time_limit_s: float = 10.0


@dataclass(frozen=True)
class SolveResult:
    status: Status
    roster: dict[tuple[str, date], str] | None
    publishable: bool
    message: str
    violations: tuple[Violation, ...] = ()
    diagnosis: Any = None  # nsched_engine.diagnose.Diagnosis, set when infeasible
    stats: dict[str, Any] = field(default_factory=dict)


def configure(solver: cp_model.CpSolver, time_limit_s: float, workers: int, seed: int) -> None:
    solver.parameters.max_time_in_seconds = time_limit_s
    solver.parameters.num_workers = workers
    solver.parameters.random_seed = seed


def solve(problem: ValidatedProblem, options: SolveOptions | None = None) -> SolveResult:
    options = options or SolveOptions()
    soft = [r.id for r in problem.rules if r.priority != "hard"]
    if soft:  # temporary guard until S02 phase 4 implements tiered optimisation
        return SolveResult(
            "error", None, False, f"soft rules are not supported yet: {', '.join(soft)}"
        )
    builder = ModelBuilder(problem).build()
    solver = cp_model.CpSolver()
    configure(solver, options.time_limit_s, options.workers, options.seed)
    status = solver.solve(builder.model)
    stats = {
        "num_variables": len(builder.x),
        "num_constraints": len(builder.model.proto.constraints),
        "wall_time_s": solver.wall_time,
        "ortools_version": ortools.__version__,
        "workers": options.workers,
        "seed": options.seed,
        "time_limit_s": options.time_limit_s,
        "cp_sat_status": solver.status_name(status),
    }

    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        roster = {
            (staff_id, builder.index.dates[day]): code
            for (staff_id, day, code), var in builder.x.items()
            if solver.boolean_value(var)
        }
        violations = check(problem, roster)
        if violations:
            return SolveResult(
                "error",
                None,
                False,
                f"internal error: solution failed independent check ({len(violations)} issues)",
                violations=violations,
                stats=stats,
            )
        return SolveResult("feasible", roster, True, "all hard rules satisfied", stats=stats)

    if status == cp_model.INFEASIBLE:
        diagnosis = None
        if options.diagnose:
            from nsched_engine.diagnose import diagnose

            diagnosis = diagnose(problem, options)
        return SolveResult(
            "infeasible",
            None,
            False,
            "hard rules cannot all be satisfied",
            diagnosis=diagnosis,
            stats=stats,
        )

    if status == cp_model.UNKNOWN:
        return SolveResult(
            "unknown",
            None,
            False,
            f"time limit of {options.time_limit_s}s reached without a solution or proof",
            stats=stats,
        )

    return SolveResult(
        "error", None, False, f"solver returned {solver.status_name(status)}", stats=stats
    )
