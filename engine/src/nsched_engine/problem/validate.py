"""Two-stage problem validation (S01 AC-01, AC-02).

Stage 1 (structure) is pydantic parsing; all structural errors are returned
together. Stage 2 (semantics) runs only when stage 1 passes and also returns all
of its issues together.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, cast

from pydantic import ValidationError
from pydantic_core import ErrorDetails

from nsched_engine.problem.issues import IssueCode, ProblemIssue, join_path
from nsched_engine.problem.models import (
    Cell,
    DateRange,
    DateSelector,
    EngineModel,
    ExternalPublishedNight,
    Fixed,
    Horizon,
    OncallAssignment,
    OncallFixed,
    RuleInstance,
    ScheduleProblem,
    Segment,
    ShiftSelector,
    ShiftType,
    Staff,
    StaffSelector,
    WardConfig,
)
from nsched_engine.selectors import resolve_dates, resolve_shifts, resolve_staff
from nsched_engine.templates.params import (
    PARAM_ADAPTERS,
    RAW_SELECTOR_FIELDS,
    SOFT_ONLY_TEMPLATES,
    SUPPORTED_PRIORITIES,
    CoverageParams,
    DepartmentBalanceParams,
    FairnessParams,
    Selector,
    TemplateParams,
    WorkloadParams,
)

MAX_HORIZON_DAYS = 62
MAX_HISTORY_DAYS = 14

_OUT_OF_RANGE_ERRORS = frozenset(
    {
        "greater_than",
        "greater_than_equal",
        "less_than",
        "less_than_equal",
        "too_short",
        "too_long",
        "param_out_of_range",
    }
)


@dataclass(frozen=True)
class ValidatedProblem:
    """A problem that passed both validation stages, with typed rule params."""

    model: ScheduleProblem
    params: Mapping[str, TemplateParams]

    @property
    def horizon(self) -> Horizon:
        return self.model.horizon

    @property
    def shift_types(self) -> tuple[ShiftType, ...]:
        return self.model.shift_types

    @property
    def staff(self) -> tuple[Staff, ...]:
        return self.model.staff

    @property
    def rules(self) -> tuple[RuleInstance, ...]:
        return self.model.rules

    @property
    def fixed(self) -> tuple[Fixed, ...]:
        return self.model.fixed


@dataclass(frozen=True)
class ParseResult:
    problem: ValidatedProblem | None
    issues: tuple[ProblemIssue, ...] = ()

    @property
    def ok(self) -> bool:
        return self.problem is not None


def parse_problem(data: Mapping[str, Any]) -> ParseResult:
    try:
        model = ScheduleProblem.model_validate(data)
    except ValidationError as exc:
        return ParseResult(None, tuple(_schema_issues(exc.errors(), "")))
    checker = _SemanticChecker(model)
    params = checker.run()
    if checker.issues:
        return ParseResult(None, tuple(checker.issues))
    return ParseResult(ValidatedProblem(model, params))


def _schema_issues(errors: Iterable[ErrorDetails], prefix: str) -> Iterable[ProblemIssue]:
    for err in errors:
        yield ProblemIssue(IssueCode.SCHEMA_INVALID, join_path(prefix, err["loc"]), err["msg"])


def _param_issues(errors: Iterable[ErrorDetails], prefix: str) -> Iterable[ProblemIssue]:
    for err in errors:
        code = (
            IssueCode.PARAM_OUT_OF_RANGE
            if err["type"] in _OUT_OF_RANGE_ERRORS
            else IssueCode.PARAM_INVALID
        )
        yield ProblemIssue(code, join_path(prefix, err["loc"]), err["msg"])


@dataclass
class _SemanticChecker:
    model: ScheduleProblem
    issues: list[ProblemIssue] = field(default_factory=list)

    def add(self, code: IssueCode, path: str, message: str) -> None:
        self.issues.append(ProblemIssue(code, path, message))

    def run(self) -> dict[str, TemplateParams]:
        m = self.model
        self.horizon_ok = self._check_horizon(m.horizon)
        self.ward_ids = {w.id for w in m.wards}
        self.shift_codes = {s.code for s in m.shift_types}
        self.shifts_by_code = {s.code: s for s in m.shift_types}
        self.staff_ids = {s.id for s in m.staff}
        self.staff_by_id = {s.id: s for s in m.staff}
        self.labels = {label for s in m.staff for label in s.labels}
        self.pools = {pool for s in m.staff for pool in s.pools}
        self.tags = {tag for s in m.shift_types for tag in s.tags}
        self.sites = {s.site for s in m.shift_types if s.site is not None}
        self._check_wards(m.wards)
        self._check_shift_types(m.shift_types)
        self._check_staff(m.staff)
        params = self._check_rules(m.rules)
        self._check_fixed(m.fixed)
        self._check_oncall_fixed(m.oncall_fixed)
        self._check_cells(m.baseline, "baseline", in_horizon=True)
        self._check_cells(m.history.tail, "history.tail", in_horizon=False)
        self._check_oncall_tail(m.history.oncall_tail)
        self._check_external_published_nights(m.history.external_published_nights)
        for key, counts in m.history.ledgers.items():
            for staff_id in counts:
                if staff_id not in self.staff_ids:
                    self.add(
                        IssueCode.UNKNOWN_STAFF,
                        f"history.ledgers.{key}.{staff_id}",
                        f"unknown {staff_id}",
                    )
        return params

    # -- horizon ---------------------------------------------------------------

    def _check_horizon(self, horizon: Horizon) -> bool:
        if horizon.end < horizon.start:
            self.add(IssueCode.DATE_RANGE_INVERTED, "horizon", "horizon end is before start")
            return False
        days = (horizon.end - horizon.start).days + 1
        if days > MAX_HORIZON_DAYS:
            self.add(
                IssueCode.HORIZON_TOO_LONG,
                "horizon",
                f"horizon has {days} days; at most {MAX_HORIZON_DAYS} are allowed",
            )
            return False
        return True

    def _in_horizon(self, day: Any) -> bool:
        h = self.model.horizon
        return h.start <= day <= h.end

    # -- shift types -------------------------------------------------------------

    def _check_shift_types(self, shift_types: Sequence[ShiftType]) -> None:
        seen: set[str] = set()
        for i, shift in enumerate(shift_types):
            base = f"shift_types[{i}]"
            if shift.code in seen:
                self.add(IssueCode.DUPLICATE_SHIFT_CODE, f"{base}.code", f"duplicate {shift.code}")
            seen.add(shift.code)
            if shift.state == "oncall_only":
                if shift.slot != "primary":
                    self.add(
                        IssueCode.SHIFT_STATE_MISMATCH,
                        base,
                        "oncall_only placeholder must use the primary slot",
                    )
                if shift.counts_as_rest_day is True or shift.counts_as_work_day is True:
                    self.add(
                        IssueCode.SHIFT_STATE_MISMATCH,
                        base,
                        "oncall_only placeholder cannot count as a work day or rest day",
                    )
            if shift.state == "work" and not shift.segments:
                self.add(IssueCode.SHIFT_STATE_MISMATCH, base, "work shifts need segments")
            if shift.state != "work" and (shift.segments or shift.paid_minutes):
                self.add(
                    IssueCode.SHIFT_STATE_MISMATCH,
                    base,
                    "non-work shifts must have no segments and no paid minutes",
                )
            if shift.ward_id is not None:
                if not self.model.wards:
                    self.add(
                        IssueCode.UNKNOWN_WARD,
                        f"{base}.ward_id",
                        "ward_id requires wards to be declared",
                    )
                elif shift.ward_id not in self.ward_ids:
                    self.add(
                        IssueCode.UNKNOWN_WARD,
                        f"{base}.ward_id",
                        f"unknown ward {shift.ward_id}",
                    )
            self._check_segments(shift.segments, base)

    def _check_segments(self, segments: Sequence[Segment], base: str) -> None:
        spans: list[tuple[int, int] | None] = []
        for j, seg in enumerate(segments):
            if seg.start == seg.end:
                self.add(IssueCode.SEGMENT_ZERO_LENGTH, f"{base}.segments[{j}]", "zero-length")
                spans.append(None)
                continue
            span = seg.absolute_minutes()
            for k, other in enumerate(spans):
                if other is not None and span[0] < other[1] and other[0] < span[1]:
                    self.add(
                        IssueCode.SEGMENT_OVERLAP,
                        f"{base}.segments[{j}]",
                        f"overlaps segments[{k}]",
                    )
                    break
            spans.append(span)

    # -- wards ---------------------------------------------------------------------

    def _check_wards(self, wards: Sequence[WardConfig]) -> None:
        seen: set[str] = set()
        for i, ward in enumerate(wards):
            base = f"wards[{i}]"
            if ward.id in seen:
                self.add(IssueCode.DUPLICATE_WARD_ID, f"{base}.id", f"duplicate {ward.id}")
            seen.add(ward.id)

    # -- staff ---------------------------------------------------------------------

    def _check_staff(self, staff: Sequence[Staff]) -> None:
        seen: set[str] = set()
        multi_ward = bool(self.model.wards)
        for i, member in enumerate(staff):
            base = f"staff[{i}]"
            if member.id in seen:
                self.add(IssueCode.DUPLICATE_STAFF_ID, f"{base}.id", f"duplicate {member.id}")
            seen.add(member.id)
            if multi_ward:
                if member.home_ward_id is None:
                    self.add(
                        IssueCode.PARAM_INVALID,
                        f"{base}.home_ward_id",
                        "home_ward_id is required in multi-ward mode",
                    )
                elif member.home_ward_id not in self.ward_ids:
                    self.add(
                        IssueCode.UNKNOWN_WARD,
                        f"{base}.home_ward_id",
                        f"unknown ward {member.home_ward_id}",
                    )
                for sw in sorted(member.support_ward_ids):
                    if sw not in self.ward_ids:
                        self.add(
                            IssueCode.UNKNOWN_WARD,
                            f"{base}.support_ward_ids",
                            f"unknown ward {sw}",
                        )
            else:
                if member.home_ward_id is not None:
                    self.add(
                        IssueCode.UNKNOWN_WARD,
                        f"{base}.home_ward_id",
                        "home_ward_id requires wards to be declared",
                    )
                if member.support_ward_ids:
                    self.add(
                        IssueCode.UNKNOWN_WARD,
                        f"{base}.support_ward_ids",
                        "support_ward_ids requires wards to be declared",
                    )
            if (
                member.employment_start is not None
                and member.employment_end is not None
                and member.employment_end < member.employment_start
            ):
                self.add(IssueCode.DATE_RANGE_INVERTED, base, "employment window is inverted")
            for k, absence in enumerate(member.long_absences):
                self._check_range(absence, f"{base}.long_absences[{k}]", within_horizon=False)

    def _check_range(self, rng: DateRange, path: str, *, within_horizon: bool) -> None:
        if rng.end < rng.start:
            self.add(IssueCode.DATE_RANGE_INVERTED, path, "range end is before start")
        elif (
            within_horizon
            and self.horizon_ok
            and not (self._in_horizon(rng.start) and self._in_horizon(rng.end))
        ):
            self.add(IssueCode.DATE_OUT_OF_HORIZON, path, "range must lie within the horizon")

    # -- rules ---------------------------------------------------------------------

    def _check_rules(self, rules: Sequence[RuleInstance]) -> dict[str, TemplateParams]:
        parsed: dict[str, TemplateParams] = {}
        seen: set[str] = set()
        for i, rule in enumerate(rules):
            base = f"rules[{i}]"
            if rule.id in seen:
                self.add(IssueCode.DUPLICATE_RULE_ID, f"{base}.id", f"duplicate {rule.id}")
            seen.add(rule.id)
            if rule.priority not in SUPPORTED_PRIORITIES or (
                rule.priority == "hard" and rule.template in SOFT_ONLY_TEMPLATES
            ):
                self.add(
                    IssueCode.UNSUPPORTED_PRIORITY,
                    f"{base}.priority",
                    f"priority {rule.priority} is not supported for {rule.template}",
                )
            if rule.template == "T12" and not self.model.baseline:
                self.add(IssueCode.BASELINE_REQUIRED, base, "T12 needs a baseline roster")
            adapter = PARAM_ADAPTERS.get(rule.template)
            if adapter is None:
                self.add(
                    IssueCode.UNSUPPORTED_TEMPLATE,
                    f"{base}.template",
                    f"template {rule.template} is not supported",
                )
                continue
            prefix = f"{base}.params"
            try:
                params = adapter.validate_python(rule.params)
            except ValidationError as exc:
                self.issues.extend(_param_issues(exc.errors(), prefix))
                self._check_raw_selectors(rule.template, rule.params, prefix)
                continue
            refs_ok = True
            for name, selector in params.selectors():
                refs_ok &= self._check_selector_refs(selector, f"{prefix}.{name}")
            ranges = getattr(params, "ranges", None) or ()
            for k, rng in enumerate(ranges):
                self._check_range(rng, f"{prefix}.ranges[{k}]", within_horizon=False)
            if refs_ok and self.horizon_ok and not rule.allow_empty:
                for name, selector in params.selectors():
                    self._check_not_empty(selector, f"{prefix}.{name}")
            if refs_ok:
                self._check_template_specific(params, prefix)
            parsed[rule.id] = params
        return parsed

    def _check_raw_selectors(self, template: str, raw: Mapping[str, Any], prefix: str) -> None:
        for name, model_type in RAW_SELECTOR_FIELDS.get(template, {}).items():
            value = raw.get(name)
            if value is None:
                continue
            try:
                selector = model_type.model_validate(value)
            except ValidationError:
                continue  # already reported by the params schema
            self._check_selector_refs(cast(Selector, selector), f"{prefix}.{name}")

    def _check_selector_refs(self, selector: EngineModel, path: str) -> bool:
        before = len(self.issues)
        if isinstance(selector, StaffSelector):
            for attr in ("ids", "exclude_ids"):
                self._unknown(
                    getattr(selector, attr),
                    self.staff_ids,
                    IssueCode.UNKNOWN_STAFF,
                    f"{path}.{attr}",
                )
            for attr in ("labels_any", "labels_all"):
                self._unknown(
                    getattr(selector, attr), self.labels, IssueCode.UNKNOWN_LABEL, f"{path}.{attr}"
                )
            self._unknown(
                selector.pools_any, self.pools, IssueCode.UNKNOWN_POOL, f"{path}.pools_any"
            )
        elif isinstance(selector, ShiftSelector):
            self._unknown(
                selector.codes, self.shift_codes, IssueCode.UNKNOWN_SHIFT, f"{path}.codes"
            )
            self._unknown(selector.tags_any, self.tags, IssueCode.UNKNOWN_TAG, f"{path}.tags_any")
            self._unknown(selector.sites, self.sites, IssueCode.UNKNOWN_SITE, f"{path}.sites")
        elif isinstance(selector, DateSelector):
            if selector.range is not None:
                self._check_range(selector.range, f"{path}.range", within_horizon=True)
            if selector.dates is not None and self.horizon_ok:
                outside = sorted(d for d in selector.dates if not self._in_horizon(d))
                if outside:
                    self.add(
                        IssueCode.DATE_OUT_OF_HORIZON,
                        f"{path}.dates",
                        f"outside horizon: {', '.join(d.isoformat() for d in outside)}",
                    )
        return len(self.issues) == before

    def _unknown(
        self, values: frozenset[str] | None, known: set[str], code: IssueCode, path: str
    ) -> None:
        if values is None:
            return
        missing = sorted(values - known)
        if missing:
            self.add(code, path, f"unknown: {', '.join(missing)}")

    def _check_not_empty(self, selector: EngineModel, path: str) -> None:
        if isinstance(selector, StaffSelector):
            empty = not resolve_staff(selector, self.model)
        elif isinstance(selector, ShiftSelector):
            empty = not resolve_shifts(selector, self.model)
        elif isinstance(selector, DateSelector):
            set_conditions = (
                selector.dates,
                selector.weekdays,
                selector.monthly_nth_weekdays,
            )
            if any(condition is not None and not condition for condition in set_conditions):
                empty = True
            elif selector.monthly_nth_weekdays:
                # A valid recurrence can legitimately have no occurrence in a
                # short horizon. Other intersecting criteria must not hide an
                # otherwise empty selector.
                monthly_only = DateSelector(
                    monthly_nth_weekdays=selector.monthly_nth_weekdays,
                )
                if not resolve_dates(monthly_only, self.model):
                    return
                empty = not resolve_dates(selector, self.model)
            else:
                empty = not resolve_dates(selector, self.model)
        else:  # pragma: no cover - exhaustive over selector types
            return
        if empty:
            self.add(
                IssueCode.EMPTY_SELECTION,
                path,
                "selector matches nothing; set allow_empty if intended",
            )

    # -- fixed ---------------------------------------------------------------------

    def _check_fixed(self, fixed: Sequence[Fixed]) -> None:
        seen: set[tuple[str, Any]] = set()
        for i, cell in enumerate(fixed):
            base = f"fixed[{i}]"
            if cell.staff_id not in self.staff_ids:
                self.add(IssueCode.UNKNOWN_STAFF, f"{base}.staff_id", f"unknown {cell.staff_id}")
            if cell.shift_code not in self.shift_codes:
                self.add(
                    IssueCode.UNKNOWN_SHIFT, f"{base}.shift_code", f"unknown {cell.shift_code}"
                )
            if cell.ward_id is not None:
                if not self.ward_ids or cell.ward_id not in self.ward_ids:
                    self.add(
                        IssueCode.UNKNOWN_WARD,
                        f"{base}.ward_id",
                        f"unknown ward {cell.ward_id}",
                    )
                else:
                    shift = self.shifts_by_code.get(cell.shift_code)
                    if shift is not None and (shift.state != "work" or shift.slot != "primary"):
                        self.add(
                            IssueCode.SHIFT_STATE_MISMATCH,
                            f"{base}.ward_id",
                            "fixed ward_id is only allowed for primary work shifts",
                        )
                    member = self.staff_by_id.get(cell.staff_id)
                    if member is not None:
                        allowed = (
                            {member.home_ward_id} if member.home_ward_id is not None else set()
                        ) | set(member.support_ward_ids)
                        if cell.ward_id not in allowed:
                            self.add(
                                IssueCode.PARAM_INVALID,
                                f"{base}.ward_id",
                                f"staff {cell.staff_id} is not authorized for ward {cell.ward_id}",
                            )
            if self.horizon_ok and not self._in_horizon(cell.date):
                self.add(IssueCode.DATE_OUT_OF_HORIZON, f"{base}.date", "outside horizon")
            key = (cell.staff_id, cell.date)
            if key in seen:
                self.add(IssueCode.DUPLICATE_FIXED, base, "cell is fixed more than once")
            seen.add(key)

    # -- S02: template-specific checks, baseline and history -------------------------

    def _check_template_specific(self, params: TemplateParams, prefix: str) -> None:
        if (
            isinstance(params, CoverageParams)
            and params.ward_id is not None
            and (not self.ward_ids or params.ward_id not in self.ward_ids)
        ):
            self.add(
                IssueCode.UNKNOWN_WARD,
                f"{prefix}.ward_id",
                f"unknown ward {params.ward_id}",
            )
        if isinstance(params, DepartmentBalanceParams):
            if len(self.ward_ids) < 2:
                self.add(
                    IssueCode.PARAM_INVALID,
                    prefix,
                    "T14 requires at least 2 wards",
                )
            if params.ward_ids:
                seen_w: set[str] = set()
                for idx_w, wid in enumerate(params.ward_ids):
                    if wid in seen_w:
                        self.add(
                            IssueCode.DUPLICATE_WARD_ID,
                            f"{prefix}.ward_ids[{idx_w}]",
                            f"duplicate ward {wid}",
                        )
                    seen_w.add(wid)
                    if wid not in self.ward_ids:
                        self.add(
                            IssueCode.UNKNOWN_WARD,
                            f"{prefix}.ward_ids[{idx_w}]",
                            f"unknown ward {wid}",
                        )
                if len(seen_w) < 2:
                    self.add(
                        IssueCode.PARAM_INVALID,
                        f"{prefix}.ward_ids",
                        "T14 requires at least 2 distinct wards",
                    )
                participating = seen_w
            else:
                participating = self.ward_ids
            for wid, target in sorted(params.ward_targets.items()):
                if wid not in participating:
                    self.add(
                        IssueCode.UNKNOWN_WARD,
                        f"{prefix}.ward_targets.{wid}",
                        f"ward {wid} is not in participating wards",
                    )
                if target < 0:
                    self.add(
                        IssueCode.PARAM_OUT_OF_RANGE,
                        f"{prefix}.ward_targets.{wid}",
                        "ward_targets must be non-negative",
                    )
        if isinstance(params, WorkloadParams) and params.target_minutes is None:
            missing = sorted(
                s.id
                for s in self.model.staff
                if s.id in resolve_staff(params.staff, self.model)
                and not isinstance(s.params.get("target_minutes"), int)
            )
            if missing:
                self.add(
                    IssueCode.PARAM_INVALID,
                    f"{prefix}.target_minutes",
                    f"no target_minutes for: {', '.join(missing)}",
                )
        if (
            isinstance(params, FairnessParams)
            and params.ledger_key is not None
            and params.ledger_key not in self.model.history.ledgers
        ):
            self.add(
                IssueCode.UNKNOWN_LEDGER,
                f"{prefix}.ledger_key",
                f"unknown ledger {params.ledger_key}",
            )

    def _check_cells(self, cells: Sequence[Cell], name: str, *, in_horizon: bool) -> None:
        start = self.model.horizon.start
        seen: set[tuple[str, Any]] = set()
        for i, cell in enumerate(cells):
            base = f"{name}[{i}]"
            if cell.staff_id not in self.staff_ids:
                self.add(IssueCode.UNKNOWN_STAFF, f"{base}.staff_id", f"unknown {cell.staff_id}")
            if cell.shift_code not in self.shift_codes:
                self.add(
                    IssueCode.UNKNOWN_SHIFT, f"{base}.shift_code", f"unknown {cell.shift_code}"
                )
            if in_horizon:
                if self.horizon_ok and not self._in_horizon(cell.date):
                    self.add(IssueCode.DATE_OUT_OF_HORIZON, f"{base}.date", "outside horizon")
            elif not (start - timedelta(days=MAX_HISTORY_DAYS) <= cell.date < start):
                self.add(
                    IssueCode.HISTORY_OUT_OF_RANGE,
                    f"{base}.date",
                    f"history must lie within {MAX_HISTORY_DAYS} days before the horizon",
                )
            key = (cell.staff_id, cell.date)
            if key in seen:
                self.add(IssueCode.DUPLICATE_CELL, base, "cell given more than once")
            seen.add(key)

    def _check_oncall_fixed(self, items: Sequence[OncallFixed]) -> None:
        seen: set[tuple[str, Any, str]] = set()
        for i, item in enumerate(items):
            base = f"oncall_fixed[{i}]"
            if item.staff_id not in self.staff_ids:
                self.add(IssueCode.UNKNOWN_STAFF, f"{base}.staff_id", f"unknown {item.staff_id}")
            shift = self.shifts_by_code.get(item.shift_code)
            if shift is None:
                self.add(
                    IssueCode.UNKNOWN_SHIFT, f"{base}.shift_code", f"unknown {item.shift_code}"
                )
            elif shift.slot != item.slot:
                self.add(
                    IssueCode.SHIFT_STATE_MISMATCH,
                    f"{base}.slot",
                    f"shift {item.shift_code} has slot {shift.slot}, expected {item.slot}",
                )
            if self.horizon_ok and not self._in_horizon(item.date):
                self.add(IssueCode.DATE_OUT_OF_HORIZON, f"{base}.date", "outside horizon")
            key = (item.staff_id, item.date, item.slot)
            if key in seen:
                self.add(IssueCode.DUPLICATE_FIXED, base, "on-call slot fixed more than once")
            seen.add(key)

    def _check_oncall_tail(self, items: Sequence[OncallAssignment]) -> None:
        start = self.model.horizon.start
        seen: set[tuple[str, Any, str]] = set()
        for i, item in enumerate(items):
            base = f"history.oncall_tail[{i}]"
            if item.staff_id not in self.staff_ids:
                self.add(IssueCode.UNKNOWN_STAFF, f"{base}.staff_id", f"unknown {item.staff_id}")
            shift = self.shifts_by_code.get(item.shift_code)
            if item.segments:
                self._check_segments(item.segments, base)
                if shift is not None and shift.slot != item.slot:
                    self.add(
                        IssueCode.SHIFT_STATE_MISMATCH,
                        f"{base}.slot",
                        f"shift {item.shift_code} has slot {shift.slot}, expected {item.slot}",
                    )
            elif shift is None:
                self.add(
                    IssueCode.UNKNOWN_SHIFT, f"{base}.shift_code", f"unknown {item.shift_code}"
                )
            elif shift.slot != item.slot:
                self.add(
                    IssueCode.SHIFT_STATE_MISMATCH,
                    f"{base}.slot",
                    f"shift {item.shift_code} has slot {shift.slot}, expected {item.slot}",
                )
            if not (start - timedelta(days=MAX_HISTORY_DAYS) <= item.date < start):
                self.add(
                    IssueCode.HISTORY_OUT_OF_RANGE,
                    f"{base}.date",
                    f"history must lie within {MAX_HISTORY_DAYS} days before the horizon",
                )
            key = (item.staff_id, item.date, item.slot)
            if key in seen:
                self.add(
                    IssueCode.DUPLICATE_CELL, base, "on-call history cell given more than once"
                )
            seen.add(key)

    def _check_external_published_nights(self, records: Sequence[ExternalPublishedNight]) -> None:
        seen_ids: set[str] = set()
        for i, rec in enumerate(records):
            base = f"history.external_published_nights[{i}]"
            if rec.staff_id not in self.staff_ids:
                self.add(IssueCode.UNKNOWN_STAFF, f"{base}.staff_id", f"unknown {rec.staff_id}")
            if rec.assignment_id in seen_ids:
                self.add(
                    IssueCode.DUPLICATE_CELL,
                    f"{base}.assignment_id",
                    f"duplicate assignment_id {rec.assignment_id}",
                )
            seen_ids.add(rec.assignment_id)
            if rec.segments:
                self._check_segments(rec.segments, base)
            elif rec.shift_code not in self.shift_codes:
                self.add(
                    IssueCode.UNKNOWN_SHIFT,
                    f"{base}.shift_code",
                    f"unknown {rec.shift_code}",
                )
