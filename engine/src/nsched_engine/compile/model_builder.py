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
import math
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ortools.sat.python import cp_model

from nsched_engine.index import ProblemIndex, matches_external_night, shift_bounds
from nsched_engine.problem.models import (
    DateSelector,
    RuleInstance,
    Segment,
    ShiftSelector,
    StaffSelector,
)
from nsched_engine.problem.validate import ValidatedProblem
from nsched_engine.selectors import (
    date_matches,
    resolve_coverage_shifts,
    resolve_dates,
    resolve_shifts,
    resolve_staff,
)
from nsched_engine.templates.params import (
    AvailabilityParams,
    CounterParams,
    CoverageParams,
    DepartmentBalanceParams,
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
    TransitionMinShiftInterval,
    TransitionSequence,
    WorkloadParams,
)

Key = tuple[str, int, str]
WardKey = tuple[str, int, str, str]
Term = cp_model.IntVar | int
MINUTES_PER_DAY = 24 * 60
TIERS = ("dept_balance", "high", "normal", "low")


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
        self.xw: dict[WardKey, cp_model.IntVar] = {}
        self.is_multi_ward = self.index.is_multi_ward
        self.ward_ids = self.index.ward_ids
        self.allowed_wards: dict[str, tuple[str, ...]] = {
            s.id: self.index.allowed_wards(s.id) for s in problem.staff
        }
        self.assumptions: dict[str, cp_model.IntVar] = {}
        self.penalties: dict[str, list[cp_model.LinearExprT]] = defaultdict(list)
        self.staff_ids = tuple(s.id for s in problem.staff)
        self.codes = tuple(s.code for s in problem.shift_types if s.slot == "primary")
        self.oncall_codes = tuple(s.code for s in problem.shift_types if s.slot != "primary")
        self.active_oncall_codes = self._active_oncall_codes()
        self.n = len(self.index.dates)
        self.offset = self.index.offset
        self.base_model_counts = ModelCounts(0, 0, 0, 0)
        self.template_model_deltas: dict[str, ModelCounts] = {}

    # -- public ----------------------------------------------------------------------------

    def build(self) -> ModelBuilder:
        self._create_variables()
        if self.is_multi_ward:
            self._create_multi_ward_variables()
        self._daily_state()
        if self.oncall_codes or self.index.oncall_only_codes:
            self._route_a_constraints()
        if (
            self.problem.model.enforce_segment_overlap
            or self.oncall_codes
            or self.index.oncall_only_codes
            or self.problem.model.history.oncall_tail
        ):
            self._timeline_overlap_constraints()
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

    def ward_var(self, staff_id: str, day: int, ward_id: str, code: str) -> cp_model.IntVar | None:
        return self.xw.get((staff_id, day, ward_id, code))

    def ward_vars_for(
        self, staff_id: str, day: int, ward_id: str, codes: frozenset[str]
    ) -> list[cp_model.IntVar]:
        work_codes = self.index.work_codes
        found = [
            v
            for c in self.codes
            if c in codes and c in work_codes
            if (v := self.ward_var(staff_id, day, ward_id, c)) is not None
        ]
        if self.oncall_codes and self.index.staff[staff_id].home_ward_id == ward_id:
            found.extend(
                v
                for c in self.oncall_codes
                if c in codes
                if (v := self.oncall_var(staff_id, day, c)) is not None
            )
        return found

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
            day = self.index.ext_date(pos)
            code = self.index.tail_code(staff_id, day)
            found: list[Term] = [1] if code in codes else []
            found.extend(
                1
                for oc in self.index.oncall_tail_for(staff_id, day)
                if oc.shift_code in codes
                and (s := self.index.shifts.get(oc.shift_code)) is not None
                and s.slot == oc.slot
            )
            return found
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

    def _active_oncall_codes(self) -> tuple[str, ...]:
        """On-call shift codes actually demanded by locks or positive/explicit rules.

        Catalog standby/on-call shifts not referenced by any lock or positive rule must
        not get free zero-cost CP-SAT variables, otherwise the solver can hallucinate
        unrequested standby shifts on normal single-shift wards.
        """
        if not self.oncall_codes:
            return ()
        oncall_set = set(self.oncall_codes)
        active: set[str] = {
            oc.shift_code for oc in self.problem.model.oncall_fixed if oc.shift_code in oncall_set
        }
        for rule in self.rules:
            params = self.problem.params[rule.id]
            if isinstance(
                params,
                DepartmentBalanceParams | PairingParams | FairnessParams | StabilityParams,
            ):
                continue
            if isinstance(params, EligibilityParams) and params.mode == "deny":
                continue
            if isinstance(params, TransitionForbid | TransitionMinShiftInterval):
                continue
            if isinstance(params, TransitionSequence):
                # Trigger step (steps[0]) never demands assigning an on-call shift,
                # whereas follow-up steps (steps[1:]) require matching shifts when triggered.
                for step_sel in params.steps[1:]:
                    active.update(resolve_shifts(step_sel, self.problem) & oncall_set)
                continue
            if isinstance(params, CoverageParams):
                if params.min is not None and params.min > 0:
                    active.update(resolve_coverage_shifts(params.shifts, self.problem) & oncall_set)
                continue
            if isinstance(params, CounterParams) and (params.min is None or params.min == 0):
                continue
            if isinstance(params, RunLengthParams) and params.min_run is None:
                continue
            if isinstance(params, PreferenceParams) and params.kind == "avoid":
                continue
            for _name, sel in params.selectors():
                if not isinstance(sel, ShiftSelector):
                    continue
                active.update(resolve_shifts(sel, self.problem) & oncall_set)
        return tuple(c for c in self.oncall_codes if c in active)

    def _create_variables(self) -> None:
        fixed = {(f.staff_id, f.date): f.shift_code for f in self.problem.fixed}
        denied = self._filtered_cells() if not self.diagnostic else set()
        for staff_id in self.staff_ids:
            allowed_w = set(self.allowed_wards.get(staff_id, ()))
            home_w = self.index.staff[staff_id].home_ward_id
            for i, day in enumerate(self.index.dates):
                must_rest = self.index.must_rest(staff_id, day)
                for code in self.codes:
                    shift = self.index.shifts[code]
                    if must_rest and shift.state == "work":
                        continue
                    if (
                        self.is_multi_ward
                        and shift.ward_id is not None
                        and shift.state == "work"
                        and shift.ward_id not in allowed_w
                    ):
                        continue
                    if (staff_id, day) in fixed and fixed[(staff_id, day)] != code:
                        continue
                    if (staff_id, i, code) in denied:
                        continue
                    self.x[(staff_id, i, code)] = self.model.new_bool_var(
                        f"x[{staff_id},{day.isoformat()},{code}]"
                    )
                for code in self.oncall_codes:
                    shift = self.index.shifts[code]
                    if must_rest:
                        continue
                    if self.is_multi_ward and shift.ward_id is not None and shift.ward_id != home_w:
                        continue
                    if (staff_id, i, code) in denied:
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

    def _create_multi_ward_variables(self) -> None:
        """Linear ward-service split xw[s, i, w, c] with zero extra vars for single-ward staff."""
        work_codes = self.index.work_codes
        for staff_id in self.staff_ids:
            allowed = self.allowed_wards[staff_id]
            for i, day in enumerate(self.index.dates):
                for code in self.codes:
                    if code not in work_codes:
                        continue
                    x_var = self.var(staff_id, i, code)
                    if x_var is None:
                        continue
                    shift_ward = self.index.shifts[code].ward_id
                    if shift_ward is not None:
                        eff_allowed = (shift_ward,) if shift_ward in allowed else ()
                    else:
                        eff_allowed = allowed
                    if not eff_allowed:
                        self.model.add(x_var == 0)
                    elif len(eff_allowed) == 1:
                        self.xw[(staff_id, i, eff_allowed[0], code)] = x_var
                    else:
                        w_vars: list[cp_model.IntVar] = []
                        for ward_id in eff_allowed:
                            w_var = self.model.new_bool_var(
                                f"xw[{staff_id},{day.isoformat()},{ward_id},{code}]"
                            )
                            self.xw[(staff_id, i, ward_id, code)] = w_var
                            w_vars.append(w_var)
                        self.model.add(sum(w_vars) == x_var)
        for fixed_cell in self.problem.fixed:
            shift = self.index.shifts[fixed_cell.shift_code]
            if shift.slot != "primary" or shift.state != "work":
                continue
            day_idx = self.index.day(fixed_cell.date)
            target_ward = fixed_cell.ward_id or self.index.staff[fixed_cell.staff_id].home_ward_id
            if target_ward is None:
                self.model.add_bool_or([])
                continue
            w_var = self.ward_var(fixed_cell.staff_id, day_idx, target_ward, fixed_cell.shift_code)
            if w_var is not None:
                self.model.add(w_var == 1)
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
            active_days = [
                i
                for i, day in enumerate(self.index.dates)
                if params.ranges is None or any(r.contains(day) for r in params.ranges)
            ]
            if not active_days:
                return
            for code in self.codes:
                if params.mode == "deny":
                    bad = code in shifts
                else:
                    bad = self.index.shifts[code].state == "work" and code not in shifts
                if bad:
                    for staff_id in staff:
                        for i in active_days:
                            yield staff_id, i, code
            for code in self.oncall_codes:
                bad = code in shifts if params.mode == "deny" else code not in shifts
                if bad:
                    for staff_id in staff:
                        for i in active_days:
                            yield staff_id, i, code
        elif isinstance(params, AvailabilityParams):
            staff = resolve_staff(params.staff, self.problem)
            work = self.index.work_codes
            for i, day in enumerate(self.index.dates):
                if any(r.start <= day <= r.end for r in params.ranges):
                    for staff_id in staff:
                        for code in work:
                            yield staff_id, i, code
                        for code in self.oncall_codes:
                            yield staff_id, i, code

    def _daily_state(self) -> None:
        for staff_id in self.staff_ids:
            for i in range(self.n):
                cell = [v for c in self.codes if (v := self.var(staff_id, i, c)) is not None]
                if cell:
                    self.model.add_exactly_one(cell)
                else:
                    self.model.add_bool_or([])  # no allowed state: infeasible

    def _segments_overlap(
        self,
        segs_a: Sequence[Segment],
        segs_b: Sequence[Segment],
        day_delta: int = 0,
    ) -> bool:
        shift_offset = day_delta * MINUTES_PER_DAY
        for seg_a in segs_a:
            ba, ea = seg_a.absolute_minutes()
            for seg_b in segs_b:
                bb, eb = seg_b.absolute_minutes()
                bb += shift_offset
                eb += shift_offset
                if ba < eb and bb < ea:
                    return True
        return False

    def _shifts_overlap(self, code_a: str, code_b: str, day_delta: int = 0) -> bool:
        sa = self.index.shifts[code_a]
        sb = self.index.shifts[code_b]
        return self._segments_overlap(sa.segments, sb.segments, day_delta)

    def _route_a_constraints(self) -> None:
        """Route A structural rules: ONCALL_ONLY biconditional and daily whitelist."""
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

    def _timeline_overlap_constraints(self) -> None:
        """Full-timeline non-overlap across primary work and on-call shifts (delta 0..2 + tail)."""
        work_codes = tuple(self.index.work_codes)
        timeline_shifts: list[tuple[str, bool]] = [
            *((c, True) for c in work_codes),
            *((c, False) for c in self.oncall_codes),
        ]
        if not timeline_shifts:
            return

        pairs_by_delta: dict[int, list[tuple[tuple[str, bool], tuple[str, bool]]]] = {
            0: [],
            1: [],
            2: [],
        }
        for idx_a, (ca, is_pa) in enumerate(timeline_shifts):
            for cb, is_pb in timeline_shifts[idx_a + 1 :]:
                if is_pa and is_pb:
                    continue  # same-day primary shifts are mutually exclusive via T01
                if self._shifts_overlap(ca, cb, 0):
                    pairs_by_delta[0].append(((ca, is_pa), (cb, is_pb)))
        for delta in (1, 2):
            for ca, is_pa in timeline_shifts:
                for cb, is_pb in timeline_shifts:
                    if self._shifts_overlap(ca, cb, delta):
                        pairs_by_delta[delta].append(((ca, is_pa), (cb, is_pb)))

        def _get_var(
            staff_id: str, day_idx: int, code: str, is_prim: bool
        ) -> cp_model.IntVar | None:
            return (
                self.var(staff_id, day_idx, code)
                if is_prim
                else self.oncall_var(staff_id, day_idx, code)
            )

        for staff_id in self.staff_ids:
            # Horizon vs horizon
            for i in range(self.n):
                for delta in (0, 1, 2):
                    if i + delta >= self.n:
                        continue
                    for (c1, p1), (c2, p2) in pairs_by_delta[delta]:
                        v1 = _get_var(staff_id, i, c1, p1)
                        v2 = _get_var(staff_id, i + delta, c2, p2)
                        if v1 is not None and v2 is not None:
                            self.model.add(v1 + v2 <= 1)

            # History tail (start-2, start-1) vs horizon (0, 1)
            start_day = self.problem.horizon.start
            for hist_offset in (1, 2):
                hist_day = start_day - timedelta(days=hist_offset)
                hist_seg_lists: list[Sequence[Segment]] = []
                tail_code = self.index.tail_code(staff_id, hist_day)
                if tail_code is not None and self.index.shifts[tail_code].state == "work":
                    t_segs = self.index.shifts[tail_code].segments
                    if t_segs:
                        hist_seg_lists.append(t_segs)
                for oc in self.index.oncall_tail_for(staff_id, hist_day):
                    oc_segs: Sequence[Segment] = oc.segments
                    if not oc_segs:
                        oshift = self.index.shifts.get(oc.shift_code)
                        if oshift is not None and oshift.slot == oc.slot:
                            oc_segs = oshift.segments
                    if oc_segs:
                        hist_seg_lists.append(oc_segs)
                if not hist_seg_lists:
                    continue
                for i in range(min(2, self.n)):
                    delta = (self.index.dates[i] - hist_day).days
                    if delta < 1 or delta > 2:
                        continue
                    for hsegs in hist_seg_lists:
                        for c2, p2 in timeline_shifts:
                            if self._segments_overlap(hsegs, self.index.shifts[c2].segments, delta):
                                v2 = _get_var(staff_id, i, c2, p2)
                                if v2 is not None:
                                    self.model.add(v2 == 0)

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
    staff = [
        s for s in sorted(resolve_staff(p.staff, b.problem)) if b.index.staff[s].counts_for_coverage
    ]
    shifts = resolve_coverage_shifts(p.shifts, b.problem)
    multi_slot = len({b.index.shifts[c].slot for c in shifts}) > 1
    for day in resolve_dates(p.dates, b.problem):
        i = b.index.day(day)
        if not multi_slot:
            if p.ward_id is None:
                cell_vars = [v for s in staff for v in b.vars_for(s, i, shifts)]
            else:
                cell_vars = [v for s in staff for v in b.ward_vars_for(s, i, p.ward_id, shifts)]
        else:
            # Mixed primary+oncall or multi-slot coverage: count each staff member at most once
            # per day so 1 nurse holding e.g. D + SB is never double-counted as 2 people.
            cell_vars = []
            for s in staff:
                s_vars = (
                    b.vars_for(s, i, shifts)
                    if p.ward_id is None
                    else b.ward_vars_for(s, i, p.ward_id, shifts)
                )
                if not s_vars:
                    continue
                if len(s_vars) == 1:
                    cell_vars.append(s_vars[0])
                else:
                    covered = b.model.new_bool_var(f"cov[{rule.id},{s},{i}]")
                    b.model.add_max_equality(covered, s_vars)
                    cell_vars.append(covered)
        if p.min is not None and p.min > 0:
            b.ge(cell_vars, p.min, rule)
        if p.max is not None:
            b.le(cell_vars, p.max, rule)


