"""CP-SAT model construction (constraint model 4.1; S01 plan 3; S02 plan 2, 4).

Variables ``x[s, i, t]`` exist only for allowed (staff, horizon day, shift) cells.
History days (negative positions on the extended axis) are constants taken from
``history.tail``. Structural rules (T01, must-rest days, fixed cells) are never
relaxed.

Every rule adds its constraints through ``le`` / ``ge`` (or penalty helpers):
hard rules become constraints; soft rules get an exact slack ``max(0, excess)``
registered as the rule's violation amount (S02 spec section 3), so the solver's
measure always equals the independent checker's measure.

In ``diagnostic`` mode only hard rules are compiled, each guarded by its own
assumption literal, and T03/T04 become explicit guarded constraints instead of
domain filtering.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date

from ortools.sat.python import cp_model

from nsched_engine.index import ProblemIndex
from nsched_engine.problem.models import DateSelector, RuleInstance
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import date_matches, resolve_dates, resolve_shifts, resolve_staff
from nsched_engine.templates.params import (
    AvailabilityParams,
    CounterParams,
    CoverageParams,
    EligibilityParams,
    FairnessParams,
    PairingParams,
    PatternOccurrenceParams,
    PreferenceParams,
    RunLengthParams,
    StabilityParams,
    TemplateParams,
    TransitionForbid,
    TransitionMinRest,
    TransitionSequence,
    WorkloadParams,
)

Key = tuple[str, int, str]
Term = cp_model.IntVar | int
MINUTES_PER_DAY = 24 * 60
TIERS = ("high", "normal", "low")


@dataclass(frozen=True)
class ModelCounts:
    model_variables_total: int
    model_boolean_variables: int
    model_integer_variables: int
    model_constraints_total: int

    def plus(self, other: ModelCounts) -> ModelCounts:
        return ModelCounts(
            self.model_variables_total + other.model_variables_total,
            self.model_boolean_variables + other.model_boolean_variables,
            self.model_integer_variables + other.model_integer_variables,
            self.model_constraints_total + other.model_constraints_total,
        )


def model_counts(model: cp_model.CpModel) -> ModelCounts:
    """Count raw proto variables by their encoded domain and all constraints."""
    return _model_counts_since(model, variable_offset=0, constraint_offset=0)


def _model_counts_since(
    model: cp_model.CpModel,
    *,
    variable_offset: int,
    constraint_offset: int,
) -> ModelCounts:
    """Count proto items appended after the supplied offsets."""
    variables = model.proto.variables
    booleans = sum(
        len(variables[index].domain) == 2
        and variables[index].domain[0] == 0
        and variables[index].domain[1] == 1
        for index in range(variable_offset, len(variables))
    )
    variable_count = len(variables) - variable_offset
    return ModelCounts(
        model_variables_total=variable_count,
        model_boolean_variables=booleans,
        model_integer_variables=variable_count - booleans,
        model_constraints_total=len(model.proto.constraints) - constraint_offset,
    )


class ModelBuilder:
    def __init__(
        self,
        problem: ValidatedProblem,
        *,
        diagnostic: bool = False,
        only_rules: frozenset[str] | None = None,
        collect_model_stats: bool = False,
    ) -> None:
        self.problem = problem
        self.index = ProblemIndex.build(problem)
        self.diagnostic = diagnostic
        self.collect_model_stats = collect_model_stats
        self.rules = tuple(
            r
            for r in problem.rules
            if (only_rules is None or r.id in only_rules)
            and (not diagnostic or r.priority == "hard")
        )
        self.model = cp_model.CpModel()
        self.x: dict[Key, cp_model.IntVar] = {}
        self.oncall_x: dict[Key, cp_model.IntVar] = {}
        self.assumptions: dict[str, cp_model.IntVar] = {}
        self.penalties: dict[str, list[cp_model.LinearExprT]] = defaultdict(list)
        self.staff_ids = tuple(s.id for s in problem.staff)
        self.codes = tuple(s.code for s in problem.shift_types if s.slot == "primary")
        self.oncall_codes = tuple(s.code for s in problem.shift_types if s.slot != "primary")
        self.n = len(self.index.dates)
        self.offset = self.index.offset
        self.base_model_counts = ModelCounts(0, 0, 0, 0)
        self.template_model_deltas: dict[str, ModelCounts] = {}

    # -- public ----------------------------------------------------------------------------

    def build(self) -> ModelBuilder:
        self._create_variables()
        self._daily_state()
        if self.oncall_codes or self.index.oncall_only_codes:
            self._route_a_constraints()
        if self.collect_model_stats:
            self.base_model_counts = model_counts(self.model)
        for rule in self.rules:
            before_shape = (
                (len(self.model.proto.variables), len(self.model.proto.constraints))
                if self.collect_model_stats
                else None
            )
            if self.diagnostic:
                self.assumptions[rule.id] = self.model.new_bool_var(f"assume[{rule.id}]")
            params = self.problem.params[rule.id]
            _COMPILERS[rule.template](self, rule, params)
            if before_shape is not None:
                delta = _model_counts_since(
                    self.model,
                    variable_offset=before_shape[0],
                    constraint_offset=before_shape[1],
                )
                existing = self.template_model_deltas.get(rule.template, ModelCounts(0, 0, 0, 0))
                self.template_model_deltas[rule.template] = existing.plus(delta)
        return self

    def var(self, staff_id: str, day: int, code: str) -> cp_model.IntVar | None:
        return self.x.get((staff_id, day, code))

    def oncall_var(self, staff_id: str, day: int, code: str) -> cp_model.IntVar | None:
        return self.oncall_x.get((staff_id, day, code))

    def vars_for(self, staff_id: str, day: int, codes: frozenset[str]) -> list[cp_model.IntVar]:
        found = [
            v for c in self.codes if c in codes if (v := self.var(staff_id, day, c)) is not None
        ]
        if self.oncall_codes:
            found.extend(
                v
                for c in self.oncall_codes
                if c in codes
                if (v := self.oncall_var(staff_id, day, c)) is not None
            )
        return found

    def terms(self, staff_id: str, pos: int, codes: frozenset[str]) -> list[Term]:
        """0/1 terms for 'staff works one of codes' at an extended-axis position."""
        if pos < 0:
            code = self.index.tail_code(staff_id, self.index.ext_date(pos))
            return [1] if code in codes else []
        return list(self.vars_for(staff_id, pos, codes))

    def measure(self, rule_id: str) -> cp_model.LinearExprT:
        return sum(self.penalties.get(rule_id, []))

    def tier_objective(
        self, tier: str, rule_ids: frozenset[str] | None = None
    ) -> cp_model.LinearExprT | None:
        parts = [
            r.weight * self.measure(r.id)
            for r in self.rules
            if r.priority == tier
            and (rule_ids is None or r.id in rule_ids)
            and self.penalties.get(r.id)
        ]
        return sum(parts) if parts else None

    # -- variables and structural rules -------------------------------------------------------

    def _create_variables(self) -> None:
        fixed = {(f.staff_id, f.date): f.shift_code for f in self.problem.fixed}
        denied = self._filtered_cells() if not self.diagnostic else set()
        for staff_id in self.staff_ids:
            for i, day in enumerate(self.index.dates):
                must_rest = self.index.must_rest(staff_id, day)
                for code in self.codes:
                    if must_rest and self.index.shifts[code].state == "work":
                        continue
                    if (staff_id, day) in fixed and fixed[(staff_id, day)] != code:
                        continue
                    if (staff_id, i, code) in denied:
                        continue
                    self.x[(staff_id, i, code)] = self.model.new_bool_var(
                        f"x[{staff_id},{day.isoformat()},{code}]"
                    )
                for code in self.oncall_codes:
                    if must_rest:
                        continue
                    self.oncall_x[(staff_id, i, code)] = self.model.new_bool_var(
                        f"oc[{staff_id},{day.isoformat()},{code}]"
                    )
        for oc_fixed in self.problem.model.oncall_fixed:
            if oc_fixed.date in self.index._day_of:
                d_idx = self.index.day(oc_fixed.date)
                var = self.oncall_var(oc_fixed.staff_id, d_idx, oc_fixed.shift_code)
                if var is not None:
                    self.model.add(var == 1)
                else:
                    self.model.add_bool_or([])

    def _filtered_cells(self) -> set[Key]:
        """Cells removed by hard T03/T04 rules in normal mode (domain filtering)."""
        removed: set[Key] = set()
        for rule in self.rules:
            if rule.priority == "hard":
                removed.update(self.forbidden_cells(self.problem.params[rule.id]))
        return removed

    def forbidden_cells(self, params: TemplateParams) -> Iterator[Key]:
        if isinstance(params, EligibilityParams):
            staff = resolve_staff(params.staff, self.problem)
            shifts = resolve_shifts(params.shifts, self.problem)
            for code in self.codes:
                if params.mode == "deny":
                    bad = code in shifts
                else:
                    bad = self.index.shifts[code].state == "work" and code not in shifts
                if bad:
                    for staff_id in staff:
                        for i in range(self.n):
                            yield staff_id, i, code
        elif isinstance(params, AvailabilityParams):
            staff = resolve_staff(params.staff, self.problem)
            work = self.index.work_codes
            for i, day in enumerate(self.index.dates):
                if any(r.start <= day <= r.end for r in params.ranges):
                    for staff_id in staff:
                        for code in work:
                            yield staff_id, i, code

    def _daily_state(self) -> None:
        for staff_id in self.staff_ids:
            for i in range(self.n):
                cell = [v for c in self.codes if (v := self.var(staff_id, i, c)) is not None]
                if cell:
                    self.model.add_exactly_one(cell)
                else:
                    self.model.add_bool_or([])  # no allowed state: infeasible

    def _shifts_overlap(self, code_a: str, code_b: str, day_delta: int = 0) -> bool:
        sa = self.index.shifts[code_a]
        sb = self.index.shifts[code_b]
        shift_offset = day_delta * MINUTES_PER_DAY
        for seg_a in sa.segments:
            ba, ea = seg_a.absolute_minutes()
            for seg_b in sb.segments:
                bb, eb = seg_b.absolute_minutes()
                bb += shift_offset
                eb += shift_offset
                if ba < eb and bb < ea:
                    return True
        return False

    def _route_a_constraints(self) -> None:
        """Route A structural rules: ONCALL_ONLY biconditional, whitelist, and segment overlap."""
        rest_block_codes = tuple(
            c
            for c in self.codes
            if self.index.shifts[c].state == "rest" or self.index.counts_as_rest_day(c)
        )
        placeholder_codes = tuple(self.index.oncall_only_codes)
        work_codes = tuple(self.index.work_codes)
        by_slot: dict[str, tuple[str, ...]] = {
            slot: tuple(c for c in self.oncall_codes if self.index.shifts[c].slot == slot)
            for slot in ("standby", "oncall_tier2", "oncall_tier3")
        }
        allow_t2_t3 = self.problem.model.emergency_allow_tier2_tier3

        # Precompute overlapping pairs involving at least one on-call shift.
        same_day_oc_pairs: list[tuple[str, str]] = []
        for idx_a, ca in enumerate(self.oncall_codes):
            for cb in self.oncall_codes[idx_a + 1 :]:
                if self._shifts_overlap(ca, cb, 0):
                    same_day_oc_pairs.append((ca, cb))
        same_day_prim_oc: list[tuple[str, str]] = [
            (cp, co)
            for cp in work_codes
            for co in self.oncall_codes
            if self._shifts_overlap(cp, co, 0)
        ]
        next_day_pairs: list[tuple[tuple[str, bool], tuple[str, bool]]] = []
        for cp in work_codes:
            for co in self.oncall_codes:
                if self._shifts_overlap(cp, co, 1):
                    next_day_pairs.append(((cp, True), (co, False)))
                if self._shifts_overlap(co, cp, 1):
                    next_day_pairs.append(((co, False), (cp, True)))
        for co1 in self.oncall_codes:
            for co2 in self.oncall_codes:
                if self._shifts_overlap(co1, co2, 1):
                    next_day_pairs.append(((co1, False), (co2, False)))

        for staff_id in self.staff_ids:
            for i in range(self.n):
                all_oc = [
                    v
                    for c in self.oncall_codes
                    if (v := self.oncall_var(staff_id, i, c)) is not None
                ]
                if not all_oc:
                    for ph in placeholder_codes:
                        if (v := self.var(staff_id, i, ph)) is not None:
                            self.model.add(v == 0)
                    continue

                # Per-slot at most one on-call shift
                slot_vars: dict[str, list[cp_model.IntVar]] = {}
                for slot, codes in by_slot.items():
                    vs = [v for c in codes if (v := self.oncall_var(staff_id, i, c)) is not None]
                    slot_vars[slot] = vs
                    if len(vs) > 1:
                        self.model.add(sum(vs) <= 1)

                # has_oncall[s, i] == 1 iff any on-call shift is active
                has_oc = self.model.new_bool_var(f"has_oc[{staff_id},{i}]")
                for v in all_oc:
                    self.model.add(has_oc >= v)
                self.model.add(has_oc <= sum(all_oc))

                # Forward: any on-call forbids rest-day primary shifts
                for rc in rest_block_codes:
                    if (rv := self.var(staff_id, i, rc)) is not None:
                        self.model.add(has_oc + rv <= 1)

                # Backward: ONCALL_ONLY placeholder requires at least one on-call shift
                for ph in placeholder_codes:
                    if (pv := self.var(staff_id, i, ph)) is not None:
                        self.model.add(pv <= has_oc)

                # Whitelist & emergency toggle
                work_vs = [v for c in work_codes if (v := self.var(staff_id, i, c)) is not None]
                sb_vs = slot_vars["standby"]
                t2_vs = slot_vars["oncall_tier2"]
                t3_vs = slot_vars["oncall_tier3"]
                if work_vs and t3_vs:
                    self.model.add(sum(work_vs) + sum(t3_vs) <= 1)
                if sb_vs and t3_vs:
                    self.model.add(sum(sb_vs) + sum(t3_vs) <= 1)
                if not allow_t2_t3 and t2_vs and t3_vs:
                    self.model.add(sum(t2_vs) + sum(t3_vs) <= 1)
                # At most 2 active work/on-call assignments per day
                self.model.add(sum(work_vs) + sum(all_oc) <= 2)

                # Same-day segment overlaps
                for cp, co in same_day_prim_oc:
                    vp = self.var(staff_id, i, cp)
                    vo = self.oncall_var(staff_id, i, co)
                    if vp is not None and vo is not None:
                        self.model.add(vp + vo <= 1)
                for ca, cb in same_day_oc_pairs:
                    va = self.oncall_var(staff_id, i, ca)
                    vb = self.oncall_var(staff_id, i, cb)
                    if va is not None and vb is not None:
                        self.model.add(va + vb <= 1)

                # Cross-midnight (day i vs day i+1) segment overlaps
                if i + 1 < self.n:
                    for (c1, is_p1), (c2, is_p2) in next_day_pairs:
                        v1 = (
                            self.var(staff_id, i, c1) if is_p1 else self.oncall_var(staff_id, i, c1)
                        )
                        v2 = (
                            self.var(staff_id, i + 1, c2)
                            if is_p2
                            else self.oncall_var(staff_id, i + 1, c2)
                        )
                        if v1 is not None and v2 is not None:
                            self.model.add(v1 + v2 <= 1)

    # -- constraint helpers -------------------------------------------------------------------

    def soft(self, rule: RuleInstance) -> bool:
        return rule.priority != "hard"

    def enforce(self, ct: cp_model.Constraint, rule: RuleInstance) -> None:
        if self.diagnostic:
            ct.only_enforce_if(self.assumptions[rule.id])

    def require_false(self, rule: RuleInstance) -> None:
        self.enforce(self.model.add_bool_or([]), rule)

    def penalize(self, rule: RuleInstance, amount: cp_model.LinearExprT) -> None:
        self.penalties[rule.id].append(amount)

    def broken(self, rule: RuleInstance, amount: int) -> None:
        """A constant violation: infeasible if hard, a fixed penalty if soft."""
        if self.soft(rule):
            self.penalize(rule, amount)
        else:
            self.require_false(rule)

    def le(
        self, pos: Sequence[Term], rhs: int, rule: RuleInstance, neg: Sequence[Term] = ()
    ) -> None:
        """Σpos − Σneg ≤ rhs (terms are 0/1). Soft: penalty = max(0, Σpos − Σneg − rhs)."""
        expr = sum(pos) - sum(neg)
        if isinstance(expr, int):
            if expr > rhs:
                self.broken(rule, expr - rhs)
            return
        upper = len(pos) - rhs
        if upper <= 0:
            return  # can never be violated
        if not self.soft(rule):
            self.enforce(self.model.add(expr <= rhs), rule)
            return
        slack = self.model.new_int_var(0, upper, "")
        self.model.add_max_equality(slack, [expr - rhs, 0])
        self.penalize(rule, slack)

    def ge(
        self, pos: Sequence[Term], rhs: int, rule: RuleInstance, neg: Sequence[Term] = ()
    ) -> None:
        """Σpos − Σneg ≥ rhs (terms are 0/1). Soft: penalty = max(0, rhs − Σpos + Σneg)."""
        expr = sum(pos) - sum(neg)
        if isinstance(expr, int):
            if expr < rhs:
                self.broken(rule, rhs - expr)
            return
        upper = rhs + len(neg)
        if upper <= 0:
            return
        if not self.soft(rule):
            self.enforce(self.model.add(expr >= rhs), rule)
            return
        slack = self.model.new_int_var(0, upper, "")
        self.model.add_max_equality(slack, [rhs - expr, 0])
        self.penalize(rule, slack)


# -- T02 - T04 ------------------------------------------------------------------------------------


def _coverage(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, CoverageParams)
    staff = sorted(resolve_staff(p.staff, b.problem))
    shifts = resolve_shifts(p.shifts, b.problem)
    for day in resolve_dates(p.dates, b.problem):
        i = b.index.day(day)
        cell_vars = [v for s in staff for v in b.vars_for(s, i, shifts)]
        if p.min is not None and p.min > 0:
            b.ge(cell_vars, p.min, rule)
        if p.max is not None:
            b.le(cell_vars, p.max, rule)


def _filtered(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    """T03/T04: hard -> domain filtering (normal) or guarded zero (diagnostic); soft -> cells."""
    cells = [b.x[k] for k in b.forbidden_cells(p) if k in b.x]
    if b.soft(rule):
        for cell in cells:
            b.penalize(rule, cell)
    elif b.diagnostic and cells:
        b.enforce(b.model.add(sum(cells) == 0), rule)


# -- T05 ----------------------------------------------------------------------------------------


def _rest_conflicts(b: ModelBuilder, hours: int) -> list[tuple[str, str]]:
    """Pairs (a on day d, b on day d+1) of work shifts leaving less than ``hours`` of rest."""
    limit = hours * 60
    spans = {
        code: [seg.absolute_minutes() for seg in shift.segments]
        for code, shift in b.index.shifts.items()
        if shift.state == "work"
    }
    pairs = []
    for first, first_spans in spans.items():
        latest_end = max(end for _, end in first_spans)
        for second, second_spans in spans.items():
            earliest_start = min(start for start, _ in second_spans) + MINUTES_PER_DAY
            if earliest_start - latest_end < limit:
                pairs.append((first, second))
    return pairs


def _transition(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, TransitionForbid | TransitionMinRest | TransitionSequence)
    staff = sorted(resolve_staff(p.staff, b.problem))
    first_pos = -b.offset
    if isinstance(p, TransitionForbid):
        before = resolve_shifts(p.from_shifts, b.problem)
        after = resolve_shifts(p.to_shifts, b.problem)
        for s in staff:
            for i in range(max(first_pos, -1), b.n - 1):
                first, second = b.terms(s, i, before), b.terms(s, i + 1, after)
                if first and second:
                    b.le(first + second, 1, rule)
    elif isinstance(p, TransitionMinRest):
        pairs = _rest_conflicts(b, p.min_rest_hours)
        for s in staff:
            for i in range(max(first_pos, -1), b.n - 1):
                for first_code, second_code in pairs:
                    first = b.terms(s, i, frozenset({first_code}))
                    second = b.terms(s, i + 1, frozenset({second_code}))
                    if first and second:
                        b.le(first + second, 1, rule)
    else:
        steps = [resolve_shifts(step, b.problem) for step in p.steps]
        for s in staff:
            for i in range(first_pos, b.n):
                trigger = b.terms(s, i, steps[0])
                if not trigger:
                    continue
                for k in range(1, len(steps)):
                    if i + k >= b.n:
                        break
                    if i + k < 0:
                        continue  # failing steps inside history are not counted
                    b.ge(b.terms(s, i + k, steps[k]), 0, rule, neg=trigger)


# -- T06 / T07 ------------------------------------------------------------------------------------


def _counter_windows(
    kind: str, positions: Sequence[int], dates: Sequence[date], size: int | None
) -> list[tuple[list[int], bool]]:
    """Windows as lists of positions, with an is_full flag."""
    if kind == "horizon":
        return [(list(positions), True)]
    if kind == "rolling":
        assert size is not None
        return [
            (list(positions[start : start + size]), True)
            for start in range(len(positions) - size + 1)
        ]
    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
    for pos, day in zip(positions, dates, strict=True):
        iso = day.isocalendar()
        key = (iso[0], iso[1]) if kind == "week" else (day.year, day.month)
        buckets[key].append(pos)
    out = []
    for (a, m), members in buckets.items():
        length = 7 if kind == "week" else calendar.monthrange(a, m)[1]
        out.append((members, len(members) == length))
    return out


def _minutes_terms(
    b: ModelBuilder, s: str, pos: int, codes: frozenset[str]
) -> list[cp_model.LinearExprT]:
    """Paid minutes worked at an extended-axis position, as weighted terms."""
    if pos < 0:
        code = b.index.tail_code(s, b.index.ext_date(pos))
        shift = b.index.shifts.get(code) if code in codes else None
        return [shift.paid_minutes] if shift is not None and shift.paid_minutes else []
    return [
        b.index.shifts[code].paid_minutes * var
        for code in b.codes
        if code in codes
        and b.index.shifts[code].paid_minutes
        and (var := b.var(s, pos, code)) is not None
    ]


def _bound_minutes(
    b: ModelBuilder,
    rule: RuleInstance,
    terms: list[cp_model.LinearExprT],
    top: int,
    low: int | None,
    high: int | None,
) -> None:
    """low <= Σterms <= high for weighted terms whose sum is at most ``top``.
    Soft: the penalty is the shortfall or excess in minutes (as T09)."""
    expr = sum(terms)
    for bound, over in ((high, True), (low, False)):
        if bound is None:
            continue
        if isinstance(expr, int):
            gap = expr - bound if over else bound - expr
            if gap > 0:
                b.broken(rule, gap)
            continue
        if (over and top <= bound) or (not over and bound <= 0):
            continue  # can never be violated
        if not b.soft(rule):
            b.enforce(b.model.add(expr <= bound if over else expr >= bound), rule)
            continue
        slack = b.model.new_int_var(0, max(top, bound), "")
        b.model.add_max_equality(slack, [expr - bound if over else bound - expr, 0])
        b.penalize(rule, slack)


def _counter(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, CounterParams)
    if p.basis == "minutes":
        _counter_minutes(b, rule, p)
        return
    if p.basis == "shifts":
        assert p.shifts is not None
        counted = resolve_shifts(p.shifts, b.problem)
    elif p.basis == "work_days":
        counted = frozenset(c for c in b.codes if b.index.counts_as_work_day(c))
    else:
        counted = frozenset(c for c in b.codes if b.index.counts_as_rest_day(c))
    positions = list(range(b.n)) if p.window == "horizon" else list(range(-b.offset, b.n))
    dates = [b.index.ext_date(pos) for pos in positions]
    windows = _counter_windows(p.window, positions, dates, p.window_days)
    for s in sorted(resolve_staff(p.staff, b.problem)):
        for members, full in windows:
            if members[-1] < 0:
                continue  # entirely in history
            employed = [pos for pos in members if b.index.is_employed(s, b.index.ext_date(pos))]
            terms = [t for pos in employed for t in b.terms(s, pos, counted)]
            if p.max is not None:
                b.le(terms, p.max, rule)
            known = all(
                pos >= 0 or b.index.tail_code(s, b.index.ext_date(pos)) is not None
                for pos in members
            )
            if p.min is not None and p.min > 0 and full and known and len(employed) == len(members):
                b.ge(terms, p.min, rule)


def _counter_minutes(b: ModelBuilder, rule: RuleInstance, p: CounterParams) -> None:
    codes = resolve_shifts(p.shifts, b.problem) if p.shifts is not None else frozenset(b.codes)
    longest = max((b.index.shifts[c].paid_minutes for c in codes), default=0)
    positions = list(range(b.n)) if p.window == "horizon" else list(range(-b.offset, b.n))
    dates = [b.index.ext_date(pos) for pos in positions]
    windows = _counter_windows(p.window, positions, dates, p.window_days)
    for s in sorted(resolve_staff(p.staff, b.problem)):
        for members, full in windows:
            if members[-1] < 0:
                continue  # entirely in history
            employed = [pos for pos in members if b.index.is_employed(s, b.index.ext_date(pos))]
            terms = [t for pos in employed for t in _minutes_terms(b, s, pos, codes)]
            known = all(
                pos >= 0 or b.index.tail_code(s, b.index.ext_date(pos)) is not None
                for pos in members
            )
            low = p.min if p.min and full and known and len(employed) == len(members) else None
            _bound_minutes(b, rule, terms, longest * len(employed), low, p.max)


def _run_length(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, RunLengthParams)
    shifts = resolve_shifts(p.shifts, b.problem)
    first = -b.offset
    for s in sorted(resolve_staff(p.staff, b.problem)):
        on = {pos: b.terms(s, pos, shifts) for pos in range(first, b.n)}
        blocked = {pos: b.index.blocked(s, b.index.ext_date(pos)) for pos in range(first, b.n)}
        if p.max_run is not None:
            width = p.max_run + 1
            for start in range(first, b.n - width + 1):
                if start + width - 1 < 0:
                    continue  # window entirely in history
                window = [t for pos in range(start, start + width) for t in on[pos]]
                b.le(window, p.max_run, rule)
        if p.min_run is not None and p.min_run > 1:
            for start in range(first, b.n):
                end = start + p.min_run - 1
                if (
                    start == first
                    or blocked[start - 1]
                    or end > b.n - 1
                    or any(blocked[pos] for pos in range(start, end + 1))
                ):
                    continue
                if start < 0 and any(not on[pos] for pos in range(start, 0)):
                    continue  # the run already broke inside history
                _short_run(b, rule, on, start, p.min_run)


def _short_run(
    b: ModelBuilder, rule: RuleInstance, on: dict[int, list[Term]], start: int, min_run: int
) -> None:
    """A run starting at ``start`` must continue for min_run days (one unit if it does not)."""
    begin = sum(on[start]) - sum(on[start - 1])
    gaps = [begin - sum(on[start + k]) for k in range(1, min_run)]
    if all(isinstance(g, int) for g in gaps):
        if any(isinstance(g, int) and g > 0 for g in gaps):
            b.broken(rule, 1)
        return
    if not b.soft(rule):
        for gap in gaps:
            if isinstance(gap, int):
                if gap > 0:
                    b.require_false(rule)
            else:
                b.enforce(b.model.add(gap <= 0), rule)
        return
    short = b.model.new_bool_var("")
    b.model.add_max_equality(short, [*gaps, 0])
    b.penalize(rule, short)


# -- T08 - T12 ------------------------------------------------------------------------------------


def _pairing(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, PairingParams)
    group_a = sorted(resolve_staff(p.staff_a, b.problem))
    group_b = sorted(resolve_staff(p.staff_b, b.problem))
    shifts = sorted(resolve_shifts(p.shifts, b.problem))
    days = [b.index.day(d) for d in resolve_dates(p.dates, b.problem)]
    if p.mode == "mentor":
        for mentee in group_a:
            for i in days:
                for code in shifts:
                    own = b.terms(mentee, i, frozenset({code}))
                    if not own:
                        continue
                    mentors = [
                        t for m in group_b if m != mentee for t in b.terms(m, i, frozenset({code}))
                    ]
                    b.le(own, 0, rule, neg=mentors)
        return
    pairs = sorted({(min(a, c), max(a, c)) for a in group_a for c in group_b if a != c})
    for a, c in pairs:
        for i in days:
            for code in shifts:
                ta, tc = b.terms(a, i, frozenset({code})), b.terms(c, i, frozenset({code}))
                if p.mode == "apart":
                    if ta and tc:
                        b.le(ta + tc, 1, rule)
                    continue
                diff = sum(ta) - sum(tc)
                if isinstance(diff, int):
                    if diff != 0:
                        b.broken(rule, 1)
                elif b.soft(rule):
                    mismatch = b.model.new_bool_var("")
                    b.model.add_abs_equality(mismatch, diff)
                    b.penalize(rule, mismatch)
                else:
                    b.enforce(b.model.add(diff == 0), rule)


def _workload(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, WorkloadParams)
    for s in sorted(resolve_staff(p.staff, b.problem)):
        target = b.index.prorated_target(s, p.target_minutes)
        total = sum(
            b.index.shifts[code].paid_minutes * var
            for i in range(b.n)
            for code in b.codes
            if b.index.shifts[code].paid_minutes and (var := b.var(s, i, code)) is not None
        )
        bound = max(target, b.n * MINUTES_PER_DAY)
        deviation = b.model.new_int_var(0, bound, "")
        b.model.add_abs_equality(deviation, total - target)
        if not b.soft(rule):
            b.enforce(b.model.add(deviation <= p.tolerance_minutes), rule)
            continue
        excess = b.model.new_int_var(0, bound, "")
        b.model.add_max_equality(excess, [deviation - p.tolerance_minutes, 0])
        b.penalize(rule, excess)


def _fairness(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, FairnessParams)
    if p.dates.monthly_nth_weekdays:
        monthly_only = DateSelector(monthly_nth_weekdays=p.dates.monthly_nth_weekdays)
        if not resolve_dates(monthly_only, b.problem):
            return
    shifts = resolve_shifts(p.shifts, b.problem)
    days = [b.index.day(d) for d in resolve_dates(p.dates, b.problem)]
    ledger = b.problem.model.history.ledgers.get(p.ledger_key or "", {})
    group = [
        s for s in sorted(resolve_staff(p.staff, b.problem)) if b.index.can_work_all_horizon(s)
    ]
    if len(group) < 2:
        return
    counts = []
    for s in group:
        offset = ledger.get(s, 0)
        count = b.model.new_int_var(offset, offset + len(days), "")
        b.model.add(count == sum(t for i in days for t in b.terms(s, i, shifts)) + offset)
        counts.append(count)
    low = min(ledger.get(s, 0) for s in group)
    high = max(ledger.get(s, 0) for s in group) + len(days)
    top = b.model.new_int_var(low, high, "")
    bottom = b.model.new_int_var(low, high, "")
    b.model.add_max_equality(top, counts)
    b.model.add_min_equality(bottom, counts)
    if not b.soft(rule):
        b.enforce(b.model.add(top - bottom <= p.max_spread), rule)
        return
    excess = b.model.new_int_var(0, high - low, "")
    b.model.add_max_equality(excess, [top - bottom - p.max_spread, 0])
    b.penalize(rule, excess)


def _preference(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, PreferenceParams)
    shifts = resolve_shifts(p.shifts, b.problem)
    for s in sorted(resolve_staff(p.staff, b.problem)):
        for day in resolve_dates(p.dates, b.problem):
            terms = b.terms(s, b.index.day(day), shifts)
            if p.kind == "avoid":
                for term in terms:
                    b.le([term], 0, rule)
            elif not b.index.must_rest(s, day):
                b.ge(terms, 1, rule)


def _stability(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, StabilityParams)
    staff = resolve_staff(p.staff, b.problem)
    days = set(resolve_dates(p.dates, b.problem))
    changed: dict[str, list[cp_model.LinearExprT]] = defaultdict(list)
    for cell in b.problem.model.baseline:
        if cell.staff_id not in staff or cell.date not in days:
            continue
        var = b.var(cell.staff_id, b.index.day(cell.date), cell.shift_code)
        changed[cell.staff_id].append(1 - var if var is not None else 1)
    for exprs in changed.values():
        for expr in exprs:
            b.penalize(rule, p.cell_weight * expr)
        if p.person_weight:
            person = b.model.new_bool_var("")
            b.model.add_max_equality(person, [*exprs, 0])
            b.penalize(rule, p.person_weight * person)


# -- T13 ---------------------------------------------------------------------------------------


def _pattern_match(
    b: ModelBuilder, staff_id: str, start: int, steps: Sequence[frozenset[str]]
) -> Term:
    """Exact 0/1 indicator that every consecutive pattern step matches."""
    states = [sum(b.terms(staff_id, start + offset, codes)) for offset, codes in enumerate(steps)]
    if any(isinstance(state, int) and state == 0 for state in states):
        return 0
    variable_states = [state for state in states if not isinstance(state, int)]
    if not variable_states:
        return 1
    matched = b.model.new_bool_var("")
    for state in variable_states:
        b.model.add(matched <= state)
    b.model.add(matched >= sum(states) - len(states) + 1)
    return matched


def _pattern_occurrence(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, PatternOccurrenceParams)
    if p.dates.monthly_nth_weekdays:
        monthly_only = DateSelector(monthly_nth_weekdays=p.dates.monthly_nth_weekdays)
        if not resolve_dates(monthly_only, b.problem):
            return
    positions = list(range(b.n)) if p.window == "horizon" else list(range(-b.offset, b.n))
    dates = [b.index.ext_date(pos) for pos in positions]
    windows = _counter_windows(p.window, positions, dates, p.window_days)
    steps = [resolve_shifts(step, b.problem) for step in p.steps]
    for staff_id in sorted(resolve_staff(p.staff, b.problem)):
        matches_by_start: dict[int, Term] = {}
        for members, full in windows:
            if not full or members[-1] < 0:
                continue
            if not all(b.index.is_employed(staff_id, b.index.ext_date(pos)) for pos in members):
                continue
            if not all(
                pos >= 0 or b.index.tail_code(staff_id, b.index.ext_date(pos)) is not None
                for pos in members
            ):
                continue
            matches: list[Term] = []
            for offset, start in enumerate(members):
                if offset + len(steps) > len(members) or not date_matches(
                    p.dates,
                    b.index.ext_date(start),
                    b.problem.horizon,
                ):
                    continue
                if start not in matches_by_start:
                    matches_by_start[start] = _pattern_match(b, staff_id, start, steps)
                matches.append(matches_by_start[start])
            b.ge(matches, p.min_occurrences, rule)


_COMPILERS = {
    "T02": _coverage,
    "T03": _filtered,
    "T04": _filtered,
    "T05": _transition,
    "T06": _counter,
    "T07": _run_length,
    "T08": _pairing,
    "T09": _workload,
    "T10": _fairness,
    "T11": _preference,
    "T12": _stability,
    "T13": _pattern_occurrence,
}