def _filtered(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    """T03/T04: hard -> domain filtering (normal) or guarded zero (diagnostic); soft -> cells."""
    cells = [
        var
        for k in b.forbidden_cells(p)
        if (var := b.x.get(k) if k in b.x else b.oncall_x.get(k)) is not None
    ]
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


def _day_match_terms(
    b: ModelBuilder,
    staff_id: str,
    pos: int,
    codes: frozenset[str],
    cache: dict[tuple[str, int, frozenset[str]], list[Term]],
) -> list[Term]:
    """Boolean (0/1) match terms for 'staff holds >= 1 shift in codes on extended pos'.

    When active variables span multiple slots (e.g. primary + on-call), collapses them into
    a single BoolVar via ``add_max_equality`` so a multi-slot match counts as 1, never 2.
    """
    key = (staff_id, pos, codes)
    cached = cache.get(key)
    if cached is not None:
        return cached
    if pos < 0:
        terms = b.terms(staff_id, pos, codes)
        res: list[Term] = [1] if any(terms) else []
        cache[key] = res
        return res
    vars_list = b.vars_for(staff_id, pos, codes)
    if len(vars_list) <= 1:
        res = list(vars_list)
        cache[key] = res
        return res
    active_slots = {
        b.index.shifts[c].slot
        for c in codes
        if (
            b.var(staff_id, pos, c)
            if b.index.shifts[c].slot == "primary"
            else b.oncall_var(staff_id, pos, c)
        )
        is not None
    }
    if len(active_slots) <= 1:
        res = list(vars_list)
        cache[key] = res
        return res
    matched = b.model.new_bool_var(f"t05m[{staff_id},{pos}]")
    b.model.add_max_equality(matched, vars_list)
    res = [matched]
    cache[key] = res
    return res


def _transition(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(
        p, TransitionForbid | TransitionMinRest | TransitionSequence | TransitionMinShiftInterval
    )
    staff = sorted(resolve_staff(p.staff, b.problem))
    first_pos = -b.offset
    match_cache: dict[tuple[str, int, frozenset[str]], list[Term]] = {}
    if isinstance(p, TransitionForbid):
        before = resolve_shifts(p.from_shifts, b.problem)
        after = resolve_shifts(p.to_shifts, b.problem)
        for s in staff:
            for i in range(max(first_pos, -1), b.n - 1):
                first = _day_match_terms(b, s, i, before, match_cache)
                second = _day_match_terms(b, s, i + 1, after, match_cache)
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
    elif isinstance(p, TransitionMinShiftInterval):
        _transition_min_shift_interval(b, rule, p, staff)
    else:
        steps = [resolve_shifts(step, b.problem) for step in p.steps]
        for s in staff:
            for i in range(first_pos, b.n):
                trigger = _day_match_terms(b, s, i, steps[0], match_cache)
                if not trigger:
                    continue
                for k in range(1, len(steps)):
                    if i + k >= b.n:
                        break
                    if i + k < 0:
                        continue  # failing steps inside history are not counted
                    later = _day_match_terms(b, s, i + k, steps[k], match_cache)
                    b.ge(later, 0, rule, neg=trigger)


def _transition_min_shift_interval(
    b: ModelBuilder,
    rule: RuleInstance,
    p: TransitionMinShiftInterval,
    staff: list[str],
) -> None:
    limit = timedelta(hours=p.min_interval_hours)
    night_codes = resolve_shifts(p.shifts, b.problem)
    horizon_codes = sorted(c for c in night_codes if b.index.shifts[c].segments)
    max_delta = math.ceil(p.min_interval_hours / 24) + 2
    base_day = date(2000, 1, 1)

    conflicts_by_delta: dict[int, list[tuple[str, str]]] = {d: [] for d in range(max_delta + 1)}
    for delta in range(max_delta + 1):
        for idx1, c1 in enumerate(horizon_codes):
            s1, e1 = shift_bounds(b.index.shifts[c1].segments, base_day)
            c2_candidates = horizon_codes[idx1 + 1 :] if delta == 0 else horizon_codes
            for c2 in c2_candidates:
                if (
                    delta == 0
                    and b.index.shifts[c1].slot == "primary"
                    and b.index.shifts[c2].slot == "primary"
                ):
                    continue
                s2, e2 = shift_bounds(b.index.shifts[c2].segments, base_day + timedelta(days=delta))
                gap = (s2 - e1) if s1 <= s2 else (s1 - e2)
                if gap < limit:
                    conflicts_by_delta[delta].append((c1, c2))

    raw_ext_keys = {
        (rec.staff_id, rec.date, rec.slot)
        for rec in b.problem.model.history.external_published_nights
    }

    def _shift_var(staff_id: str, day_idx: int, code: str) -> cp_model.IntVar | None:
        if b.index.shifts[code].slot == "primary":
            return b.var(staff_id, day_idx, code)
        return b.oncall_var(staff_id, day_idx, code)

    for s in staff:
        # Horizon vs horizon
        for d1 in range(b.n):
            for delta in range(min(max_delta + 1, b.n - d1)):
                d2 = d1 + delta
                for c1, c2 in conflicts_by_delta[delta]:
                    v1 = _shift_var(s, d1, c1)
                    v2 = _shift_var(s, d2, c2)
                    if v1 is not None and v2 is not None:
                        b.le([v1, v2], 1, rule)

        # Collect effective external night bounds (pre-horizon, post-horizon, cross-ward)
        ext_bounds: list[tuple[datetime, datetime]] = []
        for rec in b.index.external_nights_for_staff(s):
            if not matches_external_night(rec, night_codes, b.index):
                continue
            segs = rec.segments or b.index.shifts[rec.shift_code].segments
            if segs:
                ext_bounds.append(shift_bounds(segs, rec.date))
        for hday in b.index.history_dates:
            tcode = b.index.tail_code(s, hday)
            if tcode in night_codes and (s, hday, "primary") not in raw_ext_keys:
                segs = b.index.shifts[tcode].segments
                if segs:
                    ext_bounds.append(shift_bounds(segs, hday))

        if not ext_bounds:
            continue
        for d in range(b.n):
            day = b.index.dates[d]
            for c in horizon_codes:
                v = _shift_var(s, d, c)
                if v is None:
                    continue
                s_in, e_in = shift_bounds(b.index.shifts[c].segments, day)
                for s_ext, e_ext in ext_bounds:
                    gap = (s_ext - e_in) if s_in <= s_ext else (s_in - e_ext)
                    if gap < limit:
                        b.le([v], 0, rule)


# -- T06 / T07 ------------------------------------------------------------------------------------


def _counter_windows(
    kind: str, positions: Sequence[int], dates: Sequence[date], size: int | None
) -> list[tuple[list[int], bool]]:
    """Windows as lists of positions, with an is_full flag."""
    if kind == "day":
        return [([pos], True) for pos in positions]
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
    if p.include_external_published_nights:
        months: dict[tuple[int, int], list[int]] = defaultdict(list)
        for pos, day in enumerate(b.index.dates):
            months[(day.year, day.month)].append(pos)
        for s in sorted(resolve_staff(p.staff, b.problem)):
            ext_records = b.index.external_nights_for_staff(s)
            for (year, month), month_positions in sorted(months.items()):
                ext_count = sum(
                    1
                    for rec in ext_records
                    if rec.date.year == year
                    and rec.date.month == month
                    and matches_external_night(rec, counted, b.index)
                )
                employed = [
                    pos for pos in month_positions if b.index.is_employed(s, b.index.dates[pos])
                ]
                horizon_terms = [t for pos in employed for t in b.terms(s, pos, counted)]
                all_terms: list[Term] = [1] * ext_count + horizon_terms
                if p.max is not None:
                    b.le(all_terms, p.max, rule)
                full_month = len(month_positions) == calendar.monthrange(year, month)[1]
                if (
                    p.min is not None
                    and p.min > 0
                    and full_month
                    and len(employed) == len(month_positions)
                ):
                    b.ge(all_terms, p.min, rule)
        return
    positions = list(range(b.n)) if p.window in ("horizon", "day") else list(range(-b.offset, b.n))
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
    positions = list(range(b.n)) if p.window in ("horizon", "day") else list(range(-b.offset, b.n))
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
    work_codes = b.index.work_codes
    if p.mode == "mentor":
        target_wards = (p.ward_id,) if p.ward_id is not None else b.ward_ids
        if p.max_mentees_per_mentor is not None:
            cap = p.max_mentees_per_mentor
            group_a_set = set(group_a)
            mentors_pool = [m for m in group_b if m not in group_a_set]
            for i in days:
                for code in shifts:
                    if b.is_multi_ward and code in work_codes:
                        for ward_id in target_wards:
                            mentee_terms = [
                                v
                                for a in group_a
                                if (v := b.ward_var(a, i, ward_id, code)) is not None
                            ]
                            if not mentee_terms:
                                continue
                            mentor_terms = [
                                v
                                for m in mentors_pool
                                if (v := b.ward_var(m, i, ward_id, code)) is not None
                            ]
                            expr = sum(mentee_terms) - cap * sum(mentor_terms)
                            if isinstance(expr, int):
                                if expr > 0:
                                    b.broken(rule, expr)
                            elif not b.soft(rule):
                                b.enforce(b.model.add(expr <= 0), rule)
                            else:
                                slack = b.model.new_int_var(0, len(mentee_terms), "")
                                b.model.add_max_equality(slack, [expr, 0])
                                b.penalize(rule, slack)
                        continue
                    mentee_terms = [t for a in group_a for t in b.terms(a, i, frozenset({code}))]
                    if not mentee_terms:
                        continue
                    mentor_terms = [
                        t for m in mentors_pool for t in b.terms(m, i, frozenset({code}))
                    ]
                    expr = sum(mentee_terms) - cap * sum(mentor_terms)
                    if isinstance(expr, int):
                        if expr > 0:
                            b.broken(rule, expr)
                    elif not b.soft(rule):
                        b.enforce(b.model.add(expr <= 0), rule)
                    else:
                        slack = b.model.new_int_var(0, len(mentee_terms), "")
                        b.model.add_max_equality(slack, [expr, 0])
                        b.penalize(rule, slack)
            return
        for mentee in group_a:
            for i in days:
                for code in shifts:
                    if b.is_multi_ward and code in work_codes:
                        for ward_id in b.allowed_wards[mentee]:
                            if p.ward_id is not None and ward_id != p.ward_id:
                                continue
                            own_var = b.ward_var(mentee, i, ward_id, code)
                            if own_var is None:
                                continue
                            mentors = [
                                v
                                for m in group_b
                                if m != mentee
                                if (v := b.ward_var(m, i, ward_id, code)) is not None
                            ]
                            b.le([own_var], 0, rule, neg=mentors)
                        continue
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
                if p.mode == "together" and b.is_multi_ward and code in work_codes:
                    for ward_id in b.ward_ids:
                        va = b.ward_var(a, i, ward_id, code)
                        vc = b.ward_var(c, i, ward_id, code)
                        ta: list[Term] = [va] if va is not None else []
                        tc: list[Term] = [vc] if vc is not None else []
                        if not ta and not tc:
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
                    continue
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
    positions = list(range(b.n)) if p.window in ("horizon", "day") else list(range(-b.offset, b.n))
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


# -- T14 ---------------------------------------------------------------------------------------


def _department_balance(b: ModelBuilder, rule: RuleInstance, p: TemplateParams) -> None:
    assert isinstance(p, DepartmentBalanceParams)
    wards = tuple(p.ward_ids) if p.ward_ids else b.ward_ids
    if len(wards) < 2:
        return
    c_sel = resolve_shifts(p.shifts, b.problem) & b.index.work_codes
    if not c_sel:
        return
    days = resolve_dates(p.dates, b.problem)
    if not days:
        return
    cov_staff = [s.id for s in b.problem.staff if s.counts_for_coverage]
    empty_staff_selector = StaffSelector()

    # Precompute default baseline demand R_{w, d} using the exact 6-condition predicate (AC-02)
    t02_rules_info: list[tuple[str, int, frozenset[date]]] = []
    for r in b.problem.rules:
        if r.template != "T02" or r.priority != "hard":
            continue
        rp = b.problem.params[r.id]
        assert isinstance(rp, CoverageParams)
        if rp.ward_id is None or rp.min is None or rp.staff != empty_staff_selector:
            continue
        r_shifts = resolve_shifts(rp.shifts, b.problem)
        if not r_shifts or not (r_shifts <= c_sel):
            continue
        t02_rules_info.append((rp.ward_id, rp.min, frozenset(resolve_dates(rp.dates, b.problem))))

    for day in days:
        i = b.index.day(day)
        surplus_vars: list[cp_model.IntVar] = []
        min_lb: int | None = None
        max_ub: int | None = None
        for ward_id in wards:
            if ward_id in p.ward_targets:
                r_wd = p.ward_targets[ward_id]
            else:
                r_wd = sum(
                    r_min
                    for r_w, r_min, r_days in t02_rules_info
                    if r_w == ward_id and day in r_days
                )
            vars_w = [
                v
                for s in cov_staff
                if ward_id in b.allowed_wards[s]
                for c in c_sel
                if (v := b.ward_var(s, i, ward_id, c)) is not None
            ]
            lb = -r_wd
            ub = len(vars_w) - r_wd
            surplus = b.model.new_int_var(lb, ub, "")
            b.model.add(surplus == sum(vars_w) - r_wd)
            surplus_vars.append(surplus)
            min_lb = lb if min_lb is None else min(min_lb, lb)
            max_ub = ub if max_ub is None else max(max_ub, ub)
        assert min_lb is not None and max_ub is not None
        hi = b.model.new_int_var(min_lb, max_ub, "")
        lo = b.model.new_int_var(min_lb, max_ub, "")
        b.model.add_max_equality(hi, surplus_vars)
        b.model.add_min_equality(lo, surplus_vars)
        if p.max_spread == 0:
            b.penalize(rule, hi - lo)
        else:
            slack = b.model.new_int_var(0, max(0, max_ub - min_lb), "")
            b.model.add_max_equality(slack, [hi - lo - p.max_spread, 0])
            b.penalize(rule, slack)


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
    "T14": _department_balance,
}
